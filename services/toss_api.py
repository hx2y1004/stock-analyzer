"""토스증권 Open API 클라이언트.

제공: 실시간 시세(prices), 캔들(candles), 환율(exchange-rate).
인증: OAuth2 Client Credentials → access_token (24h) 캐싱.

펀더멘털(PER, 시가총액 등)은 토스가 미제공 → app.py에서 yfinance 유지.

환경변수:
    TOSS_CLIENT_ID, TOSS_CLIENT_SECRET
"""
import os
import time
import threading
import logging
from collections import deque

import requests
import pandas as pd

log = logging.getLogger("toss_api")

# ⚠️ 토스 API는 콘솔에 등록된 IPv4 허용목록에서만 동작.
# 듀얼스택 환경에서 IPv6로 나가면 등록 IP와 달라 401(unidentified-client)이 남.
# urllib3가 IPv4만 쓰도록 강제 (프로세스 전역; 앱의 다른 호출도 IPv4 사용 — 모두 IPv4 지원).
try:
    import urllib3.util.connection as _urllib3_conn
    _urllib3_conn.HAS_IPV6 = False
except Exception:
    pass

_BASE = "https://openapi.tossinvest.com"
_TIMEOUT = 8


def _proxies():
    """토스 전용 고정 IP 프록시 (TOSS_PROXY_URL 설정 시).
    Railway egress IP가 재배포마다 바뀌는 문제 → 고정 IP 프록시 경유 시
    토스에는 프록시 IP만 1회 등록하면 됨.
    예: http://user:pass@proxyhost:3128
    """
    url = os.environ.get("TOSS_PROXY_URL", "").strip()
    if not url:
        return None
    return {"http": url, "https": url}


def _req(method, url, **kwargs):
    """프록시 자동 적용 requests 래퍼."""
    px = _proxies()
    if px:
        kwargs.setdefault("proxies", px)
    return requests.request(method, url, **kwargs)


# ── 토큰 캐시 ──────────────────────────────────────────────
_token_lock = threading.Lock()
_token = {"access_token": None, "expires_at": 0.0}

# ── 일봉 raw 캐시 (요청 간 중복 호출 방지, 60초) ──
_daily_cache = {}          # toss_symbol -> (ts, DataFrame)
_DAILY_TTL = 60


def is_enabled():
    """토스 API 자격증명이 설정되어 있으면 True."""
    return bool(os.environ.get("TOSS_CLIENT_ID") and os.environ.get("TOSS_CLIENT_SECRET"))


def _get_token(timeout=None):
    """access_token 발급/캐시. 만료 60초 전 갱신. timeout 은 발급 요청에만 (기본 _TIMEOUT)."""
    now = time.time()
    if _token["access_token"] and now < _token["expires_at"] - 60:
        return _token["access_token"]
    with _token_lock:
        now = time.time()
        if _token["access_token"] and now < _token["expires_at"] - 60:
            return _token["access_token"]
        cid = os.environ.get("TOSS_CLIENT_ID")
        csec = os.environ.get("TOSS_CLIENT_SECRET")
        if not cid or not csec:
            return None
        try:
            r = _req(
                "POST",
                f"{_BASE}/oauth2/token",
                data={
                    "grant_type": "client_credentials",
                    "client_id": cid,
                    "client_secret": csec,
                },
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                timeout=_TIMEOUT if timeout is None else timeout,
            )
            r.raise_for_status()
            j = r.json() or {}
            tok = j.get("access_token")
            exp = j.get("expires_in") or 86400
            if not tok:
                log.warning("[toss] token response missing access_token")
                return None
            _token["access_token"] = tok
            _token["expires_at"] = time.time() + float(exp)
            return tok
        except Exception as e:
            log.warning(f"[toss] token fetch failed: {e}")
            return None


def _headers(account=None):
    tok = _get_token()
    if not tok:
        return None
    h = {"Authorization": f"Bearer {tok}", "Accept": "application/json"}
    if account:
        h["X-Tossinvest-Account"] = str(account)
    return h


def _extract_list(payload, _depth=0):
    """응답에서 객체 배열을 방어적으로 추출 (중첩 대응).
    가능한 형태: [...] / {"prices":[...]} / {"result":{"candles":[...]}} 등
    """
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict) and _depth < 3:
        for k in ("prices", "candles", "data", "result", "items", "content", "list"):
            v = payload.get(k)
            if isinstance(v, list):
                return v
        # 중첩 dict 재귀 (예: result.candles)
        for v in payload.values():
            if isinstance(v, list):
                return v
            if isinstance(v, dict):
                got = _extract_list(v, _depth + 1)
                if got:
                    return got
    return []


