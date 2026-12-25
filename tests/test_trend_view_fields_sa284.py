"""sa-v284 추세 셋업 화면용 컬럼 · 상태(view_*) · pick=strong — 네트워크 없는 단위 테스트.

① 상태 전이 pre → on → 20일선 이탈에도 유지 → 50일선 이탈 broken → 5거래일 뒤 비움
② 배치가 빠져도 날마다 돌린 결과와 같음 (순수 계산 · 실제 on_batch 경로)  ③ 기존 점수 · 추세 3상태 값 불변
④ API: 새 필드 · 흑자 구분 · pick=strong 은 개수로 자르기 전에 거름  ⑤ 컬럼 추가 · 초기값 · 한국 적자 EPS
DB 를 쓰는 테스트는 인메모리 SQLite 를 쓰는 작은 Flask 앱에서 돌려 로컬 DB 를 건드리지 않는다.
실행: python -m pytest tests/test_trend_view_fields_sa284.py -q
"""
import copy
import glob
import os
import random
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from types import SimpleNamespace as N

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
for _k in ("BOT_SCHEDULER", "SECTORMAP_SCHEDULER", "SCREENER_SCHEDULER", "TRENDS_SCHEDULER"):
    os.environ.setdefault(_k, "0")
os.environ.setdefault("DISCLOSURES_ENABLED", "0")
os.environ.setdefault("FLASK_SECRET_KEY", "test-only-key")

from flask import Flask
from sqlalchemy.pool import StaticPool

import app as A
import screening.screener as SC
import screening.trend_setups as TS
import screening.trends_scanner as SCAN
from models import ScreenerSnapshot, TrendSetup, db

STATE_COLS = TS.VIEW_COLS[1:]


def bars(closes, opens=None):
    c = np.array(closes, float)
    o = np.array(opens, float) if opens is not None else c * 0.995
    idx = pd.bdate_range("2026-01-05", periods=len(c))
    return pd.DataFrame({"Open": o, "High": np.maximum(c, o) * 1.005, "Low": np.minimum(c, o) * 0.995,
                         "Close": c, "Volume": np.full(len(c), 1e6)}, index=idx)


def up(since):
    return {"trend_state": "uptrend", "trend_since": since}


def daily(df, trends, first, prev=None):
    """날마다 배치가 돈 것처럼 first 번째 봉부터 하루씩 → [(날짜, 결과)]"""
    out = []
    for i in range(first, len(df)):
        d = df.index[i].date()
        prev = {**TS.view_fields(df.iloc[:i + 1], {d: trends.get(d) or {}}, prev), "base_date": d}
        out.append((d, prev))
    return out


# ── 1) 상태 전이 ─────────────────────────────────────────────────────────────────
def scenario():
    """횡보 60일 → 상승 40일 → 20일선 아래 · 50일선 위로 쉬기 12일 → 50일선 아래로 하락 12일."""
    c = [100.0] * 60 + [100 + k for k in range(1, 41)] + [126.0] * 12 + [105.0] * 12
    df = bars(c)
    day = [x.date() for x in df.index]
    tr = {day[58]: {"trend_state": "turning_up"}, day[59]: {"trend_state": "turning_up"}}
    tr.update({day[i]: up(day[60]) for i in range(60, 100)})
    tr.update({day[i]: {"trend_state": "turning_down", "trend_since": day[60]} for i in range(100, 104)})
    return df, day, tr


