"""커스텀 v2.9 PR 2A — 조용한 소형주 · 혼합의 아레나 계좌: 보유 주수 맞추기(sync) · 봇별 새로 시작. 네트워크 없음, 가짜 시세 · 메모리 SQLite."""
import json
import os
import sys
from datetime import date, datetime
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
import test_lab_restart_lead as RL
from services import arena_exchange as EX, arena_quotes, lab_api, lab_rules as LR, toss_api
from test_rule_data_phase2 import env  # noqa: F401
from test_rule_trader_phase3 import et, flow, go, kst  # noqa: F401

db, CLOCK = M.db, P2.CLOCK
SMALL, MIXK, MIXU, LEAD = "rule_kr_small/kr", "rule_hybrid/kr", "rule_hybrid/us", "rule_us_lead/us"
A, B, C = "005930.KS", "000660.KS", "035420.KS"
TR = {}
at = lambda d, h, m=0: datetime(2026, 12, d, h, m, tzinfo=P2.KST).timestamp()


@pytest.fixture
def sync(monkeypatch):
    """12-15 전환, 새로 시작까지 마친 서버. 시세는 1주 1,000원"""
    fr = P2.fresh.__wrapped__() if hasattr(P2.fresh, "__wrapped__") else P2.fresh.__pytest_wrapped__.obj()
    next(fr)
    for d in (TR, EX._TRADE_AT, EX._PEAK):
        d.clear()
    EX._TRADE_USE.update(t=0.0, sec=0.0)
    monkeypatch.delenv("LAB_RULES_ENABLED", raising=False)
    monkeypatch.setattr(toss_api, "trades_room", lambda: True)
    monkeypatch.setitem(EX.D, "toss_trades", lambda t: TR.get(t, []))
    monkeypatch.setitem(EX.D, "toss_minutes", lambda t: None)
    monkeypatch.setitem(splits.D, "arena_close", EX._close_remainder)
    monkeypatch.setattr(T, "RULE_LAUNCH_DATE", "2026-12-15")
    monkeypatch.setitem(L._s, "rec", {"const": "2026-12-15", "date": "2026-12-15", "done": "x"})
    monkeypatch.setattr(L, "restarted", lambda k: True)
    monkeypatch.setitem(T.R.D, "State", M.RuleState)
    LR.init({"db": db, "State": M.RuleState, "SubBook": M.RuleSubBook, "Cursor": M.LabRuleCursor, "Job": M.LabRuleJob, "DailyDiff": M.LabRuleDailyDiff})
    monkeypatch.setitem(lab_api.D, "DailyDiff", M.LabRuleDailyDiff)
    CLOCK["t"] = at(15, 10)
    P2.BARS.update({t: (1000, 500_000) for t in (A, B, C)})
    for t in (A, B, C, "123450.KQ"):
        P2.NXT[t] = P2._nxt(upper_limit_price="1300", lower_limit_price="700")
    for t in (A, B, C):
        P2.t1(t, 1000)
    yield
    LR.init({})
    next(fr, None)


