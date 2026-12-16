"""시황 브리핑 (발굴 > 시황 · 뉴스 > 시황 브리핑 · SNS 선행) — 외부 시황 봇이 Webhook 으로 보내는 하루 6회 브리핑.

- 새 스레드 없음. 받은 본문은 AiCache 에만 저장(새 테이블 · 마이그레이션 없음).
- 외부 호출은 수신(POST) 때 최대 1번뿐: 최근 48시간 공시와 티커가 겹치는 SNS 루머만 모아 경량 LLM 으로 '같은 사건' 인지
  배치 판정(`_verify_disclosures`) → 맞으면 항목에 `verified_disclosure` 저장. 실패 · 타임아웃이면 판정 없이 저장(SNS 선행 유지).
- `ingest(payload)` 가 검증 · 리딩방/광고 스팸 제거 후 `muse_briefing:{date}:{slot}` 에 덮어쓰기(같은 날짜 + 슬롯 upsert),
  `muse_briefing:day:{date}` 에 슬롯 목록, `muse_briefing:latest` 에 마지막 수신을 남긴다.
- 조회(`get_briefing` · `get_sns_feed`) 때 외부 호출 0, 저장된 판정 + DB 만으로 단계(s1 SNS 선행 → s2 뉴스 확산 → s3 공식 확인)를 다시 매기고
  종목 칩에 스냅샷 시세 · 거래량 배수 · 수급 태그를 붙인다.
"""
import math
import re
import time
from datetime import date, datetime, timedelta, timezone

D = {}                                   # app, db, ai_cache, Snapshot, Disclosure, theme_news

KST = timezone(timedelta(hours=9))
SLOTS = [                                # (키, 라벨, KST 시각) — 화면 칩 순서
    ("kr_pre", "한국 장전", "08:20"),
    ("kr_noon", "12시", "12:00"),
    ("kr_close", "한국 마감", "15:45"),
    ("kr_eve", "20시", "20:00"),
    ("us_pre", "미국 장전", "22:50"),           # 기본값 = 동절기(EST) 08:50 ET · 실제는 slot_time
    ("us_close", "미국 마감", "06:30"),          # 기본값 = 동절기(EST) 16:30 ET 전날 · 실제는 slot_time
]
SLOT_KEYS = [s[0] for s in SLOTS]
SLOT_META = {k: {"slot": k, "label": l, "time": t} for k, l, t in SLOTS}
TIERS = {"official": "s3", "news": "s2", "sns_rumor": "s1"}
STAGE_LABEL = {"s1": "SNS 선행", "s2": "뉴스 확산", "s3": "공식 확인"}
SENTIMENTS = ("positive", "negative", "neutral")
MAX_ITEMS, MAX_LINES, MAX_TICKERS = 30, 5, 5
TTL_SLOT = TTL_DAY = 14 * 86400
TTL_LATEST = 30 * 86400
THEME_MIN_RATIO = 1.5                    # 테마 뉴스 평소 1.5배↑면 SNS 선행 → 뉴스 확산
VOL_FLOW, VOL_COLD, DROP_WARN = 1.5, 1.2, -3.0
STALE_HOURS = 48                         # 브리핑 수신 시각 기준 이보다 오래 전 발행이면 '이전 기사'
SNAP_KEYS = ("symbol", "label", "market", "kind", "value", "change_pct")
# sa-v251 장외 선물 자동 전환 (수신 때만 · 조회 때 외부 호출 0). 현물 항목은 SNAP_KEYS 6키 그대로,
# 치환된 항목만 spot_value · spot_change_pct · is_futures · futures_symbol · (delay_min · futures_closed) 추가
US_FUTURES_SLOTS = frozenset({"kr_pre", "kr_noon", "kr_close", "kr_eve", "us_pre"})   # us_close 는 현물 종가 유지
KR_FUTURES_SLOTS = frozenset({"kr_pre", "kr_eve", "us_pre", "us_close"})
KR_FUTURES_CLOSED_SLOTS = frozenset({"kr_pre", "us_close"})                          # 야간 선물 종가
KR_FUTURES_MAP = {"^KS11": ("kospi200", "코스피200", "KRX_K200F"), "^KQ11": ("kosdaq150", "코스닥150", "KRX_KQ150F")}

SPAM_WORDS = ("카톡", "오픈채팅", "텔레그램", "무료추천", "리딩방", "체험반", "선착순", "수익인증", "원금회복", "단타방",
              "VIP방", "프로필 링크", "비밀번호", "입장문의", "무조건 상한가", "세력 매집")
SPAM_URLS = ("open.kakao.com", "t.me/", "bit.ly/", "litt.ly/", "linktr.ee/", "vo.la/")
_TICKER_RE = re.compile(r"^[A-Z0-9][A-Z0-9.\-^]{0,19}$")
_KR6 = re.compile(r"^\d{6}$")
_KW_SPLIT = re.compile(r"[·\s()/,]+")
_KW_STOP = {"AI", "K"}                    # 너무 흔한 테마 이름 조각
_MEMO = {"themes": (0.0, None)}


def init(deps):
    D.update(deps)


def _now():
    return datetime.now(timezone.utc)


def _iso(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso(s):
    try:
        dt = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=KST)        # 시간대 없는 값은 KST 로 본다
    except Exception:
        return None


def kst_today(now=None):
    return (now or _now()).astimezone(KST).date()


US_SLOT_ET = {"us_pre": (0, 8, 50), "us_close": (-1, 16, 30)}  # (KST 날짜 대비 미국 날짜 차이, 시, 분) — 미국 동부 시각


