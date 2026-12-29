"""sa-v235 한·미 장외시세 통합 표시 (시안 D) — 세션 판정 · 네이버 파싱 · 체결 근거 검증 · 확정 정규장 종가 · 캐시 세션 무효화 ·
/api/realtime-price (네트워크 없음: requests · yfinance · 토스 · 시각을 모두 가짜로 바꿈).

실행:  python -m pytest tests/test_ext_market.py -q     (저장소 루트에서)
"""
import ast
import hashlib
import json
import math
import os
import sys
from datetime import datetime, date
from zoneinfo import ZoneInfo

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for k in ("BOT_SCHEDULER", "SECTORMAP_SCHEDULER", "SCREENER_SCHEDULER", "TRENDS_SCHEDULER"):
    os.environ.setdefault(k, "0")
os.environ.setdefault("DISCLOSURES_ENABLED", "0")
os.environ.setdefault("FLASK_SECRET_KEY", "test-only-key")

import pandas as pd

import app as A
import market.market_hours as M
from models import db, User

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KST = ZoneInfo("Asia/Seoul")
ET = ZoneInfo("America/New_York")


def kst(s):
    return datetime.fromisoformat(s).replace(tzinfo=KST)


def et(s):
    return datetime.fromisoformat(s).replace(tzinfo=ET)


@pytest.fixture(autouse=True)
def _clear():
    A._NAVER_RT_CACHE.clear()
    A._KR_REG_CLOSE_CACHE.clear()
    yield
    A._NAVER_RT_CACHE.clear()
    A._KR_REG_CLOSE_CACHE.clear()


# ── 1) 세션 판정 ───────────────────────────────────────────────────────────────
def test_kr_session_weekday_boundaries():
    cases = {"07:59": "closed", "08:00": "premarket", "08:49": "premarket", "08:50": "closed", "08:59": "closed",
             "09:00": "regular", "15:29": "regular", "15:30": "closed", "15:39": "closed", "15:40": "afterhours",
             "19:59": "afterhours", "20:00": "closed", "23:30": "closed"}
    for hm, want in cases.items():
        assert M.kr_session(kst(f"2026-12-14 {hm}")) == want, hm
    assert M.kr_session_window(kst("2026-12-14 08:10")) == "08:00~08:50"
    assert M.kr_session_window(kst("2026-12-14 10:00")) == "09:00~15:30"
    assert M.kr_session_window(kst("2026-12-14 18:00")) == "15:40~20:00"
    assert M.kr_session_window(kst("2026-12-14 21:00")) is None
    assert M.session_start_dt("KR", kst("2026-12-14 08:10")) == kst("2026-12-14 08:00")
    assert M.session_start_dt("KR", kst("2026-12-14 18:00")) == kst("2026-12-14 15:40")
    assert M.session_start_dt("KR", kst("2026-12-14 10:00")) is None
    assert M.kr_krx_after_start_dt(kst("2026-12-14 15:45")) == kst("2026-12-14 16:00")
    # 다음 전환 (2시간 안만)
    assert M.next_session_info("KR", kst("2026-12-14 07:00")) == ("2026-12-14T08:00:00+09:00", 3600)
    assert M.next_session_info("KR", kst("2026-12-14 08:55")) == ("2026-12-14T09:00:00+09:00", 300)
    assert M.next_session_info("KR", kst("2026-12-14 15:35")) == ("2026-12-14T15:40:00+09:00", 300)
    assert M.next_session_info("KR", kst("2026-12-14 15:45")) == ("2026-12-14T16:00:00+09:00", 900)
    for hm in ("16:00", "17:30", "19:59", "20:00", "22:00"):
        assert M.next_session_info("KR", kst(f"2026-12-14 {hm}")) == (None, None), hm
    assert M.next_session_info("KR", kst("2026-12-14 05:00")) == (None, None)        # 3시간 뒤 → 알려 주지 않음
    sec = M.next_session_info("KR", kst("2026-12-14 07:59:30"))[1]
    assert sec == 30


def test_kr_session_late_open_and_holidays():
    # 수능일 2026-11-19: 10:00 ~ 16:30, 장전 표시 없음, 애프터 16:40~20:00, KRX 시간외 단일가 17:00
    d = "2026-11-19"
    assert M.kr_session(kst(f"{d} 08:30")) == "closed"
    assert M.next_session_info("KR", kst(f"{d} 08:30")) == (f"{d}T10:00:00+09:00", 5400)
    assert M.kr_session(kst(f"{d} 16:35")) == "closed"
    assert M.kr_session(kst(f"{d} 16:40")) == "afterhours"
    assert M.kr_session_window(kst(f"{d} 17:00")) == "16:40~20:00"
    assert M.kr_krx_after_start_dt(kst(f"{d} 16:45")) == kst(f"{d} 17:00")
    assert M.next_session_info("KR", kst(f"{d} 16:45")) == (f"{d}T17:00:00+09:00", 900)
    assert M.next_session_info("KR", kst(f"{d} 17:10")) == (None, None)
    # 연초 2027-01-04: 10:00 개장
    assert M.kr_session(kst("2027-01-04 08:30")) == "closed"
    assert M.next_session_info("KR", kst("2027-01-04 08:30")) == ("2027-01-04T10:00:00+09:00", 5400)
    # 공휴일 · 연말 휴장
    for d in ("2026-12-25", "2026-12-31"):
        for hm in ("08:30", "10:00", "18:00"):
            assert M.kr_session(kst(f"{d} {hm}")) == "closed"
            assert M.next_session_info("KR", kst(f"{d} {hm}")) == (None, None)
        assert M.kr_krx_after_start_dt(kst(f"{d} 18:00")) is None
        assert M.session_start_dt("KR", kst(f"{d} 18:00")) is None


