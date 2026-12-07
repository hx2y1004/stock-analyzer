"""⚡ 장중 단타 봇 (intraday_scalp) — 순수 정량 · LLM 호출 0 · 유료 API 0 · 당일 청산.

- 새 스레드 없음: bot_engine 스케줄러 루프가 시장별 1분 슬롯마다 run_tick(market) 을 부른다 (예외는 루프에서 격리).
  5분 슬롯이 바뀌면 shortlist(상위 15) 를 다시 만들고, 매 1분은 보유 + 감시 종목을 토스 묶음 시세 1번으로 본다.
- 진입 5트랙: EXT_CATALYST · EXT_REVERSION (프리 · 야간, 0.5배) / REG_SURGE_ORB · REG_VWAP_SURGE (정규장, 1.0배) / AFT_CONT (애프터, 0.5배)
- 청산(1분): 고정 손절 · 목표 · +1.3% 이후 본전 보호(진입가 +0.2%) + 고점 대비 -0.7% 트레일링 · 시간 손절 · 마감 청산(오버나잇 없음)
- 계좌: 최대 4종목 · 기본 비중 18%(시간외 9%) · 종목 60분 쿨다운 · 정규장 20회 + 시간외 10회 (시장별 최대 30회) · 일일 손익 -2.5% 이하면 그날 신규 중단
- DB 마이그레이션 없음: 단타 메타는 ai_signals.evidence_json. 상태는 기존 FINAL 값 + EOD_CLOSE(9자 — status 컬럼 16자 안).
  시간 손절은 status TIME_STOP · evidence exit_reason 'TIME_STOP_INTRADAY' (컬럼 길이 때문에 상태값으로 쓰지 않음).
"""
from __future__ import annotations

import json
import threading
import time
from datetime import date, datetime, timedelta, timezone

import bots.intraday_bars as IB

KEY = "intraday_scalp"
SOURCE = "scalp"

TRACK_LABEL = {"REG_SURGE_ORB": "ORB+수급", "REG_VWAP_SURGE": "VWAP 반등", "EXT_CATALYST": "재료 선취매",
               "EXT_REVERSION": "시간외 반등", "AFT_CONT": "애프터 지속"}
EXT_TRACKS = ("EXT_CATALYST", "EXT_REVERSION", "AFT_CONT")

# 청산 (%)
STOP = {"regular": 1.4, "extended": 1.2}
TARGET = {"regular": 3.0, "extended": 2.2, "reversion": 2.0}
BE_TRIGGER, BE_LOCK, TRAIL_PCT = 1.3, 0.2, 0.7
TIME_LIMIT = {"regular": 60, "extended": 45}
TIME_BAND = (-0.5, 0.8)
# 계좌 한도
MAX_POSITIONS, KILL_PCT, COOLDOWN_MIN = 4, -2.5, 60
# 하루 진입 한도 (시장별 · 세션별 독립): 정규장 20 + 시간외 10 = 합계 30
REG_MAX_TRADES, EXT_MAX_TRADES = 20, 10
MAX_TRADES = REG_MAX_TRADES + EXT_MAX_TRADES
BASE_WEIGHT = 0.18
SIZE = {"regular": 1.0, "extended": 0.5}
ENTRY_STOP_BEFORE_EOD = 15            # 마감 청산 15분 전부터 신규 없음
# 비용 (왕복 %) — 매수 · 매도 각 절반
FEE_RT = {"KR": 0.30, "US": 0.20}
EXT_SLIP = 0.05

_LOCK = threading.Lock()
_STATE = {}                          # market → {slot, session, day, items, built_at, last_tick, kill, note}


def _be():
    import bots.bot_engine as be
    return be


def _now(market, now=None):
    return IB.local(market, now)


# ── 순수 판정 ────────────────────────────────────────────────────────────────
def fee_side_pct(market, stype):
    """매수 · 매도 각 수수료 % (왕복 비용의 절반, 시간외 진입은 슬리피지 0.05%p 추가)."""
    rt = FEE_RT.get(market, 0.2) + (EXT_SLIP if stype == "extended" else 0)
    return round(rt / 2, 4)


def plan(track, price, stype):
    """→ (stop, target)."""
    tgt = TARGET["reversion"] if track == "EXT_REVERSION" else TARGET[stype]
    return round(price * (1 - STOP[stype] / 100), 4), round(price * (1 + tgt / 100), 4)


