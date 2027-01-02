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
from asset_ver import ver

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
from test_trend_view_fields_sa284 import A, db, mini

import screening.chart_shapes as CS
import screening.screener as SC
from models import ScreenerSignal, ScreenerSnapshot

SEEDS = range(400)
NOW = datetime(2026, 12, 24)
NAMES = CS.NAME + tuple(CS.FLIP) + tuple(CS.FLIP.values()) + ("컵앤핸들",)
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


def current(*w):
    return next(iter(CS.shapes(*w)), None)


def test_near_shape_fields():
    found = {s: CS.near_shape(*walk(s)) for s in SEEDS}
    found = {s: x for s, x in found.items() if x}
    assert len(found) >= 5 and {x["go"] for x in found.values()} == {1, -1}
    for s, x in found.items():
        assert set(x) == {"name", "side", "go", "to", "line", "segs", "thin"} and x["name"] in NAMES
        assert x["go"] in (1, -1) and x["side"] in (x["go"], 0)
        C, last = walk(s)[2], len(x["line"]) - 1
        assert (C[-1] / x["to"]) ** x["go"] >= CS.NEAR * (1 - 1e-5) and x["line"][-1] == float(f"{C[-1]:.6g}")
        gs = x["segs"] + x["thin"]
        assert gs and all(0 <= g[0] <= g[2] <= last and g[1] > 0 and g[3] > 0 for g in gs), s
        assert min(g[0] for g in gs) == 12 or last == CS.BARS - 1                       # 모양 시작 12봉 앞부터
        json.dumps(x, allow_nan=False)
    H, L, C = walk(next(iter(found)))
    assert CS.near_shape(H[:50], L[:50], C[:50]) is None and CS.near_shape([], [], []) is None
    assert CS.near_shape(H, L, C[:-1] + [math.nan]) is None and CS.near_shape(H, L, C[:-1] + [None]) is None
    assert CS.near_shape(H, [0.0] * len(L), C) is None and CS.near_shape(H, L, C[1:]) is None


