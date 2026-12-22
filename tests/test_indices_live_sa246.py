"""sa-v246 홈 주요 지수 개편 · 열린 장 15초 경량 실시간 갱신 단위 테스트 (네트워크 없음).

실행:  python -m pytest tests/test_indices_live_sa246.py -q   (또는 python tests/test_indices_live_sa246.py)
"""
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for k in ("BOT_SCHEDULER", "SECTORMAP_SCHEDULER", "SCREENER_SCHEDULER", "TRENDS_SCHEDULER"):
    os.environ.setdefault(k, "0")
os.environ.setdefault("DISCLOSURES_ENABLED", "0")
os.environ.setdefault("FLASK_SECRET_KEY", "test-only-key")

import pandas as pd

import app as A
import services.toss_api as T
from analysis import macro as M

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 네이버 실제 응답에서 필요한 필드만 고정 (2026-12-16 확인)
NAVER_FX_RISING = {"isSuccess": True, "result": {
    "reutersCode": "FX_USDKRW", "closePrice": "1,356.10", "fluctuations": "15.10", "fluctuationsRatio": "1.13",
    "fluctuationsType": {"code": "2", "text": "상승", "name": "RISING"}, "marketStatus": "OPEN"}}
NAVER_FX_FALLING = {"isSuccess": True, "result": {
    "reutersCode": "FX_USDKRW", "closePrice": "1,341.00", "fluctuations": "7.00", "fluctuationsRatio": "0.52",
    "fluctuationsType": {"code": "5", "text": "하락", "name": "FALLING"}, "marketStatus": "OPEN"}}
NAVER_KOSPI = {"itemCode": "KOSPI", "closePrice": "4,993.93", "compareToPreviousClosePrice": "-16.11",
               "compareToPreviousPrice": {"code": "5", "text": "하락", "name": "FALLING"}, "fluctuationsRatio": "-0.32",
               "marketStatus": "OPEN"}
NAVER_INX = {"closePrice": "6,893.46", "compareToPreviousPrice": {"code": "5", "text": "하락", "name": "FALLING"},
             "fluctuationsRatio": "-1.30", "marketStatus": "CLOSE", "delayTime": 0, "delayTimeName": "실시간"}


class _State:
    """테스트마다 app 전역(캐시 · 쿨다운 · 패치 대상)을 저장했다가 되돌린다."""
    def __enter__(self):
        self.saved = {
            "live_fetch": A._live_fetch, "naver_json": A._naver_json, "status": A.market_hours.market_status,
            "dl": A.yf.download, "is_enabled": T.is_enabled, "ind": T.get_market_indicator_prices,
            "get_token": T._get_token, "req": T._req,
            "ov": dict(A._MARKET_OVERVIEW_CACHE), "live": dict(A._INDICES_LIVE_CACHE),
            "fail": dict(A._INDICES_SRC_FAIL), "lead": dict(M._LEAD), "intra": dict(A._INTRADAY_SPARK_CACHE),
        }
        A._INTRADAY_SPARK_CACHE.update(ts=0.0, tried=0.0, items={})
        A._INDICES_LIVE_CACHE.update(ts=0.0, items={}, tried={})
        A._INDICES_SRC_FAIL.clear()
        A._MARKET_OVERVIEW_CACHE.update(ts=0.0, data=None)
        M._LEAD.update(data=None, exp=0.0, busy=True)          # 선행지표 백그라운드 갱신 스레드 차단
        T.is_enabled = lambda: False
        A._naver_json = _no_network
        return self

    def __exit__(self, *exc):
        s = self.saved
        A._live_fetch, A._naver_json, A.market_hours.market_status = s["live_fetch"], s["naver_json"], s["status"]
        A.yf.download = s["dl"]
        T.is_enabled, T.get_market_indicator_prices, T._get_token, T._req = s["is_enabled"], s["ind"], s["get_token"], s["req"]
        A._MARKET_OVERVIEW_CACHE.clear(); A._MARKET_OVERVIEW_CACHE.update(s["ov"])
        A._INDICES_LIVE_CACHE.clear(); A._INDICES_LIVE_CACHE.update(s["live"])
        A._INDICES_SRC_FAIL.clear(); A._INDICES_SRC_FAIL.update(s["fail"])
        M._LEAD.clear(); M._LEAD.update(s["lead"])
        A._INTRADAY_SPARK_CACHE.update(s["intra"])
        return False


