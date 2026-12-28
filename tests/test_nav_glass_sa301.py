"""sa-v301 홈 중복 검색 카드 정리 · 헤더 검색 빠른 선택 · 옆 메뉴 HTML 미리 받기 (네트워크 없음).

미리 받은 HTML 이 실제 이동에 쓰이는지(서비스 워커 포함)는 Chromium 으로 따로 확인했다.
"""
import json
import os
import re
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
for _k in ("BOT_SCHEDULER", "SECTORMAP_SCHEDULER", "SCREENER_SCHEDULER", "TRENDS_SCHEDULER", "DISCLOSURES_ENABLED", "ARENA_SCHEDULER"):
    os.environ.setdefault(_k, "0")

TABS = ["/", "/screener", "/ai-bots", "/trading", "/portfolio"]
QUICK = [("AAPL", "AAPL"), ("TSLA", "TSLA"), ("NVDA", "NVDA"), ("MSFT", "MSFT"), ("005930.KS", "삼성전자"), ("000660.KS", "SK하이닉스")]
SPEC = re.compile(r'<script type="speculationrules">(.*?)</script>', re.S)


def _read(*p):
    with open(os.path.join(ROOT, *p), encoding="utf-8") as f:
        return f.read()


CSS, JS = _read("static", "css", "nav_glass.css"), _read("static", "js", "nav_glass.js")
RULES = re.sub(r"/\*.*?\*/", "", CSS, flags=re.S)


@pytest.fixture(scope="module")
def client():
    import app as A
    return A.app.test_client()


@pytest.mark.parametrize("i", range(5))
def test_prefetch_rules(client, i):
    found = SPEC.findall(client.get(TABS[i]).get_data(as_text=True))
    assert len(found) == 1
    rules = json.loads(found[0])
    assert list(rules) == ["prefetch"]                                                  # prerender 는 쓰지 않는다
    near = [TABS[k] for k in (i - 1, i + 1) if 0 <= k < 5]
    got = {r["eagerness"]: r["urls"] for r in rules["prefetch"]}
    assert got == {"eager": near, "moderate": [t for t in TABS if t not in near and t != TABS[i]]}
    assert all(r["source"] == "list" for r in rules["prefetch"])


def test_prefetch_only_on_main_pages(client):
    assert not SPEC.search(client.get("/stock/AAPL").get_data(as_text=True))
    # 다른 경로의 쿼리가 붙어도 주소는 메인 메뉴 5개 그대로
    urls = [u for r in json.loads(SPEC.search(client.get("/screener?tab=screen").get_data(as_text=True)).group(1))["prefetch"] for u in r["urls"]]
    assert sorted(urls) == sorted(t for t in TABS if t != "/screener")


@pytest.mark.parametrize("path", TABS + ["/stock/AAPL"])
def test_quick_chips_in_header_search(client, path):
    html = client.get(path).get_data(as_text=True)
    panel = html[html.index('id="hsPanel"'):html.index('id="hsMsg"')]
    assert re.search(r'id="hsQuick"[^>]*aria-label="빠른 선택" hidden>', panel)
    assert re.findall(r'<a class="hs-chip" href="/stock/([^"]+)">([^<]+)</a>', panel) == QUICK


def test_quick_chips_only_when_empty():
    assert "const chips = open && !text && !input.value.trim();" in JS
    assert "quick.hidden = !chips;" in JS and "panel.hidden = !items.length && !text && !chips;" in JS
    assert ".hs-quick[hidden] { display: none; }" in RULES


def test_body_search_card_hidden_but_kept(client):
    home, stock = (client.get(p).get_data(as_text=True) for p in ("/", "/stock/AAPL"))
    assert '<body class="pg-home home-mode">' in home and '<body class="pg-home stock-mode">' in stock
    assert "body.home-mode .search-section, body.stock-mode .search-section { display: none; }" in RULES       # 종목 상세도 숨김 (sa-v305)
    assert "body.home-mode .market-dashboard, body.stock-mode .result { padding-top: var(--page-gap); }" in RULES
    for html in (home, stock):                                                          # 대신 쓰는 헤더 검색 · 하단 독
        assert 'id="hsOpen"' in html and 'id="hsForm"' in html and 'id="saDock"' in html
    for html in (home, stock):                                                          # main.js 가 시작할 때 바로 쓰는 요소들
        for part in ('class="search-section"', 'id="tickerInput"', 'id="analyzeBtn"', 'id="autocompleteList"', 'class="search-back"', "quickSearch('AAPL')"):
            assert part in html, part
    # 카드가 빠진 홈은 스크립트를 기다리지 않고 시장 현황 자리를 바로 그린다
    assert 'class="market-dashboard"' in home and 'class="market-dashboard hidden"' in stock


def test_transition_is_short():
    vt = "\n".join(x for x in RULES.splitlines() if "view-transition" in x or "animation-duration" in x)
    times = [float(x) for x in re.findall(r"animation-duration: ([\d.]+)s", vt)]
    assert len(times) == 3 and all(0.18 <= t <= 0.21 for t in times)                    # 전환 중에는 누를 수 없으므로 전부 짧게
    assert re.search(r"animation-duration: 0\.2s; animation-timing-function: cubic-bezier\(0\.22, 1, 0\.36, 1\)", vt)
    go = JS[JS.index("leaving = true;"):JS.index("location.href = to;")]
    assert "setTimeout" not in go and "await" not in go                                 # 손을 떼면 바로 이동
    assert "EDGE = 24" in JS


def test_versions():
    for t in ("index", "screener", "ai_bots", "trading", "portfolio"):
        s = _read("templates", f"{t}.html")
        assert int(re.search(r"nav_glass\.css\?v=(\d+)", s).group(1)) >= 3 and int(re.search(r"nav_glass\.js\?v=(\d+)", s).group(1)) >= 2
    assert int(re.search(r"CACHE_VERSION = 'sa-v(\d+)'", _read("static", "service-worker.js")).group(1)) >= 304
