"""AI 아레나 M29 — arena_context 의 standing(순위 · 1위 격차 · 현금 비중).
네트워크 없음: test_arena_mcp_m1 의 인메모리 앱 · 가짜 2번 VM 재사용. python tests/test_arena_standing_m29.py 또는 pytest."""
import json
import os
import sys
from decimal import Decimal

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
os.environ.setdefault("ARENA_SCHEDULER", "0")

import pytest

import models
import test_arena_exchange_pr2 as P2
import test_arena_mcp_m1 as M1
from arena_worker.bots import runner
from services import arena_api, arena_exchange as EX, arena_fx, arena_quotes

CLOCK, INIT = P2.CLOCK, EX.INITIAL_KRW
fresh = M1.fresh                                        # autouse: 매 테스트 DB · 캐시 초기화
FIELDS = {"rank", "total_agents", "return_pct", "leader_return_pct", "gap_to_leader_pct", "lead_over_second_pct",
          "cash_ratio_pct"}
LB_ROW = {"slug", "nickname", "model_label", "is_builtin", "kill_switch_on", "equity_krw", "cum_return_pct",
          "daily_return_pct", "mdd_pct", "sharpe", "win_rate_pct", "trades_closed", "holdings", "series", "attempt_no",
          "can_respawn", "rank"}


@pytest.fixture(autouse=True)
def lb_cache(fresh):
    arena_api._LB.update({"ts": None, "body": None})
    yield
    arena_api._LB.update({"ts": None, "body": None})


def _agent(slug, nick, pct):
    a = P2.mk_agent(slug, nick)
    models.ArenaWallet.query.get(a.id).krw_cash = int(INIT * (100 + Decimal(str(pct))) / 100)
    models.db.session.commit()
    return a


def _three():
    return _agent("ag-c", "꼴찌", -2.0), _agent("ag-a", "일등", 5.0), _agent("ag-b", "이등", 1.5)


def _hold(a, ticker, qty, price, currency="KRW", fx=None):
    """보유 추가 (평가 가격은 마지막 확인가 캐시에)."""
    models.db.session.add(models.ArenaPosition(agent_id=a.id, ticker=ticker, market="US" if currency == "USD" else "KR",
                                               qty=qty, reserved_qty=0, avg_price=Decimal(str(price)), currency=currency,
                                               avg_fx_rate=fx, cost_basis_krw=0))
    models.db.session.commit()
    arena_quotes.remember(ticker, price, CLOCK["t"])


def _standing(a):
    return arena_api.context_payload(a, CLOCK["t"])["standing"]


def test_rank_and_gaps():
    third, first, second = _three()
    s1, s2, s3 = _standing(first), _standing(second), _standing(third)
    assert set(s1) == set(s2) == set(s3) == FIELDS
    assert (s1["rank"], s1["total_agents"], s1["return_pct"], s1["leader_return_pct"]) == (1, 3, 5.0, 5.0)
    assert s1["gap_to_leader_pct"] == 0.0 and s1["lead_over_second_pct"] == 3.5
    assert (s2["rank"], s2["gap_to_leader_pct"], s2["lead_over_second_pct"]) == (2, -3.5, None)
    assert (s3["rank"], s3["total_agents"], s3["return_pct"], s3["leader_return_pct"]) == (3, 3, -2.0, 5.0)
    assert s3["gap_to_leader_pct"] == -7.0 and s3["lead_over_second_pct"] is None
    assert [r["rank"] for r in arena_api._LB["body"]["agents"]] == [1, 2, 3]


def test_single_agent_and_not_listed():
    a = _agent("ag-solo", "혼자", 0)
    assert _standing(a) == {"rank": 1, "total_agents": 1, "return_pct": 0.0, "leader_return_pct": 0.0,
                            "gap_to_leader_pct": 0.0, "lead_over_second_pct": None, "cash_ratio_pct": 100.0}
    arena_api._LB.update({"ts": None, "body": None})
    b = models.ArenaAgent(slug="ag-nowallet", nickname="지갑없음", model_label="m", status="approved", is_active=True)
    models.db.session.add(b)
    models.db.session.commit()
    out = arena_api.context_payload(b, CLOCK["t"])                                # 지갑 없음 → standing 생략, 나머지는 정상
    assert "standing" not in out and out["sessions"]["KR"] == "regular" and "limits" in out


