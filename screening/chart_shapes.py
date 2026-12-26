"""차트 모양 (sa-v289): 쌍바닥 · 쌍봉 · 쐐기 · 삼각형 · 박스 · 깃발. 순수 계산 — 네트워크 · DB 없음.

화면의 static/js/pattern.js 와 식 · 상수 · 고르는 순서가 똑같다. 한쪽을 고치면 다른 쪽도 같이 고칠 것
(tests/test_chart_shapes_sa289.py 가 400개 일봉으로 두 결과를 맞춰 본다).
발굴 '차트 모양' 목록과 종목 상세 차트 표시에만 쓴다 — 점수 · 순위 · 알림 · AI 봇 · 추세 탭에는 쓰지 않는다.

후보 1개 = {name, c 모양이 확인된 봉, end 끝난 봉(-1 = 진행 중), way 끝난 방향(1 위 · -1 아래 · 0 기간 만료),
           want 완성 방향(0 = 양쪽), to 완성선 가격, segs · thin [[봉, 값, 봉, 값]], main 완성선인 segs 번호(-1 = thin), at 이름을 적을 봉}
"""
import math

BARS = 250
# 쌍바닥 · 쌍봉
W, GAP_MIN, GAP_MAX, WAIT, KEEP = 5, 10, 65, 40, 20
TOL, DEEP, NEAR = 0.03, 0.10, 0.97
# 쐐기 · 삼각형 · 박스 (비율은 모양이 시작할 때의 위아래 폭 기준)
V, SPAN_MIN, SPAN_MAX, LIFE, TOUCH = 3, 25, 90, 20, 5
HIGH, FLAT, FIT, NARROW = 0.08, 0.20, 0.15, 0.70
# 깃발
POLE, PDAY, FWAIT, FLIFE, BACK = 0.15, 10, 5, 20, 0.5
NAME = ("상승 쐐기", "하락 쐐기", "상승 삼각형", "하락 삼각형", "대칭 삼각형", "박스", "깃발")
WAY = (-1, 1, 1, -1, 0, 0, 1)


def _pivots(L, w):
    """앞뒤 w봉 중 가장 낮은 봉 번호. w봉 안에 붙어 있으면 앞의 것만."""
    out = []
    for d in range(w, len(L) - w):
        if L[d] <= min(L[d - w:d + w + 1]) and not (out and d - out[-1] <= w):
            out.append(d)
    return out


def _double(H, L, C):
    """쌍바닥. 쌍봉은 1/L · 1/H · 1/C 를 넣어 같은 식으로 찾는다."""
    n, out = len(C), []
    piv = _pivots(L, W)
    for j, b in enumerate(piv):
        if b + WAIT + KEEP < n - 1:
            continue
        for a in reversed(piv[:j]):                       # 가까운 바닥부터
            if b - a < GAP_MIN:
                continue
            if b - a > GAP_MAX:
                break
            lo, hi = min(L[a], L[b]), max(L[a], L[b])
            if hi / lo - 1 > TOL or min(L[a:b + 1]) < lo:
                continue
            m = a + 1
            for d in range(a + 1, b):
                if H[d] > H[m]:
                    m = d
            to = H[m]
            if to / hi - 1 < DEEP:
                continue
            if min(L[max(a - 40, 0):a]) < L[a] or max(H[max(a - 60, 0):a]) < to:      # 앞서 충분히 내려온 끝의 바닥만
                continue
            end, way = -1, 0
            for d in range(b + 1, min(b + WAIT + 1, n)):
                if C[d] > to or C[d] < lo:
                    end, way = d, 1 if C[d] > to else -1
                    break
            if end < 0 and b + WAIT < n - 1:
                end = b + WAIT
            e = end if end >= 0 else n - 1
            segs = [[a, L[a], m, to], [m, to, b, L[b]], [b, L[b], e, to if way == 1 else C[e]]]
            s = a
            for d in range(a - 1, max(a - GAP_MAX, 0) - 1, -1):      # 왼쪽 다리: 완성선 높이에서 첫 바닥까지
                if L[d] < L[a]:
                    break
                if H[d] >= to:
                    s = d
                    segs.insert(0, [d, to, a, L[a]])
                    break
            out.append({"name": "쌍바닥", "c": b + W, "end": end, "way": way, "want": 1, "to": to,
                        "segs": segs, "thin": [[s, to, e, to]], "main": -1, "at": m})
            break
    return out


