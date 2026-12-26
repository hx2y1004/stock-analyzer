"""sa-v289 차트 '지지·저항' / '패턴' 버튼 · 스크리너 '차트 모양' 프리셋 (네트워크 없음).

실행: python -m pytest tests/test_chart_shapes_sa289.py -q
"""
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
from datetime import datetime

import pandas as pd
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
from test_trend_view_fields_sa284 import A, db, mini

import screening.chart_shapes as CS
import screening.screener as SC
from models import ScreenerSignal, ScreenerSnapshot

SEEDS = range(400)
NOW = datetime(2026, 12, 24)
need_node = pytest.mark.skipif(not shutil.which("node"), reason="node 없음")


def _read(*p):
    with open(os.path.join(ROOT, *p), encoding="utf-8") as f:
        return f.read()


def _node(js, data):
    r = subprocess.run(["node", "-e", js], input=json.dumps(data), capture_output=True, text=True, encoding="utf-8", cwd=ROOT, timeout=120)
    assert r.returncode == 0, r.stderr[-1500:]
    return json.loads(r.stdout)


def walk(seed, n=300):
    """시드 고정 무작위 일봉 → (고가, 저가, 종가)."""
    r, p, H, L, C = random.Random(seed), 100.0, [], [], []
    for _ in range(n):
        o, p = p, p * (1 + r.gauss(0.0003, 0.02))
        H.append(max(o, p) * (1 + abs(r.gauss(0, 0.008))))
        L.append(min(o, p) * (1 - abs(r.gauss(0, 0.008))))
        C.append(p)
    return H, L, C


def path(*pts):
    """[(봉, 가격)] 을 직선으로 이은 일봉 (고가 +0.5% · 저가 -0.5%)."""
    C = []
    for (a, x), (b, y) in zip(pts, pts[1:]):
        C += [x + (y - x) * i / (b - a) for i in range(b - a)]
    C.append(pts[-1][1])
    return [v * 1.005 for v in C], [v * 0.995 for v in C], C


def test_near_shape_fields():
    found = {s: CS.near_shape(*walk(s)) for s in SEEDS}
    found = {s: x for s, x in found.items() if x}
    assert len(found) >= 5
    for s, x in found.items():
        assert set(x) == {"name", "to", "line", "segs", "thin"} and x["name"] in CS.NAME + ("쌍바닥",)
        C, last = walk(s)[2], len(x["line"]) - 1
        assert C[-1] >= x["to"] * CS.NEAR * (1 - 1e-5) and x["line"][-1] == float(f"{C[-1]:.6g}")
        gs = x["segs"] + x["thin"]
        assert gs and all(0 <= g[0] <= g[2] <= last and g[1] > 0 and g[3] > 0 for g in gs), s
        assert min(g[0] for g in gs) == 12 or last == CS.BARS - 1                       # 모양 시작 12봉 앞부터
        json.dumps(x, allow_nan=False)
    H, L, C = walk(next(iter(found)))
    assert CS.near_shape(H[:50], L[:50], C[:50]) is None and CS.near_shape([], [], []) is None
    assert CS.near_shape(H, L, C[:-1] + [math.nan]) is None and CS.near_shape(H, L, C[:-1] + [None]) is None
    assert CS.near_shape(H, [0.0] * len(L), C) is None and CS.near_shape(H, L, C[1:]) is None


def test_known_shapes():
    """손으로 그린 모양: 진행 중 → 완성 → 기간 만료, 쌍봉은 목록에 안 들어간다."""
    pre = [(0, 130), (60, 125), (80, 100), (100, 118), (120, 100.5)]
    p = CS.current(*path(*pre, (135, 116)))
    assert (p["name"], p["done"], p["near"]) == ("쌍바닥", False, True) and p["to"] == pytest.approx(118 * 1.005)
    assert CS.near_shape(*path(*pre, (135, 116)))["name"] == "쌍바닥"
    p = CS.current(*path(*pre, (135, 110)))
    assert p["name"] == "쌍바닥" and not p["near"]                                       # 완성선 97% 아래
    p = CS.current(*path(*pre, (140, 121)))
    assert p["name"] == "쌍바닥" and p["done"] and p["segs"][-1][3] == p["to"] and CS.near_shape(*path(*pre, (140, 121))) is None
    tops = [(0, 70), (60, 75), (80, 100), (100, 84), (120, 99.5), (135, 85.5)]
    p = CS.current(*path(*tops))
    assert p["name"] == "쌍봉" and not p["done"] and not p["near"] and p["to"] == pytest.approx(84 * 0.995)
    p = CS.current(*path((0, 100), (70, 100), (78, 125), (86, 118), (90, 123)))
    assert (p["name"], p["near"]) == ("깃발", True) and p["to"] == pytest.approx(125 * 1.005)
    tri = [(0, 100), (60, 100), (70, 120), (80, 104), (90, 120), (100, 110), (110, 120), (114, 117), (116, 117.5)]
    p = CS.current(*path(*tri))
    assert (p["name"], p["near"], p["main"]) == ("상승 삼각형", True, 0) and p["to"] == pytest.approx(120 * 1.005)
    for pts in ([(0, 100), (50, 160), (70, 110), (85, 130), (100, 105), (115, 129), (125, 118)],
                [(0, 160), (50, 100), (70, 150), (85, 130), (100, 155), (115, 131), (125, 140)]):
        assert (CS.current(*path(*pts)) or {}).get("name") not in ("쌍봉", "쌍바닥")      # 추세 도중의 두 봉우리·두 골


