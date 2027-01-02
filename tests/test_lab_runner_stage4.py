"""실험실 · 아레나 통합 4단계 — services/lab_runner.py(노코드 감시형 봇) · services/lab_api.py.
네트워크 없음: test_arena_exchange_pr2 의 인메모리 앱 · 가짜 2번 VM · 가짜 토스 재사용, 원장(place_order)은 진짜."""
import copy
import json
import os
import sys
import time
from datetime import date, datetime, timedelta
from decimal import Decimal as Dec

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
os.environ.setdefault("ARENA_SCHEDULER", "0")

import pytest

import bots.rule_data as R
import bots.rule_trader as T
import market.market_hours as MH
import models as M
import test_arena_exchange_pr2 as P2
from services import arena_exchange as EX, lab_api, lab_rules as LR, lab_runner as RUN

fresh = P2.fresh                                         # autouse: 매 테스트 DB · 캐시 초기화
db, CLOCK = M.db, P2.CLOCK
if "lab_api" not in P2.app.blueprints:
    P2.app._got_first_request = False
    P2.app.register_blueprint(lab_api.bp)
et = lambda h, m=0, d=15, s=0: datetime(2026, 12, d, h, m, s, tzinfo=P2.ET).timestamp()
kst = lambda h, m=0, d=15: datetime(2026, 12, d, h, m, tzinfo=P2.KST).timestamp()
KR1, KR2 = "005930.KS", "000660.KS"

CFG = {"version": 1, "market": "US", "sessions": ["regular"],
       "watchlist": {"source": "manual", "manual_tickers": ["AAA"], "max_candidates": 15, "min_avg_turnover_20d": 50000000},
       "entry": {"order_type": "LIMIT", "anchor": "pullback_from_high", "pullback_atr": 2.5, "vwap_prefilter_open_pct": 3.0, "max_slots": 5,
                 "slot_weight_pct": 20, "extended_slippage_bps": 40},
       "exit": {"stop_loss_pct": None, "take_profit_pct": None, "trailing_activate_pct": None, "trailing_stop_pct": None, "max_hold_days": 20, "force_close_eod": False}}
PX, DAILY, MIN, CALLS = {}, {}, {}, {"price": [], "daily": [], "minute": []}


def cfg(**kw):
    """cfg(entry__max_slots=2, market="KR") 처럼 일부만 바꾼 설정"""
    z = copy.deepcopy(CFG)
    for k, v in kw.items():
        a, _, b = k.partition("__")
        if b:
            z[a][b] = v
        else:
            z[a] = v
    return z


def daily(t):
    """20일 고가 110 · 변동폭 4 · 전일 종가 105 → 2.5배 눌림 목표가 100. 오늘 봉은 TODAY 에 있을 때만"""
    CALLS["daily"].append(t)
    if t in DAILY and DAILY[t] is None:
        raise RuntimeError("끊김")
    d, k = (date(2026, 12, 14), 700 if t.endswith(".KS") else 1)
    rows = []
    while len(rows) < 25:
        if MH.is_trading_day("KR" if k > 1 else "US", d):
            rows.append((d, 105. * k, 107. * k, 103. * k, 105. * k))
        d -= timedelta(days=1)
    rows.reverse()
    rows[9] = (*rows[9][:4], 106. * k)
    rows[10] = (rows[10][0], 105. * k, 110. * k, 106. * k, 105. * k)
    return rows + DAILY.get(t, [])


def bars_at(px, n=60, vol=100.):
    return [(i, px, px, px, px, vol) for i in range(n)]


def minutes(t, market, day, until=None, have=None):
    CALLS["minute"].append((t, until, len(have or [])))
    if t in MIN:
        v = MIN[t]
        return v if v is None else [b for b in v if b[0] < until]
    return bars_at(PX[t], until)


def prices(ts):
    CALLS["price"].append(list(ts))
    return {t: {"price": PX[t], "timestamp": CLOCK["t"] - 2} for t in ts if PX.get(t)}


@pytest.fixture(autouse=True)
def _env(monkeypatch, fresh):
    monkeypatch.setenv("LAB_RUNNER_ENABLED", "1")
    monkeypatch.delenv("ARENA_TRAILING_STOP_ENABLED", raising=False)
    for m in (PX, DAILY, MIN):
        m.clear()
    for v in CALLS.values():
        v.clear()
    RUN.init({"db": db, "Universe": M.RuleUniverse, "prices": prices, "daily": daily, "minutes": minutes})
    monkeypatch.setitem(LR.L.D, "AiCache", M.AiCache), monkeypatch.setitem(LR.T.R.D, "db", db)
    monkeypatch.setitem(LR.T.R.D, "SubBook", M.RuleSubBook), monkeypatch.setitem(LR.T.R.D, "State", M.RuleState)
    CLOCK["t"] = P2.US_OPEN
    for t in ("AAA", "BBB", "CCC", "DDD"):
        P2.BARS[t] = (100, 50_000_000)
    P2.ADMIN["on"], P2.USER["u"] = True, P2.FakeUser(1)


def bot(c=None, name="봇", **kw):
    return EX.create_lab_agent(f"nc-{M.ArenaAgent.query.count()}", name, strategy_config=RUN.validate_strategy_config(c or CFG), now=CLOCK["t"] - 60, **kw)


def px(t, v, fill=None, **kw):
    """화면 시세와 1티어 확인가를 같이 넣음. 체결되게 확인가는 조금 낮게"""
    PX[t] = v
    P2.t1(t, fill or (v if t.endswith(".KS") else round(v * .999, 2)), **kw)


def tick(sec=20, n=1):
    r = 0
    for _ in range(n):
        CLOCK["t"] += sec
        for q in P2.QUOTES.values():
            if q.get("trade_ts"):
                q["trade_ts"] = q["recv_ts"] = CLOCK["t"] - 1
        r += RUN.tick()
    return r


def orders(**kw):
    db.session.expire_all()
    return M.ArenaOrder.query.filter_by(**kw).order_by(M.ArenaOrder.id).all()


def item(a, t="AAA"):
    return next(z for z in RUN.snapshot(a.id)["items"] if z["ticker"] == t)


