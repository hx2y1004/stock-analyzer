"""개장 직후(오늘 첫 스냅샷 전) 홈 섹터맵 · 섹터 창 실시간 덧씌우기 (네트워크 없음).

실행:  python -m pytest tests/test_sector_open_live.py -q
"""
import json
import os
import sys
import time
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_sector_live_sa275 import MH, SL, SM, T, env, iso, make_snap, rows_of  # noqa: F401  (env 는 fixture)
from test_sector_popup_sa277 import members, pop, ready  # noqa: F401

import pytest


def close_ts(market, day):
    ch, cm = MH.session_window(market, day)[1]
    return datetime(day.year, day.month, day.day, ch, cm, tzinfo=SM._tz(market)).timestamp()


def yesterday(market, after_close=1200, reason="close", rows=None):
    """직전 거래일 마감 스냅샷 — 종가 101, 어제 등락률 +1%."""
    prev = MH.prev_trading_day(market, SM._today(market))
    s = make_snap(market, day=str(prev), reason=reason, rows=rows)
    s["updated_at"] = iso(close_ts(market, prev) + after_close)
    return s


@pytest.mark.parametrize("market", ["KR", "US"])
def test_map_moves_right_after_open(env, market):
    """개장 직후에는 어제 종가 대비 등락률 — 어제 등락률(+1%)이 남지 않고, 봇이 읽는 스냅샷은 그대로."""
    snap = SM._MEM[market] = yesterday(market)
    before = json.dumps(snap, sort_keys=True)
    env.px = lambda t: 101.0 * 0.98
    a = SL.payload(market)
    assert (a["refreshing"], a["live"], env.calls, len(env.jobs)) == (True, None, [], 1)
    env.run()
    live = SL.payload(market)["live"]
    n = len(SM.universe()[market])
    assert {v[1] for v in live["members"].values()} == {-2.0} and len(live["members"]) == n
    assert (live["advancing_count"], live["declining_count"], live["unchanged_count"]) == (0, n, 0)
    assert all(g == [-2.0, 0, sum(g[1:]), 0] for g in live["groups"].values()) and set(live["groups"]) == {g["key"] for g in snap["groups"]}
    assert json.dumps(SM._MEM[market], sort_keys=True) == before


@pytest.mark.parametrize("market", ["KR", "US"])
def test_same_numbers_as_first_snapshot(env, market):
    """같은 가격이면 7분 뒤 나올 오늘 첫 스냅샷과 섹터 등락률 · 상승/하락 수 · 종목 등락률이 같다."""
    snap = SM._MEM[market] = yesterday(market)
    px = {m["ticker"]: 92.0 + i % 19 for i, m in enumerate(m for g in snap["groups"] for m in g["members"])}
    env.px = lambda t: px[t]
    SL.payload(market); env.run()
    live = SL.payload(market)["live"]
    today = [dict(m, price=px[m["ticker"]], change_pct=round((px[m["ticker"]] / 101.0 - 1) * 100, 2),
                  market_cap=m["market_cap"] * px[m["ticker"]] / 101.0) for g in snap["groups"] for m in g["members"]]
    want = SM.aggregate(today, SM.universe()["sectors"][market])
    assert live["groups"] == {g["key"]: [g["change_pct"], g["advancing_count"], g["declining_count"], g["unchanged_count"]] for g in want}
    assert live["members"] == {r["ticker"]: [r["price"], r["change_pct"]] for r in today}


def test_only_a_real_close_of_the_previous_session_is_used(env, monkeypatch):
    prev = MH.prev_trading_day("KR", SM._today("KR"))
    older = yesterday("KR")
    older["data_date"] = str(MH.prev_trading_day("KR", prev))
    for bad in (yesterday("KR", reason="intraday"), yesterday("KR", after_close=-600), older):
        SM._MEM["KR"] = bad                                   # 장중 값 · 마감 전에 만든 것 · 그저께 것
        r = SL.payload("KR")
        assert (r["refreshing"], r["live"], env.jobs) == (False, None, [])
        assert SL.sector_payload("KR", "semi")["refreshing"] is False and env.jobs == []
    SM._MEM["KR"] = yesterday("KR")
    monkeypatch.setattr(SL.market_hours, "is_market_open", lambda m, now=None: False)
    assert SL.payload("KR")["refreshing"] is False and env.jobs == []            # 개장 전에는 어제 마감 그대로


