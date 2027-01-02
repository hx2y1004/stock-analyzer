"""sa-v306 라이트 모드 바탕 (sa-v309 부터 켜짐) — 켜고 끄는 한 곳 · 첫 그리기 · theme.js · 테마 버튼 · 색 변수 (네트워크 없음).

실행:  python tests/test_theme_sa306.py      (저장소 루트에서 · pytest 도 가능)
"""
import json
import os
import re
import shutil
import subprocess

import pytest

from asset_ver import sw_ver, ver

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
need_node = pytest.mark.skipif(not shutil.which("node"), reason="node 없음")
PAGES = ("index", "screener", "portfolio", "trading", "ai_bots")


def _read(*p):
    with open(os.path.join(ROOT, *p), encoding="utf-8") as f:
        return f.read()


CSS, GLASS, BOOT, JS = _read("static", "css", "style.css"), _read("static", "css", "nav_glass.css"), _read("templates", "_theme_boot.html"), _read("static", "js", "theme.js")
LIGHT = CSS[CSS.index('--bg: #f2f4f6'):]
LIGHT = LIGHT[:LIGHT.index("\n}")]
DARK = CSS[CSS.index("  --bg: #0b0e14;"):]
DARK = DARK[:DARK.index("\n}")]


# ── 1. 켜고 끄는 곳은 하나 · 화면 연결 ──────────────────────────────────────
def test_single_switch_and_wiring():
    assert len(re.findall(r"window\.SA_LIGHT_ENABLED = (?:true|false);", BOOT)) == 1      # 다시 끄려면 이 줄만 false 로
    for f in ("static/js/theme.js", "static/js/notify.js", *(f"templates/{t}.html" for t in PAGES)):
        assert not re.search(r"SA_LIGHT_ENABLED = ", _read(f)), f
    for t in PAGES:
        h = _read("templates", f"{t}.html")
        assert h.count("{% include '_theme_boot.html' %}") == 1 and "theme-color" not in h, t
        assert h.index("_theme_boot.html") < h.index("/static/css/style.css?v=") < h.index("/static/js/theme.js?v=") < h.index("/static/js/notify.js?v="), t
        assert ver(h, "style.css") >= 268 and ver(h, "nav_glass.css") >= 4 and ver(h, "theme.js") >= 1 and ver(h, "notify.js") >= 21, t
    assert sw_ver(_read("static", "service-worker.js")) >= 306


