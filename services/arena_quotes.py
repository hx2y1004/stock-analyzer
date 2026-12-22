"""AI 아레나 시세 — 2번 VM(arena_worker) HMAC 클라이언트 + 2티어 스냅샷 S1~S4 (PR 2).

· 2번 VM 주소는 환경변수 ARENA_WORKER_URL (사설망, 저장소에 IP 를 넣지 않는다), 공유 비밀은 INTERNAL_SHARED_SECRET.
  서명 규칙은 arena_worker.hmac_auth 그대로 (path 는 쿼리 포함 원문).
· 1티어: 2번 VM 한투 WS 1차 필터 확인가 (`/internal/quote` tier 1 · status ok).
· 2티어 S1: 토스 `get_prices` **무캐시** 직접 호출(`get_prices_cached` 금지) 최근 3회의 중앙값.
  3회 모두 timestamp 가 있고 지금부터 60초 안이어야 한다. yfinance 없음.
· S2: 2티어 지정가는 연속 2회 관통 + 누적 거래량 증가분 ≥ 주문 수량 × 5 — 토스 get_prices 에는 거래량이 없어서
  2번 VM 한투 REST 폴링(`polled.acml_vol`)이 있을 때만 통과 (services/arena_exchange.py 가 판정).
· S3: 손절선 ±5% 근접 종목은 watchlist 로 1티어 승격 요청. 2번 VM 이 s3_fallback_required 를 주면 S1 확인가로 비상 손절 판정.
· S4: 주문 직전 2번 VM 한투 REST 호가(need_orderbook=1) — 성공하면 T5(호가 체결), 토스 단독이면 시장가 거절.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections import deque
from datetime import datetime
from decimal import Decimal
from urllib.parse import urlencode, urlsplit

from arena_worker.hmac_auth import Signer
from services.arena_fx import dec

log = logging.getLogger("arena.quotes")

S1_SAMPLES = 3
S1_MAX_AGE_SEC = 60
POLL_MAX_AGE_SEC = 60
WORKER_TIMEOUT = 2.0
S3_FALLBACK_REASONS = ("slots_full", "t12_hold", "demoted", "stale_60s")   # ① 만석 ② T12 ③ 선점 강등 ④ T11 지연 60초↑

D = {}                      # 주입: worker(WorkerClient) · toss_prices(tickers) → dict · clock
_S1 = {}                    # ticker → deque[(price Decimal, trade_ts epoch|None, recv epoch)]
_S1_LOCK = threading.Lock()
_LAST = {}                  # ticker → (price Decimal, epoch, source) 마지막으로 확인한 가격 (평가 · 리더보드용, 원문 비공개)
_MISS = {}                  # M8: ticker → 마지막 복구 실패 시각 (ensure_last_price 60초 쿨다운)
MISS_COOLDOWN_SEC = 60


def init(deps):
    D.update(deps)
    _S1.clear()
    _LAST.clear()
    _MISS.clear()


def _now():
    return (D.get("clock") or time.time)()


class WorkerError(Exception):
    pass


class WorkerClient:
    """1번 → 2번 VM. 응답 본문 · 서명 · 비밀 값은 로그에 남기지 않는다."""

    def __init__(self, base_url, secret, http=None, clock=time.time, timeout=WORKER_TIMEOUT):
        self.base = (base_url or "").rstrip("/")
        self.signer = Signer(secret, clock=clock) if secret else None
        self.http = http
        self.timeout = timeout
        self.errors = 0

    @property
    def enabled(self):
        return bool(self.base and self.signer)

    def _call(self, method, path, params=None, body=None):
        if not self.enabled:
            raise WorkerError("worker_disabled")
        http = self.http
        if http is None:
            import requests as http
        pq = path + (("?" + urlencode(params)) if params else "")
        raw = json.dumps(body, separators=(",", ":")).encode("utf-8") if body is not None else b""
        headers = {"Content-Type": "application/json"}
        headers.update(self.signer.headers(method, pq, raw))
        try:
            if method == "GET":
                r = http.get(self.base + pq, headers=headers, timeout=self.timeout)
            else:
                r = http.post(self.base + pq, data=raw, headers=headers, timeout=self.timeout)
        except Exception as e:
            self.errors += 1
            raise WorkerError(f"worker_unreachable:{type(e).__name__}")
        if r.status_code != 200:
            self.errors += 1
            raise WorkerError(f"worker_http_{r.status_code}")
        try:
            return r.json()
        except Exception:
            self.errors += 1
            raise WorkerError("worker_bad_json")

    def quote(self, ticker, need_orderbook=False):
        return self._call("GET", "/internal/quote", {"ticker": ticker, "need_orderbook": "1" if need_orderbook else "0"})

    def watchlist(self, items):
        return self._call("POST", "/internal/watchlist", body={"items": items})

    def nxt_list(self):
        return self._call("GET", "/internal/nxt_list")

    def nxt_check(self, ticker):
        return self._call("GET", "/internal/nxt_check", {"ticker": ticker})

    def health(self):
        return self._call("GET", "/internal/health")


def from_env(http=None):
    return WorkerClient(os.environ.get("ARENA_WORKER_URL", "").strip(),
                        os.environ.get("INTERNAL_SHARED_SECRET", "").strip(), http=http)


def worker():
    return D.get("worker")


# ── S1: 토스 무캐시 3회 중앙값 ─────────────────────────
def parse_ts(v):
    """토스 timestamp → epoch 초 | None (ISO 문자열 · epoch 초/밀리초 모두 허용)."""
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        x = float(v)
        return x / 1000.0 if x > 1e12 else x
    s = str(v).strip()
    if s.replace(".", "", 1).isdigit():
        return parse_ts(float(s))
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            return None                          # 시간대 없는 값은 신선도 판단 불가 → 무효
        return dt.timestamp()
    except Exception:
        return None


def _toss_prices(tickers):
    fn = D.get("toss_prices")
    if fn is None:
        from services import toss_api
        fn = toss_api.get_prices               # 무캐시 직접 호출 (get_prices_cached 금지)
    try:
        return fn(list(tickers)) or {}
    except Exception as e:
        log.warning("[ARENA-Q] toss get_prices 실패: %s", type(e).__name__)
        return {}


def s1_sample(tickers, now=None):
    """토스 1회 조회 → 각 종목 샘플 1개 추가."""
    now = _now() if now is None else now
    got = _toss_prices(tickers)
    with _S1_LOCK:
        for t in tickers:
            row = got.get(t) or {}
            px = dec(row.get("price"))
            if px is None or px <= 0:
                continue
            _S1.setdefault(t, deque(maxlen=S1_SAMPLES)).append((px, parse_ts(row.get("timestamp")), now))
    return got


def s1_price(ticker, now=None, fill=True):
    """S1 확인가 (Decimal) | None. fill=True 면 3회가 찰 때까지 최대 3번 조회."""
    now = _now() if now is None else now
    for i in range(S1_SAMPLES if fill else 1):
        s1_sample([ticker], now)
        v = s1_value(ticker, now)
        if v is not None:
            return v
        if not fill:
            break
    return s1_value(ticker, now)


def s1_value(ticker, now=None):
    now = _now() if now is None else now
    with _S1_LOCK:
        dq = list(_S1.get(ticker) or [])
    if len(dq) < S1_SAMPLES:
        return None
    if any(ts is None or now - ts > S1_MAX_AGE_SEC or ts - now > 5 for _px, ts, _r in dq):
        return None
    vals = sorted(px for px, _ts, _r in dq)
    return vals[len(vals) // 2]


# ── 통합 조회 ─────────────────────────────────────────
def _ob(raw):
    if not isinstance(raw, dict):
        return None
    ask, bid = dec(raw.get("ask1")), dec(raw.get("bid1"))
    if not ask or not bid or ask <= 0 or bid <= 0:
        return None
    return {"ask1": ask, "bid1": bid, "ask1_qty": dec(raw.get("ask1_qty")), "bid1_qty": dec(raw.get("bid1_qty"))}


def _vol_int(v):
    """누적 거래량 → int (없거나 음수 · 비정상이면 None)."""
    x = dec(v)
    if x is None or not x.is_finite() or x < 0:
        return None
    return int(x)


def get_quote(ticker, need_orderbook=False, now=None, allow_s1=True):
    """→ dict(price Decimal|None, source, tier, status, trade_ts, recv_ts, stale_duration_sec, s3_required, s3_reasons,
    orderbook{ask1,bid1,...}|None, acml_vol int|None, polled_ts, filter_version, worker_error).
    status: 1티어는 2번 VM 판정 그대로, 그 외는 신선한 2티어 가격(toss_s1 · kis_rest)이 있으면 ok · 없으면 2번 VM 값 그대로 (구분은 tier · source).
    acml_vol: 1티어는 2번 VM /internal/quote 최상위 acml_vol(웹소켓 누적 거래량), 그 외는 신선한 REST 폴링 값."""
    now = _now() if now is None else now
    q = {"ticker": ticker, "price": None, "source": None, "tier": 0, "status": None, "trade_ts": None, "recv_ts": None,
         "stale_duration_sec": 0.0, "s3_required": False, "s3_reasons": [], "orderbook": None, "acml_vol": None,
         "polled_ts": None, "filter_version": None, "worker_error": None, "confirmed_price": None}
    w = worker()
    j = None
    if w is not None and getattr(w, "enabled", True):
        try:
            j = w.quote(ticker, need_orderbook=need_orderbook)
        except WorkerError as e:
            q["worker_error"] = str(e)
    else:
        q["worker_error"] = "worker_disabled"
    if isinstance(j, dict):
        q.update({"tier": int(j.get("tier") or 0), "status": j.get("status"), "trade_ts": j.get("trade_ts"),
                  "recv_ts": j.get("recv_ts"), "stale_duration_sec": float(j.get("stale_duration_sec") or 0),
                  "s3_required": bool(j.get("s3_fallback_required")), "s3_reasons": list(j.get("s3_reasons") or []),
                  "filter_version": j.get("filter_version"), "halt_reason": j.get("halt_reason")})
        cp = dec(j.get("confirmed_price"))
        q["confirmed_price"] = cp
        if q["tier"] == 1 and q["status"] == "ok" and cp is not None and cp > 0:
            q["price"], q["source"] = cp, "worker_t1"
        pol = j.get("polled") or {}
        pts = pol.get("ts")
        if pol and pts is not None and now - float(pts) <= POLL_MAX_AGE_SEC:
            q["acml_vol"] = _vol_int(pol.get("acml_vol"))
            q["polled_ts"] = float(pts)
            q["polled_price"] = dec(pol.get("price"))
        if q["tier"] == 1 and j.get("acml_vol") is not None:              # PR 5.1 — 지정가 거래량 검증
            v = _vol_int(j.get("acml_vol"))
            if v is not None:
                q["acml_vol"] = v
        if need_orderbook:
            q["orderbook"] = _ob(j.get("orderbook"))
    if q["price"] is None and allow_s1:
        v = s1_price(ticker, now)
        if v is not None:
            q["price"], q["source"] = v, "toss_s1"
        elif q.get("polled_price"):
            q["price"], q["source"] = q["polled_price"], "kis_rest"
    # M28: 2번 VM 은 WS 슬롯 밖 종목(tier 0 · 2)에 항상 stale 을 준다 — 60초 안의 2티어 가격을 확보했으면 정상 시세다.
    # 1티어의 실제 지연(S3 비상 손절 판단) · halted · t12_hold · 가격 없음은 그대로 둔다.
    if q["tier"] != 1 and q["price"] is not None and q.get("status") in (None, "stale"):
        q["status"] = "ok"
    if q["price"] is not None:
        _LAST[ticker] = (q["price"], now, q["source"])
    return q


def s3_fallback_needed(q):
    """S3-Fallback: 2번 VM 이 비상 경로를 요구하고, 사유가 ①~④ 중 하나 (④ = T11 시세 지연 60초 이상)."""
    if not q.get("s3_required"):
        return False
    rs = set(q.get("s3_reasons") or [])
    if rs & set(S3_FALLBACK_REASONS):
        return True
    return q.get("tier") == 1 and q.get("status") == "stale" and float(q.get("stale_duration_sec") or 0) >= 60


def last_price(ticker):
    hit = _LAST.get(ticker)
    return hit[0] if hit else None


def _latest_s1_raw(ticker, since):
    """토스 원본 샘플 중 since 이후 받은 가장 최근 가격 (신선도 검사 없음 — 장 마감 뒤 종가 · 평가 전용)."""
    with _S1_LOCK:
        dq = [x for x in (_S1.get(ticker) or []) if x[2] >= since]
    return dq[-1][0] if dq else None


def last_close(ticker, now):
    """M30 — 장 마감 조회 표시 전용 직전 종가 | None. get_quote(ticker, now=now) 가 방금 받아 둔 토스 원본을 먼저 쓰고
    (장중에 조회해 둔 _LAST 는 종가가 아닐 수 있어 토스가 실패했을 때만), 네트워크 · 캐시 쓰기 없음. 주문 · 청산 판정에 쓰지 않는다."""
    raw = _latest_s1_raw(ticker, now)
    return raw if raw is not None else last_price(ticker)


def ensure_last_price(ticker, now=None):
    """M8 — 평가용 마지막 가격. _LAST 에 있으면 그대로(네트워크 0). 비어 있으면(재시작 직후)
    60초 실패 쿨다운을 지나야 get_quote 1회 → 2번 VM · 토스 S1 · 2티어 폴링 가격.
    그래도 없으면(장 마감 뒤 토스 체결 시각이 60초보다 오래돼 S1 확인가가 안 됨) 방금 받은 토스 원본 최종가를
    평가 전용으로 쓴다 (추가 호출 없음, source toss_last). 모두 실패면 쿨다운 기록 후 None."""
    hit = _LAST.get(ticker)
    if hit:
        return hit[0]
    now = _now() if now is None else now
    miss = _MISS.get(ticker)
    if miss is not None and now - miss < MISS_COOLDOWN_SEC:
        return None
    px = None
    try:
        px = get_quote(ticker, need_orderbook=False, now=now, allow_s1=True).get("price")
        if px is None:
            raw = _latest_s1_raw(ticker, now)
            if raw is not None and raw > 0:
                _LAST[ticker] = (raw, now, "toss_last")
                px = raw
    except Exception as e:
        log.warning("[ARENA-Q] 최종가 복구 실패 %s: %s", ticker, type(e).__name__)
        px = None
    if px is None:
        _MISS[ticker] = now
        return None
    _MISS.pop(ticker, None)
    return _LAST[ticker][0] if ticker in _LAST else px


def remember(ticker, price, now=None, source="fill"):
    if price is not None:
        _LAST[ticker] = (Decimal(str(price)), _now() if now is None else now, source)


def push_watchlist(items):
    w = worker()
    if w is None or not getattr(w, "enabled", True):
        return None
    try:
        return w.watchlist(items)
    except WorkerError as e:
        log.warning("[ARENA-Q] watchlist 동기화 실패: %s", e)
        return None
