"""⚡ 장중 돌파 전용 추격 가드(bot_risk.intraday_gap_check) + 오늘의 주도 섹터 data_date 가드 단위 테스트 (네트워크 없음).

  1) 전일 +7.0% 이지만 돌파선 +1.5% → 통과(진입)
  2) 돌파선 +4.0% → SKIPPED_GAP (evidence gap 에 pivot_gap_pct)
  3) 돌파선 +1.0% 지만 전일 +11.0% → SKIPPED_GAP
  4) _leading_today: 섹터맵 data_date 가 오늘이 아니면 []
  5) 정규 장 마감 배치 gap_check(3/4/6% · 기대수익 35% 소진) 동작 그대로

로컬 DB(instance/portfolio.db)에 'ZZG' 시험 행을 만들었다가 끝나면 지운다. AI · 알림 · 계좌 동기화는 가짜.
실행:  python tests/test_bot_intraday_gap.py      (저장소 루트에서 · pytest 도 가능)
"""
import json
import os
import sys
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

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
import bot_engine as BE
import bot_intraday as BI
import bot_risk as BR
import sector_map as SM

KST = ZoneInfo("Asia/Seoul")
NOW = datetime(2026, 12, 2, 10, 0, tzinfo=KST)
KST_DAY = datetime.now(KST).date()
S, AS, TS, P = A.AiSignal, A.AiStockAssessment, A.TrendSetup, A.BotPosition

# ── 순수 함수 ─────────────────────────────────────────────────────────────────────
ok, why, info = BR.intraday_gap_check(107.0, 105.42, 100.0)
check(ok and why is None and info["pivot_gap_pct"] == 1.5 and info["gap_pct"] == 7.0,
      f"순수: 전일 +7.0% · 돌파선 +1.5% → 통과 ({info})")
ok, why, info = BR.intraday_gap_check(104.0, 100.0, 99.0)
check(not ok and why == "갭 가드: 돌파선 대비 +4.00% > 상한 3.5%" and info["max_above_pivot_pct"] == 3.5,
      f"순수: 돌파선 +4.0% → 보류 ('{why}')")
ok, why, info = BR.intraday_gap_check(111.0, 109.9, 100.0)
check(not ok and why == "갭 가드: 전일 대비 +11.00% > 상한 10.0%" and info["max_day_gain_pct"] == 10.0,
      f"순수: 돌파선 +1.0% · 전일 +11.0% → 보류 ('{why}')")
check(BR.intraday_gap_check(103.5, 100.0, 100.0)[0] and BR.intraday_gap_check(110.0, 109.0, 100.0)[0],
      "경계값: 돌파선 정확히 +3.5% · 전일 정확히 +10% 는 통과(초과만 보류)")
check(BR.intraday_gap_check(0, 100, 100)[0] and BR.intraday_gap_check(105, None, None)[0],
      "현재가 없음 · 기준값 없음 → 가드 생략(통과)")
g = BR.intraday_guard({"entry_guard": {"intraday_max_above_pivot": 0.02, "intraday_max_day_gain": 0.08}})
check(g == {"max_above_pivot": 0.02, "max_day_gain": 0.08} and BR.intraday_guard({}) == {"max_above_pivot": 0.035, "max_day_gain": 0.10},
      "DB entry_guard.intraday_max_above_pivot · intraday_max_day_gain 우선, 없으면 3.5% · 10%")

# ── 5) 정규 배치 갭 가드 그대로 ──────────────────────────────────────────────────────
ga = BR.entry_guard("aggressive_momentum", {})
check(ga["max_gap_pct"] == 0.06 and BR.entry_guard("conservative_value", {})["max_gap_pct"] == 0.03
      and BR.entry_guard("balanced_swing", {})["max_gap_pct"] == 0.04, "정규 갭 상한 안정 3% · 균형 4% · 공격 6% 그대로")
ok, why, _ = BR.gap_check(107.0, 100.0, 130.0, ga)
check(not ok and "시가 갭 +7.00%" in why, f"정규 gap_check: 시가 갭 +7% > 6% → 보류 ('{why}')")
ok, why, _ = BR.gap_check(105.0, 100.0, 113.4, ga)
check(not ok and "기대수익" in why, f"정규 gap_check: 기대수익 35% 소진 룰 그대로 ('{why}')")
check(BR.gap_check(102.0, 100.0, 120.0, ga)[0], "정규 gap_check: 갭 +2% · 기대수익 충분 → 통과")


def cleanup():
    ids = [s.id for s in S.query.filter(S.ticker.like("ZZG%")).all()]
    if ids:
        P.query.filter(P.signal_id.in_(ids)).delete(synchronize_session=False)
    for M in (S, AS, TS):
        M.query.filter(M.ticker.like("ZZG%")).delete(synchronize_session=False)
    A.db.session.commit()


def cand(t, price, prev, pivot):
    return {"ticker": t, "name": t, "prev_close": prev, "price": price, "pivot": pivot, "pivot_kind": "20일 고점",
            "avg_volume20": 50_000_000, "total_score": 70, "fund_score": 60, "change_pct": round((price / prev - 1) * 100, 2),
            "breakout_at": None}


