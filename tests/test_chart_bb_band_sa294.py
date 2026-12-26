"""sa-v294 볼린저 밴드 띠 · sa-v295 이동평균선 색과 굵기 · sa-v296 일목 구름 · sa-v297 격자 (네트워크 없음): chart.js 를 가짜 LightweightCharts 위에서 node 로 실행해 선 · 채움을 확인.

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
const paint = (p, key = 'fill') => { const polys = []; let pts; const ctx = { stroke() { if (key === 'stroke') polys.push([ctx.strokeStyle, pts]); }, beginPath() { pts = []; }, moveTo(x, y) { pts.push([x, y]); }, lineTo(x, y) { pts.push([x, y]); }, closePath() {}, fill() { if (key === 'fill') polys.push([ctx.fillStyle, pts]); } };
  p.paneViews()[0].renderer().draw({ useBitmapCoordinateSpace: (f) => f({ context: ctx, horizontalPixelRatio: 1, verticalPixelRatio: 1 }) }); return polys; };
const n = 8, dates = Array.from({ length: n }, (_, i) => `2026-12-0${i + 1}`), f = (g) => dates.map((_, i) => g(i));
const data = { dates, open: f(() => 100), high: f(() => 110), low: f(() => 90), close: f(() => 105), volume: f(() => 1), ma5: [], ma20: [], ma60: [], ma120: [],
  bb_upper: f((i) => (i < 2 ? null : 120 + i)), bb_mid: f((i) => (i < 2 ? null : 100)), bb_lower: f((i) => (i < 2 ? null : 80 - i)),
  senkou_a: f((i) => (i === 3 ? null : i < 6 ? 60 : 40)), senkou_b: f((i) => (i === 3 ? null : 50)), tenkan: [], kijun: [], rsi: [], macd: [], macd_signal: [], macd_hist: [] };
window._lastStock = { ticker: '005930.KS', currency: 'KRW' };
const grids = []; { const mk = LightweightCharts.createChart; LightweightCharts.createChart = (el, o) => { grids.push([o.grid.vertLines.color, o.grid.horzLines.color]); return mk(el, o); }; }
const run = (ind) => { lines.length = prims.length = 0; Object.assign(SAChart.state.ind, { ma: false, bb: false, ichimoku: false }, ind); renderCharts(data);
  return { lines: lines.map(([o, s]) => [o.color, o.lineStyle || 0, s.data.filter((d) => d.value != null).length, o.lineWidth]), z: prims.map((p) => p.paneViews()[0].zOrder()), polys: prims.map((p) => paint(p)) }; };
const ts = () => SAChart.state.main.chart.timeScale(), toggle = (k) => { SAChart.state.ind[k] = !SAChart.state.ind[k]; SAChart.render(); };
// 앞으로 26칸: 일봉은 날짜 있음, 분봉은 값만
const ahead = () => ({ dates: Array.from({ length: 26 }, (_, i) => `2027-01-${String(i + 1).padStart(2, '0')}`), a: Array(26).fill(70), b: Array(26).fill(30) });
const next = () => {
  const o = {}, base = { ...data }; Object.assign(data, { ahead: ahead(), _cloud: null });
  const r = run({ ichimoku: true }), P = prims[0], S = SAChart.state;
  o.polys = r.polys[0].map(([c, q]) => [c, q[0][0], q[q.length / 2 - 1][0]]); o.edges = paint(P, 'stroke').map(([c, q]) => [c, q.length, q[q.length - 1]]);
  o.scale = [P.autoscaleInfo(5, 40).priceRange, P.autoscaleInfo(40, 50), P.autoscaleInfo(0, 1).priceRange];
  o.colors = r.lines.slice(0, 3).map((l) => l[0]); o.chikou = lines[2][1].data.map((x) => x.value ?? null);
  o.blank = lines.filter(([, s]) => s.data.length === 26 && s.data.every((x) => x.value === undefined && x.time)).length; o.charts = S.charts.length;
  o.pad = [S.pad, ts().getVisibleLogicalRange().to]; toggle('ichimoku'); o.off = [S.pad, ts().getVisibleLogicalRange().to];
  ts().setVisibleLogicalRange({ from: 0, to: 3 }); toggle('ichimoku'); o.past = ts().getVisibleLogicalRange();
  ts().setVisibleLogicalRange({ from: 0, to: 9 }); toggle('bb'); o.other = ts().getVisibleLogicalRange().to;
  window._lastStock = { ticker: 'NVDA', currency: 'USD' }; o.us = paint((run({ ichimoku: true }), prims[0]), 'stroke').map((x) => x[0]);
  // 분봉이 실시간으로 한 칸 늘어도 구름은 제자리
  const t0 = Date.parse('2026-12-01T10:00:00-05:00') / 1000; Object.assign(data, base, { dates: dates.map((_, i) => t0 + i * 600), intraday: true, tz: 'America/New_York', source: 'toss_hybrid', ahead: { ...ahead(), dates: [] }, _cloud: null });
  currentInterval = '10m'; Object.keys(data).forEach((k) => { if (Array.isArray(data[k])) data[k] = data[k].slice(); }); run({ ichimoku: true });
  const end = () => { const c = SAChart.state.cloud; return [c.length, c[8].a, SAChart.state.data.dates.length, SAChart.state.pad]; };
  o.live = [end()]; NOW += 1000; SAChart.liveTick(105, t0 + 8 * 600 + 1); SAChart.liveTick(107, t0 + 8 * 600 + 2); toggle('ma'); o.live.push(end());
  return o;
};
console.log(JSON.stringify({ off: run({}), bb: run({ bb: true }), ma: run({ ma: true }), cloud: run({ ichimoku: true }), both: run({ bb: true, ichimoku: true }), next: next(), grids }));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node 없음")
def _run():
    p = subprocess.run(["node", "-"], input=STUB + _read("static", "js", "chart.js") + RUN, capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert p.returncode == 0, p.stderr[-1500:]
    return json.loads(p.stdout)


@pytest.mark.skipif(not shutil.which("node"), reason="node 없음")
def test_band_is_filled():
    r = _run()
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
    cloud, js = r["cloud"]["polys"][0], _read("static", "js", "chart.js")
    up, down = "rgba(207,175,175,0.45)", "rgba(165,185,207,0.45)"
    assert [(c, [x for x, _ in q][:len(q) // 2]) for c, q in cloud] == [(up, [0, 1, 2]), (up, [4, 5, 6]), (down, [6, 7])]
    assert f"kr: ['#f0727c', '#4f93ea', '{up}', '{down}']" in js
    # 격자는 채움 위에 그려지므로 구름 안에서 어두운 십자가 되지 않게 비치는 흰색 (RSI · MACD 칸도 같음)
    assert r["grids"] and all(c == ["rgba(255,255,255,0.03)"] * 2 for c in r["grids"])
    assert r["both"]["polys"] == [cloud, r["bb"]["polys"][0]]


@pytest.mark.skipif(not shutil.which("node"), reason="node 없음")
def test_cloud_ahead_of_last_bar():
    """마지막 봉(7번) 다음 26칸(8~33번)까지 구름을 이어 그린다."""
    o = _run()["next"]
    assert [q[1:] for q in o["polys"]] == [[0, 2], [4, 6], [6, 8], [8, 33]]                    # 빈 봉(3번)에서만 끊김
    assert o["edges"] == [["#f0727c", 33, [33, 70]], ["#4f93ea", 33, [33, 30]]]                 # A 빨강 · B 파랑
    assert o["scale"] == [{"minValue": 30, "maxValue": 70}, None, {"minValue": 50, "maxValue": 60}]
    assert o["colors"] == ["#eeac4b", "#2bb97f", "#8b95a1"] and o["chikou"] == [None] * 8       # 전환 · 기준 · 후행(26봉 뒤 종가, 8봉뿐이라 없음)
    assert o["blank"] == o["charts"] >= 1                                                      # 날짜 칸은 그려진 차트마다
    # 오른쪽 여백: 켜면 구름까지, 끄면 원래대로 · 지난 구간을 보던 중이거나 다른 지표를 켤 때는 보던 자리 그대로
    assert o["pad"] == [28, 35] and o["off"] == [5, 12] and o["past"] == {"from": 0, "to": 3} and o["other"] == 9
    assert o["us"] == ["#5cbf72", "#f0727c"]                                                   # 초록↑ 봉이면 구름도 초록 · 빨강
    assert o["live"] == [[34, 70, 8, 28], [34, 70, 9, 27]]


def test_ahead_values_and_dates():
    """서버가 주는 앞으로 26칸 = 26봉이 더 지난 뒤의 선행스팬과 같은 값, 날짜는 휴장일을 뺀 거래일."""
    import numpy as np
    import pandas as pd
    import app as A
    rng = np.random.default_rng(1)
    c = 100 + rng.normal(0, 1, 200).cumsum()
    full = pd.DataFrame({"Open": c, "High": c + rng.random(200), "Low": c - rng.random(200), "Close": c, "Volume": 1.0},
                        index=pd.bdate_range(end="2026-12-24", periods=200))
    later = A.add_all_indicators(full.copy()).tail(26)
    cut = A.add_all_indicators(full.iloc[:-26].copy())
    r = A._cloud_ahead(cut, "NVDA", "1d")
    assert r["a"] == [round(v, 4) for v in later["senkou_a"]] and r["b"] == [round(v, 4) for v in later["senkou_b"]]
    df = A.add_all_indicators(full.copy())
    kr, us = (A._cloud_ahead(df, t, "1d")["dates"] for t in ("005930.KS", "NVDA"))
    assert kr[:4] == ["2026-12-28", "2026-12-29", "2026-12-30", "2027-01-04"] and us[:5] == ["2026-12-28", "2026-12-29", "2026-12-30", "2026-12-31", "2027-01-04"]
    assert len(kr) == len(set(kr)) == 26 and A._cloud_ahead(df, "NVDA", "10m")["dates"] == []
    assert A._cloud_ahead(df, "NVDA", "1wk")["dates"][:2] == ["2026-12-31", "2027-01-07"] and A._cloud_ahead(df, "NVDA", "1mo")["dates"][:2] == ["2027-01-24", "2027-02-24"]
    # 상장한 지 얼마 안 된 종목: 없는 값은 빈칸, 칸 수는 그대로
    few = A._cloud_ahead(A.add_all_indicators(full.tail(20).copy()), "NVDA", "1d")
    assert few["a"] == few["b"] == [None] * 26
    src = _read("app.py")
    assert src.count('"ahead":') == 2                                      # /api/chart · /api/analyze 둘 다


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