def _tops(H, L, C):
    """쌍봉: 뒤집은 값으로 찾은 쌍바닥을 원래 값으로 되돌린다."""
    out = _double([1 / v for v in L], [1 / v for v in H], [1 / v for v in C])
    for p in out:
        p["name"], p["to"], p["way"], p["want"] = "쌍봉", 1 / p["to"], -p["way"], -1
        for g in p["segs"] + p["thin"]:
            g[1], g[3] = 1 / g[1], 1 / g[3]
    return out


def _fit(ps, X, s):
    """점 ps 를 지나는 최소제곱 직선 → (s 봉에서의 값, 봉당 기울기). 합은 화면과 같은 순서로 직접 더한다."""
    n = len(ps)
    mx = my = 0.0
    for p in ps:
        mx += p - s
        my += X[p]
    mx, my = mx / n, my / n
    a = b = 0.0
    for p in ps:
        a += (p - s - mx) * (X[p] - my)
        b += (p - s - mx) * (p - s - mx)
    k = a / b
    return my - k * mx, k


def _shape(hs, ls, H, L, C, c):
    """고점 hs · 저점 ls 가 이루는 모양 → (NAME 번호, 기준 봉, 위 직선, 아래 직선) | None.
    c: 마지막 고점/저점 봉. 기준 봉 = 위아래 선이 모두 시작된 봉 (폭은 여기서 잰다)."""
    if len(hs) < 2 or len(ls) < 2 or len(hs) + len(ls) < TOUCH:
        return None
    s = max(hs[0], ls[0])
    u, w = _fit(hs, H, s), _fit(ls, L, s)
    span = c - s
    h0 = u[0] - w[0]
    h1 = h0 + (u[1] - w[1]) * span
    if w[0] <= 0 or h1 <= 0 or h0 / w[0] < HIGH:
        return None
    gap = FIT * h0
    for ps, X, f in ((hs, H, u), (ls, L, w)):
        for p in ps:
            if abs(X[p] - (f[0] + f[1] * (p - s))) > gap:
                return None
    for d in range(min(hs[0], ls[0]), c + 1):
        if (d >= hs[0] and C[d] > u[0] + u[1] * (d - s) + gap) or (d >= ls[0] and C[d] < w[0] + w[1] * (d - s) - gap):
            return None
    du, dw = u[1] * span / h0, w[1] * span / h0            # 위 · 아래 선이 움직인 정도
    fu, fw = abs(du) <= FLAT, abs(dw) <= FLAT
    if h1 > NARROW * h0:
        k = 5 if fu and fw else -1
    elif fu:
        k = 4 if fw else 2
    elif fw:
        k = 3
    elif du > 0:
        k = 0
    else:
        k = 1 if dw < 0 else 4
    return None if k < 0 else (k, s, u, w)