def test_known_shapes():
    """손으로 그린 모양: 진행 중 → 완성 → 기간 만료, 화살표 방향, 아래로 완성되는 모양."""
    pre = [(0, 130), (60, 125), (80, 100), (100, 118), (120, 100.5)]
    p = current(*path(*pre, (135, 116)))
    assert (p["name"], p["done"], p["near"]) == ("쌍바닥", False, True) and p["to"] == pytest.approx(118 * 1.005)
    assert CS.near_shape(*path(*pre, (135, 116)))["name"] == "쌍바닥"
    p = current(*path(*pre, (135, 110)))
    assert p["name"] == "쌍바닥" and not p["near"]                                       # 완성선 97% 아래
    p = current(*path(*pre, (140, 121)))
    assert p["name"] == "쌍바닥" and p["done"] and p["segs"][-1][3] == p["to"] and CS.near_shape(*path(*pre, (140, 121))) is None
    tops = [(0, 70), (60, 75), (80, 100), (100, 84), (120, 99.5), (135, 85.5)]
    p = current(*path(*tops))
    assert (p["name"], p["done"], p["near"], p["side"], p["go"]) == ("쌍봉", False, True, -1, -1) and p["to"] == pytest.approx(84 * 0.995)
    x = CS.near_shape(*path(*tops))
    assert (x["name"], x["side"], x["go"]) == ("쌍봉", -1, -1)
    p = current(*path(*tops[:-1], (135, 88)))
    assert p["name"] == "쌍봉" and not p["near"]                                         # 완성선 3% 위
    p = current(*path((0, 100), (70, 100), (78, 125), (86, 118), (90, 123)))
    assert (p["name"], p["near"]) == ("깃발", True) and p["to"] == pytest.approx(125 * 1.005)
    tri = [(0, 100), (60, 100), (70, 120), (80, 104), (90, 120), (100, 110), (110, 120), (114, 117), (116, 117.5)]
    p = current(*path(*tri))
    assert (p["name"], p["near"], p["main"]) == ("상승 삼각형", True, 0) and p["to"] == pytest.approx(120 * 1.005)
    head = [(0, 130), (50, 128), (62, 104), (72, 116), (86, 92), (100, 116.5), (112, 105), (124, 114.5)]
    p = current(*path(*head))
    assert (p["name"], p["near"], p["side"]) == ("역헤드앤숄더", True, 1) and len(p["segs"]) == 6 and p["main"] == -1
    p = current(*path(*[(i, 1e4 / v) for i, v in head]))
    assert (p["name"], p["near"], p["side"]) == ("헤드앤숄더", True, -1)
    three = [(0, 135), (50, 130), (65, 100), (80, 112), (95, 100.8), (110, 112.5), (125, 100.4), (138, 111.5)]
    names = [p["name"] for p in CS.shapes(*path(*three))]
    assert names[0] == "삼중바닥" and "쌍바닥" not in names                                 # 더 큰 모양의 일부인 쌍바닥은 뺀다
    assert CS.shapes(*path(*[(i, 1e4 / v) for i, v in three]))[0]["name"] == "삼중천장"
    cup = [(0, 70), (40, 100), (55, 84), (70, 78), (85, 83), (100, 99.5), (108, 93), (114, 98.5)]
    p = next(p for p in CS.shapes(*path(*cup)) if p["name"] == "컵앤핸들")
    assert p["near"] and p["side"] == 1
    p = current(*path((0, 100), (70, 100), (78, 78), (86, 83), (90, 79.5)))
    assert (p["name"], p["near"], p["side"]) == ("하락 깃발", True, -1)
    for s in SEEDS:                                                                      # 거의 완성된 것이 앞, 같은 이름은 하나만
        ps = CS.shapes(*walk(s))
        assert len({p["name"] for p in ps}) == len(ps) and [p["near"] for p in ps] == sorted((p["near"] for p in ps), reverse=True)
        assert (ps[0] if ps else None) == current(*walk(s))
    for pts in ([(0, 100), (50, 160), (70, 110), (85, 130), (100, 105), (115, 129), (125, 118)],
                [(0, 160), (50, 100), (70, 150), (85, 130), (100, 155), (115, 131), (125, 140)]):
        assert (current(*path(*pts)) or {}).get("name") not in ("쌍봉", "쌍바닥")      # 추세 도중의 두 봉우리·두 골


def test_big_points_only(monkeypatch):
    """안쪽의 얕은 눌림(84 · 107봉)이 있는 삼각형: 큰 고점 · 저점만 이어서 찾는다. 위아래 선을 번갈아 다섯 번 닿아야 한다."""
    tri = [(0, 88), (50, 92), (66, 105), (72, 100), (80, 113), (84, 109), (87, 110.2), (97, 104), (104, 109), (107, 108), (116, 113), (124, 106.5), (132, 112.5)]
    p = current(*path(*tri))
    assert (p["name"], p["near"], p["side"]) == ("상승 삼각형", True, 1) and p["to"] == pytest.approx(113 * 1.005)
    assert [g[0] for g in p["segs"]] == [80, 72]
    p = current(*path(*tri, (136, 116)))
    assert (p["name"], p["done"], p["side"]) == ("상승 삼각형", True, 1)
    p = current(*path(*[(i, 1e4 / v) for i, v in tri]))
    assert (p["name"], p["near"], p["side"]) == ("하락 삼각형", True, -1)
    have = {s: [(p["name"], p["c"], p["to"]) for p in CS._lines(*walk(s))] for s in SEEDS}
    monkeypatch.setattr(CS, "SWING", 99)                                                 # 큰 점만 잇기를 끈다 = sa-v292 까지의 방법
    assert current(*path(*tri)) is None
    old = {s: [(p["name"], p["c"], p["to"]) for p in CS._lines(*walk(s))] for s in SEEDS}
    assert all(set(old[s]) <= set(have[s]) for s in SEEDS) and old != have               # 전부터 찾던 모양은 그대로, 더해지기만 한다


