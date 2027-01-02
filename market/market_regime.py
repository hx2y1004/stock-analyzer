"""시장 흐름 공통 헬퍼 — AI 봇 3종 · 종목 상세(/stock/<ticker>) 공용. 새 스레드 · 외부 호출 0.

① 동적 주도 섹터 Top 2 (시장별 KR / US 독립, 테마 하드코딩 없음)
   screener_snapshots(섹터맵 15분 가격 · AI 봇 배치 일봉에서 만든 ret20 · ret5) 로 섹터별 시가총액 가중 평균 수익률을 낸다.
   기준 수익률은 시장 전체에서 값이 있는 비율이 절반 이상인 첫 항목: 20일(ret20) → 5일(ret5) → 당일(change_pct).
   '지주·기타'(etc) 와 3종목 미만 섹터는 제외하고 상위 2개. 메모리 캐시 30분(봇 배치는 force=True 로 그날 1회 새로).

② 강세장 Risk-Off 완화 (bull_override)
   대표 지수(KR: KOSPI · US: S&P 500) 종가 > MA20 이고 최근 5거래일 수익률 > 0 이고 VIX < 28 → True ('경계 · 지수 강세').
   지수가 20일선 아래 · 5일 수익률 ≤ 0 · VIX ≥ 28 · 자료 없음이면 False (기존 엄격한 Risk-Off 그대로).
   지수 자료는 app 이 넘겨 주는 '이미 조회된' 캐시만 쓴다 (홈 시황 캐시 · 벤치마크 캐시 · market_breadth_daily 지수 종가).

③ 세부 테마 (data/theme_universe.json 31개 · 대표주 3~5종목) — 홈 섹터맵 '테마' 버블맵 · AI 봇 보조 가점 · 종목 상세 배지
   screener_snapshots(change_pct · ret20 · price · name) + 최신 theme_news_daily buzz_ratio 만으로 대표주 이상치 방어 평균
   (_robust_ret: 7종목↑ 최고·최저 1개씩 뺀 절사평균, 6종목↓ 중앙값 · 30분 캐시).
   강세 테마 Top 2 = 유효 4종목↑ · 대표 20일 수익률 > 0 · 20일 상승 종목 60% 이상 중
   strength = ret20 × (0.5 + 0.5 × 상승 비율) 상위 2개.
   봇 가점은 대분류 주도 섹터(+6)와 겹치지 않게 max(섹터 +6, 테마 +4) 1번만.
   자동 포착(auto_subsector_themes): 고정 테마에 없는 업종이 크게 오르면 세부업종을 최대 2개 더한다(is_auto).
   업종 이름표는 data/subsector_names.json, 당일만 오른 것(auto_basis='today')은 강세 테마가 될 수 없다.

대조군 '기준선 정량'(baseline_quant)은 이 모듈의 어떤 보정도 받지 않는다 — 호출하는 쪽(bot_engine)에서 CONTROL_KEYS 로 거른다.
"""
import json
import logging
import math
import os
import threading
import time

