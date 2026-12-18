"""아레나 M17: 국내 · 미국 ETF 종목명 — 정적 사전(kr_etf_names.json · us_name_ko.json) + 국내 네이버 폴백 캐시.
네트워크 없음 (requests.get 은 monkeypatch, ai_cache 는 메모리 가짜로 바꿔 끼운다)."""
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
for k in ("BOT_SCHEDULER", "SECTORMAP_SCHEDULER", "SCREENER_SCHEDULER", "TRENDS_SCHEDULER", "ARENA_SCHEDULER"):
    os.environ.setdefault(k, "0")
os.environ.setdefault("DISCLOSURES_ENABLED", "0")
os.environ.setdefault("FLASK_SECRET_KEY", "test-only-key")

import pytest

import app as A
from services import arena_exchange as EX


def _load(name):
    with open(os.path.join(ROOT, "data", name), encoding="utf-8") as f:
        return json.load(f)


class _Resp:
    def __init__(self, status, body):
        self.status_code, self._body = status, body

    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


@pytest.fixture
def net(monkeypatch):
    """requests.get · ai_cache 가짜 — 호출 기록과 응답 큐."""
    calls, store, queue = [], {}, []

    def fake_get(url, headers=None, timeout=None, **kw):
        calls.append((url, headers, timeout))
        nxt = queue.pop(0) if queue else _Resp(500, {})
        if isinstance(nxt, Exception):
            raise nxt
        return nxt

    def fake_cache_get(key, use_mem=True):
        v = store.get(key)
        return (v["payload"], None) if v else None

    def fake_cache_put(key, ticker, cache_type, payload, model=None, ttl_seconds=None, use_mem=True, **kw):
        store[key] = {"payload": payload, "ttl": ttl_seconds, "type": cache_type}

    monkeypatch.setattr(A.requests, "get", fake_get)
    monkeypatch.setattr(A.ai_cache, "get", fake_cache_get)
    monkeypatch.setattr(A.ai_cache, "put", fake_cache_put)
    A._KR_NAME_MEM.clear()
    yield {"calls": calls, "store": store, "queue": queue}
    A._KR_NAME_MEM.clear()


def test_m17_static_dicts_parse_and_contain_required():
    kr = _load("kr_etf_names.json")
    us = _load("us_name_ko.json")
    assert 40 <= len(kr) <= 50
    assert kr["091160.KS"] == "KODEX 반도체" and kr["069500.KS"] == "KODEX 200" and kr["114800.KS"] == "KODEX 인버스"
    assert all(re.match(r"^\d{6}\.KS$", k) for k in kr), "모든 키는 6자리 숫자 + .KS"
    assert all(EX.is_kr_etf(v) for v in kr.values()), "모든 값이 운용사 브랜드로 시작 (is_kr_etf True)"
    assert us["QQQ"] == "나스닥100 ETF" and us["SPY"] == "S&P500 ETF" and us["SOXL"] == "반도체 3배 레버리지"
    assert list(us) == sorted(us), "us_name_ko.json 알파벳 정렬 유지"
    assert us["NVDA"] == "엔비디아", "기존 키 그대로"
    assert "091160.KS" in A._KR_ETF_NAMES


def test_m17_kr_etf_from_static_dict_without_network(net):
    nm = A._arena_name_of("091160.KS")
    assert nm == "KODEX 반도체"
    assert EX.is_kr_etf(nm) is True
    assert A._arena_name_of("122630.ks") == "KODEX 레버리지"
    assert any(k in A._arena_name_of("122630.KS") for k in EX.KR_LEV_KW), "레버리지 키워드로 국내 레버리지 판별 가능"
    assert net["calls"] == [], "정적 사전 히트는 외부 호출 0"


def test_m17_stock_db_first(net):
    sym = next(s["symbol"] for s in A.STOCK_DB if s["symbol"].endswith(".KS") and s.get("name"))
    assert A._arena_name_of(sym) == A._stock_name(sym, "KR")
    assert net["calls"] == []


