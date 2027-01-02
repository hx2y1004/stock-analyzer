"""커스텀 봇 설정(strategy_config_json)의 검사 · 정규화. 네트워크 · DB 없음.

version 1 = 시장 하나 + 눌림 · VWAP 매수(통합 4단계). 저장된 모양과 하는 일을 그대로 지킴.
version 2 = 여러 시장(US · KR · KR_ETF) · 종목 거르기 · 시장별 상한 · 안전장치 · 가상 매수(커스텀 v2.9).
  normalize_config : 검사하고 빠진 값을 채운 설정. 저장된 설정을 읽을 때 · 만들 때 · 바꿀 때 · 베낄 때 모두 이것을 지남
  to_v2 · core     : 두 설정을 같은 모양으로 비교. core 가 다를 때만 새 회차
  views            : 시장마다 한 장씩 v1 모양으로 편 설정. 실행기는 이것만 보고 움직임
  limits           : 겹치는 상한은 늘 작은 쪽
"""
import copy
import math
import re

from services import arena_exchange as EX, lab_rules_eval as LE

MAX_PER_BOT, MAX_WATCH = 15, 50
SOURCES = ("rule_us_pool", "top_turnover", "manual")
MOVERS = "market_movers"                                                # 그날 본장에서 크게 오른 미국 종목 (services/market_movers.py 의 기록, v2 만)
SURGE, DAY_OPEN = "kr_prev_surge", "kr_day_open"                        # 전 거래일에 크게 오른 한국 종목을 다음 날 시가 기준으로 삼 (market_movers 의 한국 기록)
EVENING, NIGHT = "evening_movers", "overnight"                           # 저녁(애프터장)에 크게 오른 종목을 미국 주간거래에서만 삼 (services/night_movers.py)
SESSIONS = {"US": ("regular", "pre", "after"), "KR": ("regular", "nxt")}
MARKETS = ("US", "KR", "KR_ETF")                                        # KR_ETF 는 KR 거래 시간을 같이 씀
ANCHORS = ("pullback_from_high", "vwap", "high20_break", "regular_close", "extended_close", "high55_break", "ma20_pullback", "orb_15m", "rsi_bounce", "pivot_break", DAY_OPEN)
UPWARD = ("high20_break", "high55_break", "orb_15m", "pivot_break", "rsi_bounce")      # 목표가 위로 올라설 때 사는 것. limit_offset_pct = 따라 살 허용 폭
DAY_ONLY = ("vwap", "high20_break", "high55_break", "orb_15m", "pivot_break", DAY_OPEN)            # 정규장 전용
NO_DROP = ("vwap", "ma20_pullback") + UPWARD                                             # 되돌릴 낙폭이 없어 drop_retrace 를 못 쓰는 것
SPLITS = {"1_full": (1,), "2_pyramid": (.5, .5), "2_dip": (.5, .5), "3_split": (.4, .3, .3)}      # 차수마다 사는 비율. 2_pyramid 만 오를 때, 나머지는 내릴 때 더 삼
EXIT_KEYS = ("stop_loss_pct", "take_profit_pct", "trailing_activate_pct", "trailing_stop_pct", "max_hold_days", "force_close_eod")
TP_MODES = ("none", "single", "fixed_stages", "drop_retrace", "atr_mult")
SCOPES = ("small_or_grade_c", "all")
SORTS = ("turnover", "total_score", "rs_pct", "momentum_score", "trend_score", "fundamental_score", "quality_score", "upside_pct")
DISC_CATS = ("offering", "insider_sell", "material_8k", "negative_any")
# 나중에 더한 칸과 그 기본값. 기본값인 칸은 저장하지 않아 예전에 저장한 설정의 모양(core)이 그대로임 → 읽을 때는 full() 로 채움
UNI_FLAGS = ("ma_aligned_only", "stage2_only", "bb_squeeze_only", "profitable_only", "exclude_leveraged_inverse", "nxt_only", "ma120_rising_only", "golden_cross_only", "kr_foreign_5d_only")
UNI_NUMS = {"momentum_score_min": (0, 100), "trend_score_min": (0, 100), "fundamental_score_min": (0, 100), "rs_pct_min": (0, 100), "per_max": (0.1, 1000), "pbr_max": (0.1, 100), "high52_gap_max_pct": (0, 99),
            "macd_hist_min": (-100, 100), "strong_bull_min": (0, 100), "stoch_k_min": (0, 100), "stoch_k_max": (0, 100), "atr_pct_min": (0, 100), "atr_pct_max": (0, 100)}      # 이 줄과 ma120_rising_only · golden_cross_only = 전일 일봉 지표 (lab_rules_eval.pre_tests)
UNI_NUMS.update(short_pct_min=(0, 100), short_pct_max=(0, 100))
UNI_NUMS.update(prev_turnover_krw_min=(0, 1e15), min_price_krw=(0, 1e8))      # 한국만: 전 거래일(가장 최근 마감) 거래대금 · 주가 하한(원)
UNI_INTS = {"kr_foreign_streak_min": (1, 20), "kr_inst_streak_min": (1, 20), "earn_beat_streak_min": (1, 20), "theme_buzz_min": (1, 100)}      # 이 줄과 short_pct_* · kr_foreign_5d_only = 수급 · 실적 · 뉴스 (lab_rules_eval.flow_tests)
UNI_RANGES = LE.PRE_RANGES + ("short_pct",)                              # 하한 · 상한이 모두 있는 것
UNI_NEW = {"sort_by": "turnover", "cap_rank_max": None, "exclude_tickers": [], "excluded_sectors": [], **dict.fromkeys(UNI_FLAGS, False), "liq_grade_min": None, **dict.fromkeys(UNI_NUMS), **dict.fromkeys(UNI_INTS)}
GUARD_NEW = {"breadth_min_pct": None, "earnings_block_before_d": 1, "earnings_block_after_d": 1, "disc_block_hours": 336, "disc_block_cats": ["offering", "insider_sell"], "upper_limit_guard_pct": None,
             "sector_cap_pct": None, "reentry_cooldown_days": None, "loss_streak_pause_cnt": None}