def _extract_next_before(payload):
    """캔들 응답에서 다음 페이지 커서(nextBefore) 추출."""
    if isinstance(payload, dict):
        if payload.get("nextBefore"):
            return payload["nextBefore"]
        for v in payload.values():
            if isinstance(v, dict) and v.get("nextBefore"):
                return v["nextBefore"]
    return None


def _f(v):
    """문자열/숫자 → float (None 안전)."""
    if v is None:
        return None
    try:
        if isinstance(v, str):
            v = v.replace(",", "").strip()
            if v == "":
                return None
        return float(v)
    except Exception:
        return None


# ── 심볼 변환 ──────────────────────────────────────────────
def to_toss_symbol(ticker):
    """yfinance 티커 → 토스 심볼.
    005930.KS / 005930.KQ → 005930 ; AAPL → AAPL
    """
    t = (ticker or "").strip().upper()
    if t.endswith(".KS") or t.endswith(".KQ"):
        return t.split(".")[0]
    return t


def is_eligible(ticker):
    """토스로 조회 가능한 일반 종목인지 (지수/환율/선물 제외)."""
    t = (ticker or "").strip().upper()
    if not t:
        return False
    if t.startswith("^") or "=" in t or t.endswith((".T", ".HK")):   # ^KS11, ^GSPC, KRW=X 등 · 도쿄 · 홍콩은 토스에 없음
        return False
    if t.endswith(".KS") or t.endswith(".KQ"):
        return True
    # 미국 티커: 영문/숫자/.- 만
    import re
    return bool(re.fullmatch(r"[A-Z0-9.\-]{1,8}", t))


# ── 시세 ───────────────────────────────────────────────────
# 현재가 호출 기록 (초당 15번 한도 · 화면용 갱신이 봇에 양보할 때 본다) 과 마지막 실패의 HTTP 코드 (스레드별)
_PX_CALLS = deque(maxlen=64)
_PX_CALLS_LOCK = threading.Lock()
_PX_ERR = threading.local()


def recent_price_calls(window=1.0):
    """최근 window 초 동안 보낸 현재가 호출 수 (최대 64)."""
    since = time.time() - window
    with _PX_CALLS_LOCK:
        return sum(1 for x in _PX_CALLS if x >= since)


def last_price_error():
    """이 스레드의 마지막 get_prices 실패 HTTP 코드. 성공했거나 응답이 없었으면(시간 초과 · 연결 오류) None."""
    return getattr(_PX_ERR, "code", None)


def get_prices(tickers, timeout=None):
    """여러 종목 실시간 시세.
    tickers: yfinance 티커 리스트 · timeout: 요청 1번의 제한 시간 (기본 _TIMEOUT)
    Returns: { yfinance_ticker: {"price": float, "currency": str, "timestamp": str} }
    """
    _PX_ERR.code = None
    h = _headers()
    if not h or not tickers:
        return {}
    # yfinance 티커 → 토스 심볼 매핑 (역추적용)
    sym_map = {}
    for t in tickers:
        if is_eligible(t):
            sym_map[to_toss_symbol(t)] = t
    if not sym_map:
        return {}
    out = {}
    syms = list(sym_map.keys())
    # 최대 200개씩
    for i in range(0, len(syms), 200):
        batch = syms[i:i + 200]
        with _PX_CALLS_LOCK:
            _PX_CALLS.append(time.time())
        try:
            r = _req(
                "GET",
                f"{_BASE}/api/v1/prices",
                params={"symbols": ",".join(batch)},
                headers=h, timeout=_TIMEOUT if timeout is None else timeout,
            )
            r.raise_for_status()
            for p in _extract_list(r.json()):
                sym = (p.get("symbol") or "").upper()
                yf_t = sym_map.get(sym)
                if not yf_t:
                    continue
                price = _f(p.get("lastPrice") or p.get("price") or p.get("close"))
                if price is None:
                    continue
                out[yf_t] = {
                    "price": price,
                    "currency": p.get("currency"),
                    "timestamp": p.get("timestamp"),
                    "session": _session_of(p),
                    # 응답에 있을 때만 (스키마 미확인 → 흔한 이름 몇 개만 본다). 호출하는 쪽은 DB 의 전일 종가를 우선한다
                    "prev_close": _first_num(p, ("previousClosePrice", "prevClosePrice", "previousClose", "prevClose", "basePrice")),
                    "change_pct": _first_num(p, ("changeRate", "fluctuationRate", "changePercent", "changeRatio")),
                    # 누적 거래량 (응답에 있을 때만 — 장중 단타 시간외 '거래량 0' 가드용, 없으면 None)
                    "volume": _first_num(p, ("accumulatedVolume", "accumulatedTradingVolume", "volume", "tradingVolume")),
                }
        except Exception as e:
            _PX_ERR.code = getattr(getattr(e, "response", None), "status_code", None)
            log.warning(f"[toss] get_prices failed: {e}")
    return out


