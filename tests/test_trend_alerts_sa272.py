"""sa-v272 추세 셋업 장 마감 알림 (services/trend_alerts.py) — 네트워크 없는 단위 테스트.

① 배지 경계값(반올림 없음 · 화면 screener.js 와 같은 규칙)  ② AiCache 스냅샷 전이 비교  ③ 보유·관심종목 매칭 · 쿨다운 → claim 순서
④ '내 알림' 기록 격리 · 4건 묶음 · 지수 120일선 문구  ⑤ 백그라운드 위임 · 구독 API · 버전
발송 테스트는 별도 인메모리 SQLite 를 쓰는 작은 Flask 앱에서 돌려 로컬 DB 를 건드리지 않는다.
실행: python -m pytest tests/test_trend_alerts_sa272.py -q
"""
import inspect
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from types import SimpleNamespace as N

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
for _k in ("BOT_SCHEDULER", "SECTORMAP_SCHEDULER", "SCREENER_SCHEDULER", "TRENDS_SCHEDULER"):
    os.environ.setdefault(_k, "0")
os.environ.setdefault("DISCLOSURES_ENABLED", "0")
os.environ.setdefault("FLASK_SECRET_KEY", "test-only-key")

from flask import Flask, has_app_context
from sqlalchemy.pool import StaticPool

import app as A
import screening.trend_setups as TS
import services.stock_alerts as SA
import services.trend_alerts as TA
from models import (Holding, Notification, PaperHolding, StockAlertLog, TrendSetup, User, UserSignalSubscription, WatchlistItem, db)

D1, D2 = date(2026, 12, 21), date(2026, 12, 22)


def _read(*p):
    with open(os.path.join(ROOT, *p), encoding="utf-8") as f:
        return f.read()


def row(t="005930.KS", price=103.0, ma20=100.0, state="uptrend", days=20, ret=5.0, mfe=6.0, rank=3, chg=1.0, d=D2, name="삼성전자", note=None):
    return N(ticker=t, name=name, price=price, ma20=ma20, trend_state=state, trend_days=days, trend_ret_pct=ret, trend_mfe_pct=mfe,
             rs_rank=rank, change_pct=chg, base_date=d, trend_note=note)


class FakeCache:
    def __init__(self):
        self.store, self.calls = {}, []

    def get(self, key, use_mem=True):
        self.calls.append(("get", key, use_mem))
        return (json.loads(self.store[key]), None) if key in self.store else None       # 실제처럼 (payload, model) 튜플

    def put(self, key, ticker, cache_type, payload, model=None, ttl_seconds=None, use_mem=True, **kw):
        self.calls.append(("put", key, use_mem, ttl_seconds, ticker, cache_type))
        self.store[key] = json.dumps(payload)

    def snap(self, market="KR"):
        return json.loads(self.store[f"trend_alert_prev:{market}"])


@contextmanager
def wired(**over):
    """trend_alerts 의존성을 가짜로 바꿨다가 되돌린다."""
    saved = dict(TA.D)
    cache = FakeCache()
    TA.D.update({"ai_cache": cache, "context_enrich": lambda m, ts, today: {"earn": {}, "caution": {}}, "market_today": lambda m: D2,
                 "regime_of": lambda m: {"above_ma120": True}, "stock_alerts": SA, **over})
    try:
        yield cache
    finally:
        TA.D.clear()
        TA.D.update(saved)