BUY_NEW = {"sizing_mode": "equal", "risk_pct": None, "min_cash_pct": None, "split_buy": "1_full", "split_gap_pct": None, "weekdays": None, "open_wait_min": None, "close_cut_min": None, "exec_freq": "intraday_20s", "entry_window_kr": None, "rules": []}
EXIT_NEW = {"stop_mode": "fixed", "stop_atr_mult": None, "stop_swing_days": None, "sell_before_earnings": False, "stale_hold_days": None, "stale_min_pnl_pct": 0.0, "max_hold_minutes": None, "rules": []}
NEW = {"universe": UNI_NEW, "guardrails": GUARD_NEW, "buy": BUY_NEW, "exit": EXIT_NEW}
CLOSE_ONLY_MIN = 15                                                     # exec_freq close_only: 정규장 마감 몇 분 전부터 사는지
MOVES = ("none", "breakeven", "prev_stage")                             # 익절 단계가 끝난 뒤 손절을 옮길 곳. 첫 단계의 prev_stage 는 본절
BREAKEVEN = 1.002
NO_OVERNIGHT = "미국 주간거래(overnight)는 저녁 급등주(evening_movers)를 고르고 거래 시간을 주간거래 하나로만 정한 봇이 쓸 수 있습니다"


def _bad(msg):
    raise EX.ArenaError(400, "bad_strategy_config", msg)


def _num(v, name, lo, hi, none=False, whole=False):
    if v is None and none:
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not lo <= v <= hi or whole and v != int(v):
        _bad(f"{name} 는 {lo}~{hi} 사이의 {'정수' if whole else '숫자'}여야 합니다")
    return int(v) if whole else v


def _keys(z, name, allowed):
    if not isinstance(z, dict):
        _bad(f"{name} 는 객체여야 합니다")
    extra = sorted(str(k) for k in z if k not in allowed)
    if extra:
        _bad(f"{name} 에 알 수 없는 키가 있습니다: {', '.join(extra)[:80]}")


def _bool(z, key, default=False, name=None):
    v = z.get(key, default)
    if not isinstance(v, bool):
        _bad(f"{name or key} 는 true 또는 false 여야 합니다")
    return v


def _pick(v, name, allowed):
    if not isinstance(v, str) or v not in allowed:
        _bad(f"{name} 는 {' · '.join(allowed)} 중 하나여야 합니다")
    return v


def _v1(cfg, need_exit=True):
    """v1 설정 검사 → 빠진 값을 채운 새 설정. 어긋나면 ArenaError 400. 매도 조건은 기본값을 넣지 않음"""
    _keys(cfg, "설정", ("version", "market", "sessions", "watchlist", "entry", "exit", "trade_fill_enabled", "fill_share", "dry_run"))
    market = _pick(cfg.get("market"), "market", ("US", "KR"))
    ses = cfg.get("sessions", ["regular"])
    if not isinstance(ses, list) or not ses or len(ses) > len(SESSIONS[market]):
        _bad("sessions 는 비어 있지 않은 목록이어야 합니다")
    for x in ses:
        _pick(x, "sessions", SESSIONS[market])
    if len(set(ses)) != len(ses):
        _bad("sessions 에 같은 값이 두 번 있습니다")

    w = cfg.get("watchlist")
    _keys(w, "watchlist", ("source", "manual_tickers", "max_candidates", "min_avg_turnover_20d"))
    source, names = _pick(w.get("source"), "watchlist.source", SOURCES), w.get("manual_tickers", [])
    if not isinstance(names, list) or len(names) > MAX_PER_BOT:
        _bad(f"watchlist.manual_tickers 는 최대 {MAX_PER_BOT}종목의 목록이어야 합니다")
    manual = []
    for t in names:
        t, m = EX.norm_ticker(t if isinstance(t, str) else None)
        if m != market:
            _bad(f"{t} 는 {market} 종목이 아닙니다")
        if t not in manual:
            manual.append(t)
    if source == "manual" and not manual:
        _bad("watchlist.manual_tickers 가 비어 있습니다")
    if source == "rule_us_pool" and market != "US":
        _bad("rule_us_pool 은 미국 봇만 쓸 수 있습니다")

    e = cfg.get("entry")
    _keys(e, "entry", ("order_type", "anchor", "pullback_atr", "vwap_prefilter_open_pct", "max_slots", "slot_weight_pct", "extended_slippage_bps"))
    anchor = _pick(e.get("anchor"), "entry.anchor", ("pullback_from_high", "vwap"))
    if anchor == "vwap" and ses != ["regular"]:
        _bad("vwap 은 정규장에서만 쓸 수 있습니다")

    x = cfg.get("exit")
    _keys(x, "exit", ("stop_loss_pct", "take_profit_pct", "trailing_activate_pct", "trailing_stop_pct", "max_hold_days", "force_close_eod"))
    eod = x.get("force_close_eod", False)
    if not isinstance(eod, bool):
        _bad("exit.force_close_eod 는 true 또는 false 여야 합니다")
    out = {
        "version": 1, "market": market, "sessions": list(ses),
        "watchlist": {"source": source, "manual_tickers": manual, "max_candidates": _num(w.get("max_candidates", MAX_PER_BOT), "watchlist.max_candidates", 1, MAX_PER_BOT, whole=True),
                      "min_avg_turnover_20d": _num(w.get("min_avg_turnover_20d"), "watchlist.min_avg_turnover_20d", 0, 1e15, none=True)},
        "entry": {"order_type": _pick(e.get("order_type", "LIMIT"), "entry.order_type", ("LIMIT",)), "anchor": anchor,
                  "pullback_atr": _num(e.get("pullback_atr", 2.5), "entry.pullback_atr", 0.1, 20),
                  "vwap_prefilter_open_pct": _num(e.get("vwap_prefilter_open_pct", 3.0), "entry.vwap_prefilter_open_pct", 0.1, 30),
                  "max_slots": _num(e.get("max_slots", 5), "entry.max_slots", 1, 20, whole=True),
                  "slot_weight_pct": _num(e.get("slot_weight_pct", 20), "entry.slot_weight_pct", 1, 100),
                  "extended_slippage_bps": _num(e.get("extended_slippage_bps", 40), "entry.extended_slippage_bps", 0, 500)},
        "exit": {"stop_loss_pct": _num(x.get("stop_loss_pct"), "exit.stop_loss_pct", 0.1, 90, none=True),
                 "take_profit_pct": _num(x.get("take_profit_pct"), "exit.take_profit_pct", 0.1, 1000, none=True),
                 "trailing_activate_pct": _num(x.get("trailing_activate_pct"), "exit.trailing_activate_pct", 0, 1000, none=True),
                 "trailing_stop_pct": _num(x.get("trailing_stop_pct"), "exit.trailing_stop_pct", 0.1, 90, none=True),
                 "max_hold_days": _num(x.get("max_hold_days"), "exit.max_hold_days", 1, 250, none=True, whole=True), "force_close_eod": eod}}
    z = out["exit"]
    if need_exit and not eod and all(z[k] is None for k in ("stop_loss_pct", "take_profit_pct", "trailing_stop_pct", "max_hold_days")):
        _bad("매도 조건이 하나는 있어야 합니다")
    if z["trailing_activate_pct"] is not None and z["trailing_stop_pct"] is None:
        _bad("trailing_activate_pct 는 trailing_stop_pct 와 함께 써야 합니다")
    fill, share = _bool(cfg, "trade_fill_enabled"), _num(cfg.get("fill_share", 1), "fill_share", 0.01, 1)
    if fill:                                                            # 꺼짐 · 1 은 기본값이라 적지 않음(예전 설정과 같은 모양이라야 저장할 때 새 회차가 안 됨)
        out["trade_fill_enabled"] = True
    if share != 1:
        out["fill_share"] = share
    if _bool(cfg, "dry_run"):
        out["dry_run"] = True
    return out