# ── 시장 지표(지수) 시세 — sa-v246 홈 주요 지수 15초 갱신 ──────────────────
_IND_VALUE_KEYS = ("lastPrice", "price", "close", "closePrice", "currentPrice", "value", "tradePrice")
_IND_CHG_KEYS = ("changeRate", "fluctuationRate", "fluctuationsRatio", "changePercent", "changeRatio", "changePct")


def get_market_indicator_prices(symbols, timeout=3.0):
    """지수 심볼("KOSPI", "KOSDAQ") 현재값. is_eligible() 를 거치지 않는다(종목 아님).
    → {심볼: {"value": float, "change_pct": float}} — value · change_pct 둘 다 있는 것만. 실패하면 예외 없이 {}.
    응답 스키마를 공식 문서로 확인하지 못해 _extract_list · _first_num 으로 흔한 이름을 방어적으로 본다."""
    syms = [str(s).strip().upper() for s in (symbols or []) if s and str(s).strip()]
    if not syms or not is_enabled():
        return {}
    try:
        tok = _get_token(timeout=timeout)
        if not tok:
            return {}
        r = _req(
            "GET",
            f"{_BASE}/api/v1/market-indicators/prices",
            params={"symbols": ",".join(syms)},
            headers={"Authorization": f"Bearer {tok}", "Accept": "application/json"},
            timeout=timeout,
        )
        r.raise_for_status()
        rows = _extract_list(r.json())
    except Exception as e:
        log.warning(f"[toss] market indicator prices failed: {e}")
        return {}
    out = {}
    for p in rows:
        if not isinstance(p, dict):
            continue
        sym = str(p.get("symbol") or p.get("code") or p.get("indicatorCode") or "").upper()
        if sym not in syms:
            continue
        val = _first_num(p, _IND_VALUE_KEYS)
        chg = _first_num(p, _IND_CHG_KEYS)
        if val is None or chg is None or val <= 0:
            continue
        out[sym] = {"value": val, "change_pct": chg}
    return out


def get_price(ticker):
    """단일 종목 실시간 시세. Returns float 또는 None."""
    d = get_prices([ticker])
    info = d.get(ticker)
    return info["price"] if info else None


def _first_num(p, keys):
    for k in keys:
        v = _f(p.get(k))
        if v is not None:
            return v
    return None


# ── 실시간 시세 공용 캐시 ─────────────────────────────────────
# 여러 화면(종목 상세·모의투자·추세 셋업·스크리너·관심종목·섹터맵·봇 장중 체크)이 같은 종목을 겹쳐 부르므로
# 종목별로 짧게(기본 20초) 기억해 토스 호출 수를 줄인다. 만료된 종목만 200개씩 묶어 다시 받는다.
_PX_CACHE = {}                 # yfinance 티커 → (받은 시각, info)
_PX_LOCK = threading.Lock()
PX_TTL = 20
_PX_MAX = 4000                 # 넘으면 오래된 것부터 정리 (유니버스 약 1,100종목)
_PX_STATS = {"hits": 0, "fetched": 0, "calls": 0, "errors": 0}


