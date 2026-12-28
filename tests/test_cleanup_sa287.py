"""sa-v287 (5/5) 스크리너 프리셋 · 투자 판단 · 밸류에이션 · 차트 겹쳐 보기 정리 + 분기 매출 보완 (네트워크 없음).

실행: python -m pytest tests/test_cleanup_sa287.py -q
"""
import json
import os
import re
import shutil
import subprocess
import sys

import pandas as pd
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
from test_analyze_speed_sa274 import IX, _clean, _stmt, _wait_bg, fake, route  # noqa: F401  (/api/analyze 를 가짜 자료로 돌리는 공용 도구)
from test_trend_view_fields_sa284 import A, db, mini

import screening.screener as SC
from models import ScreenerSignal, ScreenerSnapshot


def _read(*p):
    with open(os.path.join(ROOT, *p), encoding="utf-8") as f:
        return f.read()


MAIN, CSS, INDEX = _read("static", "js", "main.js"), _read("static", "css", "style.css"), _read("templates", "index.html")
CHART, SCR, BOTS = _read("static", "js", "chart.js"), _read("static", "js", "screener.js"), _read("static", "js", "ai_bots.js")
need_node = pytest.mark.skipif(not shutil.which("node"), reason="node 없음")


def _node(js, **data):
    r = subprocess.run(["node", "-e", js], input=json.dumps(data), capture_output=True, text=True, cwd=ROOT, timeout=60)
    assert r.returncode == 0, r.stderr[-1500:]
    return json.loads(r.stdout)


def _between(s, a, b):
    i = s.index(a)
    return s[i:s.index(b, i)]


# ── §1 스크리너 프리셋 ───────────────────────────────────────────────────────────────
@pytest.fixture
def store(monkeypatch):
    with mini():
        monkeypatch.setitem(SC.D, "db", db)
        monkeypatch.setitem(SC.D, "Model", ScreenerSnapshot)
        monkeypatch.setitem(SC.D, "Signal", ScreenerSignal)
        for m, tail in (("KR", ".KS"), ("US", "")):
            db.session.add(ScreenerSnapshot(ticker="MO" + tail, name="MO", market=m, price=10.0, change_pct=5.0, volume_ratio=2.0,
                                            ma_aligned=True, rsi14=60.0, market_cap=1e9))
            db.session.add(ScreenerSnapshot(ticker="FLAT" + tail, name="FLAT", market=m, price=10.0, change_pct=0.1, volume_ratio=0.8,
                                            ma_aligned=False, rsi14=50.0, market_cap=2e9))
        db.session.commit()
        yield


def test_us_only_presets(store):
    by = {p["key"]: p for p in SC.PRESETS}
    assert "trend_long" not in by and len(by) == len(SC.PRESETS) == 10
    assert {k for k, p in by.items() if "KR" in (p.get("hide") or [])} == {"momentum_today", "breakout_volume"}
    assert {k: p["market"] for k, p in by.items() if p.get("market")} == {"momentum_today": "US", "breakout_volume": "US", "flow_double": "KR"}
    for k in ("momentum_today", "breakout_volume"):
        assert "미국 종목만" in by[k]["desc"]
        for m in ("ALL", "US"):
            out = SC.query({"preset": k, "market": m})
            assert [x["ticker"] for x in out["items"]] == ["MO"] and out["market"] == "US", (k, m)
    assert {x["ticker"] for x in SC.query({"market": "ALL"})["items"]} == {"MO", "MO.KS", "FLAT", "FLAT.KS"}      # 프리셋이 없으면 그대로
    out = SC.query({"preset": "trend_long", "market": "KR"})                                                     # 예전 API 주소도 오류 없이
    assert out["preset"] is None and len(out["items"]) == 2 and "rs_meta" not in out


