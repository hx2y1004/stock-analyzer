"""sa-v286 (4/5) 종목 상세 — 발굴 기준 배지 · 종합 판단 추세/변동성 문구 · 기술적 분석 추세 점수/변동성 2칸 (네트워크 없음).

실행: python -m pytest tests/test_detail_redesign_sa286.py -q
"""
import json
import os
import re
import shutil
import subprocess
import sys

import numpy as np
import pandas as pd
import pytest
from asset_ver import sw_ver, ver

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
from test_analyze_speed_sa274 import _clean, _wait_bg, fake, route  # noqa: F401  (/api/analyze 를 가짜 자료로 돌리는 공용 도구)
from test_trend_view_fields_sa284 import A, TS, db, mini, setup_row
from test_verdict_card_sa280 import JS as DOM

import analysis.ai_analysis as AA
import screening.screener as SC
from analysis.indicators import add_all_indicators
from models import ScreenerSignal, ScreenerSnapshot


def _read(*p):
    with open(os.path.join(ROOT, *p), encoding="utf-8") as f:
        return f.read()


MAIN, CSS, INDEX = _read("static", "js", "main.js"), _read("static", "css", "style.css"), _read("templates", "index.html")


def _fn(name):
    return re.search(r"^function " + name + r"\(.*?^\}", MAIN, re.S | re.M).group(0)


def _between(a, b):
    i = MAIN.index(a)
    return MAIN[i:MAIN.index(b, i)]


# ── 1. 발굴 기준: 저장 표만 읽고 프리셋과 같은 조건 ─────────────────────────────────────
@pytest.fixture
def store(monkeypatch):
    with mini():
        monkeypatch.setitem(SC.D, "db", db)
        monkeypatch.setitem(SC.D, "Model", ScreenerSnapshot)
        monkeypatch.setitem(SC.D, "Signal", ScreenerSignal)
        yield


def _snap(t, market="KR", **kw):
    return ScreenerSnapshot(ticker=t, name=t, market=market, price=100.0, **kw)


def test_presets_and_badges_use_same_rule(store):
    vals = {"fundamental_score": (69.0, 70.0, 75.0, None), "rsi14": (35.0, 36.0, None), "bb_pos": (25.0, 26.0, None), "per": (0.0, 15.0, 15.1, None), "upside_pct": (15.0, 14.0, None)}
    sig = [dict(earn_beat_streak=3), dict(earn_beat_streak=2, earn_beats_4q=3, earn_avg_surprise=0.1), dict(earn_beat_streak=2, earn_beats_4q=3, earn_avg_surprise=0.0),
           dict(flow_foreign_5d=1e9, flow_inst_5d=2e9), dict(flow_foreign_5d=1e9, flow_inst_5d=-2e9), dict(flow_foreign_5d=1e9), None]
    rng, names = np.random.default_rng(1), []
    for i in range(400):
        mk = "KR" if i % 2 else "US"
        t = f"{100000 + i}.KS" if mk == "KR" else f"U{i}"
        db.session.add(_snap(t, mk, **{k: v[rng.integers(len(v))] for k, v in vals.items()}))
        s = sig[rng.integers(len(sig))]
        if s is not None:
            db.session.add(ScreenerSignal(ticker=t, market=mk, **s))
        names.append(t)
    db.session.commit()
    got = {t: {h["key"] for h in SC.stock_facts(t)["hits"]} for t in names}
    for key, _ in SC.HIT_PRESETS:
        want = {x["ticker"] for x in SC.query({"preset": key, "limit": "200", "per_page": "200"})["items"]}
        assert want and {t for t in names if key in got[t]} == want, key
    assert not any("flow_double" in got[t] for t in names if t.startswith("U"))                # 외인 · 기관은 한국만


def test_badge_lines(store):
    db.session.add_all([_snap("A.KS", fundamental_score=82.0, rsi14=33.0, bb_pos=12.0, per=11.2, upside_pct=24.0, eps=1200.0),
                        ScreenerSignal(ticker="A.KS", market="KR", earn_beat_streak=4, earn_beats_4q=4, earn_avg_surprise=6.3, flow_foreign_5d=3.21e10, flow_inst_5d=1.24e12),
                        _snap("B", "US", eps=-2.0), ScreenerSignal(ticker="B", market="US", earn_beat_streak=1, earn_beats_4q=3, earn_avg_surprise=4.0)])
    db.session.commit()
    f = SC.stock_facts("A.KS")
    assert f["eps"] == 1200.0 and [(h["name"], h["lines"]) for h in f["hits"]] == [
        ("어닝 Beat", ["4분기 연속 · 평균 +6.3%"]), ("우량주 과매도", ["재무 82점 · RSI 33 · 볼린저 하단"]),
        ("저평가 가치주", ["재무 82점 · PER 11.2 · 상승여력 +24%"]), ("외인 · 기관 수급", ["5일 외국인 +321억 · 기관 +1.2조"])]
    assert SC.stock_facts("B") == {"eps": -2.0, "hits": [{"key": "earnings_beat", "name": "어닝 Beat", "lines": ["최근 4분기 중 3번 · 평균 +4.0%"]}]}
    assert SC.stock_facts("NONE") == {"eps": None, "hits": []}


