"""⚡ 초단기 모멘텀 봇 (intraday_scalp, v2 A5+A1) 단위 테스트 — 네트워크 없음.

① 후보 선정(유동성 · 섹터 3종목 · 악재 · 실적 · 쿨다운) · 분봉 지표(15분 ORB · 시가 · 당일 고점)
② A1(오전 갭 +3% · 15분 ORB 돌파) · A5(오후 20일선 위 · 당일 고점 재돌파) 진입 판정과 경계
③ 초기 손절 · 트레일링 · 최대 5거래일(MAX_HOLD_5D) · 시간 손절 / 마감 청산 없음 · 시장별 4×12.5% 슬롯 · 미체결 신호 취소 · slot125 1회 정리 · 누적 MDD -15% · 1억 리셋 멱등
④ run_tick 통합(가짜 시세 · 오버나잇 · 5번째 종목 차단) · API 스키마

로컬 DB 에 'ZZS' 시험 신호를 만들었다가 끝나면 지운다. 계좌 동기화(bot_trader.sync)는 가짜로 바꾼다.
실행:  python tests/test_bot_scalp.py
"""
import json
import os
import sys
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for k in ("BOT_SCHEDULER", "SECTORMAP_SCHEDULER", "SCREENER_SCHEDULER", "TRENDS_SCHEDULER"):
    os.environ.setdefault(k, "0")
os.environ.setdefault("DISCLOSURES_ENABLED", "0")
os.environ.setdefault("FLASK_SECRET_KEY", "test-only-key")

import numpy as np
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


KST, ET = ZoneInfo("Asia/Seoul"), ZoneInfo("America/New_York")
import bots.intraday_bars as IB
import bots.bot_scalp as SC

k = lambda h, m, d=date(2026, 12, 2): datetime(d.year, d.month, d.day, h, m, tzinfo=KST)
u = lambda h, m, d=date(2026, 12, 2): datetime(d.year, d.month, d.day, h, m, tzinfo=ET)

# ── 0) 세션 판정 ──────────────────────────────────────────────────────────────
check([IB.session_of("KR", k(*t)) for t in ((7, 59), (8, 0), (8, 50), (9, 0), (15, 19), (15, 20), (15, 40), (19, 49), (19, 50))]
      == ["closed", "premarket", "closed", "regular", "regular", "closed", "afterhours", "afterhours", "closed"],
      "한국 세션: 프리 08:00~08:50 · 정규 09:00~15:20 · 애프터 15:40~19:50")
check(IB.session_of("KR", k(10, 0, date(2026, 12, 5))) == "closed", "한국 주말 → 휴장")
check([IB.session_of("US", u(*t)) for t in ((3, 0), (5, 0), (10, 0), (17, 0), (19, 45), (20, 30), (22, 0))]
      == ["overnight", "premarket", "regular", "afterhours", "closed", "closed", "overnight"],
      "미국 세션: 야간 · 프리 · 정규 · 애프터(19:45 마감 청산 뒤 신규 없음) · 점검 제외")
check(IB.eod_hm("US", date(2026, 11, 27)) == (16, 45) and IB.eod_hm("US", date(2026, 12, 2)) == (19, 45),
      "미국 마감 청산: 평일 19:45 ET · 조기폐장일 16:45 ET")
check(IB.scalp_day("US", u(22, 0)) == date(2026, 12, 3) and IB.scalp_day("US", u(19, 0)) == date(2026, 12, 2),
      "미국 하루 기준: 21:00 ET 부터 다음 거래일 소속")
check(IB.past_eod("KR", date(2026, 12, 2), k(19, 50)) and not IB.past_eod("KR", date(2026, 12, 2), k(19, 49))
      and IB.past_eod("KR", date(2026, 12, 2), k(9, 0, date(2026, 12, 3))), "한국 마감 청산 19:50 KST · 다음 날이면 즉시")

# ── 1) 후보 선정 ──────────────────────────────────────────────────────────────
def row(t, chg, to=8e9, sec="semi", vr=2.0, **kw):
    return {"ticker": t, "name": t, "sector": sec, "change_pct": chg, "turnover20": to, "vol_ratio": vr, **kw}


rows = [row(f"S{i}", 4.0, sec="semi") for i in range(5)] + [row("B1", 3.5, sec="bio"), row("THIN", 5.0, to=1e9),
        row("BIG", 3.0, to=50e9, sec="auto"), row("NEG", 4.0, sec="fin", negative=True),
        row("EARN", 4.0, sec="fin2", earnings_block=True), row("COOL", 4.0, sec="fin3", cooldown=True),
        row("REV1", -3.5, sec="r1"), row("FLAT", 0.5, sec="x")]
picked = IB.rank_candidates(rows, "KR", "regular")
tk = [x["ticker"] for x in picked]
check(sum(1 for t in tk if t.startswith("S")) == 3, f"섹터당 3종목 상한 (반도체 5 → 3) {tk}")
check("THIN" not in tk and "BIG" in tk and "B1" in tk, "거래대금 50억 미만 제외")
check(not {"NEG", "EARN", "COOL", "FLAT"} & set(tk) and "REV1" in tk, "악재 공시 · 실적 D-1~D+1 · 60분 쿨다운 · 범위 밖 제외, 되돌림 후보 포함")
ext = IB.rank_candidates(rows, "KR", "premarket")
check([x["ticker"] for x in ext] == ["BIG"], f"시간외: 300억↑ 대형주만 → {[x['ticker'] for x in ext]}")
check(not [x for x in IB.rank_candidates(rows, "KR", "afterhours") if x["kind"] == "reversion"], "애프터: 되돌림 후보 없음")
many = [row(f"M{i}", 4.0, sec=f"s{i}") for i in range(20)] + [row(f"R{i}", -4.0, sec=f"r{i}") for i in range(6)]
p2 = IB.rank_candidates(many, "KR", "regular")
check(len(p2) == 15 and sum(x["kind"] == "momentum" for x in p2) == 12 and sum(x["kind"] == "reversion" for x in p2) == 3,
      "슬롯: 모멘텀 최대 12 · 되돌림 최대 3 → 15")
check(IB.score_row({"change_pct": 4.0, "vol_ratio": 3.0, "lead_rank": 1, "catalyst": "자사주", "trend_valid": True})[0] == 100,
      "점수 100: 등락 35 + 수급 30 + 주도 20 + 재료 10 + 추세 5")
check(IB.rank_candidates([row("US1", 3.0, to=20e6)], "US", "regular") and not IB.rank_candidates([row("US1", 3.0, to=20e6)], "US", "overnight"),
      "미국: 정규 $10M↑ · 시간외 $100M↑")

# ── 1-2) 분봉 지표 (v2: 15분 ORB · 시가 · 당일 고점 재돌파 기준) ───────────────────────
idx = pd.date_range(k(9, 0), k(10, 4), freq="1min")
n = len(idx)
close = np.r_[np.linspace(100, 102, 20), np.linspace(102, 101, 40), np.linspace(101, 103.5, n - 60)]
df = pd.DataFrame({"Open": close - 0.05, "High": close + 0.1, "Low": close - 0.1, "Close": close,
                   "Volume": np.r_[np.full(60, 1000.0), np.full(n - 60, 5000.0)]}, index=idx)
