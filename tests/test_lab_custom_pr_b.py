"""커스텀 봇 확장 PR B — 매수 기준 5종 · 비중 · 분할 매수 · 요일/시각 · 손절 방식 · 본절 이동 · 조건식 · 수급/실적/공매도 확인 · AI 채우기. 네트워크 없음(4단계 시험의 인메모리 앱 재사용)."""
import json
import os
import re
import sys
from datetime import date, timedelta
from asset_ver import ver

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pytest

import test_lab_custom_pr_a as A
import test_lab_runner_stage4 as S4
from services import lab_ai_draft as AI
from services import lab_config as LC
from services import lab_rules_eval as LE
from test_lab_custom_pr_a import CLOCK, ETF, EX, KR1, LR, M, P2, PX, RUN, U, bad, bot, db, item, kst, lab_api, liq, orders, px, snap, stock, tick, trend, v2, web
from test_lab_phase2_pr2b import give, pos, rows, states
from test_lab_ui_stage5 import node

fresh, _env, _more, _deps = A.fresh, A._env, A._more, A._deps
OPEN = P2.US_OPEN


@pytest.fixture(autouse=True)
def _prb(_deps, monkeypatch):
    RUN.D.update(PosState=M.LabPositionState, Lead=M.ScreenerSignal, theme=lambda t: None)
    for k in ("flow", "earn", "short"):
        RUN.D[k] = lambda t, k=k: (_ for _ in ()).throw(AssertionError(f"{k} 를 부르면 안 됨"))
    yield
    for k in ("PosState", "Lead", "theme", "flow", "earn", "short", "bg"):
        RUN.D.pop(k, None)


def c(buy=None, exit=None, markets=("US",), **kw):
    """직접 고른 종목 하나를 보는 v2 봇"""
    names = {"US": "AAA", "KR": KR1, "KR_ETF": ETF}
    return v2(markets, universe={"source": "manual", "manual_tickers": [names[m] for m in markets]}, buy={"anchor": "pullback_from_high", "max_single_weight_pct": 20, **(buy or {})}, exit={"stop_loss_pct": 8, **(exit or {})}, **kw)


def bars(n=140, f=lambda i: 100 + i * .1, spread=1.):
    """12-14 까지의 일봉 n 개"""
    d, out = date(2026, 12, 14), []
    while len(out) < n:
        if RUN.MH.is_trading_day("US", d):
            out.append(d)
        d -= timedelta(days=1)
    return [(x, f(i), f(i) + spread, f(i) - spread, f(i), 1e6) for i, x in enumerate(reversed(out))]


def use(monkeypatch, L):
    monkeypatch.setitem(RUN.D, "daily", lambda t: L)
    RUN._DAY.clear()


def view(cfg):
    return LC.views(LC.normalize_config(cfg))[0]


