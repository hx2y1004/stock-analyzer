"""커스텀 봇 확장 PR A — 정렬 · 로컬 DB 필터 · 안전장치 · 프리셋 · AI 채우기. 네트워크 없음(4단계 시험의 인메모리 앱 재사용)."""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pytest

import test_lab_custom_v2 as C2
from services import lab_ai_draft as AI
from services import lab_config as LC
from test_lab_custom_v2 import (CFG, CLOCK, ETF, EX, KR1, KR2, LR, M, P2, PX, RUN, U, bad, bot, cfg, db, give, held, item, kst, lab_api, make, orders, px, signals, stock, tick, v2, web)
from test_lab_phase2_pr2b import dip
from test_lab_ui_stage5 import node

fresh, _env, _more = C2.fresh, C2._env, C2._more


@pytest.fixture(autouse=True)
def _deps(_more, monkeypatch):
    RUN.D.update(Trend=M.TrendSetup, Liquidity=M.ArenaLiquidityCache, Breadth=M.MarketBreadthDaily)
    monkeypatch.setitem(AI.D, "sectors", lab_api.sectors)
    yield
    for k in ("Trend", "Liquidity", "Breadth"):
        RUN.D.pop(k, None)


def row(model, t, **kw):
    r = model.query.filter_by(ticker=t).first()
    if r is None:
        r = model(ticker=t, market=EX.market_of(t))
        db.session.add(r)
    for k, v in kw.items():
        setattr(r, k, v)
    db.session.commit()
    RUN._SRC.clear()


snap = lambda t, **kw: row(M.ScreenerSnapshot, t, **kw)
trend = lambda t, **kw: row(M.TrendSetup, t, **kw)
liq = lambda t, **kw: row(M.ArenaLiquidityCache, t, **kw)
pool = lambda **u: {"source": "top_turnover", **u}


def picks(markets=("US",), g=None, **u):
    out = []
    for view in RUN.LC.views(LC.normalize_config(v2(markets, universe=pool(**u), guardrails=g or {}))):
        out += [r["ticker"] for r in RUN.discover(view, CLOCK["t"])[0]]
    return out


