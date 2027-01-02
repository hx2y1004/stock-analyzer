"""커스텀 봇 — 미국 장외 급락 줍기의 프리마켓 · 분할 매수 뒤 익절 재발행, 한국 개장 급락 줍기(60분 컷). 네트워크 없음(앞 단계 시험의 가짜 시세 재사용)."""
import json
import os
import re
import sys
from datetime import date
from decimal import Decimal as Dec

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pytest

import test_lab_ai_draft_pr3 as A3
import test_lab_phase2_pr2b as P
import test_lab_ui_stage5 as S5
from services import lab_config as LC
from test_lab_phase2_pr2b import CLOCK, EX, KR1, M, P2, RUN, TR, bad, bot, db, dip, et, give, go, item, kst, mover, orders, pos, set_px, states, tr, v2

fresh, _env, _fill, _more, _pr2b = P.fresh, P._env, P._fill, P._more, P._pr2b
KRS = [KR1, "000660.KS", "035720.KS", "051910.KS", "035420.KS", "068270.KS", "207940.KS"]


def both(**kw):
    """애프터장 + 다음 날 프리마켓"""
    return dip(**{"sessions": {"US": ["after", "pre"]}, "buy__entry_window_ny": None, **kw})


def us(t, px=95., vol=10 ** 6):
    set_px(t, px)
    P2.BARS[t] = (20, 50_000)


def buys(t=None):
    return [o for o in orders(side="BUY") if t in (None, o.ticker)]


def fill(t, px=94.):
    """장이 바뀐 뒤 90초를 넘기고 그 종목의 체결을 하나 보여 줌"""
    go(n=5)
    tr(px, 10 ** 6, t=t)
    go()


# ── 1. 프리마켓 ─────────────────────────────────────────────────────────
def test_after_then_premarket_then_next_after():
    """애프터장 2건 → 이어지는 프리마켓 1건(하루 3종목) → 다음 애프터장. 주문 이름이 겹치지 않고 하루 한도도 기록의 날로 셈"""
    a = bot(both(buy__max_new_per_day_by_market={"US": 3}))
    for t in ("AAA", "BBB", "CCC", "DDD"):
        mover(t)
        us(t, 120.)
    CLOCK["t"] = et(16, 1)
    us("AAA"), us("BBB")
    fill("AAA"), fill("BBB")
    assert {o.ticker for o in buys() if o.fill_qty} == {"AAA", "BBB"} and RUN._new_today(a, CLOCK["t"], RUN._base_day(RUN._bots()[0][1], CLOCK["t"])) == {"AAA", "BBB"}
    p = pos(a, "BBB")                                                      # 애프터장에 판 종목은 프리마켓에서 다시 사지 않음
    go(n=2)
    tr(200., 10 ** 7, t="BBB")
    go(n=2)
    assert pos(a, "BBB") is None and p is not None
    CLOCK["t"] = et(4, 1, d=16)
    TR.clear()
    us("BBB"), us("CCC"), us("DDD")
    assert RUN.close_today("CCC", CLOCK["t"]) == 100 and RUN._time_gate(RUN._bots()[0][1]["views"][0], CLOCK["t"]) is None
    go(n=2)
    pre = [o for o in buys() if o.created_at >= EX._utc_naive(et(4, d=16))]
    assert [o.ticker for o in pre] == ["CCC"] and ":2026-12-15:" in pre[0].idempotency_key                      # 2 + 1 = 오늘 한도 3
    fill("CCC")
    assert pos(a, "CCC").qty > 0
    CLOCK["t"] = et(10, d=16)
    go(n=2)
    assert RUN.close_today("CCC", CLOCK["t"]) is None and "매수 시간 아님" == RUN._time_gate(RUN._bots()[0][1]["views"][0], CLOCK["t"])
    CLOCK["t"] = et(16, 1, d=16)
    for t in ("BBB", "CCC", "EEE"):
        mover(t, day="2026-12-16")
    us("EEE"), us("CCC"), us("BBB")
    TR.clear()
    go(n=2)
    new = [o for o in buys() if o.created_at >= EX._utc_naive(et(16, d=16))]
    keys = [o.idempotency_key for o in orders()]
    assert {o.ticker for o in new} == {"EEE", "BBB"} and all(":2026-12-16:" in o.idempotency_key for o in new) and len(keys) == len(set(keys))


