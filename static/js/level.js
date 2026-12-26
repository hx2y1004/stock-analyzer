/* 차트 '지지·저항' 버튼 (sa-v289, 일봉 전용 · 서버 요청 없음): 최근 1년 고점 · 저점이 여러 번 모인 가격대.
 * 현재가 위 가까운 2개 = 1 · 2차 저항, 아래 2개 = 1 · 2차 지지. 매수 · 매도 뜻이 없도록 회색만 쓴다.
 * 마지막으로 확인된 고점 · 저점이 바뀔 때만 다시 묶으므로 선이 날마다 흔들리지 않는다. */
(function () {
  const BARS = 400, W = 5, YEAR = 250, NATR = 20, BAND = 0.5, TOUCH = 3, APART = 2;
  const ONE = '#b8c4d6', TWO = '#7f8ca0', EDGE = '#161b22';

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

  // → { up: [1차 저항, 2차 저항], down: [1차 지지, 2차 지지] } (없으면 짧은 배열)
  function current(H, L, C) {
    const pts = pivots(H, 1).concat(pivots(L, -1));
    if (!pts.length) return { up: [], down: [] };
    const t = Math.max(...pts.map((p) => p[0])) + W, from = Math.max(1, t - NATR + 1);
    let atr = 0;
    for (let i = from; i <= t; i++) atr += Math.max(H[i], C[i - 1]) - Math.min(L[i], C[i - 1]);
    atr /= t - from + 1;
    const px = C[C.length - 1], lv = atr > 0 ? cluster(pts.filter((p) => p[0] > t - YEAR), atr) : [];
    return { up: lv.filter((v) => v > px).sort((x, y) => x - y).slice(0, 2), down: lv.filter((v) => v <= px).sort((x, y) => y - x).slice(0, 2) };
  }

  // 차트 왼쪽 끝 선 위에 적는 이름 (오른쪽의 최근 봉을 가리지 않게)
  class Label {
    constructor(text, price, color) {
      const view = { zOrder: () => 'top', renderer: () => ({ draw: (target) => {
        const at = this.series && this.series.priceToCoordinate(price);
        if (at == null) return;
        target.useMediaCoordinateSpace(({ context: ctx }) => {
          ctx.font = "600 11px -apple-system, 'Segoe UI', sans-serif";
          ctx.textBaseline = 'bottom';
          ctx.lineJoin = 'round';
          ctx.lineWidth = 3;
          ctx.strokeStyle = EDGE;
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
    [['저항', lv.up], ['지지', lv.down]].forEach(([name, vs]) => vs.forEach((v, i) => {
      const color = i ? TWO : ONE;
      const s = chart.addLineSeries(Object.assign({ color, lineWidth: 1, lineStyle: i ? LWC.LineStyle.Dashed : LWC.LineStyle.Solid,
        priceLineVisible: false, lastValueVisible: true, crosshairMarkerVisible: false },
        i ? { autoscaleInfoProvider: () => null } : {}));                                    // 먼 2차 선이 봉을 납작하게 누르지 않게
      const ends = [data.dates[0], data.dates[data.dates.length - 1]];                       // 양 끝 두 점 — 옛날 구간을 볼 때는 가격 범위에 안 들어간다
      s.setData(ends.map((time) => ({ time, value: v })));
      s.attachPrimitive(new Label(`${i + 1}차 ${name}`, v, color));
    }));
    return lv;
  }

  window.ChartLevel = { current, draw };
})();
