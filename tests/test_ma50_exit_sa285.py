"""sa-v285 매도선 50일선 일괄 전환 · 매도 전략 2종 — 네트워크 없는 단위 테스트.

같은 일봉 하나로 추세 탭 · 종목 상세 카드 · 매매 전략 탭 · 모의 매수 · 장 마감 알림 · 신호 기록이 모두 같은 50일선으로
같은 판정(위 / 아래)을 내리는지, 매도 전략을 고르면 맵 · 카드 · 모의 매수가 함께 바뀌는지 확인한다.
실행: python -m pytest tests/test_ma50_exit_sa285.py -q
"""
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import timedelta
from types import SimpleNamespace as N
from urllib.parse import parse_qs, urlsplit

import numpy as np
import pandas as pd
import pytest
from asset_ver import sw_ver, ver

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
for _k in ("BOT_SCHEDULER", "SECTORMAP_SCHEDULER", "SCREENER_SCHEDULER", "TRENDS_SCHEDULER"):
    os.environ.setdefault(_k, "0")
os.environ.setdefault("DISCLOSURES_ENABLED", "0")
os.environ.setdefault("FLASK_SECRET_KEY", "test-only-key")

import analysis.ai_analysis as AA
import screening.trend_setups as TS
import services.trend_alerts as TA
from analysis.indicators import add_all_indicators


def _read(*p):
    with open(os.path.join(ROOT, *p), encoding="utf-8") as f:
        return f.read()


MAIN, CSS = _read("static", "js", "main.js"), _read("static", "css", "style.css")
SCR, UI, NOTIFY = (_read("static", "js", f) for f in ("screener.js", "ui.js", "notify.js"))
INDEX = _read("templates", "index.html")


def bars(drop=0.0, n=130, end="2027-01-08"):
    """꾸준히 오르다가 마지막 날만 drop% 내린 일봉. 50일선 ≈ 마지막 값의 -11%."""
    c = 100 * 1.005 ** np.arange(n)
    c[-1] = c[-2] * (1 - drop / 100)
    ix = pd.bdate_range(end=end, periods=n)
    return pd.DataFrame({"Open": c, "High": c * 1.004, "Low": c * 0.996, "Close": c, "Volume": np.full(n, 1e6)}, index=ix)


CASES = {"above": bars(0), "ma20_only": bars(8), "below": bars(15)}          # 20일선 · 50일선 위 / 20일선만 깸 / 50일선 아래


@pytest.fixture(scope="module")
def results():
    out = {}
    for k, df in CASES.items():
        a = AA.analyze_signals(add_all_indicators(df.copy()), {"currency": "USD"})
        a["trend_long_plan"]["fund_ok"] = None
        out[k] = json.loads(json.dumps(a, default=float))
    return out


# ── 1. 같은 일봉 → 같은 50일선 · 같은 판정 ─────────────────────────────────────────
def test_one_line_everywhere(results):
    for k, df in CASES.items():
        c, a = df["Close"].to_numpy(), results[k]
        price, want = float(c[-1]), float(c[-50:].mean())
        below = k == "below"
        assert bool(price < want) is below and (k == "above") is bool(price >= c[-20:].mean()), k
        # 추세 탭이 저장하는 값 = 상세 카드 · 매매 전략 값
        assert TS._ma50(c) == pytest.approx(want) == pytest.approx(AA.ma50_of(df))
        tl, g = a["trend_long_plan"], a["ma50_guide"]
        assert tl["ma50"] == round(want, 4) == g["ma50"], k
        assert (tl["v2_state"] == "below_ma50") is below and g["above"] is not below
        assert tl["dist_ma50_pct"] == round((want / price - 1) * 100, 2)
        # 신호 기록: 새 기준일 뒤에 포착한 신호는 같은 날 같은 판정으로 끝난다
        r = N(signal_date=TS.SIG_MA50_SINCE + timedelta(days=2), market="US", ticker="T", name=None, status="open", entry_date=df.index[-3].date(), entry_price=float(c[-3]),
              exit_date=None, exit_price=None, exit_reason=None, hold_days=0, current_price=None, current_ret_pct=None, final_ret_pct=None, mfe_pct=None, mae_pct=None, updated_at=None)
        TS.track_log(r, df, "US")
        assert (r.status, r.exit_reason) == (("closed", "ma50_break") if below else ("open", None)), k
        # 추세 탭 '꺾임' 과 알림: 진행 중이던 종목이 이날 꺾였는지
        v = {"view_state": "broken" if price < TS._ma50(c) else "on"}
        row = N(market="US", view_state=v["view_state"], view_since=df.index[-30].date(), base_date=df.index[-1].date(), total_score=70)
        assert TA.evaluate_badge(row, True) == ("exit" if below else None)


