"""AI 봇 Phase 3 — 공격형 모멘텀 × 장중 돌파 2-Track 분할 진입 (Track A trend_setups ⚡ + Track B 주도 섹터·테마 모멘텀).

· 새 스레드 없음: bot_engine 스케줄러의 장중 5분 체크 맨 끝(보유 손절·익절 · 대기 신호 체결 · 모의 자동 청산 · 종목 알림 다음)에서
  run(market) 을 부르고, 예외는 여기서 모두 삼켜 5분 체크에 영향을 주지 않는다.
· 공격형 모멘텀(aggressive_momentum) 봇만. 균형형 · 안정형 · 기준선 정량은 건드리지 않는다.
· 시간: 한국 09:10 ~ 15:10 KST, 미국 개장 10분 후 ~ 마감 20분 전 (조기폐장일은 market_hours 의 실제 마감 기준).
· 후보 Track A: trend_setups 표(DB)에서 이번 세션 실시간값이 있고(live_at ≥ computed_at) 현재가 > 돌파 기준가(pivot)인 종목.
  후보 Track B(leading_momentum): 오늘의 주도 섹터 Top 2 · 강세 테마 Top 2 소속 중 당일 +3 ~ +9% · 거래량 배수 1.3↑
  (장중 누적 거래량 ÷ 20일 평균 × 경과 비율, 없으면 스크리너 스냅샷 값) · 20일 수익률 > -15%(0 이하는 반등 초입 → 비중 0.35).
  돌파 기준가는 시가 · 전일 고가가 저장돼 있지 않아 전일 종가 × 1.03. Track B 시세는 섹터맵 스냅샷 전체 종목(오늘 data_date 만)에서
  직접 읽어 trend_setups 에 없는 종목도 포착(trend_setups 는 20일 평균 거래량 보강용). 시세는 섹터맵 15분 갱신 · '현시점 갱신'이 채워 둔 값만 쓴다 (여기서 시세를 새로 받지 않음).
· 눌림목 감시(_PULLBACK_WATCH, 메모리): 장중 추격 가드(돌파선 +5% · 전일 +12%)에 걸리면 바로 SKIPPED_GAP 으로 버리지 않고
  고점 · 고점 뒤 저점을 새 시세 틱(live_at 이 바뀐 때)마다 갱신 → ① 정상 구간 복귀(돌파선 ~ +5% · 전일 +12% 이하 · 저점 +0.4%)
  또는 ② 강세 갭업 눌림 재돌파(전일 +15% 이하 · 고점 대비 -1.5 ~ -4.5% 눌림 · 저점 +0.6% 반등)면 35% 비중 · 타이트 손절로 진입.
  진입 시간 창이 끝나면(마감 후 첫 체크) 끝내 못 들어간 종목만 하루 1건 SKIPPED_GAP 기록. 재시작하면 감시는 비워진다.
· 쏠림 차단: 장중 진입은 같은 섹터 · 같은 세부 테마당 하루 1종목.
· 방어선 (Phase 1 · 2 와 같은 기준):
  당일 중복 진입 차단(대기 · 보유 · 최근 24시간 신호 · 오늘 체결 · 최근 갭 기각) → 최소 거래대금(전일 종가 × 20일 평균 거래량) →
  실적 블랙아웃 D-3 ~ D+1 → 매크로 Risk-Off 강화(국면 점수 ≤ -5 신규 보류, 신뢰도 85↑) → 최대 보유 종목 수 →
  같은 섹터 · 테마 하루 1종목 → 손절·목표(plan_levels) · 손익비 → 장중 추격 가드(돌파선 +5% · 전일 +12% 초과 → 눌림목 감시) →
  AI(3일 안 평가 재사용, 없으면 신규 — 장중 하루 10회 · 전체 AI_DAILY_BUDGET 안, 신규 직전에만 뉴스 헤드라인 최대 5건 · 2.5초 제한)
  → 신호 ACTIVE(현재가 체결) →
  봇 계좌 동기화(bot_trader: 섹터 30% · 국면 현금 버퍼 · 비중 size_mult 0.5 / 0.35).
· 기록: ai_signals.evidence_json 의 entry_source='intraday_breakout' · entry_mode('intraday_breakout' | 'intraday_pullback') ·
  track('trend_setup' | 'leading_momentum') · size_mult(0.5, 눌림 재돌파 · 당일 +8% 초과 0.35) · 눌림이면 pullback{고점 · 저점 · 눌림 %}.
"""
from __future__ import annotations

import json
import os
from datetime import date, datetime, timedelta, timezone

import bots.bot_risk as bot_risk
import market.market_regime as market_regime

STRATEGY = "aggressive_momentum"
SOURCE = "intraday_breakout"
SIZE_MULT = 0.5
SIZE_MULT_REDUCED = 0.35          # 눌림 재돌파 · 당일 +8% 초과 진입은 비중 축소
HOT_DAY_GAIN = 0.08
MODE_BREAKOUT, MODE_PULLBACK = "intraday_breakout", "intraday_pullback"
TRACK_A, TRACK_B = "trend_setup", "leading_momentum"
TAG = "⚡ 장중 돌파"
PB_TAG = "⚡ 눌림 재돌파"
# 눌림목 감시 → 재진입 트리거
PB_MAX_ABOVE_PIVOT, PB_MAX_DAY, PB_REBOUND = 0.05, 0.12, 1.004          # ① 정상 구간 복귀
PB_STRONG_MAX_DAY, PB_DIP_SHALLOW, PB_DIP_DEEP, PB_STRONG_REBOUND = 0.15, 0.985, 0.955, 1.006   # ② 강세 갭업 눌림 재돌파
PB_STOP_ENTRY, PB_STOP_LOW = 0.96, 0.99     # 눌림 재진입 손절 = max(기존, 진입가 -4%, 눌림 저점 -1%)
WATCH_MAX = 40                    # 시장별 감시 종목 상한 (메모리 보호)
# Track B — 주도 섹터 · 테마 모멘텀
TB_CHG_MIN, TB_CHG_MAX, TB_VOL_MIN, TB_PIVOT_MULT, TB_MAX = 3.0, 9.0, 1.3, 1.03, 6
TB_RET20_MIN = -15.0             # 동반 상승 60%↑ 주도 섹터 · 강세 테마 소속이면 20일 -15% 초과까지 허용 (조정 후 반등 초입, 비중 0.35)
TB_LEAD_ADV_MIN = 60.0
TB_SCORE_FLOOR, TB_SCORE_CAP = 65, 85   # Track B 정렬 · 신뢰도용 점수 바닥 · 상한 (주도 섹터 +6 / 강세 테마 +4 가산 후)
_PULLBACK_WATCH = {}              # {(market, ticker): {peak_price, min_after_peak, last_live_at, pivot, ref_price, candidate, registered_at, ...}}
AI_REUSE_DAYS = 3
NEWS_MAX = 5                      # 신규 AI 평가에 넣는 뉴스 헤드라인 최대 개수 (배치와 같은 형식)
MAX_CANDIDATES = 12               # 한 번(5분)에 볼 후보 상한 (점수순)
LEADING_TODAY_BONUS = 6           # 오늘의 주도 섹터 Top 2 소속 돌파 → 후보 정렬 점수 +6 (DB 점수 · 신뢰도 계산은 그대로)
KR_WINDOW = ((9, 10), (15, 10))   # 한국 장중 진입 허용 시각
US_OPEN_DELAY, US_CLOSE_GUARD = 10, 20     # 미국: 개장 10분 후 ~ 마감 20분 전


