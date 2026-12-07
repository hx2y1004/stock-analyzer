"""장중 단타 봇(bot_scalp) 입력: 세션 판정 · 5분 후보(shortlist) · 분봉 지표 · 시간외 틱 링버퍼.

- 새 스레드 없음. bot_engine 스케줄러 루프의 1분 슬롯에서 bot_scalp.run_tick 이 부른다.
- 순수 계산 함수(session_of · rank_candidates · regular_indicators · ext_indicators)는 네트워크 · DB 없이 테스트한다.
- DB · 메모리 조회는 gather_rows / build_shortlist 만 (trend_setups · screener_snapshots · disclosure_events · 섹터맵 스냅샷 ·
  장전 뉴스 ai_cache). 외부 호출은 정규장 지표용 토스 1분봉(후보 15종목, 5분 TTL)과 bot_scalp 의 토스 묶음 시세뿐.
"""
from __future__ import annotations

import json
import threading
import time
from collections import deque
from datetime import datetime, timedelta, date
from zoneinfo import ZoneInfo

import market.market_hours as market_hours

KST, ET = ZoneInfo("Asia/Seoul"), ZoneInfo("America/New_York")
TZ = {"KR": KST, "US": ET}

# ── 세션 ─────────────────────────────────────────────────────────────────────
# 한국: NXT 프리마켓 08:00~08:50 · 정규 09:00~15:20(종가 단일가 전까지) · 애프터 15:40~19:50 (주말 · 휴장일 제외)
KR_PRE = ((8, 0), (8, 50))
KR_REG_END = (15, 20)
KR_AFTER = ((15, 40), (19, 50))
KR_EOD = (19, 50)
# 미국: market_hours.us_session (overnight · premarket · regular · afterhours, maintenance · closed 제외)
US_EOD, US_EOD_EARLY = (19, 45), (16, 45)      # 애프터마켓 종료 15분 전 (조기폐장일 애프터는 17:00 종료로 본다)
EXT_SESSIONS = ("premarket", "overnight", "afterhours")
ACTIVE_SESSIONS = ("regular",) + EXT_SESSIONS
SESSION_LABEL = {"premarket": "프리마켓", "overnight": "야간장", "regular": "정규장", "afterhours": "애프터마켓",
                 "closed": "휴장 · 장외"}


def local(market, now=None):
    tz = TZ[market]
    if now is None:
        return datetime.now(tz)
    return now.astimezone(tz) if now.tzinfo else now.replace(tzinfo=tz)


def session_of(market, now=None):
    """→ 'premarket' | 'overnight' | 'regular' | 'afterhours' | 'closed'."""
    now = local(market, now)
    hm = (now.hour, now.minute)
    if market == "US":
        s = market_hours.us_session(now)
        if s not in ACTIVE_SESSIONS:
            return "closed"
        if s == "afterhours" and hm >= eod_hm("US", now.date()):
            return "closed"                                  # 마감 청산 시각 이후엔 신규 없음
        return s
    d = now.date()
    w = market_hours.session_window("KR", d)
    if not w:
        return "closed"
    if KR_PRE[0] <= hm < KR_PRE[1] and hm < w[0]:
        return "premarket"
    if w[0] <= hm < min(KR_REG_END, w[1]):
        return "regular"
    if KR_AFTER[0] <= hm < KR_AFTER[1]:
        return "afterhours"
    return "closed"


def session_type(session):
    return "regular" if session == "regular" else ("extended" if session in EXT_SESSIONS else "closed")


def stat_group(session):
    """사후 검증 묶음: 정규장 / 프리 · 야간 / 애프터."""
    return {"regular": "regular", "premarket": "pre_overnight", "overnight": "pre_overnight", "afterhours": "afterhours"}.get(session)