def _as_date(d):
    if d is None:
        return kst_today()
    if isinstance(d, datetime):
        return d.date()
    if isinstance(d, date):
        return d
    return datetime.strptime(str(d)[:10], "%Y-%m-%d").date()


def slot_time(slot, d=None):
    """KST 날짜 d 의 슬롯 시각 "HH:MM"(KST). 미국 슬롯은 서머타임(EDT/EST)을 자동 반영:
    us_pre = d 의 08:50 ET(EST 22:50 · EDT 21:50), us_close = d-1 의 16:30 ET(EST 06:30 · EDT 05:30).
    한국 슬롯은 고정 시각. 시간대 자료가 없거나 실패하면 SLOT_META 기본값."""
    base = (SLOT_META.get(slot) or {}).get("time")
    if slot not in US_SLOT_ET:
        return base
    try:
        from zoneinfo import ZoneInfo
        off, hh, mm = US_SLOT_ET[slot]
        us_day = _as_date(d) + timedelta(days=off)
        et = datetime(us_day.year, us_day.month, us_day.day, hh, mm, tzinfo=ZoneInfo("America/New_York"))
        return et.astimezone(KST).strftime("%H:%M")
    except Exception:
        return base


def slot_meta(slot, d=None):
    """SLOT_META[slot] 복사본 + 날짜 d 기준 time."""
    return dict(SLOT_META[slot], time=slot_time(slot, d))


def _key(d, slot):
    return f"muse_briefing:{d}:{slot}"


def _day_key(d):
    return f"muse_briefing:day:{d}"


def _cache_get(key):
    try:
        hit = D["ai_cache"].get(key)
        return hit[0] if hit else None
    except Exception:
        return None


def _cache_put(key, payload, ttl):
    D["ai_cache"].put(key, None, "muse_briefing", payload, ttl_seconds=ttl)


# ── 검증 · 스팸 ───────────────────────────────────────────────────────────────
def _is_spam(item):
    text = " ".join(str(item.get(k) or "") for k in ("title", "summary"))
    url = str(item.get("source_url") or "").lower()
    compact = text.replace(" ", "")
    for w in SPAM_WORDS:
        if w in text or w.replace(" ", "") in compact:
            return True
    blob = (text + " " + url).lower()
    return any(u in blob for u in SPAM_URLS)


def _s(v, n):
    return re.sub(r"\s+", " ", str(v)).strip()[:n] if v is not None else ""


def _norm_ticker(t):
    t = str(t or "").strip().upper()
    if _KR6.match(t):                                            # 6자리 → 스냅샷에 있는 쪽(.KS/.KQ), 없으면 .KS
        M = D.get("Snapshot")
        if M is not None:
            try:
                r = M.query.filter(M.ticker.in_([t + ".KS", t + ".KQ"])).first()
                if r:
                    return r.ticker
            except Exception:
                pass
        return t + ".KS"
    return t if _TICKER_RE.match(t) else None


def _clean_item(x, mk_default):
    """허용 필드만 새 dict 로 복사 — payload 의 verified_disclosure · official_evidence · official_event 등 서버 판정 키는 버린다."""
    if not isinstance(x, dict):
        return None
    title = _s(x.get("title"), 200)
    if not title:
        return None
    url = _s(x.get("source_url"), 500)
    if url and not re.match(r"^https?://", url, re.I):
        url = ""
    tickers = []
    for t in (x.get("tickers") or [])[:MAX_TICKERS * 2] if isinstance(x.get("tickers"), list) else []:
        n = _norm_ticker(t)
        if n and n not in tickers:
            tickers.append(n)
    tickers = tickers[:MAX_TICKERS]
    mk = str(x.get("market") or "").upper()
    if mk not in ("KR", "US"):
        mk = mk_default if mk_default in ("KR", "US") else (
            ("KR" if tickers[0].endswith((".KS", ".KQ")) else "US") if tickers else None)
    tier = x.get("source_tier") if x.get("source_tier") in TIERS else "news"
    sent = x.get("sentiment") if x.get("sentiment") in SENTIMENTS else "neutral"
    try:
        mc = int(x.get("mention_count")) if x.get("mention_count") is not None else None
        mc = max(0, mc) if mc is not None else None
    except (TypeError, ValueError):
        mc = None
    pub = _parse_iso(x.get("published_at")) if x.get("published_at") else None
    return {"title": title, "summary": _s(x.get("summary"), 600), "source_tier": tier, "platform": _s(x.get("platform"), 30),
            "market": mk, "tickers": tickers, "sentiment": sent, "source_url": url, "mention_count": mc,
            "published_at": _iso(pub) if pub else None}


def validate(payload):
    """→ (정리된 본문, 버린 스팸 수, None) | (None, 0, 오류 문구)."""
    if not isinstance(payload, dict):
        return None, 0, "JSON 객체가 필요합니다"
    d = str(payload.get("date") or "")
    try:
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", d):
            raise ValueError
        date.fromisoformat(d)
    except ValueError:
        return None, 0, "date 는 YYYY-MM-DD 형식이어야 합니다"
    slot = payload.get("slot")
    if slot not in SLOT_KEYS:
        return None, 0, f"slot 은 {', '.join(SLOT_KEYS)} 중 하나여야 합니다"
    mk = str(payload.get("market") or "").upper()
    if mk not in ("KR", "US", "ALL"):
        return None, 0, "market 은 KR · US · ALL 중 하나여야 합니다"
    lines = payload.get("summary_lines")
    if not isinstance(lines, list):
        return None, 0, "summary_lines 는 1~5개 문자열 배열이어야 합니다"
    lines = [_s(x, 200) for x in lines if isinstance(x, str) and x.strip()]
    if not 1 <= len(lines) <= MAX_LINES:
        return None, 0, "summary_lines 는 1~5개 문자열 배열이어야 합니다"
    items = payload.get("items")
    if items is None:
        items = []
    if not isinstance(items, list) or len(items) > MAX_ITEMS:
        return None, 0, f"items 는 최대 {MAX_ITEMS}개 배열이어야 합니다"
    out, spam = [], 0
    for x in items:
        it = _clean_item(x, mk)
        if not it:
            continue
        if _is_spam(it) or _is_spam(x if isinstance(x, dict) else {}):
            spam += 1
            continue
        out.append(it)
    return {"date": d, "slot": slot, "market": mk, "summary_lines": lines, "items": out}, spam, None


