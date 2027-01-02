"""sa-v274 종목 상세 속도 개선 (네트워크 없음): 동시에 받기 상한 · 재무 자료 보관 · 야후 차단 대응 · 중복 요청 제거 · 월 비교.

실행:  python -m pytest tests/test_analyze_speed_sa274.py -q      (저장소 루트에서)
"""
import json
import os
import sys
import threading
import time
from asset_ver import sw_ver, ver

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
for k in ("BOT_SCHEDULER", "SECTORMAP_SCHEDULER", "SCREENER_SCHEDULER", "TRENDS_SCHEDULER", "ARENA_SCHEDULER"):
    os.environ.setdefault(k, "0")
os.environ.setdefault("DISCLOSURES_ENABLED", "0")
os.environ.setdefault("FLASK_SECRET_KEY", "test-only-key")

import numpy as np
import pandas as pd
import pytest
import requests
from curl_cffi import requests as creq

import app as A
import services.analyze_data as AD


def _read(*p):
    with open(os.path.join(ROOT, *p), encoding="utf-8") as f:
        return f.read()


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    """바깥 접속 차단 + 모듈 메모리 초기화."""
    calls = []

    def no_net(self, method, url, *a, **k):
        calls.append(str(url))
        raise requests.exceptions.ConnectionError("test: no network")
    monkeypatch.setattr(requests.Session, "request", no_net)
    monkeypatch.setattr(creq.Session, "request", no_net)

    def reset():
        AD.STORE.clear()
        AD.GUARD.until, AD.GUARD.streak = 0.0, 0
        for c in (A._ANALYZE_CACHE, A._EXTRA_CACHE, A._KR_ANNUAL_CACHE, A._DART_YEAR_CACHE, A._SUMMARY_KO_CACHE, A._NAVER_RT_CACHE,
                  A.krx_ref._CACHE):
            c.clear()
        A._RL_HITS.clear()
    reset()
    yield calls
    reset()


# ── 1. 동시에 받기 ────────────────────────────────────────────────────────────
class Meter:
    def __init__(self):
        self.live, self.peak, self.n, self.lock = 0, 0, 0, threading.Lock()

    def job(self, val, sec=0.02):
        def run():
            with self.lock:
                self.live += 1
                self.n += 1
                self.peak = max(self.peak, self.live)
            time.sleep(sec)
            with self.lock:
                self.live -= 1
            return val
        return run


def test_run_jobs_per_stock_limit_and_results():
    m = Meter()

    def boom():
        raise ValueError("x")
    out = AD.run_jobs([(f"j{i}", m.job(i)) for i in range(12)] + [("bad", boom)])
    assert m.peak == 4 and m.n == 12
    assert all(out[f"j{i}"] == (True, i) for i in range(12))
    assert out["bad"][0] is False and isinstance(out["bad"][1], ValueError)
    assert AD.run_jobs([]) == {}


def test_run_jobs_server_wide_limit():
    m, outs = Meter(), {}

    def one(k):
        outs[k] = AD.run_jobs([(i, m.job((k, i))) for i in range(10)])
    ths = [threading.Thread(target=one, args=(k,)) for k in range(6)]      # 종목 6개를 한꺼번에
    [t.start() for t in ths]
    [t.join() for t in ths]
    assert m.peak <= AD.POOL_MAX == 8 and m.n == 60
    assert all(outs[k][i] == (True, (k, i)) for k in range(6) for i in range(10))


def test_run_jobs_timeout_drops_unfinished():
    gate = threading.Event()
    t0 = time.time()
    out = AD.run_jobs([("slow", lambda: gate.wait(5)), ("fast", lambda: 1), ("fast2", lambda: 2)], limit=2, timeout=0.2)
    gate.set()
    assert time.time() - t0 < 2 and "slow" not in out and out["fast"] == (True, 1)


# ── 2. 보관 ───────────────────────────────────────────────────────────────────
DF = pd.DataFrame({"a": [1.0, 2.0]})
EMPTY = pd.DataFrame()


