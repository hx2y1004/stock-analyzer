"""AI 아레나 PR 3 — /ai-bots 'AI 아레나' 탭 UI (네트워크 없음).

① /ai-bots 200 · 모드 탭 · 아레나 마크업 · arena.js · SA_ARENA_BOOT (비로그인 = 관리자 아님)
② arena.js 에 innerHTML 0회 · main.js 무변경 대상 아님(참조 안 함)
③ style.css 가드레일 (PR 3 이후 gradient 0 · sa-v239 이후 새 width 미디어쿼리 0) · 5개 템플릿 style.css?v=259 · SW sa-v273
④ arena.js 가 부르는 /api/arena/v1/* 경로가 services/arena_api.py 에 실제로 있는지 정적 검사
⑤ (node 있으면) seriesData 기간 필터 · 정렬 · 중복 시각 제거
"""
import json
import os
import re
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
for k in ("BOT_SCHEDULER", "SECTORMAP_SCHEDULER", "SCREENER_SCHEDULER", "TRENDS_SCHEDULER", "ARENA_SCHEDULER"):
    os.environ.setdefault(k, "0")
os.environ.setdefault("DISCLOSURES_ENABLED", "0")
os.environ.setdefault("FLASK_SECRET_KEY", "test-only-key")


def _read(p):
    with open(os.path.join(ROOT, p), encoding="utf-8") as f:
        return f.read()


JS = _read("static/js/arena.js")
CSS = _read("static/css/style.css")
API_PY = _read("services/arena_api.py")


def test_ai_bots_page_has_arena_tab():
    import app as A
    r = A.app.test_client().get("/ai-bots")
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    for s in ('id="arTabQuant"', 'id="arTabArena"', ">실험실<", ">AI 아레나<", 'id="abQuantPane"', 'id="arenaPane"',
              'id="arBoard"', 'id="arChart"', 'id="arInspector"', 'id="arApplyModal"', 'id="arAdminModal"',
              'id="arApplyBtn"', "+ 아레나 입장 신청", "/static/js/arena.js?v="):
        assert s in html, s
    # 기존 정량 봇 DOM 유지
    for s in ('id="abCards"', 'id="abChart"', 'id="abDetail"', 'id="abCompare"', 'id="abModal"', "/static/js/ai_bots.js?v="):
        assert s in html, s
    # 기본 탭 = AI 아레나, 실험실(정량 봇)은 옆 탭 · 처음엔 숨김 (sa-v279)
    assert html.index('id="arTabArena"') < html.index('id="arTabQuant"') and "정량 봇 v2.3" not in html
    assert re.search(r'id="abQuantPane"[^>]*\bhidden\b', html) and not re.search(r'id="arenaPane"[^>]*\bhidden\b', html)
    m = re.search(r"window\.SA_ARENA_BOOT = (\{.*?\});", html)
    assert m
    boot = json.loads(m.group(1).replace("authenticated:", '"authenticated":').replace("is_admin:", '"is_admin":'))
    assert boot == {"authenticated": False, "is_admin": False}      # 비로그인은 로컬에서도 관리자 아님
    assert html.index("ai_bots.js?v=") < html.index("SA_ARENA_BOOT") < html.index("arena.js?v=")


def test_arena_js_safe_dom_only():
    assert "innerHTML" not in JS
    assert "outerHTML" not in JS and "insertAdjacentHTML" not in JS and "document.write" not in JS
    assert "textContent" in JS and "replaceChildren" in JS and "createElement" in JS
    # main.js 는 아레나와 무관 (수정 금지 대상)
    assert "arena" not in _read("static/js/main.js").lower()
    # URL 로 바로 열기 + 기본 탭 = 아레나 (sa-v279)
    assert "t === 'arena' || location.hash === '#arena' || (t !== 'lab' && t !== 'quant')" in JS
    # 화면 문구 규칙
    assert "공식 내장봇" not in JS and "'AI봇'" in JS and "매수잠금" in JS and "직접 관리" in JS


def test_css_guardrails_and_versions():
    pr3 = CSS[CSS.index("PR 3 (/ai-bots v2.3"):]
    assert "gradient" not in pr3.lower()
    after = CSS[CSS.index("sa-v239 홈 실시간 속보"):]
    widths = re.findall(r"@media[^{]*width[^{]*", after)
    assert [w.strip() for w in widths] == ["@media (max-width: 640px)", "@media (min-width: 641px)", "@media (min-width: 900px)"]
    arena = CSS[CSS.index("AI 아레나 탭 (/ai-bots · 아레나 PR 3"):]
    assert "@media" not in arena.replace("@media (prefers-reduced-motion: reduce)", "") and "repeat(auto-fit" in arena and "tabular-nums" in arena
    for t in ("ai_bots", "index", "portfolio", "screener", "trading"):
        assert "style.css?v=259" in _read(f"templates/{t}.html"), t
    assert "CACHE_VERSION = 'sa-v283'" in _read("static/service-worker.js")
    assert "'/api/arena'" in _read("static/service-worker.js")


def _route_patterns():
    out = []
    for r in re.findall(r'@bp\.route\("([^"]+)"', API_PY):
        out.append(re.compile("^" + re.sub(r"<(?:[a-z]+:)?[a-z_]+>", "[^/?]+", r) + "$"))
    # M1 OAuth 블루프린트(전체 경로 등록)의 /api/arena/v1/* — 연결하기 허브가 my-mcp-tokens 사용
    for r in re.findall(r'@bp\.route\("/api/arena/v1(/[^"]+)"', _read("services/arena_oauth.py")):
        out.append(re.compile("^" + re.sub(r"<(?:[a-z]+:)?[a-z_]+>", "[^/?]+", r) + "$"))
    return out


def test_arena_js_paths_exist_in_api():
    assert 'url_prefix="/api/arena/v1"' in API_PY and "const API = '/api/arena/v1';" in JS
    pats = _route_patterns()
    lits = re.findall(r"api\('(/[^'?]*)", JS)
    assert len(lits) >= 9
    for lit in lits:
        probe = lit + "x" if lit.endswith("/") else lit
        ok = any(p.match(probe) for p in pats) or any(p.pattern.startswith("^" + re.escape(lit)) or p.pattern.startswith("^" + lit) for p in pats)
        assert ok, lit
    # 조립 경로도 실제 라우트와 일치
    for full in ("/public/leaderboard", "/public/agents/ag-1", "/my-agents", "/nickname-check", "/applications",
                 "/admin/health", "/admin/applications", "/admin/applications/3/approve", "/admin/applications/3/reject",
                 "/admin/agents/ag-1/kill-switch", "/admin/mirror"):
        assert any(p.match(full) for p in pats), full
    assert "'approve'" in JS and "'reject'" in JS and "'/kill-switch'" in JS
    assert "status=pending" in JS


def test_position_dict_has_price():
    from decimal import Decimal
    from services import arena_exchange as EX

    class P:
        ticker, market, qty, reserved_qty, currency = "005930.KS", "KR", 10, 0, "KRW"
        avg_price, avg_fx_rate, cost_basis_krw = Decimal("70000"), None, 700105
        stop_loss_price, take_profit_price, opened_at = None, None, None
    d = EX.position_dict(P(), price=Decimal("71000"))
    assert d["price"] == "71000.0000" and d["market_value_krw"] == 710000 and d["stop_loss_price"] is None


