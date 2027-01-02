"""커스텀 v2.9 PR 1B — 하루에 크게 움직인 종목 기록 (services/market_movers.py). 네트워크 없음."""
import logging
import os
import sys
from datetime import datetime
from types import SimpleNamespace as N

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import pandas as pd
import pytest
from flask import Flask
from sqlalchemy.pool import StaticPool

import models as M
import services.market_movers as MM

app = Flask(__name__)
app.config.update(SQLALCHEMY_DATABASE_URI="sqlite://", SQLALCHEMY_ENGINE_OPTIONS={"connect_args": {"check_same_thread": False}, "poolclass": StaticPool})
M.db.init_app(app)
T, TZ, BOX, WEB, ASKED, JOBS = M.MarketMoversDaily, MM.mh.TZ, {}, {}, [], []
DAY = "2026-12-28"                                                         # 월


def et(h, m=0, s=0, d=28, mo=12):
    return datetime(2026, mo, d, h, m, s, tzinfo=TZ["US"]).timestamp()


def kst(h, m=0, d=28, mo=12):
    return datetime(2026, mo, d, h, m, tzinfo=TZ["KR"]).timestamp()


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for d in (BOX, WEB):
        d.clear()
    ASKED.clear(), JOBS.clear()
    MM.init({"app": app, "db": M.db, "Movers": T, "submit": lambda f, *a: (JOBS.append(a[:2]), f(*a)),
             "ai_cache": N(get=lambda k, use_mem=True: BOX.get(k), put=lambda k, t, c, v, **kw: BOX.__setitem__(k, (dict(v), None)))})
    MM._mem.update(done=None, retry={}, after_at=0.0)
    MM._after.update(day=None, page=1, pages=72, rows={}, code={})
    monkeypatch.delenv("MARKET_MOVERS", raising=False)

    def web(url):
        ASKED.append(url)
        for k, v in WEB.items():
            if k in url:
                v = v(url) if callable(v) else v
                if isinstance(v, Exception):
                    raise v
                return v
        return {"stocks": [], "totalCount": 0}
    monkeypatch.setattr(MM, "_json", web)
    monkeypatch.setattr("yfinance.screen", lambda q, **kw: WEB["yahoo"](**kw) if "yahoo" in WEB else (_ for _ in ()).throw(RuntimeError("401")))
    ctx = app.app_context()
    ctx.push()
    M.db.drop_all(), M.db.create_all()
    yield
    M.db.session.remove()
    ctx.pop()


def nv(code, pct, px=2.0, to=1e6, cap=5e7, name=None, day=DAY, after=None, **kw):
    """네이버 목록 한 줄"""
    s = {"stockEndType": "stock", "symbolCode": code, "reutersCode": code + ".O", "stockNameEng": name or code + " Inc", "closePriceRaw": str(px), "fluctuationsRatio": str(pct),
         "fluctuationsRatioRaw": str(pct), "accumulatedTradingVolumeRaw": str(int(to / px)), "accumulatedTradingValueRaw": str(int(to)), "marketValueRaw": str(cap or ""), "localTradedAt": day + "T16:00:00-05:00"}
    if after:
        s["overMarketPriceInfo"] = {"tradingSessionType": "AFTER_MARKET", "overPrice": str(after[0]), "fluctuationsRatio": str(after[1]), "localTradedAt": (after[2] if len(after) > 2 else day) + "T17:00:00-05:00"}
    return {**s, **kw}


def yh(sym, pct, px=2.0, vol=5e5, cap=5e7, name=None, at=None, **kw):
    return {"symbol": sym, "longName": name or sym + " Inc", "exchange": "NCM", "quoteType": "EQUITY", "marketCap": cap, "regularMarketPrice": px, "regularMarketChangePercent": pct,
            "regularMarketPreviousClose": px / (1 + pct / 100), "regularMarketVolume": vol, "regularMarketTime": at or et(16), **kw}


def rows(session="regular"):
    M.db.session.expire_all()
    return {r.ticker: r for r in T.query.filter_by(session=session)}


