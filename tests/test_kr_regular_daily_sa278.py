"""sa-v278 한국 일봉 정규장 기준 · 장외 가격 점선 · 장외 줄 '정규장 대비' (네트워크 없음).

실행:  python -m pytest tests/test_kr_regular_daily_sa278.py -q
"""
import json
import os
import shutil
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
for k in ("BOT_SCHEDULER", "SECTORMAP_SCHEDULER", "SCREENER_SCHEDULER", "TRENDS_SCHEDULER"):
    os.environ.setdefault(k, "0")
os.environ.setdefault("DISCLOSURES_ENABLED", "0")
os.environ.setdefault("FLASK_SECRET_KEY", "test-only-key")

import app as A
import market.kr_daily as K
import services.toss_api as T
from test_chart_live_sa273 import STUB, _fn, _read, _run

KST = ZoneInfo("Asia/Seoul")
C = K.COLS


def kst(s):
    return datetime.fromisoformat(s).replace(tzinfo=KST)


def toss(rows):
    """[(날짜, 시, 고, 저, 종, 거래량)] → 토스 일봉 (KST 자정)."""
    return pd.DataFrame([r[1:] for r in rows], columns=C, dtype=float, index=pd.DatetimeIndex([r[0] for r in rows]).tz_localize("Asia/Seoul"))


def yh(rows):
    return pd.DataFrame([r[1:] for r in rows], columns=C, dtype=float, index=pd.DatetimeIndex([r[0] for r in rows]))


# 2026-12-22(화) ~ 24(목). 토스 = 장외 합산(시가 · 고저 폭 · 거래량이 크고 종가는 장외 마지막가), 야후 = 정규장
TOSS = [("2026-12-21", 95, 101, 94, 99, 900), ("2026-12-22", 100, 106, 98, 105, 1000), ("2026-12-23", 104, 112, 103, 111, 1500), ("2026-12-24", 112, 116, 108, 109, 1400)]
YH = [("2026-12-21", 96, 100, 95, 98, 600), ("2026-12-22", 101, 105, 99, 104, 700), ("2026-12-23", 105, 111, 104, 110, 900), ("2026-12-24", 111, 115, 109, 112, 800)]
NAVER = {"current_price": 113.0, "previous_close": 110.0, "open": 111.0, "high": 115.0, "low": 109.0, "volume": 780.0, "local_traded_at": "2026-12-24T17:20:00+09:00"}
CONF = {"close": 112.0, "prev": 110.0, "date": "2026-12-24", "source": "yahoo"}
EVENING, EARLY = kst("2026-12-24 17:20"), kst("2026-12-24 15:45")


def vals(df, i=-1):
    return df[C].iloc[i].tolist()


def test_evening_uses_regular_bars_everywhere():
    src = toss(TOSS)
    keep = src.copy()
    out = K.regularize(src, yh(YH), NAVER, CONF, EVENING)
    want = [list(map(float, r[1:])) for r in YH]
    want[-1][-1] = 780.0                                                  # 당일 거래량만 네이버 거래소 값
    assert out[C].values.tolist() == want
    pd.testing.assert_frame_equal(src, keep)                              # 토스 60초 캐시 원본은 그대로
    assert out.index.equals(src.index)


def test_just_after_close_yahoo_not_settled():
    """마감 직후: 야후 당일 봉은 아직 지연 값 → 네이버 시 · 고 · 저 + 확정 종가."""
    late = YH[:3] + [("2026-12-24", 111, 114, 109, 110, 500)]
    out = K.regularize(toss(TOSS), yh(late), NAVER, CONF, EARLY)
    assert vals(out) == [111, 115, 109, 112, 780]
    assert vals(out, -2) == [105, 111, 104, 110, 900]
    # 저녁이라도 야후 봉이 확정 종가와 다르면 쓰지 않음
    assert vals(K.regularize(toss(TOSS), yh(late), NAVER, CONF, EVENING)) == [111, 115, 109, 112, 780]
    # 시 · 고 · 저를 모르면 확정 종가만
    out = K.regularize(toss(TOSS), None, None, CONF, EARLY)
    assert vals(out) == [112, 116, 108, 112, 1400] and out["Close"].iloc[-2] == 110


