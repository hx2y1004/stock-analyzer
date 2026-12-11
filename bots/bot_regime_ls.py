"""섹터 롱숏 (AI) — regime_longshort (PR 2, 장 마감 배치 전용 · 새 스레드 없음 · DB 마이그레이션 없음).

시장(KR · US)마다 대표 지수(^KS11 · ^GSPC)로 결정론적 3상태 레짐을 판정하고 고정 ETF 유니버스로만 매매한다.
  · BULL    = 종가 > MA120 이 2거래일 연속 → 롱 섹터 ETF 중기 RS(0.6×60일 + 0.4×20일, 최근 5거래일 제외) 상위 2개 × 25%
              (손절 없음 · stop_price None), 보유 중인 인버스(SHORT_INVERSE)는 전량 종가 청산
  · BEAR    = 종가 < MA120 · 종가 < MA20 이 3거래일 연속 → 20거래일 무상태 과매도 가드 · 고변동 차단 통과 시
              스타일 인버스 중 기초지수 20일 수익률이 가장 약한(기초지수도 MA20 아래) 최대 2개 × 20% × 스퀴즈 배수,
              손절 = 종가 × (1 + max(-8, min(-4, -2 × ATR20%)) / 100), 보유 중인 롱 섹터는 전량 종가 청산
  · NEUTRAL = 그 밖 → 기존 보유 유지, 신규는 저변동일 때만 RS 1위 섹터 1개 × 12.5%
고변동 차단(BEAR · NEUTRAL 신규만): 미국 VIX ≥ 30 · 한국 KOSPI 20일 실현 변동성(연환산) ≥ 28%.
장 마감 청산: 롱 섹터 RS 5위 밖 · BEAR 전환 → RS_EXIT / REGIME_EXIT, 인버스 보유 15거래일 · BULL 전환 → TIME_STOP / REGIME_EXIT.
장중 손절 · +4% 뒤 고점 -3% 트레일링은 bot_engine._bar_exit 의 'regime_ls' 분기(B4 와 같은 식, stop_price 있는 인버스만).

LLM 스퀴즈 심판관: 인버스 신규 후보가 있을 때만 시장별 하루 최대 1회 (temperature 0, ai_budget_limit 준수).
LLM 은 squeeze_risk(LOW · MEDIUM · HIGH) 등 텍스트만 주고 비중 배수는 코드가 SQUEEZE_MULT 로 정한다 (실패 · 예산 초과 = MEDIUM).
MEDIUM 은 evidence shadow_full_weight · HIGH 는 ai_cache regime_shadow:{시장}:{날짜} 무만료 그림자 기록.
"""
from __future__ import annotations

import json
import math
from datetime import datetime

KEY = "regime_longshort"
KIND = "regime_ls"

KR_LONG = {"091160.KS": "KODEX 반도체", "091170.KS": "KODEX 은행", "091180.KS": "KODEX 자동차",
           "305720.KS": "KODEX 2차전지산업", "244580.KS": "KODEX 바이오", "466920.KS": "SOL 조선TOP3플러스",
           "449450.KS": "PLUS K방산", "487240.KS": "KODEX AI전력핵심설비", "157490.KS": "TIGER 소프트웨어",
           "228790.KS": "TIGER 화장품", "102970.KS": "KODEX 증권"}
US_LONG = {"XLK": "Technology Select Sector SPDR", "XLF": "Financial Select Sector SPDR",
           "XLE": "Energy Select Sector SPDR", "XLV": "Health Care Select Sector SPDR",
           "XLI": "Industrial Select Sector SPDR", "XLY": "Consumer Discretionary Select Sector SPDR",
           "XLP": "Consumer Staples Select Sector SPDR", "XLU": "Utilities Select Sector SPDR",
           "XLB": "Materials Select Sector SPDR", "XLC": "Communication Services Select Sector SPDR",
           "XLRE": "Real Estate Select Sector SPDR"}
