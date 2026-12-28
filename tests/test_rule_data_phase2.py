"""실험실 새 봇 2단계 자료 받기(bots/rule_data.py) — 손으로 만든 응답으로만 봄. 네트워크 없음, 메모리 SQLite.
실행: python -m pytest tests/test_rule_data_phase2.py -q
"""
import json
import math
import os
import sys
import types
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest
from flask import Flask

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import bots.rule_core as RC
import bots.rule_data as R
import market.disclosures as disc
import models as M

ET = R.ET


class Cache:
    def __init__(s): s.d = {}
    def get(s, k, use_mem=True): return (json.loads(s.d[k]), None) if k in s.d else None
    def put(s, k, t, c, v, ttl_seconds=None, use_mem=True): s.d[k] = json.dumps(v)


class Sec:
    """disclosures 의 해석 함수는 진짜, 요청만 가짜"""
    SEC_FEED = disc.SEC_FEED
    parse_feed, parse_8k_items, _filing_dir = staticmethod(disc.parse_feed), staticmethod(disc.parse_8k_items), staticmethod(disc._filing_dir)
    def __init__(s): s.calls, s.pages, s.files, s.map = [], [], {}, {"AAA": 1, "BBB": 2}
    def sec_ticker_map(s): return s.map
    def sec_get(s, url, params=None, get=None, max_bytes=None):
        s.calls.append(url)
        if params:
            p = params["start"] // 100
            return types.SimpleNamespace(text=s.pages[p]) if p < len(s.pages) else None
        v = s.files.get(url)
        return None if v is None else types.SimpleNamespace(text=v if isinstance(v, str) else "", json=lambda: v)


@pytest.fixture
def env(monkeypatch):
    app = Flask("rule_data_test")
    app.config.update(SQLALCHEMY_DATABASE_URI="sqlite://", SQLALCHEMY_TRACK_MODIFICATIONS=False)
    old, mem = dict(R.D), dict(R._mem)
    if "sqlalchemy" not in app.extensions:
        M.db.init_app(app)
    import bots.rule_launch as L                            # 다른 시험이 app 을 불러와도 전환은 시험이 켤 때만
    monkeypatch.setattr(L.T, "RULE_LAUNCH_DATE", None)      # 날짜가 정해져 있어도 시험은 비운 채 시작
    keep = dict(L.D), dict(L._s)
    L.D.clear()
    L.init()
    R.D.clear()
    R._mem.update(last=0.0, scan=0.0, poll=0.0, retry={}, state=None, peak=None)
    R.init({"app": app, "db": M.db, "ai_cache": Cache(), "sec": Sec(), "Universe": M.RuleUniverse, "Fund": M.RuleFund, "bot_lock": lambda: False})
    monkeypatch.setattr(R, "BARS_PAUSE", 0)
    with app.app_context():
        M.db.create_all()
        yield R.D
        M.db.session.remove()
        M.db.drop_all()
    R.D.clear()
    R.D.update(old)
    R._mem.update(mem)
    L.D.clear()
    L.D.update(keep[0])
    L._s.update(keep[1])


# ── 새 표 ────────────────────────────────────────────────────────────────
def test_tables_are_unique_and_dates_are_text(env):
    s = M.db.session
    for a, b in ((M.RuleState(bot_key="k", check_date="2026-12-24"), M.RuleState(bot_key="k", check_date="2026-12-24")),
                 (M.RuleSubBook(bot_key="k", sub_key="us"), M.RuleSubBook(bot_key="k", sub_key="us")),
                 (M.RuleUniverse(market="US", ticker="A"), M.RuleUniverse(market="US", ticker="A")),
                 (M.RuleFund(cik=1, accn="x", filed_date="2026-01-01", period_end="2025-12-31"), M.RuleFund(cik=1, accn="x", filed_date="2026-01-01", period_end="2025-12-31"))):
        s.add(a)
        s.commit()
        s.add(b)
        with pytest.raises(Exception):
            s.commit()
        s.rollback()
    for T, c in ((M.RuleState, "check_date"), (M.RuleState, "next_check_date"), (M.RuleFund, "filed_date"), (M.RuleFund, "period_end"), (M.RuleSlippageLog, "trade_date")):
        t = T.__table__.c[c].type
        assert isinstance(t, M.db.String) and t.length == 10
    assert isinstance(M.AppliedStockSplit.__table__.c.split_date.type, M.db.Date)       # 예전 표는 그대로 날짜형


# ── 미국 목록 ────────────────────────────────────────────────────────────
def q(t, cap, px=10.0, vol=1e5, ex="NYQ", **k):
    return dict(symbol=t, marketCap=cap, regularMarketPrice=px, averageDailyVolume10Day=vol, exchange=ex, longName=t + " Inc", quoteType="EQUITY", **k)