def test_store_ttl_and_limit(monkeypatch):
    now = [1_000_000.0]
    monkeypatch.setattr(AD.time, "time", lambda: now[0])
    st = AD.FinStore(max_tickers=3)
    st.put("AAA", "income", DF)
    now[0] += AD.FIN_TTL - 1
    assert st.fresh("AAA", "income")[0]
    now[0] += 2
    assert not st.fresh("AAA", "income")[0] and st.last_good("AAA", "income") is DF     # 만료됐어도 차단 때 쓸 수 있음
    # 실적 발표 하루 전 ~ 사흘 뒤는 30분
    st.put("AAA", "income", DF)
    st.set_earnings("AAA", [now[0] + 3600])
    now[0] += AD.NEAR_TTL + 1
    assert not st.fresh("AAA", "income")[0]
    st.set_earnings("AAA", [now[0] + 30 * 86400])
    assert st.fresh("AAA", "income")[0]
    # 빈 결과는 5분, '자료 없음' 응답은 30분
    st.put("BBB", "trend", EMPTY)
    st.put("BBB", "insider", EMPTY, AD.NODATA_TTL)
    now[0] += AD.EMPTY_TTL + 1
    assert not st.fresh("BBB", "trend")[0] and st.fresh("BBB", "insider")[0]
    # 있던 자료가 갑자기 비면 예전 값을 유지하고 5분 뒤 다시 받는다
    st.put("CCC", "income", DF)
    now[0] += AD.FIN_TTL + 1
    assert st.put("CCC", "income", EMPTY) is DF and st.fresh("CCC", "income") == (True, DF)
    now[0] += AD.EMPTY_TTL + 1
    assert not st.fresh("CCC", "income")[0]
    # 종목 수 상한: 오래 안 본 종목부터 삭제
    st.fresh("AAA", "income")
    st.put("DDD", "income", DF)
    assert st.has("AAA", "income") and not st.has("BBB", "trend") and len(st._d) == 3


def test_classify_and_guard_backoff(monkeypatch):
    c = AD.classify
    assert c(["Crumb fetch rate-limited (HTTP 429), continuing without crumb"]) == "block"
    assert c(["YFRateLimitError: Too Many Requests. Rate limited. Try after a while."]) == "block"
    assert c(['HTTP Error 401: Unauthorized{"description":"Invalid Crumb"}']) == "auth"
    assert c(["HTTP Error 404: Not Found{...No fundamentals data found for symbol: 069500.KS"]) == "nodata"
    assert c(["ConnectionError: refused"]) == "fail" and c(["HTTP Error 503: x"]) == "fail" and c(["ReadTimeout: read timed out"]) == "fail"
    assert c(["KeyError: 'epsRevisions'"]) is None and c([]) is None
    now = [5000.0]
    monkeypatch.setattr(AD.time, "time", lambda: now[0])
    g = AD.YahooGuard()
    waits = []
    for _ in range(5):
        g.note_block()
        g.note_block()                             # 쉬는 중에 또 감지돼도 늘어나지 않음
        waits.append(g.until - now[0])
        g.note_ok()                                # 쉬는 중 성공은 연속 횟수를 지우지 않음
        now[0] = g.until + 1
        assert g.needs_probe() and not g.blocked()
    assert waits == [120, 240, 480, 900, 900]
    g.note_ok()
    assert not g.needs_probe()


# ── 3. 종목 1개 (가짜 yf.Ticker) ──────────────────────────────────────────────
TODAY = pd.Timestamp.now().normalize()             # 날짜는 모두 오늘 기준 (시간이 지나도 깨지지 않게)
IX = pd.date_range(end=TODAY - pd.Timedelta(days=60), periods=4, freq="QE")[::-1]
ED = pd.DataFrame({"EPS Estimate": [1.6, 1.5, 1.4, 1.3], "Reported EPS": [np.nan, 1.55, 1.42, 1.31], "Surprise(%)": [np.nan, 3.3, 1.4, 0.8]},
                  index=pd.DatetimeIndex([TODAY + pd.Timedelta(days=d) for d in (48, -43, -134, -225)]).tz_localize("America/New_York"))
INFO = {"quoteType": "EQUITY", "shortName": "Fake Corp", "longName": "Fake Corp", "currency": "USD", "maxAge": 86400, "sector": "Technology",
        "currentPrice": 100.0, "regularMarketPrice": 100.0, "previousClose": 99.0, "trailingPE": 20.0, "trailingEps": 5.0, "forwardPE": 18.0,
        "priceToBook": 4.0, "marketCap": 1e11, "sharesOutstanding": 1e9, "returnOnEquity": 0.21, "revenueGrowth": 0.12, "earningsGrowth": 0.1,
        "profitMargins": 0.2, "grossMargins": 0.5, "debtToEquity": 40.0, "currentRatio": 1.8, "beta": 1.1, "totalCash": 5e9, "totalDebt": 8e9,
        "totalRevenue": 3e10, "freeCashflow": 6e9, "longBusinessSummary": "A company."}


