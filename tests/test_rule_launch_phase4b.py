"""실험실 전환(bots/rule_launch.py) — 가짜 시계로 시작 전날부터 돌림. 네트워크 없음, 메모리 SQLite.
실행: python -m pytest tests/test_rule_launch_phase4b.py -q
"""
import json
import os
import shutil
import subprocess
import sys
import threading
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_rule_data_phase2 import env  # noqa: F401
from test_rule_trader_phase3 import et, flow, intra, kst  # noqa: F401

import app as A
import bots.bot_engine as BE
import bots.bot_report as BR
import bots.bot_scalp as BS
import bots.bot_trader as BT
import bots.rule_data as R
import bots.rule_launch as L
import bots.rule_trader as T
import bots.rule_view as RV
import market.splits as SP
import models as M
import services.notifier as N

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
S, U, PH, P = M.AiSignal, M.User, M.PaperHolding, M.BotPosition
q = lambda C, **k: C.query.filter_by(**k)


class Cache:
    def __init__(s): s.d = {}
    def get(s, k, use_mem=True): return (s.d[k], None) if k in s.d else None
    def put(s, k, t, c, v, *a, **kw): s.d[k] = json.loads(json.dumps(v, default=str))
    def invalidate(s, k): s.d.pop(k, None)


def bars(day, *px):
    """day 에 끝나는 일봉"""
    i = pd.bdate_range(end=day, periods=len(px))
    return pd.DataFrame({k: list(map(float, px)) for k in ("Open", "High", "Low", "Close")} | {"Volume": 1e6}, index=i)


def signal(key, t, market, status="ACTIVE", px=100., **k):
    s = S(strategy_key=key, ticker=t, name=t, market=market, side="BUY", signal_date=date(2026, 12, 23), price_at_signal=px, entry_price=px, status=status,
          fill_price=px if status == "ACTIVE" else None, filled_date=date(2026, 12, 24) if status == "ACTIVE" else None, evidence_json=json.dumps(dict(weight=.1)), **k)
    M.db.session.add(s)
    return s


@pytest.fixture
def world(intra, monkeypatch):
    """옛 봇 다섯이 돌고 있는 서버 + 숨겨 돌리는 새 봇 다섯"""
    keep = [(m.D, dict(m.D)) for m in (BE, BT, BR, N, SP)]
    kv = Cache()
    px = {"MSFT": 480., "005930.KS": 1100.}
    BE.D.update(ai_cache=kv, db=A.db, AiSignal=S, BotStrategy=M.BotStrategy, AiStockAssessment=M.AiStockAssessment)      # 다른 시험이 바꿔 둔 것도 되돌려 놓고 시작
    BT.D.update(ai_cache=kv, price=lambda t: px.get(t), fx=lambda: 1400., breadth=None, macro_cached=None, bull=None, alert_owner=None)
    BR.D.update(ai_cache=kv)
    N.D.update(webpush=None)
    monkeypatch.setattr(BE, "RETIRED_KEYS", BE.RETIRED_KEYS)
    monkeypatch.setattr(T, "ON", T.RULE_KEYS)
    # 미국은 그 뒤에 시간외 값이 든 봉이, 한국은 거래정지로 오래된 봉이 섞여 있음
    z = dict(intra, kv=kv, px=px, bars={"MSFT": bars("2026-12-29", 500, 490, 999), "005930.KS": bars("2026-12-28", 1000, 1200)}, asked=[])
    monkeypatch.setattr(BE, "download_daily", lambda names, **k: z["asked"].append(names) or {t: z["bars"][t] for t in names if t in z["bars"]})
    BE.seed_strategies()
    BT.ensure_accounts()
    signal("aggressive_momentum", "MSFT", "US", px=500.)
    signal("intraday_scalp", "005930.KS", "KR", px=1000.)
    M.db.session.commit()
    BT.sync()
    signal("baseline_quant", "MSFT", "US", "PENDING")
    M.db.session.add(U(id=900, provider="google", provider_id="x", nickname="사람", name="사람"))
    M.db.session.add(M.UserSignalSubscription(user_id=900, strategy_keys="aggressive_momentum,intraday_scalp", enabled=True))
    M.db.session.commit()
    assert q(P, status="OPEN").count() == 2
    L.init(AiCache=M.AiCache, User=U, PaperHolding=PH, BotStrategy=M.BotStrategy, AiSignal=S, BotPosition=P, Sub=M.UserSignalSubscription,
           engine=BE, trader=BT, scalp=BS, report=BR, notifier=N, last_price=lambda ts: {})
    monkeypatch.setattr(T, "RULE_LAUNCH_DATE", "2026-12-29")
    yield z
    for d, old in keep:
        d.clear()
        d.update(old)


