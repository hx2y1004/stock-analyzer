"""홈 실시간 속보 · 화제 뉴스 바 (sa-v239). 새 스레드 · DB · 유료 API 없음 — 요청이 들어올 때만 갱신.

수집: 네이버 증권 모바일 공개 JSON 3개 피드 (`m.stock.naver.com/api/news/list?category=…`)
  - flashnews (실시간 속보) · mainnews (주요 뉴스) → kind "breaking"(속보, 발행 6시간 안)
  - ranknews (많이 본 뉴스)                       → kind "hot"(화제, 발행 24시간 안, `rank` = 필터 전 원래 순번)
  응답 항목 필드: oid · aid · tit · ohnm(언론사) · dt(YYYYMMDDHHMMSS, KST) · subcontent · thumbUrl.
  링크는 서버가 숫자만 확인한 oid/aid 로 만든 `https://n.news.naver.com/mnews/article/{oid}/{aid}` 하나만 내려준다.

갱신: 캐시 TTL 120초. 만료 뒤 첫 요청이 `_REFRESH_LOCK.acquire(blocking=False)` 로 갱신 권한을 잡고(다른 요청은
  기다리지 않고 기존 캐시로 응답), 네트워크는 데이터 잠금 밖에서, 캐시 교체만 `_DATA_LOCK` 안에서 한다.
  피드 일부만 실패하면 성공한 피드만으로 교체 + 경고 로그. 전부 실패하면 60초 실패 쿨다운, 기존 캐시는
  받은 지 30분까지만 응답(stale=True), 그보다 오래되면 available False.
캐시에는 필터 · 중복 제거를 통과한 '후보 묶음'만 저장하고, 6시간 · 24시간 신선도 컷과 `ticker_items`(6) ·
  `items`(10) 선택은 응답 시점마다 다시 한다(오래 떠 있는 캐시가 지난 기사를 내보내지 않게).
티커 선별 (sa-v242): 신선도 컷을 통과한 속보 + 화제 전체에 규칙 점수 `ticker_score`(LLM · 외부 호출 0) →
  상위 6건. 최신성(30분 +40 · 1시간 +28 · 3시간 +16 · 6시간 +8) + 화제 순위(1~3위 +38 · 4~6위 +30 · 7~10위 +22)
  + 시황 · 주가 촉매 키워드 +14(1회) − 사회공헌 · 홍보 키워드 35(1회, 삭제 아님 · `MOU` `협약` 은 감점 단어 아님).
  동점은 최신 우선. 두 종류가 모두 있는데 상위 6건이 한 종류뿐이면 6번째를 반대쪽 점수 1위로 바꾼다.
  드롭다운 `items` 는 속보 5 + 화제 5 구성 그대로, 그룹 안에서 홍보 감점 기사만 뒤로 민다.
필터 순서: 원 제목(html.unescape + 공백 정리) 선검사 — 공백 포함 12자 미만 · `[포토]` `[사진]` `[인사]` `[부고]`
  `[영상]` 제외 → `theme_news.norm_title` · `tokens` 로 중복 제거(앞 16자 동일 또는 핵심 토큰 70% 겹침, 우선순위
  flashnews → mainnews → ranknews). ranknews 의 `rank` 는 필터 전 원래 순번을 그대로 둔다.
"""
import html
import re
import threading
import time
from datetime import datetime, timedelta, timezone

D = {}                                   # logger · requests(테스트에서 바꿔 끼움) · now(테스트용 시계)
KST = timezone(timedelta(hours=9))

API = "https://m.stock.naver.com/api/news/list"
FEEDS = (("flashnews", "breaking"), ("mainnews", "breaking"), ("ranknews", "hot"))
PAGE_SIZE = 30
TIMEOUT = (3, 4)                         # (연결, 읽기) 초
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/124.0 Safari/537.36")

