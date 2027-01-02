"""실험실 · 아레나 통합 4단계 — 노코드 감시형 봇. 설정(strategy_config_json)대로 종목을 지켜보다가 조건이 맞을 때만 아레나에 주문.

아레나 10초 루프 끝에서 lab_rules.tick 다음에 tick() 이 불리고(ARENA_SCHEDULER=1 인 프로세스만, 새 스레드 없음) 20초에 한 번 돎.
감시 값(목표가 · 현재가 · 남은 거리 · 기준값)은 메모리에만 두고 DB 에는 쓰지 않음. 화면은 snapshot() 을 읽음.
  manage : 오래된 대기 주문 취소 + 보유 만기 · 당일 청산 · 종가 손절 · 나눠서 익절 매도. LAB_RUNNER_ENABLED 와 무관하게 늘 돎
  watch  : 후보 시세 1묶음 → 일봉 · 1분봉(한 번에 시간 한도 안에서만) → 목표가 → 조건이 맞으면 매수
LAB_RUNNER_ENABLED=1 일 때만 새로 삼(기본 0). 손절 · 익절 · 추적 익절은 주문에 담아 보내고 판정은 원장(arena_exchange)이 함.
규칙 봇의 계산(rule_data._LOCK)이 도는 동안에는 1분봉을 받지 않음.
  grow   : 나눠서 매수(split_buy)의 2 · 3차. 새 매수와 같은 제한(매수 시간 · 안전장치 · LAB_RUNNER_ENABLED)을 따름
  open_night : 주간거래 봇(저녁 급등주)의 지정가를 뉴욕 20:00:00 에 한꺼번에 냄 (services/night_movers.py 가 부름, 놓치면 tick 이)
  prefill : 전일 확정 지표(골든크로스 · MACD …)를 장 마감 30분 뒤부터 남는 시간에 조금씩 계산해 ai_cache lab_prefilter:{시장}:{기준일} 한 줄로. 후보 고르기 · 미리보기는 이 줄을 읽기만 함
수급 · 실적 · 공매도(_late)는 다른 조건을 모두 채워 막 사거나 팔 종목만, 뒤에서(D["bg"]) 받아 30분 동안 다시 씀 — 받는 동안 이 루프는 기다리지 않고 다음 차례에 봄.
"""
import json
import logging
import math
import os
import re
import threading
import time
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import bots.bot_risk as BR
import bots.rule_data as R
import bots.rule_volume as V
import market.market_hours as MH
from services import arena_exchange as EX, lab_config as LC, lab_rules as LR, lab_rules_eval as LE, night_movers as NM
from services.arena_fx import FxError, dec
from services.arena_quotes import parse_ts

log = logging.getLogger("lab_runner")

CYCLE = 20                      # 감시 주기(초)
MAX_TICKERS, MAX_PER_BOT = 120, LC.MAX_PER_BOT      # 봇마다의 상한은 설정(max_watch_per_bot, 최대 50)을 따름
MAX_SEND = 4                    # 한 번에 보내는 주문 수
MAX_MINUTE, NEAR_PCT = 10, 2.0  # 1분봉: 한 번에 볼 종목 수, 목표가까지 이만큼(%) 가까울 때만
DAILY_SEC, MINUTE_SEC, SEND_SEC, TIER_SEC = 4, 4, 6, 2      # 한 번에 쓰는 시간 한도(초). 아레나 자동 청산이 밀리지 않게
HELD_SEC = 2                    # 매도 조건식을 볼 보유 종목의 일봉 · 1분봉 (감시와 따로)
MINUTE_AGE = 5                  # 1분봉이 이보다(분) 오래됐으면 매수하지 않음
VWAP_BARS = 5                   # vwap 봇은 개장 뒤 이만큼(분 · 봉 수 모두) 쌓인 뒤부터 삼
FRESH = 60                      # 체결 시각이 이보다(초) 오래된 시세로는 사지 않음
BUY_WAIT, SELL_WAIT, BUY_TRIES = 185, 90, 3
CLOSE_STOP = {"US": (900, 300), "KR": (1500, 720)}      # 종가 손절을 보는 때: 정규장 마감 몇 초 전부터 몇 초 전까지 (한국 15:05~15:18)
RSI_LINE = 30                   # rsi_bounce 의 기준선 (RSI 하한을 적으면 그 값)
REPRICE = 0.001                 # 근접 주문의 목표가가 이 비율보다 크게 바뀌면 거두고 새 값으로
REST_WAIT = 60                  # 매수가 아직 체결되는 중이면 익절 지정가를 이 간격(초)으로만 더함
SMALL_CAP = {"US": 2e9, "KR": 3e11}      # 이보다 작은 시가총액은 소형주(거래정지 비중 상한의 대상)
EOD_MIN = 20                    # 정규장 마감 몇 분 전부터 만기 · 당일 청산을 내는지
SPLIT_GUARD = 0.6               # 전일 종가의 이 배 아래면 액면분할로 보고 사지 않음
RETRY = 600
INDEX = {"US": "SPY", "KR": "069500.KS"}        # 지수 급락 확인용
DISC_DAYS = 30                  # 공시 표가 남아 있는 기간
BAD_NEWS = {"offering": "유상증자", "insider_sell": "내부자 매도", "material_8k": "주요 8-K"}
LEVERED = re.compile(r"레버리지|인버스|곱버스|(?<![A-Z0-9])(2X|3X|ULTRA|ULTRAPRO|ULTRASHORT)(?![A-Z0-9])")      # 분류 기록이 없는 종목은 이름으로 (arena_worker classify_leverage 와 같은 낱말)
RAW = {"regular": "regular", "premarket": "pre", "afterhours": "after"}     # 미국 주간거래(overnight)는 session(night=True) 만 앎

PRE_TOP, PRE_ETF, PRE_PART = 400, 50, 40      # 전일 지표를 만들어 두는 종목: 시장별 거래대금 상위 · 한국 ETF · 한 번에 이어 보는 수
PRE_TTL, PRE_KEEP = 300, 7      # 저장한 줄을 메모리에서 다시 쓰는 시간(초) · 보관 기간(일)
PRE_WAIT = "전일 지표 준비 중"
LATE_TTL, LATE_MISS, LATE_MAX = 1800, 300, 200      # 뒤에서 받은 값: 다시 쓰는 시간 · 못 받았을 때 쉬는 시간(초) · 최대 항목 수

D = {}                          # db · Universe · prices(종목들) · daily(종목) · minutes(종목, 시장, 날, until, have) · Snapshot · Disclosure · Holding · Signal · PosState · Movers · Trend · Liquidity · Breadth · Lead(ScreenerSignal) · bg(함수를 뒤에서 실행) · late{이름: 종목 → 값} · ai_cache(전일 지표)
_MEM = {"last": 0.0}
_SRC, _DAY, _LIVE, _MIN, _TIER, _WAIT, _SNAP, _LATE = {}, {}, {}, {}, {}, {}, {}, {}
_PRE, _BUILD, _PRE_LOCK = {}, {}, threading.Lock()       # 시장마다 읽어 둔 전일 지표 · 만드는 중인 것
GUARD = threading.RLock()       # 주문 한 건과 설정 변경 · 초기화가 겹치지 않게
OPENING = threading.Lock()      # 20:00 의 첫 주문은 한 곳에서만
CLOSES = ("regular_close", "extended_close")        # 끝난 장의 마지막 값에서 정한 폭만큼 떨어진 지정가를 걸어 두는 매수


def init(deps):
    D.update(deps)
    _MEM.clear()
    _MEM["last"] = 0.0
    for m in (_SRC, _DAY, _LIVE, _MIN, _TIER, _WAIT, _SNAP, _LATE, _PRE, _BUILD):
        m.clear()


def enabled():
    return os.environ.get("LAB_RUNNER_ENABLED", "0").strip() == "1"


# ── 봇 · 날짜 ───────────────────────────────────────────────────────────
is_nocode = EX.is_nocode


def nocode_query():
    A = EX.M("ArenaAgent")
    return A.query.filter(A.agent_type == EX.LAB, A.rule_book.is_(None), A.strategy_config_json.isnot(None), A.status == "approved").order_by(A.id)


validate_strategy_config = LC.validate_strategy_config


def _bots():
    """→ [(계좌, 설정)]. src = 읽은 때의 원문 · 회차. 읽을 수 없는 설정은 건너뜀"""
    out = []
    for a in nocode_query():
        try:
            text = a.strategy_config_json
            src = text, int(a.attempt_no or 1)
            L = [{**v, "src": src} for v in LC.views(LC.normalize_config(json.loads(text)))]
            out.append((a, {**L[0], "views": L}))                       # 시장이 여럿이어도 매도 조건 · 가상 매수는 같으므로 첫 장에서 읽음
        except Exception as e:
            log.warning("[RUNNER] 설정을 읽지 못함 %s: %s", a.slug, e)
    return out


def _dt(now):
    return datetime.fromtimestamp(now, timezone.utc)


def session(market, now, night=False):
    """→ regular · pre · after · nxt · None. 미국 주간거래는 night=True 일 때만 overnight (다른 봇에게는 닫힌 장)"""
    if night and market == "US" and MH.us_session(_dt(now)) == LC.NIGHT:
        return LC.NIGHT
    s = RAW.get(MH.us_session(_dt(now)) if market == "US" else MH.kr_session(_dt(now)))
    return s if market == "US" or s in ("regular", None) else "nxt"


def _is_night(cfg):
    """주간거래에서만 사는 봇인지"""
    return "v2" in cfg and cfg["v2"]["universe"]["source"] == LC.EVENING


def _day(market, at):
    """그 시각이 속한 거래일의 날짜. 미국 20:00 부터는 다음 날(주간거래가 속한 거래일)"""
    d = datetime.fromtimestamp(at, LR._tz(market))
    return d.date() + timedelta(days=market == "US" and (d.hour, d.minute) >= MH.US_NIGHT_OPEN)


def _base_day(cfg, now):
    """종가 기준 매수 봇의 주문 이름 · 하루 한도가 쓰는 날 = 본장 급등주 기록의 날 → 애프터장과 이어지는 프리마켓이 한 묶음. 다른 봇은 None(그 시각의 거래일).
    한 차례 안에서 기록이 바뀌어도 갈리지 않게 tick 이 정해 둔 값(base_day)을 씀. 기록이 이틀 넘게 지난 것이면 쓰지 않음"""
    if cfg["entry"]["anchor"] != "regular_close":
        return None
    if "base_day" in cfg:
        return cfg["base_day"]
    day = _movers(now)[0]
    return date.fromisoformat(day) if day and day >= str(MH.prev_trading_day("US", _day("US", now))) else None


def _today(cfg, now):
    return (_day if _is_night(cfg) else LR._today)(cfg["market"], now)


def _since(market, now, day=None):
    """_day 의 날(day 를 주면 그날)이 시작된 시각 epoch: 한국 0시, 미국 전날 20:00"""
    d = day or _day(market, now)
    t = datetime(d.year, d.month, d.day, tzinfo=LR._tz(market)) if market != "US" else datetime(*(d - timedelta(days=1)).timetuple()[:3], *MH.US_NIGHT_OPEN, tzinfo=LR._tz(market))
    return t.timestamp()


def _window(market, d):
    """→ 그날 정규장 (개장, 마감) epoch | None"""
    w = MH.session_window(market, d)
    return w and tuple(datetime(d.year, d.month, d.day, *x, tzinfo=LR._tz(market)).timestamp() for x in w)


def trading_days(market, a, b):
    """a 부터 b 까지(둘 다 포함) 거래일 수"""
    n = 0
    while a <= b and n < 2000:
        n += MH.is_trading_day(market, a)
        a += timedelta(days=1)
    return n


def _due(cfg, market, opened, now):
    """보유를 닫을 때가 됐으면 그 까닭. 산 날을 1일로 셈. 지난 날에 닫았어야 했던 것은 정규장이 열리는 대로"""
    most = _x2(cfg).get("max_hold_minutes")                             # v1 봇에는 없음
    if most is not None and now - opened >= most * 60 and (session(market, now, _is_night(cfg)) if market == "US" else session(market, now) == "regular"):
        return f"보유 {most}분 만기"
    x, today = cfg["exit"], LR._today(market, now)
    limit, w = 1 if x["force_close_eod"] else x["max_hold_days"], _window(market, today)
    if limit is None or not w or not w[0] <= now < w[1]:
        return None
    held = trading_days(market, _day(market, opened), today)
    if held < limit or held == limit and now < w[1] - EOD_MIN * 60:
        return None
    return "당일 청산" if x["force_close_eod"] else f"보유 {held}거래일 만기"


def _too_late(cfg, market, now):
    """오늘 사면 오늘 닫을 수 없는 때(당일 청산 봇의 마감 직전 · 마감 뒤)"""
    w = _window(market, _today(cfg, now))
    return (cfg["exit"]["force_close_eod"] or cfg["exit"]["max_hold_days"] == 1) and w is not None and now >= w[1] - EOD_MIN * 60


def _half_day(d):
    """미국 조기 폐장일(또는 휴장일)인지"""
    w = MH.session_window("US", d)
    return not w or w[1] != (16, 0)


def _time_gate(cfg, now):
    """v2 설정이 지금 시각에 새로 사지 않는 까닭 | None"""
    z, m = cfg.get("v2"), cfg["market"]
    if z is None:
        return None
    b, today, reg = z["buy"], _today(cfg, now), _window(m, LR._today(m, now))
    if b["weekdays"] is not None and today.weekday() not in b["weekdays"]:
        return "매수하지 않는 요일"
    if reg and reg[0] <= now < reg[1]:                                  # 개장 뒤 대기 · 마감 전 중단은 정규장 안에서만
        if b["open_wait_min"] and now < reg[0] + b["open_wait_min"] * 60:
            return f"개장 {b['open_wait_min']}분 대기"
        if b["close_cut_min"] and now >= reg[1] - b["close_cut_min"] * 60:
            return f"마감 {b['close_cut_min']}분 전 매수 중단"
    if b["exec_freq"] == "close_only" and not (reg and reg[1] - LC.CLOSE_ONLY_MIN * 60 <= now < reg[1]):
        return "마감 직전에만 매수"
    if b["exec_freq"] == "weekly" and any(MH.is_trading_day(m, d) and (b["weekdays"] is None or d.weekday() in b["weekdays"]) for d in (today - timedelta(days=i) for i in range(1, today.weekday() + 1))):
        return "이번 주 매수일이 지남"
    if m != "US":
        w = b["entry_window_kr"]
        return "매수 시간 아님" if w and not w[0] <= f"{datetime.fromtimestamp(now, LR._tz(m)):%H:%M}" < w[1] else None
    if _is_night(cfg):
        return "매수 시간 아님" if session("US", now, True) != LC.NIGHT else None if NM.full_day(NM.evening_of(today)) else "조기 폐장일 저녁"
    d, w = datetime.fromtimestamp(now, LR._tz("US")), z["buy"]["entry_window_ny"]
    if z["buy"]["anchor"] == "regular_close":
        pre = session("US", now) == "pre"                               # 프리마켓에서는 직전 거래일 종가를 씀 → 그날이 조기 폐장일이었는지
        if _half_day(MH.prev_trading_day("US", d.date()) if pre else d.date()):
            return "조기 폐장일"
        if session("US", now) not in ("after", "pre"):
            return "매수 시간 아님"
    if w and not w[0] <= f"{d:%H:%M}" < w[1]:
        return "매수 시간 아님"
    if z["universe"]["exclude_half_day_after"] and session("US", now) == "after" and _half_day(d.date()):
        return "조기 폐장일 장외"
    return None


# ── 감시 후보 ───────────────────────────────────────────────────────────
def _source(kind, market, now, most=300):
    """→ [(종목, 하루 거래대금)] 거래대금 큰 순. 5분 동안 다시 씀"""
    hit = _SRC.get((kind, market, most))
    if hit and 0 <= now - hit[0] < 300:
        return hit[1]
    U = D["Universe"]
    q = U.query.filter(U.market == market, U.cap_rank.isnot(None), U.turnover.isnot(None))
    if kind == "rule_us_pool":
        q = q.filter(U.ticker.in_(LR.T.us_day_pool() or [""]))
    out = [(u.ticker, u.turnover) for u in q.order_by(U.turnover.desc(), U.ticker).limit(most) if EX.TICKER_RE[market[:2]].match(u.ticker)]
    _SRC[kind, market, most] = now, out
    return out


def _memo(key, now, f, sec=300):
    """DB 에서 읽은 것을 5분(sec) 동안 다시 씀"""
    hit = _SRC.get(key)
    if hit is None or not 0 <= now - hit[0] < sec:
        hit = _SRC[key] = now, f()
    return hit[1]


def _local(pool, now):
    """그 시장 종목의 DB 값 → {종목: {name, price, change, turnover, rank, earn, daily, sector, …}}. 필요한 칸만 읽고, 없는 칸은 .get 으로 None.
    daily = 하루 한 번 받은 가격이라 등락률이 없음. rs = 상대강도 백분위(100 이 가장 강함 — 표의 rs_pct 는 '상위 몇 %' 라 작을수록 강하므로 뒤집음)"""
    def load():
        U, S, T, Q, out = D["Universe"], D.get("Snapshot"), D.get("Trend"), D.get("Liquidity"), {}
        for t, n, p, v, k in U.query.filter(U.market == pool).with_entities(U.ticker, U.name, U.price, U.turnover, U.cap_rank):
            out[t] = {"name": n, "price": p, "change": None, "turnover": v, "rank": k, "earn": None, "daily": True}
        if S is not None and pool != "KR_ETF":
            more = {"sector": S.sector_name, "aligned": S.ma_aligned, "momentum_score": S.momentum_score, "trend_score": S.trend_score, "fundamental_score": S.fundamental_score, "quality_score": S.quality_score,
                    "upside_pct": S.upside_pct, "per": S.per, "pbr": S.pbr, "eps": S.eps, "high52": S.high52}
            for t, n, p, c, e, *v in S.query.filter(S.market == pool).with_entities(S.ticker, S.name, S.price, S.change_pct, S.next_earnings_date, *more.values()):
                z = out.setdefault(t, {"name": n, "turnover": None})
                z.update(name=z["name"] or n, change=c, earn=e, daily=p is None, price=z.get("price") if p is None else p, **dict(zip(more, v)))
        if T is not None and pool != "KR_ETF":
            for t, v, st, sq, rs, pv in T.query.filter(T.market == pool).with_entities(T.ticker, T.total_score, T.stage2, T.bb_squeeze, T.rs_pct, T.pivot):
                if t in out:
                    out[t].update(total_score=v, stage2=st, squeeze=sq, rs_pct=None if rs is None else round(100 - rs, 1), pivot=pv)
        if Q is not None:
            for t, tv, g, src, nxt, lev, cap, day in Q.query.filter(Q.market == pool[:2]).with_entities(Q.ticker, Q.avg_turnover_20d, Q.grade, Q.nxt_source, Q.is_nxt_listed, Q.is_leveraged_or_inverse, Q.upper_limit_price, Q.limit_price_date):
                if t in out:                                            # 확인한 적 없는 값(등급의 20일 거래대금 · NXT)은 비워 둠
                    out[t].update(grade=g if tv is not None else None, nxt=None if src in (None, "", "never") else bool(nxt), levered=lev, upper=cap and (float(cap), day))
        return out
    return _memo(("local", pool), now, load)


