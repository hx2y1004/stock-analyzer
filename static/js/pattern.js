/* 차트 '패턴' 버튼 (sa-v289, 일봉 전용 · 서버 요청 없음): 쌍바닥 · 쌍봉 · 쐐기 · 삼각형 · 박스 · 깃발.
 * 계산은 서버의 screening/chart_shapes.py 와 식 · 상수 · 고르는 순서가 똑같다. 한쪽을 고치면 다른 쪽도 같이 고칠 것
 * (tests/test_chart_shapes_sa289.py 가 두 결과를 맞춰 본다). 매수 · 매도 뜻이 없도록 흰색 · 회색만 쓴다. */
(function () {
  const BARS = 250;
  const W = 5, GAP_MIN = 10, GAP_MAX = 65, WAIT = 40, KEEP = 20, TOL = 0.03, DEEP = 0.10, NEAR = 0.97;
  const V = 3, SPAN_MIN = 25, SPAN_MAX = 90, LIFE = 20, TOUCH = 5, HIGH = 0.08, FLAT = 0.20, FIT = 0.15, NARROW = 0.70;
  const POLE = 0.15, PDAY = 10, FWAIT = 5, FLIFE = 20, BACK = 0.5;
  const NAME = ['상승 쐐기', '하락 쐐기', '상승 삼각형', '하락 삼각형', '대칭 삼각형', '박스', '깃발'];
  const WAY = [-1, 1, 1, -1, 0, 0, 1];
  const COLOR = '#f3f6fb', THIN = 'rgba(243,246,251,.5)';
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
  function tops(H, L, C) {
    const inv = (X) => X.map((v) => 1 / v), out = double(inv(L), inv(H), inv(C));
    out.forEach((p) => {
      p.name = '쌍봉'; p.to = 1 / p.to; p.way = -p.way; p.want = -1;
      p.segs.concat(p.thin).forEach((g) => { g[1] = 1 / g[1]; g[3] = 1 / g[3]; });
    });
    return out;
  }
  const find = (H, L, C) => double(H, L, C).concat(tops(H, L, C));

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

  function lines(H, L, C) {
    const n = C.length, out = [], hs = pivots(H.map((v) => -v), V), ls = pivots(L, V);
    const pts = [...new Set(hs.concat(ls))].sort((x, y) => x - y);
    pts.forEach((e, j) => {
      const c = e + V;
      if (c + LIFE + KEEP < n - 1) return;
      for (let i = 0; i < j; i++) {                                 // 긴 것부터
        const s0 = pts[i];
        if (e - s0 > SPAN_MAX) continue;
        if (e - s0 < SPAN_MIN) break;
        const has = (p) => s0 <= p && p <= e, ph = hs.filter(has), pl = ls.filter(has), r = shape(ph, pl, H, L, C, e);
        if (!r) continue;
        const [k, s, u, w] = r;
        let end = -1, way = 0;
        for (let d = e + 1; d < Math.min(c + LIFE + 1, n); d++) {
          const hi = u[0] + u[1] * (d - s), lo = w[0] + w[1] * (d - s);
          if (hi <= lo) { end = d - 1; break; }                     // 두 선이 만남 = 기간 만료
          if (C[d] > hi || C[d] < lo) { end = d; way = C[d] > hi ? 1 : -1; break; }
        }
        if (end < 0 && c + LIFE < n - 1) end = c + LIFE;
        const x = end >= 0 ? end : n - 1, main = (way || WAY[k]) < 0 ? 1 : 0, f = main ? w : u, a = main ? pl[0] : ph[0];
        out.push({ name: NAME[k], c, end, way, want: WAY[k], to: f[0] + f[1] * (x - s),
          segs: [[ph[0], u], [pl[0], w]].map(([i0, g]) => [i0, g[0] + g[1] * (i0 - s), x, g[0] + g[1] * (x - s)]), thin: [], main,
          at: (main ? f[1] > 0 : f[1] < 0) ? a : Math.floor((a + x) / 2) });      // 기울어 내려가는 선은 시작점에 (이름이 선과 겹치지 않게)
        break;
      }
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

  // 지금 볼 모양 1개 | null. 마지막 BARS 봉만 보고, 봉 번호는 그 안에서 센다
  function current(H, L, C) {
    H = H.slice(-BARS); L = L.slice(-BARS); C = C.slice(-BARS);
    const n = C.length;
    if (n < 61 || least(L, 0, n) <= 0) return null;
    const all = find(H, L, C).concat(lines(H, L, C), flags(H, L, C)).filter((p) => {
      p.done = p.end >= 0;
      p.near = !p.done && p.want >= 0 && C[n - 1] >= p.to * NEAR;
      return !p.done || (n - 1 - p.end <= KEEP && p.way !== 0 && p.want * p.way >= 0);
    });
    return all.sort((x, y) => y.near - x.near || y.c - x.c || y.done - x.done)[0] || null;
  }

  // 모양 선 · 이름을 그린다. n: 이 앞까지의 봉만 본다 (장중인 오늘 봉 제외)
  function draw(chart, LWC, data, n = data.dates.length) {
    const ix = [];
    for (let i = 0; i < n; i++) if (data.high[i] != null && data.low[i] != null && data.close[i] != null) ix.push(i);
    const at = ix.slice(-BARS), p = current(at.map((i) => data.high[i]), at.map((i) => data.low[i]), at.map((i) => data.close[i]));
    if (!p) return null;
    const base = { priceLineVisible: false, crosshairMarkerVisible: false };
    const add = (g, named, opt) => {
      const pts = [[g[0], g[1]], [g[2], g[3]]];
      if (named && p.at > g[0] && p.at < g[2]) pts.splice(1, 0, [p.at, g[1] + (g[3] - g[1]) * (p.at - g[0]) / (g[2] - g[0])]);
      const s = chart.addLineSeries(Object.assign({}, base, opt));
      s.setData(pts.map(([i, value]) => ({ time: data.dates[at[i]], value })));
      if (named) s.setMarkers([{ time: data.dates[at[p.at]], position: p.main === 1 || p.want < 0 ? 'belowBar' : 'aboveBar', shape: 'circle', color: COLOR, size: 0, text: p.name }]);
    };
    p.thin.forEach((g) => add(g, true, { color: THIN, lineWidth: 1, lineStyle: LWC.LineStyle.Dashed, lastValueVisible: !p.done }));
    p.segs.forEach((g, i) => add(g, p.main === i, { color: COLOR, lineWidth: 2,
      lineStyle: p.done ? LWC.LineStyle.Solid : LWC.LineStyle.Dotted, lastValueVisible: !p.done && p.main === i }));
    return p;
  }

  window.ChartPattern = { find, lines, flags, current, draw };
})();
