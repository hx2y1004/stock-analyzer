"""sa-v269 홈 시장 현황 20일 미니 스파크라인(sa-v270 부터 5분봉 실패 시 폴백) · 폴드 열림 거시 · 선행 4열 — 네트워크 없는 단위 테스트.

실행:  python -m pytest tests/test_market_sparkline_sa269.py -q   (또는 python tests/test_market_sparkline_sa269.py)
"""
import math
import os
import re
import sys
import time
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
from test_indices_live_sa246 import _State, _status

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SYMS = ["^KS11", "^KQ11", "^GSPC", "^IXIC", "KRW=X", "^VIX"]


def _read(*p):
    with open(os.path.join(ROOT, *p), encoding="utf-8") as f:
        return f.read()


def _fake_download_with_nan(symbols, **_k):
    """30거래일 일봉, 중간에 NaN 1개 — spark 에서 빠져야 한다. 5분봉 요청은 빈 응답(→ 20일 일봉 폴백)."""
    if _k.get("interval") == "5m":
        return pd.DataFrame()
    idx = pd.bdate_range(end=pd.Timestamp("2026-12-18"), periods=30)
    cols = {}
    for s in symbols.split():
        vals = [100.0 + i for i in range(len(idx))]
        vals[-5] = np.nan
        cols[(s, "Close")] = vals
    return pd.DataFrame(cols, index=idx)


# ── 1) overview payload: 5분봉 실패 폴백 — 6개 항목에 spark(최대 20 · NaN 없음) ────────────
def test_overview_spark_daily_fallback():
    with _State():
        calls = []

        def dl(symbols, **k):
            calls.append(k.get("interval"))
            return _fake_download_with_nan(symbols, **k)
        A.yf.download = dl
        A._live_fetch = lambda syms, *a, **k: {}
        p = A._market_overview_payload(force_refresh=True)
        assert calls == ["1d", "5m"]                                             # 일봉 1번 + 5분봉 1번
        assert all(it["spark_mode"] == "daily" and it["prev_close"] is None for it in p["indices"])
        by = {it["symbol"]: it for it in p["indices"]}
        for s in SYMS:
            sp = by[s]["spark"]
            assert isinstance(sp, list) and 2 <= len(sp) <= 20, s
            assert all(isinstance(v, float) and math.isfinite(v) for v in sp), s
        # NaN(125.0 자리)을 먼저 빼고 최근 20개 → 109 ~ 129 중 125 제외, 마지막은 최신 종가
        sp = by["^KS11"]["spark"]
        assert len(sp) == 20 and 125.0 not in sp and sp[0] == 109.0 and sp[-1] == 129.0


def test_overview_spark_with_live_value_and_short_series():
    with _State():
        A.yf.download = _fake_download_with_nan
        A._live_fetch = lambda syms, *a, **k: {s: {"value": 555.0, "change_pct": 1.0} for s in syms}
        p = A._market_overview_payload(force_refresh=True)
        ks = next(it for it in p["indices"] if it["symbol"] == "^KS11")
        assert ks["value"] == 555.0 and len(ks["spark"]) == 20                  # 폴백 spark 는 일봉 그대로
    one = pd.DataFrame({("^KS11", "Close"): [1.0]}, index=pd.bdate_range(end="2026-12-18", periods=1))
    assert A._spark_from(one, "^KS11") == []                                     # 2개 미만이면 []
    assert A._spark_from(one, "^NOPE") == []                                     # 실패면 []


