"""커스텀 v2.9 PR 1A — 실체결 엔진(trade_fill_enabled). 네트워크 없음: test_lab_runner_stage4 · test_arena_exchange_pr2 의 가짜 시세 재사용."""
import json
import os
import sys
from datetime import timedelta
from decimal import Decimal as Dec

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "tests")]
os.environ.setdefault("ARENA_SCHEDULER", "0")

import pytest

import market.splits as splits
import models as M
import test_arena_exchange_pr2 as P2
import test_lab_runner_stage4 as S4
from services import arena_api, arena_exchange as EX, arena_quotes, lab_rules as LR, lab_runner as RUN, toss_api

fresh, _env = P2.fresh, S4._env
db, CLOCK = M.db, P2.CLOCK
KR, US = "005930.KS", "AAA"
TR, BARS1, ASKED = {}, {}, []


@pytest.fixture(autouse=True)
def _fill(monkeypatch, _env):
    for d in (TR, BARS1, EX._TRADE_AT, EX._PEAK, EX._S1LOG):
        d.clear()
    ASKED.clear()
    EX._TRADE_USE.update(t=0.0, sec=0.0)
    toss_api._PX_CALLS.clear()

    def trades(t):
        ASKED.append(t)
        return TR.get(t, [])
    monkeypatch.setitem(EX.D, "toss_trades", trades)
    monkeypatch.setitem(EX.D, "toss_minutes", lambda t: BARS1.get(t))
    monkeypatch.setitem(splits.D, "arena_close", EX._close_remainder)
    CLOCK["t"] = P2.KR_OPEN


def lab(share=1, name="실체결", on=True, **kw):
    c = S4.cfg(**kw)
    if on:
        c["trade_fill_enabled"] = True
    if share != 1:
        c["fill_share"] = share
    return S4.bot(c, name=name)


def tr(px, vol, t=KR, ago=1, at=None):
    """지금부터 ago 초 전에 난 체결 하나를 더함"""
    TR.setdefault(t, []).append({"price": px, "volume": vol, "timestamp": CLOCK["t"] - ago if at is None else at})


def go(sec=10, t=KR):
    CLOCK["t"] += sec
    q = P2.QUOTES.get(t)
    if q and q.get("trade_ts"):
        q["trade_ts"] = q["recv_ts"] = CLOCK["t"] - 1
    return EX.process_ticker(t)


def one(i):
    db.session.expire_all()
    return M.ArenaOrder.query.get(i)


def buy(a, key="b1", qty=100, **kw):
    P2.t1(KR, 70000)
    st, z = P2.place(a, key, qty=qty, **kw)
    assert st == 202 and z["order"]["status"] == "PENDING"               # 1티어 호가가 넉넉해도 바로 체결되지 않음
    return z["order"]["id"]


def own(a, qty=100, avg="70000", t=KR, **kw):
    us = not t.endswith(".KS")
    p = M.ArenaPosition(agent_id=a.id, ticker=t, market="US" if us else "KR", qty=qty, reserved_qty=0, avg_price=Dec(avg), avg_fx_rate=Dec(1300 if us else 1),
                        cost_basis_krw=int(Dec(avg) * qty * (1300 if us else 1)), currency="USD" if us else "KRW", opened_at=EX._utc_naive(CLOCK["t"] - 60),
                        **{k: Dec(str(v)) for k, v in kw.items()})
    db.session.add(p)
    db.session.commit()
    return p


def autos():
    db.session.expire_all()
    return M.ArenaOrder.query.filter_by(session="auto").order_by(M.ArenaOrder.id).all()


def stop_out(a, px=65000):
    """손절선 아래를 두 번 확인시켜 자동 청산을 띄움"""
    P2.t1(KR, px)
    go()
    P2.t1(KR, px)
    go(12)