# ── 1. 예전에 저장한 설정은 그대로 ──────────────────────────────────────
# 이 PR 전의 normalize_config 가 만든 값(main 51e2788). 고치지 말 것 — 달라지면 돌고 있는 봇이 새 회차로 초기화됨
SAVED = [json.loads(x) for x in (
    r'''{"version": 2, "markets": ["US"], "sessions": {"US": ["regular"]}, "overnight": false, "universe": {"source": "rule_us_pool", "manual_tickers": [], "pins": [], "max_candidates": 15, "max_watch_per_bot": 15, "min_avg_turnover_20d": {"US": null, "KR": null, "KR_ETF": null}, "reg_change_min_pct": null, "reg_turnover_usd_min": null, "reg_turnover_usd_max": null, "exclude_non_common_us": false, "exclude_half_day_after": false, "exclude_my_holdings": false, "market_na": "pass", "row_missing": "exclude"}, "buy": {"anchor": "pullback_from_high", "pullback_atr": 2.5, "vwap_prefilter_open_pct": 3.0, "limit_offset_pct": 0, "order_near_pct": null, "entry_window_ny": null, "extended_slippage_bps": 40, "max_positions": 5, "max_positions_by_market": {"US": null, "KR": null, "KR_ETF": null}, "max_single_weight_pct": 20, "max_weight_by_market": {"US": null, "KR": null, "KR_ETF": null}, "max_new_per_day_by_market": {"US": null, "KR": null, "KR_ETF": null}, "conditions": {"above_ma20": false, "above_ma50": false, "rsi_min": null, "rsi_max": null, "high55_gap_max_pct": null, "live_vol_ratio_min": null, "above_ma120": false, "ma120_rising": false, "ret120_min_pct": null}}, "guardrails": {"halt_loss_cap_pct": null, "big_loss_pause_pct": null, "month_mdd_stop_pct": null, "swap_loss_pct": null, "index_drop_stop_pct": null, "halt_worst_drop_pct": 50, "halt_cap_scope": "small_or_grade_c", "earnings_block": false, "disclosure_block": false}, "exit": {"stop_loss_pct": 7, "stop_basis": "touch", "hard_stop_pct": null, "vwap_loss": false, "tp_mode": "none", "take_profit_pct": null, "tp_stages": [], "tp_retrace_pct": null, "tp_atr_mult": null, "trailing_activate_pct": null, "trailing_stop_pct": null, "max_hold_days": null, "force_close_eod": false}, "trade_fill_enabled": false, "fill_share": 1, "dry_run": false}''',
    r'''{"version": 2, "markets": ["US"], "sessions": {"US": ["after"]}, "overnight": false, "universe": {"source": "market_movers", "manual_tickers": [], "pins": [], "max_candidates": 50, "max_watch_per_bot": 50, "min_avg_turnover_20d": {"US": null, "KR": null, "KR_ETF": null}, "reg_change_min_pct": 16, "reg_turnover_usd_min": 200000, "reg_turnover_usd_max": 5000000, "exclude_non_common_us": true, "exclude_half_day_after": true, "exclude_my_holdings": false, "market_na": "pass", "row_missing": "exclude"}, "buy": {"anchor": "regular_close", "pullback_atr": 2.5, "vwap_prefilter_open_pct": 3.0, "limit_offset_pct": -5, "order_near_pct": 2, "entry_window_ny": ["16:01", "17:15"], "extended_slippage_bps": 40, "max_positions": 17, "max_positions_by_market": {"US": null, "KR": null, "KR_ETF": null}, "max_single_weight_pct": 6, "max_weight_by_market": {"US": null, "KR": null, "KR_ETF": null}, "max_new_per_day_by_market": {"US": null, "KR": null, "KR_ETF": null}, "conditions": {"above_ma20": false, "above_ma50": false, "rsi_min": null, "rsi_max": null, "high55_gap_max_pct": null, "live_vol_ratio_min": null, "above_ma120": false, "ma120_rising": false, "ret120_min_pct": null}}, "guardrails": {"halt_loss_cap_pct": null, "big_loss_pause_pct": null, "month_mdd_stop_pct": null, "swap_loss_pct": null, "index_drop_stop_pct": null, "halt_worst_drop_pct": 50, "halt_cap_scope": "small_or_grade_c", "earnings_block": false, "disclosure_block": false}, "exit": {"stop_loss_pct": 20, "stop_basis": "touch", "hard_stop_pct": null, "vwap_loss": false, "tp_mode": "single", "take_profit_pct": 4, "tp_stages": [], "tp_retrace_pct": null, "tp_atr_mult": null, "trailing_activate_pct": null, "trailing_stop_pct": null, "max_hold_days": 2, "force_close_eod": false}, "trade_fill_enabled": true, "fill_share": 1, "dry_run": false, "owner_user_id": 1}''',
    r'''{"version": 2, "markets": ["US", "KR", "KR_ETF"], "sessions": {"US": ["regular"], "KR": ["regular"]}, "overnight": false, "universe": {"source": "top_turnover", "manual_tickers": [], "pins": ["NVDA"], "max_candidates": 15, "max_watch_per_bot": 15, "min_avg_turnover_20d": {"US": 20000000.0, "KR": 5000000000.0, "KR_ETF": null}, "reg_change_min_pct": null, "reg_turnover_usd_min": null, "reg_turnover_usd_max": null, "exclude_non_common_us": false, "exclude_half_day_after": false, "exclude_my_holdings": true, "market_na": "pass", "row_missing": "exclude"}, "buy": {"anchor": "high20_break", "pullback_atr": 2.5, "vwap_prefilter_open_pct": 3.0, "limit_offset_pct": 1, "order_near_pct": null, "entry_window_ny": null, "extended_slippage_bps": 40, "max_positions": 5, "max_positions_by_market": {"US": null, "KR": null, "KR_ETF": null}, "max_single_weight_pct": 20, "max_weight_by_market": {"US": null, "KR": null, "KR_ETF": null}, "max_new_per_day_by_market": {"US": 2, "KR": null, "KR_ETF": null}, "conditions": {"above_ma20": false, "above_ma50": true, "rsi_min": null, "rsi_max": 75, "high55_gap_max_pct": null, "live_vol_ratio_min": null, "above_ma120": false, "ma120_rising": false, "ret120_min_pct": null}}, "guardrails": {"halt_loss_cap_pct": 1, "big_loss_pause_pct": null, "month_mdd_stop_pct": null, "swap_loss_pct": null, "index_drop_stop_pct": 2, "halt_worst_drop_pct": 100, "halt_cap_scope": "all", "earnings_block": true, "disclosure_block": true}, "exit": {"stop_loss_pct": 7, "stop_basis": "touch", "hard_stop_pct": null, "vwap_loss": false, "tp_mode": "fixed_stages", "take_profit_pct": null, "tp_stages": [{"pct": 8, "sell_pct": 50}], "tp_retrace_pct": null, "tp_atr_mult": null, "trailing_activate_pct": null, "trailing_stop_pct": 8, "max_hold_days": null, "force_close_eod": false}, "trade_fill_enabled": false, "fill_share": 1, "dry_run": false}''',
    r'''{"version": 1, "market": "US", "sessions": ["regular"], "watchlist": {"source": "rule_us_pool", "manual_tickers": [], "max_candidates": 15, "min_avg_turnover_20d": null}, "entry": {"order_type": "LIMIT", "anchor": "vwap", "pullback_atr": 2.5, "vwap_prefilter_open_pct": 3.0, "max_slots": 5, "slot_weight_pct": 20, "extended_slippage_bps": 40}, "exit": {"stop_loss_pct": null, "take_profit_pct": null, "trailing_activate_pct": null, "trailing_stop_pct": null, "max_hold_days": null, "force_close_eod": true}}''',
)]