def get_prices_cached(tickers, ttl=PX_TTL):
    """get_prices 와 같은 형식. 캐시에 ttl 초 안의 값이 있으면 그것을 쓰고, 나머지만 토스에 묻는다.
    토스 미설정·실패·미지원 종목은 결과에서 빠진다 → 호출하는 쪽이 기존 네이버/yfinance 로 채운다."""
    if not tickers or not is_enabled():
        return {}
    now = time.time()
    want = list(dict.fromkeys(t for t in tickers if t and is_eligible(t)))
    out, miss = {}, []
    with _PX_LOCK:
        for t in want:
            hit = _PX_CACHE.get(t)
            if hit and now - hit[0] < ttl:
                out[t] = hit[1]
            else:
                miss.append(t)
        _PX_STATS["hits"] += len(out)
    for i in range(0, len(miss), 200):
        part = miss[i:i + 200]
        try:
            got = get_prices(part)
        except Exception as e:
            log.warning(f"[toss] get_prices_cached 실패: {e}")
            got = {}
        _PX_STATS["calls"] += 1
        if not got:
            _PX_STATS["errors"] += 1
        ts = time.time()
        with _PX_LOCK:
            for t, info in got.items():
                _PX_CACHE[t] = (ts, info)
                out[t] = info
            _PX_STATS["fetched"] += len(got)
            if len(_PX_CACHE) > _PX_MAX:
                for k, _ in sorted(_PX_CACHE.items(), key=lambda kv: kv[1][0])[: len(_PX_CACHE) - _PX_MAX]:
                    _PX_CACHE.pop(k, None)
    return out


def price_cache_stats():
    with _PX_LOCK:
        return {**_PX_STATS, "size": len(_PX_CACHE)}


def change_pct(price, prev_close, info=None):
    """실시간 등락률: (현재가 − 전일 종가) / 전일 종가. 전일 종가가 없으면 토스 응답 값(있다면)."""
    try:
        if price and prev_close:
            return round((float(price) / float(prev_close) - 1) * 100, 2)
    except (TypeError, ValueError, ZeroDivisionError):
        pass
    if info:
        if info.get("prev_close") and price:
            return round((float(price) / info["prev_close"] - 1) * 100, 2)
        if info.get("change_pct") is not None:
            return round(float(info["change_pct"]), 2)
    return None


def get_price_info(ticker):
    """단일 종목 실시간 시세 + 부가 정보. → {"price", "currency", "timestamp", "session"} | None"""
    return get_prices([ticker]).get(ticker)


# 응답 스키마에 세션 구분 필드가 있는지 공식 문서로 확인하지 못해, 이름에 session·market status 류가
# 들어간 필드를 찾아 값으로 판별한다. 없으면 None → app.py 가 가격 비교로 판단한다.
_SESSION_KEYS = ("session", "marketstatus", "tradingstatus", "markettype", "pricetype", "tradingtype")
_EXT_WORDS = ("PRE", "AFTER", "EXTENDED", "OVERTIME", "POST", "NIGHT", "NXT", "OUT_OF_HOURS")


def _session_of(p):
    """→ "extended" | "regular" | None"""
    try:
        for k, v in p.items():
            if not isinstance(v, str) or not any(w in k.lower().replace("_", "") for w in _SESSION_KEYS):
                continue
            u = v.upper()
            if any(w in u for w in _EXT_WORDS):
                return "extended"
            if "REGULAR" in u or u in ("OPEN", "NORMAL"):
                return "regular"
    except Exception:
        pass
    return None


# ── 최근 체결 (실험실 실체결 계좌 전용) ─────────────────────────────
TRADES_MAX_RPS = 8              # 최근 1초의 호출이 이만큼이면 묻지 않음 (현재가 호출이 먼저, 한도 초당 15번)


def trades_room():
    """체결 · 1분봉을 더 물어봐도 되는지. 호출 기록(_PX_CALLS)은 현재가와 같이 씀"""
    return recent_price_calls(1.0) < TRADES_MAX_RPS


def _count_call():
    with _PX_CALLS_LOCK:
        _PX_CALLS.append(time.time())


def get_trades(ticker, timeout=3.0):
    """최근 체결 → [{"price", "volume", "timestamp"}] (당일 최근 최대 50건, 지난 페이지 없음). 거래가 없으면 [].
    미설정 · 실패 · 알 수 없는 응답 모양이면 None → 부르는 쪽이 1분봉 거래량으로 대신함."""
    if not is_enabled() or not is_eligible(ticker):
        return None
    try:
        tok = _get_token(timeout=timeout)
        if not tok:
            return None
        _count_call()
        r = _req("GET", f"{_BASE}/api/v1/trades", params={"symbol": to_toss_symbol(ticker), "count": 50},
                 headers={"Authorization": f"Bearer {tok}", "Accept": "application/json"}, timeout=timeout)
        r.raise_for_status()
        rows = _extract_list(r.json())
    except Exception as e:
        log.warning(f"[toss] trades {ticker} failed: {type(e).__name__}")
        return None
    out = []
    for p in rows:
        if not isinstance(p, dict):
            continue
        px, vol, ts = _f(p.get("price")), _f(p.get("volume")), p.get("timestamp")
        if px and vol and px > 0 and vol > 0 and ts is not None:
            out.append({"price": px, "volume": vol, "timestamp": ts})
    return out if out or not rows else None