def held(a, t="AAA"):
    db.session.expire_all()
    return M.ArenaPosition.query.filter_by(agent_id=a.id, ticker=t).first()


# ── 1. 설정 검사 ────────────────────────────────────────────────────────
def test_example_config_is_accepted_and_filled():
    ex = cfg(watchlist__source="rule_us_pool", watchlist__manual_tickers=[])
    assert RUN.validate_strategy_config(ex) == ex and RUN.validate_strategy_config(RUN.validate_strategy_config(ex)) == ex
    z = RUN.validate_strategy_config({"version": 1, "market": "KR", "watchlist": {"source": "top_turnover"}, "entry": {"anchor": "vwap"}, "exit": {"force_close_eod": True}})
    assert z["sessions"] == ["regular"] and z["watchlist"]["min_avg_turnover_20d"] is None and z["exit"]["max_hold_days"] is None and z["entry"]["max_slots"] == 5


NONE = {"stop_loss_pct": None, "take_profit_pct": None, "trailing_stop_pct": None, "max_hold_days": None, "force_close_eod": False}


@pytest.mark.parametrize("bad", [
    cfg(hello=1), cfg(entry__foo=1), cfg(exit__foo=1), cfg(watchlist__foo=1), cfg(version=2), cfg(version=True), cfg(market="JP"),
    cfg(watchlist__max_candidates=0), cfg(watchlist__max_candidates=16), cfg(watchlist__max_candidates=3.5), cfg(entry__max_slots=0), cfg(entry__max_slots=21),
    cfg(entry__slot_weight_pct=0), cfg(entry__slot_weight_pct=101), cfg(entry__pullback_atr=-1), cfg(entry__pullback_atr=float("nan")), cfg(entry__extended_slippage_bps=-1),
    cfg(entry__max_slots=True), cfg(entry__max_slots="5"), cfg(entry__order_type="MARKET"), cfg(entry__anchor="open"), cfg(watchlist__source="x"),
    cfg(exit__stop_loss_pct=-5), cfg(exit__stop_loss_pct=100), cfg(exit__take_profit_pct=0), cfg(exit__trailing_stop_pct=float("inf")), cfg(exit__max_hold_days=0),
    cfg(exit__trailing_activate_pct=10), cfg(exit__force_close_eod=1), cfg(exit=NONE), cfg(exit={**NONE, "trailing_activate_pct": 5}), cfg(exit={}), cfg(exit=None),
    cfg(sessions=[]), cfg(sessions=["regular", "regular"]), cfg(sessions=["nxt"]), cfg(market="KR", sessions=["pre"]), cfg(sessions="regular"),
    cfg(sessions=["regular", "pre"], entry__anchor="vwap"), cfg(sessions=["after"], entry__anchor="vwap"),
    cfg(watchlist__manual_tickers=[]), cfg(watchlist__manual_tickers=["005930.KS"]), cfg(watchlist__manual_tickers=["!!"]), cfg(watchlist__manual_tickers=[1]),
    cfg(watchlist__manual_tickers=[f"A{chr(65 + i)}" for i in range(16)]), cfg(market="KR", watchlist__source="rule_us_pool", watchlist__manual_tickers=[]), None, [], "x"])
def test_bad_config_is_refused(bad):
    with pytest.raises(EX.ArenaError) as e:
        RUN.validate_strategy_config(bad)
    assert e.value.status == 400


@pytest.mark.parametrize("x", [{"stop_loss_pct": 5}, {"take_profit_pct": 5}, {"trailing_stop_pct": 5}, {"max_hold_days": 5}, {"force_close_eod": True}])
def test_one_exit_is_enough(x):
    assert RUN.validate_strategy_config(cfg(exit={**NONE, **x}))


# ── 2. 진입 ─────────────────────────────────────────────────────────────
def test_pullback_waits_then_buys_once():
    a = bot(cfg(exit__stop_loss_pct=7, exit__take_profit_pct=20, exit__trailing_stop_pct=8, exit__trailing_activate_pct=10))
    px("AAA", 104)
    assert tick() == 0 and not CALLS["minute"]                          # 목표가에서 4% → 1분봉도 안 봄
    z = item(a)
    assert (z["target_price"], z["anchor_price"], z["distance_pct"], z["tier"], z["reason"]) == (100, 110, 4.0, "poll20s", "목표가 대기")
    px("AAA", 101.5)
    assert tick() == 0 and CALLS["minute"]                              # 2% 안 → 1분봉 확인 시작
    px("AAA", 99.8)
    assert tick() == 1
    o, = orders()
    p = held(a)
    lim = Dec("100.00")                                                 # 99.8 × 1.003 은 목표가를 넘어 목표가까지만
    assert o.status == "FILLED" and Dec(o.limit_price) == lim and o.idempotency_key == f"lab:nc:{a.id}:1:2026-12-15:AAA:buy:1"
    assert (Dec(p.stop_loss_price), Dec(p.take_profit_price), Dec(p.trailing_stop_pct), Dec(p.trailing_activate_pct)) == (93, 120, 8, 10)
    assert p.qty * 100 * 1300 == pytest.approx(1e8 * .2 * .985, rel=.01)
    j = M.ArenaJournal.query.filter_by(agent_id=a.id).one()
    assert 10 <= len(j.headline) <= 120 and 30 <= len(j.reasoning) <= 1000 and 10 <= len(j.invalidation) <= 300 and "손절 -7%" in j.invalidation
    assert tick(n=5) == 0 and len(orders()) == 1 and item(a)["reason"] == "보유 중"


def test_todays_high_raises_the_target():
    a = bot()
    px("AAA", 111)
    tick()
    MIN["AAA"] = bars_at(105, 50) + [(50, 105, 114, 105, 105, 10)] + [(i, 105, 105, 103.5, 104, 10) for i in range(51, 90)]        # 20초 시세가 놓친 고가 114
    px("AAA", 102.5)
    tick()
    assert item(a)["target_price"] == 104 and len(orders()) == 1


def test_pullback_needs_a_minute_bar_at_the_target():
    a = bot()
    px("AAA", 99)
    MIN["AAA"] = bars_at(103, 390)
    assert tick(n=3) == 0 and item(a)["reason"] == "1분봉 확인 대기"
    MIN["AAA"] = None
    RUN._MIN.clear()
    assert tick(n=3) == 0 and item(a)["reason"] == "1분봉 대기" and not orders()