# 인버스 → (이름, 기초지수 후보 — 앞에서부터 일봉이 있는 것)
KR_SHORT = {"114800.KS": ("KODEX 인버스", ("^KS200", "^KS11")),
            "251340.KS": ("KODEX 코스닥150선물인버스", ("^KQ11",))}
US_SHORT = {"SH": ("ProShares Short S&P500", ("^GSPC",)), "PSQ": ("ProShares Short QQQ", ("^NDX",)),
            "RWM": ("ProShares Short Russell2000", ("^RUT",))}
INDEX = {"KR": "^KS11", "US": "^GSPC"}
INDEX_NAME = {"KR": "KOSPI", "US": "S&P 500"}

REGIME_LS_MIN_TURNOVER_KR = 1_000_000_000      # 10억 원 (개별주 30억과 별도)
REGIME_LS_MIN_TURNOVER_US = 5_000_000          # $5M
MIN_BARS = 65
TURNOVER_DAYS = 20
VIX_BLOCK = 30.0
KR_RV20_BLOCK = 28.0
BULL_DAYS, BEAR_DAYS = 2, 3
OVERSOLD_DEV, RECOVER_DEV, OVERSOLD_LOOKBACK = -8.0, -5.0, 20
LONG_WEIGHT, NEUTRAL_WEIGHT, SHORT_WEIGHT = 0.25, 0.125, 0.20
LONG_TOP, LONG_EXIT_RANK, SHORT_MAX, SHORT_MAX_HOLD = 2, 5, 2, 15
SQUEEZE_MULT = {"LOW": 1.0, "MEDIUM": 0.5, "HIGH": 0.0}
SQUEEZE_FALLBACK = "MEDIUM"
STATUS_PREFIX, SHADOW_PREFIX, LLM_PREFIX = "regime_ls_status:", "regime_shadow:", "regime_ls_llm:"

SQUEEZE_SYSTEM = ("당신은 매크로 · 숏 스퀴즈 위험 심판관입니다. 주어진 수치와 시황 요약만 근거로 판단하고 숫자를 새로 만들지 마세요. "
                  "인버스(하락 베팅) ETF 신규 진입 직후 급반등(숏 스퀴즈 · 정책 이벤트 · 과매도 반등)으로 손실이 날 위험을 "
                  "LOW · MEDIUM · HIGH 로 분류합니다. 반드시 JSON 객체 하나만 출력하세요.")
SQUEEZE_SCHEMA = {"type": "OBJECT", "properties": {
    "regime_confirm": {"type": "BOOLEAN"},
    "squeeze_risk": {"type": "STRING", "enum": ["LOW", "MEDIUM", "HIGH"]},
    "bull_case": {"type": "STRING"}, "bear_case": {"type": "STRING"}, "summary": {"type": "STRING"}},
    "required": ["regime_confirm", "squeeze_risk", "summary"]}


def _be():
    import bots.bot_engine as bot_engine
    return bot_engine


def long_pool(market):
    return KR_LONG if market == "KR" else US_LONG


def short_pool(market):
    return KR_SHORT if market == "KR" else US_SHORT


def all_tickers(market):
    """배치가 받아야 할 일봉: 롱 · 인버스 ETF + 대표 지수 + 인버스 기초지수."""
    out = set(long_pool(market)) | set(short_pool(market)) | {INDEX[market]}
    for _, (_, idx) in short_pool(market).items():
        out |= set(idx)
    return sorted(out)


def etf_name(t):
    t = (t or "").upper()
    for pool in (KR_LONG, US_LONG):
        if t in pool:
            return pool[t]
    for pool in (KR_SHORT, US_SHORT):
        if t in pool:
            return pool[t][0]
    return t


def is_regime_etf(t):
    t = (t or "").upper()
    return any(t in p for p in (KR_LONG, US_LONG, KR_SHORT, US_SHORT))


# ── 순수 계산 (네트워크 없음) ─────────────────────────────────────────────────────
def _closes(df):
    try:
        return df["Close"].dropna().astype(float)
    except Exception:
        return None