def _lines(H, L, C):
    """쐐기 · 삼각형 · 박스."""
    n, out = len(C), []
    hs, ls = _pivots([-v for v in H], V), _pivots(L, V)
    pts = sorted(set(hs + ls))
    for j, e in enumerate(pts):
        c = e + V
        if c + LIFE + KEEP < n - 1:
            continue
        for s0 in pts[:j]:                                 # 긴 것부터
            if e - s0 > SPAN_MAX:
                continue
            if e - s0 < SPAN_MIN:
                break
            ph, pl = [p for p in hs if s0 <= p <= e], [p for p in ls if s0 <= p <= e]
            r = _shape(ph, pl, H, L, C, e)
            if r is None:
                continue
            k, s, u, w = r
            end, way = -1, 0
            for d in range(e + 1, min(c + LIFE + 1, n)):
                hi, lo = u[0] + u[1] * (d - s), w[0] + w[1] * (d - s)
                if hi <= lo:                               # 두 선이 만남 = 기간 만료
                    end = d - 1
                    break
                if C[d] > hi or C[d] < lo:
                    end, way = d, 1 if C[d] > hi else -1
                    break
            if end < 0 and c + LIFE < n - 1:
                end = c + LIFE
            x = end if end >= 0 else n - 1
            main = 1 if (way or WAY[k]) < 0 else 0
            f, a = (w, pl[0]) if main else (u, ph[0])
            out.append({"name": NAME[k], "c": c, "end": end, "way": way, "want": WAY[k], "to": f[0] + f[1] * (x - s),
                        "segs": [[i, g[0] + g[1] * (i - s), x, g[0] + g[1] * (x - s)] for i, g in ((ph[0], u), (pl[0], w))], "thin": [], "main": main,
                        "at": a if (f[1] > 0 if main else f[1] < 0) else (a + x) // 2})      # 기울어 내려가는 선은 시작점에 (이름이 선과 겹치지 않게)
            break
    return out


def _flags(H, L, C):
    """깃발: 짧은 기간의 큰 상승 뒤 절반 안쪽의 쉬어 가기. 완성선 = 깃대 끝."""
    n, out = len(C), []
    for t in range(PDAY, n - FWAIT):
        if t + FLIFE + KEEP < n - 1:
            continue
        to = H[t]
        if to < max(H[t - PDAY:t + FWAIT + 1]):
            continue
        b = t - PDAY
        for d in range(t - PDAY, t):
            if L[d] <= L[b]:
                b = d
        if to / L[b] - 1 < POLE:
            continue
        floor = to - BACK * (to - L[b])
        end, way, k = -1, 0, t + 1
        for d in range(t + 1, min(t + FLIFE + 1, n)):
            if C[d] > to:
                end, way = d, 1
                break
            if L[d] < L[k]:
                k = d
            if L[d] < floor:
                end, way = d, -1
                break
        if end < 0 and t + FLIFE < n - 1:
            end = t + FLIFE
        x = end if end >= 0 else n - 1
        segs = [[b, L[b], t, to], [t, to, k, L[k]]]
        if x > k:
            segs.append([k, L[k], x, to if way == 1 else C[x]])
        out.append({"name": NAME[6], "c": t + FWAIT, "end": end, "way": way, "want": WAY[6], "to": to,
                    "segs": segs, "thin": [[t, to, x, to]], "main": -1, "at": t})
    return out


def current(H, L, C):
    """지금 볼 모양 1개 | None. 마지막 BARS 봉만 보고, 봉 번호는 그 안에서 센다.
    진행 중이거나 완성된 지 KEEP 봉 안인 것 중 (거의 완성 → 최근에 확인 → 완성됨) 순서로 고른다."""
    H, L, C = H[-BARS:], L[-BARS:], C[-BARS:]
    n = len(C)
    if n < 61 or min(L) <= 0:
        return None
    best = key = None
    for p in _double(H, L, C) + _tops(H, L, C) + _lines(H, L, C) + _flags(H, L, C):
        done = p["end"] >= 0
        if done and (n - 1 - p["end"] > KEEP or p["way"] == 0 or p["want"] * p["way"] < 0):
            continue
        p["done"] = done
        p["near"] = (not done) and p["want"] >= 0 and C[-1] >= p["to"] * NEAR
        k = (p["near"], p["c"], done)
        if key is None or k > key:
            best, key = p, k
    return best


def _r(v):
    return float(f"{v:.6g}")


def near_shape(H, L, C):
    """거의 완성된 모양만 → {name, to, line, segs, thin} | None. line 은 모양 시작 12봉 앞부터의 종가, 봉 번호는 line 기준."""
    try:
        same = len(H) == len(L) == len(C)
        H, L, C = ([float(v) for v in X[-BARS:]] for X in (H, L, C))
    except (TypeError, ValueError):
        return None
    if not same or not all(math.isfinite(v) for X in (H, L, C) for v in X):
        return None
    p = current(H, L, C)
    if p is None or not p["near"]:
        return None
    s = max(0, min(g[0] for g in p["segs"] + p["thin"]) - 12)

    def cut(gs):
        return [[g[0] - s, _r(g[1]), g[2] - s, _r(g[3])] for g in gs]
    return {"name": p["name"], "to": _r(p["to"]), "line": [_r(v) for v in C[s:]], "segs": cut(p["segs"]), "thin": cut(p["thin"])}
