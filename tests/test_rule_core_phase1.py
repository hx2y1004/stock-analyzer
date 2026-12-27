"""실험실 새 봇의 계산 파일(bots/rule_core · rule_book · intraday_rule) — 손으로 만든 작은 자료로만 봄.

네트워크 · DB · 받은 시세 자료 없음. 연구 거래와 모두 같은지는 이 저장소 밖의 site_bot/check_samples.py 가 본다.
실행: python -m pytest tests/test_rule_core_phase1.py -q
"""
import ast
import math
import os
import random
import sys

import numpy as np
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import bots.intraday_rule as IR
import bots.rule_book as RB
import bots.rule_core as RC

FX = 1000.0
NAMES = [f"T{i:02d}" for i in range(60)]


def flat(v=10.0, names=NAMES):
    return {t: float(v) for t in names}


def lead(cash=1e6, cost=0.001):
    return RB.Lead(cash, cost)


def close(b, px, ranked=(), dips=(), bad=(), up5=(), check=False, fx=FX):
    return b.after_close(px, list(ranked), list(dips), set(bad), set(up5), check, fx)


def kinds(b, since=0):
    return [(x[1], x[2]) for x in b.log[since:]]


def filled_lead():
    """T00 ~ T09 를 한 몫씩 든 장부"""
    b = lead()
    close(b, flat(), NAMES[:30], check=True)
    b.at_open(flat(), FX)
    assert list(b.main) == NAMES[:10]
    return b


def filled_small(cash=2e7, px=1000.0):
    b = RB.Small(cash)
    b.after_close(flat(px), NAMES, True)
    b.at_open(flat(px))
    assert list(b.main) == NAMES[:20]
    return b


# ── 실적 주도주: 팔기 → 사기, 20위 밖, 점검일 ─────────────────────────────
def test_lead_sells_before_buying_and_uses_the_money():
    b = filled_lead()
    cash0 = b.cash
    order = NAMES[1:10] + ["T30"] + NAMES[31:41]            # T00 은 순위에서 사라지고 T30 이 새로 옴
    r = close(b, flat(), order, check=True)
    assert r["sell"] == ["T00"] and r["buy"][0] == "T30"
    n = len(b.log)
    b.at_open(flat(), FX)
    assert kinds(b, n) == [("팔기", "T00"), ("사기", "T30")]
    qty = b.main["T30"][0]
    assert qty * 10 * FX > cash0                            # 판 돈이 없었으면 못 살 수량
    assert len(b.main) == 10


def test_lead_keeps_rank_20_and_sells_rank_21():
    b = filled_lead()
    order = NAMES[2:10] + NAMES[30:41] + ["T00", "T01"]     # T00 = 20위, T01 = 21위
    assert order.index("T00") == 19 and order.index("T01") == 20
    r = close(b, flat(), order, check=True)
    assert r["sell"] == ["T01"]


def test_lead_does_nothing_by_rank_between_checks():
    b = filled_lead()
    r = close(b, flat(), NAMES[30:60], check=False)
    assert r["sell"] == [] and r["buy"] == []
    n = len(b.log)
    b.at_open(flat(), FX)
    assert b.log[n:] == []


def test_one_share_dearer_than_a_slot_is_skipped():
    b = lead()                                              # 한 몫 10만 원
    px = flat()
    px["T00"] = 101.0                                       # 종가부터 한 몫보다 비쌈 → 주문에서 빠짐
    r = close(b, px, NAMES[:12], check=True)
    assert "T00" not in r["buy"] and r["slot"] == pytest.approx(1e5)
    op = flat()
    op["T01"] = 101.0                                       # 시가가 비싸짐 → 그날 건너뛰고 다음 순위
    b.at_open(op, FX)
    assert "T01" not in b.main and list(b.main) == NAMES[2:12]
    s = RB.Small(2e6)                                       # 한 몫 10만 원
    s.after_close(flat(1000), NAMES, True)
    s.at_open({**flat(1000), "T00": 100001.0})
    assert "T00" not in s.main and "T20" in s.main and len(s.main) == 20


