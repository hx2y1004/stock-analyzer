"""sa-v280 종목 상세 '종합 판단' 카드 미니멀 리디자인 (시안 A) · 팩터별 세부 지표 기본 접힘 (네트워크 없음).
파는 방법(추세 끝까지 · 짧게 팔기)은 매매 전략 탭에서 고르고 카드는 따라간다 (sa-v285 — 전환 자체는 tests/test_ma50_exit_sa285.py).

main.js 의 카드 함수만 떼어 가짜 화면 위에서 node 로 실행한다.
실행:  python -m pytest tests/test_verdict_card_sa280.py -q
"""
import json
import os
import re
import shutil
import subprocess

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
IDS = ("verdictBadge scoreBar scoreMarker scoreBreakdown fundMissing planBasis planBasisName tradeRecBanner entryPrice entryDist targetPrice targetDist "
       "stopLoss stopDist tradeMetaRow trendGuide tlBanner tlEntry tlEntryBasis tlEntryDist tlLow tlLowDist tlMeta tlBasis "
       "verdictPaperBuy verdictPaperBuySub").split()


def _read(*p):
    with open(os.path.join(ROOT, *p), encoding="utf-8") as f:
        return f.read()


MAIN = _read("static", "js", "main.js")


def _card_html():
    h = _read("templates", "index.html")
    i = h.index('<section class="card verdict-card">')
    return h[i:h.index("</section>", i)]


def _card_css():
    css = _read("static", "css", "style.css")
    i = css.index("══ sa-v280 종합 판단 카드")
    return css[i:css.index("/* 매매 전략 탭", i)]


def _card_js():
    fn = lambda n: re.search(r"^function " + n + r"\(.*?^\}", MAIN, re.S | re.M).group(0)
    i = MAIN.index("function _paperPlan(")
    return "\n".join([fn("fmt"), fn("_esc"), "function renderStrategy() {}", MAIN[i:MAIN.index("function renderDrawdowns(")]])