@pytest.mark.parametrize("old", SAVED)
def test_saved_configs_do_not_change(old):
    z = LC.normalize_config(old)
    assert json.dumps(z, sort_keys=True) == json.dumps(old, sort_keys=True)
    assert LC.core(z) == {k: v for k, v in LC.to_v2(old).items() if k not in ("dry_run", "guardrails", "owner_user_id")} and LC.normalize_config(LC.full(old)) == LC.to_v2(old)
    js = node(f"const c = {json.dumps(old)}; out.z = L.toConfig(L.toForm(c), c);")["z"]["config"]             # 화면에서 그냥 저장해도 같음
    assert js == {k: v for k, v in old.items()}, js


def test_saving_defaults_keeps_the_round_and_a_new_filter_restarts(web):
    z = LC.normalize_config(v2())
    a = make(web, z)
    M.ArenaOrder.query.count() or give(M.ArenaAgent.query.get(a["id"]), "AAA")
    r = web.patch(f"{U}/agents/{a['id']}", json={"strategy_config": LC.full(z)}).get_json()["agent"]
    assert r["attempt_no"] == 1
    r = web.patch(f"{U}/agents/{a['id']}", json={"strategy_config": {**z, "guardrails": {**z["guardrails"], "breadth_min_pct": 40}}}).get_json()["agent"]
    assert r["attempt_no"] == 1 and r["strategy_config"]["guardrails"]["breadth_min_pct"] == 40                  # 안전장치만 바꾸면 이어 감
    r = web.patch(f"{U}/agents/{a['id']}", json={"strategy_config": {**z, "universe": {**z["universe"], "stage2_only": True}}}).get_json()["agent"]
    assert r["attempt_no"] == 2


def test_new_fields_are_checked():
    z = LC.normalize_config(v2(universe=pool(sort_by="rs_pct", cap_rank_max=100, exclude_tickers=["aapl", KR1], excluded_sectors=[" 금융 ", "금융"], stage2_only=True, liq_grade_min="B", per_max=20),
                               guardrails={"disc_block_cats": ["negative_any", "offering"], "earnings_block_before_d": 3, "loss_streak_pause_cnt": 2, "disc_block_hours": 336}))
    assert {k: z["universe"][k] for k in LC.UNI_NEW if k in z["universe"]} == {"sort_by": "rs_pct", "cap_rank_max": 100, "exclude_tickers": ["AAPL", KR1], "excluded_sectors": ["금융"], "stage2_only": True, "liq_grade_min": "B", "per_max": 20}
    assert {k: z["guardrails"][k] for k in LC.GUARD_NEW if k in z["guardrails"]} == {"disc_block_cats": ["offering", "negative_any"], "earnings_block_before_d": 3, "loss_streak_pause_cnt": 2} and LC.normalize_config(z) == z
    for u in ({"sort_by": "x"}, {"cap_rank_max": 0}, {"cap_rank_max": 2001}, {"exclude_tickers": ["!!"]}, {"exclude_tickers": [f"A{chr(65 + i // 26)}{chr(65 + i % 26)}" for i in range(51)]}, {"excluded_sectors": "금융"},
              {"excluded_sectors": [str(i) for i in range(31)]}, {"stage2_only": 1}, {"liq_grade_min": "C"}, {"momentum_score_min": 101}, {"per_max": 0}, {"pbr_max": 101}, {"high52_gap_max_pct": 100}):
        bad(v2(universe=pool(**u)))
    for g in ({"breadth_min_pct": 0}, {"earnings_block_before_d": 15}, {"earnings_block_after_d": 8}, {"disc_block_hours": 0}, {"disc_block_hours": 721}, {"disc_block_cats": []}, {"disc_block_cats": ["x"]}, {"disc_block_cats": [[]]},
              {"upper_limit_guard_pct": 31}, {"sector_cap_pct": 4}, {"reentry_cooldown_days": 61}, {"loss_streak_pause_cnt": 0}):
        bad(v2(guardrails=g))


