"""AI 매매 신호 봇 엔진 — Step 1: 신호 생성 파이프라인.

흐름 (시장별, 장 마감 후 하루 1회):
  1) 대상 종목 일봉을 묶음으로 내려받고 지표 계산
  2) 기존 신호 사후 추적: PENDING → 다음 장 시가로 체결(B 방식) 또는 취소, ACTIVE → 익절·손절·트레일링·시간·추세·AI 악재 청산
  3) 공통 금지 필터(저유동성 · 실적 D-3 · 같은 봇·종목 24시간 쿨다운)
  4) 봇별 1차 정량 필터 → 후보 종목
  5) 후보만 펀더멘탈(4팩터 점수·DCF·애널리스트 목표가) 조회
  6) AI 평가: 종목당 하루 1회만 호출해 모든 봇이 공유 (하루 예산 안에서, 보유 종목 우선)
  7) 봇별 최종 판정 → 손절·목표가 → 손익비 미달이면 기각 → 하루 신규·최대 보유 제한 → 신호 저장

app.py 와 순환 import 를 피하려고 필요한 함수는 init(deps) 로 넘겨받는다.
"""
from __future__ import annotations

import json
import math
import os
import threading
import time
from datetime import datetime, timedelta, date

import numpy as np
import pandas as pd

import market.market_hours as market_hours
import market.market_regime as market_regime

import bots.bot_risk as bot_risk
import bots.bot_regime_ls as bot_regime_ls

D = {}                      # app.py 가 넘겨주는 의존성 (app, db, 모델, 헬퍼 함수)
_RUN_LOCK = threading.Lock()

# ── 측정 인프라 (PR 1): 전략 버전 태그 ─────────────────────────────────────────────
# 새 AiSignal evidence_json 에 strategy_version · strategy_version_num 을 남긴다. 버전 비교는 항상 정수
# (int(ev.get("strategy_version_num") or 0) >= 229). 버전이 없거나 229 미만인 예전 신호는 손익 · 수수료를 소급 변경하지 않는다.
STRATEGY_VERSION = "v2.3"           # PR 3: 규칙 동결 확정 (수수료 분리 기준은 FEE_SPLIT_MIN_VERSION 229 그대로)
STRATEGY_VERSION_NUM = 230
FREEZE_START_DATE = "2026-12-12"    # v2.3 규칙 동결(90일 측정) 시작일 — 이 날부터 전략 규칙 · 파라미터를 바꾸지 않는다
FEE_SPLIT_MIN_VERSION = 229     # 이 버전부터 매수 · 매도 수수료를 따로 적용

# ── 기본 전략 (DB 에 없을 때만 넣는다. 이후 튜닝은 DB 의 params_json 으로) ──────────────
# v2 PR 3 (sa-v191): 4개 봇을 백테스트 검증 전략으로 교체. key 는 그대로, name · kind · use_ai · params 만 바뀐다.
#   B4 공격형 모멘텀(AI) / 기준선 정량 — 같은 정량 규칙(20일 고가 돌파 + RS 상위 15%), AI 검증 유무만 다른 대조 쌍
#   B2 중장기 주도주 — RS 순위 Top 6 회전 (지수 120일선 국면), B5 코어-위성 안정형 — 지수 ETF 50% + RS Top 4 위성 50%
B4_PARAMS = {
    "horizon_days": 20,
    # sa-v210 B3 변형: 한국 · 미국 분리
    #   미국(b4_breakout): S&P 500 > 120일선 + 종가 > 직전 20거래일 고가 + RS(0.6×60일 + 0.4×20일) 상위 15%
    #   한국(kr_short_rs): KOSPI > 120일선 + 단기 RS(0.6×20일 + 0.4×5일, 20일 평균 거래대금 100억↑) 6위 안
    "entry": {"regime_ma": 120, "breakout_days": 20, "rs_pct_max": 15.0,
              "kr_short_rs": {"ret_long_days": 20, "ret_short_days": 5, "w_long": 0.6, "w_short": 0.4,
                              "min_turnover_krw": 10_000_000_000, "rs_rank_max": 6}},
    "ai_conf_min": 75,
    "entry_guard": {"max_gap_pct": 0.06, "gap_upside_ratio": 0.35},      # 목표가가 없어 갭 6% 상한만 쓰인다 (두 봇 동일)
    # 청산 — 미국: 초기 손절 -7%(장중 5분) · +15% 뒤 고점 -10% 트레일링 · 종가 < 20일선 · 지수 120일선 이탈
    #        한국: 장중 손절 없음 · 종가 기준 단기 RS 20위 밖 · KOSPI 120일선 이탈
    "exit": {"mode": "b4", "stop_pct": 7.0, "trail_trigger_pct": 15.0, "trail_pct": 10.0,
             "kr_rs_exit_rank": 20, "regime_exit": True, "rr_min": 0},
    "risk": {"max_weight": 0.10, "max_positions": 10, "market_max_positions": {"KR": 5, "US": 5},
             "max_new_per_day": 3, "market_max_new": {"KR": 3, "US": 3}, "max_sector_weight": 0.35, "mdd_kill_pct": -15.0,
             "max_market_weight": 0.50},      # PR 1: 시장(KR · US)별 보유 합계 ≤ 총자산 50% (공격형 · 기준선만)
    "fee_pct": 0.15,
}
B3_KEYS = ("aggressive_momentum", "baseline_quant")
DEFAULT_STRATEGIES = [
    {
        "key": "aggressive_momentum", "name": "공격형 모멘텀 (AI)", "emoji": "🔥", "kind": "b4", "use_ai": True,
        "params": B4_PARAMS,
    },
    {
        # PR 2 (2026-12): 섹터 롱숏 (AI) — 코어-위성 안정형 자리 대체. 지수 레짐(BULL · BEAR · NEUTRAL)에 따라
        # 섹터 ETF 롱 / 인버스 ETF 숏 레그를 고정 ETF 유니버스로만 매매 (bots/bot_regime_ls.py, 장 마감 배치).
        # 인버스만 ATR 손절 · +4% 뒤 고점 -3% 트레일링 (롱 레그는 stop_price None → 장중 판정 없음), 목표가 없음.
        "key": "regime_longshort", "name": "섹터 롱숏 (AI)", "emoji": "🔄", "kind": "regime_ls", "use_ai": True,
        "params": {
            "horizon_days": 20,
            "exit": {"mode": "regime_ls", "trail_trigger_pct": 4.0, "trail_pct": 3.0, "rr_min": 0},
            "risk": {"max_positions": 4, "market_max_positions": {"KR": 2, "US": 2}, "max_new_per_day": 4,
                     "max_sector_weight": 1.0, "mdd_kill_pct": -15.0},
            "fee_pct": 0.15,          # 실제 비용은 신호 evidence 수수료 분리 (한국 ETF 0.115/0.115 · 미국 0.20/0.20)
        },
    },
    {
        # 3번째 봇 (2026-12-07 안정형 가치 대체 → v2 PR 2 에서 A5+A1 로 교체): ⚡ 초단기 모멘텀 — 순수 정량 · LLM 0 · 오버나잇 허용.
        # 진입 · 청산은 bots/bot_scalp.py (정규장 1분 루프). A1 오전 갭 +3% · 15분 ORB 돌파 / A5 오후 20일선 위 · 당일 고점 재돌파,
        # 4종목 × 25% 슬롯 · 초기 손절 -3% · +3% 뒤 고점 -3% 트레일링 · 최대 5거래일. 킬 스위치는 다른 봇과 같은 누적 MDD -15%.
        # 장 마감 배치 · 5분 장중 체크 · 추적(track_signals)에는 들어가지 않는다 (load_strategies 가 kind 'scalp' 를 뺀다)
        "key": "intraday_scalp", "name": "초단기 모멘텀", "emoji": "⚡", "kind": "scalp", "use_ai": False,
        "params": {
            "horizon_days": 5,
            "entry": {"tracks": ["A1_GAP_ORB", "A5_HOD_REBREAK"], "a1_gap_min_pct": 3.0, "orb_minutes": 15,
                      "afternoon_after_min": 180, "a5_ma20": True},
            "exit": {"stop_pct": 3.0, "trail_trigger_pct": 3.0, "trail_pct": 3.0, "max_hold_days": 5, "rr_min": 0},
            "risk": {"max_weight": 0.125, "max_positions": 4, "max_sector_weight": 0.50, "mdd_kill_pct": -15.0},   # 시장별 4 × 12.5%
            "fee_pct": 0.15,          # 실제 비용은 신호 evidence fee_pct (왕복 국내 0.30% · 미국 0.20% 의 절반씩)
        },
    },
    {
        # B2 중장기 주도주: 지수 120일선 위일 때 RS 시장 순위 6위 안 종목으로 빈 슬롯을 채우고, 15위 밖 · 120일선 이탈이면 청산
        "key": "trend_long", "name": "중장기 주도주", "emoji": "📈", "kind": "leader", "use_ai": False,
        "params": {
            "horizon_days": 60,
            "entry": {"rs_rank_max": 6, "regime_ma": 120},
            "exit": {"mode": "rs", "rs_exit_rank": 15, "regime_exit": True, "rr_min": 0},
            "risk": {"max_weight": 0.17, "max_positions": 6, "market_max_positions": {"KR": 3, "US": 3},
                     "max_new_per_day": 6, "max_sector_weight": 1.0, "mdd_kill_pct": -15.0},
            "fee_pct": 0.15,
        },
    },
    {
        # 공격형 모멘텀 (AI) 와 100% 같은 B4 정량 규칙, AI 검증만 생략한 대조군
        "key": "baseline_quant", "name": "기준선 정량", "emoji": "📊", "kind": "b4", "use_ai": False,
        "params": None,     # → aggressive_momentum 파라미터를 그대로 복사
    },
]
V2_KINDS = ("b4", "leader", "core", "regime_ls")   # v2 PR 3 전략 (매크로 · 주도 섹터 · 추세 3상태 보정 없음)
ROTATION_KINDS = ("leader", "core")          # RS 순위 회전형 (장 마감 배치에서 별도 처리, 손절 · 익절 없음)
V2_RESET_FLAG = "bot_v2_reset_pr3_4bots"
V2_RESET_KEYS = ("trend_long", "balanced_swing", "aggressive_momentum", "baseline_quant")


def strategy_params(key):
    """DEFAULT_STRATEGIES 기준 params (기준선 정량 = 공격형 복사)."""
    by = {s["key"]: s for s in DEFAULT_STRATEGIES + RETIRED_STRATEGIES}
    s = by.get(key)
    if not s:
        return None
    return json.loads(json.dumps(s["params"] or by["aggressive_momentum"]["params"]))


# 은퇴한 전략 (2026-12-07 장중 단타로 교체): DB 행이 남아 있어도 신규 진입 · 화면 목록에서 빠진다.
# 남은 진행 중 신호는 기존 규칙으로 추적 · 청산되도록 load_strategies(include_retired=True) 로만 불러온다.
RETIRED_KEYS = ("conservative_value", "balanced_swing")     # PR 2: 코어-위성 안정형 은퇴 (남은 보유는 기존 RS · 120일선 규칙으로 청산)
RETIRED_STRATEGIES = [
    {
        # (PR 2 은퇴, 섹터 롱숏 (AI) 로 대체) B5 코어-위성: 시장마다 코어 지수 ETF 25%(QQQ · KODEX 200) + 위성 RS 상위 4위 안 종목 2개 × 12.5% (시장별 3슬롯)
        "key": "balanced_swing", "name": "코어-위성 안정형", "emoji": "⚖️", "kind": "core", "use_ai": False,
        "params": {
            "horizon_days": 60,
            "entry": {"rs_rank_max": 4, "regime_ma": 120, "core": {"KR": "069500.KS", "US": "QQQ"},
                      "core_name": {"KR": "KODEX 200", "US": "Invesco QQQ"}, "core_weight": 0.25, "sat_weight": 0.125},
            # 청산: 위성은 RS 15위 밖 또는 지수 120일선 이탈, 코어는 지수 120일선 이탈 (장 마감 종가, 손절 · 익절 없음)
            "exit": {"mode": "rs", "rs_exit_rank": 15, "regime_exit": True, "rr_min": 0},
            "risk": {"max_weight": 0.125, "max_positions": 6, "market_max_positions": {"KR": 3, "US": 3},
                     "max_new_per_day": 6, "max_sector_weight": 1.0, "mdd_kill_pct": -15.0},
            "fee_pct": 0.15,
        },
    },
    {
        "key": "conservative_value", "name": "안정형 가치", "emoji": "🛡️", "kind": "value", "use_ai": True,
        "params": {
            "horizon_days": 60,
            "fund_min": 80, "upside_min_pct": 15.0, "bb_max": 30, "vix_max": 30,
            "ai_conf_min": 80,
            "macro": {"risk_off_ai_context": True,                           # VIX 30 보류 유지 + AI 검증에 Risk-Off 컨텍스트로 보수적 판단
                      "cash_buffer": {"defensive": 0.40, "danger": 0.50}},
            "entry_guard": {"max_gap_pct": 0.03, "gap_upside_ratio": 0.35},
            "exit": {"stop_pct": 10.0, "target_pct_min": 15.0, "target_pct_max": 25.0, "rr_min": 1.5,
                     "time_stop_days": 60},
            "risk": {"max_weight": 0.10, "max_positions": 10, "max_new_per_day": 2, "daily_loss_limit_pct": 2.0,
                     "max_sector_weight": 0.30},
            "fee_pct": 0.15,
        },
    },
]
SCALP_KIND = "scalp"
STRATEGY_ORDER = [s["key"] for s in DEFAULT_STRATEGIES]


def strategy_order(key):
    """화면 정렬: DEFAULT_STRATEGIES 순서 (새로 추가된 행도 3번째 자리 유지), 모르는 키는 뒤로."""
    return STRATEGY_ORDER.index(key) if key in STRATEGY_ORDER else len(STRATEGY_ORDER)


COMMON = {"vol_ratio_floor": 0.3, "earnings_block_days": 3, "cooldown_hours": 24,
          "max_fund_candidates": 40}
# 순수 정량 대조군: 매크로 국면 · 한국 실적일(8단계) 연동을 적용하지 않아 효과를 비교할 수 있게 둔다
CONTROL_KEYS = ("baseline_quant",)

FINAL_STATUSES = ("TARGET_HIT", "STOP_LOSS", "TRAILING_STOP", "TIME_STOP", "TREND_EXIT", "AI_RISK_EXIT", "MA20_EXIT",
                  "LOW20_EXIT", "EOD_CLOSE", "RS_EXIT", "REGIME_EXIT")
# EOD_CLOSE: 장중 단타 마감 청산(예전 기록) · RS_EXIT: RS 순위 15위 밖 · REGIME_EXIT: 지수 120일선 이탈 (v2 PR 3 회전형)
# 균형형 20일선 추세 청산 전용 키 — 기준선 정량(대조군)은 균형형 파라미터를 복사하므로 여기서 빼서 기존 청산을 그대로 둔다
MA20_EXIT_KEYS = ("mode", "ma20_stop_pct", "ma20_max_days")


# 추세 3상태(trend_setups.trend_state) 선택적 연동 — AI 봇 3종만. 중장기 추세 · 기준선 정량(대조군)은 표에 없어 영향 없음.
# block_down: 하락 임박 신규 차단 · bonus: 상승 임박 또는 상승 지속 초입(uptrend_days 이하) 우선순위 가산 (신뢰도 · 정량 점수는 불변)
# v2 PR 3: 공격형 · 균형형이 v2 전략(B4 · B5)으로 바뀌어 표에서 뺐다 — B4 쌍(AI · 기준선)은 같은 규칙이어야 하므로 보정 없음
TREND_POLICY = {
    "conservative_value": {"block_down": False, "bonus": 3, "uptrend_days": None},
}
TREND_DEFEND_KEYS = ()                            # (예전 공격형 보유 방어 — v2 B4 는 20일선 종가 청산으로 대신)
TREND_BLOCK_WHY = "추세 하락 임박 (신규 진입 차단)"


def trend_state_map(market):
    """{ticker: (trend_state, trend_days)} — D["trend_map"](DB 만). 없거나 실패하면 {} (기존 로직 그대로)."""
    f = D.get("trend_map")
    if not f:
        return {}
    try:
        return f(market) or {}
    except Exception as e:
        try:
            D["db"].session.rollback()
        except Exception:
            pass
        log(f"추세 상태 조회 실패 {market}: {e}")
        return {}


def trend_policy(key, ts):
    """봇 key · (trend_state, trend_days) → (신규 차단?, 우선순위 가산, 근거 문구). 표에 없는 봇 · 상태 없음은 (False, 0, None)."""
    p = TREND_POLICY.get(key)
    if not p or not ts or not ts[0]:
        return False, 0, None
    state, days = ts[0], (ts[1] if len(ts) > 1 else None)
    if state == "turning_down":
        return (True, 0, "추세 하락 임박") if p["block_down"] else (False, 0, None)
    if state == "turning_up":
        return False, p["bonus"], "추세 초입(상승 임박)"
    if state == "uptrend" and p["uptrend_days"] is not None and days is not None and 0 <= days <= p["uptrend_days"]:
        return False, p["bonus"], f"추세 초입(상승 D+{days})"
    return False, 0, None


def _evd(sig):
    try:
        return json.loads(sig.evidence_json) if getattr(sig, "evidence_json", None) else {}
    except (ValueError, TypeError):
        return {}


def trend_guard(sig):
    """하락 임박 손절 상향 기록 evidence.trend_guard → (손절가, 적용 시작 기준일) | None.
    기준일 다음 봉부터만 적용 (track_signals 가 체결일부터 다시 훑어도 소급 손절이 나지 않게)."""
    g = _evd(sig).get("trend_guard")
    try:
        return (float(g["stop"]), date.fromisoformat(str(g["from"])[:10])) if g else None
    except (KeyError, TypeError, ValueError):
        return None


def guard_floor(guard, d):
    """봉 날짜 d 에 적용할 상향 손절 (기준일 이후 봉만) | None."""
    return guard[0] if (guard and d is not None and d > guard[1]) else None


def trend_defense(sig, x, ts):
    """공격형 보유 방어 (하락 임박일 때만) → (청산 (상태, 사유) | None, 새 손절 | None).
    종가 < MA20 이면 즉시 청산, 아니고 수익 중이면 손절을 진입가로 상향 — 지금 손절보다 높을 때만 (절대 낮추지 않음)."""
    if not ts or ts[0] != "turning_down" or not x:
        return None, None
    c, m, fp = x.get("close"), x.get("ma20"), sig.fill_price
    if c and m and c < m:
        return ("TREND_EXIT", f"추세 하락 임박 + 20일선 이탈 (종가 {c:,.2f} < MA20 {m:,.2f})"), None
    if c and fp and c > fp:
        g = trend_guard(sig)
        cur = max(sig.stop_price or 0, g[0] if g else 0)
        if fp > cur:
            return None, fp
    return None, None


def _strip_ma20(params):
    """예전 균형형 20일선 청산 키만 뺀다 (exit.mode 가 'ma20' 일 때만 — v2 B4 'b4' 모드는 그대로 둔다)."""
    q = json.loads(json.dumps(params))
    if (q.get("exit") or {}).get("mode") not in (None, "ma20"):
        return q
    for k in MA20_EXIT_KEYS:
        (q.get("exit") or {}).pop(k, None)
    return q


def ma20_mode(ex):
    return (ex or {}).get("mode") == "ma20"


def donchian_mode(ex):
    """중장기 추세(trend_long) 돈치안 청산: 장중 고정 손절만 · 장 마감 20일 저점 이탈."""
    return (ex or {}).get("mode") == "donchian"


def b4_mode(ex):
    """v2 B4 (공격형 모멘텀 AI · 기준선 정량): 손절 -7% · +15% 뒤 고점 -10% 트레일링 · 종가 < MA20 청산 · 보유 기간 제한 없음."""
    return (ex or {}).get("mode") == "b4"


def rotation_mode(ex):
    """v2 회전형 (B2 중장기 주도주 · B5 코어-위성): 장중 손절 · 익절 없음, 장 마감 RS 순위 · 지수 120일선으로만 청산."""
    return (ex or {}).get("mode") == "rs"


def regime_ls_mode(ex):
    """PR 2 섹터 롱숏 (AI): 저장된 stop_price(인버스만) · +4% 뒤 고점 -3% 트레일링 (B4 분기 공용), 목표가 · 최대 보유 없음,
    장 마감 청산은 bot_regime_ls (RS 5위 밖 · 레짐 전환 · 인버스 15거래일). 20일선 청산 · 한국 단기 RS 경로 아님."""
    return (ex or {}).get("mode") == "regime_ls"


def no_gap_guard(ex):
    """시가 갭 가드 미적용 (회전형 · 섹터 롱숏 ETF)."""
    return rotation_mode(ex) or regime_ls_mode(ex)


def is_kr_short_rs(sig, ex=None):
    """sa-v210 B3: 한국 B4 신호(단기 RS 경로) — 장중 손절 · 20일선 청산 없이 RS 20위 · KOSPI 120일선으로만 청산."""
    if ex is not None and not b4_mode(ex):
        return False
    if getattr(sig, "market", None) == "KR" or str(getattr(sig, "ticker", "") or "").upper().endswith((".KS", ".KQ")):
        return True
    try:
        return (json.loads(getattr(sig, "evidence_json", None) or "{}") or {}).get("path") == "kr_short_rs"
    except (ValueError, TypeError):
        return False


def ma20_close_exit(ex):
    """장 마감 종가 < MA20 청산 대상 (예전 균형형 ma20 모드 · v2 B4)."""
    return ma20_mode(ex) or b4_mode(ex)


# ── 미국 23시간(23/5) 2단계: 체결 대기 신호의 야간 · 프리마켓 예상 갭 프리뷰 (읽기 전용, 체결 로직 불변) ──────────
GAP_PREVIEW_LABELS = {"below_stop": "손절가 이탈 경계", "gap_guard": "갭 과열 보류 경계",
                      "low_rr": "손익비 미달 경계", "ok": "체결 조건 충족"}


def compute_pending_gap_preview(sig, ext_price, session, bot_cfg):
    """PENDING 미국 신호를 '지금 시간외가로 다음 장 시가가 열린다면' 가정해 _try_fill 과 같은 순서로 판정한다 (순수 계산).
    sig: AiSignal 또는 _signal_dict 형태 dict · ext_price: 현재 시간외가 · session: 'overnight' | 'premarket'
    bot_cfg: 전략 params(dict — exit · entry_guard). DB · 신호 상태는 절대 바꾸지 않는다.
    판정(실제 _try_fill · bot_risk.gap_check 와 동일): ① 시가 ≤ 손절가 → below_stop(실제 CANCELLED)
      ② 갭 > 성향별 상한(entry_guard.max_gap_pct) 또는 기대수익의 35% 초과 소진 → gap_guard(실제 SKIPPED_GAP)
      ③ 목표가가 있는 봇(돈치안 trend_long 제외)에서 (목표 − 시가) ÷ (시가 − 손절) < exit.rr_min → low_rr(실제 CANCELLED)
      ④ 그 외 ok.  → {session, ext_price, base, gap_pct, est_rr, risk_flag, label, reason} | None"""
    def g(k):
        return sig.get(k) if isinstance(sig, dict) else getattr(sig, k, None)
    try:
        ext = float(ext_price)
    except (TypeError, ValueError):
        return None
    base = g("price_at_signal") or g("entry_price")
    if not base or base <= 0 or not (ext > 0):
        return None
    base = float(base)
    cfg = bot_cfg or {}
    ex = cfg.get("exit") or {}
    tgt, stp = g("target_price"), g("stop_price")
    key = g("strategy_key") or g("strategy")
    est_rr = None
    if not donchian_mode(ex) and tgt is not None and stp is not None and ext > stp:
        est_rr = round((tgt - ext) / (ext - stp), 2) if ext < tgt else 0.0     # _try_fill 과 같은 식 (시가 ≥ 목표면 0)
    reason = None
    if stp is not None and ext <= stp:
        flag, reason = "below_stop", f"시간외가 {ext:,.2f}가 손절가 {stp:,.2f} 이하"
    else:
        ok, why, _info = bot_risk.gap_check(ext, base, tgt, bot_risk.entry_guard(key, cfg))
        if not ok:
            flag, reason = "gap_guard", why
        elif est_rr is not None and est_rr < float(ex.get("rr_min") or 0):
            flag, reason = "low_rr", f"예상 손익비 {est_rr:.2f} < 기준 {ex.get('rr_min')}"
        else:
            flag = "ok"
    return {"session": session, "ext_price": round(ext, 4), "base": round(base, 4),
            "gap_pct": round((ext - base) / base * 100, 2), "est_rr": est_rr,
            "risk_flag": flag, "label": GAP_PREVIEW_LABELS[flag], "reason": reason}