def test_during_session_uses_exchange_quote():
    now = kst("2026-12-24 11:00")
    q = dict(NAVER, current_price=116.0, local_traded_at="2026-12-24T10:59:58+09:00")
    out = K.regularize(toss(TOSS), yh(YH[:3]), q, None, now)
    assert vals(out) == [111, 116, 109, 116, 780]                         # 방금 가격이 고가보다 높으면 고가도 같이
    assert out["Close"].iloc[-2] == 110
    # 오늘 체결이 아니면(전날 응답) 토스 봉 그대로
    old = dict(NAVER, local_traded_at="2026-12-23T18:00:00+09:00")
    out = K.regularize(toss(TOSS), yh(YH[:3]), old, None, now)
    assert vals(out) == [112, 116, 108, 109, 1400] and out["Close"].iloc[-2] == 110


def test_premarket_bar_is_dropped():
    """08:00~09:00 프리마켓만으로 생긴 오늘 봉은 빼고 어제 정규장 봉이 마지막."""
    now = kst("2026-12-24 08:30")
    conf = {"close": 110.0, "prev": 104.0, "date": "2026-12-23"}
    out = K.regularize(toss(TOSS), yh(YH[:3]), dict(NAVER, volume=900.0, local_traded_at="2026-12-23T18:00:00+09:00"), conf, now)
    assert str(out.index[-1].date()) == "2026-12-23" and vals(out) == [105, 111, 104, 110, 900]
    assert out["Close"].iloc[-2] == 104
    # 수능일은 10시 개장 → 09:30 도 개장 전
    day = [("2026-11-18", 100, 105, 99, 103, 10), ("2026-11-19", 103, 104, 102, 103, 1)]
    assert len(K.regularize(toss(day), None, None, None, kst("2026-11-19 09:30"))) == 1
    assert len(K.regularize(toss(day), None, None, None, kst("2026-11-19 10:01"))) == 2
    # 휴장일(성탄절)에는 전날 봉이 마지막
    out = K.regularize(toss(TOSS), yh(YH), NAVER, CONF, kst("2026-12-25 12:00"))
    assert vals(out) == [111, 115, 109, 112, 780]


def test_last_volume_prefers_exchange_quote():
    """야후 당일 거래량은 다음 날에야 거래소와 같아진다 → 네이버 거래소 값이 먼저, 없으면 야후."""
    last = lambda q, t=TOSS, y=YH: vals(K.regularize(toss(t), yh(y), q, CONF, EVENING))
    assert last(NAVER) == [111, 115, 109, 112, 780]
    for q in (None, dict(NAVER, volume=None), dict(NAVER, volume=0), dict(NAVER, local_traded_at="2026-12-23T17:20:00+09:00")):
        assert last(q) == [111, 115, 109, 112, 800], q
    # 지난 봉을 거래소 값으로 바꾸지 못한 종목(값 기준이 다름)은 거래량 기준도 섞지 않음
    off = [(d, o / 2, h / 2, lo / 2, c / 2, v) for d, o, h, lo, c, v in YH[:3]] + [YH[3]]
    assert last(NAVER, y=off) == [111, 115, 109, 112, 800]


def test_yahoo_failure_still_matches_header_change():
    """야후를 못 받아도 마지막 두 종가는 상단 등락률과 같은 값. 거래량은 섞지 않음."""
    out = K.regularize(toss(TOSS), None, NAVER, CONF, EVENING)
    assert vals(out) == [111, 115, 109, 112, 1400] and vals(out, -2) == [104, 112, 103, 110, 1500]
    assert round(out["Close"].pct_change().iloc[-1] * 100, 2) == round((112 / 110 - 1) * 100, 2)
    # 아무것도 못 받으면 토스 그대로
    pd.testing.assert_frame_equal(K.regularize(toss(TOSS), None, None, None, EVENING), toss(TOSS), check_dtype=False)


def test_different_price_basis_is_left_alone():
    """분할 직후처럼 두 자료의 값 기준이 다르면 그 봉은 토스 값, 기준이 같은 봉만 바꾼다."""
    half = [(d, o / 2, h / 2, l / 2, c / 2, v * 2) for d, o, h, l, c, v in YH[:2]] + YH[2:]
    out = K.regularize(toss(TOSS), yh(half), NAVER, CONF, EVENING)
    assert vals(out, 0) == [95, 101, 94, 99, 900] and vals(out, 1) == [100, 106, 98, 105, 1000]
    assert vals(out, 2) == [105, 111, 104, 110, 900] and vals(out, 3) == [111, 115, 109, 112, 800]
    # 전일 종가도 그 봉 범위를 벗어나면 고치지 않음
    out = K.regularize(toss(TOSS), None, None, dict(CONF, prev=55.0), EVENING)
    assert out["Close"].iloc[-2] == 111


