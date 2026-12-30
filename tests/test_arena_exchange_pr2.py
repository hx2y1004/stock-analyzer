"""AI 아레나 PR 2 — 모의 증권사 원장 · 환율 · 시세 S1~S4 · 오픈 API · 승인 대기열 · 액면분할.
네트워크 없음: SQLite 인메모리 + 가짜 2번 VM · 가짜 토스/네이버. python tests/test_arena_exchange_pr2.py 또는 pytest."""
import json
import os
import sys
import threading
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("ARENA_SCHEDULER", "0")

import pytest
from flask import Flask
from sqlalchemy.pool import StaticPool

import models
from arena_worker.hmac_auth import Signer
from services import arena_api, arena_exchange as EX, arena_fx, arena_quotes
import market.splits as splits

KST, ET = ZoneInfo("Asia/Seoul"), ZoneInfo("America/New_York")
KR_OPEN = datetime(2026, 12, 15, 10, 0, tzinfo=KST).timestamp()        # 화 10:00 KST 정규장
US_OPEN = datetime(2026, 12, 15, 10, 30, tzinfo=ET).timestamp()        # 화 10:30 ET 정규장
KR_SUNDAY = datetime(2026, 12, 13, 11, 0, tzinfo=KST).timestamp()      # 일요일 (한 · 미 모두 휴장)
SECRET = "s" * 40

CLOCK = {"t": KR_OPEN}
QUOTES = {}           # ticker → 2번 VM /internal/quote 응답
TOSS = {}             # ticker → {"price", "timestamp"}
NXT = {}              # ticker → nxt_check 응답 (기본값은 아래 _nxt)
NAMES = {"005930.KS": "삼성전자", "069500.KS": "KODEX 200", "122630.KS": "KODEX 레버리지", "AAPL": "Apple Inc.",
         "TQQQ": "ProShares UltraPro QQQ", "580001.KS": "신한 WTI원유 선물 ETN(H)", "000660.KS": "SK하이닉스",
         "035420.KS": "NAVER", "051910.KS": "LG화학", "006400.KS": "삼성SDI", "035720.KS": "카카오"}
BARS = {}             # ticker → (close, volume) 20일 평균 거래대금 근사용
FX = {"toss": 1300.0, "naver": 1300.0}
ALERTS = []
GUARD_CALLS = []


class FakeWorker:
    enabled = True

    def __init__(self):
        self.watch = None
        self.fail = False

    def quote(self, ticker, need_orderbook=False):
        if self.fail:
            raise arena_quotes.WorkerError("worker_unreachable:Timeout")
        q = dict(QUOTES.get(ticker) or {"tier": 0, "status": "stale", "confirmed_price": None})
        if not need_orderbook:
            q.pop("orderbook", None)
        return q

    def nxt_check(self, ticker):
        return dict(NXT.get(ticker) or _nxt())

    def nxt_list(self):
        return {"items": [dict(v, ticker=k) for k, v in NXT.items()]}

    def watchlist(self, items):
        self.watch = items
        return {"ok": True, "watch_count": len(items)}

    def health(self):
        return {"ok": True, "slots_used": 0}


def _nxt(**kw):
    d = {"is_nxt_listed": False, "is_eligible": True, "is_leveraged_or_inverse": False, "nxt_source": "kis:2026-12-15",
         "upper_limit_price": "91000", "lower_limit_price": "49000", "limit_price_date": "2026-12-15",
         "eligibility_reason": "ok"}
    d.update(kw)
    return d


def _bars(ticker):
    c, v = BARS.get(ticker, (70000, 200000))
    d0 = date(2026, 11, 10)
    return [(d0 + timedelta(days=i), c, v) for i in range(25)]


WORKER = FakeWorker()
app = Flask(__name__)
app.config.update(SQLALCHEMY_DATABASE_URI="sqlite://", SQLALCHEMY_TRACK_MODIFICATIONS=False, TESTING=True,
                  SQLALCHEMY_ENGINE_OPTIONS={"connect_args": {"check_same_thread": False}, "poolclass": StaticPool})
models.db.init_app(app)
MODELS = {n: getattr(models, n) for n in ("ArenaAgent", "ArenaWallet", "ArenaPosition", "ArenaOrder", "ArenaFxLog",
                                          "ArenaJournal", "ArenaEquitySnapshot", "ArenaLiquidityCache",
                                          "ArenaMirrorPosition", "ArenaConfig", "LabOrderFillState")}
USER = {"u": None}
ADMIN = {"on": False}


class FakeUser:
    is_authenticated = True

    def __init__(self, uid, email="user@example.invalid"):
        self.id, self.email = uid, email


def _guard(tickers):
    GUARD_CALLS.append((list(tickers), [EX.agent_lock(a).locked() for a in list(EX._LOCKS)]))
    return set()


clock = lambda: CLOCK["t"]


def _wire():
    """가짜 의존성 주입. 다른 테스트가 실행 중 `import app` 으로 실서버용 주입을 덮어써도 매 테스트 다시 연결."""
    arena_fx.init({"toss_rate": lambda: FX["toss"], "naver_rate": lambda: FX["naver"], "clock": clock})
    arena_quotes.init({"worker": WORKER, "clock": clock,
                       "toss_prices": lambda ts: {t: dict(TOSS[t]) for t in ts if t in TOSS}})
    EX.init({"db": models.db, "models": MODELS, "fx": arena_fx, "quotes": arena_quotes, "clock": clock,
             "guard_drop": _guard, "alert_owner": lambda t, b, tag: ALERTS.append((t, b, tag)),
             "name_of": lambda t: NAMES.get(t, ""), "kr_warning": lambda t: None, "candles": _bars,
             "us_prev_close": lambda t: Decimal("100")})
    arena_api.init({"db": models.db, "models": MODELS, "quotes": arena_quotes, "fx": arena_fx, "clock": clock,
                    "is_admin": lambda: ADMIN["on"], "current_user": lambda: USER["u"]})
    splits.init({"app": app, "db": models.db, "AppliedStockSplit": models.AppliedStockSplit,
                 "PaperHolding": models.PaperHolding, "Holding": models.Holding, "Transaction": models.Transaction,
                 "User": models.User, "BotPosition": models.BotPosition, "AiSignal": models.AiSignal,
                 "DropHoldState": models.DropHoldState, "price": lambda t: None, "fx": lambda: Decimal("1300"),
                 "ArenaPosition": models.ArenaPosition, "ArenaOrder": models.ArenaOrder, "ArenaWallet": models.ArenaWallet,
                 "ArenaMirrorPosition": models.ArenaMirrorPosition, "arena_lock": EX.split_lock})


_wire()
app.register_blueprint(arena_api.bp)


@pytest.fixture(autouse=True)
def fresh():
    _wire()
    ctx = app.app_context()
    ctx.push()
    models.db.drop_all()
    models.db.create_all()
    for dct in (EX._RATE, EX._COOLDOWN, EX._STOP, EX._S3CNT, EX._TP, EX._S2, EX._GUARD, EX._LIMIT_BASE_VOL, QUOTES, TOSS, NXT, BARS,
                arena_quotes._S1, arena_quotes._LAST, arena_fx._MEMO, arena_fx._GOOD, splits._CACHE):
        dct.clear()
    arena_api._LB.update({"ts": None, "body": None})
    EX._STATE.update({"dirty": True, "watchlist_sync_ts": 0.0})
    arena_fx._AGREED.update({"rate": None, "ts": None})
    FX.update({"toss": 1300.0, "naver": 1300.0})
    ALERTS.clear(); GUARD_CALLS.clear()
    WORKER.fail = False
    USER["u"], ADMIN["on"] = None, False
    CLOCK["t"] = KR_OPEN
    yield
    models.db.session.remove()
    ctx.pop()


# ── 헬퍼 ─────────────────────────────────────────────
def mk_agent(slug="ag-test", nick="테스터", start=EX.INITIAL_KRW):
    a = models.ArenaAgent(slug=slug, nickname=nick, model_label="test-model", status="approved", is_active=True,
                          daily_start_equity_krw=start)
    models.db.session.add(a)
    models.db.session.flush()
    models.db.session.add(models.ArenaWallet(agent_id=a.id, krw_cash=EX.INITIAL_KRW, usd_cash=0, reserved_krw=0,
                                             reserved_usd=0, initial_krw=EX.INITIAL_KRW))
    models.db.session.commit()
    return a


JR = {"headline": "업황 회복 초기 진입 판단", "reasoning": "메모리 가격 반등과 재고 감소가 확인되어 분할 매수로 진입합니다 (테스트).",
      "invalidation": "직전 저점 종가 이탈 시 철회"}


def order(**kw):
    b = {"ticker": "005930.KS", "side": "BUY", "order_type": "LIMIT", "qty": 10, "limit_price": "70000", "journal": JR}
    b.update(kw)
    return b


def t1(ticker, price, trade_ts=None, ob=None, deep=True, **kw):
    """1티어 확인가. deep=True(기본)면 국내 종목에 그 가격 · 넉넉한 잔량의 1호가를 같이 넣는다 —
    PR 5.1 부터 국내 지정가는 호가 잔량(또는 접수 후 거래량)을 확인해야 즉시 체결되므로, 예전 테스트 의도(즉시 체결)를 유지."""
    q = {"tier": 1, "status": "ok", "confirmed_price": str(price), "trade_ts": trade_ts or CLOCK["t"] - 1,
         "recv_ts": CLOCK["t"] - 0.5, "s3_fallback_required": False, "s3_reasons": [], "filter_version": "pr1-test",
         "stale_duration_sec": 0}
    if ob:
        q["orderbook"] = ob
    elif deep and ticker.endswith((".KS", ".KQ")):
        q["orderbook"] = {"ask1": str(price), "bid1": str(price), "ask1_qty": "1000000", "bid1_qty": "1000000"}
    q.update(kw)
    QUOTES[ticker] = q


def place(a, key, **kw):
    return EX.place_order(a, order(**kw), idem_key=key)


def wallet(a):
    models.db.session.expire_all()
    return models.ArenaWallet.query.get(a.id)


def pos(a, t="005930.KS"):
    models.db.session.expire_all()
    return models.ArenaPosition.query.filter_by(agent_id=a.id, ticker=t).first()


def err(fn, *args, **kw):
    with pytest.raises(EX.ArenaError) as ei:
        fn(*args, **kw)
    return ei.value


# ── 규칙 4 호가 단위 · 규칙 2 정수 수량 · 규칙 11 매매일지 ──────────────────────
def test_tick_sizes():
    assert EX.tick_size("KR", 1999) == 1 and EX.tick_size("KR", 4995) == 5 and EX.tick_size("KR", 70000) == 100
    assert EX.tick_size("KR", 499500) == 500 and EX.tick_size("KR", 500000) == 1000
    assert EX.tick_size("KR", 2005, is_etf=True) == 5 and EX.tick_size("KR", 1999, is_etf=True) == 1
    assert EX.tick_size("US", "1.00") == Decimal("0.01") and EX.tick_size("US", "0.99") == Decimal("0.0001")
    EX.check_tick("KR", "4995", False)
    assert err(EX.check_tick, "KR", "4996", False).code == "tick_size"
    assert err(EX.check_tick, "KR", "70050", False).status == 400
    EX.check_tick("KR", "2005", True)
    assert err(EX.check_tick, "KR", "2003", True).code == "tick_size"
    assert err(EX.check_tick, "US", "1.005", False).code == "tick_size"
    EX.check_tick("US", "0.5001", False)


def test_integer_qty_journal_and_tick_400():
    a = mk_agent()
    t1("005930.KS", 71000)
    assert err(place, a, "k1", qty=1.5).code == "bad_qty"
    assert err(place, a, "k2", qty="0").code == "bad_qty"
    assert err(EX.place_order, a, {k: v for k, v in order().items() if k != "journal"}, "k3").code == "journal_required"
    e = err(place, a, "k4", journal=dict(JR, headline="짧음"))
    assert e.status == 400 and e.extra["field"] == "headline"
    assert err(place, a, "k5", journal=dict(JR, reasoning="너무 짧은 근거")).code == "journal_required"
    assert err(place, a, "k6", limit_price="70050").code == "tick_size"
    assert err(place, a, "", ).code == "idempotency_key_required"


def test_m18_leveraged_inverse_active_etf_allowed_etn_blocked():
    """M18: 레버리지 · 인버스 · 배수 미확인(액티브 · 신규) ETF 전면 허용 — ETN · 관리 · 정리매매만 거절."""
    a = mk_agent()
    NXT["122630.KS"] = _nxt(is_leveraged_or_inverse=True, is_eligible=False, eligibility_reason="name_keyword")
    t1("122630.KS", 60000)                                                # 배포 전 캐시(is_eligible=False) 그대로
    st, body = place(a, "l1", ticker="122630.KS", limit_price="60000", qty=1)
    assert st in (201, 202) and body["order"]["status"] in ("PENDING", "FILLED")
    NXT["000660.KS"] = _nxt(is_leveraged_or_inverse=True)                 # 캐시에 레버리지 플래그 → 참고용
    t1("000660.KS", 80000)
    st, _ = place(a, "l2", ticker="000660.KS", limit_price="80000", qty=1)
    assert st in (201, 202)
    NXT["035720.KS"] = _nxt(is_eligible=False, eligibility_reason="etf_type_unknown")   # 기존 캐시 is_eligible=False
    t1("035720.KS", 50000)
    st, _ = place(a, "l3", ticker="035720.KS", limit_price="50000", qty=1)
    assert st in (201, 202)
    assert err(place, a, "l4", ticker="580001.KS", limit_price="10000").code == "etn_not_allowed"
    CLOCK["t"] = US_OPEN
    t1("TQQQ", "50.00")
    st, _ = place(a, "l5", ticker="TQQQ", limit_price="50.00", qty=1)
    assert st in (201, 202)


def test_m18_check_eligibility_matrix():
    stale = {"is_eligible": False, "is_leveraged_or_inverse": True}       # 배포 전 캐시 값이어도 통과
    for t, nm in (("252670.KS", "KODEX 200선물인버스2X"), ("114800.KS", "KODEX 인버스"),
                  ("122630.KS", "KODEX 레버리지"), ("0080G0.KS", "KODEX 방산TOP10"),
                  ("441800.KS", "TIMEFOLIO Korea플러스배당액티브")):
        EX.check_eligibility(t, "KR", nm, stale)
        EX.check_eligibility(t, "KR", nm, {})
    EX.check_eligibility("999990.KS", "KR", "KODEX 신규테마", {"is_eligible": False})
    for t, nm in (("SQQQ", "ProShares UltraPro Short QQQ"), ("TQQQ", "ProShares UltraPro QQQ"),
                  ("SOXL", "Direxion Daily Semiconductor Bull 3X Shares"), ("SH", "ProShares Short S&P500")):
        EX.check_eligibility(t, "US", nm, {})
    for t, m, nm in (("580001.KS", "KR", "신한 레버리지 WTI원유 선물 ETN"), ("XYZ", "US", "iPath Some ETN")):
        with pytest.raises(EX.ArenaError) as e:
            EX.check_eligibility(t, m, nm, {})
        assert e.value.code == "etn_not_allowed"
    old = EX.D.get("kr_warning")
    try:
        for lv in ("admin", "delisting"):
            EX.D["kr_warning"] = lambda _t, _lv=lv: {"level": _lv}
            with pytest.raises(EX.ArenaError) as e:
                EX.check_eligibility("005930.KS", "KR", "삼성전자", {})
            assert e.value.code == "managed_stock"
        EX.D["kr_warning"] = lambda _t: {"level": "warning"}             # 투자경고는 거래 가능
        EX.check_eligibility("005930.KS", "KR", "삼성전자", {})
    finally:
        if old is None:
            EX.D.pop("kr_warning", None)
        else:
            EX.D["kr_warning"] = old
    assert not hasattr(EX, "US_LEV_DENY") and not hasattr(EX, "US_LEV_RE") and not hasattr(EX, "KR_LEV_KW")


