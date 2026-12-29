"""커스텀 v2.9 PR 1C — services/lab_config.py(v2 설정) · 가상 매수 · 여러 시장 후보 · 로컬 DB 미리보기. 네트워크 없음(4단계 시험의 인메모리 앱 재사용)."""
import copy
import json
import os
import sys
import time
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pytest

import test_lab_runner_stage4 as S4
from services import lab_config as LC
from test_lab_runner_stage4 import CFG, CLOCK, EX, KR1, KR2, LR, M, P2, PX, RUN, U, bot, cfg, db, et, give, held, item, kst, lab_api, orders, px, tick, web

fresh, _env = S4.fresh, S4._env                          # autouse 준비를 그대로 씀
ETF = "091160.KS"


@pytest.fixture(autouse=True)
def _more(_env):
    RUN.D.update(Snapshot=M.ScreenerSnapshot, Disclosure=M.DisclosureEvent, Holding=M.Holding, Signal=M.LabDryRunSignal)
    yield
    for k in ("Snapshot", "Disclosure", "Holding", "Signal"):
        RUN.D.pop(k, None)


def v2(markets=("US",), sessions=None, **kw):
    """v2(buy__max_positions=2, dry_run=True)"""
    z = {"version": 2, "markets": list(markets), "sessions": sessions or {}, "universe": {"source": "manual", "manual_tickers": ["AAA"]}, "buy": {"anchor": "pullback_from_high"},
         "guardrails": {}, "exit": {"max_hold_days": 20}}
    for k, v in kw.items():
        a, _, b = k.partition("__")
        if b:
            z[a][b] = v
        else:
            z[a] = v
    return z


def signals():
    db.session.expire_all()
    return M.LabDryRunSignal.query.order_by(M.LabDryRunSignal.id).all()


def stock(t, market="US", turnover=1e8, snap=True, name=None, price=100., change=1., earn="2027-02-01", rank=1):
    db.session.add(M.RuleUniverse(market=market, ticker=t, name=name or f"{t} Inc. Common Stock", price=price, cap_rank=rank, turnover=turnover))
    if snap and market != "KR_ETF":
        db.session.add(M.ScreenerSnapshot(ticker=t, market=market, name=name or t, price=price + 1, change_pct=change, next_earnings_date=earn, price_updated_at=EX._utc_naive(CLOCK["t"] - 600)))
    db.session.commit()
    RUN._SRC.clear()


def bad(z, word=""):
    with pytest.raises(EX.ArenaError) as e:
        RUN.validate_strategy_config(z)
    assert e.value.status == 400 and word in e.value.msg, e.value.msg


# ── 1. 설정 ─────────────────────────────────────────────────────────────
V1 = [CFG, cfg(entry__anchor="vwap", exit__force_close_eod=True), cfg(market="KR", sessions=["regular", "nxt"], watchlist__manual_tickers=[KR1], exit={**CFG["exit"], "max_hold_days": None, "stop_loss_pct": 7, "take_profit_pct": 15}),
      cfg(watchlist__source="top_turnover", watchlist__max_candidates=7), {**CFG, "trade_fill_enabled": True, "fill_share": 0.1}]


@pytest.mark.parametrize("c", V1)
def test_v1_is_kept_as_is(c):
    z = LC.normalize_config(c)
    assert z == c and json.dumps(z) == json.dumps(LC.normalize_config(z)) and LC.views(z) == [z]
    n = LC.to_v2(z)
    assert LC.normalize_config(n) == n and LC.to_v2(n) == n and LC.core(n) == LC.core(z)
    w = LC.views(n)[0]                                                  # v2 로 옮겨도 실행기가 보는 값은 같음
    assert w["market"] == z["market"] and w["sessions"] == z["sessions"] and w["exit"] == z["exit"]
    assert {k: w["entry"][k] for k in z["entry"]} == z["entry"] and {**w["watchlist"], "max_candidates": 0} == {**z["watchlist"], "max_candidates": 0}