# ── 설정 · 격리 ─────────────────────────────────────────────────────────
def test_flags_are_off_by_default_and_only_for_lab_accounts(monkeypatch):
    base = RUN.validate_strategy_config(S4.CFG)
    assert "trade_fill_enabled" not in base and "fill_share" not in base        # 예전 설정과 같은 모양 → 저장만 해도 새 회차가 되지 않음
    assert RUN.validate_strategy_config({**S4.CFG, "trade_fill_enabled": False, "fill_share": 1}) == base
    for bad in ({"trade_fill_enabled": 1}, {"fill_share": 0}, {"fill_share": 1.5}, {"fill_share": True}):
        assert P2.err(RUN.validate_strategy_config, {**S4.CFG, **bad}).status == 400
    a, b, x = lab(share=.1), lab(on=False, name="꺼짐"), P2.mk_agent()
    x.strategy_config_json = json.dumps({"trade_fill_enabled": True})
    r = EX.create_lab_agent("lab-r", "규칙", rule_book="rule_us_lead/us")
    assert [EX.uses_trade_fill(z) for z in (a, b, x, r)] == [True, False, False, False] and [EX.is_nocode(z) for z in (a, b, x, r)] == [True, True, False, False]
    assert EX.fill_share_of(a) == Dec("0.1") and EX.fill_share_of(b) == EX.fill_share_of(r) == 1 and {k for k, v in LR.BOOK_OPTS.items() if v["trade_fill_enabled"]} == {"rule_kr_small/kr", "rule_hybrid/kr"} and all(len(v) == 2 for v in LR.BOOKS.values())
    monkeypatch.setitem(LR.BOOK_OPTS, "rule_us_lead/us", {"trade_fill_enabled": True, "fill_share": .2})
    assert EX.uses_trade_fill(r) and EX.fill_share_of(r) == Dec("0.2")


def test_external_agents_never_see_toss_data():
    x, a = P2.mk_agent(), lab()
    P2.t1(KR, 71000)
    ox = P2.place(x, "x1", qty=10)[1]["order"]["id"]
    assert EX.process_ticker(KR) == 0 and not ASKED                       # 실체결 주문이 없으면 묻지 않음
    q0 = arena_quotes.get_quote(KR, need_orderbook=True, now=CLOCK["t"])
    assert not [k for k in q0 if k.startswith("toss")]
    oa = buy(a, qty=10)
    P2.t1(KR, 71000)
    CLOCK["t"] += 10
    tr(60000, 10 ** 6)
    P2.QUOTES[KR].pop("orderbook")
    q = arena_quotes.get_quote(KR, now=CLOCK["t"])
    q["toss_book"] = {"ask1": Dec(60000), "bid1": Dec(60000), "ask1_qty": Dec(10 ** 6), "bid1_qty": Dec(10 ** 6)}
    EX.process_ticker(KR, q=q)
    assert one(oa).status == "FILLED" and one(ox).status == "PENDING" and P2.pos(x) is None and q["orderbook"] is None and "toss_trades" not in q
    assert ASKED == [KR]


# ── 체결 세기 ───────────────────────────────────────────────────────────
def test_same_trade_counts_once_and_only_strict_crosses_after_the_order():
    a = lab()
    i = buy(a)
    tr(69000, 50, ago=5)                                                  # 주문 전
    CLOCK["t"] += 10
    tr(70000, 40), tr(70100, 40)                                          # 지정가와 같음 · 위
    tr(69900, 7), tr(69900, 7)                                            # 같은 시각 · 같은 값의 서로 다른 체결 두 건
    EX.process_ticker(KR)
    o = one(i)
    assert (o.status, o.fill_qty, o.fill_price) == ("PARTIAL", 14, Dec("70000"))       # 체결가는 내 지정가
    for _ in range(3):
        go()
    assert one(i).fill_qty == 14
    EX._TRADE_AT.clear(), EX._LIMIT_BASE_VOL.clear(), EX._S2.clear(), db.session.remove()              # 재시작
    a = M.ArenaAgent.query.get(1)
    last = M.LabOrderFillState.query.get(i)
    assert len(json.loads(last.last_ts_seen_json)) == 4
    tr(69900, 3, at=last.last_trade_ts)                                   # 같은 초에 늦게 보인 체결은 셈
    go()
    assert one(i).fill_qty == 17
    tr(69900, 500)
    go()
    o = one(i)
    assert (o.status, o.fill_qty, o.reserved_amount) == ("FILLED", 100, 0) and P2.pos(a).qty == 100 and P2.wallet(a).reserved_krw == 0
    assert o.quote_source == "toss_trades" and arena_quotes.last_price(KR) == Dec(69900)      # 평가는 실제 체결가로