# ── 1. 예전 설정 그대로 ─────────────────────────────────────────────────
SAVED = [json.loads(x) for x in (
    r'''{"version": 2, "markets": ["US"], "sessions": {"US": ["after"]}, "overnight": false, "universe": {"source": "market_movers", "manual_tickers": [], "pins": [], "max_candidates": 50, "max_watch_per_bot": 50, "min_avg_turnover_20d": {"US": null, "KR": null, "KR_ETF": null}, "reg_change_min_pct": 16, "reg_turnover_usd_min": 200000, "reg_turnover_usd_max": 5000000, "exclude_non_common_us": true, "exclude_half_day_after": true, "exclude_my_holdings": false, "market_na": "pass", "row_missing": "exclude"}, "buy": {"anchor": "regular_close", "pullback_atr": 2.5, "vwap_prefilter_open_pct": 3, "limit_offset_pct": -5, "order_near_pct": 2, "entry_window_ny": ["16:01", "17:15"], "extended_slippage_bps": 40, "max_positions": 17, "max_positions_by_market": {"US": null, "KR": null, "KR_ETF": null}, "max_single_weight_pct": 6, "max_weight_by_market": {"US": null, "KR": null, "KR_ETF": null}, "max_new_per_day_by_market": {"US": null, "KR": null, "KR_ETF": null}, "conditions": {"above_ma20": false, "above_ma50": false, "rsi_min": null, "rsi_max": null, "high55_gap_max_pct": null, "live_vol_ratio_min": null, "above_ma120": false, "ma120_rising": false, "ret120_min_pct": null}}, "guardrails": {"halt_loss_cap_pct": null, "big_loss_pause_pct": null, "month_mdd_stop_pct": null, "swap_loss_pct": null, "index_drop_stop_pct": null, "halt_worst_drop_pct": 50, "halt_cap_scope": "small_or_grade_c", "earnings_block": false, "disclosure_block": false}, "exit": {"stop_loss_pct": 20, "stop_basis": "touch", "hard_stop_pct": null, "vwap_loss": false, "tp_mode": "single", "take_profit_pct": 4, "tp_stages": [], "tp_retrace_pct": null, "tp_atr_mult": null, "trailing_activate_pct": null, "trailing_stop_pct": null, "max_hold_days": 2, "force_close_eod": false}, "trade_fill_enabled": true, "fill_share": 1, "dry_run": false}''',
    r'''{"version": 2, "markets": ["US", "KR"], "sessions": {"US": ["regular"], "KR": ["regular"]}, "overnight": false, "universe": {"source": "top_turnover", "manual_tickers": [], "pins": [], "max_candidates": 15, "max_watch_per_bot": 15, "min_avg_turnover_20d": {"US": null, "KR": null, "KR_ETF": null}, "reg_change_min_pct": null, "reg_turnover_usd_min": null, "reg_turnover_usd_max": null, "exclude_non_common_us": false, "exclude_half_day_after": false, "exclude_my_holdings": false, "market_na": "pass", "row_missing": "exclude", "sort_by": "rs_pct", "ma_aligned_only": true, "stage2_only": true, "exclude_leveraged_inverse": true, "rs_pct_min": 80}, "buy": {"anchor": "high20_break", "pullback_atr": 2.5, "vwap_prefilter_open_pct": 3, "limit_offset_pct": 1, "order_near_pct": null, "entry_window_ny": null, "extended_slippage_bps": 40, "max_positions": 8, "max_positions_by_market": {"US": null, "KR": null, "KR_ETF": null}, "max_single_weight_pct": 12, "max_weight_by_market": {"US": null, "KR": null, "KR_ETF": null}, "max_new_per_day_by_market": {"US": null, "KR": null, "KR_ETF": null}, "conditions": {"above_ma20": false, "above_ma50": false, "rsi_min": null, "rsi_max": null, "high55_gap_max_pct": null, "live_vol_ratio_min": null, "above_ma120": false, "ma120_rising": false, "ret120_min_pct": null}}, "guardrails": {"halt_loss_cap_pct": null, "big_loss_pause_pct": null, "month_mdd_stop_pct": null, "swap_loss_pct": null, "index_drop_stop_pct": null, "halt_worst_drop_pct": 50, "halt_cap_scope": "small_or_grade_c", "earnings_block": true, "disclosure_block": false}, "exit": {"stop_loss_pct": 7, "stop_basis": "touch", "hard_stop_pct": null, "vwap_loss": false, "tp_mode": "none", "take_profit_pct": null, "tp_stages": [], "tp_retrace_pct": null, "tp_atr_mult": null, "trailing_activate_pct": 15, "trailing_stop_pct": 10, "max_hold_days": null, "force_close_eod": false}, "trade_fill_enabled": false, "fill_share": 1, "dry_run": false}''',
    r'''{"version": 2, "markets": ["US"], "sessions": {"US": ["regular"]}, "overnight": false, "universe": {"source": "top_turnover", "manual_tickers": [], "pins": [], "max_candidates": 15, "max_watch_per_bot": 15, "min_avg_turnover_20d": {"US": null, "KR": null, "KR_ETF": null}, "reg_change_min_pct": null, "reg_turnover_usd_min": null, "reg_turnover_usd_max": null, "exclude_non_common_us": false, "exclude_half_day_after": false, "exclude_my_holdings": false, "market_na": "pass", "row_missing": "exclude", "sort_by": "momentum_score", "cap_rank_max": 100, "ma_aligned_only": true, "momentum_score_min": 60}, "buy": {"anchor": "vwap", "pullback_atr": 2.5, "vwap_prefilter_open_pct": 3, "limit_offset_pct": 0, "order_near_pct": null, "entry_window_ny": null, "extended_slippage_bps": 40, "max_positions": 5, "max_positions_by_market": {"US": null, "KR": null, "KR_ETF": null}, "max_single_weight_pct": 20, "max_weight_by_market": {"US": null, "KR": null, "KR_ETF": null}, "max_new_per_day_by_market": {"US": null, "KR": null, "KR_ETF": null}, "conditions": {"above_ma20": false, "above_ma50": false, "rsi_min": null, "rsi_max": null, "high55_gap_max_pct": null, "live_vol_ratio_min": null, "above_ma120": false, "ma120_rising": false, "ret120_min_pct": null}}, "guardrails": {"halt_loss_cap_pct": null, "big_loss_pause_pct": null, "month_mdd_stop_pct": null, "swap_loss_pct": null, "index_drop_stop_pct": null, "halt_worst_drop_pct": 50, "halt_cap_scope": "small_or_grade_c", "earnings_block": true, "disclosure_block": true}, "exit": {"stop_loss_pct": 2, "stop_basis": "touch", "hard_stop_pct": null, "vwap_loss": false, "tp_mode": "single", "take_profit_pct": 3, "tp_stages": [], "tp_retrace_pct": null, "tp_atr_mult": null, "trailing_activate_pct": null, "trailing_stop_pct": null, "max_hold_days": null, "force_close_eod": true}, "trade_fill_enabled": false, "fill_share": 1, "dry_run": false}''',
    r'''{"version": 2, "markets": ["KR", "KR_ETF"], "sessions": {"KR": ["regular"]}, "overnight": false, "universe": {"source": "top_turnover", "manual_tickers": [], "pins": [], "max_candidates": 15, "max_watch_per_bot": 15, "min_avg_turnover_20d": {"US": null, "KR": null, "KR_ETF": null}, "reg_change_min_pct": null, "reg_turnover_usd_min": null, "reg_turnover_usd_max": null, "exclude_non_common_us": false, "exclude_half_day_after": false, "exclude_my_holdings": false, "market_na": "pass", "row_missing": "exclude", "sort_by": "trend_score", "cap_rank_max": 200, "liq_grade_min": "B"}, "buy": {"anchor": "pullback_from_high", "pullback_atr": 2, "vwap_prefilter_open_pct": 3, "limit_offset_pct": 0, "order_near_pct": null, "entry_window_ny": null, "extended_slippage_bps": 40, "max_positions": 8, "max_positions_by_market": {"US": null, "KR": null, "KR_ETF": null}, "max_single_weight_pct": 12, "max_weight_by_market": {"US": null, "KR": null, "KR_ETF": null}, "max_new_per_day_by_market": {"US": null, "KR": null, "KR_ETF": null}, "conditions": {"above_ma20": false, "above_ma50": false, "rsi_min": null, "rsi_max": null, "high55_gap_max_pct": null, "live_vol_ratio_min": null, "above_ma120": false, "ma120_rising": false, "ret120_min_pct": null}}, "guardrails": {"halt_loss_cap_pct": null, "big_loss_pause_pct": null, "month_mdd_stop_pct": null, "swap_loss_pct": null, "index_drop_stop_pct": null, "halt_worst_drop_pct": 50, "halt_cap_scope": "small_or_grade_c", "earnings_block": false, "disclosure_block": false, "upper_limit_guard_pct": 5}, "exit": {"stop_loss_pct": 7, "stop_basis": "touch", "hard_stop_pct": null, "vwap_loss": false, "tp_mode": "single", "take_profit_pct": 12, "tp_stages": [], "tp_retrace_pct": null, "tp_atr_mult": null, "trailing_activate_pct": null, "trailing_stop_pct": null, "max_hold_days": 15, "force_close_eod": false}, "trade_fill_enabled": false, "fill_share": 1, "dry_run": false}''',
    r'''{"version": 2, "markets": ["US"], "sessions": {"US": ["regular"]}, "overnight": false, "universe": {"source": "top_turnover", "manual_tickers": [], "pins": [], "max_candidates": 15, "max_watch_per_bot": 15, "min_avg_turnover_20d": {"US": null, "KR": null, "KR_ETF": null}, "reg_change_min_pct": null, "reg_turnover_usd_min": null, "reg_turnover_usd_max": null, "exclude_non_common_us": false, "exclude_half_day_after": false, "exclude_my_holdings": false, "market_na": "pass", "row_missing": "exclude", "per_max": 20}, "buy": {"anchor": "pullback_from_high", "pullback_atr": 2.5, "vwap_prefilter_open_pct": 3, "limit_offset_pct": 0, "order_near_pct": null, "entry_window_ny": null, "extended_slippage_bps": 40, "max_positions": 5, "max_positions_by_market": {"US": null, "KR": null, "KR_ETF": null}, "max_single_weight_pct": 20, "max_weight_by_market": {"US": null, "KR": null, "KR_ETF": null}, "max_new_per_day_by_market": {"US": null, "KR": null, "KR_ETF": null}, "conditions": {"above_ma20": false, "above_ma50": false, "rsi_min": null, "rsi_max": null, "high55_gap_max_pct": null, "live_vol_ratio_min": null, "above_ma120": false, "ma120_rising": false, "ret120_min_pct": null}}, "guardrails": {"halt_loss_cap_pct": null, "big_loss_pause_pct": null, "month_mdd_stop_pct": null, "swap_loss_pct": null, "index_drop_stop_pct": null, "halt_worst_drop_pct": 50, "halt_cap_scope": "small_or_grade_c", "earnings_block": false, "disclosure_block": true, "breadth_min_pct": 40, "disc_block_hours": 48}, "exit": {"stop_loss_pct": 7, "stop_basis": "touch", "hard_stop_pct": null, "vwap_loss": false, "tp_mode": "fixed_stages", "take_profit_pct": null, "tp_stages": [{"pct": 5, "sell_pct": 50}, {"pct": 10, "sell_pct": 50}], "tp_retrace_pct": null, "tp_atr_mult": null, "trailing_activate_pct": null, "trailing_stop_pct": null, "max_hold_days": null, "force_close_eod": false}, "trade_fill_enabled": false, "fill_share": 1, "dry_run": false}'''
)]


@pytest.mark.parametrize("old", A.SAVED + SAVED)
def test_saved_configs_do_not_change(old):
    z = LC.normalize_config(old)
    assert json.dumps(z, sort_keys=True) == json.dumps(old, sort_keys=True) and LC.core(z) == LC.core(old)
    assert LC.core(old) == {k: v for k, v in LC.to_v2(old).items() if k not in ("dry_run", "guardrails", "owner_user_id")} and LC.normalize_config(LC.full(old)) == LC.to_v2(old)
    assert not {*LC.BUY_NEW, *LC.EXIT_NEW} & ({*LC.to_v2(old)["buy"], *LC.to_v2(old)["exit"]})
    assert node(f"const c = {json.dumps(old)}; out.z = L.toConfig(L.toForm(c), c);")["z"]["config"] == old