# ── 2. 정렬 · 필터 ──────────────────────────────────────────────────────
@pytest.mark.parametrize("key", [k for k in LC.SORTS if k != "turnover"])
def test_sort_by(key):
    for i, t in enumerate(("AAA", "BBB", "CCC", "DDD")):
        stock(t, turnover=1e9 - i)
    vals = {"AAA": 10, "BBB": 70, "CCC": 70}                              # DDD 는 값이 없어 맨 뒤
    for t, v in vals.items():
        trend(t, rs_pct=100 - v) if key == "rs_pct" else trend(t, total_score=v) if key == "total_score" else snap(t, **{key: v})
    assert picks(sort_by=key) == ["BBB", "CCC", "AAA", "DDD"] and picks() == ["AAA", "BBB", "CCC", "DDD"]
    assert picks(sort_by=key, pins=["DDD"])[0] == "DDD"


def test_sort_does_not_touch_manual_lists():
    for t in ("AAA", "BBB"):
        stock(t)
    snap("BBB", momentum_score=90)
    view = LC.views(LC.normalize_config(v2(universe={"source": "manual", "manual_tickers": ["AAA", "BBB"], "sort_by": "momentum_score", "stage2_only": True})))[0]
    assert [r["ticker"] for r in RUN.discover(view, CLOCK["t"])[0]] == ["AAA", "BBB"]


S, T, Q = snap, trend, liq
@pytest.mark.parametrize("u, put, yes, no", [
    ({"ma_aligned_only": True}, S, {"ma_aligned": True}, {"ma_aligned": False}), ({"stage2_only": True}, T, {"stage2": True}, {"stage2": False}), ({"bb_squeeze_only": True}, T, {"bb_squeeze": True}, {"bb_squeeze": False}),
    ({"profitable_only": True}, S, {"eps": .1}, {"eps": -1}), ({"momentum_score_min": 60}, S, {"momentum_score": 60}, {"momentum_score": 59}), ({"trend_score_min": 60}, S, {"trend_score": 60}, {"trend_score": 59}),
    ({"fundamental_score_min": 60}, S, {"fundamental_score": 60}, {"fundamental_score": 59}), ({"rs_pct_min": 80}, T, {"rs_pct": 20.0}, {"rs_pct": 20.5}), ({"per_max": 20}, S, {"per": 20}, {"per": 21}), ({"per_max": 20}, S, {"per": 5}, {"per": -5}),
    ({"pbr_max": 2}, S, {"pbr": 2}, {"pbr": 2.1}), ({"high52_gap_max_pct": 10}, S, {"high52": 112}, {"high52": 113}), ({"excluded_sectors": ["금융"]}, S, {"sector_name": "반도체"}, {"sector_name": "금융"})])
def test_filters(u, put, yes, no):
    for t in ("YES", "NO", "NIL"):
        stock(t)
    stock(ETF, "KR_ETF", name="KODEX 반도체", turnover=1e10)
    put("YES", **yes), put("NO", **no)
    assert picks(("US", "KR_ETF"), **u) == ["YES", ETF]                   # ETF 에는 없는 값이라 통과, 값이 빈 종목은 제외
    assert set(picks(("US", "KR_ETF"), **u, row_missing="pass", market_na="exclude")) == {"YES", "NIL"}