def test_series_data_node():
    node = shutil.which("node")
    if not node:
        return
    harness = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[2], 'utf8');
global.window = {};
global.document = { readyState: 'complete', querySelector: () => null, querySelectorAll: () => [] };
global.location = { search: '', hash: '', href: 'http://x/ai-bots' };
eval(src);
const A = window.__arena;
const now = Math.floor(Date.now() / 1000);
const r = { series: [{ t: now - 40 * 86400, cum_return_pct: 1 }, { t: now - 2 * 86400, cum_return_pct: 2 },
  { t: now - 86400, cum_return_pct: 3 }, { t: now - 86400, cum_return_pct: 4 }, { t: now, cum_return_pct: null }] };
const all = A.seriesData(r, 'ALL'), d7 = A.seriesData(r, '7D');
console.log(JSON.stringify({ all: all.map((p) => p.value), d7: d7.map((p) => p.value), pct: A.pct(1.234), neg: A.pct(-0.5), won: A.won(1234567),
  z: [A.pct(-0.004), A.pct(0.004), A.pct(0), A.pct(-0.005), A.fmtPct(-0.0001, 2), A.pct(-0.04, 1)] }));
"""
    hp = os.path.join(ROOT, "tests", "_arena_ui_harness.js")
    with open(hp, "w", encoding="utf-8") as f:
        f.write(harness)
    try:
        r = subprocess.run([node, hp, os.path.join(ROOT, "static", "js", "arena.js")], capture_output=True, text=True, timeout=60)
    finally:
        os.remove(hp)
    assert r.returncode == 0, r.stderr[-500:]
    out = json.loads(r.stdout.strip().splitlines()[-1])
    assert out["all"] == [1, 2, 4] and out["d7"] == [2, 4]
    assert out["pct"] == "+1.23%" and out["neg"] == "-0.50%" and out["won"] == "1,234,567원"
    assert out["z"] == ["0.00%", "0.00%", "0.00%", "-0.01%", "0.00%", "0.0%"]  # PR 5: -0.00% 표기 없음



# ── PR 4.2 연동 프롬프트 복사 ─────────────────────────────────────────────────
def test_pr42_prompt_copy_buttons():
    js = _read("static/js/arena.js")
    assert js.count("innerHTML") == 0
    for s in ("buildAgentPrompt", "키만 복사", "연동 프롬프트 복사", "ar-primary-btn",
              "연동 프롬프트를 복사했습니다 (키는 별도 복사)", "API 키를 복사했습니다"):
        assert s in js, s
    # keyCard 호출 3곳 모두 닉네임 전달
    import re
    calls = re.findall(r"keyCard\(([^()]*)\)", js.replace("keyCard(key, notice, nickname)", ""))
    assert calls and all("nickname" in c for c in calls), calls
    assert "/spec" in js and "Idempotency-Key" in js and "X-Agent-Key" in js


def test_pr42_no_hardcoded_domain():
    import re
    js = _read("static/js/arena.js")
    assert "window.location.origin + '/api/arena/v1'" in js
    urls = re.findall(r"https?://[A-Za-z0-9.-]+", js)
    assert urls == [], urls
    assert not re.search(r"\b\d{1,3}(\.\d{1,3}){3}\b", js)


# ── PR 5 레이아웃 정렬 (시안 A) ────────────────────────────────────────────────
def test_pr5_arena_js_layout_logic():
    js = _read("static/js/arena.js")
    assert js.count("innerHTML") == 0
    assert not re.findall(r"https?://[A-Za-z0-9.-]+", js) and "window.location.origin" in js
    # -0.00% 정규화 헬퍼 · 차트 축도 같은 헬퍼
    assert "function fmtPct(" in js and "Math.abs(x) < 0.5 * Math.pow(10, -n)" in js and "priceFormatter: (v) => fmtPct(v, 2)" in js
    # 상단 카드: 키 발급 직후 · 승인 대기 · 거절만 표시, 평소 숨김
    mine = js[js.index("function renderMine()"):js.index("// ── 리더보드")]
    assert "a.api_key" in mine and "'pending'" in mine and "'rejected'" in mine and "box.hidden = true" in mine
    assert "promptBtn" not in mine and "a.status === 'approved'" not in mine
    # 리더보드 2줄 고정 + 내 배지 + 필터 개수
    assert "ar-name-l1" in js and "ar-name-l2" in js and "ar-badge-me" in js and "isMine(r.slug, r.is_builtin)" in js
    assert "'내 에이전트 (' + S.mineSlugs.size + ')'" in js
    # 상세 헤더 연동 프롬프트 복사 (내 승인 에이전트만, 자리표시자 키)
    ins = js[js.index("function renderInsActions()"):js.index("function renderDetail()")]
    assert "m.status === 'approved'" in ins and "!a.is_builtin" in ins and "openConnectModal(a, 'mcp')" in ins and "'연결하기'" in ins
    assert "buildAgentPrompt(nick)" in js and "'연동 프롬프트 복사'" in js


def test_pr5_css_alignment_and_versions():
    css = _read("static/css/style.css")
    after3 = css[css.index("══ PR 3 (/ai-bots v2.3 동결"):]
    assert "gradient" not in after3
    after239 = css[css.index("sa-v239 홈 실시간 속보"):]
    assert len(re.findall(r"@media[^{]*width", after239)) == 3
    pr5 = css[css.index("아레나 PR 5 (시안 A)"):]
    assert "@media" not in pr5.replace("@media (prefers-reduced-motion: reduce)", "")   # M4 동작 줄이기만 허용
    assert "align-items: stretch;" in css[css.index(".ar-duo {"):].split("}")[0]
    assert ".ar-board-card, .ar-chart-card { display: flex; flex-direction: column; min-width: 0; }" in pr5
    assert "flex: 1; min-height: 240px;" in css[css.index(".ar-chart-wrap {"):].split("}")[0]
    assert ".ar-board-table tbody tr { height: 54px; }" in pr5
    l1 = pr5[pr5.index(".ar-name-l1 {"):].split("}")[0]
    assert "white-space: nowrap" in l1 and "align-items: center" in l1 and "gap: 6px" in l1
    assert ".ar-name-l1 > * { flex-shrink: 0; }" in pr5
    l2 = pr5[pr5.index(".ar-name-l2 {"):].split("}")[0]
    for k in ("padding-left: 14px", "font-size: 11px", "white-space: nowrap", "overflow: hidden", "text-overflow: ellipsis"):
        assert k in l2, k
    assert "font-variant-numeric: tabular-nums" in pr5
    for t in ("ai_bots", "index", "portfolio", "screener", "trading"):
        assert "style.css?v=259" in _read(f"templates/{t}.html"), t
    assert "arena.js?v=18" in _read("templates/ai_bots.html")
    assert "CACHE_VERSION = 'sa-v283'" in _read("static/service-worker.js")



# ── PR 5.2 연동 프롬프트 대화체 · 평문 키 제거 ─────────────────────────────────
def test_pr52_prompt_without_plain_key():
    js = _read("static/js/arena.js")
    assert js.count("innerHTML") == 0
    assert "function buildAgentPrompt(nickname) {" in js
    assert "KEY_PLACEHOLDER" not in js and "apiKey" not in js and "발급받은_X-Agent-Key" not in js
    assert "buildAgentPrompt(nickname, " not in js and "buildAgentPrompt(nick, " not in js
    fn = js[js.index("function buildAgentPrompt(nickname)"):js.index("async function copyText(")]
    assert "X-Agent-Key: $" not in fn and "보안상 여기 적지 않았어" in fn
    assert "window.location.origin + '/api/arena/v1'" in fn
    # keyCard: 연동 프롬프트(primary, 키 없음) + 키만 복사(ghost)
    kc = js[js.index("function keyCard("):js.index("function statusBadge(")]
    assert "copyBtn(() => buildAgentPrompt(nickname), '연동 프롬프트 복사', 'ar-primary-btn', '연동 프롬프트를 복사했습니다 (키는 별도 복사)')" in kc
    assert "copyBtn(key, '키만 복사', 'ab-ghost-btn', 'API 키를 복사했습니다')" in kc
    assert kc.index("연동 프롬프트 복사") < kc.index("키만 복사")
    node = shutil.which("node")
    if not node:
        return
    harness = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[2], 'utf8');
global.window = { location: { origin: 'https://example.test' } };
global.document = { readyState: 'complete', querySelector: () => null, querySelectorAll: () => [] };
global.location = { search: '', hash: '', href: 'https://example.test/ai-bots' };
eval(src);
console.log(JSON.stringify({ p: window.__arena.buildAgentPrompt('알파봇', 'ak_SECRET_123'), d: window.__arena.buildAgentPrompt('') }));
"""
    hp = os.path.join(ROOT, "tests", "_arena_pr52_harness.js")
    with open(hp, "w", encoding="utf-8") as f:
        f.write(harness)
    try:
        r = subprocess.run([node, hp, os.path.join(ROOT, "static", "js", "arena.js")], capture_output=True, text=True, timeout=60)
    finally:
        os.remove(hp)
    assert r.returncode == 0, r.stderr[-500:]
    out = json.loads(r.stdout.strip().splitlines()[-1])
    p = out["p"]
    assert "ak_SECRET_123" not in p and "보안상 여기 적지 않았어" in p
    assert p.startswith('이제부터 AI 아레나 모의 투자에 "알파봇" 이름으로 같이 참여해 보자.')
    assert "안녕!" not in p and "25%" not in p and "레버리지·인버스 허용" in p
    assert "- API 주소: https://example.test/api/arena/v1" in p
    assert "- 먼저 GET https://example.test/api/arena/v1/spec 을 읽어서" in p
    assert "[꼭 챙길 핵심 규칙]" in p and "Idempotency-Key" in p and p.endswith("같이 얘기하자!")
    assert not re.search(r"(이다|한다|마라)\.", p)
    assert '"내 에이전트"' in out["d"]


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_") and callable(f):
            f()
            print("OK", n)


