"""실험실 · 아레나 통합 4단계 — 노코드 감시형 봇. 설정(strategy_config_json)대로 종목을 지켜보다가 조건이 맞을 때만 아레나에 주문.

아레나 10초 루프 끝에서 lab_rules.tick 다음에 tick() 이 불리고(ARENA_SCHEDULER=1 인 프로세스만, 새 스레드 없음) 20초에 한 번 돎.
감시 값(목표가 · 현재가 · 남은 거리 · 기준값)은 메모리에만 두고 DB 에는 쓰지 않음. 화면은 snapshot() 을 읽음.
  manage : 오래된 대기 주문 취소 + 보유 만기 · 당일 청산 매도. LAB_RUNNER_ENABLED 와 무관하게 늘 돎
  watch  : 후보 시세 1묶음 → 일봉 · 1분봉(한 번에 시간 한도 안에서만) → 목표가 → 조건이 맞으면 매수
LAB_RUNNER_ENABLED=1 일 때만 새로 삼(기본 0). 손절 · 익절 · 추적 익절은 주문에 담아 보내고 판정은 원장(arena_exchange)이 함.
규칙 봇의 계산(rule_data._LOCK)이 도는 동안에는 1분봉을 받지 않음.
"""
import json
import logging
import math
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import bots.rule_data as R
import bots.rule_volume as V
import market.market_hours as MH
from services import arena_exchange as EX, lab_rules as LR
from services.arena_fx import FxError, dec
from services.arena_quotes import parse_ts

log = logging.getLogger("lab_runner")

CYCLE = 20                      # 감시 주기(초)
MAX_TICKERS, MAX_PER_BOT = 120, 15
MAX_SEND = 4                    # 한 번에 보내는 주문 수
MAX_MINUTE, NEAR_PCT = 10, 2.0  # 1분봉: 한 번에 볼 종목 수, 목표가까지 이만큼(%) 가까울 때만
DAILY_SEC, MINUTE_SEC, SEND_SEC, TIER_SEC = 4, 4, 6, 2      # 한 번에 쓰는 시간 한도(초). 아레나 자동 청산이 밀리지 않게
MINUTE_AGE = 5                  # 1분봉이 이보다(분) 오래됐으면 매수하지 않음
VWAP_BARS = 5                   # vwap 봇은 개장 뒤 이만큼(분 · 봉 수 모두) 쌓인 뒤부터 삼
FRESH = 60                      # 체결 시각이 이보다(초) 오래된 시세로는 사지 않음
BUY_WAIT, SELL_WAIT, BUY_TRIES = 185, 90, 3
EOD_MIN = 20                    # 정규장 마감 몇 분 전부터 만기 · 당일 청산을 내는지
SPLIT_GUARD = 0.6               # 전일 종가의 이 배 아래면 액면분할로 보고 사지 않음
RETRY = 600
SOURCES = ("rule_us_pool", "top_turnover", "manual")
SESSIONS = {"US": ("regular", "pre", "after"), "KR": ("regular", "nxt")}
RAW = {"regular": "regular", "premarket": "pre", "afterhours": "after"}     # 미국 주간거래(overnight)는 자동 청산이 없어 뺌

D = {}                          # db · State · Universe · prices(종목들) · daily(종목) · minutes(종목, 시장, 날, until, have)
_MEM = {"last": 0.0}
_SRC, _DAY, _LIVE, _MIN, _TIER, _WAIT, _SNAP = {}, {}, {}, {}, {}, {}, {}
GUARD = threading.RLock()       # 주문 한 건과 설정 변경 · 초기화가 겹치지 않게


def init(deps):
    D.update(deps)
    _MEM["last"] = 0.0
    for m in (_SRC, _DAY, _LIVE, _MIN, _TIER, _WAIT, _SNAP):
        m.clear()


def enabled():
    return os.environ.get("LAB_RUNNER_ENABLED", "0").strip() == "1"


# ── 설정 검사 ───────────────────────────────────────────────────────────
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