def test_new_columns_are_added_to_an_old_table():
    src = open(os.path.join(S4.ROOT, "app.py"), encoding="utf-8").read()
    m = re.search(r'\("lab_position_state", \((.*?)\)\)\)', src, re.S)[0]
    from sqlalchemy import create_engine, inspect, text
    e = create_engine("sqlite://")
    with e.begin() as k:
        k.execute(text("CREATE TABLE lab_position_state (id INTEGER PRIMARY KEY, agent_id INTEGER)")), k.execute(text("INSERT INTO lab_position_state VALUES (1, 1)"))
        for col, ddl in re.findall(r'\("(\w+)", "([^"]+)"\)', m):
            k.execute(text(f"ALTER TABLE lab_position_state ADD COLUMN {col} {ddl}"))
    assert {x["name"] for x in inspect(e).get_columns("lab_position_state")} >= {"buy_stage", "last_buy_price", "target_total_krw", "be_stop_price"}
    with e.begin() as k:
        assert tuple(k.execute(text("SELECT buy_stage, be_stop_price FROM lab_position_state")).one()) == (1, None)


def test_new_fields_are_checked():
    R1 = {"op": "FIRST", "ind": "rsi14", "cmp": ">=", "val": 50}
    z = LC.normalize_config(c({"anchor": "high55_break", "sizing_mode": "atr_risk", "risk_pct": 1, "split_buy": "2_pyramid", "split_gap_pct": 3, "weekdays": [4, 0, 0], "rules": [R1, {**R1, "op": "OR"}]},
                              {"stop_mode": "swing_low", "stop_loss_pct": None, "tp_stages": [{"pct": 5, "sell_pct": 50, "move_stop": "breakeven"}, {"pct": 9, "sell_pct": 50, "move_stop": "none"}], "rules": [{**R1, "ind": "pnl_pct"}]}))
    assert z["buy"]["limit_offset_pct"] == 1 and z["buy"]["weekdays"] == [0, 4] and z["exit"]["stop_swing_days"] == 5 and z["exit"]["tp_stages"] == [{"pct": 5, "sell_pct": 50, "move_stop": "breakeven"}, {"pct": 9, "sell_pct": 50}]
    assert z["exit"]["rules"][0]["sell_pct"] == 100 and LC.normalize_config(z) == z and LC.breakeven(z) is None and "weekdays" not in LC.normalize_config(c({"weekdays": [0, 1, 2, 3, 4]}))["buy"]
    for b in ({"anchor": "high55_break", "limit_offset_pct": 0}, {"anchor": "orb_15m", "order_near_pct": 1}, {"sizing_mode": "atr_risk"}, {"risk_pct": 11}, {"min_cash_pct": 91}, {"split_buy": "2_dip"}, {"split_buy": "2_dip", "split_gap_pct": 8}, {"split_gap_pct": .4},
              {"weekdays": []}, {"weekdays": [5]}, {"weekdays": [True]}, {"open_wait_min": 121}, {"close_cut_min": 1.5}, {"exec_freq": "x"}, {"exec_freq": "close_only", "close_cut_min": 15}, {"rules": [{**R1, "op": "AND"}]}, {"rules": [R1, R1]}, {"rules": [R1] + [{**R1, "op": "OR"}] * 8},
              {"rules": [{**R1, "ind": "pnl_pct"}]}, {"rules": [{**R1, "cmp": "=="}]}, {"rules": [{**R1, "val": "5"}]}, {"rules": [{**R1, "sell_pct": 50}]}):
        bad(c(b))
    for x in ({"stop_mode": "atr"}, {"stop_mode": "atr", "stop_atr_mult": .4}, {"stop_mode": "swing_low", "stop_swing_days": 31}, {"stop_mode": "atr", "stop_atr_mult": 2, "stop_basis": "close", "hard_stop_pct": 20}, {"stale_hold_days": 0}, {"stale_min_pnl_pct": 101},
              {"tp_stages": [{"pct": 5, "sell_pct": 50, "move_stop": "x"}]}, {"rules": [{**R1, "ind": "pnl_pct", "sell_pct": 40}]}, {"sell_before_earnings": 1}):
        bad(c(exit=x))
    for a in ("high55_break", "orb_15m", "pivot_break"):
        bad(c({"anchor": a}, sessions={"US": ["regular", "pre"]}))
    bad(c(exit={"stop_loss_pct": None}))
    assert LC.normalize_config(c(exit={"stop_loss_pct": None, "stop_mode": "atr", "stop_atr_mult": 2}))


# ── 2. 매수 기준 5종 ────────────────────────────────────────────────────
def target(cfg, now=None):
    return RUN._target(view(cfg), "AAA", now or CLOCK["t"])


def test_high55_break(monkeypatch):
    use(monkeypatch, bars(140, lambda i: 100 if i != 100 else 119))
    a = bot(c({"anchor": "high55_break"}))
    px("AAA", 119.5)
    tick()
    assert item(a)["reason"] == "돌파 대기" and item(a)["target_price"] == 120 and orders() == []
    px("AAA", 121.3)
    tick()
    assert item(a)["reason"] == "돌파 뒤 너무 오름"
    px("AAA", 120.5)
    tick()
    o, = orders()
    assert o.side == "BUY" and float(o.limit_price) <= 121.2 and float(o.stop_price) == pytest.approx(float(o.limit_price) * .92, abs=.02)


def test_ma20_pullback(monkeypatch):
    use(monkeypatch, bars())
    m20 = sum(100 + i * .1 for i in range(120, 140)) / 20
    p, base, why = target(c({"anchor": "ma20_pullback", "limit_offset_pct": -1}))
    RUN._load_daily(["AAA"], CLOCK["t"])
    p, base, why = target(c({"anchor": "ma20_pullback", "limit_offset_pct": -1}))
    assert (p, base, why) == (pytest.approx(m20 * .99), pytest.approx(m20), None)
    a = bot(c({"anchor": "ma20_pullback"}))
    px("AAA", round(m20 + .5, 2))
    tick()
    assert item(a)["reason"] == "목표가 대기"
    px("AAA", round(m20 - .1, 2))
    tick(60)
    assert len(orders()) == 1, item(a)["reason"]
    use(monkeypatch, bars(140, lambda i: 200 - i * .1))                  # 역배열
    RUN._load_daily(["AAA"], CLOCK["t"])
    assert target(c({"anchor": "ma20_pullback"}))[2] == "이평 정배열 아님"


def test_orb_15m(monkeypatch):
    use(monkeypatch, bars())
    a = bot(c({"anchor": "orb_15m"}))
    S4.MIN["AAA"] = [(i, 100, 110 if i == 14 else 105, 99, 104, 100.) for i in range(16)] + [(i, 109, 111, 108, 110.5, 100.) for i in range(16, 90)]
    CLOCK["t"] = OPEN_AT(10)
    px("AAA", 110.5)
    tick()
    assert item(a)["reason"] == "개장 15분 고가 대기" and orders() == []
    CLOCK["t"] = OPEN_AT(20)
    px("AAA", 109.5)
    tick()
    assert item(a)["target_price"] == 110 and item(a)["reason"] == "돌파 대기"        # 15분 뒤의 111 은 세지 않음
    px("AAA", 110.5)
    tick()
    assert len(orders()) == 1


def OPEN_AT(minute, d=15):
    return S4.et(9, 30, d) + minute * 60


