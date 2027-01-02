"""sa-v284 (2/5) 추세 탭 목록 개편 · ma50/view_state 배포 직후 1회 채움 — 네트워크 없는 단위 테스트.

① 채움 조건(_view_missing · _needs_build) · 워밍업 표시 · 같은 날 재확정이 기존 추세 3상태를 바꾸지 않음
② /screener 첫 탭 = 추세 셋업, 탭 순서, 예전 프리셋 링크  ③ 60점↑ 흑자 | 모두 보기 · 점수순 · 미국 전용 패턴 · 주소
④ 카드: 점수 칩, 보조 배지 제거, 한국식 색  ⑤ 필터 줄 줄바꿈 · 가드레일 · 버전
실행: python -m pytest tests/test_trend_list_sa284.py -q
"""
import json
import os
import re
import shutil
import subprocess
import sys

import pytest
from asset_ver import sw_ver, ver

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
from test_trend_view_fields_sa284 import A, TS, TrendSetup, db, market_bars, mini, setup_row, snap       # 인메모리 DB · 표본 일봉 공용

need_node = pytest.mark.skipif(not shutil.which("node"), reason="node 없음")


def _read(*p):
    with open(os.path.join(ROOT, *p), encoding="utf-8-sig") as f:
        return f.read()


JS = _read("static", "js", "screener.js")
CSS = _read("static", "css", "style.css")
COLS = [c.name for c in TrendSetup.__table__.columns if c.name not in ("id", "computed_at")]


def _node(src):
    r = subprocess.run(["node", "-e", src], capture_output=True, text=True, encoding="utf-8", timeout=60, cwd=ROOT)
    assert r.returncode == 0, r.stderr[-1500:]
    return json.loads(r.stdout.strip().splitlines()[-1])


# ── ① 배포 직후 1회 채움 ───────────────────────────────────────────────────────────
def _fresh_rows(n, filled=0):
    for i in range(n):
        db.session.add(setup_row(f"{100000 + i}.KS", base_date=TS.market_today("KR"), view=None, ma50=1.0 if i < filled else None))
    db.session.commit()


def test_view_missing_triggers_build_once():
    flags = {}
    with mini(flag_get=flags.get, flag_put=lambda k: flags.__setitem__(k, True)):
        _fresh_rows(10)
        TS._mark_score_current("KR"), TS._mark_state_filled("KR")               # 다른 조건은 모두 채워진 상태
        assert TS._view_missing("KR") is True and TS._needs_build("KR") is True
        TS._mark_view_filled("KR")
        assert flags["trend_view_v1:KR"] is True and TS._view_missing("KR") is False and TS._needs_build("KR") is False


def test_view_missing_when_only_a_few_filled():
    """재시작 때 스크리너 워밍업이 몇 종목의 ma50 만 먼저 채워도 채움이 필요하고, 확정이 한 번 돌았으면 필요 없다."""
    with mini(flag_get=lambda k: None):
        _fresh_rows(10, filled=4)
        assert TS._view_missing("KR") is True
        TrendSetup.query.update({"ma50": 1.0})
        db.session.commit()
        assert TS._view_missing("KR") is False and TS._view_missing("US") is False       # 행이 없는 시장은 _needs_build 의 다른 조건이 맡음

    def boom(k):
        raise RuntimeError("db")
    with mini(flag_get=boom):
        _fresh_rows(2)
        assert TS._view_missing("KR") is False                                          # 표시를 못 읽으면 돌리지 않음


def test_warm_marks_view_after_rebuild():
    flags, calls, saved = {}, [], (TS.rebuild, TS.time.sleep)
    TS.time.sleep = lambda s: None
    try:
        with mini(flag_get=flags.get, flag_put=lambda k: flags.__setitem__(k, True)):
            _fresh_rows(3)
            TS.rebuild = lambda m: calls.append(m) or False
            TS._warm()
            assert calls == ["KR", "US"] and not flags                                  # 실패면 표시를 남기지 않아 다음 시작 때 다시
            TS.rebuild = lambda m: calls.append(m) or True
            TS._warm()
            assert flags.get("trend_view_v1:KR") and flags.get("trend_view_v1:US")
            before = len(calls)
            TS._warm()
            assert calls[before:] == ["US"]                                             # 채운 시장은 다시 안 돌고, 행이 없는 시장만
    finally:
        TS.rebuild, TS.time.sleep = saved


