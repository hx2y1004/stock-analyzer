"""/ai-bots 첫 탭 = AI 아레나 · 정량 봇 탭 이름 '실험실' (sa-v279, 네트워크 없음).

① 서버가 그려 보내는 첫 화면: 기본은 아레나, 소유자의 ?tab=lab 은 처음부터 실험실, 다른 사람은 늘 아레나 (실험실 탭 없음)
② arena.js 를 node 에서 실제로 실행해 주소별로 어느 탭이 열리는지 (봇 키 해시 = 홈 · 랭킹 · 예전 알림 링크)
③ ai_bots.js(화면에서는 더 불러오지 않음, 파일은 유지)는 실험실을 처음 열 때 한 번만 봇 API 를 부른다
④ 봇 알림 · 랭킹 링크는 실험실로
"""
import json
import os
import re
import shutil
import subprocess
import sys
from types import SimpleNamespace
from unittest import mock
from asset_ver import sw_ver, ver

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
for _k in ("BOT_SCHEDULER", "SECTORMAP_SCHEDULER", "SCREENER_SCHEDULER", "TRENDS_SCHEDULER"):
    os.environ.setdefault(_k, "0")
os.environ.setdefault("DISCLOSURES_ENABLED", "0")


def _read(*p):
    with open(os.path.join(ROOT, *p), encoding="utf-8") as f:
        return f.read()