def test_us_bounds_and_next_session():
    # 자정 이후 야간장 → 시작은 전날 20:00 ET
    assert M.session_start_dt("US", et("2026-12-15 01:30")) == et("2026-12-14 20:00")
    assert M.session_start_dt("US", et("2026-12-14 17:00")) == et("2026-12-14 16:00")
    assert M.session_start_dt("US", et("2026-12-14 05:00")) == et("2026-12-14 04:00")
    assert M.next_session_info("US", et("2026-12-14 20:30")) == (None, None)                          # 애프터마켓 바로 뒤 야간장
    assert M.next_session_info("US", et("2026-12-13 19:30")) == ("2026-12-13T20:00:00-05:00", 1800)   # 일요일
    assert M.next_session_info("US", et("2026-12-11 20:30")) == (None, None)                          # 금요일
    assert M.next_session_info("US", et("2026-11-25 20:30")) == (None, None)                          # 추수감사절 전날
    assert M.next_session_info("US", et("2026-12-15 01:30")) == (None, None)                          # 야간장 중
    # us_session_window 는 공용 헬퍼로 바뀌었지만 결과는 같아야 함
    assert M.us_session_window(et("2026-12-15 01:30")) == "10:00~18:00"
    assert M.us_session_window(et("2026-12-14 05:00")) == "18:00~23:30"
    assert M.us_session_window(et("2026-12-14 17:00")) == "06:00~10:00"
    assert M.us_session_window(et("2026-12-14 20:30")) == "10:00~18:00"
    assert M.us_session_window(et("2026-12-12 12:00")) is None


# ── 2) 네이버 파싱 ─────────────────────────────────────────────────────────────
class FakeResp:
    def __init__(self, payload, status=200):
        self._p, self.status_code = payload, status

    def json(self):
        return self._p


def _naver(monkeypatch, payload):
    monkeypatch.setattr(A.requests, "get", lambda *a, **k: FakeResp(payload))


def _om(price, diff, name="RISING", ratio="0.10", status="OPEN", at="2026-12-14T19:00:40.664+09:00"):
    return {"tradingSessionType": "AFTER_MARKET", "overMarketStatus": status, "overPrice": price,
            "compareToPreviousClosePrice": diff, "compareToPreviousPrice": {"name": name},
            "fluctuationsRatio": ratio, "localTradedAt": at}


def test_naver_parse_samsung_up_down(monkeypatch):
    base = {"closePrice": "176,000", "compareToPreviousClosePrice": "100", "marketStatus": "OPEN",
            "marketSessionType": "afterMarket", "localTradedAt": "2026-12-14T19:00:50+09:00"}
    _naver(monkeypatch, {"datas": [dict(base, overMarketPriceInfo=_om("176,400", "500", ratio="0.28"))]})
    r = A.fetch_naver_realtime_price("005930")
    assert r["current_price"] == 176000 and r["previous_close"] == 175900 and r["market_status"] == "OPEN"
    assert r["source"] == "naver" and r["market_session_type"] == "afterMarket"
    assert r["local_traded_at"].startswith("2026-12-14T19:00")
    om = r["over_market"]
    assert om["price"] == 176400 and om["change"] == 500 and om["base_price"] == 175900 and om["change_pct"] == 0.28
    assert om["status"] == "OPEN" and om["session_type"] == "AFTER_MARKET"
    # 하락 (부호 있음 · 부호 없이 와도 FALLING 이면 음수)
    for diff, ratio in (("-200", "-0.11"), ("200", "0.11")):
        A._NAVER_RT_CACHE.clear()
        _naver(monkeypatch, {"datas": [dict(base, overMarketPriceInfo=_om("175,700", diff, "FALLING", ratio))]})
        om = A.fetch_naver_realtime_price("005930")["over_market"]
        assert om["change"] == -200 and om["change_pct"] == -0.11 and om["base_price"] == 175900