def tick_guard(ext):
    """시간외 틱 가드: 직전 1분 대비 ±2.5% 이상 급변 · 거래량 0 이면 진입 안 함 → (ok, 사유)."""
    if not ext:
        return False, "틱 없음"
    if ext.get("jump_pct") is not None and ext["jump_pct"] >= IB.JUMP_PCT:
        return False, f"직전 1분 대비 {ext['jump_pct']}% 급변"
    if ext.get("zero_volume"):
        return False, "거래량 0"
    return True, None


def pick_track(c, session, ind=None, ext=None, mins_open=None, mins_close=None):
    """후보 c({change_pct, prev_close, reg_close, reg_chg, catalyst, lead_rank, negative, kind}) + 지표 → (트랙 | None, 사유).
    ind: 정규장 분봉 지표(intraday_bars.regular_indicators), ext: 시간외 틱 지표(ext_indicators)."""
    if session in ("premarket", "overnight"):
        ok, why = tick_guard(ext)
        if not ok:
            return None, why
        px = ext["last"]
        chg = (px / c["prev_close"] - 1) * 100 if c.get("prev_close") else c.get("change_pct")
        if chg is None:
            return None, "기준가 없음"
        if 1.5 <= chg <= 5.5:
            if not (c.get("catalyst") or c.get("lead_rank")):
                return None, "재료 · 강세 테마 아님"
            if ext.get("hi15") is None or px <= ext["hi15"]:
                return None, "15분 고점 미돌파"
            if not ext.get("up2"):
                return None, "2틱 유지 전"
            return "EXT_CATALYST", None
        if -5.5 <= chg <= -2.5:
            if c.get("negative"):
                return None, "악재"
            if not ext.get("low_held") or (ext.get("rebound_pct") or 0) < 0.5:
                return None, "15분 저점 지지 · +0.5% 반등 전"
            return "EXT_REVERSION", None
        return None, f"등락 {chg:+.1f}% 범위 밖"
    if session == "afterhours":
        ok, why = tick_guard(ext)
        if not ok:
            return None, why
        rc, rchg = c.get("reg_close"), c.get("reg_chg")
        if not rc or rchg is None or rchg < 3:
            return None, "정규장 +3% 미만"
        hi = (ind or {}).get("day_high")
        if hi and rc < hi * 0.98:
            return None, "고가권 마감 아님"
        over = (ext["last"] / rc - 1) * 100
        if not (1.0 <= over <= 3.5):
            return None, f"종가 대비 {over:+.1f}%"
        if not ext.get("up2"):
            return None, "2틱 유지 전"
        return "AFT_CONT", None
    if session != "regular" or not ind:
        return None, "분봉 지표 없음"
    px = c.get("price") or ind.get("last")
    pc = c.get("prev_close")
    if not px or not pc:
        return None, "기준가 없음"
    chg = (px / pc - 1) * 100
    vwap, rvol = ind.get("vwap"), ind.get("rvol5")
    # ① 개장 20~90분: ORB(또는 프리마켓) 고점 돌파 + 5분 RVOL 2.5↑ + VWAP 위 + 당일 +2~+9%
    if mins_open is not None and 20 <= mins_open <= 90 and ind.get("orb_high"):
        lvl = max(ind["orb_high"], ind.get("pre_high") or 0)
        if px > lvl and (rvol or 0) >= 2.5 and vwap and px > vwap and 2 <= chg <= 9:
            return "REG_SURGE_ORB", None
    # ② 개장 30분 ~ 마감 60분 전: +3%↑ 주도주가 VWAP +0.8% 안까지 눌린 뒤 5분 양봉 반등 + RVOL 1.8↑
    if mins_open is not None and mins_open >= 30 and (mins_close is None or mins_close >= 60) and vwap:
        hi_chg = (ind["day_high"] / pc - 1) * 100 if ind.get("day_high") else None
        lows = [x for x in (ind.get("prev5_low"), ind.get("last5_low")) if x]
        touched = any(vwap * 0.995 <= lo <= vwap * 1.008 for lo in lows)
        if (hi_chg or 0) >= 3 and chg > 0 and touched and ind.get("last5_bull") and px > vwap and (rvol or 0) >= 1.8:
            return "REG_VWAP_SURGE", None
    if mins_open is not None and mins_open < 20:
        return None, "ORB 형성 중(개장 20분)"
    return None, "돌파 · 반등 조건 대기"


def nearest_track(c, session):
    """감시 레이더 표시용: 지금 세션 · 후보 종류로 가장 가까운 트랙."""
    if session in ("premarket", "overnight"):
        return "EXT_REVERSION" if c.get("kind") == "reversion" else "EXT_CATALYST"
    if session == "afterhours":
        return "AFT_CONT"
    if session == "regular":
        m = c.get("mins_open")
        return "REG_SURGE_ORB" if (m is None or m <= 90) else "REG_VWAP_SURGE"
    return None


