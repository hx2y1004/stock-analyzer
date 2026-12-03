"""홈 섹터맵 [오늘 | 20일] — /api/market/sectormap 응답 · 주도 섹터 판정 보강 단위 테스트 (네트워크 없음).

  1) leading_sectors 안전 필터: 섹터 수익률 > 0 (약세장 → []) · 기준 수익률 플러스 종목 50%↑ (쏠림 제외) · adv_ratio
  2) today_leading_sectors: 지주·기타 · 3종목 미만 제외 · 당일 > 0 · 상승 60%↑ · 거래량 배수 중앙값 가중(clamp 0.7~2.0)
  3) sector_returns / get_sector_returns_20d: 전 섹터(지주·기타 포함) 수익률 · 확산도 · 기준 · 30분 캐시
  4) /api/market/sectormap: leading_today · leading_20d · sector_ret20 (+ 호환 leading_sectors), 원본 캐시 비오염,
     각 계산 실패 → rollback 후 [] / {} 로 정상 응답, warming 응답 그대로, 외부 호출 0
실행:  python tests/test_sectormap_leading.py
"""
import copy
import os
import socket
import sys
import time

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
import market.market_regime as MR
import market.sector_map as SM


def row(t, sec, r20=None, r5=None, chg=None, cap=1e12):
    return {"ticker": t, "sector": sec, "ret20": r20, "ret5": r5, "change_pct": chg, "market_cap": cap}


# ── 1) 20일 주도 섹터 안전 필터 ──────────────────────────────────────────────────────
bear = [row(f"S{i}", "semi", -3 - i) for i in range(4)] + [row(f"A{i}", "auto", -0.5) for i in range(4)] + [row(f"B{i}", "bio", 0) for i in range(3)]
check(MR.leading_sectors(bear, "KR") == [], "약세장(전 섹터 20일 수익률 ≤ 0) → 억지로 뽑지 않고 []")
# 초대형주 1개 +30% · 나머지 4개 -2% → 시총가중은 플러스지만 상승 비율 20% → 제외
skew = ([row("BIG", "semi", 30, cap=500e12)] + [row(f"s{i}", "semi", -2, cap=1e12) for i in range(4)]
        + [row(f"a{i}", "auto", 4) for i in range(3)] + [row(f"b{i}", "bio", 2) for i in range(2)] + [row("b9", "bio", -1)])
ls = MR.leading_sectors(skew, "KR")
check([x["sector"] for x in ls] == ["auto", "bio"], f"초대형주 1개 쏠림(상승 비율 20%) 섹터 제외 → {[(x['sector'], x['ret_pct'], x['adv_ratio']) for x in ls]}")
check(ls[0]["adv_ratio"] == 100.0 and ls[1]["adv_ratio"] == round(2 / 3 * 100, 1), "adv_ratio = 기준 수익률 플러스 종목 비율(%)")
half = [row(f"h{i}", "semi", 5 if i < 2 else -1) for i in range(4)]
check([x["sector"] for x in MR.leading_sectors(half, "KR")] == ["semi"], "상승 비율 정확히 50% 는 통과")

# ── 2) 오늘의 주도 섹터 ─────────────────────────────────────────────────────────────
def grp(key, chg, adv, total, tickers=()):
    return {"key": key, "name": key.upper(), "change_pct": chg, "advancing_count": adv, "total_count": total,
            "members": [{"ticker": t} for t in tickers]}


groups = [grp("etc", 5.0, 9, 10), grp("tiny", 4.0, 2, 2),
          grp("semi", 2.0, 7, 10, ["s1", "s2", "s3", "s4"]),       # 상승 70% · 거래량 중앙값 2.5 → clamp 2.0 → 4.0
          grp("auto", 3.0, 7, 10, ["a1", "a2", "a3"]),             # 상승 70% · 중앙값 1.0 → 3.0
          grp("bio", 3.5, 5, 10),                                  # 상승 50% → 제외
          grp("bank", -0.5, 8, 10), grp("ship", 1.0, 6, 10, ["x1", "x2"])]   # ship: 거래량 2종목뿐 → 등락률 그대로 1.0
