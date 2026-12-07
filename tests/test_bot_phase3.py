"""AI 봇 Phase 3 — 공격형 모멘텀 × ⚡ 장중 돌파 50% 분할 진입 단위 테스트 (네트워크 없음).

로컬 DB(instance/portfolio.db)에 'ZZT' 시험 행(추세 셋업 · 신호 · AI 평가 · 봇 포지션)을 만들었다가 끝나면 지운다.
AI 호출 · 알림 · 계좌 동기화(매수 함수)는 가짜로 바꾸고, 장중 AI 카운터는 원래 값으로 되돌린다.
실행:  python tests/test_bot_phase3.py      (저장소 루트에서 · pytest 도 가능)
"""
import json
import os
import socket
import sys
from datetime import date, datetime, timedelta
from types import SimpleNamespace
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


KST, ET = ZoneInfo("Asia/Seoul"), ZoneInfo("America/New_York")

import app as A
import bots.bot_engine as BE
import bots.bot_intraday as BI
import bots.bot_trader as BT

# ── 1) 시간 가드 ────────────────────────────────────────────────────────────────
k = lambda h, m, d=date(2026, 12, 2): datetime(d.year, d.month, d.day, h, m, tzinfo=KST)
u = lambda h, m, d=date(2026, 12, 2): datetime(d.year, d.month, d.day, h, m, tzinfo=ET)
check([BI.window_ok("KR", k(9, 9)), BI.window_ok("KR", k(9, 10)), BI.window_ok("KR", k(15, 9)), BI.window_ok("KR", k(15, 10))]
      == [False, True, True, False], "한국: 09:10 ~ 15:10 KST 만 (09:09 · 15:10 제외)")
check([BI.window_ok("US", u(9, 39)), BI.window_ok("US", u(9, 40)), BI.window_ok("US", u(15, 39)), BI.window_ok("US", u(15, 40))]
      == [False, True, True, False], "미국: 개장 10분 후 ~ 마감 20분 전 (09:40 ~ 15:40 ET)")
check(not BI.window_ok("KR", k(11, 0, date(2026, 12, 5))) and not BI.window_ok("US", u(11, 0, date(2026, 12, 5))), "주말 → 실행 안 함")
check(BI.window_ok("US", u(12, 39, date(2026, 11, 27))) and not BI.window_ok("US", u(12, 40, date(2026, 11, 27))),
      "미국 조기폐장일(13:00 마감) → 12:40 이후 실행 안 함")

S, AS, TS, P = A.AiSignal, A.AiStockAssessment, A.TrendSetup, A.BotPosition
NOW = k(10, 0)
TODAY = NOW.date()
KST_DAY = datetime.now(KST).date()


def cleanup():
    ids = [s.id for s in S.query.filter(S.ticker.like("ZZT%")).all()]
    if ids:
        P.query.filter(P.signal_id.in_(ids)).delete(synchronize_session=False)
    S.query.filter(S.ticker.like("ZZT%")).delete(synchronize_session=False)
    AS.query.filter(AS.ticker.like("ZZT%")).delete(synchronize_session=False)
    TS.query.filter(TS.ticker.like("ZZT%")).delete(synchronize_session=False)
    A.db.session.commit()


def cand(t, price=101.0, prev=100.0, avgvol=50_000_000, score=70, name=None):
    return {"ticker": t, "name": name or t, "prev_close": prev, "price": price, "pivot": prev * 0.99, "pivot_kind": "20일 고점",
            "avg_volume20": avgvol, "total_score": score, "fund_score": 60, "change_pct": round((price / prev - 1) * 100, 2),
            "breakout_at": None}


