"""sa-v270 홈 시장 현황 스파크라인: 당일 분봉(네이버 우선 · 야후 폴백) + 전 영업일 종가 점선 + 15초 끝점 연동 — 네트워크 없는 단위 테스트.

실행:  python -m pytest tests/test_market_intraday_spark_sa270.py -q   (또는 python tests/test_market_intraday_spark_sa270.py)
"""
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta
from asset_ver import sw_ver, ver

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
for k in ("BOT_SCHEDULER", "SECTORMAP_SCHEDULER", "SCREENER_SCHEDULER", "TRENDS_SCHEDULER"):
    os.environ.setdefault(k, "0")
os.environ.setdefault("DISCLOSURES_ENABLED", "0")
os.environ.setdefault("FLASK_SECRET_KEY", "test-only-key")

import numpy as np
import pandas as pd

import app as A
from test_indices_live_sa246 import _State, _fake_download, _status

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(*p):
    with open(os.path.join(ROOT, *p), encoding="utf-8") as f:
        return f.read()


def _day(market, back=0):
    return (datetime.now(A.market_hours.TZ[market]).date() - timedelta(days=back)).isoformat()


def _bars(symbols, days=("2026-12-17", "2026-12-18"), n=6):
    """야후처럼 한 시간대(UTC)로 합친 5분봉. 한국 지수는 09:00 KST, 나머지는 09:30 ET 시작."""
    out = {}
    for s in symbols.split():
        tz, hm = ("Asia/Seoul", "09:00") if s in ("^KS11", "^KQ11") else ("America/New_York", "09:30")
        idx = [t for d in days for t in pd.date_range(f"{d} {hm}", periods=n, freq="5min", tz=tz).tz_convert("UTC")]
        vals = [100.0 * (k + 1) + i for k in range(len(days)) for i in range(n)]
        out[(s, "Close")] = pd.Series(vals, index=pd.DatetimeIndex(idx))
    return pd.DataFrame(out)


# ── 1) 전 영업일 종가 역산 ──────────────────────────────────────────────────────
def test_calc_prev_close():
    assert A._calc_prev_close(5220.36, -1.32) > 5220.36                 # 하락 → 끝점이 점선 아래
    assert A._calc_prev_close(7349.16, 0.66) < 7349.16                  # 상승 → 끝점이 점선 위
    assert A._calc_prev_close(100.0, 0) == 100.0
    for v, c in ((None, 1.0), (100.0, None), (float("nan"), 1.0), (100.0, float("inf")), (100.0, -100.0), ("x", 1)):
        assert A._calc_prev_close(v, c) is None


# ── 2) 스파크라인 조립 ─────────────────────────────────────────────────────────
def test_build_open_but_yesterday_bars():
    im = {"^KS11": {"points": [1.0, 2.0, 3.0], "session_date": _day("KR", 1)}}
    sp, pc, mode = A._build_intraday_spark("^KS11", "KR", 99.0, -1.0, True, im, None)
    assert sp == [100.0, 99.0] and pc == 100.0 and mode == "intraday"
    # 오늘 봉이 1개뿐일 때도 2점
    im["^KS11"] = {"points": [99.5], "session_date": _day("KR")}
    assert A._build_intraday_spark("^KS11", "KR", 99.0, -1.0, True, im, None)[0] == [100.0, 99.0]


def test_build_today_and_closed_session():
    pts = [101.0, 100.5, 100.0]
    im = {"^KS11": {"points": pts, "session_date": _day("KR")}}
    assert A._build_intraday_spark("^KS11", "KR", 99.0, -1.0, True, im, None) == ([101.0, 100.5, 100.0, 99.0], 100.0, "intraday")
    # 마감: 직전 거래일 5분봉 전체, 소수 자리만 다른 같은 값은 점을 늘리지 않음
    im = {"^GSPC": {"points": [101.0, 100.5, 99.0012], "session_date": _day("US", 3)}}
    assert A._build_intraday_spark("^GSPC", "US", 99.0, -1.0, False, im, None) == ([101.0, 100.5, 99.0], 100.0, "intraday")
    assert pts == [101.0, 100.5, 100.0] and im["^GSPC"]["points"][-1] == 99.0012      # 캐시 원본 불변


def test_build_daily_fallback():
    daily = _fake_download("^KS11")
    for im in ({}, None):
        sp, pc, mode = A._build_intraday_spark("^KS11", "KR", 99.0, -1.0, True, im, daily)
        assert len(sp) == 20 and pc is None and mode == "daily"