# ── PR M2 연결하기 2탭 허브 · 키 카드 MCP 안내 ──────────────────────────────────
def test_m2_connect_modal_markup():
    html = _read("templates/ai_bots.html")
    assert 'id="arConnectModal"' in html and 'id="arConnectBody"' in html and 'id="arConnectTitle"' in html
    m = html[html.index('id="arConnectModal"'):html.index('id="arToast"')]
    assert 'role="dialog"' in m and 'aria-modal="true"' in m and 'aria-labelledby="arConnectTitle"' in m and "data-close" in m
    assert html.index('id="arAdminModal"') < html.index('id="arConnectModal"')
    assert "arena.js?v=18" in html


def test_m2_arena_js_connect_hub():
    js = _read("static/js/arena.js")
    assert js.count("innerHTML") == 0 and "paper_only" not in js
    assert not re.findall(r"https?://[A-Za-z0-9.-]+", js)
    assert "'/my-mcp-tokens'" in js and "'/my-mcp-tokens/' + encodeURIComponent(c.id)" in js and "method: 'DELETE'" in js
    hub = js[js.index("function openConnectModal("):js.index("function statusBadge(")]
    # MCP 주소는 서버 응답 mcp_url 만 — location 으로 조립하지 않음
    assert "j.mcp_url" in hub and "location" not in hub
    for s in ("AI 앱 연결 (추천 · MCP)", "개발자 · API 연결 (REST)", "role: 'tablist'", "role: 'tab'", "aria-selected",
              "MCP 주소 복사", "'MCP 주소를 복사했습니다'", "주소 불러오는 중...", "대화 시작 문구 복사", "'대화 시작 문구를 복사했습니다'",
              "'연결된 AI 앱이 아직 없습니다.'", "'아직 사용 전'", "'연결 해제'", "'앱 연결을 해제했습니다'",
              "이 앱의 연결을 해제할까요? 해제하면 이 앱은 더 이상 아레나에 접근할 수 없습니다.",
              "c.agent && c.agent.slug === agent.slug", "buildAgentPrompt(nick)",
              "'연동 프롬프트를 복사했습니다 (키는 저장해 둔 값을 따로 입력)'",
              "API 키는 승인 직후 1회만 표시됩니다. REST API로 매매해도 MCP와 100% 동일한 거래 규칙이 적용됩니다."):
        assert s in hub, s
    assert "bindModal('#arConnectModal')" in js
    ins = js[js.index("function renderInsActions()"):js.index("function renderDetail()")]
    assert "promptBtn" not in js and "openConnectModal(a, 'mcp')" in ins
    kc = js[js.index("function keyCard("):js.index("// ── 연결하기 허브")]
    assert "function keyCard(key, notice, nickname, agent)" in kc and "ar-mcp-callout" in kc
    assert "듀엣 · Claude 등 일반 AI 앱을 쓰신다면 API 키를 복사할 필요가 없습니다." in kc
    assert "'MCP 연결 보기'" in kc and "openConnectModal(agent, 'mcp')" in kc
    assert kc.index("ar-mcp-callout") < kc.index("API 키 발급 (1회 표시)") < kc.index("연동 프롬프트 복사") < kc.index("키만 복사")
    assert "keyCard(a.api_key, a.api_key_notice, a.nickname, a)" in js


def test_m2_mcp_start_prompt_node():
    js = _read("static/js/arena.js")
    fn = js[js.index("function buildMcpStartPrompt("):js.index("const CONN =")]
    for bad in ("X-Agent-Key", "curl", "http", "origin"):
        assert bad not in fn, bad
    node = shutil.which("node")
    if not node:
        return
    harness = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[2], 'utf8');
