"""한국 종목 일봉을 거래소(KRX) 정규장 기준으로 맞춘다 (종목 상세 · 차트 전용, sa-v278).

토스 일봉은 대체거래소(NXT) · 시간외 체결까지 합친 값이다: 시가 · 거래량이 거래소와 다르고, 종가는 그날 마지막 장외 체결가다.
(2026-12-23 SK하이닉스 — 정규장 1,177,000원 · 토스 봉 1,187,000원 → 다음 날 상단 +0.08% 인데 차트는 -0.76%)
  ① 지난 봉   : 야후 일봉(정규장만, 최근 YEARS 년)으로 시 · 고 · 저 · 종 · 거래량을 바꾼다. 그보다 오래된 봉은 토스 그대로
  ② 마지막 봉 : 장중은 네이버 거래소 시세, 마감 뒤는 확정 종가(app._kr_regular_close)
  ③ 개장 전 프리마켓만으로 생긴 오늘 봉은 뺀다 (장외 가격은 화면이 점선으로 따로 그림)
거래소 체결은 합산 봉에도 들어 있으므로 정규장 고 · 저가는 토스 고 · 저가 안에 있어야 한다. 벗어나면 액면분할 등으로
값의 기준이 다른 것 → 그 봉은 토스 값을 그대로 둔다. 자료를 못 받으면 그 부분만 토스 값으로 남는다.
regularize 는 순수 계산, history 만 네트워크(야후 1건)를 쓴다. 메모리만 · 단일 프로세스 전제.
"""
import logging
import threading
import time
from collections import OrderedDict
from datetime import datetime, timedelta

import pandas as pd

import market.market_hours as market_hours

log = logging.getLogger("app.kr_daily")

YEARS = 4                        # 종목 상세가 쓰는 일봉 800개(약 3.3년)를 덮는 길이
OHLC = ["Open", "High", "Low", "Close"]
COLS = OHLC + ["Volume"]
TOL = 0.003                      # 고 · 저가 비교 허용 오차 (수정주가 반올림)
SETTLE_MIN = 60                  # 마감 뒤 이만큼 지나야 야후 당일 봉을 확정으로 본다 (15~20분 지연)
TTL_OK, TTL_LATE, TTL_FAIL = 6 * 3600, 600, 120      # 정상 · 직전 거래일 봉이 아직 없음 · 실패
MAX_TICKERS = 80                 # 종목당 약 50KB
TIMEOUT = 4

_LOCK = threading.Lock()
_CACHE = OrderedDict()           # 티커 → (만료 시각, DataFrame | None)


def _days(idx):
    """봉 시각 → 한국 날짜 (시간대 없는 자정)."""
    idx = pd.DatetimeIndex(idx)
    if idx.tz is not None:
        idx = idx.tz_convert("Asia/Seoul").tz_localize(None)
    return idx.normalize()


def _settled_day(now):
    """야후에 봉이 확정돼 있어야 하는 마지막 거래일."""
    w = market_hours.session_window("KR", now.date())
    done = w is not None and now >= now.replace(hour=w[1][0], minute=w[1][1], second=0, microsecond=0) + timedelta(minutes=SETTLE_MIN)
    return market_hours.prev_trading_day("KR", now.date(), include=done)


def _download(ticker, start):
    import yfinance as yf
    return yf.Ticker(ticker).history(start=start.isoformat(), auto_adjust=False, actions=False, timeout=TIMEOUT)


def history(ticker, now=None):
    """야후 일봉 (정규장, 배당 조정 없음) → 날짜 인덱스의 COLS 표 | None. 6시간 보관, 실패하면 가진 것을 계속 쓴다."""
    with _LOCK:
        ent = _CACHE.get(ticker)
        if ent and time.time() < ent[0]:
            _CACHE.move_to_end(ticker)
            return ent[1]
    now = market_hours._local("KR", now)
    df = None
    try:
        raw = _download(ticker, now.date() - timedelta(days=366 * YEARS))
        if raw is not None and not raw.empty:
            df = raw[COLS].astype(float)
            df.index = _days(df.index)
            df = df[~df.index.duplicated(keep="last")]
            df = df[(df[OHLC] > 0).all(axis=1) & df["Volume"].notna()].sort_index()
    except Exception as e:                           # noqa: BLE001 — 실패하면 토스 봉 그대로
        log.warning(f"[kr_daily] {ticker} 야후 일봉 실패: {type(e).__name__}: {e}")
        df = None
    if df is None or df.empty:
        df, ttl = (ent[1] if ent else None), TTL_FAIL
    else:
        ttl = TTL_OK if df.index[-1] >= pd.Timestamp(_settled_day(now)) else TTL_LATE
    with _LOCK:
        _CACHE[ticker] = (time.time() + ttl, df)
        _CACHE.move_to_end(ticker)
        while len(_CACHE) > MAX_TICKERS:
            _CACHE.popitem(last=False)
    return df


