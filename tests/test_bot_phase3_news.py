"""AI 봇 Phase 3 보강 — 장중 돌파 신규 AI 평가에 뉴스 헤드라인(최대 5건 · 2.5초 제한) 주입 단위 테스트 (네트워크 없음).

뉴스 헬퍼(bot_engine._news_for)와 AI 호출은 가짜로 바꾼다. 로컬 DB 의 'ZZT' 시험 AI 평가는 끝나면 지우고,
장중 AI 카운터는 원래 값으로 되돌린다.
실행:  python tests/test_bot_phase3_news.py      (저장소 루트에서 · pytest 도 가능)
"""
import os
import sys
import time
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

AS = A.AiStockAssessment
TODAY = date(2026, 12, 2)
KST_DAY = datetime.now(ZoneInfo("Asia/Seoul")).date()


def cand(t):
    return {"ticker": t, "name": t, "prev_close": 100.0, "price": 101.0, "pivot": 99.0, "pivot_kind": "20일 고점",
            "avg_volume20": 5e7, "total_score": 70, "fund_score": 60, "change_pct": 1.0}


def news(n):
    return [{"title": f"헤드라인 {i}", "title_orig": f"Headline {i}", "desc": f"요약 {i}"} for i in range(1, n + 1)]


with A.app.app_context():
    A.db.create_all()
    AS.query.filter(AS.ticker.like("ZZT%")).delete(synchronize_session=False)
    A.db.session.commit()
    prompts, news_calls = {}, []
    saved = {k: getattr(BE, k) for k in ("_news_for", "_budget_used", "_budget_add", "_ai_pace")}
    saved_d = {k: BE.D.get(k) for k in ("ai_json", "recent_disclosures")}
    cap_key = BI._cap_key("KR", TODAY)
    had = A.AiCache.query.filter_by(cache_key=cap_key).first()
    had_payload = had.payload_json if had else None
    try:
        BE._budget_used = lambda day: 0
        BE._budget_add = lambda day, n=1: None
        BE._ai_pace = lambda: None
        BE.D.update(ai_json=lambda sysm, user, **kw: (prompts.__setitem__(kw.get("ticker"), user),
                                                      {"confidence": 90, "verdict": "pass", "catalyst": True, "fatal_risk": False,
                                                       "structural_risk": False, "summary": "s"})[1],
                    recent_disclosures=lambda t: ["11/30 [긍정] 수주: 계약 500억"])
        BE.D["ai_cache"].put(cap_key, None, "bot_ai_budget", {"n": 0}, None, 86400, use_mem=False)

        # 1) 신규 평가: 뉴스 최대 5건 주입 (앱 컨텍스트 안에서 조회)
        def ok_news(t):
            from flask import has_app_context
            news_calls.append((t, has_app_context()))
            return news(7)
        BE._news_for = ok_news
        st = {"ai_new": 0, "ai_reused": 0, "ai_capped": 0}
        a = BI.assess(cand("ZZTN1.KS"), TODAY, "매크로 중립", KST_DAY, st)
        pr = prompts.get("ZZTN1.KS", "")
        check(a is not None and st["ai_new"] == 1 and news_calls == [("ZZTN1.KS", True)], "신규 AI 호출 직전에 뉴스 1회 조회 (작업 스레드에도 앱 컨텍스트)")
        check(all(f"Headline {i}" in pr for i in range(1, 6)) and "Headline 6" not in pr and st.get("news") == 5,
              "프롬프트 [최근 뉴스]에 헤드라인 최대 5건 (6 · 7번째 제외)")
        check("[최근 14일 공시·내부자" in pr, "공시·내부자 요약도 그대로 함께")

        # 2) 3일 캐시 재사용 → 뉴스 조회 안 함
        news_calls.clear()
        A.db.session.add(AS(ticker="ZZTN2.KS", as_of=TODAY - timedelta(days=1), confidence=88, verdict="pass", catalyst=True,
                            fatal_risk=False, structural_risk=False, summary="캐시"))
        A.db.session.commit()
        st = {"ai_new": 0, "ai_reused": 0, "ai_capped": 0}
        a = BI.assess(cand("ZZTN2.KS"), TODAY, "", KST_DAY, st)
        check(a is not None and st["ai_reused"] == 1 and news_calls == [] and "ZZTN2.KS" not in prompts,
              "3일 안 평가 재사용 → 뉴스 · AI 호출 0회")

        # 3) 장중 캡 도달 → 뉴스도 조회 안 함
        BE.D["ai_cache"].put(cap_key, None, "bot_ai_budget", {"n": BI.ai_cap()}, None, 86400, use_mem=False)
        st = {"ai_new": 0, "ai_reused": 0, "ai_capped": 0}
        a = BI.assess(cand("ZZTN3.KS"), TODAY, "", KST_DAY, st)
        check(a is None and st["ai_capped"] == 1 and news_calls == [], "장중 AI 캡 도달 → 뉴스 조회도 하지 않음")
        BE.D["ai_cache"].put(cap_key, None, "bot_ai_budget", {"n": 0}, None, 86400, use_mem=False)

        # 4) 느린 뉴스 → 제한 시간 뒤 바로 진행 (공시·내부자만으로 평가)
        def slow(t):
            time.sleep(3.0)
            return news(3)
        BE._news_for = slow
        os.environ["BOT_INTRADAY_NEWS_TIMEOUT"] = "0.4"
        t0 = time.time()
        st = {"ai_new": 0, "ai_reused": 0, "ai_capped": 0}
        a = BI.assess(cand("ZZTN4.KS"), TODAY, "", KST_DAY, st)
        el = time.time() - t0
        pr = prompts.get("ZZTN4.KS", "")
        check(a is not None and el < 1.5 and st["ai_new"] == 1, f"뉴스 3초 지연 · 제한 0.4초 → {el:.2f}초 만에 평가 진행 (기다리지 않음)")
        check('[최근 뉴스]\n[]' in pr and "[최근 14일 공시·내부자" in pr, "시간 초과 → 뉴스 없이 공시·내부자 요약만")
        del os.environ["BOT_INTRADAY_NEWS_TIMEOUT"]
        check(BI.news_timeout() == 4.0, "기본 제한 시간 4초 (Phase 4 에서 2.5 → 4)")

        # 5) 뉴스 오류 · 이상한 값 → 안전 폴백
        def boom(t):
            raise ConnectionError("news down")
        BE._news_for = boom
        st = {"ai_new": 0, "ai_reused": 0, "ai_capped": 0}
        a = BI.assess(cand("ZZTN5.KS"), TODAY, "", KST_DAY, st)
        check(a is not None and '[최근 뉴스]\n[]' in prompts.get("ZZTN5.KS", ""), "뉴스 조회 예외 → 예외 없이 뉴스 없이 평가")
        BE._news_for = lambda t: [None, "문자열", {"desc": "제목 없음"}, {"title": "정상 제목"}]
        check(BI.fetch_news("ZZTX.KS") == [{"title": "정상 제목"}], "제목 없는 항목 · 형식이 다른 값은 버림")
        BE._news_for = lambda t: None
        check(BI.fetch_news("ZZTX.KS") == [], "None → 빈 목록")
    finally:
        for k, v in saved.items():
            setattr(BE, k, v)
        BE.D.update(saved_d)
        os.environ.pop("BOT_INTRADAY_NEWS_TIMEOUT", None)
        if had is None:
            A.AiCache.query.filter_by(cache_key=cap_key).delete(synchronize_session=False)
        else:
            row = A.AiCache.query.filter_by(cache_key=cap_key).first()
            if row:
                row.payload_json = had_payload
        AS.query.filter(AS.ticker.like("ZZT%")).delete(synchronize_session=False)
        A.db.session.commit()

print(f"\n{passed} passed, {failed} failed")
print("ALL PASS" if not failed else "SOME FAILED")


def test_all_checks_passed():
    """pytest 용: 위 검사는 import 때 실행된다. 하나라도 실패하면 여기서 실패."""
    assert failed == 0, f"{failed} checks failed (위 ✗ 출력 참고)"


if __name__ == "__main__":
    sys.exit(1 if failed else 0)
