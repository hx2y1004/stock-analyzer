"""sa-v300 유리 내비게이션: 하단 플로팅 독 · 헤더 확장 검색 · 좌우 밀기 (네트워크 없음).

실제 터치 · 폭별 배치 · 화면 전환은 Playwright 로 따로 확인했고, 여기서는 다섯 화면의 마크업, 판정 식, 파일 규칙을 본다.
"""
import json
import os
import re
import shutil
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
for _k in ("BOT_SCHEDULER", "SECTORMAP_SCHEDULER", "SCREENER_SCHEDULER", "TRENDS_SCHEDULER", "DISCLOSURES_ENABLED", "ARENA_SCHEDULER"):
    os.environ.setdefault(_k, "0")

TABS = [("/", "홈"), ("/screener", "발굴"), ("/ai-bots", "AI 봇"), ("/trading", "모의투자"), ("/portfolio", "내 자산")]
PAGES = ("index", "screener", "ai_bots", "trading", "portfolio")
need_node = pytest.mark.skipif(not shutil.which("node"), reason="node 없음")


def _read(*p):
    with open(os.path.join(ROOT, *p), encoding="utf-8") as f:
        return f.read()


CSS, JS = _read("static", "css", "nav_glass.css"), _read("static", "js", "nav_glass.js")
RULES = re.sub(r"/\*.*?\*/", "", CSS, flags=re.S)


@pytest.fixture(scope="module")
def client():
    import app as A
    return A.app.test_client()


def _dock(html):
    return re.search(r'<nav class="sa-glass-dock".*?</nav>', html, re.S).group(0)


@pytest.mark.parametrize("path,name", TABS + [("/stock/AAPL", "홈")])
def test_dock_on_every_page(client, path, name):
    html = client.get(path).get_data(as_text=True)
    assert html.count('class="sa-glass-dock"') == 1
    links = re.findall(r'<a href="([^"]+)" class="sa-dock-link( active)?"( aria-current="page")?>.*?<span class="sa-dock-label">([^<]+)</span></a>', _dock(html), re.S)
    assert [(u, n) for u, _, _, n in links] == TABS                                     # 순서 · 주소 · 이름
    assert [n for _, on, cur, n in links if on and cur] == [name]                       # 지금 화면 하나만
    assert f"--sa-i: {[n for _, n in TABS].index(name)}" in _dock(html)
    # 넓은 화면의 상단 메뉴도 같은 다섯 개
    top = re.search(r'<nav class="nav".*?</nav>', html, re.S).group(0)
    assert re.findall(r'href="([^"]+)"[^>]*>([^<]+)<', top) == TABS


@pytest.mark.parametrize("path", [p for p, _ in TABS])
def test_header_search_on_every_page(client, path):
    html = client.get(path).get_data(as_text=True)
    head = re.search(r'<header class="header">.*?</header>', html, re.S).group(0)
    assert re.search(r'<button type="button" id="hsOpen"[^>]*aria-label="종목 검색"[^>]*aria-expanded="false"', head)
    assert re.search(r'<form id="hsForm"[^>]*role="search"[^>]*hidden>', head)
    assert 'placeholder="종목명 · 티커 검색..."' in head and ">취소</button>" in head
    assert 'id="hsPanel"' not in head and html.count('id="hsPanel"') == 1               # 헤더의 흐림에 막히지 않게 헤더 밖
    ids = re.findall(r'\bid="((?:hs|sa)[A-Z]\w*)"', html)
    assert len(ids) == len(set(ids))


def test_home_search_box_kept(client):
    html = client.get("/").get_data(as_text=True)
    assert 'class="search-section"' in html and 'id="tickerInput"' in html and 'id="autocompleteList"' in html


def test_files_and_versions():
    for t in PAGES:
        s = _read("templates", f"{t}.html")
        css, glass, js, body = (s.index(x) for x in ("/static/css/style.css?v=", "/static/css/nav_glass.css?v=1", "/static/js/nav_glass.js?v=1", "<body"))
        assert css < glass < js < body                                                  # 덮어쓰는 순서 · 첫 화면 전에 실행
    sw = _read("static", "service-worker.js")
    assert int(re.search(r"CACHE_VERSION = 'sa-v(\d+)'", sw).group(1)) >= 300
    assert "url.pathname.startsWith('/static/css/')" in sw                              # 새 CSS 도 배포 즉시 반영
    assert "arena" not in JS


