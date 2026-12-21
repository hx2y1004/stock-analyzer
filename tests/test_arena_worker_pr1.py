"""AI 아레나 PR 1 — 2번 VM 시세 워커(arena_worker) 단위 테스트 + T14 고정 틱 재생. 네트워크 없음 · 결정적.

실행:  python tests/test_arena_worker_pr1.py   또는   pytest tests/test_arena_worker_pr1.py -v
"""
import http.client
import json
import os
import stat
import sys
import tempfile
import threading
from datetime import datetime, timezone
from decimal import Decimal

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from arena_worker import FILTER_VERSION                                   # noqa: E402
from arena_worker import config as cfgmod                                 # noqa: E402
from arena_worker import hmac_auth as H                                   # noqa: E402
from arena_worker.brokers import kis_quote as kq                          # noqa: E402
from arena_worker import server                                         # noqa: E402
from arena_worker.server import NudgeClient, Worker, make_server          # noqa: E402
from arena_worker.slot_manager import SlotManager, WatchItem              # noqa: E402
from arena_worker.tick_filter import BarRing, Tick, TickerFilter, vw_median  # noqa: E402

FIX = os.path.join(ROOT, "tests", "fixtures", "arena_ticks")
KR0 = int(datetime(2026, 12, 15, 1, 0, tzinfo=timezone.utc).timestamp())       # 2026-12-15(화) 10:00 KST
KR_OPEN = int(datetime(2026, 12, 15, 0, 0, tzinfo=timezone.utc).timestamp())  # 09:00 KST
SECRET = "unit-test-shared-secret-0123456789"


# ── 재생 도우미 ─────────────────────────────────────────
def load(name):
    with open(os.path.join(FIX, name), encoding="utf-8") as f:
        rows = [json.loads(line) for line in f if line.strip()]
    return rows[0], rows[1:]


def replay(name, cross_check=None):
    meta, events = load(name)
    first = next(e for e in events if e["ev"] == "tick")
    f = TickerFilter(meta["ticker"], market=meta["market"], grade=meta.get("grade", "B"),
                     now=first["ts"], cross_check=cross_check)
    lim = meta.get("limits")
    if lim:
        f.set_limits(lim["upper"], lim["lower"], lim["date"])
    log = []
    for e in events:
        if e["ev"] == "tick":
            log.append((e, f.on_tick(Tick.from_dict(e), today=meta["today"])))
        elif e["ev"] == "eval":
            f.evaluate(e["now"], session="regular")
            log.append((e, f.status(e["now"])))
        elif e["ev"] == "vi":
            f.set_market_state(e["now"], vi=True)
            log.append((e, "vi"))
        elif e["ev"] == "t12":
            f.start_t12(e["now"], e.get("reason", "reconnect"))
            log.append((e, "t12"))
    return meta, f, log


def results(log):
    return [r for (_e, r) in log]


# ── T14 고정 틱 재생 ────────────────────────────────────
def test_t14_01_spike_pending_then_dropped():
    _m, f, log = replay("t14_01_spike_kr.jsonl")
    r = results(log)
    assert r[10] == "pending", r[10]                         # +7.1% 단일 틱 → T2 보류 (즉시 반영 안 함)
    assert all(x == "accepted" for x in r[11:])
    assert f.pending == []                                   # 정상 틱 3건 복귀 → 스파이크 폐기
    assert f.counts.get("t2_spike_dropped") == 1
    assert Decimal("69900") <= f.confirmed <= Decimal("70100")
    assert max(b["h"] for b in f.bars.rows()) < 75000        # 막대에도 스파이크가 들어가지 않음


def test_t14_02_auction_expected_and_vi():
    _m, f, log = replay("t14_02_auction_vi_kr.jsonl")
    r = results(log)
    assert r[:3] == ["dropped:expected"] * 3                 # 동시호가 예상 체결가 (T1)
    assert f.open_window_until == KR_OPEN + 60               # 09:00 첫 체결 → 확인 창 5건 · 60초
    assert f.confirmed is not None and Decimal("50000") <= f.confirmed <= Decimal("50050")
    i_vi = next(i for i, (e, _r) in enumerate(log) if e["ev"] == "vi")
    assert r[i_vi + 1] == "halted"                           # VI 2분 → T8 정지
    assert r[i_vi + 2] == "dropped:expected"                 # VI 중 단일가 예상 체결가
    assert r[-1] == "ok"                                     # VI 해제 뒤엔 정지 구간을 무체결로 세지 않음
    # 개장 창: 5건 미만일 땐 확인가 없음 (T3 3건이 아니라 5건)
    g = TickerFilter("000660.KS", market="KR", grade="A", now=KR_OPEN)
    for i in range(4):
        g.on_tick(Tick(KR_OPEN + i, 50000, 10), today="2026-12-15")
    assert g.confirmed is None
    g.on_tick(Tick(KR_OPEN + 4, 50000, 10), today="2026-12-15")
    assert g.confirmed == Decimal("50000")


def test_t14_03_reconnect_t12_hold():
    _m, f, log = replay("t14_03_reconnect_t12.jsonl")
    i = next(k for k, (e, _r) in enumerate(log) if e["ev"] == "t12")
    assert log[i + 3][1] == "t12_hold"                       # 재연결 뒤 2건 — 아직 보류
    assert f.t12_hold is False and f.status(KR0 + 43) == "ok"  # 3건째에 확인 창이 채워져 해제
    # 워커: 재연결 콜백 → 1티어 슬롯 전부 T12
    w = Worker(cfgmod.Config(shared_secret=SECRET), clock=lambda: KR0)
    w.set_watchlist([{"ticker": "035420.KS", "stop_price": "28000"}, {"ticker": "005930.KS", "stop_price": "60000"}])
    for t in w.filters.values():
        t.t12_hold = False
    w.on_resubscribe(["035420", "005930"], "reconnect")
    assert all(f.t12_hold and f.t12_reason == "reconnect" for f in w.filters.values())
    assert w.quote("035420.KS")["status"] == "t12_hold"
    assert "t12_hold" in w.quote("035420.KS")["s3_reasons"]


