"""✨ AI로 채우기 (커스텀 v2.9 PR 3) — 자연어 전략 한 문장 → 저장할 수 있는 커스텀 봇 v2 설정.

AI 의 답은 믿지 않음: 바탕 설정(기본값 또는 지금 폼의 설정) 위에 아는 칸만 얹고(_merge), 함께 쓸 수 없는 조합을 고치고(_repair),
범위를 벗어난 숫자는 범위 끝으로 옮긴 뒤 lab_config.normalize_config 를 통과한 것만 돌려줌. 고치거나 뺀 것은 모두 warnings 에 적음.
저장은 하지 않음(사람이 폼에서 보고 저장). 하루 한도는 ai_draft_daily_count 로 따로 셈(메모리와 ai_cache 중 큰 값, 실패해도 되돌리지 않음).
"""
import copy
import json
import logging
import math
import os
import re
import threading
import time
from datetime import datetime, timedelta

from services import arena_exchange as EX, lab_config as LC, lab_rules_eval as LE
from services.arena_exchange import ArenaError

log = logging.getLogger("lab_ai_draft")

PROMPT_MAX, DEFAULT_CAP, MAX_TOKENS = 500, 30, 2500
D = {}                          # ai_json · ai_cache · has_any_ai_key · kr_ticker(6자리 코드 → 티커) · sectors(→ {시장: [섹터 이름]}, 없어도 됨)
_LOCK, _ONE, _MEM = threading.Lock(), threading.Semaphore(1), {}        # _MEM = {날짜: 오늘 쓴 수}

BASE = LC.full(LC.normalize_config({"version": 2, "markets": ["US"], "universe": {"source": "rule_us_pool"}, "buy": {"anchor": "pullback_from_high"}, "exit": {}}, need_exit=False))      # 아는 칸 전부
FIXED = ("version", "owner_user_id")                                    # AI 가 적어도 조용히 버리는 칸
HIDDEN = {"universe.market_na"}                                         # 폼에 칸이 없어 바꾸면 화면과 저장 값이 달라짐
WORDS = {"overnight": "미국 주간거래", "extended_close": "애프터장 마지막 값 기준 매수", "kr_prev_surge": "전일 급등주(한국)", "kr_day_open": "당일 시가 기준 매수(한국)", "sessions": "거래 시간", "markets": "시장", "source": "종목 고르는 방법", "anchor": "매수 기준"}
LABEL = {"max_candidates": "감시 종목 수", "max_watch_per_bot": "감시 종목 수", "min_avg_turnover_20d": "20일 평균 거래대금 하한", "reg_change_min_pct": "정규장 등락률 하한", "reg_turnover_usd_min": "하루 거래대금 하한",
         "reg_turnover_usd_max": "하루 거래대금 상한", "pullback_atr": "눌림 폭", "vwap_prefilter_open_pct": "시가 대비 허용 범위", "limit_offset_pct": "목표가 조정", "order_near_pct": "근접 주문", "extended_slippage_bps": "장외 추가 하락 조건",
         "max_positions": "최대 보유 종목 수", "max_positions_by_market": "시장별 보유 종목 수", "max_single_weight_pct": "종목당 비중", "max_weight_by_market": "시장별 비중 상한", "max_new_per_day_by_market": "하루 신규 종목 수",
         "entry_window_ny": "매수 시간", "stop_loss_pct": "손절", "hard_stop_pct": "장중 비상 손절", "take_profit_pct": "익절", "tp_stages": "나눠서 익절", "tp_retrace_pct": "되돌림 익절", "tp_atr_mult": "변동폭 익절",
         "trailing_activate_pct": "추적 익절 발동", "trailing_stop_pct": "추적 익절 폭", "max_hold_days": "최대 보유 거래일", "rsi_min": "RSI 하한", "rsi_max": "RSI 상한", "high55_gap_max_pct": "55일 고가와의 거리",
         "live_vol_ratio_min": "거래량 배수", "ret120_min_pct": "120일 수익률", "halt_loss_cap_pct": "거래정지 손실 한도", "halt_worst_drop_pct": "거래정지 뒤 하락 가정", "big_loss_pause_pct": "하루 손실 매수 중단",
         "month_mdd_stop_pct": "이번 달 낙폭 매수 중단", "swap_loss_pct": "종목 교체", "index_drop_stop_pct": "지수 하락 매수 중단", "fill_share": "체결량 중 내 몫", "manual_tickers": "직접 고른 종목", "pins": "늘 감시할 종목",
         "sort_by": "정렬 기준", "cap_rank_max": "시가총액 순위", "exclude_tickers": "제외 종목", "excluded_sectors": "제외 섹터", "ma_aligned_only": "이평 정배열", "stage2_only": "Stage 2 상승 추세", "bb_squeeze_only": "볼린저 스퀴즈",
         "profitable_only": "흑자 기업만", "exclude_leveraged_inverse": "레버리지 · 인버스 제외", "nxt_only": "NXT 거래 종목만", "liq_grade_min": "최소 유동성 등급", "momentum_score_min": "모멘텀 점수 하한", "trend_score_min": "추세 점수 하한",
         "fundamental_score_min": "펀더멘털 점수 하한", "rs_pct_min": "상대강도 하한", "per_max": "PER 상한", "pbr_max": "PBR 상한", "high52_gap_max_pct": "52주 고가와의 거리", "ma120_rising_only": "120일선 상승", "golden_cross_only": "골든크로스",
         "macd_hist_min": "MACD 히스토그램 하한", "strong_bull_min": "전일 강한 양봉", "stoch_k_min": "스토캐스틱 하한", "stoch_k_max": "스토캐스틱 상한", "atr_pct_min": "하루 변동폭 하한", "atr_pct_max": "하루 변동폭 상한", "kr_foreign_streak_min": "외국인 연속 순매수 일수", "kr_inst_streak_min": "기관 연속 순매수 일수", "kr_foreign_5d_only": "외국인 5일 순매수", "earn_beat_streak_min": "연속 어닝 서프라이즈 횟수",
         "short_pct_min": "공매도 비중 하한", "short_pct_max": "공매도 비중 상한", "theme_buzz_min": "테마 뉴스 건수 하한", "prev_turnover_krw_min": "전일 거래대금 하한", "min_price_krw": "주가 하한", "entry_window_kr": "한국 매수 시간", "max_hold_minutes": "최대 보유 시간(분)", "breadth_min_pct": "시장 폭 하한",
         "earnings_block_before_d": "실적 발표 전 차단 일수", "earnings_block_after_d": "실적 발표 뒤 차단 일수", "disc_block_hours": "악재 공시 차단 시간", "disc_block_cats": "악재 공시 종류", "upper_limit_guard_pct": "상한가 근접 차단",
         "sector_cap_pct": "섹터 비중 상한", "reentry_cooldown_days": "손실 매도 뒤 재매수 금지", "loss_streak_pause_cnt": "연속 손실 매수 중단",
         "sizing_mode": "종목별 비중 방식", "risk_pct": "종목당 위험", "min_cash_pct": "최소 현금", "split_buy": "분할 매수", "split_gap_pct": "분할 간격", "weekdays": "매수 요일", "open_wait_min": "개장 후 대기", "close_cut_min": "마감 전 매수 중단", "exec_freq": "실행 주기",
         "rules": "조건식", "stop_mode": "손절 방식", "stop_atr_mult": "손절 변동폭 배수", "stop_swing_days": "저점을 보는 거래일", "move_stop": "익절 뒤 손절 이동", "sell_before_earnings": "실적 발표 전 매도", "stale_hold_days": "정체 종목 경과 거래일", "stale_min_pnl_pct": "정체 종목 기준 수익률"}