def test_fraction_carries_over_restart_until_one_share():
    a = lab(share=.1)
    i = buy(a, qty=3)
    CLOCK["t"] += 10
    tr(69900, 6)
    EX.process_ticker(KR)
    assert one(i).status == "PENDING" and M.LabOrderFillState.query.get(i).acc_frac_qty == Dec("0.6")
    db.session.remove(), EX._TRADE_AT.clear()
    CLOCK["t"] += 10
    tr(69900, 5)
    EX.process_ticker(KR)
    assert (one(i).status, one(i).fill_qty) == ("PARTIAL", 1) and M.LabOrderFillState.query.get(i).acc_frac_qty == Dec("0.1")


def test_real_fill_comes_before_the_tier1_book_and_works_without_a_price():
    a, b = lab(), lab(on=False, name="예전")
    i, z = buy(a), P2.place(b, "b1", qty=100)[1]["order"]
    assert z["status"] == "FILLED"                                        # 꺼진 계좌는 예전처럼 호가로 바로
    go(), go()
    assert one(i).status == "PENDING"                                     # 호가가 충분해도 체결이 없으면 대기
    P2.QUOTES.clear()
    CLOCK["t"] += 10
    tr(69000, 30)
    EX.process_ticker(KR)
    assert (one(i).status, one(i).fill_qty) == ("PARTIAL", 30)


def test_custom_bot_pending_limit_has_no_price_improvement():
    x, b = P2.mk_agent(), lab(on=False)
    P2.t1(KR, 71000)
    ids = [P2.place(z, "k", qty=10)[1]["order"]["id"] for z in (x, b)]
    P2.t1(KR, 69500)
    go()
    assert [one(i).fill_price for i in ids] == [Dec(69500), Dec(70000)]


def test_new_session_waits_and_ignores_the_previous_session():
    a = lab(market="US")
    CLOCK["t"] = S4.et(9, 29)
    P2.t1(US, 100)
    P2.BARS[US] = (100, 50_000_000)
    i = P2.place(a, "u1", ticker=US, qty=10, limit_price="100")[1]["order"]["id"]
    tr(99, 100, t=US, at=S4.et(9, 29, s=30))                              # 장전 체결
    tr(99, 100, t=US, at=S4.et(9, 30))                                    # 개장 단일가
    CLOCK["t"] = S4.et(9, 31)
    tr(99, 1, t=US, at=S4.et(9, 30, s=40))
    assert go(0, US) == 0 and one(i).status == "PENDING"                  # 세션이 바뀐 뒤 90초는 판정을 쉼
    CLOCK["t"] = S4.et(9, 32)
    assert go(0, US) == 1 and one(i).fill_qty == 1                        # 쉰 동안 난 체결은 그 뒤에 셈
    tr(99, 4, t=US, at=S4.et(9, 32, s=5))
    go(10, US)
    assert one(i).fill_qty == 5


def test_minute_volume_when_trades_are_missing():
    a = lab()
    i = buy(a, qty=1000)
    t0 = CLOCK["t"]                                                       # 10:00:00
    TR[KR] = None
    bar = lambda k, hi, lo, v: {"timestamp": t0 + 60 * k, "high": hi, "low": lo, "close": lo, "volume": v}
    BARS1[KR] = [bar(0, 69000, 69000, 500), bar(1, 69900, 69800, 100), bar(2, 70100, 69900, 100), bar(3, 69000, 69000, 100)]
    CLOCK["t"] = t0 + 130
    EX.process_ticker(KR)
    o = one(i)
    assert o.fill_qty == 100 + 50 and o.quote_source == "toss_minutes"    # 주문 전 봉 · 안 끝난 봉 제외, 걸친 봉은 관통한 폭만큼
    go()
    assert one(i).fill_qty == 150
    TR[KR] = [{"price": 69000, "volume": 5, "timestamp": t0 + 100}, {"price": 69000, "volume": 7, "timestamp": t0 + 125}]
    go()
    assert one(i).fill_qty == 157                                         # 체결이 다시 오면 이미 센 분은 건너뜀


