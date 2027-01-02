"""sa-v307 홈 섹터맵 '테마' 버블맵 — 최대 14개 · 크기 식 · 3종 링 · 문구 · 테마 창 부제 (네트워크 없음).

실행:  python tests/test_theme_bubbles_sa307.py      (저장소 루트에서 · pytest 도 가능)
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


def _read(*p):
    with open(os.path.join(ROOT, *p), encoding="utf-8") as f:
        return f.read()


JS, CSS = _read("static", "js", "main.js"), _read("static", "css", "style.css")
SRC = JS[JS.index("const _HM_PAL = {"):JS.index("function renderSectorMap(d) {")] + JS[JS.index("const _bubFill = "):JS.index("document.addEventListener('click', (e) => {\n  const g = e.target.closest && e.target.closest('#mdHeatmap .hm-bub');")] \
    + JS[JS.index("function openThemeDrill(id) {"):JS.index("let _smResize")]

HARNESS = r"""
const els = {}, mk = () => ({ dataset: {}, innerHTML: '', title: '', textContent: '', style: {}, classList: { remove() {} }, querySelectorAll: () => [] });
const document = { getElementById: (id) => els[id] || (els[id] = mk()), createElementNS: mk };
const fmtPct = (v) => (v >= 0 ? '+' : '') + v.toFixed(2) + '%', escapeHtmlMain = (s) => String(s), _fitHint = () => {}, _smStop = () => {}, _smSetMkt = () => {}, _renderSectorMembers = () => {};
let _sectorMapData = null, _sectorSort = 'up';
""" + SRC + r"""
const T = (i, c, o) => ({ id: 't' + i, name: '테마' + i, change_pct: c, total_count: 5, adv_count: 3, members: [{ ticker: 'A', change_pct: 1 }, { ticker: 'B', change_pct: -1 }], ...o });
const draw = (themes, extra) => { const el = mk(), d = { market: 'US', themes, leading_themes: [], ...extra }; renderThemeBubbles(d, el, 680, 400);
  const g = [...el.innerHTML.matchAll(/<g class="hm-bub"[\s\S]*?<\/g>/g)].map((m) => m[0]);
  return { d, hint: els.mdHeatmapHint.innerHTML, title: els.mdHeatmapHint.title, n: g.length, html: el.innerHTML, by: Object.fromEntries(g.map((x) => [x.match(/data-theme="([^"]+)"/)[1], x])) }; };
const shape = (g) => ({ rings: [...g.matchAll(/class="hm-bub-(\w+)-ring"[^>]* r="([\d.]+)"/g)].map((m) => [m[1], +m[2]]), fill: +g.match(/hm-bub-fill"[^>]* r="([\d.]+)"/)[1], tag: g.includes('>자동</text>') });
const o = {};
// 고정 24개(등락률 0.1 ~ 2.4, 하나는 값 없음), 20일 주도는 등락률이 가장 작은 t0
const fx = [...Array(24)].map((_, i) => T(i, i === 23 ? null : (i % 2 ? -1 : 1) * (i + 1) / 10));
{ const r = draw(fx, { theme_pool_count: 24, leading_themes: [{ id: 't0', rank: 1, ret20: 5 }] }); o.plain = [r.n, Object.keys(r.by).sort(), r.hint, r.title, shape(r.by.t0).rings.map((x) => x[0]), r.html.includes('자동')]; }
{ const au = [1, 9, 5].map((c, i) => T('a' + i, c, { is_auto: true })); const r = draw([...fx, ...au], { theme_pool_count: 24 }); o.auto = [r.n, ['ta0', 'ta1', 'ta2'].map((k) => k in r.by), r.hint, shape(r.by.ta1)]; }
{ const f = { is_hot_news: true, buzz_ratio: 3 }, L = { leading_themes: [{ id: 'tx', rank: 1, ret20: 5 }] };
  const one = (p, lead) => shape(draw([T('x', 5, p)], lead ? L : {}).by.tx);
  o.rings = [one({}, 0), one({}, 1), one(f, 0), one({ is_auto: true }, 0), one(f, 1), one({ ...f, is_auto: true }, 1)]; }
{ const c = [0, 2, 5, 10, 20], r = draw(c.map((v, i) => T(i, v))), f = (i) => shape(r.by['t' + i]).fill; o.size = c.map((v, i) => f(i) / f(4)); o.empty = draw([]).html.includes('모으는 중'); }
o.small = (() => { const r = draw([...Array(12)].map((_, i) => T(i, 15)).concat(T('z', 0, { is_auto: true }))); const s = shape(r.by.tz); return [s.fill < 26, s.tag]; })();
{ const d = { market: 'KR', themes: [T(1, 2), T(2, 2, { is_auto: true })], leading_themes: [] }; _sectorMapData = d; o.drill = ['t1', 't2'].map((id) => { openThemeDrill(id); return els.sectorModalDesc.innerHTML.match(/sm-basis">([^<]+)</)[1]; }); }
console.log(JSON.stringify(o));
"""


@pytest.fixture(scope="module")
def out():
    r = subprocess.run(["node", "-e", HARNESS], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-2000:]
    return json.loads(r.stdout)


@need_node
def test_pick_and_hint(out):
    n, ids, hint, title, rings, has_auto = out["plain"]
    # 고정 24개 중 12개: 20일 주도(t0)는 등락률이 작아도 들어가고, 나머지는 |등락률| 큰 순 (값 없는 t23 은 빠짐)
    assert n == 12 and sorted(ids) == sorted(["t0", *(f"t{i}" for i in range(12, 23))]) and rings == ["lead"]
    assert "풀 24개 중 12개 · " in hint and "자동" not in hint and not has_auto and title.startswith("세부 테마 풀 24개 중 12개 · ")
    assert '상승 <span class="up">7</span> · 하락 <span class="down">5</span>' in hint             # 보이는 12개 기준
    assert hint.count("var(--bub-gold)") == 2 and "#fbbf24" not in hint
    n, shown, hint, shape = out["auto"]
    assert n == 14 and shown == [False, True, True]                                    # 자동은 큰 것 2개까지
    assert "풀 24개 중 12개 + 자동 2개 · " in hint and "hm-auto-legend" in hint and "stroke-dasharray" in hint
    assert shape["rings"][0][0] == "auto" and shape["tag"] is True
    assert out["empty"] is True and out["small"] == [True, False]                      # 작은 원에는 '자동' 글자 없음


@need_node
def test_ring_order_and_size(out):
    plain, lead, news, auto, lead_news, all3 = out["rings"]
    r = plain["fill"]
    names = lambda s: [x[0] for x in s["rings"]]
    assert names(plain) == [] and names(lead) == ["lead"] and names(news) == ["news"] and names(auto) == ["auto"]
    assert names(lead_news) == ["lead", "news"] and names(all3) == ["lead", "auto", "news"]
    wide = {"lead": 2, "auto": 1.5, "news": 1.5}
    for s in (lead, news, auto, lead_news, all3):                                      # 바깥으로 안 나가고 서로 겹치지 않음
        edge = r
        for k, c in s["rings"]:
            assert c + wide[k] / 2 <= edge + 0.11, (k, c, edge)
            edge = c - wide[k] / 2
        assert s["fill"] + 0.5 < edge
    assert [round(r - s["fill"], 1) for s in (lead, lead_news, all3)] == [4, 6, 8.6]
    # 크기 식: 상한 15% · 최소 0.34 (원 사이 틈을 빼고 그리므로 비율은 그대로)
    want = [0.34 + 0.66 * (min(c, 15) / 15) ** 0.72 for c in (0, 2, 5, 10, 20)]
    assert all(abs(a - b) < 0.01 for a, b in zip(out["size"], want)), (out["size"], want)
    assert 2.9 < 1 / out["size"][0] < 3.0


@need_node
def test_drill_subtitle(out):
    assert out["drill"][0].startswith("세부 테마 대표주 2종목 ") and out["drill"][1].startswith("자동 포착 세부업종 2종목 ")


def test_css_and_versions():
    root = CSS[CSS.index("  --bg: #0b0e14;"):]
    root = root[:root.index("\n}")]
    for s in ("--bub-gold: rgba(251,191,36,0.92);", "--bub-auto: #38bdf8;", "--bub-news: rgba(241,245,249,0.82);"):
        assert s in root, s
    for s in (".hm-bub .hm-bub-lead-ring { stroke: var(--bub-gold); stroke-width: 2; }", ".hm-bub .hm-bub-news-ring { stroke: var(--bub-news); stroke-width: 1.5;"):
        assert s in CSS, s
    assert re.search(r"\.hm-bub-auto-ring \{ stroke: var\(--bub-auto\); stroke-width: 1\.5; stroke-dasharray: 4 3; \}", CSS) and "hm-bub-ring" not in CSS + JS
    assert ver(_read("templates", "index.html"), "main.js") >= 188 and ver(_read("templates", "index.html"), "style.css") >= 269
    assert sw_ver(_read("static", "service-worker.js")) >= 307


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