def _pick(v, name, allowed):
    if not isinstance(v, str) or v not in allowed:
        _bad(f"{name} 는 {' · '.join(allowed)} 중 하나여야 합니다")
    return v


def validate_strategy_config(cfg):
    """v1 설정 검사 → 빠진 값을 채운 새 설정. 어긋나면 ArenaError 400. 매도 조건은 기본값을 넣지 않음"""
    _keys(cfg, "설정", ("version", "market", "sessions", "watchlist", "entry", "exit", "trade_fill_enabled", "fill_share"))
    if cfg.get("version") != 1 or isinstance(cfg.get("version"), bool):
        _bad("version 은 1 이어야 합니다")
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
    if not eod and all(z[k] is None for k in ("stop_loss_pct", "take_profit_pct", "trailing_stop_pct", "max_hold_days")):
        _bad("매도 조건이 하나는 있어야 합니다")
    if z["trailing_activate_pct"] is not None and z["trailing_stop_pct"] is None:
        _bad("trailing_activate_pct 는 trailing_stop_pct 와 함께 써야 합니다")
    fill, share = cfg.get("trade_fill_enabled", False), _num(cfg.get("fill_share", 1), "fill_share", 0.01, 1)
    if not isinstance(fill, bool):
        _bad("trade_fill_enabled 는 true 또는 false 여야 합니다")
    if fill:                                                            # 꺼짐 · 1 은 기본값이라 적지 않음(예전 설정과 같은 모양이라야 저장할 때 새 회차가 안 됨)
        out["trade_fill_enabled"] = True
    if share != 1:
        out["fill_share"] = share
    return out


# ── 봇 · 날짜 ───────────────────────────────────────────────────────────
is_nocode = EX.is_nocode


def nocode_query():
    A = EX.M("ArenaAgent")
    return A.query.filter(A.agent_type == EX.LAB, A.rule_book.is_(None), A.strategy_config_json.isnot(None), A.status == "approved").order_by(A.id)


def _bots():
    """→ [(계좌, 설정)]. src = 읽은 때의 원문 · 회차. 읽을 수 없는 설정은 건너뜀"""
    out = []
    for a in nocode_query():
        try:
            text = a.strategy_config_json
            out.append((a, {**validate_strategy_config(json.loads(text)), "src": (text, int(a.attempt_no or 1))}))
        except Exception as e:
            log.warning("[RUNNER] 설정을 읽지 못함 %s: %s", a.slug, e)
    return out


def _dt(now):
    return datetime.fromtimestamp(now, timezone.utc)


def session(market, now):
    """→ regular · pre · after · nxt · None"""
    s = RAW.get(MH.us_session(_dt(now)) if market == "US" else MH.kr_session(_dt(now)))
    return s if market == "US" or s in ("regular", None) else "nxt"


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
    x, today = cfg["exit"], LR._today(market, now)
    limit, w = 1 if x["force_close_eod"] else x["max_hold_days"], _window(market, today)
    if limit is None or not w or not w[0] <= now < w[1]:
        return None
    held = trading_days(market, datetime.fromtimestamp(opened, LR._tz(market)).date(), today)
    if held < limit or held == limit and now < w[1] - EOD_MIN * 60:
        return None
    return "당일 청산" if x["force_close_eod"] else f"보유 {held}거래일 만기"


def _too_late(cfg, market, now):
    """오늘 사면 오늘 닫을 수 없는 때(당일 청산 봇의 마감 직전 · 마감 뒤)"""
    w = _window(market, LR._today(market, now))
    return (cfg["exit"]["force_close_eod"] or cfg["exit"]["max_hold_days"] == 1) and w is not None and now >= w[1] - EOD_MIN * 60