@need_node
def test_server_and_screen_agree():
    js = r"""
global.window = {}; eval(require('fs').readFileSync('static/js/pattern.js', 'utf8'));
const w = JSON.parse(require('fs').readFileSync(0, 'utf8'));
console.log(JSON.stringify(w.map(([H, L, C]) => window.ChartPattern.current(H, L, C))));"""
    ws = [walk(s) for s in SEEDS]
    got, kinds = _node(js, ws), set()
    for s, (w, j) in enumerate(zip(ws, got)):
        p = CS.current(*w)
        assert (p is None) == (j is None), s
        if p is None:
            continue
        kinds.add(p["name"])
        for k in ("name", "near", "done", "c", "end", "way", "main", "at"):
            assert p[k] == j[k], (s, k)
        assert p["to"] == pytest.approx(j["to"], rel=1e-9), s
        for a, b in zip(p["segs"] + p["thin"], j["segs"] + j["thin"], strict=True):
            assert a == pytest.approx(b, rel=1e-9), s
    assert len(kinds) >= 6                                                                # 한두 모양만 맞춰 본 것이 아님


@pytest.fixture
def store(monkeypatch):
    mem = {}
    with mini() as app:
        for k, v in (("db", db), ("Model", ScreenerSnapshot), ("Signal", ScreenerSignal), ("app", app),
                     ("shape_get", lambda m: mem.get(m, {})), ("shape_put", mem.__setitem__)):
            monkeypatch.setitem(SC.D, k, v)
        yield mem


def test_preset_list(store):
    for m in ("ALL", "KR", "US"):                                                         # 첫 배치 전: 빈 목록
        out = SC.query({"preset": "chart_shape", "market": m})
        assert out["items"] == [] and out["total"] == 0 and out["preset"]["badges"] == "shape"
    near = [w for w in map(walk, SEEDS) if CS.near_shape(*w)][:4]
    flat = next(w for w in map(walk, SEEDS) if not CS.near_shape(*w))

    def df(w):
        return pd.DataFrame(dict(zip(("High", "Low", "Close"), w)))
    us = {"AAA": df(near[0]), "BBB": df(near[1]), "ZERO": df(near[2]), "NONE": df(flat), "BAD": pd.DataFrame({"Open": [1.0]}), "NUL": None}
    assert SC.save_shapes("US", us) == 3 and set(store["US"]) == {"AAA", "BBB", "ZERO"}
    assert SC.save_shapes("KR", {"000001.KS": df(near[3])}) == 1
    assert SC.save_shapes("US", {}) == 0 and len(store["US"]) == 3                        # 일봉을 못 받은 날은 직전 목록 유지
    to = {t: x["to"] for m in store.values() for t, x in m.items()}
    price = {"AAA": to["AAA"] / 1.02, "BBB": to["BBB"] * 1.01, "ZERO": 0.0, "NONE": 10.0, "000001.KS": to["000001.KS"] / 1.01}
    for t, p in price.items():
        db.session.add(ScreenerSnapshot(ticker=t, name=t, market=SC.market_of(t), price=p, market_cap=1e9))
    db.session.commit()
    out = SC.query({"preset": "chart_shape"})
    assert [x["ticker"] for x in out["items"]] == ["BBB", "000001.KS", "AAA", "ZERO"] and out["sort_by"] == "shape"
    assert [x["shape"]["gap_pct"] for x in out["items"]] == [-0.99, 1.0, 2.0, None]
    assert set(out["items"][0]["shape"]) == {"name", "to", "line", "segs", "thin", "gap_pct"} and "gap_pct" not in store["US"]["BBB"]
    assert [x["ticker"] for x in SC.query({"preset": "chart_shape", "market": "KR"})["items"]] == ["000001.KS"]
    assert [x["ticker"] for x in SC.query({"preset": "chart_shape", "market": "US"})["items"]] == ["BBB", "AAA", "ZERO"]
    ScreenerSnapshot.query.filter_by(ticker="ZERO").one().price = None                    # 시세가 없는 종목은 다른 프리셋처럼 목록에서 빠진다
    db.session.commit()
    assert [x["ticker"] for x in SC.query({"preset": "chart_shape", "market": "US"})["items"]] == ["BBB", "AAA"]
    for q in ({}, {"preset": "value"}, {"sort_by": "shape"}):                              # 다른 목록에는 모양을 붙이지 않는다
        assert all("shape" not in x for x in SC.query(q)["items"]), q
    assert "nullif" in " ".join(map(str, SC.shape_order(ScreenerSnapshot, store["US"]))).lower()