def test_calls_are_capped_and_rotated():
    a, names = lab(), [f"00000{i}.KS" for i in range(9)] + ["000010.KS"]
    for i, t in enumerate(names):
        CLOCK["t"] += 61 if i % 5 == 0 else 0
        P2.t1(t, 70000)
        P2.place(a, f"k{i}", ticker=t, qty=1)
    CLOCK["t"] += 10
    EX.backup_check()
    assert len(ASKED) == EX.TRADE_TICKERS_MAX
    EX.backup_check(), EX.process_ticker(names[0])
    CLOCK["t"] += 10
    EX.backup_check()
    assert set(ASKED) == set(names)                                       # 못 물어본 종목이 다음 바퀴에 먼저
    ASKED.clear()
    CLOCK["t"] += 10
    import time
    toss_api._PX_CALLS.extend([time.time()] * toss_api.TRADES_MAX_RPS)
    EX.backup_check()
    assert not ASKED                                                      # 현재가 호출이 몰리면 양보


# ── 취소 · 만료 · 초기화 · 분할 ─────────────────────────────────────────
@pytest.mark.parametrize("how", ["cancel", "expire", "reset", "split"])
def test_closing_a_partial_order_keeps_the_fill_and_frees_every_won(how):
    a = lab()
    i, j = buy(a, qty=97, limit_price="69900"), None
    CLOCK["t"] += 200
    P2.t1(KR, 70000)
    j = P2.place(a, "b2", qty=5, limit_price="60000")[1]["order"]["id"]
    CLOCK["t"] += 10
    tr(69000, 31)
    EX.process_ticker(KR)
    w, o = P2.wallet(a), one(i)
    cost = 31 * 69900 + EX.krw(Dec(31 * 69900) * Dec("0.00015"))
    assert (o.status, o.fill_qty) == ("PARTIAL", 31) and w.krw_cash == 10 ** 8 - cost and w.reserved_krw == o.reserved_amount + one(j).reserved_amount
    assert abs(int(o.reserved_amount) - 66 * 69900 * 1.00015) <= 2
    if how == "cancel":
        EX.cancel_order(a, i), EX.cancel_order(a, j)
    elif how == "expire":
        CLOCK["t"] = S4.kst(15, 31)
        EX.process_ticker(KR)
    elif how == "reset":
        EX.reset_lab_agent(a)
    else:
        splits.apply_arena(KR, EX._utc_naive(CLOCK["t"]) + timedelta(seconds=1), P2.date(2026, 12, 15), 2.0)
        db.session.commit()
    o, z = one(i), one(j)
    assert (o.status, o.fill_qty, o.reject_reason) == ("FILLED", 31, "partial_expired" if how == "expire" else "partial_cancelled")
    assert (z.status, z.reject_reason) == {"cancel": ("CANCELLED", "user_cancel"), "expire": ("EXPIRED", "day_expired"), "reset": ("CANCELLED", "lab_reset"), "split": ("CANCELLED", "stock_split")}[how]
    w = P2.wallet(a)
    assert w.reserved_krw == 0 and w.reserved_usd == 0 and o.reserved_amount == z.reserved_amount == 0
    if how == "reset":
        assert w.krw_cash == 10 ** 8 and P2.pos(a) is None
    else:
        assert w.krw_cash == 10 ** 8 - cost and P2.pos(a).qty == (62 if how == "split" else 31)


def test_partial_orders_show_as_open_and_add_up_in_dollars():
    a = lab(market="US")
    CLOCK["t"] = P2.US_OPEN
    P2.t1(US, 100)
    P2.BARS[US] = (100, 50_000_000)
    i = P2.place(a, "u1", ticker=US, qty=7, limit_price="100.01")[1]["order"]["id"]
    for k in (2, 3, 1):
        CLOCK["t"] += 10
        tr(99, k, t=US)
        EX.process_ticker(US)
    o, w = one(i), P2.wallet(a)
    assert o.status == "PARTIAL" and o.fill_qty == 6 and w.reserved_usd == o.reserved_amount > 0 and US in EX.active_tickers()
    assert [z["id"] for z in arena_api.account_payload(a, CLOCK["t"])["pending_orders"]] == [i] and US in splits.held_tickers("US")
    assert EX.watchlist_items()[0]["limit_prices"] == ["100.0100"] and o.fx_rate == Dec(1300)
    CLOCK["t"] += 10
    tr(99, 1, t=US)
    EX.process_ticker(US)
    o, w, p = one(i), P2.wallet(a), P2.pos(a, US)
    assert o.status == "FILLED" and w.reserved_usd == 0 and w.usd_cash >= 0 and p.qty == 7 and p.avg_price == o.fill_price == Dec("100.01")
    assert abs(o.fee_krw - 7 * 100.01 * .0005 * 1300) <= 4