def _has_bars(data, t):
    """그 종목 일봉(종가)이 1개라도 있나 — 없으면 청산 판정 보류용."""
    df = data.get(t) if data else None
    c = _closes(df) if df is not None else None
    return c is not None and len(c) > 0


def turnover20(df):
    try:
        x = (df["Close"].astype(float) * df["Volume"].astype(float)).dropna().iloc[-TURNOVER_DAYS:]
        return float(x.mean()) if len(x) else 0.0
    except Exception:
        return 0.0


def eligible(df, market):
    """→ (통과?, 사유). 일봉 65거래일 미만 · 20일 평균 거래대금 미달이면 조용히 제외."""
    c = _closes(df) if df is not None else None
    if c is None or len(c) < MIN_BARS:
        return False, f"일봉 {0 if c is None else len(c)}일 < {MIN_BARS}"
    floor = REGIME_LS_MIN_TURNOVER_KR if market == "KR" else REGIME_LS_MIN_TURNOVER_US
    tv = turnover20(df)
    if tv < floor:
        return False, f"20일 평균 거래대금 {tv:,.0f} < {floor:,.0f}"
    return True, None


def mid_rs(df):
    """중기 RS = 0.6 × 60일 + 0.4 × 20일 수익률(%) — 최근 5거래일 제외 (t-60 → t-5, t-20 → t-5)."""
    c = _closes(df)
    if c is None or len(c) < 61:
        return None
    end = float(c.iloc[-6])
    r60 = end / float(c.iloc[-61]) - 1
    r20 = end / float(c.iloc[-21]) - 1
    return round((0.6 * r60 + 0.4 * r20) * 100, 4)


def long_ranking(data, market, min_turnover=True):
    """롱 섹터 풀 RS 순위 → [(ticker, rs)] (높은 순). 자격 미달 ETF 는 빠진다.
    min_turnover=False: 청산 판정용 전체 순위 — 일봉 길이만 보고 20일 평균 거래대금 하한은 적용하지 않음
    (거래대금 하한은 신규 진입 후보에만 적용 → 보유 롱 섹터가 거래대금 일시 감소로 RS_EXIT 되지 않게)."""
    rows = []
    for t in long_pool(market):
        df = data.get(t)
        if min_turnover:
            ok, _ = eligible(df, market)
        else:
            c = _closes(df) if df is not None else None
            ok = c is not None and len(c) >= MIN_BARS
        if not ok:
            continue
        rs = mid_rs(df)
        if rs is not None:
            rows.append((t, rs))
    return sorted(rows, key=lambda z: (-z[1], z[0]))


def regime_state(idx_df):
    """대표 지수 일봉 → (BULL | BEAR | NEUTRAL | None, 수치 dict)."""
    c = _closes(idx_df) if idx_df is not None else None
    if c is None or len(c) < 120 + BEAR_DAYS:
        return None, {"bars": 0 if c is None else len(c)}
    ma120, ma20 = c.rolling(120).mean(), c.rolling(20).mean()
    bull = all(c.iloc[-i] > ma120.iloc[-i] for i in range(1, BULL_DAYS + 1))
    bear = all(c.iloc[-i] < ma120.iloc[-i] and c.iloc[-i] < ma20.iloc[-i] for i in range(1, BEAR_DAYS + 1))
    info = {"close": round(float(c.iloc[-1]), 2), "ma20": round(float(ma20.iloc[-1]), 2), "ma120": round(float(ma120.iloc[-1]), 2),
            "dev20_pct": round((float(c.iloc[-1]) / float(ma20.iloc[-1]) - 1) * 100, 2)}
    return ("BULL" if bull else "BEAR" if bear else "NEUTRAL"), info


def kr_rv20(idx_df):
    """KOSPI 최근 20거래일 일간 수익률 표준편차 × √252 × 100 (연환산 %)."""
    c = _closes(idx_df) if idx_df is not None else None
    if c is None or len(c) < 21:
        return None
    v = float(c.pct_change().dropna().iloc[-20:].std())
    return round(v * math.sqrt(252) * 100, 2) if v == v else None


