"""sa-v282 짧은 움직임 — 슬라이딩 탭 · 아코디언 · 차트 진행 막대 · 섹터 창 가격 틱 · 버튼 눌림 · 팝오버 (네트워크 없음).

실행:  python -m pytest tests/test_ui_moments_sa282.py -q
"""
import glob
import json
import os
import re
import shutil
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tests"))
from test_sector_popup_sa277 import JS as SECTOR_JS  # noqa: E402  섹터 창을 node 에서 실제로 실행하는 틀

need_node = pytest.mark.skipif(not shutil.which("node"), reason="node 없음")


def _read(*p):
    with open(os.path.join(ROOT, *p), encoding="utf-8-sig") as f:
        return f.read()


CSS = _read("static", "css", "style.css")
MAIN = _read("static", "js", "main.js")
BOTS = _read("static", "js", "ai_bots.js")
ARENA = _read("static", "js", "arena.js")
UI = _read("static", "js", "ui.js")
BLOCK = CSS[CSS.index("/* ══ sa-v282 "):]
MOTION, REDUCED = BLOCK.split("@media (prefers-reduced-motion: reduce) {")
FOLDS = ".vc-details, .vl-more, details.sc-filters, .ab-pending-fold, .ab-acc, .ab-wf"


def _node(js):
    r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=60, cwd=ROOT, env={**os.environ, "TZ": "Asia/Seoul"})
    assert r.returncode == 0, r.stderr[-1500:]
    return json.loads(r.stdout.strip().splitlines()[-1])


# ── 1. 슬라이딩 탭 (ui.js slideTabs) ──────────────────────────────────────────
TAB_JS = r"""
const cbs = {}; let t = 1000; const performance = { now: () => t };
const st = () => { const s = { log: [], setProperty(k, v) { s[k] = v; } }; let tr = ''; Object.defineProperty(s, 'transition', { get: () => tr, set: (v) => { tr = v; s.log.push(v); } }); return s; };
const btn = (x, w) => ({ x, w, scale: 1, active: false, get offsetWidth() { return hidden ? 0 : Math.round(this.w); },
  getBoundingClientRect() { const w = this.w * this.scale, h = 30 * this.scale; return { left: 50 + this.x + (this.w - w) / 2 - box.scrollLeft, width: w, top: 24 + (30 - h) / 2, height: h }; } });
let hidden = false, ind = null; const bs = [btn(3, 60.4), btn(65.4, 40.2), btn(107.6, 52)];
const box = { scrollLeft: 0, scrollTop: 0, clientLeft: 1, clientTop: 1, classList: { add: (c) => { box.cls = c; } }, appendChild: (n) => { ind = n; }, getBoundingClientRect: () => ({ left: 49, top: 20 }),
  querySelector: (q) => (q.includes('tab-ind') ? ind : bs.find((b) => b.active) || null), querySelectorAll: () => bs };
const watched = []; class MutationObserver { constructor(f) { cbs.mo = f; } observe(b, o) { cbs.opt = o; } }
class ResizeObserver { constructor(f) { cbs.ro = f; } observe(x) { watched.push(x); } }
const window = { MutationObserver, ResizeObserver, matchMedia: () => ({ matches: false }) }, matchMedia = window.matchMedia;
const getComputedStyle = (b) => ({ width: b.w + 'px', height: '30px' });
const document = { readyState: 'interactive', createElement: () => ({ style: st(), attrs: {}, setAttribute(k, v) { this.attrs[k] = v; }, offsetWidth: 1 }), querySelectorAll: () => [], addEventListener() {} };
eval(require('fs').readFileSync('static/js/ui.js', 'utf8'));
const pick = (i) => { bs.forEach((b, k) => { b.active = k === i; }); };
const at = () => [ind.style.transform, ind.style.width, ind.style['--tab-y'], ind.style['--tab-h'], ind.hidden];
const moves = (f) => { ind.style.log.length = 0; f(); return [ind.style.log.slice(), at()]; };
const o = {};
pick(0); window.SAUi.slideTabs(box); o.first = [ind.style.log.slice(), at(), box.cls, ind.attrs, watched.length, cbs.opt.attributeFilter];
o.click = moves(() => { pick(1); bs[1].scale = 0.97; t += 5000; cbs.mo(); });      // 누르는 동안 줄어든 버튼에도 같은 자리
o.midGrow = moves(() => { t += 60; bs[1].w = 44; cbs.ro(); });                      // 움직이는 중 폭이 바뀌면 이어서
o.resize = moves(() => { t += 5000; bs[1].x = 90; cbs.ro(); });                     // 창 크기 변경은 바로
o.same = moves(() => { cbs.ro(); cbs.mo(); });
o.hide = moves(() => { hidden = true; cbs.ro(); });
o.show = moves(() => { pick(2); cbs.mo(); hidden = false; cbs.ro(); });             // 숨은 사이 바뀐 탭은 보일 때 바로
o.none = moves(() => { pick(-1); cbs.mo(); });                                      // 서랍의 5분 · 1시간봉: 4봉 줄에는 활성 버튼 없음
window.SAUi.slideTabs(box); o.twice = watched.length;
console.log(JSON.stringify(o));
"""