# ── 보통주 판정 ─────────────────────────────────────────────────────────
@pytest.mark.parametrize("ticker,name,ok", [
    ("SXTC", "China SXT Pharmaceuticals Inc", True), ("BRK-B", "Berkshire Hathaway Inc Class B", True), ("GOOGL", "Alphabet Inc. Class A", True), ("CIG-C", "Companhia Energ ADR Reptg One Ord Shs", True),
    ("ENRD", "Einride AB (publ) American Depositary Shares", True), ("EPD", "Enterprise Products Partners Units", True), ("BBD", "Banco Bradesco ADR Reptg 1 Pref Shs", True), ("PFBC", "Preferred Bank", True),
    ("FVN", "Future Vision II Acquisition Corp", True), ("JPC", "Nuveen Preferred & Income Opportunities Fund", True),
    ("PSNYW", "Polestar Automotive Holding UK PLC", False), ("IONQ-WT", "IonQ, Inc.", False), ("ABCD", "ABCD Holdings Warrants", False), ("RFAIR", "RF Acquisition Corp II", False), ("AIIA-RI", "AI Infrastructure", False),
    ("BPACU", "Blueport Acquisition Units", False), ("BIII-UN", "Black Spade Acquisition III", False), ("GLU-PA", "Gabelli", False), ("NFEGP", "New Fortress Energy", False), ("STRC", "Strategy Variable Rate Perpetual Stretch Prf Shs Series A", False),
    ("BHFAN", "Brighthouse Financial 1000 DS Repstg Non Cum Pfd Ser C", False), ("AXMVV", "Axiom Solutions International Inc.", False), ("RWTN", "Redwood Trust 9 125 Senior Notes Due 2029", False), ("DDT", "Dillards Capital Trust I 7.50% Capital Securities", False)])
def test_is_common_stock(ticker, name, ok):
    assert MM.is_common_stock(ticker, name) is ok


def test_one_spelling_for_both_sources():
    assert [MM.yahoo_ticker(x) for x in ("AAPL", "GLU PRA", "BIII U", "AIIA RT", "XYZ WS", "XYZ WSA", "BRK.B", "HVT A")] == ["AAPL", "GLU-PA", "BIII-UN", "AIIA-RI", "XYZ-WT", "XYZ-WTA", "BRK-B", "HVT-A"]
    assert [MM.cap_bucket(c) for c in (3e12, 5e10, 5e9, 5e8, 1e7, None)] == ["mega", "large", "mid", "small", "micro", None]
    assert [MM.threshold(b, "regular") for b in ("mega", "large", "mid", "small", "micro", None)] == [3, 5, 7, 10, 15, 15] and [MM.threshold(b, "after") for b in ("mega", "micro")] == [2, 8]


# ── 본장 마감 ───────────────────────────────────────────────────────────
def test_close_saves_the_small_gainers_within_a_minute():
    up = [nv("LOWT", 60, to=2e5), nv("HIGH", 40, to=5e6), nv("GLU PRA", 30, name="Gabelli Pref Shs", to=3e5), nv("ZZZZR", 28, name="ZZ Rights", cap=None), nv("DUST", 25, to=9e4), nv("OLDD", 22, day="2026-12-24"),
          nv("ETFX", 20, stockEndType="etf"), nv("EDGE", 16), nv("MEGA", 3.1, cap=3e12), nv("LARG", 4.9, cap=5e10), nv("TINY", 2.9)]
    WEB["/up?page=1&"] = {"stocks": up}
    WEB["/down?page=1&"] = {"stocks": [nv("FALL", -20), nv("MILD", -9), nv("LAST", -1)]}
    assert MM.tick(et(15, 59, 50)) is None and MM.tick(et(16, 0, 3)) is None and not ASKED
    assert MM.tick(et(16, 0, 8)) == ("close", DAY)                          # 야후가 막혀도(여기서는 401) 네이버만으로
    R = rows()
    assert set(R) == {"LOWT", "HIGH", "GLU-PA", "ZZZZR", "EDGE", "MEGA", "FALL"} and {t for t in R if not R[t].is_common} == {"GLU-PA", "ZZZZR"}
    r = R["LOWT"]
    assert (r.trade_date, r.market, r.close_price, r.change_pct, r.turnover_usd, r.cap_bucket, r.sample_interval_sec, r.name) == (DAY, "US", 2.0, 60, 200000, "micro", 0, "LOWT Inc") and r.prev_close == 1.25
    got = T.query.filter(T.session == "regular", T.change_pct >= 16, T.turnover_usd.between(2e5, 5e6), T.is_common.is_(True)).all()
    assert {x.ticker for x in got} == {"LOWT", "HIGH", "EDGE"}
    assert MM.tick(et(16, 0, 20)) is None and len(ASKED) == 2               # 끝난 일은 다시 하지 않음 · 문턱 아래가 나오면 다음 쪽을 안 받음