def trend_feats(df, n_high=55, n_low=20):
    """돈치안 진입 판단값 (이미 받은 일봉만): 직전 n_high 거래일 고가 · 직전 n_low 거래일 저가 (오늘 봉 제외)."""
    try:
        if len(df) < n_high + 1:
            return {"high55_prev": None, "low20_prev": None}
        return {"high55_prev": float(df["High"].iloc[-n_high - 1:-1].max()),
                "low20_prev": float(df["Low"].iloc[-n_low - 1:-1].min())}
    except Exception:
        return {"high55_prev": None, "low20_prev": None}


TREND_FUND_MIN = 45          # 중장기 추세 펀더멘털 안전망 (스크리너 '55일 돌파' 프리셋 · 종목 상세 중장기 모드와 같은 값)


def trend_fund_score(fund_score, snapshot_score):
    """중장기 추세 펀더멘털 점수 → (점수 | None, 출처). 이미 받은 펀더멘탈(상위 40 후보) 우선, 없으면 스크리너 스냅샷
    fundamental_score (같은 Quality·Value·Growth 평균, DB 만 — 외부 호출 0)."""
    for v, src in ((fund_score, "batch"), (snapshot_score, "snapshot")):
        try:
            if v is not None:
                return round(float(v), 1), src
        except (TypeError, ValueError):
            continue
    return None, None


def trend_fund_gate(score, need=TREND_FUND_MIN):
    """안전망 판정: True(통과) · False(부실주 제외) · None(점수 없음 → 거래대금 필터로만 방어, 통과)."""
    if score is None:
        return None
    return float(score) >= need


def trend_priority(score, conf):
    """같은 날 돌파 후보 정렬 키: 펀더멘털 높은 순 → 점수 없는 종목은 뒤 → 정량 신뢰도."""
    return (score is None, -(score or 0.0), -(conf or 0))


def index_above_ma20(market):
    """대표 지수 종가 > MA20 → True/False, 자료 없음 → None (신규 진입 보류). 이미 조회된 캐시만 (app._index_trend)."""
    try:
        it = D["index_trend"](market) if D.get("index_trend") else None
    except Exception:
        it = None
    if not it or it.get("close") is None or it.get("ma20") is None:
        return None
    return bool(it["close"] > it["ma20"])
# 체결 전 종료(매수 없음): 손절가 이하 시가 · 손익비 붕괴(CANCELLED), 시가 갭 가드 기각(SKIPPED_GAP, Phase 1)
UNFILLED_STATUSES = ("CANCELLED", "SKIPPED_GAP")


def init(deps):
    D.update(deps)


def log(msg):
    try:
        D["app"].logger.info(f"[BOT] {msg}")
    except Exception:
        print(f"[BOT] {msg}", flush=True)


# ── 전략 로딩 ──────────────────────────────────────────────────────────────────
def seed_strategies():
    """기본 전략이 DB 에 없으면 넣는다 (이미 있으면 사용자가 바꾼 값을 존중해 건드리지 않음)."""
    Model, db = D["BotStrategy"], D["db"]
    for s in DEFAULT_STRATEGIES:
        params = strategy_params(s["key"])
        if s["key"] in CONTROL_KEYS:                 # 대조군: 공격형(AI) 과 같은 B4 규칙 (매크로 키 · 예전 20일선 청산 키는 빼고)
            params = _strip_ma20({k: v for k, v in params.items() if k != "macro"})
        row = Model.query.filter_by(key=s["key"]).first()
        if row:
            # 새로 생긴 파라미터 키만 채운다 (이미 있는 값은 튜닝값일 수 있어 그대로 둠)
            cur = json.loads(row.params_json or "{}")
            if _fill_missing(cur, params):
                row.params_json = json.dumps(cur, ensure_ascii=False)
                log(f"전략 {s['key']} 에 새 파라미터 추가")
            continue
        db.session.add(Model(key=s["key"], name=s["name"], emoji=s["emoji"], kind=s["kind"],
                             use_ai=s["use_ai"], enabled=True, params_json=json.dumps(params, ensure_ascii=False)))
    for row in Model.query.filter(Model.key.in_(list(RETIRED_KEYS))).all():
        if row.enabled:                              # 은퇴 전략: 행 · 계좌 · 기록은 두고 신규만 끈다
            row.enabled = False
            log(f"전략 {row.key} 은퇴 (enabled=False)")
    db.session.commit()


def _fill_missing(cur, default):
    changed = False
    for k, v in default.items():
        if k not in cur:
            cur[k] = json.loads(json.dumps(v))
            changed = True
        elif isinstance(v, dict) and isinstance(cur[k], dict):
            changed |= _fill_missing(cur[k], v)
    return changed


def _sync_meta(row, s):
    """이름 · 이모지 · 종류 · AI 사용 여부를 기본값에 맞춘다 (파라미터는 건드리지 않음). 바뀌면 True."""
    changed = False
    for attr in ("name", "emoji", "kind", "use_ai"):
        if getattr(row, attr) != s[attr]:
            setattr(row, attr, s[attr])
            changed = True
    return changed


def reset_v2_pr3(deps=None, initial=100_000_000):
    """v2 PR 3: 4개 봇(trend_long · balanced_swing · aggressive_momentum · baseline_quant) 1회 리셋 (멱등).
    · 전략 행: 이름 · 이모지 · 종류 · use_ai · params 를 DEFAULT_STRATEGIES 로 강제 동기화
    · 신호 · 포지션 · 보유 · 거래 · 스냅샷 삭제 (사용자 알림은 남기고 signal_id 만 NULL), 현금 · 시작 자본 1억, 킬 스위치 해제
    · 표시 행(ai_cache V2_RESET_FLAG)을 같은 커밋에 넣어, 커밋되면 다시 실행되지 않고 실패하면 통째로 롤백.
    intraday_scalp · 은퇴 전략은 건드리지 않는다 (모든 삭제가 4개 키 / 그 봇 user_id 로 한정).
    표시가 이미 있으면 이름 · 종류 · use_ai 만 맞춘다(튜닝된 params 는 존중). → 'done' | 'skipped' | 'no_account'."""
    deps = deps or D
    db, A, St, U = deps["db"], deps["AiCache"], deps["BotStrategy"], deps["User"]
    defaults = {s["key"]: s for s in DEFAULT_STRATEGIES + RETIRED_STRATEGIES if s["key"] in V2_RESET_KEYS}   # PR 2: 은퇴한 코어-위성 포함
    rows = {r.key: r for r in St.query.filter(St.key.in_(list(V2_RESET_KEYS))).all()}
    if A.query.filter_by(cache_key=V2_RESET_FLAG).first():
        if any(_sync_meta(rows[k], defaults[k]) for k in list(rows)):
            db.session.commit()
        return "skipped"
    users = {u.provider_id: u for u in U.query.filter(U.provider == "bot", U.provider_id.in_(list(V2_RESET_KEYS))).all()}
    if any(k not in rows or k not in users for k in V2_RESET_KEYS):
        return "no_account"
    Sig, P, N = deps["AiSignal"], deps["BotPosition"], deps.get("Notification")
    keys = list(V2_RESET_KEYS)
    try:
        sig_ids = [x for (x,) in db.session.query(Sig.id).filter(Sig.strategy_key.in_(keys)).all()]
        P.query.filter(P.strategy_key.in_(keys)).delete(synchronize_session=False)
        if N is not None and sig_ids:
            for i in range(0, len(sig_ids), 500):        # 사용자 알림은 남기고 신호 연결만 끊는다 (FK)
                N.query.filter(N.signal_id.in_(sig_ids[i:i + 500])).update({N.signal_id: None}, synchronize_session=False)
        Sig.query.filter(Sig.strategy_key.in_(keys)).delete(synchronize_session=False)
        uids = [users[k].id for k in keys]
        for M in (deps["PaperHolding"], deps["Transaction"], deps["AssetSnapshot"]):
            M.query.filter(M.user_id.in_(uids)).delete(synchronize_session=False)
        A.query.filter(A.cache_key.in_(["bot_killswitch:" + k for k in keys])).delete(synchronize_session=False)
        for k in keys:
            s, row, u = defaults[k], rows[k], users[k]
            _sync_meta(row, s)
            row.enabled = k not in RETIRED_KEYS
            row.params_json = json.dumps(strategy_params(k), ensure_ascii=False)
            u.cash_balance = initial
            u.initial_capital = initial
            u.name = f"{s['emoji'] or ''} {s['name']}".strip()
            nick = f"{s['name']} 봇"
            if not U.query.filter(U.nickname == nick, U.id != u.id).first():
                u.nickname = nick[:30]
        db.session.add(A(cache_key=V2_RESET_FLAG, ticker=None, cache_type="bot_reset",
                         payload_json=json.dumps({"at": datetime.utcnow().isoformat() + "Z", "signals": len(sig_ids),
                                                  "keys": keys, "initial": initial}), expires_at=None))
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    try:
        ac = deps.get("ai_cache")
        if ac is not None:
            for k in keys:
                ac.invalidate("bot_killswitch:" + k)
    except Exception:
        pass
    return "done"



B3_PARAMS_FLAG = "bot_v3_b3_params_202612"


def sync_b3_params(deps=None):
    """sa-v210 B3: 공격형 모멘텀 (AI) · 기준선 정량의 DB params 를 1회 새 B4_PARAMS 로 맞춘다 (리셋 없음, 멱등).
    예전 6슬롯 · 16% 값이 남아 있으면(또는 kr_short_rs 가 없으면) entry · exit · risk 를 새 값으로 덮고,
    표시(ai_cache B3_PARAMS_FLAG)를 같은 커밋에 넣는다. → 'done' | 'skipped' | 'missing'."""
    deps = deps or D
    db, A, St = deps["db"], deps["AiCache"], deps["BotStrategy"]
    if A.query.filter_by(cache_key=B3_PARAMS_FLAG).first():
        return "skipped"
    rows = St.query.filter(St.key.in_(list(B3_KEYS))).all()
    if not rows:
        return "missing"
    try:
        for row in rows:
            cur = json.loads(row.params_json or "{}")
            new = strategy_params(row.key)
            if row.key in CONTROL_KEYS:
                new = _strip_ma20({k: v for k, v in new.items() if k != "macro"})
            for k in ("entry", "exit", "risk", "horizon_days"):
                cur[k] = json.loads(json.dumps(new[k]))
            row.params_json = json.dumps(cur, ensure_ascii=False)
        db.session.add(A(cache_key=B3_PARAMS_FLAG, ticker=None, cache_type="bot_reset",
                         payload_json=json.dumps({"at": datetime.utcnow().isoformat() + "Z",
                                                  "keys": [r.key for r in rows]}), expires_at=None))
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    return "done"

def load_strategies(include_retired=False):
    """배치 · 5분 장중 체크용 전략. 장중 단타(kind 'scalp')는 bot_scalp 가 따로 돌려 여기서 뺀다.
    include_retired=True 면 은퇴 전략(꺼져 있어도)을 "retired": True 로 넣는다 — 남은 신호 추적 · 청산 전용."""
    out = []
    M = D["BotStrategy"]
    rows = M.query.filter((M.enabled.is_(True)) | (M.key.in_(list(RETIRED_KEYS)))).order_by(M.id).all()
    for row in rows:
        if row.kind == SCALP_KIND:
            continue
        if row.kind == "rule":                       # 새 규칙 봇은 rule_trader 가 따로 돌림
            continue
        retired = row.key in RETIRED_KEYS
        if retired and not include_retired:
            continue
        params = json.loads(row.params_json)
        if row.key in CONTROL_KEYS:                  # 대조군은 어떤 경로로도 20일선 청산이 붙지 않게 (이중 안전장치)
            params = _strip_ma20(params)
        d = {"key": row.key, "name": row.name, "emoji": row.emoji, "kind": row.kind,
             "use_ai": bool(row.use_ai), "params": params}
        if retired:
            d["retired"] = True
        out.append(d)
    return out


# ── 시장 / 시간 ────────────────────────────────────────────────────────────────
def market_of(ticker):
    return "KR" if ticker.upper().endswith((".KS", ".KQ")) else "US"


def _tz(market):
    from zoneinfo import ZoneInfo
    return ZoneInfo("Asia/Seoul" if market == "KR" else "America/New_York")


def market_today(market):
    return datetime.now(_tz(market)).date()


def universe(market):
    syms = []
    for s in D["STOCK_DB"]:
        sym = s.get("symbol")
        if sym and market_of(sym) == market and s.get("type", "EQUITY") == "EQUITY":
            syms.append((sym, s.get("name") or sym))
    return syms


# ── 데이터 ─────────────────────────────────────────────────────────────────────
def download_daily(tickers, period="1y", chunk=40, pause=1.5, min_rows=70):
    """yfinance 묶음 다운로드 → {ticker: DataFrame(Open,High,Low,Close,Volume)}. 실패한 종목은 빠진다."""
    import yfinance as yf
    out = {}
    for i in range(0, len(tickers), chunk):
        part = tickers[i:i + chunk]
        try:
            raw = yf.download(part, period=period, interval="1d", group_by="ticker", auto_adjust=False,
                              threads=True, progress=False)
        except Exception as e:
            log(f"download 실패 {part[0]}…: {e}")
            continue
        for t in part:
            try:
                df = raw[t] if isinstance(raw.columns, pd.MultiIndex) else raw
                df = df[["Open", "High", "Low", "Close", "Volume"]].dropna()
                if len(df) >= min_rows:
                    df.index = pd.to_datetime(df.index).tz_localize(None)
                    out[t] = df
            except Exception:
                pass
        time.sleep(pause)          # Yahoo 요청 제한 완화
    return out


def compute_features(df):
    """마지막 봉 기준 판단에 필요한 값들."""
    from analysis.indicators import add_all_indicators
    d = add_all_indicators(df.copy())
    hl = d["High"] - d["Low"]
    hc = (d["High"] - d["Close"].shift()).abs()
    lc = (d["Low"] - d["Close"].shift()).abs()
    d["ATR"] = pd.concat([hl, hc, lc], axis=1).max(axis=1).rolling(14).mean()
    d["VOL_AVG20"] = d["Volume"].rolling(20).mean().shift(1)     # 오늘을 뺀 평균
    last, prev = d.iloc[-1], d.iloc[-2]

    def f(row, col):
        v = row.get(col)
        try:
            v = float(v)
            return None if (math.isnan(v) or math.isinf(v)) else v
        except Exception:
            return None

    close = f(last, "Close")
    cloud_top = max([x for x in (f(last, "senkou_a"), f(last, "senkou_b")) if x is not None], default=None)
    bb_u, bb_l = f(last, "BB_upper"), f(last, "BB_lower")
    bb_pos = ((close - bb_l) / (bb_u - bb_l) * 100) if (bb_u and bb_l and bb_u > bb_l) else None
    pbb_u, pbb_l, pclose = f(prev, "BB_upper"), f(prev, "BB_lower"), f(prev, "Close")
    pbb_pos = ((pclose - pbb_l) / (pbb_u - pbb_l) * 100) if (pbb_u and pbb_l and pbb_u > pbb_l) else None
    vol_avg = f(last, "VOL_AVG20")
    macd, sig, pmacd, psig = f(last, "MACD"), f(last, "MACD_signal"), f(prev, "MACD"), f(prev, "MACD_signal")
    hist, phist = f(last, "MACD_hist"), f(prev, "MACD_hist")
    # 최근 3봉 안의 골든크로스
    golden = False
    for k in range(1, 4):
        a, b = d.iloc[-k], d.iloc[-k - 1]
        if (f(a, "MACD") or 0) > (f(a, "MACD_signal") or 0) and (f(b, "MACD") or 0) <= (f(b, "MACD_signal") or 0):
            golden = True
    return {
        "date": d.index[-1].date(), "close": close, "open": f(last, "Open"), "high": f(last, "High"),
        "low": f(last, "Low"), "prev_close": pclose,
        "ma5": f(last, "MA5"), "ma20": f(last, "MA20"), "ma60": f(last, "MA60"),
        "prev_ma20": f(prev, "MA20"),
        "rsi": f(last, "RSI"), "prev_rsi": f(prev, "RSI"),
        "macd": macd, "macd_signal": sig, "macd_hist": hist, "prev_macd_hist": phist,
        "macd_up": (macd is not None and sig is not None and macd > sig and (hist or 0) > (phist or 0)),
        "macd_golden": golden,
        "macd_dead": (macd is not None and sig is not None and macd < sig and (pmacd or 0) >= (psig or 0)),
        "cloud_top": cloud_top, "above_cloud": (close is not None and cloud_top is not None and close > cloud_top),
        "bb_pos": bb_pos, "prev_bb_pos": pbb_pos,
        "atr": f(last, "ATR"),
        "vol_ratio": (float(last["Volume"]) / vol_avg) if vol_avg else None,
        "low20": float(d["Low"].iloc[-20:].min()), "high60": float(d["High"].iloc[-61:-1].max()),
        "bullish_candle": (close is not None and f(last, "Open") is not None and close > f(last, "Open")),
        "chg_pct": ((close / pclose - 1) * 100) if (close and pclose) else None,
    }


# ── 1차 정량 필터 (펀더멘탈·AI 전) ─────────────────────────────────────────────
def _rebound_confirmed(x, p_rsi_max=None, p_bb_max=None, vol_min=1.0):
    """과매도/하단 구간에서 반등 확인: (전일 또는 당일 RSI≤기준 또는 BB≤기준) + RSI 상승 전환 + 양봉 + 거래량."""
    oversold = False
    if p_rsi_max is not None and ((x["rsi"] or 99) <= p_rsi_max or (x["prev_rsi"] or 99) <= p_rsi_max):
        oversold = True
    if p_bb_max is not None and ((x["bb_pos"] if x["bb_pos"] is not None else 99) <= p_bb_max
                                 or (x["prev_bb_pos"] if x["prev_bb_pos"] is not None else 99) <= p_bb_max):
        oversold = True
    turning = x["rsi"] is not None and x["prev_rsi"] is not None and x["rsi"] > x["prev_rsi"]
    return oversold and turning and x["bullish_candle"] and (x["vol_ratio"] or 0) >= vol_min


def quant_pass(strat, x):
    """→ (통과 여부, 경로, 정량 점수 0~100, 근거 dict)."""
    p, kind = strat["params"], strat["kind"]
    ev = {}
    if kind == "b4":
        return b4_pass(p, x)
    if kind == "momentum":
        e = p["entry"]
        conds = {
            "ma5>ma20": bool(x["ma5"] and x["ma20"] and x["ma5"] > x["ma20"]),
            "above_cloud": x["above_cloud"],
            "vol": (x["vol_ratio"] or 0) >= e["vol_ratio_min"],
            "macd_up": x["macd_up"],
            "rsi_band": x["rsi"] is not None and e["rsi_min"] <= x["rsi"] <= e["rsi_max"],
        }
        ok = all(conds.values())
        score = _score([min(100, (x["vol_ratio"] or 0) / 3 * 100), 100 - abs((x["rsi"] or 60) - 60) * 4,
                        100 if conds["above_cloud"] else 40])
        return ok, "momentum", score, {"conds": conds}
    if kind == "swing":
        b, r = p["breakout"], p["rebound"]
        crossed20 = bool(x["prev_close"] and x["prev_ma20"] and x["prev_close"] <= x["prev_ma20"]
                         and x["close"] > (x["ma20"] or 1e18))
        aligned = bool(x["ma5"] and x["ma20"] and x["ma60"] and x["ma5"] > x["ma20"] > x["ma60"])
        brk = {
            "ma_align_or_cross20": aligned or crossed20,
            "above_cloud": x["above_cloud"],
            "macd_golden": x["macd_golden"],
            "vol": (x["vol_ratio"] or 0) >= b["vol_ratio_min"],
            "rsi_band": x["rsi"] is not None and b["rsi_min"] <= x["rsi"] <= b["rsi_max"],
        }
        reb_ok = _rebound_confirmed(x, p_rsi_max=r["rsi_max"], p_bb_max=r["bb_max"], vol_min=r["vol_ratio_min"])
        if all(brk.values()):
            return True, "breakout", _score([min(100, (x["vol_ratio"] or 0) / 2.5 * 100),
                                             100 - abs((x["rsi"] or 56) - 56) * 4, 90]), {"conds": brk}
        if reb_ok:
            return True, "rebound", _score([70, min(100, (x["vol_ratio"] or 0) * 60),
                                            100 - (x["bb_pos"] or 50)]), {"rebound": True}
        return False, None, 0, {"conds": brk}
    if kind == "trend":
        e = p["entry"]
        h55, vr, c = x.get("high55_prev"), x.get("vol_ratio"), x.get("close")
        conds = {
            "index_above_ma20": (x.get("index_above_ma20") is True) if e.get("index_ma20", True) else True,
            "breakout55": bool(c and h55 and c > h55),
            "vol": vr is not None and vr > e["vol_ratio_min"],
        }
        score = _score([min(100, (vr or 0) / 2.4 * 100), min(100, 60 + ((c / h55 - 1) * 400 if (c and h55) else 0)), 80])
        return all(conds.values()), "donchian_breakout", score, {"conds": conds, "high55": h55, "vol_ratio": vr}
    if kind == "value":
        ok = _rebound_confirmed(x, p_bb_max=p["bb_max"], vol_min=1.0)
        return ok, "value_rebound", _score([70, 100 - (x["bb_pos"] or 50)]), {"bb_pos": x["bb_pos"]}
    return False, None, 0, {}


def b4_pass(p, x):
    if x.get("market") == "KR":                  # sa-v210 B3: 한국은 단기 RS(20일 60% + 5일 40%) 상위 6위
        return kr_short_rs_pass(p, x)
    """v2 B4 (공격형 모멘텀 AI · 기준선 정량 공통): 종가 > 직전 20거래일 고가 + RS 상위 rs_pct_max% 이내.
    x 에 high20 · rs_pct · rs_rank 가 있어야 한다 (run_market 이 붙임). 정량 점수 = RS 백분위 · 돌파 폭 · 거래량 평균."""
    e = p.get("entry") or {}
    c, h20, rp = x.get("close"), x.get("high20"), x.get("rs_pct")
    need = float(e.get("rs_pct_max", 15.0))
    conds = {"breakout20": bool(c and h20 and c > h20), "rs_top": rp is not None and rp <= need}
    brk = ((c / h20 - 1) * 100) if (c and h20) else 0.0
    score = _score([100 - (rp if rp is not None else 100), 70 + min(30.0, max(0.0, brk) * 10),
                    min(100, 50 + (x.get("vol_ratio") or 0) * 25)])
    return all(conds.values()), "b4_breakout", score, {"conds": conds, "high20": h20, "rs_pct": rp,
                                                       "rs_rank": x.get("rs_rank"), "breakout_pct": round(brk, 2)}



