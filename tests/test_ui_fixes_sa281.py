"""sa-v281 전 페이지 UI 결함 정리 — 아레나 로딩 표시 · 실험실 차트 여백 · 모의투자 첫 화면 · 로고 배경 · 매매 전략 색 (네트워크 없음).

실행:  python -m pytest tests/test_ui_fixes_sa281.py -q
"""
import json
import os
import re
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest
from asset_ver import sw_ver, ver

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
for _k in ("BOT_SCHEDULER", "SECTORMAP_SCHEDULER", "SCREENER_SCHEDULER", "TRENDS_SCHEDULER"):
    os.environ.setdefault(_k, "0")
os.environ.setdefault("DISCLOSURES_ENABLED", "0")
os.environ.setdefault("FLASK_SECRET_KEY", "test-only-key")

need_node = pytest.mark.skipif(not shutil.which("node"), reason="node 없음")


def _read(*p):
    with open(os.path.join(ROOT, *p), encoding="utf-8") as f:
        return f.read()


CSS = _read("static", "css", "style.css")
MAIN = _read("static", "js", "main.js")
TRADING = _read("static", "js", "trading.js")
BLOCK = CSS[CSS.index("══ sa-v281 UI 결함 정리"):CSS.index("/* ══ sa-v282 ")]


def _fn(src, name):
    return re.search(r"^(?:async )?function " + name + r"\(.*?^\}", src, re.S | re.M).group(0)


def _node(js):
    r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


# ── 1. /ai-bots ───────────────────────────────────────────────────────────────
def test_arena_busy_bar_css():
    m = re.search(r'\.busy-bar\[aria-busy="true"\]::before \{([^}]*)\}', BLOCK).group(1)          # sa-v282 부터 차트 카드와 공용
    assert "height: 2px" in m and "background: var(--accent)" in m and "top: 0" in m and "animation: ar-busy-bar" in m
    assert re.search(r'#arInspector\[aria-busy="true"\] > \* \{ opacity: 0\.65;', BLOCK)
    rm = BLOCK[BLOCK.index("@media (prefers-reduced-motion: reduce)"):]
    assert re.search(r"::before \{ width: 100%; transform: none; animation: none; \}", rm)
    assert 'class="card ar-inspector busy-bar" id="arInspector"' in _read("templates", "ai_bots.html")
    # 누른 때만 켜고 자동 갱신(silent)에서는 켜지 않는다
    arena = _read("static", "js", "arena.js")
    i = arena.index("function loadDetail(slug, silent)")
    load = arena[i:arena.index("\n  }", i)]
    quiet, click = load[:load.index("return true;")], load[load.index("return true;"):]
    assert "aria-busy" not in quiet and "setAttribute('aria-busy', 'true')" in click
    assert "removeAttribute('aria-busy')" in load


def test_lab_chart_bottom_margin():
    js = _read("static", "js", "ai_bots.js")
    m = re.search(r"rightPriceScale: \{ borderVisible: false, entireTextOnly: true, scaleMargins: \{ top: ([\d.]+), bottom: ([\d.]+) \} \}", js)
    assert m and float(m.group(2)) >= 0.14 and float(m.group(1)) + float(m.group(2)) < 0.5
    assert "lockVisibleTimeRangeOnResize:" not in js      # 숨은 탭에서 만들어진 차트의 선이 오른쪽 끝에 몰리던 원인 → 폭이 바뀔 때 fitContent (test_ui_fixes_sa283)


# ── 2. /trading ───────────────────────────────────────────────────────────────
def _render(login):
    import app as A
    user = SimpleNamespace(is_authenticated=login, name="테스트", email="", profile_image="", id=1)
    with A.app.test_request_context("/trading"):
        return A.render_template("trading.html", current_user=user)


def _tag(html, id_):
    return re.search(r"<\w+[^>]*\bid=\"" + id_ + r"\"[^>]*>", html).group(0)


def test_trading_first_paint_matches_login_state():
    on, off = _render(True), _render(False)
    for h in (on, off):
        assert "hidden" not in _tag(h, "tradingDashboard"), "대시보드 틀은 처음부터 보인다"
        assert h.lstrip("\ufeff").startswith("<!DOCTYPE html>")
        assert h.index('id="tdTabs"') < h.index('id="loginRequired"') < h.index('id="tdPanel-holdings"')
    assert '<body class="pg-trading">' in on and '<body class="pg-trading td-guest">' in off
    assert " hidden" in _tag(on, "loginRequired") and " hidden" not in _tag(off, "loginRequired")
    assert " hidden" not in _tag(on, "tdPanel-holdings") and " hidden" in _tag(off, "tdPanel-holdings")