def _no_network(*_a, **_k):
    raise AssertionError("테스트에서 실제 네이버 호출 금지")


def _status(kr_open, us_open):
    return lambda m, now=None: {"open": kr_open if m == "KR" else us_open, "holiday": None, "early_close": False,
                                "label": "장중", "session": None}


def _fake_download(symbols, **_k):
    """2개월 일봉: 어제까지 30거래일 (오늘 봉 없음 — 미국 장 시작 전 상황)."""
    idx = pd.bdate_range(end=pd.Timestamp.now().normalize() - pd.Timedelta(days=1), periods=30)
    cols = {}
    for s in symbols.split():
        base = {"^VIX": 18.0, "^TNX": 4.2, "GC=F": 3700.0, "DX-Y.NYB": 104.0, "^GSPC": 6800.0, "^IXIC": 23000.0,
                "^KS11": 4900.0, "^KQ11": 900.0, "KRW=X": 1350.0}.get(s, 100.0)
        cols[(s, "Close")] = [base * (1 + 0.002 * i) for i in range(len(idx))]   # 어제가 주말이면 pandas 3 는 29개
    return pd.DataFrame(cols, index=idx)


def _sample_cache(ts, kospi=100.0):
    return {"indices": [
        {"symbol": "^KS11", "label": "KOSPI", "market": "KR", "kind": "index", "value": kospi, "change_pct": 0.5, "ts": ts,
         "trend": {"close": 99.0, "ma20": 95.0, "ret5": 1.0}},
        {"symbol": "^GSPC", "label": "S&P 500", "market": "US", "kind": "index", "value": 6800.0, "change_pct": -0.2, "ts": ts,
         "trend": {"close": 6790.0, "ma20": 6700.0, "ret5": 0.4}},
        {"symbol": "^VIX", "label": "VIX", "market": "US", "kind": "vix", "value": 18.0, "change_pct": 1.0, "ts": ts, "trend": None},
    ], "macro": {}, "leading_indicators": {"ok": 1}, "regime": None, "breadth": {}}


# ── 1) 지수 순서 ─────────────────────────────────────────────────────────────
def test_overview_indices_order():
    assert [(s, l, m, k) for s, l, m, k in A._OVERVIEW_INDICES] == [
        ("^KS11", "KOSPI", "KR", "index"), ("^KQ11", "KOSDAQ", "KR", "index"),
        ("^GSPC", "S&P 500", "US", "index"), ("^IXIC", "나스닥", "US", "index"),
        ("KRW=X", "USD/KRW", "KR", "fx"), ("^VIX", "VIX", "US", "vix")]


