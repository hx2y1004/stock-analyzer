"""sa-v283 실험실 차트 찌그러짐 · 내부자 거래 카드 제거 · 전체 페이지 슬라이딩 탭 (네트워크 없음).

실행:  python -m pytest tests/test_ui_fixes_sa283.py -q
"""
import json
import os
import re
import shutil
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
need_node = pytest.mark.skipif(not shutil.which("node"), reason="node 없음")


def _read(*p):
    with open(os.path.join(ROOT, *p), encoding="utf-8-sig") as f:
        return f.read()


CSS = _read("static", "css", "style.css")
MAIN = _read("static", "js", "main.js")
UI = _read("static", "js", "ui.js")
SLIDE = CSS[CSS.index("/* ① 슬라이딩 탭"):CSS.index("/* ② 아코디언")]
PAGES = {p: _read("templates", p) for p in ("index.html", "screener.html", "ai_bots.html", "portfolio.html", "trading.html")}


def _node(js):
    r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=60, cwd=ROOT)
    assert r.returncode == 0, r.stderr[-1500:]
    return json.loads(r.stdout.strip().splitlines()[-1])


# ── 1. 실험실 '누적 수익률 비교' 차트 ─────────────────────────────────────────
LAB_JS = r"""
const src = require('fs').readFileSync('static/js/ai_bots.js', 'utf8'), a = src.indexOf('  async function loadChart(period) {'), b = src.indexOf('  function paintLegend(param) {');
const wrap = { clientWidth: 0 }, note = {}, $ = (q) => (q === '#abChart' ? wrap : note), document = { querySelectorAll: () => [] }, MOBILE = { matches: false }, esc = String, dayStr = String;
const log = []; let ro = null, opts = null, raf = []; const requestAnimationFrame = (f) => raf.push(f);
class ResizeObserver { constructor(f) { ro = f; this.f = f; } observe(x) { log.push(['observe', x === wrap]); } }
const series = () => ({ setData() {}, applyOptions() {} });
const LightweightCharts = { createChart: (w, o) => { opts = o; return { subscribeCrosshairMove() {}, addLineSeries: series, removeSeries() {}, timeScale: () => ({ fitContent: () => log.push(['fit', wrap.clientWidth]) }) }; } };
const paintLegend = () => {}, renderTable = () => {}; const fetch = async () => ({ json: async () => ({ start: '2026-12-08', points: 3, series: [{ key: 'x', kind: 'bot', data: [{ date: '2026-12-08', return_pct: 0 }] }] }) });
let chart = null, lines = [];
eval(src.slice(a, b).replace('async function loadChart', 'globalThis.load = async function') + ';');
const to = (w) => { log.length = 0; wrap.clientWidth = w; ro(); const n = raf.length; raf.splice(0).forEach((f) => f()); return [n, log.slice()]; };
(async () => { const o = {}; await load('ALL');                       // 자료를 받는 중 탭을 옮겨 폭 0 에서 만들어짐
  o.born = log.slice(); o.lock = 'lockVisibleTimeRangeOnResize' in opts.timeScale; o.margins = opts.rightPriceScale.scaleMargins;
  o.shown = to(614); o.same = to(614); o.narrow = to(280); o.hide = to(0); o.again = to(280);
  log.length = 0; await load('7D'); o.reload = log.slice(); console.log(JSON.stringify(o)); })();
"""


@need_node
def test_lab_chart_refits_on_width_change():
    o = _node(LAB_JS)
    assert o["lock"] is False and o["margins"] == {"top": 0.1, "bottom": 0.14}
    assert ["observe", True] in o["born"]
    assert o["shown"] == [1, [["fit", 614]]]                     # 숨은 채 만들어진 차트가 처음 보일 때
    assert o["same"] == [0, []] and o["narrow"] == [1, [["fit", 280]]]
    assert o["hide"] == [0, []] and o["again"] == [1, [["fit", 280]]]   # 폭 0 은 건너뛰고, 다시 보이면 또 맞춘다
    assert o["reload"] == [["fit", 280]]                         # 기간을 바꿔도 관찰은 한 번만


# ── 2. 종목 상세 '최근 내부자 거래' 카드 제거 ─────────────────────────────────
def test_insider_card_removed_but_disclosures_kept():
    for s in ("fjInsider", "loadInsider", "_insiderEligible", "_insiderHTML", "_insShares", "_insMem", "최근 내부자 거래", "/insider`"):
        assert s not in MAIN, s
    assert not re.search(r"\.ins-(card|rule|list|row|badge|main|sub|why|date)\b", CSS)
    # 공시 · 뉴스의 내부자 매수 · 매도, 6개월 순매수 지표, 발굴 공시 필터는 그대로
    assert "insider_buy: '내부자 매수', insider_sell: '내부자 매도'" in MAIN and "내부자 매매 (6M)" in MAIN
    assert "#dsCats .ds-cat-warn.active" in CSS and 'data-c="insider_sell"' in PAGES["screener.html"]
    assert re.search(r'@app\.route\("/api/stock/<[^>]+>/insider"', _read("app.py"))