def book(rb=SMALL, main=None, day=15, **extra):
    """장부가 저장을 마친 것처럼: {종목: 주수}"""
    bot, sub = rb.split("/")
    r = M.RuleSubBook.query.filter_by(bot_key=bot, sub_key=sub).first()
    if r is None:
        r = M.RuleSubBook(bot_key=bot, sub_key=sub, cash_krw=1e8)
        db.session.add(r)
    r.holdings_json = json.dumps({"main": {t: [q, 1000., 0] for t, q in (main or {}).items()}, "dips": {}, "extra": {"as_of": f"2026-12-{day}", **extra}})
    r.updated_at = datetime(2026, 12, day, 0, book.n // 60, book.n % 60)
    book.n += 1
    db.session.commit()


book.n = 0


def state(rb, check, day, fills=(), **kw):
    bot, sub = rb.split("/")
    db.session.add(M.RuleState(bot_key=bot, check_date=check, orders_json=json.dumps({sub: {"for": day, "status": "wait", "eq": 1e8, "cash": 1e8, "fills": [list(f) for f in fills], **kw}}, ensure_ascii=False)))
    db.session.commit()


def tick(n=1, sec=10):
    """아레나 순환: 체결 판정 → 규칙 봇"""
    for _ in range(n):
        CLOCK["t"] += sec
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
    assert all(len(v) == 2 for v in LR.BOOKS.values()) and [LR.BOOKS[k][0] for k in (SMALL, MIXK, MIXU)] == ["lab-kr-small", "lab-mix-kr", "lab-mix-us"]
    assert [LR._spec(k)[1:] for k in (SMALL, MIXK, MIXU)] == [("KR", 1e8), ("KR", 5e7), ("US", 5e7)]
    assert {k for k in LR.BOOKS if LR.is_sync(k)} == {LEAD, SMALL, MIXK, MIXU}
    assert LR.BOOK_OPTS[MIXU] == LR.BOOK_OPTS[LEAD] == {"mode": "sync", "trade_fill_enabled": False, "fill_share": 1.0}
    assert LR.BOOK_OPTS[SMALL] == LR.BOOK_OPTS[MIXK] == {"mode": "sync", "trade_fill_enabled": True, "fill_share": 1.0}
    assert set(LR.BOOKS) - set(LR.BOOK_OPTS) == {"rule_us_intraday/day", "rule_us_intraday/earn", "rule_kr_intraday/day"}      # 장중 매매는 체결 따라 하기 그대로


def test_accounts_wait_for_the_restart(sync, monkeypatch):
    monkeypatch.setattr(L, "restarted", lambda k: k == "rule_us_lead")
    book(main={A: 100})
    tick(3)
    assert {a.rule_book for a in M.ArenaAgent.query} == set(list(LR.BOOKS)[:4]) and not M.ArenaOrder.query.count()
    monkeypatch.setattr(L, "restarted", lambda k: True)
    tick()
    a = [acct(k) for k in (SMALL, MIXK, MIXU)]
    assert [EX.uses_trade_fill(x) for x in a] == [True, True, False] and [int(P2.wallet(x).initial_krw) for x in a] == [100_000_000, 50_000_000, 50_000_000]


# ── 주수 맞추기 ─────────────────────────────────────────────────────────
def test_three_days_of_buying_never_exceed_the_target(sync):
    for day, target in ((15, 100), (16, 200), (17, 300)):
        CLOCK["t"] = at(day, 9, 10)
        prev = "2026-12-14" if day == 15 else f"2026-12-{day - 1}"
        state(SMALL, prev, f"2026-12-{day}", [(A, "사기", 100, 1000., "시총 작은 순")])
        book(main={A: target}, day=day)
        for i in range(12):
            tick()
            trade(A, 37)
            assert held().get(A, 0) + sum(o.req_qty - o.fill_qty for o in orders() if o.status in EX.OPEN) <= target
        assert held() == {A: target}
        tick(40)
    assert not M.LabRuleJob.query.count() and not M.LabRuleCursor.query.count()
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
    assert CLOCK["t"] - at(15, 10) > LR.BUY_GIVE_UP and [o.status for o in orders()] == ["CANCELLED"] * 4 + ["PENDING"]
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


def test_delisted_stays_and_is_marked(sync, monkeypatch):
    own(A, 10), own(B, 10)
    state(SMALL, "2026-12-14", "2026-12-15", [(A, "팔기", 10, 500., "상장폐지"), (B, "팔기", 10, 1000., "40위 밖")])
    book(main={})
    tick(5)
    assert [(o.ticker, o.side) for o in orders()] == [(B, "SELL")] and held()[A] == 10 and LR.delisted(SMALL) == {A} and not M.LabRuleJob.query.count()
    with P2.app.test_request_context():
        z = lab_api.detail(acct().id).get_json()
    assert {p["ticker"]: p["delisted"] for p in z["positions"]} == {A: True, B: False}


def test_moved_from_kosdaq_to_kospi_is_the_same_stock(sync):
    old, new = "123450.KQ", "123450.KS"
    P2.t1(old, 1000)
    P2.BARS[old] = (1000, 500_000)
    own(old, 10)
    book(main={new: 15})
    tick(2)
    assert [(o.ticker, o.side, o.req_qty) for o in orders()] == [(old, "BUY", 5)]


@pytest.mark.parametrize("late", ["계좌", "장부"])
def test_split_applied_on_one_side_only_waits(sync, late):
    p = own(A, 100)
    day = date(2026, 12, 15)
    if late == "계좌":
        book(main={A: 200}, split=[f"{A}|{day}"])
    else:
        splits._record("arena", p.id, A, day, 2.0, {})
        p.qty = 200
        book(main={A: 100})
    tick(4)
    assert not orders() and (P2.GUARD_CALLS != []) == (late == "계좌")
    if late == "계좌":
        splits._record("arena", p.id, A, day, 2.0, {})
        p = M.ArenaPosition.query.get(p.id)
        p.qty = 200
        db.session.commit()
    book(main={A: 210}, split=[f"{A}|{day}"])
    tick(2)
    assert [(o.side, o.req_qty) for o in orders()] == [("BUY", 10)]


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


def test_daily_diff_for_a_sync_book(sync):
    own(B, 10)
    state(SMALL, "2026-12-14", "2026-12-15", [(A, "사기", 100, 990., "시총 작은 순")])
    book(main={A: 100, B: 20})
    tick()
    trade(A, 1000)
    tick(3)
    CLOCK["t"] = at(15, 18, 30)
    book(main={A: 100, B: 20})
    state(SMALL, "2026-12-15", "2026-12-16", eq=1.01e8)
    tick(2)
    r = M.LabRuleDailyDiff.query.filter_by(rule_book=SMALL).one()
    assert (r.trade_date, r.ledger_return_pct, r.ledger_positions, r.arena_positions) == ("2026-12-15", 1.0, 2, 2)
    assert (r.filled_count, r.unfilled_count, r.unfilled_pct) == (1, 1, 50.0) and r.avg_gap_bps == pytest.approx((1003 / 990 - 1) * 1e4, abs=.01)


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
    state(rb, "2026-12-14", "2026-12-15", [(t, "사기", n, 100., "주력") for t in TEN])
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
    assert not M.LabRuleJob.query.count() and not M.LabRuleCursor.query.count()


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


@pytest.mark.parametrize("opened, wait", [(ny(14, 11), False), (ny(15, 9, 31), None)])
def test_us_split_uses_the_new_york_date(us, opened, wait):
    """뉴욕 14일 11시 = 한국 15일 새벽 1시. 그 뒤 15일 분할은 양쪽 모두 반영한 것이므로 기다리지 않음"""
    p = own_us(LEAD, "AAA", 200, opened)
    if wait is False:
        splits._record("arena", p.id, "AAA", date(2026, 12, 15), 2.0, {})
        db.session.commit()
    book(LEAD, {"AAA": 210}, split=["AAA|2026-12-15"])
    tick(2)
    assert [(o.side, o.req_qty) for o in orders(LEAD)] == [("BUY", 10)] and not P2.GUARD_CALLS


def test_us_split_on_one_side_waits_five_days(us):
    own_us(LEAD, "AAA", 100, ny(14, 11))
    book(LEAD, {"AAA": 200}, split=["AAA|2026-12-15"])
    tick(4)
    assert not orders(LEAD) and P2.GUARD_CALLS
    CLOCK["t"] = ny(21, 10)
    tick(2)
    assert [(o.side, o.req_qty) for o in orders(LEAD)] == [("BUY", 100)]


@pytest.mark.parametrize("rb", US)
def test_us_dips_are_part_of_the_target(us, rb):
    book(rb, {"AAA": 10})
    r = M.RuleSubBook.query.one()
    z = json.loads(r.holdings_json)
    z["dips"] = {"AAA": [5, 100., 0], "BBB": [7, 100., 0]}
    r.holdings_json = json.dumps(z)
    db.session.commit()
    tick(6)
    assert held(rb) == {"AAA": 15, "BBB": 7}


def test_records_of_the_old_way_are_left_alone(us, monkeypatch):
    """배포 전에 체결 따라 하기로 낸 주문 · 기록: 기록은 그대로 두고, 대기 중인 주문은 차이 계산에 들어감"""
    a, opts = LR._agents(CLOCK["t"])[LEAD], dict(LR.BOOK_OPTS)
    quiet("AAA"), quiet("BBB")
    state(LEAD, "2026-12-14", "2026-12-15", [("AAA", "사기", 60, 100., "주력"), ("BBB", "사기", 60, 100., "주력")])
    with monkeypatch.context() as m:
        m.delitem(LR.BOOK_OPTS, LEAD)
        tick()
    old = RL.rows(M.LabRuleJob, M.LabRuleJob.rule_book == LEAD), RL.rows(M.LabRuleCursor, M.LabRuleCursor.rule_book == LEAD)
    q = {o.ticker: o.req_qty for o in orders(LEAD)}
    assert LR.BOOK_OPTS == opts and len(old[0]) == 2 and set(q) == {"AAA", "BBB"}
    book(LEAD, {"AAA": q["AAA"], "BBB": q["BBB"]})
    tick(5)
    assert len(orders(LEAD)) == 2
    P2.t1("AAA", 100), P2.t1("BBB", 100)
    tick(40)
    assert held(LEAD) == q and old == (RL.rows(M.LabRuleJob, M.LabRuleJob.rule_book == LEAD), RL.rows(M.LabRuleCursor, M.LabRuleCursor.rule_book == LEAD)) and acct(LEAD).attempt_no == 1


def test_intraday_books_still_follow_fills(us):
    U = "rule_us_intraday/day"
    state(U, "2026-12-14", "2026-12-15", [("AAA", "사기", 10, 100., "점수")])
    book(U, {"AAA": 10})
    tick(3)
    j = M.LabRuleJob.query.one()
    assert (j.rule_book, j.status) == (U, "filled") and orders(U)[0].idempotency_key.startswith("lab:rule_us_intraday.day:") and len(orders(U)) == 1


# ── 새로 시작 ───────────────────────────────────────────────────────────
world = RL.world


@pytest.fixture
def two(world, monkeypatch):
    """실적 주도주는 이미 새로 시작했고, 소형주 · 혼합의 아레나 계좌에 보유 · 대기 주문 · 메모리 상태가 있는 서버"""
    s = db.session
    s.add(M.AiCache(cache_key=L.RESTART + "rule_us_lead", cache_type="rule_restart", payload_json="{}", created_at=datetime.utcnow()))
    s.commit()
    monkeypatch.setattr(LR, "FRESH", ("rule_us_lead", "rule_kr_small", "rule_hybrid"))
    with monkeypatch.context() as m:
        m.setattr(LR, "WAIT_FRESH", ())
        LR._agents(kst(29, 7).timestamp())
    for rb in (SMALL, MIXK, MIXU):
        a = acct(rb)
        t, us = ("AAA", True) if rb == MIXU else ("111110.KQ", False)
        p = M.ArenaPosition(agent_id=a.id, ticker=t, market="US" if us else "KR", qty=10, reserved_qty=0, avg_price=Dec(100), avg_fx_rate=Dec(1), cost_basis_krw=1000,
                            currency="USD" if us else "KRW", peak_price=Dec(100))
        o = M.ArenaOrder(agent_id=a.id, idempotency_key="z", request_hash="z", ticker=t, market=p.market, side="BUY", order_type="LIMIT", tif="DAY", status="PENDING", session="regular", req_qty=5,
                         fill_qty=0, limit_price=Dec(100), reserved_amount=500, currency=p.currency, created_at=datetime.utcnow())
        s.add_all([p, o])
        w = P2.wallet(a)
        w.krw_cash = 7_000_000
        s.commit()
        EX._PEAK[p.id], EX._S2[o.id], EX._LIMIT_BASE_VOL[o.id], EX._COOLDOWN[a.id, t], EX._RATE[a.id] = {"px": Dec(120), "db": Dec(100), "t": 0}, {"hits": 1}, 5, 1.0, [1]
    yield world
    for d in (EX._PEAK, EX._S2, EX._LIMIT_BASE_VOL, EX._COOLDOWN, EX._RATE):
        d.clear()


def memory():
    return [dict(d) for d in (EX._PEAK, EX._S2, EX._LIMIT_BASE_VOL, EX._COOLDOWN, EX._RATE)]


def dump(bot):
    ids = [a.id for a in M.ArenaAgent.query.filter(M.ArenaAgent.rule_book.startswith(bot))]
    u = RL.user(bot)
    return [RL.rows(X, X.bot_key == bot) for X in (M.RuleState, M.RuleSubBook, M.RuleSlippageLog)] + [
        RL.rows(X, X.rule_book.startswith(bot)) for X in (M.LabRuleCursor, M.LabRuleJob, M.LabRuleDailyDiff, M.ArenaAgent)] + [
        RL.rows(X, X.agent_id.in_(ids)) for X in (M.ArenaWallet, M.ArenaPosition, M.ArenaOrder, M.ArenaJournal)] + [
        RL.rows(M.AssetSnapshot, M.AssetSnapshot.user_id == u.id), RL.rows(M.PaperHolding, M.PaperHolding.user_id == u.id), u.cash_balance, L.restarted(bot)]


def test_both_bots_start_over_together_and_the_lead_is_untouched(two):
    lead = dump("rule_us_lead")
    T._memo.update({"calc KR": "2026-12-29", "calc US": "2026-12-28"})
    RL.arena(kst(29, 18, 30))
    assert dump("rule_us_lead") == lead
    for bot in RL.OTHERS:
        z = dump(bot)
        assert not any(z[:6]) and not z[8] and z[-1] and not z[11] and RL.user(bot).cash_balance == 1e8
    for rb, krw in ((SMALL, 100_000_000), (MIXK, 50_000_000), (MIXU, 50_000_000)):
        a, w = acct(rb), P2.wallet(acct(rb))
        assert (a.attempt_no, w.krw_cash, w.reserved_krw, w.reserved_usd) == (2, krw, 0, 0) and [o.status for o in orders(rb)] == ["CANCELLED"]
    assert not any(memory()) and "calc KR" not in T._memo and "calc US" not in T._memo
    b = json.loads(M.AiCache.query.filter_by(cache_key=f"{L.RESTART}rule_hybrid:backup").one().payload_json)
    assert len(b["ArenaWallet"]) == len(b["ArenaPosition"]) == 2 and {x["rule_book"] for x in b["Job"]} == {MIXK, MIXU} and b["SubBook"]
    two["rank"] = ["CCC", "AAA"]
    assert set(go(two, kst(29, 18, 31))) == {"calc KR", "calc US"} and dump("rule_us_lead") == lead                 # 빈 장부로 그날 다시 계산
    assert T.load_book("rule_kr_small", "kr").buy and T.load_book("rule_hybrid", "kr").buy and T.load_book("rule_hybrid", "us").buy == ["CCC", "AAA"]
    rows = [(r.check_date, json.loads(r.orders_json)) for r in M.RuleState.query.filter_by(bot_key="rule_kr_small").order_by(M.RuleState.check_date)]
    import bots.rule_view as RV
    assert RV._begin(rows, True)[1] == "2026-12-30" and rows[0][1]["kr"]["eq"] == 1e8
    before = [dump(x) for x in RL.OTHERS]
    LR.init({})                                                          # 서버가 다시 켜져도 한 번만
    LR.init({"db": db, "State": M.RuleState, "SubBook": M.RuleSubBook, "Cursor": M.LabRuleCursor, "Job": M.LabRuleJob, "DailyDiff": M.LabRuleDailyDiff})
    RL.arena(kst(29, 21), 3)
    assert [x[:3] + [x[6]] for x in map(dump, RL.OTHERS)] == [x[:3] + [x[6]] for x in before]


@pytest.mark.parametrize("bot, gone, stay", [("rule_kr_small", {"calc KR"}, {"calc US"}), ("rule_hybrid", {"calc KR", "calc US"}, set())])
def test_only_its_own_calculation_runs_again(two, monkeypatch, bot, gone, stay):
    monkeypatch.setattr(LR, "FRESH", (bot,))
    T._memo.update({"calc KR": "x", "calc US": "x"})
    P2.CLOCK["t"] = kst(29, 18, 30).timestamp()
    assert LR.restart(P2.CLOCK["t"]) == [bot]
    assert {k for k in ("calc KR", "calc US") if k in T._memo} == stay and gone.isdisjoint(T._memo)


@pytest.mark.parametrize("where", ["second", "commit"])
def test_hybrid_failure_rolls_back_the_first_account_flag_and_memory(two, monkeypatch, where):
    monkeypatch.setattr(LR, "FRESH", ("rule_hybrid",))
    T._memo.update({"calc KR": "x", "calc US": "x"})
    old, mem, real, seen = dump("rule_hybrid"), memory(), EX.reset_lab_agent, []

    def reset(a, **k):
        seen.append(a.rule_book)
        if where == "second" and len(seen) == 2:
            raise RuntimeError("고장")
        return real(a, **k)
    with monkeypatch.context() as m:
        m.setattr(EX, "reset_lab_agent", reset)
        if where == "commit":
            m.setattr(db.session, "commit", lambda: (_ for _ in ()).throw(RuntimeError("저장 실패")) if len(seen) == 2 else db.session.registry().commit())
        assert LR.restart(kst(29, 18, 30).timestamp()) == []
    assert seen == [MIXK, MIXU] and dump("rule_hybrid") == old and memory() == mem and not old[-1] and "rule_hybrid" not in LR._MEM["fresh"]
    assert {"calc KR", "calc US"} <= set(T._memo) and not M.AiCache.query.filter(M.AiCache.cache_key.like("rule_restart:rule_hybrid%")).count()
    assert not any(EX.agent_lock(acct(x).id).locked() for x in (MIXK, MIXU)) and not RL.R._LOCK.locked()
    assert LR.restart(kst(29, 18, 33).timestamp()) == [] and LR.restart(kst(29, 18, 36).timestamp()) == ["rule_hybrid"]


def test_one_bot_failing_does_not_stop_the_other(two, monkeypatch):
    real = LR._restart
    monkeypatch.setattr(LR, "_restart", lambda bot, now: real(bot, now) if bot == "rule_hybrid" else 1 / 0)
    assert LR.restart(kst(29, 18, 30).timestamp()) == ["rule_hybrid"] and L.restarted("rule_hybrid") and not L.restarted("rule_kr_small")


def test_reset_without_commit_leaves_memory_until_clean(two):
    a = acct(MIXK)
    mem = memory()
    with EX.locked(a.id):
        out, clean = EX.reset_lab_agent(a, commit=False)
        assert memory() == mem and out["attempt_no"] == 2
        db.session.rollback()
        assert acct(MIXK).attempt_no == 1 and M.ArenaPosition.query.filter_by(agent_id=a.id).count() == 1 and memory() == mem
        out, clean = EX.reset_lab_agent(a, commit=False)
        db.session.commit()
        clean()
    assert len(EX._PEAK) == 2 and a.id not in EX._RATE and acct(MIXK).attempt_no == 2


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