def test_us_list_uses_quote_caps_and_adds_busy_small_names(monkeypatch):
    monkeypatch.setattr(R, "US_TOP", 4)
    monkeypatch.setattr(R, "HOT_TOP", 2)
    big = [q("GOOGL", 3600e9), q("GOOG", 3555e9), q("NVO", 174e9), q("OTCX", 900e9, ex="PNK"), q("JPM-PC", 100e9), q("WDS", None), q("MID", 50e9)]
    L = R.us_list(big, [q("HOT", 1e9, vol=1e9), q("DULL", 1.5e9)], {"WDS": (41e9, 21.5, "Woodside ADR", 5e6), "GOOG": (1613e9, 290., "x", 1.), "BRK-A": (424e9, 7e5, "x", 1.), "EE": (9e9, 30., "Excelerate", 1.)})
    assert [(z["ticker"], z["rank"]) for z in L] == [("GOOGL", 1), ("GOOG", 2), ("NVO", 3), ("MID", 4), ("HOT", 8)]
    assert L[1]["cap"] == 3555e9                            # 종류별로 나눈 네이버 값이 아니라 회사 전체
    monkeypatch.setattr(R, "US_TOP", 6)
    assert {z["ticker"]: z["cap"] for z in R.us_list(big, [], {"WDS": (41e9, 21.5, "Woodside ADR", 5e6), "EE": (9e9, 30., "E", 1.)})}["WDS"] == 41e9


def test_naver_us_drops_preferred_old_and_notes():
    row = lambda t, cap, nm="A Inc", at="2026-12-24T16:00:00-05:00": dict(symbolCode=t, marketValue=f"{cap:,}", closePrice="10", stockNameEng=nm, accumulatedTradingVolume="5", localTradedAt=at)
    page = [row("AAA", 9_000_000), row("BRK B", 8_000_000), row("BA PRA", 7_000_000), row("GOOGM", 7_000_000, "Alphabet Dep Shs Repstg"), row("DEAD", 6_000_000, at="2026-10-01T16:00:00-04:00"), row("TINY", 1_000_000)]
    out = R.naver_us(get=lambda url, **k: types.SimpleNamespace(json=lambda: {"stocks": page if "NASDAQ" in url else []}))
    assert set(out) == {"AAA", "BRK-B"} and out["AAA"] == (9e9, 10.0, "A Inc", 50.0)


def test_universe_save_keeps_dropped_names_and_refetches_on_new_cik(env):
    z = lambda t, r, cik=None: dict(ticker=t, name=t, price=10.0, cap=1e9 * (9 - r), turnover=1.0, rank=r, cik=cik)
    R.save_universe("US", [z("AAA", 1, 1), z("BBB", 2, 2)])
    U = M.RuleUniverse
    U.query.update({"fund_at": datetime(2026, 1, 1)})
    M.db.session.commit()
    R.save_universe("US", [z("BBB", 1, 3), z("CCC", 2)])
    got = {u.ticker: u for u in U.query.all()}
    assert (got["AAA"].cap_rank, got["AAA"].cik) == (None, 1) and got["AAA"].fund_at
    assert got["BBB"].cap_rank == 1 and got["BBB"].fund_at is None                      # 회사 번호가 바뀌면 재무를 다시 받음
    R.save_universe("US", [z("BBB", 1), z("CCC", 2)])                                  # 번호 표를 못 받은 날에도 남아 있음
    assert U.query.filter_by(ticker="BBB").one().cik == 3
    got["AAA"].updated_at = datetime(2026, 1, 1)
    M.db.session.commit()
    R.save_universe("US", [z("BBB", 1)])
    assert U.query.filter_by(ticker="AAA").count() == 0 and U.query.filter_by(ticker="CCC").one().cap_rank is None
    assert U.query.filter_by(ticker="BBB").one().shares_outstanding == pytest.approx(8e8)


# ── 한국 목록 ────────────────────────────────────────────────────────────
def test_kr_quotes_common_only(monkeypatch):
    row = lambda c, nm, ty="ST", so="0", **k: dict(dict(itemcode=c, itemname=nm, type=ty, sosok=so, nowPrice="1000", openPrice="990", marketSum="5e10", tradeAmount="1e8", upperLimitPrice="1300", lowerLimitPrice="700", tradeStopYn="N"), **k)
    rows = [row("005930", "삼성전자"), row("005935", "삼성전자우"), row("0009K0", "새코드", so="1"), row("400000", "하나스팩1호", so="1"), row("395400", "SK리츠", ty="RT"), row("088980", "맥쿼리인프라", ty="IF"),
            row("111110", "코넥스사", so="2"), row("222220", "멈춤", tradeStopYn="Y")] + [row(f"{i:05d}0", "가", so="2") for i in range(2000)]
    out = R.kr_quotes(get=lambda url, **k: types.SimpleNamespace(json=lambda: rows[int(url.split("startIdx=")[1].split("&")[0]) * 500:][:500]))
    assert {t for t, x in out.items() if x["common"]} == {"005930.KS", "0009K0.KQ", "222220.KS"}
    assert out["222220.KS"]["halted"] and (out["005930.KS"]["upper"], out["005930.KS"]["lower"], out["005930.KS"]["open"]) == (1300, 700, 990)
    with pytest.raises(RuntimeError):
        R.kr_quotes(get=lambda url, **k: types.SimpleNamespace(json=lambda: rows[:10]))


def test_kr_etf_domestic_only():
    L = [dict(itemcode="069500", etfTabCode=1, itemname="KODEX 200"), dict(itemcode="091160", etfTabCode=2, itemname="KODEX 반도체"), dict(itemcode="122630", etfTabCode=1, itemname="KODEX 레버리지"),
         dict(itemcode="360750", etfTabCode=4, itemname="TIGER 미국S&P500"), dict(itemcode="278540", etfTabCode=1, itemname="KODEX MSCI Korea TR")] + [dict(itemcode=str(i), etfTabCode=6, itemname="x") for i in range(500)]
    g = lambda L: lambda url, **k: types.SimpleNamespace(content=json.dumps({"result": {"etfItemList": L}}, ensure_ascii=False).encode("euc-kr"))
    assert set(R.kr_etf_list(get=g(L))) == {"069500.KS", "091160.KS"}
    with pytest.raises(RuntimeError):
        R.kr_etf_list(get=g(L[:5]))