def _rows():
    db.session.expire_all()
    return {r.ticker: {c: getattr(r, c) for c in COLS} for r in TrendSetup.query.all()}


def test_same_day_rebuild_fills_view_and_keeps_states():
    """배포 직후 재확정은 이미 확정한 날을 다시 확정한다. 저장된 순위는 '그날' 값이라 그대로 직전 순위로 쓰면 '강세 15위 밖' 이탈 임박이 지워진다."""
    data, flags, sleep, lost = market_bars(n=40), {}, TS.time.sleep, 0
    days = [x.date() for x in next(iter(data.values())).index][-12:]
    TS.time.sleep = lambda s: None
    try:
        with mini(universe=lambda m: [(t, t) for t in data], bot_lock=lambda: False, drop_unfinished=lambda m, d: d,
                  flag_put=lambda k: flags.__setitem__(k, True)):
            for d in days:
                cut = {t: x[x.index.date <= d] for t, x in data.items()}
                TS.D["download_daily"] = lambda part, **k: {t: cut[t] for t in part}
                assert TS.on_batch("KR", cut) == 40 and flags.pop("trend_view_v1:KR")    # 장 마감 확정도 표시를 남김
                if d == days[0]:                                                         # 첫날은 저장된 직전 순위가 없어 비교 대상 아님
                    continue
                want = _rows()
                lost += sum("15위 밖" in (r["trend_note"] or "") for r in want.values())
                # 컬럼만 추가된 배포 직후 모양 → 재확정
                TrendSetup.query.update({k: None for k in TS.VIEW_COLS})
                TrendSetup.query.filter_by(trend_state="uptrend").update({"view_state": "on", "view_since": TrendSetup.trend_since})
                db.session.commit()
                assert TS.rebuild("KR") is True
                got = _rows()
                for t, r in want.items():
                    assert {k: got[t][k] for k in COLS if k not in TS.VIEW_COLS} == {k: r[k] for k in COLS if k not in TS.VIEW_COLS}, (d, t)
                assert all(r["ma50"] for r in got.values())
                assert {t for t, r in got.items() if r["view_state"] == "pre"} >= {t for t, r in got.items() if r["trend_state"] == "turning_up"}
                for r in TrendSetup.query.all():                                         # 다음 날은 정상 배치 결과에서 이어감
                    for k in TS.VIEW_COLS:
                        setattr(r, k, want[r.ticker][k])
                db.session.commit()
    finally:
        TS.time.sleep = sleep
    assert lost >= 3                                                                     # 실제로 지워질 뻔한 표본이 있었음


# ── ② 첫 탭 · 순서 ───────────────────────────────────────────────────────────────
def _page(q=""):
    r = A.app.test_client().get("/screener" + q)
    assert r.status_code == 200
    return r.get_data(as_text=True)


def test_first_tab_is_trends():
    for q, want in {"": "trends", "?tab=trends": "trends", "?tab=screen": "screen", "?tab=disclosures": "disclosures", "?tab=theme-news": "theme-news",
                    "?tab=compare": "compare", "?tab=zzz": "trends", "?market=KR": "trends", "?preset=value": "screen", "?preset=trend_long": "trends", "?tab=screen&preset=trend_long": "trends", "?tab=trends&preset=x": "trends"}.items():
        h = _page(q)
        assert f'<body data-tab="{want}">' in h, q
        assert re.findall(r'class="sc-tab active" id="scTab-([\w-]+)"', h) == [want], q
        assert re.findall(r'aria-selected="true"', h).__len__() == 1
        assert [t for t in re.findall(r'id="scPanel-([\w-]+)" class="sc-panel"[^>]*?(?: hidden)?>', h)
                if not re.search(rf'id="scPanel-{t}"[^>]* hidden>', h)] == [want], q
    assert re.findall(r'<span class="sc-tab-l">([^<]+)</span>', _page()) == ["추세 셋업", "종목 스크리너", "공시·수주", "시황 · 뉴스", "종목 비교"]
    assert "const TABS = ['trends', 'screen', 'disclosures', 'theme-news', 'compare'];" in JS and "const S = { tab: 'trends'," in JS