def test_t14_04_slot_pingpong():
    prices = {}
    pinned = set()
    sm = SlotManager(capacity=2, price_of=lambda t: prices.get(t), is_pinned=lambda t: t in pinned)

    def item(t, stop, ref=100):
        prices[t] = Decimal(ref)
        return WatchItem(t, market="KR", stop_price=stop)
    a, b = item("A.KS", "97"), item("B.KS", "90")                 # 거리 3% · 10%
    sm.set_watchlist([a, b], now=0)
    assert set(sm.slots) == {"A.KS", "B.KS"}
    c = item("C.KS", "97.5")                                       # 거리 2.5% — B(10%) 보다 7.5%p 가까움
    sm.set_watchlist([a, b, c], now=60)
    assert set(sm.slots) == {"A.KS", "C.KS"} and "B.KS" in sm.demoted
    assert sm.s3_reasons("B.KS", 60) == ["demoted"]
    # 5분 안: 여유폭 1.0%p 미만이면 선점 금지 (신규 D 2.1% vs A 3.0% → 0.9%p · vs C 2.5% → 0.4%p)
    d = item("D.KS", "97.9")
    sm.set_watchlist([a, b, c, d], now=120)
    assert "D.KS" not in sm.slots and sm.s3_reasons("D.KS", 120) == ["slots_full"]
    # 5분 안: 1.0%p 이상 더 가까우면 선점 (E 1.0% vs A 3% → 2%p) — 가장 나쁜 슬롯 A 를 밀어냄
    e = item("E.KS", "99")
    sm.set_watchlist([a, b, c, d, e], now=130)
    assert set(sm.slots) == {"C.KS", "E.KS"}
    # 경계: 정확히 1.0%p 면 허용 (Decimal — 부동소수점 오차 없음)
    sm3 = SlotManager(capacity=1, price_of=lambda t: prices.get(t))
    sm3.set_watchlist([item("P.KS", "97")], now=0)
    sm3.set_watchlist([item("P.KS", "97"), item("Q.KS", "98")], now=10)
    assert set(sm3.slots) == {"Q.KS"}
    # 방금 들어온 E 를 A 가 바로 되찾지 못함 (핑퐁 방지)
    sm.rebalance(now=140)
    assert set(sm.slots) == {"C.KS", "E.KS"}
    # 5분 지나면 여유폭 없이도 우선순위대로 (C 2.5% → D 2.1% 교체)
    sm.rebalance(now=60 + 300)
    assert "D.KS" in sm.slots and "C.KS" not in sm.slots
    # 보호 슬롯: T12 보류 중인 종목은 더 가까운 후보가 와도 선점 금지 (보호는 최대 5분)
    pinned.update({"D.KS", "E.KS"})
    f = item("F.KS", "99.9")
    sm.set_watchlist([a, b, c, d, e, f], now=400)
    assert "F.KS" not in sm.slots
    sm.rebalance(now=400 + 301)                                    # 보호 상한 5분 초과 → 선점 가능
    assert "F.KS" in sm.slots
    # 손절선 아래(T6 판정 중)는 보호
    sm2 = SlotManager(capacity=1, price_of=lambda t: prices.get(t))
    g = item("G.KS", "101")                                        # 현재가 100 < 손절 101
    sm2.set_watchlist([g], now=0)
    h = item("H.KS", "100.5")
    sm2.set_watchlist([g, h], now=400)
    assert set(sm2.slots) == {"G.KS"}


def test_t14_05_us_gap_down_45pct():
    _m, f, log = replay("t14_05_us_gap_down.jsonl")
    r = results(log)
    assert not any(str(x).startswith("dropped") for x in r)        # 미국은 T1 퍼센트 폐기 없음
    assert r[10:14] == ["pending"] * 4 and r[14] == "settled"      # 3건↑ · 10초↑ ±0.5% 안착 → 인정
    assert Decimal("54.95") <= f.confirmed <= Decimal("55.10")
    assert f.pending == []


def test_t14_06_leveraged_etf_crash_and_block():
    meta, f, log = replay("t14_06_leveraged_etf_crash.jsonl")
    r = results(log)
    assert "dropped:out_of_limit" not in r                          # ±60% 레버리지 하한 안 → T1 통과
    assert r[-1] == "settled" and Decimal("4495") <= f.confirmed <= Decimal("4510")
    lev, ok, why = kq.classify_leverage(meta["name"], meta["etf_info"])
    assert lev is True and ok is True                               # M18: 분류만, 거래 허용
    assert kq.classify_leverage("KODEX 200", {"etf_dvsn_cd": "1", "etf_chas_erng_rt_dbnb": "2"}) == (True, True, "etf_multiplier")
    assert kq.classify_leverage("TIGER 미국S&P500", {"etf_dvsn_cd": "1", "etf_chas_erng_rt_dbnb": "1"}) == (False, True, "etf_1x")
    assert kq.classify_leverage("KODEX 신규테마", {"etf_dvsn_cd": "1"}) == (False, True, "etf_type_unknown")
    assert kq.classify_leverage("PROSHARES ULTRA QQQ", {}) == (True, True, "name_keyword")
    assert kq.classify_leverage("삼성전자", {"etf_dvsn_cd": "0"}) == (False, True, "stock")
    assert kq.classify_leverage("TIMKEN BEARINGS", {}) == (False, True, "stock")   # 영문은 단어 경계


def test_t14_07_unsynced_limits_skip_t1():
    _m, f, log = replay("t14_07_limits_unsynced.jsonl")
    r = results(log)
    assert "dropped:out_of_limit" not in r                          # 전일 하한가(7000) 기준으로 버리지 않음
    assert r[10] == "pending" and r[-1] == "settled"                # T2 에 위임
    assert Decimal("6490") <= f.confirmed <= Decimal("6510")
    # 대조: 당일 상하한가가 동기화돼 있으면 T1 폐기
    g = TickerFilter("091990.KQ", market="KR", grade="A", now=KR0)
    g.set_limits("13000", "7000", "2026-12-15")
    assert g.on_tick(Tick(KR0, 6500, 1), today="2026-12-15") == "dropped:out_of_limit"
    assert g.on_tick(Tick(KR0, 13001, 1), today="2026-12-15") == "dropped:out_of_limit"
    assert g.on_tick(Tick(KR0, 13000, 1), today="2026-12-15") == "accepted"  # 상한가 정확히 = 통과 (Decimal 경계)
    h = TickerFilter("X.KS", market="KR", now=KR0)                  # 상하한가 없음 (신규 상장 · 거래재개)
    assert h.on_tick(Tick(KR0, 1, 1), today="2026-12-15") == "accepted"


def test_t14_08_stale_60s_s3():
    _m, f, log = replay("t14_08_stale_s3.jsonl")
    r = results(log)
    assert r[-4] == "ok" and r[-3] == "stale"                       # 60초 무체결 → stale
    assert f.stale_since == KR0 + 9 + 60
    assert r[-2] == "stale" and f.stale_s3(KR0 + 9 + 119) is False  # 59초 지속 → 아직
    assert f.stale_s3(KR0 + 9 + 120) is True                        # 60초 지속 → S3-Fallback ④
    now = {"t": KR0}
    w = Worker(cfgmod.Config(shared_secret=SECRET), clock=lambda: now["t"])
    w.set_watchlist([{"ticker": "051910.KS", "stop_price": "18000", "grade": "B"}])
    flt = w.filters["051910.KS"]
    flt.t12_hold = False
    for i in range(5):
        flt.on_tick(Tick(KR0 + i, 20000, 5), today="2026-12-15")
    for t in (KR0 + 64, KR0 + 124):
        now["t"] = t
        w.tick(now=t)
    q = w.quote("051910.KS")
    assert q["status"] == "stale" and q["stale_duration_sec"] == 60.0
    assert q["s3_fallback_required"] is True and "stale_60s" in q["s3_reasons"]
    assert q["confirmed_price"] == "20000" and q["filter_version"] == FILTER_VERSION
    # 체결 → 수신 시차 5초 초과도 stale
    g = TickerFilter("Y.KS", market="KR", grade="A", now=KR0)
    g.on_tick(Tick(KR0, 1000, 1, recv_ts=KR0 + 7), today="2026-12-15")
    assert g.stale_kind == "lag" and g.status(KR0 + 7) == "stale"
    g.on_tick(Tick(KR0 + 8, 1000, 1, recv_ts=KR0 + 8.5), today="2026-12-15")
    assert g.stale_since is None