def test_naver_parse_smallcap_etf_legacy_missing(monkeypatch):
    _naver(monkeypatch, {"datas": [{"closePrice": "32,050", "compareToPreviousClosePrice": "1,700", "marketStatus": "OPEN",
                                    "marketSessionType": "afterMarket", "localTradedAt": "2026-12-14T19:00:53+09:00",
                                    "overMarketPriceInfo": None}]})
    r = A.fetch_naver_realtime_price("035720")
    assert r["over_market"] is None and r["market_session_type"] == "afterMarket" and r["previous_close"] == 30350
    A._NAVER_RT_CACHE.clear()
    _naver(monkeypatch, {"datas": [{"closePrice": "79,655", "compareToPreviousClosePrice": "770", "marketStatus": "CLOSE",
                                    "marketSessionType": "regularMarket", "localTradedAt": "2026-12-14T15:30:00+09:00"}]})
    r = A.fetch_naver_realtime_price("069500")
    assert r["market_status"] == "CLOSE" and r["over_market"] is None and r["market_session_type"] == "regularMarket"
    A._NAVER_RT_CACHE.clear()
    _naver(monkeypatch, {"result": {"areas": [{"datas": [{"nv": 70000, "pcv": 69000, "ms": "CLOSE"}]}]}})
    r = A.fetch_naver_realtime_price("000001")
    assert r["current_price"] == 70000 and r["previous_close"] == 69000 and r["market_status"] == "CLOSE"
    assert r["market_session_type"] is None and r["local_traded_at"] is None and r["over_market"] is None
    assert set(r) >= {"current_price", "previous_close", "market_status", "source"}
    A._NAVER_RT_CACHE.clear()
    _naver(monkeypatch, {"datas": [{"closePrice": "1,000"}]})
    r = A.fetch_naver_realtime_price("000002")
    assert r["current_price"] == 1000 and r["previous_close"] is None and r["over_market"] is None
    A._NAVER_RT_CACHE.clear()
    _naver(monkeypatch, {"datas": [{"closePrice": "1,000", "overMarketPriceInfo": {"overPrice": None}}]})
    assert A.fetch_naver_realtime_price("000003")["over_market"] is None
    A._NAVER_RT_CACHE.clear()
    _naver(monkeypatch, {"datas": [{"marketStatus": "OPEN"}]})
    assert A.fetch_naver_realtime_price("000004") is None


def test_parse_ts():
    assert A._parse_ts("2026-12-14T19:00:40.664864+09:00", A.KST) == kst("2026-12-14 19:00:40.664864")
    assert A._parse_ts("2026-12-14T19:00:40", A.KST) == kst("2026-12-14 19:00:40")
    assert A._parse_ts("2026-12-14T10:00:00Z", A.KST) == kst("2026-12-14 19:00")
    ep = kst("2026-12-14 19:00").timestamp()
    assert A._parse_ts(ep, A.KST) == kst("2026-12-14 19:00")
    assert A._parse_ts(int(ep * 1000), A.KST) == kst("2026-12-14 19:00")
    assert A._parse_ts(str(int(ep * 1000)), A.KST) == kst("2026-12-14 19:00")
    for bad in (None, "", "abc", "2026-13-45", float("nan"), -5, True):
        assert A._parse_ts(bad, A.KST) is None


# ── 3) 체결 근거 · build_ext_market ────────────────────────────────────────────
def _nv(**kw):
    d = {"current_price": 176000.0, "previous_close": 175900.0, "market_status": "OPEN", "source": "naver",
         "market_session_type": "afterMarket", "local_traded_at": "2026-12-14T19:00:50+09:00", "over_market": None}
    d.update(kw)
    return d


def _om_dict(price=176400.0, at="2026-12-14T19:00:40+09:00", status="OPEN", base=175900.0):
    return {"price": price, "change": price - base, "change_pct": 0.28, "base_price": base, "status": status,
            "session_type": "AFTER_MARKET", "traded_at": at}


def test_ext_quote_kr_nxt_and_krx(monkeypatch):
    cur = {}
    monkeypatch.setattr(A, "fetch_naver_realtime_price", lambda code: cur["nv"])
    now = kst("2026-12-14 19:00:55")
    cur["nv"] = _nv(over_market=_om_dict())
    q = A._ext_quote("005930.KS", now=now)
    assert q == {"price": 176400.0, "as_of": "2026-12-14T19:00:40+09:00", "source": "naver_nxt", "session": "afterhours"}
    # 전날 체결 · 파싱 실패 traded_at → NXT 차단 (KRX 시간외도 전날 체결이면 차단)
    cur["nv"] = _nv(over_market=_om_dict(at="2026-12-11T19:59:00+09:00"), local_traded_at="2026-12-11T18:00:00+09:00")
    assert A._ext_quote("005930.KS", now=now) is None
    cur["nv"] = _nv(over_market=_om_dict(at="garbage"), local_traded_at="garbage")
    assert A._ext_quote("005930.KS", now=now) is None
    cur["nv"] = _nv(over_market=_om_dict(status="CLOSE"), market_status="CLOSE")
    assert A._ext_quote("005930.KS", now=now) is None
    # KRX 시간외 단일가: 15:45 차단 / 16:05 허용 (NXT 없음)
    cur["nv"] = _nv(local_traded_at="2026-12-14T15:44:00+09:00")
    assert A._ext_quote("035720.KS", now=kst("2026-12-14 15:45")) is None
    cur["nv"] = _nv(local_traded_at="2026-12-14T16:04:00+09:00")
    q = A._ext_quote("035720.KS", now=kst("2026-12-14 16:05"))
    assert q["source"] == "naver_krx" and q["price"] == 176000.0
    cur["nv"] = _nv(local_traded_at="2026-12-14T16:04:00+09:00", market_session_type="regularMarket")
    assert A._ext_quote("035720.KS", now=kst("2026-12-14 16:05")) is None
    # 프리마켓 NXT
    cur["nv"] = _nv(over_market=_om_dict(price=177000.0, at="2026-12-14T08:20:00+09:00"), market_session_type="preMarket")
    q = A._ext_quote("005930.KS", now=kst("2026-12-14 08:21"))
    assert q["source"] == "naver_nxt" and q["session"] == "premarket"
    cur["nv"] = _nv(over_market=_om_dict(price=177000.0, at="2026-12-14T07:59:00+09:00"))
    assert A._ext_quote("005930.KS", now=kst("2026-12-14 08:21")) is None
    # 정규장 · 마감 · 휴장은 조회하지 않음
    cur["nv"] = None
    for t in ("2026-12-14 10:00", "2026-12-14 15:35", "2026-12-14 20:10", "2026-12-25 18:00"):
        assert A._ext_quote("005930.KS", now=kst(t)) is None