def high_vol(market, vix=None, rv20=None):
    """→ (차단?, 사유). 미국 VIX ≥ 30 · 한국 RV20 ≥ 28%. 값이 없으면 차단 안 함."""
    if market == "US":
        if vix is not None and vix >= VIX_BLOCK:
            return True, f"VIX {vix:.1f} ≥ {VIX_BLOCK:g}"
        return False, None
    if rv20 is not None and rv20 >= KR_RV20_BLOCK:
        return True, f"KOSPI RV20 {rv20:.1f}% ≥ {KR_RV20_BLOCK:g}%"
    return False, None


def oversold_guard(idx_df):
    """20거래일 무상태 과매도 가드 → (보류?, 사유). 이격 = (종가 - MA20) / MA20 × 100.
    오늘 -8% 이하이거나, 최근 20거래일 중 -8% 이하였던 마지막 날 이후 -5% 위로 회복한 적이 없으면 신규 인버스 보류."""
    c = _closes(idx_df) if idx_df is not None else None
    if c is None or len(c) < 20 + OVERSOLD_LOOKBACK:
        return False, None
    ma20 = c.rolling(20).mean()
    dev = ((c / ma20 - 1) * 100).iloc[-OVERSOLD_LOOKBACK:].tolist()
    if dev[-1] <= OVERSOLD_DEV:
        return True, f"과매도 이격 {dev[-1]:.1f}% ≤ {OVERSOLD_DEV:g}%"
    hits = [i for i, v in enumerate(dev) if v <= OVERSOLD_DEV]
    if hits and not any(v > RECOVER_DEV for v in dev[hits[-1] + 1:]):
        return True, f"20거래일 안 과매도({dev[hits[-1]]:.1f}%) 뒤 {RECOVER_DEV:g}% 위 회복 전"
    return False, None


def atr_pct(df, n=20):
    try:
        h, l, c = df["High"].astype(float), df["Low"].astype(float), df["Close"].astype(float)
        pc = c.shift(1)
        tr = (h - l).combine((h - pc).abs(), max).combine((l - pc).abs(), max)
        a = float(tr.iloc[-n:].mean())
        return round(a / float(c.iloc[-1]) * 100, 4) if a == a else None
    except Exception:
        return None


def inverse_stop_pct(atr):
    """인버스 손절 % = max(-8, min(-4, -2 × ATR%))."""
    if atr is None:
        return -8.0
    return max(-8.0, min(-4.0, -2.0 * float(atr)))


def inverse_stop_price(close, atr):
    return round(float(close) * (1 + inverse_stop_pct(atr) / 100.0), 2)


def _underlying(data, idx_list):
    for k in idx_list:
        if data.get(k) is not None and _closes(data[k]) is not None and len(_closes(data[k])) >= 21:
            return k, data[k]
    return None, None


def inverse_candidates(data, market):
    """BEAR 인버스 후보 → [(ticker, 기초지수, 기초지수 20일 수익률 %)] 약한 순 · 최대 2. 기초지수가 MA20 아래인 것만."""
    rows = []
    for t, (_, idxs) in short_pool(market).items():
        ok, _ = eligible(data.get(t), market)
        if not ok:
            continue
        k, idf = _underlying(data, idxs)
        if idf is None:
            continue
        c = _closes(idf)
        ma20 = float(c.iloc[-20:].mean())
        if not float(c.iloc[-1]) < ma20:
            continue
        r20 = (float(c.iloc[-1]) / float(c.iloc[-21]) - 1) * 100
        rows.append((t, k, round(r20, 2)))
    return sorted(rows, key=lambda z: (z[2], z[0]))[:SHORT_MAX]


def squeeze_mult(risk):
    r = str(risk or "").strip().upper()
    return SQUEEZE_MULT.get(r, SQUEEZE_MULT[SQUEEZE_FALLBACK])


