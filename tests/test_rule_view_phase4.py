"""실험실 새 화면(bots/rule_view.py · static/js/lab.js) — 손으로 만든 작은 장부로만 봄. 네트워크 없음, 메모리 SQLite.
실행: python -m pytest tests/test_rule_view_phase4.py -q
"""
import json
import os
import re
import subprocess
import sys
from datetime import datetime

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tests"))
from test_rule_data_phase2 import env  # noqa: F401
from test_rule_trader_phase3 import et, flow, go, intra, kst  # noqa: F401

import bots.rule_data as R
import bots.rule_launch as LA
import bots.rule_trader as T
import bots.rule_view as RV
import models as M

read = lambda *p: open(os.path.join(ROOT, *p), encoding="utf-8").read()
dump = lambda: sorted((t.name, str(tuple(r))) for t in M.db.metadata.sorted_tables for r in M.db.session.execute(t.select()))


@pytest.fixture()
def view(monkeypatch):
    """지금 값 · 지난 종가를 시험에서 바꿈"""
    z = dict(px={}, hist={"SPY": [("2026-12-21", 100.), ("2026-12-22", 100.), ("2026-12-23", 110.)], "069500.KS": [("2026-12-22", 50.), ("2026-12-23", 50.), ("2026-12-24", 55.)],
                          "KRW=X": [("2026-12-21", 1400.), ("2026-12-23", 1400.)]}, today="2026-12-26")
    monkeypatch.setattr(RV, "D", dict(prices=lambda L: {t: z["px"].get(t) for t in L}, history=lambda s, n: [dict(date=d, close=c) for d, c in z["hist"][s]],
                                      colors=dict.fromkeys(RV.OLD.values(), "#123456")))
    monkeypatch.setattr(RV, "_today", lambda: z["today"])
    monkeypatch.setattr(RV, "KEEP", -1)
    RV._memo.clear()
    yield z
    RV._memo.clear()


# ── 평균 매수가 ──────────────────────────────────────────────────────────
def test_average_price():
    c = {}
    assert T.paid(c, "A", "사기", 10, 100.) is None and T.paid(c, "A", "사기", 30, 200.) is None and c == {"A": [40, 175.]}
    assert T.paid(c, "A", "팔기", 15, 500.) == 175. and c == {"A": [25, 175.]}
    assert T.paid(c, "A", "팔기", 25, 500.) == 175. and c == {}
    assert T.paid(c, "B", "팔기", 5, 1.) is None and c == {}


def test_average_price_follows_the_book(flow):
    """나눠 사기 · 종목코드 변경 · 분할 · 다 판 뒤, 그리고 적기 전에 산 것"""
    key = "dry:rule_us_lead"
    flow["ready"]()
    go(flow, kst(23, 19))
    e = T.entry(key, "2026-12-22")[1]["us"]
    assert e["px"] == {"AAA": 100., "BBB": 50.}
    flow["open"] = {"AAA": 101., "BBB": 52.}
    go(flow, et(23, 9, 40))
    b = T.load_book(key, "us")
    assert {t: v[1] for t, v in b.extra["cost"].items()} == {"AAA": 101., "BBB": 52.} and all(b.extra["cost"][t][0] == b.main[t][0] for t in b.main)
    r = M.RuleSubBook.query.filter_by(bot_key=key).first()              # 적기 전에 만든 장부 → 지난 체결에서
    z = json.loads(r.holdings_json)
    del z["extra"]["cost"]
    r.holdings_json = json.dumps(z)
    M.db.session.commit()
    assert T.load_book(key, "us").extra["cost"] == b.extra["cost"]
    q = b.main["AAA"][0]
    T.do_splits(b, {"AAA": [("2026-12-24", 4.)]}, "2026-12-24", 1400.)
    assert b.extra["cost"]["AAA"] == [q * 4, 25.25]
    del b.main["AAA"]
    T.save_book(b)
    assert list(T.load_book(key, "us").extra["cost"]) == ["BBB"]


def test_ticker_change_keeps_the_average():
    b = T.new_book("small", "KR", 1e8)
    b.main, b.extra["cost"], b.extra["bought"] = {"111110.KQ": [10, 900., 1]}, {"111110.KQ": [10, 800.]}, {"111110.KQ": "2026-12-01"}
    T._moved(b, dict(sell=[], buy=[], to20={}), {"111110.KS"})
    assert b.extra["cost"] == {"111110.KS": [10, 800.]} and b.extra["bought"] == {"111110.KS": "2026-12-01"}