def test_live_price_moves_every_text(results):
    a = json.loads(json.dumps(results["above"]))
    ma = a["trend_long_plan"]["ma50"]
    AA.apply_live_price(a, ma * 0.99)
    assert a["ma50_guide"]["above"] is False and a["trend_long_plan"]["v2_state"] == "below_ma50" and a["ma50_guide"]["ma50"] == ma
    AA.apply_live_price(a, ma * 1.01)
    assert a["ma50_guide"]["above"] is True and a["trend_long_plan"]["v2_state"] != "below_ma50"
    assert "50일선" in a["ma50_guide"]["text"] and "종가 이탈 시 청산" in a["ma50_guide"]["text"] and "ma20_guide" not in a


def test_weekly_chart_uses_daily_line():
    """주봉 · 월봉으로 보고 있어도 매도선은 일봉 50일선 (주봉 50개 평균이 섞이지 않게)."""
    d = CASES["above"]
    w = bars(0, n=130).assign(Close=lambda x: x["Close"] * 0.5)
    a = AA.analyze_signals(add_all_indicators(w), {"currency": "USD"}, df_daily=d)
    assert a["ma50_guide"]["ma50"] == a["trend_long_plan"]["ma50"] == round(AA.ma50_of(d), 4)
    src = _read("app.py")
    assert "df_daily=" in src


def test_short_history_has_no_line():
    d = bars(0, n=40)
    a = AA.analyze_signals(add_all_indicators(d), {"currency": "USD"})
    assert AA.ma50_of(d) is None and a["ma50_guide"] is None and a["trend_long_plan"]["ma50"] is None and TS._ma50(d["Close"].to_numpy()) is None
    assert a["trend_long_plan"]["v2_state"] != "below_ma50"