def news_timeout():
    try:
        return max(0.1, float(os.environ.get("BOT_INTRADAY_NEWS_TIMEOUT", "4")))
    except ValueError:
        return 4.0


def ai_cap():
    try:
        return max(0, int(os.environ.get("BOT_INTRADAY_AI_CAP", "15")))
    except ValueError:
        return 15


def _be():
    import bots.bot_engine as bot_engine
    return bot_engine


def is_intraday(sig):
    """신호가 장중 돌파 진입인지 (evidence_json 의 entry_source)."""
    raw = getattr(sig, "evidence_json", None)
    if not raw or SOURCE not in raw:
        return False
    try:
        return (json.loads(raw) or {}).get("entry_source") == SOURCE
    except (ValueError, TypeError):
        return False


def size_mult(sig):
    """장중 진입 비중 배수: evidence_json.size_mult 우선(0~1), 없으면 0.5. 장중 진입이 아니면 1.0."""
    if not is_intraday(sig):
        return 1.0
    try:
        v = float((json.loads(sig.evidence_json) or {}).get("size_mult"))
    except (TypeError, ValueError):
        return SIZE_MULT
    return v if 0 < v <= 1 else SIZE_MULT


def entry_size(mode, day_gain, rebound=False):
    """눌림 재돌파 · 당일 +8% 초과 · Track B 반등 초입(20일 수익률 ≤ 0) → 0.35, 그 밖의 장중 돌파 → 0.5."""
    if rebound or mode == MODE_PULLBACK or (day_gain is not None and day_gain > HOT_DAY_GAIN):
        return SIZE_MULT_REDUCED
    return SIZE_MULT


# ── 눌림목 감시 (메모리) ─────────────────────────────────────────────────────────
def watch_update(w, price, live_at):
    """새 시세 틱(live_at 이 바뀐 때)만 고점 · 고점 뒤 저점 갱신 → True. 같은 live_at(중복 틱) · 값 없음 → False."""
    if not price or live_at is None or live_at == w.get("last_live_at"):
        return False
    w["last_live_at"], w["price"] = live_at, float(price)
    if price > w["peak_price"]:
        w["peak_price"] = w["min_after_peak"] = float(price)
    elif price < w["min_after_peak"]:
        w["min_after_peak"] = float(price)
    return True


def pullback_trigger(w, price):
    """→ ('normal' | 'strong' | None, info). ① 정상 구간 복귀 ② 강세 갭업 눌림 재돌파."""
    pivot, ref, peak, low = w.get("pivot"), w.get("ref_price"), w["peak_price"], w["min_after_peak"]
    day = (price / ref - 1) if ref else None
    info = {"peak_price": round(peak, 4), "min_after_peak": round(low, 4),
            "pullback_pct": round((low / peak - 1) * 100, 2) if peak else None,
            "rebound_pct": round((price / low - 1) * 100, 2) if low else None,
            "day_gain_pct": round(day * 100, 2) if day is not None else None}
    if (pivot and pivot < price <= pivot * (1 + PB_MAX_ABOVE_PIVOT) and (day is None or day <= PB_MAX_DAY)
            and price > low * PB_REBOUND):
        return "normal", info
    if (day is not None and day <= PB_STRONG_MAX_DAY and peak * PB_DIP_DEEP <= low <= peak * PB_DIP_SHALLOW
            and price >= low * PB_STRONG_REBOUND):
        return "strong", info
    return None, info


def _live_quotes(market, tickers):
    """trend_setups 에 저장된 이번 세션 실시간값 → {ticker: {price, live_at, change_pct}} (DB 만)."""
    be = _be()
    M = be.D.get("TrendSetup")
    if M is None or not tickers:
        return {}
    out = {}
    for r in M.query.filter(M.market == market, M.ticker.in_(list(tickers)), M.live_price.isnot(None), M.live_at.isnot(None)).all():
        if r.computed_at and r.live_at >= r.computed_at:
            out[r.ticker] = {"price": float(r.live_price), "live_at": r.live_at, "change_pct": r.live_change_pct}
    return out


def refresh_watch(market, quotes=None):
    """감시 종목 시세 갱신. 새 틱이 들어온 항목만 fresh=True → [fresh 티커]."""
    keys = [k for k in _PULLBACK_WATCH if k[0] == market]
    for k in keys:
        _PULLBACK_WATCH[k]["fresh"] = False
    if not keys:
        return []
    quotes = _live_quotes(market, [k[1] for k in keys]) if quotes is None else quotes
    fresh = []
    for k in keys:
        q = quotes.get(k[1])
        if q and watch_update(_PULLBACK_WATCH[k], q["price"], q["live_at"]):
            _PULLBACK_WATCH[k]["fresh"] = True
            fresh.append(k[1])
    return fresh


def flush_watch(market, before=None):
    """끝내 진입하지 못한 감시 종목 → 하루 1건 SKIPPED_GAP 기록 후 큐에서 제거.
    before 를 주면 그 날짜보다 이전에 등록된 것만(다음 날 남은 찌꺼기). → 기록 건수"""
    be = _be()
    S, db = be.D["AiSignal"], be.D["db"]
    n = 0
    for k in [k for k, w in _PULLBACK_WATCH.items() if k[0] == market and (before is None or w["day"] < before)]:
        w = _PULLBACK_WATCH.pop(k)
        try:
            day = w["day"]
            dup = S.query.filter(S.strategy_key == STRATEGY, S.ticker == k[1], S.status == "SKIPPED_GAP",
                                 S.signal_date == day).first()
            if dup is not None:
                continue
            ev = dict(w["ev"], pullback_watch={"peak_price": round(w["peak_price"], 4), "min_after_peak": round(w["min_after_peak"], 4),
                                               "last_price": w.get("price"), "registered_at": str(w["registered_at"])})
            base = dict(w["base"], signal_date=day)
            sig = S(**base, confidence=None, reason=f"{TAG} · 갭 과열 → 눌림목 감시 후 미진입",
                    evidence_json=json.dumps(ev, ensure_ascii=False, default=str), status="SKIPPED_GAP",
                    status_reason=f"{w['why']} → 장 마감까지 눌림목 재진입 조건 미충족 (고점 {w['peak_price']:,.2f} · 눌림 저점 {w['min_after_peak']:,.2f})"[:200])
            db.session.add(sig)
            db.session.commit()
            n += 1
            be.log(f"[intraday] {market} {k[1]} 눌림목 감시 종료 → SKIPPED_GAP 1건")
        except Exception as e:
            db.session.rollback()
            be.log(f"[intraday] {market} {k[1]} 감시 종료 기록 실패: {e}")
    return n