def test_ext_quote_us(monkeypatch):
    px = {}
    monkeypatch.setattr(A.toss_api, "get_prices_cached", lambda tickers, ttl=3: {"NVDA": px} if px else {})
    now = et("2026-12-14 17:00")                              # 애프터마켓 (시작 16:00 ET)
    px.update(price=101.0, timestamp=None)
    assert A._ext_quote("NVDA", now=now) is None                       # ref · timestamp 둘 다 없음
    assert A._ext_quote("NVDA", now=now, regular_close=101.02) is None  # 0.05% 미만
    q = A._ext_quote("NVDA", now=now, regular_close=100.0)
    assert q["price"] == 101.0 and q["source"] == "toss" and q["session"] == "afterhours"
    px.update(timestamp="2026-12-14T15:59:00-05:00")
    assert A._ext_quote("NVDA", now=now, regular_close=100.0) is None   # 세션 시작 전 체결
    px.update(timestamp="2026-12-14T16:30:00-05:00")
    assert A._ext_quote("NVDA", now=now)["as_of"] == "2026-12-14T16:30:00-05:00"
    px.update(timestamp="not-a-date")
    assert A._ext_quote("NVDA", now=now, regular_close=100.0) is None
    px.update(timestamp="2026-12-14T21:30:00-05:00")
    assert A._ext_quote("NVDA", now=et("2026-12-15 01:30"))["session"] == "overnight"
    assert A._ext_quote("NVDA", now=et("2026-12-14 12:00"), regular_close=100.0) is None    # 정규장
    px.update(timestamp="2026-12-14T20:10:00-05:00")
    assert A._ext_quote("NVDA", now=et("2026-12-14 20:30"))["session"] == "overnight"       # 20:00 부터 야간장
    px.update(timestamp="2026-12-14T19:59:00-05:00")
    assert A._ext_quote("NVDA", now=et("2026-12-14 20:30")) is None                         # 애프터마켓 체결은 쓰지 않음
    assert A._ext_quote("NVDA", now=et("2026-12-11 20:30"), regular_close=100.0) is None    # 금요일 밤 휴장


def test_build_ext_market():
    # 한국 · 미국 모두 정규장 대비 (base = regular_close, sa-v278)
    q = {"price": 176400.0, "as_of": "x", "source": "naver_nxt", "session": "afterhours"}
    m = A.build_ext_market(True, False, "afterhours", q, 175500.0, 176400.0, True)
    assert m["is_live"] and m["label"] == "애프터마켓" and m["base_label"] == "정규장 대비" and m["base_price"] == 175500.0
    assert m["change"] == 900 and m["change_pct"] == round(900 / 175500 * 100, 2) and m["source"] == "naver_nxt"
    m = A.build_ext_market(True, False, "afterhours", dict(q, price=175500.0), 175500.0, 175500.0, True)
    assert m["change"] == 0 and m["change_pct"] == 0                                          # 정규장 종가와 같은 체결가
    assert A.build_ext_market(True, True, "afterhours", q, 1, 1, True) is None            # 정규장
    assert A.build_ext_market(True, False, "afterhours", None, 175500.0, 175500.0, False) is None
    uq = {"price": 101.0, "as_of": None, "source": "toss", "session": "overnight"}
    m = A.build_ext_market(False, False, "overnight", uq, 100.0, 101.0, True)
    assert m["label"] == "야간장" and m["base_label"] == "정규장 대비" and m["base_price"] == 100.0 and m["change_pct"] == 1.0
    # 마감(closed) · 점검: 시간외 체결가가 남아 있을 때만 '시간외 마감'
    m = A.build_ext_market(True, False, "closed", None, 175500.0, 176400.0, True)
    assert m["label"] == "시간외 마감" and not m["is_live"] and m["base_label"] == "정규장 대비" and m["base_price"] == 175500.0
    m = A.build_ext_market(False, False, "maintenance", None, 100.0, 100.5, True)
    assert m["label"] == "시간외 마감" and m["base_label"] == "정규장 대비" and m["base_price"] == 100.0
    assert A.build_ext_market(True, False, "closed", None, 175500.0, 176400.0, False) is None
    assert A.build_ext_market(True, False, "closed", None, 175500.0, 175500.0, True) is None
    assert A.build_ext_market(False, False, "closed", None, 100.0, 100.004, True) is None   # 0.05% 미만


