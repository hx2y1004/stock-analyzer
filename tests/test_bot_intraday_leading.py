"""⚡ 장중 돌파(공격형 모멘텀) × 오늘의 주도 섹터 Top 2 연동 단위 테스트 (네트워크 없음).

  1) today_leading_line 문구 · _leading_today (섹터맵 groups + 스냅샷 거래량 배수, 없음/오류 → [])
  2) candidates: 주도 섹터 소속 돌파 +6(eff_score) 우선 · leading_today 필드 · 200건 모두 모은 뒤 정렬 · DB 점수 불변
  3) 신규 AI 평가 프롬프트에 오늘의 주도 섹터 1줄 · evidence_json 에 leading_today 기록 (신뢰도 계산은 원래 점수)
  4) sector_map.get 이 None · 예외여도 장중 돌파 정상 동작
로컬 DB 에 'ZZI' 시험 행을 넣으면 끝나고 지운다.
실행:  python tests/test_bot_intraday_leading.py
"""
import json
import os
import socket
import sys
from datetime import date, datetime, timedelta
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
import bots.bot_engine as BE
import bots.bot_intraday as BI
import market.market_regime as MR
import market.sector_map as SM

KST = ZoneInfo("Asia/Seoul")
NOW = datetime(2026, 12, 2, 10, 0, tzinfo=KST)
TODAY = NOW.date()
KST_DAY = datetime.now(KST).date()
_TODAY_KR = str(KST_DAY)   # _leading_today 는 스냅샷 data_date 가 오늘이어야 반영
S, AS, TS, Snap = A.AiSignal, A.AiStockAssessment, A.TrendSetup, A.ScreenerSnapshot

# ── 1) 문구 · 헬퍼 ────────────────────────────────────────────────────────────────
LEAD = {"rank": 1, "sector": "zz_power", "name": "전력·에너지", "ret_pct": 6.49, "adv_ratio": 96.2, "vol_ratio": 1.7}
check(MR.today_leading_line("KR", LEAD) == "오늘 KR 장중 주도 섹터 1위(전력·에너지 · +6.5% · 상승비율 96%)",
      f"today_leading_line: {MR.today_leading_line('KR', LEAD)}")
check(MR.today_leading_line("KR", None) == "" and MR.today_leading_line("US", dict(LEAD, adv_ratio=None)).endswith("+6.5%)"),
      "item 없으면 '' · 상승비율 없으면 생략")

GROUPS = [{"key": "zz_power", "name": "전력·에너지", "change_pct": 6.49, "advancing_count": 25, "total_count": 26,
           "members": [{"ticker": "ZZIP1.KS"}, {"ticker": "ZZIP2.KS"}, {"ticker": "ZZIP3.KS"}]},
          {"key": "zz_bio", "name": "바이오", "change_pct": -0.5, "advancing_count": 3, "total_count": 10, "members": []}]
saved_get = SM.get


def cleanup():
    for M in (S, AS, TS, Snap):
        M.query.filter(M.ticker.like("ZZI%")).delete(synchronize_session=False)
    A.db.session.commit()