def test_rsi_bounce(monkeypatch):
    L = bars(140, lambda i: 100 - max(0, i - 120) * 1.0 + (i % 2) * .3)
    use(monkeypatch, L)
    RUN._load_daily(["AAA"], CLOCK["t"])
    ind = RUN._ind("AAA")
    assert ind["rsi"] < 30
    p, base, why = target(c({"anchor": "rsi_bounce"}))
    assert why is None and base == L[-1][4] < p and LE.rsi([r[4] for r in L] + [p]) == pytest.approx(30)      # 이 값에서 끝나면 RSI 가 딱 30
    assert target(c({"anchor": "rsi_bounce", "conditions": {"rsi_min": 40}}))[0] > p
    a = bot(c({"anchor": "rsi_bounce"}))
    px("AAA", round(p - .3, 2))
    tick()
    assert item(a)["reason"] == "반등 대기"
    px("AAA", round(p + .2, 2))
    tick(60)
    assert len(orders()) == 1, item(a)["reason"]
    use(monkeypatch, bars())
    RUN._load_daily(["AAA"], CLOCK["t"])
    assert "이하 아님" in target(c({"anchor": "rsi_bounce"}))[2]


def test_pivot_break(monkeypatch):
    use(monkeypatch, bars())
    stock("AAA")
    a = bot(c({"anchor": "pivot_break"}))
    px("AAA", 120)
    tick()
    assert item(a)["reason"] == "피벗 자료 없음"
    trend("AAA", pivot=119.5)
    tick()
    assert item(a)["target_price"] == 119.5 and len(orders()) == 1


# ── 3. 비중 · 분할 매수 ─────────────────────────────────────────────────
def weight(cfg, entry=100., cap=20, t="AAA"):
    a = bot(cfg, name=f"w{M.ArenaAgent.query.count()}")
    stop, _ = RUN._stop_price(view(cfg), t, entry)
    return RUN._weight(a, view(cfg), t, cap, entry, stop, CLOCK["t"])


def test_sizing(monkeypatch):
    use(monkeypatch, bars(140, lambda i: 100., 2.))                      # 변동폭 4
    RUN._load_daily(["AAA"], CLOCK["t"])
    assert weight(c({"sizing_mode": "atr_risk", "risk_pct": 1}))[0] == pytest.approx(12.5)                    # 1 ÷ 8%
    assert weight(c({"sizing_mode": "atr_risk", "risk_pct": 1}, {"stop_loss_pct": None, "stop_mode": "atr", "stop_atr_mult": 3}))[0] == pytest.approx(1 / 12 * 100)
    assert weight(c({"sizing_mode": "atr_risk", "risk_pct": 1}, {"stop_loss_pct": None, "max_hold_days": 5}))[0] == pytest.approx(12.5)      # 손절이 없으면 변동폭 2배
    assert weight(c({"sizing_mode": "atr_risk", "risk_pct": 10}))[0] == 20 and weight(c())[0] == 20           # 상한은 넘지 않음
    for t, s in (("AAA", 40), ("BBB", 80), ("CCC", None)):
        stock(t), trend(t, total_score=s)
    z = v2(universe={"source": "manual", "manual_tickers": ["AAA", "BBB", "CCC"]}, buy={"anchor": "pullback_from_high", "sizing_mode": "score_weight"})
    assert [weight(z, t=t)[0] for t in ("AAA", "BBB")] == [10, 20] and weight(z, t="CCC") == (None, "점수 확인 안 됨")


def test_min_cash(monkeypatch):
    a = bot(c({"min_cash_pct": 30, "max_single_weight_pct": 50}))
    assert RUN._cash_pct(a) == 100 and RUN._keep_cash(a, view(c({"min_cash_pct": 70})), 50) == pytest.approx(30)
    px("AAA", 100)
    monkeypatch.setattr(RUN, "_cash_pct", lambda b: 30)
    tick()
    assert orders() == [] and "최소 현금 30% 유지" in item(a)["reason"]
    monkeypatch.setattr(RUN, "_cash_pct", lambda b: 40)
    tick()
    o, = orders()
    assert float(o.req_qty * o.limit_price) * 1300 == pytest.approx(EX.INITIAL_KRW * .1 * .985, rel=.02)


def filled(t="AAA"):
    return [(o.idempotency_key.split(":AAA:")[1], o.status, o.fill_qty, float(o.fill_price)) for o in orders(side="BUY") if o.fill_qty]


def test_two_step_pyramid():
    a = bot(c({"split_buy": "2_pyramid", "split_gap_pct": 3}, {"tp_mode": "single", "take_profit_pct": 20}))
    px("AAA", 100)
    tick(n=2)
    assert len(filled()) == 1 and float(pos(a).stop_loss_price) == pytest.approx(92, abs=.2)
    q1, = [x[2] for x in filled()]
    st, = states()
    assert (st.buy_stage, st.last_buy_price) == (1, float(pos(a).avg_price)) and q1 * 100 * 1300 == pytest.approx(EX.INITIAL_KRW * .1, rel=.03) and st.target_total_krw == pytest.approx(EX.INITIAL_KRW * .2, rel=.03)
    px("AAA", 102.5)
    tick(200)
    assert len(orders()) == 1
    a.is_enabled = False                                                  # 꺼진 봇은 더 사지 않음
    db.session.commit()
    px("AAA", 104)
    tick(20)
    assert len(orders()) == 1
    a.is_enabled = True
    db.session.commit()
    tick(20)
    L = filled()
    assert len(L) == 2 and L[1][0] == "buy:a2:1" and abs(L[1][2] - q1) <= 6
    tick(20)
    st, = states()
    p = pos(a)
    assert st.buy_stage == 2 and st.last_buy_price == L[1][3] and st.entry_price == float(p.avg_price) and st.peak_price < 105                  # 평단이 오른 것을 액면분할로 보지 않음
    assert float(p.stop_loss_price) == pytest.approx(float(p.avg_price) * .92, abs=.25) and float(p.take_profit_price) == pytest.approx(float(p.avg_price) * 1.2, abs=.35)
    px("AAA", 110)
    tick(200, n=3)
    assert len(orders(side="BUY")) == 2 and RUN._new_today(a, CLOCK["t"]) == {"AAA"}


def test_three_step_dip_and_split(monkeypatch):
    a = bot(c({"split_buy": "3_split", "split_gap_pct": 4}, {"stop_loss_pct": 15}))
    px("AAA", 100)
    tick(n=2)
    q = filled()[0][2]
    for k, v in ((2, 95.5), (3, 91.5)):
        px("AAA", v)
        tick(200, n=2)
        assert states()[0].buy_stage == k and len(filled()) == k
    L = filled()
    assert [x[0] for x in L[1:]] == ["buy:a2:1", "buy:a3:1"] and .7 < L[1][2] / q < .85 and float(pos(a).stop_loss_price) < 85
    px("AAA", 86.5)
    tick(200, n=2)
    assert len(filled()) == 3                                             # 목표 차수를 다 채움
    p, st = pos(a), states()[0]
    before = st.last_buy_price
    p.qty, p.avg_price, p.stop_loss_price = p.qty * 2, p.avg_price / 2, p.stop_loss_price / 2                  # 2:1 액면분할
    db.session.commit()
    px("AAA", 43.5)
    tick()
    assert states()[0].last_buy_price == pytest.approx(before / 2) and states()[0].buy_stage == 3


def test_split_never_exceeds_the_weight_cap(monkeypatch):
    a = bot(c({"split_buy": "2_pyramid", "split_gap_pct": 3, "max_single_weight_pct": 20}))
    px("AAA", 100)
    tick(n=2)
    st, = states()
    st.target_total_krw *= 10
    db.session.commit()
    px("AAA", 110)
    tick(200, n=2)
    p = pos(a)
    assert len(filled()) == 2 and p.qty * 110 * 1300 <= EX.equity_krw(a.id, M.ArenaWallet.query.filter_by(agent_id=a.id).first()) * .2 * 1.005