log = logging.getLogger(__name__)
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
PULLBACK_BOTS = ("conservative_value",)       # v2 PR 3: 균형형 → 코어-위성(순수 정량)으로 바뀌어 뺐다
BASES = (("ret20", "20일"), ("ret5", "5일"), ("change_pct", "당일"))

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # 프로젝트 루트
_CACHE = {"leading": {}, "bull": {}, "ret20": {}, "themes": {}}
THEME_BONUS = 4                         # 세부 강세 테마 소속 정량 1차 가산점 (주도 섹터 +6 과 max 로 1번만)
THEME_TTL = 30 * 60
THEME_MIN_ADV = 0.60                    # 강세 테마: 대표주 20일 수익률 플러스 비율 60% 이상
THEME_MIN_N = 4                         # 강세 테마: 20일 수익률이 있는 대표주 4종목 이상 (3종목↓ 초소형 테마는 봇 가점 제외)
SECTOR_CAP = 0.20                       # 대섹터 집계: 한 종목 비중 상한 20% (초대형주 독식 방지)
CAP_MIN_N = 6                           # 유효 시총 종목이 이보다 적으면(5개↓) 동일 가중
HOT_NEWS_RATIO = 2.0                    # 테마 뉴스 평소 2배 이상 → is_hot_news
AUTO_SLOTS = 2                          # 자동 포착 세부업종 최대 개수
AUTO_MAX_N, AUTO_TOP_N = 12, 10         # 12종목을 넘는 업종은 시총 상위 10종목만
AUTO_OVERLAP = 0.50                     # 겹치는 종목 ÷ 둘 중 작은 쪽이 이 이상인 고정 테마가 있으면 제외
AUTO_TODAY = (2.0, 70.0)                # 당일 포착: 대표 등락률 % · 상승 종목 비율 % (둘 다 이상)
AUTO_20D = (8.0, 70.0)                  # 20일 포착: 대표 수익률 % · 상승 종목 비율 %
_THEMES = {"list": None}
_SUBS = {"map": None}                   # {시장: [{id, name, sectors: {티커: 대섹터 키}}]} (1회 읽기)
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


# ── 섹터 유니버스 (data/sector_universe.json, 1회 읽기) ─────────────────────────────
def _universe():
    if _UNI["map"] is None:
        with _LOCK:
            if _UNI["map"] is None:
                m, names = {}, {}
                try:
                    with open(os.path.join(HERE, "data", "sector_universe.json"), encoding="utf-8") as f:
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
    """→ (market, sector_key) | None — data/sector_universe.json 기준."""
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


def cap_weights(mcaps, cap=SECTOR_CAP, min_n=CAP_MIN_N):
    """시총 → 가중치(합 1, 입력 순서 그대로). 한 종목 비중이 cap 을 넘으면 cap 으로 고정하고 넘친 몫을
    나머지 종목에 시총 비례로 다시 나눈다(반복 클리핑). 시총 없는 종목은 0.
    유효 시총 종목이 min_n 개 미만(5개↓)이거나 총 시총이 0이면 전 종목 동일 가중(1/N)."""
    n = len(mcaps)
    if not n:
        return []
    m = [(_f(v) or 0.0) if (_f(v) or 0) > 0 else 0.0 for v in mcaps]
    valid = [i for i in range(n) if m[i] > 0]
    if len(valid) < min_n or sum(m) <= 0:
        return [1.0 / n] * n
    w = [0.0] * n
    fixed = set()
    while True:
        free = [i for i in valid if i not in fixed]
        rest = 1.0 - cap * len(fixed)
        tot = sum(m[i] for i in free)
        if not free or tot <= 0:
            break
        over = []
        for i in free:
            w[i] = rest * m[i] / tot
            if w[i] > cap + 1e-12:
                over.append(i)
        if not over:
            break
        for i in over:
            fixed.add(i)
            w[i] = cap
    return w


def weighted_avg(vals, mcaps, cap=SECTOR_CAP):
    """cap_weights 로 가중 평균 (vals 와 mcaps 는 같은 순서 · 값 None 없음). 입력 없으면 None."""
    if not vals:
        return None
    w = cap_weights(mcaps, cap)
    return sum(v * x for v, x in zip(vals, w)) / (sum(w) or 1.0)


def sector_returns(rows, key=None, label=None):
    """섹터별 시가총액 가중 수익률(한 종목 20% 상한 · 5종목↓ 동일 가중) · 확산도 {sector: {ret_pct, adv_count, total_count, basis}}
    (모든 섹터, 지주·기타 포함). key 를 안 주면 pick_basis 로 고른다(20일 → 5일 → 당일).
    total_count = 기준 값이 있는 종목 수, adv_count = 그중 > 0."""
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
        a = agg.setdefault(r["sector"], ([], []))
        a[0].append(v)
        a[1].append(r.get("market_cap"))
    return {s: {"ret_pct": round(weighted_avg(vs, cs), 2), "adv_count": sum(1 for v in vs if v > 0), "total_count": len(vs),
                "basis": label} for s, (vs, cs) in agg.items() if vs}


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


