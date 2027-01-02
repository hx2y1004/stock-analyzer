"""sa-v305 일본(.T) · 홍콩(.HK) 종목 — 장 시간 · 휴장일 · 지연 표시 · 모의투자 통화 (네트워크 없음).

실행:  python -m pytest tests/test_asia_market_sa305.py -q
"""
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pandas as pd
import pytest
from flask_login import login_user
from asset_ver import sw_ver, ver

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
for _k in ("BOT_SCHEDULER", "SECTORMAP_SCHEDULER", "SCREENER_SCHEDULER", "TRENDS_SCHEDULER"):
    os.environ.setdefault(_k, "0")
os.environ.setdefault("DISCLOSURES_ENABLED", "0")
os.environ.setdefault("FLASK_SECRET_KEY", "test-only-key")

import app as A  # noqa: E402
import market.market_hours as MH  # noqa: E402
from services import stock_alerts, toss_api  # noqa: E402

KST = ZoneInfo("Asia/Seoul")
need_node = pytest.mark.skipif(not shutil.which("node"), reason="node 없음")


def _read(*p):
    with open(os.path.join(ROOT, *p), encoding="utf-8") as f:
        return f.read()


def kst(h, m=0, d=28, mo=12, y=2026):
    return datetime(y, mo, d, h, m, tzinfo=KST)


# 평일 휴장일 — 2025 · 2026 은 Yahoo 의 실제 거래일(종목 2개씩)과 대조한 목록, 2027 은 거래소 · 홍콩 정부 발표
HOLIDAYS = {
    ("JP", 2025): "0101 0102 0103 0113 0211 0224 0320 0429 0505 0506 0721 0811 0915 0923 1013 1103 1124 1231",
    ("JP", 2026): "0101 0102 0112 0211 0223 0320 0429 0504 0505 0506 0720 0811 0921 0922 0923 1012 1103 1123 1231",
    ("JP", 2027): "0101 0111 0211 0223 0322 0429 0503 0504 0505 0719 0811 0920 0923 1011 1103 1123 1231",
    ("HK", 2025): "0101 0129 0130 0131 0404 0418 0421 0501 0505 0701 1001 1007 1029 1225 1226",
    ("HK", 2026): "0101 0217 0218 0219 0403 0406 0407 0501 0525 0619 0701 1001 1019 1225",
    ("HK", 2027): "0101 0208 0209 0326 0329 0405 0513 0609 0701 0916 1001 1008 1227",
}


@pytest.mark.parametrize("key", HOLIDAYS)
def test_holidays(key):
    m, y = key
    days = [date(y, 1, 1) + timedelta(days=i) for i in range(365)]
    assert " ".join(f"{d:%m%d}" for d in days if d.weekday() < 5 and not MH.is_trading_day(m, d)) == HOLIDAYS[key]


def test_half_days_and_years_without_table():
    assert MH.session_window("HK", date(2026, 12, 24)) == MH.session_window("HK", date(2027, 2, 5)) == ((9, 30), (12, 0))
    assert MH.session_window("HK", date(2026, 12, 28)) == ((9, 30), (16, 0))
    assert not MH.is_trading_day("HK", date(2030, 4, 19)) and MH.is_trading_day("HK", date(2030, 4, 18))   # 표가 없어도 부활절은 계산


def test_market_of_and_sessions():
    assert [MH.market_of(t) for t in ("8031.T", "0700.HK", "005930.KS", "293490.KQ", "AAPL", "T", "BRK-B")] == ["JP", "HK", "KR", "KR", "US", "US", "US"]
    ses = lambda m, *hm: [MH.asia_session(m, kst(*x)) for x in hm]
    assert ses("JP", (8, 59), (9, 0), (11, 30), (12, 30), (15, 30), (16, 0)) == ["closed", "regular", "lunch", "regular", "closing", "closed"]
    assert ses("HK", (10, 29), (10, 30), (13, 0), (14, 0), (17, 0), (17, 30)) == ["closed", "regular", "lunch", "regular", "closing", "closed"]
    assert MH.asia_session_window("HK", kst(11)) == "10:30~13:00" and MH.asia_session_window("JP", kst(11, 40)) == "11:30~12:30"
    assert MH.is_market_open("JP", kst(12)) and not MH.is_market_open("JP", kst(15, 30))      # 점심에도 그날 장은 안 끝남
    assert MH.asia_session("HK", kst(13, 0, 24)) == "closing" and MH.asia_session("HK", kst(14, 0, 24)) == "closed"   # 반일장엔 점심 · 오후장 없음
    assert MH.asia_session("JP", kst(10, 0, 31)) == "closed"
    assert MH.next_session_info("JP", kst(15, 40)) == ("2026-12-28T16:00:00+09:00", 1200)
    assert MH.us_session(kst(11)) == "overnight" and MH.kr_session(kst(11)) == "regular"       # 한 · 미 판정은 그대로


