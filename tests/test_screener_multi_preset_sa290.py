"""스크리너 프리셋 여러 개 동시 선택 = 모두 만족하는 종목만 (네트워크 없음).

실행: python -m pytest tests/test_screener_multi_preset_sa290.py -q
"""
import json
import os
import re
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest
from asset_ver import sw_ver, ver

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
from test_trend_view_fields_sa284 import A, db, mini

import screening.screener as SC
from models import ScreenerSignal, ScreenerSnapshot

LEAD = {("US", "semi"): {"rank": 1, "name": "반도체", "ret_pct": 8.0, "basis": "20일"}, ("KR", "ship"): {"rank": 1, "name": "조선", "ret_pct": 5.0, "basis": "20일"}}
SHAPE = {"name": "쌍바닥", "side": 1, "go": 1, "to": 102.0, "line": [100.0, 98.0, 100.0], "segs": [[0, 100.0, 1, 98.0]], "thin": [[0, 102.0, 2, 102.0]]}


def _read(*p):
    with open(os.path.join(ROOT, *p), encoding="utf-8") as f:
        return f.read()


SCR = _read("static", "js", "screener.js")


@pytest.fixture
def store(monkeypatch):
    """BOTH: 우량주 과매도 + 저평가 + 주도 섹터 + 모양 · OVER / CHEAP / LEAD / SHAPE: 하나씩만."""
    shapes = {"US": {"BOTH": SHAPE, "SHAPE": SHAPE}, "KR": {"000001.KS": SHAPE}}
    with mini() as app:
        for k, v in (("db", db), ("Model", ScreenerSnapshot), ("Signal", ScreenerSignal), ("shape_get", lambda m: shapes.get(m, {}))):
            monkeypatch.setitem(SC.D, k, v)
        monkeypatch.setattr(SC, "leading_map", lambda m: {k: v for k, v in LEAD.items() if m in ("ALL", k[0])})
        monkeypatch.setattr(SC, "theme_tiers", lambda m="ALL": ({}, set()))
        base = dict(price=100.0, market_cap=1e9, rsi14=50.0, bb_pos=50.0, fundamental_score=60.0, per=30.0, upside_pct=5.0, change_pct=0.5,
                    volume_ratio=1.0, ma20=99.0, ma60=120.0, sector="etc")
        rows = {"BOTH": dict(rsi14=30.0, fundamental_score=80.0, per=10.0, upside_pct=20.0, sector="semi", ma60=90.0),
                "OVER": dict(rsi14=30.0, fundamental_score=90.0), "CHEAP": dict(fundamental_score=85.0, per=9.0, upside_pct=40.0),
                "LEAD": dict(sector="semi", ma60=90.0), "SHAPE": {},
                "000001.KS": dict(rsi14=30.0, fundamental_score=76.0, per=8.0, upside_pct=30.0, sector="ship", ma60=90.0, market="KR")}
        for t, x in rows.items():
            db.session.add(ScreenerSnapshot(ticker=t, name=t, **{**base, "market": "US", **x}))
        db.session.add(ScreenerSignal(ticker="000001.KS", market="KR", flow_foreign_5d=1e9, flow_inst_5d=2e9, earn_beat_streak=4))
        db.session.add(ScreenerSignal(ticker="BOTH", market="US", earn_beat_streak=5))
        db.session.commit()
        yield app


def got(preset, **k):
    o = SC.query({"preset": preset, **k})
    assert o["total"] == len(o["items"])
    return [x["ticker"] for x in o["items"]], o


def test_single_preset_same_as_before(store):
    ids, o = got("chart_shape")
    assert set(ids) == {"BOTH", "SHAPE", "000001.KS"} and o["preset"]["key"] == "chart_shape" and o["sort_by"] == "shape"
    assert [p["key"] for p in o["presets"]] == ["chart_shape"] and o["leading"] is None
    assert o["items"][0]["shape"] == {**SHAPE, "gap_pct": 2.0} and "lead" not in o["items"][0]
    ids, o = got("")
    assert len(ids) == 6 and o["preset"] is None and o["presets"] == [] and o["sort_by"] == "market_cap"


def test_two_presets_are_and(store):
    one, two = set(got("quality_oversold")[0]), set(got("value")[0])
    assert one == {"BOTH", "OVER", "000001.KS"} and two == {"BOTH", "CHEAP", "000001.KS"}
    ids, o = got("quality_oversold,value")
    assert ids == ["000001.KS", "BOTH"] and o["sort_by"] == "upside_pct" and o["preset"]["key"] == "value"          # 기본 정렬 = 마지막 프리셋
    ids, o = got("value,quality_oversold")
    assert ids == ["BOTH", "000001.KS"] and o["sort_by"] == "fundamental"
    assert got("quality_oversold,value", sort_by="per", order="asc")[1]["sort_by"] == "per"
    assert got("quality_oversold,value", market="US")[0] == ["BOTH"]
    ids, o = got(" value , zzz,value,quality_oversold,trend_long")                                                # 모르는 키 · 중복 · 공백
    assert [p["key"] for p in o["presets"]] == ["value", "quality_oversold"] and set(ids) == {"BOTH", "000001.KS"}


