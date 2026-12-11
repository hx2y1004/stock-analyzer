"""AI 봇 매매 Phase 1 — 실행 방어 · 리스크 제어 (네트워크 · 새 스레드 없음, 순수 계산 + 이미 있는 캐시만).

1) 시가 갭 가드 (bot_engine._try_fill): 다음 장 시가 체결 직전, 기준가 대비 갭상승이
     · 봇 성향별 절대 상한(entry_guard.max_gap_pct) 초과, 또는
     · 신호 기대수익((목표가 − 기준가) ÷ 기준가)의 35%(entry_guard.gap_upside_ratio) 이상을 갭으로 이미 소진
   이면 매수 기각 → ai_signals.status = SKIPPED_GAP. 기준가 = 신호 종가(price_at_signal), 국내는 krx_ref 캐시의
   KRX 공식 전일 종가가 있으면 그것(장중 체결 시, 네트워크 호출 없이 캐시만).
2) 최소 거래대금 (bot_engine.run_market 정량 1차 전): 최근 20거래일 평균 거래대금(종가 × 거래량)이
   국내 30억 원 · 미국 $5M 미만이면 후보 제외 (환경변수 BOT_MIN_TURNOVER_KR / BOT_MIN_TURNOVER_US).
3) 포트폴리오 리스크 (bot_trader._sync 매수 직전, 순서대로): ① 최대 보유 종목 수(risk.max_positions 기존값 존중)
   ② 같은 섹터(data/sector_universe.json) 평가액 + 신규 매수액 > 총자산 30%(risk.max_sector_weight) 이면 차단
   ③ 국면(market_breadth 추세 + 홈 시황 매크로 국면 캐시)이 방어/위험이면 매수 후 현금 비중 최소 버퍼 미만 차단.
   위반하면 bot_positions 에 SKIPPED + skip_reason '[리스크] …' (기존 스킵 관례 그대로).
"""
from __future__ import annotations

import json
import math
import os
import threading

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # 프로젝트 루트

# ── 1) 시가 갭 가드 ──────────────────────────────────────────────────────────────
GAP_DEFAULTS = {"aggressive_momentum": 0.06, "balanced_swing": 0.04, "conservative_value": 0.03, "baseline_quant": 0.04,
                "trend_long": 0.06}
GAP_UPSIDE_RATIO = 0.35
KRX_REF_SANITY = 0.30            # KRX 전일 종가가 신호 종가와 ±30% 넘게 다르면(분할 등) 신호 종가를 쓴다


def entry_guard(strategy_key, params):
    """→ {"max_gap_pct", "gap_upside_ratio"} (DB 파라미터 우선, 없으면 성향별 기본값)."""
    g = (params or {}).get("entry_guard") or {}
    return {"max_gap_pct": float(g.get("max_gap_pct", GAP_DEFAULTS.get(strategy_key, 0.04))),
            "gap_upside_ratio": float(g.get("gap_upside_ratio", GAP_UPSIDE_RATIO))}


def pick_ref(signal_close, krx_prev=None):
    """갭 기준가: 국내 KRX 공식 전일 종가(있고 신호 종가와 ±30% 안) → 없으면 신호 종가. 둘 다 없으면 None."""
    sc = signal_close if (signal_close and signal_close > 0) else None
    if krx_prev and krx_prev > 0 and (sc is None or abs(krx_prev / sc - 1) <= KRX_REF_SANITY):
        return float(krx_prev), "KRX 전일 종가"
    return (float(sc), "신호 종가") if sc else (None, None)


def gap_check(exec_price, ref_price, target_price, guard):
    """→ (ok, reason | None, info). ref 가 없거나 0 이하면 판단하지 않고 통과(ok=True, info['skipped_guard']=True)."""
    if not ref_price or ref_price <= 0 or not exec_price or exec_price <= 0:
        return True, None, {"skipped_guard": True}
    gap = (exec_price - ref_price) / ref_price
    upside = ((target_price - ref_price) / ref_price) if target_price else None
    info = {"gap_pct": round(gap * 100, 2), "max_gap_pct": round(guard["max_gap_pct"] * 100, 2),
            "upside_pct": round(upside * 100, 2) if upside is not None else None}
    if gap > guard["max_gap_pct"] + 1e-12:
        return False, f"갭 가드: 시가 갭 {gap * 100:+.2f}% > 상한 {guard['max_gap_pct'] * 100:.1f}%", info
    if upside is not None and upside > 0 and gap > upside * guard["gap_upside_ratio"] + 1e-12:
        return False, (f"갭 가드: 시가 갭 {gap * 100:+.2f}%가 기대수익 {upside * 100:.1f}%의 "
                       f"{guard['gap_upside_ratio'] * 100:.0f}% 이상 소진"), info
    return True, None, info


