"""sa-v309 라이트 모드 정식 오픈 — 켜짐 · 선택된 버튼 색 · iOS 홈 화면 앱 상태바 띠 · 서비스 워커 (네트워크 없음).

실행:  python tests/test_theme_sa309.py      (저장소 루트에서 · pytest 도 가능)
"""
import os
import re

from asset_ver import sw_ver, ver

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(*p):
    with open(os.path.join(ROOT, *p), encoding="utf-8") as f:
        return f.read()


CSS, SW = _read("static", "css", "style.css"), _read("static", "service-worker.js")
LIGHT = CSS[CSS.index("--bg: #f2f4f6"):]
LIGHT = LIGHT[:LIGHT.index("\n}")]


def test_open():
    assert "window.SA_LIGHT_ENABLED = true;" in _read("templates", "_theme_boot.html")
    for t in ("index", "screener", "portfolio", "trading", "ai_bots"):
        h = _read("templates", f"{t}.html")
        assert ver(h, "style.css") >= 271 and ver(h, "theme.js") >= 3, t
    assert ver(_read("templates", "ai_bots.html"), "arena.js") >= 21


def test_service_worker():
    assert sw_ver(SW) >= 309
    pre = re.search(r"PRECACHE_URLS = \[(.*?)\]", SW, re.S)[1]
    urls = re.findall(r"'(/static/[^']+)'", pre)
    assert "/static/js/theme.js" in urls
    for u in urls:                                       # 하나라도 없으면 addAll 이 통째로 실패한다
        assert os.path.exists(os.path.join(ROOT, *u.strip("/").split("/"))), u


def test_selected_buttons():
    assert "--sel-bg: #dbe4f0;" in LIGHT and CSS.count("--sel-bg:") == 1
    assert CSS.count("var(--sel-bg") == CSS.count("var(--sel-bg, var(--bg3))") >= 22         # 다크는 예전 색 그대로
    for s in (".sc-seg button.active {", ".ar-seg-btn.active {", ".ar-chip.active {", ".tab-ind {", ".pa-seg-b.on {"):
        rule = CSS[CSS.index("\n" + s):]
        assert "var(--sel-bg" in rule[:rule.index("}")], s


def test_ios_status_bar():
    i = CSS.index("@media (display-mode: standalone)")
    rule = CSS[i:CSS.index("\n}", i)]
    assert ':root[data-color-mode="light"] body::before' in rule                              # 다크 · 브라우저 탭은 그대로
    for s in ("height: env(safe-area-inset-top, 0px);", "background: #0b0e14;", "pointer-events: none;", "position: fixed;"):
        assert s in rule, s


if __name__ == "__main__":
    for k, v in list(globals().items()):
        if k.startswith("test_"):
            v()
    print("ok")