ind = IB.regular_indicators(df, "KR", k(10, 5))
orb15 = float(df[df.index < k(9, 15)]["High"].max())
check(IB.ORB_MIN == 15 and ind and abs(ind["orb15_high"] - orb15) < 1e-6 and ind["orb_high"] == ind["orb15_high"],
      f"ORB 15분 고가 {ind and ind['orb15_high']} (= orb_high)")
check(ind and abs(ind["open_px"] - (100 - 0.05)) < 1e-6 and abs(ind["hod"] - (103.5 + 0.1)) < 1e-6, "시가(첫 봉) · 당일 고점(HOD)")
check(ind and ind["hod_prev"] < ind["hod"] and ind["hod_age_min"] is not None, f"hod_prev = 최근 5분 봉 제외 고점 {ind and ind['hod_prev']}")
check(IB.regular_indicators(df, "KR", k(9, 10))["orb15_high"] is None, "개장 15분 전에는 ORB 없음")
# 오후 재돌파 지표: 10:00 에 고점 105 → 이후 눌림 → 13:30 현재
idx2 = pd.date_range(k(9, 0), k(13, 29), freq="1min")
c2_ = np.r_[np.linspace(100, 105, 61), np.linspace(105, 102, len(idx2) - 61)]
df2 = pd.DataFrame({"Open": c2_, "High": c2_ + 0.05, "Low": c2_ - 0.05, "Close": c2_, "Volume": 1000.0}, index=idx2)
ind2 = IB.regular_indicators(df2, "KR", k(13, 30))
check(ind2 and abs(ind2["hod_prev"] - 105.05) < 1e-6 and ind2["hod_age_min"] >= 200, f"오래된 당일 고점 · 경과 분 {ind2 and ind2['hod_age_min']}")

# ── 2) A1 · A5 진입 판정 ──────────────────────────────────────────────────────
a1 = {"open_px": 103.5, "orb15_high": 105.0, "orb_high": 105.0, "last": 105.5}
cA = {"prev_close": 100.0, "price": 105.5}
check(SC.pick_track(cA, "regular", a1, None, 45, 300)[0] == "A1_GAP_ORB", "A1: 갭 +3.5% · 15분 ORB 고가 돌파 (오전)")
check(SC.pick_track({**cA, "price": 104.9}, "regular", a1, None, 45, 300) == (None, "15분 ORB 고가 미돌파"), "A1: ORB 미돌파 → 대기")
check(SC.pick_track(cA, "regular", {**a1, "open_px": 102.9}, None, 45, 300)[0] is None, "A1: 갭 +2.9% (3% 미만) → 진입 없음")
check(SC.pick_track(cA, "regular", {**a1, "open_px": 103.0}, None, 45, 300)[0] == "A1_GAP_ORB", "A1 경계: 갭 정확히 +3.0% 통과")
check(SC.pick_track(cA, "regular", a1, None, 14, 300)[0] is None and SC.pick_track(cA, "regular", a1, None, 15, 300)[0] == "A1_GAP_ORB",
      "A1 경계: 개장 14분 대기 · 15분부터")
check(SC.pick_track(cA, "premarket", a1, None, None, None) == (None, "정규장 아님") and SC.pick_track(cA, "afterhours", a1)[0] is None,
      "시간외(프리 · 애프터)는 진입 없음")
a5 = {"open_px": 100.5, "hod_prev": 104.0, "hod": 104.0, "hod_age_min": 90, "last": 104.2}
cB = {"prev_close": 100.0, "price": 104.2, "ma20": 98.0}
check(SC.pick_track(cB, "regular", a5, None, 200, 150)[0] == "A5_HOD_REBREAK", "A5: 오후 · 20일선 위 · 당일 고점 재돌파")
check(SC.pick_track({**cB, "ma20": 105.0}, "regular", a5, None, 200, 150) == (None, "20일선 아래"), "A5: 20일선 아래 → 진입 없음")
check(SC.pick_track({**cB, "ma20": None}, "regular", a5, None, 200, 150)[0] is None, "A5: 20일선 자료 없으면 진입 없음")
check(SC.pick_track({**cB, "price": 103.9}, "regular", a5, None, 200, 150)[0] is None, "A5: 당일 고점 미돌파 → 대기")
check(SC.pick_track(cB, "regular", {**a5, "hod_age_min": 10}, None, 200, 150)[0] is None, "A5: 방금 만든 고점(30분 미만)은 재돌파 아님")
check(SC.pick_track(cB, "regular", a5, None, 179, 150)[0] is None and SC.pick_track(cB, "regular", a5, None, 180, 150)[0] == "A5_HOD_REBREAK",
      "오전/오후 경계 180분: 179분은 A1 구간(갭 부족 → 없음) · 180분부터 A5")
check(SC.nearest_track({"mins_open": 60}, "regular") == "A1_GAP_ORB" and SC.nearest_track({"mins_open": 200}, "regular") == "A5_HOD_REBREAK"
      and SC.nearest_track({}, "premarket") is None, "감시 레이더 트랙: 오전 A1 · 오후 A5")
check(SC.proximity({"ind": a1, "mins_open": 45, "prev_close": 100.0}, "regular", 104.79) == "ORB 고가 -0.2% · 갭 +3.5%", "레이더: ORB 고가 · 갭")
check(SC.proximity({"ind": a5, "mins_open": 200}, "regular", 103.6) == "HOD -0.4%" and SC.proximity({"mins_open": 10}, "regular", 1) == "ORB 형성 중(개장 15분)",
      "레이더: HOD 대비 · ORB 형성 중")
check(SC.TRACK_LABEL == {"A1_GAP_ORB": "A1 15m ORB", "A5_HOD_REBREAK": "A5 HOD 재돌파"} and len(SC.TRACKS) == 2, "트랙 2종 · 라벨")

# ── 3) 청산 · 슬롯 · 킬 스위치 ─────────────────────────────────────────────────
def pos():
    return {"entry": 100.0, "peak": 100.0}


check(SC.exit_decision(pos(), 97.0) == ("STOP_LOSS", "STOP_LOSS") and SC.exit_decision(pos(), 97.1)[0] is None, "초기 손절 -3%")
p_ = pos()
check(SC.exit_decision(p_, 103.0)[0] is None and p_["trailing_active"] and abs(p_["stop"] - 103.0 * 0.97) < 1e-6, "+3% → 트레일링 켜짐 (고점 -3%)")
SC.exit_decision(p_, 110.0)
check(SC.exit_decision(p_, 106.8) == ("TRAILING_STOP", "TRAILING") and abs(p_["stop"] - 106.7) < 1e-6 is False or
      SC.exit_decision({"entry": 100.0, "peak": 110.0, "trailing_active": True}, 106.6) == ("TRAILING_STOP", "TRAILING"),
      "고점 110 × 0.97 = 106.7 아래 → 트레일링 청산")
check(SC.exit_decision({"entry": 100.0, "peak": 110.0, "trailing_active": True}, 106.8)[0] is None, "트레일링선 위면 보유")
T = 1_000_000.0
check(SC.exit_decision(pos(), 100.3, T + 45 * 60)[0] is None and SC.exit_decision(pos(), 100.3, T + 60 * 60)[0] is None
      and SC.exit_decision(pos(), 100.3, T + 6 * 3600)[0] is None, "45분 · 60분 · 6시간 보합 → 시간 손절 없음")