# ── ⚡ 장중 돌파 전용 추격 가드 (정규 시가 갭 가드와 별개) ────────────────────────────────
INTRADAY_MAX_ABOVE_PIVOT = 0.05    # 돌파 기준가 대비 +5.0% 넘게 이미 오른 뒤엔 즉시 추격 안 함 (→ bot_intraday 눌림목 감시)
INTRADAY_MAX_DAY_GAIN = 0.12       # 전일 종가 대비 +12% 넘는 당일 급등은 과열로 즉시 진입 보류 (→ 눌림목 감시)


def intraday_guard(params):
    """→ {"max_above_pivot", "max_day_gain"} (DB entry_guard.intraday_max_above_pivot · intraday_max_day_gain 우선)."""
    g = (params or {}).get("entry_guard") or {}
    return {"max_above_pivot": float(g.get("intraday_max_above_pivot", INTRADAY_MAX_ABOVE_PIVOT)),
            "max_day_gain": float(g.get("intraday_max_day_gain", INTRADAY_MAX_DAY_GAIN))}


def intraday_gap_check(exec_price, pivot, ref_price, max_above_pivot=INTRADAY_MAX_ABOVE_PIVOT, max_day_gain=INTRADAY_MAX_DAY_GAIN):
    """장중 돌파 추격 가드 → (ok, reason | None, info).
    ① 돌파 기준가 대비 추격 폭 > max_above_pivot(+5.0%) → 보류 ② 전일 종가 대비 당일 상승 > max_day_gain(+12%) → 과열 보류.
    정규 시가 갭 가드의 '기대수익 35% 소진' 룰은 쓰지 않는다 (돌파 당일은 전일 대비 갭이 원래 크다)."""
    info = {"pivot_gap_pct": None, "max_above_pivot_pct": round(max_above_pivot * 100, 2),
            "gap_pct": None, "max_day_gain_pct": round(max_day_gain * 100, 2), "kind": "intraday"}
    if not exec_price or exec_price <= 0:
        return True, None, dict(info, skipped_guard=True)
    if pivot and pivot > 0:
        pg = (exec_price - pivot) / pivot
        info["pivot_gap_pct"] = round(pg * 100, 2)
        if pg > max_above_pivot + 1e-12:
            return False, f"갭 가드: 돌파선 대비 {pg * 100:+.2f}% > 상한 {max_above_pivot * 100:.1f}%", info
    if ref_price and ref_price > 0:
        dg = (exec_price - ref_price) / ref_price
        info["gap_pct"] = round(dg * 100, 2)
        if dg > max_day_gain + 1e-12:
            return False, f"갭 가드: 전일 대비 {dg * 100:+.2f}% > 상한 {max_day_gain * 100:.1f}%", info
    return True, None, info


# ── 실적 발표일 블랙아웃 (Phase 2) ───────────────────────────────────────────────────
EARN_BEFORE, EARN_AFTER = 3, 1           # D-3 ~ D+1 신규 매수 보류


def earnings_blackout(dates, as_of, before=EARN_BEFORE, after=EARN_AFTER):
    """dates: 실적 발표일 후보('YYYY-MM-DD' · date, None 섞여도 됨). as_of 기준 D-3 ~ D+1 안에 하나라도 있으면
    → 'D-2' · 'D-DAY' · 'D+1' 라벨, 없으면 None. 날짜를 읽지 못하면 건너뜀."""
    from datetime import date as _date
    best = None
    for v in dates or []:
        if not v:
            continue
        try:
            d = v if isinstance(v, _date) else _date.fromisoformat(str(v)[:10])
        except ValueError:
            continue
        k = (d - as_of).days
        if -after <= k <= before and (best is None or abs(k) < abs(best)):
            best = k
    if best is None:
        return None
    return "D-DAY" if best == 0 else (f"D-{best}" if best > 0 else f"D+{-best}")


# ── 2) 최소 거래대금 ─────────────────────────────────────────────────────────────
TURNOVER_DAYS = 20
MIN_TURNOVER_DEFAULT = {"KR": 3_000_000_000, "US": 5_000_000}


