"""AI 아레나 M30 — 장 마감(session closed) arena_quote 에 직전 종가(status closed · source last_close).
네트워크 없음: test_arena_exchange_pr2 의 인메모리 앱 · 가짜 2번 VM · 가짜 토스 재사용. pytest 또는 직접 실행."""
import os
import sys
from datetime import datetime, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
os.environ.setdefault("ARENA_SCHEDULER", "0")

import pytest

import models
import test_arena_exchange_pr2 as P2
from services import arena_api, arena_exchange as EX, arena_quotes

KST, ET = ZoneInfo("Asia/Seoul"), ZoneInfo("America/New_York")
fresh = P2.fresh                                         # autouse: 매 테스트 DB · 캐시 초기화
T = "114800.KS"
KR_NIGHT = datetime(2026, 12, 15, 23, 0, tzinfo=KST).timestamp()         # 화 23:00 KST
KR_CLOSE = datetime(2026, 12, 15, 15, 30, tzinfo=KST).timestamp()


@pytest.fixture(autouse=True)
def names(monkeypatch, fresh):
    monkeypatch.setitem(P2.NAMES, T, "KODEX 인버스")


def _toss(ticker, px, ts):
    P2.TOSS[ticker] = {"price": px, "timestamp": datetime.fromtimestamp(ts, timezone.utc).isoformat()}


def _quote(ticker, now):
    P2.CLOCK["t"] = now
    return arena_api.quote_payload(ticker, now)


def test_closed_session_returns_last_close():
    _toss(T, 12345, KR_CLOSE)
    p = _quote(T, KR_NIGHT)
    assert (p["session"], p["price"], p["status"], p["source"]) == ("closed", "12345.0000", "closed", "last_close")
    assert p["tick_size"] == "5.0000"                                    # 국내 ETF 5원 (일반 주식이면 10원) — 종가 기준 계산
    # 미국도 같음: 토요일 낮
    sat = datetime(2026, 12, 19, 12, 0, tzinfo=ET).timestamp()
    _toss("AAPL", 251.37, datetime(2026, 12, 18, 16, 0, tzinfo=ET).timestamp())
    p = _quote("AAPL", sat)
    assert (p["session"], p["price"], p["status"], p["source"]) == ("closed", "251.3700", "closed", "last_close")
    assert p["tick_size"] == "0.0100"


def test_closed_uses_real_close_not_intraday_cache(monkeypatch):
    """장중에 조회해 둔 가격(_LAST)이 있어도 방금 받은 토스 종가가 우선 · 추가 외부 호출 없음."""
    P2.CLOCK["t"] = P2.KR_OPEN
    _toss(T, 12000, P2.KR_OPEN - 1)
    assert arena_quotes.get_quote(T)["price"] == Decimal("12000")
    _toss(T, 12345, KR_CLOSE)
    calls = {"toss": 0, "worker": 0}

    def count(key, fn):
        return lambda *a, **k: calls.__setitem__(key, calls[key] + 1) or fn(*a, **k)
    monkeypatch.setitem(arena_quotes.D, "toss_prices", count("toss", arena_quotes.D["toss_prices"]))
    monkeypatch.setattr(P2.WORKER, "quote", count("worker", P2.WORKER.quote), raising=False)
    P2.CLOCK["t"] = KR_NIGHT
    assert arena_quotes.get_quote(T, now=KR_NIGHT)["price"] is None       # 엔진용 조회는 여전히 가격 없음
    base = dict(calls)
    assert base["toss"] >= 1 and base["worker"] == 1
    p = _quote(T, KR_NIGHT + 1)
    assert (p["price"], p["status"], p["source"]) == ("12345.0000", "closed", "last_close")
    assert calls == {k: 2 * v for k, v in base.items()}                   # get_quote 1번 분량만 늘어남
    P2.TOSS.clear()                                                       # 토스 실패 → 마지막 확인가로 대신
    p = _quote(T, KR_NIGHT + 120)
    assert (p["price"], p["status"], p["source"]) == ("12000.0000", "closed", "last_close")


def test_open_session_never_filled():
    _toss(T, 12345, P2.KR_OPEN - 3600)                                    # 장중인데 체결 시각이 1시간 전 = 시세 장애
    arena_quotes.remember(T, 12300, P2.KR_OPEN - 3600)
    p = _quote(T, P2.KR_OPEN)
    assert (p["session"], p["price"], p["status"], p["tick_size"]) == ("regular", None, "stale", None)
    assert p["source"] is None
    pre = datetime(2026, 12, 15, 6, 0, tzinfo=ET).timestamp()             # 미국 프리마켓(extended)도 장중 취급
    _toss("AAPL", 251.37, pre - 3600)
    p = _quote("AAPL", pre)
    assert (p["session"], p["price"], p["status"]) == ("extended", None, "stale")


def test_closed_without_any_price_is_none():
    p = _quote(T, KR_NIGHT)
    assert (p["session"], p["price"], p["status"], p["source"], p["tick_size"]) == ("closed", None, "stale", None, None)


def test_closed_with_fresh_price_unchanged():
    """마감 직후 60초 안 체결가처럼 실시간 확인가가 있으면 기존 값 그대로."""
    now = KR_CLOSE + 30
    _toss(T, 12345, now - 10)
    p = _quote(T, now)
    assert (p["session"], p["price"], p["status"], p["source"]) == ("closed", "12345.0000", "ok", "toss_s1")


def test_order_engine_not_affected():
    """종가 조회가 주문 엔진 가격 · 평가 캐시를 바꾸지 않는다."""
    a = P2.mk_agent()
    _toss(T, 12345, KR_CLOSE)
    assert _quote(T, KR_NIGHT)["status"] == "closed"
    assert T not in arena_quotes._LAST and T not in arena_quotes._MISS
    q = arena_quotes.get_quote(T, now=KR_NIGHT)
    assert q["price"] is None and q["status"] == "stale" and arena_quotes.s1_value(T, KR_NIGHT) is None
    e = P2.err(P2.place, a, "m30-1", ticker=T, order_type="MARKET", limit_price=None)
    assert (e.status, e.code) == (400, "market_closed") and models.ArenaPosition.query.count() == 0


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