def test_bad_report_sells_off_schedule_and_blocks_rebuy():
    b = filled_lead()
    r = close(b, flat(), bad=["T03"], check=False)          # 점검일이 아님
    assert r["sell"] == ["T03"]
    n = len(b.log)
    b.at_open(flat(), FX)
    assert kinds(b, n) == [("팔기", "T03")]
    r = close(b, flat(), NAMES[:30], bad=["T03"], check=True)
    assert "T03" not in r["buy"]                            # 새 보고서 전에는 1위권이어도 안 삼
    b.at_open(flat(), FX)
    r = close(b, flat(), ["T03"] + NAMES[:3] + NAMES[4:30], check=True)
    assert r["buy"][0] == "T03"                             # 풀리면 다시 살 수 있음


def test_unsold_order_waits_for_the_first_trading_day():
    b = filled_lead()
    close(b, flat(), bad=["T03"])
    halted = {t: p for t, p in flat().items() if t != "T03"}
    b.at_open(halted, FX)                                   # 거래 없음
    assert "T03" in b.main
    close(b, flat())                                        # 까닭이 사라져도 팔기로 한 것은 남음
    b.at_open({**flat(), "T03": 8.0}, FX)
    assert "T03" not in b.main and b.log[-1][4] == 8.0


# ── 실적 주도주: 급락 매수 ────────────────────────────────────────────────
def dip_book():
    b = lead()
    close(b, flat(), dips=["T40"])
    b.at_open(flat(), FX)
    assert list(b.dips) == ["T40"] and b.dips["T40"][2] == 1
    return b


def test_dip_is_sold_at_the_open_five_days_later():
    b = dip_book()
    days = 0
    while b.dips:
        close(b, flat())
        b.at_open(flat(), FX)
        days += 1
        assert days < 20
    assert days == 5 and b.log[-1][:3] == (6, "팔기", "T40")


def test_dip_is_sold_when_above_five_day_average():
    b = dip_book()
    assert close(b, flat(), up5=["T40"])["sell"] == ["T40"]
    b.at_open(flat(), FX)
    assert not b.dips


def test_dip_skips_gap_up_and_names_already_held():
    b = lead()
    close(b, flat(), dips=["T40", "T41", "T42"])
    b.at_open({**flat(), "T40": 10.01}, FX)                 # 전날 종가보다 높은 시가
    assert list(b.dips) == ["T41", "T42"]
    close(b, flat(), dips=["T41", "T43"])
    n = len(b.log)
    b.at_open(flat(), FX)
    assert kinds(b, n) == [("사기", "T43")]


def test_dip_needs_half_a_slot_of_cash():
    b = filled_lead()
    assert b.cash < b.eq / b.n * 0.5
    close(b, flat(), dips=["T40"])
    n = len(b.log)
    b.at_open(flat(), FX)
    assert b.log[n:] == []


def test_dips_are_sold_oldest_first_to_make_room_for_main():
    b = lead()
    close(b, flat(), dips=NAMES[40:45])
    b.at_open(flat(), FX)
    close(b, flat(), NAMES[:12], dips=NAMES[45:55], check=False)
    b.at_open(flat(), FX)
    assert list(b.dips) == NAMES[40:50] and b.cash < 5e4    # 돈이 거의 다 급락 매수에 들어 있음
    close(b, flat(), NAMES[:3], check=True)
    n = len(b.log)
    b.at_open(flat(), FX)
    log = b.log[n:]
    sold = [x[2] for x in log if x[1] == "팔기"]
    assert [x[2] for x in log if x[1] == "사기"] == NAMES[:3]
    assert sold == NAMES[40:40 + len(sold)] and 1 <= len(sold) <= 4
    assert {x[5] for x in log if x[1] == "팔기"} == {"주력 자리 만들기"}
    assert b.cash >= 0


# ── 조용한 소형주 ─────────────────────────────────────────────────────────
def test_small_keeps_rank_40_and_sells_rank_41_before_buying():
    b = filled_small()
    order = NAMES[2:20] + NAMES[20:41] + ["T00", "T01"]     # T00 = 40위, T01 = 41위
    assert order.index("T00") == 39 and order.index("T01") == 40
    r = b.after_close(flat(1000), order, True)
    assert r["sell"] == ["T01"]
    n = len(b.log)
    b.at_open(flat(1000))
    assert kinds(b, n) == [("팔기", "T01"), ("사기", "T20")]