_LINES = lambda inds: ", ".join(f"{k}({v[0]})" for k, v in inds.items())
CHIPS = [{"label": "손절 더 짧게", "prompt": "손절 폭을 지금보다 줄여 줘"}, {"label": "종목당 비중 줄이기", "prompt": "종목당 비중을 지금의 절반으로 줄여 줘"}, {"label": "보유 기간 짧게", "prompt": "최대 보유 거래일을 지금보다 짧게 해 줘"}]
DEFAULT_STOP = 8

SYSTEM = """너는 모의투자 봇의 설정을 채우는 도우미다. 사용자의 전략 문장을 아래 설정으로 옮긴다. JSON 객체 하나만 답한다.
{"base": "new" 또는 "current", "config": {바꿀 칸만}, "initial_krw": 정수 또는 null, "summary_1line": "해석한 전략 한 줄(80자 안)", "tweak_chips": [{"label": "12자 안", "prompt": "보정 요청 한 문장"} 3개], "warnings": ["설정으로 옮기지 못한 조건"]}
- base: 새 전략이면 "new", current_config 를 고쳐 달라는 말이면 "current"(이때 config 에는 바꿀 칸만 적는다).
- 사용자가 말하지 않은 칸은 적지 않는다. 아래에 없는 칸은 만들지 않는다. 옮길 수 없는 조건은 warnings 에 쉬운 한국어로 적는다.
- summary_1line · label · warnings 에는 칸의 영어 이름을 쓰지 않는다. 수익을 약속하거나 특정 종목을 권하지 않는다.
- initial_krw(원, 100만~100억)는 사용자가 금액을 말했거나 새 전략일 때만 적는다.

config 의 칸 (숫자의 %는 모두 5 = 5%, 손절도 양수로 적는다):
markets: ["US","KR","KR_ETF"] 중 하나 이상(KR_ETF = 한국 ETF)
sessions: {"US": ["regular","pre","after"] 중 또는 ["overnight"], "KR": ["regular","nxt"] 중}. 본장 = regular, 프리마켓 = pre, 애프터장 = after, 미국 주간거래(뉴욕 20:00~04:00) = overnight. overnight 는 evening_movers · extended_close 와 함께만 쓰고 다른 시간과 섞지 않는다.
universe.source: rule_us_pool(미국 대형주, US 만) | top_turnover(거래대금 상위) | market_movers(그날 본장에서 크게 오른 미국 종목을 애프터장에서) | evening_movers(애프터장에서 크게 오른 미국 종목을 이어지는 주간거래에서) | kr_prev_surge(전 거래일에 크게 오른 한국 종목을 다음 날 개장 때, KR 만. 등락률 높은 순서로 max_candidates 만큼) | manual(직접 고른 종목)
universe: manual_tickers(미국 AAPL · 한국 005930.KS 모양, 사용자가 종목을 말했을 때만), max_candidates 1~50, min_avg_turnover_20d {"US": 달러, "KR": 원, "KR_ETF": 원}, reg_change_min_pct(그날 정규장 등락률 하한, evening_movers 면 애프터장, kr_prev_surge 면 전일 등락률), reg_turnover_usd_min · reg_turnover_usd_max(미국 하루 거래대금 달러, evening_movers 면 저녁 거래대금), prev_turnover_krw_min(한국 전일 거래대금 하한, 원. 300억 = 30000000000) · min_price_krw(한국 주가 하한, 원), exclude_non_common_us, exclude_half_day_after, exclude_my_holdings(true/false)
universe 정렬: sort_by turnover(거래대금) | total_score(종합 점수) | rs_pct(상대강도 RS) | momentum_score | trend_score | fundamental_score | quality_score | upside_pct(목표가 상승여력)
universe 거르기(true/false): ma_aligned_only(5>20>60일선 정배열), stage2_only(Stage 2 중장기 상승 추세), bb_squeeze_only(볼린저 스퀴즈), profitable_only(흑자 기업만), exclude_leveraged_inverse(레버리지 · 인버스 제외), nxt_only(한국 NXT 거래 종목만)
universe 거르기(값): cap_rank_max 1~2000(시가총액 상위 몇 위까지), liq_grade_min "A"|"B"(B 면 A·B), exclude_tickers(빼고 싶은 종목 코드), excluded_sectors(빼고 싶은 섹터 이름, sectors 를 받았으면 그 안에서만), momentum_score_min · trend_score_min · fundamental_score_min 0~100, rs_pct_min 0~100(클수록 강함, RS 상위 20% = 80), per_max, pbr_max, high52_gap_max_pct(52주 고가에서 이 % 안쪽)
universe 전일 일봉 지표: ma120_rising_only(true/false, 120일선 상승), golden_cross_only(true/false, 최근 5거래일 안 5·20일선 또는 20·60일선 골든크로스), macd_hist_min(MACD 히스토그램이 종가의 이 % 보다 클 때, 양수 전환 = 0), strong_bull_min 0~100(전일 양봉의 종가 위치, 강한 양봉 = 70), stoch_k_min · stoch_k_max 0~100, atr_pct_min · atr_pct_max(하루 평균 변동폭 %)
universe 수급 · 실적 · 뉴스: kr_foreign_streak_min · kr_inst_streak_min 1~20(외국인 · 기관 연속 순매수 일수, markets 에 KR 이 있을 때만), kr_foreign_5d_only(true/false, 외국인 5일 합계 순매수, KR 만), earn_beat_streak_min 1~20(연속 어닝 서프라이즈 횟수), short_pct_min · short_pct_max 0~100(공매도 비중 %), theme_buzz_min 1~100(그 종목 테마의 최근 24시간 뉴스 건수)
buy.anchor: pullback_from_high(20일 고점에서 눌렸을 때) | ma20_pullback(정배열 종목이 20일선까지 눌렸을 때) | vwap(당일 VWAP 까지 내려왔을 때, 정규장만) | high20_break(20일 고점 돌파, 정규장만) | high55_break(55일 신고가 돌파, 정규장만) | pivot_break(추세 셋업의 피벗 돌파, 정규장만) | orb_15m(개장 첫 15분 고가 돌파, 정규장만) | rsi_bounce(RSI 가 conditions.rsi_min(기본 30) 이하였다가 다시 넘어설 때) | regular_close(정규장 종가 기준 지정가, market_movers 와 함께만) | extended_close(애프터장 마지막 값 기준 지정가, evening_movers 와 함께만) | kr_day_open(한국 당일 시가 기준 지정가, kr_prev_surge 와 함께만. 시가 -8% 매수면 limit_offset_pct -8 + order_near_pct 2)
buy: pullback_atr(눌림 폭 = 20일 평균 변동폭의 배수, 0.1~20), limit_offset_pct(목표가 조정 -30~30. 종가 -5% 매수면 -5, 돌파 · 반등이면 뒤따라 살 허용 폭 양수), order_near_pct(목표가까지 이만큼 남았을 때만 주문, vwap · 돌파 · 반등에는 못 씀), entry_window_ny ["HH:MM","HH:MM"](뉴욕 시각), entry_window_kr ["HH:MM","HH:MM"](한국 시각, 09:00~15:30), max_positions 1~20, max_single_weight_pct 1~100, max_positions_by_market · max_weight_by_market · max_new_per_day_by_market {시장: 숫자}
buy 비중: sizing_mode equal(균등) | atr_risk(변동성이 클수록 작게, 손절되면 총자산의 risk_pct 0.1~10 % 를 잃는 크기) | score_weight(점수에 비례), min_cash_pct 0~90(늘 남겨 둘 현금)
buy 분할: split_buy 1_full(한 번에) | 2_pyramid(절반 사고 오르면 절반 더, 불타기) | 2_dip(절반 사고 내리면 절반 더, 물타기) | 3_split(40 · 30 · 30, 내릴 때마다), split_gap_pct 0.5~30(직전 매수가와의 간격 %)
buy 시각(새 매수만 막고 매도는 늘 함): weekdays [0=월 … 4=금], open_wait_min 0~120(개장 뒤 기다릴 분), close_cut_min 0~120(마감 몇 분 전부터 매수 중단), exec_freq intraday_20s | close_only(마감 15분 전부터 마감까지만) | weekly(매주 첫 거래일만)
buy.conditions: above_ma20, above_ma50, above_ma120, ma120_rising(true/false), rsi_min, rsi_max, high55_gap_max_pct(55일 고가에서 이 % 안쪽), live_vol_ratio_min(평소 같은 시각 거래량의 배수), ret120_min_pct
buy.rules: 위 칸으로 적을 수 없는 매수 조건. 최대 8줄 [{"op": 첫 줄은 "FIRST", 다음부터 "AND"|"OR", "ind": 지표, "cmp": ">="|"<="|">"|"<", "val": 숫자}]. AND 가 OR 보다 먼저 묶임. (1 · 0) 지표는 >= 1 로 적음
buy.rules 의 ind: __BUY__
exit: stop_mode fixed(stop_loss_pct %) | atr(매수가에서 하루 변동폭의 stop_atr_mult 0.5~10 배 아래) | swing_low(최근 stop_swing_days 2~30 일 저점 이탈), stop_loss_pct, stop_basis "touch"|"close"(close 면 hard_stop_pct 를 더 크게, stop_mode fixed 일 때만), tp_mode none|single|fixed_stages|drop_retrace|atr_mult, take_profit_pct, tp_stages [{"pct": 수익률, "sell_pct": 파는 비율, "move_stop": 체결 뒤 손절을 옮길 곳 "none"|"breakeven"(본절 +0.2%)|"prev_stage"(앞 단계 익절가)} 최대 3개, 비율 합 100 이하], tp_retrace_pct, tp_atr_mult, trailing_activate_pct, trailing_stop_pct, max_hold_days(산 날 = 1), max_hold_minutes 1~390(산 지 이만큼 지나면 매도), force_close_eod(당일 청산), vwap_loss, sell_before_earnings(실적 발표 전 거래일 마감 무렵 매도), stale_hold_days 1~250 + stale_min_pnl_pct -50~100(이만큼 지나도 수익률이 이 % 아래면 매도)
exit.rules: 최대 6줄, buy.rules 와 같은 모양 + "sell_pct" 100|50|30. ind: __SELL__
guardrails: earnings_block(실적 발표일 앞뒤 매수 안 함) + earnings_block_before_d 0~14 · earnings_block_after_d 0~7(기본 1 · 1), disclosure_block(악재 공시 종목 제외) + disc_block_hours 1~720(기본 336 = 14일) · disc_block_cats [offering(유상증자), insider_sell(내부자 대량 매도), material_8k(미국 주요 경영사항), negative_any(부정 공시 전체)] 중
guardrails: breadth_min_pct 1~99(시장 폭 = 오른 종목 비율이 이 % 아래면 매수 중단), sector_cap_pct 5~100(한 섹터 비중 상한), upper_limit_guard_pct(한국 상한가까지 이 % 안이면 매수 안 함), reentry_cooldown_days 1~60(손실로 판 종목을 다시 사지 않는 거래일), loss_streak_pause_cnt 1~20(오늘 손실 매도가 이만큼 이어지면 매수 중단), index_drop_stop_pct, big_loss_pause_pct, month_mdd_stop_pct, swap_loss_pct, halt_loss_cap_pct, halt_worst_drop_pct
trade_fill_enabled(실제 체결량만큼만 체결, 소형주 · 장외에 권함), fill_share 0.01~1, dry_run(주문 없이 기록만)
참고: 골든크로스 · MACD · 전일 강한 양봉 · 스토캐스틱 · 하루 변동폭 · 외국인/기관 수급 · 어닝 서프라이즈 · 공매도 · 테마 뉴스 조건은 universe 칸으로 적는다(source 가 manual 이거나 다른 조건과 "또는" 으로 묶일 때만 buy.rules, 한국 ETF 의 수급도 buy.rules). 55일 신고가 돌파는 buy.anchor "high55_break" 로 적는다. 외국인 3일 연속 순매수는 universe.kr_foreign_streak_min 3 으로 적는다. 매도 조건은 하나 이상 있어야 한다.""".replace("__BUY__", _LINES(LE.BUY_INDS)).replace("__SELL__", _LINES(LE.SELL_INDS))