def _stmt(rows, ix=IX):
    return pd.DataFrame({d: [v * (1 - 0.03 * i) for v in rows.values()] for i, d in enumerate(ix)}, index=list(rows))


class FakeYT:
    """yf.Ticker 대역: 항목별 요청 횟수를 세고, fail[항목] 이 있으면 yfinance 처럼 로그만 남기고 빈 값을 준다."""
    count, fail, info_src, meter = {}, {}, INFO, None

    def __init__(self, ticker):
        self.ticker = ticker

    def _do(self, name, val, empty):
        cls = type(self)
        cls.count[name] = cls.count.get(name, 0) + 1
        if cls.meter:
            cls.meter.job(None, 0.005)()
        f = cls.fail.get(name) or cls.fail.get("*")
        if f:
            if isinstance(f, Exception):
                raise f
            A._logging.getLogger("yfinance").error(f)
            return empty
        return val

    @property
    def info(self):
        return self._do("info", dict(self.info_src), {"trailingPegRatio": None})

    @property
    def financials(self):
        return self._do("income", _stmt({"Total Revenue": 3e10, "Operating Income": 8e9, "Net Income": 6e9, "Gross Profit": 1.5e10}), EMPTY)
    income_stmt = financials

    @property
    def quarterly_income_stmt(self):
        return self._do("q_income", _stmt({"Total Revenue": 8e9, "Operating Income": 2e9, "Diluted EPS": 1.55}), EMPTY)

    @property
    def cashflow(self):
        return self._do("cashflow", _stmt({"Operating Cash Flow": 8e9, "Capital Expenditure": -2e9, "Free Cash Flow": 6e9}), EMPTY)

    @property
    def balance_sheet(self):
        return self._do("balance", _stmt({"Total Assets": 6e10, "Total Debt": 8e9, "Stockholders Equity": 2.5e10, "Cash And Cash Equivalents": 5e9}), EMPTY)

    @property
    def eps_revisions(self):
        return self._do("trend", pd.DataFrame({"upLast7days": [2], "upLast30days": [5], "downLast30days": [1], "downLast7Days": [0]}, index=["0y"]), EMPTY)

    @property
    def revenue_estimate(self):
        return pd.DataFrame({"growth": [0.1, 0.12]}, index=["0y", "+1y"]) if not self.fail else EMPTY

    @property
    def insider_transactions(self):
        return self._do("insider", pd.DataFrame({"Start Date": [str((TODAY - pd.Timedelta(days=50)).date())], "Text": ["Purchase at price 95"], "Value": [1e6]}), EMPTY)

    @property
    def earnings_history(self):
        return self._do("earnings_history", pd.DataFrame({"epsEstimate": [1.5], "epsActual": [1.55], "surprisePercent": [0.033]},
                                                         index=pd.DatetimeIndex([IX[0]], name="quarter")), EMPTY)

    def get_earnings_dates(self, limit=12, offset=0):
        return self._do("earnings_dates", ED.copy(), None)

    @property
    def calendar(self):
        return self._do("calendar", {}, {})

    @property
    def fast_info(self):
        self._do("fast_info", 1, 1)
        return type("F", (), {"last_price": None})()


@pytest.fixture
def fake():
    FakeYT.count, FakeYT.fail, FakeYT.info_src, FakeYT.meter = {}, {}, dict(INFO), None
    return FakeYT


def _data(t="ORCL"):
    return AD.StockData(t, lambda: FakeYT(t)).prefetch()


ALL_PARTS = {p: 1 for p in AD.PARTS}
M401 = 'HTTP Error 401: Unauthorized{"finance":{"error":{"description":"Invalid Crumb"}}}'
M429 = "Crumb fetch rate-limited (HTTP 429), continuing without crumb"
M404 = "HTTP Error 404: Not Found{No fundamentals data found for symbol}"


