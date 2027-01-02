"""sa-v273 차트 마지막 봉 실시간 반영 (네트워크 없음): chart.js 전체를 가짜 DOM · 가짜 LightweightCharts 위에서 node 로 실행.

실행:  python -m pytest tests/test_chart_live_sa273.py -q
"""
import json
import os
import shutil
import subprocess

import pytest
from asset_ver import sw_ver, ver

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(*p):
    return open(os.path.join(ROOT, *p), encoding="utf-8").read()


def _fn(js, name):
    i = js.index(f"function {name}(")
    depth, j = 0, js.index("{", i)
    while True:
        depth += (js[j] == "{") - (js[j] == "}")
        j += 1
        if depth == 0:
            return js[i:j]


STUB = r"""
const els = {}, calls = [];
const mkEl = () => ({ hidden: false, innerHTML: '', textContent: '', dataset: {}, style: {}, clientWidth: 800, children: [], parentElement: { clientWidth: 800 },
  classList: { add() {}, remove() {}, toggle() {}, contains: () => false }, setAttribute() {}, getAttribute: () => null, addEventListener() {}, removeEventListener() {},
  appendChild(c) { this.children.push(c); }, replaceChildren() {}, querySelector: () => null, querySelectorAll: () => [], closest: () => null, contains: () => false, append() {}, remove() {},
  getBoundingClientRect: () => ({ top: 0, height: 100, width: 800 }) });
global.document = { readyState: 'complete', hidden: false, body: mkEl(), documentElement: mkEl(), getElementById: (id) => els[id] || (els[id] = Object.assign(mkEl(), { id })),
  querySelector: () => null, querySelectorAll: () => [], addEventListener() {}, createElement: mkEl, createTextNode: () => mkEl() };
global.localStorage = { getItem: () => null, setItem() {} };
global.location = { search: '' };
global.ResizeObserver = class { observe() {} disconnect() {} };
global.requestAnimationFrame = (f) => f();
global.getComputedStyle = () => ({});
let NOW = 1.8e12; Date.now = () => NOW;
global.window = global;
global.addEventListener = () => {}; global.matchMedia = () => ({ matches: false }); global.innerWidth = 1400; global.innerHeight = 900;
const mkSeries = (kind) => ({ kind, data: [], setData(a) { this.data = a.slice(); }, update(b) { calls.push([kind, b]); const l = this.data[this.data.length - 1];
    if (l && l.time === b.time) this.data[this.data.length - 1] = b; else this.data.push(b); },
  applyOptions(o) { Object.assign(this.opt = this.opt || {}, o); }, lines: [], createPriceLine(o) { const l = { o, applyOptions(p) { Object.assign(l.o, p); } }; this.lines.push(l); return l; },
  removePriceLine(l) { this.lines = this.lines.filter((x) => x !== l); }, attachPrimitive() {}, priceScale: () => ({ applyOptions() {} }) });
global.LightweightCharts = { CrosshairMode: { Normal: 0 }, TrackingModeExitMode: { OnTouchEnd: 0 }, createChart() {
  let vr = { from: 0, to: 10 };
  const ts = { getVisibleLogicalRange: () => vr, setVisibleLogicalRange: (r) => { vr = { from: r.from, to: r.to }; }, subscribeVisibleLogicalRangeChange() {}, applyOptions() {} };
  return { addCandlestickSeries: () => mkSeries('candle'), addLineSeries: () => mkSeries('line'), addHistogramSeries: () => mkSeries('hist'), applyOptions() {}, remove() {},
    timeScale: () => ts, priceScale: () => ({ applyOptions() {}, width: () => 70 }), subscribeCrosshairMove() {}, options: () => ({ height: 400 }), clearCrosshairPosition() {}, setCrosshairPosition() {} };
} };
var currentInterval = '1d';
"""