# ── 1) 배지 · 과열 경계값 ─────────────────────────────────────────────────────────
def test_badge_boundaries():
    b = TA.evaluate_badge
    assert TA.ma20_gap(row(price=102.503)) != 2.5                                  # 반올림하지 않은 값으로 비교
    assert b(row(price=102.503)) == "entry" and b(row(price=102.5)) == "warn"
    assert b(row(price=105.0)) == "entry" and b(row(price=105.01)) is None
    far = dict(price=108.0)                                                        # 20일선에서 멀면 경과일만 본다
    assert [b(row(days=x, **far)) for x in (0, 5, 6, None)] == ["entry", "entry", None, None]
    assert b(row(days=2, price=101.0)) == "warn"                                   # 꺾임 직전이 진입 적기보다 먼저
    # 최고 +15% 이상 뒤 고점 대비 -7% 이상 하락
    assert b(row(mfe=20.0, ret=11.6, days=2, **far)) == "warn"                     # 정확히 -7%
    assert b(row(mfe=20.0, ret=11.7, days=2, **far)) == "entry"
    assert b(row(mfe=14.99, ret=0.0, days=2, **far)) == "entry"                    # 최고 수익률 +15% 미만이면 해당 없음
    assert b(row(mfe=15.0, ret=6.9, days=2, **far)) == "warn"
    assert b(row(state="turning_down", price=120.0)) == "exit"
    assert b(row(state="turning_up", days=1)) is None and b(row(state=None)) is None
    assert b(row(price=None, days=6)) is None and b(row(ma20=None, days=3)) == "entry" and b(row(ma20=0, days=6)) is None


def test_close_overheated():
    h = TA.is_close_overheated
    assert (TA.EARLY_MAX, TA.PERFECT_MA20_MAX) == (TS.EARLY_MAX, TS.PERFECT_MA20_MAX) == (6.0, 10.0)
    assert not h(row(chg=6.0)) and h(row(chg=6.01))
    assert h(row(price=110.0)) and not h(row(price=109.99))
    assert not h(row(chg=None, price=None))