def parse_judge(out):
    """LLM 출력 → 정규화 dict. 파싱 불가 · 이상값이면 squeeze_risk MEDIUM (보수 폴백)."""
    if not isinstance(out, dict):
        return {"squeeze_risk": SQUEEZE_FALLBACK, "fallback": "parse"}
    r = str(out.get("squeeze_risk") or "").strip().upper()
    fb = None
    if r not in SQUEEZE_MULT:
        r, fb = SQUEEZE_FALLBACK, "invalid"
    d = {"squeeze_risk": r, "regime_confirm": bool(out.get("regime_confirm")) if out.get("regime_confirm") is not None else None,
         "bull_case": str(out.get("bull_case") or "")[:200] or None, "bear_case": str(out.get("bear_case") or "")[:200] or None,
         "summary": str(out.get("summary") or "")[:200] or None}
    if fb:
        d["fallback"] = fb
    return d


# ── LLM 심판관 (시장별 하루 1회) ─────────────────────────────────────────────────
def _briefing():
    try:
        import analysis.muse_briefing as MB
        b = MB.get_briefing()
        if not b or not b.get("available"):
            return None
        return {"slot": b.get("slot"), "date": b.get("date"), "summary": (b.get("summary_lines") or [])[:5]}
    except Exception:
        return None


def judge(market, as_of, regime, info, macro=None, vix=None, rv20=None, cands=None):
    """스퀴즈 심판 → dict(squeeze_risk, size_multiplier, bull_case, bear_case, summary, model_used, fallback?).
    같은 날 저장된 판정이 있으면 재사용. 예산 초과 · 장애 · 파싱 실패 = MEDIUM."""
    be = _be()
    D = be.D
    ac = D.get("ai_cache")
    key = f"{LLM_PREFIX}{market}:{as_of}"
    if ac is not None:
        try:
            hit = ac.get(key, use_mem=False)
            if hit and hit[0]:
                return dict(hit[0], reused=True)
        except Exception:
            pass
    res = None
    if not D.get("ai_json"):
        res = {"squeeze_risk": SQUEEZE_FALLBACK, "fallback": "no_ai"}
    else:
        kst_day = datetime.now(be._tz("KR")).date()
        if be._budget_used(kst_day) >= be.ai_budget_limit():
            res = {"squeeze_risk": SQUEEZE_FALLBACK, "fallback": "budget"}
        else:
            m = macro or {}
            ctx = {"시장": INDEX_NAME[market], "레짐": regime, "지수": info,
                   "VIX": vix, "KOSPI_RV20": rv20 if market == "KR" else None,
                   "매크로": {k: m.get(k) for k in ("regime", "label", "score", "line")},
                   "인버스_후보": [{"ticker": t, "기초지수": k, "기초지수_20일_수익률": r} for t, k, r in (cands or [])],
                   "시황_브리핑": _briefing()}
            user = ("[입력]\n" + json.dumps(ctx, ensure_ascii=False, default=str) + "\n"
                    '출력 JSON: {"regime_confirm": true|false, "squeeze_risk": "LOW|MEDIUM|HIGH", '
                    '"bull_case": "반등(스퀴즈) 쪽 근거 1문장", "bear_case": "하락 지속 쪽 근거 1문장", "summary": "한국어 한 줄(60자 안팎)"}')
            out = None
            try:
                be._ai_pace()
                out = D["ai_json"](SQUEEZE_SYSTEM, user, max_tokens=400, label="regime_ls_squeeze", ticker=INDEX[market],
                                   temperature=0.0, tier="fast", schema=SQUEEZE_SCHEMA)
            except Exception as e:
                be.log(f"[regime_ls] {market} 스퀴즈 심판 실패: {e}")
                out = None
            be._budget_add(kst_day)
            res = parse_judge(out) if out is not None else {"squeeze_risk": SQUEEZE_FALLBACK, "fallback": "api"}
            if out is not None:
                try:
                    res["model_used"] = D["last_model"]() if D.get("last_model") else None
                except Exception:
                    res["model_used"] = None
    res["size_multiplier"] = squeeze_mult(res.get("squeeze_risk"))
    res["date"] = str(as_of)
    if ac is not None:
        try:
            ac.put(key, None, "regime_ls_llm", res, None, 3 * 86400, use_mem=False)
        except Exception:
            pass
    return res


