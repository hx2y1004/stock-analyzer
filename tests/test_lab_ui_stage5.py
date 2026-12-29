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


def test_only_the_owner_gets_the_lab(page):
    gone = ('id="labCards"', "js/lab.js", "css/lab.css", 'id="abCards"', 'id="abModal"', "ai_bots.js", "AI 봇 검증")
    tabs = ('id="arTabQuant"', 'id="abQuantPane"')
    for q in ("?tab=lab", "?tab=quant", "?tab=lab&preview=1", "?tab=lab&old=1", ""):
        for kw in ({}, {"login": True}):
            html = page(q, **kw)
            assert not [m for m in MARKS + gone + tabs if m in html], (q, kw)
            assert not re.search(r'id="arenaPane"[^>]*\bhidden\b', html), q
        html = page(q, login=True, owner=True)
        assert all(html.count(m) == 1 for m in MARKS + tabs) and not [m for m in gone if m in html], q
        assert html.index('id="abQuantPane"') < html.index('id="laRoot"') < html.index('id="arenaPane"')
        assert html.index("js/ui.js") < html.index("js/arena.js") < html.index("js/lab_arena.js")
        lab = "tab=lab" in q or "tab=quant" in q
        assert bool(re.search(r'id="arenaPane"[^>]*\bhidden\b', html)) is lab and bool(re.search(r'id="abQuantPane"[^>]*\bhidden\b', html)) is not lab
    for p in ("templates/_lab.html", "static/js/lab.js", "static/css/lab.css"):
        assert not os.path.exists(os.path.join(ROOT, p)), p


# ── 2. 파일 규칙 ────────────────────────────────────────────────────────
def test_files():
    css, js, html = read("static", "css", "lab_arena.css"), read("static", "js", "lab_arena.js"), read("templates", "_lab_arena.html")
    assert "gradient" not in css and "transition: all" not in css and "@media" not in css
    assert css.count("{") == css.count("}")
    assert not re.search(r"rule_us_lead|rule_us_intraday|rule_kr_intraday", js + html)                # 규칙의 내부 이름
    names = set(re.findall(r'name="(\w+)"', html))
    assert not re.search("노코드|감시 봇", js + html) and all(t in html + js for t in ("+ 새 커스텀<", "새 커스텀 만들기", "커스텀 수정", ">커스텀 삭제<"))
    assert 'id="laRefresh"' not in html and "POLL_MS = 5000" in js and "매매일지" not in html + js
    z = node("out.f = Object.keys(L.toForm(L.BASE2));")                                               # 설정의 모든 칸이 화면에 있고, 화면의 모든 칸이 설정에 있음
    assert set(z["f"]) | {"name", "initial_krw"} == names and html.count('name="') == len(names)
    page = read("templates", "ai_bots.html")
    assert "lab_arena.css?v=9" in page and "lab_arena.js?v=13" in page and "width: 1120px" in css and "wait = 350" in js
    for i in set(re.findall(r"\$\('#(la\w+)", js)):
        assert f'id="{i}"' in html, i