def test_vwap_entry_and_prefilter():
    a = bot(cfg(entry__anchor="vwap", watchlist__manual_tickers=["AAA", "BBB", "CCC"]))
    DAILY.update({t: [(date(2026, 12, 15), 100., 106., 99., 100.)] for t in ("AAA", "BBB", "CCC")})        # 장중에 켜짐: 오늘 일봉으로 시가를 앎
    MIN["AAA"] = [(0, 100, 102, 99, 102, 100.), (1, 102, 103, 101, 102, 300.)] + [(i, 101.75, 101.75, 101.75, 101.75, 100.) for i in range(2, 9)]      # (101×100 + 102×300) ÷ 400
    MIN["BBB"], MIN["CCC"] = bars_at(100), None
    CLOCK["t"] = et(9, 38)
    px("AAA", 101.5), px("BBB", 104), px("CCC", 100)
    assert tick() == 1
    assert item(a)["target_price"] == 101.75 and held(a) is not None
    assert item(a, "BBB")["reason"] == "시가에서 멀어 제외" and item(a, "CCC")["reason"] == "1분봉 대기"
    assert {c[0] for c in CALLS["minute"]} == {"AAA", "CCC"} and not held(a, "BBB") and not held(a, "CCC")


def test_vwap_waits_five_minutes_and_five_bars():
    a = bot(cfg(entry__anchor="vwap"))
    DAILY["AAA"] = [(date(2026, 12, 15), 100., 106., 99., 100.)]
    MIN["AAA"] = [(0, 100, 104, 100, 104, 100.)] + bars_at(100, 390)[1:]        # 첫 봉이 VWAP 위에서 끝남
    px("AAA", 100)
    CLOCK["t"] = et(9, 34, s=10)
    assert tick() == 0 and item(a)["reason"] == "개장 5분 대기" and item(a)["target_price"]
    CLOCK["t"] = et(9, 34, s=40)
    assert tick() == 1 and held(a)                                      # 9:35:00
    MIN["BBB"] = [b for b in MIN["AAA"] if b[0] not in (1, 2)]          # 거래가 없던 분이 있어 봉이 아직 넷
    b = bot(cfg(entry__anchor="vwap", watchlist__manual_tickers=["BBB"]), "봇2")
    DAILY["BBB"] = DAILY["AAA"]
    px("BBB", 100)
    CLOCK["t"] = et(9, 36)
    assert tick() == 0 and item(b, "BBB")["reason"] == "개장 5분 대기"
    CLOCK["t"] = et(9, 37)
    assert tick() == 1 and held(b, "BBB")


def test_vwap_only_buys_what_came_down_from_above():
    a = bot(cfg(entry__anchor="vwap", watchlist__manual_tickers=["AAA", "BBB"]))
    for t in ("AAA", "BBB"):
        DAILY[t] = [(date(2026, 12, 15), 100., 106., 97., 100.)]
        px(t, 98)
    down = [(i, 101 - i * .1, 101 - i * .1, 100 - i * .1, 100 - i * .1, 100.) for i in range(30)]       # 처음부터 내리기만 함
    MIN["AAA"], MIN["BBB"] = down, down[:10] + [(10, 100, 103, 100, 103, 100.)] + down[11:]              # 11번째 봉만 VWAP 위에서 끝남
    CLOCK["t"] = et(10, 0)
    assert tick() == 1 and held(a) is None and held(a, "BBB")
    assert item(a)["reason"] == "VWAP 위에 있던 적 없음" and not RUN.was_above_vwap(down) and RUN.was_above_vwap(MIN["BBB"])
    assert not RUN.was_above_vwap(bars_at(100)) and not RUN.was_above_vwap([])


def test_vwap_bars_continue_from_have():
    bot(cfg(entry__anchor="vwap"))
    CLOCK["t"] = et(9, 35, s=30)
    DAILY["AAA"] = [(date(2026, 12, 15), 100., 100., 100., 100.)]
    MIN["AAA"] = bars_at(99, 390)
    px("AAA", 100)
    tick(n=6)
    assert CALLS["minute"][:2] == [("AAA", 5, 0), ("AAA", 6, 5)]        # 같은 분에는 다시 안 받고, 받은 것 뒤만


def test_vwap_number():
    assert RUN.vwap([(0, 1, 12, 9, 9, 100.), (1, 1, 21, 18, 21, 300.)]) == (10 * 100 + 20 * 300) / 400 and RUN.vwap([(0, 1, 1, 1, 1, 0.)]) is None


def test_minutes_limits_and_rule_data_goes_first(monkeypatch):
    names = [f"A{chr(65 + i)}" for i in range(15)]
    a = bot(cfg(watchlist__manual_tickers=names, watchlist__min_avg_turnover_20d=None))
    b = bot(cfg(watchlist__manual_tickers=["ZA", "ZB"]), "봇2")
    for t in names + ["ZA", "ZB"]:
        px(t, 101)
    monkeypatch.setattr(T, "urgent", lambda *k: pytest.fail("urgent 를 부르면 안 됨"))
    with R._LOCK:
        assert tick() == 0 and not CALLS["minute"]
        px("AA", 99)
        assert tick() == 0 and item(a, "AA")["reason"] == "1분봉 대기 (규칙 봇 계산 중)"
    tick()
    assert len(CALLS["minute"]) == RUN.MAX_MINUTE and CALLS["minute"][0][0] == "AA"      # 목표가 안의 종목이 먼저
    tick()
    assert {c[0] for c in CALLS["minute"]} == set(names) | {"ZA", "ZB"}
    assert not R._LOCK.locked()
    src = open(RUN.__file__, encoding="utf-8").read()
    assert "urgent" not in src and "_LOCK.acquire" not in src and "sleep(" not in src and "Thread(" not in src


@pytest.mark.parametrize("ts,why", [(-300, "체결 시각이 오래됨"), (None, "체결 시각이 오래됨")])
def test_old_quote_does_not_buy(ts, why):
    a = bot()
    PX["AAA"] = 99
    RUN.D["prices"] = lambda L: {t: {"price": 99, "timestamp": ts and CLOCK["t"] + ts} for t in L}
    assert tick(n=2) == 0 and item(a)["reason"] == why


