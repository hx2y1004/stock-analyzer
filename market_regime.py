"""시장 흐름 공통 헬퍼 — AI 봇 3종 · 종목 상세(/stock/<ticker>) 공용. 새 스레드 · 외부 호출 0.

① 동적 주도 섹터 Top 2 (시장별 KR / US 독립, 테마 하드코딩 없음)
   screener_snapshots(섹터맵 15분 가격 · AI 봇 배치 일봉에서 만든 ret20 · ret5) 로 섹터별 시가총액 가중 평균 수익률을 낸다.
   기준 수익률은 시장 전체에서 값이 있는 비율이 절반 이상인 첫 항목: 20일(ret20) → 5일(ret5) → 당일(change_pct).
   '지주·기타'(etc) 와 3종목 미만 섹터는 제외하고 상위 2개. 메모리 캐시 30분(봇 배치는 force=True 로 그날 1회 새로).

② 강세장 Risk-Off 완화 (bull_override)
   대표 지수(KR: KOSPI · US: S&P 500) 종가 > MA20 이고 최근 5거래일 수익률 > 0 이고 VIX < 28 → True ('경계 · 지수 강세').
   지수가 20일선 아래 · 5일 수익률 ≤ 0 · VIX ≥ 28 · 자료 없음이면 False (기존 엄격한 Risk-Off 그대로).
   지수 자료는 app 이 넘겨 주는 '이미 조회된' 캐시만 쓴다 (홈 시황 캐시 · 벤치마크 캐시 · market_breadth_daily 지수 종가).

대조군 '기준선 정량'(baseline_quant)은 이 모듈의 어떤 보정도 받지 않는다 — 호출하는 쪽(bot_engine)에서 CONTROL_KEYS 로 거른다.
"""
import json
import math
import os
import threading
import time

D = {}                                  # app.py 가 넘겨주는 의존성: app, db, Snapshot(모델), index_trend(market), vix()

EXCLUDE_SECTORS = {"etc"}               # 지주·기타
MIN_MEMBERS = 3
TOP_N = 2
LEADING_BONUS = 6                       # 주도 섹터 소속 정량 1차 가산점 (상한 100)
BULL_VIX_MAX = 28.0
BULL_LABEL = "경계 · 지수 강세"
INDEX_NAME = {"KR": "KOSPI", "US": "S&P 500"}
LEADING_TTL = 30 * 60
MIN_ADV_RATIO = 0.50                    # 주도 섹터(20일): 기준 수익률이 플러스인 종목 비율 50% 이상 (초대형주 1~2개 쏠림 착시 차단)
TODAY_ADV_RATIO = 0.60                  # 오늘의 주도 섹터: 당일 상승 종목 60% 이상 동반 상승
TODAY_VOL_MIN_N = 3                     # 거래량 가중: 섹터 안 거래량 배수 3종목 이상일 때만
TODAY_VOL_CLAMP = (0.7, 2.0)            # score = 등락률 × clamp(섹터 거래량 배수 중앙값, 0.7, 2.0)
BULL_TTL = 10 * 60
# 20일선 눌림목 (균형형 · 안정형, 주도 섹터만): 종가 > MA60 · MA20 대비 -2% ~ +3% · RSI 40~58
PULLBACK = {"ma20_gap_min": -2.0, "ma20_gap_max": 3.0, "rsi_min": 40.0, "rsi_max": 58.0}
PULLBACK_BOTS = ("balanced_swing", "conservative_value")
BASES = (("ret20", "20일"), ("ret5", "5일"), ("change_pct", "당일"))

HERE = os.path.dirname(os.path.abspath(__file__))
_CACHE = {"leading": {}, "bull": {}, "ret20": {}}
_LOCK = threading.Lock()
_UNI = {"map": None, "names": None}


def init(deps):
    D.update(deps)


def _f(v):
    try:
        v = float(v)
        return None if (math.isnan(v) or math.isinf(v)) else v
    except (TypeError, ValueError):
        return None


# ── 섹터 유니버스 (sector_universe.json, 1회 읽기) ─────────────────────────────
def _universe():
    if _UNI["map"] is None:
        with _LOCK:
            if _UNI["map"] is None:
                m, names = {}, {}
                try:
                    with open(os.path.join(HERE, "sector_universe.json"), encoding="utf-8") as f:
                        u = json.load(f)
                    for mk in ("KR", "US"):
                        names[mk] = {k: n for k, n in ((u.get("sectors") or {}).get(mk) or [])}
                        for t, v in (u.get(mk) or {}).items():
                            if (v or {}).get("sector"):
                                m[t.upper()] = (mk, v["sector"])
                except Exception:
                    pass
                _UNI["names"], _UNI["map"] = names, m
    return _UNI["map"], _UNI["names"]