def scalp_day(market, now=None):
    """하루 단위(거래 횟수 · 일일 손익 · 마감 청산 기준일). 한국 = KST 날짜, 미국 = 21:00 ET 부터 다음 날(야간장은 다음 거래일 소속)."""
    now = local(market, now)
    if market == "US":
        return (now + timedelta(hours=3)).date()
    return now.date()


def eod_hm(market, d):
    if market == "KR":
        return KR_EOD
    return US_EOD_EARLY if market_hours.early_close_name("US", d) else US_EOD


def eod_at(market, day):
    h, m = eod_hm(market, day)
    return datetime(day.year, day.month, day.day, h, m, tzinfo=TZ[market])


def past_eod(market, entry_day, now=None):
    """보유 종목 마감 청산 여부: 기준일이 지났거나 그날 마감 청산 시각 이후."""
    now = local(market, now)
    cur = scalp_day(market, now)
    if cur > entry_day:
        return True
    return cur == entry_day and now >= eod_at(market, entry_day)


def regular_open(market, d):
    w = market_hours.session_window(market, d)
    if not w:
        return None
    return datetime(d.year, d.month, d.day, w[0][0], w[0][1], tzinfo=TZ[market])


def regular_close(market, d):
    w = market_hours.session_window(market, d)
    if not w:
        return None
    end = min(KR_REG_END, w[1]) if market == "KR" else w[1]
    return datetime(d.year, d.month, d.day, end[0], end[1], tzinfo=TZ[market])


def minutes_since_open(market, now=None):
    now = local(market, now)
    o = regular_open(market, now.date())
    return None if o is None else (now - o).total_seconds() / 60


def minutes_to_close(market, now=None):
    now = local(market, now)
    c = regular_close(market, now.date())
    return None if c is None else (c - now).total_seconds() / 60


# ── 후보(shortlist) 점수 ───────────────────────────────────────────────────────
TURNOVER_MIN = {"KR": 5e9, "US": 10e6}            # 20일 평균 거래대금 (국내 50억 · 미국 $10M)
TURNOVER_EXT_MIN = {"KR": 30e9, "US": 100e6}      # 시간외는 대형 유동주만 (국내 300억 · 미국 $100M)
MOM_RANGE = (1.5, 9.0)
REV_RANGE = (-5.5, -2.5)
SHORTLIST_N, MOM_SLOTS, REV_SLOTS, SECTOR_CAP = 15, 12, 3, 3
LEAD_POINTS = {1: 20, 2: 16, 3: 12}


def move_points(chg):
    """당일 등락 35점: 모멘텀 +1.5~+9.0%(+3~+6% 구간 만점, 과열로 갈수록 감점) 또는 되돌림 -2.5~-5.5%. → (점수, 'momentum'|'reversion'|None)."""
    if chg is None:
        return 0.0, None
    if MOM_RANGE[0] <= chg <= MOM_RANGE[1]:
        if chg < 3:
            p = 20 + 15 * (chg - 1.5) / 1.5
        elif chg <= 6:
            p = 35
        else:
            p = 35 - 12 * (chg - 6) / 3
        return round(p, 1), "momentum"
    if REV_RANGE[0] <= chg <= REV_RANGE[1]:
        return round(22 + 10 * (abs(chg) - 2.5) / 3, 1), "reversion"
    return 0.0, None


def flow_points(vol_ratio):
    """수급 · 거래량 30점: 거래량 배수 1배 이하 0 → 3배↑ 만점."""
    if vol_ratio is None or vol_ratio <= 1:
        return 0.0
    return round(30 * min(1.0, (vol_ratio - 1) / 2), 1)


def score_row(r):
    """r: {change_pct, vol_ratio, lead_rank, catalyst, trend_valid} → (총점, 종류, 세부)."""
    mp, kind = move_points(r.get("change_pct"))
    if kind is None:
        return 0.0, None, {}
    fp = flow_points(r.get("vol_ratio"))
    lp = LEAD_POINTS.get(r.get("lead_rank") or 0, 0)
    cp = 10 if r.get("catalyst") else 0
    tp = 5 if r.get("trend_valid") else 0
    return round(mp + fp + lp + cp + tp, 1), kind, {"move": mp, "flow": fp, "lead": lp, "catalyst": cp, "trend": tp}


