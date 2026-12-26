"""차트 모양: 쌍바닥 · 쌍봉 · 삼중바닥 · 삼중천장 · 헤드앤숄더 · 역헤드앤숄더 · 컵앤핸들 · 쐐기 · 삼각형 · 박스 · 깃발 · 하락 깃발. 순수 계산 — 네트워크 · DB 없음.

화면의 static/js/pattern.js 와 식 · 상수 · 고르는 순서가 똑같다. 한쪽을 고치면 다른 쪽도 같이 고칠 것
(tests/test_chart_shapes_sa289.py 가 400개 일봉으로 두 결과를 맞춰 본다).
발굴 '차트 모양' 목록과 종목 상세 차트 표시에만 쓴다 — 점수 · 순위 · 알림 · AI 봇 · 추세 탭에는 쓰지 않는다.

후보 1개 = {name, c 모양이 확인된 봉, end 끝난 봉(-1 = 진행 중), way 끝난 방향(1 위 · -1 아래 · 0 기간 만료),
           want 교과서가 말하는 완성 방향(1 위 · -1 아래 · 0 양쪽), to 완성선 가격, segs · thin [[봉, 값, 봉, 값]], main 완성선인 segs 번호(-1 = thin), at 이름을 적을 봉}
"""
import math

VER = 4      # 모양 찾는 기준을 고치면 1 올린다 → 저장된 목록을 새 기준으로 다시 채운다
BARS = 250
# 쌍바닥 · 쌍봉
W, GAP_MIN, GAP_MAX, WAIT, KEEP = 5, 10, 65, 40, 20
TOL, DEEP, NEAR = 0.03, 0.10, 0.97
# 쐐기 · 삼각형 · 박스 (비율은 모양이 시작할 때의 위아래 폭 기준)
V, SPAN_MIN, SPAN_MAX, LIFE, TOUCH = 3, 25, 90, 20, 5
HIGH, FLAT, FIT, NARROW = 0.08, 0.20, 0.15, 0.70
# 큰 점만 잇기 (위 방법으로 없을 때): 큰 점 앞뒤 봉 수 · 이을 두 점 사이 · 선 밖으로 나가도 되는 정도 · 닿은 점이 걸친 길이 · 안 닿아도 되는 점 수 · 마지막으로 닿은 때 · 위아래를 번갈아 닿은 횟수
BIG, FAR, OVER, WIDE, LOOSE, LAST1, LAST2, SWING = 5, 10, 0.05, 0.60, 1, 15, 30, 5
# 삼중바닥 · 삼중천장
G3_MIN, G3_MAX, TOL3, DEEP3, EVEN3 = 10, 50, 0.04, 0.07, 0.6
# 헤드앤숄더 · 역헤드앤숄더 (비율은 목선에서 머리까지의 깊이 기준)
ARM_MIN, ARM_MAX, ARM_RATE, SH_MIN, SH_MAX, SH_GAP, NECK = 8, 45, 2, 0.20, 0.65, 0.15, 0.20
# 컵앤핸들
CUP_MIN, CUP_MAX, CUP_LOW, CUP_HIGH, RIM, ROUND, RISE, HLIFE = 30, 130, 0.12, 0.45, 0.05, 0.5, 0.20, 25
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


def _double(H, L, C, old=False):
    """쌍바닥. 쌍봉은 1/L · 1/H · 1/C 를 넣어 같은 식으로 찾는다. old = 지난 것도 모두 (검증용)."""
    n, out = len(C), []
    piv = _pivots(L, W)
    for j, b in enumerate(piv):
        if not old and b + WAIT + KEEP < n - 1:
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


def _left(H, L, a, back, line):
    """왼쪽 다리: a 에서 거꾸로 가며 완성선 높이에 닿는 봉 | None (그 전에 a 보다 낮아지면 없음)."""
    for d in range(a - 1, max(a - back, 0) - 1, -1):
        if L[d] < L[a]:
            return None
        if H[d] >= line(d):
            return d
    return None


def _top(X, a, b):
    """X[a..b) 의 최댓값 봉 (같으면 앞의 것)."""
    m = a
    for d in range(a + 1, b):
        if X[d] > X[m]:
            m = d
    return m


