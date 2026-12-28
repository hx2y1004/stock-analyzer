"""AI 아레나 — 미국 실시간(1티어)이 꺼져 있을 때 토스 확인가 자동 손절 · 익절 (mode "s1").
네트워크 없음: test_arena_exchange_pr2 의 인메모리 앱 · 가짜 2번 VM · 가짜 토스 재사용."""
import os
import sys
from datetime import datetime, timezone
from decimal import Decimal

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
os.environ.setdefault("ARENA_SCHEDULER", "0")

import pytest

import models
import test_arena_exchange_pr2 as P2
from services import arena_exchange as EX, arena_quotes

T = "AAPL"
fresh = P2.fresh                                         # autouse: 매 테스트 DB · 캐시 초기화


def _et(h, m=0):
    return datetime(2026, 12, 15, h, m, tzinfo=P2.ET).timestamp()


REGULAR, PRE, AFTER, NIGHT = _et(10, 30), _et(8), _et(17), _et(2)      # 화요일 뉴욕 시각


@pytest.fixture(autouse=True)
def _env(monkeypatch, fresh):
    monkeypatch.delenv("ARENA_US_S1_AUTO_EXIT", raising=False)
    EX._S1LOG.clear()


def _hold(at=REGULAR, grade="A", stop="95", tp="110"):
    """평단 $100 · 10주를 바로 만들어 둔다 (주문 경로는 PR 2 테스트가 본다)."""
    P2.CLOCK["t"] = at
    a = P2.mk_agent()
    db = models.db.session
    db.add(models.ArenaLiquidityCache(ticker=T, market="US", is_eligible=True, grade=grade))
    db.add(models.ArenaPosition(agent_id=a.id, ticker=T, market="US", qty=10, reserved_qty=0, avg_price=Decimal("100"),
                                avg_fx_rate=Decimal("1300"), cost_basis_krw=1_300_000, currency="USD",
                                stop_loss_price=stop and Decimal(stop), take_profit_price=tp and Decimal(tp)))
    db.commit()
    return a


def _worker(reasons=("not_eligible",), **kw):
    P2.QUOTES[T] = dict({"tier": 2, "status": "stale", "confirmed_price": None, "stale_duration_sec": 0,
                         "s3_fallback_required": bool(reasons), "s3_reasons": list(reasons)}, **kw)


def _tick(px, age=1, sec=10):
    """10초 백업 루프 한 번. px None = 토스 값 없음, age = 토스 체결 시각이 몇 초 전인지."""
    P2.CLOCK["t"] += sec
    arena_quotes._S1.pop(T, None)                        # 확인가(3회 중앙값)를 이번 값으로 바로 맞춘다
    if px is None:
        P2.TOSS.pop(T, None)
    else:
        P2.TOSS[T] = {"price": px, "timestamp": datetime.fromtimestamp(P2.CLOCK["t"] - age, timezone.utc).isoformat()}
    return EX.process_ticker(T)


def _sold(a):
    """→ 자동 매도 주문의 사유 | None. 팔렸으면 포지션 · 매매일지까지 같이 확인한다."""
    p, o = P2.pos(a, T), models.ArenaOrder.query.filter_by(side="SELL").all()
    if p is not None:
        assert not o
        return None
    assert len(o) == 1 and o[0].status == "FILLED" and o[0].fill_qty == 10
    j = models.ArenaJournal.query.filter_by(journal_type="AUTO_EXIT").one()
    assert o[0].journal_id == j.id and j.headline == f"자동 {o[0].reject_reason}"
    assert j.reasoning.startswith(o[0].reject_reason + ":")
    return o[0].reject_reason


# ── 1. 1티어 실시간 (예전 그대로) ─────────────────────────
@pytest.mark.parametrize("px,why", [(94, "STOP_LOSS"), (111, "TAKE_PROFIT")])
def test_tier1_exit_unchanged(px, why):
    a = _hold()
    P2.t1(T, px)
    EX.process_ticker(T)
    if why == "STOP_LOSS":
        assert _sold(a) is None                          # 1차 하회는 기록만
        P2.CLOCK["t"] += 12
        P2.t1(T, px)
        EX.process_ticker(T)
    assert _sold(a) == why


# ── 2. 자리 만석 → 비상 경로 이름 · 동작 그대로 ───────────────────
@pytest.mark.parametrize("px,why", [(94, "S3_EMERGENCY_STOP"), (111, "TAKE_PROFIT")])
@pytest.mark.parametrize("at", [REGULAR, NIGHT])
def test_slots_full_keeps_s3(px, why, at):
    a = _hold(at=at, grade="C")                          # s1 의 세션 · 등급 제한은 s3 에 걸리지 않는다
    _worker(("slots_full",))
    _tick(px)
    assert _sold(a) is None
    _tick(px)
    assert _sold(a) == why


def test_worker_down_keeps_s3():
    a = _hold()
    P2.WORKER.fail = True
    _tick(94), _tick(94)
    assert _sold(a) == "S3_EMERGENCY_STOP"


