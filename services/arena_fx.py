"""AI 아레나 환율 — 토스 환율 + 네이버 FX_USDKRW 교차검증 (PR 2).

규칙
· 1380 같은 고정값 폴백 없음. yfinance 없음.
· 두 소스 모두 응답: 괴리 > 0.5% 면 거절, 아니면 두 값 평균 (PR 1 실측 평소 괴리 0.0371%).
· 한쪽만 응답: 마지막 양쪽 일치 환율과 ±1.0% 안일 때만 허용 + `single_source` 경고 로그(기준 환율 나이 포함),
  1.0% 초과 · 기준 환율 없음이면 거절.
· 둘 다 실패 또는 받은 값이 10분 넘게 지났으면 503.
· 환전 스프레드 0.15% (services/arena_exchange.py 가 적용).
반환은 (rate: Decimal 소수 4자리, as_of: epoch 초, source: str).
"""
from __future__ import annotations

import logging
import threading
import time
from decimal import Decimal, ROUND_HALF_UP

log = logging.getLogger("arena.fx")

SPREAD = Decimal("0.0015")
MAX_DIVERGENCE = Decimal("0.005")
SINGLE_MAX_DEV = Decimal("0.01")
MAX_AGE_SEC = 600
FETCH_TTL_SEC = 20                # 같은 소스를 20초 안에 다시 부르지 않는다 (주문 폭주 대비)
NAVER_FX_URL = "https://m.stock.naver.com/front-api/marketIndex/productDetail?category=exchange&reutersCode=FX_USDKRW"
Q4 = Decimal("0.0001")

D = {}                            # 주입: toss_rate() · naver_rate() → float|None, clock, load_agreed/save_agreed
_LOCK = threading.Lock()
_MEMO = {}                        # 소스 → (받은 시각, 값|None)
_AGREED = {"rate": None, "ts": None}


class FxError(Exception):
    def __init__(self, code, msg, status=503):
        super().__init__(msg)
        self.code, self.msg, self.status = code, msg, status


def init(deps):
    D.update(deps)
    _MEMO.clear()
    _GOOD.clear()
    _AGREED.update({"rate": None, "ts": None})
    try:
        got = D["load_agreed"]() if D.get("load_agreed") else None
        if got and got.get("rate"):
            _AGREED.update({"rate": Decimal(str(got["rate"])), "ts": float(got["ts"])})
    except Exception:
        pass


def _now():
    return (D.get("clock") or time.time)()


def dec(x):
    """원장 경계 숫자 변환: float · 문자열 → Decimal(str(x)). bool · NaN · 무한대 · 숫자 아님은 None."""
    if x is None or isinstance(x, bool):
        return None
    try:
        v = Decimal(str(x).replace(",", "").strip())
    except Exception:
        return None
    return v if v.is_finite() else None


def _default_toss():
    from services import toss_api
    if not toss_api.is_enabled():
        return None
    return toss_api.get_exchange_rate("USD", "KRW")


def _parse_iso_ts(v):
    try:
        from datetime import datetime
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def _default_naver():
    """→ (값, 체결 시각 epoch|None). 응답의 localTradedAt 은 있을 때만 쓴다 (필드 존재는 운영 미확인)."""
    import requests
    r = requests.get(NAVER_FX_URL, headers={"User-Agent": "Mozilla/5.0"}, timeout=3)
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}")
    res = (r.json() or {}).get("result") or {}
    return res.get("closePrice"), _parse_iso_ts(res.get("localTradedAt")) if res.get("localTradedAt") else None


_GOOD = {}                        # 소스 → (as_of, 값) 마지막 성공 (평가용 · 상태 표시용, 거래 판정에는 안 씀)


def _fetch(name, fn, now):
    """→ (as_of, 값|None). 이번(20초 메모 안) 조회가 실패하면 값 None — 예전 성공값으로 '응답한 것처럼' 하지 않는다.
    as_of = 소스가 준 시각(있으면) · 없으면 받은 시각."""
    hit = _MEMO.get(name)
    if hit and now - hit[0] < FETCH_TTL_SEC:
        return hit[1], hit[2]
    val, as_of = None, now
    try:
        raw = fn()
        if isinstance(raw, tuple):
            raw, ts = raw[0], raw[1]
            as_of = float(ts) if ts else now
        v = dec(raw)
        val = v if (v is not None and v > 0) else None
    except Exception as e:
        log.warning("[ARENA-FX] %s 실패: %s", name, type(e).__name__)
    _MEMO[name] = (now, as_of, val)
    if val is not None:
        _GOOD[name] = (as_of, val)
    return as_of, val