def test_no_more_buys_after_a_sale_or_when_gated():
    a = bot(c({"split_buy": "2_dip", "split_gap_pct": 3, "close_cut_min": 60}, {"stop_loss_pct": 20}))
    px("AAA", 100)
    tick(n=2)
    CLOCK["t"] = S4.et(15, 5)                                             # 마감 60분 전부터는 추가 매수도 안 함
    px("AAA", 96)
    tick()
    assert len(orders()) == 1
    CLOCK["t"] = S4.et(10, 5, 16)
    o = orders()[0]
    db.session.add(M.ArenaOrder(agent_id=a.id, ticker="AAA", market="US", side="SELL", order_type="LIMIT", session="regular", tif="DAY", req_qty=1, fill_qty=1, status="FILLED", idempotency_key="x", request_hash="x", created_at=EX._utc_naive(CLOCK["t"] - 60), filled_at=EX._utc_naive(CLOCK["t"] - 60)))
    db.session.commit()
    tick()
    assert len(orders(side="BUY")) == 1 and o.side == "BUY"


# ── 4. 매도 ─────────────────────────────────────────────────────────────
def test_atr_and_swing_stop(monkeypatch):
    use(monkeypatch, bars(140, lambda i: 105. if i != 137 else 101., 2.))
    a = bot(c({"pullback_atr": 1.2}, {"stop_loss_pct": None, "stop_mode": "atr", "stop_atr_mult": 2}))
    b = bot(c({"pullback_atr": 1.2}, {"stop_loss_pct": None, "stop_mode": "swing_low", "stop_swing_days": 3}), name="둘")
    e = bot(c({"pullback_atr": 1.2}, {"stop_loss_pct": None, "stop_mode": "swing_low", "stop_swing_days": 2}), name="셋")
    px("AAA", 101)
    tick(n=2)
    atr = RUN._DAY["AAA"]["atr"]
    o = orders(agent_id=a.id)[0]
    assert float(o.stop_price) == pytest.approx(float(o.limit_price) - 2 * atr, abs=.02) and float(orders(agent_id=b.id)[0].stop_price) == 99
    assert orders(agent_id=e.id) == [] and "이미 최근 저점 아래" in item(e)["reason"]                        # 최근 이틀 저점 103 보다 아래


STAGES = [{"pct": 5, "sell_pct": 40, "move_stop": "breakeven"}, {"pct": 10, "sell_pct": 40, "move_stop": "prev_stage"}, {"pct": 30, "sell_pct": 20}]


def test_stop_moves_to_breakeven_then_to_the_previous_stage():
    a = bot(c(exit={"tp_mode": "fixed_stages", "tp_stages": STAGES}))
    give(a, qty=100)
    pos(a).stop_loss_price = 92
    db.session.commit()
    px("AAA", 105.5)
    tick(n=3)
    p, st = pos(a), states()[0]
    assert (p.qty, st.stage_done, st.be_stop_price) == (60, 1, pytest.approx(100.2)) and float(p.stop_loss_price) == pytest.approx(100.2, abs=.011)
    px("AAA", 110.5)
    tick(n=3)
    p, st = pos(a), states()[0]
    assert (p.qty, st.stage_done, st.be_stop_price) == (20, 2, pytest.approx(105)) and float(p.stop_loss_price) == pytest.approx(105, abs=.011)
    px("AAA", 104.5)
    tick()
    s = orders(side="SELL")[-1]
    J = M.ArenaJournal.query.order_by(M.ArenaJournal.id.desc()).first()
    assert s.req_qty == 20 and "익절 뒤 옮긴 손절" in J.reasoning and pos(a) is None


def test_stop_does_not_move_without_the_option_and_never_goes_down():
    a = bot(c(exit={"tp_mode": "fixed_stages", "tp_stages": [{"pct": 5, "sell_pct": 40}, {"pct": 10, "sell_pct": 40, "move_stop": "breakeven"}]}))
    give(a, qty=100)
    pos(a).stop_loss_price = 104
    db.session.commit()
    px("AAA", 105.5)
    tick(n=3)
    assert states()[0].stage_done == 1 and states()[0].be_stop_price is None and float(pos(a).stop_loss_price) == 104
    px("AAA", 110.5)
    tick(n=3)
    assert states()[0].be_stop_price == pytest.approx(100.2) and float(pos(a).stop_loss_price) == 104


def test_sell_before_earnings():
    stock("AAA"), stock("BBB")
    a = bot(c(exit={"sell_before_earnings": True}))
    snap("AAA", next_earnings_date="2026-12-16"), snap("BBB", next_earnings_date="2026-12-17")
    give(a), give(a, "BBB")
    px("AAA", 101), px("BBB", 101)
    tick()
    assert orders() == []
    CLOCK["t"] = S4.et(15, 41)
    tick()
    s, = orders()
    assert (s.ticker, s.side) == ("AAA", "SELL")
    CLOCK["t"] = S4.et(15, 41, 16)
    tick()
    assert [o.ticker for o in orders()] == ["AAA", "BBB"]


def test_stale_positions_are_sold():
    a = bot(c(exit={"stale_hold_days": 4, "stale_min_pnl_pct": 3}))
    give(a, days=5), give(a, "BBB", days=5), give(a, "CCC", days=1)      # 5일 전 = 12-10 → 4거래일째
    px("AAA", 102.9), px("BBB", 103), px("CCC", 100)
    tick()
    assert [o.ticker for o in orders(side="SELL")] == ["AAA"]


# ── 5. 조건식 ───────────────────────────────────────────────────────────
r = lambda op, ind, cmp, val, *p: {"op": op, "ind": ind, "cmp": cmp, "val": val, **({"sell_pct": p[0]} if p else {})}


def test_and_binds_tighter_than_or():
    f = lambda L, **v: LE.eval_buy_rules([r(*x) for x in L], v, "US")
    L = [("FIRST", "rsi14", ">=", 50), ("AND", "ret20", ">", 0), ("OR", "atr_pct", "<", 3)]
    assert [f(L, rsi14=a, ret20=b, atr_pct=d)[0] for a, b, d in ((50, 1, 9), (50, 0, 9), (50, 0, 2), (10, 1, 2), (10, 1, 3))] == [True, False, True, True, False]
    L = [("FIRST", "rsi14", ">=", 50), ("OR", "ret20", ">", 0), ("AND", "atr_pct", "<", 3)]                    # A 또는 (B 그리고 C)
    assert f(L, rsi14=60, ret20=0, atr_pct=9)[0] and not f(L, rsi14=1, ret20=1, atr_pct=9)[0]
    assert f(L[:1]) == (False, "RSI (14일)", []) and f([]) == (True, "", [])                                  # 모르는 값은 충족하지 않은 것
    late = [("FIRST", "rsi14", ">=", 50), ("AND", "earn_beat_streak", ">=", 2)]
    assert f(late, rsi14=1)[0] is False and f(late, rsi14=60)[::2] == (None, ["earn_beat_streak"]) and f(late, rsi14=60, earn_beat_streak=None)[0] is False and f(late, rsi14=60, earn_beat_streak=2)[0]
    kr = [r("FIRST", "kr_foreign_streak", ">=", 3), r("AND", "rsi14", ">=", 50)]
    assert LE.eval_buy_rules(kr, {"rsi14": 60}, "US")[0] is True and LE.eval_buy_rules(kr, {"rsi14": 60}, "US", na_pass=False)[0] is None and LE.eval_buy_rules(kr[:1], {}, "US")[0] is True


def test_sell_rules_pick_the_biggest_group():
    f = lambda L, fired=(), pool="KR", **v: LE.eval_sell_rules([r(*x) for x in L], v, pool, fired)
    L = [("FIRST", "pnl_pct", ">=", 10, 30), ("AND", "peak_dd", ">=", 3, 50), ("OR", "rsi_over", ">=", 80, 30)]
    assert f(L, pnl_pct=12, peak_dd=4, rsi_over=90)[0][:2] == (0, 50) and f(L, (0,), pnl_pct=12, peak_dd=4, rsi_over=90)[0][:2] == (1, 30) and f(L, (0, 1), pnl_pct=12, peak_dd=4, rsi_over=90)[0] is None
    k = [("FIRST", "kr_foreign_out", ">=", 3, 100)]
    assert f(k) == (None, ["kr_foreign_out"]) and f(k, kr_foreign_out=3)[0][1] == 100 and f(k, pool="US") == (None, [])