def test_css_rules():
    assert "gradient" not in CSS and "transition: all" not in CSS
    assert set(re.findall(r"@media \(([^)]*width[^)]*)\)", RULES)) == {"max-width: 900px", "min-width: 901px"}
    assert "rgba(20, 25, 35, 0.94)" in RULES and "color-mix(in oklab, #141923 74%, transparent)" in RULES
    assert "blur(22px) saturate(165%)" in RULES and "max(14px, env(safe-area-inset-bottom" in RULES
    assert "linear(0," in RULES and "cubic-bezier(0.34, 1.36, 0.5, 1)" in RULES
    small = RULES[RULES.index("@media (max-width: 900px)"):RULES.index("@media (min-width: 901px)")]
    assert re.search(r"body \{ padding-bottom: calc\(var\(--dock-b\) \+ var\(--dock-h\)", small)
    for sel in (".sc-basket", ".sc-toast", ".tr-toast", ".ar-toast", ".badge-toast"):    # 아래에 붙는 것들은 독 위로
        assert sel in small, sel
    assert re.search(r"@media \(prefers-reduced-motion: reduce\) \{\s*@view-transition \{ navigation: none; \}", RULES)
    assert "@media (forced-colors: active)" in RULES


def _node(expr):
    code = ("global.window={addEventListener(){}};global.document={documentElement:{},readyState:'loading',addEventListener(){}};"
            "global.location={pathname:'/'};require(%s);const r=window.SANav.rules;console.log(JSON.stringify(%s))"
            % (json.dumps(os.path.join(ROOT, "static", "js", "nav_glass.js")), expr))
    out = subprocess.run(["node", "-e", code], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


@need_node
def test_swipe_rules():
    assert _node("[r.axis(5,2), r.axis(30,10), r.axis(-30,24), r.axis(-31,24), r.axis(4,-20)]") == [None, "h", "v", "h", "v"]
    # 390px 폭: 22% = 85.8px, 또는 48px 넘게 0.35px/ms 이상. 빠르게 되돌리며 놓으면 취소
    assert _node("[r.commit(-86,0,390), r.commit(-85,-0.2,390), r.commit(60,0.35,390), r.commit(60,0.34,390), r.commit(48,2,390), r.commit(-200,0.5,390)]") \
        == [True, False, True, False, False, False]
    assert _node("[r.speed(60,0.2,0.4), r.speed(60,0.5,0.4), r.speed(60,-0.1,0.4)]") == [0.4, 0.5, -0.1]
    assert _node("window.SANav.TABS") == [p for p, _ in TABS]


@need_node
def test_dock_compact_rules():
    walk = "(()=>{let on=false,last=0;return %s.map((y)=>{on=r.compact(on,last,y);last=y;return on})})()"
    assert _node(walk % "[0,40,49,60,400,402,380,500,20,30]") == [False, False, True, True, True, True, False, True, False, False]


def test_swipe_leaves_inner_gestures_alone():
    skip = re.search(r"const SKIP = (.*?);", JS, re.S).group(1)
    for sel in ("canvas", ".tv-lightweight-charts", "#chartContainer", ".subtabs", ".screener-table-wrap", "table", "input", "textarea", "select", "button"):
        assert sel in skip, sel
    assert "scrollWidth > n.clientWidth + 4" in JS
    # 화면 안에 원래 있던 스와이프 두 곳과 폭 기준이 같아야 둘이 동시에 움직이지 않는다
    assert "(max-width: 640px)" in JS and "matchMedia('(max-width: 640px)')" in _read("static", "js", "main.js").split("bindMdSwipe")[1][:400]
    assert "(max-width: 767px)" in JS and "matchMedia('(max-width: 767px)')" in _read("static", "js", "screener.js").split("bindSwipe")[1][:300]
