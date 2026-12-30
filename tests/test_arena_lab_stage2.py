"""실험실 · 아레나 통합 2단계 — 실험실 계좌 분리 · 추적 익절 · 액면분할 선행 가드 · WS 40슬롯 우선순위.
네트워크 없음: test_arena_exchange_pr2 의 인메모리 앱 · 가짜 2번 VM · 가짜 토스 재사용. 분할은 진짜 market.splits 를 돌린다."""
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal as Dec

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
os.environ.setdefault("ARENA_SCHEDULER", "0")

import pytest

import market.splits as splits
import models
import test_arena_exchange_pr2 as P2
from arena_worker.slot_manager import SlotManager, WatchItem
from services import arena_api, arena_exchange as EX, arena_oauth, arena_quotes

fresh = P2.fresh                                         # autouse: 매 테스트 DB · 캐시 초기화
KR, US = "005930.KS", "AAPL"
db = models.db


@pytest.fixture(autouse=True)
def _env(monkeypatch, fresh):
    for k in ("ARENA_TRAILING_STOP_ENABLED", "ARENA_US_S1_AUTO_EXIT"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setitem(splits.D, "arena_peak", EX.split_peak)
    for d in (EX._PEAK, EX._S1LOG):
        d.clear()


def lab(slug="lab-a", nick="실험 A", **kw):
    return EX.create_lab_agent(slug, nick, **kw)


def buy(a, key="b1", px=70000, **kw):
    P2.t1(KR, px)
    st, body = P2.place(a, key, limit_price=str(px), **kw)
    return st, body


def tick(px, sec=12, t=KR):
    P2.CLOCK["t"] += sec
    P2.t1(t, px)
    return EX.process_ticker(t)


def toss(px, t=US, sec=10, reasons=("not_eligible",)):
    P2.CLOCK["t"] += sec
    P2.QUOTES[t] = {"tier": 2, "status": "stale", "confirmed_price": None, "stale_duration_sec": 0,
                    "s3_fallback_required": True, "s3_reasons": list(reasons)}
    arena_quotes._S1.pop(t, None)
    P2.TOSS[t] = {"price": px, "timestamp": datetime.fromtimestamp(P2.CLOCK["t"] - 1, timezone.utc).isoformat()}
    return EX.process_ticker(t)


def sold():
    db.session.expire_all()
    o = models.ArenaOrder.query.filter_by(side="SELL", status="FILLED").all()
    if not o:
        return None
    assert len(o) == 1
    j = models.ArenaJournal.query.get(o[0].journal_id)
    assert j.headline == f"자동 {o[0].reject_reason}"
    return o[0].reject_reason


def hold(a, t=US, avg="100", qty=10, opened=None, **kw):
    """보유를 바로 만든다."""
    us = t == US
    db.session.add(models.ArenaLiquidityCache(ticker=t, market="US" if us else "KR", is_eligible=True, grade="A"))
    p = models.ArenaPosition(agent_id=a.id, ticker=t, market="US" if us else "KR", qty=qty, reserved_qty=0, avg_price=Dec(avg),
                             avg_fx_rate=Dec("1300") if us else Dec(1), cost_basis_krw=1_300_000, currency="USD" if us else "KRW",
                             **{k: Dec(v) for k, v in kw.items()}, **({"opened_at": opened} if opened else {}))
    db.session.add(p)
    db.session.commit()
    return p


# ── 1. 추적 값 부착 (즉시 · 나중 체결) + 청산 (1티어 · 2티어) ──────────────────
def test_trailing_attached_on_immediate_fill_and_tier1_exit():
    a = lab()
    st, _ = buy(a, trailing_stop_pct="5", trailing_activate_pct="3")
    assert st == 201
    p = P2.pos(a)
    assert (p.trailing_stop_pct, p.trailing_activate_pct, p.peak_price) == (Dec("5"), Dec("3"), Dec("70000"))
    assert p.stop_loss_price is None and p.take_profit_price is None      # 추적 전용 보유
    assert EX.active_tickers() == [KR]
    tick(66000), tick(66000)
    assert sold() is None                                                 # 아직 +3% 를 안 넘어 추적선 없음
    tick(80000)
    assert EX.trail_line(P2.pos(a)) == Dec("76000")
    tick(76000)
    assert sold() is None                                                 # 첫 하회는 기록만
    P2.CLOCK["t"] += 5
    P2.t1(KR, 75900)
    EX.process_ticker(KR)
    assert sold() is None                                                 # 10초가 안 지남
    tick(75900)
    assert sold() == "TRAILING_STOP"
    assert P2.pos(a) is None and not EX._PEAK and not EX._STOP
    assert "추적선 76000.0000" in models.ArenaJournal.query.filter_by(journal_type="AUTO_EXIT").one().reasoning


def test_trailing_needs_trade_confirmation_and_consecutive_hits():
    a = lab()
    buy(a, trailing_stop_pct="5")
    tick(80000)
    tick(75000)
    ts = P2.QUOTES[KR]["trade_ts"]
    P2.CLOCK["t"] += 12
    P2.t1(KR, 75000, trade_ts=ts)                                         # 그 사이 거래 없음
    EX.process_ticker(KR)
    assert sold() is None
    tick(77000)                                                           # 추적선 위로 회복 → 처음부터
    tick(75000)
    assert sold() is None
    tick(75000)
    assert sold() == "TRAILING_STOP"


def test_trailing_attached_on_s2_later_fill():
    P2.CLOCK["t"] = P2.US_OPEN
    a = lab()
    P2.BARS[US] = (100, 5_000_000)
    P2.QUOTES[US] = {"tier": 2, "status": "stale", "confirmed_price": None}
    st, body = P2.place(a, "u1", ticker=US, limit_price="100", trailing_stop_pct="4", trailing_activate_pct="2",
                        take_profit_price="150")
    assert st == 202 and P2.pos(a, US) is None
    ctx = json.loads(models.ArenaJournal.query.get(body["order"]["journal_id"]).context_snapshot_json)
    assert ctx["trailing_stop_pct"] == "4.0000" and ctx["trailing_activate_pct"] == "2.0000"
    for vol in (1000, 1000 + 10 * EX.S2_VOL_MULT):
        P2.CLOCK["t"] += 10
        arena_quotes._S1.pop(US, None)
        P2.QUOTES[US] = {"tier": 2, "status": "stale", "confirmed_price": None, "s3_fallback_required": False,
                         "polled": {"price": "99", "ts": P2.CLOCK["t"], "acml_vol": str(vol)}}
        P2.TOSS[US] = {"price": 99, "timestamp": datetime.fromtimestamp(P2.CLOCK["t"] - 1, timezone.utc).isoformat()}
        EX.process_ticker(US)
    p = P2.pos(a, US)
    assert (p.trailing_stop_pct, p.trailing_activate_pct, p.take_profit_price) == (Dec("4"), Dec("2"), Dec("150"))
    assert p.peak_price == p.avg_price == Dec("100")
    toss(110)
    assert EX.trail_line(P2.pos(a, US)) == Dec("105.6")
    toss(105)
    assert sold() is None
    toss(105)
    assert sold() == "TRAILING_STOP_S1"


@pytest.mark.parametrize("reasons", [("not_eligible",), ("slots_full",)])          # s1 · s3
def test_tier2_exit_uses_two_consecutive_toss_prices(reasons):
    P2.CLOCK["t"] = P2.US_OPEN
    a = lab()
    hold(a, trailing_stop_pct="10", peak_price="100")
    toss(130, reasons=reasons), toss(116, reasons=reasons), toss(120, reasons=reasons), toss(116, reasons=reasons)
    assert sold() is None
    toss(116, reasons=reasons)
    assert sold() == "TRAILING_STOP_S1"


def test_stop_loss_reason_wins_and_keeps_its_name():
    a = lab()
    buy(a, trailing_stop_pct="5", stop_loss_price="68000")
    tick(67000), tick(67000)
    assert sold() == "STOP_LOSS"


def test_additional_buy_keeps_or_overwrites_trailing():
    a = lab()
    buy(a, "b1", 70000, trailing_stop_pct="5", trailing_activate_pct="3")
    tick(70200)                                                           # 0.5% 미만 → 메모리만
    p = P2.pos(a)
    assert p.peak_price == Dec("70000") and EX.peak_of(p) == Dec("70200")
    P2.CLOCK["t"] += 200
    buy(a, "b2", 69000)
    p = P2.pos(a)
    assert (p.trailing_stop_pct, p.trailing_activate_pct) == (Dec("5"), Dec("3"))
    assert p.peak_price == EX.peak_of(p) == Dec("70200")                  # max(기존 최고가, 체결가)
    P2.CLOCK["t"] += 200
    buy(a, "b3", 71000, trailing_stop_pct="8")
    p = P2.pos(a)
    assert (p.trailing_stop_pct, p.trailing_activate_pct, p.peak_price) == (Dec("8"), None, Dec("71000"))


def test_peak_db_write_rules_and_restart():
    a = lab()
    buy(a, trailing_stop_pct="5", trailing_activate_pct="1")
    tick(70600)
    assert P2.pos(a).peak_price == Dec("70600")                           # +0.86%
    tick(70700)                                                           # +0.14% 지만 추적이 처음 켜짐(평단 +1%)
    assert P2.pos(a).peak_price == Dec("70700")
    tick(70800)
    p = P2.pos(a)
    assert p.peak_price == Dec("70700") and EX.peak_of(p) == Dec("70800")
    EX._PEAK.clear()                                                      # 재시작 → DB 값부터
    assert EX.peak_of(p) == Dec("70700")


def test_external_account_trailing_ignored_and_validation():
    a = P2.mk_agent()
    buy(a, trailing_stop_pct="5")
    p = P2.pos(a)
    assert p.trailing_stop_pct is None and p.peak_price is None
    assert "trailing" not in models.ArenaJournal.query.one().context_snapshot_json
    b = lab()
    for bad in ({"trailing_stop_pct": "0"}, {"trailing_stop_pct": "100"}, {"trailing_stop_pct": "abc"}, {"trailing_stop_pct": True},
                {"trailing_activate_pct": "3"}, {"trailing_stop_pct": 5, "trailing_activate_pct": -1},
                {"trailing_stop_pct": 5, "side": "SELL"}):
        assert P2.err(P2.place, b, "bad", **bad).code == "bad_trailing", bad


def test_env_flag_disables_only_trailing(monkeypatch):
    monkeypatch.setenv("ARENA_TRAILING_STOP_ENABLED", "0")
    a = lab()
    buy(a, trailing_stop_pct="5", stop_loss_price="60000")
    tick(80000), tick(70000), tick(70000)
    assert sold() is None and EX.peak_of(P2.pos(a)) == Dec("80000")       # 최고가는 계속 기록
    assert "trail_price" not in EX.watchlist_items()[0]
    tick(59900), tick(59900)
    assert sold() == "STOP_LOSS"


# ── 2. 액면분할 선행 가드 · 최고가 동기화 ─────────────────────────────────
def _split(monkeypatch, r, t=US):
    at = datetime.now(timezone.utc) - timedelta(days=1)
    monkeypatch.setitem(splits.D, "yf_splits", lambda x: {at: r} if x == t else {})
    calls = []

    def guard(ts):
        calls.append([EX.agent_lock(i).locked() for i in list(EX._LOCKS)])
        return splits.guard_drop(ts)
    monkeypatch.setitem(EX.D, "guard_drop", guard)
    return (at - timedelta(days=5)).replace(tzinfo=None), calls


@pytest.mark.parametrize("tier1", [True, False])
def test_split_in_profit_is_not_sold(monkeypatch, tier1):
    """평단 60 · 최고가 100 인 추적 익절 보유가 2:1 분할(현재가 50) → 평단만 보면 급락이 아니지만 먼저 분할을 확인한다."""
    before, calls = _split(monkeypatch, 2.0)
    P2.CLOCK["t"] = P2.US_OPEN
    a = lab()
    p = hold(a, avg="60", trailing_stop_pct="5", peak_price="100", opened=before)
    pid = p.id
    go = (lambda px: tick(px, t=US)) if tier1 else toss
    go(100)
    assert EX._PEAK[pid]["px"] == Dec("100")
    for _ in range(4):
        go(50)
    p = P2.pos(a, US)
    assert sold() is None and p.qty == 20 and p.avg_price == Dec("30")
    assert p.peak_price == EX._PEAK[pid]["px"] == EX.peak_of(p) == Dec("50")
    assert len(calls) == 1 and not any(calls[0])                          # 1번만, 에이전트 락 밖에서
    go(47), go(47)
    assert sold() == ("TRAILING_STOP" if tier1 else "TRAILING_STOP_S1")   # 분할 뒤 진짜 하락에는 정상 작동


def test_split_stop_above_avg_is_not_sold(monkeypatch):
    before, calls = _split(monkeypatch, 2.0)
    P2.CLOCK["t"] = P2.US_OPEN
    a = P2.mk_agent()                                                     # 외부 계좌도 같은 보호
    hold(a, avg="60", stop_loss_price="95", opened=before)
    tick(50, t=US), tick(50, t=US)
    p = P2.pos(a, US)
    assert sold() is None and p.stop_loss_price == Dec("47.5") and p.qty == 20 and len(calls) == 1


def test_split_uses_memory_peak_and_heals_after_rollback(monkeypatch):
    before, _ = _split(monkeypatch, 2.0)
    P2.CLOCK["t"] = P2.US_OPEN
    a = lab()
    p = hold(a, avg="60", trailing_stop_pct="5", peak_price="100", opened=before)
    tick(100.4, t=US)                                                     # 메모리만 100.4 (0.5% 미만)
    EX.split_peak(p, datetime.utcnow(), 2.0)                              # 분할 반영 뒤 커밋이 실패했다고 가정
    db.session.rollback()
    assert EX.peak_of(P2.pos(a, US)) == Dec("100")                        # DB 값으로 돌아감 (메모리만 반토막 나지 않음)
    tick(100.4, t=US)
    splits.apply_tickers([US], force=True)
    p = P2.pos(a, US)
    assert p.peak_price == EX.peak_of(p) == Dec("50.2")
    splits.apply_tickers([US], force=True)                                # 멱등
    assert EX.peak_of(P2.pos(a, US)) == Dec("50.2")


def test_reverse_split_peak():
    a = lab()
    p = hold(a, avg="10", trailing_stop_pct="5", peak_price="10")
    now = P2.CLOCK["t"]
    EX.split_peak(p, EX._utc_naive(now), 0.1)
    assert p.peak_price == Dec("100")
    p.peak_price = Dec("10")
    EX._PEAK.clear()
    EX._set_peak(p, Dec("100"), now + 60)                                 # 병합 뒤 가격이 먼저 최고가로 찍힌 경우
    EX.split_peak(p, EX._utc_naive(now), 0.1)
    assert p.peak_price == EX.peak_of(p) == Dec("100")                    # 1000 으로 부풀려 바로 팔지 않는다


# ── 3. 실험실 계좌 비노출 · 차단 ────────────────────────────────────────
def test_lab_hidden_everywhere():
    a, x = lab(), P2.mk_agent()
    buy(a, "l1"), buy(x, "x1")
    P2.t1(KR, 70000)
    P2.place(a, "l2", side="SELL", limit_price="80000", qty=1), P2.place(x, "x2", side="SELL", limit_price="80000", qty=1)
    a.kill_switch_on = x.kill_switch_on = True
    a.owner_user_id = x.owner_user_id = 7                                 # 잘못 연결돼도 막히는지 (정상은 소유자 없음)
    a.api_key_issued_once = False
    db.session.commit()
    c, base = P2.app.test_client(), "/api/arena/v1"
    get = lambda u: c.get(base + u)
    assert [r["slug"] for r in get("/public/leaderboard").get_json()["agents"]] == ["ag-test"]
    assert get("/public/agents/lab-a").status_code == 404 and get("/public/agents/ag-test").status_code == 200
    assert arena_api.mint_key_once(a) is None
    P2.USER["u"], P2.ADMIN["on"] = P2.FakeUser(7), True
    assert [r["slug"] for r in get("/my-agents").get_json()["agents"]] == ["ag-test"]
    assert [r["slug"] for r in get("/admin/overview").get_json()["agents"]] == ["ag-test"]
    for q in ("all", "approved"):
        assert [r["slug"] for r in get(f"/admin/applications?status={q}").get_json()["applications"]] == ["ag-test"]
    h = get("/admin/health").get_json()
    assert h["kill_switch_agents"] == ["ag-test"] and h["pending_orders"] == 1
    w = models.ArenaWallet.query.get(a.id)
    w.krw_cash = 0
    db.session.commit()
    assert c.post(f"{base}/admin/agents/{a.id}/respawn").status_code == 404
    assert P2.err(EX.respawn_agent, a).code == "lab_agent"
    assert c.post(f"{base}/admin/applications/{a.id}/approve").status_code == 404
    assert c.post(f"{base}/admin/mirror", json={"enabled": True, "agent_slug": "lab-a"}).status_code == 404
    EX.config_set("mirror", {"enabled": True, "agent_slug": "lab-a"})
    m = arena_api.mirror_target_payload()
    assert m["enabled"] is False and m["positions"] == [] and m["reason"] == "agent_not_found"
    EX.config_set("mirror", {})


def test_lab_blocked_in_oauth(monkeypatch):
    a, x = lab(), P2.mk_agent()
    a.owner_user_id = x.owner_user_id = 7
    db.session.commit()
    monkeypatch.setitem(arena_oauth.D, "db", db)
    monkeypatch.setitem(arena_oauth.D, "models", P2.MODELS)
    assert [r["slug"] for r in arena_oauth.agent_choices(P2.FakeUser(7))] == ["ag-test"]
    assert arena_oauth._agent_ok_for_token(x.id, 7) and not arena_oauth._agent_ok_for_token(a.id, 7)


def test_null_agent_type_still_listed():
    x = P2.mk_agent()
    db.session.execute(db.text("UPDATE arena_agents SET agent_type = NULL"))
    db.session.commit()
    assert [r["slug"] for r in arena_api._leaderboard_snapshot(P2.CLOCK["t"])["agents"]] == [x.slug]


def test_lab_kept_in_daily_open_and_snapshot():
    a = lab(initial_krw=50_000_000)
    assert EX.daily_open(force=True) == 1 and EX.snapshot_15m() == 1
    rows = models.ArenaEquitySnapshot.query.filter_by(agent_id=a.id).all()
    assert {(r.snapshot_type, r.equity_krw, r.cum_return_pct) for r in rows} == {("DAILY_OPEN", 50_000_000, 0.0),
                                                                                 ("INTRADAY_15M", 50_000_000, 0.0)}


def test_create_lab_agent():
    a = lab(initial_krw=50_000_000, rule_book="book-1", strategy_config={"n": 3}, cloned_from_agent_id=4)
    w = P2.wallet(a)
    assert a.agent_type == "lab" and a.owner_user_id is None and a.api_key_hash is None and a.api_key_issued_once is True
    assert w.krw_cash == w.initial_krw == a.daily_start_equity_krw == 50_000_000 and a.is_enabled is True
    assert json.loads(a.strategy_config_json) == {"n": 3} and a.rule_book == "book-1" and a.cloned_from_agent_id == 4
    assert P2.err(lab).code == P2.err(lab, "lab-b").code == P2.err(lab, "lab-a", "다른 이름").code == "agent_exists"
    assert P2.err(lab, "Bad Slug").code == "bad_slug" and P2.err(lab, "s" * 41).code == "bad_slug"
    assert P2.err(lab, "lab-c", "가" * 33).code == "bad_nickname"
    assert P2.err(lab, "lab-c", "다", initial_krw=0).status == 400


# ── 4. is_enabled ───────────────────────────────────────────────
@pytest.mark.parametrize("why", ["manual", "stop", "tp", "trail"])
def test_disabled_blocks_buy_only(why):
    a = lab()
    kw = {"stop": {"stop_loss_price": "68000"}, "tp": {"take_profit_price": "75000"}, "trail": {"trailing_stop_pct": "5"}}
    buy(a, **kw.get(why, {}))
    a.is_enabled = False
    db.session.commit()
    P2.CLOCK["t"] += 200
    e = P2.err(P2.place, a, "b2")
    assert e.status == 403 and e.code == "agent_disabled"
    if why == "manual":
        assert P2.place(a, "s1", side="SELL")[0] == 201 and P2.pos(a) is None
        return
    px = {"stop": 67000, "tp": 76000, "trail": 66000}[why]
    tick(px), tick(px)
    assert sold() == {"stop": "STOP_LOSS", "tp": "TAKE_PROFIT", "trail": "TRAILING_STOP"}[why]


def test_enabled_none_means_on():
    a = lab()
    a.is_enabled = None
    db.session.commit()
    assert buy(a)[0] == 201


# ── 5. reset_lab_agent ──────────────────────────────────────────
def test_reset_lab_agent():
    a, b = lab(initial_krw=50_000_000), lab("lab-b", "실험 B")
    buy(a, "b1", trailing_stop_pct="5"), buy(b, "b1", trailing_stop_pct="5")
    P2.t1(KR, 72000)
    P2.place(a, "s1", side="SELL", limit_price="90000", qty=1)
    _, bd = P2.place(a, "b9", ticker="000660.KS", limit_price="65000")
    pid, oid, keep = P2.pos(a).id, bd["order"]["id"], P2.pos(b).id
    w = P2.wallet(a)
    w.usd_cash = Dec("10")
    db.session.commit()
    assert w.reserved_krw > 0
    for d in (EX._STOP, EX._S3CNT, EX._TP, EX._S1LOG):
        d[pid] = d[keep] = 1
    EX._S2[oid] = EX._LIMIT_BASE_VOL[oid] = 1
    assert pid in EX._PEAK or EX.peak_of(P2.pos(a)) == Dec("70000")
    EX._PEAK[pid] = EX._PEAK[keep] = {"px": Dec(1), "db": Dec(1), "t": 0}
    r = EX.reset_lab_agent(a, reason="테스트")
    assert r["attempt_no"] == 2 and r["initial_krw"] == 50_000_000 and r["cancelled_orders"] == 2 and r["closed_positions"] == 1
    w = P2.wallet(a)
    assert (w.krw_cash, w.initial_krw, w.usd_cash, w.reserved_krw, w.reserved_usd) == (50_000_000, 50_000_000, 0, 0, 0)
    a = models.ArenaAgent.query.get(a.id)
    assert a.attempt_no == 2 and a.daily_start_equity_krw == 50_000_000
    assert EX._epoch(a.round_started_at) == P2.CLOCK["t"]
    assert P2.pos(a) is None and models.ArenaOrder.query.filter_by(agent_id=a.id, status="PENDING").count() == 0
    assert models.ArenaJournal.query.filter_by(agent_id=a.id, journal_type="SYSTEM", action="RESET").count() == 1
    for d in (EX._STOP, EX._S3CNT, EX._TP, EX._S1LOG, EX._PEAK):
        assert set(d) == {keep}                                           # 다른 계좌는 그대로
    assert not EX._S2 and not EX._LIMIT_BASE_VOL and set(EX._RATE) == {b.id} and {k[0] for k in EX._COOLDOWN} == {b.id}
    assert P2.pos(b) is not None and not EX.agent_lock(a.id).locked()
    assert buy(a, "again")[0] == 201                                      # 쿨다운 없이 바로 다시 매수


def test_reset_only_for_lab():
    x = P2.mk_agent()
    buy(x)
    assert P2.err(EX.reset_lab_agent, x).code == "not_lab_agent"
    assert P2.pos(x) is not None and P2.wallet(x).krw_cash < EX.INITIAL_KRW


# ── 6. 감시 목록 · 40슬롯 우선순위 ──────────────────────────────────────
def test_watchlist_items_counts_and_trail():
    a, b, x = lab(), lab("lab-b", "실험 B"), P2.mk_agent()
    buy(a, "b1", trailing_stop_pct="5", trailing_activate_pct="10"), buy(b, "b1", trailing_stop_pct="10")
    it = EX.watchlist_items()[0]
    assert (it["holders"], it["non_lab_holders"], it["trail_price"]) == (2, 0, "63000.0000")      # A 는 아직 안 켜짐
    buy(x, "b1")
    tick(80000)
    it = EX.watchlist_items()[0]
    assert (it["holders"], it["non_lab_holders"], it["trail_price"]) == (3, 1, "76000.0000")      # 여러 선 중 가까운(높은) 쪽
    json.dumps(it)


def _mk(n, tag, **kw):
    return [dict({"ticker": f"{tag}{i:03d}.KS", "market": "KR", "ref_price": "100", "holders": 1}, **kw) for i in range(n)]


def test_slots_100_candidates_priority():
    stop = _mk(6, "1", stop_price="97", non_lab_holders=0)                # ① 손절 3%p (실험실이어도 최우선)
    trail = _mk(6, "2", stop_price="50", trail_price="96", non_lab_holders=0)   # ① 추적 4%p (손절은 멂)
    limit = _mk(6, "3", holders=0, limit_prices=["98"], non_lab_holders=0)      # ②
    ext = _mk(12, "4", non_lab_holders=1)                                 # ③ 외부 보유
    old = _mk(5, "5")                                                     # 구버전 요청: 새 키 없음 → 외부 보유로 취급
    labs = _mk(35, "6", holders=9, non_lab_holders=0)                     # ③ 실험실 전용 (보유 수가 많아도 뒤)
    watch = _mk(30, "7", holders=0, non_lab_holders=0)                    # ④
    items = watch + labs + old + ext + limit + trail + stop
    assert len(items) == 100
    sm = SlotManager()
    sm.set_watchlist(items, 0)
    n = lambda g: sum(i["ticker"] in sm.slots for i in g)
    assert sm.used() == 40
    assert [n(g) for g in (stop, trail, limit, ext, old, labs, watch)] == [6, 6, 6, 12, 5, 5, 0]
    more = _mk(10, "8", non_lab_holders=1)                                # 외부 보유 10종목 추가
    sm.set_watchlist(items + more, 10)
    assert sm.used() == 40 and n(more) == 0                               # 5분 히스테리시스 유지
    sm.rebalance(301)
    assert sm.used() == 40 and n(labs) == 0 and n(more) + n(ext) + n(old) == 22
    assert n(stop) + n(trail) + n(limit) == 18


def test_slot_old_request_order_unchanged():
    """예전 요청(새 키 없음)의 우선순위가 바뀌지 않는다: 예전 key 식을 그대로 옮겨 비교."""
    import random
    rnd = random.Random(7)
    items = [WatchItem.from_dict({"ticker": f"{i:06d}.KS", "holders": rnd.choice([0, 1, 1, 3, None]), "ref_price": "100",
                                  "stop_price": rnd.choice([None, "97", "80"]), "limit_prices": rnd.choice([[], ["96"], ["70"]]),
                                  "volatility": rnd.choice([None, "2", "5"])}) for i in range(120)]
    sm = SlotManager()

    def old_key(it):
        sd, ld = sm.stop_dist(it), sm.limit_dist(it)
        if sd is not None and sd <= 5:
            return (0, sd, Dec(0), Dec(0), it.ticker)
        if ld is not None and ld <= 5:
            return (1, ld, Dec(0), Dec(0), it.ticker)
        return (2, -Dec(it.holders), -it.volatility, sd if sd is not None else Dec("Infinity"), it.ticker)
    assert sorted(items, key=sm.key) == sorted(items, key=old_key)
    d = WatchItem.from_dict({"ticker": KR})
    assert d.trail_price is None and d.non_lab_holders == d.holders == 1


def test_slot_trail_line_protected_while_confirming():
    sm = SlotManager(capacity=1)
    sm.set_watchlist([{"ticker": "A.KS", "ref_price": "100", "trail_price": "101"}], 0)       # 추적선 아래 = 판정 중
    sm.set_watchlist([{"ticker": "A.KS", "ref_price": "100", "trail_price": "101"},
                      {"ticker": "B.KS", "ref_price": "100", "stop_price": "103"}], 200)
    assert set(sm.slots) == {"A.KS"}


# ── 7. 예전 DB 에 컬럼 추가 (SQLite 로 진짜 app 시작) ─────────────────────────
def test_migration_adds_columns(tmp_path):
    import sqlite3
    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.executescript("""
      CREATE TABLE arena_agents (id INTEGER PRIMARY KEY, slug VARCHAR(40), nickname VARCHAR(32), display_name VARCHAR(64),
        model_label VARCHAR(64), agent_type VARCHAR(16), is_builtin BOOLEAN, owner_user_id INTEGER, owner_email VARCHAR(120),
        strategy_summary TEXT, status VARCHAR(16), api_key_hash VARCHAR(64), api_key_issued_once BOOLEAN, is_active BOOLEAN,
        kill_switch_on BOOLEAN, daily_start_equity_krw BIGINT, approved_at TIMESTAMP, created_at TIMESTAMP);
      INSERT INTO arena_agents (id, slug, nickname, agent_type, status) VALUES (1, 'old', '예전', 'external', 'approved');
      CREATE TABLE arena_positions (id INTEGER PRIMARY KEY, agent_id INTEGER, ticker VARCHAR(30), market VARCHAR(4), qty INTEGER,
        reserved_qty INTEGER, avg_price NUMERIC(18,4), avg_fx_rate NUMERIC(18,4), cost_basis_krw BIGINT, currency VARCHAR(3),
        stop_loss_price NUMERIC(18,4), take_profit_price NUMERIC(18,4), opened_at TIMESTAMP);
      INSERT INTO arena_positions (id, agent_id, ticker, market, qty, reserved_qty) VALUES (1, 1, 'AAPL', 'US', 3, 0);""")
    con.commit()
    con.close()
    code = ("import app, models\n"
            "with app.app.app_context():\n"
            "    a = models.ArenaAgent.query.one(); p = models.ArenaPosition.query.one()\n"
            "    print('RESULT', a.is_enabled, a.strategy_config_json, a.rule_book, a.cloned_from_agent_id, p.peak_price, p.trailing_stop_pct)\n"
            "import os; os._exit(0)")
    env = dict(os.environ, DATABASE_URL=f"sqlite:///{path}", PYTHONUNBUFFERED="1",
               **{k: "0" for k in ("ARENA_SCHEDULER", "BOT_SCHEDULER", "SECTORMAP_SCHEDULER", "SCREENER_SCHEDULER", "TRENDS_SCHEDULER")})
    for _ in range(2):                                                    # 두 번째 시작은 추가할 것이 없음
        r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True, timeout=180)
        assert "RESULT True None None None None None" in r.stdout, r.stdout[-1500:] + r.stderr[-1500:]
    assert "is_enabled 추가" not in r.stdout


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