def sector_of(ticker):
    """→ (market, sector_key) | None — sector_universe.json 기준."""
    return _universe()[0].get((ticker or "").upper())


def sector_name(market, key):
    return (_universe()[1].get(market) or {}).get(key, key)


# ── ① 주도 섹터 (순수 계산) ─────────────────────────────────────────────────────
def pick_basis(rows):
    """값이 있는 비율이 절반 이상인 첫 기준 (ret20 → ret5 → change_pct). 모두 부족하면 가장 많이 채워진 것."""
    rows = list(rows)
    if not rows:
        return None, None
    best = None
    for key, label in BASES:
        n = sum(1 for r in rows if _f(r.get(key)) is not None)
        if n * 2 >= len(rows) and n:
            return key, label
        if n and (best is None or n > best[2]):
            best = (key, label, n)
    return (best[0], best[1]) if best else (None, None)


def sector_returns(rows, key=None, label=None):
    """섹터별 시가총액 가중 수익률 · 확산도 {sector: {ret_pct, adv_count, total_count, basis}} (모든 섹터, 지주·기타 포함).
    key 를 안 주면 pick_basis 로 고른다(20일 → 5일 → 당일). total_count = 기준 값이 있는 종목 수, adv_count = 그중 > 0."""
    rows = [r for r in rows if r.get("sector")]
    if key is None:
        key, label = pick_basis(rows)
    if not key:
        return {}
    agg = {}
    for r in rows:
        v = _f(r.get(key))
        if v is None:
            continue
        w = _f(r.get("market_cap"))
        w = w if (w and w > 0) else 1.0           # 시총이 없는 종목은 가중에서 거의 빠짐
        a = agg.setdefault(r["sector"], [0.0, 0.0, 0, 0])
        a[0] += v * w
        a[1] += w
        a[2] += 1
        a[3] += 1 if v > 0 else 0
    return {s: {"ret_pct": round(a[0] / a[1], 2), "adv_count": a[3], "total_count": a[2], "basis": label}
            for s, a in agg.items() if a[1] > 0}


def leading_sectors(rows, market, top_n=TOP_N, min_members=MIN_MEMBERS, names=None):
    """rows: [{ticker, sector, ret20, ret5, change_pct, market_cap}] (한 시장) →
    주도 섹터 [{rank, sector, name, ret_pct, count, basis, adv_ratio}].

    섹터별 시가총액 가중 평균 수익률. 지주·기타 제외, 기준 수익률이 있는 종목 min_members 개 미만 제외.
    안전 필터: 섹터 수익률 > 0 (전 섹터 약세면 억지로 뽑지 않고 []) · 기준 수익률 플러스 종목 비율 ≥ 50%(쏠림 착시 차단)."""
    rows = [r for r in rows if r.get("sector") and r["sector"] not in EXCLUDE_SECTORS]
    key, label = pick_basis(rows)
    if not key:
        return []
    agg = sector_returns(rows, key, label)
    ok = [(s, a) for s, a in agg.items()
          if a["total_count"] >= min_members and a["ret_pct"] > 0 and a["adv_count"] / a["total_count"] >= MIN_ADV_RATIO]
    ranked = sorted(ok, key=lambda z: -z[1]["ret_pct"])[:top_n]
    nm = names if names is not None else (_universe()[1].get(market) or {})
    return [{"rank": i + 1, "sector": s, "name": nm.get(s, s), "ret_pct": a["ret_pct"], "count": a["total_count"],
             "basis": label, "adv_ratio": round(a["adv_count"] / a["total_count"] * 100, 1)}
            for i, (s, a) in enumerate(ranked)]


def _median(vals):
    v = sorted(vals)
    n = len(v)
    return None if not n else (v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2)


def today_leading_sectors(groups, vol_ratios=None, top_n=TOP_N):
    """오늘의 주도 섹터 Top N (섹터맵 스냅샷 groups + 이미 저장된 거래량 배수만, 외부 호출 0) →
    [{rank, sector, name, ret_pct, adv_ratio, vol_ratio}].
    제외: 지주·기타 · 3종목 미만. 통과: 당일 시총가중 등락률 > 0 · 상승 종목 60% 이상.
    정렬: 섹터 거래량 배수 3종목 이상이면 score = 등락률 × clamp(중앙값, 0.7, 2.0), 아니면 등락률."""
    vol_ratios = vol_ratios or {}
    lo, hi = TODAY_VOL_CLAMP
    cand = []
    for g in groups or []:
        key, n = g.get("key"), int(g.get("total_count") or 0)
        chg = _f(g.get("change_pct"))
        if not key or key in EXCLUDE_SECTORS or n < MIN_MEMBERS or chg is None or chg <= 0:
            continue
        adv = int(g.get("advancing_count") or 0)
        if adv / n < TODAY_ADV_RATIO:
            continue
        vols = [v for v in (_f(vol_ratios.get(m.get("ticker"))) for m in (g.get("members") or [])) if v is not None and v > 0]
        med = _median(vols) if len(vols) >= TODAY_VOL_MIN_N else None
        score = chg * min(hi, max(lo, med)) if med is not None else chg
        cand.append((score, key, g.get("name") or key, chg, round(adv / n * 100, 1), round(med, 2) if med is not None else None))
    cand.sort(key=lambda z: -z[0])
    return [{"rank": i + 1, "sector": k, "name": nm, "ret_pct": round(c, 2), "adv_ratio": ar, "vol_ratio": vr}
            for i, (_s, k, nm, c, ar, vr) in enumerate(cand[:top_n])]