# ── ③ 목록 기준 · 정렬 · 패턴 · 주소 ─────────────────────────────────────────────────
def test_filter_row_and_defaults():
    h = _page()
    row = h[h.index('<div class="tr-filter-row">'):h.index('<section class="tr-kpi"')]
    assert row.index('id="trMarket"') < row.index('id="trExclude"') < row.index('id="trPick"')
    assert '<div class="sc-seg" role="group" aria-label="목록 기준" id="trPick">' in row                    # .sc-seg → ui.js 가 움직이는 표시를 자동으로 붙임
    assert '<button type="button" data-pick="strong" class="active" aria-pressed="true">60점↑ 흑자</button>' in row
    assert '<button type="button" data-pick="all" aria-pressed="false">모두 보기</button>' in row
    assert re.search(r"const GROUPS = .*?'[^;]*\.sc-seg[ ,']", _read("static", "js", "ui.js"), re.S)
    assert re.findall(r'<option value="(\w+)">', h[h.index('id="trSort"'):h.index('id="trMore"')]) == ["score", "rs", "early", "risk", "return"]
    pats = h[h.index('id="trPatterns"'):h.index('id="trCriteria"')]
    assert re.findall(r'data-p="b2"[^>]*? hidden>([^<]+)<', pats) == ["주도주 Top 6"] and ">20일 돌파 · 강세 15%<" in pats
    assert "(B2)" not in h and "(B4)" not in h
    crit = h[h.index('id="trCriteria"'):h.index('id="trList"')]
    assert "보조 배지" not in crit and "60점↑ 흑자" in crit and "점수순" in crit and "이익 자료가 없는 종목은 모두 보기" in crit
    for s in ("돌파 전", "막 진입", "진행 중", "꺾임", "50일선"):
        assert s in crit, s
    for s in ("진입 대기", "추세 진행", "이탈 임박", "트레일링"):
        assert s not in crit, s


URL_JS = r"""
const src = require('fs').readFileSync('static/js/screener.js', 'utf8');
const grab = (a, b) => src.slice(src.indexOf(a), src.indexOf(b));
let location, document; const history = { replaceState: (a, b, u) => { location.out = u; } };
const store = { get: (k, d) => d };
const body = grab("  const TR_STATES = ", "  // ── 탭 ──") + '\n' + src.match(/^  function fixPattern\(\).*$/m)[0];
const run = (search, tab, edit) => { location = { search, pathname: '/screener', out: null }; document = { body: { dataset: { tab } } };
  const f = new Function('store', 'location', 'document', 'history', 'edit', body + '\n readUrl(); edit(S, fixPattern); writeUrl(); return S;');
  const s = f(store, location, document, history, edit || (() => {})); return [location.out, s.tab, s.tPick, s.tSort, s.tPattern, s.tMarket, s.presets.join(), s.tMoreOpen]; };
console.log(JSON.stringify([
  run('', 'trends'), run('?tab=trends&pick=all&sort=rs', 'trends'), run('?tab=trends&pick=zzz', 'trends'),
  run('?tab=trends&market=US&pattern=b2', 'trends'), run('?tab=trends&pattern=b2', 'trends'),
  run('?tab=trends&market=US&pattern=b2', 'trends', (S, fix) => { S.tMarket = 'KR'; fix(); }),
  run('?preset=value&market=KR', undefined), run('', undefined), run('?tab=screen', 'screen'),
  run('?preset=value,trend_long,,value,chart_shape', undefined)]));
"""