with A.app.app_context():
    A.db.create_all()
    BE.seed_strategies()
    cleanup()

    # ── 2) 후보: trend_setups 에서 지금 돌파 중인 종목만 (DB) ──
    t0 = datetime.utcnow()
    A.db.session.add_all([
        TS(ticker="ZZTB1.KS", market="KR", name="돌파", price=100.0, pivot=102.0, live_price=103.0, live_at=t0, computed_at=t0 - timedelta(hours=18),
           total_score=60, avg_volume20=1e6),
        TS(ticker="ZZTB2.KS", market="KR", name="미돌파", price=100.0, pivot=102.0, live_price=101.0, live_at=t0, computed_at=t0 - timedelta(hours=18), total_score=80),
        TS(ticker="ZZTB3.KS", market="KR", name="지난값", price=100.0, pivot=102.0, live_price=105.0, live_at=t0 - timedelta(hours=20), computed_at=t0 - timedelta(hours=18), total_score=90),
        TS(ticker="ZZTB4.KS", market="KR", name="기준가없음", price=100.0, pivot=None, live_price=105.0, live_at=t0, computed_at=t0 - timedelta(hours=18), total_score=95),
    ])
    A.db.session.commit()
    cs = [c for c in BI.candidates("KR") if c["ticker"].startswith("ZZT")]
    check([c["ticker"] for c in cs] == ["ZZTB1.KS"] and cs[0]["prev_close"] == 100.0 and cs[0]["price"] == 103.0,
          "후보: 이번 세션 실시간값 · 현재가 > 돌파 기준가만 (미돌파 · 확정 전 값 · 기준가 없음 제외)")
    cleanup()

    # ── 공통 스텁 ──
    ai_calls, notified, synced = [], [], []
    saved = {k_: getattr(BE, k_) for k_ in ("_budget_used", "_budget_add", "_ai_pace", "_news_for")}
    saved_d = {k_: BE.D.get(k_) for k_ in ("ai_json", "notify", "sync", "snapshot", "macro_cached", "snapshot_earnings", "earnings_peek",
                                           "recent_disclosures", "krx_prev")}
    cap_key = BI._cap_key("KR", TODAY)
    had_cap = A.AiCache.query.filter_by(cache_key=cap_key).first()
    had_cap_payload = had_cap.payload_json if had_cap else None
    AI_OUT = {"confidence": 90, "verdict": "pass", "catalyst": True, "fatal_risk": False, "structural_risk": False, "summary": "돌파 호재"}

    def set_cap(n):
        BE.D["ai_cache"].put(cap_key, None, "bot_ai_budget", {"n": n}, None, 3 * 86400, use_mem=False)

    try:
        BE._budget_used = lambda day: 0
        BE._budget_add = lambda day, n=1: None
        BE._ai_pace = lambda: None
        BE._news_for = lambda t: []                    # 뉴스 헤드라인 주입은 test_bot_phase3_news.py 에서 따로 확인
        BE.D.update(ai_json=lambda sysm, user, **kw: (ai_calls.append((kw.get("ticker"), user)), dict(AI_OUT))[1],
                    notify=lambda new, closed: notified.append([s.ticker for s in new]) or 0,
                    sync=lambda px: synced.append(dict(px)) or {"bought": 0}, snapshot=lambda px: None,
                    macro_cached=lambda m: None, snapshot_earnings=lambda ts: {}, earnings_peek=lambda t: None,
                    recent_disclosures=lambda t: ["11/30 [긍정] 수주: 계약 500억"] if t == "ZZTA.KS" else [], krx_prev=lambda t: None)

        def run(cs, macro=None, now=NOW):
            return BI.run("KR", now=now, cands=cs, macro=macro)

        # ── 3) 정상 진입 · 공격형 전용 · 50% 표시 · 공시 주입 ──
        set_cap(0)
        with_net = []
        orig = socket.socket.connect
        socket.socket.connect = lambda s_, a_: (with_net.append(a_), (_ for _ in ()).throw(OSError("no net")))[1]
        try:
            r = run([cand("ZZTA.KS")])
        finally:
            socket.socket.connect = orig
        sig = S.query.filter_by(ticker="ZZTA.KS").first()
        ev = json.loads(sig.evidence_json) if sig else {}
        check(r["entered"] == ["ZZTA.KS"] and sig.strategy_key == "aggressive_momentum" and sig.status == "ACTIVE"
              and sig.fill_price == 101.0 and sig.filled_date == TODAY, "정상: 공격형 모멘텀 신호 ACTIVE · 현재가 체결")
        check(ev.get("entry_source") == "intraday_breakout" and ev.get("size_mult") == 0.5 and sig.reason.startswith("⚡ 장중 돌파"),
              f"출처 표시: entry_source=intraday_breakout · size_mult 0.5 · '{sig.reason[:40]}'")
        check(S.query.filter(S.ticker.like("ZZT%"), S.strategy_key != "aggressive_momentum").count() == 0, "다른 봇(균형형 · 안정형 · 기준선) 신호 없음")
        check(len(ai_calls) == 1 and "[최근 14일 공시·내부자" in ai_calls[0][1] and r["ai_new"] == 1, "AI 신규 1회 · 최근 14일 공시 주입")
        check(BI.intraday_ai_used("KR", TODAY) == 1, "장중 AI 카운터 +1")
        check(synced and synced[-1].get("ZZTA.KS") == 101.0 and notified == [["ZZTA.KS"]], "계좌 동기화 · 새 신호 알림 호출")
        check(with_net == [], "장중 진입(후보 · 공시 · 캐시 조회): 외부 네트워크 호출 0건 (뉴스 · AI 는 가짜)")
        api_sig = A._signal_dict(sig)
        check(api_sig["entry_source"] == "intraday_breakout", "API 신호 dict 에 entry_source")

        # ── 4) 당일 중복 진입 차단 ──
        n_ai = len(ai_calls)
        r = run([cand("ZZTA.KS")])
        check(r["entered"] == [] and "보유" in r["rejected"].get("ZZTA.KS", "") and len(ai_calls) == n_ai, "이미 보유(ACTIVE) → 재진입 차단 · AI 호출 없음")
        sig.status, sig.exit_price, sig.exit_date, sig.pnl_pct = "STOP_LOSS", 97.0, TODAY, -4.0
        A.db.session.commit()
        r = run([cand("ZZTA.KS")])
        check(r["entered"] == [] and "오늘" in r["rejected"].get("ZZTA.KS", ""), f"오늘 이미 진입 후 청산 → 재진입 차단 ({r['rejected'].get('ZZTA.KS')})")
        A.db.session.add(S(strategy_key="aggressive_momentum", ticker="ZZTG.KS", name="g", market="KR", signal_date=TODAY,
                           price_at_signal=100, entry_price=100, target_price=110, stop_price=96, status="SKIPPED_GAP",
                           created_at=datetime.utcnow() - timedelta(hours=30)))
        A.db.session.add(S(strategy_key="aggressive_momentum", ticker="ZZTJ.KS", name="j", market="KR", signal_date=TODAY - timedelta(days=1),
                           price_at_signal=100, entry_price=100, target_price=110, stop_price=96, status="SKIPPED_GAP",
                           created_at=datetime.utcnow() - timedelta(hours=20)))
        A.db.session.commit()
        r = run([cand("ZZTG.KS")])
        check(r["entered"] == [] and "SKIPPED_GAP" in r["rejected"].get("ZZTG.KS", ""), "오늘 시가 갭 기각(SKIPPED_GAP) 종목 → 재진입 차단")
        r = run([cand("ZZTJ.KS")])
        check(r["entered"] == ["ZZTJ.KS"], f"어제 SKIPPED_GAP(24시간 안이어도) → 오늘 재돌파면 다시 검토 ({r['rejected'].get('ZZTJ.KS')})")
        A.db.session.add(S(strategy_key="balanced_swing", ticker="ZZTH.KS", name="h", market="KR", signal_date=TODAY,
                           price_at_signal=100, entry_price=100, target_price=110, stop_price=96, status="ACTIVE"))
        A.db.session.commit()
        r = run([cand("ZZTH.KS")])
        check(r["entered"] == ["ZZTH.KS"], "다른 봇(균형형) 보유는 공격형 진입을 막지 않음 (봇별 독립)")
        cleanup()

        # ── 5) 갭 가드 · 거래대금 · 실적 블랙아웃 · Risk-Off ──
        n_ai = len(ai_calls)
        r = run([cand("ZZTX.KS", price=103.0, prev=99.0)])                # pivot 98.01 → 돌파선 +5.09%
        g = S.query.filter_by(ticker="ZZTX.KS").first()
        w = BI._PULLBACK_WATCH.get(("KR", "ZZTX.KS"))
        check(g is None and r["watching"] == ["ZZTX.KS"] and w and "돌파선 대비 +5.09%" in w["why"] and len(ai_calls) == n_ai,
              f"돌파선 +5.1% > 5.0% → 바로 SKIPPED_GAP 대신 눌림목 감시 등록 · DB 기록 · AI 호출 없음 ('{w and w['why']}')")
        r = run([cand("ZZTY.KS", price=105.0)])                             # 전일 +5% · 돌파선 +6.06%
        w = BI._PULLBACK_WATCH.get(("KR", "ZZTY.KS"))
        check(S.query.filter_by(ticker="ZZTY.KS").first() is None and w and "돌파선 대비" in w["why"] and "기대수익" not in w["why"],
              "장중 돌파는 기대수익 35% 소진 룰 대신 돌파선 상한으로 판정 (→ 감시)")
        BI._PULLBACK_WATCH.clear()
        r = run([cand("ZZTL.KS", avgvol=100_000)])                         # 100원 × 10만 주 = 1,000만 원
        check(r["entered"] == [] and "거래대금" in r["rejected"].get("ZZTL.KS", ""), "최근 20일 평균 거래대금 30억 미만 → 제외")
        BE.D["snapshot_earnings"] = lambda ts: {"ZZTE.KS": (TODAY + timedelta(days=2)).isoformat()}
        r = run([cand("ZZTE.KS")])
        check(r["rejected"].get("ZZTE.KS") == "실적 블랙아웃 D-2", "실적 발표 D-2 → 블랙아웃")
        BE.D["snapshot_earnings"] = lambda ts: {}
        BE.D["earnings_peek"] = lambda t: {"available": True, "next_earnings": None, "history": [{"report_date": (TODAY - timedelta(days=1)).isoformat()}]}
        r = run([cand("ZZTE.KS")])
        check(r["rejected"].get("ZZTE.KS") == "실적 블랙아웃 D+1", "직전 발표 D+1 (earnings 캐시) → 블랙아웃")
        BE.D["earnings_peek"] = lambda t: None
        r = run([cand("ZZTM.KS")], macro={"regime": "risk_off", "label": "경계", "score": -6, "line": "매크로 경계"})
        check(r["entered"] == [] and "신규 보류" in r["rejected"].get("*", ""), "Risk-Off 극단(국면 점수 -6 ≤ -5) → 장중 신규 전부 보류")
        AI_OUT["confidence"] = 80
        r = run([cand("ZZTN.KS", score=70)], macro={"regime": "risk_off", "label": "경계", "score": -3, "line": "매크로 경계"})
        check(r["entered"] == ["ZZTN.KS"],
              f"공격형 Risk-Off(-3): 신뢰도 상향 없이 기본 75 → 0.6×80+0.4×70=76 진입 ({r['rejected'].get('ZZTN.KS')})")
        AI_OUT["confidence"] = 90
        cleanup()

        # ── 6) AI 3일 캐시 재사용 · 장중 시장별 15회 캡 ──
        n_ai = len(ai_calls)
        A.db.session.add(AS(ticker="ZZTC.KS", as_of=TODAY - timedelta(days=2), confidence=92, verdict="pass", catalyst=True,
                            fatal_risk=False, structural_risk=False, summary="캐시 평가"))
        A.db.session.add(AS(ticker="ZZTO.KS", as_of=TODAY - timedelta(days=4), confidence=92, verdict="pass", catalyst=True,
                            fatal_risk=False, structural_risk=False, summary="오래된 평가"))
        A.db.session.commit()
        set_cap(15)
        r = run([cand("ZZTC.KS"), cand("ZZTO.KS")])
        check("ZZTC.KS" in r["entered"] and r["ai_reused"] == 1 and len(ai_calls) == n_ai,
              "2일 전 평가 재사용 → 신규 AI 호출 0회로 진입")
        check("ZZTO.KS" not in r["entered"] and "AI 평가 없음" in r["rejected"].get("ZZTO.KS", "") and r["ai_capped"] == 1,
              "4일 전 평가는 재사용 안 함 · 장중 15회 도달 → 신규 호출 차단")
        check(BI.intraday_ai_used("KR", TODAY) == 15 and json.loads(S.query.filter_by(ticker="ZZTC.KS").first().evidence_json)["ai_reused"] is True,
              "캡 도달 후 카운터 그대로 15 · 신호에 AI 재사용 표시")
        set_cap(14)
        r = run([cand("ZZTO.KS")])
        check(r["entered"] == ["ZZTO.KS"] and len(ai_calls) == n_ai + 1 and BI.intraday_ai_used("KR", TODAY) == 15, "14회 → 1회 더 허용 후 15")
        cleanup()
        BE._budget_used = lambda day: 60
        set_cap(0)
        r = run([cand("ZZTQ.KS")])
        check(r["entered"] == [] and r["ai_capped"] == 1, "전체 AI_DAILY_BUDGET(60) 소진이면 장중 캡이 남아도 신규 호출 안 함")
        BE._budget_used = lambda day: 0
        cleanup()

        # ── 7) 하루 신규 · 최대 보유 ──
        set_cap(0)
        r = run([cand(f"ZZT{i}.KS") for i in range(5)])
        check(len(r["entered"]) == 3 and any("하루 신규 3건" in v for v in r["rejected"].values()), "하루 신규 3건(공격형 max_new_per_day) 넘으면 중단")
        cleanup()

        # ── 8) 계좌: 50% 분할 금액 · 섹터 30% · 현금 버퍼 (bot_trader, 매수 함수는 가짜) ──
        BE.D["sync"] = saved_d["sync"]
        bought = []
        realT = {k_: BT.D.get(k_) for k_ in ("paper_buy", "price", "breadth", "macro_cached")}
        real_hv = BT.holding_values
        BT.D.update(paper_buy=lambda u_, t, n, q, px, **kw: (bought.append((t, q)) or (SimpleNamespace(currency="KRW"), None)),
                    price=lambda t: None, breadth=lambda m: {"state": "healthy"}, macro_cached=lambda m: None)
        BT.holding_values = lambda user, prices=None, fx=None: []
        try:
            set_cap(0)
            r = run([cand("ZZTP.KS", price=10_000.0, prev=9_900.0)])
            s_i = S.query.filter_by(ticker="ZZTP.KS").first()
            u_ = BT.bot_users()["aggressive_momentum"]
            mw = json.loads(A.BotStrategy.query.filter_by(key="aggressive_momentum").first().params_json)["risk"]["max_weight"]
            exp_q = int(u_.cash_balance * mw * 0.5 // 10_000)
            pos = P.query.filter_by(signal_id=s_i.id).first()
            check(pos and pos.status == "OPEN" and bought and bought[-1] == ("ZZTP.KS", exp_q),
                  f"50% 분할: 총자산 × 종목 비중 {mw:.0%} × 0.5 ÷ 1만 원 = {exp_q}주 (실제 {bought and bought[-1]})")
            b_sig = S(strategy_key="aggressive_momentum", ticker="ZZTF.KS", name="f", market="KR", signal_date=TODAY, price_at_signal=10_000,
                      entry_price=10_000, target_price=11_000, stop_price=9_600, status="ACTIVE", fill_price=10_000.0, filled_date=TODAY)
            A.db.session.add(b_sig); A.db.session.commit()
            BT.sync()
            check(bought[-1] == ("ZZTF.KS", exp_q * 2) or abs(bought[-1][1] - exp_q * 2) <= 1, f"배치 신호는 그대로 100% 비중 ({bought[-1]})")
            cleanup()
            # 섹터 30%: 반도체 9억 보유 중 반도체 돌파 → 계좌 매수 SKIPPED
            BT.holding_values = lambda user, prices=None, fx=None: [("005930.KS", 900_000_000.0)]
            n_b = len(bought)
            r = run([dict(cand("000660.KS", price=10_000.0, prev=9_900.0), ticker="000660.KS")])
            s_x = S.query.filter_by(ticker="000660.KS", strategy_key="aggressive_momentum").order_by(S.id.desc()).first()
            pos = P.query.filter_by(signal_id=s_x.id).first() if s_x else None
            check(r["entered"] == ["000660.KS"] and pos and pos.status == "SKIPPED" and "섹터 semi" in pos.skip_reason and len(bought) == n_b,
                  f"동일 섹터 30% 초과 → 계좌 매수 SKIPPED '{pos and pos.skip_reason}'")
            if s_x:
                P.query.filter_by(signal_id=s_x.id).delete(); A.db.session.delete(s_x); A.db.session.commit()
            # 현금 버퍼: 위험 국면(약세 동조) 50%
            BT.holding_values = lambda user, prices=None, fx=None: [("NVDA", 600_000_000.0)]
            BT.D["breadth"] = lambda m: {"state": "weak"}
            r = run([cand("ZZTK.KS", price=10_000.0, prev=9_900.0)])
            s_k = S.query.filter_by(ticker="ZZTK.KS").first()
            pos = P.query.filter_by(signal_id=s_k.id).first() if s_k else None
            check(pos and pos.status == "SKIPPED" and "현금 버퍼" in pos.skip_reason, f"위험 국면 현금 버퍼 미달 → SKIPPED '{pos and pos.skip_reason}'")
        finally:
            BT.D.update(realT)
            BT.holding_values = real_hv
            BE.D["sync"] = lambda px: synced.append(dict(px)) or {"bought": 0}
        cleanup()

        # ── 9) 장중 진입일 청산 판정: 진입 전 저가로 손절하지 않음 ──
        si = S(strategy_key="aggressive_momentum", ticker="ZZTI.KS", name="i", market="KR", signal_date=TODAY, price_at_signal=100,
               entry_price=100, target_price=110, stop_price=96, status="ACTIVE", fill_price=100.0, filled_date=TODAY, peak_price=100.0,
               evidence_json=json.dumps({"entry_source": "intraday_breakout"}))
        sb = S(strategy_key="aggressive_momentum", ticker="ZZTJ.KS", name="j", market="KR", signal_date=TODAY - timedelta(days=1),
               price_at_signal=100, entry_price=100, target_price=110, stop_price=96, status="ACTIVE", fill_price=100.0,
               filled_date=TODAY - timedelta(days=1), peak_price=100.0)
        A.db.session.add_all([si, sb]); A.db.session.commit()
        real_today = BE.market_today
        BE.market_today = lambda m: TODAY
        try:
            BE.intraday_check("KR", quotes={"ZZTI.KS": (99.0, 101.0, 95.0, 100.5, TODAY), "ZZTJ.KS": (99.0, 101.0, 95.0, 100.5, TODAY)})
        finally:
            BE.market_today = real_today
        A.db.session.refresh(si); A.db.session.refresh(sb)
        check(si.status == "ACTIVE" and sb.status == "STOP_LOSS",
              f"장중 진입일은 현재가(100.5)로만 판정 → 유지, 전날 체결분은 저가 95로 손절 ({si.status} / {sb.status})")
        cleanup()

        # ── 10) 예외 격리 ──
        realM = BE.D.get("TrendSetup")
        BE.D["TrendSetup"] = SimpleNamespace(query=SimpleNamespace(filter=lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("db boom"))))
        try:
            r = BI.run("KR", now=NOW)
        finally:
            BE.D["TrendSetup"] = realM
        check(isinstance(r, dict) and "error" in r, f"후보 조회 오류 → 예외 없이 요약만 (5분 체크 루프와 격리): {r.get('error', '')[:50]}")
        check(BI.run("KR", now=k(8, 30)) == {"skipped": "시간 밖", "flushed": 0}, "장 시작 전 → 아무것도 안 함 (감시 없음 → 정리 0)")
        s_ = A._bot_summary(A.BotStrategy.query.filter_by(key="aggressive_momentum").first(),
                            json.loads(A.BotStrategy.query.filter_by(key="aggressive_momentum").first().params_json))
        others = [A._bot_summary(st_, json.loads(st_.params_json)) for st_ in A.BotStrategy.query.filter(A.BotStrategy.key != "aggressive_momentum", A.BotStrategy.kind != "scalp").all()]
        check(s_["intraday"] and "50% 분할" in s_["intraday"] and "시장별 일일 AI 최대 15회" in s_["intraday"] and all(o["intraday"] is None for o in others),
              "/api/ai-bots summary: 공격형에만 '장중' 돌파 규칙 (장중 단타는 자체 1분 규칙)")
    finally:
        for k_, v in saved.items():
            setattr(BE, k_, v)
        BE.D.update(saved_d)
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
