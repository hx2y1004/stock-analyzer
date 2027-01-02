"""커스텀 봇 창 PR 2 (Step 9) — 전일 확정 지표 사전 필터(ai_cache lab_prefilter) · 1단계로 옮기는 지표 5개. 네트워크 없음."""
import json
import os
import sys
from datetime import date, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pytest

import test_lab_custom_pr_a as PA
import test_lab_night_dip as ND
import test_lab_phase2_pr2b as P
from services import lab_ai_draft as AI, lab_config as LC, lab_rules_eval as LE, night_movers as NM
from test_lab_custom_v2 import bad, stock, v2
from test_lab_modal_step4 import RULE
from test_lab_night_dip import JOBS, LIVE, STORE, Cache, night
from test_lab_phase2_pr2b import dip, mover
from test_lab_runner_stage4 import CLOCK, EX, KR1, M, MH, P2, PX, RUN, U, bot, db, et, kst, orders, px, tick, web
from test_lab_ui_stage5 import node, read

fresh, _env, _fill, _more, _pr2b, _night = P.fresh, P._env, P._fill, P._more, P._pr2b, ND._night
SEEN, DEAD = [], set()
TOP = {"source": "top_turnover"}


def bars(t):
    """140봉. U 로 시작하면 마지막 이틀에 골든크로스, 아니면 계속 내림. 오늘 봉까지 함께 줌"""
    SEEN.append(t)
    if t in DEAD:
        return []
    k, L, d = 700 if t.endswith(".KS") else 1, [], date(2026, 12, 16)
    while len(L) < 142:
        if MH.is_trading_day("KR" if k > 1 else "US", d):
            L.append(d)
        d -= timedelta(days=1)
    L.reverse()
    out = []
    for i, d in enumerate(L):
        c = (100 - i * .05 + (12 if i >= 137 and t.startswith(("U", "0")) else 0)) * k
        out.append((d, c - .5 * k, c + 1 * k, c - 1 * k, c, 1e6))
    return out


@pytest.fixture(autouse=True)
def _pre(_night, monkeypatch):
    SEEN.clear(), DEAD.clear()
    RUN.D.update(ai_cache=Cache, daily=bars)
    monkeypatch.setattr(RUN, "_PRE", {}), monkeypatch.setattr(RUN, "_BUILD", {})
    yield
    RUN.D.pop("ai_cache", None)


def line(day, m="US", full=True, **rows):
    """저장된 전일 지표 한 줄"""
    STORE[f"lab_prefilter:{m}:{day}"] = {"at": 0, "full": full, "rows": {t.replace("_", "."): {"date": day, **v} for t, v in rows.items()}}
    RUN._PRE.clear()


def found(need=None, markets=("US",), **u):
    z = LC.normalize_config(v2(markets, universe={**TOP, **u}))
    return [r["ticker"] for w in LC.views(z) for r in RUN.discover(w, CLOCK["t"], need)[0]]


# ── 1. 설정 ─────────────────────────────────────────────────────────────
NEW = {"ma120_rising_only": True, "golden_cross_only": True, "macd_hist_min": 0, "strong_bull_min": 70, "stoch_k_min": 10, "stoch_k_max": 30, "atr_pct_min": 1, "atr_pct_max": 5}


def test_config_bounds_and_combinations(web):
    z = LC.normalize_config(v2(universe={**TOP, **NEW}))
    assert {k: z["universe"][k] for k in NEW} == NEW and LC.normalize_config(z) == z
    assert not set(NEW) & set(LC.normalize_config(v2(universe=TOP))["universe"])                            # 꺼진 칸은 저장하지 않음
    for k, lo, hi in (("macd_hist_min", -100, 100), ("strong_bull_min", 0, 100), ("stoch_k_min", 0, 100), ("stoch_k_max", 0, 100), ("atr_pct_min", 0, 100), ("atr_pct_max", 0, 100)):
        for x in (lo, hi):
            LC.normalize_config(v2(universe={**TOP, k: x}))
        for x in (lo - .1, hi + .1, "1", True):
            bad(v2(universe={**TOP, k: x}), k)
    for k in ("ma120_rising_only", "golden_cross_only"):
        bad(v2(universe={**TOP, k: 1}), k)
    for k in ("stoch_k", "atr_pct"):
        LC.normalize_config(v2(universe={**TOP, f"{k}_min": 5, f"{k}_max": 5}))
        bad(v2(universe={**TOP, f"{k}_min": 6, f"{k}_max": 5}), "max")
    LC.normalize_config(v2(("US", "KR", "KR_ETF"), universe={**TOP, **NEW}))
    assert LC.normalize_config(night(universe__golden_cross_only=True))["universe"]["golden_cross_only"]       # 주간거래 봇도 씀
    bad(night(universe__golden_cross_only=True, sessions={"US": ["regular", "overnight"]}), "주간거래")
    bad(night(universe__golden_cross_only=True, universe__source="top_turnover"))
    LC.normalize_config(dip(universe__atr_pct_max=20))