def ingest(payload, now=None):
    """검증 → 저장(같은 날짜 + 슬롯 덮어쓰기). → (결과 dict, None) | (None, 오류 문구)."""
    body, spam, err = validate(payload)
    if err:
        return None, err
    now = now or _now()
    rec = _iso(now)
    body.update(received_at=rec, dropped_spam=spam)
    prev = _cache_get(_key(body["date"], body["slot"]))           # 같은 날짜 + 슬롯 재전송 → 정정 이력 (조용한 덮어쓰기 방지)
    if isinstance(prev, dict):
        try:
            rev = int(prev.get("revision") or 1) + 1
        except (TypeError, ValueError):
            rev = 2
        body.update(first_received_at=prev.get("first_received_at") or prev.get("received_at") or rec, revision=rev, corrected_at=rec)
    else:
        body.update(first_received_at=rec, revision=1, corrected_at=None)
    kr_fut = _parse_kr_futures(payload.get("kr_futures") if isinstance(payload, dict) else None)   # 선택 필드 · 형식 틀리면 무시
    body["market_snapshot"] = _capture_market_snapshot(now, body["slot"], kr_fut)   # 수신 시점 시세 박제 (실패해도 저장은 계속)
    _apply_official_sources(body["items"])                # Layer 1 공식 출처 (LLM 전 · 실패와 무관하게 유지)
    _verify_official(body["items"], now)                  # Layer 2 공시 대조 + Layer 3 공식 행위 LLM 배치 1회 (실패해도 저장은 계속)
    _cache_put(_key(body["date"], body["slot"]), body, TTL_SLOT)
    day = _cache_get(_day_key(body["date"])) or {"date": body["date"], "slots": {}}
    day.setdefault("slots", {})[body["slot"]] = {"received_at": rec, "market": body["market"], "items": len(body["items"])}
    _cache_put(_day_key(body["date"]), day, TTL_DAY)
    _cache_put("muse_briefing:latest", {"date": body["date"], "slot": body["slot"], "received_at": rec}, TTL_LATEST)
    return {"ok": True, "date": body["date"], "slot": body["slot"], "saved_items": len(body["items"]),
            "dropped_spam": spam, "received_at": rec, "revision": body["revision"]}, None


def _finite(v):
    if isinstance(v, bool) or not isinstance(v, (int, float, str)):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _parse_kr_futures(raw):
    """payload 선택 필드 kr_futures {kospi200|kosdaq150: {value, change_pct}} → 검증된 dict | None.
    value 는 유한 양수, change_pct 는 None 또는 유한 수. 틀린 항목만 버리고 400 으로 막지 않는다."""
    if not isinstance(raw, dict):
        return None
    out = {}
    for key in ("kospi200", "kosdaq150"):
        x = raw.get(key)
        if not isinstance(x, dict):
            continue
        v = _finite(x.get("value"))
        if v is None or v <= 0:
            continue
        c = x.get("change_pct")
        if c is not None:
            c = _finite(c)
            if c is None:
                continue
        out[key] = {"value": round(v, 2), "change_pct": round(c, 2) if c is not None else None}
    return out or None


def _swap_futures(it, value, change_pct, label, symbol, **extra):
    """현물 항목 → 선물 항목 (직전 현물 값은 spot_* 로 보존)."""
    it["spot_value"], it["spot_change_pct"] = it.get("value"), it.get("change_pct")
    it.update(value=value, change_pct=change_pct, label=label, is_futures=True, futures_symbol=symbol)
    for k, v in extra.items():
        if v is not None:
            it[k] = v


def _us_market_closed(now):
    """is_market_open('US', now) 가 False 일 때만 True. 미주입 · 예외면 False(치환 안 함)."""
    fn = D.get("is_market_open")
    if not callable(fn):
        return False
    try:
        return fn("US", now) is False
    except Exception as e:
        _log(f"is_market_open fail: {e}")
        return False


def _apply_us_futures(items, slot, now):
    if slot not in US_FUTURES_SLOTS:
        return
    targets = {it["symbol"]: it for it in items if it.get("symbol") in ("^GSPC", "^IXIC")}
    if not targets or not _us_market_closed(now):
        return
    fn = D.get("us_futures_snapshot")
    if not callable(fn):
        return
    try:
        fut = fn() or {}
    except Exception as e:
        _log(f"us futures fail: {e}")
        return
    for sym, it in targets.items():
        q = fut.get(sym) if isinstance(fut, dict) else None
        if not isinstance(q, dict):
            continue
        v, c = _finite(q.get("value")), q.get("change_pct")
        c = _finite(c) if c is not None else None
        if v is None or v <= 0:
            continue
        label = str(q.get("label") or it.get("label") or "")[:20]
        _swap_futures(it, v, c, label, str(q.get("futures_symbol") or "CME")[:20], delay_min=_finite(q.get("delay_min")))


