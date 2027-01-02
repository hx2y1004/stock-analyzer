"""커스텀 v2.9 PR 2B — 저녁 급락 줍기(정규장 종가 기준 · 근접 주문) · 나눠서 익절 · 보유 상태 · 추가 조건 · 안전장치. 네트워크 없음(4단계 · PR 1A 시험의 가짜 시세 재사용)."""
import json
import os
import sys
from datetime import date, timedelta
from decimal import Decimal as Dec

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pytest

import test_lab_custom_v2 as V2
import test_lab_runner_stage4 as S4
import test_lab_trade_fill_pr1a as F
from services import lab_api, lab_config as LC, lab_rules_eval as LE
from test_lab_custom_v2 import bad, v2
from test_lab_runner_stage4 import CLOCK, EX, KR1, LR, M, P2, PX, RUN, U, bot, db, et, item, kst, orders, web

fresh, _env, _fill, _more = S4.fresh, S4._env, F._fill, V2._more
TR = F.TR
AGO = 2


@pytest.fixture(autouse=True)
def _pr2b(_env, _fill, _more, monkeypatch):
    RUN.D.update(PosState=M.LabPositionState, Movers=M.MarketMoversDaily)
    monkeypatch.setitem(RUN.D, "prices", lambda ts: {t: {"price": PX[t], "timestamp": CLOCK["t"] - AGO} for t in ts if PX.get(t)})
    CLOCK["t"] = P2.US_OPEN
    yield
    RUN.D.pop("PosState", None); RUN.D.pop("Movers", None)


def dip(**kw):
    """저녁 급락 줍기 프리셋 (화면의 프리셋과 같은 값 — test_lab_ui_stage5 가 비교)"""
    z = {"version": 2, "markets": ["US"], "sessions": {"US": ["after"]},
         "universe": {"source": "market_movers", "max_candidates": 50, "max_watch_per_bot": 50, "reg_change_min_pct": 16, "reg_turnover_usd_min": 200000, "reg_turnover_usd_max": 5000000,
                      "exclude_non_common_us": True, "exclude_half_day_after": True},
         "buy": {"anchor": "regular_close", "limit_offset_pct": -5, "order_near_pct": 2, "entry_window_ny": ["16:01", "17:15"], "max_positions": 17, "max_single_weight_pct": 6},
         "guardrails": {}, "exit": {"stop_loss_pct": 20, "take_profit_pct": 4, "max_hold_days": 2}, "trade_fill_enabled": True, "fill_share": 1}
    for k, v in kw.items():
        a, _, b = k.partition("__")
        if b:
            z[a][b] = v
        else:
            z[a] = v
    return z


def mover(t, close=100., chg=20., tv=1e6, day="2026-12-15", common=True, session="regular", bucket="micro"):
    db.session.add(M.MarketMoversDaily(trade_date=day, market="US", session=session, ticker=t, name=f"{t} Inc", cap_bucket=bucket, is_common=common, prev_close=close / (1 + chg / 100), close_price=close,
                                       change_pct=chg, turnover_usd=tv, volume=tv / close))
    db.session.commit()
    RUN._SRC.clear()


def tr(px, vol, t="AAA"):
    """다음 차례에 보일 체결 하나 (지금부터 10초 뒤)"""
    F.tr(px, vol, t=t, at=CLOCK["t"] + 10)


def go(sec=20, n=1, arena=True):
    """시간을 옮기고 원장 판정 → 실행기"""
    for _ in range(n):
        CLOCK["t"] += sec
        for q in P2.QUOTES.values():
            q["trade_ts"] = q["recv_ts"] = CLOCK["t"] - 1
        if arena:
            for t in EX.active_tickers():
                EX.process_ticker(t)
        RUN.tick()


def set_px(t, v):
    PX[t] = v
    P2.t1(t, v)


def give(a, t="AAA", qty=10, px=100, days=0):
    kr = t.endswith(".KS")
    p = M.ArenaPosition(agent_id=a.id, ticker=t, market="KR" if kr else "US", qty=qty, reserved_qty=0, avg_price=Dec(px), avg_fx_rate=Dec(1 if kr else 1300), cost_basis_krw=qty * px * (1 if kr else 1300),
                        currency="KRW" if kr else "USD", opened_at=EX._utc_naive(CLOCK["t"] - 60 - days * 86400))
    db.session.add(p)
    db.session.commit()
    return p