# ── 일봉 표 ──────────────────────────────────────────────────────────────
def test_panel_values(env, monkeypatch):
    cal = pd.bdate_range("2025-10-01", "2026-12-24")
    def fake(part, start, end):
        out = {}
        for t in part:
            c = pd.Series(np.arange(1, len(cal) + 1, dtype=float), cal)
            x = pd.DataFrame({"Close": c, "Adj Close": c / 2, "Volume": 100.0})
            if t == "GAP": x.iloc[-1] = np.nan
            if t == "NEW": x.iloc[:-70] = np.nan
            if t == "HOLI": x.loc[pd.Timestamp("2026-12-26")] = [1, 1, 1]
            if t != "GONE": out[t] = x
        return pd.concat(out, axis=1)
    monkeypatch.setattr(R, "_download", fake)
    P = R.panel(["A", "GAP", "NEW", "GONE", "HOLI", *[f"X{i}" for i in range(50)]], "2026-12-24")
    n, at = len(cal), {t: i for i, t in enumerate(P["names"])}
    assert "GONE" not in at and P["C"].shape == (261, 54) and P["cal"][-1] == "2026-12-24"        # 한 종목에만 있는 날은 버림
    assert P["C"][-1, at["A"]] == P["close"][at["A"]] == n                                   # 배당은 반영하지 않음(Adj Close = 절반)
    assert P["to20"][at["A"]] == pytest.approx(np.mean(np.arange(n - 19, n + 1)) * 100)
    assert P["C"][-1, at["GAP"]] == n - 1 and not P["traded"][at["GAP"]] and P["traded"][at["A"]]
    assert P["days"][at["NEW"]] == 70 and np.isnan(P["C"][0, at["NEW"]])


def test_stock_inputs_ignore_dividends(env, monkeypatch):
    """미국 · 한국 주식: 점수에 넣는 값은 분할만 반영한 종가(연구와 같은 기준). 배당 배수가 얼마든 결과가 같아야 함"""
    cal = pd.bdate_range("2025-10-01", "2026-12-24")
    for i in range(10):
        M.db.session.add_all([M.RuleUniverse(market="US", ticker=f"U{i}", name="x", cap_rank=i + 1, cik=i + 1, shares_outstanding=1e6),
                              M.RuleUniverse(market="KR", ticker=f"{i:06d}.KS", name="x", cap_rank=i + 1, shares_outstanding=1e3 * (i + 1))])
    M.db.session.commit()
    def fake(part, start, end, actions=False):
        c = pd.Series(np.linspace(50, 100, len(cal)), cal)
        x = pd.DataFrame({"Close": c, "Adj Close": c * np.linspace(.8, 1, len(cal)), "Volume": 1e6})
        return pd.concat({t: x[(x.index >= pd.Timestamp(start)) & (x.index < pd.Timestamp(end))] for t in part}, axis=1)
    monkeypatch.setattr(R, "_download", fake)
    want = np.linspace(50, 100, len(cal))[-261:]
    us, kr = R.us_inputs("2026-12-24")[0]["C"], R.kr_inputs("2026-12-24")[0]["C"]
    seen = kr[:, np.isfinite(kr[-1])]                       # 한국은 시총 아래 30% 만 1년치를 받음
    assert us.shape[1] == 10 and seen.shape[1] == 3
    assert np.allclose(us, want[:, None]) and np.allclose(seen, want[:, None])


# ── 재무 ─────────────────────────────────────────────────────────────────
def concept(*rows):
    """(접수번호, 양식, 접수일, 시작, 끝, 값)"""
    return {"units": {"USD": [dict(accn=a, form=f, filed=d, end=e, val=v, **({"start": s} if s else {})) for a, f, d, s, e, v in rows]}}


Q1 = ("q1", "10-Q", "2026-05-01")
Q2 = ("q2", "10-Q", "2026-08-01")
Q3 = ("q3", "10-Q", "2026-11-01")
FY = ("fy", "10-K", "2027-02-15")


def year(v, scale=1.0):
    """분기 값 8개(작년 4 · 올해 4) → 보고서 넷에 실린 석 달 · 누적"""
    a, b, out = v[:4], v[4:], []
    ends = ["03-31", "06-30", "09-30", "12-31"]
    st = ["01-01", "04-01", "07-01", "10-01"]
    for n, H in enumerate((Q1, Q2, Q3)):
        for y, z in ((2025, a), (2026, b)):
            out.append((*H, f"{y}-{st[n]}", f"{y}-{ends[n]}", z[n] * scale))
            if n: out.append((*H, f"{y}-01-01", f"{y}-{ends[n]}", sum(z[:n + 1]) * scale))
    for y, z in ((2025, a), (2026, b)): out.append((*FY, f"{y}-01-01", f"{y}-12-31", sum(z) * scale))
    return out


ASSETS = concept(*[(*H, None, e, 1000.0) for H, e in ((Q1, "2026-03-31"), (Q2, "2026-06-30"), (Q3, "2026-09-30"), (FY, "2026-12-31"))], (*Q1, None, "2025-12-31", 900.0))