REVERSION_LABEL = "과매도 회귀"


def watch_label(c, session, track):
    """감시 레이더 표시 라벨: 정규장 과매도 회귀 후보는 'VWAP 반등' 대신 '과매도 회귀' (트랙 키 · 매매 판정은 그대로)."""
    if session == "regular" and c.get("kind") == "reversion":
        return REVERSION_LABEL
    return TRACK_LABEL.get(track)


def _pct(a, b):
    return (a / b - 1) * 100 if a and b else None


def proximity(c, session, px=None, ext=None):
    """감시 레이더 문구: 현재가가 진입 기준선에서 얼마나 떨어졌는지 (표시 전용 · 매매 판정 무관).
    정규장 → 'ORB 고가 -0.3%'(개장 90분 안 · 돌파형) 또는 'VWAP +0.4% · 5m 2.0x', 시간외 → '15분 고가 -0.2%' /
    '15분 저가 +0.6%'(반등형), 애프터 → '정규 종가 +1.2%'. 계산할 값이 없으면 None."""
    ind = c.get("ind") or {}
    if session == "regular":
        px = px or ind.get("last")
        mo = c.get("mins_open")
        if mo is not None and mo < 20:
            return "ORB 형성 중(개장 20분)"
        rv = ind.get("rvol5")
        tail = f" · 5m {rv:.1f}x" if rv else ""
        orb = ind.get("orb_high")
        if c.get("kind") != "reversion" and orb and (mo is None or mo <= 90):
            lvl = max(orb, ind.get("pre_high") or 0)
            d = _pct(px, lvl)
            if d is not None:
                return f"ORB 고가 {d:+.1f}%{tail}"
        d = _pct(px, ind.get("vwap"))
        return f"VWAP {d:+.1f}%{tail}" if d is not None else None
    ext = ext or {}
    px = px or ext.get("last")
    if session == "afterhours":
        d = _pct(px, c.get("reg_close"))
        if d is not None:
            return f"정규 종가 {d:+.1f}%"
    if session in ("premarket", "overnight", "afterhours"):
        if c.get("kind") == "reversion":
            d = _pct(px, ext.get("lo15"))
            if d is not None:
                return f"15분 저가 {d:+.1f}%"
        d = _pct(px, ext.get("hi15"))
        if d is not None:
            return f"15분 고가 {d:+.1f}%"
    return None


def exit_decision(pos, price, now_ts, eod=False):
    """pos: {entry, peak, stype, track, entered_ts, trailing_active, be_active} (갱신됨).
    → (status | None, exit_reason | None). 순서: 손절(본전 · 트레일링 포함) → 목표 → 마감 청산 → 시간 손절."""
    entry = pos["entry"]
    pos["peak"] = max(pos.get("peak") or entry, price)
    st = pos["stype"]
    gain = (price / entry - 1) * 100
    peak_gain = (pos["peak"] / entry - 1) * 100
    pos["peak_pct"] = round(peak_gain, 2)
    pos["be_active"], pos["trailing_active"] = bool(pos.get("be_active")), bool(pos.get("trailing_active"))
    if peak_gain >= BE_TRIGGER - 1e-9:
        pos["be_active"] = pos["trailing_active"] = True
    fixed = entry * (1 - STOP[st] / 100)
    stop = fixed
    if pos.get("be_active"):
        be_px, tr_px = entry * (1 + BE_LOCK / 100), pos["peak"] * (1 - TRAIL_PCT / 100)
        stop = max(fixed, be_px, tr_px)
        pos["stop"] = round(stop, 4)
    if price <= stop:
        if stop == fixed:
            return "STOP_LOSS", "STOP_LOSS"
        return "TRAILING_STOP", ("BREAKEVEN" if stop == entry * (1 + BE_LOCK / 100) else "TRAILING")
    tgt = TARGET["reversion"] if pos.get("track") == "EXT_REVERSION" else TARGET[st]
    if gain >= tgt:
        return "TARGET_HIT", "TARGET_HIT"
    if eod:
        return "EOD_CLOSE", "EOD_CLOSE"
    held = (now_ts - pos["entered_ts"]) / 60
    if held >= TIME_LIMIT[st] and TIME_BAND[0] <= gain <= TIME_BAND[1]:
        return "TIME_STOP", "TIME_STOP_INTRADAY"
    return None, None