def test_split_like_drop_does_not_buy():
    a = bot()
    px("AAA", 50)
    assert tick(n=2) == 0 and "액면분할" in item(a)["reason"]


def test_slots_and_no_second_buy_same_day():
    a = bot(cfg(watchlist__manual_tickers=["AAA", "BBB", "CCC"], entry__max_slots=2, exit__stop_loss_pct=5))
    for t in ("AAA", "BBB", "CCC"):
        px(t, 99)
    assert tick() == 2 and {o.ticker for o in orders()} == {"AAA", "BBB"} and "빈 자리 없음" in item(a, "CCC")["reason"]
    P2.t1("AAA", 90)                                                    # 원장이 손절
    for _ in range(3):
        CLOCK["t"] += 11
        P2.QUOTES["AAA"]["trade_ts"] = CLOCK["t"]
        EX.process_ticker("AAA", CLOCK["t"])
    assert held(a) is None
    px("AAA", 99)
    tick(n=10)
    assert held(a) is None and held(a, "CCC") is not None and "오늘 이미 매매함" in item(a)["reason"]


def test_unfilled_buy_is_cancelled_and_tried_three_times():
    a = bot()
    PX["AAA"] = 99
    P2.QUOTES["AAA"] = {"tier": 2, "status": "stale", "confirmed_price": None, "polled": {"price": "99", "ts": CLOCK["t"] + 9000}}
    tick(n=60)
    assert [o.status for o in orders()] == ["CANCELLED"] * 3 and [o.idempotency_key[-1] for o in orders()] == ["1", "2", "3"]
    w = P2.wallet(a)
    assert int(w.reserved_krw) == 0 and Dec(w.reserved_usd) == 0


# ── 3. 장외 · 한도 ──────────────────────────────────────────────────────
EXT = dict(sessions=["regular", "pre", "after"], watchlist__min_avg_turnover_20d=None)


def test_extended_us_slippage_and_grade():
    a = bot(cfg(watchlist__manual_tickers=["AAA", "BBB"], **EXT))
    P2.BARS["BBB"] = (100, 100_000)                                     # B등급
    CLOCK["t"] = et(8, 0)
    px("AAA", 99.7), px("BBB", 99)
    assert tick() == 0                                                  # 100 × (1 - 0.4%) = 99.6 보다 높음
    assert item(a)["reason"] == "목표가 대기" and "A등급만" in item(a, "BBB")["reason"] and not CALLS["minute"]
    px("AAA", 99.6)
    assert tick() == 1
    o, = orders()
    assert o.session == "extended" and Dec(o.limit_price) == Dec("100.00") and o.ticker == "AAA"


def test_regular_only_bot_ignores_extended():
    a = bot()
    CLOCK["t"] = et(8, 0)
    px("AAA", 90)
    assert tick(n=3) == 0 and item(a)["reason"] == "장 시간 아님" and len(CALLS["price"]) == 1       # 볼 장이 없으면 10분에 한 번


def test_overnight_never_buys():
    a = bot(cfg(**EXT))
    CLOCK["t"] = et(22, 0)
    px("AAA", 90)
    assert tick(n=2) == 0 and RUN.snapshot(a.id)["session"] == "closed"


def test_extended_kr_needs_nxt():
    c = cfg(market="KR", sessions=["regular", "nxt"], watchlist__manual_tickers=[KR1, KR2], watchlist__min_avg_turnover_20d=None)
    a = bot(c)
    P2.NXT[KR1] = P2._nxt(is_nxt_listed=True)
    CLOCK["t"] = kst(16, 0)
    px(KR1, 69000), px(KR2, 69000)                                      # 목표가 70,000
    assert tick() == 1
    assert [o.ticker for o in orders()] == [KR1] and "NXT" in item(a, KR2)["reason"]
    assert Dec(orders()[0].limit_price) % 100 == 0


def test_turnover_cap_regular_and_extended():
    P2.BARS["AAA"] = (100, 600_000)                                     # 하루 6천만 달러 → 1% 60만 · 0.1% 6만
    a = bot(cfg(entry__slot_weight_pct=100, **EXT), initial_krw=10_000_000_000)
    px("AAA", 99)
    tick()
    o, = orders()
    assert o.req_qty == int(600_000 / float(o.limit_price)) and o.req_qty * float(o.limit_price) <= 600_000
    b = bot(cfg(entry__slot_weight_pct=100, **EXT), "봇2", initial_krw=10_000_000_000)
    CLOCK["t"] = et(8, 0, 16)
    M.ArenaAgent.query.get(a.id).is_enabled = False
    db.session.commit()
    tick()
    o, = orders(agent_id=b.id)
    assert o.session == "extended" and o.req_qty == int(60_000 / float(o.limit_price))


def test_cash_cap_same_formula_as_stage3():
    a = bot(cfg(entry__slot_weight_pct=60, watchlist__manual_tickers=["AAA", "BBB", "CCC"]))
    for t in ("AAA", "BBB", "CCC"):
        px(t, 99)
    tick(n=3)                                                           # 60% → 남은 현금 → 지정가보다 싸게 사고 남은 몇 주
    x, y, z = orders()
    assert {o.status for o in (x, y, z)} == {"FILLED"} and x.req_qty * .8 > y.req_qty > x.req_qty * .5 and z.req_qty <= 5
    assert not M.ArenaOrder.query.filter_by(status="REJECTED").count()
    w = P2.wallet(a)
    assert int(w.krw_cash) >= 0 and LR.free_cash(w, "US", CLOCK["t"])[0] < 100


def test_unknown_or_low_turnover_is_skipped():
    a = bot(cfg(watchlist__manual_tickers=["AAA", "BBB"], watchlist__min_avg_turnover_20d=6_000_000_000))
    P2.BARS["BBB"] = (0, 0)
    px("AAA", 99), px("BBB", 99)
    assert tick(n=2) == 0 and "거래대금 부족" in item(a)["reason"] and "거래대금" in item(a, "BBB")["reason"]