CACHE_TTL = 120                          # 초 — 이보다 오래되면 다음 요청이 갱신 시도
STALE_MAX = 30 * 60                      # 전부 실패했을 때 기존 캐시를 쓸 수 있는 최대 나이
FAIL_COOLDOWN = 60                       # 전부 실패 뒤 재시도까지 쉬는 시간
FRESH_H = {"breaking": 6, "hot": 24}     # 신선도 컷(시간)
TICKER_N = 6
ITEMS_N = 10
MIN_TITLE = 12
BLOCK_PREFIX = ("[포토]", "[사진]", "[인사]", "[부고]", "[영상]")
# 티커 점수 (sa-v242)
RECENCY_PTS = ((30 * 60, 40), (60 * 60, 28), (3 * 3600, 16), (6 * 3600, 8))
HOT_RANK_PTS = ((3, 38), (6, 30), (10, 22))
CATALYST_PTS = 14
PROMO_PENALTY = 35
CATALYST_KW = (
    "코스피", "코스닥", "나스닥", "S&P", "외국인", "기관", "금리", "환율", "물가", "관세", "연준", "FOMC", "유가",
    "실적", "영업이익", "수주", "공급계약", "MOU", "업무협약", "인수", "합병", "M&A", "자사주", "배당", "유상증자",
    "공시", "급등", "급락", "신고가", "상한가", "특징주", "목표가", "반도체", "AI",
)
PROMO_KW = (
    "행복캠프", "기부대상", "표창", "봉사", "사회공헌", "나눔", "장학금", "아동복지", "후원", "성금", "캠페인",
    "서포터즈", "공모전", "체험단", "경품", "시상식", "기념식",
    # sa-v244: 시상 · 포상 · 내부 행사 ('선정' 은 국책과제 · 우선협상대상자 같은 호재 오탐이 있어 넣지 않음)
    "수상", "감사인상", "최우수상", "우수상", "공로상", "훈장", "포상", "위촉", "기탁", "타운홀",
)
_DIGITS = re.compile(r"^\d{1,12}$")
_WS = re.compile(r"\s+")

_DATA_LOCK = threading.Lock()
_REFRESH_LOCK = threading.Lock()
_STATE = {"cache": None, "fail_until": 0.0, "last_error": None, "last_ms": None}


def init(deps):
    D.update(deps or {})


def _log(level, msg):
    lg = D.get("logger")
    if lg is not None:
        try:
            getattr(lg, level)(msg)
        except Exception:
            pass


def _now():
    f = D.get("now")
    return f() if f else time.time()


def _requests():
    r = D.get("requests")
    if r is None:
        import requests as r
    return r


# ── 파싱 · 필터 ─────────────────────────────────────────────────────────────
def clean_title(t):
    return _WS.sub(" ", html.unescape(str(t or ""))).strip()


def title_ok(t):
    """원 제목 선검사: 공백 포함 12자 이상 · 사진/인사/부고/영상 머리말 제외."""
    if len(t) < MIN_TITLE:
        return False
    return not any(t.startswith(p) for p in BLOCK_PREFIX)


def parse_dt(dt):
    """'20261215132242'(KST) → aware datetime, 형식이 다르면 None."""
    s = str(dt or "").strip()
    if not re.fullmatch(r"\d{14}", s):
        return None
    try:
        return datetime.strptime(s, "%Y%m%d%H%M%S").replace(tzinfo=KST)
    except ValueError:
        return None


def article_url(oid, aid):
    oid, aid = str(oid or "").strip(), str(aid or "").strip()
    if not (_DIGITS.match(oid) and _DIGITS.match(aid)):
        return None
    return f"https://n.news.naver.com/mnews/article/{oid}/{aid}"


def parse_feed(rows, feed, kind):
    """피드 원본 리스트 → 후보 dict 목록 (제목 선검사 통과분만, rank 는 필터 전 순번)."""
    out = []
    if not isinstance(rows, list):
        return out
    for i, r in enumerate(rows):
        if not isinstance(r, dict):
            continue
        title = clean_title(r.get("tit"))
        url = article_url(r.get("oid"), r.get("aid"))
        pub = parse_dt(r.get("dt"))
        if not url or pub is None or not title_ok(title):
            continue
        out.append({
            "id": f"{r.get('oid')}-{r.get('aid')}",
            "title": title,
            "press": clean_title(r.get("ohnm"))[:30],
            "url": url,
            "published_at": pub.isoformat(),      # +09:00 포함
            "ts": pub.timestamp(),
            "kind": kind,
            "feed": feed,
            "rank": (i + 1) if kind == "hot" else None,
        })
    return out


