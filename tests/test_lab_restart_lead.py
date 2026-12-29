"""실적 주도주를 1억으로 새로 시작(services/lab_rules.py restart) — 가짜 시계 · 가짜 시세, 네트워크 없음, 메모리 SQLite.
실행: python -m pytest tests/test_lab_restart_lead.py -q
"""
import json
import os
import sys
import threading
from datetime import date
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_rule_data_phase2 import env  # noqa: F401
from test_rule_trader_phase3 import et, flow, go, kst  # noqa: F401

import bots.rule_data as R
import bots.rule_launch as L
import bots.rule_trader as T
import bots.rule_view as RV
import models as M
import test_arena_exchange_pr2 as P2
from services import arena_exchange as EX, arena_quotes, lab_rules as LR

LEAD, OTHERS, BOOK = "rule_us_lead", ("rule_kr_small", "rule_hybrid"), "rule_us_lead/us"
s = M.db.session


def user(key):
    return M.User.query.filter_by(provider="bot", provider_id=key).one()


def rows(C, *f):
    s.expire_all()
    return [tuple(getattr(r, c.name) for c in C.__table__.columns) for r in C.query.filter(*f).order_by(*C.__table__.primary_key.columns)]


def others():
    """다른 봇의 장부 · 기록 · 계좌"""
    ids = [user(k).id for k in OTHERS]
    return [rows(C, C.bot_key != LEAD) for C in (M.RuleState, M.RuleSubBook, M.RuleSlippageLog)] + [rows(M.AssetSnapshot, M.AssetSnapshot.user_id.in_(ids)),
            rows(M.PaperHolding, M.PaperHolding.user_id.in_(ids)), [user(k).cash_balance for k in OTHERS], rows(M.LabRuleJob, M.LabRuleJob.rule_book != BOOK),
            rows(M.LabRuleCursor, M.LabRuleCursor.rule_book != BOOK), rows(M.ArenaAgent, M.ArenaAgent.rule_book != BOOK)]


def mine():
    """지워질 것 모두"""
    a = M.ArenaAgent.query.filter_by(rule_book=BOOK).one()
    return [rows(C, C.bot_key == LEAD) for C in (M.RuleState, M.RuleSubBook, M.RuleSlippageLog)] + [rows(M.AssetSnapshot, M.AssetSnapshot.user_id == user(LEAD).id),
            rows(M.PaperHolding, M.PaperHolding.user_id == user(LEAD).id), user(LEAD).cash_balance, rows(M.ArenaAgent, M.ArenaAgent.id == a.id),
            rows(M.ArenaWallet, M.ArenaWallet.agent_id == a.id), rows(M.ArenaPosition, M.ArenaPosition.agent_id == a.id)] + [
            rows(C, C.rule_book == BOOK) for C in (M.LabRuleCursor, M.LabRuleJob, M.LabRuleDailyDiff)]


def arena(at, n=1):
    """아레나 순환을 그 시각부터 10초마다 n 번"""
    for i in range(n):
        P2.CLOCK["t"] = at.timestamp() + 10 * i
        for q in P2.QUOTES.values():
            q["trade_ts"] = P2.CLOCK["t"] - 1
        LR.tick()


def marks():
    return M.AiCache.query.filter(M.AiCache.cache_key.like(L.RESTART + "%")).count()


