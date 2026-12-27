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


def pages(market, day, ext, calls=None, late=1):
    """토스처럼 이름표가 late 분 늦은 1분봉을 200개씩(개장 전 · 마감 뒤 봉도 섞임). before 는 그 이름표보다 앞. 시가 = 진짜 몇 분째"""
    tz, lo = (R.KST, (9, 0)) if market == "KR" else (R.ET, (9, 30))
    t0 = datetime(*map(int, day.split("-")), *lo, tzinfo=tz)
    n = lambda m: 1000 if 0 <= m < 30 else 100 if 0 <= m < (380 if market == "KR" else 390) else ext      # 한국 15:20~15:30 은 거래가 없음
    bars = [(t0 + timedelta(minutes=m + late), m, n(m)) for m in range(-60, 500) if market == "US" or not 380 <= m <= 390]
    if market == "KR":
        bars = sorted(bars + [(t0 + timedelta(minutes=390), 390, 5000)])                      # 종가 단일가: 이름표가 마감 시각

    def page(symbol, count=200, before=None, adjusted=True, interval="1d", raise_http=False):
        assert interval == "1m"
        calls is None or calls.append(before[11:16])
        L = [b for b in bars if b[0] < datetime.fromisoformat(before)][-count:][::-1]
        return [{"timestamp": t.isoformat(), "volume": str(v), **dict.fromkeys(("openPrice", "highPrice", "lowPrice", "closePrice"), str(m))} for t, m, v in L], L and L[-1][0].isoformat()
    return page


@pytest.mark.parametrize("late", [1, 0])
@pytest.mark.parametrize("market,total,bars", [("US", 30000 + 360 * 100, 390), ("KR", 30000 + 350 * 100 + 5000, 381)])
def test_label_is_one_minute_late(monkeypatch, market, total, bars, late):
    """몇 분째 = 이름표 - 개장 - 1. 정규장은 이름표 9:31~16:00(한국 9:01~15:30), 종가 단일가는 390분째. 늦지 않는 시장이면 숫자만 0 으로"""
    monkeypatch.setattr(V, "PAUSE", 0)
    monkeypatch.setitem(V.LATE, market, late)
    monkeypatch.setattr(toss, "_get_candles_page", pages(market, "2026-12-23", 9e9, late=late))
    assert V.minute_volume("X", market, "2026-12-23") == (total, 30000, bars)
    v = V.minute_bars("X", market, "2026-12-23")
    assert all(x[0] == x[1] for x in v) and v[0][0] == 0 and v[-1][0] == (389 if market == "US" else 390)
    monkeypatch.setattr(toss, "_get_candles_page", lambda *a, **k: ([], None))
    assert V.minute_volume("X", market, "2026-12-23") is None


@pytest.mark.parametrize("market,label", [("US", "15:46"), ("KR", "15:16")])
def test_until_and_resume(monkeypatch, market, label):
    """until=376 이면 375분째(미국 이름표 15:46)까지. 이어 받으면 한 번만 부르고, 덜 만들어졌던 마지막 봉은 새 값으로"""
    monkeypatch.setattr(V, "PAUSE", 0)
    calls = []
    monkeypatch.setattr(toss, "_get_candles_page", pages(market, "2026-12-23", 9e9, calls))
    v = V.minute_bars("X", market, "2026-12-23", until=376)
    assert v[-1][0] == 375 and len(v) == 376 and calls[0] == label[:3] + str(int(label[3:]) + 1)       # 이 이름표보다 앞까지
    assert V.minute_bars("X", market, "2026-12-23", until=1)[-1][0] == 0
    have = v[:330] + [(330, 330., 330., 330., 330., 1.)]
    calls.clear()
    assert V.minute_bars("X", market, "2026-12-23", until=376, have=have) == v and len(calls) == 1
    whole = V.minute_bars("X", market, "2026-12-23")
    assert V.minute_bars("X", market, "2026-12-23", have=whole) == whole
    monkeypatch.setattr(toss, "_get_candles_page", lambda *a, **k: ([], None))
    assert V.minute_bars("X", market, "2026-12-23", until=376, have=have) is None


def test_raw_bars_keep_toss_labels(monkeypatch):
    monkeypatch.setattr(V, "PAUSE", 0)
    monkeypatch.setattr(toss, "_get_candles_page", pages("US", "2026-12-23", 7))
    v = V.raw_bars("AAPL")
    assert [x[0][11:16] for x in v] == ["09:29", "09:30", "09:31", "09:32", "09:33", "15:57", "15:58", "15:59", "16:00", "16:01", "16:02"]
    assert v[2] == ["2026-12-23T09:31:00-05:00", 0., 0., 1000.] and v[1][3] == 7 and v[8][3] == 100


def test_one_stock_at_a_time_then_never_again(env, monkeypatch):  # noqa: F811
    for m, names in (("US", ["NEW", "AAA"]), ("KR_ETF", ["000001.KS"])):
        R.save_universe(m, [dict(ticker=t, name=t, price=1.0, cap=9.0, turnover=9.0 - n, rank=n + 1) for n, t in enumerate(names)])
    monkeypatch.setattr(toss, "is_enabled", lambda: True)
    monkeypatch.setattr(R, "_download", lambda part, a, b: pd.concat({t: pd.DataFrame({"Volume": [200.0] * 4}, index=pd.to_datetime(["2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24"])) for t in part}, axis=1))
    monkeypatch.setattr(V, "toss_daily", lambda t: {"2026-12-23": 100.0, "2026-12-01": 1.0})
    monkeypatch.setattr(V, "raw_bars", lambda t: [["2026-12-23T09:31:00-05:00", 1., 2., 3.]])
    env["ai_cache"].put(V.OLD, None, "rule_data", {"done": "1", "rows": {"US": {"AAA": {"name": "가"}, "BBB": {"name": "나"}}}}, use_mem=False)      # 지난번에 잰 종목 그대로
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
    assert left == [6, 5, 4, 3, 2, 2, 1, 0] and miss
    z = V.report()
    assert z["state"] == "끝" and not z["errors"] and json.dumps(z)
    assert list(z["raw"])[2:] == ["AAPL", "MU", "TSLA"] and z["raw"]["MU"][0][3] == 3. and z["raw"]["day"] == "2026-12-23"
    assert [x["ticker"] for x in z["stocks"]["US"]] == ["AAA", "BBB"] and z["summary"]["US"]["days"] == ["2026-12-21", "2026-12-22", "2026-12-23"]
    assert z["summary"]["US"]["ratio"] == [.75, .75, .75] and z["summary"]["US"]["count"] == 6 and z["summary"]["US"]["first30"][0] == .2
    assert z["summary"]["US"]["ratio_toss_daily"][0] == 1.5 and z["summary"]["KR_ETF"]["days"][-1] == "2026-12-24"
    R._mem["volume_done"] = False
    assert not V.waiting()                                      # 다시 켜져도 다시 재지 않음
    R._mem.pop("volume_done", None)
