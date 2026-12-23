"""미국 섹터맵 전일 종가 안정화 — Yahoo 직전 거래일 봉 결측 · 앵커 · 토스 날짜 가드 단위 테스트 (네트워크 없음).

배경: 2026-12-22 미국 일봉이 Yahoo 에서 통째로 비어 12/21 종가 대비 2일 누적 등락률로 왜곡된 사례.
  NVDA 12/21 141.44 · 12/22 134.93(결측) · 12/23 135.85 → 바른 등락률 +0.68%, 왜곡 -3.95%
실행:  python -m pytest tests/test_sector_map_us_prev_close.py -q
"""
import contextlib
import os
import sys
from datetime import date, datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for k in ("BOT_SCHEDULER", "SECTORMAP_SCHEDULER", "SCREENER_SCHEDULER", "TRENDS_SCHEDULER"):
    os.environ.setdefault(k, "0")
os.environ.setdefault("DISCLOSURES_ENABLED", "0")
os.environ.setdefault("FLASK_SECRET_KEY", "test-only-key")

import numpy as np
import pandas as pd
import pytest

import market.sector_map as SM
import services.toss_api as toss_api

PREV_KEY = "sectormap:prev_close:US"
D21, D22, D23, D24 = "2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24"
TICKERS = ("NVDA", "AAA", "BBB", "CCC")


class FakeCache:
    """ai_cache 의 get/put 만 흉내 (메모리 dict)."""

    def __init__(self):
        self.db, self.gets, self.puts = {}, [], []

    def get(self, key, use_mem=True):
        self.gets.append(key)
        return (self.db[key], None) if key in self.db else None

    def put(self, key, ticker, cache_type, payload, model=None, ttl_seconds=None, use_mem=True, **kw):
        self.puts.append(key)
        self.db[key] = payload


class FakeApp:
    def __init__(self):
        self.infos, self.warnings = [], []
        self.logger = self

    def app_context(self):
        return contextlib.nullcontext()

    def info(self, m):
        self.infos.append(m)

    def warning(self, m):
        self.warnings.append(m)


@pytest.fixture
def env(monkeypatch):
    """가짜 앱 · 캐시 · 유니버스(4종목), 오늘 = 2026-12-23(수, 미국 거래일). 모듈 전역 상태는 시험마다 비우고 되돌린다."""
    app, cache = FakeApp(), FakeCache()
    saved_d = dict(SM.D)
    stores = (SM._PREV_ANCHOR, SM._BASE, SM._MEM, SM._SPLIT_WARNED)
    saved = [s.copy() for s in stores]
    for s in stores:
        s.clear()
    SM.D.update(app=app, ai_cache=cache, on_rows=None, on_breadth=None)
    monkeypatch.setattr(SM, "universe", lambda: {
        "sectors": {"US": [("semi", "반도체")], "KR": [("semi", "반도체")]},
        "US": {t: {"name": t, "sector": "semi", "shares": 10} for t in TICKERS},
        "KR": {"005930.KS": {"name": "삼성전자", "sector": "semi"}}})
    monkeypatch.setattr(SM.time, "sleep", lambda s: None)
    monkeypatch.setattr(SM, "_today", lambda m: date(2026, 12, 23))
    monkeypatch.setattr(SM, "_session_done", lambda m, d: True)
    monkeypatch.setattr(SM, "_toss_enabled", lambda: False)
    env = type("Env", (), {"app": app, "cache": cache, "toss_calls": []})()
    yield env
    for s, old in zip(stores, saved):
        s.clear()
        s.update(old)
    SM.D.clear()
    SM.D.update(saved_d)


def frame(bars):
    """[(날짜, 종가)] → 한 종목 일봉."""
    idx = pd.to_datetime([d for d, _ in bars])
    return pd.DataFrame({"Close": [c for _, c in bars], "Volume": [1e6 if c == c else np.nan for _, c in bars]}, index=idx, dtype=float)