# ── 4. 매도 ─────────────────────────────────────────────────────────────
def give(a, t="AAA", day=15, qty=10, at=None):
    p = M.ArenaPosition(agent_id=a.id, ticker=t, market="US", qty=qty, reserved_qty=0, avg_price=Dec(100), avg_fx_rate=Dec(1300), cost_basis_krw=1000, currency="USD",
                        opened_at=EX._utc_naive(at or et(11, 0, day)))
    db.session.add(p)
    db.session.commit()
    return p


def test_max_hold_days_sells_before_close(monkeypatch):
    monkeypatch.setenv("LAB_RUNNER_ENABLED", "0")                       # 꺼져 있어도 매도는 함
    a = bot(cfg(exit__max_hold_days=3), is_enabled=False)
    give(a, day=11)                                                     # 금 · 월 · 화 = 3거래일
    px("AAA", 120, fill=120)
    CLOCK["t"] = et(12, 0, 14)
    assert tick() == 0
    CLOCK["t"] = et(15, 30)
    assert tick() == 0
    CLOCK["t"] = et(15, 40)
    assert tick() == 1 and held(a) is None
    o, = orders()
    j = M.ArenaJournal.query.filter_by(agent_id=a.id).one()
    assert o.side == "SELL" and o.idempotency_key.endswith(":AAA:sell:1") and "3거래일 만기" in j.reasoning
    assert all(lo <= len(getattr(j, k)) <= hi for k, (lo, hi) in EX.JOURNAL_LIMITS.items())


def test_force_close_eod_and_no_late_buy():
    a = bot(cfg(exit__force_close_eod=True, exit__max_hold_days=None))
    px("AAA", 99)
    CLOCK["t"] = et(15, 30)
    assert tick() == 1 and held(a)
    CLOCK["t"] = et(15, 45)
    P2.t1("AAA", 99.5)
    assert tick() == 1 and held(a) is None
    b = bot(cfg(exit__force_close_eod=True, exit__max_hold_days=None), "봇2")
    assert tick(n=2) == 0 and "당일 청산 시간" in item(b)["reason"] and not orders(agent_id=b.id)


def test_missed_close_is_sold_at_next_open_and_repriced():
    a = bot(cfg(exit__force_close_eod=True))
    give(a, day=14)
    PX["AAA"] = 104
    P2.QUOTES["AAA"] = {"tier": 2, "status": "stale", "confirmed_price": None, "polled": {"price": "104", "ts": CLOCK["t"] + 9000}}
    CLOCK["t"] = et(9, 30)
    assert tick() == 1
    tick(n=5)
    o = orders()
    assert [x.status for x in o][:2] == ["CANCELLED", "PENDING"] and Dec(o[1].limit_price) < Dec(o[0].limit_price)


def test_half_day_close():
    assert RUN._due(cfg(exit__force_close_eod=True), "US", et(10, 0, 24), et(12, 45, 24)) and not RUN._due(cfg(exit__force_close_eod=True), "US", et(10, 0, 24), et(12, 30, 24))


# ── 5. 끄기 ─────────────────────────────────────────────────────────────
@pytest.mark.parametrize("env", ["0", None])
def test_switch_off_watches_but_never_buys(monkeypatch, env):
    monkeypatch.setenv("LAB_RUNNER_ENABLED", env) if env else monkeypatch.delenv("LAB_RUNNER_ENABLED")
    a = bot(cfg(exit__stop_loss_pct=5))
    p = give(a, "BBB")
    p.stop_loss_price = Dec(95)
    db.session.commit()
    px("AAA", 99)
    assert tick(n=3) == 0 and item(a)["reason"] == "조건 충족 · 신규 매수 꺼짐" and not orders()
    P2.t1("BBB", 90)
    for _ in range(3):
        CLOCK["t"] += 11
        P2.QUOTES["BBB"]["trade_ts"] = CLOCK["t"]
        EX.process_ticker("BBB", CLOCK["t"])
    assert held(a, "BBB") is None                                       # 자동 손절은 그대로


def test_disabled_bot_cancels_waiting_buy_and_leaves_watch():
    a = bot()
    PX["AAA"] = 99
    P2.QUOTES["AAA"] = {"tier": 2, "status": "stale", "confirmed_price": None, "polled": {"price": "99", "ts": CLOCK["t"] + 9000}}
    tick()
    assert orders()[0].status == "PENDING"
    a.is_enabled = False
    db.session.commit()
    tick()
    assert orders()[0].status == "CANCELLED" and RUN.snapshot(a.id)["items"] == []


def test_config_changed_during_the_round_blocks_the_order():
    a = bot()
    px("AAA", 99)
    bots = RUN._bots()
    a.strategy_config_json = json.dumps(RUN.validate_strategy_config(cfg(entry__max_slots=1)))
    db.session.commit()
    RUN.watch(bots, CLOCK["t"], True, 4)
    assert not orders()


def test_nothing_to_do_without_bots():
    assert tick() == 0 and not CALLS["price"]


# ── 6. 감시 후보 · 상한 · 오늘 값 ───────────────────────────────────────
def universe(n, market="US"):
    names = [f"{chr(65 + i // 26)}{chr(65 + i % 26)}X" for i in range(n)]
    db.session.add_all([M.RuleUniverse(market=market, ticker=t, name=t, cap_rank=i + 1, turnover=1e9 - i * 1e6) for i, t in enumerate(names)])
    db.session.commit()
    return names


def test_sources(monkeypatch):
    monkeypatch.setitem(LR.L._s, "rec", {"date": "2026-12-14", "done": "x"})
    n = universe(40)
    top = RUN.validate_strategy_config(cfg(watchlist__source="top_turnover", watchlist__manual_tickers=[], watchlist__max_candidates=7))
    assert RUN.candidates(top, CLOCK["t"]) == n[:7]
    assert RUN.candidates({**top, "watchlist": {**top["watchlist"], "min_avg_turnover_20d": 1e9 - 2.5e6}}, CLOCK["t"]) == n[:3]
    pool = {**top, "watchlist": {**top["watchlist"], "source": "rule_us_pool"}}
    assert RUN.candidates(pool, CLOCK["t"]) == []
    RUN._SRC.clear()
    a = LR._agents(CLOCK["t"])["rule_us_intraday/day"]                  # 미국 하루 보유가 어젯밤 정한 대상
    LR.T.update(a.rule_book, a, lambda p: p.update(as_of="2026-12-14", pool=[n[30], n[5], n[9]]))
    assert RUN.candidates(pool, CLOCK["t"]) == [n[5], n[9], n[30]]
    RUN._SRC.clear()
    LR.T.update(a.rule_book, a, lambda p: p.update(as_of="2026-12-04"))
    assert RUN.candidates(pool, CLOCK["t"]) == []                       # 이레 넘게 지난 대상은 쓰지 않음


