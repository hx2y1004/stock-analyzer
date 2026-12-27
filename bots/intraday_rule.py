# -*- coding: utf-8 -*-
"""장중 매매 봇의 계산. numpy 만 씀. 네트워크 · DB · 주문 없음.

미국: 15:45(뉴욕) 분봉이 끝나면 대상 전체에 한 번 점수를 매겨 삼 → 다음 거래일 10:00 분봉이 끝나면 팖
한국: 13:00~15:10 에 10분마다 점수를 매겨 삼(테마 · 업종 ETF) → 다음 거래일 9:30 분봉이 끝나면 팖
두 나라 모두 5칸, 한 칸 = 그 규칙 몫의 그날 시작 금액 ÷ 5. 반일장 오후에는 사지 않음

daily[종목] = {"o","h","l","c","v"}: 전 거래일까지의 일봉 배열(오래된 것부터, 배당 · 분할 반영, 254개 이상 권함)
bars[종목]  = [(개장 뒤 몇 분째, 시, 고, 저, 종, 거래량), ...]: 오늘 분봉. 9:30(한국 9:00)에 시작한 봉이 0. 일봉과 같은 가격 기준
"""
import json
import numpy as np

SLOTS = 5
RULE = {"US": dict(buy=(375,), sell=30, times=2.0, min_pool=30),
        "KR": dict(buy=tuple(range(240, 371, 10)), sell=30, times=1.0, min_pool=30)}
TWIN = 0.95                                   # 한국: 60일 상관이 이보다 높은 ETF 는 함께 들지 않음


def load_model(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def prior(d):
    """전 거래일까지의 일봉 → 전날 종가, 하루 폭(14일), 20일 거래대금, 재료 9개, 60일 하루 수익"""
    c, h, l, v = (np.asarray(d[k], float) for k in "chlv")
    p = np.r_[np.nan, c[:-1]]
    hi, lo = np.fmax(h, p), np.fmin(l, p)
    if len(c) < 15 or np.isfinite((hi - lo)[-14:]).sum() < 10:
        return None
    at, to = np.nanmean((hi - lo)[-14:]), np.nanmean((c * v)[-20:])
    back = lambda n: c[-1] / c[-1 - n] - 1 if len(c) > n else np.nan
    pos = (c[-1] - lo[-1]) / (hi[-1] - lo[-1]) if hi[-1] > lo[-1] else np.nan
    x = [back(5), back(20), back(60), back(252), c[-1] / np.nanmax(h[-20:]) - 1, back(1), pos, at / c[-1], np.log10(to) if to > 0 else np.nan]
    r = np.clip(c / p - 1, -.3, .3)[-60:]
    r = np.nan_to_num(np.r_[np.zeros(60 - len(r)), r])
    return (c[-1], at, to, x, r) if at > 0 and to > 0 else None


def features(k, daily, bars):
    """k 분째 봉까지로 만든 (종목 목록, 재료 표, 60일 수익)"""
    J, P, I = [], [], []
    for t in sorted(bars):
        b = np.array([x for x in bars[t] if 0 <= x[0] <= k and x[5] > 0], float)
        p = prior(daily[t]) if t in daily and len(b) >= 5 else None
        if p:
            J.append(t); P.append(p); I.append(b)
    n = len(J)
    if n < RULE["US"]["min_pool"]:
        return J, None, None
    pc, at, to = (np.array([p[i] for p in P]) for i in range(3))
    now, op, b15, b60, vw, hi, lo, age, am, am15 = (np.full(n, np.nan) for _ in range(10))
    for i, b in enumerate(I):
        m, o, h, l, c, v = b.T
        upto = lambda q: c[m <= q][-1] if (m <= q).any() else np.nan
        now[i], op[i], b15[i], b60[i] = c[-1], o[0], upto(max(k - 15, 0)), upto(max(k - 60, 0))
        vw[i] = ((h + l + c) / 3 * v).sum() / v.sum()
        hi[i], lo[i] = h.max(), l.min()
        age[i] = k - m[h >= np.maximum.accumulate(h)].max()
        am[i], am15[i] = (c * v).sum(), (c * v)[m > k - 15].sum()
    rd = now / pc - 1
    R = np.array([p[4] for p in P]).T                                       # 60일 × 종목
    z = R - R.mean(1, keepdims=True)
    z = (z - z.mean(0)) / np.maximum(z.std(0), 1e-9)
    cc = z.T @ z
    np.fill_diagonal(cc, -1e9)
    g = np.nan_to_num(rd)[np.argpartition(-cc, 10, 1)[:, :10]]              # 가장 닮은 10종목의 오늘 움직임
    rank = np.array([((am < a).sum() + ((am == a).sum() + 1) / 2) / n for a in am])
    with np.errstate(all="ignore"):
        X = np.column_stack([(now - pc) / at, (now - op) / at, (op - pc) / at, (now - b15) / at, (now - b60) / at, (now - vw) / at,
                             np.where(hi > lo, (now - lo) / (hi - lo), .5), age, np.log10(np.maximum(am / to, 1e-4)),
                             am15 / np.maximum(am, 1) * (k + 1) / 15, rank, g.mean(1) * pc / at, (g > 0).mean(1),
                             np.full(n, rd.mean()), np.full(n, k), rd, np.array([p[3] for p in P])])
    return J, X, R


def predict(model, X):
    """작은 나무 150개의 합 = 앞으로의 수익이 대상 평균보다 얼마나 나을지"""
    X = X.astype(np.float32)
    B = np.stack([np.where(np.isnan(X[:, f]), 31, np.searchsorted(np.array(e, np.float32), X[:, f], side="right")) for f, e in enumerate(model["edges"])])
    s = np.zeros(X.shape[0])
    for levels, leaf in model["trees"]:
        nd = np.zeros(X.shape[0], int)
        for sp in levels:
            r = np.zeros(X.shape[0], int)
            for i, q in enumerate(sp):
                if q is not None:
                    w = nd == i
                    r[w] = B[q[0]][w] > q[1]
            nd = nd * 2 + r
        s += np.array(leaf)[nd]
    return s


def round_trip(market, price):
    """왕복 비용. 한국 ETF 는 호가 한 칸 두 번 + 수수료(세금 없음)"""
    return .002 if market == "US" else 2 * max((1 if round(price) < 2000 else 5) / price, .0005) + .0003


def pick(model, market, k, daily, bars, held=(), done=()):
    """k 분째에 살 [(종목, 점수)]. held = 지금 가진 종목, done = 오늘 이미 산 종목"""
    J, X, R = features(k, daily, bars)
    if X is None or k not in RULE[market]["buy"]:
        return []
    s, px = predict(model, X), {t: [x for x in bars[t] if x[0] <= k and x[5] > 0][-1][4] for t in J}
    C = np.nan_to_num(np.corrcoef(R.T))
    at = {t: i for i, t in enumerate(J)}
    have, out = [t for t in held], []
    for i in np.argsort(-s, kind="stable"):
        t = J[i]
        if len(have) >= SLOTS:
            break
        if s[i] < RULE[market]["times"] * round_trip(market, px[t]) or t in have or t in done:
            continue
        if market == "KR" and (px[t] < 1000 or X[i, 15] >= .29 or any(u in at and C[at[u], i] > TWIN for u in have)):
            continue
        have.append(t)
        out.append((t, float(s[i])))
    return out
