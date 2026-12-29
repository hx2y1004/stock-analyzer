"""실험실 · 아레나 통합 3단계 — services/lab_rules.py (정식 규칙 봇 장부의 체결 → 아레나 실험실 계좌 주문).
네트워크 없음: test_arena_exchange_pr2 의 인메모리 앱 · 가짜 2번 VM · 가짜 토스 재사용, 원장(place_order)은 진짜."""
import json
import os
import subprocess
import sys
from datetime import date, datetime, timedelta
from decimal import Decimal as Dec

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
os.environ.setdefault("ARENA_SCHEDULER", "0")

import pytest

import bots.rule_launch as L
import bots.rule_trader as T
import models as M
import test_arena_exchange_pr2 as P2
from services import arena_exchange as EX, arena_quotes, lab_rules as LR

fresh = P2.fresh                                         # autouse: 매 테스트 DB · 캐시 초기화
db, CLOCK = M.db, P2.CLOCK
PREV, DAY, NEXT = "2026-12-14", "2026-12-15", "2026-12-16"
LEAD, UDAY, EARN, KDAY = OLD = list(LR.BOOKS)[:4]          # 조용한 소형주 · 혼합은 새로 시작하기 전이라 계좌가 없음
ETF = "069500.KS"
et = lambda h, m, d=15, s=0: datetime(2026, 12, d, h, m, s, tzinfo=P2.ET).timestamp()


@pytest.fixture(autouse=True)
def _env(monkeypatch, fresh):
    monkeypatch.delenv("LAB_RULES_ENABLED", raising=False)
    monkeypatch.setattr(T, "RULE_LAUNCH_DATE", DAY)
    monkeypatch.delitem(LR.BOOK_OPTS, LEAD)                             # 이 파일은 체결 따라 하기 방식을 봄(10칸 · 급락 매수가 있는 장부로). 실적 주도주의 지금 방식(주수 맞추기)은 test_lab_sync_pr2a
    monkeypatch.setitem(L._s, "rec", {"const": DAY, "date": DAY, "done": f"{DAY}T05:30+09:00"})
    LR.init({"db": db, "State": M.RuleState, "SubBook": M.RuleSubBook, "Cursor": M.LabRuleCursor, "Job": M.LabRuleJob, "DailyDiff": M.LabRuleDailyDiff})
    CLOCK["t"] = P2.US_OPEN
    P2.BARS.update({t: (100, 50_000_000) for t in ("AAA", "BBB", "CCC", "DDD", "EEE", "FFF")})


def ledger(bot, sub, fills, check=PREV, day=DAY, **kw):
    """장부가 저장을 끝낸 것처럼 rule_state 한 줄을 씀(같은 날이면 체결이 뒤에 붙음)"""
    r = M.RuleState.query.filter_by(bot_key=bot, check_date=check).first()
    if r is None:
        r = M.RuleState(bot_key=bot, check_date=check, orders_json="{}")
        db.session.add(r)
    z = json.loads(r.orders_json)
    e = z.setdefault(sub, {"for": day, "status": "wait", "eq": 100_000_000, "cash": 100_000_000, "fills": []})
    e["fills"] += [list(f) for f in fills]
    e.update(kw)
    r.orders_json = json.dumps(z, ensure_ascii=False)
    db.session.commit()


def buy(t, px=100., q=10, why="주력"):
    return t, "사기", q, px, why


def sell(t, px=100., q=10, why="순위 밖 · 실적 꺾임"):
    return t, "팔기", q, px, why


def tick(sec=10):
    CLOCK["t"] += sec
    for q in P2.QUOTES.values():                                        # 시세는 늘 방금 것
        if q.get("trade_ts"):
            q["trade_ts"] = CLOCK["t"] - 1
    return LR.tick()


def run(n=12, sec=10):
    return [tick(sec) for _ in range(n)]


def agent(rb):
    return M.ArenaAgent.query.filter_by(rule_book=rb).one()


def give(rb, t, qty=5, px="100"):
    """이미 들고 있던 종목"""
    us = LR._spec(rb)[1] == "US"
    db.session.add(M.ArenaPosition(agent_id=LR._agents(CLOCK["t"])[rb].id, ticker=t, market="US" if us else "KR", qty=qty, reserved_qty=0, avg_price=Dec(px),
                                   avg_fx_rate=Dec(1300 if us else 1), cost_basis_krw=1000, currency="USD" if us else "KRW"))
    db.session.commit()


def jobs(**kw):
    db.session.expire_all()
    return M.LabRuleJob.query.filter_by(**kw).order_by(M.LabRuleJob.id).all()


def job(**kw):
    x, = jobs(**kw)
    return x


def orders():
    db.session.expire_all()
    return M.ArenaOrder.query.order_by(M.ArenaOrder.id).all()


def quiet(t, px):
    """1티어 확인가가 지정가 밖이라 대기 주문이 체결되지 않는 시세: 매수 · 매도 모두 바로 체결되지 않게 토스 단독"""
    P2.QUOTES[t] = {"tier": 2, "status": "stale", "confirmed_price": None, "polled": {"price": str(px), "ts": CLOCK["t"] + 5000}}