def us_batch(day="2026-12-28"):
    """그날 미국 장 마감 배치가 끝난 자국"""
    for k in ("bot_lock:US:", "bot_run:US:"):
        M.db.session.add(M.AiCache(cache_key=k + day, cache_type="x", payload_json="{}"))
    M.db.session.commit()


def tick(now, most=40):
    """그 시각에 할 일이 없을 때까지. → 한 일의 이름"""
    out = []
    for _ in range(most):
        R._mem["retry"].clear()
        L._s["mail"] = 0
        x = T.urgent(now) or T.calc(now)
        if not x or out[-3:] == [x[0]] * 3 and "mail" not in x[0]:
            break
        out.append(x[0])
        x[1]()
    return out


def reboot():
    """서버가 다시 켜짐: 메모리만 비움"""
    M.db.session.rollback()
    T._memo.clear()
    BE.RETIRED_KEYS = ("conservative_value", "balanced_swing")
    L.init()
    L.boot()
    BE.seed_strategies()
    BT.ensure_accounts()


def formal():
    return sum(q_.count() for q_ in (C.query.filter(C.bot_key.in_(T.RULE_KEYS)) for C in (M.RuleState, M.RuleSubBook, M.RuleSlippageLog)))


def ledgers(pre):
    """장부 세 표의 모든 칸(이름은 앞머리를 떼고)"""
    M.db.session.expire_all()
    return [sorted(tuple(getattr(x, c.name).removeprefix(pre) if c.name == "bot_key" else getattr(x, c.name) for c in C.__table__.columns)
                   for C_ in (C,) for x in C_.query.filter(C_.bot_key.in_([pre + k for k in T.RULE_KEYS]))) for C in (M.RuleState, M.RuleSubBook, M.RuleSlippageLog)]


def first_day(world):
    """12-27(일) 저녁 첫 계산 → 12-28 한국 · 미국 매매까지. 숨긴 장부"""
    M.RuleState.query.delete()                       # 준비하느라 만든 23일 줄을 지우고 처음부터
    M.RuleSubBook.query.delete()
    M.db.session.commit()
    T._memo.clear()
    assert {"calc KR", "calc US"} <= set(tick(kst(27, 19)))
    world["quotes"].update({t: dict(open=1000., halted=False, upper=1300., lower=700.) for t in world["kr"]})
    world["open"].update({"AAA": 101., "BBB": 52.})
    tick(kst(28, 9, 10))
    tick(kst(28, 13, 2))
    tick(kst(28, 15, 12))
    tick(kst(28, 15, 50))
    assert "calc KR" in tick(kst(28, 19))
    for at in (et(28, 9, 40), et(28, 15, 50), et(28, 16, 21)):
        tick(at)
    M.db.session.add(M.RuleSlippageLog(trade_date="2026-12-28", bot_key="dry:rule_us_lead", ticker="ZZZ", ref_price=1.25, price_5m=1.5, diff_pct=20.))
    M.db.session.commit()


def same_as_books():
    """계좌 = 장부 (현금 · 종목 · 주수)"""
    for key in T.RULE_KEYS:
        u, B = q(U, provider="bot", provider_id=key).one(), [T.load_book(key, s) for s in T.BOOKS[key]]
        have = {}
        for b in B:
            for t, p in {**b.main, **b.dips}.items():
                have[t] = have.get(t, 0) + p[0]
        assert u.cash_balance == sum(b.cash for b in B) and {h.ticker: h.quantity for h in q(PH, user_id=u.id)} == have, key


def untouched():
    """아직 아무것도 안 바뀐 옛 봇"""
    assert not L.launched() and not q(M.BotStrategy, kind="rule").count() and q(P, status="OPEN").count() == 2 and q(S, status="PENDING").count() == 1
    assert {x.key for x in q(M.BotStrategy, enabled=True)} == set(L.OLD) and not set(L.OLD) & set(BE.RETIRED_KEYS)


# ── 날짜가 비어 있을 때 ──────────────────────────────────────────────────
def test_empty_date_does_nothing(world, monkeypatch):
    monkeypatch.setattr(T, "RULE_LAUNCH_DATE", None)
    reboot()
    for at in (kst(28, 19), kst(29, 7), kst(29, 9, 10), et(29, 9, 40)):
        assert not any("launch" in x for x in tick(at))
    untouched()
    assert T.launch_day() is None and not q(M.AiCache, cache_key=L.KEY).count() and M.RuleSubBook.query.count() and not formal()