def test_each_part_requested_once_then_reused(fake):
    d = _data()
    assert fake.count == ALL_PARTS and d.missing == []
    # 읽을 때는 더 받지 않고, 받은 값을 고쳐도 보관분은 그대로
    mine = d.financials
    mine.iloc[0, 0] = -1
    d.info["trailingPE"] = None
    assert d.financials.iloc[0, 0] == 3e10 and d.income_stmt.equals(d.financials) and d.info["trailingPE"] == 20.0
    assert len(d.get_earnings_dates(limit=12)) == len(d.get_earnings_dates(limit=20)) == 4
    assert d.revenue_estimate.loc["+1y", "growth"] == 0.12 and list(d.eps_revisions["upLast30days"]) == [5]
    assert fake.count == ALL_PARTS
    # 다시 열면 회사 정보만 새로 받는다
    fake.count.clear()
    d2 = _data()
    assert fake.count == {"info": 1} and d2.financials.equals(d.financials)


def test_key_dependent_parts_one_at_a_time(fake, monkeypatch):
    """접속 키가 필요한 자료는 서로 겹치지 않고, 나머지는 그동안 같이 받는다."""
    log, lock = [], threading.Lock()

    def do(self, name, val, empty):
        with lock:
            log.append((name, 1))
        time.sleep(0.02)
        with lock:
            log.append((name, -1))
        return val
    monkeypatch.setattr(fake, "_do", do)
    AD.StockData("ORCL", lambda: FakeYT("ORCL")).prefetch(first=[("price", lambda: 1)])
    live = lane = peak = peak_lane = 0
    for name, d in log:
        live += d
        lane += d if name in AD.LANE else 0
        peak, peak_lane = max(peak, live), max(peak_lane, lane)
    assert peak_lane == 1 and 3 <= peak <= 4 and [n for n, d in log if n in AD.LANE and d == 1] == list(AD.LANE)


def test_block_uses_stored_values(fake):
    _data()
    fake.fail, fake.count = {"*": M429}, {}
    d = _data()
    assert AD.GUARD.blocked() and d.missing == [] and fake.count == {"info": 1}
    assert not d.financials.empty and d.info["sector"] == "Technology"
    i = d.info_at(110.0)                            # 보관해 둔 회사 정보는 지금 가격에 맞춘다
    assert round(i["trailingPE"], 6) == 22.0 and i["currentPrice"] == 110.0 and round(i["marketCap"]) == round(1.1e11) and i["trailingEps"] == 5.0
    fake.count.clear()
    assert _data().missing == [] and fake.count == {}      # 쉬는 동안은 요청 0건


def test_block_without_stored_is_marked_missing(fake):
    fake.fail = {"*": M429}
    d = _data("NEWT")
    assert set(d.missing) == set(AD.PARTS) and d.info in ({"trailingPegRatio": None}, {})
    n = sum(fake.count.values())
    assert n <= 6 and fake.count["info"] == 1        # 재무제표 4 + 회사 정보 1 + 발표일 1 (막힌 걸 알고 나면 나머지는 보내지 않음)
    assert not set(fake.count) & {"trend", "insider", "earnings_history"}
    fake.count.clear()
    d = _data("NEWT")
    assert fake.count == {} and set(d.missing) == set(AD.PARTS)       # 다시 열어도 요청이 불어나지 않음
    fake.fail, AD.GUARD.until = {}, 0.0              # 풀림 → 회사 정보 1건으로 먼저 확인한 뒤 나머지
    for e in AD.STORE._d.values():
        e.pop("skip", None)
    d = _data("NEWT")
    assert d.missing == [] and AD.GUARD.streak == 0 and fake.count == ALL_PARTS


def test_still_blocked_after_rest_sends_one_request(fake):
    fake.fail = {"*": M429}
    _data("AAA")
    AD.GUARD.until = 0.0
    fake.count.clear()
    _data("BBB")
    assert fake.count.get("info") == 1 and not set(fake.count) & (AD.GUARDED - {"info"}) and AD.GUARD.streak == 2


def test_no_data_ticker_is_not_a_block(fake):
    """ETF: 자료 없음(404) 뒤 접속 키가 바뀌며 401 로 끝나도, 회사 정보를 받았으면 막힌 게 아니다."""
    fake.info_src = dict(INFO, quoteType="ETF")
    fake.fail = {"trend": M401, "insider": M404, "earnings_history": M401}
    d = _data("SPY")
    assert d.missing == [] and not AD.GUARD.blocked() and fake.count["trend"] == 1
    fake.count.clear()
    _data("SPY")
    assert fake.count == {"info": 1}
    # 주식이면 동시에 받다 겹친 것일 수 있어 1번만 다시 받는다
    fake.info_src, fake.fail, fake.count = dict(INFO), {"trend": M401}, {}
    d = _data("ORCL")
    assert fake.count["trend"] == 2 and d.missing == [] and not AD.GUARD.blocked()