def get_recent_minutes(ticker, count=20, timeout=3.0):
    """최근 1분봉 원본 → [{"timestamp", "high", "low", "close", "volume"}] | None(실패). 이름표 9:01 = 9:00:00~9:00:59 의 거래.
    차트용 get_minute_df 의 캐시와 섞이지 않게 따로 받음."""
    if not is_enabled() or not is_eligible(ticker):
        return None
    try:
        tok = _get_token(timeout=timeout)
        if not tok:
            return None
        _count_call()
        r = _req("GET", f"{_BASE}/api/v1/candles", params={"symbol": to_toss_symbol(ticker), "interval": "1m", "count": count, "adjusted": "true"},
                 headers={"Authorization": f"Bearer {tok}", "Accept": "application/json"}, timeout=timeout)
        r.raise_for_status()
        rows = _extract_list(r.json())
    except Exception as e:
        log.warning(f"[toss] recent minutes {ticker} failed: {type(e).__name__}")
        return None
    out = []
    for c in rows:
        z = {"timestamp": c.get("timestamp"), "high": _f(c.get("highPrice")), "low": _f(c.get("lowPrice")), "close": _f(c.get("closePrice")), "volume": _f(c.get("volume"))}
        if all(z.values()):
            out.append(z)
    return out


def night_check(tickers=("AAPL", "TSLA", "NVDA"), now=None):
    """토스가 미국 주간거래(뉴욕 20:00~04:00) 체결을 주는지 실제 응답으로 확인 (소유자 진단 /api/debug/toss?night=1 전용).
    가장 최근 주간거래와 그 앞 저녁(16~20시)의 1분봉 수 · 거래량, 최근 체결 50건 가운데 주간거래 것, 장 운영 시간 원문.
    토큰은 하나만 유효해(새로 받으면 앞의 것이 무효) 다른 프로세스에서 따로 확인하면 운영 앱의 토스가 끊긴다 → 앱 안에서만 부를 것."""
    import market.market_hours as mh
    from datetime import datetime, time as clock, timedelta
    ny = mh.TZ["US"]
    now = (now or datetime.now(ny)).astimezone(ny)
    day = next(d for d in (now.date() + timedelta(days=1 - i) for i in range(15))
               if mh.is_trading_day("US", d) and datetime.combine(d - timedelta(days=1), clock(*mh.US_NIGHT_OPEN), ny) < now)
    start = datetime.combine(day - timedelta(days=1), clock(*mh.US_NIGHT_OPEN), ny)
    end = min(now, datetime.combine(day, clock(*mh.US_PRE_OPEN), ny))

    def bars(t, a, b):
        L = [(datetime.fromisoformat(c["timestamp"]), c) for c in _get_candles_page(to_toss_symbol(t), before=b.isoformat(timespec="seconds"), interval="1m")[0]]
        L = [(x, c) for x, c in L if a < x <= b]                               # 이름표 = 봉이 끝난 시각
        return {"bars": len(L), "volume": sum(_f(c.get("volume")) or 0 for _, c in L), "last": [c for _, c in L[:3]]}
    out = {"now": now.isoformat(timespec="seconds"), "night": [start.isoformat(), end.isoformat(timespec="seconds")], "tickers": {}}
    try:
        r = _req("GET", f"{_BASE}/api/v1/market-calendar/US", headers=_headers(), timeout=_TIMEOUT)
        out["calendar"] = r.json().get("result")
    except Exception as e:
        out["calendar"] = type(e).__name__
    for t in tickers:
        try:
            L = get_trades(t)
            at = sorted(datetime.fromisoformat(z["timestamp"]) for z in L or [])
            out["tickers"][t] = {"night_minutes": bars(t, start, end), "evening_minutes": bars(t, start - timedelta(hours=4), start),
                                 "trades": None if L is None else {"count": len(L), "in_night": sum(start < x <= end for x in at), "oldest": str(at[0]) if at else None, "newest": str(at[-1]) if at else None}}
        except Exception as e:
            out["tickers"][t] = f"{type(e).__name__}: {str(e)[:100]}"
    return out