# ── 차례대로 ─────────────────────────────────────────────────────────────
def test_two_days_around_the_launch(world):
    before = {k: BT.equity(BT.bot_users()[k])[1] for k in L.OLD}
    tick(kst(28, 17))
    assert T.launch_day() == "2026-12-29" and "calc KR" in tick(kst(28, 19)) and not formal()       # 전날 저녁에도 정식 장부는 만들지 않음
    tick(et(28, 9, 40))
    untouched()
    assert "launch switch" not in tick(kst(29, 6, 20)) and "배치" in L.status()["waiting"]        # 미국 배치가 끝나기 전
    us_batch()
    assert BE._RUN_LOCK.acquire(blocking=False) and L.step(kst(29, 6, 50))[1]() == 0               # 옛 봇이 일하는 중이면 기다림
    BE._RUN_LOCK.release()
    untouched()
    assert "launch switch" in tick(kst(29, 6, 50)) and L.launched() and "launch switch" not in tick(kst(29, 6, 55))
    # 옛 봇: 마지막 정규장 종가로 닫고 끔. 계좌와 기록은 남음
    a, b, c = S.query.order_by(S.id)
    assert (a.status, a.exit_price, a.exit_date) == ("TIME_STOP", 490., date(2026, 12, 28)) and (b.exit_price, c.status) == (1200., "CANCELLED")
    assert json.loads(a.evidence_json)["exit_reason"] == "RETIRE_EXIT" and not q(P, status="OPEN").count()
    users = BT.bot_users()
    assert not PH.query.filter(PH.user_id.in_([users[k].id for k in L.OLD])).count() and users["intraday_scalp"].cash_balance > before["intraday_scalp"]
    assert not {x.key for x in q(M.BotStrategy, enabled=True)} & set(L.OLD) and not BE.load_strategies() and not M.Notification.query.count()
    z = json.loads(q(M.AiCache, cache_key=L.ARCHIVE).one().payload_json)
    assert "마감" in z["note"] and set(z["bots"]) == set(L.OLD) and z["bots"]["aggressive_momentum"]["open"][0]["status"] == "ACTIVE" and "preregistered" in z["veto"]
    assert z["bots"]["aggressive_momentum"]["holdings"] and q(M.AiCache, cache_key=L.ARCHIVE).one().expires_at is None
    # 새 봇: 카드 순서, 1억
    rows = M.BotStrategy.query.filter_by(kind="rule").order_by(M.BotStrategy.id).all()
    assert [x.name for x in rows] == list(T.NAMES.values()) and {users[x.key].cash_balance for x in rows} == {1e8} and not M.RuleSubBook.query.filter(M.RuleSubBook.bot_key.like("dry:%")).count() and users["rule_kr_small"].nickname == "조용한 소형주 봇"
    same_as_books()
    # 한국 시가 → 저녁 계산 → 미국 시가
    world["quotes"].update({t: dict(open=1000., halted=False, upper=1300., lower=700.) for t in world["kr"]})
    assert "open KR" in tick(kst(29, 9, 10))
    assert q(PH, user_id=users["rule_kr_small"].id).count() == 2
    same_as_books()
    tick(kst(29, 13, 2))
    tick(kst(29, 15, 12))
    tick(kst(29, 15, 50))
    same_as_books()
    assert q(PH, user_id=users["rule_kr_intraday"].id).count() == 1
    assert "calc US" in tick(kst(29, 19)) and T.load_book("rule_us_lead", "us").extra["as_of"] == "2026-12-28"
    world["open"].update({"AAA": 100., "BBB": 50.})
    tick(et(29, 9, 40))
    tick(et(29, 15, 50))
    same_as_books()
    tick(et(29, 16, 21))
    assert {r.bot_key for C in (M.RuleState, M.RuleSubBook) for r in C.query} == set(T.RULE_KEYS)
    tick(kst(30, 9, 40))
    tick(kst(30, 19))
    same_as_books()
    rep = T.report()                                 # 확인 화면은 정식 장부와 전환 결과를
    assert rep["launch"]["done"] and rep["launch"]["result"] == dict(closed=2, cancelled=1) and rep["days"][0]["day"] >= "2026-12-29" and {x["start"] for x in rep["books"]} == {1e8, 5e7}


def test_both_parts_holding_the_same_name_become_one_row(world):
    tick(kst(28, 19))
    us_batch()
    tick(kst(29, 7))
    tick(kst(29, 19))
    B = [T.load_book("rule_us_intraday", s) for s in ("day", "earn")]
    for b, n, px in zip(B, (10, 30), (100., 200.)):
        b.main["AAA"] = [n, px, 0]
        b.extra["cost"]["AAA"] = [n, px]
        b.cash -= n
        T.save_book(b)
    T._commit(B)
    same_as_books()
    h = q(PH, user_id=BT.bot_users()["rule_us_intraday"].id).one()
    assert (h.quantity, h.purchase_price, h.name, h.currency) == (40, 175., "AAA Inc", "USD") and L.holding("AAA") == [("rule_us_intraday", 40, 175., None)]


# ── 안전장치 ─────────────────────────────────────────────────────────────
def postponed(to):
    assert T.launch_day() == to and not L.launched() and not formal()
    untouched()


