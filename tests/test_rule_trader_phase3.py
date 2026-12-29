"""규칙 봇의 나눠 사고팔기 · 자료 함수(bots/rule_trader.py) — 손으로 만든 자료로만 봄. 계좌에 직접 매매하는 흐름은 tests/test_rule_direct.py.
실행: python -m pytest tests/test_rule_trader_phase3.py -q
"""
import os
import random
import sys
import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_rule_data_phase2 import env  # noqa: F401  (같은 가짜 DB · SEC)

import bots.rule_book as RB
import bots.rule_data as R
import bots.rule_trader as T



# ── 나눠 사고파는 장부 ───────────────────────────────────────────────────
def test_slow_book_equals_plain_book_without_limit():
    """한도에 걸리지 않고 다 팔 수 있으면 rule_book.Small 과 한 건도 다르지 않음"""
    for seed in range(40):
        g = random.Random(seed)
        names = [f"{i:06d}.KQ" for i in range(60)]
        a, b = RB.Small(1e8), T.SlowSmall(1e8)
        px = {t: g.uniform(500, 60000) for t in names}
        for d in range(12):
            chk = d % 4 == 0
            top = g.sample(names, 45) if chk else []
            for z in (a, b):
                z.after_close(px, top, chk)
            px = {t: v * g.uniform(.8, 1.25) for t, v in px.items()}
            no = set(g.sample(names, 5))
            a.at_open(px, no)
            b.at_open(px, dict.fromkeys(names, 1e15), no)
        k = lambda z: [(i, w, t, q, p) for i, w, t, q, p, _ in z.log]
        assert k(a) == k(b) and a.cash == pytest.approx(b.cash) and a.sell == b.sell


def test_slow_book_splits_orders_over_days():
    b = T.SlowSmall(1e8)
    b.after_close({}, ["A", "B"], True)
    for d in range(3):                                      # A 는 하루 1,000주, B 는 한 번에
        b.at_open({"A": 1000., "B": 1000.}, {"A": 2e7, "B": 1e12})
        b.after_close({"A": 1000., "B": 1000.}, [], False)
    assert b.main["A"][0] == 3000 and b.main["B"][0] == 4980 and [x[3] for x in b.log if x[2] == "A"] == [1000] * 3
    for d in range(30):                                     # 거래가 거의 없으면 0주. 20거래일이 지나면 그만 삼
        b.at_open({"A": 1000., "B": 1000.}, {"A": 1., "B": 1.})
        b.after_close({"A": 1000., "B": 1000.}, [], False)
    assert b.main["A"][0] == 3000 and not b.want
    b.after_close({"A": 1000., "B": 1000.}, ["B"], True)
    n = 0
    while "A" in b.main:                                    # 팔 때는 기한 없이, 적어도 1주씩
        b.at_open({"A": 1000.}, {"A": 1e6 if n % 2 else 0})
        b.after_close({"A": 1000., "B": 1000.}, [], False)
        n += 1
        assert n < 200
    assert n == pytest.approx(3000 / 25.5, abs=2) and b.cash > 0 and "A" not in b.sell


def test_slow_book_starts_new_names_while_still_selling():
    b = T.SlowSmall(1e8)
    first = [f"S{i}" for i in range(20)]
    px = dict.fromkeys([*first, "N"], 1000.)
    big = dict.fromkeys(px, 1e12)
    b.after_close({}, first, True)
    b.at_open(px, big)
    b.after_close(px, [*first[1:], *(f"X{i}" for i in range(20)), "N"], True)      # 40위 안
    b.buy = ["N"]
    b.sell = {"S0"}
    b.at_open(px, {**big, "S0": 2e7})                       # S0 는 하루 1,000주만 팔림
    assert "N" in b.want and 0 < b.main["N"][0] < 1010 and b.main["S0"][0] == 4980 - 1000 and b.cash >= 0
    for _ in range(5):
        b.after_close(px, [], False)
        b.at_open(px, {**big, "S0": 2e7})
    assert "S0" not in b.main and b.main["N"][0] > 4900 and b.cash >= 0 and len(b.main) == 20


# ── 자료 함수 ────────────────────────────────────────────────────────────
def test_day_bars_reads_open_and_splits(env, monkeypatch):
    ix = pd.to_datetime(["2026-12-22", "2026-12-23"])
    f = lambda o, s, v: pd.DataFrame({"Open": o, "Volume": v, "Stock Splits": s}, ix)
    monkeypatch.setattr(R, "_download", lambda part, a, b, actions=False: pd.concat({"A": f([4., 1.], [0, 4.], [9, 9]), "H": f([4., np.nan], [np.nan] * 2, [9, np.nan])}, axis=1))
    assert T.day_bars({"A", "H", "GONE"}, "2026-12-23") == ({"A": 1.}, {"A": [("2026-12-23", 4.)]})


def test_sec_closed_reads_the_feed(env):
    from test_rule_data_phase2 import feed
    p = lambda L: env["sec"].pages.__setitem__(slice(None), L)
    row = lambda n, t: (f"0000000001-26-{n:06d}", "8-K", 1, t, "Item 2.02")
    p([feed([row(i, f"2026-12-23T{10 + i}:00:00-05:00") for i in range(9)])])
    assert R.sec_closed("2026-12-23") is False
    p([feed([row(0, "2026-12-24T05:25:00-05:00"), row(1, "2026-12-23T21:57:00-05:00")])])
    assert R.sec_closed("2026-12-24") is True
    p([feed([row(0, "2026-12-28T05:25:00-05:00")])])
    assert R.sec_closed("2026-12-24") is None
    p([])
    assert R.sec_closed("2026-12-24") is None


def test_too_few_bars_stop_the_calculation():
    R._enough(range(100), range(95), "x")
    with pytest.raises(RuntimeError):
        R._enough(range(100), range(94), "x")


def test_daily_bars_dividend_basis(env, monkeypatch):
    """미국 주식은 배당 배수 없이 그대로, 한국 ETF 는 배당까지 반영하고 거래량은 같은 배수로 나눔"""
    cal = pd.bdate_range("2026-12-01", "2026-12-22")
    x = pd.DataFrame({"Open": 99., "High": 104., "Low": 96., "Close": 100., "Adj Close": 80., "Volume": 1000.}, cal)
    monkeypatch.setattr(R, "_download", lambda part, *a, **k: pd.concat({t: x for t in part}, axis=1))
    monkeypatch.setattr(R, "BARS_PAUSE", 0)
    T._memo.clear()
    for etf, f in ((False, 1.), (True, .8)):                 # 종목 수가 같아도 두 시장의 일봉이 섞이지 않음
        z = T.daily_bars(["A"], "2026-12-22", etf)["A"]
        assert {k: float(v[-1]) for k, v in z.items()} == pytest.approx({"o": 99 * f, "h": 104 * f, "l": 96 * f, "c": 100 * f, "v": 1000 / f}) and len(z["c"]) == len(cal)