def b4_us_order(z):
    """미국 B4 후보 정렬 키: RS 순위 → 정량 점수 → 티커 (AI 신뢰도 미사용 — 공격형 · 기준선이 같은 순서)."""
    x = z.get("x") or {}
    rk = x.get("rs_rank")
    return (rk if rk is not None else 999, -(z.get("qs") or 0), z.get("t") or "")


def kr_short_rs_pass(p, x):
    """한국 B3 진입 정량: 단기 RS 순위 ≤ rs_rank_max(6) (local_short_rs 가 이미 거래대금 100억 하한을 적용). 120일선 국면은 호출 쪽."""
    k = (p.get("entry") or {}).get("kr_short_rs") or {}
    lim = int(k.get("rs_rank_max", 6))
    rk, rp = x.get("short_rs_rank"), x.get("short_rs_pct")
    conds = {"short_rs_top": rk is not None and rk <= lim}
    score = _score([100 - (rp if rp is not None else 100), 100 - ((rk or lim) - 1) * 5,
                    min(100, 50 + (x.get("vol_ratio") or 0) * 25)])
    return all(conds.values()), "kr_short_rs", score, {"conds": conds, "short_rs_rank": rk, "short_rs_pct": rp,
                                                       "short_rs_score": x.get("short_rs_score"),
                                                       "turnover20": x.get("turnover20"), "rs_rank_max": lim}


def high20_of(df):
    """직전 20거래일 고가 (마지막 봉 제외) — trends_scanner.defense_fields 의 high20 과 같은 식."""
    try:
        if len(df) < 21:
            return None
        v = float(df["High"].iloc[-21:-1].max())
        return v if v == v else None
    except Exception:
        return None


def local_rs(data, market, exclude=()):
    """DB(TrendSetup) RS 순위가 없을 때만 쓰는 예비 계산: 이미 받은 일봉으로 rs_score(trends_scanner 와 같은 식) →
    거래대금 하한 통과 종목만 순위 (trend_setups.assign_rs 와 같은 규칙). → {ticker: {"rs_rank", "rs_pct", "rs_score"}}"""
    from screening.trends_scanner import rs_score_of
    pool = []
    for t, df in data.items():
        if t in exclude or market_of(t) != market:
            continue
        try:
            if not bot_risk.liquidity_ok(df, market)[0]:
                continue
            sc = rs_score_of(df["Close"])
        except Exception:
            continue
        if sc is not None:
            pool.append((t, float(sc)))
    pool.sort(key=lambda z: (-z[1], z[0]))
    n = len(pool)
    return {t: {"rs_rank": i, "rs_pct": round(i / n * 100, 1), "rs_score": round(sc, 2)} for i, (t, sc) in enumerate(pool, 1)}



def local_short_rs(data, min_turnover_krw=10_000_000_000, exclude=(), cfg=None):
    """sa-v210 B3: 한국 단기 RS. 이미 받은 일봉만 (네트워크 0).
    20일 평균 거래대금(종가 × 거래량) ≥ min_turnover_krw 인 한국 종목만,
    score = 0.6 × 20일 수익률(%) + 0.4 × 5일 수익률(%) → 높은 순 순위.
    → {ticker: {"short_rs_rank", "short_rs_pct", "short_rs_score", "turnover20"}}"""
    c = cfg or {}
    nl, ns = int(c.get("ret_long_days", 20)), int(c.get("ret_short_days", 5))
    wl, ws = float(c.get("w_long", 0.6)), float(c.get("w_short", 0.4))
    floor = float(c.get("min_turnover_krw", min_turnover_krw))
    pool = []
    for t, df in (data or {}).items():
        if t in exclude or market_of(t) != "KR":
            continue
        try:
            if df is None or len(df) < nl + 1:
                continue
            cl, vol = df["Close"].astype(float), df["Volume"].astype(float)
            to20 = float((cl * vol).iloc[-20:].mean())
            if not (to20 == to20) or to20 < floor:
                continue
            last, pl, ps = float(cl.iloc[-1]), float(cl.iloc[-(nl + 1)]), float(cl.iloc[-(ns + 1)])
            if not (last > 0 and pl > 0 and ps > 0):
                continue
            sc = wl * (last / pl - 1) * 100 + ws * (last / ps - 1) * 100
        except Exception:
            continue
        if sc == sc:
            pool.append((t, float(sc), to20))
    pool.sort(key=lambda z: (-z[1], z[0]))
    n = len(pool)
    return {t: {"short_rs_rank": i, "short_rs_pct": round(i / n * 100, 1), "short_rs_score": round(sc, 2),
                "turnover20": round(to20)} for i, (t, sc, to20) in enumerate(pool, 1)}

def _score(vals):
    vals = [max(0.0, min(100.0, float(v))) for v in vals if v is not None]
    return int(round(sum(vals) / len(vals))) if vals else 0


# ── 펀더멘탈 (후보만) ──────────────────────────────────────────────────────────
def fundamentals(ticker, df):
    """4팩터 점수(펀더멘탈 = Quality·Value·Growth 평균), DCF 적정가, 애널리스트 목표가, 다음 실적일."""
    import yfinance as yf
    from analysis.advanced import compute_advanced_metrics
    out = {"fund_score": None, "factors": None, "dcf_fair": None, "analyst_target": None, "earnings_date": None}
    stock = yf.Ticker(ticker)
    try:
        info = stock.info or {}
    except Exception:
        info = {}
    out["analyst_target"] = _num(info.get("targetMeanPrice"))
    try:
        sc = compute_advanced_metrics(stock, info, df)
        fac = sc.get("factors", sc) if isinstance(sc, dict) else {}
        vals = [((fac.get(k) or {}).get("score")) for k in ("quality", "value", "growth")]
        vals = [v for v in vals if v is not None]
        out["fund_score"] = round(sum(vals) / len(vals), 1) if vals else None
        out["factors"] = {k: (fac.get(k) or {}).get("score") for k in ("quality", "value", "growth", "momentum")}
    except Exception as e:
        log(f"{ticker} 4팩터 실패: {e}")
    try:
        price = float(df["Close"].iloc[-1])
        cur = info.get("currency") or ("KRW" if market_of(ticker) == "KR" else "USD")
        dcf = D["compute_dcf"](ticker, info, *D["get_financials"](ticker, stock), price, cur,
                               risk_free_rate=D["get_risk_free_rate"](cur))
        if dcf and dcf.get("fair_value"):
            out["dcf_fair"] = float(dcf["fair_value"])
            out["dcf_reliability"] = dcf.get("reliability")
    except Exception:
        pass
    if market_of(ticker) == "US":
        try:
            for ev in D["fetch_upcoming_events"](stock, info, ticker) or []:
                if "실적" in (ev.get("label") or "") and ev.get("date"):
                    out["earnings_date"] = str(ev["date"])[:10]
                    break
        except Exception:
            pass
    else:                                    # 한국: analysis/earnings.py 6시간 캐시 (자료 없는 중소형주는 None → 필터 통과)
        out["earnings_date"] = kr_earnings_date(ticker)
    # 키를 늘리면 static/js/ai_bots.js 의 MISSING_LABELS(한국어 표시 이름)에도 추가한다
    out["missing"] = [k for k in ("fund_score", "dcf_fair", "analyst_target") if out.get(k) is None]
    out["info"] = info
    return out


def kr_earnings_date(ticker):
    """한국 종목 다음 실적 발표일(KST, 'YYYY-MM-DD') | None. available False · next_earnings 없음 · 실패는 모두 None."""
    fn = D.get("earnings")
    if not fn:
        return None
    try:
        r = fn(ticker) or {}
    except Exception:
        return None
    n = r.get("next_earnings") if r.get("available") else None
    return (n.get("date_kst") or n.get("date")) if n else None


# ── 매크로 국면 (6단계 analysis/macro.py) → 신규 진입 기준 (8단계) ─────────────────────────
# 일반 Risk-Off(경계) 강화를 건너뛰는 봇 — 극단(국면 점수 ≤ risk_off_block_score) 신규 보류만 적용
RISK_OFF_LIGHT_KEYS = ("aggressive_momentum",)


def macro_adjust(st, ctx):
    """→ (유효 파라미터, 변경 메모 | None, 신규 보류 사유 | None). 대조군·AI 미사용·Risk-Off 아님이면 그대로.
    청산(손절·익절·트레일링)은 여기서 건드리지 않는다 — 신규 진입 판정에만 쓴다."""
    p = st["params"]
    if (st["key"] in CONTROL_KEYS or st.get("kind") in V2_KINDS or not st.get("use_ai") or not ctx
            or ctx.get("regime") != "risk_off"):
        return p, None, None
    cfg0 = p.get("macro") or {}
    # 강세장 완화(bull_override): 대표 지수 20일선 위 · 5거래일 상승 · VIX < 28 이면 봇별 완화값으로 덮어쓴다
    bull = bool(ctx.get("bull_override"))
    cfg = {**cfg0, **(cfg0.get("bull_override") or {})} if bull else cfg0
    q = json.loads(json.dumps(p))
    notes = ["강세장 완화"] if bull else []
    score = ctx.get("score")
    if cfg.get("risk_off_block_score") is not None and score is not None and score <= cfg["risk_off_block_score"]:
        return q, f"Risk-Off 극단(국면 점수 {score})", f"매크로 Risk-Off 극단(국면 점수 {score} ≤ {cfg['risk_off_block_score']}) → 신규 보류"
    if st["key"] in RISK_OFF_LIGHT_KEYS:
        # 공격형 모멘텀: 일반 Risk-Off(경계)는 신뢰도 상향 · 방어 현금 버퍼 없이 기본 커트라인 유지 (극단 보류 · MDD 킬 스위치는 그대로)
        return p, None, None
    if cfg.get("risk_off_conf_min") and cfg["risk_off_conf_min"] > q["ai_conf_min"]:
        notes.append(f"신뢰도 {q['ai_conf_min']}→{cfg['risk_off_conf_min']}")
        q["ai_conf_min"] = cfg["risk_off_conf_min"]
    if cfg.get("risk_off_fund_min") and q.get("fund_min") is not None and cfg["risk_off_fund_min"] > q["fund_min"]:
        notes.append(f"펀더멘탈 {q['fund_min']}→{cfg['risk_off_fund_min']}")
        q["fund_min"] = cfg["risk_off_fund_min"]
        q["_base_fund"] = {"breakout": p.get("fund_min"), "rebound": (p.get("rebound") or {}).get("fund_min")}
        if isinstance(q.get("rebound"), dict) and q["rebound"].get("fund_min", 0) < cfg["risk_off_fund_min"]:
            q["rebound"]["fund_min"] = cfg["risk_off_fund_min"]
    if cfg.get("risk_off_ai_context"):
        notes.append("AI 검증에 Risk-Off 반영")
    if bull:
        notes.append("현금 버퍼 -10%p")
    return q, ("Risk-Off: " + " · ".join(notes)) if notes else None, None


def value_refs(fd):
    """안정형 목표가 근거: 애널리스트 평균 목표가 + DCF 적정가(신뢰도 '낮음'이면 제외).
    Yahoo 가 막혀 목표가가 비면 DCF 만, 둘 다 없으면 빈 목록 → 판정 단계에서 '상승 여력 확인 불가'로 기각."""
    fd = fd or {}
    refs = []
    if fd.get("analyst_target"):
        refs.append(fd["analyst_target"])
    if fd.get("dcf_fair") and fd.get("dcf_reliability") != "low":
        refs.append(fd["dcf_fair"])
    return refs


def _num(v):
    try:
        v = float(v)
        return None if math.isnan(v) else v
    except Exception:
        return None


# ── AI 평가 (종목당 하루 1회, 모든 봇 공유) ─────────────────────────────────────
def _budget_key(day):
    return f"bot_ai_budget:{day.isoformat()}"


def _budget_used(day):
    hit = D["ai_cache"].get(_budget_key(day))
    return int((hit[0] or {}).get("n", 0)) if hit else 0


def _budget_add(day, n=1):
    used = _budget_used(day) + n
    D["ai_cache"].put(_budget_key(day), None, "bot_ai_budget", {"n": used}, None, 3 * 86400)
    return used


def ai_budget_limit():
    try:
        return int(os.environ.get("AI_DAILY_BUDGET", "60"))
    except ValueError:
        return 60


_AI_PACE_LOCK = threading.Lock()
_AI_LAST_CALL = [0.0]


def _ai_pace():
    """무료 티어 분당 한도(429) 예방: 봇의 실제 AI 호출 사이에 최소 간격을 둔다 (기본 4초, BOT_AI_INTERVAL).
    이미 저장된 평가를 재사용할 때는 호출이 없으니 기다리지 않는다."""
    try:
        gap = float(os.environ.get("BOT_AI_INTERVAL", "4"))
    except ValueError:
        gap = 4.0
    with _AI_PACE_LOCK:
        wait = _AI_LAST_CALL[0] + gap - time.time()
        if wait > 0:
            time.sleep(wait)
        _AI_LAST_CALL[0] = time.time()


def disclosure_context(lines):
    """최근 14일 공시·내부자 요약 → 프롬프트 보조 섹션 (내역이 없으면 빈 문자열 — 섹션 자체를 넣지 않음)."""
    lines = [l for l in (lines or []) if l][:5]
    if not lines:
        return ""
    return ("[최근 14일 공시·내부자 — 보조 컨텍스트]\n" + "\n".join(f"- {l}" for l in lines) + "\n"
            "수주·계약 · 자사주 · 내부자 매수는 긍정 참고, 유상증자 · 내부자 대량 매도는 보수적으로 감점 참고하세요. "
            "이 목록에 없는 공시를 지어내지 마세요.\n")


VETO_SYSTEM = ("당신은 모멘텀 돌파 전략의 리스크 검증관입니다. 차트 과열이나 밸류에이션 부담을 이유로 돌파 종목을 기각하지 마세요. "
               "오직 주어진 뉴스·공시에서 확인되는 치명적 함정(피인수 가격 고정, 유상증자·CB 희석, 대주주 대량 매도, "
               "분식·횡령·대형 소송·규제 타격, 근거 없는 루머 급등)만 차단하고, 돌파 촉매의 강도를 분류하세요. "
               "순수 한글로 쓰고 한자는 쓰지 않으며 반드시 JSON 객체 하나만 출력합니다.")
VETO_CODES = ("mna_cap", "dilution", "fatal_event", "rumor_only")
# Gemini responseSchema (Structured Output, OpenAPI 부분집합 — 대문자 type). 다른 공급자는 json_object 만 쓰고 veto_mapping 이 보정
VETO_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "bull_case": {"type": "STRING"},
        "bear_case": {"type": "STRING"},
        "veto": {"type": "BOOLEAN"},
        "veto_code": {"type": "STRING", "enum": ["none", "mna_cap", "dilution", "fatal_event", "rumor_only"]},
        "catalyst_grade": {"type": "STRING", "enum": ["strong", "normal", "none"]},
        "summary": {"type": "STRING"},
        "positives": {"type": "ARRAY", "items": {"type": "STRING"}},
        "risks": {"type": "ARRAY", "items": {"type": "STRING"}},
    },
    "required": ["bull_case", "bear_case", "veto", "veto_code", "catalyst_grade", "summary", "positives", "risks"],
}
CATALYST_MULT = {"strong": 1.25, "normal": 1.0, "none": 0.75}     # 공격형 모멘텀 (AI) 촉매 차등 비중 (max_weight 16% 기준 20 / 16 / 12%)
CATALYST_CONF = {"strong": 92, "normal": 85, "none": 75}
SIZE_MULT_MIN, SIZE_MULT_MAX = 0.75, 1.25


def assess_facts(x, fund):
    """AI Veto 입력 — 모멘텀 문맥만 (RSI · BB · MA 배열 · 구름대 · DCF · 애널리스트 목표가 같은 과열 · 밸류 지표는 넣지 않음)."""
    c, h20, rp = x.get("close"), x.get("high20"), x.get("rs_pct")
    f = {"종가": c, "등락률": round(x.get("chg_pct") or 0, 2), "거래량_평균대비": round(x.get("vol_ratio") or 0, 2)}
    if c and h20:
        f["20일돌파폭"] = round((c / h20 - 1) * 100, 2)
    if rp is not None:
        f["RS상위%"] = rp
    if x.get("short_rs_rank") is not None:      # 한국 B3: 단기 RS(20일 60% + 5일 40%) 순위
        f["단기RS순위"] = x.get("short_rs_rank")
        f.pop("20일돌파폭", None)
    f["펀더멘탈점수"] = (fund or {}).get("fund_score")
    return f


def veto_mapping(out):
    """LLM 출력 → 결정적 판정 (size_mult 는 LLM 이 아니라 여기서 정함). 기존 AiStockAssessment 컬럼에 그대로 매핑 (마이그레이션 없음)."""
    out = out if isinstance(out, dict) else {}
    code = str(out.get("veto_code") or "none").strip().lower()
    code = code if code in VETO_CODES else "none"
    v = out.get("veto")
    v = v.strip().lower() in ("true", "1", "yes") if isinstance(v, str) else bool(v)
    veto = v or code in VETO_CODES
    grade = str(out.get("catalyst_grade") or "none").strip().lower()
    grade = grade if grade in CATALYST_MULT else "none"
    return {"veto": veto, "veto_code": code, "catalyst_grade": grade,
            "size_mult": 0.0 if veto else CATALYST_MULT[grade],
            "verdict": "reject" if veto else ("pass" if grade in ("strong", "normal") else "caution"),
            "fatal_risk": veto, "catalyst": (not veto) and grade == "strong",
            "confidence": 25 if veto else CATALYST_CONF[grade]}


def assessment_veto(a):
    """저장된 평가 → {veto, veto_code, catalyst_grade, size_mult, bull_case, bear_case}. 개편 전 형식 평가(같은 날 재사용)는
    컬럼으로 판정하고 비중은 1.0x."""
    try:
        out = (json.loads(a.payload_json) or {}).get("out") or {} if a.payload_json else {}
    except Exception:
        out = {}
    if "catalyst_grade" in out:
        m = veto_mapping(out)
    else:
        veto = a.verdict == "reject" or bool(a.fatal_risk)
        m = {"veto": veto, "veto_code": "fatal_event" if veto else "none", "catalyst_grade": None, "size_mult": 0.0 if veto else 1.0}
    return {"veto": m["veto"], "veto_code": m["veto_code"], "catalyst_grade": m["catalyst_grade"], "size_mult": m["size_mult"],
            "bull_case": out.get("bull_case"), "bear_case": out.get("bear_case")}


def get_or_create_assessment(ticker, name, as_of, x, fund, news, macro_line=None, disclosures=None):
    """같은 종목·날짜 평가가 있으면 재사용. 없으면 예산 안에서 1회 생성. 예산 초과·실패면 None.
    disclosures: 최근 14일 공시·내부자 요약 줄(DB 조회 결과, 최대 5건) — 있으면 프롬프트 보조 섹션으로."""
    Model, db = D["AiStockAssessment"], D["db"]
    row = Model.query.filter_by(ticker=ticker, as_of=as_of).first()
    if row:
        return row
    kst_day = datetime.now(_tz("KR")).date()
    if _budget_used(kst_day) >= ai_budget_limit():
        return None

    def _make():
        again = Model.query.filter_by(ticker=ticker, as_of=as_of).first()
        if again:
            return again.id
        heads = [{"t": n.get("title_orig") or n.get("title"), "s": (n.get("desc") or "")[:140]} for n in (news or [])[:6]]
        facts = assess_facts(x, fund)
        ctx_line = (f"[시장 국면 — 참고용] {macro_line}\n"
                    "국면이나 차트 과열을 이유로 기각하지 말고, 아래 치명적 함정 판단과 촉매 분류에만 쓰세요.\n") if macro_line else ""
        disc_ctx = disclosure_context(disclosures)
        user = (f"종목: {name} ({ticker})\n[모멘텀 문맥]\n{json.dumps(facts, ensure_ascii=False)}\n"
                f"[최근 뉴스]\n{json.dumps(heads, ensure_ascii=False)}\n{disc_ctx}{ctx_line}\n"
                + ("이 종목의 단기 RS 상위 모멘텀(20일 · 5일 수익률)이 " if facts.get("단기RS순위") is not None else "이 종목의 20일 고가 돌파가 ")
                + "가짜 돌파(치명적 함정)인지 검증하고 돌파 촉매의 강도를 분류하세요. "
                "숫자를 새로 만들지 말고 주어진 뉴스·공시만 근거로 쓰세요.\n"
                "veto_code: mna_cap(피인수 · 공개매수로 가격 고정) | dilution(유상증자 · CB · BW 희석) | "
                "fatal_event(대주주 대량 매도 · 분식 · 횡령 · 대형 소송 · 규제 타격) | rumor_only(근거 없는 루머 급등) | none\n"
                "catalyst_grade: strong(실적 서프라이즈 · 가이던스 상향 · 대형 수주 · 신제품/규제 승인) | "
                "normal(일반 업황/테마 호재 · 목표가 상향) | none(뉴스 · 재료 없는 순수 기술적 돌파)\n"
                '출력 JSON: {"bull_case": "돌파가 이어질 핵심 근거 1문장", "bear_case": "가장 큰 단기 리스크 1문장", '
                '"veto": true|false, "veto_code": "none|mna_cap|dilution|fatal_event|rumor_only", '
                '"catalyst_grade": "strong|normal|none", "summary": "한국어 한 줄 근거(60자 안팎)", '
                '"positives": [최대 3개 짧은 문장], "risks": [최대 3개 짧은 문장]}')
        _ai_pace()
        out = D["ai_json"](VETO_SYSTEM, user, max_tokens=500, temperature=0.1, label="bot_assess", ticker=ticker,
                           tier="smart", schema=VETO_SCHEMA)   # 핵심 매매 판정 → 정식 Flash 우선 · Structured Output
        _budget_add(kst_day)
        if not out:
            return None
        m = veto_mapping(out)
        out = dict(out, **{k: m[k] for k in ("veto", "veto_code", "catalyst_grade", "size_mult")})
        out["bull_case"], out["bear_case"] = str(out.get("bull_case") or "")[:200], str(out.get("bear_case") or "")[:200]
        row = Model(ticker=ticker, as_of=as_of, confidence=m["confidence"], verdict=m["verdict"],
                    catalyst=m["catalyst"], fatal_risk=m["fatal_risk"], structural_risk=False,
                    summary=str(out.get("summary") or "")[:300],
                    payload_json=json.dumps({"out": out, "facts": facts, "news": heads,
                                             "disclosures": [l for l in (disclosures or [])][:5]}, ensure_ascii=False),
                    model_used=D["last_model"]())
        db.session.add(row)
        try:
            db.session.commit()
        except Exception:
            db.session.rollback()
            again = Model.query.filter_by(ticker=ticker, as_of=as_of).first()
            return again.id if again else None
        return row.id

    rid = D["ai_cache"].single_flight(f"bot_assess:{ticker}:{as_of}", _make, wait_timeout=60)
    return Model.query.get(rid) if rid else None