def pos(a, t="AAA"):
    db.session.expire_all()
    return M.ArenaPosition.query.filter_by(agent_id=a.id, ticker=t).first()


def states():
    db.session.expire_all()
    return M.LabPositionState.query.order_by(M.LabPositionState.id).all()


# ── 1. 저녁 급락 줍기 ───────────────────────────────────────────────────
def test_evening_dip_end_to_end(monkeypatch):
    import requests
    monkeypatch.setattr(requests.Session, "request", lambda *a, **k: (_ for _ in ()).throw(AssertionError("외부 호출")))
    CLOCK["t"] = et(15, 58)
    a = bot(dip(), initial_krw=1_500_000)
    set_px("AAA", 98.)
    go(n=2)
    assert orders() == [] and RUN.snapshot(a.id)["items"] == []           # 마감 전에는 후보가 없음
    CLOCK["t"] = et(16, 0, s=10)
    P2.BARS["AAA"] = (20, 50_000)                                         # C등급
    mover("AAA", 20.); mover("LOW", chg=15.9); mover("THIN", tv=199_999); mover("BIG", tv=5_000_001); mover("WARR", common=False); mover("OLD", day="2026-12-14"); mover("EXT", session="after")
    set_px("AAA", 19.)
    go(arena=False)
    assert [i["ticker"] for i in RUN.snapshot(a.id)["items"]] == ["AAA"] and orders() == [] and "매수 시간 아님" in item(a)["reason"]        # 16:01 전
    CLOCK["t"] = et(16, 1)
    set_px("AAA", 19.39)                                                  # 19 × 1.02 = 19.38 보다 위
    go(n=3)
    w = M.ArenaWallet.query.filter_by(agent_id=a.id).first()
    assert orders() == [] and w.reserved_usd == 0 and item(a)["reason"] == "목표가 대기" and (item(a)["target_price"], item(a)["anchor_price"]) == (19, 20)
    set_px("AAA", 19.38)
    go()
    o, = orders()
    assert (o.side, o.status, float(o.limit_price), float(o.stop_price), o.session) == ("BUY", "PENDING", 19, 15.2, "extended")
    assert o.req_qty == int(1_500_000 * .06 / 1300 * .985 / 19) == 3
    CLOCK["t"] = et(16, 30)                                               # 목표가에서 멀어져도 17:15 까지는 그대로 둠
    set_px("AAA", 19.9)
    go(n=20)
    assert [x.status for x in orders()] == ["PENDING"]
    tr(18.9, 2)
    go()
    o, = orders(side="BUY")
    assert (o.status, o.fill_qty, float(o.fill_price)) == ("PARTIAL", 2, 19) and pos(a).qty == 2
    CLOCK["t"] = et(17, 14, s=20)
    go()
    buy = orders(side="BUY")
    assert len(buy) == 1 and buy[0].status == "PARTIAL"
    go(n=2)                                                               # 17:15 을 넘김 → 남은 1주만 취소
    b, = orders(side="BUY")
    assert (b.status, b.reject_reason, b.fill_qty) == ("FILLED", "partial_cancelled", 2) and pos(a).qty == 2
    assert M.ArenaWallet.query.filter_by(agent_id=a.id).first().reserved_usd == 0
    s, = orders(side="SELL")                                              # 익절은 +4% 지정가로 미리
    assert (s.status, s.req_qty, float(s.limit_price)) == ("PENDING", 2, 19.76) and s.idempotency_key == f"lab:nc:{a.id}:1:2026-12-15:AAA:sell:s1:1"
    assert float(pos(a).stop_loss_price) == 15.2 and pos(a).take_profit_price is None and RUN._sent(a, "AAA", "SELL", CLOCK["t"]) == 0
    go(n=10)
    assert len(orders()) == 2                                             # 다시 사지도, 익절을 또 걸지도 않음
    TR.clear()
    tr(19.76, 50)                                              # 지정가에 닿기만 한 체결은 세지 않음
    go()
    assert pos(a).qty == 2
    tr(19.8, 50)
    go()
    assert pos(a) is None and float(orders(side="SELL")[0].fill_price) == 19.76
    go(n=2)
    assert states() == [] and len(orders()) == 2