def test_trading_summary_reserves_space():
    h = _render(True)
    card = h[h.index('id="psCard"'):h.index("</section>", h.index('id="psCard"'))]
    assert 'aria-busy="true"' in _tag(h, "psCard")
    for i in ("psTotal", "psReturn", "psCash", "psPositions", "psUnrealized", "psRealized", "psAlloc", "psStats"):
        part = card[card.index(f'id="{i}"'):]
        assert "ps-sk" in part[:part.index("</div>") if i not in ("psAlloc",) else 400], i
    assert card.count('class="ps-sk" aria-hidden="true"') == card.count("ps-sk")   # 자리 표시 글자는 읽어 주지 않음
    assert "(0개)" not in h, "불러오기 전에는 0개라고 단정하지 않는다"
    assert re.search(r"\.ps-sk \{ color: transparent !important; background: var\(--border\)", BLOCK)


@need_node
def test_trading_return_text_has_no_leading_dot():
    line = re.search(r"^  const retTxt = .*$", TRADING, re.M).group(0)
    out = _node("const o = [0, 3.456, -1.2, -0.001].map((ret) => { %s return retTxt; }); console.log(JSON.stringify(o));" % re.sub(r"//.*$", "", line))
    assert out == ["0.00%", "▲ 3.46%", "▼ 1.20%", "▼ 0.00%"]
    assert "'·'" not in _fn(TRADING, "renderSummary")


@need_node
def test_trading_failed_load_stops_skeleton():
    js = r"""
const sk = [0, 1].map(() => ({ className: 'ps-sk', textContent: 'x' })), busy = { v: true }, list = {};
globalThis.document = { querySelectorAll: () => sk, getElementById: (i) => (i === 'psCard' ? { removeAttribute: () => { busy.v = false; } } : list) };
""" + _fn(TRADING, "_summaryFailed") + "\n_summaryFailed(); console.log(JSON.stringify([sk, busy.v, list.innerHTML]));"
    sk, busy, msg = _node(js)
    assert all(s == {"className": "", "textContent": "—"} for s in sk) and busy is False and "불러오지 못했습니다" in msg
    assert "if (!dashboardData) _summaryFailed();" in _fn(TRADING, "loadDashboard")


# ── 3. 로고 ───────────────────────────────────────────────────────────────────
LOGO = r"""
let PX = null, taint = false;                       // 가짜 캔버스: PX(i) → [r, g, b, a]
globalThis.window = { SA_LOGO_TPL: 'https://logo.test/{symbol}.png' };
globalThis.sessionStorage = { getItem: () => null, setItem() {} };
globalThis.document = { createElement: () => ({ getContext: () => ({ clearRect() {}, drawImage() {},
  getImageData: (x, y, w, h) => { if (taint) throw new Error('SecurityError'); const d = []; for (let i = 0; i < w * h; i++) d.push(...PX(i)); return { data: d }; } }) }) };
""" + _read("static", "js", "logo.js") + r"""
const L = window.SALogo;
const mk = (t, w = 250) => { const c = new Set(), a = { src: 'u', crossorigin: 'anonymous' }, log = [];
  return { naturalWidth: w, dataset: { t }, removed: false, log, a, classList: { add: (x) => c.add(x) }, get cls() { return [...c].sort().join(' '); },
    hasAttribute: (k) => k in a, getAttribute: (k) => a[k], removeAttribute: (k) => { delete a[k]; }, setAttribute: (k, v) => { a[k] = v; log.push(k); }, remove() { this.removed = true; } }; };
const run = (t, px, w) => { PX = px; const i = mk(t, w); L._ok(i); return [i.cls, i.removed]; };
const part = (n, ink, bg) => (i) => (i % 100 < n ? ink : bg), CLEAR = [0, 0, 0, 0], WHITE = [255, 255, 255, 255];
"""


