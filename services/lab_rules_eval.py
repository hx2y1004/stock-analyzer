"""커스텀 봇의 추가 조건 계산. 숫자만 받아 숫자 · 까닭을 돌려줌 (네트워크 · DB 없음, 시험하기 쉽게 lab_runner 와 나눔).

일봉은 정규장이 끝난 봉만 오래된 순으로 [(날짜, 시, 고, 저, 종[, 거래량])], 1분봉은 (개장 뒤 몇 분째, 시, 고, 저, 종, 거래량).
  2A : 56봉 이상 — 20 · 50일선, RSI, 55일 고가, 경과 시간으로 보정한 거래량 배수, 그날 본장 등락률 · 거래대금
  2B : 130봉 이상 — 120일선(위치 · 방향), 120일 수익률, 보유 종목의 VWAP 이탈
"""
import math

BARS_A, BARS_B, BARS = 56, 130, 140       # 필요한 일봉 수 · 한 번에 받는 일봉 수
#             이름, 최소, 최대 (None 이면 켜고 끄기)
CONDITIONS = {"above_ma20": None, "above_ma50": None, "rsi_min": (0, 100), "rsi_max": (0, 100), "high55_gap_max_pct": (0, 100), "live_vol_ratio_min": (0.1, 100),
              "above_ma120": None, "ma120_rising": None, "ret120_min_pct": (-100, 1000)}
DEEP = ("above_ma120", "ma120_rising", "ret120_min_pct")
VOL_MINUTES = 5                           # 개장 뒤 이만큼 지나야 거래량 배수를 믿음


def active(c):
    """켜 둔 조건만 → {이름: 값}"""
    return {k: v for k, v in (c or {}).items() if v is not None and v is not False}


def rsi(closes, n=14):
    """와일더 방식 RSI. 첫 n 개는 단순 평균"""
    d = [b - a for a, b in zip(closes, closes[1:])]
    if len(d) < n:
        return None
    up, dn = sum(max(x, 0) for x in d[:n]) / n, sum(max(-x, 0) for x in d[:n]) / n
    for x in d[n:]:
        up, dn = (up * (n - 1) + max(x, 0)) / n, (dn * (n - 1) + max(-x, 0)) / n
    return 100. if dn == 0 and up > 0 else 50. if dn == 0 else 100 - 100 / (1 + up / dn)


def indicators(rows):
    """끝난 일봉 → 조건에 쓰는 값. 봉이 모자란 값은 넣지 않음"""
    c, n = [r[4] for r in rows], len(rows)
    out, ma = {"bars": n}, lambda k, end=0: sum(c[n - end - k:n - end]) / k
    v = [r[5] for r in rows[-20:] if len(r) > 5 and r[5] is not None and math.isfinite(r[5]) and r[5] > 0]
    if len(v) == 20:
        out["vol20"] = sum(v) / 20
    if n >= BARS_A:
        out.update(ma20=ma(20), ma50=ma(50), rsi=rsi(c), high55=max(r[2] for r in rows[-55:]))
    if n >= BARS_B:
        out.update(ma120=ma(120), ma120_before=ma(120, 10), close120=c[-120])
    return out


def live_vol_ratio(bars, vol20, elapsed, total):
    """오늘 거래량이 평소 같은 시각의 몇 배인지 = 지금까지 거래량 ÷ (20일 평균 × 지난 시간 비율)"""
    if not bars or not vol20 or elapsed < VOL_MINUTES or total <= 0:
        return None
    return sum(b[5] for b in bars) / (vol20 * min(1, elapsed / total))


def reg_change_ok(u, x):
    return x >= u["reg_change_min_pct"]


def reg_turnover_ok(u, x):
    lo, hi = u["reg_turnover_usd_min"], u["reg_turnover_usd_max"]
    return (lo or 0) <= x <= (math.inf if hi is None else hi)


def failed(cond, ind, px, vol_ratio=None):
    """채우지 못한 첫 조건의 까닭 | None(모두 통과). 값을 모르면 통과시키지 않음"""
    c, ind = active(cond), ind or {}
    if not c:
        return None
    if any(k != "live_vol_ratio_min" for k in c) and ind.get("bars", 0) < (BARS_B if any(k in c for k in DEEP) else BARS_A):
        return "일봉이 모자라 조건 확인 안 됨"
    if "above_ma20" in c and px <= ind["ma20"]:
        return "20일선 아래"
    if "above_ma50" in c and px <= ind["ma50"]:
        return "50일선 아래"
    if "rsi_min" in c and ind["rsi"] < c["rsi_min"] or "rsi_max" in c and ind["rsi"] > c["rsi_max"]:
        return f"RSI {ind['rsi']:.0f}"
    if "high55_gap_max_pct" in c and px < ind["high55"] * (1 - c["high55_gap_max_pct"] / 100):
        return "55일 고가에서 멀리 떨어짐"
    if "above_ma120" in c and px <= ind["ma120"]:
        return "120일선 아래"
    if "ma120_rising" in c and ind["ma120"] <= ind["ma120_before"]:
        return "120일선 하락 중"
    if "ret120_min_pct" in c and (px / ind["close120"] - 1) * 100 < c["ret120_min_pct"]:
        return "120일 수익률 부족"
    if "live_vol_ratio_min" in c:
        if vol_ratio is None:
            return "거래량 확인 안 됨"
        if vol_ratio < c["live_vol_ratio_min"]:
            return f"거래량 {vol_ratio:.1f}배"
    return None


def vwap_loss(bars, since=0):
    """보유한 뒤(since 분째부터) VWAP 위에서 마감한 적이 있고, 마지막 두 분봉이 모두 VWAP 아래에서 마감했는지"""
    pv = v = 0
    side = []
    for b in bars:
        pv, v = pv + (b[2] + b[3] + b[4]) / 3 * b[5], v + b[5]
        if v > 0 and b[0] >= since:
            side.append(b[4] - pv / v)
    return len(side) > 2 and side[-1] < 0 and side[-2] < 0 and any(x > 0 for x in side)


# ── 나눠서 익절 ─────────────────────────────────────────────────────────
def stage_total(stages, base, k):
    """k 단계까지 팔아야 하는 주수의 합. 비율의 합이 100 이면 마지막 단계에서 모두"""
    return min(base, math.floor(base * sum(s["sell_pct"] for s in stages[:k]) / 100 + 1e-9))


def stage_reached(stages, entry, px):
    """지금 가격이 넘은 가장 높은 단계(0 = 없음). 한 번에 여러 단계를 넘었으면 그 가운데 마지막"""
    return max((i for i, s in enumerate(stages, 1) if px >= entry * (1 + s["pct"] / 100) - 1e-9), default=0)