def test_indicator_values():
    up, dn = LE.indicators(bars()), LE.indicators(bars(140, lambda i: 200 - i * .1))
    v = LE.buy_values(up, 115, {"high52": 120, "pivot": 114, "stage2": True, "squeeze": True, "trend_score": 70, "rs_pct": 90}, {"open": 114, "orb": 114, "vwap": 114, "vol_ratio": 2})
    assert v["dc20_break"] == pytest.approx((115 / 114.9 - 1) * 100) and v["high52_near"] == pytest.approx(100 / 24) and v["ma_align"] == v["ts_stage2_sqz"] == 1 and v["rsi14"] == 100 and v["ts_rs_pct"] == 90 and set(v) == set(LE.BUY_INDS) - LE.LATE
    assert LE.buy_values(dn, 186)["ma_align"] == 0 and all(x is None for x in LE.buy_values({}, 100).values())
    turn = LE.indicators(bars(140, lambda i: 100 - i * .1 if i < 136 else 86.4 + (i - 135) * 3))
    assert turn["golden_cross"] and turn["macd_hist"] > 0 and not up["golden_cross"]                         # 계속 위에 있던 것은 크로스가 아님
    drop = bars(140, lambda i: 100 + i * .1 if i < 137 else 113 - (i - 136) * 4)
    d, day = LE.indicators(drop), drop[-1][0]
    assert d["dead_on"] and LE.sell_values(d, 100, 100, day - timedelta(days=9))["dead_cross"] == 1 and LE.sell_values(d, 100, 100, day + timedelta(days=1))["dead_cross"] == 0      # 사기 전에 생긴 신호로는 팔지 않음
    s = LE.sell_values(up, 112, 100, day, {"stage2": False}, {"open": 116, "high": 120, "vol_ratio": 2, "vwap_loss": 1, "peak": 125, "upper": 115, "index_px": 98, "index_ma20": 100, "bad_news": 0})
    assert set(s) == set(LE.SELL_INDS) - LE.LATE and s["peak_dd"] == 13 and s["upper_wick"] == pytest.approx(100 / 15) and s["idx_ma20_break"] == pytest.approx(2) and s["bear_dump"] == pytest.approx(400 / 116) and s["ts_stage2_exit"] == 1
    assert LE.swing_low(up, 3) == pytest.approx(112.7) and LE.swing_low(up, 31) is None and LE.opening_high([(0, 1, 5, 1, 1, 1), (15, 1, 9, 1, 1, 1)], 15) == 5
    assert 0 <= up["stoch_k"] <= 100 and up["atr14"] == pytest.approx(2) and up["low20"] == pytest.approx(111)


def test_buy_rules_block_and_pass():
    a = bot(c({"rules": [r("FIRST", "prev_high", "<=", -10)]}))
    px("AAA", 100)
    tick()
    assert orders() == [] and item(a)["reason"] == "매수 조건 미충족: 전일 고가 대비 %"
    b = bot(c({"rules": [r("FIRST", "prev_high", "<=", -10), r("OR", "bb_pos", "<=", 200)]}), name="둘")
    tick()
    assert [o.agent_id for o in orders()] == [b.id]


FLOW = lambda f, i=0: {"available": True, "foreign_streak": f, "inst_streak": i, "sum_5d": {"foreign_krw": f}}


def test_foreign_streak_is_checked_just_before_buying(monkeypatch):
    calls, jobs = [], []
    RUN.D["flow"] = lambda t: calls.append(t) or FLOW(2 if len(calls) == 1 else 3)
    RUN.D["bg"] = jobs.append
    a = bot(c({"rules": [r("FIRST", "kr_foreign_streak", ">=", 3)]}, markets=("KR",)))
    CLOCK["t"] = kst(10)
    P2.BARS[KR1] = (70000, 1_000_000)
    px(KR1, 72000)                                                        # 목표가 70,000 보다 위 → 묻지 않음
    tick(n=2)
    assert calls == [] == jobs
    px(KR1, 70000)
    tick()
    assert "수급 · 실적 확인 중" in item(a, KR1)["reason"] and calls == [] and len(jobs) == 1                 # 이 루프는 기다리지 않음
    tick()
    assert len(jobs) == 1
    jobs.pop()()
    tick()
    assert calls == [KR1] and orders() == [] and "외국인 연속 순매수 일수" in item(a, KR1)["reason"]
    tick(60, n=5)
    assert calls == [KR1] and jobs == []                                  # 30분 동안 다시 씀
    tick(1500)
    tick(60)
    jobs.pop()()
    tick(60)
    assert calls == [KR1, KR1] and len(orders()) == 1


def test_late_failures_do_not_stop_anything(monkeypatch):
    RUN.D["earn"] = lambda t: (_ for _ in ()).throw(RuntimeError("끊김"))
    RUN.D["short"] = lambda t: 4.0
    late = lambda *k: RUN._late("AAA", k, CLOCK["t"])
    assert late("earn_beat_streak", "short_pct") == ({"earn_beat_streak": None, "short_pct": 4.0}, False)
    RUN.D["earn"] = lambda t: {"available": True, "summary": {"beat_streak": 3}}
    assert late("earn_beat_streak")[0]["earn_beat_streak"] is None        # 실패도 5분은 다시 묻지 않음
    CLOCK["t"] += 301
    assert late("earn_beat_streak")[0]["earn_beat_streak"] == 3
    db.session.add(M.ScreenerSignal(ticker="AAA", market="US", earn_beat_streak=5, earn_updated_at=EX._utc_naive(CLOCK["t"] - 60), short_pct=9., short_updated_at=EX._utc_naive(CLOCK["t"] - 5 * 86400)))
    db.session.commit()
    RUN._SRC.clear()
    assert late("earn_beat_streak", "short_pct")[0] == {"earn_beat_streak": 5, "short_pct": 4.0}             # 스크리너가 받아 둔 새 값이 먼저, 오래된 것은 안 씀
    for i in range(300):
        RUN._late(f"T{i}", ["short_pct"], CLOCK["t"])
    assert len(RUN._LATE) == RUN.LATE_MAX
    RUN.D["theme"] = lambda t: 12
    RUN._SRC.clear()
    assert late("theme_buzz_24h")[0] == {"theme_buzz_24h": 12}
    a = bot(c({"rules": [r("FIRST", "earn_beat_streak", ">=", 6)]}, {"take_profit_pct": 5}))
    RUN.D["bg"] = lambda f: (_ for _ in ()).throw(RuntimeError("닫힘"))
    assert RUN._late("ZZZ", ["earn_beat_streak"], CLOCK["t"]) == ({"earn_beat_streak": None}, False) and a


def test_us_short_uses_the_module(monkeypatch):
    import types
    RUN.D.pop("short")
    monkeypatch.setitem(sys.modules, "yfinance", types.SimpleNamespace(Ticker=lambda t: types.SimpleNamespace(info={"shortPercentOfFloat": .184, "shortRatio": 3})))
    assert RUN._short("AAA") == {"short_pct": 18.4}
    import analysis.kr_short as KS
    monkeypatch.setattr(KS, "get_short", lambda t, fallback=True: {"available": True, "balance_pct": 2.5, "f": fallback})
    assert RUN._short(KR1) == {"short_pct": 2.5}