@need_node
def test_sliding_tabs():
    o = _node(TAB_JS)
    log, at, cls, attrs, watched, attr_filter = o["first"]
    assert log == ["none", ""] and at == ["translateX(3px)", "60.4px", "3px", "30px", False]                  # 첫 자리는 움직임 없이
    assert cls == "tab-slide" and attrs == {"aria-hidden": "true"} and watched == 4 and attr_filter == ["class"]
    assert o["click"] == [[], ["translateX(65.4px)", "40.2px", "3px", "30px", False]]                         # 전환을 끄지 않음 = 미끄러짐
    assert o["midGrow"][0] == [] and o["midGrow"][1][1] == "44px"
    assert o["resize"] == [["none", ""], ["translateX(90px)", "44px", "3px", "30px", False]]
    assert o["same"][0] == [] and o["hide"][1][4] is True
    assert o["show"] == [["none", ""], ["translateX(107.6px)", "52px", "3px", "30px", False]]
    assert o["none"][1][4] is True and o["twice"] == 4


def test_sliding_tab_targets_and_css():
    index, bots = _read("templates", "index.html"), _read("templates", "ai_bots.html")
    assert all(s in index for s in ('id="dashMarketToggle"', 'class="ct-tf"', 'id="planModeTabs"', 'class="analysis-tabs"')) and 'class="ar-seg"' in bots
    assert re.search(r"\.tab-ind \{[^}]*transition: transform 180ms var\(--ease-ui\), width 180ms var\(--ease-ui\);", MOTION)
    assert "--ease-ui: cubic-bezier(0.22, 1, 0.36, 1);" in CSS
    # 기존 활성 표시는 .tab-slide 가 붙었을 때만 투명 → ui.js 를 못 받으면 예전 모양 그대로
    for s in (".ct-tf.tab-slide > .interval-btn.active", ".tab-slide > .ar-seg-btn.active"):          # 나머지 묶음은 test_ui_fixes_sa283
        assert s in MOTION, s


# ── 2. 아코디언 ───────────────────────────────────────────────────────────────
def test_accordions():
    assert f":is({FOLDS})::details-content {{ height: 0; overflow-y: clip; opacity: 0;" in MOTION
    assert f":is({FOLDS})[open]::details-content {{ height: auto; opacity: 1; }}" in MOTION
    assert "@supports selector(::details-content) and (interpolate-size: allow-keywords) {" in MOTION
    assert f"@supports not (selector(::details-content) and (interpolate-size: allow-keywords)) {{\n  :is({FOLDS})[open] > :not(summary) {{ animation: ui-fade-in 200ms ease-out; }}" in MOTION
    for s in (r"\.fold-chev", r"\.tr-chev", r"\.vc-details > summary svg", r"\.ab-rules-btn svg"):
        assert re.search(r"^" + s + r" \{[^}]*transition: transform 200ms var\(--ease-ui\)", CSS, re.M), s
    # 화살표는 모두 SVG (글자 ▾ · ▸ 와 CSS 로 그린 꺾쇠 없음)
    index = _read("templates", "index.html")
    assert "DCF 가정 보기<svg class=\"fold-chev\"" in index and "팩터별 세부 지표<svg class=\"fold-chev\"" in MAIN
    assert BOTS.count("${CHEV}</summary>") == 3 and "▾</span></summary>" not in BOTS and "실행 로그 · 규칙<svg class=\"fold-chev\"" in _read("templates", "ai_bots.html")
    assert ".vl-more > summary::before" not in CSS and ".ab-wf > summary::before" not in CSS
    # 버튼으로 여닫는 두 패널(실행 로그 · 규칙 / 전략 규칙)
    assert "foldPanel(logBox, open)" in BOTS and "foldPanel($('#abRules', el), open)" in BOTS