def test_crash_in_the_middle_starts_over(world, monkeypatch):
    first_day(world)
    us_batch()
    book = ledgers("dry:")
    cash = {k: u.cash_balance for k, u in BT.bot_users().items()}
    for mod, name in ((BT, "sync"), (BT, "ensure_accounts"), (L, "_rename"), (L, "_mirror"), (L, "_past")):         # 판 뒤 · 새 계좌를 만들다 · 장부 이름을 바꾼 뒤 · 계좌를 맞춘 뒤 · 자산 기록 뒤에 꺼짐
        real = getattr(mod, name)

        def boom(*a):
            real(*a)
            raise KeyboardInterrupt
        with monkeypatch.context() as m:
            m.setattr(mod, name, boom)
            with pytest.raises(KeyboardInterrupt):
                tick(kst(29, 7))
        reboot()
        untouched()
        assert not formal() and ledgers("dry:") == book and not M.AssetSnapshot.query.filter(M.AssetSnapshot.date == date(2026, 12, 24)).count()
        assert cash == {k: u.cash_balance for k, u in BT.bot_users().items()} and not q(M.AiCache, cache_key=L.ARCHIVE).count() and BT.D["db"] is A.db
        assert BE._RUN_LOCK.acquire(blocking=False) is True and BE._RUN_LOCK.release() is None
    tick(kst(29, 7, 5))
    assert L.launched() and M.Transaction.query.filter_by(type="sell").count() == 2 and ledgers("") == book
    reboot()                                         # 끝난 뒤에는 다시 켜져도 꺼진 채, 다시 하지 않음
    assert L.launched() and not BE.load_strategies() and not {x.key for x in q(M.BotStrategy, enabled=True)} & set(L.OLD) and not any("launch" in x for x in tick(kst(29, 7, 10)))
    same_as_books()


def test_failed_korean_calculation_postpones(world):
    R.save_state(kr_day="2026-12-20")
    tick(kst(28, 19))
    us_batch()
    assert tick(kst(29, 8, 40)) == [] and "한국 첫 주문이 없음" in L.status()["waiting"] and "종목 목록" in L.status()["waiting"]
    assert "launch plan" in tick(kst(29, 8, 50))
    postponed("2026-12-30")
    assert "한국 첫 주문이 없음" in L.status()["log"][-1][2]
    R.save_state(kr_day="2026-12-31")
    tick(kst(29, 9, 1))
    assert "정식" not in json.dumps([r.orders_json for r in M.RuleState.query], ensure_ascii=False)
    tick(kst(29, 19))                                # 저녁에 새 날짜로 다시 준비
    us_batch("2026-12-29")
    assert "launch switch" in tick(kst(30, 7)) and L.launched() and T.launch_day() == "2026-12-30"
    assert {u.cash_balance for k, u in BT.bot_users().items() if k in T.RULE_KEYS} == {1e8}
    same_as_books()


def test_failed_switch_postpones_past_a_holiday(world, monkeypatch):
    monkeypatch.setattr(T, "RULE_LAUNCH_DATE", "2026-12-30")
    world["bars"].clear()                            # 종가를 못 받음
    tick(kst(29, 19))
    us_batch("2026-12-29")
    with pytest.raises(RuntimeError):
        tick(kst(30, 7))
    M.db.session.rollback()
    untouched()
    tick(kst(30, 8, 50))
    postponed("2027-01-04")                          # 12-31 은 한국이, 1-1 은 둘 다 쉼
    assert "종가를 못 받음" in L.status()["log"][-1][2]


@pytest.mark.parametrize("const, now, to", [("2026-12-15", kst(28, 9), "2026-12-29"), ("2026-12-29", kst(29, 8, 50), "2026-12-30"), ("2026-12-29", kst(29, 11), "2026-12-30"),
                                            ("2026-12-29", et(29, 11), "2027-01-04"), ("2026-12-31", kst(28, 11), "2027-01-04"), ("2026-12-30", kst(28, 11), "2026-12-30")])
def test_dates_that_arrive_late(world, monkeypatch, const, now, to):
    """지난 때 · 장중에 병합 · 쉬는 날. 바로 바뀌지 않음 (et(29, 11) 은 한국의 30일 새벽 1시라 30일)"""
    monkeypatch.setattr(T, "RULE_LAUNCH_DATE", const)
    us_batch()
    tick(now)
    postponed("2026-12-30" if now == et(29, 11) else to)