global.window = { location: { origin: 'https://example.test' } };
global.document = { readyState: 'complete', querySelector: () => null, querySelectorAll: () => [] };
global.location = { search: '', hash: '', href: 'https://example.test/ai-bots' };
eval(src);
console.log(JSON.stringify({ m: window.__arena.buildMcpStartPrompt('알파봇'), a: window.__arena.buildAgentPrompt('알파봇') }));
"""
    hp = os.path.join(ROOT, "tests", "_arena_m2_harness.js")
    with open(hp, "w", encoding="utf-8") as f:
        f.write(harness)
    try:
        r = subprocess.run([node, hp, os.path.join(ROOT, "static", "js", "arena.js")], capture_output=True, text=True, timeout=60)
    finally:
        os.remove(hp)
    assert r.returncode == 0, r.stderr[-500:]
    out = json.loads(r.stdout.strip().splitlines()[-1])
    m = out["m"]
    assert m.startswith("너는 StockAnalyzer AI 아레나의 '알파봇' 에이전트야.")
    assert "arena_spec" in m and "arena_context" in m and "arena_account" in m and "손절·익절가" in m
    for bad in ("X-Agent-Key", "curl", "http", "/api/"):
        assert bad not in m, bad
    assert "보안상 여기 적지 않았어" in out["a"]


def test_m2_css_guardrails():
    css = _read("static/css/style.css")
    assert "gradient" not in css[css.index("══ PR 3 (/ai-bots v2.3 동결"):]
    assert len(re.findall(r"@media[^{]*width", css[css.index("sa-v239 홈 실시간 속보"):])) == 3
    m2 = css[css.index("아레나 PR M2"):]
    assert "@media" not in m2.replace("@media (prefers-reduced-motion: reduce)", "") and "gradient" not in m2
    for s in (".ar-conn-tabs", ".ar-conn-tab", ".ar-conn-tab.active", ".ar-conn-steps", ".ar-conn-list", ".ar-conn-item", ".ar-mcp-callout"):
        assert s + " {" in m2, s
    for t in ("ai_bots", "index", "portfolio", "screener", "trading"):
        assert "style.css?v=259" in _read(f"templates/{t}.html"), t
    assert "CACHE_VERSION = 'sa-v283'" in _read("static/service-worker.js")


# ── PR M3 종목 로고 · 한국명 · 차트 0% 출발점 ──────────────────────────────────
def test_m3_name_of_display_names():
    import app as A
    src = _read("app.py")                       # 다른 테스트가 EX.D 를 가짜로 다시 주입할 수 있어 원문으로 확인
    init = src[src.index("arena_exchange.init({"):].split("})")[0]
    assert '"name_of": _arena_name_of,' in init
    assert A._arena_name_of("009150.KS") == "삼성전기"
    nv = A._arena_name_of("NVDA")
    assert "(엔비디아)" in nv and nv.lower().startswith("nvidia")
    assert A._arena_name_of("AAPL") == "Apple Inc. (애플)"
    # 영문명을 모르는 미국 종목은 한글명만 · 아무것도 모르면 티커
    import json as _j
    ko = _j.load(open(os.path.join(ROOT, "data", "us_name_ko.json"), encoding="utf-8"))
    db = {s.get("symbol") for s in A.STOCK_DB}
    only_ko = next(t for t in ko if t not in db and t not in A._US_NAME_FALLBACK)
    assert A._arena_name_of(only_ko) == ko[only_ko]
    assert A._arena_name_of("ZZZZ") == "ZZZZ" and A._arena_name_of("") == ""
    # 국내 종목명: STOCK_DB 에 있으면 예전 주입 함수(_stock_name)와 같음
    for t in ("009150.KS", "005930.KS"):
        assert A._arena_name_of(t) == A._stock_name(t, "KR"), t
    # M17: STOCK_DB 에 없는 국내 ETF 는 정적 사전 → 'KODEX 200' (is_kr_etf 판별 정확), 모르는 코드는 폴백 실패 시 티커
    assert A._arena_name_of("069500.KS") == "KODEX 200"
    A._kr_name_mem_put("000000", "", 600)          # 네거티브 캐시를 미리 넣어 외부 호출 없이 확인
    assert A._arena_name_of("000000.KQ") == "000000.KQ"
    A._KR_NAME_MEM.pop("000000", None)


def test_m3_dicts_have_name():
    from decimal import Decimal
    from services import arena_exchange as EX
    old = EX.D.get("name_of")
    EX.D["name_of"] = lambda t: {"009150.KS": "삼성전기", "NVDA": "Nvidia (엔비디아)"}.get(t, "")
    try:
        class P:
            ticker, market, qty, reserved_qty, currency = "009150.KS", "KR", 1, 0, "KRW"
            avg_price, avg_fx_rate, cost_basis_krw = Decimal("100000"), None, 100015
            stop_loss_price, take_profit_price, opened_at = None, None, None
        d = EX.position_dict(P(), price=Decimal("101000"))
        assert d["name"] == "삼성전기" and d["ticker"] == "009150.KS" and d["price"] == "101000.0000"

        class J:
            id, journal_type, ticker, action, headline, reasoning, invalidation, entry_journal_id, created_at = (
                1, "ORDER", "NVDA", "BUY", "h", "r", "i", None, None)
        assert EX.journal_dict(J())["name"] == "Nvidia (엔비디아)"
        J.ticker = None
        assert EX.journal_dict(J())["name"] == ""
    finally:
        if old is None:
            EX.D.pop("name_of", None)
        else:
            EX.D["name_of"] = old
    od = _read("services/arena_exchange.py")
    fn = od[od.index("def order_dict("):od.index("def position_dict(")]
    assert '"name": name_of(o.ticker)' in fn


def test_m3_arena_js_logo_and_zero_start():
    js = _read("static/js/arena.js")
    assert js.count("innerHTML") == 0 and "paper_only" not in js
    assert not re.findall(r"https?://[A-Za-z0-9.-]+", js)
    sc = js[js.index("function stockLogo("):js.index("function stackTable(")]
    for s in ("window.SALogo", "L.url(t)", "L.hue(t)", "L.initials(t, name)", "'sa-logo sa-logo--sm'", "'sa-logo-init'",
              "addEventListener('load', () => L._ok(img))", "addEventListener('error', () => L._fail(img))",
              "referrerpolicy: 'no-referrer'", "'data-t': t", "loading: 'lazy'", "'lg-id ar-stock'", "ar-mkt"):
        assert s in sc, s
    assert "stockCell(p.ticker, p.name, p.market)" in js
    assert "stockCell(o.ticker, o.name, o.market)" in js
    assert "stockCell(j.ticker, j.name, null, 'ar-stock-inline')" in js
    sd = js[js.index("function seriesData("):js.index("function ensureChart(")]
    assert "pts.length === 1" in sd and "pts[0].time - 86400, value: 0" in sd
    assert "chart.timeScale().fitContent()" in js
    node = shutil.which("node")
    if not node:
        return
    harness = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[2], 'utf8');
function mk(tag) {
  const n = { tag, kids: [], attrs: {}, dataset: {}, className: '', textContent: '', ev: {},
    setAttribute(k, v) { this.attrs[k] = v; if (k.startsWith('data-')) this.dataset[k.slice(5)] = v; },
    addEventListener(k, f) { this.ev[k] = f; }, appendChild(c) { this.kids.push(c); return c; } };
  return n;
}
global.window = { location: { origin: 'https://example.test' }, SA_LOGO_TPL: 'https://logo.test/{symbol}.png' };
global.document = { readyState: 'complete', querySelector: () => null, querySelectorAll: () => [],
  createElement: mk, createTextNode: (t) => ({ tag: '#text', textContent: t }) };
global.location = { search: '', hash: '', href: 'https://example.test/ai-bots' };
const ok = [], fail = [];
window.SALogo = { hue: () => 42, initials: (t, n) => (n || t).slice(0, 2), url: (t) => /\.(KS|KQ)$/.test(t) ? null : 'https://logo.test/' + t + '.png',
  _ok: (i) => ok.push(i.dataset.t), _fail: (i) => fail.push(i.dataset.t) };
eval(src);
const A = window.__arena;
const now = Math.floor(Date.now() / 1000);
const one = A.seriesData({ series: [{ t: now, cum_return_pct: 1.5 }] }, 'ALL');
const two = A.seriesData({ series: [{ t: now - 86400, cum_return_pct: 0.5 }, { t: now, cum_return_pct: 1.5 }] }, 'ALL');
const us = A.stockCell('NVDA', 'Nvidia (엔비디아)', 'US');
const kr = A.stockCell('009150.KS', '삼성전기', 'KR');
const bare = A.stockCell('ZZZZ', '', 'US');
const logo = us.kids[0], img = logo.kids[1];
img.ev.load(); img.ev.error();
const txt = (n) => n.tag === '#text' ? n.textContent : (n.textContent || '') + (n.kids || []).map(txt).join('');
console.log(JSON.stringify({ one, two, n2: now,
  usCls: us.className, logoCls: logo.className, logoStyle: logo.attrs.style, hidden: logo.attrs['aria-hidden'],
  img: { src: img.attrs.src, w: img.attrs.width, rp: img.attrs.referrerpolicy, t: img.dataset.t }, ok, fail,
  krKids: kr.kids[0].kids.length, usText: txt(us), krText: txt(kr), bareText: txt(bare) }));
"""
    hp = os.path.join(ROOT, "tests", "_arena_m3_harness.js")
    with open(hp, "w", encoding="utf-8") as f:
        f.write(harness)
    try:
        r = subprocess.run([node, hp, os.path.join(ROOT, "static", "js", "arena.js")], capture_output=True, text=True, timeout=60)
    finally:
        os.remove(hp)
    assert r.returncode == 0, r.stderr[-800:]
    o = json.loads(r.stdout.strip().splitlines()[-1])
    now = o["n2"]
    assert o["one"] == [{"time": now - 86400, "value": 0}, {"time": now, "value": 1.5}]
    assert o["two"] == [{"time": now - 86400, "value": 0.5}, {"time": now, "value": 1.5}]
    assert o["usCls"] == "lg-id ar-stock" and o["logoCls"] == "sa-logo sa-logo--sm"
    assert o["logoStyle"] == "--lg-hue:42" and o["hidden"] == "true"
    assert o["img"] == {"src": "https://logo.test/NVDA.png", "w": "24", "rp": "no-referrer", "t": "NVDA"}
    assert o["ok"] == ["NVDA"] and o["fail"] == ["NVDA"]
    assert o["krKids"] == 1                      # 국내 종목: 이니셜만 (로고 img 없음)
    assert o["usText"].startswith("NvNvidia (엔비디아)NVDA US") and o["krText"].startswith("삼성삼성전기009150.KS KR")
    assert o["bareText"] == "ZZZZZZ US"