def test_v2_defaults_and_limits():
    z = LC.normalize_config(v2())
    assert (z["trade_fill_enabled"], z["fill_share"], z["dry_run"], z["overnight"]) == (False, 1, False, False)
    assert z["guardrails"] == {"halt_loss_cap_pct": None, "halt_worst_drop_pct": 50, "halt_cap_scope": "small_or_grade_c", "big_loss_pause_pct": None, "month_mdd_stop_pct": None, "swap_loss_pct": None,
                               "index_drop_stop_pct": None, "earnings_block": False, "disclosure_block": False}
    assert (z["universe"]["max_watch_per_bot"], z["universe"]["market_na"], z["universe"]["row_missing"], z["sessions"]) == (15, "pass", "exclude", {"US": ["regular"]})
    assert "owner_user_id" not in z and "initial_cash_krw" not in json.dumps(z) and LC.normalize_config(z) == z
    z = LC.normalize_config(v2(("KR_ETF", "US", "KR"), buy__max_positions=9, buy__max_positions_by_market={"US": 3, "KR": 2, "KR_ETF": 1}, buy__max_single_weight_pct=20,
                               buy__max_weight_by_market={"KR": 10, "KR_ETF": 30}, buy__max_new_per_day_by_market={"US": 2}, guardrails__halt_loss_cap_pct=15))
    assert z["markets"] == ["US", "KR", "KR_ETF"] and LC.limits(z) == {"positions": 6, "watch": 1, "halt_weight_pct": None, "by_market": {
        "US": {"positions": 3, "weight_pct": 15, "new_per_day": 2}, "KR": {"positions": 2, "weight_pct": 10, "new_per_day": None}, "KR_ETF": {"positions": 1, "weight_pct": 15, "new_per_day": None}}}
    assert LC.limits(LC.normalize_config(v2(("US", "KR"), buy__max_positions=4, buy__max_positions_by_market={"US": 3, "KR": 3})))["positions"] == 4
    big = v2(universe={"source": "top_turnover", "max_candidates": 50})
    assert LC.limits(LC.normalize_config(big))["watch"] == 15 and LC.limits(LC.normalize_config({**big, "universe": {**big["universe"], "max_watch_per_bot": 40}}))["watch"] == 15
    assert LC.limits(LC.normalize_config({**big, "buy": {**big["buy"], "order_near_pct": 2}, "universe": {**big["universe"], "max_watch_per_bot": 40}}))["watch"] == 40      # 15종목 넘게는 근접 주문 봇만


def test_overnight_is_refused():
    bad(v2(sessions={"US": ["regular", "overnight"]}), "주간거래")
    bad(v2(overnight=True), "주간거래")
    bad(cfg(sessions=["regular", "overnight"]))


@pytest.mark.parametrize("z", [v2(()), v2(("JP",)), v2(zzz=1), v2(initial_cash_krw=1), v2(universe__manual_tickers=[]), v2(universe__manual_tickers=[KR1]), v2(("KR",)), v2(universe__max_watch_per_bot=14),
                               v2(universe__max_watch_per_bot=51), v2(("US", "KR"), universe__source="rule_us_pool"), v2(universe__reg_turnover_usd_min=5, universe__reg_turnover_usd_max=1),
                               v2(universe__row_missing="skip"), v2(buy__anchor="x"), v2(buy__anchor="high20_break", buy__limit_offset_pct=0), v2(sessions={"US": ["regular", "pre"]}, buy__anchor="vwap"),
                               v2(buy__entry_window_ny=["15:00", "10:00"]), v2(buy__entry_window_ny=["3:00", "10:00"]), v2(buy__max_positions_by_market={"JP": 1}), v2(buy__max_positions=0),
                               v2(guardrails__halt_loss_cap_pct=0), v2(guardrails__halt_cap_scope="x"), v2(buy__conditions={"zzz": 1}), v2(buy__conditions={"rsi_max": 101}), v2(guardrails__earnings_block=1), v2(exit={}), v2(exit={"tp_mode": "single"}), v2(exit={"tp_mode": "stages"}),
                               v2(exit={"tp_stages": [{"pct": 10, "sell_pct": 50}, {"pct": 5, "sell_pct": 50}]}), v2(exit={"tp_stages": [{"pct": 5, "sell_pct": 60}, {"pct": 9, "sell_pct": 60}]}),
                               v2(exit={"stop_loss_pct": 5, "trailing_activate_pct": 5}), v2(fill_share=0), v2(dry_run=1), {**v2(), "version": 3}, {**v2(), "version": True}, None, []])