JS = r"""
const mk = (id) => { const c = new Set(); return { id, textContent: '', innerHTML: '', title: '', href: '', hidden: false, dataset: {}, tabIndex: 0,
  set className(v) { c.clear(); String(v).split(/\s+/).filter(Boolean).forEach((x) => c.add(x)); }, get className() { return [...c].join(' '); },
  classList: { add: (x) => c.add(x), remove: (x) => c.delete(x), contains: (x) => c.has(x), toggle: (x, on) => (on ? c.add(x) : c.delete(x)) },
  addEventListener() {}, setAttribute() {}, querySelector: () => null }; };
const els = {}, seg = [0, 1, 2, 3, 4].map(() => mk('i'));
globalThis.localStorage = { getItem: () => null, setItem() {} };
globalThis.document = { getElementById: (id) => (els[id] = els[id] || mk(id)), querySelectorAll: (q) => (q === '#scoreBar i' ? seg : []) };
"""
RUN = r"""
const strip = (h) => h.replace(/<[^>]+>/g, '').replace(/\s+/g, ' ').trim();
const TL = { price: 100000, high20: 110000, dist_high20_pct: 10, ma20: 97000, ma50: 95000, dist_ma50_pct: -5, rs_score: 12.34, rs_rank: 3, rs_pct: 1.2, ret60: 20, ret20: 5,
  index_name: 'KOSPI', index_above_ma120: true, stop_7pct: 93000, stop_pct: 7, fund_score: 60, fund_ok: true, fund_min: 45, v2_state: 'b2_top' };
const A = { score: 3, verdict: '중립 / 관망', trade_recommendation: 'neutral', avoid_kind: null, trend_score: 50, risk_reward_ratio: 2.25, stop_distance_pct: 20.6,
  target_basis: 'ATR×3 (신고가 구간)', entry_price: 86500, target_price: 126600, stop_loss: 68700, entry_confidence: 'patient', diff_pct: 13.5, ref_price: 100000,
  score_breakdown: { tech: { score: 63, label: '강세', tone: 'bull' }, fund: { score: 52, grade: 'C+' }, macro: { score: 2, label: '중립', summary: 's' }, weights: { tech: .55, fund: .45 } },
  ma50_guide: { ma50: 95000, above: true, gap_pct: 5 }, trend_long_plan: TL };
const S = { ticker: '000000.KS', currency: 'KRW', current_price: 100000 };
const go = (a, s, mode) => {
  _planMode = mode || 'swing';
  renderVerdict({ ...A, ...a }, { ...S, ...s });
  const o = {}; for (const k in els) o[k] = { t: els[k].textContent || strip(els[k].innerHTML), c: els[k].className, h: els[k].hidden, href: els[k].href };
  o.seg = seg.map((x) => x.className); return o;
};
const tl = (o) => ({ trend_long_plan: { ...TL, ...o } });
console.log(JSON.stringify({
  neutral: go({}), now: go({ entry_confidence: 'immediate', diff_pct: 0.01 }),
  strong: go({ trade_recommendation: 'strong', verdict: '강한 매수', score: 60, entry_confidence: 'immediate', trend_score: 75 }),
  none: go({ trade_recommendation: 'avoid', avoid_kind: 'avoid', verdict: '매도', score: -30, trend_score: 10, entry_price: null, target_price: null, target_basis: null,
    risk_reward_ratio: null, stop_distance_pct: null, entry_confidence: null, diff_pct: null, rr_avoid: false, stop_loss: 96000, ma50_guide: { ma50: 103300, above: false, gap_pct: 3.3 } }, { fund_missing: ['info'] }),
  pull: go({ trade_recommendation: 'avoid', avoid_kind: 'pullback', verdict: '매수', score: 28, rr_avoid: true, risk_reward_ratio: 1.05, target_basis: '20일 고점', stop_distance_pct: 4 }),
  segs: [-100, -51, -50, -21, -20, 0, 19, 20, 49, 50, 100, null].map((s) => go({ score: s }).seg.map((c, i) => (c ? i + c.slice(2) : '')).join('')),
  trend: Object.fromEntries(['regime_off', 'below_ma50', 'b2_top', 'b2_buffer', 'b4', 'near', 'none'].map((st) => [st, go(tl({ v2_state: st }), {}, 'trend')])),
  broke: go(tl({ v2_state: 'b4', dist_high20_pct: -2, dist_ma50_pct: 3.3, fund_ok: false, fund_score: 40, rs_rank: null, rs_pct: null }), {}, 'trend'),
  xss: go({ target_basis: '<img src=x>' }).tradeMetaRow.t,
}));
"""


@pytest.fixture(scope="module")
def out():
    node = shutil.which("node")
    if not node:
        pytest.skip("node 없음")
    r = subprocess.run([node, "-"], input=JS + _card_js() + RUN, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-2000:]
    return json.loads(r.stdout)


def test_markup_keeps_ids_and_has_no_nested_boxes():
    h = _card_html()
    for i in IDS:
        assert h.count(f'id="{i}"') == 1, i
    assert h.count('<details class="vc-details">') == 2 and "<details class=\"vc-details\" open" not in h      # 기본 접힘
    assert "상세 산출 근거 · 매도 기준" in h and "plan-mode" not in h and "중장기" not in h and h.count("<i></i>") == 5
    css = _card_css()
    assert "gradient" not in css and "@media" not in css and "tabular-nums" in css
    for sel in (".target-item", ".trade-rec-banner", ".trade-meta-row", ".score-breakdown", ".vc-rows"):         # 상자(배경 · 네 면 테두리) 없음
        body = re.search(r"^" + re.escape(sel) + r" \{(.*?)\}", css, re.S | re.M)
        assert not body or ("background" not in body.group(1) and not re.search(r"border:", body.group(1))), sel
    assert re.search(r"\.verdict-buy-btn \{[^}]*min-height: 46px[^}]*background: var\(--bg3\); border: 1px solid var\(--border-strong\)", css, re.S)
    whole = _read("static", "css", "style.css")
    assert ".score-bar-bg" not in whole and ".sb-tag" not in whole and ".verdict-content" not in whole            # 예전 규칙은 남기지 않음