@pytest.mark.parametrize("now,day,ok", [(et(16, 5), "2026-12-15", True), (et(4, 30, d=16), "2026-12-15", True), (et(4, 30, d=16), "2026-12-14", False), (et(16, 5, d=16), "2026-12-15", False), (et(4, 30, d=21), "2026-12-18", True)])
def test_which_record_is_usable(now, day, ok):
    """프리마켓은 바로 앞 거래일 기록만(주말을 건너뜀), 애프터장은 오늘 기록만"""
    CLOCK["t"] = now
    mover("AAA", day=day)
    bot(both())
    b = RUN._bots()[0][1]["views"][0]
    assert RUN._movers_day_ok(day, now) is ok and (RUN.close_today("AAA", now) is not None) is ok and (RUN.candidates(b, now) == ["AAA"]) is ok


def test_half_day_record_is_skipped_in_the_next_premarket():
    CLOCK["t"] = et(4, 30, d=28)                                           # 12-24(조기 폐장)의 기록 → 12-28(월) 프리마켓
    mover("AAA", day="2026-12-24")
    bot(both())
    v = RUN._bots()[0][1]["views"][0]
    assert RUN._time_gate(v, CLOCK["t"]) == "조기 폐장일" and RUN.candidates(v, CLOCK["t"]) == []


def test_base_day_is_read_once_per_round(monkeypatch):
    """한 차례 도중에 새 마감 기록이 들어와도 주문 이름의 날이 바뀌지 않음"""
    mover("AAA", day="2026-12-14")
    a = bot(both())
    CLOCK["t"] = et(16, 0, s=3)
    seen = []
    real = RUN.manage

    def manage(bots, now, on):
        seen.append(RUN._base_day(bots[0][1], now))
        mover("AAA", day="2026-12-15")
        seen.append(RUN._base_day(bots[0][1], now))
        return real(bots, now, on)
    monkeypatch.setattr(RUN, "manage", manage)
    RUN.tick()
    assert [str(d) for d in seen] == ["2026-12-14"] * 2 and a.id
    assert RUN._base_day(RUN._bots()[0][1], CLOCK["t"]) == date(2026, 12, 15)
    assert RUN._base_day({"entry": {"anchor": "vwap"}}, CLOCK["t"]) is None      # 다른 봇은 예전처럼 그 시각의 거래일


# ── 2. 분할 매수 뒤 익절 재발행 ─────────────────────────────────────────
def test_split_buys_reissue_the_take_profit(monkeypatch):
    a = bot(both(buy__split_buy="3_split", buy__split_gap_pct=4, buy__max_single_weight_pct=50, exit__take_profit_pct=6))
    mover("AAA")
    CLOCK["t"] = et(16, 1)
    us("AAA", 95)
    fill("AAA")
    q1 = pos(a).qty
    go(n=2)
    s, = orders(side="SELL")
    assert (s.status, s.req_qty, float(s.limit_price)) == ("PENDING", q1, 100.7)                                 # 95 × 1.06
    TR.clear()
    tr(100.8, 3)                                                           # 익절이 조금 체결됨
    go()
    s, = orders(side="SELL")
    assert s.status == "PARTIAL" and s.fill_qty == 3
    p = pos(a)
    n = int(p.qty)
    p.qty, p.avg_price = n + 40, Dec(92)                         # 추가 매수가 체결돼 평단이 내려감
    db.session.commit()
    real, calls = RUN._cancel_open, []
    monkeypatch.setattr(RUN, "_cancel_open", lambda *k, **kw: (calls.append(kw), real(*k, **kw))[1])
    st, commits = states()[0], []
    monkeypatch.setattr(db.session, "commit", lambda: commits.append(1))
    RUN._absorb(a, pos(a), st)
    assert not commits and not calls                                       # 상태만 고치고 저장 · 취소는 하지 않음
    monkeypatch.undo()
    RUN.D.update(PosState=M.LabPositionState, Movers=M.MarketMoversDaily)
    RUN._rest(a, RUN._bots()[0][1], pos(a).id, 93., CLOCK["t"])
    L = orders(side="SELL")
    assert [(o.status, o.req_qty) for o in L] == [("FILLED", s.req_qty), ("PENDING", n + 40)] and L[0].reject_reason == "partial_cancelled"
    assert float(L[1].limit_price) == 97.53 and L[1].idempotency_key.endswith(":AAA:sell:s1:2") and pos(a).reserved_qty == n + 40
    RUN._rest(a, RUN._bots()[0][1], pos(a).id, 93., CLOCK["t"])
    assert len(orders(side="SELL")) == 2                                   # 같은 값이면 그대로 둠