def test_v2_rejects(z):
    bad(z)


def test_breakeven_and_pending():
    b = lambda **x: LC.breakeven(LC.normalize_config(v2(exit=x)))
    assert b(stop_loss_pct=5, take_profit_pct=5) == 51.0 and b(stop_loss_pct=5) is None and b(take_profit_pct=5) is None
    assert b(stop_loss_pct=5, tp_stages=[{"pct": 5, "sell_pct": 50}, {"pct": 15, "sell_pct": 50}]) == 34.0
    assert LC.breakeven(LC.normalize_config(v2(("KR",), universe__manual_tickers=[KR1], exit={"stop_loss_pct": 5, "take_profit_pct": 5}))) == 52.3
    assert LC.pending(LC.normalize_config(v2())) == [] == LC.pending(CFG)
    assert LC.pending(LC.normalize_config(v2(buy={"anchor": "extended_close", "order_near_pct": 3}, exit={"tp_stages": [{"pct": 5, "sell_pct": 50}]}))) == ["장외 종가 기준 매수"]


# ── 2. 실행기 ───────────────────────────────────────────────────────────
def test_v2_buys_like_v1():
    one, two = bot(name="하나"), bot(v2(universe__min_avg_turnover_20d={"US": 50000000}), "둘")
    px("AAA", 99.8)
    tick(n=2)
    a, b = orders(agent_id=one.id), orders(agent_id=two.id)
    assert len(a) == len(b) == 1 and (a[0].req_qty, a[0].limit_price, a[0].stop_price) == (b[0].req_qty, b[0].limit_price, b[0].stop_price)


def test_dry_run_writes_one_row_a_day():
    a = bot(v2(dry_run=True))
    px("AAA", 99.8)
    tick(n=12)
    s = signals()
    assert len(s) == 1 and (s[0].agent_id, s[0].attempt_no, s[0].market, s[0].ticker, s[0].trade_date, s[0].price) == (a.id, 1, "US", "AAA", "2026-12-15", 99.8) and s[0].target_price == 100
    assert orders() == [] and M.ArenaPosition.query.count() == 0 and item(a)["reason"] == "가상 매수 기록됨"
    RUN._MEM["last"] = 0; RUN._SNAP.clear(); RUN._WAIT.clear()          # 서버가 다시 켜져도
    tick(n=3)
    assert len(signals()) == 1
    db.session.add(M.LabDryRunSignal(agent_id=a.id, attempt_no=1, market="US", ticker="AAA", trade_date="2026-12-15"))
    with pytest.raises(Exception, match="UNIQUE"):
        db.session.commit()
    db.session.rollback()
    CLOCK["t"] += 86400
    S4.DAILY["AAA"] = [(S4.date(2026, 12, 15), 105., 107., 103., 105.)]
    tick(n=5)
    assert [x.trade_date for x in signals()] == ["2026-12-15", "2026-12-16"]


def test_dry_run_works_on_v1_too():
    bot({**CFG, "dry_run": True})
    px("AAA", 99.8)
    tick(n=5)
    assert len(signals()) == 1 and orders() == []


def test_new_per_day_counts_signals():
    z = v2(dry_run=True, universe__manual_tickers=["AAA", "BBB", "CCC", "DDD"], buy__max_new_per_day_by_market={"US": 2})
    a = bot(z)
    for t in ("AAA", "BBB", "CCC", "DDD"):
        px(t, 99.8)
    tick(n=10)
    assert [x.ticker for x in signals()] == ["AAA", "BBB"] and "오늘 신규 한도" in item(a, "CCC")["reason"]
    row = M.ArenaAgent.query.get(a.id)                                  # 같은 날 실제 매수로 바꿔도 오늘 기록은 한도에 셈
    row.strategy_config_json = json.dumps(LC.normalize_config({**z, "dry_run": False}))
    db.session.commit()
    tick(n=5)
    assert orders() == [] and len(signals()) == 2


