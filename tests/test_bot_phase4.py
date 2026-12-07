"""AI 봇 Phase 4 — AI ROI 실증 3종 · 주간 손절 오답노트 · 미국 장중 뉴스 원문(번역 없음) 단위 테스트 (네트워크 · AI 호출 없음).

로컬 DB(instance/portfolio.db)에 'ZZT' 시험 행(신호 · AI 평가)과 시험용 ai_cache 키를 만들었다가 끝나면 지우고,
원래 있던 ROI 스냅샷 · 표본 · 오답노트 캐시는 되돌린다. 집계 범위는 bot_report.D['scope'] 로 시험 행만.
실행:  python tests/test_bot_phase4.py      (저장소 루트에서 · pytest 도 가능)
"""
import json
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

import pandas as pd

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
import bots.bot_report as BR

KST = ZoneInfo("Asia/Seoul")
S, AS, AC = A.AiSignal, A.AiStockAssessment, A.AiCache
TODAY = datetime.now(KST).date()
T0 = TODAY - timedelta(days=40)                       # 평가 · 신호 기준일 (사후 20거래일이 지난 날)


def df_from(start, closes):
    idx = pd.bdate_range(start=start, periods=len(closes))
    return pd.DataFrame({"Open": closes, "High": closes, "Low": closes, "Close": closes, "Volume": [1e6] * len(closes)}, index=idx)


def cleanup():
    S.query.filter(S.ticker.like("ZZT%")).delete(synchronize_session=False)
    AS.query.filter(AS.ticker.like("ZZT%")).delete(synchronize_session=False)
    A.db.session.commit()


def closed(key, t, pnl, exit_days_ago=5, rr=2.5, path="breakout", status=None, sd=None, evidence=None, market="KR"):
    ev = evidence if evidence is not None else {"path": path}
    return S(strategy_key=key, ticker=t, name=t, market=market, signal_date=sd or (TODAY - timedelta(days=exit_days_ago + 5)),
             price_at_signal=100, entry_price=100, target_price=110, stop_price=95, rr=rr,
             status=status or ("TARGET_HIT" if pnl > 0 else "STOP_LOSS"), fill_price=100, exit_price=100 + pnl,
             exit_date=TODAY - timedelta(days=exit_days_ago), pnl_pct=pnl, evidence_json=json.dumps(ev))


