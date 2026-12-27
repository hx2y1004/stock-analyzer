"""실험실 새 규칙 봇의 자료 받기 (2단계). 주문 · 화면 · 알림 없음, 새 표에만 씀.

tick() 을 스크리너 순환 스레드가 부름(새 스레드 없음, 봇 작업 _RUN_LOCK 이 잡혀 있으면 안 부름). 한 번에 일 하나씩:
  미국 8-K 2.02 이어 받기(10분) → 장 마감 목록(미국 · 한국 · 한국 ETF) → 새 보고서 찾기 → 재무 채우기 → 메모리 점검(처음 1번)
  → 토스 분봉 · 일봉 거래량 비교(처음 1번, rule_volume)
미국 시총은 시세(야후)의 회사 전체 시총 — SEC 신고 주식 수는 주식 종류가 여럿인 회사 · 외국 회사에서 빠지거나 몇 배 틀림.
규칙의 숫자는 여기 적지 않고 rule_core 에서 읽음.
"""
import gc
import json
import os
import re
import threading
import time
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import numpy as np

import bots.rule_core as RC
import market.market_hours as MH

D = {}
ET, KST = ZoneInfo("America/New_York"), ZoneInfo("Asia/Seoul")
US_TOP, FUND_TOP, HOT_TOP = 1300, 800, 300      # 시총 순위로 담는 수 · 재무를 받는 수(점수는 500위까지만 봄) · 거래대금으로 더하는 수
US_EXCH = {"NYQ", "NMS", "NGM", "NCM", "ASE", "PCX", "BTS", "TEX"}      # TEX = 텍사스 거래소(ET · CFR 등이 옮겨 감). OTC 는 뺌
PREF = re.compile(r"-P[A-Z]?$")                 # 우선주
ETF_TOP = 100
FORMS = ("10-Q", "10-K", "10-QT", "10-KT")      # 정정(/A)은 넣지 않음
RETRY = {"open": 300, "intra": 60, "launch": 120}
TICK_GAP, STEP_SEC, SCAN_GAP, POLL_GAP = 5, 8, 600, 3600
FUND_KEEP_DAYS = 900                            # 이보다 오래된 보고서는 저장하지 않음(가속 · 4분기 계산에 넉넉)
BARS_CHUNK, BARS_PAUSE, BARS_DAYS = 40, 1.5, 420
UA = {"User-Agent": "Mozilla/5.0"}
CONCEPT = "https://data.sec.gov/api/xbrl/companyconcept/CIK{cik:010d}/us-gaap/{tag}.json"
FILINGS = "https://data.sec.gov/submissions/CIK{cik:010d}.json"
FRAME = "https://data.sec.gov/api/xbrl/frames/us-gaap/Assets/USD/CY{y}Q{q}I.json"
DAILY_INDEX = "https://www.sec.gov/Archives/edgar/daily-index/"     # 해/QTR분기/form.날짜.idx
_LOCK = threading.Lock()
_mem = {"last": 0.0, "scan": 0.0, "poll": 0.0, "retry": {}, "state": None}


def init(deps):
    D.update(deps)


def log(msg):
    D["app"].logger.info(f"[RULEDATA] {msg}")


def _utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ── 진행 상태 (ai_cache 1행) ──────────────────────────────────────────────
def state():
    if _mem["state"] is None:
        _mem["state"] = (D["ai_cache"].get("rule_data:state", use_mem=False) or ({},))[0] or {}
    return _mem["state"]


def save_state(**kw):
    s = state()
    s.update(kw)
    D["ai_cache"].put("rule_data:state", None, "rule_data", s, use_mem=False)


def _failed(job, e):
    """실패한 일은 30분 뒤에 다시(때를 다투는 장중 일은 더 빨리). 자료는 직전 것을 그대로 둠"""
    _mem["retry"][job] = time.time() + RETRY.get(job.split(" ")[0], 1800)
    log(f"{job} 실패: {type(e).__name__}: {str(e)[:200]}")
    save_state(errors={**state().get("errors", {}), job: f"{_utcnow().isoformat(timespec='minutes')}Z {type(e).__name__}: {str(e)[:150]}"})


# ── 미국 종목 목록: 시세 쪽 시총 ─────────────────────────────────────────
def _num(x):
    try:
        v = float(str(x).replace(",", ""))
        return v if np.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def yahoo_screen(where, sort, pages=20):
    """야후 종목 찾기. where = [(연산, 항목, 값), …] → 시세 목록"""
    import yfinance as yf
    q = yf.EquityQuery("and", [yf.EquityQuery(op, [k, v]) for op, k, v in where])
    out, total = [], None
    for p in range(pages):
        r = yf.screen(q, size=250, offset=p * 250, sortField=sort, sortAsc=False)
        got = r.get("quotes") or []
        out += got
        total = r.get("total") or 0
        if not got or len(out) >= total:
            break
    if total and len(out) < min(total, pages * 250) * .95:
        raise RuntimeError(f"목록이 덜 옴 {len(out)}/{total}")
    return out


def naver_us(min_cap=4e9, get=None):
    """네이버 해외 시총 목록 → {티커: (시총, 주가, 이름, 거래대금 어림)}. 야후에 시총이 없는 종목(WDS · TX 등)을 채우는 데만 씀.
    여러 종류 주식은 종류별 시총이라 그대로 순위에 쓰면 안 됨"""
    import requests
    get, out, last = get or requests.get, {}, ""
    for ex in ("NASDAQ", "NYSE", "AMEX"):
        for p in range(1, 21):
            L = get(f"https://api.stock.naver.com/stock/exchange/{ex}/marketValue?page={p}&pageSize=100", headers=UA, timeout=10).json().get("stocks") or []
            for s in L:
                cap, px, at = _num(s.get("marketValue")), _num(s.get("closePrice")), str(s.get("localTradedAt") or "")[:10]
                if cap and px:
                    last = max(last, at)
                    out[str(s["symbolCode"]).replace(" ", "-").replace(".", "-")] = (cap * 1e3, px, s.get("stockNameEng") or s.get("stockName"), px * (_num(s.get("accumulatedTradingVolume")) or 0), at)
            if not L or (_num(L[-1].get("marketValue")) or 0) * 1e3 < min_cap:
                break
    old = str(date.fromisoformat(last) - timedelta(days=7)) if last else ""
    note = re.compile(r"depositary sh|dep shs|preferred|perpetual|warrant|\bnotes?\b", re.I)
    return {t: v[:4] for t, v in out.items() if v[0] >= min_cap and v[4] >= old and not PREF.search(t) and "-PR" not in t and not note.search(v[2] or "")}


