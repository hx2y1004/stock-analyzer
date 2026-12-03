"""한국장 전용 장전 뉴스 브리핑 (발굴 > 테마 뉴스 > 장전 뉴스). 새 스레드 없음 — theme_news.tick() 안에서 step() 을 부른다.

시점: 한국 거래일 08:40 KST 이후 하루 1번 (ai_cache `premarket_news:{YYYY-MM-DD}` 가 있으면 건너뜀).
수집 창: 직전 거래일 마감(보통 15:30) ~ 당일 08:40 KST.
  ① theme_news_daily 의 한국 20개 테마 헤드라인 중 창 안 기사 (DB 만)
  ② DisclosureEvent 한국 공시(수주·계약 · 자사주 · 유상증자 · 내부자 매수) 창 안 (DB 만)
  ③ ①②가 부족하면 Google News RSS 보충 검색(SUPP_QUERIES, 하루 최대 3건) — theme_news 와 같은 25초 간격 · 429 백오프,
     tick 한 번에 외부 호출 1건만.
  → theme_news.dedupe 로 복붙 보도자료 제거 → 최대 POOL_MAX 건.
태깅: LLM 1회 배치 호출(엄격한 JSON) — 핵심 기사 최대 MAX_PICK 건, 섹터(data/sector_universe.json 한국) · 태그(신규 · 연속 · 업종 파급) ·
  관련 종목(한국 유니버스에 실제 있는 티커만, 최대 3개). AI 실패 · 쿨다운이면 키워드 규칙으로 폴백(빈 화면 없음).
정렬: 기사 = 태그 수 3 → 2 → 1 → 0, 같으면 최신순. 섹터 = 3관왕 보유 → 2관왕 보유 → 기사 수.
저장: ai_cache `premarket_news:{날짜}`(7일) · `premarket_news:latest`. 3관왕 기사가 있으면 소유자 + 공시 알림 사용자에게
  notifier.notify_user 로 하루 1번 요약 푸시(`premarket_push:{날짜}` 먼저 저장 → 중복 방지, 정규장 마감 뒤 생성분은 푸시 생략).
"""
import json
import os
import re
import time
from datetime import date, datetime, timedelta, timezone

import market.market_hours as market_hours
from analysis import theme_news as TN

D = {}                                   # app, db, ai_cache, ai_json, Disclosure, notify_user, recipients, last_model
KST = TN.KST
HERE = TN.HERE

READY_AT = (8, 40)                       # 이 시각 이후 하루 1번
DEFAULT_CLOSE = (15, 30)
POOL_MAX = 30                            # LLM 에 넘기는 후보 최대
POOL_ENOUGH = 20                         # 이만큼 모이면 RSS 보충 안 함
MAX_PICK = 15                            # 화면에 남길 핵심 기사 최대
MAX_TICKERS = 3
TTL_DAY = 7 * 86400
TTL_LATEST = 30 * 86400
FAIL_RETRY = 15 * 60                     # 생성 실패 뒤 다시 시도 간격
KEY_DAY = "premarket_news:{}"
KEY_LATEST = "premarket_news:latest"
KEY_PUSH = "premarket_push:{}"
TAGS = ("신규", "연속", "업종 파급")
TAG_HINT = {"신규": "최근 7일 없던 최초 계약·신규 수주·신제품·정책 발표",
            "연속": "전일·밤사이 미국발 모멘텀(엔비디아·테슬라·스페이스X·전력 등)과 이어지는 후속 이슈",
            "업종 파급": "단일 종목을 넘어 글로벌 대형 고객사·섹터 전반으로 번지는 재료"}
SUPP_QUERIES = ("수주 공급계약 체결", "엔비디아 OR 테슬라 OR 스페이스X 국내 수혜", "전력기기 반도체 공급망 업계")
DISC_CATS = ("contract", "buyback", "offering", "insider_buy")
DISC_LABEL = {"contract": "수주·계약", "buyback": "자사주", "offering": "유상증자", "insider_buy": "내부자 매수"}