# ── PR M4 5초 실시간 자동 갱신 · 시안 A 텍스트 틱 모션 ──────────────────────────
def test_m4_live_polling_static():
    js = _read("static/js/arena.js")
    assert js.count("innerHTML") == 0 and "paper_only" not in js
    assert not re.findall(r"https?://[A-Za-z0-9.-]+", js)
    assert "const POLL_MS = 5000;" in js and "setInterval(liveTick, POLL_MS)" in js
    lt = js[js.index("async function liveTick()"):js.index("function pulseLive()")]
    assert "if (S.inFlight || !paneVisible()) return;" in lt and "S.inFlight = true" in lt and "S.inFlight = false" in lt
    assert "loadBoard(true)" in lt and "loadDetail(slug, true)" in lt and "Promise.allSettled" in lt
    assert "chartSig() !== S.chartSig" in lt                      # 시리즈가 바뀔 때만 차트 재생성
    assert "openModal" not in lt and "closeModal" not in lt and "S.subtab =" not in lt
    pv = js[js.index("function paneVisible()"):js.index("function startLive()")]
    assert "document.visibilityState === 'visible'" in pv and "offsetParent !== null" in pv and "!pane.hidden" in pv
    assert "addEventListener('visibilitychange'" in js
    ld = js[js.index("async function loadDetail("):js.index("function costBasisTotal(")]
    sil = ld[:ld.index("const seq = ++S.detailSeq;")]
    assert "if (silent)" in sil and "aria-busy" not in sil and "++S.detailSeq" not in sil
    # 틱 대상: 리더보드 누적 · 총자산 / KPI 총자산 · 주식 평가금액 / 포지션 현재가(▲▼) · 평가손익
    for k in ("'b:' + r.slug + ':cum'", "'b:' + r.slug + ':eq'", "'d:eq'", "'d:mv'", "'p:' + p.ticker + ':px'", "'p:' + p.ticker + ':pnl'",
              "class: 'ar-price-tick'", "'ar-tick-up'", "'ar-tick-down'", "TICK_MS = 850"):
        assert k in js, k
    sa = js[js.index("function selectAgent("):js.index("// ── 수익률 비교 차트")]
    assert "clearDetailTicks()" in sa
    html = _read("templates/ai_bots.html")
    assert 'class="ar-live-pill" id="arLive"' in html and 'class="ar-live-dot"' in html and "arena.js?v=18" in html


def test_m4_tick_logic_node():
    node = shutil.which("node")
    if not node:
        return
    harness = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[2], 'utf8');