def _triple(H, L, C, old=False):
    """삼중바닥: 비슷한 높이의 바닥 세 개. 삼중천장은 뒤집어 찾는다."""
    n, out, piv = len(C), [], _pivots(L, W)
    for j, b in enumerate(piv):
        if not old and b + WAIT + KEEP < n - 1:
            continue
        got = None
        for i in range(j - 1, -1, -1):                      # 가운데 바닥 (가까운 것부터)
            m = piv[i]
            if b - m < G3_MIN:
                continue
            if b - m > G3_MAX or got:
                break
            for a in reversed(piv[:i]):
                if m - a < G3_MIN:
                    continue
                if m - a > G3_MAX:
                    break
                lo, hi = min(L[a], L[m], L[b]), max(L[a], L[m], L[b])
                if hi / lo - 1 > TOL3 or min(L[a:b + 1]) < lo:
                    continue
                p, q = _top(H, a + 1, m), _top(H, m + 1, b)
                to, less = max(H[p], H[q]), min(H[p], H[q])
                if less / hi - 1 < DEEP3 or less - hi < EVEN3 * (to - hi):
                    continue
                if min(L[max(a - 40, 0):a] or [0]) < L[a] or max(H[max(a - 60, 0):a] or [0]) < to:
                    continue
                got = (a, p, m, q, lo, to)
                break
        if not got:
            continue
        a, p, m, q, lo, to = got
        end, way = -1, 0
        for d in range(b + 1, min(b + WAIT + 1, n)):
            if C[d] > to or C[d] < lo:
                end, way = d, 1 if C[d] > to else -1
                break
        if end < 0 and b + WAIT < n - 1:
            end = b + WAIT
        e = end if end >= 0 else n - 1
        segs = [[a, L[a], p, H[p]], [p, H[p], m, L[m]], [m, L[m], q, H[q]], [q, H[q], b, L[b]], [b, L[b], e, to if way == 1 else C[e]]]
        s = _left(H, L, a, G3_MAX, lambda d: to)
        if s is not None:
            segs.insert(0, [s, to, a, L[a]])
        out.append({"name": "삼중바닥", "c": b + W, "end": end, "way": way, "want": 1, "to": to, "segs": segs,
                    "thin": [[a if s is None else s, to, e, to]], "main": -1, "at": m})
    return out


def _heads(H, L, C, old=False):
    """역헤드앤숄더: 가운데 바닥(머리)이 양옆 바닥(어깨)보다 깊다. 완성선 = 두 봉우리를 이은 목선(기울 수 있음). 헤드앤숄더는 뒤집어 찾는다."""
    n, out, piv = len(C), [], _pivots(L, W)
    for j, b in enumerate(piv):
        if not old and b + WAIT + KEEP < n - 1:
            continue
        got = None
        for i in range(j - 1, -1, -1):                      # 머리 (가까운 것부터)
            h = piv[i]
            if b - h > ARM_MAX or got:
                break
            if b - h < ARM_MIN or L[h] >= L[b] or min(L[h:b + 1]) < L[h]:
                continue
            for a in reversed(piv[:i]):
                if h - a > ARM_MAX or min(L[a:h + 1]) < L[h]:
                    break
                if h - a < ARM_MIN or max(h - a, b - h) > ARM_RATE * min(h - a, b - h):
                    continue
                p, q = _top(H, a + 1, h), _top(H, h + 1, b)
                k = (H[q] - H[p]) / (q - p)
                deep = H[p] + k * (h - p) - L[h]
                if deep < DEEP * L[h] or abs(H[q] - H[p]) > NECK * deep or abs(L[a] - L[b]) > SH_GAP * deep:
                    continue
                if not (SH_MIN * deep <= min(L[a], L[b]) - L[h] and max(L[a], L[b]) - L[h] <= SH_MAX * deep):
                    continue
                if min(L[a:p + 1]) < L[a] or min(L[q:b + 1]) < L[b] or any(C[d] > H[p] + k * (d - p) for d in range(a, b + 1)):
                    continue
                if min(L[max(a - 40, 0):a] or [0]) < L[h] or max(H[max(a - 60, 0):a] or [0]) < H[p] + k * (a - p):
                    continue
                got = (a, p, h, q, k)
                break
        if not got:
            continue
        a, p, h, q, k = got

        def line(d):
            return H[p] + k * (d - p)
        lo, end, way = min(L[a], L[b]), -1, 0
        for d in range(b + 1, min(b + WAIT + 1, n)):
            if C[d] > line(d) or C[d] < lo:
                end, way = d, 1 if C[d] > line(d) else -1
                break
        if end < 0 and b + WAIT < n - 1:
            end = b + WAIT
        e = end if end >= 0 else n - 1
        segs = [[a, L[a], p, H[p]], [p, H[p], h, L[h]], [h, L[h], q, H[q]], [q, H[q], b, L[b]], [b, L[b], e, line(e) if way == 1 else C[e]]]
        s = _left(H, L, a, ARM_MAX, line)
        if s is not None:
            segs.insert(0, [s, line(s), a, L[a]])
        s = a if s is None else s
        out.append({"name": "역헤드앤숄더", "c": b + W, "end": end, "way": way, "want": 1, "to": line(e), "segs": segs,
                    "thin": [[s, line(s), e, line(e)]], "main": -1, "at": h})
    return out