def test_state_transitions():
    df, day, tr = scenario()
    res = daily(df, tr, 55)
    st = {d: r["view_state"] for d, r in res}
    by = dict(res)
    assert [st[day[i]] for i in (57, 58, 59, 60, 61)] == [None, "pre", "pre", "on", "on"]
    ma = lambda n, i: float(df["Close"].iloc[i - n + 1:i + 1].mean())
    for i in range(100, 112):                                    # 20일선 아래 · 50일선 위 → 시작일 그대로 진행 중
        assert (i > 105 or df["Close"].iloc[i] < ma(20, i)) and df["Close"].iloc[i] > ma(50, i)
        assert (st[day[i]], by[day[i]]["view_since"]) == ("on", day[60])
    assert df["Close"].iloc[112] < ma(50, 112)
    assert [st[day[i]] for i in range(112, 119)] == ["broken"] * 5 + [None] * 2      # 꺾인 날 포함 5거래일 → 제외
    b = by[day[114]]
    assert b["view_since"] == day[60] and b["view_broken_date"] == day[112]
    assert all(by[day[117]][k] is None for k in STATE_COLS) and by[day[117]]["ma50"] == ma(50, 117)
    # 진입가 = 시작 다음 거래일 시가 · 최고 수익률 = 그 뒤 고가 기준 (꺾인 뒤에는 그대로)
    entry = float(df["Open"].iloc[61])
    assert by[day[60]]["view_entry_price"] == 101.0 and by[day[60]]["view_mfe_pct"] == 0.0            # 시작 당일은 종가
    assert all(by[day[i]]["view_entry_price"] == round(entry, 4) for i in (61, 80, 111, 114))
    peak = float(df["High"].iloc[61:112].max())
    assert by[day[111]]["view_mfe_pct"] == b["view_mfe_pct"] == round((peak / entry - 1) * 100, 2)
    assert all(type(b[k]) is float for k in ("ma50", "view_entry_price", "view_mfe_pct"))              # DB · JSON 안전


def test_uptrend_below_ma50_stays_and_restart():
    df, day, tr = scenario()
    d = day[113]
    prev = {"base_date": day[111], "view_state": "on", "view_since": day[60], "view_entry_price": 1.0, "view_mfe_pct": 1.0, "view_broken_date": None}
    cut = df.iloc[:113]
    assert TS.view_fields(cut, {day[112]: up(day[110])}, prev)["view_state"] == "on"                  # 50일선 아래여도 uptrend 면 유지
    brk = {**TS.view_fields(cut, {}, prev), "base_date": day[112]}
    assert brk["view_state"] == "broken"
    again = TS.view_fields(df.iloc[:114], {d: up(day[113])}, brk)                                      # 꺾인 뒤 다시 추세 → 새로 시작
    assert (again["view_state"], again["view_since"], again["view_broken_date"]) == ("on", day[113], None)
    pre = TS.view_fields(df.iloc[:114], {d: {"trend_state": "turning_up"}}, brk)
    assert pre["view_state"] == "pre" and all(pre[k] is None for k in STATE_COLS[1:])
    on = TS.view_fields(df.iloc[:100], {day[99]: {"trend_state": "turning_up"}}, {**prev, "base_date": day[98]})
    assert on["view_state"] == "on"                                                                   # 진행 중이면 돌파 전으로 바뀌지 않음
    jump = df.iloc[:114].copy()                                                                       # 꺾인 뒤 크게 튀어도 최고 수익률은 꺾인 날까지
    jump.iloc[-1] = [200.0, 210.0, 199.0, 205.0, 1e6]
    j = TS.view_fields(jump, {}, brk)
    assert j["view_state"] == "broken" and j["view_mfe_pct"] == brk["view_mfe_pct"] < 60
    # 처음 보는 종목: 쉬는 중(turning_down)은 새로 시작할 때까지 비어 있음
    assert TS.view_fields(df.iloc[:101], {day[100]: tr[day[100]]})["view_state"] is None


def test_same_day_rerun_and_older_bars():
    df, day, tr = scenario()
    for d, r in daily(df, tr, 55):                                # 같은 날 다시 돌려도 같은 결과
        i = day.index(d)
        assert {**TS.view_fields(df.iloc[:i + 1], {d: tr.get(d) or {}}, r), "base_date": d} == r, d
    by = dict(daily(df, tr, 55))
    fixed = df.iloc[:113].copy()                                  # 꺾인 날 종가가 나중에 정정된 경우 → 되돌려 다시 판정
    fixed.iloc[-1, fixed.columns.get_loc("Close")] = 130.0
    r = TS.view_fields(fixed, {}, by[day[112]])
    assert (r["view_state"], r["view_broken_date"], r["view_since"]) == ("on", None, day[60])
    old = TS.view_fields(df.iloc[:100], {}, by[day[112]])         # 저장된 것보다 과거 일봉이면 상태는 그대로
    assert {k: old[k] for k in STATE_COLS} == {k: by[day[112]][k] for k in STATE_COLS}