# ── 자동 청산 ───────────────────────────────────────────────────────────
def test_stop_cancels_the_rest_of_the_buy_and_sells_by_real_trades():
    a = lab()
    i = buy(a, stop_loss_price="66000")
    CLOCK["t"] += 10
    tr(69000, 30)
    EX.process_ticker(KR)
    stop_out(a)
    b, (o,) = one(i), autos()
    assert (b.status, b.fill_qty, b.reject_reason) == ("FILLED", 30, "partial_cancelled") and P2.wallet(a).reserved_krw == 0
    assert (o.status, o.expires_at, o.req_qty, o.reserved_amount, o.stop_price, o.order_type) == ("PENDING", None, 30, 30, Dec(66000), "MARKET")
    assert P2.pos(a).reserved_qty == 30 and not EX.agent_lock(a.id).locked()
    CLOCK["t"] += 10
    tr(65500, 10), tr(67000, 5)                                           # 기준가 위의 체결도 세되 값은 기준가까지만
    EX.process_ticker(KR)
    o, = autos()
    assert (o.status, o.fill_qty, P2.pos(a).qty, P2.pos(a).reserved_qty) == ("PARTIAL", 15, 15, 15) and o.fill_price == EX.d4(Dec(65500 * 10 + 66000 * 5) / 15)
    CLOCK["t"] += 10
    tr(64000, 100)
    EX.process_ticker(KR)
    o, = autos()
    assert (o.status, o.fill_qty, o.reject_reason) == ("FILLED", 30, "STOP_LOSS") and P2.pos(a) is None and one(i).fill_qty == 30
    w = P2.wallet(a)
    assert w.krw_cash == 10 ** 8 + o.realized_pnl_krw and o.tax_krw > 0
    assert M.ArenaJournal.query.filter_by(journal_type="AUTO_EXIT").count() == 1


def test_runner_neither_cancels_nor_doubles_a_pending_auto_exit():
    a = lab(market="KR", watchlist__manual_tickers=[KR], exit__force_close_eod=True, exit__max_hold_days=None)
    own(a, stop_loss_price=66000)
    CLOCK["t"] = S4.kst(15, 12)                                           # 마감 20분 전 = 당일 청산 시간
    stop_out(a)
    assert len(autos()) == 1
    S4.PX[KR] = 65000
    for _ in range(6):                                                    # 90초를 훌쩍 넘김
        CLOCK["t"] += 30
        RUN.tick()
        P2.t1(KR, 65000)
        EX.process_ticker(KR)
    (o,), L = autos(), S4.orders(side="SELL")
    assert o.status == "PENDING" and [z.id for z in L] == [o.id] and P2.pos(a).reserved_qty == 100


def test_auto_exit_without_any_trade_is_finished_at_the_next_open():
    a = lab()
    own(a, stop_loss_price=66000)
    stop_out(a)
    CLOCK["t"] += 10
    tr(65000, 40)
    EX.process_ticker(KR)
    P2.NXT[KR] = P2._nxt()
    CLOCK["t"] = S4.kst(15, 45)
    assert EX.process_ticker(KR) == 0 and autos()[0].fill_qty == 40
    CLOCK["t"] = S4.kst(9, 0, 16) + 5
    P2.t1(KR, 64000)
    EX.process_ticker(KR)
    o, = autos()
    assert (o.status, o.fill_qty) == ("FILLED", 100) and P2.pos(a) is None and o.fill_price == EX.d4(Dec(65000 * 40 + 63800 * 60) / 100)       # 64,000 − 슬리피지