def test_new_per_day_counts_real_buys():
    a = bot(v2(universe__manual_tickers=["AAA", "BBB", "CCC"], buy__max_new_per_day_by_market={"US": 2}))
    for t in ("AAA", "BBB", "CCC"):
        px(t, 99.8)
    tick(n=8)
    assert {o.ticker for o in orders()} == {"AAA", "BBB"} and "오늘 신규 한도" in item(a, "CCC")["reason"]


def test_dry_run_still_sells():
    a = bot(v2(dry_run=True, exit={"force_close_eod": True}))
    give(a, "AAA")
    px("AAA", 99.8)
    CLOCK["t"] = et(15, 45)
    tick(n=3)
    assert [(o.side, o.ticker) for o in orders()] == [("SELL", "AAA")] and signals() == []


def test_turning_dry_run_on_cancels_waiting_buys():
    a = bot(v2())
    px("AAA", 99.8, fill=130.)                                          # 체결되지 않고 대기
    tick(n=2)
    assert [o.status for o in orders()] == ["PENDING"]
    M.ArenaAgent.query.get(a.id).strategy_config_json = json.dumps(LC.normalize_config(v2(dry_run=True)))
    db.session.commit()
    tick()
    assert [o.status for o in orders()] == ["CANCELLED"]


def test_market_caps_and_two_markets():
    z = LC.normalize_config(v2(("US", "KR", "KR_ETF"), universe__manual_tickers=["AAA", "BBB", KR1, ETF], buy__max_positions_by_market={"US": 1}))
    stock(ETF, "KR_ETF")
    L = {x["pool"]: RUN.candidates(x, CLOCK["t"]) for x in LC.views(z)}
    assert L == {"US": ["AAA", "BBB"], "KR": [KR1], "KR_ETF": [ETF]}
    a = bot(z)
    px("AAA", 99.8); px("BBB", 99.8); PX[KR1] = 73000; PX[ETF] = 73000
    tick(n=5)
    assert [o.ticker for o in orders()] == ["AAA"] and "이 시장의 빈 자리 없음" in item(a, "BBB")["reason"] and item(a, KR1)["reason"] == "장 시간 아님"
    assert RUN.snapshot(a.id)["session"] == "regular" and len(RUN.snapshot(a.id)["items"]) == 4


def test_watch_cap_per_bot_and_total():
    L = [[f"{i}-{k}" for k in range(50)] for i in range(4)]
    got = RUN.share_out(L, [50, 15, 15, 15])
    assert [sum(t in got for t in x) for x in L] == [50, 15, 15, 15] and len(RUN.share_out(L, [50] * 4)) == RUN.MAX_TICKERS and RUN.share_out([], []) == {}
    assert RUN.deal([["a", "b", "c"], ["x"]], 3) == ["a", "x", "b"]
    for i in range(60):
        stock(f"S{chr(65 + i // 26)}{chr(65 + i % 26)}", turnover=1e9 - i, rank=i + 1)
    a = bot(v2(universe={"source": "top_turnover", "max_candidates": 50, "max_watch_per_bot": 40}, buy__order_near_pct=2))
    b = bot(cfg(watchlist__source="top_turnover", watchlist__manual_tickers=[]), "예전")
    tick()
    assert len(RUN.snapshot(a.id)["items"]) == 40 and len(RUN.snapshot(b.id)["items"]) == 15


def test_high20_break():
    a = bot(v2(buy={"anchor": "high20_break"}))
    px("AAA", 109)
    tick(n=2)
    assert orders() == [] and item(a)["reason"] == "돌파 대기" and item(a)["target_price"] == 110
    px("AAA", 112)
    tick(n=2)
    assert orders() == [] and item(a)["reason"] == "돌파 뒤 너무 오름"
    px("AAA", 110.9)
    tick(n=2)
    o = orders()
    assert len(o) == 1 and float(o[0].limit_price) == 111.1             # 110 × 1.01 을 넘겨 사지 않음