def test_rank_grade_nxt_leverage_and_excluded_tickers():
    stock("AAA", rank=100), stock("BBB", rank=101)
    assert picks(cap_rank_max=100) == ["AAA"]
    stock("CCC", turnover=1e7), stock("DDD", turnover=1e6), liq("DDD", grade="A", avg_turnover_20d=9e7), liq("AAA", grade="C", avg_turnover_20d=1.)      # 확인한 등급이 어림보다 먼저
    assert set(picks(liq_grade_min="B")) == {"BBB", "CCC", "DDD"} and set(picks(liq_grade_min="A")) == {"BBB", "DDD"}
    liq("BBB", is_leveraged_or_inverse=True), stock("TTT", name="Direxion 3X Bull"), stock("ULT", name="Ulta Beauty Inc")
    assert set(picks(exclude_leveraged_inverse=True)) == {"AAA", "CCC", "DDD", "ULT"}
    assert set(picks(exclude_tickers=["AAA", "BBB", "TTT"], pins=["AAA"])) == {"CCC", "DDD", "ULT"}
    for t in (KR1, KR2, "111111.KS"):
        stock(t, "KR", turnover=1e11)
    liq(KR1, is_nxt_listed=True, nxt_source="kis"), liq(KR2, is_nxt_listed=False, nxt_source="kis")
    assert set(picks(("US", "KR"), nxt_only=True, cap_rank_max=99)) == {KR1, "CCC", "DDD", "TTT", "ULT"} and picks(("KR",), exclude_tickers=[KR1[:6] + ".KQ", KR2]) == ["111111.KS"]


# ── 3. 안전장치 ─────────────────────────────────────────────────────────
def test_breadth_gate():
    a = bot(v2(guardrails__breadth_min_pct=45))
    px("AAA", 99)
    assert tick() == 0 and item(a)["reason"] == "조건 충족 · 시장 폭 확인 안 됨"
    b = M.MarketBreadthDaily(market="US", trade_date=LR._today("US", CLOCK["t"]), advancers=44, total=100)
    db.session.add(b), db.session.commit(), RUN._SRC.clear()
    assert tick() == 0 and item(a)["reason"] == "조건 충족 · 시장 폭 44% (하한 45%)"
    b.advancers = 45
    db.session.commit(), RUN._SRC.clear()
    assert tick() == 1 and held(a)


def test_earnings_and_news_windows():
    stock("AAA", earn="2026-12-19")                                         # 오늘 12-15(한국 날짜 기준 16일 새벽)
    view = lambda **g: LC.views(LC.normalize_config(v2(guardrails=g)))[0]
    chk = lambda v: RUN.blocked(v, RUN.facts(v, "AAA", CLOCK["t"]))
    left = (__import__("datetime").date(2026, 12, 19) - EX.kst_date(CLOCK["t"])).days
    assert chk(view(earnings_block=True, earnings_block_before_d=left)) == f"실적 D-{left}" and chk(view(earnings_block=True, earnings_block_before_d=left - 1)) is None and chk(view(earnings_block_before_d=14)) is None
    n = [0]
    def news(cat, hours, tone=None):
        n[0] += 1
        db.session.add(M.DisclosureEvent(market="US", ticker="AAA", source="SEC", category=cat, sentiment=tone, title="x", external_id=f"n{n[0]}", disclosed_at=EX._utc_naive(CLOCK["t"] - hours * 3600)))
        db.session.commit(), RUN._SRC.clear()
    on = lambda **g: chk(view(disclosure_block=True, **g))
    news("material_8k", 30)
    assert on() is None and on(disc_block_cats=["material_8k"]) == "악재 공시(주요 8-K)" and on(disc_block_cats=["material_8k"], disc_block_hours=24) is None
    news("contract", 20, "negative")
    assert on() is None and on(disc_block_cats=["negative_any"], disc_block_hours=24) == "악재 공시(부정 공시)"
    news("offering", 40)
    assert on() == "악재 공시(유상증자)" and on(disc_block_hours=24) is None and on(disc_block_hours=48) == "악재 공시(유상증자)" and chk(view()) is None
    news("offering", 24 * 20)
    assert on(disc_block_cats=["offering"], disc_block_hours=720) == "악재 공시(유상증자)"


def test_upper_limit_guard():
    CLOCK["t"] = kst(10)
    P2.BARS[KR1] = (70000, 1_000_000)
    a = bot(v2(("KR",), universe__manual_tickers=[KR1], guardrails__upper_limit_guard_pct=5))
    inst = {"grade": "A", "avg_turnover_20d": 1e11, "is_nxt_listed": True, "upper_limit_price": 72000, "limit_price_date": str(EX.kst_date(CLOCK["t"]))}
    mp = pytest.MonkeyPatch()
    mp.setattr(EX, "instrument", lambda t, m, now: inst)
    try:
        px(KR1, 69900)
        assert tick() == 0 and item(a, KR1)["reason"] == "조건 충족 · 상한가까지 2.9%"
        inst["upper_limit_price"] = 90000
        assert tick(61) == 1
    finally:
        mp.undo()
    g = LC.full(LC.normalize_config(v2(guardrails__upper_limit_guard_pct=5)))["guardrails"]
    day = inst["limit_price_date"]
    assert RUN._near_upper(g, "KR", 95, 100, day, CLOCK["t"]) and not RUN._near_upper(g, "KR", 94.9, 100, day, CLOCK["t"]) and not RUN._near_upper(g, "KR", 99, 100, "2026-12-01", CLOCK["t"]) and not RUN._near_upper(g, "US", 99, 100, day, CLOCK["t"])