def test_partial_company_info(fake, monkeypatch):
    """기본 시세 응답만 오고 상세는 401: ETF 는 정상, 주식은 다른 요청이 끝난 뒤 1번 더 받고 그래도 안 오면 누락 (차단으로 보지는 않음)."""
    basic = {k: INFO[k] for k in ("shortName", "currency", "regularMarketPrice")}
    answers = []

    def info(self):
        fake.count["info"] = fake.count.get("info", 0) + 1
        val, msg = answers.pop(0)
        if msg:
            A._logging.getLogger("yfinance").error(msg)
        return dict(val)
    monkeypatch.setattr(fake, "info", property(info))
    answers[:] = [(dict(basic, quoteType="ETF"), M401)]
    d = _data("069500.KS")
    assert d.missing == [] and not AD.GUARD.blocked() and d.info["quoteType"] == "ETF"
    half = dict(basic, quoteType="EQUITY")
    answers[:] = [(half, M401), (INFO, None)]
    d = _data("AAA")
    assert d.missing == [] and d.info["sector"] == "Technology"
    answers[:] = [(half, M401), (half, M404)]                     # 상세 자료가 원래 없는 소형주
    assert _data("BBB").missing == []
    answers[:] = [(half, M401), (half, M401)]
    d = _data("CCC")
    assert d.missing == ["info"] and d.info["shortName"] == "Fake Corp" and not AD.GUARD.blocked()
    answers[:] = [(half, M401), (half, M401)]                     # 보관분이 있으면 그것을 쓴다
    d = _data("AAA")
    assert d.missing == [] and d.info["sector"] == "Technology" and answers == []


def test_store_limit_holds_while_blocked(fake, monkeypatch):
    monkeypatch.setattr(AD.STORE, "max", 5)
    fake.fail = {"*": M429}
    for i in range(12):
        _data(f"T{i}")
    assert len(AD.STORE._d) <= 5


def test_info_refused_twice_is_a_block(fake):
    fake.fail = {"info": M401, "trend": M401}
    d = _data()
    assert AD.GUARD.blocked() and "info" in d.missing and fake.count["info"] == 2


def test_timeout_marks_missing_without_block(fake):
    fake.fail = {"insider": TimeoutError("read timed out"), "income": M429}
    d = _data()
    assert "insider" in d.missing and d.info["sector"] == "Technology"
    assert d.insider_transactions is None


def test_unknown_error_is_same_as_before(fake):
    fake.fail = {"trend": KeyError("epsRevisions"), "earnings_dates": KeyError("Earnings Date")}
    d = _data()
    assert d.missing == [] and not AD.GUARD.blocked() and d.get_earnings_dates(limit=20) is None


def test_real_yfinance_block_is_detected(monkeypatch):
    """yfinance 가 실제로 남기는 문구로 감지되는지 (가짜 응답: 접속 키 429 · 나머지 401)."""
    import yfinance as yf
    from yfinance.data import YfData
    n = [0]

    class R:
        headers, cookies, ok, url, reason, encoding = {}, {}, False, "", "", "utf-8"

        def __init__(self, code, text):
            self.status_code, self.text, self.content = code, text, text.encode()

        def json(self):
            return json.loads(self.text)

        def raise_for_status(self):
            raise creq.exceptions.HTTPError(f"HTTP Error {self.status_code}: ", 0, self)

    def req(self, method, url, *a, **k):
        n[0] += 1
        if "getcrumb" in url:
            return R(429, "Too Many Requests")
        if "timeseries" in url:
            return R(200, '{"timeseries":{"result":[],"error":null}}')
        return R(401, '{"finance":{"result":null,"error":{"code":"Unauthorized","description":"Invalid Crumb"}}}')
    monkeypatch.setattr(creq.Session, "request", req)
    YfData()._crumb = None
    YfData.cache_get.cache_clear()
    try:
        d = AD.StockData("NEWT", lambda: yf.Ticker("NEWT")).prefetch()
        assert AD.GUARD.blocked() and {"info", "trend", "insider"} <= set(d.missing)
        first, n[0] = n[0], 0
        AD.StockData("NEWT", lambda: yf.Ticker("NEWT")).prefetch()
        assert n[0] == 0 < first
    finally:
        YfData()._crumb = None
        YfData.cache_get.cache_clear()