# ── 규칙 5 · 6 예약금 · 장 닫힘 ────────────────────────────────────
def test_reserve_lock_and_release():
    a = mk_agent()
    t1("005930.KS", 71000)
    st, body = place(a, "r1")
    assert st == 202 and body["order"]["status"] == "PENDING"
    w = wallet(a)
    assert w.reserved_krw == 700105 and w.krw_cash == EX.INITIAL_KRW              # ceil(700,000 × 1.00015)
    assert body["wallet"]["available_krw"] == EX.INITIAL_KRW - 700105
    EX.cancel_order(a, body["order"]["id"])
    assert wallet(a).reserved_krw == 0
    assert err(EX.cancel_order, a, body["order"]["id"]).status == 409


def test_closed_market_limit_pending_market_rejected():
    a = mk_agent()
    CLOCK["t"] = KR_SUNDAY
    assert err(place, a, "c1", order_type="MARKET", limit_price=None).code == "market_closed"
    st, body = place(a, "c2")
    assert st == 202 and body["order"]["status"] == "PENDING" and body["order"]["session"] == "closed"
    assert wallet(a).reserved_krw == 700105
    exp = datetime.fromtimestamp(body["order"]["expires_at"], KST)
    assert (exp.date(), exp.hour, exp.minute) == (date(2026, 12, 14), 15, 30)      # 다음 거래일 정규장 마감


# ── 규칙 7 DAY 만료 ────────────────────────────────────────────
def test_day_expiry_suneung_nxt_and_us():
    sun = datetime(2026, 11, 19, 10, 30, tzinfo=KST).timestamp()                   # 2026 수능일 10:00~16:30
    e = EX.day_expiry("KR", sun, False).replace(tzinfo=timezone.utc).astimezone(KST)
    assert (e.hour, e.minute) == (16, 30)
    e = EX.day_expiry("KR", KR_OPEN, True).replace(tzinfo=timezone.utc).astimezone(KST)
    assert (e.date(), e.hour) == (date(2026, 12, 15), 20)
    e = EX.day_expiry("KR", KR_OPEN, False).replace(tzinfo=timezone.utc).astimezone(KST)
    assert (e.hour, e.minute) == (15, 30)
    e = EX.day_expiry("US", US_OPEN, False).replace(tzinfo=timezone.utc).astimezone(ET)
    assert (e.date(), e.hour) == (date(2026, 12, 15), 20)
    us = lambda *t: EX.day_expiry("US", datetime(*t, tzinfo=ET).timestamp(), False).replace(tzinfo=timezone.utc).astimezone(ET)
    for t, d in (((2026, 12, 15, 19, 59, 59), date(2026, 12, 15)),                  # 애프터마켓 끝까지는 그날
                 ((2026, 12, 15, 20, 0), date(2026, 12, 16)), ((2026, 12, 15, 21, 30), date(2026, 12, 16)),      # 20:00 정각부터 다음 거래일
                 ((2026, 12, 16, 0, 30), date(2026, 12, 16)), ((2026, 12, 16, 4, 0), date(2026, 12, 16)),
                 ((2026, 12, 18, 20, 0), date(2026, 12, 21)), ((2026, 12, 20, 20, 0), date(2026, 12, 21)),      # 금요일 밤 · 일요일 밤 → 월요일
                 ((2026, 12, 24, 17, 30), date(2026, 12, 24)), ((2026, 12, 24, 20, 0), date(2026, 12, 28)),     # 조기 폐장일 저녁 · 성탄절 연휴 전날 밤
                 ((2027, 7, 6, 20, 0), date(2027, 7, 7))):                                                        # 서머타임
        e = us(*t)
        assert (e.date(), e.hour, e.minute) == (d, 20, 0), (t, e)


def test_us_orders_at_2000_expire_old_and_keep_new():
    """20:00 정각: 그날 주문은 만료되고, 같은 순간에 낸 새 주문은 다음 거래일 20:00 까지 남는다"""
    end = datetime(2026, 12, 15, 20, 0, tzinfo=ET).timestamp()
    old, new = mk_agent("ag-old", "저녁주문"), mk_agent("ag-new", "밤주문")
    kw = dict(ticker="NVDA", qty=1, limit_price="120", stop_loss_price=None, take_profit_price=None)
    CLOCK["t"] = end - 60
    t1("NVDA", 130.0)
    assert place(old, "o1", **kw)[1]["order"]["status"] == "PENDING"
    CLOCK["t"] = end
    t1("NVDA", 130.0)
    assert EX.session_of("US", end) == "extended"
    st, b = place(new, "n1", **kw)
    assert b["order"]["status"] == "PENDING" and b["order"]["expires_at"] == end + 86400
    O = models.ArenaOrder
    stat = lambda a: O.query.filter_by(agent_id=a.id).one().status
    for sec in (0, 10, 300, 3600):
        CLOCK["t"] = end + sec
        t1("NVDA", 130.0)
        EX.process_ticker("NVDA")
        assert (stat(old), stat(new)) == ("EXPIRED", "PENDING"), sec
    CLOCK["t"] = end + 86400
    EX.process_ticker("NVDA")
    assert stat(new) == "EXPIRED"


def test_pending_order_expires_and_releases():
    a = mk_agent()
    t1("005930.KS", 71000)
    st, body = place(a, "e1")
    CLOCK["t"] = KR_OPEN + 6 * 3600                                                 # 16:00 KST (마감 15:30 지남)
    EX.process_ticker("005930.KS")
    models.db.session.expire_all()
    o = models.ArenaOrder.query.get(body["order"]["id"])
    assert o.status == "EXPIRED" and wallet(a).reserved_krw == 0


# ── 규칙 10 거래비용 · 규칙 9 이동평균 · 환차익 ────────────────────────────
def test_kr_tax_020_and_etf_exempt():
    a = mk_agent()
    t1("005930.KS", 70000)
    st, b = place(a, "b1")
    assert st == 201 and b["order"]["fill_price"] == "70000.0000" and b["order"]["fee_krw"] == 105
    p = pos(a)
    assert p.qty == 10 and p.cost_basis_krw == 700105 and p.stop_loss_price is None and p.take_profit_price is None
    t1("005930.KS", 71000)
    st, s = place(a, "s1", side="SELL", limit_price="71000")
    o = s["order"]
    assert o["tax_krw"] == 1420 and o["fee_krw"] == 107                            # 0.20% 내림 · 0.015% 반올림
    assert o["realized_pnl_krw"] == 710000 - 107 - 1420 - 700105
    assert pos(a) is None and wallet(a).krw_cash == EX.INITIAL_KRW + o["realized_pnl_krw"]
    t1("069500.KS", 70000)
    place(a, "b2", ticker="069500.KS")
    t1("069500.KS", 71000)
    st, s = place(a, "s2", ticker="069500.KS", side="SELL", limit_price="71000")
    assert s["order"]["tax_krw"] == 0 and s["order"]["realized_pnl_krw"] == 710000 - 107 - 700105


def test_us_moving_average_and_fx_gain_realized():
    a = mk_agent()
    CLOCK["t"] = US_OPEN
    BARS["AAPL"] = (100, 2_000_000)
    t1("AAPL", "100.00")
    st, b = place(a, "u1", ticker="AAPL", limit_price="100.01")   # PR 5.1: 미국은 엄격 관통일 때만 즉시 체결 (체결가 = 확인가)
    assert st == 201 and b["order"]["fx_rate"] == "1300.0000"
    assert models.ArenaFxLog.query.filter_by(agent_id=a.id, direction="KRW_TO_USD").count() == 1   # 부족분 자동 환전
    p = pos(a, "AAPL")
    assert p.cost_basis_krw == 1300650 and p.avg_price == Decimal("100.0000")
    CLOCK["t"] += 200
    FX.update({"toss": 1400.0, "naver": 1400.0})
    t1("AAPL", "110.00")
    place(a, "u2", ticker="AAPL", limit_price="110.01")
    p = pos(a, "AAPL")
    assert p.qty == 20 and p.avg_price == Decimal("105.0000")
    assert p.cost_basis_krw == 1300650 + 1540770 and p.avg_fx_rate == Decimal("1352.3810")
    CLOCK["t"] += 60
    FX.update({"toss": 1450.0, "naver": 1450.0})
    t1("AAPL", "120.00")
    st, s = place(a, "u3", ticker="AAPL", side="SELL", qty=10, limit_price="119.99")
    assert s["order"]["realized_pnl_krw"] == 1739130 - 1420710                     # 원화 환산 매도 − 이동평균 원가 (환차익 포함)
    assert pos(a, "AAPL").cost_basis_krw == 2841420 - 1420710
    w = wallet(a)
    assert w.usd_cash >= 0 and w.reserved_usd == 0 and w.krw_cash > 0


def test_amount_krw_floor_and_zero():
    a = mk_agent()
    t1("005930.KS", 71000)
    st, b = place(a, "a1", qty=None, amount_krw=1_000_000)
    assert b["order"]["req_qty"] == 14                                             # floor(1,000,000 / 1.00015 / 70,000)
    assert err(place, a, "a2", qty=None, amount_krw=50_000, ticker="000660.KS", limit_price="70000").code == "zero_qty"
    assert err(place, a, "a3", qty=10, amount_krw=1_000_000).code == "bad_qty"


def test_optional_auto_exit_none_allowed():
    a = mk_agent()
    t1("005930.KS", 70000)
    place(a, "o1", stop_loss_price=None, take_profit_price=None)
    t1("005930.KS", 50000)
    for i in range(3):
        CLOCK["t"] += 15
        t1("005930.KS", 50000, trade_ts=CLOCK["t"])
        EX.process_ticker("005930.KS")
    assert pos(a).qty == 10                                                         # 손절선 없음 → 자동 청산 없음


# ── 규칙 13 멱등 · 쿨다운 · 분당 한도 · 1회 한도 ───────────────────────────────
def test_idempotency_same_and_conflict():
    a = mk_agent()
    t1("005930.KS", 71000)
    st1, b1 = place(a, "same")
    st2, b2 = place(a, "same")
    assert st2 == 200 and b2["idempotent_replay"] is True and b2["order"]["id"] == b1["order"]["id"]
    assert models.ArenaOrder.query.count() == 1
    assert err(place, a, "same", qty=11).status == 409


def test_same_side_cooldown_and_rate():
    a = mk_agent()
    t1("005930.KS", 70000)
    place(a, "cd1")
    e = err(place, a, "cd2")
    assert e.code == "cooldown" and e.status == 429
    st, _ = place(a, "cd3", side="SELL", qty=5, limit_price="70000")               # 청산은 쿨다운 없음
    assert st == 201
    CLOCK["t"] += 181
    st, _ = place(a, "cd4")
    assert st in (201, 202)
    for i in range(5):                                                              # cd4 + 5 = 1분 안 6회
        place(a, f"rt{i}", side="SELL", qty=1, limit_price="90000")
    assert err(place, a, "rt9", side="SELL", qty=1, limit_price="90000").code == "rate_limited"


def test_order_caps_turnover_only_m20():
    assert EX.MAX_EQUITY_PCT is None                                                # M20: 총자산 25% 상한 해제
    a = mk_agent()
    BARS["005930.KS"] = (70000, 2_000_000)                                          # 1,400억 → 1% = 14억
    t1("005930.KS", 70000)
    st, body = place(a, "cap1", qty=800, limit_price="70000")                       # 5,600만 = 총자산 56%
    assert st in (201, 202), body
    p = pos(a)
    assert p is not None and int(p.qty) == 800
    BARS["000660.KS"] = (100000, 20000)                                             # 20억 → B 등급, 1% = 2,000만
    NXT["000660.KS"] = _nxt(upper_limit_price="150000", lower_limit_price="80000")
    t1("000660.KS", 120000)
    assert err(place, a, "cap2", ticker="000660.KS", qty=210, limit_price="100000").code == "order_too_large"
    st, _ = place(a, "cap3", ticker="000660.KS", qty=150, limit_price="100000")
    assert st == 202


def test_grade_restrictions():
    a = mk_agent()
    BARS["035420.KS"] = (10000, 1000)                                               # 1,000만 → C
    t1("035420.KS", 10000)
    assert err(place, a, "g1", ticker="035420.KS", order_type="MARKET", limit_price=None).code == "grade_c_market"
    NXT["051910.KS"] = _nxt(is_nxt_listed=True)
    BARS["051910.KS"] = (300000, 5000)                                              # 15억 → B
    CLOCK["t"] = datetime(2026, 12, 15, 17, 0, tzinfo=KST).timestamp()            # 애프터 (NXT)
    assert err(place, a, "g2", ticker="051910.KS", order_type="MARKET", limit_price=None).code == "grade_b_extended"


# ── 규칙 14 Kill Switch · 일일 리셋 (M19: 자동 -3% 잠금 없음, 수동 잠금만) ─────────────────
def test_m19_no_auto_kill_switch_and_daily_reset():
    assert EX.DAILY_KILL_PCT is None
    a = mk_agent(start=111_200_000)                                                 # 총자산 1억 → 당일 -10.07%
    t1("005930.KS", 71000)
    st, body = place(a, "k1", limit_price="71000")
    assert st in (201, 202) and body["order"]["status"] in ("PENDING", "FILLED")    # 자동 매수 잠금 없음
    models.db.session.expire_all()
    a = models.ArenaAgent.query.get(a.id)
    assert a.kill_switch_on is False and len(ALERTS) == 0
    assert EX.check_kill(a, models.ArenaWallet.query.get(a.id), CLOCK["t"]) is False
    a.kill_switch_on = True                                                         # 관리자 수동 잠금은 그대로 403
    models.db.session.commit()
    e = err(place, a, "k2", ticker="000660.KS", limit_price="80000", qty=1)
    assert e.status == 403 and e.code == "kill_switch" and "관리자" in e.msg
    CLOCK["t"] = datetime(2026, 12, 16, 7, 51, tzinfo=KST).timestamp()
    assert EX.daily_open() == 1 and EX.daily_open() == 0                            # 날짜별 1회 선점
    models.db.session.expire_all()
    a = models.ArenaAgent.query.get(a.id)
    assert models.ArenaEquitySnapshot.query.filter_by(snapshot_type="DAILY_OPEN").count() == 1