def test_since_before_window_and_split():
    df, day, tr = scenario()
    r = dict(daily(df, tr, 55))[day[105]]
    cut = df.iloc[70:107]                                         # 시작일이 받은 일봉보다 앞 → 저장된 진입가 · 최고 수익률 유지
    a = TS.view_fields(cut, {}, r)
    assert a["view_since"] == day[60] and a["view_entry_price"] == r["view_entry_price"] and a["view_mfe_pct"] == r["view_mfe_pct"]
    half = df.iloc[:107].copy()                                   # 2:1 분할로 과거 일봉이 절반이 되면 진입가도 같이 절반
    half[["Open", "High", "Low", "Close"]] /= 2
    b = TS.view_fields(half, {}, r)
    assert b["view_entry_price"] == round(r["view_entry_price"] / 2, 4) and b["view_mfe_pct"] == r["view_mfe_pct"]


def test_short_history():
    df = bars([100.0] * 49)
    r = TS.view_fields(df, {}, {"base_date": df.index[-2].date(), "view_state": "on", "view_since": df.index[3].date()})
    assert r["ma50"] is None and r["view_state"] == "on"           # 50일선을 모르면 꺾였다고 하지 않는다


# ── 2) 배치 누락 ─────────────────────────────────────────────────────────────────
def test_skipped_days_equal_daily_pure():
    rnd = random.Random(284)
    seen = set()
    for _ in range(60):
        c = [100.0]
        for _ in range(139):
            c.append(c[-1] * (1 + rnd.gauss(0.001, 0.025)))
        df = bars(c)
        day = [x.date() for x in df.index]
        tr, i = {}, 60
        while i < 140:
            n, s = rnd.randint(1, 6), rnd.choice([None, None, "uptrend", "turning_up", "turning_down"])
            for k in range(i, min(140, i + n)):
                tr[day[k]] = {"trend_state": s, "trend_since": day[i] if s in ("uptrend", "turning_down") else None}
            i += n
        want = dict(daily(df, tr, 60))
        prev, i = None, 60
        while i < 140:                                            # 며칠씩 건너뛰며 그 사이 날짜별 판정을 한 번에 넘김
            d = day[i]
            prev = {**TS.view_fields(df.iloc[:i + 1], {x: t for x, t in tr.items() if x <= d}, prev), "base_date": d}
            if i > 60:
                assert prev == want[d], (d, prev, want[d])
            seen.add(prev["view_state"])
            i += rnd.randint(1, 12)
    assert seen == {None, "pre", "on", "broken"}


@contextmanager
def mini(**over):
    """인메모리 SQLite 앱 + trend_setups 의존성만 바꿨다가 되돌린다."""
    app = Flask("view284")
    app.config.update(SQLALCHEMY_DATABASE_URI="sqlite://", SQLALCHEMY_TRACK_MODIFICATIONS=False,
                      SQLALCHEMY_ENGINE_OPTIONS={"poolclass": StaticPool, "connect_args": {"check_same_thread": False}})
    db.init_app(app)
    saved, ctx = dict(TS.D), dict(TS._CTX)
    TS.D.clear()
    TS.D.update({"app": app, "db": db, "Model": TrendSetup, "Snap": ScreenerSnapshot, "universe": lambda m: [], **over})
    TS._CTX.update(ts=1e18, v={k: {"above_ma200": True, "market_return_3m": 0.0, "above_ma120": True, "ma120_dist_pct": 1.0} for k in ("kr", "us")})
    try:
        with app.app_context():
            db.create_all()
            yield app
            db.session.remove()
    finally:
        TS.D.clear()
        TS.D.update(saved)
        TS._CTX.clear()
        TS._CTX.update(ctx)


def market_bars(n=26, length=190, seed=5):
    rng = np.random.default_rng(seed)
    out = {}
    for k in range(n):
        wave = 0.012 * np.sin(np.arange(length) / 9.0 + k)       # 종목마다 엇갈리게 오르내려 상태가 골고루 나온다
        c = 50000 * np.exp(np.cumsum(wave + rng.normal(0.0005, 0.012, length)))
        out[f"{100000 + k}.KS"] = bars(c, c * (1 + rng.normal(0, 0.004, length)))
    return out