# ── 2) AI 봇 미국 추세 보존: 실시간 값은 표시만, trend 는 Yahoo 일봉만 ─────────────
def test_us_trend_is_yahoo_only_before_open():
    with _State():
        A.yf.download = _fake_download
        live = {"^KS11": {"value": 5100.0, "change_pct": 1.2, "src": "toss"},
                "^GSPC": {"value": 9999.0, "change_pct": 3.0, "src": "naver_us"},
                "^IXIC": {"value": 30000.0, "change_pct": 2.0, "src": "naver_us"}}
        A._live_fetch = lambda syms, *a, **k: {s: live[s] for s in syms if s in live}
        p = A._market_overview_payload(force_refresh=True)
        data = _fake_download(" ".join(s for s, *_ in A._OVERVIEW_INDICES))
        by = {it["symbol"]: it for it in p["indices"]}
        assert by["^GSPC"]["value"] == 9999.0                                           # 화면 값은 실시간
        assert by["^GSPC"]["trend"] == A._index_trend_from(data, "^GSPC", "US", None)    # 추세는 Yahoo 일봉만
        assert by["^GSPC"]["trend"] != A._index_trend_from(data, "^GSPC", "US", 9999.0)
        assert by["^IXIC"]["trend"] == A._index_trend_from(data, "^IXIC", "US", None)
        assert by["^KS11"]["trend"] == A._index_trend_from(data, "^KS11", "KR", 5100.0)  # 한국은 실시간을 오늘 봉으로
        assert by["^KQ11"]["value"] == round(_fake_download("^KQ11")[("^KQ11", "Close")].iloc[-1], 2)   # live 없으면 Yahoo
        assert A._INDICES_LIVE_CACHE["items"]["^GSPC"]["value"] == 9999.0              # live 캐시에도 저장


def test_overview_reuses_live_within_30s():
    with _State():
        A.yf.download = _fake_download
        A._live_store({s: {"value": 1.0 + i, "change_pct": 0.1} for i, s in enumerate(A._INDICES_LIVE_KR + A._INDICES_LIVE_US)})
        calls = []
        A._live_fetch = lambda syms, *a, **k: (calls.append(list(syms)), {})[1]
        A._market_overview_payload(force_refresh=True)
        assert calls == []                                                               # 30초 안 값은 재사용


# ── 3) 네이버 파싱 (환율 · 지수) ────────────────────────────────────────────────
def test_naver_fx_and_index_parse():
    assert A._parse_naver_fx(NAVER_FX_RISING) == {"value": 1356.1, "change_pct": 1.13}
    assert A._parse_naver_fx(NAVER_FX_FALLING) == {"value": 1341.0, "change_pct": -0.52}     # 하락인데 양수 → 음수
    assert A._parse_naver_fx({"result": {"closePrice": "", "fluctuationsRatio": "1"}}) is None
    assert A._parse_naver_fx({"isSuccess": False}) is None
    assert A._parse_naver_index_basic(NAVER_KOSPI) == {"value": 4993.93, "change_pct": -0.32}
    assert A._parse_naver_index_basic(dict(NAVER_KOSPI, fluctuationsRatio="0.32")) == {"value": 4993.93, "change_pct": -0.32}
    lower = dict(NAVER_KOSPI, fluctuationsRatio="30.00", compareToPreviousPrice={"name": "LOWER_LIMIT"})
    assert A._parse_naver_index_basic(lower)["change_pct"] == -30.0
    rising = dict(NAVER_KOSPI, fluctuationsRatio="0.45", compareToPreviousPrice={"name": "RISING"})
    assert A._parse_naver_index_basic(rising)["change_pct"] == 0.45
    assert A._parse_naver_index_basic(NAVER_INX) == {"value": 6893.46, "change_pct": -1.3}


# ── 4) /api/market/indices-live ───────────────────────────────────────────────
def test_indices_live_closed_zero_calls_and_cold_start():
    with _State():
        calls = []
        A._live_fetch = lambda syms, *a, **k: (calls.append(list(syms)), {})[1]
        A.market_hours.market_status = _status(False, False)
        c = A.app.test_client()
        r = c.get("/api/market/indices-live")
        j = r.get_json()
        assert r.status_code == 200 and j == {"indices": [], "kr_open": False, "us_open": False}   # 콜드 스타트
        assert "no-store" in r.headers.get("Cache-Control", "")
        A._MARKET_OVERVIEW_CACHE.update(ts=time.time(), data=_sample_cache(time.time()))
        j = c.get("/api/market/indices-live").get_json()
        assert calls == []                                                               # 마감: 외부 호출 0
        assert [it["symbol"] for it in j["indices"]] == ["^KS11", "^GSPC", "^VIX"]
        assert set(j["indices"][0]) == {"symbol", "label", "market", "kind", "value", "change_pct"}


