"""⚡ 장중 돌파 SKIPPED_GAP 당일 쿨다운 + 구버전 SKIPPED_GAP 1회 정리 단위 테스트 (네트워크 없음).

  1) blocked_today: SKIPPED_GAP 은 당일만 차단(어제 것은 24시간 안이어도 통과) · CANCELLED 는 4일 차단 유지
  2) cleanup_legacy_gap_skips: 공격형 · 2026-12-03 · 장중 돌파 · gap 에 pivot_gap_pct 없는 SKIPPED_GAP 만 삭제,
     새 버전 · 정규 배치 · 다른 날짜 · 다른 봇 · 다른 상태는 유지, 2번째 실행은 아무것도 안 함, 실패해도 예외 없음

로컬 DB(instance/portfolio.db)에 'ZZK' 시험 행을 만들었다가 지우고, 완료 플래그(ai_cache)는 원래 상태로 되돌린다.
실행:  python tests/test_bot_intraday_cooldown.py      (저장소 루트에서 · pytest 도 가능)
"""
import json
import os
import sys
from datetime import date, datetime, timedelta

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
import bots.bot_engine as BE
import bots.bot_intraday as BI

S, C = A.AiSignal, A.AiCache
TODAY = date(2026, 12, 3)
NOW_UTC = datetime(2026, 12, 3, 2, 0)          # 11:00 KST
FLAG = BI.LEGACY_GAP_FLAG


def cleanup():
    S.query.filter(S.ticker.like("ZZK%")).delete(synchronize_session=False)
    A.db.session.commit()


def sig(t, status, sd, created, strategy="aggressive_momentum", ev=None, raw=None):
    A.db.session.add(S(strategy_key=strategy, ticker=t, name=t, market="KR", signal_date=sd, price_at_signal=100, entry_price=100,
                       target_price=110, stop_price=96, status=status, created_at=created,
                       evidence_json=raw if raw is not None else (json.dumps(ev, ensure_ascii=False) if ev is not None else None)))


OLD_GAP = {"gap_pct": 7.2, "max_gap_pct": 6.0, "upside_pct": 12.0}
NEW_GAP = {"pivot_gap_pct": 4.1, "max_above_pivot_pct": 3.5, "gap_pct": 6.0, "max_day_gain_pct": 10.0, "kind": "intraday"}
legacy = lambda: {"entry_source": "intraday_breakout", "gap": dict(OLD_GAP)}