# ── ③ 세부 테마 ─────────────────────────────────────────────────────────────────
def _robust_ret(vals):
    """소수 종목 급등락 왜곡 방어 평균: 유효 7종목↑ 최고·최저 1개씩 뺀 절사평균, 1~6종목 중앙값, 없으면 None."""
    v = sorted(x for x in vals if x is not None)
    n = len(v)
    if not n:
        return None
    if n >= 7:
        v = v[1:-1]
        return round(sum(v) / len(v), 2)
    mid = n // 2
    return round(v[mid] if n % 2 else (v[mid - 1] + v[mid]) / 2, 2)


def _pct(a, b):
    return round(a / b * 100, 1) if b else None


def themes_for(market):
    """theme_universe.json 테마 중 시장 것 (1회 읽기)."""
    if _THEMES["list"] is None:
        try:
            with open(os.path.join(HERE, "data", "theme_universe.json"), encoding="utf-8") as f:
                _THEMES["list"] = json.load(f).get("themes") or []
        except Exception:
            _THEMES["list"] = []
    return [t for t in _THEMES["list"] if t.get("market") == market]


def build_theme_map(themes, snaps, buzz=None):
    """순수 계산. themes: theme_universe 항목들 · snaps: {ticker: {name, price, change_pct, ret20}} · buzz: {theme_id: ratio}.
    → 테마별 대표주 이상치 방어 평균(_robust_ret) [{id, name, sector, change_pct, ret20, adv_count, total_count, breadth,
       adv20_count, ret20_count, breadth20, buzz_ratio, is_hot_news, members}] — 당일 등락률 큰 순(값 없으면 뒤).
       breadth · breadth20 = 당일 · 20일 상승 종목 비율(%)."""
    buzz = buzz or {}
    out = []
    for t in themes:
        mem = []
        for tk in t.get("tickers") or []:
            r = snaps.get(tk) or {}
            mem.append({"ticker": tk, "name": r.get("name") or tk, "price": _f(r.get("price")),
                        "change_pct": _f(r.get("change_pct")), "ret20": _f(r.get("ret20"))})
        chg = [m["change_pct"] for m in mem if m["change_pct"] is not None]
        r20 = [m["ret20"] for m in mem if m["ret20"] is not None]
        mem.sort(key=lambda m: (m["change_pct"] is None, -(m["change_pct"] or 0)))
        br = _f(buzz.get(t["id"]))
        adv, adv20 = sum(1 for c in chg if c > 0), sum(1 for c in r20 if c > 0)
        out.append({"id": t["id"], "name": t["name"], "sector": t.get("sector"), "market": t.get("market"),
                    "change_pct": _robust_ret(chg), "ret20": _robust_ret(r20),
                    "adv_count": adv, "total_count": len(chg), "breadth": _pct(adv, len(chg)),
                    "adv20_count": adv20, "ret20_count": len(r20), "breadth20": _pct(adv20, len(r20)),
                    "buzz_ratio": br, "is_hot_news": br is not None and br >= HOT_NEWS_RATIO,
                    "members": [{k: m[k] for k in ("ticker", "name", "price", "change_pct")} for m in mem]})
    out.sort(key=lambda x: (x["change_pct"] is None, -(x["change_pct"] or 0)))
    return out