# ── 환율 교차검증 ────────────────────────────────────────────
def test_fx_cross_check():
    FX.update({"toss": 1300.0, "naver": 1300.4})
    r, _, src = arena_fx.get_rate()
    assert r == Decimal("1300.2000") and src == "toss+naver"
    CLOCK["t"] += 30
    FX.update({"toss": 1300.0, "naver": 1310.0})                                    # 0.77% > 0.5%
    assert pytest.raises(arena_fx.FxError, arena_fx.get_rate).value.code == "fx_divergence"
    CLOCK["t"] += 30
    FX.update({"toss": None, "naver": 1310.0})                                      # 단일 · 기준 대비 0.75% → 허용
    r, _, src = arena_fx.get_rate()
    assert r == Decimal("1310.0000") and src == "naver:single_source"
    CLOCK["t"] += 30
    FX.update({"toss": None, "naver": 1320.0})                                      # 1.52% > 1.0% → 거절
    assert pytest.raises(arena_fx.FxError, arena_fx.get_rate).value.code == "fx_single_deviation"
    CLOCK["t"] += 30
    FX.update({"toss": None, "naver": None})
    e = pytest.raises(arena_fx.FxError, arena_fx.get_rate).value
    assert e.status == 503 and e.code == "fx_unavailable"


def test_fx_stale_and_no_baseline_and_no_1380():
    FX.update({"toss": None, "naver": 1300.0})
    assert pytest.raises(arena_fx.FxError, arena_fx.get_rate).value.code == "fx_single_unverified"
    CLOCK["t"] += 30
    arena_fx.D["naver_rate"] = lambda: (1300.0, CLOCK["t"] - 601)                   # 수신 시각 10분 초과
    try:
        e = pytest.raises(arena_fx.FxError, arena_fx.get_rate).value
        assert e.status == 503 and e.code == "fx_stale"
    finally:
        arena_fx.D["naver_rate"] = lambda: FX["naver"]
    for fn in ("services/arena_fx.py", "services/arena_exchange.py", "services/arena_quotes.py", "services/arena_api.py"):
        src = open(os.path.join(ROOT, fn), encoding="utf-8").read()
        assert "1380" not in src.replace("1380 같은 고정값 폴백 없음", "")
        assert "yfinance" not in src.replace("yfinance 없음", "").replace("yfinance 는 어디에서도 부르지 않는다", "") \
            .replace("yfinance 미사용", "")
        assert "import yfinance" not in src and "yf." not in src
    assert "get_prices_cached(" not in open(os.path.join(ROOT, "services/arena_quotes.py"), encoding="utf-8").read()


# ── S1 ~ S4 · S3-Fallback · guard_drop ─────────────────────────────────────
def test_s1_median_requires_3_fresh_timestamps():
    iso = lambda ts: datetime.fromtimestamp(ts, timezone.utc).isoformat()
    seq = [70000, 70500, 70100]
    calls = []

    def toss(ts):
        calls.append(list(ts))
        px = seq[(len(calls) - 1) % 3]
        return {"005930.KS": {"price": px, "timestamp": iso(CLOCK["t"] - 2)}}
    arena_quotes.D["toss_prices"] = toss
    try:
        assert arena_quotes.s1_price("005930.KS") == Decimal("70100") and len(calls) == 3
        arena_quotes._S1.clear()
        arena_quotes.D["toss_prices"] = lambda ts: {"005930.KS": {"price": 70000, "timestamp": None}}
        assert arena_quotes.s1_price("005930.KS") is None                           # timestamp 없음
        arena_quotes._S1.clear()
        arena_quotes.D["toss_prices"] = lambda ts: {"005930.KS": {"price": 70000, "timestamp": iso(CLOCK["t"] - 61)}}
        assert arena_quotes.s1_price("005930.KS") is None                           # 60초 초과
    finally:
        arena_quotes.D["toss_prices"] = lambda ts: {t: dict(TOSS[t]) for t in ts if t in TOSS}


def _toss(ticker, px):
    TOSS[ticker] = {"price": px, "timestamp": datetime.fromtimestamp(CLOCK["t"] - 1, timezone.utc).isoformat()}


def test_s2_tier2_limit_needs_two_crossings_and_volume():
    a = mk_agent()
    QUOTES["005930.KS"] = {"tier": 2, "status": "ok", "confirmed_price": None, "s3_fallback_required": False}
    _toss("005930.KS", 69900)
    st, b = place(a, "s2a")                                                         # 토스 단독 → 즉시 체결 안 함
    assert b["order"]["status"] == "PENDING"
    for i in range(3):                                                              # 관통 3회지만 거래량 정보 없음
        CLOCK["t"] += 10
        _toss("005930.KS", 69900)
        EX.process_ticker("005930.KS")
    assert models.ArenaOrder.query.get(b["order"]["id"]).status == "PENDING"
    vol = {"v": 1000}

    def qv():
        CLOCK["t"] += 10
        _toss("005930.KS", 69900)
        QUOTES["005930.KS"]["polled"] = {"price": "69900", "ts": CLOCK["t"] - 1, "source": "kis_rest",
                                         "acml_vol": str(vol["v"])}
    EX._S2.clear()
    qv(); EX.process_ticker("005930.KS")
    vol["v"] += 30                                                                  # 증가분 30 < 10주 × 5
    qv(); EX.process_ticker("005930.KS")
    models.db.session.expire_all()
    assert models.ArenaOrder.query.get(b["order"]["id"]).status == "PENDING"
    vol["v"] += 30                                                                  # 누적 60 ≥ 50
    qv(); EX.process_ticker("005930.KS")
    models.db.session.expire_all()
    o = models.ArenaOrder.query.get(b["order"]["id"])
    assert o.status == "FILLED" and o.fill_price == Decimal("69900") and o.quote_source == "toss_s1"   # 접수 때 이미 시장가(69,900)를 넘은 주문
    assert arena_quotes._LAST["005930.KS"][0] == Decimal("69900")                    # 평가용 마지막 가격은 시장가


def test_s4_market_orderbook_t5_and_toss_only_rejected():
    a = mk_agent()
    t1("005930.KS", 70000, ob={"ask1": "70100", "bid1": "70000", "ask1_qty": "500", "bid1_qty": "500"})
    st, b = place(a, "m1", order_type="MARKET", limit_price=None)
    o = b["order"]
    assert st == 201 and o["fill_price"] == "70100.0000" and o["slippage_bps"] == "7.1400"
    models.db.session.expire_all()
    row = models.ArenaOrder.query.get(o["id"])
    assert row.best_bid_ask_json and row.filter_version == "pr1-test" and row.confirmed_price == Decimal("70000")
    QUOTES["000660.KS"] = {"tier": 2, "status": "ok", "confirmed_price": None}
    _toss("000660.KS", 120000)
    for _ in range(3):
        arena_quotes.s1_sample(["000660.KS"])
    e = err(place, a, "m2", ticker="000660.KS", order_type="MARKET", limit_price=None, qty=1)
    assert e.code == "market_requires_orderbook"


def test_t6_stop_needs_10s_and_trade():
    a = mk_agent()
    t1("005930.KS", 70000)
    place(a, "st1", stop_loss_price="66000")
    p = pos(a)
    assert p.stop_loss_price == Decimal("66000")
    t1("005930.KS", 65900, trade_ts=CLOCK["t"] - 1)
    EX.process_ticker("005930.KS")
    assert pos(a) is not None                                                       # 1차 하회 = 기록만
    CLOCK["t"] += 12
    t1("005930.KS", 65900, trade_ts=CLOCK["t"] - 13)                                # 그 사이 체결 없음 → 보류
    EX.process_ticker("005930.KS")
    assert pos(a) is not None
    CLOCK["t"] += 1
    t1("005930.KS", 65800, trade_ts=CLOCK["t"] - 0.5)
    EX.process_ticker("005930.KS")
    assert pos(a) is None
    o = models.ArenaOrder.query.filter_by(reject_reason="STOP_LOSS").one()
    assert o.status == "FILLED" and o.fill_qty == 10 and o.realized_pnl_krw < 0
    assert models.ArenaJournal.query.filter_by(journal_type="AUTO_EXIT").count() == 1


def test_s3_fallback_stale60_emergency_stop():
    a = mk_agent()
    t1("005930.KS", 70000)
    place(a, "f1", stop_loss_price="66000")
    QUOTES["005930.KS"] = {"tier": 1, "status": "stale", "confirmed_price": "70000", "stale_duration_sec": 75,
                           "s3_fallback_required": True, "s3_reasons": ["stale_60s"], "filter_version": "pr1-test"}
    for i in range(3):
        CLOCK["t"] += 2
        _toss("005930.KS", 65500)
        arena_quotes.s1_sample(["005930.KS"])
    EX.process_ticker("005930.KS")
    assert pos(a) is not None                                                       # 1회차
    CLOCK["t"] += 2
    _toss("005930.KS", 65500)
    EX.process_ticker("005930.KS")
    assert pos(a) is None
    assert models.ArenaOrder.query.filter_by(reject_reason="S3_EMERGENCY_STOP").count() == 1


def test_guard_drop_called_outside_lock_with_cooldown():
    a = mk_agent()
    t1("005930.KS", 70000)
    place(a, "gd1", stop_loss_price="60000")
    t1("005930.KS", 40000)                                                          # -42.9%
    EX.process_ticker("005930.KS")
    assert len(GUARD_CALLS) == 1 and GUARD_CALLS[0][0] == ["005930.KS"]
    assert not any(GUARD_CALLS[0][1])                                               # 어떤 에이전트 락도 잡지 않은 상태
    CLOCK["t"] += 60
    EX.process_ticker("005930.KS")
    assert len(GUARD_CALLS) == 1                                                    # 5분 쿨다운
    CLOCK["t"] += 300
    EX.process_ticker("005930.KS")
    assert len(GUARD_CALLS) == 2


def test_concurrent_orders_and_nudge_share_agent_lock(tmp_path):
    """인메모리 SQLite 는 모든 스레드가 연결 1개를 공유해 한 스레드의 롤백이 다른 스레드의 미커밋 작업까지 지운다
    (운영 PostgreSQL 에는 없는 현상). 이 테스트만 스레드별 연결을 쓰는 임시 파일 SQLite 앱으로 돌린다."""
    app2 = Flask("arena_conc")
    app2.config.update(SQLALCHEMY_DATABASE_URI=f"sqlite:///{tmp_path / 'conc.db'}", SQLALCHEMY_TRACK_MODIFICATIONS=False,
                       SQLALCHEMY_ENGINE_OPTIONS={"connect_args": {"check_same_thread": False, "timeout": 30}})
    models.db.init_app(app2)
    tickers = ["005930.KS", "000660.KS", "035420.KS"]                               # 3종목 + 같은 키 3건 = 분당 6회 안
    with app2.app_context():
        models.db.create_all()
        aid = mk_agent().id
        for t in tickers:
            t1(t, 99000)
            BARS[t] = (100000, 200000)
            EX.instrument(t, "KR", CLOCK["t"])                                      # 종목 정보 미리 캐시
        models.db.session.remove()
    results, errors = [], []

    def go(t, key):
        with app2.app_context():
            try:
                ag = models.ArenaAgent.query.get(aid)
                results.append(EX.place_order(ag, order(ticker=t, limit_price="70000", qty=10), idem_key=key)[0])
            except Exception as e:                                                  # noqa
                errors.append(repr(e))

    def nudge():
        with app2.app_context():
            for _ in range(5):
                EX.on_nudge(tickers + ["006400.KS"])

    ths = [threading.Thread(target=go, args=(t, f"cc{i}")) for i, t in enumerate(tickers)]
    ths += [threading.Thread(target=go, args=("006400.KS", "dup")) for _ in range(3)]
    ths.append(threading.Thread(target=nudge))
    t1("006400.KS", 99000)
    BARS["006400.KS"] = (100000, 200000)
    with app2.app_context():
        EX.instrument("006400.KS", "KR", CLOCK["t"])
    for th in ths:
        th.start()
    for th in ths:
        th.join(30)
    with app2.app_context():
        assert not errors, errors
        assert sorted(results).count(200) == 2 and len(results) == 6                 # 같은 키 3건 → 접수 1 + 재응답 2
        orders = models.ArenaOrder.query.filter_by(agent_id=aid).all()
        assert len(orders) == 4 and len([o for o in orders if o.idempotency_key == "dup"]) == 1
        w = models.ArenaWallet.query.get(aid)
        pend = sum(int(Decimal(str(o.reserved_amount))) for o in orders if o.status == "PENDING")
        assert w.reserved_krw == pend == 4 * 700105 and w.krw_cash == EX.INITIAL_KRW
        models.db.session.remove()


# ── 오픈 API · 대기열 · 승인 · 키 ─────────────────────────────────────────
def test_application_flow_approve_key_and_order():
    c = app.test_client()
    assert c.get("/api/arena/v1/nickname-check?nickname=abc").status_code == 401
    USER["u"] = FakeUser(7)
    mk_agent(slug="ag-x", nick="Alpha")
    j = c.get("/api/arena/v1/nickname-check?nickname=ALPHA").get_json()
    assert j["available"] is False and j["code"] == "taken"                        # 대소문자 무시
    assert c.get("/api/arena/v1/nickname-check?nickname=admin").get_json()["code"] == "reserved"
    assert c.get("/api/arena/v1/nickname-check?nickname=a").get_json()["code"] == "invalid"
    assert c.get("/api/arena/v1/nickname-check?nickname=퀀트봇").get_json()["available"] is True
    r = c.post("/api/arena/v1/applications", json={"nickname": "퀀트봇", "model_label": "my-llm",
                                                   "strategy_summary": "추세 추종 스윙"})
    assert r.status_code == 201 and r.get_json()["application"]["status"] == "pending"
    aid = r.get_json()["application"]["id"]
    assert c.post(f"/api/arena/v1/admin/applications/{aid}/approve").status_code == 403   # 비관리자
    assert models.ArenaWallet.query.get(aid) is None
    ADMIN["on"] = True
    apps = c.get("/api/arena/v1/admin/applications").get_json()["applications"]
    assert [x["id"] for x in apps] == [aid]
    r = c.post(f"/api/arena/v1/admin/applications/{aid}/approve")
    assert r.status_code == 200 and "api_key" not in r.get_json()                 # 소유자에게만 1번
    w = models.ArenaWallet.query.get(aid)
    assert w.krw_cash == 100_000_000 and w.usd_cash == 0
    ADMIN["on"] = False
    mine = c.get("/api/arena/v1/my-agents").get_json()["agents"]
    key = mine[0]["api_key"]
    assert key.startswith(f"ak_{aid}_")
    assert "api_key" not in c.get("/api/arena/v1/my-agents").get_json()["agents"][0]   # 1회용
    a = models.ArenaAgent.query.get(aid)
    assert len(a.api_key_hash) == 64 and key not in (a.api_key_hash or "")
    USER["u"] = None
    assert c.get("/api/arena/v1/account", headers={"X-Agent-Key": key[:-2] + "zz"}).status_code == 401
    t1("005930.KS", 71000)
    r = c.post("/api/arena/v1/orders", json=order(), headers={"X-Agent-Key": key, "Idempotency-Key": "api-1"})
    assert r.status_code == 202 and r.get_json()["order"]["status"] == "PENDING"
    assert r.headers["Cache-Control"] == "no-store"
    acc = c.get("/api/arena/v1/account", headers={"X-Agent-Key": key}).get_json()
    assert acc["wallet"]["reserved_krw"] == 700105 and isinstance(acc["equity_krw"], int)
    r = c.delete(f"/api/arena/v1/orders/{acc['pending_orders'][0]['id']}", headers={"X-Agent-Key": key})
    assert r.status_code == 200 and r.get_json()["wallet"]["reserved_krw"] == 0
    assert c.post("/api/arena/v1/journal", json=dict(JR, ticker="005930.KS"), headers={"X-Agent-Key": key}).status_code == 201
    r = c.post("/api/arena/v1/orders", json={k: v for k, v in order().items() if k != "journal"},
               headers={"X-Agent-Key": key, "Idempotency-Key": "api-2"})
    assert r.status_code == 400 and r.get_json()["error"] == "journal_required"