def test_gates():
    def why(now=None, **kw):
        a = bot(v2(**kw), f"봇{M.ArenaAgent.query.count()}")
        CLOCK["t"] = now or P2.US_OPEN
        px("AAA", 99.8)
        tick(n=2)
        n = len(orders(agent_id=a.id))
        return n, item(a)["reason"]
    assert why(buy__entry_window_ny=["15:00", "15:30"]) == (0, "조건 충족 · 매수 시간 아님")
    n, w = why(buy={"anchor": "extended_close"})
    assert n == 0 and "아직 실행되지 않는 설정" in w
    PX["SPY"] = 101                                                     # 전일 종가 105 → -3.8%
    assert why(guardrails__index_drop_stop_pct=3) == (0, "조건 충족 · 지수 -3.8% 하락") and why(guardrails__index_drop_stop_pct=5)[0] == 1
    PX.pop("SPY")
    assert why(guardrails__index_drop_stop_pct=5) == (0, "조건 충족 · 지수 등락률 확인 안 됨")
    stock("AAA", earn="2026-12-17")
    assert why(guardrails__earnings_block=True) == (0, "조건 충족 · 실적 D-1") and why()[0] == 1
    db.session.add(M.DisclosureEvent(market="US", ticker="AAA", source="SEC", category="offering", title="x", external_id="e1", disclosed_at=EX._utc_naive(CLOCK["t"] - 5 * 86400)))
    db.session.commit()
    RUN._SRC.clear()
    assert why(guardrails__disclosure_block=True) == (0, "조건 충족 · 악재 공시(유상증자)")
    a = bot(v2(guardrails__big_loss_pause_pct=2), "손실")
    M.ArenaAgent.query.get(a.id).daily_start_equity_krw = 103_000_000
    db.session.commit()
    tick(n=2)
    assert orders(agent_id=a.id) == [] and "오늘 손실 한도" in item(a)["reason"]


def test_half_day_after_hours():
    v = LC.views(LC.normalize_config(v2(sessions={"US": ["regular", "after"]}, universe__exclude_half_day_after=True)))[0]
    a = bot()
    assert RUN._gate(a, v, {}, et(14, d=24)) == "조기 폐장일 장외" and RUN._gate(a, v, {}, et(17, d=23)) is None


def test_filters_and_missing():
    t = CLOCK["t"]
    stock("UP", change=20, turnover=3e6); stock("BIG", change=20, turnover=9e9); stock("FLAT", change=1, turnover=2e6); stock("NOSNAP", snap=False, turnover=1e6)
    stock("WARR", change=30, turnover=4e6, name="Foo Inc. Warrants"); stock("PIN", change=-3, turnover=5)
    stock(ETF, "KR_ETF", turnover=1e10, name="KODEX 반도체"); stock(KR1, "KR", turnover=1e12, change=17, name="삼성전자")
    def find(m, **u):
        z = LC.normalize_config(v2((m,), universe={"source": "top_turnover", **u}))
        rows, miss = RUN.discover(LC.views(z)[0], t)
        return [r["ticker"] for r in rows], miss
    f = dict(reg_change_min_pct=16, reg_turnover_usd_min=2e5, reg_turnover_usd_max=5e6)
    assert find("US", **f, exclude_non_common_us=True, pins=["PIN"]) == (["PIN", "UP"], 1)
    assert find("US", **f) == (["WARR", "UP"], 1) and find("US", **f, row_missing="pass") == (["WARR", "UP", "NOSNAP"], 0)
    assert find("KR_ETF", **f) == ([ETF], 0) and find("KR_ETF", **f, market_na="exclude") == ([], 1) and find("KR", **f) == ([KR1], 0)
    assert find("US")[0] == ["BIG", "WARR", "UP", "FLAT", "NOSNAP", "PIN"]


# ── 3. API ──────────────────────────────────────────────────────────────
def make(web, z, name="봇", **kw):
    r = web.post(f"{U}/agents", json={"name": name, "strategy_config": z, **kw})
    assert r.status_code == 201, r.get_json()
    return r.get_json()["agent"]