@need_node
def test_logo_background_choice():
    o = _node(LOGO + r"""
console.log(JSON.stringify({
  white: run('RBLX', part(60, WHITE, CLEAR)),                                       // 투명 + 흰 로고
  mixed: run('KHC', (i) => (i % 10 < 3 ? CLEAR : i % 10 < 8 ? WHITE : [200, 20, 30, 255])),   // 흰 글자 + 빨간 글자
  color: run('NVDA', part(50, [118, 185, 0, 255], CLEAR)),
  black: run('MS', part(20, [0, 0, 0, 255], CLEAR)),
  tile: run('LEN', part(8, [0, 60, 150, 255], WHITE)),                               // 흰 배경까지 칠해진 이미지
  clear: run('AAA', () => CLEAR), blankWhite: run('BBB', () => WHITE), tiny: run('CCC', () => WHITE, 1),
  failed: [...L.failed], html: window.renderStockLogo('RBLX', 'Roblox', 'md'), after: window.renderStockLogo('AAA', 'AAA', 'md') }));
""")
    assert o["white"] == ["ok on-dark", False] and o["mixed"] == ["ok on-dark", False]
    assert o["color"] == ["ok", False] and o["black"] == ["ok", False] and o["tile"] == ["ok", False]
    assert o["clear"] == ["", True] and o["blankWhite"] == ["", True] and o["tiny"] == ["", True]
    assert o["failed"] == ["AAA", "BBB", "CCC"]
    assert 'crossorigin="anonymous"' in o["html"] and "<img" not in o["after"] and ">AA<" in o["after"]


@need_node
def test_logo_without_cors_retries_once():
    o = _node(LOGO + r"""
const a = mk('RBLX'); L._fail(a); const first = [a.removed, 'crossorigin' in a.a, a.log.join()];     // 첫 실패 → CORS 없이 다시
taint = true; PX = () => WHITE; L._ok(a); const okd = [a.cls, a.removed];                            // 픽셀을 못 읽으면 예전처럼 흰 원
const b = mk('ZZZ'); L._fail(b);                                                                      // 이미 받은 로고가 있으면 진짜 없는 것
const c = mk('YYY'); L.loaded.clear(); L._fail(c); L._fail(c);                                        // 다시 받아도 실패 → 이니셜
console.log(JSON.stringify({ first, okd, b: b.removed, c: c.removed, failed: [...L.failed] }));
""")
    assert o == {"first": [False, False, "src"], "okd": ["ok", False], "b": True, "c": True, "failed": ["ZZZ", "YYY"]}


@need_node
def test_korean_logo_optional():
    o = _node(LOGO + r"""
const KR = ['005930.KS', '035720.kq', '0080G0.KS'], urls = () => KR.map((t) => L.url(t));
const off = [urls(), window.renderStockLogo('005930.KS', '삼성전자', 'sm')];
window.SA_LOGO_KR_TPL = ''; const empty = urls();
window.SA_LOGO_KR_TPL = 'https://kr.test/ticker/{symbol}?token=x&fallback=404'; const sym = urls();
const html = window.renderStockLogo('005930.KS', '삼성전자', 'sm');
window.SA_LOGO_KR_TPL = 'https://kr.test/{code}.png'; const code = urls();
const us = [L.url('NVDA'), L.url('^KS11'), L.url('7203.T')];
const white = run('035720.KQ', part(60, WHITE, CLEAR));                       // 흰 로고 → 어두운 원 (미국과 같은 판정)
const a = mk('005930.KS'); L._fail(a);                                        // 404 → 이니셜만
L.loaded.clear(); const b = mk('0080G0.KS'); L._fail(b); const retry = b.removed; L._fail(b);
console.log(JSON.stringify({ off, empty, sym, html, code, us, white, retry, gone: [a.removed, b.removed], failed: [...L.failed],
  after: [L.url('005930.KS'), window.renderStockLogo('005930.KS', '삼성전자', 'sm')] }));
""")
    assert o["off"][0] == o["empty"] == [None] * 3 and "<img" not in o["off"][1] and ">삼성<" in o["off"][1]
    assert o["sym"] == ["https://kr.test/ticker/%s?token=x&fallback=404" % t for t in ("005930.KS", "035720.KQ", "0080G0.KS")]
    assert 'src="https://kr.test/ticker/005930.KS?token=x&amp;fallback=404"' in o["html"] and 'crossorigin="anonymous"' in o["html"]
    assert o["code"] == ["https://kr.test/%s.png" % c for c in ("005930", "035720", "0080G0")]
    assert o["us"] == ["https://logo.test/NVDA.png", None, "https://logo.test/7203.T.png"]
    assert o["white"] == ["ok on-dark", False] and o["retry"] is False and o["gone"] == [True, True]
    assert o["failed"] == ["005930.KS", "0080G0.KS"]
    assert o["after"][0] is None and "<img" not in o["after"][1] and ">삼성<" in o["after"][1]


