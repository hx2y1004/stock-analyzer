"""실험실 · 아레나 통합 5단계 — 소유자 전용 통합 실험실 화면 (_lab_arena.html · lab_arena.js · lab_arena.css). 네트워크 없음."""
import json
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import pytest

read = lambda *p: open(os.path.join(ROOT, *p), encoding="utf-8").read()
MARKS = ('id="laRoot"', 'id="laModal"', "lab_arena.js", "lab_arena.css")


# ── 1. 누구에게 보이는지 ────────────────────────────────────────────────
@pytest.fixture
def page(monkeypatch):
    import app as A

    class U:
        is_authenticated = False
        id, name, email, profile_image, provider = 1, "", "", "", ""

    who = {"owner": False, "u": U()}
    monkeypatch.setattr(A, "_is_toss_owner", lambda: who["owner"])
    monkeypatch.setattr(A, "current_user", who["u"])

    def get(q="?tab=lab", login=False, owner=False):
        who["u"].is_authenticated, who["owner"] = login, owner
        r = A.app.test_client().get("/ai-bots" + q)
        assert r.status_code == 200
        return r.get_data(as_text=True)
    return get


def test_only_the_owner_gets_the_files(page):
    for kw in ({}, {"login": True}):
        for q in ("?tab=lab", "?tab=lab&preview=1", ""):
            html = page(q, **kw)
            assert not [m for m in MARKS if m in html], (q, kw)
    html = page(login=True, owner=True)
    assert all(html.count(m) == 1 for m in MARKS)
    pane, arena = html.index('id="abQuantPane"'), html.index('id="arenaPane"')
    assert pane < html.index('id="laRoot"') < html.index('id="abCards"') < arena                       # 실험실 탭 맨 위, 예전 화면은 그 아래 그대로
    assert html.index("js/ui.js") < html.index("js/arena.js") < html.index("js/lab_arena.js")
    new = page("?tab=lab&preview=1", login=True, owner=True)                                          # 새 실험실 화면과 같이 있을 때도
    assert new.index('id="laRoot"') < new.index('id="labCards"') and "js/lab.js" in new


def test_everyone_else_sees_the_same_page_as_before(page):
    tpl = read("templates", "ai_bots.html")
    before = re.sub(r"\{%- if arena_is_admin %\}\n.*?\n\{%- endif %\}\n", "", tpl, flags=re.S)
    assert before.count("arena_is_admin") == 1 and "lab_arena" not in before
    import app as A
    from flask import render_template_string
    with A.app.test_request_context("/ai-bots?tab=lab"):
        kw = dict(arena_authenticated=False, arena_is_admin=False, new_lab=False)
        show = lambda t: render_template_string(t, logo_url_template="", **kw)
        assert show(before) == show(tpl)


# ── 2. 파일 규칙 ────────────────────────────────────────────────────────
def test_files():
    css, js, html = read("static", "css", "lab_arena.css"), read("static", "js", "lab_arena.js"), read("templates", "_lab_arena.html")
    assert "gradient" not in css and "transition: all" not in css and "@media" not in css
    assert css.count("{") == css.count("}")
    assert not re.search(r"rule_us_lead|rule_us_intraday|rule_kr_intraday", js + html)                # 규칙의 내부 이름
    names = set(re.findall(r'name="(\w+)"', html))
    used = set(re.findall(r"\['(\w+)', '(?:watchlist|entry|exit)', '[가-힣]", js))
    assert len(used) == 12 and used <= names and {"name", "initial_krw", "market", "source", "anchor", "manual_tickers", "force_close_eod", "s_regular", "s_pre", "s_after", "s_nxt"} <= names
    for i in set(re.findall(r"\$\('#(la\w+)", js)):
        assert f'id="{i}"' in html, i