# ── 쏠림 차단: 같은 섹터 · 같은 세부 테마 하루 1종목 ───────────────────────────────────
def groups_of(ticker, market):
    """→ (섹터 키 | None, [세부 테마 id]). '기타' 섹터는 묶지 않는다."""
    so = market_regime.sector_of(ticker)
    sec = so[1] if (so and so[0] == market and so[1] not in ("etc",)) else None
    t = (ticker or "").upper()
    ths = [th["id"] for th in market_regime.themes_for(market) if t in [x.upper() for x in th.get("tickers") or []]]
    return sec, ths


def today_groups(market, today):
    """오늘 장중 진입(체결)한 신호들의 섹터 · 테마 집합."""
    be = _be()
    S = be.D["AiSignal"]
    secs, ths = set(), set()
    for s in S.query.filter(S.strategy_key == STRATEGY, S.market == market, S.signal_date == today,
                            S.status.notin_(list(be.UNFILLED_STATUSES)), S.evidence_json.like(f"%{SOURCE}%")).all():
        if not is_intraday(s):
            continue
        sec, th = groups_of(s.ticker, market)
        if sec:
            secs.add(sec)
        ths.update(th)
    return secs, ths


# ── 시간 가드 ────────────────────────────────────────────────────────────────
def window_ok(market, now=None):
    """한국 09:10 ~ 15:10, 미국 정규장 개장 10분 후 ~ 마감 20분 전. 휴장 · 주말이면 False."""
    import market.market_hours as market_hours
    be = _be()
    now = (now or datetime.now(be._tz(market))).astimezone(be._tz(market))
    win = market_hours.session_window(market, now.date())
    if not win:
        return False
    hm = now.hour * 60 + now.minute
    if market == "KR":
        lo, hi = KR_WINDOW[0][0] * 60 + KR_WINDOW[0][1], KR_WINDOW[1][0] * 60 + KR_WINDOW[1][1]
        o, c = win[0][0] * 60 + win[0][1], win[1][0] * 60 + win[1][1]
        lo, hi = max(lo, o + 10), min(hi, c - 20)           # 연초 10:00 개장 · 수능일 등 늦은 개장도 맞춰 줄임
    else:
        lo = win[0][0] * 60 + win[0][1] + US_OPEN_DELAY
        hi = win[1][0] * 60 + win[1][1] - US_CLOSE_GUARD
    return lo <= hm < hi


# ── 후보 (trend_setups, DB 만) ─────────────────────────────────────────────────────
def _leading_today(market):
    """오늘의 주도 섹터 Top 2 (섹터맵 스냅샷 groups + 스크리너 스냅샷에 저장된 거래량 배수 — 메모리 · DB 만, 외부 호출 0).
    섹터맵이 없거나 오류면 [] (장중 돌파 루프는 그대로)."""
    be = _be()
    try:
        import market.sector_map as sector_map
        snap = sector_map.get(market)
        groups = (snap or {}).get("groups") or []
        # 장 초반 첫 갱신 전에는 전일 스냅샷이라 오늘의 주도 섹터가 아님 → 가산 없이
        if not snap or snap.get("data_date") != str(datetime.now(be._tz(market)).date()):
            return []
        if not groups:
            return []
        vols = {}
        Snap = be.D.get("ScreenerSnapshot")
        if Snap is not None:
            vols = dict(be.D["db"].session.query(Snap.ticker, Snap.volume_ratio)
                        .filter(Snap.market == market, Snap.volume_ratio.isnot(None)).all())
        return market_regime.today_leading_sectors(groups, vols) or []
    except Exception as e:
        try:
            be.D["db"].session.rollback()
        except Exception:
            pass
        be.log(f"[intraday] {market} 오늘의 주도 섹터 조회 실패 → 가산 없이 진행: {e}")
        return []


def candidates(market, limit=MAX_CANDIDATES):
    """trend_setups 에서 지금 ⚡ 장중 돌파인 종목. 오늘의 주도 섹터 Top 2 소속이면 정렬 점수 +6(eff_score, DB 점수는 그대로).
    200건 중 돌파 조건을 통과한 후보를 모두 모은 뒤 eff_score → total_score 순 상위 limit.
    → [{ticker, name, prev_close, price, pivot, avg_volume20, total_score, eff_score, leading_today, ...}]"""
    be = _be()
    M = be.D.get("TrendSetup")
    if M is None:
        return []
    rows = (M.query.filter(M.market == market, M.pivot.isnot(None), M.live_price.isnot(None), M.live_at.isnot(None))
            .order_by(M.total_score.desc()).limit(200).all())
    hits = [r for r in rows if r.computed_at and r.live_at >= r.computed_at and r.live_price > r.pivot]
    lead = {x["sector"]: x for x in (_leading_today(market) if hits else [])}
    out = []
    for r in hits:
        so = market_regime.sector_of(r.ticker)
        li = lead.get(so[1]) if (so and so[0] == market) else None
        base = r.total_score or 0
        out.append({"ticker": r.ticker, "name": r.name or r.ticker, "prev_close": r.price, "price": float(r.live_price),
                    "pivot": r.pivot, "pivot_kind": r.pivot_kind, "avg_volume20": r.avg_volume20,
                    "total_score": base, "eff_score": min(100, base + LEADING_TODAY_BONUS) if li else base,
                    "leading_today": li, "live_at": r.live_at, "momentum_score": r.momentum_score, "fund_score": r.fund_score,
                    "change_pct": r.live_change_pct, "high52": r.high52, "track": TRACK_A,
                    "breakout_at": r.breakout_at.isoformat() + "Z" if r.breakout_at else None})
    out.sort(key=lambda c: (-c["eff_score"], -c["total_score"]))
    return out[:limit]


def _parse_utc(v):
    """섹터맵 updated_at('…Z' ISO 문자열) → naive UTC datetime | None. datetime 이면 그대로."""
    if v is None or isinstance(v, datetime):
        return v
    try:
        d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        return d.astimezone(timezone.utc).replace(tzinfo=None) if d.tzinfo else d
    except Exception:
        return None