# ── 4) 확정 정규장 종가 ────────────────────────────────────────────────────────
class FakeTicker:
    def __init__(self, df, calls):
        self.df, self.calls = df, calls

    def history(self, **kw):
        self.calls.append(kw)
        if isinstance(self.df, Exception):
            raise self.df
        return self.df


def _yf(monkeypatch, rows, calls):
    if isinstance(rows, Exception):
        df = rows
    else:
        idx = pd.DatetimeIndex([pd.Timestamp(d) for d, _ in rows]).tz_localize("Asia/Seoul")
        df = pd.DataFrame({"Close": [c for _, c in rows]}, index=idx)
    monkeypatch.setattr(A.yf, "Ticker", lambda t: FakeTicker(df, calls))


def _clock(monkeypatch, t):
    monkeypatch.setattr(A.time, "time", lambda: t)


def test_kr_regular_close_close_minute_and_naver(monkeypatch):
    calls = []
    _yf(monkeypatch, RuntimeError("no network"), calls)
    monkeypatch.setattr(A, "fetch_naver_realtime_price", lambda c: (_ for _ in ()).throw(AssertionError("호출 금지")))
    assert A._kr_regular_close("005930.KS", now=kst("2026-12-14 15:30:30")) is None      # 종가 단일가 확정 직전
    assert calls == []
    # 수능일 16:30 도 마찬가지
    assert A._kr_regular_close("005930.KS", now=kst("2026-11-19 16:30:10")) is None
    # 15:35 네이버 마감 확정 → 선저장 (24시간)
    t0 = 1_800_000_000.0
    _clock(monkeypatch, t0)
    monkeypatch.setattr(A, "fetch_naver_realtime_price", lambda c: _nv(current_price=175500.0, previous_close=175900.0,
                        market_status="CLOSE", local_traded_at="2026-12-14T15:30:00+09:00"))
    r = A._kr_regular_close("005930.KS", now=kst("2026-12-14 15:35"))
    assert r == {"close": 175500.0, "prev": 175900.0, "source": "naver_close", "date": "2026-12-14"}
    ent = A._KR_REG_CLOSE_CACHE[("005930.KS", date(2026, 12, 14))]
    assert ent["expires_at"] == t0 + 86400 and calls == []
    # 네이버가 아직 OPEN(시간외 진행) 이면 Yahoo 로 넘어감
    A._KR_REG_CLOSE_CACHE.clear()
    monkeypatch.setattr(A, "fetch_naver_realtime_price", lambda c: _nv(local_traded_at="2026-12-14T15:41:00+09:00"))
    _yf(monkeypatch, [("2026-12-11", 175900.0), ("2026-12-14", 175500.0)], calls)
    r = A._kr_regular_close("005930.KS", now=kst("2026-12-14 15:45"))
    assert r["source"] == "yahoo" and r["close"] == 175500.0 and r["prev"] == 175900.0 and len(calls) == 1
    # 전날 체결이면 네이버 값 채택 안 함
    A._KR_REG_CLOSE_CACHE.clear()
    monkeypatch.setattr(A, "fetch_naver_realtime_price", lambda c: _nv(market_status="CLOSE",
                        local_traded_at="2026-12-11T15:30:00+09:00"))
    _yf(monkeypatch, RuntimeError("x"), calls)
    assert A._kr_regular_close("005930.KS", now=kst("2026-12-14 15:35")) is None