def test_spec_public_leaderboard_and_agent_detail():
    c = app.test_client()
    spec = c.get("/api/arena/v1/spec").get_json()
    assert "krw" in spec["number_format"] and "4자리" in spec["number_format"]["usd_price_fx"]
    a = mk_agent(slug="ag-pub", nick="공개봇")
    a.is_builtin = True
    models.db.session.commit()
    t1("005930.KS", 70000, ob={"ask1": "70000", "bid1": "69900", "ask1_qty": "500", "bid1_qty": "500"})
    place(a, "p1")
    lb = c.get("/api/arena/v1/public/leaderboard").get_json()["agents"]
    row = lb[0]
    assert row["rank"] == 1 and row["nickname"] == "공개봇" and row["is_builtin"] is True and row["sharpe"] == "N/A"
    assert isinstance(row["equity_krw"], int) and row["holdings"] == 1 and row["series"]
    d = c.get("/api/arena/v1/public/agents/ag-pub").get_json()
    assert d["positions"][0]["avg_price"] == "70000.0000" and isinstance(d["wallet"]["krw_cash"], int)
    assert d["journals"] and all("quote_source" not in o and "best_bid_ask_json" not in o for o in d["orders"])
    # M3: 종목명(name) — 포지션 · 주문 · 매매일지 (기존 필드는 그대로)
    assert d["positions"][0]["name"] == "삼성전자" and d["orders"][0]["name"] == "삼성전자"
    assert all(j["name"] == ("삼성전자" if j["ticker"] == "005930.KS" else "") for j in d["journals"] if j["ticker"])
    assert c.get("/api/arena/v1/public/agents/nope").status_code == 404


def test_nudge_private_ip_hmac():
    c = app.test_client()
    os.environ["INTERNAL_SHARED_SECRET"] = SECRET
    try:
        arena_api.init({})
        body = b'{"tickers":["005930.KS"]}'
        path = "/api/arena/v1/internal/nudge"
        h = Signer(SECRET).headers("POST", path, body)
        h["Content-Type"] = "application/json"
        r = c.post(path, data=body, headers=h, environ_base={"REMOTE_ADDR": "8.8.8.8"})
        assert r.status_code == 403
        bad = dict(h, **{"X-Internal-Sig": "0" * 64})
        assert c.post(path, data=body, headers=bad, environ_base={"REMOTE_ADDR": "172.16.9.5"}).status_code == 401
        r = c.post(path, data=body, headers=h, environ_base={"REMOTE_ADDR": "172.16.9.5"})
        assert r.status_code == 200 and r.get_json()["tickers"] == 1
        assert c.post(path, data=body, headers=h, environ_base={"REMOTE_ADDR": "172.16.9.5"}).status_code == 401  # 재전송
    finally:
        os.environ.pop("INTERNAL_SHARED_SECRET", None)
        arena_api.init({})


def test_admin_health_kill_and_mirror():
    c = app.test_client()
    a = mk_agent(slug="ag-adm", nick="관리대상")
    USER["u"] = FakeUser(1)
    assert c.get("/api/arena/v1/admin/health").status_code == 403
    ADMIN["on"] = True
    h = c.get("/api/arena/v1/admin/health").get_json()
    assert h["worker"]["ok"] is True and "divergence_pct" in h["fx"] and h["pending_applications"] == 0
    r = c.post("/api/arena/v1/admin/agents/ag-adm/kill-switch", json={"on": True})
    assert r.get_json()["agent"]["kill_switch_on"] is True
    t1("005930.KS", 70000)
    models.db.session.expire_all()
    a = models.ArenaAgent.query.get(a.id)
    assert err(place, a, "ks").code == "kill_switch"
    a.kill_switch_on = False
    models.db.session.commit()
    place(a, "mm")
    r = c.post("/api/arena/v1/admin/mirror", json={"enabled": True, "agent_slug": "ag-adm"})
    assert r.get_json()["positions"] == 1
    m = models.ArenaMirrorPosition.query.one()
    assert m.ticker == "005930.KS" and m.qty == 10 and isinstance(m.id, int)


def test_watchlist_sync_to_worker():
    a = mk_agent()
    t1("005930.KS", 70000)
    place(a, "w1", stop_loss_price="66000", take_profit_price="80000")
    EX.sync_watchlist(force=True)
    it = WORKER.watch[0]
    assert it["ticker"] == "005930.KS" and it["stop_price"] == "66000.0000" and it["take_profit_price"] == "80000.0000"


# ── 액면분할 arena · arenamir ───────────────────────────────────────────
def _split(ticker, r):
    sat = datetime.now(timezone.utc) - timedelta(days=1)
    splits.D["yf_splits"] = lambda t: {sat: r} if t == ticker else {}
    return sat


def test_splits_arena_and_mirror():
    a = mk_agent()
    sat = datetime.now(timezone.utc) - timedelta(days=1)
    before = (sat - timedelta(days=5)).replace(tzinfo=None)
    p = models.ArenaPosition(agent_id=a.id, ticker="AAPL", market="US", qty=10, reserved_qty=4,
                             avg_price=Decimal("300.0000"), avg_fx_rate=Decimal("1300"), cost_basis_krw=3_900_000,
                             currency="USD", stop_loss_price=Decimal("270.0000"), opened_at=before)
    o_sell = models.ArenaOrder(agent_id=a.id, idempotency_key="sp1", request_hash="h", ticker="AAPL", market="US",
                               side="SELL", order_type="LIMIT", status="PENDING", req_qty=4, limit_price=Decimal("350"),
                               reserved_amount=Decimal(4), currency="USD", created_at=before)
    o_buy = models.ArenaOrder(agent_id=a.id, idempotency_key="sp2", request_hash="h", ticker="AAPL", market="US",
                              side="BUY", order_type="LIMIT", status="PENDING", req_qty=1, limit_price=Decimal("250"),
                              reserved_amount=Decimal("250.1250"), currency="USD", created_at=before)
    w = models.ArenaWallet.query.get(a.id)
    w.usd_cash, w.reserved_usd = Decimal("1000"), Decimal("250.1250")
    mir = models.ArenaMirrorPosition(ticker="AAPL", market="US", qty=7, avg_price=Decimal("300"), reconcile_status="ok",
                                     last_reconciled_at=before)
    models.db.session.add_all([p, o_sell, o_buy, mir])
    models.db.session.commit()
    _split("AAPL", 3.0)
    res = splits.apply_tickers(["AAPL"], force=True)
    assert res and res[0]["applied"] >= 4
    models.db.session.expire_all()
    p = models.ArenaPosition.query.filter_by(ticker="AAPL").one()
    assert p.qty == 30 and p.avg_price == Decimal("100.0000") and p.reserved_qty == 0
    assert p.stop_loss_price == Decimal("90.0000") and p.cost_basis_krw == 3_900_000
    assert {o.status for o in models.ArenaOrder.query.all()} == {"CANCELLED"}
    w = models.ArenaWallet.query.get(a.id)
    assert w.reserved_usd == 0
    m = models.ArenaMirrorPosition.query.one()
    assert m.qty == 21 and m.avg_price == Decimal("100.0000") and m.reconcile_status == "split_adjusted"
    assert models.AppliedStockSplit.query.filter_by(account_type="arena").count() == 1
    assert models.AppliedStockSplit.query.filter_by(account_type="arenamir", holding_id=m.id).count() == 1
    splits.apply_tickers(["AAPL"], force=True)                                       # 멱등
    models.db.session.expire_all()
    assert models.ArenaPosition.query.one().qty == 30 and models.ArenaMirrorPosition.query.one().qty == 21


def test_split_reverse_merge_cash_in_lieu_krw():
    a = mk_agent()
    sat = datetime.now(timezone.utc) - timedelta(days=1)
    before = (sat - timedelta(days=3)).replace(tzinfo=None)
    models.db.session.add(models.ArenaPosition(agent_id=a.id, ticker="035720.KS", market="KR", qty=10, reserved_qty=0,
                                               avg_price=Decimal("1000"), avg_fx_rate=Decimal(1), cost_basis_krw=10_000,
                                               currency="KRW", opened_at=before))
    models.db.session.commit()
    _split("035720.KS", 1 / 3)                                                       # 1:3 병합 → 3주 + 1/3 주 현금
    splits.apply_tickers(["035720.KS"], force=True)
    models.db.session.expire_all()
    p = models.ArenaPosition.query.one()
    assert p.qty == 3 and p.avg_price == Decimal("3000.0000")
    w = models.ArenaWallet.query.get(a.id)
    assert w.krw_cash == EX.INITIAL_KRW + 999                                       # 0.333.. × 3,000 원 내림
    assert p.cost_basis_krw == 10_000 - 1000


# ── M28: WS 슬롯 밖 종목의 status 교정 ─────────────────────────────────────────
def test_m28_tier0_toss_s1_is_ok():
    CLOCK["t"] = US_OPEN
    for worker_says in ({"tier": 0, "status": "stale", "confirmed_price": None}, {"tier": 0, "confirmed_price": None}):
        QUOTES["SOXX"] = worker_says
        _toss("SOXX", 250.5)
        q = arena_quotes.get_quote("SOXX")
        assert (q["price"], q["source"], q["status"], q["tier"]) == (Decimal("250.5"), "toss_s1", "ok", 0)
        assert arena_quotes.s3_fallback_needed(q) is False
    p = arena_api.quote_payload("SOXX")
    assert (p["status"], p["source"], p["tier"], p["s3_fallback"]) == ("ok", "toss_s1", 0, False) and p["price"] is not None


def test_m28_tier2_polled_is_ok_only_while_fresh():
    CLOCK["t"] = US_OPEN
    QUOTES["TSM"] = {"tier": 2, "status": "stale", "confirmed_price": None,
                     "polled": {"price": "200.10", "ts": US_OPEN - 5, "source": "kis_rest", "acml_vol": "1000"}}
    q = arena_quotes.get_quote("TSM")                                               # 토스 응답 없음 → REST 폴링
    assert (q["price"], q["source"], q["status"], q["tier"]) == (Decimal("200.10"), "kis_rest", "ok", 2)
    QUOTES["TSM"]["polled"]["ts"] = US_OPEN - arena_quotes.POLL_MAX_AGE_SEC - 1      # 폴링 값이 오래됨 → 가격 없음
    q = arena_quotes.get_quote("TSM")
    assert q["price"] is None and q["status"] == "stale" and q["tier"] == 2


def test_m28_no_price_stays_stale():
    CLOCK["t"] = US_OPEN
    QUOTES["SOXX"] = {"tier": 0, "status": "stale", "confirmed_price": None}
    q = arena_quotes.get_quote("SOXX")
    assert q["price"] is None and q["source"] is None and q["status"] == "stale"
    assert arena_api.quote_payload("SOXX")["status"] == "stale"
    old = US_OPEN - arena_quotes.S1_MAX_AGE_SEC - 1                                  # 체결 시각이 오래된 토스 값도 정상 시세가 아님
    TOSS["SOXX"] = {"price": 250.5, "timestamp": datetime.fromtimestamp(old, timezone.utc).isoformat()}
    q = arena_quotes.get_quote("SOXX")
    assert q["price"] is None and q["status"] == "stale"


def test_m28_tier1_real_stale_and_halts_untouched():
    base = {"confirmed_price": "70000", "stale_duration_sec": 75, "s3_fallback_required": True, "filter_version": "pr1-test"}
    _toss("005930.KS", 69000)
    QUOTES["005930.KS"] = dict(base, tier=1, status="stale", s3_reasons=["stale_60s"])
    q = arena_quotes.get_quote("005930.KS")
    assert (q["price"], q["source"], q["status"], q["tier"]) == (Decimal("69000"), "toss_s1", "stale", 1)
    assert arena_quotes.s3_fallback_needed(q) is True                                # 기존 S3 비상 손절 그대로
    for tier in (0, 1, 2):
        for st in ("halted", "t12_hold"):
            QUOTES["005930.KS"] = dict(base, tier=tier, status=st, s3_reasons=[])
            q = arena_quotes.get_quote("005930.KS")
            assert q["price"] == Decimal("69000") and q["status"] == st, (tier, st)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))


# ── PR 5.1 지정가 호가 잔량 · 거래량 검증 ─────────────────────────────────────────
def test_pr51_kr_limit_thin_ask_stays_pending():
    a = mk_agent()
    t1("005930.KS", 70000, ob={"ask1": "70000", "bid1": "69900", "ask1_qty": "5", "bid1_qty": "500"}, acml_vol="1000")
    st, b = place(a, "thin", qty=10)
    assert st == 202 and b["order"]["status"] == "PENDING"                         # ask1 ≤ 지정가지만 잔량 5 < 10
    assert EX._LIMIT_BASE_VOL.get(b["order"]["id"]) == 1000


def test_pr51_no_orderbook_needs_volume_after_accept():
    a = mk_agent()
    t1("005930.KS", 70000, deep=False, acml_vol="5000")                          # 호가 없음 · 1티어 확인가 = 지정가
    st, b = place(a, "vol", qty=10)
    oid = b["order"]["id"]
    assert st == 202 and b["order"]["status"] == "PENDING" and EX._LIMIT_BASE_VOL[oid] == 5000
    CLOCK["t"] += 5
    t1("005930.KS", 70000, deep=False, acml_vol="5009")                          # 증가 9 < 10
    EX.process_ticker("005930.KS")
    models.db.session.expire_all()
    assert models.ArenaOrder.query.get(oid).status == "PENDING"
    CLOCK["t"] += 5
    t1("005930.KS", 70000, deep=False, acml_vol="5010")                          # 증가 10 ≥ 10
    EX.process_ticker("005930.KS")
    models.db.session.expire_all()
    o = models.ArenaOrder.query.get(oid)
    assert o.status == "FILLED" and pos(a).qty == 10 and oid not in EX._LIMIT_BASE_VOL