# ── 3. 그리는 함수 (Node) ───────────────────────────────────────────────
def node(body):
    code = """const src = require('fs').readFileSync(0, 'utf8');
    global.window = {}; global.document = { querySelector: () => null, querySelectorAll: () => [] };
    eval(src); const L = window.__labArena; const out = {};
    const rule = (o) => ({ type: 'rule', id: 1, key: 'lab-us-lead', name: '실험실 실적 주도주', market: 'US', status: 'running', start_date: '2026-12-14', ledger_return_pct: 2.2, arena_return_pct: 1.4, avg_gap_bps: 6.83, unfilled_pct: 11.111, positions_count: 0, max_slots: 10, ...o });
    const bot = (o) => ({ type: 'nocode', id: 7, name: '눌림목 <img src=x onerror=1>', market: 'US', is_enabled: true, attempt_no: 3, return_pct: -1.5, active_days: 4, clone_count: 2, positions_count: 1, max_slots: 5, watch_count: 6, ws_tier_count: 1, strategy_config: L.BASE, ...o });
    """ + body + "\nconsole.log(JSON.stringify(out));"
    r = subprocess.run(["node", "-e", code], input=read("static", "js", "lab_arena.js"), capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr[-800:]
    return json.loads(r.stdout)


def clean(*texts):
    for t in texts:
        assert not re.search(r"undefined|NaN|null|\[object|<img|<b>굵", t), t


def test_status_filter_and_list():
    z = node("""const ov = { rule_bots: [rule(), rule({ key: 'lab-kr-day', id: null, market: 'KR', status: 'waiting', arena_return_pct: null, name: '실험실 한국 장중 ETF' })], nocode_bots: [bot(), bot({ id: 8, name: 'B', is_enabled: false, return_pct: 0, market: 'KR' })] };
      out.off = L.statusHtml(false); out.on = L.statusHtml(true); out.chips = L.chipsHtml(ov, 'nocode');
      out.all = L.listHtml(ov, 'all', 'n:7'); out.rule = L.listHtml(ov, 'rule', null); out.nocode = L.listHtml(ov, 'nocode', null); out.none = L.listHtml({ rule_bots: [], nocode_bots: [] }, 'nocode', null);""")
    clean(*z.values())
    assert "감시 전용 (LAB_RUNNER_ENABLED=0 · 신규 매수 정지, 기존 보유 자동 청산 유지)" in z["off"] and "노코드 감시 엔진 가동 중" in z["on"]
    assert re.findall(r">([^<]+)</button>", z["chips"]) == ["전체 (4)", "정식 규칙 (2)", "노코드 감시 (2)"] and re.search(r'active" data-f="nocode" aria-pressed="true"', z["chips"])
    keys = lambda k: re.findall(r'data-key="([^"]+)"', z[k])
    assert keys("all") == ["r:lab-us-lead", "r:lab-kr-day", "n:7", "n:8"] and keys("rule") == keys("all")[:2] and keys("nocode") == keys("all")[2:]
    assert z["all"].count("is-sel") == 1 and "눌림목 &lt;img" in z["all"] and "+1.40%" in z["all"] and "-1.50%" in z["all"] and "—" in z["rule"]
    assert "가동 중" in z["rule"] and "대기" in z["rule"] and "data-toggle" not in z["rule"]                    # 규칙 봇은 읽기 전용
    assert re.findall(r'data-toggle="(\d+)"[^>]*?( checked)? />', z["nocode"]) == [("7", " checked"), ("8", "")]
    assert "아직 감시 봇이 없습니다" in z["none"]


def test_rule_bot_kpis_and_diffs():
    z = node("""const row = (o) => ({ trade_date: '2026-12-24', ledger_return_pct: 2.2, arena_return_pct: 1.4, return_gap_pct: -0.8, avg_gap_bps: 16.5, filled_count: 4, unfilled_count: 1, unfilled_pct: 20, ...o });
      out.head = L.ruleHead(rule()); out.wait = L.ruleHead(rule({ id: null, status: 'waiting', ledger_return_pct: null, arena_return_pct: null, avg_gap_bps: null, unfilled_pct: null })) + L.waitHtml(rule({ start_date: null }));
      out.d = L.diffsHtml([row(), row({ trade_date: '2026-12-23', arena_return_pct: null, return_gap_pct: null, avg_gap_bps: null, unfilled_pct: null })]); out.none = L.diffsHtml([]);
      out.hold = L.holdHtml([{ ticker: 'MSFT', name: 'A&B', qty: 10, entry_price: '420.0000', price: '431.1000', market_value_krw: 5604300, cost_basis_krw: 5460000, currency: 'USD' }, { ticker: '005930.KS', name: '삼성전자', qty: 3, entry_price: '70000', price: null, market_value_krw: null, cost_basis_krw: 210000, currency: 'KRW' }]);""")
    clean(*z.values())
    assert re.findall(r"<span>([^<]+)</span><b class=\"[^\"]*\">([^<]+)</b>", z["head"]) == [("규칙 장부 수익률", "+2.20%"), ("아레나 실체결 수익률", "+1.40%"), ("평균 체결가 괴리", "+6.8bps"), ("미체결률", "11.11%")]
    assert "data-act" not in z["head"] and z["wait"].count("<b class=\"\">—</b>") == 4 and "시작 전입니다" in z["wait"]
    assert all(s in z["d"] for s in ("2026-12-24", "-0.80%p", "+16.5bps", "4 / 1", "20.00%")) and "아직 비교한 날이 없습니다" in z["none"]
    assert all(s in z["hold"] for s in ("A&amp;B", "$420.00", "$431.10", "+144,300원", "+2.64%", "70,000원"))


def test_position_bar():
    z = node("""const p = (o) => ({ ticker: 'NVDA', name: 'N', qty: 40, currency: 'USD', entry_price: '100', price: '105', stop_loss_price: '90', take_profit_price: '140', trailing_stop_price: null, trailing_activate_price: '110', peak_price: '106', market_value_krw: 105, cost_basis_krw: 100, ...o });
      const s = (o) => { const b = L.barOf(p(o)); return { m: b.marks.map((x) => [x.k, x.label, x.pos]), low: b.low && b.low.k, high: b.high && b.high.k, exits: b.exits }; };
      out.before = s({}); out.after = s({ price: '125', peak_price: '130', trailing_stop_price: '119.6' }); out.tight = s({ price: '125', peak_price: '130', trailing_stop_price: '88' });
      const none = { stop_loss_price: null, take_profit_price: null, trailing_activate_price: null, peak_price: null };
      out.none = s(none); out.nopx = s({ ...none, price: null }); out.html = L.barsHtml([p({ name: '<b>굵게</b>' })]); out.html2 = L.barsHtml([p({ trailing_stop_price: '119.6', price: '125' })]); out.html3 = L.barsHtml([p(none)]) + L.barsHtml([p({ ...none, price: null, market_value_krw: null })]); out.empty = L.barsHtml([]);""")
    b = z["before"]
    assert dict((k, (n, round(x))) for k, n, x in b["m"]) == {"stop": ("손절선", 0), "trail": ("추적 발동가", 40), "entry": ("진입가", 20), "now": ("현재가", 30), "peak": ("최고가", 32), "take": ("익절선", 100)}
    assert (b["low"], b["high"], b["exits"]) == ("stop", "take", True)
    a = z["after"]
    assert ("trail", "추적 익절선") in [(k, n) for k, n, _ in a["m"]] and a["low"] == "trail" and z["tight"]["low"] == "stop"      # 먼저 닿는(높은) 선까지 칠함
    assert z["none"]["exits"] is False and z["none"]["low"] is None and [round(x) for _, _, x in z["none"]["m"]] == [0, 100] and z["nopx"]["m"][0][2] == 50
    clean(z["html"], z["html2"], z["html3"], z["empty"])
    assert "추적 발동가" in z["html"] and "추적 익절선" not in z["html"] and "추적 익절선" in z["html2"] and "&lt;b&gt;굵게" in z["html"]
    assert all(s in z["html"] for s in ("$90.00", "-14.3%", "$140.00", "+33.3%", "$106.00", "40주", "+5.00%", 'class="la-mk la-mk-now')) and "가격으로 파는 조건 없음" in z["html3"] and "보유 종목이 없습니다" in z["empty"]


def test_watch_reasons_and_slim_bar():
    z = node("""const it = (t, d, tier, reason) => ({ ticker: t, name: t, price: d == null ? null : 100 + d, target_price: d == null ? null : 100, distance_pct: d, tier, reason });
      const w = { at: 1766600000, dropped: 2, items: [it('AAA', 4, 'poll20s', '개장 5분 대기'), it('BBB', null, 'poll20s', '시세 없음'), it('CCC', -0.5, 'ws', 'VWAP 위에 있던 적 없음'), it('DDD', 1, 'poll20s', '<script>x</script>')] };
      out.w = L.watchHtml(w, bot()); out.kr = L.watchHtml({ at: 1, items: [it('005930.KS', 1, 'ws', '')] }, bot({ market: 'KR' })); out.off = L.watchHtml({ at: null, items: [] }, bot({ is_enabled: false })); out.wait = L.watchHtml(undefined, bot());
      out.head = L.nocodeHead(bot({ is_enabled: false })) + L.slimHtml(bot());""")
    clean(*z.values())
    assert re.findall(r'/stock/(\w+)"', z["w"]) == ["CCC", "DDD", "AAA", "BBB"]                                    # 목표가에 가까운 순
    assert all(s in z["w"] for s in ("개장 5분 대기", "VWAP 위에 있던 적 없음", "시세 없음", "&lt;script&gt;", "-0.50%", "4.00%", "2종목 제외")) and "<script" not in z["w"]
    assert z["w"].count("1티어 WS") == 1 and z["w"].count("2티어 20초") == 3 and "101원" in z["kr"] and "$" not in z["kr"]
    assert "꺼진 봇은 감시하지 않습니다" in z["off"] and "아직 감시 기록이 없습니다" in z["wait"]
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", z["head"]))
    assert all(s in text for s in ("눌림목 &lt;img", "3회차", "가동 4일", "복제 2개", "보유 1 / 5", "WS / 감시 1 / 6", "꺼짐")) and re.findall(r'data-act="(\w+)"', z["head"]) == ["edit", "clone", "reset"]


# ── 4. 입력칸 ↔ 설정 (서버 검사와 맞는지) ───────────────────────────────
def test_form_config_matches_the_server():
    from services import lab_runner as RUN
    z = node("""const f = (o) => ({ ...L.toForm(L.BASE), ...o }), t = (o, b) => L.toConfig(f(o), b);
      out.ok = [t({ stop_loss_pct: '7' }), t({ s_pre: true, s_after: true, take_profit_pct: '30', trailing_stop_pct: '8', trailing_activate_pct: '0', min_avg_turnover_20d: '50,000,000' }),
        t({ market: 'KR', source: 'manual', manual_tickers: ' 005930.ks\\n000660.KS, 005930.KS', s_nxt: true, max_hold_days: '5' }), t({ anchor: 'vwap', force_close_eod: true, pullback_atr: '' }), t({ market: 'KR', source: 'top_turnover', s_regular: false, s_nxt: true, max_hold_days: '3' })];
      out.back = out.ok.map((x) => L.toConfig(L.toForm(x.config), x.config));
      out.bad = [t({}), t({ trailing_activate_pct: '5' }), t({ trailing_activate_pct: '5', stop_loss_pct: '5' }), t({ stop_loss_pct: '-5' }), t({ stop_loss_pct: 'x' }), t({ stop_loss_pct: '5', max_slots: '21' }), t({ stop_loss_pct: '5', max_slots: '2.5' }), t({ stop_loss_pct: '5', max_candidates: '16' }),
        t({ stop_loss_pct: '5', slot_weight_pct: '' }), t({ stop_loss_pct: '5', s_regular: false }), t({ stop_loss_pct: '5', anchor: 'vwap', s_pre: true }), t({ stop_loss_pct: '5', market: 'KR' }), t({ stop_loss_pct: '5', source: 'manual' }), t({ stop_loss_pct: '5', max_hold_days: '0' })];
      out.use = [L.usage(f({ s_pre: true })), L.usage(f({ anchor: 'vwap' })), L.usage(f({ market: 'KR', s_pre: true }))];""")
    for x, y in zip(z["ok"], z["back"]):
        assert "error" not in x, x
        assert RUN.validate_strategy_config(x["config"]) == x["config"] == y["config"]                             # 그대로 저장하면 새 회차가 시작되지 않음
    assert z["ok"][2]["config"]["watchlist"]["manual_tickers"] == ["005930.KS", "000660.KS"] and z["ok"][1]["config"]["sessions"] == ["regular", "pre", "after"]
    assert all(x.get("error") and "config" not in x for x in z["bad"]) and "매도 조건을 하나 이상" in z["bad"][0]["error"] and z["bad"][0] == z["bad"][1]
    ext, vwap, kr = z["use"]
    assert ext["off"]["vwap"] and ext["show"]["extended_slippage_bps"] and vwap["off"]["sessions"] and not vwap["show"]["pullback_atr"] and not kr["ext"] and kr["off"]["pool"]
    assert z["ok"][0]["config"]["exit"]["max_hold_days"] is None


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
