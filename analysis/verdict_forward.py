"""종목 상세 종합 판정 전진 기록 (sa-v232 S1).

- 기록: `/api/analyze` 가 새로 계산한 일봉 판정(verdict · score)을 종목당 하루 1건 월별 AiCache 에 남긴다
  (`record_view`, 백그라운드 실행 · 외부 호출 0).
- 정산: 봇 장 마감 배치 끝(app._on_roi_batch)에서 배치 일봉으로 20 · 60거래일 수익률, 지수(^KS11 · ^GSPC) 1회 조회로
  초과수익을 채운다 (`settle_batch`). 배치 유니버스 밖 종목은 일봉이 없어 정산되지 않는다.
- 요약: `summary` — 캐시만 읽음, 외부 호출 0. 사용자가 조회한 종목만 기록되므로 조회 편향이 있다.

모든 AiCache 접근은 use_mem=False (메모리 LRU 에 올리지 않음).
"""
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

KST = ZoneInfo("Asia/Seoul")
PREFIX = "detail_verdict_fwd:"
TTL = 365 * 86400
MONTH_CAP = 500
HORIZONS = (20, 60)
VERDICTS = ("강한 매수", "매수", "중립 / 관망", "매도", "강한 매도")
BIAS_NOTE = "사용자 조회 종목 기준 (조회 편향 주의)"


def _key(month):
    return PREFIX + month


def _month(d):
    return d.strftime("%Y-%m")


def _get(ai_cache, month):
    try:
        hit = ai_cache.get(_key(month), use_mem=False)
    except Exception:
        return {}
    v = hit[0] if hit else None
    return dict(v) if isinstance(v, dict) else {}


def _put(ai_cache, month, payload):
    ai_cache.put(_key(month), None, "detail_verdict_fwd", payload, None, TTL, use_mem=False)