HARNESS = r"""
const U = (iso) => Date.parse(iso) / 1000;
const chart = (dates, extra) => Object.assign({ dates, open: dates.map(() => 100), high: dates.map(() => 110), low: dates.map(() => 90), close: dates.map(() => 105),
  volume: dates.map(() => 1000), ma5: [], ma20: dates.map(() => 101), ma60: [], ma120: [], rsi: dates.map(() => 55), macd: dates.map(() => 1), macd_signal: dates.map(() => 1), macd_hist: dates.map(() => 0) }, extra);
const show = (t, iv, dates, extra) => { currentInterval = iv; window._lastStock = { ticker: t, currency: t.endsWith('.KS') ? 'KRW' : t.endsWith('.T') ? 'JPY' : 'USD' }; renderCharts(chart(dates, extra)); };
const S = SAChart.state, bar = () => { const d = S.data, i = d.dates.length - 1; return [d.open[i], d.high[i], d.low[i], d.close[i]]; };
const intra = (tz) => ({ intraday: true, tz, source: 'toss_hybrid' });
const out = {};
// 일봉 (한국): 같은 값 · 상승 · 하락, 거래량 색
show('005930.KS', '1d', ['2026-12-23', '2026-12-24']);
const t1 = U('2026-12-24T12:00:00+09:00');
calls.length = 0; out.same = [SAChart.liveTick(105, t1), calls.length];
out.up = [SAChart.liveTick(120, t1), bar(), calls.length];
calls.length = 0; out.down = [SAChart.liveTick(80, t1), bar(), calls.map((c) => c[0])];
out.legend = els.chartLegend.innerHTML.includes('80');
out.bad = [SAChart.liveTick(null, t1), SAChart.liveTick(0, t1), SAChart.liveTick(NaN, t1), SAChart.liveTick(100, NaN), bar()[3]];
out.no_today = [SAChart.liveTick(100, U('2026-12-28T09:01:00+09:00')), SAChart.liveTick(100, U('2026-12-23T12:00:00+09:00')), S.data.dates.length, bar()[3]];
// 미국 일봉 날짜는 뉴욕 기준 (한국은 이미 다음 날)
show('NVDA', '1d', ['2026-12-22', '2026-12-23']);
out.us_day = [SAChart.liveTick(130, U('2026-12-24T01:00:00+09:00')), bar()[3]];
show('7203.T', '1d', ['2026-12-24']); out.jpy = SAChart.liveTick(130, t1);
// 주봉: 토스 라벨 = 금요일(미래 날짜) · Yahoo = 월요일, 월봉: 월말 · 1일
show('005930.KS', '1wk', ['2026-12-18', '2026-12-25']); out.wk_fri = SAChart.liveTick(130, t1);
show('005930.KS', '1wk', ['2026-12-14', '2026-12-21']); out.wk_mon = SAChart.liveTick(130, t1);
show('005930.KS', '1wk', ['2026-12-11', '2026-12-18']); out.wk_old = SAChart.liveTick(130, t1);
show('005930.KS', '1mo', ['2026-11-30', '2026-12-31']); out.mo_end = SAChart.liveTick(130, t1);
show('005930.KS', '1mo', ['2026-10-01', '2026-11-01']); out.mo_old = SAChart.liveTick(130, t1);
// 10분봉: 같은 칸 → 다음 칸(가격 그대로면 보류) → 새 봉
const b0 = U('2026-12-24T10:00:00+09:00');
show('005930.KS', '10m', [b0 - 600, b0], intra('Asia/Seoul'));
out.m_same = [SAChart.liveTick(112, b0 + 599), S.data.dates.length, bar()];
out.m_hold = [SAChart.liveTick(112, b0 + 601), S.data.dates.length];
calls.length = 0;
out.m_new = [SAChart.liveTick(113, b0 + 605), S.data.dates.length, bar(), S.data.volume[2], S.data.rsi[2], S.data._unix[2] - b0];
out.m_sub = S.charts.map((c) => c.series.data.length);
out.m_shared = S.data.dates === S.data._exDates;
out.m_lens = [...new Set(Object.values(S.data).filter((a) => Array.isArray(a) && a.length).map((a) => a.length))];
out.m_idx = S.idx.get(S.data.dates[2]);
out.m_early = SAChart.liveTick(50, b0 - 5000);
NOW += 91000; out.m_gap = [SAChart.liveTick(114, b0 + 700), bar()[3]];          // 91초 끊김 → 다시 받아야 함, 봉은 그대로
// 다시 받기: 같은 마지막 봉이면 이미 본 고가 · 저가 유지, 이후 정상
SAChart.reload(chart([b0 - 600, b0, b0 + 600], intra('Asia/Seoul')));
out.m_reload = [bar(), SAChart.liveTick(114, b0 + 700), bar()[3]];
// 지연 자료(Yahoo)만 받은 분봉은 빈 구간을 두고 잇지 않음, 토스 자료는 거래 없던 칸을 건너뛰어 이음
show('005930.KS', '5m', [b0 - 300, b0], Object.assign(intra('Asia/Seoul'), { source: 'yfinance' })); out.yf = [SAChart.liveTick(113, b0 + 1300), S.data.dates.length];
show('005930.KS', '5m', [b0 - 300, b0], intra('Asia/Seoul')); out.thin = [SAChart.liveTick(113, b0 + 1300), S.data._unix[2] - b0];
// 미국 1시간봉 칸은 09:30 · 10:30 … (겨울 14:30Z)
const u0 = U('2026-12-23T14:30:00Z');
show('NVDA', '1h', [u0 - 3600, u0], intra('America/New_York'));
out.us1h = [SAChart.liveTick(111, u0 + 3599), S.data.dates.length, SAChart.liveTick(112, u0 + 3600), S.data._unix[2] - u0, S.data.dates !== S.data._exDates && S.data._exDates.length];
// 보던 위치 유지: 끝을 보고 있으면 끝으로, 과거면 그대로
const D = (n) => Array.from({ length: n }, (_, i) => new Date(Date.UTC(2026, 0, 1 + i)).toISOString().slice(0, 10));
show('005930.KS', '1d', D(300).slice(100)); const ts = () => S.main.chart.timeScale();
ts().setVisibleLogicalRange({ from: 50, to: 80 }); SAChart.reload(chart(D(301))); out.view_past = ts().getVisibleLogicalRange();
show('005930.KS', '1d', D(300)); ts().setVisibleLogicalRange({ from: 200, to: 304 }); SAChart.reload(chart(D(301))); out.view_end = ts().getVisibleLogicalRange();
console.log(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def node():
    n = shutil.which("node")
    if not n:
        pytest.skip("node 없음")
    return n


def _run(node, code):
    r = subprocess.run([node, "-e", code], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-1500:]
    return json.loads(r.stdout.strip().splitlines()[-1])


def test_live_tick(node):
    o = _run(node, STUB + _read("static", "js", "chart.js") + HARNESS)
    assert o["same"] == ["ok", 0]
    assert o["up"] == ["ok", [100, 120, 90, 120], 1]
    assert o["down"] == ["ok", [100, 120, 80, 80], ["candle", "hist"]] and o["legend"] is True
    assert o["bad"] == ["skip"] * 4 + [80]
    assert o["no_today"] == ["stale", "skip", 2, 80]                      # 오늘 봉이 없으면 지어내지 않음
    assert o["us_day"] == ["ok", 130] and o["jpy"] == "skip"
    assert [o[k] for k in ("wk_fri", "wk_mon", "wk_old", "mo_end", "mo_old")] == ["ok", "ok", "stale", "ok", "stale"]
    assert o["m_same"] == ["ok", 2, [100, 112, 90, 112]] and o["m_hold"] == ["ok", 2]
    assert o["m_new"] == ["ok", 3, [112, 113, 112, 113], None, None, 600]
    assert o["m_sub"] == [3, 3, 3] and o["m_shared"] is True and o["m_lens"] == [3] and o["m_idx"] == 2
    assert o["m_early"] == "skip" and o["m_gap"] == ["stale", 113]
    assert o["m_reload"] == [[100, 113, 90, 105], "ok", 114]
    assert o["yf"] == ["skip", 2] and o["thin"] == ["ok", 1200]
    assert o["us1h"] == ["ok", 2, "ok", 3600, 3]
    assert o["view_past"] == {"from": 150, "to": 180} and o["view_end"] == {"from": 201, "to": 305}


MAIN = r"""
const out = {}, fetched = [], ticks = [], reloads = [];
let NOW = 1.8e12, ret = 'ok'; Date.now = () => NOW;
var currentInterval = '10m', _chartReqSeq = 0, chartData = null; const PAGE_TICKER = 'AAA';
let _chartQuietAt = 0, _chartQuietWait = 60000, _chartQuietBusy = false;
global.document = { hidden: false };
global.window = { SAChart: { state: { interval: '10m', data: {} }, liveTick: (p, s) => { ticks.push([p, s]); return ret; }, reload: (c) => reloads.push(c) } };
const _isIntradayInterval = (iv) => ['5m', '10m', '1h'].includes(iv);
let during = null;
global.fetch = async (u) => { fetched.push(u); if (during) during(); return { ok: true, json: async () => ({ chart: { dates: [1], n: fetched.length } }) }; };
"""

MAIN_RUN = r"""
(async () => {
  const flush = () => new Promise((r) => setImmediate(r)), toss = { realtime_source: 'toss' };
  _liveChartTick(toss, 10, 'Thu, 24 Dec 2026 03:00:00 GMT'); out.srv = ticks[0];
  _liveChartTick(toss, 10, null); out.pc = ticks[1][1] === NOW / 1000;
  _liveChartTick({ realtime_source: 'yfinance' }, 10, null); _liveChartTick({ realtime_source: null }, 10, null); out.delayed = ticks.length;
  ret = 'stale'; const at = [];
  for (let s = 0; s < 3000; s++) { const n = fetched.length; _liveChartTick(toss, 10, null); await flush(); if (fetched.length > n) at.push(s); NOW += 1000; }
  out.at = at; out.url = fetched[0]; out.reloads = reloads.length === fetched.length;
  ret = 'ok'; _liveChartTick(toss, 10, null); NOW += 60000; ret = 'stale';
  document.hidden = true; let n = fetched.length; _liveChartTick(toss, 10, null); await flush(); out.hidden = fetched.length - n; document.hidden = false;
  during = () => { _chartReqSeq++; }; n = reloads.length; _liveChartTick(toss, 10, null); await flush(); out.switched = reloads.length - n; during = null;
  // 조용한 재분석 뒤: 일봉은 같이 받은 자료로(요청 0), 봉이 다르면 무시, 오류는 밖으로 안 나감
  NOW += 1e7; n = fetched.length; currentInterval = '1d'; window.SAChart.state.interval = '1d'; const r0 = reloads.length;
  _syncChartAfterSilent({ dates: [1] }, '1d'); _syncChartAfterSilent({ dates: [1] }, '1wk'); _syncChartAfterSilent(null, '1d'); out.daily = [reloads.length - r0, fetched.length - n];
  window.SAChart.reload = () => { throw new Error('x'); }; _syncChartAfterSilent({ dates: [1] }, '1d');
  window.SAChart.reload = (c) => reloads.push(c); currentInterval = '10m'; window.SAChart.state.interval = '10m'; _syncChartAfterSilent({ dates: [1] }, '1d'); await flush(); out.intra = fetched.length - n;
  console.log(JSON.stringify(out));
})();
"""


def test_main_js_glue(node):
    js = _read("static", "js", "main.js")
    fns = "\n".join([_fn(js, "_isKrw"), _fn(js, "_liveChartTick"), "async " + _fn(js, "_quietReloadChart"), _fn(js, "_syncChartAfterSilent")])
    o = _run(node, MAIN + fns + MAIN_RUN)
    assert o["srv"] == [10, 1798081200] and o["pc"] is True               # 서버 Date 헤더 우선, 없으면 PC 시계
    assert o["delayed"] == 2                                              # Yahoo 지연 시세는 봉에 쓰지 않음
    gaps = [b - a for a, b in zip(o["at"], o["at"][1:])]
    assert o["at"][0] == 0 and gaps == [60, 120, 240, 480, 600, 600, 600], o["at"]      # 계속 실패해도 최대 10분 간격
    assert o["url"] == "/api/chart?ticker=AAA&interval=10m" and o["reloads"] is True
    assert o["hidden"] == 0 and o["switched"] == 0
    assert o["daily"] == [1, 0] and o["intra"] == 1


def test_wiring_and_versions():
    js = _read("static", "js", "main.js")
    poll = _fn(js, "startStockPricePolling")
    assert "if (wasOpen && d.market_open === true) _liveChartTick(stock, d.price, r.headers.get('Date'));" in poll      # 정규장만
    assert poll.index("if (!d.price) return;") < poll.index("_liveChartTick(")
    assert poll.index("d.market_open === false") < poll.index("_liveChartTick(")                                        # 마감 전환이 먼저
    assert "_syncChartAfterSilent(data.chart, iv);" in _fn(js, "_silentRefreshAnalysis")
    html = _read("templates", "index.html")
    assert ver(html, "chart.js") >= 21 and ver(html, "main.js") >= 187
    assert sw_ver(_read("static", "service-worker.js")) >= 305
