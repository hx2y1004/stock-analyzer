"""커스텀 v2.9 PR 2A — 조용한 소형주 · 혼합의 아레나 계좌: 보유 주수 맞추기(sync) · 봇별 새로 시작. 네트워크 없음, 가짜 시세 · 메모리 SQLite."""
import os
import sys
from datetime import datetime
from decimal import Decimal as Dec

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "tests")]
os.environ.setdefault("ARENA_SCHEDULER", "0")

import pytest

import bots.rule_launch as L
import bots.rule_trader as T
import market.splits as splits
import models as M
import test_arena_exchange_pr2 as P2
from services import arena_exchange as EX, lab_rules as LR, toss_api

db, CLOCK = M.db, P2.CLOCK
SMALL, MIXK, MIXU, LEAD = "rule_kr_small/kr", "rule_hybrid/kr", "rule_hybrid/us", "rule_us_lead/us"
A, B, C = "005930.KS", "000660.KS", "035420.KS"
TR, USED = {}, set()
at = lambda d, h, m=0: datetime(2026, 12, d, h, m, tzinfo=P2.KST).timestamp()


@pytest.fixture
def sync(monkeypatch):
    """12-15 전환, 새로 시작까지 마친 서버. 시세는 1주 1,000원"""
    fr = P2.fresh.__wrapped__() if hasattr(P2.fresh, "__wrapped__") else P2.fresh.__pytest_wrapped__.obj()
    next(fr)
    for d in (TR, USED, EX._TRADE_AT, EX._PEAK):
        d.clear()
    EX._TRADE_USE.update(t=0.0, sec=0.0)
    monkeypatch.delenv("LAB_RULES_ENABLED", raising=False)
    monkeypatch.setattr(toss_api, "trades_room", lambda: True)
    monkeypatch.setitem(EX.D, "toss_trades", lambda t: TR.get(t, []))
    monkeypatch.setitem(EX.D, "toss_minutes", lambda t: None)
    monkeypatch.setitem(splits.D, "arena_close", EX._close_remainder)
    monkeypatch.setitem(L._s, "rec", {"date": "2026-12-15", "done": "x"})
    monkeypatch.setitem(L.D, "AiCache", M.AiCache)
    monkeypatch.setitem(T.R.D, "db", db)
    monkeypatch.setitem(T.R.D, "SubBook", M.RuleSubBook), monkeypatch.setitem(T.R.D, "State", M.RuleState)
    monkeypatch.setattr(L, "mirror", lambda now: 0)
    LR.init({"db": db})
    CLOCK["t"] = at(15, 10)
    P2.BARS.update({t: (1000, 500_000) for t in (A, B, C)})
    for t in (A, B, C, "123450.KQ"):
        P2.NXT[t] = P2._nxt(upper_limit_price="1300", lower_limit_price="700")
    for t in (A, B, C):
        P2.t1(t, 1000)
    yield
    LR.init({})
    next(fr, None)


def book(rb=SMALL, main=None, day=None):
    """규칙이 오늘 목표를 정한 것처럼: {종목: 주수}"""
    a = LR._agents(CLOCK["t"])[rb]
    T.update(rb, a, lambda p: p.update(target=dict(main or {}), set=str(LR._today(T.SPEC[rb][1], CLOCK["t"]))))
    USED.add(rb)


def tick(n=1, sec=10):
    """아레나 순환: 체결 판정 → 규칙 봇"""
    for _ in range(n):
        CLOCK["t"] += sec
        for rb in USED:                                                  # 날이 바뀌면 그날 아침에 같은 목표를 다시 정한 것으로 봄
            T.update(rb, acct(rb), lambda p: p.update(set=str(LR._today(T.SPEC[rb][1], CLOCK["t"]))))
        for q in P2.QUOTES.values():
            q["trade_ts"] = q["recv_ts"] = CLOCK["t"] - 1
        for t in {o.ticker for o in M.ArenaOrder.query.filter(M.ArenaOrder.status.in_(EX.OPEN))}:
            EX.process_ticker(t)
        LR.tick()


def trade(t, vol, px=1000):
    TR.setdefault(t, []).append({"price": px, "volume": vol, "timestamp": CLOCK["t"] + 5})


def acct(rb=SMALL):
    return M.ArenaAgent.query.filter_by(rule_book=rb).one()