def test_yahoo_values_win_and_running_again_updates_in_place():
    WEB["/up?page=1&"] = {"stocks": [nv("AAA", 91.73, px=.79), nv("BBB", 20), nv("X", 1)]}
    WEB["/down?page=1&"] = {"stocks": [nv("Y", -1)]}
    calls = []

    def screen(**kw):
        calls.append(kw)
        return {"total": 6, "quotes": [yh("AAA", 91.9, px=.788, vol=3e6), yh("CCC-WT", 50, name="CCC Corp"), yh("OTCX", 40, exchange="PNK"), yh("STAL", 30, at=et(16, d=24)), yh("THIN", 30, vol=10), yh("DDDDW", 18)]}
    WEB["yahoo"] = screen
    MM.tick(et(16, 0, 8))
    R = rows()
    assert set(R) == {"AAA", "BBB", "CCC-WT", "DDDDW"} and R["AAA"].close_price == .788 and [R[t].is_common for t in sorted(R)] == [True, True, False, False]
    assert calls[0]["sortField"] == "percentchange" and len(calls) == 1
    ids, R["AAA"].next_open = {t: r.id for t, r in R.items()}, .5
    M.db.session.commit()
    WEB["yahoo"] = lambda **kw: {"total": 1, "quotes": [yh("AAA", 95, px=.8, vol=4e6)]}
    assert MM.tick(et(16, 20, 5)) == ("final", DAY)                         # 마감 단일가 반영
    R = rows()
    assert {t: r.id for t, r in R.items()} == ids and (R["AAA"].close_price, R["AAA"].change_pct, R["AAA"].next_open) == (.8, 95, .5)


def test_failed_close_is_retried_soon_and_never_raises():
    WEB["/up?"] = RuntimeError("막힘")
    WEB["/down?"] = {"stocks": [nv("Y", -1)]}
    t = et(16, 0, 8)
    assert MM.tick(t) == ("close", DAY) and not rows() and MM.tick(t + 5) is None
    WEB["/up?"] = {"stocks": [nv("OLD", 30, day="2026-12-24"), nv("X", 1)]}
    assert MM.tick(t + 20) == ("close", DAY) and "close" not in MM._done()  # 아직 어제 목록이면 끝난 것으로 치지 않음
    WEB["/up?"] = {"stocks": [nv("AAA", 30), nv("X", 1)]}
    MM.tick(t + 45)
    assert set(rows()) == {"AAA"} and MM._done()["close"] == DAY and not MM._JOB.locked()
    MM.D["submit"] = lambda *a: 1 / 0
    assert MM.tick(et(16, 30)) is None and not MM._JOB.locked()             # 예외가 다른 루프로 새지 않고 자리도 비움


def test_early_close_holiday_and_restart():
    WEB["/up?"] = {"stocks": [nv("AAA", 30, day="2026-12-24"), nv("X", 1)]}
    WEB["/down?"] = {"stocks": [nv("Y", -1)]}
    assert MM.mh.session_window("US", datetime(2026, 12, 24).date())[1] == (13, 0)
    MM._mem["done"] = {"halt": "2026-12-25", "fill_KR": "2026-12-25"}
    assert MM.tick(et(12, 59, d=24)) is None and MM.tick(et(13, 0, 6, d=24)) == ("close", "2026-12-24") and T.query.one().trade_date == "2026-12-24"
    assert MM.tick(et(16, 0, 8, d=25)) is None                              # 성탄절
    MM._mem.update(done=None)                                               # 재시작해도 다시 하지 않음
    assert MM._done()["close"] == "2026-12-24"
    WEB["/up?"] = {"stocks": [nv("AAA", 30), nv("X", 1)]}
    assert MM.tick(et(16, 40)) == ("close", DAY) and MM._done()["final"] == DAY      # 늦게 켜졌으면 한 번으로 둘 다


def test_switch_off_and_one_job_at_a_time(monkeypatch):
    held = []
    MM.D["submit"] = lambda *a: held.append(a)
    assert MM.tick(et(16, 0, 8)) == ("close", DAY) and MM.tick(et(16, 0, 18)) is None and len(held) == 1
    MM._JOB.release()
    monkeypatch.setenv("MARKET_MOVERS", "0")
    assert MM.tick(et(16, 0, 28)) is None and len(held) == 1