def _cups(H, L, C, old=False):
    """컵앤핸들: 오른 뒤 둥글게 내려갔다 제자리로 돌아와(컵) 짧게 쉬는(손잡이) 모양. 완성선 = 오른쪽 테두리."""
    n, out, piv = len(C), [], _pivots([-v for v in H], W)
    for j, r in enumerate(piv):
        if not old and r + HLIFE + KEEP < n - 1:
            continue
        for a in reversed(piv[:j]):
            if r - a < CUP_MIN:
                continue
            if r - a > CUP_MAX:
                break
            to, rim, b = H[r], min(H[a], H[r]), a
            for d in range(a, r + 1):
                if L[d] < L[b]:
                    b = d
            deep = rim - L[b]
            if max(H[a], H[r]) / rim - 1 > RIM or max(H[a + 1:r]) > rim or not CUP_LOW <= deep / rim <= CUP_HIGH:
                continue
            if not 0.2 <= (b - a) / (r - a) <= 0.8 or sum(1 for d in range(a, r + 1) if C[d] <= L[b] + 0.4 * deep) < ROUND * (r - a + 1):
                continue
            if H[a] / min(L[max(a - 60, 0):a] or [H[a]]) - 1 < RISE:
                continue
            floor, end, way, k = to - BACK * deep, -1, 0, r + 1
            for d in range(r + 1, min(r + HLIFE + 1, n)):
                if C[d] > to:
                    end, way = d, 1
                    break
                if L[d] < L[k]:
                    k = d
                if L[d] < floor:
                    end, way = d, -1
                    break
            if end < 0 and r + HLIFE < n - 1:
                end = r + HLIFE
            if 0 <= end < r + W and way < 0:                 # 손잡이가 생기기 전에 깊이 빠짐
                break
            e = end if end >= 0 else n - 1
            segs = []
            for u, v, y in ((a, b, H[a]), (b, r, to)):       # 둥근 바닥: 한쪽을 네 토막으로
                for i in range(4):
                    x0, x1 = u + (v - u) * i // 4, u + (v - u) * (i + 1) // 4
                    f0, f1 = ((x - b) / ((u if u != b else v) - b) for x in (x0, x1))
                    segs.append([x0, L[b] + (y - L[b]) * f0 * f0, x1, L[b] + (y - L[b]) * f1 * f1])
            segs.append([r, to, k, L[k]])
            if e > k:
                segs.append([k, L[k], e, to if way == 1 else C[e]])
            out.append({"name": "컵앤핸들", "c": r + W, "end": end, "way": way, "want": 1, "to": to, "segs": segs,
                        "thin": [[a, to, e, to]], "main": -1, "at": b})
            break
    return out


FLIP = {"쌍바닥": "쌍봉", "삼중바닥": "삼중천장", "역헤드앤숄더": "헤드앤숄더", "깃발": "하락 깃발"}