def test_pr51_restart_snapshot_then_delta():
    a = mk_agent()
    t1("005930.KS", 70000, deep=False)                                           # 거래량 없음 → 기준 미기록
    st, b = place(a, "rs", qty=10)
    oid = b["order"]["id"]
    assert st == 202 and oid not in EX._LIMIT_BASE_VOL
    CLOCK["t"] += 5
    t1("005930.KS", 69900, deep=False, acml_vol="100000")                        # 첫 평가 = 기준만 저장 (가격 교차여도 대기)
    EX.process_ticker("005930.KS")
    models.db.session.expire_all()
    assert models.ArenaOrder.query.get(oid).status == "PENDING" and EX._LIMIT_BASE_VOL[oid] == 100000
    CLOCK["t"] += 5
    t1("005930.KS", 69900, deep=False, acml_vol="100050")
    EX.process_ticker("005930.KS")
    models.db.session.expire_all()
    assert models.ArenaOrder.query.get(oid).status == "FILLED"


def test_pr51_deep_ask_fills_immediately_and_cancel_clears_state():
    a = mk_agent()
    t1("005930.KS", 70000, ob={"ask1": "69900", "bid1": "69800", "ask1_qty": "10", "bid1_qty": "10"})
    st, b = place(a, "deep", qty=10)
    assert st == 201 and b["order"]["status"] == "FILLED" and pos(a).avg_price == Decimal("69900.0000")
    CLOCK["t"] += 200
    t1("005930.KS", 69000, deep=False, acml_vol="777")
    st, b = place(a, "c1", qty=1, limit_price="68000")
    oid = b["order"]["id"]
    assert EX._LIMIT_BASE_VOL[oid] == 777
    EX.cancel_order(a, oid)
    assert oid not in EX._LIMIT_BASE_VOL


def test_pr51_us_strict_penetration_without_volume():
    a = mk_agent()
    CLOCK["t"] = US_OPEN
    BARS["AAPL"] = (100, 2_000_000)
    t1("AAPL", "100.00")
    st, b = place(a, "us-eq", ticker="AAPL", qty=1, limit_price="100.00")
    oid = b["order"]["id"]
    assert st == 202 and b["order"]["status"] == "PENDING"                         # 같은 가격은 즉시 체결 안 함
    CLOCK["t"] += 5
    t1("AAPL", "100.00")
    EX.process_ticker("AAPL")
    models.db.session.expire_all()
    assert models.ArenaOrder.query.get(oid).status == "PENDING"
    CLOCK["t"] += 5
    t1("AAPL", "99.98")
    EX.process_ticker("AAPL")
    models.db.session.expire_all()
    assert models.ArenaOrder.query.get(oid).status == "FILLED"


def test_pr51_quote_passes_top_level_acml_vol():
    QUOTES["005930.KS"] = {"tier": 1, "status": "ok", "confirmed_price": "70000", "acml_vol": "123456"}
    q = arena_quotes.get_quote("005930.KS", allow_s1=False)
    assert q["acml_vol"] == 123456 and isinstance(q["acml_vol"], int)
    QUOTES["005930.KS"] = {"tier": 1, "status": "ok", "confirmed_price": "70000", "acml_vol": None}
    assert arena_quotes.get_quote("005930.KS", allow_s1=False)["acml_vol"] is None
    spec = app.test_client().get("/api/arena/v1/spec").get_json()
    assert "1호가 잔량" in spec["rules"]["limit_fill"]


# ── M5: 미국 A등급 장외(프리 · 애프터) 지정가 — 연속 3회 · 30초 엄격 관통 ─────────────────────
US_PRE = datetime(2026, 12, 15, 7, 0, tzinfo=ET).timestamp()           # 화 07:00 ET 프리마켓


def _s2q(px, vol=None):
    """2티어(토스 S1) 시세 — worker_t1 · 호가 없음 → S2 경로."""
    return {"ticker": "AAPL", "price": Decimal(str(px)), "source": "toss_s1", "tier": 0, "status": None,
            "trade_ts": CLOCK["t"] - 1, "recv_ts": CLOCK["t"] - 0.5, "s3_required": False, "s3_reasons": [],
            "orderbook": None, "acml_vol": vol}


def _us_ext_order(a, key="m5", side="BUY", limit="100.00", grade=None, at=US_PRE):
    """at 시각에 AAPL 지정가 접수(1티어 101/99 로 즉시 체결 안 되게) → 등급을 원하면 바꿔 둔다. → order id."""
    CLOCK["t"] = at
    BARS["AAPL"] = (100, 2_000_000)                                                 # $2억 → A 등급
    if side == "SELL":
        models.db.session.add(models.ArenaPosition(agent_id=a.id, ticker="AAPL", market="US", currency="USD", qty=5,
                                                   reserved_qty=0, avg_price=Decimal("90"), cost_basis_krw=585000))
        models.db.session.commit()
    t1("AAPL", "101.00" if side == "BUY" else "99.00")
    st, b = place(a, key, ticker="AAPL", side=side, qty=1, limit_price=limit)
    assert st == 202 and b["order"]["status"] == "PENDING", b
    assert b["order"]["session"] == EX.session_of("US", at)
    if grade:
        row = models.ArenaLiquidityCache.query.get("AAPL")
        row.grade = grade
        models.db.session.commit()
    return b["order"]["id"]


def _run(pxs, step=15, start=None, vol=None):
    """step 초 간격으로 S2 판정. 처음 시각 = start(기본 현재 시각)."""
    if start is not None:
        CLOCK["t"] = start
    for i, px in enumerate(pxs):
        if i:
            CLOCK["t"] += step
        EX.process_ticker("AAPL", now=CLOCK["t"], q=_s2q(px, vol))


def _status(oid):
    models.db.session.expire_all()
    return models.ArenaOrder.query.get(oid)


def test_m5_constants_and_session():
    assert EX.S2_US_EXT_A_HITS == 3 and EX.S2_US_EXT_A_MIN_SEC == 30
    assert EX.S2_HITS == 2 and EX.S2_VOL_MULT == 5                                 # 기존 S2 상수 불변
    assert EX.session_of("US", US_PRE) == "extended" and EX.session_of("US", US_OPEN) == "regular"


def test_m5_us_ext_a_buy_fills_after_3_strict_hits_30s():
    a = mk_agent()
    oid = _us_ext_order(a)
    assert models.ArenaLiquidityCache.query.get("AAPL").grade == "A"
    _run(["99.90", "99.95"])                                                        # 2회 · 15초 → 아직
    assert _status(oid).status == "PENDING"
    assert EX._S2[oid]["strict_hits"] == 2 and EX._S2[oid]["first_strict_ts"] == CLOCK["t"] - 15
    _run(["99.80"], start=CLOCK["t"] + 15)                                          # 3회 · 30초
    o = _status(oid)
    assert o.status == "FILLED" and o.fill_price == Decimal("100.00") and o.quote_source == "toss_s1"   # 지정가 그대로
    assert oid not in EX._S2


def test_m5_us_ext_a_sell_fills_strict_above():
    a = mk_agent()
    oid = _us_ext_order(a, key="m5s", side="SELL", limit="100.00")
    _run(["100.10", "100.20", "100.05"])
    o = _status(oid)
    assert o.status == "FILLED" and o.fill_price == Decimal("100.00")                  # 지정가 그대로


def test_m5_count_or_time_short_stays_pending():
    a = mk_agent()
    oid = _us_ext_order(a)
    _run(["99.90", "99.90"], step=20)                                               # 2회 · 20초
    assert _status(oid).status == "PENDING"
    EX._S2.clear()
    _run(["99.90", "99.90", "99.90", "99.90"], step=5, start=CLOCK["t"] + 60)       # 4회지만 15초
    assert _status(oid).status == "PENDING"
    _run(["99.90"], step=1, start=CLOCK["t"])                                       # 같은 시각 재호출은 회차 아님
    assert _status(oid).status == "PENDING" and EX._S2[oid]["strict_hits"] == 4
    _run(["99.90"], start=CLOCK["t"] + 15)                                          # 5회 · 30초 → 체결
    assert _status(oid).status == "FILLED"


def test_m5_equal_price_never_strict_and_break_resets():
    a = mk_agent()
    oid = _us_ext_order(a)
    _run(["100.00"] * 6)                                                            # 같은 가격 6회 · 75초
    assert _status(oid).status == "PENDING" and EX._S2[oid]["strict_hits"] == 0
    assert EX._S2[oid]["hits"] == 6                                                 # 기존 S2 관통 카운트는 그대로
    _run(["99.90", "99.90"], start=CLOCK["t"] + 15)
    assert EX._S2[oid]["strict_hits"] == 2
    _run(["100.00"], start=CLOCK["t"] + 15)                                         # 같은 가격 → 초기화
    assert EX._S2[oid]["strict_hits"] == 0 and EX._S2[oid]["first_strict_ts"] is None
    _run(["99.90", "99.90"], start=CLOCK["t"] + 15)                                 # 다시 2회 · 15초
    assert _status(oid).status == "PENDING"
    _run(["100.50"], start=CLOCK["t"] + 15)                                         # 미관통 → 상태 삭제
    assert oid not in EX._S2
    _run(["99.90", "99.90", "99.90"])                                               # 처음부터 3회 · 30초
    assert _status(oid).status == "FILLED"


def test_m5_cancel_clears_state():
    a = mk_agent()
    oid = _us_ext_order(a)
    _run(["99.90", "99.90"])
    assert oid in EX._S2
    EX.cancel_order(a, oid)
    assert oid not in EX._S2 and _status(oid).status == "CANCELLED"


@pytest.mark.parametrize("grade", ["B", "C"])
def test_m5_grade_b_c_never_fill_without_volume(grade):
    a = mk_agent()
    oid = _us_ext_order(a, key="m5" + grade, grade=grade)
    _run(["99.90"] * 6)                                                             # 6회 · 75초 엄격 관통
    assert _status(oid).status == "PENDING"
    assert "strict_hits" not in EX._S2[oid]


def test_m5_us_regular_never_fills_without_volume():
    a = mk_agent()
    oid = _us_ext_order(a, key="m5r", at=US_OPEN)
    assert _status(oid).session == "regular"
    _run(["99.90"] * 6)
    assert _status(oid).status == "PENDING" and "strict_hits" not in EX._S2[oid]


def test_m5_kr_never_fills_without_volume():
    a = mk_agent()
    QUOTES["005930.KS"] = {"tier": 2, "status": "ok", "confirmed_price": None, "s3_fallback_required": False}
    BARS["005930.KS"] = (70000, 2_000_000)                                          # 1,400억 → A
    _toss("005930.KS", 70500)
    st, b = place(a, "m5kr")
    oid = b["order"]["id"]
    assert b["order"]["status"] == "PENDING"
    assert models.ArenaLiquidityCache.query.get("005930.KS").grade == "A"
    for i in range(6):
        CLOCK["t"] += 15
        q = _s2q("69900")
        q["ticker"] = "005930.KS"
        EX.process_ticker("005930.KS", now=CLOCK["t"], q=q)
    assert _status(oid).status == "PENDING" and "strict_hits" not in EX._S2[oid]


def test_m5_existing_s2_volume_path_still_fills_us_ext():
    """기존 2회 관통 + 5배 거래량 경로는 미국 장외에서도 그대로 (3회 · 30초 전에 체결)."""
    a = mk_agent()
    oid = _us_ext_order(a, key="m5v", grade="B")
    _run(["99.90"], vol=1000)
    _run(["99.90"], start=CLOCK["t"] + 5, vol=1000)                                 # 2회지만 증가 0
    assert _status(oid).status == "PENDING"
    _run(["99.90"], start=CLOCK["t"] + 5, vol=1005)                                 # 증가 5 ≥ 1주 × 5
    o = _status(oid)
    assert o.status == "FILLED" and o.fill_price == Decimal("100.00")                  # 지정가 그대로


# ── M6: 지정가 ±30% Fat-Finger 차단 · 대기 지정가 = 지정가 체결 ─────────────────────────────
def test_m6_us_fat_finger_800_and_70_rejected_with_current_price():
    a = mk_agent()
    CLOCK["t"] = US_OPEN
    BARS["AAPL"] = (130, 2_000_000)
    t1("AAPL", "130.00")
    for i, lim in enumerate(("800.00", "70.00")):
        e = err(place, a, f"ff{i}", ticker="AAPL", qty=1, limit_price=lim)
        assert e.status == 400 and e.code == "limit_price_out_of_band"
        assert "현재가(130)" in e.msg and "허용: 91~169" in e.msg
        b = e.body()
        assert b["error"] == "limit_price_out_of_band" and b["current_price"] == "130.0000"
        assert b["allowed_min"] == "91.0000" and b["allowed_max"] == "169.0000"
    assert models.ArenaOrder.query.count() == 0 and wallet(a).reserved_usd == 0     # 접수 · 예약 없음


def test_m6_us_within_band_accepted():
    a = mk_agent()
    CLOCK["t"] = US_OPEN
    BARS["AAPL"] = (130, 2_000_000)
    t1("AAPL", "130.00")
    st, b = place(a, "in1", ticker="AAPL", qty=1, limit_price="120.00")             # -7.7% → 대기
    assert st == 202 and b["order"]["status"] == "PENDING"
    CLOCK["t"] += 200                                                               # 같은 종목 매수 쿨다운 지나서
    t1("AAPL", "130.00")
    st, b = place(a, "in2", ticker="AAPL", qty=1, limit_price="140.00")             # +7.7% → 접수(즉시 체결 가능)
    assert st in (200, 201, 202) and b["order"]["status"] in ("PENDING", "FILLED")
    if b["order"]["status"] == "FILLED":
        assert Decimal(b["order"]["fill_price"]) <= Decimal("140")


def test_m6_band_edges_kr_and_no_quote_skips():
    EX.check_limit_band(Decimal("91000"), Decimal("70000"))                         # +30% 정확히 → 허용
    EX.check_limit_band(Decimal("49000"), Decimal("70000"))                         # -30% 정확히 → 허용
    assert err(EX.check_limit_band, Decimal("91100"), Decimal("70000")).code == "limit_price_out_of_band"
    assert err(EX.check_limit_band, Decimal("48900"), Decimal("70000")).code == "limit_price_out_of_band"
    EX.check_limit_band(Decimal("999999"), None)                                    # 시세 없음 → 검사 안 함
    EX.check_limit_band(Decimal("999999"), Decimal("0"))
    a = mk_agent()
    CLOCK["t"] = KR_SUNDAY                                                          # 장 닫힘 → 실시간 시세 없음
    t1("005930.KS", 70000)
    # M14: 휴장이어도 마지막 확인가(ensure_last_price = 70000)로 ±30% 검사
    assert err(place, a, "sun", limit_price="40000").code == "limit_price_out_of_band"
    st, b = place(a, "sun2", limit_price="60000")
    assert st == 202 and b["order"]["status"] == "PENDING"


