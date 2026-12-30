"""규칙 봇 5개가 장부 없이 아레나 모의 계좌로 직접 매매하는 구조 (bots/rule_trader · services/lab_rules · bots/rule_launch).
네트워크 없음: test_arena_exchange_pr2 의 인메모리 앱 · 가짜 2번 VM · 가짜 토스를 쓰고, 원장(place_order)은 진짜."""
import json
import os
import random
import sys
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal as Dec

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "tests")]
os.environ.setdefault("ARENA_SCHEDULER", "0")

import numpy as np
import pytest

import bots.intraday_rule as IR
import bots.rule_book as RB
import bots.rule_data as R
import bots.rule_launch as L
import bots.rule_trader as T
import bots.rule_volume as V
import market.market_hours as MH
import market.splits as splits
import models as M
import test_arena_exchange_pr2 as P2
from services import arena_exchange as EX, lab_api, lab_rules as LR, toss_api
from test_rule_data_phase2 import Cache

fresh = P2.fresh                                         # autouse: 매 테스트 DB · 캐시 초기화
db, CLOCK = M.db, P2.CLOCK
LEAD, SMALL, MIXK, MIXU, UDAY, EARN, KDAY = "rule_us_lead/us", "rule_kr_small/kr", "rule_hybrid/kr", "rule_hybrid/us", "rule_us_intraday/day", "rule_us_intraday/earn", "rule_kr_intraday/day"
kst = lambda d, h, m=0: datetime(2026, 12, d, h, m, tzinfo=R.KST)
et = lambda d, h, m=0: datetime(2026, 12, d, h, m, tzinfo=R.ET)
OLD_TABLES = (M.RuleState, M.RuleSubBook, M.RuleSlippageLog, M.LabRuleCursor, M.LabRuleJob, M.LabRuleDailyDiff)


@pytest.fixture
def rules(monkeypatch, fresh):
    """12-15 에 전환을 마친 서버. 미국 세 종목 · 한국 두 종목의 작은 시장. 값은 시험에서 바꿈"""
    monkeypatch.delenv("LAB_RULES_ENABLED", raising=False)
    z = dict(close={"AAA": 100., "BBB": 50., "CCC": 20.}, open={}, split={}, rank=["AAA", "BBB"], dip=[], z={}, up5=set(), bad=set(), quotes={}, kr=["111110.KQ", "222220.KS"], krpx={}, to20=1e12,
             calls=[], picks=[], asked=[], no_trade={}, down=set(), mail=[], locked=False)
    monkeypatch.setitem(L._s, "rec", {})                   # 시험 안에서 바꾼 전환 상태가 다른 시험으로 새지 않게(monkeypatch 가 맨 마지막에 되돌림)
    keep = [(d, dict(d)) for d in (R.D, R._mem, L.D, L._s, T._memo, splits.D)]
    R.D.clear(), L.D.clear(), T._memo.clear()
    R._mem.update(last=0.0, scan=0.0, poll=0.0, retry={}, state=None, peak=None)
    R.init({"app": P2.app, "db": db, "ai_cache": Cache(), "sec": None, "Universe": M.RuleUniverse, "Fund": M.RuleFund, "State": M.RuleState, "SubBook": M.RuleSubBook, "fx": lambda: 1300., "bot_lock": lambda: z["locked"]})
    save = lambda uid, total, cash, pos: (M.AssetSnapshot.query.filter_by(user_id=uid, date=EX.kst_date(CLOCK["t"])).delete(), db.session.add(M.AssetSnapshot(
        user_id=uid, date=EX.kst_date(CLOCK["t"]), total_assets_krw=total, cash_krw=cash, positions_value_krw=pos)), db.session.commit())
    N = type("N", (), dict(SCOPES=("watchlist",), _user_tickers=staticmethod(lambda uid, scope: {"AAA"}), notify_user=staticmethod(lambda uid, kind, title, body, link, tag=None: z["mail"].append((uid, title, body, link)) or 1)))
    L.init(AiCache=M.AiCache, User=M.User, PaperHolding=M.PaperHolding, Sub=M.UserSignalSubscription, notifier=N, trader=type("B", (), dict(D={"save_snapshot": save})), engine=None)
    L._s["rec"] = {"date": "2026-12-15", "done": "x"}
    splits.D.update(AppliedStockSplit=M.AppliedStockSplit)
    LR.init({"db": db})
    names = lambda: list(z["close"])
    P = lambda day: dict(cal=[day], names=names(), close=np.array(list(z["close"].values())), to20=np.full(len(z["close"]), 1e9), last=[day] * len(z["close"]), to252=np.full(len(z["close"]), 1e9))
    monkeypatch.setattr(R, "us_inputs", lambda day, extra=(): z["calls"].append(("US", day)) or (dict(day=day), names(), z["bad"], P(day)))
    monkeypatch.setattr(T.RC, "us_day", lambda day: dict(score=np.array([1000. - z["rank"].index(t) if t in z["rank"] else np.nan for t in names()]), dip=np.array([t in z["dip"] for t in names()]),
                                                         z=np.array([z["z"].get(t, 0.) for t in names()]), up5=np.array([t in z["up5"] for t in names()]), mom=np.zeros(len(names()))))
    monkeypatch.setattr(T, "us_pool", lambda *a: ["AAA", "BBB", "CCC"])
    monkeypatch.setattr(R, "kr_inputs", lambda day: z["calls"].append(("KR", day)) or (dict(k=1), z["kr"], dict(cal=[day])))
    monkeypatch.setattr(T.RC, "kr_day", lambda k: np.arange(len(z["kr"])))
    monkeypatch.setattr(T, "closes", lambda L_, day: {t: (z["krpx"].get(t, 1000.), z["to20"], day) for t in L_ if t.endswith((".KS", ".KQ")) and t not in z["bad"]})
    monkeypatch.setattr(T, "day_bars", lambda L_, day: ({t: v for t, v in z["open"].items() if t in L_}, {t: v for t, v in z["split"].items() if t in L_}))
    monkeypatch.setattr(R, "kr_quotes", lambda: z["quotes"])
    monkeypatch.setattr(T, "daily_bars", lambda L_, day, etf, end=None: dict.fromkeys(L_, {}))

    def minute_bars(t, market, day, until=None, have=None):
        z["asked"].append((t, until, bool(have)))
        return None if t in z["down"] else [(k, 10. + k / 100, 0, 0, 10. + k / 100, 1e6) for k in range(until) if k not in z["no_trade"].get(t, ())]
    monkeypatch.setattr(V, "minute_bars", minute_bars)
    monkeypatch.setattr(IR, "pick", lambda mod, m, k, daily, bars, held=(), done=(): z["picks"].append((m, k, sorted(held))) or [(t, 1.) for t in [t for t in daily if t in bars and t not in held and t not in done][:1]])
    monkeypatch.setattr(toss_api, "is_enabled", lambda: True)
    monkeypatch.setattr(toss_api, "get_prices", lambda L_, timeout=None: {t: {"price": float(P2.QUOTES[t]["confirmed_price"])} for t in L_ if t in P2.QUOTES})
    monkeypatch.setattr(R, "scan_8k", lambda *a: {})
    monkeypatch.setattr(R, "earn_reports", lambda day: (set(), True))
    db.session.add_all([M.RuleUniverse(market="US", ticker=t, name=t + " Inc", cap_rank=1) for t in z["close"]] + [M.RuleUniverse(market="KR", ticker=t, name="소형 " + t[:3], cap_rank=1) for t in z["kr"]]
                       + [M.RuleUniverse(market="KR_ETF", ticker="069500.KS", name="KODEX 200", cap_rank=1)])
    db.session.commit()
    z["ready"] = lambda **k: R.save_state(**{**dict(us_day="2026-12-31", kr_day="2026-12-31", index="2026-12-31"), **k})
    z["ready"]()
    yield z
    LR.init({})
    LR.D.clear()
    db.session.rollback()
    for d, old in keep:
        d.clear()
        d.update(old)