def test_small_limit_up_is_not_bought():
    b = RB.Small(2e7)
    b.after_close(flat(1000), NAMES, True)
    b.at_open(flat(1000), no_buy={"T00", "T05"})
    assert "T00" not in b.main and "T05" not in b.main
    assert list(b.main)[-2:] == ["T20", "T21"] and len(b.main) == 20


def test_small_limit_down_or_halt_waits_for_the_first_day_it_can_sell():
    b = filled_small()
    b.after_close(flat(1000), NAMES[2:], True)              # T00 · T01 은 목록에서 빠짐
    b.at_open({t: 1000.0 for t in NAMES if t != "T01"}, no_sell={"T00"})
    assert "T00" in b.main and "T01" in b.main
    b.after_close(flat(1000), [], False)
    b.at_open({**flat(1000), "T00": 700.0, "T01": 600.0})
    assert "T00" not in b.main and "T01" not in b.main
    assert {x[2]: x[4] for x in b.log if x[1] == "팔기"} == {"T00": 700.0, "T01": 600.0}


@pytest.mark.parametrize("left, to20, price, selling, want", [
    (1000, 1e8, 10_000, False, 500),                        # 1억의 5% = 500만 원
    (300, 1e8, 10_000, False, 300),
    (9, 1e5, 10_000, False, 0),                             # 살 때는 0주
    (9, 1e5, 10_000, True, 1),                              # 팔 때는 적어도 1주
    (0, 1e8, 10_000, True, 0),
    (1000, 1e8, 10_001, False, 499),
])
def test_daily_limit(left, to20, price, selling, want):
    assert RB.daily_limit(left, to20, price, selling) == want


def test_daily_limit_adds_up_over_days():
    left, got = 1234, []
    while left:
        q = RB.daily_limit(left, 1e8, 10_000)
        got.append(q)
        left -= q
    assert got == [500, 500, 234]


# ── 상장폐지 · 주식 분할 · 비용 ───────────────────────────────────────────
def test_delisted_is_cashed_out_even_without_an_order():
    b = filled_lead()
    q, cash = b.main["T04"][0], b.cash
    close(b, flat())
    b.at_open({t: 10.0 for t in NAMES if t != "T04"}, FX, gone={"T04": 5.0})
    assert "T04" not in b.main and b.log[-1][5] == "상장폐지"
    assert b.cash == pytest.approx(cash + q * 5.0 * FX * (1 - 0.001))
    s = filled_small()
    s.after_close(flat(1000), [], False)
    s.at_open({t: 1000.0 for t in NAMES if t != "T04"}, gone={"T04": 500.0})
    assert "T04" not in s.main and s.log[-1][4] == 500.0


def test_split_keeps_value_and_the_dip_price_check():
    b = filled_lead()
    q, q1 = b.main["T00"][0], b.main["T01"][0]
    close(b, flat())
    eq = b.eq
    b.split("T00", 4)
    assert b.main["T00"][:2] == [q * 4, 2.5]
    b.at_open({**flat(), "T00": 2.5}, FX)
    close(b, {**flat(), "T00": 2.5})
    assert b.eq == pytest.approx(eq)
    assert b.main["T01"][0] == q1                           # 다른 종목은 그대로
    d = lead()                                              # 급락 매수: 전날 종가 10 → 4로 나뉘면 2.5 와 견줌
    close(d, flat(), dips=["T40", "T41"])
    d.at_open({**flat(), "T40": 2.5, "T41": 2.6}, FX, split={"T40": 4, "T41": 4})
    assert list(d.dips) == ["T40"]


def test_costs_are_taken_on_both_sides():
    b = RB.Small(2e6)
    assert (b.bc, b.sc) == (0.0005, 0.0025) and RB.Lead().bc == RB.Lead().sc == 0.001
    b.after_close(flat(1000), ["T00"], True)
    b.at_open(flat(1000))
    q = b.main["T00"][0]
    assert b.cash == pytest.approx(2e6 - q * 1000 * 1.0005)
    b.after_close(flat(1000), [], True)
    b.at_open(flat(1000))
    assert b.cash == pytest.approx(2e6 - q * 1000 * (0.0005 + 0.0025))