def yahoo(monkeypatch, by_ticker):
    """yf.download 를 가짜로. by_ticker: {ticker: [(날짜, 종가)]} — 없는 종목은 전부 NaN."""
    import yfinance as yf

    def dl(tickers, **kw):
        fr = {t: frame(by_ticker[t]) for t in tickers if t in by_ticker}
        idx = sorted(set().union(*[f.index for f in fr.values()]))
        cols = pd.MultiIndex.from_product([tickers, ["Close", "Volume"]])
        df = pd.DataFrame(index=pd.DatetimeIndex(idx), columns=cols, dtype=float)
        for t, f in fr.items():
            for c in ("Close", "Volume"):
                df[(t, c)] = f[c].reindex(df.index)
        return df
    monkeypatch.setattr(yf, "download", dl)


def toss(monkeypatch, env, infos):
    monkeypatch.setattr(SM, "_toss_enabled", lambda: True)

    def fake(tickers, ttl=20):
        env.toss_calls.append(list(tickers))
        return {t: infos[t] for t in tickers if t in infos}
    monkeypatch.setattr(toss_api, "get_prices_cached", fake)


def anchor(env, day, prices):
    env.cache.db[PREV_KEY] = {"date": day, "prices": dict(prices), "saved_at": "x"}


def base_row(t, day, price, chg=1.0, **kw):
    return {"ticker": t, "name": t, "sector": "semi", "market_cap": price * 10, "price": price, "change_pct": chg,
            "volume": 5e5, "date": day, **kw}


GAP = [(D21, 141.44), (D22, np.nan), (D23, 135.85)]


# ── 1 ────────────────────────────────────────────────────────────────────────
def test_01_date_inputs_never_raise(env):
    d = date(2026, 12, 23)
    for v in (D23, D23 + "T15:00:00Z", d, datetime(2026, 12, 23, 10, 0), pd.Timestamp(D23)):
        assert SM._to_date(v) == d and type(SM._to_date(v)) is date
    for v in (None, "", "2026", "2026-13-99", 20261223, pd.NaT):
        assert SM._to_date(v) is None
    anchor(env, D22, {"NVDA": 134.93})
    for v in (D23, d, datetime(2026, 12, 23, 10, 0)):
        assert SM._load_prev_close_anchor("US", v) == {"NVDA": 134.93}
    assert SM._load_prev_close_anchor("US", None) == {} and SM._load_prev_close_anchor("US", "x") == {}
    f = frame([(D22, 134.93), (D23, 135.85)])
    want = (135.85, 134.93, D23, D22, False, 1e6)
    assert SM.us_last_bar_checked(f) == want
    for idx in ([D22, D23], [date(2026, 12, 22), d], [datetime(2026, 12, 22), datetime(2026, 12, 23)]):
        g = f.copy()
        g.index = pd.Index(idx, dtype=object)
        assert SM.us_last_bar_checked(g) == want
    assert SM.us_last_bar_checked(None) is None and SM.us_last_bar_checked(f.iloc[:1]) is None


# ── 2 ────────────────────────────────────────────────────────────────────────
def test_02_nan_row_is_detected_and_old_helper_unchanged(env):
    f = frame(GAP)
    assert SM.us_last_bar_checked(f) == (135.85, 141.44, D23, D21, True, 1e6)
    assert SM.us_last_bar(f) == (135.85, 141.44, D23, 1e6)              # 기존 4-튜플 그대로
    # 마지막 봉 자체가 빈 것은 결측이 아니라 '아직 오늘 봉 없음' → 그 전 두 봉이 이어져 있으면 정상
    assert SM.us_last_bar_checked(frame([(D21, 141.44), (D22, 134.93), (D23, np.nan)]))[2:5] == (D22, D21, False)


# ── 3 ────────────────────────────────────────────────────────────────────────
def test_03_missing_row_is_detected(env):
    assert SM.us_last_bar_checked(frame([(D21, 141.44), (D23, 135.85)]))[4] is True
    assert SM.us_last_bar_checked(frame([("2026-12-18", 141.22), (D21, 141.44)]))[4] is False      # 주말은 결측 아님
    assert SM.us_last_bar_checked(frame([(D24, 136.0), ("2026-12-28", 137.0)]))[4] is False        # 성탄 연휴 + 주말