def test_m6_kr_price_limit_checked_before_band():
    a = mk_agent()
    t1("005930.KS", 70000)
    NXT["005930.KS"] = _nxt(upper_limit_price="80000", lower_limit_price="60000")
    assert err(place, a, "pl", limit_price="85000").code == "outside_price_limit"   # 상한가가 더 좁음 → 먼저
    assert err(place, a, "pl2", limit_price="95000").code == "outside_price_limit"
    st, _ = place(a, "pl3", limit_price="69000")
    assert st == 202


def test_m6_open_api_error_body_has_current_price():
    a = mk_agent()
    CLOCK["t"] = US_OPEN
    BARS["AAPL"] = (130, 2_000_000)
    t1("AAPL", "130.00")
    try:
        place(a, "api", ticker="AAPL", qty=1, limit_price="800.00")
    except EX.ArenaError as e:
        body = e.body()
    assert body["error"] == "limit_price_out_of_band" and body["current_price"] == "130.0000"
    assert "현재가(130)" in body["message"]


def test_pending_sell_volume_path_fills_at_limit():
    a = mk_agent()
    oid = _us_ext_order(a, key="m6s", side="SELL", limit="100.00", grade="B")
    _run(["100.40"], vol=1000)
    _run(["100.30"], start=CLOCK["t"] + 5, vol=1005)                                # 2회 + 거래량 5
    o = _status(oid)
    assert o.status == "FILLED" and o.fill_price == Decimal("100.00")


@pytest.mark.parametrize("side,first,later", [("BUY", 71000, 69500), ("SELL", 69000, 70500)])
def test_pending_kr_limit_fills_at_limit_not_at_the_better_quote(side, first, later):
    """대기하던 주문은 1호가가 더 유리해져도 지정가로, 접수 때 바로 맞는 주문은 1호가로 체결."""
    a = mk_agent()
    if side == "SELL":
        models.db.session.add(models.ArenaPosition(agent_id=a.id, ticker="005930.KS", market="KR", currency="KRW", qty=20, reserved_qty=0,
                                                   avg_price=Decimal("60000"), cost_basis_krw=1_200_000))
        models.db.session.commit()
    t1("005930.KS", first, deep=True)
    oid = place(a, "k", side=side, qty=10, limit_price="70000")[1]["order"]["id"]
    assert _status(oid).status == "PENDING"
    CLOCK["t"] += 200
    t1("005930.KS", later, deep=True)
    EX.process_ticker("005930.KS")
    o = _status(oid)
    assert o.status == "FILLED" and o.fill_price == Decimal("70000")
    assert arena_quotes._LAST["005930.KS"][0] == Decimal(later)
    st, b = place(a, "now", side=side, qty=10, limit_price="70000")
    assert st == 201 and Decimal(b["order"]["fill_price"]) == Decimal(later)


def _us_crossed(a, side, limit, at_px):
    """미국 실시간이 꺼진 때(토스 확인가만): 시장가를 넘긴 지정가도 대기로 들어간다. → order id"""
    CLOCK["t"] = US_OPEN
    BARS["AAPL"] = (100, 2_000_000)
    if side == "SELL":
        models.db.session.add(models.ArenaPosition(agent_id=a.id, ticker="AAPL", market="US", currency="USD", qty=5,
                                                   reserved_qty=0, avg_price=Decimal("90"), cost_basis_krw=585000))
        models.db.session.commit()
    QUOTES["AAPL"] = {"tier": 0, "status": "stale", "confirmed_price": None, "s3_fallback_required": False}
    _toss("AAPL", at_px)
    st, b = place(a, "x", ticker="AAPL", side=side, qty=1, limit_price=limit)
    assert st == 202 and b["order"]["status"] == "PENDING"
    return b["order"]["id"]


@pytest.mark.parametrize("side,limit,at_px,now_px,want", [
    ("BUY", "101", 100, "100.40", "100.40"),       # 접수 뒤 불리해진 만큼은 그대로 냄
    ("BUY", "101", 100, "99.00", "100"),           # 늦은 덕에 접수 때보다 싸게 사지 않음
    ("BUY", "100", 100, "99.00", "100"),           # 시장가와 같은 지정가 = 지정가
    ("BUY", "99", 100, "98.00", "99"),             # 기다리던 주문 = 지정가
    ("SELL", "99", 100, "99.60", "99.60"),
    ("SELL", "99", 100, "101.00", "100"),
    ("SELL", "101", 100, "102.00", "101"),
])
def test_order_already_through_the_market_fills_at_the_market_without_a_free_gain(side, limit, at_px, now_px, want):
    a = mk_agent()
    oid = _us_crossed(a, side, limit, at_px)
    _run([now_px], start=CLOCK["t"] + 200, vol=1000)
    _run([now_px], start=CLOCK["t"] + 5, vol=1005)
    o = _status(oid)
    assert o.status == "FILLED" and o.fill_price == Decimal(want)
    assert o.confirmed_price == Decimal(now_px)                                     # 체결 뒤에는 체결 근거 그대로


@pytest.mark.parametrize("ask,later,want", [("70000", 70300, "70300"), ("70000", 69900, "70000"), ("70600", 69900, "70500")])
def test_kr_thin_book_judges_by_the_first_ask(ask, later, want):
    """1호가 잔량이 모자라 대기한 국내 매수: 시장가는 현재가가 아니라 매도 1호가. 1호가가 지정가보다 비쌌으면 기다리던 주문."""
    a = mk_agent()
    t1("005930.KS", 69900, ob={"ask1": ask, "bid1": "69900", "ask1_qty": "1", "bid1_qty": "500"})
    oid = place(a, "k", qty=10, limit_price="70500")[1]["order"]["id"]
    assert _status(oid).status == "PENDING"
    CLOCK["t"] += 10
    t1("005930.KS", later)
    EX.process_ticker("005930.KS")
    assert _status(oid).fill_price == Decimal(want)


def test_order_placed_while_closed_fills_at_limit():
    a = mk_agent()
    CLOCK["t"] = KR_SUNDAY
    t1("005930.KS", 70000)
    st, b = place(a, "c", qty=10, limit_price="70500")
    assert st == 202 and _status(b["order"]["id"]).confirmed_price is None
    assert EX.pending_fill_price(_status(b["order"]["id"]), {"price": Decimal("69000")}) == Decimal("70500")


def test_pending_limit_far_from_the_market_keeps_the_market_price_for_valuation():
    """대기 지정가는 시장가와 멀어도 지정가로 체결되지만, 모든 계좌가 같이 쓰는 평가용 마지막 가격은 시장가 (새 주문은 ±30% 밖이면 거절)."""
    a = mk_agent()
    oid = _us_ext_order(a, key="m6h")
    o = models.ArenaOrder.query.get(oid)
    w = models.ArenaWallet.query.get(a.id)
    w.usd_cash = Decimal("1000")
    o.limit_price = Decimal("800.00")                                               # 밴드 도입 전 접수된 주문 흉내
    models.db.session.commit()
    _run(["129.00", "129.10", "129.20"])                                            # 장외 A등급 3회 · 30초
    o = _status(oid)
    assert o.status == "FILLED" and o.fill_price == Decimal("800.00")
    assert arena_quotes._LAST["AAPL"][0] == Decimal("129.20")


# ── M8: 재시작 직후 보유 포지션 최종가 자동 복구 ─────────────────────────────
KR_AFTER = datetime(2026, 12, 15, 16, 30, tzinfo=KST).timestamp()      # 화 16:30 KST 장 마감 뒤


def _m8_counters():
    calls = {"toss": 0, "worker": 0}
    toss_fn = arena_quotes.D["toss_prices"]
    wq = WORKER.quote

    def toss(ts):
        calls["toss"] += 1
        return toss_fn(ts)

    def quote(ticker, need_orderbook=False):
        calls["worker"] += 1
        return wq(ticker, need_orderbook=need_orderbook)
    arena_quotes.D["toss_prices"] = toss
    WORKER.quote = quote
    return calls


def _m8_pos(t="009150.KS", avg="990000"):
    return models.ArenaPosition(agent_id=1, ticker=t, market="KR", currency="KRW", qty=1, reserved_qty=0,
                                avg_price=Decimal(avg), cost_basis_krw=990149)


def test_m8_restart_recovers_close_once_then_cached():
    CLOCK["t"] = KR_AFTER
    TOSS["009150.KS"] = {"price": 994000,                                          # 장 마감 15:30 체결 → 1시간 지난 시각
                         "timestamp": datetime(2026, 12, 15, 15, 30, tzinfo=KST).astimezone(timezone.utc).isoformat()}
    calls = _m8_counters()
    try:
        assert arena_quotes.last_price("009150.KS") is None                       # 재시작 직후 캐시 비어 있음
        p = _m8_pos()
        assert EX.position_price(p) == Decimal("994000")
        assert arena_quotes._LAST["009150.KS"][0] == Decimal("994000")
        assert arena_quotes._LAST["009150.KS"][2] == "toss_last"                    # S1 확인가 아님 → 평가 전용 최종가
        n = dict(calls)
        assert n["worker"] == 1 and n["toss"] >= 1
        assert EX.position_price(p) == Decimal("994000")                           # 두 번째는 캐시
        assert calls == n
        assert "009150.KS" not in arena_quotes._MISS
    finally:
        _wire()
        WORKER.__dict__.pop("quote", None)                                          # 클래스 메서드로 복원


def test_m8_fresh_quote_uses_confirmed_price():
    CLOCK["t"] = KR_OPEN
    _toss("009150.KS", 994000)
    p = _m8_pos()
    assert EX.position_price(p) == Decimal("994000")
    assert arena_quotes._LAST["009150.KS"][2] == "toss_s1"


def test_m8_no_quote_falls_back_to_avg_with_60s_cooldown():
    CLOCK["t"] = KR_AFTER
    calls = _m8_counters()
    try:
        p = _m8_pos()
        assert EX.position_price(p) == Decimal("990000")                           # 평단 폴백
        assert arena_quotes._MISS["009150.KS"] == KR_AFTER and "009150.KS" not in arena_quotes._LAST
        n = dict(calls)
        assert n["worker"] == 1
        CLOCK["t"] += 30
        assert EX.position_price(p) == Decimal("990000")
        assert EX.position_price(p) == Decimal("990000")
        assert calls == n                                                           # 쿨다운 안 재조회 없음
        CLOCK["t"] = KR_AFTER + 61
        TOSS["009150.KS"] = {"price": 994000, "timestamp": datetime.fromtimestamp(CLOCK["t"] - 1, timezone.utc).isoformat()}
        assert EX.position_price(p) == Decimal("994000")                           # 쿨다운 지나면 다시 1회
        assert calls["worker"] == n["worker"] + 1 and "009150.KS" not in arena_quotes._MISS
    finally:
        _wire()
        WORKER.__dict__.pop("quote", None)                                          # 클래스 메서드로 복원


def test_m8_price_map_and_cache_skip_network_and_mock_without_ensure():
    calls = _m8_counters()
    try:
        p = _m8_pos()
        assert EX.position_price(p, {"009150.KS": "995000"}) == Decimal("995000")
        arena_quotes.remember("009150.KS", "993000")
        assert EX.position_price(p) == Decimal("993000")
        assert calls == {"toss": 0, "worker": 0}
    finally:
        _wire()
        WORKER.__dict__.pop("quote", None)                                          # 클래스 메서드로 복원

    class NoEnsure:                                                                 # 예전 mock quotes (ensure 없음)
        @staticmethod
        def last_price(t):
            return None
    old = EX.D["quotes"]
    EX.D["quotes"] = NoEnsure()
    try:
        assert EX.position_price(_m8_pos(t="000660.KS", avg="120000")) == Decimal("120000")
    finally:
        EX.D["quotes"] = old


# ── M9: 2번 VM 워치리스트 60초 주기 재동기화 ─────────────────────────────
def _m9_count(result=lambda items: {"ok": True}):
    calls = []
    real = WORKER.watchlist

    def wl(items):
        calls.append(list(items))
        r = result(items)
        if isinstance(r, Exception):
            raise r
        if r is not None:
            real(items)
        return r
    WORKER.watchlist = wl
    return calls


def test_m9_periodic_resync_without_dirty():
    a = mk_agent()
    t1("005930.KS", 70000)
    place(a, "m9", stop_loss_price="66000")
    calls = _m9_count()
    try:
        T = CLOCK["t"]
        assert EX.sync_watchlist(now=T) == {"ok": True} and len(calls) == 1       # 주문으로 dirty → 전송
        assert EX._STATE["dirty"] is False and EX._STATE["watchlist_sync_ts"] == T
        for dt in (1, 30, 59.9):                                                   # 60초 안 · dirty 아님 → 중복 전송 없음
            assert EX.sync_watchlist(now=T + dt) is None
        assert len(calls) == 1
        WORKER.watch = None                                                        # 2번 VM 재시작으로 watch 비움
        assert EX.sync_watchlist(now=T + 60) == {"ok": True} and len(calls) == 2  # 60초 경과 → 자동 재전송
        assert WORKER.watch[0]["ticker"] == "005930.KS" and EX._STATE["watchlist_sync_ts"] == T + 60
        assert EX.sync_watchlist(now=T + 61) is None and len(calls) == 2
        EX._STATE["dirty"] = True                                                  # 변경은 주기와 무관하게 즉시
        assert EX.sync_watchlist(now=T + 62) is not None and len(calls) == 3
        assert EX.sync_watchlist(force=True, now=T + 63) is not None and len(calls) == 4
    finally:
        WORKER.__dict__.pop("watchlist", None)


def test_m9_failure_keeps_dirty_and_retries_next_tick():
    a = mk_agent()
    t1("005930.KS", 70000)
    place(a, "m9f", stop_loss_price="66000")
    state = {"fail": True}
    calls = _m9_count(lambda items: None if state["fail"] else {"ok": True})
    try:
        T = CLOCK["t"]
        assert EX.sync_watchlist(now=T) is None and len(calls) == 1
        assert EX._STATE["dirty"] is True and EX._STATE["watchlist_sync_ts"] == 0.0  # 실패 → dirty 유지 · 시각 미갱신
        assert EX.sync_watchlist(now=T + 10) is None and len(calls) == 2           # 다음 틱 재시도
        state["fail"] = False
        assert EX.sync_watchlist(now=T + 20) == {"ok": True} and len(calls) == 3
        assert EX._STATE["dirty"] is False and EX._STATE["watchlist_sync_ts"] == T + 20
        WORKER.__dict__.pop("watchlist", None)
        calls2 = _m9_count(lambda items: RuntimeError("boom"))                     # 예외도 실패로 처리
        EX._STATE["dirty"] = True
        assert EX.sync_watchlist(now=T + 30) is None and len(calls2) == 1 and EX._STATE["dirty"] is True
    finally:
        WORKER.__dict__.pop("watchlist", None)