def test_batch_survives_shape_error(monkeypatch):
    calls = []

    def boom(*a):
        calls.append("shape")
        raise RuntimeError("x")
    monkeypatch.setattr(SC, "upsert_technicals", lambda *a: calls.append("tech"))
    monkeypatch.setattr(SC, "save_shapes", boom)
    monkeypatch.setattr(A.trend_setups, "on_batch", lambda *a: calls.append("trend") or 0)
    A._on_batch_features("US", {}, {})
    assert calls == ["tech", "shape", "trend"]


def test_warm_shapes_once(monkeypatch, store):
    """첫 장 마감 배치 전 1회 채우기: 40종목씩 · 표시 뒤 재다운로드 없음 · 배치 결과 우선 · 실패는 다음에 다시."""
    H, L, C = next(w for w in (walk(s, 260) for s in SEEDS) if CS.near_shape(*w))
    today = pd.Timestamp("2026-12-24")
    df = pd.DataFrame({"High": H, "Low": L, "Close": C}, index=pd.bdate_range(end=today, periods=260))
    flags, calls, waits = {}, [], []
    names = [f"T{i:03d}" for i in range(95)]
    for t in names + ["NOPRICE"]:
        db.session.add(ScreenerSnapshot(ticker=t, name=t, market="US", price=None if t == "NOPRICE" else 100.0, tech_updated_at=NOW, dc55_high=1.0, ma60=1.0))
    db.session.add(ScreenerSnapshot(ticker="000001.KS", name="k", market="KR", price=100.0, tech_updated_at=NOW, dc55_high=1.0, ma60=1.0))
    db.session.commit()

    def download(part, **k):
        calls.append((list(part), k))
        return {t: (df[["High"]] if t == "T001" else df) for t in part if t != "T000"}      # T000 다운로드 실패 · T001 못 읽는 일봉
    for k, v in (("flag_get", flags.get), ("flag_put", lambda k: flags.__setitem__(k, True)), ("download_daily", download),
                 ("bot_lock", lambda: len(waits) == 0)):
        monkeypatch.setitem(SC.D, k, v)
    monkeypatch.setattr(SC.time, "sleep", waits.append)
    monkeypatch.setattr(SC, "_open_day", lambda m: None)
    key = SC.SHAPE_WARM_KEY + ":"

    SC.warm_technicals(("US",))
    assert [len(p) for p, _ in calls] == [40, 40, 15] and sum((p for p, _ in calls), []) == names                     # 가격 없는 종목 · 다른 시장 제외
    assert all(k == {"period": "1y", "chunk": 40, "pause": 0} for _, k in calls) and waits == [10, 2, 2, 2]           # 봇 작업이 끝나기를 기다림
    assert set(store["US"]) == set(names[2:]) and store["US"]["T002"] == CS.near_shape(H, L, C) and flags[key + "US"]
    SC.warm_technicals(("US",))
    assert len(calls) == 3                                                                                            # 표시가 있으면 다시 받지 않음

    flags.clear()
    store["US"] = {"T009": {"name": "박스"}}
    SC.warm_technicals(("US",))
    assert len(calls) == 3 and flags[key + "US"] and store["US"] == {"T009": {"name": "박스"}}                        # 장 마감 배치가 먼저 채움

    def batch_first(part, **k):
        store["KR"] = {"000001.KS": {"name": "깃발"}}
        return download(part, **k)
    monkeypatch.setitem(SC.D, "download_daily", batch_first)
    SC.warm_technicals(("KR",))
    assert store["KR"] == {"000001.KS": {"name": "깃발"}} and flags[key + "KR"]                                        # 받는 동안 저장된 배치 결과 유지

    def boom(*a, **k):
        raise RuntimeError("x")
    for bad in (lambda part, **k: {}, boom):                                                                          # 못 받음 · 오류 → 표시 없이 끝, 다음 시장은 계속
        flags.clear()
        store.clear()
        monkeypatch.setitem(SC.D, "download_daily", bad)
        SC.warm_technicals(("KR", "US"))
        assert not store and key + "KR" not in flags and flags[SC.DC_WARM_KEY + ":US"] and not SC._state["warming_tech"]