def test_response_fields(monkeypatch):
    # 시각을 평일 11:00 KST(도쿄 · 홍콩 모두 오전장)로 고정 — 세션만 바꾸면 개장 전에 돌릴 때 구간 계산이 실제 시계를 읽어 실패한다
    local = MH._local
    monkeypatch.setattr(MH, "_local", lambda m, now=None: local(m, now or kst(11)))
    for t, window in (("8031.T", "09:00~11:30"), ("0700.HK", "10:30~13:00")):
        assert A._us_session_fields(t) == {"us_session": None, "us_session_kst": None}
        f = A._asia_session_fields(t)
        assert f == {"asia_session": "regular", "asia_session_kst": window, "quote_delay_min": 15}
        assert A._cur_session(t) == "regular" and A._ext_quote(t) is None
        assert not toss_api.is_eligible(t)
    assert set(A._asia_session_fields("AAPL").values()) == set(A._asia_session_fields("005930.KS").values()) == {None}
    assert A._us_session_fields("AAPL")["us_session"] and toss_api.is_eligible("AAPL") and toss_api.is_eligible("BRK.B")


def test_regular_close_uses_local_day():
    """도쿄 14시는 뉴욕으로 다음 날이 되는 시각이라 예전에는 오늘 봉을 어제 것으로 봤다."""
    df = pd.DataFrame({"Close": [4700.0, 4763.0, 4770.0]}, index=pd.DatetimeIndex(["2026-12-24", "2026-12-25", "2026-12-28"], tz="Asia/Tokyo"))
    f = lambda now, is_open: A.regular_session_close(df, False, is_open, now, market="JP")[:3]
    assert f(kst(16), False) == (4770.0, 4763.0, False)
    assert f(kst(8, 0, 28), False) == (4763.0, 4700.0, True)


# ── 모의투자 ──────────────────────────────────────────────────────────────────
@pytest.fixture()
def user(monkeypatch):
    monkeypatch.setattr(A, "_get_usd_krw_rate", lambda: 1400.0)
    monkeypatch.setattr(A, "_fx_to_krw", lambda c: {"JPY": 9.0, "HKD": 180.0}.get(c))
    with A.app.app_context():
        A.db.create_all()
        u = A.User(email="asia305@example.invalid", provider="t", provider_id="asia305", cash_balance=100_000_000.0, initial_capital=100_000_000.0)
        A.db.session.add(u)
        A.db.session.commit()
        uid = u.id
        try:
            yield u
        finally:
            A.db.session.rollback()
            for M in (A.PaperHolding, A.Transaction, A.AssetSnapshot, A.UserBadge):
                M.query.filter_by(user_id=uid).delete()
            A.User.query.filter_by(id=uid).delete()
            A.db.session.commit()


@pytest.mark.parametrize("ticker,cur,rate", [("8031.T", "JPY", 9.0), ("0700.HK", "HKD", 180.0), ("AAPL", "USD", 1400.0), ("005930.KS", "KRW", 1.0)])
def test_buy_and_sell_in_own_currency(user, ticker, cur, rate):
    tx, err = A.paper_buy(user, ticker, "종목", 10, 1000.0)
    assert err is None and (tx.currency, tx.exchange_rate, tx.amount_krw) == (cur, rate, 10_000 * rate)
    assert user.cash_balance == 100_000_000 - 10_000 * rate * 1.001
    tx, err = A.paper_sell(user, ticker, 10, 1100.0)
    assert err is None and tx.amount_krw == round(11_000 * rate) and tx.realized_pnl_krw == round(1_000 * rate) and tx.exchange_rate == rate