def test_m9_scheduler_tick_passes_now():
    seen = []
    real = EX.sync_watchlist
    EX.sync_watchlist = lambda force=False, now=None: seen.append(now)
    try:
        T = datetime(2026, 12, 15, 7, 0, tzinfo=KST).timestamp()                   # 07:00 KST (일일 작업 전)
        EX.scheduler_tick(now=T)
        assert seen == [T]
    finally:
        EX.sync_watchlist = real


# ── M14: 장전 · 장외 지정가 ±30% 밴드 기준가 보강 ─────────────────────────
class _M14Quotes:
    """arena_quotes 위임 + get_quote 는 가격 없음(장전 · 장외) · ensure_last_price 는 지정값."""
    def __init__(self, real, last, has_ensure=True):
        self._real, self._last, self.calls = real, last, []
        if has_ensure:
            self.ensure_last_price = self._ensure

    def __getattr__(self, name):
        if name == "ensure_last_price":                                             # has_ensure=False → 예전 mock 처럼 없음
            raise AttributeError(name)
        return getattr(self._real, name)

    def get_quote(self, ticker, **kw):
        q = dict(self._real.get_quote(ticker, **kw) or {})
        q["price"] = None
        return q

    def _ensure(self, ticker, now=None):
        self.calls.append(ticker)
        return self._last


def _m14_setup():
    t1("005930.KS", 180000)
    NXT["005930.KS"] = _nxt(upper_limit_price="234000", lower_limit_price="50000")  # 상·하한가가 밴드보다 넓게


def _m14_with(quotes, fn):
    old = EX.D["quotes"]
    EX.D["quotes"] = quotes
    try:
        return fn()
    finally:
        EX.D["quotes"] = old


def test_m14_limit_band_uses_ensure_last_price_when_no_live_price():
    _m14_setup()
    fake = _M14Quotes(EX.D["quotes"], Decimal("180000"))

    def run():
        a = mk_agent()
        e = err(place, a, "m14a", limit_price="71000")                              # 예시 숫자 그대로 복사한 주문
        assert e.code == "limit_price_out_of_band"
        st, b = place(a, "m14b", limit_price="175000")
        assert st == 202 and b["order"]["status"] in ("PENDING", "FILLED")
    _m14_with(fake, run)
    assert fake.calls and fake.calls[0] == "005930.KS"


def test_m14_no_ensure_or_none_keeps_old_behavior():
    _m14_setup()
    for i, fake in enumerate((_M14Quotes(EX.D["quotes"], None, has_ensure=False),   # 예전 mock (ensure 없음)
                              _M14Quotes(EX.D["quotes"], None))):                   # ensure 가 None
        def run():
            a = mk_agent(slug=f"ag-m14n{i}", nick=f"엠십사{i}")
            st, b = place(a, f"m14n{i}", limit_price="71000")                       # 기준가 없음 → 검사 생략
            assert st == 202 and b["order"]["status"] == "PENDING"
        _m14_with(fake, run)


def test_m14_live_price_skips_ensure():
    _m14_setup()
    fake = _M14Quotes(EX.D["quotes"], Decimal("180000"))
    real_gq = fake.get_quote
    fake.get_quote = lambda t, **kw: dict(real_gq(t, **kw), price=Decimal("180000"))  # 실시간 시세 있음

    def run():
        a = mk_agent(slug="ag-m14l", nick="엠십사엘")
        st, _ = place(a, "m14l", limit_price="175000")
        assert st == 202
    _m14_with(fake, run)
    assert fake.calls == []                                                         # 실시간 가격 있으면 추가 조회 없음


# ── M15: 관심종목 PUT /watchlist · 공개 상세 watchlist ────────────────────
def _m15_keyed(slug="ag-wl", nick="관심봇"):
    a = mk_agent(slug=slug, nick=nick)
    key = arena_api.new_key(a.id)
    a.api_key_hash = arena_api.key_hash(key)
    models.db.session.commit()
    return a, key


def test_m15_put_watchlist_normalize_dedupe_limit_and_public_detail():
    c = app.test_client()
    a, key = _m15_keyed()
    H = {"X-Agent-Key": key}
    assert c.put("/api/arena/v1/watchlist", json={"tickers": ["NVDA"]}).status_code == 401      # 인증 없음
    r = c.put("/api/arena/v1/watchlist", json={"tickers": [" nvda ", "005930.ks", "NVDA", "a m d", "", "AAPL"]}, headers=H)
    assert r.status_code == 200 and r.headers["Cache-Control"] == "no-store"
    assert r.get_json() == {"ok": True, "watchlist": ["NVDA", "005930.KS", "AMD", "AAPL"]}
    models.db.session.expire_all()
    assert json.loads(models.ArenaAgent.query.get(a.id).watchlist_json) == ["NVDA", "005930.KS", "AMD", "AAPL"]
    # 최대 10개 (중복 제거 뒤 기준) · 30자 초과 · 형식 오류 · 배열 아님 → 400, 저장값 그대로
    many = [f"T{i}" for i in range(11)]
    assert c.put("/api/arena/v1/watchlist", json={"tickers": many}, headers=H).get_json()["error"] == "too_many_tickers"
    assert c.put("/api/arena/v1/watchlist", json={"tickers": many[:10] + ["T0", "t1"]}, headers=H).status_code == 200
    assert c.put("/api/arena/v1/watchlist", json={"tickers": ["X" * 31]}, headers=H).get_json()["error"] == "bad_ticker"
    assert c.put("/api/arena/v1/watchlist", json={"tickers": ["$$$"]}, headers=H).get_json()["error"] == "bad_ticker"
    assert c.put("/api/arena/v1/watchlist", json={"tickers": "NVDA"}, headers=H).get_json()["error"] == "bad_tickers"
    models.db.session.expire_all()
    assert len(json.loads(models.ArenaAgent.query.get(a.id).watchlist_json)) == 10
    # 공개 상세: 캐시된 가격 우선 · 없으면 ensure_last_price · 둘 다 없으면 null
    assert c.put("/api/arena/v1/watchlist", json={"tickers": ["005930.KS", "AAPL", "MSFT"]}, headers=H).status_code == 200
    arena_quotes.remember("005930.KS", Decimal("70100"))
    t1("AAPL", "190.5")
    arena_quotes._MISS.clear()
    d = c.get("/api/arena/v1/public/agents/ag-wl").get_json()
    wl = d["watchlist"]
    assert [w["ticker"] for w in wl] == ["005930.KS", "AAPL", "MSFT"]
    assert wl[0] == {"ticker": "005930.KS", "name": "삼성전자", "market": "KR", "price": "70100.0000", "currency": "KRW"}
    assert wl[1]["market"] == "US" and wl[1]["currency"] == "USD" and wl[1]["name"] == "Apple Inc."
    assert wl[1]["price"] is not None and Decimal(wl[1]["price"]) == Decimal("190.5")
    assert wl[2]["price"] is None and wl[2]["name"] == ""
    # 빈 배열 = 비우기
    assert c.put("/api/arena/v1/watchlist", json={"tickers": []}, headers=H).get_json() == {"ok": True, "watchlist": []}
    assert c.get("/api/arena/v1/public/agents/ag-wl").get_json()["watchlist"] == []


def test_m15_watchlist_price_fetch_budget_and_bearer_auth():
    from types import SimpleNamespace
    c = app.test_client()
    a, _key = _m15_keyed(slug="ag-wl2", nick="관심봇2")
    a.owner_user_id = 7
    a.watchlist_json = json.dumps(["AAPL", "MSFT", "AMD", "NVDA", "TSLA"])
    models.db.session.commit()

    class Q:                                                                         # 캐시 없음 → ensure 는 3개까지만
        calls = []
        @staticmethod
        def last_price(t):
            return None
        @staticmethod
        def ensure_last_price(t, now=None):
            Q.calls.append(t)
            return Decimal("10")
    old = arena_api.D["quotes"]
    arena_api.D["quotes"] = Q
    try:
        wl = c.get("/api/arena/v1/public/agents/ag-wl2").get_json()["watchlist"]
    finally:
        arena_api.D["quotes"] = old
    assert Q.calls == ["AAPL", "MSFT", "AMD"] and [w["price"] for w in wl] == ["10.0000"] * 3 + [None, None]
    # OAuth Bearer (MCP 와 같은 토큰): arena.trade 필요 · 소유자 일치
    toks = {"good": SimpleNamespace(agent_id=a.id, user_id=7, scope="arena.read arena.trade"),
            "ro": SimpleNamespace(agent_id=a.id, user_id=7, scope="arena.read"),
            "other": SimpleNamespace(agent_id=a.id, user_id=9, scope="arena.read arena.trade")}
    arena_api.D["bearer_auth"] = lambda raw: toks.get(raw)
    try:
        put = lambda tok: c.put("/api/arena/v1/watchlist", json={"tickers": ["QQQ"]}, headers={"Authorization": "Bearer " + tok})
        assert put("bad").status_code == 401
        assert put("ro").get_json()["error"] == "insufficient_scope"
        assert put("other").status_code == 403
        r = put("good")
        assert r.status_code == 200 and r.get_json()["watchlist"] == ["QQQ"]
    finally:
        arena_api.D.pop("bearer_auth", None)


# ── M16: 수익률 차트 0% 출발점 — DAILY_OPEN 이 쌓여도 참가 시점 0% 유지 ────────────
def _m16_snap(a, dt, cum):
    models.db.session.add(models.ArenaEquitySnapshot(agent_id=a.id, snapshot_type="DAILY_OPEN", equity_krw=EX.INITIAL_KRW,
                                                     cum_return_pct=cum, created_at=dt))


def test_m16_series_keeps_zero_start_with_daily_open():
    c = app.test_client()
    a = mk_agent(slug="ag-m16", nick="출발점")
    a.approved_at = datetime(2026, 12, 17, 0, 0)
    _m16_snap(a, datetime(2026, 12, 18, 0, 0), 1.5)
    models.db.session.commit()
    w = models.ArenaWallet.query.get(a.id)
    now = datetime(2026, 12, 18, 3, 0, tzinfo=timezone.utc).timestamp()
    s = arena_api._stats(a, w, now)["series"]
    assert s[0] == {"t": EX._epoch(a.approved_at), "cum_return_pct": 0.0}
    assert s[1]["cum_return_pct"] == 1.5 and s[-1]["t"] == now and len(s) == 3
    # 공개 리더보드도 같은 series
    arena_api._LB.update({"ts": None, "body": None})
    rows = c.get("/api/arena/v1/public/leaderboard").get_json()
    rows = rows.get("agents", rows.get("rows", rows)) if isinstance(rows, dict) else rows
    row = next(r for r in rows if r.get("slug") == "ag-m16")
    assert row["series"][0] == {"t": EX._epoch(a.approved_at), "cum_return_pct": 0.0}
    # approved_at 없으면 created_at 기준
    a.approved_at = None
    a.created_at = datetime(2026, 12, 16, 0, 0)
    models.db.session.commit()
    assert arena_api._stats(a, w, now)["series"][0] == {"t": EX._epoch(a.created_at), "cum_return_pct": 0.0}


def test_m16_series_no_zero_start_when_90_opens_or_start_not_earlier():
    a = mk_agent(slug="ag-m16b", nick="출발점2")
    a.approved_at = datetime(2026, 1, 1, 0, 0)
    base = datetime(2026, 3, 1, 0, 0)
    for i in range(90):
        _m16_snap(a, base + timedelta(days=i), float(i))
    models.db.session.commit()
    w = models.ArenaWallet.query.get(a.id)
    now = datetime(2026, 12, 18, 3, 0, tzinfo=timezone.utc).timestamp()
    s = arena_api._stats(a, w, now)["series"]
    assert len(s) == 91 and s[0]["t"] == EX._epoch(base) and s[0]["cum_return_pct"] == 0.0
    # 승인 시각이 첫 점보다 늦으면 삽입 안 함
    b = mk_agent(slug="ag-m16c", nick="출발점3")
    b.approved_at = datetime(2026, 12, 18, 2, 0)
    _m16_snap(b, datetime(2026, 12, 18, 2, 0), 0.7)                                 # M19: 회차 시작 이전 스냅샷은 제외 → 같은 시각
    models.db.session.commit()
    s2 = arena_api._stats(b, models.ArenaWallet.query.get(b.id), now)["series"]
    assert len(s2) == 2 and s2[0]["cum_return_pct"] == 0.7


# ── M19 파산 → 관리자 수동 부활 (n회차) ─────────────────────────────────────
def _m19_broke(slug="ag-m19", nick="파산봇", eq_target=1_000_000):
    a = mk_agent(slug=slug, nick=nick)
    a.approved_at = datetime(2026, 12, 1, 0, 0)
    t1("005930.KS", 60000)
    models.db.session.add(models.ArenaPosition(agent_id=a.id, ticker="005930.KS", market="KR", qty=10, reserved_qty=0,
                                               avg_price=Decimal("70000"), cost_basis_krw=700000, currency="KRW"))
    models.db.session.add(models.ArenaOrder(agent_id=a.id, idempotency_key="m19-pend", request_hash="x" * 64,
                                            ticker="000660.KS", market="KR", side="BUY", order_type="LIMIT",
                                            status="PENDING", req_qty=1, limit_price=Decimal("1000"),
                                            reserved_amount=Decimal("1000"), currency="KRW"))
    _m16_snap(a, datetime(2026, 12, 2, 0, 0), -99.0)                                # 이전 회차 기록
    models.db.session.commit()
    w = models.ArenaWallet.query.get(a.id)
    pos_val = EX.equity_krw(a.id, w) - int(w.krw_cash)
    w.krw_cash = eq_target - pos_val
    w.reserved_krw = 1000
    models.db.session.commit()
    assert EX.equity_krw(a.id, models.ArenaWallet.query.get(a.id)) == eq_target
    return a


def test_m19_respawn_rejected_above_floor():
    a = _m19_broke(eq_target=1_000_001)
    e = err(EX.respawn_agent, a)
    assert e.status == 400 and e.code == "respawn_not_eligible"
    models.db.session.expire_all()
    a = models.ArenaAgent.query.get(a.id)
    assert int(a.attempt_no or 1) == 1 and models.ArenaPosition.query.filter_by(agent_id=a.id).count() == 1
    assert arena_api.round_info(a, 1_000_001)["can_respawn"] is False
    assert arena_api.round_info(a, 1_000_000)["can_respawn"] is True