# ── 4 ────────────────────────────────────────────────────────────────────────
def test_04_gap_uses_db_anchor(env, monkeypatch):
    yahoo(monkeypatch, {"NVDA": GAP, "AAA": [(D21, 10.0), (D22, 20.0), (D23, 21.0)]})
    anchor(env, D22, {"NVDA": 134.93, "AAA": 99.0})
    rows, dd = SM.fetch_us()
    r = {x["ticker"]: x for x in rows}
    assert dd == D23 and set(r) == {"NVDA", "AAA"}
    assert r["NVDA"]["prev_close"] == 134.93 and r["NVDA"]["change_pct"] == 0.68 and r["NVDA"]["date"] == D23
    assert r["AAA"]["prev_close"] == 20.0 and r["AAA"]["change_pct"] == 5.0            # 정상 종목은 Yahoo 전일 종가
    assert env.cache.gets.count(PREV_KEY) == 1
    line = [m for m in env.app.infos if "결측" in m]
    assert len(line) == 1 and "결측 1종목 → 앵커 1 · 토스 0 · 제외 0" in line[0] and "covered=2" in line[0] and "anchor_cnt=2" in line[0]


# ── 5 ────────────────────────────────────────────────────────────────────────
def test_05_gap_without_anchor_uses_regular_toss_only(env, monkeypatch):
    yahoo(monkeypatch, {t: GAP for t in TICKERS})
    toss(monkeypatch, env, {"NVDA": {"price": 136.0, "session": "regular", "prev_close": 134.93},
                            "AAA": {"price": 136.0, "session": "after", "prev_close": 134.93},
                            "BBB": {"price": 136.0, "session": None, "prev_close": 134.93}})
    rows, dd = SM.fetch_us()
    assert [(r["ticker"], r["prev_close"], r["change_pct"]) for r in rows] == [("NVDA", 134.93, 0.68)] and dd == D23
    assert env.toss_calls == [list(TICKERS)]                                         # 한 번에 묶어서 1회
    assert any("앵커 0 · 토스 1 · 제외 3" in m for m in env.app.infos)
    env.toss_calls.clear()
    toss(monkeypatch, env, {"NVDA": {"price": 136.0, "session": "regular", "prev_close": None}})
    assert SM.fetch_us() == ([], D23)                                                # 전일 종가 값이 없으면 채택하지 않음
    monkeypatch.setattr(SM, "_toss_enabled", lambda: False)
    env.toss_calls.clear()
    assert SM.fetch_us() == ([], D23) and env.toss_calls == []


# ── 6 ────────────────────────────────────────────────────────────────────────
def test_06_stale_anchor_rejected_and_holiday_matched(env):
    anchor(env, D21, {"NVDA": 141.44})
    assert SM._load_prev_close_anchor("US", D23) == {}
    SM._PREV_ANCHOR.clear()
    anchor(env, D24, {"NVDA": 136.5})
    assert SM._load_prev_close_anchor("US", "2026-12-28") == {"NVDA": 136.5}          # 12/25 휴장 · 주말을 건너 12/24
    assert SM._load_prev_close_anchor("US", "2026-12-29") == {}


# ── 7 ────────────────────────────────────────────────────────────────────────
def snap(day, reason, price=134.93):
    return {"market": "US", "data_date": day, "reason": reason, "groups": [{"key": "semi", "members": [base_row("NVDA", day, price)]}]}


def test_07_refresh_saves_close_and_never_promotes_intraday(env, monkeypatch):
    monkeypatch.setattr(SM, "fetch_us", lambda: ([base_row("NVDA", D23, 135.85)], D23))
    p = SM.refresh("US", "close")
    assert p["data_date"] == D23 and env.cache.db[PREV_KEY]["date"] == D23 and env.cache.db[PREV_KEY]["prices"] == {"NVDA": 135.85}
    assert set(env.cache.puts) == {"sectormap:US", PREV_KEY}
    # 같은 날 마감 재확정은 덮어쓴다
    monkeypatch.setattr(SM, "fetch_us", lambda: ([base_row("NVDA", D23, 135.9)], D23))
    SM.refresh("US", "close")
    assert env.cache.db[PREV_KEY]["prices"] == {"NVDA": 135.9}

    for reason, want in (("intraday", None), ("close", D22)):                        # 12/22 스냅샷 → 12/23 장중 첫 갱신
        env.cache.db.clear(); SM._PREV_ANCHOR.clear(); SM._BASE.clear()
        SM._MEM["US"] = snap(D22, reason)
        SM.refresh("US", "intraday")
        assert (env.cache.db.get(PREV_KEY) or {}).get("date") == want, reason
    assert env.cache.db[PREV_KEY]["prices"] == {"NVDA": 134.93}