def eligible(r, market, session):
    """유동성 · 악재 · 실적 · 쿨다운 → (통과, 사유)."""
    t = r.get("turnover20")
    floor = TURNOVER_EXT_MIN[market] if session in EXT_SESSIONS else TURNOVER_MIN[market]
    if t is None or t < floor:
        return False, "거래대금 부족"
    if r.get("negative"):
        return False, "부정 공시"
    if r.get("earnings_block"):
        return False, "실적 D-1~D+1"
    if r.get("cooldown"):
        return False, "60분 쿨다운"
    return True, None


def rank_candidates(rows, market, session, n=SHORTLIST_N, mom_slots=MOM_SLOTS, rev_slots=REV_SLOTS, sector_cap=SECTOR_CAP):
    """적격 → 점수순 → 모멘텀 최대 12 · 되돌림 최대 3 · 섹터당 3 → 상위 n. 시간외 되돌림(EXT_REVERSION)은 프리 · 야간만,
    애프터마켓은 모멘텀(정규장 강세 지속)만 본다."""
    scored = []
    for r in rows:
        ok, _why = eligible(r, market, session)
        if not ok:
            continue
        sc, kind, parts = score_row(r)
        if kind is None:
            continue
        if session == "afterhours" and kind != "momentum":
            continue
        scored.append({**r, "score": sc, "kind": kind, "parts": parts})
    scored.sort(key=lambda x: (-x["score"], x.get("ticker") or ""))
    out, by_sec, nk = [], {}, {"momentum": 0, "reversion": 0}
    lim = {"momentum": mom_slots, "reversion": rev_slots}
    for x in scored:
        if len(out) >= n:
            break
        if nk[x["kind"]] >= lim[x["kind"]]:
            continue
        sec = x.get("sector")
        if sec and by_sec.get(sec, 0) >= sector_cap:
            continue
        out.append(x)
        nk[x["kind"]] += 1
        if sec:
            by_sec[sec] = by_sec.get(sec, 0) + 1
    return out


# ── 정규장 분봉 지표 (토스 1분봉 → 순수 계산) ─────────────────────────────────────
ORB_MIN = 15                    # v2 A1: 개장 15분 ORB (예전 20분)
HOD_FRESH_MIN = 5               # 당일 고점 기준(hod_prev)에서 빼는 최근 1분봉 수 — 지금 막 만든 고점은 '재돌파' 기준이 아님


def _rsi(closes, n=14):
    if len(closes) < n + 1:
        return None
    gains, losses = [], []
    for a, b in zip(closes[:-1], closes[1:]):
        d = b - a
        gains.append(max(d, 0.0))
        losses.append(max(-d, 0.0))
    ag, al = sum(gains[:n]) / n, sum(losses[:n]) / n
    for g, l in zip(gains[n:], losses[n:]):
        ag, al = (ag * (n - 1) + g) / n, (al * (n - 1) + l) / n
    if al == 0:
        return 100.0
    return round(100 - 100 / (1 + ag / al), 1)