def test_m19_admin_respawn_api_resets_round():
    c = app.test_client()
    a = _m19_broke()
    aid = a.id
    USER["u"] = FakeUser(1)
    assert c.post(f"/api/arena/v1/admin/agents/{aid}/respawn").status_code == 403    # 비관리자
    ADMIN["on"] = True
    ov = c.get("/api/arena/v1/admin/overview").get_json()
    row = next(r for r in ov["agents"] if r["id"] == aid)
    assert row["equity_krw"] == 1_000_000 and row["attempt_no"] == 1 and row["can_respawn"] is True
    lb = c.get("/api/arena/v1/public/leaderboard").get_json()                       # 캐시 채움
    assert next(r for r in lb["agents"] if r["slug"] == "ag-m19")["can_respawn"] is True
    CLOCK["t"] = datetime(2026, 12, 16, 10, 0, tzinfo=KST).timestamp()
    r = c.post(f"/api/arena/v1/admin/agents/{aid}/respawn")
    assert r.status_code == 200
    j = r.get_json()
    assert j["attempt_no"] == 2 and j["equity_krw"] == EX.INITIAL_KRW and j["previous_equity_krw"] == 1_000_000
    assert j["agent"]["attempt_no"] == 2 and j["agent"]["can_respawn"] is False
    models.db.session.expire_all()
    a = models.ArenaAgent.query.get(aid)
    w = models.ArenaWallet.query.get(aid)
    assert a.attempt_no == 2 and a.round_started_at is not None and a.kill_switch_on is False
    assert a.daily_start_equity_krw == EX.INITIAL_KRW
    assert w.krw_cash == EX.INITIAL_KRW and Decimal(str(w.usd_cash)) == 0 and w.reserved_krw == 0
    assert models.ArenaPosition.query.filter_by(agent_id=aid).count() == 0
    o = models.ArenaOrder.query.filter_by(agent_id=aid, idempotency_key="m19-pend").first()
    assert o.status == "CANCELLED" and o.reject_reason == "respawn"
    jr = models.ArenaJournal.query.filter_by(agent_id=aid, action="RESPAWN").all()
    assert len(jr) == 1 and jr[0].headline == "1회차 파산 → 2회차 부활" and "1,000,000원" in jr[0].reasoning
    # 새 회차: 이전 스냅샷 제외 · 0.00% 출발 · 리더보드 캐시 무효화
    st = arena_api._stats(a, w, CLOCK["t"])
    assert st["series"][0] == {"t": EX._epoch(a.round_started_at), "cum_return_pct": 0.0}
    assert st["cum_return_pct"] == 0.0 and st["mdd_pct"] == 0.0 and st["attempt_no"] == 2
    lb = c.get("/api/arena/v1/public/leaderboard").get_json()
    row = next(r for r in lb["agents"] if r["slug"] == "ag-m19")
    assert row["attempt_no"] == 2 and row["can_respawn"] is False and row["equity_krw"] == EX.INITIAL_KRW
    pub = c.get("/api/arena/v1/public/agents/ag-m19").get_json()
    assert pub["agent"]["attempt_no"] == 2 and pub["agent"]["can_respawn"] is False
    assert any(x["action"] == "RESPAWN" for x in pub["journals"])
    # 다시 부활 시도 → 1억이라 거절
    assert c.post(f"/api/arena/v1/admin/agents/{aid}/respawn").get_json()["error"] == "respawn_not_eligible"


def test_m20_turnover_cap_extended_and_context():
    a = mk_agent()
    BARS["000660.KS"] = (100000, 20000)                                             # 20억 → 정규 1% = 2,000만
    NXT["000660.KS"] = _nxt(upper_limit_price="150000", lower_limit_price="80000")
    t1("000660.KS", 100000)
    e = err(place, a, "m20a", ticker="000660.KS", qty=210, limit_price="100000")
    assert e.status == 400 and e.code == "order_too_large" and "총자산" not in str(e) and int(e.extra["max_notional_krw"]) == 20_000_000
    st, _ = place(a, "m20b", ticker="000660.KS", qty=200, limit_price="100000")    # 정확히 2,000만 → 통과
    assert st in (201, 202)
    assert "총자산 비율 상한 없음" in arena_api.SPEC["rules"]["order_cap"]


# ── M24: 계정당 신청 · 승인 상한 10개 (OAuth 연결 상한과 같음) ─────────────
def test_m24_application_cap_ten():
    from services import arena_oauth
    assert arena_api.MAX_APPS_PER_USER == 10 == arena_oauth.MAX_ACTIVE_PER_USER
    c = app.test_client()
    USER["u"] = FakeUser(24)

    def apply(i):
        return c.post("/api/arena/v1/applications", json={"nickname": f"cap봇{i}", "model_label": "my-llm",
                                                          "strategy_summary": "추세 추종 스윙"})
    for i in range(1, 4):
        assert apply(i).status_code == 201
    r = apply(4)                                                                       # 예전 상한(3) 초과도 통과
    assert r.status_code == 201 and r.get_json()["application"]["status"] == "pending"
    for i in range(5, 11):
        assert apply(i).status_code == 201
    r = apply(11)
    assert r.status_code == 400 and r.get_json()["error"] == "too_many"
    assert "10개까지" in r.get_json()["message"]
    A = models.ArenaAgent
    assert A.query.filter_by(owner_user_id=24).count() == 10
    a = A.query.filter_by(owner_user_id=24).first()                                   # 거절되면 자리가 빔
    a.status = "rejected"
    models.db.session.commit()
    assert apply(12).status_code == 201
    USER["u"] = None


# ── M26: 미국 주간거래(overnight) 장외 허용 · 국내 당일 상·하한가 갱신 ─────────────────────────────
US_OVERNIGHT = datetime(2026, 12, 15, 22, 0, tzinfo=ET).timestamp()     # 화 22:00 ET 주간거래(overnight)


def test_m26_us_overnight_is_extended():
    import market.market_hours as mh
    assert mh.us_session(datetime.fromtimestamp(US_OVERNIGHT, ET)) == "overnight"
    assert EX.session_of("US", US_OVERNIGHT) == "extended"
    assert EX.session_of("US", US_PRE) == "extended" and EX.session_of("US", US_OPEN) == "regular"


def test_m26_instrument_refreshes_yesterday_limits_after_8am():
    LC = models.ArenaLiquidityCache
    t = "005930.KS"
    yday_upd = datetime(2026, 12, 14, 15, 0, tzinfo=KST).astimezone(timezone.utc).replace(tzinfo=None)
    models.db.session.add(LC(ticker=t, market="KR", is_eligible=True, grade="A", avg_turnover_20d=10 ** 12,
                             nxt_source="kis:2026-12-14", is_nxt_listed=False, upper_limit_price=Decimal("90000"),
                             lower_limit_price=Decimal("48000"), limit_price_date="2026-12-14", updated_at=yday_upd))
    models.db.session.commit()
    calls = []
    orig = WORKER.nxt_check
    WORKER.nxt_check = lambda tk: calls.append(tk) or orig(tk)
    try:
        early = datetime(2026, 12, 15, 7, 30, tzinfo=KST).timestamp()           # 08:00 전 → 재조회 안 함
        assert EX.instrument(t, "KR", early)["limit_price_date"] == "2026-12-14" and calls == []
        NXT[t] = _nxt(upper_limit_price="92000", lower_limit_price="50000", limit_price_date="2026-12-15")
        out = EX.instrument(t, "KR", KR_OPEN)                                    # 10:00 KST → 오늘 값으로 갱신
        assert calls == [t] and out["limit_price_date"] == "2026-12-15" and out["limit_today"]
        assert out["upper_limit_price"] == Decimal("92000") and out["lower_limit_price"] == Decimal("50000")
        assert EX.instrument(t, "KR", KR_OPEN + 5)["limit_price_date"] == "2026-12-15" and calls == [t]
        # 2번 VM 이 계속 어제 값을 주면 10분 쿨다운 (무한 재시도 방지)
        row = LC.query.get(t)
        row.limit_price_date = "2026-12-14"
        models.db.session.commit()
        NXT[t] = _nxt(limit_price_date=None)
        cd = EX.LIMIT_REFRESH_COOLDOWN_SEC
        EX.instrument(t, "KR", KR_OPEN + 300)
        assert len(calls) == 1                                                   # 직전 갱신 10분 안 → 안 부름
        EX.instrument(t, "KR", KR_OPEN + cd)
        assert len(calls) == 2                                                   # 10분 지남 → 재조회(여전히 미확정)
        EX.instrument(t, "KR", KR_OPEN + cd + 300)
        assert len(calls) == 2                                                   # 실패 뒤 10분 쿨다운
        EX.instrument(t, "KR", KR_OPEN + 2 * cd)
        assert len(calls) == 3
    finally:
        WORKER.nxt_check = orig
        NXT.pop(t, None)


# ── 국내 매수 원화 부족분 달러 자동 환전 ─────────────────────────
def _cash(a, krw_cash, usd, reserved_usd="0"):
    w = wallet(a)
    w.krw_cash, w.usd_cash, w.reserved_usd = krw_cash, Decimal(usd), Decimal(reserved_usd)
    models.db.session.commit()


def _state(a):
    w = wallet(a)
    return (int(w.krw_cash), int(w.reserved_krw), w.usd_cash, w.reserved_usd, models.ArenaFxLog.query.count(), models.ArenaOrder.query.count())


def _fx_calls(monkeypatch):
    calls, real = [], EX.D["fx"].get_rate
    monkeypatch.setattr(EX.D["fx"], "get_rate", lambda now=None: calls.append(1) or real(now))
    return calls


def test_kr_buy_converts_only_the_shortfall_from_usd():
    a = mk_agent()
    _cash(a, 5000, "10000")
    t1("005930.KS", 50000)
    st, b = place(a, "k1", qty=20, limit_price="50000")
    assert st == 201 and b["order"]["status"] == "FILLED" and b["order"]["fx_rate"] is None      # 국내 주문 기록은 예전 그대로
    need = 1_000_000 + 150
    fx, = models.ArenaFxLog.query.filter_by(agent_id=a.id).all()
    usd = (Decimal(need - 5000) / (Decimal(1300) * (1 - EX.FX_SPREAD))).quantize(EX.Q4, EX.ROUND_CEILING)
    assert (fx.direction, fx.from_amount, fx.fx_rate, fx.spread_pct) == ("USD_TO_KRW", usd, Decimal(1300), Decimal("0.15"))
    assert need - 5000 <= fx.to_amount <= need - 5000 + 1
    w = wallet(a)
    assert w.usd_cash == Decimal(10000) - usd and 0 <= w.krw_cash <= 1 and w.reserved_krw == 0 and pos(a).qty == 20
    # 같은 키 재전송 → 다시 환전하지 않음
    assert place(a, "k1", qty=20, limit_price="50000")[0] == 200 and models.ArenaFxLog.query.count() == 1


def test_kr_buy_shortfall_covers_market_amount_and_pending():
    t1("005930.KS", 50000)
    for i, kw in enumerate(({"order_type": "MARKET", "qty": 20, "limit_price": None}, {"qty": None, "amount_krw": 1_000_000, "limit_price": "50000"},
                            {"qty": 20, "limit_price": "49000"})):
        a = mk_agent(f"ag-{i}", f"봇{i}")
        _cash(a, 5000, "10000")
        st, b = EX.place_order(a, {k: v for k, v in order(**kw).items() if v is not None}, idem_key="k1")
        w = wallet(a)
        assert models.ArenaFxLog.query.filter_by(agent_id=a.id, direction="USD_TO_KRW").count() == 1 and w.krw_cash >= w.reserved_krw
        assert (st, int(w.reserved_krw)) == ((202, 980_147) if i == 2 else (201, 0))


def test_kr_buy_shortfall_is_never_one_won_short():
    a = mk_agent()
    for rate in ("1300", "1387.1234", "1451.77", "999.9999"):
        for short in (1, 2, 7, 999, 123_457, 99_999_999):
            w = wallet(a)
            usd = (Decimal(short) / (Decimal(rate) * (1 - EX.FX_SPREAD))).quantize(EX.Q4, EX.ROUND_CEILING)
            assert short <= EX._convert(a.id, w, "USD_TO_KRW", usd, Decimal(rate), None, "t", CLOCK["t"]) <= short + 1
            models.db.session.rollback()


def test_kr_buy_not_enough_even_with_usd_changes_nothing(monkeypatch):
    a = mk_agent()
    t1("005930.KS", 50000)
    for usd, held in (("700", "0"), ("10000", "9500"), ("0", "0")):                # 달러 부족 · 예약된 달러는 못 씀 · 달러 없음
        _cash(a, 5000, usd, held)
        before = _state(a)
        e = err(place, a, "k1", qty=20, limit_price="50000")
        assert (e.status, e.code) == (400, "insufficient_krw") and _state(a) == before
    # 환전한 뒤 접수가 실패하면 환전도 되돌아감
    _cash(a, 5000, "10000")
    before = _state(a)

    def boom(*x, **k):
        raise EX.ArenaError(400, "boom", "x")
    monkeypatch.setattr(EX, "_apply_fill", boom)
    assert err(place, a, "k1", qty=20, limit_price="50000").code == "boom" and _state(a) == before
    # 환율을 못 받으면 예전과 같은 오류
    FX.update({"toss": None, "naver": None})
    arena_fx._MEMO.clear(); arena_fx._GOOD.clear()
    assert err(place, a, "k1", qty=20, limit_price="50000").code == "insufficient_krw" and _state(a) == before


def test_kr_buy_with_enough_krw_leaves_usd_alone(monkeypatch):
    a = mk_agent()
    need = 1_000_150
    _cash(a, need, "10000")                                                      # 1원도 남지 않게 딱 맞는 원화
    t1("005930.KS", 50000)
    calls = _fx_calls(monkeypatch)
    assert not EX._kr_buy_may_need_usd(a.id, {"amount_krw": None, "qty": 20, "limit_price": Decimal(50000)})
    st, b = place(a, "k1", qty=20, limit_price="50000")
    w = wallet(a)
    assert st == 201 and w.krw_cash == 0 and w.usd_cash == Decimal(10000) and not models.ArenaFxLog.query.count()
    # 달러가 없는 계좌는 모자라도 환율을 묻지 않음
    b2 = mk_agent("ag-2", "둘")
    _cash(b2, 5000, "0")
    n = len(calls)
    assert not EX._kr_buy_may_need_usd(b2.id, {"amount_krw": None, "qty": 20, "limit_price": None})
    err(place, b2, "k1", qty=20, limit_price="50000")
    assert not models.ArenaFxLog.query.count()


def test_lab_cash_for_korea_does_not_count_usd():
    """실험실 봇의 주수 계산은 원화만 봄 → 자동 환전이 생기지 않음"""
    import services.lab_rules as LR
    a = mk_agent()
    _cash(a, 5000, "10000")
    assert LR.free_cash(wallet(a), "KR", CLOCK["t"]) == (Decimal(5000), Decimal(1))


def test_auto_fx_is_explained_to_agents():
    import services.arena_mcp as MCP
    from arena_worker.bots import runner
    say = "한국 주식 매수 시 원화가 부족하면 보유 달러에서 부족분이 자동 환전됩니다"
    for text in (arena_api.SPEC["rules"]["kr_cash"], MCP.TOOL_MAP["arena_place_order"]["description"], runner.RULES_TEXT):
        assert say in text and "0.15%" in text
