"""커스텀 봇의 추가 조건 계산. 숫자만 받아 숫자 · 까닭을 돌려줌 (네트워크 · DB 없음, 시험하기 쉽게 lab_runner 와 나눔).

일봉은 정규장이 끝난 봉만 오래된 순으로 [(날짜, 시, 고, 저, 종[, 거래량])], 1분봉은 (개장 뒤 몇 분째, 시, 고, 저, 종, 거래량).
  2A : 56봉 이상 — 20 · 50일선, RSI, 55일 고가, 경과 시간으로 보정한 거래량 배수, 그날 본장 등락률 · 거래대금
  2B : 130봉 이상 — 120일선(위치 · 방향), 120일 수익률, 보유 종목의 VWAP 이탈
  조건식(buy.rules · exit.rules) : 줄마다 "지표 비교 값". "그리고(AND)"가 "또는(OR)"보다 먼저 묶임 — A 그리고 B 또는 C = (A 그리고 B) 또는 C.
      값을 모르는 줄은 충족하지 않은 것으로 봄. 나중에 확인하는 지표(LATE: 수급 · 실적 · 공매도 · 뉴스)는 다른 줄만으로 결론이 나지 않을 때만 필요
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


def _rsi_avg(closes, n=14):
    """→ (평균 상승폭, 평균 하락폭) | None. 첫 n 개는 단순 평균, 그 뒤는 와일더 방식"""
    d = [b - a for a, b in zip(closes, closes[1:])]
    if len(d) < n:
        return None
    up, dn = sum(max(x, 0) for x in d[:n]) / n, sum(max(-x, 0) for x in d[:n]) / n
    for x in d[n:]:
        up, dn = (up * (n - 1) + max(x, 0)) / n, (dn * (n - 1) + max(-x, 0)) / n
    return up, dn


def rsi(closes, n=14):
    """와일더 방식 RSI. 첫 n 개는 단순 평균"""
    w = _rsi_avg(closes, n)
    if w is None:
        return None
    up, dn = w
    return 100. if dn == 0 and up > 0 else 50. if dn == 0 else 100 - 100 / (1 + up / dn)


def rsi_turn(ind, line, n=14):
    """마지막 종가의 RSI 가 line 이하일 때, 오늘 RSI 가 다시 line 위로 올라서는 가격 | None(과매도가 아님 · 자료 부족)"""
    if ind.get("rsi") is None or ind["rsi"] > line or line >= 100:
        return None
    up, dn = ind["rsi_avg"]
    return ind["close"] + max(0, (line / (100 - line) * dn - up) * (n - 1))


def _ema(v, n):
    out = [v[0]]
    for x in v[1:]:
        out.append(out[-1] + (x - out[-1]) * 2 / (n + 1))
    return out


def _below_since(gap, dates):
    """gap(빠른 선 - 느린 선)이 마지막에 아래로 바뀐 날. 지금 위에 있거나 처음부터 아래였으면 None"""
    k = len(gap)
    while k and gap[k - 1] < 0:
        k -= 1
    return dates[k] if 0 < k < len(gap) else None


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
    if n:
        out.update(_more(rows, c, n, ma))
    return out


def _more(rows, c, n, ma):
    """매수 기준 · 조건식에 쓰는 값. 봉이 모자란 값은 넣지 않음"""
    dates, tr = [r[0] for r in rows], [max(r[2], p[4]) - min(r[3], p[4]) for p, r in zip(rows, rows[1:])]
    o, h, l, k = rows[-1][1:5]
    v = rows[-1][5] if len(rows[-1]) > 5 else None
    out = {"date": dates[-1], "close": k, "prev_high": h, "last_volume": v, "lows": [r[3] for r in rows[-30:]], "strong_bull": (k - l) / (h - l) * 100 if k > o and h > l else 0, "body_drop": max(0, (o - k) / o * 100)}
    line = lambda w, m: [sum(c[i - w + 1:i + 1]) / w for i in range(n - m, n)]                 # 마지막 m 일의 w 일선
    for w in (5, 20, 60):
        if n >= w:
            out[f"ma{w}"] = ma(w)
    if n >= 15:
        out.update(rsi_avg=_rsi_avg(c), rsi=rsi(c), atr14=sum(tr[-14:]) / 14)
    if n >= 16:
        raw = [(c[i] - lo) / (hi - lo) * 100 if hi > lo else 50. for i in range(n - 3, n) for lo, hi in [(min(r[3] for r in rows[i - 13:i + 1]), max(r[2] for r in rows[i - 13:i + 1]))]]
        out["stoch_k"] = sum(raw) / 3
    if n >= 20:
        mid = [sum(c[i - 19:i + 1]) / 20 for i in range(19, n)]
        sd = [math.sqrt(sum((x - m) ** 2 for x in c[i - 19:i + 1]) / 19) for i, m in zip(range(19, n), mid)]
        out.update(high20=max(r[2] for r in rows[-20:]), low20=min(r[3] for r in rows[-20:]), close20=c[-20], bb=(mid[-1] - 2 * sd[-1], mid[-1] + 2 * sd[-1]),
                   bb_out=next((dates[i] for i in range(n - 1, 18, -1) if c[i] > mid[i - 19] + 2 * sd[i - 19]), None))
    if n >= 21:
        out["atr20"] = sum(tr[-20:]) / 20
    if n >= 22 and sum(tr[-21:-1]):
        out["tr_ratio"] = tr[-1] / (sum(tr[-21:-1]) / 20)
    cross = []
    for a, b in ((5, 20), (20, 60)):                                   # 골든크로스: 지금 위에 있고 지난 5거래일 안에 아래였음
        if n >= b + 5:
            g = [x > y for x, y in zip(line(a, 6), line(b, 6))]
            cross.append(g[-1] and not all(g))
    if cross:
        m = min(n - 19, 60)
        out.update(golden_cross=any(cross), dead_on=_below_since([x - y for x, y in zip(line(5, m), line(20, m))], dates[-m:]))
    if n >= 35:
        macd = [a - b for a, b in zip(_ema(c, 12), _ema(c, 26))]
        hist = [(a - b) / x * 100 for a, b, x in zip(macd, _ema(macd, 9), c)]
        out.update(macd_hist=hist[-1], macd_down_on=_below_since(hist[26:], dates[26:]))
    return out


# ── 1단계 사전 필터 (전일 확정 지표) ────────────────────────────────────
PRE_RANGES = ("stoch_k", "atr_pct")       # 하한 · 상한이 모두 있는 것


def prefilter(ind):
    """끝난 일봉의 지표 → 1단계 거르기에 쓰는 값. 켜고 끄는 둘만 참 · 거짓이고 나머지는 숫자 그대로(문턱은 봇마다 다름). 모르는 값은 None. atr_pct 는 전일 종가 기준"""
    g = ind.get
    flag = lambda key, x: None if g(key) is None else bool(x)
    return {"date": str(g("date")), "golden_cross": flag("golden_cross", g("golden_cross")), "ma120_rising": flag("ma120", (g("ma120") or 0) > (g("ma120_before") or 0)),
            "macd_hist": g("macd_hist"), "strong_bull": g("strong_bull"), "stoch_k": g("stoch_k"), "atr_pct": g("atr20") / g("close") * 100 if g("atr20") and g("close") else None}


def pre_tests(u):
    """켜 둔 전일 지표 거르기 → [(값 이름, 통과하는지)]. MACD 만 '보다 클 때', 나머지는 그 값을 포함"""
    out = [(k, bool) for k in ("ma120_rising", "golden_cross") if u.get(f"{k}_only")]
    for key, name, cmp in (("macd_hist_min", "macd_hist", ">"), ("strong_bull_min", "strong_bull", ">="), ("stoch_k_min", "stoch_k", ">="), ("stoch_k_max", "stoch_k", "<="), ("atr_pct_min", "atr_pct", ">="), ("atr_pct_max", "atr_pct", "<=")):
        if u.get(key) is not None:
            out.append((name, lambda x, v=u[key], ok=CMP[cmp]: ok(x, v)))
    return out


def flow_tests(u):
    """켜 둔 수급 · 실적 · 뉴스 거르기 → [(값 이름, 값이 있는 시장, 통과하는지)]. 값은 스크리너가 모아 둔 표와 테마 뉴스 표의 것 (lab_runner._lead)"""
    out = [("kr_foreign_5d", ("KR",), bool)] if u.get("kr_foreign_5d_only") else []
    for key, name, pools, cmp in (("kr_foreign_streak_min", "kr_foreign_streak", ("KR",), ">="), ("kr_inst_streak_min", "kr_inst_streak", ("KR",), ">="), ("earn_beat_streak_min", "earn_beat_streak", _STOCK, ">="),
                                  ("short_pct_min", "short_pct", _STOCK, ">="), ("short_pct_max", "short_pct", _STOCK, "<="), ("theme_buzz_min", "theme_buzz_24h", _STOCK, ">=")):
        if u.get(key) is not None:
            out.append((name, pools, lambda x, v=u[key], ok=CMP[cmp]: ok(x, v)))
    return out


def swing_low(ind, n):
    """끝난 일봉 마지막 n 개의 가장 낮은 값 | None"""
    L = (ind or {}).get("lows") or []
    return min(L[-n:]) if len(L) >= n else None


def opening_high(bars, upto, n=15):
    """개장 첫 n 분의 고가 | None(아직 n 분이 안 지났거나 그 사이 거래가 없음). upto = 몇 분째까지 받았는지"""
    return max((b[2] for b in bars if b[0] < n), default=None) if upto >= n else None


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


# ── 조건식 ──────────────────────────────────────────────────────────────
CMP = {">=": lambda x, v: x >= v - 1e-9, "<=": lambda x, v: x <= v + 1e-9, ">": lambda x, v: x > v + 1e-9, "<": lambda x, v: x < v - 1e-9}
_ALL, _STOCK, _KR = ("US", "KR", "KR_ETF"), ("US", "KR"), ("KR", "KR_ETF")
# 이름: (화면 이름, 기본 비교, 기본 값, 이 값이 있는 시장). 1 · 0 은 그렇다 · 아니다. 화면(lab_arena.js)도 같은 표를 씀
BUY_INDS = {
    "dc20_break": ("20일 고가 대비 %", ">=", 0, _ALL), "high55_break": ("55일 고가 대비 %", ">=", 0, _ALL), "high52_near": ("52주 고가까지 남은 %", "<=", 5, _STOCK), "ts_pivot_break": ("피벗(돌파 기준가) 대비 %", ">=", 0, _STOCK),
    "orb_break": ("개장 15분 고가 대비 %", ">=", 0, _ALL), "prev_high": ("전일 고가 대비 %", ">=", 0, _ALL), "gap_open_max": ("시가 갭 %", "<=", 3, _ALL), "strong_bull": ("전일 양봉의 종가 위치 (0~100)", ">=", 70, _ALL),
    "ma_align": ("이평 정배열 5>20>60 (1 · 0)", ">=", 1, _ALL), "ts_stage2_sqz": ("Stage 2 + 볼린저 스퀴즈 (1 · 0)", ">=", 1, _STOCK), "golden_cross": ("최근 5일 골든크로스 (1 · 0)", ">=", 1, _ALL), "ma20_disp": ("20일선 이격도 %", "<=", 5, _ALL),
    "vwap_reclaim": ("VWAP 대비 %", ">=", 0, _ALL), "trend_score": ("추세 점수", ">=", 60, _STOCK), "rsi14": ("RSI (14일)", ">=", 50, _ALL), "macd_gc": ("MACD 히스토그램 (종가 대비 %)", ">", 0, _ALL), "stoch_k": ("스토캐스틱 %K", "<=", 30, _ALL),
    "ret20": ("20일 수익률 %", ">=", 5, _ALL), "bb_pos": ("볼린저 밴드 위치 (0~100)", "<=", 30, _ALL), "vol_ratio": ("거래량, 평소 같은 시각의 배수", ">=", 1.5, _ALL), "atr_pct": ("하루 평균 변동폭 %", "<=", 5, _ALL), "ts_rs_pct": ("상대강도 (0~100)", ">=", 80, _STOCK),
    "kr_foreign_streak": ("외국인 연속 순매수 일수", ">=", 3, _KR), "kr_inst_streak": ("기관 연속 순매수 일수", ">=", 3, _KR), "kr_foreign_5d": ("외국인 5일 순매수 (1 · 0)", ">=", 1, _KR),
    "earn_beat_streak": ("연속 어닝 서프라이즈 횟수", ">=", 2, _STOCK), "short_pct": ("공매도 비중 %", "<=", 10, _STOCK), "theme_buzz_24h": ("테마 뉴스 24시간 건수", ">=", 10, _STOCK)}
SELL_INDS = {
    "ma5_break": ("5일선 아래로 내려온 %", ">=", 0, _ALL), "ma20_break": ("20일선 아래로 내려온 %", ">=", 0, _ALL), "dead_cross": ("5 · 20일선 데드크로스 (1 · 0)", ">=", 1, _ALL), "ts_stage2_exit": ("Stage 2 상승 추세 끝남 (1 · 0)", ">=", 1, _STOCK),
    "dc20_low": ("20일 저가 아래로 내려온 %", ">=", 0, _ALL), "vwap_loss": ("VWAP 이탈 (1 · 0)", ">=", 1, _ALL), "rsi_over": ("RSI (14일)", ">=", 75, _ALL), "macd_dc": ("MACD 데드크로스 (1 · 0)", ">=", 1, _ALL),
    "bb_upper_re": ("볼린저 상단 이탈 뒤 재진입 (1 · 0)", ">=", 1, _ALL), "bear_dump": ("대량 거래 음봉 하락 %", ">=", 3, _ALL), "upper_wick": ("오늘 고점에서 밀린 %", ">=", 5, _ALL), "liq_upper_tp": ("상한가까지 남은 %", "<=", 2, _KR),
    "pnl_pct": ("현재 수익률 %", ">=", 10, _ALL), "peak_dd": ("최고 수익률에서 반납한 %p", ">=", 7, _ALL), "atr_spike": ("전일 변동폭, 평소의 배수", ">=", 2.5, _ALL), "disc_neg_exit": ("보유 중 악재 공시 (1 · 0)", ">=", 1, _STOCK),
    "kr_foreign_out": ("외국인 연속 순매도 일수", ">=", 3, _KR), "kr_inst_out": ("기관 연속 순매도 일수", ">=", 3, _KR), "idx_ma20_break": ("시장 지수가 20일선 아래 %", ">=", 0, _ALL)}
LATE = {"kr_foreign_streak", "kr_inst_streak", "kr_foreign_5d", "earn_beat_streak", "short_pct", "theme_buzz_24h", "kr_foreign_out", "kr_inst_out"}
MINUTE_BUY, MINUTE_SELL = {"vwap_reclaim", "orb_break", "vol_ratio"}, {"vwap_loss", "bear_dump"}      # 1분봉이 있어야 하는 것
DUMP_VOL = 1.5                            # 대량 거래 음봉: 평소 거래량의 이 배 이상


def _groups(rules, inds, pool, drop):
    """OR 로 나눈 묶음 → [(번호, [줄들])]. drop = 이 시장에 없는 지표의 줄은 없는 것으로 침(그래서 빈 묶음은 뺌)"""
    out = []
    for r in rules:
        if r["op"] != "AND" or not out:
            out.append((len(out), []))
        if not drop or pool in inds[r["ind"]][3]:
            out[-1][1].append(r)
    return [g for g in out if g[1]]


def _hit(r, vals):
    """→ True · False · None(나중에 확인하는 지표라 아직 모름)"""
    x = vals.get(r["ind"])
    if x is None:
        return None if r["ind"] in LATE and r["ind"] not in vals else False
    return CMP[r["cmp"]](float(x), r["val"])


def eval_buy_rules(rules, vals, pool, na_pass=True):
    """매수 조건식 → (True · False · None(더 확인할 것이 있음), 막은 줄의 이름, 더 확인할 지표들)"""
    groups, why, need = _groups(rules, BUY_INDS, pool, na_pass), "", []
    if not groups:
        return True, "", []
    for _, g in groups:
        got = [_hit(r, vals) for r in g]
        if all(got):
            return True, "", []
        if False not in got:
            need += [r["ind"] for r, x in zip(g, got) if x is None]
        why = why or next((BUY_INDS[r["ind"]][0] for r, x in zip(g, got) if not x), "")
    return (None if need else False), why, need


def late_state(rules, vals, pool, na_pass=True):
    """매수 조건식의 수급 · 실적 줄만 지금 아는 값으로 봄 → True(막지 않음) · False(맞지 않음) · None(아직 모름)"""
    got = [[_hit(r, vals) for r in g if r["ind"] in LATE] for _, g in _groups(rules, BUY_INDS, pool, na_pass)]
    L = [False if False in g else None if None in g else True for g in got]
    return not L or True in L or (None if None in L else False)


def eval_sell_rules(rules, vals, pool, fired=()):
    """매도 조건식 → ((묶음 번호, 매도 비율, 이름) | None, 더 확인할 지표들). 묶음의 비율은 그 안에서 가장 큰 것. 여러 묶음이 맞으면 가장 많이 파는 것.
    fired = 이미 한 번 나눠 판 묶음(다시 팔지 않음)"""
    best, need = None, []
    for i, g in _groups(rules, SELL_INDS, pool, True):
        pct = max(r["sell_pct"] for r in g)
        if i in fired and pct < 100:
            continue
        got = [_hit(r, vals) for r in g]
        if all(got):
            if best is None or pct > best[1]:
                best = i, pct, " + ".join(SELL_INDS[r["ind"]][0] for r in g)
        elif False not in got:
            need += [r["ind"] for r, x in zip(g, got) if x is None]
    return best, need


def _over(px, base):
    return (px / base - 1) * 100 if px and base else None


def buy_values(ind, px, row=None, live=None):
    """일봉 · DB · 오늘 값 → 매수 지표 {이름: 값}. row = DB 값(high52 · pivot · stage2 · squeeze · trend_score · rs_pct), live = {open, orb, vwap, vol_ratio}. LATE 지표는 넣지 않음"""
    d, r, w = ind or {}, row or {}, live or {}
    g = d.get
    bb, flag = g("bb"), lambda x: None if x is None else int(bool(x))
    return {"dc20_break": _over(px, g("high20")), "high55_break": _over(px, g("high55")), "high52_near": (1 - px / r["high52"]) * 100 if r.get("high52") else None, "ts_pivot_break": _over(px, r.get("pivot")),
            "orb_break": _over(px, w.get("orb")), "prev_high": _over(px, g("prev_high")), "gap_open_max": _over(w.get("open"), g("close")), "strong_bull": g("strong_bull"),
            "ma_align": int(d["ma5"] > d["ma20"] > d["ma60"]) if all(g(k) for k in ("ma5", "ma20", "ma60")) else None,
            "ts_stage2_sqz": None if r.get("stage2") is None or r.get("squeeze") is None else int(bool(r["stage2"] and r["squeeze"])), "golden_cross": flag(g("golden_cross")), "ma20_disp": _over(px, g("ma20")),
            "vwap_reclaim": _over(px, w.get("vwap")), "trend_score": r.get("trend_score"), "rsi14": g("rsi"), "macd_gc": g("macd_hist"), "stoch_k": g("stoch_k"), "ret20": _over(px, g("close20")),
            "bb_pos": (px - bb[0]) / (bb[1] - bb[0]) * 100 if bb and bb[1] > bb[0] else None, "vol_ratio": w.get("vol_ratio"), "atr_pct": g("atr20") / px * 100 if g("atr20") else None, "ts_rs_pct": r.get("rs_pct")}


def sell_values(ind, px, avg, opened, row=None, live=None):
    """→ 매도 지표 {이름: 값}. opened = 산 날(그 시장 날짜): 사기 전에 이미 일어난 신호로는 팔지 않음.
    live = {open, high, vol_ratio, vwap_loss, peak, upper(오늘 상한가), index_px, index_ma20, bad_news}"""
    d, r, w = ind or {}, row or {}, live or {}
    g, under = d.get, lambda base: (1 - px / base) * 100 if base else None
    since = lambda key: int(g(key) is not None and g(key) >= opened) if d else None
    mine = g("date") is not None and g("date") >= opened                # 마지막 일봉이 산 뒤의 것인지
    dump = [d["body_drop"]] if mine and g("vol20") and (g("last_volume") or 0) >= DUMP_VOL * d["vol20"] else []
    if w.get("open") and (w.get("vol_ratio") or 0) >= DUMP_VOL:
        dump.append(max(0, (1 - px / w["open"]) * 100))
    ix, m = w.get("index_px"), w.get("index_ma20")
    return {"ma5_break": under(g("ma5")), "ma20_break": under(g("ma20")), "dead_cross": since("dead_on"), "ts_stage2_exit": None if r.get("stage2") is None else int(not r["stage2"]), "dc20_low": under(g("low20")),
            "vwap_loss": w.get("vwap_loss"), "rsi_over": g("rsi"), "macd_dc": since("macd_down_on"), "bb_upper_re": int(bool(since("bb_out")) and px < d["bb"][1]) if g("bb") else None, "bear_dump": max(dump, default=0),
            "upper_wick": max(0, under(max(w["high"], px))) if w.get("high") else None, "liq_upper_tp": under(w["upper"]) if w.get("upper") else None, "pnl_pct": _over(px, avg),
            "peak_dd": (max(w.get("peak") or 0, px) - px) / avg * 100, "atr_spike": (g("tr_ratio") if mine else 0) if d else None, "disc_neg_exit": w.get("bad_news"), "idx_ma20_break": (1 - ix / m) * 100 if ix and m else None}