def daily_pnl(trades):
    """trades: [{pnl_pct, weight}] (청산 · 평가 포함) → 계좌 대비 일일 손익 %."""
    return round(sum((t.get("pnl_pct") or 0) * (t.get("weight") or 0) for t in trades), 3)


def trade_cap(session_type):
    """세션 종류별 하루 진입 한도 (정규장 20 · 시간외 10, 서로 독립)."""
    return REG_MAX_TRADES if session_type == "regular" else EXT_MAX_TRADES


def entry_gate(open_n, trades_today, day_pnl, kill_latched=False, session_type="regular"):
    """계좌 한도 → (ok, 사유). trades_today 는 그 세션 종류(정규장 / 시간외)의 오늘 진입 수."""
    if kill_latched or day_pnl <= KILL_PCT:
        return False, f"일일 손익 {day_pnl:+.2f}% — 킬 스위치({KILL_PCT}%)"
    cap = trade_cap(session_type)
    if trades_today >= cap:
        return False, f"{'정규장' if session_type == 'regular' else '시간외'} 하루 {cap}회 도달"
    if open_n >= MAX_POSITIONS:
        return False, f"최대 보유 {MAX_POSITIONS}종목"
    return True, None


# ── 신호 · evidence ────────────────────────────────────────────────────────────
def _ev(sig):
    try:
        return json.loads(sig.evidence_json or "{}") or {}
    except (ValueError, TypeError):
        return {}


def is_scalp(sig):
    return getattr(sig, "strategy_key", None) == KEY


def size_mult(sig):
    """bot_trader 매수 비중 배수 (정규장 1.0 · 시간외 0.5)."""
    v = _ev(sig).get("size_mult")
    try:
        v = float(v)
    except (TypeError, ValueError):
        return 1.0
    return v if 0 < v <= 1 else 1.0


def fee_rate(sig, default):
    """bot_trader 수수료율(소수): evidence fee_pct(매수 · 매도 각) 우선."""
    v = _ev(sig).get("fee_pct")
    try:
        return float(v) / 100 if v is not None else default
    except (TypeError, ValueError):
        return default


def _ts(iso):
    try:
        d = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
        return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()
    except (TypeError, ValueError):
        return None


def _day_signals(D, market, day):
    S = D["AiSignal"]
    rows = S.query.filter(S.strategy_key == KEY, S.market == market,
                          S.signal_date >= day - timedelta(days=1), S.signal_date <= day + timedelta(days=1)).all()
    return [s for s in rows if _ev(s).get("scalp_day") == day.isoformat()]


def _open_signals(D, market):
    S = D["AiSignal"]
    return S.query.filter(S.strategy_key == KEY, S.market == market, S.status == "ACTIVE").all()


def account_today(D, market, day, quotes=None):
    """→ (오늘 진입 수, 일일 손익 %, 보유 수)."""
    sigs = _day_signals(D, market, day)
    trades = []
    for s in sigs:
        ev = _ev(s)
        w = ev.get("weight") or BASE_WEIGHT
        if s.status == "ACTIVE":
            px = ((quotes or {}).get(s.ticker) or {}).get("price") or ev.get("last_px") or s.fill_price
            fee = ev.get("fee_pct") or 0.1
            pnl = _be()._fee_adj_pnl(s.fill_price, px, fee) if s.fill_price else 0
            trades.append({"pnl_pct": pnl, "weight": w})
        elif s.pnl_pct is not None:
            trades.append({"pnl_pct": s.pnl_pct, "weight": w})
    open_n = len(_open_signals(D, market))
    return len(sigs), daily_pnl(trades), open_n


def session_counts(D, market, day):
    """→ (정규장 진입 수, 시간외 진입 수). evidence session_type(없으면 session) 이 시간외면 시간외, 나머지는 정규장."""
    sigs = _day_signals(D, market, day)
    ext = 0
    for s in sigs:
        ev = _ev(s)
        if (ev.get("session_type") or IB.session_type(ev.get("session"))) == "extended":
            ext += 1
    return len(sigs) - ext, ext


def _cooldown(D, market, now_ts):
    S = D["AiSignal"]
    since = datetime.utcfromtimestamp(now_ts) - timedelta(days=1)
    out = set()
    for s in S.query.filter(S.strategy_key == KEY, S.market == market, S.created_at >= since).all():
        ev = _ev(s)
        last = max([x for x in (_ts(ev.get("entered_at")), _ts(ev.get("exited_at"))) if x] or [0])
        if s.status == "ACTIVE" or now_ts - last < COOLDOWN_MIN * 60:
            out.add(s.ticker)
    return out