# ── 손절·목표가 (손익비 미달이면 기각) ─────────────────────────────────────────
def plan_levels(strat, path, x, fund):
    """→ (entry, stop, target, rr, 기각사유|None)."""
    p, kind = strat["params"], strat["kind"]
    e = x["close"]
    atr = x["atr"] or 0
    ex = p["exit"]
    if kind == "trend":                        # 중장기 추세: 고정 손절 -7%, 목표가 없음(익절 상한 없음)
        return e, e * (1 - ex["stop_pct"] / 100), None, 0.0, None
    if kind == "b4" and path == "kr_short_rs":  # sa-v210 B3 한국: 장중 손절 · 목표가 · 손익비 없음 (RS 20위 · KOSPI 120일선 종가 청산)
        return e, None, None, None, None
    if kind == "b4":                           # v2 B4: 초기 손절 -7% · 목표가 없음 (트레일링 · 20일선 종가로 청산)
        return e, e * (1 - ex["stop_pct"] / 100), None, 0.0, None
    if kind == "momentum":
        stop = max(e * (1 - ex["stop_pct"] / 100), e - ex["stop_atr_mult"] * atr)     # 보수적 = 진입가에 더 가까운 쪽
        risk = e - stop
        target = max(e + ex["rr_min"] * risk, e * (1 + ex["target_pct_min"] / 100))
        target = min(target, e * (1 + ex["target_pct_max"] / 100))
        resistance = x["high60"] if x["high60"] and x["high60"] > e * 1.01 else None
        if resistance:
            target = min(target, resistance)
    elif kind == "swing":
        if ma20_mode(ex):                         # 균형형 20일선 추세 청산: 고정 손절 -5%
            stop = e * (1 - ex["ma20_stop_pct"] / 100)
        else:
            raw = max(x["low20"] * 0.995, e - ex["stop_atr_mult"] * atr)
            stop = min(max(raw, e * (1 - ex["stop_pct_max"] / 100)), e * (1 - ex["stop_pct_min"] / 100))
        risk = e - stop
        # 목표는 2.5R(저항선이 더 가까우면 저항선). 기각 기준은 rr_min(2.0) — 다음 장 소폭 갭 상승에도 바로 취소되지 않게 여유를 둔다
        target = e + ex.get("target_rr", ex["rr_min"]) * risk
        resistance = x["high60"] if x["high60"] and x["high60"] > e * 1.01 else None
        if resistance:
            target = min(target, resistance)
    else:  # value
        stop = e * (1 - ex["stop_pct"] / 100)
        risk = e - stop
        refs = value_refs(fund)
        cap = e * (1 + ex["target_pct_max"] / 100)
        target = min(max(refs), cap) if refs else e * (1 + ex["target_pct_min"] / 100)
        if target < e * (1 + ex["target_pct_min"] / 100):
            return e, stop, target, (target - e) / risk if risk > 0 else 0, "목표가 상승 여력 부족"
    if risk <= 0:
        return e, stop, target, 0, "손절 거리 계산 불가"
    rr = (target - e) / risk
    if rr < ex["rr_min"]:
        return e, stop, target, rr, f"손익비 {rr:.2f} < 기준 {ex['rr_min']}"
    return e, stop, target, rr, None


# ── 측정 인프라 헬퍼: 버전 · 매수/매도 수수료 · 20일 변동성 ──────────────────────────
# 한국 개별주 매도 0.315% = 수수료 0.115% + 증권거래세 0.20%, 한국 ETF 는 거래세 없음, 미국은 수수료 · 환전 근사 0.20%
FEE_SPLIT = {"KR": (0.115, 0.315), "KR_ETF": (0.115, 0.115), "US": (0.20, 0.20)}
KR_ETF_BRANDS = ("KODEX", "TIGER", "KBSTAR", "RISE", "ACE", "SOL", "HANARO", "ARIRANG", "KOSEF", "PLUS", "KIWOOM",
                 "TIMEFOLIO", "TREX", "FOCUS", "BNK", "WON", "1Q", "UNICORN", "VITA", "KoAct", "마이다스", "에셋플러스",
                 "파워", "히어로즈", "마이티", "HK", "DAISHIN343")
KR_ETF_CODES = {"069500.KS", "102110.KS", "229200.KQ", "233740.KS", "122630.KS", "252670.KS", "114800.KS", "305720.KS"}


def _ev_dict(obj):
    """AiSignal 또는 evidence dict → dict (파싱 실패면 {})."""
    if isinstance(obj, dict):
        return obj
    raw = getattr(obj, "evidence_json", None)
    try:
        v = json.loads(raw) if raw else {}
        return v if isinstance(v, dict) else {}
    except (TypeError, ValueError):
        return {}


def version_num(ev):
    """evidence 의 strategy_version_num 정수 (없거나 이상하면 0)."""
    try:
        return int((ev or {}).get("strategy_version_num") or 0)
    except (TypeError, ValueError):
        return 0


def is_kr_etf(ticker, name=None, ev=None):
    """한국 ETF 판별 (식별 가능할 때만 True): 코어 ETF 역할 · 알려진 지수 ETF 코드 · 운용사 브랜드 이름 접두."""
    t = (ticker or "").upper()
    if not t.endswith((".KS", ".KQ")):
        return False
    if (ev or {}).get("role") == "core" or (ev or {}).get("is_etf") or t in KR_ETF_CODES:   # PR 2: 섹터 롱숏 is_etf
        return True
    nm = (name or "").strip().upper()
    return bool(nm) and any(nm.startswith(b.upper() + " ") or nm == b.upper() for b in KR_ETF_BRANDS)


def fee_split(market, ticker, name=None, ev=None):
    """(매수 %, 매도 %) — 한국 개별주 0.115/0.315 · 한국 ETF 0.115/0.115 · 미국 0.20/0.20."""
    mk = market or ("KR" if (ticker or "").upper().endswith((".KS", ".KQ")) else "US")
    if mk == "KR":
        return FEE_SPLIT["KR_ETF"] if is_kr_etf(ticker, name, ev) else FEE_SPLIT["KR"]
    return FEE_SPLIT["US"]


def signal_fees(sig_or_ev, default_pct):
    """신호의 (매수 %, 매도 %). 버전 229 이상 + buy/sell_fee_pct 가 있으면 그 값, 아니면 (default, default) — 예전 신호 소급 없음."""
    ev = _ev_dict(sig_or_ev)
    if version_num(ev) >= FEE_SPLIT_MIN_VERSION:
        b, s = ev.get("buy_fee_pct"), ev.get("sell_fee_pct")
        try:
            if b is not None and s is not None:
                return float(b), float(s)
        except (TypeError, ValueError):
            pass
    return default_pct, default_pct


def vol_20d(df):
    """최근 20일 일간 수익률 표준편차 (소수, 예 0.021). 종가 21개 미만이면 None."""
    try:
        c = df["Close"].dropna().astype(float)
        if len(c) < 21:
            return None
        v = float(c.pct_change().dropna().iloc[-20:].std())
        return round(v, 6) if v == v and v > 0 else None
    except Exception:
        return None


def stamp_evidence(ev, market, ticker, name=None, df=None, model_used=None):
    """새 AiSignal evidence 에 버전 · 매수/매도 수수료 · vol_20d(일봉이 있을 때) · model_used(AI 사용 시)를 넣는다 (제자리 수정 + 반환)."""
    ev["strategy_version"] = STRATEGY_VERSION
    ev["strategy_version_num"] = STRATEGY_VERSION_NUM
    b, s = fee_split(market, ticker, name, ev)
    ev["buy_fee_pct"], ev["sell_fee_pct"] = b, s
    if df is not None and ev.get("vol_20d") is None:
        v = vol_20d(df)
        if v is not None:
            ev["vol_20d"] = v
    if model_used:
        ev["model_used"] = model_used
    return ev


# ── 사후 추적 ──────────────────────────────────────────────────────────────────
def _fee_adj_pnl(entry, exit_, fee_pct, sell_fee_pct=None):
    """수수료 반영 수익률 %. sell_fee_pct 를 주면 fee_pct 는 매수 수수료, sell_fee_pct 는 매도 수수료."""
    sf = fee_pct if sell_fee_pct is None else sell_fee_pct
    return ((exit_ * (1 - sf / 100)) / (entry * (1 + fee_pct / 100)) - 1) * 100


def _sig_pnl(sig, px, fee):
    """신호 수익률 % — 버전 229 이상이면 신호별 매수 · 매도 수수료, 아니면 전략 fee_pct 그대로."""
    b, s = signal_fees(sig, fee)
    return _fee_adj_pnl(sig.fill_price, px, b, s)


def track_signals(market, data, strategies, commit=True):
    """PENDING/ACTIVE 신호를 일봉으로 추적. data: {ticker: df}."""
    S, db = D["AiSignal"], D["db"]
    strat = {s["key"]: s for s in strategies}
    rows = S.query.filter(S.market == market, S.status.in_(["PENDING", "ACTIVE"])).all()
    changed = 0
    for sig in rows:
        df = data.get(sig.ticker)
        st = strat.get(sig.strategy_key)
        if df is None or st is None:
            continue
        p, ex = st["params"], st["params"]["exit"]
        fee = p.get("fee_pct", 0.15)
        bars = df[df.index.date > (sig.filled_date or sig.signal_date)]
        if sig.status == "PENDING":
            if bars.empty:
                continue
            _try_fill(sig, float(bars.iloc[0]["Open"]), bars.index[0].date(), ex,
                      guard=(None if no_gap_guard(ex) else bot_risk.entry_guard(st["key"], p)), ref=sig.price_at_signal)
            changed += 1
            if sig.status != "ACTIVE":
                continue
        # 체결일 봉부터 매번 처음부터 다시 계산한다 (여러 번 돌아도 보유일·고점이 중복 누적되지 않음)
        sig.holding_days, sig.peak_price = 0, sig.fill_price
        ma20 = (df["Close"].rolling(20).mean()                                      # indicators.moving_averages 와 같은 MA20
                if (ma20_close_exit(ex) and not is_kr_short_rs(sig, ex)) else None)     # B3 한국은 20일선 청산 없음
        low20 = None
        if donchian_mode(ex):                  # 중장기 추세: 직전 20거래일 저가 (오늘 봉 제외) — indicators DC20_low 와 같은 식
            n = int(ex.get("exit_low_days", 20))
            low20 = df["Low"].shift(1).rolling(n).min()
            _store_exit_line(sig, df, n)
        _advance_active(sig, df[df.index.date >= sig.filled_date], st, fee, ma20=ma20, low20=low20)
        changed += 1
    if commit:
        db.session.commit()
    return changed


def _store_exit_line(sig, df, n=20):
    """중장기 추세 보유 화면용: 다음 장 마감 판정에 쓰일 20일 저점(오늘 포함 최근 n봉 저가) → evidence.exit_line."""
    try:
        ev = json.loads(sig.evidence_json) if sig.evidence_json else {}
        ev["exit_line"] = {"low20": round(float(df["Low"].iloc[-n:].min()), 4), "as_of": str(df.index[-1].date())}
        sig.evidence_json = json.dumps(ev, ensure_ascii=False, default=str)
    except Exception:
        pass


def _try_fill(sig, op, day, ex, guard=None, ref=None, ref_src=None):
    """B 방식 체결: 신호 다음 장 시가로 체결. 시가가 손절가 이하이거나 갭 상승으로 손익비가 기준 미만이면 취소.
    guard(bot_risk.entry_guard)가 있으면 시가 갭 가드: 기준가(ref, 없으면 신호 종가) 대비 갭이 성향별 상한을 넘거나
    기대수익의 35% 이상을 이미 소진했으면 SKIPPED_GAP (매수 없음). 기준가가 없으면 가드는 건너뛴다."""
    if sig.stop_price is not None and op <= sig.stop_price:
        sig.status, sig.status_reason = "CANCELLED", f"다음 장 시가 {op:.2f}가 손절가 이하"
        return False
    if guard:
        ref = ref if (ref and ref > 0) else sig.price_at_signal
        ok, why, info = bot_risk.gap_check(op, ref, sig.target_price, guard)
        if info.get("skipped_guard"):
            log(f"[intraday] 갭 가드 건너뜀 (기준가 없음) 신호 #{sig.id} {sig.ticker}")
        elif not ok:
            try:
                ev = json.loads(sig.evidence_json) if getattr(sig, "evidence_json", None) else {}
                ev["gap_open"] = op                       # Phase 4 ROI ③: 보류된 순간 가격
                sig.evidence_json = json.dumps(ev, ensure_ascii=False, default=str)
            except (ValueError, TypeError, AttributeError):
                pass
            sig.status = "SKIPPED_GAP"
            sig.status_reason = f"{why} (기준 {ref_src or '신호 종가'} {ref:,.2f} → 시가 {op:,.2f})"[:200]
            log(f"[intraday] 매수 기각 신호 #{sig.id} {sig.strategy_key} {sig.ticker}: {sig.status_reason}")
            return False
    if donchian_mode(ex) or sig.target_price is None:      # 목표가 없음(돈치안 · v2 B4 · 회전형) → 손익비 취소 판정 없음
        sig.status, sig.fill_price, sig.filled_date = "ACTIVE", op, day
        sig.peak_price, sig.holding_days = op, 0
        return True
    rr = (sig.target_price - op) / (op - sig.stop_price) if op < sig.target_price else 0
    if rr < ex["rr_min"]:
        sig.status, sig.status_reason = "CANCELLED", f"갭 상승으로 손익비 {rr:.2f} < {ex['rr_min']}"
        return False
    sig.status, sig.fill_price, sig.filled_date = "ACTIVE", op, day
    sig.peak_price, sig.holding_days = op, 0
    return True


def _bar_exit(sig, ex, o, h, l, first_bar, floor=None):
    """봉 하나로 손절·트레일링·목표 판정 (고점은 이 봉 이전까지의 값). → (상태, 청산가) | (None, None)
    floor: 추세 하락 임박 손절 상향(trend_guard) — 기존 손절보다 높을 때만 쓴다 (낮추지 않음)."""
    if rotation_mode(ex) or sig.stop_price is None:
        return None, None                  # v2 회전형: 장중 손절 · 익절 없음 (장 마감 RS 순위 · 120일선으로만 청산)
    stop = sig.stop_price
    if floor is not None and floor > stop:
        stop = floor
    if b4_mode(ex) or regime_ls_mode(ex):
        # v2 B4 · 섹터 롱숏 인버스: 초기 손절 · +15% 도달 뒤 고점 대비 -10% 트레일링만 (목표가 없음, 20일선 이탈은 장 마감 배치에서)
        if ex.get("trail_trigger_pct") and sig.peak_price and sig.fill_price:
            if sig.peak_price >= sig.fill_price * (1 + ex["trail_trigger_pct"] / 100):
                stop = max(stop, sig.peak_price * (1 - ex["trail_pct"] / 100))
        st_ = "TRAILING_STOP" if stop > sig.stop_price else "STOP_LOSS"
        if not first_bar and o <= stop:
            return st_, o
        if l <= stop:
            return st_, stop
        return None, None
    if ma20_mode(ex) or donchian_mode(ex):
        # 균형형 20일선 추세 청산: 장중엔 고정 손절만 (익절 상한 · 단기 트레일링 없음). 20일선 이탈은 장 마감 배치에서
        if not first_bar and o <= stop:
            return "STOP_LOSS", o
        if l <= stop:
            return "STOP_LOSS", stop
        return None, None
    # 트레일링 스탑: 수익이 기준 이상이면 고점 대비 일정 % 아래로 손절선을 올린다
    if ex.get("trail_trigger_pct") and sig.peak_price:
        if sig.peak_price >= sig.fill_price * (1 + ex["trail_trigger_pct"] / 100):
            stop = max(stop, sig.peak_price * (1 - ex["trail_pct"] / 100))
    stop_status = "TRAILING_STOP" if stop > sig.stop_price else "STOP_LOSS"
    if not first_bar and o <= stop:
        return stop_status, o
    if not first_bar and o >= sig.target_price:
        return "TARGET_HIT", o
    if l <= stop:                         # 같은 봉에서 손절·목표 모두 닿으면 보수적으로 손절 먼저
        return stop_status, stop
    if h >= sig.target_price:
        return "TARGET_HIT", sig.target_price
    return None, None


def _intraday_entry(sig):
    """Phase 3 장중 돌파 진입 신호인지 (evidence_json entry_source)."""
    raw = getattr(sig, "evidence_json", None)
    return bool(raw) and "intraday_breakout" in raw


def _close(sig, status, px, day, fee):
    sig.status, sig.exit_price, sig.exit_date = status, px, day
    sig.pnl_pct = round(_sig_pnl(sig, px, fee), 2)


def _advance_active(sig, bars, st, fee, ma20=None, low20=None):
    """ma20: 종가 MA20 시리즈 (균형형 20일선 추세 청산일 때만). 진입 당일은 20일선 판정을 하지 않는다.
    low20: 직전 20거래일 저가 시리즈 (중장기 추세 돈치안 청산일 때만) — 진입 당일 제외, 최대 보유 기간 없음."""
    ex = st["params"]["exit"]
    ma_mode = ma20_close_exit(ex)
    dc_mode = donchian_mode(ex)
    if dc_mode or b4_mode(ex) or rotation_mode(ex) or regime_ls_mode(ex):          # 최대 보유 기간 없음 (돈치안 · v2 B4 · 회전형)
        max_days = None
    else:
        max_days = ex.get("ma20_max_days", 60) if ma_mode else ex["time_stop_days"]
    guard = trend_guard(sig)
    for idx, b in bars.iterrows():
        d = idx.date()
        if sig.filled_date and d < sig.filled_date:
            continue
        if d != sig.filled_date:
            sig.holding_days = (sig.holding_days or 0) + 1
        o, h, l, c = float(b["Open"]), float(b["High"]), float(b["Low"]), float(b["Close"])
        if d == sig.filled_date and _intraday_entry(sig):
            o = h = l = c                 # 장중 돌파 진입일 봉: 진입 이후 구간만 알 수 없으니 종가로만 판정
        status, exit_px = _bar_exit(sig, ex, o, h, l, d == sig.filled_date, floor=guard_floor(guard, d))
        reason = None
        if not status and ma_mode and d != sig.filled_date and ma20 is not None:
            m = ma20.get(idx)
            if m is not None and m == m and c < float(m):
                status, exit_px = "MA20_EXIT", c
                reason = f"20일선 이탈 청산 (종가 {c:,.2f} < MA20 {float(m):,.2f})"
        if not status and dc_mode and d != sig.filled_date and low20 is not None:
            m = low20.get(idx)
            if m is not None and m == m and c < float(m):
                status, exit_px = "LOW20_EXIT", c
                reason = f"20일 저점 이탈 청산 (종가 {c:,.2f} < 20일 저점 {float(m):,.2f})"
        if not status and max_days is not None and (sig.holding_days or 0) >= max_days:
            status, exit_px = "TIME_STOP", c
        sig.peak_price = max(sig.peak_price or h, h)
        if status:
            _close(sig, status, exit_px, d, fee)
            if reason:
                sig.status_reason = reason
            return


def apply_extra_exits(sig_rows, feats, strategies, assessments, trend_map=None):
    """종가 기준 추가 청산: 기술적 추세 붕괴(스윙), AI 악재(AI 봇), 공격형 추세 하락 임박 방어(trend_map 있을 때).
    → 추세 방어 기록 [{ticker, strategy, action('exit'|'raise_stop'), ...}]"""
    strat = {s["key"]: s for s in strategies}
    acts = []
    for sig in sig_rows:
        if sig.status != "ACTIVE":
            continue
        st, x = strat.get(sig.strategy_key), feats.get(sig.ticker)
        if not st or not x or x["date"] < (sig.filled_date or x["date"]):
            continue
        fee = st["params"].get("fee_pct", 0.15)
        reason = None
        if st["kind"] == "swing" and st["params"]["exit"].get("trend_exit"):
            if (x["prev_rsi"] or 0) >= 70 > (x["rsi"] or 0) and x["macd_dead"] and x["close"] < (x["ma20"] or 0):
                reason = ("TREND_EXIT", "RSI 70 이탈 + MACD 데드크로스 + 20일선 이탈")
        a = assessments.get(sig.ticker)
        if st["use_ai"] and st["kind"] not in V2_KINDS and a is not None and (a.fatal_risk or (st["kind"] == "value" and a.structural_risk)):
            reason = ("AI_RISK_EXIT", f"AI 악재 감지: {a.summary or ''}"[:200])
        if not reason and trend_map and st["key"] in TREND_DEFEND_KEYS:
            ts = trend_map.get(sig.ticker)
            reason, new_stop = trend_defense(sig, x, ts)
            if reason:
                acts.append({"ticker": sig.ticker, "strategy": st["key"], "action": "exit", "close": x["close"],
                             "ma20": x.get("ma20")})
                log(f"[추세 방어] {st['key']} {sig.ticker} 하락 임박 + 20일선 이탈 → 종가 {x['close']:,.2f} 청산")
            elif new_stop is not None:
                ev = _evd(sig)
                old = trend_guard(sig)
                ev["trend_guard"] = {"stop": round(float(new_stop), 4), "from": str(x["date"]), "prev_stop": sig.stop_price,
                                     "prev_guard": old[0] if old else None, "state": ts[0]}
                sig.evidence_json = json.dumps(ev, ensure_ascii=False, default=str)
                acts.append({"ticker": sig.ticker, "strategy": st["key"], "action": "raise_stop",
                             "stop": round(float(new_stop), 4), "prev_stop": sig.stop_price, "from": str(x["date"])})
                log(f"[추세 방어] {st['key']} {sig.ticker} 하락 임박 · 수익 중 → 손절 {sig.stop_price:,.2f} → 진입가 "
                    f"{new_stop:,.2f} 상향 ({x['date']} 다음 봉부터)")
        if reason:
            sig.status, sig.status_reason = reason
            sig.exit_price, sig.exit_date = x["close"], x["date"]
            sig.pnl_pct = round(_sig_pnl(sig, x["close"], fee), 2)
    return acts


# ── v2 PR 3: RS 회전형 (B2 중장기 주도주 · B5 코어-위성) ──────────────────────────────────
RS_MIN_UNIVERSE = 10          # RS 순위가 이보다 적게 잡히면 자료 장애로 보고 RS 이탈 청산을 하지 않는다 (120일선 이탈은 그대로)
INDEX_NAME = {"KR": "KOSPI", "US": "S&P 500"}


def core_tickers(strategies, market):
    """코어-위성 코어 ETF (시장별 1개: 한국 069500.KS · 미국 QQQ)."""
    out = []
    for s in strategies:
        if s["kind"] == "core":
            t = ((s["params"].get("entry") or {}).get("core") or {}).get(market)
            if t:
                out.append(t)
    return out


def _rs_from_db(market):
    """TrendSetup 에 저장된 시장 RS 순위 (장 마감 배치 on_features 훅이 방금 확정한 값, DB 만). 없거나 실패면 {}."""
    f = D.get("rs_map")
    if not f:
        return {}
    try:
        return f(market) or {}
    except Exception as e:
        try:
            D["db"].session.rollback()
        except Exception:
            pass
        log(f"RS 순위 조회 실패 {market}: {e}")
        return {}


def regime_above_ma120(market):
    """대표 지수(KOSPI · S&P 500) 종가 > 120일선 → True/False, 모르면 None (trend_setups.regime_of — 외부 호출 0)."""
    f = D.get("regime")
    if not f:
        return None
    try:
        v = (f(market) or {}).get("above_ma120")
        return None if v is None else bool(v)
    except Exception:
        return None


def _ev_of(sig):
    try:
        return json.loads(sig.evidence_json) if sig.evidence_json else {}
    except (ValueError, TypeError):
        return {}


def is_core_signal(sig):
    return _ev_of(sig).get("role") == "core"