def server(rev_tags, ni=None, assets=ASSETS):
    ni = ni or {"NetIncomeLoss": concept(*year([10, 10, 10, 10, 12, 12, 9, 8]))}
    calls = []
    def get(url):
        if "/submissions/" in url:
            return {"filings": {"recent": {}}}, 200
        tag = url.split("/us-gaap/")[1][:-5]
        calls.append(tag)
        j = {**rev_tags, **ni, "Assets": assets}.get(tag)
        return (j, 200) if j else (None, 404)
    return get, calls


TODAY = datetime(2027, 3, 1).date()


def test_fund_year_to_date_and_fourth_quarter():
    get, calls = server({RC.REV_TAGS[0]: concept(*year([100, 100, 100, 100, 110, 130, 120, 115]))})
    rows = R.fetch_fund(7, get, TODAY)
    assert [r["accn"] for r in rows] == ["q1", "q2", "q3", "fy"] and [r["fiscal_quarters"] for r in rows] == [1, 2, 3, 4]
    assert [(r["rev_ytd"], r["rev_prev_ytd"]) for r in rows] == [(110, 100), (240, 200), (360, 300), (475, 400)]        # 석 달이 아니라 올해 누적
    assert (rows[3]["rev_q"], rows[3]["rev_q_prev"]) == (115, 100)                             # 연간 - 9개월
    assert (rows[3]["ni_q"], rows[3]["ni_q_prev"]) == (8, 10) and rows[0]["total_assets"] == 1000
    assert calls == ["Assets", "NetIncomeLoss", RC.REV_TAGS[0]]                               # 앞 태그로 다 채워지면 더 받지 않음


def test_fund_tag_order_and_changed_tag():
    new, old = concept(*[x for x in year([100, 100, 100, 100, 110, 130, 120, 115]) if x[0] != "q1"]), concept(*[(*x[:5], x[5] + 1) for x in year([100, 100, 100, 100, 110, 130, 120, 115])])
    get, calls = server({RC.REV_TAGS[0]: new, RC.REV_TAGS[1]: old})
    rows = R.fetch_fund(7, get, TODAY)
    assert [r["rev_ytd"] for r in rows] == [111, 240, 360, 475]                                # 앞 태그가 있으면 앞 태그, 없던 보고서만 뒤 태그
    assert RC.REV_TAGS[4] in calls or len(calls) >= 4


def test_fund_52_week_year_and_amendment():
    a = ("w", "10-Q", "2026-08-05")
    get, _ = server({RC.REV_TAGS[0]: concept((*a, "2025-12-28", "2026-06-27", 220.0), (*a, "2024-12-29", "2025-06-28", 200.0), ("am", "10-Q/A", "2026-08-20", "2025-12-28", "2026-06-27", 999.0))},
                    {"NetIncomeLoss": concept((*a, "2025-12-28", "2026-06-27", 5.0), (*a, "2024-12-29", "2025-06-28", 4.0))}, concept((*a, None, "2026-06-27", 50.0)))
    r, = R.fetch_fund(7, get, TODAY)
    assert (r["period_end"], r["rev_ytd"], r["rev_prev_ytd"], r["fiscal_quarters"], r["total_assets"]) == ("2026-06-30", 220, 200, 2, 50)
    assert str(R.month_end("2026-02-01")) == "2026-01-31" and str(R.month_end("2025-12-28")) == "2025-12-31"


def test_fund_blocked_is_not_the_same_as_missing():
    assert R.fetch_fund(7, lambda url: (None, 403), TODAY) is None
    assert R.fetch_fund(7, lambda url: (None, None), TODAY) is None
    assert R.fetch_fund(7, lambda url: (None, 404), TODAY) == []                               # 외국 회사: 자료 없음


def test_fund_joint_report_filed_under_the_subsidiary(monkeypatch):
    """지주(7)와 자회사(8)가 함께 낸 3분기 보고서가 자회사 번호에만 있음. 자회사의 다른 보고서는 섞이지 않음"""
    monkeypatch.setitem(R._mem, "frames", {})
    monkeypatch.setitem(R._mem, "lost", {})
    rev, ni = year([100, 100, 100, 100, 110, 130, 120, 115]), year([10, 10, 10, 10, 12, 12, 9, 8])
    A_ = [(*H, None, e, 1000.0) for H, e in ((Q1, "2026-03-31"), (Q2, "2026-06-30"), (Q3, "2026-09-30"), (FY, "2026-12-31"))]
    has = lambda rows, *k: concept(*[x for x in rows if x[0] in k])
    own = ("sub", "10-Q", "2026-08-02", "2026-04-01", "2026-06-30", 7.0)
    data = {7: {RC.REV_TAGS[0]: has(rev, "q1", "q2", "fy"), "NetIncomeLoss": has(ni, "q1", "q2", "fy"), "Assets": has(A_, "q1", "q2", "fy")},
            8: {RC.REV_TAGS[0]: concept(*[x for x in rev if x[0] == "q3"], own), "NetIncomeLoss": concept(*[x for x in ni if x[0] == "q3"], own), "Assets": concept(A_[2], ("sub", "10-Q", "2026-08-02", None, "2026-06-30", 5.0))}}
    calls = []
    def get(url):
        calls.append(url)
        if "/submissions/" in url:
            z = [("q1", *Q1[1:], "2026-03-31"), ("q2", *Q2[1:], "2026-06-30"), ("q3", *Q3[1:], "2026-09-30"), ("fy", *FY[1:], "2026-12-31"), ("no", "10-Q", "2026-08-09", "2026-06-30"), ("8k", "8-K", "2026-08-09", "2026-08-09")]
            return {"filings": {"recent": dict(zip(("accessionNumber", "form", "filingDate", "reportDate"), map(list, zip(*z))))}}, 200
        if "/frames/" in url:
            return {"data": [{"accn": "q3", "cik": 8}] if "CY2026Q3I" in url else [{"accn": "q2", "cik": 7}]}, 200
        j = data[int(url.split("CIK")[1][:10])].get(url.split("/us-gaap/")[1][:-5])
        return (j, 200) if j else (None, 404)
    rows = R.fetch_fund(7, get, TODAY)
    assert [(r["accn"], r["rev_ytd"], r["ni_ytd"]) for r in rows] == [("q1", 110, 12), ("q2", 240, 24), ("q3", 360, 33), ("fy", 475, 41)]
    assert rows[3]["rev_q"] == 115 and rows[2]["total_assets"] == 1000 and all(r["cik"] == 7 for r in rows)
    assert R._mem["lost"] == {7: ["no"]}                                                       # 어디에도 없는 보고서는 기록만
    n = sum("/frames/" in u for u in calls)
    R.fetch_fund(7, get, TODAY)
    assert n == 2 and sum("/frames/" in u for u in calls) == 2                                 # 분기 목록은 하루 한 번만
    assert R.fetch_fund(7, lambda u: (None, 403) if "/submissions/" in u else get(u), TODAY) is None