def test_raw_numbers_and_tests():
    ind = LE.indicators(bars("UP")[:-1])
    p = LE.prefilter(ind)
    assert p["golden_cross"] is True and p["ma120_rising"] is False and p["date"] == "2026-12-15"
    assert (p["macd_hist"], p["strong_bull"], p["stoch_k"]) == (ind["macd_hist"], ind["strong_bull"], ind["stoch_k"]) and p["atr_pct"] == ind["atr20"] / ind["close"] * 100
    assert json.loads(json.dumps(p)) == p and LE.prefilter({"date": None})["golden_cross"] is None and LE.prefilter({})["ma120_rising"] is None
    ok = lambda u, v: [f(v) for _, f in LE.pre_tests(u)][0]
    assert not ok({"macd_hist_min": 0}, 0) and ok({"macd_hist_min": 0}, .001) and ok({"stoch_k_max": 30}, 30) and ok({"strong_bull_min": 70}, 70) and not ok({"atr_pct_max": 5}, 5.1)
    assert LE.pre_tests(LC.UNI_NEW) == []


# ── 2. 만들기 · 읽기 ────────────────────────────────────────────────────
def test_build_reads_toss_once_a_day_and_keeps_yesterday(monkeypatch):
    stock("UP", turnover=9e8), stock("DOWN", turnover=8e8), stock("091160.KS", "KR_ETF"), stock(KR1, "KR")
    a = bot(v2(universe={**TOP, "golden_cross_only": True}))
    px("UP", 99), px("DOWN", 99)
    assert found() == ["UP", "DOWN"] and found(golden_cross_only=True) == [] and SEEN == []                   # 아직 없음 = 자료 없음, 후보 고르기는 밖에 묻지 않음
    tick()
    assert RUN.snapshot(a.id)["notice"] == RUN.PRE_WAIT and orders() == []                                    # 첫 기동: 매수 보류
    day = "2026-12-14"
    assert STORE[f"lab_prefilter:US:{day}"]["full"] and set(STORE[f"lab_prefilter:US:{day}"]["rows"]) == {"UP", "DOWN"}
    assert set(STORE["lab_prefilter:KR:2026-12-14"]["rows"] if "lab_prefilter:KR:2026-12-14" in STORE else STORE["lab_prefilter:KR:2026-12-15"]["rows"]) == {KR1, "091160.KS"}
    assert STORE[f"lab_prefilter:US:{day}"]["rows"]["UP"]["date"] == day                                      # 오늘 봉은 쓰지 않음
    tick()
    assert RUN.snapshot(a.id)["notice"] is None and [z["ticker"] for z in RUN.snapshot(a.id)["items"]] == ["UP"]
    n = len(SEEN)
    tick(n=3)
    assert len(SEEN) <= n + 1                                                                                  # 다시 받지 않음 (감시 종목 하나만)
    CLOCK["t"] = et(16, 29)
    assert RUN._pre("US", CLOCK["t"])["day"] == date(2026, 12, 14)
    CLOCK["t"] = et(16, 31)                                                                                    # 새 거래일: 만드는 동안 어제 것
    p = RUN._pre("US", CLOCK["t"])
    assert p["ready"] and p["day"] == date(2026, 12, 14) and found(golden_cross_only=True) == ["UP"]
    tick()
    p = RUN._pre("US", CLOCK["t"])
    assert p["ready"] and p["day"] == date(2026, 12, 15) and p["rows"]["UP"]["date"] == "2026-12-15"