# ── 애프터장 ────────────────────────────────────────────────────────────
def test_after_hours_sampling():
    MM._mem["done"] = {"close": DAY, "final": DAY}
    P = {1: [nv("MEGA", 0, px=100, cap=3e12, after=(102, 2)), nv("LARG", 0, cap=5e10, after=(2.05, 2.5))], 2: [nv("MICR", 5, after=(1.8, -10)), nv("OLDA", 5, after=(1.8, -10, "2026-12-24")), nv("NONE", 5)]}
    WEB["marketValue"] = lambda u: {"totalCount": 200, "stocks": P[int(u.split("page=")[1].split("&")[0])]}
    WEB["polling"] = {"datas": [nv("MICR", 5, after=(1.96, -2)), nv("MEGA", 0, after=(104, 4))]}
    assert MM.tick(et(16, 0, 30)) is None and MM.tick(et(16, 1)) == ("after", DAY)
    R = rows("after")
    assert set(R) == {"MEGA", "MICR"} and (R["MEGA"].prev_close, R["MEGA"].close_price, R["MEGA"].change_pct) == (100, 104, 4)
    r = R["MICR"]                                                           # 문턱을 넘었다가 돌아와도 남고 값은 마지막 것
    assert (r.change_pct, r.close_price, r.sample_interval_sec, r.volume, r.turnover_usd, r.cap_bucket) == (-2, 1.96, 60, None, None, "micro")
    assert MM.tick(et(16, 1, 20)) is None and MM.tick(et(16, 2)) == ("after", DAY) and T.query.count() == 2
    WEB["polling"] = {"datas": []}
    MM._after.update(day=None)
    MM.collect_after(DAY)
    assert rows("after")["MICR"].sample_interval_sec == 60                  # 두 쪽이면 한 바퀴 = 1분
    assert MM.tick(et(20, 0, 30)) is None and max(u.count(".O") for u in ASKED) <= MM.AFTER_TOP


def test_after_hours_request_budget():
    P = [nv(f"A{chr(65 + i // 26)}{chr(65 + i % 26)}", 0, cap=5e10, after=(3, 50 + i)) for i in range(40)]
    WEB["marketValue"] = lambda u: {"totalCount": 7042, "stocks": P}
    WEB["polling"] = {"datas": []}
    MM.collect_after(DAY)
    assert len(ASKED) == MM.AFTER_PAGES + 1 and ASKED[-1].count(".O") == MM.AFTER_TOP and MM._after["page"] == 7 and rows("after")["AAA"].sample_interval_sec == 720


# ── 다음 거래일 시가 · 종가 ─────────────────────────────────────────────
def frame(bars):
    """{티커: {날짜: (시, 종, 거래량, 분할)}} → yfinance 모양"""
    days = sorted({d for b in bars.values() for d in b})
    z = {(t, c): [b.get(d, (None, None, None, 0))[i] for d in days] for t, b in bars.items() for i, c in enumerate(("Open", "Close", "Volume", "Stock Splits"))}
    return pd.DataFrame(z, index=pd.to_datetime(days))


def add(ticker, day, market="US", session="regular"):
    M.db.session.add(T(trade_date=day, market=market, session=session, ticker=ticker, is_common=True, close_price=1))
    M.db.session.commit()


def test_fill_next_open_and_close(monkeypatch):
    for z in (("AAA", "2026-12-24"), ("AAA", "2026-12-24", "US", "after"), ("AAA", DAY), ("RSPL", "2026-12-24"), ("GONE", "2026-12-24"), ("AAA", "2026-12-10"), ("005930.KS", "2026-12-24", "KR", "halt")):
        add(*z)
    asked = []

    def dl(ts, start, end):
        asked.append((ts, start, end))
        return frame({"AAA": {"2026-12-24": (1, 1, 5, 0), DAY: (1.5, 1.7, 9, 0)}, "RSPL": {"2026-12-24": (10, 10, 5, 0), DAY: (12, 8, 9, .1)}})
    monkeypatch.setattr(MM, "_download", dl)
    MM._mem["done"] = {"close": DAY, "final": DAY, "halt": "2026-12-29", "fill_KR": "2026-12-29"}
    assert MM.tick(et(20, 9)) is None and MM.tick(et(20, 10)) == ("fill_US", DAY)
    M.db.session.expire_all()
    v = {(r.ticker, r.trade_date, r.session): (r.next_open, r.next_close) for r in T.query}
    assert v["AAA", "2026-12-24", "regular"] == v["AAA", "2026-12-24", "after"] == (1.5, 1.7)            # 성탄절 · 주말을 건너뛴 다음 거래일
    assert v["RSPL", "2026-12-24", "regular"] == (1.2, .8)                  # 10:1 병합은 trade_date 때의 주식 수로
    assert v["AAA", DAY, "regular"] == v["GONE", "2026-12-24", "regular"] == v["AAA", "2026-12-10", "regular"] == v["005930.KS", "2026-12-24", "halt"] == (None, None)
    assert asked == [(["AAA", "GONE", "RSPL"], "2026-12-24", "2026-12-29")] and MM.tick(et(20, 11)) is None