def test_sell_rules(monkeypatch):
    a = bot(c(exit={"rules": [r("FIRST", "pnl_pct", ">=", 5, 50), r("OR", "pnl_pct", "<=", -5, 100)]}))
    give(a, qty=10)
    px("AAA", 106)
    tick(n=2)
    assert pos(a).qty == 5
    tick(100, n=4)
    assert pos(a).qty == 5 and [o.idempotency_key.split(":AAA:")[1] for o in orders()] == ["sell:r0:1"]      # 같은 묶음은 한 번만
    a.is_enabled = False                                                  # 봇을 꺼도 매도는 계속
    db.session.commit()
    px("AAA", 94)
    tick(n=2)
    assert pos(a) is None and "sell:1" in orders()[-1].idempotency_key


def test_rule_sale_is_not_counted_as_a_take_profit_stage():
    a = bot(c(exit={"tp_mode": "fixed_stages", "tp_stages": [{"pct": 5, "sell_pct": 50}, {"pct": 20, "sell_pct": 50, "move_stop": "prev_stage"}], "rules": [r("FIRST", "peak_dd", ">=", 4, 50)]}))
    give(a, qty=100)
    px("AAA", 106)
    tick(n=2)
    assert pos(a).qty == 50
    px("AAA", 101.5)
    tick(n=3)
    assert pos(a).qty == 25 and states()[0].stage_done == 1 and states()[0].be_stop_price is None


def test_bad_news_sells_at_once_only_after_buying():
    a = bot(c(exit={"rules": [r("FIRST", "disc_neg_exit", ">=", 1, 100)]}, sessions={"US": ["regular", "pre"]}))
    give(a), give(a, "BBB")
    px("AAA", 101), px("BBB", 101)
    E = lambda t, at: db.session.add(M.DisclosureEvent(source="sec", external_id=f"{t}{at}", ticker=t, market="US", category="offering", title="증자", sentiment="negative", disclosed_at=EX._utc_naive(at)))
    E("AAA", CLOCK["t"]), E("BBB", CLOCK["t"] - 86400)
    db.session.commit()
    RUN._SRC.clear()
    tick()
    assert [o.ticker for o in orders()] == ["AAA"]


def test_foreign_selling_and_index_exit(monkeypatch):
    RUN.D["flow"] = lambda t: FLOW(-3)
    a = bot(c(exit={"rules": [r("FIRST", "kr_foreign_out", ">=", 3, 100)]}, markets=("KR",)))
    CLOCK["t"] = kst(10)
    P2.BARS[KR1] = (70000, 1_000_000)
    give(a, KR1, px=70000)
    px(KR1, 72000)
    tick()
    assert [o.side for o in orders()] == ["SELL"]
    CLOCK["t"] = OPEN + 86400
    b = bot(c(exit={"rules": [r("FIRST", "idx_ma20_break", ">=", 1, 100)]}), name="둘")
    give(b)
    px("AAA", 101), px("SPY", 105)
    tick()
    assert orders(agent_id=b.id) == []
    px("SPY", 100)
    tick()
    assert [o.side for o in orders(agent_id=b.id)] == ["SELL"]


def test_preview_never_calls_outside(web, monkeypatch):
    import requests
    boom = lambda *a, **k: (_ for _ in ()).throw(AssertionError("외부 호출"))
    monkeypatch.setattr(requests.Session, "request", boom), monkeypatch.setattr(RUN, "_late", boom)
    monkeypatch.setitem(RUN.D, "prices", boom), monkeypatch.setitem(RUN.D, "daily", boom), monkeypatch.setitem(RUN.D, "minutes", boom)
    stock("AAA")
    z = v2(universe={"source": "top_turnover"}, buy={"anchor": "high55_break", "rules": [r("FIRST" if not i else "AND", k, ">=", 1) for i, k in enumerate(sorted(LE.LATE & set(LE.BUY_INDS)))]},
           exit={"stop_loss_pct": 5, "rules": [r("FIRST", "kr_foreign_out", ">=", 3, 100), r("OR", "disc_neg_exit", ">=", 1, 100)]})
    p = web.post(f"{U}/preview", json={"strategy_config": z})
    assert p.status_code == 200 and [x["ticker"] for x in p.get_json()["rows"]] == ["AAA"]


# ── 6. 매수 시각 · 요일 ─────────────────────────────────────────────────
def gate(b, at, x=None, markets=("US",)):
    return RUN._time_gate(view(c(b, x, markets)), at)


def test_time_gates():
    et = S4.et                                                            # 12-15 화요일
    assert gate({"weekdays": [0]}, et(10)) == "매수하지 않는 요일" and gate({"weekdays": [1]}, et(10)) is None
    assert gate({"open_wait_min": 30}, et(9, 59)) == "개장 30분 대기" and gate({"open_wait_min": 30}, et(10)) is None and gate({"open_wait_min": 30}, et(9)) is None
    assert gate({"close_cut_min": 60}, et(15)) and gate({"close_cut_min": 60}, et(14, 59)) is None and gate({"close_cut_min": 60}, et(16, 30)) is None
    assert gate({"exec_freq": "close_only"}, et(15, 44)) == "마감 직전에만 매수" and gate({"exec_freq": "close_only"}, et(15, 45)) is None and gate({"exec_freq": "close_only"}, et(16))
    assert gate({"exec_freq": "weekly"}, et(10, 0, 14)) is None and gate({"exec_freq": "weekly"}, et(10)) == "이번 주 매수일이 지남" and gate({"exec_freq": "weekly", "weekdays": [1, 3]}, et(10)) is None and gate({"exec_freq": "weekly", "weekdays": [1, 3]}, et(10, 0, 17))
    assert gate({"weekdays": [0]}, kst(10), markets=("KR",)) and gate({"open_wait_min": 10}, kst(9, 5), markets=("KR",)) == "개장 10분 대기"


@pytest.mark.parametrize("b", [{"weekdays": [0]}, {"open_wait_min": 120}, {"close_cut_min": 120}, {"exec_freq": "close_only"}, {"exec_freq": "weekly"}])
def test_gates_stop_buys_but_never_sells(b):
    a = bot(c(b, {"stale_hold_days": 1, "stale_min_pnl_pct": 0}))
    CLOCK["t"] = S4.et(14, 30) if "close_cut_min" in b else OPEN
    give(a, "BBB")
    px("AAA", 100), px("BBB", 95)
    tick()
    assert [(o.ticker, o.side) for o in orders()] == [("BBB", "SELL")] and item(a)["reason"].startswith("조건 충족 · ")


# ── 7. AI로 채우기 ──────────────────────────────────────────────────────
def test_ai_maps_the_new_fields():
    cfg = {"markets": ["KR"], "sessions": {"KR": ["regular"]}, "universe": {"source": "top_turnover"}, "buy": {"anchor": "high55_break", "rules": [{"op": "FIRST", "ind": "kr_foreign_streak", "cmp": ">=", "val": "3"}]},
           "exit": {"stop_mode": "atr", "stop_atr_mult": 2, "tp_mode": "fixed_stages", "tp_stages": [{"pct": 7, "sell_pct": 50, "move_stop": "breakeven"}, {"pct": 15, "sell_pct": 50}]}}
    out = AI.build({"base": "new", "config": cfg, "summary_1line": "돌파", "warnings": []})
    z = out["config"]
    assert LC.normalize_config(z) == z and out["warnings"] == [] and z["buy"]["anchor"] == "high55_break" and z["buy"]["limit_offset_pct"] == 1 and z["buy"]["rules"] == [{"op": "FIRST", "ind": "kr_foreign_streak", "cmp": ">=", "val": 3}]
    assert (z["exit"]["stop_mode"], z["exit"]["stop_atr_mult"], z["exit"]["tp_stages"][0]["move_stop"]) == ("atr", 2, "breakeven") and "stop_loss_pct" in z["exit"]
    assert not re.search("high20_break \\+|가깝게", AI.SYSTEM) and all(k in AI.SYSTEM for k in (*LC.ANCHORS[5:], *LC.BUY_NEW, *LC.EXIT_NEW, *LE.BUY_INDS, *LE.SELL_INDS, "move_stop")) and "__" not in AI.SYSTEM
    assert all(k in AI.LABEL for k in (*LC.BUY_NEW, *LC.EXIT_NEW, "move_stop"))