def get_rate(now=None):
    """→ (rate Decimal, as_of epoch, source). 실패는 FxError(503)."""
    now = _now() if now is None else now
    with _LOCK:
        ta, tv = _fetch("toss", D.get("toss_rate") or _default_toss, now)
        na, nv = _fetch("naver", D.get("naver_rate") or _default_naver, now)
        fresh = []
        if tv is not None and now - ta <= MAX_AGE_SEC:
            fresh.append(("toss", tv, ta))
        if nv is not None and now - na <= MAX_AGE_SEC:
            fresh.append(("naver", nv, na))
        if not fresh:
            stale = tv is not None or nv is not None          # 응답은 왔지만 체결 시각이 10분 넘게 지남
            raise FxError("fx_stale" if stale else "fx_unavailable",
                          "환율 수신 시각이 10분을 넘었습니다" if stale else "환율을 받지 못했습니다")
        if len(fresh) == 2:
            a, b = fresh[0][1], fresh[1][1]
            mid = (a + b) / 2
            div = abs(a - b) / mid
            if div > MAX_DIVERGENCE:
                log.warning("[ARENA-FX] 괴리 %.4f%% 거절 (toss=%s naver=%s)", float(div * 100), a, b)
                raise FxError("fx_divergence", f"환율 소스 괴리 {float(div * 100):.3f}% > 0.5%")
            rate = mid.quantize(Q4, ROUND_HALF_UP)
            as_of = min(fresh[0][2], fresh[1][2])
            _AGREED.update({"rate": rate, "ts": as_of})
            try:
                if D.get("save_agreed"):
                    D["save_agreed"]({"rate": str(rate), "ts": as_of})
            except Exception:
                pass
            return rate, as_of, "toss+naver"
        name, v, ts = fresh[0]
        base, bts = _AGREED["rate"], _AGREED["ts"]
        if base is None:
            raise FxError("fx_single_unverified", "환율 소스 1개만 응답했고 비교할 기준 환율이 없습니다")
        dev = abs(v - base) / base
        age = int(now - bts) if bts else -1
        if dev > SINGLE_MAX_DEV:
            log.warning("[ARENA-FX] single_source %s 거절: 기준 대비 %.3f%% (기준 나이 %ss)", name, float(dev * 100), age)
            raise FxError("fx_single_deviation", f"단일 소스 환율이 기준 대비 {float(dev * 100):.3f}% 벗어남")
        log.warning("[ARENA-FX] single_source %s 허용: 기준 대비 %.3f%% · 기준 환율 나이 %ss", name, float(dev * 100), age)
        return v.quantize(Q4, ROUND_HALF_UP), ts, f"{name}:single_source"


def last_agreed():
    return dict(_AGREED)


def valuation_rate():
    """평가 · 리더보드용 환율 (거래 판정 아님, 외부 호출 없음): 마지막 양쪽 일치 → 마지막 단일 성공 → None. 고정값 폴백 없음."""
    if _AGREED["rate"] is not None:
        return _AGREED["rate"]
    goods = sorted(_GOOD.values(), key=lambda x: x[0], reverse=True)
    return goods[0][1].quantize(Q4, ROUND_HALF_UP) if goods else None


def divergence_status(now=None):
    """관리자 상태용: 최근 조회 값과 괴리 (외부 호출 없음)."""
    now = _now() if now is None else now
    t, n = _MEMO.get("toss"), _MEMO.get("naver")
    tv, nv = (t[2] if t else None), (n[2] if n else None)
    out = {"toss": str(tv) if tv else None, "naver": str(nv) if nv else None,
           "toss_age_sec": round(now - t[0], 1) if t else None, "naver_age_sec": round(now - n[0], 1) if n else None,
           "divergence_pct": None, "last_agreed": str(_AGREED["rate"]) if _AGREED["rate"] else None}
    if tv and nv:
        out["divergence_pct"] = round(float(abs(tv - nv) / ((tv + nv) / 2) * 100), 4)
    return out