FOLD_JS = r"""
let reduce = false; const matchMedia = () => ({ matches: reduce }), window = { matchMedia }, document = { querySelectorAll: () => [], addEventListener() {} };
const getComputedStyle = (n) => (n.parent ? { rowGap: '16px' } : { paddingTop: '20px', paddingBottom: '20px', marginBottom: '10px' });
eval(require('fs').readFileSync('static/js/ui.js', 'utf8'));
const fold = window.SAUi.fold, o = {};
const mk = () => { const p = { hidden: true, style: {}, offsetHeight: 200, parentElement: { parent: true }, anims: [], animate(k, opt) { const a = { k, opt, rev: 0, reverse() { this.rev++; } }; p.anims.push(a); return a; } }; return p; };
let p = mk(); fold(p, true); const a = p.anims[0]; o.open = [p.hidden, a.k, a.opt, p.style.overflow]; a.onfinish(); o.opened = [p.hidden, p.style.overflow];
fold(p, false); o.closing = [p.hidden, p.anims[1].k[0].height, p.anims[1].k[1].height]; p.anims[1].onfinish(); o.closed = p.hidden;
fold(p, true); fold(p, false); fold(p, false); o.flip = [p.anims.length, p.anims[2].rev, p.hidden]; p.anims[2].onfinish(); o.flipped = p.hidden;
reduce = true; fold(p, true); o.reduced = [p.hidden, p.anims.length]; fold(p, false); o.reducedClose = [p.hidden, p.anims.length];
console.log(JSON.stringify(o));
"""


@need_node
def test_fold_panel():
    o = _node(FOLD_JS)
    hidden, frames, opt, overflow = o["open"]
    assert hidden is False and overflow == "hidden" and opt["duration"] == 200
    assert frames[0] == {"height": "0px", "paddingTop": "0px", "paddingBottom": "0px", "marginBottom": "-16px", "opacity": 0}   # 카드 간격까지 0 에서 시작 → 처음에 튀지 않음
    assert frames[1]["height"] == "200px" and frames[1]["marginBottom"] == "10px" and o["opened"] == [False, ""]
    assert o["closing"] == [False, "200px", "0px"] and o["closed"] is True                                          # 다 접힌 뒤에 hidden
    assert o["flip"] == [3, 1, False] and o["flipped"] is True                                                      # 여는 중 다시 누르면 그 자리에서 되돌림
    assert o["reduced"] == [False, 3] and o["reducedClose"] == [True, 3]


# ── 3. 차트 봉 전환 진행 막대 ─────────────────────────────────────────────────
CHART_JS = r"""
const src = require('fs').readFileSync('static/js/main.js', 'utf8'), a = src.indexOf('let _chartReqSeq = 0;'), b = src.indexOf('// 한글 등 종목명이 입력되면');
const log = [], card = { busy: null, setAttribute(k, v) { this.busy = v; }, removeAttribute() { this.busy = null; } }, result = { hidden: false, classList: { contains: () => result.hidden } };
const document = { querySelectorAll: () => [], querySelector: () => card, getElementById: (i) => (i === 'result' ? result : null) };
let currentInterval = '1d', chartData, ticker = 'NVDA'; const _inputTicker = () => ticker, showError = (m) => log.push(m), renderCharts = (c) => log.push(c);
const waits = []; const fetch = () => new Promise((ok, no) => waits.push({ ok, no })); const res = (chart, code = 200) => ({ ok: code === 200, json: async () => ({ chart, error: '오류' }) });
const tick = () => new Promise((r) => setImmediate(() => setImmediate(r))); eval(src.slice(a, b).replace(/^let /gm, 'var ') + ';globalThis.set_ = setChartInterval;');
(async () => { const o = {};
  set_('1wk'); o.start = card.busy; waits[0].ok(res('주봉')); await tick(); o.done = [card.busy, log.slice()];
  set_('1mo'); waits[1].ok(res(null, 500)); await tick(); o.fail = [card.busy, log[1]];
  set_('1wk'); waits[2].no(new Error('끊김')); await tick(); o.net = [card.busy, log[2]];
  set_('1wk'); set_('10m'); waits[3].ok(res('늦은 주봉')); await tick(); o.race = [card.busy, log.length]; waits[4].ok(res('10분')); await tick(); o.last = [card.busy, log[3]];
  set_('1wk'); result.hidden = true; set_('1d'); o.hidden = card.busy; console.log(JSON.stringify(o)); })();
"""