def test_kr_regular_close_yahoo_ttl_and_fallbacks(monkeypatch):
    calls = []
    t0 = 1_800_000_000.0
    _clock(monkeypatch, t0)
    _yf(monkeypatch, [("2026-12-10", 186900.0), ("2026-12-11", 175900.0), ("2026-12-14", 175500.0)], calls)
    r = A._kr_regular_close("005930.KS", now=kst("2026-12-14 16:10"))
    assert r == {"close": 175500.0, "prev": 175900.0, "source": "yahoo", "date": "2026-12-14"}
    key = ("005930.KS", date(2026, 12, 14))
    assert A._KR_REG_CLOSE_CACHE[key]["expires_at"] == t0 + 600                         # 16:00~16:30 → 10분
    assert A._kr_regular_close("005930.KS", now=kst("2026-12-14 16:12"))["close"] == 175500.0 and len(calls) == 1
    _clock(monkeypatch, t0 + 601)                                                       # 만료 → 다시 조회
    A._kr_regular_close("005930.KS", now=kst("2026-12-14 16:40"))
    assert len(calls) == 2 and A._KR_REG_CLOSE_CACHE[key]["expires_at"] == t0 + 601 + 86400
    # 다음 날 아침: 전 거래일 → 24시간
    A._KR_REG_CLOSE_CACHE.clear()
    A._kr_regular_close("005930.KS", now=kst("2026-12-15 07:00"))
    assert A._KR_REG_CLOSE_CACHE[key]["expires_at"] == t0 + 601 + 86400
    # NaN 당일 봉 제거 → 당일 봉 없음 → None + 60초 네거티브
    A._KR_REG_CLOSE_CACHE.clear()
    _yf(monkeypatch, [("2026-12-10", 186900.0), ("2026-12-11", 175900.0), ("2026-12-14", float("nan"))], calls)
    assert A._kr_regular_close("005930.KS", now=kst("2026-12-14 17:00")) is None
    assert A._KR_REG_CLOSE_CACHE[key]["val"] is None and A._KR_REG_CLOSE_CACHE[key]["expires_at"] == t0 + 601 + 60
    n = len(calls)
    assert A._kr_regular_close("005930.KS", now=kst("2026-12-14 17:00")) is None and len(calls) == n   # 네거티브 캐시
    # 0 · 음수 종가 제거, 직전 거래일 불일치(12/11 빠짐) → None
    A._KR_REG_CLOSE_CACHE.clear()
    _yf(monkeypatch, [("2026-12-09", 180000.0), ("2026-12-11", 0.0), ("2026-12-14", 175500.0)], calls)
    assert A._kr_regular_close("005930.KS", now=kst("2026-12-14 17:00")) is None
    # 휴장일(w None): 12/25 → 전 거래일 12/24, 직전 12/23
    A._KR_REG_CLOSE_CACHE.clear()
    _yf(monkeypatch, [("2026-12-23", 100.0), ("2026-12-24", 101.0)], calls)
    r = A._kr_regular_close("005930.KS", now=kst("2026-12-25 10:00"))
    assert r["close"] == 101.0 and r["prev"] == 100.0
    assert A._KR_REG_CLOSE_CACHE[("005930.KS", date(2026, 12, 24))]["expires_at"] == t0 + 601 + 86400
    # 장중(정규장)에는 아직 끝나지 않은 오늘이 아닌 전 거래일을 본다
    A._KR_REG_CLOSE_CACHE.clear()
    _yf(monkeypatch, [("2026-12-10", 186900.0), ("2026-12-11", 175900.0)], calls)
    assert A._kr_regular_close("005930.KS", now=kst("2026-12-14 10:00"))["date"] == "2026-12-11"


def test_reg_close_cache_bounded_and_network_outside_lock(monkeypatch):
    seen = []

    class T:
        def history(self, **kw):
            seen.append(A._KR_REG_CLOSE_LOCK.locked())
            return pd.DataFrame()

    monkeypatch.setattr(A.yf, "Ticker", lambda t: T())
    for i in range(A._KR_REG_CLOSE_MAX + 20):
        A._kr_reg_cache_put((f"T{i}.KS", date(2026, 12, 14)), None, 60 + i)
    assert len(A._KR_REG_CLOSE_CACHE) <= A._KR_REG_CLOSE_MAX
    A._KR_REG_CLOSE_CACHE.clear()
    assert A._kr_regular_close("000001.KS", now=kst("2026-12-14 17:00")) is None
    assert seen == [False]


def test_analyze_source_market_open_branch_preserved():
    src = open(os.path.join(ROOT, "app.py"), encoding="utf-8").read()
    assert ("                if is_market_open_now:\n"
            "                    if kref.get(\"date\") == krx_ref.today_kst():\n"
            "                        prev_close = kref[\"prev\"]\n"
            "                else:\n"
            "                    _krc = _kr_regular_close(ticker)\n") in src
    # 미확정이면 예전 kref 폴백 그대로
    assert ('                        regular_close = kref["close"]                  # 마지막 정규장(KRX) 종가' in src
            and 'prev_close = regular_close if is_extended_hours_price else kref["prev"]' in src)
    # 신규 키 기본값을 한국 블록 전에 초기화
    i0 = src.index("        regular_close_exact = False\n        ext_market = None\n")
    assert i0 < src.index("        if is_korean and current_price:\n            try:\n                kref = krx_ref")
    for k in ('"regular_prev": regular_prev', '"regular_change": regular_change', '"regular_change_pct": regular_change_pct',
              '"regular_close_exact": regular_close_exact', '"ext_market": ext_market', "**_kr_session_fields(ticker)"):
        assert k in src, k


# ── 5) 분석 캐시 세션 무효화 · /api/realtime-price ──────────────────────────────
def _put(ticker, ses, open_, exact=True, age=0.0):
    ctx = {"stock_data": {"ticker": ticker, "is_market_open": open_, "regular_close_exact": exact},
           "current_price": 1.0, "ai_result": {}, "info": {}}
    body = json.dumps({"stock": {"ticker": ticker, "name": "T"}, "analysis": {}, "chart": {}})
    A._analyze_cache_put((ticker, "1d"), body, ctx, ts=A.time.time() - age, ses=ses, open_=open_)
    return A._ANALYZE_CACHE[(ticker, "1d")]