# 키워드 폴백 규칙 (AI 실패 · 예산 초과)
KW = {"신규": ("수주", "최초", "계약", "첫 ", "신규", "공급계약", "출시", "신제품", "단독"),
      "연속": ("미국", "엔비디아", "급등", "테슬라", "스페이스X", "스페이스x", "나스닥", "뉴욕증시", "밤사이", "美"),
      "업종 파급": ("공급망", "업계", "전반", "글로벌", "빅테크", "섹터", "산업 전반", "줄줄이")}
SECTOR_KW = (("semi", ("반도체", "HBM", "메모리", "파운드리")), ("power", ("전력", "변압기", "원전", "SMR", "전선", "에너지")),
             ("defense", ("방산", "우주", "위성", "발사체", "스페이스X")), ("ship_mach", ("조선", "LNG선", "로봇", "기계")),
             ("chem", ("2차전지", "배터리", "양극재", "전고체")), ("bio", ("바이오", "신약", "임상", "CDMO", "비만")),
             ("auto", ("자동차", "자율주행", "전기차", "테슬라")), ("it_hw", ("MLCC", "유리기판", "기판", "전자부품")),
             ("internet", ("게임", "AI 플랫폼", "소프트웨어")), ("media", ("K팝", "엔터", "콘텐츠")),
             ("consumer", ("화장품", "뷰티", "라면", "식품")))

_PM = {"extra": {}, "queries_done": {}, "fail_until": 0.0, "last": None, "last_error": None, "running": False}
_UNI = {"names": None, "sectors": None, "smap": None}


def init(deps):
    D.update(deps)


def log(msg):
    try:
        D["app"].logger.info(f"[PREMARKET] {msg}")
    except Exception:
        print(f"[PREMARKET] {msg}")


# ── 유니버스 (data/sector_universe.json 한국 섹터 · data/stock_db.json 한국 종목) ──────────────────
def _load_uni():
    if _UNI["names"] is not None:
        return
    sectors, smap, names = {}, {}, {}
    try:
        with open(os.path.join(HERE, "data", "sector_universe.json"), encoding="utf-8") as f:
            u = json.load(f)
        sectors = {k: n for k, n in ((u.get("sectors") or {}).get("KR") or [])}
        smap = {t.upper(): v.get("sector") for t, v in (u.get("KR") or {}).items() if (v or {}).get("sector")}
    except Exception:
        pass
    try:
        with open(os.path.join(HERE, "data", "stock_db.json"), encoding="utf-8") as f:
            for s in json.load(f):
                t = (s.get("symbol") or "").upper()
                if t.endswith((".KS", ".KQ")) and s.get("name"):
                    names[t] = s["name"]
    except Exception:
        pass
    _UNI.update(sectors=sectors, smap=smap, names=names)


def sectors():
    _load_uni()
    return _UNI["sectors"]


def kr_name(ticker):
    _load_uni()
    return _UNI["names"].get((ticker or "").upper())


def valid_ticker(t):
    """한국 유니버스(stock_db · sector_universe)에 실제 있는 티커로 맞춘다 → 'XXXXXX.KS|KQ' | None.
    '005930' 처럼 접미사가 없으면 .KS → .KQ 순으로 찾는다."""
    _load_uni()
    t = str(t or "").strip().upper()
    if not t:
        return None
    cands = [t] if t.endswith((".KS", ".KQ")) else ([t + ".KS", t + ".KQ"] if re.fullmatch(r"\d{6}", t) else [])
    for c in cands:
        if c in _UNI["names"] or c in _UNI["smap"]:
            return c
    return None


def sector_of(ticker):
    _load_uni()
    return _UNI["smap"].get((ticker or "").upper())


def sector_key_by_name(name):
    for k, n in sectors().items():
        if n == name:
            return k
    return None