def test_evidence_of_each_preset_is_kept(store, monkeypatch):
    sig = SimpleNamespace(ticker="BOTH", strategy_key="baseline_quant")
    monkeypatch.setattr(SC, "_ai_signal_tickers", lambda days=7: {sig.ticker: [sig.strategy_key]})
    for ps in ("leading_sector,chart_shape", "chart_shape,leading_sector"):
        ids, o = got(ps)
        assert set(ids) == {"BOTH", "000001.KS"} and o["sort_by"] == ("shape" if ps.endswith("shape") else "leading"), ps
        for x in o["items"]:
            assert x["shape"]["gap_pct"] == 2.0 and x["lead"]["rank"] == 1 and x["pullback"] is True, ps
        assert {x["name"] for x in o["leading"]} == {"반도체", "조선"}
    ids, o = got("ai_signals,leading_sector,chart_shape,earnings_beat")
    x = o["items"][0]
    assert ids == ["BOTH"] and x["ai_strategies"] == ["baseline_quant"] and x["lead"] and x["shape"] and x["signals"]["earn_beat_streak"] == 5
    json.dumps(o, default=str)


def test_market_only_presets(store):
    ids, o = got("value,flow_double", market="US")                              # 한국 전용이 하나 있으면 한국
    assert ids == ["000001.KS"] and o["market"] == "KR"
    for ps in ("flow_double,momentum_today", "momentum_today,value,flow_double", "leading_sector,chart_shape,flow_double,breakout_volume"):
        for m in ("ALL", "KR", "US"):
            ids, o = got(ps, market=m)
            assert ids == [] and o["total"] == 0 and o["market"] == m, (ps, m)          # 한국 전용 + 미국 전용: 0종목
    assert got("momentum_today,breakout_volume")[1]["market"] == "US"


def test_api_route(store, monkeypatch):
    monkeypatch.setattr(A, "_screener_live_overlay", lambda items: {"count": 0})
    with store.test_request_context("/api/screener?preset=leading_sector,chart_shape&market=US"):
        j = A.screener_api().get_json()
    assert [x["ticker"] for x in j["items"]] == ["BOTH"] and [p["key"] for p in j["presets"]] == ["leading_sector", "chart_shape"]