def test_growth_dates_and_bend():
    get, _ = server({RC.REV_TAGS[0]: concept(*year([100, 100, 100, 100, 110, 130, 120, 115]))})
    rows = R.fetch_fund(7, get, TODAY)
    g, up, acc, bad = R.growth_at(rows, "2026-08-01")                                          # 접수한 날에는 아직 앞 보고서
    assert g == pytest.approx(.10) and math.isnan(acc) and not bad
    g, up, acc, bad = R.growth_at(rows, "2026-08-02")
    assert (g, up, acc) == (pytest.approx(.20), pytest.approx((24 - 20) * 4 / 2 / 1000), pytest.approx(.10)) and not bad
    assert not R.growth_at(rows, "2026-10-31")[3] and R.growth_at(rows, "2026-11-01")[3]       # 꺾임은 접수한 날부터: 매출 30% → 20%, 순이익 9 < 10
    assert R.growth_at(rows, "2027-02-14")[3] and R.growth_at(rows, "2027-02-15")[3]           # 다음 보고서(15%, 8 < 10)에서도 꺾임
    assert R.growth_at(rows, "2027-09-04")[0] == pytest.approx(.1875)                          # 접수 다음 날부터 200일까지
    assert math.isnan(R.growth_at(rows, "2027-09-05")[0]) and all(map(math.isnan, R.growth_at([], "2026-01-01")[:3]))


def test_fund_step_saves_and_waits_when_blocked(env, monkeypatch):
    R.save_universe("US", [dict(ticker=t, name=t, price=1.0, cap=9.0 - n, turnover=1.0, rank=n + 1, cik=c) for n, (t, c) in enumerate((("GOOGL", 5), ("GOOG", 5), ("BBB", 6), ("FAR", None)))])
    row = lambda c: [dict(cik=c, accn="a", form="10-Q", filed_date="2026-11-01", period_end="2026-09-30", rev_ytd=1.0)]
    monkeypatch.setattr(R, "fetch_fund", lambda c: row(c) if c == 5 else None)
    assert R.fund_step() == 1 and R._mem["retry"]["fund"] > 0
    assert {u.ticker: bool(u.fund_at) for u in M.RuleUniverse.query} == {"GOOGL": True, "GOOG": True, "BBB": False, "FAR": False}
    R.save_fund(5, [dict(row(5)[0], rev_ytd=2.0)])
    assert [f.rev_ytd for f in M.RuleFund.query.all()] == [2.0]
    monkeypatch.setattr(R, "fetch_fund", lambda c: R._mem.setdefault("lost", {}).update({c: ["x"]}) or row(c))
    R.fund_step()
    assert R.state()["lost"] == {"6": ["x"]}


# ── 새 보고서 찾기 ───────────────────────────────────────────────────────
IDX = """Form Type   Company Name      CIK         Date Filed  File Name
---------------------------------------------------------------
10-Q        AAA INC           1           20261223    edgar/data/1/0000000001-26-000001.txt
10-Q/A      CCC INC           3           20261223    edgar/data/3/0000000001-26-000003.txt
8-K         BBB INC           2           20261223    edgar/data/2/0000000001-26-000002.txt
"""


class Edgar:
    """하루 접수 목록이 있는 SEC 폴더. 없는 주소를 부르면(실제로는 403 → 10분 막힘) 바로 틀림"""
    def __init__(s, days): s.days, s.text = days, {}
    def __call__(s, url, **k):
        parts = url.removeprefix(R.DAILY_INDEX).split("/")
        q = lambda d: f"QTR{(int(d[4:6]) + 2) // 3}"
        if len(parts) == 1: items = {d[:4] for d in s.days}
        elif len(parts) == 2: items = {q(d) for d in s.days if d[:4] == parts[0]}
        else: items = {f"form.{d}.idx" for d in s.days if d[:4] == parts[0] and q(d) == parts[1]}
        assert items, "없는 폴더를 부름 " + url
        if parts[-1] == "index.json":
            return types.SimpleNamespace(text="", json=lambda: {"directory": {"item": [{"name": x} for x in items]}})
        assert parts[-1] in items, "없는 파일을 부름 " + url
        return types.SimpleNamespace(text=s.text.get(parts[-1][5:13], ""))