def test_swing_plan_text(out):
    n = out["neutral"]
    assert n["verdictBadge"]["t"] == "중립 · 관망" and n["scoreBreakdown"]["t"] == "기술 63 · 재무 52 · 매크로 +2"
    assert n["tradeRecBanner"]["t"] == "풀백 대기 권장 · 추세 50/100" and "is-wait" in n["tradeRecBanner"]["c"]       # -13.5% 는 진입 추천가 행에만
    assert (n["entryPrice"]["t"], n["entryBasis"]["t"], n["entryDist"]["t"], n["entryDist"]["c"]) == ("86,500원", "현재가 대비", "-13.5%", "")
    assert (n["targetDist"]["t"], n["targetDist"]["c"]) == ("+46.4%", "target-dist up")
    assert (n["stopDist"]["t"], n["stopDist"]["c"]) == ("-20.6%", "target-dist down")
    assert n["tradeMetaRow"]["t"] == "손익비 1:2.25목표 ATR×3 · 변동성 큼"                                       # 손절 거리는 손절가 행과 겹쳐 뺌
    assert "ATR×3 (신고가 구간)" in n["tradeBasis"]["t"] and "진입 추천가 대비" in n["tradeBasis"]["t"]
    assert "50일선 95,000원 (-5.0%) 종가 이탈 시 매도" in n["trendGuide"]["t"] and "갭 +3%↑ 15분 돌파 · 오후 고점 재돌파" in n["trendGuide"]["t"]
    assert out["now"]["tradeRecBanner"]["t"] == "현재 가격대 매수 가능 · 추세 50/100"
    assert (out["now"]["entryBasis"]["t"], out["now"]["entryDist"]["t"]) == ("현재가 수준", "0.0%")
    s = out["strong"]["tradeRecBanner"]
    assert s["t"] == "강한 매수 신호 · 즉시 진입 가능 · 추세 75/100" and "is-up" in s["c"]
    assert "<img" not in out["xss"]


def test_avoid_states(out):
    a = out["none"]
    assert a["entryPrice"]["t"] == a["targetPrice"]["t"] == "관망" and "disabled" in a["entryPrice"]["c"] and "disabled" in a["targetPrice"]["c"]
    assert a["entryDist"]["t"] == a["targetDist"]["t"] == a["entryBasis"]["t"] == "" and a["stopDist"]["t"] == "-4.0%"
    assert a["tradeRecBanner"]["t"] == "진입 비추천 · 추세 10/100 (약함)" and "is-down" in a["tradeRecBanner"]["c"]
    assert "hidden" in a["tradeMetaRow"]["c"] and "손절 %현재가 대비" in a["tradeBasis"]["t"] and "50일선 103,300원 (+3.3%) 아래" in a["trendGuide"]["t"]
    assert a["fundMissing"]["h"] is False and out["neutral"]["fundMissing"]["h"] is True
    p = out["pull"]
    assert p["tradeRecBanner"]["t"] == "눌림목 대기 · 손익비 부족 · 추세 50/100" and "is-wait" in p["tradeRecBanner"]["c"]
    assert "1.5 이상 필요 · 20일 고점까지 여유 부족" in p["tradeBasis"]["t"] and "진입 방식" not in p["tradeBasis"]["t"]
    assert "disabled" in p["entryPrice"]["c"] and "disabled" not in out["neutral"]["entryPrice"]["c"]


def test_meter_uses_same_edges_as_server_verdict(out):
    assert out["segs"] == ["0 down", "0 down", "1 down", "1 down", "2", "2", "2", "3 up", "3 up", "4 up", "4 up", ""]
    ai = _read("analysis", "ai_analysis.py")
    assert [int(x) for x in re.findall(r"if combined_score >= (-?\d+):\s*verdict", ai)] == [50, 20, -20, -50]
    assert out["strong"]["scoreMarker"]["t"] == "종합 점수 5단계 중 5단계 · 매우 강세"