def test_on_batch_skipped_days_equal_daily():
    data = market_bars()
    day = [x.date() for x in next(iter(data.values())).index][-9:]

    def run(days):
        with mini(universe=lambda m: [(t, t) for t in data]):
            snaps = {}
            for d in days:
                assert TS.on_batch("KR", {t: x[x.index.date <= d] for t, x in data.items()}) == len(data)
                db.session.expire_all()
                snaps[d] = {r.ticker: {k: getattr(r, k) for k in TS.VIEW_COLS} for r in TrendSetup.query.all()}
            return snaps
    every, some = run(day), run([day[0], day[4], day[5], day[8]])
    for d, rows in some.items():
        assert rows == every[d], d
    states = {r["view_state"] for rows in every.values() for r in rows.values()}
    assert {"on", "broken", None} <= states and all(r["ma50"] for r in every[day[8]].values())
    moved = sum(every[day[0]][t]["view_state"] != every[day[8]][t]["view_state"] for t in data)
    assert moved >= 3                                             # 비교하는 동안 실제로 상태가 바뀐 표본


def test_only_missing_stock_is_replayed():
    """한 종목만 하루 일봉을 못 받았다가 다음 날 들어온 경우 — 다른 종목은 그대로, 그 종목만 이어 계산."""
    data, t = market_bars(n=12), "100010.KS"
    day = [x.date() for x in next(iter(data.values())).index][-3:]
    calls, orig = [], SCAN.trend_fields
    with mini(universe=lambda m: [(t, t) for t in data]):
        for i, d in enumerate(day):
            stored = TrendSetup.query.filter_by(ticker=t).first()
            stored = stored and stored.rs_rank
            got = {k: x[x.index.date <= d] for k, x in data.items() if not (i == 1 and k == t)}
            SCAN.trend_fields = lambda df, *a, **k: calls.append((df.index[-1].date(), a)) or orig(df, *a, **k)
            calls.clear()
            try:
                TS.on_batch("KR", got)
            finally:
                SCAN.trend_fields = orig
            db.session.expire_all()
            assert len(calls) == {0: 12, 1: 11, 2: 12 + 2}[i]     # 평소에는 추가 계산 없음 · 빠진 종목만 2일치
    (d1, (_, r1, _, p1)), (d2, (_, r2, _, p2)) = calls[-2:]       # 날짜순 · 직전 순위도 하루씩 이어짐
    assert (d1, d2) == (day[1], day[2]) and p1 == stored != r1 and p2 == r1


# ── 3) 기존 값 불변 ────────────────────────────────────────────────────────────────
def test_existing_values_unchanged():
    data = market_bars()
    with mini():
        before = TS.finalize("KR", TS._score_pass1("KR", data, {}, TS._CTX["v"], {}), data, {})
        after = TS.attach_view("KR", copy.deepcopy(before), data)
        assert {x["trend_state"] for x in before} >= {"uptrend", None}
        for a, b in zip(before, after):
            assert {k: b[k] for k in a} == a and set(b) - set(a) == set(TS.VIEW_COLS)
            if b["trend_state"] == "uptrend":                     # 막 시작한 종목은 기존 추세 시작일 · 진입가 · 최고 수익률과 같다
                assert (b["view_since"], b["view_entry_price"], b["view_mfe_pct"]) == (a["trend_since"], a["trend_entry_price"], a["trend_mfe_pct"])


def test_view_failure_keeps_batch():
    """화면용 계산이 실패해도 기존 확정은 저장되고, 저장돼 있던 화면용 값은 지워지지 않는다."""
    data = market_bars(n=6)
    with mini(universe=lambda m: [(t, t) for t in data]):
        TS.on_batch("KR", {t: x.iloc[:-1] for t, x in data.items()})
        TrendSetup.query.update({"view_state": "on", "ma50": 1.0})
        db.session.commit()
        saved = TS.view_fields
        TS.view_fields = lambda *a: 1 / 0
        try:
            assert TS.on_batch("KR", data) == 6
        finally:
            TS.view_fields = saved
        db.session.expire_all()
        rows = TrendSetup.query.all()
        assert all(r.base_date == data[r.ticker].index[-1].date() and r.view_state == "on" and r.ma50 == 1.0 for r in rows)


