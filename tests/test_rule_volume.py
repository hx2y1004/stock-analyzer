"""토스 분봉 · 일봉 거래량 비교(bots/rule_volume.py) — 손으로 만든 응답으로만 봄. 네트워크 없음.
실행: python -m pytest tests/test_rule_volume.py -q
"""
import json
from datetime import datetime, timedelta

import pandas as pd
import pytest

import bots.rule_data as R
import bots.rule_volume as V
import models as M
import services.toss_api as toss
from tests.test_rule_data_phase2 import env  # noqa: F401  (같은 메모리 DB 를 씀)

NOW = datetime(2026, 12, 26, 12, tzinfo=R.KST)


def test_days_skip_short_sessions():
    assert V.full_days("US", NOW) == ["2026-12-21", "2026-12-22", "2026-12-23"]              # 24일은 13시에 끝남
    assert V.full_days("KR", NOW) == ["2026-12-22", "2026-12-23", "2026-12-24"]


def pages(market, day, ext):
    """개장 전 · 마감 뒤 봉이 섞인 1분봉을 200개씩. before 는 그 시각보다 앞"""
    tz, lo = (R.KST, (9, 0)) if market == "KR" else (R.ET, (9, 30))
    t0 = datetime(*map(int, day.split("-")), *lo, tzinfo=tz)
    bars = [(t0 + timedelta(minutes=m), 1000 if 0 <= m < 30 else 100 if 0 <= m <= 390 else ext) for m in range(-60, 500)]

    def page(symbol, count=200, before=None, adjusted=True, interval="1d", raise_http=False):
        assert interval == "1m"
        L = [b for b in bars if b[0] < datetime.fromisoformat(before)][-200:][::-1]
        return [{"timestamp": t.isoformat(), "volume": str(v), **dict.fromkeys(("openPrice", "highPrice", "lowPrice", "closePrice"), "10")} for t, v in L], L and L[-1][0].isoformat()
    return page


@pytest.mark.parametrize("market,total,bars", [("US", 30000 + 360 * 100, 390), ("KR", 30000 + 361 * 100, 391)])
def test_only_regular_minutes_are_added(monkeypatch, market, total, bars):
    """미국은 16시 전까지, 한국은 15시 30분 봉까지. 시간외 봉은 빼고 더함"""
    monkeypatch.setattr(V, "PAUSE", 0)
    monkeypatch.setattr(toss, "_get_candles_page", pages(market, "2026-12-23", 9e9))
    assert V.minute_volume("X", market, "2026-12-23") == (total, 30000, bars)
    assert V.minute_bars("X", market, "2026-12-23", until=31)[-1] == (30, 10.0, 10.0, 10.0, 10.0, 100.0)
    monkeypatch.setattr(toss, "_get_candles_page", lambda *a, **k: ([], None))
    assert V.minute_volume("X", market, "2026-12-23") is None


def test_one_stock_at_a_time_then_never_again(env, monkeypatch):  # noqa: F811
    for m, names in (("US", ["AAA", "BBB"]), ("KR_ETF", ["000001.KS"])):
        R.save_universe(m, [dict(ticker=t, name=t, price=1.0, cap=9.0, turnover=9.0 - n, rank=n + 1) for n, t in enumerate(names)])
    monkeypatch.setattr(toss, "is_enabled", lambda: True)
    monkeypatch.setattr(R, "_download", lambda part, a, b: pd.concat({t: pd.DataFrame({"Volume": [200.0] * 4}, index=pd.to_datetime(["2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24"])) for t in part}, axis=1))
    monkeypatch.setattr(V, "toss_daily", lambda t: {"2026-12-23": 100.0, "2026-12-01": 1.0})
    miss = []

    def mv(t, m, d):
        if t == "BBB" and d == "2026-12-22" and not miss:
            miss.append(1)
            return None                                         # 한 번 못 받으면 맨 뒤에서 다시
        return 150.0, 30.0, 390
    monkeypatch.setattr(V, "minute_volume", mv)
    R._mem.pop("volume_done", None)
    assert V.report()["state"] == "아직 안 잼" and V.waiting()
    left = [V.step(NOW)]
    while V.waiting():
        left.append(V.step(NOW))
    assert left == [3, 2, 2, 1, 0] and miss
    z = V.report()
    assert z["state"] == "끝" and not z["errors"] and json.dumps(z)
    assert z["summary"]["US"]["ratio"] == [.75, .75, .75] and z["summary"]["US"]["count"] == 6 and z["summary"]["US"]["first30"][0] == .2
    assert z["summary"]["US"]["ratio_toss_daily"][0] == 1.5 and z["summary"]["KR_ETF"]["days"][-1] == "2026-12-24"
    R._mem["volume_done"] = False
    assert not V.waiting()                                      # 다시 켜져도 다시 재지 않음
    R._mem.pop("volume_done", None)