class Spy:
    """place_order 를 감싸 부른 것을 적고, 원하면 오류를 냄"""
    def __init__(self, monkeypatch, fail=None, after=None):
        self.real, self.calls, self.fail, self.after = EX.place_order, [], fail, after
        monkeypatch.setattr(EX, "place_order", self)

    def __call__(self, a, body, idem_key=None, now=None):
        self.calls.append((idem_key, dict(body)))
        if self.fail:
            e = self.fail(len(self.calls), body)
            if e:
                raise e
        r = self.real(a, body, idem_key=idem_key, now=now)
        if self.after:
            e = self.after(len(self.calls))
            if e:
                raise e
        return r


# ── 1. 하루 재현 ────────────────────────────────────────────────────────
def test_accounts_are_made_once():
    a, b = LR._agents(CLOCK["t"]), LR._agents(CLOCK["t"])
    assert set(a) == set(OLD)
    assert {k: v.id for k, v in a.items()} == {k: v.id for k, v in b.items()} and M.ArenaAgent.query.count() == 4
    assert [int(P2.wallet(a[k]).initial_krw) for k in OLD] == [100_000_000, 50_000_000, 50_000_000, 100_000_000]
    assert all(x.agent_type == "lab" and x.owner_user_id is None for x in a.values()) and [LR._slots(k) for k in LR.BOOKS] == [10, 5, 5, 5, 20, 20, 10]


def test_account_name_already_taken():
    P2.mk_agent("someone", "실험실 실적 주도주")
    assert LR._agents(CLOCK["t"])[LEAD].nickname == "실험실 실적 주도주 2"


def test_replay_one_day_sells_first(monkeypatch):
    for t in ("AAA", "BBB", "CCC", "DDD"):
        P2.t1(t, 100)
    give(LEAD, "AAA"), give(LEAD, "BBB")
    ledger("rule_us_lead", "us", [buy("CCC"), sell("AAA"), buy("DDD"), sell("BBB")])        # 일부러 섞어 둠
    ledger("dry:rule_us_lead", "us", [buy("EEE"), sell("FFF")])
    ledger("rule_hybrid", "us", [buy("EEE")])
    spy = Spy(monkeypatch)
    sent = run()
    assert max(sent) <= LR.MAX_SEND and sum(sent) == 4
    assert [(b["ticker"], b["side"]) for _, b in spy.calls] == [("AAA", "SELL"), ("BBB", "SELL"), ("CCC", "BUY"), ("DDD", "BUY")]
    assert [k for k, _ in spy.calls] == [f"lab:rule_us_lead.us:{DAY}:{t}:{s}:1" for t, s in (("AAA", "sell"), ("BBB", "sell"), ("CCC", "buy"), ("DDD", "buy"))]
    assert {p.ticker for p in M.ArenaPosition.query.filter_by(agent_id=agent(LEAD).id)} == {"CCC", "DDD"}
    assert {j.status for j in jobs()} == {"filled"} and M.LabRuleCursor.query.one().last_mirrored_fill_idx == 3
    assert all(o.stop_price is None for o in orders())
    p = P2.pos(agent(LEAD), "CCC")
    assert p.stop_loss_price is None and p.take_profit_price is None and p.trailing_stop_pct is None
    ledger("rule_us_lead", "us", [buy("EEE")])                                          # 나중에 붙은 체결만 이어서
    P2.t1("EEE", 100)
    run(4)
    assert len(spy.calls) == 5 and spy.calls[-1][1]["ticker"] == "EEE"


@pytest.mark.parametrize("why", ["no date", "not switched"])
def test_nothing_before_launch(monkeypatch, why):
    if why == "no date":
        monkeypatch.setattr(T, "RULE_LAUNCH_DATE", None)
    else:
        monkeypatch.setitem(L._s, "rec", {"const": DAY, "date": DAY})
    ledger("rule_us_lead", "us", [buy("AAA")])
    assert run(3) == [0, 0, 0] and M.ArenaAgent.query.count() == 0 and not jobs()


def test_fills_before_the_switch_are_never_followed(monkeypatch):
    """전환하면서 이름이 바뀐 장부에는 그 전 체결도 들어 있음. 전환한 날부터의 것만"""
    P2.t1("AAA", 100), P2.t1("BBB", 100), P2.t1("CCC", 100)
    spy = Spy(monkeypatch)
    LR._agents(et(9, 0))
    ledger("rule_us_lead", "us", [buy("AAA"), sell("BBB")], check="2026-12-11", day=PREV, eq=1e8)
    assert run(4) == [0, 0, 0, 0] and not jobs() and not M.LabRuleCursor.query.count() and not M.LabRuleDailyDiff.query.count()
    ledger("rule_us_lead", "us", [sell("AAA"), buy("CCC")], eq=1.02e8)                    # 전환 전에 산 것을 파는 체결은 할 것이 없음
    run(4)
    assert [(b["ticker"], b["side"]) for _, b in spy.calls] == [("CCC", "BUY")] and job(side="SELL").status == "skipped_no_position"
    ledger("rule_us_lead", "us", [], check=DAY, day=NEXT, eq=1.0404e8)
    LR.diffs(LR._agents(CLOCK["t"]), DAY, CLOCK["t"])
    assert M.LabRuleDailyDiff.query.one().ledger_return_pct == 2.0                         # 비교의 0% 는 전환한 날 직전 마감