def leading_momentum_candidates(market, exclude=(), limit=TB_MAX, lead=None, themes=None, now=None):
    """Track B: 오늘의 주도 섹터 Top 2 · 강세 테마 Top 2 소속 중 당일 +3 ~ +9% · 거래량 배수 1.3↑ · 20일 수익률 > -15%.
    20일 수익률 0 이하(조정 후 반등 초입)는 동반 상승 60%↑ 주도 섹터 또는 강세 테마 소속일 때만 · 진입 비중 0.35(rebound_entry).
    시세는 홈 섹터맵 스냅샷(sector_map.get — 전체 유니버스 실시간 price · change_pct · volume)에서 직접 읽는다(전날 trend_setups 에
    없던 종목도 포착). 스냅샷이 없거나 data_date 가 오늘이 아니면 [] (전일 값으로 오진입 방지).
    + screener_snapshots(ret20 · volume_ratio · 펀더멘털 · 추세 점수 · 52주 고가) + trend_setups 는 있으면 보강만(avg_volume20 · 점수).
    DB · 메모리만, 외부 호출 0.
    거래량 배수: 당일 누적 거래량 ÷ (20일 평균 × 정규장 경과 비율, 최소 0.1) → 20일 평균이 없으면 스냅샷 volume_ratio.
    돌파 기준가: 시가 · 전일 고가가 저장돼 있지 않아 전일 종가 × 1.03 (당일 +8.15% 까지는 돌파선 +5% 가드 안)."""
    be = _be()
    M, Snap = be.D.get("TrendSetup"), be.D.get("ScreenerSnapshot")
    try:
        import market.sector_map as sector_map
        snap = sector_map.get(market)
    except Exception:
        snap = None
    tz = be._tz(market)
    today = (now.astimezone(tz) if now is not None else datetime.now(tz)).date()
    if not snap or snap.get("data_date") != str(today):
        return []
    lead = _leading_today(market) if lead is None else lead
    if themes is None:
        try:
            themes = market_regime.get_leading_themes(market) or []
        except Exception:
            themes = []
    secs = {x["sector"]: x for x in lead or []}
    th_by = market_regime.theme_by_ticker(themes)
    want = set(th_by)
    if secs:
        for t, (mk, sec) in market_regime._universe()[0].items():
            if mk == market and sec in secs:
                want.add(t)
    want -= {x.upper() for x in exclude}
    if not want:
        return []
    mem = {}
    for g in snap.get("groups") or []:
        for m in g.get("members") or []:
            t = (m.get("ticker") or "").upper()
            if t in want and m.get("price") and m.get("change_pct") is not None:
                mem[t] = m
    if not mem:
        return []
    snaps, tsr = {}, {}
    if Snap is not None:
        snaps = {r.ticker.upper(): r for r in Snap.query.filter(Snap.ticker.in_(list(mem))).all()}
    if M is not None:                                     # 보강용(선택) — 행이 없어도 후보에서 빼지 않는다
        tsr = {r.ticker.upper(): r for r in M.query.filter(M.market == market, M.ticker.in_(list(mem))).all()}
    import screening.trend_setups as trend_setups
    prog = trend_setups.session_progress(market)
    live_at = _parse_utc(snap.get("updated_at"))
    out = []
    for t, m in mem.items():
        chg = float(m["change_pct"])
        if not (TB_CHG_MIN <= chg <= TB_CHG_MAX):
            continue
        sn, r = snaps.get(t), tsr.get(t)
        ret20 = sn.ret20 if sn is not None else None
        so = market_regime.sector_of(t)
        li = secs.get(so[1]) if (so and so[0] == market) else None
        th = th_by.get(t)
        if ret20 is None or ret20 <= TB_RET20_MIN:
            continue
        if ret20 <= 0:
            # 조정 후 반등: 동반 상승 60%↑ 오늘의 주도 섹터(adv_ratio %) 또는 강세 테마(20일 상승 60%↑ 조건으로 뽑힘) 소속만
            lead_ok = li is not None and (li.get("adv_ratio") is None or float(li["adv_ratio"]) >= TB_LEAD_ADV_MIN)
            if not (lead_ok or th):
                continue
        avg20 = r.avg_volume20 if r is not None else None
        vol = m.get("volume")
        vr, vsrc = None, None
        if vol and avg20:
            vr, vsrc = vol / (avg20 * max(0.1, prog if prog is not None else 1.0)), "intraday"
        elif sn is not None and sn.volume_ratio is not None:
            vr, vsrc = sn.volume_ratio, "snapshot"
        if vr is None or vr < TB_VOL_MIN:
            continue
        price = float(m["price"])
        prev = price / (1 + chg / 100)                       # 섹터맵 등락률과 같은 전일 종가 (한국은 KRX 공식값 기준 등락률)
        base = (r.total_score if r is not None and r.total_score is not None
                else (sn.trend_score if sn is not None and sn.trend_score is not None else 0)) or 0
        # 반등 초입은 추세 점수가 낮게 나와 신뢰도 식(0.4 × 점수)에서 수학적으로 막힌다 → 바닥 65 + 주도 섹터 +6 / 강세 테마 +4, 상한 85
        base = min(TB_SCORE_CAP, max(base, TB_SCORE_FLOOR) + (6 if li else (4 if th else 0)))
        fund = sn.fundamental_score if sn is not None and sn.fundamental_score is not None else (r.fund_score if r is not None else None)
        mom = r.momentum_score if r is not None and r.momentum_score is not None else (sn.momentum_score if sn is not None else None)
        hi52 = sn.high52 if sn is not None and sn.high52 is not None else (r.high52 if r is not None else None)
        out.append({"ticker": t, "name": m.get("name") or (sn.name if sn is not None else None) or t,
                    "prev_close": round(prev, 4), "price": price,
                    "pivot": round(prev * TB_PIVOT_MULT, 4), "pivot_kind": "전일 종가 +3%", "avg_volume20": avg20,
                    "day_volume": vol, "day_turnover": round(vol * price) if vol else None,
                    "total_score": base, "eff_score": base, "leading_today": li,
                    "leading_theme": {"id": th["id"], "name": th["name"]} if th else None,
                    "live_at": live_at, "momentum_score": mom, "fund_score": fund,
                    "change_pct": chg, "high52": hi52, "track": TRACK_B, "vol_ratio": round(vr, 2), "vol_src": vsrc,
                    "ret20": ret20, "rebound_entry": ret20 <= 0, "breakout_at": None, "in_trend_setups": r is not None})
    out.sort(key=lambda c: (-c["vol_ratio"], -c["total_score"]))
    return out[:limit]


# ── 당일 중복 진입 ─────────────────────────────────────────────────────────────
def blocked_today(ticker, today, now_utc=None):
    """대기·보유 중 · 최근 24시간 안 신호(배치 · 장중) · 오늘 체결 · 체결 전 기각 → 사유 | None.
    SKIPPED_GAP(갭 과열 보류)는 당일만 차단 — 다음 거래일에 다시 돌파하면 새로 검토한다(24시간 규칙도 적용 안 함).
    그 밖의 체결 전 기각(CANCELLED 등)은 최근 4일 차단 유지."""
    be = _be()
    S = be.D["AiSignal"]
    now_utc = now_utc or datetime.utcnow()
    for s in S.query.filter(S.strategy_key == STRATEGY, S.ticker == ticker).order_by(S.id.desc()).limit(20).all():
        if s.status in ("PENDING", "ACTIVE"):
            return "이미 대기 · 보유 중"
        if s.status == "SKIPPED_GAP":
            if s.signal_date and s.signal_date >= today:
                return "오늘 SKIPPED_GAP 기각"
            continue
        if s.created_at and s.created_at >= now_utc - timedelta(hours=24):
            return "오늘 이미 신호 있음"
        if s.filled_date and s.filled_date >= today:
            return "오늘 이미 체결"
        if s.status in be.UNFILLED_STATUSES and s.signal_date and s.signal_date >= today - timedelta(days=4):
            return f"최근 {s.status} 기각"
    return None


# ── 1회 정리: 구버전 갭 가드로 대량 기각된 2026-12-03 장중 돌파 SKIPPED_GAP ──────────────────
LEGACY_GAP_FLAG = "cleanup:intraday_legacy_gap_20261203"
LEGACY_GAP_DATE = date(2026, 12, 3)


def _is_legacy_gap_row(s):
    try:
        ev = json.loads(s.evidence_json or "{}")
    except Exception:
        return False
    if not isinstance(ev, dict) or ev.get("entry_source") != SOURCE:
        return False
    g = ev.get("gap")
    return isinstance(g, dict) and "pivot_gap_pct" not in g


