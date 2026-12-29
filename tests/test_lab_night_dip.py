"""주간거래 급락 줍기 (PR B) — 저녁 급등주 확정(night_movers) · 20:00 주문 · 주간거래의 실체결과 청산 · 날짜. 네트워크 없음(PR 1A · 2B 시험의 가짜 시세 재사용)."""
import os
import sys
from datetime import date, datetime, timezone
from decimal import Decimal as Dec

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pytest

import test_lab_custom_pr_a as PA
import test_lab_custom_pr_b as PB
import test_lab_phase2_pr2b as P
import test_lab_trade_fill_pr1a as F
from services import lab_config as LC, night_movers as NM
from test_lab_custom_v2 import bad, v2
from test_lab_phase2_pr2b import dip, give, go, pos, set_px
from test_lab_runner_stage4 import CLOCK, EX, M, P2, RUN, U, bot, db, et, orders, web

fresh, _env, _fill, _more, _pr2b = P.fresh, P._env, P._fill, P._more, P._pr2b
STORE, JOBS, LIVE, BARS = {}, [], {}, {}


class Cache:
    get = staticmethod(lambda k, use_mem=True: (STORE[k], None) if k in STORE else None)
    put = staticmethod(lambda k, t, kind, v, *a, **kw: STORE.__setitem__(k, v))


@pytest.fixture(autouse=True)
def _night(_pr2b, monkeypatch):
    for x in (STORE, JOBS, LIVE, BARS, EX._TAPE):
        x.clear()
    monkeypatch.setattr(NM, "D", {})
    NM.init({"app": P2.app, "db": db, "ai_cache": Cache, "Movers": M.MarketMoversDaily, "submit": lambda f, *a: JOBS.append((f, a)), "floor": RUN.night_floor, "ready": RUN.warm_night, "open": RUN.open_night,
             "prices": lambda ts: {t: {"price": LIVE[t][0], "timestamp": LIVE[t][1]} for t in ts if t in LIVE}, "bars": lambda t, before: [b for b in BARS.get(t, []) if b[0] <= before][-200:]})
    yield


def night(**kw):
    """화면의 프리셋과 같은 값 (test_preset_matches_the_screen 이 비교)"""
    z = {"version": 2, "markets": ["US"], "sessions": {"US": ["overnight"]},
         "universe": {"source": "evening_movers", "max_candidates": 50, "max_watch_per_bot": 50, "reg_change_min_pct": 20, "reg_turnover_usd_min": 100000, "exclude_non_common_us": True},
         "buy": {"anchor": "extended_close", "limit_offset_pct": -10, "max_positions": 17, "max_single_weight_pct": 6}, "guardrails": {},
         "exit": {"stop_loss_pct": 20, "tp_mode": "single", "take_profit_pct": 10, "max_hold_days": 1}, "trade_fill_enabled": True, "fill_share": 1}
    for k, v in kw.items():
        a, _, b = k.partition("__")
        if b:
            z[a][b] = v
        else:
            z[a] = v
    return z


def picks(day="2026-12-15", **last):
    """그날 저녁의 후보를 저장 (값 = 애프터장 마지막 값 또는 (값, 거래대금, 상승률))"""
    rows = {}
    for t, v in last.items():
        px, tv, chg = v if isinstance(v, tuple) else (v, 5e5, 40.)
        rows[t] = {"name": f"{t} Inc", "close": px / (1 + chg / 100), "last": px, "change": chg, "turnover": tv, "bucket": "micro"}
    STORE[f"night_movers:{day}"] = {"at": 0, "rows": rows}
    NM._mem.update(picks={}, miss={})


def start(a=None, cfg=None, at=None, **last):
    CLOCK["t"] = et(20) if at is None else at
    if last:
        picks(**last)
    a = a or bot(cfg or night(), initial_krw=1_500_000)
    RUN.open_night()
    return a


def tape(px, vol, at, t="AAA"):
    F.tr(px, vol, t=t, at=at)


def one():
    return orders()[0]