def test_auto_exit_uses_minute_volume_when_trades_fail():
    a = lab()
    own(a, take_profit_price=72000)
    P2.t1(KR, 72500)
    go()
    o, = autos()
    assert (o.reject_reason, o.stop_price) == ("TAKE_PROFIT", Dec(72000))
    TR[KR] = None
    BARS1[KR] = [{"timestamp": CLOCK["t"] + 70, "high": 73000, "low": 71000, "close": 71500, "volume": 60}]
    CLOCK["t"] += 80
    EX.process_ticker(KR)
    o, = autos()
    assert (o.status, o.fill_qty, o.fill_price) == ("PARTIAL", 60, Dec(71500))


def test_accounts_without_the_flag_still_exit_at_once():
    a = lab(on=False)
    own(a, stop_loss_price=66000)
    stop_out(a)
    o, = autos()
    assert o.status == "FILLED" and P2.pos(a) is None and not ASKED and M.LabOrderFillState.query.count() == 0


def test_partial_sell_is_cancelled_after_90_seconds_and_repriced():
    a = lab(market="US", exit__max_hold_days=None, exit__force_close_eod=True)
    CLOCK["t"] = S4.et(15, 45)
    own(a, avg="100", t=US)
    S4.px(US, 100)
    S4.tick()
    o, = S4.orders(side="SELL")
    assert (o.status, o.limit_price) == ("PENDING", Dec("99.70"))
    CLOCK["t"] += 10
    tr(99.8, 40, t=US)
    EX.process_ticker(US)
    assert (one(o.id).status, one(o.id).fill_qty, one(o.id).fill_price, S4.held(a).reserved_qty) == ("PARTIAL", 40, Dec("99.70"), 60)
    S4.tick(60)
    assert len(S4.orders(side="SELL")) == 1
    S4.tick(30)
    x, y = S4.orders(side="SELL")
    assert (x.status, x.fill_qty, x.reject_reason) == ("FILLED", 40, "partial_cancelled")
    assert (y.status, y.req_qty, y.limit_price, S4.held(a).reserved_qty) == ("PENDING", 60, Dec("99.40"), 60)


# ── C 등급 장외 ─────────────────────────────────────────────────────────
def thin(t=US):
    db.session.add(M.ArenaLiquidityCache(ticker=t, market="US", is_eligible=True, grade="C", avg_turnover_20d=100_000.0, updated_at=EX._utc_naive(CLOCK["t"])))
    db.session.commit()


def s1(px, sec=10):
    """1티어가 아닌 종목의 토스 확인가"""
    CLOCK["t"] += sec
    P2.QUOTES[US] = {"tier": 2, "status": "stale", "confirmed_price": None, "stale_duration_sec": 0, "s3_fallback_required": True, "s3_reasons": ["not_eligible"]}
    arena_quotes._S1.pop(US, None)
    P2.TOSS[US] = {"price": px, "timestamp": CLOCK["t"] - 1}
    return EX.process_ticker(US)


@pytest.mark.parametrize("exit_px,kind", [(89, "STOP_LOSS_S1"), (112, "TAKE_PROFIT_S1")])
def test_grade_c_extended_goes_all_the_way(monkeypatch, exit_px, kind):
    monkeypatch.delenv("ARENA_US_S1_AUTO_EXIT", raising=False)
    kw = dict(sessions=["pre", "after"], watchlist__min_avg_turnover_20d=0, exit__stop_loss_pct=10, exit__take_profit_pct=10)
    a, b = lab(**kw), lab(on=False, name="예전", **kw)
    CLOCK["t"] = S4.et(17)
    thin()
    s1(99, 0)
    S4.PX[US] = 99
    S4.tick()
    o, = S4.orders(side="BUY")
    assert o.agent_id == a.id and o.session == "extended" and "장외는 A등급만" in S4.item(b)["reason"]
    assert o.req_qty * o.limit_price > 100_000 * Dec("0.01")              # 거래대금 한도(장외 0.1%)에 묶이지 않음
    CLOCK["t"] += 10
    tr(95, 10 ** 5, t=US)
    EX.process_ticker(US)
    assert one(o.id).status == "FILLED" and S4.held(a).qty == o.req_qty
    for _ in range(2):
        s1(exit_px)
    x, = autos()
    assert (x.reject_reason, x.status) == (kind, "PENDING")
    tr(exit_px, 10 ** 5, t=US, ago=-9)
    s1(exit_px)
    x, = autos()
    assert x.status == "FILLED" and x.fill_price == min(x.stop_price, exit_px) and S4.held(a) is None


