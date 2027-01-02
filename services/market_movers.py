"""하루에 크게 움직인 종목 기록 (market_movers_daily). 매매하지 않고 기록만 한다.

- close : 미국 본장 마감 5초 뒤. 네이버 미국 전체 등락률 순위(약 5초)를 바로 저장하고 야후 스크리너(+16% 이상) 값으로 덮어씀 → session "regular"
- final : 마감 20분 뒤 한 번 더. 마감 단일가 체결이 늦게 반영된 종가 · 거래대금을 바로잡음
- after : 애프터장 동안 1분마다. 전체 목록을 조금씩 돌며(약 12분에 한 바퀴) 문턱을 넘은 종목을 찾고 상위 30종목은 매분 다시 봄 → "after"
          한 번이라도 문턱을 넘으면 남고, 값은 마지막으로 본 것
- halt  : 한국 정규장 마감 10분 뒤. 거래정지(tradeStopYn) 종목 전부 → "halt". 같은 목록에서 그날 급등한 보통주(KR_SURGE)도 → "regular" (커스텀 봇의 한국 개장 급락 줍기 후보)
- fill_* : 다음 거래일 시가 · 종가를 야후 일봉으로 한꺼번에 채움

새 스레드 없음: tick() 은 시각만 보고 할 일 하나를 app 의 공용 풀에 넘긴다. 예외는 여기서 끝난다. 끄기: MARKET_MOVERS=0
"""
import os
import re
import threading
import time
from datetime import datetime, timedelta, timezone

import market.market_hours as mh

D = {}
UA = {"User-Agent": "Mozilla/5.0"}
NAVER_US = "https://api.stock.naver.com/stock/nation/USA/{order}?page={page}&pageSize=100"
NAVER_POLL = "https://polling.finance.naver.com/api/realtime/worldstock/stock/"
NAVER_KR = "https://stock.naver.com/api/domestic/market/stock/default?tradeType=KRX&marketType=ALL&orderType=marketSum&startIdx={page}&pageSize=500"
US_EXCH = {"NYQ", "NMS", "NGM", "NCM", "ASE", "PCX", "BTS", "TEX"}
#            이름, 시총 하한($), 본장 문턱 %, 애프터장 문턱 %
CAPS = (("mega", 2e11, 3, 2), ("large", 1e10, 5, 3), ("mid", 2e9, 7, 4), ("small", 3e8, 10, 6), ("micro", 0, 15, 8))
GAINER_PCT = 16                    # 저녁 급락 줍기 후보: 본장 상승률
KR_SURGE = {"change": 15, "turnover": 3e10, "price": 1000, "bars": 252}      # 한국 개장 급락 줍기 후보: 상승률 % · 거래대금(원) · 종가(원) 하한 · 상장 뒤 거래일 수
KR_LOOKBACK = 400                  # 상장 거래일 수를 셀 일봉을 받는 기간(일). 약 268거래일
MIN_TURNOVER = 1e5                 # 이보다 적게 거래된 종목은 적지 않음 (후보 구간 $20만~$500만 보다 넉넉히)
AFTER_JUMP = 10                    # 애프터장에서 이만큼(%) 오른 종목은 본장 거래대금과 관계없이 적음
CLOSE_WAIT, FINAL_WAIT, HALT_WAIT = 5, 1200, 600       # 정규장 마감 뒤 몇 초
AFTER_EVERY, AFTER_PAGES, AFTER_TOP = 60, 6, 30        # 애프터장: 주기 · 한 번에 훑는 쪽수 · 매분 다시 보는 종목 수
FILL_AT = {"US": (20, 10), "KR": (18, 0)}              # 그 시장 현지 시각. 미국은 애프터장이 끝난 뒤
FILL_DAYS, CHUNK, PAUSE = 7, 40, 1.5
RETRY = {"close": 15, "final": 120, "after": 60}       # 실패한 일을 다시 하기까지 (그 밖은 30분)
_JOB = threading.Lock()
_mem = {"done": None, "retry": {}, "after_at": 0.0}
_after = {"day": None, "page": 1, "pages": 72, "rows": {}, "code": {}}


def init(deps):
    D.update(deps)


def log(msg):
    D["app"].logger.info(f"[MOVERS] {msg}")