# ── 1. 설정 ─────────────────────────────────────────────────────────────
def test_config_accepts_only_the_whole_set():
    c = LC.normalize_config(night())
    assert LC.pending(c) == [] and c["overnight"] is False and c["sessions"] == {"US": ["overnight"]} and LC.normalize_config(c) == c
    for kw in ({"sessions": {"US": ["overnight", "after"]}}, {"sessions": {"US": ["after"]}}, {"universe__source": "top_turnover"}, {"universe__source": "market_movers"}, {"buy__anchor": "regular_close"}, {"buy__anchor": "pullback_from_high"},
               {"markets": ["US", "KR"], "sessions": {"US": ["overnight"], "KR": ["regular"]}}, {"buy__order_near_pct": 2}, {"buy__entry_window_ny": ["16:01", "17:00"]}, {"trade_fill_enabled": False}, {"overnight": True}):
        bad(night(**kw))
    bad(v2(sessions={"US": ["overnight"]}), "주간거래")
    assert LC.pending(LC.normalize_config(v2(sessions={"US": ["after"]}, buy={"anchor": "extended_close"}))) == ["장외 종가 기준 매수"]      # 다른 후보와 함께면 여전히 준비 중


def test_saved_bots_keep_their_round():
    """예전 설정의 core() 가 그대로 → 회차가 초기화되지 않음"""
    for m in (PA, PB):
        for c in m.SAVED.values() if isinstance(m.SAVED, dict) else m.SAVED:
            c = c[0] if isinstance(c, tuple) else c
            assert LC.normalize_config(c) == c and LC.core(LC.normalize_config(c)) == LC.core(c)


# ── 2. 저녁 급등주 확정 ─────────────────────────────────────────────────
def test_due_by_clock():
    def due(at):
        NM._mem.update(done={}, retry=0, picks={}, miss={})
        return NM._due(at)
    d15, d18 = date(2026, 12, 15), date(2026, 12, 18)
    assert due(et(19, 56, s=59)) is None and due(et(19, 57)) == ("warm", d15) and due(et(19, 59)) == ("warm", d15) and due(et(19, 59, s=5)) == ("final", d15)
    assert due(et(20)) == ("late", d15) and due(et(0, 1, d=16)) == ("late", d15) and due(et(3, 59, d=16)) == ("late", d15) and due(et(4, d=16)) is None
    assert due(et(19, 59, d=18, s=30)) == ("final", d18) and due(et(20, 1, d=18)) is None                  # 금요일 저녁에는 정해 두기만, 주간거래는 없음
    assert due(et(19, 59, d=20, s=30)) == ("open", d18) and due(et(19, 57, d=20)) is None and due(et(20, 1, d=20)) == ("late", d18) and due(et(19, 59, d=19, s=30)) is None      # 일요일 · 토요일
    assert due(et(19, 59, d=24, s=30)) is None and due(et(20, 1, d=27)) is None                          # 조기 폐장일(12-24) 저녁과 그다음 일요일 밤
    wed, thu = datetime(2026, 11, 25, 19, 59, 30, tzinfo=P2.ET).timestamp(), datetime(2026, 11, 26, 19, 59, 30, tzinfo=P2.ET).timestamp()
    assert due(wed) == ("final", date(2026, 11, 25)) and due(wed + 60) is None and due(thu) == ("open", date(2026, 11, 25))      # 휴장 전날 → 휴장일 밤
    summer = datetime(2026, 7, 15, 23, 59, 30, tzinfo=timezone.utc).timestamp()
    assert due(summer) == ("final", date(2026, 7, 15))                                                 # 서머타임: UTC 자정이 20:00


def minutes_of(px, vol, n=240, first=1, day=15):
    a = et(16, 0, d=day)
    return [(a + 60 * i, px, vol) for i in range(first, first + n)]


