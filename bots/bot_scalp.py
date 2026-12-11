"""⚡ 초단기 모멘텀 봇 (intraday_scalp, v2 A5+A1) — 순수 정량 · LLM 호출 0 · 유료 API 0 · 오버나잇 허용.

- 새 스레드 없음: bot_engine 스케줄러 루프가 시장별 1분 슬롯마다 run_tick(market) 을 부른다 (예외는 루프에서 격리).
  정규장에서만 동작한다: 5분 슬롯이 바뀌면 shortlist(상위 15)와 분봉 지표를 다시 만들고, 매 1분은 보유 + 감시 종목을
  토스 묶음 시세 1번으로 본다. 프리 · 야간 · 애프터 시간외 진입은 없다 (v1 5트랙 제거).
- 진입 2트랙 (정규장):
  A1_GAP_ORB      개장 15분 뒤 ~ 오후 전(mins_open 15~180) · 시가 갭 +3%↑(전일 종가 대비) · 현재가 > 개장 15분 고가(orb15_high)
  A5_HOD_REBREAK  오후(mins_open ≥ 180) · 현재가 > 일봉 20일선 · 현재가 > 당일 고점(hod_prev, 최근 5분 봉 제외 ·
                  그 고점이 HOD_MIN_AGE 분 이상 지난 것 = 쉬었다가 다시 뚫는 재돌파)
- 청산(정규장 1분): 초기 손절 -STOP_PCT% → 고점 +TRAIL_TRIGGER% 도달 뒤 고점 대비 -TRAIL_PCT% 트레일링 →
  보유 MAX_HOLD_DAYS 거래일째 장 마감 HOLD_EXIT_BEFORE_CLOSE 분 전 청산(TIME_STOP · MAX_HOLD_5D). 시간 손절 · 당일 마감 청산 없음.
- sa-v222 한국 전용 2-Stage AI 오버나잇 가드 (파일 끝 섹션): 15:10 장 마감 심사(-1% 이하 손실 컷 · AI HOLD/REDUCE_50/EXIT_EOD) ·
  08:45 장전 갭 정책(EXIT_NOW/WAIT_5M) → 09:00~09:05 개장 갭 실행(서킷브레이커 -12%). AI 는 bot_engine.D["ai_json"] 하루 최대 2회.
- 계좌: 시장별 4종목 × 12.5% 슬롯 (한국 50% · 미국 50% = 최대 8종목 100%, sa-v195), size_mult 1.0, 같은 종목 60분 쿨다운.
  계좌에서 못 산(현금 부족 · 1주 미만 · 리스크 가드 · 킬 스위치) 신규 신호는 sync 직후 CANCELLED(cancel_reason unfilled) — 슬롯을 차지하지 않는다.
  킬 스위치 = 다른 봇과 같은 누적 MDD -15% (bot_trader.check_killswitch · ai_cache bot_killswitch:intraday_scalp).
- DB 마이그레이션 없음: 메타는 ai_signals.evidence_json. 최대 보유 만료는 status TIME_STOP · evidence exit_reason 'MAX_HOLD_5D'.
- v2 전환 1회 리셋 reset_v2(): 이 봇 신호 · 포지션 · 거래 내역 · 자산 스냅샷 정리 → 현금 1억, 킬 스위치 해제, 전략 params 교체.
  ai_cache `bot_v2_reset_intraday_scalp` 표시를 같은 트랜잭션에 넣어 재시작해도 다시 지우지 않는다.
"""
from __future__ import annotations

import json
import threading
import time
from datetime import date, datetime, timedelta, timezone

import bots.intraday_bars as IB
import market.market_hours as market_hours

KEY = "intraday_scalp"
NAME = "초단기 모멘텀"
SOURCE = "scalp"

TRACKS = ("A1_GAP_ORB", "A5_HOD_REBREAK")
TRACK_LABEL = {"A1_GAP_ORB": "A1 15m ORB", "A5_HOD_REBREAK": "A5 HOD 재돌파"}

# 진입
A1_GAP_MIN = 3.0             # 시가 갭 % (전일 종가 대비)
A1_FROM_MIN = 15             # 개장 15분 ORB 형성 뒤부터
AFTERNOON_MIN = 180          # 개장 180분 뒤 = 오후 (한국 12:00 · 미국 12:30 ET) — A1 은 이 전까지, A5 는 이 뒤부터
HOD_MIN_AGE = 30             # A5: 당일 고점이 만들어진 뒤 최소 30분 쉬었다가 다시 뚫어야 '재돌파'
# 청산 (%)
STOP_PCT = 3.0               # 초기 손절 (진입가 대비)
TRAIL_TRIGGER = 3.0          # 고점 수익이 이만큼 되면 트레일링 시작
TRAIL_PCT = 3.0              # 고점 대비 하락 폭
MAX_HOLD_DAYS = 5            # 진입일 포함 5거래일째 마감 전 청산
HOLD_EXIT_BEFORE_CLOSE = 10  # 만료일 정규장 마감 10분 전부터 청산
# 계좌
MAX_POSITIONS, BASE_WEIGHT, COOLDOWN_MIN = 4, 0.125, 60   # 시장별 4슬롯 × 12.5% (두 시장 합계 8종목 · 100%)
KILL_PCT = -15.0             # 표시용 — 실제 판정은 bot_risk.kill_threshold(params) (다른 봇과 같은 누적 MDD)
# 비용 (왕복 %) — 매수 · 매도 각 절반
FEE_RT = {"KR": 0.30, "US": 0.20}

RESET_FLAG = "bot_v2_reset_intraday_scalp"
SLOT125_FLAG = "bot_v2_scalp_slot125_fix"
REBAL_FLAG = "bot_v2_scalp_rebalance_half_125"
REBAL_MIN_SHARE = 0.18       # 시작 자본 대비 이 비중 이상(구 25% 슬롯)인 열린 포지션만 절반 매도
REBAL_MEMO = "비중 리밸런싱 (25%→12.5%)"

_LOCK = threading.Lock()
_STATE = {}                          # market → {slot, session, day, items, built_at, last_tick, note}


def _be():
    import bots.bot_engine as be
    return be


def _now(market, now=None):
    return IB.local(market, now)


# ── 순수 판정 ────────────────────────────────────────────────────────────────
def fee_side_pct(market, stype="regular"):
    """매수 · 매도 각 수수료 % (왕복 비용의 절반)."""
    return round(FEE_RT.get(market, 0.2) / 2, 4)


def plan(track, price, stype="regular"):
    """→ (stop, target). 목표가 없음(트레일링) → target 은 트레일링 시작가(표시용)."""
    return round(price * (1 - STOP_PCT / 100), 4), round(price * (1 + TRAIL_TRIGGER / 100), 4)


def gap_pct(ind, prev_close):
    o = (ind or {}).get("open_px")
    return round((o / prev_close - 1) * 100, 2) if (o and prev_close) else None


def pick_track(c, session, ind=None, ext=None, mins_open=None, mins_close=None):
    """후보 c({price, prev_close, ma20}) + 정규장 분봉 지표 ind → (트랙 | None, 사유). 정규장만."""
    if session != "regular":
        return None, "정규장 아님"
    if not ind:
        return None, "분봉 지표 없음"
    px = c.get("price") or ind.get("last")
    if not px:
        return None, "기준가 없음"
    if mins_open is None:
        return None, "개장 전"
    if mins_open < A1_FROM_MIN:
        return None, f"ORB 형성 중(개장 {A1_FROM_MIN}분)"
    if mins_open < AFTERNOON_MIN:                      # A1 오전: 갭 +3%↑ · 15분 ORB 고가 돌파
        g = gap_pct(ind, c.get("prev_close"))
        if g is None:
            return None, "시가 · 전일 종가 없음"
        if g < A1_GAP_MIN:
            return None, f"갭 {g:+.1f}% (+{A1_GAP_MIN:g}% 미만)"
        orb = ind.get("orb15_high") or ind.get("orb_high")
        if not orb:
            return None, "15분 ORB 없음"
        if px <= orb:
            return None, "15분 ORB 고가 미돌파"
        return "A1_GAP_ORB", None
    # A5 오후: 20일선 위 · 당일 고점 재돌파
    ma20 = c.get("ma20")
    if not ma20:
        return None, "20일선 없음"
    if px <= ma20:
        return None, "20일선 아래"
    hod = ind.get("hod_prev")
    if not hod:
        return None, "당일 고점 없음"
    if (ind.get("hod_age_min") or 0) < HOD_MIN_AGE:
        return None, f"고점 형성 {HOD_MIN_AGE}분 미만 (재돌파 아님)"
    if px <= hod:
        return None, "당일 고점 미돌파"
    return "A5_HOD_REBREAK", None


def nearest_track(c, session):
    """감시 레이더 표시용: 오전 = A1, 오후 = A5."""
    if session != "regular":
        return None
    m = c.get("mins_open")
    return "A1_GAP_ORB" if (m is None or m < AFTERNOON_MIN) else "A5_HOD_REBREAK"


def watch_label(c, session, track):
    return TRACK_LABEL.get(track)


def _pct(a, b):
    return (a / b - 1) * 100 if a and b else None


