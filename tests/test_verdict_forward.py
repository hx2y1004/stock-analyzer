"""sa-v232 S1 — 종목 상세 종합 판정 전진 기록 · 정산 · 요약 (네트워크 없음).

실행:  python tests/test_verdict_forward.py      (저장소 루트에서 · pytest 도 가능)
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

import analysis.verdict_forward as VF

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
        self.mem.append(("put", key, use_mem, ttl_seconds))
        self.store[key] = payload


c = FakeCache()
D0 = date(2026, 12, 14)
ai = {"verdict": "매수", "score": 32.456, "verdict_color": "buy"}

# ── 1) record_view ───────────────────────────────────────────────────────────
check(VF.record_view("005930.ks", "삼성전자", "KR", ai, 70000, c, today=D0) is True, "첫 조회 기록")
check(VF.record_view("005930.KS", "삼성전자", "KR", {**ai, "verdict": "매도"}, 69000, c, today=D0) is False, "같은 날 같은 종목 재조회 → 스킵 (멱등)")
m = c.store["detail_verdict_fwd:2026-12"]
e = m["2026-12-14:005930.KS"]
check(e == {"d": "2026-12-14", "t": "005930.KS", "n": "삼성전자", "m": "KR", "verdict": "매수", "score": 32.5, "price": 70000.0,
            "r20": None, "r60": None, "bm20": None, "bm60": None, "ex20": None, "ex60": None}, "엔트리 형식 (score = analyze_signals 'score')")
check(VF.record_view("005930.KS", "삼성전자", "KR", ai, 71000, c, today=D0 + timedelta(days=1)) is True, "다음 날은 새로 기록")
check(VF.record_view("AAPL", "Apple", "US", {"score": 5}, 100, c, today=D0) is False
      and VF.record_view("AAPL", "Apple", "US", ai, None, c, today=D0) is False
      and VF.record_view("AAPL", "Apple", "US", ai, 0, c, today=D0) is False, "verdict · price 없거나 0 이면 스킵")
puts = [x for x in c.mem if x[0] == "put"]
check(all(x[2] is False for x in c.mem) and puts[0][3] == 365 * 86400, "use_mem=False · TTL 365일")
cap = FakeCache()
cap.store["detail_verdict_fwd:2026-12"] = {f"k{i}": {"d": "2026-12-01"} for i in range(500)}
check(VF.record_view("000660.KS", "x", "KR", ai, 1, cap, today=D0) is False and len(cap.store["detail_verdict_fwd:2026-12"]) == 500,
      "월 500건 상한 → 신규 스킵")
check(VF.market_of("005930.KS") == "KR" and VF.market_of("AAPL") == "US", "market_of")

# ── 2) settle_batch ──────────────────────────────────────────────────────────
days = pd.bdate_range(D0 - timedelta(days=10), periods=90)
px = [70000.0 * (1 + 0.01 * i) for i in range(len(days))]
df = pd.DataFrame({"Close": px}, index=days)
bm = [{"date": d.strftime("%Y-%m-%d"), "close": 2500.0 * (1 + 0.002 * i)} for i, d in enumerate(days)]
calls = []


def fb(sym, lookback_days=400):
    calls.append((sym, lookback_days))
    return bm


c2 = FakeCache()
VF.record_view("005930.KS", "삼성전자", "KR", ai, 70000, c2, today=D0)
VF.record_view("AAPL", "Apple", "US", ai, 200, c2, today=D0)
old = D0 - timedelta(days=40)
VF.record_view("000660.KS", "SK하이닉스", "KR", {"verdict": "강한 매수", "score": 60}, 70000, c2, today=old)
n = VF.settle_batch("KR", {"005930.KS": df.iloc[:40], "000660.KS": df}, fb, c2, today=D0 + timedelta(days=60))
check(calls == [("^KS11", 400)], "지수 1회 조회 (^KS11, 400일)")
m = c2.store["detail_verdict_fwd:2026-12"]
e = m["2026-12-14:005930.KS"]
after = [i for i, d in enumerate(days) if d.date() > D0]
i20 = after[19]
exp20 = round((px[i20] / 70000 - 1) * 100, 2)
i0 = max(i for i, d in enumerate(days) if d.date() <= D0)
bm20 = round((bm[i20]["close"] / bm[i0]["close"] - 1) * 100, 2)
check(e["r20"] == exp20 and e["r60"] is None, f"r20 = 기록일 이후 20번째 거래일 종가 ({e['r20']}) · 60봉 모자라면 r60 대기")
check(e["bm20"] == bm20 and e["ex20"] == round(exp20 - bm20, 2), f"bm20 같은 구간 지수 · ex20 = r20 - bm20 ({e['ex20']})")
check(m["2026-12-14:AAPL"]["r20"] is None, "다른 시장 미정산")
o = c2.store["detail_verdict_fwd:" + old.strftime("%Y-%m")]["%s:000660.KS" % old.isoformat()]
check(o["r20"] is not None and o["r60"] is not None and n == 2, f"이전 달 기록도 60거래일 정산 ({n}건)")
check(o["bm60"] is None and o["ex60"] is None, "기록일 이전 지수 종가가 없으면 초과수익은 비워 둠")
c2.mem.clear()
calls.clear()
n2 = VF.settle_batch("KR", {"005930.KS": df, "000660.KS": df}, fb, c2, today=D0 + timedelta(days=100))
check(n2 == 1 and c2.store["detail_verdict_fwd:2026-12"]["2026-12-14:005930.KS"]["r60"] is not None, "다음 배치에서 r60 마저 정산 · 끝난 건 제외")
put_keys = {x[1] for x in c2.mem if x[0] == "put"}
check(put_keys == {"detail_verdict_fwd:2026-12"}, "바뀐 월 키만 저장")
check(all(x[2] is False for x in c2.mem), "정산도 use_mem=False")
calls.clear()
check(VF.settle_batch("KR", {"005930.KS": df}, fb, c2, today=D0 + timedelta(days=100)) == 0 and calls == [],
      "정산 대상 없으면 지수 조회 안 함")
c3 = FakeCache()
VF.record_view("AAPL", "Apple", "US", ai, 200, c3, today=D0)


def bad(*a, **k):
    raise RuntimeError("down")


VF.settle_batch("US", {"AAPL": df}, bad, c3, today=D0 + timedelta(days=60))
e3 = c3.store["detail_verdict_fwd:2026-12"]["2026-12-14:AAPL"]
check(e3["r20"] is not None and e3["bm20"] is None and e3["ex20"] is None, "지수 조회 실패 → 수익률만 정산 · 지수 부분 생략")

# ── 3) summary ───────────────────────────────────────────────────────────────
c2.mem.clear()
s = VF.summary(c2, today=D0 + timedelta(days=100))
check(s["bias_note"] == "사용자 조회 종목 기준 (조회 편향 주의)" and s["total"] == 3 and s["n20"] == 2 and s["n60"] == 2,
      f"요약: total · n20 · n60 · bias_note ({s['total']}, {s['n20']}, {s['n60']})")
bv = {x["verdict"]: x for x in s["by_verdict"]}
check([x["verdict"] for x in s["by_verdict"]] == ["강한 매수", "매수"], "판정 등급 순서")
check(bv["매수"]["count"] == 2 and bv["매수"]["n20"] == 1 and bv["매수"]["win20_pct"] == 100.0
      and bv["매수"]["avg_ex20"] is not None and bv["강한 매수"]["avg_r60"] is not None, "등급별 count · 평균 · 승률")
check(all(x[0] == "get" and x[2] is False for x in c2.mem), "요약은 읽기만 · use_mem=False")
check(VF.summary(None)["total"] == 0, "캐시 없으면 0건")

print(f"\n{passed} passed, {failed} failed")


def test_all_checks_passed():
    assert failed == 0, f"{failed} checks failed (위 ✗ 출력 참고)"


if __name__ == "__main__":
    sys.exit(1 if failed else 0)