# ── 3. 슬라이딩 탭: 전체 페이지 ───────────────────────────────────────────────
# 화면 → 그 화면에 있는 탭 묶음 (class 또는 id)
WHERE = {
    "index.html": ["ah-period-tabs", "mv-tabs", "md-mtabs", "hb-news-tabs", "ct-tf", "planModeTabs", "analysis-tabs", "hm-mode"],
    "ai_bots.html": ["ar-seg", "ah-period-tabs", "ar-subtabs"],
    "screener.html": ["sc-tabs", "sc-seg", "tr-kpi-mode"],
    "trading.html": ["sc-tabs", "ah-period-tabs", "sc-seg", "lb-bot-filter"],
    "portfolio.html": ["sc-tabs", "pa-seg", "im-tabs"],
}


def test_all_tab_groups_bound():
    groups = "".join(re.findall(r"'([^']*)'", UI[UI.index("const GROUPS = "):UI.index("const reduced")])).split(", ")
    want = {("#" if n == "planModeTabs" else ".") + n for v in WHERE.values() for n in v}
    assert set(groups) == want and len(groups) == len(want)
    assert "document.querySelectorAll(GROUPS).forEach(slideTabs);" in UI
    for page, names in WHERE.items():
        for n in names:
            assert re.search(rf'class="{n}[ "]|class="[^"]* {n}"|id="{n}"', PAGES[page]), (page, n)


def test_dynamic_groups_bound_after_render():
    bots, scr = _read("static", "js", "ai_bots.js"), _read("static", "js", "screener.js")
    call = "window.SAUi && SAUi.slideTabs($('%s', %s));"
    # AI 실증 리포트 3탭: 다시 그릴 때마다 / 봇 상세 탭 · 매매 구분: 처음 탭을 고른 뒤 / 발굴 비교 기간: 그린 직후
    v = bots[bots.index("  function renderVerifyReport() {"):]
    assert 0 < v.index("el.innerHTML = html;") < v.index(call % (".ab-vtabs", "el")) < v.index("wireVeto(el);")
    d = bots[bots.index("    selectTab(b.positions.length ? 'pos' : 'trades');"):]
    assert d.index(call % (".ab-tabs", "el")) < d.index(call % (".ab-filter", "el")) < d.index("// 매매 이력")
    c = scr[scr.index("  function renderCompare(d) {"):]
    assert c.index("</section>`;") < c.index(call % (".ab-periods", "body")) < c.index("drawChart(d);")
    # aria 만 쓰던 두 묶음도 켜진 버튼에 .active (표시가 이 class 를 따라간다)
    assert "ab-vtab${k === cur ? ' active' : ''}" in bots and "const on = b.dataset.vtab === k;\n        b.classList.toggle('active', on);" in bots
    assert "const on = b.dataset.k === mode; b.classList.toggle('active', on); b.setAttribute('aria-pressed', on ? 'true' : 'false');" in scr
    assert '<button type="button" class="active" data-k="live" aria-pressed="true">' in PAGES["screener.html"]
    # 저장된 섹터맵 보기는 자료를 기다리지 않고 첫 화면에서 맞춘다
    assert re.search(r"function _paintHmMode\(\) \{.*?\n\}\n_paintHmMode\(\);", MAIN, re.S)
    # 시황 브리핑 단계 버튼은 누를 때마다 다시 그려져 대상이 아님
    assert len(re.findall(r"SAUi\.slideTabs\(", scr)) == 1 and len(re.findall(r"SAUi\.slideTabs\(", bots)) == 3


def test_every_group_has_transparent_active_and_matching_indicator():
    # 배경형: 활성 버튼 배경 · 테두리를 비운다
    clear = re.search(r"\.tab-slide > :is\(\.ah-period-btn.*?\{ background: transparent; border-color: transparent; \}", SLIDE, re.S).group(0)
    for s in (":is(.ah-period-btn, .pm-btn, .mv-tab, .lb-bot-btn, .ab-period, .ab-vtab).active", ":is(.sc-seg, .hm-mode, .tr-kpi-mode).tab-slide > button.active", ".lb-tabs.sc-seg.tab-slide > .lb-tab.active",
              ":is(.pa-seg-b, .im-tab).on", ".ct-tf.tab-slide > .interval-btn.active"):
        assert s in clear, s
    # 밑줄형: 버튼 자신의 2px 테두리를 비우고 같은 자리에 표시
    assert ".tab-slide > :is(.analysis-tab, .sc-tab, .md-mtab, .hb-news-tab, .ar-subtab, .ab-tab).active { border-bottom-color: transparent; }" in SLIDE
    assert re.search(r":is\(\.analysis-tabs, \.sc-tabs, \.md-mtabs, \.hb-news-tabs, \.ar-subtabs, \.ab-tabs\) > \.tab-ind \{ top: calc\(var\(--tab-y\) \+ var\(--tab-h\) - 2px\); height: 2px; border-radius: 0; background: var\(--accent\); \}", SLIDE)
    assert ".analysis-tabs > .tab-ind { background: var(--text); }" in SLIDE
    assert ".ab-tabs > .tab-ind { background: var(--bot, var(--accent)); }" in SLIDE      # 봇마다 다른 밑줄 색
    assert ".ab-vtabs > .tab-ind { border-radius: 8px; }" in SLIDE and ".hm-mode > .tab-ind { border-radius: 6px; }" in SLIDE
    assert ".tr-kpi-mode > .tab-ind { border-radius: 6px; background: rgba(255,255,255,0.1); }" in SLIDE
    # 원래 활성 색이 다른 묶음: 기간 토글(파랑) · 홈과 실험실 기간(회색)
    order = [SLIDE.index(s) for s in (".ah-period-tabs > .tab-ind { border-radius: 6px; background: var(--accent); }", ".pg-home .ah-period-tabs > .tab-ind { background: var(--bg3); }",
                                      ".ah-period-tabs.ab-periods > .tab-ind { border-radius: 7px; background: var(--bg3); }")]
    assert order == sorted(order)
    assert ".lb-bot-filter > .tab-ind { border: 1px solid var(--text2); border-radius: var(--radius-ctrl); }" in SLIDE
    assert ".tab-slide { position: relative; isolation: isolate; }" in SLIDE          # 버튼의 z-index 가 팝오버 · 자동완성 위로 새지 않게
    assert "@media" not in SLIDE and "gradient" not in SLIDE and "transition: all" not in CSS