def test_old_fills_are_not_bought_but_are_sold():
    LR._agents(et(9, 0))
    give(LEAD, "AAA")
    CLOCK["t"] = et(10, 0, 16)                                          # 하루 동안 서버가 꺼져 있었음
    P2.t1("AAA", 100), P2.t1("BBB", 100)
    ledger("rule_us_lead", "us", [sell("AAA"), buy("BBB")])
    run(3)
    assert job(ticker="AAA").status == "filled" and job(ticker="BBB").status == "unfilled" and len(orders()) == 1


def test_fills_before_account_existed_are_ignored():
    CLOCK["t"] = et(10, 0, 17)
    ledger("rule_us_lead", "us", [buy("AAA"), sell("BBB")])
    run(2)
    assert not jobs()


# ── 2. 수량 ─────────────────────────────────────────────────────────────
@pytest.mark.parametrize("rb,n", [(LEAD, 10), (UDAY, 5), (EARN, 5)])
def test_fill_every_slot_without_cash_error(rb, n):
    names = [f"S{chr(65 + i)}" for i in range(n)]
    for i, t in enumerate(names):
        P2.BARS[t] = (100, 50_000_000)
        P2.t1(t, 37.31 + i * 61.7)
    ledger(*rb.split("/"), [buy(t, why="x") for t in names])
    run(40)
    a = agent(rb)
    assert {j.status for j in jobs()} == {"filled"}
    assert not [j for j in jobs() if j.shrink] and M.ArenaPosition.query.filter_by(agent_id=a.id).count() == n
    w, start = P2.wallet(a), LR._spec(rb)[2]
    assert 0 <= int(w.krw_cash) < start * .04
    for o in orders():
        assert float(o.fill_price) * o.fill_qty * 1300 == pytest.approx(start / n * .985, abs=float(o.fill_price) * 1300 + start * .002)


def test_last_slot_uses_what_is_left_even_across_two_currencies():
    """원화와 달러가 섞여 모자란 계좌: 자동 환전 식 그대로의 최대 주수까지 사고 현금 부족이 나지 않음"""
    a = LR._agents(CLOCK["t"])[UDAY]
    for krw, usd, px in ((3_000_000, "1234.5678", "9.97"), (1, "500", "3.33"), (5_000_001, "0", "1.01"), (777_777, "0.0001", "0.4321")):
        db.session.query(M.ArenaOrder).delete(), db.session.query(M.ArenaPosition).delete(), db.session.query(M.LabRuleJob).delete(), db.session.query(M.LabRuleCursor).delete(), db.session.query(M.RuleState).delete()
        EX._COOLDOWN.clear(), EX._RATE.clear()
        w = P2.wallet(a)
        w.krw_cash, w.usd_cash = krw, Dec(usd)
        db.session.add(M.ArenaPosition(agent_id=a.id, ticker="BBB", market="US", qty=300, reserved_qty=0, avg_price=100, avg_fx_rate=1300, cost_basis_krw=1, currency="USD"))
        db.session.commit()
        P2.t1("AAA", px), P2.t1("BBB", 100)
        arena_quotes._LAST["BBB"] = (Dec(100), CLOCK["t"], "x")
        P2.BARS["AAA"] = (100, 50_000_000)
        ledger("rule_us_intraday", "day", [buy("AAA")])
        run(2)
        o, = orders()
        lim, usable = Dec(o.limit_price), Dec(usd) + ((Dec(max(0, krw - 1)) / (Dec(1300) * Dec("1.0015"))).quantize(Dec("0.0001"), "ROUND_DOWN"))
        assert o.status == "FILLED" and o.req_qty == int(usable / (lim * Dec("1.0005"))) and job().shrink == 0


@pytest.mark.parametrize("extended", [False, True])
def test_turnover_cap_is_applied_before_sending(monkeypatch, extended):
    if extended:
        CLOCK["t"] = et(16, 5)
    P2.BARS["AAA"] = (100, 1_000_000 if extended else 60_000)           # 20일 평균 $1억 · $600만 → 장외 0.1% $10만 · 정규장 1% $6만
    monkeypatch.setitem(T.BOOKS["rule_us_lead"], "us", ("lead", "US", 2e9 if extended else 1e9))
    P2.t1("AAA", 100)
    spy = Spy(monkeypatch)
    ledger("rule_us_lead", "us", [buy("AAA")])
    run(2)
    (_, b), = spy.calls
    assert job().status == "filled" and b["qty"] == int(Dec(100_000 if extended else 60_000) / Dec("100.30"))


