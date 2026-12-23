"""AI 아레나 M31 — quote_payload s3_fallback 오탐(not_watched) 수정 · arena_spec quote_guide.
네트워크 없음: test_arena_exchange_pr2 의 인메모리 앱 · 가짜 2번 VM · 가짜 토스 재사용. pytest 또는 직접 실행."""
import os
import sys
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
os.environ.setdefault("ARENA_SCHEDULER", "0")

import pytest

import test_arena_exchange_pr2 as P2
import test_arena_mcp_m1 as M1
from services import arena_api, arena_exchange as EX, arena_mcp, arena_quotes

fresh = M1.fresh                                         # autouse: 매 테스트 DB · 캐시 초기화 (P2.fresh 포함)
T = "005930.KS"


def _worker(ticker, reasons, tier=0, status="stale", **kw):
    """2번 VM /internal/quote 응답 흉내 — 사유가 하나라도 있으면 s3_fallback_required 는 항상 true."""
    P2.QUOTES[ticker] = dict({"tier": tier, "status": status, "confirmed_price": None, "stale_duration_sec": 0,
                              "s3_fallback_required": bool(reasons), "s3_reasons": list(reasons)}, **kw)


def _quote(ticker=T, now=None):
    P2.CLOCK["t"] = now or P2.KR_OPEN
    return arena_api.quote_payload(ticker, P2.CLOCK["t"])


@pytest.mark.parametrize("reason", ["not_watched", "not_eligible"])
def test_unwatched_is_not_fallback(reason):
    P2.CLOCK["t"] = P2.KR_OPEN
    P2._toss(T, 70000)
    _worker(T, [reason])
    p = _quote()
    assert (p["status"], p["source"], p["tier"], p["price"]) == ("ok", "toss_s1", 0, "70000.0000")
    assert p["s3_fallback"] is False


@pytest.mark.parametrize("reason", ["stale_60s", "slots_full", "t12_hold", "demoted"])
def test_real_s3_reasons_stay_true(reason):
    P2.CLOCK["t"] = P2.KR_OPEN
    P2._toss(T, 70000)
    _worker(T, [reason])
    assert _quote()["s3_fallback"] is True
    _worker(T, ["not_watched", reason])                                   # 섞여 있어도 비상 사유가 있으면 true
    assert _quote()["s3_fallback"] is True


def test_tier1_stale_over_60s_is_fallback():
    _worker(T, ["stale_60s"], tier=1, confirmed_price="70000", stale_duration_sec=75)
    p = _quote()
    assert (p["tier"], p["status"], p["s3_fallback"]) == (1, "stale", True)
    P2.QUOTES[T]["s3_reasons"] = []                                       # 사유 목록이 비어도 지연 시간으로 판정
    assert _quote()["s3_fallback"] is True
    P2.QUOTES[T].update(stale_duration_sec=30)
    assert _quote()["s3_fallback"] is False


def test_quotes_without_s3_helper_keeps_raw_flag(monkeypatch):
    stub = SimpleNamespace(get_quote=lambda t, now=None: {"price": None, "status": "stale", "s3_required": True})
    monkeypatch.setitem(arena_api.D, "quotes", stub)
    assert _quote()["s3_fallback"] is True


def test_spec_quote_guide():
    g = arena_mcp.spec_payload()["quote_guide"]
    assert set(g) == {"status", "tier_and_source", "s3_fallback", "limit_prices"}
    for key, words in {"status": ("ok", "closed", "stale", "주문 가능"),
                       "tier_and_source": ("toss_s1", "kis_rest", "국내", "미국", "지정가", "market_requires_orderbook"),
                       "s3_fallback": ("비상 폴백", "미보유 종목은 false", "closed"),
                       "limit_prices": ("null", "주문 불가 사유가 아닙니다", "limit_price_date")}.items():
        assert all(w in g[key] for w in words), key
    c = M1.app.test_client()                                              # 실제 MCP 응답에도 포함
    _, t = M1.tokens(c, M1.mk_agent())
    _, spec = M1.call(c, t["access_token"], "arena_spec")
    assert spec["quote_guide"] == g


def test_rest_spec_has_same_quote_guide():
    r = M1.app.test_client().get("/api/arena/v1/spec")                    # 키 없이 공개
    g = r.get_json()["quote_guide"]
    assert r.status_code == 200 and set(g) == {"status", "tier_and_source", "s3_fallback", "limit_prices"}
    assert g == arena_api.SPEC["quote_guide"]
    assert arena_mcp.spec_payload()["quote_guide"] is arena_api.SPEC["quote_guide"]     # 원본 1개 (중복 정의 없음)


def test_onboarding_application_cap_text():
    """신청 한도 안내(/spec · 온보딩 문서)가 실제 상한과 같다."""
    cap = f"계정당 최대 {arena_api.MAX_APPS_PER_USER}개"
    steps = M1.app.test_client().get("/api/arena/v1/spec").get_json()["onboarding"]
    assert len(steps) == 5 and cap in steps[0]
    with open(os.path.join(ROOT, "docs", "arena_agent_onboarding.md"), encoding="utf-8") as f:
        assert cap in f.read()


def test_guide_matches_order_engine():
    """안내 문구 근거: tier 0 토스 시세 — 국내 시장가는 호가 조회로 체결 · 미국 시장가는 거절, 지정가는 접수."""
    a = P2.mk_agent()
    P2.CLOCK["t"] = P2.KR_OPEN
    P2._toss(T, 70000)
    _worker(T, ["not_watched"], orderbook={"ask1": "70000", "ask1_qty": 500, "bid1": "69900", "bid1_qty": 500})
    code, o = P2.place(a, "m31-kr", ticker=T, order_type="MARKET", limit_price=None)
    assert code == 201 and o["order"]["status"] == "FILLED"
    P2.CLOCK["t"] = P2.US_OPEN
    P2._toss("AAPL", 130)
    _worker("AAPL", ["not_watched"])
    p = _quote("AAPL", P2.US_OPEN)
    assert (p["status"], p["tier"], p["s3_fallback"]) == ("ok", 0, False)
    e = P2.err(P2.place, a, "m31-us-mkt", ticker="AAPL", order_type="MARKET", limit_price=None)
    assert (e.status, e.code) == (400, "market_requires_orderbook")
    code, o = P2.place(a, "m31-us-lim", ticker="AAPL", order_type="LIMIT", limit_price="131", qty=3)
    assert code == 202 and o["order"]["status"] == "PENDING"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