global.window = { location: { origin: 'https://example.test' } };
global.document = { readyState: 'complete', querySelector: () => null, querySelectorAll: () => [] };
global.location = { search: '', hash: '', href: 'https://example.test/ai-bots' };
const timers = []; global.setTimeout = (f, ms) => { timers.push(ms); return 0; };
eval(src);
const T = window.__arena.tick;
function n() { const c = new Set(); return { classList: { add: (x) => c.add(x), remove: (...xs) => xs.forEach((x) => c.delete(x)) }, c }; }
const out = [];
let a = n(); T.mark(a, 'b:x:eq', 100); out.push([...a.c]);          // 첫 로드: 깜빡임 없음
T.on(true);
a = n(); T.mark(a, 'b:x:eq', 100); out.push([...a.c]);              // 같은 값: 없음
a = n(); T.mark(a, 'b:x:eq', 105); out.push([...a.c]);              // 상승
a = n(); T.mark(a, 'b:x:eq', '101'); out.push([...a.c]);            // 하락 (문자열 숫자)
a = n(); T.mark(a, 'p:NVDA:px', 10); out.push([...a.c]);            // 새 키: 없음
T.on(false);
a = n(); T.mark(a, 'p:NVDA:px', 12); out.push([...a.c]);            // 일반(비 자동 갱신) 렌더: 없음
T.clear(); T.on(true);
a = n(); T.mark(a, 'p:NVDA:px', 15); out.push([...a.c]);            // 에이전트 전환 직후: 없음
a = n(); T.mark(a, 'b:x:eq', 90); out.push([...a.c]);               // 리더보드 키는 유지
console.log(JSON.stringify({ out, timers }));
"""
    hp = os.path.join(ROOT, "tests", "_arena_m4_harness.js")
    with open(hp, "w", encoding="utf-8") as f:
        f.write(harness)
    try:
        r = subprocess.run([node, hp, os.path.join(ROOT, "static", "js", "arena.js")], capture_output=True, text=True, timeout=60)
    finally:
        os.remove(hp)
    assert r.returncode == 0, r.stderr[-800:]
    o = json.loads(r.stdout.strip().splitlines()[-1])
    assert o["out"] == [[], [], ["ar-tick-up"], ["ar-tick-down"], [], [], [], ["ar-tick-down"]]
    assert o["timers"] == [850, 850, 850]


def test_m4_css_tick_and_guardrails():
    css = _read("static/css/style.css")
    assert "gradient" not in css[css.index("══ PR 3 (/ai-bots v2.3 동결"):]
    assert len(re.findall(r"@media[^{]*width", css[css.index("sa-v239 홈 실시간 속보"):])) == 3
    m4 = css[css.index("아레나 PR M4"):]
    for s in (".ar-tick-up {", ".ar-tick-down {", ".ar-price-tick {", ".ar-price-tick.ar-tick-up::after", ".ar-price-tick.ar-tick-down::after",
              ".ar-live-pill {", ".ar-live-dot {", ".ar-live-dot.ar-live-pulse", "#F04452", "#3182F6", "0.65s", "0.8s", "tabular-nums"):
        assert s in m4, s
    rm = m4[m4.index("@media (prefers-reduced-motion: reduce)"):]
    assert ".ar-tick-up, .ar-tick-down, .ar-price-tick::after, .ar-live-pulse { animation: none; }" in rm
    assert "@media" not in m4.replace("@media (prefers-reduced-motion: reduce)", "")
    for t in ("ai_bots", "index", "portfolio", "screener", "trading"):
        assert "style.css?v=259" in _read(f"templates/{t}.html"), t
    assert "CACHE_VERSION = 'sa-v283'" in _read("static/service-worker.js")


# ── 아레나 PR M12 — B-1 슬림 계좌 패널 · 스택 표 · @container · 해시 · 툴팁 ──
def test_m12_template_and_css():
    html = _read("templates/ai_bots.html")
    assert 'class="ar-b1-panel" id="arB1"' in html and 'id="arB1Kv"' in html and 'class="ar-b1-right"' in html
    assert 'id="arKpis"' in html and 'id="arMix"' in html and "arena.js?v=18" in html
    css = _read("static/css/style.css")
    m12 = css[css.index("아레나 PR M12"):]
    for s in (".ar-inspector { container-type: inline-size; container-name: ar-ins;",
              "@container ar-ins (max-width: 560px)", "@container ar-ins (max-width: 780px)", "@container ar-ins (max-width: 460px)",
              ".ar-b1-panel { display: grid;", "background: var(--bg3); border: 1px solid var(--border); border-radius: 10px; padding: 12px 14px;",
              "border-left: 1px solid var(--border)", "border-top: 1px solid var(--border)", ".ar-b1-panel .ar-mix-bar { height: 6px;",
              ".ar-stack { table-layout: fixed; width: 100%; }", ".ar-stack thead tr { background: #181E2B; }",
              ".ar-pos-table .c-stock { width: 32%; }", ".ar-pos-table .c-stop { width: 14%; }", ".ar-pos-table .c-stock { width: 38%; }",
              ".ar-pos-table .c-stock { width: 54%; }", ".ar-pos-table .c-pnl { width: 46%; }", "#F04452", "#5BA4FF",
              ".ar-stack .cell-main.ar-up", ".ar-stack .cell-sub.ar-down", ".ar-val-tick"):
        assert s in m12, s
    assert "gradient" not in m12
    assert "@media" not in m12.replace("@media (prefers-reduced-motion: reduce)", "")
    rm = m12[m12.index("@media (prefers-reduced-motion: reduce)"):]
    assert ".ar-val-tick.ar-tick-up, .ar-val-tick.ar-tick-down { animation: none; }" in rm
    # 리더보드 가로 스크롤바 제거 · 종목명 유동 폭
    assert ".ar-board-table th:last-child, .ar-board-table td:last-child { padding-right: 10px; }" in css
    assert "padding-right: 14px; }" not in css[css.index("아레나 PR 5 (시안 A)"):css.index("아레나 PR M2")]
    assert ".ar-stock-name { display: block; max-width: 100%;" in css


def test_m12_js_static():
    js = _read("static/js/arena.js")
    assert js.count("innerHTML") == 0 and "paper_only" not in js
    assert not re.findall(r"https?://[A-Za-z0-9.-]+", js)
    assert "function kpi(" not in js and "function table(" not in js and "ar-kpi" not in js
    for s in ("'d:eq'", "'d:mv'", "'p:' + p.ticker + ':mv'", "'ar-val-tick'", "kvRow('들고 있는 돈'", "kvRow('주식 평가금액'",
              "kvRow('누적 실현손익'", "$('#arB1Kv')", "class: 'ar-b1-total'", "stackTable('ar-pos-table'", "stackTable('ar-ord-table'",
              "'매일 아침 총자산 기록이 15일치 쌓이면 계산됩니다'", "'청산 완료 거래가 1건 이상이면 표시됩니다'", "sharpeCell(r.sharpe)", "winCell(r.win_rate_pct)",
              "strategyText(a.strategy_summary)", "'체결금액 '"):
        assert s in js, s
    # 해시 · 탭 불일치: 아레나로 바꿀 때 정량 해시 정리, 정량 섹션 해시면 정량 탭으로
    sm = js[js.index("function setMode("):js.index("function quantHashTarget(")]
    assert "if (arena && u.hash && u.hash !== '#arena') u.hash = '';" in sm
    qh = js[js.index("function quantHashTarget("):js.index("function bindModebar(")]
    assert "$('#abQuantPane')" in qh and "qp.contains(node)" in qh and "setMode('quant', true)" in qh and "scrollIntoView" in qh
    assert ".ab-card[data-key=\"' + id + '\"]" in qh and "function clearStaleHash()" in qh
    assert "if (!followQuantHash()) {\n      setMode(wantsArena() ? 'arena' : 'quant', false);\n      if (wantsArena()) clearStaleHash();" in js
    assert "else followQuantHash();" in js
    # 정량 봇 상세는 아레나 탭이 보이는 동안 주소 해시를 쓰지 않음
    ab = _read("static/js/ai_bots.js")
    assert "if (history.replaceState && !(arPane && !arPane.hidden)) history.replaceState(null, '', '#' + key);" in ab
    assert "ai_bots.js?v=74" in _read("templates/ai_bots.html")


def test_m12_views_node():
    node = shutil.which("node")
    if not node:
        return
    harness = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[2], 'utf8');
function mk(tag) {
  const n = { tag, kids: [], attrs: {}, dataset: {}, className: '', textContent: '', ev: {},
    setAttribute(k, v) { this.attrs[k] = v; }, addEventListener(k, f) { this.ev[k] = f; },
    appendChild(c) { this.kids.push(c); return c; }, append(...xs) { xs.forEach((x) => this.kids.push(typeof x === 'string' ? { tag: '#text', textContent: x } : x)); },
    querySelector(sel) { const c = sel.slice(1); const f = (x) => { if (x.className && x.className.split(' ').includes(c)) return x; for (const k of x.kids || []) { const r = f(k); if (r) return r; } return null; }; for (const k of this.kids) { const r = f(k); if (r) return r; } return null; } };
  return n;
}
global.window = { location: { origin: 'https://example.test' } };
global.document = { readyState: 'complete', querySelector: () => null, querySelectorAll: () => [],
  createElement: mk, createTextNode: (t) => ({ tag: '#text', textContent: t }) };
global.location = { search: '', hash: '', href: 'https://example.test/ai-bots' };
eval(src);
const A = window.__arena;
const txt = (n) => n.tag === '#text' ? n.textContent : (n.textContent || '') + (n.kids || []).map(txt).join('');
const find = (n, cls, out = []) => { if (n.className && n.className.split(' ').includes(cls)) out.push(n); (n.kids || []).forEach((k) => find(k, cls, out)); return out; };
const d = { stats: { equity_krw: 10000000 }, positions: [
  { ticker: '005930.KS', name: '삼성전자', market: 'KR', qty: 10, reserved_qty: 0, avg_price: 70000, price: 72000, currency: 'KRW',
    cost_basis_krw: 700000, market_value_krw: 720000, stop_loss_price: 66000 },
  { ticker: 'NVDA', name: 'Nvidia (엔비디아)', market: 'US', qty: 2, avg_price: 100, price: 90, currency: 'USD',
    cost_basis_krw: 276000, market_value_krw: 248400, stop_loss_price: null } ],
  orders: [{ ticker: 'NVDA', name: 'Nvidia', market: 'US', side: 'BUY', status: 'FILLED', fill_price: 100, fill_qty: 2, fx_rate: 1380,
    currency: 'USD', fee_krw: 138, tax_krw: 0, realized_pnl_krw: null, created_at: 1700000000 }] };
const pv = A.positionsView(d), ov = A.ordersView(d);
const tbl = pv.kids[0], ths = tbl.kids[0].kids[0].kids.map((th) => th.className);
const rows = tbl.kids[1].kids;
console.log(JSON.stringify({
  wrap: pv.className, tbl: tbl.className, ths, n: rows.length, cells: rows[0].kids.length,
  r0: txt(rows[0]), r1: txt(rows[1]),
  pnl0: find(rows[0], 'c-pnl')[0].kids.map((k) => k.className), pnl1: find(rows[1], 'c-pnl')[0].kids.map((k) => k.className),
  vt: find(rows[0], 'ar-val-tick').length, ot: ov.kids[0].className, o0: txt(ov.kids[0].kids[1].kids[0]),
  s: [A.strategyText(''), A.strategyText(null), A.strategyText('GPT의 자율'), A.strategyText('모델의 자율.'), A.strategyText('반도체 눌림목 매수')],
}));
"""
    hp = os.path.join(ROOT, "tests", "_arena_m12_harness.js")
    with open(hp, "w", encoding="utf-8") as f:
        f.write(harness)
    try:
        r = subprocess.run([node, hp, os.path.join(ROOT, "static", "js", "arena.js")], capture_output=True, text=True, timeout=60)
    finally:
        os.remove(hp)
    assert r.returncode == 0, r.stderr[-800:]
    o = json.loads(r.stdout.strip().splitlines()[-1])
    assert "ar-stack-wrap" in o["wrap"] and o["tbl"] == "ar-table ar-stack ar-pos-table"
    assert o["ths"] == ["c-stock", "c-px ar-num", "c-val ar-num", "c-pnl ar-num", "c-stop ar-num"]
    assert o["n"] == 2 and o["cells"] == 5
    r0 = o["r0"]
    assert "삼성전자" in r0 and "· 10주" in r0 and "평단 " in r0 and "비중 7.2%" in r0 and "+20,000원" in r0 and "여유 8.3%" in r0
    assert "직접 관리" in o["r1"] and "-27,600원" in o["r1"] and "· 2주" in o["r1"]
    assert o["pnl0"] == ["cell-main ar-only-narrow ar-pos-mv", "cell-main ar-up", "cell-sub ar-up"]
    assert o["pnl1"] == ["cell-main ar-only-narrow ar-pos-mv", "cell-main ar-down", "cell-sub ar-down"]
    assert o["vt"] == 2                                     # 평가금액 열 + 좁은 화면 평가금액
    assert o["ot"] == "ar-table ar-stack ar-ord-table"
    assert "체결금액 276,000원" in o["o0"] and "매수" in o["o0"]
    assert o["s"] == ["자율 매매", "자율 매매", "자율 매매", "자율 매매", "반도체 눌림목 매수"]