# ── 감시 후보 ───────────────────────────────────────────────────────────
def _source(kind, market, now):
    """→ [(종목, 하루 거래대금)] 거래대금 큰 순. 5분 동안 다시 씀"""
    hit = _SRC.get((kind, market))
    if hit and 0 <= now - hit[0] < 300:
        return hit[1]
    U, S = D["Universe"], D["State"]
    q = U.query.filter(U.market == market, U.cap_rank.isnot(None), U.turnover.isnot(None))
    if kind == "rule_us_pool":
        pool, since = [], str(EX.kst_date(now) - timedelta(days=7))
        for bot in ("rule_us_intraday", "dry:rule_us_intraday"):        # 정식 장부가 아직 없으면 숨겨 돌리는 장부
            for (text,) in S.query.filter(S.bot_key == bot, S.check_date >= since).order_by(S.check_date.desc()).with_entities(S.orders_json).limit(3):
                pool = pool or (json.loads(text or "{}").get("day") or {}).get("pool") or []
        q = q.filter(U.ticker.in_(pool or [""]))
    out = [(u.ticker, u.turnover) for u in q.order_by(U.turnover.desc(), U.ticker).limit(300) if EX.TICKER_RE[market].match(u.ticker)]
    _SRC[kind, market] = now, out
    return out


def candidates(cfg, now):
    w = cfg["watchlist"]
    if w["source"] == "manual":
        rows = [(t, None) for t in w["manual_tickers"]]
    else:
        rows = [(t, v) for t, v in _source(w["source"], cfg["market"], now) if v >= (w["min_avg_turnover_20d"] or 0)]
    return [t for t, _ in rows[:w["max_candidates"]]]


def share_out(lists):
    """봇마다 한 종목씩 번갈아 담아 전체 MAX_TICKERS 까지 → 담은 종목들"""
    out = {}
    for i in range(MAX_PER_BOT):
        for L in lists:
            if i < len(L) and (L[i] in out or len(out) < MAX_TICKERS):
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
    df = toss.get_candles_df(ticker, interval="1d", min_bars=60)
    return [] if df is None else [(i.date(), *map(float, r)) for i, r in zip(df.index, df[["Open", "High", "Low", "Close"]].to_numpy())]


def _done_day(market, now):
    """장이 끝나고 30분이 지난 마지막 거래일"""
    d = LR._today(market, now)
    w = _window(market, d)
    return d if w and now >= w[1] + 1800 else MH.prev_trading_day(market, d)


def _load_daily(tickers, now):
    """일봉이 없거나 새 거래일이 끝났거나, 장중에 켜져 오늘 시가 · 고가를 모르는 종목만. 시간 한도 안에서"""
    end = time.monotonic() + DAILY_SEC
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
        old = [r for r in rows if r[0] <= done][-21:]
        if len(old) < 21:
            if not (z and z["key"] == done):
                _DAY[t] = {"key": None, "retry": now + RETRY}
            continue
        tr = [max(h, p[4]) - min(l, p[4]) for p, (_, _o, h, l, _c) in zip(old, [r[:5] for r in old[1:]])]
        _DAY[t] = {"key": done, "high20": max(r[2] for r in old[1:]), "atr": sum(tr) / 20, "close": old[-1][4]}
        now_row = next((r for r in rows if r[0] == today and today > done), None)
        if blind and now_row:
            L["open"], L["high"] = now_row[1], max(now_row[2], L.get("high") or 0)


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


def _load_minutes(want, now):
    """want = [(급한 순서, 종목)]. 규칙 봇이 자료를 받는 중이면 이번에는 양보. → 양보했는지"""
    n, end = 0, time.monotonic() + MINUTE_SEC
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
    if not d or d["key"] is None:
        return None, None, "일봉 부족" if d else "일봉 대기"
    if cfg["entry"]["anchor"] == "vwap":
        bars = _bars(t, now)[0] if session(cfg["market"], now) == "regular" else None
        v = bars and vwap(bars)
        return (v, v, None) if v else (None, None, "1분봉 대기")
    hi = max(x or 0 for x in (d["high20"], L.get("high"), L.get("ext_high") if cfg["sessions"] != ["regular"] else 0))
    p = hi - cfg["entry"]["pullback_atr"] * d["atr"]
    return (p, hi, None) if p > 0 else (None, hi, "목표가가 0 이하")