def test_badge_matches_screener_js():
    """화면 배지(trStatePill · trSubBadge)와 같은 판정인지 무작위 값으로 대조."""
    node = shutil.which("node")
    if not node:
        print("  (node 없음 — 건너뜀)")
        return
    js = _read("static", "js", "screener.js")
    fn = re.search(r"^  function trSubBadge\(.*?^  \}\n", js, re.S | re.M).group(0)
    helpers = "".join(re.search(r"^  const %s = .*$" % n, js, re.M).group(0) + "\n" for n in ("trMa20", "nz"))
    rnd = random.Random(272)
    rows = [row(price=round(rnd.uniform(95, 112), 3), state=rnd.choice(["uptrend", "uptrend", "turning_up", "turning_down"]),
                days=rnd.choice([None, 0, 3, 5, 6, 30]), mfe=rnd.choice([None, 3.0, 14.9, 15.0, 22.5, 40.0]),
                ret=round(rnd.uniform(-5, 40), 2)) for _ in range(600)]
    src = ("const pct = (v) => String(v), esc = (s) => s;\n" + helpers + fn +
           "const rows = JSON.parse(require('fs').readFileSync(0, 'utf8'));\n"
           "process.stdout.write(JSON.stringify(rows.map((i) => i.trend_state === 'turning_down' ? 'exit'"
           " : (trSubBadge(i).includes('꺾임 직전') ? 'warn' : trSubBadge(i).includes('진입 적기') ? 'entry' : null))));")
    with tempfile.TemporaryDirectory() as td:
        p = os.path.join(td, "b.js")
        with open(p, "w", encoding="utf-8") as f:
            f.write(src)
        body = json.dumps([{k: getattr(r, k) for k in ("price", "ma20", "trend_state", "trend_days", "trend_mfe_pct", "trend_ret_pct")} for r in rows])
        r = subprocess.run([node, p], input=body, capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert r.returncode == 0, r.stderr
    got = json.loads(r.stdout)
    assert got == [TA.evaluate_badge(x) for x in rows]
    assert {"exit", "warn", "entry", None} == set(got)                              # 네 경우가 모두 나온 표본


# ── 2) 스냅샷 전이 ─────────────────────────────────────────────────────────────
KEY = "trend_alert_prev:KR"


def test_first_run_saves_only():
    with wired() as c:
        assert TA.prepare_events("KR", [row(), row("000660.KS", state="turning_down")], D2) is None
        assert c.snap() == {"base_date": "2026-12-22", "items": {"005930.KS": "entry", "000660.KS": "exit"}, "entered": {}}
        assert c.calls == [("get", KEY, False), ("put", KEY, False, 30 * 86400, None, "trend_alert_prev")]


def test_transition_and_same_day_rerun():
    with wired() as c:
        TA.prepare_events("KR", [row(price=108.0, d=D1), row("000660.KS", price=108.0, d=D1), row("035420.KS", price=101.0, d=D1)], D1)
        assert c.snap()["items"] == {"005930.KS": None, "000660.KS": None, "035420.KS": "warn"}
        today = [row(), row("000660.KS", price=101.0, name="SK하이닉스"), row("035420.KS", price=101.0)]
        ev = TA.prepare_events("KR", today, D2)
        assert [e["ticker"] for e in ev["entries"]] == ["005930.KS"]
        assert [(e["ticker"], e["rule_type"]) for e in ev["warns"]] == [("000660.KS", "trend_warn")]       # 이미 warn 이던 종목은 제외
        assert (ev["market"], ev["base_date"], ev["below_ma120"]) == ("KR", "2026-12-22", False)
        assert json.loads(json.dumps(ev)) == ev                                                           # 순수 dict (ORM 객체 없음)
        assert c.snap()["entered"] == {"005930.KS": "2026-12-22"}
        # 같은 날 다시 · 과거 일봉으로 다시 → 발송 없음, 스냅샷 그대로
        before = c.store[KEY]
        assert TA.prepare_events("KR", [row(state="turning_down")], D2) is None
        assert TA.prepare_events("KR", [row(state="turning_down", d=D1)], D1) is None
        assert c.store[KEY] == before


def test_missing_bar_keeps_previous_badge():
    d3 = D2 + timedelta(days=1)
    with wired() as c:
        TA.prepare_events("KR", [row(price=108.0, d=D1), row("000660.KS", price=108.0, d=D1)], D1)
        # 000660 은 오늘 일봉을 못 받음(행은 어제 날짜 그대로) → 판정하지 않고 직전 배지 유지
        ev = TA.prepare_events("KR", [row(price=108.0), row("000660.KS", state="turning_down", d=D1)], D2)
        assert ev is None and c.snap()["items"] == {"005930.KS": None, "000660.KS": None} and c.snap()["base_date"] == "2026-12-22"
        ev = TA.prepare_events("KR", [row(price=108.0, d=d3), row("000660.KS", state="turning_down", d=d3)], d3)
        assert [(e["ticker"], e["rule_type"]) for e in ev["warns"]] == [("000660.KS", "trend_exit")]       # 하루 늦게라도 잡힘
        assert TA.prepare_events("KR", [row(d=D1)], d3) is None and TA.prepare_events("KR", [], None) is None


def test_entry_filters_and_order():
    asked = []

    def ctx(m, ts, today):
        asked.append((m, sorted(ts), today))
        return {"earn": {"000020.KS": -1, "000030.KS": 3}, "caution": {"000040.KS": {"유상증자"}}}

    with wired(context_enrich=ctx) as c:
        c.put(KEY, None, "trend_alert_prev", {"base_date": "2026-12-21", "items": {"000050.KS": "entry", "000100.KS": "exit"}, "entered": {}})
        rows = [row("000010.KS", rank=15), row("000011.KS", rank=16), row("000012.KS", rank=None), row("000020.KS", rank=1), row("000030.KS", rank=2),
                row("000040.KS", rank=4), row("000050.KS", rank=5), row("000060.KS", rank=6, chg=6.5), row("000070.KS", rank=7, price=112.0, days=1),
                row("000100.KS", rank=8, days=3)]
        ev = TA.prepare_events("KR", rows, D2)
    # 순위 밖 · 실적 D-3~D+1 · 이미 entry · 마감 과열은 제외, 주의 공시는 제외하지 않음, 강세 순위 순
    assert [e["ticker"] for e in ev["entries"]] == ["000040.KS", "000100.KS", "000010.KS"]
    assert ev["warns"] == []
    assert asked == [("KR", ["000010.KS", "000020.KS", "000030.KS", "000040.KS", "000100.KS"], D2)]


def test_entered_calendar_cooldown():
    def run(entered_at):
        with wired() as c:
            c.put(KEY, None, "trend_alert_prev", {"base_date": "2026-12-21", "items": {"005930.KS": None}, "entered": {"005930.KS": entered_at}})
            return TA.prepare_events("KR", [row()], D2), c.snap()["entered"]
    ev, kept = run("2026-12-17")                                                   # 달력 5일째 → 아직 막힘, 등재일 유지
    assert ev is None and kept == {"005930.KS": "2026-12-17"}
    ev, kept = run("2026-12-16")                                                   # 6일째 → 다시 알림
    assert [e["ticker"] for e in ev["entries"]] == ["005930.KS"] and kept == {"005930.KS": "2026-12-22"}


def test_below_ma120_only_when_known():
    def boom(m):
        raise RuntimeError("x")
    for reg, want in (({"above_ma120": False}, True), ({"above_ma120": None}, False), ({"above_ma120": True}, False), (None, False)):
        with wired(regime_of=lambda m, r=reg: r) as c:
            c.put(KEY, None, "trend_alert_prev", {"base_date": "2026-12-21", "items": {}, "entered": {}})
            ev = TA.prepare_events("KR", [row()], D2)
            assert ev["below_ma120"] is want
            assert ("(지수 120일선 아래 · 진입 보류 주의)" in TA.digest_text(ev)[1]) is want
    with wired(regime_of=boom):
        assert TA._below_ma120("KR") is False


# ── 문구 ──────────────────────────────────────────────────────────────────────
def test_texts():
    es = [{"ticker": f"00{i:04d}.KS", "name": f"종목{i}", "rs_rank": i} for i in range(1, 8)]
    title, body = TA.digest_text({"market": "KR", "base_date": "2026-12-22", "below_ma120": True, "entries": es, "warns": []})
    assert title == "추세 진입 적기 · 한국 7종목"
    assert body == "12/22 마감 · 강세 순 종목1 · 종목2 · 종목3 · 종목4 · 종목5 외 2종목 (지수 120일선 아래 · 진입 보류 주의)"
    title, body = TA.digest_text({"market": "US", "base_date": "2026-01-05", "below_ma120": False, "warns": [],
                                  "entries": [{"ticker": "NVDA", "name": "Nvidia", "rs_rank": 1}]})
    assert (title, body) == ("추세 진입 적기 · 미국 1종목", "1/5 마감 · 강세 순 NVDA")
    w = {"ticker": "005930.KS", "name": "삼성전자", "rule_type": "trend_warn", "price": 71000.0, "gap": 1.234, "mfe": 22.0, "dd": -0.081, "note": "x"}
    assert TA.warn_text(w, "2026-12-22") == (
        "추세 꺾임 직전 · 삼성전자 (005930)",
        "12/22 종가 71,000원 · 20일선 여유 +1.2% · 최고 +22.0% 뒤 고점 대비 -8.1% — 매도선(20일선) 또는 트레일링 이탈에 가까워요")
    x = {"ticker": "NVDA", "name": "Nvidia", "rule_type": "trend_exit", "price": 150.5, "gap": -1.3, "mfe": 3.0, "dd": None, "note": "RS 15위 밖 (#12→#18)"}
    assert TA.warn_text(x, "2026-12-22") == ("추세 이탈 임박 · Nvidia (NVDA)", "12/22 종가 $150.50 · 강세 15위 밖 (12위→18위) · 20일선 대비 -1.3%")


# ── 3) 발송 (인메모리 DB) ─────────────────────────────────────────────────────────
class FakePush:
    def __init__(self):
        self.sent = []

    def enabled(self):
        return True

    def send_to_user(self, uid, payload):
        self.sent.append((uid, payload))
        return {"sent": 1, "failed": 0, "removed": 0}


@contextmanager
def mini_db():
    ap = Flask("trend-alert-test")
    ap.config.update(SQLALCHEMY_DATABASE_URI="sqlite://", SQLALCHEMY_ENGINE_OPTIONS={"poolclass": StaticPool, "connect_args": {"check_same_thread": False}})
    db.init_app(ap)
    push, saved = FakePush(), dict(SA.D)
    deps = {"app": ap, "db": db, "Notification": Notification, "StockAlertLog": StockAlertLog, "webpush": push,
            "UserSignalSubscription": UserSignalSubscription, "Holding": Holding, "PaperHolding": PaperHolding, "WatchlistItem": WatchlistItem,
            "TrendSetup": TrendSetup}
    SA.D.update({k: deps[k] for k in ("app", "db", "Notification", "StockAlertLog", "webpush")})
    try:
        with wired(**deps):
            with ap.app_context():
                db.create_all()
            yield ap, push
    finally:
        SA.D.clear()
        SA.D.update(saved)


def _user(uid, entry=False, exit_=False, enabled=False):
    db.session.add(User(id=uid, provider="test", provider_id=f"t{uid}", name=f"u{uid}", email=""))
    db.session.add(UserSignalSubscription(user_id=uid, strategy_keys="", enabled=enabled, trend_entry_alerts=entry, trend_exit_alerts=exit_))


def _hold(M, uid, t):
    kw = {} if M is WatchlistItem else {"quantity": 1, "purchase_price": 1}
    db.session.add(M(user_id=uid, ticker=t, name=t, **kw))


def _warn(t, kind="trend_warn", name=None):
    return {"ticker": t, "name": name or t, "rule_type": kind, "price": 100.0, "ma20": 99.0, "gap": 1.0, "mfe": 3.0, "dd": None, "note": "20일선 이탈"}


def _ev(market="KR", entries=(), warns=(), base="2026-12-22", below=False):
    return {"market": market, "base_date": base, "below_ma120": below, "entries": list(entries), "warns": list(warns)}


def test_dispatch_matching_and_subscribers():
    with mini_db() as (ap, push):
        with ap.app_context():
            _user(1, entry=True, exit_=True)                  # 봇 알림(enabled)은 꺼져 있어도 추세 알림만 받음
            _user(2, entry=True)                              # 요약만
            _user(3, enabled=True)                            # 봇 알림만 켠 사용자 → 추세 알림 없음
            _user(4, exit_=True)                              # 경고를 켰지만 해당 종목 없음
            _hold(Holding, 1, "005930.KQ")                    # 접미사가 달라도 앞 6자리로 매칭
            _hold(PaperHolding, 1, "000660.ks")
            _hold(WatchlistItem, 1, "035420")
            _hold(WatchlistItem, 1, "005930.KS")              # 보유 + 관심 중복이어도 1건
            _hold(Holding, 3, "005930.KS")
            _hold(Holding, 4, "NVDA")
            db.session.commit()
        ev = _ev(entries=[{"ticker": "000100.KS", "name": "유한양행", "rs_rank": 2}],
                 warns=[_warn("005930.KS", "trend_exit"), _warn("000660.KS"), _warn("035420.KS"), _warn("051910.KS")])
        st = TA.dispatch_events(ev)
        assert (st["digest"], st["trend_exit"], st["trend_warn"], st["cooldown"], st["dup"], st["failed"]) == (2, 1, 2, 0, 0, 0)
        with ap.app_context():
            ns = [(n.user_id, n.kind, n.link, n.signal_id) for n in Notification.query.order_by(Notification.id).all()]
            assert ns == [(1, "trend_entry", "/screener?tab=trends&market=KR", None), (2, "trend_entry", "/screener?tab=trends&market=KR", None),
                          (1, "trend_exit", "/stock/005930.KS", None), (1, "trend_warn", "/stock/000660.KS", None), (1, "trend_warn", "/stock/035420.KS", None)]
            ls = {(g.user_id, g.ticker, g.rule_type, g.dedup_key) for g in StockAlertLog.query.all()}
            assert ls == {(1, "KR", "trend_entry_digest", "trend_entry:KR:2026-12-22"), (2, "KR", "trend_entry_digest", "trend_entry:KR:2026-12-22"),
                          (1, "005930.KS", "trend_exit", "trend_exit:005930.KS:2026-12-22"), (1, "000660.KS", "trend_warn", "trend_warn:000660.KS:2026-12-22"),
                          (1, "035420.KS", "trend_warn", "trend_warn:035420.KS:2026-12-22")}
        assert [(u, p["url"]) for u, p in push.sent] == [
            (1, "/screener?tab=trends&market=KR"), (2, "/screener?tab=trends&market=KR"),
            (1, "/stock/005930.KS"), (1, "/stock/000660.KS"), (1, "/stock/035420.KS")]
        assert not has_app_context()
        # 미국: 대문자 전체 일치
        with ap.app_context():
            _hold(WatchlistItem, 1, "brk-b")
            db.session.commit()
        st = TA.dispatch_events(_ev("US", warns=[_warn("BRK-B"), _warn("NVDA", "trend_exit")]))
        assert (st["trend_warn"], st["trend_exit"]) == (1, 1)
        assert push.sent[-2:][0][1]["url"] == "/stock/BRK-B" and push.sent[-1][0] == 4


def test_cooldown_before_claim_and_dedup():
    order = []
    fake = N(is_kr=SA.is_kr, fmt_px=SA.fmt_px,
             in_cooldown=lambda *a, **k: order.append(("cool", a, k)) or SA.in_cooldown(*a, **k),
             claim=lambda *a: order.append(("claim", a[1], a[2])) or SA.claim(*a))
    with mini_db() as (ap, push):
        TA.D["stock_alerts"] = fake
        with ap.app_context():
            _user(1, entry=True, exit_=True)
            _hold(Holding, 1, "005930.KS")
            db.session.commit()
        ev = _ev(entries=[{"ticker": "000100.KS", "name": "A", "rs_rank": 1}], warns=[_warn("005930.KS")])
        TA.dispatch_events(ev)
        assert order == [("claim", "KR", "trend_entry_digest"), ("cool", (1, "005930.KS", "trend_warn"), {"span": timedelta(days=5)}),
                         ("claim", "005930.KS", "trend_warn")]
        # 같은 이벤트 재실행: 요약은 dedup, 경고는 쿨다운에서 멈춰 claim 까지 안 감
        del order[:]
        st = TA.dispatch_events(ev)
        assert [o[0] for o in order] == ["claim", "cool"] and (st["dup"], st["cooldown"], st["digest"], st["trend_warn"]) == (1, 1, 0, 0)
        # 다음 날에도 같은 경고는 쿨다운, 이탈 임박은 다른 종류라 바로 발송
        st = TA.dispatch_events(_ev(base="2026-12-23", warns=[_warn("005930.KS"), _warn("005930.KS", "trend_exit")]))
        assert (st["cooldown"], st["trend_exit"]) == (1, 1)
        for days, want in ((4, 0), (6, 1)):                                          # 5일이 지나면 다시 발송
            with ap.app_context():
                StockAlertLog.query.filter_by(rule_type="trend_warn").update({"fired_at": datetime.utcnow() - timedelta(days=days)})
                db.session.commit()
            assert TA.dispatch_events(_ev(base="2026-12-28", warns=[_warn("005930.KS")]))["trend_warn"] == want


def test_bundle_at_four():
    ts = ["000010.KS", "000020.KS", "000030.KS", "000040.KS"]
    with mini_db() as (ap, push):
        with ap.app_context():
            _user(1, exit_=True)
            _user(2, exit_=True)
            for t in ts:
                _hold(Holding, 1, t)
            for t in ts[:3]:
                _hold(Holding, 2, t)
            db.session.commit()
        TA.dispatch_events(_ev(warns=[_warn(t, name=f"이름{t[4]}") for t in ts]))
        mine = [p for u, p in push.sent if u == 1]
        assert mine == [{"title": "추세 경고 4건", "body": "이름1 (000010) · 이름2 (000020) · 이름3 (000030) · 이름4 (000040)",
                         "url": "/screener?tab=trends", "tag": "trend-warn-batch"}]
        assert len([p for u, p in push.sent if u == 2]) == 3                          # 3건까지는 종목별로
        with ap.app_context():
            assert Notification.query.filter_by(user_id=1).count() == 4               # 인앱은 종목별로 남음


def test_dispatch_isolates_failures():
    class BadPush(FakePush):
        def send_to_user(self, uid, payload):
            if uid == 1:
                raise RuntimeError("push down")
            return super().send_to_user(uid, payload)

    removed = []
    with mini_db() as (ap, _):
        bad = BadPush()
        TA.D["webpush"] = bad
        with ap.app_context():
            for u in (1, 2):
                _user(u, entry=True)
            db.session.commit()
        real = db.session.remove
        db.session.remove = lambda: removed.append(has_app_context()) or real()
        try:
            st = TA.dispatch_events(_ev(entries=[{"ticker": "000100.KS", "name": "A", "rs_rank": 1}]))
        finally:
            del db.session.remove
        assert (st["digest"], st["failed"], st["push"]) == (2, 1, 1) and [u for u, _ in bad.sent] == [2]
        assert removed[0] is True                                                     # app_context 안에서 세션 정리
        TA.D["UserSignalSubscription"] = None                                         # 조회 자체가 실패해도 예외를 밖으로 내지 않음
        assert TA.dispatch_events(_ev(entries=[{"ticker": "A", "name": "A", "rs_rank": 1}]))["failed"] == 1
    src = inspect.getsource(TA.dispatch_events)
    assert "app_context()" in src and "finally:" in src and "session.remove()" in src
    assert "_send_pushes" not in _read("services", "trend_alerts.py")


# ── 4) 배치 연결 (app._on_batch_features) ─────────────────────────────────────────
def test_batch_hook(monkeypatch):
    seen, jobs = [], []
    monkeypatch.setattr(A.screener, "upsert_technicals", lambda *a: None)
    monkeypatch.setattr(A, "_BG_EXEC", N(submit=lambda fn, *a: jobs.append((fn, a))))
    out = {"v": _ev(entries=[{"ticker": "A", "name": "A", "rs_rank": 1}])}
    monkeypatch.setattr(TA, "prepare_events", lambda m, rows, base: seen.append((m, isinstance(rows, list))) or out["v"])
    with A.app.app_context():
        monkeypatch.setattr(A.trend_setups, "on_batch", lambda m, d: 0)
        A._on_batch_features("KR", {}, {})
        assert seen == [] and jobs == []                                             # 확정 0건이면 스냅샷 · 발송 모두 없음
        monkeypatch.setattr(A.trend_setups, "on_batch", lambda m, d: 5)
        A._on_batch_features("KR", {}, {})
        assert seen == [("KR", True)] and jobs == [(TA.dispatch_events, (out["v"],))]  # 발송은 백그라운드로 위임
        out["v"] = None
        A._on_batch_features("US", {}, {})
        assert len(seen) == 2 and len(jobs) == 1                                     # 보낼 내용이 없으면 위임 안 함

        def boom(*a):
            raise RuntimeError("x")
        monkeypatch.setattr(TA, "prepare_events", boom)
        A._on_batch_features("KR", {}, {})                                           # 알림 실패가 봇 배치를 멈추지 않음
    assert TA.D["context_enrich"] is TS._context and TA.D["regime_of"] is TS.regime_of and TA.D["market_today"] is TS.market_today
    assert A.bot_engine.D["on_features"] is A._on_batch_features


# ── 5) API · 마이그레이션 ─────────────────────────────────────────────────────────
@contextmanager
def _login():
    with A.app.app_context():
        u = User(provider="test", provider_id="sa272", name="t", email="")
        A.db.session.add(u)
        A.db.session.commit()
        uid = u.id
    c = A.app.test_client()
    with c.session_transaction() as s:
        s["_user_id"] = str(uid)
        s["_fresh"] = True
    try:
        yield c, uid
    finally:
        with A.app.app_context():
            for M in (StockAlertLog, Notification, UserSignalSubscription):
                M.query.filter_by(user_id=uid).delete()
            User.query.filter_by(id=uid).delete()
            A.db.session.commit()


def test_subscription_api():
    with _login() as (c, uid):
        s = c.get("/api/signal-subscription").get_json()["subscription"]              # 구독 행이 없을 때 기본값
        assert s["trend_entry_alerts"] is False and s["trend_exit_alerts"] is False
        r = c.put("/api/signal-subscription", json={"enabled": False, "strategies": [], "trend_entry_alerts": True, "trend_exit_alerts": True})
        s = r.get_json()["subscription"]
        assert r.status_code == 200 and (s["enabled"], s["strategies"], s["trend_entry_alerts"], s["trend_exit_alerts"]) == (False, [], True, True)
        s = c.put("/api/signal-subscription", json={"enabled": False, "strategies": [], "trend_exit_alerts": False}).get_json()["subscription"]
        assert (s["trend_entry_alerts"], s["trend_exit_alerts"], s["disclosure_alerts"]) == (True, False, False)       # 보낸 키만 바뀜
        s = c.get("/api/signal-subscription").get_json()["subscription"]
        assert (s["trend_entry_alerts"], s["trend_exit_alerts"], s["enabled"]) == (True, False, False)
        with A.app.app_context():
            assert UserSignalSubscription.query.filter_by(user_id=uid).one().strategy_keys == ""


def test_alert_logs_exclude_trend_rows():
    with _login() as (c, uid):
        with A.app.app_context():
            for i, (t, rt) in enumerate((("KR", "trend_entry_digest"), ("005930.KS", "trend_warn"), ("005930.KS", "trend_exit"), ("005930.KS", "target"))):
                A.db.session.add(StockAlertLog(user_id=uid, ticker=t, rule_type=rt, dedup_key=f"k{i}", title="t"))
            A.db.session.commit()
        assert [g["rule_type"] for g in c.get("/api/alerts/logs").get_json()["logs"]] == ["target"]


def test_columns_and_migration():
    from sqlalchemy import inspect as sa_inspect
    with A.app.app_context():
        cols = {c["name"] for c in sa_inspect(A.db.engine).get_columns("user_signal_subscriptions")}
    assert {"trend_entry_alerts", "trend_exit_alerts"} <= cols
    src = _read("app.py")
    assert 'for _col in ("trend_entry_alerts", "trend_exit_alerts"):' in src and "BOOLEAN DEFAULT FALSE" in src
    assert all(len(x) <= 20 for x in ("trend_entry_digest", "trend_warn", "trend_exit"))      # StockAlertLog.rule_type String(20)


# ── 6) 화면 · 버전 ──────────────────────────────────────────────────────────────
def test_notify_js_and_versions():
    js = _read("static", "js", "notify.js")
    for s in ("추세 신규 진입 적기 요약", "장 마감 · 강세 15위 이내 · 실적/과열 제외 (주식 대상 · 미국은 한국 시각 아침)",
              "보유·관심종목 추세 꺾임·이탈 경고", "장 마감 기준 20일선·트레일링 근접/이탈 (ETF 제외)"):
        assert s in js, s
    card = js[js.index("subSwitch('subDisc'"):js.index('id="pushBox"')]
    assert card.index("subTrendEntry") < card.index("subTrendExit") and "sub-dep" not in card      # 공시 카드 아래 · 마스터 스위치와 무관
    for t in ("ai_bots", "index", "portfolio", "screener", "trading"):
        h = _read("templates", f"{t}.html")
        assert "notify.js?v=18" in h and "notify.js?v=17" not in h and "style.css?v=255" in h, t
    assert "CACHE_VERSION = 'sa-v277'" in _read("static", "service-worker.js")


def test_classify_node():
    node = shutil.which("node")
    if not node:
        print("  (node 없음 — 건너뜀)")
        return
    js = _read("static", "js", "notify.js")
    parts = [re.search(r"^  const %s = .*$" % n, js, re.M).group(0) for n in ("noEmoji", "EXIT_LABELS", "NF_TABS", "TREND_KINDS")]
    parts.append(re.search(r"^  function classify\(.*?^  \}\n", js, re.S | re.M).group(0))
    items = [{"kind": "trend_entry", "title": "추세 진입 적기 · 한국 3종목", "body": "b"}, {"kind": "trend_warn", "title": "추세 꺾임 직전 · 삼성전자 (005930)", "body": "b"},
             {"kind": "trend_exit", "title": "추세 이탈 임박 · Nvidia (NVDA)", "body": "b"}, {"kind": "disclosure", "title": "[수주] A", "body": "b"}]
    src = "\n".join(parts) + f"\nprocess.stdout.write(JSON.stringify([NF_TABS.map((x) => x[0]), {json.dumps(items)}.map(classify)]));"
    r = subprocess.run([node, "-e", src], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert r.returncode == 0, r.stderr
    tabs, got = json.loads(r.stdout)
    assert "trend" in tabs
    assert [(g["cat"], g["badge"], g["title"]) for g in got] == [("trend", "진입 적기", "한국 3종목"), ("trend", "꺾임 직전", "삼성전자 (005930)"),
                                                               ("trend", "이탈 임박", "Nvidia (NVDA)"), ("disc", "수주", "A")]


if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-q"]))