@pytest.fixture
def edgar(env):
    R.save_universe("US", [dict(ticker=t, name=t, price=1.0, cap=9.0, turnover=1.0, rank=n + 1, cik=n + 1) for n, t in enumerate("ABC")])
    M.RuleUniverse.query.update({"fund_at": datetime(2026, 12, 1)})
    M.db.session.commit()
    e = Edgar([])
    env["sec"].sec_get = e
    return e


def renew():
    """다시 받을 차례가 된 회사. 보고 나면 다시 받은 것으로"""
    out = [u.ticker for u in M.RuleUniverse.query.filter_by(fund_at=None)]
    M.RuleUniverse.query.update({"fund_at": datetime(2026, 12, 1)})
    M.db.session.commit()
    return out


def at(*a):
    R.poll_index(datetime(*a, tzinfo=ET))
    return R.state()["index"]


def test_poll_index_waits_until_a_later_list_exists(edgar):
    """그날 것도 뒤 날짜 것도 없으면 기다림. 요청이 막혀도 그대로"""
    R.save_state(index="2026-12-21")
    edgar.days, edgar.text = ["20261221", "20261222", "20261223"], {"20261223": IDX}
    assert at(2026, 12, 23, 22, 30) == "2026-12-22" and not renew()                           # 밤 11시 전에는 그날 것을 찾지 않음
    assert at(2026, 12, 23, 23, 0) == "2026-12-23" and renew() == ["A"]
    assert at(2026, 12, 24, 23, 30) == at(2026, 12, 27, 12) == "2026-12-23"
    R.D["sec"].sec_get = lambda *a, **k: None
    assert at(2026, 12, 29, 12) == "2026-12-23"


def test_poll_index_passes_days_when_only_sec_was_closed(edgar):
    """2026-12-24: 증시는 열고 SEC 는 쉼. 28일 것이 나오면 넘어감. 콜럼버스데이 · 재향군인의 날도 같음"""
    R.save_state(index="2026-12-23", lost={"2": ["x"]})
    edgar.days, edgar.text = ["20261223", "20261228"], {"20261228": IDX.replace("10-Q   ", "10-K   ")}
    assert at(2026, 12, 28, 23, 5) == "2026-12-28"
    assert renew() == ["A", "B"]                                                               # B = 빠진 보고서가 있던 회사, 금요일마다 다시(쉰 금요일에도)
    for before, wait, after in (("2026-10-09", "2026-10-11", "2026-10-13"), ("2026-11-10", "2026-11-10", "2026-11-12")):
        y, m, d = map(int, after.split("-"))
        R.save_state(index=before)
        edgar.days = [before.replace("-", "")]
        assert at(y, m, d, 12) == wait                                                         # 쉰 날 다음 날 낮: 아직 모름
        edgar.days.append(after.replace("-", ""))
        assert at(y, m, d, 23, 30) == after


def test_poll_index_reads_days_when_only_the_market_was_closed(edgar):
    """2026-04-03 성금요일: 증시는 쉬고 SEC 는 접수함 → 그날 보고서도 봐야 함"""
    R.save_state(index="2026-04-02")
    edgar.days, edgar.text = ["20260402", "20260403", "20260406"], {"20260403": IDX}
    assert at(2026, 4, 5, 12) == "2026-04-04" and renew() == ["A"]


def test_poll_index_across_quarters(edgar):
    """분기의 마지막 날이 빠졌을 때는 다음 분기 목록까지 봄. 다음 분기(해) 폴더가 아직 없으면 부르지 않고 기다림"""
    R.save_state(index="2026-12-30")
    edgar.days = ["20261229", "20261230"]
    assert at(2027, 1, 3, 12) == "2026-12-30"                                                 # 31일 것이 없고 2027 폴더도 아직 없음
    edgar.days = ["20261229", "20261230", "20261231"]
    assert at(2027, 1, 4, 12) == "2026-12-31"                                                 # 1월 1일: 새 해 폴더가 없으면 기다림
    edgar.days, edgar.text = ["20261229", "20261230", "20270104"], {"20270104": IDX}
    R.save_state(index="2026-12-30")
    assert at(2027, 1, 4, 23, 10) == "2027-01-04" and renew() == ["A"]                         # 31일을 SEC 가 쉬었어도 새 분기 목록을 보고 넘어감
    R.save_state(index="2026-09-29")
    edgar.days = ["20260929"]
    assert at(2026, 10, 1, 12) == "2026-09-29"                                                # 해는 같고 분기 폴더만 아직 없음
    edgar.days = ["20260929", "20261001"]
    assert at(2026, 10, 1, 23, 30) == "2026-10-01"


# ── 8-K 2.02 ─────────────────────────────────────────────────────────────
def feed(rows):
    e = "".join(f'<entry><title>{f} - CO ({c:010d}) (Filer)</title><link href="x"/><summary type="html">{s}</summary><updated>{at}</updated><id>urn:tag:sec.gov,2008:accession-number={a}</id></entry>' for a, f, c, at, s in rows)
    return f'<feed xmlns="http://www.w3.org/2005/Atom">{e}</feed>'


ACC = "0000000001-26-{:06d}".format
S202 = "Item 2.02: Results of Operations"