# ── 캔들 ───────────────────────────────────────────────────
def _get_candles_page(symbol, count=200, before=None, adjusted=True, interval="1d", raise_http=False):
    """토스 캔들 1페이지. Returns (list[dict], next_before).
    interval 기본 1d. 분봉·시간봉 값은 공식 문서를 확인하지 못해 get_intraday_df 가 후보값을 시도한다.
    raise_http=True 면 HTTP 오류(4xx 등)를 호출한 쪽으로 올려 '미지원 간격'을 구분할 수 있게 한다."""
    h = _headers()
    if not h:
        return [], None
    params = {
        "symbol": symbol,
        "interval": interval,
        "count": min(max(int(count), 1), 200),
        "adjusted": "true" if adjusted else "false",
    }
    if before:
        params["before"] = before
    try:
        r = _req("GET", f"{_BASE}/api/v1/candles", params=params, headers=h, timeout=_TIMEOUT)
        r.raise_for_status()
        j = r.json()
        return _extract_list(j), _extract_next_before(j)
    except Exception as e:
        if raise_http and isinstance(e, requests.HTTPError):
            raise
        log.warning(f"[toss] candles {symbol} {interval} failed: {e}")
        return [], None


def _candles_to_df(rows):
    """토스 캔들 dict 리스트 → yfinance 호환 DataFrame.
    컬럼: Open/High/Low/Close/Volume, tz-aware DatetimeIndex (오름차순).
    """
    recs = []
    for c in rows:
        ts = c.get("timestamp")
        o = _f(c.get("openPrice"));  hi = _f(c.get("highPrice"))
        lo = _f(c.get("lowPrice"));  cl = _f(c.get("closePrice"))
        vol = _f(c.get("volume")) or 0
        if ts is None or cl is None:
            continue
        recs.append((ts, o, hi, lo, cl, vol))
    if not recs:
        return None
    df = pd.DataFrame(recs, columns=["ts", "Open", "High", "Low", "Close", "Volume"])
    # 원래 시장 오프셋 보존 (KR +09:00 / US 등) → 로컬 거래일 날짜가 정확.
    # 단일 종목은 오프셋이 균일해 tz-aware로 유지됨. 혼합 시 UTC 폴백.
    ts = pd.to_datetime(df["ts"], utc=False, errors="coerce")
    if getattr(ts.dt, "tz", None) is None:
        ts = pd.to_datetime(df["ts"], utc=True, errors="coerce")
    df["ts"] = ts
    df = df.dropna(subset=["ts"]).set_index("ts").sort_index()
    df = df[~df.index.duplicated(keep="last")]
    df.index.name = "Date"
    return df


def _get_daily_df(symbol, min_bars):
    """일봉 DataFrame (필요한 만큼 페이지네이션, 60초 캐시)."""
    now = time.time()
    cached = _daily_cache.get(symbol)
    if cached and (now - cached[0] < _DAILY_TTL) and len(cached[1]) >= min_bars:
        return cached[1]

    rows = []
    before = None
    seen_before = set()
    # 200개씩, min_bars 채울 때까지 (최대 10페이지 = 2000봉 ≈ 8년)
    for _ in range(10):
        batch, next_before = _get_candles_page(symbol, count=200, before=before)
        if not batch:
            break
        rows.extend(batch)
        if len(rows) >= min_bars or len(batch) < 200:
            break
        # 다음 페이지: 응답의 nextBefore 우선, 없으면 가장 오래된 timestamp
        if not next_before:
            try:
                next_before = min(c.get("timestamp") for c in batch if c.get("timestamp"))
            except (ValueError, TypeError):
                break
        if not next_before or next_before in seen_before:
            break
        seen_before.add(next_before)
        before = next_before

    df = _candles_to_df(rows)
    if df is None or df.empty:
        return None
    _daily_cache[symbol] = (now, df)
    return df


def daily_bars_for(interval, min_bars):
    """주봉 · 월봉 min_bars 개를 만드는 데 필요한 일봉 수."""
    return max(min_bars * 6, 260) if interval == "1wk" else max(min_bars * 23, 520) if interval == "1mo" else min_bars