def init(deps):
    D.update(deps)
    _MEM.clear()


# ── 하루 한도 ───────────────────────────────────────────────────────────
def daily_cap():
    try:
        return int(os.environ.get("LAB_AI_DRAFT_DAILY_CAP", DEFAULT_CAP))
    except ValueError:
        return DEFAULT_CAP


def _take(now):
    """오늘 한 번을 씀. 한도를 넘으면 429"""
    cap, day = daily_cap(), str(EX.kst_date(now))
    key = f"ai_draft_daily_count:{day}"
    with _LOCK:
        hit = D["ai_cache"].get(key, use_mem=False)
        n = max(_MEM.get(day, 0), int(((hit[0] if hit else None) or {}).get("count") or 0))
        if n >= cap:
            left = datetime.fromtimestamp(now, EX.KST).replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
            raise ArenaError(429, "ai_draft_cap", f"오늘 AI로 채우기 한도({cap}번)를 모두 썼습니다. 내일 다시 이용해 주세요.", retry_after=max(1, int(left.timestamp() - now)))
        if day not in _MEM:
            _MEM.clear()                                                # 지난 날짜는 버림
        _MEM[day] = n + 1
        D["ai_cache"].put(key, None, "ai_draft_daily_count", {"count": n + 1}, None, 2 * 86400, use_mem=False)