def test_scan_window_uses_previous_trading_day():
    f = lambda *a: R.scan_window(datetime(*a, tzinfo=ET))
    d, lo, hi = f(2026, 12, 21, 9, 0)                                                         # 월요일 아침 → 금요일 16시부터
    assert (d, lo.isoformat()[:16], hi.isoformat()[:19]) == ("2026-12-21", "2026-12-18T16:00", "2026-12-21T10:00:59")
    assert f(2026, 12, 21, 10, 5)[0] == "2026-12-21" and f(2026, 12, 21, 12, 0) is None
    assert f(2026, 12, 21, 16, 0)[0] == "2026-12-22" and f(2026, 12, 25, 12, 0)[0] == "2026-12-28"


def test_scan_8k_collects_only_original_item_202(env):
    R.save_universe("US", [dict(ticker=t, name=t, price=1.0, cap=9.0, turnover=1.0, rank=r, cik=c) for t, r, c in (("A", 1, 1), ("B", 2, 2), ("C", 3, 3), ("D", 4, 4), ("Z", 1200, 9))])
    sec, day = env["sec"], "2026-12-21"
    filler = lambda n0: [(ACC(n0 + i), "8-K", 500, "2026-12-20T12:00:00-05:00", "Item 8.01") for i in range(97)]
    p1 = feed([(ACC(1), "8-K", 1, "2026-12-21T07:00:00-05:00", S202), (ACC(2), "8-K/A", 2, "2026-12-21T07:00:00-05:00", S202), (ACC(3), "8-K", 9, "2026-12-21T07:00:00-05:00", S202)] + filler(1000))
    p2 = feed([(ACC(4), "8-K", 3, "2026-12-18T16:00:01-05:00", ""), (ACC(5), "8-K", 4, "2026-12-18T15:59:00-05:00", S202)])
    sec.pages = [p1, p2]
    row = R.scan_8k(datetime(2026, 12, 21, 8, 0, tzinfo=ET))
    assert not row["gap"] and {z[0]: z[2] for z in row["items"].values()} == {1: True, 3: None}         # 3 은 머리글을 아직 못 받음
    assert R.earn_reports(day) == ({1}, False)
    sec.files[f"{disc._filing_dir(3, ACC(4))}/{ACC(4)}.hdr.sgml"] = "<ITEMS>2.02\n<ITEMS>9.01"
    sec.pages = [feed([(ACC(6), "8-K", 2, "2026-12-21T10:00:59-05:00", S202), (ACC(7), "8-K", 4, "2026-12-21T10:01:00-05:00", S202)] + filler(2000)[:5])]
    R.scan_8k(datetime(2026, 12, 21, 10, 2, tzinfo=ET))
    assert R.earn_reports(day) == ({1, 2, 3}, True)                                            # 10시 1분에 접수된 것은 빠짐


def test_scan_8k_blocked_or_gap_means_no_trade(env):
    R.save_universe("US", [dict(ticker="A", name="A", price=1.0, cap=9.0, turnover=1.0, rank=1, cik=1)])
    sec, day = env["sec"], "2026-12-21"
    assert R.earn_reports(day) == (set(), False)
    assert R.scan_8k(datetime(2026, 12, 21, 8, 0, tzinfo=ET))["fail"] and f"rule_8k:{day}" not in env["ai_cache"].d
    full = feed([(ACC(i), "8-K", 1, "2026-12-21T07:00:00-05:00", S202) for i in range(100)])
    sec.pages = [full] * 15                                                                   # 끝까지 못 거슬러 감
    assert R.scan_8k(datetime(2026, 12, 21, 10, 2, tzinfo=ET), pages=3)["gap"] and not R.earn_reports(day)[1]


# ── 장 마감 계산에 넣을 자료 · 차례 ──────────────────────────────────────
def test_inputs_fit_the_rule_core(env, monkeypatch):
    n = 40
    R.save_universe("US", [dict(ticker=f"T{i:02d}", name="x", price=50.0, cap=5e10 - i * 1e9, turnover=1e8, rank=i + 1, cik=100 + i) for i in range(n)])
    for i in range(n):
        R.save_fund(100 + i, [dict(cik=100 + i, accn=a, form="10-Q", filed_date=d, period_end=e, fiscal_quarters=1, rev_ytd=v * (1 + i / 50), rev_prev_ytd=100.0, ni_ytd=10.0 + i, ni_prev_ytd=10.0, total_assets=100.0, rev_q=v, rev_q_prev=100.0, ni_q=9.0, ni_q_prev=10.0)
                              for a, d, e, v in (("a", "2026-08-01", "2026-06-30", 105.0), ("b", "2026-11-01", "2026-09-30", 110.0 if i else 101.0))])
    R.save_universe("KR", [dict(ticker=f"{i:05d}0.KS", name="x", price=1000.0, cap=5e9 + i * 1e9, turnover=1e8, rank=100 - i) for i in range(100)])
    cal = pd.bdate_range(end="2026-12-24", periods=289)
    rng = np.random.default_rng(1)
    def fake(part, start, end):
        out = {}
        for t in part:
            c = pd.Series(1000 * np.exp(np.cumsum(rng.normal(0, .01, len(cal)))), cal)[str(start):]
            out[t] = pd.DataFrame({"Close": c, "Adj Close": c, "Volume": 3e6 if t[0] == "T" else 3e5})
        return pd.concat(out, axis=1)
    monkeypatch.setattr(R, "_download", fake)
    x, names, bad, P = R.us_inputs("2026-12-24")
    r = RC.us_day(**x)
    assert len(names) == n and r["target"].all() and np.isfinite(r["score"]).sum() == 12 and bad == {"T00"}
    assert x["cap"] == pytest.approx(P["close"] * np.array([u.shares_outstanding for u in M.RuleUniverse.query.filter_by(market="US").order_by(M.RuleUniverse.cap_rank)]))
    x, names, _ = R.kr_inputs("2026-12-24")
    j = RC.kr_day(**x)
    assert len(names) == 100 and len(j) > 0 and (np.diff(x["cap"][j]) >= 0).all() and set(R.self_check(datetime(2026, 12, 26, 12, tzinfo=R.KST))) == {"US", "KR"}


