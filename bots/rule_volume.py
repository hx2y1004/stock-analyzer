"""토스 1분봉과 일봉의 거래량이 같은 기준인지 서버에서 한 번 재는 일 (실험실 새 봇 3단계의 첫 확인). 주문 없음.
거래대금 상위 미국 20종목 · 한국 ETF 20종목 × 하루 전체가 열린 최근 3거래일. 두 시장이 모두 쉴 때 한 번에 한 종목씩.
비율 = 정규장 1분봉 거래량 합 ÷ 같은 날 일봉 거래량. 일봉은 봇이 쓰는 야후 것이고, 토스 일봉은 견주려고 함께 적음.
장중 봇의 '평소 대비 거래대금'은 분봉 거래대금 ÷ 20일 평균 일봉 거래대금이라, 이 비율이 연구 자료와 다르면 점수가 틀어짐
"""
import time
from datetime import date, datetime, timedelta

import numpy as np

import bots.rule_data as R
import market.market_hours as MH

KEY = "rule_volume:v1"                       # 다시 재려면 번호를 올림
TOP, DAYS, PAUSE = 20, 3, .25
MARKETS = {"US": "US", "KR_ETF": "KR"}
RESEARCH = {"US": {"ratio": "0.67~0.83", "first30": "0.10~0.12"}, "KR_ETF": {"ratio": "1.00", "first30": "0.24~0.30"}}
FULL = 390                                   # 하루 전체가 열린 날의 정규장 길이(분)


def _load():
    return (R.D["ai_cache"].get(KEY, use_mem=False) or (None,))[0]


def _save(z):
    R.D["ai_cache"].put(KEY, None, "rule_data", z, use_mem=False)


def waiting():
    if R._mem.get("volume_done"):
        return False
    import services.toss_api as toss
    z = _load() or {}
    R._mem["volume_done"] = bool(z.get("done"))
    return not z.get("done") and toss.is_enabled()


def full_days(market, now):
    d, out = date.fromisoformat(R._closed_day(market, now, 90)), []
    while len(out) < DAYS:
        (a, b), (c, e) = MH.session_window(market, d)
        if c * 60 + e - a * 60 - b >= FULL:
            out.append(str(d))
        d = MH.prev_trading_day(market, d)
    return out[::-1]