def us_list(big, small, naver):
    """시세 목록 셋 → [dict(ticker, name, price, cap, turnover, rank)] : 시총 US_TOP 위 + 전 종목 거래대금 HOT_TOP 위(시총 밖이면 그 순위 그대로)"""
    Z = {}
    for q in [*big, *small]:
        t, px, cap = str(q.get("symbol") or ""), _num(q.get("regularMarketPrice")), _num(q.get("marketCap"))
        if not t or PREF.search(t) or not px or q.get("exchange") not in US_EXCH or q.get("quoteType", "EQUITY") != "EQUITY":
            continue
        vol = max(_num(q.get(k)) or 0 for k in ("averageDailyVolume10Day", "averageDailyVolume3Month", "regularMarketVolume"))
        cap = cap or (naver.get(t) or (None,))[0]
        if cap:
            Z[t] = dict(ticker=t, name=(q.get("longName") or q.get("shortName") or t)[:120], price=px, cap=cap, turnover=px * vol)
    for t, (cap, px, nm, to) in naver.items():
        if t not in Z and "-" not in t:            # 종류가 여럿인 주식(BRK-A 등)은 네이버 시총이 그 종류 몫뿐이라 넣지 않음
            Z[t] = dict(ticker=t, name=(nm or t)[:120], price=px, cap=cap, turnover=to)
    L = sorted(Z.values(), key=lambda z: -z["cap"])
    for n, z in enumerate(L):
        z["rank"] = n + 1
    hot = {z["ticker"] for z in sorted(L, key=lambda z: -z["turnover"])[:HOT_TOP]}
    return [z for z in L if z["rank"] <= US_TOP or z["ticker"] in hot]


def save_universe(market, rows):
    """rows = [dict(ticker, name, price, cap, turnover, rank, cik)]. 목록에서 빠진 종목은 순위만 비우고 60일 뒤 지움"""
    U, s, now = D["Universe"], D["db"].session, _utcnow()
    have = {u.ticker: u for u in U.query.filter_by(market=market).all()}
    for z in rows:
        u = have.pop(z["ticker"], None)
        if u is None:
            u = U(market=market, ticker=z["ticker"])
            s.add(u)
        if z.get("cik") and u.cik != z["cik"]:
            u.cik, u.fund_at = z["cik"], None
        u.name, u.price, u.market_cap, u.turnover, u.cap_rank, u.updated_at = z["name"], z["price"], z["cap"], z["turnover"], z["rank"], now
        u.shares_outstanding = z["cap"] / z["price"] if z["cap"] and z["price"] else None
    for u in have.values():
        u.cap_rank = None
        if u.updated_at and u.updated_at < now - timedelta(days=60):
            s.delete(u)
    s.commit()
    return len(rows)


def refresh_us():
    big = yahoo_screen([("eq", "region", "us"), ("gt", "intradaymarketcap", 2e9), ("gt", "avgdailyvol3m", 20000)], "intradaymarketcap")
    small = yahoo_screen([("eq", "region", "us"), ("lt", "intradaymarketcap", 2e9), ("gt", "dayvolume", 1e6), ("gt", "intradayprice", 1)], "dayvolume", 8)
    try:
        nv = naver_us()
    except Exception as e:
        nv = {}
        log(f"네이버 해외 목록 없이 진행: {e}")
    L = us_list(big, small, nv)
    if len(L) < US_TOP:
        raise RuntimeError(f"미국 목록이 너무 적음 {len(L)}")
    m = D["sec"].sec_ticker_map() or {}
    for z in L:
        z["cik"] = m.get(z["ticker"].upper().replace(".", "-"))
    n = save_universe("US", L)
    if not m:
        raise RuntimeError("SEC 회사 번호 표를 못 받음(목록은 저장함)")
    return n


# ── 한국 보통주 · 국내 ETF 목록 ──────────────────────────────────────────
def kr_quotes(get=None):
    """코스피 · 코스닥 전 종목의 지금 시세 → {코드.KS/.KQ: dict}. 하루 요청 6건. 상 · 하한가와 거래정지는 3단계에서 보유 종목에 씀.
    종류(type)가 ST · FS · DR 인 것만(리츠 · 인프라 · 선박 펀드와 코넥스는 연구 대상에도 없음)"""
    import requests
    get, out, n = get or requests.get, {}, 0
    for p in range(12):
        L = get(f"https://stock.naver.com/api/domestic/market/stock/default?tradeType=KRX&marketType=ALL&orderType=marketSum&startIdx={p}&pageSize=500",
                headers=UA, timeout=10).json()
        n += len(L)
        for x in L:
            if str(x.get("sosok")) not in ("0", "1") or x.get("type") not in ("ST", "FS", "DR"):
                continue
            px = _num(x.get("nowPrice"))
            out[x["itemcode"] + (".KS" if str(x["sosok"]) == "0" else ".KQ")] = dict(
                name=x["itemname"], price=px, open=_num(x.get("openPrice")), cap=_num(x.get("marketSum")), turnover=_num(x.get("tradeAmount")) or 0,
                upper=_num(x.get("upperLimitPrice")), lower=_num(x.get("lowerLimitPrice")), halted=x.get("tradeStopYn") == "Y",
                common=x["itemcode"][-1] == "0" and "스팩" not in x["itemname"])
        if len(L) < 500:
            break
    if n < 2000:
        raise RuntimeError(f"한국 목록이 덜 옴 {n}")
    return out


def refresh_kr():
    L = sorted(((t, x) for t, x in kr_quotes().items() if x["common"] and x["cap"] and x["price"]), key=lambda z: -z[1]["cap"])
    return save_universe("KR", [dict(x, ticker=t, rank=n + 1) for n, (t, x) in enumerate(L)])