@pytest.fixture
def clean():
    for c in (K._CACHE, A._KR_REFS):
        c.clear()
    yield
    for c in (K._CACHE, A._KR_REFS):
        c.clear()


def test_history_cache_and_failures(monkeypatch, clean):
    calls, ret = [], {}

    def dl(t, start):
        calls.append((t, start.isoformat()))
        if isinstance(ret["v"], Exception):
            raise ret["v"]
        return ret["v"]
    monkeypatch.setattr(K, "_download", dl)
    good = yh(YH)
    good.index = good.index.tz_localize("Asia/Seoul")
    good.loc[pd.Timestamp("2026-12-18", tz="Asia/Seoul")] = [float("nan")] * 5      # 빈 봉은 버림
    ret["v"] = good
    h = K.history("A.KS", EVENING)
    assert len(h) == 4 and h.index.tz is None and h.index.is_monotonic_increasing and calls[0][1] == "2022-12-21"
    assert K.history("A.KS", EVENING) is h and len(calls) == 1
    assert K._CACHE["A.KS"][0] - K.time.time() > 5 * 3600
    ret["v"] = good.drop(good.index[3])                                     # 직전 거래일 봉이 아직 없음 → 10분만
    K.history("B.KS", EVENING)
    assert 500 < K._CACHE["B.KS"][0] - K.time.time() < 700
    ret["v"] = RuntimeError("429")
    assert K.history("C.KS", EVENING) is None and K.history("C.KS", EVENING) is None and len(calls) == 3        # 실패도 2분은 다시 묻지 않음
    K._CACHE["A.KS"] = (0, h)
    assert K.history("A.KS", EVENING) is h                                  # 있던 자료는 실패해도 계속 사용
    ret["v"] = good
    for i in range(K.MAX_TICKERS + 5):
        K.history(f"{i}.KS", EVENING)
    assert len(K._CACHE) == K.MAX_TICKERS


def _wire(monkeypatch, daily, hist, nv, conf):
    n = {"nv": 0}

    def naver(code):
        n["nv"] += 1
        return nv
    monkeypatch.setattr(T, "is_enabled", lambda: True)
    monkeypatch.setattr(T, "_get_daily_df", lambda sym, need: daily)
    monkeypatch.setattr(A.kr_daily, "history", lambda t, now=None: hist)
    monkeypatch.setattr(A, "fetch_naver_realtime_price", naver)
    monkeypatch.setattr(A, "_kr_regular_close", lambda t, *a, **k: conf)
    monkeypatch.setattr(A, "_is_market_open", lambda t: False)
    real = K.regularize
    monkeypatch.setattr(A.kr_daily, "regularize", lambda df, h, q, c: real(df, h, q, c, EVENING))
    return n


def _long():
    days = pd.bdate_range(end="2026-12-24", periods=700)
    t = [(str(d.date()), 100, 110, 90, 105, 1000) for d in days]
    y = [(str(d.date()), 101, 108, 92, 100, 700) for d in days]
    return toss(t), yh(y)


def test_price_df_daily_weekly_monthly(monkeypatch, clean):
    daily, hist = _long()
    conf = {"close": 100.0, "prev": 100.0, "date": "2026-12-24"}
    n = _wire(monkeypatch, daily, hist, None, conf)
    df, src = A._get_price_df("005930.KS", "1d", 300)
    assert src == "toss" and set(df["Close"]) == {100.0} and set(df["Volume"]) == {700.0}
    wk, _ = A._get_price_df("005930.KS", "1wk", 40)
    mo, _ = A._get_price_df("005930.KS", "1mo", 10)
    assert wk["Close"].iloc[-1] == 100 and wk["Volume"].iloc[-1] == 2800 and wk.index[-1].weekday() == 4       # 목요일까지 4일
    assert mo["High"].iloc[-1] == 108 and mo.index[-1].day == 31
    assert n["nv"] == 1                                                     # 일 · 주 · 월봉이 이어서 불러도 네이버 1번 (실패해도)
    assert set(daily["Close"]) == {105.0}
    # 미국 종목은 값을 바꾸지 않음 (토스 미국 일봉은 정규장 값)
    us, _ = A._get_price_df("NVDA", "1d", 300)
    assert set(us["Close"]) == {105.0} and n["nv"] == 1
    # 맞추는 중 오류가 나도 차트는 뜬다
    monkeypatch.setattr(A.kr_daily, "regularize", lambda *a: 1 / 0)
    df, src = A._get_price_df("005930.KS", "1d", 300)
    assert src == "toss" and set(df["Close"]) == {105.0}