def rotation_exits(market, strategies, rs, regime_above, data, as_of):
    """회전형 ACTIVE 신호 장 마감 청산 → [{strategy, ticker, status, rank}]. 체결 당일 봉은 판정하지 않는다.
    ① 지수 120일선 아래(regime_above is False)면 코어 · 위성 모두 REGIME_EXIT
    ② 위성 · 주도주는 RS 순위가 rs_exit_rank(15) 밖이거나 순위에서 빠지면(거래대금 하한 등) RS_EXIT — RS 자료가 너무 적으면 생략"""
    S = D["AiSignal"]
    rot = {s["key"]: s for s in strategies if s["kind"] in ROTATION_KINDS}
    if not rot:
        return []
    rs_ok = len(rs or {}) >= RS_MIN_UNIVERSE
    out = []
    for sig in S.query.filter(S.market == market, S.status == "ACTIVE", S.strategy_key.in_(list(rot))).all():
        st = rot[sig.strategy_key]
        ex, fee = st["params"]["exit"], st["params"].get("fee_pct", 0.15)
        df = data.get(sig.ticker)
        if df is None or df.empty:
            continue
        d = df.index[-1].date()
        if d != as_of or (sig.filled_date and d <= sig.filled_date):
            continue
        c = float(df["Close"].iloc[-1])
        status = reason = None
        rk = (rs.get(sig.ticker) or {}).get("rs_rank") if rs else None
        if ex.get("regime_exit", True) and regime_above is False:
            status, reason = "REGIME_EXIT", f"{INDEX_NAME.get(market, '지수')} 120일선 하향 이탈 → 전량 청산"
        elif not is_core_signal(sig) and rs_ok:
            lim = int(ex.get("rs_exit_rank", 15))
            if rk is None or rk > lim:
                status = "RS_EXIT"
                reason = f"RS 순위 {rk}위 > {lim}위 이탈" if rk is not None else f"RS 순위 밖 (거래대금 하한 등) — {lim}위 기준 이탈"
        if status:
            _close(sig, status, c, d, fee)
            sig.status_reason = reason
            out.append({"strategy": sig.strategy_key, "ticker": sig.ticker, "status": status, "rank": rk})
            log(f"[v2] {sig.strategy_key} {market} {sig.ticker} {status} @ {c:,.2f} — {reason}")
    return out



def b4_market_exits(market, strategies, short_rs, regime_above, data, as_of):
    """sa-v210 B3: B4 쌍(공격형 모멘텀 AI · 기준선 정량) ACTIVE 신호 장 마감 청산 → [{strategy, ticker, status, rank}].
    체결 당일 봉은 판정하지 않는다 (회전형과 같은 규칙).
    ① 지수 종가 < 120일선(regime_above is False) → REGIME_EXIT (한 · 미 모두)
    ② 한국(단기 RS 경로): 단기 RS 자료가 RS_MIN_UNIVERSE 이상이고 순위가 kr_rs_exit_rank(20) 밖 · 순위 밖이면 RS_EXIT
    미국 손절 -7% · 트레일링 · 20일선 이탈은 track_signals(_advance_active) 가 그대로 처리한다."""
    S = D["AiSignal"]
    b4 = {s["key"]: s for s in strategies if s["kind"] == "b4"}
    if not b4:
        return []
    rs_ok = len(short_rs or {}) >= RS_MIN_UNIVERSE
    out = []
    for sig in S.query.filter(S.market == market, S.status == "ACTIVE", S.strategy_key.in_(list(b4))).all():
        st = b4[sig.strategy_key]
        ex, fee = st["params"]["exit"], st["params"].get("fee_pct", 0.15)
        df = data.get(sig.ticker)
        if df is None or df.empty:
            continue
        d = df.index[-1].date()
        if d != as_of or (sig.filled_date and d <= sig.filled_date):
            continue
        c = float(df["Close"].iloc[-1])
        status = reason = rk = None
        if market == "KR":
            rk = (short_rs.get(sig.ticker) or {}).get("short_rs_rank") if short_rs else None
        if ex.get("regime_exit", True) and regime_above is False:
            status, reason = "REGIME_EXIT", f"{INDEX_NAME.get(market, '지수')} 120일선 하향 이탈 → 전량 청산"
        elif market == "KR" and rs_ok:
            lim = int(ex.get("kr_rs_exit_rank", 20))
            if rk is None or rk > lim:
                status = "RS_EXIT"
                reason = (f"단기 RS {rk}위 > {lim}위 이탈" if rk is not None
                          else f"단기 RS 순위 밖 (거래대금 100억 미만 등) — {lim}위 기준 이탈")
        if status:
            _close(sig, status, c, d, fee)
            sig.status_reason = reason
            out.append({"strategy": sig.strategy_key, "ticker": sig.ticker, "status": status, "rank": rk})
            log(f"[B3] {sig.strategy_key} {market} {sig.ticker} {status} @ {c:,.2f} — {reason}")
    return out


# ── sa-v210 B3: 1회 무리셋 재판단 + 비중 조절 부분 매도 ──────────────────────────────────
SHORT_RS_CACHE = "bot_b3_short_rs:KR"


def short_rs_ranks():
    """마지막 한국 장 마감 배치의 단기 RS 순위 {ticker: rank} (ai_cache 만). 없으면 {}."""
    try:
        hit = D["ai_cache"].get(SHORT_RS_CACHE)
        return ((hit or (None,))[0] or {}).get("ranks") or {}
    except Exception:
        return {}


B3_REBAL_FLAG = "bot_v3_b3_rebalance_202612_{}"
B3_CANCEL_REASON = "B3 전략 개편 재판단 취소"
B3_TRIM_TOL = 1.15


def _set_ev(sig, **kw):
    ev = _ev_of(sig)
    ev.update(kw)
    sig.evidence_json = json.dumps(ev, ensure_ascii=False, default=str)


def b3_rebalance(market, data, strategies, short_rs, regime_above, as_of, deps=None, dry_run=False):
    """시장별 첫 장 마감 배치에서 1번 (ai_cache B3_REBAL_FLAG.format(market) 로 멱등, 계좌 리셋 없음).
    ① PENDING: B3 조건(지수 120일선 위 · 시장 5슬롯 · 한국 단기 RS 6위 안) 불충족이면 CANCELLED (B3_CANCEL_REASON)
    ② ACTIVE 한국: KOSPI < 120일선 → REGIME_EXIT · 단기 RS 순위 밖/20위 밖 → RS_EXIT, 아니면 보유
       (stop_price None · evidence path kr_short_rs · migrated_from b4_breakout)
    ③ ACTIVE 미국: S&P 500 < 120일선 → REGIME_EXIT · 종가 < 20일선 → MA20_EXIT, 아니면 보유
    ④ 청산분은 bot_trader.sync 로 계좌 매도, 남은 보유는 목표 비중(10% × 촉매 배수)의 1.15배를 넘으면 초과분 부분 매도.
    국면 자료가 없거나(한국) 단기 RS 자료가 RS_MIN_UNIVERSE 미만이면 표시 없이 건너뛴다 (다음 배치에서 재시도).
    → {'status': 'done'|'skipped'|'no_regime'|'no_rs'|'no_strategy', 'exits', 'held', 'cancelled', 'trimmed'}"""
    deps = deps or D
    db, A, S = deps["db"], deps["AiCache"], deps["AiSignal"]
    flag = B3_REBAL_FLAG.format(market)
    if A.query.filter_by(cache_key=flag).first():
        return {"status": "skipped"}
    b4 = {s["key"]: s for s in strategies if s["kind"] == "b4"}
    if not b4:
        return {"status": "no_strategy"}
    if regime_above is None:
        return {"status": "no_regime"}
    if market == "KR" and len(short_rs or {}) < RS_MIN_UNIVERSE:
        return {"status": "no_rs"}
    out = {"status": "done", "exits": [], "held": [], "cancelled": [], "trimmed": []}
    idx = INDEX_NAME.get(market, "지수")
    try:
        for key, st in b4.items():
            p = st["params"]
            ex, e, r = p.get("exit") or {}, p.get("entry") or {}, p.get("risk") or {}
            fee = p.get("fee_pct", 0.15)
            cap = int((r.get("market_max_positions") or {}).get(market, 5))
            lim_in = int((e.get("kr_short_rs") or {}).get("rs_rank_max", 6))
            lim_out = int(ex.get("kr_rs_exit_rank", 20))
            rows = (S.query.filter(S.strategy_key == key, S.market == market, S.status.in_(["PENDING", "ACTIVE"]))
                    .order_by(S.signal_date, S.id).all())
            kept = 0
            for sig in [x for x in rows if x.status == "ACTIVE"]:
                df = data.get(sig.ticker)
                rk = (short_rs.get(sig.ticker) or {}).get("short_rs_rank") if market == "KR" else None
                status = reason = None
                c = d = None
                if df is not None and not df.empty:
                    c, d = float(df["Close"].iloc[-1]), df.index[-1].date()
                    if sig.filled_date and d <= sig.filled_date:
                        c = None                                 # 체결 당일 봉은 판정하지 않는다
                if c is not None:
                    if regime_above is False:
                        status, reason = "REGIME_EXIT", f"B3 재판단 · {idx} 120일선 아래 → 청산"
                    elif market == "KR" and (rk is None or rk > lim_out):
                        status = "RS_EXIT"
                        reason = (f"B3 재판단 · 단기 RS {rk}위 > {lim_out}위" if rk is not None
                                  else f"B3 재판단 · 단기 RS 순위 밖")
                    elif market != "KR":
                        m = df["Close"].rolling(20).mean().iloc[-1]
                        if m == m and c < float(m):
                            status, reason = "MA20_EXIT", f"B3 재판단 · 종가 {c:,.2f} < MA20 {float(m):,.2f}"
                if status:
                    _close(sig, status, c, d, fee)
                    sig.status_reason = reason[:200]
                    out["exits"].append({"strategy": key, "ticker": sig.ticker, "status": status, "rank": rk})
                    continue
                kept += 1
                if market == "KR":
                    ev = _ev_of(sig)
                    sig.stop_price, sig.target_price, sig.rr = None, None, None
                    upd = {"path": "kr_short_rs", "regime": {"index": idx, "above_ma120": True}}
                    if ev.get("path") != "kr_short_rs":
                        upd["migrated_from"] = ev.get("path") or "b4_breakout"
                    z = short_rs.get(sig.ticker) or {}
                    upd.update({k: z.get(k) for k in ("short_rs_rank", "short_rs_pct", "short_rs_score", "turnover20")})
                    _set_ev(sig, **upd)
                out["held"].append({"strategy": key, "ticker": sig.ticker, "rank": rk})
            for sig in [x for x in rows if x.status == "PENDING"]:
                rk = (short_rs.get(sig.ticker) or {}).get("short_rs_rank") if market == "KR" else None
                why = None
                if regime_above is not True:
                    why = f"{idx} 120일선 아래"
                elif market == "KR" and (rk is None or rk > lim_in):
                    why = f"단기 RS {rk}위 > {lim_in}위" if rk is not None else "단기 RS 순위 밖"
                elif kept >= cap:
                    why = f"{market} {cap}슬롯 초과"
                if why:
                    sig.status, sig.status_reason = "CANCELLED", f"{B3_CANCEL_REASON} ({why})"[:200]
                    out["cancelled"].append({"strategy": key, "ticker": sig.ticker, "why": why})
                    continue
                kept += 1
                if market == "KR":
                    ev = _ev_of(sig)
                    sig.stop_price, sig.target_price, sig.rr = None, None, None
                    upd = {"path": "kr_short_rs", "regime": {"index": idx, "above_ma120": True}}
                    if ev.get("path") != "kr_short_rs":
                        upd["migrated_from"] = ev.get("path") or "b4_breakout"
                    z = short_rs.get(sig.ticker) or {}
                    upd.update({k: z.get(k) for k in ("short_rs_rank", "short_rs_pct", "short_rs_score", "turnover20")})
                    _set_ev(sig, **upd)
        if dry_run:
            db.session.rollback()
            return out
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    closes = _last_closes(data)
    if out["exits"] and deps.get("sync"):
        try:
            deps["sync"](closes)                                # 청산분 계좌 매도 (bot_trader.sync)
        except Exception as e:
            db.session.rollback()
            log(f"[B3] 재판단 청산 계좌 반영 실패 {market}: {e}")
    try:
        out["trimmed"] = _b3_trim(market, closes, b4, deps)
        db.session.add(A(cache_key=flag, ticker=None, cache_type="bot_reset",
                         payload_json=json.dumps({"at": datetime.utcnow().isoformat() + "Z", "as_of": str(as_of),
                                                  **{k: out[k] for k in ("exits", "held", "cancelled", "trimmed")}},
                                                 ensure_ascii=False, default=str), expires_at=None))
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    log(f"[B3] {market} 1회 재판단: 청산 {len(out['exits'])} · 보유 {len(out['held'])} · "
        f"대기 취소 {len(out['cancelled'])} · 부분 매도 {len(out['trimmed'])}")
    return out


def _b3_trim(market, closes, b4, deps):
    """B3 비중 조절: 이 시장 OPEN 포지션 중 평가 비중 > 목표(max_weight × 촉매 배수) × 1.15 인 것만 초과 수량 매도.
    목표 수량 = max(1, int(총자산(현지 통화) × 목표 비중 ÷ 종가)). 커밋은 호출한 쪽 (표시 행과 같은 커밋)."""
    import bots.bot_trader as bot_trader
    tdeps = getattr(bot_trader, "D", {}) or {}
    U = deps.get("User") or tdeps.get("User")
    H = deps.get("PaperHolding") or tdeps.get("PaperHolding")
    P = deps.get("BotPosition") or tdeps.get("BotPosition")
    T = deps.get("Transaction") or tdeps.get("Transaction")
    Sig, db = deps["AiSignal"], deps["db"]
    if not all((U, H, P, T)):
        return []
    try:
        fx = float((deps.get("fx") or tdeps.get("fx") or (lambda: 1350.0))() or 1350.0)
    except Exception:
        fx = 1350.0
    cur = "KRW" if market == "KR" else "USD"
    trimmed = []
    for key, st in b4.items():
        u = U.query.filter_by(provider="bot", provider_id=key).first()
        if not u:
            continue
        p = st["params"]
        mw = float((p.get("risk") or {}).get("max_weight", 0.10))
        fee = p.get("fee_pct", 0.15) / 100
        holds = {h.ticker: h for h in H.query.filter_by(user_id=u.id).all()}
        total = float(u.cash_balance or 0)
        for h in holds.values():
            px = closes.get(h.ticker) or h.purchase_price or 0
            total += float(px) * float(h.quantity or 0) * (fx if (h.currency or "KRW") == "USD" else 1.0)
        if total <= 0:
            continue
        for pos in P.query.filter(P.strategy_key == key, P.user_id == u.id, P.status == "OPEN", P.currency == cur).order_by(P.id).all():
            sig, hold = Sig.query.get(pos.signal_id), holds.get(pos.ticker)
            px = closes.get(pos.ticker)
            qty = int(pos.quantity or 0)
            if sig is None or hold is None or not px or qty < 2:
                continue
            rate = fx if cur == "USD" else 1.0
            target_w = mw * bot_trader.catalyst_mult(sig)
            if px * qty * rate / total <= target_w * B3_TRIM_TOL:
                continue
            target_qty = max(1, int(total / rate * target_w / px))
            sell = qty - target_qty
            if sell <= 0:
                continue
            amount_krw = px * sell * rate
            fee_krw = round(amount_krw * fee)
            proceeds = amount_krw - fee_krw
            buy_cost = float(pos.entry_price or hold.purchase_price) * sell * (pos.entry_fx or rate) * (1 + fee)
            pos.quantity = target_qty                              # status OPEN 유지
            hold.quantity = max(1, round(hold.quantity - sell, 6))
            u.cash_balance = (u.cash_balance or 0) + proceeds
            db.session.add(T(user_id=u.id, ticker=pos.ticker, name=hold.name or pos.ticker, type="sell", price=px,
                             quantity=sell, currency=cur, exchange_rate=rate, fee_krw=fee_krw, amount_krw=round(amount_krw),
                             realized_pnl_krw=round((px - hold.purchase_price) * sell * rate),
                             note=f"B3 비중 조절 부분 매도 (신호 #{sig.id})"))
            prev = _ev_of(sig).get("rebalance") or {}
            _set_ev(sig, rebalance={"at": datetime.utcnow().isoformat() + "Z", "kind": "b3_trim",
                                    "sold_qty": sell + int(prev.get("sold_qty") or 0), "remain_qty": target_qty,
                                    "price": px, "fx": rate, "fee": fee, "target_weight": round(target_w, 4),
                                    "proceeds_krw": round(proceeds + float(prev.get("proceeds_krw") or 0)),
                                    "cost_krw": round(buy_cost + float(prev.get("cost_krw") or 0)),
                                    "realized_pnl_krw": round(proceeds - buy_cost + float(prev.get("realized_pnl_krw") or 0))})
            trimmed.append({"strategy": key, "ticker": pos.ticker, "sold": sell, "remain": target_qty, "price": px,
                            "target_weight": round(target_w, 4), "proceeds_krw": round(proceeds)})
    return trimmed

def rotation_signals(st, market, as_of, rs, regime_above, data, names):
    """회전형 신규 신호 (PENDING · 다음 장 시가 체결). 지수 120일선 위일 때만.
    중장기 주도주: RS rs_rank_max(6)위 안 종목으로 시장 슬롯(market_max_positions) 채우기 (순위 순).
    코어-위성: 코어 ETF 1개(core_weight 25%) + 위성 RS rs_rank_max(4)위 안 종목으로 나머지 슬롯 (sat_weight 12.5%).
    → ([AiSignal], 정보 dict). DB 에 넣지는 않는다 (호출한 쪽이 add)."""
    S = D["AiSignal"]
    p = st["params"]
    e, r = p.get("entry") or {}, p.get("risk") or {}
    info = {"regime_above_ma120": regime_above, "picked": [], "why": None}
    if regime_above is not True:
        info["why"] = "지수 120일선 아래 — 신규 없음" if regime_above is False else "지수 국면 자료 없음 — 신규 보류"
        return [], info
    open_rows = S.query.filter(S.strategy_key == st["key"], S.status.in_(["PENDING", "ACTIVE"])).all()
    held_all = {x.ticker for x in open_rows}
    held_mkt = [x for x in open_rows if x.market == market]
    cap_m = int((r.get("market_max_positions") or {}).get(market, r.get("max_positions", 6)))
    room_total = int(r.get("max_positions", 6)) - len(open_rows)
    out = []

    def mk(t, name, role, weight, rank=None):
        df = data[t]
        close = float(df["Close"].iloc[-1])
        z = rs.get(t) or {}
        q = None if role == "core" else int(round(100 - (z.get("rs_pct") or 100)))
        idx = INDEX_NAME.get(market, "지수")
        if role == "core":
            reason = f"코어 지수 ETF · {idx} 120일선 위 · 비중 {weight * 100:g}% · {idx} 120일선 이탈 시 청산"
        elif role == "satellite":
            reason = f"위성 RS {rank}위 (상위 {z.get('rs_pct')}%) · {idx} 120일선 위 · 비중 {weight * 100:g}% · RS 15위 밖 · 120일선 이탈 시 청산"
        else:
            reason = f"주도주 RS {rank}위 (상위 {z.get('rs_pct')}%) · {idx} 120일선 위 · RS 15위 밖 · 120일선 이탈 시 청산"
        ev = {"strategy": st["key"], "path": {"core": "core_etf", "satellite": "rs_satellite"}.get(role, "rs_leader"),
              "role": role, "weight": weight, "rs_rank": z.get("rs_rank"), "rs_pct": z.get("rs_pct"), "rs_score": z.get("rs_score"),
              "regime": {"index": idx, "above_ma120": True}, "engine": "v2", "params": p}
        stamp_evidence(ev, market, t, name, df)
        return S(strategy_key=st["key"], ticker=t, name=name, market=market, side="BUY", signal_date=as_of,
                 price_at_signal=close, entry_price=close, target_price=None, stop_price=None, rr=None,
                 confidence=q, quant_score=q, reason=reason[:300],
                 evidence_json=json.dumps(ev, ensure_ascii=False, default=str), status="PENDING")

    def fresh(t):
        df = data.get(t)
        return df is not None and not df.empty and df.index[-1].date() == as_of

    sat_room = cap_m - len(held_mkt)
    if st["kind"] == "core":
        etf = (e.get("core") or {}).get(market)
        if etf and room_total > 0:
            if etf not in held_all:
                if fresh(etf):
                    out.append(mk(etf, (e.get("core_name") or {}).get(market) or etf, "core", float(e.get("core_weight", 0.25))))
                    sat_room -= 1
                else:
                    info["why"] = f"코어 ETF {etf} 오늘 일봉 없음"
                    sat_room -= 1                       # 코어 자리는 비워 둔다 (위성이 차지하지 않게)
        weight, role = float(e.get("sat_weight", 0.125)), "satellite"
    else:
        weight, role = float(r.get("max_weight", 0.17)), "leader"
    room = max(0, min(sat_room, room_total - len(out)))
    lim = int(e.get("rs_rank_max", 6))
    ranked = sorted((v["rs_rank"], t) for t, v in (rs or {}).items()
                    if v.get("rs_rank") is not None and v["rs_rank"] <= lim)
    for rk, t in ranked:
        if room <= 0:
            break
        if t in held_all or market_of(t) != market or not fresh(t):
            continue
        out.append(mk(t, names.get(t, t), role, weight, rk))
        room -= 1
    info["picked"] = [x.ticker for x in out]
    info["slots"] = {"market_cap": cap_m, "held_market": len(held_mkt), "held_total": len(open_rows)}
    return out, info