def test_warm_skips_unfinished_bar():
    """장중에는 아직 안 끝난 오늘 봉을 빼고 찾는다 (차트 '패턴' 버튼과 같은 기준)."""
    H, L, C = next(w for w in (walk(s, 260) for s in SEEDS) if CS.near_shape(*w))
    day = pd.Timestamp("2026-12-24")
    df = pd.DataFrame({"High": H + [C[-1] * 3], "Low": L + [C[-1]], "Close": C + [C[-1] * 3]}, index=pd.bdate_range(end=day, periods=261))
    assert SC._shapes_of({"A": df}, day.date()) == {"A": CS.near_shape(H, L, C)}
    assert SC._shapes_of({"A": df}, pd.Timestamp("2026-12-28").date()) == SC._shapes_of({"A": df}) != {"A": CS.near_shape(H, L, C)}


@need_node
def test_spark_and_badges():
    js = r"""
const src = require('fs').readFileSync('static/js/screener.js', 'utf8');
const grab = (a, b) => { const i = src.indexOf(a); return src.slice(i, src.indexOf(b, i)); };
const esc = (x) => x, isKR = () => false;
eval((grab('  const pct =', '\n') + '\n' + grab('  const eok =', '  function sigCoverage')).replace(/const (pct|eok) =/g, 'var $1 ='));
const x = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const B = (gap_pct) => sigBadges({ shape: { name: '쌍바닥', gap_pct } }, 'shape').replace(/<[^>]+>/g, '|');
console.log(JSON.stringify({ ok: shapeSpark(x, 104, 40), flat: shapeSpark({ line: [5, 5, 5], segs: [[0, 5, 2, 5]], thin: [] }, 104, 40),
  one: shapeSpark({ line: [5], segs: [], thin: [[0, 5, 0, 5]] }, 104, 40), b: [B(2.13), B(0), B(-0.4), B(null)] }));"""
    x = next(x for x in (CS.near_shape(*walk(s)) for s in SEEDS) if x and x["thin"])
    o = _node(js, x)
    assert o["b"] == ["|쌍바닥||완성까지 +2.1%|", "|쌍바닥||완성까지 0.0%|", "|쌍바닥||완성선 위|", "|쌍바닥||—|"]
    for k in ("ok", "flat", "one"):
        assert "NaN" not in o[k] and "Infinity" not in o[k], k
    assert set(re.findall(r'stroke="(#\w+)"', o["ok"])) == {"#7d8ca1", "#f3f6fb"} and 'opacity=".6"' in o["ok"]


@need_node
def test_levels():
    """지지 · 저항: 위아래 가까운 2개씩 · 새 고점/저점이 확인되기 전에는 그대로."""
    js = r"""
global.window = {}; eval(require('fs').readFileSync('static/js/level.js', 'utf8'));
const w = JSON.parse(require('fs').readFileSync(0, 'utf8'));
console.log(JSON.stringify(w.map(([H, L, C]) => window.ChartLevel.current(H, L, C))));"""
    zig = [(0, 110)] + [(10 * i, 120 if i % 2 else 100) for i in range(1, 12)] + [(116, 110)]
    ws = [walk(s, 400) for s in range(60)]
    a, b, few, *many = _node(js, [path(*zig), path(*zig, (118, 111)), path((0, 100), (5, 101))] + ws)
    assert len(a["up"]) == len(a["down"]) == 1 and a["up"][0] == pytest.approx(120.6) and a["down"][0] == pytest.approx(99.5)
    assert a == b and few == {"up": [], "down": []}
    for (H, L, C), r in zip(ws, many):
        assert len(r["up"]) <= 2 and len(r["down"]) <= 2
        assert r["up"] == sorted(r["up"]) and r["down"] == sorted(r["down"], reverse=True)
        assert all(v > C[-1] for v in r["up"]) and all(v <= C[-1] for v in r["down"])
    assert sum(len(r["up"]) + len(r["down"]) for r in many) > 60