# ── 필터 단위 ──────────────────────────────────────────
def test_t1_basic_and_bars():
    f = TickerFilter("Z.KS", market="KR", grade="A", now=KR0)
    assert f.on_tick(Tick(KR0, 0, 1)) == "dropped:invalid"
    assert f.on_tick(Tick(KR0, 100, 0)) == "dropped:invalid"
    assert f.on_tick(Tick(KR0 + 5, 100, 1, cum_vol=1)) == "accepted"
    assert f.on_tick(Tick(KR0 + 5, 100, 1, cum_vol=1)) == "dropped:duplicate"
    assert f.on_tick(Tick(KR0 + 4, 100, 1, cum_vol=2)) == "dropped:time_reversal"
    f.set_after_single_base(100)
    assert f.on_tick(Tick(KR0 + 6, 111, 1, session="after_single")) == "dropped:after_single_band"
    assert f.on_tick(Tick(KR0 + 6, 105, 1, session="after_single")) in ("accepted", "pending")
    assert vw_median([(Decimal(1), Decimal(1)), (Decimal(2), Decimal(10)), (Decimal(3), Decimal(1))]) == Decimal(2)
    b = BarRing(cap=3)
    for i in range(5):
        b.add(100 + i, 10 + i, 1)
    b.add(104, 20, 2)                                               # 같은 초 → 합침
    rows = b.rows()
    assert [x["sec"] for x in rows] == [102, 103, 104] and rows[-1]["h"] == 20 and rows[-1]["v"] == 3


def test_t3_window_and_t8_inferred_pause():
    f = TickerFilter("Q.KS", market="KR", grade="A", now=KR0)
    for i, p in enumerate([100, 100, 101, 102, 102.5]):             # 60초 안 +2.5% → 3% 미만
        f.on_tick(Tick(KR0 + i * 5, p, 1), today="2026-12-15")
    f.evaluate(KR0 + 20 + 31, session="regular")
    assert f.inferred_pause is False
    g = TickerFilter("R.KS", market="KR", grade="A", now=KR0)
    for i, p in enumerate(["100", "101", "102", "102.9", "103.1"]):
        g.on_tick(Tick(KR0 + i * 3, p, 1), today="2026-12-15")       # 계단식 +3.1% (각 틱은 T2 이내)
    g.evaluate(KR0 + 12 + 31, session="regular")
    assert g.inferred_pause is True and g.status(KR0 + 43) == "halted"   # 장운영정보 없음 + 30초 무체결 + 급변
    g.set_market_state(KR0 + 44, halted=False, from_ops=True)
    g.evaluate(KR0 + 45, session="regular")
    assert g.inferred_pause is False                                # 장운영정보를 받으면 추정 안 함


def test_t2_cross_check_callback():
    _m, f, log = replay("t14_05_us_gap_down.jsonl", cross_check=lambda t, tick: tick.price < Decimal("60"))
    assert results(log)[10] == "settled"                            # 교차검증 일치 → 즉시 인정


# ── HMAC ──────────────────────────────────────────────
def test_hmac_skew_replay_and_order():
    clock = {"t": 1_800_000_000.0}
    s = H.Signer(SECRET, clock=lambda: clock["t"])
    v = H.Verifier(SECRET, clock=lambda: clock["t"])
    h = s.headers("GET", "/internal/quote?ticker=005930.KS")
    assert v.verify(h, "GET", "/internal/quote?ticker=005930.KS") == (True, "ok")
    assert v.verify(h, "GET", "/internal/quote?ticker=005930.KS") == (False, "replay")      # 60초 안 같은 seq
    assert v.verify(s.headers("GET", "/a"), "GET", "/b")[1] == "bad_signature"              # 경로 변조
    hb = s.headers("POST", "/internal/watchlist", b'{"items":[]}')
    assert v.verify(hb, "POST", "/internal/watchlist", b'{"items":[1]}')[1] == "bad_signature"  # 본문 변조
    old = s.headers("GET", "/x", now=clock["t"] - 31)
    assert v.verify(old, "GET", "/x") == (False, "ts_skew")                                   # ±30초 초과
    fut = s.headers("GET", "/x", now=clock["t"] + 31)
    assert v.verify(fut, "GET", "/x") == (False, "ts_skew")
    ok30 = s.headers("GET", "/x", now=clock["t"] - 30)
    assert v.verify(ok30, "GET", "/x")[0] is True
    assert v.verify({}, "GET", "/x") == (False, "missing_headers")
    assert H.Verifier("other-secret", clock=lambda: clock["t"]).verify(s.headers("GET", "/y"), "GET", "/y")[1] == "bad_signature"
    # 멀티스레드 송신: seq 는 모두 다르고, 도착 순서가 뒤바뀌어도 허용
    seqs, lock = [], threading.Lock()

    def worker():
        for _ in range(200):
            hh = s.headers("GET", "/m")
            with lock:
                seqs.append(hh)
    ths = [threading.Thread(target=worker) for _ in range(4)]
    [t.start() for t in ths]
    [t.join() for t in ths]
    assert len({int(x[H.H_SEQ]) for x in seqs}) == 800
    for hh in sorted(seqs, key=lambda x: -int(x[H.H_SEQ])):        # 역순 도착
        assert v.verify(hh, "GET", "/m")[0] is True
    # 60초 지나면 seq 집합에서 빠짐 (그때는 ts 검사로 막힘)
    clock["t"] += 61
    assert v.verify(h, "GET", "/internal/quote?ticker=005930.KS") == (False, "ts_skew")
    assert v.verify(s.headers("GET", "/n"), "GET", "/n")[0] is True
    assert len(v._seen) == 1                                       # 60초 지난 seq 는 정리됨 (메모리 상한)
    # 출발지 IP 보조 검증
    vi = H.Verifier(SECRET, allowed_ip="192.0.2.10", clock=lambda: clock["t"])
    assert vi.verify(s.headers("GET", "/z"), "GET", "/z", remote_addr="192.0.2.99") == (False, "ip_not_allowed")
    assert vi.verify(s.headers("GET", "/z"), "GET", "/z", remote_addr="192.0.2.10")[0] is True


# ── KIS 파서 · 토큰 · 예산 ───────────────────────────────
def _kr_rec(code="005930", hms="100001", price="70000", qty="3", cum="100", hour_cls="0", trht="N"):
    r = [""] * 47
    r[0], r[1], r[2], r[12], r[13], r[33], r[35], r[43] = code, hms, price, qty, cum, "20261215", trht, hour_cls
    return r