def kr_etf_list(get=None):
    """네이버 ETF 목록에서 국내 지수 · 업종 · 테마만 → {코드.KS: 이름}"""
    import requests
    r = (get or requests.get)("https://finance.naver.com/api/sise/etfItemList.nhn", headers=UA, timeout=10)
    L = json.loads(r.content.decode("euc-kr", errors="replace"))["result"]["etfItemList"]
    if len(L) < 500:
        raise RuntimeError(f"ETF 목록이 덜 옴 {len(L)}")
    return {x["itemcode"] + ".KS": x for x in L if x.get("etfTabCode") in RC.KR_ETF_TABS and not re.search(RC.KR_ETF_DROP, x["itemname"])}


def refresh_etf():
    E = kr_etf_list()
    P = panel(list(E), rows=20, min_days=15)
    to = dict(zip(P["names"], P["to20"]))
    L = sorted((t for t in E if to.get(t, 0) > 0), key=lambda t: -to[t])[:ETF_TOP]
    if len(L) < ETF_TOP:
        raise RuntimeError(f"ETF 일봉이 덜 옴 {len(L)}")
    return save_universe("KR_ETF", [dict(ticker=t, name=E[t]["itemname"], price=_num(E[t].get("nowVal")), cap=(_num(E[t].get("marketSum")) or 0) * 1e8,
                                         turnover=float(to[t]), rank=n + 1) for n, t in enumerate(L)])


# ── 일봉 표: 40종목씩 받아 필요한 칸만 남김 ──────────────────────────────
def _download(part, start, end, actions=False):
    import yfinance as yf
    return yf.download(part, start=str(start), end=str(end), interval="1d", group_by="ticker", auto_adjust=False, actions=actions, threads=True, progress=False)


def panel(tickers, as_of=None, rows=261, min_days=60, days=None):
    """→ dict(names, cal, C 종가(날 × 종목, 거래 없던 날은 앞 값), close 오늘 종가, days 종가가 있던 날 수, to20 20일 평균 거래대금,
    to252 1년 평균 거래대금(없던 날은 0), last 마지막으로 종가가 있던 날, traded).
    as_of(YYYY-MM-DD, 그날 포함)까지. 하루 거래가 전체의 1/5 도 안 되는 날(휴장일에 섞인 봉)은 버림.
    종가는 분할만 반영한 값(야후 Close) — 연구가 미국 · 한국 주식에 쓴 기준. rule_core 설명의 '배당 · 분할 반영'은 잘못 적힌 것이라 Adj Close 로 바꾸지 말 것"""
    import pandas as pd
    end = date.fromisoformat(as_of) if as_of else date.today()
    start = end - timedelta(days=days or (BARS_DAYS if rows > 60 else 100))
    px, vol = {}, {}
    for i in range(0, len(tickers), BARS_CHUNK):
        while rows > 60 and D["bot_lock"]():      # 장 마감 계산은 봇 배치가 돌면 비켜 줌(몇 종목만 볼 때는 바로)
            time.sleep(5)
        part = tickers[i:i + BARS_CHUNK]
        try:
            z = _download(part, start, end + timedelta(days=1))
        except Exception as e:
            log(f"일봉 받기 실패 {part[0]}…: {e}")
            continue
        for t in part:
            try:
                x = z[t] if isinstance(z.columns, pd.MultiIndex) else z
                x = x[x["Close"].notna()]
                if len(x) >= min_days:
                    ix = pd.to_datetime(x.index).tz_localize(None).normalize()
                    px[t], vol[t] = (pd.Series(x[k].to_numpy(np.float64), ix) for k in ("Close", "Volume"))
            except KeyError:
                pass
        del z
        gc.collect()
        _peak()
        if i + BARS_CHUNK < len(tickers):
            time.sleep(BARS_PAUSE)
    A = pd.DataFrame(px)
    if A.empty:
        raise RuntimeError("일봉을 하나도 못 받음")
    A = A[A.notna().sum(axis=1) >= max(1, A.shape[1] / 5)].sort_index()
    V = pd.DataFrame(vol).reindex(index=A.index, columns=A.columns)
    seen = A.notna().sum().to_numpy()
    out = dict(to252=(A * V).iloc[-252:].fillna(0).mean().to_numpy(), last=[str(A[t].last_valid_index().date()) for t in A.columns], names=list(A.columns), cal=[str(d.date()) for d in A.index[-rows:]], days=seen, close=A.ffill().iloc[-1].to_numpy(),
               to20=(A * V).iloc[-20:].mean().where((A * V).iloc[-20:].notna().sum() >= 15).to_numpy(),
               traded=(A.iloc[-1].notna() & (V.iloc[-1] > 0)).to_numpy(), C=A.ffill().iloc[-rows:].to_numpy())
    _peak()
    return out


# ── SEC 재무: 보고서 한 장 안의 올해 누적 · 작년 같은 누적 ───────────────
def _sec_json(url):
    """→ (JSON 또는 None, HTTP 코드). 404 = 그 태그를 쓴 적이 없음"""
    import requests
    code = []

    def get(*a, **k):
        r = requests.get(*a, **k)
        code.append(r.status_code)
        return r
    r = D["sec"].sec_get(url, get=get)
    return (r.json() if r is not None else None), (code[-1] if code else None)


