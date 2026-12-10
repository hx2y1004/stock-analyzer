"""테마 뉴스 급증 레이더 (발굴 > 테마 뉴스). 새 스레드 없음 — 스크리너 순환 스레드가 tick() 을 부른다.

수집: Google News RSS 단독 (한국 hl=ko · 미국 hl=en-US, 검색어 + when:1d). 키 · 유료 API 없음.
  호출 사이 25초(테마당 20~30초 간격)로 1건씩, 같은 테마는 2시간마다 1번 (약 2시간에 1바퀴, 버스트 호출 없음).
  최근 24시간 기사만 · 제목 정규화(언론사 · 특수문자 제거 후 앞 16자 또는 핵심 토큰 겹침)로 복붙 보도자료 중복 제거.
  429 · 차단 응답이면 1시간 백오프(그동안 수집 전체 쉼) · 직전 DB 값 유지.
과거 백필(1회성, 같은 순환 안 · 새 스레드 없음): 오늘 수집할 테마가 없는 회차에만, 직전 평일(월~금) 7일 중
  DB 에 줄이 없는 (테마, 날짜) 1건을 `after:{D-1} before:{D+1}` 로 조회 → 건수만 저장(헤드라인 []).
  Google 의 after/before 는 경계 날짜를 빼므로(exclusive) 하루 D 를 받으려면 앞뒤 하루씩 넓혀 쓴다.
  이미 줄이 있으면 다시 안 부른다 — 다 채우면 추가 호출 0건 (31테마 × 7일 ≈ 217건, 25초 간격 약 1.5시간).
저장: theme_news_daily (theme_id, stat_date KST) UPSERT — count_24h · 헤드라인 3건 · 소스.
지표(DB 만, 외부 호출 0): 평일 7일 평균(오늘 제외 · 월~금 · 최대 7일) · buzz_ratio = count / max(평균, 3.0) ·
  전날 대비 · 대표주 평균 등락률(screener_snapshots) → 재료 성격(재료 급등 / 약세 주의 / 관심 집중).
"""
import html
import json
import os
import re
import threading
import time
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import quote
from xml.etree import ElementTree as ET

D = {}                                   # app, db, Snapshot, requests(테스트에서 바꿔 끼움)
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KST = timezone(timedelta(hours=9))

THEME_INTERVAL = 25.0                    # Google RSS 호출 사이 최소 간격(초) — 테마당 20~30초
THEME_REFRESH = 2 * 3600                 # 같은 테마는 2시간마다 1번
BACKOFF_SEC = 3600                       # Google RSS 429 · 차단 → 1시간 쉼
DENOM_FLOOR = 3.0                        # buzz_ratio 분모 하한 (기사 몇 건으로 배수가 과장되지 않게)
MIN_HISTORY = 3                          # 평일 누적 3일 미만이면 '수집 중'
BUZZ_HOT = 2.0                           # 재료 성격 판정 기준 배수
MOOD_CHG = 1.5                           # 대표주 평균 등락률 ±1.5%
PROMPT_BUZZ = 2.5                        # AI 프롬프트 1줄 기준 배수
HTTP_TIMEOUT = 8
BACKFILL_DAYS = 7                        # 직전 평일 7일 (compute 의 평일 7일 평균과 같은 창)
BACKFILL_MAX_TRY = 3                     # 같은 (테마, 날짜) 일반 오류 3번이면 이번 프로세스에선 포기
BACKFILL_SOURCE = "google_rss_backfill"

_state = {"last_call": 0.0, "google_backoff_until": 0.0, "last_error": None, "last_error_at": None,
          "last_ok": None, "last_theme": None, "last_source": None, "calls": 0, "errors": 0,
          "backfill_left": None, "backfill_done_for": None, "backfill_calls": 0}
_BF_TRIES = {}                           # {(theme_id, 'YYYY-MM-DD'): 실패 횟수}
_LOCK = threading.Lock()
_CACHE = {"themes": None, "metrics": {}, "metrics_ts": 0.0}


def init(deps):
    D.update(deps)


def log(msg):
    try:
        D["app"].logger.info(f"[THEME] {msg}")
    except Exception:
        print(f"[THEME] {msg}")