# ── 3) 5분봉 수집: 최근 거래일만 · 캐시 · 실패 격리 ──────────────────────────────────
def test_parse_latest_session_only():
    d = _bars("^KS11 ^GSPC")
    d.loc[d.index[-1], ("^GSPC", "Close")] = np.nan
    assert A._parse_intraday(d, "^KS11", "KR") == {"points": [200.0, 201.0, 202.0, 203.0, 204.0, 205.0], "session_date": "2026-12-18"}
    us = A._parse_intraday(d, "^GSPC", "US")
    assert us["session_date"] == "2026-12-18" and us["points"] == [200.0, 201.0, 202.0, 203.0, 204.0]
    assert A._parse_intraday(pd.DataFrame(), "^KS11", "KR") is None


def test_intraday_cache_and_failure():
    with _State():
        A.market_hours.market_status = _status(True, False)
        calls = []

        def dl(symbols, **k):
            calls.append((k["period"], k["interval"], len(symbols.split())))
            return _bars(symbols)
        A.yf.download = dl
        first = A._intraday_sparks()
        assert len(first) == 6 and calls == [("5d", "5m", 6)]
        A._intraday_sparks()
        A._INTRADAY_SPARK_CACHE.update(ts=time.time() - 170, tried=time.time() - 170)
        A._intraday_sparks()
        assert len(calls) == 1                                          # 3분 안은 재사용
        A._INTRADAY_SPARK_CACHE.update(ts=time.time() - 200, tried=time.time() - 200)
        A.market_hours.market_status = _status(False, False)
        A._intraday_sparks()
        assert len(calls) == 1                                          # 모두 마감이면 10분

        def boom(*a, **k):
            calls.append("boom")
            raise RuntimeError("down")
        A.yf.download = boom
        A.market_hours.market_status = _status(True, False)
        assert A._intraday_sparks() == first and calls[-1] == "boom"    # 실패 → 기존 캐시
        A._intraday_sparks()
        assert calls.count("boom") == 1                                 # 60초 안 재시도 없음
        assert not A._INTRADAY_SPARK_LOCK.locked()
        A._INTRADAY_SPARK_CACHE.update(ts=0.0, tried=0.0, items={})
        assert A._intraday_sparks() == {}                               # 캐시도 없으면 빈 값


def test_overview_payload_intraday():
    with _State():
        A.market_hours.market_status = _status(False, False)
        A.yf.download = lambda s, **k: _bars(s) if k["interval"] == "5m" else _fake_download(s)
        A._live_fetch = lambda syms, *a, **k: {s: {"value": 210.0, "change_pct": 5.0} for s in syms}
        p = A._market_overview_payload(force_refresh=True)
        assert len(p["indices"]) == 6
        for it in p["indices"]:
            assert it["spark_mode"] == "intraday" and it["spark"][-1] == round(it["value"], 4), it["symbol"]
            assert (it["spark"][-1] > it["prev_close"]) == (it["change_pct"] > 0), it["symbol"]


# ── 3-2) 네이버 분봉 우선 · 야후 폴백 ───────────────────────────────────────────────
def _nv(day, start, n, base=5000.0, step=1.0):
    """네이버 chart?periodType=day 응답 (2026-12-22 실제 조회 구조)."""
    t0 = datetime.strptime(f"{day} {start}", "%Y%m%d %H%M")
    bars = [{"localDateTime": (t0 + timedelta(minutes=i)).strftime("%Y%m%d%H%M%S"), "currentPrice": base + i * step,
             "openPrice": base, "highPrice": base, "lowPrice": base, "accumulatedTradingVolume": 10} for i in range(n)]
    return {"code": "KOSPI", "periodType": "day", "marketStatus": "OPEN", "lastClosePrice": 5290.34, "tradeBaseAt": day,
            "lastTradeBaseAt": "20261221", "priceInfos": bars,
            "lastPriceInfos": [{"localDateTime": "20261221153000", "currentPrice": 1.0}]}


def test_downsample_keeps_ends():
    for n in (81, 100, 161, 391, 1369):
        out = A._downsample(list(range(n)))
        assert len(out) == 80 and out[0] == 0 and out[-1] == n - 1, n
        gaps = [b - a for a, b in zip(out, out[1:])]
        assert min(gaps) >= 1 and max(gaps) - min(gaps) <= 1, n                # 균일 · 중복 없음
    assert A._downsample([1, 2, 3]) == [1, 2, 3]