# ── 3. 미국 실시간 꺼짐 → 토스 확인가 2회 연속 ─────────────────────
@pytest.mark.parametrize("px,why", [(94, "STOP_LOSS_S1"), (95, "STOP_LOSS_S1"), (110, "TAKE_PROFIT_S1")])
@pytest.mark.parametrize("at,grade", [(REGULAR, "A"), (REGULAR, "C"), (PRE, "A"), (PRE, "B"), (AFTER, "A"), (AFTER, "B")])
def test_s1_exit_after_two_hits(px, why, at, grade):
    a = _hold(at=at, grade=grade)
    _worker()
    _tick(px)
    assert _sold(a) is None
    _tick(px)
    assert _sold(a) == why
    o = models.ArenaOrder.query.filter_by(side="SELL").one()
    assert o.quote_source == "toss_s1" and 0 < o.fill_price < px      # 확인가 − 등급 슬리피지
    assert not EX._S3CNT and not EX._TP


@pytest.mark.parametrize("px", [94, 111])
def test_s1_hits_must_be_consecutive(px):
    a = _hold()
    _worker()
    for v in (px, 100, px):
        _tick(v)
    assert _sold(a) is None
    _tick(px)
    assert _sold(a) in ("STOP_LOSS_S1", "TAKE_PROFIT_S1")


def test_s1_without_stop_or_target_does_nothing():
    a = _hold(stop=None, tp=None)
    _worker()
    _tick(1), _tick(1)
    assert _sold(a) is None


def test_kr_not_eligible_is_not_s1():
    assert EX.exit_mode("KR", {"s3_reasons": ["not_eligible"], "s3_required": True}) is None
    assert EX.exit_mode("US", {"s3_reasons": ["not_eligible", "t12_hold"], "s3_required": True}) == "s3"


# ── 4. 주간거래 · 장외 C등급은 보류 + 횟수 초기화 ───────────────────
@pytest.mark.parametrize("px", [94, 111])
@pytest.mark.parametrize("at,grade", [(NIGHT, "A"), (PRE, "C"), (AFTER, "C"), (_et(20, 30), "A")])
def test_s1_held_outside_safe_range(px, at, grade):
    a = _hold(at=at, grade=grade)
    _worker()
    pid = P2.pos(a, T).id
    EX._S3CNT[pid] = EX._TP[pid] = 1                      # 앞서 1번 닿아 있었어도
    for _ in range(3):
        _tick(px)
    assert _sold(a) is None and not EX._S3CNT and not EX._TP


def test_overnight_then_premarket_counts_from_zero():
    a = _hold(at=_et(3, 59))
    _worker()
    _tick(94), _tick(94)
    P2.CLOCK["t"] = PRE
    _tick(94)
    assert _sold(a) is None
    _tick(94)
    assert _sold(a) == "STOP_LOSS_S1"


@pytest.mark.parametrize("at,grade", [(NIGHT, "A"), (PRE, "C")])
def test_tier1_not_limited_by_session_or_grade(at, grade):
    a = _hold(at=at, grade=grade)
    P2.t1(T, 94)
    EX.process_ticker(T)
    P2.CLOCK["t"] += 12
    P2.t1(T, 94)
    EX.process_ticker(T)
    assert _sold(a) == "STOP_LOSS"


# ── 5. 시세 없음 · 60초 넘게 지난 값은 보류 ─────────────────────
@pytest.mark.parametrize("px,age", [(None, 0), (94, 61), (111, 61)])
@pytest.mark.parametrize("polled", [False, True])
def test_s1_held_without_fresh_toss_price(px, age, polled, caplog):
    a = _hold()
    _worker()
    for _ in range(3):
        if polled:                                       # 2번 VM 폴링 값이 있어도 토스 확인가가 아니면 팔지 않는다
            _worker(polled={"price": "90", "ts": P2.CLOCK["t"] + 9, "source": "kis_rest"})
        _tick(px, age)
    assert _sold(a) is None
    assert sum("자동 청산 보류" in r.getMessage() for r in caplog.records) == 1      # 10초마다 쌓이지 않음


def test_missing_price_breaks_the_streak():
    a = _hold()
    _worker()
    for v in (94, None, 94):
        _tick(v)
    assert _sold(a) is None
    _tick(94)
    assert _sold(a) == "STOP_LOSS_S1"


# ── 6. 2번 VM 재시작 직후 · 7. 끄는 스위치 ──────────────────────
@pytest.mark.parametrize("px", [94, 111])
@pytest.mark.parametrize("reasons", [("not_watched",), ()])
def test_not_watched_is_held(px, reasons):
    a = _hold()
    _worker(reasons)
    for _ in range(3):
        _tick(px)
    assert _sold(a) is None


def test_flag_off_disables_only_s1(monkeypatch):
    monkeypatch.setenv("ARENA_US_S1_AUTO_EXIT", "0")
    a = _hold()
    _worker()
    for _ in range(3):
        _tick(94)
    assert _sold(a) is None
    _worker(("slots_full",))
    _tick(94), _tick(94)
    assert _sold(a) == "S3_EMERGENCY_STOP"               # 예전 비상 경로는 그대로


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