def resample_days(df, interval):
    """일봉 → 주봉(금요일 라벨) · 월봉(월말 라벨). 일봉이면 그대로."""
    if interval not in ("1wk", "1mo"):
        return df
    return df.resample("W-FRI" if interval == "1wk" else "ME").agg(_AGG).dropna(subset=["Close"])


def get_candles_df(ticker, interval="1d", min_bars=260, adjusted=True):
    """yfinance 호환 가격 DataFrame 반환 (토스 캔들 기반).
    interval: 1d / 1wk / 1mo  (주/월봉은 일봉 리샘플)
    실패 시 None.
    """
    if not is_enabled() or not is_eligible(ticker):
        return None
    sym = to_toss_symbol(ticker)

    df = _get_daily_df(sym, daily_bars_for(interval, min_bars))
    if df is None or df.empty:
        return None
    return resample_days(df, interval)


# ── 분봉 · 시간봉 (토스 1분봉 → 10분·1시간 리샘플) ─────────────────────────────
# 토스 /api/v1/candles 는 interval 1m(1분봉)과 1d(일봉)만 공식 지원한다 (5m·10m·1h·60m 미지원, 2026-11 사용자 확인).
# 그래서 분·시간봉은 1분봉을 받아 pandas 로 묶는다. 과거 구간은 app.py 가 yfinance 로 채우고 토스 구간으로 최신 부분을 덮어쓴다.
MINUTE_MAX_PAGES = 8            # 200봉 × 8 = 1600분 ≈ 정규장 4거래일 (한국·미국 모두 하루 390분)
MINUTE_TIME_BUDGET = 2.0        # 초. 이 시간을 넘기면 받은 데까지만 쓴다
SESSION_OPEN = {"KR": (9, 0), "US": (9, 30)}
EXCHANGE_TZ = {"KR": "Asia/Seoul", "US": "America/New_York"}
_AGG = {"Open": "first", "High": "max", "Low": "min", "Close": "last", "Volume": "sum"}
_minute_cache = {}              # toss_symbol → (ts, DataFrame)
_MINUTE_TTL = 20


def market_of(ticker):
    t = (ticker or "").upper()
    return "KR" if t.endswith(".KS") or t.endswith(".KQ") else "US"


def get_minute_df(ticker, max_pages=MINUTE_MAX_PAGES, time_budget=MINUTE_TIME_BUDGET):
    """토스 1분봉 (최근 → 과거로 페이지를 넘기며 최대 max_pages, time_budget 초 안에서).
    Returns DataFrame (거래소 시간대 tz-aware 인덱스, 오름차순) 또는 None."""
    if not is_enabled() or not is_eligible(ticker):
        return None
    sym = to_toss_symbol(ticker)
    now = time.time()
    hit = _minute_cache.get(sym)
    if hit and now - hit[0] < _MINUTE_TTL:
        return hit[1]
    rows, before, seen = [], None, set()
    t0 = time.time()
    for _ in range(max_pages):
        batch, nxt = _get_candles_page(sym, count=200, before=before, interval="1m")
        if not batch:
            break
        rows.extend(batch)
        if len(batch) < 200 or time.time() - t0 > time_budget:
            break
        if not nxt:
            try:
                nxt = min(c.get("timestamp") for c in batch if c.get("timestamp"))
            except (ValueError, TypeError):
                break
        if not nxt or nxt in seen:
            break
        seen.add(nxt)
        before = nxt
    df = _candles_to_df(rows)
    if df is None or df.empty:
        return None
    df = df.tz_convert(EXCHANGE_TZ[market_of(ticker)]) if getattr(df.index, "tz", None) is not None \
        else df.tz_localize("UTC").tz_convert(EXCHANGE_TZ[market_of(ticker)])
    _minute_cache[sym] = (now, df)
    return df


def resample_minutes(df, minutes, market):
    """1분봉 → N분봉. 버킷은 거래소 장 시작 시각에 맞춘다 (미국 1시간봉 = 09:30·10:30…, 한국 = 09:00·10:00…).
    라벨은 버킷 시작 시각(yfinance 와 같음). 거래 없는 버킷은 버린다."""
    if df is None or df.empty:
        return df
    oh, om = SESSION_OPEN[market]
    offset = pd.Timedelta(minutes=(oh * 60 + om) % minutes)
    out = (df[["Open", "High", "Low", "Close", "Volume"]]
           .resample(f"{minutes}min", origin="start_day", offset=offset, label="left", closed="left")
           .agg(_AGG).dropna(subset=["Close"]))
    return out


