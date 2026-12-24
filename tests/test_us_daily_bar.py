"""미국 일봉: 개장 전 장외 체결로 미리 붙은 봉 제외 · 조기 폐장일 정규장 종가 (네트워크 없음).

배경: 2026-12-24 프리마켓에 MSFT 상단은 +0.28%(12/23 종가)인데 차트 마지막 봉은 12/24 · +0.68% · 거래량 7.6만이었다.
실행:  python -m pytest tests/test_us_daily_bar.py -q
"""
import os
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for k in ("BOT_SCHEDULER", "SECTORMAP_SCHEDULER", "SCREENER_SCHEDULER", "TRENDS_SCHEDULER"):
    os.environ.setdefault(k, "0")
os.environ.setdefault("DISCLOSURES_ENABLED", "0")
os.environ.setdefault("FLASK_SECRET_KEY", "test-only-key")

import app as A
import market.market_hours as MH
import services.toss_api as T

NY, KST = ZoneInfo("America/New_York"), ZoneInfo("Asia/Seoul")


def at(s, tz=NY):
    return datetime.fromisoformat(s).replace(tzinfo=tz)


@pytest.mark.parametrize("market,now,want", [
    ("US", "2026-12-23 21:30", "2026-12-23"),        # 야간장
    ("US", "2026-12-24 05:00", "2026-12-23"),        # 프리마켓
    ("US", "2026-12-24 09:29", "2026-12-23"),
    ("US", "2026-12-24 09:30", "2026-12-24"),        # 개장
    ("US", "2026-12-24 17:00", "2026-12-24"),
    ("US", "2026-12-25 12:00", "2026-12-24"),        # 성탄절
    ("US", "2026-12-27 21:30", "2026-12-24"),        # 일요일 밤 야간장
    ("KR", "2026-11-19 09:30", "2026-11-18"),        # 수능일 10시 개장
    ("KR", "2026-11-19 10:00", "2026-11-19"),
])
def test_last_started_day(market, now, want):
    assert str(MH.last_started_day(market, at(now, NY if market == "US" else KST))) == want


def test_last_started_day_uses_market_time():
    assert str(MH.last_started_day("US", at("2026-12-24 18:49", KST))) == "2026-12-23"       # 뉴욕 04:49
    assert str(MH.last_started_day("US", at("2026-12-25 01:00", KST))) == "2026-12-24"       # 뉴욕 11:00


def _bars(end, n=700, tz="America/New_York"):
    days = pd.bdate_range(end=end, periods=n)
    df = pd.DataFrame([[100, 110, 90, 105, 1000]] * n, columns=["Open", "High", "Low", "Close", "Volume"], dtype=float,
                      index=pd.DatetimeIndex(days).tz_localize("America/New_York").tz_convert(tz))
    df.iloc[-1] = [120, 130, 119, 125, 7]            # 장외 체결만으로 생긴 봉
    return df


@pytest.fixture
def toss(monkeypatch):
    def set_(df, now):
        real = MH.last_started_day
        monkeypatch.setattr(T, "is_enabled", lambda: True)
        monkeypatch.setattr(T, "_get_daily_df", lambda sym, need: df)
        monkeypatch.setattr(A.market_hours, "last_started_day", lambda m, _now=None: real(m, now))
    yield set_


@pytest.mark.parametrize("tz", ["America/New_York", "UTC"])
def test_premade_bar_is_dropped(toss, tz):
    df = _bars("2026-12-24", tz=tz)
    keep = df.copy()
    toss(df, at("2026-12-24 04:49"))
    d, src = A._get_price_df("MSFT", "1d", 300)
    assert src == "toss" and str(d.index[-1].date()) == "2026-12-23" and set(d["Close"]) == {105.0}
    w, _ = A._get_price_df("MSFT", "1wk", 40)
    assert w["Close"].iloc[-1] == 105 and w["High"].iloc[-1] == 110 and w["Volume"].iloc[-1] == 3000        # 월~수 3일
    m, _ = A._get_price_df("MSFT", "1mo", 10)
    assert m["High"].iloc[-1] == 110
    pd.testing.assert_frame_equal(df, keep)      # 60초 캐시 원본은 그대로


def test_todays_bar_stays_after_open(toss):
    df = _bars("2026-12-24")
    for now in ("2026-12-24 09:30", "2026-12-24 13:30", "2026-12-24 21:00", "2026-12-26 12:00"):
        toss(df, at(now))
        d, _ = A._get_price_df("MSFT", "1d", 300)
        assert d is df and d["Close"].iloc[-1] == 125, now


def test_nothing_from_toss_falls_back(toss, monkeypatch):
    toss(None, at("2026-12-24 04:49"))
    y = _bars("2026-12-23")

    class Y:
        def __init__(self, t): pass
        def history(self, **k): return y
    monkeypatch.setattr(A.yf, "Ticker", Y)
    d, src = A._get_price_df("MSFT", "1d", 300)
    assert src == "yfinance" and d is y


def test_early_close_day_regular_close():
    """13:00 ET 조기 폐장 뒤 16:00 전에도 오늘 종가가 정규장 종가다."""
    idx = pd.DatetimeIndex(["2026-12-22", "2026-12-23", "2026-12-24"]).tz_localize("America/New_York")
    df = pd.DataFrame({"Close": [458.91, 460.21, 465.0]}, index=idx)
    f = lambda now: A.regular_session_close(df, False, False, now=pd.Timestamp(now, tz="America/New_York"))[:3]
    assert f("2026-12-24 13:30") == (465.0, 460.21, False)
    assert f("2026-12-24 16:30") == (465.0, 460.21, False)
    assert f("2026-12-24 05:00") == (460.21, 458.91, True)
    assert f("2026-12-25 12:00") == (465.0, 460.21, False)
    # 평일은 16:00 마감, 한국은 15:30 (수능일 16:30)
    g = lambda kr, s: str(A.last_regular_session_date(kr, pd.Timestamp(s, tz="Asia/Seoul" if kr else "America/New_York")))
    assert g(False, "2026-12-23 15:59") == "2026-12-22" and g(False, "2026-12-23 16:00") == "2026-12-23"
    assert g(True, "2026-12-24 15:29") == "2026-12-23" and g(True, "2026-12-24 15:30") == "2026-12-24"
    assert g(True, "2026-11-19 16:00") == "2026-11-18" and g(True, "2026-11-19 16:30") == "2026-11-19"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
