"""sa-v294 볼린저 밴드 띠 · sa-v295 이동평균선 색과 굵기 (네트워크 없음): chart.js 를 가짜 LightweightCharts 위에서 node 로 실행해 선 · 채움을 확인.

실행:  python -m pytest tests/test_chart_bb_band_sa294.py -q
"""
import json
import os
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_chart_live_sa273 import STUB, _read  # noqa: E402

RUN = r"""
// 선 옵션 · 붙인 채움을 모으고, 그리기는 봉 번호 = x · 가격 = y 인 가짜 화면에 기록
const lines = [], prims = [], make0 = LightweightCharts.createChart;
LightweightCharts.createChart = (...a) => {
  const c = make0(...a), cs = c.addCandlestickSeries, ts = c.timeScale(); ts.logicalToCoordinate = (i) => i;
  c.addCandlestickSeries = () => Object.assign(cs(), { priceToCoordinate: (v) => v, attachPrimitive(p) { if (p.attached) { p.attached({ chart: c, series: this }); prims.push(p); } } });
  c.addLineSeries = (o) => { const s = mkSeries('line'); lines.push([o, s]); return s; };
  return c;
};
const paint = (p) => { const polys = []; let pts; const ctx = { beginPath() { pts = []; }, moveTo(x, y) { pts.push([x, y]); }, lineTo(x, y) { pts.push([x, y]); }, closePath() {}, fill() { polys.push([ctx.fillStyle, pts]); } };
  p.paneViews()[0].renderer().draw({ useBitmapCoordinateSpace: (f) => f({ context: ctx, horizontalPixelRatio: 1, verticalPixelRatio: 1 }) }); return polys; };
const n = 8, dates = Array.from({ length: n }, (_, i) => `2026-12-0${i + 1}`), f = (g) => dates.map((_, i) => g(i));
const data = { dates, open: f(() => 100), high: f(() => 110), low: f(() => 90), close: f(() => 105), volume: f(() => 1), ma5: [], ma20: [], ma60: [], ma120: [],
  bb_upper: f((i) => (i < 2 ? null : 120 + i)), bb_mid: f((i) => (i < 2 ? null : 100)), bb_lower: f((i) => (i < 2 ? null : 80 - i)),
  senkou_a: f((i) => (i === 3 ? null : i < 6 ? 60 : 40)), senkou_b: f((i) => (i === 3 ? null : 50)), tenkan: [], kijun: [], rsi: [], macd: [], macd_signal: [], macd_hist: [] };
window._lastStock = { ticker: '005930.KS', currency: 'KRW' };
const run = (ind) => { lines.length = prims.length = 0; Object.assign(SAChart.state.ind, { ma: false, bb: false, ichimoku: false }, ind); renderCharts(data);
  return { lines: lines.map(([o, s]) => [o.color, o.lineStyle || 0, s.data.filter((d) => d.value != null).length, o.lineWidth]), z: prims.map((p) => p.paneViews()[0].zOrder()), polys: prims.map(paint) }; };
console.log(JSON.stringify({ off: run({}), bb: run({ bb: true }), ma: run({ ma: true }), cloud: run({ ichimoku: true }), both: run({ bb: true, ichimoku: true }) }));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node 없음")
def test_band_is_filled():
    p = subprocess.run(["node", "-"], input=STUB + _read("static", "js", "chart.js") + RUN, capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert p.returncode == 0, p.stderr[-1500:]
    r = json.loads(p.stdout)
    n0 = len(r["off"]["lines"])                       # RSI · MACD 선 (버튼과 관계없음)
    assert not r["off"]["polys"]
    # 위 · 중심 · 아래 실선 3개, 위아래는 같은 색
    bb = r["bb"]["lines"][:3]
    assert len(r["bb"]["lines"]) == n0 + 3 and bb[0] == bb[2] and bb[1][0] != bb[0][0]
    assert all(style == 0 and count == 6 for _, style, count, _ in bb)
    # 사이는 캔들 뒤에서 도형 하나로 (봉마다 나누면 세로줄이 비침), 값이 없는 앞 2봉은 비움
    assert r["bb"]["z"] == ["bottom"]
    (color, pts), = r["bb"]["polys"][0]
    assert color.startswith("rgba(") and pts == [[i, 120 + i] for i in range(2, 8)] + [[i, 80 - i] for i in range(7, 1, -1)]
    # 이동평균선: 긴 기간일수록 굵고 먼저 그림(짧은 선이 위), 색은 서로 다름
    ma = r["ma"]["lines"][:4]
    assert [w for *_, w in ma] == [2, 2, 1.5, 1.5] and len({c for c, *_ in ma}) == 4 and "[['ma120'" in _read("static", "js", "chart.js")
    # 일목 구름: 빈 봉에서 끊기고, 두 선이 뒤집히면 색이 바뀜 (바뀌는 봉은 양쪽이 같이 씀)
    cloud = r["cloud"]["polys"][0]
    assert [(c, [x for x, _ in q][:len(q) // 2]) for c, q in cloud] == [
        ("rgba(63,185,80,0.14)", [0, 1, 2]), ("rgba(63,185,80,0.14)", [4, 5, 6]), ("rgba(248,81,73,0.14)", [6, 7])]
    assert r["both"]["polys"] == [cloud, r["bb"]["polys"][0]]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
