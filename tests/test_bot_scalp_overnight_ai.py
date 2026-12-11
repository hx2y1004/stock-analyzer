"""⚡ 초단기 모멘텀 한국 2-Stage AI 오버나잇 가드 (sa-v222) 단위 테스트 — 네트워크 · 실제 AI 호출 없음.

① Stage 1 하드 룰: 15:10 수익률 -1.2% → AI 호출 없이 EOD_LOSS_CUT 청산
② Stage 1 AI: REDUCE_50 · 가드레일(risk ≥ 70 HOLD → REDUCE_50) · 절반 매도 · 본전 스탑 · EXIT_EOD · HOLD 기록 · 장애 fail-safe · 하루 1회
③ Stage 2 WAIT_5M: 09:01 -6% 유예 → 09:05 회복 보유 / 실패 청산 · -13% 서킷브레이커
④ Stage 2 EXIT_NOW: 09:00 즉시 청산 · 오버나잇 없음 → AI 0회
⑤ 미국 종목은 영향 없음

별도 메모리 SQLite DB 만 쓴다 (로컬 DB 를 건드리지 않음).
실행:  python tests/test_bot_scalp_overnight_ai.py
"""
import json
import os
import sys
from datetime import date, datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from flask import Flask

import models as MD
import bots.bot_scalp as SC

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
k = lambda d, h, m: datetime(d.year, d.month, d.day, h, m, tzinfo=KST)
D1, D2, D3 = date(2026, 12, 8), date(2026, 12, 9), date(2026, 12, 10)     # 화 · 수 · 목 (한국 거래일)

AI_CALLS = []
AI_REPLY = {"v": None}


def fake_ai(system, user, max_tokens=500, label=None, temperature=None, tier=None, **kw):
    AI_CALLS.append({"label": label, "temperature": temperature, "tier": tier, "user": json.loads(user)})
    return AI_REPLY["v"]


CTX = {"nq": 0.3}


def fake_eod_ctx(D, sigs, quotes, now):
    return {"positions": [{"ticker": s.ticker, "same_sector_open": 1} for s in sigs],
            "us_leading": {"NQ=F": {"last": 21000, "chg_pct": CTX["nq"]}}, "briefing": None}


def fake_pre_ctx(D, sigs, now):
    return {"positions": [{"ticker": s.ticker} for s in sigs], "us_close": None, "sns_24h": [], "us_indices": {}}


_SAVED = (SC.eod_context, SC.preopen_context, set(SC._FLAGS))
SC.eod_context = fake_eod_ctx
SC.preopen_context = fake_pre_ctx
SC._FLAGS.clear()                       # 같은 프로세스의 다른 테스트가 남긴 '그날 1회' 표시 제거

app = Flask("scalp_overnight_test")
app.config.update(SQLALCHEMY_DATABASE_URI="sqlite:///:memory:", SQLALCHEMY_TRACK_MODIFICATIONS=False)
MD.db.init_app(app)