@pytest.mark.parametrize("cap, ok", [(25, False), (45, True)])
def test_sector_cap(cap, ok):
    stock("AAA"), stock("BBB"), snap("AAA", sector_name="기술"), snap("BBB", sector_name="기술")
    a = bot(v2(guardrails__sector_cap_pct=cap, buy__max_single_weight_pct=20))
    px("BBB", 100), px("AAA", 99)
    P = M.ArenaPosition
    db.session.add(P(agent_id=a.id, ticker="BBB", market="US", qty=150, reserved_qty=0, avg_price=100, avg_fx_rate=1400, cost_basis_krw=21_000_000, currency="USD", opened_at=EX._utc_naive(CLOCK["t"])))
    db.session.commit()
    assert tick() == ok and (ok or item(a)["reason"] == f"조건 충족 · 섹터 비중 한도(기술 {cap}%)")


def sold(a, t, pnl, at, n=[0]):
    n[0] += 1
    db.session.add(M.ArenaOrder(agent_id=a.id, idempotency_key=f"s{n[0]}", request_hash="h", ticker=t, market=EX.market_of(t), side="SELL", order_type="LIMIT", status="FILLED", req_qty=1, fill_qty=1, fill_price=1, realized_pnl_krw=pnl, filled_at=EX._utc_naive(at), created_at=EX._utc_naive(at)))
    db.session.commit(), RUN._SRC.clear()


def test_reentry_cooldown():
    a = bot(v2(guardrails__reentry_cooldown_days=2))
    M.ArenaAgent.query.update({"round_started_at": EX._utc_naive(CLOCK["t"] - 30 * 86400)})
    db.session.commit()
    px("AAA", 99)
    sold(a, "AAA", -100, CLOCK["t"] - 86400)                               # 어제(1거래일 전) 손실
    assert tick() == 0 and item(a)["reason"] == "조건 충족 · 손실 매도 뒤 2거래일 쉬는 중"
    M.ArenaOrder.query.update({"filled_at": EX._utc_naive(CLOCK["t"] - 5 * 86400)})      # 3거래일 전
    db.session.commit(), RUN._SRC.clear()
    assert tick() == 1


def test_cooldown_ignores_profit_and_past_rounds():
    a = bot(v2(guardrails__reentry_cooldown_days=9, guardrails__loss_streak_pause_cnt=1))
    M.ArenaAgent.query.update({"round_started_at": EX._utc_naive(CLOCK["t"] - 3600)})
    sold(a, "AAA", -100, CLOCK["t"] - 86400)                               # 지난 회차
    sold(a, "AAA", 50, CLOCK["t"] - 5)
    px("AAA", 99)
    assert RUN._cooling(a, LC.views(LC.normalize_config(v2(guardrails__reentry_cooldown_days=9)))[0], "AAA", CLOCK["t"]) is None and RUN._streak(a, "US", CLOCK["t"]) == 0


def test_loss_streak():
    a = bot(v2(guardrails__loss_streak_pause_cnt=2))
    t = CLOCK["t"]
    sold(a, "BBB", -10, t - 50), sold(a, "BBB", -10, t - 49)                 # 같은 종목을 나눠 판 것은 하나
    assert RUN._streak(a, "US", t) == 1
    sold(a, "CCC", 10, t - 40), sold(a, "DDD", -10, t - 30)
    assert RUN._streak(a, "US", t) == 1
    sold(a, "EEE", -1, t - 20), sold(a, "FFF", 99, t - 10)
    px("AAA", 99)
    assert RUN._streak(a, "US", t) == 2 and tick() == 0 and item(a)["reason"] == "조건 충족 · 오늘 연속 손실 2번 도달" and RUN._streak(a, "KR", t) == 0