@need_node
def test_chart_busy_bar():
    o = _node(CHART_JS)
    assert o["start"] == "true" and o["done"] == [None, ["주봉"]]
    assert o["fail"] == [None, "오류"] and o["net"] == [None, "차트 로딩 오류: 끊김"]
    assert o["race"] == ["true", 3] and o["last"] == [None, "10분"]                  # 앞 요청이 끝나도 마지막 요청까지 표시
    assert o["hidden"] is None
    quiet = MAIN[MAIN.index("async function _quietReloadChart()"):MAIN.index("function _syncChartAfterSilent(")]
    assert "aria-busy" not in quiet                                                   # 뒤에서 조용히 다시 받을 때는 표시 없음
    assert 'class="card chart-card busy-bar"' in _read("templates", "index.html")
    assert re.search(r'\.chart-card\[aria-busy="true"\] > :is\(\.main-chart, \.sub-chart, \.chart-ohlc\) \{ opacity: 0\.7; \}', MOTION)


# ── 4. 섹터 창 가격 틱 ────────────────────────────────────────────────────────
TICK_BODY = r"""
(async () => {
  reduce = false; const o = {}, ticks = () => list.children.map((r) => [...r.p.classList.s].filter((c) => c.startsWith('sm-tick')).join());
  const arm = () => list.children.forEach((r) => { r.p.classList.s.clear(); r.p.addEventListener = (k, f, opt) => { r.end = [k, f, opt.once]; }; });
  load('2026-12-24T05:07:00Z'); res = { market_open: true, refreshing: true, live: null }; open_('semi'); await flush(); o.open = ticks(); arm();
  res = { market_open: true, refreshing: false, live: lv('2026-12-24T05:10:31Z', 96, 210) }; await tick(); o.first = ticks(); o.end = [list.children[0].end[0], list.children[0].end[2]];
  list.children[0].end[1](); list.children[1].end[1](); o.after = ticks();
  res.live = lv('2026-12-24T05:10:34Z', 96, 210); await tick(); o.same = ticks();                     // 가격이 그대로
  res.live = lv('2026-12-24T05:10:37Z', 96.2, 209); await tick(); o.tiny = ticks();                   // 화면 글자가 그대로(96원)면 표시 없음
  btns[2].onclick(); o.sort = ticks(); arm(); res.live = lv('2026-12-24T05:10:40Z', 97, 209); await tick(); o.sorted = [rows().map((r) => r[0]), ticks()];
  list.children.forEach((r) => r.p.classList.s.clear()); reduce = true; res.live = lv('2026-12-24T05:10:43Z', 99, 215); await tick(); o.reduced = [ticks(), rows().map((r) => r[1])];
  reduce = false; res.live = { ...lv('2026-12-24T05:10:46Z', null, 220) }; await tick(); o.gone = ticks(); list.children.forEach((r) => r.p.classList.s.clear()); res.live = lv('2026-12-24T05:10:49Z', 99, 220); await tick(); o.back = ticks();
  console.log(JSON.stringify(o));
})();
"""


@need_node
def test_sector_modal_price_tick():
    o = _node(SECTOR_JS[:SECTOR_JS.index("(async () => {")] + TICK_BODY)
    assert o["open"] == ["", "", ""]                                                  # 열 때는 깜빡이지 않음
    assert o["first"] == ["sm-tick-down", "sm-tick-up", ""] and o["end"] == ["animationend", True]
    assert o["after"] == ["", "", ""] and o["same"] == ["", "", ""]
    assert o["tiny"] == ["", "sm-tick-down", ""]
    assert o["sort"] == ["", "", ""]                                                  # 정렬은 줄을 새로 그림
    order, ticks = o["sorted"]
    assert ticks[order.index("A")] == "sm-tick-up" and sum(map(bool, ticks)) == 1
    assert not any(o["reduced"][0]) and "99원" in o["reduced"][1]                     # 동작 줄이기: 숫자만 바뀜
    assert o["gone"].count("sm-tick-up") == 1 and o["back"] == ["", "", ""]           # 값이 비었다가 돌아온 것은 변동이 아님
    # 창의 시장 색을 그대로 씀: 한국 #f04452/#3182f6, 미국 창은 초록/빨강 (바로 옆 등락률과 뜻이 같게)
    assert "@keyframes smTickUp { from { color: var(--sm-up); } }" in MOTION and "@keyframes smTickDown { from { color: var(--sm-dn); } }" in MOTION
    assert "#sectorModal { --sm-up: var(--up); --sm-dn: var(--down); }" in CSS and "--up: #f04452;" in CSS and "--down: #3182f6;" in CSS
    assert ".smi-price.sm-tick-up { animation: smTickUp 0.65s ease-out; }" in MOTION