# ── 3. 그리는 함수 (Node) ───────────────────────────────────────────────
def node(body):
    code = """const src = require('fs').readFileSync(0, 'utf8');
    global.window = {}; global.document = { querySelector: () => null, querySelectorAll: () => [] };
    eval(src); const L = window.__labArena; const out = {};
    const rule = (o) => ({ type: 'rule', id: 'us-lead', name: '실적 주도주', preview: true, ret: 1.4, eq: 101400000, holds: 1, mdd: -0.5, start: '2026-12-28', color: '#38bdf8', data: [], index: { name: 'SPY(원화)', data: [] }, ...o });
    const acct = (o) => ({ type: 'rule', id: 1, key: 'lab-us-lead', name: '실험실 실적 주도주', equity_krw: 101400000, positions_count: 1, max_slots: 10, start_date: '2026-12-29', attempt_no: 1, ledger_return_pct: 2.2, arena_return_pct: 1.4, avg_gap_bps: 6.83, unfilled_pct: 11.111, daily_diffs: [], positions: [], ...o });
    const pos = (o) => ({ ticker: 'MSFT', name: 'A&B', part: '', shares: 10, avg: 420, price: 431.1, currency: 'USD', value: 6250950, ret: 2.41, ...o });
    const trade = (o) => ({ day: '2026-12-24', side: 'buy', ticker: 'MSFT', name: 'A&B', part: '', shares: 10, price: 420, why: '점검', currency: 'USD', ret: null, ...o });
    const bot = (o) => ({ type: 'nocode', id: 7, name: '눌림목 <img src=x onerror=1>', market: 'US', is_enabled: true, attempt_no: 3, return_pct: -1.5, equity_krw: 98500000, active_days: 4, clone_count: 2, positions_count: 1, max_slots: 5, watch_count: 6, ws_tier_count: 1, strategy_config: L.BASE, ...o });
    """ + body + "\nconsole.log(JSON.stringify(out));"
    r = subprocess.run(["node", "-e", code], input=read("static", "js", "lab_arena.js"), capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr[-800:]
    return json.loads(r.stdout)


def clean(*texts):
    for t in texts:
        assert not re.search(r"undefined|NaN|null|\[object|<img|<b>굵", t), t


def test_status_filter_and_list():
    z = node("""const dd = (g, n) => ({ avg_gap_bps: g, filled_count: n });
      const ov = { runner_enabled: true, preview: true, arena: [acct({ daily_diffs: [dd(6.83, 2)] })], rule_bots: [rule(), rule({ id: 'kr-small' }), rule({ id: 'hybrid', ret: null }), rule({ id: 'us-intraday' }), rule({ id: 'kr-intraday', preview: false })], nocode_bots: [bot(), bot({ id: 8, name: 'B', is_enabled: false, return_pct: 0, market: 'KR' })] };
      out.off = L.statusHtml(false); out.on = L.statusHtml(true); out.chips = L.chipsHtml(ov, 'nocode');
      out.all = L.listHtml(ov, 'all', 'n:7'); out.rule = L.listHtml(ov, 'rule', null); out.nocode = L.listHtml(ov, 'nocode', null); out.none = L.listHtml({ rule_bots: [], nocode_bots: [] }, 'nocode', null);
      out.live = L.listHtml({ ...ov, preview: false, runner_enabled: false }, 'all', null);
      out.err = L.listHtml({ rule_bots: [], nocode_bots: [bot()], errs: ['규칙 봇: 실패'] }, 'all', null); out.unknown = L.statusHtml(null);""")
    clean(*z.values())
    assert "규칙 봇: 실패" in z["err"] and "눌림목" in z["err"] and z["unknown"] == ""
    assert re.findall(r'ar-mkt">([^<]+)<', z["rule"]) == ["US", "KR", "KR+US", "US", "KR"]
    assert ">감시 전용<" in z["off"] and "LAB_RUNNER_ENABLED=0" in z["off"] and ">가동 중<" in z["on"]
    assert re.findall(r">([^<]+)</button>", z["chips"]) == ["전체 (7)", "정식 규칙 (5)", "커스텀 (2)"] and re.search(r'active" data-f="nocode" aria-pressed="true"', z["chips"])
    keys = lambda k: re.findall(r'data-key="([^"]+)"', z[k])
    assert keys("all") == ["r:us-lead", "r:kr-small", "r:hybrid", "r:us-intraday", "r:kr-intraday", "n:7", "n:8"] and keys("rule") == keys("all")[:5] and keys("nocode") == keys("all")[5:]
    assert z["all"].count("is-sel") == 1 and "눌림목 &lt;img" in z["all"] and "+1.40%" in z["all"] and "-1.50%" in z["all"] and "—" in z["rule"]
    assert "101,400,000원" in z["all"] and "98,500,000원" in z["all"]
    state = lambda k: [re.sub(r"<[^>]+>", "", x) for x in re.findall(r'<td class="ar-num la-st">(.*?)</td>', z[k])]
    assert state("all") == ["시험 중"] * 4 + ["가동 중"] * 2 + ["꺼짐"] and state("live")[-2:] == ["감시 전용", "꺼짐"] and "data-toggle" not in z["all"]
    assert "괴리" not in z["all"] + z["live"] and z["all"].count(">규칙 장부<") == 5 and z["live"].count(">규칙 장부<") == 4 and z["nocode"].count(">규칙 장부<") == 0
    assert "아직 커스텀 봇이 없습니다" in z["none"] and z["all"].count(">커스텀<") == 2 and z["all"].count(">규칙<") == 5


def test_chart_lines():
    z = node("""const kst = (s) => Date.parse(s + '+09:00') / 1000, p = (t, v) => ({ t: kst(t), cum_return_pct: v });
      out.curve = L.curveOf([p('2026-12-22T10:00:00', 0), p('2026-12-23T07:50:00', 1), p('2026-12-24T07:50:00', 2), p('2026-12-24T21:00:00', 2.5)]);
      out.first = L.curveOf([p('2026-12-24T10:00:00', 0), p('2026-12-24T10:05:00', -0.1)]); out.empty = L.curveOf(undefined);
      const D = (n) => Array.from({ length: n }, (_, i) => [new Date(Date.UTC(2026, 11, 24 - n + 1 + i)).toISOString().slice(0, 10), i / 10]), ix = (name, n) => ({ name, data: D(n) });
      const ov = { today: '2026-12-24', rule_bots: [rule({ data: D(40), index: ix('SPY(원화)', 40) }), rule({ id: 'kr-small', data: D(3), index: ix('KODEX200', 3) }), rule({ id: 'hybrid', data: D(2), index: ix('SPY · KODEX200 반반', 60), color: '"><img src=x>' }), rule({ id: 'us-intraday', data: [] })], nocode_bots: [bot({ return_pct: 9 }), bot({ id: 8 })] };
      const curves = { 7: { pts: out.curve } }, brief = (L) => L.map((x) => [x.id, x.data.length, x.data[x.data.length - 1][1], x.dash]);
      const all = L.linesOf(ov, 'all', curves); out.all = brief(all); out.week = brief(L.linesOf(ov, 'all', curves, 7)); out.nocode = brief(L.linesOf(ov, 'nocode', curves)); out.colors = all.map((x) => x.color);
      out.none = L.linesOf({ ...ov, rule_bots: [rule({ index: ix('KODEX200', 3) })], nocode_bots: [] }, 'all', {});
      out.legend = L.legendHtml(all, new Set(['i:SPY']), 'n:7');""")
    assert z["curve"] == [["2026-12-21", 0], ["2026-12-22", 1], ["2026-12-23", 2], ["2026-12-24", 2.5]] and z["first"] == [["2026-12-23", 0], ["2026-12-24", -0.1]] and z["empty"] == []
    assert z["all"] == [["r:us-lead", 40, 3.9, 0], ["r:kr-small", 3, 0.2, 0], ["r:hybrid", 2, 0.1, 0], ["n:7", 4, 9, 0], ["i:SPY", 40, 3.9, 2], ["i:KODEX200", 3, 0.2, 1]]
    assert [x[1] for x in z["week"]] == [8, 3, 2, 4, 8, 3] and [x[0] for x in z["nocode"]] == ["n:7", "i:SPY", "i:KODEX200"] and z["none"] == [] and z["colors"][2] == "#8b949e" and all(re.fullmatch(r"#[0-9a-f]{6}", c) for c in z["colors"])
    clean(z["legend"])
    assert z["legend"].count("<button") == 6 and "S&amp;P 500 (원화)" in z["legend"] and "코스피 200" in z["legend"] and z["legend"].count('class="dash') == 2
    assert re.findall(r'is-off" data-l="([^"]+)" aria-pressed="false"', z["legend"]) == ["i:SPY"] and re.findall(r'is-sel" data-l="([^"]+)"', z["legend"]) == ["n:7"]


def test_chart_lines_start_at_zero():
    """시작 직후: 점이 하나뿐인 봇도 시작일 전날의 0% 에서 이어짐. 기간을 자르면 붙이지 않음"""
    z = node("""const ix = { name: 'SPY(원화)', data: [['2026-12-28', -0.35], ['2026-12-29', -0.03]] }, ov = (o) => ({ today: '2026-12-29', nocode_bots: [], rule_bots: [rule({ data: [['2026-12-29', 0.91]], index: ix, ...o })] });
      const f = (o, d) => L.linesOf(ov(o), 'all', {}, d).map((x) => x.data);
      out.a = f({}); out.late = f({ start: '2026-10-01', data: [['2026-10-01', 1], ['2026-12-29', 2]] }, 7)[0]; out.none = f({ start: null })[0]; out.empty = f({ data: [], index: { name: 'SPY', data: [] } });""")
    assert z["a"] == [[["2026-12-27", 0], ["2026-12-29", 0.91]], [["2026-12-27", 0], ["2026-12-28", -0.35], ["2026-12-29", -0.03]]]
    assert z["late"] == [["2026-12-29", 2]] and z["none"] == [["2026-12-29", 0.91]] and z["empty"] == []


KV = r'<dt class="ar-b1-k"[^>]*>([^<]+)</dt><dd class="ar-b1-v [^"]*">(.*?)</dd>'
kv = lambda h: {k: re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", v)).strip() for k, v in re.findall(KV, h, re.S)}
def test_rule_book_detail():
    """아레나 계좌가 없는 봇: 서버가 준 장부 값을 그대로 + 규칙 장부 배지"""
    z = node("""const d = { eq: 101234567, cash: 3000000, parts: [], positions: [pos(), pos({ ticker: '005930.KS', name: '삼성전자', currency: 'KRW', avg: null, price: 70000, ret: null })], trades: [trade(), trade({ side: 'sell', ret: -3.2, why: '<i>10위 밖</i>' })], trades_total: 2 };
      const ov = { preview: true, runner_enabled: true, nocode_bots: [], arena: [acct()] }, D = { book: d, arena: [] };
      out.title = L.headHtml(ov, rule()); out.small = L.headHtml({ ...ov, preview: false }, rule({ id: 'kr-small', preview: false })); out.head = L.ruleB1(ov, rule(), D); out.early = L.ruleB1(ov, rule({ ret: null, eq: 1e8, holds: 0, start: null, mdd: null }), null);
      out.hold = L.ruleHold(D, false, 1, '', 'mv'); out.trades = L.ruleTrades(D, false);
      const two = { ...d, parts: [{ name: '미국', pct: 1.5 }, { name: '한국', pct: -0.4 }], positions: [pos({ part: '미국' })], trades: [...Array.from({ length: 40 }, () => trade({ part: '한국' })), trade({ part: '미국' })], trades_total: 41 };
      out.h2 = L.bookHold(two); out.t2 = L.bookTrades(two); out.day = L.bookHold({ ...two, parts: [{ name: '하루 보유', pct: 0 }, { name: '실적 급등주', pct: 0 }], positions: [] });
      out.none = L.bookHold({ ...d, positions: [] }) + L.bookTrades({ ...d, trades: [], trades_total: 0 });""")
    clean(*z.values())
    assert "시험 중" in z["title"] and ">규칙 장부<" in z["title"] and "data-act" not in z["title"] and "data-toggle" not in z["title"]                    # 규칙 봇은 읽기 전용
    assert ">규칙 장부<" in z["small"] and ">가동 중<" in z["small"]
    assert kv(z["head"]) == {"MDD": "-0.50%", "현금": "3,000,000원"}
    assert all(t in z["head"] for t in ("101,234,567원", "+1.40%", "2026-12-28 시작", "보유 2종목", "미국 40.3%", "국내 40.3%", "현금 19.4%"))
    assert "100,000,000원" in z["early"] and "보유 0종목" in z["early"] and "ar-mix" not in z["early"]
    assert all(t in z["hold"] for t in ("A&amp;B", "10주", "$420.00", "$431.10", "+2.41%", "6,250,950원", "+147,103원", "비중 6.2%", "70,000원")) and "la-part" not in z["hold"]
    assert "<details" not in z["hold"] + z["trades"] and z["hold"].count("ar-pos-table") == 1 and "c-stop" not in z["hold"] and "손절" not in z["hold"]      # 손절가도 산 날도 없으면 4열
    assert all(t in z["trades"] for t in ("매수", "매도", "-3.20%", "26.12.24", "&lt;i&gt;10위")) and "전체" not in z["trades"]
    part = lambda h: [re.sub(r"<[^>]+>", "", x) for x in re.findall(r'<h3 class="la-part">(.*?)</h3>', h)]
    assert part(z["t2"]) == ["미국 몫 보탠 수익률 +1.50%p", "한국 몫 보탠 수익률 -0.40%p"] and "la-part" not in z["h2"] and re.sub(r"<[^>]+>", " ", z["h2"]).split("종목")[0].split() == ["보탠", "수익률", "미국", "+1.50%p", "한국", "-0.40%p"]
    assert z["t2"].count("/stock/") == 31 and z["t2"].count("최근 30건만 표시") == 1 and "없습니다" not in z["t2"] and "하루 보유" in z["day"] and "보유 중인 종목이 없습니다" in z["day"]
    assert "보유 중인 종목이 없습니다" in z["none"] and "최근 매매가 없습니다" in z["none"]


ARENA_JS = """const ap = (o) => ({ ticker: 'NVDA', name: 'Nvidia', qty: 4, avg_price: '100', price: '125', market_value_krw: 700000, cost_basis_krw: 560000, currency: 'USD', opened_at: 1798470000, ...o });
      const od = (o) => ({ id: 1, ticker: 'NVDA', name: 'Nvidia', side: 'BUY', status: 'FILLED', fill_price: '100', fill_qty: 4, req_qty: 4, currency: 'USD', fx_rate: '1400', fee_krw: 280, tax_krw: 0, created_at: 1798470000, filled_at: 1798470000, ...o });
      const book = { eq: 5e7, cash: 1e6, parts: [], positions: [pos({ ticker: 'BOOK', name: '장부종목' })], trades: [trade({ ticker: 'BOOK' })], trades_total: 1 };
      const diff = { trade_date: '2026-12-29', ledger_return_pct: 2.2, arena_return_pct: 1.4, return_gap_pct: -0.8, avg_gap_bps: 16.5, filled_count: 4, unfilled_count: 1, unfilled_pct: 20 };
      const full = (o) => acct({ positions: [ap()], orders: [od()], journals: [], daily_diffs: [diff], stats: { mdd_pct: -1.5, win_rate_pct: 60, trades_closed: 5 }, ...o });
      const DAY = { id: 2, key: 'lab-us-day', name: '실험실 미국 하루 보유', equity_krw: 55000000, arena_return_pct: 10 }, EARN = { id: 3, key: 'lab-us-earn', name: '실험실 미국 실적 급등주', equity_krw: 47500000, arena_return_pct: -5 };
      const ovOf = (...a) => ({ preview: false, runner_enabled: true, today: '2026-12-29', nocode_bots: [], arena: a });
      """


def test_linked_bot_shows_one_arena_table():
    """아레나 계좌가 있는 봇: 위쪽 숫자와 보유 표는 아레나 하나, 규칙 장부는 접힘 안에만"""
    z = node(ARENA_JS + """const ov = ovOf(acct()), D = { book, arena: [full()] }, b = rule({ preview: false, ret: 9.99, eq: 1 });
      out.head = L.headHtml(ov, b); out.b1 = L.ruleB1(ov, b, D); out.early = L.ruleB1(ov, b, null); out.list = L.listHtml({ ...ov, rule_bots: [b] }, 'all', null);
      out.hold = L.ruleHold(D, true, 101400000, '', 'mv'); out.trades = L.ruleTrades(D, true);
      out.empty = L.ruleHold({ book, arena: [full({ positions: [] })] }, true, 1e8, '', 'mv'); out.err = L.ruleHold({ book, arena: [acct({ positions: undefined, error: '못 받음' })] }, true, 1e8, '', 'mv');
      out.on = [L.acctsOf(ov, b).length, L.acctsOf({ ...ov, preview: true }, b).length, L.acctsOf(ovOf(acct({ id: null, equity_krw: null })), b).length, L.acctsOf(ovOf(acct(DAY), acct({ ...EARN, id: null })), rule({ id: 'us-intraday' })).length, L.acctsOf(ov, rule({ id: 'hybrid' })).length];""")
    assert z.pop("on") == [1, 0, 0, 0, 0]                                       # 둘 가운데 하나만 있으면 아직 장부로
    clean(*z.values())
    assert ">규칙 장부<" not in z["head"] + z["list"] and "101,400,000원" in z["list"] and "+1.40%" in z["list"] and "9.99" not in z["list"] + z["b1"]
    assert all(t in z["b1"] for t in ("101,400,000원", "+1.40%", "2026-12-29 시작", "보유 1종목", "미국 0.7%", "현금 99.3%")) and "장부" not in z["b1"] and "괴리" not in z["b1"]
    assert kv(z["b1"]) == {"승률": "60.0% 청산 5건", "MDD": "-1.50%", "보유 슬롯": "1 / 10"} and "ar-mix" not in z["early"]
    for k, n in (("hold", 1), ("trades", 1)):
        main, fold = z[k].split("<details", 1)
        assert main.count("<table") == n and "/stock/NVDA" in main and "BOOK" not in main and "장부" not in main, k
        assert fold.startswith(' class="la-fold"><summary>규칙 장부') and "/stock/BOOK" in fold and "/stock/NVDA" not in fold, k          # open 없음 = 접힘
    fold = z["hold"].split("<details", 1)[1]
    assert "규칙 장부 비교 보기" in fold and "장부 1종목" in fold and "+2.20%" in fold and "+6.8bps" in fold and "+16.5bps" in fold and "11.11%" in fold
    assert "보유일" in z["hold"] and "자동 손절가" not in z["hold"] and "아레나 계좌에는 아직 보유 종목이 없습니다" in z["empty"] and "못 받음" in z["err"].split("<details")[0]


def test_two_accounts_are_merged():
    z = node(ARENA_JS + """const ov = ovOf(acct(DAY), acct(EARN)), b = rule({ id: 'us-intraday', preview: false, data: [['2026-12-29', 7]], start: '2026-12-28' });
      const D = { book, arena: [full(DAY), full({ ...EARN, positions: [ap({ ticker: 'TSM' })], orders: [od({ id: 9, ticker: 'TSM', created_at: 1798470100 })] })] };
      out.t = L.totalOf(ov, b); out.b1 = L.ruleB1(ov, b, D); out.all = L.ruleHold(D, true, 1025e5, '', 'mv'); out.one = L.ruleHold(D, true, 1025e5, '실적 급등주', 'mv'); out.trades = L.ruleTrades(D, true);
      const line = (o, c) => L.linesOf({ ...o, rule_bots: [b] }, 'all', c).filter((x) => x.id === 'r:us-intraday').map((x) => x.data);
      out.line = line(ov, { 2: { pts: [['2026-12-28', 0], ['2026-12-29', 4], ['2026-12-30', 8]] }, 3: { pts: [['2026-12-27', 0], ['2026-12-28', -2]] } }); out.wait = line(ov, { 2: { pts: [['2026-12-28', 0]] } }); out.book = line({ ...ov, arena: [] }, {});""")
    assert z["t"]["eq"] == 102500000 and round(z["t"]["ret"], 6) == 2.5
    assert z["line"][0][:2] == [["2026-12-27", 0], ["2026-12-28", -1]] and z["line"][0][-1][0] == "2026-12-29" and round(z["line"][0][-1][1], 6) == 2.5 and z["wait"] == [] and z["book"] == [[["2026-12-27", 0], ["2026-12-29", 7]]]
    clean(z["b1"], z["all"], z["one"], z["trades"])
    assert "102,500,000원" in z["b1"] and "+2.50%" in z["b1"] and kv(z["b1"])["계좌별 수익률"] == "하루 보유 +10.00%실적 급등주 -5.00%" and "보유 2종목" in z["b1"]
    main = lambda k: re.findall(r"/stock/(\w+)", z[k].split("<details")[0])
    assert main("all") == ["NVDA", "TSM"] and main("one") == ["TSM"] and main("trades") == ["TSM", "NVDA"] and z["all"].split("<details")[0].count("<table") == 1
    assert re.findall(r'<h4 class="la-part">([^<]+)<', z["all"]) == ["하루 보유", "실적 급등주", "규칙 장부 보유"]


def test_hybrid_merges_its_two_accounts_and_marks_delisted():
    z = node(ARENA_JS + """const K = { ...DAY, id: 7, key: 'lab-mix-kr', name: '실험실 혼합 한국' }, U = { ...EARN, id: 8, key: 'lab-mix-us', name: '실험실 혼합 미국' }, ov = ovOf(acct(K), acct(U)), b = rule({ id: 'hybrid', preview: false });
      const D = { book, arena: [full({ ...K, positions: [ap({ ticker: '111110.KQ', currency: 'KRW', delisted: true })] }), full({ ...U, positions: [ap({ ticker: 'TSM' })] })] };
      out.t = L.totalOf(ov, b); out.head = L.headHtml(ov, b); out.b1 = L.ruleB1(ov, b, D); out.hold = L.ruleHold(D, true, 1025e5, '', 'mv'); out.half = L.headHtml(ovOf(acct(K)), b);""")
    clean(z["head"], z["b1"], z["hold"])
    assert z["t"]["eq"] == 102500000 and round(z["t"]["ret"], 6) == 2.5 and ">규칙 장부<" not in z["head"]
    assert kv(z["b1"])["계좌별 수익률"] == "혼합 한국 +10.00%혼합 미국 -5.00%"
    main = z["hold"].split("<details")[0]
    assert "111110.KQ" in main and "TSM" in main and main.count("상장폐지") == 1


def test_arena_numbers_only_after_launch_and_only_for_linked_bots():
    from services import lab_rules as LR
    import bots.rule_launch as LA
    z = node("""const accts = %s.map((k, i) => acct({ key: k, id: i || null })); const ids = %s;
      out.before = ids.map((id) => L.linked({ preview: true, arena: accts }, { id }).length); out.after = ids.map((id) => L.linked({ preview: false, arena: accts }, { id }).map((a) => a.key));""" % (json.dumps([v[0] for v in LR.BOOKS.values()]), json.dumps(list(LA.SLUG))))
    assert z["before"] == [0] * 5
    want = {k: [v[0] for rb, v in LR.BOOKS.items() if rb.split("/")[0] == key] for k, key in LA.SLUG.items()}
    assert z["after"] == [want[k] for k in LA.SLUG] and [len(x) for x in z["after"]] == [1, 1, 2, 2, 1]            # 서버의 계좌 목록과 맞는지


def test_diffs_and_arena_holdings():
    z = node("""const row = (o) => ({ trade_date: '2026-12-24', ledger_return_pct: 2.2, arena_return_pct: 1.4, return_gap_pct: -0.8, avg_gap_bps: 16.5, filled_count: 4, unfilled_count: 1, unfilled_pct: 20, ...o });
      out.d = L.diffsHtml([row(), row({ trade_date: '2026-12-23', arena_return_pct: null, return_gap_pct: null, avg_gap_bps: null, unfilled_pct: null })]); out.none = L.diffsHtml([]);
      out.hold = L.holdHtml([{ ticker: 'MSFT', name: 'A&B', qty: 10, entry_price: '420.0000', price: '431.1000', market_value_krw: 5604300, cost_basis_krw: 5460000, currency: 'USD' }, { ticker: '005930.KS', name: '삼성전자', qty: 3, entry_price: '70000', price: null, market_value_krw: null, cost_basis_krw: 210000, currency: 'KRW' }]);""")
    clean(*z.values())
    assert all(s in z["d"] for s in ("2026-12-24", "-0.80%p", "+16.5bps", "4 / 1", "20.00%")) and "아직 비교한 날이 없습니다" in z["none"]
    assert all(s in z["hold"] for s in ("A&amp;B", "$420.00", "$431.10", "+144,300원", "+2.64%", "70,000원"))


def test_stack_position_table():
    """아레나 보유 표와 같은 5열. 손절가 칸은 켜진 추적선 → 고정 손절가 → 직접 관리"""
    z = node("""const p = (o) => ({ ticker: 'NVDA', name: 'Nvidia (엔비디아)', qty: 40, reserved_qty: 0, currency: 'USD', avg_price: '100', price: '125', stop_loss_price: '90', take_profit_price: '140', trailing_stop_price: null, trailing_activate_price: '110', peak_price: '130', market_value_krw: 25000000, cost_basis_krw: 20000000, ...o });
      window.renderStockLogo = (t, n, k) => `<i data-logo="${t}|${k}"></i>`;
      out.a = L.holdHtml([p()], 1e8); out.trail = L.holdHtml([p({ trailing_stop_price: '119.6' })], 1e8); out.none = L.holdHtml([p({ stop_loss_price: null, name: '<b>굵게</b>', reserved_qty: 15 })], 1e8); out.nopx = L.holdHtml([p({ price: null, market_value_krw: null })], null);
      out.empty = L.holdHtml([], 1); out.kr = L.stockCell('0080G0.KS', 'KODEX 방산'); out.same = L.stockCell('AAA', 'AAA');""")
    clean(*z.values())
    text = lambda h: re.sub(r"<[^>]+>", "", h)
    assert re.findall(r'<th scope="col" class="(c-\w+)', z["a"]) == re.findall(r'<td class="(c-\w+)', z["a"]) == ["c-stock", "c-px", "c-val", "c-pnl", "c-stop"]
    assert 'class="ar-table-wrap ar-stack-wrap la-scroll"><table class="ar-table ar-stack ar-pos-table"' in z["a"] and 'data-logo="NVDA|sm"' in z["a"]
    cells = [text(x) for x in re.findall(r"<td[^>]*>(.*?)</td>", z["a"], re.S)]
    assert cells == ["Nvidia (엔비디아)NVDA US · 40주평단 $100.00 · 손절 $90.00", "$125.00평단 $100.00", "25,000,000원비중 25.0% · 손절 $90.00", "25,000,000원+5,000,000원+25.00%", "$90.00여유 28.0%"]
    assert 'title="손절 $90.00 · 추적 발동가 $110.00 · 익절 $140.00 · 최고가 $130.00"' in z["a"]
    assert ">$119.60<" in z["trail"] and "여유 4.3%" in z["trail"] and "추적 익절선 $119.60" in z["trail"]
    assert 'c-stop ar-num ar-muted' in z["none"] and ">직접 관리<" in z["none"] and "· 40주 (매도대기 15)" in z["none"] and "&lt;b&gt;굵게" in z["none"]
    assert "여유" not in z["nopx"] and "비중 —" in z["nopx"] and "보유 중인 종목이 없습니다" in z["empty"]
    assert "ar-mkt ar-mkt-kr" in z["kr"] and "ar-stock-sub" in z["kr"] and "ar-stock-main" in z["same"] and z["same"].count(">AAA<") == 1


def test_hold_filter_sort_and_days():
    z = node("""Date.now = () => Date.parse('2026-12-29T03:00:00Z');        // 한국 12/29 낮 · 뉴욕 12/28 밤
      const P = [pos({ ticker: 'AAA', value: 100, ret: 5, since: '2026-12-24', plan: '1/26 점검' }), pos({ ticker: 'BBB', value: 300, ret: null }), pos({ ticker: '000660.KS', currency: 'KRW', value: 200, ret: -4, since: '2026-12-24' })];
      const d = { eq: 1000, parts: [{ name: '미국', pct: 1 }, { name: '한국', pct: 2 }], positions: P, trades: [] }, one = { ...d, parts: [], positions: P.slice(0, 2) }, two = { ...one, parts: [{ name: '하루 보유', pct: 0 }, { name: '실적 급등주', pct: 0 }], positions: [pos({ part: '하루 보유' }), pos({ part: '실적 급등주' })] };
      const order = (h) => [...h.matchAll(/\\/stock\\/([\\w.]+)"/g)].map((x) => x[1]);
      out.order = ['mv', 'up', 'down', 'zzz'].map((s) => order(L.bookHold(d, '', s))); out.us = order(L.bookHold(d, 'US', 'mv')); out.gone = order(L.bookHold(one, 'KR', 'mv')); out.days = L.bookHold(d, '', 'mv');
      out.stop = L.bookHold({ ...d, positions: [{ ...P[0], stop_loss_price: 400 }, P[1]] }, '', 'mv');
      out.tools = L.holdTools(d, 'KR', 'up'); out.none = L.holdTools(one, 'KR', 'mv'); out.parts = L.holdTools(two, '실적 급등주', 'mv'); out.single = L.holdTools({ ...one, positions: [P[0]] }, '', 'mv');
      out.arena = L.holdHtml([{ ticker: 'AAA', name: 'A', qty: 1, avg_price: '1', price: '1', market_value_krw: 1, cost_basis_krw: 1, currency: 'USD', opened_at: Date.parse('2026-12-28T15:00:00Z') / 1000 }], 10, { custom: false }); out.kept = P.map((p) => p.ticker);""")
    assert z["order"] == [["BBB", "000660.KS", "AAA"], ["AAA", "000660.KS", "BBB"], ["000660.KS", "AAA", "BBB"], ["BBB", "000660.KS", "AAA"]] and z["us"] == ["BBB", "AAA"] and z["gone"] == ["BBB", "AAA"]
    assert z["kept"] == ["AAA", "BBB", "000660.KS"]
    clean(z["days"], z["tools"], z["none"], z["parts"], z["stop"], z["arena"])
    assert ">보유일</th>" in z["days"] and "손절" not in z["days"] and all(t in z["days"] for t in (">D+4<", ">D+5<", ">2026-12-24<", 'title="1/26 점검"')) and z["days"].count("ar-muted") == 1
    assert ">자동 손절가</th>" in z["stop"] and "보유일" not in z["stop"] and "직접 관리" in z["stop"] and ">D+0<" in z["arena"]
    chips = lambda k: re.findall(r'aria-pressed="(\w+)">([^<]+)<', z[k])
    assert chips("tools") == [("false", "전체 3"), ("false", "미국 2"), ("true", "한국 1")] and re.findall(r'value="(\w+)"( selected)?>([^<]+)', z["tools"]) == [("mv", "", "평가금액순"), ("up", " selected", "수익률 높은순"), ("down", "", "수익률 낮은순")]
    assert chips("none") == [] and "la-sort" in z["none"] and chips("parts") == [("false", "전체 2"), ("false", "하루 보유 1"), ("true", "실적 급등주 1")] and z["single"] == ""


def test_tabs():
    z = node("""out.t = L.TABS;""")["t"]
    assert [[x[1] for x in z[k]] for k in ("rule", "nocode")] == [["보유", "체결내역", "규칙"], ["보유", "실시간 감시", "체결내역", "규칙"]]


def test_rule_cards_match_the_code():
    """화면에 적은 숫자가 실제 규칙과 같은지"""
    import bots.intraday_rule as IR
    import bots.rule_book as RB
    import bots.rule_core as RC
    import bots.rule_data as R
    import bots.rule_launch as LA
    import bots.rule_trader as T
    z = node("""for (const id of Object.keys(L.RULE_BOTS)) out[id] = [L.RULE_BOTS[id].line, L.rulesHtml(rule({ id }))]; out.un = ['', L.rulesHtml(rule({ id: 'x' }))];""")
    un = z.pop("un")
    assert set(z) == set(LA.SLUG) and "규칙 설명이 없습니다" in un[1]
    n = {k: v[1].count('class="la-rule"') for k, v in z.items()}
    assert n == {"us-lead": 4, "kr-small": 4, "hybrid": 8, "us-intraday": 8, "kr-intraday": 4} and all(v[0] for v in z.values())
    txt = {k: v[0] + " " + re.sub(r"<[^>]+>", "\n", v[1]) for k, v in z.items()}
    E, us, kr, lead, small = RC.EARN, IR.RULE["US"], IR.RULE["KR"], RB.Lead(), RB.Small()
    fee = lambda b: f"왕복 비용 {(b.bc + b.sc) * 100:.2f}%"
    day, etf = T.new_book("day", "US", 1), T.new_book("day", "KR", 1)
    want = {"us-lead": [f"{lead.n}종목 · 종목당 {100 // lead.n}%", f"{RC.CHECK['lead']}거래일마다 점검해 {2 * lead.n}위 밖", fee(lead)],
            "kr-small": [f"{small.n}종목 · 종목당 {100 // small.n}%", f"{RC.CHECK['small']}거래일(약 반년)마다 점검해 {2 * small.n}위 밖", f"최대 {T.BUY_DAYS}거래일에", fee(small)],
            "us-intraday": [f"최대 {day.n}종목 · 종목당 이 규칙 자금의 {100 // day.n}%", f"왕복 비용의 {us['times']:.0f}배", f"{E['rank']:,}위 안", f"{E['to20'] / 1e4:,.0f}만 달러", f"{E['rise']:.0%} 이상 오른", f"{E['hold']}거래일 뒤", fee(day)],
            "kr-intraday": [f"상위 {R.ETF_TOP}개", f"최대 {etf.n}종목 · 종목당 {100 // etf.n}%", fee(etf)]}
    want["hybrid"] = want["us-lead"] + want["kr-small"]
    for k, L in want.items():
        for t in L:
            assert t in txt[k], (k, t)
    assert us["buy"] == (375,) and us["sell"] == kr["sell"] == 30 and (kr["buy"][0], kr["buy"][-1], kr["buy"][1] - kr["buy"][0]) == (240, 370, 10) and kr["times"] == 1      # 15:45 · 10:00 / 13:00~15:10 · 9:30
    assert (E["signal"], E["sell"], E["half_sell"]) == ("10:00", "15:55", "12:55") and all(b.extra["start"] for b in (T.new_book("lead", "US", 1),))
    assert {s: c[2] for s, c in T.BOOKS["rule_hybrid"].items()} == {"us": 5e7, "kr": 5e7} and {c[2] for c in T.BOOKS["rule_us_intraday"].values()} == {5e7}


def test_custom_rule_cards():
    z = node("""const c = (o, e, x, w) => bot({ strategy_config: { ...L.BASE, ...o, entry: { ...L.BASE.entry, ...e }, exit: { ...L.BASE.exit, ...x }, watchlist: { ...L.BASE.watchlist, ...w } } });
      const H = (b) => L.rulesHtml(b) + L.headHtml({ nocode_bots: [b], rule_bots: [], runner_enabled: true }, b);
      out.a = H(c({ sessions: ['regular', 'pre'] }, {}, { stop_loss_pct: 7, take_profit_pct: 30, trailing_activate_pct: 10, trailing_stop_pct: 8, max_hold_days: 20 }, { source: 'manual', manual_tickers: ['NVDA', '<b>굵'], min_avg_turnover_20d: 50000000 }));
      out.b = H(c({ market: 'KR', sessions: ['regular'] }, { anchor: 'vwap' }, { force_close_eod: true, trailing_stop_pct: 5 }, { source: 'top_turnover' })); out.c = H(c({}, {}, { stop_loss_pct: 5 })); out.bad = L.rulesHtml(bot({ strategy_config: null })) + L.headHtml({ nocode_bots: [], rule_bots: [], runner_enabled: true }, bot({ strategy_config: null }));""")
    clean(*z.values())
    has = lambda k, *L: [t for t in L if t not in z[k]] == []
    assert z["a"].count('class="la-rule"') == 4
    assert has("a", "미국 정규장 · 프리마켓", "직접 고른 2종목: NVDA, &lt;b&gt;굵", "$50,000,000 이상", "최대 5종목 · 종목당 20%", "변동폭의 2.5배", "0.4% 더 내려와야", "30% 오르면 익절", "평단보다 10% 오른 뒤부터 최고가에서 8%", "20거래일째", "7% 내리면 손절", '<p class="ar-ins-strategy">미국 정규장 · 프리마켓 · 직접 고른 2종목 · 고점 대비 변동폭 2.5배 눌림 매수 · 손절 7%</p>')
    assert has("b", "한국 정규장", "거래대금 상위 15종목", "당일 VWAP 위에 있던", "±3%", "산 날 정규장 마감 전에 모두 매도", "가격 손절 없음") and "평단보다" not in z["b"] and "더 내려와야" not in z["b"]
    assert has("c", "미국 규칙 봇 후보 15종목", "익절 · 만기 조건 없음") and "설정을 읽지 못했습니다" in z["bad"]


def test_watch_reasons_and_slim_bar():
    z = node("""const it = (t, d, tier, reason) => ({ ticker: t, name: t, price: d == null ? null : 100 + d, target_price: d == null ? null : 100, distance_pct: d, tier, reason });
      const w = { at: 1766600000, dropped: 2, items: [it('AAA', 4, 'poll20s', '개장 5분 대기'), it('BBB', null, 'poll20s', '시세 없음'), it('CCC', -0.5, 'ws', 'VWAP 위에 있던 적 없음'), it('DDD', 1, 'poll20s', '<script>x</script>')] };
      out.w = L.watchHtml(w, bot()); out.kr = L.watchHtml({ at: 1, items: [it('005930.KS', 1, 'ws', '')] }, bot({ market: 'KR' })); out.off = L.watchHtml({ at: null, items: [] }, bot({ is_enabled: false })); out.wait = L.watchHtml(undefined, bot());
      out.head = L.headHtml({ nocode_bots: [bot()], runner_enabled: true }, bot({ is_enabled: false }));
      out.b1 = L.nocodeB1(bot(), { stats: { win_rate_pct: 60, trades_closed: 5, mdd_pct: -3.21 }, positions: [{ currency: 'USD', market_value_krw: 19700000 }] }); out.b0 = L.nocodeB1(bot(), null);""")
    clean(*z.values())
    assert "ar-table ar-stack la-watch" in z["w"] and z["w"].count("ar-mkt-us") == 4 and "ar-mkt-kr" in z["kr"]
    assert re.findall(r'/stock/(\w+)"', z["w"]) == ["CCC", "DDD", "AAA", "BBB"]                                    # 목표가에 가까운 순
    assert all(s in z["w"] for s in ("개장 5분 대기", "VWAP 위에 있던 적 없음", "시세 없음", "&lt;script&gt;", "-0.50%", "4.00%", "2종목 제외")) and "<script" not in z["w"]
    assert "티어" not in z["w"] and "101원" in z["kr"] and "$" not in z["kr"]
    assert "꺼진 봇은 감시하지 않습니다" in z["off"] and "아직 감시 기록이 없습니다" in z["wait"]
    assert "눌림목 &lt;img" in z["head"] and ">꺼짐<" in z["head"] and re.findall(r'data-toggle="(\d+)"[^>]*?( checked)? />', z["head"]) == [("7", "")]
    assert re.findall(r'data-act="(\w+)">([^<]+)<', z["head"]) == [("clone", "복제"), ("edit", "수정"), ("reset", "초기화"), ("delete", "삭제")]
    assert kv(z["b1"]) == {"승률": "60.0% 청산 5건", "MDD": "-3.21%", "감시 종목 수": "6종목", "보유 슬롯": "1 / 5"} and kv(z["b0"])["승률"] == "—"
    assert all(t in z["b1"] for t in ("98,500,000원", "3회차 · 가동 4일 · 복제 2개", "미국 20.0%", "국내 0.0%", "현금 80.0%"))


def test_orders():
    z = node("""const o = (x) => ({ id: 1, ticker: 'MSFT', name: 'A&B', side: 'BUY', status: 'FILLED', req_qty: 9, fill_qty: 7, limit_price: '99', fill_price: '100.5', currency: 'USD', realized_pnl_krw: null, reject_reason: null, journal_id: 3, created_at: 0, filled_at: 1766586600, ...x });
      out.a = L.ordersHtml([o(), o({ side: 'SELL', realized_pnl_krw: -12000, journal_id: 9 }), o({ status: 'CANCELLED', reject_reason: '<b>시간 초과</b>', created_at: 1766586600 })], [{ id: 3, headline: '목표가 도달' }]); out.none = L.ordersHtml([], []);
      out.many = L.ordersHtml(Array.from({ length: 40 }, () => o()), []);""")
    clean(*z.values())
    assert all(t in z["a"] for t in ("$100.50 × 7", "목표가 도달", "-12,000원", "취소", "지정 $99.00 × 9", "ar-ord-table", "ar-os-cancelled", "ar-mkt-us", "&lt;b&gt;시간 초과")) and z["a"].count("25.12.24 23:30") == 3
    assert "주문 내역이 없습니다" in z["none"] and z["many"].count("/stock/") == 30


# ── 자동 갱신 (Node) ────────────────────────────────────────────────────
def test_polling_only_while_visible():
    """보이는 동안 5초마다 목록 + 고른 봇, 겹치지 않고, 숨으면 멈추고 다시 보이면 바로 한 번"""
    code = """const src = require('fs').readFileSync(0, 'utf8'); let hidden = false, timer = null, calls = [], hold = null, wake;
    const mk = () => { const n = { dataset: {}, style: {}, hidden: false, innerHTML: '', textContent: '', scrollTop: 0, classList: { add() {}, remove() {}, toggle() {}, contains: () => false }, setAttribute() {}, removeAttribute() {}, getAttribute: () => null,
      addEventListener() {}, querySelector: () => mk(), querySelectorAll: () => [], contains: () => false, elements: [] }; return n; };
    const nodes = {}; const q = (s) => nodes[s] || (nodes[s] = mk());
    global.window = { addEventListener() {} }; global.document = { querySelector: q, querySelectorAll: () => [], get hidden() { return hidden; }, activeElement: null, addEventListener: (e, f) => { if (e === 'visibilitychange') wake = f; } };
    global.MutationObserver = class { observe() {} };
    global.setInterval = (f, ms) => { timer = { f, ms }; return 1; }; global.clearInterval = () => { timer = null; };
    const book = { preview: true, today: '2026-12-28', bots: [{ id: 'us-lead', name: 'L', ret: 0, eq: 1e8, holds: 0, color: '#38bdf8', data: [], index: { name: 'SPY(원화)', data: [] } }] };
    const detail = { eq: 1e8, cash: 1e8, positions: [], trades: [], trades_total: 0, parts: [] };
    global.fetch = async (u) => { calls.push(u); if (hold) await hold; return { ok: true, json: async () => u.endsWith('/overview') ? { runner_enabled: false, rule_bots: [], nocode_bots: [] } : u.endsWith('/lab') ? book : detail }; };
    const rest = () => new Promise((r) => setTimeout(r, 5)), take = () => { const c = calls.sort(); calls = []; return c; };
    (async () => { const out = {}; eval(src); await rest(); out.first = take(); out.ms = timer.ms;
      timer.f(); await rest(); out.tick = take(); let go; hold = new Promise((r) => { go = r; }); timer.f(); timer.f(); timer.f(); await rest(); go(); hold = null; await rest(); out.once = take();
      const old = timer.f; hidden = true; wake(); out.stopped = timer === null; old(); await rest(); out.hidden = take(); hidden = false; wake(); await rest(); out.back = take(); out.again = !!timer;
      console.log(JSON.stringify(out)); })();"""
    r = subprocess.run(["node", "-e", code], input=read("static", "js", "lab_arena.js"), capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr[-800:]
    z, three = json.loads(r.stdout), ["/api/arena/v1/lab/overview", "/api/bots/lab", "/api/bots/lab/us-lead"]
    assert z["ms"] == 5000 and z["first"] == z["tick"] == z["once"] == z["back"] == three
    assert z["stopped"] and z["hidden"] == [] and z["again"]


# ── 4. 입력칸 ↔ 설정 (서버 검사와 맞는지) ───────────────────────────────
def test_form_config_matches_the_server():
    from services import lab_config as LC
    z = node("""const f = (o) => ({ ...L.toForm(L.BASE), ...o }), t = (o, b) => L.toConfig(f(o), b), KR = { m_US: false, m_KR: true };
      out.base = L.BASE2; out.up = L.up(L.BASE);
      out.ok = [t({ stop_loss_pct: '7' }), t({ s_US_pre: true, s_US_after: true, take_profit_pct: '30', trailing_stop_pct: '8', trailing_activate_pct: '0', turn_US: '50,000,000' }),
        t({ ...KR, source: 'manual', manual_tickers: ' 005930.ks\\n000660.KS, 005930.KS', s_KR_nxt: true, max_hold_days: '5' }), t({ anchor: 'vwap', force_close_eod: true, pullback_atr: '' }), t({ ...KR, source: 'top_turnover', s_KR_regular: false, s_KR_nxt: true, max_hold_days: '3' }),
        t({ stop_loss_pct: '5', dry_run: true })];
      out.two = [t({ stop_loss_pct: '7' }, L.BASE2), t({ stop_loss_pct: '7', earnings_block: true }), t({ m_KR: true, m_KR_ETF: true, source: 'top_turnover', stop_loss_pct: '7', take_profit_pct: '9', pos_KR: '2', wt_US: '15', new_KR_ETF: '1', turn_KR: '1e9', max_candidates: '40', pins: 'nvda', reg_change_min_pct: '16', reg_turnover_usd_min: '200000', reg_turnover_usd_max: '5000000',
          exclude_non_common_us: true, exclude_my_holdings: true, row_missing: 'pass', s_US_after: true, exclude_half_day_after: true, win_from: '09:45', win_to: '15:30', index_drop_stop_pct: '2', big_loss_pause_pct: '3', halt_loss_cap_pct: '10', disclosure_block: true, trade_fill_enabled: true, fill_share: '0.1', limit_offset_pct: '-0.5' }),
        t({ anchor: 'high20_break', limit_offset_pct: '1', stop_loss_pct: '5' }), t({ source: 'manual', stop_loss_pct: '5', manual_tickers: Array.from({ length: 30 }, (_, i) => 'A' + String.fromCharCode(65 + i % 26) + String.fromCharCode(65 + i / 26)).join(' ') })];
      out.back = [...out.ok, ...out.two].map((x) => L.toConfig(L.toForm(x.config), x.config));
      out.bad = [t({}), t({ trailing_activate_pct: '5' }), t({ trailing_activate_pct: '5', stop_loss_pct: '5' }), t({ stop_loss_pct: '-5' }), t({ stop_loss_pct: 'x' }), t({ stop_loss_pct: '5', max_positions: '21' }), t({ stop_loss_pct: '5', max_positions: '2.5' }), t({ stop_loss_pct: '5', max_candidates: '51' }),
        t({ stop_loss_pct: '5', max_single_weight_pct: '' }), t({ stop_loss_pct: '5', s_US_regular: false }), t({ stop_loss_pct: '5', anchor: 'vwap', s_US_pre: true }), t({ stop_loss_pct: '5', ...KR }), t({ stop_loss_pct: '5', source: 'manual' }), t({ stop_loss_pct: '5', max_hold_days: '0' }),
        t({ stop_loss_pct: '5', m_US: false }), t({ stop_loss_pct: '5', anchor: 'high20_break' }), t({ stop_loss_pct: '5', win_from: '10:00' }), t({ stop_loss_pct: '5', reg_turnover_usd_min: '5', reg_turnover_usd_max: '1' }), t({ stop_loss_pct: '5', source: 'top_turnover', pins: 'A B C D E F G H I J K L M N O P' })];
      out.draft = L.toConfig(f({}), L.BASE, true); out.pro = [L.proCount(f({})), L.proCount(f({ pos_US: '2', index_drop_stop_pct: '3', pos_KR: '1' })), L.proCount(f({ anchor: 'high20_break', limit_offset_pct: '1' }))];
      const s = { ...L.BASE2, markets: ['US'], buy: { ...L.BASE2.buy, anchor: 'extended_close', order_near_pct: 3 }, exit: { ...L.BASE2.exit, tp_mode: 'stages', tp_stages: [{ pct: 5, sell_pct: 50 }] } }; out.keep = [s, L.toConfig(L.toForm(s), s).config];
      out.use = [L.usage(f({ s_US_pre: true })), L.usage(f({ anchor: 'vwap' })), L.usage(f({ ...KR, s_US_pre: true }))];""")
    assert LC.normalize_config(z["base"], need_exit=False) == z["base"] and LC.to_v2(LC.normalize_config({**z["up"], "exit": {**z["up"]["exit"], "stop_loss_pct": 5}}))["buy"] == z["up"]["buy"]
    for i, (x, y) in enumerate(zip(z["ok"] + z["two"], z["back"])):
        assert "error" not in x, x
        assert LC.normalize_config(x["config"]) == x["config"] == y["config"]                             # 그대로 저장하면 새 회차가 시작되지 않음
        assert x["config"]["version"] == (1 if i < len(z["ok"]) else 2)                                   # v1 로 적을 수 있는 예전 봇은 v1 그대로
    assert z["ok"][2]["config"]["watchlist"]["manual_tickers"] == ["005930.KS", "000660.KS"] and z["ok"][1]["config"]["sessions"] == ["regular", "pre", "after"]
    full = z["two"][2]["config"]
    assert full["markets"] == ["US", "KR", "KR_ETF"] and full["universe"]["max_watch_per_bot"] == 40 and full["buy"]["entry_window_ny"] == ["09:45", "15:30"] and full["exit"]["tp_mode"] == "single"
    assert LC.limits(full)["by_market"]["KR"] == {"positions": 2, "weight_pct": 20, "new_per_day": None} and LC.limits(full)["halt_weight_pct"] == 20 and z["two"][4]["config"]["universe"]["max_watch_per_bot"] == 30
    assert all(x.get("error") and x.get("field") and "config" not in x for x in z["bad"]) and "매도 조건을 하나 이상" in z["bad"][0]["error"] and z["bad"][0] == z["bad"][1]
    assert "config" in z["draft"] and z["pro"] == [0, 2, 0] and z["keep"][0] == z["keep"][1] and LC.pending(z["keep"][1])      # 화면에 없는 설정은 그대로 이어 감
    ext, vwap, kr = z["use"]
    assert ext["off"]["day"] and ext["show"]["extended_slippage_bps"] and vwap["off"]["sessions"] and not vwap["show"]["pullback_atr"] and not kr["ext"] and kr["off"]["pool"]


def test_evening_dip_preset_and_new_fields():
    from services import lab_config as LC
    from test_lab_phase2_pr2b import dip
    z = node("""const B = L.preset('dip'), f = (o, b = L.BASE2) => ({ ...L.toForm(b), ...o }), t = (o, b = L.BASE2) => L.toConfig(f(o, b), b), S3 = { tp_mode: 'fixed_stages', st1_pct: '5', st1_sell: '30', st2_pct: '10', st2_sell: '30', st3_pct: '20', st3_sell: '40' };
      out.krw = L.PRESETS.dip.krw; out.dip = t({}, B); out.low = t({ fill_share: '0.3' }, B); out.card = L.rulesHtml(bot({ strategy_config: B })); out.pro = L.proCount(L.toForm(B)) > 5;
      out.ok = [t(S3), t({ ...S3, st3_pct: '', st3_sell: '' }), t({ tp_mode: 'drop_retrace', tp_retrace_pct: '50' }), t({ tp_mode: 'atr_mult', tp_atr_mult: '2' }), t({ stop_loss_pct: '5', stop_close: true, hard_stop_pct: '12', vwap_loss: true }),
        t({ max_hold_days: '3', order_near_pct: '2', rsi_max: '70', above_ma50: true, ma120_rising: true, live_vol_ratio_min: '1.5', month_mdd_stop_pct: '10', swap_loss_pct: '7', halt_loss_cap_pct: '1', halt_all: true })];
      out.back = out.ok.map((x) => L.toConfig(L.toForm(x.config), x.config)); out.cards = out.ok.map((x) => L.rulesHtml(bot({ strategy_config: x.config }))).join('');
      out.moved = t({ anchor: 'vwap' }, L.toConfig(f({ max_hold_days: '3', order_near_pct: '2', vwap_loss: true }), L.BASE2).config);
      out.bad = [t({ ...S3, st2_pct: '4' }), t({ ...S3, st3_sell: '50' }), t({ tp_mode: 'fixed_stages' }), t({ tp_mode: 'drop_retrace' }), t({ tp_mode: 'drop_retrace', tp_retrace_pct: '50', anchor: 'high20_break', limit_offset_pct: '1' }), t({ stop_loss_pct: '5', stop_close: true }), t({ stop_loss_pct: '5', stop_close: true, hard_stop_pct: '4' }),
        t({ force_close_eod: true }, B), t({ m_KR: true }, B), t({ source: 'top_turnover' }, B), t({ s_US_after: false, s_US_regular: true }, B)];""")
    want = LC.normalize_config(dip())
    assert z["krw"] == 1_500_000 and z["dip"]["config"] == want == LC.normalize_config(z["dip"]["config"]) and {**want, "fill_share": .3} == z["low"]["config"] and z["pro"] and LC.pending(want) == []
    lim = LC.limits(want)
    assert (lim["positions"], lim["watch"], lim["by_market"]["US"]["weight_pct"], lim["halt_weight_pct"]) == (17, 50, 6, None)
    for x, y in zip(z["ok"], z["back"]):
        assert "error" not in x and LC.normalize_config(x["config"]) == x["config"] == y["config"], x
    assert z["ok"][1]["config"]["exit"]["tp_stages"] == [{"pct": 5, "sell_pct": 30}, {"pct": 10, "sell_pct": 30}] and LC.limits(z["ok"][5]["config"])["by_market"]["US"]["weight_pct"] == 2
    assert LC.normalize_config(z["moved"]["config"])["buy"]["order_near_pct"] is None
    assert all(x.get("error") and x.get("field") and "config" not in x for x in z["bad"]), z["bad"]
    clean(z["card"], z["cards"])
    assert all(t in z["card"] for t in ("그날 본장 급등주 50종목", "-5.0% 가격에 지정가 매수", "목표가의 2% 안으로", "뉴욕 16:01~17:15", "최대 17종목 · 종목당 6%")) and "준비 중" not in z["card"] + z["cards"]
    assert all(t in z["cards"] for t in ("+5.0% 에 30% · +10.0% 에 30%", "내려온 폭의 50%", "변동폭의 2배", "장중 비상 손절 12%", "VWAP 아래로", "50일선 위 · 120일선 상승 · RSI 70 이하", "종목당 최대 2%", "7% 넘게 잃은"))


def test_ai_fill_ui():
    html, js, css = read("templates", "_lab_arena.html"), read("static", "js", "lab_arena.js"), read("static", "css", "lab_arena.css")
    box = html[html.index('id="laAi"'):html.index("</section>", html.index('id="laAi"'))]
    assert html.index('id="laModal"') < html.index('id="laAi"') < html.index('id="laFormTabs"') and "✨ AI로 채우기" in box and 'id="laAiText"' in box and 'id="laAiGo"' in box and 'aria-live="polite"' in box
    assert len(re.findall(r'class="ar-chip">[^<]+<', box)) == 4 and "name=" not in box                  # 전략 글은 설정 칸이 아님
    assert "'/ai-draft', 'POST'" in js and "go.disabled = on" in js and ".la-ai-row" in css
    z = node("""out.h = L.aiHtml({ summary_1line: '급등주를 <b>싸게</b>', warnings: ['뺐습니다 <img>'], tweak_chips: [{ label: '손절 짧게', prompt: '손절을 "5%"로' }, { label: 'B', prompt: 'b' }, { label: 'C', prompt: 'c' }] });
      out.e = L.aiHtml({ summary_1line: '', warnings: [], tweak_chips: [] }).trim();""")
    clean(z["h"])
    assert "급등주를 &lt;b&gt;" in z["h"] and "뺐습니다 &lt;img&gt;" in z["h"] and z["h"].count("data-tweak=") == 3 and 'data-tweak="손절을 &quot;5%&quot;로"' in z["h"] and z["e"] == ""


def test_preview_and_v2_cards():
    z = node("""const row = (o) => ({ rank: 1, ticker: 'NVDA', name: 'A&B <i>', market: 'US', price: 100.5, change_pct: 2.5, daily_price: false, badges: [], blocked: null, ...o }), m = (o) => ({ positions: 3, weight_pct: 8, new_per_day: null, ...o });
      const p = (o) => ({ rows: [], matched: 0, missing: 0, limits: { positions: 5, watch: 15, by_market: { US: m() } }, breakeven: null, pending: [], price_at: 1766000000, dry_run_count: 0, ...o });
      out.a = L.previewHtml(p({ rows: [row({ badges: [{ kind: 'pin', label: '핀' }, { kind: 'earn', label: '실적 D-1' }], blocked: '실적 D-1' }), row({ rank: 2, ticker: '091160.KS', name: 'KODEX 반도체', market: 'KR_ETF', price: 41000, change_pct: null, daily_price: true })], matched: 30, missing: 7, dry_run_count: 2, limits: { positions: 4, watch: 15, by_market: { US: m(), KR_ETF: m({ positions: 1, new_per_day: 1 }) } }, breakeven: { win_rate_pct: 67.3, warn: true } }));
      out.b = L.previewHtml(p({ pending: ['나눠서 익절'], breakeven: { win_rate_pct: 34, warn: false } }));
      const c = { ...L.BASE2, markets: ['US', 'KR'], sessions: { US: ['regular', 'after'], KR: ['regular'] }, dry_run: true, buy: { ...L.BASE2.buy, anchor: 'high20_break', limit_offset_pct: 1, max_new_per_day_by_market: { US: 2, KR: null, KR_ETF: null } }, exit: { ...L.BASE2.exit, stop_loss_pct: 5 }, guardrails: { ...L.BASE2.guardrails, earnings_block: true } }, b = bot({ strategy_config: c, markets: ['US', 'KR'], dry_run: true, dry_run_count: 3 });
      out.c = L.rulesHtml(b) + L.headHtml({ nocode_bots: [b], rule_bots: [], runner_enabled: true }, b) + L.nocodeB1(b, null);""")
    clean(*z.values())
    assert all(t in z["a"] for t in ("2 / 조건에 맞는 30개", "전체 최대 4종목", "미국 최대 3종목 · 종목당 8%", "한국 ETF 최대 1종목 · 종목당 8% · 하루 신규 1종목", "67.3%", "la-bad", "제외 7개", "가상 매수 2건", "A&amp;B &lt;i&gt;", "la-pv is-off", "$100.50", "41,000원", "하루 한 번 받은 가격"))
    assert "최대 5종목 · 종목당 8%" in z["b"] and "나눠서 익절" in z["b"] and "저장해도 매수하지 않습니다" in z["b"] and "조건에 맞는 종목이 없습니다" in z["b"] and "절반 넘게" not in z["b"]
    assert all(t in z["c"] for t in ("미국 정규장 · 애프터마켓 · 한국 정규장", "그 가격의 1% 위까지", "하루 신규 미국 2종목", "실적 발표일 앞뒤 하루", '<span class="ar-badge">가상 매수</span>', "3건", "KR+US"))


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))


def test_partial_fill_label():
    z = node("""const o = (x) => ({ ticker: '005930.KS', name: '삼성전자', side: 'BUY', order_type: 'LIMIT', req_qty: 100, fill_qty: 30, fill_price: '70000', limit_price: '70000', currency: 'KRW', fee_krw: 1, created_at: 1, ...x });
      out.live = L.ordersHtml([o({ status: 'PARTIAL' })]); out.end = L.ordersHtml([o({ status: 'FILLED', reject_reason: 'partial_cancelled' })]); out.full = L.ordersHtml([o({ status: 'FILLED', fill_qty: 100 })]);
      const c = { ...L.BASE, trade_fill_enabled: true, fill_share: 0.1, exit: { ...L.BASE.exit, stop_loss_pct: 5 } }; out.cfg = L.toConfig(L.toForm(c), c).config; out.plain = L.toConfig(L.toForm({ ...L.BASE, exit: c.exit }), L.BASE).config;""")
    assert "부분 체결 (30/100주)" in z["live"] and "ar-os-pending" in z["live"] and "일부 체결 후 취소" not in z["live"]
    assert "부분 체결 (30/100주)" in z["end"] and "일부 체결 후 취소" in z["end"] and "부분 체결" not in z["full"]
    assert z["cfg"]["trade_fill_enabled"] is True and z["cfg"]["fill_share"] == 0.1 and "trade_fill_enabled" not in z["plain"]      # 화면에서 저장해도 꺼지지 않음