def _need_minutes(cfg, t, rank, px, now):
    """1분봉이 필요하면 급한 순서(0 = 이미 목표가 안) | None"""
    p = _target(cfg, t, now)[0]
    inside = 0 if p and px <= p else 1
    if cfg["entry"]["anchor"] == "vwap":
        o = (_LIVE.get(t) or {}).get("open")
        near = abs(px / o - 1) * 100 <= cfg["entry"]["vwap_prefilter_open_pct"] if o else rank < 10       # 시가를 모르면 거래대금 상위 10종목만
        return inside if near else None
    return inside if p and px <= p * (1 + NEAR_PCT / 100) else None


def _check(cfg, t, rank, px, ts, now, yielded):
    """→ (감시 줄, 지금 사도 되는지). 계좌와 상관없는 조건만 봄"""
    s, m = session(cfg["market"], now), cfg["market"]
    target, base, why = _target(cfg, t, now)
    go, z = False, {"ticker": t, "name": EX.name_of(t) or t, "price": px, "target_price": target and round(target, 4), "anchor_price": base and round(base, 4),
                    "distance_pct": round((px / target - 1) * 100, 2) if px and target else None, "tier": "poll20s"}
    d = _DAY.get(t) or {}
    if not px:
        why = "시세 없음"
    elif s not in cfg["sessions"]:
        why = "장 시간 아님"
    elif d.get("close") and px < d["close"] * SPLIT_GUARD:
        why = "급락 · 액면분할 확인 필요"
    elif cfg["entry"]["anchor"] == "vwap" and _need_minutes(cfg, t, rank, px, now) is None:
        why = "시가에서 멀어 제외"
    elif why:
        why = "1분봉 대기 (규칙 봇 계산 중)" if yielded and why == "1분봉 대기" else why
    elif ts is None or not -5 <= now - ts <= FRESH:
        why = "체결 시각이 오래됨"
    elif s != "regular" and px > target * (1 - cfg["entry"]["extended_slippage_bps"] / 1e4) or px > target:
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
    z["reason"] = why
    return z, go


# ── 주문 ────────────────────────────────────────────────────────────────
def _fit(text, key):
    lo, hi = EX.JOURNAL_LIMITS[key]
    text = " ".join(str(text).split())
    return (text if len(text) >= lo else f"{text} (실험실 노코드 봇이 설정한 조건에 따라 자동으로 남긴 기록입니다. 사람의 판단은 없습니다.)")[:hi].strip()


def _exit_text(x):
    L = [f"손절 -{x['stop_loss_pct']:g}%" if x["stop_loss_pct"] is not None else "", f"익절 +{x['take_profit_pct']:g}%" if x["take_profit_pct"] is not None else "",
         (f"+{x['trailing_activate_pct']:g}% 도달 뒤 " if x["trailing_activate_pct"] else "") + f"최고가에서 -{x['trailing_stop_pct']:g}% 추적 익절" if x["trailing_stop_pct"] is not None else "",
         f"최대 {x['max_hold_days']}거래일 보유" if x["max_hold_days"] is not None else "", "당일 마감 전 청산" if x["force_close_eod"] else ""]
    return " · ".join(s for s in L if s)


def journal(a, cfg, t, side, px, target=None, base=None, why=""):
    name, e = EX.name_of(t) or t, cfg["entry"]
    if side == "BUY":
        how = f"고점 {base:,.2f} 에서 하루 변동폭의 {e['pullback_atr']:g}배 내려온 값" if e["anchor"] == "pullback_from_high" else "오늘 거래량 가중 평균가"
        r = f"{name}({t}) 현재가 {px:,.2f} 가 목표가 {target:,.2f}({how}) 아래로 내려와 설정한 매수 조건을 채웠습니다."
    else:
        r = f"{name}({t}) 를 {why} 조건에 따라 현재가 {px:,.2f} 부근에서 전량 매도합니다."
    return {"headline": _fit(f"{a.nickname} {'매수' if side == 'BUY' else '매도'} · {name}", "headline"), "reasoning": _fit(r, "reasoning"),
            "invalidation": _fit("매도 조건: " + _exit_text(cfg["exit"]) if side == "BUY" else "체결될 때까지 값을 고쳐 다시 주문합니다.", "invalidation")}


