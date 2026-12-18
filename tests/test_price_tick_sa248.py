"""sa-v248 시안 D: 종목 상세 현재가 틱 모션 (네트워크 없음, node 로 헬퍼만 실행)."""
import json
import os
import re
import shutil
import subprocess

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(p):
    return open(os.path.join(ROOT, p), encoding="utf-8").read()


def _fn(js, name):
    i = js.index(f"function {name}(")
    depth, j = 0, js.index("{", i)
    while True:
        c = js[j]
        depth += (c == "{") - (c == "}")
        j += 1
        if depth == 0:
            return js[i:j]


HARNESS = r"""
let reduce = false;
global.window = { matchMedia: () => ({ matches: reduce }) };
global.setTimeout = (f, ms) => { timers.push([f, ms]); return timers.length; };
global.clearTimeout = () => {};
const timers = [];
function mk(isCurrent) {
  const cls = new Set(isCurrent ? ['current-price'] : ['ext-val']);
  const ls = {};
  return { dataset: {}, textContent: '', offsetWidth: 0, ls, adds: [],
    classList: { contains: c => cls.has(c), add(c) { cls.add(c); this._o.adds.push(c); }, remove: (...a) => a.forEach(c => cls.delete(c)), has: c => cls.has(c) },
    addEventListener: (n, f) => { ls[n] = f; }, removeEventListener: (n) => { delete ls[n]; } };
}
const el = mk(true); el.classList._o = el;
const out = {};
_flashStockPrice(el, 'AAA', 100, '100.00', { init: true });            // 첫 로딩
out.init = el.adds.slice();
_flashStockPrice(el, 'AAA', 101, '101.00');                            // 상승
out.up = el.adds.slice(); out.text = el.textContent; out.timer = timers.length && timers[timers.length - 1][1];
el.ls.animationend({ animationName: 'spTickTextUp' });                 // 글자 애니메이션 끝: 화살표 남음
out.afterText = el.classList.has('sp-tick-up');
el.ls.animationend({ animationName: 'spTickArrowUp' });                // 화살표 끝: 정리
out.afterArrow = el.classList.has('sp-tick-up');
_flashStockPrice(el, 'AAA', 100.5, '100.50');                          // 하락
out.down = el.classList.has('sp-tick-down');
el.adds.length = 0;
_flashStockPrice(el, 'AAA', 100.501, '100.50');                        // 표시 같음
_flashStockPrice(el, 'BBB', 5, '5.00');                                // 종목 바뀜
reduce = true; _flashStockPrice(el, 'BBB', 6, '6.00'); reduce = false; // 동작 줄이기
out.none = el.adds.slice(); out.ds = Object.assign({}, el.dataset);
const row = mk(false); row.classList._o = row; const val = mk(false); val.classList._o = val;
_flashStockPrice(row, 'AAA', 10, '10', { target: val, init: true });
_flashStockPrice(row, 'AAA', 9, '9', { target: val });
out.ext = val.adds.slice(); out.extText = val.textContent; out.rowDs = row.dataset.tickPrice;
console.log(JSON.stringify(out));
"""