def proximity(c, session, px=None, ext=None):
    """감시 레이더 문구 (표시 전용 · 매매 판정 무관): 'ORB 고가 -0.3% · 갭 +3.4%' / 'HOD -0.4%'."""
    if session != "regular":
        return None
    ind = c.get("ind") or {}
    px = px or ind.get("last")
    mo = c.get("mins_open")
    if mo is not None and mo < A1_FROM_MIN:
        return f"ORB 형성 중(개장 {A1_FROM_MIN}분)"
    if nearest_track(c, session) == "A1_GAP_ORB":
        d = _pct(px, ind.get("orb15_high") or ind.get("orb_high"))
        g = gap_pct(ind, c.get("prev_close"))
        parts = ([f"ORB 고가 {d:+.1f}%"] if d is not None else []) + ([f"갭 {g:+.1f}%"] if g is not None else [])
        return " · ".join(parts) or None
    d = _pct(px, ind.get("hod_prev") or ind.get("hod"))
    return f"HOD {d:+.1f}%" if d is not None else None


def trading_days_held(market, entry_day, today, cap=60):
    """진입일 포함 오늘까지의 거래일 수 (진입일 = 1). 휴장일은 세지 않는다. cap 거래일에서 멈춘다 (기본 60)."""
    if not entry_day or not today or today < entry_day:
        return 1
    n, d = 0, entry_day
    while d <= today and n < cap:
        if market_hours.is_trading_day(market, d):
            n += 1
        d += timedelta(days=1)
    return max(1, n)


def exit_decision(pos, price, now_ts=None, eod=False, held_days=1, mins_to_close=None):
    """pos: {entry, peak, trailing_active} (갱신됨) → (status | None, exit_reason | None).
    순서: 손절(트레일링 포함) → 최대 보유 만료. 시간 손절 · 당일 마감 청산 없음 (eod 인자는 무시 — 하위 호환)."""
    entry = pos["entry"]
    pos["peak"] = max(pos.get("peak") or entry, price)
    peak_gain = (pos["peak"] / entry - 1) * 100
    pos["peak_pct"] = round(peak_gain, 2)
    pos["trailing_active"] = bool(pos.get("trailing_active")) or peak_gain >= TRAIL_TRIGGER - 1e-9
    fixed = entry * (1 - STOP_PCT / 100)
    stop = fixed
    if pos["trailing_active"]:
        stop = max(fixed, pos["peak"] * (1 - TRAIL_PCT / 100))
    floor = pos.get("floor")                         # sa-v222: AI 절반 축소 뒤 잔여 물량 본전 스탑
    be_stop = bool(floor) and float(floor) > stop
    if be_stop:
        stop = float(floor)
    pos["stop"] = round(stop, 4)
    if price <= stop:
        if be_stop:
            return "STOP_LOSS", "BREAKEVEN_STOP"
        return ("STOP_LOSS", "STOP_LOSS") if stop == fixed else ("TRAILING_STOP", "TRAILING")
    if held_days > MAX_HOLD_DAYS or (held_days == MAX_HOLD_DAYS and mins_to_close is not None
                                     and mins_to_close <= HOLD_EXIT_BEFORE_CLOSE):
        return "TIME_STOP", "MAX_HOLD_5D"
    return None, None


def entry_gate(open_n, kill_latched=False, *_args, **_kw):
    """계좌 한도 → (ok, 사유): 누적 MDD 킬 스위치 → 4종목 슬롯. 하루 진입 횟수 · 일일 손익 제한 없음."""
    if kill_latched:
        return False, f"누적 MDD 킬 스위치({KILL_PCT:g}%) 정지 중"
    if open_n >= MAX_POSITIONS:
        return False, f"슬롯 {MAX_POSITIONS}종목 가득"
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
    """bot_trader 매수 비중 배수: 정규장 단일 1.0 (4 × 25% 슬롯 고정 — 희석 없음)."""
    return 1.0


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


def _entry_day(sig, ev=None):
    ev = ev if ev is not None else _ev(sig)
    try:
        return date.fromisoformat(ev.get("scalp_day"))
    except (TypeError, ValueError):
        return sig.signal_date


def _open_signals(D, market):
    """시장의 보유 신호(ACTIVE). BotPosition 모델이 주입돼 있으면 계좌에서 못 산 잔여 행(포지션 행이 있는데 OPEN 이 아님 —
    sync 가 SKIPPED 로 기록)은 슬롯에서 뺀다. 아직 sync 전이라 포지션 행이 없는 신호는 그대로 센다 (중복 진입 방지).
    BotPosition 이 없는 순수 단위 테스트 환경은 예전처럼 ACTIVE 전부."""
    S = D["AiSignal"]
    rows = S.query.filter(S.strategy_key == KEY, S.market == market, S.status == "ACTIVE").all()
    P = D.get("BotPosition")
    if P is None or not rows:
        return rows
    pos = dict(P.query.with_entities(P.signal_id, P.status).filter(P.signal_id.in_([s.id for s in rows])).all())
    return [s for s in rows if pos.get(s.id) in (None, "OPEN")]


def _cancel_unfilled(D, sig):
    """계좌에서 못 산 신호 → CANCELLED · evidence cancel_reason 'unfilled' (커밋은 호출한 쪽)."""
    ev = _ev(sig)
    ev["cancel_reason"] = "unfilled"
    sig.evidence_json = json.dumps(ev, ensure_ascii=False)
    sig.status = "CANCELLED"
    sig.status_reason = "계좌 미체결 (현금 · 슬롯 · 리스크 가드)"


def _today_entries(D, market, day):
    S = D["AiSignal"]
    rows = S.query.filter(S.strategy_key == KEY, S.market == market,
                          S.signal_date >= day - timedelta(days=1), S.signal_date <= day + timedelta(days=1)).all()
    return sum(1 for s in rows if _ev(s).get("scalp_day") == day.isoformat())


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


def kill_latched():
    """공용 누적 MDD 킬 스위치 잠금 여부 (ai_cache · bot_trader 가 매수 직전에 발동 · 저장)."""
    try:
        import bots.bot_trader as bot_trader
        return bool(bot_trader.killswitch_state(KEY))
    except Exception:
        return False


def account_dd():
    """→ (현재 낙폭 % | None, 임계 %). 최근 자산 스냅샷 vs 역대 최고(시작 자본 포함) — DB 만."""
    try:
        import bots.bot_trader as bot_trader
        import bots.bot_risk as bot_risk
        u = bot_trader.bot_users().get(KEY)
        if not u:
            return None, KILL_PCT
        A = bot_trader.D["AssetSnapshot"]
        last = A.query.filter_by(user_id=u.id).order_by(A.date.desc()).first()
        cur = float(last.total_assets_krw) if last else float(u.initial_capital or bot_trader.INITIAL)
        return bot_risk.drawdown_pct(cur, max(bot_trader.peak_equity(u), cur)), KILL_PCT
    except Exception:
        return None, KILL_PCT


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
    """5분마다 (정규장만): 유동성 1차 → 토스 묶음 시세 → 점수 · 슬롯 → 상위 15 + 분봉 지표."""
    now = _now(market, now)
    if session != "regular":
        return []
    M = D.get("TrendSetup")
    floor = IB.TURNOVER_MIN[market]
    want = []
    if M is not None:
        for t, to, px, av in M.query.filter(M.market == market).with_entities(M.ticker, M.turnover20, M.price, M.avg_volume20).all():
            v = to or ((px or 0) * (av or 0))
            if v and v >= floor:
                want.append(t)
    q = (quotes_fn or _quotes)(want)
    live = {t: (x or {}).get("price") for t, x in q.items()}
    rows = IB.gather_rows(D, market, session, now, live=live, cooldown=_cooldown(D, market, now.timestamp()))
    rows = [r for r in rows if r["ticker"] in live] if live else rows
    picked = IB.rank_candidates(rows, market, session, rev_slots=0)      # 모멘텀만 (v1 되돌림 슬롯 없음)
    mo = IB.minutes_since_open(market, now)
    for c in picked:
        c["mins_open"] = mo
        c["ind"] = IB.minute_indicators(c["ticker"], market, now, fetch=minute_fn)
        c["near"] = nearest_track(c, session)
    return picked


def _new_signal(D, market, c, track, price, session, now, day):
    be = _be()
    stop, trail_at = plan(track, price)
    ind = c.get("ind") or {}
    ev = {"entry_source": SOURCE, "scalp_track": track, "session_type": "regular", "session": session,
          "has_catalyst": bool(c.get("catalyst")), "catalyst": c.get("catalyst"), "theme": c.get("theme"),
          "lead_rank": c.get("lead_rank"), "score": c.get("score"), "score_parts": c.get("parts"),
          "change_pct": c.get("change_pct"), "gap_pct": gap_pct(ind, c.get("prev_close")), "rvol5": ind.get("rvol5"),
          "vwap": ind.get("vwap"), "orb15_high": ind.get("orb15_high") or ind.get("orb_high"),
          "hod_prev": ind.get("hod_prev"), "ma20": c.get("ma20"),
          "size_mult": 1.0, "weight": BASE_WEIGHT, "fee_pct": fee_side_pct(market), "scalp_day": day.isoformat(),
          "entered_at": now.astimezone(timezone.utc).isoformat(), "held_days": 1, "max_hold_days": MAX_HOLD_DAYS,
          "trailing_active": False, "peak_pct": 0.0, "exit_reason": None, "last_px": price, "engine": "v2"}
    be.stamp_evidence(ev, market, c["ticker"], c.get("name"))      # PR 1: 전략 버전 · 매수/매도 수수료 (LLM 0 → model_used 없음)
    S = D["AiSignal"]
    sig = S(strategy_key=KEY, ticker=c["ticker"], name=c.get("name"), market=market, side="BUY",
            signal_date=now.date(), price_at_signal=price, entry_price=price, target_price=None, stop_price=stop, rr=None,
            confidence=int(round(c.get("score") or 0)), quant_score=int(round(c.get("score") or 0)),
            reason=f"[초단기 · {TRACK_LABEL[track]}] {c.get('change_pct') or 0:+.1f}%"
                   + (f" · 갭 {ev['gap_pct']:+.1f}%" if (track == 'A1_GAP_ORB' and ev['gap_pct'] is not None) else "")
                   + (f" · {c['catalyst']}" if c.get("catalyst") else "") + f" · 점수 {c.get('score')}",
            evidence_json=json.dumps(ev, ensure_ascii=False), status="ACTIVE", fill_price=price,
            filled_date=now.date(), peak_price=price, holding_days=0)
    D["db"].session.add(sig)
    be.log(f"[scalp] {market} 진입 {c['ticker']} {track} @ {price}")
    return sig