def regular_indicators(df, market, now=None):
    """df: 토스 1분봉(거래소 시간대 인덱스, Open/High/Low/Close/Volume). → dict | None.
    vwap · orb_high/low = orb15_high/low(개장 15분) · open_px(정규장 첫 봉 시가) · hod(당일 고점) ·
    hod_prev(최근 HOD_FRESH_MIN 분 이전 당일 고점) · hod_age_min(그 고점이 만들어진 뒤 지난 분) · pre_high(당일 개장 전 봉 고가, 없으면 None) · rsi5(5분봉 RSI14, 전날 봉 포함) ·
    rvol5(마지막 완성 5분봉 거래량 ÷ 직전 20개 5분봉 평균) · last5_bull · prev5_low · day_high · day_low · last · reg_close."""
    if df is None or len(df) == 0:
        return None
    import pandas as pd
    now = local(market, now)
    d = now.date()
    o, c = regular_open(market, d), regular_close(market, d)
    if o is None:
        return None
    full_close = market_hours.session_window(market, d)[1]
    reg_end = datetime(d.year, d.month, d.day, full_close[0], full_close[1], tzinfo=TZ[market])
    idx = df.index
    today = df[(idx >= o) & (idx < reg_end) & (idx <= now)]
    if today.empty:
        return None
    pre = df[(idx < o) & (idx >= o.replace(hour=0, minute=0))]
    vol = today["Volume"].fillna(0)
    tp = (today["High"] + today["Low"] + today["Close"]) / 3
    vwap = float((tp * vol).sum() / vol.sum()) if vol.sum() > 0 else float(today["Close"].mean())
    orb = today[today.index < o + timedelta(minutes=ORB_MIN)]
    orb_ready = now >= o + timedelta(minutes=ORB_MIN)
    # 5분봉: 개장 시각에 맞춘 버킷, 아직 안 끝난 마지막 버킷은 버린다
    hist = df[df.index <= now][["Open", "High", "Low", "Close", "Volume"]]
    off = pd.Timedelta(minutes=(o.hour * 60 + o.minute) % 5)
    b5 = (hist.resample("5min", origin="start_day", offset=off, label="left", closed="left")
          .agg({"Open": "first", "High": "max", "Low": "min", "Close": "last", "Volume": "sum"}).dropna(subset=["Close"]))
    b5 = b5[b5.index + pd.Timedelta(minutes=5) <= pd.Timestamp(now)]
    rsi5 = _rsi([float(x) for x in b5["Close"].tolist()[-60:]]) if len(b5) else None
    rvol5, last5_bull, prev5_low, last5_low = None, None, None, None
    if len(b5) >= 2:
        lastv = float(b5["Volume"].iloc[-1])
        base = [float(v) for v in b5["Volume"].iloc[-21:-1].tolist() if v == v]
        avg = sum(base) / len(base) if base else 0
        rvol5 = round(lastv / avg, 2) if avg > 0 else None
        last5_bull = bool(b5["Close"].iloc[-1] > b5["Open"].iloc[-1])
        prev5_low = float(b5["Low"].iloc[-2])
        last5_low = float(b5["Low"].iloc[-1])
    return {
        "vwap": round(vwap, 4), "orb_high": float(orb["High"].max()) if (orb_ready and len(orb)) else None,
        "orb_low": float(orb["Low"].min()) if (orb_ready and len(orb)) else None,
        "pre_high": float(pre["High"].max()) if len(pre) else None,
        "rsi5": rsi5, "rvol5": rvol5, "last5_bull": last5_bull, "prev5_low": prev5_low, "last5_low": last5_low,
        "orb15_high": float(orb["High"].max()) if (orb_ready and len(orb)) else None,
        "orb15_low": float(orb["Low"].min()) if (orb_ready and len(orb)) else None,
        "open_px": float(today["Open"].iloc[0]) if today["Open"].iloc[0] == today["Open"].iloc[0] else None,
        "hod": float(today["High"].max()), **_hod_prev(today, now),
        "day_high": float(today["High"].max()), "day_low": float(today["Low"].min()),
        "last": float(today["Close"].iloc[-1]), "reg_close": float(today["Close"].iloc[-1]),
        "bars": int(len(today)),
    }


def _hod_prev(today, now):
    """A5 재돌파 기준: 최근 HOD_FRESH_MIN 분 봉을 뺀 당일 고점 + 그 고점 봉 뒤로 지난 분 (봉이 모자라면 None)."""
    import pandas as pd
    old = today[today.index < pd.Timestamp(now) - timedelta(minutes=HOD_FRESH_MIN)]
    if old.empty:
        return {"hod_prev": None, "hod_age_min": None}
    hi = old["High"]
    at = hi.idxmax()
    return {"hod_prev": float(hi.max()), "hod_age_min": round((pd.Timestamp(now) - at).total_seconds() / 60, 1)}