# ── 테마 사전 ──────────────────────────────────────────────────────────────────
def themes():
    if _CACHE["themes"] is None:
        try:
            with open(os.path.join(HERE, "data", "theme_universe.json"), encoding="utf-8") as f:
                _CACHE["themes"] = json.load(f).get("themes") or []
        except Exception:
            _CACHE["themes"] = []
    return _CACHE["themes"]


def themes_of(ticker):
    t = (ticker or "").upper()
    return [x for x in themes() if t in [s.upper() for s in x.get("tickers", [])]]


# ── 제목 정규화 · 중복 제거 ─────────────────────────────────────────────────────
_PRESS_TAIL = re.compile(r"\s+[-–—|]\s+[^-–—|]{1,40}$")         # 'Title - 언론사' (Google RSS)
_BRACKET = re.compile(r"[\[\(【〈<][^\]\)】〉>]{0,20}[\]\)】〉>]")     # [단독] (종합) 【속보】
_NONWORD = re.compile(r"[^0-9a-zA-Z가-힣]+")
_STOP = {"the", "a", "an", "of", "to", "in", "on", "for", "and", "with", "at", "by", "is", "as"}


def clean_title(t):
    t = html.unescape(re.sub(r"<[^>]+>", "", t or "")).strip()
    return re.sub(r"\s+", " ", t)


def norm_title(t):
    """중복 판정용 키: 언론사 꼬리 · 괄호 머리말 · 특수문자 제거, 소문자, 공백 없앰."""
    t = _PRESS_TAIL.sub("", clean_title(t))
    t = _BRACKET.sub(" ", t)
    return _NONWORD.sub("", t).lower()


def tokens(t):
    t = _PRESS_TAIL.sub("", clean_title(t))
    t = _BRACKET.sub(" ", t)
    return {w for w in _NONWORD.sub(" ", t).lower().split() if len(w) >= 2 and w not in _STOP}


def dedupe(items):
    """같은 보도자료 복붙 제거: 정규화한 제목 앞 16자가 같거나 핵심 토큰이 70% 이상 겹치면 같은 기사."""
    out, keys, toks = [], set(), []
    for it in items:
        k = norm_title(it.get("title"))[:16]
        if not k:
            continue
        tk = tokens(it.get("title"))
        dup = k in keys
        if not dup and len(tk) >= 3:
            for o in toks:
                if o and len(tk & o) / max(1, min(len(tk), len(o))) >= 0.7:
                    dup = True
                    break
        if dup:
            continue
        keys.add(k)
        toks.append(tk)
        out.append(it)
    return out


# ── 파서 ───────────────────────────────────────────────────────────────────────
def _parse_dt(s):
    try:
        dt = parsedate_to_datetime(s)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def parse_rss(xml_text, now, start=None, end=None):
    """Google News RSS XML → [{title, link, pub}]. 기본은 최근 24시간, start · end(aware datetime)를 주면 그 구간."""
    start = start or (now - timedelta(hours=24))
    end = end or (now + timedelta(minutes=10))
    out = []
    try:
        root = ET.fromstring(xml_text)
    except Exception:
        return out
    for it in root.iter("item"):
        dt = _parse_dt((it.findtext("pubDate") or "").strip())
        if not dt or not (start <= dt <= end):
            continue
        out.append({"title": clean_title(it.findtext("title")), "link": (it.findtext("link") or "").strip(),
                    "pub": dt.astimezone(KST).isoformat(timespec="minutes")})
    return out


# ── 수집 ───────────────────────────────────────────────────────────────────────
def google_url(query, market):
    q = quote(f"{query} when:1d")
    if market == "KR":
        return f"https://news.google.com/rss/search?q={q}&hl=ko&gl=KR&ceid=KR:ko"
    return f"https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en"


def google_day_url(query, market, day):
    """과거 하루 D: after/before 는 경계 날짜 제외라 after:{D-1} before:{D+1}."""
    q = quote(f"{query} after:{day - timedelta(days=1)} before:{day + timedelta(days=1)}")
    if market == "KR":
        return f"https://news.google.com/rss/search?q={q}&hl=ko&gl=KR&ceid=KR:ko"
    return f"https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en"


def weekdays_before(today, n=BACKFILL_DAYS):
    """today(제외) 직전 평일 n일, 최신 → 과거."""
    out, d = [], today
    while len(out) < n:
        d -= timedelta(days=1)
        if d.weekday() < 5:
            out.append(d)
    return out


