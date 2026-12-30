"""AI 아레나 모의 증권사 원장 (PR 2).

원장 필수 규칙 14개
 1. 초기 1억 원(usd_cash 0), 보유 종목 수 무제한.
 2. 일반 주식 · ETF 전부 허용 (레버리지 · 인버스 · 액티브 · 신규 상장 ETF 포함 — ETN, 관리종목, 정리매매만 거절), 정수 1주 단위.
 3. amount_krw 주문 = 수수료 · 예상 슬리피지 · (미국) 환전 스프레드를 뺀 가능 금액 ÷ 기준가 내림, 0주면 400.
 4. 호가 단위 — 국내 주식 KRX 가격대별, 국내 ETF 2,000원 이상 5원(미만 1원), 미국 $1 이상 0.01 · 미만 0.0001. 어기면 400.
 5. 미체결 예약금(reserved_krw / reserved_usd)과 reserved_qty 잠금 · 해제.
 6. 장 닫힘이면 시장가 거절(400), 지정가는 PENDING 접수 + 즉시 예약금 잠금.
 7. DAY 만료 — 국내 session_window("KR", d) 동적 마감(수능일 16:30 · 연초 자동), NXT 상장은 KST 20:00,
    미국은 ET 20:00(주간거래 시작)에 거래일이 넘어가고 그 거래일 ET 20:00 만료.
 8. 현금 100% (미수 · 신용 · 공매도 불가), 매도 대금 즉시 재사용.
 9. 이동평균법 실현손익, 미국은 avg_price(USD) · avg_fx_rate · cost_basis_krw 동시 관리 → 환차익 포함 원화 실현손익.
10. 거래비용(2026): 한국 매수 0.015% · 매도 0.015% + 증권거래세 0.20%(ETF 면제), 미국 매수 · 매도 각 0.05%.
11. 매매일지 필수 — headline 10~120자 · reasoning 30~1,000자 · invalidation 10~300자.
12. 자동 손절 · 익절은 완전 선택 (None 이면 자동 청산 없음).
13. PostgreSQL SELECT ... FOR UPDATE + 에이전트별 threading.Lock(API · nudge · 10초 백업 루프 공용).
    1회 매수 ≤ T9 20일 평균 거래대금 1% [장외 0.1%] (총자산 비율 상한 없음 · M20), 분당 6회, 같은 종목 신규 매수만 3분 쿨다운.
    idempotency_key 같은 요청 해시면 첫 응답, 다르면 409.
14. 매일 KST 07:50 DAILY_OPEN(날짜별 1회 선점) + 전날 Kill Switch 해제(미국 보유는 직전 정규장 종가 평가),
    M19 부터 자동 일간 손실 잠금 없음(DAILY_KILL_PCT None) — 관리자 수동 잠금만, 총자산 100만 원 이하면 관리자 수동 부활(respawn_agent).

시세 규칙(번호는 요청서 기준 해석)
 T4 지정가 관통 체결 · T5 호가(S4) 체결가 · T6 손절(10초 간격 2회 + 거래 발생) · T7 익절 · T9 유동성 등급 ·
 T10 NXT · 상하한가 · T13 체결 근거 기록(quote_source · quote_ts · recv_ts · confirmed_price · best_bid_ask_json · filter_version).
 미국 실시간(1티어)이 꺼져 있으면(s3_reasons not_eligible) 토스 확인가 2회 연속으로 자동 청산 STOP_LOSS_S1 · TAKE_PROFIT_S1
 (정규장 · 프리 · 애프터만, 장외 C등급 제외, 환경변수 ARENA_US_S1_AUTO_EXIT=0 이면 끔).
 추적 익절(실험실 계좌만): 최고가 대비 trailing_stop_pct % 내려오면 1티어 TRAILING_STOP · 토스 확인가 2회 연속 TRAILING_STOP_S1.
 -40% 넘는 급락(평단 · 최고가 · 손절가 중 가장 높은 값 기준)은 청산 판정 전에 splits.guard_drop
 (에이전트 락 · 행 잠금 바깥, 종목당 5분 쿨다운).
실체결(trade_fill_enabled, 실험실 계좌만 · 기본 꺼짐): 대기 주문을 토스 최근 체결(없으면 1분봉 거래량)로 조금씩 체결 → PARTIAL.
 자동 청산도 즉시 전량이 아니라 session "auto" 대기 매도로 냄. 다른 계좌의 판정 · 시세 칸에는 영향 없음 (_trade_fill).
실험실 계좌(agent_type "lab"): create_lab_agent · reset_lab_agent. 리더보드 · 관리자 · OAuth · 미러에는 나오지 않는다 (not_lab).
yfinance 는 어디에서도 부르지 않는다.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import threading
import time
from collections import deque
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_CEILING, ROUND_DOWN, ROUND_FLOOR, ROUND_HALF_UP
from zoneinfo import ZoneInfo

from services.arena_fx import FxError, dec

log = logging.getLogger("arena.exchange")

KST = ZoneInfo("Asia/Seoul")
ET = ZoneInfo("America/New_York")
INITIAL_KRW = 100_000_000
Q4 = Decimal("0.0001")

FEE = {"KR": {"buy": Decimal("0.00015"), "sell": Decimal("0.00015")},
       "US": {"buy": Decimal("0.0005"), "sell": Decimal("0.0005")}}
KR_SELL_TAX = Decimal("0.0020")
FX_SPREAD = Decimal("0.0015")
SLIP_BPS = {"A": Decimal("5"), "B": Decimal("15"), "C": Decimal("30")}      # 호가 없을 때 · 1호가 잔량 초과 시
MAX_EQUITY_PCT = None                                    # M20: 총자산 비율 상한 해제 (이름은 import 호환용)
TURNOVER_PCT = {"regular": Decimal("0.01"), "extended": Decimal("0.001")}
ORDERS_PER_MIN = 6
SAME_SIDE_COOLDOWN_SEC = 180
DAILY_KILL_PCT = None                                                        # M19: 자동 일간 손실 잠금 없음 (상수는 import 호환용, 수동 kill_switch_on 만)
RESPAWN_FLOOR_KRW = 1_000_000                                                # M19: 총자산 ≤ 100만 원이면 관리자 수동 부활 가능
GRADE_KR = (Decimal("10000000000"), Decimal("1000000000"))                  # A ≥ 100억 · B ≥ 10억
GRADE_US = (Decimal("50000000"), Decimal("5000000"))                         # A ≥ $50M · B ≥ $5M
STOP_CONFIRM_SEC = 10
GUARD_DROP_RATIO = Decimal("0.60")                                           # max(평단, 최고가, 손절가) 대비 -40% 이하
PEAK_SAVE_RATIO = Decimal("1.005")                                           # 추적 익절 최고가는 0.5% 이상 오를 때만 DB 기록
OPEN = ("PENDING", "PARTIAL")                                                 # 아직 안 끝난 주문
TRADE_TICKERS_MAX = 8                                                        # 실체결: 한 바퀴에 체결을 물어볼 종목 수
TRADE_GAP_SEC = 9                                                            # 실체결: 같은 종목을 다시 묻기까지 (루프 10초)
TRADE_BUDGET_SEC = 4                                                         # 실체결: 한 바퀴에 쓰는 조회 시간
TRADE_SETTLE_SEC = 90                                                        # 실체결: 세션이 바뀐 직후 판정을 쉬는 시간
TRADES_PAGE = 50                                                             # 토스가 한 번에 주는 최근 체결 수
NIGHT_KEEP_SEC, NIGHT_GAP_SEC, NIGHT_BAR_LAG_SEC = 600, 180, 20              # 주간거래: 이어 붙인 체결을 두는 시간 · 빠진 구간을 1분봉으로 채우는 시한 · 막 끝난 분봉이 늦게 올 수 있는 시간
LAB = "lab"                                                                  # ArenaAgent.agent_type — 실험실 계좌
GUARD_DROP_COOLDOWN = 300
S2_HITS = 2
S2_VOL_MULT = 5
LIMIT_BAND_PCT = Decimal("0.30")                                             # M6: 지정가 ±30% Fat-Finger 차단
US_S1_SESSIONS = ("regular", "premarket", "afterhours")                     # s1 자동 청산 허용 세션 (overnight 주간거래는 실체결 계좌만)
S1_LOG_EVERY_SEC = 600
WATCHLIST_RESYNC_SEC = 60                                                    # M9: 2번 VM 재시작 대비 워치리스트 주기 재전송
S2_US_EXT_A_HITS = 3                                                         # M5: 미국 A등급 장외 — 연속 엄격 관통 최소 횟수
S2_US_EXT_A_MIN_SEC = 30                                                     # M5: 첫 엄격 관통 후 최소 경과(초)
JOURNAL_LIMITS = {"headline": (10, 120), "reasoning": (30, 1000), "invalidation": (10, 300)}
SPEC_VERSION = "arena-v1-pr4"

KR_ETF_BRANDS = ("KODEX", "TIGER", "KBSTAR", "RISE", "ACE", "ARIRANG", "HANARO", "SOL", "KOSEF", "PLUS",
                 "TIMEFOLIO", "KIWOOM", "WOORI", "1Q", "BNK", "FOCUS", "TREX", "마이티", "히어로즈", "파워", "UNICORN")
TICKER_RE = {"KR": re.compile(r"^[0-9][0-9A-Z]{5}\.(KS|KQ)$"), "US": re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")}

D = {}
_LOCKS = {}
_LOCKS_GUARD = threading.Lock()
_RATE = {}                         # agent_id → deque[ts]
_COOLDOWN = {}                     # (agent_id, ticker) → 마지막 신규 매수 접수 시각
_STOP = {}                         # pos_id → {"t", "trade_ts", "vol"}   T6 1차 하회 기록
_S3CNT = {}                        # pos_id → 연속 S1 하회 횟수 (비상 손절)
_TP = {}                           # pos_id → 연속 S1 도달 횟수 (2티어 익절)
_S2 = {}                           # order_id → {"hits", "vol0", "last"} (+ M5 미국 A등급 장외: "strict_hits", "first_strict_ts")
_LIMIT_BASE_VOL = {}               # PR 5.1: 대기 지정가 order_id → 접수(또는 첫 평가) 시점 누적 거래량(int) — 메모리만
_S1LOG = {}                        # pos_id → 마지막 '확인가 없음' 로그 시각 (s1 자동 청산, 로그 도배 방지)
_PEAK = {}                         # pos_id → {"px" 최고가, "db" 그때의 DB peak_price, "t" 마지막 갱신 시각} — 에이전트 락 안에서만 바꾼다
_TAPE = {}                         # ticker → 이번 주간거래의 체결 {"start", "rows", "gaps"} (_night_tape)
_TRADE_AT = {}                     # ticker → 마지막으로 체결을 물어본 시각
_TRADE_USE = {"t": 0.0, "sec": 0.0}
_GUARD = {}                        # ticker → 마지막 guard_drop 시각
_STATE = {"dirty": True, "watchlist_sync_ts": 0.0, "thread": None, "wake": threading.Event(), "nudge": set(), "nudge_lock": threading.Lock()}


class ArenaError(Exception):
    def __init__(self, status, code, msg, **extra):
        super().__init__(msg)
        self.status, self.code, self.msg, self.extra = status, code, msg, extra

    def body(self):
        b = {"error": self.code, "message": self.msg}
        b.update(self.extra)
        return b


def init(deps):
    D.update(deps)


def M(name):
    return D["models"][name]


def _db():
    return D["db"]


def _now():
    return (D.get("clock") or time.time)()


def _utc_naive(ts):
    return datetime.fromtimestamp(ts, timezone.utc).replace(tzinfo=None)


def _epoch(dt_naive_utc):
    return dt_naive_utc.replace(tzinfo=timezone.utc).timestamp() if dt_naive_utc else None


def kst_date(now):
    return datetime.fromtimestamp(now, KST).date()


# ── 숫자 형식 (JSON: 원화 정수 · 달러 · 단가 · 환율 소수 4자리 문자열) ─────────────
def d4(x):
    v = dec(x)
    return v.quantize(Q4, ROUND_HALF_UP) if v is not None else None


def s4(x):
    v = d4(x)
    return format(v, "f") if v is not None else None


def krw(x, rounding=ROUND_HALF_UP):
    v = dec(x)
    return int(v.quantize(Decimal(1), rounding)) if v is not None else None


# ── 락 ─────────────────────────────────────────────
def agent_lock(agent_id):
    with _LOCKS_GUARD:
        lk = _LOCKS.get(agent_id)
        if lk is None:
            lk = _LOCKS[agent_id] = threading.Lock()
        return lk


@contextmanager
def locked(agent_id):
    lk = agent_lock(agent_id)
    with lk:
        yield


def _for_update(query):
    """PostgreSQL 은 SELECT ... FOR UPDATE, SQLite 는 무시된다 (에이전트 락이 직렬화)."""
    try:
        return query.with_for_update()
    except Exception:
        return query


# ── 실험실 계좌 ───────────────────────────────────────
def is_lab(agent):
    return getattr(agent, "agent_type", None) == LAB


def not_lab(A):
    """쿼리 조건: 실험실 계좌가 아님 (agent_type 이 비어 있는 예전 행도 포함)."""
    return A.agent_type.is_distinct_from(LAB)


def is_nocode(agent):
    """설정(strategy_config_json)으로 움직이는 커스텀 봇."""
    return is_lab(agent) and agent.rule_book is None and agent.strategy_config_json is not None


def _fill_opts(agent):
    """실체결 설정. 커스텀 봇은 자기 설정, 규칙 봇은 lab_rules.BOOK_OPTS, 그 밖의 계좌는 늘 {}."""
    if not is_lab(agent):
        return {}
    try:
        if is_nocode(agent):
            z = json.loads(agent.strategy_config_json)
        else:
            from services.lab_rules import BOOK_OPTS                          # lab_rules 가 이 파일을 부르므로 쓸 때 가져온다
            z = BOOK_OPTS.get(agent.rule_book)
    except Exception:
        return {}
    return z if isinstance(z, dict) else {}


def uses_trade_fill(agent):
    """실제 체결을 세어 나눠 체결하는 계좌인지 (기본 False)."""
    return _fill_opts(agent).get("trade_fill_enabled") is True


def fill_share_of(agent):
    """시장 체결량 가운데 내 몫으로 인정하는 비율 (0 초과 1 이하, 기본 1)."""
    v = dec(_fill_opts(agent).get("fill_share", 1))
    return v if v is not None and 0 < v <= 1 else Decimal(1)


# ── 종목 · 시장 ───────────────────────────────────────
def market_of(ticker):
    return "KR" if str(ticker).upper().endswith((".KS", ".KQ")) else "US"


def norm_ticker(t):
    t = str(t or "").strip().upper()
    m = market_of(t)
    if not TICKER_RE[m].match(t):
        raise ArenaError(400, "bad_ticker", "티커 형식이 올바르지 않습니다 (예: 005930.KS, AAPL)")
    return t, m


def name_of(ticker):
    try:
        return (D["name_of"](ticker) if D.get("name_of") else "") or ""
    except Exception:
        return ""


def is_kr_etf(name, inst=None):
    if inst is not None and inst.get("is_etf") is not None:
        return bool(inst["is_etf"])
    n = str(name or "").strip().upper()
    return any(n.startswith(b.upper()) for b in KR_ETF_BRANDS)


def tick_size(market, price, is_etf=False):
    p = dec(price)
    if market == "US":
        return Decimal("0.01") if p >= 1 else Decimal("0.0001")
    if is_etf:
        return Decimal(5) if p >= 2000 else Decimal(1)
    for lim, t in ((2000, 1), (5000, 5), (20000, 10), (50000, 50), (200000, 100), (500000, 500)):
        if p < lim:
            return Decimal(t)
    return Decimal(1000)


def check_tick(market, price, is_etf, field="limit_price"):
    p = dec(price)
    if p is None or p <= 0:
        raise ArenaError(400, "bad_price", f"{field} 는 0보다 큰 숫자여야 합니다")
    t = tick_size(market, p, is_etf)
    if p % t != 0:
        raise ArenaError(400, "tick_size", f"{field} {p} 는 호가 단위 {t} 의 배수가 아닙니다", tick_size=s4(t))
    return p


def round_tick(market, price, is_etf, up):
    t = tick_size(market, price, is_etf)
    q = (price / t).quantize(Decimal(1), ROUND_CEILING if up else ROUND_FLOOR)
    return q * t


def session_of(market, now, is_nxt=False):
    """→ 'regular' | 'extended' | 'closed' (주문 판정용)."""
    import market.market_hours as mh
    dt = datetime.fromtimestamp(now, timezone.utc)
    if market == "KR":
        s = mh.kr_session(dt)
        if s == "regular":
            return "regular"
        if s in ("premarket", "afterhours") and is_nxt:
            return "extended"
        return "closed"
    s = mh.us_session(dt)
    if s == "regular":
        return "regular"
    if s in ("premarket", "afterhours", "overnight"):              # M26: 주간거래(overnight)도 장외 주문 허용
        return "extended"
    return "closed"


def day_expiry(market, now, is_nxt=False):
    """DAY 주문 만료 시각 (UTC naive)."""
    import market.market_hours as mh
    if market == "KR":
        d = datetime.fromtimestamp(now, KST).date()
        for _ in range(30):
            d = mh.next_trading_day("KR", d, include=True)
            w = mh.session_window("KR", d)
            hm = (20, 0) if is_nxt else w[1]
            exp = datetime(d.year, d.month, d.day, hm[0], hm[1], tzinfo=KST)
            if exp.timestamp() > now:
                return exp.astimezone(timezone.utc).replace(tzinfo=None)
            d += timedelta(days=1)
    et = datetime.fromtimestamp(now, ET)
    base = et.date() + (timedelta(days=1) if (et.hour, et.minute) >= mh.US_NIGHT_OPEN else timedelta(0))
    d = base
    for _ in range(30):
        d = mh.next_trading_day("US", d, include=True)
        exp = datetime(d.year, d.month, d.day, 20, 0, tzinfo=ET)
        if exp.timestamp() > now:
            return exp.astimezone(timezone.utc).replace(tzinfo=None)
        d += timedelta(days=1)
    raise ArenaError(503, "calendar", "거래일을 계산하지 못했습니다")


# ── T9 · T10 · 규칙 2 ────────────────────────────────
def grade_of(market, turnover):
    t = dec(turnover)
    if t is None:
        return "C"
    a, b = GRADE_KR if market == "KR" else GRADE_US
    return "A" if t >= a else ("B" if t >= b else "C")


def turnover_from_bars(bars, market, now):
    """bars: [(date, close, volume)] 오래된 순. 오늘(현지) 봉은 정규장 마감 전이면 미완성 → 제외. 최근 20개 Close×Volume 평균."""
    import market.market_hours as mh
    tz = KST if market == "KR" else ET
    local = datetime.fromtimestamp(now, tz)
    today = local.date()
    w = mh.session_window(market, today)
    done_today = w is not None and (local.hour, local.minute) >= w[1]
    rows = []
    for d, c, v in bars or []:
        if d == today and not done_today:
            continue
        c, v = dec(c), dec(v)
        if c is None or v is None or c <= 0 or v < 0:
            continue
        rows.append(c * v)
    rows = rows[-20:]
    if len(rows) < 20:
        return None
    return sum(rows) / len(rows)


def _bars_toss(ticker):
    """토스 일봉 → [(date, close, volume)]. 실패 · 자료 없음 → None (C 등급)."""
    fn = D.get("candles")
    if fn is None:
        from services import toss_api
        fn = lambda t: toss_api.get_candles_df(t, interval="1d", min_bars=25)
    df = fn(ticker)
    if df is None:
        return None
    if isinstance(df, list):
        return df
    out = []
    try:
        for idx, row in df.iterrows():
            d = idx.date() if hasattr(idx, "date") else idx
            out.append((d, row.get("Close"), row.get("Volume")))
    except Exception:
        return None
    return out


def compute_liquidity(ticker, market, now):
    try:
        bars = _bars_toss(ticker)
    except Exception as e:
        log.warning("[ARENA] T9 %s 일봉 실패: %s", ticker, type(e).__name__)
        bars = None
    t = turnover_from_bars(bars, market, now) if bars else None
    return (float(t) if t is not None else None), grade_of(market, t)


def _apply_nxt(row, j):
    if not isinstance(j, dict):
        return
    row.is_nxt_listed = bool(j.get("is_nxt_listed"))
    row.nxt_source = (j.get("nxt_source") or "")[:24] or None
    row.is_leveraged_or_inverse = bool(j.get("is_leveraged_or_inverse"))
    row.is_eligible = bool(j.get("is_eligible"))
    row.upper_limit_price = d4(j.get("upper_limit_price"))
    row.lower_limit_price = d4(j.get("lower_limit_price"))
    row.limit_price_date = j.get("limit_price_date")


def _inst_dict(row):
    return {"ticker": row.ticker, "market": row.market, "grade": row.grade or "C",
            "avg_turnover_20d": row.avg_turnover_20d, "is_nxt_listed": bool(row.is_nxt_listed),
            "nxt_source": row.nxt_source, "is_leveraged_or_inverse": bool(row.is_leveraged_or_inverse),
            "is_eligible": bool(row.is_eligible) if row.is_eligible is not None else True,
            "upper_limit_price": d4(row.upper_limit_price), "lower_limit_price": d4(row.lower_limit_price),
            "limit_price_date": row.limit_price_date,
            "updated_at": _epoch(row.updated_at)}


LIMIT_REFRESH_COOLDOWN_SEC = 600       # M26: 상·하한가 재확인 실패 시 10분 쉼 (2번 VM 무한 재시도 방지)


def _limits_stale(row, now, today):
    """KST 08:00 이후인데 캐시된 상·하한가가 오늘 것이 아니면 True. 오늘 08:00 이후 10분 안에 이미 시도했으면 False."""
    kst = datetime.fromtimestamp(now, KST)
    if kst.hour < 8 or row.limit_price_date == today:
        return False
    if row.updated_at is None:
        return True
    upd = _epoch(row.updated_at)
    open8 = kst.replace(hour=8, minute=0, second=0, microsecond=0).timestamp()
    return upd < open8 or upd <= now - LIMIT_REFRESH_COOLDOWN_SEC


def instrument(ticker, market, now):
    """유동성 · NXT · 상하한가 캐시 (없으면 온디맨드 1회). 네트워크가 있어 락 바깥에서 부른다."""
    LC = M("ArenaLiquidityCache")
    db = _db()
    row = LC.query.get(ticker)
    today = kst_date(now).isoformat()
    need_nxt = market == "KR" and (row is None or row.nxt_source in (None, "", "never") and
                                   (row.updated_at is None or _epoch(row.updated_at) < now - 3600))
    if market == "KR" and row is not None and not need_nxt:
        need_nxt = _limits_stale(row, now, today)                  # M26: 어제 상·하한가면 08:00 이후 다시 확인
    need_t9 = row is None or row.avg_turnover_20d is None and (row.updated_at is None or
                                                               _epoch(row.updated_at) < now - 3600)
    if not (need_nxt or need_t9):
        return _inst_dict(row)
    j = None
    if need_nxt:
        w = D["quotes"].worker()
        try:
            j = w.nxt_check(ticker) if w is not None else None
        except Exception as e:
            log.warning("[ARENA] T10 nxt_check %s 실패: %s", ticker, e)
        if j is None and row is None:
            raise ArenaError(503, "instrument_unverified", "종목 유형(NXT · 상하한가 · 레버리지)을 확인하지 못했습니다")
    turnover = grade = None
    if need_t9:
        turnover, grade = compute_liquidity(ticker, market, now)
    try:
        row = LC.query.get(ticker)
        if row is None:
            row = LC(ticker=ticker, market=market, is_eligible=True, grade="C")
            db.session.add(row)
        if j is not None:
            _apply_nxt(row, j)
        if need_t9:
            row.avg_turnover_20d, row.grade = turnover, grade
        row.updated_at = _utc_naive(now)
        db.session.commit()
    except Exception:
        db.session.rollback()
        row = LC.query.get(ticker)
        if row is None:
            raise ArenaError(503, "instrument_unverified", "종목 정보를 저장하지 못했습니다")
    out = _inst_dict(row)
    out["limit_today"] = out["limit_price_date"] == today
    return out


def check_eligibility(ticker, market, name, inst):
    up = str(name or "").upper()
    # M18: 레버리지 · 인버스 · 액티브 · 신규 상장 ETF 허용 — inst 의 is_eligible / is_leveraged_or_inverse 는 참고용(판정 안 함)
    if market == "KR":
        if "ETN" in up:
            raise ArenaError(400, "etn_not_allowed", "ETN 은 거래할 수 없습니다")
        try:
            w = D["kr_warning"](ticker) if D.get("kr_warning") else None
        except Exception:
            w = None
        if w and (w.get("level") if isinstance(w, dict) else w) in ("admin", "delisting"):
            raise ArenaError(400, "managed_stock", "관리종목 · 정리매매 종목은 거래할 수 없습니다")
        return
    if " ETN" in up or up.endswith("ETN"):
        raise ArenaError(400, "etn_not_allowed", "ETN 은 거래할 수 없습니다")


# ── 계좌 평가 ─────────────────────────────────────────
def _fx_valuation(agent_id=None):
    v = None
    try:
        v = D["fx"].valuation_rate()
    except Exception:
        v = None
    if v is None and agent_id is not None:
        P = M("ArenaPosition")
        p = P.query.filter(P.agent_id == agent_id, P.currency == "USD").first()
        if p is not None and p.avg_fx_rate:
            v = d4(p.avg_fx_rate)
        if v is None:
            F = M("ArenaFxLog")
            f = F.query.filter_by(agent_id=agent_id).order_by(F.id.desc()).first()
            v = d4(f.fx_rate) if f is not None else None
    return v


def position_price(p, price_map=None):
    if price_map and p.ticker in price_map and price_map[p.ticker] is not None:
        return dec(price_map[p.ticker])
    lp = D["quotes"].last_price(p.ticker)
    if lp is None:                                                            # M8: 재시작 직후 캐시 비면 최종가 1회 복구
        ensure = getattr(D["quotes"], "ensure_last_price", None)
        if ensure is not None:
            try:
                lp = ensure(p.ticker)
            except Exception:
                lp = None
    return lp if lp is not None else d4(p.avg_price)


def equity_krw(agent_id, w=None, fx=None, price_map=None, positions=None):
    W, P = M("ArenaWallet"), M("ArenaPosition")
    w = w or W.query.get(agent_id)
    if w is None:
        return 0
    positions = positions if positions is not None else P.query.filter_by(agent_id=agent_id).all()
    fx = fx if fx is not None else _fx_valuation(agent_id)
    total = Decimal(int(w.krw_cash or 0))
    usd = d4(w.usd_cash) or Decimal(0)
    if usd and fx:
        total += usd * fx
    for p in positions:
        px = position_price(p, price_map) or Decimal(0)
        if p.currency == "USD":
            total += Decimal(p.qty) * px * (fx or d4(p.avg_fx_rate) or Decimal(0))
        else:
            total += Decimal(p.qty) * px
    return krw(total)


def check_kill(agent, w, now, fx=None):
    """수동 잠금(kill_switch_on) 여부. M19 부터 자동 일간 손실 잠금 없음 — DAILY_KILL_PCT 가 다시 숫자일 때만 자동 판정."""
    if agent.kill_switch_on:
        return True
    if DAILY_KILL_PCT is None:
        return False
    start = Decimal(int(agent.daily_start_equity_krw or INITIAL_KRW))
    if start <= 0:
        return False
    eq = Decimal(equity_krw(agent.id, w, fx))
    ret = (eq - start) / start * 100
    if ret <= DAILY_KILL_PCT:
        agent.kill_switch_on = True
        try:
            if D.get("alert_owner"):
                D["alert_owner"](f"아레나 Kill Switch · {agent.nickname}",
                                 f"당일 {float(ret):.2f}% — 신규 매수를 잠갔습니다 (청산은 가능)", f"arena-kill-{agent.id}")
        except Exception as e:
            log.warning("[ARENA] kill 알림 실패: %s", e)
        return True
    return False


# ── 입력 검증 ─────────────────────────────────────────
def validate_journal(src):
    j = src.get("journal") if isinstance(src.get("journal"), dict) else src
    out = {}
    for k, (lo, hi) in JOURNAL_LIMITS.items():
        v = j.get(k)
        if not isinstance(v, str) or not (lo <= len(v.strip()) <= hi):
            raise ArenaError(400, "journal_required", f"매매일지 {k} 는 {lo}~{hi}자 문자열이어야 합니다", field=k)
        out[k] = v.strip()
    return out


def _int_field(v, name, required=False):
    if v is None:
        if required:
            raise ArenaError(400, "bad_qty", f"{name} 가 필요합니다")
        return None
    x = dec(v)
    if x is None or x != x.to_integral_value() or x <= 0:
        raise ArenaError(400, "bad_qty", f"{name} 는 1 이상의 정수여야 합니다 (소수 주 불가)")
    return int(x)


def request_hash(body):
    b = {k: v for k, v in (body or {}).items() if k != "idempotency_key"}
    return hashlib.sha256(json.dumps(b, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
                                     default=str).encode("utf-8")).hexdigest()


_RATE_LOCK = threading.Lock()


def _rate_check(agent_id, now):
    with _RATE_LOCK:
        dq = _RATE.setdefault(agent_id, deque())
        while dq and now - dq[0] >= 60:
            dq.popleft()
        if len(dq) >= ORDERS_PER_MIN:
            raise ArenaError(429, "rate_limited", "주문은 분당 6회까지입니다", retry_after=int(60 - (now - dq[0])) + 1)
        dq.append(now)


# ── 직렬화 ───────────────────────────────────────────
def order_dict(o):
    return {"id": o.id, "ticker": o.ticker, "market": o.market, "side": o.side, "order_type": o.order_type,
            "tif": o.tif, "status": o.status, "session": o.session, "req_qty": o.req_qty,
            "limit_price": s4(o.limit_price), "stop_loss_price": s4(o.stop_price),
            "fill_qty": o.fill_qty or 0, "fill_price": s4(o.fill_price), "currency": o.currency,
            "fx_rate": s4(o.fx_rate), "fee_krw": int(o.fee_krw or 0), "tax_krw": int(o.tax_krw or 0),
            "slippage_bps": s4(o.slippage_bps), "realized_pnl_krw": int(o.realized_pnl_krw) if o.realized_pnl_krw is not None else None,
            "reject_reason": o.reject_reason, "expires_at": _epoch(o.expires_at),
            "created_at": _epoch(o.created_at), "filled_at": _epoch(o.filled_at),
            "reserved_amount": s4(o.reserved_amount), "quote_source": o.quote_source,
            "filter_version": o.filter_version, "journal_id": o.journal_id, "name": name_of(o.ticker)}


def position_dict(p, price=None, fx=None):
    px = price if price is not None else position_price(p)
    rate = (fx or d4(p.avg_fx_rate)) if p.currency == "USD" else Decimal(1)
    mv = Decimal(p.qty) * px * rate if (px is not None and rate) else None
    return {"ticker": p.ticker, "market": p.market, "qty": p.qty, "reserved_qty": p.reserved_qty or 0,
            "avg_price": s4(p.avg_price), "avg_fx_rate": s4(p.avg_fx_rate), "cost_basis_krw": int(p.cost_basis_krw or 0),
            "currency": p.currency, "stop_loss_price": s4(p.stop_loss_price),
            "take_profit_price": s4(p.take_profit_price), "price": s4(px) if px is not None else None,
            "market_value_krw": krw(mv) if mv is not None else None,
            "opened_at": _epoch(p.opened_at), "name": name_of(p.ticker)}


def wallet_dict(w):
    return {"krw_cash": int(w.krw_cash), "usd_cash": s4(w.usd_cash), "reserved_krw": int(w.reserved_krw or 0),
            "reserved_usd": s4(w.reserved_usd), "available_krw": int(w.krw_cash) - int(w.reserved_krw or 0),
            "available_usd": s4((d4(w.usd_cash) or 0) - (d4(w.reserved_usd) or 0)), "initial_krw": int(w.initial_krw)}


# ── 환전 ─────────────────────────────────────────────
def _convert(agent_id, w, direction, from_amount, rate, as_of, source, now, idem=None):
    """direction KRW_TO_USD: from_amount 원(정수) → 달러 (rate × (1+스프레드) 로 나눔, 4자리 내림)
               USD_TO_KRW: from_amount 달러 → 원 (rate × (1-스프레드), 원 단위 내림). → to_amount"""
    if direction == "KRW_TO_USD":
        amt = Decimal(int(from_amount))
        to = (amt / (rate * (1 + FX_SPREAD))).quantize(Q4, ROUND_DOWN)
        w.krw_cash = int(w.krw_cash) - int(amt)
        w.usd_cash = d4(w.usd_cash) + to
    else:
        amt = d4(from_amount)
        to = (amt * rate * (1 - FX_SPREAD)).quantize(Decimal(1), ROUND_DOWN)
        w.usd_cash = d4(w.usd_cash) - amt
        w.krw_cash = int(w.krw_cash) + int(to)
    row = M("ArenaFxLog")(agent_id=agent_id, direction=direction, from_amount=d4(amt), to_amount=d4(to),
                          fx_rate=rate, fx_as_of=as_of, fx_source=source, spread_pct=FX_SPREAD * 100,
                          created_at=_utc_naive(now))
    if idem:                                     # M1 ②: (key, request_hash) — 응답은 호출자가 커밋 전에 채움
        row.idempotency_key, row.request_hash = idem
    _db().session.add(row)
    w.updated_at = _utc_naive(now)
    if idem:
        return to, row
    return to


def _fx_idem_lookup(agent_id, key, h):
    F = M("ArenaFxLog")
    row = F.query.filter_by(agent_id=agent_id, idempotency_key=key).first()
    if row is None:
        return None
    if row.request_hash != h:
        raise ArenaError(409, "idempotency_conflict", "같은 idempotency_key 에 다른 환전 요청입니다")
    try:
        out = json.loads(row.first_response_json or "{}")
    except Exception:
        out = {}
    out["idempotent_replay"] = True
    return out


def exchange(agent, body, now=None, idempotency_key=None):
    """idempotency_key 없으면 예전 동작 그대로 (REST 무키 · 내장 봇). 있으면 에이전트 락 안에서 get_rate() 보다 먼저
    (agent_id, key) 를 찾아 같은 본문이면 첫 응답, 다르면 409."""
    now = _now() if now is None else now
    body = dict(body or {})
    if idempotency_key is not None:
        return _exchange_idem(agent, body, now, check_idem_key(idempotency_key))
    direction = str(body.get("direction") or "").upper()
    if direction not in ("KRW_TO_USD", "USD_TO_KRW"):
        raise ArenaError(400, "bad_direction", "direction 은 KRW_TO_USD 또는 USD_TO_KRW")
    if direction == "KRW_TO_USD":
        amt = _int_field(body.get("amount_krw"), "amount_krw", required=True)
    else:
        amt = dec(body.get("amount_usd"))
        if amt is None or amt <= 0 or amt != amt.quantize(Q4, ROUND_DOWN):
            raise ArenaError(400, "bad_amount", "amount_usd 는 소수 4자리 이하 양수")
    try:
        rate, as_of, src = D["fx"].get_rate(now)
    except FxError as e:
        raise ArenaError(e.status, e.code, e.msg)
    W = M("ArenaWallet")
    with locked(agent.id):
        w = _for_update(W.query.filter_by(agent_id=agent.id)).first()
        if direction == "KRW_TO_USD" and int(w.krw_cash) - int(w.reserved_krw or 0) < amt:
            raise ArenaError(400, "insufficient_krw", "주문 가능 원화가 부족합니다")
        if direction == "USD_TO_KRW" and d4(w.usd_cash) - d4(w.reserved_usd) < amt:
            raise ArenaError(400, "insufficient_usd", "주문 가능 달러가 부족합니다")
        to = _convert(agent.id, w, direction, amt, rate, as_of, src, now)
        _db().session.commit()
        return {"direction": direction, "from_amount": int(amt) if direction == "KRW_TO_USD" else s4(amt),
                "to_amount": s4(to) if direction == "KRW_TO_USD" else int(to), "fx_rate": s4(rate),
                "spread_pct": s4(FX_SPREAD * 100), "fx_source": src, "fx_as_of": as_of, "wallet": wallet_dict(w)}


def _exchange_parse(body):
    direction = str(body.get("direction") or "").upper()
    if direction not in ("KRW_TO_USD", "USD_TO_KRW"):
        raise ArenaError(400, "bad_direction", "direction 은 KRW_TO_USD 또는 USD_TO_KRW")
    if direction == "KRW_TO_USD":
        amt = _int_field(body.get("amount_krw"), "amount_krw", required=True)
    else:
        amt = dec(body.get("amount_usd"))
        if amt is None or amt <= 0 or amt != amt.quantize(Q4, ROUND_DOWN):
            raise ArenaError(400, "bad_amount", "amount_usd 는 소수 4자리 이하 양수")
    return direction, amt


def _exchange_idem(agent, body, now, key):
    h = request_hash(body)
    W = M("ArenaWallet")
    with locked(agent.id):
        replay = _fx_idem_lookup(agent.id, key, h)          # get_rate() 전에 — 재전송은 환율 조회 없이 첫 응답
        if replay is not None:
            return replay
        direction, amt = _exchange_parse(body)
        try:
            rate, as_of, src = D["fx"].get_rate(now)
        except FxError as e:
            raise ArenaError(e.status, e.code, e.msg)
        w = _for_update(W.query.filter_by(agent_id=agent.id)).first()
        if direction == "KRW_TO_USD" and int(w.krw_cash) - int(w.reserved_krw or 0) < amt:
            raise ArenaError(400, "insufficient_krw", "주문 가능 원화가 부족합니다")
        if direction == "USD_TO_KRW" and d4(w.usd_cash) - d4(w.reserved_usd) < amt:
            raise ArenaError(400, "insufficient_usd", "주문 가능 달러가 부족합니다")
        to, row = _convert(agent.id, w, direction, amt, rate, as_of, src, now, idem=(key, h))
        out = {"direction": direction, "from_amount": int(amt) if direction == "KRW_TO_USD" else s4(amt),
               "to_amount": s4(to) if direction == "KRW_TO_USD" else int(to), "fx_rate": s4(rate),
               "spread_pct": s4(FX_SPREAD * 100), "fx_source": src, "fx_as_of": as_of, "wallet": wallet_dict(w)}
        row.first_response_json = json.dumps(out, ensure_ascii=False, default=str)
        try:
            _db().session.commit()
        except Exception:
            _db().session.rollback()
            replay = _fx_idem_lookup(agent.id, key, h)      # 유니크 인덱스 경합 → 먼저 저장된 응답
            if replay is not None:
                return replay
            raise
        return out


# ── 보유 포지션 손절 · 익절가 갱신 (M1 ③) ──────────────────
_UNSET = object()


def set_position_exit(agent, ticker, stop_loss_price=_UNSET, take_profit_price=_UNSET, now=None):
    """보유(qty > 0) 포지션의 stop_loss_price / take_profit_price 만 갱신. 생략 = 유지, None = 해제.
    kill_switch_on 이어도 허용 (보호 주문 설정은 신규 매수가 아님). 현재가(장 닫힘이면 마지막 확인가) 대비 검증."""
    now = _now() if now is None else now
    if stop_loss_price is _UNSET and take_profit_price is _UNSET:
        raise ArenaError(400, "nothing_to_update", "stop_loss_price 또는 take_profit_price 중 하나는 주세요 (null = 해제)")
    t, market = norm_ticker(ticker)
    is_etf = market == "KR" and is_kr_etf(name_of(t))
    vals = {}
    for nm, v in (("stop_loss_price", stop_loss_price), ("take_profit_price", take_profit_price)):
        if v is _UNSET:
            continue
        if v is None:
            vals[nm] = None
            continue
        x = dec(v)
        if x is None or x <= 0:
            raise ArenaError(400, "bad_price", f"{nm} 는 양수 또는 null")
        vals[nm] = check_tick(market, x, is_etf, nm)
    P = M("ArenaPosition")
    if P.query.filter(P.agent_id == agent.id, P.ticker == t, P.qty > 0).first() is None:
        raise ArenaError(404, "position_not_found", "보유 중인 포지션이 없습니다")
    px = None
    if any(v is not None for v in vals.values()):         # 해제만이면 시세 불필요
        try:
            q = D["quotes"].get_quote(t, now=now)                         # 네트워크 (락 밖)
            px = q.get("price")
        except Exception:
            px = None
        if px is None:
            px = D["quotes"].last_price(t)
        if px is None:
            raise ArenaError(503, "quote_unavailable", "현재가를 확인할 수 없어 손절 · 익절가를 바꿀 수 없습니다")
        px = d4(px)
    with locked(agent.id):
        _rate_check(agent.id, now)
        p = _for_update(P.query.filter_by(agent_id=agent.id, ticker=t)).first()
        if p is None or int(p.qty or 0) <= 0:
            raise ArenaError(404, "position_not_found", "보유 중인 포지션이 없습니다")
        sl = vals.get("stop_loss_price", d4(p.stop_loss_price)) if "stop_loss_price" in vals else d4(p.stop_loss_price)
        tp = vals.get("take_profit_price") if "take_profit_price" in vals else d4(p.take_profit_price)
        if vals.get("stop_loss_price") is not None and not vals["stop_loss_price"] < px:
            raise ArenaError(400, "bad_stop_loss", "손절가는 현재가보다 낮아야 합니다", current_price=s4(px))
        if vals.get("take_profit_price") is not None and not vals["take_profit_price"] > px:
            raise ArenaError(400, "bad_take_profit", "익절가는 현재가보다 높아야 합니다", current_price=s4(px))
        if sl is not None and tp is not None and not sl < tp:
            raise ArenaError(400, "bad_exit_range", "손절가는 익절가보다 낮아야 합니다",
                             current_price=s4(px) if px is not None else None)
        p.stop_loss_price, p.take_profit_price = sl, tp
        _STOP.pop(p.id, None)
        _TP.pop(p.id, None)
        _db().session.commit()
        _STATE["dirty"] = True
        return {"position": position_dict(p), "current_price": s4(px) if px is not None else None}


# ── 체결 ─────────────────────────────────────────────
def _fees(market, side, gross, is_etf):
    rate = FEE[market][side]
    if market == "KR":
        fee = krw(gross * rate)
        tax = krw(gross * KR_SELL_TAX, ROUND_FLOOR) if (side == "sell" and not is_etf) else 0
        return Decimal(fee), Decimal(tax)
    return (gross * rate).quantize(Q4, ROUND_HALF_UP), Decimal(0)


def _apply_fill(o, w, pos, qty, price, fx, now, q=None, is_etf=False, take_profit=None, trailing=None, mark=None):
    """체결 1건 반영 (락 · 행 잠금 안). pos 는 매도면 필수, 매수면 None 가능 → 생성. → (pos|None, realized_krw|None)
    남은 수량보다 적으면 PARTIAL: 예약은 수량 비율만큼만 풀고 체결가(가중평균) · 비용 · 손익을 쌓는다. mark = 평가에 쓸 시장가."""
    db = _db()
    P = M("ArenaPosition")
    price = d4(price)
    qd = Decimal(qty)
    gross = qd * price
    fee, tax = _fees(o.market, "buy" if o.side == "BUY" else "sell", gross, is_etf)
    usd = o.market == "US"
    if usd and not fx:
        raise ArenaError(503, "fx_unavailable", "미국 체결에 필요한 환율이 없습니다")
    rate = fx if usd else Decimal(1)
    realized = None
    done = int(o.fill_qty or 0)
    left = int(o.req_qty) - done
    last, held = qty >= left, d4(o.reserved_amount) or Decimal(0)
    if last:
        part = held
    elif o.side == "SELL":
        part = min(qd, held)
    else:
        part = d4(held * qd / left) if usd else Decimal(krw(held * qd / left))
    if o.side == "BUY":
        cost = gross + fee
        if usd:
            w.reserved_usd = d4(w.reserved_usd) - part
            w.usd_cash = d4(w.usd_cash) - cost.quantize(Q4, ROUND_HALF_UP)
            cost_krw = krw(cost * rate)
        else:
            w.reserved_krw = int(w.reserved_krw) - krw(part)
            w.krw_cash = int(w.krw_cash) - krw(cost)
            cost_krw = krw(cost)
        if d4(w.usd_cash) < 0 or int(w.krw_cash) < 0:
            raise ArenaError(400, "insufficient_cash", "현금이 부족합니다 (미수 불가)")
        if pos is None:
            pos = P(agent_id=o.agent_id, ticker=o.ticker, market=o.market, qty=0, reserved_qty=0, avg_price=price,
                    avg_fx_rate=rate, cost_basis_krw=0, currency="USD" if usd else "KRW", opened_at=_utc_naive(now))
            db.session.add(pos)
        old_q = Decimal(pos.qty or 0)
        old_avg = d4(pos.avg_price) or price
        new_q = old_q + qd
        pos.avg_price = ((old_avg * old_q + price * qd) / new_q).quantize(Q4, ROUND_HALF_UP)
        if usd:
            old_w, new_w = old_avg * old_q, gross
            pos.avg_fx_rate = (((d4(pos.avg_fx_rate) or rate) * old_w + rate * new_w) / (old_w + new_w)).quantize(Q4, ROUND_HALF_UP)
        else:
            pos.avg_fx_rate = Decimal(1)
        pos.qty = int(new_q)
        pos.cost_basis_krw = int(pos.cost_basis_krw or 0) + cost_krw
        if o.stop_price is not None:
            pos.stop_loss_price = d4(o.stop_price)
        if take_profit is not None:
            pos.take_profit_price = d4(take_profit)
        if trailing is not None:
            pos.trailing_stop_pct, pos.trailing_activate_pct = trailing
        if pos.trailing_stop_pct is not None:
            _set_peak(pos, max(peak_of(pos) or price, price), now, save=True)
    else:
        proceeds = gross - fee - tax
        if usd:
            w.usd_cash = d4(w.usd_cash) + proceeds.quantize(Q4, ROUND_HALF_UP)
            proceeds_krw = krw(proceeds * rate)
        else:
            w.krw_cash = int(w.krw_cash) + krw(proceeds)
            proceeds_krw = krw(proceeds)
        basis = krw(Decimal(int(pos.cost_basis_krw or 0)) * qd / Decimal(pos.qty))
        realized = proceeds_krw - basis
        pos.qty = int(pos.qty) - qty
        pos.reserved_qty = max(0, int(pos.reserved_qty or 0) - int(part))
        pos.cost_basis_krw = int(pos.cost_basis_krw or 0) - basis
        if pos.qty <= 0:
            _forget_position(pos.id)
            db.session.delete(pos)
            pos = None
    if done:                                                                  # 두 번째 체결부터: 값은 수량 · 금액 가중평균, 비용 · 손익은 합
        before = d4(o.fill_price) * done
        o.fill_price = d4((before + gross) / (done + qty))
        o.fx_rate = d4((before * (d4(o.fx_rate) or rate) + gross * rate) / (before + gross)) if usd else None
    else:
        o.fill_price, o.fx_rate = price, rate if usd else None
    o.reserved_amount = held - part
    o.status, o.fill_qty = "FILLED" if last else "PARTIAL", done + qty
    o.fee_krw = krw(fee * rate) + (int(o.fee_krw or 0) if done else 0)
    o.tax_krw = krw(tax) + (int(o.tax_krw or 0) if done else 0)
    o.realized_pnl_krw = realized + int(o.realized_pnl_krw or 0) if done and realized is not None else realized
    o.filled_at = _utc_naive(now)
    if q:
        _stamp_quote(o, q)
        mid = None
        ob = q.get("orderbook")
        if ob:
            mid = (ob["ask1"] + ob["bid1"]) / 2
        elif q.get("price") is not None:
            mid = q["price"]
        if mid:
            sgn = 1 if o.side == "BUY" else -1
            o.slippage_bps = ((price - mid) / mid * Decimal(10000) * sgn).quantize(Decimal("0.01"), ROUND_HALF_UP)
    w.updated_at = _utc_naive(now)
    D["quotes"].remember(o.ticker, price if mark is None else mark, now)
    _STATE["dirty"] = True
    return pos, realized


def _stamp_quote(o, q):
    """T13: 체결 근거 기록."""
    o.quote_source = (q.get("source") or "")[:24] or None
    o.quote_ts = float(q["trade_ts"]) if q.get("trade_ts") else (q.get("polled_ts") or None)
    o.recv_ts = float(q["recv_ts"]) if q.get("recv_ts") else None
    o.confirmed_price = d4(q.get("price"))
    ob = q.get("orderbook")
    if ob:
        o.best_bid_ask_json = json.dumps({k: (s4(v) if v is not None else None) for k, v in ob.items()})
    o.filter_version = (q.get("filter_version") or "")[:48] or None


def market_fill_price(o, q, grade, is_etf):
    """T5: 호가 있으면 매수 ask1 · 매도 bid1 (1호가 잔량 초과분은 등급 슬리피지), 1티어 확인가만 있으면 확인가 ± 등급 슬리피지.
    토스 단독(S1) 이면 None → 시장가 거절."""
    bps = SLIP_BPS.get(grade or "C", SLIP_BPS["C"]) / Decimal(10000)
    ob = q.get("orderbook")
    buy = o.side == "BUY"
    if ob:
        base = ob["ask1"] if buy else ob["bid1"]
        lvl_qty = ob.get("ask1_qty" if buy else "bid1_qty")
        extra = bps if (lvl_qty is not None and Decimal(o.req_qty) > lvl_qty) else Decimal(0)
    elif q.get("source") == "worker_t1" and q.get("price") is not None:
        base, extra = q["price"], bps
    else:
        return None
    px = base * (1 + extra) if buy else base * (1 - extra)
    return round_tick(o.market, px, is_etf, up=buy)


# ── 주문 ─────────────────────────────────────────────
def _parse_order(body):
    ticker, market = norm_ticker(body.get("ticker"))
    side = str(body.get("side") or "").upper()
    if side not in ("BUY", "SELL"):
        raise ArenaError(400, "bad_side", "side 는 BUY 또는 SELL")
    otype = str(body.get("order_type") or "LIMIT").upper()
    if otype not in ("MARKET", "LIMIT"):
        raise ArenaError(400, "bad_order_type", "order_type 은 MARKET 또는 LIMIT")
    tif = str(body.get("tif") or "DAY").upper()
    if tif != "DAY":
        raise ArenaError(400, "bad_tif", "tif 는 DAY 만 지원합니다")
    qty = _int_field(body.get("qty"), "qty")
    amount = _int_field(body.get("amount_krw"), "amount_krw")
    if (qty is None) == (amount is None):
        raise ArenaError(400, "bad_qty", "qty 와 amount_krw 중 하나만 주세요")
    if side == "SELL" and amount is not None:
        raise ArenaError(400, "bad_qty", "매도는 qty(정수 주)로만 주문합니다")
    limit = None
    if otype == "LIMIT":
        limit = dec(body.get("limit_price"))
        if limit is None:
            raise ArenaError(400, "bad_price", "지정가 주문은 limit_price 가 필요합니다")
    elif body.get("limit_price") is not None:
        raise ArenaError(400, "bad_price", "시장가 주문에는 limit_price 를 주지 않습니다")
    stop = dec(body.get("stop_loss_price")) if body.get("stop_loss_price") is not None else None
    tp = dec(body.get("take_profit_price")) if body.get("take_profit_price") is not None else None
    for nm, v in (("stop_loss_price", stop), ("take_profit_price", tp)):
        if body.get(nm) is not None and (v is None or v <= 0):
            raise ArenaError(400, "bad_price", f"{nm} 는 양수 또는 생략(null)")
    if side == "SELL" and (stop is not None or tp is not None):
        raise ArenaError(400, "bad_price", "손절 · 익절가는 매수 주문에만 지정합니다")
    return {"ticker": ticker, "market": market, "side": side, "order_type": otype, "tif": tif, "qty": qty,
            "amount_krw": amount, "limit_price": limit, "stop": stop, "tp": tp}


def _parse_trailing(body, side):
    """실험실 계좌 주문의 추적 익절 값 → (trailing_stop_pct, trailing_activate_pct|None) | None.
    trailing_activate_pct = 최고가가 평단보다 이만큼(%) 올라야 추적 시작 (생략하면 체결 직후부터)."""
    raw = {k: body.get(k) for k in ("trailing_stop_pct", "trailing_activate_pct")}
    if all(v is None for v in raw.values()):
        return None
    if side != "BUY":
        raise ArenaError(400, "bad_trailing", "추적 익절은 매수 주문에만 지정합니다")
    vals = {k: (None if v is None or isinstance(v, bool) else dec(v)) for k, v in raw.items()}
    stop, act = vals["trailing_stop_pct"], vals["trailing_activate_pct"]
    if stop is None or not stop.is_finite() or not Q4 <= stop < 100:
        raise ArenaError(400, "bad_trailing", "trailing_stop_pct 는 0 초과 100 미만의 숫자여야 합니다")
    if raw["trailing_activate_pct"] is not None and (act is None or not act.is_finite() or not 0 <= act <= 1000):
        raise ArenaError(400, "bad_trailing", "trailing_activate_pct 는 0 이상 1000 이하의 숫자여야 합니다")
    return d4(stop), d4(act)


def _idem_lookup(agent_id, key, h):
    O = M("ArenaOrder")
    o = O.query.filter_by(agent_id=agent_id, idempotency_key=key).first()
    if o is None:
        return None
    if o.request_hash != h:
        raise ArenaError(409, "idempotency_conflict", "같은 idempotency_key 에 다른 요청 본문입니다")
    try:
        body = json.loads(o.first_response_json or "{}")
    except Exception:
        body = {"order": order_dict(o)}
    body["idempotent_replay"] = True
    return body


IDEM_RE = re.compile(r"^[A-Za-z0-9_\-:.]+$")
RESERVED_IDEM_PREFIX = "auto:"          # 자동 청산(_exec_auto) 전용 — 외부(REST · MCP) 키로는 쓸 수 없음


def check_idem_key(key):
    """M1 ①: 1~80자 영숫자 _ - : . · auto: 접두어 거부. → 정리된 키."""
    key = str(key or "").strip()
    if not key or len(key) > 80 or not IDEM_RE.match(key):
        raise ArenaError(400, "idempotency_key_required", "Idempotency-Key 헤더(1~80자 영숫자 _ - : .)가 필요합니다")
    if key.lower().startswith(RESERVED_IDEM_PREFIX):
        raise ArenaError(400, "idempotency_key_reserved", "auto: 로 시작하는 Idempotency-Key 는 쓸 수 없습니다")
    return key


def place_order(agent, body, idem_key=None, now=None, ready=None):
    """→ (http_status, dict). 실패는 ArenaError.
    ready = 커스텀 봇이 한꺼번에 내는 주문에 미리 받아 둔 값 {"band": 가격, "fx": get_rate 의 값}. 이때는 시세 · 환율을 새로 받지 않고 분당 주문 수도 세지 않음(서버 안에서만 씀)"""
    now = _now() if now is None else now
    body = dict(body or {})
    key = check_idem_key(idem_key or body.get("idempotency_key"))
    h = request_hash(body)
    replay = _idem_lookup(agent.id, key, h)
    if replay is not None:
        return 200, replay
    journal = validate_journal(body)
    p = _parse_order(body)
    ticker, market, side = p["ticker"], p["market"], p["side"]
    p["trailing"] = _parse_trailing(body, side) if is_lab(agent) else None      # 다른 계좌가 보내면 무시
    try:
        if ready is None:
            _rate_check(agent.id, now)
        if side == "BUY":
            if getattr(agent, "is_enabled", None) is False:
                raise ArenaError(403, "agent_disabled", "꺼져 있는 계좌라 신규 매수를 할 수 없습니다 (매도 · 자동 청산은 가능)")
            if agent.kill_switch_on:
                raise ArenaError(403, "kill_switch", "관리자에 의해 신규 매수가 잠겨 있습니다")
            _cooldown_check(agent.id, ticker, now)
    except ArenaError as e:
        if e.code in ("rate_limited", "cooldown"):          # 같은 키 재전송이 막 접수된 경우 → 첫 응답이 우선
            replay = _idem_lookup(agent.id, key, h)
            if replay is not None:
                return 200, replay
        raise
    name = name_of(ticker)
    inst = instrument(ticker, market, now)                                   # 네트워크 (락 밖)
    if side == "BUY":
        check_eligibility(ticker, market, name, inst)
    is_etf = market == "KR" and is_kr_etf(name, inst)
    if p["limit_price"] is not None:
        check_tick(market, p["limit_price"], is_etf)
        if market == "KR" and inst.get("limit_price_date") == kst_date(now).isoformat():
            up, lo = inst.get("upper_limit_price"), inst.get("lower_limit_price")
            if (up and p["limit_price"] > up) or (lo and p["limit_price"] < lo):
                raise ArenaError(400, "outside_price_limit", "지정가가 오늘 상·하한가 범위 밖입니다",
                                 upper_limit_price=s4(up), lower_limit_price=s4(lo))
    for nm in ("stop", "tp"):
        if p[nm] is not None:
            check_tick(market, p[nm], is_etf, "stop_loss_price" if nm == "stop" else "take_profit_price")
    grade = inst.get("grade") or "C"
    session = session_of(market, now, inst.get("is_nxt_listed"))
    if p["order_type"] == "MARKET":
        if session == "closed":
            raise ArenaError(400, "market_closed", "장이 닫혀 시장가 주문을 받을 수 없습니다 (지정가는 접수)")
        if grade == "C":
            raise ArenaError(400, "grade_c_market", "유동성 C 등급은 시장가 주문이 금지됩니다")
    if session == "extended":
        if grade == "C" and not (p["order_type"] == "LIMIT" and uses_trade_fill(agent)):
            raise ArenaError(400, "grade_c_extended", "유동성 C 등급은 장외 주문이 금지됩니다")
        if grade == "B" and p["order_type"] != "LIMIT":
            raise ArenaError(400, "grade_b_extended", "유동성 B 등급은 장외에 지정가만 가능합니다")
    if ready is not None:
        return _place_locked(agent, p, journal, key, h, now, inst, is_etf, grade, session, None, ready["fx"], band_px=ready["band"])
    q = None
    if session != "closed":                                                  # 네트워크 (락 밖) — S4 호가는 국내 시장가만
        q = D["quotes"].get_quote(ticker, need_orderbook=(market == "KR"), now=now)  # S4 시장가 · PR 5.1 국내 지정가 호가 잔량
    band_px = (q or {}).get("price")
    if p["order_type"] == "LIMIT" and band_px is None:                       # M14: 장전 · 장외 · 휴장도 직전 종가로 ±30% 검사
        band_px = _band_fallback_price(ticker, now)                          # 네트워크 (락 밖)
    fx = None
    if market == "US":
        try:
            fx = D["fx"].get_rate(now)
        except FxError as e:
            raise ArenaError(e.status, e.code, e.msg)
    elif side == "BUY" and _kr_buy_may_need_usd(agent.id, p):
        try:
            fx = D["fx"].get_rate(now)
        except FxError as e:                                                 # 환율이 없으면 예전처럼 원화만으로 판단
            log.warning("[ARENA] 국내 매수 자동 환전용 환율 없음: %s", e.code)
    return _place_locked(agent, p, journal, key, h, now, inst, is_etf, grade, session, q, fx, band_px=band_px)


def _kr_buy_may_need_usd(agent_id, p):
    """국내 매수에 달러 자동 환전이 필요할 수 있는지 (락 밖의 어림 — 실제 판단은 _place_locked).
    쓸 달러가 없거나 원화가 충분하면 False. 시장가 수량 주문은 체결가를 아직 몰라 달러가 있으면 True."""
    W = M("ArenaWallet")                                                     # 값만 읽음 — 행을 붙들면 락 안에서 예전 잔고를 볼 수 있음
    w = _db().session.query(W.krw_cash, W.reserved_krw, W.usd_cash, W.reserved_usd).filter(W.agent_id == agent_id).first()
    if w is None or d4(w.usd_cash) - d4(w.reserved_usd) <= 0:
        return False
    if p["amount_krw"] is not None:
        need = p["amount_krw"]
    elif p["limit_price"] is not None:
        need = krw(Decimal(p["qty"]) * p["limit_price"] * (1 + FEE["KR"]["buy"]), ROUND_CEILING)
    else:
        return True
    return int(w.krw_cash) - int(w.reserved_krw or 0) < need


def _band_fallback_price(ticker, now):
    """M14 — 실시간 시세가 없을 때 ±30% 밴드 기준가 = 마지막 확인가 · 직전 종가(quotes.ensure_last_price, M8).
    ensure_last_price 가 없는 quotes(예전 mock) · 조회 실패 · 없음이면 None → 검사 생략(신규 상장 등 차단 안 함)."""
    ensure = getattr(D["quotes"], "ensure_last_price", None)
    if ensure is None:
        return None
    try:
        try:
            return ensure(ticker, now=now)
        except TypeError:                                                     # now 인자 없는 구현
            return ensure(ticker)
    except Exception as e:
        log.warning("[ARENA] 밴드 기준가 조회 실패 %s: %s", ticker, type(e).__name__)
        return None


def check_limit_band(limit_price, px):
    """M6 — 지정가가 현재 시세 대비 ±30%(LIMIT_BAND_PCT) 밖이면 접수 거부 (오타 · 환각 가격 차단).
    시세가 없거나(장 닫힘 · 조회 실패) 0 이하면 검사하지 않는다."""
    px, lim = dec(px), dec(limit_price)
    if px is None or lim is None or px <= 0:
        return
    lo, hi = d4(px * (1 - LIMIT_BAND_PCT)), d4(px * (1 + LIMIT_BAND_PCT))
    if lim < lo or lim > hi:
        raise ArenaError(400, "limit_price_out_of_band",
                         f"지정가가 현재가({_plain(px)}) 대비 ±30% 범위를 벗어났습니다 (허용: {_plain(lo)}~{_plain(hi)})",
                         current_price=s4(px), allowed_min=s4(lo), allowed_max=s4(hi))


def _plain(x):
    """메시지용 숫자 — 소수 끝 0 제거 (70000.0000 → 70000, 129.5000 → 129.5)."""
    return format(d4(x).normalize(), "f")


def _cooldown_check(agent_id, ticker, now):
    last = _COOLDOWN.get((agent_id, ticker))
    if last is not None and now - last < SAME_SIDE_COOLDOWN_SEC:
        raise ArenaError(429, "cooldown", "같은 종목 신규 매수는 3분 간격입니다",
                         retry_after=int(SAME_SIDE_COOLDOWN_SEC - (now - last)) + 1)


def _ref_price(p, q, grade, is_etf, probe):
    if p["order_type"] == "LIMIT":
        return p["limit_price"]
    px = market_fill_price(probe, q or {}, grade, is_etf)
    if px is None:
        raise ArenaError(400, "market_requires_orderbook",
                         "호가(S4) · 1티어 확인가가 없어 시장가를 받을 수 없습니다 (토스 단독 구간 — 지정가만)")
    return px


def _place_locked(agent, p, journal, key, h, now, inst, is_etf, grade, session, q, fxt, band_px=None):
    db = _db()
    W, P, O, J = M("ArenaWallet"), M("ArenaPosition"), M("ArenaOrder"), M("ArenaJournal")
    ticker, market, side = p["ticker"], p["market"], p["side"]
    fx, fx_asof, fx_src = (fxt if fxt else (None, None, None))
    kr_fx = None
    if market == "KR":                                                       # 국내 주문의 환율은 부족분 환전에만 (총자산 · 체결 계산은 예전 그대로)
        kr_fx, fx = fx, None
    with locked(agent.id):
        try:
            replay = _idem_lookup(agent.id, key, h)
            if replay is not None:
                return 200, replay
            if side == "BUY":
                _cooldown_check(agent.id, ticker, now)                       # 락 안에서 다시 (동시 매수 경합)
            w = _for_update(W.query.filter_by(agent_id=agent.id)).first()
            if w is None:
                raise ArenaError(403, "no_wallet", "지갑이 없습니다 (승인 전)")
            if p["order_type"] == "LIMIT":
                check_limit_band(p["limit_price"], band_px if band_px is not None else (q or {}).get("price"))
            pos = _for_update(P.query.filter_by(agent_id=agent.id, ticker=ticker)).first()
            probe = O(agent_id=agent.id, ticker=ticker, market=market, side=side, order_type=p["order_type"],
                      req_qty=p["qty"] or 1)
            ref = _ref_price(p, q, grade, is_etf, probe)
            fee_rate = FEE[market]["buy" if side == "BUY" else "sell"]
            slip = SLIP_BPS.get(grade, SLIP_BPS["C"]) / Decimal(10000) if p["order_type"] == "MARKET" else Decimal(0)
            qty = p["qty"]
            if qty is None:                                                   # 규칙 3
                budget = Decimal(p["amount_krw"]) / (1 + fee_rate + slip)
                if market == "US":
                    budget = budget / (fx * (1 + FX_SPREAD))
                qty = int((budget / ref).to_integral_value(ROUND_FLOOR))
                if qty <= 0:
                    raise ArenaError(400, "zero_qty", "비용을 뺀 금액으로 1주도 살 수 없습니다")
            probe.req_qty = qty
            if p["order_type"] == "MARKET":
                ref = _ref_price(p, q, grade, is_etf, probe)
            notional_local = Decimal(qty) * ref
            notional_krw = notional_local * (fx if market == "US" else 1)
            if side == "BUY":                                                 # 규칙 13 한도
                eq = Decimal(equity_krw(agent.id, w, fx))
                start = Decimal(int(agent.daily_start_equity_krw or INITIAL_KRW))
                if DAILY_KILL_PCT is not None and start > 0 and (eq - start) / start * 100 <= DAILY_KILL_PCT:
                    check_kill(agent, w, now, fx)
                    db.session.commit()
                    raise ArenaError(403, "kill_switch", "당일 손실 한도(-3%)로 신규 매수가 잠겼습니다")
                cap = eq * MAX_EQUITY_PCT if MAX_EQUITY_PCT is not None else None
                tv = dec(inst.get("avg_turnover_20d"))
                if tv is not None and not uses_trade_fill(agent):             # 실체결 계좌는 시장 체결량이 곧 한도
                    tv_cap = tv * TURNOVER_PCT[session if session != "closed" else "regular"] * (fx if market == "US" else 1)
                    cap = tv_cap if cap is None else min(cap, tv_cap)
                if cap is not None and notional_krw > cap:
                    raise ArenaError(400, "order_too_large", "1회 주문 한도 초과 (20일 평균 거래대금 1%[장외 0.1%])",
                                     max_notional_krw=krw(cap, ROUND_FLOOR))
            o = O(agent_id=agent.id, idempotency_key=key, request_hash=h, ticker=ticker, market=market, side=side,
                  order_type=p["order_type"], tif="DAY", status="PENDING", session=session, req_qty=qty,
                  limit_price=d4(p["limit_price"]), stop_price=d4(p["stop"]), currency="USD" if market == "US" else "KRW",
                  fill_qty=0, fee_krw=0, tax_krw=0, created_at=_utc_naive(now),
                  expires_at=day_expiry(market, now, inst.get("is_nxt_listed")))
            # 규칙 5 예약
            if side == "BUY":
                need = notional_local * (1 + fee_rate + slip)
                if market == "KR":
                    need_i = krw(need, ROUND_CEILING)
                    short_krw = need_i - (int(w.krw_cash) - int(w.reserved_krw or 0))
                    if short_krw > 0:                                         # 부족분 자동 환전 (스프레드 0.15%)
                        usd_need = (Decimal(short_krw) / (kr_fx * (1 - FX_SPREAD))).quantize(Q4, ROUND_CEILING) if kr_fx else None
                        if usd_need is None or d4(w.usd_cash) - d4(w.reserved_usd) < usd_need:
                            raise ArenaError(400, "insufficient_krw", "주문 가능 원화가 부족합니다 (미수 불가)", required_krw=need_i)
                        _convert(agent.id, w, "USD_TO_KRW", usd_need, kr_fx, fx_asof, fx_src, now)
                    w.reserved_krw = int(w.reserved_krw or 0) + need_i
                    o.reserved_amount = Decimal(need_i)
                else:
                    need_u = need.quantize(Q4, ROUND_CEILING)
                    avail_u = d4(w.usd_cash) - d4(w.reserved_usd)
                    if avail_u < need_u:                                      # 부족분 자동 환전 (스프레드 0.15%)
                        short = need_u - avail_u
                        krw_need = krw(short * fx * (1 + FX_SPREAD), ROUND_CEILING) + 1
                        if int(w.krw_cash) - int(w.reserved_krw or 0) < krw_need:
                            raise ArenaError(400, "insufficient_cash", "주문 가능 현금이 부족합니다 (미수 불가)")
                        _convert(agent.id, w, "KRW_TO_USD", krw_need, fx, fx_asof, fx_src, now)
                    w.reserved_usd = d4(w.reserved_usd) + need_u
                    o.reserved_amount = need_u
            else:
                held = int(pos.qty) - int(pos.reserved_qty or 0) if pos is not None else 0
                if held < qty:
                    raise ArenaError(400, "insufficient_qty", "매도 가능 수량이 부족합니다 (공매도 불가)", available_qty=max(0, held))
                pos.reserved_qty = int(pos.reserved_qty or 0) + qty
                o.reserved_amount = Decimal(qty)
            ctx = {"take_profit_price": s4(p["tp"]), "stop_loss_price": s4(p["stop"]), "session": session, "grade": grade,
                   "quote_source": (q or {}).get("source")}
            if p.get("trailing"):                                             # 나중 체결(_process_agent_ticker)이 다시 읽는다
                ctx["trailing_stop_pct"], ctx["trailing_activate_pct"] = (s4(x) for x in p["trailing"])
            jr = J(agent_id=agent.id, journal_type="ORDER", ticker=ticker, action=side, headline=journal["headline"],
                   reasoning=journal["reasoning"], invalidation=journal["invalidation"], created_at=_utc_naive(now),
                   context_snapshot_json=json.dumps(ctx))
            db.session.add(jr)
            db.session.add(o)
            db.session.flush()
            o.journal_id = jr.id
            # 즉시 체결 시도
            if session != "closed" and q is not None:
                fill_px = None
                if p["order_type"] == "MARKET":
                    fill_px = ref
                elif not uses_trade_fill(agent):                              # 실체결 계좌의 지정가는 접수 뒤의 체결만 센다
                    fill_px = marketable_limit_price(o, q, is_etf)
                    if fill_px is None:
                        o.confirmed_price = _crossed_price(o, q)              # 바로 체결됐어야 할 주문만 접수 때 시장가를 남긴다 (체결되면 체결 근거로 덮임)
                if fill_px is not None:
                    _apply_fill(o, w, pos, qty, fill_px, fx, now, q, is_etf, take_profit=p["tp"],
                                trailing=p.get("trailing"))
            if side == "BUY":
                _COOLDOWN[(agent.id, ticker)] = now
                check_kill(agent, w, now, fx)
            resp = {"order": order_dict(o), "wallet": wallet_dict(w)}
            o.first_response_json = json.dumps(resp, ensure_ascii=False)
            db.session.commit()
            if o.status == "PENDING" and o.order_type == "LIMIT" and q is not None and q.get("acml_vol") is not None:
                _LIMIT_BASE_VOL[o.id] = int(q["acml_vol"])                    # 접수 시점 거래량 (이후 증가분으로 체결 판정)
            _STATE["dirty"] = True
            return (201 if o.status == "FILLED" else 202), resp
        except ArenaError:
            db.session.rollback()
            raise
        except Exception:
            db.session.rollback()
            replay = None
            try:
                replay = _idem_lookup(agent.id, key, h)                       # 동시 같은 키 → 유니크 충돌
            except ArenaError:
                raise
            if replay is not None:
                return 200, replay
            raise


def _ob_fill(o, ob, lim):
    """1호가 가격이 지정가 안쪽이고 1호가 잔량이 주문 수량 이상일 때만 그 호가로 체결 (PR 5.1). 아니면 None."""
    if not ob:
        return None
    need = int(o.req_qty or 0)
    if o.side == "BUY":
        px, qty = ob.get("ask1"), ob.get("ask1_qty")
        ok = px is not None and px <= lim
    else:
        px, qty = ob.get("bid1"), ob.get("bid1_qty")
        ok = px is not None and px >= lim
    try:
        enough = qty is not None and int(qty) >= need
    except (TypeError, ValueError, ArithmeticError):
        enough = False
    return px if (ok and enough) else None


def _touch(o, q):
    """지금 이 주문이 만날 시장가: 호가가 있으면 매수 ask1 · 매도 bid1, 없으면 현재가."""
    px = (q.get("orderbook") or {}).get("ask1" if o.side == "BUY" else "bid1")
    return px if px is not None else q.get("price")


def _crossed_price(o, q):
    """접수 때 이미 시장가를 넘은 지정가면 그 시장가, 호가창에서 기다릴 주문이면 None."""
    px, lim = _touch(o, q), d4(o.limit_price)
    return d4(px) if px is not None and (px < lim if o.side == "BUY" else px > lim) else None


def pending_fill_price(o, q):
    """대기 지정가의 체결가. 기다리던 주문은 지정가 그대로. 접수 때 이미 시장가를 넘었는데 확인이 늦어 대기한 주문은 지금 시장가로,
    단 늦은 덕에 접수 때 시장가(o.confirmed_price)보다 유리해지지는 않는다."""
    lim, at, px = d4(o.limit_price), d4(o.confirmed_price), _touch(o, q)
    if at is None or px is None:
        return lim
    return min(lim, max(d4(px), at)) if o.side == "BUY" else max(lim, min(d4(px), at))


def marketable_limit_price(o, q, is_etf):
    """접수 즉시 체결 가능한 지정가 (T4/T5 · PR 5.1 유동성 확인).
    · 호가가 있으면: 매수 ask1 ≤ 지정가 AND ask1 잔량 ≥ 주문 수량 → ask1 (매도는 bid1 ≥ 지정가 AND bid1 잔량 ≥ 수량 → bid1).
      잔량이 모자라면 즉시 체결하지 않고 대기.
    · 호가가 없으면: 국내는 1티어 확인가만으로 즉시 체결하지 않는다 → 대기열에서 접수 후 거래량 증가를 확인한 뒤 체결.
      미국(호가 조회 없음)은 1티어 확인가가 지정가를 엄격히 관통(px < 매수 지정가 · px > 매도 지정가)할 때만.
    · 토스 S1 단독은 즉시 체결하지 않는다 (S2: 2회 관통 + 거래량 필요)."""
    lim = d4(o.limit_price)
    ob = q.get("orderbook")
    if ob:
        return _ob_fill(o, ob, lim)
    if q.get("source") == "worker_t1" and q.get("price") is not None and o.market != "KR":
        px = q["price"]
        if o.side == "BUY" and px < lim:
            return px
        if o.side == "SELL" and px > lim:
            return px
    return None


def pending_limit_fill(o, q, now=None):
    """대기 지정가(T4) 체결 판정 (PR 5.1). → 지정가 | None. 이미 걸려 있던 주문은 내 지정가가 먼저 체결되어야 가격이 그 너머로
    움직이므로, 지금 호가 · 현재가가 더 유리해도 지정가다 (접수 때 이미 시장가를 넘은 주문만 pending_fill_price 가 고친다).
    ① 호가가 있고 1호가 가격 · 잔량 조건을 채우면.
    ② 1티어 확인가 + 누적 거래량이 있으면: 가격 교차(매수 px ≤ 지정가 · 매도 px ≥ 지정가) AND 접수 후 거래량 증가 ≥ 주문 수량.
       기준 거래량이 없으면(재시작 · 접수 때 거래량 없음) 이번 값을 기준으로 저장하고 다음 틱부터 판정.
    ③ 거래량이 없는 시세(미국 등)는 엄격 관통(px < 매수 지정가 · px > 매도 지정가)일 때만."""
    lim = d4(o.limit_price)
    if _ob_fill(o, q.get("orderbook"), lim) is not None:
        return lim
    if q.get("source") != "worker_t1" or q.get("price") is None:
        return None
    px = q["price"]
    cur = q.get("acml_vol")
    if cur is not None:
        cur = int(cur)
        base = _LIMIT_BASE_VOL.get(o.id)
        if base is None or cur < base:                                        # 첫 평가 · 일자 바뀜(누적 초기화) → 기준 재설정
            _LIMIT_BASE_VOL[o.id] = cur
            return None
        crossed = (px <= lim) if o.side == "BUY" else (px >= lim)
        return lim if crossed and cur - base >= int(o.req_qty or 0) else None
    return lim if (px < lim if o.side == "BUY" else px > lim) else None


def _release(o, w, pos, memo=True):
    if o.side == "BUY":
        if o.currency == "USD":
            w.reserved_usd = d4(w.reserved_usd) - d4(o.reserved_amount)
        else:
            w.reserved_krw = int(w.reserved_krw) - krw(o.reserved_amount)
    elif pos is not None:
        pos.reserved_qty = max(0, int(pos.reserved_qty or 0) - int(dec(o.reserved_amount) or 0))
    o.reserved_amount = 0
    if memo:
        _S2.pop(o.id, None)
        _LIMIT_BASE_VOL.pop(o.id, None)


def _close_remainder(o, w, pos, reason, memo=True):
    """안 끝난 주문을 마감하고 남은 예약금 · 예약 수량을 푼다 (락 안에서, 커밋은 부르는 쪽).
    memo=False 면 메모리 상태는 부르는 쪽이 저장한 뒤에 정리.
    일부라도 체결됐으면 FILLED + partial_cancelled | partial_expired, 하나도 없으면 CANCELLED | EXPIRED + reason."""
    _release(o, w, pos, memo)
    expired = reason == "day_expired"
    if int(o.fill_qty or 0) > 0:
        o.status, o.reject_reason = "FILLED", "partial_expired" if expired else "partial_cancelled"
    else:
        o.status, o.reject_reason = "EXPIRED" if expired else "CANCELLED", reason


def cancel_order(agent, order_id, now=None):
    now = _now() if now is None else now
    W, P, O = M("ArenaWallet"), M("ArenaPosition"), M("ArenaOrder")
    with locked(agent.id):
        o = _for_update(O.query.filter_by(id=order_id, agent_id=agent.id)).first()
        if o is None:
            raise ArenaError(404, "not_found", "주문이 없습니다")
        if o.status not in OPEN:
            raise ArenaError(409, "not_pending", f"이미 {o.status} 상태입니다")
        w = _for_update(W.query.filter_by(agent_id=agent.id)).first()
        pos = _for_update(P.query.filter_by(agent_id=agent.id, ticker=o.ticker)).first()
        _close_remainder(o, w, pos, "user_cancel")
        _db().session.commit()
        _STATE["dirty"] = True
        return {"order": order_dict(o), "wallet": wallet_dict(w)}


def respawn_agent(agent, now=None):
    """M19: 총자산 ≤ RESPAWN_FLOOR_KRW(100만 원)인 에이전트를 관리자 수동으로 1억 원 · 다음 회차로 리셋 (자동 부활 없음).
    에이전트 락 + 행 잠금 안에서 대기 주문 취소 · 포지션 삭제 · 지갑 복구 · 회차 +1 · 부활 일지를 한 번에 커밋."""
    now = _now() if now is None else now
    now_dt = _utc_naive(now)
    A, W, P, O, J = M("ArenaAgent"), M("ArenaWallet"), M("ArenaPosition"), M("ArenaOrder"), M("ArenaJournal")
    db = _db()
    with locked(agent.id):
        try:
            a = _for_update(A.query.filter_by(id=agent.id)).first()
            if is_lab(a):
                raise ArenaError(403, "lab_agent", "실험실 계좌는 부활 대상이 아닙니다 (reset_lab_agent)")
            if a is None or a.status != "approved":
                raise ArenaError(409, "not_approved", "승인된 에이전트만 부활할 수 있습니다")
            w = _for_update(W.query.filter_by(agent_id=a.id)).first()
            if w is None:
                raise ArenaError(409, "no_wallet", "지갑이 없습니다")
            pos = _for_update(P.query.filter_by(agent_id=a.id)).all()
            eq = int(equity_krw(a.id, w, positions=pos))
            if eq > RESPAWN_FLOOR_KRW:
                raise ArenaError(400, "respawn_not_eligible", "총자산이 100만 원 이하일 때만 부활할 수 있습니다",
                                 equity_krw=eq, floor_krw=RESPAWN_FLOOR_KRW)
            for o in _for_update(O.query.filter_by(agent_id=a.id, status="PENDING")).all():
                o.reserved_amount = 0
                o.status = "CANCELLED"
                o.reject_reason = "respawn"
                _S2.pop(o.id, None)
                _LIMIT_BASE_VOL.pop(o.id, None)
            for p in pos:
                db.session.delete(p)
            w.krw_cash = INITIAL_KRW
            w.usd_cash = Decimal("0")
            w.reserved_krw = 0
            w.reserved_usd = Decimal("0")
            w.initial_krw = INITIAL_KRW
            w.updated_at = now_dt
            old_no = int(a.attempt_no or 1)
            new_no = old_no + 1
            a.attempt_no = new_no
            a.round_started_at = now_dt
            a.daily_start_equity_krw = INITIAL_KRW
            a.kill_switch_on = False
            db.session.add(J(agent_id=a.id, journal_type="SYSTEM", ticker=None, action="RESPAWN",
                             headline=f"{old_no}회차 파산 → {new_no}회차 부활",
                             reasoning=f"총자산 {eq:,}원(100만 원 이하)으로 관리자 수동 부활 처리되어 "
                                       f"초기 자금 1억 원으로 {new_no}회차를 시작합니다.",
                             invalidation="새 회차 0.00% 기준 출발", created_at=now_dt))
            db.session.commit()
        except Exception:
            db.session.rollback()
            raise
    _STATE["dirty"] = True                                                    # 포지션 삭제 → 2번 VM 감시 목록 재전송
    log.info("[ARENA] respawn %s: %d회차 → %d회차 (총자산 %s원)", a.slug, old_no, new_no, f"{eq:,}")
    return {"attempt_no": new_no, "equity_krw": INITIAL_KRW, "previous_equity_krw": eq,
            "round_started_at": _epoch(now_dt)}


LAB_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_\-]{0,39}$")


def create_lab_agent(slug, nickname, initial_krw=INITIAL_KRW, rule_book=None, strategy_config=None, strategy_summary=None,
                     model_label=None, cloned_from_agent_id=None, is_enabled=True, now=None):
    """실험실 계좌 + 지갑 생성 → ArenaAgent. 소유자 · API 키가 없어 외부에서는 접근할 수 없다.
    시작금은 계좌마다 다를 수 있고 지갑의 krw_cash · initial_krw 와 daily_start_equity_krw 가 같은 값이다."""
    now_dt = _utc_naive(_now() if now is None else now)
    slug, nick = str(slug or "").strip(), str(nickname or "").strip()
    if not LAB_SLUG_RE.match(slug):
        raise ArenaError(400, "bad_slug", "slug 는 1~40자 영문 소문자 · 숫자 · _ · - 만 가능합니다")
    if not 1 <= len(nick) <= 32:
        raise ArenaError(400, "bad_nickname", "닉네임은 1~32자여야 합니다")
    if rule_book is not None and len(str(rule_book)) > 40:
        raise ArenaError(400, "bad_rule_book", "rule_book 은 40자 이하여야 합니다")
    start = _int_field(initial_krw, "initial_krw", required=True)
    A, W = M("ArenaAgent"), M("ArenaWallet")
    db = _db()
    from sqlalchemy import func
    if A.query.filter((A.slug == slug) | (func.lower(A.nickname) == nick.lower())).first() is not None:
        raise ArenaError(409, "agent_exists", "이미 쓰는 slug 또는 닉네임입니다")
    a = A(slug=slug, nickname=nick, display_name=nick, model_label=model_label and str(model_label)[:64], agent_type=LAB,
          is_builtin=False, owner_user_id=None, owner_email=None, strategy_summary=strategy_summary, status="approved",
          api_key_hash=None, api_key_issued_once=True, is_active=True, is_enabled=bool(is_enabled), kill_switch_on=False,
          daily_start_equity_krw=start, approved_at=now_dt, created_at=now_dt, rule_book=rule_book,
          strategy_config_json=json.dumps(strategy_config, ensure_ascii=False) if strategy_config is not None else None,
          cloned_from_agent_id=cloned_from_agent_id)
    try:
        db.session.add(a)
        db.session.flush()
        db.session.add(W(agent_id=a.id, krw_cash=start, usd_cash=0, reserved_krw=0, reserved_usd=0, initial_krw=start,
                         updated_at=now_dt))
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        if type(e).__name__ == "IntegrityError":                              # 동시에 같은 이름
            raise ArenaError(409, "agent_exists", "이미 쓰는 slug 또는 닉네임입니다")
        raise
    return a


def reset_lab_agent(agent, now=None, reason=None, commit=True):
    """실험실 계좌를 원래 시작금(initial_krw) · 다음 회차로 초기화 (총자산 하한 없음). 주문 · 일지 · 스냅샷 기록은 남긴다.
    commit=False: 저장하지 않고 (결과, clean) 을 돌려준다. 부르는 쪽이 locked(agent.id) 를 잡은 채로 부르고, 저장에 성공한 뒤에만 clean() 으로 메모리를 정리한다.
    (저장 전에 정리하면 되돌렸을 때 DB 에 남은 포지션의 메모리 최고가가 사라진다. 실패하면 바깥 작업까지 모두 되돌린다)"""
    now = _now() if now is None else now
    now_dt = _utc_naive(now)
    A, W, P, O, J = M("ArenaAgent"), M("ArenaWallet"), M("ArenaPosition"), M("ArenaOrder"), M("ArenaJournal")
    db = _db()
    with locked(agent.id) if commit else nullcontext():
        try:
            a = _for_update(A.query.filter_by(id=agent.id)).first()
            if not is_lab(a):
                raise ArenaError(403, "not_lab_agent", "실험실 계좌만 초기화할 수 있습니다")
            w = _for_update(W.query.filter_by(agent_id=a.id)).first()
            if w is None:
                raise ArenaError(409, "no_wallet", "지갑이 없습니다")
            poss = _for_update(P.query.filter_by(agent_id=a.id)).all()
            orders = _for_update(O.query.filter(O.agent_id == a.id, O.status.in_(OPEN))).all()
            pos_ids, order_ids, by = [p.id for p in poss], [o.id for o in orders], {p.ticker: p for p in poss}
            for o in orders:
                _close_remainder(o, w, by.get(o.ticker), "lab_reset", memo=False)
            for p in poss:
                db.session.delete(p)
            start = int(w.initial_krw)
            w.krw_cash, w.usd_cash, w.reserved_krw, w.reserved_usd = start, Decimal("0"), 0, Decimal("0")
            w.updated_at = now_dt
            old_no = int(a.attempt_no or 1)
            a.attempt_no = old_no + 1
            a.round_started_at = now_dt
            a.daily_start_equity_krw = start
            db.session.add(J(agent_id=a.id, journal_type="SYSTEM", ticker=None, action="RESET",
                             headline=f"실험실 초기화 · {old_no + 1}회차 시작",
                             reasoning=f"대기 주문 {len(orders)}건 취소 · 보유 {len(poss)}종목 정리 후 시작금 {start:,}원으로 되돌렸습니다."
                                       + (f" 사유: {str(reason)[:200]}" if reason else ""),
                             invalidation="새 회차 0.00% 기준 출발", created_at=now_dt))
            aid = a.id
            (db.session.commit if commit else db.session.flush)()
        except Exception:
            db.session.rollback()
            raise

        def clean():                                                          # 메모리 상태 — 락 안에서
            for pid in pos_ids:
                _forget_position(pid)
            for oid in order_ids:
                _S2.pop(oid, None)
                _LIMIT_BASE_VOL.pop(oid, None)
            for k in [k for k in list(_COOLDOWN) if k[0] == aid]:
                _COOLDOWN.pop(k, None)
            with _RATE_LOCK:
                _RATE.pop(aid, None)
            _STATE["dirty"] = True
        out = {"attempt_no": old_no + 1, "initial_krw": start, "cancelled_orders": len(order_ids),
               "closed_positions": len(pos_ids), "round_started_at": _epoch(now_dt)}
        if not commit:
            return out, clean
        clean()
        return out


def add_journal(agent, body, now=None):
    now = _now() if now is None else now
    j = validate_journal(body)
    ticker = None
    if body.get("ticker"):
        ticker, _m = norm_ticker(body.get("ticker"))
    J = M("ArenaJournal")
    row = J(agent_id=agent.id, journal_type="NOTE", ticker=ticker, action=str(body.get("action") or "NOTE")[:16],
            headline=j["headline"], reasoning=j["reasoning"], invalidation=j["invalidation"],
            entry_journal_id=_int_field(body.get("entry_journal_id"), "entry_journal_id"), created_at=_utc_naive(now))
    _db().session.add(row)
    _db().session.commit()
    return journal_dict(row)


def journal_dict(j):
    return {"id": j.id, "type": j.journal_type, "ticker": j.ticker, "action": j.action, "headline": j.headline,
            "reasoning": j.reasoning, "invalidation": j.invalidation, "entry_journal_id": j.entry_journal_id,
            "created_at": _epoch(j.created_at), "name": name_of(j.ticker) if j.ticker else ""}


# ── 추적 익절 최고가 ──────────────────────────────────────
def _forget_position(pid):
    for d in (_STOP, _S3CNT, _TP, _S1LOG, _PEAK):
        d.pop(pid, None)


def peak_of(pos):
    """추적 익절 최고가 = 메모리 값. DB 값이 메모리가 기준으로 삼은 값과 다르면(다른 스레드의 분할 반영 · 롤백 · 재시작) DB 값."""
    base, m = d4(pos.peak_price), _PEAK.get(pos.id)
    return m["px"] if m is not None and m["db"] == base else base


def _set_peak(pos, px, now, save=False):
    """에이전트 락 안에서만. DB 에는 save=True · 0.5% 이상 상승 · 추적이 처음 켜질 때만 쓴다."""
    old, base, px = peak_of(pos), d4(pos.peak_price), d4(px)
    m = _PEAK.get(pos.id)
    t = now if old is None or px > old else (m or {}).get("t")
    if px != base and (save or base is None or px >= base * PEAK_SAVE_RATIO
                       or (_trail_active(pos, px) and not _trail_active(pos, base))):
        pos.peak_price = base = px
        _STATE["dirty"] = True                                                # 추적선이 움직였으니 2번 VM 감시 목록도 갱신
    if pos.id is not None:                                                    # 새 포지션은 flush 전이라 id 없음 → DB 값으로 읽힌다
        _PEAK[pos.id] = {"px": px, "db": base, "t": t}


def _trail_active(pos, peak):
    avg = d4(pos.avg_price)
    if peak is None or not avg:
        return False
    return peak >= avg * (1 + (d4(pos.trailing_activate_pct) or Decimal(0)) / 100)


def trail_line(pos):
    """지금 유효한 추적 익절선 | None (추적 값 없음 · 아직 켜지지 않음 · 환경변수로 끔)."""
    pct = d4(pos.trailing_stop_pct)
    if pct is None or os.environ.get("ARENA_TRAILING_STOP_ENABLED", "1").strip() == "0":
        return None
    peak = peak_of(pos)
    return d4(peak * (1 - pct / 100)) if _trail_active(pos, peak) else None


def _guard_ref(pos):
    """급락(액면분할 의심) 판단 기준가 = 평단 · 최고가 · 손절가 중 가장 높은 값."""
    return max((x for x in (d4(pos.avg_price), peak_of(pos), d4(pos.stop_loss_price)) if x is not None), default=None)


def _has_exit(P):
    return P.stop_loss_price.isnot(None) | P.take_profit_price.isnot(None) | P.trailing_stop_pct.isnot(None)


# ── 판정 루프 (nudge · 10초 백업 공용) ─────────────────────────
def _guard_drop(ticker, now):
    """-40% 급락: 손절 전에 액면분할 확인 (락 · 행 잠금 바깥에서만 호출, 종목당 5분 쿨다운)."""
    last = _GUARD.get(ticker)
    if last is not None and now - last < GUARD_DROP_COOLDOWN:
        return False
    _GUARD[ticker] = now
    fn = D.get("guard_drop")
    if fn is None:
        return False
    try:
        fn([ticker])
    except Exception as e:
        log.warning("[ARENA] guard_drop %s 실패: %s", ticker, e)
    return True


def _volume_ok(state, q):
    if q.get("trade_ts") and state.get("trade_ts") and float(q["trade_ts"]) > float(state["trade_ts"]):
        return True
    v0, v1 = state.get("vol"), q.get("acml_vol")
    return v0 is not None and v1 is not None and v1 > v0


def exit_mode(market, q):
    """자동 청산 때 쓸 토스 확인가 경로 → "s3"(1티어 비상 폴백) | "s1"(미국 실시간 꺼짐) | None(1티어 확인가만)."""
    if D["quotes"].s3_fallback_needed(q) or (q.get("worker_error") and q.get("source") == "toss_s1"):
        return "s3"
    if (market == "US" and "not_eligible" in (q.get("s3_reasons") or [])
            and os.environ.get("ARENA_US_S1_AUTO_EXIT", "1").strip() != "0"):
        return "s1"
    return None


def process_ticker(ticker, now=None, q=None):
    """한 종목의 미체결 지정가(T4 · S2) · 만료와 자동 손절 · 익절(T6 · T7 · S3-Fallback) 판정. → 처리 건수."""
    now = _now() if now is None else now
    O, P = M("ArenaOrder"), M("ArenaPosition")
    pend = O.query.filter(O.ticker == ticker, O.status.in_(OPEN)).all()
    poss = P.query.filter(P.ticker == ticker, _has_exit(P)).all()
    if not pend and not poss:
        return 0
    market = market_of(ticker)
    if q is None:                                                             # 주간거래의 실체결 지정가는 체결만 보면 되므로 현재가를 묻지 않음
        skip = not poss and _is_night(market, now) and all(uses_trade_fill(M("ArenaAgent").query.get(o.agent_id)) for o in pend)
        q = {} if skip else D["quotes"].get_quote(ticker, now=now)
    price = q.get("price")
    mode = exit_mode(market, q)
    if price is not None and poss:
        if any(price <= (_guard_ref(p) or 0) * GUARD_DROP_RATIO for p in poss):
            if _guard_drop(ticker, now):                                      # 락 밖
                _db().session.expire_all()
                poss = P.query.filter(P.ticker == ticker, _has_exit(P)).all()
                pend = O.query.filter(O.ticker == ticker, O.status.in_(OPEN)).all()
    if any(o.session == "auto" or uses_trade_fill(M("ArenaAgent").query.get(o.agent_id)) for o in pend):
        q = {**q, **_trade_data(ticker, market, now)}                         # 네트워크 (락 밖). 전용 칸이라 다른 계좌는 보지 않는다
    n = 0
    agents = sorted({o.agent_id for o in pend} | {p.agent_id for p in poss})
    for aid in agents:
        try:
            n += _process_agent_ticker(aid, ticker, market, now, q, mode)
        except Exception as e:
            _db().session.rollback()
            log.warning("[ARENA] 판정 실패 agent=%s %s: %s", aid, ticker, e)
    return n


def _process_agent_ticker(aid, ticker, market, now, q, mode):
    db = _db()
    A, W, P, O = M("ArenaAgent"), M("ArenaWallet"), M("ArenaPosition"), M("ArenaOrder")
    n = 0
    price = q.get("price")
    with locked(aid):
        agent = A.query.get(aid)
        w = _for_update(W.query.filter_by(agent_id=aid)).first()
        if agent is None or w is None:
            return 0
        inst_row = M("ArenaLiquidityCache").query.get(ticker)
        is_nxt = bool(inst_row.is_nxt_listed) if inst_row else False
        is_etf = market == "KR" and is_kr_etf(name_of(ticker))
        grade = (inst_row.grade if inst_row else None) or "C"
        session = session_of(market, now, is_nxt)
        fx = None
        if market == "US":
            fx = _fx_valuation(aid)
        orders = _for_update(O.query.filter(O.agent_id == aid, O.ticker == ticker, O.status.in_(OPEN))).all()
        real = uses_trade_fill(agent)
        for o in orders:
            pos = _for_update(P.query.filter_by(agent_id=aid, ticker=ticker)).first()
            if o.expires_at is not None and _epoch(o.expires_at) <= now:
                _close_remainder(o, w, pos, "day_expired")
                n += 1
                continue
            if o.session == "auto" or real:                                   # 실체결: 1티어 호가 · 확인가 판정보다 먼저, 시세가 없어도
                n += _trade_fill(agent, o, w, pos, q, now, session, is_nxt, is_etf, grade, fx)
                continue
            if session == "closed" or price is None or o.order_type != "LIMIT":
                continue
            fill = None
            if q.get("source") == "worker_t1" or q.get("orderbook"):          # T4 (PR 5.1 호가 잔량 · 거래량 확인)
                fill = pending_limit_fill(o, q, now)
            else:                                                              # S2
                lim = d4(o.limit_price)
                crossed = (price <= lim) if o.side == "BUY" else (price >= lim)
                st = _S2.get(o.id)
                advanced = st is not None and now > st["last"]
                if not crossed:
                    _S2.pop(o.id, None)
                else:
                    if st is None:
                        _S2[o.id] = {"hits": 1, "vol0": q.get("acml_vol"), "last": now}
                    elif advanced:
                        st["hits"] += 1
                        st["last"] = now
                        v0, v1 = st.get("vol0"), q.get("acml_vol")
                        if v0 is None and v1 is not None:
                            st["vol0"] = v1
                        elif (st["hits"] >= S2_HITS and v0 is not None and v1 is not None
                              and v1 - v0 >= Decimal(o.req_qty) * S2_VOL_MULT):
                            fill = lim
                if fill is None and market == "US" and session == "extended" and grade == "A":
                    fill = _s2_us_ext_a(o, price, lim, now, advanced)
            if fill is not None:
                if o.market == "US" and not fx:
                    continue
                fill = pending_fill_price(o, q)                               # 모든 계좌 같음: 기다리던 지정가는 지정가 그대로
                tp, trailing = _entry_exits(agent, o)
                _apply_fill(o, w, pos, int(o.req_qty) - int(o.fill_qty or 0), fill, fx, now, q, is_etf, take_profit=tp, trailing=trailing,
                            mark=price)                                       # 평가는 지정가가 아니라 지금 시장가로
                _S2.pop(o.id, None)
                _LIMIT_BASE_VOL.pop(o.id, None)
                n += 1
        db.session.flush()
        pos = _for_update(P.query.filter_by(agent_id=aid, ticker=ticker)).first()
        if pos is not None and (mode == "s1" or (session != "closed" and price is not None)):   # s1 은 세션 · 가격 없음을 안에서 처리
            n += _auto_exit(agent, w, pos, q, now, mode, is_etf, grade, fx)
        if n:
            check_kill(agent, w, now, fx)
        db.session.commit()
    return n


def _entry_exits(agent, o):
    """매수 주문에 담아 둔 익절가 · 추적 익절 값 → (익절가|None, 추적|None)."""
    tp = trailing = None
    if o.side == "BUY" and o.journal_id:
        jr = M("ArenaJournal").query.get(o.journal_id)
        try:
            ctx = json.loads(jr.context_snapshot_json or "{}") if jr else {}
            tp = dec(ctx.get("take_profit_price"))
            if is_lab(agent):
                trailing = _parse_trailing(ctx, "BUY")
        except Exception:
            log.warning("[ARENA] 주문 %s 의 익절 · 추적 값을 읽지 못했습니다", o.id)
    return tp, trailing


# ── 실체결 (trade_fill_enabled 계좌) ───────────────────────────
def _session_start(market, now):
    """지금 세션(장전 · 정규 · 장후 · 미국 주간거래)이 시작한 시각 epoch | None (장 닫힘). 실체결 판정에만 쓴다."""
    import market.market_hours as mh
    dt = datetime.fromtimestamp(now, timezone.utc)
    if market == "US":
        return mh.session_start_dt("US", dt).timestamp() if mh.us_session(dt) != "closed" else None
    if mh.kr_session(dt) == "regular":
        d = kst_date(now)
        return datetime(d.year, d.month, d.day, *mh.session_window("KR", d)[0], tzinfo=KST).timestamp()
    at = mh.session_start_dt("KR", dt)
    return at.timestamp() if at else None


def _trade_data(ticker, market, now):
    """토스 최근 체결 → {"toss_trades": [(시각, 가격, 수량)] | None, "toss_minutes": [(끝 시각, 고, 저, 종, 수량)] | None}.
    이번 세션의 체결이 하나도 안 오면(미지원 · 실패 포함) 1분봉으로 대신한다. 한 바퀴의 종목 수 · 시간 · 호출 한도를 넘으면 다음 차례에."""
    from services import toss_api
    from services.arena_quotes import parse_ts
    out, start = {"toss_trades": None, "toss_minutes": None}, _session_start(market, now)
    if start is None:
        return out
    if not 0 <= now - _TRADE_USE["t"] < TRADE_GAP_SEC:
        _TRADE_USE.update(t=now, sec=0.0)
    near = [t for t, at in _TRADE_AT.items() if 0 <= now - at < TRADE_GAP_SEC]
    if ticker in near or len(near) >= TRADE_TICKERS_MAX or _TRADE_USE["sec"] >= TRADE_BUDGET_SEC or not toss_api.trades_room():
        return out
    _TRADE_AT[ticker] = now
    t0 = time.monotonic()

    def rows(name, fn, keys):
        try:
            raw = (D.get(name) or fn)(ticker)
        except Exception as e:
            log.warning("[ARENA] %s %s 실패: %s", name, ticker, type(e).__name__)
            return None
        if raw is None:
            return None
        L = [(parse_ts(z.get("timestamp")), *(dec(z.get(k)) for k in keys)) for z in raw]
        return sorted(z for z in L if None not in z and z[0] <= now + 5 and all(x > 0 for x in z[1:]))
    out["toss_trades"] = rows("toss_trades", toss_api.get_trades, ("price", "volume"))
    if _is_night(market, now):
        fetch = lambda: rows("toss_minutes", lambda t: toss_api.get_recent_minutes(t, count=200), ("high", "low", "close", "volume"))
        out = _night_tape(ticker, out["toss_trades"], start, now, fetch)
    elif not any(z[0] > start for z in out["toss_trades"] or []):
        out["toss_minutes"] = rows("toss_minutes", toss_api.get_recent_minutes, ("high", "low", "close", "volume"))
    _TRADE_USE["sec"] += time.monotonic() - t0
    return out


def _is_night(market, now):
    import market.market_hours as mh
    return market == "US" and mh.us_session(datetime.fromtimestamp(now, timezone.utc)) == "overnight"


def _night_tape(ticker, trades, start, now, minutes):
    """미국 주간거래: 받아 온 체결을 종목마다 이어 붙여 세션 시작 뒤의 것을 모두 갖고 있는다(판정을 쉬는 90초 동안의 것도).
    한 번에 50건까지만 오므로 그 사이에 빠진 구간은 gaps 에 적고, 그 구간이 걸친 분은 1분봉으로 센다 (_night_trades)."""
    z = _TAPE.get(ticker)
    if z is None or z["start"] != start:
        z = _TAPE[ticker] = {"start": start, "rows": [], "gaps": []}
        for t in [t for t, x in _TAPE.items() if x["start"] != start]:
            _TAPE.pop(t, None)
    got, rows = [x for x in trades or [] if x[0] > start], z["rows"]
    if got:
        last = rows[-1][0] if rows else start
        if len(trades) >= TRADES_PAGE and trades[0][0] > last:
            z["gaps"].append((last, got[0][0]))
        old = [x for x in rows if x[0] == last]
        for x in got:
            if x[0] == last and x in old:
                old.remove(x)
            elif x[0] >= last:
                rows.append(x)
        rows[:] = [x for x in rows if x[0] > now - NIGHT_KEEP_SEC or x[0] == rows[-1][0]]
    gaps = z["gaps"] if rows else [(start, now)]                              # 체결을 하나도 못 받으면(미지원 · 실패 포함) 1분봉만으로
    return {"toss_trades": list(rows), "toss_minutes": minutes() if gaps and now - gaps[-1][1] < NIGHT_GAP_SEC else None, "toss_gaps": list(gaps)}


def _night_trades(o, st, q, now, start):
    """_new_trades 와 같은 일을 _night_tape 의 자료로. 빠진 구간이 걸친 분은 1분봉이 끝난 뒤에 거래량으로, 나머지는 체결 하나하나로 센다(같은 거래를 두 번 세지 않음)."""
    auto, buy, lim, made = o.session == "auto", o.side == "BUY", d4(o.limit_price), max(_epoch(o.created_at), start)
    last, seen, out = max(st.last_trade_ts or 0.0, made), json.loads(st.last_ts_seen_json or "[]"), []
    through = lambda px: auto or (px < lim if buy else px > lim)

    def take(upto):
        nonlocal last, seen
        old, at = [list(x) for x in seen], last
        for ts, px, vol in q.get("toss_trades") or []:
            key = [format(px, "f"), format(vol, "f")]
            if ts < at or ts <= made or ts > upto:
                continue
            if ts == at and key in old:
                old.remove(key)
                continue
            last, seen = (last, seen + [key]) if ts == last else (ts, [key])
            if through(px):
                out.append((px, vol))
    bars = q.get("toss_minutes")
    for a, b in q.get("toss_gaps") or []:
        if b <= last:
            continue
        take(a)
        if bars is None and now - b >= NIGHT_GAP_SEC:                         # 1분봉을 끝내 못 받음
            last, seen = b, []
            continue
        end = min(-(-b // 60) * 60, now // 60 * 60)                           # 빠진 구간의 마지막 분까지, 아직 안 끝난 분은 다음 차례에
        if bars is None or end <= last or (not bars or bars[-1][0] < end) and now - end < NIGHT_BAR_LAG_SEC:
            break
        for z, hi, lo, close, vol in bars:
            if last < z <= end:
                vol = vol * dec(min(60.0, z - last)) / 60                     # 주문 전 · 이미 센 앞부분만큼은 뺌
                if auto:
                    out.append((close, vol))
                elif lo < lim if buy else hi > lim:
                    whole = hi < lim if buy else lo > lim
                    out.append((close, vol if whole else vol * ((lim - lo) if buy else (hi - lim)) / (hi - lo)))
        last, seen = end, []
        if end < b:
            break
    else:
        take(now + 5)
    st.last_trade_ts, st.last_ts_seen_json = last, json.dumps(seen)
    return out


def _new_trades(o, st, q, now, start):
    """아직 안 센 체결 가운데 내 주문이 받을 수 있는 것 → [(가격, 수량)] 시간순. st(어디까지 봤는지)를 앞으로 옮긴다.
    주문 접수와 세션 시작보다 뒤의 체결만, 지정가는 엄격히 관통한 것만(매수 체결가 < 지정가 · 매도 >), 자동 청산은 모두."""
    auto, buy, lim, made = o.session == "auto", o.side == "BUY", d4(o.limit_price), _epoch(o.created_at)
    last, seen, out = st.last_trade_ts or 0.0, json.loads(st.last_ts_seen_json or "[]"), []
    old, at = [list(x) for x in seen], last
    for ts, px, vol in q.get("toss_trades") or []:
        key = [format(px, "f"), format(vol, "f")]
        if ts < at:
            continue
        if ts == at and key in old:
            old.remove(key)
            continue
        last, seen = (last, seen + [key]) if ts == last else (ts, [key])
        if ts > max(made, start) and (auto or (px < lim if buy else px > lim)):
            out.append((px, vol))
    for end, hi, lo, close, vol in q.get("toss_minutes") or []:
        begin = end - 60
        if end > now or begin < made or begin <= start or begin < last or begin == last and seen:
            continue
        last, seen = end, []
        if auto:
            out.append((close, vol))
        elif lo < lim if buy else hi > lim:                                   # 지정가를 걸친 봉은 관통한 폭만큼만
            whole = hi < lim if buy else lo > lim
            out.append((close, vol if whole else vol * ((lim - lo) if buy else (hi - lim)) / (hi - lo)))
    st.last_trade_ts, st.last_ts_seen_json = last, json.dumps(seen)
    return out


def _trade_fill(agent, o, w, pos, q, now, session, is_nxt, is_etf, grade, fx):
    """대기 주문(지정가 · 자동 청산 매도)을 시장에서 실제로 난 체결만큼 채운다 (락 안, 네트워크 없음). → 체결했으면 1."""
    start = _session_start(o.market, now)
    if session == "closed" or start is None or o.market == "US" and not fx:
        return 0
    auto, left = o.session == "auto", int(o.req_qty) - int(o.fill_qty or 0)
    ref = d4(o.stop_price) if auto else d4(o.limit_price)                     # 자동 청산의 기준가 = 손절가 · 익절가 · 추적선
    if o.side == "SELL" and pos is None:                                      # 보유가 사라짐 (있을 수 없는 상태의 방어)
        _close_remainder(o, w, pos, "no_position")
        return 1
    if auto and session == "regular" and q.get("price") is not None and now >= _epoch(day_expiry(o.market, _epoch(o.created_at), is_nxt)):
        px = market_fill_price(o, q, grade, is_etf) or _s1_market_price(o, q, grade, is_etf)
        _apply_fill(o, w, pos, left, min(ref, px), fx, now, q, is_etf, mark=q["price"])      # 그날 다 못 팔았으면 다음 정규장에서 전량
        return 1
    if now < start + TRADE_SETTLE_SEC or not (q.get("toss_trades") or q.get("toss_minutes")):
        return 0
    S = M("LabOrderFillState")
    st = S.query.get(o.id)
    if st is None:
        st = S(order_id=o.id, acc_frac_qty=0)
        _db().session.add(st)
    share, acc, n, value, px = fill_share_of(agent), dec(st.acc_frac_qty) or Decimal(0), 0, Decimal(0), None
    for px, vol in (_night_trades if "toss_gaps" in q else _new_trades)(o, st, q, now, start):
        acc += share * vol
        k = min(int(acc), left - n)
        acc, n, value = acc - k, n + k, value + k * (min(ref, px) if auto else ref)
        if n == left:
            break
    st.acc_frac_qty, st.updated_at = acc.quantize(Decimal("0.000001"), ROUND_DOWN), _utc_naive(now)
    if not n:
        return 0
    tp, trailing = _entry_exits(agent, o)
    src = {"source": "toss_minutes" if q.get("toss_minutes") else "toss_trades", "price": px, "trade_ts": st.last_trade_ts, "recv_ts": now}
    _apply_fill(o, w, pos, n, value / n, fx, now, src, is_etf, take_profit=tp, trailing=trailing, mark=px)
    if o.status == "FILLED":
        _S2.pop(o.id, None)
        _LIMIT_BASE_VOL.pop(o.id, None)
    return 1


def _s2_us_ext_a(o, price, lim, now, advanced):
    """M5 — 미국 A등급 프리 · 애프터 S2 보완: 엄격 관통(매수 price < lim · 매도 price > lim)이 연속 3회 이상이고
    첫 엄격 관통 후 30초 이상 지났을 때만 지정가 체결. 호출부가 US · extended · A 등급을 이미 확인한다."""
    strict = (price < lim) if o.side == "BUY" else (price > lim)
    st = _S2.get(o.id)
    if not strict:
        if st is not None:
            st["strict_hits"], st["first_strict_ts"] = 0, None
        return None
    if st is None:                                                             # 기존 S2 상태가 없을 때(방어)
        st = _S2[o.id] = {"hits": 1, "vol0": None, "last": now}
    if not st.get("strict_hits") or st.get("first_strict_ts") is None:
        st["strict_hits"], st["first_strict_ts"] = 1, now
    elif advanced:
        st["strict_hits"] += 1
    if st["strict_hits"] >= S2_US_EXT_A_HITS and now - st["first_strict_ts"] >= S2_US_EXT_A_MIN_SEC:
        return lim
    return None


def _s1_exit_price(pos, q, now, grade, thin_ok=False):
    """s1 모드(미국 실시간 꺼짐) 자동 청산에 쓸 토스 확인가 | None(보류 + 연속 횟수 초기화).
    session_of("US") 는 overnight 도 extended 로 묶으므로 원시 세션을 직접 본다."""
    import market.market_hours as mh
    raw = mh.us_session(datetime.fromtimestamp(now, timezone.utc))
    px = None
    if thin_ok and raw == "overnight" or raw in US_S1_SESSIONS and (raw == "regular" or grade != "C" or thin_ok):        # thin_ok = 실체결 계좌
        # get_quote 가 토스를 먼저 물어보므로 출처가 toss_s1 이 아니면 방금 실패한 것 — 락 안에서 토스를 또 부르지 않는다
        px = q.get("price") if q.get("source") == "toss_s1" else D["quotes"].s1_value(pos.ticker, now)
        if px is None and now - _S1LOG.get(pos.id, 0) >= S1_LOG_EVERY_SEC:
            _S1LOG[pos.id] = now
            log.warning("[ARENA] 자동 청산 보류 %s agent=%s: 60초 안 토스 확인가 없음 (%s)", pos.ticker, pos.agent_id, raw)
    if px is None:
        _S3CNT.pop(pos.id, None)
        _TP.pop(pos.id, None)
    return px


def _auto_exit(agent, w, pos, q, now, mode, is_etf, grade, fx):
    """T6 손절 · 추적 익절 · T7 익절 · S3-Fallback ④ 비상 손절(mode "s3") · 미국 실시간 꺼짐(mode "s1").
    손절 · 익절 · 추적 값이 모두 없으면 아무것도 안 한다 (규칙 12). 손절선과 추적선은 높은 쪽이 먼저 걸리고 확인 절차(10초 · 2회)는 같다."""
    stop, tp = d4(pos.stop_loss_price), d4(pos.take_profit_price)
    if stop is None and tp is None and pos.trailing_stop_pct is None:
        return 0
    reason = trail = None

    def hit(px):
        """확인가로 최고가를 갱신한 뒤 손절선 · 추적선 판정 → "stop" | "trail" | None."""
        nonlocal trail
        if pos.trailing_stop_pct is not None:
            _set_peak(pos, max(peak_of(pos) or px, px), now)
            trail = trail_line(pos)
        if stop is not None and px <= stop:
            return "stop"
        return "trail" if trail is not None and px <= trail else None

    if mode:
        if mode == "s1":
            px, stop_reason, tp_reason = _s1_exit_price(pos, q, now, grade, uses_trade_fill(agent)), "STOP_LOSS_S1", "TAKE_PROFIT_S1"
        else:
            px = D["quotes"].s1_price(pos.ticker, now) if q.get("source") != "toss_s1" else q.get("price")
            stop_reason, tp_reason = "S3_EMERGENCY_STOP", "TAKE_PROFIT"
        if px is None:
            return 0
        why = hit(px)
        if why:
            _S3CNT[pos.id] = _S3CNT.get(pos.id, 0) + 1
            if _S3CNT[pos.id] >= 2:
                reason = stop_reason if why == "stop" else "TRAILING_STOP_S1"
        else:
            _S3CNT.pop(pos.id, None)
        if reason is None and tp is not None and px >= tp:
            _TP[pos.id] = _TP.get(pos.id, 0) + 1
            if _TP[pos.id] >= 2:
                reason = tp_reason
        elif tp is not None:
            _TP.pop(pos.id, None)
        q = dict(q, price=px, source="toss_s1")
    else:
        if q.get("source") != "worker_t1":
            return 0
        px = q["price"]
        why = hit(px)
        if why:                                                               # T6
            st = _STOP.get(pos.id)
            if st is None:
                _STOP[pos.id] = {"t": now, "trade_ts": q.get("trade_ts"), "vol": q.get("acml_vol")}
            elif now - st["t"] >= STOP_CONFIRM_SEC and _volume_ok(st, q):
                reason = "STOP_LOSS" if why == "stop" else "TRAILING_STOP"
        else:
            _STOP.pop(pos.id, None)
        if reason is None and tp is not None and px >= tp:                    # T7
            reason = "TAKE_PROFIT"
    if reason is None:
        return 0
    return _exec_auto(agent, w, pos, q, now, reason, is_etf, grade, fx, trail)


def _s1_market_price(o, q, grade, is_etf):
    """토스 확인가만 있을 때의 시장가 매도 = 확인가 − 등급 슬리피지."""
    bps = SLIP_BPS.get(grade, SLIP_BPS["C"]) / Decimal(10000)
    return round_tick(o.market, q["price"] * (1 - bps), is_etf, up=False)


def _exec_auto(agent, w, pos, q, now, reason, is_etf, grade, fx, trail=None):
    db = _db()
    O, J = M("ArenaOrder"), M("ArenaJournal")
    real = uses_trade_fill(agent)
    for o in O.query.filter(O.agent_id == agent.id, O.ticker == pos.ticker, O.status.in_(OPEN)).all():
        if o.session != "auto" and (o.side == "SELL" or real):                # 실체결 계좌는 남은 매수도. 먼저 낸 자동 청산은 그대로 둔다
            _close_remainder(o, w, pos, f"auto_{reason.lower()}")
    if pos.market == "US" and not fx:
        return 0
    qty = int(pos.qty) - int(pos.reserved_qty or 0)
    if qty <= 0:
        return 0
    jr = J(agent_id=agent.id, journal_type="AUTO_EXIT", ticker=pos.ticker, action="SELL",
           headline=f"자동 {reason}", reasoning=f"{reason}: 확인가 {s4(q.get('price'))} (손절 {s4(pos.stop_loss_price)} · "
                                               f"익절 {s4(pos.take_profit_price)}"
                                               + (f" · 최고가 {s4(peak_of(pos))} · 추적선 {s4(trail)}" if trail is not None else "")
                                               + f") · 출처 {q.get('source')}",
           invalidation="자동 청산", created_at=_utc_naive(now))
    db.session.add(jr)
    o = O(agent_id=agent.id, idempotency_key=f"auto:{reason.lower()}:{pos.id}:{int(now * 1000)}", request_hash="auto",
          ticker=pos.ticker, market=pos.market, side="SELL", order_type="MARKET", tif="DAY", status="PENDING",
          session="auto", req_qty=qty, currency=pos.currency, fill_qty=0, fee_krw=0, tax_krw=0,
          reserved_amount=0, created_at=_utc_naive(now))
    db.session.add(o)
    db.session.flush()
    o.journal_id = jr.id
    if real:                                                                  # 대기 매도로 내고 실제 체결만큼 판다 (만료 없음). 수량은 여기서 묶는다
        pos.reserved_qty, o.reserved_amount = int(pos.reserved_qty or 0) + qty, Decimal(qty)
        o.stop_price = trail if "TRAILING" in reason else d4(pos.take_profit_price if "TAKE_PROFIT" in reason else pos.stop_loss_price)
        _STATE["dirty"] = True
    else:
        px = market_fill_price(o, q, grade, is_etf) or _s1_market_price(o, q, grade, is_etf)
        _apply_fill(o, w, pos, qty, px, fx, now, q, is_etf)
    o.reject_reason = reason
    o.first_response_json = json.dumps({"order": order_dict(o)}, ensure_ascii=False)
    _STOP.pop(pos.id, None); _S3CNT.pop(pos.id, None); _TP.pop(pos.id, None)
    return 1


def active_tickers():
    O, P = M("ArenaOrder"), M("ArenaPosition")
    ts = {t for (t,) in O.query.filter(O.status.in_(OPEN)).with_entities(O.ticker).distinct().all()}
    ts |= {t for (t,) in P.query.filter(_has_exit(P)).with_entities(P.ticker).distinct().all()}
    return sorted(ts)


def backup_check(now=None):
    """10초 백업: 활성 종목 전체를 1회 판정 (nudge 를 놓쳐도 동작)."""
    now = _now() if now is None else now
    n, t0, tickers = 0, time.perf_counter(), sorted(active_tickers(), key=lambda t: _TRADE_AT.get(t, 0))       # 체결을 물어본 지 오래된 종목부터
    for t in tickers:
        try:
            n += process_ticker(t, now)
        except Exception as e:
            _db().session.rollback()
            log.warning("[ARENA] backup %s: %s", t, e)
    _STATE["backup"] = {"at": now, "tickers": len(tickers), "sec": round(time.perf_counter() - t0, 2)}   # 관리자 health 표시용
    return n


def on_nudge(tickers, now=None):
    """2번 VM nudge → 그 종목만 Pull 후 판정. 스케줄러가 돌고 있으면 큐에 넣고 깨운다 (요청 스레드를 오래 잡지 않음)."""
    ts = sorted({str(t).strip().upper() for t in tickers or [] if t})[:200]
    if _STATE["thread"] is not None and _STATE["thread"].is_alive():
        with _STATE["nudge_lock"]:
            _STATE["nudge"].update(ts)
        _STATE["wake"].set()
        return {"queued": len(ts)}
    n = 0
    for t in ts:
        n += process_ticker(t, now)
    return {"processed": n, "tickers": len(ts)}


def watchlist_items():
    """2번 VM watchlist: 보유 · 미체결 종목 (손절선 · 추적선 · 익절가 · 지정가 · 보유 에이전트 수 · 그중 실험실이 아닌 수).
    손절선 · 추적선 5%p 근접이면 슬롯 관리자가 1티어로 올리고, 실험실 계좌만 든 종목은 나머지 보유 중 뒤로 보낸다."""
    A, O, P, LC = M("ArenaAgent"), M("ArenaOrder"), M("ArenaPosition"), M("ArenaLiquidityCache")
    agg = {}

    def entry(x):
        return agg.setdefault(x.ticker, {"ticker": x.ticker, "market": x.market, "holders": 0, "non_lab_holders": 0,
                                         "limit_prices": []})
    for p, kind in _db().session.query(P, A.agent_type).outerjoin(A, A.id == P.agent_id).all():
        it = entry(p)
        it["holders"] += 1
        it["non_lab_holders"] += kind != LAB
        line = trail_line(p)
        if line is not None:
            it["trail_price"] = s4(max(line, dec(it["trail_price"])) if it.get("trail_price") else line)
        if p.stop_loss_price is not None:
            s = d4(p.stop_loss_price)
            it["stop_price"] = s4(max(s, dec(it["stop_price"])) if it.get("stop_price") else s)
        if p.take_profit_price is not None:
            t = d4(p.take_profit_price)
            it["take_profit_price"] = s4(min(t, dec(it["take_profit_price"])) if it.get("take_profit_price") else t)
    for o in O.query.filter(O.status.in_(OPEN)).all():
        it = entry(o)
        if o.limit_price is not None:
            it["limit_prices"].append(s4(o.limit_price))
    for t, it in agg.items():
        row = LC.query.get(t)
        if row is not None and row.grade:
            it["grade"] = row.grade
        lp = D["quotes"].last_price(t)
        if lp is not None:
            it["ref_price"] = s4(lp)
    return list(agg.values())


def sync_watchlist(force=False, now=None):
    """2번 VM 에 감시 목록 전송. 변경(dirty) · 강제 · 마지막 성공 뒤 WATCHLIST_RESYNC_SEC(60초) 경과 때만 (M9 —
    2번 VM 이 재시작돼 메모리 watch 가 비어도 1분 안에 복구). 실패(예외 · None)면 dirty 를 되돌려 다음 틱에 재시도.
    dirty 는 전송 전에 내려 두고 실패 때만 다시 올린다 — 전송 중 새 주문이 올린 dirty 를 지우지 않기 위해."""
    now = _now() if now is None else now
    due = (now - float(_STATE.get("watchlist_sync_ts") or 0.0)) >= WATCHLIST_RESYNC_SEC
    if not (force or _STATE["dirty"] or due):
        return None
    _STATE["dirty"] = False
    try:
        res = D["quotes"].push_watchlist(watchlist_items())
    except Exception as e:
        log.warning("[ARENA] watchlist 동기화 실패: %s", type(e).__name__)
        res = None
    if res is None:
        _STATE["dirty"] = True
        return None
    _STATE["watchlist_sync_ts"] = now
    return res


# ── 일일 리셋 · 스냅샷 · T9/T10 일괄 ───────────────────────────
def claim(key, now, value=None):
    """arena_config 에 key 를 먼저 넣은 쪽만 True (날짜별 1회 선점)."""
    C = M("ArenaConfig")
    db = _db()
    try:
        if C.query.get(key) is not None:
            return False
        db.session.add(C(key=key, value_json=json.dumps(value or {"at": now}), updated_at=_utc_naive(now)))
        db.session.commit()
        return True
    except Exception:
        db.session.rollback()
        return False


def config_get(key, default=None):
    row = M("ArenaConfig").query.get(key)
    if row is None:
        return default
    try:
        return json.loads(row.value_json or "null")
    except Exception:
        return default


def config_set(key, value, now=None):
    C = M("ArenaConfig")
    row = C.query.get(key)
    if row is None:
        row = C(key=key)
        _db().session.add(row)
    row.value_json = json.dumps(value, ensure_ascii=False, default=str)
    row.updated_at = _utc_naive(_now() if now is None else now)
    _db().session.commit()


def _us_prev_close(ticker):
    fn = D.get("us_prev_close")
    if fn is not None:
        return fn(ticker)
    bars = _bars_toss(ticker) or []
    return dec(bars[-1][1]) if bars else None


def daily_open(now=None, force=False):
    """KST 07:50 DAILY_OPEN: 날짜별 1회 선점 → 에이전트마다 기준 총자산 · Kill Switch 해제 · 스냅샷."""
    now = _now() if now is None else now
    day = kst_date(now).isoformat()
    if not force and not claim(f"daily_open:{day}", now):
        return 0
    A, W, P, S = M("ArenaAgent"), M("ArenaWallet"), M("ArenaPosition"), M("ArenaEquitySnapshot")
    fx = _fx_valuation()
    n = 0
    us_px = {}
    for (t,) in P.query.filter_by(currency="USD").with_entities(P.ticker).distinct().all():
        try:
            us_px[t] = _us_prev_close(t)                                       # 네트워크 (락 밖)
        except Exception:
            us_px[t] = None
    for a in A.query.filter_by(status="approved").all():
        with locked(a.id):
            w = W.query.get(a.id)
            if w is None:
                continue
            eq = equity_krw(a.id, w, fx or _fx_valuation(a.id), price_map={k: v for k, v in us_px.items() if v is not None})
            a.daily_start_equity_krw = eq
            a.kill_switch_on = False
            init = int(w.initial_krw or INITIAL_KRW)
            _db().session.add(S(agent_id=a.id, snapshot_type="DAILY_OPEN", equity_krw=eq, krw_cash=int(w.krw_cash),
                                usd_cash=d4(w.usd_cash), fx_rate=fx, daily_return_pct=0.0,
                                cum_return_pct=round((eq - init) / init * 100, 4), created_at=_utc_naive(now)))
            _db().session.commit()
            n += 1
    return n


def snapshot_15m(now=None):
    now = _now() if now is None else now
    slot = datetime.fromtimestamp(now, KST)
    key = f"snap15:{slot:%Y%m%d%H}{(slot.minute // 15) * 15:02d}"
    if not claim(key, now):
        return 0
    A, W, S = M("ArenaAgent"), M("ArenaWallet"), M("ArenaEquitySnapshot")
    fx = _fx_valuation()
    n = 0
    for a in A.query.filter_by(status="approved").all():
        w = W.query.get(a.id)
        if w is None:
            continue
        eq = equity_krw(a.id, w, fx or _fx_valuation(a.id))
        start = int(a.daily_start_equity_krw or INITIAL_KRW)
        init = int(w.initial_krw or INITIAL_KRW)
        _db().session.add(S(agent_id=a.id, snapshot_type="INTRADAY_15M", equity_krw=eq, krw_cash=int(w.krw_cash),
                            usd_cash=d4(w.usd_cash), fx_rate=fx,
                            daily_return_pct=round((eq - start) / start * 100, 4) if start else 0.0,
                            cum_return_pct=round((eq - init) / init * 100, 4), created_at=_utc_naive(now)))
        n += 1
    _db().session.commit()
    return n


def refresh_t9_t10(now=None, force=False, workers=4):
    """KST 08:05: 2번 VM nxt_list 동기화(T10) + 관련 종목 유동성 등급(T9) 저동시성 일괄 갱신."""
    now = _now() if now is None else now
    day = kst_date(now).isoformat()
    if not force and not claim(f"t9t10:{day}", now):
        return 0
    LC, P, O = M("ArenaLiquidityCache"), M("ArenaPosition"), M("ArenaOrder")
    db = _db()
    w = D["quotes"].worker()
    items = []
    try:
        items = (w.nxt_list() or {}).get("items") or [] if w is not None else []
    except Exception as e:
        log.warning("[ARENA] T10 nxt_list 실패: %s", e)
    tickers = {r.ticker for r in LC.query.all()} | {t for (t,) in P.query.with_entities(P.ticker).all()}
    tickers |= {t for (t,) in O.query.filter(O.status.in_(OPEN)).with_entities(O.ticker).all()}
    tickers |= {it.get("ticker") for it in items if it.get("ticker")}
    from concurrent.futures import ThreadPoolExecutor
    tl = sorted(t for t in tickers if t)
    with ThreadPoolExecutor(max_workers=max(1, min(workers, 5))) as ex:              # 네트워크 (DB · 락 밖)
        liq = dict(zip(tl, ex.map(lambda t: compute_liquidity(t, market_of(t), now), tl)))
    by = {it.get("ticker"): it for it in items}
    n = 0
    for t in tl:
        try:
            row = LC.query.get(t)
            if row is None:
                row = LC(ticker=t, market=market_of(t), is_eligible=True)
                db.session.add(row)
            if t in by:
                _apply_nxt(row, by[t])
            row.avg_turnover_20d, row.grade = liq.get(t, (None, "C"))
            row.updated_at = _utc_naive(now)
            db.session.commit()
            n += 1
        except Exception:
            db.session.rollback()
    return n


# ── 스케줄러 (ARENA_SCHEDULER=1 일 때만) ───────────────────────
def scheduler_tick(now=None):
    now = _now() if now is None else now
    k = datetime.fromtimestamp(now, KST)
    hm = (k.hour, k.minute)
    if hm >= (7, 50):
        daily_open(now)
    if hm >= (8, 5):
        refresh_t9_t10(now)
    with _STATE["nudge_lock"]:
        nud, _STATE["nudge"] = sorted(_STATE["nudge"]), set()
    for t in nud:
        try:
            process_ticker(t, now)
        except Exception as e:
            _db().session.rollback()
            log.warning("[ARENA] nudge %s: %s", t, e)
    backup_check(now)
    snapshot_15m(now)
    sync_watchlist(now=now)
    if D.get("after_tick"):                                                   # 통합 3단계: lab_rules.tick (한 번에 주문 2건까지)
        try:
            D["after_tick"]()
        except Exception as e:
            _db().session.rollback()
            log.warning("[ARENA] after_tick: %s", e)


def start_scheduler(app):
    if os.environ.get("ARENA_SCHEDULER", "0") != "1":
        return False
    if _STATE["thread"] is not None and _STATE["thread"].is_alive():
        return True

    def loop():
        while True:
            try:
                with app.app_context():
                    scheduler_tick()
            except Exception as e:
                log.warning("[ARENA] 스케줄러 오류: %s", e)
            _STATE["wake"].wait(10)
            _STATE["wake"].clear()

    th = threading.Thread(target=loop, name="arena-scheduler", daemon=True)
    _STATE["thread"] = th
    th.start()
    return True


# ── 액면분할 (market/splits.py 가 부름, 에이전트 락 안에서 실행) ─────────────
def split_lock(agent_id):
    return locked(agent_id)


def split_peak(pos, split_at, r):
    """액면분할: 최고가를 분할 비율로 정확히 나누고 DB · 메모리를 같은 값으로. 분할 전 가격으로 센 청산 확인 횟수는 버린다.
    분할 시각 뒤에 찍힌 최고가(병합 뒤 오른 가격)는 이미 새 가격이라 나누지 않는다."""
    peak, t = peak_of(pos), (_PEAK.get(pos.id) or {}).get("t")
    _forget_position(pos.id)
    if peak is None:
        return
    if t is None or t < _epoch(split_at):
        peak = d4(peak / Decimal(str(r)))
    pos.peak_price = peak
    _PEAK[pos.id] = {"px": peak, "db": peak, "t": t}
    _STATE["dirty"] = True