_MIN_CACHE = {}                 # ticker → (ts, 지표)
MIN_TTL = 300
_MIN_LOCK = threading.Lock()


def minute_indicators(ticker, market, now=None, fetch=None):
    """후보 종목만 토스 1분봉 → regular_indicators (5분 메모리 캐시 · 실패는 None 으로 건너뜀)."""
    t0 = time.time()
    with _MIN_LOCK:
        hit = _MIN_CACHE.get(ticker)
    if hit and t0 - hit[0] < MIN_TTL:
        return hit[1]
    ind = None
    try:
        if fetch is None:
            import services.toss_api as toss_api
            fetch = lambda tk: toss_api.get_minute_df(tk, max_pages=3, time_budget=2.0)   # 오후 A5 는 당일 전체 고점이 필요
        ind = regular_indicators(fetch(ticker), market, now)
    except Exception:
        ind = None
    with _MIN_LOCK:
        _MIN_CACHE[ticker] = (t0, ind)
        if len(_MIN_CACHE) > 120:
            for k, _ in sorted(_MIN_CACHE.items(), key=lambda kv: kv[1][0])[:40]:
                _MIN_CACHE.pop(k, None)
    return ind


# ── 시간외 틱 링버퍼 (1분마다 토스 묶음 시세) ───────────────────────────────────────
TICK_KEEP, TICK_MAX_TICKERS = 30, 60
JUMP_PCT = 2.5
_TICKS = {}                     # (market, ticker) → deque[(ts_epoch, price, volume|None)]
_TICK_LOCK = threading.Lock()


def push_tick(market, ticker, price, volume=None, ts=None):
    if not price:
        return
    ts = ts if ts is not None else time.time()
    k = (market, ticker)
    with _TICK_LOCK:
        q = _TICKS.get(k)
        if q is None:
            if len(_TICKS) >= TICK_MAX_TICKERS:            # 가장 오래 갱신 안 된 종목부터 비움
                old = min(_TICKS.items(), key=lambda kv: kv[1][-1][0] if kv[1] else 0)[0]
                _TICKS.pop(old, None)
            q = _TICKS[k] = deque(maxlen=TICK_KEEP)
        if q and q[-1][0] == ts:
            return
        q.append((ts, float(price), volume))


def ticks(market, ticker):
    with _TICK_LOCK:
        return list(_TICKS.get((market, ticker)) or [])


def clear_ticks(market=None):
    with _TICK_LOCK:
        for k in [k for k in _TICKS if market is None or k[0] == market]:
            _TICKS.pop(k, None)


def ext_indicators(tk, now_ts=None, window_min=15):
    """tk: [(ts, price, volume)] 오래된 → 최신. → {last, prev, hi15, lo15, up2, jump_pct, zero_volume, rebound_pct, n}.
    hi15 · lo15 는 최신 틱을 뺀 최근 15분. up2 = 마지막 3틱이 연속 상승(2틱 연속 유지)."""
    if not tk:
        return None
    now_ts = now_ts if now_ts is not None else tk[-1][0]
    last, prev = tk[-1][1], (tk[-2][1] if len(tk) >= 2 else None)
    win = [p for (ts, p, _v) in tk[:-1] if now_ts - ts <= window_min * 60]
    hi15, lo15 = (max(win), min(win)) if win else (None, None)
    up2 = len(tk) >= 3 and tk[-3][1] < tk[-2][1] < tk[-1][1]
    jump = round(abs(last / prev - 1) * 100, 2) if prev else None
    v = tk[-1][2]
    return {"last": last, "prev": prev, "hi15": hi15, "lo15": lo15, "up2": bool(up2), "jump_pct": jump,
            "zero_volume": v is not None and float(v) <= 0, "n": len(tk),
            "rebound_pct": round((last / lo15 - 1) * 100, 2) if lo15 else None,
            "low_held": bool(lo15) and len(tk) >= 2 and tk[-1][1] > lo15 and tk[-2][1] >= lo15}