with app.app_context():
    MD.db.create_all()
    u = MD.User(provider="bot", provider_id=SC.KEY, name=SC.KEY, nickname="초단기", cash_balance=50_000_000,
                initial_capital=100_000_000)
    MD.db.session.add(u)
    MD.db.session.flush()
    MD.db.session.add(MD.BotStrategy(key=SC.KEY, name="초단기 모멘텀", emoji="⚡", kind="scalp", params_json="{}", user_id=u.id))
    MD.db.session.commit()
    D = {"db": MD.db, "AiSignal": MD.AiSignal, "BotPosition": MD.BotPosition, "BotStrategy": MD.BotStrategy,
         "AiCache": MD.AiCache, "User": MD.User, "PaperHolding": MD.PaperHolding, "Transaction": MD.Transaction,
         "DisclosureEvent": MD.DisclosureEvent, "ai_json": fake_ai}

    def mk(t, entry, qty=10, day=D1, market="KR", ev=None):
        cur = "KRW" if market == "KR" else "USD"
        e = {"scalp_day": day.isoformat(), "scalp_track": "A1_GAP_ORB", "fee_pct": 0.15, "weight": 0.125}
        e.update(ev or {})
        s = MD.AiSignal(strategy_key=SC.KEY, ticker=t, name=t, market=market, side="BUY", signal_date=day,
                        price_at_signal=entry, entry_price=entry, stop_price=round(entry * 0.97, 4), status="ACTIVE",
                        fill_price=entry, filled_date=day, peak_price=entry, evidence_json=json.dumps(e))
        MD.db.session.add(s)
        MD.db.session.flush()
        MD.db.session.add(MD.BotPosition(signal_id=s.id, strategy_key=SC.KEY, user_id=u.id, ticker=t, quantity=qty,
                                         entry_price=entry, entry_fx=1.0, currency=cur, status="OPEN"))
        MD.db.session.add(MD.PaperHolding(user_id=u.id, ticker=t, name=t, quantity=qty, purchase_price=entry, currency=cur))
        MD.db.session.commit()
        return s

    ev = lambda s: json.loads(MD.AiSignal.query.get(s.id).evidence_json or "{}")
    get = lambda s: MD.AiSignal.query.get(s.id)
    q = lambda **px: {t.replace("_", "."): {"price": v} for t, v in px.items()}

    # ── ① Stage 1 하드 룰 ────────────────────────────────────────────────────
    cut = mk("CUT.KS", 100_000)
    r = SC.run_eod_review(D, "KR", k(D1, 15, 10), q(CUT_KS=98_800))
    c = get(cut)
    check(r["cut"] == ["CUT.KS"] and not AI_CALLS, f"15:10 수익률 -1.2% → AI 호출 0회 {r}")
    check(c.status == "AI_RISK_EXIT" and ev(c)["exit_reason"] == "EOD_LOSS_CUT" and c.exit_price == 98_800
          and "손실 컷" in (c.status_reason or ""), f"즉시 종가 청산 AI_RISK_EXIT · EOD_LOSS_CUT ({c.status_reason})")
    check(SC.run_eod_review(D, "KR", k(D1, 15, 12), q())["skipped"] == "done", "같은 거래일 두 번째 → 건너뜀 (ai_cache 표시)")
    check(MD.AiCache.query.filter_by(cache_key="scalp_eod_ai:KR:2026-12-08").first() is not None, "ai_cache scalp_eod_ai:KR:{날짜} 저장")
    check(SC.run_eod_review(D, "KR", k(D2, 15, 9), q())["skipped"] == "window"
          and SC.run_eod_review(D, "KR", k(D2, 15, 26), q())["skipped"] == "window", "창 밖(15:09 · 15:26)은 실행 안 함")

    # ── ② Stage 1 AI 배치 ────────────────────────────────────────────────────
    A = mk("AAA.KS", 10_000, qty=10)          # +3% · AI HOLD risk 75 → 가드레일 REDUCE_50
    B = mk("BBB.KS", 10_000, qty=7)           # +2.5% · AI REDUCE_50 → 7 → 3주 매도 · 4주 남음
    C = mk("CCC.KS", 10_000, qty=10)          # +0.5% · AI EXIT_EOD
    H = mk("HHH.KS", 10_000, qty=10)          # +3% · AI HOLD risk 20 → 보유
    cash0 = MD.User.query.get(u.id).cash_balance
    AI_REPLY["v"] = {"decisions": [
        {"ticker": "AAA.KS", "action": "HOLD", "risk_score": 75, "bear_case": "선물 약세", "bull_case": "수급 양호", "reason_short": "위험 높음"},
        {"ticker": "BBB.KS", "action": "REDUCE_50", "risk_score": 40, "bear_case": "윗꼬리", "reason_short": "절반 축소"},
        {"ticker": "CCC.KS", "action": "EXIT_EOD", "risk_score": 60, "bear_case": "쿠션 얇음", "reason_short": "오늘 밤 CPI"},
        {"ticker": "HHH.KS", "action": "HOLD", "risk_score": 20, "bear_case": "특이 없음", "reason_short": "추세 강함"}]}
    r = SC.run_eod_review(D, "KR", k(D2, 15, 11), q(AAA_KS=10_300, BBB_KS=10_250, CCC_KS=10_050, HHH_KS=10_300))
    check(len(AI_CALLS) == 1 and AI_CALLS[0]["temperature"] == 0.0 and AI_CALLS[0]["tier"] == "fast"
          and {p["ticker"] for p in AI_CALLS[0]["user"]["positions"]} == {"AAA.KS", "BBB.KS", "CCC.KS", "HHH.KS"},
          "AI 배치 1회 (fast · temperature 0.0 · 4종목)")
    ea, eb = ev(A), ev(B)
    pa = MD.BotPosition.query.filter_by(signal_id=A.id).first()
    check(r["reduce"] == ["AAA.KS", "BBB.KS"] and ea["eod_ai"]["action"] == "REDUCE_50" and ea["eod_ai"]["forced"] is True
          and ea["eod_ai"]["ai_action"] == "HOLD" and ea["eod_ai"]["risk_score"] == 75, "가드레일: risk 75 HOLD → REDUCE_50 강제 하향")
    check(pa.quantity == 5 and pa.status == "OPEN" and MD.PaperHolding.query.filter_by(ticker="AAA.KS").first().quantity == 5
          and ea["eod_reduced"] is True and ea["rebalance"]["sold_qty"] == 5, "AAA 10주 → 5주 매도 · 포지션 OPEN 유지")
    check(ea["be_floor"] == 10_000 and get(A).stop_price >= 10_000 and ea["protect_stop"] >= 10_000, "잔여 물량 손절선 → 본전(진입가) 이상")
    check(MD.BotPosition.query.filter_by(signal_id=B.id).first().quantity == 4 and eb["rebalance"]["sold_qty"] == 3,
          "AI REDUCE_50: 7주 → 3주 매도 · 4주 보유")
    exp_cash = cash0 + round(10_300 * 5 * (1 - 0.0015)) + round(10_250 * 3 * (1 - 0.0015))
    check(abs(MD.User.query.get(u.id).cash_balance - exp_cash) <= 2, "매도 대금(수수료 차감) 현금 반영")
    tx = MD.Transaction.query.filter(MD.Transaction.ticker == "AAA.KS", MD.Transaction.type == "sell").first()
    check(tx is not None and tx.quantity == 5 and "오버나잇" in (tx.note or ""), "부분 매도 거래 기록")
    cc = get(C)
    check(cc.status == "AI_RISK_EXIT" and ev(C)["exit_reason"] == "AI_EOD_EXIT" and "오늘 밤 CPI" in (cc.status_reason or ""),
          f"AI EXIT_EOD → AI_RISK_EXIT · AI_EOD_EXIT ({cc.status_reason})")
    eh = ev(H)
    check(get(H).status == "ACTIVE" and eh["eod_ai"]["action"] == "HOLD" and eh["eod_ai"]["date"] == "2026-12-09"
          and eh["eod_ai"]["bear_case"] == "특이 없음" and eh["eod_ai"]["reason_short"] == "추세 강함", "HOLD: 보유 + eod_ai 판정 기록")
    check(SC.eod_guardrail("HOLD", 30, -1.3, 2) == ("REDUCE_50", True) and SC.eod_guardrail("HOLD", 30, -1.3, 1) == ("HOLD", False)
          and SC.eod_guardrail("HOLD", 69, -1.1, 3) == ("HOLD", False) and SC.eod_guardrail("EXIT_EOD", 90, 0, 1) == ("EXIT_EOD", False),
          "가드레일: NQ ≤ -1.2% + 같은 섹터 2종목↑ 하향 · 경계값")
    # 본전 스탑: 다음 날 진입가 아래로 내려오면 BREAKEVEN_STOP (고정 손절 -3% 전에)
    SC.manage_exits(D, "KR", q(AAA_KS=9_990), k(D3, 10, 30))
    MD.db.session.commit()
    check(get(A).status == "STOP_LOSS" and ev(A)["exit_reason"] == "BREAKEVEN_STOP", "축소 뒤 잔여 물량 본전 스탑 청산")

    # AI 장애 fail-safe: +1.0% 청산 · +2.0% 보유
    AI_CALLS.clear()
    AI_REPLY["v"] = None
    F1, F2 = mk("FS1.KS", 10_000, day=D2), mk("FS2.KS", 10_000, day=D2)
    r = SC.run_eod_review(D, "KR", k(D3, 15, 15), q(FS1_KS=10_100, FS2_KS=10_200))
    check(len(AI_CALLS) == 1 and get(F1).status == "AI_RISK_EXIT" and ev(F1)["eod_ai"]["failsafe"] is True
          and get(F2).status == "ACTIVE" and ev(F2)["eod_ai"]["action"] == "HOLD", "AI 장애: +1.5% 미만 청산 · 이상 보유")
    for s in (F2, H, B):                                       # 이후 시나리오와 섞이지 않게 정리
        x = get(s)
        x.status = "TIME_STOP"
        MD.BotPosition.query.filter_by(signal_id=s.id).first().status = "CLOSED"
    MD.db.session.commit()

    # ── ③ · ④ Stage 2 장전 갭 정책 ───────────────────────────────────────────
    AI_CALLS.clear()
    D4 = date(2026, 12, 11)                                     # 금
    r = SC.run_preopen_triage("KR", D, k(D4, 8, 50))
    check(r["targets"] == 0 and not AI_CALLS, "오버나잇 종목 없음 → AI 호출 0회")
    D5 = date(2026, 12, 14)                                     # 월 (전 거래일 금)
    W = mk("WAIT.KS", 10_000, day=D4)
    W2 = mk("WAIT2.KS", 10_000, day=D4)
    W3 = mk("WAIT3.KS", 10_000, day=D4)
    X = mk("EXIT.KS", 10_000, day=D4)
    T = mk("TODAY.KS", 10_000, day=D5)                          # 오늘 진입 → 대상 아님
    AI_REPLY["v"] = {"policies": [
        {"ticker": "WAIT.KS", "gap_policy": "WAIT_5M", "cause_type": "MACRO_SYMPATHY", "reason_short": "나스닥 동반 약세"},
        {"ticker": "WAIT2.KS", "gap_policy": "WAIT_5M", "cause_type": "MACRO_SYMPATHY", "reason_short": "반도체 동반 약세"},
        {"ticker": "WAIT3.KS", "gap_policy": "WAIT_5M", "cause_type": "NONE", "reason_short": "특이 없음"},
        {"ticker": "EXIT.KS", "gap_policy": "EXIT_NOW", "cause_type": "IDIOSYNCRATIC", "reason_short": "유상증자 공시"}]}
    check(SC.run_preopen_triage("KR", D, k(D5, 8, 44))["skipped"] == "window", "08:44 는 창 밖")
    r = SC.run_preopen_triage("KR", D, k(D5, 8, 50))
    check(len(AI_CALLS) == 1 and r["targets"] == 4 and {p["ticker"] for p in AI_CALLS[0]["user"]["positions"]} == {"WAIT.KS", "WAIT2.KS", "WAIT3.KS", "EXIT.KS"},
          f"08:50 장전 AI 1회 · 전일 오버나잇 4종목만 {r}")
    check(ev(W)["preopen_ai"] == {"date": "2026-12-14", "gap_policy": "WAIT_5M", "cause_type": "MACRO_SYMPATHY",
                                  "reason_short": "나스닥 동반 약세"} and "preopen_ai" not in ev(T), "evidence preopen_ai 저장")
    check(SC.run_preopen_triage("KR", D, k(D5, 8, 55))["skipped"] == "done" and len(AI_CALLS) == 1, "장전 판정 하루 1회")
    # 09:00 EXIT_NOW 즉시 · 09:01 WAIT_5M 유예 · -13% 서킷브레이커
    SC.manage_exits(D, "KR", q(EXIT_KS=9_400), k(D5, 9, 0))
    MD.db.session.commit()
    check(get(X).status == "STOP_LOSS" and ev(X)["exit_reason"] == "STOP_LOSS", "EXIT_NOW: 09:00 갭하락 즉시 손절")
    SC.manage_exits(D, "KR", q(WAIT_KS=9_400, WAIT2_KS=9_400, WAIT3_KS=8_700), k(D5, 9, 1))
    MD.db.session.commit()
    check(get(W).status == "ACTIVE" and ev(W)["open_5m_low"] == 9_400 and ev(W)["gap_wait"] is True, "WAIT_5M: 09:01 -6% → 청산 유예 · 5분 저점 기록")
    check(get(W3).status == "STOP_LOSS" and ev(W3)["exit_reason"] == "CIRCUIT_BREAKER", "-13% → 서킷브레이커 즉시 청산")
    SC.manage_exits(D, "KR", q(WAIT_KS=9_300, WAIT2_KS=9_350), k(D5, 9, 3))
    MD.db.session.commit()
    check(get(W).status == "ACTIVE" and ev(W)["open_5m_low"] == 9_300, "09:03 더 빠져도 유예 · 저점 갱신")
    SC.manage_exits(D, "KR", q(WAIT_KS=9_800, WAIT2_KS=9_500), k(D5, 9, 5))
    MD.db.session.commit()
    check(get(W).status == "ACTIVE", "09:05 손절선(9,700) 위로 회복 → 보유 유지")
    w2 = get(W2)
    check(w2.status == "STOP_LOSS" and ev(W2)["exit_reason"] == "WAIT_5M_FAILED" and "반도체 동반 약세" in (w2.status_reason or ""),
          f"09:05 회복 실패 → WAIT_5M_FAILED 청산 ({w2.status_reason})")
    SC.manage_exits(D, "KR", q(WAIT_KS=9_250), k(D5, 10, 0))
    MD.db.session.commit()
    check(get(W).status == "STOP_LOSS" and ev(W)["exit_reason"] == "WAIT_5M_FAILED", "회복 뒤 5분 저점(9,300) 하향 이탈 → 청산")
    check(SC.open_gap_guard({}, 100, 94, "STOP_LOSS", "STOP_LOSS", D5, 1) == ("STOP_LOSS", "STOP_LOSS", None)
          and SC.open_gap_guard({"preopen_ai": {"date": "2026-12-11", "gap_policy": "WAIT_5M"}}, 100, 94, "STOP_LOSS", "STOP_LOSS", D5, 1)[0] == "STOP_LOSS",
          "정책 없음 · 어제 날짜 정책은 기존대로 즉시 손절")

    # ── ⑤ 미국 영향 없음 ────────────────────────────────────────────────────
    AI_CALLS.clear()
    US = mk("ZZUS", 100.0, market="US", day=D4, ev={"preopen_ai": {"date": "2026-12-14", "gap_policy": "WAIT_5M"}})
    check(SC.run_eod_review(D, "US", k(D5, 15, 10), q(ZZUS=99.0))["skipped"] == "not_kr"
          and SC.run_preopen_triage("US", D, k(D5, 8, 50))["skipped"] == "not_kr"
          and SC.overnight_hooks(D, "US", k(D5, 15, 10), "regular", quotes={}) == 0 and not AI_CALLS, "미국: 심사 · 장전 정책 · 훅 모두 건너뜀 (AI 0회)")
    et = datetime(2026, 12, 14, 9, 31, tzinfo=ET)
    SC.manage_exits(D, "US", q(ZZUS=94.0), et)
    MD.db.session.commit()
    check(get(US).status == "STOP_LOSS" and ev(US)["exit_reason"] == "STOP_LOSS" and "open_5m_low" not in ev(US),
          "미국 개장 갭하락: WAIT_5M 기록이 있어도 기존대로 즉시 손절")


SC.eod_context, SC.preopen_context = _SAVED[0], _SAVED[1]
SC._FLAGS.clear()
SC._FLAGS.update(_SAVED[2])


def test_all_checks_passed():
    assert failed == 0, f"{failed} check(s) failed"


if __name__ == "__main__":
    print(f"\n{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