def test_owner_is_kept_only_in_the_config(web):
    a = make(web, v2(owner_user_id=999), initial_krw=50_000_000)
    row = M.ArenaAgent.query.get(a["id"])
    assert row.owner_user_id is None and json.loads(row.strategy_config_json)["owner_user_id"] == P2.USER["u"].id != 999 and "owner_user_id" not in a["strategy_config"]
    b = web.post(f"{U}/agents/{a['id']}/clone").get_json()["agent"]
    w = M.ArenaWallet.query.get(b["id"])
    assert w.initial_krw == 50_000_000 and json.loads(M.ArenaAgent.query.get(b["id"]).strategy_config_json)["owner_user_id"] == P2.USER["u"].id
    assert web.post(f"{U}/agents", json={"name": "x", "strategy_config": v2(sessions={"US": ["overnight"]})}).status_code == 400
    old = make(web, CFG, "예전")
    assert old["strategy_config"] == CFG == json.loads(M.ArenaAgent.query.get(old["id"]).strategy_config_json)


@pytest.mark.parametrize("start", [v2(), CFG])
def test_patch_resets_only_for_trading_rules(web, start):
    i = make(web, start)["id"]
    px("AAA", 99.8)
    tick(n=2)
    assert len(orders(agent_id=i)) == 1
    def patch(z):
        r = web.patch(f"{U}/agents/{i}", json={"strategy_config": z})
        assert r.status_code == 200, r.get_json()
        r = r.get_json()
        return r["reset"], r["agent"]["attempt_no"]
    z = LC.to_v2(LC.normalize_config(start))
    assert patch(start) == (False, 1) and patch(z) == (False, 1)        # 같은 설정 · 같은 뜻의 v2
    assert patch({**z, "dry_run": True}) == (False, 1) and M.ArenaPosition.query.filter_by(agent_id=i).count() == 1
    assert patch({**z, "dry_run": True, "guardrails": {"halt_loss_cap_pct": 10, "earnings_block": True}}) == (False, 1)
    assert json.loads(M.ArenaAgent.query.get(i).strategy_config_json)["guardrails"]["halt_loss_cap_pct"] == 10
    assert patch({**z, "owner_user_id": 5}) == (False, 1)
    y = copy.deepcopy(z)
    y["buy"]["max_positions"] = 3
    assert patch(y) == (True, 2) and patch(y) == (False, 2)


def test_v1_dry_run_patch_keeps_the_round(web):
    i = make(web, CFG)["id"]
    px("AAA", 99.8)
    tick(n=2)
    r = web.patch(f"{U}/agents/{i}", json={"strategy_config": {**CFG, "dry_run": True}}).get_json()
    assert r["reset"] is False and r["agent"]["dry_run"] and r["agent"]["strategy_config"] == {**CFG, "dry_run": True}