# ── 2. 첫 그리기 · theme.js ─────────────────────────────────────────────────
HARNESS = r"""
const fs = require('fs'), vm = require('vm');
const boot = fs.readFileSync('templates/_theme_boot.html', 'utf8').match(/<script>([\s\S]*?)<\/script>/)[1];
const js = fs.readFileSync('static/js/theme.js', 'utf8');
function run({ on, stored = null, osDark = true, block = false, reduced = false, vt = true, oldMq = false }) {
  const store = stored === null ? {} : { sa_theme: stored }, L = {}, W = {}, log = [], attrs = {};
  const meta = { c: '#0b0e14', setAttribute(k, v) { this.c = v; } };
  const key = (k) => k.replace(/^data-/, '').replace(/-(.)/g, (_, c) => c.toUpperCase());
  const ds = {}, root = { dataset: ds, setAttribute(k, v) { ds[key(k)] = v; } };
  const btn = (k) => ({ dataset: { themeSet: k }, setAttribute(a, v) { this[a] = v; } });
  const seg = ['system', 'light', 'dark'].map(btn), group = { dataset: {}, querySelectorAll: () => seg };
  const cyc = { dataset: {}, setAttribute(a, v) { this[a] = v; } };
  const mq = { matches: osDark, addEventListener(k, f) { this.f = f; } };
  if (oldMq) { delete mq.addEventListener; mq.addListener = (f) => { mq.old = f; }; }
  const ls = { getItem(k) { if (block) throw new Error('x'); return k in store ? store[k] : null; }, setItem(k, v) { if (block) throw new Error('x'); store[k] = v; } };
  const document = { documentElement: root, readyState: 'complete', hidden: false, querySelector: () => meta,
    querySelectorAll: (q) => (q === '.pd-theme' ? [group] : q === '.theme-cycle' ? [cyc] : []), addEventListener(k, f) { L[k] = f; } };
  if (vt) document.startViewTransition = (f) => { log.push('vt:' + ('themeVt' in ds)); const r = f(); log.push('ret:' + typeof r); const p = Promise.resolve(); return { ready: p, finished: p }; };
  const window = { addEventListener(k, f) { W[k] = f; }, dispatchEvent(e) { log.push(e.type + ':' + e.detail.pref + ':' + e.detail.theme + ':' + ds.colorMode + ':' + meta.c); } };
  window.matchMedia = (q) => (q.includes('reduced') ? { matches: reduced } : mq);
  const ctx = vm.createContext({ window, document, localStorage: ls, matchMedia: window.matchMedia, CustomEvent: class { constructor(t, o) { this.type = t; this.detail = o.detail; } }, Promise });
  vm.runInContext(boot.replace(/SA_LIGHT_ENABLED = (true|false)/, 'SA_LIGHT_ENABLED = ' + on), ctx);
  const first = [ds.colorMode, ds.themePref ?? null, meta.c];
  vm.runInContext(js, ctx);
  return { first, ds, meta, log, store, seg, group, cyc, mq, W, T: window.SATheme, click: (b) => L.click({ target: { closest: () => b } }),
    state: () => [window.SATheme.getPreference(), window.SATheme.getResolved(), window.SATheme.isLight(), ds.colorMode, meta.c] };
}
(async () => {
  const o = {};
  { const r = run({ on: false, stored: 'light', osDark: false }); r.T.set('light'); r.click(r.seg[1]); r.W.storage({ key: 'sa_theme' }); r.mq.f();
    o.off = [r.first, r.state(), r.log, r.store.sa_theme]; }
  o.boot = [['light', true], ['dark', false], [null, true], [null, false], ['zzz', false]].map(([stored, osDark]) => run({ on: true, stored, osDark }).first);
  { const r = run({ on: true, stored: 'light', block: true, osDark: false }); const a = r.state(); r.T.set('light'); o.block = [r.first, a, r.state(), r.log]; }
  { const r = run({ on: true, stored: 'dark' }); r.T.set('dark'); r.T.set('zzz'); const none = r.log.length; r.T.set('light'); await 0; await 0; await 0;
    o.set = [none, r.log.slice(), r.store.sa_theme, r.state(), r.seg.map((b) => b['aria-checked']), r.group.dataset.pref, r.ds.themePref, 'themeVt' in r.ds, r.cyc['aria-label']];
    r.log.length = 0; r.store.sa_theme = 'dark'; r.W.storage({ key: 'other' }); r.W.storage({ key: 'sa_theme' }); o.tab = r.log.slice();
    r.log.length = 0; r.click(r.cyc); await 0; o.cycle = [r.store.sa_theme, r.log.slice()]; r.log.length = 0; r.mq.matches = false; r.mq.f(); r.mq.f(); o.os = r.log.slice(); }
  { const r = run({ on: true, stored: 'dark' }); r.store.sa_theme = 'light'; r.W.pageshow({ persisted: false }); const none = r.log.length; r.W.pageshow({ persisted: true }); r.W.pageshow({ persisted: true }); o.back = [none, r.log]; }
  { const r = run({ on: true, osDark: false, oldMq: true }); r.mq.matches = true; r.mq.old(); o.oldMq = r.log; }
  o.still = [{ reduced: true }, { vt: false }].map((x) => { const r = run({ on: true, stored: 'dark', ...x }); r.T.set('light'); return r.log; });
  { const r = run({ on: true, stored: 'dark' }); r.T.set('light', { animate: false }); o.noanim = r.log; }
  console.log(JSON.stringify(o));
})();
"""


@need_node
def test_boot_and_theme_js():
    r = subprocess.run(["node", "-e", HARNESS], capture_output=True, text=True, timeout=30, cwd=ROOT)
    assert r.returncode == 0, r.stderr
    o = json.loads(r.stdout)
    dark, light = ["dark", "#0b0e14"], ["light", "#ffffff"]
    # 꺼짐: 저장된 값 · 기기 설정 · 버튼 · 다른 탭 모두 무시하고 다크, 테마 버튼용 속성도 없음
    assert o["off"] == [["dark", None, "#0b0e14"], ["dark", "dark", False, *dark], [], "light"]
    # 켬: 저장된 값 → 없으면 기기 설정
    assert o["boot"] == [["light", "light", "#ffffff"], ["dark", "dark", "#0b0e14"], ["dark", "system", "#0b0e14"], ["light", "system", "#ffffff"], ["light", "system", "#ffffff"]]
    # 저장소를 못 쓰면 다크로 시작, 고르면 그 화면에서는 바뀜
    assert o["block"][0][0] == "dark" and o["block"][1] == ["dark", "dark", False, *dark] and o["block"][2] == ["light", "light", True, *light]
    none, log, saved, state, checked, pref, root_pref, vt_left, label = o["set"]
    assert none == 0 and saved == "light" and state == ["light", "light", True, *light]                     # 같은 값 · 모르는 값은 무시
    assert log == ["vt:true", "sa:themechange:light:light:light:#ffffff", "ret:undefined"] and vt_left is False
    assert checked == ["false", "true", "false"] and pref == root_pref == "light" and "라이트" in label and "다크" in label
    assert o["tab"] == ["sa:themechange:dark:dark:dark:#0b0e14"]                                            # 다른 탭: 움직임 없이
    assert o["cycle"] == ["system", ["sa:themechange:system:dark:dark:#0b0e14"]]                            # 보이는 색이 같으면 전환 없음
    assert o["os"] == ["sa:themechange:system:light:light:#ffffff"]
    assert o["back"] == [0, ["sa:themechange:light:light:light:#ffffff"]]                                   # 뒤로 가기로 되살아난 화면만 다시 맞춤
    assert o["oldMq"] == ["sa:themechange:system:dark:dark:#0b0e14"]                                        # 예전 iOS 의 addListener
    one = ["sa:themechange:light:light:light:#ffffff"]
    assert o["still"] == [one, one] and o["noanim"] == one
    assert "requestAnimationFrame(" not in JS                                          # 전환 콜백에서 기다리면 4초 멈춘다