# ── 2. 화면: 매도 전략 2장 ↔ 맵 · 종합 판단 카드 · 모의 매수 ────────────────────────────
JS = r"""
const mk = (id) => { const c = new Set(), on = {}; return { id, textContent: '', innerHTML: '', title: '', href: '', hidden: false, dataset: {}, on,
  set className(v) { c.clear(); String(v).split(/\s+/).filter(Boolean).forEach((x) => c.add(x)); }, get className() { return [...c].join(' '); },
  classList: { add: (x) => c.add(x), remove: (x) => c.delete(x), contains: (x) => c.has(x), toggle: (x, v) => (v ? c.add(x) : c.delete(x)) },
  addEventListener(k, f) { on[k] = f; }, setAttribute() {}, contains: () => false, scrollIntoView() { log.push('scroll'); },
  querySelector: () => ({ focus() { log.push('focus'); } }) }; };
const els = {}, log = [], mem = {}; let lsFail = false;
globalThis.localStorage = { getItem: (k) => { if (lsFail) throw 0; return mem[k] ?? null; }, setItem(k, v) { mem[k] = v; } };
globalThis.document = { getElementById: (id) => (els[id] = els[id] || mk(id)), querySelectorAll: () => [], activeElement: null };
globalThis.matchMedia = () => ({ matches: false });
const switchDetailTab = (t) => log.push('tab:' + t);
"""
RUN = r"""
const A = __A__, S = { ticker: 'T', currency: 'USD' };
const strip = (h) => h.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim();
const cards = (h) => [...h.matchAll(/<button type="button" class="(sw-card[^"]*)"[^>]*data-mode="(\w+)" aria-checked="(\w+)" tabindex="(-?\d)"( disabled)?>([\s\S]*?)<\/button>/g)]
  .map((m) => ({ on: m[1].includes(' on'), mode: m[2], checked: m[3], tab: m[4], off: !!m[5], text: strip(m[6]) }));
const snap = () => { const h = els.strategyPanel.innerHTML, links = [...h.matchAll(/class="st-buy" href="([^"]*)"/g)].map((m) => m[1].replace(/&amp;/g, '&')); return {
  basis: els.planBasisName.textContent, swing: !els.swingPlan.hidden, trend: !els.trendPlan.hidden, card: els.verdictPaperBuy.href, sub: els.verdictPaperBuySub.textContent, link: links[0], n: links.length,
  mode: strip((h.match(/<h3 class="st-title">[\s\S]*?<\/h3>/) || [''])[0]), tags: strip((h.match(/<div class="st-tags">[\s\S]*?<\/div>/) || [''])[0]),
  marks: [...h.matchAll(/<span class="st-lab-n">([^<]*)<\/span><b>([^<]*)</g)].map((m) => [m[1], m[2]]), cards: cards(h), text: strip(h), banner: strip(els.tlBanner.innerHTML), low: els.tlLow.textContent, saved: mem.sellMode ?? null, log: log.splice(0) }; };
const show = (a, s) => { const st = { ...S, current_price: a.trend_long_plan ? a.trend_long_plan.price : a.ref_price, ...s }; renderVerdict(a, st); return snap(); };
const press = (mode) => { els.strategyPanel.on.click({ target: { closest: (q) => (q === '.sw-card' && mode ? { dataset: { mode } } : null) } }); return snap(); };
const key = (k, inCard = true) => { let stop = false; els.strategyPanel.on.keydown({ key: k, preventDefault() { stop = true; }, target: { closest: () => (inCard ? {} : null) } }); return { ...snap(), stop }; };
const o = { first: show(A.above) };
o.swing = press('swing'); o.back = press('trend'); o.other = press(null);
o.arrow = key('ArrowRight'); o.arrow2 = key('ArrowLeft'); o.tabKey = key('Tab'); o.outside = key('ArrowRight', false);
els.planBasis.on.click(); o.go = log.splice(0);
o.below = show(A.below); o.belowSwing = press('swing'); press('trend');
o.krw = show(A.above, { currency: 'KRW' });
const no = { ...A.above, trend_long_plan: null, ref_price: A.above.trend_long_plan.price };
o.noTrend = show(no); o.noTrendPick = press('trend'); o.kept = show(A.above);
o.noMa = show({ ...A.above, trend_long_plan: { ...A.above.trend_long_plan, ma50: null, dist_ma50_pct: null } });
o.avoid = (press('swing'), show({ ...A.above, trade_recommendation: 'avoid', entry_price: null, target_price: null, risk_reward_ratio: null }));
o.noPlan = show({ ...A.above, price_plan: null });
o.odds = Object.fromEntries(['USD', 'KRW', 'JPY'].map((c) => [c, [1.49, 1.5, 1.74, 1.75, 2, 2.49, 2.5, 3, 3.99, 4, 9, null].map((r) => { const x = _rrOdds(r, c); return x && [x.band, x.win, x.lose]; })]));
console.log(JSON.stringify(o));
"""


def _strategy_js():
    fn = lambda n: re.search(r"^function " + n + r"\(.*?^\}", MAIN, re.S | re.M).group(0)
    i, j = MAIN.index("function _paperPlan("), MAIN.index("function renderDrawdowns(")
    k, m = MAIN.index("function _stFmt("), MAIN.index("// ── 수익률 트래커")
    return "\n".join([fn("_curSym"), fn("_money"), fn("fmt"), fn("_esc"), MAIN[i:j], MAIN[k:m]])


@pytest.fixture(scope="module")
def ui(results):
    node = shutil.which("node")
    if not node:
        pytest.skip("node 없음")
    r = subprocess.run([node, "-"], input=JS + _strategy_js() + RUN.replace("__A__", json.dumps(results)), capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-2500:]
    return json.loads(r.stdout)


def _q(href):
    return {k: v[0] for k, v in parse_qs(urlsplit(href).query).items()}


def test_default_is_trend_and_all_places_agree(ui, results):
    f, ma = ui["first"], results["above"]["trend_long_plan"]["ma50"]
    assert f["basis"] == "추세 보유" and f["trend"] and not f["swing"] and f["saved"] is None and f["mode"] == "가격 구간 맵 추세 보유"
    line = f"${ma:,.2f}"
    assert f["low"] == line.lstrip("$") and ["청산 기준 (50일선)", line] in f["marks"] and line in f["cards"][0]["text"]            # 카드 · 맵 · 매도 전략 같은 숫자
    assert f["n"] == 1 and f["link"] == f["card"]                                                                    # 모의 매수 링크도 두 곳이 같음
    assert _q(f["card"]) == {"buy": "T", "stop": f"{ma:.2f}", "memo": "[추세 보유] 50일선 이탈 매도 자동 예약"} and f["sub"] == "손절가 50일선 자동 입력"
    t, s = f["cards"]
    assert (t["mode"], t["on"], t["checked"], t["tab"]) == ("trend", True, "true", "0") and (s["mode"], s["on"], s["checked"], s["tab"]) == ("swing", False, "false", "-1")
    assert t["text"].startswith("추세 보유 기본 청산 기준 50일선 이탈 시") and "익절가 상단 제한 없음 평균 보유 약 7주 +30% 이상 수익 비율 6%" in t["text"]
    assert s["text"].startswith("단기 스윙 목표가") and "평균 보유 약 2주 목표 먼저 / 손절 먼저" in s["text"]
    assert "+30% 이상 수익 비율 11%" in ui["krw"]["cards"][0]["text"]