def test_parse_naver_chart():
    e = A._parse_naver_chart(_nv("20261222", "0900", 391), "^KS11")
    assert e["session_date"] == "2026-12-22" and len(e["points"]) == 80
    assert e["points"][0] == 5000.0 and e["points"][-1] == 5390.0              # 직전 세션(lastPriceInfos)은 안 섞임
    assert len(A._parse_naver_chart(_nv("20261222", "0900", 30), "^KS11")["points"]) == 30
    # 날짜가 섞이고 순서가 뒤집혀 와도 최근 날짜만 시간순, 잘못된 값은 제외
    j = {"priceInfos": [{"localDateTime": "20261222090100", "currentPrice": 3}, {"localDateTime": "20261222090000", "currentPrice": "2"},
                        {"localDateTime": "20261221153000", "currentPrice": 9}, {"localDateTime": "20261222090200", "currentPrice": None}, {}]}
    assert A._parse_naver_chart(j, "^KS11") == {"points": [2.0, 3.0], "session_date": "2026-12-22"}
    # 환율: result 안 · 분당 마지막 고시 · 자정을 넘겨도 한 세션
    fx = {"result": {"priceInfos": [{"localDateTime": "20261222235910", "currentPrice": 1330.0}, {"localDateTime": "20261222235950", "currentPrice": 1331.0},
                                    {"localDateTime": "20261223000110", "currentPrice": 1332.0}]}}
    assert A._parse_naver_chart(fx, "KRW=X") == {"points": [1331.0, 1332.0], "session_date": "2026-12-22"}
    for bad in (None, [], {}, {"priceInfos": []}, {"result": None}):
        assert A._parse_naver_chart(bad, "^KS11") is None and A._parse_naver_chart(bad, "KRW=X") is None


def _naver_fake(fail=(), short=()):
    def f(url, timeout):
        assert 0 < timeout <= 3.0
        if any(k in url for k in fail):
            raise RuntimeError("HTTP 500")
        j = _nv("20261222", "0900", 1 if any(k in url for k in short) else 391)
        return {"result": j} if "FX_USDKRW" in url else j
    return f


def test_naver_first_yahoo_only_vix():
    with _State():
        asked = []
        A._naver_json = _naver_fake()
        A.yf.download = lambda s, **k: (asked.append(s), _bars(s))[1]
        items = A._intraday_sparks()
        assert asked == ["^VIX"] and len(items) == 6
        for s in ("^KS11", "^KQ11", "^GSPC", "^IXIC", "KRW=X"):
            assert items[s]["points"][0] == 5000.0 and items[s]["points"][-1] == 5390.0, s


def test_naver_failure_falls_back_per_symbol():
    with _State():
        asked = []
        A._naver_json = _naver_fake(fail=("KOSDAQ",), short=(".INX",))
        A.yf.download = lambda s, **k: (asked.append(s), _bars(s))[1]
        items = A._intraday_sparks()
        assert asked == ["^KQ11 ^GSPC ^VIX"]                                   # 실패 · 2개 미만인 심볼만
        assert items["^KS11"]["points"][-1] == 5390.0 and items["^KQ11"]["points"][-1] == 205.0
        assert not A._src_ok("naver_chart_kr") and A._src_ok("naver_chart_us")  # 짧은 응답은 실패가 아님
        assert A._src_ok("naver_kr")                                           # 현재가 조회 쿨다운과 별개

        def boom(*a, **k):
            raise RuntimeError("down")
        A._INTRADAY_SPARK_CACHE.update(ts=0.0, tried=0.0, items={})
        A._INDICES_SRC_FAIL.clear()
        A._naver_json, A.yf.download = _naver_fake(), boom                     # 야후만 실패 → 네이버 5개는 그대로
        assert set(A._intraday_sparks()) == {"^KS11", "^KQ11", "^GSPC", "^IXIC", "KRW=X"}


# ── 4) 실시간 덮어쓰기: 기준가 갱신 · 끝점만 교체 · 원본 불변 ────────────────────────────
def test_overlay_live_replaces_last_point_only():
    with _State():
        spark = [101.0, 100.5, 100.0]
        base = {"indices": [{"symbol": "^KS11", "value": 100.0, "change_pct": 1.0, "ts": time.time() - 40,
                             "spark": spark, "prev_close": 99.0099, "spark_mode": "intraday"}]}
        A._live_store({"^KS11": {"value": 98.0, "change_pct": -2.0}})
        for _ in range(3):
            it = A._overlay_live_indices(base)["indices"][0]
            assert it["spark"] == [101.0, 100.5, 98.0] and it["prev_close"] == 100.0
        assert spark == [101.0, 100.5, 100.0] and base["indices"][0]["prev_close"] == 99.0099