def test_share_dearer_than_a_slot_is_unfilled():
    P2.t1("AAA", 9000)
    ledger("rule_us_intraday", "day", [buy("AAA")])
    run(2)
    assert job().status == "unfilled" and "한 몫" in job().last_error and not orders()


def test_dips_spend_the_same_share_of_cash_as_the_ledger():
    """급락 매수: 장부가 남은 현금 4,000만에서 1,000만, 3,000만에서 1,000만을 쓴 날"""
    bc = 1 + T.RB.Lead().bc
    q = [1e7 / bc / 1300 / 100] * 2
    P2.FX.update(toss=1300., naver=1300.)
    EX.D["fx"].get_rate(CLOCK["t"])                                      # 평가 환율이 있어야 비율을 되짚음
    a = LR._agents(CLOCK["t"])[LEAD]
    P2.wallet(a).krw_cash = 20_000_000
    db.session.commit()
    P2.t1("AAA", 100), P2.t1("BBB", 100), P2.t1("CCC", 100)
    ledger("rule_us_lead", "us", [buy("AAA", q=1), buy("BBB", q=q[0], why="급락"), buy("CCC", q=q[1], why="급락")], cash=2e7, status="done")
    run(6)
    assert [round(j.cash_ratio, 4) if j.cash_ratio else None for j in jobs()] == [None, .25, .3333] and [j.phase for j in jobs()] == [1, 2, 2]
    f = {o.ticker: o.fill_qty * 100 * 1300 for o in orders()}
    left = 2e7 - f["AAA"]
    assert f["BBB"] == pytest.approx(left * .25 * .985, abs=2e5) and f["CCC"] == pytest.approx((left - f["BBB"]) * .3333 * .985, abs=2e5)


# ── 3. 한국 ETF 시장가 → 지정가 ──────────────────────────────────────────
def _kr(px=30000):
    CLOCK["t"] = datetime(2026, 12, 15, 13, 45, tzinfo=P2.KST).timestamp()
    P2.NXT[ETF] = P2._nxt(is_etf=True, upper_limit_price="39000", lower_limit_price="21000")
    P2.t1(ETF, px)


def test_kr_market_order_first(monkeypatch):
    _kr()
    spy = Spy(monkeypatch)
    ledger("rule_kr_intraday", "day", [buy(ETF, 30000., why="240분째 점수")])
    run(2)
    (_, b), = spy.calls
    assert b["order_type"] == "MARKET" and "limit_price" not in b and job().status == "filled"
    assert b["qty"] == int(100_000_000 / 5 * .985 / 30150)


@pytest.mark.parametrize("side", ["BUY", "SELL"])
@pytest.mark.parametrize("code", ["market_requires_orderbook", "grade_c_market"])
def test_kr_falls_back_to_limit(monkeypatch, code, side):
    _kr(30010)
    if code == "grade_c_market":
        P2.BARS[ETF] = (30000, 1000)                                    # 하루 3천만 원 → C 등급 (진짜 원장이 거절)
    else:                                                               # 호가도 1티어 확인가도 없고 토스 값만
        P2.QUOTES[ETF] = {"tier": 0, "status": "stale", "confirmed_price": None}
    if side == "SELL":
        give(KDAY, ETF, 7, "30000")
    spy = Spy(monkeypatch)
    ledger("rule_kr_intraday", "day", [(buy if side == "BUY" else sell)(ETF, 30000.)])
    if code == "market_requires_orderbook":
        CLOCK["t"] += 10
        P2.TOSS[ETF] = {"price": 30010, "timestamp": datetime.fromtimestamp(CLOCK["t"] + 1, P2.KST).isoformat()}
        assert LR.tick() == 2
    else:
        assert tick() == 2                                              # 한 차례 안에서 이어서
    (k1, m), (k2, l) = spy.calls
    want = "30105.0000" if side == "BUY" else "29915.0000"              # 30,100.03 → 5원 올림 · 29,919.97 → 5원 내림
    assert k1 == k2 and m["order_type"] == "MARKET" and l["order_type"] == "LIMIT" and l["limit_price"] == want and l["qty"] == m["qty"] >= 1
    assert orders()[0].idempotency_key == k1 and code in (job().last_error or code)


def test_limit_stays_inside_daily_price_limits():
    _kr(39000)
    inst = EX.instrument(ETF, "KR", CLOCK["t"])
    j = M.LabRuleJob(ticker=ETF, market="KR", side="BUY")
    assert LR._limit(j, Dec(39000), inst, CLOCK["t"]) == 39000
    j.side = "SELL"
    assert LR._limit(j, Dec(21000), inst, CLOCK["t"]) == 21000


# ── 4. 매매일지 · 상장폐지 ───────────────────────────────────────────────
def test_journal_always_passes(monkeypatch):
    for name in ("", "A", "가" * 300):
        monkeypatch.setitem(P2.NAMES, "AAA", name)
        for rb in LR.BOOKS:
            for side in ("BUY", "SELL"):
                for why in ("", "급락", "나" * 80):
                    x = LR.journal(M.LabRuleJob(rule_book=rb, ticker="AAA", side=side, why=why, for_date=DAY, book_qty=3, book_price=1.5))
                    assert EX.validate_journal(x) == x and "rule_" not in json.dumps(x)
    assert all(lo <= len(LR._fit("x", k)) <= hi for k, (lo, hi) in EX.JOURNAL_LIMITS.items())