BIND_JS = r"""
// 첫 화면을 맞추는 동안(주소 ?tab= · 저장된 탭)은 바로, 그 뒤 누를 때만 미끄러진다. .on 도 켜진 버튼으로 본다
let mo, ro, t = 1000, ready = null, frame = null, ind = null; const performance = { now: () => t };
const btn = (x, w, c) => ({ x, w, c, get offsetWidth() { return this.w; }, getBoundingClientRect() { return { left: this.x, width: this.w, top: 3, height: 30 }; } });
const bs = [btn(3, 60, 'on'), btn(65, 40, ''), btn(107, 0, '')];
const box = { scrollLeft: 0, scrollTop: 0, clientLeft: 0, clientTop: 0, classList: { add() {} }, appendChild: (n) => { ind = n; }, getBoundingClientRect: () => ({ left: 0, top: 0 }), querySelectorAll: () => bs,
  querySelector: (q) => (q.includes('tab-ind') ? ind : bs.find((b) => b.c && q.split(', ').includes(`:scope > button.${b.c}`)) || null) };
class MutationObserver { constructor(f) { mo = f; } observe() {} } class ResizeObserver { constructor(f) { ro = f; } observe() {} }
const window = { MutationObserver, ResizeObserver }, getComputedStyle = (b) => ({ width: b.w + 'px', height: '30px' }), requestAnimationFrame = (f) => { frame = f; };
const mkStyle = () => { let v = ''; const s = { log: [], setProperty() {} }; Object.defineProperty(s, 'transition', { get: () => v, set: (x) => { v = x; s.log.push(x); } }); return s; };
const document = { readyState: 'loading', createElement: () => ({ style: mkStyle(), setAttribute() {} }), querySelectorAll: (q) => { document.q = q; return [box]; }, addEventListener: (k, f) => { if (k === 'DOMContentLoaded') ready = f; } };
eval(require('fs').readFileSync('static/js/ui.js', 'utf8'));
const pick = (i) => { bs.forEach((b, k) => { b.c = k === i ? 'on' : ''; }); }, step = (f) => { ind.style.log.length = 0; t += 1000; f(); return [ind.style.transform, ind.style.width, ind.style.log.includes('none') ? '바로' : '미끄러짐']; };
const o = { bound: document.q.includes('.pa-seg'), first: [ind.style.transform, ind.hidden] };
o.url = step(() => { pick(1); mo([]); }); ready(); o.saved = step(() => { pick(0); mo([]); }); frame();
o.tap = step(() => { pick(1); mo([]); });
o.sibling = step(() => { bs[2].w = 50; bs[1].w = 30; bs[1].x = 55; mo([]); });       // 숨어 있던 옆 버튼이 생겨 폭이 줄어듦
o.back = step(() => { pick(2); mo([]); });
console.log(JSON.stringify(o));
"""


@need_node
def test_slide_only_when_user_changes_tab():
    o = _node(BIND_JS)
    assert o["bound"] is True and o["first"] == ["translateX(3px)", False]
    assert o["url"] == ["translateX(65px)", "40px", "바로"] and o["saved"] == ["translateX(3px)", "60px", "바로"]
    assert o["tap"] == ["translateX(65px)", "40px", "미끄러짐"]
    assert o["sibling"] == ["translateX(55px)", "30px", "바로"]
    assert o["back"] == ["translateX(107px)", "50px", "미끄러짐"]


def test_versions_and_guardrails():
    assert "main.js?v=181" in PAGES["index.html"] and "ai_bots.js?v=74" in PAGES["ai_bots.html"] and "screener.js?v=50" in PAGES["screener.html"]
    assert '"arena"' not in MAIN and "'arena'" not in MAIN


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
