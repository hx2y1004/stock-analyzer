"""홈 '오늘의 시장 랭킹' 장중 전일 종가 기준(app._movers_live · _movers_prev) — 네트워크 없음.

yfinance 일봉에 오늘 봉이 아직 없을 때 iloc[-2](이틀 전 종가)로 나눠 2일 누적 등락률이 나오던 문제 회귀 방지.
실행:  python tests/test_movers_prev.py      (저장소 루트에서 · pytest 도 가능)
"""
import os
import sys
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for k in ("BOT_SCHEDULER", "SECTORMAP_SCHEDULER", "SCREENER_SCHEDULER", "TRENDS_SCHEDULER"):
    os.environ.setdefault(k, "0")
os.environ.setdefault("DISCLOSURES_ENABLED", "0")
os.environ.setdefault("FLASK_SECRET_KEY", "test-only-key")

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

C1207, C1208, LIVE = 470.0, 417.0, 407.37      # 12/07 → 12/08 -11.28%, 12/08 → 실시간 -2.31%


def row(last_bar, prev, last):
    return {"ticker": "TSLA", "name": "Tesla", "market": "US", "price": last, "change_pct": round((last / prev - 1) * 100, 2),
            "prev_close": prev, "last_bar_date": last_bar, "last_close": last, "volume": 1e6, "turnover": last * 1e6}


OTHERS = [{"ticker": f"X{i}", "name": f"X{i}", "market": "US", "price": 100, "change_pct": i, "prev_close": 100 / (1 + i / 100),
           "last_bar_date": "2026-12-08", "last_close": 100, "volume": 1, "turnover": 100} for i in range(3)]


def run(r, open_, toss_prev=None, today="2026-12-09"):
    A._MOVERS_BASE["US"] = {x["ticker"]: x for x in [r] + OTHERS}
    payload = {"KR": {}, "US": {"gainers": [r], "losers": OTHERS[:1]}}
    got = {"TSLA": {"price": LIVE, "prev_close": toss_prev}, **{o["ticker"]: {"price": 100} for o in OTHERS}}
    with mock.patch.object(A, "_session_open", lambda m: open_ and m == "US"), \
         mock.patch.object(A, "_turnover_top", lambda m, n=8: []), \
         mock.patch.object(A, "_movers_today", lambda m: today), \
         mock.patch.object(A.toss_api, "get_prices_cached", lambda ts: got):
        out = A._movers_live(payload)
    return next(x for x in out["US"]["gainers"] + out["US"]["losers"] if x["ticker"] == "TSLA")


def same(r, pct, prev):
    return abs(r["change_pct"] - pct) < 0.01 and abs(r["prev_close"] - prev) < 1e-6


one_day = round((LIVE / C1208 - 1) * 100, 2)
r = run(row("2026-12-08", C1207, C1208), True)
check(same(r, one_day, C1208), f"Case 1 장중 · 오늘 봉 없음 → 어제 종가 기준 1일 등락률 ({r['change_pct']}%)")
r = run(row("2026-12-09", C1208, 410.0), True)
check(same(r, one_day, C1208), f"Case 2 장중 · 오늘 봉 포함 → prev_close 기준 ({r['change_pct']}%)")
r = run(row("2026-12-08", C1207, C1208), False)
check(same(r, round((C1208 / C1207 - 1) * 100, 2), C1207), f"Case 3 장 마감 → 완료 거래일 등락률 유지 ({r['change_pct']}%)")
r = run(row("2026-12-08", C1207, C1208), True, toss_prev=418.0)
check(same(r, round((LIVE / 418.0 - 1) * 100, 2), 418.0), "토스 전일 종가가 있으면 우선")
legacy = row("x", C1207, C1208)
legacy.pop("last_bar_date"), legacy.pop("last_close")
r = run(legacy, True)
check(abs(r["prev_close"] - C1207) < 1e-6, "last_bar_date 없는 예전 캐시 행은 기존 prev_close")
check(A._movers_prev({"ticker": "005930.KS", "prev_close": 1}, {"prev_close": 2}, {"005930.KS": 3}, "KR", "2026-12-09") == 3,
      "한국은 KRX 공식 전일 종가 최우선")
check(A._toss_prev({"prev_close": 0}) is None and A._toss_prev(None) is None, "토스 전일 종가 0 · 없음은 무시")


def test_all_checks_passed():
    assert failed == 0, f"{failed} checks failed (위 ✗ 출력 참고)"


if __name__ == "__main__":
    print(f"\n{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