def _by_market(z, key, markets, group, lo, hi, whole=False):
    """시장마다 따로 적는 값. 안 적은 시장은 None(= 따로 정하지 않음)"""
    v = z.get(key) or {}
    _keys(v, f"{group}.{key}", MARKETS)
    return {m: _num(v.get(m), f"{group}.{key}.{m}", lo, hi, none=True, whole=whole) if m in markets else None for m in MARKETS}


def _tickers(names, name, markets, most):
    if not isinstance(names, list) or len(names) > most:
        _bad(f"{name} 는 최대 {most}종목의 목록이어야 합니다")
    out = []
    for t in names:
        t, m = EX.norm_ticker(t if isinstance(t, str) else None)
        if m not in {x[:2] for x in markets}:
            _bad(f"{t} 는 고른 시장의 종목이 아닙니다")
        if t not in out:
            out.append(t)
    return out


def _names(v, name, most):
    """겹치지 않는 짧은 이름의 목록 (섹터)"""
    if not isinstance(v, list) or len(v) > most or not all(isinstance(x, str) and 1 <= len(x.strip()) <= 40 for x in v):
        _bad(f"{name} 는 최대 {most}개의 이름 목록이어야 합니다")
    return sorted({x.strip() for x in v})


def _universe_new(u):
    out = {"sort_by": _pick(u.get("sort_by", "turnover"), "universe.sort_by", SORTS), "cap_rank_max": _num(u.get("cap_rank_max"), "universe.cap_rank_max", 1, 2000, none=True, whole=True),
           "exclude_tickers": _tickers(u.get("exclude_tickers", []), "universe.exclude_tickers", MARKETS, 50),              # 시장을 껐다 켜도 남게 모든 시장의 종목을 받음
           "excluded_sectors": _names(u.get("excluded_sectors", []), "universe.excluded_sectors", 30), **{k: _bool(u, k, name=f"universe.{k}") for k in UNI_FLAGS},
           "liq_grade_min": None if u.get("liq_grade_min") is None else _pick(u["liq_grade_min"], "universe.liq_grade_min", ("A", "B")),
           **{k: _num(u.get(k), f"universe.{k}", *w, none=True) for k, w in UNI_NUMS.items()}, **{k: _num(u.get(k), f"universe.{k}", *w, none=True, whole=True) for k, w in UNI_INTS.items()}}
    for k in UNI_RANGES:
        if None not in (out[f"{k}_min"], out[f"{k}_max"]) and out[f"{k}_min"] > out[f"{k}_max"]:
            _bad(f"universe.{k}_min 이 max 보다 큽니다")
    return {k: v for k, v in out.items() if v != UNI_NEW[k]}