@need_node
def test_url_state():
    plain, every, bad, us_b2, all_b2, moved, preset, none, screen, many = _node(URL_JS)
    assert plain == ["/screener?tab=trends", "trends", "strong", "score", "all", "ALL", "", False]
    assert every[:4] == ["/screener?tab=trends&pick=all&sort=rs", "trends", "all", "rs"]
    assert bad[2] == "strong"
    assert us_b2[0] == "/screener?tab=trends&market=US&pattern=b2" and us_b2[4] == "b2" and us_b2[7] is True
    assert all_b2[0] == "/screener?tab=trends" and all_b2[4] == "all" and all_b2[7] is False                   # 전체 시장에서는 숨은 패턴 → 전체로
    assert moved[0] == "/screener?tab=trends&market=KR" and moved[4] == "all"
    assert preset[0] == "/screener?tab=screen&market=KR&preset=value" and preset[1] == "screen"            # tab 없는 예전 프리셋 링크
    assert none[1] == "trends" and screen[0] == "/screener?tab=screen"
    assert many[0] == "/screener?tab=screen&preset=value,chart_shape" and many[1] == "screen"               # 여러 프리셋: 중복 · 없앤 이름은 뺀다


LOAD_JS = r"""
const src = require('fs').readFileSync('static/js/screener.js', 'utf8');
const fn = src.slice(src.indexOf('  async function loadTrends('), src.indexOf('  function scheduleTrends('));
const paint = src.match(/^  function paintPick\(\) \{[\s\S]*?^  \}\n/m)[0];
const list = { attrs: { 'aria-busy': 'true' }, removeAttribute(k) { delete this.attrs[k]; } }, $ = () => list;
const S = { tPick: 'strong', trends: null, trendsLoading: false }, log = [], toasts = [];
const btn = (k) => ({ dataset: { pick: k }, on: null, classList: { toggle(c, v) { this.v = v; } }, setAttribute(k2, v) { this.on = v; } }), btns = [btn('strong'), btn('all')], $$ = () => btns;
let fail = null, gate = null;
const fetch = async (u, o) => { log.push([o.method, u]); if (gate) await gate; if (fail === u.split('pick=')[1]) return { ok: false, status: 500 }; return { ok: true, json: async () => ({ pick: u.split('pick=')[1], refresh: {} }) }; };
const toast = (m) => toasts.push(m), renderTrends = () => { paintPick(); }, writeUrl = () => {}, scheduleTrends = () => {}, refreshToast = () => log.push('toast');
eval(fn.replace('async function loadTrends', 'globalThis.loadTrends = async function') + '; globalThis.paintPick = ' + paint.trim().replace('function paintPick', 'function'));
const st = () => ({ pick: S.tPick, shown: S.trends && S.trends.pick, on: btns.filter((b) => b.on === 'true').map((b) => b.dataset.pick), busy: 'aria-busy' in list.attrs, log: log.splice(0), toasts: toasts.splice(0).length });
(async () => { const out = [];
  await loadTrends(); out.push(st());
  await loadTrends({ refresh: true }); out.push(st());
  let open; gate = new Promise((r) => { open = r; }); S.tPick = 'all'; list.attrs['aria-busy'] = 'true';
  const a = loadTrends(); S.tPick = 'strong'; loadTrends(); open(); gate = null; await a; out.push(st());          // 받는 동안 다시 바꿈
  S.tPick = 'all'; list.attrs['aria-busy'] = 'true'; fail = 'all'; await loadTrends(); out.push(st());             // 실패 → 보이는 목록에 맞춰 되돌림
  console.log(JSON.stringify(out)); })();
"""


@need_node
def test_load_follows_pick():
    first, refresh, race, fail = _node(LOAD_JS)
    assert first["log"] == [["GET", "/api/trends/setups?market=ALL&pick=strong"]] and first["shown"] == "strong"
    assert refresh["log"] == [["POST", "/api/trends/refresh?market=ALL&pick=strong"], "toast"]
    assert [x[1][-4:] for x in race["log"]] == ["=all", "rong"] and race["pick"] == race["shown"] == "strong" and race["busy"] is False
    assert fail == {"pick": "strong", "shown": "strong", "on": ["strong"], "busy": False, "log": [["GET", "/api/trends/setups?market=ALL&pick=all"]], "toasts": 1}