def test_trend_facts(store):
    from test_trend_view_fields_sa284 import date
    kw = dict(momentum_score=35, fund_score=25)
    db.session.add_all([setup_row("ON.KS", **kw), setup_row("NEW.KS", view_since=date(2026, 12, 23), **kw), setup_row("PRE.KS", view="pre", **kw),
                        setup_row("OUT.KS", view="broken", **kw), setup_row("NO.KS", view=None, **kw), setup_row("THIN.KS", turnover20=1e6, **kw)])
    db.session.commit()
    line = lambda t: (TS.stock_facts(t)["hit"] or {}).get("lines")
    assert [line(t + ".KS") for t in ("ON", "NEW", "PRE", "OUT", "NO", "THIN")] == [["진행 중 · 70점"], ["막 진입 · 70점"], ["돌파 전 · 70점"], None, None, None]
    s = TS.stock_facts("OUT.KS")["score"]                                 # 꺾여도 점수는 보여 준다 · 추세 탭 카드(score_base)와 같은 값
    assert (s["total"], s["tech"], s["momentum"], s["fund"]) == (70, 10, 35, 25)
    assert {d["ticker"]: d["score_base"] for d in TS.payload("KR")["items"]}["ON.KS"] == TS.stock_facts("ON.KS")["score"]["total"]
    assert TS.stock_facts("NONE") == {"score": None, "hit": None}


def test_facts_merge_and_isolation(monkeypatch):
    score, hit = {"total": 60}, {"key": "trend", "name": "추세 셋업", "lines": ["진행 중 · 71점"]}
    eps = 2.0
    beat = {"key": "earnings_beat", "name": "어닝 Beat", "lines": ["x"]}
    monkeypatch.setattr(TS, "stock_facts", lambda t: {"score": score, "hit": hit})
    monkeypatch.setattr(SC, "stock_facts", lambda t: {"hits": [beat], "eps": eps})
    sd = {"eps": 5.0, "leading_sector": {"name": "반도체", "rank": 1, "basis": "20일", "ret_pct": 8.24},
          "leading_theme": {"name": "HBM", "rank": 2, "ret20": 12.0, "change_pct": -0.5}}
    with A.app.app_context():
        r = A._discovery_facts("T", sd)
        assert [h["key"] for h in r["discovery"]] == ["trend", "leading", "earnings_beat"] and r["setup_score"] is score
        assert r["discovery"][1]["lines"] == ["반도체 섹터 1위 · 20일 +8.2%", "HBM 테마 2위 · 20일 +12.0% · 오늘 -0.5%"]
        assert r["profit"] is True
        # sa-v288: 추세 셋업은 추세 탭 기본 목록(60점 이상 · 흑자)과 같은 조건일 때만 — 나머지 기준은 그대로
        keys = lambda: [h["key"] for h in A._discovery_facts("T", sd)["discovery"]]
        score["total"] = 59
        assert keys() == ["leading", "earnings_beat"]
        score["total"] = 90
        for eps in (-1.0, 0.0, None):                                      # 적자 · 저장된 이익 자료 없음(추세 탭과 같이 제외)
            assert keys() == ["leading", "earnings_beat"], eps
        eps = -1.0
        assert A._discovery_facts("T", sd)["profit"] is False              # 저장된 EPS 가 먼저
        eps = 2.0
        assert keys() == ["trend", "leading", "earnings_beat"]

        def boom(t):
            raise RuntimeError("db")
        monkeypatch.setattr(SC, "stock_facts", boom)
        r = A._discovery_facts("T", {"eps": 5.0})
        assert r["discovery"] == [] and r["profit"] is True                # 저장된 이익을 못 읽으면 추세 기준도 확인할 수 없음
        monkeypatch.setattr(TS, "stock_facts", boom)
        assert A._discovery_facts("T", {}) == {"discovery": [], "setup_score": None, "profit": None}