def get_intraday_df(ticker, interval):
    """토스 1분봉을 받아 5m / 10m / 1h 로 리샘플. Returns (df, n_minute) — 실패 시 (None, 0).
    가장 오래된 날은 1분봉이 중간부터 잘려 있을 수 있어(페이지 한도) 그날은 버리고 완전한 날부터 쓴다."""
    if interval not in ("5m", "10m", "1h"):
        return None, 0
    m1 = get_minute_df(ticker)
    if m1 is None or m1.empty:
        return None, 0
    days = m1.index.normalize()
    if days.nunique() > 1:
        m1 = m1[days > days.min()]
    market = market_of(ticker)
    out = resample_minutes(m1, {"5m": 5, "10m": 10}.get(interval, 60), market)
    return out, len(m1)


# ── 환율 ───────────────────────────────────────────────────
def get_exchange_rate(base="USD", quote="KRW"):
    """환율. Returns float 또는 None."""
    h = _headers()
    if not h:
        return None
    try:
        r = _req(
            "GET",
            f"{_BASE}/api/v1/exchange-rate",
            params={"baseCurrency": base, "quoteCurrency": quote},
            headers=h, timeout=_TIMEOUT,
        )
        r.raise_for_status()
        j = r.json() or {}
        # 응답이 dict 또는 {"data":{...}} 형태 가능
        if "rate" not in j and "midRate" not in j:
            inner = j.get("data") or j.get("result")
            if isinstance(inner, dict):
                j = inner
        rate = _f(j.get("rate")) or _f(j.get("midRate"))
        return rate if (rate and rate > 0) else None
    except Exception as e:
        log.warning(f"[toss] exchange_rate failed: {e}")
        return None


# ── 계좌 / 보유종목 ────────────────────────────────────────
def get_accounts():
    """연동된 계좌 목록. Returns list[{accountNo, accountSeq, accountType}]."""
    h = _headers()
    if not h:
        return []
    try:
        r = _req("GET", f"{_BASE}/api/v1/accounts", headers=h, timeout=_TIMEOUT)
        r.raise_for_status()
        return _extract_list(r.json())
    except Exception as e:
        log.warning(f"[toss] get_accounts failed: {e}")
        return []


def _holdings_for_account(account_seq):
    """단일 계좌 보유종목 조회. Returns list 또는 None(오류)."""
    h = _headers(account=account_seq)
    if not h:
        return None
    try:
        r = _req("GET", f"{_BASE}/api/v1/holdings", headers=h, timeout=_TIMEOUT)
        r.raise_for_status()
        result = (r.json() or {}).get("result") or {}
        items = result.get("items") or []
        out = []
        for it in items:
            out.append({
                "symbol":     (it.get("symbol") or "").upper(),
                "name":       it.get("name"),
                "market":     it.get("marketCountry"),   # KR / US
                "currency":   it.get("currency"),
                "quantity":   _f(it.get("quantity")),
                "avg_price":  _f(it.get("averagePurchasePrice")),
                "last_price": _f(it.get("lastPrice")),
                "account_seq": account_seq,
            })
        return out
    except Exception as e:
        log.warning(f"[toss] holdings(account={account_seq}) failed: {e}")
        return None


def get_account_holdings(account_seq=None):
    """보유종목 조회.
    - account_seq 지정: 해당 계좌만
    - 미지정: 연동된 '모든 계좌' 합산 (같은 종목은 수량 합산 + 가중평균 단가)
    Returns: list[{symbol, name, market, currency, quantity, avg_price, last_price}]
             또는 None (계좌 없음/실패)
    """
    if account_seq is not None:
        return _holdings_for_account(account_seq)

    accts = get_accounts()
    if not accts:
        return None

    merged = {}
    any_ok = False
    for a in accts:
        seq = a.get("accountSeq")
        items = _holdings_for_account(seq)
        if items is None:
            continue
        any_ok = True
        for it in items:
            key = (it["symbol"], it.get("market"))
            if key in merged:
                ex = merged[key]
                q1, q2 = (ex["quantity"] or 0), (it["quantity"] or 0)
                tot = q1 + q2
                if tot > 0:
                    ex["avg_price"] = (
                        (ex["avg_price"] or 0) * q1 + (it["avg_price"] or 0) * q2
                    ) / tot
                ex["quantity"] = tot
            else:
                merged[key] = dict(it)
    if not any_ok:
        return None
    return list(merged.values())