def _flip(find, H, L, C, *a):
    """쌍봉 · 삼중천장 · 헤드앤숄더 · 하락 깃발: 뒤집은 값으로 찾은 모양을 원래 값으로 되돌린다."""
    out = find([1 / v for v in L], [1 / v for v in H], [1 / v for v in C], *a)
    for p in out:
        p["name"], p["to"], p["way"], p["want"] = FLIP[p["name"]], 1 / p["to"], -p["way"], -1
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


def _big(ps, X, up, e):
    """점 ps 가운데 앞뒤 BIG 봉에서 가장 높은(up = 1) · 낮은(-1) 큰 점만. 마지막 점 e 가 확인된 봉까지만 본다."""
    out = []
    for p in ps:
        near = X[max(p - BIG, 0):min(p + BIG, e + V) + 1]
        if p <= e and (X[p] >= max(near) if up > 0 else X[p] <= min(near)):
            out.append(p)
    return out


def _touch(ps, X, up, wide):
    """바깥으로 벗어난 점이 없는 선(두 점을 이음) 가운데 닿은 점이 가장 많은 것(같으면 긴 것, 그다음 앞의 것) → 닿은 점들 | None."""
    best, much, long = None, 0, 0
    for i, p in enumerate(ps):
        for q in ps[i + 1:]:
            if q - p < FAR:
                continue
            k, hit = (X[q] - X[p]) / (q - p), []
            for d in ps:
                off = (X[d] - (X[p] + k * (d - p))) * up
                if off > OVER * wide:
                    hit = []
                    break
                if off >= -FIT * wide:
                    hit.append(d)
            if len(hit) > much or (hit and len(hit) == much and q - p > long):
                best, much, long = hit, len(hit), q - p
    return best


def _outer(hs, ls, H, L, e):
    """큰 고점 hs · 저점 ls 에서 바깥 선에 닿은 점만 → (고점들, 저점들) | None. 안쪽의 얕은 고점 · 저점은 버린다."""
    if len(hs) < 2 or len(ls) < 2:
        return None
    wide = max(H[p] for p in hs) - min(L[p] for p in ls)
    a, b = _touch(hs, H, 1, wide), _touch(ls, L, -1, wide)
    if not a or not b or len(hs) + len(ls) - len(a) - len(b) > LOOSE:
        return None
    span = max(a[-1], b[-1]) - min(a[0], b[0])
    if span < SPAN_MIN or min(a[-1] - a[0], b[-1] - b[0]) < WIDE * span:
        return None
    if max(a[-1], b[-1]) < e - LAST1 or min(a[-1], b[-1]) < e - LAST2:
        return None
    turn, side = 0, 0
    for d in sorted(set(a + b)):                           # 위 선과 아래 선을 번갈아 닿은 횟수
        now = 1 if d in a else -1
        if now != side:
            turn, side = turn + 1, now
    return (a, b) if turn >= SWING else None