def test_analyze_route_has_facts_without_new_requests(route, fake, monkeypatch, _clean):  # noqa: F811
    seen = []
    monkeypatch.setattr(TS, "stock_facts", lambda t: seen.append(t) or {"score": {"total": 64, "tech": 20, "momentum": 24, "fund": 20}, "hit": None})
    monkeypatch.setattr(SC, "stock_facts", lambda t: {"hits": [{"key": "value", "name": "저평가 가치주", "lines": ["재무 80점"]}], "eps": 3.0})
    j = route["get"]().get_json()
    before = dict(fake.count)
    assert j["stock"]["discovery"] == [{"key": "value", "name": "저평가 가치주", "lines": ["재무 80점"]}] and j["stock"]["setup_score"]["total"] == 64
    assert j["stock"]["profit"] is True and 1.0 < j["analysis"]["day_range_pct"] < 4.0 and seen == ["ORCL"]
    _wait_bg()
    with A.app.app_context():
        A._discovery_facts("ORCL", j["stock"])
    assert fake.count == before and _clean == []                           # 바깥 요청 0


def test_trend_badge_equals_default_list(store, monkeypatch):
    """발굴 기준의 '추세 셋업' = 추세 탭 기본 목록(pick=strong)에서 꺾임을 뺀 종목."""
    monkeypatch.setitem(TS.D, "Snap", ScreenerSnapshot)
    from itertools import product
    for i, (v, m, e) in enumerate(product(("pre", "on", "broken"), (59, 60, 75), (3.0, 0.0, -1.0, None))):
        db.session.add_all([setup_row(f"{i:06d}.KS", score=m, view=v, momentum_score=m - 35, fund_score=25), _snap(f"{i:06d}.KS", eps=e)])
    db.session.commit()
    want = {d["ticker"] for d in TS.payload("KR", pick="strong")["items"] if d["view_state"] in ("pre", "on")}
    got = {t for t in (f"{i:06d}.KS" for i in range(36)) if any(h["key"] == "trend" for h in A._discovery_facts(t, {})["discovery"])}
    assert got == want and len(want) == 4                                  # (돌파 전 · 진행 중) × (60 · 75점) × 흑자


# ── 2. 하루 변동폭 = 일봉 ATR(14) ÷ 종가 ─────────────────────────────────────────────
def _bars(rng_pct, n=130):
    c = np.full(n, 100.0)
    return pd.DataFrame({"Open": c, "High": c * (1 + rng_pct / 200), "Low": c * (1 - rng_pct / 200), "Close": c, "Volume": np.full(n, 1e6)}, index=pd.bdate_range(end="2027-01-08", periods=n))


def test_day_range():
    d = _bars(2.5)
    assert AA.day_range_pct(d) == AA.day_range_pct(add_all_indicators(d.copy())) == 2.5
    assert AA.day_range_pct(d.tail(14)) is None and AA.day_range_pct(None) is None
    w = add_all_indicators(_bars(9.0))                                     # 주봉으로 보고 있어도 일봉 값
    assert AA.analyze_signals(w, {"currency": "USD"}, df_daily=d)["day_range_pct"] == 2.5


# ── 3. 화면 ───────────────────────────────────────────────────────────────────
SPEC = {"USD": [("1.4", 6, 7), ("1.5", 10, 12), ("2.0", 16, 19), ("2.5", 21, 23), ("3.0", 28, 35), ("4.0", 38, 43), ("5.0", 49, 59)],
        "KRW": [("2.4", 15, 22), ("2.5", 23, 27), ("3.0", 30, 33), ("3.5", 35, 36), ("4.0", 40, 45), ("5.0", 48, 53), ("6.0", 60, 65)]}