def test_fill_defense_fills_ma50_only():
    data = market_bars(n=3)
    with mini():
        for t in data:
            db.session.add(TrendSetup(ticker=t, market="KR", view_state="pre"))
        db.session.commit()
        assert TS.fill_defense("KR", data) == 3
        for r in TrendSetup.query.all():
            assert r.ma50 == float(data[r.ticker]["Close"].iloc[-50:].mean()) and r.view_state == "pre"


# ── 4) API ─────────────────────────────────────────────────────────────────────
BASE = date(2026, 12, 24)
NEW_KEYS = {"ma50", "view_state", "view_since", "view_entry_price", "view_mfe_pct", "view_broken_date", "view_new", "score_base", "profit"}


def setup_row(t, score=70, state="uptrend", rs=10.0, view="on", price=100.0, ma60=90.0, **kw):
    now = datetime.utcnow()
    f = dict(ticker=t, name=t, market="KR", price=price, change_pct=0.0, tech_score=10, total_score=score, signals="[]", sparkline="[]",
             base_date=BASE, computed_at=now - timedelta(hours=1), turnover20=5e9, ma20=95.0, ma60=ma60, ma50=92.0,
             trend_state=state, trend_days=5, rs_pct=rs, rs_rank=int(rs), view_state=view, view_since=date(2026, 12, 1) if view in ("on", "broken") else None,
             view_entry_price=80.0 if view in ("on", "broken") else None, view_mfe_pct=30.0 if view in ("on", "broken") else None)
    f.update(kw)
    return TrendSetup(**f)


def snap(t, eps):
    return ScreenerSnapshot(ticker=t, name=t, market="KR", eps=eps)


def test_item_fields_and_profit():
    with mini():
        db.session.add_all([setup_row("A.KS"), setup_row("B.KS", view="broken", view_broken_date=date(2026, 12, 23)),
                            setup_row("C.KS", view=None), setup_row("D.KS", view_since=date(2026, 12, 21)),
                            setup_row("E.KS", live_price=110.0, live_change_pct=10.0, live_at=datetime.utcnow()),
                            snap("A.KS", 1200.0), snap("B.KS", -30.0), snap("C.KS", None), snap("D.KS", 0.0)])
        db.session.commit()
        pl = TS.payload("KR")
        it = {d["ticker"]: d for d in pl["items"]}
        assert pl["pick"] == "all" and all(NEW_KEYS <= set(d) for d in it.values())
        a = it["A.KS"]
        assert (a["ma50"], a["view_state"], a["view_since"], a["view_entry_price"], a["view_mfe_pct"], a["view_broken_date"], a["view_new"]) == \
               (92.0, "on", "2026-12-01", 80.0, 30.0, None, False)
        assert (a["trend_state"], a["trend_days"], a["rs_rank"], a["ma20"], a["score_base"]) == ("uptrend", 5, 10, 95.0, 70)
        assert it["B.KS"]["view_broken_date"] == "2026-12-23" and it["D.KS"]["view_new"] is True
        assert [it[k + ".KS"]["profit"] for k in "ABCDE"] == [True, False, None, False, None]    # 흑자 · 적자 · 자료 없음 · 0 · 스냅샷 없음
        assert it["E.KS"]["view_mfe_pct"] == 37.5                 # 장중 새 고점 110 / 진입가 80


def test_view_new_boundary():
    new = lambda s, base=BASE, st="on": TS.is_view_new(N(market="KR", view_state=st, view_since=s, base_date=base))
    assert [new(date(2026, 12, x)) for x in (24, 23, 22, 21)] == [True] * 4 and not new(date(2026, 12, 18))    # 당일 ~ 3거래일
    assert new(date(2026, 12, 23), date(2026, 12, 29)) and not new(date(2026, 12, 23), date(2026, 12, 30))        # 12/25 휴장 제외
    assert not new(None) and not new(date(2026, 12, 24), st="broken") and not new(date(2026, 12, 24), st="pre")
    assert [TS.view_days("KR", date(2026, 12, x), BASE) for x in (24, 23, 18)] == [0, 1, 4] and TS.view_days("KR", None, BASE) is None