vol = {"s1": 3.0, "s2": 2.5, "s3": 2.5, "s4": 1.0, "a1": 1.0, "a2": 0.9, "a3": 1.2, "x1": 5.0, "x2": 5.0}
tl = MR.today_leading_sectors(groups, vol)
check([x["sector"] for x in tl] == ["semi", "auto"] and tl[0]["vol_ratio"] == 2.5 and tl[0]["adv_ratio"] == 70.0,
      f"오늘 Top 2: 상승 60%↑ · 거래량 가중으로 반도체(+2.0% × 2.0) > 자동차(+3.0% × 1.0) → {tl}")
check(MR.today_leading_sectors(groups, {})[0]["sector"] == "auto", "거래량 자료가 없으면 등락률 그대로 정렬 (자동차 +3.0% 먼저)")
low = MR.today_leading_sectors([grp("semi", 1.0, 7, 10, ["s1", "s2", "s3"])], {"s1": 0.2, "s2": 0.3, "s3": 0.1})
check(low[0]["vol_ratio"] == 0.2 and len(low) == 1, "거래량 중앙값이 낮아도 0.7 하한 (순위 계산에만)")
check(MR.today_leading_sectors([grp("bank", -0.1, 9, 10), grp("etc", 3, 9, 10)], {}) == [] and MR.today_leading_sectors(None) == [],
      "지주·기타 · 당일 하락 섹터 제외, 입력 없으면 []")

# ── 3) 섹터 수익률 맵 ──────────────────────────────────────────────────────────────
sr = MR.sector_returns([row("e1", "etc", 4), row("e2", "etc", -2), row("s1", "semi", 10, cap=3e12), row("s2", "semi", -2, cap=1e12)])
check(sr["etc"] == {"ret_pct": 1.0, "adv_count": 1, "total_count": 2, "basis": "20일"} and sr["semi"]["ret_pct"] == 4.0,
      f"sector_returns: 지주·기타 포함 전 섹터 · 5종목↓ 동일 가중(반도체 (10-2)/2=4.0) · 확산도 → {sr}")
saved_rows = MR._snapshot_rows
try:
    calls = []
    MR._snapshot_rows = lambda m: (calls.append(m), [row("s1", "semi", 3), row("s2", "semi", 5)])[1]
    MR._CACHE["ret20"].clear()
    a = MR.get_sector_returns_20d("KR", now=1000.0)
    b = MR.get_sector_returns_20d("KR", now=1000.0 + 60)
    check(a == b and calls == ["KR"] and a["semi"]["ret_pct"] == 4.0, "get_sector_returns_20d: 30분 캐시 (두 번째는 DB 안 읽음)")
    MR._snapshot_rows = lambda m: (_ for _ in ()).throw(RuntimeError("db"))
    check(MR.get_sector_returns_20d("KR", now=1000.0 + 3600) == a, "실패하면 이전 값 유지")
finally:
    MR._snapshot_rows = saved_rows
    MR._CACHE["ret20"].clear()

# ── 4) /api/market/sectormap ─────────────────────────────────────────────────────────
SNAP = {"market": "US", "updated_at": "2026-12-03T00:00:00Z",
        "groups": [grp("semi", 2.0, 7, 10, ["ZZM1", "ZZM2", "ZZM3"]), grp("bank", -0.4, 2, 10)]}
for g in SNAP["groups"]:
    g["market_cap"] = 1e12
LEAD = [{"rank": 1, "sector": "semi", "name": "반도체", "ret_pct": 8.24, "count": 9, "basis": "20일", "adv_ratio": 77.8}]
RET = {"semi": {"ret_pct": 8.24, "adv_count": 7, "total_count": 9, "basis": "20일"}}
cache = {"US": SNAP, "KR": None}
before = copy.deepcopy(SNAP)
orig = (SM.get, SM.warmup_async, MR.get_leading, MR.get_sector_returns_20d, MR.today_leading_sectors)
warm, rb = [], {"n": 0}