def rank_of(leading, sector):
    """주도 섹터 목록에서 sector 의 항목 | None."""
    return next((x for x in (leading or []) if x["sector"] == sector), None)


def leading_line(market, item):
    """AI 봇 프롬프트 1줄: '현재 KR 시장 주도 섹터 1위(반도체 · +8.2%)'."""
    if not item:
        return ""
    return f"현재 {market} 시장 주도 섹터 {item['rank']}위({item['name']} · {item['ret_pct']:+.1f}%)"


def today_leading_line(market, item):
    """⚡ 장중 돌파 AI 프롬프트 1줄: '오늘 KR 장중 주도 섹터 1위(전력·에너지 · +6.5% · 상승비율 96%)'. item 없으면 ''."""
    if not item:
        return ""
    adv = item.get("adv_ratio")
    tail = f" · 상승비율 {float(adv):.0f}%" if adv is not None else ""
    return f"오늘 {market} 장중 주도 섹터 {item['rank']}위({item['name']} · {float(item['ret_pct']):+.1f}%{tail})"


def bonus_score(qs, item):
    """주도 섹터 소속이면 정량 1차 점수 +6 (상한 100)."""
    return min(100, int(qs) + LEADING_BONUS) if item else int(qs)


def pullback_ok(x, item):
    """20일선 눌림목 (주도 섹터 소속 + 종가 > MA60 + MA20 대비 -2% ~ +3% + RSI 40~58) → (통과, 근거 dict)."""
    if not item:
        return False, {}
    c, ma20, ma60, rsi = _f(x.get("close")), _f(x.get("ma20")), _f(x.get("ma60")), _f(x.get("rsi"))
    if None in (c, ma20, ma60, rsi) or ma20 <= 0:
        return False, {}
    gap = round((c / ma20 - 1) * 100, 6)          # 부동소수 오차로 -2% · +3% 경계가 빠지지 않게
    conds = {"above_ma60": c > ma60,
             "near_ma20": PULLBACK["ma20_gap_min"] <= gap <= PULLBACK["ma20_gap_max"],
             "rsi_band": PULLBACK["rsi_min"] <= rsi <= PULLBACK["rsi_max"]}
    return all(conds.values()), {"conds": conds, "ma20_gap_pct": round(gap, 2), "leading": item}


def pullback_score(x):
    """눌림목 정량 점수: MA20 에 가까울수록 · RSI 가 49 근처일수록 높게."""
    c, ma20, rsi = _f(x.get("close")), _f(x.get("ma20")), _f(x.get("rsi"))
    gap = abs((c / ma20 - 1) * 100) if (c and ma20) else 3.0
    vals = [100 - gap * 15, 100 - abs((rsi or 49) - 49) * 4, 70]
    vals = [max(0.0, min(100.0, v)) for v in vals]
    return int(round(sum(vals) / len(vals)))


# ── ② 강세장 Risk-Off 완화 (순수 계산) ──────────────────────────────────────────
def index_stats(closes):
    """지수 종가 리스트(오래된 → 최신) → {close, ma20, ret5} | None (21개 미만이면 None)."""
    vals = [v for v in (_f(c) for c in (closes or [])) if v is not None and v > 0]
    if len(vals) < 21:
        return None
    return {"close": vals[-1], "ma20": sum(vals[-20:]) / 20, "ret5": (vals[-1] / vals[-6] - 1) * 100, "n": len(vals)}