# ── 실행 ─────────────────────────────────────────────────────────────────────
def _strategy(D):
    M = D["BotStrategy"]
    return M.query.filter_by(key=KEY, enabled=True).first()


def _quotes(tickers):
    if not tickers:
        return {}
    try:
        import services.toss_api as toss_api
        return toss_api.get_prices_cached(list(tickers), ttl=20)
    except Exception:
        return {}


def build_shortlist(D, market, session, now=None, quotes_fn=None, minute_fn=None):
    """5분마다: 유동성 1차 → 토스 묶음 시세 → 점수 · 슬롯 → 상위 15 (+ 정규장 · 애프터는 분봉 지표)."""
    now = _now(market, now)
    M = D.get("TrendSetup")
    floor = IB.TURNOVER_EXT_MIN[market] if session in IB.EXT_SESSIONS else IB.TURNOVER_MIN[market]
    want = []
    if M is not None:
        for t, to, px, av in M.query.filter(M.market == market).with_entities(M.ticker, M.turnover20, M.price, M.avg_volume20).all():
            v = to or ((px or 0) * (av or 0))
            if v and v >= floor:
                want.append(t)
    q = (quotes_fn or _quotes)(want)
    live = {t: (x or {}).get("price") for t, x in q.items()}
    rows = IB.gather_rows(D, market, session, now, live=live, cooldown=_cooldown(D, market, now.timestamp()))
    if session != "afterhours":
        rows = [r for r in rows if r["ticker"] in live] if live else rows
    picked = IB.rank_candidates(rows, market, session)
    mo = IB.minutes_since_open(market, now)
    for c in picked:
        c["mins_open"] = mo
        c["ind"] = None
        if session in ("regular", "afterhours"):
            c["ind"] = IB.minute_indicators(c["ticker"], market, now, fetch=minute_fn)
        c["near"] = nearest_track(c, session)
    return picked


def _new_signal(D, market, c, track, price, session, now, day):
    be = _be()
    stype = IB.session_type(session)
    stop, target = plan(track, price, stype)
    ind = c.get("ind") or {}
    ev = {"entry_source": SOURCE, "scalp_track": track, "session_type": stype, "session": session,
          "has_catalyst": bool(c.get("catalyst")), "catalyst": c.get("catalyst"), "theme": c.get("theme"),
          "lead_rank": c.get("lead_rank"), "score": c.get("score"), "score_parts": c.get("parts"),
          "change_pct": c.get("change_pct"), "rvol5": ind.get("rvol5"), "vwap": ind.get("vwap"),
          "orb_high": ind.get("orb_high"), "size_mult": SIZE[stype], "weight": round(BASE_WEIGHT * SIZE[stype], 4),
          "fee_pct": fee_side_pct(market, stype), "scalp_day": day.isoformat(),
          "entered_at": now.astimezone(timezone.utc).isoformat(), "held_minutes": 0, "trailing_active": False,
          "breakeven_active": False, "peak_pct": 0.0, "exit_reason": None, "last_px": price}
    S = D["AiSignal"]
    rr = round(((target / price - 1) / (1 - stop / price)), 2) if stop < price else None
    sig = S(strategy_key=KEY, ticker=c["ticker"], name=c.get("name"), market=market, side="BUY",
            signal_date=now.date(), price_at_signal=price, entry_price=price, target_price=target, stop_price=stop, rr=rr,
            confidence=int(round(c.get("score") or 0)), quant_score=int(round(c.get("score") or 0)),
            reason=f"[단타 · {TRACK_LABEL[track]}] {IB.SESSION_LABEL[session]} {c.get('change_pct') or 0:+.1f}%"
                   + (f" · {c['catalyst']}" if c.get("catalyst") else "") + f" · 점수 {c.get('score')}",
            evidence_json=json.dumps(ev, ensure_ascii=False), status="ACTIVE", fill_price=price,
            filled_date=now.date(), peak_price=price, holding_days=0)
    D["db"].session.add(sig)
    be.log(f"[scalp] {market} 진입 {c['ticker']} {track} @ {price}")
    return sig