def test_warm_final_settle(monkeypatch):
    for t, chg, ses in (("AAA", 25, "after"), ("NEAR", 17, "after"), ("LOW", 6, "after"), ("THIN", 40, "after"), ("WARR", 50, "after")):
        P.mover(t, close=10 * (1 + chg / 100), chg=chg, session=ses, common=t != "WARR")
    P.mover("AAA", close=10.5, chg=2, session="regular")                  # 본장 종가 기록이 있으면 그것으로 (after 의 prev_close 는 10)
    warmed = []
    monkeypatch.setitem(NM.D, "ready", lambda L: warmed.append(sorted(L)))
    BARS.update(AAA=minutes_of(12, 100), NEAR=minutes_of(12.1, 50), THIN=minutes_of(14, 1), LOW=minutes_of(10.6, 9999))
    now = et(19, 57)
    LIVE.update(AAA=(12.7, now - 5), NEAR=(11.8, now - 5), LOW=(10.6, now - 5), THIN=(14, now - 5))
    CLOCK["t"] = now
    assert NM.warm(date(2026, 12, 15), now) == 3 and warmed == [["AAA", "NEAR", "THIN"]]      # 20% 아래라도 4%p 안이면 미리 봄
    clock, seen = [et(19, 59, s=57)], []

    def sleep(sec):
        clock[0] += sec
        seen.append(clock[0])
        LIVE["AAA"] = (13.0, et(19, 59, s=58)) if len(seen) == 1 else (99., et(20) + .1)      # 20:00 뒤의 체결은 쓰지 않음
        LIVE["NEAR"] = (12.05, et(19, 59, s=58))
    n = NM.final(date(2026, 12, 15), clock[0], clock=lambda: clock[0], sleep=sleep)
    z = NM.picks("2026-12-15")
    assert n == 3 and set(z) == {"AAA", "NEAR", "THIN"} and clock[0] < et(20)
    assert (z["AAA"]["last"], z["AAA"]["close"], round(z["AAA"]["change"], 1), z["NEAR"]["last"]) == (13.0, 10.5, 23.8, 12.05)
    assert z["AAA"]["turnover"] == 12 * 100 * 239 and z["THIN"]["turnover"] == 14 * 239      # 마지막 분은 아직 안 끝남
    BARS["AAA"][-1] = (et(20), 13, 5000)
    NM.settle(date(2026, 12, 15), et(20, 0, s=20))
    z = NM.picks("2026-12-15")
    assert z["AAA"]["turnover"] == 12 * 100 * 239 + 13 * 5000 and z["AAA"]["last"] == 13.0 and STORE["night_movers:2026-12-15"]["rows"] == z      # 거래대금만 바뀌고 기준값은 그대로


def test_late_start_uses_minute_bars_and_failure_is_not_saved():
    P.mover("AAA", close=12.5, chg=25, session="after")
    CLOCK["t"] = et(21)
    with pytest.raises(RuntimeError):
        NM.late(date(2026, 12, 15), CLOCK["t"])
    assert not STORE
    BARS["AAA"] = minutes_of(12.6, 100) + [(et(20, 5), 99, 9)]
    assert NM.late(date(2026, 12, 15), CLOCK["t"]) == 1 and NM.picks("2026-12-15")["AAA"]["last"] == 12.6
    NM._mem.update(picks={}, miss={})
    P2.CLOCK["t"] = et(21)
    assert NM._due(et(21)) is None                                        # 기록이 있으면 다시 만들지 않음


def test_tick_hands_over_one_job_and_releases_the_lock():
    P.mover("AAA", close=12.5, chg=25, session="after")
    BARS["AAA"] = minutes_of(12.6, 100)
    CLOCK["t"] = et(21)
    assert NM.tick(et(21)) == ("late", date(2026, 12, 15)) and NM.tick(et(21)) is None and len(JOBS) == 1
    f, a = JOBS.pop()
    f(*a)
    assert NM.picks("2026-12-15") and not NM._JOB.locked() and NM.tick(et(21)) is None and not JOBS and not NM._JOB.locked()


# ── 3. 20:00 주문 ───────────────────────────────────────────────────────
def test_seventeen_orders_at_eight_sharp(monkeypatch):
    names = [f"T{chr(65 + i)}" for i in range(20)]
    picks(**{t: 10. + i for i, t in enumerate(names)}, LOWV=(10., 99_999, 40.), LOWC=(10., 5e5, 19.9))
    monkeypatch.setitem(RUN.D, "prices", lambda ts: (_ for _ in ()).throw(AssertionError("시세를 기다림")))
    CLOCK["t"] = et(19, 59, s=59)
    a = bot(night(), initial_krw=1_500_000)
    other = bot(dip(), name="다른 봇", initial_krw=1_500_000)
    assert RUN.open_night() == 0 and orders() == []
    CLOCK["t"] = et(20)
    assert RUN.open_night() == 17 and RUN.open_night() == 0
    L = orders()
    assert len(L) == 17 and len({o.ticker for o in L}) == 17 and {o.agent_id for o in L} == {a.id} and {o.status for o in L} == {"PENDING"} and all(o.ticker not in ("LOWV", "LOWC") for o in L)
    by = {o.ticker: o for o in L}
    t = L[0].ticker
    last = 10. + names.index(t)
    assert float(by[t].limit_price) == round(last * .9, 2) and float(by[t].stop_price) == pytest.approx(last * .9 * .8, abs=.011) and by[t].req_qty == int(1_500_000 * .06 / 1300 * .985 / round(last * .9, 2))
    assert by[t].idempotency_key.split(":")[4] == "2026-12-16" and other.id != a.id      # 날짜는 주간거래가 속한 거래일
    monkeypatch.setitem(RUN.D, "prices", lambda ts: {})
    go(n=5)
    assert len(orders()) == 17                                            # 다음 차례에도 더 사지 않음