_JOSA = "은는이가을를의에와과도로만,·…'\"\\s\\)\\]"


def _name_hit(n, text):
    """3글자 이상은 포함 여부, 2글자 이름(고영 · 대웅 등)은 앞뒤가 단어 경계일 때만 (오탐 방지), 1글자 제외."""
    if len(n) >= 3:
        return n in text
    if len(n) == 2:
        return re.search(rf"(?:^|[\s\[\(\"'·,]){re.escape(n)}(?=$|[{_JOSA}])", text) is not None
    return False


def match_names(title, limit=MAX_TICKERS):
    """헤드라인에 이름이 그대로 나온 한국 종목 (긴 이름 우선)."""
    _load_uni()
    found = []
    text = title or ""
    for t, n in sorted(_UNI["names"].items(), key=lambda x: -len(x[1])):
        if _name_hit(n, text) and not any(n in f[1] for f in found):
            found.append((t, n))
            if len(found) >= limit:
                break
    return [t for t, _ in found]


# ── 시간창 ───────────────────────────────────────────────────────────────────────
def window(day):
    """(start, end) aware KST — 직전 한국 거래일 마감 ~ day 08:40."""
    prev = market_hours.prev_trading_day("KR", day)
    w = market_hours.session_window("KR", prev)
    ch, cm = (w[1] if w else DEFAULT_CLOSE)
    start = datetime(prev.year, prev.month, prev.day, ch, cm, tzinfo=KST)
    end = datetime(day.year, day.month, day.day, READY_AT[0], READY_AT[1], tzinfo=KST)
    return start, end


def in_window(pub, start, end):
    try:
        dt = pub if isinstance(pub, datetime) else datetime.fromisoformat(str(pub))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=KST)
        return start <= dt <= end
    except Exception:
        return False


def due(now_kst):
    """오늘 한국 거래일 · 08:40 이후 · 오늘 브리핑 없음 → 오늘 date | None."""
    d = now_kst.date()
    if not market_hours.is_trading_day("KR", d):
        return None
    if (now_kst.hour, now_kst.minute) < READY_AT:
        return None
    if time.time() < _PM["fail_until"]:
        return None
    if D["ai_cache"].get(KEY_DAY.format(d), use_mem=False):
        return None
    return d


# ── 기사 정리 ────────────────────────────────────────────────────────────────────
def press_of(title):
    """'제목 - 언론사' (Google RSS) → ('제목', '언론사')."""
    t = TN.clean_title(title)
    m = TN._PRESS_TAIL.search(t)
    if not m:
        return t, ""
    return t[:m.start()].strip(), m.group(0).strip(" -–—|").strip()


def _item(title, link, pub, press, src, tickers=(), sector_name=None, theme=None):
    return {"title": title, "link": link or "", "pub": pub, "press": press, "src": src,
            "hint_tickers": [t for t in tickers if t][:5], "hint_sector": sector_name, "theme": theme}


def theme_items(start, end, today):
    """① theme_news_daily 한국 테마 헤드라인 중 창 안 기사 (DB 만)."""
    ts = [t for t in TN.themes() if t.get("market") == "KR"]
    rows = TN.rows_for([t["id"] for t in ts], days=5, today=today)
    by = {t["id"]: t for t in ts}
    out = []
    for tid, rs in rows.items():
        t = by.get(tid) or {}
        for r in rs:
            for h in (r[2] or []):
                if not in_window(h.get("pub"), start, end):
                    continue
                title, press = press_of(h.get("title"))
                out.append(_item(title, h.get("link"), h.get("pub"), press, "theme", t.get("tickers") or [], t.get("sector"), t.get("name")))
    return out