# ── 5. 버튼 눌림 · 팝오버 · 샤프 안내 ─────────────────────────────────────────
def test_press_and_popovers():
    press = re.search(r":is\(([^)]*)\):active:not\(:disabled\) \{ transform: scale\(0\.97\); \}", MOTION).group(1)
    names = [x.strip() for x in press.split(",")]
    for s in (".verdict-buy-btn", ".search-btn", ".modal-close", ".sm-sort-btn", ".interval-btn", ".pm-btn", ".ar-seg-btn", ".ah-period-btn", ".sc-seg button"):
        assert s in names, s
    trans = re.search(r"\n(\.search-btn,[^{]*)\{\s*transition: ([^;]*);", MOTION)
    assert [x.strip() for x in trans.group(1).split(",")] == names and "transform 120ms ease-out" in trans.group(2)
    assert re.search(r"\.lead-popover:not\(\[hidden\]\), \.si-pop:not\(\[hidden\]\), \.ct-drawer:not\(\[hidden\]\) \{ animation: ui-pop-in 150ms var\(--ease-ui\); \}", MOTION)
    assert "@keyframes ui-pop-in { from { opacity: 0; transform: scale(0.96) translateY(var(--pop-dy, -4px)); } }" in MOTION
    assert MAIN.count("pop.style.transformOrigin = ") == 2


def test_sharpe_tip_matches_server():
    """안내 문구의 최소 기록 수 = 서버 계산 조건(하루 수익률 14개 = 기록 15일치)."""
    need = int(re.search(r"if len\(rets\) >= (\d+):", _read("services", "arena_api.py")).group(1)) + 1
    assert f"const SHARPE_TIP = '매일 아침 총자산 기록이 {need}일치 쌓이면 계산됩니다';" in ARENA and "거래일 5일" not in ARENA
    assert "h === '샤프' ? sharpeHead() : h" in ARENA and "class: 'ar-th-tip', title: SHARPE_TIP" in ARENA and "innerHTML" not in ARENA


# ── 6. transition: all 정리 · 동작 줄이기 · 공통 규칙 ─────────────────────────
def test_no_transition_all():
    files = [os.path.join("static", "css", "style.css")] + [os.path.relpath(f, ROOT) for d in ("static/js/*.js", "templates/*.html") for f in glob.glob(os.path.join(ROOT, d))]
    for f in files:
        s = _read(f)
        assert not re.search(r"transition(?:-property)?\s*:\s*(?:all\b|[\d.]+m?s)", s), f        # 속성 이름을 뺀 줄임 표기도 all 과 같다


def test_reduced_motion_covers_everything():
    assert BLOCK.count("@media") == 1 and "gradient" not in BLOCK
    for s in (".tab-ind", ".fold-chev", ".tr-chev", ".vc-details > summary svg", ".vl-more", ".chart-card > *"):
        assert s in REDUCED.split("{ transition: none; }")[0], s
    for s in (f":is({FOLDS})::details-content {{ transition: none; }}", f":is({FOLDS})[open] > :not(summary) {{ animation: none; }}",
              ".smi-price.sm-tick-up, .smi-price.sm-tick-down { animation: none; }", ":active:not(:disabled) { transform: none; }",
              ".lead-popover:not([hidden]), .si-pop:not([hidden]), .ct-drawer:not([hidden]) { animation: none; }"):
        assert s in REDUCED, s
    press = re.findall(r":is\(([^)]*)\):active", BLOCK)
    assert len(press) == 2 and re.sub(r"\s+", " ", press[0]) == re.sub(r"\s+", " ", press[1])
    assert "reduced() || !panel.animate" in UI


def test_versions():
    # ui.js 는 다섯 화면 모두, 그 화면의 본체 스크립트보다 먼저 (번호는 아래 한 곳에서만 확인)
    own = {"index.html": "main.js", "screener.html": "screener.js", "ai_bots.html": "ai_bots.js", "portfolio.html": "portfolio.js", "trading.html": "trading.js"}
    vers = set()
    for page, js in own.items():
        h = _read("templates", page)
        order = re.findall(r'<script src="/static/js/([\w.]+)\?v=(\d+)"></script>', h)
        names = [n for n, _ in order]
        assert names.count("ui.js") == 1 and names.index("ui.js") < names.index(js), page
        vers.add((re.search(r"style\.css\?v=(\d+)", h).group(1), dict(order)["ui.js"]))
    assert vers == {("260", "2")}
    assert "CACHE_VERSION = 'sa-v284'" in _read("static", "service-worker.js")
    assert '"arena"' not in MAIN and "'arena'" not in MAIN


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