def test_delisted_and_not_held_are_skipped(monkeypatch):
    give(LEAD, "AAA")
    spy = Spy(monkeypatch)
    ledger("rule_us_lead", "us", [sell("AAA", why="상장폐지"), sell("BBB")])
    run(3)
    assert [j.status for j in jobs()] == ["skipped_delist", "skipped_no_position"] and not spy.calls and P2.pos(agent(LEAD), "AAA").qty == 5


# ── 5. 재시작 · 재시도 ───────────────────────────────────────────────────
def test_crash_after_order_was_accepted(monkeypatch):
    """주문은 들어갔는데 결과를 적기 전에 꺼짐 → 다시 켜져도 주문은 하나"""
    P2.t1("AAA", 100)
    ledger("rule_us_lead", "us", [buy("AAA")])
    spy = Spy(monkeypatch, after=lambda n: RuntimeError("꺼짐"))
    tick()
    j = job()
    assert j.order_id is None and j.payload_json and j.idem_key and len(orders()) == 1
    spy.after = None
    LR._MEM["last"] = 0
    run(6)
    assert job().status == "filled" and len(orders()) == 1 and len(spy.calls) == 1


def test_crash_before_order_reuses_saved_body(monkeypatch):
    P2.t1("AAA", 100)
    ledger("rule_us_lead", "us", [buy("AAA")])
    spy = Spy(monkeypatch, fail=lambda n, b: SystemError("꺼짐") if n == 1 else None)
    tick()
    P2.t1("AAA", 99)                                                    # 그 사이 값이 바뀌어도 처음 보낸 본문 그대로
    run(6)
    assert spy.calls[0] == spy.calls[1] and len(spy.calls) == 2 and job().status == "filled" and len(orders()) == 1


def test_idempotency_conflict_adopts_existing_order(monkeypatch):
    """찾을 때는 없던 주문이 보내는 순간 생겨 409 가 난 경우 (배포로 두 서버가 잠깐 겹침)"""
    P2.t1("AAA", 100)
    ledger("rule_us_lead", "us", [buy("AAA")])
    a, key = LR._agents(CLOCK["t"])[LEAD], f"lab:rule_us_lead.us:{DAY}:AAA:buy:1"

    def other(n, body):
        if n == 1:
            spy.real(a, P2.order(ticker="AAA", qty=3, limit_price="101"), idem_key=key)
    spy = Spy(monkeypatch, fail=other)
    run(3)
    j = job()
    assert j.status == "filled" and j.fill_qty == 3 and len(orders()) == 1


def test_cursor_survives_restart(monkeypatch):
    P2.t1("AAA", 100), P2.t1("BBB", 100)
    ledger("rule_us_lead", "us", [buy("AAA"), buy("BBB")])
    spy = Spy(monkeypatch)
    run(3)
    db.session.remove()
    LR._MEM["last"] = 0
    run(5)
    assert len(spy.calls) == 2 and len(jobs()) == 2 and M.LabRuleCursor.query.one().last_mirrored_fill_idx == 1


def test_buy_is_reordered_once_after_185s(monkeypatch):
    quiet("AAA", 100)
    ledger("rule_us_lead", "us", [buy("AAA")])
    spy = Spy(monkeypatch)
    tick()
    assert job().next_retry_at == CLOCK["t"] + 185 and orders()[0].status == "PENDING"
    quiet("AAA", 102)
    tick(184)
    assert len(spy.calls) == 1
    tick(6)
    assert [o.status for o in orders()] == ["CANCELLED", "PENDING"] and job().attempt == 2
    assert [b["limit_price"] for _, b in spy.calls] == ["100.3000", "102.3100"] and spy.calls[1][0].endswith(":buy:2")
    tick(190)
    run(3)
    w = P2.wallet(agent(LEAD))
    assert job().status == "unfilled" and [o.status for o in orders()] == ["CANCELLED"] * 2 and len(spy.calls) == 2
    assert w.reserved_usd == 0 and w.reserved_krw == 0


def test_order_filled_just_before_cancel():
    quiet("AAA", 100)
    ledger("rule_us_lead", "us", [buy("AAA")])
    tick()
    real, a = EX.cancel_order, agent(LEAD)

    def late(ag, oid, now=None):                                        # 취소하려는 순간 체결됨
        P2.t1("AAA", 99)
        EX.process_ticker("AAA", CLOCK["t"])
        return real(ag, oid, now=now)
    EX.cancel_order = late
    try:
        tick(190)
    finally:
        EX.cancel_order = real
    assert job().status == "filled" and len(orders()) == 1 and P2.pos(a, "AAA")