PRESET_JS = r"""
const src = require('fs').readFileSync('static/js/screener.js', 'utf8');
const d = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const grab = (a, b) => { const i = src.indexOf(a); return src.slice(i, src.indexOf(b, i)); };
const mk = (ds) => ({ dataset: ds, hidden: false, h: {}, blur() {}, closest: () => null, classList: { toggle() {} }, setAttribute(k, v) { this[k] = v; }, addEventListener(e, f) { this.h[e] = f; } });
const mkts = ['ALL', 'KR', 'US'].map((m) => mk({ m })); let btns = [];
const nodes = {}; const node = (s) => (nodes[s] = nodes[s] || Object.assign(mk({}), { value: '' }));
const $$ = (s) => (s === '.sc-preset' ? btns : s === '#scMarket button' ? mkts : []);
const $ = (s) => { const m = s.match(/data-p="(\w+)"/); return m ? btns.find((b) => b.dataset.p === m[1]) || null : node(s); };
Object.defineProperty(node('#scPresets'), 'innerHTML', { set(h) { btns = [...h.matchAll(/data-p="(\w+)"/g)].map((x) => mk({ p: x[1] })); } });
const S = { market: d.market, presets: d.preset ? d.preset.split(',') : [], meta: null };
const window = { matchMedia: () => ({ matches: false }) }; const esc = (x) => x; let ran = 0;
const runQuery = () => { ran++; }, paintPresets = () => {}, fillSectors = () => {};
const fetch = async () => ({ json: async () => ({ presets: d.presets, sorts: [], sectors: {} }) });
const body = (grab('  async function loadMeta()', '  function fillSectors()') + grab('  function setMarket(m)', "  $('#fApply')")).replace('fillSectors();\n    paintMarketPresets', 'paintMarketPresets');
eval(body + `
(async () => {
  await loadMeta(); if (d.market !== 'ALL') setMarket(d.market);
  const snap = () => [S.market, S.presets.join(), btns.filter((b) => b.hidden).map((b) => b.dataset.p)];
  const out = [snap()];
  for (const s of d.steps) { (s.length === 2 || s === 'ALL' ? mkts.find((b) => b.dataset.m === s) : btns.find((b) => b.dataset.p === s)).h.click(); out.push(snap()); }
  console.log(JSON.stringify(out));
})();`);
"""


@need_node
def test_preset_buttons_follow_market():
    hid = ["breakout_volume", "momentum_today"]

    def go(steps, market="ALL", preset=""):
        return _node(PRESET_JS, presets=SC.PRESETS, steps=steps, market=market, preset=preset)

    assert go(["momentum_today", "KR", "ALL", "breakout_volume", "breakout_volume"]) == [
        ["ALL", "", []], ["US", "momentum_today", []],               # 전체에서 누르면 미국
        ["KR", "", hid], ["ALL", "", []],                            # 한국을 고르면 숨기고 프리셋 해제
        ["US", "breakout_volume", []], ["ALL", "", []]]              # 다시 누르면 원래 시장으로
    assert go([], market="KR", preset="momentum_today") == [["KR", "", hid]]                     # 한국 + 미국 전용 프리셋 링크
    assert go(["value", "KR"], market="US") == [["US", "", []], ["US", "value", []], ["KR", "value", hid]]   # 다른 프리셋은 유지
    assert go(["momentum_today", "flow_double", "flow_double"]) == [
        ["ALL", "", []], ["US", "momentum_today", []], ["KR", "flow_double", hid], ["ALL", "", []]]          # 이어 눌러도 처음 시장을 기억
    # 여러 개 동시 선택 (sa-v291): 누른 순서대로 쌓이고, 못 쓰는 것만 빠진다
    assert go(["value", "flow_double", "chart_shape", "flow_double"]) == [
        ["ALL", "", []], ["ALL", "value", []], ["KR", "value,flow_double", hid], ["KR", "value,flow_double,chart_shape", hid],
        ["ALL", "value,chart_shape", []]]
    assert go(["value", "momentum_today", "breakout_volume", "momentum_today", "flow_double"]) == [
        ["ALL", "", []], ["ALL", "value", []], ["US", "value,momentum_today", []], ["US", "value,momentum_today,breakout_volume", []],
        ["US", "value,breakout_volume", []], ["KR", "value,flow_double", hid]]                    # 미국 전용이 하나 남아 있으면 미국 유지 · 한국 전용을 켜면 미국 전용만 해제
    assert go(["ALL"], market="US", preset="value,momentum_today") == [["US", "value,momentum_today", []], ["ALL", "value", []]]
    assert go([], market="KR", preset="value,zzz,momentum_today") == [["KR", "value", hid]]


def test_old_breakout_link_opens_trends():
    c = A.app.test_client()
    for q, want in (("?preset=trend_long", "trends"), ("?tab=screen&preset=trend_long&market=KR", "trends"), ("?preset=value", "screen"),
                    ("?tab=screen&preset=value", "screen"), ("?tab=compare&preset=trend_long", "compare")):
        assert f'<body data-tab="{want}">' in c.get("/screener" + q).get_data(as_text=True), q
    assert "k !== OLD_BREAKOUT" in SCR and "const OLD_BREAKOUT = 'trend_long';" in SCR
    assert "rs20" not in SCR and "rs_meta" not in SCR and not hasattr(SC, "rs20_map")