def month_end(s):
    """가까운 달 말일(SEC 분기 묶음과 같은 방식) → date"""
    d = date.fromisoformat(s)
    this = (d.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    last = d.replace(day=1) - timedelta(days=1)
    return last if (d - last) < (this - d) else this


def _ym(d):
    return d.year * 12 + d.month


def _facts(j, since):
    """companyconcept 의 달러 값 → [(접수번호, 양식, 접수일, 기간 끝, 분기 수, 값)]. 분기 수 0 = 그날 잔액"""
    out = []
    for x in (j or {}).get("units", {}).get("USD", []):
        if x.get("form") in FORMS and x.get("accn") and x.get("val") is not None and str(x.get("filed")) >= since:
            q = round((date.fromisoformat(x["end"]) - date.fromisoformat(x["start"])).days / 91.31) if x.get("start") else 0
            out.append((x["accn"], x["form"], x["filed"], month_end(x["end"]), q, float(x["val"])))
    return out


def fund_rows(cik, rev, ni, assets):
    """rev · ni = [태그별 _facts 결과(앞에 있는 태그부터)], assets = _facts 결과 → 보고서마다 한 줄(오래된 것부터).
    누적: 가장 긴 기간, 같으면 앞 태그. 석 달: 보고서에 있으면 그대로, 연간 보고서는 연간 - 앞 보고서의 9개월"""
    H = {}
    for f in [*assets, *(x for t in [*rev, *ni] for x in t)]:
        h = H.setdefault(f[0], dict(form=f[1], filed=f[2], end=f[3]))
        h["end"] = max(h["end"], f[3])
    T = {}
    for k, tags in (("rev", rev), ("ni", ni)):
        for o, t in enumerate(tags):
            for a, _, _, e, q, v in t:
                w = _ym(H[a]["end"]) - _ym(e)
                if q > 0 and (w == 12 or e == H[a]["end"]):
                    T.setdefault((k, a), {}).setdefault(o, {}).setdefault((w, q), v)
    A = {a: v for a, _, _, e, q, v in assets if q == 0 and e == H[a]["end"]}
    pick, nine = {}, {}
    for (k, a), tags in T.items():
        cur = [(-q, o) for o, z in tags.items() for w, q in z if w == 0 and q <= 4]
        y = min(cur) if cur else None
        full = lambda z: any((0, q) in z and (12, q) in z for q in (1, 4))
        o = min(tags, key=lambda o: (not full(tags[o]), o))
        pick[k, a] = (y and -y[0], y and tags[y[1]][0, -y[0]], y and tags[y[1]].get((12, -y[0])), tags[o])
    order = sorted(H, key=lambda a: (H[a]["end"], H[a]["filed"], a))
    for a in order:
        for k in ("rev", "ni"):
            z = pick.get((k, a), (0, 0, 0, {}))[3]
            if (0, 3) in z:
                nine.setdefault((k, _ym(H[a]["end"])), z)
    out = []
    for a in order:
        h, r = H[a], dict(cik=cik, accn=a, form=H[a]["form"], filed_date=H[a]["filed"], period_end=str(H[a]["end"]), total_assets=A.get(a))
        for k in ("rev", "ni"):
            q, v, p, z = pick.get((k, a), (None, None, None, {}))
            r[k + "_ytd"], r[k + "_prev_ytd"] = v, p
            if k == "ni":
                r["fiscal_quarters"] = q
            n = nine.get((k, _ym(h["end"]) - 3), {})
            for w, c in ((0, k + "_q"), (12, k + "_q_prev")):
                r[c] = z[w, 1] if (w, 1) in z else z[w, 4] - n[w, 3] if (w, 4) in z and (w, 3) in n else None
        out.append(r)
    return sorted(out, key=lambda r: (r["filed_date"], r["accn"]))


def _complete(rows, k):
    """최근 보고서들이 앞 태그만으로 다 채워졌는지(그러면 뒤 태그는 결과를 바꾸지 못함)"""
    return bool(rows) and all(r[k + c] is not None for r in rows[-6:] for c in ("_ytd", "_prev_ytd", "_q", "_q_prev"))


def _hosts(ends, get):
    """그 분기 말 자산이 실린 보고서가 SEC 에서 어느 회사 번호 아래에 있는지 → {접수번호: 회사 번호}. 하루 동안 기억"""
    out, memo = {}, _mem.setdefault("frames", {})
    for y, q in sorted({(e.year, (e.month + 2) // 3) for e in ends}):
        at, m = memo.get((y, q), (0, None))
        if time.time() - at > 86400:
            j, code = get(FRAME.format(y=y, q=q))
            if j is None and code != 404:
                raise ConnectionError(f"SEC {code}")
            m = {x["accn"]: x["cik"] for x in (j or {}).get("data", [])}
            memo[y, q] = (time.time(), m)
            while len(memo) > 6:
                memo.pop(min(memo, key=lambda k: memo[k][0]))
        out.update(m)
    return out


def fetch_fund(cik, get=_sec_json, today=None):
    """회사 하나의 재무. 앞 태그부터 받다가 최근 보고서가 다 채워지면 멈춤 → 줄 목록, 요청이 막혔으면 None.
    지주 · 자회사가 함께 낸 보고서는 SEC 가 자회사 번호에만 붙여 둘 때가 있어(전력 · 리츠), 접수 목록과 견줘 빠진 것을 그쪽에서 채움"""
    today = today or date.today()
    since, lo = str(today - timedelta(days=FUND_KEEP_DAYS + 400)), str(today - timedelta(days=FUND_KEEP_DAYS))

    def pull(c, only=None):
        def one(tag):
            j, code = get(CONCEPT.format(cik=int(c), tag=tag))
            if j is None and code != 404:
                raise ConnectionError(f"SEC {code}")
            return [x for x in _facts(j, since) if only is None or x[0] in only]
        got, assets = {"rev": [], "ni": []}, one("Assets")
        if only is not None and not assets:
            return got, assets
        for k, tags in (("ni", RC.NI_TAGS), ("rev", RC.REV_TAGS)):
            for tag in tags:
                got[k].append(one(tag))
                if _complete(fund_rows(cik, got["rev"], got["ni"], assets), k):
                    break
        return got, assets
    try:
        got, assets = pull(cik)
        if not any(got["rev"]) and not any(got["ni"]):
            return []                                           # 외국 회사 등
        j, code = get(FILINGS.format(cik=int(cik)))
        if j is None and code != 404:
            raise ConnectionError(f"SEC {code}")
        f = ((j or {}).get("filings") or {}).get("recent") or {}
        have = {x[0] for x in assets}
        lost = {a: month_end(e) for a, fm, d, e in zip(f.get("accessionNumber", []), f.get("form", []), f.get("filingDate", []), f.get("reportDate", []))
                if fm in FORMS and d >= lo and e and a not in have}
        if lost:
            where = _hosts(lost.values(), get)
            for c in sorted({where[a] for a in lost if where.get(a, cik) != cik}):
                g2, a2 = pull(c, set(lost) - {x[0] for x in assets})
                assets += a2
                for k in got:
                    got[k] = [(got[k][n] if n < len(got[k]) else []) + (g2[k][n] if n < len(g2[k]) else []) for n in range(max(len(got[k]), len(g2[k])))]
        _mem.setdefault("lost", {})[cik] = sorted(set(lost) - {x[0] for x in assets})
    except ConnectionError:
        return None
    return [r for r in fund_rows(cik, got["rev"], got["ni"], assets) if r["filed_date"] >= lo]


def save_fund(cik, rows):
    F, U, s, now = D["Fund"], D["Universe"], D["db"].session, _utcnow()
    have = {f.accn: f for f in F.query.filter_by(cik=cik).all()}
    for r in rows:
        f = have.pop(r["accn"], None)
        if f is None:
            f = F(cik=cik, accn=r["accn"])
            s.add(f)
        for k, v in r.items():
            setattr(f, k, v)
        f.updated_at = now
    for f in have.values():
        s.delete(f)
    U.query.filter_by(market="US", cik=cik).update({"fund_at": now})
    s.commit()


def growth_at(rows, day):
    """그날 장 마감 뒤에 쓸 성장 셋과 꺾임. rows = 한 회사의 보고서(접수 순, dict), day = YYYY-MM-DD
    성장: 접수 다음 날부터 REPORT_DAYS 까지, 가속은 바로 앞 보고서와의 차이.
    꺾임: 접수한 날부터 다음 보고서까지. 석 달 매출 증가율이 앞 분기보다 낮고 석 달 순이익이 작년 같은 분기보다 적음"""
    nan, x = float("nan"), lambda v: float("nan") if v is None else v
    G = [RC.growth(x(r["rev_ytd"]), x(r["rev_prev_ytd"]), x(r["ni_ytd"]), x(r["ni_prev_ytd"]), r["fiscal_quarters"] or 0, x(r["total_assets"])) for r in rows]
    n = sum(r["filed_date"] < day for r in rows)
    out = (nan, nan, nan)
    if n and (date.fromisoformat(day) - date.fromisoformat(rows[n - 1]["filed_date"])).days - 1 <= RC.REPORT_DAYS:
        out = (*G[n - 1], G[n - 1][0] - G[n - 2][0] if n > 1 else nan)
    P = {}
    for r in rows:
        if r["filed_date"] <= day:
            P.setdefault(_ym(date.fromisoformat(r["period_end"])), r)
    if not P:
        return (*out, False)
    m = max(P, key=lambda k: (P[k]["filed_date"], k))
    g = lambda r: x(r["rev_q"]) / r["rev_q_prev"] - 1 if r and (r["rev_q_prev"] or 0) > 0 else nan
    return (*out, bool(g(P[m]) < g(P.get(m - 3)) and x(P[m]["ni_q"]) < x(P[m]["ni_q_prev"])))


def _fund_dict():
    """{회사 번호: [보고서 dict, …(접수 순)]}"""
    F = D["Fund"]
    out, cols = {}, [c.name for c in F.__table__.columns]
    for f in D["db"].session.query(*(getattr(F, c) for c in cols)).order_by(F.filed_date, F.accn):
        out.setdefault(f.cik, []).append(dict(zip(cols, f)))
    return out


def fund_step(limit_sec=STEP_SEC):
    """받을 차례인 회사를 시간이 되는 만큼. 새 보고서가 나온 회사(fund_at 을 비워 둠)와 처음인 회사부터 → 받은 회사 수"""
    U = D["Universe"]
    L = [c for c, in D["db"].session.query(U.cik).filter(U.market == "US", U.cik.isnot(None), U.fund_at.is_(None), U.cap_rank <= FUND_TOP).order_by(U.cap_rank).limit(20)]
    end, n = time.time() + limit_sec, 0
    for cik in dict.fromkeys(L):
        if time.time() > end:
            break
        rows = fetch_fund(cik)
        if rows is None:
            _mem["retry"]["fund"] = time.time() + 660           # SEC 가 막았거나 끊김. sec_get 도 10분 쉼
            break
        save_fund(cik, rows)
        lost = _mem.get("lost", {}).pop(cik, [])
        S = {k: v for k, v in (state().get("lost") or {}).items() if k != str(cik)}
        save_state(lost={**S, str(cik): lost[-3:]} if lost else S)      # SEC 자료에 아예 없는 보고서(확인 화면용)
        n += 1
    return n


def parse_index(text):
    """SEC 하루 접수 목록(form.idx) → 10-Q · 10-K 를 낸 회사 번호"""
    out = set()
    for ln in text.splitlines():
        if ln.split(" ", 1)[0] in FORMS:
            m = re.search(r"edgar/data/(\d+)/", ln)
            if m:
                out.add(int(m.group(1)))
    return out


def _listed(d, memo):
    """d 가 든 분기에 이미 나온 하루 목록의 날짜들(YYYYMMDD) → 집합, 요청이 막혔으면 None.
    없는 폴더 · 파일을 바로 부르면 403(그 뒤 10분 막힘)이라 위 폴더부터 봄. 새 분기 폴더는 첫 목록이 나올 때 생김"""
    y, q = d.year, (d.month + 2) // 3
    if (y, q) not in memo:
        for path, want in (("", str(y)), (f"{y}/", f"QTR{q}"), (f"{y}/QTR{q}/", None)):
            r = D["sec"].sec_get(DAILY_INDEX + path + "index.json")
            if r is None:
                return None
            names = {x["name"] for x in r.json()["directory"]["item"]}
            if want and want not in names:
                names = set()
                break
        memo[y, q] = {m.group(1) for m in (re.match(r"form\.(\d{8})\.idx", x) for x in names) if m}
    return memo[y, q]


def poll_index(now=None):
    """아직 안 본 날의 접수 목록에서 새 보고서를 낸 회사를 찾아 다시 받을 차례로. 그날 목록은 뉴욕 밤 10시쯤 나옴.
    SEC 와 증시는 쉬는 날이 달라(성금요일은 SEC 만 엶, 콜럼버스데이 · 재향군인의 날은 SEC 만 쉼) 달력 대신 목록으로 가림:
    그날 것이 없는데 더 뒤 날짜 것이 있으면 SEC 가 쉰 날, 뒤 날짜 것도 없으면 아직 안 나온 것"""
    now = (now or datetime.now(timezone.utc)).astimezone(ET)
    last = now.date() if now.hour >= 23 else now.date() - timedelta(days=1)
    done = state().get("index")
    d = date.fromisoformat(done) + timedelta(days=1) if done else last - timedelta(days=4)
    memo, n, U = {}, 0, D["Universe"]
    while d <= last:
        if d.weekday() < 5:
            day, ck = f"{d:%Y%m%d}", set()
            have = _listed(d, memo)
            if have is None:
                return n
            if day in have:
                r = D["sec"].sec_get(f"{DAILY_INDEX}{d.year}/QTR{(d.month + 2) // 3}/form.{day}.idx")
                if r is None:
                    return n
                ck = parse_index(r.text)
            elif max(have, default="") < day:                   # 이 분기에는 뒤 날짜 것이 없음 → 다음 분기까지 봄
                nxt = date(d.year + d.month // 10, (d.month + 2) // 3 % 4 * 3 + 1, 1)
                if nxt > last or not _listed(nxt, memo):
                    return n                                    # 아직 안 나옴(또는 요청이 막힘)
            if d.weekday() == 4:                                # SEC 자료에 없던 보고서가 나중에 채워졌는지 한 주에 한 번
                ck |= {int(c) for c in state().get("lost") or {}}
            for i in range(0, len(ck), 500):
                n += U.query.filter(U.market == "US", U.cik.in_(sorted(ck)[i:i + 500])).update({"fund_at": None}, synchronize_session=False)
            D["db"].session.commit()
        save_state(index=str(d))
        d += timedelta(days=1)
    return n


def sec_closed(day, pages=5):
    """SEC 가 그날 쉬었는지. 여는 날에는 8-K 가 수십 건씩 나오므로 접수 목록에 그날 것이 거의 없으면 쉰 날. 확인하지 못하면 None"""
    sec, on, lo = D["sec"], 0, datetime(*map(int, day.split("-")), tzinfo=ET)
    for p in range(pages):
        r = sec.sec_get(sec.SEC_FEED, params={"action": "getcurrent", "type": RC.EARN["form"], "company": "", "dateb": "", "owner": "include",
                                              "start": p * 100, "count": 100, "output": "atom"})
        L = [x["updated"].replace(tzinfo=timezone.utc).astimezone(ET) for x in sec.parse_feed(r.text)] if r is not None else []
        on += sum(str(t.date()) == day for t in L)
        if on >= 5:
            return False
        if not L or min(L) < lo:
            return True if L else None
    return None


# ── 미국 실적 공시: 8-K 2.02 를 10분마다 이어 받음 ───────────────────────
def scan_window(now):
    """지금 모을 매매일과 (시작, 끝) UTC. 전 거래일 뉴욕 16시 ~ 매매일 10시 0분 59초. 그 사이가 아니면 None"""
    n = now.astimezone(ET)
    d = n.date()
    h, m = map(int, RC.EARN["signal"].split(":"))
    if not (MH.is_trading_day("US", d) and (n.hour, n.minute) <= (h, m + 9)):         # 끝난 뒤 몇 분은 마지막으로 한 번 더 봄
        d = MH.next_trading_day("US", d)
    p = MH.prev_trading_day("US", d)
    a, b = map(int, RC.EARN["since"].split(":"))
    lo, hi = datetime(p.year, p.month, p.day, a, b, tzinfo=ET), datetime(d.year, d.month, d.day, h, m, 59, tzinfo=ET)
    return (str(d), lo, hi) if n >= lo else None


def scan_8k(now=None, pages=15):
    """이어 받아 ai_cache rule_8k:{매매일} 에 저장 → 그 행. items = {접수번호: [회사 번호, 접수 시각(UTC), 2.02 인지(모르면 None)]}.
    gap 이면 못 본 구간이 있음(그날 실적 급등주는 사지 않음)"""
    now = now or datetime.now(timezone.utc)
    w = scan_window(now)
    if not w:
        return None
    day, lo, hi = w
    naive = lambda t: t.astimezone(timezone.utc).replace(tzinfo=None)
    lo, hi, sec = naive(lo), naive(hi), D["sec"]
    row = (D["ai_cache"].get(f"rule_8k:{day}", use_mem=False) or ({},))[0] or dict(to=None, gap=False, items={})
    since = max(lo, datetime.fromisoformat(row["to"]) - timedelta(minutes=10)) if row["to"] else lo
    U = D["Universe"]
    ck = {c for c, in D["db"].session.query(U.cik).filter(U.market == "US", U.cik.isnot(None), U.cap_rank <= RC.EARN["rank"] + 100)}
    seen, reach = [], False
    for p in range(pages):
        r = sec.sec_get(sec.SEC_FEED, params={"action": "getcurrent", "type": RC.EARN["form"], "company": "", "dateb": "", "owner": "include",
                                              "start": p * 100, "count": 100, "output": "atom"})
        if r is None:
            return dict(row, fail=True)                         # 막힘: 저장한 때(to)를 그대로 두고 다음에 이어서
        L = sec.parse_feed(r.text)
        seen += L
        if not L or len(L) < 100 or min(x["updated"] for x in L) < since:
            reach = bool(L)
            break
    if not seen:
        return dict(row, fail=True)
    for x in seen:
        if x["form"] == RC.EARN["form"] and x["cik"] in ck and lo <= x["updated"] <= hi and x["accession"] not in row["items"]:
            it = sec.parse_8k_items(x["summary"])
            row["items"][x["accession"]] = [x["cik"], x["updated"].isoformat(), RC.EARN["item"] in it if it else None]
    for a, z in row["items"].items():                            # 요약에 항목 번호가 없으면 머리글만 받아 확인
        if z[2] is None:
            r = sec.sec_get(f"{sec._filing_dir(z[0], a)}/{a}.hdr.sgml")
            z[2] = RC.EARN["item"] in sec.parse_8k_items(r.text) if r is not None else None
    row["gap"] = bool(row["gap"] or not reach)
    row["to"] = min(naive(now), hi).isoformat()
    D["ai_cache"].put(f"rule_8k:{day}", None, "rule_8k", row, ttl_seconds=14 * 86400, use_mem=False)
    return row


def earn_reports(day):
    """매매일 → (그날 볼 회사 번호 집합, 빠짐없이 봤는지). False 면 그날은 사지 않음"""
    row = (D["ai_cache"].get(f"rule_8k:{day}", use_mem=False) or ({},))[0] or {}
    if not row.get("to"):
        return set(), False
    d, (h, m) = date.fromisoformat(day), map(int, RC.EARN["signal"].split(":"))
    hi = datetime(d.year, d.month, d.day, h, m, 59, tzinfo=ET).astimezone(timezone.utc).replace(tzinfo=None)
    I = row["items"].values()
    return {z[0] for z in I if z[2]}, not row["gap"] and datetime.fromisoformat(row["to"]) >= hi and all(z[2] is not None for z in I)


# ── 장 마감 계산에 넣을 자료 ─────────────────────────────────────────────
def _enough(want, got, what):
    """일봉이 덜 오면 순위가 틀어지므로 멈춤(새로 상장해 60일이 안 된 몇 종목은 빠져도 됨)"""
    miss = set(want) - set(got)
    if len(miss) > len(want) * .05:
        raise RuntimeError(f"{what} 일봉이 덜 옴 {len(want) - len(miss)}/{len(want)}")


def us_inputs(as_of, extra=()):
    """→ (rule_core.us_day 에 넣을 dict, 종목 이름, 꺾인 종목 집합, panel). extra = 목록에서 빠졌어도 넣을 종목(지금 가진 것)"""
    U = D["Universe"]
    L = U.query.filter(U.market == "US", U.cap_rank.isnot(None) | U.ticker.in_(list(extra)), U.shares_outstanding.isnot(None)).order_by(U.cap_rank.is_(None), U.cap_rank).all()
    top = [u.ticker for u in L if u.cap_rank and u.cap_rank <= 500]
    info = {u.ticker: (u.cik, u.shares_outstanding) for u in L}
    D["db"].session.rollback()                    # 일봉을 받는 몇 분 동안 DB 연결을 잡고 있지 않게
    P = panel(list(info), as_of)
    _enough(top, P["names"], "미국")
    F = _fund_dict()
    G = [growth_at(F.get(info[t][0], []), as_of) for t in P["names"]]
    g = np.array([x[:3] for x in G], float)
    cap = P["close"] * np.array([info[t][1] for t in P["names"]])
    return dict(C=P["C"], days=P["days"], to20=P["to20"], cap=cap, traded=P["traded"], rev_g=g[:, 0], ni_up=g[:, 1], rev_acc=g[:, 2]), P["names"], {t for t, x in zip(P["names"], G) if x[3]}, P


def kr_inputs(as_of):
    """→ (rule_core.kr_day 에 넣을 dict, 종목 이름, panel). 시총 하위 20% 를 재려면 전 종목의 거래대금이 필요하고, 1년 일봉은 작은 쪽 30% 만 있으면 됨"""
    U = D["Universe"]
    L = U.query.filter(U.market == "KR", U.cap_rank.isnot(None), U.shares_outstanding.isnot(None)).order_by(U.market_cap).all()
    sh = {u.ticker: u.shares_outstanding for u in L}
    D["db"].session.rollback()
    S = panel(list(sh), as_of, rows=20, min_days=1, days=40)
    _enough(sh, S["names"], "한국")
    cap = S["close"] * np.array([sh[t] for t in S["names"]])
    small = [t for t, c in zip(S["names"], cap) if c <= np.nanquantile(cap, .3)]
    P = panel(small, as_of, min_days=1)
    _enough(small, P["names"], "한국 1년")
    at = {t: i for i, t in enumerate(P["names"])}
    C, days = np.full((len(P["C"]), len(cap)), np.nan), np.zeros(len(cap), int)
    for i, t in enumerate(S["names"]):
        if t in at:
            C[:, i], days[i] = P["C"][:, at[t]], P["days"][at[t]]
    return dict(C=C, days=days, to20=np.nan_to_num(S["to20"]), cap=cap, traded=S["traded"], common=np.ones(len(cap), bool)), S["names"], S


# ── 메모리 점검 (서버에서 처음 한 번 + 소유자 확인 화면) ─────────────────
def rss_mb():
    try:
        with open("/proc/self/status") as f:
            return round(int(re.search(r"VmRSS:\s+(\d+)", f.read()).group(1)) / 1024, 1)
    except Exception:
        return None


def _peak():
    m = rss_mb()
    if m:
        _mem["peak"] = max(_mem.get("peak") or 0, m)


def self_check(now=None):
    """장 마감 계산을 실제 크기로 한 번 돌려 걸린 시간과 메모리를 적음. 주문 없음"""
    out = {}
    for m, f in (("US", us_inputs), ("KR", kr_inputs)):
        day = str(MH.last_started_day(m, now))
        gc.collect()
        t, a = time.time(), rss_mb()
        _mem["peak"] = a
        x, names, *rest = f(day)
        if m == "US":
            r = RC.us_day(**x)
            pick = np.argsort(-np.where(np.isfinite(r["score"]), r["score"], -np.inf), kind="stable")[:20]
            more = dict(target=int(r["target"].sum()), scored=int(np.isfinite(r["score"]).sum()), dip=int(r["dip"].sum()), bad=len(rest[0]))
        else:
            pick, more = RC.kr_day(**x)[:40], {}
        _peak()
        out[m] = dict(day=day, sec=round(time.time() - t), stocks=len(names), rss_before=a, rss_peak=_mem["peak"], picks=[names[i] for i in pick], **more)
        del x, rest
        gc.collect()
        out[m]["rss_after"] = rss_mb()
    return out


# ── 차례 정하기 ──────────────────────────────────────────────────────────
def _closed_day(market, now, wait_min):
    """장이 끝나고 wait_min 분이 지난 마지막 거래일"""
    n = now.astimezone(ET if market == "US" else KST)
    d = n.date()
    w = MH.session_window(market, d)
    if not w or n < datetime(d.year, d.month, d.day, *w[1], tzinfo=n.tzinfo) + timedelta(minutes=wait_min):
        d = MH.prev_trading_day(market, d)
    return str(d)


def _quiet(now):
    """두 시장 모두 장 앞뒤가 아닌 때(메모리 점검용)"""
    for m, z in (("US", ET), ("KR", KST)):
        n = now.astimezone(z)
        w = MH.session_window(m, n.date())
        if w and w[0][0] * 60 + w[0][1] - 60 <= n.hour * 60 + n.minute <= w[1][0] * 60 + w[1][1] + 150:
            return False
    return True


def _due(now):
    """지금 할 일 하나 (이름, 함수, 끝나면 저장할 상태)"""
    import bots.rule_trader as T                                # 숨겨 돌리는 장부: 시각이 정해진 일이 먼저
    z = T.urgent(now)
    if z:
        return z
    s, t = state(), time.time()
    ok = lambda job: t >= _mem["retry"].get(job, 0)
    if ok("8k") and t - _mem["scan"] >= SCAN_GAP and s.get("us_day") and scan_window(now):
        _mem["scan"] = t
        return "8k", scan_8k, {}
    for job, f, key, m in (("us", refresh_us, "us_day", "US"), ("kr", refresh_kr, "kr_day", "KR"), ("etf", refresh_etf, "etf_day", "KR")):
        d = _closed_day(m, now, 90)
        if ok(job) and (s.get(key) or "") < d:
            return job, f, {key: d}
    if ok("index") and t - _mem["poll"] >= POLL_GAP and s.get("us_day"):
        _mem["poll"] = t
        return "index", poll_index, {}
    if ok("fund"):
        U = D["Universe"]
        if D["db"].session.query(U.id).filter(U.market == "US", U.cik.isnot(None), U.fund_at.is_(None), U.cap_rank <= FUND_TOP).first():
            return "fund", fund_step, {}
        if ok("check") and s.get("us_day") and s.get("kr_day") and not s.get("check") and not s.get("check_started") and _quiet(now):
            return "check", self_check, None
    z = T.calc(now)                                             # 장 마감 계산: 목록 · 접수 목록 · 재무를 다 받은 뒤
    if z:
        return z
    if ok("volume") and s.get("etf_day") and _quiet(now):
        import bots.rule_volume as V
        if V.waiting():
            return "volume", lambda: V.step(now), {}
    return None


def tick(now=None):
    """스크리너 순환 스레드가 부름. 5초에 한 번, 일 하나. 예외는 안에서 삼킴. RULE_DATA=0 이면 꺼짐"""
    if os.environ.get("RULE_DATA", "1") == "0" or time.time() - _mem["last"] < TICK_GAP or not _LOCK.acquire(blocking=False):
        return None
    try:
        with D["app"].app_context():
            job = "tick"
            try:
                z = _due(now or datetime.now(timezone.utc))
                if not z:
                    return None
                job, f, mark = z
                D["db"].session.rollback()
                if mark is None:                                # 도중에 서버가 꺼져도 켜질 때마다 되풀이하지 않게 '시작함'부터 저장
                    save_state(check_started=_utcnow().isoformat(timespec="minutes") + "Z")
                    if not (D["ai_cache"].get("rule_data:state", use_mem=False) or ({},))[0].get("check_started"):
                        raise RuntimeError("시작 표시를 저장하지 못해 점검하지 않음")
                r = f()
                if mark is None:
                    save_state(check=r)
                elif mark or job in state().get("errors", {}):
                    save_state(errors={k: v for k, v in state().get("errors", {}).items() if k != job}, **mark)
                    log(f"{job} {r}종목")
                return job, r
            except Exception as e:
                D["db"].session.rollback()
                _failed(job, e)
                return None
    except Exception:
        return None
    finally:
        _mem["last"] = time.time()
        _LOCK.release()


def status():
    """소유자 확인 화면용: 진행 상태 · 시총 상위 50 · 큰 회사 20곳의 최근 보고서 · 오늘 모은 실적 공시 수. 외부 호출 없음"""
    U, F = D["Universe"], _fund_dict()
    n = lambda m: U.query.filter(U.market == m, U.cap_rank.isnot(None)).count()
    top = U.query.filter(U.market == "US", U.cap_rank <= 50).order_by(U.cap_rank).all()
    fund, seen = [], set()
    for u in top:
        r = (F.get(u.cik) or [None])[-1]
        if r and u.cik not in seen and len(fund) < 20:
            seen.add(u.cik)
            fund.append({"ticker": u.ticker, **{k: r[k] for k in ("form", "filed_date", "period_end", "rev_ytd", "rev_prev_ytd", "ni_ytd", "ni_prev_ytd", "total_assets")}})
    import bots.rule_trader as T
    import bots.rule_volume as V
    w = scan_window(datetime.now(timezone.utc))
    k8 = (D["ai_cache"].get(f"rule_8k:{w[0]}", use_mem=False) or ({},))[0] if w else {}
    return {"dry_run": T.report(), "volume": V.report(), "state": state(), "rss_mb": rss_mb(), "count": {m: n(m) for m in ("US", "KR", "KR_ETF")},
            "fund": {"companies": len(F), "waiting": U.query.filter(U.market == "US", U.cik.isnot(None), U.fund_at.is_(None), U.cap_rank <= FUND_TOP).count(), "missing_reports": state().get("lost")},
            "8k": {"day": w and w[0], "to": k8.get("to"), "gap": k8.get("gap"), "reports": sum(bool(z[2]) for z in k8.get("items", {}).values())},
            "us_top50": [{"rank": u.cap_rank, "ticker": u.ticker, "name": u.name, "cap_b": round(u.market_cap / 1e9, 1), "cik": u.cik} for u in top], "fund_top20": fund}