def test_switch_off_dry_run_and_disabled_bots():
    picks(AAA=10.)
    a = bot(night(dry_run=True), initial_krw=1_500_000)
    b = bot(night(), name="꺼짐", initial_krw=1_500_000)
    b.is_enabled = False
    db.session.commit()
    CLOCK["t"] = et(20)
    RUN.open_night()
    assert orders() == [] and [(s.agent_id, str(s.trade_date)) for s in M.LabDryRunSignal.query] == [(a.id, "2026-12-16")]


def test_runner_off_does_not_buy(monkeypatch):
    monkeypatch.setenv("LAB_RUNNER_ENABLED", "0")
    start(AAA=10.)
    assert orders() == []


def test_order_stays_all_night_and_is_cancelled_at_four():
    a = start(AAA=10.)
    set_px("AAA", 15.)                                                    # 멀어져도, 값이 없어도 그대로
    for at in (et(20, 30), et(23, 59, s=30), et(0, 0, d=16, s=30), et(3, 59, d=16)):
        CLOCK["t"] = at
        go()
        assert [o.status for o in orders()] == ["PENDING"], at
    CLOCK["t"] = et(4, 0, d=16)
    go()
    o, = orders()
    assert o.status == "CANCELLED" and M.ArenaWallet.query.filter_by(agent_id=a.id).first().reserved_usd == 0
    go(n=3)
    CLOCK["t"] = et(9, 40, d=16)
    go(n=3)
    assert len(orders()) == 1                                             # 프리장 · 본장에는 사지 않음


def test_added_after_the_open_and_restart_fallback():
    """20:00 의 주문을 놓쳐도(서버 재시작) 다음 차례에 냄"""
    CLOCK["t"] = et(20, 30)
    bot(night(), initial_krw=1_500_000)
    go()
    assert orders() == []
    picks(AAA=10.)
    go()
    assert [o.ticker for o in orders()] == ["AAA"]


@pytest.mark.parametrize("day, at, key", [("2026-12-18", et(20, 0, d=20), "2026-12-21"), ("2026-11-25", datetime(2026, 11, 26, 20, tzinfo=P2.ET).timestamp(), "2026-11-27"), ("2026-07-15", datetime(2026, 7, 15, 20, tzinfo=P2.ET).timestamp(), "2026-07-16")])
def test_sunday_holiday_and_summer(day, at, key):
    picks(day, AAA=10.)
    CLOCK["t"] = at
    bot(night(), initial_krw=1_500_000)
    RUN.open_night()
    assert [o.idempotency_key.split(":")[4] for o in orders()] == [key]


def test_no_orders_after_a_half_day_or_on_friday():
    for day, at in (("2026-12-24", et(20, 0, d=24)), ("2026-12-24", et(20, 0, d=27)), ("2026-12-18", et(20, 0, d=18)), ("2026-12-18", et(20, 0, d=19))):
        picks(day, AAA=10.)
        CLOCK["t"] = at
        if not M.ArenaAgent.query.count():
            bot(night(), initial_krw=1_500_000)
        RUN.open_night()
        go()
        assert orders() == [], at