def test_picking_a_card_moves_everything(ui, results):
    s, a = ui["swing"], results["above"]
    assert s["basis"] == "단기 스윙" and s["swing"] and not s["trend"] and s["saved"] == "swing" and s["mode"] == "가격 구간 맵 단기 스윙"
    assert [c["checked"] for c in s["cards"]] == ["false", "true"] and s["link"] == s["card"] and s["log"] == ["focus"]
    names = [m[0] for m in s["marks"]]
    assert "손절가" in names and not any("50일선" in n for n in names)
    if a["target_price"]:
        assert f"${a['target_price']:,.2f}" in s["cards"][1]["text"] and f"${a['stop_loss']:,.2f}" in s["cards"][1]["text"]
    same = lambda x: {k: v for k, v in x.items() if k not in ("log", "saved", "stop")}
    assert same(ui["back"]) == same(ui["first"]) and ui["back"]["saved"] == "trend" and same(ui["other"]) == same(ui["back"])
    # 라디오 묶음: 화살표로 바꾸고 초점이 따라간다. 다른 키 · 카드 밖에서는 그대로
    assert ui["arrow"]["basis"] == "단기 스윙" and ui["arrow"]["stop"] and ui["arrow"]["log"] == ["focus"] and ui["arrow2"]["basis"] == "추세 보유"
    assert not ui["tabKey"]["stop"] and not ui["outside"]["stop"] and ui["outside"]["basis"] == "추세 보유"
    assert ui["go"] == ["tab:strategy", "scroll", "focus"]                                                            # '변경 →'


def test_below_line_is_marked_and_uses_7pct(ui, results):
    b, tl = ui["below"], results["below"]["trend_long_plan"]
    assert "손절선 이탈" in b["banner"] and "손절선 이탈" in b["tags"] and "기본 50일선 아래" in b["cards"][0]["text"]
    assert _q(b["card"]) == {"buy": "T", "stop": f"{tl['stop_7pct']:.2f}", "memo": "[추세 보유] 손절 -7% 자동 예약"} == _q(b["link"])
    assert tl["stop_7pct"] == pytest.approx(tl["price"] * 0.93) and b["sub"] == "손절 -7% 자동 입력"
    assert "50일선 아래" in ui["belowSwing"]["cards"][0]["text"]                                                       # 단기 스윙를 골라도 표시는 남음
    assert "손절선 이탈" not in ui["first"]["tags"] + ui["first"]["banner"]


def test_missing_data(ui):
    n = ui["noTrend"]                                                     # 일봉이 모자라면 추세 보유를 고를 수 없고 단기 스윙로 보여 준다
    assert n["basis"] == "단기 스윙" and n["swing"] and n["cards"][0]["off"] and not n["cards"][1]["off"] and n["cards"][1]["checked"] == "true"
    assert ui["noTrendPick"]["basis"] == "단기 스윙" and ui["kept"]["basis"] == "추세 보유"                           # 고른 값은 그대로 남음
    m = ui["noMa"]
    assert m["low"] == "—" and "일봉 50개가 모이면 표시" in m["cards"][0]["text"] and ["손절 -7%"] == [x[0] for x in m["marks"] if "손절" in x[0]]
    assert _q(m["card"])["memo"] == "[추세 보유] 손절 -7% 자동 예약"
    a = ui["avoid"]
    assert _q(a["card"]) == {"buy": "T"} and "목표가 관망" in a["cards"][1]["text"] and "자료 없음" in a["cards"][1]["text"]
    assert "부족합니다" in ui["noPlan"]["text"]
    for k, v in ui.items():
        if isinstance(v, dict) and "text" in v:
            assert not re.search(r"NaN|undefined|null|Infinity", v["text"]), k