# ── §2 투자 판단 ────────────────────────────────────────────────────────────────────
DETAIL_JS = r"""
const src = require('fs').readFileSync('static/js/main.js', 'utf8');
const d = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const fn = (n) => src.match(new RegExp('^function ' + n + '\\([\\s\\S]*?^\\}', 'm'))[0];
const grab = (a, b) => { const i = src.indexOf(a); return src.slice(i, src.indexOf(b, i)); };
const window = { _lastAnalysis: { market_position: { return_20d: 3.2, return_60d: -4.1, pos_52w: 80, beta: 1.1 } } };
const el = { innerHTML: '' }; const document = { getElementById: (id) => (id === 'companyIntro' ? el : null) };
const sectorKo = (x) => x;
eval(['_curSym', '_scBand', '_scBadge', '_sgn', 'renderCompanyIntro', '_scDetailHTML', '_fjQuarterCard'].map(fn).join('\n') + '\n' + grab('const _SC_HELP', '// ── 도움말 토글').replace(/^const /gm, 'var ')
  + `\nconst _finCur = (s) => s.currency; const out = { us: _scDetailHTML(d.sc, { currency: 'USD' }), kr: _scDetailHTML(d.sc, { currency: 'KRW' }), q: _fjQuarterCard({ currency: 'USD', revenue_quarters: d.rev }) };
  renderCompanyIntro({ business_summary: '요약문' }); out.i1 = el.innerHTML; renderCompanyIntro({ company_overview: { '기업소개': 'AI 소개' } }); out.i2 = el.innerHTML; renderCompanyIntro({}); out.i3 = el.innerHTML;
  console.log(JSON.stringify(out));`);
"""


@need_node
def test_detail_metrics_without_duplicates():
    f = {"score": 70, "grade": "B"}
    m = {"roe_pct": 20, "fcf_margin": 10, "fcf_yield": 4.0, "operating_margin": 20, "gross_margin": 40, "f_score": 7, "net_debt_to_ebitda": 1,
         "per": 20, "pbr": 3, "peg": 1, "ev_ebitda": 10, "revenue_growth_pct": 5, "earnings_growth_pct": 5, "operating_margin_yoy": 1,
         "gross_margin_yoy": 1, "return_6m_pct": -2.0, "short_pct_of_float": 3, "shareholder_yield_pct": 2}
    rev = [{"period": p, "actual": v} for p, v in (("2025-09", 1e9), ("2025-12", 5e8), ("2026-03", -2e9), ("2026-06", 1e6))]
    o = _node(DETAIL_JS, sc={"factors": {k: f for k in ("quality", "value", "growth", "momentum", "overall")}, "metrics": m}, rev=rev)
    names = {k: re.findall(r'sc-metric-row"><span>([^<]+?) ?(?:<|$)', o[k]) for k in ("us", "kr")}
    assert names["us"] == ["FCF Margin", "영업이익률", "매출총이익률", "Net Debt / EBITDA", "PEG Ratio", "EV / EBITDA", "FCF Yield",
                           "마진 추세 (영업 YoY)", "마진 추세 (매출총 YoY)", "20일 / 60일 수익률", "6개월 수익률", "베타 (변동성)",
                           "EPS Revision (30일)", "내부자 매매 (6M)"]
    assert names["kr"] == names["us"][:-1]
    assert '<b class="ret-up">+3.2%</b>' in o["us"] and '<b class="ret-dn">-4.1%</b>' in o["us"]                 # 수익률은 한국식 등락색
    assert '<span class="ret-dn">-2.0%</span>' in o["us"]
    for c, v in (("ret-up", "--up"), ("ret-dn", "--down")):
        assert f".sc-metric-row b.{c}, .sc-metric-row > span.{c}:last-child {{ color: var({v}); }}" in CSS
    # 회사 소개: AI 소개 우선 · 없으면 요약문 · 둘 다 없으면 빈칸
    assert "요약문" in o["i1"] and "AI 소개" in o["i2"] and "요약문" not in o["i2"] and o["i3"] == ""
    # 분기 막대: 높이는 px (가장 긴 막대 64) · 숫자 → 막대 → 분기 이름 순서
    assert re.findall(r'style="height:([\d.]+)px"', o["q"]) == ["32.0", "16.0", "64.0", "2.0"] and "height:100" not in o["q"]
    bar = _between(o["q"], '<div class="fj-bar">', "</div>")
    assert bar.index("fj-bv") < bar.index("fj-bw") < bar.index("fj-bl")
    assert ".fj-bw { width: 100%; max-width: 34px; }" in CSS and re.search(r"\.fj-bars \{[^}]*align-items: end;", CSS)