def test_grade_c_limits_stay_for_everyone_else():
    a, b, x = lab(), lab(on=False, name="예전"), P2.mk_agent()
    CLOCK["t"] = S4.et(17)
    thin()
    s1(99, 0)
    o = dict(ticker=US, qty=1, limit_price="99")
    assert P2.err(P2.place, a, "c0", ticker=US, qty=1, order_type="MARKET", limit_price=None).code == "grade_c_market"
    assert [P2.err(P2.place, z, "c1", **o).code for z in (b, x)] == ["grade_c_extended"] * 2 and P2.place(a, "c1", **o)[0] == 202
    CLOCK["t"] = S4.et(11, 0, 16)
    s1(99, 0)
    big = dict(ticker=US, qty=20, limit_price="99")                       # 거래대금 1% = $1,000
    assert [P2.err(P2.place, z, "c3", **big).code for z in (b, x)] == ["order_too_large"] * 2 and P2.place(a, "c3", **big)[0] == 202
    inst = {"avg_turnover_20d": 100_000.0}
    assert LR.fit_qty(a, "US", inst, "regular", Dec(99), CLOCK["t"], Dec("0.2"))[0] > 100 > 10 >= LR.fit_qty(b, "US", inst, "regular", Dec(99), CLOCK["t"], Dec("0.2"))[0]


# ── 규칙 봇의 할 일 · 토스 응답 ─────────────────────────────────────────
def test_rule_job_waits_for_partial_and_resells_the_rest(monkeypatch):
    from types import SimpleNamespace as N
    saved = []
    monkeypatch.setattr(LR, "_save", lambda j, now, **kw: saved.append(kw))
    a = lab()
    o = M.ArenaOrder(agent_id=a.id, idempotency_key="k", request_hash="h", ticker=KR, market="KR", side="SELL", order_type="LIMIT", status="PARTIAL", req_qty=10, fill_qty=4, fill_price=1)
    db.session.add(o)
    db.session.commit()
    LR._settle(N(order_id=o.id, side="SELL", attempt=1), 0)
    assert not saved
    o.status = "FILLED"
    db.session.commit()
    LR._settle(N(order_id=o.id, side="SELL", attempt=1), 0)
    LR._settle(N(order_id=o.id, side="BUY", attempt=1), 0)
    assert saved[0]["attempt"] == 2 and saved[0]["order_id"] is None and saved[1]["status"] == "filled"


def test_toss_trades_parsing(monkeypatch):
    body = {}

    class R:
        raise_for_status = staticmethod(lambda: None)
        json = staticmethod(lambda: body["v"])
    monkeypatch.setenv("TOSS_CLIENT_ID", "x"), monkeypatch.setenv("TOSS_CLIENT_SECRET", "y")
    monkeypatch.setattr(toss_api, "_get_token", lambda timeout=None: "t")
    monkeypatch.setattr(toss_api, "_req", lambda *a, **k: R)
    z = {"price": "70000", "volume": "3", "timestamp": "2026-12-15T10:00:00+09:00"}
    body["v"] = {"result": [z]}                                           # 공식 문서(openapi.json 1.2.32)의 모양
    assert toss_api.get_trades(KR) == [{"price": 70000.0, "volume": 3.0, "timestamp": z["timestamp"]}]
    for v, want in (({"result": []}, []), ({"result": [{"모름": 1}]}, None)):
        body["v"] = v
        assert toss_api.get_trades(KR) == want                            # 모르는 모양이면 None → 1분봉으로 대신함
    body["v"] = {"result": {"candles": [{"timestamp": z["timestamp"], "highPrice": "2", "lowPrice": "1", "closePrice": "1", "volume": "9"}, {"timestamp": "x"}]}}
    assert toss_api.get_recent_minutes(KR) == [{"timestamp": z["timestamp"], "high": 2.0, "low": 1.0, "close": 1.0, "volume": 9.0}]
    assert toss_api.recent_price_calls(5) == 4                            # 현재가와 같은 호출 기록을 씀