def _lines(H, L, C, old=False):
    """쐐기 · 삼각형 · 박스. 마지막 점마다 모든 점으로 먼저 찾고, 없으면 큰 점만 이어 본다."""
    n, out = len(C), []
    hs, ls = _pivots([-v for v in H], V), _pivots(L, V)
    pts = sorted(set(hs + ls))
    for j, e in enumerate(pts):
        c = e + V
        if not old and c + LIFE + KEEP < n - 1:
            continue
        r = None
        for big in (False, True):
            xh, xl = (_big(hs, H, 1, e), _big(ls, L, -1, e)) if big else (hs, ls)
            for s0 in pts[:j]:                             # 긴 것부터
                if e - s0 > SPAN_MAX:
                    continue
                if e - s0 < SPAN_MIN:
                    break
                ph, pl = [p for p in xh if s0 <= p <= e], [p for p in xl if s0 <= p <= e]
                if big:
                    ph, pl = _outer(ph, pl, H, L, e) or ([], [])
                r = _shape(ph, pl, H, L, C, e)
                if r:
                    break
            if r:
                break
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
        t = way or WAY[k]
        if not t:                                      # 양쪽 다 되는 모양: 지금 더 가까운 선
            t = -1 if C[-1] * C[-1] < (u[0] + u[1] * (x - s)) * (w[0] + w[1] * (x - s)) else 1
        main = 1 if t < 0 else 0
        f, a = (w, pl[0]) if main else (u, ph[0])
        out.append({"name": NAME[k], "c": c, "end": end, "way": way, "want": WAY[k], "to": f[0] + f[1] * (x - s),
                    "segs": [[i, g[0] + g[1] * (i - s), x, g[0] + g[1] * (x - s)] for i, g in ((ph[0], u), (pl[0], w))], "thin": [], "main": main,
                    "at": a if (f[1] > 0 if main else f[1] < 0) else (a + x) // 2})      # 기울어 내려가는 선은 시작점에 (이름이 선과 겹치지 않게)
    return out


def _flags(H, L, C, old=False):
    """깃발: 짧은 기간의 큰 상승 뒤 절반 안쪽의 쉬어 가기. 완성선 = 깃대 끝. 하락 깃발은 뒤집어 찾는다."""
    n, out = len(C), []
    for t in range(PDAY, n - FWAIT):
        if not old and t + FLIFE + KEEP < n - 1:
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


def shapes(H, L, C):
    """지금 볼 모양 목록 (앞의 것부터 보여 준다). 마지막 BARS 봉만 보고, 봉 번호는 그 안에서 센다.
    진행 중이거나 완성된 지 KEEP 봉 안인 것을 (거의 완성 → 최근에 확인 → 완성됨) 순서로, 같은 이름은 하나만.
    side: 어느 쪽으로 보는 모양인가 (1 위 · -1 아래 · 0 양쪽) — 화살표. near: 완성선까지 3% 안."""
    H, L, C = H[-BARS:], L[-BARS:], C[-BARS:]
    n = len(C)
    if n < 61 or min(L) <= 0:
        return []
    out = []
    for f in (_heads, _triple, _cups, _double, _lines, _flags):
        out += f(H, L, C)
        if f not in (_cups, _lines):
            out += _flip(f, H, L, C)
    ok = []
    for p in out:
        done = p["end"] >= 0
        if done and (n - 1 - p["end"] > KEEP or p["way"] == 0 or p["want"] * p["way"] < 0):
            continue
        go = p["want"] or p["way"] or (-1 if p["main"] == 1 else 1)      # 완성선이 있는 쪽
        p["done"], p["side"], p["go"] = done, p["way"] if done else p["want"], go
        p["near"] = not done and (C[-1] >= p["to"] * NEAR if go > 0 else C[-1] * NEAR <= p["to"])
        ok.append(p)
    ok.sort(key=lambda p: (-p["near"], -p["c"], -p["done"]))             # 같으면 위에 적은 순서
    seen, keep = set(), []
    for p in ok:
        two = {"쌍바닥": ("삼중바닥", "역헤드앤숄더"), "쌍봉": ("삼중천장", "헤드앤숄더")}.get(p["name"], ())
        if p["name"] in seen or any(q["name"] in two and q["c"] == p["c"] for q in ok):      # 더 큰 모양의 일부인 쌍바닥 · 쌍봉은 빼기
            continue
        seen.add(p["name"])
        keep.append(p)
    return keep


def _r(v):
    return float(f"{v:.6g}")


def near_shape(H, L, C):
    """거의 완성된 모양만 → {name, side, go, to, line, segs, thin} | None. line 은 모양 시작 12봉 앞부터의 종가, 봉 번호는 line 기준.
    go: 완성선이 있는 쪽 (1 위 · -1 아래) — 목록의 '위 ↑ · 아래 ↓' 고르기."""
    try:
        same = len(H) == len(L) == len(C)
        H, L, C = ([float(v) for v in X[-BARS:]] for X in (H, L, C))
    except (TypeError, ValueError):
        return None
    if not same or not all(math.isfinite(v) for X in (H, L, C) for v in X):
        return None
    p = next(iter(shapes(H, L, C)), None)
    if p is None or not p["near"]:
        return None
    s = max(0, min(g[0] for g in p["segs"] + p["thin"]) - 12)

    def cut(gs):
        return [[g[0] - s, _r(g[1]), g[2] - s, _r(g[3])] for g in gs]
    return {"name": p["name"], "side": p["side"], "go": p["go"], "to": _r(p["to"]), "line": [_r(v) for v in C[s:]], "segs": cut(p["segs"]), "thin": cut(p["thin"])}