def minute_bars(ticker, market, day, until=None, have=None):
    """→ [(개장 뒤 몇 분째, 시, 고, 저, 종, 거래량), …] 정규장만, 거래가 있던 분만. 개장까지 닿지 못하면 None.
    한국은 15시 30분 봉(종가 단일가)까지, 미국은 16시 전까지(연구 자료와 같은 범위). until = 이 분보다 앞까지만, have = 앞서 받은 봉(그 뒤만 이어 받음)"""
    import services.toss_api as toss
    tz, d = R.KST if market == "KR" else R.ET, date.fromisoformat(day)
    lo, hi = (datetime(d.year, d.month, d.day, *w, tzinfo=tz) for w in MH.session_window(market, d))
    hi = lo + timedelta(minutes=until) if until else hi + timedelta(minutes=int(market == "KR"))
    got, before, reach = {}, hi.isoformat(), False
    stop = lo + timedelta(minutes=have[-1][0]) if have else lo
    for _ in range(5):
        rows, nxt = toss._get_candles_page(toss.to_toss_symbol(ticker), before=before, interval="1m")
        time.sleep(PAUSE)
        at = {}
        for x in rows:
            t = datetime.fromisoformat(str(x["timestamp"]).replace("Z", "+00:00"))
            at[t if t.tzinfo else t.replace(tzinfo=tz)] = [toss._f(x.get(k)) for k in ("openPrice", "highPrice", "lowPrice", "closePrice", "volume")]
        got.update(at)
        reach = bool(at) and min(at) <= stop
        if reach or not at:
            break
        old, before = before, nxt or min(at).isoformat()
        if before == old:
            break
    v = [(int((t - lo).total_seconds() // 60), *x) for t, x in sorted(got.items()) if lo <= t < hi and None not in x and x[4] > 0]
    if have and reach:
        new = {x[0] for x in v}
        v = [x for x in have if x[0] not in new] + v
    return v if v and (reach or v[0][0] < 5) else None


def minute_volume(ticker, market, day):
    """→ (정규장 1분봉 거래량 합, 첫 30분 합, 봉 수)"""
    v = minute_bars(ticker, market, day)
    return v and (sum(x[5] for x in v), sum(x[5] for x in v if x[0] < 30), len(v))


def toss_daily(ticker):
    import services.toss_api as toss
    rows, _ = toss._get_candles_page(toss.to_toss_symbol(ticker), count=10)
    time.sleep(PAUSE)
    return {str(x["timestamp"])[:10]: toss._f(x.get("volume")) for x in rows}


def start(now):
    U = R.D["Universe"]
    z = {"started": R._utcnow().isoformat(timespec="minutes") + "Z", "days": {}, "rows": {}, "todo": [], "errors": {}}
    for u, m in MARKETS.items():
        L = U.query.filter(U.market == u, U.cap_rank.isnot(None)).order_by(U.turnover.desc()).limit(TOP).all()
        T, days = {x.ticker: x.name for x in L}, full_days(m, now)
        R.D["db"].session.rollback()
        q = R._download(list(T), days[0], date.fromisoformat(days[-1]) + timedelta(days=1))
        z["days"][u], z["rows"][u] = days, {}
        for t, name in T.items():
            v = q[t]["Volume"].dropna()
            z["rows"][u][t] = {"name": name, "days": {}, "yahoo": {str(i.date()): float(x) for i, x in v.items()}}
            z["todo"].append([u, t])
    return z


def step(now):
    """처음이면 종목과 날을 정하고, 그 뒤로는 부를 때마다 한 종목"""
    z = _load()
    if z is None:
        z = start(now)
    elif z["todo"]:
        u, t = z["todo"].pop(0)
        row = z["rows"][u][t]
        try:
            row["toss"] = {d: v for d, v in toss_daily(t).items() if d in z["days"][u]}
            for d in z["days"][u]:
                row["days"][d] = minute_volume(t, MARKETS[u], d)
        except Exception as e:
            z["errors"][t] = f"{type(e).__name__}: {str(e)[:120]}"
        else:
            z["errors"].pop(t, None)
        row["tries"] = row.get("tries", 0) + 1
        if row["tries"] < 2 and (t in z["errors"] or not all(row["days"].values())):
            z["todo"].append([u, t])                            # 못 받은 것은 맨 뒤에서 한 번 더
    if not z["todo"]:
        z["done"] = R._utcnow().isoformat(timespec="minutes") + "Z"
    _save(z)
    return len(z["todo"])


def report():
    """확인 화면용. 가운데값 · 가장 작은 값 · 가장 큰 값 [median, min, max]"""
    import services.toss_api as toss
    z = _load()
    if not z:
        return {"state": "아직 안 잼" if toss.is_enabled() else "토스 키 없음"}
    mid = lambda L: [round(float(f(L)), 3) for f in (np.median, np.min, np.max)] if L else None
    out = {"state": "끝" if z.get("done") else f"{len(z['todo'])}종목 남음", "started": z["started"], "done": z.get("done"), "errors": z["errors"], "summary": {}, "stocks": {}}
    for u, rows in z["rows"].items():
        A = {"ratio": [], "ratio_toss_daily": [], "first30": []}
        tab = out["stocks"][u] = []
        for t, r in rows.items():
            line = {"ticker": t, "name": r["name"], "days": {}}
            for d, m in r["days"].items():
                if not m:
                    line["days"][d] = None
                    continue
                y, s = r["yahoo"].get(d), (r.get("toss") or {}).get(d)
                x = {"ratio": m[0] / y if y else None, "ratio_toss_daily": m[0] / s if s else None, "first30": m[1] / m[0]}
                for k, v in x.items():
                    if v is not None:
                        A[k].append(v)
                line["days"][d] = {**{k: v and round(v, 3) for k, v in x.items()}, "bars": m[2]}
            tab.append(line)
        out["summary"][u] = {"days": z["days"][u], "count": len(A["first30"]), **{k: mid(v) for k, v in A.items()}, "research": RESEARCH[u]}
    return out