# ── 배치 1회 (bot_engine.run_market 이 부름) ─────────────────────────────────────
def _ev(sig):
    try:
        return json.loads(sig.evidence_json) if sig.evidence_json else {}
    except (TypeError, ValueError):
        return {}


def leg_of(sig):
    lt = _ev(sig).get("leg_type")
    if lt:
        return lt
    return "SHORT_INVERSE" if (sig.ticker or "").upper() in set(KR_SHORT) | set(US_SHORT) else "LONG_SECTOR"


def _close_px(data, t):
    c = _closes(data.get(t)) if data.get(t) is not None else None
    return float(c.iloc[-1]) if c is not None and len(c) else None


def run(market, data, as_of, st, vix=None, macro=None, dry_run=False, ai=True):
    """레짐 판정 → 장 마감 청산 → 신규 신호(PENDING, DB 에 넣지 않고 반환). → ([AiSignal], 상태 dict)"""
    be = _be()
    D = be.D
    S = D["AiSignal"]
    p = st["params"]
    r = p.get("risk") or {}
    fee = p.get("fee_pct", 0.15)
    idx_df = data.get(INDEX[market])
    regime, info = regime_state(idx_df)
    rv20 = kr_rv20(idx_df) if market == "KR" else None
    hv, hv_why = high_vol(market, vix=vix, rv20=rv20)
    rank = long_ranking(data, market)                              # 신규 진입 후보용 (거래대금 하한 적용)
    pos = {t: i for i, (t, _) in enumerate(rank, 1)}
    exit_pos = {t: i for i, (t, _) in enumerate(long_ranking(data, market, min_turnover=False), 1)}   # 청산 판정용 전체 순위
    status = {"market": market, "date": str(as_of), "regime": regime, "index": INDEX_NAME[market], "index_info": info,
              "kr_rv20": rv20, "us_vix": vix if market == "US" else None, "high_vol": hv, "high_vol_why": hv_why,
              "long_rank": [{"ticker": t, "name": etf_name(t), "rs": v} for t, v in rank[:LONG_EXIT_RANK]],
              "oversold_guard": None, "exits": [], "picks": [], "skipped": [], "llm": None}
    if regime is None:
        status["why"] = "대표 지수 일봉 부족 — 판정 보류"
        return [], status

    # 1) 장 마감 청산 판정 (보유 · 대기) — 실제 반영은 ai_cache 저장 뒤 (SQLite 에서 별도 세션 쓰기 잠금 회피)
    rows = S.query.filter(S.strategy_key == st["key"], S.market == market, S.status.in_(["PENDING", "ACTIVE"])).all()
    keep, to_close = [], []
    for sig in rows:
        leg = leg_of(sig)
        why = None
        if leg == "LONG_SECTOR":
            if regime == "BEAR":
                why = ("REGIME_EXIT", f"{INDEX_NAME[market]} BEAR 전환 — 롱 섹터 청산")
            elif not _has_bars(data, sig.ticker):
                pass                 # 일봉 자체가 없는 날은 RS 판정 없이 유지
            elif exit_pos.get(sig.ticker.upper()) is None or exit_pos[sig.ticker.upper()] > LONG_EXIT_RANK:
                why = ("RS_EXIT", f"섹터 RS {exit_pos.get(sig.ticker.upper()) or '순위 밖'}위 — {LONG_EXIT_RANK}위 밖 청산")
        else:
            if regime == "BULL":
                why = ("REGIME_EXIT", f"{INDEX_NAME[market]} BULL 전환 — 인버스 청산")
            elif sig.status == "ACTIVE" and (sig.holding_days or 0) >= SHORT_MAX_HOLD:
                why = ("TIME_STOP", f"인버스 보유 {sig.holding_days}거래일 ≥ {SHORT_MAX_HOLD} — 기간 청산")
        px = _close_px(data, sig.ticker) if sig.status == "ACTIVE" else None
        if not why or (sig.status == "ACTIVE" and px is None):
            keep.append(sig)
            continue
        to_close.append((sig, why, px))
        status["exits"].append({"ticker": sig.ticker, "status": "CANCELLED" if sig.status == "PENDING" else why[0], "why": why[1]})
    held = {s.ticker.upper() for s in keep}
    room_m = int((r.get("market_max_positions") or {}).get(market, 2)) - len(keep)
    open_all = S.query.filter(S.strategy_key == st["key"], S.status.in_(["PENDING", "ACTIVE"])).count()
    room = max(0, min(room_m, int(r.get("max_positions", 4)) - open_all, int(r.get("max_new_per_day", 4))))

    # 2) 신규 후보
    picks = []                       # (ticker, leg, weight, stop, extra_ev)
    if regime == "BULL":
        for t, v in rank[:LONG_TOP]:
            if t not in held:
                picks.append((t, "LONG_SECTOR", LONG_WEIGHT, None, {"rs": v, "rs_rank": pos[t]}))
    elif hv:
        status["why"] = f"고변동 차단 ({hv_why}) — 신규 없음"
    elif regime == "NEUTRAL":
        if rank and rank[0][0] not in held:
            picks.append((rank[0][0], "LONG_SECTOR", NEUTRAL_WEIGHT, None, {"rs": rank[0][1], "rs_rank": 1, "neutral_half": True}))
    else:                            # BEAR
        og, og_why = oversold_guard(idx_df)
        status["oversold_guard"] = {"blocked": og, "why": og_why}
        cands = [] if og else [z for z in inverse_candidates(data, market) if z[0] not in held]
        if og:
            status["why"] = f"과매도 가드 — {og_why}"
        if cands and room > 0:
            j = judge(market, as_of, regime, info, macro, vix, rv20, cands) if ai else \
                {"squeeze_risk": SQUEEZE_FALLBACK, "fallback": "ai_off", "size_multiplier": SQUEEZE_MULT[SQUEEZE_FALLBACK]}
            status["llm"] = j
            mult = squeeze_mult(j.get("squeeze_risk"))
            if mult <= 0:
                shadow = {"date": str(as_of), "market": market, "squeeze_risk": j.get("squeeze_risk"),
                          "model_used": j.get("model_used"), "bull_case": j.get("bull_case"), "bear_case": j.get("bear_case"),
                          "summary": j.get("summary"),
                          "shadow_skipped_etfs": [{"ticker": t, "name": etf_name(t), "close_price": _close_px(data, t),
                                                   "full_weight": SHORT_WEIGHT} for t, _, _ in cands[:room]]}
                status["shadow"] = shadow
                if not dry_run and D.get("ai_cache") is not None:
                    D["ai_cache"].put(f"{SHADOW_PREFIX}{market}:{as_of}", None, "regime_shadow", shadow, None, None, use_mem=False)
                status["why"] = "스퀴즈 위험 HIGH — 인버스 보류 (그림자 기록)"
            else:
                for t, k, r20 in cands:
                    atr = atr_pct(data[t])
                    extra = {"underlying": k, "underlying_ret20": r20, "atr_pct": atr, "stop_pct": inverse_stop_pct(atr),
                             "squeeze_risk": j.get("squeeze_risk"), "size_multiplier": mult,
                             "llm": {x: j.get(x) for x in ("bull_case", "bear_case", "summary", "fallback")}}
                    if mult < 1.0:
                        extra["shadow_full_weight"] = SHORT_WEIGHT
                    picks.append((t, "SHORT_INVERSE", round(SHORT_WEIGHT * mult, 4),
                                  inverse_stop_price(_close_px(data, t), atr), dict(extra, model_used=j.get("model_used"))))
    out = []
    for t, leg, w, stop, extra in picks[:room]:
        close = _close_px(data, t)
        if close is None:
            continue
        model = extra.pop("model_used", None)
        ev = {"strategy": st["key"], "engine": "regime_ls", "path": "regime_" + leg.lower(), "regime": regime,
              "regime_info": dict(info, index=INDEX_NAME[market]), "leg_type": leg, "is_etf": True, "weight": w,
              "kr_rv20": rv20, "us_vix": vix if market == "US" else None, "params": p, **extra}
        be.stamp_evidence(ev, market, t, etf_name(t), data.get(t), model_used=model)
        label = "롱 섹터" if leg == "LONG_SECTOR" else "인버스"
        reason = (f"[섹터 롱숏 · {regime}] {label} {etf_name(t)} · 비중 {w * 100:g}%"
                  + (f" · RS {extra.get('rs_rank')}위" if leg == "LONG_SECTOR" else
                     f" · 기초지수 20일 {extra.get('underlying_ret20'):+.1f}% · 손절 {extra.get('stop_pct'):.1f}% · 스퀴즈 {extra.get('squeeze_risk')}"))
        out.append(S(strategy_key=st["key"], ticker=t, name=etf_name(t), market=market, side="BUY", signal_date=as_of,
                     price_at_signal=close, entry_price=close, target_price=None, stop_price=stop, rr=None,
                     confidence=None, quant_score=None, reason=reason[:300],
                     evidence_json=json.dumps(ev, ensure_ascii=False, default=str), status="PENDING"))
        status["picks"].append({"ticker": t, "name": etf_name(t), "leg_type": leg, "weight": w, "stop_price": stop})
    for t, leg, w, stop, extra in picks[room:]:
        status["skipped"].append({"ticker": t, "why": "슬롯 부족"})
    if not dry_run and D.get("ai_cache") is not None:
        try:
            prev = (D["ai_cache"].get(STATUS_PREFIX + market, use_mem=False) or [None])[0] or {}
            last_llm = status["llm"] or prev.get("last_llm")
            D["ai_cache"].put(STATUS_PREFIX + market, None, "regime_ls_status", dict(status, last_llm=last_llm), None, None,
                              use_mem=False)
        except Exception as e:
            be.log(f"[regime_ls] {market} 상태 저장 실패: {e}")
    for sig, why, px in to_close:                    # 장 마감 청산 반영 (그날 종가)
        if sig.status == "PENDING":
            sig.status, sig.status_reason = "CANCELLED", f"{why[1]} (체결 전 취소)"[:200]
        else:
            be._close(sig, why[0], px, as_of, fee)
            sig.status_reason = why[1][:200]
    be.log(f"[regime_ls] {market} {regime} · 청산 {len(status['exits'])} · 신규 {[z['ticker'] for z in status['picks']]}"
           + (f" · {status.get('why')}" if status.get("why") else ""))
    return out, status


