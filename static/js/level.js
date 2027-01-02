/* 차트 '지지·저항' 버튼 (sa-v289, 일봉 전용 · 서버 요청 없음): 최근 1년 고점 · 저점이 여러 번 모인 가격대 + 최근 60봉의 아직 안 깨진 고점 · 저점.
 * 가까운 것부터 1 · 2차 저항(위), 1 · 2차 지지(아래). 매수 · 매도 뜻이 없도록 회색만 쓴다.
 * 종가가 선에서 0.5 ATR 넘게 벗어나 마감해야 저항 · 지지 이름이 바뀐다. 여러 번 모인 가격대는 고점 · 저점이 새로 확인될 때만 다시 묶는다. */
(function () {
  const BARS = 400, W = 5, YEAR = 250, NATR = 20, BAND = 0.5, TOUCH = 3, APART = 2, RECENT = 60, GAP = 1;
  const COLOR = { dark: ['#b8c4d6', '#7f8ca0', '#161b22'], light: ['#475569', '#7b8794', '#ffffff'] };      // [1차 선, 2차 선, 글자 테두리(차트 배경색)]
  const colors = () => COLOR[((document.documentElement || {}).dataset || {}).colorMode] || COLOR.dark;

  // 앞뒤 5일 중 가장 높은(sg 1) · 낮은(sg -1) 봉 → [[봉, 가격]]. 5봉 안에 붙어 있으면 앞의 것만
  function pivots(X, sg) {
    const out = [];
    for (let d = W; d < X.length - W; d++) {
      let ok = !(out.length && d - out[out.length - 1][0] <= W);
      for (let i = d - W; ok && i <= d + W; i++) if ((X[i] - X[d]) * sg > 0) ok = false;
      if (ok) out.push([d, X[d]]);
    }
    return out;
  }

  // 위아래 0.5 ATR 안에 가장 많이 모인 가격대부터 (같으면 최근 것). 이미 정한 선과 2 ATR 넘게 떨어진 것만
  function cluster(pts, atr) {
    const out = [];
    let rest = pts.slice().sort((x, y) => y[0] - x[0]);              // 최근 → 과거
    while (rest.length >= TOUCH) {
      let best = [];
      rest.forEach((p) => { const g = rest.filter((q) => Math.abs(q[1] - p[1]) <= BAND * atr); if (g.length > best.length) best = g; });
      if (best.length < TOUCH) break;
      const v = best.reduce((a, q) => a + q[1], 0) / best.length;
      if (out.every((x) => Math.abs(x - v) >= APART * atr)) out.push(v);
      rest = rest.filter((q) => !best.includes(q));
    }
    return out;
  }

  // 최근 60봉의 고점(sg 1) · 저점(sg -1) 가운데 그 뒤 더 높은(낮은) 점이 없고 종가가 band 넘게 넘어선 적도 없는 것. 종가에서 가까운 것부터
  function recent(X, C, pts, sg, band) {
    const out = [];
    let top = null;
    for (let i = pts.length - 1; i >= 0 && pts[i][0] >= X.length - RECENT; i--) {
      const [d, v] = pts[i];
      if (top !== null && (v - top) * sg <= 0) continue;
      top = v;
      if (C.every((c, k) => k <= d || (c - v) * sg < band)) out.push(v);
    }
    return out;
  }

  // → { up: [1차 저항, 2차 저항], down: [1차 지지, 2차 지지] } (없으면 짧은 배열)
  function current(H, L, C) {
    const hi = pivots(H, 1), lo = pivots(L, -1), pts = hi.concat(lo);
    if (!pts.length) return { up: [], down: [] };
    const t = Math.max(...pts.map((p) => p[0])) + W, from = Math.max(1, t - NATR + 1);
    let atr = 0;
    for (let i = from; i <= t; i++) atr += Math.max(H[i], C[i - 1]) - Math.min(L[i], C[i - 1]);
    atr /= t - from + 1;
    if (!(atr > 0)) return { up: [], down: [] };
    const px = C[C.length - 1], band = BAND * atr, lv = cluster(pts.filter((p) => p[0] > t - YEAR), atr);
    const near = (v) => Math.abs(px - v) < band;                         // 종가가 선에 걸쳐 있음
    // 걸친 선의 이름: 마지막으로 band 넘게 벗어나 마감한 쪽이 아래였으면 저항(1), 위였으면 지지(-1)
    const side = (v) => { let i = C.length - 1; while (i >= 0 && Math.abs(C[i] - v) < band) i--; return (i < 0 ? px : C[i]) < v ? 1 : -1; };
    const out = lv.filter((v) => !near(v)).map((v) => [v, v > px ? 1 : -1]);
    const add = (v, s) => { if (out.every((o) => Math.abs(o[0] - v) >= GAP * atr)) out.push([v, s]); };
    recent(H, C, hi, 1, band).forEach((v) => add(v, 1));
    recent(L, C, lo, -1, band).forEach((v) => add(v, -1));
    lv.filter(near).sort((x, y) => x - y).forEach((v) => add(v, side(v)));
    const pick = (s) => out.filter((o) => o[1] === s).map((o) => o[0]).sort((x, y) => (x - y) * s).slice(0, 2);
    return { up: pick(1), down: pick(-1) };
  }

  // 차트 왼쪽 끝 선 위에 적는 이름 (오른쪽의 최근 봉을 가리지 않게)
  class Label {
    constructor(text, price, color, edge) {
      const view = { zOrder: () => 'top', renderer: () => ({ draw: (target) => {
        const at = this.series && this.series.priceToCoordinate(price);
        if (at == null) return;
        target.useMediaCoordinateSpace(({ context: ctx }) => {
          ctx.font = "600 11px -apple-system, 'Segoe UI', sans-serif";
          ctx.textBaseline = 'bottom';
          ctx.lineJoin = 'round';
          ctx.lineWidth = 3;
          ctx.strokeStyle = edge;
          ctx.strokeText(text, 6, at - 2);
          ctx.fillStyle = color;
          ctx.fillText(text, 6, at - 2);
        });
      } }) };
      this._views = [view];
    }
    attached(p) { this.series = p.series; }
    detached() { this.series = null; }
    updateAllViews() {}
    paneViews() { return this._views; }
  }

  // n: 이 앞까지의 봉만 본다 (장중인 오늘 봉 제외)
  function draw(chart, LWC, data, n = data.dates.length) {
    const ix = [];
    for (let i = 0; i < n; i++) if (data.high[i] != null && data.low[i] != null && data.close[i] != null) ix.push(i);
    const at = ix.slice(-BARS);
    if (!at.length) return null;
    const lv = current(at.map((i) => data.high[i]), at.map((i) => data.low[i]), at.map((i) => data.close[i]));
    const [one, two, edge] = colors();
    [['저항', lv.up], ['지지', lv.down]].forEach(([name, vs]) => vs.forEach((v, i) => {
      const color = i ? two : one;
      const s = chart.addLineSeries(Object.assign({ color, lineWidth: 1, lineStyle: i ? LWC.LineStyle.Dashed : LWC.LineStyle.Solid,
        priceLineVisible: false, lastValueVisible: true, crosshairMarkerVisible: false },
        i ? { autoscaleInfoProvider: () => null } : {}));                                    // 먼 2차 선이 봉을 납작하게 누르지 않게
      const ends = [data.dates[0], data.dates[data.dates.length - 1]];                       // 양 끝 두 점 — 옛날 구간을 볼 때는 가격 범위에 안 들어간다
      s.setData(ends.map((time) => ({ time, value: v })));
      s.attachPrimitive(new Label(`${i + 1}차 ${name}`, v, color, edge));
    }));
    return lv;
  }

  window.ChartLevel = { current, draw };
})();