# ── 3. 설정 ─────────────────────────────────────────────────────────────
def kropen(**kw):
    """한국 개장 급락 줍기 프리셋 (화면과 같은 값 — 아래에서 비교)"""
    z = {"version": 2, "markets": ["KR"], "sessions": {"KR": ["regular"]}, "universe": {"source": "kr_prev_surge", "max_candidates": 5, "reg_change_min_pct": 15, "prev_turnover_krw_min": 3e10, "min_price_krw": 1000},
         "buy": {"anchor": "kr_day_open", "limit_offset_pct": -8, "order_near_pct": 2, "entry_window_kr": ["09:00", "09:15"], "max_positions": 5, "max_single_weight_pct": 20},
         "guardrails": {}, "exit": {"stop_loss_pct": 20, "take_profit_pct": 4, "max_hold_minutes": 60, "force_close_eod": True}, "trade_fill_enabled": True, "fill_share": .1}
    for k, v in kw.items():
        a, _, b = k.partition("__")
        z = {**z, a: {**z[a], b: v}} if b else {**z, a: v}
    return z


def test_config_combinations():
    c = LC.normalize_config(kropen())
    assert LC.normalize_config(c) == c and not LC.pending(c) and LC.DAY_OPEN not in LC.UPWARD and LC.DAY_OPEN in LC.DAY_ONLY
    for kw in ({"markets": ["US"], "sessions": {"US": ["regular"]}}, {"markets": ["KR", "KR_ETF"]}, {"sessions": {"KR": ["regular", "nxt"]}}, {"buy__anchor": "vwap", "buy__order_near_pct": None}, {"universe__source": "top_turnover"}, {"buy__entry_window_kr": ["08:50", "09:15"]},
               {"buy__entry_window_kr": ["09:15", "09:00"]}, {"exit__max_hold_minutes": 0}, {"exit__max_hold_minutes": 391}, {"exit__max_hold_minutes": 5.5}):
        bad(kropen(**kw))
    only = LC.normalize_config(v2(exit={"max_hold_minutes": 30}))          # 이것만 적어도 매도 조건으로 셈
    assert only["exit"]["max_hold_minutes"] == 30
    for z in (v2(), dip()):                                                # 새 칸은 기본값이면 적지 않음 → 예전 봇은 회차를 이어 감
        s = json.dumps(LC.normalize_config(z))
        assert not any(k in s for k in ("entry_window_kr", "max_hold_minutes", "prev_turnover_krw_min", "min_price_krw"))


# ── 4. 한국 개장 급락 줍기 ──────────────────────────────────────────────
def surge(t, chg=20., close=73500., tv=5e10, day="2026-12-14", session="regular"):
    db.session.add(M.MarketMoversDaily(trade_date=day, market="KR", session=session, ticker=t, name=f"종목{t[:3]}", is_common=True, prev_close=close / (1 + chg / 100), close_price=close, change_pct=chg, turnover_krw=tv, volume=tv / close))
    db.session.commit()
    RUN._SRC.clear()


def ob(t, v):
    """한국 1호가는 잔량이 커도 실체결 계좌는 체결을 세어 삼"""
    set_px(t, v)
    P2.BARS[t] = (20, 10_000_000)


def test_top_five_are_fixed_and_old_records_are_ignored():
    for i, t in enumerate(KRS):
        surge(t, chg=29 - i)
    surge("005380.KS", chg=14.9), surge("005490.KS", chg=30, tv=2.9e10), surge("006400.KS", chg=30, close=990), surge("012330.KS", chg=30, session="halt")
    a = bot(kropen(universe__exclude_tickers=[KRS[1]]))
    v = RUN._bots()[0][1]["views"][0]
    now = kst(8, 58)
    assert RUN.candidates(v, now) == [KRS[0], *KRS[2:5]] and a.id              # 2위를 빼도 6위로 채우지 않음
    rows, _, f = RUN.discover(v, now, count=True)
    assert f["total"] == 10 and len(rows) == 4
    assert RUN.candidates(v, kst(8, 58, d=16)) == []                       # 수집이 빠진 날에는 이틀 전 기록으로 사지 않음
    assert RUN.candidates(v, kst(15, 50)) != [] and RUN._movers(now)[0] is None      # 미국 기록과 섞이지 않음


def opened(a_cfg=None, px=73500.):
    surge(KR1)
    a = bot(a_cfg or kropen())
    CLOCK["t"] = kst(8, 59)
    ob(KR1, 73500.)
    go(n=2, arena=False)
    CLOCK["t"] = kst(9) + 20
    ob(KR1, px)
    return a