def test_kis_ws_parse():
    a, b = _kr_rec(price="70000"), _kr_rec(hms="100002", price="70100", cum="103")
    raw = "0|H0STCNT0|002|" + "^".join(a + b)
    m = kq.parse_ws_message(raw)
    assert m["kind"] == "data" and m["count"] == 2 and len(m["records"]) == 2
    t1 = kq.kr_tick_from_record(m["records"][1], recv_ts=KR0 + 2)
    assert t1["price"] == "70100" and t1["ts"] == KR0 + 2 and t1["session"] == "regular" and not t1["is_expected"]
    assert kq.kr_tick_from_record(_kr_rec(hour_cls="B"), KR0)["is_expected"] is True
    assert kq.kr_tick_from_record(_kr_rec(trht="Y"), KR0)["halted"] is True
    assert kq.kr_tick_from_record(_kr_rec(hms="163000"), KR0)["session"] == "after_single"
    assert kq.parse_ws_message('{"header":{"tr_id":"PINGPONG","datetime":"20261215100000"}}') == {"kind": "ping"}
    assert kq.parse_ws_message("1|H0STCNI0|001|xxxx")["kind"] == "encrypted"
    sysm = kq.parse_ws_message('{"header":{"tr_id":"H0STCNT0","tr_key":"005930","encrypt":"N"},'
                               '"body":{"rt_cd":"1","msg_cd":"OPSP0008","msg1":"MAX SUBSCRIBE OVER"}}')
    assert sysm["kind"] == "system" and sysm["ok"] is False
    assert kq.us_tr_key("AAPL", "NAS") == "DNASAAPL" and kq.us_tr_key("aapl", "NAS", day=True) == "RBAQAAPL"
    assert kq.us_tr_key("KO", "NYS", day=True) == "RBAYKO"
    us = ["x"] * 26
    us[1], us[6], us[7], us[11], us[19], us[20] = "AAPL", "20261216", "003000", "190.5", "12", "1000"
    ut = kq.us_tick_from_record(us, KR0)
    assert ut["code"] == "AAPL" and ut["price"] == "190.5" and ut["qty"] == "12"


class FakeResp:
    def __init__(self, code, body):
        self.status_code, self._b = code, body

    def json(self):
        return self._b


class FakeHttp:
    def __init__(self):
        self.posts, self.gets, self.fail = [], [], set()
        self.info = {"cptt_trad_tr_psbl_yn": "Y", "prdt_abrv_name": "KODEX 레버리지",
                     "etf_dvsn_cd": "1", "etf_chas_erng_rt_dbnb": "2"}

    def post(self, url, **kw):
        self.posts.append(url)
        if url.endswith("/oauth2/tokenP"):
            return FakeResp(200, {"access_token": "TOKEN-SECRET-VALUE", "access_token_token_expired": "2026-12-16 10:00:00",
                                  "expires_in": 86400})
        return FakeResp(200, {"approval_key": "APPROVAL-SECRET"})

    def get(self, url, headers=None, params=None, timeout=None):
        tr = headers["tr_id"]
        self.gets.append(tr)
        if tr in self.fail:
            return FakeResp(500, {})
        if tr == kq.TR_STOCK_INFO:
            return FakeResp(200, {"rt_cd": "0", "output": dict(self.info)})
        if tr == kq.TR_PRICE:
            return FakeResp(200, {"rt_cd": "0", "output": {"stck_prpr": "10000", "stck_mxpr": "16000", "stck_llam": "4000"}})
        if tr == kq.TR_ORDERBOOK:
            return FakeResp(200, {"rt_cd": "0", "output1": {"askp1": "10010", "bidp1": "10000"}})
        return FakeResp(200, {"rt_cd": "1", "msg_cd": "EGW00201", "msg1": "초당 거래건수를 초과하였습니다."})


def _kis(tmp, now):
    cfg = cfgmod.Config(kis_app_key="APPKEY-XYZ", kis_app_secret="APPSECRET-XYZ",
                        token_cache_path=os.path.join(tmp, "sub", "tok.json"))
    http = FakeHttp()
    return kq.KisQuoteClient(cfg, http=http, clock=lambda: now["t"]), http


def test_kis_token_cache_and_instrument():
    with tempfile.TemporaryDirectory() as tmp:
        now = {"t": float(KR0)}
        k, http = _kis(tmp, now)
        assert k.access_token() == "TOKEN-SECRET-VALUE"
        path = os.path.join(tmp, "sub", "tok.json")
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
        k2, http2 = _kis(tmp, now)                                   # 재시작 → 파일 캐시 재사용 (발급 0회)
        assert k2.access_token() == "TOKEN-SECRET-VALUE" and http2.posts == []
        with open(path) as f:
            d = json.load(f)
        d["expires_at"] = now["t"] + 10                              # 만료 임박 + 방금 발급 시도 → 1분 1회 제한
        with open(path, "w") as f:
            json.dump(d, f)
        try:
            k2.access_token()
            assert False, "throttle expected"
        except kq.KisError as e:
            assert "throttled" in str(e)
        now["t"] += 62
        assert k2.access_token() == "TOKEN-SECRET-VALUE" and len(http2.posts) == 1
        info = k.instrument_info("122630.KS", now=now["t"])
        assert info["is_nxt_listed"] is True and info["nxt_source"] == "kis:2026-12-15"
        assert info["upper_limit_price"] == "16000" and info["lower_limit_price"] == "4000"
        assert info["limit_price_date"] == "2026-12-15"
        assert info["is_leveraged_or_inverse"] is True and info["is_eligible"] is True
        http.fail.add(kq.TR_STOCK_INFO)                              # 동기화 실패 → 직전 성공 NXT 값 유지
        info2 = k.instrument_info("122630.KS", now=now["t"])
        assert info2["is_nxt_listed"] is True and info2["nxt_source"] == "stale:2026-12-15"
        assert all("SECRET" not in e and "APPKEY" not in e for e in info2["errors"])
        info3 = k.instrument_info("999999.KS", now=now["t"])          # 한 번도 확인 못 한 종목
        assert info3["is_nxt_listed"] is False and info3["nxt_source"] == "never" and info3["is_eligible"] is False
        early = k.instrument_info("122630.KS", now=float(KR_OPEN - 3600 * 2))   # 07:00 KST — 전일 값일 수 있음
        assert early["limit_price_date"] is None


def test_rest_budget_split():
    clock = {"t": 0.0}
    b = kq.RestBudget(clock=lambda: clock["t"])
    assert (kq.ORDERBOOK_RATE, kq.POLL_RATE) == (3.0, 2.0)            # PR 2: 실측 ~5.5/s EGW00201 → 합계 5.0/s
    picked = b.plan_polls([(f"T{i}", Decimal(i)) for i in range(15, 0, -1)] + [("N", None)])
    assert picked == ["T1", "T2"]                                    # 초당 2 · 손절 거리 가까운 순
    assert b.orderbook.available() == 3                              # 폴링이 호가 예산을 쓰지 않음
    assert all(b.orderbook.try_acquire() for _ in range(3)) and not b.orderbook.try_acquire()
    clock["t"] += 0.5
    assert b.orderbook.available() == 1 and b.poll.available() == 1
    clock["t"] += 10
    assert b.orderbook.available() == 3 and b.poll.available() == 2  # 버스트 상한 = 초당 한도
    c = cfgmod.load({})
    assert (c.rest_orderbook_rate, c.rest_poll_rate) == (3.0, 2.0)
    assert cfgmod.load({"KIS_REST_ORDERBOOK_RATE": "9", "KIS_REST_POLL_RATE": "x"}).rest_orderbook_rate == 3.0
    cli = kq.KisQuoteClient(c, http=object(), token_cache=object())
    assert cli.budget.orderbook.rate == 3.0 and cli.budget.poll.rate == 2.0