def test_old_dollar_holding_stays_consistent(user):
    """예전에 달러로 계산돼 산 일본 종목: 파는 것은 산 기준(달러) 그대로, 더 사는 것은 막는다."""
    A.db.session.add(A.PaperHolding(user_id=user.id, ticker="8031.T", name="미쓰이", quantity=2, purchase_price=4000.0, currency="USD"))
    A.db.session.commit()
    before = user.cash_balance
    tx, err = A.paper_buy(user, "8031.T", "미쓰이", 1, 4000.0)
    assert tx is None and "먼저 모두 매도" in err and user.cash_balance == before
    tx, err = A.paper_sell(user, "8031.T", 2, 4000.0)
    assert err is None and tx.amount_krw == 4000 * 2 * 1400


def test_dashboard_and_ranking_value(user, monkeypatch):
    A.paper_buy(user, "8031.T", "미쓰이", 100, 4000.0)
    monkeypatch.setattr(A, "_fetch_current_prices", lambda ts: {t: 4400.0 for t in ts})
    monkeypatch.setattr(A.splits, "check_user", lambda *a, **k: None)
    monkeypatch.setitem(A._RT_TOTAL_CACHE, "data", None)
    assert A._realtime_total_map([user])[user.id]["total"] == pytest.approx(user.cash_balance + 4400 * 100 * 9.0)
    A._RT_TOTAL_CACHE["data"] = None
    with A.app.test_request_context("/api/trading/dashboard"):
        login_user(user)
        d = A.trading_dashboard().get_json()
    p = d["positions"][0]
    assert (p["currency"], p["value_krw"], p["pnl_krw"], p["pnl_pct"]) == ("JPY", 3_960_000, 360_000, 10.0) and d["fx_rates"] == {"JPY": 9.0}


def test_auto_exit_runs_in_own_market(user, monkeypatch):
    A.paper_buy(user, "8031.T", "미쓰이", 1, 4000.0)
    h = A.PaperHolding.query.filter_by(user_id=user.id).first()
    h.target_price = 4500.0
    A.db.session.commit()
    monkeypatch.setattr(A.notifier, "notify_user", lambda *a, **k: note.append(a))
    note = []
    q = {"8031.T": 4600.0}
    assert A.paper_auto_exits("US", q)["closed"] == A.paper_auto_exits("KR", q)["closed"] == A.paper_auto_exits("HK", q)["closed"] == 0
    assert A.paper_auto_exits("JP", q)["closed"] == 1
    assert "¥4,600" in note[0][3] and "¥4,500 도달" in A.Transaction.query.filter_by(user_id=user.id, type="sell").first().note


def test_asia_tick_follows_local_hours(monkeypatch):
    seen = []
    monkeypatch.setattr(A, "paper_auto_exits", lambda m: seen.append(m))
    monkeypatch.setattr(A.stock_alerts, "check_prices", lambda m: seen.append(m + "a"))
    A._ASIA_SLOT.clear()

    def at(*hm):
        seen.clear()
        A._asia_exits_tick(kst(*hm))
        return list(seen)
    assert at(9, 10) == []                                    # 개장 직후엔 어제 종가라 확인하지 않음
    assert at(9, 25) == ["JP", "JPa"] and at(9, 26) == []     # 5분에 한 번
    assert at(11, 0) == ["JP", "JPa", "HK", "HKa"]
    assert at(15, 45) == ["JP", "JPa", "HK", "HKa"]           # 마감 직전 체결은 15분 뒤에 들어온다
    assert at(17, 15) == ["HK", "HKa"] and at(17, 25) == []
    A._ASIA_SLOT.clear()
    assert "_stock_alert_events" == A.bot_engine.D["stock_alert_events"].__name__


def test_alert_market_and_currency():
    assert [stock_alerts.market_of(t) for t in ("8031.T", "0700.HK", "AAPL", "005930.KS")] == ["JP", "HK", "US", "KR"]
    assert [stock_alerts.fmt_px(4775, t) for t in ("8031.T", "0700.HK", "AAPL", "005930.KS")] == ["¥4,775", "HK$4,775.00", "$4,775.00", "4,775원"]