RUN = r"""
const strip = (h) => String(h).replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim();
const el = (id) => document.getElementById(id);
const st = (o) => ({ ticker: 'T', currency: 'USD', current_price: 100, profit: true, ...o });
const score = (t, o) => ({ total: t, tech: 20, momentum: 24, fund: 20, perfect: false, base_date: '2026-12-24', ...o });
const vol = (cur, d, profit) => _trendVol({ day_range_pct: d }, { currency: cur, profit });
const TL = { ma50: 95, dist_ma50_pct: -5, stop_7pct: 93, v2_state: 'b4', rs_rank: 3, rs_pct: 1.2, index_above_ma120: true, high20: 101, fund_score: 60, fund_ok: true, fund_min: 45, price: 100 };
const line = (mode, a, s) => {
  _planMode = mode; renderVerdict({ verdict: '매수', score: 30, trade_recommendation: 'neutral', trend_long_plan: TL, day_range_pct: 2.4, price_plan: { stop: { broken: false } }, ...a }, st({ setup_score: score(64), ...s }));
  const b = el(mode === 'trend' ? 'tlBanner' : 'tradeRecBanner');
  return [strip(b.innerHTML), b.className.replace('trade-rec-banner', '').trim()];
};
const det = (a, s) => { renderDetail([{ indicator: 'MA', value: '1', desc: 'd', state: '상승', color: 'bullish', score: 50 }], a, st(s)); return { html: el('detailList').innerHTML, text: strip(el('detailList').innerHTML) }; };
const badge = (h) => { _renderLeadBadge(h); return { hidden: el('leadBadge').hidden, text: strip(el('leadBadge').innerHTML), pop: strip(el('leadPopover').innerHTML), html: el('leadPopover').innerHTML }; };
const G = { tech_gauge: { overheat: true, overheat_reasons: ['RSI 74', '<b>x'] }, day_range_pct: 4.6 };
const below = { trend_long_plan: { ...TL, v2_state: 'below_ma50' } };
console.log(JSON.stringify({
  grade: Object.fromEntries([['USD', [1.9, 2, 2.9, 3]], ['KRW', [2.9, 3, 3.9, 4]], ['JPY', [3]]].map(([c, v]) => [c, v.map((x) => vol(c, x).vol)])),
  trend: [39, 40, 59, 60, 0].map((n) => _trendVol({}, { currency: 'USD', setup_score: score(n) }).trend),
  drops: Object.fromEntries(Object.entries(SPEC).map(([c, r]) => [c, r.map(([d]) => [vol(c, +d, true).drop, vol(c, +d, false).drop, vol(c, +d, null).drop])])),
  lines: { up: line('trend'), mid: line('swing', {}, { setup_score: score(50) }), weak: line('trend', { day_range_pct: 1.2 }, { setup_score: score(20) }), none: line('swing', {}, { setup_score: null }),
    nodata: line('swing', { day_range_pct: null }, { setup_score: null }), belowTrend: line('trend', below), belowSwing: line('swing', { price_plan: { stop: { broken: true } } }), avoid: line('swing', { trade_recommendation: 'avoid', avoid_kind: 'pullback' }) },
  both: det({ day_range_pct: 2.4 }, { setup_score: score(64) }), one: det({ day_range_pct: 2.4 }, { profit: null }), loss: det(G, { profit: false, setup_score: score(97, { momentum: 46, perfect: true }) }), empty: det({}, { currency: 'JPY' }),
  b0: badge([]), bx: badge(null), b2: badge([{ key: 'trend', name: '추세 셋업', lines: ['진행 중 · 64점'] }, { key: 'leading', name: '주도 섹터 · 테마', lines: ['<img src=x>', '둘째'] }]),
}));
"""