# ── 2) 실시간 덮어쓰기 뒤에도 일봉 폴백 spark 보존 ─────────────────────────────────────────
def test_overlay_live_keeps_spark():
    with _State():
        t_old = time.time() - 40
        spark = [float(100 + i) for i in range(20)]
        A._MARKET_OVERVIEW_CACHE.update(ts=time.time(), data={
            "indices": [{"symbol": "^KS11", "label": "KOSPI", "market": "KR", "kind": "index", "value": 119.0,
                         "change_pct": 0.5, "ts": t_old, "trend": None, "spark": spark,
                         "spark_mode": "daily", "prev_close": None}],
            "macro": {}, "leading_indicators": {"ok": 1}, "regime": None, "breadth": {}})
        A._live_store({"^KS11": {"value": 121.5, "change_pct": 1.9}})
        out = A._overlay_live_indices(A._MARKET_OVERVIEW_CACHE["data"])
        assert out["indices"][0]["value"] == 121.5 and out["indices"][0]["spark"] == spark
        A.market_hours.market_status = _status(True, False)
        A._live_fetch = lambda syms, *a, **k: {}
        j = A.app.test_client().get("/api/market/overview").get_json()
        assert j["indices"][0]["spark"] == spark


# ── 3) main.js ───────────────────────────────────────────────────────────────
def test_main_js_sparkline():
    js = _read("static", "js", "main.js")
    assert "function _buildIdxSparkSvg(points, isUp, isAux, prevClose)" in js
    assert "linearGradient" not in js and "gradient" not in js[js.index("function _buildIdxSparkSvg"):js.index("function _idxSkeleton")]
    assert "arena" not in js
    fn = js[js.index("function _buildIdxSparkSvg"):js.index("function _idxSkeleton")]
    assert "pts.length < 2) return ''" in fn and "max === min" in fn
    assert 'viewBox="0 0 ${W} ${H}"' in fn and "isAux ? 44 : 64" in fn and "isAux ? 16 : 26" in fn
    assert "stroke-dasharray=\"2 2\"" in fn and 'r="1.8"' in fn and "var(--text3)" in fn
    sk = js[js.index("function _idxSkeleton"):js.index("function _patchIndicesInPlace")]
    for k in ("md-idx-body", "md-idx-body-left", "md-idx-spark-wrap", "md-idx-pill-spark", "data-idx-spark",
              "md-idx-head", "md-idx-val", "md-idx-chg", "data-idx-sym"):
        assert k in sk, k
    patch = js[js.index("function _patchIndicesInPlace"):js.index("async function refreshLiveIndices")]
    assert "Array.isArray(ix.spark) && ix.spark.length >= 2" in patch             # spark 없으면 기존 SVG 유지
    assert "sparkEl.innerHTML = ''" not in patch


# ── 4) style.css ─────────────────────────────────────────────────────────────
def test_css_container_queries():
    css = _read("static", "css", "style.css")
    blk = css[css.index("sa-v269 홈 시장 현황 20일 미니 스파크라인"):]
    assert "container-name: md-card" in blk and "container-type: inline-size" in blk
    fold = blk[blk.index("@container md-card (min-width: 601px) and (max-width: 960px)"):]
    fold = fold[: fold.index("\n}\n")]
    assert fold.count("grid-template-columns: repeat(4, minmax(0, 1fr))") == 2 and ".md-macro" in fold and ".ld-grid" in fold
    mob = blk[blk.index("@container md-card (max-width: 560px)"):]
    mob = mob[: mob.index("\n}\n")]
    assert "width: 54px" in mob and "flex-direction: row" in mob and "column" not in mob
    fz = blk[blk.index("@container md-card (max-width: 360px)"):]
    fz = fz[: fz.index("\n}\n")]
    assert "width: 40px" in fz and "font-size: 16.5px" in fz
    assert "@media" not in blk.replace("@media (prefers-reduced-motion: reduce)", "") and "gradient" not in blk
    assert len(re.findall(r"@media[^{]*width", css[css.index("sa-v239 홈 실시간 속보"):])) == 3   # 새 width 미디어 쿼리 0


# ── 5) 에셋 버전 ─────────────────────────────────────────────────────────────
def test_asset_versions():
    for t in ("index", "portfolio", "screener", "trading", "ai_bots"):
        assert ver(_read("templates", f"{t}.html"), "style.css") >= 267, t
    assert ver(_read("templates", "index.html"), "main.js") >= 187
    assert sw_ver(_read("static", "service-worker.js")) >= 305


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for f in fns:
        f()
        print("✓", f.__name__)
    print(f"{len(fns)} passed")