def held(rb=SMALL):
    db.session.expire_all()
    return {p.ticker: p.qty for p in M.ArenaPosition.query.filter_by(agent_id=acct(rb).id)}


def orders(rb=SMALL, **kw):
    db.session.expire_all()
    return M.ArenaOrder.query.filter_by(agent_id=acct(rb).id, **kw).order_by(M.ArenaOrder.id).all()


def own(t, qty, rb=SMALL, day=14):
    if not M.ArenaAgent.query.filter_by(rule_book=rb).count():
        LR._agents(CLOCK["t"])
    p = M.ArenaPosition(agent_id=acct(rb).id, ticker=t, market="KR", qty=qty, reserved_qty=0, avg_price=Dec(1000), avg_fx_rate=Dec(1), cost_basis_krw=1000 * qty, currency="KRW",
                        opened_at=EX._utc_naive(at(day, 10)))
    db.session.add(p)
    db.session.commit()
    return p


# ── 설정 ────────────────────────────────────────────────────────────────
def test_books_and_options():
    assert all(len(v) == 2 for v in LR.BOOKS.values()) and set(LR.BOOKS) == set(T.SPEC)
    assert {LR.BOOKS[k][0]: (LR._spec(k)[1:], LR._slots(k)) for k in LR.BOOKS} == {
        "lab-us-lead": (("US", 1e8), 10), "lab-us-day": (("US", 5e7), 5), "lab-us-earn": (("US", 5e7), 5), "lab-kr-day": (("KR", 1e8), 5),
        "lab-kr-small": (("KR", 1e8), 20), "lab-mix-kr": (("KR", 5e7), 20), "lab-mix-us": (("US", 5e7), 10)}
    assert LR.BOOK_OPTS == {k: {"trade_fill_enabled": True, "fill_share": 1.0} for k in (SMALL, MIXK)}        # 나머지는 실체결 끔


def test_accounts_are_made_once(sync):
    P2.mk_agent("someone", "실험실 실적 주도주")                          # 다른 사람이 쓰는 이름이면 번호를 붙임
    a, b = LR._agents(CLOCK["t"]), LR._agents(CLOCK["t"])
    assert set(a) == set(LR.BOOKS) and {k: v.id for k, v in a.items()} == {k: v.id for k, v in b.items()} and a[LEAD].nickname == "실험실 실적 주도주 2"
    assert {k: int(P2.wallet(v).initial_krw) for k, v in a.items()} == {k: int(T.SPEC[k][2]) for k in LR.BOOKS}
    assert all(x.agent_type == "lab" and x.owner_user_id is None and EX.uses_trade_fill(x) == (k in LR.BOOK_OPTS) for k, x in a.items())


# ── 주수 맞추기 ─────────────────────────────────────────────────────────
def test_three_days_of_buying_never_exceed_the_target(sync):
    for day, target in ((15, 100), (16, 200), (17, 300)):
        CLOCK["t"] = at(day, 9, 10)
        prev = "2026-12-14" if day == 15 else f"2026-12-{day - 1}"
        book(main={A: target}, day=day)
        for i in range(12):
            tick()
            trade(A, 37)
            assert held().get(A, 0) + sum(o.req_qty - o.fill_qty for o in orders() if o.status in EX.OPEN) <= target
        assert held() == {A: target}
        tick(40)
    assert not M.LabRuleJob.query.count() + M.LabRuleCursor.query.count() + M.RuleSubBook.query.count() + M.RuleState.query.count()
    L_ = orders()
    assert {o.order_type for o in L_} == {"LIMIT"} and L_[0].limit_price == 1003 and len({o.idempotency_key for o in L_}) == len(L_)
    assert L_[0].idempotency_key == f"lab:sync:rule_kr_small.kr:2026-12-15:{A}:buy:1" and P2.wallet(acct()).reserved_krw == 0


def test_partial_order_counts_only_what_is_left(sync):
    book(main={A: 100})
    tick()
    trade(A, 40)
    tick()
    o, = orders()
    assert (o.status, o.fill_qty, held()) == ("PARTIAL", 40, {A: 40})
    tick(10)
    assert len(orders()) == 1                                            # 남은 60주가 대기 중이라 더 내지 않음
    book(main={A: 150})                                                  # 목표가 늘면 늘어난 50주만 (같은 종목 매수 간격 180초 뒤)
    tick(6), tick(3, 30)
    assert [(x.req_qty, x.status) for x in orders()] == [(100, "PARTIAL"), (50, "PENDING")]
    trade(A, 1000)
    tick(3)
    assert held() == {A: 150} and len(orders()) == 2