def _quote_bar(quote, sess):
    """네이버 거래소 시세가 sess 날짜의 정규장 값이면 [시, 고, 저], 아니면 None."""
    try:
        if datetime.fromisoformat(str(quote.get("local_traded_at"))).date() != sess:
            return None
        bar = [float(quote.get(k)) for k in ("open", "high", "low")]
    except (AttributeError, TypeError, ValueError):
        return None
    return bar if all(v > 0 for v in bar) else None


def regularize(df, hist=None, quote=None, confirmed=None, now=None):
    """토스 일봉 → 정규장 기준 일봉 (새 표).
    hist: history() · quote: 네이버 실시간(fetch_naver_realtime_price) · confirmed: 확정 종가 {close, prev, date} (장 마감 때만)."""
    now = market_hours._local("KR", now)
    today, w = now.date(), market_hours.session_window("KR", now.date())
    started = w is not None and (now.hour, now.minute) >= w[0]
    is_open = market_hours.is_market_open("KR", now)
    sess = today if started else market_hours.prev_trading_day("KR", today)       # 마지막으로 시작한 정규장
    days = _days(df.index)
    keep = days <= pd.Timestamp(sess)
    out, days = df[keep].copy(), days[keep]
    if out.empty:
        return df
    out[COLS] = out[COLS].astype(float)
    if confirmed and confirmed.get("date") != sess.isoformat():
        confirmed = None

    # ① 지난 봉
    y, ok = None, None
    if hist is not None and len(hist):
        y = hist.reindex(days)
        y.index = out.index
        ok = (y["Low"] >= out["Low"] * (1 - TOL)) & (y["High"] <= out["High"] * (1 + TOL))      # 없는 날짜(NaN)는 False
        past = ok & (days < pd.Timestamp(sess))
        out.loc[past, COLS] = y.loc[past, COLS]

    # ② 마지막 봉
    at = out.index[-1]
    has_last = days[-1] == pd.Timestamp(sess)
    close = (confirmed or {}).get("close")
    if has_last:
        bar, vol = None, None
        final = (not is_open and ok is not None and bool(ok.iloc[-1]) and sess <= _settled_day(now)
                 and (not close or abs(y["Close"].iloc[-1] / close - 1) <= 0.0005))
        if final:
            bar, vol = y.loc[at, OHLC].tolist(), y.loc[at, "Volume"]
        else:
            q = _quote_bar(quote, sess)
            last = quote.get("current_price") if (q and is_open) else close
            if q and last:
                bar = q + [last]
                if ok is not None and ok.iloc[-21:-1].mean() >= 0.8:              # 지난 봉 거래량도 거래소 기준일 때만
                    vol = quote.get("volume")
        if bar:
            out.loc[at, OHLC] = [bar[0], max(bar), min(bar), close or bar[3]]
            if vol:
                out.loc[at, "Volume"] = float(vol)
        elif close:
            out.at[at, "Close"] = float(close)

    # 전일 종가는 상단 등락률과 같은 값으로 (야후를 못 받은 날도 마지막 등락률은 맞게)
    prev = confirmed.get("prev") if confirmed else (quote.get("previous_close") if _quote_bar(quote, sess) else None)
    n = len(out) - (2 if has_last else 1)
    if prev and n >= 0 and days[n] == pd.Timestamp(market_hours.prev_trading_day("KR", sess)):
        p = out.index[n]
        if out.at[p, "Low"] * (1 - TOL) <= prev <= out.at[p, "High"] * (1 + TOL):
            out.at[p, "Close"] = float(prev)
    return out