def test_config_redact_and_repr():
    c = cfgmod.load({"KIS_QUOTE_APP_KEY": "K" * 20, "KIS_QUOTE_APP_SECRET": "S" * 20, "INTERNAL_SHARED_SECRET": "Z" * 20,
                     "ALLOWED_MAIN_VM_IP": "<MAIN_VM_PRIVATE_IP>", "KIS_US_REALTIME_VERIFIED": "false",
                     "WORKER_BIND_PORT": "8001"})
    assert "K" * 20 not in repr(c) and "Z" * 20 not in repr(c)
    assert c.allowed_main_vm_ip == "" and c.us_realtime_verified is False and c.bind_port == 8001
    assert cfgmod.redact("err token=" + "Z" * 20, c.secrets()) == "err token=***"


def test_requirements_zero_pandas():
    with open(os.path.join(ROOT, "arena_worker", "requirements.txt")) as f:
        pkgs = [ln.split("==")[0].strip().lower() for ln in f if ln.strip() and not ln.startswith("#")]
    for bad in ("pandas", "numpy", "yfinance", "sqlalchemy", "psycopg2", "psycopg2-binary", "nginx", "flask-sqlalchemy"):
        assert bad not in pkgs
    src = ""
    for dp, _dn, fns in os.walk(os.path.join(ROOT, "arena_worker")):
        for fn in fns:
            if fn.endswith(".py"):
                with open(os.path.join(dp, fn), encoding="utf-8") as f:
                    src += f.read()
    for bad in ("import pandas", "import numpy", "import yfinance", "sqlalchemy", "from app import", "import app"):
        assert bad not in src, bad