def min_turnover(market):
    env = os.environ.get(f"BOT_MIN_TURNOVER_{market}", "").strip()
    try:
        return float(env) if env else float(MIN_TURNOVER_DEFAULT[market])
    except (ValueError, KeyError):
        return float(MIN_TURNOVER_DEFAULT.get(market, 0))


def avg_turnover(df, n=TURNOVER_DAYS):
    """최근 n거래일 평균 거래대금(종가 × 거래량). n일 미만이면 있는 구간 평균. 결측·0 은 빼고, 남는 게 없으면 None."""
    try:
        tail = df.tail(n)
        vals = (tail["Close"].astype(float) * tail["Volume"].astype(float)).tolist()
    except Exception:
        return None
    vals = [v for v in vals if v is not None and math.isfinite(v) and v > 0]
    return sum(vals) / len(vals) if vals else None


def liquidity_ok(df, market):
    """→ (ok, 평균 거래대금 | None, 기준)."""
    t, floor = avg_turnover(df), min_turnover(market)
    return (t is not None and t >= floor), t, floor


# ── 3) 포트폴리오 리스크 ─────────────────────────────────────────────────────────
POS_DEFAULTS = {"aggressive_momentum": 8, "balanced_swing": 10, "conservative_value": 12, "baseline_quant": 10,
                "trend_long": 6}
SECTOR_MAX = 0.30
# v2 PR 3: 공격형(AI) · 코어-위성은 국면 현금 버퍼 없음 (B4 쌍은 기준선과 같은 규칙 · 회전형은 120일선 국면으로 대신)
CASH_BUFFER_DEFAULTS = {"conservative_value": {"defensive": 0.40, "danger": 0.50}}
CONTROL_KEYS = ("baseline_quant",)     # 기준선 정량(대조군)은 매크로 연동 없음 — 현금 버퍼도 적용하지 않음
UNMAPPED_SECTORS = ("etc",)           # '지주·기타' 는 업종이 섞여 있어 섹터 비중 계산에서 뺀다
# market_breadth.analyze() state → 국면 단계
BREADTH_LEVEL = {"weak": "danger",                                   # 약세 동조 (지수↓ · A/D↓)
                 "weakening": "defensive", "bearish_divergence": "defensive"}   # 시장 폭 약화 · 고점 다이버전스
MACRO_DANGER_SCORE = -5                                              # analysis/macro 국면 점수 ≤ -5 = 극단적 경계
_LEVEL_RANK = {"normal": 0, "defensive": 1, "danger": 2}

_SECTORS = {"map": None}
_SLOCK = threading.Lock()


def max_positions(strategy_key, risk):
    v = (risk or {}).get("max_positions")
    return int(v) if v else POS_DEFAULTS.get(strategy_key, 10)


def sector_of(ticker):
    """sector_universe.json(1회 캐시) → '시장:섹터' | None (없거나 '기타')."""
    if _SECTORS["map"] is None:
        with _SLOCK:
            if _SECTORS["map"] is None:
                m = {}
                try:
                    with open(os.path.join(HERE, "data", "sector_universe.json"), encoding="utf-8") as f:
                        u = json.load(f)
                    for mk in ("KR", "US"):
                        for t, v in (u.get(mk) or {}).items():
                            s = (v or {}).get("sector")
                            if s and s not in UNMAPPED_SECTORS:
                                m[t.upper()] = f"{mk}:{s}"
                except Exception:
                    m = {}
                _SECTORS["map"] = m
    return _SECTORS["map"].get((ticker or "").upper())


def regime_level(breadth_state=None, macro_regime=None):
    """→ ("normal" | "defensive" | "danger", 근거 문자열). 자료 없으면 normal (안전 통과)."""
    lv, why = "normal", []
    b = BREADTH_LEVEL.get(breadth_state or "")
    if b:
        lv = b
        why.append(f"시장 폭 {breadth_state}")
    m = macro_regime or {}
    if m.get("regime") == "risk_off":
        ml = "danger" if (m.get("score") is not None and m["score"] <= MACRO_DANGER_SCORE) else "defensive"
        if _LEVEL_RANK[ml] > _LEVEL_RANK[lv]:
            lv = ml
        why.append(f"매크로 {m.get('label') or 'Risk-Off'}({m.get('score')})")
    return lv, " · ".join(why)