# ── 배치 본체 ──────────────────────────────────────────────────────────────────
def run_market(market, dry_run=False, tickers=None, data=None, vix=None, macro=None, fresh_macro=True,
               leading=None, bull=None, index_above="auto", now=None, rs=None, regime="auto", short_rs=None):
    """한 시장의 하루치 배치. data/tickers/vix/macro 를 넘기면 다운로드·조회 대신 사용(테스트용).
    fresh_macro=True(기본): 배치 시작 때 매크로 국면·선행지표를 캐시 대신 지금 1회 새로 받아 진입 조건에 쓴다 (실패하면 기존 캐시).
    rs / regime (v2 PR 3, 테스트용): {ticker: {rs_rank, rs_pct}} · 지수 120일선 위 여부. 기본은 TrendSetup DB · trend_setups 국면."""
    if not _RUN_LOCK.acquire(blocking=False):
        return {"ok": False, "error": "이미 실행 중"}
    t0 = time.time()
    try:
        S, db = D["AiSignal"], D["db"]
        strategies = load_strategies()
        all_strats = load_strategies(include_retired=True)      # 추적 · 추가 청산은 은퇴 전략의 남은 신호까지
        rls = [s for s in strategies if s["kind"] == "regime_ls"]     # PR 2 섹터 롱숏: 후보 · AI 평가 단계 밖, 마지막에 따로
        strategies = [s for s in strategies if s["kind"] != "regime_ls"]
        names = dict(universe(market))
        if tickers is None:
            tickers = list(names)
        external = data is not None          # 테스트처럼 데이터를 직접 넘긴 경우엔 날짜 검사 생략
        if data is None:
            data = download_daily(tickers)
        if not data:
            return {"ok": False, "error": "시세 데이터 없음"}
        if vix is None:
            try:
                vdf = download_daily(["^VIX"], period="6mo", chunk=1, pause=0)
                vix = float(vdf["^VIX"]["Close"].iloc[-1]) if "^VIX" in vdf else None
            except Exception:
                vix = None
        # 매크로 국면 + 선행지표 요약: 배치당 1회만 (종목별 중복 조회 없음, 실패하면 국면 연동 없이 기존 규칙)
        if macro is None and D.get("macro_ctx"):
            try:
                macro = D["macro_ctx"](market, force_refresh=fresh_macro) or {}
                rf = macro.get("refresh") or {}
                log(f"{market} 매크로 국면 {macro.get('label') or '중립'}({macro.get('regime') or 'neutral'}) · "
                    f"{rf.get('note') or ('강제 갱신' if fresh_macro else '캐시 사용')}")
            except Exception as e:
                log(f"매크로 국면 조회 실패: {e}")
                macro = {}
        macro = macro or {}
        data = _drop_unfinished_bar(market, data)
        feats = {}
        for t, df in data.items():
            try:
                feats[t] = compute_features(df)
                feats[t]["market"] = market_of(t)
            except Exception:
                pass
        if D.get("on_features") and not dry_run:
            try:
                D["on_features"](market, feats, data)          # 스크리너 스냅샷의 기술 지표 갱신
            except Exception as e:
                log(f"스크리너 반영 실패: {e}")
        as_of = max((x["date"] for x in feats.values()), default=None)
        # v2 PR 3: 코어-위성 코어 ETF 일봉 (유니버스 밖 — 후보 · 스크리너에는 넣지 않고 추적 · 계좌 평가에만 씀)
        core_set = set(core_tickers(all_strats, market))        # PR 2: 은퇴한 코어-위성의 남은 코어 보유도 추적
        miss = [t for t in core_set if t not in data]
        if miss and not external:
            try:
                data = dict(data, **_drop_unfinished_bar(market, download_daily(miss, chunk=len(miss), pause=0)))
            except Exception as e:
                log(f"코어 ETF 일봉 실패 {miss}: {e}")
        # PR 2 섹터 롱숏: 섹터 · 인버스 ETF + 대표 지수 · 인버스 기초지수 일봉 (유니버스 밖 — 후보 · RS 순위에는 안 넣음)
        if any(s["kind"] == "regime_ls" for s in all_strats):
            rls_set = set(bot_regime_ls.all_tickers(market))
            miss = [t for t in rls_set if t not in data]
            if miss and not external:
                try:
                    data = dict(data, **_drop_unfinished_bar(market, download_daily(miss, chunk=len(miss), pause=0)))
                except Exception as e:
                    log(f"섹터 롱숏 ETF 일봉 실패: {e}")
            core_set |= rls_set
        # v2 RS 순위 (on_features 훅이 방금 확정한 TrendSetup → 없으면 이 일봉으로 예비 계산) · 지수 120일선 국면
        v2_on = any(s["kind"] in V2_KINDS for s in strategies)
        rs_src = "param" if rs is not None else None
        if v2_on and rs is None:
            rs = _rs_from_db(market)
            rs_src = "db" if rs else None
            if not rs:
                rs, rs_src = local_rs(data, market, exclude=core_set), "local"
        rs = rs or {}
        if regime == "auto":
            regime = regime_above_ma120(market) if v2_on else None
        # sa-v210 B3: 한국 단기 RS (20일 60% + 5일 40%, 20일 평균 거래대금 100억↑) — 이미 받은 일봉만
        b4_on = any(s["kind"] == "b4" for s in strategies)
        if short_rs is None:
            short_rs = {}
            if b4_on and market == "KR":
                _k = ((next(s for s in strategies if s["kind"] == "b4")["params"].get("entry") or {}).get("kr_short_rs") or {})
                short_rs = local_short_rs(data, exclude=core_set, cfg=_k)
        # 주도 섹터 Top 2 (스냅샷을 방금 갱신했으므로 강제 재계산) · 강세장 Risk-Off 완화 — DB · 캐시만, 외부 호출 0
        if leading is None and D.get("leading"):
            try:
                leading = D["leading"](market, force=True) or []
            except Exception as e:
                db.session.rollback()
                log(f"주도 섹터 계산 실패: {e}")
        leading = leading or []
        if bull is None and D.get("bull"):
            try:
                bull = D["bull"](market, vix=vix) or {}
            except Exception as e:
                log(f"강세장 완화 판정 실패: {e}")
        bull = bull or {}
        macro = dict(macro, bull_override=bool(bull.get("on")))
        lead_by_sector = {z["sector"]: z for z in leading}
        # 세부 강세 테마 Top 2 (theme_universe 대표주 · 스냅샷 DB 만) — 주도 섹터 +6 과 max 로 1번만 (+4)
        lead_themes = []
        if D.get("leading_themes"):
            try:
                lead_themes = D["leading_themes"](market, force=True) or []
            except Exception as e:
                db.session.rollback()
                log(f"강세 테마 계산 실패: {e}")
        theme_by_t = market_regime.theme_by_ticker(lead_themes)
        # 중장기 추세(돈치안) 시장 필터: 대표 지수 종가 > MA20 (이미 조회된 지수 캐시만, 자료 없으면 신규 보류)
        has_trend = any(s["kind"] == "trend" for s in strategies)
        if index_above == "auto":
            index_above = index_above_ma20(market) if has_trend else None
        if leading or bull:
            log(f"{market} 주도 섹터 " + (" · ".join(f"{z['rank']}위 {z['name']} {z['ret_pct']:+.1f}%({z['basis']})" for z in leading) or "없음")
                + f" · 강세장 완화 {'적용' if bull.get('on') and macro.get('regime') == 'risk_off' else ('조건 충족(Risk-Off 아님)' if bull.get('on') else '미적용')} — {bull.get('reason') or '-'}")
        summary = {"market": market, "as_of": str(as_of), "tickers": len(feats), "vix": vix,
                   "macro": {k: macro.get(k) for k in ("regime", "label", "score", "line", "refresh")} if macro else None,
                   "macro_adjust": {}, "holds": {"earnings": 0, "macro": 0},
                   "tracked": 0, "candidates": {}, "rejected": {}, "signals": {}, "ai_calls_used": 0,
                   "leading": leading,
                   "bull_override": {"on": bool(bull.get("on")), "applied": bool(bull.get("on")) and macro.get("regime") == "risk_off",
                                     "reason": bull.get("reason"), "label": bull.get("label")},
                   "leading_hits": {},
                   "leading_themes": [{k: z.get(k) for k in ("rank", "id", "name", "ret20", "adv20_ratio")} for z in lead_themes],
                   "theme_hits": {},
                   "trend_states": 0, "trend_blocked": {}, "trend_bonus": {}, "trend_defense": [],
                   "trend_long": ({"index_above_ma20": index_above} if has_trend else None),
                   "v2": ({"regime_above_ma120": regime, "rs_source": rs_src, "rs_count": len(rs),
                           "short_rs_count": len(short_rs), "exits": [], "b3_exits": [], "rotation": {}} if v2_on else None)}

        # 1.5) 액면분할 반영 (하루 1회, 추적 전): yfinance 일봉은 분할을 반영한 값이라 신호·계좌가 분할 전 그대로면
        #      가짜 손절이 난다 → 신호 가격·봇 포지션·모의 보유를 먼저 맞춘다
        if not dry_run and not external and D.get("split_market"):
            try:
                sp = D["split_market"](market)
                if sp:
                    log(f"run {market}: 액면분할 반영 {sp}")
            except Exception as e:
                db.session.rollback()
                log(f"액면분할 점검 실패: {e}")

        # 1.6) 분할 의심 종목은 오늘 추적에서 뺀다: splits 가 아직 없는데 진입가 대비 -40% 이하이고
        #      가격 기록(수정주가 매수일 종가 · 분할 비율과 같은 갭)이 분할을 가리키면 가짜 손절이 날 수 있다 (최대 24시간)
        track_data = data
        if not dry_run and D.get("drop_decision"):
            skip = set()
            for r in S.query.filter(S.market == market, S.status == "ACTIVE").all():
                df, buy = data.get(r.ticker), (r.fill_price or r.entry_price)
                if df is None or df.empty or not buy:
                    continue
                last = float(df["Close"].iloc[-1])
                if last <= buy * 0.60:
                    ev = D["split_evidence"](r.ticker, buy, r.filled_date or r.signal_date) if D.get("split_evidence") else ("none", "", None)
                    if ev[0] == "none":
                        ev = D["split_evidence"](r.ticker, buy, r.filled_date or r.signal_date, df) if D.get("split_evidence") else ev
                    if ev[0] != "none":                     # strong(최대 6시간) · weak(최대 1시간)
                        verdict, why = D["drop_decision"]("batch", r.id, r.ticker, buy, r.filled_date or r.signal_date, last, df)
                        if verdict == "hold":
                            skip.add(r.ticker)
                            log(f"run {market}: {r.ticker} 분할 의심으로 오늘 추적 보류 — {why}")
            if skip:
                track_data = {k: v for k, v in data.items() if k not in skip}

        # 2) 사후 추적 (dry_run 이면 저장하지 않음)
        open_before = [r.id for r in S.query.filter(S.market == market, S.status.in_(["PENDING", "ACTIVE"])).all()]
        summary["tracked"] = track_signals(market, track_data, all_strats, commit=not dry_run)
        # 2.5) 시세 신선도 가드: 마지막 봉이 기대 거래일보다 2거래일 이상 늦은 종목은 후보 제외,
        #      절반 이상이면 외부 시세 장애로 보고 그날 신규 매수 중단 (보유 추적 · 청산은 위에서 이미 끝남)
        stale = set()
        if not external or now is not None:
            exp = bot_risk.expected_trading_day(market, now)
            stale = {t for t, x in feats.items() if bot_risk.is_stale_daily(x.get("date"), exp, market)}
            summary["stale"] = {"expected": str(exp) if exp else None, "count": len(stale), "total": len(feats)}
            if feats and len(stale) / len(feats) >= bot_risk.STALE_HALT_RATIO:
                why = f"시세 지연 {len(stale)}/{len(feats)}종목(기대 거래일 {exp}) — 외부 시세 장애로 신규 매수 중단"
                summary.update(ok=True, skipped=why, stale_halt=True, seconds=round(time.time() - t0, 1))
                log(f"run {market}: {why}")
                if dry_run:
                    db.session.rollback()
                else:
                    _stale_alert(market, exp, len(stale), len(feats))
                    _notify([], open_before)
                    summary["account"] = _sync_accounts(data)
                return summary
            if stale:
                log(f"run {market}: 시세 지연 종목 {len(stale)}개 후보 제외 (기대 거래일 {exp})")
        if not external and as_of != market_today(market):
            # 휴장일이거나 장중 수동 실행(오늘 봉 미완성) → 추적만 하고 신규 신호는 만들지 않음
            summary.update(ok=True, skipped="오늘 완성된 봉이 없음 (휴장일 또는 장 마감 전)",
                           seconds=round(time.time() - t0, 1))
            log(f"run {market}: 신규 신호 생략 — as_of={as_of}")
            if dry_run:
                db.session.rollback()
            else:
                _notify([], open_before)
                summary["account"] = _sync_accounts(data)
            return summary

        # 2.8) 한국 단기 RS 순위 저장 (/ai-bots 보유 '단기RS N위' 표시용 — ai_cache, 7일)
        if not dry_run and b4_on and market == "KR" and short_rs and D.get("ai_cache") is not None:
            try:
                D["ai_cache"].put(SHORT_RS_CACHE, None, "bot_short_rs",
                                  {"as_of": str(as_of), "ranks": {t: v.get("short_rs_rank") for t, v in short_rs.items()}},
                                  None, 7 * 86400)
            except Exception as e:
                log(f"[B3] 단기 RS 저장 실패: {e}")

        # 2.9) sa-v210 B3: 시장별 첫 배치 1회 — 무리셋 재판단 (대기 취소 · 청산 · 보유 이관) + 비중 조절 부분 매도
        if not dry_run and b4_on:
            try:
                rb = b3_rebalance(market, data, strategies, short_rs, regime, as_of)
                if rb.get("status") != "skipped":
                    summary["v2"]["b3_rebalance"] = rb
            except Exception as e:
                db.session.rollback()
                log(f"[B3] 1회 재판단 실패 {market}: {e}")

        # 3)~4) 공통 필터 + 정량 1차
        cooldown_from = datetime.utcnow() - timedelta(hours=COMMON["cooldown_hours"])
        recent = {(r.strategy_key, r.ticker) for r in
                  S.query.filter(S.market == market, S.created_at >= cooldown_from).all()}
        # 이미 대기·보유 중인 종목은 같은 봇이 다시 사지 않음 (물타기·중복 포지션 방지)
        recent |= {(r.strategy_key, r.ticker) for r in
                   S.query.filter(S.market == market, S.status.in_(["PENDING", "ACTIVE"])).all()}
        cand = {}          # ticker → [(strat, path, qscore, ev)]
        b4x = {}           # v2 B4 판정값 (ticker → feats + high20 · rs_*)
        liq_out, liq_floor = 0, bot_risk.min_turnover(market)
        # 추세 3상태 (trend_setups, 위 on_features 훅에서 오늘 일봉으로 확정된 값 · DB 1회). 없으면 {} → 기존 로직 그대로
        tmap = trend_state_map(market) if any(s["key"] in TREND_POLICY for s in strategies) else {}
        summary["trend_states"] = len(tmap)
        for t, x in feats.items():
            if x["date"] != as_of or t in stale:         # 오늘 봉이 없는 종목(거래정지 등) · 2거래일 이상 지연 시세
                continue
            if x["vol_ratio"] is None or x["vol_ratio"] < COMMON["vol_ratio_floor"]:
                continue
            # 최소 거래대금 (Phase 1): 최근 20거래일 평균 종가×거래량 < 국내 30억 · 미국 $5M → 슬리피지 위험, AI 예산 아낌
            if not bot_risk.liquidity_ok(data[t], market)[0]:
                liq_out += 1
                continue
            so = market_regime.sector_of(t)
            li = lead_by_sector.get(so[1]) if (so and so[0] == market) else None
            ti = theme_by_t.get(t.upper())
            tx = None
            for st in strategies:
                if (st["key"], t) in recent:
                    continue
                if st["kind"] in ROTATION_KINDS:            # v2 회전형은 아래 rotation 단계에서 따로
                    continue
                if st["kind"] == "b4":                       # v2 B4 쌍: 20일 고가 · RS 백분위 (주도 섹터 · 추세 보정 없음)
                    if regime is not True:                   # sa-v210 B3: 지수(KOSPI · S&P 500) 120일선 위일 때만 신규
                        continue
                    if t not in b4x:
                        b4x[t] = dict(x, high20=high20_of(data[t]), **{k: (rs.get(t) or {}).get(k) for k in ("rs_rank", "rs_pct", "rs_score")})
                        if market == "KR":
                            b4x[t].update({k: (short_rs.get(t) or {}).get(k)
                                           for k in ("short_rs_rank", "short_rs_pct", "short_rs_score", "turnover20")})
                    ok, path, qs, ev = quant_pass(st, b4x[t])
                    if ok:
                        cand.setdefault(t, []).append((st, path, qs, ev))
                    continue
                if st["kind"] == "trend":                    # 돈치안 값은 이 봇만 따로 (다른 봇 근거 데이터는 그대로)
                    if tx is None:
                        tx = dict(x, **trend_feats(data[t]), index_above_ma20=index_above)
                    ok, path, qs, ev = quant_pass(st, tx)
                    if ok:
                        cand.setdefault(t, []).append((st, path, qs, ev))
                    continue
                ok, path, qs, ev = quant_pass(st, x)
                ctrl = st["key"] in CONTROL_KEYS            # 대조군(기준선 정량)은 주도 섹터 보정 없음
                if not ok and not ctrl and li and st["key"] in market_regime.PULLBACK_BOTS:
                    pb, pev = market_regime.pullback_ok(x, li)
                    if pb:                                   # 주도 섹터 20일선 눌림목 (과매도까지 안 빠져도 심사 후보)
                        ok, path, qs, ev = True, "leading_pullback", market_regime.pullback_score(x), pev
                tblock, tb, tlabel = trend_policy(st["key"], tmap.get(t)) if tmap else (False, 0, None)
                if ok and tblock:                            # 하락 임박: 공격형 · 균형형 신규 차단
                    summary["trend_blocked"][st["key"]] = summary["trend_blocked"].get(st["key"], 0) + 1
                    summary["rejected"].setdefault(st["key"], []).append({"ticker": t, "why": TREND_BLOCK_WHY})
                    continue
                if ok and tb:                                # 추세 초입: 우선순위 가산 (신뢰도 · 정량 점수는 그대로)
                    ev = dict(ev, trend_entry=tlabel, trend_bonus=tb, trend_state=tmap[t][0], trend_days=tmap[t][1])
                    summary["trend_bonus"][st["key"]] = summary["trend_bonus"].get(st["key"], 0) + 1
                if ok:
                    if (li or ti) and not ctrl:              # max(주도 섹터 +6, 세부 강세 테마 +4) 1번만
                        qs = market_regime.combined_bonus(qs, li, ti)
                        if li:
                            ev = dict(ev, leading=li)
                            summary["leading_hits"][st["key"]] = summary["leading_hits"].get(st["key"], 0) + 1
                        if ti:
                            ev = dict(ev, leading_theme={k: ti.get(k) for k in ("rank", "id", "name", "ret20")})
                            summary["theme_hits"][st["key"]] = summary["theme_hits"].get(st["key"], 0) + 1
                    cand.setdefault(t, []).append((st, path, qs, ev))
        summary["liquidity_excluded"] = liq_out
        log(f"run {market}: 거래대금 필터 제외 {liq_out}종목 (최근 {bot_risk.TURNOVER_DAYS}일 평균 < "
            f"{liq_floor / 1e8:,.0f}억 원)" if market == "KR" else
            f"run {market}: 거래대금 필터 제외 {liq_out}종목 (최근 {bot_risk.TURNOVER_DAYS}일 평균 < ${liq_floor / 1e6:,.0f}M)")
        if b4_on and regime is not True:
            for st in strategies:
                if st["kind"] == "b4":
                    summary["rejected"].setdefault(st["key"], []).append(
                        {"ticker": "*", "why": f"{INDEX_NAME.get(market, '지수')} 120일선 " + ("아래 — 신규 없음" if regime is False else "국면 자료 없음 — 신규 보류")})
        for st in strategies:
            summary["candidates"][st["key"]] = sum(1 for v in cand.values() for c in v if c[0]["key"] == st["key"])

        # 5) 펀더멘탈: 정량 점수 높은 순으로 상한까지
        # 기존 봇 후보만으로 상위 40 (중장기 추세 후보가 끼어들어 기존 봇 후보를 밀어내지 않게).
        # 중장기 추세만 해당하는 종목은 펀더멘탈 조회(외부 호출) 없이 실적 블랙아웃(DB · 캐시)만 확인
        _base = [t for t in cand if any(c[0]["kind"] != "trend" for c in cand[t])]
        ranked = sorted(_base, key=lambda t: -max(c[2] + _tbonus(c[3]) for c in cand[t] if c[0]["kind"] != "trend"))[:COMMON["max_fund_candidates"]]
        trend_only = [t for t in cand if t not in ranked and any(c[0]["kind"] == "trend" for c in cand[t])]
        fund = {}
        for t in ranked:
            try:
                fund[t] = fundamentals(t, data[t])
            except Exception as e:
                log(f"{t} 펀더멘탈 실패: {e}")
                fund[t] = {}
            time.sleep(0.3)

        # 5.5) 실적 발표일 블랙아웃 (Phase 2): 스냅샷 next_earnings_date(DB) → 펀더멘탈의 실적일 → earnings 메모리 캐시
        #      (예정일 · 직전 발표일) 중 하나라도 D-3 ~ D+1 이면 신규 매수 보류. 외부 호출 0 (DB · 캐시만)
        snap_ed = {}
        if D.get("snapshot_earnings"):
            try:
                snap_ed = D["snapshot_earnings"](ranked + trend_only) or {}
            except Exception as e:
                db.session.rollback()
                log(f"스냅샷 실적일 조회 실패: {e}")
        blackout = {}
        for t in ranked + trend_only:
            fd0 = fund.setdefault(t, {})
            fd0["earnings_dates"] = [snap_ed.get(t), fd0.get("earnings_date")] + _peek_earnings_dates(t)
            b = bot_risk.earnings_blackout(fd0["earnings_dates"], as_of)
            if b:
                blackout[t] = b
        if blackout:
            from collections import Counter
            cnt = Counter(blackout.values())
            log(f"run {market}: 실적 블랙아웃 후보 {len(blackout)}종목 ({', '.join(f'{k} {v}' for k, v in sorted(cnt.items()))})")
        summary["earnings_blackout"] = blackout

        # 5.6) 중장기 추세 펀더멘털 안전망: 이미 받은 펀더멘탈 → 없으면 스크리너 스냅샷 점수 (DB 만, 외부 호출 0).
        #      다른 봇의 fund · 근거 데이터는 건드리지 않게 따로 둔다
        trend_ts = [t for t in ranked + trend_only if any(c[0]["kind"] == "trend" for c in cand[t])]
        snap_fs, tfund = {}, {}
        if trend_ts and D.get("snapshot_fund"):
            try:
                snap_fs = D["snapshot_fund"](trend_ts) or {}
            except Exception as e:
                db.session.rollback()
                log(f"스냅샷 펀더멘털 조회 실패: {e}")
        for t in trend_ts:
            tfund[t] = trend_fund_score((fund.get(t) or {}).get("fund_score"), snap_fs.get(t))

        # 6) AI 평가: 보유(ACTIVE) 종목 먼저, 그다음 AI 봇 후보 (종목당 1회 공유). 실적 블랙아웃 종목은 AI 예산을 쓰지 않음
        ai_keys = {s["key"] for s in strategies if s["use_ai"]}
        active = S.query.filter(S.market == market, S.status == "ACTIVE").all()
        need_ai = [s.ticker for s in active if s.strategy_key in ai_keys]
        need_ai += [t for t in ranked if any(c[0]["use_ai"] for c in cand[t]) and t not in blackout]
        seen, assess = set(), {}
        before = _budget_used(datetime.now(_tz("KR")).date())
        for t in need_ai:
            if t in seen or t not in feats:
                continue
            seen.add(t)
            if dry_run:
                continue
            news = _news_for(t)
            disc = []
            if D.get("recent_disclosures"):
                try:
                    disc = D["recent_disclosures"](t) or []          # 최근 14일 공시·내부자 (DB 만)
                except Exception:
                    db.session.rollback()
            a = get_or_create_assessment(t, names.get(t, t), as_of, b4x.get(t, feats[t]), fund.get(t), news, _ctx_line(market, t, macro, lead_by_sector, theme_by_t), disc)
            if a is not None:
                assess[t] = a
        summary["ai_calls_used"] = _budget_used(datetime.now(_tz("KR")).date()) - before
        summary["ai_budget_left"] = max(0, ai_budget_limit() - _budget_used(datetime.now(_tz("KR")).date()))

        summary["trend_defense"] = apply_extra_exits(active, feats, all_strats, assess, trend_map=tmap)
        if v2_on:                                       # v2 회전형 청산: 지수 120일선 이탈 · RS 15위 밖 (장 마감 종가)
            summary["v2"]["exits"] = rotation_exits(market, all_strats, rs, regime, data, as_of)
            summary["v2"]["b3_exits"] = b4_market_exits(market, all_strats, short_rs, regime, data, as_of)

        # 7) 봇별 최종 판정
        open_count, open_mkt = {}, {}
        for r in S.query.filter(S.status.in_(["PENDING", "ACTIVE"])).all():
            open_count[r.strategy_key] = open_count.get(r.strategy_key, 0) + 1
            if r.market == market:
                open_mkt[r.strategy_key] = open_mkt.get(r.strategy_key, 0) + 1
        proposals = {st["key"]: [] for st in strategies}
        eff = {}                                        # 봇별 유효 파라미터 (매크로 Risk-Off 면 AI 봇만 상향)
        for st in strategies:
            q, note, block = macro_adjust(st, macro)
            eff[st["key"]] = (dict(st, params=q), note, block)
            if note or block:
                summary["macro_adjust"][st["key"]] = block or note
                log(f"run {market}: {st['key']} {block or note}")
        blocked_logged = set()
        for t in ranked + trend_only:
            x, fd = feats[t], fund.get(t) or {}
            for st0, path, qs, ev in cand[t]:
                if t in trend_only and st0["kind"] != "trend":
                    continue                                # 상위 40 밖 종목의 기존 봇 후보는 예전처럼 심사하지 않음
                if st0["kind"] == "trend":
                    tf, tsrc = tfund.get(t, (None, None))
                    x = dict(feats[t], **trend_feats(data[t]), index_above_ma20=index_above, trend_fund=tf, trend_fund_src=tsrc)
                else:
                    x = b4x.get(t, feats[t]) if st0["kind"] == "b4" else feats[t]
                st, note, block = eff[st0["key"]]
                p = st["params"]
                if block:
                    summary["holds"]["macro"] += 1
                    if st["key"] not in blocked_logged:
                        blocked_logged.add(st["key"])
                        summary["rejected"].setdefault(st["key"], []).append({"ticker": "*", "why": block})
                    continue
                why = _final_check(st, path, x, fd, assess.get(t), vix, as_of)
                if why:
                    if why.startswith("실적"):
                        summary["holds"]["earnings"] += 1
                    elif note and "Risk-Off" in why:
                        summary["holds"]["macro"] += 1
                    summary["rejected"].setdefault(st["key"], []).append({"ticker": t, "why": why})
                    continue
                e, stop, target, rr, rej = plan_levels(st, path, x, fd)
                if rej:
                    summary["rejected"].setdefault(st["key"], []).append({"ticker": t, "why": rej})
                    continue
                a = assess.get(t)
                conf = round(0.6 * a.confidence + 0.4 * qs) if (st["use_ai"] and a and a.confidence is not None) else qs
                if st["use_ai"] and st["kind"] != "b4" and conf < p["ai_conf_min"]:   # b4 AI 는 Veto 만 (무촉매 돌파 = 0.75x 로 통과)
                    raised = p["ai_conf_min"] > st0["params"]["ai_conf_min"]
                    if raised and conf >= st0["params"]["ai_conf_min"]:
                        summary["holds"]["macro"] += 1          # 평소 기준이면 통과했을 신호
                    summary["rejected"].setdefault(st["key"], []).append(
                        {"ticker": t, "why": f"신뢰도 {conf} < {p['ai_conf_min']}" + (f" (Risk-Off 상향 {st0['params']['ai_conf_min']}→{p['ai_conf_min']})" if raised else "")})
                    continue
                proposals[st["key"]].append(dict(t=t, st=st, path=path, qs=qs, ev=ev, x=x, fd=fd, a=a,
                                                 e=e, stop=stop, target=target, rr=rr, conf=conf))
        created, new_objs = [], []
        for st in strategies:
            r = st["params"]["risk"]
            if st["kind"] in ROTATION_KINDS:            # v2 회전형: RS 순위 · 120일선 국면으로 빈 슬롯 채우기
                objs, info = rotation_signals(st, market, as_of, rs, regime, data, names)
                summary["v2"]["rotation"][st["key"]] = info
                for sig in objs:
                    if not dry_run:
                        db.session.add(sig)
                        new_objs.append(sig)
                    created.append((st["key"], sig.ticker))
                summary["signals"][st["key"]] = [t for k, t in created if k == st["key"]]
                continue
            slots = max(0, min(market_slots(st, market, as_of), r["max_positions"] - open_count.get(st["key"], 0)))
            mmp = r.get("market_max_positions") or {}
            if st["kind"] == "b4" and mmp.get(market) is not None:     # sa-v210 B3: 시장별 5슬롯
                slots = max(0, min(slots, int(mmp[market]) - open_mkt.get(st["key"], 0)))
            dl = None
            if r.get("daily_loss_limit_pct") is None:      # v2 전략: 하루 손실 한도 없음 (MDD 킬 스위치만)
                dl = 0.0
            elif D.get("day_change"):
                try:
                    dl = D["day_change"](st["key"], _last_closes(data))       # 실제 봇 계좌 자산 변화
                except Exception as e:
                    log(f"계좌 손익 계산 실패 {st['key']}: {e}")
            if dl is None:
                dl = day_loss_pct(st["key"], st, data, as_of)                 # 계좌가 없을 때만 근사치
            if r.get("daily_loss_limit_pct") is not None:
                summary.setdefault("day_pnl_pct", {})[st["key"]] = dl
            if r.get("daily_loss_limit_pct") is not None and dl <= -r["daily_loss_limit_pct"]:
                if proposals[st["key"]]:
                    summary["rejected"].setdefault(st["key"], []).append(
                        {"ticker": "*", "why": f"오늘 손실 {dl}% ≤ -{r['daily_loss_limit_pct']}% → 신규 매수 중단"})
                slots = 0
            if st["kind"] == "trend":                        # 중장기 추세: 펀더멘털 높은 순 (우량주 우선)
                picks = sorted(proposals[st["key"]], key=lambda z: trend_priority(z["x"].get("trend_fund"), z["conf"]))[:slots]
            elif st["kind"] == "b4" and market == "KR":      # B3 한국: 단기 RS 순위 순
                picks = sorted(proposals[st["key"]], key=lambda z: (z["x"].get("short_rs_rank") or 999, z["t"]))[:slots]
            elif st["kind"] == "b4":                         # PR 1 미국 B4: 공격형 · 기준선 같은 순서 — AI 신뢰도 섞기 전 정량 RS · 점수 순
                picks = sorted(proposals[st["key"]], key=b4_us_order)[:slots]
            else:
                picks = sorted(proposals[st["key"]], key=lambda z: (-(z["conf"] + _tbonus(z["ev"])), -(z["rr"] or 0)))[:slots]
            for z in picks:
                sig = S(strategy_key=st["key"], ticker=z["t"], name=names.get(z["t"], z["t"]), market=market,
                        side="BUY", signal_date=as_of, price_at_signal=z["x"]["close"], entry_price=z["e"],
                        target_price=(round(z["target"], 4) if z["target"] is not None else None),
                        stop_price=(round(z["stop"], 4) if z["stop"] is not None else None),
                        rr=(round(z["rr"], 2) if z["rr"] is not None else None),
                        confidence=int(z["conf"]), quant_score=int(z["qs"]),
                        assessment_id=(z["a"].id if (st["use_ai"] and z["a"]) else None),
                        reason=_one_line(st, z),
                        evidence_json=json.dumps(stamp_evidence(_evidence(st, z), market, z["t"], names.get(z["t"], z["t"]),
                                                                data.get(z["t"]),
                                                                (getattr(z["a"], "model_used", None) if (st["use_ai"] and z["a"]) else None)),
                                                 ensure_ascii=False, default=str),
                        status="PENDING")
                if not dry_run:
                    db.session.add(sig)
                    new_objs.append(sig)
                created.append((st["key"], z["t"]))
            summary["signals"][st["key"]] = [t for k, t in created if k == st["key"]]
            dropped = len(proposals[st["key"]]) - len(picks)
            if dropped > 0:
                summary["rejected"].setdefault(st["key"], []).append({"ticker": "*", "why": f"하루 신규·최대 보유 제한으로 {dropped}건 보류"})
        if rls and not dry_run:                         # 섹터 롱숏의 ai_cache 저장(별도 세션)이 SQLite 쓰기 잠금에 막히지 않게 먼저 확정
            db.session.commit()
        for st in rls:                                  # PR 2 섹터 롱숏 (AI): 레짐 판정 · 장 마감 청산 · 신규 (스퀴즈 심판 하루 1회)
            try:
                objs, info = bot_regime_ls.run(market, data, as_of, st, vix=vix, macro=macro, dry_run=dry_run)
            except Exception as e:
                log(f"섹터 롱숏 실패 {market}: {e}")
                try:
                    db.session.rollback()               # 실패한 쓰기로 세션이 오염되면 이후 배치 저장까지 실패하므로 되돌림
                except Exception:
                    pass
                objs, info = [], {"error": str(e)[:200]}
            summary.setdefault("regime_ls", {})[st["key"]] = info
            for sig in objs:
                if not dry_run:
                    db.session.add(sig)
                    new_objs.append(sig)
                created.append((st["key"], sig.ticker))
            summary.setdefault("signals", {})[st["key"]] = [t for k, t in created if k == st["key"]]
        if dry_run:
            db.session.rollback()
        else:
            db.session.commit()
        summary["seconds"] = round(time.time() - t0, 1)
        summary["ok"] = True
        log(f"run {market} as_of={as_of} tickers={len(feats)} signals={sum(len(v) for v in summary['signals'].values())} "
            f"ai_calls={summary['ai_calls_used']} {summary['seconds']}s")
        if not dry_run:
            summary["notified"] = _notify(new_objs, open_before)
            summary["account"] = _sync_accounts(data)
            D["ai_cache"].put(f"bot_run:{market}:{as_of}", None, "bot_run", json.loads(json.dumps(summary, default=str)),
                              None, 30 * 86400)
            if D.get("roi_batch"):                      # Phase 4: AI ROI 실증 표본 · 스냅샷 (배치 일봉 재사용, AI · 외부 호출 0)
                try:
                    D["roi_batch"](market, data)
                except Exception as e:
                    db.session.rollback()
                    log(f"ROI 스냅샷 실패: {e}")
        return summary
    finally:
        _RUN_LOCK.release()