def test_korean_logo_env():
    src = _read("app.py")
    block = src[src.index("LOGO_DEV_TOKEN = os"):src.index("@app.context_processor\ndef _inject_logo_tpl")]

    def tpl(**env):
        ns = {"os": type("O", (), {"environ": env})}
        exec(block, ns)
        return ns["LOGO_KR_URL_TEMPLATE"]
    assert tpl() == "" and tpl(LOGO_DEV_TOKEN=" ") == "" and tpl(LOGO_DEV_TOKEN="sk_x") == ""
    assert tpl(LOGO_DEV_TOKEN=" pk_x ") == "https://img.logo.dev/ticker/{symbol}?token=pk_x&size=64&format=png&fallback=404"
    assert tpl(LOGO_DEV_TOKEN="pk_x", LOGO_KR_URL_TEMPLATE="https://a/{code}") == "https://a/{code}"
    for p in ("ai_bots", "index", "portfolio", "screener", "trading"):
        h = _read("templates", p + ".html")
        assert "window.SA_LOGO_KR_TPL = {{ logo_kr_url_template | tojson }};" in h and ver(h, "logo.js") >= 3, p


def test_logo_dark_colour_matches_css():
    m = re.search(r"DARK = \[(\d+), (\d+), (\d+)\]", _read("static", "js", "logo.js"))
    assert ".sa-logo img.on-dark { background: #%02x%02x%02x; }" % tuple(int(x) for x in m.groups()) in CSS
    assert "crossorigin: 'anonymous'" in _read("static", "js", "arena.js")


# ── 4. /stock/<ticker> ────────────────────────────────────────────────────────
@need_node
def test_strategy_map_colour_follows_sign():
    i = MAIN.index("function _stMap(")
    const = lambda n: re.search(r"^const " + n + r" = .*$", MAIN, re.M).group(0)
    js = "\n".join([const("_vcSign"), const("_stPct"), _fn(MAIN, "_curSym"), _fn(MAIN, "_money"), _fn(MAIN, "_stFmt"), MAIN[i:MAIN.index("\n}", i) + 2]])
    js += r"""
const M = (s) => [{ k: 'stop', v: 100 + s, name: '손절가', pct: s }, { k: 'sup', v: 97.7, name: '지지', pct: -2.3 }, { k: 'up', v: 108, name: '목표가', pct: 8 }];
const pick = (h) => [...h.matchAll(/st-lab-p([^"]*)">([^<]*)</g)].map((m) => [m[1].trim(), m[2]]);
console.log(JSON.stringify([-7, 2.4].map((s) => pick(_stMap(100, M(s), [['up', 108, 112]], false, '')))));
"""
    a, b = _node(js)
    assert sorted(a) == [["down", "-2.3%"], ["down", "-7.0%"], ["up", "+8.0%"]]
    assert ["up", "+2.4%"] in b, "매도선이 현재가 위면 빨강"


def test_strategy_colours_are_korean_style():
    assert ".st-lab-p.down { color: var(--down); }" in CSS and ".st-lab-p.up { color: var(--up); }" in CSS
    assert not re.search(r"\.st-lab-(?:stop|up) \.st-lab-p", CSS)
    assert ".st-tick-stop { background: var(--down); }" in CSS and ".st-zone-up.st-target { background: rgba(240,68,82,0.6); }" in CSS


def test_regime_off_has_single_120ma_badge():
    assert _fn(MAIN, "renderStrategy").count("v.regime") == 1               # sa-v286: 상태 칩은 추세 · 변동성뿐이라 지수 칩 하나만 남음


def test_analyst_count_does_not_wrap():
    body = _fn(MAIN, "_vlFootball")
    assert "vr.analyst.count ? `${vr.analyst.count}명` : ''] });" in body
    assert 'r.sub.filter(Boolean).map((t) => `<span class="nowrap">${t}</span>`).join(\' · \')' in body
    assert re.search(r"^\.nowrap \{ white-space: nowrap; \}$", BLOCK, re.M)


# ── 공통 규칙 ─────────────────────────────────────────────────────────────────
def test_css_rules_and_versions():
    assert "gradient" not in BLOCK
    assert re.findall(r"@media[^{]*", BLOCK) == ["@media (prefers-reduced-motion: reduce) "], "폭 기준은 @container 만"
    assert '"arena"' not in MAIN and "'arena'" not in MAIN
    pages = {p: _read("templates", p) for p in ("index.html", "screener.html", "ai_bots.html", "portfolio.html", "trading.html")}
    for p, h in pages.items():
        assert ver(h, "style.css") >= 267 and ver(h, "logo.js") >= 2, p
    assert ver(pages["index.html"], "main.js") >= 187 and ver(pages["trading.html"], "trading.js") >= 79
    assert "js/ai_bots.js" not in pages["ai_bots.html"] and ver(pages["ai_bots.html"], "arena.js") >= 19
    assert sw_ver(_read("static", "service-worker.js")) >= 305


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