# ── DB · 메모리 조회 (shortlist 입력) ────────────────────────────────────────────
NEG_CATS = ("offering", "insider_sell")
POS_CATS = ("buyback", "contract", "insider_buy")
NEG_DAYS, POS_DAYS = 7, 3


def _f(v):
    try:
        x = float(v)
        return x if x == x else None
    except (TypeError, ValueError):
        return None


def ref_prices(ts_row, snap_row, today):
    """기준가: prev_close(직전 정규장 종가) · reg_close/reg_chg(오늘 정규장 종가 · 등락 — 마감 뒤에만).
    ts_row: trend_setups {price, change_pct, base_date} · snap_row: 섹터맵 행 {price, change_pct} + data_date."""
    out = {"prev_close": None, "reg_close": None, "reg_chg": None}
    if ts_row and ts_row.get("price"):
        if ts_row.get("base_date") == today:
            out["reg_close"], out["reg_chg"] = ts_row["price"], ts_row.get("change_pct")
            if ts_row.get("change_pct") is not None:
                out["prev_close"] = ts_row["price"] / (1 + ts_row["change_pct"] / 100)
        else:
            out["prev_close"] = ts_row["price"]
    if snap_row and snap_row.get("price") and snap_row.get("change_pct") is not None:
        if snap_row.get("data_date") == str(today):
            prev = snap_row["price"] / (1 + snap_row["change_pct"] / 100)
            out["prev_close"] = out["prev_close"] or prev
            if out["reg_close"] is None:
                out["reg_close"], out["reg_chg"] = snap_row["price"], snap_row["change_pct"]
        elif out["prev_close"] is None:
            out["prev_close"] = snap_row["price"]
    return out


def _lead_ranks(market, snap):
    """오늘의 주도 섹터(섹터맵 groups) · 강세 테마 Top 3 → ({sector: rank}, {ticker: (rank, 테마명)})."""
    import market.market_regime as market_regime
    secs, ths = {}, {}
    try:
        groups = (snap or {}).get("groups") or []
        for x in market_regime.today_leading_sectors(groups, None, top_n=3) or []:
            secs[x["sector"]] = x["rank"]
    except Exception:
        pass
    try:
        for th in market_regime.get_leading_themes(market, top_n=3) or []:
            for t in th.get("tickers") or []:
                ths.setdefault(t.upper(), (th["rank"], th["name"]))
    except Exception:
        pass
    return secs, ths


