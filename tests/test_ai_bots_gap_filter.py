"""/ai-bots '신호 사후 검증' 목록 — 갭 과열 보류(SKIPPED_GAP)가 실제 신호를 밀어내지 않는지 (네트워크 없음).

로컬 DB 에 'ZZT' 시험 신호(공격형 봇 키)를 넣고 /api/ai-bots/<key> 응답을 확인한 뒤 지운다.
실행:  python tests/test_ai_bots_gap_filter.py      (저장소 루트에서 · pytest 도 가능)
"""
import os
import sys
from datetime import date, timedelta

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

S = A.AiSignal
KEY = "aggressive_momentum"
BASE = date(2099, 1, 1)          # 기존 신호보다 항상 최신 → 정렬 위쪽

with A.app.app_context():
    A.db.create_all()
    if not A.BotStrategy.query.filter_by(key=KEY).first():
        print("· 봇 전략이 로컬 DB 에 없어 앱 시작 시드를 기다릴 수 없음 — 검사 생략")
    else:
        S.query.filter(S.ticker.like("ZZT%")).delete(synchronize_session=False)
        A.db.session.commit()
        before_all = S.query.filter_by(strategy_key=KEY).count()
        before_gap = S.query.filter_by(strategy_key=KEY, status="SKIPPED_GAP").count()
        try:
            def sig(t, st, d):
                return S(strategy_key=KEY, ticker=t, name=t, market="US", side="BUY", signal_date=d,
                         price_at_signal=100.0, entry_price=100.0, target_price=110.0, stop_price=95.0,
                         status=st, status_reason="시가 갭 7%" if st == "SKIPPED_GAP" else None)
            # 실제 신호 3건은 가장 오래된 날짜, 보류 120건은 그보다 최신 → 예전 '최근 100건' 이면 실제 신호가 모두 밀려났다
            for i, st in enumerate(("CLOSED", "ACTIVE", "PENDING")):
                A.db.session.add(sig(f"ZZTR{i}", st, BASE + timedelta(days=i)))
            for i in range(120):
                A.db.session.add(sig(f"ZZTG{i}", "SKIPPED_GAP", BASE + timedelta(days=10 + i)))
            A.db.session.commit()

            with A.app.test_client() as c:
                r = c.get(f"/api/ai-bots/{KEY}")
                j = r.get_json() or {}
            sigs = j.get("signals") or []
            mine = [s for s in sigs if str(s.get("ticker", "")).startswith("ZZT")]
            real = [s for s in mine if s["status"] != "SKIPPED_GAP"]
            gap = [s for s in sigs if s["status"] == "SKIPPED_GAP"]
            check(r.status_code == 200, "GET /api/ai-bots/<key> 200")
            check(len(real) == 3, f"보류 120건이 더 최신이어도 실제 신호 3건이 목록에 남음 ({len(real)}건)")
            check(len(gap) == 100, f"보류 신호는 최근 100건까지 ({len(gap)}건)")
            check(j.get("signals_gap_total") == before_gap + 120, f"signals_gap_total = {j.get('signals_gap_total')}")
            check(j.get("signals_total") == before_all + 123, "signals_total 은 보류 포함 전체 (하위 호환)")
            ds = [(s["signal_date"], s["id"]) for s in sigs]
            check(ds == sorted(ds, reverse=True), "합친 목록도 신호일 · id 최신순")
        finally:
            S.query.filter(S.ticker.like("ZZT%")).delete(synchronize_session=False)
            A.db.session.commit()

print(f"\n{passed} passed, {failed} failed")
print("ALL PASS" if not failed else "SOME FAILED")


def test_all_checks_passed():
    """pytest 용: 위 검사는 import 때 실행된다. 하나라도 실패하면 여기서 실패."""
    assert failed == 0, f"{failed} checks failed (위 ✗ 출력 참고)"


if __name__ == "__main__":
    sys.exit(1 if failed else 0)