# ── 아레나 PR M15 — 4번째 서브탭 '관심종목' · 탭 건수 배지 ──
def test_m15_template_css_js_static():
    html = _read("templates/ai_bots.html")
    st = html[html.index('id="arSubtabs"'):html.index('id="arSubpanel"')]
    order = [st.index(f'data-t="{t}"') for t in ("positions", "watch", "journals", "orders")]
    assert order == sorted(order)
    for cid in ("arCntPositions", "arCntWatch", "arCntJournals", "arCntOrders"):
        assert f'class="ar-subtab-n" id="{cid}"' in st, cid
    assert '<span class="ar-subtab-l">관심종목</span>' in st and 'id="arJournalTab">매매일지</span>' in st
    assert "arena.js?v=18" in html
    css = _read("static/css/style.css")
    m15 = css[css.index("아레나 PR M15"):]
    for s in (".ar-subtab-n {", ".ar-subtab-n[hidden] { display: none; }", ".ar-watch-table .c-stock { width: 68%; }",
              ".ar-watch-table .c-px { width: 32%; }", "tabular-nums"):
        assert s in m15, s
    assert "gradient" not in m15 and "@media" not in m15.replace("@media (prefers-reduced-motion: reduce)", "")
    js = _read("static/js/arena.js")
    assert js.count("innerHTML") == 0 and "paper_only" not in js and not re.findall(r"https?://[A-Za-z0-9.-]+", js)
    for s in ("else if (S.subtab === 'watch') setKids(p, watchView(d));", "stackTable('ar-watch-table'",
              "'등록된 관심종목이 없습니다.'", "'w:' + w.ticker + ':px'", "k.startsWith('w:')", "renderTabCounts(d);",
              "set('#arCntWatch', (d.watchlist || []).length);"):
        assert s in js, s


def test_m15_watch_view_node():
    node = shutil.which("node")
    if not node:
        return
    harness = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[2], 'utf8');
function mk(tag) {
  const n = { tag, kids: [], attrs: {}, dataset: {}, className: '', textContent: '', ev: {}, classList: { add() {}, remove() {} },
    setAttribute(k, v) { this.attrs[k] = v; }, addEventListener(k, f) { this.ev[k] = f; },
    appendChild(c) { this.kids.push(c); return c; }, append(...xs) { xs.forEach((x) => this.kids.push(typeof x === 'string' ? { tag: '#text', textContent: x } : x)); },
    querySelector() { return null; } };
  return n;
}
global.window = { location: { origin: 'https://example.test' } };
global.document = { readyState: 'complete', querySelector: () => null, querySelectorAll: () => [],
  createElement: mk, createTextNode: (t) => ({ tag: '#text', textContent: t }) };
global.location = { search: '', hash: '', href: 'https://example.test/ai-bots' };
eval(src);
const A = window.__arena;
const txt = (n) => n.tag === '#text' ? n.textContent : (n.textContent || '') + (n.kids || []).map(txt).join('');
const find = (n, cls, out = []) => { if (n.className && n.className.split(' ').includes(cls)) out.push(n); (n.kids || []).forEach((k) => find(k, cls, out)); return out; };
const wv = A.watchView({ watchlist: [
  { ticker: '005930.KS', name: '삼성전자', market: 'KR', price: '70100.0000', currency: 'KRW' },
  { ticker: 'NVDA', name: 'Nvidia (엔비디아)', market: 'US', price: '180.5', currency: 'USD' },
  { ticker: 'MSFT', name: '', market: 'US', price: null, currency: 'USD' } ] });