def test_unfilled_order_is_repriced_until_the_close(sync):
    """값이 그대로면 두고, 바뀌면 거두고 새 값으로. 횟수 · 30분 제한 없음"""
    book(main={A: 100})
    tick(90)
    assert len(orders()) == 1
    for i, px in enumerate((1010, 1020, 1030, 1040)):
        P2.t1(A, px)
        tick(25)
        assert len(orders()) == i + 2 and orders()[-1].limit_price == EX.round_tick("KR", Dec(px) * Dec("1.003"), False, up=True)
    assert CLOCK["t"] - at(15, 10) > 1800 and [o.status for o in orders()] == ["CANCELLED"] * 4 + ["PENDING"]
    CLOCK["t"] = at(15, 15, 30)
    tick(5)
    n = len(orders())
    assert not orders(status="PENDING") and P2.wallet(acct()).reserved_krw == 0
    CLOCK["t"] = at(16, 9, 5)                                            # 다음 거래일: 남은 차이로 저절로 이어짐
    tick(2)
    assert len(orders()) == n + 1 and orders()[-1].req_qty == 100 and ":2026-12-16:" in orders()[-1].idempotency_key


def test_partial_sell_only_the_difference_and_carries_over(sync):
    own(A, 100)
    book(main={A: 70})
    tick(2)
    o, = orders()
    assert (o.side, o.req_qty, o.limit_price) == ("SELL", 30, 997)
    trade(A, 12)
    tick(3)
    assert held() == {A: 88} and P2.pos(acct(), A).reserved_qty == 18
    CLOCK["t"] = at(15, 15, 31)
    tick(2)
    assert not [x for x in orders() if x.status in EX.OPEN] and P2.pos(acct(), A).reserved_qty == 0
    CLOCK["t"] = at(16, 9, 5)
    tick(2)
    assert (orders()[-1].side, orders()[-1].req_qty) == ("SELL", 18)
    trade(A, 500)
    tick(3)
    assert held() == {A: 70} and len(orders()) == 2


def test_sells_go_first_and_buys_fit_the_cash(sync):
    own(B, 50)
    P2.wallet(acct()).krw_cash = 30_500
    book(main={A: 100})
    tick()
    L_ = orders()
    assert [(o.ticker, o.side, o.req_qty) for o in L_] == [(B, "SELL", 50), (A, "BUY", 30)]
    trade(B, 100), trade(A, 100)
    tick(2)
    tick(20)                                                             # 판 돈이 들어오면 나머지를 이어서
    trade(A, 1000)
    tick(3)
    assert held() == {A: 79} and 0 <= int(P2.wallet(acct()).krw_cash) < 2000


def test_target_that_shrinks_cancels_the_open_buy(sync):
    book(main={A: 100})
    tick()
    trade(A, 40)
    tick()
    book(main={A: 10})
    tick(2)
    assert [(o.side, o.req_qty, o.status) for o in orders()] == [("BUY", 100, "FILLED"), ("SELL", 30, "PENDING")] and P2.wallet(acct()).reserved_krw == 0


def test_nothing_is_sent_outside_regular_hours_or_without_a_ledger(sync):
    own(A, 10)
    tick(3)
    assert not orders()                                                  # 장부가 없으면 팔지도 않음
    book(main={B: 10})
    for h, m in ((8, 30), (15, 45), (19, 0), (3, 0)):
        CLOCK["t"] = at(15, h, m)
        tick(3)
    CLOCK["t"] = at(19, 10)                                              # 토요일
    tick(3)
    assert not orders()


def test_nxt_order_does_not_stay_after_the_close(sync):
    """넥스트레이드 종목의 주문은 20:00 까지 살아 있으므로 정규장이 끝나면 직접 거둠"""
    P2.NXT[A] = P2._nxt(is_nxt_listed=True, upper_limit_price="1300", lower_limit_price="700")
    book(main={A: 100})
    tick()
    o, = orders()
    assert EX._epoch(o.expires_at) == at(15, 20)
    CLOCK["t"] = at(15, 15, 45)
    trade(A, 10 ** 6)
    LR.tick()
    tick(12)
    assert [(x.status, x.fill_qty) for x in orders()] == [("CANCELLED", 0)] and P2.wallet(acct()).reserved_krw == 0


