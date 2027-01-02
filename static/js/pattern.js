/* 차트 '패턴' 버튼 (일봉 전용 · 서버 요청 없음): 쌍바닥 · 쌍봉 · 삼중바닥 · 삼중천장 · 헤드앤숄더 · 역헤드앤숄더 · 컵앤핸들 · 쐐기 · 삼각형 · 박스 · 깃발 · 하락 깃발.
 * 이름 옆 화살표 = 교과서가 말하는 방향(완성된 뒤에는 넘은 쪽). 모양이 둘 이상이면 이름을 누를 때마다 다음 것.
 * 계산은 서버의 screening/chart_shapes.py 와 식 · 상수 · 고르는 순서가 똑같다. 한쪽을 고치면 다른 쪽도 같이 고칠 것
 * (tests/test_chart_shapes_sa289.py 가 두 결과를 맞춰 본다). 매수 · 매도 뜻이 없도록 흰색 · 회색만 쓴다. */
(function () {
  const BARS = 250;
  const W = 5, GAP_MIN = 10, GAP_MAX = 65, WAIT = 40, KEEP = 20, TOL = 0.03, DEEP = 0.10, NEAR = 0.97;
  const V = 3, SPAN_MIN = 25, SPAN_MAX = 90, LIFE = 20, TOUCH = 5, HIGH = 0.08, FLAT = 0.20, FIT = 0.15, NARROW = 0.70;
  const BIG = 5, FAR = 10, OVER = 0.05, WIDE = 0.60, LOOSE = 1, LAST1 = 15, LAST2 = 30, SWING = 5;
  const G3_MIN = 10, G3_MAX = 50, TOL3 = 0.04, DEEP3 = 0.07, EVEN3 = 0.6;
  const ARM_MIN = 8, ARM_MAX = 45, ARM_RATE = 2, SH_MIN = 0.20, SH_MAX = 0.65, SH_GAP = 0.15, NECK = 0.20;
  const CUP_MIN = 30, CUP_MAX = 130, CUP_LOW = 0.12, CUP_HIGH = 0.45, RIM = 0.05, ROUND = 0.5, RISE = 0.20, HLIFE = 25;
  const POLE = 0.15, PDAY = 10, FWAIT = 5, FLIFE = 20, BACK = 0.5;
  const NAME = ['상승 쐐기', '하락 쐐기', '상승 삼각형', '하락 삼각형', '대칭 삼각형', '박스', '깃발'];
  const WAY = [-1, 1, 1, -1, 0, 0, 1];
  const COLORS = { dark: ['#f3f6fb', 'rgba(243,246,251,.5)'], light: ['#191f28', 'rgba(25,31,40,.5)'] };      // [모양 선 · 이름, 보조 점선]
  const least = (X, a, b) => { let v = X[a]; for (let i = a + 1; i < b; i++) if (X[i] < v) v = X[i]; return v; };   // X[a..b) 최솟값

  function pivots(L, w) {
    const out = [];
    for (let d = w; d < L.length - w; d++) {
      if (L[d] <= least(L, d - w, d + w + 1) && !(out.length && d - out[out.length - 1] <= w)) out.push(d);
    }
    return out;
  }

  // 쌍바닥. 쌍봉은 1/L · 1/H · 1/C 를 넣어 같은 식으로 찾는다
  function double(H, L, C) {
    const n = C.length, out = [], piv = pivots(L, W);
    piv.forEach((b, j) => {
      if (b + WAIT + KEEP < n - 1) return;
      for (let i = j - 1; i >= 0; i--) {
        const a = piv[i];
        if (b - a < GAP_MIN) continue;
        if (b - a > GAP_MAX) break;
        const lo = Math.min(L[a], L[b]), hi = Math.max(L[a], L[b]);
        if (hi / lo - 1 > TOL || least(L, a, b + 1) < lo) continue;
        let m = a + 1;
        for (let d = a + 1; d < b; d++) if (H[d] > H[m]) m = d;
        const to = H[m];
        if (to / hi - 1 < DEEP) continue;
        if (least(L, Math.max(a - 40, 0), a) < L[a] || Math.max(...H.slice(Math.max(a - 60, 0), a)) < to) continue;      // 앞서 충분히 내려온 끝의 바닥만
        let end = -1, way = 0;
        for (let d = b + 1; d < Math.min(b + WAIT + 1, n); d++) {
          if (C[d] > to || C[d] < lo) { end = d; way = C[d] > to ? 1 : -1; break; }
        }
        if (end < 0 && b + WAIT < n - 1) end = b + WAIT;
        const e = end >= 0 ? end : n - 1;
        const segs = [[a, L[a], m, to], [m, to, b, L[b]], [b, L[b], e, way === 1 ? to : C[e]]];
        let s = a;
        for (let d = a - 1; d >= Math.max(a - GAP_MAX, 0); d--) {        // 왼쪽 다리: 완성선 높이에서 첫 바닥까지
          if (L[d] < L[a]) break;
          if (H[d] >= to) { s = d; segs.unshift([d, to, a, L[a]]); break; }
        }
        out.push({ name: '쌍바닥', c: b + W, end, way, want: 1, to, segs, thin: [[s, to, e, to]], main: -1, at: m });
        break;
      }
    });
    return out;
  }
  // 왼쪽 다리: a 에서 거꾸로 가며 완성선 높이에 닿는 봉 (그 전에 a 보다 낮아지면 -1)
  function left(H, L, a, back, line) {
    for (let d = a - 1; d >= Math.max(a - back, 0); d--) {
      if (L[d] < L[a]) return -1;
      if (H[d] >= line(d)) return d;
    }
    return -1;
  }
  const peak = (X, a, b) => { let m = a; for (let d = a + 1; d < b; d++) if (X[d] > X[m]) m = d; return m; };      // X[a..b) 최댓값 봉
  // 앞서 완성선 위에서 충분히 내려온 끝인가 (앞 40봉에 low 보다 낮은 적이 없고, 앞 60봉 안에 완성선까지 올라간 적)
  const fell = (H, L, a, low, to) => a > 0 && least(L, Math.max(a - 40, 0), a) >= low && Math.max(...H.slice(Math.max(a - 60, 0), a)) >= to;

  // 삼중바닥. 삼중천장은 뒤집어 찾는다
  function triple(H, L, C) {
    const n = C.length, out = [], piv = pivots(L, W);
    piv.forEach((b, j) => {
      if (b + WAIT + KEEP < n - 1) return;
      let got = null;
      for (let i = j - 1; i >= 0 && !got; i--) {                     // 가운데 바닥 (가까운 것부터)
        const m = piv[i];
        if (b - m < G3_MIN) continue;
        if (b - m > G3_MAX) break;
        for (let x = i - 1; x >= 0; x--) {
          const a = piv[x];
          if (m - a < G3_MIN) continue;
          if (m - a > G3_MAX) break;
          const lo = Math.min(L[a], L[m], L[b]), hi = Math.max(L[a], L[m], L[b]);
          if (hi / lo - 1 > TOL3 || least(L, a, b + 1) < lo) continue;
          const p = peak(H, a + 1, m), q = peak(H, m + 1, b), to = Math.max(H[p], H[q]), less = Math.min(H[p], H[q]);
          if (less / hi - 1 < DEEP3 || less - hi < EVEN3 * (to - hi) || !fell(H, L, a, L[a], to)) continue;
          got = [a, p, m, q, lo, to];
          break;
        }
      }
      if (!got) return;
      const [a, p, m, q, lo, to] = got;
      let end = -1, way = 0;
      for (let d = b + 1; d < Math.min(b + WAIT + 1, n); d++) if (C[d] > to || C[d] < lo) { end = d; way = C[d] > to ? 1 : -1; break; }
      if (end < 0 && b + WAIT < n - 1) end = b + WAIT;
      const e = end >= 0 ? end : n - 1, s = left(H, L, a, G3_MAX, () => to);
      const segs = [[a, L[a], p, H[p]], [p, H[p], m, L[m]], [m, L[m], q, H[q]], [q, H[q], b, L[b]], [b, L[b], e, way === 1 ? to : C[e]]];
      if (s >= 0) segs.unshift([s, to, a, L[a]]);
      out.push({ name: '삼중바닥', c: b + W, end, way, want: 1, to, segs, thin: [[s < 0 ? a : s, to, e, to]], main: -1, at: m });
    });
    return out;
  }

  // 역헤드앤숄더: 가운데 바닥(머리)이 양옆(어깨)보다 깊다. 완성선 = 두 봉우리를 이은 목선. 헤드앤숄더는 뒤집어 찾는다
  function heads(H, L, C) {
    const n = C.length, out = [], piv = pivots(L, W);
    piv.forEach((b, j) => {
      if (b + WAIT + KEEP < n - 1) return;
      let got = null;
      for (let i = j - 1; i >= 0 && !got; i--) {                     // 머리 (가까운 것부터)
        const h = piv[i];
        if (b - h > ARM_MAX) break;
        if (b - h < ARM_MIN || L[h] >= L[b] || least(L, h, b + 1) < L[h]) continue;
        for (let x = i - 1; x >= 0; x--) {
          const a = piv[x];
          if (h - a > ARM_MAX || least(L, a, h + 1) < L[h]) break;
          if (h - a < ARM_MIN || Math.max(h - a, b - h) > ARM_RATE * Math.min(h - a, b - h)) continue;
          const p = peak(H, a + 1, h), q = peak(H, h + 1, b), k = (H[q] - H[p]) / (q - p), deep = H[p] + k * (h - p) - L[h];
          if (deep < DEEP * L[h] || Math.abs(H[q] - H[p]) > NECK * deep || Math.abs(L[a] - L[b]) > SH_GAP * deep) continue;
          if (!(SH_MIN * deep <= Math.min(L[a], L[b]) - L[h] && Math.max(L[a], L[b]) - L[h] <= SH_MAX * deep)) continue;
          if (least(L, a, p + 1) < L[a] || least(L, q, b + 1) < L[b]) continue;
          let over = false;
          for (let d = a; d <= b; d++) if (C[d] > H[p] + k * (d - p)) { over = true; break; }
          if (over || !fell(H, L, a, L[h], H[p] + k * (a - p))) continue;
          got = [a, p, h, q, k];
          break;
        }
      }
      if (!got) return;
      const [a, p, h, q, k] = got, line = (d) => H[p] + k * (d - p), lo = Math.min(L[a], L[b]);
      let end = -1, way = 0;
      for (let d = b + 1; d < Math.min(b + WAIT + 1, n); d++) if (C[d] > line(d) || C[d] < lo) { end = d; way = C[d] > line(d) ? 1 : -1; break; }
      if (end < 0 && b + WAIT < n - 1) end = b + WAIT;
      const e = end >= 0 ? end : n - 1, l = left(H, L, a, ARM_MAX, line), s = l < 0 ? a : l;
      const segs = [[a, L[a], p, H[p]], [p, H[p], h, L[h]], [h, L[h], q, H[q]], [q, H[q], b, L[b]], [b, L[b], e, way === 1 ? line(e) : C[e]]];
      if (l >= 0) segs.unshift([s, line(s), a, L[a]]);
      out.push({ name: '역헤드앤숄더', c: b + W, end, way, want: 1, to: line(e), segs, thin: [[s, line(s), e, line(e)]], main: -1, at: h });
    });
    return out;
  }

  // 컵앤핸들: 오른 뒤 둥글게 내려갔다 제자리로 돌아와(컵) 짧게 쉬는(손잡이) 모양. 완성선 = 오른쪽 테두리
  function cups(H, L, C) {
    const n = C.length, out = [], piv = pivots(H.map((v) => -v), W);
    piv.forEach((r, j) => {
      if (r + HLIFE + KEEP < n - 1) return;
      for (let i = j - 1; i >= 0; i--) {
        const a = piv[i];
        if (r - a < CUP_MIN) continue;
        if (r - a > CUP_MAX) break;
        const to = H[r], rim = Math.min(H[a], H[r]);
        let b = a, low = 0;
        for (let d = a; d <= r; d++) if (L[d] < L[b]) b = d;
        const deep = rim - L[b];
        if (Math.max(H[a], H[r]) / rim - 1 > RIM || H[peak(H, a + 1, r)] > rim || deep / rim < CUP_LOW || deep / rim > CUP_HIGH) continue;
        for (let d = a; d <= r; d++) if (C[d] <= L[b] + 0.4 * deep) low++;
        if ((b - a) / (r - a) < 0.2 || (b - a) / (r - a) > 0.8 || low < ROUND * (r - a + 1)) continue;
        if (a === 0 || H[a] / least(L, Math.max(a - 60, 0), a) - 1 < RISE) continue;
        const floor = to - BACK * deep;
        let end = -1, way = 0, k = r + 1;
        for (let d = r + 1; d < Math.min(r + HLIFE + 1, n); d++) {
          if (C[d] > to) { end = d; way = 1; break; }
          if (L[d] < L[k]) k = d;
          if (L[d] < floor) { end = d; way = -1; break; }
        }
        if (end < 0 && r + HLIFE < n - 1) end = r + HLIFE;
        if (end >= 0 && end < r + W && way < 0) break;               // 손잡이가 생기기 전에 깊이 빠짐
        const e = end >= 0 ? end : n - 1, segs = [];
        [[a, b, H[a]], [b, r, to]].forEach(([u, v, y]) => {          // 둥근 바닥: 한쪽을 네 토막으로
          const z = (u !== b ? u : v) - b, at = (x) => L[b] + (y - L[b]) * ((x - b) / z) * ((x - b) / z);
          for (let g = 0; g < 4; g++) { const x0 = u + Math.floor((v - u) * g / 4), x1 = u + Math.floor((v - u) * (g + 1) / 4); segs.push([x0, at(x0), x1, at(x1)]); }
        });
        segs.push([r, to, k, L[k]]);
        if (e > k) segs.push([k, L[k], e, way === 1 ? to : C[e]]);
        out.push({ name: '컵앤핸들', c: r + W, end, way, want: 1, to, segs, thin: [[a, to, e, to]], main: -1, at: b });
        break;
      }
    });
    return out;
  }

  // 쌍봉 · 삼중천장 · 헤드앤숄더 · 하락 깃발: 뒤집은 값으로 찾은 모양을 원래 값으로 되돌린다
  const FLIP = { '쌍바닥': '쌍봉', '삼중바닥': '삼중천장', '역헤드앤숄더': '헤드앤숄더', '깃발': '하락 깃발' };
  function flip(find, H, L, C) {
    const inv = (X) => X.map((v) => 1 / v), out = find(inv(L), inv(H), inv(C));
    out.forEach((p) => {
      p.name = FLIP[p.name]; p.to = 1 / p.to; p.way = -p.way; p.want = -1;
      p.segs.concat(p.thin).forEach((g) => { g[1] = 1 / g[1]; g[3] = 1 / g[3]; });
    });
    return out;
  }

  // 최소제곱 직선 → [s 봉에서의 값, 봉당 기울기]
  function fit(ps, X, s) {
    const n = ps.length;
    let mx = 0, my = 0, a = 0, b = 0;
    ps.forEach((p) => { mx += p - s; my += X[p]; });
    mx /= n; my /= n;
    ps.forEach((p) => { a += (p - s - mx) * (X[p] - my); b += (p - s - mx) * (p - s - mx); });
    const k = a / b;
    return [my - k * mx, k];
  }

  function shape(hs, ls, H, L, C, c) {
    if (hs.length < 2 || ls.length < 2 || hs.length + ls.length < TOUCH) return null;
    const s = Math.max(hs[0], ls[0]), u = fit(hs, H, s), w = fit(ls, L, s);
    const span = c - s, h0 = u[0] - w[0], h1 = h0 + (u[1] - w[1]) * span;
    if (w[0] <= 0 || h1 <= 0 || h0 / w[0] < HIGH) return null;
    const gap = FIT * h0;
    const off = (ps, X, f) => ps.some((p) => Math.abs(X[p] - (f[0] + f[1] * (p - s))) > gap);
    if (off(hs, H, u) || off(ls, L, w)) return null;
    for (let d = Math.min(hs[0], ls[0]); d <= c; d++) {
      if ((d >= hs[0] && C[d] > u[0] + u[1] * (d - s) + gap) || (d >= ls[0] && C[d] < w[0] + w[1] * (d - s) - gap)) return null;
    }
    const du = u[1] * span / h0, dw = w[1] * span / h0;            // 위 · 아래 선이 움직인 정도
    const fu = Math.abs(du) <= FLAT, fw = Math.abs(dw) <= FLAT;
    let k;
    if (h1 > NARROW * h0) k = fu && fw ? 5 : -1;
    else if (fu) k = fw ? 4 : 2;
    else if (fw) k = 3;
    else if (du > 0) k = 0;
    else k = dw < 0 ? 1 : 4;
    return k < 0 ? null : [k, s, u, w];
  }

  // 앞뒤 BIG 봉에서 가장 높은(up = 1) · 낮은(-1) 큰 점만. 마지막 점 e 가 확인된 봉까지만 본다
  const big = (ps, X, up, e) => ps.filter((p) => {
    if (p > e) return false;
    const near = X.slice(Math.max(p - BIG, 0), Math.min(p + BIG, e + V) + 1);
    return up > 0 ? X[p] >= Math.max(...near) : X[p] <= Math.min(...near);
  });
  // 바깥으로 벗어난 점이 없는 선(두 점을 이음) 가운데 닿은 점이 가장 많은 것(같으면 긴 것, 그다음 앞의 것) → 닿은 점들
  function touch(ps, X, up, wide) {
    let best = null, much = 0, long = 0;
    ps.forEach((p, i) => {
      for (let j = i + 1; j < ps.length; j++) {
        const q = ps[j];
        if (q - p < FAR) continue;
        const k = (X[q] - X[p]) / (q - p);
        let hit = [];
        for (const d of ps) {
          const off = (X[d] - (X[p] + k * (d - p))) * up;
          if (off > OVER * wide) { hit = []; break; }
          if (off >= -FIT * wide) hit.push(d);
        }
        if (hit.length > much || (hit.length && hit.length === much && q - p > long)) { best = hit; much = hit.length; long = q - p; }
      }
    });
    return best;
  }
  // 큰 고점 hs · 저점 ls 에서 바깥 선에 닿은 점만 → [고점들, 저점들]. 안쪽의 얕은 고점 · 저점은 버린다
  function outer(hs, ls, H, L, e) {
    if (hs.length < 2 || ls.length < 2) return null;
    const wide = Math.max(...hs.map((p) => H[p])) - Math.min(...ls.map((p) => L[p])), a = touch(hs, H, 1, wide), b = touch(ls, L, -1, wide);
    if (!a || !b || hs.length + ls.length - a.length - b.length > LOOSE) return null;
    const a1 = a[a.length - 1], b1 = b[b.length - 1], span = Math.max(a1, b1) - Math.min(a[0], b[0]);
    if (span < SPAN_MIN || Math.min(a1 - a[0], b1 - b[0]) < WIDE * span) return null;
    if (Math.max(a1, b1) < e - LAST1 || Math.min(a1, b1) < e - LAST2) return null;
    let turn = 0, side = 0;
    [...new Set(a.concat(b))].sort((x, y) => x - y).forEach((d) => {      // 위 선과 아래 선을 번갈아 닿은 횟수
      const now = a.includes(d) ? 1 : -1;
      if (now !== side) { turn++; side = now; }
    });
    return turn >= SWING ? [a, b] : null;
  }

  // 쐐기 · 삼각형 · 박스. 마지막 점마다 모든 점으로 먼저 찾고, 없으면 큰 점만 이어 본다
  function lines(H, L, C) {
    const n = C.length, out = [], hs = pivots(H.map((v) => -v), V), ls = pivots(L, V);
    const pts = [...new Set(hs.concat(ls))].sort((x, y) => x - y);
    pts.forEach((e, j) => {
      const c = e + V;
      if (c + LIFE + KEEP < n - 1) return;
      let r = null, ph, pl;
      for (const only of [false, true]) {
        const xh = only ? big(hs, H, 1, e) : hs, xl = only ? big(ls, L, -1, e) : ls;
        for (let i = 0; i < j && !r; i++) {                         // 긴 것부터
          const s0 = pts[i];
          if (e - s0 > SPAN_MAX) continue;
          if (e - s0 < SPAN_MIN) break;
          const has = (p) => s0 <= p && p <= e;
          ph = xh.filter(has); pl = xl.filter(has);
          if (only) [ph, pl] = outer(ph, pl, H, L, e) || [[], []];
          r = shape(ph, pl, H, L, C, e);
        }
        if (r) break;
      }
      if (!r) return;
      const [k, s, u, w] = r;
      let end = -1, way = 0;
      for (let d = e + 1; d < Math.min(c + LIFE + 1, n); d++) {
        const hi = u[0] + u[1] * (d - s), lo = w[0] + w[1] * (d - s);
        if (hi <= lo) { end = d - 1; break; }                     // 두 선이 만남 = 기간 만료
        if (C[d] > hi || C[d] < lo) { end = d; way = C[d] > hi ? 1 : -1; break; }
      }
      if (end < 0 && c + LIFE < n - 1) end = c + LIFE;
      const x = end >= 0 ? end : n - 1;
      let t = way || WAY[k];
      if (!t) t = C[n - 1] * C[n - 1] < (u[0] + u[1] * (x - s)) * (w[0] + w[1] * (x - s)) ? -1 : 1;      // 양쪽 다 되는 모양: 지금 더 가까운 선
      const main = t < 0 ? 1 : 0, f = main ? w : u, a = main ? pl[0] : ph[0];
      out.push({ name: NAME[k], c, end, way, want: WAY[k], to: f[0] + f[1] * (x - s),
        segs: [[ph[0], u], [pl[0], w]].map(([i0, g]) => [i0, g[0] + g[1] * (i0 - s), x, g[0] + g[1] * (x - s)]), thin: [], main,
        at: (main ? f[1] > 0 : f[1] < 0) ? a : Math.floor((a + x) / 2) });      // 기울어 내려가는 선은 시작점에 (이름이 선과 겹치지 않게)
    });
    return out;
  }

  function flags(H, L, C) {
    const n = C.length, out = [];
    for (let t = PDAY; t < n - FWAIT; t++) {
      if (t + FLIFE + KEEP < n - 1) continue;
      const to = H[t];
      let top = true;
      for (let d = t - PDAY; d <= t + FWAIT; d++) if (H[d] > to) { top = false; break; }
      if (!top) continue;
      let b = t - PDAY;
      for (let d = t - PDAY; d < t; d++) if (L[d] <= L[b]) b = d;
      if (to / L[b] - 1 < POLE) continue;
      const floor = to - BACK * (to - L[b]);
      let end = -1, way = 0, k = t + 1;
      for (let d = t + 1; d < Math.min(t + FLIFE + 1, n); d++) {
        if (C[d] > to) { end = d; way = 1; break; }
        if (L[d] < L[k]) k = d;
        if (L[d] < floor) { end = d; way = -1; break; }
      }
      if (end < 0 && t + FLIFE < n - 1) end = t + FLIFE;
      const x = end >= 0 ? end : n - 1, segs = [[b, L[b], t, to], [t, to, k, L[k]]];
      if (x > k) segs.push([k, L[k], x, way === 1 ? to : C[x]]);
      out.push({ name: NAME[6], c: t + FWAIT, end, way, want: WAY[6], to, segs, thin: [[t, to, x, to]], main: -1, at: t });
    }
    return out;
  }

  // 지금 볼 모양 목록 (앞의 것부터 보여 준다). 마지막 BARS 봉만 보고, 봉 번호는 그 안에서 센다
  // side: 화살표 방향 (1 위 · -1 아래 · 0 양쪽) · go: 완성선이 있는 쪽 · near: 완성선까지 3% 안
  const PART = { '쌍바닥': ['삼중바닥', '역헤드앤숄더'], '쌍봉': ['삼중천장', '헤드앤숄더'] };
  function shapes(H, L, C) {
    H = H.slice(-BARS); L = L.slice(-BARS); C = C.slice(-BARS);
    const n = C.length, x = [H, L, C];
    if (n < 61 || least(L, 0, n) <= 0) return [];
    const all = heads(...x).concat(flip(heads, ...x), triple(...x), flip(triple, ...x), cups(...x), double(...x), flip(double, ...x), lines(...x), flags(...x), flip(flags, ...x));
    const ok = all.filter((p) => {
      p.done = p.end >= 0;
      if (p.done && (n - 1 - p.end > KEEP || p.way === 0 || p.want * p.way < 0)) return false;
      p.go = p.want || p.way || (p.main === 1 ? -1 : 1);
      p.side = p.done ? p.way : p.want;
      p.near = !p.done && (p.go > 0 ? C[n - 1] >= p.to * NEAR : C[n - 1] * NEAR <= p.to);
      return true;
    }).sort((a, b) => b.near - a.near || b.c - a.c || b.done - a.done);       // 같으면 위에 적은 순서
    const seen = new Set();
    return ok.filter((p) => {                                         // 같은 이름은 하나만, 더 큰 모양의 일부인 쌍바닥 · 쌍봉은 빼기
      if (seen.has(p.name) || ok.some((q) => (PART[p.name] || []).includes(q.name) && q.c === p.c)) return false;
      seen.add(p.name);
      return true;
    });
  }
  const current = (H, L, C) => shapes(H, L, C)[0] || null;
  const arrow = (side) => (side > 0 ? '↑' : side < 0 ? '↓' : '↕');

  // 모양 선 · 이름을 그린다. n: 이 앞까지의 봉만 본다 (장중인 오늘 봉 제외)
  let chosen = '', owner = '';                                        // 눌러서 고른 모양 이름 (차트를 다시 그려도 그대로, 다른 종목이면 처음부터)
  function draw(chart, LWC, data, n = data.dates.length) {
    const ix = [];
    for (let i = 0; i < n; i++) if (data.high[i] != null && data.low[i] != null && data.close[i] != null) ix.push(i);
    const at = ix.slice(-BARS), all = shapes(at.map((i) => data.high[i]), at.map((i) => data.low[i]), at.map((i) => data.close[i]));
    const [COLOR, THIN] = COLORS[((document.documentElement || {}).dataset || {}).colorMode] || COLORS.dark;
    const who = (window._lastStock || {}).ticker || '';
    if (who !== owner) { owner = who; chosen = ''; }
    if (!all.length) return null;
    const base = { priceLineVisible: false, crosshairMarkerVisible: false };
    const scale = chart.timeScale(), day = (i) => data.dates[at[i]];
    let k = Math.max(all.findIndex((p) => p.name === chosen), 0), made = [], tag = null;
    // 이름표 선은 하나를 계속 쓴다: 마우스가 올라간 선을 지우면 차트 라이브러리가 오류를 내고 십자선까지 멈춘다
    const label = chart.addLineSeries({ ...base, lineVisible: false, lastValueVisible: false });
    // 이름: 보이지 않는 선 하나에 붙여, 잘리지 않게 화면 안쪽 봉으로 옮긴다 (scale.width() 는 날짜 축을 숨기면 0 — RSI · MACD 를 켠 화면)
    function place() {
      const w = chart.paneSize().width, x = (i) => scale.timeToCoordinate(day(i));
      let i = tag.at;
      while (i > 0 && x(i) != null && x(i) + tag.half > w) i--;
      while (i < at.length - 1 && x(i) != null && x(i) - tag.half < 0 && x(i + 1) + tag.half <= w) i++;
      if (i === tag.i) return;
      tag.i = i;
      tag.s.setData([{ time: day(i), value: tag.value }]);
      tag.s.setMarkers([{ time: day(i), position: tag.under ? 'belowBar' : 'aboveBar', shape: 'circle', color: COLOR, size: 0, text: tag.text }]);
    }
    function paint() {
      const p = all[k], text = `${p.name} ${arrow(p.side)}${all.length > 1 ? `  ${k + 1}/${all.length} ›` : ''}`;
      const add = (pts, opt) => {
        const s = chart.addLineSeries(Object.assign({}, base, opt));
        s.setData(pts.map(([i, value]) => ({ time: day(i), value })));
        made.push(s);
      };
      const ends = (g) => [[g[0], g[1]], [g[2], g[3]]];
      p.thin.forEach((g) => add(ends(g), { color: THIN, lineWidth: 1, lineStyle: LWC.LineStyle.Dashed, lastValueVisible: !p.done }));
      p.segs.forEach((g, i) => add(ends(g), { color: COLOR, lineWidth: 2,
        lineStyle: p.done ? LWC.LineStyle.Solid : LWC.LineStyle.Dotted, lastValueVisible: !p.done && p.main === i }));
      const g = p.main < 0 ? p.thin[0] : p.segs[p.main];
      tag = { s: label, at: p.at, i: -1, text, under: p.main === 1 || p.want < 0,
        value: g[1] + (g[3] - g[1]) * (p.at - g[0]) / ((g[2] - g[0]) || 1), half: [...text].reduce((a, c) => a + (c > '\u1100' ? 12 : 6.5), 0) / 2 + 2 };
      place();
    }
    paint();
    scale.subscribeVisibleLogicalRangeChange(place);
    if (all.length > 1) {
      const onTag = (q) => {                                          // 이름 글자 위인가 (손가락으로 누르기 좋게 위아래 44px)
        const x = q && scale.timeToCoordinate(day(tag.i)), y = q && tag.s.priceToCoordinate(tag.value);
        return !!q && x != null && y != null && Math.abs(q.x - x) <= tag.half + 6 && (tag.under ? q.y >= y - 8 && q.y <= y + 36 : q.y <= y + 8 && q.y >= y - 36);
      };
      const next = (e) => {
        if (!onTag(e.point)) return;
        made.forEach((s) => chart.removeSeries(s));
        made = [];
        k = (k + 1) % all.length;
        chosen = all[k].name;
        paint();
      };
      chart.subscribeClick(next);
      chart.subscribeDblClick(next);                                  // 0.5초 안에 다시 누르면 click 대신 dblClick 만 온다
      const skin = chart.chartElement().firstElementChild;            // 바깥 칸의 커서는 라이브러리가 지운다
      chart.subscribeCrosshairMove((e) => { skin.style.cursor = onTag(e.point) ? 'pointer' : ''; });
    }
    return all[k];
  }

  window.ChartPattern = { shapes, current, arrow, draw };
})();
