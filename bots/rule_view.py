"""실험실 화면이 쓰는 규칙 봇의 이름 · 선 색 · 비교 지수. 수익률 · 보유 · 체결은 모두 아레나 계좌(services/lab_api)에서 받음."""
import threading
import time
from bisect import bisect_right
from datetime import date, datetime, timedelta

import bots.rule_data as R
import bots.rule_launch as LA
import bots.rule_trader as T

D = {}                                          # prices = 현재가 묶음 조회, history = 일봉 종가, colors = 옛 봇 색
SLUG = LA.SLUG                                  # 주소에 쓰는 이름
OLD = {"rule_us_lead": "trend_long", "rule_kr_small": "aggressive_momentum", "rule_hybrid": "baseline_quant",
       "rule_us_intraday": "regime_longshort", "rule_kr_intraday": "intraday_scalp"}    # 색을 물려받는 옛 봇
SPY, KODEX, FX = "SPY", "069500.KS", "KRW=X"
INDEX = {"rule_us_lead": "SPY(원화)", "rule_kr_small": "KODEX200", "rule_hybrid": "SPY · KODEX200 반반",
         "rule_us_intraday": "SPY(원화)", "rule_kr_intraday": "KODEX200"}
KEEP = 20                                       # 같은 자료를 다시 쓰는 초
_memo, _lock = {}, threading.Lock()


def init(**k):
    D.update(k)


def _today():
    return str(datetime.now(R.KST).date())


def launched():
    return LA.launched()                        # 전환을 마쳤는지


def _load():
    """지수의 현재가 · 지난 종가 · 환율"""
    today = _today()
    days = max(400, (date.fromisoformat(today) - date.fromisoformat(LA.day() or today)).days + 15)
    H = {s: sorted((x["date"], x["close"]) for x in D["history"](s, days)) for s in (SPY, KODEX, FX)}
    return dict(px=D["prices"]([SPY, KODEX]), fx=R.D["fx"]() or (H[FX][-1][1] if H[FX] else 0.), hist=H, today=today)


def snapshot():
    """잠깐 다시 쓰는 자료. 누가 새로 읽는 동안에는 기다리지 않고 앞의 것을 줌"""
    m = _memo.get("m")
    if m and time.time() - m[1] <= KEEP or not _lock.acquire(blocking=not m):
        return m[0]
    try:
        if _memo.get("m") is m:                     # 기다리는 사이 다른 요청이 새로 읽었으면 그것을 씀
            _memo["m"] = (_load(), time.time())
        return _memo["m"][0]
    finally:
        _lock.release()


# ── 지수 ─────────────────────────────────────────────────────────────────
def _at(L, d):
    """d 까지의 마지막 종가"""
    i = bisect_right(L, (d, float("inf")))
    return L[i - 1][1] if i else None


def _index(z, sym, start):
    """start 종가를 0% 로 한 [(날짜, %)]. 미국은 환율을 곱함"""
    H, us = z["hist"][sym], sym == SPY
    rate = lambda d: _at(z["hist"][FX], d) if us else 1.
    a, r = _at(H, start), rate(start)
    if not a or not r:
        return []
    out = [(start, 0.)] + [(d, (c * rate(d) / a / r - 1) * 100) for d, c in H if start < d <= z["today"]]
    now = z["px"].get(sym)
    if now and z["today"] > start and (not us or z["fx"]):
        out = [x for x in out if x[0] < z["today"]] + [(z["today"], (now * (z["fx"] if us else 1) / a / r - 1) * 100)]
    return out


def _bench(z, key, start):
    if "반반" not in INDEX[key]:
        return _index(z, SPY if "SPY" in INDEX[key] else KODEX, start)
    a, b = _index(z, SPY, start), _index(z, KODEX, start)       # 시작할 때 반씩 사서 그대로 둔 것
    return [(d, (_at(a, d) + _at(b, d)) / 2) for d in sorted({x[0] for x in a + b})] if a and b else []


def overview():
    """start = 전환한 날. 지수는 그 직전 마감이 0% 이고 자료는 시작일부터(앞의 0% 는 화면이 붙임)"""
    z, start, bots = snapshot(), LA.day(), []
    for slug, key in SLUG.items():
        L = _bench(z, key, str(date.fromisoformat(start) - timedelta(days=1))) if start else []
        bots.append(dict(id=slug, name=T.NAMES[key], color=D["colors"].get(OLD[key]), start=start,
                         index=dict(name=INDEX[key], data=[[d, round(v, 3)] for d, v in [p for p in L if p[0] >= start] or L[-1:]])))
    return dict(preview=not start, today=z["today"], bots=bots)