def test_sold_and_bought_again_the_same_day():
    b = T.new_book("lead", "US", 1e8)
    b.extra["cost"], b.extra["bought"], e = {"A": [5, 10.]}, {"A": "2026-12-01"}, dict(fills=[])
    b.log = [(1, "팔기", "A", 5, 12., "점검"), (1, "사기", "A", 3, 12., "급락")]
    T.fills(b, "2026-12-23", e)
    assert e["avg"] == {"A": 10.} and b.extra["cost"] == {"A": [3, 12.]} and b.extra["bought"]["A"] == "2026-12-23" and len(e["fills"]) == 2


# ── 화면 자료 ────────────────────────────────────────────────────────────
def test_orders_before_the_open_then_holdings(flow, view):
    flow["dip"] = ["CCC"]
    flow["ready"]()
    go(flow, kst(23, 19))
    view["today"], before = "2026-12-23", dump()
    d = RV.detail("us-lead")
    o = d["orders"][0]
    assert (o["day"], o["when"], o["note"]) == ("2026-12-23", "시가", "")
    assert [(r["ticker"], r["side"], r["cond"], r["name"]) for r in o["rows"]] == [("AAA", "buy", False, "AAA Inc"), ("BBB", "buy", False, "BBB Inc"), ("CCC", "buy", True, "CCC Inc")]
    assert o["rows"][0]["amount"] == round(o["rows"][0]["shares"] * 100 * 1400) and d["positions"] == [] == d["trades"]
    assert RV.overview()["bots"][0]["ret"] == 0. and dump() == before and not M.db.session.dirty
    flow["open"] = {"AAA": 100., "BBB": 50., "CCC": 20.}
    go(flow, et(23, 9, 40))
    real = [(f[0], f[2]) for f in T.entry("dry:rule_us_lead", "2026-12-22")[1]["us"]["fills"]]
    assert real == [(r["ticker"], r["shares"]) for r in o["rows"]]                                  # 시가가 전날 종가와 같으면 미리 본 것과 같음
    view["px"], before = {"AAA": 110., "BBB": 0, "CCC": 5000., "SPY": 121., "069500.KS": 55.}, dump()
    d = RV.detail("us-lead")
    p = {x["ticker"]: x for x in d["positions"]}
    assert p["AAA"]["price"] == 110. and p["AAA"]["avg"] == 100. and p["AAA"]["ret"] == round((1.1 / 1.001 - 1) * 100, 2) and p["AAA"]["since"] == "2026-12-23"
    assert p["BBB"]["price"] == 50. and p["CCC"]["price"] == 20.                                    # 못 받은 값 · 말이 안 되는 값이면 마지막 종가
    assert "점검" in p["AAA"]["plan"] and p["CCC"]["plan"] == "늦어도 12/31 매도"
    assert d["orders"][0]["note"] == "장 마감 뒤에 정해짐" and d["eq"] == d["cash"] + d["hold"] and [t["side"] for t in d["trades"]] == ["buy"] * 3
    b = RV.overview()["bots"][0]
    assert (b["holds"], b["trades"], b["start"], b["data"][0]) == (3, 3, "2026-12-23", ["2026-12-23", b["ret"]]) and len(b["data"]) == 1        # 시작일 = 처음 사고판 날. 0% 는 그 전날 종가
    assert b["index"]["data"] == [["2026-12-23", 21.]] and b["vs"] == round(b["ret"] - 21, 2) and dump() == before


def test_sells_show_their_profit(flow, view):
    flow["ready"]()
    go(flow, kst(23, 19))
    flow["open"] = {"AAA": 100., "BBB": 50.}
    go(flow, et(23, 9, 40))
    flow["bad"] = {"AAA"}
    go(flow, kst(24, 19))
    view["today"] = "2026-12-24"
    d = RV.detail("us-lead")
    assert d["orders"][0]["rows"][0]["side"] == "sell" and next(p for p in d["positions"] if p["ticker"] == "AAA")["plan"] == "다음 장 매도"
    flow["open"]["AAA"] = 90.
    go(flow, et(24, 9, 40))
    t = next(t for t in RV.detail("us-lead")["trades"] if t["side"] == "sell")
    assert (t["ticker"], t["ret"], t["day"]) == ("AAA", round((90 * .999 / 100 / 1.001 - 1) * 100, 2), "2026-12-24")