@pytest.mark.parametrize("at", [kst(29, 3), kst(29, 6, 30), kst(29, 8, 29), kst(29, 8, 49)])
def test_deployed_on_the_morning_itself(world, monkeypatch, at):
    """당일 아침에 날짜가 배포돼도 그날 바꿈"""
    monkeypatch.setattr(T, "RULE_LAUNCH_DATE", None)
    first_day(world)
    us_batch()
    book = ledgers("dry:")
    monkeypatch.setattr(T, "RULE_LAUNCH_DATE", "2026-12-29")
    reboot()
    tick(at)
    assert T.launch_day() == "2026-12-29" and L.launched() == (at >= kst(29, 6))
    tick(max(at, kst(29, 6, 30)))
    assert L.launched() and T.launch_day() == "2026-12-29" and ledgers("") == book
    same_as_books()


def test_the_book_goes_on_after_the_switch(world, monkeypatch):
    """전환 앞뒤의 장부는 이름만 다르고 원 단위까지 같음. 그 뒤 첫 매매는 전환하지 않았을 때와 같음"""
    first_day(world)
    us_batch()
    book, shown = ledgers("dry:"), []
    view = lambda: shown.append([{**RV._load(), "bots": {k: (v["rows"], v["now"], v["series"]) for k, v in RV._load()["bots"].items()}}, {s: json.dumps(RV.detail(s), sort_keys=True) for s in RV.SLUG}, RV.overview()])
    for k, v in dict(prices=lambda ts: dict.fromkeys(ts, 100.), history=lambda s_, n: [dict(date=d, close=c) for d, c in (("2026-12-24", 100.), ("2026-12-28", 101.))], colors={}).items():
        monkeypatch.setitem(RV.D, k, v)
    monkeypatch.setattr(RV, "_today", lambda: "2026-12-29")
    RV._memo.clear()
    view()
    b = {x["id"]: x for x in shown[0][2]["bots"]}
    assert {x["start"] for x in b.values()} == {"2026-12-28"} and all(x["index"]["data"][0][0] == "2026-12-28" for x in b.values())
    assert [b[k]["data"][0][0] for k in ("kr-small", "us-lead")] == ["2026-12-28", "2026-12-29"]        # 미국은 28일 종가 계산이 29일 저녁이라 아직 지금 값만
    assert b["us-lead"]["index"]["data"][0][1] == 2.01 and all(list(x["months"]) == ["2026-12"] for x in shown[0][2]["monthly"]["rows"])
    M.db.session.commit()
    keep = [(C, [{c.name: getattr(x, c.name) for c in C.__table__.columns} for x in C.query]) for C in (M.RuleState, M.RuleSubBook)]
    assert "launch switch" in tick(kst(29, 7)) and L.launched()
    assert ledgers("") == book and not M.RuleState.query.filter(M.RuleState.bot_key.like("dry:%")).count()
    lead = T.load_book("rule_us_lead", "us")
    assert lead.main["AAA"][0] and lead.extra["cost"]["AAA"][1] == 101. and lead.extra["bought"]["AAA"] == "2026-12-28" and lead.cash < 1e8 and lead.extra["next"] > "2027"
    same_as_books()
    assert q(PH, user_id=BT.bot_users()["rule_us_lead"].id).count() == 2
    view()
    assert shown[1][:2] == shown[0][:2] and {**shown[1][2], "preview": True} == shown[0][2]        # 화면의 값도 그대로
    # 자산 기록: 처음 돈(12-24) 부터 이어짐
    u = BT.bot_users()["rule_kr_small"]
    past = {a.date: a for a in q(M.AssetSnapshot, user_id=u.id)}
    e = json.loads(q(M.RuleState, bot_key="rule_kr_small", check_date="2026-12-28").one().orders_json)["kr"]
    assert past[date(2026, 12, 24)].total_assets_krw == 1e8 == past[date(2026, 12, 24)].cash_krw and past[date(2026, 12, 28)].total_assets_krw == e["eq"]

    def play():
        world["quotes"].update({t: dict(open=1010., halted=False, upper=1300., lower=700.) for t in world["kr"]})
        for at in (kst(29, 9, 10), kst(29, 13, 2), kst(29, 15, 12), kst(29, 15, 50), kst(29, 19), et(29, 9, 40), et(29, 15, 50), et(29, 16, 21)):
            tick(at)
        z = [(r_.bot_key.removeprefix("dry:"), r_.sub_key, r_.cash_krw, r_.holdings_json) for r_ in M.RuleSubBook.query.order_by(M.RuleSubBook.id)]
        return z, [{k: {a: b for a, b in v.items() if a != "real"} for k, v in json.loads(r_.orders_json).items()} for r_ in M.RuleState.query.order_by(M.RuleState.bot_key, M.RuleState.check_date)]
    mine = play()
    same_as_books()
    assert mine[0][0][2:] and any(e_["for"] == "2026-12-29" and e_["fills"] for x in mine[1] for e_ in x.values()) and not M.RuleSubBook.query.filter(M.RuleSubBook.bot_key.like("dry:%")).count()
    for C, rows in keep:                             # 같은 장부로, 전환하지 않은 세상을 다시 돌림
        C.query.delete()
        M.db.session.add_all(C(**x) for x in rows)
    M.db.session.commit()
    monkeypatch.setattr(T, "RULE_LAUNCH_DATE", None)
    monkeypatch.setitem(L._s, "rec", {})
    monkeypatch.setattr(L, "rec", lambda: {})
    T._memo.clear()
    assert play() == mine