def test_sell_keeps_repricing_until_filled(monkeypatch):
    give(LEAD, "AAA", 7)
    spy, px = Spy(monkeypatch), [100, 97, 94, 91]
    ledger("rule_us_lead", "us", [sell("AAA")])
    for i, p in enumerate(px):
        quiet("AAA", p)
        tick(190)
    assert [b["limit_price"] for _, b in spy.calls] == ["99.7000", "96.7000", "93.7100", "90.7200"] and job().attempt == 4
    P2.t1("AAA", 92)
    EX.process_ticker("AAA", CLOCK["t"])
    tick()
    assert job().status == "filled" and P2.pos(agent(LEAD), "AAA") is None and [b["qty"] for _, b in spy.calls] == [7] * 4


def test_buys_wait_for_sells_but_not_forever(monkeypatch):
    give(LEAD, "AAA"), quiet("AAA", 100), P2.t1("BBB", 100)
    spy = Spy(monkeypatch)
    ledger("rule_us_lead", "us", [sell("AAA"), buy("BBB"), buy("AAA", why="급락")])
    run(30)                                                             # 5분
    assert {b["side"] for _, b in spy.calls} == {"SELL"}
    run(40)
    assert job(ticker="BBB").status == "filled" and job(ticker="AAA", side="BUY").status == "pending"      # 같은 종목은 다 팔릴 때까지


def test_rate_limit_does_not_block(monkeypatch):
    """분당 6건: 7번째부터 알려 준 시각에 이어서. 스레드를 재우지 않음"""
    import time
    monkeypatch.setattr(time, "sleep", lambda s: pytest.fail("sleep"))
    names = [f"S{chr(65 + i)}" for i in range(10)]
    for t in names:
        P2.BARS[t] = (100, 50_000_000)
        P2.t1(t, 100)
    ledger("rule_us_lead", "us", [buy(t) for t in names])
    run(4)
    wait = [j for j in jobs() if j.status == "pending"]
    assert len(orders()) == 6 and len(wait) == 4 and "rate_limited" in "".join(j.last_error or "" for j in wait)
    assert len({j.next_retry_at for j in wait}) == 1 and CLOCK["t"] < wait[0].next_retry_at <= CLOCK["t"] + 61
    run(8)
    assert {j.status for j in jobs()} == {"filled"} and len(orders()) == 10


def test_retry_after_is_kept_with_the_same_body(monkeypatch):
    P2.t1("AAA", 100)
    ledger("rule_us_lead", "us", [buy("AAA")])
    spy = Spy(monkeypatch, fail=lambda n, b: EX.ArenaError(429, "cooldown", "3분 간격", retry_after=77) if n == 1 else None)
    tick()
    assert job().next_retry_at == CLOCK["t"] + 77 and len(spy.calls) == 1
    tick(70)
    assert len(spy.calls) == 1
    tick(10)
    assert spy.calls[0] == spy.calls[1] and job().status == "filled"


def test_no_quote_waits_then_gives_up(monkeypatch):
    spy = Spy(monkeypatch)
    ledger("rule_us_lead", "us", [buy("AAA")])
    tick()
    assert job().next_retry_at == CLOCK["t"] + 30 and job().last_error == "시세 없음"
    run(70, 30)
    assert job().status == "unfilled" and not spy.calls


@pytest.mark.parametrize("side", ["BUY", "SELL"])
def test_after_close_c_grade_waits_for_next_open(monkeypatch, side):
    """15:5x 에 정해진 주문이 16:00 을 넘기고 C 등급이라 거절 → 다음 정규장 개장"""
    CLOCK["t"] = et(16, 1)
    P2.BARS["AAA"] = (100, 30_000)                                      # $300만 → C
    P2.t1("AAA", 100)
    if side == "SELL":
        give(EARN, "AAA")
    spy = Spy(monkeypatch)
    ledger("rule_us_intraday", "earn", [(buy if side == "BUY" else sell)("AAA", why="20거래일")])
    tick()
    j = job()
    assert j.status == "deferred_next_open" and j.next_retry_at == et(9, 31, 16) and "grade_c_extended" in j.last_error and not orders()
    CLOCK["t"] = et(9, 30, 16)
    run(3)
    assert len(spy.calls) == 1
    run(6)
    assert job().status == "filled" and spy.calls[1][0].endswith(f"{DAY}:AAA:{side.lower()}:1") and len(orders()) == 1