# ── 4. /api/analyze ───────────────────────────────────────────────────────────
def _prices(n=800):
    rng = np.random.default_rng(3)
    c = 100 * np.exp(np.cumsum(rng.normal(0.0004, 0.015, n)))
    ix = pd.bdate_range(end=TODAY, periods=n + 1, tz="America/New_York")[-n:]      # 주말에 돌리면 pandas 가 1개 적게 주므로 넉넉히 만들어 자른다
    return pd.DataFrame({"Open": c * 0.998, "High": c * 1.01, "Low": c * 0.99, "Close": c, "Volume": rng.integers(1e6, 5e6, n).astype(float)}, index=ix)


@pytest.fixture
def route(fake, monkeypatch):
    px = _prices()
    log = {"price": [], "put": [], "verdict": []}

    def price(t, interval, bars, yf_period="max"):
        log["price"].append(interval)
        if t == "ZZNONE":
            return None, None
        if interval == "1wk":
            return px.resample("W-FRI").agg({"Open": "first", "High": "max", "Low": "min", "Close": "last", "Volume": "sum"}), "yfinance"
        return px.copy(), "yfinance"
    monkeypatch.setattr(A, "_get_price_df", price)
    monkeypatch.setattr(A.yf, "Ticker", fake)
    monkeypatch.setattr(A.toss_api, "is_enabled", lambda: False)
    monkeypatch.setattr(A, "_is_market_open", lambda t: False)
    monkeypatch.setattr(A, "fetch_market_context", lambda kr: {})
    monkeypatch.setattr(A, "get_macro_snapshot", lambda kr=False, **k: {"tnx": {"value": 4.2}, "gold": None, "dxy": None, "regime": A.macro_mod.macro_regime()})
    monkeypatch.setattr(A.ai_cache, "get", lambda *a, **k: None)
    monkeypatch.setattr(A.ai_cache, "put", lambda key, *a, **k: log["put"].append(key))
    monkeypatch.setattr(A, "_record_verdict_view", lambda t, *a: log["verdict"].append(t))
    log["get"] = lambda t="ORCL": A.app.test_client().get(f"/api/analyze?ticker={t}")
    return log


def _wait_bg():
    [f.result(5) for f in [A._BG_EXEC.submit(lambda: None) for _ in range(12)]]


def _strip(j):
    j["stock"].pop("fetched_at", None)
    return json.dumps(j, sort_keys=True)


def test_route_same_result_parallel_or_one_by_one(route, fake, monkeypatch, _clean):
    fake.meter = Meter()
    r = route["get"]()
    assert r.status_code == 200
    par = r.get_json()
    assert 2 <= fake.meter.peak <= 4 and par["stock"]["fund_missing"] == []
    assert {k: v for k, v in fake.count.items() if k in ALL_PARTS} == ALL_PARTS      # 항목마다 1번
    assert fake.count.get("fast_info") == 1 and route["price"] == ["1d", "1wk"]
    assert par["stock"]["eps_quarters"] and par["stock"]["dcf"] and par["analysis"]["score"] is not None
    AD.STORE.clear()
    A._ANALYZE_CACHE.clear()
    monkeypatch.setattr(AD.StockData, "prefetch", lambda self, **k: self)            # 미리 받지 않고 예전처럼 차례로
    seq = route["get"]().get_json()
    drop = ("us_session_kst", "next_session_in")
    [j.pop(k, None) for j in (par, seq) for k in drop]
    assert _strip(par) == _strip(seq)
    assert _clean == []                              # 바깥으로 나간 요청 없음


def test_route_missing_result_is_short_lived_and_not_recorded(route, fake):
    assert route["get"]().get_json()["stock"]["fund_missing"] == []
    _wait_bg()
    assert route["verdict"] == ["ORCL"] and any(k.startswith("analysis_body") for k in route["put"])
    A._ANALYZE_CACHE.clear()
    AD.STORE.clear()
    route["put"].clear(), route["verdict"].clear()
    fake.fail = {"*": M429}
    j = route["get"]().get_json()
    assert "info" in j["stock"]["fund_missing"]
    _wait_bg()
    assert route["verdict"] == [] and route["put"] == []
    assert A._analyze_body_ttl(j["stock"]) == 60 and A._analyze_body_ttl({"is_market_open": True, "fund_missing": []}) == 300
    ts = A._ANALYZE_CACHE[("ORCL", "1d")]
    assert A._analyze_cache_fresh(ts, "ORCL")
    assert not A._analyze_cache_fresh((ts[0] - 61, *ts[1:]), "ORCL")


