"""섹터맵 마감 종가 고착 수정 — fetch_us 최신 봉 · 마감 재시도 · 날짜 역행 방지 · 시작 복구 단위 테스트 (네트워크 없음).

  1) us_last_bar / fetch_us: 최신 봉 Volume 이 NaN 이어도 Close 로 날짜 확정 · volume=None, 다운로드 기간 7d
  2) _tick: 마감 갱신이 그날 종가가 아니면 휴장으로 잠그지 않고 15분 뒤 재시도(최대 6회), 그날 종가가 오면 확정
  3) refresh: 저장된 스냅샷보다 과거 data_date 면 덮어쓰지 않음
  4) stale_close / last_closed_day: 저장된 data_date 가 이미 마감된 직전 거래일보다 과거면 시작 때 복구 대상
실행:  python tests/test_sector_map_close.py
"""
import os
import sys
from datetime import date, datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for k in ("BOT_SCHEDULER", "SECTORMAP_SCHEDULER", "SCREENER_SCHEDULER", "TRENDS_SCHEDULER"):
    os.environ.setdefault(k, "0")
os.environ.setdefault("DISCLOSURES_ENABLED", "0")
os.environ.setdefault("FLASK_SECRET_KEY", "test-only-key")

import numpy as np
import pandas as pd

passed = failed = 0


def check(cond, msg):
    global passed, failed
    if cond:
        passed += 1
        print("✓", msg)
    else:
        failed += 1
        print("✗", msg)


import app as A
import market.sector_map as SM

# ── 1) 최신 봉 Volume NaN ──────────────────────────────────────────────────────────
idx = pd.to_datetime(["2026-11-26", "2026-11-28", "2026-12-01", "2026-12-02"])
one = pd.DataFrame({"Close": [100.0, 101.0, 102.0, 104.0], "Volume": [1e6, 1.1e6, 1.2e6, np.nan]}, index=idx)
bar = SM.us_last_bar(one)
check(bar == (104.0, 102.0, "2026-12-02", None), f"Volume NaN 이어도 최신 봉(12/2) 종가 유지 · volume=None → {bar}")
two = one.copy(); two.loc[idx[-1], "Volume"] = 2.5e6
check(SM.us_last_bar(two)[3] == 2.5e6, "Volume 정상이면 그 날짜 값")
three = one.copy(); three.loc[idx[-1], "Close"] = np.nan
check(SM.us_last_bar(three)[2] == "2026-12-01", "최신 봉 Close 가 비면 그 전 봉이 최신 (Close 기준 확정)")
check(SM.us_last_bar(one.iloc[:1]) is None and SM.us_last_bar(None) is None, "봉 2개 미만 · 없음 → None")

import yfinance as yf
saved_dl, saved_univ, saved_sleep = yf.download, SM.universe, SM.time.sleep
calls = []
try:
    SM.universe = lambda: {"US": {"AAA": {"name": "A", "sector": "semi", "shares": 10}, "BBB": {"name": "B", "sector": "semi", "shares": 5}}}
    SM.time.sleep = lambda s: None

    def fake_dl(tickers, **kw):
        calls.append(kw)
        cols = pd.MultiIndex.from_product([tickers, ["Open", "Close", "Volume"]])
        df = pd.DataFrame(index=idx, columns=cols, dtype=float)
        for t in tickers:
            df[(t, "Open")] = 1.0
            df[(t, "Close")] = [100.0, 101.0, 102.0, 104.0]
            df[(t, "Volume")] = [1e6, 1e6, 1e6, np.nan]
        return df
    yf.download = fake_dl
    rows, dd = SM.fetch_us()
    check(dd == "2026-12-02" and len(rows) == 2 and all(r["volume"] is None and r["price"] == 104.0 for r in rows)
          and rows[0]["change_pct"] == round((104 / 102 - 1) * 100, 2), f"fetch_us: data_date 12/2 · 거래량 None · 등락률 → {dd}")
    check(calls and calls[0]["period"] == "7d", "다운로드 기간 7d (연휴 · 주말 여유)")
finally:
    yf.download, SM.universe, SM.time.sleep = saved_dl, saved_univ, saved_sleep