def _apply_kr_futures(items, slot, kr_futures):
    if slot not in KR_FUTURES_SLOTS or not kr_futures:
        return
    for it in items:
        m = KR_FUTURES_MAP.get(it.get("symbol"))
        q = kr_futures.get(m[0]) if m else None
        if not q:
            continue
        _swap_futures(it, q["value"], q["change_pct"], m[1], m[2],
                      futures_closed=True if slot in KR_FUTURES_CLOSED_SLOTS else None)


def _capture_market_snapshot(now, slot=None, kr_futures=None):
    """수신 시점 6대 지표(홈 시황 캐시) → {as_of, items} | None. 조회 때는 다시 부르지 않는다.
    sa-v251: 미국 정규장 밖 수신이면 S&P 500 · 나스닥 칸을 CME 선물로, 한국은 payload kr_futures 로 치환."""
    fn = D.get("market_snapshot")
    if not callable(fn):
        return None
    try:
        res = fn()
        rows = res.get("indices") if isinstance(res, dict) else None
        items = []
        for r in rows or []:
            if not isinstance(r, dict) or r.get("value") is None:
                continue
            it = {k: r.get(k) for k in SNAP_KEYS}
            try:
                it["value"] = float(it["value"])
                it["change_pct"] = float(it["change_pct"]) if it["change_pct"] is not None else None
            except (TypeError, ValueError):
                continue
            items.append(it)
        if not items:
            return None
        try:
            _apply_us_futures(items, slot, now)
        except Exception as e:
            _log(f"us futures swap fail: {e}")
        try:
            _apply_kr_futures(items, slot, kr_futures)
        except Exception as e:
            _log(f"kr futures swap fail: {e}")
        return {"as_of": _iso(now), "items": items}
    except Exception as e:
        _log(f"market snapshot fail: {e}")
        return None


# ── 단계 · 종목 보강 (DB 만) ────────────────────────────────────────────────────
def _theme_rows():
    """[{id, name, tickers(set), keywords, buzz_ratio}] — theme_news 지표 2분 메모."""
    at, rows = _MEMO["themes"]
    if rows is not None and time.time() - at < 120:
        return rows
    rows = []
    TN = D.get("theme_news")
    if TN is not None:
        try:
            ratio = {t["id"]: t.get("buzz_ratio") for t in TN.board("ALL")}
            for t in TN.themes():
                kws = [k for k in _KW_SPLIT.split(t.get("name") or "") if len(k) >= 2 and k.upper() not in _KW_STOP]
                rows.append({"id": t["id"], "name": t["name"], "tickers": {s.upper() for s in t.get("tickers", [])},
                             "keywords": kws, "buzz_ratio": ratio.get(t["id"])})
        except Exception:
            rows = []
    _MEMO["themes"] = (time.time(), rows)
    return rows


def _theme_hit(it, th):
    if set(it.get("tickers") or []) & th["tickers"]:
        return True
    text = f"{it.get('title', '')} {it.get('summary', '')}"
    return any(k in text for k in th["keywords"])


DISC_HOURS = 48
DISC_PER_RUMOR = 6                                        # 항목 1건당 LLM 에 넘기는 후보 공시 최대
MAX_DISC_ITEMS = 8                                        # Layer 2 (공시 DB 교차 검증) 후보 항목 최대
MAX_NEWS_ITEMS = 10                                       # Layer 3 (1차 공식 행위 분류) 후보 항목 최대

# ── Layer 1: 공식 출처 URL 허용 목록 (차단 규칙이 허용보다 우선, enabled=False 는 판정에 안 씀) ──────────────
OFFICIAL_SOURCES = (
    {"id": "dart", "domain": "dart.fss.or.kr", "paths": ("/dsaf001/main.do",), "query": ("rcpno",), "label": "DART", "enabled": True},
    {"id": "kind", "domain": "kind.krx.co.kr", "paths": ("/common/disclsviewer.do",), "label": "KRX KIND", "enabled": True},
    {"id": "sec_edgar", "domain": "sec.gov", "paths": ("/archives/edgar/data/",), "label": "SEC EDGAR", "enabled": True},
    {"id": "sec_press", "domain": "sec.gov", "paths": ("/newsroom/press-releases/", "/news/press-release/"), "label": "SEC", "enabled": True},
    {"id": "fed", "domain": "federalreserve.gov", "paths": ("/newsevents/pressreleases/",), "label": "Fed", "enabled": True},
    {"id": "bls", "domain": "bls.gov", "paths": ("/news.release/",), "label": "BLS", "enabled": True},
    {"id": "bea", "domain": "bea.gov", "paths": ("/news/",), "label": "BEA", "enabled": True},
    {"id": "treasury", "domain": "treasury.gov", "paths": ("/news/press-releases/",), "label": "美 재무부", "enabled": True},
    {"id": "krx", "domain": "krx.co.kr", "paths": ("/",), "label": "KRX", "enabled": False},
    {"id": "bok", "domain": "bok.or.kr", "paths": ("/",), "label": "한국은행", "enabled": False},
    {"id": "fsc", "domain": "fsc.go.kr", "paths": ("/",), "label": "금융위원회", "enabled": False},
    {"id": "fss", "domain": "fss.or.kr", "paths": ("/",), "label": "금융감독원", "enabled": False},
    {"id": "moef", "domain": "moef.go.kr", "paths": ("/",), "label": "기획재정부", "enabled": False},
    {"id": "nyse", "domain": "nyse.com", "paths": ("/",), "label": "NYSE", "enabled": False},
    {"id": "nasdaqtrader", "domain": "nasdaqtrader.com", "paths": ("/",), "label": "Nasdaq Trader", "enabled": False},
)
OFFICIAL_DENY = (
    ("sec.gov", ("/newsroom/speeches-statements/", "/cgi-bin/")),
    ("federalreserve.gov", ("/newsevents/speech/", "/newsevents/testimony/", "/econres/")),
    ("bea.gov", ("/news/blog",)),
)