def missing_backfill(theme_ids, have, today, n=BACKFILL_DAYS):
    """have: {(theme_id, 'YYYY-MM-DD')} DB 에 이미 있는 줄. → 누락 [(theme_id, date)] 최신 날짜부터(모든 테마의 어제 → 그제 …).
    최신부터 채워야 평일 3일(MIN_HISTORY)이 빨리 모여 '수집 중'이 먼저 풀린다."""
    return [(tid, d) for d in weekdays_before(today, n) for tid in theme_ids if (tid, str(d)) not in have]


def _err(msg):
    _state["last_error"], _state["last_error_at"] = str(msg)[:300], datetime.utcnow().isoformat() + "Z"
    _state["errors"] += 1


def _get_rss(url, label):
    """RSS 본문 | None. 429 · 503 · /sorry/ · 'unusual traffic' 이면 1시간 백오프(오늘 수집 · 백필 공통)."""
    req = D.get("requests")
    if req is None:
        import requests as req
    if time.time() < _state["google_backoff_until"]:
        return None
    try:
        r = req.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=HTTP_TIMEOUT)
        _state["calls"] += 1
        body = r.text or ""
        blocked = r.status_code == 429 or r.status_code == 503 or "/sorry/" in (getattr(r, "url", "") or "") \
            or ("unusual traffic" in body.lower())
        if blocked:
            _state["google_backoff_until"] = time.time() + BACKOFF_SEC
            _err(f"google_rss 차단(HTTP {r.status_code}) → 1시간 백오프 ({label})")
            return None
        if r.status_code != 200:
            _err(f"google_rss HTTP {r.status_code} ({label})")
            return None
        return body
    except Exception as e:
        _err(f"google_rss {type(e).__name__}: {e}")
        return None


def fetch_theme(theme, now=None):
    """Google News RSS 1회 → (count, headlines[≤3], "google_rss") | None (실패 · 백오프 중 — 이전 DB 값 유지)."""
    now = now or datetime.now(timezone.utc)
    body = _get_rss(google_url(theme["query"], theme["market"]), theme["id"])
    if body is None:
        return None
    items = dedupe(sorted(parse_rss(body, now), key=lambda x: x["pub"], reverse=True))
    return len(items), items[:3], "google_rss"


def fetch_day(theme, day, now=None):
    """과거 하루 건수 1회 → count | None. 발행 시각이 D 앞뒤 하루(KST) 밖인 항목은 버린다
    (검색 연산자가 무시돼 최신 기사가 오는 경우 대비 — 시간대 해석 차이는 하루 여유로 흡수)."""
    now = now or datetime.now(timezone.utc)
    body = _get_rss(google_day_url(theme["query"], theme["market"], day), f"{theme['id']} {day}")
    if body is None:
        return None
    start = datetime(day.year, day.month, day.day, tzinfo=KST) - timedelta(days=1)
    items = parse_rss(body, now, start=start, end=start + timedelta(days=3))
    return len(dedupe(sorted(items, key=lambda x: x["pub"], reverse=True)))


# ── 저장 ───────────────────────────────────────────────────────────────────────
DDL = ("CREATE TABLE IF NOT EXISTS theme_news_daily ("
       "theme_id TEXT NOT NULL, market TEXT NOT NULL, stat_date TEXT NOT NULL, count_24h INTEGER, "
       "headlines_json TEXT, source TEXT, updated_at TIMESTAMP, PRIMARY KEY (theme_id, stat_date))")


def ensure_table():
    from sqlalchemy import text
    with D["db"].engine.begin() as c:
        c.execute(text(DDL))


def kst_today(now=None):
    return (now or datetime.now(timezone.utc)).astimezone(KST).date()


def upsert(theme_id, market, stat_date, count, headlines, source, now=None):
    """(theme_id, stat_date) 하루 1줄 — PostgreSQL · SQLite 공통 ON CONFLICT."""
    from sqlalchemy import text
    db = D["db"]
    db.session.execute(text(
        "INSERT INTO theme_news_daily (theme_id, market, stat_date, count_24h, headlines_json, source, updated_at) "
        "VALUES (:t, :m, :d, :c, :h, :s, :u) "
        "ON CONFLICT (theme_id, stat_date) DO UPDATE SET count_24h = excluded.count_24h, "
        "headlines_json = excluded.headlines_json, source = excluded.source, updated_at = excluded.updated_at, market = excluded.market"),
        {"t": theme_id, "m": market, "d": str(stat_date), "c": int(count),
         "h": json.dumps(headlines or [], ensure_ascii=False), "s": source,
         "u": (now or datetime.now(timezone.utc)).replace(tzinfo=None)})
    db.session.commit()
    _CACHE["metrics_ts"] = 0.0