def cleanup_legacy_gap_skips():
    """앱 시작 때 1번: 공격형 · SKIPPED_GAP · 2026-12-03 · 장중 돌파 · evidence gap 에 pivot_gap_pct 없음(구버전) 행만 삭제.
    완료 플래그(ai_cache)가 있으면 아무것도 안 함. → 삭제 건수 | None(이미 완료) · 실패해도 예외를 밖으로 내지 않음."""
    be = _be()
    db = be.D["db"]
    try:
        if be.D["ai_cache"].get(LEGACY_GAP_FLAG, use_mem=False):
            return None
        S = be.D["AiSignal"]
        rows = S.query.filter(S.strategy_key == STRATEGY, S.status == "SKIPPED_GAP",
                              S.signal_date == LEGACY_GAP_DATE).all()
        ids = [s.id for s in rows if _is_legacy_gap_row(s)]
        if ids:
            P = be.D.get("BotPosition")
            if P is not None:
                P.query.filter(P.signal_id.in_(ids)).delete(synchronize_session=False)
            S.query.filter(S.id.in_(ids)).delete(synchronize_session=False)
        db.session.commit()
        be.D["ai_cache"].put(LEGACY_GAP_FLAG, None, "cleanup", {"deleted": len(ids), "at": datetime.utcnow().isoformat()},
                             None, 3650 * 86400, use_mem=False)
        be.log(f"[intraday] 구버전 장중 돌파 SKIPPED_GAP 1회 정리: {len(ids)}건 삭제 ({LEGACY_GAP_DATE})")
        return len(ids)
    except Exception as e:
        try:
            db.session.rollback()
        except Exception:
            pass
        try:
            be.log(f"[intraday] 구버전 SKIPPED_GAP 정리 실패(무시): {e}")
        except Exception:
            pass
        return 0


# ── AI 평가 (3일 재사용 · 장중 하루 10회) ────────────────────────────────────────────
def market_of_ticker(ticker):
    return "KR" if (ticker or "").upper().endswith((".KS", ".KQ")) else "US"


def _cap_key(market, day):
    """장중 AI 하루 상한 카운터 키 — 시장별 독립 (새벽 미국장이 오전 한국장 몫을 쓰지 않게). day 는 그 시장 현지 거래일."""
    return f"bot_ai_intraday:{market}:{day.isoformat()}"


def intraday_ai_used(market, day):
    be = _be()
    hit = be.D["ai_cache"].get(_cap_key(market, day), use_mem=False)
    return int((hit[0] or {}).get("n", 0)) if hit else 0


def _intraday_ai_add(market, day):
    be = _be()
    n = intraday_ai_used(market, day) + 1
    be.D["ai_cache"].put(_cap_key(market, day), None, "bot_ai_budget", {"n": n}, None, 3 * 86400, use_mem=False)
    return n


def recent_assessment(ticker, today, days=AI_REUSE_DAYS):
    """최근 days 일 안(오늘 포함) ai_stock_assessments → 가장 최근 1건 | None (신규 AI 호출 없음)."""
    be = _be()
    A = be.D["AiStockAssessment"]
    return (A.query.filter(A.ticker == ticker, A.as_of >= today - timedelta(days=days))
            .order_by(A.as_of.desc(), A.id.desc()).first())


def fetch_news(ticker, timeout=None):
    """신규 AI 평가 직전에만: 헤드라인 최대 5건을 최대 timeout 초(기본 4)만 기다린다.
    · 한국: 기존 뉴스 헬퍼(bot_engine._news_for — 네이버)
    · 미국: 번역 단계 없이 yfinance 원문(app.fetch_news 의 title_orig)을 그대로 — 영문 헤드라인을 프롬프트에 넣는다
    시간 초과 · 실패 · 빈 결과는 모두 [] (예외 없음 → 공시·내부자 요약만으로 평가 진행).
    늦은 호출은 기다리지 않는다: 작업 스레드는 이 호출 하나만 하고 끝나면 사라진다 (상주 스레드 아님)."""
    import concurrent.futures as cf
    be = _be()
    app = be.D.get("app")

    us = not (ticker or "").upper().endswith((".KS", ".KQ"))

    def get():
        if us:
            return us_headlines_raw(ticker)
        return be._news_for(ticker)

    def job():
        if app is None:
            return get()
        with app.app_context():                         # 뉴스 헬퍼가 캐시(DB)를 쓰는 경로가 있어 앱 컨텍스트 안에서
            try:
                return get()
            finally:
                try:
                    be.D["db"].session.remove()
                except Exception:
                    pass

    ex = cf.ThreadPoolExecutor(max_workers=1, thread_name_prefix="intraday-news")
    try:
        got = ex.submit(job).result(timeout=timeout if timeout is not None else news_timeout())
        return [n for n in (got or []) if isinstance(n, dict) and (n.get("title") or n.get("title_orig"))][:NEWS_MAX]
    except Exception:
        return []
    finally:
        ex.shutdown(wait=False, cancel_futures=True)     # 시간 초과여도 여기서 기다리지 않음


def us_headlines_raw(ticker):
    """미국 종목 영문 원문 헤드라인 (번역 없음). 기존 app.fetch_news(yfinance) 를 쓰되 제목은 원문(title_orig)으로 고정."""
    be = _be()
    fn = be.D.get("fetch_news_raw")
    if fn is None:
        import yfinance as yf
        rows = be.D["fetch_news"](yf.Ticker(ticker)) or []
    else:
        rows = fn(ticker) or []
    out = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        t = r.get("title_orig") or r.get("title")
        if t:
            out.append({"title": t, "title_orig": t, "desc": r.get("desc") or "", "lang": "en"})
    return out


def assess(c, today, macro_line, kst_day, stats):
    """3일 안 평가 재사용(뉴스 · 공시 조회도 하지 않음) → 없으면 시장별 장중 캡(15, 시장 현지 날짜 today 기준) · 전체 예산(60, KST) 안에서만 신규 1회.
    신규일 때만 뉴스 헤드라인(최대 5건, 2.5초 제한) + 최근 14일 공시·내부자를 넣는다. → 평가 | None"""
    be = _be()
    a = recent_assessment(c["ticker"], today)
    if a is not None:
        stats["ai_reused"] += 1
        return a
    market = c.get("market") or market_of_ticker(c["ticker"])
    if intraday_ai_used(market, today) >= ai_cap():
        stats["ai_capped"] += 1
        return None
    if be._budget_used(kst_day) >= be.ai_budget_limit():
        stats["ai_capped"] += 1
        return None
    disc = []
    if be.D.get("recent_disclosures"):
        try:
            disc = be.D["recent_disclosures"](c["ticker"]) or []
        except Exception:
            be.D["db"].session.rollback()
    x = {"close": c["price"], "chg_pct": c.get("change_pct"), "rsi": None, "vol_ratio": None, "above_cloud": None, "bb_pos": None}
    fund = {"fund_score": c.get("fund_score")}
    news = fetch_news(c["ticker"])                  # 신규 AI 호출 직전에만 (미국은 영문 원문, 실패 · 시간 초과면 [] → 공시·내부자만)
    stats["news"] = stats.get("news", 0) + len(news)
    _intraday_ai_add(market, today)                 # 호출 전에 센다 (실패해도 캡은 지킴)
    stats["ai_new"] += 1
    tl = be.theme_line(c["ticker"])               # 소속 테마 뉴스 급증 1줄 (DB 캐시만)
    if tl:
        macro_line = f"{macro_line} · {tl}" if macro_line else tl
    # 오늘의 주도 섹터 소속이면 1줄 — 개별 종목 반짝 돌파와 섹터 동반 수급 돌파를 구분하게
    ll = market_regime.today_leading_line(c.get("market") or market_of_ticker(c["ticker"]), c.get("leading_today"))
    if ll:
        macro_line = f"{macro_line} · {ll}" if macro_line else ll
    return be.get_or_create_assessment(c["ticker"], c["name"], today, x, fund, news, macro_line, disc)


