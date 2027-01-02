"""커스텀 봇 창 PR 3 (Step 10) — 수급 · 실적 · 뉴스 1단계 필터(로컬 표만) · 4단 깔때기 · 1단계로 옮기는 지표 6개. 네트워크 없음."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pytest

import analysis.theme_news as TN
import test_lab_prefilter_step9 as S9
from services import lab_ai_draft as AI, lab_config as LC, lab_rules_eval as LE
from test_lab_custom_v2 import bad, stock, v2
from test_lab_modal_step4 import RULE
from test_lab_prefilter_step9 import found, line
from test_lab_runner_stage4 import CLOCK, EX, KR1, M, RUN, U, bot, db, kst, orders, px, tick, web
from test_lab_ui_stage5 import node, read

fresh, _env, _fill, _more, _pr2b, _night, _pre = S9.fresh, S9._env, S9._fill, S9._more, S9._pr2b, S9._night, S9._pre
TOP, KR2, ETF = {"source": "top_turnover"}, "000660.KS", "091160.KS"
NEW = {"kr_foreign_streak_min": 3, "kr_inst_streak_min": 2, "kr_foreign_5d_only": True, "earn_beat_streak_min": 2, "short_pct_min": 1, "short_pct_max": 10, "theme_buzz_min": 5}
NEWS = {}


@pytest.fixture(autouse=True)
def _local_only(_pre, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("밖에 물으면 안 됨")
    NEWS.clear()
    RUN._LATE.clear()
    RUN.D.update(Lead=M.ScreenerSignal, flow=boom, earn=boom, short=boom)
    monkeypatch.setattr(TN, "themes", lambda: [{"id": "chip", "tickers": ["AAA", "BBB", KR1]}, {"id": "ai", "tickers": ["AAA"]}, {"id": "late", "tickers": ["CCC"]}])
    monkeypatch.setattr(TN, "rows_for", lambda ids, days=21, today=None: {k: [("2026-12-14", n, [], None, None)] for k, n in NEWS.items() if k in ids})
    yield
    for k in ("Lead", "flow", "earn", "short", "bg"):
        RUN.D.pop(k, None)


def sig(t, age=60, **v):
    at = EX._utc_naive(CLOCK["t"] - age)
    db.session.add(M.ScreenerSignal(ticker=t, market="KR" if t.endswith(".KS") else "US", earn_updated_at=at, flow_updated_at=at, short_updated_at=at, **v))
    db.session.commit()
    RUN._SRC.clear()


def rule(ind, cmp, val, op="FIRST"):
    return {"op": op, "ind": ind, "cmp": cmp, "val": val}


def funnel(web, markets=("US",), buy=None, **u):
    r = web.post(f"{U}/preview", json={"strategy_config": v2(markets, universe={**TOP, **u}, buy={"anchor": "pullback_from_high", **(buy or {})})})
    assert r.status_code == 200, r.get_json()
    return r.get_json()


# ── 1. 설정 ─────────────────────────────────────────────────────────────
def test_config_bounds_and_old_bots_keep_their_round():
    z = LC.normalize_config(v2(("US", "KR"), universe={**TOP, **NEW}))
    assert {k: z["universe"][k] for k in NEW} == NEW and LC.normalize_config(z) == z
    old = LC.normalize_config(v2(universe=TOP))
    assert not set(NEW) & set(old["universe"]) and LC.core(LC.normalize_config(LC.full(old))) == LC.core(old) and LE.flow_tests(LC.UNI_NEW) == []
    for k, (lo, hi) in LC.UNI_INTS.items():
        for x in (lo, hi):
            LC.normalize_config(v2(universe={**TOP, k: x}))
        for x in (lo - 1, hi + 1, 2.5, "3", True):
            bad(v2(universe={**TOP, k: x}), k)
    for x in (-.1, 100.1):
        bad(v2(universe={**TOP, "short_pct_max": x}), "short_pct_max")
    bad(v2(universe={**TOP, "short_pct_min": 6, "short_pct_max": 5}), "max")
    bad(v2(universe={**TOP, "kr_foreign_5d_only": 1}), "kr_foreign_5d_only")


# ── 2. 거르기 ───────────────────────────────────────────────────────────
def test_kr_flow_uses_the_saved_table_only():
    for i, t in enumerate((KR1, KR2, "035420.KS", "035720.KS")):
        stock(t, "KR", turnover=9e11 - i)
    stock(ETF, "KR_ETF"), stock("AAA")
    sig(KR1, flow_foreign_streak=4, flow_inst_streak=-2, flow_foreign_5d=1e9), sig(KR2, flow_foreign_streak=-3, flow_inst_streak=5, flow_foreign_5d=-1e9)
    sig("035420.KS", age=2 * 86400, flow_foreign_streak=9, flow_inst_streak=9, flow_foreign_5d=1e9)                     # 하루 넘게 지난 값은 모르는 것
    KR = ("KR",)
    assert found(markets=KR, kr_foreign_streak_min=3) == [KR1] and found(markets=KR, kr_foreign_streak_min=5) == [] and found(markets=KR, kr_inst_streak_min=1) == [KR2] and found(markets=KR, kr_foreign_5d_only=True) == [KR1]
    assert found(markets=KR, kr_foreign_streak_min=3, row_missing="pass") == [KR1, "035420.KS", "035720.KS"]
    assert found(markets=("US", "KR", "KR_ETF"), kr_foreign_streak_min=3) == ["AAA", KR1, ETF]                          # 수급이 없는 시장은 거르지 않음
    assert found(markets=KR, kr_foreign_streak_min=5, pins=[KR2]) == [KR2] and found(markets=KR, source="manual", manual_tickers=[KR2], kr_foreign_streak_min=5) == [KR2]


def test_earnings_short_and_theme_news():
    for i, t in enumerate(("AAA", "BBB", "CCC", "DDD")):
        stock(t, turnover=9e8 - i)
    sig("AAA", earn_beat_streak=3, short_pct=2.), sig("BBB", earn_beat_streak=0, short_pct=20.), sig("CCC", age=2 * 86400, earn_beat_streak=8, short_pct=5.)
    assert found(earn_beat_streak_min=2) == ["AAA"] and found(short_pct_max=10) == ["AAA", "CCC"] and found(short_pct_min=10) == ["BBB"]      # 공매도는 4일까지
    NEWS.update(chip=7, ai=30)
    RUN._SRC.clear()
    assert found(theme_buzz_min=8) == ["AAA"] and found(theme_buzz_min=7) == ["AAA", "BBB"]
    assert found(theme_buzz_min=7, row_missing="pass") == ["AAA", "BBB", "CCC"]                                         # CCC = 아직 모으지 못한 테마, DDD = 테마 없음(0건)
    assert RUN._theme_buzz("DDD", CLOCK["t"]) is None and RUN._theme_buzz("AAA", CLOCK["t"]) == 30                      # 예전 조건식의 값은 그대로


def test_broken_news_table_is_unknown_not_an_error(monkeypatch):
    stock("AAA"), sig("AAA", earn_beat_streak=3)
    monkeypatch.setattr(TN, "rows_for", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("표 없음")))
    assert found(theme_buzz_min=1) == [] and found(theme_buzz_min=1, row_missing="pass") == ["AAA"] and found(earn_beat_streak_min=2) == ["AAA"]


def test_korean_short_uses_the_balance_column():
    stock(KR1, "KR"), sig(KR1, short_pct=50., short_bal_pct=1.)
    assert found(markets=("KR",), short_pct_max=5) == [KR1]


def test_discover_keeps_two_values_unless_asked():
    stock("AAA")
    w = LC.views(LC.normalize_config(v2(universe=TOP)))[0]
    assert len(RUN.discover(w, CLOCK["t"])) == 2 and len(RUN.discover(w, CLOCK["t"], count=True)) == 3


def test_filter_frees_the_fifteen_slots():
    for i in range(20):
        t = f"D{chr(65 + i)}"
        stock(t, turnover=9e8 - i), sig(t, earn_beat_streak=0)
    stock("GOOD", turnover=1e7), sig("GOOD", earn_beat_streak=4)
    a = bot(v2(universe={**TOP, "earn_beat_streak_min": 2}, buy={"anchor": "pullback_from_high", "pullback_atr": .1}))
    px("GOOD", 99.)
    tick(n=2)
    assert [z["ticker"] for z in RUN.snapshot(a.id)["items"]] == ["GOOD"]


# ── 3. 깔때기 ───────────────────────────────────────────────────────────
def test_funnel_counts_every_step(web):
    for i, t in enumerate(("AAA", "BBB", "CCC", "DDD", "EEE", "FFF")):
        stock(t, turnover=9e8 - i, change=-5. if t == "FFF" else 1.)
    line("2026-12-14", AAA={"golden_cross": True}, BBB={"golden_cross": True}, CCC={"golden_cross": True}, DDD={"golden_cross": False})
    sig("AAA", earn_beat_streak=3, short_pct=2.), sig("BBB", earn_beat_streak=0)                                        # BBB: 공매도는 모르지만 실적이 틀려 탈락
    u = dict(reg_change_min_pct=0, golden_cross_only=True, earn_beat_streak_min=2, short_pct_max=10)
    z = funnel(web, **u)
    assert z["funnel"] == {"total": 6, "after_base": 5, "after_daily": 3, "after_flow": 1, "missing": 1, "unknown": 1, "watch": 1, "flow": 2, "late": None}
    assert z["missing"] == 2 and z["matched"] == 1 and [r["ticker"] for r in z["rows"]] == ["AAA"]
    z = funnel(web, **u, row_missing="pass")
    assert (z["funnel"]["after_daily"], z["funnel"]["after_flow"], z["funnel"]["unknown"], z["missing"], z["funnel"]["missing"]) == (4, 3, 2, 0, 0)
    z = funnel(web)["funnel"]
    assert (z["total"], z["after_flow"], z["unknown"], z["flow"]) == (6, 6, 0, 0)
    z = funnel(web, source="manual", manual_tickers=["AAA", "BBB"], earn_beat_streak_min=2)["funnel"]
    assert (z["total"], z["after_base"], z["after_daily"], z["after_flow"]) == (2, 2, 2, 2)


def test_funnel_adds_up_markets_and_shows_late_rules(web):
    stock("AAA"), stock("BBB"), stock("CCC"), stock(KR1, "KR")
    sig("AAA", earn_beat_streak=3), sig("BBB", earn_beat_streak=0), sig(KR1, flow_foreign_streak=5, earn_beat_streak=2)
    z = funnel(web, ("US", "KR"), buy={"rules": [rule("earn_beat_streak", ">=", 2), rule("rsi14", "<=", 30, "AND")]})["funnel"]
    assert z["total"] == z["after_flow"] == 4 and z["late"] == {"ok": 2, "unknown": 1, "total": 4}
    RUN._LATE["_earn", "CCC"] = {"at": CLOCK["t"] - 60, "got": {"earn_beat_streak": 5}}                                 # 실행기가 이미 받아 둔 값
    buy = {"rules": [rule("earn_beat_streak", ">=", 2)]}
    assert funnel(web, buy=buy)["funnel"]["late"] == {"ok": 2, "unknown": 0, "total": 3}
    buy = {"rules": [rule("earn_beat_streak", ">=", 9), rule("rsi14", "<=", 30, "OR")]}
    assert funnel(web, buy=buy)["funnel"]["late"] == {"ok": 3, "unknown": 0, "total": 3}                                # '또는' 묶음이 남아 있으면 막지 않음


def test_preview_never_calls_out(web, monkeypatch):
    import requests
    monkeypatch.setattr(requests.Session, "request", lambda *a, **k: (_ for _ in ()).throw(AssertionError("외부 호출")))
    monkeypatch.setattr(RUN, "_late", lambda *a: (_ for _ in ()).throw(AssertionError("_late")))
    stock("AAA"), stock(KR1, "KR"), stock(ETF, "KR_ETF")
    rules = [rule(k, ">=", 1, "AND" if i else "FIRST") for i, k in enumerate(sorted(LE.LATE & set(LE.BUY_INDS)))]
    z = funnel(web, ("US", "KR", "KR_ETF"), buy={"rules": rules}, **{**NEW, "row_missing": "pass"})
    assert z["funnel"]["unknown"] == 2 and z["funnel"]["after_flow"] == 3 and S9.SEEN == []                             # AAA · KR1 은 확인 전, ETF 는 거르지 않음


def test_old_rules_and_sell_rules_keep_the_late_path():
    """예전 매수 조건식 · 매도 조건식은 지금처럼 사고팔기 직전에 뒤에서 받음"""
    assert set(RUN.LATE_FROM) >= {"kr_foreign_out", "kr_inst_out", "kr_foreign_streak", "earn_beat_streak", "short_pct"} and {"kr_foreign_out", "kr_inst_out"} <= LE.LATE
    CLOCK["t"] = kst(10)
    RUN.D["flow"] = lambda t: {"available": True, "foreign_streak": -4, "inst_streak": 2, "sum_5d": {"foreign_krw": -1}}
    assert RUN._late(KR1, ["kr_foreign_out", "kr_inst_out", "kr_foreign_streak"], CLOCK["t"])[0] == {"kr_foreign_out": 4, "kr_inst_out": 0, "kr_foreign_streak": 0}


# ── 4. 화면 · AI ────────────────────────────────────────────────────────
def test_round_trip_and_summary():
    full = LC.normalize_config(v2(("US", "KR"), universe={**TOP, **NEW}))
    old = LC.normalize_config(v2(("KR",), universe=TOP, buy__rules=[rule("kr_foreign_streak", ">=", 3), rule("theme_buzz_24h", ">=", 10, "OR")]))
    z = node(f"""const c = {json.dumps(full)}, o = {json.dumps(old)}; out.z = L.toConfig(L.toForm(c), c).config; out.o = L.toConfig(L.toForm(o), o).config; out.sum = L.stepSums(L.toForm(c)).pool; out.n = L.proDiff(L.toForm(c));
      out.row = L.ruleRow('buy', o.buy.rules[0], 0); out.fresh = L.ruleRow('buy', {{ op: 'FIRST', ind: 'rsi14', cmp: '<=', val: 30 }}, 0); out.sell = L.ruleRow('sell', {{ op: 'FIRST', ind: 'kr_foreign_out', cmp: '>=', val: 3, sell_pct: 100 }}, 0);
      const f = L.toForm(c); f.short_pct_min = '50'; out.swap = L.toConfig(f, c).field; f.short_pct_min = ''; f.theme_buzz_min = '2.5'; out.whole = L.toConfig(f, c).field;""")
    assert z["z"] == full and z["o"] == old and "필터 7" in z["sum"] and set(NEW) <= set(z["n"]) and z["swap"] == "short_pct_min" and z["whole"] == "theme_buzz_min"
    assert 'value="kr_foreign_streak" selected' in z["row"].replace("  ", " ") and "수급 · 실적 · 뉴스" not in z["fresh"] and "kr_inst_out" in z["sell"]


def test_kr_cells_show_only_with_korea():
    z = node(RULE + """
      const s = (o) => { const w = L.usage(F(o)).show; return ['kr_foreign_streak_min', 'kr_inst_streak_min', 'kr_foreign_5d_only', 'earn_beat_streak_min', 'short_pct_max', 'theme_buzz_min', 'flow'].map((k) => w[k] ? 1 : 0).join(''); };
      out.us = s({}); out.kr = s({ m_KR: true }); out.etf = s({ m_US: false, m_KR_ETF: true }); out.manual = s({ m_KR: true, source: 'manual' });""")
    assert z == {"us": "0001111", "kr": "1111111", "etf": "0001111", "manual": "0000000"}


def test_move_the_six_late_rules():
    z = node(RULE + """
      const K = { m_US: false, m_KR: true }, M = (r, o) => L.legacyMoves(F({ ...K, buy_rules: R(r), ...o })).map((x) => [x.set || null, x.to || x.why])[0];
      out.f = M(['', 'kr_foreign_streak', '>=', 3]); out.gt = M(['', 'kr_inst_streak', '>', 2]); out.five = M(['', 'kr_foreign_5d', '>=', 1]); out.earn = M(['', 'earn_beat_streak', '>=', 2], { earn_beat_streak_min: '4' });
      out.hi = M(['', 'short_pct', '<=', 10]); out.lo = M(['', 'short_pct', '>=', 20]); out.news = M(['', 'theme_buzz_24h', '>=', 10]); out.less = M(['', 'theme_buzz_24h', '<=', 10]);
      out.us = M(['', 'kr_foreign_streak', '>=', 3], { m_US: true, m_KR: false }); out.etf = M(['', 'kr_foreign_streak', '>=', 3], { m_KR_ETF: true });
      out.or = L.legacyMoves(F({ ...K, buy_rules: R(['', 'earn_beat_streak', '>=', 2], ['OR', 'rsi14', '<=', 30]) }))[0].why; out.html = L.legacyHtml(F({ ...K, buy_rules: R(['', 'short_pct', '<=', 10]) }));""")
    assert [z[k][0] for k in ("f", "gt", "five", "earn", "hi", "lo", "news", "less", "us", "etf")] == [
        {"kr_foreign_streak_min": "3"}, {"kr_inst_streak_min": "3"}, {"kr_foreign_5d_only": True}, {"earn_beat_streak_min": "4"}, {"short_pct_max": "10"}, {"short_pct_min": "20"}, {"theme_buzz_min": "10"}, None, None, None]
    assert "또는" in z["or"] and "확인 전" in z["html"] and "data-move" in z["html"] and "한국 ETF" in z["etf"][1]


def test_page_funnel_text_and_ai():
    h = read("templates", "_lab_arena.html")
    a, b = h.index('id="laPane_pool"'), h.index('id="laPane_buy"')
    assert all(f'name="{k}"' in h[a:b] and f'data-for="{k}"' in h[a:b] for k in NEW) and "어닝 서프라이즈 · 공매도 · 테마 뉴스는 1단계" in h[b:]
    z = node(RULE + """const p = { matched: 3, missing: 5, rows: [], funnel: { total: 90, after_daily: 8, after_flow: 3, missing: 1, unknown: 4, watch: 0 } }; out.c = L.coverText(F({ theme_buzz_min: '5' }), p);""")
    assert "빠진 종목 1개" in z["c"] and "확인 전 4개" in z["c"]
    assert all(k in AI.LABEL and k in AI.SYSTEM for k in NEW)
    go = lambda markets, **u: AI.build({"base": "new", "summary_1line": "x", "warnings": [], "config": {"markets": markets, "universe": {**TOP, **u}, "exit": {"stop_loss_pct": 5}}})
    z = go(["KR"], kr_foreign_streak_min=3, short_pct_min=9, short_pct_max=2, theme_buzz_min=900, earn_beat_streak_min=2.4)
    u = z["config"]["universe"]
    assert (u["kr_foreign_streak_min"], u["short_pct_min"], u["short_pct_max"], u["theme_buzz_min"]) == (3, 2, 9, 100) and isinstance(u["earn_beat_streak_min"], int)
    z = go(["US"], kr_foreign_streak_min=3)
    assert z["config"]["universe"].get("kr_foreign_streak_min") is None and any("한국 주식" in w for w in z["warnings"])