@pytest.fixture
def world(flow, monkeypatch):
    """12-28 에 이미 산 장부가 12-29 아침에 정식이 된 서버"""
    keep = dict(EX.D), dict(LR.D), dict(LR._MEM)
    P2._wire()
    for d in (EX._RATE, EX._COOLDOWN, EX._STOP, EX._S2, EX._GUARD, EX._LIMIT_BASE_VOL, P2.QUOTES, P2.TOSS, P2.BARS, arena_quotes._S1, arena_quotes._LAST):
        d.clear()
    P2.BARS.update({t: (100, 50_000_000) for t in ("AAA", "BBB", "CCC")})
    monkeypatch.delenv("LAB_RULES_ENABLED", raising=False)
    LR.init({"db": M.db, "State": M.RuleState, "SubBook": M.RuleSubBook, "Cursor": M.LabRuleCursor, "Job": M.LabRuleJob, "DailyDiff": M.LabRuleDailyDiff})
    L.init(AiCache=M.AiCache, User=M.User, PaperHolding=M.PaperHolding, engine=SimpleNamespace(_RUN_LOCK=threading.Lock()),
           trader=SimpleNamespace(D={"AssetSnapshot": M.AssetSnapshot}))
    monkeypatch.setattr(T, "RULE_LAUNCH_DATE", "2026-12-29")
    monkeypatch.setitem(L._s, "rec", {"const": "2026-12-29", "date": "2026-12-29", "done": "2026-12-29T06:50+09:00"})
    monkeypatch.setitem(L._s, "mail", float("inf"))                      # 알림은 이 시험에서 안 봄
    monkeypatch.setattr(T, "ON", (LEAD, *OTHERS))
    monkeypatch.setattr(LR, "FRESH", (LEAD,))                             # 조용한 소형주 · 혼합은 test_lab_sync_pr2a.py
    for k in T.RULE_KEYS:
        s.add(M.User(provider="bot", provider_id=k, nickname=k, name=k, cash_balance=1e8))
    s.commit()
    flow["ready"]()
    flow["quotes"].update({t: dict(open=1000., halted=False, upper=1300., lower=700.) for t in flow["kr"]})
    go(flow, kst(27, 19))
    go(flow, kst(28, 9, 10))
    go(flow, kst(28, 19))
    flow["open"] = {"AAA": 101., "BBB": 49.}
    go(flow, et(28, 9, 40))
    for k in T.RULE_KEYS:
        s.add(M.AssetSnapshot(user_id=user(k).id, date=date(2026, 12, 28), total_assets_krw=1e8, cash_krw=1e8, positions_value_krw=0))
        s.add(M.RuleSlippageLog(trade_date="2026-12-28", bot_key=k, ticker="AAA", ref_price=1., price_5m=1., diff_pct=0.))
    s.commit()
    arena(kst(29, 7))                                                     # 아레나 계좌가 생김. 12-28 체결은 따라 하지 않음
    for rb in LR.BOOKS:
        s.add(M.LabRuleCursor(rule_book=rb, check_date="2026-12-24"))
        s.add(M.LabRuleJob(rule_book=rb, check_date="2026-12-24", fill_idx=0, for_date="2026-12-28", market="US", ticker="OLD", side="BUY", status="unfilled",
                           next_retry_at=0, created_at=0, updated_at=0))
        s.add(M.LabRuleDailyDiff(trade_date="2026-12-25", rule_book=rb))
    s.commit()
    go(flow, kst(29, 9, 10))
    assert "calc US" in go(flow, kst(29, 18, 5))                          # 오늘 계산은 이미 끝남(점검일이 아니라 살 것이 없음)
    b = T.load_book(LEAD, "us")
    assert set(b.main) == {"AAA", "BBB"} and not b.buy and not M.ArenaPosition.query.count() and "calc US" not in go(flow, kst(29, 18, 10))
    yield flow
    for m, old in zip((EX.D, LR.D, LR._MEM), keep):
        m.clear()
        m.update(old)


def test_restart_then_both_buy_the_same_names_that_night(world, monkeypatch):
    flow, rest, before = world, others(), mine()
    arena(kst(29, 20))
    # 비움
    a = M.ArenaAgent.query.filter_by(rule_book=BOOK).one()
    assert others() == rest
    assert not any(C.query.filter(C.bot_key == LEAD).count() for C in (M.RuleState, M.RuleSubBook, M.RuleSlippageLog))
    assert not any(C.query.filter(C.rule_book == BOOK).count() for C in (M.LabRuleCursor, M.LabRuleJob, M.LabRuleDailyDiff))
    u = user(LEAD)
    assert u.cash_balance == 1e8 and not M.PaperHolding.query.filter_by(user_id=u.id).count() and not M.AssetSnapshot.query.filter_by(user_id=u.id).count()
    assert a.attempt_no == 2 and M.ArenaWallet.query.get(a.id).krw_cash == 100_000_000
    # 보관
    r = M.AiCache.query.filter_by(cache_key=f"{L.RESTART}{LEAD}:backup").one()
    z = json.loads(r.payload_json)
    assert r.expires_at is None and [x["orders_json"] for x in z["State"]] == [x[3] for x in before[0]] and z["SubBook"][0]["holdings_json"] == before[1][0][4]
    assert {k: len(v) for k, v in z.items() if k != "at"} == dict(State=2, SubBook=1, Slip=1, AssetSnapshot=1, Cursor=1, Job=1, DailyDiff=1, ArenaWallet=1, ArenaPosition=0)
    # 다시 계산: 빈 장부로 새로 뽑음. 다른 봇은 다시 계산하지 않음
    flow["rank"] = ["CCC", "AAA"]
    assert go(flow, kst(29, 20, 1)) == ["calc US"] and others() == rest
    b = T.load_book(LEAD, "us")
    assert b.buy == ["CCC", "AAA"] and b.extra["as_of"] == "2026-12-28" and not b.main and b.cash == 1e8
    # 그날 밤: 장부 매수 → 아레나 주문 → 체결
    flow["open"] = {"AAA": 101., "BBB": 49., "CCC": 20.}
    assert "open US" in go(flow, et(29, 9, 37))
    P2.t1("AAA", 101), P2.t1("CCC", 20)
    arena(et(29, 9, 38), 12)
    s.expire_all()
    assert set(T.load_book(LEAD, "us").main) == {"AAA", "CCC"} == {p.ticker for p in M.ArenaPosition.query.filter_by(agent_id=a.id)}
    assert {(j.ticker, j.for_date, j.status) for j in M.LabRuleJob.query.filter_by(rule_book=BOOK)} == {("AAA", "2026-12-29", "filled"), ("CCC", "2026-12-29", "filled")}
    # 화면: 시작일은 새로 시작한 날, 0% 는 1억. 다른 봇은 그대로
    line = lambda k: [(r.check_date, json.loads(r.orders_json)) for r in M.RuleState.query.filter_by(bot_key=k).order_by(M.RuleState.check_date)]
    assert L.restarted(LEAD) and RV._begin(line(LEAD), True) == ("2026-12-28", "2026-12-29") and line(LEAD)[0][1]["us"]["eq"] == 1e8
    assert not L.restarted("rule_hybrid") and RV._begin(line("rule_hybrid"))[1] == "2026-12-28"