def overview_status(ai_cache=None):
    """/api/ai-bots/overview regime_ls_status: {KR, US} — ai_cache 만 (외부 호출 0)."""
    ac = ai_cache or _be().D.get("ai_cache")
    out = {}
    for m in ("KR", "US"):
        st = None
        try:
            hit = ac.get(STATUS_PREFIX + m, use_mem=False) if ac is not None else None
            st = hit[0] if hit else None
        except Exception:
            st = None
        st = st or {}
        llm = st.get("last_llm") or {}
        out[m] = {"date": st.get("date"), "regime": st.get("regime"), "index": INDEX_NAME[m],
                  "index_info": st.get("index_info"), "high_vol": st.get("high_vol"), "high_vol_why": st.get("high_vol_why"),
                  "oversold_guard": st.get("oversold_guard"), "why": st.get("why"),
                  "kr_rv20": st.get("kr_rv20") if m == "KR" else None, "us_vix": st.get("us_vix") if m == "US" else None,
                  "squeeze_risk": llm.get("squeeze_risk"), "size_multiplier": llm.get("size_multiplier"),
                  "bull_case": llm.get("bull_case"), "bear_case": llm.get("bear_case"), "summary": llm.get("summary"),
                  "model_used": llm.get("model_used"), "llm_date": llm.get("date"),
                  "picks": st.get("picks") or [], "exits": st.get("exits") or []}
    return out