def disclosure_items(start, end):
    """② DisclosureEvent 한국 공시 중 창 안 (DB 만, 외부 호출 0)."""
    M = D.get("Disclosure")
    if M is None:
        return []
    s_utc = start.astimezone(timezone.utc).replace(tzinfo=None)
    e_utc = end.astimezone(timezone.utc).replace(tzinfo=None)
    q = M.query.filter(M.market == "KR", M.category.in_(DISC_CATS), M.disclosed_at >= s_utc, M.disclosed_at <= e_utc)
    out = []
    for ev in q.order_by(M.disclosed_at.desc()).limit(40).all():
        if getattr(ev, "is_backfill", False):
            continue
        pub = ev.disclosed_at.replace(tzinfo=timezone.utc).astimezone(KST).isoformat(timespec="minutes")
        who = ev.name or kr_name(ev.ticker) or ev.ticker
        title = f"{who} {ev.title}" + (f" — {ev.summary}" if ev.summary else "")
        out.append(_item(title[:200], ev.source_url, pub, f"DART {DISC_LABEL.get(ev.category, '공시')}", "dart", [ev.ticker]))
    return out


def build_pool(items, limit=POOL_MAX):
    """수주·계약 공시 먼저, 나머지는 최신순 → 제목 정규화 중복 제거 → 최대 limit 건."""
    items = sorted(items, key=lambda x: (x["src"] != "dart", -_ts(x["pub"])))
    return TN.dedupe(items)[:limit]


def _ts(pub):
    try:
        dt = datetime.fromisoformat(str(pub))
        return (dt if dt.tzinfo else dt.replace(tzinfo=KST)).timestamp()
    except Exception:
        return 0.0


def supp_fetch(query, start, end, now=None):
    """③ RSS 보충 1건 (theme_news._get_rss: 429 백오프 공통) → [item] | None."""
    now = now or datetime.now(timezone.utc)
    body = TN._get_rss(TN.google_url(query, "KR"), f"premarket {query}")
    if body is None:
        return None
    out = []
    for h in TN.parse_rss(body, now, start=start, end=end):
        title, press = press_of(h["title"])
        out.append(_item(title, h["link"], h["pub"], press, "rss"))
    return out


# ── 태깅 ─────────────────────────────────────────────────────────────────────────
def keyword_tags(title, seen_recent=()):
    t = title or ""
    tags = [k for k in TAGS if any(w in t for w in KW[k])]
    if "신규" in tags and seen_recent:                         # 최근 7일 브리핑에 거의 같은 제목 → 신규 아님
        tk = TN.tokens(t)
        if len(tk) >= 3 and any(len(tk & o) / max(1, min(len(tk), len(o))) >= 0.7 for o in seen_recent):
            tags.remove("신규")
    return tags


def guess_sector(it, tickers):
    for t in tickers:
        k = sector_of(t)
        if k and k != "etc":
            return k
    k = sector_key_by_name(it.get("hint_sector"))
    if k:
        return k
    for key, words in SECTOR_KW:
        if any(w in (it.get("title") or "") for w in words):
            return key
    for t in it.get("hint_tickers") or []:
        k = sector_of(t)
        if k:
            return k
    return "etc"


def _fallback_tickers(it):
    found = match_names(it["title"])
    for t in it.get("hint_tickers") or []:
        if it["src"] == "dart" and valid_ticker(t) and valid_ticker(t) not in found:
            found.insert(0, valid_ticker(t))
    if not found and it["src"] == "theme":
        found = [v for v in (valid_ticker(t) for t in it.get("hint_tickers") or []) if v]
    return list(dict.fromkeys(found))[:MAX_TICKERS]


def keyword_tagging(pool, seen_recent=()):
    out = []
    for it in pool:
        tk = _fallback_tickers(it)
        out.append(dict(it, tags=keyword_tags(it["title"], seen_recent), tickers=tk, sector_key=guess_sector(it, tk)))
    return out


SYSTEM = ("너는 한국 주식시장 장전(08:40) 뉴스 데스크다. 주어진 헤드라인만 근거로 판단하고, 반드시 JSON 객체 하나만 출력한다. "
          "설명 문장 · 마크다운 금지.")