@pytest.mark.parametrize("seed", range(6))
def test_cash_never_goes_below_zero(seed):
    """값 · 순위 · 신호 · 정지 · 분할 · 상장폐지를 마구 섞어 돌림"""
    rnd = random.Random(seed)
    L, S = RB.Lead(1e7, 0.001), RB.Small(1e7)
    px = {t: rnd.uniform(1, 400) for t in NAMES}
    dead = set()
    for day in range(300):
        live = [t for t in NAMES if t not in dead]
        ranked = rnd.sample(live, len(live))
        close(L, px, ranked, rnd.sample(live, 6), rnd.sample(live, 2), rnd.sample(live, 15), day % 20 == 0)
        S.after_close({t: p * 100 for t, p in px.items()}, ranked, day % 40 == 0)
        cut = {rnd.choice(live): rnd.choice([2, 4, 0.5])} if rnd.random() < 0.1 else {}
        for t, k in cut.items():
            px[t] /= k
            L.split(t, k)
            S.split(t, k)
        gone = {rnd.choice(live)} - set(cut) if day % 40 == 39 else set()
        dead |= gone
        op = {t: px[t] * rnd.uniform(0.8, 1.25) for t in live if t not in gone and rnd.random() > 0.05}
        L.at_open(op, FX, {t: px[t] / 2 for t in gone}, cut)
        kr = {t: p * 100 for t, p in op.items()}
        S.at_open(kr, set(rnd.sample(live, 4)), set(rnd.sample(live, 4)), {t: px[t] * 50 for t in gone})
        px.update(op)
        assert L.cash > -1e-2 and S.cash > -1e-2
        assert len(L.main) <= 10 and len(S.main) <= 20 and not set(L.main) & set(L.dips)
        assert not dead & (set(L.main) | set(L.dips) | set(S.main))
        assert all(p[0] > 0 for b in (L.main, L.dips, S.main) for p in b.values())
    assert len(L.log) > 100 and len(S.log) > 60


# ── 실적 급등주 ───────────────────────────────────────────────────────────
def row(t, rise=0.2, times=1.0, to20=1e8, rk=10):
    return (t, 100.0, 100.0 * (1 + rise), to20 * times, to20, rk)


def test_earn_pick_order_and_free_slots():
    R = [row(f"E{i}", times=i) for i in range(1, 8)]
    assert RC.earn_pick(R) == ["E7", "E6", "E5", "E4", "E3"]
    assert RC.earn_pick(R, {"X", "Y", "E7"}) == ["E6", "E5"]     # 오늘 팔 것도 칸을 차지함
    assert RC.earn_pick(R, set("ABCDE")) == [] and RC.earn_pick(R, set("ABCDEF")) == []


def test_earn_pick_conditions():
    R = [row("rise", rise=0.0999), row("thin", to20=1.99e7), row("small", rk=1001), ("new", 0.0, 5.0, 1e8, 1e8, 1),
         row("ok", rise=0.1001, to20=2e7, rk=1000)]
    assert RC.earn_pick(R) == ["ok"]


def test_constants_are_the_agreed_ones():
    assert RC.CHECK == {"lead": 20, "small": 120} and RC.REPORT_DAYS == 200
    E = RC.EARN
    assert (E["rank"], E["to20"], E["rise"], E["slots"], E["hold"]) == (1000, 2e7, 0.10, 5, 20)
    assert (E["form"], E["item"], E["since"], E["signal"], E["buy"]) == ("8-K", "2.02", "16:00", "10:00", "10:01")
    assert (E["wait_min"], E["sell"], E["half_sell"]) == (5, "15:55", "12:55")
    assert RB.Lead().n == 10 and RB.Small().n == 20 and IR.SLOTS == 5
    assert IR.RULE["US"]["buy"] == (375,) and IR.RULE["KR"]["buy"] == tuple(range(240, 371, 10))
    assert RC.KR_ETF_TABS == (1, 2)


# ── 점수 · 순위 ───────────────────────────────────────────────────────────
def test_rank_pct_growth():
    x, ok = np.array([3.0, 1.0, 3.0, np.nan, 9.0]), np.array([1, 1, 1, 1, 0], bool)
    assert RC.rank(x, ok)[:3].tolist() == [2.5, 1.0, 2.5] and np.isnan(RC.rank(x, ok)[3:]).all()
    assert RC.rank(x, ok, True)[:3].tolist() == [1.5, 3.0, 1.5]
    assert RC.pct(x, ok)[1] == pytest.approx(1 / 3)
    g, up = RC.growth(120.0, 100.0, 15.0, 5.0, 2, 200.0)
    assert g == pytest.approx(0.2) and up == pytest.approx(0.1)       # 10 × 4 ÷ 2분기 ÷ 200
    assert np.isnan(RC.growth(120.0, 0.0, 1.0, 1.0, 2, 200.0)[0])
    assert np.isnan(RC.growth(120.0, 100.0, 1.0, 1.0, 0, 200.0)[1])