with A.app.app_context():
    A.db.create_all()
    cleanup()
    KEEP = [BR.SNAP_KEY, BR.SAMPLE_KEY, BR.PM_KEY]
    backup = {k: (AC.query.filter_by(cache_key=k).first().payload_json if AC.query.filter_by(cache_key=k).first() else None) for k in KEEP}
    made_keys = set()
    BR.D["scope"] = lambda model, q: q.filter(model.ticker.like("ZZT%"))
    saved_d = {k: BR.D.get(k) for k in ("owner_ids", "notify_user", "latest_prices")}
    try:
        for k in KEEP:
            AC.query.filter_by(cache_key=k).delete()
        A.db.session.commit()

        # ── 1) 표본 0건 → 안전 표기 ──
        snap = BR.build_snapshot()
        a0, g0 = snap["approval"], snap["gap_guard"]
        check(not a0["ready"] and a0["status"] == "표본 수집 중 (0건)" and a0["gap5_pp"] is None, "① 표본 0건 → '표본 수집 중 (0건)' (NaN · 억지 수치 없음)")
        check(all(r["status"] == "표본 수집 중 (0건)" and r["excess_pp"] is None for r in snap["regime"]["rows"]), "② 국면별 0건 → 수집 중")
        check(g0["status"] == "표본 수집 중 (0건)" and g0["avg_after"] is None and g0["avoided_pct"] is None, "③ 0건 → 수집 중")
        json.dumps(snap)                                  # NaN 없이 직렬화
        check(True, "스냅샷 JSON 직렬화 OK")

        # ── 2) ① AI 승인 vs 기각 5일 · 20일 ──
        data_kr = {}
        for i in range(6):
            t = f"ZZTA{i}.KS"
            A.db.session.add(AS(ticker=t, as_of=T0, confidence=85, verdict="pass", catalyst=True, fatal_risk=False, structural_risk=False,
                                summary="승인", payload_json=json.dumps({"facts": {"종가": 100.0}})))
            data_kr[t] = df_from(T0 + timedelta(days=1), [101, 102, 103, 104, 104] + [105] * 14 + [110] + [111] * 3)   # 5일 +4 · 20일 +10
        for i in range(6):
            t = f"ZZTR{i}.KS"
            fatal = i == 0
            A.db.session.add(AS(ticker=t, as_of=T0, confidence=40, verdict="caution" if fatal else "reject", catalyst=False,
                                fatal_risk=fatal, structural_risk=False, summary="기각", payload_json=json.dumps({"facts": {"종가": 100.0}})))
            data_kr[t] = df_from(T0 + timedelta(days=1), [99, 98, 98, 97, 97] + [96] * 14 + [95] + [95] * 3)          # 5일 -3 · 20일 -5
        A.db.session.add(AS(ticker="ZZTC0.KS", as_of=T0, confidence=60, verdict="caution", catalyst=False, fatal_risk=False,
                            structural_risk=False, summary="보류", payload_json=json.dumps({"facts": {"종가": 100.0}})))
        data_kr["ZZTC0.KS"] = df_from(T0 + timedelta(days=1), [100] * 25)
        A.db.session.commit()
        n = BR.update_samples("KR", data_kr, TODAY)
        snap = BR.build_snapshot()
        ap = snap["approval"]
        check(n == 12 and ap["approved"]["n"] == 6 and ap["rejected"]["n"] == 6, f"승인 6 · 기각 6 (치명적 악재 포함) · 'caution' 은 제외 (표본 +{n})")
        check(ap["approved"]["avg5"] == 4.0 and ap["rejected"]["avg5"] == -3.0 and ap["gap5_pp"] == 7.0, f"5일 평균 +4 vs -3 → 격차 +7%p ({ap['gap5_pp']})")
        check(ap["approved"]["avg20"] == 10.0 and ap["rejected"]["avg20"] == -5.0 and ap["gap20_pp"] == 15.0, "20일 평균 +10 vs -5 → 격차 +15%p")
        check(ap["approved"]["win5"] == 100.0 and ap["rejected"]["win5"] == 0.0 and ap["ready"], "5일 승률 100% vs 0%")
        check(BR.update_samples("KR", data_kr, TODAY) == 0, "같은 배치 다시 → 이미 채운 표본은 건너뜀")
        check(BR.update_samples("US", data_kr, TODAY) == 0, "다른 시장 배치에서는 한국 종목 표본을 건드리지 않음")
        # 표본 부족 (20일 미도래)
        AS.query.filter(AS.ticker.like("ZZT%")).delete(); A.db.session.commit()
        AC.query.filter_by(cache_key=BR.SAMPLE_KEY).delete(); A.db.session.commit()
        for i in range(3):
            A.db.session.add(AS(ticker=f"ZZTS{i}.KS", as_of=TODAY - timedelta(days=8), confidence=85, verdict="pass", catalyst=True,
                                fatal_risk=False, structural_risk=False, summary="", payload_json=json.dumps({"facts": {"종가": 100.0}})))
        A.db.session.commit()
        BR.update_samples("KR", {f"ZZTS{i}.KS": df_from(TODAY - timedelta(days=7), [102] * 6) for i in range(3)}, TODAY)
        ap = BR.build_snapshot()["approval"]
        check(not ap["ready"] and ap["status"] == "표본 수집 중 (3건)" and ap["gap5_pp"] is None, "승인 3 · 기각 0 → '표본 수집 중 (3건)'")
        AS.query.filter(AS.ticker.like("ZZT%")).delete(); A.db.session.commit()
        AC.query.filter_by(cache_key=BR.SAMPLE_KEY).delete(); A.db.session.commit()

        # ── 3) ② 국면별 AI 봇 vs 대조군 ──
        d_on, d_off = TODAY - timedelta(days=30), TODAY - timedelta(days=29)
        for d, regime in ((d_on, "risk_on"), (d_off, "risk_off")):
            k = f"bot_run:KR:{d.isoformat()}"
            if not AC.query.filter_by(cache_key=k).first():
                made_keys.add(k)
                BE.D["ai_cache"].put(k, None, "bot_run", {"macro": {"regime": regime}}, None, 86400, use_mem=False)
        # v2 PR 3: AI 봇 = 공격형 모멘텀 (AI) (+ 은퇴한 안정형 예전 기록). 코어-위성(balanced_swing)은 순수 정량이라 집계 밖
        for i, (key, pnl) in enumerate((("aggressive_momentum", 5), ("aggressive_momentum", 3), ("conservative_value", 4), ("balanced_swing", 50))):
            A.db.session.add(closed(key, f"ZZTOA{i}.KS", pnl, sd=d_on))
        for i, pnl in enumerate((1, 2, 0)):
            A.db.session.add(closed("baseline_quant", f"ZZTOB{i}.KS", pnl, sd=d_on))
        A.db.session.add(closed("aggressive_momentum", "ZZTF1.KS", -2, sd=d_off))
        A.db.session.add(closed("aggressive_momentum", "ZZTI1.KS", 6, sd=TODAY - timedelta(days=10),
                                evidence={"entry_source": "intraday_breakout", "macro": {"regime": "neutral"}}))
        A.db.session.commit()
        rows = {r["regime"]: r for r in BR.build_snapshot()["regime"]["rows"]}
        on = rows["risk_on"]
        check(on["ai"]["n"] == 3 and on["ai"]["avg"] == 4.0 and on["control"]["n"] == 3 and on["control"]["avg"] == 1.0 and on["excess_pp"] == 3.0,
              f"Risk-On: AI 봇 평균 +4 (코어-위성 +50 제외) vs 대조군 +1 → 초과 +3%p")
        check(rows["risk_off"]["excess_pp"] is None and rows["risk_off"]["status"] == "표본 수집 중 (1건)", "Risk-Off 표본 1건 → 수집 중")
        check(rows["neutral"]["ai"]["n"] == 1, "장중 돌파 신호는 evidence 의 국면으로 분류")
        cleanup()

        # ── 4) ③ 시가 갭 가드 회피 효과 ──
        data_g = {}
        for i, after in enumerate((95.0, 97.0, 108.0)):
            t = f"ZZTG{i}.KS"
            A.db.session.add(S(strategy_key="balanced_swing", ticker=t, name=t, market="KR", signal_date=T0, price_at_signal=95,
                               entry_price=95, target_price=110, stop_price=90, status="SKIPPED_GAP",
                               status_reason="갭 가드: 시가 갭 +5.26% > 상한 4.0% (기준 신호 종가 95.00 → 시가 100.00)",
                               evidence_json=json.dumps({"gap_open": 100.0} if i else {})))
            data_g[t] = df_from(T0 + timedelta(days=1), [100, 99, 99, 98, 98, after, after])
        A.db.session.add(S(strategy_key="aggressive_momentum", ticker="ZZTG9.KS", name="최근", market="KR", signal_date=TODAY - timedelta(days=1),
                           price_at_signal=100, entry_price=100, target_price=110, stop_price=96, status="SKIPPED_GAP",
                           status_reason="갭 가드 … → 현재가 100.00", evidence_json=json.dumps({"gap_open": 100.0, "entry_source": "intraday_breakout"})))
        A.db.session.commit()
        BR.D["latest_prices"] = lambda ts: {"ZZTG9.KS": 90.0}
        BR.update_samples("KR", data_g, TODAY)
        g = BR.build_snapshot()["gap_guard"]
        check(g["n"] == 4 and g["avoided"] == 3 and g["avoided_pct"] == 75.0, f"보류 4건 중 그 뒤 하락 3건 → 손실 회피 75% ({g['avoided']}/{g['n']})")
        check(g["avg_after"] == round((-5 - 3 + 8 - 10) / 4, 2) and g["fallback"] == 1 and "최근 종가" in g["basis"],
              f"평균 사후 수익률 {g['avg_after']}% · 5거래일 안 된 1건은 최근 종가 기준 표시 ({g['basis']})")
        check(BR.gap_entry_price(S.query.filter_by(ticker="ZZTG0.KS").first()) == 100.0, "evidence 에 없으면 사유 문구의 '→ 시가 N' 에서 보류 가격")
        cleanup()

        # ── 5) 캐시 즉시 반환 · 비면 1회 계산 · API ──
        AC.query.filter_by(cache_key=BR.SNAP_KEY).delete(); A.db.session.commit()
        s1 = BR.get_snapshot()
        check(s1 and AC.query.filter_by(cache_key=BR.SNAP_KEY).first() is not None, "캐시가 비면 1회 즉석 계산 후 저장")
        BE.D["ai_cache"].put(BR.SNAP_KEY, None, "bot_roi_snapshot", dict(s1, marker="cached"), None, 86400, use_mem=False)
        check(BR.get_snapshot().get("marker") == "cached", "저장된 스냅샷을 그대로 반환 (다시 계산하지 않음)")
        j = A.app.test_client().get("/api/ai-bots/overview").get_json()
        check("roi" in j and "weekly_postmortem" in j and (j["roi"] or {}).get("marker") == "cached", "/api/ai-bots/overview 에 roi · weekly_postmortem")

        # ── 6) 주간 손절 오답노트 ──
        rows = [closed("balanced_swing", "ZZTP1.KS", -4, rr=2.2, path="breakout"), closed("balanced_swing", "ZZTP2.KS", -3, rr=2.4, path="breakout"),
                closed("balanced_swing", "ZZTP3.KS", 5, rr=2.1, path="breakout"),
                closed("aggressive_momentum", "ZZTP4.KS", -2, rr=1.9, evidence={"entry_source": "intraday_breakout", "path": "momentum"}),
                closed("aggressive_momentum", "ZZTP5.KS", -1, rr=1.8, evidence={"entry_source": "intraday_breakout"}),
                closed("conservative_value", "ZZTP6.KS", -5, rr=3.5, path="value_rebound"),
                closed("baseline_quant", "ZZTP7.KS", 6, rr=2.5, path="rebound"), closed("baseline_quant", "ZZTP8.KS", 2, rr=2.5, path="rebound"),
                closed("baseline_quant", "ZZTP9.KS", -3, rr=2.5, path="rebound", exit_days_ago=40)]   # 30일 밖
        A.db.session.add_all(rows); A.db.session.commit()
        pm = BR.postmortem(TODAY)
        check(pm["total"] == 8 and pm["wins"] == 3 and pm["win_rate"] == 37.5, f"최근 30일 청산 8건(40일 전 제외) · 승률 37.5% ({pm['win_rate']})")
        w = pm["weak"]
        check([(x["bot"], x["tag"], x["rr"], x["n"]) for x in w] == [
            ("aggressive_momentum", "⚡ 장중 돌파", "손익비 2 미만", 2), ("balanced_swing", "추세 돌파", "손익비 2~3", 3),
            ("conservative_value", "가치 반등", "손익비 3 이상", 1)],
            f"승률 하위 3: 손실 있는 패턴 중 표본 2건 이상 먼저(0% · 33%) → 부족하면 1건 · 승률 100% 패턴은 제외 ({[(x['tag'], x['win_rate'], x['n']) for x in w]})")
        check(pm["by_bot"]["baseline_quant"]["win_rate"] == 100.0 and pm["stop_losses"] == 5, "봇별 승률 · 손절 건수")

        notified = []
        BR.D.update(owner_ids=lambda: [1], notify_user=lambda uid, kind, title, body, link, tag=None: notified.append((uid, kind, title, body)) or True)
        sat = datetime(2026, 12, 5, 9, 5, tzinfo=KST)
        wk = BR.week_key(sat.date())
        for k in (f"bot_pm_done:{wk}", f"bot_pm_done:{BR.week_key((sat + timedelta(days=7)).date())}"):
            if AC.query.filter_by(cache_key=k).first():
                AC.query.filter_by(cache_key=k).delete()
            made_keys.add(k)
        A.db.session.commit()
        BR._done_mem.clear()
        check(BR.weekly_tick(datetime(2026, 12, 4, 10, 0, tzinfo=KST)) is None and BR.weekly_tick(datetime(2026, 12, 5, 8, 59, tzinfo=KST)) is None,
              "금요일 · 토요일 09:00 전 → 실행 안 함")
        r1 = BR.weekly_tick(sat)
        check(r1 and r1["week"] == "2026-W49" and r1["notified"] == 1 and len(notified) == 1 and notified[0][1] == "bot_weekly"
              and "청산" in notified[0][3] and "승률" in notified[0][3], f"토요일 09:05 → {r1 and r1['week']} 생성 · 소유자 알림 1회")
        check(BR.latest_postmortem()["week"] == "2026-W49", "최신 오답노트 저장 (overview weekly_postmortem)")
        check(BR.weekly_tick(sat + timedelta(hours=2)) is None and len(notified) == 1, "같은 주차 다시 → 실행 · 알림 없음 (프로세스 메모)")
        BR._done_mem.clear()
        check(BR.weekly_tick(sat + timedelta(hours=3)) is None and len(notified) == 1, "재시작(메모 없음)이어도 DB 주차 표시로 중복 차단")
        check(BR.run_weekly(sat, force=True)["notified"] == 0 and len(notified) == 1, "강제 재생성은 알림을 다시 보내지 않음")
        cleanup()
        r2 = BR.weekly_tick(sat + timedelta(days=7))
        check(r2 and r2["total"] == 0 and r2["notified"] == 0 and len(notified) == 1, "다음 주 · 최근 30일 청산 0건 → 오답노트만, 알림 생략")
        js = BR.latest_postmortem()
        check(js["total"] == 0 and js["weak"] == [] and js["win_rate"] is None, "0건 오답노트 안전 표기 (win_rate None)")
    finally:
        BR.D.pop("scope", None)
        BR.D.update(saved_d)
        BR._done_mem.clear()
        for k in made_keys:
            AC.query.filter_by(cache_key=k).delete()
        for k, v in backup.items():
            AC.query.filter_by(cache_key=k).delete()
            if v is not None:
                A.db.session.add(AC(cache_key=k, cache_type=k[:40], payload_json=v))
        A.db.session.commit()
        cleanup()

    # ── 7) 미국 장중 뉴스: 번역 없이 영문 원문 · 기본 4초 ──
    check(BI.news_timeout() == 4.0, "장중 뉴스 기본 제한 시간 4초")
    saved_n = (BE._news_for, BE.D.get("fetch_news"), BE.D.get("fetch_news_raw"))
    try:
        BE._news_for = lambda t: (_ for _ in ()).throw(AssertionError("미국은 번역 경로(_news_for)를 쓰지 않음"))
        BE.D["fetch_news_raw"] = lambda t: [{"title": "엔비디아 실적 호조", "title_orig": "Nvidia beats estimates", "desc": "Revenue up"},
                                            {"title": "", "title_orig": "Second headline"}, {"bad": 1}]
        got = BI.fetch_news("NVDA")
        check([n["title"] for n in got] == ["Nvidia beats estimates", "Second headline"] and all(n.get("lang") == "en" for n in got),
              "미국: 번역 제목 대신 영문 원문(title_orig) 헤드라인")
        prompts = {}
        real = {k: getattr(BE, k) for k in ("_budget_used", "_budget_add", "_ai_pace")}
        BE._budget_used = lambda d: 0; BE._budget_add = lambda d, n=1: None; BE._ai_pace = lambda: None
        real_ai = BE.D.get("ai_json")
        BE.D["ai_json"] = lambda sysm, user, **kw: (prompts.__setitem__(kw.get("ticker"), user),
                                                    {"confidence": 80, "verdict": "pass", "catalyst": True, "fatal_risk": False,
                                                     "structural_risk": False, "summary": "s"})[1]
        cap_key = BI._cap_key("US", TODAY)
        had = AC.query.filter_by(cache_key=cap_key).first()
        had_p = had.payload_json if had else None
        try:
            BE.D["ai_cache"].put(cap_key, None, "bot_ai_budget", {"n": 0}, None, 86400, use_mem=False)
            st = {"ai_new": 0, "ai_reused": 0, "ai_capped": 0}
            BI.assess({"ticker": "ZZTUS", "name": "ZZTUS", "price": 10.0, "change_pct": 1.0, "fund_score": 60, "total_score": 70},
                      TODAY, "", TODAY, st)
            pr = prompts.get("ZZTUS", "")
            check("Nvidia beats estimates" in pr and "엔비디아 실적 호조" not in pr, "미국 신규 AI 평가 프롬프트에 영문 원문 그대로")
            # 느린 원문 조회: 3초 → 기본 4초 안이면 기다려서 넣음
            BE.D["fetch_news_raw"] = lambda t: (time.sleep(3.0), [{"title_orig": "Slow but in time"}])[1]
            t0 = time.time()
            got = BI.fetch_news("ZZTUS2")
            check([n["title"] for n in got] == ["Slow but in time"] and 2.9 < time.time() - t0 < 4.0, "3초 걸린 원문도 기본 4초 안이면 포함")
            BE.D["fetch_news_raw"] = lambda t: (time.sleep(5.0), [{"title_orig": "Too slow"}])[1]
            t0 = time.time()
            got = BI.fetch_news("ZZTUS3")
            check(got == [] and time.time() - t0 < 4.6, f"5초 걸리면 4초에서 포기 → 뉴스 없이 ({time.time() - t0:.1f}초)")
            BE.D["fetch_news_raw"] = lambda t: (_ for _ in ()).throw(ConnectionError("down"))
            check(BI.fetch_news("ZZTUS4") == [], "원문 조회 실패 → [] 안전 폴백")
        finally:
            for k, v in real.items():
                setattr(BE, k, v)
            BE.D["ai_json"] = real_ai
            if had is None:
                AC.query.filter_by(cache_key=cap_key).delete()
            else:
                had.payload_json = had_p
            AS.query.filter(AS.ticker.like("ZZT%")).delete()
            A.db.session.commit()
    finally:
        BE._news_for = saved_n[0]
        BE.D["fetch_news"] = saved_n[1]
        if saved_n[2] is None:
            BE.D.pop("fetch_news_raw", None)
        else:
            BE.D["fetch_news_raw"] = saved_n[2]

print(f"\n{passed} passed, {failed} failed")
print("ALL PASS" if not failed else "SOME FAILED")


def test_all_checks_passed():
    """pytest 용: 위 검사는 import 때 실행된다. 하나라도 실패하면 여기서 실패."""
    assert failed == 0, f"{failed} checks failed (위 ✗ 출력 참고)"


if __name__ == "__main__":
    sys.exit(1 if failed else 0)