def test_intraday_orders(intra, view):
    view["today"] = "2026-12-23"
    o = RV.detail("us-intraday")["orders"]
    assert [(x["part"], x["rows"], x["note"]) for x in o] == [("하루 보유", [], "장중에 고름"), ("실적 급등주", [], "장중에 고름")]
    s = json.dumps(RV.detail("us-intraday"), ensure_ascii=False)
    assert "CCC" not in s and "pool" not in s                                                       # 살펴볼 종목 목록은 보이지 않음
    go(intra, et(23, 15, 47))
    go(intra, kst(24, 19))
    view["today"] = "2026-12-24"
    d = RV.detail("us-intraday")
    assert [(r["ticker"], r["side"], r["why"]) for r in d["orders"][0]["rows"]] == [("AAA", "sell", "뉴욕 10:00 매도")] and d["orders"][0]["note"] == "장중에 고름"
    assert d["positions"][0]["plan"] == "12/24 매도" and [p["name"] for p in d["parts"]] == ["하루 보유", "실적 급등주"]


def test_half_day_sell_time(intra, view):
    """실적 급등주는 반일장(12-24)이면 뉴욕 12:55, 보통 날이면 15:55 에 팖"""
    for due, day, at in (("2026-12-24", "2026-12-24", "12:55"), ("2026-12-28", "2026-12-28", "15:55")):
        b = T.load_book("dry:rule_us_intraday", "earn")
        b.main["AAA"] = [10, 100., 0]
        b.extra["due"], b.extra["cost"], b.extra["bought"] = {"AAA": due}, {"AAA": [10, 100.]}, {"AAA": "2026-12-01"}
        T.save_book(b)
        z = T.entry(b.key, "2026-12-22")[1]["earn"]
        T.save_entry(b.key, "2026-12-22", "earn", {**z, "for": day})
        M.db.session.commit()
        view["today"] = day
        o = RV.detail("us-intraday")["orders"][1]
        assert (o["day"], [(r["ticker"], r["side"], r["why"]) for r in o["rows"]]) == (day, [("AAA", "sell", f"뉴욕 {at} 매도")])


def _now(monkeypatch, at):
    monkeypatch.setattr(RV, "datetime", type("Clock", (datetime,), dict(now=staticmethod(lambda tz=None: at.astimezone(tz)))))


def test_us_times_say_new_york_and_done_rows_leave_with_the_title(intra, view, monkeypatch):
    """산 뒤 제목이 다음 날로 넘어가면 오늘 산 줄은 빠지고 보유 · 매매 이력에만. 장부의 글자는 그대로"""
    go(intra, et(23, 15, 47))
    view["today"] = "2026-12-23"
    _now(monkeypatch, et(23, 15, 50))
    d, e = RV.detail("us-intraday"), T.entry("dry:rule_us_intraday", "2026-12-22")[1]["day"]
    o = d["orders"][0]
    assert e["status"] == "done" and e["fills"][0][4] == "375분째 점수"
    assert (o["day"], o["note"]) == ("2026-12-24", "장중에 고름") and [(r["side"], r["why"], r.get("done")) for r in o["rows"]] == [("sell", "뉴욕 10:00 매도", None)]
    assert [p["ticker"] for p in d["positions"]] == ["AAA"] and [(t["day"], t["side"], t["why"]) for t in d["trades"]] == [("2026-12-23", "buy", "뉴욕 오후 3시 45분 점수")]


def test_korean_times_and_done_rows_while_still_buying(intra, view, monkeypatch):
    go(intra, kst(24, 13, 2))
    view["today"] = "2026-12-24"
    _now(monkeypatch, kst(24, 13, 5))
    o = RV.detail("kr-intraday")["orders"][0]                                                       # 아직 더 고를 수 있으면 오늘 제목 아래에 체결로
    assert (o["day"], o["note"]) == ("2026-12-24", "") and [(r["side"], r["why"], r["done"]) for r in o["rows"]] == [("buy", "오후 1시 점수", True)]
    go(intra, kst(24, 15, 12))
    d = RV.detail("kr-intraday")
    assert d["orders"][0]["day"] == "2026-12-28" and [(r["side"], r["why"]) for r in d["orders"][0]["rows"]] == [("sell", "9:30 매도")]
    assert [t["why"] for t in d["trades"]] == ["오후 1시 점수"]