@pytest.mark.parametrize("when", ["c_grade", "closed", "overnight"])
def test_us_day_buy_is_not_carried_to_next_day(monkeypatch, when):
    """미국 하루 보유의 매수만 포기하고, 같은 장부의 매도는 다음 개장에 다시"""
    CLOCK["t"] = {"c_grade": et(16, 1), "closed": et(20, 0) - 10, "overnight": et(20, 30)}[when]
    monkeypatch.setattr(EX, "session_of", (lambda real: lambda m, now, nxt=False: "closed" if when == "closed" else real(m, now, nxt))(EX.session_of))
    P2.BARS["AAA"] = P2.BARS["BBB"] = (100, 30_000)
    P2.t1("AAA", 100), P2.t1("BBB", 100)
    give(UDAY, "BBB")
    ledger("rule_us_intraday", "day", [buy("AAA"), sell("BBB")])
    run(2)
    b, s = job(side="BUY"), job(side="SELL")
    assert b.status == "unfilled" and "정규장 안에 못 삼" in b.last_error and not orders()
    assert s.status == "deferred_next_open" and s.next_retry_at == et(9, 31, 16)
    assert LR._stats(UDAY, DAY)["unfilled_count"] == 2
    monkeypatch.undo()
    monkeypatch.setattr(T, "RULE_LAUNCH_DATE", DAY)
    monkeypatch.setitem(L._s, "rec", {"const": DAY, "date": DAY, "done": "x"})
    CLOCK["t"] = et(9, 31, 16)
    run(8)
    assert job(side="SELL").status == "filled" and job(side="BUY").status == "unfilled" and [o.side for o in orders()] == ["SELL"]


def test_kr_etf_buy_is_not_carried_to_next_day():
    """한국 장중 ETF: 15:30 을 넘긴 매수는 포기, 매도는 다음 개장(09:01)에 다시"""
    kst = lambda h, m, d=15: datetime(2026, 12, d, h, m, tzinfo=P2.KST).timestamp()
    other = "091160.KS"
    for t in (ETF, other):
        P2.NXT[t] = P2._nxt(is_etf=True, upper_limit_price="39000", lower_limit_price="21000")
        P2.t1(t, 30000)
    CLOCK["t"] = kst(15, 31)
    give(KDAY, other, 7, "30000")
    ledger("rule_kr_intraday", "day", [buy(ETF, 30000.), sell(other, 30000.)])
    run(2)
    b, s = job(side="BUY"), job(side="SELL")
    assert b.status == "unfilled" and "정규장 안에 못 삼" in b.last_error and not orders()
    assert s.status == "deferred_next_open" and s.next_retry_at == kst(9, 1, 16)
    CLOCK["t"] = kst(9, 1, 16)
    run(3)
    assert job(side="SELL").status == "filled" and job(side="BUY").status == "unfilled" and [o.side for o in orders()] == ["SELL"]


def test_deferred_buy_is_dropped_when_ledger_sells_first():
    CLOCK["t"] = et(16, 1)
    P2.BARS["AAA"] = (100, 30_000)
    P2.t1("AAA", 100)
    ledger("rule_us_intraday", "earn", [buy("AAA")])
    tick()
    assert job().status == "deferred_next_open"
    ledger("rule_us_intraday", "earn", [sell("AAA")], check=DAY, day=NEXT)
    CLOCK["t"] = et(10, 2, 16)
    run(3)
    assert job(side="BUY").status == "unfilled" and job(side="SELL").status == "skipped_no_position" and not orders()


# ── 6. 아레나가 망가져도 장부는 그대로 ────────────────────────────────────
def _book_dump():
    db.session.expire_all()
    return [[getattr(r, c.name) for c in r.__table__.columns] for X in (M.RuleSubBook, M.RuleState) for r in X.query.order_by(X.id)]


def test_arena_errors_leave_the_ledger_alone(monkeypatch):
    db.session.add(M.RuleSubBook(bot_key="rule_us_lead", sub_key="us", cash_krw=12345.0, holdings_json=json.dumps({"main": {"AAA": [3, 100., 0]}, "dips": {}, "extra": {"as_of": DAY}})))
    P2.t1("AAA", 100), P2.t1("BBB", 100)
    give(LEAD, "BBB")
    ledger("rule_us_lead", "us", [buy("AAA"), sell("BBB")])
    ledger("rule_us_lead", "us", [], check=DAY, day=NEXT)
    before = _book_dump()
    boom = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("아레나 고장"))
    for name in ("place_order", "instrument", "cancel_order", "equity_krw", "create_lab_agent"):
        with monkeypatch.context() as m:
            m.setattr(EX, name, boom)
            run(4, 200)
        assert _book_dump() == before, name
    run(5, 200)
    assert _book_dump() == before and {j.status for j in jobs()} == {"filled"}


def test_scheduler_survives_a_broken_hook(monkeypatch):
    calls = []
    monkeypatch.setitem(EX.D, "after_tick", lambda: calls.append(1) or 1 / 0)
    EX.scheduler_tick()
    assert calls == [1]


def test_rule_side_never_calls_the_arena():
    for f in ("rule_core", "rule_book", "intraday_rule", "rule_trader", "rule_data", "rule_launch", "rule_volume", "rule_view"):
        with open(os.path.join(ROOT, "bots", f + ".py"), encoding="utf-8") as h:
            s = h.read()
        assert "lab_rules" not in s and "arena_exchange" not in s, f