# ── 종목 구분 ───────────────────────────────────────────────────────────
_SUFFIX = re.compile(r"-(P[A-Z]?|PR[A-Z]?|WT[A-Z]?|WS[A-Z]?|WI|UN?|RI?|RT|RWI?)$")      # WI = 발행 전 거래
_NAME = re.compile(r"\bwarrants?\b|\brights\b|\bright\b(?=\s*(exp|\(|$))|\bacquisition\b.*\bunits?\b|\bperp(etual)?\b|\bcum(ul(ative)?)?\b|(?<!american )\bdep(osit[ao]ry)?\.? sh(are)?s?\b"
                   r"|\bds (rep|repstg|1)\b|\bnotes?\b|\bdebentures?\b|\bbonds\b|\btrust (securities|certificates)\b|\d ?%|\bcontingent\b", re.I)
_PREF = re.compile(r"(?<=.)\b(preferred|preference|pref|prf|pfd)\b", re.I)
_PREF_OK = re.compile(r"\b(fund|fd|closed fund|adr)\b|\bincome\b.*\bsecurities\b", re.I)       # 우선주에 투자하는 펀드 · 우선주를 담은 ADR(BBD 등)은 그 자체가 주식처럼 거래됨


def is_common_stock(ticker, name=""):
    """보통주(ADR · 클래스 주식 · 파트너십 지분 포함)인지. 워런트 · 우선주 · 스팩 유닛 · 권리 · 상장 채권이면 False. 티커는 야후 표기.
    이름의 "Units" 만으로는 거르지 않음 — EPD · ET 같은 파트너십의 보통 지분도 Units 라고 적힘(스팩 유닛은 티커로 걸러짐)"""
    t, nm = str(ticker or "").upper(), str(name or "")
    if _SUFFIX.search(t) or len(t) == 5 and t.isalpha() and t[-1] in "WRUPV":     # 나스닥 다섯째 글자: W 워런트 · R 권리 · U 유닛 · P 우선주 · V 발행 전 거래
        return False
    return not _NAME.search(nm) and not (_PREF.search(nm) and not _PREF_OK.search(nm))


def yahoo_ticker(code):
    """네이버 표기 → 야후 표기: GLU PRA → GLU-PA · BIII U → BIII-UN · AIIA RT → AIIA-RI · BRK.B → BRK-B"""
    base, _, tail = str(code).strip().upper().replace(".", " ").replace("-", " ").partition(" ")
    if not tail:
        return base
    if tail[:2] == "PR":
        tail = "P" + tail[2:]
    elif tail[:2] == "WS":
        tail = "WT" + tail[2:]
    return f"{base}-{ {'U': 'UN', 'RT': 'RI', 'R': 'RI'}.get(tail, tail).replace(' ', '') }"


def cap_bucket(cap):
    return next((c[0] for c in CAPS if cap >= c[1]), None) if cap else None


def threshold(bucket, session):
    """그 시총 구간에서 '크게 움직였다'고 보는 등락률 %. 시총을 모르면 가장 높은 문턱"""
    c = next((c for c in CAPS if c[0] == bucket), CAPS[-1])
    return c[2] if session == "regular" else c[3]


def _num(x):
    try:
        v = float(str(x).replace(",", ""))
        return v if abs(v) != float("inf") and v == v else None
    except (TypeError, ValueError):
        return None


def _json(url):
    import requests
    r = requests.get(url, headers=UA, timeout=(4, 8))
    r.raise_for_status()
    return r.json()


def _row(ticker, name, cap, px, pct, session, **kw):
    b = cap_bucket(cap)
    return dict(ticker=ticker, name=(name or "")[:120] or None, cap_bucket=b, is_common=is_common_stock(ticker, name), prev_close=round(px / (1 + pct / 100), 6),
                close_price=px, change_pct=round(pct, 4), **kw) if px and pct is not None and pct > -100 and abs(pct) >= threshold(b, session) else None