# ── 4. 체결 ─────────────────────────────────────────────────────────────
def test_trades_in_the_settling_time_are_counted_later():
    a = start(AAA=10.)
    q = one().req_qty
    tape(8.9, 2, et(20) + 5)
    tape(9.0, 50, et(20) + 6)                                             # 지정가와 같은 값은 관통이 아님
    tape(8.8, 1, et(20) - 5)                                              # 주문 전
    go(20)
    assert one().status == "PENDING" and pos(a) is None                   # 90초 동안은 판정하지 않음
    F.TR["AAA"] = []                                                      # 그 체결이 목록에서 밀려난 뒤에도
    go(80)
    assert (one().status, one().fill_qty, float(one().fill_price)) == ("PARTIAL", 2, 9.0) and q > 2
    go(20, n=3)
    assert one().fill_qty == 2                                            # 두 번 세지 않음


def test_more_than_fifty_trades_are_filled_from_minute_bars():
    start(AAA=(0.5, 5e5, 40.))
    o = one()
    lim = float(o.limit_price)
    base = et(20)
    F.TR["AAA"] = [{"price": .6, "volume": 1, "timestamp": base + 100}]
    go(100 + 5)
    # 다음 물음: 50건이 모두 20:03:00 뒤 → 20:01:40 ~ 20:03:00 사이가 빠짐
    F.TR["AAA"] = [{"price": .6, "volume": 1, "timestamp": base + 180 + i} for i in range(50)]
    F.BARS1["AAA"] = [{"high": .44, "low": .40, "close": .42, "volume": 30, "timestamp": base + 60 * k} for k in (1, 2, 3, 4)]
    go(130)
    n = one().fill_qty
    assert lim == .45 and n == int(30 * 20 / 60 + 30)                     # 20:02 봉의 남은 20초 몫 + 20:03 봉 전부, 앞뒤 봉은 세지 않음
    go(10, n=4)
    assert one().fill_qty == n


def test_no_trades_at_all_falls_back_to_minute_bars():
    start(AAA=10.)
    F.TR.pop("AAA", None)
    F.BARS1["AAA"] = [{"high": 8.9, "low": 8.5, "close": 8.8, "volume": 1, "timestamp": et(20, 1)}, {"high": 9.5, "low": 9.2, "close": 9.3, "volume": 900, "timestamp": et(20, 2)}]
    go(125)
    assert one().fill_qty == 1


# ── 5. 청산 ─────────────────────────────────────────────────────────────
def filled(px=8.9):
    a = start(AAA=10.)
    tape(px, 10_000, et(20) + 100)
    go(110)
    assert one().status == "FILLED" and pos(a).qty == one().req_qty
    return a


def sells(a):
    return orders(agent_id=a.id, side="SELL")


def test_profit_order_rests_and_fills_overnight():
    a = filled()
    s, = sells(a)
    assert (s.status, float(s.limit_price), s.req_qty) == ("PENDING", 9.9, pos(a).qty) and float(pos(a).stop_loss_price) == 7.2 and pos(a).take_profit_price is None
    tape(9.95, 10_000, CLOCK["t"] + 5)
    go()
    assert sells(a)[0].status == "FILLED" and pos(a) is None
    go(n=5)
    assert len(orders()) == 2                                             # 같은 밤에 다시 사지 않음


def test_stop_loss_overnight():
    a = filled()
    P2.QUOTES["AAA"] = {"ticker": "AAA", "tier": 0, "price": None, "status": "stale", "s3_reasons": ["not_eligible"], "s3_fallback_required": True}
    for i in range(3):
        CLOCK["t"] += 12
        P2.TOSS["AAA"] = {"price": 7.0, "timestamp": CLOCK["t"] - 1}
        tape(7.0, 10_000, CLOCK["t"] - 1)
        EX.process_ticker("AAA")
    CLOCK["t"] += 12
    tape(6.9, 10_000, CLOCK["t"] - 1)
    EX.process_ticker("AAA")
    assert pos(a) is None and [o.session for o in sells(a) if o.status == "FILLED"] == ["auto"]


def test_sold_before_that_days_close_not_at_the_open(monkeypatch):
    a = filled()
    set_px("AAA", 9.)
    for at in (et(23, 0), et(4, 30, d=16), et(9, 31, d=16), et(12, d=16), et(15, 30, d=16)):
        CLOCK["t"] = at
        go()
        assert pos(a) is not None and [float(s.limit_price) for s in sells(a) if s.status == "PENDING"] == [9.9], at
    CLOCK["t"] = et(15, 41, d=16)
    F.TR["AAA"] = []
    go(n=2)
    last = [s for s in sells(a) if s.status == "PENDING"]
    assert len(last) == 1 and float(last[0].limit_price) < 9.01
    tape(9.05, 10_000, CLOCK["t"] + 5)
    go()
    assert pos(a) is None