@pytest.mark.parametrize("b, x, want", [
    ({"risk_pct": 50}, {}, lambda z: z["buy"]["sizing_mode"] == "atr_risk" and z["buy"]["risk_pct"] == 10), ({"split_buy": "2_dip"}, {"stop_loss_pct": 3}, lambda z: z["buy"]["split_gap_pct"] == 1.5), ({"split_buy": "3_split", "split_gap_pct": 5}, {"stop_loss_pct": .5}, lambda z: "split_buy" not in z["buy"]),
    ({"weekdays": ["1", 9, 1]}, {}, lambda z: z["buy"]["weekdays"] == [1]), ({"weekdays": "월"}, {}, lambda z: "weekdays" not in z["buy"]), ({"exec_freq": "close_only", "close_cut_min": 30}, {}, lambda z: z["buy"]["exec_freq"] == "close_only" and "close_cut_min" not in z["buy"]),
    ({"exec_freq": "close_only"}, {"force_close_eod": True}, lambda z: "exec_freq" not in z["buy"]), ({"rules": [{"ind": "없음", "val": 1}, {"op": "or", "ind": "rsi14", "val": 1e9}, {"op": "or", "ind": "ma_align", "val": True}, 5, {"ind": ["x"]}]}, {}, lambda z: [(q["op"], q["ind"], q["val"]) for q in z["buy"]["rules"]] == [("FIRST", "rsi14", 100000), ("OR", "ma_align", 1)]),
    ({}, {"stop_swing_days": 7, "stop_basis": "close"}, lambda z: z["exit"]["stop_mode"] == "swing_low" and z["exit"]["stop_basis"] == "touch"), ({}, {"stop_mode": "atr"}, lambda z: z["exit"]["stop_atr_mult"] == 2), ({}, {"rules": [{"ind": "pnl_pct", "val": 5, "sell_pct": 45}]}, lambda z: z["exit"]["rules"][0]["sell_pct"] == 50),
    ({"anchor": "orb_15m", "limit_offset_pct": -2, "order_near_pct": 1}, {"tp_retrace_pct": 50}, lambda z: z["buy"]["limit_offset_pct"] == 1 and z["exit"]["tp_mode"] == "none"), ({"anchor": "없는것"}, {}, lambda z: z["buy"]["anchor"] == "pullback_from_high")])
def test_ai_repairs_odd_answers(b, x, want):
    z = AI.build({"base": "new", "config": {"buy": b, "exit": {"stop_loss_pct": 8, **x} if "stop_mode" not in x and "stop_swing_days" not in x else x}})["config"]
    assert want(z) and LC.normalize_config(z) == z, z


# ── 8. 화면 ─────────────────────────────────────────────────────────────
def test_screen_table_and_round_trip():
    full = LC.normalize_config(c({"anchor": "orb_15m", "sizing_mode": "atr_risk", "risk_pct": 1, "min_cash_pct": 10, "split_buy": "3_split", "split_gap_pct": 2, "weekdays": [0, 2], "open_wait_min": 5, "close_cut_min": 10, "exec_freq": "weekly",
                                 "rules": [r("FIRST", "rsi14", ">", 50), r("OR", "kr_foreign_streak", ">=", 3)]},
                                {"stop_loss_pct": None, "stop_mode": "atr", "stop_atr_mult": 2, "tp_mode": "fixed_stages", "tp_stages": STAGES, "sell_before_earnings": True, "stale_hold_days": 10, "stale_min_pnl_pct": 1, "rules": [r("FIRST", "ma5_break", ">=", 0, 50)]}, ("KR",)))
    z = node(f"""const c = {json.dumps(full)}; out.ind = L.IND; out.back = L.toConfig(L.toForm(c), c); out.html = L.rulesHtml({{ type: 'nocode', strategy_config: c }}); out.row = L.ruleRow('sell', {{ op: 'OR', ind: 'pnl_pct', cmp: '<=', val: '"><b>', sell_pct: 50 }}, 1);
      const f = (o, b = L.BASE2) => L.toConfig({{ ...L.toForm(L.BASE2), stop_loss_pct: '8', ...o }}, b), one = (v) => JSON.stringify([{{ op: 'AND', ind: 'rsi14', cmp: '>=', val: v }}]);
      out.ok = [f({{ stop_mode: 'atr', stop_atr_mult: '2', stop_close: true }}), f({{ stop_mode: 'swing_low' }}), f({{ buy_rules: one('1,000') }}), f({{ wd_0: false }}), f({{ stop_loss_pct: '', stop_mode: 'atr', stop_atr_mult: '2' }}), f({{ anchor: 'high55_break', limit_offset_pct: '1', source: 'top_turnover' }}), f({{ anchor: 'rsi_bounce', limit_offset_pct: '1', s_US_pre: true }})];
      out.bad = [f({{ sizing_mode: 'atr_risk' }}), f({{ split_buy: '2_dip' }}), f({{ split_buy: '2_dip', split_gap_pct: '8' }}), f({{ buy_rules: one('') }}), f({{ sell_rules: one('x') }}), f(Object.fromEntries([0, 1, 2, 3, 4].map((i) => ['wd_' + i, false]))), f({{ stop_mode: 'atr' }}),
        f({{ exec_freq: 'close_only', force_close_eod: true }}), f({{ anchor: 'orb_15m', s_US_pre: true, limit_offset_pct: '1' }}), f({{ anchor: 'ma20_pullback', tp_mode: 'drop_retrace', tp_retrace_pct: '50' }}), f({{ split_buy: '2_pyramid', split_gap_pct: '5', take_profit_pct: '5' }})].map((x) => x.field || null);""")
    for k, T_ in (("buy", LE.BUY_INDS), ("sell", LE.SELL_INDS)):
        assert {n: v for g in z["ind"][k].values() for n, v in g.items()} == {n: list(v[:3]) for n, v in T_.items()}
    assert z["back"]["config"] == full and "<b>" not in z["row"]
    for t in ("개장 첫 15분의 고가", "하루 평균 변동폭의 2배 내리면 손절", "3번에 나눠 매수", "월 · 수요일에만", "본절로 손절 이동", "또는 외국인 연속 순매수 일수 ≥ 3", "(50% 매도)", "10거래일이 지나도"):
        assert t in z["html"], t
    for x in z["ok"]:
        assert "error" not in x and LC.normalize_config(x["config"]) == x["config"], x
    assert z["ok"][0]["config"]["exit"]["stop_basis"] == "touch" and z["ok"][1]["config"]["exit"]["stop_swing_days"] == 5 and z["ok"][2]["config"]["buy"]["rules"] == [r("FIRST", "rsi14", ">=", 1000)] and z["ok"][3]["config"]["buy"]["weekdays"] == [1, 2, 3, 4]
    assert z["bad"] == ["risk_pct", "split_gap_pct", "split_gap_pct", "buy_rules", "sell_rules", "wd_0", "stop_atr_mult", "exec_freq", "anchor", "tp_mode", "split_gap_pct"]


def test_preset_name_and_versions():
    h = open(os.path.join(S4.ROOT, "templates/_lab_arena.html"), encoding="utf-8").read()
    p = open(os.path.join(S4.ROOT, "templates/ai_bots.html"), encoding="utf-8").read()
    assert "미국 대형주 VWAP 단타" in h and "나스닥 VWAP" not in h and ver(p, "lab_arena.css") >= 12 and ver(p, "lab_arena.js") >= 17