class NoNet:
    def __enter__(self):
        self.calls, self._o = [], socket.socket.connect
        socket.socket.connect = lambda s, a, _c=self.calls: (_c.append(a), (_ for _ in ()).throw(OSError("no net")))[1]
        return self

    def __exit__(self, *a):
        socket.socket.connect = self._o


Snap = A.ScreenerSnapshot
with A.app.app_context():
    Snap.query.filter(Snap.ticker.like("ZZM%")).delete(synchronize_session=False)
    for t, v in (("ZZM1", 1.5), ("ZZM2", 1.8), ("ZZM3", 2.2)):
        A.db.session.add(Snap(ticker=t, name=t, market="US", volume_ratio=v))
    A.db.session.commit()
try:
    SM.get = lambda m: cache.get(m)
    SM.warmup_async = lambda ms: warm.append(ms)
    MR.get_leading = lambda m, force=False, now=None: LEAD
    MR.get_sector_returns_20d = lambda m, force=False, now=None: RET
    with A.app.test_client() as c, NoNet() as nn:
        j = c.get("/api/market/sectormap?market=US").get_json()
    check(nn.calls == [], "외부 호출 0 (캐시 · DB 만)")
    check(j["leading_today"] and j["leading_today"][0]["sector"] == "semi" and j["leading_today"][0]["vol_ratio"] == 1.8,
          f"leading_today: 섹터맵 groups + 저장된 거래량 배수(중앙값 1.8) → {j['leading_today']}")
    check(j["leading_20d"] == [{k: LEAD[0][k] for k in ("rank", "sector", "name", "ret_pct", "basis", "adv_ratio")}]
          and j["leading_sectors"] == j["leading_20d"], "leading_20d (+ 예전 화면 호환 leading_sectors)")
    check(j["sector_ret20"] == RET and j["groups"] == SNAP["groups"], "sector_ret20 · 나머지 필드 그대로")
    check(SNAP == before and not ({"leading_today", "leading_20d", "sector_ret20", "leading_sectors"} & set(cache["US"])),
          "원본 sector_map 캐시 dict 오염 없음 (얕은 복사)")

    boom = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("db down"))
    MR.get_leading = MR.get_sector_returns_20d = MR.today_leading_sectors = boom
    A.db.session.rollback = lambda: (rb.__setitem__("n", rb["n"] + 1), A.db.session.__class__.rollback(A.db.session))[1]
    with A.app.test_client() as c:
        r = c.get("/api/market/sectormap?market=US")
    j2 = r.get_json()
    check(r.status_code == 200 and j2["leading_today"] == [] and j2["leading_20d"] == [] and j2["sector_ret20"] == {}
          and j2["groups"] == SNAP["groups"] and rb["n"] >= 3, f"계산 실패 → rollback({rb['n']}회) 후 [] / {{}} · 섹터맵은 정상")
    check(SNAP == before, "예외 경로에서도 원본 캐시 그대로")
    with A.app.test_client() as c:
        j4 = c.get("/api/market/sectormap?market=KR").get_json()
    check(j4 == {"market": "KR", "warming": True, "groups": []} and warm == [("KR",)], "스냅샷 없음 → 예전 warming 응답 그대로")
finally:
    SM.get, SM.warmup_async, MR.get_leading, MR.get_sector_returns_20d, MR.today_leading_sectors = orig
    A.db.session.__dict__.pop("rollback", None)
    with A.app.app_context():
        Snap.query.filter(Snap.ticker.like("ZZM%")).delete(synchronize_session=False)
        A.db.session.commit()

print(f"\n{passed} passed, {failed} failed")
print("ALL PASS" if not failed else "SOME FAILED")


def test_all_checks_passed():
    """pytest 용: 위 검사는 import 때 실행된다. 하나라도 실패하면 여기서 실패."""
    assert failed == 0, f"{failed} checks failed (위 ✗ 출력 참고)"


if __name__ == "__main__":
    sys.exit(1 if failed else 0)