def test_total_cap_is_shared_fairly():
    L = [[f"{i}-{k}" for k in range(15)] for i in range(10)]
    got = RUN.share_out(L)
    assert len(got) == RUN.MAX_TICKERS and all(sum(t in got for t in x) == 12 for x in L)


def test_one_price_call_and_ws_tier():
    a, b = bot(cfg(watchlist__manual_tickers=["AAA", "BBB"])), bot(cfg(watchlist__manual_tickers=["BBB", "CCC"]), "봇2")
    give(b, "BBB")
    for t in ("AAA", "BBB", "CCC"):
        px(t, 104)
    tick()
    assert len(CALLS["price"]) == 1 and sorted(CALLS["price"][0]) == ["AAA", "BBB", "CCC"]
    assert item(a, "BBB")["tier"] == "ws" and item(a, "AAA")["tier"] == "poll20s"


def test_running_open_and_high_from_the_bell():
    bot(cfg(watchlist__min_avg_turnover_20d=None))
    CLOCK["t"] = et(9, 29, s=20)
    RUN.D["prices"] = lambda L: {t: {"price": PX[t], "timestamp": PX.get("ts", CLOCK["t"])} for t in L}
    PX["AAA"] = 108
    tick()                                                              # 9:29:40 개장 전
    PX.update(AAA=106, ts=et(9, 30, s=1))
    tick(25)
    PX.update(AAA=107)
    tick()
    L = RUN._LIVE["AAA"]
    assert (L["open"], L["high"]) == (106, 107) and len(CALLS["daily"]) == 1


def test_restart_in_the_day_reads_todays_bar_once():
    a = bot()
    DAILY["AAA"] = [(date(2026, 12, 15), 109., 113., 101., 104.)]
    px("AAA", 108)
    tick(n=3)
    assert (RUN._LIVE["AAA"]["open"], item(a)["target_price"]) == (109, 103) and CALLS["daily"] == ["AAA"]


def test_daily_refreshes_once_after_close_and_retries_failures():
    bot(cfg(watchlist__manual_tickers=["AAA", "BBB"]))
    DAILY["BBB"] = None
    px("AAA", 104), px("BBB", 104)
    tick(n=3)
    assert CALLS["daily"].count("AAA") == CALLS["daily"].count("BBB") == 1       # 못 받은 것은 10분 뒤에
    CLOCK["t"] = et(16, 31)
    DAILY["BBB"] = []
    tick(n=3)
    assert CALLS["daily"].count("AAA") == 2 and CALLS["daily"].count("BBB") == 2 and RUN._DAY["AAA"]["key"] == date(2026, 12, 15)


def test_errors_do_not_escape(monkeypatch):
    bot()
    monkeypatch.setattr(RUN, "candidates", lambda *k: 1 / 0)
    assert tick() == 0


# ── 7. API ──────────────────────────────────────────────────────────────
U = "/api/arena/v1/lab"


@pytest.fixture
def web():
    return P2.app.test_client()


def make(web, name="눌림목", **kw):
    r = web.post(f"{U}/agents", json={"name": name, "strategy_config": CFG, **kw})
    assert r.status_code == 201, r.get_json()
    return r.get_json()["agent"]


def test_api_is_owner_only(web):
    i = make(web)["id"]
    P2.ADMIN["on"] = False
    calls = [("get", "/overview"), ("get", f"/agents/{i}"), ("post", "/agents"), ("post", f"/agents/{i}/clone"), ("patch", f"/agents/{i}"), ("post", f"/agents/{i}/reset"), ("delete", f"/agents/{i}")]
    for user, code in ((P2.FakeUser(2), 403), (None, 401)):
        P2.USER["u"] = user
        for m, u in calls:
            r = getattr(web, m)(U + u, **({} if m == "get" else {"json": {}}))
            assert (r.status_code, r.headers["Cache-Control"]) == (code, "no-store"), u
    assert M.ArenaAgent.query.count() == 1


def test_api_create_and_errors(web):
    a = make(web, initial_krw=50_000_000)
    assert a["strategy_config"] == CFG and (a["is_enabled"], a["attempt_no"], a["return_pct"], a["max_slots"], a["clone_count"], a["watch_count"]) == (True, 1, 0, 5, 0, 0)
    for body, code in (({"name": "눌림목", "strategy_config": CFG}, 409), ({"name": "x", "strategy_config": cfg(exit=NONE)}, 400), ({"name": "x"}, 400), ({"name": "", "strategy_config": CFG}, 400),
                       ({"name": "x", "strategy_config": CFG, "zzz": 1}, 400), ({"name": "x", "strategy_config": CFG, "initial_krw": 1}, 400), ([], 400),
                       ({"name": "x", "strategy_config": CFG, "is_enabled": "yes"}, 400)):
        assert web.post(f"{U}/agents", json=body).status_code == code, body
    assert M.ArenaAgent.query.count() == 1 and web.get(f"{U}/agents/999").status_code == 404
    P2.mk_agent()
    assert web.get(f"{U}/agents/2").status_code == 404                  # 실험실이 아닌 계좌
    assert "눌림목" not in web.get("/api/arena/v1/public/leaderboard").get_data(as_text=True)


def test_api_clone(web):
    a = make(web)
    r = web.post(f"{U}/agents/{a['id']}/clone")
    b = r.get_json()["agent"]
    assert r.status_code == 201 and (b["name"], b["is_enabled"], b["cloned_from_agent_id"], b["strategy_config"]) == ("눌림목 변형 1", False, a["id"], CFG)
    assert web.post(f"{U}/agents/{a['id']}/clone", json={"strategy_config": cfg(entry__pullback_atr=3), "is_enabled": True}).get_json()["agent"]["name"] == "눌림목 변형 2"
    L = web.get(f"{U}/overview").get_json()["nocode_bots"]
    assert [x["clone_count"] for x in L] == [2, 0, 0] and L[2]["strategy_config"]["entry"]["pullback_atr"] == 3