def test_flash_helper_behaviour():
    node = shutil.which("node")
    if not node:
        pytest.skip("node 없음")
    js = _read("static/js/main.js")
    r = subprocess.run([node, "-e", _fn(js, "_flashStockPrice") + HARNESS], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    o = json.loads(r.stdout.strip().splitlines()[-1])
    assert o["init"] == []
    assert o["up"] == ["sp-tick-up"] and o["text"] == "101.00" and o["timer"] == 850
    assert o["afterText"] is True and o["afterArrow"] is False
    assert o["down"] is True
    assert o["none"] == []
    assert o["ds"] == {"tickTicker": "BBB", "tickPrice": "6", "tickText": "6.00"}
    assert o["ext"] == ["sp-tick-down"] and o["extText"] == "9" and o["rowDs"] == "9"


def test_call_sites_and_placement():
    js = _read("static/js/main.js")
    marker = js.index("// ── 홈 실시간 속보 · 화제 뉴스 바 (sa-v239)")
    assert js.index("function _flashStockPrice(") < marker
    assert "_renderTopPrice(stock, { init: true });" in js
    assert "_renderExtRow(stock, { init: true });" in js
    assert "_flashStockPrice(priceEl, stock.ticker, d.price, fmt(d.price, cur, krw));" in js
    assert "void target.offsetWidth" in js and "prefers-reduced-motion: reduce" in js
    assert "priceEl.textContent = fmt(" not in js


def test_css_and_versions():
    css = _read("static/css/style.css")
    pr3 = css.index("PR 3 (/ai-bots v2.3 동결")
    for sel in (".current-price::after", ".current-price.sp-tick-up::after", "@keyframes spTickArrowDown",
                "@keyframes spTickTextUp", ".ext-val.sp-tick-down"):
        assert 0 <= css.index(sel) < pr3, sel
    assert re.search(r"\.current-price::after \{[^}]*width: 13px;[^}]*opacity: 0;", css)
    # sa-v249: 등락은 현재가 아래 줄(2줄 배치)
    assert re.search(r"\n\.price-change \{[^}]*flex-basis: 100%;", css[:pr3])
    assert re.search(r"\.current-price \{ position: relative; display: inline-flex; align-items: center; \}", css[:pr3])
    rm = css.index(".sp-tick-up, .sp-tick-down, .sp-tick-up::after, .sp-tick-down::after { animation: none; }")
    assert rm < pr3
    for t in ("index", "ai_bots", "portfolio", "screener", "trading"):
        assert "style.css?v=252" in _read(f"templates/{t}.html"), t
    assert "main.js?v=169" in _read("templates/index.html")
    assert "CACHE_VERSION = 'sa-v265'" in _read("static/service-worker.js")


def test_change_label_unified_sa250():
    js = _read("static/js/main.js")
    assert "어제보다" not in js
    assert js.count('<span class="price-change-label">전일 대비</span>') >= 3
    # #intervalBadge 는 제거됨 — 남은 참조는 null 가드만
    assert "document.getElementById('intervalBadge').textContent" not in js
    assert js.count("const ib = document.getElementById('intervalBadge'); if (ib)") == 2


def test_chart_toolbar_ab1_sa250():
    html = _read("templates/index.html")
    assert 'id="intervalBadge"' not in html and "기술적 분석 차트" not in html
    tb = html[html.index('id="chartToolbar"'):html.index('id="chartLegend"')]
    for needle in ('id="chartSettingsBtn"', 'aria-controls="chartSettingsDrawer"', 'id="chartSettingsCount"',
                   'id="chartSummaryTags"', 'id="chartSettingsDrawer" hidden', 'id="chartSettingsCloseBtn"',
                   'id="chartFsBtn"', 'id="chartResetBtn"', 'id="chartColorBtn"', 'id="chartRanges"',
                   'id="chartScalpBtn"', 'id="chartBreakoutBtn"', 'data-sub="rsi"', 'data-sub="macd"',
                   'data-ctype="line"', 'id="chartDelay"', '>차트 <span'):
        assert needle in tb, needle
    head = tb[:tb.index('id="chartSettingsDrawer"')]
    drawer = tb[tb.index('id="chartSettingsDrawer"'):]
    # 기본 노출 4봉 + 서랍 안 세부 분봉
    assert re.findall(r'data-interval="(\w+)"', head) == ["10m", "1d", "1wk", "1mo"]
    assert re.findall(r'data-interval="(\w+)"', drawer) == ["5m", "1h"]
    for k in ("data-range", "data-ind=", "data-sub=", "data-ctype=", "chartResetBtn", "chartColorBtn"):
        assert k in drawer and k not in head.replace('id="chartFsBtn"', ""), k
    js = _read("static/js/chart.js")
    for k in ("function syncSettingsSummary()", "function setDrawer(open)", "b.id === 'chartSettingsBtn' || b.id === 'chartSummaryTags'",
              "b.id === 'chartSettingsCloseBtn'", "ct-mini-tag", "+${more}"):
        assert k in js, k
    sync = _fn(js, "syncSettingsSummary")
    assert "innerHTML" not in sync and "textContent" in sync
    css = _read("static/css/style.css")
    pr3 = css.index("PR 3 (/ai-bots v2.3 동결")
    for sel in (".ct-head {", ".ct-tf-row {", ".ct-drawer {", ".ct-mini-tag {", ".ct-head .ct-set-btn.open {"):
        assert 0 <= css.index(sel) < pr3, sel
    assert re.search(r"\.ct-drawer \{[^}]*background: var\(--bg3\);[^}]*border: 1px solid var\(--border\);[^}]*border-radius: 12px;", css)
    assert "chart.js?v=11" in html