def test_preview_reads_only_the_local_db(web, monkeypatch):
    import requests
    import services.toss_api as toss
    boom = lambda *a, **k: (_ for _ in ()).throw(AssertionError("외부 호출"))
    stock("UP", change=20, earn="2026-12-17"); stock("NOSNAP", snap=False, turnover=9e8); stock("NONE", change=None); stock("PIN", change=-3, turnover=5, earn=None)
    stock("MINE", change=30); stock(ETF, "KR_ETF", name="KODEX 반도체", turnover=1e10)
    db.session.add(M.Holding(user_id=P2.USER["u"].id, ticker="MINE", name="x", quantity=1, purchase_price=1))
    db.session.add(M.DisclosureEvent(market="US", ticker="UP", source="SEC", category="insider_sell", title="x", external_id="e1", disclosed_at=EX._utc_naive(CLOCK["t"] - 86400)))
    db.session.commit()
    a = make(web, v2(("US", "KR_ETF")))
    give(M.ArenaAgent.query.get(a["id"]), "UP")
    M.ArenaPosition.query.update({"opened_at": EX._utc_naive(CLOCK["t"] - 86400)})
    db.session.add(M.LabDryRunSignal(agent_id=a["id"], attempt_no=1, market="US", ticker="UP", trade_date="2026-12-14"))
    db.session.commit()
    n = (M.ArenaAgent.query.count(), M.ArenaAgent.query.get(a["id"]).strategy_config_json)
    for o, k in ((requests.Session, "request"), (toss, "get_prices_cached"), (toss, "get_candles_df"), (EX, "name_of"), (EX, "instrument"), (EX.D["quotes"], "get_quote")):
        monkeypatch.setattr(o, k, boom)
    for k in ("prices", "daily", "minutes"):
        monkeypatch.setitem(RUN.D, k, boom)
    z = v2(("US", "KR_ETF"), universe={"source": "top_turnover", "pins": ["PIN"], "reg_change_min_pct": 5, "exclude_my_holdings": True, "max_candidates": 10}, exit={},
           buy__max_positions=8, buy__max_positions_by_market={"US": 3, "KR_ETF": 2}, guardrails__halt_loss_cap_pct=8, guardrails__earnings_block=True)
    t0 = time.perf_counter()
    r = web.post(f"{U}/preview", json={"strategy_config": z, "agent_id": a["id"]})
    assert time.perf_counter() - t0 < .3 and r.status_code == 200, r.get_json()
    r = r.get_json()
    rows = [(x["rank"], x["ticker"], [b["label"] for b in x["badges"]], x["blocked"]) for x in r["rows"]]
    assert rows == [(1, "PIN", ["핀", "실적일 모름"], None), (2, ETF, [], None), (3, "UP", ["실적 D-1", "내부자 매도", "밤샘 보유"], "실적 D-1")]
    etf, up = r["rows"][1], r["rows"][2]
    assert (etf["name"], etf["price"], etf["change_pct"], etf["daily_price"]) == ("KODEX 반도체", 100, None, True) and (up["price"], up["change_pct"], up["daily_price"]) == (101, 20, False)
    assert r["missing"] == 2 and r["limits"]["positions"] == 5 and r["limits"]["by_market"]["US"] == {"positions": 3, "weight_pct": 8, "new_per_day": None}
    assert r["breakeven"] is None and r["dry_run_count"] == 1 and r["pending"] == [] and r["price_at"]
    assert (M.ArenaAgent.query.count(), M.ArenaAgent.query.get(a["id"]).strategy_config_json) == n
    r = web.post(f"{U}/preview", json={"strategy_config": v2(exit={"stop_loss_pct": 10, "take_profit_pct": 5})}).get_json()
    assert r["breakeven"] == {"win_rate_pct": 67.3, "warn": True} and r["dry_run_count"] == 0
    assert web.post(f"{U}/preview", json={"strategy_config": v2(overnight=True)}).status_code == 400
    P2.ADMIN["on"] = False
    assert web.post(f"{U}/preview", json={"strategy_config": z}).status_code == 403


def test_v1_preview_matches_the_runner(web):
    for i in range(20):
        stock(f"S{chr(65 + i)}", turnover=1e9 - i, rank=i + 1)
    c = cfg(watchlist__source="top_turnover", watchlist__manual_tickers=[], watchlist__max_candidates=9)
    r = web.post(f"{U}/preview", json={"strategy_config": c}).get_json()
    assert [x["ticker"] for x in r["rows"]] == RUN.candidates(c, CLOCK["t"]) and len(r["rows"]) == 9


def test_overview_shows_dry_run_and_broken_configs(web):
    a = make(web, v2(("KR", "KR_ETF"), universe__manual_tickers=[KR1], dry_run=True))
    db.session.add(M.LabDryRunSignal(agent_id=a["id"], attempt_no=1, market="KR", ticker=KR1, trade_date="2026-12-14"))
    b = bot(name="깨짐")
    M.ArenaAgent.query.get(b.id).strategy_config_json = json.dumps({"version": 9, "market": "US"})
    db.session.commit()
    x, y = web.get(f"{U}/overview").get_json()["nocode_bots"]
    assert (x["dry_run"], x["dry_run_count"], x["market"], x["markets"], x["max_slots"]) == (True, 1, "KR", ["KR", "KR_ETF"], 5)
    assert y["strategy_config"] == {"version": 9, "market": "US"} and y["max_slots"] is None and y["dry_run"] is False
    assert web.patch(f"{U}/agents/{b.id}", json={"strategy_config": CFG}).get_json()["agent"]["strategy_config"] == CFG
    web.post(f"{U}/agents/{a['id']}/reset")
    assert web.get(f"{U}/overview").get_json()["nocode_bots"][0]["dry_run_count"] == 0          # 새 회차는 0부터


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