def test_score_base_is_before_bonus():
    d = TS.enrich({"ticker": "A.KS", "total_score": 62, "score_base": 62, "signals": []},
                  {"flow": {"A.KS"}, "beat": {"A.KS"}, "profit": {"A.KS": True}}, sector_of=lambda t: None)
    assert d["total_score"] == 71 and d["score_base"] == d["base_score"] == 62 and TS.is_strong(d)
    assert not TS.is_strong({**d, "score_base": 59}) and not TS.is_strong({**d, "profit": None}) and not TS.is_strong({**d, "profit": False})


def test_strong_filters_before_slicing():
    lim = TS.STATE_LIMIT
    with mini():
        for i in range(lim + 15):                                 # 순위가 앞서는 적자 · 자료 없음 · 59점 종목이 40자리를 모두 차지
            t = f"L{i:03d}.KS"
            db.session.add_all([setup_row(t, score=59 if i % 3 == 0 else 95, rs=1.0 + i / 100),
                                snap(t, {0: 10.0, 1: -10.0, 2: None}[i % 3])])
        good = [f"G{i}.KS" for i in range(8)]
        for i, t in enumerate(good):
            db.session.add_all([setup_row(t, score=60 + i, rs=50.0 + i), snap(t, 10.0)])
        # 20일선 아래에서 쉬는 중: 추세 3상태는 비었고 60일선 아래지만 화면용으로는 진행 중
        db.session.add_all([setup_row("REST.KS", score=61, state=None, ma60=105.0), snap("REST.KS", 5.0)])
        db.session.add_all([setup_row("THIN.KS", score=80, turnover20=1e8), snap("THIN.KS", 5.0)])          # 거래대금 미달
        db.session.commit()
        base = TS.payload("KR", sort="rs")
        shown = [d["ticker"] for d in base["items"]]
        assert not set(good[:4]) & set(shown) and "REST.KS" not in shown                # 모두 보기에서는 순위가 앞선 종목에 밀려 안 보임
        pl = TS.payload("KR", sort="rs", pick="strong")
        got = [d["ticker"] for d in pl["items"]]
        assert set(got) == set(good) | {"REST.KS"} and [t for t in got if t in good] == good and pl["pick"] == "strong"
        assert pl["state_counts"]["uptrend"] == 8 and pl["state_counts"]["all"] == 9 and pl["hits"] == 8
        assert {d["ticker"] for d in TS.payload("KR", state="uptrend", pick="strong")["items"]} == set(good)
        assert TS.payload("KR", sort="rs", pick="zzz")["pick"] == "all"


def test_strong_keeps_up_to_limit_per_view_state():
    lim = TS.STATE_LIMIT
    with mini():
        for i in range(lim + 5):                                  # 총점이 높은 진행 중 종목이 넘쳐도
            db.session.add_all([setup_row(f"U{i:03d}.KS", score=90), snap(f"U{i:03d}.KS", 1.0)])
        for i in range(3):                                        # 쉬는 중 · 꺾인 종목이 밀려나지 않는다
            db.session.add_all([setup_row(f"B{i}.KS", score=60, state=None, view="broken"), snap(f"B{i}.KS", 1.0)])
        db.session.commit()
        it = TS.payload("KR", pick="strong")["items"]
        assert sum(d["view_state"] == "broken" for d in it) == 3 and sum(d["view_state"] == "on" for d in it) == lim


def test_route_passes_pick():
    seen = []
    saved = TS.payload
    TS.payload = lambda m, **k: seen.append((m, k)) or {"items": []}
    try:
        c = A.app.test_client()
        for u in ("/api/screener/trend-setups?market=KR&pick=STRONG", "/api/trends/setups?market=US", "/api/trends"):
            assert c.get(u).status_code == 200
    finally:
        TS.payload = saved
    assert seen[0] == ("KR", {"state": "all", "sort": "score", "pick": "strong"}) and seen[1][1]["pick"] == "all" and seen[2] == ("ALL", {})


