"""실험실 새 봇 숨겨 돌리기(bots/rule_trader.py) — 손으로 만든 자료로만 봄. 네트워크 없음, 메모리 SQLite.
실행: python -m pytest tests/test_rule_trader_phase3.py -q
"""
import json
import os
import random
import sys
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_rule_data_phase2 import env  # noqa: F401  (같은 가짜 DB · SEC)

import bots.intraday_rule as IR
import bots.rule_book as RB
import bots.rule_data as R
import bots.rule_trader as T
import bots.rule_volume as V
import models as M
import services.toss_api as toss

kst = lambda *a: datetime(2026, 12, *a, tzinfo=R.KST)
et = lambda *a: datetime(2026, 12, *a, tzinfo=R.ET)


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


# ── 하루의 흐름 ──────────────────────────────────────────────────────────
@pytest.fixture
def flow(env, monkeypatch):
    """미국 세 종목의 작은 시장. 값 · 시가 · 분할은 시험에서 바꿈"""
    T._memo.clear()
    env.update(State=M.RuleState, SubBook=M.RuleSubBook, Slip=M.RuleSlippageLog, fx=lambda: 1400.)
    z = dict(close={"AAA": 100., "BBB": 50., "CCC": 20.}, open={}, split={}, rank=["AAA", "BBB"], dip=[], bad=set(), quotes={}, kr=["111110.KQ", "222220.KS"], calls=[])
    monkeypatch.setattr(T, "ON", ("rule_us_lead", "rule_kr_small"))
    P = lambda day: dict(cal=[day], names=list(z["close"]), close=np.array(list(z["close"].values())), to20=np.full(len(z["close"]), 1e9), last=[day] * len(z["close"]), to252=np.full(len(z["close"]), 1e9))

    def us_inputs(day, extra=()):
        z["calls"].append(("us", day))
        n = list(z["close"])
        return dict(day=day), n, z["bad"], P(day)
    n = lambda: list(z["close"])
    monkeypatch.setattr(R, "us_inputs", us_inputs)
    monkeypatch.setattr(T.RC, "us_day", lambda day: dict(score=np.array([10. - z["rank"].index(t) if t in z["rank"] else np.nan for t in n()]), dip=np.array([t in z["dip"] for t in n()]),
                                                         z=np.zeros(len(n())), up5=np.zeros(len(n()), bool), mom=np.zeros(len(n()))))
    monkeypatch.setattr(R, "kr_inputs", lambda day: z["calls"].append(("kr", day)) or (dict(k=1), z["kr"], dict(cal=[day])))
    monkeypatch.setattr(T.RC, "kr_day", lambda k: np.arange(len(z["kr"])))
    monkeypatch.setattr(T, "closes", lambda names, day: {t: (z["krpx"].get(t, 1000.), z["to20"], day) for t in names if t in z["kr"] or t.startswith("0")})
    monkeypatch.setattr(T, "day_bars", lambda names, day: ({t: v for t, v in z["open"].items() if t in names}, {t: v for t, v in z["split"].items() if t in names}))
    monkeypatch.setattr(R, "kr_quotes", lambda: z["quotes"])
    z.update(krpx={}, to20=1e12)
    for t in z["close"]:
        M.db.session.add(M.RuleUniverse(market="US", ticker=t, name=t + " Inc", cap_rank=1, cik=None))
    M.db.session.commit()
    z["ready"] = lambda **k: R.save_state(**{**dict(us_day="2026-12-31", kr_day="2026-12-31", index="2026-12-31"), **k})
    return z


def go(z, now, most=20):
    """그 시각에 할 일이 없을 때까지. → 한 일의 이름"""
    out = []
    for _ in range(most):
        R._mem["retry"].clear()
        x = T.urgent(now) or T.calc(now)
        if not x or x[0] == (out[-1] if out else None):
            break
        out.append(x[0])
        x[1]()
    return out