def _disclosures(t, now):
    """최근 30일의 악재 공시 [(시각, 종류, 성격)] 오래된 순"""
    def load():
        E, out = D.get("Disclosure"), {}
        if E is not None:
            q = E.query.filter(E.disclosed_at >= EX._utc_naive(now - DISC_DAYS * 86400), E.category.in_(BAD_NEWS) | (E.sentiment == "negative")).order_by(E.disclosed_at)
            for x, c, s, at in q.with_entities(E.ticker, E.category, E.sentiment, E.disclosed_at):
                out.setdefault(x, []).append((EX._epoch(at), c, s))
        return out
    return _memo(("news",), now, load).get(t, ())


def _news(t, g, now):
    """설정한 시간 안의 악재 공시 가운데 가장 최근 것의 이름 | None. 기본은 14일 안의 유상증자 · 내부자 대량 매도"""
    cats, since = g["disc_block_cats"], now - g["disc_block_hours"] * 3600
    return next((BAD_NEWS.get(c, "부정 공시") for at, c, s in reversed(_disclosures(t, now)) if at >= since and (c in cats or s == "negative" and "negative_any" in cats)), None)


def _breadth(m, now):
    """가장 최근 거래일의 상승 종목 비율 % | 없거나 지난 거래일 것도 아니면 None"""
    B = D.get("Breadth")
    if B is None:
        return None
    v = _memo(("breadth", m), now, lambda: B.query.filter(B.market == m).order_by(B.trade_date.desc()).with_entities(B.trade_date, B.advancers, B.total).first())
    return v[1] / v[2] * 100 if v and v[2] and v[0] >= MH.prev_trading_day(m, LR._today(m, now)) else None


def _code(t):
    return t[:6] if t.endswith((".KS", ".KQ")) else t


def _mine(cfg, now):
    """소유자의 실제 보유 종목 코드"""
    uid, H = cfg["v2"].get("owner_user_id"), D.get("Holding")
    if uid is None or H is None:
        return set()
    return _memo(("mine", uid), now, lambda: {_code(t) for (t,) in H.query.filter_by(user_id=uid).with_entities(H.ticker)})


def pool_of(t, markets, now):
    """종목이 어느 시장 칸인지 (US · KR · KR_ETF)"""
    if EX.market_of(t) == "US":
        return "US"
    kr = [m for m in markets if m != "US"]
    return kr[0] if len(kr) == 1 else "KR_ETF" if t in _local("KR_ETF", now) else "KR"


def _movers(now, m="US"):
    """정규장에서 크게 오른 보통주 기록 (market_movers_daily, 로컬 DB. 한국은 관리종목 · 새로 상장한 종목을 뺀 급등주만) → (가장 최근 날 'YYYY-MM-DD' | None, {종목: {name, price 종가, change, turnover, bucket, at}})"""
    T = D.get("Movers")
    if T is None:
        return None, {}
    hit = _SRC.get(("movers", m))
    if hit is None or not 0 <= now - hit[0] < CYCLE:                     # 마감 몇 초 뒤에 들어오므로 오래 붙들지 않음
        q = T.query.filter(T.market == m, T.session == "regular", T.trade_date <= str(LR._today(m, now)))
        day = q.with_entities(EX._db().func.max(T.trade_date)).scalar()
        L = q.filter(T.trade_date == day, T.is_common.is_(True), T.change_pct > 0, T.close_price > 0) if day else ()
        hit = _SRC["movers", m] = now, (day, {r.ticker: {"name": r.name, "price": r.close_price, "change": r.change_pct, "turnover": r.turnover_usd if m == "US" else r.turnover_krw, "bucket": r.cap_bucket,
                                                         "at": EX._epoch(r.updated_at)} for r in L if EX.TICKER_RE[m].match(r.ticker)})
    return hit[1]


def _movers_day_ok(day, now, m="US"):
    """그날의 기록으로 지금 사도 되는지. 미국은 오늘 마감(프리마켓이면 직전 거래일), 한국은 직전 거래일 것만 — 수집이 빠진 날 더 오래된 급등주를 사지 않게"""
    today = LR._today(m, now)
    return day == str(MH.prev_trading_day(m, today) if m == "KR" or session("US", now) == "pre" else today)


def close_today(t, now):
    """지금 기준이 되는 미국 정규장 종가 기록 | None"""
    day, L = _movers(now)
    return L[t]["price"] if t in L and _movers_day_ok(day, now) else None


def _evening(now):
    """이 주간거래의 저녁 급등주 {종목: {last, close, change, turnover, …}} | None(주간거래가 아니거나 아직 정해지지 않음)"""
    day = NM.night_day(now)
    return NM.picks(NM.evening_of(day)) if day and NM.full_day(NM.evening_of(day)) else None


def _grade(pool, r):
    """유동성 등급. 아레나가 확인한 적 없는 종목은 하루 거래대금으로 같은 기준을 어림"""
    return r.get("grade") or (EX.grade_of(pool[:2], r["turnover"]) if r.get("turnover") else None)


def _uses_pre(cfg):
    """전일 확정 지표로 후보를 거르는 봇인지. 직접 고른 종목은 거르지 않음"""
    return "v2" in cfg and cfg["v2"]["universe"]["source"] != "manual" and bool(LE.pre_tests(cfg["v2"]["universe"]))


def discover(cfg, now, need=None, count=False):
    """v2 설정 한 장의 후보를 로컬 DB 만으로 고름(전일 지표도 저장해 둔 것만 읽음). need = 전일 지표만 없는 종목을 담아 받을 목록 → (줄들, 데이터가 없어 뺀 수). 줄 = {ticker, name, price, change, earn, daily, pin}. count = 단계마다 남은 수도 셋째 값으로 줌(미리보기용). 핀 → 고른 정렬 기준(기본 거래대금) 큰 순.
    시장에 아예 없는 값(ETF 의 실적일 · 등락률, 한국의 달러 거래대금)은 market_na, 이 종목만 비어 있는 값은 row_missing 을 따름"""
    import services.market_movers as MM
    z, pool, L = cfg["v2"], cfg["pool"], _local(cfg["pool"], now)
    surge = z["universe"]["source"] == LC.SURGE
    hot = surge or z["universe"]["source"] in (LC.MOVERS, LC.EVENING)            # 가장 최근 마감 · 저녁 기록이 곧 후보 (핀은 쓰지 않음)
    if _is_night(cfg):                                                  # 등락률 · 거래대금은 애프터장의 값
        L = {t: {**L.get(t, {}), "name": x["name"], "price": x["last"], "change": x["change"], "turnover": x["turnover"], "daily": False} for t, x in NM.latest(now)[1].items()}
    elif hot:
        L = {t: {**L.get(t, {}), **{k: x[k] for k in ("name", "price", "change", "turnover")}, "daily": False} for t, x in _movers(now, cfg["market"])[1].items()}
    u, g, mine, missing = z["universe"], z["guardrails"], _mine(cfg, now) if z["universe"]["exclude_my_holdings"] else (), 0
    row = lambda t, pin=False: {"ticker": t, "name": None, "price": None, "change": None, "earn": None, "daily": True, **L.get(t, {}), "pin": pin}
    own = lambda names: [t for t in names if pool_of(t, z["markets"], now) == pool]
    pins = [] if hot else own(u["pins"])
    etf, no_etf = pool == "KR_ETF", lambda key, ok: (True, pool == "KR_ETF", lambda r, v: r.get(key), ok)
    drop, off = {_code(t) for t in u["exclude_tickers"]}, set(u["excluded_sectors"])
    tests = [(u["reg_change_min_pct"] is not None, pool == "KR_ETF", lambda r, v: r["change"], lambda x: LE.reg_change_ok(u, x)),
             (u["reg_turnover_usd_min"] is not None or u["reg_turnover_usd_max"] is not None, pool != "US", lambda r, v: v, lambda x: LE.reg_turnover_ok(u, x)),
             (u["prev_turnover_krw_min"] is not None, pool == "US", lambda r, v: v, lambda x: x >= u["prev_turnover_krw_min"]),
             (u["min_price_krw"] is not None, pool == "US", lambda r, v: r["price"], lambda x: x >= u["min_price_krw"]),
             *(no_etf(k, bool) for f, k in (("ma_aligned_only", "aligned"), ("stage2_only", "stage2"), ("bb_squeeze_only", "squeeze")) if u[f]),
             *(no_etf(k, lambda x, lo=u[f]: x >= lo) for f, k in (("momentum_score_min", "momentum_score"), ("trend_score_min", "trend_score"), ("fundamental_score_min", "fundamental_score"), ("rs_pct_min", "rs_pct")) if u[f] is not None),
             *(no_etf(k, lambda x, hi=u[f]: 0 < x <= hi) for f, k in (("per_max", "per"), ("pbr_max", "pbr")) if u[f] is not None),
             *([no_etf("eps", lambda x: x > 0)] if u["profitable_only"] else ()), *([no_etf("sector", lambda x: x not in off)] if off else ()),
             (u["high52_gap_max_pct"] is not None, etf, lambda r, v: r["price"] / r["high52"] * 100 if r["price"] and r.get("high52") else None, lambda x: x >= 100 - u["high52_gap_max_pct"]),
             (u["cap_rank_max"] is not None, False, lambda r, v: r.get("rank"), lambda x: x <= u["cap_rank_max"]),
             (u["liq_grade_min"] is not None, False, lambda r, v: _grade(pool, r), lambda x: x <= u["liq_grade_min"]),
             (u["nxt_only"], pool == "US", lambda r, v: r.get("nxt"), bool),
             (g["earnings_block"], pool == "KR_ETF", lambda r, v: r["earn"], lambda x: True)]                  # 실적일이 가까운 종목은 줄에 남기고 살 때 막음
    tests, out, pre = [x[1:] for x in tests if x[0]], [], LE.pre_tests(u)
    made, flow = _pre(pool[:2], now)["rows"] if pre else {}, LE.flow_tests(u)
    lead = _lead(pool, now) if flow else None
    step = {"total": 0, "after_base": 0, "after_daily": 0, "after_flow": 0, "missing": 0, "unknown": 0}      # missing = 기본 · 전일 지표 자료가 없어 뺀 수, unknown = 수급 · 실적을 아직 모르는 수
    key = None if hot or u["source"] == "manual" else u["sort_by"]
    names = [(t, None) for t in own(u["manual_tickers"])] if u["source"] == "manual" else sorted(((t, x["turnover"]) for t, x in L.items()), key=lambda x: (-(x[1] or 0), x[0])) if hot else _source(u["source"], pool, now, 2000)
    if surge:                                                           # 등락률 순위를 먼저 정함 → 그 뒤에 빠지는 종목이 있어도 다음 순위로 채우지 않음
        fit = lambda x: x["change"] is not None and (u["reg_change_min_pct"] is None or LE.reg_change_ok(u, x["change"])) and (x["turnover"] or 0) >= (u["prev_turnover_krw_min"] or 0) and (x["price"] or 0) >= (u["min_price_krw"] or 0)
        names = [(t, x["turnover"]) for t, x in sorted(((t, x) for t, x in L.items() if fit(x)), key=lambda q: (-q[1]["change"], -(q[1]["turnover"] or 0), q[0]))][:cfg["watchlist"]["max_candidates"]]
        step["total"] = len(L) - len(names)
    if key and key != "turnover":                                       # 값이 없는 종목은 뒤로, 같으면 거래대금 큰 순
        score = lambda x: L.get(x[0], {}).get(key)
        names = sorted(names, key=lambda x: (score(x) is None, -(score(x) or 0), -(x[1] or 0), x[0]))
    for t, v in [(t, None) for t in pins] + [x for x in names if x[0] not in pins]:
        r = row(t, t in pins)
        step["total"] += 1
        if _code(t) in mine or _code(t) in drop:                        # 제외 종목은 핀 · 직접 입력보다 먼저
            continue
        if not r["pin"] and u["source"] != "manual":                    # 직접 고른 종목은 거르지 않음
            if not hot and v < (cfg["watchlist"]["min_avg_turnover_20d"] or 0) or pool == "US" and u["exclude_non_common_us"] and not MM.is_common_stock(t, r["name"] or "") \
                    or u["exclude_leveraged_inverse"] and (r.get("levered") or LEVERED.search((r["name"] or "").upper())):
                continue
            no = False
            for na, get, ok in tests:
                x = None if na else get(r, v)
                if x is None:
                    no = u["market_na" if na else "row_missing"] == "exclude"
                    missing += no
                elif not ok(x):
                    no = True
                if no:
                    break
            step["after_base"] += not no
            if not no and pre and t not in made and need is not None:
                need.append(t)
            for k, ok in () if no else pre:
                x = (made.get(t) or {}).get(k)
                no = u["row_missing"] == "exclude" if x is None else not ok(x)
                missing += no and x is None
                if no:
                    break
            if no:
                continue
            step["after_daily"] += 1
            got = [None if x is None else ok(x) for k, pools, ok in flow if pool in pools for x in [lead(t).get(k)]]
            na = len(got) < len(flow) and u["market_na"] == "exclude"
            if na or False in got:
                continue
            if None in got:
                step["unknown"] += 1
                if u["row_missing"] == "exclude":
                    continue
        else:
            step["after_base"] += 1
            step["after_daily"] += 1
        step["after_flow"] += 1
        out.append(r)
    step["missing"] = missing
    missing += step["unknown"] if u["row_missing"] == "exclude" else 0
    return (out, missing, step) if count else (out, missing)


def candidates(cfg, now):
    w = cfg["watchlist"]
    if "v2" in cfg:
        if cfg["entry"]["anchor"] == "regular_close":                   # 오늘 마감 기록이 들어온 뒤에만
            day = _movers(now)[0]
            if not _movers_day_ok(day, now) or _half_day(date.fromisoformat(day)):
                return []
        if cfg["entry"]["anchor"] == LC.DAY_OPEN and not _movers_day_ok(_movers(now, "KR")[0], now, "KR"):
            return []
        if _is_night(cfg) and _evening(now) is None:
            return []
        return [r["ticker"] for r in discover(cfg, now)[0][:w["max_candidates"]]]
    if w["source"] == "manual":
        rows = [(t, None) for t in w["manual_tickers"]]
    else:
        rows = [(t, v) for t, v in _source(w["source"], cfg["market"], now) if v >= (w["min_avg_turnover_20d"] or 0)]
    return [t for t, _ in rows[:w["max_candidates"]]]


def deal(lists, most):
    """여러 시장의 목록을 하나씩 번갈아 most 개까지"""
    out = [L[i] for i in range(max(map(len, lists), default=0)) for L in lists if i < len(L)]
    return out[:most]


def share_out(lists, caps=None):
    """봇마다 한 종목씩 번갈아 담아 전체 MAX_TICKERS 까지 → 담은 종목들. caps = 봇마다의 상한"""
    caps, out = caps or [MAX_PER_BOT] * len(lists), {}
    for i in range(max(caps, default=0)):
        for L, cap in zip(lists, caps):
            if i < min(cap, len(L)) and (L[i] in out or len(out) < MAX_TICKERS):
                out[L[i]] = True
    return out