check(SC.exit_decision(pos(), 101.0, T, eod=True)[0] is None, "장 마감(eod) → 강제 청산 없음 (오버나잇 유지)")
check(SC.exit_decision(pos(), 101.0, held_days=4, mins_to_close=5)[0] is None, "4거래일째 마감 직전 → 유지")
check(SC.exit_decision(pos(), 101.0, held_days=5, mins_to_close=60)[0] is None
      and SC.exit_decision(pos(), 101.0, held_days=5, mins_to_close=10) == ("TIME_STOP", "MAX_HOLD_5D")
      and SC.exit_decision(pos(), 101.0, held_days=6, mins_to_close=300) == ("TIME_STOP", "MAX_HOLD_5D"),
      "5거래일째 마감 10분 전 → MAX_HOLD_5D (놓쳤으면 6일째 즉시)")
check(SC.exit_decision(pos(), 96.0, held_days=5, mins_to_close=5)[1] == "STOP_LOSS", "손절이 만료보다 먼저")
check(SC.trading_days_held("KR", date(2026, 12, 4), date(2026, 12, 4)) == 1
      and SC.trading_days_held("KR", date(2026, 12, 4), date(2026, 12, 10)) == 5, "보유 거래일: 금 진입 → 다음 주 목 = 5일 (주말 제외)")
check(SC.entry_gate(3)[0] and SC.entry_gate(4) == (False, "슬롯 4종목 가득") and not SC.entry_gate(0, True)[0]
      and "MDD" in SC.entry_gate(0, True)[1], "게이트: 4종목 슬롯 · 누적 MDD 킬 스위치만")
check(SC.MAX_POSITIONS == 4 and SC.BASE_WEIGHT == 0.125 and SC.size_mult(None) == 1.0, "시장별 4종목 × 12.5% 슬롯 · 배수 1.0 고정")
check(not hasattr(SC, "MAX_TRADES") and not hasattr(SC, "TIME_LIMIT") and SC.KILL_PCT == -15.0, "일일 횟수 · 시간 손절 · -2.5% 상수 제거")
import bots.bot_risk as BR
check("intraday_scalp" in BR.KILL_KEYS and BR.kill_triggered("intraday_scalp", -15.0, -15.0)
      and not BR.kill_triggered("intraday_scalp", -14.9, -15.0), "킬 스위치: 초단기 모멘텀도 공용 누적 MDD -15%")
check(SC.fee_side_pct("KR") == 0.15 and SC.fee_side_pct("US") == 0.1, "비용: 국내 왕복 0.30% · 미국 0.20% (각 절반)")

# ── 3-2) 1억 리셋 멱등 (별도 메모리 DB — 로컬 DB 를 건드리지 않음) ──────────────────────
import json as _j
from flask import Flask
import models as MD