def _guard_new(g):
    cats = g.get("disc_block_cats", GUARD_NEW["disc_block_cats"])
    if not isinstance(cats, list) or not cats:
        _bad("guardrails.disc_block_cats 는 비어 있지 않은 목록이어야 합니다")
    for c in cats:
        _pick(c, "guardrails.disc_block_cats", DISC_CATS)
    out = {"breadth_min_pct": _num(g.get("breadth_min_pct"), "guardrails.breadth_min_pct", 1, 99, none=True),
           "earnings_block_before_d": _num(g.get("earnings_block_before_d", 1), "guardrails.earnings_block_before_d", 0, 14, whole=True),
           "earnings_block_after_d": _num(g.get("earnings_block_after_d", 1), "guardrails.earnings_block_after_d", 0, 7, whole=True),
           "disc_block_hours": _num(g.get("disc_block_hours", 336), "guardrails.disc_block_hours", 1, 720, whole=True), "disc_block_cats": [c for c in DISC_CATS if c in cats],
           "upper_limit_guard_pct": _num(g.get("upper_limit_guard_pct"), "guardrails.upper_limit_guard_pct", 0.1, 30, none=True),
           "sector_cap_pct": _num(g.get("sector_cap_pct"), "guardrails.sector_cap_pct", 5, 100, none=True),
           "reentry_cooldown_days": _num(g.get("reentry_cooldown_days"), "guardrails.reentry_cooldown_days", 1, 60, none=True, whole=True),
           "loss_streak_pause_cnt": _num(g.get("loss_streak_pause_cnt"), "guardrails.loss_streak_pause_cnt", 1, 20, none=True, whole=True)}
    return {k: v for k, v in out.items() if v != GUARD_NEW[k]}


def _rules(v, name, inds, most, sell=False):
    """조건식 [{op, ind, cmp, val(, sell_pct)}]. 첫 줄의 op 는 FIRST, 그 뒤는 AND · OR"""
    if not isinstance(v, list) or len(v) > most:
        _bad(f"{name} 는 최대 {most}줄의 목록이어야 합니다")
    out = []
    for i, r in enumerate(v):
        _keys(r, name, ("op", "ind", "cmp", "val") + (("sell_pct",) if sell else ()))
        q = {"op": _pick(r.get("op"), f"{name}.op", ("AND", "OR") if i else ("FIRST",)), "ind": _pick(r.get("ind"), f"{name}.ind", tuple(inds)), "cmp": _pick(r.get("cmp"), f"{name}.cmp", tuple(LE.CMP)),
             "val": _num(r.get("val"), f"{name}.val", -100000, 100000)}
        if sell:
            q["sell_pct"] = _num(r.get("sell_pct", 100), f"{name}.sell_pct", 1, 100, whole=True)
            if q["sell_pct"] not in (100, 50, 30):
                _bad(f"{name}.sell_pct 는 100 · 50 · 30 중 하나여야 합니다")
        out.append(q)
    return out


def _buy_new(b, anchor, ses):
    days = b.get("weekdays")
    if days is not None:
        if not isinstance(days, list) or not days or any(isinstance(d, bool) or not isinstance(d, int) or not 0 <= d <= 4 for d in days):
            _bad("buy.weekdays 는 0(월)~4(금)의 비어 있지 않은 목록이어야 합니다")
        days = sorted(set(days))
    out = {"sizing_mode": _pick(b.get("sizing_mode", "equal"), "buy.sizing_mode", ("equal", "atr_risk", "score_weight")), "risk_pct": _num(b.get("risk_pct"), "buy.risk_pct", 0.1, 10, none=True),
           "min_cash_pct": _num(b.get("min_cash_pct"), "buy.min_cash_pct", 0, 90, none=True), "split_buy": _pick(b.get("split_buy", "1_full"), "buy.split_buy", tuple(SPLITS)),
           "split_gap_pct": _num(b.get("split_gap_pct"), "buy.split_gap_pct", 0.5, 30, none=True), "weekdays": None if days == [0, 1, 2, 3, 4] else days,
           "open_wait_min": _num(b.get("open_wait_min"), "buy.open_wait_min", 0, 120, none=True, whole=True), "close_cut_min": _num(b.get("close_cut_min"), "buy.close_cut_min", 0, 120, none=True, whole=True),
           "exec_freq": _pick(b.get("exec_freq", "intraday_20s"), "buy.exec_freq", ("intraday_20s", "close_only", "weekly")),
           "entry_window_kr": _window(b.get("entry_window_kr"), "entry_window_kr", "한국", "09:00", "15:30"), "rules": _rules(b.get("rules") or [], "buy.rules", LE.BUY_INDS, 8)}
    if out["sizing_mode"] == "atr_risk" and out["risk_pct"] is None:
        _bad("sizing_mode atr_risk 는 risk_pct 와 함께 써야 합니다")
    if out["split_buy"] != "1_full" and out["split_gap_pct"] is None:
        _bad("나눠서 매수(split_buy)는 split_gap_pct 와 함께 써야 합니다")
    if out["exec_freq"] == "close_only" and (anchor == "regular_close" or any("regular" not in L for L in ses.values()) or (out["close_cut_min"] or 0) >= CLOSE_ONLY_MIN):
        _bad(f"exec_freq close_only 는 정규장을 켠 봇만 쓸 수 있고 close_cut_min 은 {CLOSE_ONLY_MIN}보다 작아야 합니다")
    return {k: v for k, v in out.items() if v != BUY_NEW[k]}


def _exit_new(x):
    mode = _pick(x.get("stop_mode", "fixed"), "exit.stop_mode", ("fixed", "atr", "swing_low"))
    out = {"stop_mode": mode, "stop_atr_mult": _num(x.get("stop_atr_mult"), "exit.stop_atr_mult", 0.5, 10, none=True),
           "stop_swing_days": _num(5 if mode == "swing_low" and x.get("stop_swing_days") is None else x.get("stop_swing_days"), "exit.stop_swing_days", 2, 30, none=True, whole=True),
           "sell_before_earnings": _bool(x, "sell_before_earnings", name="exit.sell_before_earnings"), "stale_hold_days": _num(x.get("stale_hold_days"), "exit.stale_hold_days", 1, 250, none=True, whole=True),
           "stale_min_pnl_pct": _num(x.get("stale_min_pnl_pct", 0.0), "exit.stale_min_pnl_pct", -50, 100),
           "max_hold_minutes": _num(x.get("max_hold_minutes"), "exit.max_hold_minutes", 1, 390, none=True, whole=True), "rules": _rules(x.get("rules") or [], "exit.rules", LE.SELL_INDS, 6, sell=True)}
    if mode == "atr" and out["stop_atr_mult"] is None:
        _bad("stop_mode atr 는 stop_atr_mult 와 함께 써야 합니다")
    return {k: v for k, v in out.items() if v != EXIT_NEW[k]}