def _key_head(a, t, side, now):
    return f"lab:nc:{a.id}:{int(a.attempt_no or 1)}:{LR._today(EX.market_of(t), now)}:{t}:{side.lower()}:"


def _sent(a, t, side, now):
    O = EX.M("ArenaOrder")
    return O.query.filter(O.agent_id == a.id, O.idempotency_key.startswith(_key_head(a, t, side, now), autoescape=True)).count()


def _traded_today(a, t, now):
    """오늘 이미 사거나 판 종목 (손절된 종목을 곧바로 다시 사지 않게)"""
    O, m = EX.M("ArenaOrder"), EX.market_of(t)
    d = LR._today(m, now)
    since = EX._utc_naive(datetime(d.year, d.month, d.day, tzinfo=LR._tz(m)).timestamp())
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


def _place(a, body, t, side, now):
    EX.place_order(a, body, idem_key=_key_head(a, t, side, now) + str(_sent(a, t, side, now) + 1), now=now)


def _buy(a, cfg, z, now):
    """조건이 맞은 종목 하나를 삼. → 원장에 주문을 물어봤으면 1"""
    t, m, px, e, x = z["ticker"], cfg["market"], z["price"], cfg["entry"], cfg["exit"]
    inst = EX.instrument(t, m, now)
    ses, tv = EX.session_of(m, now, inst.get("is_nxt_listed")), inst.get("avg_turnover_20d")
    if ses == "closed":
        return _wait(a, t, now, RETRY, "NXT 거래 종목이 아님") or 0
    if ses == "extended" and m == "US" and inst.get("grade") != "A" and not EX.uses_trade_fill(a):
        return _wait(a, t, now, RETRY, "장외는 A등급만") or 0
    if tv is None or tv < (cfg["watchlist"]["min_avg_turnover_20d"] or 0):
        return _wait(a, t, now, RETRY, "거래대금 부족" if tv is not None else "거래대금 확인 안 됨") or 0
    if _traded_today(a, t, now) or _sent(a, t, "BUY", now) >= BUY_TRIES:
        return _wait(a, t, now, RETRY, "오늘 이미 매매함") or 0
    ext = ses == "extended"
    lim, etf = _limit(m, inst, t, "BUY", px, dec(e["extended_slippage_bps"]) / 10000 if ext else LR.EDGE, now, z["target_price"])
    qty, why = LR.fit_qty(a, m, inst, ses, lim, now, dec(e["slot_weight_pct"]) / 100)
    if qty <= 0:
        return _wait(a, t, now, RETRY, why) or 0
    b = {"ticker": t, "side": "BUY", "order_type": "LIMIT", "tif": "DAY", "qty": qty, "limit_price": EX.s4(lim),
         "journal": journal(a, cfg, t, "BUY", px, z["target_price"], z["anchor_price"])}
    if x["stop_loss_pct"] is not None:
        b["stop_loss_price"] = EX.s4(EX.round_tick(m, lim * (1 - dec(x["stop_loss_pct"]) / 100), etf, up=False))
    if x["take_profit_pct"] is not None:
        b["take_profit_price"] = EX.s4(EX.round_tick(m, lim * (1 + dec(x["take_profit_pct"]) / 100), etf, up=True))
    b.update({k: x[k] for k in ("trailing_stop_pct", "trailing_activate_pct") if x[k] is not None})
    _place(a, b, t, "BUY", now)
    return 1