# ── 본체 ──────────────────────────────────────────────────────────────────────
# 시장별 마지막 장중 체크 요약 (진단용 · 메모리만, 재시작하면 비워짐) — /api/ai-bots/overview `intraday_status`
_LAST_RUN = {}
LAST_REJECTED_MAX = 10


def _remember(market, now, stats):
    rej = stats.get("rejected") or {}
    _LAST_RUN[market] = {
        "at": (now.isoformat() if hasattr(now, "isoformat") else now), "market": market,
        "candidates": stats.get("candidates", 0), "entered": list(stats.get("entered") or []),
        "watching": sorted(t for (mk, t) in _PULLBACK_WATCH if mk == market),
        "pullback_entered": list(stats.get("pullback_entered") or []),
        "rejected": [{"ticker": t, "reason": w} for t, w in list(rej.items())[:LAST_REJECTED_MAX]],
        "rejected_total": len(rej),
        "ai_new": stats.get("ai_new", 0), "ai_reused": stats.get("ai_reused", 0), "ai_capped": stats.get("ai_capped", 0),
        "trend_blocked": stats.get("trend_blocked", 0), "trend_bonus": stats.get("trend_bonus", 0)}


def last_status(market=None):
    """마지막 장중 체크 요약 {시장: {...}} (market 을 주면 그 시장 것만 | None)."""
    if market:
        v = _LAST_RUN.get(market)
        return json.loads(json.dumps(v, default=str)) if v else None
    return json.loads(json.dumps(_LAST_RUN, default=str))


def run(market, now=None, cands=None, macro=None, quotes=None):
    """장중 5분 체크 말미 훅. 예외는 삼키고 요약만 돌려준다 (5분 손절·익절 체크와 격리)."""
    be = _be()
    try:
        res = _run(market, now, cands, macro, quotes)
        if isinstance(res, dict) and "candidates" in res:       # 시간 밖 · 비활성은 직전 기록 유지
            _remember(market, now or datetime.now(be._tz(market)), res)
        return res
    except Exception as e:
        try:
            be.D["db"].session.rollback()
        except Exception:
            pass
        be.log(f"[intraday] {market} 장중 돌파 진입 오류 (무시): {str(e)[:160]}")
        return {"error": str(e)[:200]}


_TREND_KEYS = ("trend_blocked", "trend_bonus", "trend_entry", "trend_state", "trend_days")


def apply_trend(market, cands):
    """추세 3상태 연동 (공격형): 하락 임박은 trend_blocked 표시, 상승 임박 · 상승 지속 D+15 이내는 eff_score +5 후
    Track A 는 eff_score → total_score, Track B 는 원래 순서(거래량 배수) 안에서 가산 종목 먼저(안정 정렬).
    상태 자료가 없으면 후보 그대로. → (후보, 상태 맵)"""
    be = _be()
    tmap = be.trend_state_map(market)
    if not tmap:
        return cands, tmap
    out = []
    for c in cands:
        # 눌림목 감시에서 되살린 후보는 지난 회차 표시가 남아 있을 수 있어 원래 값으로 되돌린 뒤 다시 판정
        c = {k: v for k, v in c.items() if k not in _TREND_KEYS}
        if "eff_base" in c:
            c["eff_score"] = c.pop("eff_base")
        ts = tmap.get(c["ticker"])
        blocked, tb, label = be.trend_policy(STRATEGY, ts)
        if blocked:
            c = dict(c, trend_blocked=True, trend_state=ts[0], trend_days=ts[1])
        elif tb:
            base = c.get("eff_score") if c.get("eff_score") is not None else (c.get("total_score") or 0)
            c = dict(c, eff_base=c.get("eff_score"), eff_score=base + tb, trend_bonus=tb, trend_entry=label,
                     trend_state=ts[0], trend_days=ts[1])
        out.append(c)
    a = [c for c in out if (c.get("track") or TRACK_A) == TRACK_A and not c.get("_watch")]
    b = [c for c in out if c.get("track") == TRACK_B and not c.get("_watch")]
    rest = [c for c in out if c not in a and c not in b]
    a.sort(key=lambda c: (-(c.get("eff_score") or 0), -(c.get("total_score") or 0)))
    b.sort(key=lambda c: -(c.get("trend_bonus") or 0))
    n_b = sum(1 for c in out if c.get("trend_bonus"))
    if n_b or any(c.get("trend_blocked") for c in out):
        be.log(f"[intraday] {market} 추세 연동: 가산 {n_b} · 하락 임박 차단 {sum(1 for c in out if c.get('trend_blocked'))}")
    return a + b + rest, tmap