def build_prompt(pool, recent_titles=()):
    secs = ", ".join(f"{k}={n}" for k, n in sectors().items())
    lines = []
    for i, it in enumerate(pool):
        hint = ""
        if it.get("hint_tickers"):
            hint = " | 후보: " + ", ".join(f"{(kr_name(t) or t)}({t})" for t in it["hint_tickers"][:5])
        hhmm = str(it.get("pub") or "")[11:16]
        lines.append(f"[{i}] {it['title']} ({it.get('press') or '-'} {hhmm}){hint}")
    rec = ("\n최근 7일 브리핑에 이미 나온 제목(이와 같은 재료는 '신규' 아님):\n- " + "\n- ".join(list(recent_titles)[:20])) if recent_titles else ""
    return (f"한국장 개장 전 헤드라인 {len(pool)}건이다. 한국 주식 투자자에게 중요한 핵심 기사를 최대 {MAX_PICK}건 골라라.\n"
            f"태그 정의(해당하는 것만, 없으면 빈 배열):\n"
            + "\n".join(f"- {k}: {v}" for k, v in TAG_HINT.items())
            + f"\n섹터 키(이 중 하나): {secs}\n"
            "관련 종목은 한국 상장사 6자리 코드에 .KS(코스피) 또는 .KQ(코스닥)를 붙여 최대 3개. 확실하지 않으면 넣지 마라.\n"
            '출력 형식: {"items":[{"i":0,"sector_key":"power","tags":["신규","업종 파급"],"tickers":["010120.KS"]}]}\n'
            f"헤드라인:\n" + "\n".join(lines) + rec)


def parse_ai(resp, pool):
    """LLM JSON → 검증된 기사 목록 | None. 범위 밖 번호 · 모르는 태그 · 유니버스에 없는 티커 · 잘못된 섹터는 걸러낸다."""
    if not isinstance(resp, dict) or not isinstance(resp.get("items"), list):
        return None
    secs, out, used = sectors(), [], set()
    for x in resp["items"]:
        if not isinstance(x, dict):
            continue
        try:
            i = int(x.get("i"))
        except (TypeError, ValueError):
            continue
        if not (0 <= i < len(pool)) or i in used:
            continue
        used.add(i)
        it = pool[i]
        tags = [t for t in TAGS if t in (x.get("tags") or [])]
        tks = []
        for t in x.get("tickers") or []:
            v = valid_ticker(t)
            if v and v not in tks:
                tks.append(v)
        tks = tks[:MAX_TICKERS] or _fallback_tickers(it)
        sk = x.get("sector_key") if x.get("sector_key") in secs else guess_sector(it, tks)
        out.append(dict(it, tags=tags, tickers=tks, sector_key=sk))
        if len(out) >= MAX_PICK:
            break
    return out or None


def rank_items(items):
    return sorted(items, key=lambda x: (-len(x.get("tags") or []), -_ts(x.get("pub"))))


def group_sectors(items):
    secs, groups = sectors(), {}
    for it in items:
        groups.setdefault(it["sector_key"], []).append(it)
    out = []
    for k, its in groups.items():
        its = rank_items(its)
        out.append({"sector_key": k, "sector_name": secs.get(k, "기타"), "count": len(its),
                    "triple": sum(1 for x in its if len(x["tags"]) >= 3), "double": sum(1 for x in its if len(x["tags"]) >= 2),
                    "items": its})
    out.sort(key=lambda g: (-(g["triple"] > 0), -(g["double"] > 0), -g["count"], -max(_ts(x["pub"]) for x in g["items"])))
    return out


def _public(it):
    tks = [{"ticker": t, "name": kr_name(t) or t} for t in it.get("tickers") or []]
    return {"title": it["title"], "link": it.get("link") or "", "press": it.get("press") or "", "pub": it.get("pub"),
            "hhmm": str(it.get("pub") or "")[11:16], "tags": list(it.get("tags") or []), "tickers": tks,
            "sector_key": it["sector_key"], "src": it.get("src")}