# ── 화면 ──────────────────────────────────────────────────────────────────────
def _fn(src, name):
    return re.search(r"^(?:async )?function " + name + r"\(.*?^\}|^function " + name + r"\(.*\}$", src, re.S | re.M).group(0)


def _node(js):
    r = subprocess.run(["node", "-"], input=js, capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr[-2000:]
    return json.loads(r.stdout)


@need_node
def test_detail_badge_and_money():
    src = _read("static", "js", "main.js")
    consts = "\n".join(x for x in src.splitlines() if re.match(r"const _(US_EXT_SESSIONS|KR_EXT_SESSIONS|EXT_SES_LABEL|US_SESSION_LABEL) ", x))
    js = consts + "\n" + "\n".join(_fn(src, n) for n in ("_curSym", "_money", "fmt", "_hasExtRow", "_stockPollMs", "_rateTxt", "_esc", "_formatBarTimestamp", "_freshnessHtml")) + r"""
const base = { currency: 'JPY', quote_delay_min: 15, data_timestamp: '2026-12-28T00:00:00+09:00', regular_close: 4763 };
const t = (ses, kst, open) => { const s = Object.assign({}, base, { asia_session: ses, asia_session_kst: kst, is_market_open: open }); return [_freshnessHtml(s).replace(/<[^>]+>/g, '|').replace(/\|+/g, '|'), _stockPollMs(s)]; };
console.log(JSON.stringify({ r: t('regular', '09:00~11:30', true), l: t('lunch', '11:30~12:30', true), e: t('closing', null, false), c: t('closed', null, false),
  m: [fmt(4775, 'JPY'), fmt(-12.5, 'JPY'), fmt(355, 'HKD'), fmt(345.6, 'USD'), fmt(181234, 'KRW')] }));"""
    o = _node(js)
    assert o["r"] == ["|장중 · 15분 지연|KST 09:00~11:30|·|1분 갱신|", 60000]
    assert o["l"] == ["|점심 휴장|KST 11:30~12:30|·|15분 지연|·|1분 갱신|", 60000]
    assert o["e"] == ["|장 마감|15분 지연|·|1분 갱신|", 60000]
    assert o["c"][0].startswith("|장 마감|12/28 (월) 기준") and o["c"][1] == 0
    assert o["m"] == ["¥4,775", "-¥12.5", "HK$355.00", "345.60", "181,230원"]


@need_node
def test_trading_money():
    src = _read("static", "js", "trading.js")
    head = src[src.index("const fmtKRW"):src.index("let _toastT")]
    js = "let dashboardData = { exchange_rate: 1400, fx_rates: { JPY: 9 } };\n" + head + "\n".join(_fn(src, n) for n in ("_convCur", "_priceKRW", "_fxRowHTML")) + r"""
const before = fxOf('HKD'); _noteFx({ currency: 'HKD', krw_rate: 180 });
console.log(JSON.stringify([['8031.T', '0700.HK', 'AAPL', '005930.KS'].map(curOf), fmtNative(4775, 'JPY'), fmtNative(355, 'HKD'), before, _priceKRW(355, 'HKD'), _priceKRW(4775, 'JPY'), _convCur(1400, 'JPY', 'USD'), _fxRowHTML('JPY', 42975).replace(/<[^>]+>/g, '|')]));"""
    o = _node(js)
    assert o[0] == ["JPY", "HKD", "USD", "KRW"] and o[1:3] == ["¥4,775", "HK$355.00"]
    assert o[3] == 0 and o[4:6] == [63900, 42975] and o[6] == pytest.approx(9.0)
    assert "100엔 900원" in o[7] and "42,975원" in o[7]


def test_versions():
    html = _read("templates", "index.html")
    assert ver(html, "main.js") >= 187 and ver(html, "chart.js") >= 21 and ver(html, "alerts.js") >= 3 and ver(_read("templates", "trading.html"), "trading.js") >= 79
    assert sw_ver(_read("static", "service-worker.js")) >= 305 and A._ANALYZE_VER == "v25"