def test_indices_live_market_filter():
    with _State():
        calls = []
        A._live_fetch = lambda syms, *a, **k: (calls.append(list(syms)), {s: {"value": 7.0, "change_pct": 0.7} for s in syms})[1]
        c = A.app.test_client()
        A.market_hours.market_status = _status(True, False)
        j = c.get("/api/market/indices-live").get_json()
        assert calls == [["^KS11", "^KQ11", "KRW=X"]] and j["kr_open"] and not j["us_open"]
        assert {it["symbol"] for it in j["indices"]} == {"^KS11", "^KQ11", "KRW=X"}           # 콜드 스타트: live 값만
        calls.clear()
        A._INDICES_LIVE_CACHE.update(ts=0.0, items={}, tried={})
        A.market_hours.market_status = _status(False, True)
        c.get("/api/market/indices-live")
        assert calls == [["^GSPC", "^IXIC"]]                                             # 미국 장중: 미국 지수만 (VIX 제외)


def test_indices_live_15s_cache():
    with _State():
        calls = []
        A._live_fetch = lambda syms, *a, **k: (calls.append(list(syms)), {s: {"value": 7.0, "change_pct": 0.7} for s in syms})[1]
        A.market_hours.market_status = _status(True, False)
        c = A.app.test_client()
        c.get("/api/market/indices-live"); c.get("/api/market/indices-live")
        assert len(calls) == 1                                                           # 15초 안: 다시 안 받음
        old = time.time() - 16
        A._INDICES_LIVE_CACHE["items"] = {s: dict(v, ts=old) for s, v in A._INDICES_LIVE_CACHE["items"].items()}
        A._INDICES_LIVE_CACHE["tried"] = {s: old for s in A._INDICES_LIVE_CACHE["tried"]}
        c.get("/api/market/indices-live")
        assert len(calls) == 2                                                           # 15초 지나면 1번 더
        # 실패한 시도도 15초 안에는 다시 하지 않음
        A._INDICES_LIVE_CACHE.update(ts=0.0, items={}, tried={})
        A._live_fetch = lambda syms, *a, **k: (calls.append(list(syms)), {})[1]
        c.get("/api/market/indices-live"); c.get("/api/market/indices-live")
        assert len(calls) == 3


def test_indices_live_nonblocking_lock():
    with _State():
        calls = []
        A._live_fetch = lambda syms, *a, **k: (calls.append(list(syms)), {})[1]
        A.market_hours.market_status = _status(True, True)
        A._MARKET_OVERVIEW_CACHE.update(ts=time.time(), data=_sample_cache(time.time()))
        assert A._INDICES_LIVE_LOCK.acquire(blocking=False)                            # 다른 요청이 갱신 중
        try:
            t0 = time.time()
            j = A.app.test_client().get("/api/market/indices-live").get_json()
            assert time.time() - t0 < 1.0 and calls == []                              # 기다리지 않고 기존 캐시
            assert j["indices"][0]["value"] == 100.0
        finally:
            A._INDICES_LIVE_LOCK.release()
        assert A._refresh_indices_live(["^KS11"]) is True and calls == [["^KS11"]]      # 락이 풀리면 정상 갱신


# ── 5) 소스 우선순위 · 쿨다운 ──────────────────────────────────────────────────
def test_toss_disabled_is_not_a_failure():
    with _State():
        T.is_enabled = lambda: False
        T.get_market_indicator_prices = _no_network
        A._naver_json = lambda url, timeout: NAVER_KOSPI
        got = A._live_fetch(["^KS11"])
        assert got["^KS11"] == {"value": 4993.93, "change_pct": -0.32, "src": "naver_kr"}
        assert "toss" not in A._INDICES_SRC_FAIL                                        # 미설정은 쿨다운 대상 아님