def _close_signal(D, sig, status, reason, price, now):
    be = _be()
    ev = _ev(sig)
    nts = now.timestamp()
    ev.update(exit_reason=reason, exited_at=now.astimezone(timezone.utc).isoformat(), last_px=price,
              held_minutes=int(max(0, (nts - (_ts(ev.get("entered_at")) or nts)) / 60)))
    sig.evidence_json = json.dumps(ev, ensure_ascii=False)
    be._close(sig, status, price, now.date(), ev.get("fee_pct") or 0.1)
    sig.status_reason = {"TIME_STOP_INTRADAY": "시간 손절 (보합권 정체)", "EOD_CLOSE": "마감 청산 (오버나잇 없음)",
                         "BREAKEVEN": "본전 보호 청산", "TRAILING": "고점 대비 -0.7% 트레일링"}.get(reason)
    be.log(f"[scalp] {sig.market} 청산 {sig.ticker} {status}/{reason} @ {price} ({sig.pnl_pct}%)")


def manage_exits(D, market, quotes, now):
    """보유 단타 신호 1분 청산 판정. → 청산 수."""
    n = 0
    now_ts = now.timestamp()
    for sig in _open_signals(D, market):
        ev = _ev(sig)
        px = (quotes.get(sig.ticker) or {}).get("price")
        try:
            day = datetime.fromisoformat(ev.get("scalp_day")).date()
        except (TypeError, ValueError):
            day = sig.signal_date
        eod = IB.past_eod(market, day, now)
        if not px:
            if not eod:
                continue
            px = ev.get("last_px") or sig.fill_price           # 시세가 없으면 마지막 확인 가격으로 마감 청산
        pos = {"entry": sig.fill_price, "peak": sig.peak_price or sig.fill_price, "stype": ev.get("session_type") or "regular",
               "track": ev.get("scalp_track"), "entered_ts": _ts(ev.get("entered_at")) or now_ts,
               "trailing_active": ev.get("trailing_active"), "be_active": ev.get("breakeven_active")}
        status, reason = exit_decision(pos, float(px), now_ts, eod=eod)
        sig.peak_price = pos["peak"]
        ev.update(trailing_active=bool(pos.get("trailing_active")), breakeven_active=bool(pos.get("be_active")),
                  peak_pct=pos.get("peak_pct"), last_px=float(px), held_minutes=int((now_ts - pos["entered_ts"]) / 60))
        if pos.get("stop"):
            ev["protect_stop"] = pos["stop"]
        sig.evidence_json = json.dumps(ev, ensure_ascii=False)
        if status:
            _close_signal(D, sig, status, reason, float(px), now)
            n += 1
    return n


def run_tick(market, now=None, D=None, quotes_fn=None, minute_fn=None):
    """1분 슬롯 진입점 (스케줄러). 예외는 호출하는 쪽(bot_engine 루프)에서도 한 번 더 격리한다."""
    D = D or _be().D
    if not _LOCK.acquire(blocking=False):
        return {"skipped": "busy"}
    try:
        return _run_tick(D, market, _now(market, now), quotes_fn, minute_fn)
    finally:
        _LOCK.release()