def test_fill_skips_still_halted_and_reports_a_bad_download():
    add("001570.KS", "2026-12-24", "KR", "halt"), add("000020.KS", "2026-12-24", "KR", "halt")
    dl = lambda ts, a, b: frame({"001570.KS": {DAY: (9900, 9900, 0, 0)}, "000020.KS": {DAY: (100, 70, 50, 0)}})
    assert MM.fill_next("KR", DAY, dl) == 1 and [rows("halt")[t].next_open for t in ("001570.KS", "000020.KS")] == [None, 100]
    for i in range(12):
        add(f"B{chr(65 + i)}", "2026-12-24")
    with pytest.raises(RuntimeError):
        MM.fill_next("US", DAY, lambda ts, a, b: frame({"BA": {DAY: (1, 1, 1, 0)}}))


# ── 한국 거래정지 ───────────────────────────────────────────────────────
def kr(code, stop="Y", so="0", ty="ST", name="종목", rate="0.0", chg="0", px="8550"):
    return {"itemcode": code, "itemname": name, "sosok": so, "type": ty, "tradeStopYn": stop, "nowPrice": px, "prevChangePrice": chg, "prevChangeRate": rate, "tradeVolume": "0", "tradeAmount": "0"}


def test_kr_halts_are_saved_whatever_the_change():
    full = [kr(f"{i:06d}", "N", rate="29.9") for i in range(500)]
    last = [kr("020560", name="아시아나항공"), kr("114190", so="1", rate="1.0", chg="80", px="8080"), kr("482680", so="1", name="미래에셋비전스팩7호"), kr("348950", ty="RT"), kr("000885"), kr("222670", so="2")]
    WEB["domestic"] = lambda u: last if "startIdx=5" in u else full
    MM._mem["done"] = {"close": DAY, "final": DAY, "fill_US": DAY, "fill_KR": DAY}
    assert MM.tick(kst(15, 39)) is None and MM.tick(kst(15, 40)) == ("halt", DAY)
    R = rows("halt")
    assert set(R) == {"020560.KS", "114190.KQ", "482680.KQ", "348950.KS", "000885.KS"} and {t for t in R if R[t].is_common} == {"020560.KS", "114190.KQ"} and len(ASKED) == 6
    r = R["114190.KQ"]
    assert (r.market, r.prev_close, r.close_price, r.change_pct, r.turnover_usd, r.turnover_krw, r.cap_bucket) == ("KR", 8000, 8080, 1, None, 0, None)
    MM.collect_halts(DAY)
    assert T.query.count() == 5
    WEB["domestic"] = lambda u: last
    with pytest.raises(RuntimeError):
        MM.collect_halts(DAY)                                               # 목록이 덜 왔으면 적지 않음