def test_reason_text():
    assert RV._why("KR", "370분째 점수") == "오후 3시 10분 점수" and RV._why("US", "실적 발표 뒤 급등") == "실적 발표 뒤 급등" and RV._why("US", "5일선 위 · 5일 지남") == "5일선 위 · 5일 지남"


# ── 지수 · 배지 · 월별 ───────────────────────────────────────────────────
def test_series_joins_two_parts():
    b = lambda m: T.new_book("lead" if m == "US" else "small", m, 5e7)
    rows = [("2026-12-22", dict(us=dict(eq=5e7))), ("2026-12-23", dict(us=dict(eq=6e7), kr=dict(eq=5e7))), ("2026-12-24", dict(kr=dict(eq=4e7), us=dict(eq=None)))]
    assert RV._series(rows, dict(us=b("US"), kr=b("KR")), 9e7, "2026-12-26") == [("2026-12-22", 1e8), ("2026-12-23", 1.1e8), ("2026-12-24", 1e8), ("2026-12-26", 9e7)]
    assert RV._series(rows, dict(us=b("US"), kr=b("KR")), 9e7, "2026-12-24")[-1] == ("2026-12-24", 9e7)        # 오늘 줄이 있으면 지금 값으로
    assert RV._series(rows[:1], dict(us=b("US"), kr=b("KR")), 1e8, "2026-12-22") == [("2026-12-22", 1e8)] and RV._series([], {}, 1e8, "2026-12-22") == []


def test_index_in_won_and_half_and_half():
    z = dict(today="2026-12-24", px={"SPY": 120., "069500.KS": 50.}, fx=1540., hist={"SPY": [("2026-12-21", 90.), ("2026-12-22", 100.), ("2026-12-23", 110.)],
             "069500.KS": [("2026-12-22", 40.), ("2026-12-24", 44.)], "KRW=X": [("2026-12-20", 1400.), ("2026-12-23", 1540.)]})
    r = lambda L: [(d, round(v, 6)) for d, v in L]
    assert r(RV._bench(z, "rule_us_lead", "2026-12-22")) == [("2026-12-22", 0), ("2026-12-23", 21), ("2026-12-24", 32)]
    assert r(RV._bench(z, "rule_kr_small", "2026-12-22")) == [("2026-12-22", 0), ("2026-12-24", 25)]
    assert r(RV._bench(z, "rule_hybrid", "2026-12-22")) == [("2026-12-22", 0), ("2026-12-23", 10.5), ("2026-12-24", 28.5)]


def test_badge_table():
    z = lambda today, fx=1400.: dict(today=today, fx=fx, hist={"KRW=X": [("2026-12-20", 1400.)]})
    f = lambda key, ret, today, **k: RV._badge(key, ret, "2026-12-31", "2027-01-01", z(today, **k))
    d89, d90, d180, d365 = "2027-03-31", "2027-04-01", "2027-06-30", "2028-01-01"
    assert f("rule_us_lead", -50, d89) is None and f("rule_kr_intraday", -50, d89) is None
    assert f("rule_us_lead", -19.1, d90) == "경고" and f("rule_us_lead", -18.9, d90) is None
    assert f("rule_us_lead", -15.1, d180) == "경고" and f("rule_us_lead", -15.9, d365) is None
    assert f("rule_kr_small", -14.1, d180) == "경고" and f("rule_kr_small", -90, d365) is None
    assert f("rule_hybrid", -4.1, d365) == "경고" and f("rule_us_intraday", -3.1, d180) == "경고" and f("rule_kr_intraday", 50, d90) == "관찰"
    assert f("rule_us_lead", -20, d90, fx=1300.) is None and f("rule_us_lead", -15, d90, fx=1500.) == "경고"    # 환율을 시작 때로 되돌려 봄
    assert f("rule_hybrid", -10, d90, fx=1300.) is None and f("rule_hybrid", -11.5, d90, fx=1300.) == "경고"