app2 = Flask("reset_test")
app2.config.update(SQLALCHEMY_DATABASE_URI="sqlite:///:memory:", SQLALCHEMY_TRACK_MODIFICATIONS=False)
MD.db.init_app(app2)
with app2.app_context():
    MD.db.create_all()
    users = {}
    for key in ("intraday_scalp", "trend_long"):
        u_ = MD.User(provider="bot", provider_id=key, name=key, nickname=f"{key} 봇", cash_balance=70_000_000, initial_capital=100_000_000)
        MD.db.session.add(u_)
        MD.db.session.flush()
        users[key] = u_
        MD.db.session.add(MD.BotStrategy(key=key, name="장중 단타" if key == "intraday_scalp" else "중장기 추세", emoji="⚡",
                                         kind="scalp", params_json="{}", user_id=u_.id))
        s_ = MD.AiSignal(strategy_key=key, ticker=f"T{key[:3]}", market="KR", signal_date=date(2026, 12, 1), price_at_signal=100,
                         status="ACTIVE", fill_price=100)
        MD.db.session.add(s_)
        MD.db.session.flush()
        MD.db.session.add(MD.BotPosition(signal_id=s_.id, strategy_key=key, user_id=u_.id, ticker=s_.ticker, quantity=10, status="OPEN"))
        MD.db.session.add(MD.PaperHolding(user_id=u_.id, ticker=s_.ticker, name="x", quantity=10, purchase_price=100, currency="KRW"))
        MD.db.session.add(MD.Transaction(user_id=u_.id, ticker=s_.ticker, name="x", type="buy", quantity=10, price=100, currency="KRW", amount_krw=1000))
        MD.db.session.add(MD.AssetSnapshot(user_id=u_.id, date=date(2026, 12, 1), total_assets_krw=80e6, cash_krw=70e6, positions_value_krw=10e6))
        MD.db.session.add(MD.Notification(user_id=u_.id, signal_id=s_.id, kind="entry", title="t", body="b"))
    MD.db.session.add(MD.AiCache(cache_key="bot_killswitch:intraday_scalp", cache_type="bot_killswitch", payload_json="{}"))
    MD.db.session.commit()
    deps = {"db": MD.db, "User": MD.User, "BotStrategy": MD.BotStrategy, "AiSignal": MD.AiSignal, "BotPosition": MD.BotPosition,
            "PaperHolding": MD.PaperHolding, "Transaction": MD.Transaction, "AssetSnapshot": MD.AssetSnapshot,
            "AiCache": MD.AiCache, "Notification": MD.Notification}
    newp = {"risk": {"max_weight": 0.25, "max_positions": 4}}
    r1 = SC.reset_v2(deps, params=newp)
    us, ut = users["intraday_scalp"], users["trend_long"]
    q_ = lambda M, uid: M.query.filter_by(user_id=uid).count()
    check(r1 == "done" and us.cash_balance == 100_000_000 and us.initial_capital == 100_000_000, "리셋: 초단기 모멘텀 현금 1억")
    check(MD.AiSignal.query.filter_by(strategy_key="intraday_scalp").count() == 0 and MD.BotPosition.query.filter_by(strategy_key="intraday_scalp").count() == 0
          and q_(MD.PaperHolding, us.id) == 0 and q_(MD.Transaction, us.id) == 0 and q_(MD.AssetSnapshot, us.id) == 0,
          "리셋: 신호 · 포지션 · 보유 · 거래 내역 · 자산 스냅샷 정리")
    check(MD.AiCache.query.filter_by(cache_key="bot_killswitch:intraday_scalp").count() == 0, "리셋: 킬 스위치 잠금 해제")
    st_ = MD.BotStrategy.query.filter_by(key="intraday_scalp").first()
    check(st_.name == "초단기 모멘텀" and _j.loads(st_.params_json) == newp and us.nickname == "초단기 모멘텀 봇", "리셋: 이름 · params 교체")
    check(MD.AiSignal.query.filter_by(strategy_key="trend_long").count() == 1 and MD.BotPosition.query.filter_by(strategy_key="trend_long").count() == 1
          and q_(MD.Transaction, ut.id) == 1 and q_(MD.AssetSnapshot, ut.id) == 1 and ut.cash_balance == 70_000_000,
          "리셋: 다른 봇(중장기 추세) 데이터는 그대로")
    check(MD.Notification.query.count() == 2 and MD.Notification.query.filter_by(user_id=us.id).first().signal_id is None,
          "리셋: 사용자 알림은 남기고 신호 연결만 끊음")
    # 2번째 호출: 새 v2 거래가 생겨도 지우지 않는다
    MD.db.session.add(MD.AiSignal(strategy_key="intraday_scalp", ticker="NEW", market="KR", signal_date=date(2026, 12, 8),
                                  price_at_signal=100, status="ACTIVE", fill_price=100))
    us.cash_balance = 75_000_000
    MD.db.session.commit()
    r2 = SC.reset_v2(deps, params=newp)
    check(r2 == "skipped" and MD.AiSignal.query.filter_by(strategy_key="intraday_scalp").count() == 1 and us.cash_balance == 75_000_000
          and MD.AiCache.query.filter_by(cache_key=SC.RESET_FLAG).count() == 1, "리셋 멱등: 2번째 호출은 아무것도 안 함")
    st_.name = "장중 단타"
    MD.db.session.commit()
    check(SC.sync_name(deps) and st_.name == "초단기 모멘텀" and not SC.sync_name(deps), "시작 시 표시명 동기화 (이미 같으면 그대로)")

    # ── 3-3) sa-v195 slot125 1회 정리: max_weight 0.125 · 계좌 미체결 ACTIVE 만 취소 ──
    st_.params_json = _j.dumps({"risk": {"max_weight": 0.25, "max_positions": 4, "max_sector_weight": 0.5}, "fee_pct": 0.15})
    def _sig(key, t, mk="KR"):
        x = MD.AiSignal(strategy_key=key, ticker=t, market=mk, signal_date=date(2026, 12, 8), price_at_signal=100,
                        status="ACTIVE", fill_price=100, evidence_json=_j.dumps({"scalp_track": "A1_GAP_ORB"}))
        MD.db.session.add(x)
        MD.db.session.flush()
        return x
    held_ = _sig("intraday_scalp", "HELD.KS")           # 실제 보유 (OPEN 포지션)
    MD.db.session.add(MD.BotPosition(signal_id=held_.id, strategy_key="intraday_scalp", user_id=us.id, ticker="HELD.KS",
                                     quantity=10, status="OPEN", currency="KRW"))
    skip_ = _sig("intraday_scalp", "SKIP.KS")           # 현금 부족으로 SKIPPED 포지션
    MD.db.session.add(MD.BotPosition(signal_id=skip_.id, strategy_key="intraday_scalp", user_id=us.id, ticker="SKIP.KS",
                                     quantity=0, status="SKIPPED", skip_reason="현금 부족"))
    none_ = _sig("intraday_scalp", "NONE.KS")           # 포지션 행 없음
    other_ = _sig("trend_long", "OTHER.KS")             # 다른 봇 · 포지션 없음 → 손대지 않음
    MD.db.session.query(MD.AiSignal).filter_by(ticker="NEW").update({"status": "STOP_LOSS"})   # 위 리셋 검사의 잔여 신호
    MD.db.session.commit()
    cash0 = us.cash_balance
    f1 = SC.fix_slot_125(deps)
    p_ = _j.loads(st_.params_json)
    check(f1["status"] == "done" and sorted(f1["cancelled"]) == ["NONE.KS", "SKIP.KS"], f"slot125: 미체결 ACTIVE 만 취소 {f1}")
    check(p_["risk"]["max_weight"] == 0.125 and p_["risk"]["max_positions"] == 4 and p_["risk"]["max_sector_weight"] == 0.5
          and p_["fee_pct"] == 0.15, f"slot125: params max_weight 0.125 (다른 값 유지) {p_}")
    check(held_.status == "ACTIVE" and MD.BotPosition.query.filter_by(signal_id=held_.id).first().status == "OPEN"
          and other_.status == "ACTIVE" and us.cash_balance == cash0, "slot125: 보유 종목 · 다른 봇 · 계좌 현금 무변경")
    check(skip_.status == "CANCELLED" and _j.loads(skip_.evidence_json)["cancel_reason"] == "unfilled"
          and _j.loads(skip_.evidence_json)["scalp_track"] == "A1_GAP_ORB" and none_.status == "CANCELLED",
          "slot125: CANCELLED · evidence cancel_reason unfilled (기존 evidence 유지)")
    late_ = _sig("intraday_scalp", "LATE.KS")
    MD.db.session.commit()
    f2 = SC.fix_slot_125(deps)
    check(f2["status"] == "skipped" and late_.status == "ACTIVE" and MD.AiCache.query.filter_by(cache_key=SC.SLOT125_FLAG).count() == 1,
          "slot125 멱등: 2번째 호출은 아무것도 안 함")
    dd_ = {"AiSignal": MD.AiSignal, "BotPosition": MD.BotPosition, "db": MD.db}
    check([x.ticker for x in SC._open_signals(dd_, "KR")] == ["HELD.KS", "LATE.KS"]
          and len(SC._open_signals({"AiSignal": MD.AiSignal}, "KR")) == 2,
          "_open_signals: SKIPPED 포지션 신호 제외 · 포지션 전(행 없음)은 셈 · BotPosition 없으면 ACTIVE 전부")
    MD.db.session.add(MD.BotPosition(signal_id=late_.id, strategy_key="intraday_scalp", user_id=us.id, ticker="LATE.KS",
                                     quantity=0, status="SKIPPED"))
    MD.db.session.commit()
    check([x.ticker for x in SC._open_signals(dd_, "KR")] == ["HELD.KS"], "_open_signals: SKIPPED 된 신호는 슬롯에서 빠짐")
    MD.db.session.remove()