def _subsectors(market):
    """자동 포착 후보 업종 [{id, name, sectors: {티커: 대섹터 키}}] — sector_universe 의 업종 원문(한국 industry · 미국 sub)을
    subsector_names.json 으로 묶음(같은 id 는 합침). 표에 없는 업종 · 지주·기타(etc) 종목은 뺀다. 파일은 1회만 읽는다."""
    if _SUBS["map"] is None:
        out = {}
        try:
            with open(os.path.join(HERE, "data", "subsector_names.json"), encoding="utf-8") as f:
                names = json.load(f)
            with open(os.path.join(HERE, "data", "sector_universe.json"), encoding="utf-8") as f:
                uni = json.load(f)
            for mk, field in (("KR", "industry"), ("US", "sub")):
                by = {}
                for tk, v in (uni.get(mk) or {}).items():
                    nm, sec = names.get(v.get(field)), v.get("sector")
                    if not nm or not sec or sec in EXCLUDE_SECTORS:
                        continue
                    it = by.setdefault(nm["id"], {"id": f"auto_{mk.lower()}_{nm['id']}", "name": nm["name_ko"], "sectors": {}})
                    it["sectors"][tk] = sec
                out[mk] = list(by.values())
        except Exception:
            log.warning("세부업종 이름표를 읽지 못함 — 자동 포착 없음", exc_info=True)
            out = {}
        _SUBS["map"] = out
    return _SUBS["map"].get(market) or []


def _auto_basis(x):
    """포착 근거 '20d' | 'today' | None. 둘 다 맞으면 '20d'(강세 테마 후보가 될 수 있는 쪽)."""
    for basis, ret, adv, cnt, (min_ret, min_adv) in (
            ("20d", "ret20", "breadth20", "ret20_count", AUTO_20D), ("today", "change_pct", "breadth", "total_count", AUTO_TODAY)):
        if x[cnt] >= THEME_MIN_N and x[ret] is not None and x[ret] >= min_ret and x[adv] >= min_adv:
            return basis
    return None


def auto_subsector_themes(market, fixed_items, snaps, max_slots=AUTO_SLOTS):
    """고정 테마에 없는 급등 업종을 테마 항목으로 (순수 계산). fixed_items: build_theme_map 결과 ·
    snaps: {ticker: {name, price, change_pct, ret20, market_cap}} → 최대 max_slots 개, 조건을 채운 업종이 없으면 [].
    항목은 build_theme_map 과 같은 키 + is_auto · auto_basis. 순위는 max(당일 등락률, 20일 수익률 / 4)."""
    fixed = [{m["ticker"] for m in x["members"]} for x in fixed_items or []]
    found = []
    for sub in _subsectors(market):
        tks = [t for t in sub["sectors"] if t in snaps]
        # 겹침은 시총 상위로 줄이기 전의 업종 전체로 본다 (45종목 업종이 10종목 테마를 품고 있으면 제외)
        if len(tks) < THEME_MIN_N or any(len(f & set(tks)) >= AUTO_OVERLAP * min(len(f), len(tks)) for f in fixed if f):
            continue
        if len(tks) > AUTO_MAX_N:
            tks = sorted(tks, key=lambda t: -(_f(snaps[t].get("market_cap")) or 0))[:AUTO_TOP_N]
        secs = [sub["sectors"][t] for t in tks]
        x = build_theme_map([{"id": sub["id"], "name": sub["name"], "market": market, "tickers": tks,
                              "sector": sector_name(market, max(secs, key=secs.count))}], snaps)[0]
        basis = _auto_basis(x)
        if basis:
            found.append(dict(x, is_auto=True, auto_basis=basis))
    found.sort(key=lambda x: -max(x["change_pct"] if x["change_pct"] is not None else -math.inf,
                                  x["ret20"] / 4 if x["ret20"] is not None else -math.inf))
    return found[:max_slots]


def theme_strength(x):
    """강세 정렬 점수 = 20일 대표 수익률 × (0.5 + 0.5 × 20일 상승 비율) — 몇 종목만 오른 테마는 깎인다."""
    return x["ret20"] * (0.5 + 0.5 * x["adv20_count"] / x["ret20_count"])


