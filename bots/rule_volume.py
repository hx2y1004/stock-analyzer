"""토스 1분봉과 일봉의 거래량이 같은 기준인지 서버에서 한 번 재는 일 (실험실 새 봇 3단계의 첫 확인). 주문 없음.
거래대금 상위 미국 20종목 · 한국 ETF 20종목(지난번에 잰 종목이 있으면 그대로) × DAYS 의 3거래일. 두 시장이 모두 쉴 때 한 번에 한 종목씩.
비율 = 정규장 1분봉 거래량 합 ÷ 같은 날 일봉 거래량. 일봉은 봇이 쓰는 야후 것이고, 토스 일봉은 견주려고 함께 적음.
장중 봇의 '평소 대비 거래대금'은 분봉 거래대금 ÷ 20일 평균 일봉 거래대금이라, 이 비율이 연구 자료와 다르면 점수가 틀어짐.
첫 번째(v1)에서 안 것: 1분봉 이름표가 1분 늦음(LATE), 미국 분봉 거래량은 연구 자료의 0.82배(rule_trader.US_VOLUME 에서 맞춤, 여기서는 그대로 잼)
"""
import time
from datetime import date, datetime, timedelta

import numpy as np

import bots.rule_data as R
import market.market_hours as MH

KEY, OLD = "rule_volume:v2", "rule_volume:v1"  # 다시 재려면 번호를 올림
TOP, PAUSE = 20, .25
DAYS = {"US": ["2026-12-21", "2026-12-22", "2026-12-23"], "KR_ETF": ["2026-12-22", "2026-12-23", "2026-12-24"]}
LATE = {"US": 1, "KR": 1}                    # 토스 1분봉 이름표가 늦은 분 수: 이름표 9:01 = 9:00:00~9:00:59 거래
RAW = {"tickers": ("AAPL", "MU", "TSLA"), "day": "2026-12-23", "labels": (("09:29", "09:33"), ("15:57", "16:02"))}      # 이름표를 눈으로 볼 봉
MARKETS = {"US": "US", "KR_ETF": "KR"}
RESEARCH = {"US": {"ratio": "0.67~0.83", "first30": "0.10~0.12"}, "KR_ETF": {"ratio": "1.00", "first30": "0.24~0.30"}}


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


def minute_bars(ticker, market, day, until=None, have=None):
    """→ [(개장 뒤 몇 분째, 시, 고, 저, 종, 거래량), …] 정규장만, 거래가 있던 분만. 개장(또는 have 의 끝)까지 닿지 못하면 None.
    몇 분째 = 이름표 - 개장 - LATE. 이름표로 개장 + LATE 분부터 마감까지(미국 9:31~16:00). 한국 종가 단일가(이름표 = 마감 시각)는 390분째.
    until = 이 분보다 앞까지만, have = 앞서 받은 봉(그 뒤만 이어 받음)"""
    import services.toss_api as toss
    tz, d, late = R.KST if market == "KR" else R.ET, date.fromisoformat(day), LATE[market]
    lo, close = (datetime(d.year, d.month, d.day, *w, tzinfo=tz) for w in MH.session_window(market, d))
    label = lambda m: lo + timedelta(minutes=m + late)           # m 분째 봉의 이름표
    hi = close + timedelta(minutes=1 if market == "KR" else late)
    if until:
        hi = min(hi, label(until))
    got, before, reach = {}, hi.isoformat(), False
    stop = min(label(have[-1][0]), close) if have else label(0)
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
    nth = lambda t: int(((t if market == "KR" and t == close else t - timedelta(minutes=late)) - lo).total_seconds() // 60)
    v = [(nth(t), *x) for t, x in sorted(got.items()) if label(0) <= t < hi and None not in x and x[4] > 0]
    v = [x for x in v if not until or x[0] < until]
    if have and reach:
        new = {x[0] for x in v}
        v = [x for x in have if x[0] not in new] + v
    return v if reach or v and v[0][0] < 5 else None


def minute_volume(ticker, market, day):
    """→ (정규장 1분봉 거래량 합, 첫 30분 합, 봉 수)"""
    v = minute_bars(ticker, market, day)
    return v and (sum(x[5] for x in v), sum(x[5] for x in v if x[0] < 30), len(v))


def toss_daily(ticker):
    import services.toss_api as toss
    rows, _ = toss._get_candles_page(toss.to_toss_symbol(ticker), count=10)
    time.sleep(PAUSE)
    return {str(x["timestamp"])[:10]: toss._f(x.get("volume")) for x in rows}


def raw_bars(ticker):
    """RAW 의 봉을 토스가 준 이름표 그대로 → [[이름표, 시가, 종가, 거래량], …]"""
    import services.toss_api as toss
    d, out = date.fromisoformat(RAW["day"]), {}
    for a, b in RAW["labels"]:
        end = datetime(d.year, d.month, d.day, *map(int, b.split(":")), tzinfo=R.ET) + timedelta(minutes=1)
        rows, _ = toss._get_candles_page(toss.to_toss_symbol(ticker), count=12, before=end.isoformat(), interval="1m")
        time.sleep(PAUSE)
        for x in rows:
            t = datetime.fromisoformat(str(x["timestamp"]).replace("Z", "+00:00"))
            t = t.astimezone(R.ET) if t.tzinfo else t
            if str(t.date()) == RAW["day"] and a <= t.strftime("%H:%M") <= b:
                out[t.strftime("%H:%M")] = [x["timestamp"], *(toss._f(x.get(k)) for k in ("openPrice", "closePrice", "volume"))]
    return [out[k] for k in sorted(out)]


def start(now):
    U, old = R.D["Universe"], ((R.D["ai_cache"].get(OLD, use_mem=False) or (None,))[0] or {}).get("rows") or {}
    z = {"started": R._utcnow().isoformat(timespec="minutes") + "Z", "days": DAYS, "rows": {}, "todo": [["RAW", t] for t in RAW["tickers"]], "errors": {}, "raw": {}}
    for u in MARKETS:
        L = U.query.filter(U.market == u, U.cap_rank.isnot(None)).order_by(U.turnover.desc()).limit(TOP).all()
        T = {t: x["name"] for t, x in (old.get(u) or {}).items()} or {x.ticker: x.name for x in L}
        R.D["db"].session.rollback()
        q = R._download(list(T), DAYS[u][0], date.fromisoformat(DAYS[u][-1]) + timedelta(days=1))
        z["rows"][u] = {}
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
        row = z["rows"][u][t] if u != "RAW" else z["raw"].setdefault(t, {"days": {}})
        try:
            if u == "RAW":
                row["days"][RAW["day"]] = raw_bars(t)
            else:
                row["toss"] = {d: v for d, v in toss_daily(t).items() if d in z["days"][u]}
            for d in z["days"].get(u, ()):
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
    out = {"state": "끝" if z.get("done") else f"{len(z['todo'])}종목 남음", "started": z["started"], "done": z.get("done"), "errors": z["errors"], "summary": {}, "raw": {"day": RAW["day"], "columns": ["토스 이름표", "시가", "종가", "거래량"], **{t: x["days"].get(RAW["day"]) for t, x in z["raw"].items()}}, "stocks": {}}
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