def test_07b_promotes_even_when_every_row_is_excluded(env, monkeypatch):
    """앵커가 아직 없는 첫날 전 종목이 결측이면 그 회차는 비지만, 직전 마감 스냅샷이 앵커로 올라가 다음 회차에 복구된다."""
    yahoo(monkeypatch, {t: GAP for t in TICKERS})
    SM._MEM["US"] = snap(D22, "close")
    SM._MEM["US"]["groups"][0]["members"] = [base_row(t, D22, 134.93) for t in TICKERS]
    assert SM.refresh("US", "intraday") is None and SM._MEM["US"]["data_date"] == D22
    p = SM.refresh("US", "intraday")
    assert p["data_date"] == D23 and [m["change_pct"] for g in p["groups"] for m in g["members"]] == [0.68] * 4


def test_07d_mostly_excluded_keeps_previous_snapshot(env, monkeypatch):
    """2026-12-23 실제 상황(558종목 결측 · 1종목 정상): 남은 1종목으로 섹터맵 · 시장 폭 · 앵커를 덮어쓰지 않는다."""
    breadth = []
    SM.D["on_breadth"] = lambda m, p: breadth.append(p)
    SM._MEM["US"] = snap(D23, "intraday")
    for reason in ("intraday", "close"):
        yahoo(monkeypatch, {"NVDA": GAP, "AAA": OK, "BBB": GAP, "CCC": GAP})
        assert SM.refresh("US", reason) is None
    assert SM._MEM["US"]["groups"][0]["members"][0]["price"] == 134.93 and env.cache.puts == [] and breadth == [] and "US" not in SM._BASE
    assert any("과반" in m for m in env.app.warnings)
    yahoo(monkeypatch, {"NVDA": GAP, "AAA": OK, "BBB": OK, "CCC": GAP})               # 절반은 정상 저장 (빠진 종목만 제외)
    assert SM.refresh("US", "intraday")["covered_count"] == 2


def test_07c_close_refresh_during_session_is_not_an_anchor(env, monkeypatch):
    """장중 재시작 때 도는 'close' 복구 갱신은 진행 중 가격 → 앵커로 저장하지 않는다 (실제 _session_done 판정)."""
    monkeypatch.undo()
    ET = SM._tz("US")

    class Clock(datetime):
        at = None

        @classmethod
        def now(cls, tz=None):
            return cls.at
    monkeypatch.setattr(SM, "datetime", Clock)
    Clock.at = datetime(2026, 12, 23, 9, 35, tzinfo=ET)
    assert SM._session_done("US", D23) is False and SM._session_done("US", D22) is True
    Clock.at = datetime(2026, 12, 23, 16, 20, tzinfo=ET)
    assert SM._session_done("US", D23) is True and SM._session_done("US", None) is False
    monkeypatch.setattr(SM, "_session_done", lambda m, d: False)
    monkeypatch.setattr(SM, "fetch_us", lambda: ([base_row("NVDA", D23, 135.0)], D23))
    monkeypatch.setattr(SM, "universe", lambda: {"sectors": {"US": [("semi", "반도체")]}, "US": {"NVDA": {}}})
    assert SM.refresh("US", "close") and PREV_KEY not in env.cache.db