def dedupe(cands):
    """theme_news 규칙(정규화 제목 앞 16자 동일 또는 핵심 토큰 70% 겹침)으로 중복 제거 — 앞쪽(우선 피드)이 남는다."""
    from analysis import theme_news as TN
    out, keys, toks, ids = [], set(), [], set()
    for c in cands:
        if c["id"] in ids:
            continue
        k = TN.norm_title(c["title"])[:16]
        if not k:
            continue
        tk = TN.tokens(c["title"])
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
        ids.add(c["id"])
        out.append(c)
    return out


# ── 수집 ────────────────────────────────────────────────────────────────────
def _fetch_feed(category):
    req = _requests()
    t0 = time.monotonic()
    try:
        r = req.get(API, params={"category": category, "page": 1, "pageSize": PAGE_SIZE},
                    headers={"User-Agent": UA, "Referer": "https://m.stock.naver.com/"}, timeout=TIMEOUT)
        ms = int((time.monotonic() - t0) * 1000)
        if getattr(r, "status_code", 0) != 200:
            _log("warning", f"[BREAKING] {category} HTTP {getattr(r, 'status_code', '?')} ({ms}ms)")
            return None, ms
        data = r.json()
        if not isinstance(data, list):
            _log("warning", f"[BREAKING] {category} 응답 형식 아님 ({ms}ms)")
            return None, ms
        return data, ms
    except Exception as e:
        ms = int((time.monotonic() - t0) * 1000)
        _log("warning", f"[BREAKING] {category} 실패 {type(e).__name__}: {str(e)[:120]} ({ms}ms)")
        return None, ms


def refresh():
    """3개 피드를 받아 후보 묶음을 만들고 캐시를 교체. 갱신 권한을 못 잡으면 아무것도 안 함(False)."""
    if not _REFRESH_LOCK.acquire(blocking=False):
        return False
    try:
        t0 = time.monotonic()
        cands, ok, failed = [], [], []
        for category, kind in FEEDS:                      # 네트워크: 데이터 잠금 밖
            rows, _ms = _fetch_feed(category)
            if rows is None:
                failed.append(category)
                continue
            ok.append(category)
            cands.extend(parse_feed(rows, category, kind))
        total_ms = int((time.monotonic() - t0) * 1000)
        now = _now()
        if not ok:
            with _DATA_LOCK:
                _STATE["fail_until"] = now + FAIL_COOLDOWN
                _STATE["last_error"] = "all_failed"
                _STATE["last_ms"] = total_ms
            _log("warning", f"[BREAKING] 3개 피드 모두 실패 — {FAIL_COOLDOWN}초 쉼 ({total_ms}ms)")
            return False
        if failed:
            _log("warning", f"[BREAKING] 일부 피드 실패 {failed} — 성공한 {ok} 만 사용")
        cache = {"fetched_at": now, "candidates": dedupe(cands), "feeds_ok": ok, "feeds_failed": failed}
        with _DATA_LOCK:                                  # 캐시 교체만 잠금 안
            _STATE["cache"] = cache
            _STATE["fail_until"] = 0.0
            _STATE["last_error"] = ",".join(failed) or None
            _STATE["last_ms"] = total_ms
        _log("info", f"[BREAKING] 갱신 후보 {len(cache['candidates'])}건 ({total_ms}ms)")
        return True
    finally:
        _REFRESH_LOCK.release()


def _maybe_refresh():
    now = _now()
    with _DATA_LOCK:
        c, fail_until = _STATE["cache"], _STATE["fail_until"]
    if c is not None and now - c["fetched_at"] < CACHE_TTL:
        return
    if now < fail_until:
        return
    refresh()