# ── 3-4) sa-v196 구 25% 포지션 절반 리밸런싱 (별도 메모리 DB) ─────────────────────────────
app3 = Flask("rebal_test")
app3.config.update(SQLALCHEMY_DATABASE_URI="sqlite:///:memory:", SQLALCHEMY_TRACK_MODIFICATIONS=False)
MD.db.init_app(app3)
with app3.app_context():
    MD.db.create_all()
    rb_users = {}
    for key in ("intraday_scalp", "trend_long"):
        u_ = MD.User(provider="bot", provider_id=key, name=key, nickname=f"{key} 봇", cash_balance=630_000,
                     initial_capital=100_000_000)
        MD.db.session.add(u_)
        MD.db.session.flush()
        rb_users[key] = u_
    rb_sigs = {}
    def _hold(key, t, qty, px, mk="KR", fx=1.0):
        u_ = rb_users[key]
        x = MD.AiSignal(strategy_key=key, ticker=t, market=mk, signal_date=date(2026, 12, 7), price_at_signal=px,
                        status="ACTIVE", fill_price=px,
                        evidence_json=_j.dumps({"scalp_track": "A1_GAP_ORB", "weight": 0.25, "fee_pct": 0.15 if mk == "KR" else 0.1}))
        MD.db.session.add(x)
        MD.db.session.flush()
        cur = "KRW" if mk == "KR" else "USD"
        MD.db.session.add(MD.BotPosition(signal_id=x.id, strategy_key=key, user_id=u_.id, ticker=t, quantity=qty,
                                         entry_price=px, entry_fx=fx, currency=cur, status="OPEN"))
        MD.db.session.add(MD.PaperHolding(user_id=u_.id, ticker=t, name=t, quantity=qty, purchase_price=px, currency=cur))
        rb_sigs[t] = x
    _hold("intraday_scalp", "AAA.KS", 100, 250_000)                 # 25%
    _hold("intraday_scalp", "BBB.KS", 100, 250_000)                 # 25% · 시세 없음 → 진입가
    _hold("intraday_scalp", "CCC.KQ", 101, 247_000)                 # 홀수 101 → 50 매도 · 51 남김
    _hold("intraday_scalp", "DDD", 100, 185.0, "US", 1350.0)        # 미국 25%
    _hold("intraday_scalp", "NEW.KS", 50, 250_000)                  # 이미 12.5% → 그대로
    _hold("intraday_scalp", "ONE.KS", 1, 25_000_000)                # 1주 → 건드리지 않음
    _hold("trend_long", "TL.KS", 100, 250_000)                      # 다른 봇 25% → 그대로
    MD.db.session.add(MD.AssetSnapshot(user_id=rb_users["intraday_scalp"].id, date=date(2026, 12, 8),
                                       total_assets_krw=100e6, cash_krw=630_000, positions_value_krw=99.4e6))
    MD.db.session.commit()
    rb_deps = {"db": MD.db, "User": MD.User, "BotPosition": MD.BotPosition, "PaperHolding": MD.PaperHolding,
               "AiSignal": MD.AiSignal, "Transaction": MD.Transaction, "AiCache": MD.AiCache, "AssetSnapshot": MD.AssetSnapshot}
    rb_q = {"AAA.KS": {"price": 260_000.0}, "CCC.KQ": {"price": 240_000.0}, "DDD": {"price": 190.0},
            "NEW.KS": {"price": 251_000.0}, "TL.KS": {"price": 1.0}}
    asked = []
    def _qf(ts):
        asked.extend(ts)
        return rb_q
    usc, utl = rb_users["intraday_scalp"], rb_users["trend_long"]
    r1 = SC.rebalance_half_125(rb_deps, quotes_fn=_qf, fx_fn=lambda: 1400.0, today=date(2026, 12, 8))
    tr = {x["ticker"]: x for x in r1["trimmed"]}
    check(r1["status"] == "done" and sorted(tr) == ["AAA.KS", "BBB.KS", "CCC.KQ", "DDD"] and "TL.KS" not in asked,
          f"리밸런싱: 구 25% 포지션 4종목만 (12.5% · 1주 · 다른 봇 제외) {sorted(tr)}")
    pq = {p.ticker: p for p in MD.BotPosition.query.all()}
    hq = {h.ticker: h for h in MD.PaperHolding.query.all()}
    check([pq[t].quantity for t in ("AAA.KS", "BBB.KS", "CCC.KQ", "DDD")] == [50, 50, 51, 50]
          and [hq[t].quantity for t in ("AAA.KS", "BBB.KS", "CCC.KQ", "DDD")] == [50, 50, 51, 50]
          and pq["NEW.KS"].quantity == 50 and pq["ONE.KS"].quantity == 1 and pq["TL.KS"].quantity == 100 and hq["TL.KS"].quantity == 100,
          "리밸런싱: 100주 → 50주 · 101주 → 51주 (포지션 · 보유 같이), 나머지 그대로")
    check(all(p.status == "OPEN" for p in pq.values()) and all(x.status == "ACTIVE" for x in rb_sigs.values()),
          "리밸런싱: 포지션 OPEN · 신호 ACTIVE 유지")
    exp = (260_000 * 50 * (1 - 0.0015) + 250_000 * 50 * (1 - 0.0015) + 240_000 * 50 * (1 - 0.0015)
           + 190.0 * 50 * 1400 * (1 - 0.001))
    gain = usc.cash_balance - 630_000
    check(abs(gain - exp) < 5 and 48e6 < gain < 52e6 and utl.cash_balance == 630_000,
          f"리밸런싱: 현금 약 5,000만 원 복원 (+{gain:,.0f}) · 다른 봇 현금 무변경")
    check(tr["BBB.KS"]["price"] == 250_000 and tr["BBB.KS"]["price_src"] == "entry" and tr["DDD"]["price"] == 190.0,
          "리밸런싱: 시세 없으면 진입가 폴백 · 미국은 달러 가격")
    txs = MD.Transaction.query.filter_by(user_id=usc.id).all()
    check(len(txs) == 4 and all(x.type == "sell" and x.note == SC.REBAL_MEMO for x in txs)
          and next(x for x in txs if x.ticker == "DDD").exchange_rate == 1400.0
          and next(x for x in txs if x.ticker == "AAA.KS").realized_pnl_krw == 500_000,
          "리밸런싱: 매도 거래 4건 · 메모 · 환율 · 실현손익")
    ev_ = _j.loads(rb_sigs["AAA.KS"].evidence_json)
    check(ev_["weight"] == 0.125 and ev_["rebalance"]["sold_qty"] == 50 and ev_["scalp_track"] == "A1_GAP_ORB"
          and _j.loads(rb_sigs["NEW.KS"].evidence_json)["weight"] == 0.25 and _j.loads(rb_sigs["TL.KS"].evidence_json)["weight"] == 0.25,
          "리밸런싱: 대상 신호 evidence weight 0.125 · rebalance 기록 (나머지 그대로)")
    snap = MD.AssetSnapshot.query.filter_by(user_id=usc.id, date=date(2026, 12, 8)).first()
    check(MD.AssetSnapshot.query.filter_by(user_id=usc.id).count() == 1 and round(snap.cash_krw) == round(usc.cash_balance)
          and abs(snap.total_assets_krw - snap.cash_krw - snap.positions_value_krw) <= 1,
          "리밸런싱: 오늘 자산 스냅샷 현금 갱신")
    BT_rebal = __import__("bots.bot_trader", fromlist=["_rebal"])._rebal
    check(BT_rebal(rb_sigs["AAA.KS"], "proceeds_krw") == ev_["rebalance"]["proceeds_krw"] and BT_rebal(rb_sigs["NEW.KS"], "cost_krw") == 0,
          "청산 합산용 rebalance 값 (없으면 0)")
    cash1 = usc.cash_balance
    r2 = SC.rebalance_half_125(rb_deps, quotes_fn=_qf, fx_fn=lambda: 1400.0, today=date(2026, 12, 8))
    check(r2 == {"status": "skipped", "trimmed": []} and usc.cash_balance == cash1 and pq["AAA.KS"].quantity == 50
          and MD.AiCache.query.filter_by(cache_key=SC.REBAL_FLAG).count() == 1, "리밸런싱 멱등: 2번째 호출 skipped")

    # ── sa-v197: stats 실현손익 = CLOSED 합 + OPEN 포지션의 리밸런싱 부분 실현손익 (중복 없음) ──
    BTm = __import__("bots.bot_trader", fromlist=["stats"])
    _saved_D = dict(BTm.D)
    BTm.D.clear()
    BTm.D.update({"db": MD.db, "User": MD.User, "BotStrategy": MD.BotStrategy, "AiSignal": MD.AiSignal,
                  "BotPosition": MD.BotPosition, "AssetSnapshot": MD.AssetSnapshot, "fx": lambda: 1400.0,
                  "paper_sell": lambda u, t, q, px, fee_rate=0, note=None, fx=None, commit=False: (object(), None)})
    try:
        part = {t: _j.loads(rb_sigs[t].evidence_json)["rebalance"]["realized_pnl_krw"] for t in ("AAA.KS", "BBB.KS", "CCC.KQ", "DDD")}
        st0 = BTm.stats("intraday_scalp")
        check(st0["trades"] == 0 and st0["win_rate"] is None and st0["open"] == 6
              and st0["realized_pnl_krw"] == round(sum(part.values())) and st0["realized_pnl_krw"] != 0,
              f"stats: OPEN 상태에서도 부분 매도 실현손익 반영 ({st0['realized_pnl_krw']:,}원) · 승률 · 거래 수는 CLOSED 기준")
        check(BTm.stats("trend_long")["realized_pnl_krw"] == 0, "stats: 리밸런싱 없는 다른 봇은 0 그대로")
        # AAA.KS 남은 50주를 270,000 원에 청산 → _sync 가 rebalance 몫을 포지션 실현손익에 합산
        rb_sigs["AAA.KS"].status, rb_sigs["AAA.KS"].exit_price = "TRAILING_STOP", 270_000.0
        MD.db.session.commit()
        BTm._sync(None)
        pa = MD.BotPosition.query.filter_by(ticker="AAA.KS").first()
        fee_ = 0.0015
        rest = 270_000 * 50 * (1 - fee_) - 250_000 * 50 * (1 + fee_)
        check(pa.status == "CLOSED" and abs(pa.realized_pnl_krw - round(rest + part["AAA.KS"])) <= 1,
              f"청산: 포지션 실현손익 = 남은 몫 + 리밸런싱 몫 ({pa.realized_pnl_krw:,.0f})")
        st1 = BTm.stats("intraday_scalp")
        exp1 = round(pa.realized_pnl_krw + part["BBB.KS"] + part["CCC.KQ"] + part["DDD"])
        check(st1["trades"] == 1 and st1["open"] == 5 and abs(st1["realized_pnl_krw"] - exp1) <= 1,
              f"stats: 청산 뒤 리밸런싱 몫 중복 합산 없음 ({st1['realized_pnl_krw']:,} = {exp1:,})")
    finally:
        BTm.D.clear()
        BTm.D.update(_saved_D)
    MD.db.session.remove()