def test_months():
    L = [("2026-12-30", 100.), ("2026-12-31", 110.), ("2027-01-15", 99.), ("2027-01-29", 121.), ("2027-02-01", 60.5)]
    assert RV._months(L) == {"2026-12": 10., "2027-01": 10., "2027-02": -50.} and RV._months(L[:1]) == {}


def test_slippage_sign(env, view):
    env.update(State=M.RuleState, SubBook=M.RuleSubBook, Slip=M.RuleSlippageLog, fx=lambda: 1400.)
    s = M.db.session
    s.add(M.RuleState(bot_key="dry:rule_us_lead", check_date="2026-12-22", orders_json=json.dumps(dict(us={"for": "2026-12-23", "status": "done", "eq": 1e8, "fills": [["A", "사기", 1, 1., ""], ["B", "팔기", 1, 1., ""]]}))))
    for t, v, d in (("A", 1., "2026-12-23"), ("B", -2., "2026-12-23"), ("A", 50., "2026-10-01")):
        s.add(M.RuleSlippageLog(trade_date=d, bot_key="dry:rule_us_lead", ticker=t, ref_price=1., price_5m=1., diff_pct=v))
    s.commit()
    assert RV.detail("us-lead")["slip"] == dict(avg=1.5, n=2) and RV.detail("kr-small")["slip"] is None


# ── 규칙 글 · 이름 ───────────────────────────────────────────────────────
def test_rules_and_names():
    assert list(RV.SLUG) == ["us-lead", "kr-small", "hybrid", "us-intraday", "kr-intraday"] and RV.detail("no") is None
    all_ = json.dumps([RV.rules(k) for k in T.RULE_KEYS], ensure_ascii=False)
    assert not re.search(r"rule_|_lead|칸", all_)
    for s in ("왕복 비용 0.80%", "왕복 비용 미국 0.20%, 한국 0.80%", "왕복 비용 0.13%", "20거래일마다 점검해 20위 밖", "120거래일마다 점검해 40위 밖", "마감 15분 전", "뉴욕 오전 10시에 10% 넘게", "하루 보유는 다음 거래일 뉴욕 오전 10시,",
              "오후 1시~3시 10분에 10분마다", "국내 ETF 100개", "다음 거래일 오전 9시 30분"):
        assert s in all_, s
    assert "뉴욕" not in json.dumps(RV.rules("rule_kr_intraday"), ensure_ascii=False)


# ── 누가 볼 수 있나 ──────────────────────────────────────────────────────
@pytest.fixture()
def web(monkeypatch):
    import app as A
    who = dict(owner=False)
    monkeypatch.setattr(A, "_is_toss_owner", lambda: who["owner"])
    monkeypatch.setattr(RV, "overview", lambda: dict(ok=1))
    monkeypatch.setattr(RV, "detail", lambda s: dict(ok=s) if s in RV.SLUG else None)
    monkeypatch.setattr(T, "RULE_LAUNCH_DATE", None)
    return A.app.test_client(), who


def test_only_the_owner_sees_the_preview(web, monkeypatch):
    c, who = web
    page = lambda q: c.get("/ai-bots?tab=lab" + q).get_data(as_text=True)
    now, mark = page(""), "/static/js/lab.js"
    assert mark not in now and "ai_bots.js" in now and "lab.css" not in now and page("&preview=1") == now
    assert [c.get(u).status_code for u in ("/api/bots/lab", "/api/bots/lab/us-lead")] == [404, 404]
    who["owner"] = True
    new = page("&preview=1")
    assert page("") == now and mark in new and "ai_bots.js" not in new and 'id="arenaPane"' in new
    r = c.get("/api/bots/lab/us-lead")
    assert (r.status_code, r.headers["Cache-Control"]) == (200, "no-store") and c.get("/api/bots/lab/none").status_code == 404
    who["owner"] = False                                      # 시작한 뒤에는 모두에게
    monkeypatch.setattr(T, "RULE_LAUNCH_DATE", "2026-12-01")  # 날짜가 지나도 전환을 마치기 전에는 그대로
    assert c.get("/api/bots/lab").status_code == 404 and page("&preview=1") == now
    monkeypatch.setitem(LA._s, "rec", dict(done="2026-12-01", date="2026-12-01"))
    assert c.get("/api/bots/lab").status_code == 200 and mark in page("")