def test_unknown_ticker_without_price_sends_nothing_else(route, fake):
    assert route["get"]("ZZNONE").status_code == 404
    assert route["price"] == ["1d"] and fake.count == {}


def test_toss_weekly_waits_for_daily(route, monkeypatch):
    """토스 주봉은 일봉 캐시로 만들므로 같은 작업 안에서 일봉 다음에 받는다."""
    monkeypatch.setattr(A.toss_api, "is_enabled", lambda: True)
    monkeypatch.setattr(A.toss_api, "is_eligible", lambda t: True)
    who = []
    base = A._get_price_df
    monkeypatch.setattr(A, "_get_price_df", lambda *a, **k: (who.append((a[1], threading.current_thread().name)), base(*a, **k))[1])
    data, (df, src) = A._prefetch_analysis("ORCL", "1d", 800, "max")
    assert [w[0] for w in who] == ["1d", "1wk"] and who[0][1] == who[1][1] and len(df) == 800
    assert data.take("week", lambda: "다시 받음")[1] == "yfinance"


def test_extra_reuses_company_info(route, fake, monkeypatch):
    route["get"]()
    fake.count.clear()
    seen = {}
    monkeypatch.setattr(A, "fetch_news", lambda s: [])
    monkeypatch.setattr(A, "fetch_analysts", lambda s, info: seen.update(info=info) or {})
    monkeypatch.setattr(A, "get_stock_insight", lambda *a, **k: {})
    monkeypatch.setattr(A, "fetch_company_overview", lambda *a: seen.update(cached_only=a[5]))
    assert A.app.test_client().get("/api/analyze/extra?ticker=ORCL").status_code == 200
    assert seen["info"]["sector"] == "Technology" and seen["cached_only"] is False and fake.count == {}


def test_company_overview_not_generated_from_missing_data(monkeypatch):
    monkeypatch.setattr(A.ai_cache, "get", lambda *a, **k: None)
    monkeypatch.setattr(A, "_generate_company_overview", lambda *a: pytest.fail("빈 자료로 만들면 안 됨"))
    assert A.fetch_company_overview("ORCL", "Oracle", {}, [], "USD", True) is None


# ── 5. 낭비 제거 ──────────────────────────────────────────────────────────────
def test_month_compare_equals_old_day_compare():
    months = [f"{y}-{m:02d}" for y in range(2018, 2029) for m in range(1, 13)]
    ts = [pd.Timestamp(m + "-01") for m in months]
    for a, ta in zip(months, ts):
        for b, tb in zip(months, ts):
            old = abs((tb - ta).days) <= 45
            assert A._near_period_exists(a, {b: 1}) == old, (a, b)
            assert (A._match_estimate(a, {b: 7}) == 7) == old, (a, b)
    est = {"2026-10": 1, "2026-08": 2, "2026-09": 3}
    assert A._match_estimate("2026-09", est) == 3 and A._match_estimate("2026-11", est) == 1 and A._match_estimate("2026-07", est) == 2
    assert A._match_estimate("2026-09", {"2026-10": 1, "2026-08": 2}) == 1       # 여러 개면 먼저 온 값
    assert not A._near_period_exists("bad", {"2026-09": 1}) and A._match_estimate("2026-09", {"bad": 1}) is None


class Resp:
    status_code = 200

    def __init__(self, j):
        self._j = j

    def json(self):
        return self._j


def test_naver_quote_shared_with_krx_ref(monkeypatch):
    d = {"itemCode": "005930", "closePrice": "71,200", "compareToPreviousClosePrice": "-800", "fluctuationsRatio": "-1.11", "marketStatus": "CLOSE",
         "localTradedAt": "2026-12-23T16:10:05+09:00", "accumulatedTradingVolumeRaw": "12345678", "accumulatedTradingVolume": "12,345,678"}
    urls = []
    monkeypatch.setattr(requests, "get", lambda url, **k: (urls.append(url), Resp({"datas": [d]}))[1])
    want = A.krx_ref.refs(["005930.KS"])["005930.KS"]              # krx_ref 가 직접 받은 값
    A.krx_ref._CACHE.clear()
    assert A.fetch_naver_realtime_price("005930")["current_price"] == 71200.0
    n = len(urls)
    assert A.krx_ref.refs(["005930.KS"])["005930.KS"] == want and len(urls) == n == 2      # 같은 값 · 추가 요청 없음