def gather_rows(D, market, session, now=None, live=None, cooldown=()):
    """shortlist 입력 행 (DB · 메모리만). live: {ticker: 현재가} — 없으면 섹터맵 스냅샷 값."""
    now = local(market, now)
    today = now.date()
    db = D["db"]
    M, Snap, Disc = D.get("TrendSetup"), D.get("ScreenerSnapshot"), D.get("DisclosureEvent")
    try:
        import market.sector_map as sector_map
        snap = sector_map.get(market)
    except Exception:
        snap = None
    snap_rows, vol_now = {}, {}
    for g in (snap or {}).get("groups") or []:
        for m in g.get("members") or []:
            if m.get("ticker"):
                snap_rows[m["ticker"]] = {**m, "data_date": (snap or {}).get("data_date"), "sector": g.get("key")}
    ts_rows = {}
    if M is not None:
        for r in M.query.filter(M.market == market).all():
            ts_rows[r.ticker] = {"price": r.price, "change_pct": r.change_pct, "base_date": r.base_date, "name": r.name,
                                 "turnover20": r.turnover20 or ((r.price or 0) * (r.avg_volume20 or 0)) or None,
                                 "avg_volume20": r.avg_volume20, "total_score": r.total_score, "ma60": r.ma60,
                                 "ma20": r.ma20}
    sn = {}
    if Snap is not None:
        for r in Snap.query.filter(Snap.market == market).with_entities(
                Snap.ticker, Snap.name, Snap.sector, Snap.volume_ratio, Snap.next_earnings_date).all():
            sn[r[0]] = {"name": r[1], "sector": r[2], "volume_ratio": r[3], "ned": r[4]}
    neg, pos = set(), {}
    if Disc is not None:
        since = datetime.utcnow() - timedelta(days=NEG_DAYS)
        for t, cat, at in db.session.query(Disc.ticker, Disc.category, Disc.disclosed_at).filter(
                Disc.market == market, Disc.disclosed_at >= since).all():
            if cat in NEG_CATS:
                neg.add(t)
            elif cat in POS_CATS and at >= datetime.utcnow() - timedelta(days=POS_DAYS):
                pos.setdefault(t, {"buyback": "자사주", "contract": "수주 공시", "insider_buy": "내부자 매수"}[cat])
    news = set()
    if market == "KR" and D.get("ai_cache"):
        try:
            hit = D["ai_cache"].get(f"premarket_news:{today}")
            for it in ((hit or [None])[0] or {}).get("items") or []:
                for x in it.get("tickers") or []:
                    news.add((x.get("ticker") if isinstance(x, dict) else x) or "")
        except Exception:
            pass
    secs, ths = _lead_ranks(market, snap)
    live = live or {}
    elapsed = None
    if session == "regular":
        o, c = regular_open(market, today), regular_close(market, today)
        if o and c:
            elapsed = max(0.1, min(1.0, (now - o).total_seconds() / max(1, (c - o).total_seconds())))
    rows = []
    for t in set(ts_rows) | set(snap_rows):
        tr, sr, sx = ts_rows.get(t) or {}, snap_rows.get(t), sn.get(t) or {}
        ref = ref_prices(tr, sr, today)
        px = _f(live.get(t)) or (_f(sr.get("price")) if (sr and sr.get("data_date") == str(today)) else None)
        base = ref["reg_close"] if session == "afterhours" else ref["prev_close"]
        if session == "afterhours" and ref["reg_close"] is None:
            continue
        chg = round((px / base - 1) * 100, 2) if (px and base) else None
        if session == "afterhours":
            chg = ref["reg_chg"]                    # 애프터 후보 점수는 정규장 등락으로 (지속 여부는 틱으로)
        vr = None
        if session == "regular" and sr and sr.get("volume") and tr.get("avg_volume20") and elapsed:
            vr = round(float(sr["volume"]) / (tr["avg_volume20"] * elapsed), 2)
        if vr is None:
            vr = _f(sx.get("volume_ratio"))
        sector = (sr or {}).get("sector") or sx.get("sector")
        lead = secs.get(sector)
        th = ths.get(t.upper())
        if th and (lead is None or th[0] < lead):
            lead = th[0]
        earn_block = False
        if sx.get("ned"):
            try:
                dd = (date.fromisoformat(sx["ned"]) - today).days
                earn_block = -1 <= dd <= 1
            except ValueError:
                pass
        cat = pos.get(t) or ("장전 뉴스" if t in news else None)
        rows.append({"ticker": t, "name": tr.get("name") or (sr or {}).get("name") or sx.get("name") or t, "sector": sector,
                     "price": px, "change_pct": chg, "prev_close": ref["prev_close"], "reg_close": ref["reg_close"],
                     "reg_chg": ref["reg_chg"], "turnover20": _f(tr.get("turnover20")), "vol_ratio": vr,
                     "lead_rank": lead, "theme": th[1] if th else None, "catalyst": cat,
                     "trend_valid": (tr.get("total_score") or 0) >= 60, "negative": t in neg, "ma20": _f(tr.get("ma20")),
                     "earnings_block": earn_block, "cooldown": t in cooldown})
    return rows