def test_time_limit_and_yield(monkeypatch):
    for i in range(90):
        stock(f"U{chr(65 + i // 26)}{chr(65 + i % 26)}", turnover=9e8 - i, snap=False)
    now, clock = CLOCK["t"], [0.]
    monkeypatch.setattr(RUN.time, "monotonic", lambda: clock[0])
    slow = lambda t: (clock.__setitem__(0, clock[0] + .1), bars(t))[1]
    RUN.D["daily"] = slow
    with RUN.R._LOCK:
        RUN._prefill([], now, 4)
    assert SEEN == []                                                                                          # 규칙 봇이 받는 중이면 양보
    RUN._prefill([], now, 4)
    assert 39 <= len(SEEN) <= 42 and not STORE                                                                 # 한 번에 4초까지만, 다 끝나기 전에는 저장하지 않음
    RUN._prefill([], now, 4), RUN._prefill([], now, 4)
    assert len(STORE["lab_prefilter:US:2026-12-14"]["rows"]) == 90 and len(set(SEEN)) == len(SEEN) == 90 and not RUN._DAY      # 감시하지 않는 종목의 일봉은 남기지 않음


def test_outage_is_not_saved_and_is_retried():
    L = ["UA", "UB", "UC", "UD"]
    for t in L:
        stock(t)
    DEAD.update(L[:3])
    now = CLOCK["t"]
    RUN._prefill([], now, 4)
    assert not STORE
    DEAD.clear(), DEAD.add("UA")
    RUN._prefill([], now + 300, 4)
    assert not STORE                                                                                           # 10분 쉬고 다시
    RUN._prefill([], now + 601, 4)
    assert set(STORE["lab_prefilter:US:2026-12-14"]["rows"]) == {"UB", "UC", "UD"}
    DEAD.clear()
    RUN._prefill([], now + 1300, 4)
    assert set(STORE["lab_prefilter:US:2026-12-14"]["rows"]) == set(L)


def test_missing_rows_pins_manual_and_thresholds():
    for i, t in enumerate(("AAA", "BBB", "CCC", "DDD")):
        stock(t, turnover=9e8 - i)
    r = lambda **k: {"golden_cross": False, "ma120_rising": True, "macd_hist": .5, "strong_bull": 80, "stoch_k": 20, "atr_pct": 3, **k}
    line("2026-12-14", AAA=r(), BBB=r(golden_cross=True, macd_hist=-.5, stoch_k=50), CCC=r(ma120_rising=None, atr_pct=7))
    assert found(golden_cross_only=True) == ["BBB"] and found(ma120_rising_only=True) == ["AAA", "BBB"] and found(ma120_rising_only=True, row_missing="pass") == ["AAA", "BBB", "CCC", "DDD"]
    assert found(macd_hist_min=0) == ["AAA", "CCC"] and found(macd_hist_min=-1) == ["AAA", "BBB", "CCC"] and found(stoch_k_max=30, atr_pct_max=5) == ["AAA"] and found(strong_bull_min=81) == []
    assert found(golden_cross_only=True, pins=["DDD"]) == ["DDD", "BBB"] and found(source="manual", manual_tickers=["AAA"], golden_cross_only=True) == ["AAA"]
    need = []
    found(need, golden_cross_only=True)
    assert need == ["DDD"] and SEEN == []
    w = LC.views(LC.normalize_config(v2(universe={**TOP, "golden_cross_only": True})))[0]
    assert RUN.discover(w, CLOCK["t"])[1] == 1 and RUN.pre_cover(w, CLOCK["t"]) == {"ready": True, "day": "2026-12-14", "have": 3, "total": 4}


def test_golden_cross_frees_the_fifteen_slots():
    """골든크로스가 아닌 종목은 15칸을 차지하지 않고 다음 종목이 들어옴 → 매수까지"""
    for i in range(20):
        stock(f"D{chr(65 + i)}", turnover=9e8 - i)
    for i in range(18):
        stock(f"U{chr(65 + i)}", turnover=1e8 - i)
    old = bot(v2(universe={**TOP}, buy={"anchor": "pullback_from_high", "pullback_atr": .1, "rules": [{"op": "FIRST", "ind": "golden_cross", "cmp": ">=", "val": 1}]}), "옛 방식")
    new = bot(v2(universe={**TOP, "golden_cross_only": True}, buy={"anchor": "pullback_from_high", "pullback_atr": .1}), "1단계")
    for t in [f"{k}{chr(65 + i)}" for k in "DU" for i in range(20)]:
        PX[t] = 104.
    for t in ("UA", "UB"):
        px(t, 104.)
    tick(n=4)
    names = lambda a: [z["ticker"] for z in RUN.snapshot(a.id)["items"]]
    assert names(new) == sorted(names(new)) and len(names(new)) == 15 and all(t.startswith("U") for t in names(new))
    assert len(names(old)) == 15 and all(t.startswith("D") for t in names(old))                               # 옛 조건식은 예전 경로 그대로
    assert {o.ticker for o in orders(agent_id=new.id)} >= {"UA"} and orders(agent_id=old.id) == []