def _num(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if v == v and v not in (float("inf"), float("-inf")) else None


def market_of(ticker):
    return "KR" if str(ticker).upper().endswith((".KS", ".KQ")) else "US"


def record_view(ticker, name, market, ai_result, price, ai_cache, today=None):
    """종합 판정 1건 기록 → True(새로 기록) / False(스킵: 값 없음 · 이미 기록 · 월 500건 상한)."""
    if ai_cache is None or not ticker or not isinstance(ai_result, dict):
        return False
    verdict = ai_result.get("verdict")
    score = _num(ai_result.get("score"))           # analyze_signals: "score" = combined_score
    px = _num(price)
    if not verdict or not isinstance(verdict, str) or px is None or px <= 0:
        return False
    today = today or datetime.now(KST).date()
    t = str(ticker).upper()
    k = f"{today.isoformat()}:{t}"
    month = _month(today)
    cur = _get(ai_cache, month)
    if k in cur or len(cur) >= MONTH_CAP:
        return False
    cur[k] = {"d": today.isoformat(), "t": t, "n": name or t, "m": market or market_of(t),
              "verdict": verdict, "score": round(score, 1) if score is not None else None,
              "price": round(px, 4), "r20": None, "r60": None, "bm20": None, "bm60": None, "ex20": None, "ex60": None}
    _put(ai_cache, month, cur)
    return True


def _months_back(today, n):
    y, m = today.year, today.month
    out = []
    for _ in range(n):
        out.append(f"{y:04d}-{m:02d}")
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    return out


def _bars_after(df, d):
    """일봉 df 에서 날짜 > d 인 (date, close) 목록 (NaN 제외)."""
    out = []
    try:
        closes = df["Close"]
    except Exception:
        return out
    for idx, c in closes.items():
        v = _num(c)
        if v is None or v <= 0:
            continue
        bd = idx.date() if hasattr(idx, "date") else idx
        if isinstance(bd, datetime):
            bd = bd.date()
        if bd > d:
            out.append((bd, v))
    out.sort()
    return out


def _bm_points(rows):
    out = []
    for r in rows or []:
        try:
            if isinstance(r, dict):
                ds, c = r.get("date"), r.get("close")
            else:
                ds, c = r[0], r[1]
            bd = ds if isinstance(ds, date) else date.fromisoformat(str(ds)[:10])
            v = _num(c)
            if v and v > 0:
                out.append((bd, v))
        except (TypeError, ValueError, IndexError):
            continue
    out.sort()
    return out


def _close_le(pts, d):
    v = None
    for bd, c in pts:
        if bd <= d:
            v = c
        else:
            break
    return v


def settle_batch(market, data, fetch_benchmark, ai_cache, today=None):
    """최근 6개월 기록 중 이 시장 · r60 미정산 건을 배치 일봉으로 정산 → 바뀐 건수. 지수 조회 1회(실패면 지수만 생략)."""
    if ai_cache is None or not data:
        return 0
    today = today or datetime.now(KST).date()
    months = _months_back(today, 6)
    loaded = {m: _get(ai_cache, m) for m in months}
    todo = [(m, k, e) for m, cur in loaded.items() for k, e in cur.items()
            if isinstance(e, dict) and e.get("m") == market and e.get("r60") is None and data.get(e.get("t")) is not None]
    if not todo:
        return 0
    bm = None
    if fetch_benchmark is not None:
        try:
            bm = _bm_points(fetch_benchmark("^KS11" if market == "KR" else "^GSPC", lookback_days=400))
        except Exception:
            bm = None
    changed, months_dirty = 0, set()
    for m, k, e in todo:
        try:
            d0 = date.fromisoformat(e["d"])
            p0 = _num(e.get("price"))
        except (KeyError, TypeError, ValueError):
            continue
        if not p0:
            continue
        bars = _bars_after(data[e["t"]], d0)
        b0 = _close_le(bm, d0) if bm else None
        upd = False
        for h in HORIZONS:
            if e.get(f"r{h}") is not None or len(bars) < h:
                continue
            bd, c = bars[h - 1]
            e[f"r{h}"] = round((c / p0 - 1) * 100, 2)
            upd = True
            b1 = _close_le(bm, bd) if bm else None
            if b0 and b1:
                e[f"bm{h}"] = round((b1 / b0 - 1) * 100, 2)
                e[f"ex{h}"] = round(e[f"r{h}"] - e[f"bm{h}"], 2)
        if upd:
            changed += 1
            months_dirty.add(m)
    for m in months_dirty:
        _put(ai_cache, m, loaded[m])
    return changed


def _agg(xs, h):
    r = [e[f"r{h}"] for e in xs if e.get(f"r{h}") is not None]
    ex = [e[f"ex{h}"] for e in xs if e.get(f"ex{h}") is not None]
    return {f"n{h}": len(r),
            f"avg_r{h}": round(sum(r) / len(r), 2) if r else None,
            f"avg_ex{h}": round(sum(ex) / len(ex), 2) if ex else None,
            f"win{h}_pct": round(sum(1 for v in r if v > 0) / len(r) * 100, 1) if r else None}


def summary(ai_cache, months=6, today=None):
    """판정 등급별 20 · 60거래일 사후 성과 (캐시만 읽음, 외부 호출 0)."""
    today = today or datetime.now(KST).date()
    rows = []
    if ai_cache is not None:
        for m in _months_back(today, months):
            rows += [e for e in _get(ai_cache, m).values() if isinstance(e, dict)]
    order = {v: i for i, v in enumerate(VERDICTS)}
    by = {}
    for e in rows:
        by.setdefault(e.get("verdict") or "?", []).append(e)
    by_verdict = [{"verdict": v, "count": len(xs), **_agg(xs, 20), **_agg(xs, 60)}
                  for v, xs in sorted(by.items(), key=lambda kv: (order.get(kv[0], 99), kv[0]))]
    return {"total": len(rows), "n20": sum(1 for e in rows if e.get("r20") is not None),
            "n60": sum(1 for e in rows if e.get("r60") is not None),
            "markets": {mk: sum(1 for e in rows if e.get("m") == mk) for mk in ("KR", "US")},
            "by_verdict": by_verdict, "months": months, "since": _months_back(today, months)[-1],
            "bias_note": BIAS_NOTE,
            "basis": "종목 상세 일봉 종합 판정(첫 계산 시점 가격) 이후 20 · 60번째 거래일 종가, 지수 KOSPI · S&P 500 같은 구간"}