@need_node
def test_server_and_screen_agree():
    js = r"""
global.window = {}; global.document = {}; eval(require('fs').readFileSync('static/js/pattern.js', 'utf8'));
const w = JSON.parse(require('fs').readFileSync(0, 'utf8'));
console.log(JSON.stringify(w.map(([H, L, C]) => window.ChartPattern.shapes(H, L, C))));"""
    ws = [walk(s) for s in SEEDS]
    got, kinds = _node(js, ws), set()
    for s, (w, js_all) in enumerate(zip(ws, got, strict=True)):
        for p, j in zip(CS.shapes(*w), js_all, strict=True):                              # 겹친 모양의 순서까지 같아야 한다
            kinds.add(p["name"])
            for k in ("name", "side", "go", "near", "done", "c", "end", "way", "main", "at"):
                assert p[k] == j[k], (s, k)
            assert p["to"] == pytest.approx(j["to"], rel=1e-9), s
            for a, b in zip(p["segs"] + p["thin"], j["segs"] + j["thin"], strict=True):
                assert all(math.isclose(x, y, rel_tol=1e-9) for x, y in zip(a, b, strict=True)), s
    assert len(kinds) >= 13                                                               # 한두 모양만 맞춰 본 것이 아님


@need_node
def test_name_tag_on_chart():
    """이름표: 날짜 축을 숨겨도(폭 0) 화면 안에 있고, 누르면 다음 모양 — 마우스가 올라간 이름표 선은 지우지 않는다. 다른 종목이면 첫 모양부터."""
    s = next(s for s in SEEDS if len(CS.shapes(*walk(s))) >= 3)
    names = [p["name"] for p in CS.shapes(*walk(s))]
    js = r"""
global.window = { _lastStock: { ticker: 'AAA' } }; global.document = {}; eval(require('fs').readFileSync('static/js/pattern.js', 'utf8'));
const [high, low, close] = JSON.parse(require('fs').readFileSync(0, 'utf8')), n = close.length;
const data = { dates: close.map((_, i) => i), high, low, close }, BAR = 5, PANE = 680;
function open() {
  const on = {}, live = new Set(), el = { style: {}, firstElementChild: { style: {} } };
  let tag = null, bad = 0;
  const x = (t) => PANE - (n - t) * BAR;
  const chart = { on, el, tag: () => tag, bad: () => bad, count: () => live.size, x,
    timeScale: () => ({ width: () => 0, timeToCoordinate: x, subscribeVisibleLogicalRangeChange() {} }), paneSize: () => ({ width: PANE, height: 400 }),
    addLineSeries() { const o = { setData(d) { o.d = d; }, setMarkers(m) { tag = { o, t: m[0].time, text: m[0].text }; }, priceToCoordinate: () => 200 }; live.add(o); return o; },
    removeSeries(o) { if (tag && tag.o === o || !live.delete(o)) bad++; }, chartElement: () => el,
    subscribeClick(f) { on.click = f; }, subscribeDblClick(f) { on.dbl = f; }, subscribeCrosshairMove(f) { on.move = f; } };
  window.ChartPattern.draw(chart, { LineStyle: {} }, data);
  return chart;
}
const out = { texts: [], inside: [] }, c = open(), at = () => ({ point: { x: c.x(c.tag().t), y: 200 } });
const note = () => { const t = c.tag(), h = [...t.text].reduce((a, q) => a + (q > '\u1100' ? 12 : 6.5), 0) / 2; out.texts.push(t.text); out.inside.push(c.x(t.t) - h >= 0 && c.x(t.t) + h <= PANE); };
note(); c.on.move(at()); out.cursor = [c.el.firstElementChild.style.cursor]; c.on.move({}); out.cursor.push(c.el.firstElementChild.style.cursor);
c.on.click({ point: { x: 1, y: 1 } }); note(); c.on.click(at()); note(); c.on.dbl(at()); note();
out.bad = c.bad(); out.redraw = open().tag().text; window._lastStock.ticker = 'BBB'; out.other = open().tag().text;
console.log(JSON.stringify(out));"""
    o = _node(js, walk(s))
    no = [t.split("/")[0].rsplit(" ", 1)[1] for t in o["texts"]]
    assert no == ["1", "1", "2", "3"] and [t.rsplit("  ", 1)[0][:-2] for t in o["texts"][1:]] == names[:3]
    assert all(o["inside"]) and o["bad"] == 0 and o["cursor"] == ["pointer", ""]
    assert o["redraw"] == o["texts"][3] and o["other"] == o["texts"][0]                    # 다시 그려도 고른 모양, 다른 종목이면 처음부터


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
    ups = [w for w in map(walk, SEEDS) if (CS.near_shape(*w) or {}).get("go") == 1]
    near, down = ups[:4], next(w for w in map(walk, SEEDS) if (CS.near_shape(*w) or {}).get("go") == -1)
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
    assert set(out["items"][0]["shape"]) == {"name", "side", "go", "to", "line", "segs", "thin", "gap_pct"} and "gap_pct" not in store["US"]["BBB"]
    assert [x["ticker"] for x in SC.query({"preset": "chart_shape", "market": "KR"})["items"]] == ["000001.KS"]
    assert [x["ticker"] for x in SC.query({"preset": "chart_shape", "market": "US"})["items"]] == ["BBB", "AAA", "ZERO"]
    ScreenerSnapshot.query.filter_by(ticker="ZERO").one().price = None                    # 시세가 없는 종목은 다른 프리셋처럼 목록에서 빠진다
    db.session.commit()
    assert [x["ticker"] for x in SC.query({"preset": "chart_shape", "market": "US"})["items"]] == ["BBB", "AAA"]
    assert SC.save_shapes("US", {**us, "DN1": df(down), "DN2": df(down)}) == 5                 # 아래로 완성되는 모양: 부호를 뒤집어 남은 폭 순, 골라 보기
    for t, k in (("DN1", 1.015), ("DN2", 0.99)):
        db.session.add(ScreenerSnapshot(ticker=t, name=t, market="US", price=store["US"][t]["to"] * k, market_cap=1e9))
    db.session.commit()

    def ids(**k):
        return [x["ticker"] for x in SC.query({"preset": "chart_shape", "market": "US", **k})["items"]]
    assert sorted(ids()[:2]) == ["BBB", "DN2"] and ids()[2:] == ["DN1", "AAA"]
    assert ids(shape_go="1") == ["BBB", "AAA"] and ids(shape_go="-1") == ["DN2", "DN1"] and ids(shape_go="x") == ids()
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
const B = (gap_pct, go = 1, side = go) => sigBadges({ shape: { name: '모양', gap_pct, go, side } }, 'shape').replace(/<[^>]+>/g, '|');
console.log(JSON.stringify({ ok: shapeSpark(x, 104, 40), flat: shapeSpark({ line: [5, 5, 5], segs: [[0, 5, 2, 5]], thin: [] }, 104, 40),
  one: shapeSpark({ line: [5], segs: [], thin: [[0, 5, 0, 5]] }, 104, 40), b: [B(2.13), B(0), B(-0.4), B(null), B(-2.13, -1), B(0.4, -1), B(1, 1, 0)] }));"""
    x = next(x for x in (CS.near_shape(*walk(s)) for s in SEEDS) if x and x["thin"])
    o = _node(js, x)
    assert o["b"] == ["|모양 ↑||완성까지 +2.1%|", "|모양 ↑||완성까지 0.0%|", "|모양 ↑||완성선 위|", "|모양 ↑||—|",
                      "|모양 ↓||완성까지 -2.1%|", "|모양 ↓||완성선 아래|", "|모양 ↕||완성까지 +1.0%|"]
    for k in ("ok", "flat", "one"):
        assert "NaN" not in o[k] and "Infinity" not in o[k], k
    assert set(re.findall(r'stroke="([^"]+)"', o["ok"])) == {"var(--text-soft3, #7d8ca1)", "var(--text)"} and 'opacity=".6"' in o["ok"]


@need_node
def test_levels():
    """지지 · 저항: 위아래 가까운 2개씩 · 새 고점/저점이 확인되기 전에는 그대로 · 최근 고점/저점 · 확실히 넘거나 깨야 이름이 바뀜."""
    js = r"""