def filled(a, qty=10, px=19.):
    """애프터장에 qty 주가 체결된 보유"""
    CLOCK["t"] = et(16, 1)
    mover("AAA", 20.)
    P2.BARS["AAA"] = (20, 50_000)
    set_px("AAA", px)
    go(n=5)                                                               # 장이 바뀐 뒤 90초는 체결을 세지 않음
    tr(18.5, qty)
    go()
    TR.clear()
    return pos(a)


def test_dip_expires_and_sells_at_the_next_close():
    a = bot(dip())
    p = filled(a, 10 ** 6)
    n = p.qty
    go(n=2)
    assert orders(side="SELL")[0].status == "PENDING"
    CLOCK["t"] = et(4, 5, d=16)                                           # 다음 날 장전: 어제 낸 익절은 만료 → 새로 걺
    go(n=3)
    assert [o.status for o in orders(side="SELL")] == ["EXPIRED", "PENDING"]
    CLOCK["t"] = et(15, 38, d=16)
    set_px("AAA", 18.)
    go(n=2)
    assert orders(side="SELL")[-1].idempotency_key.endswith("2026-12-15:AAA:sell:s1:2")
    CLOCK["t"] = et(15, 40, d=16)
    go()
    L = orders(side="SELL")
    assert [o.status for o in L] == ["EXPIRED", "CANCELLED", "PENDING"] and L[-1].idempotency_key.endswith("2026-12-15:AAA:sell:1") and L[-1].req_qty == n and float(L[-1].limit_price) == 17.94
    tr(18, 10 ** 6)
    go()
    assert pos(a) is None


def test_dip_stop_loss_takes_over_the_resting_order():
    a = bot(dip())
    n = filled(a, 100).qty
    go(n=1)
    assert n == 100 and orders(side="SELL")[0].status == "PENDING" and [o.status for o in orders(side="BUY")] == ["PARTIAL"]
    set_px("AAA", 15.)
    go(12, n=2)
    L = orders()
    assert [(o.session, o.side, o.status) for o in L] == [("extended", "BUY", "FILLED"), ("extended", "SELL", "CANCELLED"), ("auto", "SELL", "PENDING")] and L[-1].req_qty == 100
    tr(14.9, 1000)
    go()
    assert pos(a) is None and float(orders()[-1].fill_price) == 14.9


def test_resting_order_grows_with_the_fills():
    a = bot(dip())
    filled(a, 10)
    tr(18.5, 5)
    go()
    assert pos(a).qty == 15 and [o.req_qty for o in orders(side="SELL")] == [10]         # 매수가 이어지는 동안은 1분에 한 번만
    go(n=3)
    assert [o.req_qty for o in orders(side="SELL")] == [10, 5] and pos(a).reserved_qty == 15


@pytest.mark.parametrize("day,close,n", [(24, 13, 0), (23, 16, 1)])
def test_half_day_is_skipped(day, close, n):
    a = bot(dip())
    CLOCK["t"] = et(16, 1, d=day)
    P2.BARS["AAA"] = (20, 50_000)
    mover("AAA", 20., day=f"2026-12-{day}")
    set_px("AAA", 19.)
    go(n=2)
    assert len(orders()) == n and RUN._window("US", date(2026, 12, day))[1] == et(close, 0, d=day)
    v = LC.views(LC.normalize_config(dip()))[0]
    assert RUN._gate(a, v, {}, et(16, 2, d=24)) == "조기 폐장일" and RUN._gate(a, v, {}, et(16, 2, d=23)) is None and RUN._gate(a, v, {}, et(17, 15, d=23)) == "매수 시간 아님"


def test_waiting_orders_count_as_slots_and_follow_the_corrected_close():
    a = bot(dip(buy__max_positions=2))
    CLOCK["t"] = et(16, 1)
    for i, t in enumerate(("AAA", "BBB", "CCC")):
        mover(t, 20., tv=3e6 - i)
        P2.BARS[t] = (20, 50_000)
        set_px(t, 19.1)
    go(n=6)
    assert {o.ticker for o in orders()} == {"AAA", "BBB"} and "빈 자리 없음" in item(a, "CCC")["reason"]
    M.MarketMoversDaily.query.filter_by(ticker="AAA").update({"close_price": 19.9})      # 마감 20분 뒤 바로잡은 종가
    db.session.commit()
    CLOCK["t"] += 200                                                     # 같은 종목 매수 간격(3분)
    go(n=2)
    L = orders(ticker="AAA")
    assert [(o.status, float(o.limit_price)) for o in L] == [("CANCELLED", 19), ("PENDING", 18.9)]


