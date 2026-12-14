"""sa-v237 발굴 > 공시·수주 시안 F — 단일 컬럼 행 리스트 + 행 아래 전체 폭 AI 해설 (프론트 자산 · 네트워크 없음)."""
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


def test_markup_rows_keep_hooks():
    js = _read("static/js/screener.js")
    i = js.index('class="ds-item ds-${tone}"')
    block = js[i:js.index("</article>", i)]
    for need in ('data-t="${esc(e.ticker)}"', 'data-c="${esc(e.category)}"', 'class="ds-row"', 'class="ds-who"', 'class="ds-mid"',
                 'class="ds-side"', 'class="sc-star"', "${dx.button}", "${dx.panel}", 'class="ds-src"', 'target="_blank"',
                 'href="/stock/${encodeURIComponent(e.ticker)}"', 'class="ds-title" title=', "ds-badge-m", "ds-badge-pc", "ds-rel"):
        assert need in block, need
    # 해설 패널은 행(.ds-row) 밖, article 바로 안 → 가로 전체 폭
    assert block.index("${dx.panel}") > block.index('class="ds-side"') > block.index('class="ds-row"')
    assert "DiscExplain.controls(e, 'ds')" in js


def test_css_single_column_and_scoped():
    css = _read("static/css/style.css")
    m = re.search(r"\.ds-list \{([^}]*)\}", css[css.index("시안 F (sa-v237)"):])
    assert m and "flex-direction: column" in m.group(1) and "overflow: hidden" in m.group(1)
    assert "repeat(auto-fill, minmax(320px, 1fr))" not in css.split(".ds-list")[1][:200]
    assert not re.search(r"\.ds-list\s*\{[^}]*grid-template-columns", css)          # 예전 2열 그리드 제거
    assert ".ds-item:last-child { border-bottom: 0; }" in css
    assert '.ds-item:has(.dx-btn[aria-expanded="true"])' in css
    assert "grid-template-columns: minmax(150px, 180px) minmax(0, 1fr) auto" in css
    assert ".ds-item > .dx-panel" in css
    mob = css[css.index("/* 모바일 · 폴드 접힘: 4줄 스택"):]
    mob = mob[:mob.index("\n}\n")]
    assert "@media (max-width: 640px)" in mob and "word-break: keep-all" in mob and ".ds-side { display: contents; }" in mob
    # 홈 · 종목 상세 공시(.disc-list / .disc-item)는 손대지 않음
    new = css[css.index("시안 F (sa-v237)"):]
    new = new[:new.index("/* ══ 발굴 > 테마 뉴스")]
    assert ".disc-" not in new


def test_asset_versions():
    sw = _read("static/service-worker.js")
    v = re.search(r"CACHE_VERSION = 'sa-v(\d+)'", sw)
    assert v and int(v.group(1)) >= 237
    sc = _read("templates/screener.html")
    m = re.search(r"screener\.js\?v=(\d+)", sc)
    assert m and int(m.group(1)) >= 47
    vers = set()
    for t in os.listdir(os.path.join(ROOT, "templates")):
        if t.endswith(".html"):
            vers |= set(re.findall(r"style\.css\?v=(\d+)", _read("templates/" + t)))
    assert len(vers) == 1 and int(vers.pop()) >= 233


if __name__ == "__main__":
    test_markup_rows_keep_hooks(); test_css_single_column_and_scoped(); test_asset_versions(); print("ok")