# ── AI 의 답 → 설정 ─────────────────────────────────────────────────────
def _word(key):
    return WORDS.get(key) or LABEL.get(key) or re.sub(r"[^\w가-힣 .·%+-]", "", str(key))[:30]


def _skip(key):
    return f"지원하지 않는 조건을 뺐습니다: {_word(key)}"


def _number(v):
    if isinstance(v, str):
        try:
            v = float(v.replace(",", "").replace("%", "").strip())
        except ValueError:
            return None
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


def _merge(base, raw, tpl, warn, path=""):
    """raw 가운데 아는 칸만 base 에 얹음. 글자로 온 숫자 · 참거짓은 바꿔 읽고, 읽을 수 없는 값은 버림"""
    for k, v in raw.items():
        p = f"{path}{k}"
        if p in FIXED or p in HIDDEN or p in ("overnight", "sessions"):  # overnight · sessions 는 _repair 가 따로 봄
            continue
        if k not in tpl:
            warn(_skip(k))
            continue
        t = tpl[k]
        if isinstance(t, dict):
            if isinstance(v, dict):
                _merge(base[k], v, t, warn, p + ".")
            elif v is not None:
                warn(_skip(k))
        elif isinstance(t, bool):
            v = {"true": True, "false": False, 1: True, 0: False}.get(v.strip().lower() if isinstance(v, str) else v) if isinstance(v, (str, int)) else None
            if v is not None:
                base[k] = v
        elif isinstance(t, (str, list)) or k in ("entry_window_ny", "entry_window_kr", "liq_grade_min", "weekdays"):
            if v is not None or k in ("entry_window_ny", "entry_window_kr", "liq_grade_min", "weekdays"):
                base[k] = v
        elif v is None:
            base[k] = copy.deepcopy(t)                                  # 비움 = 기본값
        elif _number(v) is None:
            warn(_skip(k))
        else:
            base[k] = _number(v)


def _choose(z, key, allowed, old, warn):
    if z[key] not in allowed:
        warn(_skip(z[key] if z[key] in WORDS else key))
        z[key] = old


def _tickers(names, warn):
    out = []
    for t in names if isinstance(names, list) else []:
        s = str(t).strip().upper()
        try:
            code = re.fullmatch(r"A?(\d[0-9A-Z]{5})(\.K[SQ])?", s)      # 한국 코드의 .KS · .KQ 는 종목 표가 정함
            out.append(EX.norm_ticker(D["kr_ticker"](code[1]) if code and D.get("kr_ticker") else s)[0])
        except ArenaError:
            warn(f"종목 코드를 알아볼 수 없어 뺐습니다: {_word(s)}")
    return list(dict.fromkeys(out))