@pytest.fixture(scope="module")
def ui():
    if not shutil.which("node"):
        pytest.skip("node 없음")
    esc = re.search(r"^(?:function escapeHtmlMain\(.*?^\}|const escapeHtmlMain[^\n]*)", MAIN, re.S | re.M).group(0)
    src = "\n".join([DOM, "globalThis.window = globalThis; window.addEventListener = document.addEventListener = () => {};", f"const SPEC = {json.dumps(SPEC)};", _fn("fmt"), _fn("_esc"), esc, "function renderStrategy() {}",
                     _between("function _paperPlan(", "function renderDrawdowns("), _between("const INDICATOR_TIPS", "// ── 지표 설명 (툴팁)"), _between("function _closeLeadPop()", "function _renderLeadBadge("), _fn("_renderLeadBadge"), RUN])
    r = subprocess.run(["node", "-"], input=src, capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert r.returncode == 0, r.stderr[-2000:]
    return json.loads(r.stdout)


def test_grades_and_drop_table(ui):
    assert ui["grade"] == {"USD": ["작음", "보통", "보통", "큼"], "KRW": ["작음", "보통", "보통", "큼"], "JPY": [""]}
    assert ui["trend"] == ["약함", "보통", "보통", "강함", "약함"]
    for cur, rows in SPEC.items():
        assert ui["drops"][cur] == [[g, b, g] for _, g, b in rows], cur       # 흑자 · 적자 · 이익 정보 없음(흑자 기준)


def test_verdict_line(ui):
    x = ui["lines"]
    assert x["up"] == ["추세 강함 · 변동성 보통", "is-up"] == x["avoid"] and x["mid"] == ["추세 보통 · 변동성 보통", ""]
    assert x["weak"] == ["추세 약함 · 변동성 작음", "is-down"]
    assert x["none"] == ["변동성 보통", ""] and x["nodata"] == ["", "hidden"]                    # 점수 표에 없으면 추세 문구를 뺀다
    assert x["belowTrend"] == x["belowSwing"] == ["손절선 이탈 · 추세 강함 · 변동성 보통", "is-down"]
    for s in ("풀백 대기", "진입 비추천", "강한 매수 신호", "눌림목 대기", "진입 추천<", "'진입 추천'"):
        assert s not in MAIN, s


def test_position_card_has_no_recommendation_badge():
    f = _between("recBlock = ", "position-empty-msg")
    assert "mc-mood-badge" not in f and "진입가 <b>" in f
    assert "rec-mini-price" not in MAIN + CSS


def test_two_cells(ui):
    b = ui["both"]
    assert "추세 점수 12/24 마감 기준 64 / 100 강함 차트 20 / 35 모멘텀 24 / 40 재무 20 / 25" in b["text"]
    assert "변동성 2% 미만 작음 · 3% 이상 큼 보통 하루 변동폭 2.4% 20일 안에 -10% 100번 중 16번" in b["text"] and "과거 같은 변동폭" not in b["text"]
    assert 'title="과거 같은 변동폭에서 센 비율 · 흑자 기업 기준"' in b["html"]                     # 설명 2줄은 툴팁으로 (sa-v288)
    assert re.findall(r'width:([\d.]+)%', b["html"])[:3] == ["57.1", "60.0", "80.0"] and "is-one" not in b["html"] and "단기 과열" not in b["text"]
    o = ui["one"]
    assert "추세 점수" not in o["text"] and "is-one" in o["html"] and "이익 정보가 없어 흑자 기업 기준" in o["html"]
    m = ui["loss"]
    assert "100번 중 43번" in m["text"] and "적자 기업 기준" in m["html"] and "단기 과열 · RSI 74, &lt;b&gt;x" in m["text"]
    assert "46 / 40" in m["text"] and re.findall(r'width:([\d.]+)%', m["html"])[1] == "100.0" and "15% 더한 점수" in m["html"] and "15% 더한 점수" not in m["text"]
    assert "자료 없음" in ui["empty"]["text"] and "tc-grid" in ui["empty"]["html"]
    for k in ("both", "one", "loss", "empty"):
        assert not re.search(r"NaN|undefined|null|Infinity", ui[k]["html"]), k


def test_tech_score_tooltip():
    f = _fn("_renderScoreBreakdown")
    assert "게이지" not in f and "차트 지표 6개의 평균" in f and "추세 점수와는 따로 계산" in f
    assert "tg-note" not in MAIN + CSS


def test_badge(ui):
    assert ui["b0"]["hidden"] and ui["bx"]["hidden"] and ui["b0"]["pop"] == ""
    b = ui["b2"]
    assert not b["hidden"] and b["text"] == "발굴 기준 2개 ▾" and b["pop"] == "지금 걸려 있는 발굴 기준 추세 셋업 진행 중 · 64점 주도 섹터 · 테마 &lt;img src=x&gt; 둘째"
    assert "<img" not in b["html"]
    assert re.search(r'id="leadBadge"[^>]*hidden', INDEX) and 'aria-label="발굴 기준 목록"' in INDEX


# ── 4. 정리 · 가드레일 · 버전 ─────────────────────────────────────────────────────────
def test_old_gauge_removed():
    for s in ("_taSpeedo", "_taRadar", "_taPolar", "_TA_AXES", "_TREND_TXT"):
        assert s not in MAIN, s
    for s in ("tg-speedo", "tg-radar", "tr-spoke", "tr-poly", "tr-lab", "tg-left", "tg-right", "tg-counts", "tg-adx", "tg-label", "lead-theme", "lp-tile", "lp-sector"):
        assert s not in CSS and s not in MAIN, s
    panel = CSS[CSS.index(".tg-panel {"):CSS.index(".tc-grid {")]
    assert "@media" not in panel and "@container tech (max-width: 559px)" in panel and "tabular-nums" in panel and "gradient" not in panel


def test_guardrails_and_versions():
    assert CSS.count("gradient") <= 34 and len(re.findall(r"@media[^{]*width", CSS)) <= 220 and not re.search(r"transition:\s*all", CSS)
    assert CSS.count("{") == CSS.count("}") and '"arena"' not in MAIN and "'arena'" not in MAIN
    assert sw_ver(_read("static", "service-worker.js")) >= 305 and ver(INDEX, "main.js") >= 187 and A._ANALYZE_VER == "v25"
    for t in ("ai_bots", "index", "portfolio", "screener", "trading"):
        assert ver(_read("templates", f"{t}.html"), "style.css") >= 267, t


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