def test_open_dip_order_and_sixty_minute_exit():
    a = opened()
    go(n=3)
    i = item(a, KR1)
    assert orders() == [] and (i["anchor_price"], i["target_price"], i["reason"]) == (73500, 67620, "목표가 대기")
    ob(KR1, 68900.)                                                        # 목표가의 2% 안
    go()
    o, = orders()
    assert (o.side, o.status, float(o.limit_price), float(o.stop_price)) == ("BUY", "PENDING", 67600, 54000)
    ob(KR1, 72000.)
    go(n=3)
    assert [x.status for x in orders()] == ["PENDING"]                     # 멀어져도 09:15 까지 둠
    CLOCK["t"] = kst(9, 5)
    ob(KR1, 67600.)
    go()
    tr(67500, 1000, t=KR1)
    go()
    p = pos(a, KR1)
    assert p.qty == 100 and p.take_profit_price is None and float(p.stop_loss_price) == 54000                       # 체결량의 10%
    t0 = EX._epoch(p.opened_at)
    go(n=4)
    s, = orders(side="SELL")
    assert s.idempotency_key.endswith(f":{KR1}:sell:s1:1") and float(s.limit_price) == 70400 and s.status == "PENDING"      # 67,600 × 1.04 → 호가 올림
    CLOCK["t"] = kst(9, 14) + 40
    go()
    CLOCK["t"] = kst(9, 15)
    go()
    b, = orders(side="BUY")
    assert (b.status, b.reject_reason, b.fill_qty) == ("FILLED", "partial_cancelled", 100)
    TR.clear()
    CLOCK["t"] = t0 + 3600 - 25
    go()
    assert len(orders(side="SELL")) == 1
    CLOCK["t"] = t0 + 3600
    go()
    L = orders(side="SELL")
    assert [x.status for x in L] == ["CANCELLED", "PENDING"] and L[1].idempotency_key.endswith(f":{KR1}:sell:1") and L[1].req_qty == 100
    assert "60분" in M.ArenaJournal.query.order_by(M.ArenaJournal.id.desc()).first().reasoning
    tr(67600, 10 ** 5, t=KR1)
    go()
    assert pos(a, KR1) is None
    go(n=3)
    assert len(orders(side="BUY")) == 1


def test_order_waits_for_the_first_minute_bar():
    """20초 시세로 어림한 시가로는 내지 않음(고쳐 내면 원장의 3분 간격에 걸림). 첫 1분봉의 시가로 한 번만"""
    a = opened()
    P.S4.MIN[KR1] = None                                                   # 아직 분봉을 못 받음
    go()
    ob(KR1, 68900.)
    go()
    assert orders() == [] and item(a, KR1)["reason"] == "오늘 시가 대기" and RUN._LIVE[KR1]["open"]
    P.S4.MIN[KR1] = [(i, 74500., 74500., 68000., 69000., 100.) for i in range(30)]
    CLOCK["t"] = kst(9, 2)
    ob(KR1, 69000.)
    go()
    n = len(P.S4.CALLS["minute"])
    go(n=6)
    assert [(o.status, float(o.limit_price)) for o in orders()] == [("PENDING", 68500)] and item(a, KR1)["anchor_price"] == 74500 and len(P.S4.CALLS["minute"]) == n      # 시가를 안 뒤에는 분봉을 더 받지 않음


def test_buy_window_and_no_open_price():
    a = opened()
    CLOCK["t"] = kst(9, 1)
    go()
    CLOCK["t"] = kst(9, 15)
    ob(KR1, 67000.)
    go(n=3)
    assert orders() == [] and "매수 시간 아님" in item(a, KR1)["reason"]
    v = RUN._bots()[0][1]["views"][0]
    RUN._MIN.clear()
    assert RUN._target(v, KR1, CLOCK["t"])[2] == "오늘 시가 대기" and RUN._need_minutes(v, KR1, 0, 67000., CLOCK["t"]) is None and RUN._need_minutes(v, KR1, 0, 67000., kst(9, 10)) == 0


def test_minutes_limit_only_when_set():
    now = kst(11)
    for c, want in ((P.S4.CFG, None), (v2(), None), (kropen(), "보유 60분 만기")):
        cfg = {**LC.views(LC.normalize_config(c))[0]} if c.get("version") == 2 else RUN.validate_strategy_config(c)
        cfg["exit"] = {**cfg["exit"], "force_close_eod": False, "max_hold_days": None}
        assert RUN._due(cfg, "KR", now - 3600, now) == want and RUN._due(cfg, "KR", now - 3599, now) is None
    assert RUN._due(cfg, "KR", kst(15, 10), kst(16, 30)) is None            # 정규장 밖에서는 기다림