# ── 4. 미리보기 · 메타 ──────────────────────────────────────────────────
def test_preview_rows_and_meta(web, monkeypatch):
    boom = lambda *a, **k: (_ for _ in ()).throw(AssertionError("외부 호출"))
    import requests
    for o, k in ((requests.Session, "request"), (EX, "instrument"), (EX.D["quotes"], "get_quote")):
        monkeypatch.setattr(o, k, boom)
    for k in ("prices", "daily", "minutes"):
        monkeypatch.setitem(RUN.D, k, boom)
    stock("AAA", turnover=1e9), stock("BBB"), stock(KR1, "KR", turnover=1e11)
    snap("AAA", sector_name="금융", ma_aligned=False), snap("BBB", sector_name="기술", ma_aligned=True, momentum_score=77), snap(KR1, sector_name="반도체")
    trend("BBB", total_score=81, stage2=True, rs_pct=5)
    liq(KR1, upper_limit_price=103, limit_price_date=str(EX.kst_date(CLOCK["t"])))
    go = lambda m=("US",), g=None, **u: web.post(f"{U}/preview", json={"strategy_config": v2(m, universe=pool(**u), guardrails=g or {})}).get_json()
    r = go()
    assert r["matched"] == 2 and [x["ticker"] for x in r["rows"]] == ["AAA", "BBB"]
    r = go(ma_aligned_only=True, sort_by="rs_pct")
    x = r["rows"][0]
    assert r["matched"] == 1 and (x["ticker"], x["sector_name"], x["liq_grade"], x["score"], x["score_by"]) == ("BBB", "기술", "A", 95, "rs_pct") and [b["label"] for b in x["badges"]] == ["Stage 2", "정배열"]
    assert go(ma_aligned_only=True)["rows"][0]["score"] == 81 and go(excluded_sectors=["금융"])["matched"] == 1
    assert go(("KR",), {"upper_limit_guard_pct": 5})["rows"][0]["blocked"] == "상한가까지 1.9%"
    r = web.get(f"{U}/meta")
    assert r.get_json()["sectors"] == {"US": ["금융", "기술"], "KR": ["반도체"]} and r.headers["Cache-Control"] == "no-store"
    P2.ADMIN["on"] = False
    assert web.get(f"{U}/meta").status_code == 403


# ── 5. AI로 채우기 ──────────────────────────────────────────────────────
def test_ai_draft_fills_the_new_fields():
    out = lambda c, base="new": {"base": base, "config": c, "summary_1line": "한 줄", "tweak_chips": [], "warnings": []}
    stock("AAA"), snap("AAA", sector_name="금융")
    z = AI.build(out({"universe": {"source": "top_turnover", "stage2_only": True, "ma_aligned_only": True, "exclude_leveraged_inverse": True, "sort_by": "rs_pct"}, "buy": {"anchor": "high20_break"}, "exit": {"stop_loss_pct": 7},
                      "guardrails": {"breadth_min_pct": 45, "sector_cap_pct": 40}}), None)
    u, g = z["config"]["universe"], z["config"]["guardrails"]
    assert u["stage2_only"] and u["ma_aligned_only"] and u["exclude_leveraged_inverse"] and u["sort_by"] == "rs_pct" and g["breadth_min_pct"] == 45 and g["sector_cap_pct"] == 40 and not z["warnings"] and LC.normalize_config(z["config"]) == z["config"]
    y = AI.build(out({"universe": {"sort_by": "없는것", "liq_grade_min": "b", "cap_rank_max": 5000, "excluded_sectors": ["금융", "우주"], "exclude_tickers": ["TSLA"]}, "guardrails": {"earnings_block_before_d": 3, "disc_block_hours": 48, "disc_block_cats": ["offering", "뭔가"]}}, "current"), z["config"])
    u, g, text = y["config"]["universe"], y["config"]["guardrails"], " ".join(y["warnings"])
    assert (u["sort_by"], u["liq_grade_min"], u["cap_rank_max"], u["excluded_sectors"], u["exclude_tickers"], u["stage2_only"]) == ("rs_pct", "B", 2000, ["금융"], ["TSLA"], True)
    assert g["earnings_block"] and g["earnings_block_before_d"] == 3 and g["disclosure_block"] and g["disc_block_hours"] == 48 and g["disc_block_cats"] == ["offering"] and g["breadth_min_pct"] == 45
    assert "우주" in text and "시가총액 순위" in text
    off = AI.build(out({"universe": {"liq_grade_min": None}, "guardrails": {"earnings_block": False}}, "current"), y["config"])["config"]
    assert "liq_grade_min" not in off["universe"] and off["guardrails"]["earnings_block"] is False
    for k in (*LC.UNI_NEW, *LC.GUARD_NEW):
        assert k in AI.SYSTEM and AI.LABEL.get(k), k