BULL_CASH_RELIEF = 0.10      # 강세장 완화(market_regime.bull_override): 방어 국면 현금 버퍼 10%p 완화 (공격 20→10 · 균형 30→20 · 안정 40→30)


DEFENSIVE_BUFFER_EXEMPT = ("aggressive_momentum",)   # 방어(defensive) 단계 현금 버퍼 미적용 봇


def cash_buffer(strategy_key, params, level, bull=False):
    """국면 단계 → 최소 현금 비중 | None. 대조군 · normal 은 None. bull=True 면 방어(defensive) 버퍼만 10%p 낮춘다(위험 단계는 그대로)."""
    if level == "normal" or strategy_key in CONTROL_KEYS:
        return None
    if level == "defensive" and strategy_key in DEFENSIVE_BUFFER_EXEMPT:
        return None                                   # 공격형: 일반 경계 국면엔 현금 버퍼 없음 (위험 단계 50% 는 그대로)
    cb = ((params or {}).get("macro") or {}).get("cash_buffer") or CASH_BUFFER_DEFAULTS.get(strategy_key)
    if not cb:
        return None
    v = cb.get(level)
    if v is None:
        return None
    v = float(v)
    if bull and level == "defensive":
        v = max(0.0, round(v - BULL_CASH_RELIEF, 4))
    return v


def portfolio_check(strategy_key, params, *, open_count, total, cash, new_amount, ticker, holdings, level="normal", fee=0.0, bull=False):
    """매수 직전 3단계 가드. holdings: [(ticker, 평가액 원화)]. → (ok, reason | None, info)."""
    risk = (params or {}).get("risk") or {}
    mp = max_positions(strategy_key, risk)
    if open_count >= mp:
        return False, f"[리스크] 최대 보유 {mp}종목 도달", {"max_positions": mp}
    if total and total > 0:
        sec = sector_of(ticker)
        if sec:
            lim = float(risk.get("max_sector_weight", SECTOR_MAX))
            same = sum(v for t, v in holdings if sector_of(t) == sec)
            w = (same + new_amount) / total
            if w > lim + 1e-9:
                return False, f"[리스크] 섹터 {sec.split(':', 1)[1]} 비중 {w * 100:.0f}% > {lim * 100:.0f}%", {"sector": sec, "weight": round(w, 4)}
        mmw = risk.get("max_market_weight")          # PR 1: 시장별 비중 상한 (이 키가 있는 전략만 — 공격형 · 기준선)
        if mmw is not None:
            mk = market_of_ticker(ticker)
            w = (sum(v for t, v in holdings if market_of_ticker(t) == mk) + new_amount) / total
            if w > float(mmw) + 1e-9:
                return False, f"[리스크] {'한국' if mk == 'KR' else '미국'} 시장 비중 {w * 100:.0f}% > {float(mmw) * 100:.0f}%", {"market": mk, "weight": round(w, 4)}
        buf = cash_buffer(strategy_key, params, level, bull=bull)
        if buf is not None:
            left = (cash - new_amount * (1 + fee)) / total
            if left < buf - 1e-9:
                return False, f"[리스크] {level} 국면 현금 버퍼: 매수 후 현금 {left * 100:.0f}% < {buf * 100:.0f}%", {"cash_after": round(left, 4), "buffer": buf}
    return True, None, {}


# ── 시세 데이터 신선도 가드 (순수 계산 · market_hours 만) ──────────────────────────────
STALE_DAILY_LAG = 2               # 일봉 마지막 봉이 기대 거래일보다 2거래일 이상 뒤처지면 오래된 시세
STALE_LIVE_MIN = 35               # 장중 실시간 값이 35분 넘게 갱신 안 됨(섹터맵 15분 갱신 2회 이상 중단)
STALE_HALT_RATIO = 0.5            # 배치 종목 절반 이상이 오래된 시세면 외부 시세 장애 → 그날 신규 매수 중단


def _mkt_now(market, now=None):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    tz = ZoneInfo("Asia/Seoul" if market == "KR" else "America/New_York")
    if now is None:
        return datetime.now(tz)
    return now.astimezone(tz) if now.tzinfo else now.replace(tzinfo=tz)