def test_dip_watches_fifty_and_shares_the_total():
    for i in range(60):
        mover(f"S{chr(65 + i // 26)}{chr(65 + i % 26)}", tv=4e6 - i)
    CLOCK["t"] = et(16, 1)
    B = [bot(dip(), f"봇{i}") for i in range(3)]
    go(arena=False)
    n = [len(RUN.snapshot(b.id)["items"]) for b in B]
    assert n == [50, 50, 50] and S4.CALLS["daily"] == []                  # 같은 종목이라 전체 한도 안이고, 일봉은 받지 않음


def test_preview_shows_the_latest_close(web):
    mover("AAA", 20.); mover("WARR", common=False); mover("NOTV", tv=1e6)
    M.MarketMoversDaily.query.filter_by(ticker="NOTV").update({"turnover_usd": None})
    db.session.commit()
    CLOCK["t"] = et(10, 0, d=16)
    r = web.post(f"{U}/preview", json={"strategy_config": dip()}).get_json()
    assert [(x["ticker"], x["price"], x["change_pct"]) for x in r["rows"]] == [("AAA", 20, 20)] and r["missing"] == 1 and r["pending"] == [] and r["breakeven"]["warn"] and r["price_at"]
    a = web.post(f"{U}/agents", json={"name": "저녁", "strategy_config": dip(), "initial_krw": 1_500_000}).get_json()["agent"]
    b = web.post(f"{U}/agents/{a['id']}/clone", json={"strategy_config": dip(fill_share=.1)}).get_json()["agent"]
    assert (b["strategy_config"]["fill_share"], M.ArenaWallet.query.filter_by(agent_id=b["id"]).first().initial_krw) == (.1, 1_500_000)


# ── 2. 나눠서 익절 ──────────────────────────────────────────────────────
STAGES = [{"pct": 5, "sell_pct": 30}, {"pct": 10, "sell_pct": 30}, {"pct": 20, "sell_pct": 40}]


def staged(fill=False, **kw):
    a = bot(v2(exit={"tp_mode": "fixed_stages", "tp_stages": STAGES, "stop_loss_pct": 10}, trade_fill_enabled=fill, **kw))
    give(a, "AAA", qty=101, px=100)
    return a


def test_stages_one_by_one():
    a = staged()
    for v, left in ((104.9, 101), (105.1, 71), (106, 71), (110.2, 41), (109, 41), (111, 41), (120.5, 0)):
        set_px("AAA", v)
        go(n=2)
        assert (pos(a).qty if pos(a) else 0) == left, v
    L = orders(side="SELL")
    assert [o.idempotency_key.rsplit("sell:", 1)[1] for o in L] == ["s1:1", "s2:1", "s3:1"] and [o.fill_qty for o in L] == [30, 30, 41] and RUN._sent(a, "AAA", "SELL", CLOCK["t"]) == 0
    assert states() == []


def test_gap_over_two_stages_sells_once():
    a = staged()
    set_px("AAA", 112)
    go(n=6)
    o, = orders(side="SELL")
    assert (o.fill_qty, pos(a).qty, states()[0].stage_done, states()[0].base_qty) == (60, 41, 2, 101) and o.idempotency_key.endswith("sell:s2:1")
    set_px("AAA", 130)
    go(n=4)
    assert pos(a) is None and sum(o.fill_qty for o in orders(side="SELL")) == 101


def test_gap_with_partial_fills_never_oversells():
    a = staged(fill=True)
    set_px("AAA", 112)
    go(arena=False)
    o, = orders(side="SELL")
    assert (o.status, o.req_qty) == ("PENDING", 60) and float(o.limit_price) == 111.67
    tr(112, 40)
    go()
    assert orders(side="SELL")[0].status == "PARTIAL" and pos(a).qty == 61 and states()[0].stage_done == 1
    TR.clear()
    go(n=6)                                                               # 90초 뒤 남은 20주를 거두고 그만큼만 다시
    go()
    L = orders(side="SELL")
    assert [(o.status, o.req_qty, o.idempotency_key[-4:]) for o in L] == [("FILLED", 60, "s2:1"), ("PENDING", 20, "s2:2")] and states()[0].stage_done == 1
    tr(112, 500)
    go(n=3)
    assert pos(a).qty == 41 and states()[0].stage_done == 2 and len(orders(side="SELL")) == 2