def _host_is(host, d):
    return host == d or host.endswith("." + d)


def _official_source(url):
    """공식 1차 출처 URL 이면 {"domain", "rule", "label"}, 아니면 None. 주소 조작(사용자 정보 · 역슬래시 · 접미 도메인 · 경로 이탈)은 미통과."""
    try:
        from urllib.parse import urlparse, parse_qs
        u = str(url or "").strip()
        if not u or "\\" in u:
            return None
        p = urlparse(u)
        if p.scheme.lower() not in ("http", "https"):
            return None
        if p.username or p.password or "@" in p.netloc or "\\" in p.netloc:
            return None
        host = (p.hostname or "").rstrip(".").lower()
        if not host:
            return None
        p.port                                                   # 잘못된 포트면 ValueError → 미통과
        path = (p.path or "/").lower()
        if ".." in path or "%2e" in path:
            return None
        for d, prefixes in OFFICIAL_DENY:
            if _host_is(host, d) and any(path.startswith(x) for x in prefixes):
                return None
        qs = None
        for r in OFFICIAL_SOURCES:
            if not r.get("enabled") or not _host_is(host, r["domain"]):
                continue
            if not any(path.startswith(x) for x in r["paths"]):
                continue
            if r.get("query"):
                if qs is None:
                    qs = {k.lower(): v for k, v in parse_qs(p.query).items()}
                if not all(any(s.strip() for s in qs.get(k, [])) for k in r["query"]):
                    continue
            return {"domain": host, "rule": r["id"], "label": r["label"]}
    except Exception:
        return None
    return None


def _apply_official_sources(items):
    """Layer 1: LLM 호출 전에 공식 발표 tier · 공식 출처 URL 항목에 official_evidence 를 바로 저장 (LLM 실패와 무관하게 유지)."""
    n = 0
    for it in items:
        if it.get("source_tier") == "official":
            it["official_evidence"] = {"kind": "source_official", "label": "공식 발표"}
            n += 1
            continue
        m = _official_source(it.get("source_url"))
        if m:
            it["official_evidence"] = {"kind": "official_url", "domain": m["domain"], "rule": m["rule"], "label": m["label"]}
            n += 1
    return n


# ── 키워드 2단계 필터 ──────────────────────────────────────────────────────────
PRE_BLOCK_KW = ("추진설", "소식통", "루머", "찌라시", "reportedly", "sources say", "people familiar", "rumor")
POST_BLOCK_KW = PRE_BLOCK_KW + ("검토", "추진", "전망", "관측", "기대감", "우려", "가능성", "저울질", "유력", "목표주가", "투자의견",
                                "plans to", "planning to", "considering", "in talks", "mulls", "weighs", "analyst", "price target")
POST_BLOCK_KW_PENDING = ("예정", "expected to", "scheduled to")          # earnings · filing 만 추가 차단
_HANGUL = re.compile(r"[가-힣]")


def _kw_hit(text, kws):
    """한국어 키워드는 부분 문자열, 영어는 소문자 · 공백 정규화 뒤 단어 시작 경계 접두 일치 (rumor → rumors · rumored)."""
    raw = str(text or "")
    norm = re.sub(r"\s+", " ", raw.lower())
    for kw in kws:
        if _HANGUL.search(kw):
            if kw in raw:
                return True
        elif re.search(r"\b" + re.escape(kw.lower()), norm):
            return True
    return False


OFFICIAL_EVENT_ACTORS = {
    "earnings": ("company",),
    "filing": ("company",),
    "exchange": ("exchange", "index_provider"),
    "policy": ("central_bank", "government", "regulator"),
}
OFFICIAL_EVENT_LABEL = {"earnings": "실적 발표", "filing": "발행·공시", "exchange": "거래소 조치", "policy": "정책 발표"}

VERIFY_SYSTEM = (
    "너는 증권 공시 · 공식 발표 검증관이다. 두 가지를 엄격하게 판정한다.\n"
    "[A] disclosure_candidates: 각 기사/루머가 후보 공시 중 하나와 '실제로 동일한 사건을 공식 확인하는' 공시인지. "
    "같은 종목 · 같은 키워드라도 공시 주제가 다르거나 핵심 주장을 뒷받침하지 않으면 일치가 아니다. "
    "disclosure_id 는 그 항목의 후보 목록에 있는 id 만 쓴다.\n"
    "[B] news_candidates: 기사가 '이미 일어난 1차 공식 행위'(회사의 실적 발표 · 공시 · 증권 발행, 거래소 · 지수 산출 기관의 조치, "
    "중앙은행 · 정부 · 규제기관의 정책 발표)를 보도하는지. 계획 · 검토 · 전망 · 루머 · 애널리스트 의견 · 목표주가 · 시장 반응 해설은 아니다.\n"
    "- actor 는 company · exchange · index_provider · central_bank · government · regulator · analyst · media · other 중 하나.\n"
    "- event_type 은 earnings · filing · exchange · policy · other 중 하나.\n"
    "- 확신이 없으면 출력하지 않는다. match: false · is_official: false 항목은 출력하지 않는다(응답에 없는 idx 는 기권).\n"
    "- reason 은 40자 이내 한 줄.\n"
    '- JSON 만 출력: {"disclosure_matches": [{"idx": 0, "match": true, "disclosure_id": 123, "reason": "근거"}], '
    '"official_events": [{"idx": 3, "is_official": true, "actor": "company", "event_type": "filing", "reason": "근거"}]}'
)