def rows_for(theme_ids, days=21, today=None):
    """{theme_id: [(stat_date, count, headlines, source, updated_at)] 오래된 → 최신}"""
    from sqlalchemy import bindparam, text
    if not theme_ids:
        return {}
    since = str((today or kst_today()) - timedelta(days=days))
    q = text("SELECT theme_id, stat_date, count_24h, headlines_json, source, updated_at FROM theme_news_daily "
             "WHERE stat_date >= :s AND theme_id IN :ids ORDER BY stat_date").bindparams(bindparam("ids", expanding=True))
    out = {}
    for r in D["db"].session.execute(q, {"s": since, "ids": list(theme_ids)}).fetchall():
        try:
            h = json.loads(r[3] or "[]")
        except Exception:
            h = []
        out.setdefault(r[0], []).append((str(r[1])[:10], r[2], h, r[4], r[5]))
    return out


# ── 지표 (순수 계산) ─────────────────────────────────────────────────────────────
def compute(rows, today=None):
    """rows: [(stat_date 'YYYY-MM-DD', count, headlines, source, updated_at)] 오래된 → 최신.
    현재 = 오늘 줄(없으면 가장 최근 줄). 평일 7일 평균 = 현재 날짜 이전 월~금 줄 최근 7개."""
    if not rows:
        return None
    today = today or kst_today()
    cur = next((r for r in reversed(rows) if r[0] == str(today)), rows[-1])
    prev = [r for r in rows if r[0] < cur[0]]
    wk = [r for r in prev if date.fromisoformat(r[0]).weekday() < 5 and r[1] is not None][-7:]
    avg = (sum(r[1] for r in wk) / len(wk)) if wk else None
    collecting = len(wk) < MIN_HISTORY
    cnt = cur[1] or 0
    ratio = None if collecting else round(cnt / max(avg or 0.0, DENOM_FLOOR), 2)
    last = prev[-1] if prev else None
    dod = round((cnt - last[1]) / last[1] * 100, 1) if (last and last[1]) else None
    by = {r[0]: r[1] for r in rows}
    spark = [by.get(str(date.fromisoformat(cur[0]) - timedelta(days=13 - i))) for i in range(14)]
    return {"stat_date": cur[0], "count_24h": cnt, "capped": cnt >= 100, "weekday_7d_avg": round(avg, 2) if avg is not None else None,
            "history_days": len(wk), "collecting": collecting, "buzz_ratio": ratio, "dod_pct": dod, "sparkline": spark,
            "headlines": (cur[2] or [])[:3], "source": cur[3], "updated_at": cur[4].isoformat() if hasattr(cur[4], "isoformat") else cur[4],
            "stale": cur[0] != str(today)}


def mood(buzz, avg_chg):
    if buzz is None or buzz < BUZZ_HOT:
        return None
    if avg_chg is not None and avg_chg >= MOOD_CHG:
        return "재료 급등"
    if avg_chg is not None and avg_chg <= -MOOD_CHG:
        return "약세 주의"
    return "관심 집중"


def stocks_for(tickers):
    """screener_snapshots 에서 대표주 현재가 · 등락률 (외부 호출 0)."""
    M = D.get("Snapshot")
    if not M or not tickers:
        return {}
    return {r.ticker: {"ticker": r.ticker, "name": r.name or r.ticker, "price": r.price, "change_pct": r.change_pct, "market": r.market}
            for r in M.query.filter(M.ticker.in_(list(tickers))).all()}