# ── 2) _tick 마감 재시도 ──────────────────────────────────────────────────────────
ET = SM._tz("US")
day = date(2026, 12, 2)                                   # 수요일 (미국 거래일)
check(SM.market_hours.session_window("US", day) is not None, "시험일 12/2 는 미국 거래일")
fa = SM._final_at("US", SM.market_hours.session_window("US", day))
t0 = datetime(day.year, day.month, day.day, fa[0], fa[1], 30, tzinfo=ET)
res = []
saved = (SM.refresh, SM._busy, dict(SM._state["US"]))
try:
    SM._busy = lambda: False
    SM._state["US"].update(slot=None, holiday=None, final=None, final_day=None, final_attempts=0, final_retry_at=None)
    SM.refresh = lambda m, reason="manual": (res.append(reason), {"data_date": "2026-12-01"})[1]
    r1 = SM._tick("US", t0)
    st = SM._state["US"]
    check(r1 == "close_retry" and st["final"] is None and st["holiday"] is None and st["final_attempts"] == 1
          and st["final_retry_at"] == t0 + timedelta(minutes=15), "마감 갱신이 12/1 이면 휴장으로 잠그지 않고 15분 뒤 재시도 예약")
    check(SM._tick("US", t0 + timedelta(minutes=5)) is None and res == ["close"], "재시도 시각 전에는 다시 받지 않음")
    SM.refresh = lambda m, reason="manual": (res.append(reason), {"data_date": "2026-12-02"})[1]
    r2 = SM._tick("US", t0 + timedelta(minutes=15))
    check(r2 == "close" and st["final"] == day and res == ["close", "close"], "15분 뒤 그날(12/2) 종가가 오면 확정")
    check(SM._tick("US", t0 + timedelta(minutes=40)) is None and len(res) == 2, "확정 뒤에는 그날 더 받지 않음")
    # 6회 모두 실패
    SM._state["US"].update(final=None, final_day=None, final_attempts=0, final_retry_at=None)
    res.clear()
    SM.refresh = lambda m, reason="manual": (res.append(reason), {"data_date": "2026-12-01"})[1]
    t = t0
    for _ in range(8):
        SM._tick("US", t)
        t += timedelta(minutes=15)
    check(len(res) == SM.FINAL_MAX_TRIES == 6 and SM._state["US"]["final"] == day, f"최대 {SM.FINAL_MAX_TRIES}회만 시도하고 그날 마감 시도 중단 ({len(res)}회)")
    # 장중 슬롯이 다른 날짜면 장중만 쉬고 마감은 시도
    SM._state["US"].update(slot=None, holiday=None, final=None, final_day=None, final_attempts=0, final_retry_at=None)
    res.clear()
    SM.refresh = lambda m, reason="manual": (res.append(reason), {"data_date": "2026-12-01"})[1]
    SM._tick("US", datetime(2026, 12, 2, 10, 8, tzinfo=ET))
    check(SM._state["US"]["holiday"] == day and SM._tick("US", datetime(2026, 12, 2, 10, 23, tzinfo=ET)) is None,
          "장중 시세가 오늘이 아니면 그날 장중 슬롯만 쉼")
    check(SM._tick("US", t0) == "close_retry" and res[-1] == "close", "그래도 마감 갱신은 시도 (예전엔 휴장으로 잠겨 마감도 건너뜀)")
finally:
    SM.refresh, SM._busy = saved[0], saved[1]
    SM._state["US"].clear(); SM._state["US"].update(saved[2])

# ── 3) refresh 날짜 역행 방지 ───────────────────────────────────────────────────────
check(SM.is_regression("2026-12-02", "2026-12-01") and not SM.is_regression("2026-12-01", "2026-12-02")
      and not SM.is_regression(None, "2026-12-01") and not SM.is_regression("2026-12-02", "2026-12-02"), "is_regression: 과거 날짜만 True")