def px(us=100, kr=1000, **k):
    """시세를 넣음: 미국 세 종목 · 한국"""
    for t in ("AAA", "BBB", "CCC"):
        P2.BARS[t] = (us, 5_000_000)
        P2.t1(t, k.get(t, us))
    for t in ("111110.KQ", "222220.KS", "069500.KS"):
        P2.BARS[t] = (kr, 5_000_000)
        P2.NXT[t] = P2._nxt(upper_limit_price=str(int(kr * 1.3)), lower_limit_price=str(int(kr * .7)))
        P2.t1(t, kr)


def at(now, most=40):
    """그 시각에 순환 스레드가 할 일을 다 함. → 한 일의 이름"""
    CLOCK["t"], out = now.timestamp(), []
    for _ in range(most):
        R._mem["retry"].clear()
        L._s["mail"] = 0
        x = T.urgent(now) or T.calc(now)
        if not x or x[0] in out and x[0] != "launch mail":
            break
        out += [x[0]] * (x[0] != "launch mail")
        x[1]()
    return out


TR = {}


def arena(n=1, sec=10):
    """아레나 순환: 체결 판정 → 규칙 봇 주문"""
    for _ in range(n):
        CLOCK["t"] += sec
        for q in P2.QUOTES.values():
            if q.get("trade_ts"):
                q["trade_ts"] = q["recv_ts"] = CLOCK["t"] - 1
        for t in {o.ticker for o in M.ArenaOrder.query.filter(M.ArenaOrder.status.in_(EX.OPEN))}:
            EX.process_ticker(t)
        LR.tick()


@pytest.fixture(autouse=True)
def _trades(monkeypatch):
    TR.clear()
    EX._TRADE_AT.clear()
    EX._TRADE_USE.update(t=0.0, sec=0.0)
    monkeypatch.setattr(toss_api, "trades_room", lambda: True)
    monkeypatch.setitem(EX.D, "toss_trades", lambda t: TR.get(t, []))
    monkeypatch.setitem(EX.D, "toss_minutes", lambda t: None)


def trade(t, vol, px_=1000):
    TR.setdefault(t, []).append({"price": px_, "volume": vol, "timestamp": CLOCK["t"] + 5})


def acct(rb):
    return M.ArenaAgent.query.filter_by(rule_book=rb).one()


def plan(rb):
    db.session.expire_all()
    return T.plan(rb, acct(rb))


def held(rb):
    db.session.expire_all()
    return {p.ticker: p.qty for p in M.ArenaPosition.query.filter_by(agent_id=acct(rb).id) if p.qty}


def orders(rb, **k):
    db.session.expire_all()
    return M.ArenaOrder.query.filter_by(agent_id=acct(rb).id, **k).order_by(M.ArenaOrder.id).all()


def own(rb, t, qty, opened, avg=100):
    us = T.SPEC[rb][1] == "US"
    db.session.add(M.ArenaPosition(agent_id=acct(rb).id, ticker=t, market="US" if us else "KR", qty=qty, reserved_qty=0, avg_price=Dec(avg), avg_fx_rate=Dec(1300 if us else 1), cost_basis_krw=int(avg * qty * (1300 if us else 1)),
                                   currency="USD" if us else "KRW", opened_at=EX._utc_naive(opened.timestamp())))
    db.session.commit()


def bot_users(n=5):
    db.session.add_all([M.User(id=500 + i, provider="bot", provider_id=k, nickname=T.NAMES[k], name=k, cash_balance=1e8, initial_capital=1e8) for i, k in enumerate(T.RULE_KEYS)])
    db.session.add(M.User(id=900, provider="google", provider_id="x", nickname="사람", name="사람", cash_balance=5e7, initial_capital=1e8))
    db.session.add(M.PaperHolding(user_id=900, ticker="AAA", name="내 것", quantity=7, purchase_price=90., currency="USD"))
    db.session.commit()


# ── 계좌 → 규칙 계산 ─────────────────────────────────────────────────────
def _days(market, n):
    d, out = date(2026, 1, 5), []
    while len(out) < n:
        if MH.is_trading_day(market, d):
            out.append(str(d))
        d += timedelta(days=1)
    return out


def _fill(rb, day, px_, fx, bc, sc):
    """목표 주수를 시가에 그대로 채움"""
    a, p, w = acct(rb), plan(rb), M.ArenaWallet.query.get(acct(rb).id)
    H = {x.ticker: x for x in M.ArenaPosition.query.filter_by(agent_id=a.id)}
    d = [*map(int, day.split("-"))]
    for t in sorted({*H, *p["target"]}, key=lambda t: p["target"].get(t, 0) - (H[t].qty if t in H else 0)):
        n, h = p["target"].get(t, 0) - (H[t].qty if t in H else 0), H.get(t)
        if not n or t not in px_:
            continue
        w.krw_cash = float(w.krw_cash) + (-n * px_[t] * fx * (1 + bc) if n > 0 else -n * px_[t] * fx * (1 - sc))
        if h is None:
            m = T.SPEC[rb][1]
            h = M.ArenaPosition(agent_id=a.id, ticker=t, market=m, qty=0, reserved_qty=0, avg_price=0, avg_fx_rate=fx, cost_basis_krw=0, currency="USD" if m == "US" else "KRW",
                                opened_at=EX._utc_naive(datetime(*d, 10, tzinfo=R.ET if m == "US" else R.KST).timestamp()))
            db.session.add(h)
        h.cost_basis_krw = float(h.cost_basis_krw) + n * px_[t] * fx if n > 0 else float(h.cost_basis_krw) * (h.qty + n) / h.qty
        h.qty += n
        h.avg_price = px_[t]
        if not h.qty:
            db.session.delete(h)
    db.session.commit()


