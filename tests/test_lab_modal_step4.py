"""커스텀 봇 창 4단계 구조 (sa-v307 위): 단계 · 고급 접힘 · 1단계로 옮기기 · 겹침 안내 · 계산기. 네트워크 없음."""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_lab_ui_stage5 import node, read

LEGACY = {"ma_align", "ts_stage2_sqz", "trend_score", "ts_rs_pct", "high52_near", "golden_cross", "macd_gc", "strong_bull", "stoch_k", "atr_pct", "kr_foreign_streak", "kr_inst_streak", "kr_foreign_5d", "earn_beat_streak", "short_pct", "theme_buzz_24h"}
RULE = "const R = (...L) => JSON.stringify(L.map(([op, ind, cmp, v], i) => ({ op: i ? op : 'FIRST', ind, cmp, val: v }))), F = (o) => ({ ...L.toForm(L.BASE2), source: 'top_turnover', ...o });"


def panes():
    html = read("templates", "_lab_arena.html")
    at = [html.index(f'id="laPane_{k}"') for k in ("pool", "buy", "sell", "guard")] + [html.index('id="laScrim"')]
    assert at == sorted(at)
    return html, {k: html[a:b] for k, a, b in zip(("pool", "buy", "sell", "guard"), at, at[1:])}


def test_four_steps_and_folds():
    html, P = panes()
    assert re.findall(r'data-ft="(\w+)"', html) == ["pool", "buy", "sell", "guard"]
    for k, t in P.items():
        assert t.count('<details class="la-adv') == 1 and "<details open" not in t and t.count("</details>") == 1, k
    front = {k: set(re.findall(r'name="(\w+)"', t[:t.index("<details")])) for k, t in P.items()}
    assert {"anchor", "max_positions", "max_single_weight_pct", "sizing_mode", "risk_pct"} <= front["buy"]      # 늘 보이는 칸
    assert {"stop_mode", "stop_loss_pct", "tp_mode", "take_profit_pct"} <= front["sell"]
    assert {"name", "initial_krw", "m_US", "m_KR", "source"} <= front["pool"] and "dry_run" in front["guard"]
    assert {"trend_score_min", "ma_aligned_only"} <= set(re.findall(r'name="(\w+)"', P["pool"])) and "buy_rules" in P["buy"] and "sell_rules" in P["sell"]
    assert not re.search(r'name="max_single_weight_pct"', P["buy"][P["buy"].index("<details"):]) and "la-pro" not in html.replace("la-proN", "")


def test_css_sizes_and_colors():
    css = read("static", "css", "lab_arena.css")
    assert "1023.9px" in css and "819.9px" in css and "640px" in css
    small = css[css.rindex("min-height: 44px") - 400:]
    assert "min-height: 44px" in small and "font-size: 16px" in css


def test_legacy_is_only_the_duplicates():
    z = node(RULE + """
      out.keys = Object.keys(L.LEGACY);
      out.fresh = L.ruleRow('buy', { op: 'FIRST', ind: 'rsi14', cmp: '<=', val: 30 }, 0);
      out.old = L.ruleRow('buy', { op: 'FIRST', ind: 'trend_score', cmp: '>=', val: 60 }, 0);
      out.sums = L.stepSums(F({ buy_rules: R(['', 'trend_score', '>=', 60]) })).buy;""")
    assert set(z["keys"]) == LEGACY
    pick = lambda h: set(re.findall(r'<option value="(\w+)"', h))
    assert not LEGACY & pick(z["fresh"]) and "전일 종가 기준" in z["fresh"]                                      # 새 줄에는 없음
    assert LEGACY & pick(z["old"]) == {"trend_score"} and re.search(r'value="trend_score"[^>]*selected', z["old"])   # 이미 쓰는 줄은 그대로
    assert "조건식 1" in z["sums"]


def test_legacy_rules_survive_an_untouched_save():
    z = node(RULE + """
      const b = { ...L.BASE2, universe: { ...L.BASE2.universe, source: 'top_turnover' }, exit: { ...L.BASE2.exit, stop_loss_pct: 8 },
        buy: { ...L.BASE2.buy, rules: JSON.parse(R(['', 'trend_score', '>=', 60], ['OR', 'high52_near', '<=', 5])) } };
      const a = L.toConfig(L.toForm(b), b); out.err = a.error || ''; out.same = JSON.stringify(a.config.buy.rules) === JSON.stringify(b.buy.rules);
      out.min = a.config.universe.trend_score_min ?? null;""")
    assert z == {"err": "", "same": True, "min": None}