# ── 서버 · nudge ───────────────────────────────────────
def test_http_server_hmac_and_routes():
    cfg = cfgmod.Config(shared_secret=SECRET)
    w = Worker(cfg, clock=lambda: float(KR0))
    srv = make_server(w, cfg, host="127.0.0.1", port=0)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    port = srv.server_address[1]
    signer = H.Signer(SECRET)

    def req(method, path, body=b"", sign=True, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        h = {"Content-Type": "application/json"}
        if sign:
            h.update(signer.headers(method, path, body))
        h.update(headers or {})
        c.request(method, path, body=body or None, headers=h)
        r = c.getresponse()
        out = (r.status, json.loads(r.read() or b"{}"), r.getheader("Cache-Control"))
        c.close()
        return out
    try:
        assert req("GET", "/internal/health", sign=False)[0] == 401
        st, body, cc = req("GET", "/internal/health")
        assert st == 200 and body["slots_capacity"] == 40 and cc == "no-store"
        wl = json.dumps({"items": [{"ticker": "005930.KS", "stop_price": "60000", "ref_price": "70000"},
                                   {"ticker": "AAPL", "stop_price": "150", "ref_price": "190"}]}).encode()
        st, body, _ = req("POST", "/internal/watchlist", wl)
        assert st == 200 and body["watch_count"] == 2 and body["slots_used"] == 1     # 미국 실시간 미검증 → 슬롯 밖
        assert "AAPL" in body["s3_fallback"]
        st, q, _ = req("GET", "/internal/quote?ticker=AAPL&need_orderbook=0")
        assert st == 200 and q["tier"] == 2 and q["s3_fallback_required"] and q["s3_reasons"] == ["not_eligible"]
        st, q, _ = req("GET", "/internal/quote?ticker=005930.KS&need_orderbook=1")
        assert q["tier"] == 1 and q["status"] == "t12_hold" and q["orderbook"] is None and q["orderbook_error"] == "kis_disabled"
        st, n, _ = req("GET", "/internal/nxt_check?ticker=005930.KS")
        assert n["is_nxt_listed"] is False and n["nxt_source"] == "never" and n["is_eligible"] is False
        path = "/internal/nxt_list"
        hh = signer.headers("GET", path)
        assert req("GET", path, sign=False, headers=hh)[0] == 200
        assert req("GET", path, sign=False, headers=hh)[0] == 401                       # 같은 seq 재전송
        assert req("GET", "/internal/quote?ticker=X", sign=False,
                   headers=signer.headers("GET", "/internal/quote?ticker=Y"))[0] == 401  # 쿼리 변조
        assert req("POST", "/internal/watchlist", b'{"items": 1}')[0] == 400
    finally:
        srv.shutdown()
        srv.server_close()


def test_nudge_no_price_and_signed():
    sent = []

    class Http:
        def post(self, url, data=None, headers=None, timeout=None):
            sent.append((url, data, headers))
            return FakeResp(200, {})
    url = "http://main.internal.example/internal/arena/nudge"
    n = NudgeClient(url, SECRET, http=Http())
    assert n.send_now({"005930.KS", "000660.KS"}) is True
    _u, body, headers = sent[0]
    assert json.loads(body) == {"tickers": ["000660.KS", "005930.KS"]}            # 가격 없음
    assert H.Verifier(SECRET).verify(headers, "POST", "/internal/arena/nudge", body)[0] is True
    # 워커: 손절선 0.5% 근접 → push (디바운스 10초 · 정지 · T12 중엔 안 보냄)
    pushed = []
    w = Worker(cfgmod.Config(shared_secret=SECRET), clock=lambda: float(KR0))
    w.nudger.push = lambda t: pushed.append(t) or True
    w.set_watchlist([{"ticker": "005930.KS", "stop_price": "69800"}])
    f = w.filters["005930.KS"]
    for i in range(3):
        f.on_tick(Tick(KR0 + i, 70000, 1), today="2026-12-15")
    assert f.t12_hold is False                                       # 승격 뒤 3건 → T12 해제
    assert w.check_trigger("005930.KS", KR0 + 3) is True and pushed == ["005930.KS"]
    assert w.check_trigger("005930.KS", KR0 + 5) is False            # 디바운스
    f.set_market_state(KR0 + 20, halted=True)
    assert w.check_trigger("005930.KS", KR0 + 20) is False           # 정지 중 트리거 정지
    assert NudgeClient("", SECRET).push("X") is False                # 주소 없으면 보내지 않음


def test_worker_ws_records_and_subscriptions():
    class FakeWs:
        connected, reconnects = True, 0

        def __init__(self):
            self.pairs = None

        def set_subscriptions(self, pairs):
            self.pairs = pairs
    ws = FakeWs()
    w = Worker(cfgmod.Config(shared_secret=SECRET, us_realtime_verified=True), clock=lambda: float(KR0), ws=ws)
    w.instruments["000660.KS"] = {"is_nxt_listed": True}
    w.set_watchlist([{"ticker": "005930.KS", "stop_price": "60000"}, {"ticker": "000660.KS", "stop_price": "1"},
                     {"ticker": "AAPL", "exchange": "NAS", "stop_price": "150"}])
    assert set(ws.pairs) == {("H0STCNT0", "005930"), ("H0UNCNT0", "000660"), ("HDFSCNT0", "DNASAAPL")}
    w.us_session = "overnight"
    w._push_subscriptions()
    assert ("HDFSCNT0", "RBAQAAPL") in ws.pairs                     # 미국 주간거래 키
    recs = [_kr_rec(hms=f"1000{i:02d}", price="70000", cum=str(10 + i)) for i in range(4)]
    w.on_records("H0STCNT0", recs, KR0 + 5)
    f = w.filters["005930.KS"]
    assert f.confirmed == Decimal("70000") and f.t12_hold is False
    # 미국 세션 전환 (정규 → 주간거래) → 미국 슬롯 T12 + 재구독
    calls = []
    ws.resubscribe_all = lambda reason: calls.append(reason)
    w.us_session = "regular"
    w.sessions = lambda now: ("regular", "overnight")
    w.filters["AAPL"].t12_hold = False
    w.tick(now=KR0 + 6)
    assert calls == ["session_change"] and w.filters["AAPL"].t12_hold is True


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    bad = 0
    for fn in fns:
        try:
            fn()
            print("PASS", fn.__name__)
        except Exception as e:
            bad += 1
            print("FAIL", fn.__name__, type(e).__name__, e)
    print(f"{len(fns) - bad}/{len(fns)} passed")
    sys.exit(1 if bad else 0)


# ── M7: 미국 거래소(NAS · NYS · AMS) 자동 판별 · 캐시 ─────────────────────────────
class _GrantAll:
    def __init__(self, n=None):
        self.n = n                              # None = 무제한, 숫자 = 추가 토큰 수

    def try_acquire(self, k=1):
        if self.n is None:
            return True
        if self.n >= k:
            self.n -= k
            return True
        return False


class _ExchKis:
    """거래소별 응답을 돌려주는 가짜 한투 (NAS 는 빈 값, 지정한 거래소만 시세)."""

    def __init__(self, rows, extra_tokens=None):
        self.rows = rows                        # (symbol, excd) → output dict
        self.calls = []
        poll = _GrantAll(extra_tokens)

        class B:
            def plan_polls(self_b, items, last_tried=None):
                return [t for t, _ in items]
        self.budget = B()
        self.budget.poll = poll

    def us_price(self, symbol, exchange="NAS", bucket=None):
        self.calls.append((symbol, exchange))
        return dict(self.rows.get((symbol, exchange)) or {})

    def inquire_price(self, code, bucket=None):
        return {}


def _m7_worker(kis, items):
    w = Worker(cfgmod.Config(shared_secret=SECRET), clock=lambda: float(KR0), kis=kis)
    w.set_watchlist(items)
    w.slots.slots.clear()                       # 전부 슬롯 밖(2티어) → REST 폴링 대상
    return w


def test_m7_nyse_detected_cached_and_single_call_next_poll():
    kis = _ExchKis({("MRK", "NYS"): {"last": "136.50", "tvol": "123456"}})
    w = _m7_worker(kis, [{"ticker": "MRK", "market": "US", "stop_price": "100"}])
    assert "MRK" in w.poll_tier2(now=KR0 + 1)
    assert kis.calls == [("MRK", "NAS"), ("MRK", "NYS")]                       # NAS 빈 값 → NYS 에서 멈춤
    assert w.polled["MRK"]["acml_vol"] == "123456" and w.polled["MRK"]["price"] == "136.5"
    assert w.us_exch["MRK"] == "NYS"
    kis.calls.clear()
    w.poll_tier2(now=KR0 + 2)
    assert kis.calls == [("MRK", "NYS")]                                        # 캐시된 거래소로 1회만
    assert w.us_exchange_of("MRK") == "NYS"


def test_m7_amex_and_known_exchange_fallback_and_ws_key():
    kis = _ExchKis({("SPY", "AMS"): {"last": "600.10", "tvol": "9"},
                    ("AAPL", "NAS"): {"last": "200", "tvol": "5"},
                    ("JPM", "NYS"): {"last": "250", "tvol": ""}})
    w = _m7_worker(kis, [{"ticker": "SPY", "market": "US", "stop_price": "1"},
                         {"ticker": "AAPL", "market": "US", "exchange": "NAS", "stop_price": "1"},
                         {"ticker": "JPM", "market": "US", "exchange": "NAS", "stop_price": "1"}])
    w.poll_tier2(now=KR0 + 1)
    assert [c for c in kis.calls if c[0] == "SPY"] == [("SPY", "NAS"), ("SPY", "NYS"), ("SPY", "AMS")]
    assert [c for c in kis.calls if c[0] == "AAPL"] == [("AAPL", "NAS")]        # 아는 거래소 1회
    assert [c for c in kis.calls if c[0] == "JPM"] == [("JPM", "NAS"), ("JPM", "NYS")]  # 지정 거래소가 틀리면 나머지
    assert w.us_exch == {"SPY": "AMS", "AAPL": "NAS", "JPM": "NYS"}
    assert w.polled["JPM"]["price"] == "250" and w.polled["JPM"]["acml_vol"] is None
    # WS 키: watchlist exchange 우선 → 캐시 → NAS
    assert w.us_exchange_of("SPY", w.slots.watch["SPY"]) == "AMS"
    assert w.us_exchange_of("AAPL", w.slots.watch["AAPL"]) == "NAS"
    assert w.us_exchange_of("ZZZZ") == "NAS"
    w.slots.slots = {"SPY": float(KR0)}
    assert w.ws_pairs() == [(kq.WS_TR_US, kq.us_tr_key("SPY", "AMS", day=False))]


def test_m7_not_found_anywhere_and_budget_limits_probes():
    kis = _ExchKis({}, extra_tokens=1)                                          # 추가 조회 토큰 1개뿐
    w = _m7_worker(kis, [{"ticker": "XYZ", "market": "US", "stop_price": "1"}])
    w.poll_tier2(now=KR0 + 1)
    assert kis.calls == [("XYZ", "NAS"), ("XYZ", "NYS")]                        # AMS 는 토큰 없어 다음 폴링으로
    assert "XYZ" not in w.polled and "XYZ" not in w.us_exch
    assert w.us_exch_cursor["XYZ"] == "AMS"                                     # M10: 멈춘 거래소 기억
    kis.budget.poll.n = None
    kis.calls.clear()
    w.poll_tier2(now=KR0 + 2)
    assert kis.calls == [("XYZ", "AMS"), ("XYZ", "NAS"), ("XYZ", "NYS")]        # M10: AMS 부터 이어서 한 바퀴
    assert "XYZ" not in w.polled and "XYZ" not in w.us_exch                     # 셋 다 없으면 캐시 안 함
    assert "XYZ" not in w.us_exch_cursor                                        # 다 돌았으면 커서 정리


# ── M10: 2티어 폴링 기아 방지(라운드 로빈) · 거래소 판별 커서 ─────────────────────────────
class _RealBudgetKis:
    """실제 RestBudget(poll_rate=2) + 거래소별 가짜 시세."""

    def __init__(self, rows, clock):
        self.rows = rows
        self.calls = []
        self.budget = kq.RestBudget(clock=lambda: clock["t"], poll_rate=2)

    def us_price(self, symbol, exchange="NAS", bucket=None):
        self.calls.append((symbol, exchange))
        return dict(self.rows.get((symbol, exchange)) or {})

    def inquire_price(self, code, bucket=None):
        return {}


def test_m10_plan_polls_round_robin_and_legacy_order():
    clock = {"t": 0.0}
    b = kq.RestBudget(clock=lambda: clock["t"], poll_rate=2)
    items = [("A", Decimal("0.01")), ("B", Decimal("0.02")), ("C", None), ("D", None)]
    assert b.plan_polls(items) == ["A", "B"]                                   # last_tried 없음 = 예전 순서
    clock["t"] += 1
    tried = {"A": 10.0, "B": 10.0}
    assert b.plan_polls(items, last_tried=tried) == ["C", "D"]                  # 한 번도 안 한 종목 먼저
    clock["t"] += 1
    tried = {"A": 12.0, "B": 11.0, "C": 11.0, "D": 13.0}
    assert b.plan_polls(items, last_tried=tried) == ["B", "C"]                  # 같은 시각 → 손절 거리 → None 뒤


def test_m10_no_starvation_six_us_tickers_three_polls():
    clock = {"t": 0.0}
    tick = ["AAPL", "MSFT", "ACN", "MRK", "JPM", "LLY"]
    kis = _RealBudgetKis({(t, "NAS"): {"last": "100", "tvol": "10"} for t in tick}, clock)
    w = Worker(cfgmod.Config(shared_secret=SECRET), clock=lambda: float(KR0), kis=kis)
    w.set_watchlist([{"ticker": "AAPL", "market": "US", "stop_price": "99"},
                     {"ticker": "MSFT", "market": "US", "stop_price": "98"}] +
                    [{"ticker": t, "market": "US"} for t in tick[2:]])           # ACN · MRK 등 손절가 없음
    w.slots.slots.clear()
    seen = set()
    for i in range(3):                                                          # 1초 간격 3회
        seen |= set(w.poll_tier2(now=KR0 + i))
        clock["t"] += 1
    assert seen == set(tick)
    assert all(t in w.polled for t in tick) and len(w.poll_tried) == 6
    w.set_watchlist([{"ticker": "AAPL", "market": "US", "stop_price": "99"}])  # 감시 해제 → 기록 정리
    assert set(w.poll_tried) <= {"AAPL"} and not w.us_exch_cursor


def test_m10_real_budget_exchange_cursor_unblocks_nyse():
    clock = {"t": 0.0}
    kis = _RealBudgetKis({("ACN", "NYS"): {"last": "350.10", "tvol": "5555"},
                          ("MRK", "NYS"): {"last": "101.20", "tvol": "7777"}}, clock)
    w = Worker(cfgmod.Config(shared_secret=SECRET), clock=lambda: float(KR0), kis=kis)
    w.set_watchlist([{"ticker": "ACN", "market": "US"}, {"ticker": "MRK", "market": "US"}])
    w.slots.slots.clear()
    assert sorted(w.poll_tier2(now=KR0)) == ["ACN", "MRK"]                      # 토큰 2개 = 2종목
    assert sorted(kis.calls) == [("ACN", "NAS"), ("MRK", "NAS")]                # NYS 추가 조회는 토큰 없어 중단
    assert w.us_exch_cursor == {"ACN": "NYS", "MRK": "NYS"} and not w.polled
    kis.calls.clear()
    clock["t"] += 1
    w.poll_tier2(now=KR0 + 1)
    assert sorted(kis.calls) == [("ACN", "NYS"), ("MRK", "NYS")]                # 2회차: NYS 부터 바로
    assert w.us_exch == {"ACN": "NYS", "MRK": "NYS"} and not w.us_exch_cursor
    assert w.polled["ACN"]["acml_vol"] == "5555" and w.polled["MRK"]["acml_vol"] == "7777"
    kis.calls.clear()
    clock["t"] += 1
    w.poll_tier2(now=KR0 + 2)
    assert sorted(kis.calls) == [("ACN", "NYS"), ("MRK", "NYS")]                # 이후 캐시 거래소 1회씩


def test_m10_legacy_plan_polls_signature_still_works():
    class OldBudget:
        poll = None

        def plan_polls(self, items):                                           # last_tried 모름
            return [t for t, _ in items]

    class K:
        budget = OldBudget()
        calls = []

        def us_price(self, symbol, exchange="NAS", bucket=None):
            self.calls.append((symbol, exchange))
            return {"last": "10", "tvol": "1"}
    k = K()
    w = Worker(cfgmod.Config(shared_secret=SECRET), clock=lambda: float(KR0), kis=k)
    w.set_watchlist([{"ticker": "AAPL", "market": "US"}])
    w.slots.slots.clear()
    assert w.poll_tier2(now=KR0) == ["AAPL"] and w.polled["AAPL"]["price"] == "10"



# ── M26: 주간거래(overnight) REST 폴링은 BAQ · BAY · BAA 먼저 · nxt_check 당일 재조회 ─────────────────────────────
def test_m26_overnight_poll_uses_day_exchange_codes_first():
    kis = _ExchKis({("AAPL", "BAQ"): {"last": "201.10", "tvol": "900"},
                    ("MRK", "NYS"): {"last": "101.00", "tvol": "50"}})
    w = _m7_worker(kis, [{"ticker": "AAPL", "market": "US", "exchange": "NAS"},
                         {"ticker": "MRK", "market": "US", "exchange": "NYS"},
                         {"ticker": "SPY", "market": "US", "exchange": "AMS"}])
    w.us_session = "overnight"
    w.poll_tier2(now=KR0 + 1)
    calls = {t: [c[1] for c in kis.calls if c[0] == t] for t in ("AAPL", "MRK", "SPY")}
    assert calls["AAPL"] == ["BAQ"]                                             # 주간 코드에서 바로 찾음
    assert calls["MRK"] == ["BAY", "NYS"]                                       # 주간 값 없음 → 정규장 코드 폴백
    assert calls["SPY"][:2] == ["BAA", "AMS"]                                   # 아멕스도 주간 코드 먼저
    assert w.polled["AAPL"]["price"] == "201.1" and w.us_exch["AAPL"] == "NAS"  # 캐시는 정규장 코드 그대로
    assert w.polled["MRK"]["price"] == "101" and w.us_exch["MRK"] == "NYS"
    kis.calls.clear()
    kis.rows[("AAPL", "NAS")] = {"last": "200.00", "tvol": "1000"}
    w.us_session = "regular"                                                   # 정규장은 예전처럼 정규장 코드만
    w.poll_tier2(now=KR0 + 2)
    assert [c[1] for c in kis.calls if c[0] == "AAPL"] == ["NAS"]


class _InfoKis:
    def __init__(self, clock):
        self.clock = clock
        self.calls = 0
        self.limits_ok = True

        class B:
            poll = None
        self.budget = B()

    def instrument_info(self, ticker, now=None, bucket=None):
        self.calls += 1
        now = self.clock["t"] if now is None else now
        kst = datetime.fromtimestamp(now, kq.KST)
        today = kst.strftime("%Y-%m-%d")
        out = {"ticker": ticker, "is_nxt_listed": True, "nxt_source": "kis:" + today, "is_eligible": True,
               "is_leveraged_or_inverse": False, "eligibility_reason": "stock", "errors": [],
               "upper_limit_price": None, "lower_limit_price": None, "limit_price_date": None}
        if self.limits_ok:
            out.update({"upper_limit_price": "92000", "lower_limit_price": "50000",
                        "limit_price_date": today if kst.hour >= 8 else None})
        return out


def test_m26_nxt_check_refreshes_stale_cache_with_short_cooldown():
    clock = {"t": float(KR0)}                                                  # 2026-12-15 10:00 KST
    kis = _InfoKis(clock)
    w = Worker(cfgmod.Config(shared_secret=SECRET), clock=lambda: clock["t"], kis=kis)
    t = "005930.KS"
    w.instruments[t] = {"is_nxt_listed": True, "upper_limit_price": "90000", "lower_limit_price": "48000",
                        "limit_price_date": "2026-12-14", "synced": "2026-12-14", "nxt_source": "kis:2026-12-14"}
    r = w.nxt_check(t)
    assert kis.calls == 1 and r["limit_price_date"] == "2026-12-15" and r["upper_limit_price"] == "92000"
    assert w.nxt_check(t)["limit_price_date"] == "2026-12-15" and kis.calls == 1    # 오늘 값이면 캐시
    # 오늘 synced 인데 08:00 전에 받아 상하한가 날짜가 비어 있음 → 08:00 이후 재조회, 실패면 직전 값 유지 + 짧은 쿨다운
    w.instruments[t].update({"limit_price_date": None})
    kis.limits_ok = False
    w.nxt_check(t)
    assert kis.calls == 1                                                      # 직전 조회 쿨다운 안
    clock["t"] += server.NXT_CHECK_RETRY_SEC
    r = w.nxt_check(t)
    assert kis.calls == 2 and r["upper_limit_price"] == "92000" and r["limit_price_date"] is None
    w.nxt_check(t)
    assert kis.calls == 2                                                      # 쿨다운 안
    clock["t"] += server.NXT_CHECK_RETRY_SEC
    kis.limits_ok = True
    assert w.nxt_check(t)["limit_price_date"] == "2026-12-15" and kis.calls == 3
    # 08:00 전에는 synced 가 오늘이면 상하한가 날짜가 없어도 재조회 안 함
    early = datetime(2026, 12, 16, 7, 0, tzinfo=kq.KST).timestamp()
    clock["t"] = early
    w.instruments[t].update({"synced": "2026-12-16", "limit_price_date": None})
    w.nxt_check(t)
    assert kis.calls == 3



# ── M27: WS 슬롯 미국 종목 거래소 자동 판별 → 재구독 ─────────────────────────────
class _SubWs:
    connected, reconnects = True, 0

    def __init__(self):
        self.pairs = None
        self.pushes = 0

    def set_subscriptions(self, pairs):
        self.pairs = list(pairs)
        self.pushes += 1


def test_m27_slot_us_exchange_probe_and_resubscribe():
    clock = {"t": float(KR0)}
    kis = _ExchKis({("TSM", "NYS"): {"last": "210.50", "tvol": "100"}})
    ws = _SubWs()
    w = Worker(cfgmod.Config(shared_secret=SECRET, us_realtime_verified=True), clock=lambda: clock["t"], kis=kis, ws=ws)
    w.set_watchlist([{"ticker": "TSM", "market": "US", "exchange": None, "stop_price": "150"},
                     {"ticker": "ZZZQ", "market": "US", "stop_price": "10"}])
    assert "TSM" in w.slots.slots and "ZZZQ" in w.slots.slots
    assert ("HDFSCNT0", "DNASTSM") in ws.pairs                                 # 모를 때는 NAS 로 시작
    w.poll_tier2(now=clock["t"])                                                # 회차당 1종목 판별
    w.poll_tier2(now=clock["t"])
    assert [c for c in kis.calls if c[0] == "TSM"] == [("TSM", "NAS"), ("TSM", "NYS")]
    assert w.us_exch["TSM"] == "NYS"
    assert ("HDFSCNT0", "DNYSTSM") in ws.pairs and ("HDFSCNT0", "DNASTSM") not in ws.pairs   # 즉시 재구독
    assert ("HDFSCNT0", "DNYSTSM") in w.ws_pairs()
    n = len(kis.calls)
    w.poll_tier2(now=clock["t"] + 1)                                            # 판별된 TSM 은 다시 안 함
    assert not [c for c in kis.calls[n:] if c[0] == "TSM"]
    assert w.us_exch.get("ZZZQ") is None and "ZZZQ" in w.exch_probe_tried     # 어디에도 없음 → 캐시 안 함
    n = len(kis.calls)
    w.poll_tier2(now=clock["t"] + 30)                                           # 쿨다운 안 → 재시도 없음
    assert not [c for c in kis.calls[n:] if c[0] == "ZZZQ"]
    w.poll_tier2(now=clock["t"] + 1 + server.EXCH_PROBE_RETRY_SEC)
    assert [c for c in kis.calls[n:] if c[0] == "ZZZQ"]                         # 쿨다운 뒤 다시 판별
    w.set_watchlist([{"ticker": "TSM", "market": "US", "stop_price": "150"}])  # 감시 해제 → 기록 정리
    assert "ZZZQ" not in w.exch_probe_tried


def test_m27_probe_respects_poll_budget_and_known_exchange():
    kis = _ExchKis({("JPM", "NYS"): {"last": "300", "tvol": "1"}}, extra_tokens=0)
    ws = _SubWs()
    w = Worker(cfgmod.Config(shared_secret=SECRET, us_realtime_verified=True), clock=lambda: float(KR0), kis=kis, ws=ws)
    w.set_watchlist([{"ticker": "JPM", "market": "US", "stop_price": "200"},
                     {"ticker": "SPY", "market": "US", "exchange": "AMS", "stop_price": "400"}])
    assert w.probe_slot_exchanges(now=KR0) == []                                # 토큰 없음 → 조회 0
    assert kis.calls == [] and "JPM" not in w.exch_probe_tried
    kis.budget.poll.n = 1
    assert w.probe_slot_exchanges(now=KR0) == ["JPM"]                           # SPY 는 거래소를 알아 제외
    assert kis.calls == [("JPM", "NAS")] and w.us_exch_cursor.get("JPM") == "NYS"   # 추가 조회는 토큰 없어 다음으로
    assert ("HDFSCNT0", "DAMSSPY") in ws.pairs