def test_analyze_cache_session_invalidation(monkeypatch):
    monkeypatch.setattr(A, "_cur_session", lambda t, now=None: "afterhours")
    monkeypatch.setattr(A, "_is_market_open", lambda t: False)
    hit = _put("ZZEXT.KS", "afterhours", False)
    assert len(hit) == 5 and hit[3] == "afterhours" and hit[4] is False
    assert A._analyze_cache_fresh(hit, "ZZEXT.KS")
    assert not A._analyze_cache_fresh(_put("ZZEXT.KS", "closed", False), "ZZEXT.KS")       # 세션 바뀜
    assert not A._analyze_cache_fresh(_put("ZZEXT.KS", "afterhours", True), "ZZEXT.KS")    # 개장 여부 바뀜
    assert not A._analyze_cache_fresh(_put("ZZEXT.KS", "afterhours", False, exact=False, age=70), "ZZEXT.KS")
    assert A._analyze_cache_fresh(_put("ZZEXT.KS", "afterhours", False, exact=False, age=30), "ZZEXT.KS")
    assert not A._analyze_cache_fresh(hit[:3], "ZZEXT.KS")                                  # 예전 3칸
    # extras 등 _analyze_cache_get 사용처는 세션과 무관 (기존 3칸 호환)
    _put("ZZEXT.KS", "closed", False)
    got = A._analyze_cache_get(("ZZEXT.KS", "1d"))
    assert got is not None and got[1].startswith("{") and got[2]["current_price"] == 1.0
    assert A._analyze_body_ttl({"is_market_open": False, "regular_close_exact": False}) == 60
    assert A._analyze_body_ttl({"is_market_open": True, "regular_close_exact": False}) == A._ANALYZE_TTL
    assert A._ANALYZE_VER == "v25"


def test_analyze_route_uses_or_skips_cache(monkeypatch):
    monkeypatch.setattr(A, "_cur_session", lambda t, now=None: "afterhours")
    monkeypatch.setattr(A, "_is_market_open", lambda t: False)
    monkeypatch.setattr(A, "_get_price_df", lambda *a, **k: (None, None))
    monkeypatch.setattr(A.ai_cache, "get", lambda *a, **k: None)
    A._RL_HITS.clear()
    c = A.app.test_client()
    _put("ZZEXT.KS", "afterhours", False)
    r = c.get("/api/analyze?ticker=ZZEXT.KS")
    assert r.status_code == 200
    j = r.get_json()
    assert j["stock"]["ticker"] == "ZZEXT.KS"
    for k in ("kr_session", "kr_session_kst", "us_session", "us_session_kst", "next_session_at", "next_session_in"):
        assert k in j, k
    _put("ZZEXT.KS", "premarket", False)                       # 세션 불일치 → 캐시 무시 → 새로 계산(가짜 데이터 없음 → 404)
    r = c.get("/api/analyze?ticker=ZZEXT.KS")
    assert r.status_code == 404
    A._ANALYZE_CACHE.pop(("ZZEXT.KS", "1d"), None)
    A._RL_HITS.clear()


def _user():
    with A.app.app_context():
        u = User.query.filter_by(provider="test", provider_id="ext235").first()
        if not u:
            u = User(provider="test", provider_id="ext235", name="t", email="")
            db.session.add(u)
            db.session.commit()
        return u.id


def test_realtime_price_ext_fields(monkeypatch):
    uid = _user()
    c = A.app.test_client()
    assert c.get("/api/realtime-price?ticker=NVDA").status_code in (302, 401)          # 비로그인
    with c.session_transaction() as s:
        s["_user_id"] = str(uid)
        s["_fresh"] = True
    seen = []
    monkeypatch.setattr(A, "_fetch_current_price", lambda t: 101.0)
    monkeypatch.setattr(A, "_is_market_open", lambda t: False)

    def fake_ext(t, now=None, regular_close=None):
        seen.append(regular_close)
        return {"price": 101.5, "as_of": "2026-12-14T17:00:00-05:00", "source": "toss", "session": "afterhours"}

    monkeypatch.setattr(A, "_ext_quote", fake_ext)
    for ref, want in (("inf", None), ("-5", None), ("nan", None), ("abc", None), ("0", None), ("100", 100.0)):
        j = c.get(f"/api/realtime-price?ticker=NVDA&ref={ref}").get_json()
        assert seen[-1] == want, ref
    assert j["price"] == 101.0 and j["market_open"] is False and j["currency"] == "USD"
    assert j["ext_price"] == 101.5 and j["ext_base_price"] == 100.0 and j["ext_session"] == "afterhours"
    assert j["ext_source"] == "toss" and j["ext_as_of"] == "2026-12-14T17:00:00-05:00"
    for k in ("kr_session", "next_session_at", "next_session_in", "us_session"):
        assert k in j, k
    assert j["kr_session"] is None
    # 한국도 같은 기준 (화면이 가진 정규장 종가 ref, sa-v278)
    monkeypatch.setattr(A, "_ext_quote", lambda t, now=None, regular_close=None: {
        "price": 176400.0, "as_of": "a", "source": "naver_nxt", "session": "afterhours"})
    j = c.get("/api/realtime-price?ticker=005930.KS&ref=175500").get_json()
    assert j["ext_base_price"] == 175500.0 and j["currency"] == "KRW" and j["us_session"] is None
    # 정규장이면 장외 조회 안 함
    monkeypatch.setattr(A, "_is_market_open", lambda t: True)
    monkeypatch.setattr(A, "_ext_quote", lambda *a, **k: (_ for _ in ()).throw(AssertionError("호출 금지")))
    j = c.get("/api/realtime-price?ticker=NVDA&ref=100").get_json()
    assert j["market_open"] is True and j["ext_price"] is None and j["ext_session"] is None