def market_new_caps(st):
    """하루 신규 매수 상한의 시장별 배분. 한국장이 먼저 끝나므로 한국은 '전체 - 1'까지만 써서
    미국 몫을 최소 1건 남긴다 (3건 → 한국 2·미국 1~3, 2건 → 한국 1·미국 1~2).
    params.risk.market_max_new = {"KR": n, "US": n} 로 바꿀 수 있다."""
    r = st["params"]["risk"]
    total = r["max_new_per_day"]
    caps = {"KR": max(1, total - 1), "US": total}
    mmn = r.get("market_max_new") or {}
    caps.update(mmn)
    if r.get("market_max_positions") and mmn:     # sa-v210 B3: 한 · 미 슬롯이 분리된 전략은 시장별 상한만 (합계 = 시장별 합)
        total = sum(int(v) for v in caps.values())
    return total, caps


def market_slots(st, market, as_of):
    """오늘(as_of) 이 시장에서 더 만들 수 있는 신규 신호 수 = min(시장 상한 - 시장 사용, 전체 상한 - 전체 사용)."""
    S = D["AiSignal"]
    total, caps = market_new_caps(st)
    q = S.query.filter(S.strategy_key == st["key"], S.signal_date == as_of)
    used_all = q.count()
    used_mkt = q.filter(S.market == market).count()
    return max(0, min(caps.get(market, total) - used_mkt, total - used_all))


def _last_closes(data):
    return {t: float(df["Close"].iloc[-1]) for t, df in data.items() if len(df)}


def _sync_accounts(data=None, prices=None):
    """신호 상태를 봇 계좌에 반영(매수·매도)하고 오늘 자산 스냅샷을 남긴다. 실패해도 배치는 계속."""
    if not D.get("sync"):
        return None
    try:
        px = dict(prices or {})
        if data:
            px.update(_last_closes(data))
        res = D["sync"](px)
        D["snapshot"](px)
        return res
    except Exception as e:
        D["db"].session.rollback()
        log(f"계좌 동기화 실패: {e}")
        return {"error": str(e)[:200]}


def _stale_alert(market, exp, n, total):
    """외부 시세 장애 경고 — 시장 · 기대 거래일당 1회 (ai_cache 표시)."""
    key = f"bot_stale_alert:{market}:{exp}"
    try:
        if D["ai_cache"].get(key, use_mem=False):
            return False
        D["ai_cache"].put(key, None, "bot_stale_alert", {"n": n, "total": total}, None, 3 * 86400, use_mem=False)
        if D.get("alert_owner"):
            D["alert_owner"](f"⚠️ {market} 시세 지연 — AI 봇 신규 매수 중단",
                             f"{total}종목 중 {n}종목의 일봉이 {exp} 기준 2거래일 이상 늦어요. 외부 시세 장애로 보고 오늘 신규 매수를 멈췄어요 "
                             f"(보유 종목 손절·익절은 그대로).", f"bot-stale-{market}-{exp}")
        return True
    except Exception as e:
        D["db"].session.rollback()
        log(f"시세 지연 알림 실패: {e}")
        return False


def _notify(new_objs, open_before_ids):
    """새 신호 + 이번 배치에서 청산·취소된 신호를 알림 모듈로 넘긴다. 알림 실패는 배치에 영향 없음."""
    fn = D.get("notify")
    if not fn:
        return 0
    S = D["AiSignal"]
    closed = (S.query.filter(S.id.in_(open_before_ids), S.status.in_(list(FINAL_STATUSES) + list(UNFILLED_STATUSES))).all()
              if open_before_ids else [])
    closed = _drop_unfilled_exits(closed)
    return fn(new_objs, closed)


def _drop_unfilled_exits(closed):
    """계좌 미체결(BotPosition SKIPPED — 리스크 가드로 실제 매수 안 함) 신호의 청산(FINAL_STATUSES) 알림은 뺀다.
    실제 매수(OPEN · CLOSED) · 포지션 행 없음 · 진입 전 취소(UNFILLED_STATUSES)는 그대로. 조회 실패면 원래 목록."""
    P = D.get("BotPosition")
    fin = [s.id for s in closed if s.status in FINAL_STATUSES]
    if not P or not fin:
        return closed
    try:
        skipped = {r[0] for r in P.query.with_entities(P.signal_id)
                   .filter(P.signal_id.in_(fin), P.status == "SKIPPED").all()}
    except Exception as e:
        log(f"미체결 알림 필터 실패: {e}")
        return closed
    return [s for s in closed if not (s.status in FINAL_STATUSES and s.id in skipped)]


def _drop_unfinished_bar(market, data):
    """장 마감 전(현지 시각이 배치 시각 이전)에 돌리면 오늘 봉은 아직 미완성이라 뺀다."""
    now = datetime.now(_tz(market))
    ra = run_after(market, now.date())
    if ra is None or (now.hour, now.minute) >= ra:            # 휴장·주말이면 오늘 봉 자체가 없음
        return data
    today = now.date()
    return {t: (df[df.index.date < today] if len(df) and df.index[-1].date() == today else df)
            for t, df in data.items()}


def day_loss_pct(strategy_key, st, data, as_of):
    """하루 손실 한도 판정용 근사치(%): 봇 자산 대비 오늘 손익 = Σ(포지션 비중 × 오늘 등락).
    보유 중이거나 오늘 청산된 신호만 본다. 봇 실계좌(Step 3)가 생기면 실제 자산 변화로 바꾼다."""
    S = D["AiSignal"]
    w = st["params"]["risk"]["max_weight"]
    total = 0.0
    rows = S.query.filter(S.strategy_key == strategy_key, S.fill_price.isnot(None),
                          (S.status == "ACTIVE") | (S.exit_date == as_of)).all()
    for r in rows:
        df = data.get(r.ticker)
        if df is None or df.empty or df.index[-1].date() != as_of:
            continue
        base = r.fill_price if r.filled_date == as_of else (float(df["Close"].iloc[-2]) if len(df) > 1 else None)
        end = r.exit_price if (r.exit_date == as_of and r.exit_price) else float(df["Close"].iloc[-1])
        if base:
            total += w * (end / base - 1) * 100
    return round(total, 2)


def _news_for(ticker):
    try:
        if market_of(ticker) == "KR":
            return D["fetch_kr_news"](ticker.split(".")[0]) or []
        import yfinance as yf
        return D["fetch_news"](yf.Ticker(ticker)) or []
    except Exception:
        return []


def _peek_earnings_dates(ticker):
    """earnings 메모리 캐시만 (네트워크 없음) → [다음 예정일, 직전 발표일] (D+1 판정용). 없으면 빈 목록."""
    fn = D.get("earnings_peek")
    if not fn:
        return []
    try:
        r = fn(ticker) or {}
    except Exception:
        return []
    if not r.get("available"):
        return []
    n = r.get("next_earnings") or {}
    last = next((h.get("report_date") for h in reversed(r.get("history") or []) if h.get("report_date")), None)
    return [n.get("date_kst") or n.get("date"), last]


def _final_check(st, path, x, fd, a, vix, as_of):
    """펀더멘탈·실적일·VIX·AI 조건. 통과면 None, 아니면 사유."""
    p = st["params"]
    # 실적 발표일 블랙아웃 D-3 ~ D+1 (Phase 2). 후보 날짜: 스냅샷 · 펀더멘탈 실적일 · earnings 캐시(예정 · 직전).
    # 한국 종목 실적일(8단계)은 대조군(기준선 정량)에 적용하지 않음 — 미국 종목 실적일 필터는 예전처럼 모든 봇 공통
    kr_control = st["key"] in CONTROL_KEYS and st["kind"] not in V2_KINDS and x.get("market", "") == "KR"   # v2 B4 쌍은 동일 적용
    if not kr_control:
        b = bot_risk.earnings_blackout(fd.get("earnings_dates") or [fd.get("earnings_date")], as_of,
                                       before=COMMON["earnings_block_days"])
        if b:
            return f"실적 블랙아웃 {b}"
    fs = fd.get("fund_score")
    if st["kind"] == "trend":                        # 펀더멘털 안전망: 점수가 있고 45 미만이면 부실주로 제외
        need = (p.get("entry") or {}).get("fund_min", TREND_FUND_MIN)
        tf = x.get("trend_fund")
        if trend_fund_gate(tf, need) is False:
            return f"펀더멘탈 {tf:g} < {need} (부실주 안전망)"
    if st["kind"] == "swing":
        need = p["rebound"]["fund_min"] if path == "rebound" else p["fund_min"]
        if fs is None or fs < need:
            base = (p.get("_base_fund") or {}).get(path)
            # 평소 기준은 넘는데 Risk-Off 상향 때문에 걸린 경우만 표시 (실행 로그 '국면 보류' 집계에도 쓰임)
            return f"펀더멘탈 {fs} < {need}" + (f" (Risk-Off 상향 {base}→{need})" if base is not None and fs is not None and base <= fs < need else "")
    if st["kind"] == "value":
        if fs is None or fs < p["fund_min"]:
            return f"펀더멘탈 {fs} < {p['fund_min']}"
        refs = value_refs(fd)
        if not refs:
            return "상승 여력 확인 불가 (애널리스트 목표가·신뢰할 만한 DCF 없음)"
        up = (max(refs) / x["close"] - 1) * 100
        if up < p["upside_min_pct"]:
            return f"상승 여력 {round(up, 1)}% < {p['upside_min_pct']}%"
        if vix is not None and vix >= p["vix_max"]:
            return f"VIX {vix:.1f} ≥ {p['vix_max']} (신규 진입 보류)"
    if st["use_ai"]:
        if a is None:
            return "AI 평가 없음 (예산 초과 또는 실패)"
        if st["kind"] == "b4":                       # v2 공격형 모멘텀 (AI): Veto(치명적 함정)만 기각 — 과열 · 밸류 · 신뢰도 컷 없음
            vm = assessment_veto(a)
            if vm["veto"]:
                return f"AI Veto ({vm['veto_code']})" + (f" · {a.summary}" if a.summary else "")
            return None
        if a.verdict == "reject" or a.fatal_risk:
            return "AI 거부 / 치명적 악재"
        if st["kind"] == "value" and a.structural_risk:
            return "AI 구조적 악재"
        if st["kind"] == "momentum" and p["entry"].get("require_catalyst") and not a.catalyst:
            return "AI 단기 호재 미확인"
    return None


def _ctx_line(market, ticker, macro, lead_by_sector, theme_by_t=None):
    """AI 검증 프롬프트 [시장 국면] 줄: 매크로 1줄 + 강세장 완화 + 주도 섹터 소속이면 '현재 KR 시장 주도 섹터 1위(반도체 · +8.2%)'."""
    parts = [macro.get("line")] if macro.get("line") else []
    if macro.get("bull_override") and macro.get("regime") == "risk_off":
        parts.append(f"{market_regime.BULL_LABEL}(대표 지수 20일선 위 · 5거래일 상승 · VIX 28 미만)")
    so = market_regime.sector_of(ticker)
    li = lead_by_sector.get(so[1]) if (so and so[0] == market) else None
    if li:
        parts.append(market_regime.leading_line(market, li))
    ti = (theme_by_t or {}).get((ticker or "").upper())
    if ti:                                               # 대분류 주도 섹터가 아니어도 세부 강세 테마면 1줄
        parts.append(market_regime.theme_line(ti))
    tl = theme_line(ticker)
    if tl:
        parts.append(tl)
    return " · ".join(parts) or None


def theme_line(ticker):
    """소속 테마 뉴스가 평소 2.5배 이상 급증이면 1줄 (analysis.theme_news.prompt_line — DB 캐시만, AI 호출 0)."""
    f = D.get("theme_line")
    if not f:
        return None
    try:
        return f(ticker)
    except Exception:
        return None


def _tbonus(ev):
    """후보 근거의 추세 초입 우선순위 가산 (없으면 0)."""
    return (ev or {}).get("trend_bonus", 0) if isinstance(ev, dict) else 0


def _one_line(st, z):
    a = z["a"] if st["use_ai"] else None
    path = {"momentum": "모멘텀", "breakout": "추세 돌파", "rebound": "과매도 반등", "value_rebound": "가치 반등",
            "leading_pullback": "주도 섹터 눌림목", "donchian_breakout": "55일 신고가 돌파"}.get(z["path"], z["path"])
    if z["path"] == "kr_short_rs":                  # sa-v210 B3 한국: 단기 RS Top 6
        x = z["x"]
        tail = f" · {a.summary}" if (a and a.summary) else ""
        to = x.get("turnover20")
        return (f"한국 단기RS {x.get('short_rs_rank') or '-'}위 (20일 60% + 5일 40%) · 20일 거래대금 "
                f"{(to or 0) / 1e8:,.0f}억 · KOSPI 120일선 위 · RS 20위 밖 · 120일선 이탈 시 청산 (장중 손절 없음){tail}")[:300]
    if z["path"] == "b4_breakout":                  # v2 B4: 20일 고가 돌파 + RS 상위 15% (목표가 없음)
        x = z["x"]
        tail = f" · {a.summary}" if (a and a.summary) else ""
        rp = x.get("rs_pct")
        return (f"20일 고가 돌파 · RS {x.get('rs_rank') or '-'}위 (상위 {rp if rp is not None else '-'}%) · "
                f"손절 -7% · +15% 뒤 고점 -10% 트레일링 · 20일선 이탈 시 청산{tail}")[:300]
    if z.get("target") is None:                     # 중장기 추세: 목표가 · 손익비 없음
        tf = z["x"].get("trend_fund")
        ft = f"펀더멘털 {tf:g}점" if tf is not None else "펀더멘털 자료 없음"
        return f"{path} · 거래량 {z['x'].get('vol_ratio') or 0:.1f}배 · {ft} · 손절 -7% · 20일 저점 이탈 시 청산"[:300]
    tail = f" · {a.summary}" if (a and a.summary) else ""
    te = (z.get("ev") or {}).get("trend_entry") if isinstance(z.get("ev"), dict) else None
    if te:
        path = f"{path} · {te}"
    return f"{path} · 손익비 {z['rr']:.1f} · RSI {z['x']['rsi']:.0f}{tail}"[:300]


def _evidence(st, z):
    x = {k: (round(v, 4) if isinstance(v, float) else v) for k, v in z["x"].items()}
    return {"strategy": st["key"], "path": z["path"], "features": x, "quant": z["ev"], "quant_score": z["qs"],
            "fundamentals": {k: v for k, v in (z["fd"] or {}).items() if k != "info"},
            "ai": ({"id": z["a"].id, "confidence": z["a"].confidence, "verdict": z["a"].verdict,
                    "summary": z["a"].summary} if (st["use_ai"] and z["a"]) else None),
            "levels": {"entry": z["e"], "stop": z["stop"], "target": z["target"], "rr": z["rr"]},
            "params": st["params"],
            **(_b3_evidence(st, z) if st["kind"] == "b4" else {}),
            **(_veto_evidence(z["a"]) if (st["use_ai"] and st["kind"] == "b4" and z["a"]) else {})}