def test_m17_naver_fallback_cached(net):
    net["queue"].append(_Resp(200, {"stockName": "테스트ETF종목"}))
    assert A._arena_name_of("999901.KS") == "테스트ETF종목"
    assert len(net["calls"]) == 1
    url, headers, timeout = net["calls"][0]
    assert url == "https://m.stock.naver.com/api/stock/999901/basic"
    assert headers == {"User-Agent": "Mozilla/5.0"} and timeout == 2.5
    assert net["store"]["kr_name:999901"]["ttl"] == 30 * 86400
    # 2회차 — 메모리 히트, 외부 호출 0
    assert A._arena_name_of("999901.KS") == "테스트ETF종목"
    assert len(net["calls"]) == 1
    # 메모리를 비워도 ai_cache 히트, 외부 호출 0
    A._KR_NAME_MEM.clear()
    assert A._arena_name_of("999901.KQ") == "테스트ETF종목"
    assert len(net["calls"]) == 1


@pytest.mark.parametrize("bad", [_Resp(500, {}), _Resp(200, {"stockName": ""}), _Resp(200, ValueError("bad json")),
                                 TimeoutError("timeout")])
def test_m17_naver_fallback_negative_cache_fail_soft(net, bad):
    net["queue"].append(bad)
    assert A._arena_name_of("999902.KS") == "999902.KS", "실패면 티커 그대로 (예외 없음)"
    assert len(net["calls"]) == 1
    assert net["store"]["kr_name:999902"]["ttl"] == 600 and net["store"]["kr_name:999902"]["payload"] == {"name": ""}
    assert A._arena_name_of("999902.KS") == "999902.KS"
    assert len(net["calls"]) == 1, "10분 네거티브 캐시 — 재호출 없음"
    A._KR_NAME_MEM.clear()
    assert A._lookup_kr_name_fallback("999902.KS") == ""
    assert len(net["calls"]) == 1, "ai_cache 네거티브 캐시도 재호출 없음"


def test_m17_fallback_rejects_bad_code(net):
    assert A._lookup_kr_name_fallback("ABCDEF.KS") == "", "첫 글자는 숫자"
    assert A._lookup_kr_name_fallback("12345.KS") == ""
    assert A._lookup_kr_name_fallback("0080G01.KS") == ""
    assert A._lookup_kr_name_fallback("0080-0.KS") == ""
    assert A._lookup_kr_name_fallback("") == ""
    assert net["calls"] == []


def test_m17_mem_cache_bounded(net):
    for i in range(A._KR_NAME_MEM_MAX + 20):
        A._kr_name_mem_put(f"{i:06d}", "x", 60)
    assert len(A._KR_NAME_MEM) == A._KR_NAME_MEM_MAX


def test_m17_us_etf_names(net):
    assert A._arena_name_of("QQQ") == "나스닥100 ETF"
    assert A._arena_name_of("SPY") == "S&P500 ETF"
    assert A._arena_name_of("NVDA").endswith("(엔비디아)"), "기존 '영문 (한글)' 표시 유지"
    assert net["calls"] == []


def test_m17_us_leverage_still_rejected():
    for t in ("TQQQ", "SQQQ", "SOXL", "SOXS"):
        with pytest.raises(EX.ArenaError) as e:
            EX.check_eligibility(t, "US", A._arena_name_of(t), {})
        assert e.value.code == "leveraged_or_inverse"
    EX.check_eligibility("QQQ", "US", A._arena_name_of("QQQ"), {})


def test_m17_alnum_code_fallback(net):
    """신규 영숫자 ETF 코드(0080G0)도 TICKER_RE["KR"] 와 같은 규칙으로 폴백 · 캐시 대상."""
    assert EX.TICKER_RE["KR"].match("0080G0.KS")
    net["queue"].append(_Resp(200, {"stockName": "KODEX 방산TOP10"}))
    nm = A._arena_name_of("0080G0.KS")
    assert nm == "KODEX 방산TOP10" and EX.is_kr_etf(nm)
    assert net["calls"][0][0] == "https://m.stock.naver.com/api/stock/0080G0/basic"
    assert net["store"]["kr_name:0080G0"]["ttl"] == 30 * 86400
    assert A._arena_name_of("0080g0.KS") == "KODEX 방산TOP10", "소문자 입력도 같은 캐시 키"
    assert len(net["calls"]) == 1
