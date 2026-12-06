"""미국 23시간(23/5) 세션 판별 · 익일 거래일 경계 방어 단위 테스트 (네트워크 없음).

  1) us_market_session: 야간장(일 21:30 · 월 03:55) · 프리마켓(04:00) · 정규장(09:30) · 애프터마켓(16:00)
     · 점검(월 20:30) · 휴장(금 20:30 · 금 21:30 · 토 · 일 20:59) · 서머타임(7월) · 미국 휴장일 전날 밤 / 당일 밤
  2) us_session_window: 현재 구간 KST (동절기 · 서머타임)
  3) regular_session_close: 일 21:30 ET · 월 21:30 ET · 월 02:00 ET 에 일봉 끝에 다음 거래일 미완성 봉이 미리 붙어도
     직전 '끝난' 정규장 종가만 반환
실행:  python tests/test_us_23h_session.py      (저장소 루트에서 · pytest 도 가능)
"""
import os
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("BOT_SCHEDULER", "0")
os.environ.setdefault("SECTORMAP_SCHEDULER", "0")
os.environ.setdefault("SCREENER_SCHEDULER", "0")
os.environ.setdefault("TRENDS_SCHEDULER", "0")
os.environ.setdefault("DISCLOSURES_ENABLED", "0")

import app as A  # noqa: E402
import market.market_hours as MH  # noqa: E402

ET = ZoneInfo("America/New_York")


def et(s):
    return datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=ET)


def test_us_market_session_winter():
    # 2026-12-06 (일) = 23/5 시행일, 12-07 (월), 12-11 (금)
    cases = [
        ("2026-12-06 21:30", "overnight"),     # 일요일 밤 → 월요일 거래일 소속 야간장
        ("2026-12-07 03:55", "overnight"),
        ("2026-12-07 04:00", "premarket"),
        ("2026-12-07 09:29", "premarket"),
        ("2026-12-07 09:30", "regular"),
        ("2026-12-07 15:59", "regular"),
        ("2026-12-07 16:00", "afterhours"),
        ("2026-12-07 19:59", "afterhours"),
        ("2026-12-07 20:30", "maintenance"),   # 월~목 20:00~21:00 점검
        ("2026-12-07 21:00", "overnight"),
        ("2026-12-11 20:30", "closed"),        # 금요일 20:00 이후 주말 휴장
        ("2026-12-11 21:30", "closed"),
        ("2026-12-12 12:00", "closed"),        # 토요일
        ("2026-12-06 20:59", "closed"),        # 일요일 21:00 전
    ]
    for s, want in cases:
        got = A.us_market_session(et(s))
        assert got == want, (s, got, want)


def test_us_market_session_dst_and_holidays():
    # 서머타임(7월): ET 기준 판정은 그대로
    assert A.us_market_session(et("2026-07-13 09:30")) == "regular"
    assert A.us_market_session(et("2026-07-12 21:30")) == "overnight"
    assert A.us_market_session(et("2026-07-13 20:30")) == "maintenance"
    # UTC 로 넘겨도 같은 판정 (2026-07-13 13:30 UTC = 09:30 EDT)
    assert A.us_market_session(datetime(2026, 7, 13, 13, 30, tzinfo=ZoneInfo("UTC"))) == "regular"
    # 추수감사절(2026-11-26 목) 전날 밤 야간장 없음 · 당일 휴장 · 당일 밤은 다음 날(조기폐장) 소속 야간장
    assert A.us_market_session(et("2026-11-25 21:30")) == "closed"
    assert A.us_market_session(et("2026-11-25 20:30")) == "closed"
    assert A.us_market_session(et("2026-11-26 10:00")) == "closed"
    assert A.us_market_session(et("2026-11-26 21:30")) == "overnight"
    # 조기폐장(13:00) 날은 13:00 부터 애프터마켓
    assert A.us_market_session(et("2026-11-27 12:59")) == "regular"
    assert A.us_market_session(et("2026-11-27 13:00")) == "afterhours"


def test_us_session_window_kst():
    assert MH.us_session_window(et("2026-12-07 10:00")) == "23:30~06:00"     # 동절기 정규장
    assert MH.us_session_window(et("2026-07-13 10:00")) == "22:30~05:00"     # 서머타임 정규장
    assert MH.us_session_window(et("2026-12-06 21:30")) == "11:00~18:00"     # 야간장 (일 21:00 ~ 월 04:00 ET)
    assert MH.us_session_window(et("2026-12-07 03:00")) == "11:00~18:00"
    assert MH.us_session_window(et("2026-12-07 05:00")) == "18:00~23:30"     # 프리마켓
    assert MH.us_session_window(et("2026-12-07 17:00")) == "06:00~10:00"     # 애프터마켓
    assert MH.us_session_window(et("2026-12-07 20:30")) == "10:00~11:00"     # 점검
    assert MH.us_session_window(et("2026-12-12 12:00")) is None              # 휴장


def _daily(rows):
    idx = pd.DatetimeIndex([pd.Timestamp(d, tz="America/New_York") for d, _ in rows])
    return pd.DataFrame({"Close": [c for _, c in rows]}, index=idx)


def test_regular_session_close_ignores_next_day_bar():
    # 일요일 21:30 ET: 금요일(12/4)이 마지막 끝난 정규장. 야간 체결로 월요일(12/7) 봉이 미리 붙어 있음
    df = _daily([("2026-12-03", 100.0), ("2026-12-04", 101.0), ("2026-12-07", 103.5)])
    rc, prev, ext, ts = A.regular_session_close(df, False, False, now=pd.Timestamp("2026-12-06 21:30", tz="America/New_York"))
    assert (rc, prev, ext) == (101.0, 100.0, True), (rc, prev, ext)
    assert ts.date().isoformat() == "2026-12-04"

    # 월요일 21:30 ET: 월요일(12/7) 정규장이 끝났고, 야간 체결로 화요일(12/8) 봉이 미리 붙어 있음
    df = _daily([("2026-12-04", 101.0), ("2026-12-07", 102.0), ("2026-12-08", 104.2)])
    rc, prev, ext, ts = A.regular_session_close(df, False, False, now=pd.Timestamp("2026-12-07 21:30", tz="America/New_York"))
    assert (rc, prev, ext) == (102.0, 101.0, True), (rc, prev, ext)
    assert ts.date().isoformat() == "2026-12-07"

    # 월요일 02:00 ET (야간장 중): 아직 월요일 정규장 전 → 금요일 종가
    df = _daily([("2026-12-03", 100.0), ("2026-12-04", 101.0), ("2026-12-07", 99.8)])
    rc, prev, ext, _ = A.regular_session_close(df, False, False, now=pd.Timestamp("2026-12-07 02:00", tz="America/New_York"))
    assert (rc, prev, ext) == (101.0, 100.0, True), (rc, prev, ext)

    # 미완성 봉이 없으면 마지막 봉 그대로 (시간외 아님)
    df = _daily([("2026-12-03", 100.0), ("2026-12-04", 101.0)])
    rc, prev, ext, _ = A.regular_session_close(df, False, False, now=pd.Timestamp("2026-12-06 21:30", tz="America/New_York"))
    assert (rc, prev, ext) == (101.0, 100.0, False), (rc, prev, ext)


def test_us_session_fields():
    assert A._us_session_fields("005930.KS") == {"us_session": None, "us_session_kst": None}
    f = A._us_session_fields("AAPL")
    assert f["us_session"] in MH.US_SESSIONS


if __name__ == "__main__":
    n = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            n += 1
            print("ok", name)
    print(f"{n} passed")