def recent_titles(today, days=7):
    """최근 7일 브리핑(ai_cache)의 기사 제목 — '신규' 판정 참고용 (DB 만)."""
    out = []
    for k in range(1, days + 1):
        hit = D["ai_cache"].get(KEY_DAY.format(today - timedelta(days=k)), use_mem=False)
        if hit and isinstance(hit[0], dict):
            out += [x["title"] for g in hit[0].get("sectors") or [] for x in g.get("items") or []]
    return out


def compose(day, pool, start, end, now_kst, recent=()):
    """AI 1회 → 실패면 키워드 폴백. → payload dict."""
    mode, model, tagged = "keyword", None, None
    ai = D.get("ai_json")
    if ai and pool:
        try:
            resp = ai(SYSTEM, build_prompt(pool, recent), 2200, "premarket_news")
            tagged = parse_ai(resp, pool)
            if tagged:
                mode = "ai"
                lm = D.get("last_model")
                model = lm() if callable(lm) else None
        except Exception as e:
            _PM["last_error"] = f"ai {type(e).__name__}: {e}"[:200]
            tagged = None
    if not tagged:
        seen = [TN.tokens(t) for t in recent]
        tagged = rank_items(keyword_tagging(pool, seen))[:MAX_PICK]
    items = [_public(x) for x in rank_items(tagged)]
    groups = group_sectors(items)
    return {"date": str(day), "generated_at": now_kst.isoformat(timespec="minutes"), "mode": mode, "model": model,
            "window": {"start": start.isoformat(timespec="minutes"), "end": end.isoformat(timespec="minutes")},
            "pool_size": len(pool), "items_total": len(items),
            "core_count": sum(1 for x in items if len(x["tags"]) >= 2),
            "triple_count": sum(1 for x in items if len(x["tags"]) >= 3),
            "sectors": groups}


# ── 푸시 (하루 1번) ──────────────────────────────────────────────────────────────
def push_once(payload, now_kst):
    """3관왕 기사가 있으면 하루 1번 요약 푸시. 플래그를 먼저 저장해 중복 발송을 막는다. → 보낸 사람 수 | 0."""
    if not payload or payload.get("triple_count", 0) < 1:
        return 0
    day = date.fromisoformat(payload["date"])
    w = market_hours.session_window("KR", day)
    if w and (now_kst.hour, now_kst.minute) >= w[1]:            # 정규장 마감 뒤 늦게 만든 브리핑은 푸시 안 함
        return 0
    key = KEY_PUSH.format(payload["date"])
    ac = D["ai_cache"]
    if ac.get(key, use_mem=False):
        return 0
    ac.put(key, None, "premarket_push", {"at": now_kst.isoformat(timespec="minutes")}, None, 3 * 86400, use_mem=False)
    triples = [x for g in payload["sectors"] for x in g["items"] if len(x["tags"]) >= 3]
    head = triples[0]
    names = " · ".join(dict.fromkeys(t["name"] for x in triples for t in x["tickers"]))[:60]
    title = f"[장전 핵심 재료] {head['title']}"[:120]
    body = (f"신규·연속·업종 파급 3관왕 {len(triples)}건" + (f" — {names}" if names else ""))[:180]
    sent = 0
    notify, rec = D.get("notify_user"), D.get("recipients")
    if not notify or not rec:
        return 0
    for uid in rec() or []:
        try:
            if notify(uid, "premarket_news", title, body, "/screener?tab=theme-news&view=premarket", tag=f"premarket-{payload['date']}"):
                sent += 1
        except Exception as e:
            log(f"푸시 실패 user={uid}: {e}")
    log(f"3관왕 {len(triples)}건 푸시 {sent}명")
    return sent