def test_kr_surge_is_saved_next_to_the_halts(monkeypatch):
    """거래정지 줄과 따로, 오른 보통주 가운데 상장 252거래일이 지난 것만 regular 로"""
    up = lambda c, rate="20.0", px="5000", to="40000000000", stop="N", **kw: {**kr(c, stop, rate=rate, chg="800", px=px, **kw), "tradeAmount": to, "manageStatusGb": "0", "listedDate": "20200101"}
    L = [up("100010"), up("100020", so="1"), up("100030", rate="14.9"), up("100040", to="29900000000"), up("100050", px="999"), up("100060", stop="Y"), up("100070", ty="RT"), up("100085"), {**up("100090"), "manageStatusGb": "1"}, up("100100"), {**up("100110"), "listedDate": "20261224"}]
    full, n, asked = [kr(f"{i:06d}", "N") for i in range(500)], {"100010.KS": 252, "100020.KQ": 251, "100100.KS": 251}, []
    WEB["domestic"] = lambda u: L if "startIdx=5" in u else full
    days = [str(d.date()) for d in pd.bdate_range(end="2026-12-25", periods=252)]

    def dl(ts, start, end):
        asked.append((ts, start, end))
        assert not M.db.session().in_transaction()                        # 일봉을 받는 동안 DB 연결을 잡지 않음
        F = frame({t: {d: (1, 1, 1, 0) for d in days[-n[t]:]} for t in ts if t in n})
        return F
    n["100100.KS"] = 250                                                   # 오늘까지 251일
    assert MM.collect_halts(DAY, dl) == 1
    R = rows("regular")
    assert set(R) == {"100010.KS", "100020.KQ"} and set(rows("halt")) == {"100060.KS"}      # 오늘 봉이 아직 없어도 오늘을 셈
    r = R["100010.KS"]
    assert (r.market, r.change_pct, r.close_price, r.turnover_krw, r.is_common) == ("KR", 20, 5000, 4e10, True)
    assert asked == [(["100010.KS", "100020.KQ", "100100.KS", "100110.KS"], "2025-11-23", "2026-12-29")]


def test_kr_surge_download_failure_is_raised(monkeypatch):
    L = [{**kr("100010", "N", rate="20", chg="800"), "tradeAmount": "40000000000", "listedDate": "20200101"}, kr("100060")]
    WEB["domestic"] = lambda u: L if "startIdx=5" in u else [kr(f"{i:06d}", "N") for i in range(500)]
    with pytest.raises(OSError):
        MM.collect_halts(DAY, lambda *k: (_ for _ in ()).throw(OSError("끊김")))
    with pytest.raises(RuntimeError):
        MM.collect_halts(DAY, lambda *k: pd.DataFrame())                   # 오래된 종목의 일봉이 비어 옴
    assert set(rows("halt")) == {"100060.KS"} and rows("regular") == {}
    monkeypatch.setattr(MM, "_download", lambda *k: (_ for _ in ()).throw(OSError("끊김")))
    MM._mem["done"] = {"close": DAY, "final": DAY, "fill_US": DAY, "fill_KR": DAY}
    assert MM.tick(kst(15, 40)) == ("halt", DAY) and "halt" not in MM._mem["done"]
    assert MM.tick(kst(15, 41)) is None and MM.tick(kst(16, 11)) == ("halt", DAY)      # 30분 뒤 다시

# ── 저장소 · 연결 ───────────────────────────────────────────────────────
def test_postgres_upsert_sql():
    from sqlalchemy.dialects import postgresql
    from unittest.mock import MagicMock
    s = MagicMock()
    s.get_bind.return_value.dialect.name = "postgresql"
    MM.D["db"] = N(session=s)
    MM.save(DAY, "US", "regular", [dict(ticker="AAA", close_price=1.0), dict(ticker="AAA", close_price=2.0)])
    q = str(s.execute.call_args[0][0].compile(dialect=postgresql.dialect()))
    assert "ON CONFLICT (trade_date, market, session, ticker) DO UPDATE" in q and "close_price = excluded.close_price" in q and "created_at = " not in q and "next_open = " not in q and s.execute.call_count == 1


def test_wired_to_two_loops_and_independent_of_frozen_files():
    import app as A
    src = open(os.path.join(ROOT, "services", "market_movers.py"), encoding="utf-8").read()
    assert "rule_data" not in src and "import bots" not in src and "from bots" not in src and "Thread(" not in src
    t = open(os.path.join(ROOT, "app.py"), encoding="utf-8").read()
    assert t.count("market_movers.tick()") == 2 and callable(A.arena_exchange.D["after_tick"])


def test_thin_day_but_big_evening_jump_is_kept():
    """본장 거래대금이 적어도 애프터장에 10% 넘게 오른 종목은 저녁 기록에 남음 (본장 기록은 그대로)"""
    f = lambda pct, ses: MM.naver_row(nv("AAA", 20, to=5e4, after=(2.5, pct)), DAY, ses)
    assert f(25, "after") and f(9, "after") is None and f(25, "regular") is None