def us_case(n=20):
    """0번이 1년 수익 · 성장이 가장 낮고 n-1번이 가장 높음"""
    t = np.arange(260)[:, None]
    C = 100 * np.exp(np.linspace(0, 0.004, n)[None, :] * t)
    g = np.linspace(0, 1, n)
    return dict(C=C, days=np.full(n, 260), to20=np.full(n, 1e8), cap=np.full(n, 1e10), traded=np.ones(n, bool), rev_g=g.copy(), ni_up=g.copy(), rev_acc=g.copy())


def test_us_score_uses_top_30pct_and_needs_all_three_numbers():
    k = us_case()
    s = RC.us_day(**k)["score"]
    assert np.flatnonzero(np.isfinite(s)).tolist() == list(range(14, 20)) and np.nanargmax(s) == 19
    k["ni_up"][19] = np.nan
    s = RC.us_day(**k)["score"]
    assert np.isnan(s[19]) and np.nanargmax(s) == 18


def test_us_target_filters_and_cap_rank_before_other_conditions():
    k = us_case()
    k["days"][19], k["to20"][18], k["traded"][17] = 251, 4.9e6, False
    k["cap"][18] = 1e9
    k["to20"][16] = 0.0009 * k["cap"][16]
    assert np.flatnonzero(~RC.us_day(**k)["target"]).tolist() == [16, 17, 18, 19]
    n = 502                                                  # 상장 1년이 안 된 1위도 500위 안의 자리를 차지함
    k = us_case(n)
    k["cap"], k["days"][0] = np.linspace(9e10, 1e10, n), 100
    E = RC.us_day(**k)["target"]
    assert not E[0] and E[1:500].all() and not E[500:].any()


def test_us_dip_signal():
    k = us_case()
    rng = np.random.default_rng(1)
    k["C"] = k["C"] * np.exp(rng.normal(0, 0.002, k["C"].shape))
    k["C"][-4:, 19] *= np.array([0.97, 0.94, 0.91, 0.88])    # 1년 수익 1위가 나흘 내리 빠짐
    r = RC.us_day(**k)
    assert np.flatnonzero(r["dip"]).tolist() == [19] and r["z"][19] <= -1.5 and not r["up5"][19]
    k["C"][-4:, 0] *= np.array([0.97, 0.94, 0.91, 0.88])     # 1년 수익이 낮으면 같은 급락도 신호가 아님
    assert not RC.us_day(**k)["dip"][0]


def kr_case(n=100):
    rng = np.random.default_rng(3)
    C = 1000 * np.exp(np.cumsum(rng.normal(0, 0.01, (260, n)), 0))
    return dict(C=C, days=np.full(n, 260), to20=np.full(n, 2e8), cap=np.linspace(50e8, 1000e8, n), traded=np.ones(n, bool), common=np.ones(n, bool))


def test_kr_smallest_first_without_the_noisiest_third():
    k = kr_case()
    j = RC.kr_day(**k)
    assert j.tolist() == sorted(j) and set(j) <= set(range(20)) and len(j) == 13       # 하위 20종목 중 조용한 2/3
    noisy = int(j[0])
    k["C"][:, noisy] *= np.where(np.arange(260) % 2, 1.1, 1.0)
    assert noisy not in RC.kr_day(**k)


def test_kr_filters_come_before_the_bottom_20pct():
    k = kr_case()
    k["cap"][:10] = 39e8                                     # 40억 원 미만 10종목은 하위 20% 를 재기 전에 빠짐
    j = RC.kr_day(**k)
    assert min(j) >= 10 and max(j) >= 20                     # 남은 90종목의 하위 20% = 10 ~ 27번
    assert max(j) <= 27
    k = kr_case()
    drop = RC.kr_day(**k)[:4]
    k["common"][drop[0]], k["traded"][drop[1]], k["days"][drop[2]], k["to20"][drop[3]] = False, False, 251, 9.9e7
    assert not set(drop) & set(RC.kr_day(**k))
    k = kr_case()
    j0 = RC.kr_day(**k)[0]
    k["to20"][j0] = 0.31 * k["cap"][j0]
    assert j0 not in RC.kr_day(**k)