@pytest.mark.parametrize("seed", range(6))
def test_lead_from_the_account_equals_the_rule_book(rules, monkeypatch, seed):
    """계좌를 읽어 만든 목표 = rule_book.Lead 가 들고 있는 것 (점검 · 실적 꺾임 · 급락 매수 · 5일 보유까지)"""
    g, names = random.Random(seed), [f"N{i:02d}" for i in range(40)]
    monkeypatch.setitem(T.PAD, "US", RB.Lead().bc)
    LR._agents(CLOCK["t"])
    rules["close"] = {t: g.uniform(5, 300) for t in names}
    b, D, seen = RB.Lead(1e8), _days("US", 70), 0
    for i, day in enumerate(D[:-1]):
        chk = i % 20 == 0
        rules.update(rank=g.sample(names, 40), dip=g.sample(names, g.choice([0, 0, 1, 3])), up5=set(g.sample(names, 8)), bad=set(g.sample(names, g.choice([0, 0, 1]))))
        rules["z"] = {t: g.random() for t in names}
        dips = sorted(rules["dip"], key=rules["z"].get)
        z = T.plan(LEAD, acct(LEAD))
        T.write(LEAD, acct(LEAD), {**z, "next": None if chk else "2099-01-01", "todo": False})
        T.us_close(day)
        b.after_close(rules["close"], rules["rank"], dips, rules["bad"], rules["up5"], chk, 1300.)
        nxt = D[i + 1]
        opens = {t: v * g.uniform(.95, 1.05) for t, v in rules["close"].items()}
        p = plan(LEAD)
        T.write(LEAD, acct(LEAD), {**p, "for": nxt})
        rules["open"] = opens
        b.at_open(opens, 1300.)
        CLOCK["t"] = datetime(*map(int, nxt.split("-")), 9, 40, tzinfo=R.ET).timestamp()
        T.decide("US", nxt, 10)
        want = {t: q[0] for t, q in {**b.main, **b.dips}.items()}
        assert {t: q for t, q in plan(LEAD)["target"].items() if q} == want, (i, day)
        assert list(plan(LEAD)["dips"]) == list(b.dips)
        seen += len(b.dips) > 0
        _fill(LEAD, nxt, opens, 1300., b.bc, b.sc)
        assert held(LEAD) == want
        M.ArenaWallet.query.get(acct(LEAD).id).krw_cash = b.cash          # 같은 날 팔고 다시 사는 종목은 계좌에서는 차이만 매매해 돈이 조금 더 남음
        rules["close"] = {t: v * g.uniform(.96, 1.04) for t, v in opens.items()}
    assert seen > 5


@pytest.mark.parametrize("seed", range(6))
def test_small_from_the_account_equals_the_split_book(rules, monkeypatch, seed):
    """조용한 소형주: 하루 거래대금 5% 로 나눠 사고팔기 · 20거래일 기한 · 팔고 있는 종목의 자리까지 같음"""
    g, names = random.Random(seed), [f"{i:06d}.KQ" for i in range(1, 61)]
    monkeypatch.setitem(T.PAD, "KR", RB.Small().bc)
    LR._agents(CLOCK["t"])
    monkeypatch.setattr(T, "_listed", lambda m: set(names))
    rules["kr"], close = names, {t: g.uniform(500, 60000) for t in names}
    b, D, part = T.SlowSmall(1e8), _days("KR", 75), 0
    for i, day in enumerate(D[:-1]):
        chk = i % 30 == 0
        top = g.sample(names, 40) if chk else []
        rules["kr"], rules["krpx"], rules["to20"] = top or names, close, g.choice([1.5e6, 2e6, 3e6]) if i // 30 == 1 else g.choice([3e7, 1e8, 1e12])          # 두 번째 점검 뒤에는 20거래일 안에 못 채움
        z = T.plan(SMALL, acct(SMALL))
        T.write(SMALL, acct(SMALL), {**z, "next": None if chk else "2099-01-01", "todo": False})
        T.kr_close(day)
        b.after_close(close, top, chk)
        nxt, opens = D[i + 1], {t: v * g.uniform(.95, 1.05) for t, v in close.items()}
        T.write(SMALL, acct(SMALL), {**plan(SMALL), "for": nxt})
        halt = set(g.sample(names, 4))
        rules["quotes"] = {t: dict(open=opens[t], halted=t in halt, upper=opens[t] * 1.3, lower=opens[t] * .7) for t in names}
        b.at_open({t: v for t, v in opens.items() if t not in halt}, dict.fromkeys(names, rules["to20"]))
        CLOCK["t"] = datetime(*map(int, nxt.split("-")), 9, 7, tzinfo=R.KST).timestamp()
        T.decide("KR", nxt, 40)
        want = {t: q[0] for t, q in b.main.items()}
        assert plan(SMALL)["target"] == want, (i, day)
        assert set(plan(SMALL)["want"]) >= set(b.want)
        part += len(b.want) > 0
        _fill(SMALL, nxt, opens, 1., b.bc, b.sc)
        assert held(SMALL) == want
        M.ArenaWallet.query.get(acct(SMALL).id).krw_cash = b.cash
        close = {t: v * g.uniform(.96, 1.04) for t, v in opens.items()}
    assert part > 18


# ── 하루 전체: 계산 → 시가로 목표 → 아레나 주문 ─────────────────────────
def no_old_rows():
    assert [C.query.count() for C in OLD_TABLES] == [0] * 6


def test_nothing_before_the_switch(rules, monkeypatch):
    L._s["rec"] = {}
    px()
    at(et(23, 9, 40))
    arena(3)
    assert not M.ArenaAgent.query.count() and LR.start_day() is None
    L._s["rec"] = {"date": "2026-12-15", "done": "x"}
    monkeypatch.setenv("LAB_RULES_ENABLED", "0")
    arena(3)
    assert not M.ArenaAgent.query.count()