def test_missed_morning_keeps_trading_and_tries_again(world):
    """그날 시간을 넘기면 숨긴 장부는 쉬지 않고 매매하고, 다음 날 아침 그 장부 그대로 바꿈"""
    first_day(world)
    assert tick(kst(29, 8, 40)) == [] and "launch plan" in tick(kst(29, 8, 50))       # 미국 배치가 안 끝남
    postponed("2026-12-30")
    tick(kst(29, 9, 10))
    tick(kst(29, 13, 2))
    tick(kst(29, 15, 12))
    tick(kst(29, 15, 50))
    e = T.entry("dry:rule_kr_intraday", "2026-12-28")[1]["day"]
    assert [x[1] for x in e["fills"]].count("사기") and e["status"] != "skip" and T.entry("dry:rule_kr_small", "2026-12-28")[1]["kr"]["status"] == "done"
    assert {"calc KR", "calc US"} <= set(tick(kst(29, 19)))
    for at in (et(29, 9, 40), et(29, 15, 50), et(29, 16, 21)):
        tick(at)
    assert T.entry("dry:rule_us_lead", "2026-12-28")[1]["us"]["status"] == "done" and not formal()
    untouched()
    us_batch("2026-12-29")
    book = ledgers("dry:")
    reboot()
    assert "launch switch" in tick(kst(30, 7)) and L.launched() and T.launch_day() == "2026-12-30" and ledgers("") == book
    same_as_books()


def test_a_leftover_formal_book_stops_the_switch(world):
    first_day(world)
    us_batch()
    M.db.session.add(M.RuleState(bot_key="rule_us_lead", check_date="2026-12-01", orders_json="{}"))
    M.db.session.commit()
    with pytest.raises(RuntimeError, match="이미 있음"):
        tick(kst(29, 7))
    M.db.session.rollback()
    untouched()
    assert "이미 있음" in L.status()["waiting"]


def test_server_down_all_morning(world):
    tick(kst(28, 19))
    us_batch()
    reboot()
    tick(kst(29, 10))
    postponed("2026-12-30")
    assert "서버가 쉼" in L.status()["log"][-1][2]


def test_server_down_for_a_whole_day(world):
    """하루를 통째로 놓치고 다음 날 아침에 켜지면 그날 바로"""
    first_day(world)
    tick(kst(29, 19))
    us_batch("2026-12-29")
    reboot()
    tick(kst(30, 7))
    assert L.launched() and T.launch_day() == "2026-12-30"


@pytest.mark.parametrize("at", [kst(28, 22), kst(29, 6, 30)])
def test_clearing_the_date_again(world, monkeypatch, at):
    """전환 전에 날짜를 비우면 없던 일. 숨긴 장부는 그대로 매매를 이어 감"""
    first_day(world)
    tick(at)
    book = ledgers("dry:")
    monkeypatch.setattr(T, "RULE_LAUNCH_DATE", None)
    reboot()
    us_batch()
    tick(kst(29, 7))
    untouched()
    assert T.launch_day() is None and not q(M.AiCache, cache_key=L.KEY).count() and not formal() and ledgers("dry:") == book
    tick(kst(29, 9, 10))
    assert T.entry("dry:rule_kr_small", "2026-12-28")[1]["kr"]["status"] == "done"


# ── 함께 바뀌는 곳 ───────────────────────────────────────────────────────
@pytest.fixture
def after(world):
    tick(kst(28, 19))
    us_batch()
    tick(kst(29, 7))
    world["quotes"].update({t: dict(open=1000., halted=False, upper=1300., lower=700.) for t in world["kr"]})
    return world


def test_one_message_a_day_only_for_those_who_chose(after):
    M.db.session.add_all([U(id=1901, provider="google", provider_id="y"), U(id=1902, provider="google", provider_id="z"),
                          M.UserSignalSubscription(user_id=1901, strategy_keys="kr-small,hybrid", enabled=True, min_confidence=95),
                          M.UserSignalSubscription(user_id=1902, strategy_keys="kr-small", enabled=True, scope="watchlist"), M.WatchlistItem(user_id=1902, ticker="222220.KS")])
    M.db.session.commit()
    tick(kst(29, 9, 10))
    tick(kst(29, 9, 20))
    got = lambda: [(n.user_id, n.title, n.link) for n in M.Notification.query.order_by(M.Notification.id)]
    assert got() == [(1901, "조용한 소형주 · 2종목 매수", "/ai-bots?tab=lab#kr-small"), (1902, "조용한 소형주 · 1종목 매수", "/ai-bots?tab=lab#kr-small")]
    reboot()
    tick(kst(29, 19))                                # 다시 켜져도 두 번 가지 않고, 혼합은 미국까지 끝난 뒤 한 통
    assert len(got()) == 2
    after["open"].update({"AAA": 100., "BBB": 50.})
    tick(et(29, 9, 40))
    assert got()[2:] == [(1901, "혼합 · 4종목 매수", "/ai-bots?tab=lab#hybrid")]