# ── 응답 ────────────────────────────────────────────────────────────────────
def fresh(cands, now):
    out = []
    for c in cands:
        age = now - c["ts"]
        if age <= FRESH_H.get(c["kind"], 6) * 3600:
            out.append(c)
    return out


def is_promo(title):
    """비주가 사회공헌 · 홍보 기사 여부 (`MOU` · `협약` 은 감점 단어가 아니다)."""
    t = title or ""
    return any(k in t for k in PROMO_KW)


def has_catalyst(title):
    t = title or ""
    return any(k in t for k in CATALYST_KW)


def ticker_score(c, now):
    """티커 통합 점수: 최신성 + 화제 순위 + 촉매 가점(1회) − 홍보 감점(1회). 외부 호출 없음."""
    age = max(0.0, now - c["ts"])
    score = 0
    for lim, pts in RECENCY_PTS:
        if age <= lim:
            score += pts
            break
    if c.get("kind") == "hot" and c.get("rank"):
        for lim, pts in HOT_RANK_PTS:
            if c["rank"] <= lim:
                score += pts
                break
    title = c.get("title") or ""
    if has_catalyst(title):
        score += CATALYST_PTS
    if is_promo(title):
        score -= PROMO_PENALTY
    return score


def pick_ticker(live, now, n=TICKER_N):
    """점수 내림차순(동점은 최신) 상위 n. 두 종류가 다 있는데 한 종류만 뽑히면 마지막 칸을 반대쪽 1위로 교체."""
    ranked = sorted(live, key=lambda c: (-ticker_score(c, now), -c["ts"]))
    top = ranked[:n]
    kinds = {c["kind"] for c in live}
    if len(kinds) >= 2 and len(top) >= 2 and len({c["kind"] for c in top}) == 1:
        other = next(c for c in ranked if c["kind"] != top[0]["kind"])
        top[-1] = other
    return top


def select(cands, now):
    """신선도 컷 → ticker_items(6: 통합 점수 상위, 두 종류 최소 1건씩) · items(10: 속보 5 + 화제 5, 남는 칸은 서로 채움,
    그룹 안에서는 홍보 감점 기사만 뒤로)."""
    live = fresh(cands, now)
    brk = sorted([c for c in live if c["kind"] == "breaking"], key=lambda c: (is_promo(c["title"]), -c["ts"]))
    hot = sorted([c for c in live if c["kind"] == "hot"],
                 key=lambda c: (is_promo(c["title"]), c["rank"] or 999, -c["ts"]))
    ticker = pick_ticker(live, now)
    half = ITEMS_N // 2
    b_take = brk[:max(half, ITEMS_N - len(hot))]
    h_take = hot[:ITEMS_N - len(b_take)]
    items = (b_take + h_take)[:ITEMS_N]
    strip = lambda c: {k: v for k, v in c.items() if k not in ("ts", "feed")}
    return [strip(c) for c in ticker], [strip(c) for c in items]


def payload():
    _maybe_refresh()
    now = _now()
    with _DATA_LOCK:
        c = _STATE["cache"]
    if c is None or now - c["fetched_at"] > STALE_MAX:
        return {"available": False, "ticker_items": [], "items": []}
    ticker, items = select(c["candidates"], now)
    if not ticker and not items:
        return {"available": False, "ticker_items": [], "items": []}
    return {
        "available": True,
        "stale": now - c["fetched_at"] > CACHE_TTL,
        "updated_at": datetime.fromtimestamp(c["fetched_at"], KST).isoformat(),
        "fresh_hours": dict(FRESH_H),
        "feeds_failed": list(c.get("feeds_failed") or []),
        "ticker_items": ticker,
        "items": items,
    }


def status():
    with _DATA_LOCK:
        c = _STATE["cache"]
        return {"has_cache": c is not None, "fetched_at": c and c["fetched_at"],
                "candidates": len(c["candidates"]) if c else 0,
                "fail_until": _STATE["fail_until"], "last_error": _STATE["last_error"], "last_ms": _STATE["last_ms"]}


def _reset_for_test():
    with _DATA_LOCK:
        _STATE.update({"cache": None, "fail_until": 0.0, "last_error": None, "last_ms": None})