def _b3_evidence(st, z):
    """sa-v210 B3: 시장 국면 + 한국 단기 RS 값 (evidence 최상위 — 화면 · 리포트 · 재판단에서 바로 읽음)."""
    x = z["x"]
    mk = x.get("market") or market_of(z["t"])
    out = {"regime": {"index": INDEX_NAME.get(mk, "지수"), "above_ma120": True}}
    if z["path"] == "kr_short_rs":
        out.update({k: x.get(k) for k in ("short_rs_rank", "short_rs_pct", "short_rs_score", "turnover20")})
    return out


def _veto_evidence(a):
    """공격형 모멘텀 (AI) 신호 evidence: ai_veto · catalyst_grade · size_mult(0.75 / 1.0 / 1.25 → bot_trader 비중) · bull/bear."""
    vm = assessment_veto(a)
    return {"ai_veto": False, "catalyst_grade": vm["catalyst_grade"], "size_mult": vm["size_mult"],
            "bull_case": vm["bull_case"], "bear_case": vm["bear_case"]}


# ── 스케줄러 (장 마감 후 하루 1회, 여러 프로세스여도 한 곳만 실행) ──────────────────
RUN_AFTER = {"KR": (15, 45), "US": (16, 30)}     # 각 시장 현지 시각 (평소). 실제 시각은 run_after(): 그날 마감 + 아래 간격
RUN_AFTER_GAP = {"KR": 15, "US": 30}             # 마감 뒤 몇 분 후 배치 (미국 조기폐장 13:00 → 13:30, 한국 수능일 16:30 → 16:45)


def run_after(market, d):
    """그날 장 마감 배치 시각 (시, 분). 휴장·주말이면 None."""
    w = market_hours.session_window(market, d)
    if not w:
        return None
    t = w[1][0] * 60 + w[1][1] + RUN_AFTER_GAP[market]
    return (t // 60, t % 60)


def _claim(market, day):
    """DB 유니크 키로 '오늘 이 시장 배치'를 선점. 이미 누가 했으면 False."""
    Model, db = D["AiCache"], D["db"]
    try:
        db.session.add(Model(cache_key=f"bot_lock:{market}:{day.isoformat()}", ticker=None, cache_type="bot_lock",
                             payload_json="{}", created_at=datetime.utcnow(),
                             expires_at=datetime.utcnow() + timedelta(days=3)))
        db.session.commit()
        return True
    except Exception:
        db.session.rollback()
        return False


SESSION = {"KR": ((9, 0), (15, 30)), "US": ((9, 30), (16, 0))}
INTRADAY_EVERY = 300          # 장중 체크 간격(초)


def in_session(market, now=None):
    """정규장 중인지 (휴장일 False · 미국 조기폐장일 13:00 ET 마감 · market_hours.session_window)."""
    now = now or datetime.now(_tz(market))
    w = market_hours.session_window(market, now.date())
    return bool(w) and w[0] <= (now.hour, now.minute) < w[1]


def download_intraday(tickers, market):
    """오늘(시장 날짜) 5분봉 → {ticker: (시가, 고가, 저가, 현재가, 날짜)}. 오늘 봉이 없으면 빠진다.
    Yahoo 장중 시세는 시장에 따라 15~20분 늦을 수 있다."""
    import yfinance as yf
    if not tickers:
        return {}
    tz = _tz(market)
    today = datetime.now(tz).date()
    out = {}
    for i in range(0, len(tickers), 40):
        part = tickers[i:i + 40]
        try:
            raw = yf.download(part, period="2d", interval="5m", group_by="ticker", auto_adjust=False,
                              threads=True, progress=False)
        except Exception as e:
            log(f"intraday 다운로드 실패: {e}")
            continue
        for t in part:
            try:
                df = (raw[t] if isinstance(raw.columns, pd.MultiIndex) else raw)[["Open", "High", "Low", "Close"]].dropna()
                idx = df.index.tz_convert(tz) if df.index.tz is not None else df.index.tz_localize(tz)
                df = df[idx.date == today]
                if len(df):
                    out[t] = (float(df["Open"].iloc[0]), float(df["High"].max()), float(df["Low"].min()),
                              float(df["Close"].iloc[-1]), today)
            except Exception:
                pass
    return out


def overlay_live(quotes, tickers, pending, market):
    """토스 실시간 현재가(200종목 묶음, 공용 20초 캐시)를 Yahoo 5분봉 위에 덮어쓴다.
    현재가 = 토스, 고가·저가는 토스 가격까지 넓힌다 → Yahoo 15~20분 지연 없이 손절·익절 판정.
    Yahoo 에 오늘 봉이 없는 종목은 보유(ACTIVE) 신호만 토스 가격 한 점으로 판정한다(체결 대기 신호는 시가가 필요해 건너뜀)."""
    try:
        import services.toss_api as toss_api
        got = toss_api.get_prices_cached(tickers)
    except Exception as e:
        log(f"intraday 토스 시세 실패: {e}")
        return quotes
    if not got:
        return quotes
    out = dict(quotes)
    today = datetime.now(_tz(market)).date()
    for t, info in got.items():
        p = info.get("price")
        if not p:
            continue
        p = float(p)
        if t in out:
            o, h, l, c, day = out[t]
            if day == today:
                out[t] = (o, max(h, p), min(l, p), p, day)
        elif t not in pending:
            out[t] = (p, p, p, p, today)
    return out


# ── 체결 대기(PENDING) 신호 전용: 오늘 정규장 시가를 지연 없이 확보 ─────────────────────────────
# Yahoo 5분봉은 15~20분 늦고 한국 우선주(00680K.KS 등)는 아예 빠지기도 해 체결이 장 마감 배치까지 밀렸다.
# 우선순위  KR: 네이버 실시간(KRX 공식 openPrice) → 토스 1분봉(09:00 KST 이후 첫 봉) → Yahoo 5분봉
#           US: 토스 1분봉(09:30 ET 이후 첫 봉) + 토스 실시간 현재가 → Yahoo 5분봉
# 끝내 못 구한 종목은 기존처럼 장 마감 배치(track_signals)가 일봉 시가로 처리한다.
_NAVER_H = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                          "Chrome/124.0.0.0 Safari/537.36", "Referer": "https://finance.naver.com/"}
PENDING_MINUTE_PAGES = 4        # 토스 1분봉 최대 페이지(200봉씩). 오늘 개장 전 봉까지 닿아야 '첫 봉 = 시가'를 믿는다


def _num_comma(v):
    """'193,200' 같은 쉼표 숫자 → float (기존 _num 은 NaN 처리용이라 이름을 나눔)."""
    try:
        v = float(str(v).replace(",", ""))
        return None if math.isnan(v) else v
    except (TypeError, ValueError):
        return None


def _naver_session_quotes(tickers, today, now=None):
    """네이버 실시간 폴링 → {ticker: (시가, 고가, 저가, 현재가, 날짜)}.
    최상위 openPrice/highPrice/lowPrice/closePrice 는 KRX 정규장 값이다
    (NXT 프리·애프터마켓 값은 overMarketPriceInfo 안에 따로 있어 쓰지 않는다).
    오늘 날짜 · 09:00 KST 이후 체결 · 값 > 0 인 것만 받는다 (개장 전에는 어제 값이 오므로 버린다)."""
    import requests
    tz = _tz("KR")
    now = now or datetime.now(tz)
    if (now.hour, now.minute) < SESSION["KR"][0]:
        return {}
    code2t = {t.split(".")[0].upper(): t for t in tickers}
    codes, out = list(code2t), {}
    for i in range(0, len(codes), 50):
        try:
            r = requests.get("https://polling.finance.naver.com/api/realtime/domestic/stock/" + ",".join(codes[i:i + 50]),
                             headers=_NAVER_H, timeout=4)
            datas = (r.json() or {}).get("datas") or []
        except Exception as e:
            log(f"intraday 네이버 시가 실패: {e}")
            continue
        for d in datas:
            t = code2t.get(str(d.get("itemCode") or "").upper())
            o, h, l, c = (_num_comma(d.get(k)) for k in ("openPrice", "highPrice", "lowPrice", "closePrice"))
            if not t or not o or o <= 0 or not c or c <= 0:
                continue
            if str(d.get("marketStatus") or "").upper() not in ("OPEN", "CLOSE"):
                continue
            try:
                at = datetime.fromisoformat(str(d.get("localTradedAt"))).astimezone(tz)
            except (TypeError, ValueError):
                continue
            if at.date() != today or (at.hour, at.minute) < SESSION["KR"][0]:
                continue
            out[t] = (o, max(h or c, o, c), min(l or c, o, c), c, today)
    return out


def _first_regular_bar(df, market, today, live=None):
    """1분봉 DataFrame → 오늘 정규장 (시가, 고가, 저가, 현재가, 날짜) | None.
    시가 = 개장 시각(KR 09:00 / US 09:30, 거래소 시간) 이후 첫 봉의 Open. 프리마켓 봉은 버린다.
    받은 봉이 오늘 개장 전(또는 전날)까지 닿지 않으면 첫 봉이 시가라는 보장이 없어 None."""
    if df is None or len(df) == 0:
        return None
    tz = _tz(market)
    idx = df.index.tz_convert(tz) if df.index.tz is not None else df.index.tz_localize(tz)
    (oh, om), (ch, cm) = SESSION[market]
    open_ts = pd.Timestamp(datetime(today.year, today.month, today.day, oh, om)).tz_localize(tz)
    close_ts = pd.Timestamp(datetime(today.year, today.month, today.day, ch, cm)).tz_localize(tz)
    if idx.min() >= open_ts:
        return None
    m = (idx >= open_ts) & (idx < close_ts)
    reg = df[m]
    if not len(reg):
        return None
    o = float(reg["Open"].iloc[0])
    h, l, c = float(reg["High"].max()), float(reg["Low"].min()), float(reg["Close"].iloc[-1])
    if live and live > 0:
        c = float(live)
        h, l = max(h, c), min(l, c)
    if not o or o <= 0:
        return None
    return (o, max(h, o), min(l, o), c, today)


def _toss_session_quotes(tickers, market, today):
    """토스 1분봉에서 오늘 정규장 첫 봉 시가. US 는 현재가를 토스 실시간 가격으로."""
    try:
        import services.toss_api as toss_api
        if not toss_api.is_enabled():
            return {}
    except Exception:
        return {}
    live = {}
    if market == "US":
        try:
            live = {t: (v or {}).get("price") for t, v in (toss_api.get_prices_cached(tickers) or {}).items()}
        except Exception as e:
            log(f"intraday 토스 현재가 실패: {e}")
    out = {}
    for t in tickers:
        try:
            q = _first_regular_bar(toss_api.get_minute_df(t, max_pages=PENDING_MINUTE_PAGES), market, today, live.get(t))
        except Exception as e:
            log(f"intraday 토스 1분봉 실패 {t}: {e}")
            q = None
        if q:
            out[t] = q
    return out


def pending_open_quotes(tickers, market, today=None):
    """체결 대기 종목의 오늘 정규장 시가 → ({ticker: (o, h, l, c, day)}, {ticker: 출처})."""
    today = today or market_today(market)
    quotes, src = {}, {}
    steps = [("naver", lambda ts: _naver_session_quotes(ts, today))] if market == "KR" else []
    steps.append(("toss", lambda ts: _toss_session_quotes(ts, market, today)))
    for name, fn in steps:
        left = [t for t in tickers if t not in quotes]
        if not left:
            break
        try:
            got = fn(left) or {}
        except Exception as e:
            log(f"intraday {name} 시가 실패: {e}")
            got = {}
        for t, q in got.items():
            if t in left and q:
                quotes[t], src[t] = q, name
    return quotes, src


def intraday_check(market, quotes=None):
    """장중: 대기 신호를 오늘 시가로 체결(B 방식), 보유 신호는 오늘 고가·저가로 손절·트레일링·익절 판정 후
    봇 계좌에 반영. 시간 청산·추세 이탈·AI 악재는 장 마감 배치에서 판정한다. quotes 는 테스트용."""
    S, db = D["AiSignal"], D["db"]
    today = market_today(market)
    rows = S.query.filter(S.market == market, S.status.in_(["PENDING", "ACTIVE"])).all()
    rows = [r for r in rows if not (r.status == "PENDING" and r.signal_date >= today)]
    if not rows:
        return {"checked": 0}
    if quotes is None:
        tickers = sorted({r.ticker for r in rows})
        pending = {r.ticker for r in rows if r.status == "PENDING"}
        quotes, src = {}, {}
        if pending:                          # 체결 대기가 있을 때만 (없으면 추가 호출 0회)
            quotes, src = pending_open_quotes(sorted(pending), market, today)
        rest = [t for t in tickers if t not in quotes]
        if rest:
            yq = download_intraday(rest, market)
            quotes.update(yq)
            src.update({t: "yahoo" for t in yq if t in pending})
        quotes = overlay_live(quotes, tickers, pending, market)
        if pending:
            miss = sorted(pending - set(quotes))
            cnt = {k: sum(1 for t in pending if src.get(t) == k) for k in ("naver", "toss", "yahoo")}
            log(f"intraday {market} 대기 {len(pending)}종목 시가: 네이버 {cnt['naver']} · 토스 {cnt['toss']} · Yahoo {cnt['yahoo']}"
                + (f" · 미확보 {miss} (장 마감 배치에서 처리)" if miss else ""))
    # 오손절 방어: 진입가 대비 -40% 이상(분할 비율만큼 떨어진 것처럼 보임)이면 판정 전에 액면분할부터 확인.
    # 분할이면 신호·봇 포지션·계좌를 보정하고 그 종목은 이번 회차 판정을 건너뛴다 (다음 5분 체크에서 보정값으로)
    split_hit = set()
    if D.get("split_guard"):
        sus = sorted({r.ticker for r in rows if r.ticker in quotes and (r.fill_price or r.entry_price)
                      and quotes[r.ticker][3] <= (r.fill_price or r.entry_price) * 0.60})
        if sus:
            try:
                split_hit = D["split_guard"](sus) or set()
                if split_hit:
                    log(f"intraday {market}: 액면분할 반영 → 판정 건너뜀 {sorted(split_hit)}")
            except Exception as e:
                db.session.rollback()
                log(f"intraday 분할 확인 실패: {e}")
    rows = [r for r in rows if r.ticker not in split_hit]
    # 이중 방어: splits 가 아직 없어도 가격 기록이 분할을 가리키거나(보류) 첫 감지면(1회 보류) 이번 회차 판정에서 뺀다
    if D.get("drop_decision"):
        keep = []
        for r in rows:
            q, buy = quotes.get(r.ticker), (r.fill_price or r.entry_price)
            if q and buy and r.status == "ACTIVE" and q[3] <= buy * 0.60:
                verdict, why = D["drop_decision"]("signal", r.id, r.ticker, buy, r.filled_date or r.signal_date, q[3])
                if verdict == "hold":
                    log(f"intraday {market}: 신호 #{r.id} {r.ticker} 판정 보류 — {why}")
                    continue
            keep.append(r)
        rows = keep
    strat = {s["key"]: s for s in load_strategies(include_retired=True)}
    open_before = [r.id for r in rows]
    filled = closed = 0
    for sig in rows:
        q, st = quotes.get(sig.ticker), strat.get(sig.strategy_key)
        if not q or not st:
            continue
        o, h, l, c, day = q
        ex, fee = st["params"]["exit"], st["params"].get("fee_pct", 0.15)
        if sig.status == "ACTIVE" and day == sig.filled_date and _intraday_entry(sig):
            o = h = l = c                 # 장중 돌파 진입일: 진입 전 고가·저가는 모름 → 현재가로만 판정
        if sig.status == "PENDING":
            krx_prev = D["krx_prev"](sig.ticker) if (market == "KR" and D.get("krx_prev") and day == today) else None
            ref, ref_src = bot_risk.pick_ref(sig.price_at_signal, krx_prev)
            guard = None if no_gap_guard(ex) else bot_risk.entry_guard(st["key"], st["params"])   # 회전형 · 섹터 롱숏은 갭 가드 없음
            if not _try_fill(sig, o, day, ex, guard=guard, ref=ref, ref_src=ref_src):
                continue
            filled += 1
        if sig.filled_date and day < sig.filled_date:
            continue
        status, px = _bar_exit(sig, ex, o, h, l, day == sig.filled_date, floor=guard_floor(trend_guard(sig), day))
        if status:
            # 장중 청산은 장 마감 재계산을 거치지 않으므로 보유 거래일을 여기서 맞춘다 (공휴일은 고려하지 않음)
            if sig.filled_date and day > sig.filled_date:
                sig.holding_days = max(sig.holding_days or 0, int(np.busday_count(sig.filled_date, day)))
            _close(sig, status, px, day, fee)
            closed += 1
    db.session.commit()
    res = {"checked": len(rows), "filled": filled, "closed": closed}
    if filled or closed:
        _notify([], open_before)
        res["account"] = _sync_accounts(prices={t: q[3] for t, q in quotes.items()})
        log(f"intraday {market} {res}")
    return res


def _scheduler_loop():
    time.sleep(30)
    last_slot = {"KR": None, "US": None}
    last_min = {}                # 장중 단타 1분 슬롯
    tried = {}
    while True:
        try:
            with D["app"].app_context():
                # 공시·수주 레이더 (disclosures.py): 루프 맨 앞에서. 장 마감 배치(한국 15:45 · 미국 16:30 ET)가 수십 분 돌면
                # 그 뒤에 있던 공시 수집이 배치 내내 밀렸다 → 재시작 직후 첫 회차에 바로 돈다.
                # 주기가 된 수집기만 (DART 15분 · SEC 30분), 최초 백필은 시장마다 20초씩
                if D.get("disclosures_tick"):
                    try:
                        D["disclosures_tick"]()
                    except Exception as e:
                        D["db"].session.rollback()
                        log(f"scheduler: 공시 수집 실패: {e}")
                    finally:
                        D["db"].session.remove()
                # Phase 4 주간 손절 오답노트: 토요일 09:00 KST 이후 주차당 1번 (평소엔 시각 비교만)
                if D.get("weekly_tick"):
                    try:
                        D["weekly_tick"]()
                    except Exception as e:
                        D["db"].session.rollback()
                        log(f"scheduler: 주간 오답노트 실패: {e}")
                    finally:
                        D["db"].session.remove()
                # 내 종목 알림: 공시·내부자 매수·실적 D-1 (30분 주기, 시장 시간과 무관 · 주기가 안 됐으면 바로 끝)
                if D.get("stock_alert_events"):
                    try:
                        D["stock_alert_events"]()
                    except Exception as e:
                        D["db"].session.rollback()
                        log(f"scheduler: 종목 이벤트 알림 실패: {e}")
                    finally:
                        D["db"].session.remove()
                for market in ("KR", "US"):
                    # 장중: 매 5분 정각(0·5·10…분)에 체결·청산 확인. 섹터맵 갱신(7·22·37·52분)과 겹치지 않게 시계에 맞춘다.
                    # (판정이 멱등이라 중복 실행돼도 결과 같음)
                    now_m = datetime.now(_tz(market))
                    slot = (now_m.date(), now_m.hour, now_m.minute // (INTRADAY_EVERY // 60))
                    if in_session(market, now_m) and last_slot[market] != slot:
                        last_slot[market] = slot
                        try:
                            if _RUN_LOCK.acquire(blocking=False):
                                try:
                                    intraday_check(market)
                                    # 사용자 모의투자 목표가·손절가 자동 청산 (예약이 없으면 쿼리 1번으로 끝)
                                    if D.get("paper_exit"):
                                        try:
                                            D["paper_exit"](market)
                                        except Exception as e:
                                            D["db"].session.rollback()
                                            log(f"scheduler: {market} 모의투자 자동 청산 실패: {e}")
                                    # 내 종목 알림: 목표가·손절가·RSI (규칙이 없으면 쿼리 1번으로 끝)
                                    if D.get("stock_alerts"):
                                        try:
                                            D["stock_alerts"](market)
                                        except Exception as e:
                                            D["db"].session.rollback()
                                            log(f"scheduler: {market} 종목 알림 실패: {e}")
                                    # Phase 3 공격형 ⚡ 장중 돌파(bot_intraday.run)는 v2 PR 3 에서 호출을 뺐다 —
                                    # 공격형 모멘텀 (AI) 은 기준선 정량과 같은 장 마감 B4 규칙으로만 진입 (AI 검증 효과 비교 쌍 유지)
                                finally:
                                    _RUN_LOCK.release()
                        except Exception as e:
                            D["db"].session.rollback()
                            log(f"scheduler: {market} 장중 체크 실패: {e}")
                        finally:
                            D["db"].session.remove()
                    # ⚡ 장중 단타 (bots/bot_scalp.py): 매 1분. shortlist 갱신(5분)은 run_tick 안에서.
                    # 세션 밖 · 보유 없음이면 쿼리 몇 번으로 끝. 예외는 여기서 삼켜 위 5분 체크 · 아래 배치에 영향 없음
                    mslot = (now_m.date(), now_m.hour, now_m.minute)
                    if last_min.get(market) != mslot:
                        last_min[market] = mslot
                        try:
                            import bots.bot_scalp as bot_scalp
                            bot_scalp.run_tick(market)
                        except Exception as e:
                            D["db"].session.rollback()
                            log(f"scheduler: {market} 장중 단타 실패: {e}")
                        finally:
                            D["db"].session.remove()
                    now = datetime.now(_tz(market))
                    ra = run_after(market, now.date())               # 휴장·주말 None → 배치 없음 (조기폐장일은 13:30 ET)
                    if ra is None or (now.hour, now.minute) < ra or tried.get(market) == now.date():
                        continue
                    tried[market] = now.date()          # 오늘 선점 시도는 한 번만 (DB 중복 삽입 시도 줄이기)
                    if _claim(market, now.date()):
                        log(f"scheduler: {market} {now.date()} 배치 시작")
                        try:
                            run_market(market)
                        except Exception as e:
                            log(f"scheduler: {market} 배치 실패: {e}")
                        finally:
                            D["db"].session.remove()
        except Exception as e:
            log(f"scheduler loop 오류: {e}")
        time.sleep(20)          # 정각에 가깝게 잡도록 20초마다 확인 (1분 슬롯 · 5분 슬롯 모두 이 주기로 판정)


_started = False


def start_scheduler():
    global _started
    if _started or os.environ.get("BOT_SCHEDULER", "1") == "0":
        return
    _started = True
    threading.Thread(target=_scheduler_loop, daemon=True, name="bot-scheduler").start()
    log("scheduler 시작 (BOT_SCHEDULER=0 으로 끌 수 있음)")


def next_scheduled_run_iso(market, now=None):
    """다음 장 마감 배치 예정 시각 (현지 시각 ISO). 휴장일은 건너뛰고, 미국 조기폐장일은 13:30 ET."""
    tz = _tz(market)
    now = now.astimezone(tz) if (now is not None and now.tzinfo) else (now.replace(tzinfo=tz) if now is not None else datetime.now(tz))
    d = market_hours.next_trading_day(market, now.date(), include=True)
    for _ in range(3):
        hh, mm = run_after(market, d)
        cand = datetime(d.year, d.month, d.day, hh, mm, tzinfo=tz)
        if now < cand:
            return cand.isoformat()
        d = market_hours.next_trading_day(market, d)
    return cand.isoformat()


def next_batch_times():
    """시장별 다음 장 마감 배치 예정 시각 (현지 시각 ISO 문자열). 휴장일·조기폐장 반영."""
    return {market: next_scheduled_run_iso(market) for market in RUN_AFTER}