def test_trend_plan_text_has_no_internal_codes(out):
    t = out["trend"]
    assert {k: (v["tlBanner"]["t"], v["tlBanner"]["c"].split()[-1]) for k, v in t.items()} == {
        "regime_off": ("신규 진입 보류 · KOSPI 120일선 아래", "is-down"), "below_ma50": ("50일선 아래 · 추세 매도 구간", "is-down"),
        "b2_top": ("신규 진입 구간 · 주도주 3위", "is-up"), "b2_buffer": ("보유 유지 구간 · 주도주 3위 · 신규는 6위 안", "is-wait"),
        "b4": ("신규 진입 구간 · 20일 고가 돌파 · RS 상위 1.2%", "is-up"), "near": ("돌파 대기 · 20일 고가 근접", "is-wait"),
        "none": ("주도주 조건 대기 · 50일선 위", "is-wait")}
    b = t["b2_top"]
    assert [b[k]["t"] for k in ("tlEntry", "tlEntryBasis", "tlEntryDist", "tlLow", "tlLowDist", "tlMeta")] == [
        "86,500원", "현재가 대비", "-13.5%", "95,000원", "-5.0%", "RS +12.3KOSPI 120일선 위"]
    assert "매도 기준종가가 50일선 아래로 내려가면" in b["tlBasis"]["t"] and "+15%" not in b["tlBasis"]["t"]
    assert t["below_ma50"]["tlEntry"]["t"] == "관망" and t["below_ma50"]["tlEntryDist"]["t"] == "" and "50일선 회복 뒤" in t["below_ma50"]["tlBasis"]["t"]
    assert "disabled" in t["regime_off"]["tlEntry"]["c"] and "disabled" not in b["tlEntry"]["c"]
    x = out["broke"]                                                       # 색은 부호대로 (50일선이 현재가 위 = 빨강)
    assert x["tlLowDist"]["c"] == "target-dist up" and b["tlLowDist"]["c"] == "target-dist down"
    assert x["tlMeta"]["t"].endswith("재무 45점 미만") and "40점 (45점 미만 주의)" in x["tlBasis"]["t"]
    for case in [*t.values(), *(out[k] for k in ("neutral", "strong", "none", "pull"))]:
        assert not re.search(r"\b(A1|A5|ORB|B2|B4)\b|HOD", " ".join(v["t"] for k, v in case.items() if k != "seg"))


def test_paper_buy_links(out):
    from urllib.parse import parse_qs, urlsplit
    q = lambda c: {k: v[0] for k, v in parse_qs(urlsplit(c["verdictPaperBuy"]["href"]).query).items()}
    assert q(out["neutral"]) == {"buy": "000000.KS", "target": "126600", "stop": "68700", "memo": "[짧게 팔기 · 중립 / 관망] 목표가·손절가 자동 예약"}
    assert q(out["none"]) == q(out["pull"]) == {"buy": "000000.KS"} and "muted" in out["none"]["verdictPaperBuy"]["c"]
    assert q(out["trend"]["b2_top"]) == {"buy": "000000.KS", "stop": "95000", "memo": "[추세 끝까지] 50일선 이탈 매도 자동 예약"}


def test_factor_details_collapsed_by_default():
    assert '<details class="vl-more">\n      <summary>팩터별 세부 지표<svg' in MAIN and 'class="vl-more" open' not in MAIN


def test_versions():
    assert "CACHE_VERSION = 'sa-v285'" in _read("static", "service-worker.js")
    assert "main.js?v=182" in _read("templates", "index.html")
    for t in ("index", "ai_bots", "portfolio", "screener", "trading"):
        assert "style.css?v=261" in _read("templates", f"{t}.html"), t