def _window(v, name="entry_window_ny", where="뉴욕", lo="04:00", hi="20:00"):
    if v is None:
        return None
    if not isinstance(v, list) or len(v) != 2 or not all(isinstance(x, str) and re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", x) for x in v) or not lo <= v[0] < v[1] <= hi:
        _bad(f'buy.{name} 는 {where} 시각 ["09:45", "15:30"] 모양이고 {lo}~{hi} 안이어야 합니다')
    return list(v)


def _v2(cfg, need_exit=True):
    _keys(cfg, "설정", ("version", "markets", "sessions", "overnight", "universe", "buy", "guardrails", "exit", "trade_fill_enabled", "fill_share", "dry_run", "owner_user_id"))
    markets = cfg.get("markets")
    if not isinstance(markets, list) or not markets or len(markets) > len(MARKETS):
        _bad("markets 는 비어 있지 않은 목록이어야 합니다")
    for m in markets:
        _pick(m, "markets", MARKETS)
    markets = [m for m in MARKETS if m in markets]                      # 순서 · 중복은 뜻이 없음
    lands = [z for z in ("US", "KR") if any(m[:2] == z for m in markets)]
    if _bool(cfg, "overnight"):
        _bad(NO_OVERNIGHT)
    raw = cfg.get("sessions") or {}
    _keys(raw, "sessions", ("US", "KR"))
    ses = {}
    for z in lands:
        L = raw.get(z, ["regular"])
        if not isinstance(L, list) or not L:
            _bad(f"sessions.{z} 는 비어 있지 않은 목록이어야 합니다")
        if NIGHT in L and (L != [NIGHT] or not isinstance(cfg.get("universe"), dict) or cfg["universe"].get("source") != EVENING):
            _bad(NO_OVERNIGHT)
        for x in () if NIGHT in L else L:
            _pick(x, f"sessions.{z}", SESSIONS[z])
        ses[z] = [x for x in SESSIONS[z] if x in L] or list(L)

    u = cfg.get("universe")
    _keys(u, "universe", ("source", "manual_tickers", "pins", "max_candidates", "max_watch_per_bot", "min_avg_turnover_20d", "reg_change_min_pct", "reg_turnover_usd_min",
                          "reg_turnover_usd_max", "exclude_non_common_us", "exclude_half_day_after", "exclude_my_holdings", "market_na", "row_missing", *UNI_NEW))
    source = _pick(u.get("source"), "universe.source", SOURCES + (MOVERS, EVENING, SURGE))
    manual = _tickers(u.get("manual_tickers", []), "universe.manual_tickers", markets, MAX_WATCH)
    if source == "manual" and not manual:
        _bad("universe.manual_tickers 가 비어 있습니다")
    if source == "rule_us_pool" and markets != ["US"]:
        _bad("rule_us_pool 은 미국만 고른 봇이 쓸 수 있습니다")
    lo, hi = (_num(u.get(f"reg_turnover_usd_{k}"), f"universe.reg_turnover_usd_{k}", 0, 1e13, none=True) for k in ("min", "max"))
    if lo is not None and hi is not None and lo > hi:
        _bad("universe.reg_turnover_usd_min 이 max 보다 큽니다")

    b = cfg.get("buy")
    _keys(b, "buy", ("anchor", "pullback_atr", "vwap_prefilter_open_pct", "limit_offset_pct", "order_near_pct", "entry_window_ny", "extended_slippage_bps", "max_positions",
                     "max_positions_by_market", "max_single_weight_pct", "max_weight_by_market", "max_new_per_day_by_market", "conditions", *BUY_NEW))
    anchor = _pick(b.get("anchor"), "buy.anchor", ANCHORS)
    if anchor in DAY_ONLY and any(L != ["regular"] for L in ses.values()):
        _bad(f"{anchor} 는 정규장에서만 쓸 수 있습니다")
    offset = _num(b.get("limit_offset_pct", 1 if anchor in UPWARD else 0), "buy.limit_offset_pct", -30, 30)
    if anchor in UPWARD and offset <= 0:
        _bad(f"{anchor} 의 limit_offset_pct 는 0보다 커야 합니다 (돌파 가격에서 이만큼까지 따라 삼)")

    near = _num(b.get("order_near_pct"), "buy.order_near_pct", 0.1, 30, none=True)
    if near is not None and (anchor == "vwap" or anchor in UPWARD):
        _bad(f"order_near_pct 는 {anchor} 와 함께 쓸 수 없습니다")
    if (anchor == "regular_close") != (source == MOVERS):
        _bad("regular_close 와 market_movers 는 함께 써야 합니다")
    if source == MOVERS and (markets != ["US"] or "after" not in ses["US"]):
        _bad("market_movers 는 미국 애프터마켓을 켠 봇만 쓸 수 있습니다")
    if (anchor == DAY_OPEN) != (source == SURGE):
        _bad("kr_day_open 과 kr_prev_surge 는 함께 써야 합니다")
    if source == SURGE and markets != ["KR"]:
        _bad("kr_prev_surge 는 한국만 고른 봇이 쓸 수 있습니다")
    if source == EVENING:
        if anchor != "extended_close" or markets != ["US"] or ses["US"] != [NIGHT]:
            _bad("evening_movers 는 extended_close · 미국 주간거래와 함께 써야 합니다")
        if near is not None or b.get("entry_window_ny") is not None:
            _bad("주간거래 봇은 20:00 에 바로 주문하므로 order_near_pct · entry_window_ny 를 쓸 수 없습니다")
        if not _bool(cfg, "trade_fill_enabled"):
            _bad("주간거래는 실제 체결량만큼만 체결(trade_fill_enabled)을 켠 봇만 쓸 수 있습니다")
    c = b.get("conditions") or {}
    _keys(c, "buy.conditions", LE.CONDITIONS)
    cond = {k: _bool(c, k, name=f"buy.conditions.{k}") if w is None else _num(c.get(k), f"buy.conditions.{k}", *w, none=True) for k, w in LE.CONDITIONS.items()}

    g = cfg.get("guardrails") or {}
    _keys(g, "guardrails", ("halt_loss_cap_pct", "halt_worst_drop_pct", "halt_cap_scope", "big_loss_pause_pct", "month_mdd_stop_pct", "swap_loss_pct", "index_drop_stop_pct", "earnings_block", "disclosure_block", *GUARD_NEW))
    old = g.get("halt_loss_cap_pct") is not None and "halt_worst_drop_pct" not in g         # 이 칸이 생기기 전에 저장한 봇: 적은 값이 그대로 비중 상한이고 모든 종목에 적용됨

    x = cfg.get("exit")
    _keys(x, "exit", EXIT_KEYS + ("tp_mode", "tp_stages", "tp_retrace_pct", "tp_atr_mult", "stop_basis", "hard_stop_pct", "vwap_loss", *EXIT_NEW))
    tp = _num(x.get("take_profit_pct"), "exit.take_profit_pct", 0.1, 1000, none=True)
    stages = x.get("tp_stages") or []
    if not isinstance(stages, list) or len(stages) > 3:
        _bad("exit.tp_stages 는 최대 3단계의 목록이어야 합니다")
    done = []
    for z in stages:
        _keys(z, "exit.tp_stages", ("pct", "sell_pct", "move_stop"))
        done.append({"pct": _num(z.get("pct"), "exit.tp_stages.pct", 0.1, 1000), "sell_pct": _num(z.get("sell_pct"), "exit.tp_stages.sell_pct", 1, 100)})
        move = _pick(z.get("move_stop", "none"), "exit.tp_stages.move_stop", MOVES)
        if move != "none":                                              # 기본값은 적지 않음 (예전에 저장한 설정과 같은 모양)
            done[-1]["move_stop"] = move
    if any(q["pct"] <= p["pct"] for p, q in zip(done, done[1:])) or sum(z["sell_pct"] for z in done) > 100:
        _bad("exit.tp_stages 는 pct 가 점점 커지고 sell_pct 의 합이 100 이하여야 합니다")
    mode = x.get("tp_mode", "fixed_stages" if done else "single" if tp is not None else "none")
    mode = _pick("fixed_stages" if mode == "stages" else mode, "exit.tp_mode", TP_MODES)
    back, mult = _num(x.get("tp_retrace_pct"), "exit.tp_retrace_pct", 1, 200, none=True), _num(x.get("tp_atr_mult"), "exit.tp_atr_mult", 0.1, 20, none=True)
    if {"single": tp, "fixed_stages": done or None, "drop_retrace": back, "atr_mult": mult}.get(mode, 0) is None:
        _bad("exit.tp_mode 에 맞는 익절 값이 비어 있습니다")
    if mode == "drop_retrace" and anchor in NO_DROP:
        _bad(f"drop_retrace 는 {anchor} 와 함께 쓸 수 없습니다 (되돌릴 낙폭이 없음)")
    stop, basis, hard = _num(x.get("stop_loss_pct"), "exit.stop_loss_pct", 0.1, 90, none=True), _pick(x.get("stop_basis", "touch"), "exit.stop_basis", ("touch", "close")), \
        _num(x.get("hard_stop_pct"), "exit.hard_stop_pct", 0.1, 90, none=True)
    if basis == "close" and (stop is None or hard is None or hard <= stop):
        _bad("종가 손절은 stop_loss_pct 와 그보다 큰 hard_stop_pct(비상 손절)를 함께 적어야 합니다")
    more, buy = _exit_new(x), _buy_new(b, anchor, ses)
    fixed = "stop_mode" not in more
    if basis == "close" and not fixed:
        _bad("종가 손절(stop_basis close)은 고정 % 손절에서만 쓸 수 있습니다")
    gap, worst = buy.get("split_gap_pct"), hard if basis == "close" else stop
    if "split_buy" in buy and buy["split_buy"] != "2_pyramid" and fixed and worst is not None and gap >= worst:
        _bad("내릴 때 나눠 사는 간격(split_gap_pct)은 손절보다 작아야 합니다")
    if buy.get("split_buy") == "2_pyramid" and mode == "single" and gap >= tp:
        _bad("오를 때 나눠 사는 간격(split_gap_pct)은 익절보다 작아야 합니다")
    lost = _bool(x, "vwap_loss", name="exit.vwap_loss")
    if lost and (anchor == "vwap" or any("regular" not in L for L in ses.values())):
        _bad("exit.vwap_loss 는 정규장을 켠 봇만 쓸 수 있고 vwap 매수와 함께 쓸 수 없습니다")
    out = {
        "version": 2, "markets": markets, "sessions": ses, "overnight": False,
        "universe": {"source": source, "manual_tickers": manual, "pins": _tickers(u.get("pins", []), "universe.pins", markets, MAX_PER_BOT),
                     "max_candidates": _num(u.get("max_candidates", MAX_PER_BOT), "universe.max_candidates", 1, MAX_WATCH, whole=True),
                     "max_watch_per_bot": _num(u.get("max_watch_per_bot", MAX_PER_BOT), "universe.max_watch_per_bot", MAX_PER_BOT, MAX_WATCH, whole=True),
                     "min_avg_turnover_20d": _by_market(u, "min_avg_turnover_20d", markets, "universe", 0, 1e15),
                     "reg_change_min_pct": _num(u.get("reg_change_min_pct"), "universe.reg_change_min_pct", -100, 1000, none=True), "reg_turnover_usd_min": lo, "reg_turnover_usd_max": hi,
                     **{k: _bool(u, k, name=f"universe.{k}") for k in ("exclude_non_common_us", "exclude_half_day_after", "exclude_my_holdings")},
                     "market_na": _pick(u.get("market_na", "pass"), "universe.market_na", ("pass", "exclude")),
                     "row_missing": _pick(u.get("row_missing", "exclude"), "universe.row_missing", ("pass", "exclude")), **_universe_new(u)},
        "buy": {"anchor": anchor, "pullback_atr": _num(b.get("pullback_atr", 2.5), "buy.pullback_atr", 0.1, 20),
                "vwap_prefilter_open_pct": _num(b.get("vwap_prefilter_open_pct", 3.0), "buy.vwap_prefilter_open_pct", 0.1, 30), "limit_offset_pct": offset,
                "order_near_pct": near, "entry_window_ny": _window(b.get("entry_window_ny")),
                "extended_slippage_bps": _num(b.get("extended_slippage_bps", 40), "buy.extended_slippage_bps", 0, 500),
                "max_positions": _num(b.get("max_positions", 5), "buy.max_positions", 1, 20, whole=True), "max_positions_by_market": _by_market(b, "max_positions_by_market", markets, "buy", 0, 20, True),
                "max_single_weight_pct": _num(b.get("max_single_weight_pct", 20), "buy.max_single_weight_pct", 1, 100), "max_weight_by_market": _by_market(b, "max_weight_by_market", markets, "buy", 1, 100),
                "max_new_per_day_by_market": _by_market(b, "max_new_per_day_by_market", markets, "buy", 0, 20, True), "conditions": cond, **buy},
        "guardrails": {**{k: _num(g.get(k), f"guardrails.{k}", lo, hi, none=True) for k, lo, hi in (("halt_loss_cap_pct", 0.1, 100), ("big_loss_pause_pct", 0.1, 100), ("month_mdd_stop_pct", 0.1, 100), ("swap_loss_pct", 0.1, 90), ("index_drop_stop_pct", 0.1, 30))},
                       "halt_worst_drop_pct": _num(g.get("halt_worst_drop_pct", 100 if old else 50), "guardrails.halt_worst_drop_pct", 1, 100),
                       "halt_cap_scope": _pick(g.get("halt_cap_scope", "all" if old else SCOPES[0]), "guardrails.halt_cap_scope", SCOPES),
                       **{k: _bool(g, k, name=f"guardrails.{k}") for k in ("earnings_block", "disclosure_block")}, **_guard_new(g)},
        "exit": {"stop_loss_pct": stop, "stop_basis": basis, "hard_stop_pct": hard, "vwap_loss": lost, "tp_mode": mode, "take_profit_pct": tp, "tp_stages": done, "tp_retrace_pct": back, "tp_atr_mult": mult,
                 "trailing_activate_pct": _num(x.get("trailing_activate_pct"), "exit.trailing_activate_pct", 0, 1000, none=True),
                 "trailing_stop_pct": _num(x.get("trailing_stop_pct"), "exit.trailing_stop_pct", 0.1, 90, none=True),
                 "max_hold_days": _num(x.get("max_hold_days"), "exit.max_hold_days", 1, 250, none=True, whole=True), "force_close_eod": _bool(x, "force_close_eod", name="exit.force_close_eod"), **more},
        "trade_fill_enabled": _bool(cfg, "trade_fill_enabled"), "fill_share": _num(cfg.get("fill_share", 1), "fill_share", 0.01, 1), "dry_run": _bool(cfg, "dry_run")}
    z = out["exit"]
    if need_exit and not z["force_close_eod"] and mode == "none" and fixed and all(z.get(k) in (None, []) for k in ("stop_loss_pct", "trailing_stop_pct", "max_hold_days", "stale_hold_days", "max_hold_minutes", "rules")):
        _bad("매도 조건이 하나는 있어야 합니다")
    if z["trailing_activate_pct"] is not None and z["trailing_stop_pct"] is None:
        _bad("trailing_activate_pct 는 trailing_stop_pct 와 함께 써야 합니다")
    if anchor == "regular_close" and (z["force_close_eod"] or z["max_hold_days"] == 1):
        _bad("regular_close 는 장이 끝난 뒤에 사므로 당일 청산과 함께 쓸 수 없습니다")
    if buy.get("exec_freq") == "close_only" and (z["force_close_eod"] or z["max_hold_days"] == 1):
        _bad("exec_freq close_only 는 마감 직전에 사므로 당일 청산과 함께 쓸 수 없습니다")
    if cfg.get("owner_user_id") is not None:                            # 서버만 적음 (lab_api._own)
        out["owner_user_id"] = _num(cfg["owner_user_id"], "owner_user_id", 1, 1e12, whole=True)
    return out


def validate_strategy_config(cfg, need_exit=True):
    """설정 검사 → 빠진 값을 채운 새 설정. 어긋나면 ArenaError 400. 매도 조건은 기본값을 넣지 않음.
    need_exit=False 는 아직 다 적지 않은 설정의 미리보기에만 씀"""
    if not isinstance(cfg, dict):
        _bad("설정은 객체여야 합니다")
    v = cfg.get("version")
    if isinstance(v, bool) or v not in (1, 2):
        _bad("version 은 1 또는 2 여야 합니다")
    return _v1(cfg, need_exit) if v == 1 else _v2(cfg, need_exit)


normalize_config = validate_strategy_config


# ── 두 설정 비교 ────────────────────────────────────────────────────────
def to_v2(cfg):
    """검사를 마친 설정 → 같은 일을 하는 v2 설정"""
    if cfg["version"] == 2:
        return copy.deepcopy(cfg)
    m, w, e = cfg["market"], cfg["watchlist"], cfg["entry"]
    return _v2({"version": 2, "markets": [m], "sessions": {m: cfg["sessions"]},
                "universe": {"source": w["source"], "manual_tickers": w["manual_tickers"], "max_candidates": w["max_candidates"], "min_avg_turnover_20d": {m: w["min_avg_turnover_20d"]}},
                "buy": {**{k: e[k] for k in ("anchor", "pullback_atr", "vwap_prefilter_open_pct", "extended_slippage_bps")}, "max_positions": e["max_slots"], "max_single_weight_pct": e["slot_weight_pct"]},
                "exit": cfg["exit"], **{k: cfg[k] for k in ("trade_fill_enabled", "fill_share", "dry_run") if k in cfg}}, need_exit=False)


def full(cfg):
    """검사를 마친 설정 → 저장할 때 생략한 기본값까지 모두 채운 v2 설정. 실행기 · AI 채우기가 읽음"""
    z = to_v2(cfg)
    for k, d in NEW.items():
        z[k] = {**copy.deepcopy(d), **z[k]}
    return z


def core(cfg):
    """바뀌면 새 회차로 시작해야 하는 부분. 가상 매수 · 안전장치 · 소유자 번호는 뺌"""
    z = to_v2(cfg)
    return {k: v for k, v in z.items() if k not in ("dry_run", "guardrails", "owner_user_id")}


# ── 상한 · 실행용 설정 ──────────────────────────────────────────────────
def halt_weight(cfg):
    """거래정지 뒤 worst_drop_pct 만큼 떨어져 다시 열려도 총자산 손실이 loss_cap_pct 를 넘지 않는 종목당 비중(%) | None(꺼짐)"""
    g = to_v2(cfg)["guardrails"]
    return None if g["halt_loss_cap_pct"] is None else min(100, round(g["halt_loss_cap_pct"] / g["halt_worst_drop_pct"] * 100, 4))


def limits(cfg):
    """겹치는 상한은 모두 작은 쪽 → {positions 전체 보유 종목 수, watch 감시 종목 수, halt_weight_pct 소형주 · C등급에만 쓰는 비중 상한, by_market{시장: {positions, weight_pct, new_per_day}}}"""
    z, halt = to_v2(cfg), halt_weight(cfg)
    b, small, out = z["buy"], z["guardrails"]["halt_cap_scope"] != "all", {}
    least = lambda *v: min(x for x in v if x is not None)
    for m in z["markets"]:
        out[m] = {"positions": least(b["max_positions"], b["max_positions_by_market"][m]),
                  "weight_pct": least(b["max_single_weight_pct"], b["max_weight_by_market"][m], None if small else halt), "new_per_day": b["max_new_per_day_by_market"][m]}
    n = len(z["universe"]["manual_tickers"]) if z["universe"]["source"] == "manual" else z["universe"]["max_candidates"]
    most = z["universe"]["max_watch_per_bot"] if b["order_near_pct"] is not None or z["universe"]["source"] == EVENING else MAX_PER_BOT          # 15종목을 넘기는 것은 근접 주문 · 주간거래 봇만
    return {"positions": min(b["max_positions"], sum(x["positions"] for x in out.values())), "watch": min(n, most), "halt_weight_pct": halt if small else None, "by_market": out}


def pending(cfg):
    """설정으로 저장은 되지만 실행기가 아직 하지 못하는 것. 하나라도 있으면 새로 사지 않음"""
    z = to_v2(cfg)
    return ["장외 종가 기준 매수"] if z["buy"]["anchor"] == "extended_close" and z["universe"]["source"] != EVENING else []


def views(cfg):
    """시장마다 한 장씩 v1 모양으로 편 설정. v1 은 자기 자신 하나 (하던 일이 그대로)"""
    if cfg["version"] == 1:
        return [cfg]
    cfg = full(cfg)
    u, b, x, cap, out = cfg["universe"], cfg["buy"], cfg["exit"], limits(cfg), []
    for m in cfg["markets"]:
        out.append({"version": 2, "market": m[:2], "pool": m, "sessions": cfg["sessions"][m[:2]], "dry_run": cfg["dry_run"], "v2": cfg, "limits": cap, "pending": pending(cfg),
                    "watchlist": {"source": u["source"], "manual_tickers": u["manual_tickers"], "max_candidates": cap["watch"], "min_avg_turnover_20d": u["min_avg_turnover_20d"][m]},
                    "entry": {**{k: b[k] for k in ("anchor", "pullback_atr", "vwap_prefilter_open_pct", "extended_slippage_bps", "limit_offset_pct")}, "order_type": "LIMIT",
                              "max_slots": cap["positions"], "slot_weight_pct": cap["by_market"][m]["weight_pct"]},
                    "exit": {**{k: x[k] for k in EXIT_KEYS}, "take_profit_pct": x["take_profit_pct"] if x["tp_mode"] == "single" else None,
                             "stop_loss_pct": x["stop_loss_pct"] if x["stop_mode"] == "fixed" else None}})
    return out


def breakeven(cfg):
    """손절 · 익절만으로 본전이 되는 데 필요한 승률(%). 수수료 · 세금 포함, 여러 시장이면 가장 높은 값. 둘 중 하나가 없으면 None"""
    z = to_v2(cfg)
    x, L = z["exit"], z["exit"]["tp_stages"]
    up = x["take_profit_pct"] if x["tp_mode"] == "single" else sum(s["pct"] * s["sell_pct"] for s in L) / sum(s["sell_pct"] for s in L) if x["tp_mode"] == "fixed_stages" else None
    if up is None or x["stop_loss_pct"] is None or "stop_mode" in x and x["stop_mode"] != "fixed":
        return None
    cost = max(float(EX.FEE[m[:2]]["buy"] + EX.FEE[m[:2]]["sell"] + (EX.KR_SELL_TAX if m == "KR" else 0)) * 100 for m in z["markets"])
    return round((x["stop_loss_pct"] + cost) / (x["stop_loss_pct"] + up) * 100, 1)