def leading_themes(items, top_n=TOP_N, min_adv=THEME_MIN_ADV, min_n=THEME_MIN_N):
    """강세 테마 Top N: 20일 수익률 있는 대표주 min_n(4)개↑ · 대표 20일 수익률 > 0 · 20일 플러스 비율 ≥ 60% 중
    theme_strength 큰 순 → [{rank, id, name, ret20, adv20_ratio, strength, tickers}].
    당일만 오른 자동 포착 업종(auto_basis='today')은 여기서 뺀다 — 홈 · 종목 상세가 모두 이 함수를 쓴다."""
    ok = [x for x in items or [] if x.get("auto_basis") != "today" and x.get("ret20") is not None and x["ret20"] > 0 and (x.get("ret20_count") or 0) >= min_n
          and x["adv20_count"] / x["ret20_count"] >= min_adv]
    ok.sort(key=lambda x: -theme_strength(x))
    return [{"rank": i + 1, "id": x["id"], "name": x["name"], "sector": x.get("sector"), "market": x.get("market"),
             "ret20": x["ret20"], "adv20_ratio": round(x["adv20_count"] / x["ret20_count"] * 100, 1),
             "strength": round(theme_strength(x), 2),
             "tickers": [m["ticker"] for m in x["members"]],
             # 화면 표시용(sa-v206): 이미 계산된 당일 · 20일 집계 — 선정 기준 · 가산 무관
             "change_pct": x.get("change_pct"), "adv_count": x.get("adv_count"), "total_count": x.get("total_count"),
             "adv20_count": x.get("adv20_count"), "ret20_count": x.get("ret20_count")} for i, x in enumerate(ok[:top_n])]


def theme_by_ticker(leading):
    """{ticker: 강세 테마 항목} — 여러 테마에 속하면 순위가 높은 것."""
    out = {}
    for th in leading or []:
        for tk in th.get("tickers") or []:
            out.setdefault(tk.upper(), th)
    return out


def weak_theme_tickers(items, min_n=THEME_MIN_N):
    """약세 테마(20일 수익률 < 0 · 20일 수익률 있는 대표주 4개↑) 소속 종목 집합. 자동 포착 업종은 세지 않는다."""
    return {m["ticker"].upper() for x in items or [] if not x.get("is_auto") and x.get("ret20") is not None and x["ret20"] < 0
            and (x.get("ret20_count") or 0) >= min_n for m in x["members"]}


def get_theme_tiers(market):
    """({종목: 주도 테마 항목}, 약세 테마 종목 집합) — 스크리너 '주도 섹터' · 추세 셋업 가산 공용.
    두 쪽에 모두 속한 종목은 주도 테마가 먼저라 약세 집합에서 뺀다. 섹터 이름이 아니라 종목으로만 맞춘다."""
    items = get_theme_map(market)
    lead = theme_by_ticker(leading_themes(items))
    return lead, weak_theme_tickers(items) - set(lead)


def combined_bonus(qs, sector_item, theme_item):
    """정량 1차 가산: max(주도 섹터 +6, 세부 강세 테마 +4) 1번만 (상한 100)."""
    b = max(LEADING_BONUS if sector_item else 0, THEME_BONUS if theme_item else 0)
    return min(100, int(qs) + b) if b else int(qs)


def theme_line(item):
    """AI 봇 프롬프트 1줄: '세부 강세 테마: HBM (20일 +12.3%)'. item 없으면 ''."""
    if not item:
        return ""
    return f"세부 강세 테마: {item['name']} (20일 {float(item['ret20']):+.1f}%)"


def _theme_buzz(themes):
    """최신 theme_news_daily buzz_ratio {theme_id: ratio} (DB 만). 실패하면 {}."""
    try:
        from analysis import theme_news
        rows = theme_news.rows_for([t["id"] for t in themes])
        out = {}
        for tid, rs in rows.items():
            m = theme_news.compute(rs)
            if m and m.get("buzz_ratio") is not None:
                out[tid] = m["buzz_ratio"]
        return out
    except Exception:
        try:
            D["db"].session.rollback()
        except Exception:
            pass
        return {}