# ── 장중 규칙 ─────────────────────────────────────────────────────────────
def intraday_case(n=40, k=375, seed=5):
    rng = np.random.default_rng(seed)
    daily, bars = {}, {}
    for i in range(n):
        c = 20000 * np.exp(np.cumsum(rng.normal(0, 0.02, 300)))
        daily[NAMES[i]] = dict(o=c, h=c * 1.01, l=c * 0.99, c=c, v=np.full(300, 1e6))
        p = c[-1] * np.exp(np.cumsum(rng.normal(0, 0.002, k + 1)))
        bars[NAMES[i]] = [(m, x, x * 1.001, x * 0.999, x, 5000.0) for m, x in enumerate(p)]
    return daily, bars


@pytest.mark.parametrize("market", ["US", "KR"])
def test_intraday_model_and_pick(market):
    mod = IR.load_model(os.path.join(ROOT, "bots", f"intraday_{market.lower()}.json"))
    assert len(mod["features"]) == len(mod["edges"]) == 25 and len(mod["trees"]) == 150
    k = IR.RULE[market]["buy"][0]
    daily, bars = intraday_case(k=k)
    J, X, _ = IR.features(k, daily, bars)
    assert X.shape == (40, 25)
    s = dict(zip(J, IR.predict(mod, X)))
    zero = dict(mod, trees=[[lv, [v + 1.0 for v in leaf]] for lv, leaf in mod["trees"]])     # 모두 문턱을 넘게 만든 점수
    got = IR.pick(zero, market, k, daily, bars)
    assert len(got) == IR.SLOTS and [v for _, v in got] == sorted((v for _, v in got), reverse=True)
    held = [t for t, _ in got[:3]]
    more = IR.pick(zero, market, k, daily, bars, held=held, done=held)
    assert len(more) <= 2 and not {t for t, _ in more} & set(held)
    assert IR.pick(zero, market, k, daily, bars, held=NAMES[40:45]) == []
    assert IR.pick(zero, market, k + 1, daily, bars) == []                                    # 정한 때가 아니면 안 삼
    for t, v in IR.pick(mod, market, k, daily, bars):
        assert v == pytest.approx(s[t]) and v >= IR.RULE[market]["times"] * IR.round_trip(market, bars[t][k][4])


def test_intraday_round_trip():
    assert IR.round_trip("US", 50.0) == 0.002
    assert IR.round_trip("KR", 1500) == pytest.approx(2 * 1 / 1500 + 0.0003)                 # 2,000원 미만은 1원 호가
    assert IR.round_trip("KR", 5000) == pytest.approx(2 * 5 / 5000 + 0.0003)
    assert IR.round_trip("KR", 50000) == pytest.approx(0.0013)


def test_intraday_needs_a_big_enough_pool():
    mod = IR.load_model(os.path.join(ROOT, "bots", "intraday_us.json"))
    daily, bars = intraday_case(n=29)
    assert IR.pick(mod, "US", 375, daily, bars) == []


# ── 바깥과 이어지지 않음 ──────────────────────────────────────────────────
@pytest.mark.parametrize("name, allowed", [("rule_core", {"numpy"}), ("rule_book", set()), ("intraday_rule", {"json", "numpy"})])
def test_rule_files_have_no_outside_connection(name, allowed):
    tree = ast.parse(open(os.path.join(ROOT, "bots", name + ".py"), encoding="utf-8").read())
    got = {a.name.split(".")[0] for x in ast.walk(tree) if isinstance(x, ast.Import) for a in x.names}
    got |= {(x.module or ".").split(".")[0] for x in ast.walk(tree) if isinstance(x, ast.ImportFrom)}
    assert got == allowed


def test_research_data_stays_out_of_the_repository():
    assert "site_bot/" in open(os.path.join(ROOT, ".gitignore"), encoding="utf-8").read().split()
    assert not [f for _, _, fs in os.walk(os.path.join(ROOT, "tests")) for f in fs if f.startswith("answers_")]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