def _run(market, now, cands, macro, quotes=None):
    be = _be()
    S, db = be.D["AiSignal"], be.D["db"]
    now = now or datetime.now(be._tz(market))
    today = now.astimezone(be._tz(market)).date()
    if not window_ok(market, now):
        # 진입 시간 창이 끝난 뒤 첫 체크: 끝내 못 들어간 눌림목 감시 종목만 하루 1건 SKIPPED_GAP
        flushed = flush_watch(market) if any(k[0] == market for k in _PULLBACK_WATCH) else 0
        return {"skipped": "시간 밖", "flushed": flushed}
    flush_watch(market, before=today)                # 전날 감시가 남아 있으면 그날 날짜로 정리
    st = next((s for s in be.load_strategies() if s["key"] == STRATEGY), None)
    if st is None:
        return {"skipped": "공격형 모멘텀 비활성"}
    if market == "KR":                              # sa-v210 B3: 한국은 단기 RS 장 마감 규칙만 — 장중 돌파 진입 없음
        return {"skipped": "B3 한국 단기 RS — 장중 돌파 비활성"}
    if st.get("kind") in be.V2_KINDS:               # v2 PR 3: 공격형(AI)은 B4 장 마감 규칙만 — 장중 돌파 진입 없음 (스케줄러 호출도 제거)
        return {"skipped": "v2 B4 전환 — 장중 돌파 비활성"}
    kst_day = datetime.now(be._tz("KR")).date()
    if cands is None:
        cands = candidates(market)
        try:
            cands = cands + leading_momentum_candidates(market, exclude=[c["ticker"] for c in cands], now=now)
        except Exception as e:
            be.D["db"].session.rollback()
            be.log(f"[intraday] {market} Track B 후보 조회 실패 → Track A 만: {e}")
    refresh_watch(market, quotes)
    # 감시 중인데 이번 후보 목록에 없는 종목(돌파선 아래로 눌린 경우 등)도 새 틱이면 재진입 검토
    have = {c["ticker"] for c in cands}
    for (mk, t), w in list(_PULLBACK_WATCH.items()):
        if mk == market and t not in have and w.get("fresh"):
            cands = cands + [dict(w["candidate"], price=w["price"], live_at=w["last_live_at"], _watch=True)]
    stats = {"market": market, "candidates": len(cands), "entered": [], "skipped_gap": [], "watching": [], "pullback_entered": [],
             "rejected": {}, "ai_new": 0, "ai_reused": 0, "ai_capped": 0, "trend_blocked": 0, "trend_bonus": 0}
    if not cands:
        return stats
    cands, tmap = apply_trend(market, cands)
    stats["trend_bonus"] = sum(1 for c in cands if c.get("trend_bonus"))
    # 매크로 국면 (홈 시황 캐시만 — 네트워크 없음) → 공격형 Risk-Off 강화 · 극단 보류
    if macro is None and be.D.get("macro_cached"):
        try:
            m = be.D["macro_cached"](market) or {}
            macro = {"regime": m.get("regime"), "label": m.get("label"), "score": m.get("score"),
                     "line": f"매크로 {m.get('label') or '중립'}(점수 {m.get('score')})" if m.get("regime") else ""}
            if be.D.get("bull"):                  # 강세장 완화 (market_regime, 캐시만) — 배치와 같은 기준
                macro["bull_override"] = bool((be.D["bull"](market) or {}).get("on"))
        except Exception:
            macro = {}
    macro = macro or {}
    q, note, block = be.macro_adjust(st, macro)
    if block:
        stats["rejected"]["*"] = block
        be.log(f"[intraday] {market} 장중 돌파 보류 — {block}")
        return stats
    st_eff = dict(st, params=q)
    p = q
    # 하루 신규 · 최대 보유 (배치와 같은 한도. 장중 진입도 오늘 신규로 센다)
    risk = p.get("risk") or {}
    open_n = S.query.filter(S.strategy_key == STRATEGY, S.status.in_(["PENDING", "ACTIVE"])).count()
    max_pos = bot_risk.max_positions(STRATEGY, risk)
    since = datetime.utcnow() - timedelta(hours=20)
    new_today = S.query.filter(S.strategy_key == STRATEGY, S.created_at >= since,
                               S.status.notin_(list(be.UNFILLED_STATUSES))).count()
    max_new = int(risk.get("max_new_per_day", 3))
    snap_ed = {}
    if be.D.get("snapshot_earnings"):
        try:
            snap_ed = be.D["snapshot_earnings"]([c["ticker"] for c in cands]) or {}
        except Exception:
            db.session.rollback()
    floor = bot_risk.min_turnover(market)
    new_objs = []
    day_secs, day_themes = today_groups(market, today)

    def reject(t, why):
        stats["rejected"][t] = why

    from datetime import timezone as _tzu
    now_utc = now.astimezone(_tzu.utc)
    for c in cands:
        t = c["ticker"]
        key = (market, t)
        if c.get("trend_blocked"):                       # 추세 하락 임박 → 신규 진입 차단 (Track A · B · 눌림 재진입 공통)
            stats["trend_blocked"] += 1
            reject(t, be.TREND_BLOCK_WHY)
            continue
        w = _PULLBACK_WATCH.get(key)
        mode, trig, pinfo = MODE_BREAKOUT, None, None
        if w is not None:
            if not w.get("fresh"):
                reject(t, "눌림목 감시 중 (새 시세 대기)")
                continue
            trig, pinfo = pullback_trigger(w, w["price"])
            if not trig:
                reject(t, f"눌림목 감시 중 (고점 대비 {pinfo['pullback_pct']}% · 저점 대비 +{pinfo['rebound_pct']}%)")
                continue
            mode = MODE_PULLBACK
            c = dict(c, price=w["price"], live_at=w["last_live_at"])
        la = c.get("live_at")
        if la is not None and bot_risk.is_stale_live(la, now_utc):     # 섹터맵 15분 갱신이 2회 이상 멈춘 값으로는 진입 안 함
            mins = int((now_utc - (la if la.tzinfo else la.replace(tzinfo=_tzu.utc))).total_seconds() // 60)
            reject(t, f"실시간 시세 지연 ({mins}분 전 값)")
            continue
        if open_n >= max_pos:
            reject(t, f"최대 보유 {max_pos}종목")
            continue
        if new_today >= max_new:
            reject(t, f"하루 신규 {max_new}건 도달")
            continue
        why = blocked_today(t, today)
        if why:
            reject(t, why)
            continue
        sec, ths = groups_of(t, market)
        if sec and sec in day_secs:
            reject(t, f"같은 섹터 오늘 장중 진입 있음 ({market_regime.sector_name(market, sec)})")
            continue
        dup_th = [x for x in ths if x in day_themes]
        if dup_th:
            reject(t, f"같은 테마 오늘 장중 진입 있음 ({dup_th[0]})")
            continue
        turnover = (c.get("prev_close") or 0) * (c.get("avg_volume20") or 0)
        t_src = "20일 평균"
        if not c.get("avg_volume20") and c.get("track") == TRACK_B:
            # trend_setups 에 없는 Track B 종목(20일 평균 거래량 모름) → 섹터맵 당일 누적 거래대금(거래량 × 현재가)
            turnover, t_src = (c.get("day_turnover") or 0), "당일 누적"
        if not turnover or turnover < floor:
            reject(t, f"거래대금 부족 ({t_src} {turnover:,.0f} < {floor:,.0f})")
            continue
        dates = [snap_ed.get(t)] + be._peek_earnings_dates(t)
        bo = bot_risk.earnings_blackout(dates, today)
        if bo:
            reject(t, f"실적 블랙아웃 {bo}")
            continue
        # 장중엔 일봉 ATR 이 없다 → ATR 손절은 쓰지 않고 % 손절(공격형 -4%)만 (ATR 을 크게 두면 plan_levels 가 % 손절을 고른다)
        x = {"close": c["price"], "atr": c["price"], "high60": None}
        e, stop, target, rr, rej = be.plan_levels(st_eff, "momentum", x, {})
        if rej:
            reject(t, rej)
            continue
        krx_prev = be.D["krx_prev"](t) if (market == "KR" and be.D.get("krx_prev")) else None
        ref, ref_src = bot_risk.pick_ref(c.get("prev_close"), krx_prev)
        # 장중 돌파 전용 추격 가드: 돌파선 대비 +3.5% · 전일 대비 +10% 상한 (정규 시가 갭 가드의 기대수익 35% 소진 룰은 미적용)
        ig = bot_risk.intraday_guard(p)
        ok, gwhy, ginfo = bot_risk.intraday_gap_check(c["price"], c.get("pivot"), ref, ig["max_above_pivot"], ig["max_day_gain"])
        day_gain = (c["price"] / ref - 1) if ref else None
        track = c.get("track") or TRACK_A
        ev = {"entry_source": SOURCE, "entry_mode": mode, "track": track, "pivot": c["pivot"], "pivot_kind": c.get("pivot_kind"),
              "gap_open": c["price"], "prev_close": c.get("prev_close"), "ref": ref, "ref_src": ref_src, "gap": ginfo,
              "total_score": c["total_score"], "breakout_at": c.get("breakout_at"), "sector": sec, "themes": ths,
              "macro": {k: macro.get(k) for k in ("regime", "label", "score")}}
        if c.get("leading_today"):
            ev["leading_today"] = c["leading_today"]          # 오늘의 주도 섹터 Top 2 소속 (성과 · 근거 추적)
            ev["eff_score"] = c.get("eff_score")
        if c.get("trend_bonus"):
            ev.update(trend_entry=c.get("trend_entry"), trend_bonus=c["trend_bonus"], eff_score=c.get("eff_score"),
                      trend_state=c.get("trend_state"), trend_days=c.get("trend_days"))
        if track == TRACK_B:
            ev.update(vol_ratio=c.get("vol_ratio"), vol_src=c.get("vol_src"), ret20=c.get("ret20"), leading_theme=c.get("leading_theme"))
        base = dict(strategy_key=STRATEGY, ticker=t, name=c["name"], market=market, side="BUY", signal_date=today,
                    price_at_signal=c["price"], entry_price=e, target_price=round(target, 4), stop_price=round(stop, 4),
                    rr=round(rr, 2), quant_score=int(c["total_score"]))
        if mode == MODE_BREAKOUT and not ok:
            # 원스트라이크 기각 대신 눌림목 감시 (DB 기록 없음 · 진입 시간 창이 끝나면 미진입분만 SKIPPED_GAP)
            if sum(1 for k in _PULLBACK_WATCH if k[0] == market) >= WATCH_MAX:
                reject(t, f"{gwhy} · 감시 큐 가득 참")
                continue
            _PULLBACK_WATCH[key] = {"peak_price": float(c["price"]), "min_after_peak": float(c["price"]), "price": float(c["price"]),
                                    "last_live_at": c.get("live_at"), "pivot": c.get("pivot"), "ref_price": ref,
                                    "candidate": dict(c), "registered_at": datetime.utcnow(), "day": today, "fresh": False,
                                    "base": base, "ev": ev,
                                    "why": f"{gwhy} (기준 {ref_src} {ref:,.2f} → 현재가 {c['price']:,.2f})" if ref else gwhy}
            stats["watching"].append(t)
            be.log(f"[intraday] {market} {TAG} {t} 과열 → 눌림목 감시 등록: {gwhy}")
            continue
        rebound = track == TRACK_B and bool(c.get("rebound_entry"))
        mult = entry_size(mode, day_gain, rebound)
        ev["size_mult"] = mult
        if rebound:
            ev["rebound_entry"] = True                  # Track B 조정 후 반등 초입 (20일 수익률 ≤ 0) → 비중 축소
        ev["day_gain_pct"] = round(day_gain * 100, 2) if day_gain is not None else None
        if mode == MODE_PULLBACK:
            # 눌림 재진입: 손절 = max(기존, 진입가 -4%, 눌림 저점 -1%) · 손익비 다시 계산
            stop = max(stop, c["price"] * PB_STOP_ENTRY, w["min_after_peak"] * PB_STOP_LOW)
            rr = (target - e) / (e - stop) if e > stop else rr
            base.update(stop_price=round(stop, 4), rr=round(rr, 2))
            ev["pullback"] = dict(pinfo, trigger=trig)
        a = assess(c, today, macro.get("line"), kst_day, stats)
        if a is None:
            reject(t, "AI 평가 없음 (장중 캡 · 예산 · 실패)")
            continue
        verdict = None
        if a.verdict == "reject" or a.fatal_risk:
            verdict = "AI 거부 / 치명적 악재"
        elif p["entry"].get("require_catalyst") and not a.catalyst and track != TRACK_B:   # Track B 는 주도 섹터 · 테마 동반 상승이 재료
            verdict = "AI 단기 호재 미확인"
        conf = round(0.6 * (a.confidence or 0) + 0.4 * c["total_score"])
        if verdict is None and conf < p["ai_conf_min"]:
            verdict = f"신뢰도 {conf} < {p['ai_conf_min']}" + (" (Risk-Off 상향)" if note else "")
        if verdict:
            reject(t, verdict)
            _PULLBACK_WATCH.pop(key, None)                # AI 단계 기각은 감시도 끝 (갭 보류가 아님)
            continue
        ev["ai_reused"] = a.as_of != today
        if mode == MODE_PULLBACK:
            head = (f"{PB_TAG} · 고점 {w['peak_price']:,.2f} → 눌림 {pinfo['pullback_pct']:+.1f}% → 재돌파 · "
                    f"{int(mult * 100)}% 분할 진입 · 손익비 {rr:.1f}")
        else:
            lead_txt = ""
            if track == TRACK_B:
                lt = c.get("leading_theme")
                lead_txt = f"주도 모멘텀({lt['name']}) · " if lt else "주도 섹터 모멘텀 · "
            head = (f"{TAG} · {lead_txt}{c.get('pivot_kind') or '기준가'} {c['pivot']:,.2f} 돌파 · "
                    f"{int(mult * 100)}% 분할 진입 · 손익비 {rr:.1f}")
        be.stamp_evidence(ev, market, t, base.get("name"), model_used=getattr(a, "model_used", None))
        sig = S(**base, confidence=int(conf), assessment_id=a.id,
                reason=(head + (f" · {a.summary}" if a.summary else ""))[:300],
                evidence_json=json.dumps(ev, ensure_ascii=False, default=str),
                status="ACTIVE", fill_price=c["price"], filled_date=today, peak_price=c["price"], holding_days=0)
        db.session.add(sig)
        db.session.commit()
        new_objs.append(sig)
        stats["entered"].append(t)
        if mode == MODE_PULLBACK:
            stats["pullback_entered"].append(t)
            _PULLBACK_WATCH.pop(key, None)
        open_n += 1
        new_today += 1
        if sec:
            day_secs.add(sec)
        day_themes.update(ths)
        be.log(f"[intraday] {market} {PB_TAG if mode == MODE_PULLBACK else TAG} {t} 진입 (현재가 {c['price']:,.2f}, 비중 {mult}, "
               f"신뢰도 {conf}, AI {'재사용' if ev['ai_reused'] else '신규'}, {track})")
    if new_objs:
        try:
            if be.D.get("notify"):
                be.D["notify"](new_objs, [])
        except Exception as e:
            db.session.rollback()
            be.log(f"[intraday] 알림 실패: {e}")
        stats["account"] = be._sync_accounts(prices={c["ticker"]: c["price"] for c in cands})
    if stats["entered"] or stats["watching"] or stats["ai_new"]:
        be.log(f"[intraday] {market} 장중 돌파 요약 후보 {stats['candidates']} · 진입 {stats['entered']} · 눌림목 감시 등록 {stats['watching']} · "
               f"AI 신규 {stats['ai_new']}/재사용 {stats['ai_reused']}/캡 {stats['ai_capped']} (장중 AI 오늘 {market} {intraday_ai_used(market, today)}/{ai_cap()})")
    return stats
