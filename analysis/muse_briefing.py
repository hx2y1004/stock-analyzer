"""시황 브리핑 (발굴 > 시황 · 뉴스 > 시황 브리핑 · SNS 선행) — 외부 시황 봇이 Webhook 으로 보내는 하루 6회 브리핑.

- 새 스레드 · 외부 호출 0. 받은 본문은 AiCache 에만 저장(새 테이블 · 마이그레이션 없음).
- `ingest(payload)` 가 검증 · 리딩방/광고 스팸 제거 후 `muse_briefing:{date}:{slot}` 에 덮어쓰기(같은 날짜 + 슬롯 upsert),
  `muse_briefing:day:{date}` 에 슬롯 목록, `muse_briefing:latest` 에 마지막 수신을 남긴다.
- 조회(`get_briefing` · `get_sns_feed`) 때 DB 만으로 단계(s1 SNS 선행 → s2 뉴스 확산 → s3 공식 확인)를 다시 매기고
  종목 칩에 스냅샷 시세 · 거래량 배수 · 수급 태그를 붙인다.
"""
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
    ("us_pre", "미국 장전", "22:30"),
    ("us_close", "미국 마감", "06:30"),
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
    _cache_put(_key(body["date"], body["slot"]), body, TTL_SLOT)
    day = _cache_get(_day_key(body["date"])) or {"date": body["date"], "slots": {}}
    day.setdefault("slots", {})[body["slot"]] = {"received_at": rec, "market": body["market"], "items": len(body["items"])}
    _cache_put(_day_key(body["date"]), day, TTL_DAY)
    _cache_put("muse_briefing:latest", {"date": body["date"], "slot": body["slot"], "received_at": rec}, TTL_LATEST)
    return {"ok": True, "date": body["date"], "slot": body["slot"], "saved_items": len(body["items"]),
            "dropped_spam": spam, "received_at": rec}, None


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


def _disclosed(tickers, now):
    M = D.get("Disclosure")
    if M is None or not tickers:
        return set()
    try:
        since = (now - timedelta(hours=48)).replace(tzinfo=None)
        q = M.query.with_entities(M.ticker).filter(M.ticker.in_(list(tickers)), M.disclosed_at >= since)
        return {r[0] for r in q.all()}
    except Exception:
        return set()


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


def _enrich(items, now, themes=None):
    """항목마다 stage · stage_label · matched_disclosure · matched_theme · enriched_tickers (원본은 그대로)."""
    allt = {t for it in items for t in it.get("tickers") or []}
    disc = _disclosed(allt, now)
    snap = _snap(allt)
    hot = [t for t in (themes if themes is not None else _theme_rows())
           if t.get("buzz_ratio") is not None and t["buzz_ratio"] >= THEME_MIN_RATIO]
    out = []
    for it in items:
        x = dict(it)
        stage = TIERS.get(it.get("source_tier"), "s2")
        x["matched_disclosure"], x["matched_theme"] = False, None
        if stage == "s1":
            if set(it.get("tickers") or []) & disc:
                stage, x["matched_disclosure"] = "s3", True
            else:
                th = next((t for t in hot if _theme_hit(it, t)), None)
                if th:
                    stage, x["matched_theme"] = "s2", {"id": th["id"], "name": th["name"], "buzz_ratio": th["buzz_ratio"]}
        x["stage"], x["stage_label"] = stage, STAGE_LABEL[stage]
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
    return [dict(SLOT_META[k], received=k in day, received_at=(day.get(k) or {}).get("received_at"),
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
    base = {"date": d, "slot": slot, "slots": [SLOT_META[k] for k in SLOT_KEYS], "slots_status": st}
    body = _cache_get(_key(d, slot)) if slot in SLOT_KEYS else None
    if not body:
        return dict(base, available=False)
    items = _enrich(body.get("items") or [], now)
    counts = {k: sum(1 for x in items if x["stage"] == k) for k in STAGE_LABEL}
    return dict(base, available=True, slot_label=SLOT_META[slot]["label"], slot_time=SLOT_META[slot]["time"],
                market=body.get("market"), summary_lines=body.get("summary_lines") or [], items=items,
                stage_counts=counts, received_at=body.get("received_at"), dropped_spam=body.get("dropped_spam", 0))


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