def test_partial_buy_is_cancelled_before_a_stage_sale(monkeypatch):
    a = bot(v2(exit={"tp_mode": "fixed_stages", "tp_stages": STAGES}, trade_fill_enabled=True))
    set_px("AAA", 99.8)
    go(n=2)
    tr(99, 50)
    go()
    b, = orders()
    assert (b.status, b.fill_qty) == ("PARTIAL", 50)
    seen = []
    real, cancel = EX.place_order, EX.cancel_order
    monkeypatch.setattr(EX, "cancel_order", lambda g, i, now=None: (seen.append("cancel"), cancel(g, i, now=now))[1])
    monkeypatch.setattr(EX, "place_order", lambda g, z, **k: (seen.append((z["side"], M.ArenaOrder.query.get(b.id).status)), real(g, z, **k))[1])
    TR.clear()
    set_px("AAA", 112)
    go(arena=False)
    b, s = orders()
    assert seen == ["cancel", ("SELL", "FILLED")] and (b.status, b.reject_reason) == ("FILLED", "partial_cancelled") and s.req_qty == 30 and states()[0].base_qty == 50


def test_state_is_per_holding_and_cleaned():
    a = staged()
    set_px("AAA", 106)
    go(n=2)
    s, = states()
    assert (s.stage_done, s.base_qty, s.entry_price) == (1, 101, 100) and s.peak_price == 106
    p = pos(a)
    db.session.delete(p)
    db.session.commit()
    old = s.opened_at
    CLOCK["t"] += 60
    p = give(a, "AAA", qty=50, px=100)                                    # 다 팔고 다시 삼
    assert RUN._state(a, p, make=False) is None and RUN._state(a, p).stage_done == 0 and len(states()) == 2      # 정리하기 전이라도 앞 보유의 단계를 이어받지 않음
    db.session.rollback()
    go(n=2)
    s, = states()
    assert s.opened_at != old and (s.base_qty, s.stage_done) == (50, 1) and pos(a).qty == 35
    dup = M.LabPositionState(agent_id=s.agent_id, ticker="AAA", opened_at=s.opened_at, entry_price=1)
    db.session.add(dup)
    with pytest.raises(Exception, match="UNIQUE"):
        db.session.commit()
    db.session.rollback()
    EX.reset_lab_agent(M.ArenaAgent.query.get(a.id))
    go(arena=False)
    assert states() == []


def test_split_keeps_the_stage():
    a = staged()
    set_px("AAA", 106)
    go(n=2)
    p = pos(a)
    p.qty, p.avg_price, p.stop_loss_price = p.qty * 2, Dec(50), Dec(45)      # 1 → 2 분할
    db.session.commit()
    set_px("AAA", 53)
    go(n=2)
    s, = states()
    assert (s.base_qty, s.stage_done, s.entry_price, s.peak_price) == (202, 1, 50, 53) and pos(a).qty == 142
    set_px("AAA", 55.5)
    go(n=2)
    assert pos(a).qty == 202 - 121


def test_variable_take_profit():
    """낙폭 되돌림 = 고점 110 까지의 절반, 변동폭 = 4 × 2"""
    for x, want in (({"tp_mode": "drop_retrace", "tp_retrace_pct": 50}, 105), ({"tp_mode": "atr_mult", "tp_atr_mult": 2}, 108)):
        a = bot(v2(exit={**x, "max_hold_days": 5}), x["tp_mode"])
        S4.px("AAA", 99.8)
        go(n=2)
        o = orders(agent_id=a.id)[0]
        assert float(o.limit_price) == 100 and float(pos(a).take_profit_price) == want
    v = LC.views(LC.normalize_config(dip(exit={"tp_mode": "drop_retrace", "tp_retrace_pct": 40})))[0]
    assert round(RUN.take_profit(v, 19, 20, None), 4) == 19.4 and RUN.take_profit(v, 19, 19, None) is None