# ── 5) main.js ───────────────────────────────────────────────────────────────
def test_main_js_static():
    js = _read("static", "js", "main.js")
    assert "arena" not in js and "linearGradient" not in js
    fn = js[js.index("function _buildIdxSparkSvg"):js.index("function _idxSparkDir")]
    assert "pts.concat(Number(prevClose))" in fn and "(isAux || !hasPrev) ? ''" in fn


def test_main_js_behavior():
    node = shutil.which("node")
    if not node:
        return
    js = _read("static", "js", "main.js")
    src = js[js.index("function _idxValStr"):js.index("let _idxLiveBusy")]
    code = src + r"""
const _esc = s => s;
const mk = () => ({ textContent: '', dataset: {}, innerHTML: '', classList: { toggle() {}, contains: () => false } });
const val = mk(), chg = mk(), sp = mk();
const item = { dataset: { idxSym: 'X' }, classList: { contains: () => false },
  querySelector: q => q.includes('data-idx-spark') ? sp : q.includes('val') ? val : chg };
globalThis.window = {};
globalThis.document = { getElementById: () => ({ querySelectorAll: () => [item] }) };
const ys = svg => ({ end: +/cy="([\d.]+)"/.exec(svg)[1], base: (/y1="([\d.]+)"/.exec(svg) || [])[1], n: /points="([^"]+)"/.exec(svg)[1].split(' ').length,
  color: /stroke="(var[^"]+)"/.exec(svg)[1] });
const out = {};
out.gap = ys(_buildIdxSparkSvg([110, 111, 112], true, false, 100));
out.noPrev = ys(_buildIdxSparkSvg([1, 2, 3], true, false));
out.nullPrev = ys(_buildIdxSparkSvg([1, 2, 3], true, false, null));
out.aux = ys(_buildIdxSparkSvg([1, 2, 3], true, true, 1));
out.flat = ys(_buildIdxSparkSvg([5, 5], 0, false, 5));
const live = (value, change_pct) => { _patchIndicesInPlace([{ symbol: 'X', kind: 'index', value, change_pct }], false); return ys(sp.innerHTML); };
_patchIndicesInPlace([{ symbol: 'X', kind: 'index', value: 101, change_pct: 1, spark: [100, 102, 101], prev_close: 100, spark_mode: 'intraday' }], false);
out.server = ys(sp.innerHTML);
out.down = live(99, -1); live(98, -2); live(97, -3); out.up = live(101, 1);
out.base = item._sparkBase;
_patchIndicesInPlace([{ symbol: 'X', kind: 'index', value: 101, change_pct: -1, spark: [90, 95, 101], prev_close: null, spark_mode: 'daily' }], false);
const before = sp.innerHTML; live(80, -9); out.dailyKept = sp.innerHTML === before; out.daily = ys(before);
console.log(JSON.stringify(out));
"""
    r = subprocess.run([node, "-e", code], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    o = json.loads(r.stdout)
    assert float(o["gap"]["base"]) == 24.0 and o["gap"]["end"] == 2.0           # 갭이 커도 점선이 프레임(0~26) 안
    assert "base" not in o["noPrev"] and "base" not in o["nullPrev"] and "base" not in o["aux"]
    assert o["flat"]["end"] == 13.0 and float(o["flat"]["base"]) == 13.0
    assert o["down"]["end"] > float(o["down"]["base"]) and o["down"]["color"] == "var(--down)"   # SVG y 는 아래로 갈수록 큼
    assert o["up"]["end"] < float(o["up"]["base"]) and o["up"]["color"] == "var(--up)"
    assert o["up"]["n"] == 3 and o["base"] == [100, 102, 101]                   # 여러 번 갱신해도 원본 그대로
    assert o["dailyKept"] and "base" not in o["daily"]


# ── 6) 에셋 버전 ─────────────────────────────────────────────────────────────
def test_asset_versions():
    assert ver(_read("templates", "index.html"), "main.js") >= 187
    assert sw_ver(_read("static", "service-worker.js")) >= 305
    for t in ("index", "portfolio", "screener", "trading", "ai_bots"):
        assert ver(_read("templates", f"{t}.html"), "style.css") >= 267, t


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for f in fns:
        f()
        print("✓", f.__name__)
    print(f"{len(fns)} passed")