# ── 생성 · 순환 ──────────────────────────────────────────────────────────────────
def save(payload):
    ac = D["ai_cache"]
    ac.put(KEY_DAY.format(payload["date"]), None, "premarket_news", payload, payload.get("model"), TTL_DAY, use_mem=False)
    ac.put(KEY_LATEST, None, "premarket_news", payload, payload.get("model"), TTL_LATEST, use_mem=False)


def generate(day, now_kst, push=True):
    """DB(테마 헤드라인 · 공시) + 이미 받은 RSS 보충분으로 브리핑 생성 → 저장 → (3관왕) 푸시. → payload"""
    start, end = window(day)
    pool = build_pool(theme_items(start, end, day) + disclosure_items(start, end) + (_PM["extra"].get(str(day)) or []))
    payload = compose(day, pool, start, end, now_kst, recent_titles(day))
    save(payload)
    _PM["last"] = {"date": payload["date"], "mode": payload["mode"], "items": payload["items_total"],
                   "triple": payload["triple_count"], "at": payload["generated_at"]}
    log(f"{day} 장전 뉴스 {payload['items_total']}건 ({payload['mode']}, 후보 {payload['pool_size']} · 3관왕 {payload['triple_count']})")
    if push:
        try:
            payload["pushed"] = push_once(payload, now_kst)
        except Exception as e:
            log(f"푸시 단계 실패(무시): {e}")
    _PM["extra"] = {k: v for k, v in _PM["extra"].items() if k == str(day)}
    return payload


def step(now_dt=None):
    """theme_news.tick() 안에서(app_context · 25초 간격 보장 상태) 1번. 할 일이 없으면 None.
    부족하면 RSS 보충 1건만 하고 돌아가고, 충분하거나 보충을 다 했으면 생성(LLM 1회)."""
    now_dt = now_dt or datetime.now(timezone.utc)
    now_kst = now_dt.astimezone(KST)
    day = due(now_kst)
    if not day:
        return None
    try:
        start, end = window(day)
        done = _PM["queries_done"].setdefault(str(day), [])
        if len(done) < len(SUPP_QUERIES) and time.time() >= TN._state["google_backoff_until"]:
            have = build_pool(theme_items(start, end, day) + disclosure_items(start, end) + (_PM["extra"].get(str(day)) or []))
            if len(have) < POOL_ENOUGH:
                q = SUPP_QUERIES[len(done)]
                done.append(q)
                TN._state["last_call"] = time.time()
                got = supp_fetch(q, start, end, now_dt)
                if got:
                    _PM["extra"].setdefault(str(day), []).extend(got)
                return {"premarket": True, "supp": q, "ok": got is not None, "n": len(got or [])}
        TN._state["last_call"] = time.time()
        p = generate(day, now_kst)
        return {"premarket": True, "generated": True, "items": p["items_total"], "mode": p["mode"]}
    except Exception as e:
        _PM["fail_until"] = time.time() + FAIL_RETRY
        _PM["last_error"] = f"{type(e).__name__}: {e}"[:200]
        log(f"생성 실패 → {FAIL_RETRY // 60}분 뒤 재시도: {e}")
        try:
            D["db"].session.rollback()
        except Exception:
            pass
        return {"premarket": True, "ok": False}


def latest(today=None):
    """API 본문: 오늘 브리핑 → 없으면 가장 최근 브리핑(latest). 외부 호출 0."""
    today = today or datetime.now(KST).date()
    ac = D["ai_cache"]
    hit = ac.get(KEY_DAY.format(today)) or ac.get(KEY_LATEST)
    if not hit or not isinstance(hit[0], dict):
        return None
    p = dict(hit[0])
    p["is_today"] = p.get("date") == str(today)
    return p


def status():
    return {"last": _PM["last"], "last_error": _PM["last_error"],
            "fail_until": datetime.fromtimestamp(_PM["fail_until"], timezone.utc).isoformat() if _PM["fail_until"] > time.time() else None,
            "supp_done": {k: len(v) for k, v in _PM["queries_done"].items()}}