# ── 3. 근접 주문 · 추가 조건 ────────────────────────────────────────────
def test_near_order_on_a_pullback():
    a = bot(v2(buy__order_near_pct=3))
    set_px("AAA", 103.5)
    go(n=2)
    assert orders() == [] and item(a)["reason"] == "목표가 대기"
    set_px("AAA", 102.9)
    go(n=30)                                                              # 185초가 지나도 그대로 걸어 둠
    o, = orders()
    assert (o.status, float(o.limit_price)) == ("PENDING", 100)
    a.is_enabled = False
    db.session.commit()
    go()
    assert orders()[0].status == "CANCELLED"


def rows(n, f=lambda i: 100 + i * .1, vol=1000.):
    d = date(2026, 1, 1)
    return [(d + timedelta(days=i), f(i), f(i) + 1, f(i) - 1, f(i), vol) for i in range(n)]


def test_conditions_need_enough_bars_and_check_values():
    up, dn = LE.indicators(rows(140)), LE.indicators(rows(140, lambda i: 200 - i * .1))
    assert "vol20" in LE.indicators(rows(55)) and not {"ma50", "high55", "ma120"} & set(LE.indicators(rows(55))) and "ma120" not in LE.indicators(rows(129)) and "ma120" in LE.indicators(rows(130)) and "ma50" in LE.indicators(rows(56))
    assert up["rsi"] == 100 and dn["rsi"] == 0 and round(up["ma20"], 3) == round(100 + .1 * 129.5, 3) and round(up["close120"], 3) == 102
    f = lambda i, px, vr=None, **c: LE.failed(c, i, px, vr)
    assert f(up, 114, above_ma20=True, above_ma50=True, above_ma120=True, ma120_rising=True, ret120_min_pct=10, high55_gap_max_pct=3) is None
    assert f(up, 109, above_ma50=True) == "50일선 아래" and f(up, 109, above_ma20=True) == "20일선 아래" and f(up, 114, rsi_max=70) == "RSI 100" and f(up, 100, high55_gap_max_pct=5) == "55일 고가에서 멀리 떨어짐"
    assert f(dn, 186, ma120_rising=True) == "120일선 하락 중" and f(dn, 186, above_ma120=True) == "120일선 아래" and f(up, 114, ret120_min_pct=20) == "120일 수익률 부족"
    assert "모자라" in f(LE.indicators(rows(100)), 114, above_ma120=True) and f(LE.indicators(rows(100)), 114, above_ma50=True) is None and "모자라" in f(None, 1, above_ma20=True)
    assert f({}, 1, live_vol_ratio_min=2) == "거래량 확인 안 됨" and f({}, 1, 1.5, live_vol_ratio_min=2) == "거래량 1.5배" and f({}, 1, 2.0, live_vol_ratio_min=2) is None and f(None, 1, above_ma20=False) is None
    b = [(i, 1, 1, 1, 1, 10.) for i in range(39)]
    assert LE.live_vol_ratio(b, 1950, 39, 390) == 2 and LE.live_vol_ratio(b, 1950, 4, 390) is None and LE.live_vol_ratio(b, None, 39, 390) is None


def test_conditions_block_a_buy():
    a, b = bot(v2(buy__conditions={"above_ma20": True}), "가"), bot(v2(buy__conditions={"live_vol_ratio_min": 1.5}), "나")
    S4.px("AAA", 99.8)
    go(n=2)
    assert orders() == [] and "모자라" in item(a)["reason"] and item(b)["reason"] == "거래량 확인 안 됨"
    assert LC.core(LC.normalize_config(v2(buy__conditions={"above_ma20": True}))) != LC.core(LC.normalize_config(v2()))