def _rules(L, inds, most, warn, sell=False):
    """조건식 가운데 읽을 수 있는 줄만. 첫 줄은 FIRST 로"""
    out = []
    for r in L if isinstance(L, list) else []:
        r = r if isinstance(r, dict) else {}
        k, v = r.get("ind") if isinstance(r.get("ind"), str) else None, r.get("val")
        v = int(v) if isinstance(v, bool) else inds[k][2] if v is None and k in inds else _number(v)
        if k not in inds or v is None:
            warn(f"지원하지 않는 조건식을 뺐습니다: {inds[k][0] if k in inds else _word(k or '이름 없음')}")
            continue
        q = {"op": "FIRST" if not out else "OR" if str(r.get("op")).upper() == "OR" else "AND", "ind": k, "cmp": r["cmp"] if r.get("cmp") in tuple(LE.CMP) else inds[k][1], "val": min(100000, max(-100000, v))}
        if sell:
            pct = _number(r.get("sell_pct", 100))
            q["sell_pct"] = min((100, 50, 30), key=lambda p: abs(p - (100 if pct is None else pct)))
        out.append(q)
    if len(out) > most:
        warn(f"조건식은 {most}줄까지만 넣었습니다")
    return out[:most]


def _repair(z, raw, old, warn):
    """함께 쓸 수 없는 조합을 고침. z = 얹은 설정(그 자리에서 고침), raw = AI 가 적은 것, old = 바탕 설정"""
    part = lambda k: raw[k] if isinstance(raw.get(k), dict) else {}
    u, b, x, ru, rb, rx = z["universe"], z["buy"], z["exit"], part("universe"), part("buy"), part("exit")
    # 시장 · 매수 기준
    ms = z["markets"] if isinstance(z["markets"], list) else [z["markets"]]
    z["markets"] = [m for m in LC.MARKETS if m in ms]
    for m in ms:
        if m not in LC.MARKETS:
            warn(f"지원하지 않는 시장을 뺐습니다: {_word(m)}")
    z["markets"] = z["markets"] or list(old["markets"])
    _choose(u, "source", LC.SOURCES + (LC.MOVERS, LC.EVENING, LC.SURGE), old["universe"]["source"], warn)
    _choose(b, "anchor", LC.ANCHORS, old["buy"]["anchor"], warn)
    # 저녁 급등주 · 애프터장 마지막 값 · 주간거래는 늘 함께. 다른 방법을 골랐으면 주간거래를 뺌
    rs = raw.get("sessions")
    us = (rs.get("US") if isinstance(rs, dict) else rs) or ()
    said, mixed = raw.get("overnight") not in (None, False, "false") or LC.NIGHT in us, any(q in us for q in LC.SESSIONS["US"])
    pick, other = ru.get("source") == LC.EVENING or rb.get("anchor") == "extended_close", ru.get("source") in LC.SOURCES + (LC.MOVERS, LC.SURGE) or rb.get("anchor") in LC.ANCHORS
    eve = pick or not other and (said and not mixed or old["universe"]["source"] == LC.EVENING and not rs)
    if eve:
        u["source"], b["anchor"], z["trade_fill_enabled"] = LC.EVENING, "extended_close", True
        b["order_near_pct"] = b["entry_window_ny"] = None
    else:
        u["source"] = "top_turnover" if u["source"] == LC.EVENING else u["source"]
        b["anchor"] = "pullback_from_high" if b["anchor"] == "extended_close" else b["anchor"]
    if (u["source"] == LC.SURGE) != (b["anchor"] == LC.DAY_OPEN):      # 전일 급등주와 당일 시가도 늘 함께
        if ru.get("source") == LC.SURGE or rb.get("anchor") == LC.DAY_OPEN:
            u["source"], b["anchor"] = LC.SURGE, LC.DAY_OPEN
        elif u["source"] == LC.SURGE:
            u["source"] = "top_turnover"
        else:
            b["anchor"] = "pullback_from_high"
    if (u["source"] == LC.MOVERS) != (b["anchor"] == "regular_close"):  # 둘은 늘 함께. AI 가 방금 고른 쪽을 따름
        if ru.get("source") == LC.MOVERS or rb.get("anchor") == "regular_close":
            u["source"], b["anchor"] = LC.MOVERS, "regular_close"
        elif u["source"] == LC.MOVERS:
            u["source"] = "top_turnover"
        else:
            b["anchor"] = "pullback_from_high"
    hot, day, moved = u["source"] == LC.MOVERS, b["anchor"] in LC.DAY_ONLY, b["anchor"] != old["buy"]["anchor"]
    if (hot or eve) and z["markets"] != ["US"]:
        z["markets"] = ["US"]
        warn(f"{'저녁' if eve else '그날 본장'} 급등주는 미국만 고를 수 있어 다른 시장을 뺐습니다")
    if u["source"] == LC.SURGE and z["markets"] != ["KR"]:
        z["markets"] = ["KR"]
        warn("전일 급등주는 한국만 고를 수 있어 다른 시장을 뺐습니다")
    lands = [m for m in ("US", "KR") if any(q[:2] == m for q in z["markets"])]
    # 거래 시간
    ses = {}
    rs = rs if isinstance(rs, dict) else {m: rs for m in lands} if isinstance(rs, list) else {}
    for m in lands:
        L = rs.get(m) if isinstance(rs.get(m), list) else [rs[m]] if isinstance(rs.get(m), str) else old["sessions"].get(m) or ["regular"]
        for q in L:
            if q != LC.NIGHT and q not in LC.SESSIONS[m]:
                warn(f"지원하지 않는 거래 시간을 뺐습니다: {_word(q)}")
        ses[m] = [q for q in LC.SESSIONS[m] if q in L] or ["regular"]
        if day and ses[m] != ["regular"]:
            ses[m] = ["regular"]
            warn("이 매수 기준은 정규장에서만 쓸 수 있어 장외 거래 시간을 뺐습니다")
    if hot and "after" not in ses["US"]:
        ses["US"] = ["after"]
    if eve:
        ses = {"US": [LC.NIGHT]}
    elif said:
        warn("미국 주간거래는 저녁 급등주를 살 때만 쓸 수 있어 뺐습니다")
    z["sessions"], z["overnight"] = ses, False
    # 종목
    for k, most in (("manual_tickers", LC.MAX_WATCH), ("pins", LC.MAX_PER_BOT)):
        T = _tickers(u[k], warn)
        keep = [t for t in T if EX.market_of(t) in lands]
        if len(keep) < len(T):
            warn("고른 시장에 없는 종목을 뺐습니다")
        if len(keep) > most:
            warn(f"{LABEL[k]}은 {most}개까지만 넣었습니다")
        u[k] = keep[:most]
    if u["source"] == "manual" and not u["manual_tickers"]:
        u["source"] = "top_turnover"
        warn("종목 코드가 없어 거래대금 상위 종목으로 바꿨습니다")
    if u["source"] == "rule_us_pool" and z["markets"] != ["US"]:
        u["source"] = "top_turnover"
    for k in ("market_na", "row_missing"):
        _choose(u, k, ("pass", "exclude"), old["universe"][k], warn)
    u["exclude_tickers"] = _tickers(u["exclude_tickers"], warn)[:50]
    known = [n for m in lands for n in ((D["sectors"]() if D.get("sectors") else {}).get(m) or ())]
    sectors = []
    for n in u["excluded_sectors"] if isinstance(u["excluded_sectors"], list) else []:
        n = _line(n, 40)
        hit = [n] if not known or n in known else [q for q in known if n and (n in q or q in n)]
        sectors += hit
        if not hit:
            warn(f"없는 섹터 이름을 뺐습니다: {_word(n)}")
    u["excluded_sectors"] = [n for n in dict.fromkeys(sectors) if n][:30]
    _choose(u, "sort_by", LC.SORTS, old["universe"]["sort_by"], warn)
    u["liq_grade_min"] = str(u["liq_grade_min"]).strip().upper() if u["liq_grade_min"] else None
    _choose(u, "liq_grade_min", (None, "A", "B"), old["universe"]["liq_grade_min"], warn)
    lo, hi = u["reg_turnover_usd_min"], u["reg_turnover_usd_max"]
    if lo is not None and hi is not None and lo > hi:
        u["reg_turnover_usd_min"], u["reg_turnover_usd_max"] = hi, lo
    if "KR" not in z["markets"]:
        gone = [k for k in ("kr_foreign_streak_min", "kr_inst_streak_min", "kr_foreign_5d_only") if u[k]]
        u.update({k: LC.UNI_NEW[k] for k in gone})
        if gone:
            warn(f"한국 주식을 고른 봇만 쓸 수 있어 뺐습니다: {' · '.join(LABEL[k] for k in gone)}")
    for k in LC.UNI_RANGES:
        lo, hi = u[f"{k}_min"], u[f"{k}_max"]
        if lo is not None and hi is not None and lo > hi:
            u[f"{k}_min"], u[f"{k}_max"] = hi, lo
    # 매수
    if moved and rb.get("limit_offset_pct") is None:                    # 가격 조정값은 매수 기준마다 뜻이 다름
        b["limit_offset_pct"] = -5 if b["anchor"] == "regular_close" else -10 if eve else -8 if b["anchor"] == LC.DAY_OPEN else 1 if b["anchor"] in LC.UPWARD else 0
    if b["anchor"] in LC.UPWARD and b["limit_offset_pct"] <= 0:
        b["limit_offset_pct"] = 1
    if (b["anchor"] == "vwap" or b["anchor"] in LC.UPWARD) and b["order_near_pct"] is not None:
        b["order_near_pct"] = None
        if rb.get("order_near_pct") is not None:
            warn("이 매수 기준에는 근접 주문을 쓸 수 없어 뺐습니다")
    if b["order_near_pct"] is None and not eve and u["max_candidates"] > LC.MAX_PER_BOT:
        u["max_candidates"] = LC.MAX_PER_BOT
        warn(f"근접 주문을 쓰지 않는 봇은 {LC.MAX_PER_BOT}종목까지만 감시합니다")
    u["max_watch_per_bot"] = min(LC.MAX_WATCH, max(LC.MAX_PER_BOT, math.ceil(u["max_candidates"])))      # 폼은 두 값을 한 칸으로 씀
    try:
        LC._window(b["entry_window_ny"])
    except ArenaError:
        b["entry_window_ny"] = None
        warn("매수 시간을 알아볼 수 없어 뺐습니다")
    try:
        LC._window(b["entry_window_kr"], "entry_window_kr", "한국", "09:00", "15:30")
        b["entry_window_kr"] = b["entry_window_kr"] if "KR" in lands else None
    except ArenaError:
        b["entry_window_kr"] = None
        warn("한국 매수 시간은 09:00~15:30 안이어야 해 뺐습니다")
    _choose(b, "sizing_mode", ("equal", "atr_risk", "score_weight"), old["buy"]["sizing_mode"], warn)
    if "sizing_mode" not in rb and rb.get("risk_pct"):                  # 세부 값만 적었으면 켠 것으로 봄
        b["sizing_mode"] = "atr_risk"
    if b["sizing_mode"] == "atr_risk" and not b["risk_pct"]:
        b["risk_pct"] = 1
        warn("종목당 위험을 적지 않아 총자산의 1%로 넣었습니다")
    _choose(b, "split_buy", tuple(LC.SPLITS), old["buy"]["split_buy"], warn)
    if b["split_buy"] != "1_full" and not b["split_gap_pct"]:
        b["split_gap_pct"] = 3
        warn("분할 간격을 적지 않아 3%로 넣었습니다")
    _choose(b, "exec_freq", ("intraday_20s", "close_only", "weekly"), old["buy"]["exec_freq"], warn)
    if b["exec_freq"] == "close_only" and (hot or any("regular" not in L for L in ses.values()) or x["force_close_eod"] or x["max_hold_days"] == 1):
        b["exec_freq"] = "intraday_20s"
        warn("종가 1회 매수를 쓸 수 없는 설정이라 장중 매수로 바꿨습니다")
    if b["exec_freq"] == "close_only" and (b["close_cut_min"] or 0) >= LC.CLOSE_ONLY_MIN:
        b["close_cut_min"] = None
        warn("종가 1회 매수와 맞지 않는 마감 전 매수 중단을 뺐습니다")
    if b["weekdays"] is not None:
        days = sorted({int(d) for d in (map(_number, b["weekdays"]) if isinstance(b["weekdays"], list) else ()) if d is not None and d in range(5)})
        if not days:
            warn("매수 요일을 알아볼 수 없어 뺐습니다")
        b["weekdays"] = days or None
    b["rules"], x["rules"] = _rules(b["rules"], LE.BUY_INDS, 8, warn), _rules(x["rules"], LE.SELL_INDS, 6, warn, sell=True)
    # 매도
    _choose(x, "stop_mode", ("fixed", "atr", "swing_low"), old["exit"]["stop_mode"], warn)
    if "stop_mode" not in rx:                                           # 값만 적었으면 그 방식으로
        x["stop_mode"] = "atr" if rx.get("stop_atr_mult") else "swing_low" if rx.get("stop_swing_days") else "fixed" if rx.get("stop_loss_pct") else x["stop_mode"]
    if x["stop_mode"] == "atr" and not x["stop_atr_mult"]:
        x["stop_atr_mult"] = 2
        warn("손절 변동폭 배수를 적지 않아 2배로 넣었습니다")
    if x["stop_mode"] != "fixed":
        x["stop_basis"] = "touch"
    stages = []
    for q in x["tp_stages"] if isinstance(x["tp_stages"], list) else []:
        p, s = (_number(q.get(k)) for k in ("pct", "sell_pct")) if isinstance(q, dict) else (None, None)
        if p and s and 0.1 <= p <= 1000 and 1 <= s <= 100 and p not in [w["pct"] for w in stages]:
            stages.append({"pct": p, "sell_pct": s, **({"move_stop": q["move_stop"]} if q.get("move_stop") in LC.MOVES[1:] else {})})
            if q.get("move_stop") not in (None, *LC.MOVES):
                warn(_skip("move_stop"))
    stages = sorted(stages, key=lambda q: q["pct"])
    if len(stages) > 3:
        stages = stages[:3]
        warn("나눠서 익절은 3단계까지만 넣었습니다")
    total = sum(q["sell_pct"] for q in stages)
    if total > 100:
        stages = [{**q, "sell_pct": max(1, math.floor(q["sell_pct"] * 100 / total))} for q in stages]
        warn("나눠 파는 비율의 합이 100%를 넘어 비율대로 줄였습니다")
    x["tp_stages"] = stages
    value = {"single": "take_profit_pct", "fixed_stages": "tp_stages", "drop_retrace": "tp_retrace_pct", "atr_mult": "tp_atr_mult"}
    if x["tp_mode"] == "stages":
        x["tp_mode"] = "fixed_stages"
    if "tp_mode" not in rx:                                             # 값만 적었으면 그 방식으로
        x["tp_mode"] = next((m for m in ("fixed_stages", "single", "drop_retrace", "atr_mult") if rx.get(value[m])), x["tp_mode"])
    _choose(x, "tp_mode", LC.TP_MODES, old["exit"]["tp_mode"], warn)
    if x["tp_mode"] == "drop_retrace" and b["anchor"] in LC.NO_DROP or x["tp_mode"] in value and not x[value[x["tp_mode"]]]:
        x["tp_mode"] = "single" if x["take_profit_pct"] else "none"
        warn("쓸 수 없는 익절 방식을 뺐습니다")
    _choose(x, "stop_basis", ("touch", "close"), "touch", warn)
    if x["stop_basis"] == "close" and not (x["stop_loss_pct"] and x["hard_stop_pct"] and x["hard_stop_pct"] > x["stop_loss_pct"]):
        x["stop_basis"] = "touch"
        warn("종가 손절에는 그보다 큰 장중 비상 손절이 함께 있어야 해 일반 손절로 바꿨습니다")
    if x["vwap_loss"] and (b["anchor"] == "vwap" or any("regular" not in L for L in ses.values())):
        x["vwap_loss"] = False
        warn("이 설정에는 VWAP 이탈 매도를 쓸 수 없어 뺐습니다")
    if x["trailing_stop_pct"] is None and x["trailing_activate_pct"] is not None:
        x["trailing_activate_pct"] = None
        warn("추적 익절 폭이 없어 추적 익절을 뺐습니다")
    if hot and (x["force_close_eod"] or x["max_hold_days"] == 1):
        x["force_close_eod"], x["max_hold_days"] = False, 2
        warn("장이 끝난 뒤에 사는 전략이라 당일 청산 대신 다음 거래일까지 보유하게 했습니다")
    if x["tp_mode"] == "none" and not x["force_close_eod"] and x["stop_mode"] == "fixed" and not x["rules"] and all(x[k] is None for k in ("stop_loss_pct", "trailing_stop_pct", "max_hold_days", "stale_hold_days", "max_hold_minutes")):
        x["stop_loss_pct"] = DEFAULT_STOP
        warn(f"매도 조건이 없어 손절 {DEFAULT_STOP}%를 넣었습니다")
    worst = x["hard_stop_pct"] if x["stop_basis"] == "close" else x["stop_loss_pct"] if x["stop_mode"] == "fixed" else None
    top = {"2_pyramid": x["take_profit_pct"] if x["tp_mode"] == "single" else None, "2_dip": worst, "3_split": worst}.get(b["split_buy"])
    if top is not None and b["split_gap_pct"] >= top:
        if top > 1:
            b["split_gap_pct"] = round(top / 2, 2)
            warn(f"분할 간격이 손절 · 익절 폭보다 커서 {b['split_gap_pct']:g}%로 줄였습니다")
        else:
            b["split_buy"] = "1_full"
            warn("손절 · 익절 폭이 좁아 분할 매수를 뺐습니다")
    g, rg = z["guardrails"], part("guardrails")
    for on, keys in (("earnings_block", ("earnings_block_before_d", "earnings_block_after_d")), ("disclosure_block", ("disc_block_hours", "disc_block_cats"))):
        if on not in rg and any(rg.get(k) is not None for k in keys):   # 세부 값만 적었으면 켠 것으로 봄
            g[on] = True
    cats = g["disc_block_cats"] if isinstance(g["disc_block_cats"], list) else []
    for c in cats:
        if c not in LC.DISC_CATS:
            warn(_skip(c))
    g["disc_block_cats"] = [c for c in LC.DISC_CATS if c in cats] or list(old["guardrails"]["disc_block_cats"])
    _choose(z["guardrails"], "halt_cap_scope", LC.SCOPES, old["guardrails"]["halt_cap_scope"], warn)