def test_refusals_wait_and_one_bad_stock_does_not_block(sync, monkeypatch):
    real, calls = EX.place_order, []

    def place(a, body, **k):
        calls.append((CLOCK["t"], body["ticker"]))
        if body["ticker"] == A:
            raise EX.ArenaError(400, "managed_stock", "관리종목")
        if body["ticker"] == B and len([1 for _, t in calls if t == B]) == 1:
            raise EX.ArenaError(429, "cooldown", "3분", retry_after=77)
        return real(a, body, **k)
    monkeypatch.setattr(EX, "place_order", place)
    P2.QUOTES.pop(C)                                                     # C 는 시세 없음
    book(main={C: 5, A: 5, B: 5})
    tick(30)
    assert [t for _, t in calls].count(A) == 1 and [t for _, t in calls].count(B) == 2 and calls[-1][0] - next(x for x, t in calls if t == B) >= 77
    assert [o.ticker for o in orders()] == [B]


def test_shared_send_limit_and_turns(sync, monkeypatch):
    n = []
    real = EX.place_order
    monkeypatch.setattr(EX, "place_order", lambda a, *x, **k: n.append((CLOCK["t"], a.rule_book)) or real(a, *x, **k))
    for rb in (SMALL, MIXK):
        book(rb, {A: 5, B: 5, C: 5})
    tick(4)
    assert max(sum(t == x for t, _ in n) for x, _ in n) <= LR.MAX_SEND and {r for _, r in n[:4]} == {SMALL, MIXK}
    assert len(n) == 6


# ── 미국 장부 (실적 주도주 · 혼합 미국) ─────────────────────────────────────
US = [LEAD, MIXU]
TEN = [x * 3 for x in "ABCDEFGHIJ"]
ny = lambda d, h, m=0: datetime(2026, 12, d, h, m, tzinfo=P2.ET).timestamp()


@pytest.fixture
def us(sync):
    """미국 정규장 10:00. 1주 100달러, 하루 거래대금 5억 달러"""
    CLOCK["t"] = ny(15, 9, 40)
    P2.BARS.update({t: (100, 5_000_000) for t in TEN})
    for t in TEN:
        P2.t1(t, 100)


def quiet(t, px=100):
    """시세는 오지만 지정가가 체결되지 않는 종목"""
    P2.QUOTES[t] = {"tier": 2, "status": "stale", "confirmed_price": None, "polled": {"price": str(px), "ts": CLOCK["t"] + 500_000}}


def own_us(rb, t, qty, opened):
    LR._agents(CLOCK["t"])
    p = M.ArenaPosition(agent_id=acct(rb).id, ticker=t, market="US", qty=qty, reserved_qty=0, avg_price=Dec(100), avg_fx_rate=Dec(1300), cost_basis_krw=130_000 * qty, currency="USD", opened_at=EX._utc_naive(opened))
    db.session.add(p)
    db.session.commit()
    return p


@pytest.mark.parametrize("rb", US)
def test_us_seven_filled_three_carried_to_the_next_day(us, rb):
    n = 60 if rb == LEAD else 30
    want, late = dict.fromkeys(TEN, n), TEN[7:]
    book(rb, want)
    for t in late:
        quiet(t)
    tick(30)
    assert held(rb) == dict.fromkeys(TEN[:7], n) and not EX.uses_trade_fill(acct(rb))
    for i in range(30):                                                  # 값이 바뀔 때마다 새 값으로, 두 번 · 6분 · 30분을 넘겨서도 계속
        for t in late:
            quiet(t, 101 + i)
        tick(10, 60)
    tries = {t: orders(rb, ticker=t) for t in late}
    assert CLOCK["t"] - ny(15, 9, 40) > 5 * 3600 and all(len(v) > 10 and v[-1].status == "PENDING" and {o.req_qty for o in v} == {n} for v in tries.values())
    assert all(len(orders(rb, ticker=t)) == 1 for t in TEN[:7])
    CLOCK["t"] = ny(15, 16, 1)                                           # 정규장이 끝나면 거두고, 애프터 · 주간거래 · 프리마켓에는 내지 않음
    tick(2)
    k = len(orders(rb))
    for d, h in ((15, 17), (15, 21), (16, 5), (16, 9)):
        CLOCK["t"] = ny(d, h)
        tick(3)
    w = P2.wallet(acct(rb))
    assert len(orders(rb)) == k and not [o for o in orders(rb) if o.status in EX.OPEN] and w.reserved_usd == w.reserved_krw == 0
    for t in late:
        P2.t1(t, 100)
    book(rb, {**want, late[0]: 0}, day=15)                               # 장부가 그새 뺀 종목은 사지 않음
    CLOCK["t"] = ny(16, 9, 30)
    tick(12)
    assert held(rb) == dict.fromkeys(TEN[:7] + late[1:], n)
    new = orders(rb)[k:]
    assert {(o.ticker, o.req_qty, o.status) for o in new} == {(t, n, "FILLED") for t in late[1:]} and all(":2026-12-16:" in o.idempotency_key and o.order_type == "LIMIT" for o in new)
    assert not M.LabRuleJob.query.count() + M.LabRuleCursor.query.count() + M.RuleSubBook.query.count() + M.RuleState.query.count()