def test_only_once(world):
    arena(kst(29, 20))
    assert marks() == 2
    go(world, kst(29, 20, 1))
    kept = mine()
    arena(kst(29, 20, 5), 3)
    LR.init({})                                                           # 서버가 다시 켜짐
    arena(kst(29, 20, 10))
    arena(kst(30, 19))
    assert marks() == 2 and mine()[:7] == kept[:7] and M.ArenaAgent.query.filter_by(rule_book=BOOK).one().attempt_no == 2


@pytest.mark.parametrize("late, then", [(kst(29, 22), kst(30, 18)), (kst(29, 23, 40), kst(30, 18)), (kst(29, 17, 59), kst(29, 18)), (kst(30, 3), kst(30, 21, 59))])
def test_only_between_six_and_ten_in_the_evening(world, late, then):
    old = mine()[:2]
    arena(late)
    assert not marks() and mine()[:2] == old
    arena(then)
    assert marks() == 2 and not M.RuleState.query.filter_by(bot_key=LEAD).count()


@pytest.mark.parametrize("where", ["mirror", "reset", "commit"])
def test_failure_rolls_everything_back_and_tries_again(world, monkeypatch, where):
    old, rest = mine(), others()

    def boom(*a, **k):
        raise RuntimeError("고장")
    with monkeypatch.context() as m:
        if where == "commit":                                             # 초기화까지 다 하고 저장하는 순간
            m.setattr(EX, "M", lambda n, f=EX.M: boom if n == "ArenaJournal" else f(n))
        else:
            m.setattr(*((L, "_mirror") if where == "mirror" else (EX, "reset_lab_agent")), boom)
        arena(kst(29, 20))
        assert mine() == old and others() == rest and not marks()
        assert not R._LOCK.locked() and not L.D["engine"]._RUN_LOCK.locked()
    arena(kst(29, 20, 1))                                                 # 5분은 쉬고
    assert not marks()
    arena(kst(29, 20, 6))
    assert marks() == 2 and mine()[5] == 1e8


@pytest.mark.parametrize("which", ["rules", "bots", "not switched", "off"])
def test_waits(world, monkeypatch, which):
    """장부 계산 · 옛 봇 배치와 겹치거나, 전환 전이거나, 따라 하기를 꺼 두었으면 안 함"""
    lock = {"rules": R._LOCK, "bots": L.D["engine"]._RUN_LOCK}.get(which)
    with monkeypatch.context() as m:
        if lock:
            lock.acquire()
        elif which == "off":
            m.setenv("LAB_RULES_ENABLED", "0")
        else:
            m.setitem(L._s, "rec", {"const": "2026-12-29", "date": "2026-12-29"})
        arena(kst(29, 20))
        assert not marks() and M.RuleState.query.filter_by(bot_key=LEAD).count() == 2
        if lock:
            lock.release()
    arena(kst(29, 20, 1))
    assert marks() == 2
