"""sa-v238 멀티뷰포트 UI 결함 일괄 개선 — 정적 자산 규칙 검사 (네트워크 · DB 없음).

실제 화면 폭별 넘침 · 잘림은 Playwright 로 따로 확인했고, 여기서는 회귀를 막을 핵심 규칙만 본다.
"""
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(*p):
    with open(os.path.join(ROOT, *p), encoding="utf-8") as f:
        return f.read()


CSS = _read("static", "css", "style.css")


def _media_blocks(css, query):
    """`@media <query> {` 블록 본문들 (중괄호 짝 맞춤)."""
    out = []
    for m in re.finditer(r"@media\s*" + re.escape(query) + r"\s*\{", css):
        i, depth = m.end(), 1
        while depth and i < len(css):
            depth += {"{": 1, "}": -1}.get(css[i], 0)
            i += 1
        out.append(css[m.end():i - 1])
    return out


def test_versions():
    vers = set()
    for t in ("index", "screener", "ai_bots", "trading", "portfolio"):
        vers.update(re.findall(r"style\.css\?v=(\d+)", _read("templates", f"{t}.html")))
    assert len(vers) == 1 and int(vers.pop()) >= 234
    assert int(re.search(r"main\.js\?v=(\d+)", _read("templates", "index.html")).group(1)) >= 162
    sw = re.search(r"CACHE_VERSION = 'sa-v(\d+)'", _read("static", "service-worker.js"))
    assert int(sw.group(1)) >= 238


def test_screener_compact_table_641_900():
    blocks = _media_blocks(CSS, "(min-width: 641px) and (max-width: 900px)")
    body = "\n".join(blocks)
    assert ".sc-add span { display: none; }" in body
    assert re.search(r"\.sc-add \{[^}]*width: 32px;[^}]*padding: 0;[^}]*justify-content: center", body)
    # 버튼 접근성 이름은 JS 가 aria-label 로 유지 (글자만 숨김)
    assert "aria-label" in _read("static", "js", "screener.js")


def test_ai_bot_cards():
    # 왼쪽 색 막대 제거 · 스와치 숨김 제거
    assert not re.search(r"\.pg-aibots \.ab-card::before\s*\{", CSS)
    assert ".pg-aibots .ab-card .ab-swatch { display: none; }" not in CSS
    # 선택 = 단일 테두리 + bg3 + 안쪽 은은한 링
    assert re.search(r"\.ab-card\.selected \{ border-color: var\(--accent\); background: var\(--bg3\); "
                     r"box-shadow: inset 0 0 0 1px rgba\(59, 130, 246, 0\.35\); \}", CSS)
    # 1열 리스트 · 컴팩트는 ≤640px 만 (720px 은 2열 유지)
    for blk in _media_blocks(CSS, "(max-width: 767px)"):
        assert ".ab-main .ab-cards.n5 { grid-template-columns: minmax(0, 1fr)" not in blk
        assert ".ab-card .ab-swatch { display: none; }" not in blk
    one_col = [b for b in _media_blocks(CSS, "(max-width: 640px)") if ".ab-main .ab-cards, .ab-main .ab-cards.n5 { grid-template-columns: minmax(0, 1fr)" in b]
    assert one_col
    # 5번째(홀수 마지막) 카드: 641~1099 에서 칩 숨김 · 그라데이션 없음
    fifth = "\n".join(_media_blocks(CSS, "(min-width: 641px) and (max-width: 1099px)"))
    assert "grid-area: chips" in fifth
    assert "linear-gradient" not in fifth
    assert ".ab-chips { display: none; }" not in fifth


def test_home_market_tabs_640():
    tabs = [b for b in _media_blocks(CSS, "(max-width: 640px)") if ".md-mtabs { display: flex;" in b]
    assert tabs
    for blk in _media_blocks(CSS, "(max-width: 767px)"):
        assert ".md-mtabs { display: flex;" not in blk
    assert "matchMedia('(max-width: 640px)');   // sa-v238" in _read("static", "js", "main.js")


def test_mobile_nav_and_overlays():
    mob = "\n".join(_media_blocks(CSS, "(max-width: 480px)"))
    assert re.search(r"\.nav-link \{[^}]*min-height: 36px;[^}]*min-width: 36px", mob)
    assert re.search(r"\.login-btn \{[^}]*height: 32px", mob)
    assert ".ct-row.ct-scroll::after" in CSS
    assert re.search(r"\.modal-box, \.notify-panel, \.sc-basket, \.profile-dropdown \{\s*background: var\(--surface-raised\); "
                     r"border: 1px solid var\(--border-strong\); box-shadow: var\(--shadow-raised, 0 6px 18px rgba\(0, 0, 0, 0\.36\)\);", CSS)
    assert "--surface-raised: var(--bg3);" in CSS                        # 다크에서는 예전과 같은 면
    assert "-webkit-line-clamp: 2" in CSS


def test_frozen_files_untouched_by_css_task():
    # 이 작업은 프론트 전용 — 테스트 자체는 파일 존재만 확인 (변경 여부는 git diff 로 확인)
    for p in ("bots/bot_engine.py", "bots/bot_trader.py", "bots/bot_risk.py", "market/krx_ref.py"):
        assert os.path.exists(os.path.join(ROOT, p))


if __name__ == "__main__":
    for k, v in list(globals().items()):
        if k.startswith("test_"):
            v()
    print("ok")