def test_tick_does_one_job_at_a_time_and_keeps_going_after_failure(env, monkeypatch):
    done = []
    monkeypatch.setattr(R, "TICK_GAP", 0)
    for j, f in (("us", "refresh_us"), ("kr", "refresh_kr"), ("etf", "refresh_etf")):
        monkeypatch.setattr(R, f, lambda j=j: (done.append(j), 1 / 0 if j == "kr" else 5)[1])
    monkeypatch.setattr(R, "poll_index", lambda: done.append("index") or 0)
    monkeypatch.setattr(R, "scan_8k", lambda: done.append("8k"))
    monkeypatch.setattr(R, "self_check", lambda: done.append("check") or {"US": {}})
    now = datetime(2026, 12, 26, 12, tzinfo=R.KST)
    for _ in range(8): R.tick(now)
    assert done == ["us", "8k", "kr", "etf", "index"]                                         # 실패한 kr 은 30분 뒤에 다시, 점검은 kr 뒤에
    assert R.state()["us_day"] == "2026-12-24" and "ZeroDivisionError" in R.state()["errors"]["kr"]
    R._mem["retry"].clear()
    monkeypatch.setattr(R, "refresh_kr", lambda: 5)
    for _ in range(4): R.tick(now)
    assert done[-1] == "check" and "kr" not in R.state()["errors"] and R.state()["check"] == {"US": {}}
    n = len(done)
    monkeypatch.setenv("RULE_DATA", "0")
    assert R.tick(now) is None and len(done) == n


def test_self_check_never_repeats_after_a_crash(env, monkeypatch):
    """점검 도중 서버가 꺼지면(메모리 부족) 결과 없이 '시작함'만 남고, 다시 켜져도 돌지 않음"""
    monkeypatch.setattr(R, "TICK_GAP", 0)
    now, runs = datetime(2026, 12, 26, 12, tzinfo=R.KST), []
    monkeypatch.setattr(R, "poll_index", lambda: 0)
    monkeypatch.setattr(R, "scan_8k", lambda: None)
    saved = lambda: json.loads(env["ai_cache"].d["rule_data:state"])

    class Killed(BaseException):
        """프로세스가 그 자리에서 사라짐: 뒤의 저장이 하나도 안 됨"""

    def die():
        runs.append(saved().get("check_started"))
        raise Killed

    def boot():
        R._mem.update(last=0.0, scan=0.0, poll=0.0, retry={}, state=None, peak=None)
    monkeypatch.setattr(R, "self_check", die)
    R.save_state(us_day="2026-12-24", kr_day="2026-12-24", etf_day="2026-12-24")
    with pytest.raises(Killed):
        for _ in range(5): R.tick(now)
    assert len(runs) == 1 and runs[0] and "check" not in saved()                              # 돌기 전에 이미 저장돼 있었음
    for _ in range(3):
        boot()
        for _ in range(5): R.tick(now)
    assert len(runs) == 1 and saved()["check_started"] == runs[0]
    env["ai_cache"].d.clear()                                                                 # 표시를 저장하지 못하면 아예 시작하지 않음
    boot()
    R.save_state(us_day="2026-12-24", kr_day="2026-12-24", etf_day="2026-12-24")
    monkeypatch.setattr(env["ai_cache"], "put", lambda *a, **k: None)
    for _ in range(5): R.tick(now)
    assert len(runs) == 1


def test_closed_day_and_quiet_hours():
    f = lambda m, *a: R._closed_day(m, datetime(*a, tzinfo=ET if m == "US" else R.KST), 90)
    assert f("US", 2026, 12, 23, 17, 29) == "2026-12-22" and f("US", 2026, 12, 23, 17, 30) == "2026-12-23"
    assert f("US", 2026, 12, 24, 14, 30) == "2026-12-24"                                      # 반일장은 13시 마감
    assert f("KR", 2026, 12, 23, 17, 0) == "2026-12-23" and f("KR", 2026, 12, 26, 12, 0) == "2026-12-24"
    assert not R._quiet(datetime(2026, 12, 23, 10, 0, tzinfo=R.KST)) and R._quiet(datetime(2026, 12, 26, 12, 0, tzinfo=R.KST))


def test_reads_rule_numbers_and_never_trades():
    s = open(os.path.join(ROOT, "bots", "rule_data.py"), encoding="utf-8").read()
    assert all(w in s for w in ('RC.EARN["item"]', 'RC.EARN["form"]', 'RC.EARN["since"]', "RC.REPORT_DAYS", "RC.REV_TAGS", "RC.NI_TAGS", "RC.KR_ETF_TABS", "RC.KR_ETF_DROP"))
    assert not any(w in s for w in ("paper_buy", "paper_sell", "AiSignal", "BotPosition", "threading.Thread(", "notify"))


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