def test_score_order_uses_shown_score():
    """점수순 = 카드에 보이는 점수(가산 전). 장중 돌파를 맨 위로 올리지 않는다."""
    now = TS.datetime.utcnow()
    with mini():
        db.session.add_all([setup_row("A.KS", score=80), setup_row("B.KS", score=70), setup_row("C.KS", score=61, pivot=100.0, live_price=103.0, live_change_pct=3.0, live_at=now),
                            setup_row("D.KS", score=95, live_price=90.0, live_change_pct=-7.0, live_at=now, ma60=80.0)] + [snap(f"{k}.KS", 10.0) for k in "ABCD"])
        db.session.commit()
        for pick in ("strong", "all"):
            it = TS.payload("KR", pick=pick)["items"]
            assert [(d["ticker"], d["score_base"]) for d in it] == [("A.KS", 80), ("B.KS", 70), ("C.KS", 61), ("D.KS", 95)]      # 급락은 맨 뒤 그대로
            assert it[2]["phase"] == "early"
        assert "breakout_pin_min" not in TS.payload("KR")


# ── ④ 카드 ─────────────────────────────────────────────────────────────────────
CARD_JS = r"""
const src = require('fs').readFileSync('static/js/screener.js', 'utf8'), window = {};
const head = src.slice(src.indexOf('  const esc = '), src.indexOf('  const ICON_X')) + src.slice(src.indexOf('  const pct = '), src.indexOf('  const cap = '));
const card = src.slice(src.indexOf('  const TR_STATE_TXT = '), src.indexOf('  function trSummary(')) + src.slice(src.indexOf('  const trMa50 = '), src.indexOf('  function trToggle('));
const f = new Function('window', 'S', head + card + '; return trendCard;')(window, { tSort: 'score' });
const base = { ticker: 'NVDA', name: 'Nvidia', market: 'US', price: 105, change_pct: 1.2, ma20: 104, ma20_gap: 1, ma50: 100, ma50_gap: 5, score_base: 76, total_score: 81, bonus: 5, tech_score: 30, momentum_score: 26, fund_score: 20,
  rs_rank: 3, rs_pct: 1.2, rs_score: 20, sparkline: [0, 0.4, 1], view_days: 12, view_since: '2026-12-04', view_ret_pct: 4, view_mfe_pct: 6, view_new: false, high20: 110, high20_pct: -4, pivot: 110, pivot_kind: '20일 고가', badges: [] };
const st = (view_state, o) => f({ ...base, view_state, ...o }, 1);
console.log(JSON.stringify([st('on'), st('pre', { view_days: null }), st('broken', { view_broken_date: '2026-12-22', price: 98, ma50_gap: -2, sparkline: [1, 0.5, 0] }), st(null), st('on', { score_base: null }), st('on', { view_new: true, view_days: 1 }), st('on', { price: 102.5, ma50_gap: 2.5 })]));
"""