global.window = {}; global.document = {}; eval(require('fs').readFileSync('static/js/level.js', 'utf8'));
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
        half = max(max(H[i], C[i - 1]) - min(L[i], C[i - 1]) for i in range(len(C) - 60, len(C))) / 2
        assert all(v > C[-1] - half for v in r["up"]) and all(v < C[-1] + half for v in r["down"])      # 종가가 선에 걸친 동안은 예전 이름 그대로
    assert sum(len(r["up"]) + len(r["down"]) for r in many) > 60
    # 여러 번 모인 저점 100 이 깨져 74 까지 내렸다가 다시 100 부근으로 올라온 모양
    was = [(0, 112)] + [(12 * i, 112 if i % 2 else 100) for i in range(1, 8)] + [(100, 74)]
    recent, still, over = _node(js, [path(*was, (110, 90), (118, 80), (130, 100.2), (142, 90), (150, 99.8)), path(*was, (126, 100.2)), path(*was, (128, 104))])
    line, top = pytest.approx(100 * 0.995), pytest.approx(112.5, abs=0.2)
    assert recent == {"up": [pytest.approx(100.2 * 1.005), top], "down": [pytest.approx(90 * 0.995), pytest.approx(80 * 0.995)]}      # 걸친 선 대신 바로 위의 최근 고점, 아래는 최근 저점 둘
    assert still == {"up": [line, top], "down": [pytest.approx(74 * 0.995)]}              # 살짝 넘은 것은 아직 저항
    assert over == {"up": [top], "down": [line, pytest.approx(74 * 0.995)]}               # 확실히 넘어야 지지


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
    assert at == sorted(at) and ver(index, "level.js") >= 2 and ver(index, "pattern.js") >= 4 and ver(index, "chart.js") >= 21
    assert "level: false, pattern: false" in chart and "function closedCount(data)" in chart and "closedCount(data);" in chart
    assert len(SC.PRESETS) == 10 and SC.PRESETS[-1]["key"] == "chart_shape" and SC.PRESETS[-1]["sort"] == "shape"
    assert "function shapeSpark(x, w, h)" in scr and "지금은 거의 완성된 모양이 없어요. 장이 끝나면 새로 찾아요." in scr
    for f in ("level.js", "pattern.js"):
        s = _read("static", "js", f).lower()
        for c in ("#3fb950", "#f85149", "#f04452", "#3182f6", "돌파 신호", "fetch("):
            assert c not in s, (f, c)
    app = _read("app.py")                                                                 # 기준이 바뀌면(VER) 저장 이름과 1회 채우기 표시도 바뀐다
    assert app.count('f"chart_shapes:v{screener.chart_shapes.VER}:{m}"') == 2 and SC.SHAPE_WARM_KEY == f"screener_warm_shapes_v{CS.VER}"
    page = _read("templates", "screener.html")
    assert re.findall(r'data-go="(-?\d)"', page) == ["0", "1", "-1"] and 'id="scShapeGo" hidden' in page
    py = _read("screening", "chart_shapes.py")
    assert re.findall(r"^(?:import|from) .*", py, re.M) == ["import math"]
    for f in ("bots/bot_engine.py", "screening/trend_setups.py", "services/trend_alerts.py", "analysis/ai_analysis.py"):   # 점수 · 알림 · 봇은 안 쓴다
        assert "chart_shape" not in _read(*f.split("/")), f