def test_toss_failure_cooldown_and_naver_fallback():
    with _State():
        T.is_enabled = lambda: True
        tcalls, ncalls = [], []
        T.get_market_indicator_prices = lambda syms, timeout=3.0: (tcalls.append(list(syms)), {})[1]   # 401 등 → {}
        A._naver_json = lambda url, timeout: (ncalls.append(url), NAVER_KOSPI)[1]
        got = A._live_fetch(["^KS11", "^KQ11"])
        assert tcalls == [["KOSPI", "KOSDAQ"]] and got["^KS11"]["src"] == "naver_kr" and len(ncalls) == 2
        assert A._INDICES_SRC_FAIL["toss"] > time.time() + 50                           # 60초 쿨다운
        A._live_fetch(["^KS11"])
        assert len(tcalls) == 1                                                          # 쿨다운 중 토스 건너뜀
        # 토스 성공이면 네이버 안 감
        A._INDICES_SRC_FAIL.clear(); ncalls.clear()
        T.get_market_indicator_prices = lambda syms, timeout=3.0: {"KOSPI": {"value": 5000.0, "change_pct": 0.5}}
        got = A._live_fetch(["^KS11"])
        assert got["^KS11"]["src"] == "toss" and ncalls == []


def test_naver_403_cooldown():
    with _State():
        calls = []
        def bad(url, timeout):
            calls.append(url)
            raise RuntimeError("HTTP 403")
        A._naver_json = bad
        assert A._live_fetch(["^GSPC", "^IXIC"]) == {}
        assert len(calls) == 1 and "naver_us" in A._INDICES_SRC_FAIL                    # 첫 실패에서 멈춤 + 쿨다운
        A._live_fetch(["^GSPC", "KRW=X"])
        assert len(calls) == 2 and "FX_USDKRW" in calls[-1]                             # 쿨다운 소스만 건너뜀
        assert "naver_fx" in A._INDICES_SRC_FAIL
        A._naver_json = lambda url, timeout: {"closePrice": "abc"}                     # 파싱 실패도 쿨다운
        A._INDICES_SRC_FAIL.clear()
        assert A._live_fetch(["^KS11"]) == {} and "naver_kr" in A._INDICES_SRC_FAIL


def test_toss_market_indicator_prices():
    with _State():
        T.is_enabled = lambda: True
        seen = {}
        T._get_token = lambda timeout=None: (seen.__setitem__("tok_timeout", timeout), "tok")[1]

        class R:
            def __init__(self, code, body):
                self.status_code, self.body = code, body
            def raise_for_status(self):
                if self.status_code >= 400:
                    raise RuntimeError(f"HTTP {self.status_code}")
            def json(self):
                return self.body

        def req(method, url, **kw):
            seen.update(url=url, params=kw.get("params"), timeout=kw.get("timeout"))
            return R(200, {"result": {"prices": [{"symbol": "KOSPI", "price": "4,993.93", "changeRate": "-0.32"},
                                                 {"symbol": "KOSDAQ", "price": "731.26"}]}})   # 등락률 없음 → 제외
        T._req = req
        out = T.get_market_indicator_prices(["KOSPI", "KOSDAQ"], timeout=3.0)
        assert out == {"KOSPI": {"value": 4993.93, "change_pct": -0.32}}
        assert seen["url"].endswith("/api/v1/market-indicators/prices") and seen["params"] == {"symbols": "KOSPI,KOSDAQ"}
        assert seen["timeout"] == 3.0 and seen["tok_timeout"] == 3.0                    # 토큰 · 본 요청 모두 timeout
        T._req = lambda *a, **k: R(401, {})
        assert T.get_market_indicator_prices(["KOSPI"]) == {}                            # 401 → 예외 없이 {}
        T.is_enabled = lambda: False
        assert T.get_market_indicator_prices(["KOSPI"]) == {}