def test_us_turnover_limit_is_split_into_orders(us):
    P2.BARS["AAA"] = (100, 50_000)                                       # 하루 500만 달러 → 한 번에 5만 달러 (100.3달러 × 498주)
    book(LEAD, {"AAA": 600})
    tick(30)
    assert [o.req_qty for o in orders(LEAD)] == [498, 102] and held(LEAD) == {"AAA": 600}


def test_us_cash_covers_both_currencies(us):
    LR._agents(CLOCK["t"])
    w = P2.wallet(acct(LEAD))
    w.krw_cash, w.usd_cash = 1_300_000, Dec(1000)
    own_us(LEAD, "BBB", 10, ny(14, 10))
    book(LEAD, {"AAA": 40})
    tick(40)
    w = P2.wallet(acct(LEAD))
    assert held(LEAD) == {"AAA": 29} and orders(LEAD)[0].side == "SELL" and 0 <= w.krw_cash and 0 <= w.usd_cash and not [o for o in orders(LEAD) if o.status in EX.OPEN]




# ── 주문 값 · 일지 · 바깥 연결 ───────────────────────────────────────────
def test_limit_stays_inside_daily_price_limits(sync):
    j, inst = type("J", (), dict(ticker=A, market="KR", side="BUY"))(), EX.instrument(A, "KR", CLOCK["t"])
    assert LR._limit(j, Dec(1300), inst, CLOCK["t"]) == 1300
    j.side = "SELL"
    assert LR._limit(j, Dec(700), inst, CLOCK["t"]) == 700


def test_journal_always_passes(monkeypatch):
    for name in ("", "A", "가" * 300):
        monkeypatch.setitem(P2.NAMES, "AAA", name)
        for rb in LR.BOOKS:
            for side in ("BUY", "SELL"):
                x = LR._sync_journal(rb, "AAA", side, 3, 1200, CLOCK["t"])
                assert EX.validate_journal(x) == x and "rule_" not in str(x)
    assert all(lo <= len(LR._fit("x", k)) <= hi for k, (lo, hi) in EX.JOURNAL_LIMITS.items())


def test_scheduler_survives_a_broken_hook(sync, monkeypatch):
    calls = []
    monkeypatch.setitem(EX.D, "after_tick", lambda: calls.append(1) or 1 / 0)
    EX.scheduler_tick()
    assert calls == [1]


def test_one_broken_account_does_not_stop_the_others(sync, monkeypatch):
    real = T.goals
    monkeypatch.setattr(T, "goals", lambda rb, *a: 1 / 0 if rb == SMALL else real(rb, *a))
    for rb in (SMALL, MIXK):
        book(rb, {A: 5})
    tick(8)
    assert not orders(SMALL) and [o.req_qty for o in orders(MIXK)] == [5]


def test_app_wires_the_hook_and_keeps_the_old_tables():
    import app
    from sqlalchemy import inspect
    assert app.arena_exchange.D["after_tick"] is app._arena_after_tick
    with app.app.app_context():
        assert {"lab_rule_cursors", "lab_rule_jobs", "lab_rule_daily_diffs", "rule_state", "rule_sub_book", "rule_slippage_log"} <= set(inspect(app.db.engine).get_table_names())