def test_lead_buys_and_sells_directly(rules):
    px(AAA=100, BBB=50)
    rules["ready"](index="2026-12-21")
    CLOCK["t"] = et(22, 17).timestamp()
    arena()
    sec, R.sec_closed = R.sec_closed, lambda day: False
    try:
        assert "calc US" not in at(kst(23, 19)) and "SEC" in R.state()["calc"]["US"]["why"]        # SEC 가 연 날이면 목록을 기다림
        R.sec_closed = lambda day: True
        assert "calc US" in at(kst(23, 19)) and at(kst(23, 19, 5)) == []                           # 쉰 날이면 기다리지 않고, 두 번 계산하지 않음
    finally:
        R.sec_closed = sec
    p = plan(LEAD)
    assert (p["as_of"], p["for"], p["buy"], p["next"], p["todo"]) == ("2026-12-22", "2026-12-23", ["AAA", "BBB"], "2027-01-22", True)
    rules["open"] = {"AAA": 100., "BBB": 50.}
    CLOCK["t"] = et(23, 9, 33).timestamp()
    arena(3)
    assert at(et(23, 9, 33)) == [] and not orders(LEAD)                                            # 시가로 목표를 정하기 전에는 주문하지 않음
    at(et(23, 9, 37))
    arena(6)
    want = {"AAA": int(1e7 // 130000), "BBB": int(1e7 // 65000)}
    assert held(LEAD) == want == plan(LEAD)["target"] and not plan(LEAD)["todo"]
    assert all(o.limit_price and o.idempotency_key.startswith("lab:sync:rule_us_lead.us:2026-12-23:") for o in orders(LEAD))
    w = M.ArenaWallet.query.get(acct(LEAD).id)
    assert EX.equity_krw(acct(LEAD).id) < 1e8 and w.reserved_krw == 0
    rules["ready"]()
    rules["bad"] = {"AAA"}                                                                          # 실적이 꺾임 → 다음 장에 팖
    at(kst(24, 19))
    assert plan(LEAD)["sell"] == ["AAA"]
    at(et(24, 9, 37))
    arena(5)
    assert held(LEAD) == {"BBB": want["BBB"]} and [o.side for o in orders(LEAD)] == ["BUY", "BUY", "SELL"]
    n = len(orders(LEAD))
    arena(30)
    assert len(orders(LEAD)) == n
    no_old_rows()


def test_heavy_work_only_when_both_markets_rest(rules):
    LR._agents(CLOCK["t"])
    for now in (kst(23, 10), kst(23, 15, 45), kst(23, 17, 50), kst(23, 22, 45), kst(24, 3), kst(24, 6, 30)):
        assert T.calc(now) is None, now


def test_missed_night_skips_the_day_and_checks_again(rules):
    px()
    CLOCK["t"] = et(22, 17).timestamp()
    arena()
    at(kst(23, 19))
    at(et(23, 11))                                                                                  # 서버가 쉬어 개장 60분을 놓침
    arena(4)
    p = plan(LEAD)
    assert p["status"] == "skip" and "시가" in p["why"] and p["todo"] and not orders(LEAD)
    rules["rank"] = ["CCC"]
    at(kst(24, 19))
    assert plan(LEAD)["buy"] == ["CCC"] and plan(LEAD)["next"] == "2027-01-22"                      # 점검 간격은 처음 날짜 그대로
    rules["ready"](us_day="2026-12-23")                                                             # 24일 계산이 안 된 채 28일 장이 열림 → 옛 주문으로 사지 않음
    rules["open"] = {"CCC": 20.}
    assert "calc US" not in at(kst(26, 19))
    at(et(28, 9, 40))
    arena(4)
    assert plan(LEAD)["status"] == "skip" and "종목 목록" in plan(LEAD)["why"] and not orders(LEAD)


def test_calculation_that_keeps_dying_stops(rules, monkeypatch):
    LR._agents(CLOCK["t"])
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
    assert n == T.MAX_TRY and "덜 옴" in R.state()["calc"]["US"]["why"] and plan(LEAD)["as_of"] is None


def test_waits_for_late_opens_until_thirty_minutes(rules):
    px()
    LR._agents(CLOCK["t"])
    at(kst(23, 19))
    rules["open"] = {"AAA": 100.}
    at(et(23, 9, 40))
    assert plan(LEAD)["set"] is None
    at(et(23, 10, 1))
    arena(4)
    assert list(held(LEAD)) == ["AAA"]


def test_unfilled_shares_go_on_until_the_close_and_the_next_day(rules):
    """소형주: 실체결이라 조금씩 체결. 장이 끝나면 남은 주문을 거두고, 다음 거래일의 차이로 이어 감"""
    px()
    LR._agents(CLOCK["t"])
    rules["kr"] = ["111110.KQ"]
    at(kst(23, 19))
    rules["quotes"] = {"111110.KQ": dict(open=1000., halted=False, upper=1300., lower=700.)}
    at(kst(24, 9, 7))
    arena(2)
    a, target = acct(SMALL), plan(SMALL)["target"]["111110.KQ"]
    o, = orders(SMALL)
    assert EX.uses_trade_fill(a) and (o.status, o.req_qty) == ("PENDING", target) and target == 4970
    trade("111110.KQ", 1200)
    arena(2)
    assert held(SMALL) == {"111110.KQ": 1200} and len(orders(SMALL)) == 1                           # 남은 주수가 대기 중이면 더 내지 않음
    CLOCK["t"] = kst(24, 15, 31).timestamp()
    arena(2)
    assert not [x for x in orders(SMALL) if x.status in EX.OPEN]
    at(kst(26, 12))
    assert "111110.KQ" in plan(SMALL)["want"]
    TR.clear()
    at(kst(28, 9, 7))
    arena(2)
    end = plan(SMALL)["target"]["111110.KQ"]                                                        # 남은 돈(한 몫 - 실제로 산 돈)을 오늘 시가로 나눔
    assert orders(SMALL)[-1].req_qty == end - 1200 and target - 10 <= end <= target
    trade("111110.KQ", 10 ** 6)
    arena(3)
    assert held(SMALL) == {"111110.KQ": end}
    no_old_rows()


def test_kr_limits_halts_and_market_move(rules):
    LR._agents(CLOCK["t"])
    q = lambda o, halted=False: dict(open=o, upper=1300., lower=700., halted=halted)
    rules.update(kr=["111110.KQ", "222220.KQ", "333330.KQ", "444440.KQ"], to20=2e7)                  # 하루 1,000주
    at(kst(23, 19))
    rules["quotes"] = {"111110.KQ": q(1000.), "222220.KQ": q(1300.), "333330.KQ": q(None, True), "444440.KQ": q(1000.)}
    at(kst(24, 9, 7))
    p = plan(SMALL)
    assert p["target"] == {"111110.KQ": 1000, "444440.KQ": 1000} and set(p["want"]) == {"111110.KQ", "444440.KQ"}        # 상한가 · 거래정지는 안 삼
    for t in p["target"]:
        own(SMALL, t, 1000, kst(24, 9, 8), 1000)
    M.RuleUniverse.query.filter_by(market="KR").delete()
    db.session.add_all([M.RuleUniverse(market="KR", ticker=t, name=t, cap_rank=1) for t in ("111110.KS", "222220.KQ", "444440.KQ")])        # 111110 이 코스피로 옮김
    db.session.commit()
    rules["kr"] = ["111110.KS", "222220.KQ", "444440.KQ"]
    at(kst(26, 12))
    rules["quotes"] = {"111110.KS": q(1000.), "444440.KQ": q(1000.)}
    at(kst(28, 9, 7))
    assert plan(SMALL)["target"] == {"111110.KQ": 2000, "444440.KQ": 2000}                          # 계좌에 있는 이름으로 같은 종목


# ── 분할 · 상장폐지 ──────────────────────────────────────────────────────
@pytest.fixture
def lead(rules):
    """12-23 에 AAA · BBB 를 산 실적 주도주"""
    px()
    rules["close"].update(BBB=100.)
    LR._agents(CLOCK["t"])
    at(kst(23, 19))
    rules["open"] = {"AAA": 100., "BBB": 100.}
    at(et(23, 9, 40))
    arena(6)
    assert held(LEAD) == {"AAA": 76, "BBB": 76}
    return rules


def test_split_changes_target_only_when_the_account_does(lead, monkeypatch):
    at(kst(24, 19))
    monkeypatch.setattr(EX, "_guard_drop", lambda t, now=None: lead["asked"].append(t) or False)
    lead["open"], lead["split"] = {"AAA": 25., "BBB": 100.}, {"AAA": [("2026-12-24", 4.)]}
    at(et(24, 9, 40))
    arena(3)
    n = len(orders(LEAD))
    assert plan(LEAD)["target"]["AAA"] == 76 and "분할" in plan(LEAD)["why"] and "AAA" in lead["asked"]       # 계좌가 아직 안 맞춤: 사고팔지 않음
    x = M.ArenaPosition.query.filter_by(agent_id=acct(LEAD).id, ticker="AAA").one()
    splits._record("arena", x.id, "AAA", date(2026, 12, 24), 4., {})
    x.qty, x.avg_price = 304, 25
    db.session.commit()
    P2.t1("AAA", 25)
    arena(5)
    assert plan(LEAD)["target"]["AAA"] == 304 and len(orders(LEAD)) == n and held(LEAD)["AAA"] == 304
    arena(5)
    assert plan(LEAD)["target"]["AAA"] == 304                                                      # 같은 분할을 두 번 곱하지 않음


def test_strange_open_without_a_split_is_left_alone(lead):
    lead["bad"] = {"AAA"}
    at(kst(24, 19))
    lead["open"] = {"AAA": 25., "BBB": 100.}
    at(et(24, 9, 40))
    n = len(orders(LEAD))
    arena(3)
    assert "분할 확인 필요 AAA" in plan(LEAD)["why"] and held(LEAD)["AAA"] == 76 and len(orders(LEAD)) == n
    lead["close"]["AAA"] = 25.
    at(kst(26, 19))
    assert plan(LEAD)["sell"] == ["AAA"]                                                            # 다음 거래일에 다시 팖


def test_delisted_stays_in_the_account_without_orders(lead):
    M.RuleUniverse.query.filter_by(ticker="BBB").update({"cap_rank": None})
    T.update(LEAD, acct(LEAD), lambda p: p["seen"].update(BBB="2026-12-15"))
    del lead["close"]["BBB"]
    at(kst(24, 19))
    lead["open"] = {"AAA": 100.}
    n = len(orders(LEAD))
    at(et(24, 9, 40))
    arena(4)
    assert LR.delisted(LEAD) == {"BBB"} and held(LEAD)["BBB"] == 76 and len(orders(LEAD)) == n
    with P2.app.test_request_context():
        z = lab_api.detail(acct(LEAD).id).get_json()
    assert {p["ticker"]: p["delisted"] for p in z["positions"]} == {"AAA": False, "BBB": True}


def test_leftover_sell_continues_the_next_day(lead):
    """거래가 없어 못 판 주수는 다음 거래일에 다시"""
    lead["bad"] = {"AAA"}
    at(kst(24, 19))
    P2.QUOTES.pop("AAA")
    at(et(24, 9, 40))
    arena(3)
    assert plan(LEAD)["target"] == {"BBB": 76} and held(LEAD)["AAA"] == 76
    lead["bad"] = set()
    at(kst(26, 19))
    P2.t1("AAA", 100)
    at(et(28, 9, 40))
    arena(4)
    assert held(LEAD) == {"BBB": 76}


# ── 장중 봇 ──────────────────────────────────────────────────────────────
@pytest.fixture
def intra(rules):
    px(us=10, kr=10000)
    LR._agents(CLOCK["t"])
    at(kst(23, 19))
    rules["picks"].clear()
    return rules


def test_us_day_buys_at_the_signal_and_sells_the_next_day(intra):
    n = max(IR.RULE["US"]["buy"])
    assert plan(UDAY)["pool"] == ["AAA", "BBB", "CCC"]
    assert "intra pre US" in at(et(23, 15)) and {u for _, u, _ in intra["asked"]} == {330}
    intra["asked"].clear()
    at(et(23, 15, 20))
    assert not intra["asked"] and not intra["picks"]
    assert "intra buy US" in at(et(23, 9, 30) + timedelta(minutes=n + 1)) and all(h for *_, h in intra["asked"]) and intra["picks"] == [("US", n, [])]       # 미리 받은 뒤 나머지만 이어 받음
    arena(4)
    assert held(UDAY) == {"AAA": int(5e7 / 5 // 13000)} and plan(UDAY)["due"] == {"AAA": "2026-12-24"}
    o, = orders(UDAY)
    assert (o.side, o.order_type) == ("BUY", "LIMIT") and o.limit_price > 10
    at(et(23, 15, 55))
    assert len(intra["picks"]) == 1                                                                 # 같은 분을 두 번 보지 않음
    at(kst(24, 19))
    m = IR.RULE["US"]["sell"] + 1
    CLOCK["t"] = (et(24, 9, 30) + timedelta(minutes=m - 1)).timestamp() - 10
    arena()
    assert held(UDAY)
    arena(12)
    assert not held(UDAY) and [x.side for x in orders(UDAY)] == ["BUY", "SELL"]
    no_old_rows()


def test_restart_between_signal_and_order(intra):
    """고른 것은 저장되므로 다시 켜져도 이어 사고, 두 번 고르지 않음. 사는 시간이 지나면 산 만큼만"""
    now = et(23, 9, 30) + timedelta(minutes=max(IR.RULE["US"]["buy"]) + 1)
    at(now)
    T._memo.clear(), LR._WAIT.clear()
    db.session.expire_all()
    at(now + timedelta(minutes=1))
    assert len(intra["picks"]) == 1
    arena(4)
    assert len(orders(UDAY)) == 1 and held(UDAY)


def test_no_buy_after_the_window(intra, monkeypatch):
    now = et(23, 9, 30) + timedelta(minutes=200)
    monkeypatch.setattr(T, "holdings", T.holdings)
    CLOCK["t"] = now.timestamp()
    T._take(UDAY, acct(UDAY), ["AAA"], {"AAA": 10.}, "2026-12-23", 1)
    CLOCK["t"] += T.BUY_FOR
    arena(3)
    assert not orders(UDAY)


def test_kr_etf_sells_at_its_minute(intra):
    ks = IR.RULE["KR"]["buy"]
    for k in ks:
        at(kst(24, 9) + timedelta(minutes=k + 1))
        arena(3)
    assert held(KDAY) == {"069500.KS": int(1e8 / 5 // 10000)} and plan(KDAY)["due"] == {"069500.KS": "2026-12-28"}
    at(kst(26, 12))
    CLOCK["t"] = (kst(28, 9) + timedelta(minutes=IR.RULE["KR"]["sell"])).timestamp()
    arena()
    assert held(KDAY)
    CLOCK["t"] += 60
    arena(4)
    assert not held(KDAY)
    no_old_rows()


def test_missing_bars_stop_the_pick(intra):
    intra["down"] = {"AAA", "BBB", "CCC"}
    k = IR.RULE["US"]["buy"][-1]
    CLOCK["t"] = (et(23, 9, 30) + timedelta(minutes=k + 1)).timestamp()
    with pytest.raises(RuntimeError, match="분봉이 덜 옴"):
        T.day_step(UDAY, acct(UDAY), "2026-12-23", k + 1)
    assert not intra["picks"] and plan(UDAY)["k"] == -1
    intra["down"] = {"AAA"}
    T.day_step(UDAY, acct(UDAY), "2026-12-23", k + 1)
    assert plan(UDAY)["target"].keys() == {"BBB"}


def test_long_work_is_cut_and_continued(intra, monkeypatch):
    now, real = [1000.], V.minute_bars
    monkeypatch.setattr(T.time, "time", lambda: now[0])
    monkeypatch.setattr(V, "minute_bars", lambda *a, **k: now.__setitem__(0, now[0] + 25) or real(*a, **k))
    k = IR.RULE["US"]["buy"][-1]
    for asked, picks in ((2, 0), (3, 1)):
        T.day_step(UDAY, acct(UDAY), "2026-12-23", k + 1)
        assert (len(intra["asked"]), len(intra["picks"])) == (asked, picks)


def test_only_us_volume_is_scaled(rules):
    assert T._live("AAA", "US", "2026-12-23", 3)[0][5] == pytest.approx(1e6 / .82) and T._live("069500.KS", "KR", "2026-12-23", 3)[0][5] == 1e6


def test_earnings_bot_buys_holds_and_sells_on_its_day(intra, monkeypatch):
    db.session.add_all([M.RuleUniverse(market="US", ticker=t, name=t, cik=i + 1, cap_rank=900 + i, turnover=5) for i, t in enumerate(("EEE", "FFF"))])
    db.session.commit()
    monkeypatch.setattr(R, "earn_reports", lambda day: ({1, 2}, True))
    monkeypatch.setattr(T, "closes", lambda L_, day: {t: (9., 3e7, day) for t in L_})
    P2.BARS["EEE"] = P2.BARS["FFF"] = (10, 5_000_000)
    P2.t1("EEE", 10), P2.t1("FFF", 10)
    assert "intra earn" in at(et(23, 10, 1))
    arena(5)
    assert held(EARN) == {"EEE": 769, "FFF": 769} and set(plan(EARN)["due"].values()) == {"2027-01-25"}
    at(et(23, 10, 40))
    arena(3)
    assert len(orders(EARN)) == 2
    H = T.holdings(acct(EARN))
    day = lambda h, m: datetime(2027, 1, 25, h, m, tzinfo=R.ET)
    p = plan(EARN)
    hh, mm = map(int, T.RC.EARN["sell"].split(":"))
    assert T.goals(EARN, p, H, day(hh, mm) - timedelta(minutes=1))["EEE"] == 769 and T.goals(EARN, p, H, day(hh, mm))["EEE"] == 0
    assert T.goals(EARN, p, H, day(9, 40) + timedelta(days=1))["EEE"] == 0                          # 놓치면 다음 거래일에 바로


def test_earnings_list_with_a_gap_buys_nothing(intra, monkeypatch):
    monkeypatch.setattr(R, "earn_reports", lambda day: ({1}, False))
    with pytest.raises(RuntimeError):
        T.earn_step(EARN, acct(EARN), "2026-12-23", 31)
    T.earn_step(EARN, acct(EARN), "2026-12-23", 45)
    assert plan(EARN)["k"] == 0 and "공시" in plan(EARN)["why"] and not plan(EARN)["target"]


# ── 예전 장부에서 이어받기 ───────────────────────────────────────────────
def old_book(rb, as_of, main, orders_=None, **k):
    bot, sub = rb.split("/")
    x = dict(as_of=as_of, next=k.pop("next", "2027-01-22"), todo=k.pop("todo", False), day0="2026-12-14", bought=k.pop("bought", {}), seen={}, split=[], cost={}, due=k.pop("due", {}))
    db.session.add(M.RuleSubBook(bot_key=bot, sub_key=sub, cash_krw=1., holdings_json=json.dumps(dict(dict(main=main, dips={}, sell=[], dsell=[], buy=[], dip=[], want={}, eq=1e8, i=5, extra=x), **k))))
    db.session.add(M.RuleState(bot_key=bot, check_date=as_of, orders_json=json.dumps({sub: orders_ or {"status": "done", "for": "2026-12-24", "fills": []}})))
    db.session.commit()


def dump():
    db.session.expire_all()
    return [[[getattr(r, c.name) for c in C.__table__.columns] for r in C.query.order_by(C.id)] for C in OLD_TABLES]


def test_first_run_takes_over_the_old_book(rules):
    """배포한 날: 점검일 · 목표 주수 · 아직 안 낸 주문을 예전 장부에서 한 번 읽음. 장부와 계좌의 보유 · 현금은 그대로"""
    px()
    LR._agents(CLOCK["t"])
    M.AiCache.query.filter(M.AiCache.cache_key.like("rule_plan:%")).delete(synchronize_session=False)
    own(LEAD, "AAA", 76, et(23, 9, 40)), own(LEAD, "BBB", 40, et(23, 9, 40))
    old_book(LEAD, "2026-12-23", {"AAA": [76, 100., 5], "BBB": [76, 100., 5]}, {"status": "wait", "for": "2026-12-24", "fills": [], "px": {"CCC": 20.}}, sell=["AAA"], buy=["CCC"], todo=True)
    z, w = dump(), M.ArenaWallet.query.get(acct(LEAD).id).krw_cash
    p = plan(LEAD)
    assert (p["as_of"], p["for"], p["next"], p["set"], p["sell"], p["buy"], p["target"]) == ("2026-12-23", "2026-12-24", "2027-01-22", None, ["AAA"], ["CCC"], {"AAA": 76, "BBB": 76})
    assert held(LEAD) == {"AAA": 76, "BBB": 40} and M.ArenaWallet.query.get(acct(LEAD).id).krw_cash == w
    P2.t1("CCC", 20)
    rules["open"] = {"AAA": 100., "BBB": 100., "CCC": 20.}
    at(et(24, 9, 40))
    arena(8)
    assert set(held(LEAD)) == {"BBB", "CCC"} and held(LEAD)["BBB"] == 76 and dump() == z


def test_take_over_in_the_middle_of_the_day(rules):
    """오늘 매매가 끝난 장부면 못 채운 주수를 바로 이어서"""
    px()
    LR._agents(CLOCK["t"])
    M.AiCache.query.filter(M.AiCache.cache_key.like("rule_plan:%")).delete(synchronize_session=False)
    own(SMALL, "111110.KQ", 3000, kst(23, 9, 10), 1000)
    old_book(SMALL, "2026-12-23", {"111110.KQ": [5000, 1000., 5]}, bought={"111110.KQ": "2026-12-23"}, next="2027-06-10")
    own(UDAY, "AAA", 10, et(23, 15, 50))
    old_book(UDAY, "2026-12-23", {"AAA": [12, 100., 5]}, {"status": "wait", "for": "2026-12-24", "pool": ["AAA"], "k": -1}, due={"AAA": "2026-12-24"})
    CLOCK["t"] = kst(24, 10).timestamp()
    arena(3)
    assert [(o.side, o.req_qty) for o in orders(SMALL)] == [("BUY", 2000)]
    p = plan(UDAY)
    assert (p["due"], p["target"], p["pool"], p["k"]) == ({"AAA": "2026-12-24"}, {"AAA": 10}, ["AAA"], -1) and not orders(UDAY)


def no_to20(rules):
    """예전 장부에서 이어받아 살 종목은 있는데 거래대금(to20)이 빈 조용한 소형주 · 혼합 한국"""
    px()
    LR._agents(CLOCK["t"])
    M.AiCache.query.filter(M.AiCache.cache_key.like("rule_plan:%")).delete(synchronize_session=False)
    rules["to20"] = 1e8                                                                              # 하루 5% = 5,000주
    rules["quotes"] = {t: dict(open=1000., halted=False, upper=1300., lower=700.) for t in rules["kr"]}
    for rb in (SMALL, MIXK):
        old_book(rb, "2026-12-23", {t: [2000, 1000., 5] for t in rules["kr"]}, {"status": "wait", "for": "2026-12-24", "fills": []}, bought=dict.fromkeys(rules["kr"], "2026-12-23"), next="2027-06-10")


def test_missing_turnover_is_filled_before_the_target(rules):
    no_to20(rules)
    assert set(plan(SMALL)["want"]) == set(rules["kr"]) and plan(SMALL)["to20"] == {}
    seen, real = [], T.closes
    T.closes = lambda L_, day: seen.append((sorted(L_), day)) or real(L_, day)                       # 되돌리기는 rules 의 monkeypatch 가 함
    T.decide("KR", "2026-12-24", 7)
    assert seen == [(sorted(rules["kr"]), "2026-12-23")]                                              # 전 거래일 기준으로 한 번
    for rb in (SMALL, MIXK):
        p = plan(rb)
        assert set(p["target"]) == set(rules["kr"]) and all(1900 <= q <= 2100 for q in p["target"].values()) and p["to20"] == dict.fromkeys(rules["kr"], 10 ** 8) and not p["why"]
    assert all(b["to20_count"] == 2 for b in T.report()["books"] if b["bot"] in ("조용한 소형주", "혼합 (한국)"))


@pytest.mark.parametrize("got", [True, False])
def test_day_that_ended_empty_without_turnover_is_redone_once(rules, monkeypatch, got):
    no_to20(rules)
    for rb in (SMALL, MIXK, KDAY):
        T.update(rb, acct(rb), lambda p: p.update(set="2026-12-24", status="done", target={}))
    if not got:
        monkeypatch.setattr(T, "closes", lambda L_, day: {})
    runs, real = [], T.decide
    monkeypatch.setattr(T, "decide", lambda *a, **k: runs.append((a[2:], k)) or real(*a, **k))
    assert at(kst(24, 10, 15)) == ["open KR"] and runs == [((75,), {})]                               # 개장 60분이 지났어도 늦음(late)으로 포기하지 않음
    for rb in (SMALL, MIXK):
        p = plan(rb)
        assert (bool(p["target"]), p["why"]) == ((True, "") if got else (False, "거래대금(to20) 자료 없음")) and set(p["want"]) == set(rules["kr"])
    assert at(kst(24, 10, 16)) == at(kst(24, 11)) == [] and len(runs) == 1
    arena(6)
    assert sorted(o.ticker for o in orders(SMALL)) == (rules["kr"] if got else [])                    # 그날 바로 주문


def test_late_account_does_not_use_up_the_redo(rules):
    """한 계좌는 아직 안 정했고 다른 계좌는 빈 채로 끝났을 때: 늦은 계좌만 포기하고 그다음에 다시 정함"""
    no_to20(rules)
    T.update(SMALL, acct(SMALL), lambda p: p.update(set="2026-12-24", status="done", target={}))
    assert at(kst(24, 10, 15)) == ["late KR", "open KR"]
    assert plan(SMALL)["target"] and not plan(SMALL)["why"] and "60분" in plan(MIXK)["why"]


# ── 순위 계좌 · 보유 배지 · 알림 ─────────────────────────────────────────
PH = M.PaperHolding


def ranked(key):
    db.session.expire_all()
    u = M.User.query.filter_by(provider="bot", provider_id=key).one()
    return u, {h.ticker: (h.quantity, float(h.purchase_price), h.currency) for h in PH.query.filter_by(user_id=u.id)}


def person():
    db.session.expire_all()
    u = M.User.query.get(900)
    return u.cash_balance, [[getattr(h, c.name) for c in PH.__table__.columns] for h in PH.query.filter_by(user_id=900)]


def test_ranking_account_follows_the_arena(rules):
    """혼합은 두 계좌를 합침. 사람의 모의투자는 한 글자도 안 바뀜"""
    px()
    bot_users()
    me = person()
    LR._agents(CLOCK["t"])
    own(MIXK, "111110.KQ", 100, kst(14, 10), 900), own(MIXU, "AAA", 10, et(14, 10), 80)
    own(UDAY, "AAA", 10, et(14, 10), 100), own(EARN, "AAA", 30, et(11, 10), 60)
    M.ArenaWallet.query.get(acct(MIXU).id).krw_cash = 40_000_000
    M.ArenaWallet.query.get(acct(MIXU).id).usd_cash = 1000
    db.session.commit()
    CLOCK["t"] += 60
    assert LR.L.mirror(CLOCK["t"]) == 0
    fx = float(EX._fx_valuation(acct(MIXU).id))
    u, H = ranked("rule_hybrid")
    assert u.cash_balance == pytest.approx(50_000_000 + 40_000_000 + 1000 * fx, abs=1) and H == {"111110.KQ": (100, 900., "KRW"), "AAA": (10, 80., "USD")}
    s, = M.AssetSnapshot.query.filter_by(user_id=u.id)
    total = sum(EX.equity_krw(acct(k).id) for k in (MIXK, MIXU))
    assert (s.total_assets_krw, s.cash_krw) == (total, u.cash_balance) and s.positions_value_krw == total - u.cash_balance
    assert ranked("rule_us_intraday")[1] == {"AAA": (40, 70., "USD")}                              # 같은 종목은 평단을 합쳐서
    assert ranked("rule_us_lead")[0].cash_balance == 100_000_000 and person() == me
    db.session.delete(M.ArenaPosition.query.filter_by(agent_id=acct(MIXK).id).one())
    db.session.commit()
    LR.L.mirror(CLOCK["t"] + 10)
    assert set(ranked("rule_hybrid")[1]) == {"AAA"} and person() == me and M.AssetSnapshot.query.filter_by(user_id=900).count() == 0
    assert M.AssetSnapshot.query.filter_by(user_id=u.id).count() == 1


def test_ranking_waits_for_rate_and_isolates_failures(rules, monkeypatch):
    px()
    bot_users()
    LR._agents(CLOCK["t"])
    M.ArenaWallet.query.get(acct(LEAD).id).usd_cash = 500
    own(SMALL, "111110.KQ", 100, kst(14, 10), 900)
    monkeypatch.setattr(EX, "_fx_valuation", lambda *a: None)
    with pytest.raises(RuntimeError):
        L.mirror(CLOCK["t"])
    assert ranked("rule_us_lead")[0].cash_balance == 1e8 and M.AssetSnapshot.query.filter_by(user_id=500 + list(T.RULE_KEYS).index("rule_us_lead")).count() == 0
    assert set(ranked("rule_kr_small")[1]) == {"111110.KQ"}


def test_holding_badge_reads_the_accounts(rules):
    LR._agents(CLOCK["t"])
    own(UDAY, "AAA", 10, et(14, 10), 100), own(EARN, "AAA", 30, et(11, 10), 60), own(MIXK, "111110.KQ", 100, kst(14, 9, 10), 900)
    old_book(LEAD, "2026-12-14", {"ZZZ": [76, 100., 5]})
    assert L.holding("AAA") == [("rule_us_intraday", 40, 70., "2026-12-11")]
    assert L.holding("111110.KQ") == [("rule_hybrid", 100, 900., "2026-12-14")] and L.holding("ZZZ") == []


def test_one_message_a_day_from_real_fills(rules):
    px()
    bot_users()
    db.session.add_all([M.UserSignalSubscription(user_id=900, strategy_keys="us-lead,hybrid", enabled=True), M.UserSignalSubscription(user_id=901, strategy_keys="us-lead", enabled=True, scope="watchlist")])
    db.session.commit()
    rules["close"].update(BBB=100.)
    LR._agents(CLOCK["t"])
    at(kst(23, 19))
    rules["open"] = {"AAA": 100., "BBB": 100.}
    at(et(23, 9, 40))
    assert not rules["mail"]                                                                        # 목표만 정했고 아직 체결이 없음
    arena(8)
    now = datetime.fromtimestamp(CLOCK["t"], timezone.utc)
    for _ in range(3):
        at(now)
    lead_ = [m for m in rules["mail"] if m[3].endswith("#us-lead")]
    assert [(u, t, l) for u, t, _, l in lead_] == [(900, "실적 주도주 · 2종목 매수", "/ai-bots?tab=lab#us-lead"), (901, "실적 주도주 · 1종목 매수", "/ai-bots?tab=lab#us-lead")] and "AAA Inc" in lead_[0][2]
    L._s["sent"].clear(), T._memo.clear()                                                           # 다시 켜져도 두 번 가지 않음
    at(et(23, 16, 30))
    arena(2)
    assert len([m for m in rules["mail"] if m[3].endswith("#us-lead")]) == 2


def test_no_fill_no_message(rules):
    px()
    bot_users()
    db.session.add(M.UserSignalSubscription(user_id=900, strategy_keys=",".join(L.SLUG), enabled=True))
    db.session.commit()
    LR._agents(CLOCK["t"])
    at(et(23, 16, 30))
    assert not rules["mail"] and M.AiCache.query.filter(M.AiCache.cache_key.like("rule_mail:%")).count() > 0


def test_owner_report_and_pool(intra):
    z = json.dumps(T.report(), ensure_ascii=False, default=str)
    assert "rule_us_lead" not in z.replace("rule_us_lead/", "") and len(T.report()["books"]) == 7
    assert T.us_day_pool() == ["AAA", "BBB", "CCC"]
    CLOCK["t"] += 9 * 86400
    assert T.us_day_pool() == []


def test_old_tables_stay_and_nothing_writes_them():
    names = {C.__tablename__ for C in OLD_TABLES}
    assert names == {"rule_state", "rule_sub_book", "rule_slippage_log", "lab_rule_cursors", "lab_rule_jobs", "lab_rule_daily_diffs"} and names <= set(M.db.metadata.tables)
    for f in ("bots/rule_trader.py", "bots/rule_launch.py", "services/lab_rules.py", "services/lab_api.py", "services/lab_runner.py"):
        s = open(os.path.join(ROOT, f), encoding="utf-8").read()
        assert "place_order" not in s or not f.startswith("bots/")
        assert not [w for w in ("LabRuleJob", "LabRuleCursor", "LabRuleDailyDiff", "RuleSlippageLog", 'D["Slip"]') if w in s], f