VIEW_JS = r"""
const src = SRC, d = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const grab = (a, b) => { const i = src.indexOf(a); return src.slice(i, src.indexOf(b, i)); };
const nodes = {}; const btns = d.all.map((p) => ({ dataset: { p: p.key }, classList: { toggle(c, v) { this.on = v; } }, setAttribute(k, v) { this[k] = v; } }));
const $ = (s) => (nodes[s] = nodes[s] || { value: '', innerHTML: '', textContent: '', classList: { add() {}, remove() {} }, setAttribute(k, v) { this[k] = v; } });
const $$ = (s) => (s === '.sc-preset' ? btns : []);
const window = {}, S = { market: 'ALL', presets: [], meta: { presets: d.all } };
const esc = (x) => String(x), isKR = (t) => t.endsWith('.KS'), px = (v) => String(v), num = (v) => String(v), dir = () => '', STAR = () => '';
const pct = (v, n = 2) => (v > 0 ? '+' : '') + v.toFixed(n) + '%';
const setMarket = () => {}, writeUrl = () => {}, coverageNote = () => '', paintRowButtons = () => {}, toggleBasket = () => {}, toggleStar = () => {};
let url = ''; const fetch = async (u) => { url = u; return { json: async () => d.res[S.presets.join()] }; };
const body = grab('  const presetOf =', '  // 고른 시장에서') + grab('  let qSeq = 0;', '  function coverageNote') + grab('  const eok =', '  function paintRowButtons()');
eval(body + `
(async () => {
  const out = {};
  for (const k of Object.keys(d.res)) {
    S.presets = k ? k.split(',') : []; await runQuery();
    const h = $('#scList').innerHTML, chip = $('#scPresetChip');
    out[k] = { url, on: btns.filter((b) => b.classList.on && b['aria-pressed'] === 'true').map((b) => b.dataset.p), chip: [chip.hidden, chip.textContent], desc: $('#scPresetDesc').textContent,
      head: h.includes('sc-sig-h'), svg: [...h.matchAll(/<svg class="shape" viewBox="0 0 (\\d+) (\\d+)"/g)].map((m) => m[1] + 'x' + m[2]), empty: (h.match(/<p class="ab-empty">([^<]*)/) || [])[1] || null, asof: $('#scAsof').textContent,
      sigs: [...h.matchAll(/<div class="sc-sigs">(.*?)<\\/div>/g)].map((m) => m[1].replace(/<[^>]+>/g, '|').split('|').filter(Boolean)) };
  }
  console.log(JSON.stringify(out));
})();`);
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node 없음")
def test_screen_shows_every_badge(store):
    keys = ["", "chart_shape", "value", "quality_oversold,value", "leading_sector,chart_shape", "chart_shape,earnings_beat,leading_sector", "flow_double,momentum_today", "flow_double"]
    res = {k: SC.query({"preset": k, "market": "KR" if k == "flow_double" else "US"}) for k in keys}
    assert res["leading_sector,chart_shape"]["total"] == 1
    res["flow_double"] = {**res["flow_double"], "items": [], "total": 0, "signal_meta": {"kr_universe": 100, "with_flow": 100}}
    res["chart_shape,earnings_beat,leading_sector"]["signal_meta"] = {"universe": 100, "with_earn": 40}
    r = subprocess.run(["node", "-e", VIEW_JS.replace("SRC", "require('fs').readFileSync('static/js/screener.js', 'utf8')")],
                       input=json.dumps({"all": SC.PRESETS, "res": res}, default=str), capture_output=True, text=True, cwd=ROOT, timeout=60)
    assert r.returncode == 0, r.stderr[-1500:]
    o = json.loads(r.stdout)
    assert o[""]["chip"] == [True, ""] and o[""]["on"] == [] and not o[""]["head"] and o[""]["desc"].startswith("프리셋을 누르면")
    one = o["chart_shape"]
    assert one["chip"] == [False, "📐 차트 모양"] and one["desc"].startswith("📐 헤드앤숄더") and one["head"]
    assert one["svg"] == ["84x34"] * 2 + ["124x44"] * 2 and one["sigs"][0] == ["쌍바닥 ↑", "완성까지 +2.0%"]
    two = o["leading_sector,chart_shape"]
    assert two["on"] == ["leading_sector", "chart_shape"] and two["chip"] == [False, "🧭 주도 섹터 외 1개"]
    assert two["desc"] == "선택한 2개 프리셋을 모두 만족하는 종목: 주도 섹터 + 차트 모양" and "preset=leading_sector%2Cchart_shape" in two["url"]
    assert two["sigs"] == [["주도 1위 · 반도체", "20일선 눌림목", "쌍바닥 ↑", "완성까지 +2.0%"]] * 2 and two["svg"] == ["84x34", "124x44"]
    th = {"rank": 2, "id": "hbm", "name": "HBM", "ret20": 9.0, "market": "US"}
    res["leading_sector,chart_shape"]["items"][0]["lead_theme"] = th
    r2 = subprocess.run(["node", "-e", VIEW_JS.replace("SRC", "require('fs').readFileSync('static/js/screener.js', 'utf8')")],
                        input=json.dumps({"all": SC.PRESETS, "res": res}, default=str), capture_output=True, text=True, cwd=ROOT, timeout=60)
    assert json.loads(r2.stdout)["leading_sector,chart_shape"]["sigs"][0][:2] == ["주도 테마 2위 · HBM", "20일선 눌림목"]      # 테마가 있으면 섹터 대신
    three = o["chart_shape,earnings_beat,leading_sector"]
    assert three["chip"][1] == "📐 차트 모양 외 2개" and three["sigs"][0] == ["쌍바닥 ↑", "완성까지 +2.0%", "5연속 Beat", "주도 1위 · 반도체", "20일선 눌림목"]
    assert "선행지표 수집 중 40/100" in three["asof"]
    assert not o["quality_oversold,value"]["head"] and not o["value"]["head"]                         # 근거 배지가 없는 프리셋끼리는 열도 없음
    none = o["flow_double,momentum_today"]
    assert none["empty"] == "선택한 프리셋 조건을 모두 만족하는 종목이 없어요. 일부 프리셋을 해제해 보세요."
    assert o["flow_double"]["empty"].startswith("지금은 조건에 맞는 종목이 없어요.")                     # 1개일 때는 기존 문구


def test_static_parts():
    assert "presets: []" in SCR and not re.search(r"S\.preset\b", SCR) and "S.presets.join(',')" in SCR
    click = SCR[SCR.index("$$('.sc-preset').forEach((b) => b.addEventListener"):SCR.index("$('#fSort').innerHTML")]
    assert "m-open" not in click and "matchMedia" not in click                                       # 모바일에서 이어 누를 수 있게 접지 않는다
    assert ".shape-cell { display: flex; align-items: center; gap: 6px;" in _read("static", "css", "style.css")
    assert sw_ver(_read("static", "service-worker.js")) >= 305 and ver(_read("templates", "screener.html"), "screener.js") >= 56
    for t in ("index", "screener", "ai_bots", "trading", "portfolio"):
        assert ver(_read("templates", f"{t}.html"), "style.css") >= 267, t
    assert "style.css?v=265" not in "".join(_read("templates", f) for f in os.listdir(os.path.join(ROOT, "templates")) if f.endswith(".html"))