@need_node
def test_chart_buttons_draw_daily_only():
    """chart.js 전체 실행: 기본은 꺼짐 · 일봉에서만 그림 · 장중이면 오늘 봉을 뺀 개수를 넘긴다."""
    from test_chart_live_sa273 import STUB
    js = STUB + r"""
const btn = {}; ['level', 'pattern', 'ma'].forEach((k) => { btn[k] = mkEl(); });
document.querySelector = (s) => { const m = s.match(/data-ind="(\w+)"/); return m ? btn[m[1]] || null : null; };
const got = []; window.ChartLevel = { draw: (c, l, d, n) => got.push(['level', n]) }; window.ChartPattern = { draw: (c, l, d, n) => got.push(['pattern', n]) };
eval(require('fs').readFileSync('static/js/chart.js', 'utf8'));
const S = SAChart.state, dates = ['2026-12-22', '2026-12-23', '2026-12-24'], v = (x) => dates.map(() => x);
const show = (t, iv, at) => { NOW = Date.parse(at); currentInterval = iv; window._lastStock = { ticker: t, currency: t.endsWith('.KS') ? 'KRW' : 'USD' }; got.length = 0;
  renderCharts({ dates, open: v(1), high: v(2), low: v(1), close: v(2), volume: v(1), ma5: [], ma20: [], ma60: [], ma120: [], rsi: [], macd: [], macd_signal: [], macd_hist: [] });
  return [got.map((x) => x.join()), btn.level.hidden, btn.pattern.hidden, els.chartSettingsCount.textContent]; };
const out = { off: [S.ind.level, S.ind.pattern, show('005930.KS', '1d', '2026-12-24T18:00:00+09:00')] };
S.ind.level = S.ind.pattern = true;
out.kr_open = show('005930.KS', '1d', '2026-12-24T15:29:00+09:00'); out.kr_closed = show('005930.KS', '1d', '2026-12-24T15:30:00+09:00');
out.us_open = show('NVDA', '1d', '2026-12-24T15:59:00-05:00'); out.us_closed = show('NVDA', '1d', '2026-12-24T16:00:00-05:00');
out.next = show('NVDA', '1d', '2026-12-25T10:00:00-05:00'); out.week = show('NVDA', '1wk', '2026-12-24T18:00:00-05:00');
console.log(JSON.stringify(out));"""
    o = _node(js, {})
    n = int(o["off"][2][3])
    assert o["off"] == [False, False, [[], False, False, str(n)]]
    for k, bars in (("kr_open", 2), ("kr_closed", 3), ("us_open", 2), ("us_closed", 3), ("next", 3)):
        assert o[k] == [[f"level,{bars}", f"pattern,{bars}"], False, False, str(n + 2)], k
    assert o["week"] == [[], True, True, str(n)]                                           # 주봉: 버튼 숨김 · 안 그림 · 개수에서도 빠짐


def test_screen_parts():
    index, chart, scr = _read("templates", "index.html"), _read("static", "js", "chart.js"), _read("static", "js", "screener.js")
    for k, name in (("level", "지지·저항"), ("pattern", "패턴")):
        assert f'<button type="button" class="ind-chip" data-ind="{k}" aria-pressed="false">{name}</button>' in index
    at = [index.index(f"/static/js/{f}?v=") for f in ("level.js", "pattern.js", "chart.js")]
    assert at == sorted(at) and "level.js?v=1" in index and "pattern.js?v=2" in index and "chart.js?v=15" in index
    assert "level: false, pattern: false" in chart and "function closedCount(data)" in chart and "closedCount(data);" in chart
    assert len(SC.PRESETS) == 10 and SC.PRESETS[-1]["key"] == "chart_shape" and SC.PRESETS[-1]["sort"] == "shape"
    assert "function shapeSpark(x, w, h)" in scr and "지금은 거의 완성된 모양이 없어요. 장이 끝나면 새로 찾아요." in scr
    for f in ("level.js", "pattern.js"):
        s = _read("static", "js", f).lower()
        for c in ("#3fb950", "#f85149", "#f04452", "#3182f6", "돌파 신호", "fetch("):
            assert c not in s, (f, c)
    py = _read("screening", "chart_shapes.py")
    assert re.findall(r"^(?:import|from) .*", py, re.M) == ["import math"]
    for f in ("bots/bot_engine.py", "screening/trend_setups.py", "services/trend_alerts.py", "analysis/ai_analysis.py"):   # 점수 · 알림 · 봇은 안 쓴다
        assert "chart_shape" not in _read(*f.split("/")), f