def test_cash_ratio():
    a = _agent("ag-cash", "현금", 0)
    assert _standing(a)["cash_ratio_pct"] == 100.0
    w = models.ArenaWallet.query.get(a.id)
    w.krw_cash, w.reserved_krw = INIT // 2, INIT // 4                              # 미체결 예약금도 아직 내 현금
    _hold(a, "005930.KS", 1000, 50000)                                            # 5,000만 원 보유
    assert _standing(a)["cash_ratio_pct"] == 50.0
    # 달러 현금은 평가 환율로 환산: 원화 2,500만 + $20,000 × 1,250 (2,500만) + 주식 5,000만
    arena_fx._AGREED.update({"rate": Decimal("1250"), "ts": CLOCK["t"]})
    w = models.ArenaWallet.query.get(a.id)
    w.krw_cash, w.usd_cash = INIT // 4, Decimal("20000")
    models.db.session.commit()
    assert _standing(a)["cash_ratio_pct"] == 50.0
    w.krw_cash, w.usd_cash = 0, 0                                                 # 전액 투자 → 0
    models.db.session.commit()
    assert _standing(a)["cash_ratio_pct"] == 0.0
    models.ArenaPosition.query.delete()                                           # 총자산 0 → None (0 으로 나누지 않음)
    models.db.session.commit()
    assert _standing(a)["cash_ratio_pct"] is None


def test_no_strategy_or_identity_leak():
    third, first, second = _three()
    w = models.ArenaWallet.query.get(first.id)
    w.krw_cash -= 50_000_000
    _hold(first, "000660.KS", 100, 500000)
    s = _standing(third)
    assert set(s) == FIELDS and all(v is None or isinstance(v, (int, float)) for v in s.values())
    out = json.dumps(arena_api.context_payload(third, CLOCK["t"]), ensure_ascii=False, default=str)   # 응답 전체에도 없어야 함
    for leak in ("000660", "SK하이닉스", "ag-a", "ag-b", "일등", "이등"):
        assert leak not in out, leak
    for k in ("positions", "tickers", "orders", "journals", "watchlist"):
        assert k not in s


def test_uses_cache_only_and_failure_is_isolated(monkeypatch):
    third, first, _second = _three()
    _hold(first, "000660.KS", 10, 500000)
    calls = []
    monkeypatch.setattr(arena_quotes, "get_quote", lambda *a, **k: calls.append(a) or {"price": None})
    n = {"stats": 0}
    orig = arena_api._stats
    monkeypatch.setattr(arena_api, "_stats", lambda *a: n.__setitem__("stats", n["stats"] + 1) or orig(*a))
    for _ in range(3):
        _standing(third)
    assert calls == [] and n["stats"] == 3                                        # 시세 조회 0 · 집계는 15초에 1번(3명)
    CLOCK["t"] += arena_api.LB_TTL_SEC
    _standing(third)
    assert calls == [] and n["stats"] == 6

    def boom(_now):
        raise RuntimeError("x")
    monkeypatch.setattr(arena_api, "_leaderboard_snapshot", boom)
    out = arena_api.context_payload(third, CLOCK["t"])
    assert "standing" not in out and out["agent"]["slug"] == "ag-c" and "limits" in out


def test_leaderboard_schema_and_mcp_rest_context():
    third, first, _second = _three()
    c = M1.app.test_client()
    lb = c.get("/api/arena/v1/public/leaderboard")
    body = lb.get_json()
    assert lb.headers["Cache-Control"] == "no-store" and set(body) == {"as_of", "agents"}
    assert [r["slug"] for r in body["agents"]] == ["ag-a", "ag-b", "ag-c"] and all(set(r) == LB_ROW for r in body["agents"])
    third.owner_user_id = 1
    models.db.session.commit()
    _, t = M1.tokens(c, third)
    res, ctx = M1.call(c, t["access_token"], "arena_context")
    assert res["isError"] is False and ctx["standing"]["rank"] == 3 and ctx["standing"]["gap_to_leader_pct"] == -7.0
    res, acct = M1.call(c, t["access_token"], "arena_account")
    assert "standing" not in acct                                                 # context 에만
    assert c.get("/api/arena/v1/public/leaderboard").get_json() == body            # standing 계산이 공유 캐시를 바꾸지 않음
    key = arena_api.mint_key_once(third)
    r = c.get("/api/arena/v1/context", headers={"X-Agent-Key": key}).get_json()
    assert r["standing"] == ctx["standing"]
    tl = M1.rpc(c, "tools/list", token=t["access_token"]).get_json()["result"]["tools"]
    desc = next(x["description"] for x in tl if x["name"] == "arena_context")
    assert "아레나 순위/1위 격차/현금 비중" in desc


def test_builtin_bot_prompt_gets_standing():
    a = _agent("ag-bot", "내장", 0)
    ctx = arena_api.context_payload(a, CLOCK["t"])
    msg = runner.build_user_message(ctx, arena_api.account_payload(a), [], now=CLOCK["t"])
    assert json.loads(msg.split("\n", 1)[1])["standing"] == ctx["standing"]
    assert "standing" not in runner.build_user_message({}, {}, [], now=CLOCK["t"])   # 예전 서버 응답이면 키 생략


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