def _run_tick(D, market, now, quotes_fn, minute_fn):
    st = _strategy(D)
    S = _STATE.setdefault(market, {})
    session = IB.session_of(market, now)
    day = IB.scalp_day(market, now)
    S.update(session=session, day=day.isoformat(), last_tick=now.isoformat())
    if st is None:
        S["note"] = "봇 비활성"
        return {"session": session, "disabled": True}
    open_sigs = _open_signals(D, market)
    if session == "closed" and not open_sigs:
        S["items"] = []
        return {"session": session}
    # 5분 슬롯: shortlist 갱신
    slot = (day, now.hour, now.minute // 5, session)
    if session != "closed" and S.get("slot") != slot:
        S["slot"] = slot
        try:
            S["items"] = build_shortlist(D, market, session, now, quotes_fn=quotes_fn, minute_fn=minute_fn)
            S["built_at"] = now.isoformat()
        except Exception as e:
            D["db"].session.rollback()
            S["items"], S["note"] = [], f"후보 갱신 실패: {type(e).__name__}"
            _be().log(f"[scalp] {market} shortlist 실패: {e}")
    items = (S.get("items") or []) if session != "closed" else []
    tickers = list(dict.fromkeys([s.ticker for s in open_sigs] + [c["ticker"] for c in items]))
    quotes = (quotes_fn or _quotes)(tickers)
    for t, x in quotes.items():
        IB.push_tick(market, t, (x or {}).get("price"), (x or {}).get("volume"), ts=now.timestamp())
    out = {"session": session, "exits": manage_exits(D, market, quotes, now), "entries": 0, "rejects": {}}
    D["db"].session.commit()
    # 신규 진입
    if session != "closed" and now < IB.eod_at(market, day) - timedelta(minutes=ENTRY_STOP_BEFORE_EOD):
        trades_n, dpnl, open_n = account_today(D, market, day, quotes)
        stype = IB.session_type(session)
        reg_n, ext_n = session_counts(D, market, day)
        sess_n = reg_n if stype == "regular" else ext_n
        if dpnl <= KILL_PCT:
            S["kill"] = day.isoformat()
        killed = S.get("kill") == day.isoformat()
        held = {s.ticker for s in _open_signals(D, market)}
        cool = _cooldown(D, market, now.timestamp())
        mo, mc = IB.minutes_since_open(market, now), IB.minutes_to_close(market, now)
        for c in items:
            ok, why = entry_gate(open_n, sess_n, dpnl, killed, stype)
            if not ok:
                out["rejects"][c["ticker"]] = why
                break
            if c["ticker"] in held or c["ticker"] in cool:
                continue
            px = (quotes.get(c["ticker"]) or {}).get("price")
            if not px:
                continue
            c2 = {**c, "price": px}
            ext = IB.ext_indicators(IB.ticks(market, c["ticker"])) if session in IB.EXT_SESSIONS else None
            track, why = pick_track(c2, session, c.get("ind"), ext, mo, mc)
            c["why"] = why
            if not track:
                out["rejects"][c["ticker"]] = why
                continue
            _new_signal(D, market, c, track, float(px), session, now, day)
            D["db"].session.commit()
            trades_n, sess_n, open_n = trades_n + 1, sess_n + 1, open_n + 1
            out["entries"] += 1
        S["trades_today"], S["daily_pnl"], S["kill_active"] = trades_n, dpnl, killed
    if out["exits"] or out["entries"]:
        try:
            import bots.bot_trader as bot_trader
            bot_trader.sync()
        except Exception as e:
            D["db"].session.rollback()
            _be().log(f"[scalp] {market} 계좌 동기화 실패: {e}")
    S["last_result"] = {k: v for k, v in out.items() if k != "rejects"}
    return out


# ── API 상태 ─────────────────────────────────────────────────────────────────
def primary_market(now=None):
    """상태 바에 보일 시장: 세션이 열린 쪽(한국 우선) → 없으면 한국."""
    for m in ("KR", "US"):
        if IB.session_of(m, None if now is None else now) != "closed":
            return m
    return "KR"


def _stats(rows, keyf):
    out = {}
    for s in rows:
        k = keyf(s)
        if k is None:
            continue
        b = out.setdefault(k, {"count": 0, "wins": 0, "cum": 1.0})
        b["count"] += 1
        b["wins"] += 1 if (s.pnl_pct or 0) > 0 else 0
        b["cum"] *= 1 + (s.pnl_pct or 0) / 100
    return {k: {"count": v["count"], "win_rate": round(v["wins"] / v["count"] * 100, 1) if v["count"] else None,
                "cum_return_pct": round((v["cum"] - 1) * 100, 2)} for k, v in out.items()}


def _watchlist(market, session, S):
    watch = []
    for c in (S.get("items") or [])[:IB.SHORTLIST_N]:
        ind = c.get("ind") or {}
        tr = c.get("near")
        tk = IB.ticks(market, c["ticker"])
        px = tk[-1][1] if tk else None
        ext = IB.ext_indicators(tk) if session in IB.EXT_SESSIONS else None
        try:
            near_txt = proximity(c, session, px, ext)
        except Exception:
            near_txt = None
        watch.append({"ticker": c["ticker"], "name": c.get("name"), "change_pct": c.get("change_pct"), "score": c.get("score"),
                      "kind": c.get("kind"), "track": tr, "track_label": watch_label(c, session, tr), "rvol5": ind.get("rvol5"),
                      "vol_ratio": c.get("vol_ratio"), "catalyst": c.get("catalyst"), "theme": c.get("theme"),
                      "near": near_txt, "why": near_txt or c.get("why")})
    return watch


def market_daily(D, market, now=None):
    """시장 하나의 오늘(단타 하루 기준) 손익 · 한도 요약 (DB 신호 2회 조회 + 메모리, 외부 호출 0).
    market_status 와 /api/ai-bots/overview 의 scalp_status 가 같은 값을 쓴다."""
    n = _now(market, now)
    session = IB.session_of(market, n)
    day = IB.scalp_day(market, n)
    S = _STATE.get(market) or {}
    trades_n, dpnl, open_n = account_today(D, market, day)
    reg_n, ext_n = session_counts(D, market, day)
    return {
        "market": market, "day": day.isoformat(), "session": session, "session_label": IB.SESSION_LABEL.get(session, session),
        "trades_today": trades_n, "max_trades": MAX_TRADES,
        "reg_trades_today": reg_n, "reg_max_trades": REG_MAX_TRADES, "ext_trades_today": ext_n, "ext_max_trades": EXT_MAX_TRADES,
        "open_positions": open_n, "max_positions": MAX_POSITIONS,
        "daily_pnl_pct": dpnl, "kill_switch_pct": KILL_PCT,
        "kill_switch_active": bool(dpnl <= KILL_PCT or S.get("kill") == day.isoformat()),
    }


def market_status(D, market, now=None):
    """시장 하나의 실시간 상태 (DB + 메모리만, 외부 호출 0). 세션이 닫혀 있으면 감시 목록은 비운다."""
    base = market_daily(D, market, now)
    session, day = base.pop("session"), date.fromisoformat(base.pop("day"))
    S = _STATE.get(market) or {}
    eod = IB.eod_at(market, day)
    return {
        "market": market, "session": session, "session_label": base.pop("session_label"),
        "session_type": IB.session_type(session), **{k: v for k, v in base.items() if k != "market"},
        "eod_time_kst": eod.astimezone(IB.KST).strftime("%H:%M"), "eod_time_local": eod.strftime("%H:%M"),
        "watchlist": _watchlist(market, session, S) if session != "closed" else [],
        "watch_built_at": S.get("built_at"), "last_tick": S.get("last_tick"),
    }


def daily_summary(D=None, now=None):
    """/api/ai-bots/overview 용 가벼운 scalp_status: 시장별 일일 손익 · 한도만 (감시 목록 · 통계 없음).
    최상위 = 대표 시장(status 와 같은 규칙), `markets` = {KR, US}. 한 시장이 실패해도 나머지는 살린다."""
    D = D or _be().D
    mk = {}
    for m in ("KR", "US"):
        try:
            mk[m] = market_daily(D, m, now)
        except Exception as e:
            D["db"].session.rollback()
            _be().log(f"[scalp] {m} daily_summary 실패: {e}")
    if not mk:
        return None
    top = mk.get(primary_market(now)) or next(iter(mk.values()))
    return {**top, "markets": mk}


def status(D=None, now=None):
    """/api/ai-bots/intraday_scalp 의 scalp_status (DB + 메모리만, 외부 호출 0).
    최상위 = 대표 시장(세션이 열린 쪽, 한국 우선) — 하위 호환. `markets` = {KR, US} 각각의 상태(화면 토글용)."""
    D = D or _be().D
    be = _be()
    market = primary_market(now)
    mk = {}
    for m in ("KR", "US"):
        try:
            mk[m] = market_status(D, m, now)
        except Exception as e:
            D["db"].session.rollback()
            _be().log(f"[scalp] {m} status 실패: {e}")
            mk[m] = None
    top = mk.get(market) or market_status(D, market, now)
    Sig = D["AiSignal"]
    closed = Sig.query.filter(Sig.strategy_key == KEY, Sig.status.in_(list(be.FINAL_STATUSES))).all()
    ses = _stats(closed, lambda s: IB.stat_group(_ev(s).get("session")))
    cat = _stats(closed, lambda s: "with" if _ev(s).get("has_catalyst") else "without")
    blank = {"count": 0, "win_rate": None, "cum_return_pct": None}
    return {
        **top, "tick_seconds": 60,
        "session_stats": {k: ses.get(k, blank) for k in ("regular", "pre_overnight", "afterhours")},
        "catalyst_stats": {k: cat.get(k, blank) for k in ("with", "without")},
        "markets": {m: v for m, v in mk.items() if v is not None},
    }


def position_meta(sig, now_ts=None):
    """보유 포지션 화면용: 트랙 배지 · 경과/제한 분 · 보호 배지."""
    ev = _ev(sig)
    now_ts = now_ts or time.time()
    st = ev.get("session_type") or "regular"
    ent = _ts(ev.get("entered_at"))
    return {"track": ev.get("scalp_track"), "track_label": TRACK_LABEL.get(ev.get("scalp_track")), "session_type": st,
            "held_minutes": int((now_ts - ent) / 60) if ent else ev.get("held_minutes"), "limit_minutes": TIME_LIMIT.get(st, 60),
            "trailing_active": bool(ev.get("trailing_active")), "breakeven_active": bool(ev.get("breakeven_active")),
            "peak_pct": ev.get("peak_pct"), "has_catalyst": bool(ev.get("has_catalyst")), "exit_reason": ev.get("exit_reason")}