def test_opened_after_midnight_counts_the_same_day():
    d = date(2026, 12, 16)
    assert RUN._day("US", et(20)) == RUN._day("US", et(23, 59)) == RUN._day("US", et(0, 1, d=16)) == RUN._day("US", et(19, 59, d=16)) == d and RUN._day("US", et(19, 59)) == date(2026, 12, 15)
    assert RUN._since("US", et(23)) == RUN._since("US", et(3, d=16)) == RUN._since("US", et(12, d=16)) == et(20)
    assert RUN._day("KR", et(20)) == date(2026, 12, 16)      # 한국은 서울 달력 그대로


# ── 6. 다른 계좌는 그대로 ───────────────────────────────────────────────
def test_other_accounts_ignore_the_night():
    CLOCK["t"] = et(20, 30)
    q = {"price": Dec(50), "source": "toss_s1"}
    a = bot(P.S4.CFG, name="예전 봇")
    p = give(a, px=100)
    p.stop_loss_price = Dec(90)
    assert EX._s1_exit_price(p, q, CLOCK["t"], "A") is None and EX._s1_exit_price(p, q, CLOCK["t"], "A", True) == 50
    for _ in range(4):
        P2.TOSS["AAA"] = {"price": 50., "timestamp": CLOCK["t"] + 11}
        go(12)
    assert pos(a).qty == 10 and sells(a) == []
    assert RUN.session("US", CLOCK["t"]) is None and RUN.session("US", CLOCK["t"], True) == "overnight" and not F.ASKED


def test_rule_accounts_and_fast_path_are_not_reachable_from_outside():
    import inspect
    from services import arena_api, arena_mcp, lab_rules
    assert all("ready=" not in inspect.getsource(m) for m in (arena_api, arena_mcp, lab_rules))


# ── 7. 화면 · API ───────────────────────────────────────────────────────
def test_preview_shows_the_latest_evening(web):
    picks("2026-12-15", AAA=(10., 5e5, 40.), LOWV=(10., 1000, 60.))
    CLOCK["t"] = et(12, d=16)
    r = web.post(f"{U}/preview", json={"strategy_config": night()})
    z = r.get_json()
    assert r.status_code == 200 and "AAA" in str(z) and "LOWV" not in str(z), z


def test_preset_matches_the_screen():
    import test_lab_ui_stage5 as S5
    z = S5.node("""const B = L.preset('night'), t = (o, b = B) => L.toConfig({ ...L.toForm(b), ...o }, b);
      out.krw = L.PRESETS.night.krw; out.v = t({}); out.card = L.rulesHtml(bot({ strategy_config: B })); out.use = L.usage(L.toForm(B));
      out.bad = [t({ s_US_after: true }), t({ s_US_overnight: false, s_US_regular: true }), t({ m_KR: true }), t({ source: 'top_turnover' }), t({ anchor: 'vwap' }), t({ trade_fill_enabled: false }), t({ s_US_overnight: true }, L.BASE2)];""")
    want = LC.normalize_config(night())
    assert z["krw"] == 1_500_000 and z["v"].get("config") == want, z["v"]
    assert all(x.get("error") and x.get("field") for x in z["bad"]), z["bad"]
    assert "애프터장 마지막 값" in z["card"] and "주간거래" in z["card"] and "50종목" in z["card"] and "준비 중" not in z["card"] and not z["use"]["show"]["order_near_pct"]
    S5.clean(z["card"])
    js, h = S5.read("static", "js", "lab_arena.js"), S5.read("templates", "_lab_arena.html")
    assert "night: { krw: 1500000, sessions: { US: ['overnight'] }" in js and 'data-preset="night">주간거래 급락 줍기<' in h and 'value="evening_movers">저녁 급등주' in h and 'value="extended_close">애프터장 마지막 값' in h and 's_US_overnight" />주간거래<' in h


def test_wired_in_the_app():
    import app as A
    src = open(os.path.join(P.S4.ROOT, "app.py"), encoding="utf-8").read()
    assert src.count("night_movers.tick()") == 1 and callable(A.lab_runner.open_night) and "Thread(" not in open(NM.__file__, encoding="utf-8").read()