# ── 미국 자료 ───────────────────────────────────────────────────────────
def naver_row(s, day, session):
    """네이버 목록 한 줄 → 저장할 줄 | None (그날 거래가 없거나 문턱을 못 넘었거나 거래가 너무 적음)"""
    if s.get("stockEndType") != "stock" or str(s.get("localTradedAt") or "")[:10] != day:
        return None
    if (_num(s.get("accumulatedTradingValueRaw")) or 0) < MIN_TURNOVER and (session == "regular" or (_after_quote(s, day)[1] or 0) < AFTER_JUMP):
        return None                                                    # 본장 거래가 적어도 저녁에 크게 오른 종목은 남김 (저녁 거래대금은 night_movers 가 따로 셈)
    t, nm, cap = yahoo_ticker(s.get("symbolCode")), s.get("stockNameEng") or s.get("stockName"), _num(s.get("marketValueRaw"))
    if session == "regular":
        return _row(t, nm, cap, _num(s.get("closePriceRaw") or s.get("closePrice")), _num(s.get("fluctuationsRatioRaw") or s.get("fluctuationsRatio")), session,
                    volume=_num(s.get("accumulatedTradingVolumeRaw")), turnover_usd=_num(s.get("accumulatedTradingValueRaw")), sample_interval_sec=0)
    px, pct = _after_quote(s, day)
    return _row(t, nm, cap, px, pct, session)


def _after_quote(s, day):
    """→ (애프터장 가격, 본장 종가 대비 %) | (None, None)"""
    o = s.get("overMarketPriceInfo") or {}
    if o.get("tradingSessionType") != "AFTER_MARKET" or str(o.get("localTradedAt") or "")[:10] != day:
        return None, None
    return _num(o.get("overPriceRaw") or o.get("overPrice")), _num(o.get("fluctuationsRatioRaw") or o.get("fluctuationsRatio"))


def naver_ranking(day, order, max_pages=25):
    """미국 전체 등락률 순위(up · down)를 가장 낮은 문턱까지 → 저장할 줄 목록"""
    out = {}
    for p in range(1, max_pages + 1):
        L = _json(NAVER_US.format(order=order, page=p)).get("stocks") or []
        for s in L:
            z = naver_row(s, day, "regular")
            if z:
                out[z["ticker"]] = z
        if not L:
            if p == 1:
                raise RuntimeError(f"네이버 {order} 순위가 비어 있음")
            break
        if abs(_num(L[-1].get("fluctuationsRatio")) or 0) < CAPS[0][2]:
            break
    return list(out.values())


def yahoo_gainers(day, screen=None):
    """야후 스크리너의 그날 +16% 이상 미국 주식 → 저장할 줄 목록"""
    import yfinance as yf
    q = yf.EquityQuery("and", [yf.EquityQuery("eq", ["region", "us"]), yf.EquityQuery("gte", ["percentchange", GAINER_PCT])])
    out, seen = {}, 0
    for p in range(4):
        r = (screen or yf.screen)(q, size=250, offset=p * 250, sortField="percentchange", sortAsc=False)
        L = r.get("quotes") or []
        seen += len(L)
        for x in L:
            px, pct, vol, at = (_num(x.get(k)) for k in ("regularMarketPrice", "regularMarketChangePercent", "regularMarketVolume", "regularMarketTime"))
            if x.get("exchange") not in US_EXCH or x.get("quoteType", "EQUITY") != "EQUITY" or not px or not at or str(datetime.fromtimestamp(at, mh.TZ["US"]).date()) != day:
                continue
            if px * (vol or 0) >= MIN_TURNOVER and (z := _row(str(x["symbol"]).upper(), x.get("longName") or x.get("shortName"), _num(x.get("marketCap")), px, pct, "regular",
                                                              volume=vol, turnover_usd=px * vol, sample_interval_sec=0)):
                z["prev_close"] = _num(x.get("regularMarketPreviousClose")) or z["prev_close"]
                out[z["ticker"]] = z
        if not L or seen >= (r.get("total") or 0):
            break
    return list(out.values())


# ── 저장 ────────────────────────────────────────────────────────────────
def save(day, market, session, rows):
    """같은 (날짜, 시장, 세션, 종목)이 있으면 준 칸만 고침 — 다시 돌려도 줄이 늘지 않고 next_* 는 그대로"""
    if not rows:
        return 0
    T, s, now = D["Movers"].__table__, D["db"].session, datetime.now(timezone.utc).replace(tzinfo=None)
    if s.get_bind().dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert
    V = [dict(z, trade_date=day, market=market, session=session, created_at=now, updated_at=now) for z in {z["ticker"]: z for z in rows}.values()]
    key = ["trade_date", "market", "session", "ticker"]
    for i in range(0, len(V), 50):                                     # 한 번에 넣는 줄은 모두 같은 칸이어야 함 (같은 자료에서 만든 줄)
        q = insert(T).values(V[i:i + 50])
        s.execute(q.on_conflict_do_update(index_elements=key, set_={c: q.excluded[c] for c in V[0] if c not in (*key, "created_at")}))
    s.commit()
    return len(V)