# ── 화면 스크립트 ────────────────────────────────────────────────────────
def test_lab_js():
    code = """
    const src = require('fs').readFileSync(0, 'utf8');
    global.window = {}; global.document = { querySelector: () => null, querySelectorAll: () => [] };
    eval(src);
    const L = window.__lab;
    const bot = (o) => ({ id: 'us-lead', name: 'A<b>', color: '#fff', ret: -1.5, eq: 98500000, vs: 2, mdd: -3, holds: 10, trades: 1234, chips: ['x'], index: { name: 'SPY(원화)', data: [] }, badge: null, ...o });
    const d = { name: '혼합', color: '#fff', eq: 1e8, cash: 1e6, hold: 9.9e7, gain: 0, markets: [{ name: '미국', open: true }], slip: { avg: 0.1, n: 3 }, trades_total: 400,
      parts: [{ name: '미국', pct: -3 }, { name: '한국', pct: 1 }], rules: [['한도', '없음']],
      orders: [{ part: '미국', day: '2027-01-04', when: '시가', note: '', rows: [{ side: 'buy', ticker: 'A', name: 'AA', shares: 3, amount: 1000, why: '급락', cond: true, currency: 'USD', price: 1 }] }, { part: '한국', day: null, when: '', rows: [], note: '장중에 고름' }],
      positions: [{ ticker: 'A', name: 'AA', part: '미국', shares: 1, avg: null, price: 2.5, currency: 'USD', value: 100, ret: null, since: null, plan: '1/22 점검' }],
      trades: [{ day: '2027-01-04', side: 'sell', ticker: '005930.KS', name: '삼성', part: '한국', shares: 2, price: 50000, currency: 'KRW', ret: -2, why: '점검' }] };
    console.log(JSON.stringify({ cut: L.cut([['2027-01-01', 0], ['2027-01-10', 10], ['2027-01-20', 21]], 7, '2027-01-20'), all: L.cut([['a', 1]], 0, ''), late: L.cut([['2027-01-19', 2], ['2027-01-20', 5]], 30, '2027-01-20'), early: L.cut([['2027-01-19', 0], ['2027-01-20', 5]], 30, '2027-01-20'),
      card: L.cardHtml(bot()), warn: L.cardHtml(bot({ badge: '경고', ret: null, vs: null, mdd: null })), detail: L.detailHtml(d),
      months: L.monthsHtml({ months: ['2027-01'], rows: [{ name: 'SPY(원화)', color: null, total: 1, months: {} }] }) }));"""
    z = json.loads(subprocess.run(["node", "-e", code], input=read("static", "js", "lab.js"), capture_output=True, text=True, check=True, encoding="utf-8").stdout)
    assert [(d, round(v, 6)) for d, v in z["cut"]] == [("2027-01-13", 0), ("2027-01-20", 10)] and z["all"] == [["a", 1]] and z["early"][-1][1] == pytest.approx(5) and [round(v, 6) for _, v in z["late"]] == [2, 5]
    for s in ("A&lt;b&gt;", "-1.50%", "9,850만원", "지수 대비", "+2.00%p", "MDD", "10종목", "1,234회"):
        assert s in z["card"], s
    assert "승률" not in z["card"] and "ab-lsb" not in z["card"] and "ab-lsb-warn" in z["warn"] and "—" in z["warn"]
    d = z["detail"]
    assert re.findall(r'data-tab="(\w+)"', d) == ["orders", "hold", "trades", "rules"] and "조건부" in d and "장중에 고름" in d and "1/4 시가" in d and "width:75.0%" in d and "-2.00%" in d
    assert "undefined" not in d + z["months"] and "NaN" not in d + z["months"] and "null" not in d and "SPY(원화)" in z["months"]


def test_files():
    css, js = read("static", "css", "lab.css"), read("static", "js", "lab.js")
    assert "gradient" not in css and "@media" not in css and "transition: all" not in css
    assert not re.search(r"rule_|하루 보유 5칸|aggressive_momentum", js + read("templates", "_lab.html"))
    src = read("bots", "rule_view.py")
    assert not re.search(r"\.commit\(|\.add\(|save_book|save_entry|paper_|AiSignal|BotPosition", src)
