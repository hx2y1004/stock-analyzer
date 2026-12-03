"""홈 섹터맵 주도 섹터 Top 2 강조 — /api/market/sectormap 응답 단위 테스트 (네트워크 없음).

  1) leading_sectors 포함 (rank · sector · name · ret_pct · basis), 그룹 등 나머지 필드는 그대로
  2) 원본 sector_map 캐시 dict 를 바꾸지 않음 (얕은 복사)
  3) market_regime.get_leading 예외 → db.session.rollback 후 leading_sectors: [] 로 정상 응답
  4) 스냅샷 없음(warming) 응답은 예전 그대로
실행:  python tests/test_sectormap_leading.py
"""
import copy
import os
import socket
import sys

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
import market_regime as MR
import sector_map as SM

SNAP = {"market": "US", "updated_at": "2026-12-03T00:00:00Z",
        "groups": [{"key": "semi", "name": "반도체", "change_pct": 1.2, "market_cap": 9e12},
                   {"key": "bank", "name": "금융", "change_pct": -0.4, "market_cap": 3e12}]}
LEAD = [{"rank": 1, "sector": "semi", "name": "반도체", "ret_pct": 8.24, "count": 9, "basis": "20일"},
        {"rank": 2, "sector": "comm", "name": "커뮤니케이션", "ret_pct": -0.5, "count": 5, "basis": "20일"}]

cache = {"US": SNAP, "KR": None}
before = copy.deepcopy(SNAP)
orig_get, orig_lead, orig_warm = SM.get, MR.get_leading, SM.warmup_async
calls = {"rollback": 0, "lead": [], "warm": []}
orig_rb = A.db.session.rollback


class NoNet:
    def __enter__(self):
        self.calls, self._o = [], socket.socket.connect
        socket.socket.connect = lambda s, a, _c=self.calls: (_c.append(a), (_ for _ in ()).throw(OSError("no net")))[1]
        return self

    def __exit__(self, *a):
        socket.socket.connect = self._o


try:
    SM.get = lambda m: cache.get(m)
    SM.warmup_async = lambda ms: calls["warm"].append(ms)
    MR.get_leading = lambda m, force=False, now=None: (calls["lead"].append(m), LEAD)[1]
    with A.app.test_client() as c, NoNet() as nn:
        j = c.get("/api/market/sectormap?market=US").get_json()
    check(nn.calls == [], "외부 호출 0 (market_regime 캐시 · DB 만)")
    check(j["leading_sectors"] == [{k: x[k] for k in ("rank", "sector", "name", "ret_pct", "basis")} for x in LEAD]
          and calls["lead"] == ["US"], f"leading_sectors: rank · sector · name · ret_pct · basis → {j['leading_sectors']}")
    check(j["groups"] == SNAP["groups"] and j["market"] == "US" and j["updated_at"] == SNAP["updated_at"], "나머지 스냅샷 필드는 그대로")
    check(SNAP == before and "leading_sectors" not in cache["US"], "원본 sector_map 캐시 dict 오염 없음 (얕은 복사)")

    def boom(m, force=False, now=None):
        raise RuntimeError("db down")
    MR.get_leading = boom
    A.db.session.rollback = lambda: (calls.__setitem__("rollback", calls["rollback"] + 1), orig_rb())[1]
    with A.app.test_client() as c:
        r = c.get("/api/market/sectormap?market=US")
    j2 = r.get_json()
    check(r.status_code == 200 and j2["leading_sectors"] == [] and j2["groups"] == SNAP["groups"] and calls["rollback"] >= 1,
          "get_leading 예외 → rollback 후 leading_sectors: [] · 섹터맵은 정상 응답")
    check(SNAP == before, "예외 경로에서도 원본 캐시 그대로")

    MR.get_leading = lambda m, force=False, now=None: None
    with A.app.test_client() as c:
        j3 = c.get("/api/market/sectormap?market=US").get_json()
    check(j3["leading_sectors"] == [], "get_leading 이 None 이어도 [] ")

    with A.app.test_client() as c:
        j4 = c.get("/api/market/sectormap?market=KR").get_json()
    check(j4 == {"market": "KR", "warming": True, "groups": []} and calls["warm"] == [("KR",)], "스냅샷 없음 → 예전 warming 응답 그대로")
finally:
    SM.get, MR.get_leading, SM.warmup_async = orig_get, orig_lead, orig_warm
    A.db.session.__dict__.pop("rollback", None)

print(f"\n{passed} passed, {failed} failed")
print("ALL PASS" if not failed else "SOME FAILED")


def test_all_checks_passed():
    """pytest 용: 위 검사는 import 때 실행된다. 하나라도 실패하면 여기서 실패."""
    assert failed == 0, f"{failed} checks failed (위 ✗ 출력 참고)"


if __name__ == "__main__":
    sys.exit(1 if failed else 0)