def test_api_toggle_keeps_round_and_config_change_starts_new_one(web):
    i = make(web)["id"]
    patch = lambda **kw: web.patch(f"{U}/agents/{i}", json=kw).get_json()
    r = patch(strategy_config=cfg(entry__max_slots=4))
    assert (r["reset"], r["agent"]["attempt_no"], r["agent"]["max_slots"]) == (False, 1, 4)      # 아직 매매한 적이 없음
    px("AAA", 99)
    assert tick() == 1
    r = patch(is_enabled=False)
    assert (r["agent"]["is_enabled"], r["agent"]["attempt_no"], r["agent"]["positions_count"]) == (False, 1, 1)
    assert patch(is_enabled=True, strategy_config=cfg(entry__max_slots=4))["agent"]["attempt_no"] == 1      # 같은 설정
    assert web.patch(f"{U}/agents/{i}", json={"strategy_config": cfg(exit=NONE)}).status_code == 400
    r = patch(strategy_config=cfg(entry__max_slots=3))
    assert (r["reset"], r["agent"]["attempt_no"], r["agent"]["positions_count"], r["agent"]["max_slots"], r["agent"]["return_pct"]) == (True, 2, 0, 3, 0)
    assert tick() == 1 and orders()[-1].idempotency_key.startswith(f"lab:nc:{i}:2:")              # 새 회차는 같은 날에도 다시 삼
    r = web.post(f"{U}/agents/{i}/reset").get_json()
    assert r["attempt_no"] == r["agent"]["attempt_no"] == 3 and not held(M.ArenaAgent.query.get(i))
    assert web.patch(f"{U}/agents/{i}", json={}).status_code == web.patch(f"{U}/agents/{i}", json={"attempt_no": 9}).status_code == 400


def test_api_detail_nocode(web):
    i = make(web, strategy_config=cfg(watchlist__manual_tickers=["AAA", "BBB"], exit__stop_loss_pct=7, exit__take_profit_pct=30, exit__trailing_stop_pct=5, exit__trailing_activate_pct=10))["id"]
    px("AAA", 99), px("BBB", 104)
    tick(), tick()
    P2.t1("AAA", 115)
    EX.process_ticker("AAA", CLOCK["t"])
    z = web.get(f"{U}/agents/{i}").get_json()
    p, = z["positions"]
    f = lambda k: float(p[k])
    assert (f("price"), f("peak_price"), f("trailing_stop_price")) == (115, 115, pytest.approx(109.25)) and f("stop_loss_price") < f("entry_price") < f("take_profit_price")
    w = next(x for x in z["watch"]["items"] if x["ticker"] == "BBB")
    assert set(w) >= {"ticker", "price", "target_price", "distance_pct", "tier", "reason"} and (w["price"], w["target_price"], w["tier"]) == (104, 100, "poll20s")
    assert z["agent"]["watch_count"] == 2 and z["orders"] and z["journals"] and z["stats"]["series"] and z["runner_enabled"] is True


def test_api_detail_summary_counts_this_round_only(web):
    """상단 요약: 보유 평가금액 합계 · 이번 회차에 체결이 끝난 주문의 실현손익만"""
    i = make(web)["id"]
    z = web.get(f"{U}/agents/{i}").get_json()
    assert (z["market_value_krw"], z["realized_pnl_krw"], z["stats"]["daily_return_pct"]) == (0, 0, 0)
    a, at = M.ArenaAgent.query.get(i), RUN.datetime.utcfromtimestamp(CLOCK["t"])
    day = RUN.timedelta(days=1)
    a.round_started_at, a.attempt_no, a.daily_start_equity_krw = at, 2, 80_000_000
    for n, (when, pnl, st) in enumerate(((at - day, 900_000, "FILLED"), (at + day / 24, 70_000, "FILLED"), (at + day / 12, -20_000, "FILLED"), (at + day / 12, 5_000, "PARTIAL"), (None, 3_000, "CANCELLED"))):
        M.db.session.add(M.ArenaOrder(agent_id=i, idempotency_key=f"sum{n}", request_hash="x", ticker="AAA", market="US", side="SELL", order_type="LIMIT", req_qty=1, fill_qty=1, currency="USD", status=st, filled_at=when, realized_pnl_krw=pnl))
    for t, q in (("AAA", 10), ("BBB", 5)):
        M.db.session.add(M.ArenaPosition(agent_id=i, ticker=t, market="US", currency="USD", qty=q, avg_price=100, avg_fx_rate=1400, cost_basis_krw=q * 140_000))
    M.db.session.commit()
    px("AAA", 110), px("BBB", 90)
    z = web.get(f"{U}/agents/{i}").get_json()
    assert z["realized_pnl_krw"] == 50_000 and z["stats"]["trades_closed"] == 2
    assert z["market_value_krw"] == sum(p["market_value_krw"] for p in z["positions"]) > 0 and len(z["positions"]) == 2
    eq = z["stats"]["equity_krw"]
    assert z["stats"]["daily_return_pct"] == pytest.approx((eq - 80_000_000) / 80_000_000 * 100, abs=1e-3)


def test_api_rule_bots(web, monkeypatch):
    z = web.get(f"{U}/overview").get_json()
    assert [b["status"] for b in z["rule_bots"]] == ["waiting"] * len(LR.BOOKS) and z["rule_bots"][0]["id"] is None and M.ArenaAgent.query.count() == 0      # 보기만 해도 계좌가 생기지 않음
    monkeypatch.setattr(LR, "start_day", lambda: "2026-12-14")
    a = LR._agents(CLOCK["t"])["rule_us_lead/us"]
    r = web.get(f"{U}/overview")
    b = r.get_json()["rule_bots"][0]
    assert (b["status"], b["arena_return_pct"]) == ("running", 0) and not {"ledger_return_pct", "avg_gap_bps", "unfilled_pct", "daily_diffs"} & set(b)
    d = web.get(f"{U}/agents/{a.id}").get_json()
    assert "daily_diffs" not in d and "watch" not in d
    assert "rule_us" not in r.get_data(as_text=True) and "rule_us" not in json.dumps(d)            # 규칙의 내부 이름은 안 나감
    for m, u, j in (("post", "/clone", {}), ("post", "/reset", {}), ("patch", "", {"is_enabled": False})):
        assert getattr(web, m)(f"{U}/agents/{a.id}{u}", json=j).status_code == 409