# ── 6) 동결 · 공용 함수 무변경 · 자산 버전 ─────────────────────────────────────
def _fn_hash(path, name):
    s = open(os.path.join(ROOT, path), encoding="utf-8").read()
    for n in ast.parse(s).body:
        if isinstance(n, ast.FunctionDef) and n.name == name:
            return hashlib.sha256(ast.get_source_segment(s, n).encode()).hexdigest()[:16]
    return None


def test_shared_functions_untouched_and_assets():
    assert _fn_hash("app.py", "_fetch_current_price_uncached") == "f492b0c32e385113"
    assert _fn_hash("market/market_hours.py", "us_session") == "4d98d4da57620baf"      # 야간장 20:00 시작으로 바꾼 뒤의 값
    sw = open(os.path.join(ROOT, "static/service-worker.js"), encoding="utf-8").read()
    import re
    m = re.search(r"CACHE_VERSION = 'sa-v(\d+)'", sw)
    assert m and int(m.group(1)) >= 235
    idx = open(os.path.join(ROOT, "templates/index.html"), encoding="utf-8").read()
    assert '<div id="extPriceRow" class="ext-price-row" hidden></div>' in idx
    assert idx.index('id="priceChange"') < idx.index('id="extPriceRow"') < idx.index('id="priceFreshness"')
    js = open(os.path.join(ROOT, "static/js/main.js"), encoding="utf-8").read()
    i = js.index("function _renderExtRow")
    assert "aria-live" not in js[i:js.index("function _extFromPoll")]
    assert "if (r.status === 401) { stopStockPricePolling(); return; }" in js
    tj = open(os.path.join(ROOT, "static/js/trading.js"), encoding="utf-8").read()
    assert tj.index("if (r.status === 401) { stopPricePolling(); return; }") < tj.index("const d = await r.json();\n      // 한국은")


def test_session_badge_not_duplicated_sa236():
    """sa-v236 시안 A: 장외 줄이 보이면 세션명은 2줄 배지(.s-badge.ses-*)에만, 3줄은 배지 없이 메타만."""
    import subprocess, shutil
    node = shutil.which("node")
    if not node:
        pytest.skip("node 없음")
    js = open(os.path.join(ROOT, "static/js/main.js"), encoding="utf-8").read()
    names = ["_isKrw", "_syncExtLine", "_extFromPoll", "_hasExtRow", "_stockPollMs", "_rateTxt", "_freshnessHtml", "_extTimeKst", "_renderExtRow", "_esc", "_curSym", "_money", "fmt", "_formatBarTimestamp"]
    parts = []
    for n in names:
        i = js.index(f"function {n}(")
        depth, j = 0, js.index("{", i)
        while True:
            c = js[j]
            depth += (c == "{") - (c == "}")
            j += 1
            if depth == 0:
                break
        parts.append(js[i:j])
    consts = [ln for ln in js.splitlines() if ln.startswith(("const _US_EXT_SESSIONS", "const _KR_EXT_SESSIONS", "const _EXT_SES_LABEL", "const _US_SESSION_LABEL"))]
    harness = "\n".join(consts + parts) + r"""
const row = { hidden: true, innerHTML: '' };
global.window = {};
global.document = { getElementById: () => row };
const ext = { session: 'premarket', label: '프리마켓', is_live: true, price: 101.5, change: 1.5, change_pct: 1.5,
              base_price: 100, base_label: '정규장 대비', as_of: '2026-12-14T08:30:00-05:00' };
const us = { currency: 'USD', is_market_open: false, us_session: 'premarket', us_session_kst: '18:00~23:30',
             regular_close: 100, regular_close_exact: true, ext_market: ext, data_timestamp: '2026-12-11T00:00:00-05:00' };
_renderExtRow(us);
const out = { row: row.innerHTML, fresh: _freshnessHtml(us) };
out.freshNoExt = _freshnessHtml(Object.assign({}, us, { ext_market: null }));
out.krClosed = _freshnessHtml({ currency: 'KRW', is_market_open: false, kr_session: 'closed', data_timestamp: '2026-12-14T00:00:00+09:00' });
out.krRegular = _freshnessHtml({ currency: 'KRW', is_market_open: true, is_realtime: true, realtime_source: 'naver' });
console.log(JSON.stringify(out));
"""
    r = subprocess.run([node, "-e", harness], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    o = json.loads(r.stdout)
    assert 's-badge ext-badge ses-premarket' in o["row"] and o["row"].count("프리마켓") == 1 and "정규장 대비" in o["row"]
    assert "ext-dot" not in o["row"] and "· " in o["row"]
    assert "s-badge" not in o["fresh"] and "프리마켓" not in o["fresh"] and "KST 18:00~23:30" in o["fresh"] and "10초 갱신" in o["fresh"]
    assert 's-badge fx-ses ses-premarket' in o["freshNoExt"]                # 장외 줄 없음 → 기존 배지
    assert "장 마감" in o["krClosed"] and "s-badge" in o["krClosed"]
    assert "LIVE" in o["krRegular"]
    css = open(os.path.join(ROOT, "static/css/style.css"), encoding="utf-8").read()
    assert ".ext-price-row .s-badge.ext-badge" in css and ".price-freshness.fx-quiet .fx-meta" in css


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