def board(market="KR", sort="ratio", today=None):
    """API 본문: 테마별 지표 + 대표주 + 헤드라인. market KR | US | ALL, sort ratio | count | sector."""
    ts = [t for t in themes() if market == "ALL" or t["market"] == market]
    rows = rows_for([t["id"] for t in ts], today=today)
    snap = stocks_for({s for t in ts for s in t["tickers"]})
    out = []
    for t in ts:
        m = compute(rows.get(t["id"]) or [], today=today)
        st = [snap.get(s) or {"ticker": s, "name": s, "price": None, "change_pct": None} for s in t["tickers"]]
        chg = [s["change_pct"] for s in st if s.get("change_pct") is not None]
        avg_chg = round(sum(chg) / len(chg), 2) if chg else None
        base = {"id": t["id"], "name": t["name"], "market": t["market"], "sector": t["sector"], "query": t["query"],
                "stocks": st, "avg_chg": avg_chg}
        if not m:
            out.append(dict(base, count_24h=None, buzz_ratio=None, dod_pct=None, sparkline=[None] * 14, headlines=[],
                            collecting=True, history_days=0, mood_badge=None, waiting=True))
            continue
        out.append(dict(base, **m, mood_badge=mood(m["buzz_ratio"], avg_chg), waiting=False))

    def k_ratio(x):
        return (x["buzz_ratio"] is None, -(x["buzz_ratio"] or 0), -(x["count_24h"] or 0))
    if sort == "count":
        out.sort(key=lambda x: (x["count_24h"] is None, -(x["count_24h"] or 0)))
    elif sort == "sector":
        out.sort(key=lambda x: (x["market"], x["sector"], k_ratio(x)))
    else:
        out.sort(key=k_ratio)
    return out


def prompt_line(ticker, ttl=600):
    """AI 프롬프트 보조 1줄 (DB 캐시만): 소속 테마 buzz_ratio ≥ 2.5 면 '소속 테마(…) 최근 24시간 뉴스 평소 X.X배 급증'."""
    ths = themes_of(ticker)
    if not ths:
        return None
    try:
        now = time.time()
        if now - _CACHE["metrics_ts"] > ttl:
            rows = rows_for([t["id"] for t in themes()])
            _CACHE["metrics"] = {tid: compute(r) for tid, r in rows.items()}
            _CACHE["metrics_ts"] = now
        best = None
        for t in ths:
            m = _CACHE["metrics"].get(t["id"])
            if m and m.get("buzz_ratio") is not None and m["buzz_ratio"] >= PROMPT_BUZZ and not m.get("stale"):
                if best is None or m["buzz_ratio"] > best[1]:
                    best = (t["name"], m["buzz_ratio"])
        return f"소속 테마({best[0]}) 최근 24시간 뉴스 평소 {best[1]:.1f}배 급증" if best else None
    except Exception:
        try:
            D["db"].session.rollback()
        except Exception:
            pass
        return None


# ── 순환 (스크리너 스레드가 부름) ───────────────────────────────────────────────────
def _due(now_dt):
    """오늘 줄이 없거나 2시간 넘게 지난 테마 중 가장 오래된 것 1개."""
    if time.time() < _state["google_backoff_until"]:
        return None                                          # 429 · 차단 백오프 중: 1시간 동안 수집 전체 쉼
    ts = themes()
    rows = rows_for([t["id"] for t in ts], days=0, today=kst_today(now_dt))
    best, best_age = None, -1
    for t in ts:
        r = rows.get(t["id"])
        upd = r[-1][4] if r else None
        if isinstance(upd, str):
            try:
                upd = datetime.fromisoformat(upd)
            except Exception:
                upd = None
        age = (now_dt.replace(tzinfo=None) - upd).total_seconds() if upd else 10 ** 9
        if age >= THEME_REFRESH and age > best_age:
            best, best_age = t, age
    return best


def _backfill_due(now_dt):
    """직전 평일 7일 중 DB 에 줄이 없는 (테마, 날짜) 1건 | None. 다 채운 날은 DB 조회도 생략."""
    if time.time() < _state["google_backoff_until"]:
        return None
    today = kst_today(now_dt)
    if _state["backfill_done_for"] == str(today):
        return None
    ts = themes()
    days = weekdays_before(today)
    rows = rows_for([t["id"] for t in ts], days=(today - days[-1]).days, today=today)
    have = {(tid, r[0]) for tid, rs in rows.items() for r in rs}
    miss = missing_backfill([t["id"] for t in ts], have, today)
    _state["backfill_left"] = len(miss)
    if not miss:
        _state["backfill_done_for"] = str(today)
        return None
    by = {t["id"]: t for t in ts}
    for tid, d in miss:
        if _BF_TRIES.get((tid, str(d)), 0) < BACKFILL_MAX_TRY:
            return by[tid], d
    return None