EXIT_WHY = {"MAX_HOLD_5D": f"최대 보유 {MAX_HOLD_DAYS}거래일 만료", "TRAILING": f"고점 대비 -{TRAIL_PCT:g}% 트레일링",
            "STOP_LOSS": f"초기 손절 -{STOP_PCT:g}%"}


def _close_signal(D, sig, status, reason, price, now, held_days=None, note=None):
    be = _be()
    ev = _ev(sig)
    ev.update(exit_reason=reason, exited_at=now.astimezone(timezone.utc).isoformat(), last_px=price,
              held_days=held_days or ev.get("held_days"))
    sig.evidence_json = json.dumps(ev, ensure_ascii=False)
    be._close(sig, status, price, now.date(), ev.get("fee_pct") or 0.1)
    why = EXIT_WHY.get(reason)
    sig.status_reason = (f"{why} · {note}" if (why and note) else (why or note))
    if sig.status_reason:
        sig.status_reason = sig.status_reason[:250]
    be.log(f"[scalp] {sig.market} 청산 {sig.ticker} {status}/{reason} @ {price} ({sig.pnl_pct}%)")


def manage_exits(D, market, quotes, now):
    """보유 신호 1분 청산 판정 (정규장에서만 부른다). → 청산 수."""
    n = 0
    today = now.date()
    mc = IB.minutes_to_close(market, now)
    mo = IB.minutes_since_open(market, now)
    for sig in _open_signals(D, market):
        ev = _ev(sig)
        px = (quotes.get(sig.ticker) or {}).get("price")
        hd = trading_days_held(market, _entry_day(sig, ev), today)
        if not px:
            if hd <= MAX_HOLD_DAYS:
                continue
            px = ev.get("last_px") or sig.fill_price            # 만료를 넘겼는데 시세가 없으면 마지막 확인 가격으로
        pos = {"entry": sig.fill_price, "peak": sig.peak_price or sig.fill_price, "trailing_active": ev.get("trailing_active"),
               "floor": ev.get("be_floor")}
        status, reason = exit_decision(pos, float(px), now.timestamp(), held_days=hd, mins_to_close=mc)
        note = None
        if market == "KR" and hd >= 2:                  # sa-v222: 전일 오버나잇 종목 09:00~09:05 개장 갭 정책
            status, reason, note = open_gap_guard(ev, sig.fill_price, float(px), status, reason, today, mo)
        sig.peak_price = pos["peak"]
        sig.holding_days = hd
        ev.update(trailing_active=bool(pos.get("trailing_active")), peak_pct=pos.get("peak_pct"), last_px=float(px),
                  held_days=hd, protect_stop=pos.get("stop"))
        sig.evidence_json = json.dumps(ev, ensure_ascii=False)
        if status:
            _close_signal(D, sig, status, reason, float(px), now, hd, note=note)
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
    day = now.date()
    S.update(session=session, day=day.isoformat(), last_tick=now.isoformat())
    if st is None:
        S["note"] = "봇 비활성"
        return {"session": session, "disabled": True}
    if session != "regular":                         # 시간외 · 장 마감: 진입 · 청산 없음 (보유는 다음 정규장까지 유지)
        S["items"] = []
        if market == "KR":                           # sa-v222: 장전 갭 정책(08:45~08:58) · 동시호가 중 장 마감 심사(15:20~15:25)
            try:
                if overnight_hooks(D, market, now, session, quotes_fn=quotes_fn):
                    import bots.bot_trader as bot_trader
                    bot_trader.sync()
            except Exception as e:
                D["db"].session.rollback()
                _be().log(f"[scalp] KR 오버나잇 훅 실패: {e}")
        return {"session": session}
    open_sigs = _open_signals(D, market)
    slot = (day, now.hour, now.minute // 5, session)
    if S.get("slot") != slot:
        S["slot"] = slot
        try:
            S["items"] = build_shortlist(D, market, session, now, quotes_fn=quotes_fn, minute_fn=minute_fn)
            S["built_at"] = now.isoformat()
        except Exception as e:
            D["db"].session.rollback()
            S["items"], S["note"] = [], f"후보 갱신 실패: {type(e).__name__}"
            _be().log(f"[scalp] {market} shortlist 실패: {e}")
    items = S.get("items") or []
    tickers = list(dict.fromkeys([s.ticker for s in open_sigs] + [c["ticker"] for c in items]))
    quotes = (quotes_fn or _quotes)(tickers)
    for t, x in quotes.items():
        IB.push_tick(market, t, (x or {}).get("price"), (x or {}).get("volume"), ts=now.timestamp())
    out = {"session": session, "exits": manage_exits(D, market, quotes, now), "entries": 0, "rejects": {}}
    D["db"].session.commit()
    if market == "KR":                               # sa-v222: 15:10~15:25 장 마감 AI 오버나잇 심사 (거래일 1회)
        try:
            out["exits"] += overnight_hooks(D, market, now, session, quotes=quotes)
        except Exception as e:
            D["db"].session.rollback()
            _be().log(f"[scalp] KR 오버나잇 훅 실패: {e}")
    # 신규 진입: 킬 스위치 → 4종목 슬롯
    open_n = len(_open_signals(D, market))
    killed = kill_latched()
    held = {s.ticker for s in _open_signals(D, market)}
    cool = _cooldown(D, market, now.timestamp())
    mo, mc = IB.minutes_since_open(market, now), IB.minutes_to_close(market, now)
    created = []
    if market == "KR" and (now.hour, now.minute) >= EOD_AI_FROM:   # sa-v222: 15:10 심사 뒤 진입분이 심사 없이 오버나잇하지 않게
        out["rejects"]["*"] = "장 마감 오버나잇 심사 시간 — 한국 신규 진입 중단"
        items = []
    for c in items:
        ok, why = entry_gate(open_n, killed)
        if not ok:
            out["rejects"][c["ticker"]] = why
            break
        if c["ticker"] in held or c["ticker"] in cool:
            continue
        px = (quotes.get(c["ticker"]) or {}).get("price")
        if not px:
            continue
        track, why = pick_track({**c, "price": px}, session, c.get("ind"), None, mo, mc)
        c["why"] = why
        if not track:
            out["rejects"][c["ticker"]] = why
            continue
        created.append(_new_signal(D, market, c, track, float(px), session, now, day))
        D["db"].session.commit()
        open_n += 1
        held.add(c["ticker"])
        out["entries"] += 1
    S["kill_active"] = killed
    if out["exits"] or out["entries"]:
        try:
            import bots.bot_trader as bot_trader
            bot_trader.sync()
            out["unfilled"] = cancel_unfilled_new(D, created)
        except Exception as e:
            D["db"].session.rollback()
            _be().log(f"[scalp] {market} 계좌 동기화 실패: {e}")
    S["last_result"] = {k: v for k, v in out.items() if k != "rejects"}
    return out


def cancel_unfilled_new(D, created):
    """sync 직후: 이번 틱에 만든 신호 중 OPEN 포지션이 안 생긴 것(SKIPPED · 행 없음)을 CANCELLED 로 → 취소 수.
    sync 가 예외로 끝났으면 부르지 않는다 (다음 sync 에서 살 수 있으므로)."""
    P = D.get("BotPosition")
    if P is None or not created:
        return 0
    ids = [s.id for s in created if s.id is not None]
    opened = {i for (i,) in P.query.with_entities(P.signal_id).filter(P.signal_id.in_(ids), P.status == "OPEN").all()} if ids else set()
    n = 0
    for sig in created:
        if sig.id in opened or sig.status != "ACTIVE":
            continue
        _cancel_unfilled(D, sig)
        n += 1
        _be().log(f"[scalp] {sig.market} 계좌 미체결 → 취소 {sig.ticker} (#{sig.id})")
    if n:
        D["db"].session.commit()
    return n


def fix_slot_125(deps, max_weight=BASE_WEIGHT):
    """sa-v195 1회 정리 (멱등, ai_cache SLOT125_FLAG): ① 전략 params risk.max_weight → 0.125
    ② ACTIVE 인데 OPEN 포지션이 없는 이 봇 신호(계좌 미체결 잔여)만 CANCELLED · cancel_reason unfilled.
    보유 중(OPEN 포지션) 신호 · 포지션 · 계좌 현금은 건드리지 않는다. → {'status': 'done'|'skipped', 'cancelled': [ticker…]}"""
    db, A = deps["db"], deps["AiCache"]
    if A.query.filter_by(cache_key=SLOT125_FLAG).first():
        return {"status": "skipped", "cancelled": []}
    St, Sig, P = deps["BotStrategy"], deps["AiSignal"], deps["BotPosition"]
    try:
        st = St.query.filter_by(key=KEY).first()
        if st is not None:
            p = json.loads(st.params_json or "{}")
            p.setdefault("risk", {})["max_weight"] = max_weight
            st.params_json = json.dumps(p, ensure_ascii=False)
        rows = Sig.query.filter(Sig.strategy_key == KEY, Sig.status == "ACTIVE").all()
        opened = {i for (i,) in P.query.with_entities(P.signal_id).filter(
            P.strategy_key == KEY, P.status == "OPEN").all()}
        cancelled = []
        for s in rows:
            if s.id not in opened:
                _cancel_unfilled({"db": db}, s)
                cancelled.append(s.ticker)
        db.session.add(A(cache_key=SLOT125_FLAG, ticker=None, cache_type="bot_reset",
                         payload_json=json.dumps({"at": datetime.utcnow().isoformat() + "Z", "max_weight": max_weight,
                                                  "cancelled": cancelled}, ensure_ascii=False), expires_at=None))
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    return {"status": "done", "cancelled": cancelled}


def rebalance_half_125(deps, quotes_fn=None, fx_fn=None, today=None):
    """sa-v196 1회 부분 리밸런싱 (멱등, ai_cache REBAL_FLAG): sa-v195 이전 구 25% 슬롯으로 들어간 열린 포지션만
    수량의 절반(qty // 2)을 매도해 현금을 돌려준다. 포지션 · 신호 상태(OPEN · ACTIVE)는 그대로, 다른 봇 무변경.
    대상 = 이 봇 OPEN 포지션 중 max(매수원가, 평가금) ≥ 시작 자본 × 18% 이고 수량 2주 이상.
    매도가 = 현재가(quotes_fn, 기본 토스 묶음 시세) → 없으면 포지션 진입가 → 보유 평균가. 미국은 fx_fn 환율로 원화 환산.
    수수료 = fee_rate(sig, 0.0015). 포지션 · 보유 · 현금 · 매도 거래 · 신호 evidence(weight 0.125 · rebalance) ·
    표시 행을 한 커밋에 넣고, 커밋 뒤 오늘(KST) 자산 스냅샷을 갱신한다.
    deps: db · User · BotPosition · PaperHolding · AiSignal · Transaction · AiCache · AssetSnapshot(선택).
    → {'status': 'done'|'skipped'|'no_account', 'trimmed': [{ticker, sold, remain, price, proceeds_krw}…]}"""
    db, A = deps["db"], deps["AiCache"]
    if A.query.filter_by(cache_key=REBAL_FLAG).first():
        return {"status": "skipped", "trimmed": []}
    U, P, H, Sig, T = deps["User"], deps["BotPosition"], deps["PaperHolding"], deps["AiSignal"], deps["Transaction"]
    u = U.query.filter_by(provider="bot", provider_id=KEY).first()
    if not u:
        return {"status": "no_account", "trimmed": []}
    rows = P.query.filter(P.strategy_key == KEY, P.user_id == u.id, P.status == "OPEN").order_by(P.id).all()
    try:
        quotes = ((quotes_fn or _quotes)([p.ticker for p in rows]) or {}) if rows else {}
    except Exception:
        quotes = {}
    fx = None
    if any((p.currency or "USD") != "KRW" for p in rows):
        try:
            fx = float((fx_fn or (lambda: None))() or 0) or None
        except Exception:
            fx = None
        if fx is None:
            fx = 1350.0
    base = float(u.initial_capital or 100_000_000)
    trimmed = []
    try:
        for pos in rows:
            qty = int(pos.quantity or 0)
            if qty < 2:
                continue
            sig = Sig.query.get(pos.signal_id)
            hold = H.query.filter_by(user_id=u.id, ticker=pos.ticker).first()
            if sig is None or hold is None:
                continue
            usd = (pos.currency or hold.currency or "USD") != "KRW"
            rate = fx if usd else 1.0
            px, src = _quote_px(quotes, pos.ticker), "quote"
            if px <= 0:
                px, src = float(pos.entry_price or hold.purchase_price or 0), "entry"
            if px <= 0:
                continue
            cost_all = float(pos.entry_price or hold.purchase_price) * qty * (pos.entry_fx or rate)
            if max(cost_all, px * qty * rate) < base * REBAL_MIN_SHARE:
                continue                                       # 이미 12.5% 로 들어간 포지션
            sell = qty // 2
            remain = qty - sell
            fee = fee_rate(sig, 0.0015)
            amount_krw = px * sell * rate
            fee_krw = round(amount_krw * fee)
            proceeds = amount_krw - fee_krw
            buy_cost = float(pos.entry_price or hold.purchase_price) * sell * (pos.entry_fx or rate) * (1 + fee)
            pos.quantity = remain                              # status OPEN 유지
            hold.quantity = max(1, round(hold.quantity - sell, 6))
            u.cash_balance = (u.cash_balance or 0) + proceeds
            db.session.add(T(user_id=u.id, ticker=pos.ticker, name=hold.name or pos.ticker, type="sell", price=px,
                             quantity=sell, currency="USD" if usd else "KRW", exchange_rate=rate, fee_krw=fee_krw,
                             amount_krw=round(amount_krw),
                             realized_pnl_krw=round((px - hold.purchase_price) * sell * rate), note=REBAL_MEMO))
            ev = _ev(sig)
            ev["weight"] = BASE_WEIGHT
            ev["rebalance"] = {"at": datetime.utcnow().isoformat() + "Z", "sold_qty": sell, "remain_qty": remain,
                               "price": px, "price_src": src, "fx": rate, "fee": fee,
                               "proceeds_krw": round(proceeds), "cost_krw": round(buy_cost),
                               "realized_pnl_krw": round(proceeds - buy_cost)}
            sig.evidence_json = json.dumps(ev, ensure_ascii=False)
            trimmed.append({"ticker": pos.ticker, "sold": sell, "remain": remain, "price": px,
                            "price_src": src, "proceeds_krw": round(proceeds)})
        db.session.add(A(cache_key=REBAL_FLAG, ticker=None, cache_type="bot_reset",
                         payload_json=json.dumps({"at": datetime.utcnow().isoformat() + "Z", "trimmed": trimmed},
                                                 ensure_ascii=False), expires_at=None))
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    if trimmed and deps.get("AssetSnapshot") is not None:
        try:
            _snapshot_user(deps, u, quotes, fx or 1350.0, today)
        except Exception:
            db.session.rollback()
    return {"status": "done", "trimmed": trimmed}


def _quote_px(quotes, ticker):
    """시세 묶음({t: {'price': …}} 또는 {t: 숫자})에서 가격 → 없거나 이상하면 0."""
    x = (quotes or {}).get(ticker)
    try:
        v = float((x or {}).get("price") if isinstance(x, dict) else x or 0)
    except (TypeError, ValueError):
        return 0.0
    return v if v > 0 and v == v else 0.0


def _snapshot_user(deps, u, quotes, fx, today=None):
    """이 봇 계좌의 오늘(KST) 자산 스냅샷 upsert — 시세 없는 종목은 보유 평균가."""
    S, H, db = deps["AssetSnapshot"], deps["PaperHolding"], deps["db"]
    if today is None:
        today = (datetime.utcnow() + timedelta(hours=9)).date()
    pos_val = 0.0
    for h in H.query.filter_by(user_id=u.id).all():
        px = _quote_px(quotes, h.ticker) or float(h.purchase_price or 0)
        pos_val += px * h.quantity * (1.0 if (h.currency or "USD") == "KRW" else fx)
    cash = float(u.cash_balance or 0)
    snap = S.query.filter_by(user_id=u.id, date=today).first()
    if snap is None:
        snap = S(user_id=u.id, date=today, total_assets_krw=0, cash_krw=0, positions_value_krw=0)
        db.session.add(snap)
    snap.total_assets_krw, snap.cash_krw, snap.positions_value_krw = round(cash + pos_val), round(cash), round(pos_val)
    db.session.commit()


# ── v2 전환 1회 리셋 ─────────────────────────────────────────────────────────────
def reset_v2(deps, params=None, name=NAME, initial=100_000_000):
    """intraday_scalp 만 1회 리셋 (멱등). deps: db · User · BotStrategy · AiSignal · BotPosition · PaperHolding ·
    Transaction · AssetSnapshot · AiCache · Notification(선택). → 'done' | 'skipped' | 'no_account'.
    표시 행(ai_cache RESET_FLAG)을 같은 커밋에 넣어, 커밋되면 다시는 실행되지 않고 실패하면 통째로 롤백된다.
    다른 4개 봇의 신호 · 계좌 · 기록은 건드리지 않는다 (모든 삭제가 strategy_key / 이 봇 user_id 로 한정)."""
    db, A = deps["db"], deps["AiCache"]
    if A.query.filter_by(cache_key=RESET_FLAG).first():
        return "skipped"
    U, St, Sig, P = deps["User"], deps["BotStrategy"], deps["AiSignal"], deps["BotPosition"]
    u = U.query.filter_by(provider="bot", provider_id=KEY).first()
    st = St.query.filter_by(key=KEY).first()
    if not u or not st:
        return "no_account"
    try:
        sig_ids = [x for (x,) in db.session.query(Sig.id).filter(Sig.strategy_key == KEY).all()]
        P.query.filter(P.strategy_key == KEY).delete(synchronize_session=False)
        N = deps.get("Notification")
        if N is not None and sig_ids:
            for i in range(0, len(sig_ids), 500):       # 사용자 알림은 남기고 신호 연결만 끊는다 (FK)
                N.query.filter(N.signal_id.in_(sig_ids[i:i + 500])).update({N.signal_id: None}, synchronize_session=False)
        Sig.query.filter(Sig.strategy_key == KEY).delete(synchronize_session=False)
        for M in (deps["PaperHolding"], deps["Transaction"], deps["AssetSnapshot"]):
            M.query.filter_by(user_id=u.id).delete(synchronize_session=False)
        A.query.filter(A.cache_key == "bot_killswitch:" + KEY).delete(synchronize_session=False)
        u.cash_balance = initial
        u.initial_capital = initial
        u.name = f"{st.emoji or ''} {name}".strip()
        nick = f"{name} 봇"
        if not U.query.filter(U.nickname == nick, U.id != u.id).first():
            u.nickname = nick[:30]
        st.name = name
        if params is not None:
            st.params_json = json.dumps(params, ensure_ascii=False)
        db.session.add(A(cache_key=RESET_FLAG, ticker=None, cache_type="bot_reset",
                         payload_json=json.dumps({"at": datetime.utcnow().isoformat() + "Z", "signals": len(sig_ids),
                                                  "initial": initial}), expires_at=None))
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    _STATE.clear()
    try:
        ac = deps.get("ai_cache")
        if ac is not None:
            ac.invalidate("bot_killswitch:" + KEY)
    except Exception:
        pass
    return "done"


def sync_name(deps, name=NAME):
    """시작할 때마다: DB 전략 표시명을 '초단기 모멘텀'으로 (이미 같으면 아무것도 안 함)."""
    St = deps["BotStrategy"]
    st = St.query.filter_by(key=KEY).first()
    if st and st.name != name:
        st.name = name
        deps["db"].session.commit()
        return True
    return False


# ── API 상태 ─────────────────────────────────────────────────────────────────
def primary_market(now=None):
    """상태 바에 보일 시장: 정규장이 열린 쪽(한국 우선) → 없으면 한국."""
    for m in ("KR", "US"):
        if IB.session_of(m, None if now is None else now) == "regular":
            return m
    return "KR"


def _closed(D):
    be = _be()
    Sig = D["AiSignal"]
    return Sig.query.filter(Sig.strategy_key == KEY, Sig.status.in_(list(be.FINAL_STATUSES))).all()


def track_stats(rows):
    """청산 신호 → {track: {count, win_rate, cum_return_pct}} + 평균 보유일 · 트레일링 청산 비중."""
    out = {}
    for s in rows:
        ev = _ev(s)
        k = ev.get("scalp_track")
        if k not in TRACKS:
            continue
        b = out.setdefault(k, {"count": 0, "wins": 0, "cum": 1.0})
        b["count"] += 1
        b["wins"] += 1 if (s.pnl_pct or 0) > 0 else 0
        b["cum"] *= 1 + (s.pnl_pct or 0) / 100
    blank = {"count": 0, "win_rate": None, "cum_return_pct": None}
    tr = {k: ({"count": v["count"], "win_rate": round(v["wins"] / v["count"] * 100, 1) if v["count"] else None,
               "cum_return_pct": round((v["cum"] - 1) * 100, 2)} if (v := out.get(k)) else dict(blank)) for k in TRACKS}
    v2 = [s for s in rows if _ev(s).get("scalp_track") in TRACKS]
    days = [d for d in ((_ev(s).get("held_days") or s.holding_days) for s in v2) if d]
    trail = sum(1 for s in v2 if _ev(s).get("exit_reason") == "TRAILING")
    return {"tracks": tr, "closed": len(v2),
            "avg_hold_days": round(sum(days) / len(days), 1) if days else None,
            "trailing_share_pct": round(trail / len(v2) * 100, 1) if v2 else None}


def _watchlist(market, session, S):
    watch = []
    for c in (S.get("items") or [])[:IB.SHORTLIST_N]:
        ind = c.get("ind") or {}
        tr = c.get("near")
        tk = IB.ticks(market, c["ticker"])
        px = tk[-1][1] if tk else None
        try:
            near_txt = proximity(c, session, px)
        except Exception:
            near_txt = None
        watch.append({"ticker": c["ticker"], "name": c.get("name"), "change_pct": c.get("change_pct"), "score": c.get("score"),
                      "kind": c.get("kind"), "track": tr, "track_label": watch_label(c, session, tr), "rvol5": ind.get("rvol5"),
                      "gap_pct": gap_pct(ind, c.get("prev_close")), "vol_ratio": c.get("vol_ratio"),
                      "catalyst": c.get("catalyst"), "theme": c.get("theme"), "near": near_txt, "why": near_txt or c.get("why")})
    return watch


def market_daily(D, market, now=None, dd=None):
    """시장 하나의 슬롯 · 누적 MDD 요약 (DB + 메모리, 외부 호출 0). market_status 와 overview scalp_status 공용."""
    n = _now(market, now)
    session = IB.session_of(market, n)
    open_n = len(_open_signals(D, market))
    dd_pct, thr = dd if dd is not None else account_dd()
    return {
        "market": market, "day": n.date().isoformat(), "session": session,
        "session_label": IB.SESSION_LABEL.get(session, session),
        "open_positions": open_n, "max_positions": MAX_POSITIONS, "slot_weight_pct": round(BASE_WEIGHT * 100, 1),
        "trades_today": _today_entries(D, market, n.date()),
        "mdd_pct": dd_pct, "kill_switch_pct": thr, "kill_switch_active": kill_latched(),
        "max_hold_days": MAX_HOLD_DAYS, "trail_trigger_pct": TRAIL_TRIGGER, "trail_pct": TRAIL_PCT, "stop_pct": STOP_PCT,
    }


def market_status(D, market, now=None, dd=None):
    """시장 하나의 실시간 상태 (DB + 메모리만, 외부 호출 0). 정규장이 아니면 감시 목록은 비운다."""
    base = market_daily(D, market, now, dd)
    session = base.pop("session")
    base.pop("day")
    S = _STATE.get(market) or {}
    n = _now(market, now)
    close = IB.regular_close(market, n.date())
    return {
        "market": market, "session": session, "session_label": base.pop("session_label"),
        "session_type": IB.session_type(session), **{k: v for k, v in base.items() if k != "market"},
        "close_time_kst": close.astimezone(IB.KST).strftime("%H:%M") if close else None,
        "watchlist": _watchlist(market, session, S) if session == "regular" else [],
        "watch_built_at": S.get("built_at"), "last_tick": S.get("last_tick"),
    }


def daily_summary(D=None, now=None):
    """/api/ai-bots/overview 용 가벼운 scalp_status: 시장별 슬롯 · 누적 MDD (감시 목록 · 통계 없음)."""
    D = D or _be().D
    dd = account_dd()
    mk = {}
    for m in ("KR", "US"):
        try:
            mk[m] = market_daily(D, m, now, dd)
        except Exception as e:
            D["db"].session.rollback()
            _be().log(f"[scalp] {m} daily_summary 실패: {e}")
    if not mk:
        return None
    top = mk.get(primary_market(now)) or next(iter(mk.values()))
    return {**top, "markets": mk}


def status(D=None, now=None):
    """/api/ai-bots/intraday_scalp 의 scalp_status (DB + 메모리만, 외부 호출 0).
    최상위 = 대표 시장(정규장이 열린 쪽, 한국 우선). `markets` = {KR, US}. `track_stats` = A1 · A5 승률 · 평균 보유일 · 트레일링 비중."""
    D = D or _be().D
    market = primary_market(now)
    dd = account_dd()
    mk = {}
    for m in ("KR", "US"):
        try:
            mk[m] = market_status(D, m, now, dd)
        except Exception as e:
            D["db"].session.rollback()
            _be().log(f"[scalp] {m} status 실패: {e}")
            mk[m] = None
    top = mk.get(market) or market_status(D, market, now, dd)
    return {**top, "tick_seconds": 60, "track_stats": track_stats(_closed(D)),
            "markets": {m: v for m, v in mk.items() if v is not None}}


def position_meta(sig, now_ts=None):
    """보유 포지션 화면용: 트랙 배지 · 보유일 / 5일 · 트레일링 배지."""
    ev = _ev(sig)
    hd = ev.get("held_days")
    try:
        mk = sig.market or "KR"
        hd = trading_days_held(mk, _entry_day(sig, ev), IB.local(mk).date()) if sig.status == "ACTIVE" else hd
    except Exception:
        pass
    return {"track": ev.get("scalp_track"), "track_label": TRACK_LABEL.get(ev.get("scalp_track")),
            "session_type": ev.get("session_type") or "regular",
            "held_days": hd or 1, "max_hold_days": MAX_HOLD_DAYS,
            "trailing_active": bool(ev.get("trailing_active")), "stop": ev.get("protect_stop") or sig.stop_price,
            "peak_pct": ev.get("peak_pct"), "has_catalyst": bool(ev.get("has_catalyst")), "exit_reason": ev.get("exit_reason")}


# ── sa-v222 한국 2-Stage AI 오버나잇 가드 ──────────────────────────────────────────
# 한국 종목만. 미국은 아래 어떤 함수도 거치지 않는다 (market != "KR" 이면 바로 빠짐).
# Stage 1 (15:10~15:25 KST, 거래일 1회 · ai_cache scalp_eod_ai:KR:{날짜}): 수익률 -1% 이하는 AI 없이 종가 청산(EOD_LOSS_CUT),
#   나머지는 AI 배치 1회 → HOLD / REDUCE_50 / EXIT_EOD (+ 코드 가드레일 · AI 장애 시 fail-safe).
# Stage 2 (08:45~08:58 KST, 거래일 1회 · ai_cache scalp_preopen_ai:KR:{날짜}): 전일 오버나잇 종목 갭 대응 정책
#   EXIT_NOW / WAIT_5M 을 evidence preopen_ai 에 미리 기록 → 09:00~09:05 manage_exits 가 open_gap_guard 로 바로 실행.
EOD_AI_FROM, EOD_AI_TO = (15, 10), (15, 25)
PREOPEN_FROM, PREOPEN_TO = (8, 45), (8, 58)
EOD_LOSS_CUT_PCT = -1.0        # 이 수익률 이하 = 오버나잇 금지 (AI 호출 없이 종가 청산)
THIN_CUSHION_PCT = 2.0         # -1% ~ +2% = 얇은 쿠션 (AI 기본 EXIT_EOD)
FAILSAFE_HOLD_PCT = 1.5        # AI 장애 시 이 수익률 이상만 보유 유지
RISK_FORCE = 70                # AI HOLD 라도 risk_score 이 이상이면 REDUCE_50
NQ_WEAK_PCT = -1.2             # 나스닥100 선물 이 이하 + 같은 섹터 2종목↑ → REDUCE_50
OPEN_COOL_MIN = 5              # 09:00~09:05 WAIT_5M 쿨다운
CIRCUIT_PCT = -12.0            # 쿨다운 중이라도 이 손실 이하면 즉시 청산
EOD_ACTIONS = ("HOLD", "REDUCE_50", "EXIT_EOD")
GAP_POLICIES = ("EXIT_NOW", "WAIT_5M")
EXIT_WHY.update({
    "EOD_LOSS_CUT": f"장 마감 손실 컷 (수익률 {EOD_LOSS_CUT_PCT:g}% 이하 오버나잇 금지)",
    "AI_EOD_EXIT": "AI 오버나잇 심사 · 장 마감 청산",
    "BREAKEVEN_STOP": "본전 스탑 (AI 절반 축소 뒤 잔여 물량)",
    "CIRCUIT_BREAKER": f"개장 갭 서킷브레이커 ({CIRCUIT_PCT:g}% 이하 즉시 청산)",
    "WAIT_5M_FAILED": "개장 5분 쿨다운 뒤 회복 실패",
})
_FLAGS = set()                 # ai_cache 를 못 쓸 때(테스트 · 장애) 프로세스 메모로 같은 날 1회 보장
_MKT_CTX = {}                  # 시장 선행 지표 10분 메모


def _hm(now):
    return (now.hour, now.minute)


def _flag_done(D, key):
    if key in _FLAGS:
        return True
    A = D.get("AiCache")
    try:
        return bool(A is not None and A.query.filter_by(cache_key=key).first())
    except Exception:
        D["db"].session.rollback()
        return False


def _flag_set(D, key, payload):
    _FLAGS.add(key)
    A = D.get("AiCache")
    if A is None:
        return
    try:
        if not A.query.filter_by(cache_key=key).first():
            D["db"].session.add(A(cache_key=key, ticker=None, cache_type="scalp_overnight",
                                  payload_json=json.dumps(payload, ensure_ascii=False, default=str),
                                  expires_at=datetime.utcnow() + timedelta(days=7)))
        D["db"].session.commit()
    except Exception:
        D["db"].session.rollback()


def _set_ev(sig, **kw):
    ev = _ev(sig)
    ev.update(kw)
    sig.evidence_json = json.dumps(ev, ensure_ascii=False, default=str)
    return ev


def _ret_pct(entry, px):
    try:
        return round((float(px) / float(entry) - 1) * 100, 2) if entry and px else None
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def _yf_change(sym, timeout=4):
    """yfinance 일봉 → (마지막 값, 직전 대비 %) | (None, None). 10분 메모."""
    hit = _MKT_CTX.get(sym)
    if hit and time.time() - hit[0] < 600:
        return hit[1]
    val = (None, None)
    try:
        import yfinance as yf
        h = yf.Ticker(sym).history(period="5d", interval="1d", timeout=timeout)
        c = [float(x) for x in h["Close"].tolist() if x == x]
        if len(c) >= 2:
            val = (round(c[-1], 4), round((c[-1] / c[-2] - 1) * 100, 2))
        elif c:
            val = (round(c[-1], 4), None)
    except Exception:
        val = (None, None)
    _MKT_CTX[sym] = (time.time(), val)
    return val


def us_leading(syms=("NQ=F", "^VIX", "KRW=X")):
    """미국 선행 지표 → {"NQ=F": {"last", "chg_pct"}, ...} (실패한 항목은 값 None)."""
    return {s: dict(zip(("last", "chg_pct"), _yf_change(s))) for s in syms}


def daily_candle(ticker, timeout=4):
    """오늘 일봉 고가 · 저가 + ATR14% (yfinance 1개월 일봉, 4초) | {}."""
    try:
        import yfinance as yf
        h = yf.Ticker(ticker).history(period="1mo", interval="1d", timeout=timeout)
        if h is None or len(h) < 2:
            return {}
        hi, lo, cl = h["High"].astype(float), h["Low"].astype(float), h["Close"].astype(float)
        tr = [max(hi.iloc[i] - lo.iloc[i], abs(hi.iloc[i] - cl.iloc[i - 1]), abs(lo.iloc[i] - cl.iloc[i - 1]))
              for i in range(1, len(h))]
        atr = sum(tr[-14:]) / len(tr[-14:]) if tr else None
        return {"day_high": float(hi.iloc[-1]), "day_low": float(lo.iloc[-1]),
                "atr_pct": round(atr / float(cl.iloc[-1]) * 100, 2) if atr and cl.iloc[-1] else None}
    except Exception:
        return {}


def upper_wick(px, high, low):
    """당일 고점 대비 윗꼬리 비율 (high - price) / (high - low)."""
    if not (px and high and low) or high < px:
        return None
    return round((high - px) / max(high - low, 1e-9), 2)


def _flow_line(ticker):
    try:
        import analysis.kr_flow as kr_flow
        f = kr_flow.get_flow(ticker)
        if not f or not f.get("available"):
            return None
        s5 = f.get("sum_5d") or {}
        return {"foreign_5d_krw": s5.get("foreign_krw"), "inst_5d_krw": s5.get("inst_krw"),
                "foreign_streak": f.get("foreign_streak"), "inst_streak": f.get("inst_streak")}
    except Exception:
        return None


def _disclosures(D, tickers, since_utc, limit=4):
    M = D.get("DisclosureEvent")
    if M is None or not tickers:
        return {}
    out = {}
    try:
        for r in (M.query.filter(M.ticker.in_(list(tickers)), M.disclosed_at >= since_utc)
                  .order_by(M.disclosed_at.desc()).limit(40).all()):
            lst = out.setdefault(r.ticker, [])
            if len(lst) < limit:
                lst.append({"category": r.category, "sentiment": r.sentiment, "title": (r.title or "")[:120]})
    except Exception:
        D["db"].session.rollback()
    return out


def _briefing(slot=None):
    """muse 시황 브리핑 요약 줄 (없으면 None)."""
    try:
        import analysis.muse_briefing as MB
        b = MB.get_briefing(slot=slot) if slot else MB.get_briefing()
        if not b or not b.get("available"):
            return None
        return {"slot": b.get("slot"), "date": b.get("date"), "summary": (b.get("summary_lines") or [])[:5],
                "items": [x.get("title") for x in (b.get("items") or [])[:6] if x.get("title")]}
    except Exception:
        return None


def _sns_for(tickers, hours=24):
    try:
        import analysis.muse_briefing as MB
        feed = MB.get_sns_feed(hours) or {}
        return [{"title": x.get("title"), "tickers": x.get("tickers"), "stage": x.get("stage")}
                for x in feed.get("items") or [] if set(x.get("tickers") or []) & set(tickers)][:6]
    except Exception:
        return []


def eod_context(D, sigs, quotes, now):
    """Stage 1 AI 입력: 종목별 포지션 · 캔들 · 섹터 · 수급 · 공시 + 미국 선행 지표 · 시황 브리핑. 실패한 항목은 생략."""
    import bots.bot_risk as bot_risk
    sectors = {s.ticker: bot_risk.sector_of(s.ticker) for s in _open_signals(D, "KR")}
    dup = {}
    for sec in sectors.values():
        if sec:
            dup[sec] = dup.get(sec, 0) + 1
    disc = _disclosures(D, [s.ticker for s in sigs], datetime.utcnow() - timedelta(hours=48))
    rows = []
    for s in sigs:
        ev = _ev(s)
        px = _quote_px(quotes, s.ticker) or float(ev.get("last_px") or s.fill_price or 0)
        cd = daily_candle(s.ticker)
        sec = sectors.get(s.ticker)
        rows.append({"ticker": s.ticker, "name": s.name, "ret_pct": _ret_pct(s.fill_price, px),
                     "upper_wick": upper_wick(px, cd.get("day_high"), cd.get("day_low")), "atr_pct": cd.get("atr_pct"),
                     "held_days": f"{trading_days_held('KR', _entry_day(s, ev), now.date())}/{MAX_HOLD_DAYS}",
                     "peak_pct": ev.get("peak_pct"), "sector": sec, "same_sector_open": dup.get(sec, 1) if sec else 1,
                     "flow": _flow_line(s.ticker), "disclosures_48h": disc.get(s.ticker) or []})
    return {"positions": rows, "us_leading": us_leading(), "briefing": _briefing()}


def preopen_context(D, sigs, now):
    """Stage 2 AI 입력: 전일 15:30 KST 이후 공시 · 미국 마감 브리핑 · SNS 24시간 · 간밤 나스닥 · 필라델피아 반도체."""
    prev = now.date() - timedelta(days=1)
    for _ in range(10):
        if market_hours.is_trading_day("KR", prev):
            break
        prev -= timedelta(days=1)
    since = datetime(prev.year, prev.month, prev.day, 6, 30)          # 15:30 KST = 06:30 UTC
    tk = [s.ticker for s in sigs]
    disc = _disclosures(D, tk, since)
    rows = [{"ticker": s.ticker, "name": s.name, "ret_pct": _ret_pct(s.fill_price, _ev(s).get("last_px")),
             "disclosures_since_close": disc.get(s.ticker) or []} for s in sigs]
    return {"positions": rows, "us_close": _briefing("us_close"), "sns_24h": _sns_for(tk),
            "us_indices": us_leading(("^IXIC", "^SOX"))}


EOD_SYSTEM = (
    "너는 한국 주식 초단기 모멘텀 봇의 장 마감 오버나잇 리스크 심사관이다. 열린 포지션을 오늘 종가에 정리할지, 들고 갈지 판단한다. "
    "다음 날 09:00 동시호가 갭하락(-8%~-9%)이 가장 큰 손실 원인이다. 희망적 해석을 하지 말고 근거가 없으면 보수적으로 판단하라.\n"
    "수익률 구간 가이드:\n"
    f"- {EOD_LOSS_CUT_PCT:g}% ~ +{THIN_CUSHION_PCT:g}% (얇은 쿠션): 기본 EXIT_EOD. 나스닥100 선물 · 수급 · 캔들(윗꼬리 작음)이 모두 강하고 "
    "오늘 밤 미국 거시 이벤트(CPI · FOMC · 대형 실적 등) · 공시 악재가 없을 때만 HOLD.\n"
    f"- +{THIN_CUSHION_PCT:g}% 이상: 기본 HOLD. 오늘 밤 거시 이벤트 · 선물 약세 · 공시 악재 · 같은 섹터 중복 보유가 있으면 REDUCE_50 또는 EXIT_EOD.\n"
    "risk_score 는 다음 날 개장 갭하락 위험(0 안전 ~ 100 매우 위험)이다.\n"
    '반드시 JSON 만 출력: {"decisions": [{"ticker": "...", "bear_case": "위험 근거 1~2줄", "bull_case": "보유 근거 1~2줄", '
    '"risk_score": 0~100 정수, "action": "HOLD|REDUCE_50|EXIT_EOD", "reason_short": "한 줄 요약"}]} — 입력 종목마다 1개.')

PREOPEN_SYSTEM = (
    "너는 한국 주식 초단기 봇의 장전(08:50) 갭 대응 정책 판정관이다. 어젯밤 들고 온 종목마다 오늘 09:00 개장에 손절선 아래로 "
    "갭하락하면 즉시 청산(EXIT_NOW)할지, 5분 기다렸다 판단(WAIT_5M)할지 정한다.\n"
    "- 개별 악재(유상증자 · CB/BW 발행 · 실적 쇼크 · 수주 취소 · 소송 · 대주주 매도 등)가 있으면 EXIT_NOW, cause_type IDIOSYNCRATIC.\n"
    "- 개별 악재 없이 미국장 · 섹터 동반 약세라면 WAIT_5M, cause_type MACRO_SYMPATHY.\n"
    "- 특별한 악재가 없으면 WAIT_5M, cause_type NONE.\n"
    '반드시 JSON 만 출력: {"policies": [{"ticker": "...", "gap_policy": "EXIT_NOW|WAIT_5M", '
    '"cause_type": "IDIOSYNCRATIC|MACRO_SYMPATHY|NONE", "reason_short": "한 줄 요약"}]} — 입력 종목마다 1개.')


def _ai(D, system, payload, label, max_tokens=900):
    fn = D.get("ai_json")
    if fn is None:
        return None
    try:
        return fn(system, json.dumps(payload, ensure_ascii=False, default=str), max_tokens=max_tokens, label=label,
                  temperature=0.0, tier="fast")
    except Exception as e:
        _be().log(f"[scalp] {label} AI 실패: {type(e).__name__}")
        return None


def _by_ticker(obj, key):
    out = {}
    for x in (obj or {}).get(key) or [] if isinstance(obj, dict) else []:
        if isinstance(x, dict) and x.get("ticker"):
            out[str(x["ticker"]).upper()] = x
    return out


def eod_guardrail(action, risk, nq_chg, same_sector):
    """AI HOLD → 코드가 REDUCE_50 으로 강제 하향하는 조건. → (최종 action, 강제 여부)."""
    if action == "HOLD" and ((risk is not None and risk >= RISK_FORCE)
                             or (nq_chg is not None and nq_chg <= NQ_WEAK_PCT and (same_sector or 0) >= 2)):
        return "REDUCE_50", True
    return action, False


def _models(D):
    try:
        import bots.bot_trader as bot_trader
        t = bot_trader.D
    except Exception:
        t = {}
    return {k: D.get(k) or t.get(k) for k in ("User", "PaperHolding", "BotPosition", "Transaction")}


def reduce_half(D, sig, px):
    """REDUCE_50: 이 신호의 OPEN 포지션 수량 절반 매도 (rebalance_half_125 · B3 부분 매도와 같은 장부 처리).
    evidence rebalance 에 원가 · 대금 · 실현손익을 누적 (bot_trader 가 최종 청산 손익에 합산). → 매도 수량 | None."""
    m = _models(D)
    U, H, P, T = m["User"], m["PaperHolding"], m["BotPosition"], m["Transaction"]
    if not all((U, H, P, T)):
        return None
    db = D["db"]
    u = U.query.filter_by(provider="bot", provider_id=KEY).first()
    pos = P.query.filter_by(signal_id=sig.id, status="OPEN").first() if u else None
    hold = H.query.filter_by(user_id=u.id, ticker=sig.ticker).first() if pos else None
    if not (u and pos and hold) or int(pos.quantity or 0) < 2 or not px:
        return None
    qty = int(pos.quantity)
    sell, remain = qty // 2, qty - qty // 2
    rate = 1.0 if (pos.currency or "KRW") == "KRW" else float(pos.entry_fx or 1.0)
    fee = fee_rate(sig, 0.0015)
    bf, sf = (x / 100 for x in _be().signal_fees(sig, fee * 100))     # PR 1: 버전 229↑ 신호는 매수 · 매도 수수료 따로
    fee = sf
    amount_krw = px * sell * rate
    fee_krw = round(amount_krw * fee)
    proceeds = amount_krw - fee_krw
    buy_cost = float(pos.entry_price or hold.purchase_price) * sell * (pos.entry_fx or rate) * (1 + bf)
    pos.quantity = remain
    hold.quantity = max(1, round(hold.quantity - sell, 6))
    u.cash_balance = (u.cash_balance or 0) + proceeds
    db.session.add(T(user_id=u.id, ticker=sig.ticker, name=hold.name or sig.ticker, type="sell", price=px, quantity=sell,
                     currency=pos.currency or "KRW", exchange_rate=rate, fee_krw=fee_krw, amount_krw=round(amount_krw),
                     realized_pnl_krw=round((px - hold.purchase_price) * sell * rate),
                     note=f"[BOT] 초단기 AI 오버나잇 절반 축소 (신호 #{sig.id})"))
    prev = _ev(sig).get("rebalance") or {}
    _set_ev(sig, rebalance={"at": datetime.utcnow().isoformat() + "Z", "kind": "eod_reduce",
                            "sold_qty": sell + int(prev.get("sold_qty") or 0), "remain_qty": remain, "price": px,
                            "fx": rate, "fee": fee,
                            "proceeds_krw": round(proceeds + float(prev.get("proceeds_krw") or 0)),
                            "cost_krw": round(buy_cost + float(prev.get("cost_krw") or 0)),
                            "realized_pnl_krw": round(proceeds - buy_cost + float(prev.get("realized_pnl_krw") or 0))})
    return sell


def run_eod_review(D, market, now, quotes, ctx_fn=None):
    """Stage 1 — 15:10~15:25 KST 거래일 1회. → {"cut", "exit", "reduce", "hold", "ai"} | {"skipped": 사유}."""
    if market != "KR":
        return {"skipped": "not_kr"}
    day = now.date()
    if not (EOD_AI_FROM <= _hm(now) <= EOD_AI_TO) or not market_hours.is_trading_day("KR", day):
        return {"skipped": "window"}
    key = f"scalp_eod_ai:KR:{day.isoformat()}"
    if _flag_done(D, key):
        return {"skipped": "done"}
    out = {"cut": [], "exit": [], "reduce": [], "hold": [], "ai": None}
    try:
        sigs = [s for s in _open_signals(D, "KR") if _ev(s).get("eod_review_day") != day.isoformat()]
        review = []
        for s in sigs:
            ev = _ev(s)
            px = _quote_px(quotes, s.ticker) or float(ev.get("last_px") or 0)
            r = _ret_pct(s.fill_price, px)
            if r is None:
                continue
            hd = trading_days_held("KR", _entry_day(s, ev), day)
            if r <= EOD_LOSS_CUT_PCT:                        # 하드 룰: AI 호출 없이 종가 청산
                _set_ev(s, eod_review_day=day.isoformat(),
                        eod_ai={"date": day.isoformat(), "action": "EXIT_EOD", "rule": "EOD_LOSS_CUT", "ret_pct": r})
                _close_signal(D, s, "AI_RISK_EXIT", "EOD_LOSS_CUT", px, now, hd)
                out["cut"].append(s.ticker)
            else:
                review.append((s, px, r, hd))
        D["db"].session.commit()
        if review:
            ctx = (ctx_fn or eod_context)(D, [x[0] for x in review], quotes, now)
            res = _ai(D, EOD_SYSTEM, ctx, "scalp_eod_review")
            dec = _by_ticker(res, "decisions")
            out["ai"] = bool(dec)
            nq = ((ctx.get("us_leading") or {}).get("NQ=F") or {}).get("chg_pct")
            same = {p["ticker"]: p.get("same_sector_open") for p in ctx.get("positions") or []}
            for s, px, r, hd in review:
                d = dec.get(s.ticker.upper())
                failsafe = d is None
                if failsafe:
                    action, risk, forced = ("EXIT_EOD" if r < FAILSAFE_HOLD_PCT else "HOLD"), None, False
                    ai_action = None
                else:
                    ai_action = str(d.get("action") or "").upper()
                    action = ai_action if ai_action in EOD_ACTIONS else ("EXIT_EOD" if r < FAILSAFE_HOLD_PCT else "HOLD")
                    try:
                        risk = max(0, min(100, int(float(d.get("risk_score")))))
                    except (TypeError, ValueError):
                        risk = None
                    action, forced = eod_guardrail(action, risk, nq, same.get(s.ticker))
                ev = _ev(s)
                if action == "REDUCE_50" and ev.get("eod_reduced"):
                    action = "HOLD"                          # 이미 절반 줄였으면 더 줄이지 않고 본전 스탑 유지
                info = {"date": day.isoformat(), "risk_score": risk, "action": action, "ai_action": ai_action,
                        "forced": forced, "failsafe": failsafe, "ret_pct": r,
                        "bear_case": (d or {}).get("bear_case"), "bull_case": (d or {}).get("bull_case"),
                        "reason_short": (d or {}).get("reason_short") or ("AI 응답 없음 · 수익률 기준 자동 판단" if failsafe else None),
                        "nq_chg_pct": nq}
                _set_ev(s, eod_review_day=day.isoformat(), eod_ai=info)
                if action == "EXIT_EOD":
                    _close_signal(D, s, "AI_RISK_EXIT", "AI_EOD_EXIT", px, now, hd, note=info["reason_short"])
                    out["exit"].append(s.ticker)
                elif action == "REDUCE_50":
                    sold = reduce_half(D, s, px)
                    floor = float(s.fill_price) if px >= float(s.fill_price) else None
                    ev2 = _set_ev(s, eod_reduced=bool(sold) or bool(_ev(s).get("eod_reduced")), eod_reduced_qty=sold,
                                  be_floor=floor or _ev(s).get("be_floor"))
                    if ev2.get("be_floor"):
                        s.stop_price = max(float(s.stop_price or 0), float(ev2["be_floor"]))
                        _set_ev(s, protect_stop=s.stop_price)
                    out["reduce"].append(s.ticker)
                else:
                    out["hold"].append(s.ticker)
            D["db"].session.commit()
    except Exception as e:
        D["db"].session.rollback()
        _be().log(f"[scalp] KR 장 마감 오버나잇 심사 실패: {e}")
        out["error"] = type(e).__name__
    finally:
        _flag_set(D, key, {k: v for k, v in out.items()})
    _be().log(f"[scalp] KR 오버나잇 심사 {out}")
    return out


def run_preopen_triage(market, D=None, now=None, ctx_fn=None):
    """Stage 2 — 08:45~08:58 KST 거래일 1회: 전일 오버나잇 한국 종목의 갭 대응 정책을 evidence preopen_ai 에 기록."""
    D = D or _be().D
    if market != "KR":
        return {"skipped": "not_kr"}
    now = _now(market, now)
    day = now.date()
    if not (PREOPEN_FROM <= _hm(now) <= PREOPEN_TO) or not market_hours.is_trading_day("KR", day):
        return {"skipped": "window"}
    key = f"scalp_preopen_ai:KR:{day.isoformat()}"
    if _flag_done(D, key):
        return {"skipped": "done"}
    out = {"targets": 0, "policies": {}, "ai": None}
    try:
        sigs = [s for s in _open_signals(D, "KR") if (_entry_day(s) or day) < day]
        out["targets"] = len(sigs)
        if sigs:
            res = _ai(D, PREOPEN_SYSTEM, (ctx_fn or preopen_context)(D, sigs, now), "scalp_preopen_triage", max_tokens=700)
            pol = _by_ticker(res, "policies")
            out["ai"] = bool(pol)
            for s in sigs:
                p = pol.get(s.ticker.upper())
                if not p:
                    continue                                  # 정책 없음 → 개장 갭은 기존대로 즉시 손절
                gp = str(p.get("gap_policy") or "").upper()
                if gp not in GAP_POLICIES:
                    continue
                ct = str(p.get("cause_type") or "NONE").upper()
                _set_ev(s, preopen_ai={"date": day.isoformat(), "gap_policy": gp,
                                       "cause_type": ct if ct in ("IDIOSYNCRATIC", "MACRO_SYMPATHY", "NONE") else "NONE",
                                       "reason_short": p.get("reason_short")})
                out["policies"][s.ticker] = gp
            D["db"].session.commit()
    except Exception as e:
        D["db"].session.rollback()
        _be().log(f"[scalp] KR 장전 갭 정책 실패: {e}")
        out["error"] = type(e).__name__
    finally:
        _flag_set(D, key, out)
    return out


def open_gap_guard(ev, entry, px, status, reason, today, mins_open):
    """09:00~09:05 개장 갭 실행 (전일 오버나잇 한국 종목). ev 를 고친다. → (status, reason, note).
    서킷브레이커(-12%↓) → 즉시 STOP_LOSS. WAIT_5M(오늘 정책)이면 5분간 청산 유예 · 저점 기록, 09:05 뒤 손절선 아래 또는
    5분 저점 이탈이면 STOP_LOSS(WAIT_5M_FAILED). EXIT_NOW · 정책 없음은 기존 판정 그대로."""
    day = today.isoformat()
    pa = ev.get("preopen_ai") or {}
    wait = pa.get("date") == day and pa.get("gap_policy") == "WAIT_5M"
    loss = _ret_pct(entry, px)
    in_cool = mins_open is not None and 0 <= mins_open < OPEN_COOL_MIN
    stopped = status in ("STOP_LOSS", "TRAILING_STOP")
    waiting = ev.get("open_5m_day") == day
    if in_cool and (stopped or waiting):
        if loss is not None and loss <= CIRCUIT_PCT:
            return "STOP_LOSS", "CIRCUIT_BREAKER", None
        if wait:
            low = ev.get("open_5m_low") if waiting else None
            ev.update(open_5m_day=day, open_5m_low=round(min(px, low) if low else px, 4), gap_wait=True)
            return None, None, None
        return status, reason, None
    if wait and waiting and mins_open is not None and mins_open >= OPEN_COOL_MIN:
        low = ev.get("open_5m_low")
        if stopped or (low and px < low):
            return "STOP_LOSS", "WAIT_5M_FAILED", pa.get("reason_short")
    return status, reason, None


def overnight_hooks(D, market, now, session, quotes=None, quotes_fn=None):
    """_run_tick 이 부르는 한국 전용 훅: 장전 갭 정책(08:45~08:58) · 장 마감 심사(15:10~15:25). → 청산 · 축소 건수."""
    if market != "KR":
        return 0
    hm = _hm(now)
    if PREOPEN_FROM <= hm <= PREOPEN_TO:
        run_preopen_triage("KR", D, now)
        return 0
    if EOD_AI_FROM <= hm <= EOD_AI_TO:
        if quotes is None:
            tk = [s.ticker for s in _open_signals(D, "KR")]
            quotes = (quotes_fn or _quotes)(tk) if tk else {}
        r = run_eod_review(D, "KR", now, quotes or {})
        return len(r.get("cut") or []) + len(r.get("exit") or []) + len(r.get("reduce") or [])
    return 0