def _disc_rows(tickers, now):
    """최근 48시간 공시 (DB 1회) → [row]. 실패 · 미주입이면 []."""
    M = D.get("Disclosure")
    if M is None or not tickers:
        return []
    try:
        since = (now - timedelta(hours=DISC_HOURS)).astimezone(timezone.utc).replace(tzinfo=None)   # disclosed_at 은 UTC naive
        return M.query.filter(M.ticker.in_(list(tickers)), M.disclosed_at >= since).all()
    except Exception as e:
        _log(f"disclosure query {type(e).__name__}: {e}")
        try:
            D["db"].session.rollback()
        except Exception:
            pass
        return []


def _log(msg):
    try:
        D["app"].logger.warning(f"[MUSE] {msg}")
    except Exception:
        pass


def _pub_key(it):
    return str(it.get("published_at") or "")


def _official_candidates(items, now):
    """→ (disclosure_cand {idx: {id: row}}, disc_payload, news_idx set, news_payload). Layer 1 통과 항목은 둘 다 제외."""
    pool = [(i, it) for i, it in enumerate(items) if not it.get("official_evidence")]
    # Layer 2: 티커 있는 sns_rumor · news ↔ 최근 48시간 공시
    l2 = [(i, it) for i, it in pool if it.get("source_tier") in ("sns_rumor", "news") and it.get("tickers")]
    by_t = {}
    if l2:
        for r in _disc_rows({t for _, it in l2 for t in it["tickers"]}, now):
            by_t.setdefault(r.ticker, []).append(r)
    rows = []
    for i, it in l2:
        allds = {r.id: r for t in it["tickers"] for r in by_t.get(t, [])}
        if not allds:
            continue
        ds = sorted(allds.values(), key=lambda r: r.disclosed_at or datetime.min, reverse=True)
        rows.append((i, it, len(ds), ds[:DISC_PER_RUMOR]))
    if len(rows) > MAX_DISC_ITEMS:
        rows.sort(key=lambda x: (x[2], _pub_key(x[1]), x[3][0].disclosed_at or datetime.min), reverse=True)
        _log(f"verify: 공시 대조 후보 {len(rows)}건 중 {len(rows) - MAX_DISC_ITEMS}건 제외 (상한 {MAX_DISC_ITEMS})")
        rows = rows[:MAX_DISC_ITEMS]
    cand, disc_payload = {}, []
    for i, it, _, ds in sorted(rows, key=lambda x: x[0]):
        cand[i] = {r.id: r for r in ds}
        disc_payload.append({"idx": i, "item": {"title": it.get("title", ""), "summary": it.get("summary", ""),
                                                "tickers": it["tickers"], "source_tier": it.get("source_tier")},
                             "disclosures": [{"id": r.id, "ticker": r.ticker, "source": r.source, "category": r.category,
                                              "title": (r.title or "")[:200], "summary": (r.summary or "")[:300]} for r in ds]})
    # Layer 3: news 만 (sns_rumor 절대 제외) · 1단계 사전 키워드 차단
    l3 = [(i, it) for i, it in pool if it.get("source_tier") == "news"
          and not _kw_hit(f"{it.get('title', '')} {it.get('summary', '')}", PRE_BLOCK_KW)]
    if len(l3) > MAX_NEWS_ITEMS:
        l3 = sorted(l3, key=lambda x: _pub_key(x[1]), reverse=True)
        _log(f"verify: 공식 행위 후보 {len(l3)}건 중 {len(l3) - MAX_NEWS_ITEMS}건 제외 (상한 {MAX_NEWS_ITEMS})")
        l3 = sorted(l3[:MAX_NEWS_ITEMS], key=lambda x: x[0])
    news_payload = [{"idx": i, "title": it.get("title", ""), "summary": it.get("summary", ""), "tickers": it.get("tickers") or [],
                     "platform": it.get("platform", "")} for i, it in l3]
    return cand, disc_payload, {i for i, _ in l3}, news_payload


def _accept_disclosure(items, cand, m):
    if not isinstance(m, dict) or m.get("match") is not True:
        return False
    try:
        idx, did = int(m.get("idx")), int(m.get("disclosure_id"))
    except (TypeError, ValueError):
        return False
    r = (cand.get(idx) or {}).get(did)
    if r is None:                                                    # 보낸 후보에 없는 항목 · 공시 id → 무시
        return False
    items[idx]["verified_disclosure"] = {"id": r.id, "source": r.source, "category": r.category,
                                         "title": (r.title or "")[:160], "source_url": r.source_url or "",
                                         "reason": str(m.get("reason") or "")[:60]}
    return True


def _accept_official(items, news_idx, m):
    if not isinstance(m, dict) or m.get("is_official") is not True:
        return False
    try:
        idx = int(m.get("idx"))
    except (TypeError, ValueError):
        return False
    if idx not in news_idx or not 0 <= idx < len(items):
        return False
    it = items[idx]
    if it.get("source_tier") != "news" or it.get("official_evidence") or it.get("verified_disclosure"):
        return False                                                 # Layer 1 > 2 > 3 · sns_rumor 승격 금지
    ev, actor = m.get("event_type"), m.get("actor")
    if ev not in OFFICIAL_EVENT_ACTORS or actor not in OFFICIAL_EVENT_ACTORS[ev]:
        return False
    reason = m.get("reason")
    reason = reason if isinstance(reason, str) else ""
    if _kw_hit(reason, POST_BLOCK_KW) or (ev in ("earnings", "filing") and _kw_hit(reason, POST_BLOCK_KW_PENDING)):
        return False
    it["official_event"] = {"kind": "reported_official", "event_type": ev, "actor": actor,
                            "label": OFFICIAL_EVENT_LABEL[ev], "reason": reason[:60]}
    return True