def tick(force=False):
    """한 번 부를 때 외부 호출 최대 1건. 오늘 수집할 테마가 있으면 그것, 없으면 과거 평일 백필 1건.
    직전 호출 25초 안이면 아무것도 안 함. 예외는 안에서 삼킨다."""
    if os.environ.get("THEME_NEWS_ENABLED", "1") == "0":
        return None
    if not _LOCK.acquire(blocking=False):
        return None
    try:
        if not force and time.time() - _state["last_call"] < THEME_INTERVAL:
            return None
        now_dt = datetime.now(timezone.utc)
        with D["app"].app_context():
            # 장전 뉴스는 sa-v217 부터 기본 꺼짐(화면에서 제거, 시황 브리핑 Webhook 으로 대체) — ENABLE_LEGACY_PREMARKET=1 일 때만
            if os.environ.get("ENABLE_LEGACY_PREMARKET") == "1":
                pm = _premarket_step(now_dt)                 # 한국 거래일 08:40 이후 하루 1번 장전 뉴스 (외부 호출 최대 1건)
                if pm:
                    return pm
            t = _due(now_dt)
            if not t:
                return _backfill_step(now_dt)
            _state["last_call"] = time.time()
            res = fetch_theme(t, now_dt)
            _state["last_theme"] = t["id"]
            if not res:
                return {"theme": t["id"], "ok": False}
            cnt, heads, src = res
            upsert(t["id"], t["market"], kst_today(now_dt), cnt, heads, src, now_dt)
            _state["last_ok"], _state["last_source"] = datetime.utcnow().isoformat() + "Z", src
            return {"theme": t["id"], "ok": True, "count": cnt, "source": src}
    except Exception as e:
        _err(f"tick {type(e).__name__}: {e}")
        try:
            D["db"].session.rollback()
        except Exception:
            pass
        return None
    finally:
        _LOCK.release()


def _premarket_step(now_dt):
    """장전 뉴스(analysis/premarket_news.py) 차례면 1단계 진행 → 결과 | None. 초기화 전 · 오류는 None (테마 수집 계속)."""
    try:
        from analysis import premarket_news as PM
        if not PM.D.get("ai_cache"):
            return None
        return PM.step(now_dt)
    except Exception as e:
        _err(f"premarket {type(e).__name__}: {e}")
        try:
            D["db"].session.rollback()
        except Exception:
            pass
        return None


def _backfill_step(now_dt):
    bf = _backfill_due(now_dt)
    if not bf:
        return None
    t, d = bf
    _state["last_call"] = time.time()
    _state["backfill_calls"] += 1
    cnt = fetch_day(t, d, now_dt)
    _state["last_theme"] = f"{t['id']} {d}"
    if cnt is None:
        if time.time() >= _state["google_backoff_until"]:              # 차단 백오프는 시도 횟수에 안 셈
            _BF_TRIES[(t["id"], str(d))] = _BF_TRIES.get((t["id"], str(d)), 0) + 1
        return {"theme": t["id"], "date": str(d), "backfill": True, "ok": False}
    upsert(t["id"], t["market"], d, cnt, [], BACKFILL_SOURCE, now_dt)     # 과거 날짜: 건수만 (헤드라인 [])
    if _state["backfill_left"]:
        _state["backfill_left"] -= 1
    _state["last_ok"], _state["last_source"] = datetime.utcnow().isoformat() + "Z", BACKFILL_SOURCE
    return {"theme": t["id"], "date": str(d), "backfill": True, "ok": True, "count": cnt}


def status():
    """/api/debug/ai 'theme_news'."""
    bo = _state["google_backoff_until"]
    return {"themes": len(themes()), "source": "google_rss", "interval_sec": THEME_INTERVAL,
            "refresh_sec": THEME_REFRESH, "calls": _state["calls"], "errors": _state["errors"],
            "last_theme": _state["last_theme"], "last_source": _state["last_source"], "last_ok": _state["last_ok"],
            "last_error": _state["last_error"], "last_error_at": _state["last_error_at"],
            "backfill_left": _state["backfill_left"], "backfill_calls": _state["backfill_calls"],
            "backfill_done_for": _state["backfill_done_for"],
            "google_backoff": bo > time.time(),
            "google_backoff_until": datetime.fromtimestamp(bo, timezone.utc).isoformat() if bo > time.time() else None}
