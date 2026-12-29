"""실험실 화면이 쓰는 규칙 봇 자료(bots/rule_view.py · /api/bots/lab): 이름 · 색 · 비교 지수. 네트워크 없음."""
import json
import os
import re
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import bots.rule_data as R
import bots.rule_launch as LA
import bots.rule_view as RV

read = lambda *p: open(os.path.join(ROOT, *p), encoding="utf-8").read()


def test_index_in_won_and_half_and_half():
    z = dict(today="2026-12-24", px={"SPY": 120., "069500.KS": 50.}, fx=1540., hist={"SPY": [("2026-12-21", 90.), ("2026-12-22", 100.), ("2026-12-23", 110.)],
             "069500.KS": [("2026-12-22", 40.), ("2026-12-24", 44.)], "KRW=X": [("2026-12-20", 1400.), ("2026-12-23", 1540.)]})
    r = lambda L: [(d, round(v, 6)) for d, v in L]
    assert r(RV._bench(z, "rule_us_lead", "2026-12-22")) == [("2026-12-22", 0), ("2026-12-23", 21), ("2026-12-24", 32)]
    assert r(RV._bench(z, "rule_kr_small", "2026-12-22")) == [("2026-12-22", 0), ("2026-12-24", 25)]
    assert r(RV._bench(z, "rule_hybrid", "2026-12-22")) == [("2026-12-22", 0), ("2026-12-23", 10.5), ("2026-12-24", 28.5)]


def test_overview_starts_on_the_first_day(monkeypatch):
    hist = {"SPY": [("2026-12-28", 100.), ("2026-12-29", 110.)], "069500.KS": [("2026-12-28", 50.), ("2026-12-29", 55.)], "KRW=X": [("2026-12-28", 1400.)]}
    monkeypatch.setattr(RV, "_memo", {})
    monkeypatch.setattr(RV, "_today", lambda: "2026-12-29")
    monkeypatch.setattr(RV, "D", dict(prices=lambda t: {"SPY": 120., "069500.KS": 60.}, history=lambda s, n: [{"date": d, "close": c} for d, c in hist[s]], colors={}))
    monkeypatch.setitem(R.D, "fx", lambda: 1400.)
    monkeypatch.setitem(LA._s, "rec", {"date": "2026-12-29", "done": "x"})
    z = RV.overview()
    assert z["preview"] is False and [b["id"] for b in z["bots"]] == ["us-lead", "kr-small", "hybrid", "us-intraday", "kr-intraday"]
    assert {b["id"]: b["index"]["data"] for b in z["bots"]} == {k: [["2026-12-29", 20.0]] for k in LA.SLUG} and "rule_" not in json.dumps(z)
    monkeypatch.setitem(LA._s, "rec", {})
    monkeypatch.setattr(RV, "_memo", {})
    assert RV.overview()["preview"] is True


# ── 누가 볼 수 있나 ──────────────────────────────────────────────────────
@pytest.fixture()
def web(monkeypatch):
    import app as A
    who = dict(owner=False)
    monkeypatch.setattr(A, "_is_toss_owner", lambda: who["owner"])
    monkeypatch.setattr(RV, "overview", lambda: dict(ok=1))
    monkeypatch.setitem(LA._s, "rec", {})
    return A.app.test_client(), who


def test_only_the_owner_sees_it_before_the_switch(web, monkeypatch):
    c, who = web
    assert c.get("/api/bots/lab").status_code == 404
    who["owner"] = True
    r = c.get("/api/bots/lab")
    assert (r.status_code, r.headers["Cache-Control"]) == (200, "no-store") and c.get("/api/bots/lab/us-lead").status_code == 404      # 장부 상세는 없앰
    who["owner"] = False
    monkeypatch.setitem(LA._s, "rec", dict(done="2026-12-01", date="2026-12-01"))
    assert c.get("/api/bots/lab").status_code == 200


def test_rule_view_only_reads():
    src = read("bots", "rule_view.py")
    assert not re.search(r"\.commit\(|\.add\(|save_book|save_entry|paper_|AiSignal|BotPosition", src)
