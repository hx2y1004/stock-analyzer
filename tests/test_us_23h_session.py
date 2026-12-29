"""미국 24시간(5일) 세션 판별 · 익일 거래일 경계 방어 단위 테스트 (네트워크 없음).

  1) us_market_session: 야간장(일 21:30 · 월 03:55) · 프리마켓(04:00) · 정규장(09:30) · 애프터마켓(16:00)
     · 20:00 부터 야간장(점검 없음) · 휴장(금 20:00 · 금 21:30 · 토 · 일 19:59) · 서머타임(7월) · 미국 휴장일 전날 밤 / 당일 밤
  2) us_session_window: 현재 구간 KST (동절기 · 서머타임)
  3) regular_session_close: 일 21:30 ET · 월 21:30 ET · 월 02:00 ET 에 일봉 끝에 다음 거래일 미완성 봉이 미리 붙어도
     직전 '끝난' 정규장 종가만 반환
  4) compute_pending_gap_preview (2단계, 읽기 전용): ok · 갭 과열(기대수익 35% 소진) · 손절가 이탈 · 손익비 미달 · 목표가 없는 추세 봇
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
        ("2026-12-07 20:00", "overnight"),     # 애프터마켓이 끝나는 20:00 에 바로 야간장 (점검 시간 없음)
        ("2026-12-07 20:30", "overnight"),
        ("2026-12-11 19:59", "afterhours"),
        ("2026-12-11 20:00", "closed"),        # 금요일 20:00 이후 주말 휴장
        ("2026-12-11 21:30", "closed"),
        ("2026-12-12 12:00", "closed"),        # 토요일
        ("2026-12-06 19:59", "closed"),        # 일요일 20:00 전
        ("2026-12-06 20:00", "overnight"),
    ]
    for s, want in cases:
        got = A.us_market_session(et(s))
        assert got == want, (s, got, want)


def test_us_market_session_dst_and_holidays():
    # 서머타임(7월): ET 기준 판정은 그대로
    assert A.us_market_session(et("2026-07-13 09:30")) == "regular"
    assert A.us_market_session(et("2026-07-12 21:30")) == "overnight"
    assert A.us_market_session(et("2026-07-13 20:00")) == "overnight"
    assert A.us_market_session(datetime(2026, 7, 13, 9, 0, tzinfo=ZoneInfo("Asia/Seoul"))) == "overnight"     # 서머타임 한국 9시 (일 20:00 ET)
    assert A.us_market_session(datetime(2026, 12, 8, 10, 0, tzinfo=ZoneInfo("Asia/Seoul"))) == "overnight"     # 겨울 한국 10시
    # UTC 로 넘겨도 같은 판정 (2026-07-13 13:30 UTC = 09:30 EDT)
    assert A.us_market_session(datetime(2026, 7, 13, 13, 30, tzinfo=ZoneInfo("UTC"))) == "regular"
    # 추수감사절(2026-11-26 목) 전날 밤 야간장 없음 · 당일 휴장 · 당일 밤은 다음 날(조기폐장) 소속 야간장
    assert A.us_market_session(et("2026-11-25 21:30")) == "closed"
    assert A.us_market_session(et("2026-11-25 20:30")) == "closed"
    assert A.us_market_session(et("2026-11-26 10:00")) == "closed"
    assert A.us_market_session(et("2026-11-26 19:59")) == "closed"
    assert A.us_market_session(et("2026-11-26 20:00")) == "overnight"
    # 조기폐장(13:00) 날은 13:00 부터 애프터마켓
    assert A.us_market_session(et("2026-11-27 12:59")) == "regular"
    assert A.us_market_session(et("2026-11-27 13:00")) == "afterhours"
    assert A.us_market_session(et("2026-11-27 20:00")) == "closed"           # 그날은 금요일


def test_us_session_window_kst():
    assert MH.us_session_window(et("2026-12-07 10:00")) == "23:30~06:00"     # 동절기 정규장
    assert MH.us_session_window(et("2026-07-13 10:00")) == "22:30~05:00"     # 서머타임 정규장
    assert MH.us_session_window(et("2026-12-06 21:30")) == "10:00~18:00"     # 야간장 (일 20:00 ~ 월 04:00 ET)
    assert MH.us_session_window(et("2026-12-07 03:00")) == "10:00~18:00"
    assert MH.us_session_window(et("2026-07-13 03:00")) == "09:00~17:00"     # 서머타임 야간장
    assert MH.us_session_window(et("2026-12-07 05:00")) == "18:00~23:30"     # 프리마켓
    assert MH.us_session_window(et("2026-12-07 17:00")) == "06:00~10:00"     # 애프터마켓
    assert MH.us_session_window(et("2026-12-07 20:30")) == "10:00~18:00"     # 애프터마켓 바로 뒤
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



# ── 2단계: 체결 대기(PENDING) 미국 신호 야간 · 프리마켓 갭 프리뷰 (읽기 전용) ──────────────────────
import bots.bot_engine as BE  # noqa: E402

def _cfg(key):
    """시드 전략 params (DB 없이) — 공격형 rr_min 1.8 · 갭 상한 6% · 기대수익 35%."""
    for s_ in list(BE.DEFAULT_STRATEGIES) + list(BE.RETIRED_STRATEGIES):
        if s_.get("key") == key:
            return s_["params"]
    raise AssertionError(f"시드 전략 {key} 없음")


def _sig(**kw):
    d = {"strategy": "aggressive_momentum", "status": "PENDING", "market": "US", "price_at_signal": 100.0,
         "entry_price": 100.0, "target_price": 110.0, "stop_price": 96.0, "rr": 2.5}
    d.update(kw)
    return d


def test_gap_preview_ok():
    g = BE.compute_pending_gap_preview(_sig(), 101.0, "overnight", _cfg("aggressive_momentum"))
    assert g["risk_flag"] == "ok" and g["label"] == "체결 조건 충족", g
    assert g["gap_pct"] == 1.0 and g["est_rr"] == 1.8 and g["session"] == "overnight", g     # (110-101)/(101-96)=1.8


def test_gap_preview_gap_guard_35pct():
    # 기대수익 10% 중 3.6% 를 갭으로 소진 (> 35%) — 상한 6% 안이어도 SKIPPED_GAP 경계
    g = BE.compute_pending_gap_preview(_sig(), 103.6, "premarket", _cfg("aggressive_momentum"))
    assert g["risk_flag"] == "gap_guard" and "35%" in (g["reason"] or ""), g
    # 같은 날 실제 체결 가드와 같은 판정인지 (bot_risk.gap_check 동일 기준)
    ok, _, _ = BE.bot_risk.gap_check(103.6, 100.0, 110.0, BE.bot_risk.entry_guard("aggressive_momentum", _cfg("aggressive_momentum")))
    assert ok is False


def test_gap_preview_below_stop():
    g = BE.compute_pending_gap_preview(_sig(), 95.5, "overnight", _cfg("aggressive_momentum"))
    assert g["risk_flag"] == "below_stop" and g["label"] == "손절가 이탈 경계" and g["est_rr"] is None, g


def test_gap_preview_low_rr():
    # 목표 106 · 손절 96: 시가 102 → 손익비 (106-102)/(102-96)=0.67 < 1.5, 갭 2% 는 기대수익 6% 의 35%(2.1%) 미만
    # (v2 PR 3: 공격형(AI)은 B4 — 목표가 없음 · rr_min 0 이라 손익비 경계는 목표가가 있는 전략(은퇴한 안정형 남은 신호)만)
    g = BE.compute_pending_gap_preview(_sig(target_price=106.0), 102.0, "overnight", _cfg("conservative_value"))
    assert g["risk_flag"] == "low_rr" and g["est_rr"] == 0.67, g


def test_gap_preview_trend_long_no_target():
    # 📈 중장기 추세: 목표가 없음 → 예상 손익비 없음 · 손익비 취소도 없음 (갭 상한 6% 만)
    sig = _sig(strategy="trend_long", target_price=None, stop_price=93.0, rr=None)
    g = BE.compute_pending_gap_preview(sig, 104.0, "overnight", _cfg("trend_long"))
    assert g["risk_flag"] == "ok" and g["est_rr"] is None, g
    g = BE.compute_pending_gap_preview(sig, 107.0, "premarket", _cfg("trend_long"))
    assert g["risk_flag"] == "gap_guard", g
    # 입력이 없으면 None (외부 호출 · 예외 없음)
    assert BE.compute_pending_gap_preview(sig, None, "overnight", _cfg("trend_long")) is None


def test_night_check_reads_the_last_night():
    """/api/debug/toss?night=1 — 가장 최근 주간거래의 1분봉 · 체결만 센다"""
    import pytest
    with pytest.MonkeyPatch.context() as m:
        _night_check(m)


def _night_check(monkeypatch):
    T, asked = A.toss_api, []
    bar = lambda s: {"timestamp": s, "volume": "10"}

    def page(sym, count=200, before=None, interval="1d", **kw):
        asked.append((interval, before))
        return [bar(before), bar("2026-12-14T15:00:00+09:00"), bar("2026-12-01T00:00:00+09:00")], None
    monkeypatch.setattr(T, "_get_candles_page", page)
    monkeypatch.setattr(T, "_headers", lambda *a: {})
    monkeypatch.setattr(T, "_req", lambda *a, **k: type("R", (), {"json": lambda self: {"result": {"today": 1}}})())
    monkeypatch.setattr(T, "get_trades", lambda t, **k: [{"timestamp": "2026-12-14T15:00:01+09:00"}, {"timestamp": "2026-12-12T07:00:00+09:00"}])
    r = T.night_check(["AAPL"], now=et("2026-12-14 12:00"))
    assert r["night"] == ["2026-12-13T20:00:00-05:00", "2026-12-14T04:00:00-05:00"] and r["calendar"] == {"today": 1}
    z = r["tickers"]["AAPL"]
    assert z["night_minutes"]["bars"] == 2 and z["night_minutes"]["volume"] == 20 and z["evening_minutes"]["bars"] == 1
    assert z["trades"]["count"] == 2 and z["trades"]["in_night"] == 1
    assert asked == [("1m", "2026-12-14T04:00:00-05:00"), ("1m", "2026-12-13T20:00:00-05:00")]
    for now, night in (("2026-12-14 20:30", "2026-12-14T20:00"), ("2026-12-12 12:00", "2026-12-10T20:00"), ("2026-12-13 19:00", "2026-12-10T20:00"), ("2026-12-13 21:00", "2026-12-13T20:00")):
        assert T.night_check([], now=et(now))["night"][0].startswith(night), now


if __name__ == "__main__":
    n = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            n += 1
            print("ok", name)
    print(f"{n} passed")