def _valid(z, warn):
    """검사를 통과할 때까지 범위를 벗어난 숫자를 범위 끝으로. → 정규화한 설정. 고칠 수 없으면 ArenaError 400"""
    for _ in range(40):
        try:
            return LC.normalize_config(LC.normalize_config(z))
        except ArenaError as e:
            m = re.match(r"([\w.]+) 는 (\S+)~(\S+) 사이의 (정수|숫자)", e.msg)
            if m is None:
                raise
            *path, key = m[1].split(".")
            at = z
            for k in path:
                at = at[k]
            lo, hi, v = float(m[2]), float(m[3]), _number(at[key])
            if v is None:                                               # 비울 수 없는 칸
                del at[key]
                continue
            v = min(hi, max(lo, v))
            at[key] = int(round(v)) if m[4] == "정수" else v
            name = LABEL.get(key) or LABEL.get(path[-1] if path else "") or "일부 값"
            warn(f"{name} 값을 쓸 수 있는 범위로 바꿨습니다: {at[key]:g}")
    raise ArenaError(400, "bad_strategy_config", "설정으로 바꾸지 못했습니다")


def _line(v, most):
    return " ".join(v.split())[:most].strip() if isinstance(v, str) else ""


def build(out, current=None):
    """AI 의 답(객체) → 응답 {config, initial_krw, summary_1line, tweak_chips, warnings}. 네트워크 없음"""
    notes = []
    warn = lambda s: s and s not in notes and notes.append(s)
    raw = out.get("config")
    if not isinstance(raw, dict) or not raw:
        raise ArenaError(503, "ai_failed", "전략을 설정으로 바꾸지 못했습니다. 조금 더 자세히 적어 주세요.")
    old = LC.full(current if current is not None and out.get("base") != "new" else BASE)
    old.pop("owner_user_id", None)
    z = copy.deepcopy(old)
    _merge(z, raw, BASE, warn)
    _repair(z, raw, old, warn)
    cfg = _valid(z, warn)
    krw, chips = _number(out.get("initial_krw")), []
    for c in out.get("tweak_chips") if isinstance(out.get("tweak_chips"), list) else []:
        c = {"label": _line(c.get("label"), 20), "prompt": _line(c.get("prompt"), 200)} if isinstance(c, dict) else {"label": ""}
        if c["label"] and c["prompt"] and c["label"] not in [q["label"] for q in chips]:
            chips.append(c)
    chips += [dict(c) for c in CHIPS if c["label"] not in [q["label"] for q in chips]]
    for w in out.get("warnings") if isinstance(out.get("warnings"), list) else []:
        warn(_line(w, 120))
    return {"config": cfg, "initial_krw": int(min(1e10, max(1e6, round(krw, -4)))) if krw and krw > 0 else None, "summary_1line": _line(out.get("summary_1line"), 120), "tweak_chips": chips[:3], "warnings": notes[:8]}