def expected_trading_day(market, now=None):
    """지금 시점에 이미 정규장이 끝났어야 할 가장 최근 거래일 (오늘 마감 뒤면 오늘). 10일 안에 없으면 None."""
    from datetime import timedelta
    import market.market_hours as market_hours
    n = _mkt_now(market, now)
    d = n.date()
    w = market_hours.session_window(market, d)
    if w and (n.hour, n.minute) >= tuple(w[1]):
        return d
    for _ in range(10):
        d -= timedelta(days=1)
        if market_hours.session_window(market, d):
            return d
    return None


def trading_days_after(a, b, market):
    """a 다음 날부터 b 까지(b 포함) 거래일 수 (주말 · 공휴일 제외, market_hours 기준). a ≥ b 면 0."""
    from datetime import timedelta
    import market.market_hours as market_hours
    if a is None or b is None or a >= b:
        return 0
    n, d = 0, a
    while d < b and n < 400:
        d += timedelta(days=1)
        if market_hours.session_window(market, d):
            n += 1
    return n


def is_stale_daily(bar_date, expected_date, market, max_lag_days=STALE_DAILY_LAG):
    """일봉 마지막 봉 날짜가 기대 거래일보다 max_lag_days 거래일 이상 뒤처졌으면 True. 날짜를 모르면 False(판정 보류)."""
    if bar_date is None or expected_date is None:
        return False
    if hasattr(bar_date, "date") and not isinstance(bar_date, type(expected_date)):
        bar_date = bar_date.date()
    return trading_days_after(bar_date, expected_date, market) >= max_lag_days


def is_stale_live(live_at_utc, now_utc=None, max_minutes=STALE_LIVE_MIN):
    """장중 실시간 값 시각(UTC, naive 또는 aware)이 max_minutes 넘게 지났으면 True. 값이 없으면 True."""
    from datetime import datetime, timezone
    if live_at_utc is None:
        return True
    now_utc = now_utc or datetime.now(timezone.utc)
    a = live_at_utc if live_at_utc.tzinfo else live_at_utc.replace(tzinfo=timezone.utc)
    b = now_utc if now_utc.tzinfo else now_utc.replace(tzinfo=timezone.utc)
    return (b - a).total_seconds() > max_minutes * 60


# ── 계좌 MDD 킬 스위치 (판정만 — 잠금 저장 · 알림은 bot_trader) ──────────────────────────
KILL_KEYS = ("aggressive_momentum", "balanced_swing", "conservative_value", "trend_long",
             "intraday_scalp", "baseline_quant", "regime_longshort")   # PR 2: 섹터 롱숏 (AI)
# 초단기 모멘텀은 v2 PR 2, 기준선 정량은 v2 PR 3 부터 같은 누적 MDD -15% (공격형 (AI) 과 리스크 조건을 같게 — AI 효과만 비교)
KILL_DEFAULT_PCT = -15.0


def kill_threshold(params):
    """전략 params 의 risk.mdd_kill_pct (없으면 -15.0). 양수로 적어도 음수로 맞춘다."""
    try:
        v = ((params or {}).get("risk") or {}).get("mdd_kill_pct")
        return -abs(float(v)) if v is not None else KILL_DEFAULT_PCT
    except (TypeError, ValueError):
        return KILL_DEFAULT_PCT


def drawdown_pct(cur, peak):
    """고점 대비 낙폭 % (cur / peak - 1). 값이 없으면 None."""
    try:
        return round((float(cur) / float(peak) - 1) * 100, 2) if cur is not None and peak else None
    except (TypeError, ValueError, ZeroDivisionError):
        return None


KILL_WARN_PCT = -10.0             # PR 1 무상태 단계: 낙폭 -10% 이하 WARN(신규 0.5x) · 임계(-15%) 잠금 STOPPED


def kill_stage(dd_pct, blocked=False):
    """"NORMAL" | "WARN" | "STOPPED" — 저장 상태 없이 낙폭과 잠금 여부로만 판정."""
    if blocked:
        return "STOPPED"
    try:
        return "WARN" if dd_pct is not None and float(dd_pct) <= KILL_WARN_PCT else "NORMAL"
    except (TypeError, ValueError):
        return "NORMAL"


def market_of_ticker(t):
    return "KR" if (t or "").upper().endswith((".KS", ".KQ")) else "US"


def kill_triggered(strategy_key, dd_pct, threshold):
    """킬 스위치 발동 여부: 대상 봇이고 낙폭이 임계치 이하."""
    return strategy_key in KILL_KEYS and dd_pct is not None and dd_pct <= threshold