def _node(src):
    node = shutil.which("node")
    if not node:
        print("  (node 없음 — 건너뜀)")
        return None
    r = subprocess.run([node, "-e", src], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert r.returncode == 0, r.stderr[-1500:]
    return json.loads(r.stdout.strip().splitlines()[-1])


def _tag(html, el_id):
    return re.search(r'<(?:div|button)[^>]*\bid="%s"[^>]*>' % el_id, html).group(0)


def _page(owner):
    import app as A
    user = SimpleNamespace(is_authenticated=owner, id=1, name="", email="", profile_image="", provider="")
    def get(url):
        with mock.patch.object(A, "_is_toss_owner", lambda: owner), mock.patch.object(A, "current_user", user):
            return A.app.test_client().get(url).get_data(as_text=True)
    return get


def test_visitors_have_no_lab():
    get = _page(False)
    for url in ("/ai-bots", "/ai-bots?tab=lab", "/ai-bots?tab=quant", "/ai-bots?tab=lab&preview=1", "/ai-bots?tab=lab&old=1"):
        html = get(url)
        assert not [x for x in ("arTabQuant", "abQuantPane", "laRoot", "lab_arena", "실험실", "ai_bots.js", "js/lab.js", "css/lab.css") if x in html], url
        assert 'class="ar-seg-btn active"' in _tag(html, "arTabArena") and not re.search(r"\shidden>$", _tag(html, "arenaPane")) and not re.search(r"\shidden>$", _tag(html, "arActions")), url


def test_lab_links_only_for_the_owner():
    """실험실로 가는 링크(랭킹 · 종목 상세)는 소유자에게만"""
    get, own = _page(False), _page(True)
    for url in ("/", "/stock/NVDA", "/trading"):
        assert "SA_LAB" not in get(url) and "window.SA_LAB = true" in own(url), url
    assert "lb-bot-more" not in get("/trading") and "tab=lab" not in get("/trading") and 'class="lb-link lb-bot-more"' in own("/trading")
    lb, main = _read("static", "js", "leaderboard.js"), _read("static", "js", "main.js")
    assert "r.is_bot && window.SA_LAB" in lb and lb.count("/ai-bots") == 1 and "${window.SA_LAB ? `<a class=\"bs-link\"" in main and main.count("/ai-bots") == 1
    row = re.search(r"const nameHtml = .*?;", lb, re.S).group(0)
    out = _node("const window = {}, _lbEsc = (x) => x, _lbName = (x) => x + '!'; const f = (r) => { %s return nameHtml; }; const b = { is_bot: true, bot_key: 'hybrid', nickname: 'B' }; const a = [f(b), f({ nickname: 'U' })]; window.SA_LAB = true; a.push(f(b), f({ nickname: 'U' })); console.log(JSON.stringify(a));" % row)
    assert out is None or out == ["B!", "U", '<a class="lb-bot-link" href="/ai-bots#hybrid">B!</a>', "U"]


def test_first_paint():
    get = _page(True)
    for url, lab in (("/ai-bots", False), ("/ai-bots?tab=arena", False), ("/ai-bots?tab=x", False), ("/ai-bots?tab=lab", True), ("/ai-bots?tab=quant", True)):
        html = get(url)
        assert html.index('id="arTabArena"') < html.index('id="arTabQuant"'), url
        assert ">실험실</button>" in html and "정량 봇 v2.3" not in html, url
        on, off = ("arTabQuant", "arTabArena") if lab else ("arTabArena", "arTabQuant")
        assert 'class="ar-seg-btn active"' in _tag(html, on) and 'aria-selected="true"' in _tag(html, on) and "tabindex" not in _tag(html, on), url
        assert 'class="ar-seg-btn"' in _tag(html, off) and 'aria-selected="false"' in _tag(html, off) and 'tabindex="-1"' in _tag(html, off), url
        hidden = {i: bool(re.search(r"\shidden>$", _tag(html, i))) for i in ("abQuantPane", "arenaPane", "arActions")}
        assert hidden == {"abQuantPane": not lab, "arenaPane": lab, "arActions": lab}, (url, hidden)


ARENA_STUB = r"""
const fs = require('fs'); const src = fs.readFileSync(%s, 'utf8');
function run(url, steps, noLab) {
  const labKids = ['abCompare'], out = [];
  const node = (id, extra) => Object.assign({ id, hidden: false, dataset: {}, classList: { toggle() {}, add() {}, remove() {} }, setAttribute() {}, addEventListener() {},
    querySelector() { return null; }, querySelectorAll() { return []; }, contains(n) { return !!n && labKids.includes(n.id); }, scrollIntoView() {} }, extra);
  const els = { abQuantPane: node('abQuantPane', { hidden: true }), arenaPane: node('arenaPane'), arActions: node('arActions'), abCompare: node('abCompare'), arBoard: node('arBoard') };
  if (noLab) { delete els.abQuantPane; delete els.abCompare; }
  const on = {}; let labStarts = 0;
  const location = new URL('https://example.test' + url);
  const history = { replaceState: (a, b, u) => { location.href = new URL(u, location.href).href; } };
  const document = { readyState: 'complete', visibilityState: 'hidden', addEventListener() {}, querySelector: (s) => (s[0] === '#' && ['abQuantPane', 'arenaPane', 'arActions'].includes(s.slice(1))) ? els[s.slice(1)] || null : null,
    querySelectorAll: () => [], getElementById: (i) => els[i] || null, createElement: () => node('') };
  const window = { SALab: { start() { labStarts++; } }, addEventListener: (e, f) => { on[e] = f; } };
  new Function('window', 'document', 'location', 'history', 'fetch', 'setInterval', 'setTimeout', src)(window, document, location, history, () => new Promise(() => {}), () => 0, () => 0);
  const st = () => [els.arenaPane.hidden ? 'lab' : 'arena', location.pathname + location.search + location.hash, els.arActions.hidden, labStarts > 0];
  out.push(st());
  for (const h of steps || []) { location.hash = h; on.hashchange(); out.push(st()); }
  return out;
}
"""


def test_which_tab_opens():
    out = _node(ARENA_STUB % json.dumps(os.path.join(ROOT, "static", "js", "arena.js")) + r"""
console.log(JSON.stringify([
  '/ai-bots', '/ai-bots?tab=arena', '/ai-bots#arena', '/ai-bots?tab=arena#baseline_quant', '/ai-bots#arBoard', '/ai-bots#_=_',
  '/ai-bots?tab=lab', '/ai-bots?tab=quant', '/ai-bots#baseline_quant', '/ai-bots?tab=lab#trend_long', '/ai-bots#abCompare',
].map((u) => run(u)[0]).concat(run('/ai-bots', ['#trend_long', '#arena', '#abCompare']))));
""")
    if out is None:
        return
    arena, lab = out[:6], out[6:11]
    assert [r[0] for r in arena] == ["arena"] * 6 and not any(r[2] for r in arena), arena
    assert not any(r[3] for r in arena), "아레나만 볼 땐 봇 데이터를 불러오지 않음"
    assert arena[0][1] == "/ai-bots" and arena[3][1] == "/ai-bots?tab=arena"                 # 기본 주소 그대로 · 남은 해시는 정리
    assert [r[0] for r in lab] == ["lab"] * 5 and all(r[2] and r[3] for r in lab), lab
    assert lab[2][1] == "/ai-bots?tab=lab#baseline_quant" and lab[3][1] == "/ai-bots?tab=lab#trend_long"   # 새로고침해도 실험실 유지
    # 아레나를 보던 중 봇 알림(/ai-bots#봇키)을 누르면 실험실로, #arena 면 다시 아레나로
    assert [r[0] for r in out[11:]] == ["arena", "lab", "arena", "lab"], out[11:]


def test_no_lab_pane_never_breaks():
    """실험실이 없는 화면: 어떤 주소 · 해시로 와도 오류 없이 아레나"""
    out = _node(ARENA_STUB % json.dumps(os.path.join(ROOT, "static", "js", "arena.js")) + r"""
console.log(JSON.stringify(['/ai-bots', '/ai-bots?tab=lab', '/ai-bots?tab=quant', '/ai-bots#hybrid', '/ai-bots?tab=lab#kr-small'].flatMap((u) => run(u, ['#us-lead', '#arena', '#abCompare'], true))));
""")
    if out is not None:
        assert len(out) == 20 and all(r[0] == "arena" and not r[2] and not r[3] for r in out), out


def test_lab_data_once():
    out = _node(r"""
const fs = require('fs'); const src = fs.readFileSync(%s, 'utf8');
function run(hidden) {
  const mk = () => { const e = { hidden: false, innerHTML: '', textContent: '', dataset: {}, classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } }, style: { setProperty() {} },
    addEventListener() {}, setAttribute() {}, getAttribute() { return null; }, querySelector() { return mk(); }, querySelectorAll() { return []; } }; return e; };
  const pane = mk(); pane.hidden = hidden; const urls = [];
  const document = { querySelector: (s) => s === '#abQuantPane' ? pane : mk(), querySelectorAll: () => [], addEventListener() {}, createElement: mk, getElementById: () => null, hidden: false };
  const window = { matchMedia: () => ({ matches: false, addEventListener() {} }), addEventListener() {} };
  new Function('window', 'document', 'location', 'history', 'fetch', 'matchMedia', src)(window, document, { hash: '', search: '' }, {}, (u) => { urls.push(u); return new Promise(() => {}); }, window.matchMedia);
  const first = urls.length; window.SALab.start(); window.SALab.start();
  return [first, urls];
}
console.log(JSON.stringify([run(true), run(false)]));
""" % json.dumps(os.path.join(ROOT, "static", "js", "ai_bots.js")))
    if out is None:
        return
    want = ["/api/ai-bots/overview", "/api/ai-bots/chart?period=ALL"]
    assert out[0] == [0, want]                 # 숨어 있으면 0건 → 처음 열 때 한 번만
    assert out[1] == [2, want]                 # ?tab=lab 으로 바로 열면 곧바로 1번, 다시 불러도 그대로


def test_bot_links_open_lab():
    import app as A
    from services import notifier
    sig = SimpleNamespace(id=1, ticker="NVDA", market="US", name="Nvidia", strategy_key="aggressive_momentum", status="STOP_LOSS", pnl_pct=-7.0,
                          exit_price=100.0, holding_days=3, status_reason="", reason="")
    for kind in ("signal_exit", "signal_cancel"):
        assert notifier.push_payload(sig, kind, "🔥 공격형 모멘텀 (AI)")["url"] == "/ai-bots?tab=lab#aggressive_momentum"
    items = [{"kind": "signal_new", "payload": {}}] * notifier.PUSH_BUNDLE_AT
    assert notifier.bundle_pushes(items)[0]["payload"]["url"] == "/ai-bots?tab=lab"
    with mock.patch.object(A, "_owner_user_ids", lambda: [7]), mock.patch.object(A.notifier, "notify_user") as nu:
        A._alert_owner("t", "b", "tag")
    assert nu.call_args.args[4] == "/ai-bots?tab=lab"
    assert '"/ai-bots?tab=lab", tag=f"bot-weekly-' in _read("bots", "bot_report.py")
    assert 'href="/ai-bots?tab=lab" class="lb-link lb-bot-more"' in _read("templates", "trading.html")

    # 예전에 저장된 알림(탭 없는 /ai-bots)도 실험실로 — 다른 링크는 그대로
    rows = [SimpleNamespace(id=i, kind="bot_risk", title="t", body="b", link=l, signal_id=None, is_read=False, created_at=None)
            for i, l in enumerate(("/ai-bots", "/ai-bots#trend_long", "/stock/NVDA", None))]
    fake = mock.MagicMock()
    q = fake.query.filter_by.return_value
    q.filter_by.return_value.count.return_value = 4
    q.order_by.return_value.limit.return_value.all.return_value = rows
    with A.app.test_request_context("/api/notifications"), mock.patch.object(A, "Notification", fake), mock.patch.object(A, "current_user", SimpleNamespace(id=1)):
        got = A.notifications_list.__wrapped__().get_json()
    assert [i["link"] for i in got["items"]] == ["/ai-bots?tab=lab", "/ai-bots#trend_long", "/stock/NVDA", None]


def test_versions():
    html = _read("templates", "ai_bots.html")
    assert ver(html, "arena.js") >= 19 and "ai_bots.js" not in html
    assert sw_ver(_read("static", "service-worker.js")) >= 305


if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-q"]))