# ── 할 일 ───────────────────────────────────────────────────────────────
def collect_close(day):
    """미국 본장 급등 · 급락. 네이버 상승 순위 먼저(가장 급한 +16% 후보가 여기 있음) → 야후 +16% → 네이버 하락 순위"""
    errs, n = [], {}
    for name, fn in (("naver_up", lambda: naver_ranking(day, "up")), ("yahoo", lambda: yahoo_gainers(day)), ("naver_down", lambda: naver_ranking(day, "down"))):
        try:
            n[name] = save(day, "US", "regular", fn())
        except Exception as e:
            D["db"].session.rollback()
            errs.append(name)
            log(f"{day} {name} 실패: {type(e).__name__}: {str(e)[:150]}")
    if "naver_down" in errs or {"naver_up", "yahoo"} <= set(errs):     # 상승 쪽은 두 곳 가운데 하나면 됨
        raise RuntimeError("본장 수집 실패: " + ", ".join(errs))
    if not n.get("naver_up") and not n.get("yahoo"):
        raise RuntimeError("오늘 자 상승 종목이 없음 (목록이 아직 어제 것)")
    return n


def collect_after(day):
    """애프터장 1분 차례: 목록 AFTER_PAGES 쪽 + 지금까지 찾은 것 가운데 많이 움직인 AFTER_TOP 종목 다시 보기"""
    A = _after
    if A["day"] != day:
        A.update(day=day, page=1, rows={}, code={})
    fresh = {}
    for _ in range(AFTER_PAGES):
        j = _json(NAVER_US.format(order="marketValue", page=A["page"]))
        L = j.get("stocks") or []
        A["pages"] = max(1, -(-int(j.get("totalCount") or 0) // 100)) if L else A["pages"]
        for s in L:
            z = naver_row(s, day, "after")
            if z:
                fresh[z["ticker"]], A["code"][z["ticker"]] = z, s.get("reutersCode")
        A["page"] = A["page"] + 1 if L and A["page"] < A["pages"] else 1
    A["rows"].update(fresh)
    lap = -(-A["pages"] // AFTER_PAGES) * AFTER_EVERY
    for z in fresh.values():
        z.update(volume=None, turnover_usd=None, sample_interval_sec=lap)
    top = sorted((t for t in A["rows"] if A["code"].get(t)), key=lambda t: -abs(A["rows"][t]["change_pct"]))[:AFTER_TOP]
    if top:
        by = {s.get("reutersCode"): s for s in _json(NAVER_POLL + ",".join(A["code"][t] for t in top)).get("datas") or []}
        for t in top:
            px, pct = _after_quote(by.get(A["code"][t]) or {}, day)
            if px and pct is not None:                                 # 문턱 아래로 되돌아와도 마지막 값을 적음
                A["rows"][t].update(close_price=px, change_pct=pct, sample_interval_sec=AFTER_EVERY)
                fresh[t] = A["rows"][t]
    return save(day, "US", "after", list(fresh.values()))


def collect_halts(day, download=None):
    """한국 거래정지 종목 전부(등락률 무관)와 그날 급등한 보통주. 네이버 전 종목 요청 6건을 같이 씀"""
    out, up, listed, n = [], [], {}, 0
    for p in range(12):
        L = _json(NAVER_KR.format(page=p))
        n += len(L)
        for x in L:
            if str(x.get("sosok")) not in ("0", "1"):                  # 코넥스(2)는 뺌
                continue
            px, chg, code, nm = _num(x.get("nowPrice")), _num(x.get("prevChangePrice")) or 0, x["itemcode"], x["itemname"]
            z = dict(ticker=code + (".KS" if str(x["sosok"]) == "0" else ".KQ"), name=nm[:120], cap_bucket=None,
                            is_common=x.get("type") in ("ST", "FS", "DR") and code[-1] == "0" and "스팩" not in nm, prev_close=px - chg if px else None, close_price=px,
                            change_pct=_num(x.get("prevChangeRate")), volume=_num(x.get("tradeVolume")), turnover_krw=_num(x.get("tradeAmount")), sample_interval_sec=0)
            if x.get("tradeStopYn") == "Y":
                out.append(z)
            elif z["is_common"] and str(x.get("manageStatusGb") or "0") == "0" and (z["change_pct"] or 0) >= KR_SURGE["change"] and (z["turnover_krw"] or 0) >= KR_SURGE["turnover"] and (px or 0) >= KR_SURGE["price"]:
                up.append(z)                                           # 관리종목 · 정리매매(0 이 아닌 값)는 뺌
                listed[z["ticker"]] = str(x.get("listedDate") or "")
        if len(L) < 500:
            break
    if n < 2000:
        raise RuntimeError(f"한국 목록이 덜 옴 {n}")
    done = save(day, "KR", "halt", out)
    D["db"].session.commit()                                           # 일봉을 받는 동안 DB 연결을 잡아 두지 않음
    old, lost = _old_enough([z["ticker"] for z in up], day, listed, download) if up else (set(), [])
    save(day, "KR", "regular", [z for z in up if z["ticker"] in old])
    if lost:                                                           # 받은 것은 저장해 두고, 못 받은 종목 때문에 나중에 다시 함
        raise RuntimeError("한국 급등주 일봉을 못 받음: " + ", ".join(lost)[:120])
    return done


def _old_enough(names, day, listed, download=None):
    """→ (상장한 지 KR_SURGE["bars"] 거래일이 지난 종목, 일봉을 못 받은 종목). listed = {종목: 상장일 YYYYMMDD}. 받기 자체가 실패하면 예외를 그대로 올림"""
    last, ok, lost = datetime.strptime(day, "%Y-%m-%d").date(), set(), []
    for i in range(0, len(names), CHUNK):
        part = names[i:i + CHUNK]
        if i and download is None:
            time.sleep(PAUSE)
        df = (download or _download)(part, str(last - timedelta(days=KR_LOOKBACK)), str(last + timedelta(days=1)))
        for t in part:
            try:
                bars = {str(k)[:10] for k in df[t].dropna(subset=["Close"]).index} | {day}      # 오늘 봉은 아직 없을 수 있음
            except (KeyError, TypeError):
                bars = {day}
            if len(bars) >= KR_SURGE["bars"]:
                ok.add(t)
            elif len(bars) == 1 and not listed.get(t, "") > (last - timedelta(days=30)).strftime("%Y%m%d"):      # 갓 상장한 종목은 일봉이 없는 것이 정상
                lost.append(t)
        del df
    return ok, lost


def _download(tickers, start, end):
    import yfinance as yf
    return yf.download(tickers, start=start, end=end, interval="1d", group_by="ticker", auto_adjust=False, actions=True, threads=True, progress=False)


def fill_next(market, day, download=None):
    """day(장이 끝난 거래일)까지의 일봉으로 비어 있는 next_open · next_close 를 채움 → 채운 줄 수.
    다음 거래일에 거래가 없었으면(계속 정지) 비워 둔다. 야후 값은 뒤의 분할로 이미 고쳐진 값이라 trade_date 때의 주식 수로 되돌림"""
    M, s = D["Movers"], D["db"].session
    last = datetime.strptime(day, "%Y-%m-%d").date()
    L = M.query.filter(M.market == market, M.next_open.is_(None), M.trade_date < day, M.trade_date >= str(last - timedelta(days=FILL_DAYS))).all()
    want = {}
    for r in L:
        nxt = mh.next_trading_day(market, datetime.strptime(r.trade_date, "%Y-%m-%d").date())
        if nxt <= last:
            want.setdefault(r.ticker, []).append((r.id, r.trade_date, str(nxt)))
    s.commit()                                                         # 받는 동안 DB 연결을 잡아 두지 않음
    names, got, n = sorted(want), 0, 0
    for i in range(0, len(names), CHUNK):
        part = names[i:i + CHUNK]
        if i and download is None:
            time.sleep(PAUSE)
        df = (download or _download)(part, min(d for t in part for _, d, _ in want[t]), str(last + timedelta(days=1)))
        for t in part:
            try:
                one = df[t].dropna(subset=["Open", "Close"])
            except (KeyError, TypeError):
                continue
            got += len(one) > 0
            bars = {str(k)[:10]: v for k, v in zip(one.index, one.to_dict("records"))}
            for rid, d0, nxt in want[t]:
                b = bars.get(nxt)
                if not b or not (b.get("Volume") or 0) > 0:
                    continue
                f = 1.0
                for k, v in bars.items():
                    r = v.get("Stock Splits") or 0
                    if k > d0 and r > 0:
                        f *= r
                n += M.query.filter_by(id=rid).update({"next_open": round(float(b["Open"]) * f, 6), "next_close": round(float(b["Close"]) * f, 6)})
        s.commit()
        del df
    if len(names) >= 10 and got < len(names) / 2:
        raise RuntimeError(f"일봉이 덜 옴 {got}/{len(names)}")
    return n


# ── 차례 ────────────────────────────────────────────────────────────────
def _done():
    if _mem["done"] is None:
        _mem["done"] = (D["ai_cache"].get("market_movers:done", use_mem=False) or ({},))[0] or {}
    return _mem["done"]


def _mark(*jobs, day):
    z = _done()
    z.update({j: day for j in jobs})
    D["ai_cache"].put("market_movers:done", None, "market_movers", z, use_mem=False)


def _closed_sec(market, now):
    """오늘(현지) 정규장이 끝난 지 몇 초인지 → (날짜, 초) | (None, None) 휴장 · 아직 안 끝남. 반일장 · 수능일도 그날의 마감 시각으로"""
    n = datetime.fromtimestamp(now, mh.TZ[market])
    w = mh.session_window(market, n.date())
    if not w:
        return None, None
    sec = (n - n.replace(hour=w[1][0], minute=w[1][1], second=0, microsecond=0)).total_seconds()
    return (str(n.date()), sec) if sec >= 0 else (None, None)


def _due(now):
    """지금 할 일 하나 → (이름, 날짜) | None. 급한 것부터"""
    done, jobs = _done(), []
    us, sec = _closed_sec("US", now)
    if us:
        jobs += [("close", us, sec >= CLOSE_WAIT), ("final", us, sec >= FINAL_WAIT)]
        if mh.us_session(datetime.fromtimestamp(now, timezone.utc)) == "afterhours" and sec >= AFTER_EVERY and not 0 <= now - _mem["after_at"] < AFTER_EVERY - 5:
            jobs.append(("after", us, True))
    kr, ksec = _closed_sec("KR", now)
    if kr:
        jobs.append(("halt", kr, ksec >= HALT_WAIT))
    for m, d in (("US", us), ("KR", kr)):
        if d:
            n = datetime.fromtimestamp(now, mh.TZ[m])
            jobs.append((f"fill_{m}", d, (n.hour, n.minute) >= FILL_AT[m]))
    return next(((j, d) for j, d, ok in jobs if ok and done.get(j) != d and _mem["retry"].get(j, 0) <= now), None)


def _run(job, day, now):
    """할 일 하나 (공용 풀에서). 끝나면 자리를 비움"""
    t0 = time.monotonic()
    try:
        with D["app"].app_context():
            try:
                if job in ("close", "final"):
                    n = collect_close(day)
                    _mark(*(("close", "final") if job == "final" or _closed_sec("US", now)[1] >= FINAL_WAIT else ("close",)), day=day)
                elif job == "after":
                    n = collect_after(day)
                else:
                    n = collect_halts(day) if job == "halt" else fill_next(job[5:], day)
                    _mark(job, day=day)
                _mem["retry"].pop(job, None)
                if job != "after":
                    log(f"{job} {day}: {n} ({time.monotonic() - t0:.1f}초)")
            except Exception as e:
                D["db"].session.rollback()
                wait = RETRY.get(job, 1800)
                if job == "close" and (_closed_sec("US", now)[1] or 0) > 600:      # 10분 넘게 안 되면 천천히
                    wait = 600
                _mem["retry"][job] = now + time.monotonic() - t0 + wait
                D["app"].logger.warning(f"[MOVERS] {job} {day} 실패: {type(e).__name__}: {str(e)[:200]}")
            finally:
                D["db"].session.remove()
    finally:
        _JOB.release()


def tick(now=None):
    """스케줄러 루프가 자주 부름. 기다리지 않고, 어떤 예외도 밖으로 내지 않는다"""
    if os.environ.get("MARKET_MOVERS", "1") == "0" or not D or not _JOB.acquire(blocking=False):
        return None
    now, handed = time.time() if now is None else now, False
    try:
        z = _due(now)
        if z:
            if z[0] == "after":
                _mem["after_at"] = now
            D["submit"](_run, *z, now)
            handed = True
        return z
    except Exception as e:
        D["app"].logger.warning(f"[MOVERS] tick 실패: {type(e).__name__}: {str(e)[:200]}")
        return None
    finally:
        if not handed:
            _JOB.release()