def test_move_to_step_one():
    z = node(RULE + """
      const M = (o) => L.legacyMoves(F(o)).map((x) => [x.ind, x.set || null, x.set ? JSON.parse(x.rules).map((r) => [r.op, r.ind]) : x.why]);
      out.one = M({ buy_rules: R(['', 'trend_score', '>=', 60], ['AND', 'rsi14', '<=', 40]) });
      out.merge = M({ trend_score_min: '70', buy_rules: R(['', 'trend_score', '>=', 60]) });
      out.near = M({ high52_gap_max_pct: '9', buy_rules: R(['', 'high52_near', '<=', 5]) });
      out.sqz = M({ buy_rules: R(['', 'ts_stage2_sqz', '>=', 1]) });
      out.all = M({ buy_rules: R(['', 'trend_score', '>=', 60], ['AND', 'rsi14', '<=', 40], ['OR', 'trend_score', '>=', 60], ['AND', 'vol_ratio', '>=', 2]) });
      out.half = M({ buy_rules: R(['', 'trend_score', '>=', 60], ['OR', 'rsi14', '<=', 40]) });
      out.alone = M({ buy_rules: R(['', 'trend_score', '>=', 60], ['OR', 'trend_score', '>=', 60], ['AND', 'rsi14', '<=', 40]) });
      out.dir = M({ buy_rules: R(['', 'trend_score', '<=', 60]) });
      out.manual = M({ source: 'manual', buy_rules: R(['', 'trend_score', '>=', 60]) });
      out.html = L.legacyHtml(F({ pins: 'AAPL', buy_rules: R(['', 'trend_score', '>=', 60]) }));""")
    assert z["one"] == [["trend_score", {"trend_score_min": "60"}, [["FIRST", "rsi14"]]]]
    assert z["merge"][0][1] == {"trend_score_min": "70"} and z["near"][0][1] == {"high52_gap_max_pct": "5"}      # 더 좁은 쪽
    assert z["sqz"][0][1] == {"stage2_only": True, "bb_squeeze_only": True}
    assert z["all"][0][2] == [["FIRST", "rsi14"], ["OR", "vol_ratio"]]
    for k in ("half", "alone", "dir", "manual"):                                                             # 결과가 달라지는 것은 옮기지 않음
        assert z[k][0][1] is None and re.search("없습니다|있어야", z[k][0][2]), k
    assert 'data-move="trend_score"' in z["html"] and "핀" in z["html"]


def test_overlap_notes_and_calculators():
    z = node(RULE + """
      const D = (o) => JSON.stringify(L.dupes(F(o)));
      out.none = D({}); out.rsi = D({ rsi_max: '60', buy_rules: R(['', 'rsi14', '<=', 40]) }); out.vol = D({ live_vol_ratio_min: '2', buy_rules: R(['', 'vol_ratio', '>=', 2]) });
      out.bounce = D({ anchor: 'rsi_bounce', rsi_min: '30', buy_rules: R(['', 'rsi14', '<=', 40]) });
      const S = (o) => L.sizeText(F({ sizing_mode: 'atr_risk', risk_pct: '1', max_single_weight_pct: '50', stop_loss_pct: '5', ...o }));
      out.size = S({}); out.cap = S({ max_single_weight_pct: '10' }); out.atr = S({ stop_mode: 'atr', stop_atr_mult: '2' }); out.eq = L.sizeText(F({}));
      out.rr = L.rrHtml(F({ stop_loss_pct: '5', take_profit_pct: '12' })); out.rr0 = L.rrHtml(F({ stop_loss_pct: '5' }));""")
    assert z["none"] == "[]" and "RSI" in z["rsi"] and "거래량" in z["vol"] and z["bounce"] == "[]"
    assert "약 20%" in z["size"] and "약 10%" in z["cap"] and "상한까지만" in z["cap"] and "약 16.7%" in z["atr"] and z["eq"] == ""
    assert "1 : 2.4" in z["rr"] and z["rr0"] == ""


def test_fields_follow_the_market():
    z = node(RULE + """
      const S = (o) => L.usage(F(o)).show, us = S({ m_US: true, m_KR: false }), kr = S({ m_US: false, m_KR: true });
      out.us = ['ses_US', 'ses_KR', 'turn_US', 'turn_KR', 'reg_turnover_usd_min', 'upper_limit_guard_pct'].map((k) => us[k]);
      out.kr = ['ses_US', 'ses_KR', 'turn_US', 'turn_KR', 'reg_turnover_usd_min', 'upper_limit_guard_pct'].map((k) => kr[k]);
      out.tp = [S({ tp_mode: 'single' }).tp_atr_mult, S({ tp_mode: 'atr_mult' }).tp_atr_mult];
      out.cover = [L.coverText(F({}), { matched: 9, missing: 0, funnel: { missing: 0, unknown: 0 } }), L.coverText(F({ trend_score_min: '60' }), { matched: 9, missing: 3, funnel: { missing: 3, unknown: 0 } })];""")
    assert z["us"] == [True, False, True, False, True, False] and z["kr"] == [False, True, False, True, False, True]
    assert z["tp"] == [False, True] and z["cover"][0] == "" and "9개" in z["cover"][1] and "3개" in z["cover"][1]