def _sector_snapshot(market):
    """홈 섹터맵 최신 스냅샷(sector_map.get — 메모리 → ai_cache DB, 외부 호출 0). 없음 · 오류면 None."""
    try:
        import market.sector_map as sector_map     # sector_map 이 이 모듈을 import 하므로 지연 import
        snap = sector_map.get(market)
        return snap if isinstance(snap, dict) else None
    except Exception:
        return None


def overlay_live(snaps, sector_snap):
    """섹터맵 스냅샷(15분 실시간 시세)의 종목별 price · change_pct 로 snaps 를 덮어씀 (ret20 · name 은 그대로).
    snaps 에 있는 종목만 · 값이 None 이면 건너뜀. → 덮어쓴 종목 수."""
    n = 0
    for g in (sector_snap or {}).get("groups") or []:
        for m in g.get("members") or []:
            s = snaps.get(m.get("ticker"))
            if s is None:
                continue
            hit = False
            for k in ("price", "change_pct"):
                if m.get(k) is not None:
                    s[k] = m[k]
                    hit = True
            n += hit
    return n


def get_theme_map(market, force=False, now=None):
    """시장별 세부 테마 + 자동 포착 세부업종 집계 (30분 메모리 캐시, DB 만 · 외부 호출 0). 실패하면 이전 값 또는 [].
    이름 · ret20 · 폴백 가격은 ScreenerSnapshot, 현재가 · 당일 등락률은 홈 섹터맵 스냅샷 값을 우선('오늘' 탭과 같은 시세).
    섹터맵 updated_at 이 바뀌면 30분 안이라도 재계산."""
    now = now or time.time()
    c = _CACHE["themes"].get(market)
    ssnap = _sector_snapshot(market)
    s_upd = (ssnap or {}).get("updated_at")
    if c and not force and now - c["ts"] < THEME_TTL and c.get("sector_updated_at") == s_upd:
        return c["data"]
    try:
        ths = themes_for(market)
        M = D["Snapshot"]
        cols = ("ticker", "name", "price", "change_pct", "ret20", "market_cap")
        snaps = {r[0]: dict(zip(cols[1:], r[1:]))
                 for r in M.query.filter_by(market=market).with_entities(*(getattr(M, c) for c in cols)).all()}
        overlay_live(snaps, ssnap)
        data = build_theme_map(ths, snaps, _theme_buzz(ths))
        try:
            data = data + auto_subsector_themes(market, data, snaps)
            data.sort(key=lambda x: (x["change_pct"] is None, -(x["change_pct"] or 0)))
        except Exception:                      # 자동 포착이 실패해도 고정 테마는 그대로
            log.warning("세부업종 자동 포착 실패 (%s)", market, exc_info=True)
    except Exception:
        try:
            D["db"].session.rollback()
        except Exception:
            pass
        return c["data"] if c else []
    _CACHE["themes"][market] = {"ts": now, "data": data, "sector_updated_at": s_upd}
    return data


def get_leading_themes(market, top_n=TOP_N, force=False):
    return leading_themes(get_theme_map(market, force=force), top_n)


def leading_theme_for(ticker, market=None, force=False):
    """종목이 강세 테마 Top 2 대표주면 그 테마 항목, 아니면 None."""
    t = (ticker or "").upper()
    mk = market or ("KR" if t.endswith((".KS", ".KQ")) else "US")
    return theme_by_ticker(get_leading_themes(mk, force=force)).get(t)


def reset_cache():
    _CACHE["themes"].clear()
    _CACHE["leading"].clear()
    _CACHE["bull"].clear()
    _CACHE["ret20"].clear()