saved_mem = dict(SM._MEM)
saved_f = (SM.fetch_us, SM._toss_enabled)
saved_hooks = {k: SM.D.get(k) for k in ("on_breadth", "on_rows")}
puts = []
try:
    SM.D["on_breadth"] = SM.D["on_rows"] = None          # 시험 시세로 시장 폭 · 스크리너 DB 를 건드리지 않게
    SM._MEM["US"] = {"market": "US", "data_date": "2026-12-02", "groups": [], "marker": "old"}
    SM.fetch_us = lambda: ([{"ticker": "AAPL", "name": "A", "sector": "tech", "market_cap": 1e12, "price": 1.0, "change_pct": 0.1,
                             "volume": None, "date": "2026-12-01"}], "2026-12-01")
    SM._toss_enabled = lambda: False
    saved_put = SM.D.get("ai_cache")
    p = SM.refresh("US", "close")
    check(p is None and SM._MEM["US"]["marker"] == "old", "저장된 12/2 보다 과거(12/1) 시세 → 덮어쓰지 않고 이전 스냅샷 유지")
    SM.fetch_us = lambda: ([{"ticker": "AAPL", "name": "A", "sector": "tech", "market_cap": 1e12, "price": 1.0, "change_pct": 0.1,
                             "volume": None, "date": "2026-12-03"}], "2026-12-03")
    orig_put, orig_get = SM.D["ai_cache"].put, SM.D["ai_cache"].get
    SM.D["ai_cache"].put = lambda *a, **k: puts.append(a[0])
    SM.D["ai_cache"].get = lambda *a, **k: None          # 로컬 DB 에 남은 앵커를 읽지 않게
    SM._PREV_ANCHOR.clear()
    try:
        p2 = SM.refresh("US", "close")
    finally:
        SM.D["ai_cache"].put, SM.D["ai_cache"].get = orig_put, orig_get
    check(p2 and p2["data_date"] == "2026-12-03" and SM._MEM["US"]["data_date"] == "2026-12-03" and "sectormap:US" in puts,
          "더 최신(12/3) 시세는 정상 저장")
    check(sorted(puts) == ["sectormap:US", "sectormap:prev_close:US"] and SM._PREV_ANCHOR["US"]["date"] == "2026-12-03"
          and SM._PREV_ANCHOR["US"]["prices"] == {"AAPL": 1.0}, "마감 갱신은 그날(12/3) 종가를 전일 종가 앵커로도 저장")
finally:
    SM.fetch_us, SM._toss_enabled = saved_f
    SM.D.update(saved_hooks)
    SM._MEM.clear(); SM._MEM.update(saved_mem)
    SM._BASE.pop("US", None)
    SM._PREV_ANCHOR.clear()

# ── 4) 시작 때 마감 복구 대상 판정 ──────────────────────────────────────────────────
pre = datetime(2026, 12, 3, 8, 0, tzinfo=ET)              # 12/3 개장 전 → 직전 마감일 12/2
after = datetime(2026, 12, 2, 17, 0, tzinfo=ET)           # 12/2 마감 갱신 시각 뒤 → 12/2
mon = datetime(2026, 12, 7, 8, 0, tzinfo=ET)              # 월요일 개장 전 → 금요일 12/4
check(SM.last_closed_day("US", pre) == date(2026, 12, 2) and SM.last_closed_day("US", after) == date(2026, 12, 2)
      and SM.last_closed_day("US", mon) == date(2026, 12, 4), "last_closed_day: 개장 전 · 마감 뒤 · 주말 지나 월요일")
saved_mem = dict(SM._MEM)
try:
    SM._MEM["US"] = {"data_date": "2026-12-01"}
    check(SM.stale_close("US", pre) is True, "DB 12/1 · 12/2 마감된 상태 → 시작 직후 마감 종가로 복구")
    SM._MEM["US"] = {"data_date": "2026-12-02"}
    check(SM.stale_close("US", pre) is False, "이미 12/2 면 복구 안 함")
finally:
    SM._MEM.clear(); SM._MEM.update(saved_mem)

print(f"\n{passed} passed, {failed} failed")
print("ALL PASS" if not failed else "SOME FAILED")


def test_all_checks_passed():
    """pytest 용: 위 검사는 import 때 실행된다. 하나라도 실패하면 여기서 실패."""
    assert failed == 0, f"{failed} checks failed (위 ✗ 출력 참고)"


if __name__ == "__main__":
    sys.exit(1 if failed else 0)