def test_movers_are_added_by_the_runner_not_by_discover():
    CLOCK["t"] = et(16, 2)
    line("2026-12-14", ZZZ={"golden_cross": True})
    mover("UAA"), mover("DAA")
    a = bot(dip(universe__golden_cross_only=True))
    PX.update(UAA=99., DAA=99.)
    w = LC.views(LC.normalize_config(dip(universe__golden_cross_only=True)))[0]
    assert RUN.discover(w, CLOCK["t"])[0] == [] and SEEN == []
    tick()
    z = STORE["lab_prefilter:US:2026-12-14"]
    assert z["full"] and {"UAA", "DAA", "ZZZ"} <= set(z["rows"]) and z["rows"]["UAA"]["date"] == "2026-12-14"      # 마감 30분 전이라 기준일은 전 거래일
    tick()
    assert [q["ticker"] for q in RUN.snapshot(a.id)["items"]] == ["UAA"]


def test_evening_step_before_1950(monkeypatch):
    day = date(2026, 12, 15)
    monkeypatch.setitem(NM.D, "pre", RUN.warm_pre)
    due = lambda at: NM._due(at)
    assert due(et(19, 39, s=59)) is None and due(et(19, 40)) == ("pre", day) and due(et(19, 49, s=59)) == ("pre", day) and due(et(19, 50)) is None and due(et(19, 45, d=24)) is None
    CLOCK["t"] = et(19, 42)
    db.session.add(M.MarketMoversDaily(trade_date="2026-12-15", market="US", session="after", ticker="UAA", name="UAA Inc", cap_bucket="micro", is_common=True, prev_close=10., close_price=14., change_pct=40., turnover_usd=5e5, volume=1))
    db.session.commit()
    LIVE["UAA"] = (14., et(19, 41))
    assert NM.pre(day, CLOCK["t"]) == 0 and SEEN == []                                                         # 쓰는 봇이 없으면 하지 않음
    bot(night(universe__golden_cross_only=True))
    line("2026-12-15", ZZZ={})
    JOBS.clear()
    NM.tick(CLOCK["t"])
    f, args = JOBS.pop()
    f(*args)
    assert STORE["lab_prefilter:US:2026-12-15"]["rows"]["UAA"]["date"] == "2026-12-15" and due(et(19, 45)) is None and SEEN == ["UAA"]
    ND.picks(UAA=14.)
    w = LC.views(LC.normalize_config(night(universe__golden_cross_only=True)))[0]
    assert [r["ticker"] for r in RUN.discover(w, et(20))[0]] == ["UAA"]


def test_preview_reads_only_the_cache(web):
    stock("AAA"), stock("BBB")
    ask = lambda **u: web.post(f"{U}/preview", json={"strategy_config": v2(universe={**TOP, **u})}).get_json()
    assert ask()["prefilter"] is None
    z = ask(golden_cross_only=True)
    assert z["rows"] == [] and z["missing"] == 2 and z["prefilter"] == {"ready": False, "day": "2026-12-11", "have": 0, "total": 2}
    line("2026-12-14", AAA={"golden_cross": True})
    z = ask(golden_cross_only=True)
    assert [r["ticker"] for r in z["rows"]] == ["AAA"] and z["prefilter"] == {"ready": True, "day": "2026-12-14", "have": 1, "total": 2} and SEEN == []


def test_new_filter_starts_a_new_round_but_an_untouched_save_does_not(web):
    rules = [{"op": "FIRST", "ind": "golden_cross", "cmp": ">=", "val": 1}, {"op": "AND", "ind": "ma_align", "cmp": ">=", "val": 1}]
    z = LC.normalize_config(v2(universe=TOP, buy__rules=rules))
    assert z["buy"]["rules"] == rules and LC.core(LC.normalize_config(LC.full(z))) == LC.core(z)
    assert LC.core(LC.normalize_config({**z, "universe": {**z["universe"], "golden_cross_only": True}})) != LC.core(z)