const tbl = wv.kids[0], rows = tbl.kids[1].kids;
const empty = A.watchView({ watchlist: [] }), empty2 = A.watchView({});
console.log(JSON.stringify({
  wrap: wv.className, tbl: tbl.className, ths: tbl.kids[0].kids[0].kids.map((th) => [th.className, txt(th)]),
  n: rows.length, cells: rows.map((r) => r.kids.length), r: rows.map(txt),
  ticks: rows.map((r) => find(r, 'ar-price-tick').length), muted: find(rows[2], 'ar-muted').length,
  e: [empty.className, empty.textContent, empty2.textContent],
}));
"""
    hp = os.path.join(ROOT, "tests", "_arena_m15_harness.js")
    with open(hp, "w", encoding="utf-8") as f:
        f.write(harness)
    try:
        r = subprocess.run([node, hp, os.path.join(ROOT, "static", "js", "arena.js")], capture_output=True, text=True, timeout=60)
    finally:
        os.remove(hp)
    assert r.returncode == 0, r.stderr[-800:]
    o = json.loads(r.stdout.strip().splitlines()[-1])
    assert "ar-stack-wrap" in o["wrap"] and o["tbl"] == "ar-table ar-stack ar-watch-table"
    assert o["ths"] == [["c-stock", "관심종목"], ["c-px ar-num", "현재가"]]
    assert o["n"] == 3 and o["cells"] == [2, 2, 2]
    assert "삼성전자" in o["r"][0] and "005930.KS" in o["r"][0] and "KR" in o["r"][0] and "70,100원" in o["r"][0]
    assert "Nvidia (엔비디아)" in o["r"][1] and "$180.50" in o["r"][1] and "US" in o["r"][1]
    assert "MSFT" in o["r"][2] and o["r"][2].endswith("-") and o["muted"] == 1
    assert o["ticks"] == [1, 1, 0]
    assert o["e"] == ["ar-empty", "등록된 관심종목이 없습니다.", "등록된 관심종목이 없습니다."]


# ── 아레나 PR M16 — 4개 서브탭 시안 C (간결 라벨 · 슬림 숫자 · 모바일 균등 배분) ──
def test_m16_subtabs_short_labels_slim_counts_container():
    html = _read("templates/ai_bots.html")
    st = html[html.index('id="arSubtabs"'):html.index('id="arSubpanel"')]
    labels = re.findall(r'<span class="ar-subtab-l"[^>]*>([^<]*)</span>', st)
    assert labels == ["보유", "관심종목", "매매일지", "체결내역"]
    assert 'id="arJournalTab">매매일지</span>' in st and "보유 포지션" not in st and "매매·체결 내역" not in st
    assert "arena.js?v=18" in html
    js = _read("static/js/arena.js")
    assert "$('#arJournalTab').textContent" not in js and "' 매매일지'" not in js
    assert "if (pts.length === 1) pts.unshift({ time: pts[0].time - 86400, value: 0 });" in js
    assert js.count("innerHTML") == 0 and "paper_only" not in js and not re.findall(r"https?://[A-Za-z0-9.-]+", js)
    css = _read("static/css/style.css")
    rule = re.search(r"\.ar-subtab-n \{[^}]*\}", css[css.index("아레나 PR M15"):]).group(0)
    for s_ in ("background: transparent", "border-radius: 0", "padding: 0", "min-width: 0", "font-size: 11.5px",
               "vertical-align: baseline", "tabular-nums"):
        assert s_ in rule, s_
    assert ".ar-subtab.active .ar-subtab-n { color: #7EB3FF; }" in css
    m16 = css[css.index("아레나 PR M16"):]
    assert "@container ar-ins (max-width: 460px)" in m16
    for s_ in (".ar-subtabs { justify-content: space-between; gap: 2px; overflow-x: visible; }",
               ".ar-subtab { flex: 1 1 auto; padding: 0 3px; font-size: 12px; letter-spacing: -0.02em; }",
               ".ar-subtab-n { margin-left: 3px; font-size: 11px; }"):
        assert s_ in m16, s_
    assert "gradient" not in m16 and "@media" not in m16.replace("@media (prefers-reduced-motion: reduce)", "")
    # 461px↑ 기본은 그대로 (좌측 정렬 · padding 0 12px)
    assert "padding: 0 12px" in re.search(r"\.ar-subtab \{[^}]*\}", css).group(0)



def test_m19_round_ui_static():
    js = _read("static/js/arena.js")
    assert "innerHTML" not in js and "paper_only" not in js
    for s in ("roundMarks", "ar-round-txt", "ar-dead-txt", "ar-adm-respawn-banner", "/admin/overview", "1억 리셋 확인", "회차 부활"):
        assert s in js, s
    assert "arena.js?v=18" in _read("templates/ai_bots.html")
    css = _read("static/css/style.css")
    m19 = css[css.index("아레나 PR M19"):]
    for s in (".ar-round-txt", ".ar-dead-txt", ".ar-adm-respawn-banner"):
        assert s in m19, s
    assert "gradient" not in m19 and "@media" not in m19.replace("@media (prefers-reduced-motion: reduce)", "")


def test_m19_round_marks_node():
    node = shutil.which("node")
    if not node:
        return
    harness = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[2], 'utf8');
global.window = { location: { origin: 'https://example.test' } };
function mk(tag) { return { tag, kids: [], className: '', textContent: '', dataset: {}, style: {}, attrs: {},
  setAttribute(k, v) { this.attrs[k] = v; }, appendChild(c) { this.kids.push(c); return c; },
  addEventListener() {}, classList: { add() {}, remove() {}, toggle() {} } }; }
global.document = { readyState: 'complete', querySelector: () => null, querySelectorAll: () => [],
  createElement: mk, createTextNode: (t) => ({ tag: '#text', textContent: String(t) }) };
global.location = { search: '', hash: '', href: 'https://example.test/ai-bots' };
global.setTimeout = () => 0;
eval(src);
const R = window.__arena.roundMarks;
function flat(x) { if (!x) return []; if (Array.isArray(x)) return x.flatMap(flat); return [{ cls: x.className, text: x.textContent }]; }
console.log(JSON.stringify({
  one: flat(R({ attempt_no: 1 })), two: flat(R({ attempt_no: 2 })),
  dead: flat(R({ attempt_no: 1, can_respawn: true })), none: flat(R({})),
}));
"""
    hp = os.path.join(ROOT, "tests", "_arena_m19_harness.js")
    with open(hp, "w", encoding="utf-8") as f:
        f.write(harness)
    try:
        r = subprocess.run([node, hp, os.path.join(ROOT, "static", "js", "arena.js")], capture_output=True, text=True, timeout=60)
    finally:
        os.remove(hp)
    assert r.returncode == 0, r.stderr[-800:]
    o = json.loads(r.stdout.strip().splitlines()[-1])
    assert o["one"] == [] and o["none"] == []
    assert any("ar-round-txt" in k["cls"] and "2회차" in k["text"] for k in o["two"]), o
    assert any("ar-dead-txt" in k["cls"] and k["text"] == "파산" for k in o["dead"]), o
    assert not any("ar-round-txt" in k["cls"] for k in o["dead"]), o


def test_m24_apply_modal_cap_text():
    js = _read("static/js/arena.js")
    assert "계정당 10개까지 신청할 수 있습니다." in js and "계정당 3개까지" not in js
    assert "innerHTML" not in js and "paper_only" not in js