def test_rule_tests_pass_with_broken_arena(tmp_path):
    """아레나 원장과 lab_rules 를 모두 망가뜨린 채 tests/test_rule_* 전부"""
    (tmp_path / "broken_arena.py").write_text(
        "import services.arena_exchange as EX, services.lab_rules as LR\n"
        "def boom(*a, **k): raise RuntimeError('아레나 고장')\n"
        "for m, names in ((EX, ('place_order', 'process_ticker', 'cancel_order', 'create_lab_agent', 'equity_krw')), (LR, ('tick', 'scan', 'work', 'diffs'))):\n"
        "    for n in names: setattr(m, n, boom)\n", encoding="utf-8")
    files = sorted(f"tests/{f}" for f in os.listdir(os.path.join(ROOT, "tests")) if f.startswith("test_rule_") and f.endswith(".py"))
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(tmp_path), ROOT]), **{k + "_SCHEDULER": "0" for k in ("ARENA", "BOT", "SECTORMAP", "SCREENER", "TRENDS")})
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-W", "ignore", "-p", "broken_arena", *files], cwd=ROOT, env=env, capture_output=True, text=True, timeout=300)
    assert r.returncode == 0 and " passed" in r.stdout and len(files) >= 6, r.stdout[-2000:] + r.stderr[-1000:]


# ── 7. 일일 괴리 · 끄기 ─────────────────────────────────────────────────
def test_daily_diff():
    P2.t1("AAA", 101), P2.t1("BBB", 98), P2.t1("CCC", 100)
    give(UDAY, "BBB", 100)
    ledger("rule_us_intraday", "day", [sell("BBB", 100.), buy("AAA", 100.), buy("DDD", 100.), sell("EEE", why="상장폐지")], eq=5e7)       # DDD 는 시세가 없음
    run(4)
    assert not M.LabRuleDailyDiff.query.count()                          # 장 마감 계산 전
    db.session.add(M.RuleSubBook(bot_key="rule_us_intraday", sub_key="day", cash_krw=3e7,
                                 holdings_json=json.dumps({"main": {"AAA": [70, 110., 0], "DDD": [70, 100., 0]}, "dips": {}, "extra": {"as_of": DAY}})))
    ledger("rule_us_intraday", "day", [], check=DAY, day=NEXT, eq=50_500_000, cash=30_000_000)
    CLOCK["t"] = et(17, 0)
    run(2)
    r = M.LabRuleDailyDiff.query.filter_by(rule_book=UDAY).one()
    assert (r.trade_date, r.ledger_return_pct, r.ledger_cash_krw, r.ledger_positions, r.arena_positions) == (DAY, 1.0, 3e7, 2, 1)
    assert (r.filled_count, r.unfilled_count, r.unfilled_pct) == (2, 1, 33.33) and r.avg_gap_bps == pytest.approx((100 + 200) / 2)
    a, q = agent(UDAY), P2.pos(agent(UDAY), "AAA").qty
    w = P2.wallet(a)
    cash = int(w.krw_cash) + float(w.usd_cash) * 1300
    assert r.arena_cash_krw == pytest.approx(cash, abs=1) and r.arena_return_pct == pytest.approx(((cash + q * 110 * 1300) / 5e7 - 1) * 100, abs=1e-3)
    assert r.return_gap_pct == pytest.approx(r.arena_return_pct - 1.0, abs=1e-3)
    run(3)
    assert M.LabRuleDailyDiff.query.count() == 1
    x = job(ticker="DDD")                                                # 뒤늦게 체결되면 그날 줄의 체결 결과도 고쳐짐
    if x.status in LR.OPEN:
        LR._save(x, CLOCK["t"], status="filled", fill_price=100., fill_qty=1)
        assert M.LabRuleDailyDiff.query.one().filled_count == 3


def test_diff_seen_too_late_leaves_arena_side_empty():
    """다음 장이 이미 시작된 뒤에야 본 날은 그날 마감 보유를 알 수 없으므로 비워 둠"""
    LR._agents(CLOCK["t"])
    ledger("rule_us_lead", "us", [buy("AAA")], check=DAY, day=NEXT, status="done", eq=101_000_000)
    CLOCK["t"] = et(10, 0, 16)
    run(1)
    r = M.LabRuleDailyDiff.query.one()
    assert r.ledger_return_pct == 1.0 and r.arena_return_pct is None and r.ledger_positions is None and r.ledger_cash_krw is None


def test_switch_off(monkeypatch):
    P2.t1("AAA", 100)
    ledger("rule_us_lead", "us", [buy("AAA")])
    monkeypatch.setenv("LAB_RULES_ENABLED", "0")
    assert run(3) == [0, 0, 0] and not jobs() and M.ArenaAgent.query.count() == 0
    monkeypatch.setenv("LAB_RULES_ENABLED", "1")
    assert sum(run(3)) == 1 and job().status == "filled"


def test_app_wires_the_hook_and_tables():
    import app
    names = set(M.db.metadata.tables)
    assert app.arena_exchange.D["after_tick"] is app._arena_after_tick and {"lab_rule_cursors", "lab_rule_jobs", "lab_rule_daily_diffs"} <= names
    with app.app.app_context():
        from sqlalchemy import inspect
        assert {"lab_rule_cursors", "lab_rule_jobs", "lab_rule_daily_diffs"} <= set(inspect(app.db.engine).get_table_names())


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