def _verify_official(items, now):
    """수신 때만: Layer 2 (sns_rumor · news ↔ 48시간 공시 같은 사건) + Layer 3 (news 의 1차 공식 행위) 를 LLM 배치 1회로 판정.
    후보 0 · ai_json 없음 · 실패 · 형식 오류면 승격 없이 끝냄 (Layer 1 결과는 그대로). → 채택 건수."""
    try:
        if not D.get("ai_json"):
            return 0
        cand, disc_payload, news_idx, news_payload = _official_candidates(items, now)
        if not disc_payload and not news_payload:
            return 0
        import json
        user = ("다음 후보를 판정하라. 일치 · 공식 행위로 확신하는 항목만 출력한다.\n"
                + json.dumps({"disclosure_candidates": disc_payload, "news_candidates": news_payload}, ensure_ascii=False))
        res = D["ai_json"](VERIFY_SYSTEM, user, max_tokens=1200, label="muse_official_verify", temperature=0.0, tier="fast")
        if not isinstance(res, dict):
            _log("verify: LLM 응답 없음/형식 오류 → Layer 2 · 3 승격 없이 저장")
            return 0
        dm, oe = res.get("disclosure_matches"), res.get("official_events")
        if not isinstance(dm, list) and not isinstance(oe, list):
            _log("verify: LLM 응답 키 없음 → Layer 2 · 3 승격 없이 저장")
            return 0
        n = 0
        for m in dm if isinstance(dm, list) else []:
            n += _accept_disclosure(items, cand, m)
        for m in oe if isinstance(oe, list) else []:
            n += _accept_official(items, news_idx, m)
        return n
    except Exception as e:
        _log(f"verify {type(e).__name__}: {e}")
        return 0


def _verify_disclosures(items, now):
    """하위 호환 별칭 (sa-v218 이름)."""
    return _verify_official(items, now)


def _snap(tickers):
    M = D.get("Snapshot")
    if M is None or not tickers:
        return {}
    try:
        return {r.ticker: r for r in M.query.filter(M.ticker.in_(list(tickers))).all()}
    except Exception:
        return {}


def _r(v, n=2):
    return round(float(v), n) if v is not None else None


def _enrich(items, now, themes=None, ref_time=None):
    """항목마다 stage · stage_label · matched_disclosure · matched_theme · enriched_tickers · is_stale (원본은 그대로).
    ref_time: 신선도 기준 시각(브리핑 수신 시각), 없으면 now."""
    ref = ref_time or now
    allt = {t for it in items for t in it.get("tickers") or []}
    snap = _snap(allt)
    hot = [t for t in (themes if themes is not None else _theme_rows())
           if t.get("buzz_ratio") is not None and t["buzz_ratio"] >= THEME_MIN_RATIO]
    out = []
    for it in items:
        x = dict(it)
        stage = TIERS.get(it.get("source_tier"), "s2")
        x["matched_disclosure"], x["matched_theme"], x["official_meta"] = None, None, None
        ev, vd, oe = (x.pop(k, None) for k in ("official_evidence", "verified_disclosure", "official_event"))   # 내부 판정 키는 응답에서 숨김
        if isinstance(ev, dict):                                         # Layer 1 공식 출처 URL · 공식 발표 tier
            stage = "s3"
            x["official_meta"] = {"origin": "direct", "event_type": None, "label": ev.get("label") or "공식 출처", "reason": None}
        elif isinstance(vd, dict) and vd.get("title"):                   # Layer 2 수신 때 LLM 이 같은 사건으로 판정한 공시 (조회 때 외부 호출 0)
            stage, x["matched_disclosure"] = "s3", vd
            x["official_meta"] = {"origin": "db_disclosure", "event_type": vd.get("category"), "label": vd.get("source") or "공시",
                                  "reason": vd.get("reason")}
        elif isinstance(oe, dict) and it.get("source_tier") == "news":   # Layer 3 보도된 1차 공식 행위
            stage = "s3"
            x["official_meta"] = {"origin": "reported", "event_type": oe.get("event_type"), "label": oe.get("label") or "공식 행위",
                                  "reason": oe.get("reason")}
        elif stage == "s1":
            th = next((t for t in hot if _theme_hit(it, t)), None)
            if th:
                stage, x["matched_theme"] = "s2", {"id": th["id"], "name": th["name"], "buzz_ratio": th["buzz_ratio"]}
        x["stage"], x["stage_label"] = stage, STAGE_LABEL[stage]
        pub = _parse_iso(it.get("published_at")) if it.get("published_at") else None
        hrs = (ref - pub).total_seconds() / 3600 if pub else None
        x["is_stale"] = bool(hrs is not None and hrs >= STALE_HOURS)
        x["stale_hours"] = int(hrs) if x["is_stale"] else None
        ets = []
        for t in it.get("tickers") or []:
            r = snap.get(t)
            if not r:
                ets.append({"ticker": t, "name": None, "change_pct": None, "vol_ratio": None, "above_ma20": None, "tags": []})
                continue
            vr, ch = r.volume_ratio, r.change_pct
            tags = []
            if vr is not None and vr >= VOL_FLOW:
                tags.append("수급 동반")
            elif vr is not None and vr < VOL_COLD and stage == "s1":
                tags.append("관심만 과열")
            if ch is not None and ch <= DROP_WARN:
                tags.append("변동성 주의")
            above = (r.price > r.ma20) if (r.price is not None and r.ma20) else None
            ets.append({"ticker": t, "name": r.name or t, "change_pct": _r(ch), "vol_ratio": _r(vr), "above_ma20": above, "tags": tags})
        x["enriched_tickers"] = ets
        out.append(x)
    return out


