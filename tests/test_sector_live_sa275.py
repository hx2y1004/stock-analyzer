"""sa-v275 홈 섹터맵 1분 갱신 · 잔고/랭킹 토스 묶음 조회 (네트워크 없음).

실행:  python -m pytest tests/test_sector_live_sa275.py -q
"""
import copy
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from asset_ver import sw_ver, ver

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for k in ("BOT_SCHEDULER", "SECTORMAP_SCHEDULER", "SCREENER_SCHEDULER", "TRENDS_SCHEDULER"):
    os.environ.setdefault(k, "0")
os.environ.setdefault("DISCLOSURES_ENABLED", "0")
os.environ.setdefault("FLASK_SECRET_KEY", "test-only-key")

import pytest

import app as A
import market.market_hours as MH
import market.sector_live as SL
import market.sector_map as SM
import services.toss_api as T

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(*p):
    with open(os.path.join(ROOT, *p), encoding="utf-8") as f:
        return f.read()


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).replace(tzinfo=None).isoformat() + "Z"


def rows_of(market, day, n=None):
    """유니버스 종목으로 만든 오늘 봉 (전일 종가 100, 현재가 101)."""
    u = SM.universe()[market]
    out = []
    for i, (t, x) in enumerate(list(u.items())[:n]):
        out.append({"ticker": t, "name": x["name"], "sector": x["sector"], "market_cap": 1e12 / (i + 1), "price": 101.0,
                    "change_pct": 1.0, "prev_close": 100.0, "volume": 1000, "date": day})
    return out


def make_snap(market, day=None, age=600, rows=None, reason="intraday"):
    day = day or str(SM._today(market))
    groups = SM.aggregate(rows or rows_of(market, day), SM.universe()["sectors"][market])
    return {"market": market, "updated_at": iso(time.time() - age), "data_date": day, "reason": reason, "groups": groups}


@pytest.fixture
def env(monkeypatch):
    """장중 · 토스 켜짐. submit 은 모아 두었다가 run() 으로 실행."""
    class E:
        jobs, calls, sleeps, fail = [], [], [], None
        px = staticmethod(lambda t: 103.0)

        def run(self):
            while self.jobs:
                f, a = self.jobs.pop(0)
                f(*a)
    e = E()
    e.jobs, e.calls, e.sleeps = [], [], []

    def get_prices(ts, timeout=None):
        e.calls.append((len(ts), timeout))
        code = e.fail(len(e.calls)) if e.fail else None
        T._PX_ERR.code = code if isinstance(code, int) else None
        return {} if code else {t: {"price": e.px(t)} for t in ts if e.px(t)}
    monkeypatch.setattr(T, "get_prices", get_prices)
    monkeypatch.setattr(T, "is_enabled", lambda: True)
    monkeypatch.setattr(T, "recent_price_calls", lambda w=1.0: 0)
    monkeypatch.setattr(SL.market_hours, "is_market_open", lambda m, now=None: True)
    monkeypatch.setattr(SL.time, "sleep", e.sleeps.append)
    monkeypatch.setitem(SL.D, "submit", lambda f, *a: e.jobs.append((f, a)))
    saved = dict(SM._MEM)
    SL._LIVE.clear(); SL._BODY.clear(); SL._WAIT.update(until=0.0, fails=0, why=None); SM._MEM.clear()
    yield e
    SL._LIVE.clear(); SL._BODY.clear(); SL._WAIT.update(until=0.0, fails=0, why=None)
    SM._MEM.clear(); SM._MEM.update(saved)
    if SL._JOB.locked():
        SL._JOB.release()


# ── 1. 1분 시세 ───────────────────────────────────────────────────────────────
def test_request_never_waits_and_next_ask_gets_new_prices(env):
    SM._MEM["US"] = make_snap("US")
    a = SL.payload("US")
    assert (a["market_open"], a["refreshing"], a["live"]) == (True, True, None)
    assert env.calls == [] and len(env.jobs) == 1                       # 요청 안에서는 토스를 부르지 않음
    b = SL.payload("US")
    assert b["refreshing"] is True and len(env.jobs) == 1               # 여러 명이 물어도 작업은 하나
    env.run()
    c = SL.payload("US")
    assert c["refreshing"] is False and env.jobs == []                  # 방금 받았으면 다시 받지 않음
    assert set(c["live"]["members"]) == set(SM.universe()["US"])
    assert all(v == [103.0, 3.0] for v in c["live"]["members"].values())
    assert SL.payload("US")["live"] is c["live"]                        # 계산 결과 재사용
    SL._LIVE["US"]["ts"] -= SL.TTL + 1
    assert SL.payload("US")["refreshing"] is True and len(env.jobs) == 1