def test_company_intro_first_and_open_state_kept():
    box = _between(INDEX, 'id="fundamentalContainer"', 'id="valuationPanel"')
    assert box.index('id="companyIntro"') < box.index('id="scorecardPanel"') < box.index('id="fundamentalList"')
    ex = _between(MAIN, "async function loadAnalyzeExtras", "\nfunction ")
    assert "renderCompanyIntro(data.stock);" in ex and "renderFundamental(" not in ex      # 접힘 · 수급 카드를 다시 그리지 않는다
    assert '<details class="vl-more">' in MAIN and 'class="vl-more" open' not in MAIN


# ── §3 밸류에이션 ───────────────────────────────────────────────────────────────────
def test_valuation_first_view_is_two_cards():
    p = INDEX[INDEX.index('id="valuationPanel"'):INDEX.index("<!-- /#valuationPanel -->")]
    head, fold = p[:p.index('<details class="vl-more">')], p[p.index('<details class="vl-more">'):p.index("</details>")]
    assert re.findall(r'id="(\w+)"', head) == ["valuationPanel", "valFootball", "dcfEmpty", "dcfCard", "vlImplied"]
    assert re.findall(r'id="(\w+)"', fold) == ["vlScen", "dcfWarnings", "dcfComment", "dcfSens", "dcfAssumptions"]
    assert "<summary>DCF 시나리오와 가정 보기<svg" in fold and p.count("<details") == 1
    assert re.findall(r"\.vl-sc-u\.(\w+) \{ color: ([^;]+);", CSS) == [("up", "var(--up)"), ("dn", "var(--down)")]


# ── §4 차트 겹쳐 보기 제거 ──────────────────────────────────────────────────────────
def test_overlays_removed():
    for s in ("chartScalpBtn", "chartBreakoutBtn", 'data-ov="', "VWAP", 'data-ind="donchian"'):
        assert s not in INDEX, s
    for s in ("scalpLevels", "drawScalp", "VWAP_COLOR", "ORB_", "S.hod", "S.lv", "brkOn", "ovOn", "ovAvail", "overlay", "h20", "S.ov"):
        assert s not in CHART, s
    assert "overlay=scalp" not in MAIN + BOTS and "'scalp' ? '5m'" not in MAIN and ".ct-scalp" not in CSS
    assert "const SCALP_Q = '?chart=5m';" in BOTS and "VWAP" not in BOTS and "'5분봉 차트로 보기'" in BOTS
    assert re.findall(r'data-ind="(\w+)"', INDEX) == ["ma", "bb", "ichimoku", "level", "pattern"]
    # 예전 저장값은 지워서 개수 · 태그에 남지 않는다
    assert "delete S.ind.donchian;" in CHART and "localStorage.removeItem('sa_chart_scalp_ov')" in CHART


# ── §5 분기 매출 ───────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("rows, want", [
    ({"Operating Revenue": 8e9}, 8e9),                                                   # 야후가 지금 주는 형식
    ({"OperatingRevenue": 7e9}, 7e9),
    ({"Total Revenue": 9e9, "Operating Revenue": 8e9}, 9e9),                              # 있으면 예전 이름이 먼저
    ({"Total Revenue": float("nan"), "Operating Revenue": 8e9}, 8e9),                     # 줄은 있는데 값이 없으면 다음 이름
    ({}, None)])
def test_quarter_revenue_keys(route, fake, _clean, rows, want):  # noqa: F811
    base = fake.quarterly_income_stmt
    fake.quarterly_income_stmt = property(lambda s: s._do("q_income", _stmt({**rows, "Operating Income": 2e9, "Diluted EPS": 1.55}), pd.DataFrame()))
    try:
        j = route["get"]().get_json()
    finally:
        fake.quarterly_income_stmt = base
        _wait_bg()
    got = [q["actual"] for q in j["stock"]["revenue_quarters"] if q.get("actual") is not None]
    if want is None:
        assert got == []
    else:
        assert len(got) == len(IX) and max(got) == want
    assert len([q for q in j["stock"]["oi_quarters"] if q.get("actual") is not None]) == len(IX)


def test_versions_and_guardrails():
    assert "CACHE_VERSION = 'sa-v305'" in _read("static", "service-worker.js") and A._ANALYZE_VER == "v25"
    assert "main.js?v=186" in INDEX and "chart.js?v=21" in INDEX and "screener.js?v=56" in _read("templates", "screener.html")
    assert "ai_bots.js?v=75" in _read("templates", "ai_bots.html")
    for t in ("index", "ai_bots", "portfolio", "screener", "trading"):
        assert "style.css?v=267" in _read("templates", f"{t}.html"), t
    assert CSS.count("gradient") <= 34 and len(re.findall(r"@media[^{]*width", CSS)) <= 219
    assert "transition: all" not in CSS and '"arena"' not in MAIN