def test_resample_same_as_before(monkeypatch):
    """주봉 · 월봉 묶는 규칙은 예전과 같음 (함수만 나눔)."""
    daily, _ = _long()
    monkeypatch.setattr(T, "is_enabled", lambda: True)
    need = []
    monkeypatch.setattr(T, "_get_daily_df", lambda sym, n: need.append(n) or daily)
    agg = {"Open": "first", "High": "max", "Low": "min", "Close": "last", "Volume": "sum"}
    for iv, rule in (("1wk", "W-FRI"), ("1mo", "ME")):
        pd.testing.assert_frame_equal(T.get_candles_df("NVDA", iv, 100), daily.resample(rule).agg(agg).dropna(subset=["Close"]))
    assert T.get_candles_df("NVDA", "1d", 100) is daily and need == [600, 2300, 100]


def test_naver_quote_has_regular_ohlcv(monkeypatch):
    class R:
        status_code = 200

        def json(self):
            return {"datas": [{"closePrice": "1,178,000", "compareToPreviousClosePrice": "1,000", "marketStatus": "CLOSE", "localTradedAt": "2026-12-24T16:10:00+09:00",
                               "openPrice": "1,201,000", "highPrice": "1,208,000", "lowPrice": "1,171,000", "accumulatedTradingVolume": "1,896,689"}]}
    monkeypatch.setattr(A.requests, "get", lambda *a, **k: R())
    A._NAVER_RT_CACHE.clear()
    q = A.fetch_naver_realtime_price("000660")
    A._NAVER_RT_CACHE.clear()
    assert [q[k] for k in ("open", "high", "low", "volume", "current_price")] == [1201000, 1208000, 1171000, 1896689, 1178000]


# ── 화면 ──────────────────────────────────────────────────────────────────────
@pytest.fixture(scope="module")
def node():
    n = shutil.which("node")
    if not n:
        pytest.skip("node 없음")
    return n


CHART = r"""
const mk = (n, hi) => { const f = (v) => Array(n).fill(v); return { dates: Array.from({ length: n }, (_, i) => new Date(Date.UTC(2026, 11, 1 + i)).toISOString().slice(0, 10)),
  open: f(100), high: f(hi || 110), low: f(90), close: f(105), volume: f(10), ma5: [], ma20: [], ma60: [], ma120: [], rsi: f(50), macd: f(0), macd_signal: f(0), macd_hist: f(0) }; };
const S = SAChart.state, L = () => S.candle.lines.map((l) => [l.o.price, l.o.lineVisible, l.o.axisLabelVisible]);
// 짧은 점선: 봉 번호 × 10 = x · 가격 = y 인 폭 w 화면에 그린 선과 글자
const mark = (w) => { const got = []; let p; const ctx = { setLineDash() {}, beginPath() { p = []; }, moveTo(x, y) { p.push(x, y); }, lineTo(x, y) { p.push(x, y); }, stroke() { got.push(p); }, strokeText() {}, fillText(t) { got.push(t); } };
  S.main.chart.timeScale().logicalToCoordinate = (i) => i * 10; S.candle.priceToCoordinate = (v) => v;
  prim.paneViews()[0].renderer().draw({ useMediaCoordinateSpace: (f) => f({ context: ctx, mediaSize: { width: w } }) }); return got; };
let prim; const mk0 = LightweightCharts.createChart;
LightweightCharts.createChart = (...a) => { const c = mk0(...a), cs = c.addCandlestickSeries; c.addCandlestickSeries = () => Object.assign(cs(), { attachPrimitive(p) { prim = p; } }); return c; };
const out = {};
window._lastStock = { ticker: '005930.KS', currency: 'KRW' };
SAChart.setExt(107); out.before = S.candle;                       // 차트보다 먼저 와도 오류 없음
renderCharts(mk(10)); out.first = L();
SAChart.setExt(108); out.moved = L();
SAChart.reload(mk(10)); out.reload = L(); out.mark = mark(140); out.mark_past = mark(80);
const scale = S.candle.opt.autoscaleInfoProvider, rng = (a, b) => ({ priceRange: { minValue: a, maxValue: b } }), ts = S.main.chart.timeScale();
ts.setVisibleLogicalRange({ from: 0, to: 12 }); SAChart.setExt(130); out.wide = scale(() => rng(90, 110)).priceRange; SAChart.setExt(80); out.low = scale(() => rng(90, 110)).priceRange;
ts.setVisibleLogicalRange({ from: 0, to: 5 }); SAChart.setExt(80); out.past_line = L(); out.past = scale(() => rng(90, 110)).priceRange; out.none = scale(() => null);
for (const bad of [null, undefined, NaN, 0, -1]) { SAChart.setExt(107); SAChart.setExt(bad); if (L().length || S.extLine) out.bad = String(bad); }
out.off = L(); out.off_mark = mark(140); out.off_scale = scale(() => rng(90, 110)).priceRange;
// 확정 종가를 받으면 장중에 본 고가(장외 합산 체결)를 남기지 않음
renderCharts(mk(10)); S.data.high[9] = 125; SAChart.reload(mk(10)); out.keep = S.data.high[9]; SAChart.reload(mk(10), true); out.final = S.data.high[9];
console.log(JSON.stringify(out));
"""