def test_splits_leave_the_new_accounts_alone(after):
    tick(kst(29, 9, 10))
    u = BT.bot_users()["rule_kr_small"]
    t = q(PH, user_id=u.id).first().ticker
    M.db.session.add(PH(user_id=900, ticker=t, name=t, quantity=10, purchase_price=1000., currency="KRW", created_at=datetime(2026, 12, 1)))
    M.db.session.commit()
    n = q(PH, user_id=u.id, ticker=t).one().quantity
    SP.D.update(price=lambda x: 500., fx=lambda: 1400., notify_user=None)
    day = datetime(2026, 12, 30)
    SP._CACHE[t] = (__import__("time").time(), [(day, day.date(), 2.0)])
    try:
        assert t in SP.held_tickers() and SP.apply_tickers([t]) and q(PH, user_id=900, ticker=t).one().quantity == 20 and q(PH, user_id=u.id, ticker=t).one().quantity == n
        M.db.session.delete(q(PH, user_id=900, ticker=t).one())
        assert t not in SP.held_tickers()
    finally:
        SP._CACHE.pop(t)


def test_app_answers(after, monkeypatch):
    """순위 · 종목 상세 · 알림 설정 · 실험실"""
    tick(kst(29, 9, 10))
    monkeypatch.setattr(A, "_fetch_current_prices", lambda L_: dict.fromkeys(L_, 1000.))
    monkeypatch.setattr(A, "_get_usd_krw_rate", lambda: 1400.)
    monkeypatch.setitem(A._RT_TOTAL_CACHE, "data", None)
    who = type("W", (), dict(id=900, is_authenticated=True))()
    monkeypatch.setattr(A, "current_user", who)
    call = lambda f, path, *a, **k: _json(f, path, *a, **k)

    def _json(f, path, *a, **k):
        with R.D["app"].test_request_context(path, **k):
            r = getattr(f, "__wrapped__", f)(*a)
            return (r[0] if isinstance(r, tuple) else r).get_json()
    M.db.session.commit()
    rows = call(A.leaderboard, "/api/leaderboard")["ranks"]
    bots = [r for r in rows if r["is_bot"]]
    assert {r["bot_key"] for r in bots} == set(L.SLUG) and all("rule_" not in json.dumps(r, ensure_ascii=False) for r in rows)
    x = next(r for r in bots if r["bot_key"] == "us-lead")
    assert (x["total_assets_krw"], x["return_pct"]) == (100_000_000, 0)
    b = call(A.stock_bots, "/", "111110.KQ")["bots"]
    assert {z["name"] for z in b} == {"조용한 소형주", "혼합"} and b[0]["holding"]["entry_price"] == 1000. and "rule_" not in json.dumps(b)
    d = call(A.signal_subscription_get, "/")
    assert [z["key"] for z in d["strategies"]] == list(L.SLUG) and d["rule_bots"] and d["subscription"]["strategies"] == [] and d["subscription"]["enabled"] is False
    r = call(A.signal_subscription_put, "/", method="PUT", json=dict(enabled=True, strategies=["kr-small", "aggressive_momentum"], min_confidence=70))
    assert r["subscription"]["strategies"] == ["kr-small"]
    assert A._live_strategies() == [] and RV.launched()


def _screens():
    """랭킹 화면과 스크리너가 쓰는 글자 · 프리셋"""
    import screening.screener as SC
    with A.app.test_client() as c:
        html = c.get("/trading?tab=ranking").get_data(as_text=True)
    return html[html.index('<div class="lb-bot-filter"'):html.index('id="lbMeta"')], [p["key"] for p in SC.presets()]