def test_api_delete_custom(web):
    a, b = make(web), make(web, name="남는 봇")
    i, u = a["id"], f"{U}/agents/{a['id']}"
    c = web.post(f"{u}/clone").get_json()["agent"]["id"]
    px("AAA", 99)
    assert tick() == 2 and held(M.ArenaAgent.query.get(i))
    r = web.delete(u)
    assert r.status_code == 409 and "보유 종목을 먼저 정리(초기화)한 뒤 삭제해 주세요" in json.dumps(r.get_json(), ensure_ascii=False)
    assert M.ArenaAgent.query.get(i).status == "approved" and held(M.ArenaAgent.query.get(i))
    assert web.post(f"{u}/reset").status_code == 200
    n, w = M.ArenaOrder.query.filter_by(agent_id=i).count(), M.ArenaWallet.query.get(i)
    RUN._SNAP[i] = {"at": 1, "session": None, "items": [], "dropped": 0}
    r = web.delete(u)
    assert (r.status_code, r.get_json()["deleted"], r.headers["Cache-Control"]) == (200, i, "no-store")
    # 어디에서도 안 보이고 다시 사지 않음
    assert i not in RUN._SNAP and [x["id"] for x in web.get(f"{U}/overview").get_json()["nocode_bots"]] == [b["id"], c]
    assert [x.id for x in RUN.nocode_query()] == [b["id"], c]
    for m, x in (("get", ""), ("patch", ""), ("delete", ""), ("post", "/clone"), ("post", "/reset")):
        assert getattr(web, m)(u + x, **({} if m == "get" else {"json": {"is_enabled": True} if m == "patch" else {}})).status_code == 404, (m, x)
    tick(n=3)
    assert not held(M.ArenaAgent.query.get(i)) and M.ArenaOrder.query.filter_by(agent_id=i).count() == n > 0 and M.ArenaWallet.query.get(i) is not None      # 기록은 남음
    snaps = M.ArenaEquitySnapshot.query.filter_by(agent_id=i).count()
    EX.snapshot_15m(CLOCK["t"])
    assert M.ArenaEquitySnapshot.query.filter_by(agent_id=i).count() == snaps
    assert make(web)["id"] != i and M.ArenaAgent.query.get(i).display_name == "눌림목"                       # 같은 이름을 바로 다시 씀


def test_api_delete_cancels_waiting_orders(web):
    i = make(web)["id"]
    px("AAA", 99, fill=101)
    assert tick() == 1 and [o.status for o in orders()] == ["PENDING"]
    assert web.delete(f"{U}/agents/{i}").status_code == 200
    w = M.ArenaWallet.query.get(i)
    assert [o.status for o in orders()] == ["CANCELLED"] and (int(w.reserved_krw), float(w.reserved_usd)) == (0, 0)


def test_api_delete_sees_a_fill_during_the_cancel(web, monkeypatch):
    """취소하려는 사이에 체결되면 지우지 않음"""
    i, real = make(web)["id"], EX.cancel_order
    px("AAA", 99, fill=101)
    tick()

    def late(a, oid, **kw):
        real(a, oid, **kw)
        give(M.ArenaAgent.query.get(i), "BBB")
        raise EX.ArenaError(409, "not_pending", "이미 FILLED 상태입니다")
    monkeypatch.setattr(EX, "cancel_order", late)
    assert web.delete(f"{U}/agents/{i}").status_code == 409 and M.ArenaAgent.query.get(i).status == "approved"


def test_api_delete_refuses_rule_bots(web, monkeypatch):
    monkeypatch.setattr(LR, "start_day", lambda: "2026-12-14")
    a = LR._agents(CLOCK["t"])["rule_us_lead/us"]
    P2.mk_agent()
    out = M.ArenaAgent.query.filter(M.ArenaAgent.agent_type != "lab").first()
    for x in (a.id, out.id):
        assert web.delete(f"{U}/agents/{x}").status_code == 400
    assert web.delete(f"{U}/agents/9999").status_code == 404
    assert {x.status for x in M.ArenaAgent.query} == {"approved"}


# ── 8. 속도 · 연결 ──────────────────────────────────────────────────────
def test_benchmark_ten_bots_hundred_tickers():
    names = universe(100)
    for i in range(10):
        bot(cfg(watchlist__manual_tickers=[names[(i * 10 + k) % 100] for k in range(15)], entry__anchor="vwap" if i % 2 else "pullback_from_high"), f"봇{i}")
    for i, t in enumerate(names):
        P2.BARS[t] = (100, 50_000_000)
        px(t, 99 if i % 9 == 0 else 101 + i % 5)
    worst = 0
    for _ in range(10):
        t0 = time.perf_counter()
        tick()
        worst = max(worst, time.perf_counter() - t0)
    print(f"\n가장 오래 걸린 한 바퀴 {worst:.2f}초, 주문 {len(orders())}건")
    assert worst < 5 and orders() and len(CALLS["price"][0]) == 100 and all(len(RUN.snapshot(a.id)["items"]) == 15 for a in RUN.nocode_query())


def test_app_wiring_order(monkeypatch):
    import app
    seen = []
    monkeypatch.setattr(app.lab_rules, "tick", lambda: seen.append("rules") or 1 / 0)
    monkeypatch.setattr(app.lab_runner, "tick", lambda: seen.append("runner"))
    with pytest.raises(ZeroDivisionError):
        app.arena_exchange.D["after_tick"]()
    assert seen == ["rules", "runner"]
    assert {r.rule for r in app.app.url_map.iter_rules()} >= {f"{U}/overview", f"{U}/agents", f"{U}/agents/<int:agent_id>", f"{U}/agents/<int:agent_id>/clone", f"{U}/agents/<int:agent_id>/reset"}


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