def bull_override(index, vix, market=None):
    """index: {close, ma20, ret5} | None, vix: float | None → {on, label, reason, ...}."""
    nm = INDEX_NAME.get(market or "", "지수")
    base = {"on": False, "label": None, "index": nm, "vix": _f(vix)}
    if not index or None in (_f(index.get("close")), _f(index.get("ma20")), _f(index.get("ret5"))):
        return {**base, "reason": f"{nm} 20일선 자료 없음 → 기존 Risk-Off 유지"}
    c, ma20, r5, v = _f(index["close"]), _f(index["ma20"]), _f(index["ret5"]), _f(vix)
    info = {**base, "close": round(c, 2), "ma20": round(ma20, 2), "ret5": round(r5, 2), "source": index.get("source")}
    if v is None:
        return {**info, "reason": "VIX 자료 없음 → 기존 Risk-Off 유지"}
    if v >= BULL_VIX_MAX:
        return {**info, "reason": f"VIX {v:.1f} ≥ {BULL_VIX_MAX:g} → 기존 Risk-Off 유지"}
    if c <= ma20:
        return {**info, "reason": f"{nm} 20일선 아래 → 기존 Risk-Off 유지"}
    if r5 <= 0:
        return {**info, "reason": f"{nm} 5거래일 {r5:+.1f}% → 기존 Risk-Off 유지"}
    return {**info, "on": True, "label": BULL_LABEL,
            "reason": f"{nm} 20일선 위 · 5거래일 {r5:+.1f}% · VIX {v:.1f} < {BULL_VIX_MAX:g}"}


def halve_negative(m_adj):
    """음수 매크로 감점 절반 (크기 기준 반올림: -1→-1 · -3→-2 · -5→-3). 0 이상은 그대로."""
    m = int(m_adj or 0)
    return -int(math.ceil(abs(m) / 2)) if m < 0 else m


# ── DB · 캐시 래퍼 ──────────────────────────────────────────────────────────────
def _snapshot_rows(market):
    M = D["Snapshot"]
    uni = _universe()[0]
    out = []
    for r in M.query.filter_by(market=market).all():
        sec = r.sector or (uni.get(r.ticker.upper()) or (None, None))[1]
        out.append({"ticker": r.ticker, "sector": sec, "ret20": getattr(r, "ret20", None), "ret5": getattr(r, "ret5", None),
                    "change_pct": r.change_pct, "market_cap": r.market_cap})
    return out


def get_leading(market, force=False, now=None):
    """시장 주도 섹터 Top 2 (30분 메모리 캐시). 실패하면 [] (보정 없음)."""
    now = now or time.time()
    c = _CACHE["leading"].get(market)
    if c and not force and now - c["ts"] < LEADING_TTL:
        return c["data"]
    try:
        data = leading_sectors(_snapshot_rows(market), market)
    except Exception:
        try:
            D["db"].session.rollback()
        except Exception:
            pass
        return c["data"] if c else []
    _CACHE["leading"][market] = {"ts": now, "data": data}
    return data


def get_sector_returns_20d(market, force=False, now=None):
    """홈 섹터맵 '20일' 보기: 섹터별 수익률 · 확산도 {sector: {ret_pct, adv_count, total_count, basis}} (지주·기타 포함).
    주도 섹터와 같은 스냅샷 행 · 같은 기준(20일 → 5일 → 당일), 30분 메모리 캐시. 실패하면 이전 값 또는 {}."""
    now = now or time.time()
    c = _CACHE["ret20"].get(market)
    if c and not force and now - c["ts"] < LEADING_TTL:
        return c["data"]
    try:
        data = sector_returns(_snapshot_rows(market))
    except Exception:
        try:
            D["db"].session.rollback()
        except Exception:
            pass
        return c["data"] if c else {}
    _CACHE["ret20"][market] = {"ts": now, "data": data}
    return data


def leading_for(ticker, market=None, force=False):
    """종목이 속한 섹터가 주도 섹터 Top 2 면 그 항목 + market, 아니면 None."""
    so = sector_of(ticker)
    if not so:
        return None
    mk, sec = so
    if market and market != mk:
        return None
    item = rank_of(get_leading(mk, force=force), sec)
    return dict(item, market=mk) if item else None


def get_bull(market, vix=None, force=False, now=None):
    """bull_override 판정 (10분 메모리 캐시). vix 를 넘기면(봇 배치) 그 값으로 판정, 아니면 D['vix']() 캐시 값."""
    now = now or time.time()
    c = _CACHE["bull"].get(market)
    if c and not force and vix is None and now - c["ts"] < BULL_TTL:
        return c["data"]
    try:
        idx = D["index_trend"](market) if D.get("index_trend") else None
    except Exception:
        idx = None
    if vix is None:
        try:
            vix = D["vix"]() if D.get("vix") else None
        except Exception:
            vix = None
    data = bull_override(idx, vix, market)
    _CACHE["bull"][market] = {"ts": now, "data": data}
    return data


def reset_cache():
    _CACHE["leading"].clear()
    _CACHE["bull"].clear()
    _CACHE["ret20"].clear()