@pytest.mark.parametrize("market,sizes", [("KR", [200, 150]), ("US", [200, 200, 169])])
def test_batches_spaced_one_second_with_short_timeout(env, market, sizes):
    SM._MEM[market] = make_snap(market)
    SL.payload(market); env.run()
    n = len(SM.universe()[market])
    assert sum(c[0] for c in env.calls) == n and len(env.calls) == -(-n // 200)
    if n == sum(sizes):
        assert [c[0] for c in env.calls] == sizes
    assert {c[1] for c in env.calls} == {3.0} and env.sleeps == [1.0] * (len(env.calls) - 1)


def test_same_numbers_as_15min_refresh_and_bot_inputs_untouched(env, monkeypatch):
    """같은 가격이면 15분 갱신(fetch_toss + aggregate)과 섹터 등락률 · 상승/하락 수가 같고, 봇이 읽는 스냅샷 · 공용 캐시는 그대로."""
    day = str(SM._today("KR")); prev = str(MH.prev_trading_day("KR", SM._today("KR")))
    rows = rows_of("KR", day)
    rows[3].update(prev_close=None, price=110.0, change_pct=10.0)       # 전일 종가 없음 → 역산(100)
    rows[4].update(date=prev, price=100.0, prev_close=90.0)             # 아직 오늘 체결 없음 → 그 가격이 전일 종가
    rows[5].update(date="2020-01-02")                                   # 거래 정지: 기준을 몰라 그대로
    rows[6].update(market_cap=None)
    base = {r["ticker"]: r for r in copy.deepcopy(rows)}
    snap = SM._MEM["KR"] = make_snap("KR", rows=rows)
    before = json.dumps(snap, sort_keys=True)
    px = {r["ticker"]: 95.0 + i % 11 for i, r in enumerate(rows)}
    px[rows[7]["ticker"]] = None                                        # 토스에 없는 종목 → 스냅샷 값 유지
    env.px = lambda t: px[t]
    cache_before = dict(T._PX_CACHE)
    SL.payload("KR"); env.run()
    live = SL.payload("KR")["live"]
    assert json.dumps(SM._MEM["KR"], sort_keys=True) == before and SM._MEM["KR"] is snap
    assert T._PX_CACHE == cache_before

    monkeypatch.setitem(SM._BASE, "KR", {"date": day, "rows": base, "full_at": 0})
    monkeypatch.setattr(T, "get_prices_cached", lambda ts, ttl=20: {t: {"price": px[t]} for t in ts if px.get(t)})
    got, _ = SM.fetch_toss("KR")
    want = SM.aggregate(got, SM.universe()["sectors"]["KR"])
    assert live["groups"] == {g["key"]: [g["change_pct"], g["advancing_count"], g["declining_count"], g["unchanged_count"]] for g in want}
    assert live["advancing_count"] == sum(g["advancing_count"] for g in want)
    by = {r["ticker"]: r for r in got}
    for t, (p, c) in live["members"].items():
        assert (p, c) == (by[t]["price"], by[t]["change_pct"]), t
    skipped = {rows[5]["ticker"], rows[7]["ticker"]}
    assert set(px) - set(live["members"]) == skipped


def test_closed_or_yesterday_snapshot_never_calls_toss(env, monkeypatch):
    SM._MEM["KR"] = make_snap("KR", day="2026-01-05")                    # 개장 직후: 아직 어제 스냅샷
    r = SL.payload("KR")
    assert (r["refreshing"], r["live"], env.jobs) == (False, None, [])
    assert SL.payload("US")["snap_updated_at"] in (None, (SM.get("US") or {}).get("updated_at"))
    SM._MEM["KR"] = make_snap("KR")
    SL.payload("KR"); env.run()
    monkeypatch.setattr(SL.market_hours, "is_market_open", lambda m, now=None: False)
    SL._LIVE["KR"]["ts"] -= 120
    r = SL.payload("KR")                                                # 마감 뒤: 새로 받지 않고 마지막 값은 보여 줌
    assert r["market_open"] is False and r["refreshing"] is False and env.jobs == [] and r["live"]
    SM._MEM["KR"] = make_snap("KR", age=0, reason="close")               # 마감 스냅샷이 더 새것 → 덧씌우지 않음
    assert SL.payload("KR")["live"] is None


def test_yesterdays_live_is_not_reused(env):
    SM._MEM["KR"] = make_snap("KR")
    SL.payload("KR"); env.run()
    SL._LIVE["KR"]["day"] = "2026-01-05"
    assert SL.payload("KR")["live"] is None


def test_failure_backs_off_and_keeps_old_values(env):
    SM._MEM["US"] = make_snap("US")
    SL.payload("US"); env.run()
    SL._LIVE["US"]["ts"] -= 100
    env.calls.clear(); env.fail = lambda n: True                        # 시간 초과
    waits = []
    for _ in range(5):
        SL._WAIT["until"] = 0
        SL.payload("US"); env.run()
        waits.append(round(SL._WAIT["until"] - time.time()))
        r = SL.payload("US")
        assert r["refreshing"] is False and r["live"] and env.jobs == []   # 쉬는 동안 더 부르지 않고 기존 값
    assert waits == [60, 120, 240, 300, 300] and len(env.calls) == 5       # 첫 묶음에서 바로 멈춤
    assert not SL._JOB.locked() and SL.status()["fails"] == 5
    env.fail = None; SL._WAIT["until"] = 0
    SL.payload("US"); env.run()
    assert SL._WAIT["fails"] == 0 and SL.status()["wait_sec"] == 0


def test_rate_limit_stops_but_bad_symbol_skips_only_that_batch(env):
    SM._MEM["US"] = make_snap("US")
    env.fail = lambda n: 429 if n == 2 else None
    SL.payload("US"); env.run()
    assert len(env.calls) == 2 and "US" not in SL._LIVE and "429" in SL.status()["why"]
    env.calls.clear(); SL._WAIT.update(until=0, fails=0)
    env.fail = lambda n: 404 if n == 2 else None
    SL.payload("US"); env.run()
    n = len(SM.universe()["US"])
    assert len(env.calls) == 3 and len(SL._LIVE["US"]["prices"]) == n - 200
    SL._LIVE.clear(); env.calls.clear(); env.fail = lambda n: 404 if n < 3 else None     # 절반도 못 받으면 버림
    SL.payload("US"); env.run()
    assert "US" not in SL._LIVE and SL._WAIT["fails"] == 1


def test_yields_to_bots_when_calls_are_crowded(env, monkeypatch):
    SM._MEM["KR"] = make_snap("KR")
    monkeypatch.setattr(T, "recent_price_calls", lambda w=1.0: SL.BUSY_CALLS)
    SL.payload("KR"); env.run()
    assert env.calls == [] and env.sleeps == [1.0, 1.0]
    assert 15 <= SL._WAIT["until"] - time.time() <= 20 and SL._WAIT["fails"] == 0
    seq = iter([9, 9, 0, 0])
    monkeypatch.setattr(T, "recent_price_calls", lambda w=1.0: next(seq))
    SL._WAIT["until"] = 0
    SL.payload("KR"); env.run()
    assert len(env.calls) == 2 and "KR" in SL._LIVE


def test_submit_error_and_job_error_release_lock(env, monkeypatch):
    SM._MEM["KR"] = make_snap("KR")

    def boom(*a, **k):
        raise RuntimeError("pool closed")
    monkeypatch.setitem(SL.D, "submit", boom)
    assert SL.payload("KR")["refreshing"] is False and not SL._JOB.locked()
    monkeypatch.setitem(SL.D, "submit", lambda f, *a: env.jobs.append((f, a)))
    monkeypatch.setattr(T, "get_prices", boom)
    SL.payload("KR"); env.run()
    assert not SL._JOB.locked() and "RuntimeError" in SL.status()["why"]


def test_route_no_store_and_error_safe(env, monkeypatch):
    SM._MEM["KR"] = make_snap("KR")
    c = A.app.test_client()
    r = c.get("/api/market/sectormap-live?market=KR")
    assert r.status_code == 200 and r.headers["Cache-Control"] == "no-store" and r.get_json()["refreshing"] is True
    monkeypatch.setattr(A.sector_live, "payload", lambda m: 1 / 0)
    r = c.get("/api/market/sectormap-live?market=KR")
    assert r.status_code == 200 and r.get_json()["live"] is None


# ── 2. 토스 클라이언트: 호출 기록 · 오류 코드 ─────────────────────────────────────────
def test_toss_records_calls_timeout_and_error_code(monkeypatch):
    seen = []

    class R:
        def __init__(self, code):
            self.status_code = code

        def raise_for_status(self):
            if self.status_code >= 400:
                raise T.requests.HTTPError("x", response=self)

        def json(self):
            return {"result": [{"symbol": "AAPL", "lastPrice": "10"}]}
    code = {"v": 200}
    monkeypatch.setattr(T, "_headers", lambda: {"a": "b"})
    monkeypatch.setattr(T, "_req", lambda m, u, **kw: seen.append(kw["timeout"]) or R(code["v"]))
    T._PX_CALLS.clear()
    assert T.get_prices(["AAPL"])["AAPL"]["price"] == 10 and T.last_price_error() is None
    code["v"] = 429
    assert T.get_prices(["AAPL"], timeout=3) == {} and T.last_price_error() == 429
    assert seen == [T._TIMEOUT, 3] and T.recent_price_calls(1.0) == 2
    T._PX_CALLS[0] -= 5
    assert T.recent_price_calls(1.0) == 1
    code["v"] = 200
    T.get_prices(["AAPL"])
    assert T.last_price_error() is None


# ── 3. 여러 종목 현재가 묶음 ──────────────────────────────────────────────────────
@pytest.fixture
def px(monkeypatch):
    class P:
        calls, naver, yahoo, code, bad = [], [], [], None, set()
    p = P(); p.calls, p.naver, p.yahoo, p.bad = [], [], [], set()

    def get_prices(ts, timeout=None):
        p.calls.append(list(ts))
        T._PX_ERR.code = p.code or (404 if p.bad & set(ts) else None)
        return {} if T._PX_ERR.code or p.code == 0 else {t: {"price": 10.0} for t in ts}

    class YT:
        def __init__(self, t):
            p.yahoo.append(t)
            self.fast_info = type("F", (), {"last_price": 30.0})()
    monkeypatch.setattr(T, "get_prices", get_prices)
    monkeypatch.setattr(T, "is_enabled", lambda: True)
    monkeypatch.setattr(A, "fetch_naver_realtime_price", lambda c: p.naver.append(c) or {"current_price": 20.0})
    monkeypatch.setattr(A.yf, "Ticker", YT)
    monkeypatch.setattr(A, "_CURRENT_PRICE_CACHE", {})
    monkeypatch.setattr(T, "_PX_CACHE", {})
    return p


KR120, US120 = [f"{i:06d}.KS" for i in range(1, 61)], [f"AA{chr(65 + i // 26)}{chr(65 + i % 26)}" for i in range(60)]


def test_many_tickers_one_toss_call(px):
    ts = KR120 + US120
    assert A._fetch_current_prices(ts + ts[:5]) == {t: 10.0 for t in ts}
    assert len(px.calls) == 1 and not px.naver and not px.yahoo
    assert A._fetch_current_prices(ts) == {t: 10.0 for t in ts} and len(px.calls) == 1      # 3초 캐시
    assert A._fetch_current_price(ts[0]) == 10.0 and len(px.calls) == 1                      # 한 종목 조회와 캐시 공유
    assert A._fetch_current_prices([]) == {}


def test_other_exchanges_go_straight_to_fallback(px):
    assert A._fetch_current_prices(["7203.T", "0700.HK", "AAPL", "BRK-B"]) == {"7203.T": 30.0, "0700.HK": 30.0, "AAPL": 10.0, "BRK-B": 10.0}
    assert px.calls == [["AAPL", "BRK-B"]]


@pytest.mark.parametrize("code", [429, 500, 0])
def test_limit_or_outage_is_not_retried(px, code):
    px.code = code
    got = A._fetch_current_prices(["005930.KS", "AAPL"])
    assert got == {"005930.KS": 20.0, "AAPL": 30.0} and len(px.calls) == 1


def test_bad_symbol_only_costs_a_few_extra_calls(px):
    ts = KR120 + US120
    px.bad = {ts[77]}
    got = A._fetch_current_prices(ts)
    lost = [t for t in ts if got[t] != 10.0]
    assert len(px.calls) <= 9 and ts[77] in lost and len(lost) <= 8 and all(got[t] in (20.0, 30.0) for t in lost)
    px.bad = set(ts); px.calls.clear(); A._CURRENT_PRICE_CACHE.clear(); T._PX_CACHE.clear()
    A._fetch_current_prices(ts)
    assert len(px.calls) <= 9


def test_same_result_as_one_by_one_when_toss_is_off_or_dead(px, monkeypatch):
    monkeypatch.setattr(T, "is_enabled", lambda: False)
    ts = ["005930.KS", "AAPL", "247540.KQ"]
    batch = A._fetch_current_prices(ts)
    A._CURRENT_PRICE_CACHE.clear()
    assert batch == {t: A._fetch_current_price(t) for t in ts} and px.calls == []
    monkeypatch.setattr(A, "fetch_naver_realtime_price", lambda c: None)
    monkeypatch.setattr(A.yf, "Ticker", lambda t: 1 / 0)
    A._CURRENT_PRICE_CACHE.clear()
    assert A._fetch_current_prices(ts) == dict.fromkeys(ts) and not A._CURRENT_PRICE_CACHE


def test_balance_ranking_review_use_batch():
    s = _read("app.py")
    assert "ex.map(lambda t: (t, _fetch_current_price(t))" not in s
    assert s.count("prices = _fetch_current_prices(tickers)") == 3


# ── 4. 화면 ───────────────────────────────────────────────────────────────────
JS = r"""
const src = require('fs').readFileSync('static/js/main.js', 'utf8');
const a = src.indexOf('async function _fetchSectorMap('), b = src.indexOf('let _sectorRetry = null;');
let _dashMarket = 'KR', _hmMode = 'today', _lastOverview = { kr_open: true, us_open: false };
const _sectorMapCache = {}; const el = { offsetParent: {} };
let paints = 0, timers = [], urls = [], live = null, snap = null, active = null, focused = 0;
const document = { hidden: false, getElementById: () => el, get activeElement() { return active; },
  querySelector: () => ({ focus: () => { focused++; } }) };
const CSS = { escape: (x) => x };
const renderSectorMap = () => { paints++; };
globalThis.setTimeout = (f, ms) => { timers.push([f, ms]); return timers.length; }; globalThis.clearTimeout = () => {};
const fetch = async (u) => { urls.push(u); const j = u.includes('-live') ? live : snap(); return { ok: true, json: async () => JSON.parse(JSON.stringify(j)) }; };
eval(src.slice(a, b).replace(/^(const|let) /gm, 'var ') + '; globalThis.go = refreshSectorLive; globalThis.full = _fetchSectorMap;');
const mk = (at, reason = 'intraday', market = 'KR') => ({ market, updated_at: at, reason, data_date: '2026-12-24', advancing_count: 1, declining_count: 1, unchanged_count: 0,
  groups: [{ key: 'semi', change_pct: 1, advancing_count: 1, declining_count: 1, unchanged_count: 0, market_cap: 500, members: [{ ticker: 'A', price: 10, change_pct: 1, market_cap: 9 }, { ticker: 'B', price: 20, change_pct: 2, market_cap: 8 }] }] });
const lv = (at, c) => ({ updated_at: at, advancing_count: 2, declining_count: 0, unchanged_count: 0, groups: { semi: [c, 2, 0, 0] }, members: { A: [11, c] } });
const T1 = '2026-12-24T05:07:00.123456Z', T2 = '2026-12-24T05:10:00Z', T3 = '2026-12-24T05:22:00.5Z', T4 = '2026-12-24T05:23:00Z';
const again = () => timers.filter((t) => t[1] === 4000).length;
(async () => {
  const o = {};
  snap = () => mk(T1); await full('KR');
  live = { snap_updated_at: T1, live: null, refreshing: true }; await go();
  o.first = [paints, again()];                                                         // 아직 값 없음 → 4초 뒤 다시
  live = { snap_updated_at: T1, live: lv(T2, 3.3), refreshing: false }; await timers.filter((t) => t[1] === 4000).pop()[0]();
  const g = _sectorMapCache.KR.groups[0];
  o.applied = [paints, again(), g.change_pct, g.advancing_count, g.market_cap, g.members.map((m) => [m.price, m.change_pct, m.market_cap]), _sectorMapCache.KR._liveAt, _sectorMapCache.KR.advancing_count];
  await go(); o.same = paints;                                                         // 같은 값이면 다시 그리지 않음
  await full('KR'); o.kept = [_sectorMapCache.KR.groups[0].change_pct, _sectorMapCache.KR._liveAt];   // 스냅샷을 다시 받아도 1분 값 유지
  active = { classList: { contains: () => true }, dataset: { key: 'semi' } };
  snap = () => mk(T3); live = { snap_updated_at: T3, live: null, refreshing: false }; urls = []; await go(); active = null;
  o.newsnap = [urls.length, paints, _sectorMapCache.KR.groups[0].change_pct, _sectorMapCache.KR._liveAt === undefined, focused];
  live = { snap_updated_at: T3, live: lv(T2, 9), refreshing: false }; await go(); o.oldlive = [paints, _sectorMapCache.KR.groups[0].change_pct];
  live = { snap_updated_at: T3, live: null, refreshing: true }; const n0 = again(); await go(3); o.maxtry = again() - n0;
  const quiet = async (f) => { urls = []; f(); await go(); return urls.length; };
  o.skip = [await quiet(() => { _hmMode = 'theme'; }), await quiet(() => { _hmMode = 'today'; document.hidden = true; }),
            await quiet(() => { document.hidden = false; el.offsetParent = null; })];
  el.offsetParent = {};
  o.after_close_intraday = await quiet(() => { _lastOverview.kr_open = false; });      // 마감 스냅샷을 기다리는 동안은 묻는다
  snap = () => mk(T4, 'close'); live = { snap_updated_at: T4, live: null, refreshing: false }; await go();
  o.after_close_final = await quiet(() => {});
  snap = () => mk(T1, 'intraday', 'US'); await full('US'); _lastOverview = { kr_open: false, us_open: true }; _dashMarket = 'US';
  live = { snap_updated_at: T1, live: null, refreshing: false }; urls = []; const p = go(); _dashMarket = 'KR'; await p; o.switched = [urls[0].slice(-2), urls.length];
  console.log(JSON.stringify(o));
})();
"""


def test_frontend_flow():
    node = shutil.which("node")
    if not node:
        pytest.skip("node 없음")
    r = subprocess.run([node, "-e", JS], capture_output=True, text=True, timeout=60, cwd=ROOT)
    assert r.returncode == 0, r.stderr[-1500:]
    o = json.loads(r.stdout.strip().splitlines()[-1])
    assert o["first"] == [0, 1]
    assert o["applied"] == [1, 1, 3.3, 2, 500, [[11, 3.3, 9], [20, 2, 8]], "2026-12-24T05:10:00Z", 2]   # 시총(칸 크기)은 그대로
    assert o["same"] == 1 and o["kept"] == [3.3, "2026-12-24T05:10:00Z"]
    assert o["newsnap"] == [2, 2, 1, True, 1] and o["oldlive"] == [2, 1]
    assert o["maxtry"] == 0 and o["skip"] == [0, 0, 0]
    assert o["after_close_intraday"] == 1 and o["after_close_final"] == 0
    assert o["switched"] == ["US", 1]


def test_static_files_and_frozen_boundary():
    js, sw = _read("static", "js", "main.js"), _read("static", "service-worker.js")
    assert "setInterval(refreshSectorLive, HM_LIVE_MS)" in js and "HM_LIVE_MS = 60000" in js
    assert ver(_read("templates", "index.html"), "main.js") >= 187 and sw_ver(sw) >= 305
    net = re.search(r"if \(([^{]*)\) \{\s*event\.respondWith\(fetch\(req\)\);\s*return;\s*\}\s*// API 경로", sw).group(1)
    assert "/api/market/sectormap-live" in net and "/api/market/indices-live" in net
    src = _read("market", "sector_live.py")
    assert "_MEM[" not in src and "get_prices_cached" not in src and "threading.Thread" not in src
    for f in ("bot_engine", "bot_scalp", "bot_trader", "bot_risk", "bot_regime_ls", "intraday_bars", "bot_intraday"):
        assert "sector_live" not in _read("bots", f + ".py"), f


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