def _sell(a, cfg, p, why, px, now):
    qty = int(p.qty) - int(p.reserved_qty or 0) if p is not None else 0       # 그새 자동 청산됐으면 None
    if qty <= 0:
        return 0
    if px is None:
        px = EX.D["quotes"].get_quote(p.ticker, now=now).get("price")
        if px is None:
            _wait(a, p.ticker, now, CYCLE, "시세 없음")
            return 1
    inst = EX.instrument(p.ticker, p.market, now)
    edge = LR.EDGE * min(6, 1 + _sent(a, p.ticker, "SELL", now))        # 안 팔리면 0.3%씩 더 낮춤(최대 1.8%). 체결은 그때의 시세로 됨
    lim, _ = _limit(p.market, inst, p.ticker, "SELL", px, edge, now)
    _place(a, {"ticker": p.ticker, "side": "SELL", "order_type": "LIMIT", "tif": "DAY", "qty": qty, "limit_price": EX.s4(lim),
               "journal": journal(a, cfg, p.ticker, "SELL", float(px), why=why)}, p.ticker, "SELL", now)
    return 1


def _try(f, a, cfg, t, now, buying):
    """주문 한 건. 설정 변경과 겹치지 않게 잠그고, 실패하면 그 종목만 잠시 쉼. → 보낸 수"""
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
def manage(bots, now, on):
    """대기 주문 정리 + 보유 만기 · 당일 청산. → 보낸 매도 수"""
    O, P, n = EX.M("ArenaOrder"), EX.M("ArenaPosition"), 0
    cfgs = {a.id: (a, cfg) for a, cfg in bots}
    if not cfgs:
        return 0
    old = []
    for o in O.query.filter(O.agent_id.in_(cfgs), O.status.in_(EX.OPEN), O.session != "auto"):      # 자동 청산 매도는 다 팔릴 때까지 둠
        a, cfg = cfgs[o.agent_id]
        limit = SELL_WAIT if o.side == "SELL" else BUY_WAIT if on and a.is_enabled is not False and not _too_late(cfg, o.market, now) else 0
        if now - EX._epoch(o.created_at) >= limit:
            old.append((a, o.id))
    for a, i in old:
        try:
            EX.cancel_order(a, i, now=now)
        except EX.ArenaError:                                           # 그새 체결됨
            EX._db().session.rollback()
    due = []
    for p in P.query.filter(P.agent_id.in_(cfgs), P.qty > 0).order_by(P.opened_at, P.id):
        a, cfg = cfgs[p.agent_id]
        why = _due(cfg, p.market, EX._epoch(p.opened_at), now)
        if why and now >= _WAIT.get((a.id, p.ticker), (0,))[0]:
            due.append((a, cfg, p.id, p.ticker, why))
    px = _prices(sorted({d[3] for d in due})) if due else {}
    end = time.monotonic() + SEND_SEC
    for a, cfg, pid, t, why in due:
        if n >= MAX_SEND or time.monotonic() >= end:
            break
        q = px.get(t)
        q = dec(q[0]) if q and q[1] and now - q[1] <= FRESH else None
        n += _try(lambda b: _sell(b, cfg, P.query.filter_by(id=pid, agent_id=b.id).first(), why, q, now), a, cfg, t, now, False)
    return n


def _quiet(live, keep, now):
    """볼 장이 없고 일봉도 다 받았으면 10분에 한 번만. 개장 5분 전부터는 첫 체결을 놓치지 않게 계속 봄"""
    for a, cfg in live:
        m = cfg["market"]
        w = _window(m, LR._today(m, now))
        if session(m, now) in cfg["sessions"] or w and 0 <= w[0] - now <= 300 or not 0 <= now - _SNAP.get(a.id, {"at": 0})["at"] < RETRY:
            return False
    return all(t in _DAY and _DAY[t]["key"] in (None, _done_day(EX.market_of(t), now)) for t in keep)