# ── 조회 ──────────────────────────────────────────────────────────────────────
def slots_status(d):
    day = (_cache_get(_day_key(d)) or {}).get("slots") or {}
    return [dict(slot_meta(k, d), received=k in day, received_at=(day.get(k) or {}).get("received_at"),
                 market=(day.get(k) or {}).get("market")) for k in SLOT_KEYS]


def get_briefing(d=None, slot=None, now=None):
    now = now or _now()
    if d is None:
        latest = _cache_get("muse_briefing:latest") or {}
        d = latest.get("date") or str(kst_today(now))
        if slot is None:
            slot = latest.get("slot")
    st = slots_status(d)
    if slot is None:                                             # 날짜만 → 그날 가장 늦게 받은 슬롯
        got = [s for s in st if s["received"]]
        slot = max(got, key=lambda s: s["received_at"] or "")["slot"] if got else None
    base = {"date": d, "slot": slot, "slots": [slot_meta(k, d) for k in SLOT_KEYS], "slots_status": st}
    body = _cache_get(_key(d, slot)) if slot in SLOT_KEYS else None
    if not body:
        return dict(base, available=False)
    items = _enrich(body.get("items") or [], now, ref_time=_parse_iso(body.get("received_at")) or now)
    counts = {k: sum(1 for x in items if x["stage"] == k) for k in STAGE_LABEL}
    return dict(base, available=True, slot_label=SLOT_META[slot]["label"], slot_time=slot_time(slot, d),
                market=body.get("market"), summary_lines=body.get("summary_lines") or [], items=items,
                stage_counts=counts, received_at=body.get("received_at"), dropped_spam=body.get("dropped_spam", 0),
                market_snapshot=body.get("market_snapshot"),
                first_received_at=body.get("first_received_at") or body.get("received_at"),
                revision=_rev(body.get("revision")), corrected_at=body.get("corrected_at"))


def _rev(v):
    try:
        return max(1, int(v or 1))
    except (TypeError, ValueError):
        return 1


def _recent_items(hours, now):
    """최근 hours 시간 안에 받은(또는 발행된) 항목 + 시각 · 슬롯 — 제목 중복은 최신 1건."""
    since = now - timedelta(hours=hours)
    seen, out = set(), []
    today = kst_today(now)
    for back in range(hours // 24 + 2):
        d = str(today - timedelta(days=back))
        day = (_cache_get(_day_key(d)) or {}).get("slots") or {}
        for slot in day:
            body = _cache_get(_key(d, slot))
            if not body:
                continue
            rec = body.get("received_at")
            for it in body.get("items") or []:
                ts = _parse_iso(it.get("published_at") or rec)
                if not ts or ts < since:
                    continue
                out.append(dict(it, at=_iso(ts), date=d, slot=slot, slot_label=SLOT_META.get(slot, {}).get("label")))
    out.sort(key=lambda x: x["at"], reverse=True)
    res = []
    for x in out:
        k = re.sub(r"\W+", "", x["title"]).lower()
        if k in seen:
            continue
        seen.add(k)
        res.append(x)
    return res


def get_sns_feed(hours=48, now=None):
    now = now or _now()
    items = [x for x in _enrich(_recent_items(hours, now), now) if x["stage"] in ("s1", "s2")]
    return {"hours": hours, "items": items, "count": len(items), "spam_filter": True}


def sns_tags_for_themes(theme_items, now=None):
    """테마 급증 행에 `sns_badge` — 최근 24시간 SNS 발(source_tier sns_rumor, 공시로 확인된 s3 제외) 항목이 테마 종목 · 이름과 겹치면
    테마가 아직 평소 1.5배 미만이면 'SNS 선행 포착', 1.5배↑로 같이 급증 중이면 'SNS 동시 화제'. 원본 리스트를 고쳐 돌려준다."""
    for t in theme_items:
        t.setdefault("sns_badge", None)
    try:
        now = now or _now()
        raw = [x for x in _recent_items(24, now) if x.get("source_tier") == "sns_rumor"]
        if not raw or not theme_items:
            return theme_items
        tick = {t["id"]: {s.upper() for s in t.get("tickers", [])} for t in (D["theme_news"].themes() if D.get("theme_news") else [])}
        rows = []
        for t in theme_items:
            kws = [k for k in _KW_SPLIT.split(t.get("name") or "") if len(k) >= 2 and k.upper() not in _KW_STOP]
            tks = tick.get(t.get("id")) or {(s.get("ticker") or "").upper() for s in t.get("stocks") or []}
            rows.append({"id": t.get("id"), "name": t.get("name"), "tickers": tks, "keywords": kws, "buzz_ratio": t.get("buzz_ratio")})
        items = [x for x in _enrich(raw, now, themes=rows) if x["stage"] in ("s1", "s2")]
        for t, th in zip(theme_items, rows):
            hits = [x for x in items if _theme_hit(x, th)]
            if not hits:
                continue
            hot = th["buzz_ratio"] is not None and th["buzz_ratio"] >= THEME_MIN_RATIO
            t["sns_badge"] = "SNS 동시 화제" if hot else "SNS 선행 포착"
    except Exception:
        pass
    return theme_items