def test_ext_line_on_chart(node):
    o = _run(node, STUB + _read("static", "js", "chart.js") + CHART)
    assert o["before"] is None and o["first"] == [[107, False, True]] and o["moved"] == [[108, False, True]] and o["reload"] == [[108, False, True]]
    assert o["mark"] == [[95, 108, 140, 108], "장외"]                                  # 마지막 봉(9번) 오른쪽 끝 → 가격 축, 지난 봉 위로는 긋지 않음
    assert o["mark_past"] == [] and o["past_line"] == [[80, False, False]] and o["off_mark"] == []   # 지난 구간을 볼 때 · 장외가 없을 때
    assert o["wide"] == {"minValue": 90, "maxValue": 130} and o["low"] == {"minValue": 80, "maxValue": 110}
    assert o["past"] == {"minValue": 90, "maxValue": 110} and o["none"] is None       # 과거를 볼 때는 봉 크기를 바꾸지 않음
    assert "bad" not in o and o["off"] == [] and o["off_scale"] == {"minValue": 90, "maxValue": 110}
    assert o["keep"] == 125 and o["final"] == 110


def test_ext_row_feeds_line_and_base(node):
    js = _read("static", "js", "main.js")
    fns = "\n".join(_fn(js, n) for n in ("_isKrw", "_hasExtRow", "_extTimeKst", "_syncExtLine", "_renderExtRow", "_extFromPoll", "_esc", "fmt"))
    consts = "\n".join(ln for ln in js.splitlines() if ln.startswith("const _EXT_SES_LABEL"))
    o = _run(node, consts + "\n" + fns + r"""
const row = { hidden: true, innerHTML: '', dataset: {}, querySelector: () => null, querySelectorAll: () => [] }, got = [];
global.document = { getElementById: () => row };
function _flashStockPrice() {}
global.window = global; global.SAChart = { setExt: (p) => got.push(p) };
const st = { ticker: '000660.KS', currency: 'KRW', is_market_open: false, regular_close: 1178000, regular_prev: 1177000, regular_close_exact: true, ext_market: null };
_renderExtRow(st);
st.ext_market = _extFromPoll(st, { ext_price: 1172000, ext_base_price: 1177000, ext_session: 'afterhours', ext_as_of: '2026-12-24T17:20:00+09:00' });
_renderExtRow(st);
const html = row.innerHTML; st.is_market_open = true; _renderExtRow(st);
console.log(JSON.stringify({ got, em: st.ext_market, html }));
""")
    assert o["got"] == [None, 1172000, None]                                  # 장외 줄이 보일 때만 점선
    assert o["em"]["base_label"] == "정규장 대비" and o["em"]["change"] == -6000 and o["em"]["change_pct"] == -0.51
    assert "정규장 대비" in o["html"] and "전일 대비" not in o["html"]
    poll = _fn(js, "startStockPricePolling")
    assert "if (!wasOpen && stock.regular_close != null) url += `&ref=" in poll
    assert "c.reload(chart, final)" in _fn(js, "_syncChartAfterSilent")
    assert "'전일 대비' : '정규장 대비'" not in js


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