# ── 시세 · 일봉 · 1분봉 (모두 메모리) ───────────────────────────────────
def _prices(tickers):
    f = D.get("prices")
    if f is None:
        import services.toss_api as toss
        f = lambda ts: toss.get_prices_cached(ts, ttl=CYCLE // 2)
    try:
        got = f(tickers) or {}
    except Exception as e:
        log.warning("[RUNNER] 시세: %s", type(e).__name__)
        got = {}
    out = {}
    for t, z in got.items():
        px = dec(z.get("price"))
        if px is not None and px > 0:
            out[t] = float(px), parse_ts(z.get("timestamp"))
    return out


def _daily_rows(ticker):
    if D.get("daily"):
        return D["daily"](ticker)
    import services.toss_api as toss
    df = toss.get_candles_df(ticker, interval="1d", min_bars=LE.BARS)
    return [] if df is None else [(i.date(), *map(float, r)) for i, r in zip(df.index, df[["Open", "High", "Low", "Close", "Volume"]].to_numpy())]


def _done_day(market, now):
    """장이 끝나고 30분이 지난 마지막 거래일"""
    d = LR._today(market, now)
    w = _window(market, d)
    return d if w and now >= w[1] + 1800 else MH.prev_trading_day(market, d)


def _load_daily(tickers, now, sec=DAILY_SEC):
    """일봉이 없거나 새 거래일이 끝났거나, 장중에 켜져 오늘 시가 · 고가를 모르는 종목만. 시간 한도 안에서"""
    end = time.monotonic() + sec
    for t in tickers:
        m = EX.market_of(t)
        z, done, today = _DAY.get(t), _done_day(m, now), LR._today(m, now)
        L = _LIVE.get(t) or {}
        blind = session(m, now) == "regular" and L.get("day") == today and L.get("open") is None and not L.get("asked")
        if z and z["key"] == done and not blind or z and z["key"] is None and now < z["retry"]:
            continue
        if time.monotonic() >= end:
            return
        if blind:
            L["asked"] = True
        try:
            rows = [r for r in _daily_rows(t) if all(math.isfinite(x) and x > 0 for x in r[1:5])]
        except Exception as e:
            log.warning("[RUNNER] 일봉 %s: %s", t, type(e).__name__)
            rows = []
        full = [r for r in rows if r[0] <= done]
        old = full[-21:]
        if len(old) < 21:
            if not (z and z["key"] == done):
                _DAY[t] = {"key": None, "retry": now + RETRY}
            continue
        tr = [max(h, p[4]) - min(l, p[4]) for p, (_, _o, h, l, _c) in zip(old, [r[:5] for r in old[1:]])]
        _DAY[t] = {"key": done, "high20": max(r[2] for r in old[1:]), "atr": sum(tr) / 20, "close": old[-1][4], "before": old[-2][4], "ind": LE.indicators(full[-LE.BARS:])}
        now_row = next((r for r in rows if r[0] == today and today > done), None)
        if blind and now_row:
            L["open"], L["high"] = now_row[1], max(now_row[2], L.get("high") or 0)


# ── 전일 확정 지표 (1단계 사전 필터) ────────────────────────────────────
def _pre_key(m, day):
    return f"lab_prefilter:{m}:{day}"


def _pre(m, now):
    """저장해 둔 전일 지표 → {ready, day 기준일, rows{종목: LE.prefilter 의 값}}. 새 거래일의 것이 다 만들어질 때까지는 그 전 거래일의 것을 씀. 읽기만 하고 외부 호출 없음"""
    done, hit = _done_day(m, now), _PRE.get(m)
    if hit and hit["done"] == done and 0 <= now - hit["at"] < (PRE_TTL if hit["ready"] else 60):
        return hit
    get = lambda d: (D["ai_cache"].get(_pre_key(m, d), use_mem=False) or [None])[0] if D.get("ai_cache") else None
    day, cur = done, get(done)
    if not (cur and cur["full"]):
        day = MH.prev_trading_day(m, done)
        old = get(day)
        cur = {"full": bool(old and old["full"]), "rows": {**(old or {}).get("rows", {}), **(cur or {}).get("rows", {})}}
    hit = _PRE[m] = {"done": done, "at": now, "ready": cur["full"], "day": day, "rows": cur["rows"]}
    return hit


def _save_pre(m, day, rows, now, full=False):
    """그날의 줄에 더해 저장. full = 정해 둔 범위를 다 계산함"""
    with _PRE_LOCK:                                                     # 저녁 급등주(night_movers)는 다른 스레드에서 더함
        old = (D["ai_cache"].get(_pre_key(m, day), use_mem=False) or [None])[0] or {"full": False, "rows": {}}
        D["ai_cache"].put(_pre_key(m, day), None, "lab_prefilter", {"at": now, "full": full or old["full"], "rows": {**old["rows"], **rows}}, None, PRE_KEEP * 86400, use_mem=False, purge_expired_same_type=True)
        _PRE.pop(m, None)


def _collect(tickers, m, now, sec, drop=False):
    """일봉을 받아 전일 지표로 → (값들, 시간이 모자라 못 본 종목, 자료가 없는 종목). drop = 감시하지 않는 종목의 일봉은 메모리에 남기지 않음"""
    had, done, rows, rest, bad = set(_DAY), _done_day(m, now), {}, [], []
    _load_daily(tickers, now, sec)
    for t in tickers:
        z = _DAY.get(t)
        if z and z["key"] == done:
            rows[t] = LE.prefilter(z["ind"])
            if drop and t not in had:
                _DAY.pop(t, None)
        else:
            (bad if z and z["key"] is None and now < z["retry"] else rest).append(t)
    if drop and D.get("daily") is None:
        import services.toss_api as toss
        for t in tickers:
            toss._daily_cache.pop(toss.to_toss_symbol(t), None)
    return rows, rest, bad


def _pre_scope(bots, m, now):
    """봇의 후보와 상관없이 늘 만들어 두는 종목: 거래대금 상위 + 한국 ETF + 켜진 봇의 핀"""
    L = [t for t, _ in _source("top_turnover", m, now, PRE_TOP)] + ([t for t, _ in _source("top_turnover", "KR_ETF", now, PRE_ETF)] if m == "KR" else [])
    return L and list(dict.fromkeys(L + [t for a, cfg in bots if a.is_enabled is not False and "v2" in cfg for t in cfg["v2"]["universe"]["pins"] if EX.market_of(t) == m]))


def _prefill(bots, now, sec):
    """이번 차례에 남은 시간(sec)만큼 전일 지표를 만듦. 그날 급등주 봇의 후보(범위 밖의 소형주)가 먼저"""
    if D.get("ai_cache") is None or sec <= 0 or R._LOCK.locked():       # 규칙 봇이 자료를 받는 중이면 양보
        return
    end = time.monotonic() + sec
    for v in (v for a, cfg in bots if a.is_enabled is not False for v in cfg["views"]):
        if _uses_pre(v) and v["v2"]["universe"]["source"] in (LC.MOVERS, LC.EVENING, LC.SURGE):
            need, m = [], v["market"]
            discover(v, now, need)
            need = [t for t in need[:LC.MAX_WATCH] if now >= (_DAY.get(t) or {}).get("retry", 0)]
            rows = _collect(need, m, now, end - time.monotonic())[0] if need else {}
            if rows:
                _save_pre(m, _done_day(m, now), rows, now)
    for m in sorted(("US", "KR"), key=lambda m: session(m, now) is None):
        day, b = _done_day(m, now), _BUILD.get(m)
        if b is None or b["day"] != day:
            p = _pre(m, now)
            L = [] if p["ready"] and p["day"] == day else _pre_scope(bots, m, now)
            if not L and not p["ready"]:                                # 종목 표가 아직 비어 있음
                continue
            b = _BUILD[m] = {"day": day, "todo": L, "rows": {}, "bad": [], "size": len(L), "at": 0, "tries": 0}
        if not b["todo"] or now < b["at"]:
            continue
        while b["todo"]:
            left = end - time.monotonic()
            if left <= 0:
                return
            rows, rest, bad = _collect(b["todo"][:PRE_PART], m, now, left, drop=True)
            b["rows"].update(rows)
            b["bad"] += bad
            b["todo"] = rest + b["todo"][PRE_PART:]
        ok = len(b["rows"]) * 2 >= b["size"]                            # 절반도 못 받았으면 시세 장애로 보고 저장하지 않음 (예전 값을 계속 씀)
        if ok:
            _save_pre(m, day, b["rows"], now, full=True)
        log.info("[RUNNER] 전일 지표 %s %s: %d/%d종목", m, day, len(b["rows"]), b["size"])
        b["tries"] += 1
        if b["bad"] and (not ok or b["tries"] < 3):
            b.update(todo=b["bad"], bad=[], at=now + RETRY)
        elif ok:
            b["rows"] = {}


def warm_pre(names):
    """주간거래 전(19:50 이전)에 저녁 급등주의 전일 지표를 더해 둠. names() = 그때의 후보. 전일 지표를 쓰는 주간거래 봇이 없으면 아무것도 하지 않음 → 더한 수"""
    if D.get("ai_cache") is None or not any(a.is_enabled is not False and _is_night(cfg) and any(map(_uses_pre, cfg["views"])) for a, cfg in _bots()):
        return 0
    now = EX._now()
    have = _pre("US", now)["rows"]
    L = [t for t in names() if t not in have]
    rows = _collect(L, "US", now, 120)[0] if L else {}
    if rows:
        _save_pre("US", _done_day("US", now), rows, now)
    return len(rows)


def pre_cover(cfg, now):
    """후보 가운데 전일 지표가 있는 종목 수 → {ready, day, have, total} | None(쓰지 않는 봇). 화면의 미리보기용"""
    if not _uses_pre(cfg):
        return None
    p, src = _pre(cfg["pool"][:2], now), cfg["v2"]["universe"]["source"]
    L = NM.latest(now)[1] if src == LC.EVENING else _movers(now, cfg["market"])[1] if src in (LC.MOVERS, LC.SURGE) else [t for t, _ in _source(src, cfg["pool"], now, 2000)]
    return {"ready": p["ready"], "day": str(p["day"]), "have": sum(t in p["rows"] for t in L), "total": len(L)}


def _observe(t, px, ts, now):
    """20초 시세로 오늘 시가 · 고가를 이어 감. 정규장 체결과 장외 체결을 따로 둠"""
    m = EX.market_of(t)
    day, s = LR._today(m, now), session(m, now)
    L = _LIVE.get(t)
    if L is None or L["day"] != day:
        L = _LIVE[t] = {"day": day, "open": None, "high": None, "ext_high": None, "before": None}
    if ts is None or ts > now + 5:
        return L
    if s != "regular":
        L["before"] = now
        start = MH.session_start_dt(m, _dt(now))
        if s and start and ts >= start.timestamp():
            L["ext_high"] = max(px, L["ext_high"] or 0)
        return L
    if ts < _window(m, day)[0]:
        L["before"] = now
        return L
    if L["open"] is None and L["before"] is not None and now - L["before"] <= 3 * CYCLE:      # 개장 전부터 보고 있었으면 첫 체결이 시가
        L["open"] = px
    L["last"], L["high"] = px, max(px, L["high"] or 0)
    return L


def _load_minutes(want, now, sec=MINUTE_SEC):
    """want = [(급한 순서, 종목)]. 규칙 봇이 자료를 받는 중이면 이번에는 양보. → 양보했는지"""
    n, end = 0, time.monotonic() + sec
    f = D.get("minutes") or V.minute_bars
    for _, _, t in sorted((k, _MIN.get(t, {}).get("at", 0), t) for k, t in want):
        if R._LOCK.locked():
            return True
        m = EX.market_of(t)
        day = LR._today(m, now)
        upto, z = int((now - _window(m, day)[0]) // 60), _MIN.get(t)
        if z is None or z["day"] != day:
            z = _MIN[t] = {"day": day, "upto": 0, "bars": [], "at": 0}
        if upto < 1 or z["upto"] == upto:
            continue
        if n >= MAX_MINUTE or time.monotonic() >= end:
            break
        n, z["at"] = n + 1, now
        try:
            v = f(t, m, str(day), until=upto, have=z["bars"])
        except Exception as e:
            log.warning("[RUNNER] 1분봉 %s: %s", t, type(e).__name__)
            v = None
        if v:
            z["bars"], z["upto"] = v, upto
            L = _LIVE.get(t)
            if L and L["day"] == day:                                   # 분봉이 있으면 시가 · 고가는 어림 대신 정확한 값
                L["open"], L["high"] = v[0][1], max([x[2] for x in v] + [L.get("last") or 0])
    return False


def _bars(t, now):
    """오늘의 쓸 만한 1분봉 → (봉들, 지금이 몇 분째) | (None, …)"""
    m = EX.market_of(t)
    day = LR._today(m, now)
    z, k = _MIN.get(t), int((now - _window(m, day)[0]) // 60)
    return (z["bars"] if z and z["day"] == day and z["bars"] and k - z["upto"] <= MINUTE_AGE else None), k


def vwap(bars):
    """세션 첫 봉부터의 거래량 가중 평균가. 봉 = (몇 분째, 시, 고, 저, 종, 거래량)"""
    v = sum(b[5] for b in bars)
    return sum((b[2] + b[3] + b[4]) / 3 * b[5] for b in bars) / v if v > 0 else None


def was_above_vwap(bars):
    """종가가 그때까지의 누적 VWAP 위였던 분봉이 하나라도 있는지"""
    pv = v = 0
    for b in bars:
        pv, v = pv + (b[2] + b[3] + b[4]) / 3 * b[5], v + b[5]
        if v > 0 and b[4] > pv / v:
            return True
    return False


def _tiers(tickers, now):
    """1티어(웹소켓)로 받고 있는 종목. 보유 · 미체결이 있는 종목만 슬롯에 들어가므로 그것만 물어봄(60초 재사용)"""
    held = {t for (t,) in EX.M("ArenaPosition").query.with_entities(EX.M("ArenaPosition").ticker).distinct()}
    held |= {t for (t,) in EX.M("ArenaOrder").query.filter(EX.M("ArenaOrder").status.in_(EX.OPEN)).with_entities(EX.M("ArenaOrder").ticker).distinct()}
    w, end = EX.D["quotes"].worker(), time.monotonic() + TIER_SEC
    for t in tickers:
        if t not in held or w is None or not getattr(w, "enabled", True) or time.monotonic() >= end:
            continue
        if now - _TIER.get(t, (0,))[0] >= 60:
            try:
                q = w.quote(t)
                _TIER[t] = now, q.get("tier") == 1 and q.get("status") == "ok"
            except Exception:
                _TIER[t] = now, False
                break                                                   # 2번 서버가 답하지 않으면 이번에는 그만
    return {t for t in tickers if t in held and now - _TIER.get(t, (0,))[0] < 120 and _TIER[t][1]}


# ── 목표가 ──────────────────────────────────────────────────────────────
def _target(cfg, t, now):
    """→ (목표가, 기준값, 목표가가 없을 때 까닭)"""
    d, L = _DAY.get(t), _LIVE.get(t) or {}
    if cfg["entry"]["anchor"] == "regular_close":
        c = close_today(t, now)
        return (c * (1 + cfg["entry"]["limit_offset_pct"] / 100), c, None) if c else (None, None, "정규장 종가 대기")
    if _is_night(cfg):
        c = ((_evening(now) or {}).get(t) or {}).get("last")
        return (c * (1 + cfg["entry"]["limit_offset_pct"] / 100), c, None) if c else (None, None, "애프터장 마지막 값 대기")
    if cfg["entry"]["anchor"] == LC.DAY_OPEN:                           # 첫 1분봉의 시가만 씀. 어림한 값으로 먼저 내면 고쳐 낼 때 원장의 같은 종목 3분 간격에 걸리고, 토스 한국 일봉의 시가는 NXT 장전 값이 섞임
        z = _MIN.get(t) or {}
        o = z["bars"][0][1] if z.get("day") == LR._today(cfg["market"], now) and z["bars"] else None
        return (o * (1 + cfg["entry"]["limit_offset_pct"] / 100), o, None) if o else (None, None, "오늘 시가 대기")
    if not d or d["key"] is None:
        return None, None, "일봉 부족" if d else "일봉 대기"
    if cfg["entry"]["anchor"] == "vwap":
        bars = _bars(t, now)[0] if session(cfg["market"], now) == "regular" else None
        v = bars and vwap(bars)
        return (v * (1 + cfg["entry"].get("limit_offset_pct", 0) / 100), v, None) if v else (None, None, "1분봉 대기")
    off, kind, ind = 1 + cfg["entry"].get("limit_offset_pct", 0) / 100, cfg["entry"]["anchor"], d.get("ind") or {}
    if kind == "high20_break":
        return d["high20"], d["high20"], None
    if kind == "high55_break":
        return (ind["high55"], ind["high55"], None) if ind.get("high55") else (None, None, "일봉 부족")
    if kind == "pivot_break":
        v = (_local(cfg["pool"], now).get(t) or {}).get("pivot")
        return (v, v, None) if v else (None, None, "피벗 자료 없음")
    if kind == "orb_15m":
        v = _orb(t, now) if session(cfg["market"], now) == "regular" else None
        return (v, v, None) if v else (None, None, "개장 15분 고가 대기")
    if kind == "rsi_bounce":                                            # 어제 과매도 → 오늘 RSI 가 기준선 위로 올라서는 가격
        line = cfg["v2"]["buy"]["conditions"]["rsi_min"] or RSI_LINE
        v = LE.rsi_turn(ind, line)
        return (v, ind["close"], None) if v else (None, None, f"RSI {ind['rsi']:.0f} (기준 {line:g} 이하 아님)" if ind.get("rsi") is not None else "일봉 부족")
    if kind == "ma20_pullback":
        m5, m20, m60 = (ind.get(k) for k in ("ma5", "ma20", "ma60"))
        return (None, None, "일봉 부족") if not m60 else (m20 * off, m20, None) if m5 > m20 > m60 else (None, m20, "이평 정배열 아님")
    if cfg.get("pending"):
        return None, None, "아직 실행되지 않는 설정: " + " · ".join(cfg["pending"])
    hi = max(x or 0 for x in (d["high20"], L.get("high"), L.get("ext_high") if cfg["sessions"] != ["regular"] else 0))
    p = (hi - cfg["entry"]["pullback_atr"] * d["atr"]) * off
    return (p, hi, None) if p > 0 else (None, hi, "목표가가 0 이하")


def _near(cfg):
    """목표가에 이만큼(%) 가까워지면 목표가로 미리 주문하는 봇 | None"""
    return cfg["v2"]["buy"]["order_near_pct"] if "v2" in cfg else None


def _goal(cfg, target, s):
    """주문에 쓸 목표가. 눌림목은 정규장 밖에서 조금 더 내려와야 하고, 종가 기준 매수는 적은 값 그대로"""
    return target if s == "regular" or cfg["entry"]["anchor"] in CLOSES else target * (1 - cfg["entry"]["extended_slippage_bps"] / 1e4)


def _needs_daily(cfg):
    """일봉이 있어야 살 수 있는 봇인지. 종가 기준 매수는 마감 기록만으로 삼"""
    if cfg["entry"]["anchor"] not in CLOSES:
        return True
    b, x = cfg["v2"]["buy"], cfg["v2"]["exit"]
    return x["tp_mode"] == "atr_mult" or x["stop_mode"] != "fixed" or b["sizing_mode"] == "atr_risk" or bool(b["rules"]) or bool(LE.active(b["conditions"]))


def _orb(t, now):
    """오늘 개장 첫 15분의 고가 | None"""
    z = _MIN.get(t)
    return LE.opening_high(z["bars"], z["upto"]) if z and z["day"] == LR._today(EX.market_of(t), now) else None


def _vol_ratio(t, m, now):
    """오늘 거래량이 평소 같은 시각의 몇 배인지 | None(정규장이 아님 · 1분봉 없음)"""
    if session(m, now) != "regular":
        return None
    w, bars = _window(m, LR._today(m, now)), _bars(t, now)[0]
    return LE.live_vol_ratio(bars, ((_DAY.get(t) or {}).get("ind") or {}).get("vol20"), _MIN[t]["upto"] if bars else 0, (w[1] - w[0]) / 60)


def _ind(t):
    d = _DAY.get(t) or {}
    return d.get("ind") if d.get("key") else None


def _rule_check(cfg, t, px, now, late=None):
    """매수 조건식 → LE.eval_buy_rules 의 값. late = 뒤에서 받은 값"""
    z, m = cfg["v2"], cfg["market"]
    rules = z["buy"]["rules"]
    if not rules:
        return True, "", []
    names, bars, day = {r["ind"] for r in rules}, _bars(t, now)[0] if session(m, now) == "regular" else None, LR._today(m, now)
    L = _LIVE.get(t) or {}
    live = {"open": L.get("open") if L.get("day") == day else None, "orb": _orb(t, now), "vwap": bars and vwap(bars), "vol_ratio": _vol_ratio(t, m, now) if "vol_ratio" in names else None}
    return LE.eval_buy_rules(rules, {**LE.buy_values(_ind(t), px, _local(cfg["pool"], now).get(t), live), **(late or {})}, cfg["pool"], z["universe"]["market_na"] == "pass")


# ── 수급 · 실적 · 공매도 · 테마 뉴스 (뒤에서 받음) ──────────────────────
def _flow(t):
    f = D.get("flow")
    if f is None:
        from analysis.kr_flow import get_flow as f
    z = f(t) or {}
    if not z.get("available"):
        return {}
    a, b = z["foreign_streak"], z["inst_streak"]
    return {"kr_foreign_streak": max(0, a), "kr_inst_streak": max(0, b), "kr_foreign_out": max(0, -a), "kr_inst_out": max(0, -b), "kr_foreign_5d": int(z["sum_5d"]["foreign_krw"] > 0)}


def _earn(t):
    f = D.get("earn")
    if f is None:
        from analysis.earnings import get_earnings as f
    z = f(t) or {}
    return {"earn_beat_streak": z["summary"]["beat_streak"]} if z.get("available") else {}


def _short(t):
    """한국 = 상장주식 대비 순보유잔고 %, 미국 = 유동주식 대비 %"""
    f = D.get("short")
    if f is not None:
        v = f(t)
    elif EX.market_of(t) == "KR":
        from analysis.kr_short import get_short
        v = (get_short(t, fallback=False) or {}).get("balance_pct")
    else:
        import yfinance as yf
        from analysis.short_interest import short_interest
        v = (short_interest(yf.Ticker(t).info, t) or {}).get("short_pct")
    return {"short_pct": v} if v is not None else {}


LATE_FROM = {"earn_beat_streak": _earn, "short_pct": _short, **dict.fromkeys(("kr_foreign_streak", "kr_inst_streak", "kr_foreign_5d", "kr_foreign_out", "kr_inst_out"), _flow)}


def _saved(t, key, now):
    """스크리너가 이미 받아 둔 값(로컬 DB) | None. 자주 바뀌지 않는 실적 · 공매도만"""
    S = D.get("Lead")
    if S is None or key not in ("earn_beat_streak", "short_pct"):
        return None
    r = _memo(("lead", t), now, lambda: S.query.filter_by(ticker=t).with_entities(S.earn_beat_streak, S.earn_updated_at, S.short_pct, S.short_bal_pct, S.short_updated_at).first())
    if r is None:
        return None
    v, at, age = (r[0], r[1], 86400) if key == "earn_beat_streak" else (r[3] if EX.market_of(t) == "KR" else r[2], r[4], 4 * 86400)
    return v if v is not None and at is not None and now - EX._epoch(at) <= age else None


def _theme_buzz(t, now):
    """이 종목이 든 테마의 24시간 뉴스 건수 가운데 가장 큰 것 | None (로컬 DB, 어제 것까지)"""
    f = D.get("theme")
    return _memo(("theme", t), now, lambda: f(t), LATE_TTL) if f is not None else _themes(now).get(t.upper())


def _themes(now):
    """테마에 든 종목마다의 24시간 뉴스 건수 {종목: 가장 큰 값 | None(아직 모으지 못함)}. 표를 한 번만 읽음"""
    def load():
        import analysis.theme_news as TN
        L, out = TN.rows_for([x["id"] for x in TN.themes()], days=1), {}
        for x in TN.themes():
            n = next((r[1] for r in L.get(x["id"], [])[-1:]), None)
            for t in map(str.upper, x.get("tickers", [])):
                out[t] = n if out.get(t) is None else max(out[t], n or 0)
        return out
    return _memo(("themes",), now, load, LATE_TTL)


LEAD_AGE = {"flow": 86400, "earn": 86400, "short": 4 * 86400}      # 스크리너가 받은 지 이보다(초) 오래된 값은 모르는 것으로 봄


def _lead(pool, now):
    """1단계 수급 · 실적 · 뉴스 거르기에 쓰는 값 → 함수(종목 → {지표: 값}). 스크리너 선행지표 표(ScreenerSignal)와 테마 뉴스 표만 읽고 밖에 묻지 않음. 모르는 값은 넣지 않고, 어느 테마에도 없는 종목의 뉴스는 0건"""
    S = D.get("Lead")

    def load():
        out = {}
        if S is None or pool == "KR_ETF":
            return out
        new = lambda at, k: at is not None and now - EX._epoch(at) <= LEAD_AGE[k]
        q = S.query.filter(S.market == pool).with_entities(S.ticker, S.flow_foreign_streak, S.flow_inst_streak, S.flow_foreign_5d, S.flow_updated_at, S.earn_beat_streak, S.earn_updated_at, S.short_pct, S.short_bal_pct, S.short_updated_at)
        for t, a, b, five, f_at, beat, e_at, us, kr, s_at in q:
            z = {"earn_beat_streak": beat if new(e_at, "earn") else None, "short_pct": (kr if pool == "KR" else us) if new(s_at, "short") else None}
            if new(f_at, "flow"):
                z.update(kr_foreign_streak=a if a is None else max(0, a), kr_inst_streak=b if b is None else max(0, b), kr_foreign_5d=five if five is None else int(five > 0))
            out[t] = {k: v for k, v in z.items() if v is not None}
        return out
    rows = _memo(("leads", pool), now, load)
    try:
        news = _themes(now)
    except Exception as e:
        EX._db().session.rollback()
        log.warning("[RUNNER] 테마 뉴스: %s", type(e).__name__)
        return lambda t: rows.get(t, {})
    return lambda t: {**rows.get(t, {}), "theme_buzz_24h": news.get(t.upper(), 0)}


def late_cover(cfg, t, now):
    """미리보기: 매수 조건식(2단계)에 남은 수급 · 실적 줄을 저장된 값으로만 봄 → True(맞음) · False · None(확인 전) · 'off'(그런 줄이 없음)"""
    z = cfg["v2"]
    need = {r["ind"] for r in z["buy"]["rules"]} & LE.LATE
    if not need:
        return "off"
    vals = {k: v for k, v in _lead(cfg["pool"], now)(t).items() if k in need and v is not None}
    for k in need - set(vals) - {"theme_buzz_24h"}:                     # 실행기가 이미 받아 둔 값
        got = _LATE.get((LATE_FROM[k].__name__, t))
        if got and got["got"] and now - got["at"] < LATE_TTL:
            vals[k] = got["got"].get(k)
    return LE.late_state(z["buy"]["rules"], vals, cfg["pool"], z["universe"]["market_na"] == "pass")


def _late(t, need, now):
    """→ ({지표: 값}, 아직 받는 중인지). 없는 값은 None 으로 넣음(그 줄은 충족하지 않은 것). 실패해도 예외를 내지 않음"""
    out, busy = {}, False
    for key in dict.fromkeys(need):
        if key == "theme_buzz_24h":
            try:
                out[key] = _theme_buzz(t, now)
            except Exception as e:
                EX._db().session.rollback()
                log.warning("[RUNNER] 테마 뉴스 %s: %s", t, type(e).__name__)
                out[key] = None
            continue
        v = _saved(t, key, now)
        if v is not None:
            out[key] = v
            continue
        f = LATE_FROM[key]
        k = f.__name__, t
        z = _LATE.get(k)
        if z is None or now - z["at"] >= (LATE_TTL if z["got"] else LATE_MISS):
            z = _LATE[k] = {"at": now, "got": None}

            def job(z=z, f=f):
                try:
                    z["got"] = f(t)
                except Exception as e:
                    log.warning("[RUNNER] %s %s: %s", f.__name__, t, type(e).__name__)
                    z["got"] = {}
            try:
                (D.get("bg") or (lambda g: g()))(job)
            except Exception as e:                                      # 서버가 꺼지는 중이라 맡길 수 없음
                log.warning("[RUNNER] 뒤에서 받기 %s: %s", t, type(e).__name__)
                z["got"] = {}
            for old in sorted(_LATE, key=lambda x: _LATE[x]["at"])[:max(0, len(_LATE) - LATE_MAX)]:
                _LATE.pop(old, None)
        if z["got"] is None:
            busy = True
        else:
            out[key] = z["got"].get(key)
    return out, busy


def _late_block(cfg, t, px, now):
    """사기 직전: 매수 조건식에 수급 · 실적 · 공매도가 더 필요하면 확인 → 막는 까닭 | None"""
    ok, why, need = _rule_check(cfg, t, px, now)
    if ok is None:
        got, busy = _late(t, need, now)
        if busy:
            return "수급 · 실적 확인 중"
        ok, why, _ = _rule_check(cfg, t, px, now, got)
    return None if ok else f"매수 조건 미충족: {why}"


def _failed(cfg, t, px, now):
    """v2 의 추가 조건 가운데 채우지 못한 것의 까닭 | None"""
    if "v2" not in cfg:
        return None
    cond = cfg["v2"]["buy"]["conditions"]
    if cfg["entry"]["anchor"] == "rsi_bounce":                          # 이 봇의 RSI 하한은 사는 기준선으로 씀
        cond = {**cond, "rsi_min": None}
    why = LE.failed(cond, (_DAY.get(t) or {}).get("ind"), px, _vol_ratio(t, cfg["market"], now) if LE.active(cond).get("live_vol_ratio_min") else None)
    if why:
        return why
    ok, why, _ = _rule_check(cfg, t, px, now)
    return f"매수 조건 미충족: {why}" if ok is False else None


def _need_minutes(cfg, t, rank, px, now):
    """1분봉이 필요하면 급한 순서(0 = 이미 목표가 안) | None"""
    p = _target(cfg, t, now)[0]
    if cfg["entry"]["anchor"] == "orb_15m" and _orb(t, now) is None:    # 첫 15분이 지난 뒤 한 번 받아 고가를 정함
        return 1 if now >= _window(cfg["market"], LR._today(cfg["market"], now))[0] + 900 else None
    if cfg["entry"]["anchor"] == LC.DAY_OPEN:                           # 시가를 알 때까지만 받음
        return None if p or _time_gate(cfg, now) else 0
    if cfg["entry"]["anchor"] in LC.UPWARD:
        return None if not p or px < p * (1 - NEAR_PCT / 100) else 0 if px >= p else 1
    inside = 0 if p and px <= p else 1
    if cfg["entry"]["anchor"] == "vwap":
        o = (_LIVE.get(t) or {}).get("open")
        near = abs(px / o - 1) * 100 <= cfg["entry"]["vwap_prefilter_open_pct"] if o else rank < 10       # 시가를 모르면 거래대금 상위 10종목만
        return inside if near else None
    return inside if p and px <= p * (1 + max(NEAR_PCT, _near(cfg) or 0) / 100) else None


def _check(cfg, t, rank, px, ts, now, yielded):
    """→ (감시 줄, 지금 사도 되는지). 계좌와 상관없는 조건만 봄"""
    night = _is_night(cfg)
    s, m = session(cfg["market"], now, night), cfg["market"]
    target, base, why = _target(cfg, t, now)
    go, z = False, {"ticker": t, "name": EX.name_of(t) or t, "price": px, "target_price": target and round(target, 4), "anchor_price": base and round(base, 4),
                    "distance_pct": round((px / target - 1) * 100, 2) if px and target else None, "tier": "poll20s"}
    d, near, after = _DAY.get(t) or {}, _near(cfg), cfg["entry"]["anchor"] == "regular_close"
    last = base if after or night else d.get("close")
    if last is None and cfg["entry"]["anchor"] == LC.DAY_OPEN:          # 일봉을 아직 못 받았어도 직전 종가는 기록에 있음
        last = (_movers(now, "KR")[1].get(t) or {}).get("price")
    start = after and MH.session_start_dt("US", _dt(now))
    if not px and not night:
        why = "시세 없음"
    elif s not in cfg["sessions"]:
        why = "장 시간 아님"
    elif last and px and px < last * SPLIT_GUARD:
        why = "급락 · 액면분할 확인 필요"
    elif cfg["entry"]["anchor"] == "vwap" and _need_minutes(cfg, t, rank, px, now) is None:
        why = "시가에서 멀어 제외"
    elif why:
        why = "1분봉 대기 (규칙 봇 계산 중)" if yielded and why == "1분봉 대기" else why
    elif night:                                                         # 지금 가격과 관계없이 걸어 둠
        go, why = True, "조건 충족"
    elif ts is None or not -5 <= now - ts <= (now - start.timestamp() if start else FRESH):      # 장외 소형주는 체결이 뜸해, 장외가 시작한 뒤의 체결이면 됨(지정가로만 삼)
        why = "체결 시각이 오래됨"
    elif cfg["entry"]["anchor"] in LC.UPWARD:                           # 정규장에서는 최근 1분봉에서도 넘었는지 확인
        bars, k = _bars(t, now) if s == "regular" else (None, 0)
        if px < target:
            why = "반등 대기" if cfg["entry"]["anchor"] == "rsi_bounce" else "돌파 대기"
        elif px > target * (1 + cfg["entry"]["limit_offset_pct"] / 100):
            why = "돌파 뒤 너무 오름"
        elif s != "regular":
            go, why = True, "조건 충족"
        elif not bars:
            why = "1분봉 대기 (규칙 봇 계산 중)" if yielded else "1분봉 대기"
        elif not any(b[2] >= target for b in bars if b[0] >= k - MINUTE_AGE):
            why = "1분봉 확인 대기"
        else:
            go, why = True, "조건 충족"
    elif near is not None:                                              # 목표가에 지정가를 미리 걸어 두므로 닿았는지 확인하지 않음
        go = px <= _goal(cfg, target, s) * (1 + near / 100)
        why = "조건 충족" if go else "목표가 대기"
    elif px > _goal(cfg, target, s):
        why = "목표가 대기"
    elif cfg["entry"]["anchor"] == "vwap":                              # 정규장 전용. 위에 있다가 내려온 종목만
        bars, k = _bars(t, now)
        if k < VWAP_BARS or len(bars) < VWAP_BARS:
            why = f"개장 {VWAP_BARS}분 대기"
        elif not was_above_vwap(bars):
            why = "VWAP 위에 있던 적 없음"
        else:
            go, why = True, "조건 충족"
    elif s == "regular":                                                # 최근 1분봉에서도 목표가까지 내려왔는지 확인
        bars, k = _bars(t, now)
        if not bars:
            why = "1분봉 대기 (규칙 봇 계산 중)" if yielded else "1분봉 대기"
        elif not any(b[3] <= target for b in bars if b[0] >= k - MINUTE_AGE):
            why = "1분봉 확인 대기"
        else:
            go, why = True, "조건 충족"
    else:
        go, why = True, "조건 충족"
    if go and (bad := _failed(cfg, t, px or base, now)):
        go, why = False, bad
    z["reason"] = why
    return z, go


# ── 주문 ────────────────────────────────────────────────────────────────
def _fit(text, key):
    lo, hi = EX.JOURNAL_LIMITS[key]
    text = " ".join(str(text).split())
    return (text if len(text) >= lo else f"{text} (실험실 노코드 봇이 설정한 조건에 따라 자동으로 남긴 기록입니다. 사람의 판단은 없습니다.)")[:hi].strip()


def _exit_text(x, y=None):
    y = y or {}
    move = lambda s: {"breakeven": "(뒤에 본절로 손절 이동)", "prev_stage": "(뒤에 앞 단계 익절가로 손절 이동)"}.get(s.get("move_stop"), "")
    tp = {"fixed_stages": "나눠서 익절 " + " · ".join(f"+{s['pct']:g}% 에 {s['sell_pct']:g}%{move(s)}" for s in y.get("tp_stages") or []), "drop_retrace": f"낙폭의 {y.get('tp_retrace_pct') or 0:g}% 를 되돌리면 익절",
          "atr_mult": f"하루 변동폭의 {y.get('tp_atr_mult') or 0:g}배 오르면 익절"}.get(y.get("tp_mode"), "")
    L = [f"{'종가 ' if y.get('stop_basis') == 'close' else ''}손절 -{x['stop_loss_pct']:g}%" if x["stop_loss_pct"] is not None else {"atr": f"손절 매수가에서 하루 변동폭의 {y.get('stop_atr_mult') or 0:g}배 아래", "swing_low": f"최근 {y.get('stop_swing_days')}일 저점 이탈 시 손절"}.get(y.get("stop_mode"), ""), f"장중 비상 손절 -{y['hard_stop_pct']:g}%" if y.get("stop_basis") == "close" else "",
         f"익절 +{x['take_profit_pct']:g}%" if x["take_profit_pct"] is not None else tp, "VWAP 이탈 시 매도" if y.get("vwap_loss") else "",
         (f"+{x['trailing_activate_pct']:g}% 도달 뒤 " if x["trailing_activate_pct"] else "") + f"최고가에서 -{x['trailing_stop_pct']:g}% 추적 익절" if x["trailing_stop_pct"] is not None else "",
         f"최대 {x['max_hold_days']}거래일 보유" if x["max_hold_days"] is not None else "", f"산 지 {y['max_hold_minutes']}분이 지나면 매도" if y.get("max_hold_minutes") else "", "당일 마감 전 청산" if x["force_close_eod"] else "",
         "실적 발표 전 거래일 마감 무렵 매도" if y.get("sell_before_earnings") else "", f"{y['stale_hold_days']}거래일이 지나도 {y['stale_min_pnl_pct']:+g}% 에 못 미치면 매도" if y.get("stale_hold_days") else "",
         "매도 조건식 " + " / ".join(LE.SELL_INDS[r["ind"]][0] for r in y["rules"]) if y.get("rules") else ""]
    return " · ".join(s for s in L if s)


def _x2(cfg):
    """v2 에만 있는 매도 설정"""
    return cfg["v2"]["exit"] if "v2" in cfg else {}


def _how(e, base):
    k = e["anchor"]
    if k == "pullback_from_high":
        return f"고점 {base:,.2f} 에서 하루 변동폭의 {e['pullback_atr']:g}배 내려온 값"
    if k in CLOSES:
        return f"{'정규장 종가' if k == 'regular_close' else '애프터장 마지막 값'} {base:,.2f} 의 {e['limit_offset_pct']:+g}%"
    if k == LC.DAY_OPEN:
        return f"오늘 시가 {base:,.0f} 의 {e['limit_offset_pct']:+g}%"
    return {"high20_break": "최근 20거래일의 고점", "high55_break": "최근 55거래일의 고점", "orb_15m": "개장 첫 15분의 고가", "pivot_break": "추세 셋업의 돌파 기준가", "rsi_bounce": "과매도였던 RSI 가 기준선 위로 올라서는 값",
            "ma20_pullback": "정배열 종목의 20일 이동평균"}.get(k, "오늘 거래량 가중 평균가")


def journal(a, cfg, t, side, px, target=None, base=None, why="", part=""):
    name, e = EX.name_of(t) or t, cfg["entry"]
    if side == "BUY":
        brk, how = e["anchor"] in LC.UPWARD, _how(e, base) if not why else ""
        r = f"{name}({t}) 를 {why} 조건에 따라 현재가 {px:,.2f} 부근에서 더 매수합니다." if why else f"{name}({t}) 를 목표가 {target:,.2f}({how}) 에 지정가로 매수합니다. 미국 주간거래 동안만 걸어 둡니다." if _is_night(cfg) else f"{name}({t}) 현재가 {px:,.2f} 가 목표가 {target:,.2f}({how}) 에 가까워져 목표가에 지정가 매수를 미리 냅니다." if _near(cfg) is not None else f"{name}({t}) 현재가 {px:,.2f} 가 목표가 {target:,.2f}({how}) {'위로 올라와' if brk else '아래로 내려와'} 설정한 매수 조건을 채웠습니다."
    else:
        r = f"{name}({t}) 를 {why} 조건에 따라 현재가 {px:,.2f} 부근에서 {part or '전량'} 매도합니다."
    return {"headline": _fit(f"{a.nickname} {'매수' if side == 'BUY' else '매도'} · {name}", "headline"), "reasoning": _fit(r, "reasoning"),
            "invalidation": _fit("매도 조건: " + _exit_text(cfg["exit"], _x2(cfg)) if side == "BUY" else "체결될 때까지 값을 고쳐 다시 주문합니다.", "invalidation")}


def _key_head(a, t, side, now, day=None):
    """day = _base_day 의 값. 없으면 그 시각의 거래일"""
    return f"lab:nc:{a.id}:{int(a.attempt_no or 1)}:{day or _day(EX.market_of(t), now)}:{t}:{side.lower()}:"


def _sent(a, t, side, now, day=None):
    O = EX.M("ArenaOrder")
    head = _key_head(a, t, side, now, day)
    q = O.query.filter(O.agent_id == a.id, O.idempotency_key.startswith(head, autoescape=True))
    for tag in "sra":                                                   # 익절(sell:s단계:) · 조건식 매도(sell:r묶음:) · 추가 매수(buy:a차수:)는 하루 횟수에 세지 않음
        q = q.filter(~O.idempotency_key.startswith(head + tag, autoescape=True))
    return q.count()


def _traded_today(a, t, now, day=None):
    """오늘 이미 사거나 판 종목 (손절된 종목을 곧바로 다시 사지 않게)"""
    O = EX.M("ArenaOrder")
    since = EX._utc_naive(_since(EX.market_of(t), now, day))
    since = max(since, a.round_started_at) if a.round_started_at else since
    return O.query.filter(O.agent_id == a.id, O.ticker == t, O.status == "FILLED", O.filled_at > since).first() is not None


def _same(a, text, attempt, buying):
    """주문 직전에 다시 읽은 계좌. 그새 설정 · 회차가 바뀌었거나 꺼졌으면 None"""
    A = EX.M("ArenaAgent")
    a = A.query.populate_existing().filter_by(id=a.id).first()
    ok = a is not None and a.strategy_config_json == text and int(a.attempt_no or 1) == attempt and (not buying or a.is_enabled is not False)
    return a if ok else None


def _limit(market, inst, t, side, px, edge, now, target=None):
    etf = market == "KR" and EX.is_kr_etf(EX.name_of(t), inst)
    buy, px = side == "BUY", dec(px)
    p = EX.round_tick(market, px * (1 + edge if buy else 1 - edge), etf, up=buy)
    if buy and p > dec(target):
        p = EX.round_tick(market, dec(target), etf, up=False)
    if market == "KR" and inst.get("limit_price_date") == str(EX.kst_date(now)):
        cap = inst.get("upper_limit_price" if buy else "lower_limit_price")
        if cap:
            p = min(p, cap) if buy else max(p, cap)
    return p, etf


def _wait(a, t, now, sec, why):
    _WAIT[a.id, t] = now + sec, why


def _ready(now, band):
    """한꺼번에 내는 주간거래 주문에 넘길 값 (place_order 의 ready)"""
    return {"band": dec(band), "fx": EX.D["fx"].get_rate(now)}


def _place(a, body, t, side, now, tag="", ready=None, day=None):
    """tag "w" = 교체 매도, "s단계:" = 익절, "r묶음:" = 조건식으로 일부 매도, "a차수:" = 나눠서 매수(셋은 따로 번호를 매김)"""
    head = _key_head(a, t, side, now, day) + tag
    O = EX.M("ArenaOrder")
    n = O.query.filter(O.agent_id == a.id, O.idempotency_key.startswith(head, autoescape=True)).count() if tag[:1] in ("s", "r", "a") else _sent(a, t, side, now, day)
    EX.place_order(a, body, idem_key=head + str(n + 1), now=now, ready=ready)


def _cancel_open(a, t, now, side=None, stage=False):
    """이 종목의 안 끝난 주문을 거둠(이미 체결된 수량은 그대로). 자동 청산 매도는 건드리지 않음. stage = 익절 매도만"""
    O = EX.M("ArenaOrder")
    q = O.query.filter(O.agent_id == a.id, O.ticker == t, O.status.in_(EX.OPEN), O.session != "auto")
    for i, k in [(o.id, o.idempotency_key or "") for o in (q.filter(O.side == side) if side else q)]:
        if stage and ":sell:s" not in k:
            continue
        try:
            EX.cancel_order(a, i, now=now)
        except EX.ArenaError:                                           # 그새 체결됨
            EX._db().session.rollback()


def _is_small(t, m, inst, now):
    """소형주이거나 유동성 C등급인지"""
    if inst.get("grade") == "C":
        return True
    U, mover = D["Universe"], _movers(now)[1].get(t) if m == "US" else None
    cap = U.query.filter(U.market == m, U.ticker == t).with_entities(U.market_cap).scalar()
    return cap < SMALL_CAP[m] if cap else mover is not None and mover["bucket"] in ("small", "micro")


def take_profit(cfg, entry, ref, atr):
    """익절가 하나로 끝나는 방식의 값 | None. 낙폭 되돌림 = 진입 기준가(고점 · 종가)까지의 낙폭 가운데 이만큼을 되찾는 값, 변동폭 = 하루 변동폭의 배수만큼 오른 값"""
    x, y = cfg["exit"], _x2(cfg)
    mode = y.get("tp_mode")
    p = entry * (1 + x["take_profit_pct"] / 100) if x["take_profit_pct"] is not None else entry + (ref - entry) * y["tp_retrace_pct"] / 100 if mode == "drop_retrace" and ref else entry + atr * y["tp_atr_mult"] if mode == "atr_mult" and atr else None
    return p if p is not None and p > entry * 1.001 else None


def resting(a, cfg):
    """익절을 지정가로 미리 걸어 두는 봇인지: 장외에서 사는 종가 기준 매수 · 한국 시가 기준 매수 + 실제 체결량만큼만 체결. 나머지는 원장의 자동 익절을 씀"""
    return cfg["entry"]["anchor"] in CLOSES + (LC.DAY_OPEN,) and EX.uses_trade_fill(a) and _x2(cfg)["tp_mode"] in ("single", "drop_retrace", "atr_mult")


def _signals(a, now, day=None):
    """오늘(시장마다 현지 날짜, 미국은 day 를 주면 그날) 적은 가상 매수 → {종목: 시장}"""
    S = D.get("Signal")
    if S is None:
        return {}
    days = {m: str(m == "US" and day or _day(m, now)) for m in ("US", "KR")}
    q = S.query.filter(S.agent_id == a.id, S.attempt_no == int(a.attempt_no or 1), S.trade_date.in_(set(days.values()))).with_entities(S.ticker, S.market, S.trade_date)
    return {t: m for t, m, d in q if d == days[m[:2]]}


def _record(a, cfg, z, now):
    """가상 매수: 주문 대신 한 줄만 적음. 같은 종목은 하루에 한 번"""
    t, S, day = z["ticker"], D["Signal"], _base_day(cfg, now)
    if t not in _signals(a, now, day):
        S.query.session.add(S(agent_id=a.id, attempt_no=int(a.attempt_no or 1), market=cfg.get("pool") or cfg["market"], ticker=t, trade_date=str(day or _day(cfg["market"], now)),
                              price=z["price"], target_price=z["target_price"], reason=z["reason"][:200], created_at=EX._utc_naive(now)))
        S.query.session.commit()
    return 1


def _near_upper(g, m, px, cap, day, now):
    """한국: 현재가가 오늘 상한가에 정한 폭 안으로 가까우면 까닭 | None"""
    if g["upper_limit_guard_pct"] is None or m != "KR" or not px or not cap or day != str(EX.kst_date(now)):
        return None
    left = round((1 - float(px) / float(cap)) * 100, 6)
    return f"상한가까지 {max(0, left):.1f}%" if left <= g["upper_limit_guard_pct"] else None


def _sector_full(a, cfg, t, cost, weight, now):
    """이 주문(cost, 그 시장 돈)까지 더하면 같은 섹터의 비중이 상한을 넘는 까닭 | None. 대기 중인 매수 · 오늘의 가상 매수도 셈. ETF 는 섹터가 없어 보지 않음"""
    cap = cfg["v2"]["guardrails"]["sector_cap_pct"]
    if cap is None or cfg["pool"] == "KR_ETF":
        return None
    sector = lambda x: (_local(EX.market_of(x), now).get(x) or {}).get("sector")
    s = sector(t)
    if s is None:
        return "섹터 확인 안 됨" if cfg["v2"]["universe"]["row_missing"] == "exclude" else None
    P, O, fx = EX.M("ArenaPosition"), EX.M("ArenaOrder"), float(EX._fx_valuation(a.id) or 0)
    won = lambda x, v: float(v) * (fx if EX.market_of(x) == "US" else 1)
    used = sum(won(p.ticker, p.qty * (EX.position_price(p) or p.avg_price)) for p in P.query.filter_by(agent_id=a.id) if sector(p.ticker) == s)
    used += sum(won(o.ticker, (o.req_qty - int(o.fill_qty or 0)) * (o.limit_price or 0)) for o in O.query.filter(O.agent_id == a.id, O.side == "BUY", O.status.in_(EX.OPEN)) if sector(o.ticker) == s)
    eq = EX.equity_krw(a.id, EX.M("ArenaWallet").query.get(a.id))
    if cfg.get("dry_run"):
        used += sum(x != t and sector(x) == s for x in _signals(a, now, _base_day(cfg, now))) * float(weight) / 100 * eq
    return f"섹터 비중 한도({s} {cap:g}%)" if eq and used + won(t, cost) > eq * cap / 100 else None


def _exits(a, m, now):
    """이번 회차에 이 시장에서 판 것 → [(그 시장 날짜, 종목, 실현손익 합)] 판 순서대로. 한 종목을 하루에 여러 번 나눠 판 것은 하나로 셈"""
    def load():
        O, out = EX.M("ArenaOrder"), {}
        since = EX._utc_naive(now - 120 * 86400)
        since = max(since, a.round_started_at) if a.round_started_at else since
        q = O.query.filter(O.agent_id == a.id, O.market == m, O.side == "SELL", O.fill_qty > 0, O.realized_pnl_krw.isnot(None), O.filled_at >= since).order_by(O.filled_at, O.id)
        for t, at, v in q.with_entities(O.ticker, O.filled_at, O.realized_pnl_krw):
            k = _day(m, EX._epoch(at)), t
            out[k] = out.pop(k, 0) + int(v)
        return [(*k, v) for k, v in out.items()]
    return _memo(("exits", a.id, int(a.attempt_no or 1), m), now, load, CYCLE)


def _streak(a, m, now):
    """오늘 이 시장에서 가장 길게 이어진 손실 매도 수. 뒤에 이익이 나도 줄지 않음"""
    run = most = 0
    for d, _, v in _exits(a, m, now):
        if d == _day(m, now):
            run = run + 1 if v < 0 else 0
            most = max(most, run)
    return most


def _cooling(a, cfg, t, now):
    """손실로 판 뒤 정한 거래일이 지나지 않은 종목이면 까닭 | None"""
    n, m = cfg["v2"]["guardrails"]["reentry_cooldown_days"] if "v2" in cfg else None, cfg["market"]
    if n is None:
        return None
    day = max((d for d, x, v in _exits(a, m, now) if x == t and v < 0), default=None)
    past = trading_days(m, day + timedelta(days=1), _day(m, now)) if day else None
    return f"손실 매도 뒤 {n}거래일 쉬는 중" if day and past <= n else None


def _can_trade(a, cfg, t, m, inst, ses):
    """지금 이 세션에서 살 수 없는 종목이면 까닭 | None"""
    if ses == "closed":
        return "NXT 거래 종목이 아님"
    if ses == "extended" and m == "US" and inst.get("grade") != "A" and not EX.uses_trade_fill(a):
        return "장외는 A등급만"
    return None


def _stop_price(cfg, t, entry, atr=None):
    """entry 에 샀을 때 원장에 걸어 둘 손절가 → (값 | None(손절 없음), 정할 수 없는 까닭 | None)"""
    x, y = cfg["exit"], _x2(cfg)
    if y.get("stop_mode") == "atr":
        atr = atr or (_DAY.get(t) or {}).get("atr")
        p = entry - atr * y["stop_atr_mult"] if atr else None
        return (p, None) if p and p > 0 else (None, "변동폭 확인 안 됨" if not atr else "손절가가 0 이하")
    if y.get("stop_mode") == "swing_low":
        p = LE.swing_low(_ind(t), y["stop_swing_days"])
        return (p, None) if p and p < entry else (None, "저점 확인 안 됨" if not p else "이미 최근 저점 아래")
    pct = y["hard_stop_pct"] if y.get("stop_basis") == "close" else x["stop_loss_pct"]         # 종가 손절은 장중에 비상 손절만 걸어 둠
    return (None if pct is None else entry * (1 - pct / 100)), None


def _cash_pct(a):
    """총자산 가운데 지금 쓸 수 있는 현금의 % (대기 주문에 묶인 돈은 뺌)"""
    w = EX.M("ArenaWallet").query.get(a.id)
    fx = float(EX._fx_valuation(a.id) or 0)
    eq = EX.equity_krw(a.id, w)
    return (int(w.krw_cash) - int(w.reserved_krw or 0) + (float(w.usd_cash) - float(w.reserved_usd or 0)) * fx) / eq * 100 if eq else 0


def _score(cfg, t, now):
    """비중에 쓰는 점수: 고른 정렬 기준의 값(거래대금순이면 종합 점수) | None"""
    by = cfg["v2"]["universe"]["sort_by"]
    return (_local(cfg["pool"], now).get(t) or {}).get("total_score" if by == "turnover" else by)


def _weight(a, cfg, t, cap, entry, stop, now):
    """이 종목에 모두 합쳐 쓸 비중(%) → (값 | None, 까닭). 어느 방식이든 cap(종목당 · 시장별 상한)을 넘지 않음"""
    if "v2" not in cfg:
        return cap, ""
    b = cfg["v2"]["buy"]
    if b["sizing_mode"] == "atr_risk":                                  # 손절까지 가면 총자산의 risk_pct 를 잃는 크기. 손절이 없으면 변동폭의 2배를 손절로 봄
        atr = (_DAY.get(t) or {}).get("atr")
        width = (entry - stop) / entry * 100 if stop else 2 * atr / entry * 100 if atr else None
        if not width or width <= 0:
            return None, "변동폭 확인 안 됨"
        cap = min(cap, b["risk_pct"] / width * 100)
    elif b["sizing_mode"] == "score_weight" and cfg["pool"] != "KR_ETF":        # 후보 가운데 가장 높은 점수가 상한, 나머지는 그 비율만큼. ETF 는 점수가 없어 똑같이
        v, top = _score(cfg, t, now), _memo(("top", a.id, cfg["pool"]), now, lambda: max((x for x in (_score(cfg, q, now) for q in candidates(cfg, now)) if x is not None), default=0))
        if v is None:
            return None, "점수 확인 안 됨"
        top = max(top, v)
        if v <= 0 or top <= 0:
            return None, "점수가 0 이하"
        cap = cap * v / top
    if b["min_cash_pct"] is not None:
        left = _cash_pct(a) - b["min_cash_pct"]
        if left <= 0:
            return None, f"최소 현금 {b['min_cash_pct']:g}% 유지"
    return cap, ""


def _keep_cash(a, cfg, weight):
    """이번 주문의 비중(%)을, 사고 난 뒤에도 최소 현금이 남는 만큼으로 줄임"""
    keep = cfg["v2"]["buy"]["min_cash_pct"] if "v2" in cfg else None
    return weight if keep is None else max(0, min(weight, _cash_pct(a) - keep))


def _buy(a, cfg, z, now):
    """조건이 맞은 종목 하나를 삼. → 원장에 주문을 물어봤으면 1"""
    t, m, px, e, x, night, day = z["ticker"], cfg["market"], z["price"] or z["anchor_price"], cfg["entry"], cfg["exit"], _is_night(cfg), _base_day(cfg, now)
    if night and _open_buy(a, t):                                       # 20:00 의 주문과 다음 차례가 겹침
        return 0
    inst = EX.instrument(t, m, now)
    ses, tv = EX.session_of(m, now, inst.get("is_nxt_listed")), inst.get("avg_turnover_20d")
    if why := _can_trade(a, cfg, t, m, inst, ses):
        return _wait(a, t, now, RETRY, why) or 0
    free = e["anchor"] in CLOSES + (LC.DAY_OPEN,) and EX.uses_trade_fill(a) and not cfg["watchlist"]["min_avg_turnover_20d"]      # 새로 상장해 20일치가 없어도 시장 체결량이 한도가 됨
    if not free and (tv is None or tv < (cfg["watchlist"]["min_avg_turnover_20d"] or 0)):
        return _wait(a, t, now, RETRY, "거래대금 부족" if tv is not None else "거래대금 확인 안 됨") or 0
    if _traded_today(a, t, now, day) or _sent(a, t, "BUY", now, day) >= BUY_TRIES:
        return _wait(a, t, now, RETRY, "오늘 이미 매매함") or 0
    if "v2" in cfg and (why := _late_block(cfg, t, px, now)):
        return _wait(a, t, now, CYCLE if why.endswith("확인 중") else 60, why) or 0
    ext = ses == "extended"
    lim, etf = _limit(m, inst, t, "BUY", px, dec(e["extended_slippage_bps"]) / 10000 if ext else LR.EDGE, now, z["target_price"] * (1 + e["limit_offset_pct"] / 100) if e["anchor"] in LC.UPWARD else z["target_price"])
    if _near(cfg) is not None or e["anchor"] in CLOSES:                   # 지금 가격과 관계없이 목표가에 걺
        goal = dec(_goal(cfg, z["target_price"], session(m, now)))
        lim, _ = _limit(m, inst, t, "BUY", goal, 0, now, goal)
    weight, halt = e["slot_weight_pct"], cfg["limits"]["halt_weight_pct"] if "v2" in cfg else None
    if halt is not None and halt < weight and _is_small(t, m, inst, now):
        weight = halt
    y, atr = _x2(cfg), (_DAY.get(t) or {}).get("atr")
    stop, why = _stop_price(cfg, t, float(lim))
    if why:
        return _wait(a, t, now, RETRY, why) or 0
    weight, why = _weight(a, cfg, t, weight, float(lim), stop, now)
    if weight is None:
        return _wait(a, t, now, RETRY, why) or 0
    if "v2" in cfg:
        weight = _keep_cash(a, cfg, weight * LC.SPLITS[cfg["v2"]["buy"]["split_buy"]][0])
    qty, why = LR.fit_qty(a, m, inst, ses, lim, now, dec(weight) / 100)
    if qty <= 0:
        return _wait(a, t, now, RETRY, why) or 0
    if "v2" in cfg and (why := _near_upper(cfg["v2"]["guardrails"], m, px, inst.get("upper_limit_price"), inst.get("limit_price_date"), now) or _sector_full(a, cfg, t, qty * lim, weight, now)):
        return _wait(a, t, now, 60, why) or 0
    if cfg.get("dry_run"):
        return _record(a, cfg, z, now)
    b = {"ticker": t, "side": "BUY", "order_type": "LIMIT", "tif": "DAY", "qty": qty, "limit_price": EX.s4(lim),
         "journal": journal(a, cfg, t, "BUY", px, z["target_price"], z["anchor_price"])}
    if stop is not None:
        b["stop_loss_price"] = EX.s4(EX.round_tick(m, dec(stop), etf, up=False))
    if y.get("tp_mode") == "atr_mult" and not atr:
        return _wait(a, t, now, CYCLE, "변동폭 확인 안 됨") or 0
    tp = None if resting(a, cfg) else take_profit(cfg, float(lim), z["anchor_price"], atr)
    if tp is not None:
        b["take_profit_price"] = EX.s4(EX.round_tick(m, dec(tp), etf, up=True))
    b.update({k: x[k] for k in ("trailing_stop_pct", "trailing_activate_pct") if x[k] is not None})
    _place(a, b, t, "BUY", now, ready=_ready(now, z["anchor_price"]) if night else None, day=day)
    return 1


def _open_buy(a, t):
    O = EX.M("ArenaOrder")
    return O.query.filter(O.agent_id == a.id, O.ticker == t, O.side == "BUY", O.status.in_(EX.OPEN)).first() is not None


def _pos(a, pid):
    P = EX.M("ArenaPosition")
    return P.query.populate_existing().filter_by(id=pid, agent_id=a.id).first()


def _sell(a, cfg, pid, why, px, now, tag=""):
    t = getattr(_pos(a, pid), "ticker", None)
    if t:                                                               # 걸어 둔 익절 · 남은 매수가 있으면 먼저 거둠
        _cancel_open(a, t, now, "SELL", stage=True)
        _cancel_open(a, t, now, "BUY")
    p = _pos(a, pid)
    qty = int(p.qty) - int(p.reserved_qty or 0) if p is not None else 0       # 그새 자동 청산됐으면 None
    if qty <= 0:
        return 0
    if px is None:
        px = EX.D["quotes"].get_quote(p.ticker, now=now).get("price")
        if px is None:
            _wait(a, p.ticker, now, CYCLE, "시세 없음")
            return 1
    inst = EX.instrument(p.ticker, p.market, now)
    edge = LR.EDGE * min(6, 1 + _sent(a, p.ticker, "SELL", now, _base_day(cfg, now)))        # 안 팔리면 0.3%씩 더 낮춤(최대 1.8%). 체결은 그때의 시세로 됨
    lim, _ = _limit(p.market, inst, p.ticker, "SELL", px, edge, now)
    _place(a, {"ticker": p.ticker, "side": "SELL", "order_type": "LIMIT", "tif": "DAY", "qty": qty, "limit_price": EX.s4(lim),
               "journal": journal(a, cfg, p.ticker, "SELL", float(px), why=why)}, p.ticker, "SELL", now, tag, day=_base_day(cfg, now))
    return 1


# ── 익절 진행 상태 ──────────────────────────────────────────────────────
def _state(a, p, make=True):
    """이 보유의 상태 줄. 없으면 만듦. 평단이 2% 넘게 달라졌으면 액면분할 · 병합이므로 모두 같은 비율로 고침 (저장은 부르는 쪽)"""
    S, avg = D["PosState"], float(p.avg_price)
    st = S.query.filter_by(agent_id=a.id, ticker=p.ticker, opened_at=p.opened_at).first()
    if st is None and make:
        O = EX.M("ArenaOrder")
        o = O.query.filter(O.agent_id == a.id, O.ticker == p.ticker, O.side == "BUY", O.fill_qty > 0, O.created_at <= p.opened_at).order_by(O.id.desc()).first()
        off = json.loads(a.strategy_config_json).get("buy") or {}
        ref = float(o.limit_price) / (1 + (off.get("limit_offset_pct") or 0) / 100) if o is not None and o.limit_price is not None and off.get("anchor") in CLOSES + (LC.DAY_OPEN,) else avg
        st = S(agent_id=a.id, ticker=p.ticker, opened_at=p.opened_at, entry_price=avg, ref_price=ref, entry_atr=(_DAY.get(p.ticker) or {}).get("atr"), peak_price=avg, stage_done=0, buy_stage=1, updated_at=EX._utc_naive(EX._now()))
        if off.get("split_buy", "1_full") != "1_full":
            st.last_buy_price = avg
            if o is not None and o.limit_price is not None:             # 1차 주문의 크기에서 모두 합친 목표 금액을 거꾸로 구함
                st.target_total_krw = o.req_qty * float(o.limit_price) * (float(o.fx_rate or 0) or float(EX._fx_valuation(a.id) or 0) if p.market == "US" else 1) / LC.SPLITS[off["split_buy"]][0]
        S.query.session.add(st)
    if st is not None and st.last_buy_price:
        _absorb(a, p, st)
    if st is not None and abs(avg / st.entry_price - 1) > 0.02:
        k = avg / st.entry_price
        st.entry_price, st.ref_price, st.peak_price = avg, st.ref_price * k, st.peak_price * k
        st.entry_atr = st.entry_atr and st.entry_atr * k
        st.base_qty = st.base_qty and round(st.base_qty / k)
        st.last_buy_price, st.be_stop_price = st.last_buy_price and st.last_buy_price * k, st.be_stop_price and st.be_stop_price * k
    return st


def _tagged(a, p, tag):
    """이 보유 동안 tag 로 낸 주문들 (buy:a = 나눠서 매수, sell:r = 조건식으로 일부 매도)"""
    O = EX.M("ArenaOrder")
    return O.query.filter(O.agent_id == a.id, O.ticker == p.ticker, O.created_at >= p.opened_at, O.idempotency_key.startswith(f"lab:nc:{a.id}:", autoescape=True), O.idempotency_key.contains(tag))


def _step(o):
    """주문 이름의 단계 번호 (…:buy:a2:1 → 2)"""
    return int(re.search(r":[ra](\d+):", o.idempotency_key)[1])


def _absorb(a, p, st):
    """나눠서 매수의 2 · 3차가 체결됐으면 차수 · 마지막 매수가 · 평단을 맞춤. 평단이 바뀐 것을 액면분할로 잘못 보지 않게 그 검사보다 먼저 함"""
    new = [o for o in _tagged(a, p, ":buy:a") if int(o.fill_qty or 0) > 0 and o.filled_at and o.filled_at > st.updated_at]
    if not new:
        return
    last = max(new, key=lambda o: (_step(o), o.id))
    st.buy_stage, st.last_buy_price = max(st.buy_stage or 1, _step(last)), float(last.fill_price)
    st.entry_price, st.updated_at = float(p.avg_price), EX._utc_naive(EX._now())


def _rule_sold(a, cfg, p):
    """조건식으로 일부 판 주수. 나눠서 익절의 진행에는 세지 않음"""
    if all(r["sell_pct"] == 100 for r in _x2(cfg)["rules"]):
        return 0
    return sum(int(o.fill_qty or 0) for o in _tagged(a, p, ":sell:r"))


def _lift(cfg, p, st):
    """끝난 익절 단계에 맞춰 손절을 올려 둘 값을 정함(내리지 않음)"""
    L, avg = _x2(cfg)["tp_stages"], float(p.avg_price)
    for k, q in enumerate(L[:st.stage_done], 1):
        move = q.get("move_stop")
        v = avg * (1 + L[k - 2]["pct"] / 100) if move == "prev_stage" and k > 1 else avg * LC.BREAKEVEN if move else 0
        if v > (st.be_stop_price or 0) + 1e-9:
            st.be_stop_price = v


def _raise_stop(a, cfg, pid, px, now):
    """옮긴 손절가를 원장에 적음(그 뒤의 판정은 원장이 함). 이미 그 아래면 원장이 거절하고 manage 가 바로 팖"""
    p = _pos(a, pid)
    st = _state(a, p) if p is not None else None
    if st is None or not st.be_stop_price or float(p.stop_loss_price or 0) >= st.be_stop_price - 1e-9:
        return 0
    etf = p.market == "KR" and EX.is_kr_etf(EX.name_of(p.ticker), EX.instrument(p.ticker, p.market, now))
    EX.set_position_exit(a, p.ticker, stop_loss_price=EX.s4(EX.round_tick(p.market, dec(st.be_stop_price), etf, up=True)), now=now)
    return 0


def _sell_rule(a, cfg, pid, hit, px, now):
    """조건식이 맞아 지금 주수의 일부를 팖. 같은 묶음은 한 보유에서 한 번만"""
    i, pct, why = hit
    p = _pos(a, pid)
    if p is None:
        return 0
    _cancel_open(a, p.ticker, now, "BUY")
    if resting(a, cfg):                                                 # 걸어 둔 익절은 거두고 남은 주수로 다시 걺
        _cancel_open(a, p.ticker, now, "SELL", stage=True)
    p = _pos(a, pid)
    if p is None or _sellable(a, p)[1]:
        return 0
    qty = min(max(1, math.floor(int(p.qty) * pct / 100)), _sellable(a, p)[0])
    inst = EX.instrument(p.ticker, p.market, now)
    if qty <= 0 or EX.session_of(p.market, now, inst.get("is_nxt_listed")) == "closed":
        return 0
    lim, _ = _limit(p.market, inst, p.ticker, "SELL", px, LR.EDGE, now)
    _place(a, {"ticker": p.ticker, "side": "SELL", "order_type": "LIMIT", "tif": "DAY", "qty": qty, "limit_price": EX.s4(lim),
               "journal": journal(a, cfg, p.ticker, "SELL", float(px), why=why, part=f"{qty:,}주")}, p.ticker, "SELL", now, f"r{i}:", day=_base_day(cfg, now))
    return 1


def _gc_states():
    """끝난 보유(다 팔았거나 다시 산 것, 지운 봇)의 상태 줄을 지움"""
    S, P = D.get("PosState"), EX.M("ArenaPosition")
    if S is None:
        return 0
    rows = S.query.all()
    live = {(p.agent_id, p.ticker, p.opened_at) for p in P.query.filter(P.agent_id.in_({r.agent_id for r in rows}), P.qty > 0)} if rows else set()
    gone = [r for r in rows if (r.agent_id, r.ticker, r.opened_at) not in live]
    for r in gone:
        S.query.session.delete(r)
    if gone:
        S.query.session.commit()
    return len(gone)


def _sellable(a, p):
    """→ (지금 팔 수 있는 주수, 안 끝난 매도가 있는지)"""
    O = EX.M("ArenaOrder")
    busy = O.query.filter(O.agent_id == a.id, O.ticker == p.ticker, O.side == "SELL", O.status.in_(EX.OPEN)).first() is not None
    return int(p.qty) - int(p.reserved_qty or 0), busy


def _sell_limit(a, cfg, p, qty, lim, etf, now, stage, why, px):
    _place(a, {"ticker": p.ticker, "side": "SELL", "order_type": "LIMIT", "tif": "DAY", "qty": qty, "limit_price": EX.s4(EX.round_tick(p.market, dec(lim), etf, up=True)),
               "journal": journal(a, cfg, p.ticker, "SELL", px, why=why, part=f"{qty:,}주")}, p.ticker, "SELL", now, f"s{stage}:", _ready(now, px) if _is_night(cfg) else None, _base_day(cfg, now))
    return 1


def _sell_partial(a, cfg, pid, px, now):
    """나눠서 익절. 남은 매수를 먼저 거둔 뒤, 넘은 단계까지 팔았어야 할 주수에서 이미 판 것을 뺀 만큼만 한 주문으로 팖 — 한 번에 두 단계를 넘어도 매도는 하나"""
    p, stages = _pos(a, pid), _x2(cfg)["tp_stages"]
    if p is None:
        return 0
    k = LE.stage_reached(stages, float(p.avg_price), px)
    if k <= _state(a, p).stage_done:
        return 0
    if _sellable(a, p)[1]:                                              # 먼저 낸 매도(자동 청산 포함)가 끝난 뒤에 다시 셈
        return 0
    inst = EX.instrument(p.ticker, p.market, now)
    if EX.session_of(p.market, now, inst.get("is_nxt_listed")) == "closed":
        return 0
    _cancel_open(a, p.ticker, now, "BUY")
    p = _pos(a, pid)
    st = _state(a, p) if p is not None else None
    if st is None:
        return 0
    other = _rule_sold(a, cfg, p)
    if st.base_qty is None:
        st.base_qty = int(p.qty) + other
    qty = LE.stage_total(stages, st.base_qty, k) - (st.base_qty - int(p.qty) - other)
    if qty <= 0:                                                        # 주수가 적어 이 단계에서 팔 것이 없음
        st.stage_done = k
    st.updated_at = EX._utc_naive(now)
    EX._db().session.commit()
    if qty <= 0:
        return 0
    etf, goal = p.market == "KR" and EX.is_kr_etf(EX.name_of(p.ticker), inst), float(p.avg_price) * (1 + stages[k - 1]["pct"] / 100)
    return _sell_limit(a, cfg, p, min(qty, _sellable(a, p)[0]), max(goal, px * (1 - float(LR.EDGE))), etf, now, k, f"{k}단계 익절(+{stages[k - 1]['pct']:g}%)", px)


def _rest(a, cfg, pid, px, now):
    """익절 지정가를 미리 걺. 매수가 나눠 체결되는 동안에는 새로 들어온 주수만큼 더 걺. 나눠서 매수해 평단이 바뀌었으면 걸어 둔 것을 거두고 새 평단의 익절가로 전량 다시 걺"""
    O, p = EX.M("ArenaOrder"), _pos(a, pid)
    if p is None or EX.session_of(p.market, now) == "closed":
        return 0
    q = O.query.filter(O.agent_id == a.id, O.ticker == p.ticker, O.status.in_(EX.OPEN))
    if q.filter(O.session == "auto").first() is not None:
        return 0
    if q.filter(O.side == "BUY").first() is not None and q.filter(O.side == "SELL", O.created_at > EX._utc_naive(now - REST_WAIT)).first() is not None:
        return 0
    st = _state(a, p)
    st.entry_atr = st.entry_atr or (_DAY.get(p.ticker) or {}).get("atr")
    goal = take_profit(cfg, float(p.avg_price), st.ref_price, st.entry_atr)
    EX._db().session.commit()
    if not goal:
        return 0
    want = EX.round_tick(p.market, dec(goal), False, up=True)
    if any(":sell:s" in (o.idempotency_key or "") and abs(o.limit_price - want) > EX.tick_size(p.market, want, False) for o in q.filter(O.side == "SELL")):
        _cancel_open(a, p.ticker, now, "SELL", stage=True)
        p = _pos(a, pid)                                                # 거두면서 풀린 주수 · 그새 체결된 주수를 다시 읽음
    free = _sellable(a, p)[0] if p is not None else 0
    return _sell_limit(a, cfg, p, free, goal, False, now, 1, "익절 지정가", px or float(p.avg_price)) if free > 0 else 0


def _try(f, a, cfg, t, now, buying):
    """주문 한 건. t = 쉬어 갈 이름(종목, 익절은 "tp:종목"). 설정 변경과 겹치지 않게 잠그고, 실패하면 그 종목만 잠시 쉼. → 보낸 수"""
    text, attempt = cfg["src"]
    with GUARD:
        try:
            b = _same(a, text, attempt, buying)
            return f(b) if b is not None else 0
        except EX.ArenaError as e:
            EX._db().session.rollback()
            sec = int(e.extra.get("retry_after") or 60) if e.code not in LR.NEVER_BUY else RETRY
            _wait(a, t, now, max(sec, CYCLE), e.msg)
        except FxError as e:
            EX._db().session.rollback()
            _wait(a, t, now, 60, e.msg)
        except Exception as e:                                          # 주문이 들어갔더라도 다음 차례에 대기 · 보유로 보임
            EX._db().session.rollback()
            log.warning("[RUNNER] 주문 %s %s: %s: %s", a.slug, t, type(e).__name__, e)
            _wait(a, t, now, 60, "주문 오류")
    return 1


# ── 한 바퀴 ─────────────────────────────────────────────────────────────
def _close_stop(cfg, p, px, now):
    """종가 손절: 마감 직전의 정해진 몇 분 동안만 봄"""
    x, w = _x2(cfg), _window(p.market, LR._today(p.market, now))
    a, b = CLOSE_STOP[p.market]
    return x.get("stop_basis") == "close" and w and w[1] - a <= now <= w[1] - b and px is not None and px <= float(p.avg_price) * (1 - x["stop_loss_pct"] / 100)


def _vwap_lost(cfg, p, now):
    if not _x2(cfg).get("vwap_loss") or session(p.market, now) != "regular":
        return False
    bars, w = _bars(p.ticker, now)[0], _window(p.market, LR._today(p.market, now))
    return bool(bars) and LE.vwap_loss(bars, max(0, (EX._epoch(p.opened_at) - w[0]) / 60))


def _load_held(own, index, px, now):
    """조건식으로 팔 보유 종목의 일봉 · 오늘 값 · 1분봉을 준비 (봇이 꺼져 있어도 매도는 계속하므로 감시와 따로 받음)"""
    L = [(cfg, p) for _, cfg, p in own if _x2(cfg)["rules"]]
    if not L:
        return
    tickers = {p.ticker for _, p in L} | index
    for t in tickers & set(px):
        _observe(t, *px[t], now)
    _load_daily(sorted(tickers), now, HELD_SEC)
    _load_minutes([(-1, t) for t in {p.ticker for cfg, p in L if session(p.market, now) == "regular" and any(r["ind"] in LE.MINUTE_SELL for r in _x2(cfg)["rules"])}], now, HELD_SEC)


def _lost(cfg, p, st, px, now):
    """옮긴 손절 · 실적 발표 전 청산 · 정체 종목 정리에 걸렸으면 까닭 | None"""
    x, m = _x2(cfg), p.market
    if st is not None and st.be_stop_price and px is not None and px <= st.be_stop_price:
        return "익절 뒤 옮긴 손절"
    today = LR._today(m, now)
    w = _window(m, today)
    if not w or not w[0] <= now < w[1]:
        return None
    if x["sell_before_earnings"] and now >= w[1] - EOD_MIN * 60:
        day = str((_local(pool_of(p.ticker, cfg["v2"]["markets"], now), now).get(p.ticker) or {}).get("earn") or "")[:10]
        if day and str(today) < day <= str(MH.next_trading_day(m, today)):
            return "실적 발표 전 청산"
    if x["stale_hold_days"] and px is not None and (px / float(p.avg_price) - 1) * 100 < x["stale_min_pnl_pct"]:
        n = trading_days(m, _day(m, EX._epoch(p.opened_at)), today)
        if n >= x["stale_hold_days"]:
            return f"정체 종목 정리({n}거래일)"
    return None


def _rule_hit(a, cfg, p, st, px, quotes, now):
    """매도 조건식 → (묶음 번호, 매도 비율, 이름) | None. 정규장 밖에서는 악재 공시만 봄. 값을 못 받아도 다른 줄 · 다른 매도는 그대로"""
    x, m, t = _x2(cfg), p.market, p.ticker
    rules, names, reg = x["rules"], {r["ind"] for r in x["rules"]}, session(m, now) == "regular"
    if px is None:
        return None
    pool, opened, today = pool_of(t, cfg["v2"]["markets"], now), datetime.fromtimestamp(EX._epoch(p.opened_at), LR._tz(m)).date(), LR._today(m, now)
    bad = {"disc_neg_exit": int(any(at >= EX._epoch(p.opened_at) and (c in ("offering", "insider_sell") or s == "negative") for at, c, s in _disclosures(t, now)))} if "disc_neg_exit" in names else {}
    if reg:
        row, L, bars, w = _local(pool, now).get(t) or {}, _LIVE.get(t) or {}, _bars(t, now)[0], _window(m, today)
        cap, ix = row.get("upper"), quotes.get(INDEX[m])
        old = opened < today and L.get("day") == today                  # 산 날에는 사기 전의 시가 · 고가로 팔지 않음
        live = {"open": L.get("open") if old else None, "high": L.get("high") if old else st.peak_price, "vol_ratio": _vol_ratio(t, m, now) if "bear_dump" in names else None,
                "vwap_loss": int(LE.vwap_loss(bars, max(0, (EX._epoch(p.opened_at) - w[0]) / 60))) if bars else None, "peak": st.peak_price, "upper": cap[0] if cap and cap[1] == str(EX.kst_date(now)) else None,
                "index_px": ix and ix[0], "index_ma20": (_ind(INDEX[m]) or {}).get("ma20"), "bad_news": bad.get("disc_neg_exit")}
        vals = LE.sell_values(_ind(t), px, float(p.avg_price), opened, row, live)
    else:
        vals = {**dict.fromkeys(LE.SELL_INDS), **bad}
    fired = {_step(o) for o in _tagged(a, p, ":sell:r") if int(o.fill_qty or 0) > 0} if any(r["sell_pct"] < 100 for r in rules) else ()
    hit, need = LE.eval_sell_rules(rules, vals, pool, fired)
    if need and (hit is None or hit[1] < 100):
        got, _ = _late(t, need, now)
        hit = LE.eval_sell_rules(rules, {**vals, **got}, pool, fired)[0]
    return hit


def _stale_buy(a, cfg, o, now, on):
    """근접 주문(목표가에 걸어 둔 매수)을 거둘 때가 됐는지: 매수 시간이 끝남 · 봇이 꺼짐 · 목표가가 바뀜(아직 하나도 체결되지 않은 것만)"""
    v = next((v for v in cfg["views"] if v["market"] == o.market and v["pool"] == pool_of(o.ticker, v["v2"]["markets"], now)), None)
    if v is None or not on or a.is_enabled is False or cfg.get("dry_run") or _too_late(v, o.market, now) or _time_gate(v, now):
        return True
    s = session(o.market, now, _is_night(v))
    if s is None:
        return False
    if s not in v["sessions"]:
        return True
    target = _target(v, o.ticker, now)[0]
    return bool(target) and not int(o.fill_qty or 0) and abs(float(o.limit_price) / _goal(v, target, s) - 1) > max(REPRICE, float(EX.tick_size(o.market, o.limit_price, v["pool"] == "KR_ETF") / o.limit_price))


def manage(bots, now, on):
    """대기 주문 정리 + 보유 매도(만기 · 당일 청산 · 종가 손절 · VWAP 이탈 · 익절). → 보낸 매도 수"""
    O, P, n = EX.M("ArenaOrder"), EX.M("ArenaPosition"), 0
    _gc_states()
    cfgs = {a.id: (a, cfg) for a, cfg in bots}
    if not cfgs:
        return 0
    old = []
    for o in O.query.filter(O.agent_id.in_(cfgs), O.status.in_(EX.OPEN), O.session != "auto"):      # 자동 청산 매도는 다 팔릴 때까지 둠
        a, cfg = cfgs[o.agent_id]
        if o.side == "SELL" and ":sell:s" in (o.idempotency_key or "") and resting(a, cfg):         # 걸어 둔 익절 지정가
            continue
        if o.side == "BUY" and (_near(cfg) is not None or _is_night(cfg)) and ":buy:a" not in (o.idempotency_key or ""):
            if _stale_buy(a, cfg, o, now, on):
                old.append((a, o.id))
            continue
        limit = SELL_WAIT if o.side == "SELL" else BUY_WAIT if on and a.is_enabled is not False and not cfg.get("dry_run") and not _too_late(cfg, o.market, now) else 0
        if now - EX._epoch(o.created_at) >= limit:
            old.append((a, o.id))
    for a, i in old:
        try:
            EX.cancel_order(a, i, now=now)
        except EX.ArenaError:                                           # 그새 체결됨
            EX._db().session.rollback()
    due, own = [], []
    for p in P.query.filter(P.agent_id.in_(cfgs), P.qty > 0).order_by(P.opened_at, P.id):
        a, cfg = cfgs[p.agent_id]
        why, x = _due(cfg, p.market, EX._epoch(p.opened_at), now), _x2(cfg)
        if why:
            due.append((a, cfg, p.id, p.ticker, why))
        elif x and session(p.market, now, EX.uses_trade_fill(a)) and (x["tp_mode"] == "fixed_stages" or x["stop_basis"] == "close" or x["vwap_loss"] or x["sell_before_earnings"] or x["stale_hold_days"] or x["rules"] or resting(a, cfg)
                                               or cfg["v2"]["buy"]["split_buy"] != "1_full"):
            own.append((a, cfg, p))
    index = {INDEX[p.market] for _, cfg, p in own if any(r["ind"] == "idx_ma20_break" for r in _x2(cfg)["rules"])}
    px = _prices(sorted({d[3] for d in due} | {p.ticker for _, _, p in own} | index)) if due or own else {}
    _load_held(own, index, px, now)
    fresh = lambda t: px[t][0] if t in px and px[t][1] and now - px[t][1] <= FRESH else None
    gain, lift = [], []
    for a, cfg, p in own:
        q, x = fresh(p.ticker), _x2(cfg)
        why = f"종가 손절(-{x['stop_loss_pct']:g}%)" if _close_stop(cfg, p, q, now) else "VWAP 이탈" if _vwap_lost(cfg, p, now) else None
        st = _state(a, p) if x["tp_mode"] == "fixed_stages" or x["rules"] or cfg["v2"]["buy"]["split_buy"] != "1_full" or resting(a, cfg) else None
        if st is not None and q is not None and q >= st.peak_price * 1.005:            # 0.5% 넘게 오를 때만 저장
            st.peak_price = q
        why = why or _lost(cfg, p, st, q, now)
        hit = _rule_hit(a, cfg, p, st, q, px, now) if x["rules"] and not why else None
        if hit and hit[1] == 100:
            why = hit[2]
        elif hit:
            gain.append((lambda b, cfg, pid, q, now, hit=hit: _sell_rule(b, cfg, pid, hit, q, now), a, cfg, p.id, p.ticker, q))
            continue
        if why:
            due.append((a, cfg, p.id, p.ticker, why))
        elif x["tp_mode"] == "fixed_stages" or resting(a, cfg):
            if x["tp_mode"] != "fixed_stages":
                gain.append((_rest, a, cfg, p.id, p.ticker, q))
                continue
            sold = st.base_qty - int(p.qty) - _rule_sold(a, cfg, p) if st.base_qty else -1
            while st.stage_done < len(x["tp_stages"]) and LE.stage_total(x["tp_stages"], st.base_qty or 0, st.stage_done + 1) <= sold:
                st.stage_done += 1
            _lift(cfg, p, st)
            if st.be_stop_price and q is not None and float(p.stop_loss_price or 0) < st.be_stop_price - 1e-9:
                lift.append((_raise_stop, a, cfg, p.id, p.ticker, q))
            if q is not None and LE.stage_reached(x["tp_stages"], float(p.avg_price), q) > st.stage_done:
                gain.append((_sell_partial, a, cfg, p.id, p.ticker, q))
    EX._db().session.commit()
    end = time.monotonic() + SEND_SEC
    todo = [(lambda b, cfg=cfg, pid=pid, why=why, t=t: _sell(b, cfg, pid, why, dec(fresh(t)), now), a, cfg, t) for a, cfg, pid, t, why in due] + \
           [(lambda b, f=f, cfg=cfg, pid=pid, q=q: f(b, cfg, pid, q, now), a, cfg, "tp:" + t) for f, a, cfg, pid, t, q in gain] + \
           [(lambda b, f=f, cfg=cfg, pid=pid, q=q: f(b, cfg, pid, q, now), a, cfg, "be:" + t) for f, a, cfg, pid, t, q in lift]
    for f, a, cfg, t in todo:
        if n >= MAX_SEND or time.monotonic() >= end:
            break
        if now >= _WAIT.get((a.id, t), (0,))[0]:
            n += _try(f, a, cfg, t, now, False)
    return n


def grow(bots, now, on, left):
    """나눠서 매수의 2 · 3차: 마지막 매수가보다 정한 폭만큼 오르거나(2_pyramid) 내리면(2_dip · 3_split) 더 삼. 한 주라도 판 보유에는 더하지 않음. → 보낸 매수 수"""
    P, O, L = EX.M("ArenaPosition"), EX.M("ArenaOrder"), []
    if not on or left <= 0:
        return 0
    for a, cfg in bots:
        if a.is_enabled is False or cfg.get("dry_run") or "v2" not in cfg or cfg["v2"]["buy"]["split_buy"] == "1_full":
            continue
        for p in P.query.filter(P.agent_id == a.id, P.qty > 0).order_by(P.opened_at, P.id):
            v = next((v for v in cfg["views"] if v["pool"] == pool_of(p.ticker, cfg["v2"]["markets"], now)), None)
            if v is not None and session(p.market, now, _is_night(v)) in v["sessions"] and not _too_late(v, p.market, now) and not _due(v, p.market, EX._epoch(p.opened_at), now) and _state(a, p).buy_stage < len(LC.SPLITS[cfg["v2"]["buy"]["split_buy"]]):
                L.append((a, v, p))
    EX._db().session.commit()
    if not L:
        return 0
    index = {INDEX[v["market"]] for _, v, _ in L if v["v2"]["guardrails"]["index_drop_stop_pct"] is not None}
    px, n, end = _prices(sorted({p.ticker for _, _, p in L} | index)), 0, time.monotonic() + SEND_SEC / 2
    for a, v, p in L:
        t, b, st = p.ticker, v["v2"]["buy"], _state(a, p)
        q, ts = px.get(t, (None, None))
        if n >= left or time.monotonic() >= end:
            break
        if q is None or ts is None or now - ts > FRESH or not st.last_buy_price or now < _WAIT.get((a.id, "add:" + t), (0,))[0]:
            continue
        gap = b["split_gap_pct"] / 100
        if q < st.last_buy_price * (1 + gap) if b["split_buy"] == "2_pyramid" else q > st.last_buy_price * (1 - gap):
            continue
        if O.query.filter(O.agent_id == a.id, O.ticker == t, O.side == "SELL", O.created_at >= p.opened_at, O.fill_qty > 0).first() is not None or O.query.filter(O.agent_id == a.id, O.ticker == t, O.side == "BUY", O.status.in_(EX.OPEN)).first() is not None:
            continue
        if _gate(a, v, px, now) or blocked(v, facts(v, t, now)):
            continue
        n += _try(lambda c: _add(c, v, p.id, q, now), a, v, "add:" + t, now, True)
    return n


def _add(a, cfg, pid, px, now):
    """2 · 3차 매수 한 건. 모두 합쳐도 목표 금액과 종목당 상한을 넘지 않음. 손절 · 익절은 새 평단으로 다시 걺"""
    p = _pos(a, pid)
    if p is None:
        return 0
    t, m, st, b = p.ticker, p.market, _state(a, p), cfg["v2"]["buy"]
    k, wait = st.buy_stage + 1, lambda sec, why: _wait(a, "add:" + t, now, sec, why) or 0
    inst = EX.instrument(t, m, now)
    ses = EX.session_of(m, now, inst.get("is_nxt_listed"))
    if why := _can_trade(a, cfg, t, m, inst, ses):
        return wait(RETRY, why)
    day = _base_day(cfg, now)
    if sum(o.idempotency_key.startswith(_key_head(a, t, "BUY", now, day)) for o in _tagged(a, p, f":buy:a{k}:")) >= BUY_TRIES:
        return wait(RETRY, "오늘 추가 매수를 여러 번 시도함")
    lim, etf = _limit(m, inst, t, "BUY", px, dec(cfg["entry"]["extended_slippage_bps"]) / 10000 if ses == "extended" else LR.EDGE, now, px * 1.1)
    cap, halt = cfg["entry"]["slot_weight_pct"], cfg["limits"]["halt_weight_pct"]
    if halt is not None and halt < cap and _is_small(t, m, inst, now):
        cap = halt
    fx = float(EX._fx_valuation(a.id) or 0) if m == "US" else 1
    eq = EX.equity_krw(a.id, EX.M("ArenaWallet").query.get(a.id))
    if not eq or not fx:
        return wait(60, "총자산 확인 안 됨")
    total = min(cap, (st.target_total_krw or 0) / eq * 100)
    weight = _keep_cash(a, cfg, min(total * LC.SPLITS[b["split_buy"]][k - 1], cap - int(p.qty) * px * fx / eq * 100))
    qty, why = LR.fit_qty(a, m, inst, ses, lim, now, dec(max(0, weight)) / 100)
    if qty <= 0:
        return wait(RETRY, why)
    if why := _near_upper(cfg["v2"]["guardrails"], m, px, inst.get("upper_limit_price"), inst.get("limit_price_date"), now) or _sector_full(a, cfg, t, qty * lim, weight, now):
        return wait(60, why)
    avg = (float(p.avg_price) * int(p.qty) + float(lim) * qty) / (int(p.qty) + qty)
    stop = float(p.stop_loss_price) if _x2(cfg)["stop_mode"] == "swing_low" and p.stop_loss_price is not None else _stop_price(cfg, t, avg, st.entry_atr)[0]
    tp = None if resting(a, cfg) else take_profit(cfg, avg, st.ref_price, st.entry_atr)
    if stop is not None and stop >= float(lim) or tp is not None and tp <= float(lim):
        return wait(60, "손절 · 익절가에 너무 가까움")
    if resting(a, cfg):                                                 # 걸어 둔 익절은 새 평단으로 다시 걺
        _cancel_open(a, t, now, "SELL", stage=True)
    body = {"ticker": t, "side": "BUY", "order_type": "LIMIT", "tif": "DAY", "qty": qty, "limit_price": EX.s4(lim), "journal": journal(a, cfg, t, "BUY", px, why=f"{k}차 분할 매수")}
    if stop is not None:
        body["stop_loss_price"] = EX.s4(EX.round_tick(m, dec(stop), etf, up=False))
    if tp is not None:
        body["take_profit_price"] = EX.s4(EX.round_tick(m, dec(tp), etf, up=True))
    st.updated_at = EX._utc_naive(now - 1)                              # 바로 체결돼도 다음 차례에 추가 매수로 알아보게
    EX._db().session.commit()
    _place(a, body, t, "BUY", now, f"a{k}:", day=day)
    return 1


def _swap(a, cfg, have, now, px):
    """빈 자리가 없을 때: 오늘 산 것이 아닌 보유 가운데 정한 폭보다 더 잃은, 가장 크게 잃은 종목 하나를 팔아 자리를 만듦(같은 시장, 하루 한 번). → 판 종목 | None"""
    g, m = cfg["v2"]["guardrails"]["swap_loss_pct"] if "v2" in cfg else None, cfg["market"]
    if g is None or session(m, now) != "regular":
        return None
    P, O, today = EX.M("ArenaPosition"), EX.M("ArenaOrder"), LR._today(m, now)
    if O.query.filter(O.agent_id == a.id, O.idempotency_key.startswith(f"lab:nc:{a.id}:{int(a.attempt_no or 1)}:{_base_day(cfg, now) or today}:", autoescape=True), O.idempotency_key.contains(":sell:w")).first():
        return None
    L = [p for p in P.query.filter_by(agent_id=a.id, market=m) if _day(m, EX._epoch(p.opened_at)) < today and not _sellable(a, p)[1]]
    q = {**_prices([p.ticker for p in L if p.ticker not in px]), **px} if L else {}
    worst = min(((q[p.ticker][0] / float(p.avg_price) - 1, p.id, p.ticker) for p in L if p.ticker in q and q[p.ticker][1] and now - q[p.ticker][1] <= FRESH), default=None)
    if worst is None or worst[0] * 100 > -g:
        return None
    t = worst[2]
    return t if _try(lambda b: _sell(b, cfg, worst[1], f"종목 교체(손실 {worst[0] * 100:.1f}%)", dec(q[t][0]), now, "w"), a, cfg, t, now, False) and now >= _WAIT.get((a.id, t), (0,))[0] else None


def _quiet(live, keep, now):
    """볼 장이 없고 일봉도 다 받았으면 10분에 한 번만. 개장 5분 전부터는 첫 체결을 놓치지 않게 계속 봄"""
    for a, cfg in [(a, v) for a, cfg in live for v in cfg["views"]]:
        m = cfg["market"]
        w = _window(m, LR._today(m, now))
        if session(m, now, _is_night(cfg)) in cfg["sessions"] or w and 0 <= w[0] - now <= 300 or not 0 <= now - _SNAP.get(a.id, {"at": 0})["at"] < RETRY:
            return False
    return all(t in _DAY and _DAY[t]["key"] in (None, _done_day(EX.market_of(t), now)) for t in keep)


def _index_drop(m, px, now):
    """대표 지수 ETF 의 오늘 등락률 % | 모르면 None. 장 마감 뒤에는 오늘 봉이 이미 전일 자리에 있으므로 그 앞 종가와 견줌"""
    d, p = _DAY.get(INDEX[m]) or {}, px.get(INDEX[m])
    base = d.get("before" if d.get("key") == LR._today(m, now) else "close")
    return (p[0] / base - 1) * 100 if p and base else None


def _gate(a, cfg, px, now):
    """v2 설정이 지금 이 시장의 새 매수를 통째로 막는 까닭 | None"""
    z = cfg.get("v2")
    if z is None:
        return None
    m, g = cfg["market"], z["guardrails"]
    if cfg["pending"]:
        return "아직 실행되지 않는 설정: " + " · ".join(cfg["pending"])
    if why := _time_gate(cfg, now):
        return why
    if _uses_pre(cfg) and not _pre(m, now)["ready"]:                    # 저장해 둔 것이 하나도 없는 첫 기동 때만
        return PRE_WAIT
    if g["index_drop_stop_pct"] is not None:
        x = _index_drop(m, px, now)
        if x is None or x <= -g["index_drop_stop_pct"]:
            return "지수 등락률 확인 안 됨" if x is None else f"지수 {x:.1f}% 하락"
    if g["breadth_min_pct"] is not None:
        x = _breadth(m, now)
        if x is None or x < g["breadth_min_pct"]:
            return "시장 폭 확인 안 됨" if x is None else f"시장 폭 {x:.0f}% (하한 {g['breadth_min_pct']:g}%)"
    if g["loss_streak_pause_cnt"] is not None and _streak(a, m, now) >= g["loss_streak_pause_cnt"]:
        return f"오늘 연속 손실 {g['loss_streak_pause_cnt']}번 도달"
    if g["big_loss_pause_pct"] is not None:
        base, eq = int(a.daily_start_equity_krw or 0), EX.equity_krw(a.id, EX.M("ArenaWallet").query.get(a.id))
        if base and (eq / base - 1) * 100 <= -g["big_loss_pause_pct"]:
            return "오늘 손실 한도 도달"
    keep = z["buy"]["min_cash_pct"]
    if keep is not None and _cash_pct(a) <= keep:
        return f"최소 현금 {keep:g}% 유지"
    if g["month_mdd_stop_pct"] is not None and _month_drop(a, now) >= g["month_mdd_stop_pct"]:
        return "이번 달 낙폭 한도 도달"
    return None


def _month_drop(a, now):
    """이번 달(한국 날짜, 이번 회차 안)에 총자산이 최고점에서 가장 많이 내려갔던 폭 %. 회복해도 줄지 않으므로 한 번 넘으면 그 달은 계속 멈춤"""
    d, no = EX.kst_date(now), int(a.attempt_no or 1)

    def load():
        S, since = EX.M("ArenaEquitySnapshot"), EX._utc_naive(datetime(d.year, d.month, 1, tzinfo=EX.KST).timestamp())
        since = max(since, a.round_started_at) if a.round_started_at else since
        top = drop = 0
        for (v,) in S.query.filter(S.agent_id == a.id, S.created_at >= since).order_by(S.created_at, S.id).with_entities(S.equity_krw):
            top = max(top, v)
            drop = max(drop, (1 - v / top) * 100 if top else 0)
        return top, drop
    top, drop = _memo(("month", a.id, no, d.month), now, load)
    return max(drop, (1 - EX.equity_krw(a.id, EX.M("ArenaWallet").query.get(a.id)) / top) * 100) if top else drop


def blocked(cfg, r):
    """이 종목만 막는 까닭(실적일 앞뒤 · 악재 공시) | None. r = facts 의 값"""
    g = cfg["v2"]["guardrails"]
    d = BR.earnings_blackout([r["earn"]], r["day"], g["earnings_block_before_d"], g["earnings_block_after_d"]) if g["earnings_block"] else None
    return f"실적 {d}" if d else f"악재 공시({r['news']})" if g["disclosure_block"] and r["news"] else None


def facts(cfg, t, now):
    """종목의 실적일 · 악재 공시"""
    return {"earn": (_local(cfg["pool"], now).get(t) or {}).get("earn"), "day": EX.kst_date(now), "news": _news(t, cfg["v2"]["guardrails"], now)}


def _new_today(a, now, day=None):
    """오늘 새로 산(또는 사려고 걸어 둔) 종목"""
    O, out = EX.M("ArenaOrder"), set()
    for m in ("US", "KR"):
        since = EX._utc_naive(_window("US", day)[1] if day and m == "US" else _since(m, now))      # 종가 기준 매수의 하루 = 그날 마감부터 다음 날 프리마켓까지
        since = max(since, a.round_started_at) if a.round_started_at else since
        q = O.query.filter(O.agent_id == a.id, O.market == m, O.side == "BUY", O.created_at >= since)
        out |= {o.ticker for o in q if ":buy:a" not in (o.idempotency_key or "") and (o.status in EX.OPEN or int(o.fill_qty or 0) > 0)}
    return out


def _full(cfg, t, have, new, now):
    """v2 의 시장별 상한에 걸렸으면 까닭. have = 보유 · 대기 · (가상 매수면) 오늘 기록, new = 오늘 새로 산 것 + 오늘 기록"""
    if "v2" not in cfg:
        return None
    cap, ms = cfg["limits"]["by_market"][cfg["pool"]], cfg["v2"]["markets"]
    n = lambda S: sum(pool_of(x, ms, now) == cfg["pool"] for x in S)
    if n(have) >= cap["positions"]:
        return "이 시장의 빈 자리 없음"
    return "오늘 신규 한도 도달" if cap["new_per_day"] is not None and n(new) >= cap["new_per_day"] else None


def watch(bots, now, on, left, first=False):
    """켜진 봇의 후보를 보고 조건이 맞으면 매수. first = 주간거래 봇의 20:00 주문(시세 · 일봉을 기다리지 않고 모두 한 번에). → 보낸 매수 수"""
    live = [(a, cfg) for a, cfg in bots if a.is_enabled is not False]
    for i in () if first else set(_SNAP) - {a.id for a, _ in live}:
        _SNAP.pop(i, None)
    lists, mine = {}, {}
    for a, cfg in live:
        L = [candidates(v, now) for v in cfg["views"]]
        mine[a.id] = deal(L, cfg["watchlist"]["max_candidates"])
        lists.update({(a.id, k): [t for t in x if t in mine[a.id]] for k, x in enumerate(L)})
    keep = share_out([mine[a.id] for a, _ in live], [cfg["watchlist"]["max_candidates"] for _, cfg in live])
    if not live:
        return 0
    daily = {t for a, cfg in live for k, v in enumerate(cfg["views"]) if _needs_daily(v) for t in lists[a.id, k] if t in keep}
    if _quiet(live, daily, now):
        return 0
    held_px = [p for p in EX.M("ArenaPosition").query.filter(EX.M("ArenaPosition").agent_id.in_([a.id for a, cfg in live if _x2(cfg).get("vwap_loss")]))]      # VWAP 이탈을 볼 보유
    index = {INDEX[v["market"]] for _, cfg in live for v in cfg["views"] if "v2" in v and v["v2"]["guardrails"]["index_drop_stop_pct"] is not None}
    names = sorted(index) if first else list(keep) + sorted(index - set(keep))
    px = _prices(names) if keep and names else {}
    for t, (p, ts) in px.items():
        _observe(t, p, ts, now)
    t0 = time.monotonic()
    _load_daily([] if first else sorted(index) + sorted(daily - index, key=lambda t: session(EX.market_of(t), now) is None), now)      # 지금 거래 중인 시장부터
    _MEM["daily"] = time.monotonic() - t0
    want = {p.ticker: -1 for p in held_px if session(p.market, now) == "regular"}      # 1분봉 몫은 보유 종목이 먼저
    for a, cfg in live:
        for k, v in enumerate(cfg["views"]):
            if session(v["market"], now) == "regular" and "regular" in v["sessions"]:
                for i, t in enumerate(lists[a.id, k]):
                    if t in keep and t in px and (q := _need_minutes(v, t, i, px[t][0], now)) is not None:
                        want[t] = min(q, want.get(t, 1))
    yielded, ws = (False, ()) if first else (_load_minutes([(k, t) for t, k in want.items()], now), _tiers(list(keep), now))
    n, end = 0, time.monotonic() + SEND_SEC * (10 if first else 1)
    P, O = EX.M("ArenaPosition"), EX.M("ArenaOrder")
    turn = int(now // CYCLE) % len(live)
    for a, whole in live[turn:] + live[:turn]:                          # 늘 같은 봇이 먼저 사지 않게
        aid, slots, items, dry = a.id, whole["entry"]["max_slots"], [], bool(whole.get("dry_run"))
        held = {t for (t,) in P.query.filter_by(agent_id=aid).with_entities(P.ticker)}
        wait = {t for (t,) in O.query.filter(O.agent_id == aid, O.status.in_(EX.OPEN), O.side == "BUY").with_entities(O.ticker)}
        day = _base_day(whole, now)
        sig = set(_signals(a, now, day)) if dry or "v2" in whole else set()
        new = _new_today(a, now, day) if "v2" in whole else set()
        opened = None
        for k, cfg in enumerate(whole["views"]):
            m = cfg["market"]
            s = session(m, now, _is_night(cfg))
            opened = opened or s
            gate = "신규 매수 꺼짐" if not on else "당일 청산 시간" if _too_late(cfg, m, now) else _gate(a, cfg, px, now)
            for i, t in enumerate(lists[aid, k]):
                if t not in keep:
                    continue
                p, ts = px.get(t, (None, None))
                z, go = _check(cfg, t, i, p, ts, now, yielded)
                z["tier"] = "ws" if t in ws else "poll20s"
                items.append(z)
                hold, have = _WAIT.get((aid, t), (0, "")), held | wait | (sig if dry else set())
                stop = gate or ("빈 자리 없음" if len(have) >= slots else _full(cfg, t, have, new | sig, now)) or ("v2" in cfg and (blocked(cfg, facts(cfg, t, now)) or _cooling(a, cfg, t, now))) or None
                if t in held or t in wait:
                    z["reason"] = "보유 중" if t in held else "주문 대기 중"
                elif dry and t in sig:
                    z["reason"] = "가상 매수 기록됨"
                elif not go:
                    continue
                elif stop == "빈 자리 없음" and not dry and n < left and now >= hold[0] and (out := _swap(a, cfg, have, now, px)):
                    n += 1
                    z["reason"] = f"조건 충족 · {out} 교체 매도함"
                elif stop or now < hold[0]:
                    z["reason"] = f"조건 충족 · {hold[1] if now < hold[0] and not gate else stop}"
                elif n >= left or time.monotonic() >= end:
                    z["reason"] = "조건 충족 · 다음 차례에 주문"
                else:
                    at = EX._now() if first else now
                    sent = _try(lambda b: _buy(b, cfg, z, at), a, cfg, t, at, True)
                    n += 0 if dry else sent
                    if now < _WAIT.get((aid, t), (0,))[0]:
                        z["reason"] = f"조건 충족 · {_WAIT[aid, t][1]}"
                    elif sent:
                        for x in (sig, new) if dry else (wait, new):
                            x.add(t)
                        z["reason"] = "가상 매수 기록됨" if dry else "주문함"
        wait_pre = any(_uses_pre(v) and not _pre(v["market"], now)["ready"] for v in whole["views"])
        _SNAP[aid] = {"at": now, "session": opened or "closed", "items": items, "dropped": sum(t not in keep for t in mine[aid]), "notice": PRE_WAIT if wait_pre else None}
    return n


def snapshot(agent_id):
    """화면용 감시 상태(메모리). 아직 한 번도 안 돌았으면 빈 목록"""
    return _SNAP.get(agent_id) or {"at": None, "session": None, "items": [], "dropped": 0, "notice": None}


def forget(agent_id):
    """설정이 바뀌거나 초기화된 봇의 메모리를 비움"""
    _SNAP.pop(agent_id, None)
    for k in [k for k in list(_WAIT) if k[0] == agent_id]:
        _WAIT.pop(k, None)


def _clean(now):
    """지난 날의 메모리 정리"""
    for m in (_LIVE, _MIN):
        for t in [t for t, z in m.items() if z["day"] < EX.kst_date(now) - timedelta(days=3)]:
            m.pop(t, None)
    for k in [k for k, v in _WAIT.items() if v[0] < now]:
        _WAIT.pop(k, None)


def night_floor():
    """주간거래 봇들이 정한 가장 낮은 상승률 하한(%)"""
    return min((cfg["v2"]["universe"]["reg_change_min_pct"] or NM.FLOOR for _, cfg in _bots() if _is_night(cfg)), default=NM.FLOOR)


def warm_night(tickers):
    """20:00 의 주문이 기다리지 않게 종목 정보 · 환율을 미리 받아 둠"""
    if not any(_is_night(cfg) for _, cfg in _bots()):
        return
    now = EX._now()
    for t in tickers:
        try:
            EX.instrument(t, "US", now)
        except EX.ArenaError as e:
            EX._db().session.rollback()
            log.warning("[RUNNER] 종목 정보 %s: %s", t, e.code)
    try:
        EX.D["fx"].get_rate(now)
    except FxError as e:
        log.warning("[RUNNER] 환율: %s", e.code)


def open_night(now=None):
    """주간거래가 열린 뒤 처음 한 번: 후보 전체에 지정가를 한꺼번에 냄. 빠진 것(실패 · 늦게 더해진 후보)은 다음 차례에 watch 가 이어서. → 보낸 매수 수"""
    now = EX._now() if now is None else now
    day = NM.night_day(now)
    if "Universe" not in D or day is None or _MEM.get("night") == day or not OPENING.acquire(blocking=False):
        return 0
    try:
        if _MEM.get("night") == day or _evening(now) is None:
            return 0
        bots = [(a, cfg) for a, cfg in _bots() if _is_night(cfg)]
        n = watch(bots, now, enabled(), 1000, True) if bots else 0
        _MEM["night"] = day
        return n
    except Exception as e:
        D["db"].session.rollback()
        log.warning("[RUNNER] 주간거래 첫 주문 %s: %s", type(e).__name__, e)
        return 0
    finally:
        OPENING.release()


def tick(now=None):
    """→ 이번에 보낸 주문 수"""
    if "Universe" not in D:
        return 0
    now = EX._now() if now is None else now
    open_night(now)
    if 0 <= now - _MEM["last"] < CYCLE:
        return 0
    _MEM.update(last=now, daily=0)
    s, n = D["db"].session, 0
    try:
        bots = _bots()
        if not bots:
            _SNAP.clear()
            return 0
        for _, cfg in bots:
            if cfg["entry"]["anchor"] == "regular_close":               # 이 차례가 끝날 때까지 같은 날을 씀 (16:00 직후 새 기록이 들어와도 주문 이름이 갈리지 않게)
                day = _base_day(cfg, now)
                for v in cfg["views"] + [cfg]:
                    v["base_day"] = day
        on = enabled()
        n = manage(bots, now, on)
        n += grow(bots, now, on, MAX_SEND - n)
        day = NM.night_day(now)                                         # 20:00 의 첫 주문이 끝나기 전에는 그 봇을 같이 보지 않음 (빈 자리를 두 곳에서 세지 않게)
        n += watch([(a, cfg) for a, cfg in bots if day is None or not _is_night(cfg) or _MEM.get("night") == day], now, on, MAX_SEND - n)
        _clean(now)
        _prefill(bots, now, DAILY_SEC - _MEM["daily"])
    except Exception as e:
        s.rollback()
        log.warning("[RUNNER] %s: %s", type(e).__name__, e)
    return n