# ── 5) 컬럼 추가 · 초기값 · 적자 EPS · 경계 ────────────────────────────────────────────
def test_migration_adds_columns_and_backfills_once():
    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, "old.db")
        con = sqlite3.connect(path)
        con.execute("CREATE TABLE trend_setups (id INTEGER PRIMARY KEY, ticker VARCHAR(30) NOT NULL UNIQUE, market VARCHAR(4) NOT NULL, "
                    "trend_state VARCHAR(20), trend_since DATE, trend_entry_price FLOAT, trend_mfe_pct FLOAT)")
        con.executemany("INSERT INTO trend_setups (ticker, market, trend_state, trend_since, trend_entry_price, trend_mfe_pct) VALUES (?,?,?,?,?,?)",
                        [("UP.KS", "KR", "uptrend", "2026-12-01", 100.5, 12.3), ("DOWN.KS", "KR", "turning_down", "2026-11-01", 90.0, 8.0),
                         ("PRE.KS", "KR", "turning_up", None, None, None), ("NONE.KS", "KR", None, None, None, None)])
        con.commit()
        env = {**os.environ, "DATABASE_URL": "sqlite:///" + path, "PYTHONIOENCODING": "utf-8"}
        q = "SELECT ticker, view_state, view_since, view_entry_price, view_mfe_pct, ma50, view_broken_date FROM trend_setups ORDER BY id"

        def start():
            r = subprocess.run([sys.executable, "-c", "import app"], cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", timeout=120)
            assert r.returncode == 0, r.stderr[-800:]
            return r.stdout
        assert "view_* 초기값 1종목" in start()
        empty = (None,) * 6
        assert con.execute(q).fetchall() == [("UP.KS", "on", "2026-12-01", 100.5, 12.3, None, None), ("DOWN.KS", *empty), ("PRE.KS", *empty), ("NONE.KS", *empty)]
        con.execute("UPDATE trend_setups SET view_state = 'broken' WHERE ticker = 'UP.KS'")
        con.commit()
        assert "view_*" not in start()                             # 다시 시작해도 초기값을 덮어쓰지 않는다
        assert con.execute(q).fetchone()[1] == "broken"
        con.close()


def test_kr_loss_eps_is_stored():
    import yfinance as yf

    class NoNet:
        def __init__(self, *a):
            pass

        def __getattr__(self, k):
            raise RuntimeError("network blocked")
    saved, tk = dict(SC.D), yf.Ticker
    yf.Ticker = NoNet
    try:
        got = {}
        for name, integ, basis in (("loss", {"eps": -1169.0}, (None, "TTM")), ("profit", {"eps": 31809.0}, (31809.0, "TTM")),
                                   ("annual", {}, (500.0, "연간")), ("none", {}, (None, None))):
            SC.D.update(kr_integration=lambda c, v=integ: v, kr_per_basis=lambda c, v=basis: v)
            got[name] = SC.fetch_fundamentals("034220.KS")["eps"]
        assert got == {"loss": -1169.0, "profit": 31809.0, "annual": 500.0, "none": None}
        r = ScreenerSnapshot(ticker="X.KS", price=10000.0, eps=-1169.0)
        SC.derive(r)
        assert r.per is None                                       # 적자는 PER 표시 없음 (예전과 같음)
    finally:
        yf.Ticker = tk
        SC.D.clear()
        SC.D.update(saved)


def test_bots_do_not_read_view_fields():
    for p in glob.glob(os.path.join(ROOT, "bots", "*.py")) + [os.path.join(ROOT, "screening", "trends_scanner.py")]:
        with open(p, encoding="utf-8") as f:
            s = f.read()
        assert not any(k in s for k in ("view_state", "view_since", "view_entry_price", "view_mfe_pct")), p


if __name__ == "__main__":
    for _n, _f in [(k, v) for k, v in list(globals().items()) if k.startswith("test_") and callable(v)]:
        _f()
        print("✓", _n)
    print("ALL PASS")