# ── 6. 화면 ─────────────────────────────────────────────────────────────
def test_presets_and_form():
    z = node("""out.keys = Object.keys(L.PRESETS); for (const k of out.keys) out[k] = L.toConfig(L.toForm(L.preset(k)), L.BASE2);
      const f = (o) => L.toConfig({ ...L.toForm(L.BASE2), source: 'top_turnover', stop_loss_pct: '7', ...o }, L.BASE2);
      out.f = f({ sort_by: 'rs_pct', cap_rank_max: '200', exclude_tickers: 'aapl 005930.ks', excluded_sectors: '금융|기술', stage2_only: true, liq_grade_min: 'A', per_max: '15', disclosure_block: true, disc_block_hours: '48', dc_material_8k: true, dc_offering: false, breadth_min_pct: '45' });
      out.none = f({ disclosure_block: true, dc_offering: false, dc_insider_sell: false }); out.over = f({ cap_rank_max: '2001' });
      out.rules = L.rulesHtml({ strategy_config: out.f.config, type: 'nocode' }); out.sum = L.PRESETS && L.proCount({ ...L.toForm(L.BASE2), source: 'top_turnover', stage2_only: true, dc_material_8k: true, disclosure_block: true });""")
    assert len(z["keys"]) >= 4 and z["dip"]["config"] == LC.normalize_config(dip())
    for k in z["keys"]:
        c = z[k]["config"]
        assert LC.normalize_config(c) == c and not LC.pending(c), k
    lead, sc, kr = (LC.full(z[k]["config"]) for k in ("lead", "scalp", "krpull"))
    assert lead["markets"] == ["US", "KR"] and lead["buy"]["anchor"] == "high20_break" and all(lead["universe"][k] for k in ("stage2_only", "ma_aligned_only", "exclude_leveraged_inverse")) and lead["universe"]["sort_by"] == "rs_pct"
    assert sc["markets"] == ["US"] and sc["universe"]["cap_rank_max"] == 100 and sc["buy"]["anchor"] == "vwap" and sc["guardrails"]["earnings_block"] and sc["guardrails"]["disclosure_block"]
    assert kr["markets"] == ["KR", "KR_ETF"] and kr["universe"]["cap_rank_max"] == 200 and kr["universe"]["liq_grade_min"] == "B" and kr["buy"]["anchor"] == "pullback_from_high" and kr["guardrails"]["upper_limit_guard_pct"]
    c = z["f"]["config"]
    assert LC.normalize_config(c) == c and c["universe"]["exclude_tickers"] == ["AAPL", KR1] and c["universe"]["excluded_sectors"] == ["금융", "기술"] and c["guardrails"]["disc_block_cats"] == ["insider_sell", "material_8k"]
    assert z["none"]["field"] == "dc_offering" and z["over"]["field"] == "cap_rank_max"
    assert all(t in z["rules"] for t in ("상대강도 높은 순", "시가총액 200위 안", "PER 15 이하", "최근 2일 악재 공시", "오른 종목이 45% 아래면")), z["rules"]


def test_js_defaults_match_the_server():
    z = node("out.b = L.BASE2;")["b"]
    assert {k: z["universe"][k] for k in LC.UNI_NEW} == LC.UNI_NEW and {k: z["guardrails"][k] for k in LC.GUARD_NEW} == LC.GUARD_NEW


def test_modal_has_every_new_control():
    html = open(os.path.join(os.path.dirname(__file__), "..", "templates", "_lab_arena.html"), encoding="utf-8").read()
    names = set(re.findall(r'name="([^"]+)"', html))
    assert set(LC.UNI_NEW) <= names and set(LC.GUARD_NEW) - {"disc_block_cats"} <= names and {f"dc_{k}" for k in LC.DISC_CATS} <= names
    assert set(re.findall(r'<option value="([^"]+)"', html.split('name="sort_by"')[1].split("</select>")[0])) == set(LC.SORTS)
    assert all(x in html for x in ('data-preset="dip"', 'data-preset="lead"', 'data-preset="scalp"', 'data-preset="krpull"', 'id="laJsonBtn"', 'id="laJson"', 'id="laFormReset"', 'id="laFormDel"', 'data-set="cap_rank_max:100"', 'data-set="disc_block_hours:168"'))


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