with A.app.app_context():
    cleanup()
    try:
        for t, v in (("ZZIP1.KS", 2.0), ("ZZIP2.KS", 1.6), ("ZZIP3.KS", 1.2)):
            A.db.session.add(Snap(ticker=t, name=t, market="KR", volume_ratio=v))
        A.db.session.commit()
        SM.get = lambda m: {"groups": GROUPS, "data_date": _TODAY_KR} if m == "KR" else None
        lt = BI._leading_today("KR")
        check([x["sector"] for x in lt] == ["zz_power"] and lt[0]["vol_ratio"] == 1.6 and lt[0]["adv_ratio"] == 96.2,
              f"_leading_today: 섹터맵 groups + 스냅샷 거래량 배수(중앙값 1.6) → {lt}")
        check(BI._leading_today("US") == [], "섹터맵 스냅샷 없음 → []")
        SM.get = lambda m: (_ for _ in ()).throw(RuntimeError("cache broken"))
        check(BI._leading_today("KR") == [], "섹터맵 조회 예외 → [] (루프 영향 없음)")

        # ── 2) 후보 정렬 ─────────────────────────────────────────────────────────────
        t0 = datetime.utcnow()
        A.db.session.add_all([TS(ticker=t, market="KR", name=t, price=100.0, pivot=102.0, live_price=103.0, live_at=t0,
                                 computed_at=t0 - timedelta(hours=18), total_score=sc, avg_volume20=1e6)
                              for t, sc in (("ZZIA.KS", 80), ("ZZIB.KS", 76), ("ZZIC.KS", 70), ("ZZID.KS", 74), ("ZZIE.KS", 97))])
        A.db.session.commit()
        sec_map = MR._universe()[0]
        saved_sec = {t: sec_map.get(t) for t in ("ZZIB.KS", "ZZIC.KS", "ZZIE.KS")}
        sec_map["ZZIB.KS"] = sec_map["ZZIC.KS"] = sec_map["ZZIE.KS"] = ("KR", "zz_power")
        try:
            SM.get = lambda m: {"groups": GROUPS, "data_date": _TODAY_KR} if m == "KR" else None
            cs = [c for c in BI.candidates("KR") if c["ticker"].startswith("ZZI")]
            order = [c["ticker"] for c in cs]
            by = {c["ticker"]: c for c in cs}
            check(order == ["ZZIE.KS", "ZZIB.KS", "ZZIA.KS", "ZZIC.KS", "ZZID.KS"],
                  f"주도 섹터 소속 +6: 76→82 가 비주도 80 보다 먼저, 70→76 이 74 보다 먼저 · 97→100 상한 → {order}")
            check(by["ZZIB.KS"]["eff_score"] == 82 and by["ZZIB.KS"]["total_score"] == 76 and by["ZZIE.KS"]["eff_score"] == 100
                  and by["ZZIB.KS"]["leading_today"]["sector"] == "zz_power" and by["ZZIA.KS"]["leading_today"] is None
                  and by["ZZIA.KS"]["eff_score"] == 80, "eff_score(정렬용) · total_score(원래 점수) · leading_today 필드")
            check(TS.query.filter_by(ticker="ZZIB.KS").first().total_score == 76, "DB 원래 점수는 그대로")
            few = [c["ticker"] for c in BI.candidates("KR", limit=2) if c["ticker"].startswith("ZZI")]
            check(few == ["ZZIE.KS", "ZZIB.KS"], f"상위 limit 만 (모두 모은 뒤 정렬이라 주도 섹터 76점도 포함) → {few}")
            SM.get = lambda m: None
            plain = [c["ticker"] for c in BI.candidates("KR") if c["ticker"].startswith("ZZI")]
            check(plain == ["ZZIE.KS", "ZZIA.KS", "ZZIB.KS", "ZZID.KS", "ZZIC.KS"]
                  and all(c["leading_today"] is None for c in BI.candidates("KR") if c["ticker"].startswith("ZZI")),
                  f"섹터맵 없음 → 가산 없이 예전 점수순 → {plain}")
            SM.get = lambda m: (_ for _ in ()).throw(RuntimeError("boom"))
            check([c["ticker"] for c in BI.candidates("KR") if c["ticker"].startswith("ZZI")] == plain, "섹터맵 예외여도 후보 정상")
        finally:
            for t, v in saved_sec.items():
                if v is None:
                    sec_map.pop(t, None)
                else:
                    sec_map[t] = v
        cleanup()

        # ── 3) 신규 AI 평가 프롬프트 · evidence ─────────────────────────────────────────
        ai_calls = []
        saved = {k_: getattr(BE, k_) for k_ in ("_budget_used", "_budget_add", "_ai_pace", "_news_for")}
        saved_d = {k_: BE.D.get(k_) for k_ in ("ai_json", "notify", "sync", "snapshot", "macro_cached", "snapshot_earnings", "earnings_peek",
                                               "recent_disclosures", "krx_prev")}
        saved_fetch = BI.fetch_news
        cap_key = BI._cap_key("KR", TODAY)
        had_cap = A.AiCache.query.filter_by(cache_key=cap_key).first()
        had_payload = had_cap.payload_json if had_cap else None
        try:
            BE._budget_used = lambda day: 0
            BE._budget_add = lambda day, n=1: None
            BE._ai_pace = lambda: None
            BE._news_for = lambda t: []
            BI.fetch_news = lambda t, timeout=None: []
            BE.D.update(ai_json=lambda sysm, user, **kw: (ai_calls.append((kw.get("ticker"), user)),
                                                          {"confidence": 90, "verdict": "pass", "catalyst": True, "fatal_risk": False,
                                                           "structural_risk": False, "summary": "섹터 동반 돌파"})[1],
                        notify=lambda new, closed: 0, sync=lambda px: {"bought": 0}, snapshot=lambda px: None,
                        macro_cached=lambda m: None, snapshot_earnings=lambda ts: {}, earnings_peek=lambda t: None,
                        recent_disclosures=lambda t: [], krx_prev=lambda t: None)
            BE.D["ai_cache"].put(cap_key, None, "bot_ai_budget", {"n": 0}, None, 3 * 86400, use_mem=False)

            def cand(t, lead=None, score=70):
                return {"ticker": t, "name": t, "prev_close": 100.0, "price": 101.0, "pivot": 99.0, "pivot_kind": "20일 고점",
                        "avg_volume20": 50_000_000, "total_score": score, "eff_score": min(100, score + 6) if lead else score,
                        "leading_today": lead, "fund_score": 60, "change_pct": 1.0, "breakout_at": None}
            orig = socket.socket.connect
            net = []
            socket.socket.connect = lambda s_, a_: (net.append(a_), (_ for _ in ()).throw(OSError("no net")))[1]
            try:
                r = BI.run("KR", now=NOW, cands=[cand("ZZIL.KS", LEAD), cand("ZZIN.KS")])
            finally:
                socket.socket.connect = orig
            users = dict(ai_calls)
            check(r["entered"] == ["ZZIL.KS", "ZZIN.KS"] and net == [], f"두 후보 모두 진입 · 외부 호출 0 → {r['entered']}")
            check("오늘 KR 장중 주도 섹터 1위(전력·에너지 · +6.5% · 상승비율 96%)" in users.get("ZZIL.KS", ""),
                  "주도 섹터 소속 후보의 신규 AI 프롬프트에 오늘의 주도 섹터 1줄")
            check("장중 주도 섹터" not in users.get("ZZIN.KS", ""), "비주도 후보 프롬프트에는 없음")
            sl, sn = S.query.filter_by(ticker="ZZIL.KS").first(), S.query.filter_by(ticker="ZZIN.KS").first()
            el, en = json.loads(sl.evidence_json), json.loads(sn.evidence_json)
            check(el.get("leading_today") == LEAD and el.get("eff_score") == 76 and "leading_today" not in en,
                  "evidence_json: 주도 섹터 후보만 leading_today · eff_score 기록")
            check(sl.confidence == round(0.6 * 90 + 0.4 * 70) and sl.quant_score == 70,
                  f"신뢰도 · 정량 점수는 원래 점수(70) 기준 — 가산은 후보 정렬에만 (신뢰도 {sl.confidence})")
            check(sl.strategy_key == "aggressive_momentum" and S.query.filter(S.ticker.like("ZZI%"), S.strategy_key != "aggressive_momentum").count() == 0,
                  "공격형 모멘텀만 — 다른 봇(균형 · 안정 · 중장기 · 기준선) 신호 없음")
        finally:
            for k_, v in saved.items():
                setattr(BE, k_, v)
            BE.D.update(saved_d)
            BI.fetch_news = saved_fetch
            if had_cap is None:
                A.AiCache.query.filter_by(cache_key=cap_key).delete(synchronize_session=False)
            else:
                row = A.AiCache.query.filter_by(cache_key=cap_key).first()
                if row:
                    row.payload_json = had_payload
            A.db.session.commit()
    finally:
        SM.get = saved_get
        A.db.session.rollback()
        ids = [s.id for s in S.query.filter(S.ticker.like("ZZI%")).all()]
        if ids:
            A.BotPosition.query.filter(A.BotPosition.signal_id.in_(ids)).delete(synchronize_session=False)
        cleanup()

print(f"\n{passed} passed, {failed} failed")
print("ALL PASS" if not failed else "SOME FAILED")


def test_all_checks_passed():
    """pytest 용: 위 검사는 import 때 실행된다. 하나라도 실패하면 여기서 실패."""
    assert failed == 0, f"{failed} checks failed (위 ✗ 출력 참고)"


if __name__ == "__main__":
    sys.exit(1 if failed else 0)