# ── 3. 화면 · AI ────────────────────────────────────────────────────────
def test_old_bots_open_edit_and_save_without_loss():
    z = LC.normalize_config(v2(universe=TOP, buy__rules=[{"op": "FIRST", "ind": "golden_cross", "cmp": ">=", "val": 1}, {"op": "AND", "ind": "ma_align", "cmp": ">=", "val": 1}, {"op": "OR", "ind": "stoch_k", "cmp": "<=", "val": 30}]))
    js = node(f"""const c = {json.dumps(z)}; out.same = L.toConfig(L.toForm(c), c).config; const f = L.toForm(c); f.max_positions = '7'; out.edit = L.toConfig(f, c).config;
      out.row = L.ruleRow('buy', c.buy.rules[0], 0);""")
    assert js["same"] == z and js["edit"] == {**z, "buy": {**z["buy"], "max_positions": 7}} and 'value="golden_cross" selected' in js["row"].replace("  ", " ")
    full = LC.normalize_config(v2(universe={**TOP, **NEW}))
    js = node(f"const c = {json.dumps(full)}; out.z = L.toConfig(L.toForm(c), c).config; out.sum = L.stepSums(L.toForm(c)).pool; out.n = L.proDiff(L.toForm(c));")
    assert js["z"] == full and "필터 8" in js["sum"] and set(NEW) <= set(js["n"])


def test_move_the_five_daily_rules():
    z = node(RULE + """
      const M = (o) => L.legacyMoves(F(o)).map((x) => [x.ind, x.set || null, x.to || x.why]);
      out.gc = M({ buy_rules: R(['', 'golden_cross', '>=', 1]) }); out.macd = M({ buy_rules: R(['', 'macd_gc', '>', 0]) }); out.bull = M({ buy_rules: R(['', 'strong_bull', '>=', 70]) });
      out.lo = M({ buy_rules: R(['', 'stoch_k', '>=', 20]) }); out.hi = M({ stoch_k_max: '25', buy_rules: R(['', 'stoch_k', '<=', 30]) }); out.atr = M({ buy_rules: R(['', 'atr_pct', '<=', 5]) });
      out.out = M({ buy_rules: R(['', 'atr_pct', '<=', 500]) }); out.rsi = M({ buy_rules: R(['', 'rsi14', '<=', 30]) });
      out.html = L.legacyHtml(F({ buy_rules: R(['', 'atr_pct', '<=', 5]) })); out.swap = L.toConfig(F({ stop_loss_pct: '5', stoch_k_min: '40', stoch_k_max: '30' }), L.BASE2).field;
      out.cover = L.coverText(F({ golden_cross_only: true }), { matched: 3, missing: 1, funnel: { missing: 1, unknown: 0 }, prefilter: { ready: false, day: '2026-12-14', have: 2, total: 9 } });
      out.manual = L.usage(F({ source: 'manual' })).show.golden_cross_only;""")
    assert z["gc"] == [["golden_cross", {"golden_cross_only": True}, "최근 5일 골든크로스"]] and z["macd"][0][1] == {"macd_hist_min": "0"} and z["bull"][0][1] == {"strong_bull_min": "70"}
    assert z["lo"][0][1] == {"stoch_k_min": "20"} and z["hi"][0][1] == {"stoch_k_max": "25"} and z["atr"][0][1:] == [{"atr_pct_max": "5"}, "하루 평균 변동폭 % 상한 5"]
    assert z["out"][0][1] is None and z["rsi"] == [] and "전일 종가" in z["html"] and z["swap"] == "stoch_k_min" and z["manual"] is False
    assert "전일 지표 준비 중" in z["cover"] and "2/9종목" in z["cover"] and "12월 14일" in z["cover"]


def test_page_and_ai():
    h = read("templates", "_lab_arena.html")
    a, b = h.index('id="laPane_pool"'), h.index('id="laPane_buy"')
    assert all(f'name="{k}"' in h[a:b] for k in NEW) and "1단계가 전일 종가 기준(2단계는 현재가 기준)" in h and 'name="ma120_rising"' in h[b:]
    assert all(k in AI.LABEL and k in AI.SYSTEM for k in NEW)
    z = AI.build({"base": "new", "summary_1line": "x", "warnings": [], "config": {"universe": {**TOP, "golden_cross_only": "true", "stoch_k_min": 60, "stoch_k_max": 20, "atr_pct_max": 900}, "exit": {"stop_loss_pct": 5}}})
    u = z["config"]["universe"]
    assert (u["golden_cross_only"], u["stoch_k_min"], u["stoch_k_max"], u["atr_pct_max"]) == (True, 20, 60, 100) and any("하루 변동폭 상한" in w for w in z["warnings"])
    app = read("app.py")
    assert '"pre": lab_runner.warm_pre' in app and '"Lead": ScreenerSignal, "ai_cache": ai_cache' in app