def draft(prompt, current=None, now=None):
    """전략 문장 → 설정. current = 검사를 마친 지금 폼의 설정(없으면 None). 실패는 모두 한국어 안내가 붙은 ArenaError"""
    text = " ".join(prompt.split()) if isinstance(prompt, str) else ""
    if not text or len(text) > PROMPT_MAX:
        raise ArenaError(400, "bad_prompt", f"전략을 {PROMPT_MAX}자 안으로 적어 주세요.")
    if daily_cap() <= 0 or "ai_json" not in D or not D["has_any_ai_key"]():
        raise ArenaError(503, "ai_off", "지금은 AI로 채우기를 쓸 수 없습니다.")
    now = time.time() if now is None else now
    if current is not None:
        current = LC.to_v2(current)
    if not _ONE.acquire(blocking=False):                                # 두 번 누르거나 다른 창에서 같이 부른 것. 한도는 안 셈
        raise ArenaError(429, "ai_busy", "앞의 요청을 처리하고 있습니다. 잠시 후 다시 시도해 주세요.", retry_after=10)
    try:
        _take(now)
        msg = {"request": text, "current_config": {k: v for k, v in current.items() if k != "owner_user_id"} if current else None}
        if D.get("sectors"):
            msg["sectors"] = D["sectors"]()
        try:
            out = D["ai_json"](SYSTEM, json.dumps(msg, ensure_ascii=False), MAX_TOKENS, "lab_ai_draft", temperature=0.2)
        except Exception as e:
            log.warning("[LAB-AI] 호출 실패: %s", type(e).__name__)
            out = None
        if not isinstance(out, dict):
            raise ArenaError(503, "ai_failed", "AI가 답하지 못했습니다. 잠시 후 다시 시도해 주세요.")
        try:
            return build(out, current)
        except ArenaError as e:
            if e.status == 503:
                raise
            log.warning("[LAB-AI] 고칠 수 없는 설정: %s", e.msg)
        except Exception as e:                                          # 생각하지 못한 모양의 답
            log.warning("[LAB-AI] 설정 변환 실패: %s: %s", type(e).__name__, e)
        raise ArenaError(503, "ai_failed", "전략을 설정으로 바꾸지 못했습니다. 다르게 적어 다시 시도해 주세요.")
    finally:
        _ONE.release()