@need_node
def test_card_shows_score_and_no_sub_badge():
    on, pre, broken, none, blank, new, near = _node(CARD_JS)
    chip = '<span>NVDA<em class="tr-rs-chip" title="추세 점수 (기술 · 모멘텀 · 펀더멘탈, 100점 만점)">76점</em></span>'
    for h in (on, pre, broken, none):
        assert chip in h and "강세 3위</em>" not in h and "진입 적기" not in h and "꺾임 직전" not in h and "tr-sub" not in h
        assert "81점" not in h and "20일선)" not in h                                 # 가산 후 점수 · 20일선 매도선이 카드에 섞여 보이지 않음
    assert "tr-rs-chip" not in blank
    # 상태 4가지 (sa-v285)
    assert [re.search(r'<span class="tr-state ([\w-]+)">([^<]+)</span>', h).groups() for h in (on, pre, broken, new)] == [
        ("st-on", "진행 중 · D+12"), ("st-pre", "돌파 전"), ("st-broken", "꺾임 · D+12"), ("st-new", "막 진입 · D+1")] and "tr-state" not in none
    for s in ("tr-spark2", "$105.00", "+1.20%", "12.04 진입 →", "+4.0%", "최고 +6.0%", "tr-gauge", "매도선(50일선) 여유", "+5.0%", "$100.00"):
        assert s in on, s
    assert "20일 고가 돌파까지" in pre and "50일선 대비 +5.0%" in pre and "강세 상위 1%" in none and "돌파 기준가까지" in none
    assert "12.22 매도선(50일선) 이탈" in broken and "-2.0%" in broken
    assert '<b class="warn">+2.5%</b>' in near and '<b class="">+5.0%</b>' in on                       # 매도선까지 2.5% 이내면 강조
    # 가격 선 색은 상태와 관계없이 한국식 등락색
    assert 'stroke="var(--up)"' in on and 'stroke="var(--up)"' in pre and 'stroke="var(--down)"' in broken
    assert "추세 점수 76/100 (기술 30 · 모멘텀 26 · 펀더멘탈 20) · 선행지표 가산 +5" in on


def test_sub_badge_code_removed():
    for s in ("trSubBadge", "trRsChip", "꺾임 직전", "진입 적기"):
        assert s not in JS, s
    for s in (".tr-sub ", ".tr-sub.", ".tr-st-row", ".rs-top", ".rs-buf", ".rs-pct"):
        assert s not in CSS, s


def test_state_and_price_colours():
    """상태 배지는 앰버 · 파랑 · 초록 · 빨강, 가격 · 수익률은 한국식(상승 빨강 · 하락 파랑)."""
    rule = lambda sel: re.search(r"^%s \{([^}]*)\}" % re.escape(sel), CSS, re.M).group(1)
    tone = {"pre": "var(--yellow)", "new": "var(--info)", "on": "var(--green)", "broken": "var(--up)"}
    for k, c in tone.items():
        for sel in (f'.tr-states button.st-{k}[aria-pressed="true"]', f".tr-state.st-{k}", f".tr-guide-row.st-{k} dt"):
            assert c in rule(sel), (sel, rule(sel))
    for sel in (".tr-kpi-v.up", ".tr-kpi-x.up", ".tr-pr .up", ".tr-regime.on"):
        assert "var(--up)" in rule(sel), sel
    for sel in (".tr-kpi-v.down", ".tr-kpi-x.down", ".tr-pr .down", ".tr-regime.off"):
        assert "var(--down)" in rule(sel), sel
    assert "#22c55e" not in JS


# ── ⑤ 배치 · 가드레일 · 버전 ────────────────────────────────────────────────────────
def test_layout_guardrails_and_versions():
    row = re.search(r"^\.tr-filter-row \{([^}]*)\}", CSS, re.M).group(1)
    assert "flex-wrap: wrap" in row and "gap: 10px 16px" in row
    assert ".tr-patterns button[hidden] { display: none; }" in CSS                         # display 규칙이 hidden 을 이기지 않게
    chip = re.search(r"^\.tr-rs-chip \{([^}]*)\}", CSS, re.M).group(1)
    assert "font-variant-numeric: tabular-nums" in chip
    assert len(re.findall(r"@media[^{]*width", CSS)) <= 221 and CSS.count("gradient") <= 34 and not re.search(r"transition:\s*all", CSS)
    for t in ("ai_bots", "index", "portfolio", "screener", "trading"):
        assert ver(_read("templates", f"{t}.html"), "style.css") >= 267, t
    assert ver(_read("templates", "screener.html"), "screener.js") >= 56 and sw_ver(_read("static", "service-worker.js")) >= 305
    main = _read("static", "js", "main.js")
    assert '"arena"' not in main and "'arena'" not in main


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