def test_naver_annual_cached(monkeypatch):
    j = {"financeInfo": {"trTitleList": [{"key": "202512", "isConsensus": "N"}], "rowList": [{"title": "EPS", "columns": {"202512": {"value": "5,000"}}}]}}
    urls = []
    monkeypatch.setattr(requests, "get", lambda url, **k: (urls.append(url), Resp(j))[1])
    a = A.fetch_naver_fundamentals("005930")
    a["eps"] = 0
    assert A.fetch_naver_fundamentals("005930") == {"eps": 5000.0} and len(urls) == 1


def test_dart_years_cached_and_errors_short(monkeypatch):
    monkeypatch.setenv("DART_API_KEY", "x")
    monkeypatch.setattr(A, "_load_dart_corp_codes", lambda: {"005930": "00126380"})
    y0, y1 = A.dart_years()
    calls, bad = [], [False]

    def get(url, params=None, **k):
        y, r = int(params["bsns_year"]), params["reprt_code"]
        calls.append((y, r, params["fs_div"]))
        if bad[0]:
            return Resp({"status": "020", "message": "요청 제한을 초과하였습니다."})
        if y == y1 and r in ("11014", "11011"):
            return Resp({"status": "013", "message": "조회된 데이타가 없습니다."})
        q = {"11013": 1, "11012": 2, "11014": 3, "11011": 4}[r]
        amt = 1000 if q == 4 else 100 * q
        cum = {1: 100, 2: 300, 3: 600}.get(q)
        return Resp({"status": "000", "list": [{"account_nm": "매출액", "thstrm_amount": str(amt), "thstrm_add_amount": str(cum or "")},
                                               {"account_nm": "영업이익", "thstrm_amount": str(amt // 10), "thstrm_add_amount": str(cum // 10 if cum else "")}]})
    monkeypatch.setattr(requests, "get", get)
    AD.run_jobs([(y, lambda y=y: A.prefetch_dart_year("005930", y)) for y in A.dart_years()])
    n = len(calls)
    out = A.fetch_dart_quarterly("005930")
    assert len(calls) == n == 4 + 2 + 4                 # 자료 없는 분기는 연결 · 별도 두 번 확인 (예전과 같음)
    assert out["rev_act"] == {f"{y0}-03": 100, f"{y0}-06": 200, f"{y0}-09": 300, f"{y0}-12": 400, f"{y1}-03": 100, f"{y1}-06": 200}
    assert out["oi_act"][f"{y0}-12"] == 40
    ttl = lambda: A._DART_YEAR_CACHE[("005930", y0)][1]
    assert ttl() == A._KR_QUARTERLY_TTL
    A._DART_YEAR_CACHE.clear()
    bad[0] = True
    assert A.fetch_dart_quarterly("005930") == {"rev_act": {}, "oi_act": {}} and ttl() == A._KR_EMPTY_TTL


def test_summary_translation_cached(monkeypatch):
    n = []
    monkeypatch.setattr(A, "_translate_ko", lambda t, max_chars=0: (n.append(1), "한글 소개" if t == "ok" else t)[1])
    assert [A._summary_ko("ok"), A._summary_ko("ok")] == ["한글 소개"] * 2 and len(n) == 1
    assert A._summary_ko("fail") == "fail" and A._summary_ko("fail") == "fail" and len(n) == 3      # 실패한 번역은 보관하지 않음


# ── 6. 화면 ───────────────────────────────────────────────────────────────────
def test_missing_note_in_page():
    html, js = _read("templates", "index.html"), _read("static", "js", "main.js")
    assert 'id="fundMissing" class="fund-missing" hidden' in html and "재무 자료 일부 누락" in html
    assert "fm.hidden = !(stock.fund_missing && stock.fund_missing.length)" in js
    assert ".fund-missing[hidden] { display: none; }" in _read("static", "css", "style.css")
    assert ver(html, "main.js") >= 187 and sw_ver(_read("static", "service-worker.js")) >= 305


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