def test_odds_table_matches_spec(ui):
    bands = ["1.5~1.75", "1.5~1.75", "1.75~2", "2~2.5", "2~2.5", "2.5~3", "3~4", "3~4", "4 이상", "4 이상"]
    want = {"USD": [(41, 58), (37, 61), (33, 64), (29, 67), (23, 70), (17, 77)], "KRW": [(37, 60), (34, 62), (30, 65), (23, 70), (20, 75), (14, 80)]}
    order = list(dict.fromkeys(bands))
    for cur, w in want.items():
        assert ui["odds"][cur] == [None] + [[b, *w[order.index(b)]] for b in bands] + [None], cur
    assert ui["odds"]["JPY"] == [None] * 12                                # 한국 · 미국 밖 종목은 자료 없음


# ── 3. 화면 문구 · CSS · 옛 기준이 남지 않음 ─────────────────────────────────────────
def test_card_markup():
    card = INDEX[INDEX.index('<section class="card verdict-card">'):]
    card = card[:card.index("</section>")]
    assert re.search(r'<button type="button" id="planBasis" class="vc-basis"[^>]*>기준: <b id="planBasisName">추세 보유</b> · 변경 <span aria-hidden="true">→</span></button>', card)
    assert "plan-mode" not in INDEX and "planModeTabs" not in INDEX + UI + MAIN and "중장기 추세" not in card and "20일선" not in card
    assert re.search(r'id="swingPlan"[^>]* hidden', card) and not re.search(r'id="trendPlan"[^>]* hidden', card)       # 첫 화면부터 기본값
    for s in (".pm-btn", ".plan-mode", ".st-card", ".st-scen", ".st-rows"):
        assert s not in CSS, s


def test_old_wording_is_gone():
    """sa-v288 문구: 매도 전략 · 추세 보유 · 단기 스윙 · 청산 기준 · 익절가."""
    for s in ("파는 방법", "추세 끝까지", "짧게 팔기", "매도선", "보통 보유", "넘게 번 비율", "자동 채움", "종가가 50일선 아래", "산출 근거 · 매도 기준"):
        assert s not in MAIN and s not in INDEX, s
    assert '<div class="target-label">익절가</div><div class="target-value">상단 제한 없음</div>' in INDEX and "청산 기준 (50일선)" in INDEX


def test_no_20day_exit_left_in_screens():
    """매도 기준으로서의 20일선 문구가 화면 코드에 남아 있지 않다 (20일 고가 돌파 · 차트 이동평균 · 정량 봇 설명은 별개)."""
    for name, src in (("screener.js", SCR), ("main.js", MAIN), ("notify.js", NOTIFY)):
        for s in ("매도선(20일선)", "매도선 (20일선)", "20일선 이탈 매도", "20일선·트레일링", "추세 청산 구간", "ma20_guide", "dist_ma20_pct"):
            assert s not in src, (name, s)
    assert "매도선(50일선) 여유" in SCR and "trMa20" not in SCR
    alerts = _read("services", "trend_alerts.py")
    assert "trend_warn\"" not in alerts and "매도선(50일선)" in alerts


def test_two_cards_css():
    assert re.search(r"\.sw-wrap \{ container-type: inline-size; container-name: sell-ways;", CSS)
    assert ".sw-ways { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }" in CSS
    assert "@container sell-ways (max-width: 559px) { .sw-ways { grid-template-columns: minmax(0, 1fr); } }" in CSS
    assert "@container tr-head (max-width: 559px)" in CSS                  # 추세 탭 상태 칸도 560px 미만에서 가로 스크롤
    assert len(re.findall(r"@media[^{]*width", CSS)) <= 221 and CSS.count("gradient") <= 34 and not re.search(r"transition:\s*all", CSS)
    assert CSS.count("{") == CSS.count("}")


def test_versions():
    assert sw_ver(_read("static", "service-worker.js")) >= 305
    assert ver(INDEX, "main.js") >= 187 and ver(_read("templates", "screener.html"), "screener.js") >= 56
    for t in ("ai_bots", "index", "portfolio", "screener", "trading"):
        h = _read("templates", f"{t}.html")
        assert ver(h, "style.css") >= 267 and ver(h, "notify.js") >= 20 and ver(h, "ui.js") >= 3, t
    assert '"arena"' not in MAIN and "'arena'" not in MAIN


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