def test_words_and_preset_change_only_after_the_switch(world, monkeypatch):
    """전환 전: 'AI 봇' · 'AI 봇 최근 신호' 그대로. 전환 뒤: 'AI' 를 빼고 그 프리셋을 없앰(예전 링크로 와도 걸러지지 않음)"""
    import screening.screener as SC
    box, keys = _screens()
    assert ['aria-label="AI 봇 표시">' in box, ">AI 봇 포함<" in box, "성적 자세히" in box, "data-bot=" in box] == [True] * 2 + [False] * 2      # 성적 링크는 소유자에게만 (test_ai_bots_tabs_sa279)
    assert keys == [p["key"] for p in SC.PRESETS] and "ai_signals" in keys
    monkeypatch.setitem(L._s, "rec", {"done": "2026-12-29"})
    box, now = _screens()
    assert 'aria-label="봇 표시" data-bot="봇">' in box and ">봇 포함<" in box and "AI" not in box
    assert now == [k for k in keys if k != "ai_signals"]
    with A.app.app_context():
        o = SC.query({"preset": "ai_signals"})
        assert o["presets"] == [] and [p["key"] for p in SC.query({"preset": "ai_signals,value"})["presets"]] == ["value"]


@pytest.mark.skipif(not shutil.which("node"), reason="node 없음")
@pytest.mark.parametrize("word", [None, "봇"])
def test_ranking_words(word):
    """leaderboard.js: 화면에 적힌 말(data-bot)을 따름. 없으면 예전 그대로"""
    js = """
const W = %s, el = {lbList: {}, lbMeta: {}};
global.localStorage = {getItem: () => null, setItem() {}};
global.document = {readyState: 'complete', addEventListener() {}, getElementById: (i) => el[i], querySelectorAll: () => [],
  querySelector: (s) => s === '.lb-bot-filter' ? {dataset: W ? {bot: W} : {}} : null};
global.window = global;
global.fetch = async () => ({ok: true, json: async () => ({total_participants: 3, ranks: [{rank: 1, is_bot: true, bot_key: 'us-lead', nickname: '봇', return_pct: 1, total_assets_krw: 1e8},
  {rank: 2, is_bot: false, nickname: '사람', return_pct: 0, total_assets_krw: 1e8}]})});
(0, eval)(require('fs').readFileSync('static/js/leaderboard.js', 'utf8'));
loadLeaderboard('total', null).then(() => console.log(JSON.stringify([el.lbMeta.textContent, el.lbList.innerHTML.match(/lb-bot-tag"[^>]*>([^<]*)</)[1]])));
""" % json.dumps(word)
    r = subprocess.run(["node", "-e", js], capture_output=True, text=True, cwd=ROOT, timeout=30)
    assert r.returncode == 0, r.stderr[-800:]
    assert json.loads(r.stdout.strip().splitlines()[-1]) == ["전체 누적 수익률 기준 · 2명 참여 · " + ("봇 1개" if word else "AI 봇 1개"), "BOT" if word else "AI BOT"]


@pytest.mark.parametrize("market", ["KR", "US"])
def test_batch_runs_to_the_end_without_old_bots(after, monkeypatch, market):
    n, rng, seen = 260, np.random.default_rng(3), []
    names = [f"{i:06d}.KS" for i in range(8)] if market == "KR" else [f"T{i}" for i in range(8)]
    day = pd.date_range(end=BE.market_today(market), periods=n)
    data = {}
    for t in names:
        c = 100 * np.cumprod(1 + rng.normal(.002, .02, n))
        data[t] = pd.DataFrame(dict(Open=c, High=c * 1.01, Low=c * .99, Close=c, Volume=np.full(n, 5e8)), day)
    monkeypatch.setattr(BE, "_drop_unfinished_bar", lambda m, d: d)
    monkeypatch.setattr(BE, "universe", lambda m: [(t, t) for t in names])
    no = lambda *a, **k: pytest.fail("옛 봇의 AI 호출")
    BE.D.update(ai_json=no, macro_ctx=lambda m, force_refresh=False: {}, leading=None, leading_themes=None, bull=None, split_market=None, drop_decision=None, trend_map=None,
                on_features=lambda m, f, d: seen.append(("features", len(f))), sync=BT.sync, snapshot=lambda px: seen.append("snapshot"), notify=N.dispatch,
                roi_batch=lambda m, d: seen.append(("roi", A._on_roi_batch(m, d))))
    monkeypatch.setattr(A.kr_warnings, "refresh", lambda c: seen.append("warn"))
    monkeypatch.setattr(BR, "on_batch", no)
    monkeypatch.setattr(BR, "record_warning_shadow", no)
    monkeypatch.setattr(BR, "weekly_tick", no)
    monkeypatch.setattr(A.trend_setups, "update_signal_benchmarks", lambda m: seen.append("bench"))
    monkeypatch.setattr(A.verdict_forward, "settle_batch", lambda *a: seen.append("settle"))
    r = BE.run_market(market, data=data, vix=15.)
    assert r["ok"] and r["ai_calls_used"] == 0 and r["signals"] == {} and r["notified"] == 0
    assert seen == [("features", 8), "snapshot", *(["warn"] if market == "KR" else []), "bench", "settle", ("roi", None)]
    assert BE.D["weekly_tick"]() is None and BS._strategy(BE.D) is None and BE.intraday_check(market, quotes={})["checked"] == 0