def watch(bots, now, on, left):
    """켜진 봇의 후보를 보고 조건이 맞으면 매수. → 보낸 매수 수"""
    live = [(a, cfg) for a, cfg in bots if a.is_enabled is not False]
    for i in set(_SNAP) - {a.id for a, _ in live}:
        _SNAP.pop(i, None)
    lists = {a.id: candidates(cfg, now) for a, cfg in live}
    keep = share_out([lists[a.id] for a, _ in live])
    if not live:
        return 0
    if _quiet(live, keep, now):
        return 0
    px = _prices(list(keep)) if keep else {}
    for t, (p, ts) in px.items():
        _observe(t, p, ts, now)
    _load_daily(sorted(keep, key=lambda t: session(EX.market_of(t), now) is None), now)      # 지금 거래 중인 시장부터
    want = {}
    for a, cfg in live:
        if session(cfg["market"], now) == "regular" and "regular" in cfg["sessions"]:
            for i, t in enumerate(lists[a.id]):
                if t in keep and t in px and (k := _need_minutes(cfg, t, i, px[t][0], now)) is not None:
                    want[t] = min(k, want.get(t, 1))
    yielded, ws = _load_minutes([(k, t) for t, k in want.items()], now), _tiers(list(keep), now)
    n, end = 0, time.monotonic() + SEND_SEC
    P, O = EX.M("ArenaPosition"), EX.M("ArenaOrder")
    turn = int(now // CYCLE) % len(live)
    for a, cfg in live[turn:] + live[:turn]:                            # 늘 같은 봇이 먼저 사지 않게
        aid, m, slots, items = a.id, cfg["market"], cfg["entry"]["max_slots"], []
        held = {t for (t,) in P.query.filter_by(agent_id=aid).with_entities(P.ticker)}
        wait = {t for (t,) in O.query.filter(O.agent_id == aid, O.status.in_(EX.OPEN), O.side == "BUY").with_entities(O.ticker)}
        s = session(m, now)
        gate = "신규 매수 꺼짐" if not on else "당일 청산 시간" if _too_late(cfg, m, now) else None
        for i, t in enumerate(lists[aid]):
            if t not in keep:
                continue
            p, ts = px.get(t, (None, None))
            z, go = _check(cfg, t, i, p, ts, now, yielded)
            z["tier"] = "ws" if t in ws else "poll20s"
            items.append(z)
            hold = _WAIT.get((aid, t), (0, ""))
            if t in held or t in wait:
                z["reason"] = "보유 중" if t in held else "주문 대기 중"
            elif not go:
                continue
            elif gate or len(held | wait) >= slots or now < hold[0]:
                z["reason"] = f"조건 충족 · {gate or (hold[1] if now < hold[0] else '빈 자리 없음')}"
            elif n >= left or time.monotonic() >= end:
                z["reason"] = "조건 충족 · 다음 차례에 주문"
            else:
                sent = _try(lambda b: _buy(b, cfg, z, now), a, cfg, t, now, True)
                n += sent
                if now < _WAIT.get((aid, t), (0,))[0]:
                    z["reason"] = f"조건 충족 · {_WAIT[aid, t][1]}"
                elif sent:
                    wait.add(t)
                    z["reason"] = "주문함"
        _SNAP[aid] = {"at": now, "session": s or "closed", "items": items, "dropped": sum(t not in keep for t in lists[aid])}
    return n


def snapshot(agent_id):
    """화면용 감시 상태(메모리). 아직 한 번도 안 돌았으면 빈 목록"""
    return _SNAP.get(agent_id) or {"at": None, "session": None, "items": [], "dropped": 0}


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


def tick(now=None):
    """→ 이번에 보낸 주문 수"""
    if "State" not in D:
        return 0
    now = EX._now() if now is None else now
    if 0 <= now - _MEM["last"] < CYCLE:
        return 0
    _MEM["last"] = now
    s, n = D["db"].session, 0
    try:
        bots = _bots()
        if not bots:
            _SNAP.clear()
            return 0
        on = enabled()
        n = manage(bots, now, on)
        n += watch(bots, now, on, MAX_SEND - n)
        _clean(now)
    except Exception as e:
        s.rollback()
        log.warning("[RUNNER] %s: %s", type(e).__name__, e)
    return n