with A.app.app_context():
    A.db.create_all()
    BE.seed_strategies()
    cleanup()
    saved = {k_: getattr(BE, k_) for k_ in ("_budget_used", "_budget_add", "_ai_pace", "_news_for")}
    saved_d = {k_: BE.D.get(k_) for k_ in ("ai_json", "notify", "sync", "snapshot", "macro_cached", "snapshot_earnings", "earnings_peek",
                                           "recent_disclosures", "krx_prev")}
    saved_get = SM.get
    cap_key = BI._cap_key(KST_DAY)
    had_cap = A.AiCache.query.filter_by(cache_key=cap_key).first()
    had_cap_payload = had_cap.payload_json if had_cap else None
    AI_OUT = {"confidence": 90, "verdict": "pass", "catalyst": True, "fatal_risk": False, "structural_risk": False, "summary": "돌파 호재"}
    try:
        BE._budget_used = lambda day: 0
        BE._budget_add = lambda day, n=1: None
        BE._ai_pace = lambda: None
        BE._news_for = lambda t: []
        BE.D.update(ai_json=lambda sysm, user, **kw: dict(AI_OUT), notify=lambda new, closed: 0,
                    sync=lambda px: {"bought": 0}, snapshot=lambda px: None, macro_cached=lambda m: None,
                    snapshot_earnings=lambda ts: {}, earnings_peek=lambda t: None, recent_disclosures=lambda t: [],
                    krx_prev=lambda t: None)
        SM.get = lambda m: None
        BE.D["ai_cache"].put(cap_key, None, "bot_ai_budget", {"n": 0}, None, 3 * 86400, use_mem=False)

        def run(cs):
            return BI.run("KR", now=NOW, cands=cs, macro=None)

        # 1) 전일 +7.0% · 돌파선 +1.5% → 진입
        r = run([cand("ZZGA.KS", 107.0, 100.0, 105.42)])
        sig = S.query.filter_by(ticker="ZZGA.KS").first()
        check(r["entered"] == ["ZZGA.KS"] and sig and sig.status == "ACTIVE",
              f"전일 +7.0% · 돌파선 +1.5% → 정상 돌파 진입 (예전 정규 6% 가드라면 보류) ({r.get('rejected')})")
        ev = json.loads(sig.evidence_json) if sig else {}
        check((ev.get("gap") or {}).get("pivot_gap_pct") == 1.5 and (ev.get("gap") or {}).get("kind") == "intraday",
              f"진입 신호 evidence.gap 에 장중 가드 정보 ({ev.get('gap')})")

        # 2) 돌파선 +4.0% → SKIPPED_GAP
        r = run([cand("ZZGB.KS", 104.0, 99.0, 100.0)])
        sig = S.query.filter_by(ticker="ZZGB.KS").first()
        ev = json.loads(sig.evidence_json) if sig and sig.evidence_json else {}
        check(r["entered"] == [] and sig and sig.status == "SKIPPED_GAP" and sig.fill_price is None
              and "돌파선 대비 +4.00%" in (sig.status_reason or "") and (ev.get("gap") or {}).get("pivot_gap_pct") == 4.0,
              f"돌파선 +4.0% → SKIPPED_GAP · evidence.gap 기록 ('{sig and sig.status_reason}')")

        # 3) 돌파선 +1.0% · 전일 +11.0% → SKIPPED_GAP
        r = run([cand("ZZGC.KS", 111.0, 100.0, 109.9)])
        sig = S.query.filter_by(ticker="ZZGC.KS").first()
        ev = json.loads(sig.evidence_json) if sig and sig.evidence_json else {}
        check(r["entered"] == [] and sig and sig.status == "SKIPPED_GAP" and "전일 대비 +11.00%" in (sig.status_reason or "")
              and (ev.get("gap") or {}).get("gap_pct") == 11.0,
              f"돌파선 +1.0% · 전일 +11.0% → SKIPPED_GAP ('{sig and sig.status_reason}')")

        # 4) _leading_today: data_date 가 오늘이 아니면 []
        GROUPS = [{"key": "zz_power", "name": "전력", "change_pct": 6.0, "advancing_count": 9, "total_count": 10,
                   "members": [{"ticker": "ZZGP1.KS"}, {"ticker": "ZZGP2.KS"}, {"ticker": "ZZGP3.KS"}]}]
        today = str(datetime.now(KST).date())
        yday = str(datetime.now(KST).date() - timedelta(days=1))
        SM.get = lambda m: {"groups": GROUPS, "data_date": yday}
        check(BI._leading_today("KR") == [], "섹터맵 data_date 가 어제(장 초반 첫 갱신 전) → 오늘의 주도 섹터 []")
        SM.get = lambda m: {"groups": GROUPS}
        check(BI._leading_today("KR") == [], "data_date 없음 → []")
        SM.get = lambda m: {"groups": GROUPS, "data_date": today}
        check([x["sector"] for x in BI._leading_today("KR")] == ["zz_power"], "data_date 가 오늘 → 주도 섹터 정상 산출")
    finally:
        SM.get = saved_get
        for k_, v in saved.items():
            setattr(BE, k_, v)
        for k_, v in saved_d.items():
            if v is None:
                BE.D.pop(k_, None)
            else:
                BE.D[k_] = v
        if had_cap is None:
            A.AiCache.query.filter_by(cache_key=cap_key).delete(synchronize_session=False)
        else:
            row = A.AiCache.query.filter_by(cache_key=cap_key).first()
            if row:
                row.payload_json = had_cap_payload
        A.db.session.commit()
        cleanup()

print(f"\n{passed} passed, {failed} failed")
print("ALL PASS" if not failed else "SOME FAILED")


def test_all_checks_passed():
    """pytest 용: 위 검사는 import 때 실행된다. 하나라도 실패하면 여기서 실패."""
    assert failed == 0, f"{failed} checks failed (위 ✗ 출력 참고)"


if __name__ == "__main__":
    sys.exit(1 if failed else 0)