# ── 4) run_tick 통합 · API ────────────────────────────────────────────────────
import app as A
import bots.bot_engine as BE
import bots.bot_trader as BT

S = A.AiSignal


def cleanup():
    A.BotPosition.query.filter(A.BotPosition.ticker.like("ZZS%")).delete(synchronize_session=False)
    S.query.filter(S.ticker.like("ZZS%")).delete(synchronize_session=False)
    A.TrendSetup.query.filter(A.TrendSetup.ticker.like("ZZS%")).delete(synchronize_session=False)
    A.DisclosureEvent.query.filter(A.DisclosureEvent.ticker.like("ZZS%")).delete(synchronize_session=False)
    A.db.session.commit()


with A.app.app_context():
    A.db.create_all()
    BE.seed_strategies()
    BT.ensure_accounts()
    # 다른 테스트가 남긴 실제 보유 신호가 슬롯을 막지 않도록 이 테스트 동안만 잠시 다른 이름으로
    hidden = S.query.filter(S.strategy_key == SC.KEY, S.status == "ACTIVE").all()
    for h in hidden:
        h.strategy_key = "zz_hidden_scalp"
    A.db.session.commit()
    cleanup()
    saved_sync, saved_kill = BT.sync, SC.kill_latched
    SCALP_UID = BT.bot_users()[SC.KEY].id
    FAIL_FILL = set()                                  # 계좌에서 못 산 것으로 칠 종목 (SKIPPED)

    def fake_sync(prices=None):
        """가짜 계좌 동기화: 포지션 행이 없는 ZZS ACTIVE 신호 → OPEN (FAIL_FILL 이면 SKIPPED)."""
        P_ = A.BotPosition
        for s_ in S.query.filter(S.strategy_key == SC.KEY, S.status == "ACTIVE", S.ticker.like("ZZS%")).all():
            old = P_.query.filter_by(signal_id=s_.id).first()
            if old is not None and old.ticker == s_.ticker:
                continue
            if old is not None:                         # SQLite 가 지운 신호 id 를 재사용 → 다른 테스트가 남긴 고아 포지션 행
                A.db.session.delete(old)
                A.db.session.flush()
            bad = s_.ticker in FAIL_FILL
            A.db.session.add(P_(signal_id=s_.id, strategy_key=SC.KEY, user_id=SCALP_UID, ticker=s_.ticker,
                                currency="KRW" if s_.market == "KR" else "USD", quantity=0 if bad else 1,
                                entry_price=None if bad else s_.fill_price, entry_fx=1.0,
                                status="SKIPPED" if bad else "OPEN", skip_reason="현금 부족" if bad else None))
        A.db.session.commit()
        return {"bought": 0, "sold": 0, "skipped": 0}
    BT.sync = fake_sync
    SC._STATE.clear()
    IB.clear_ticks()
    # sa-v222 한국 AI 오버나잇 심사(15:10~15:25)는 이 파일에서 끄고(같은 날 1회 표시를 미리 넣음) 순수 정량 동작만 본다 —
    # AI 심사 · 장전 갭 정책은 tests/test_bot_scalp_overnight_ai.py
    SC._FLAGS.update({"scalp_eod_ai:KR:2026-12-02", "scalp_eod_ai:KR:2026-12-08"})
    try:
        check(not any(s["kind"] == "scalp" or s["key"] == "conservative_value" for s in BE.load_strategies()),
              "배치 전략 목록: 초단기(자체 루프) · 은퇴 안정형 제외")
        check(next(s for s in BE.DEFAULT_STRATEGIES if s["key"] == SC.KEY)["name"] == "초단기 모멘텀"
              and A.BotStrategy.query.filter_by(key=SC.KEY).first().name == "초단기 모멘텀", "전략 이름 = 초단기 모멘텀 (기본값 · DB)")
        d0 = date(2026, 12, 2)                       # 수요일
        now = k(10, 0, d0)
        c = {"ticker": "ZZS1.KS", "name": "시험1", "sector": "semi", "change_pct": 5.5, "prev_close": 100.0, "score": 80,
             "kind": "momentum", "catalyst": "수주 공시", "ind": a1, "near": "A1_GAP_ORB", "ma20": 95.0}
        SC._STATE["KR"] = {"slot": (d0, 10, 0, "regular"), "items": [c]}
        q = {"ZZS1.KS": {"price": 105.5}}
        qf = lambda ts: {t: q[t] for t in ts if t in q}
        r1 = SC.run_tick("KR", now, D=BE.D, quotes_fn=qf)
        sig = S.query.filter_by(ticker="ZZS1.KS", strategy_key=SC.KEY).first()
        ev = json.loads(sig.evidence_json) if sig else {}
        check(r1["entries"] == 1 and sig and sig.status == "ACTIVE" and ev["scalp_track"] == "A1_GAP_ORB" and ev["size_mult"] == 1.0
              and ev["weight"] == 0.125 and ev["gap_pct"] == 3.5 and ev["max_hold_days"] == 5,
              f"run_tick: A1 진입 → ACTIVE · evidence(트랙 · 12.5% · 갭 · 5일) {r1}")
        check(abs(sig.stop_price - 105.5 * 0.97) < 1e-6 and sig.target_price is None, "초기 손절 -3% 저장 · 목표가 없음(트레일링)")
        # 45분 · 장 마감 · 다음 날: 강제 청산 없음
        SC.run_tick("KR", k(10, 46, d0), D=BE.D, quotes_fn=qf)
        SC.run_tick("KR", k(15, 19, d0), D=BE.D, quotes_fn=qf)
        r_ = SC.run_tick("KR", k(19, 51, d0), D=BE.D, quotes_fn=lambda ts: {})
        A.db.session.refresh(sig)
        check(sig.status == "ACTIVE" and r_ == {"session": "closed"}, "45분 · 정규장 마감 · 애프터 종료 뒤에도 보유 유지 (오버나잇)")
        SC.run_tick("KR", k(9, 30, d0 + timedelta(days=1)), D=BE.D, quotes_fn=qf)
        A.db.session.refresh(sig)
        check(sig.status == "ACTIVE" and json.loads(sig.evidence_json)["held_days"] == 2, "다음 거래일: 보유 2일째")
        # 5번째 종목 차단: 슬롯 4개
        items = [{**c, "ticker": f"ZZS{i}.KS"} for i in range(2, 7)]
        for it in items:
            q[it["ticker"]] = {"price": 105.5}
        SC._STATE["KR"] = {"slot": (d0 + timedelta(days=1), 10, 0, "regular"), "items": items}
        r4 = SC.run_tick("KR", k(10, 1, d0 + timedelta(days=1)), D=BE.D, quotes_fn=qf)
        open_now = S.query.filter(S.strategy_key == SC.KEY, S.status == "ACTIVE", S.ticker.like("ZZS%")).count()
        check(r4["entries"] == 3 and open_now == 4 and "슬롯 4종목" in (r4["rejects"].get("ZZS5.KS") or ""),
              f"슬롯 4종목: 5번째 종목 진입 차단 {r4['rejects']}")
        # sa-v195: 계좌에서 못 산 신규 신호는 sync 직후 CANCELLED(unfilled) → 슬롯 차지 안 함
        A.BotPosition.query.filter(A.BotPosition.ticker.in_(["ZZS2.KS", "ZZS3.KS", "ZZS4.KS"])).delete(synchronize_session=False)
        S.query.filter(S.ticker.in_(["ZZS2.KS", "ZZS3.KS", "ZZS4.KS"])).delete(synchronize_session=False)
        A.db.session.commit()
        FAIL_FILL.update({"ZZS2.KS", "ZZS3.KS"})
        SC._STATE["KR"] = {"slot": (d0 + timedelta(days=1), 10, 0, "regular"), "items": items[:3]}
        r4b = SC.run_tick("KR", k(10, 2, d0 + timedelta(days=1)), D=BE.D, quotes_fn=qf)
        st4 = {x.ticker: x for x in S.query.filter(S.ticker.in_(["ZZS2.KS", "ZZS3.KS", "ZZS4.KS"])).all()}
        check(r4b["entries"] == 3 and r4b.get("unfilled") == 2 and st4["ZZS2.KS"].status == "CANCELLED"
              and st4["ZZS3.KS"].status == "CANCELLED" and json.loads(st4["ZZS2.KS"].evidence_json)["cancel_reason"] == "unfilled"
              and st4["ZZS4.KS"].status == "ACTIVE", f"run_tick: 계좌 미체결 2건 → CANCELLED(unfilled), 체결 1건 ACTIVE {r4b}")
        check(len(SC._open_signals(BE.D, "KR")) == 2 and SC.market_daily(BE.D, "KR", dd=(0.0, -15.0))["open_positions"] == 2,
              "미체결 취소분은 슬롯 카운트에서 빠짐 (2/4)")
        FAIL_FILL.clear()
        # 계좌 최대 보유는 초단기만 시장별로 셈 (한국 4종목이 차 있어도 미국 신호는 막히지 않음)
        BT_sig = lambda mk: type("Sg", (), {"strategy_key": SC.KEY, "market": mk, "ticker": "ZZSX" if mk == "US" else "ZZSX.KS"})()
        su = A.User.query.get(SCALP_UID)
        n_kr, n_us = BT.open_count(su, BT_sig("KR")), BT.open_count(su, BT_sig("US"))
        check(n_kr >= 2 and n_us == A.BotPosition.query.filter_by(user_id=SCALP_UID, status="OPEN", currency="USD").count(),
              f"bot_trader.open_count: 초단기는 같은 시장(통화) 포지션만 (KR {n_kr} · US {n_us})")
        mw = next(s_ for s_ in BE.DEFAULT_STRATEGIES if s_["key"] == SC.KEY)["params"]["risk"]["max_weight"]
        check(mw == 0.125 and BT.buy_weight(BT_sig("KR"), {"max_weight": mw}) == 0.125, "기본 params max_weight 0.125 → 매수 비중 12.5%")
        # 킬 스위치 잠금 → 신규 중단
        SC.kill_latched = lambda: True
        A.BotPosition.query.filter(A.BotPosition.ticker.in_(["ZZS2.KS", "ZZS3.KS", "ZZS4.KS"])).delete(synchronize_session=False)
        S.query.filter(S.ticker.in_(["ZZS2.KS", "ZZS3.KS", "ZZS4.KS"])).delete(synchronize_session=False)
        A.db.session.commit()
        SC._STATE["KR"] = {"slot": (d0 + timedelta(days=1), 10, 1, "regular"), "items": items}
        r5 = SC.run_tick("KR", k(10, 6, d0 + timedelta(days=1)), D=BE.D, quotes_fn=qf)
        check(r5["entries"] == 0 and any("MDD" in (v or "") for v in r5["rejects"].values()), f"누적 MDD 킬 스위치 잠금 → 신규 중단 {r5['rejects']}")
        SC.kill_latched = saved_kill
        # 트레일링 청산
        q["ZZS1.KS"] = {"price": 110.0}
        SC.run_tick("KR", k(10, 7, d0 + timedelta(days=1)), D=BE.D, quotes_fn=qf)
        q["ZZS1.KS"] = {"price": 106.5}
        SC.run_tick("KR", k(10, 8, d0 + timedelta(days=1)), D=BE.D, quotes_fn=qf)
        A.db.session.refresh(sig)
        check(sig.status == "TRAILING_STOP" and json.loads(sig.evidence_json)["exit_reason"] == "TRAILING", f"고점 110 → 106.5 트레일링 청산 ({sig.pnl_pct}%)")
        # 최대 5거래일: 수요일(12/2) 진입 → 다음 주 화요일(12/8) = 5거래일째 마감 10분 전
        s5 = S(strategy_key=SC.KEY, ticker="ZZS9.KS", name="h", market="KR", side="BUY", signal_date=d0, price_at_signal=100,
               entry_price=100, stop_price=97, status="ACTIVE", fill_price=100, filled_date=d0, peak_price=100,
               evidence_json=json.dumps({"scalp_day": d0.isoformat(), "scalp_track": "A5_HOD_REBREAK", "fee_pct": 0.15,
                                         "entered_at": k(13, 0, d0).isoformat()}))
        A.db.session.add(s5)
        A.db.session.commit()
        q["ZZS9.KS"] = {"price": 101.0}
        SC._STATE["KR"] = {"slot": ("x",), "items": []}
        SC.run_tick("KR", k(15, 0, date(2026, 12, 8)), D=BE.D, quotes_fn=qf)
        A.db.session.refresh(s5)
        check(s5.status == "ACTIVE" and json.loads(s5.evidence_json)["held_days"] == 5, "5거래일째 장중(마감 20분 전) → 유지")
        SC._STATE["KR"] = {"slot": ("y",), "items": []}
        SC.run_tick("KR", k(15, 11, date(2026, 12, 8)), D=BE.D, quotes_fn=qf)
        A.db.session.refresh(s5)
        ev5 = json.loads(s5.evidence_json)
        check(s5.status == "TIME_STOP" and ev5["exit_reason"] == "MAX_HOLD_5D" and s5.status_reason and "5거래일" in s5.status_reason,
              "5거래일째 마감 10분 전 → TIME_STOP · MAX_HOLD_5D")
        check(SC.track_stats([sig, s5])["tracks"]["A1_GAP_ORB"]["count"] == 1 and SC.track_stats([sig, s5])["trailing_share_pct"] == 50.0,
              "트랙별 승률 · 트레일링 청산 비중 통계")

        # build_shortlist: DB(trend_setups 20일선 · 공시) + 가짜 시세 · 1분봉 — 외부 호출 없이 실제 조회 경로
        yday = d0 - timedelta(days=1)
        for t_, to_ in (("ZZSA.KS", 10e9), ("ZZSN.KS", 10e9), ("ZZST.KS", 1e9)):
            A.db.session.add(A.TrendSetup(ticker=t_, name=t_, market="KR", price=100.0, change_pct=0.5, base_date=yday,
                                          turnover20=to_, avg_volume20=1e8, total_score=70, ma20=97.0))
        A.db.session.add(A.DisclosureEvent(market="KR", ticker="ZZSN.KS", name="n", source="DART", category="offering",
                                           sentiment="negative", title="유상증자", external_id="TEST:ZZSN-offering",
                                           disclosed_at=datetime.utcnow() - timedelta(days=1)))
        A.db.session.commit()
        lq = {"ZZSA.KS": {"price": 104.0}, "ZZSN.KS": {"price": 104.0}, "ZZST.KS": {"price": 104.0}}
        mf_calls = []
        sl = SC.build_shortlist(BE.D, "KR", "regular", k(10, 5, d0), quotes_fn=lambda ts: {t: lq[t] for t in ts if t in lq},
                                minute_fn=lambda t: (mf_calls.append(t), df)[1])
        st_ = {x["ticker"]: x for x in sl}
        check("ZZSA.KS" in st_ and st_["ZZSA.KS"]["change_pct"] == 4.0 and st_["ZZSA.KS"]["ma20"] == 97.0
              and st_["ZZSA.KS"]["ind"] and st_["ZZSA.KS"]["near"] == "A1_GAP_ORB",
              f"build_shortlist: +4% · 20일선(DB) · 분봉 지표 · 오전 A1 {st_.get('ZZSA.KS', {}).get('change_pct')}")
        check("ZZSN.KS" not in st_ and "ZZST.KS" not in st_, "유상증자 공시 · 거래대금 50억 미만 → shortlist 제외")
        check(SC.build_shortlist(BE.D, "KR", "premarket", k(8, 10, d0)) == [], "시간외 세션 shortlist 없음")

        # API 스키마
        cl = A.app.test_client()
        ov = cl.get("/api/ai-bots/overview").get_json()
        keys = [b["key"] for b in ov["bots"]]
        ob = {b["key"]: b for b in ov["bots"]}
        check("conservative_value" not in keys and keys[2] == "intraday_scalp" and ob["intraday_scalp"]["name"] == "초단기 모멘텀",
              f"overview: 3번째 = 초단기 모멘텀 {keys}")
        oss = ob["intraday_scalp"].get("scalp_status") or {}
        dfields = {"market", "session", "open_positions", "max_positions", "slot_weight_pct", "mdd_pct", "kill_switch_pct",
                   "kill_switch_active", "max_hold_days"}
        check(dfields <= set(oss) and oss["kill_switch_pct"] == -15.0 and oss["max_positions"] == 4 and oss["slot_weight_pct"] == 12.5
              and oss["max_hold_days"] == 5 and set(oss.get("markets") or {}) == {"KR", "US"}, f"overview scalp_status v2 {sorted(dfields - set(oss))}")
        check(not any(x in oss for x in ("max_trades", "daily_pnl_pct", "reg_max_trades", "watchlist")), "overview: 일일 횟수 · 일일 손익 필드 제거")
        d = cl.get("/api/ai-bots/intraday_scalp").get_json()
        ss = d.get("scalp_status") or {}
        check({"watchlist", "track_stats", "markets", "close_time_kst"} <= set(ss) and set(ss["track_stats"]["tracks"]) == set(SC.TRACKS)
              and {"avg_hold_days", "trailing_share_pct"} <= set(ss["track_stats"]), "상세 scalp_status: 감시 · A1/A5 통계")
        check("A1" in d["summary"]["rule"] and "A5" in d["summary"]["rule"] and "45분" not in json.dumps(d["summary"], ensure_ascii=False)
              and "5거래일" in d["summary"]["exit"], "상세 규칙 문구 v2 (45분 · 당일 청산 없음)")
        sg = next((x for x in d["signals"] if x["ticker"] == "ZZS9.KS"), None)
        check(sg and sg["scalp"]["track_label"] == "A5 HOD 재돌파" and sg["scalp"]["max_hold_days"] == 5 and sg["scalp"]["held_days"] == 5,
              "신호 행 scalp 메타(트랙 · 보유일 / 5일)")
        check(cl.get("/api/ai-bots/aggressive_momentum").get_json().get("scalp_status") is None, "다른 봇 응답엔 scalp_status 없음")
    finally:
        BT.sync, SC.kill_latched = saved_sync, saved_kill
        SC._STATE.clear()
        cleanup()
        for h in S.query.filter(S.strategy_key == "zz_hidden_scalp").all():
            h.strategy_key = SC.KEY
        A.db.session.commit()

print(f"\n{passed} passed, {failed} failed")
print("ALL PASS" if not failed else "SOME FAILED")


SC._FLAGS.difference_update({"scalp_eod_ai:KR:2026-12-02", "scalp_eod_ai:KR:2026-12-08"})


def test_all_checks_passed():
    """pytest 용: 위 검사는 import 때 실행된다. 하나라도 실패하면 여기서 실패."""
    assert failed == 0, f"{failed} checks failed (위 ✗ 출력 참고)"


if __name__ == "__main__":
    sys.exit(1 if failed else 0)