def test_prefilter_rows_are_added_for_the_picks(monkeypatch):
    box = {}
    cache = type("C", (), {"get": staticmethod(lambda k, use_mem=True: (box[k], None) if k in box else None), "put": staticmethod(lambda k, t, kind, v, *z, **kw: box.__setitem__(k, v))})
    monkeypatch.setitem(RUN.D, "ai_cache", cache)
    RUN._PRE.clear(), RUN._BUILD.clear()
    surge(KR1), surge(KRS[1], tv=1e9)
    bot(kropen(universe__atr_pct_max=50))
    CLOCK["t"] = kst(7)
    bots = RUN._bots()
    RUN.discover(bots[0][1]["views"][0], CLOCK["t"])
    assert KR1 not in RUN._pre("KR", CLOCK["t"])["rows"]                   # 고르는 함수는 일봉을 받지 않음
    RUN._prefill(bots, CLOCK["t"], 4)
    got = RUN._pre("KR", CLOCK["t"])["rows"]
    assert KR1 in got and KRS[1] not in got


# ── 5. 화면 · AI ────────────────────────────────────────────────────────
def test_preset_and_form():
    z = S5.node("""const B = L.preset('kropen'), t = (o, b = B) => L.toConfig({ ...L.toForm(b), ...o }, b); out.n = Object.keys(L.PRESETS); out.krw = L.PRESETS.kropen.krw; out.v = t({}); out.card = L.rulesHtml(bot({ strategy_config: B })); out.use = L.usage(L.toForm(B)).show;
      out.us = L.usage(L.toForm(L.BASE2)).show; out.bad = [t({ m_US: true }), t({ s_KR_nxt: true }), t({ source: 'top_turnover' }), t({ anchor: 'vwap' }), t({ wkr_from: '08:50' }), t({ wkr_to: '' }), t({ max_hold_minutes: '391' }), t({ max_hold_minutes: '1.5' })];
      out.only = L.toConfig({ ...L.toForm(L.BASE2), max_hold_minutes: '30' }, L.BASE2);""")
    want = LC.normalize_config(kropen())
    assert len(z["n"]) == 6 and z["krw"] == 100_000_000 and z["v"].get("config") == want, z["v"]
    assert all(x.get("error") and x.get("field") for x in z["bad"]), z["bad"]
    assert all(z["use"][k] for k in ("window_kr", "prev_turnover_krw_min", "min_price_krw", "order_near_pct", "cutnote")) and not any(z["use"][k] for k in ("window", "pins", "sort_by")) and not any(z["us"][k] for k in ("window_kr", "prev_turnover_krw_min", "min_price_krw", "cutnote"))
    assert all(x in z["card"] for x in ("전일 급등주 5종목", "시가의 -8.0%", "한국은 09:00~09:15 에만", "60분이 지나면", "300억 원", "1,000원", "전일 등락률 +15.0%")) and "준비 중" not in z["card"], z["card"]
    assert z["only"]["config"]["exit"]["max_hold_minutes"] == 30
    S5.clean(z["card"])
    h = S5.read("templates", "_lab_arena.html")
    names = set(re.findall(r'name="([^"]+)"', h))
    assert {"wkr_from", "wkr_to", "max_hold_minutes", "prev_turnover_krw_min", "min_price_krw"} <= names and h.count("data-preset=") == 6 and 'data-preset="kropen"' in h and 'value="kr_prev_surge"' in h and 'value="kr_day_open"' in h


def test_ai_draft_keeps_the_pair_together():
    z = A3.build({"universe": {"source": "kr_prev_surge", "max_candidates": 5, "reg_change_min_pct": 15, "prev_turnover_krw_min": "30,000,000,000"}, "buy": {"order_near_pct": 2, "entry_window_kr": ["09:00", "09:15"]}, "exit": {"take_profit_pct": 4, "max_hold_minutes": 60}})
    c = LC.full(z["config"])
    assert c["markets"] == ["KR"] and c["sessions"] == {"KR": ["regular"]} and (c["buy"]["anchor"], c["buy"]["limit_offset_pct"], c["buy"]["entry_window_kr"]) == ("kr_day_open", -8, ["09:00", "09:15"]) and c["exit"]["max_hold_minutes"] == 60 and c["exit"]["stop_loss_pct"] is None
    c = LC.full(A3.build({"markets": ["US"], "buy": {"anchor": "vwap"}, "exit": {"stop_loss_pct": 5}}, LC.normalize_config(kropen()), base="current")["config"])
    assert c["universe"]["source"] == "top_turnover" and c["buy"]["entry_window_kr"] is None and c["markets"] == ["US"]
    assert LC.full(A3.build({"markets": ["KR"], "buy": {"entry_window_kr": ["08:00", "09:15"]}, "exit": {"stop_loss_pct": 5}})["config"])["buy"]["entry_window_kr"] is None


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