def test_unknown_stocks_are_blank_not_yesterdays_change(env):
    """시세 없음 · 더 오래된 봉 · 액면분할은 어제 등락률 대신 빈 값, 상승/하락 수와 섹터 등락률에서도 빠진다."""
    prev = str(MH.prev_trading_day("US", SM._today("US")))
    rows = rows_of("US", prev)
    semi = [r for r in rows if r["sector"] == "semi"]
    no_px, old, split = semi[0]["ticker"], semi[1]["ticker"], semi[2]["ticker"]
    semi[1]["date"] = "2020-01-02"
    SM._MEM["US"] = yesterday("US", rows=rows)
    env.px = lambda t: None if t == no_px else 25.25 if t == split else 102.01
    SL.payload("US"); env.run()
    live = SL.payload("US")["live"]
    assert [live["members"][t] for t in (no_px, old, split)] == [[101.0, None]] * 3
    assert live["groups"]["semi"] == [1.0, len(semi) - 3, 0, 0]
    assert live["advancing_count"] == len(rows) - 3


def test_half_missing_sector_keeps_whole_map_at_yesterday(env):
    """200종목 묶음 하나가 통째로 빠지면 어제 값과 오늘 값이 섞이므로 첫 스냅샷을 기다린다."""
    SM._MEM["KR"] = yesterday("KR")
    gone = set(members("KR", "semi")[1:])
    env.px = lambda t: None if t in gone else 103.0
    SL.payload("KR"); env.run()
    assert SL._LIVE["KR"] and SL.payload("KR")["live"] is None


def test_first_snapshot_of_today_takes_over(env):
    SM._MEM["KR"] = yesterday("KR")
    SL.payload("KR"); env.run()
    assert SL.payload("KR")["live"]["groups"]["semi"][0] == round((103 / 101 - 1) * 100, 2)
    SM._MEM["KR"] = make_snap("KR", age=0)                    # 오늘 첫 스냅샷 (전일 종가 100)
    assert SL.payload("KR")["live"] is None                   # 스냅샷이 더 새것
    SL._LIVE["KR"]["ts"] = time.time() + 1
    assert SL.payload("KR")["live"]["groups"]["semi"][0] == 3.0


def test_popup_right_after_open(pop):
    SM._MEM["US"] = yesterday("US")
    assert SL.sector_payload("US", "semi")["refreshing"] is True
    pop.run()
    r = SL.sector_payload("US", "semi")["live"]
    n = len(members("US", "semi"))
    assert r["group"] == [1.98, n, 0, 0] and set(r["members"]) == set(members("US", "semi"))
    pop.px = lambda t: None if t != members("US", "semi")[0] else 103.0
    ready(); SL._SEC.clear(); SL.sector_payload("US", "semi"); pop.run()
    assert SL.sector_payload("US", "semi")["live"] is None    # 절반 넘게 모르면 비움 (오류 없음)


def test_early_close_day_and_market_open_boundary(env, monkeypatch):
    """직전 거래일이 조기 폐장(13:00)이면 13:20 에 만든 마감 스냅샷도 종가로 본다."""
    day = datetime(2026, 12, 28).date()
    monkeypatch.setattr(SM, "_today", lambda m: day)
    prev = MH.prev_trading_day("US", day)
    assert str(prev) == "2026-12-24" and MH.session_window("US", prev)[1] == (13, 0)
    s = yesterday("US")
    assert SL._base_of("US", s, True) == "prev" and SL._base_of("US", s, False) is None
    s["updated_at"] = iso(close_ts("US", prev) - timedelta(minutes=1).total_seconds())
    assert SL._base_of("US", s, True) is None
