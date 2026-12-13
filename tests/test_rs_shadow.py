"""sa-v232 D3 — 한국 Skip-5 RS 섀도우 (순수 계산 · 외부 호출 0).

실행:  python tests/test_rs_shadow.py      (저장소 루트에서 · pytest 도 가능)
"""
import os
import sys
from datetime import date, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for k in ("BOT_SCHEDULER", "SECTORMAP_SCHEDULER", "SCREENER_SCHEDULER", "TRENDS_SCHEDULER"):
    os.environ.setdefault(k, "0")
os.environ.setdefault("DISCLOSURES_ENABLED", "0")
os.environ.setdefault("FLASK_SECRET_KEY", "test-only-key")

import pandas as pd

import screening.trends_scanner as SC
import screening.trend_setups as TS

passed = failed = 0


def check(cond, msg):
    global passed, failed
    if cond:
        passed += 1
        print("✓", msg)
    else:
        failed += 1
        print("✗", msg)


class FakeCache:
    def __init__(self):
        self.store, self.mem = {}, []

    def get(self, key, use_mem=True):
        self.mem.append(("get", key, use_mem))
        return (self.store[key], None) if key in self.store else None

    def put(self, key, ticker, ct, payload, model=None, ttl_seconds=None, use_mem=True, **kw):
        self.mem.append(("put", key, use_mem))
        self.store[key] = payload


# ── 1) rs_score_skip5_of ─────────────────────────────────────────────────────
s65 = pd.Series([100.0 + i for i in range(65)])
s66 = pd.Series([100.0 + i for i in range(66)])
check(SC.rs_score_skip5_of(s65) is None, "65봉 → None")
v = SC.rs_score_skip5_of(s66)
c_t5, c_65, c_25 = 160.0, 100.0, 140.0
exp = round(0.6 * (c_t5 / c_65 - 1) * 100 + 0.4 * (c_t5 / c_25 - 1) * 100, 2)
check(v == exp, f"66봉 정상 계산 (끝점 = 5거래일 전) {v} == {exp}")
check(SC.rs_score_skip5_of(pd.Series([float("nan")] + [100.0 + i for i in range(66)])) == exp, "NaN 은 dropna 후 계산")
z = pd.Series([0.0] + [100.0] * 65)
check(SC.rs_score_skip5_of(z) is None, "기준 종가 ≤ 0 → None")
# 최근 5일 급등은 Skip-5 에 반영되지 않음
spike = pd.Series([100.0] * 61 + [200.0] * 5)
check(SC.rs_score_skip5_of(spike) == 0.0 and SC.rs_score_of(spike) > 50, "최근 5일 급등: 기존 RS 만 반영 · Skip-5 는 0")

# 기존 rs_score_of 무변경 회귀
s61 = pd.Series([100.0 + i for i in range(61)])
check(SC.rs_score_of(pd.Series(range(60), dtype=float)) is None, "rs_score_of: 61봉 미만 None (기존 규칙)")
check(SC.rs_score_of(s61) == round(0.6 * (160 / 100 - 1) * 100 + 0.4 * (160 / 140 - 1) * 100, 2), "rs_score_of 값 무변경")
check(SC.RS_W60 == 0.6 and SC.RS_W20 == 0.4, "가중치 상수 무변경")


# ── 2) 스냅샷: Top 30 합집합 ─────────────────────────────────────────────────
def frame(last_mult, recent_mult, n=70):
    """앞 n-5봉: 100 → 100*last_mult 선형, 마지막 5봉: 그 값 × recent_mult."""
    base = [100.0 + (100.0 * last_mult - 100.0) * i / (n - 6) for i in range(n - 5)]
    tail = [base[-1] * recent_mult] * 5
    c = base + tail
    return pd.DataFrame({"Close": c, "Volume": [1e6] * n})


results, data = [], {}
for i in range(40):
    t = f"Z{i:03d}.KS"
    # i 가 작을수록 Skip-5 기준 강함, 최근 5일 반전(recent_mult)은 i 가 클수록 큼 → 기존 RS 순위와 엇갈림
    df = frame(2.0 - i * 0.02, 1.0 + i * 0.03)
    data[t] = df
    results.append({"ticker": t, "price": float(df["Close"].iloc[-1]), "rs_score": SC.rs_score_of(df["Close"]),
                    "turnover20": 1e12})
results.append({"ticker": "LOW.KS", "price": 1.0, "rs_score": 999.0, "turnover20": 1.0})       # 거래대금 미달 → 제외
data["LOW.KS"] = frame(5.0, 1.0)
items = TS.rs_shadow_snapshot(results, data, floor=1e9)
rs_top = {t for t, v in items.items() if v[2] is not None}
s5_top = {t for t, v in items.items() if v[4] is not None}
check(len(rs_top) == 30 and len(s5_top) == 30, "기존 RS · Skip-5 각각 상위 30")
check(len(items) == len(rs_top | s5_top) and len(items) < 60, f"합집합 티커 1번씩 병합 ({len(items)}개)")
check("LOW.KS" not in items, "거래대금 하한 미달 제외")
x = next(iter(items.values()))
check(len(x) == 5 and isinstance(x[0], float), "항목 = [close, rs, rs_rank, s5, s5_rank]")
check(sorted(v[2] for v in items.values() if v[2]) == list(range(1, 31))
      and sorted(v[4] for v in items.values() if v[4]) == list(range(1, 31)), "순위 1..30, 30 밖은 None")
only_rs = [t for t in rs_top - s5_top]
check(all(items[t][4] is None and items[t][3] is not None for t in only_rs), "Skip-5 30위 밖도 s5 값은 저장 · 순위 None")
r1 = min(items.items(), key=lambda kv: kv[1][2] or 99)
check(r1[1][1] == max(x["rs_score"] for x in results if x["ticker"] != "LOW.KS"), "rs_rank 1 = 최고 rs_score")

# ── 3) 저장: 90일 롤링 · use_mem=False · 같은 날 덮어쓰기 ─────────────────────
cache = FakeCache()
saved = TS.D.get("ai_cache")
TS.D["ai_cache"] = cache
try:
    d0 = date(2026, 6, 1)
    for k in range(95):
        TS.record_rs_shadow("KR", data, results, today=d0 + timedelta(days=k))
    TS.record_rs_shadow("KR", data, results, today=d0 + timedelta(days=94))
    arr = cache.store["trend_rs_shadow:KR"]
    check(len(arr) == 90 and arr[0]["d"] == (d0 + timedelta(days=5)).isoformat() and arr[-1]["d"] == (d0 + timedelta(days=94)).isoformat(),
          "최근 90개 날짜만 유지 · 같은 날 재실행은 덮어쓰기")
    check(all(m[2] is False for m in cache.mem), "trend_rs_shadow:KR use_mem=False")
    check(TS.record_rs_shadow("US", data, results, today=d0) == 0 and "trend_rs_shadow:US" not in cache.store, "미국은 기록 안 함")
finally:
    if saved is None:
        TS.D.pop("ai_cache", None)
    else:
        TS.D["ai_cache"] = saved

import inspect
src = inspect.getsource(TS.on_batch)
check("record_rs_shadow" in src and src.find("update_signal_logs") < src.find("record_rs_shadow"), "on_batch: update_signal_logs 직후 호출")

print(f"\n{passed} passed, {failed} failed")


def test_all_checks_passed():
    assert failed == 0, f"{failed} checks failed (위 ✗ 출력 참고)"


if __name__ == "__main__":
    sys.exit(1 if failed else 0)