# ── 3. 버튼 마크업 (서버 = notify.js) · CSS ─────────────────────────────────
def _norm(s):
    return re.sub(r">\s+<", "><", s).strip()


@need_node
def test_profile_markup_matches_server():
    nj, auth = _read("static", "js", "notify.js"), _read("templates", "_auth_area.html")
    a = nj.index("  const THEMES = ["); fn = nj[a:nj.index("  function profileHTML(u) {")]
    code = "const S = {}; const localStorage = { getItem: () => { if (S.x) throw 1; return S.v; } }, window = {};" + fn + \
        "const o = [themeHTML()]; S.v = 'dark'; o.push(themeHTML()); S.x = 1; o.push(themeHTML()); console.log(JSON.stringify(o));"
    o = json.loads(subprocess.run(["node", "-e", code], capture_output=True, text=True, timeout=30, check=True).stdout)
    b = auth.index('<div class="pd-theme"')
    assert _norm(o[0]) == _norm(auth[b:auth.index('<button type="button" class="pd-item" role="menuitem"')])
    for h, k in ((o[1], "dark"), (o[2], "dark")):
        assert f'data-pref="{k}"' in h and re.findall(r'aria-checked="true" data-theme-set="(\w+)"', h) == [k]
    assert "data-act" not in o[0] and "${themeHTML()}" in nj                           # 눌러도 메뉴가 닫히지 않음
    assert '[role^="menuitem"]' in nj and "getClientRects().length" in nj and "'ArrowLeft'" in nj
    assert auth.index('class="theme-cycle"') < auth.index('id="authArea"')             # 로그인 상태로 다시 그려도 남는 자리


def test_css():
    assert ":root { color-scheme: dark; }" in CSS and ':root[data-color-mode="light"] { color-scheme: light; }' in CSS
    for s in ("--up: #f04452;", "--down: #3182f6;", "--accent: #3b82f6;", "--accent-bg: #3b82f6;", "--surface-raised: var(--bg3);", "--scroll-thumb: rgba(148, 163, 184, 0.24);",
              "--pos: #34d399;", "--neg: #f87171;", "--warn: #fbbf24;", "--info: #60a5fa;", "--teal: #14b8a6;", "--ink: 255, 255, 255;"):
        assert s in DARK, s
    for s in ("--overlay", "--stage-bg", "--shadow-raised"):
        assert s not in DARK and f"{s}:" in LIGHT and f"var({s}, " in CSS, s            # 다크는 각 자리의 예전 값 그대로
    for s in ("--bg: #f2f4f6;", "--bg2: #ffffff;", "--text3: #6b7684;", "--accent: #1b64da;", "--accent-bg: #3182f6;", "--up: #d11a3d;", "--down: #2563eb;",
              "--pos: #047857;", "--neg: #b91c1c;", "--warn: #b45309;", "--info: #1d4ed8;", "--teal: #0f766e;", "--ink: 15, 23, 42;"):
        assert s in LIGHT, s
    assert ".pd-theme, .theme-cycle { display: none; }" in CSS and "html[data-theme-pref] .pd-theme { display: block;" in CSS
    assert "width: calc((100% - 6px) / 3);" in CSS and "transform 220ms cubic-bezier(0.32, 0.72, 0, 1)" in CSS and ".pd-theme-pill { transition: none; }" in CSS
    assert "html[data-theme-pref] .header-right:has(.profile-menu) .theme-cycle { display: none; }" in CSS
    assert "html[data-theme-vt]::view-transition-old(root)" in CSS and "animation-duration: 240ms" in CSS and "animation-duration: 0.01ms" in CSS
    assert not re.search(r"(?<!\])::view-transition", CSS)                             # 메뉴 이동 전환 속도(nav_glass.css)는 그대로
    g = GLASS[GLASS.index(':root[data-color-mode="light"]'):]
    assert "--glass-bg: rgba(255, 255, 255, 0.88);" in g and "--glass-blur: blur(16px);" in g and "rgba(20, 25, 35, 0.94)" in GLASS
    # 글자색에는 밝은 강조색을 직접 적지 않는다 (섹터맵 칸 · 버블 제외)
    body = re.sub(r"/\*.*?\*/", "", CSS, flags=re.S)
    left = re.findall(r"(?<![\w-])color:\s*(#(?:34d399|fbbf24|f87171|60a5fa|f59e0b|2dd4bf|22c55e|4ade80|fcd34d|ff7b72|6ea4f7|a78bfa|38bdf8|f04452|3182f6)\b)", body, re.I)
    assert left == []


if __name__ == "__main__":
    for k, v in list(globals().items()):
        if k.startswith("test_"):
            v()
    print("ok")