# ── 6) overview 응답: 더 최신 live 값만 덮어쓰기 (trend · 공유 캐시 보존) ──────────────
def test_overview_overlays_newer_live_keeps_trend():
    with _State():
        A._live_fetch = _no_network
        t_old = time.time() - 40
        A._MARKET_OVERVIEW_CACHE.update(ts=time.time(), data=_sample_cache(t_old))
        A._live_store({"^KS11": {"value": 101.5, "change_pct": 1.9}})
        A.market_hours.market_status = _status(True, False)
        j = A.app.test_client().get("/api/market/overview").get_json()
        ks = next(it for it in j["indices"] if it["symbol"] == "^KS11")
        assert ks["value"] == 101.5 and ks["change_pct"] == 1.9
        assert ks["trend"] == {"close": 99.0, "ma20": 95.0, "ret5": 1.0}                 # trend 그대로
        shared = A._MARKET_OVERVIEW_CACHE["data"]["indices"][0]
        assert shared["value"] == 100.0 and shared["ts"] == t_old                        # 공유 캐시 안 고침
        # 더 오래된 live 값은 덮지 않음
        A._INDICES_LIVE_CACHE["items"]["^KS11"]["ts"] = t_old - 100
        ks = next(it for it in A.app.test_client().get("/api/market/overview").get_json()["indices"] if it["symbol"] == "^KS11")
        assert ks["value"] == 100.0


# ── 7) 서비스 워커 · 에셋 버전 ────────────────────────────────────────────────
def _read(*p):
    with open(os.path.join(ROOT, *p), encoding="utf-8") as f:
        return f.read()


def test_service_worker_network_only_and_versions():
    sw = _read("static", "service-worker.js")
    assert int(re.search(r"CACHE_VERSION = 'sa-v(\d+)'", sw).group(1)) >= 246
    m = re.search(r"if \(([^)]*'/api/market/indices-live'[^)]*)\) \{\s*event\.respondWith\(fetch\(req\)\);\s*return;", sw)
    assert m and "/api/trends/status" in m.group(1)                                     # 런타임 캐시 없이 네트워크만
    assert sw.index("/api/market/indices-live") < sw.index("if (url.pathname.startsWith('/api/')")   # 일반 API 캐시 분기보다 먼저
    for t in ("index", "screener", "ai_bots", "trading", "portfolio"):
        assert int(re.search(r"style\.css\?v=(\d+)", _read("templates", f"{t}.html")).group(1)) >= 238
    assert int(re.search(r"main\.js\?v=(\d+)", _read("templates", "index.html")).group(1)) >= 167


def test_frontend_markup_and_css_static():
    js = _read("static", "js", "main.js")
    css = _read("static", "css", "style.css")
    pr3 = css.index("PR 3 (/ai-bots v2.3 동결")
    for sel in (".md-idx-main", ".md-idx-aux", ".md-idx-pill", "@keyframes mdTickUp", ".md-tick-down"):
        i = css.index(sel)
        assert i < pr3, sel                                                              # 9546행(PR 3 표시) 앞에만
    assert "grid-template-columns: minmax(0, 1fr) 250px" in css
    assert not re.search(r"\.md-idx[\s{:]", css) and ".md-idx-vix" not in css          # 예전 6칸 규칙 제거
    seg = js[: js.index("홈 실시간 속보 · 화제 뉴스 바 (sa-v239)")]
    for k in ("function _patchIndicesInPlace", "async function refreshLiveIndices", "/api/market/indices-live",
              "data-idx-sym", "md-idx-pill-name", "md-idx-pill-right", "AbortController", "prefers-reduced-motion"):
        assert k in seg, k
    assert "실시간" not in seg[seg.index("function _idxSkeleton"):seg.index("function _patchIndicesInPlace")]
    assert "15분 지연" not in js
    lmo = seg[seg.index("async function loadMarketOverview"):]
    lmo = lmo[: lmo.index("\n}\n")]
    assert "document.hidden" not in lmo                                                  # 가드는 setInterval 콜백에만
    assert "if (!document.hidden) loadMarketOverview();" in seg


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for f in fns:
        f()
        print("✓", f.__name__)
    print(f"{len(fns)} passed")