# ── 8 ────────────────────────────────────────────────────────────────────────
def test_08_fetch_toss_date_guard(env, monkeypatch):
    SM._BASE["US"] = {"date": D23, "full_at": 0, "rows": {
        "NVDA": base_row("NVDA", D22, 134.93, -4.6, prev_close=141.44),        # 어제 봉 → 가격 자체가 전일 종가
        "AAA": base_row("AAA", "2026-12-10", 50.0, 3.0, prev_close=48.5),      # 장기 거래정지
        "BBB": base_row("BBB", D22, 20.0, 2.0),                                # 토스 미응답
        "CCC": base_row("CCC", D23, 21.0, 5.0)}}                               # 오늘 봉 · prev_close 없음 → 역산 20.0
    toss(monkeypatch, env, {"NVDA": {"price": 135.85, "session": "regular", "prev_close": 141.44},
                            "AAA": {"price": 55.0, "session": None, "prev_close": 51.0},
                            "CCC": {"price": 22.0, "session": "regular", "prev_close": 1.0}})
    rows, dd = SM.fetch_toss("US")
    r = {x["ticker"]: x for x in rows}
    assert dd == D23 and set(r) == set(TICKERS)                                 # 제외 없음
    assert (r["NVDA"]["prev_close"], r["NVDA"]["change_pct"], r["NVDA"]["date"]) == (134.93, 0.68, D23)
    assert r["AAA"] == SM._BASE["US"]["rows"]["AAA"] and r["BBB"] == SM._BASE["US"]["rows"]["BBB"]
    assert (r["CCC"]["prev_close"], r["CCC"]["change_pct"]) == (20.0, 10.0)
    # 장기 거래정지 종목도 토스가 정규장 전일 종가를 주면 그것으로
    toss(monkeypatch, env, {t: {"price": 55.0, "session": "regular", "prev_close": 50.0} for t in TICKERS})
    r = {x["ticker"]: x for x in SM.fetch_toss("US")[0]}
    assert (r["AAA"]["prev_close"], r["AAA"]["change_pct"], r["AAA"]["date"]) == (50.0, 10.0, D23)


def test_08b_fetch_toss_uses_anchor_and_warns_once(env, monkeypatch):
    """기준 행에 쓸 prev_close 가 없으면(어제 봉 · 값 없음) 앵커. 토스와 5% 넘게 다르면 하루 1회 경고만."""
    anchor(env, D22, {"NVDA": 134.93, "AAA": 100.0})
    SM._BASE["US"] = {"date": D23, "full_at": 0, "rows": {"NVDA": base_row("NVDA", D22, 141.44, 0.1), "AAA": base_row("AAA", D23, 10.0, 0.0)}}
    toss(monkeypatch, env, {"NVDA": {"price": 135.85, "session": "regular", "prev_close": 134.93},
                            "AAA": {"price": 101.0, "session": "regular", "prev_close": 10.0}})
    SM._SPLIT_WARNED.add((D22, "AAA"))
    for _ in range(3):
        r = {x["ticker"]: x for x in SM.fetch_toss("US")[0]}
    assert r["NVDA"]["change_pct"] == 0.68 and r["AAA"]["prev_close"] == 100.0       # 앵커를 덮어쓰지 않음
    assert len(env.app.warnings) == 1 and "AAA" in env.app.warnings[0]
    assert SM._SPLIT_WARNED == {(D23, "AAA")}                                        # 어제 키는 정리


def test_08d_split_day_uses_todays_row_not_pre_split_anchor(env, monkeypatch):
    """10:1 분할일: 앵커는 분할 전 종가(134.93), Yahoo 전일 종가는 분할 반영(13.493) → 토스 회차도 -90% 가 되지 않는다."""
    anchor(env, D22, {t: 134.93 for t in TICKERS})
    split = [(D21, 14.144), (D22, 13.493), (D23, 13.6)]
    yahoo(monkeypatch, {"NVDA": split, **{t: OK for t in TICKERS[1:]}})
    pct = lambda p: {m["ticker"]: m["change_pct"] for g in p["groups"] for m in g["members"]}
    full = SM.refresh("US", "intraday")
    assert full["via"] == "full" and pct(full)["NVDA"] == 0.79
    toss(monkeypatch, env, {"NVDA": {"price": 13.7, "session": "regular", "prev_close": 13.493},
                            **{t: {"price": 136.0, "session": "regular", "prev_close": 134.93} for t in TICKERS[1:]}})
    for _ in range(2):
        p = SM.refresh("US", "intraday")
        assert p["via"] == "toss" and pct(p) == {"NVDA": 1.53, "AAA": 0.79, "BBB": 0.79, "CCC": 0.79}
    assert len(env.app.warnings) == 1 and "NVDA" in env.app.warnings[0]               # 앵커 괴리 경고는 그대로 하루 1회
    assert env.cache.db[PREV_KEY]["prices"]["NVDA"] == 134.93                         # 앵커는 고치지 않음


def test_08c_fetch_toss_kr_ignores_anchor(env, monkeypatch):
    env.cache.db["sectormap:prev_close:KR"] = {"date": D22, "prices": {"005930.KS": 1.0}, "saved_at": "x"}
    SM._BASE["KR"] = {"date": D23, "full_at": 0, "rows": {"005930.KS": base_row("005930.KS", D23, 101000.0, 1.0, prev_close=100000.0)}}
    toss(monkeypatch, env, {"005930.KS": {"price": 102000.0, "session": None, "prev_close": None}})
    r = SM.fetch_toss("KR")[0][0]
    assert (r["price"], r["prev_close"], r["change_pct"]) == (102000.0, 100000.0, 2.0)