with A.app.app_context():
    A.db.create_all()
    cleanup()
    saved_flag = C.query.filter_by(cache_key=FLAG).first()
    saved_flag_payload = saved_flag.payload_json if saved_flag else None
    saved_flag_exp = getattr(saved_flag, "expires_at", None) if saved_flag else None
    saved_flag_type = saved_flag.cache_type if saved_flag else None
    try:
        # ── 1) blocked_today ─────────────────────────────────────────────────────────
        sig("ZZKA.KS", "SKIPPED_GAP", TODAY - timedelta(days=1), NOW_UTC - timedelta(hours=20), ev=legacy())
        sig("ZZKB.KS", "SKIPPED_GAP", TODAY, NOW_UTC - timedelta(hours=1), ev=legacy())
        sig("ZZKC.KS", "CANCELLED", TODAY - timedelta(days=3), NOW_UTC - timedelta(hours=72))
        sig("ZZKD.KS", "CANCELLED", TODAY - timedelta(days=5), NOW_UTC - timedelta(hours=120))
        sig("ZZKE.KS", "SKIPPED_GAP", TODAY - timedelta(days=2), NOW_UTC - timedelta(hours=44))
        A.db.session.commit()
        check(BI.blocked_today("ZZKA.KS", TODAY, NOW_UTC) is None, "어제 SKIPPED_GAP(20시간 전) → 차단 안 함 (다음 거래일 재돌파 검토)")
        check(BI.blocked_today("ZZKB.KS", TODAY, NOW_UTC) == "오늘 SKIPPED_GAP 기각", "오늘 SKIPPED_GAP → 차단")
        check(BI.blocked_today("ZZKE.KS", TODAY, NOW_UTC) is None, "그저께 SKIPPED_GAP → 차단 안 함")
        check(BI.blocked_today("ZZKC.KS", TODAY, NOW_UTC) == "최근 CANCELLED 기각", "CANCELLED 3일 전 → 기존처럼 4일 차단")
        check(BI.blocked_today("ZZKD.KS", TODAY, NOW_UTC) is None, "CANCELLED 5일 전 → 차단 해제")
        cleanup()

        # ── 2) 1회 정리 ──────────────────────────────────────────────────────────────
        C.query.filter_by(cache_key=FLAG).delete(synchronize_session=False)
        A.db.session.commit()
        t0 = datetime.utcnow()
        sig("ZZKL1.KS", "SKIPPED_GAP", TODAY, t0, ev=legacy())                                         # 삭제
        sig("ZZKL2.KS", "SKIPPED_GAP", TODAY, t0, ev=legacy())                                         # 삭제
        sig("ZZKN.KS", "SKIPPED_GAP", TODAY, t0, ev={"entry_source": "intraday_breakout", "gap": NEW_GAP})  # 새 버전 유지
        sig("ZZKR.KS", "SKIPPED_GAP", TODAY, t0, ev={"gap": dict(OLD_GAP)})                            # 정규 배치 유지
        sig("ZZKY.KS", "SKIPPED_GAP", TODAY - timedelta(days=1), t0, ev=legacy())                      # 다른 날짜 유지
        sig("ZZKS.KS", "SKIPPED_GAP", TODAY, t0, strategy="balanced_swing", ev=legacy())               # 다른 봇 유지
        sig("ZZKX.KS", "CANCELLED", TODAY, t0, ev=legacy())                                            # 다른 상태 유지
        sig("ZZKJ.KS", "SKIPPED_GAP", TODAY, t0, raw="{not json")                                      # 파싱 실패 유지
        sig("ZZKG.KS", "SKIPPED_GAP", TODAY, t0, ev={"entry_source": "intraday_breakout"})             # gap 없음 유지
        A.db.session.commit()
        n = BI.cleanup_legacy_gap_skips()
        left = sorted(s.ticker for s in S.query.filter(S.ticker.like("ZZK%")).all())
        check(n == 2 and left == sorted(["ZZKN.KS", "ZZKR.KS", "ZZKY.KS", "ZZKS.KS", "ZZKX.KS", "ZZKJ.KS", "ZZKG.KS"]),
              f"구버전 장중 돌파 SKIPPED_GAP 2건만 삭제 (삭제 {n} · 남음 {left})")
        hit = BE.D["ai_cache"].get(FLAG, use_mem=False)
        check(bool(hit) and (hit[0] or {}).get("deleted") == 2, f"완료 플래그 저장 ({hit and hit[0]})")

        sig("ZZKL3.KS", "SKIPPED_GAP", TODAY, t0, ev=legacy())
        A.db.session.commit()
        n2 = BI.cleanup_legacy_gap_skips()
        check(n2 is None and S.query.filter_by(ticker="ZZKL3.KS").count() == 1,
              "2번째 실행 → 플래그가 있어 아무것도 삭제하지 않음 (None)")

        # 실패해도 예외 없이 0 · 롤백
        C.query.filter_by(cache_key=FLAG).delete(synchronize_session=False)
        A.db.session.commit()
        saved_model = BE.D["AiSignal"]

        class Broken:
            @property
            def query(self):
                raise RuntimeError("db down")
        BE.D["AiSignal"] = Broken()
        try:
            n3 = BI.cleanup_legacy_gap_skips()
        except Exception as e:                              # noqa: BLE001
            n3 = e
        finally:
            BE.D["AiSignal"] = saved_model
        check(n3 == 0 and not BE.D["ai_cache"].get(FLAG, use_mem=False), "조회 실패 → 예외 없이 0, 플래그 저장 안 함(다음 시작에 재시도)")
    finally:
        cleanup()
        C.query.filter_by(cache_key=FLAG).delete(synchronize_session=False)
        if saved_flag is not None:
            A.db.session.add(C(cache_key=FLAG, ticker=None, cache_type=saved_flag_type, payload_json=saved_flag_payload,
                               **({"expires_at": saved_flag_exp} if saved_flag_exp is not None else {})))
        A.db.session.commit()

print(f"\n{passed} passed, {failed} failed")
print("ALL PASS" if not failed else "SOME FAILED")


def test_all_checks_passed():
    """pytest 용: 위 검사는 import 때 실행된다. 하나라도 실패하면 여기서 실패."""
    assert failed == 0, f"{failed} checks failed (위 ✗ 출력 참고)"


if __name__ == "__main__":
    sys.exit(1 if failed else 0)
