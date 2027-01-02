"""sa-v308 라이트 모드 PR 2 — 차트 · 버블 링 · 실험실 · 서브 페이지 색 (네트워크 없음, 라이트 모드는 계속 꺼 둔 상태).

실행:  python -m pytest tests/test_theme_sa308.py -q
"""
import json
import re
import subprocess

from asset_ver import sw_ver, ver
from test_chart_bb_band_sa294 import RUN, STUB
from test_theme_sa306 import BOOT, CSS, DARK, LIGHT, _read, need_node

LAB = _read("static", "css", "lab_arena.css")


def _node(src):
    p = subprocess.run(["node", "-"], input=src, capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert p.returncode == 0, p.stderr[-1500:]
    return json.loads(p.stdout)


@need_node
def test_chart_redraws_all_three_on_theme_change():
    """테마가 바뀌면 메인 · RSI · MACD 를 새 배경 · 격자로 다시 만들고, 보던 자리는 그대로."""
    fake = RUN[:RUN.index("const run = (ind)")].replace("const grids = [];", "const bgs = [], on = {}; document.documentElement = { dataset: {} }; window.addEventListener = (k, f) => { on[k] = f; }; const grids = [];")
    fake = fake.replace("grids.push([", "bgs.push(o.layout.background.color + ' ' + o.layout.textColor); grids.push([")
    out = _node(STUB + fake + _read("static", "js", "chart.js") + r"""
SAChart.state.subs = { rsi: true, macd: true };
const step = (mode) => { bgs.length = grids.length = 0; document.documentElement.dataset.colorMode = mode; on['sa:themechange'](); return [bgs.slice(), grids.map((g) => g[0]), SAChart.state.main.chart.timeScale().getVisibleLogicalRange()]; };
on['sa:themechange']();                                                 // 아직 자료가 없을 때는 아무 일도 없음
renderCharts(data); SAChart.state.main.chart.timeScale().setVisibleLogicalRange({ from: 1, to: 4 });
console.log(JSON.stringify([step('light'), step('dark')]));""")
    (lb, lg, lr), (db, dg, dr) = out
    assert lb == ["#ffffff #4e5968"] * 3 and lg == ["rgba(15,23,42,0.07)"] * 3
    assert db == ["#161b22 #8b949e"] * 3 and dg == ["rgba(255,255,255,0.03)"] * 3
    assert lr == dr == {"from": 1, "to": 4}


@need_node
def test_ink_only_darkens_in_light():
    js = _read("static", "js", "theme.js")
    fn = js[js.index("  function ink("):js.index("  window.SATheme = {")]
    o = _node("let mode = 'dark'; const resolve = () => mode, getPreference = () => '';\n" + fn + r"""
const C = ['#3b82f6', '#f59e0b', '#22c55e', '#38bdf8', '#eab308', '#94a3b8', '#fde047', '#e7e5e4', '#ffffff', '#FBBF24'], r = { dark: [C.map((c) => ink(c)), chart().text, chart({ text: 'x' }).text] };
mode = 'light'; r.src = C; r.light = C.map((c) => ink(c)); r.text = C.map((c) => ink(c, 4.5)); r.odd = ink('var(--up)'); r.chart = chart({ text: 'x' }).text; console.log(JSON.stringify(r));""")

    def ratio(h):
        v = [int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        v = [x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4 for x in v]
        return 1.05 / (0.2126 * v[0] + 0.7152 * v[1] + 0.0722 * v[2] + 0.05)
    assert o["dark"] == [o["src"], "#8b949e", "x"]
    assert o["light"][0] == "#3b82f6" and all(ratio(c) >= 3 for c in o["light"]) and all(ratio(c) >= 4.5 for c in o["text"])
    assert o["odd"] == "var(--up)" and o["chart"] == "#4e5968"


def test_bubble_and_surfaces():
    for v in ("--bub-gold: #d97706;", "--bub-auto: #0284c7;", "--bub-news: #334155;", "--bub-line: rgba(255, 255, 255, 0.55);"):
        assert v in LIGHT and v not in DARK, v
    # 라이트에만 있는 변수는 쓰는 자리마다 예전 다크 값을 같이 적는다
    use = CSS + LAB + _read("static", "js", "main.js")
    for name, dark in (("--bub-line", "rgba(255, 255, 255, 0.14)"), ("--bub-flat1", "#475569"), ("--bub-flat2", "#1e293b"), ("--hm-flat-c", "#30363d"), ("--thead", "#181E2B"),
                       ("--amber", "#f59e0b"), ("--sig-buy2", "rgba(63,185,80,0.15)"), ("--sig-sell2", "rgba(248,81,73,0.15)")):
        assert f"{name}: " in LIGHT and name not in DARK, name
        assert use.count(f"var({name}") == use.count(f"var({name}, {dark})") >= 1, name
    for css in (CSS, LAB):                                                                     # 괄호가 빠지면 그 뒤 규칙이 통째로 사라진다
        code = re.sub(r"/\*.*?\*/|'[^'\n]*'|\"[^\"\n]*\"", "", css, flags=re.S)
        assert code.count("{") == code.count("}") and not [d for d in re.split(r"[;{}]", code) if d.count("(") != d.count(")")]


def test_pages_use_shared_colors_and_stay_off():
    assert "window.SA_LIGHT_ENABLED = false;" in BOOT
    for f in ("arena", "lab_arena", "trading", "screener"):
        js = _read("static", "js", f"{f}.js")
        assert "window.SATheme.chart(" in js and "sa:themechange" in js and "textColor: '#" not in js, f
    for f in ("level", "pattern"):
        js = _read("static", "js", f"{f}.js")
        assert "dark: [" in js and "light: [" in js and "colorMode" in js, f
    assert "SATheme.ink(" in _read("static", "js", "portfolio.js") and "SATheme.ink(" in _read("static", "js", "notify.js")
    h = {t: _read("templates", f"{t}.html") for t in ("index", "screener", "portfolio", "trading", "ai_bots")}
    assert all(ver(x, "style.css") >= 270 and ver(x, "theme.js") >= 2 and ver(x, "notify.js") >= 22 for x in h.values())
    assert [ver(h["index"], n) >= v for n, v in (("main.js", 189), ("chart.js", 22), ("level.js", 3), ("pattern.js", 5))] == [True] * 4
    assert [ver(h["ai_bots"], n) >= v for n, v in (("arena.js", 20), ("lab_arena.js", 19), ("lab_arena.css", 14))] == [True] * 3
    assert ver(h["trading"], "trading.js") >= 80 and ver(h["screener"], "screener.js") >= 57 and ver(h["portfolio"], "portfolio.js") >= 6
    assert sw_ver(_read("static", "service-worker.js")) >= 308