# ── 9 ────────────────────────────────────────────────────────────────────────
OK = [(D21, 141.44), (D22, 134.93), (D23, 135.85)]


def test_09_normal_fetch_seeds_anchor(env, monkeypatch):
    yahoo(monkeypatch, {"NVDA": OK, "AAA": OK, "BBB": GAP})                       # 정상 2/4 = 50%
    SM.fetch_us()
    assert env.cache.db[PREV_KEY]["date"] == D22 and env.cache.db[PREV_KEY]["prices"] == {"NVDA": 134.93, "AAA": 134.93}
    env.cache.db.clear(); SM._PREV_ANCHOR.clear()
    yahoo(monkeypatch, {"NVDA": OK, "BBB": GAP, "CCC": GAP})                      # 1/4 → 심지 않음
    SM.fetch_us()
    assert PREV_KEY not in env.cache.db
    yahoo(monkeypatch, {t: OK[:2] for t in TICKERS})                              # 마지막 봉이 오늘이 아님 → 심지 않음
    SM.fetch_us()
    assert PREV_KEY not in env.cache.db


# ── 10 ───────────────────────────────────────────────────────────────────────
def test_10_newer_anchor_is_protected(env, monkeypatch):
    anchor(env, D23, {"NVDA": 135.85})
    yahoo(monkeypatch, {t: OK for t in TICKERS})
    SM.fetch_us()
    assert env.cache.db[PREV_KEY]["date"] == D23 and SM._PREV_ANCHOR["US"]["prices"] == {"NVDA": 135.85} and env.cache.puts == []
    assert SM._save_prev_close_anchor("US", D22, [("NVDA", 1.0, D22)], allow_same_date=True) is False       # 과거는 무조건 거부
    assert SM._save_prev_close_anchor("US", D23, [("NVDA", 1.0, D23)]) is False
    assert SM._save_prev_close_anchor("US", D23, [("NVDA", 2.0, D23)], allow_same_date=True) is True


# ── 11 ───────────────────────────────────────────────────────────────────────
def test_11_yesterday_bar_never_enters_todays_anchor(env, monkeypatch):
    monkeypatch.setattr(SM, "fetch_us", lambda: ([base_row("AAA", D23, 30.0), base_row("BBB", D22, 40.0)], D23))
    SM.refresh("US", "close")
    assert env.cache.db[PREV_KEY]["date"] == D23 and env.cache.db[PREV_KEY]["prices"] == {"AAA": 30.0}
    assert SM._save_prev_close_anchor("US", D24, [("BBB", 40.0, D22), ("AAA", 0, D24), ("CCC", None, D24)]) is False    # 남는 종목 없음

    monkeypatch.setattr(SM, "_today", lambda m: date(2026, 12, 24))
    SM._BASE["US"] = {"date": D24, "full_at": 0, "rows": {"AAA": base_row("AAA", D23, 30.0, 1.0, prev_close=29.0),
                                                          "BBB": base_row("BBB", D24, 41.0, 2.5, prev_close=41.5)}}
    toss(monkeypatch, env, {"AAA": {"price": 33.0}, "BBB": {"price": 42.0}})
    r = {x["ticker"]: x for x in SM.fetch_toss("US")[0]}
    assert (r["AAA"]["prev_close"], r["AAA"]["change_pct"]) == (30.0, 10.0)           # 어제 봉 → 앵커(12/23 종가)
    assert (r["BBB"]["prev_close"], r["BBB"]["change_pct"]) == (41.5, 1.2)            # 앵커에 없음 → 자기 행의 prev_close


def test_11b_half_settled_close_warns(env):
    SM._save_prev_close_anchor("US", D23, [("AAA", 1.0, D23)])
    assert any("절반 미만 (1/4)" in m for m in env.app.warnings)
    env.app.warnings.clear()
    SM._save_prev_close_anchor("US", D24, [("AAA", 1.0, D24), ("BBB", 1.0, D24)])
    assert env.app.warnings == []


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