def test_vwap_loss_reads_held_minutes_first():
    bar = lambda i, p: (i, p, p, p, p, 100.)
    good = [bar(i, 100 + i * .1) for i in range(20)]
    assert LE.vwap_loss(good) is False and LE.vwap_loss(good + [bar(20, 95)]) is False and LE.vwap_loss(good + [bar(20, 95), bar(21, 95)]) is True
    assert LE.vwap_loss(good + [bar(20, 95), bar(21, 95), bar(22, 95)], since=20) is False      # 산 뒤로 위에 있던 적이 없으면 이탈이 아님
    a = bot(v2(exit={"vwap_loss": True, "max_hold_days": 5}, universe__manual_tickers=["BBB"]))
    give(a, "AAA", qty=10, px=90, days=1)
    set_px("AAA", 95); S4.px("BBB", 99.8)
    k = int((CLOCK["t"] - RUN._window("US", date(2026, 12, 15))[0]) // 60)
    S4.MIN["AAA"] = [bar(i, 100 + i * .1) for i in range(max(3, k - 2))] + [bar(i, 95) for i in range(max(3, k - 2), k + 30)]
    go(arena=False)
    assert S4.CALLS["minute"][0][0] == "AAA"
    go(n=2)
    assert [(o.ticker, o.side) for o in orders() if o.side == "SELL"] == [("AAA", "SELL")] and "VWAP 이탈" in M.ArenaJournal.query.filter_by(action="SELL").first().reasoning


# ── 4. 안전장치 ─────────────────────────────────────────────────────────
def test_halt_cap_is_two_percent():
    z = LC.normalize_config(v2(guardrails__halt_loss_cap_pct=1.0, guardrails__halt_worst_drop_pct=50, buy__max_single_weight_pct=20))
    assert LC.halt_weight(z) == 2 and LC.limits(z)["halt_weight_pct"] == 2 and LC.limits(z)["by_market"]["US"]["weight_pct"] == 20
    y = LC.limits(LC.normalize_config(v2(guardrails={"halt_loss_cap_pct": 1.0, "halt_worst_drop_pct": 50, "halt_cap_scope": "all"})))
    assert y["by_market"]["US"]["weight_pct"] == 2 and y["halt_weight_pct"] is None
    old = LC.normalize_config(v2(guardrails__halt_loss_cap_pct=8))       # 이 칸이 생기기 전에 저장한 봇은 예전 뜻 그대로
    assert LC.limits(old)["by_market"]["US"]["weight_pct"] == 8 and LC.normalize_config(old) == old and LC.halt_weight(LC.normalize_config(v2())) is None


def test_halt_cap_only_for_small_or_grade_c():
    g = {"halt_loss_cap_pct": 1.0, "halt_worst_drop_pct": 50}
    P2.BARS["CCC"] = (100, 10_000)                                        # 하루 100만 달러 → C등급
    db.session.add(M.RuleUniverse(market="US", ticker="AAA", price=1, cap_rank=1, turnover=1, market_cap=5e10))
    db.session.add(M.RuleUniverse(market="US", ticker="BBB", price=1, cap_rank=2, turnover=1, market_cap=1e9))
    db.session.commit()
    bot(v2(guardrails=g, universe__manual_tickers=["AAA", "BBB", "CCC"], trade_fill_enabled=True))
    for t in ("AAA", "BBB", "CCC"):
        set_px(t, 99.8)
    go(n=5)
    q = {o.ticker: o.req_qty for o in orders()}
    small = int(1e8 * .02 / 1300 * .985 / 100)
    assert q["AAA"] > 9 * small and abs(q["BBB"] - small) <= 1 and abs(q["CCC"] - small) <= 1


def test_big_loss_counts_open_losses():
    a = bot(v2(guardrails__big_loss_pause_pct=2))
    give(a, "BBB", qty=700, px=100)
    EX.D["quotes"].remember("BBB", Dec(80), CLOCK["t"])                    # 팔지 않은 평가손실
    set_px("AAA", 99.8)
    w = M.ArenaWallet.query.filter_by(agent_id=a.id).first()
    w.krw_cash -= 700 * 100 * 1300
    db.session.commit()
    go(n=2, arena=False)
    assert orders() == [] and "오늘 손실 한도" in item(a)["reason"]


def test_month_drawdown_stops_until_the_next_month():
    a = bot(v2(guardrails__month_mdd_stop_pct=5))
    S = lambda d, v: db.session.add(M.ArenaEquitySnapshot(agent_id=a.id, snapshot_type="INTRADAY_15M", equity_krw=v, created_at=EX._utc_naive(kst(12, d=d))))
    S(2, 110_000_000); S(3, 104_000_000); S(4, 112_000_000)               # 5.5% 내렸다가 회복해도 그 달은 멈춤
    db.session.commit()
    set_px("AAA", 99.8)
    go(n=2, arena=False)
    assert orders() == [] and "이번 달 낙폭 한도" in item(a)["reason"]
    row = M.ArenaAgent.query.get(a.id)
    row.round_started_at = EX._utc_naive(kst(12, d=5))                    # 새 회차는 새로 셈
    db.session.commit()
    RUN._SRC.clear()
    assert RUN._month_drop(row, CLOCK["t"]) == 0


def test_swap_sells_the_worst_once_a_day():
    a = bot(v2(guardrails__swap_loss_pct=5, buy__max_positions=2, universe__manual_tickers=["AAA"]))
    give(a, "BBB", qty=10, px=100, days=1); give(a, "CCC", qty=10, px=100, days=1)
    set_px("AAA", 99.8); set_px("BBB", 94); set_px("CCC", 90)
    go(arena=False)
    L = orders()
    assert [(o.side, o.ticker, o.idempotency_key[-7:]) for o in L] == [("SELL", "CCC", "sell:w1")] and "교체 매도함" in item(a)["reason"]
    go(n=2)
    assert [(o.side, o.ticker) for o in orders()] == [("SELL", "CCC"), ("BUY", "AAA")]
    b = bot(v2(buy__max_positions=1), "교체 안 함")
    give(b, "BBB", qty=10, px=200, days=1)
    go(n=2)
    assert [o for o in orders(agent_id=b.id)] == [] and "빈 자리 없음" in item(b)["reason"]


@pytest.mark.parametrize("t,hours", [("AAA", (et(15, 44), et(15, 45), et(15, 55), et(15, 56))), (KR1, (kst(15, 4), kst(15, 5), kst(15, 18), kst(15, 19)))])
def test_close_stop_only_near_the_close(t, hours):
    m = "US" if t == "AAA" else "KR"
    a = bot(v2((m,), universe__manual_tickers=[t], exit={"stop_loss_pct": 5, "stop_basis": "close", "hard_stop_pct": 12}))
    k = 1 if m == "US" else 700
    give(a, t, qty=10, px=100 * k)
    cfg = RUN._bots()[0][1]
    p = pos(a, t)
    assert [bool(RUN._close_stop(cfg, p, 94 * k, h)) for h in hours] == [False, True, True, False] and not RUN._close_stop(cfg, p, 95.5 * k, hours[1])
    CLOCK["t"] = hours[0] - 60
    PX[t] = 94 * k; P2.t1(t, 94 * k)
    go(arena=False)
    assert orders() == []
    CLOCK["t"] = hours[1]
    go(arena=False)
    assert [o.side for o in orders()] == ["SELL"]


def test_hard_stop_goes_to_the_exchange():
    bot(v2(exit={"stop_loss_pct": 5, "stop_basis": "close", "hard_stop_pct": 12}))
    S4.px("AAA", 99.8)
    go(n=2)
    assert float(orders()[0].stop_price) == 88


# ── 5. 설정 검사 ────────────────────────────────────────────────────────
@pytest.mark.parametrize("z", [dip(universe__source="top_turnover"), v2(universe__source="market_movers"), dip(sessions={"US": ["regular"]}), dip(exit={"max_hold_days": 1}), dip(exit={"force_close_eod": True}),
                               v2(buy={"anchor": "vwap", "order_near_pct": 2}), v2(buy={"anchor": "high20_break", "limit_offset_pct": 1, "order_near_pct": 2}), v2(exit={"tp_mode": "atr_mult"}),
                               v2(exit={"tp_mode": "drop_retrace"}), v2(buy={"anchor": "vwap"}, exit={"tp_mode": "drop_retrace", "tp_retrace_pct": 50}), v2(exit={"tp_stages": STAGES + [{"pct": 30, "sell_pct": 1}]}),
                               v2(exit={"stop_loss_pct": 5, "stop_basis": "close"}), v2(exit={"stop_loss_pct": 5, "stop_basis": "close", "hard_stop_pct": 5}), v2(buy={"anchor": "vwap"}, exit={"vwap_loss": True, "max_hold_days": 3})])
def test_config_rejects(z):
    bad(z)


def test_overnight_stays_off(web):
    for z in (dip(overnight=True), dip(sessions={"US": ["after", "overnight"]})):
        bad(z, "주간거래")
        assert web.post(f"{U}/agents", json={"name": "x", "strategy_config": z}).status_code == 400
    assert LC.pending(LC.normalize_config(v2(buy={"anchor": "extended_close"}))) == ["장외 종가 기준 매수"] and LC.pending(LC.normalize_config(dip())) == []
    assert LC.normalize_config(v2(exit={"tp_mode": "stages", "tp_stages": STAGES}))["exit"]["tp_mode"] == "fixed_stages"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