def test_us_day_waits_for_sec_then_trades_at_next_open(flow):
    flow["ready"](index="2026-12-21")
    now = kst(23, 19)                                        # 미국 12-22 장이 끝난 뒤, 두 시장이 모두 쉬는 저녁
    assert R._quiet(now)
    flow["sec"] = []
    R.sec_closed, old = (lambda day: flow["sec"].append(day) or False), R.sec_closed
    try:
        assert "calc US" not in go(flow, now) and flow["sec"] == ["2026-12-22"]                 # SEC 가 연 날이면 목록을 기다림
        assert "SEC" in R.state()["calc"]["US"]["why"]
        R.sec_closed = lambda day: True
        assert "calc US" in go(flow, now)                    # 쉰 날이면 기다리지 않음
    finally:
        R.sec_closed = old
    b = T.load_book("dry:rule_us_lead", "us")
    assert b.extra["as_of"] == "2026-12-22" and b.buy == ["AAA", "BBB"] and not b.main and b.extra["todo"]
    assert T._books("US", "2026-12-22") == []                # 두 번 계산하지 않음
    flow["open"] = {"AAA": 101., "BBB": 49.}
    assert "open US" not in go(flow, et(23, 9, 33))
    assert "open US" in go(flow, et(23, 9, 37))
    b = T.load_book("dry:rule_us_lead", "us")
    slot = 1e8 / 10
    assert {t: p[0] for t, p in b.main.items()} == {"AAA": int(slot // (101 * 1400)), "BBB": int(slot // (49 * 1400))} and not b.extra["todo"]
    assert b.cash == pytest.approx(1e8 - sum(p[0] * p[1] for p in b.main.values()) * 1400 * 1.001)
    rep = T.report()
    row = next(x for x in rep["trades"] if x["ticker"] == "AAA")
    assert (row["bot"], row["day"], row["side"], row["price"], row["name"]) == ("실적 주도주", "2026-12-23", "사기", 101., "AAA Inc")
    assert "rule_us" not in json.dumps(rep, ensure_ascii=False) and [x["bot"] for x in rep["books"]] == ["조용한 소형주", "실적 주도주"]
    assert b.extra["next"] == "2027-01-22"                   # 20거래일 뒤(크리스마스 · 새해 첫날 · 킹 목사의 날을 뺀)


def test_no_heavy_work_while_a_market_is_near_open(flow):
    flow["ready"]()
    for now in (kst(23, 10), kst(23, 15, 45), kst(23, 17, 50), kst(23, 22, 45), kst(24, 3), kst(24, 6, 30)):
        assert T.calc(now) is None, now


def test_missed_calculation_skips_the_day_and_checks_again(flow):
    flow["ready"]()
    go(flow, kst(23, 19))
    # 22일 결과로 만든 점검 주문이 있는데 서버가 쉬어 23일 장을 통째로 놓침 → 살 것은 버리고 다시 점검
    go(flow, et(23, 11))
    e = T.entry("dry:rule_us_lead", "2026-12-22")[1]["us"]
    assert e["status"] == "skip" and "시가" in e["why"] and not e["fills"]
    flow["rank"] = ["CCC"]
    go(flow, kst(24, 19))
    b = T.load_book("dry:rule_us_lead", "us")
    assert b.buy == ["CCC"] and b.extra["next"] == "2027-01-22" and b.i == 2          # 점검 간격은 처음 날짜 그대로
    # 28일: 24일(반일장) 계산이 안 된 채 장이 열림 → 옛 주문으로 사지 않음
    flow["open"] = {"CCC": 21.}
    flow["ready"](us_day="2026-12-23")
    assert "calc US" not in go(flow, kst(26, 19))
    go(flow, et(28, 9, 40))
    e = T.entry("dry:rule_us_lead", "2026-12-24")[1]["us"]
    assert e["status"] == "skip" and "종목 목록" in e["why"] and not T.load_book("dry:rule_us_lead", "us").main
    d = [x for x in T.report()["days"] if x["day"] == "2026-12-28" and x["bot"] == "실적 주도주"]
    assert d and d[0]["status"] == "건너뜀" and d[0]["why"]


def test_calculation_that_keeps_dying_stops(flow, monkeypatch):
    flow["ready"]()
    monkeypatch.setattr(R, "us_inputs", lambda *a: (_ for _ in ()).throw(RuntimeError("일봉이 덜 옴")))
    n = 0
    for _ in range(20):
        R._mem["retry"].clear()
        x = T.calc(kst(23, 19))
        if x and x[0] == "calc US":
            n += 1
            with pytest.raises(RuntimeError):
                x[1]()
        elif x:
            x[1]()
    assert n == T.MAX_TRY and "덜 옴" in R.state()["calc"]["US"]["why"]
    assert T.load_book("dry:rule_us_lead", "us").extra["as_of"] is None
    go(flow, et(23, 9, 40))
    assert "덜 옴" in T.entry("dry:rule_us_lead", "2026-12-22")[1]["us"]["why"]


def test_split_and_delisting_in_the_book(flow):
    flow["ready"]()
    go(flow, kst(23, 19))
    flow["open"] = {"AAA": 100., "BBB": 50.}
    go(flow, et(23, 9, 40))
    a, b_ = (T.load_book("dry:rule_us_lead", "us").main[t][0] for t in ("AAA", "BBB"))
    flow["close"].update(AAA=100., BBB=50.)
    go(flow, kst(24, 19))
    flow["open"], flow["split"] = {"AAA": 26., "BBB": 50.}, {"AAA": [("2026-12-24", 4.)]}
    flow["bad"] = set()
    go(flow, et(24, 9, 40))
    b = T.load_book("dry:rule_us_lead", "us")
    assert b.main["AAA"][:2] == [a * 4, 25.] and b.extra["split"] == ["AAA|2026-12-24"]
    flow["close"].update(AAA=26.)
    go(flow, kst(26, 19))                                    # 같은 분할을 두 번 맞추지 않음
    assert T.load_book("dry:rule_us_lead", "us").main["AAA"][:2] == [a * 4, 26.]
    # BBB 가 목록에서 빠지고 5거래일 넘게 종가가 없음 → 마지막 값으로 정리
    M.RuleUniverse.query.filter_by(ticker="BBB").update({"cap_rank": None})
    b = T.load_book("dry:rule_us_lead", "us")
    b.extra["seen"]["BBB"] = "2026-12-15"
    T.save_book(b)
    M.db.session.commit()
    flow["open"] = {"AAA": 26.}
    go(flow, et(28, 9, 40))
    f = T.entry("dry:rule_us_lead", "2026-12-24")[1]["us"]["fills"]
    assert f == [["BBB", "팔기", b_, 50., "상장폐지"]]


def test_odd_open_without_split_is_not_traded(flow):
    flow["ready"]()
    go(flow, kst(23, 19))
    flow["open"] = {"AAA": 100., "BBB": 50.}
    go(flow, et(23, 9, 40))
    flow["bad"] = {"AAA"}
    go(flow, kst(24, 19))
    flow["open"] = {"AAA": 25., "BBB": 50.}                  # 4분의 1 값인데 분할 기록이 없음
    go(flow, et(24, 9, 40))
    e = T.entry("dry:rule_us_lead", "2026-12-23")[1]["us"]
    assert "분할 확인 필요 AAA" in e["why"] and not e["fills"] and "AAA" in T.load_book("dry:rule_us_lead", "us").main


def quote(o, base, halted=False):
    return dict(open=o, upper=base * 1.3, lower=base * .7, halted=halted)


def test_kr_small_limits_halts_and_market_move(flow):
    flow["ready"]()
    flow.update(kr=["111110.KQ", "222220.KQ", "333330.KQ", "444440.KQ"], to20=2e7)          # 하루 1,000주
    go(flow, kst(23, 19))
    assert T.entry("dry:rule_kr_small", "2026-12-23")[1]["kr"]["buy"] == flow["kr"]
    flow["quotes"] = {"111110.KQ": quote(1000., 1000.), "222220.KQ": quote(1300., 1000.), "333330.KQ": quote(None, 1000., True), "444440.KQ": quote(1000., 1000.)}
    go(flow, kst(24, 9, 7))
    b = T.load_book("dry:rule_kr_small", "kr")
    assert {t: p[0] for t, p in b.main.items()} == {"111110.KQ": 1000, "444440.KQ": 1000}       # 상한가 · 거래정지는 안 삼
    assert set(b.want) == {"111110.KQ", "444440.KQ"}
    flow["kr"] = ["111110.KS", "222220.KQ", "444440.KQ"]                                    # 111110 이 코스피로 옮김
    go(flow, kst(24, 19))
    flow["quotes"] = {"111110.KS": quote(1000., 1000.), "444440.KQ": quote(1000., 1000.)}
    go(flow, kst(28, 9, 7))
    b = T.load_book("dry:rule_kr_small", "kr")
    assert {t: p[0] for t, p in b.main.items()} == {"111110.KS": 1000, "444440.KQ": 2000} and "111110.KS" in b.want      # 옮긴 날은 거래대금을 몰라 안 삼


def test_waits_for_late_opens_until_thirty_minutes(flow):
    flow["ready"]()
    go(flow, kst(23, 19))
    flow["open"] = {"AAA": 100.}
    go(flow, et(23, 9, 40))
    assert T.entry("dry:rule_us_lead", "2026-12-22")[1]["us"]["status"] == "wait"
    go(flow, et(23, 10, 1))
    e = T.entry("dry:rule_us_lead", "2026-12-22")[1]["us"]
    assert e["status"] == "done" and [x[0] for x in e["fills"]] == ["AAA"] and "BBB" in e["why"]


def test_launch_starts_fresh_and_off_bots_stay_off(flow, monkeypatch):
    flow["ready"]()
    assert T.RULE_LAUNCH_DATE is None and T.ledger("rule_us_lead", "2099-01-01") == "dry:rule_us_lead"
    go(flow, kst(23, 19))
    flow["open"] = {"AAA": 100., "BBB": 50.}
    go(flow, et(23, 9, 40))
    assert {r.bot_key for r in M.RuleSubBook.query} == {"dry:rule_us_lead", "dry:rule_kr_small"}
    before = {r.bot_key: r.holdings_json for r in M.RuleSubBook.query}
    monkeypatch.setattr(T, "RULE_LAUNCH_DATE", "2026-12-28")
    monkeypatch.setattr(T, "ON", T.RULE_KEYS)
    monkeypatch.setattr(T, "us_pool", lambda *a: [])
    cash = {}
    for key in T.RULE_KEYS:
        for sub in T.BOOKS[key]:
            b = T.load_book(T.ledger(key, "2026-12-28"), sub)
            assert not b.main and not b.key.startswith("dry:")
            cash[key] = cash.get(key, 0) + b.cash
    assert cash == dict.fromkeys(T.RULE_KEYS, 1e8)           # 다섯 봇 모두 1억
    T._memo.clear()
    go(flow, kst(26, 19))                                    # 시작일 바로 전 거래일 종가가 첫 점검
    assert T.load_book("rule_us_lead", "us").buy and T.load_book("rule_us_lead", "us").extra["as_of"] == "2026-12-24"
    assert before == {r.bot_key: r.holdings_json for r in M.RuleSubBook.query if r.bot_key.startswith("dry:")}


# ── 5분 뒤 값 ────────────────────────────────────────────────────────────
def test_five_minute_price_is_logged_once(flow, monkeypatch):
    monkeypatch.setattr(toss, "is_enabled", lambda: True)
    monkeypatch.setattr(V, "minute_bars", lambda t, m, d, until=None, have=None: [(0, 100., 1, 1, 1, 9), (5, 102. if t == "AAA" else 49., 1, 1, 1, 9)])
    flow["ready"]()
    go(flow, kst(23, 19))
    flow["open"] = {"AAA": 100., "BBB": 50.}
    go(flow, et(23, 9, 40))
    assert "slip US" in go(flow, et(23, 9, 45)) or M.RuleSlippageLog.query.count() == 2
    T._memo.clear()
    go(flow, et(23, 9, 50))
    assert {x.ticker: x.diff_pct for x in M.RuleSlippageLog.query} == {"AAA": 2., "BBB": -2.} and M.RuleSlippageLog.query.count() == 2


# ── 장중 봇 ──────────────────────────────────────────────────────────────
@pytest.mark.parametrize("market", ["US", "KR"])
def test_daily_bars_dividend_basis(flow, monkeypatch, market):
    """미국 주식은 배당 배수 없이 그대로, 한국 ETF 는 배당까지 반영하고 거래량은 같은 배수로 나눔. 부르는 쪽(day_step)까지 함께 봄"""
    cal, t = pd.bdate_range("2026-12-01", "2026-12-22"), "AAA" if market == "US" else "091160.KS"
    x = pd.DataFrame({"Open": 99., "High": 104., "Low": 96., "Close": 100., "Adj Close": 80., "Volume": 1000.}, cal)
    monkeypatch.setattr(R, "_download", lambda part, *a, **k: pd.concat({t: x for t in part}, axis=1))
    monkeypatch.setattr(R, "BARS_PAUSE", 0)
    monkeypatch.setattr(T, "ON", ("rule_us_intraday", "rule_kr_intraday"))
    monkeypatch.setattr(toss, "is_enabled", lambda: True)
    monkeypatch.setattr(V, "minute_bars", lambda *a, **k: [(0, 1., 1., 1., 1., 1.)])
    got = []
    monkeypatch.setattr(IR, "pick", lambda mod, m, k, daily, bars, **kw: got.append(daily) or [])
    b = next(T.load_book(k, s) for k, s in T.subs(market, ("day",), "2026-12-23"))
    T.save_entry(b.key, "2026-12-22", b.sub, {"for": "2026-12-23", "status": "wait", "pool": [t], "fills": []})
    M.db.session.commit()
    T._memo.clear()
    T.day_step(market, "2026-12-23", IR.RULE[market]["buy"][0] + 1, T.FULL)
    f = 1. if market == "US" else .8
    d = {k: float(v[-1]) for k, v in got[0][t].items()}
    assert d == pytest.approx({"o": 99 * f, "h": 104 * f, "l": 96 * f, "c": 100 * f, "v": 1000 / f}) and len(got[0][t]["c"]) == len(cal)
    assert T.daily_bars(["X"], "2026-12-22", market == "US").keys() == {"X"}              # 종목 수가 같아도 두 시장의 일봉이 섞이지 않음


@pytest.fixture
def intra(flow, monkeypatch):
    monkeypatch.setattr(T, "ON", ("rule_us_intraday", "rule_kr_intraday"))
    monkeypatch.setattr(T, "us_pool", lambda *a: ["AAA", "BBB", "CCC"])
    monkeypatch.setattr(T, "daily_bars", lambda names, day, etf, end=None: dict.fromkeys(names, {}))
    flow["asked"], flow["no_trade"], flow["down"] = [], {}, set()            # no_trade = {종목: 거래가 없던 분}, down = 토스가 답하지 않는 종목

    def minute_bars(t, market, day, until=None, have=None):
        flow["asked"].append((t, until, bool(have)))
        return None if t in flow["down"] else [(k, 10. + k / 100, 0, 0, 10. + k / 100, 1e6) for k in range(until) if k not in flow["no_trade"].get(t, ())]
    monkeypatch.setattr(V, "minute_bars", minute_bars)
    monkeypatch.setattr(toss, "is_enabled", lambda: True)
    monkeypatch.setattr(toss, "get_prices", lambda names, timeout=None: {t: {"price": 14.} for t in names})
    M.db.session.add(M.RuleUniverse(market="KR_ETF", ticker="091160.KS", name="KODEX 반도체", cap_rank=1))
    M.db.session.commit()
    monkeypatch.setattr(R, "scan_8k", lambda *a: {})
    monkeypatch.setattr(R, "earn_reports", lambda day: (set(), True))
    flow["picks"] = []
    monkeypatch.setattr(IR, "pick", lambda mod, m, k, daily, bars, held=(), done=(): flow["picks"].append((m, k, sorted(held))) or [(t, 1.) for t in [t for t in daily if t in bars][:1] if t not in held and t not in done])
    flow["ready"]()
    go(flow, kst(23, 19))
    return flow


def test_us_day_hold_buys_1546_and_sells_1001(intra):
    assert "intra buy US" not in go(intra, et(23, 15, 45))
    assert "intra buy US" in go(intra, et(23, 15, 47))
    b = T.load_book("dry:rule_us_intraday", "day")
    q = int(min(1e7, 5e7 / 1.001) // (13.76 * 1400))
    assert intra["picks"] == [("US", 375, [])] and b.main["AAA"][:2] == [q, 13.76] and b.extra["due"] == {"AAA": "2026-12-24"}
    assert T.load_book("dry:rule_us_intraday", "earn").cash == 5e7                              # 두 몫의 돈은 따로
    go(intra, kst(24, 19))
    assert "intra sell US day" in go(intra, et(24, 10, 2))
    f = T.entry("dry:rule_us_intraday", "2026-12-23")[1]["day"]["fills"]
    assert f == [["AAA", "팔기", q, 10.31, "하루 보유"]]
    for at in ((12, 58), (13, 20), (15, 47)):
        go(intra, et(24, *at))
    e = T.entry("dry:rule_us_intraday", "2026-12-23")[1]["day"]
    assert len(intra["picks"]) == 1 and e["why"] == "반일장" and not T.load_book("dry:rule_us_intraday", "day").main      # 반일장(12-24) 오후에는 사지 않음


def test_kr_intraday_checks_every_ten_minutes(intra):
    assert "intra buy KR" not in go(intra, kst(24, 13, 0))
    go(intra, kst(24, 13, 1))
    assert intra["picks"] == [("KR", 240, [])] and not T.load_book("dry:rule_kr_intraday", "day").main
    go(intra, kst(24, 13, 2))                                # 다음 분 봉이 끝나면 그 봉의 첫 값에
    b = T.load_book("dry:rule_kr_intraday", "day")
    assert b.main["091160.KS"][1] == pytest.approx(12.41) and b.bc == pytest.approx(.00065)
    go(intra, kst(24, 13, 5))
    assert len(intra["picks"]) == 1
    T._memo.clear()                                          # 서버가 다시 켜져도 본 때는 다시 보지 않고, 거른 때는 이어서 봄
    go(intra, kst(24, 15, 12))
    assert [k for _, k, _ in intra["picks"]] == list(IR.RULE["KR"]["buy"])
    go(intra, kst(24, 19))
    assert "intra sell KR day" in go(intra, kst(28, 9, 33))
    assert not T.load_book("dry:rule_kr_intraday", "day").main


def test_earnings_calls_scan_first_then_reports(intra, monkeypatch):
    seen = []
    monkeypatch.setattr(R, "scan_8k", lambda *a: seen.append("scan") or {})
    monkeypatch.setattr(R, "earn_reports", lambda day: seen.append(day) or ({7, 8}, intra.get("ok", True)))
    monkeypatch.setattr(T, "closes", lambda names, day: {t: (9., 3e7, day) for t in names})
    U = M.RuleUniverse
    M.db.session.add_all([U(market="US", ticker="EEE", cik=7, cap_rank=900, turnover=5), U(market="US", ticker="EEE-B", cik=7, cap_rank=899, turnover=1), U(market="US", ticker="FAR", cik=8, cap_rank=1001)])
    M.db.session.commit()
    intra["ok"] = False
    with pytest.raises(RuntimeError):
        go(intra, et(23, 10, 1))
    assert seen == ["scan", "2026-12-23"] and T.entry("dry:rule_us_intraday", "2026-12-22")[1]["earn"]["status"] == "wait"
    intra["ok"] = True
    go(intra, et(23, 10, 2))
    b = T.load_book("dry:rule_us_intraday", "earn")
    assert list(b.main) == ["EEE"] and b.main["EEE"][1] == pytest.approx(10.31) and b.extra["due"]["EEE"] == "2027-01-25"
    b.extra["due"]["EEE"] = "2026-12-24"
    T.save_book(b)
    M.db.session.commit()
    go(intra, kst(24, 19))
    go(intra, et(24, 12, 54))
    assert T.load_book("dry:rule_us_intraday", "earn").main
    go(intra, et(24, 12, 57))                                # 반일장은 12시 55분
    assert T.entry("dry:rule_us_intraday", "2026-12-23")[1]["earn"]["fills"] == [["EEE", "팔기", b.main["EEE"][0], 12.05, "20거래일"]]


def book(sub, key="dry:rule_us_intraday"):
    return T.load_book(key, sub)


def line(sub, day="2026-12-22", key="dry:rule_us_intraday"):
    return T.entry(key, day)[1][sub]


def restart():
    T._memo.clear()
    M.db.session.expire_all()


def earn_ready(intra, monkeypatch, names):
    monkeypatch.setattr(R, "earn_reports", lambda day: (set(range(1, len(names) + 1)), True))
    monkeypatch.setattr(T, "closes", lambda L, day: {t: (9., 3e7, day) for t in L})
    M.db.session.add_all([M.RuleUniverse(market="US", ticker=t, cik=i + 1, cap_rank=900 + i, turnover=5) for i, t in enumerate(names)])
    M.db.session.commit()


def test_earnings_pick_is_saved_and_bought_later(intra, monkeypatch):
    """기다리지 않고 고른 것만 저장 → 다음에 이어서 삼. 다시 켜져도 이어지고, 두 번 사지 않음"""
    monkeypatch.setattr(T.time, "sleep", lambda s: pytest.fail("장중 일은 기다리지 않음"))
    earn_ready(intra, monkeypatch, ["EEE", "FFF"])
    intra["no_trade"] = {"FFF": range(31, 34)}
    go(intra, et(23, 10, 1))
    assert not book("earn").main and line("earn")["pick"]["names"] == ["EEE", "FFF"] and line("earn")["status"] == "wait"
    restart()
    monkeypatch.setattr(R, "scan_8k", lambda *a: pytest.fail("다시 고르지 않음"))
    go(intra, et(23, 10, 2))
    assert not book("earn").main                             # 10시 5분까지는 첫 체결을 기다림
    go(intra, et(23, 10, 5))
    b = book("earn")
    assert {t: p[1] for t, p in b.main.items()} == {"EEE": 10.31, "FFF": 10.34} and line("earn")["status"] == "done" and "pick" not in line("earn")
    for _ in range(2):
        restart()
        go(intra, et(23, 10, 6))
        go(intra, et(23, 10, 40))
    assert len(line("earn")["fills"]) == 2 and book("earn").main == b.main and book("earn").cash == b.cash
    x = next(d for d in T.report()["days"] if d["timing"])["timing"][0]
    assert x["ticker"] == "EEE" and x["price_then"] == 14. and x["book_price"] == 10.31 and x["diff_pct"] == pytest.approx(35.79, abs=.01) and len(x["calc_done"]) == 8


def test_no_trade_for_five_minutes_means_no_buy(intra, monkeypatch):
    earn_ready(intra, monkeypatch, ["EEE", "FFF"])
    intra["no_trade"] = {"FFF": range(31, 36)}
    go(intra, et(23, 10, 1))
    go(intra, et(23, 10, 7))
    assert list(book("earn").main) == ["EEE"] and line("earn")["status"] == "done"


def test_crash_between_pick_and_save_buys_once(intra, monkeypatch):
    """장부와 그날 줄은 한 번에 저장: 도중에 죽으면 둘 다 없던 일이 되고 다음에 한 번만 삼"""
    go(intra, et(23, 15, 46))
    assert not book("day").main and line("day")["pick"]["m"] == 376 and line("day")["k"] == 375
    real = T.save_entry

    def die(*a):
        raise SystemError
    monkeypatch.setattr(T, "save_entry", die)
    with pytest.raises(SystemError):
        T.fill_step("US", "day", "2026-12-23", 377)
    M.db.session.rollback()
    restart()
    assert not book("day").main and line("day")["pick"]
    monkeypatch.setattr(T, "save_entry", real)
    go(intra, et(23, 16, 3))                                 # 다시 켜졌을 때 장이 끝났어도 값은 15시 46분 것
    assert book("day").main["AAA"][1] == 13.76 and len(intra["picks"]) == 1
    restart()
    go(intra, et(23, 16, 20))
    assert len(line("day")["fills"]) == 1 and line("day")["status"] == "done"


def test_bars_come_early_then_only_the_rest(intra):
    assert "intra pre US" not in go(intra, et(23, 14, 59))
    intra["asked"].clear()
    assert "intra pre US" in go(intra, et(23, 15, 0)) and intra["asked"] == [(t, 330, False) for t in ("AAA", "BBB", "CCC")]
    go(intra, et(23, 15, 20))
    assert len(intra["asked"]) == 3 and not intra["picks"]
    go(intra, et(23, 15, 46))
    assert intra["asked"][3:6] == [(t, 376, True) for t in ("AAA", "BBB", "CCC")] and intra["picks"] == [("US", 375, [])]
    T._memo.clear()
    intra["asked"].clear()
    assert "intra pre KR" in go(intra, kst(24, 12, 15)) and intra["asked"] == [("091160.KS", 195, False)]
    for m in (1, 11, 21):
        go(intra, kst(24, 13, m))
    assert [x for x in intra["asked"][1:]][0] == ("091160.KS", 241, True) and all(x[2] for x in intra["asked"][1:])


def test_long_work_is_cut_and_continued(intra, monkeypatch):
    """한 번에 붙잡는 시간을 넘으면 놓고, 다음 차례에 남은 종목만 이어서"""
    now = [1000.]
    monkeypatch.setattr(T.time, "time", lambda: now[0])
    real = V.minute_bars
    monkeypatch.setattr(V, "minute_bars", lambda *a, **k: now.__setitem__(0, now[0] + 25) or real(*a, **k))
    R._mem["retry"].clear()
    for asked, picks in ((2, 0), (3, 1)):
        T.day_step("US", "2026-12-23", 376, 390)
        assert len(intra["asked"]) == asked and len(intra["picks"]) == picks
    assert line("day")["pick"]["names"] == ["AAA"]


def test_missing_bars_stop_the_pick(intra, monkeypatch):
    monkeypatch.setattr(T, "us_pool", lambda *a: [])
    e = {**line("day"), "pool": [f"P{i}" for i in range(60)]}
    T.save_entry("dry:rule_us_intraday", "2026-12-22", "day", e)
    M.db.session.commit()
    intra["down"] = {f"P{i}" for i in range(4)}
    with pytest.raises(RuntimeError):
        T.day_step("US", "2026-12-23", 376, 390)
    assert not intra["picks"] and [x[0] for x in intra["asked"]].count("P0") == 2         # 못 받은 종목은 한 번 더
    intra["down"] = {"P0"}
    T.day_step("US", "2026-12-23", 376, 390)
    assert intra["picks"] and line("day")["why"] == "분봉을 못 받음 P0" and line("day")["pick"]["names"] == ["P1"]
    intra["down"] = set()
    go(intra, et(23, 16, 20))
    assert list(book("day").main) == ["P1"]


def test_silent_names_do_not_block_the_rest(intra, monkeypatch):
    """답이 늦는 종목 몇 개가 매번 앞에서 시간을 다 쓰지 않음"""
    e = {**line("day"), "pool": [f"P{i:02d}" for i in range(60)]}
    T.save_entry("dry:rule_us_intraday", "2026-12-22", "day", e)
    M.db.session.commit()
    intra["down"], now, real = {"P00", "P01", "P02"}, [1000.], V.minute_bars
    monkeypatch.setattr(T.time, "time", lambda: now[0])
    monkeypatch.setattr(V, "minute_bars", lambda t, *a, **k: now.__setitem__(0, now[0] + (20 if t in intra["down"] else .5)) or real(t, *a, **k))
    n = 0
    while not intra["picks"]:
        t0, n = now[0], n + 1
        T.day_step("US", "2026-12-23", 376, 390)
        assert now[0] - t0 <= T.HOLD + 20 and n < 8
    assert line("day")["why"] == "분봉을 못 받음 P00, P01, P02"


def test_only_us_volume_is_scaled(intra):
    assert T._live("AAA", "US", "2026-12-23", 3)[0][5] == pytest.approx(1e6 / .82) and T._live("AAA", "US", "2026-12-23", 3)[0][1] == 10.
    assert T._live("AAA", "US", "2026-12-23", 5)[0][5] == pytest.approx(1e6 / .82) and len(T._live("AAA", "US", "2026-12-23", 2)) == 2
    assert T._live("091160.KS", "KR", "2026-12-23", 3)[0][5] == 1e6


def test_newly_added_bots_calculate_only_their_own_books(flow, monkeypatch):
    """켜 두던 두 봇이 이미 계산한 날에 세 봇을 더하면 새 장부만 같은 날로 시작하고, 있던 장부 · 주문은 그대로"""
    flow["ready"]()
    flow["to20"] = 1e12
    monkeypatch.setattr(T, "us_pool", lambda *a: ["AAA"])
    M.db.session.add(M.RuleUniverse(market="KR_ETF", ticker="091160.KS", name="KODEX 반도체", cap_rank=1))
    M.db.session.commit()
    for _ in range(T.MAX_TRY):                               # 전에 여러 번 실패한 뒤 됐어도 새 봇이 막히지 않음
        T._note("US", "2026-12-24", "x", 5)
    go(flow, kst(27, 12))
    snap = lambda: ({(r.bot_key, r.sub_key): r.holdings_json for r in M.RuleSubBook.query}, {(r.bot_key, r.check_date): r.orders_json for r in M.RuleState.query})
    a, z = snap()
    assert set(a) == {("dry:rule_us_lead", "us"), ("dry:rule_kr_small", "kr")} and len(z) == 2
    monkeypatch.setattr(T, "ON", T.RULE_KEYS)
    restart()
    assert T.skip_day("US", "2026-12-28", False) == 0        # 아직 시작하지 않은 봇을 '쉬었다'고 적지 않음
    go(flow, kst(27, 12))
    b, y = snap()
    new = {("dry:rule_hybrid", "us"), ("dry:rule_hybrid", "kr"), ("dry:rule_us_intraday", "day"), ("dry:rule_us_intraday", "earn"), ("dry:rule_kr_intraday", "day")}
    assert set(b) - set(a) == new and all(b[k] == v for k, v in a.items()) and all(y[k] == v for k, v in z.items())
    assert {T.load_book(*k).extra["as_of"] for k in b} == {"2026-12-24"} and T.entry("dry:rule_kr_intraday", "2026-12-24")[1]["day"]["pool"] == ["091160.KS"]
    restart()
    n = len(flow["calls"])
    go(flow, kst(27, 13))
    assert len(flow["calls"]) == n and snap() == (b, y)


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
