"""⚡ 장중 단타 봇 (intraday_scalp) 단위 테스트 — 네트워크 없음.

① 후보 선정(유동성 · 시간외 대형주 컷 · 섹터 3종목 · 슬롯 12/3 · 악재 · 실적 · 쿨다운)
② 5트랙 진입 조건 · 시간외 ±2.5% 틱 가드 · 거래량 0
③ 손절 · 목표 · 본전 보호 · 트레일링 · 시간 손절 · 마감 청산 · 일일 -2.5% 킬 스위치 · 세션 판정
④ run_tick 통합(가짜 시세) · API 스키마(scalp_status · 은퇴 봇 숨김 · 3번째 자리)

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

# ── 1-2) 분봉 지표 ────────────────────────────────────────────────────────────
idx = pd.date_range(k(9, 0), k(10, 4), freq="1min")
n = len(idx)
close = np.r_[np.linspace(100, 102, 20), np.linspace(102, 101, 40), np.linspace(101, 103.5, n - 60)]
df = pd.DataFrame({"Open": close - 0.05, "High": close + 0.1, "Low": close - 0.1, "Close": close,
                   "Volume": np.r_[np.full(60, 1000.0), np.full(n - 60, 5000.0)]}, index=idx)
ind = IB.regular_indicators(df, "KR", k(10, 5))
check(ind and abs(ind["orb_high"] - (102 + 0.1)) < 1e-6 and ind["orb_low"] < 100, f"ORB 20분 고가 {ind and ind['orb_high']}")
check(ind and 100 < ind["vwap"] < 103.5 and ind["rvol5"] and ind["rvol5"] > 2.5 and ind["last5_bull"] is True,
      f"VWAP · 5분 RVOL({ind and ind['rvol5']}) · 마지막 5분 양봉")
check(IB.regular_indicators(df, "KR", k(9, 10))["orb_high"] is None, "개장 20분 전에는 ORB 없음")

# ── 2) 5트랙 · 틱 가드 ─────────────────────────────────────────────────────────
T = 1_000_000.0
tick = lambda ps, v=100: [(T + i * 60, p, v) for i, p in enumerate(ps)]
e_up = IB.ext_indicators(tick([100, 100.5, 101, 101.5, 102.0, 102.4, 102.8]))
c_cat = {"prev_close": 100.0, "catalyst": "수주 공시", "lead_rank": None}
check(SC.pick_track({**c_cat, "prev_close": 99.0}, "premarket", None, e_up)[0] == "EXT_CATALYST", "EXT_CATALYST: 재료 +3.8% · 15분 고점 돌파 · 2틱 유지")
check(SC.pick_track({**c_cat, "catalyst": None, "prev_close": 99.0}, "premarket", None, e_up)[0] is None, "재료 · 강세 테마 없으면 시간외 선취매 없음")
e_jump = IB.ext_indicators(tick([100, 100.2, 100.4, 103.0]))
check(SC.pick_track({**c_cat, "prev_close": 99.0}, "overnight", None, e_jump) == (None, "직전 1분 대비 2.59% 급변"), "틱 가드: 직전 1분 대비 ±2.5% 급변 → 진입 안 함")
check(SC.pick_track({**c_cat, "prev_close": 99.0}, "premarket", None, IB.ext_indicators(tick([100, 100.5, 101, 101.5, 102.0, 102.4, 102.8], v=0)))[1] == "거래량 0",
      "틱 가드: 거래량 0 → 진입 안 함")
e_rev = IB.ext_indicators(tick([97.0, 96.5, 96.0, 96.2, 96.4, 96.6]))
check(SC.pick_track({"prev_close": 100.0}, "premarket", None, e_rev)[0] == "EXT_REVERSION", "EXT_REVERSION: -3.4% · 15분 저점 지지 · +0.6% 반등")
check(SC.pick_track({"prev_close": 100.0, "negative": True}, "premarket", None, e_rev)[0] is None, "악재 종목은 되돌림 진입 없음")
reg = {"vwap": 101.0, "orb_high": 102.0, "pre_high": 101.5, "rvol5": 3.0, "last5_bull": True, "day_high": 104.0,
       "prev5_low": 101.2, "last5_low": 101.6, "last": 102.5}
check(SC.pick_track({"price": 102.5, "prev_close": 99.0}, "regular", reg, None, 45, 300)[0] == "REG_SURGE_ORB", "REG_SURGE_ORB: 개장 45분 · ORB 돌파 · RVOL 3 · VWAP 위 · +3.5%")
check(SC.pick_track({"price": 102.5, "prev_close": 99.0}, "regular", reg, None, 15, 300)[0] is None, "개장 20분 전 ORB 진입 없음")
check(SC.pick_track({"price": 102.5, "prev_close": 99.0}, "regular", {**reg, "rvol5": 2.0}, None, 45, 300)[0] != "REG_SURGE_ORB",
      "RVOL 2.5 미만 → ORB 진입 없음")
vw = {**reg, "orb_high": 105.0, "rvol5": 2.0}
check(SC.pick_track({"price": 101.6, "prev_close": 99.0}, "regular", vw, None, 120, 200)[0] == "REG_VWAP_SURGE", "REG_VWAP_SURGE: 고가 +5% 주도주 VWAP 눌림 후 5분 양봉 · RVOL 2")
check(SC.pick_track({"price": 101.6, "prev_close": 99.0}, "regular", vw, None, 120, 50)[0] is None, "마감 60분 전부터 VWAP 반등 진입 없음")
e_aft = IB.ext_indicators(tick([101.0, 101.3, 101.6, 102.0]))
check(SC.pick_track({"reg_close": 100.0, "reg_chg": 4.0}, "afterhours", {"day_high": 100.5}, e_aft)[0] == "AFT_CONT", "AFT_CONT: 정규장 +4% 고가권 마감 · 종가 대비 +2% · 2틱 유지")
check(SC.pick_track({"reg_close": 100.0, "reg_chg": 4.0}, "afterhours", {"day_high": 104.0}, e_aft)[0] is None, "고가권 마감 아니면 애프터 지속 없음")

# ── 3) 청산 · 한도 ────────────────────────────────────────────────────────────
def pos(stype="regular", track="REG_SURGE_ORB"):
    return {"entry": 100.0, "peak": 100.0, "stype": stype, "track": track, "entered_ts": T}


check(SC.exit_decision(pos(), 98.6, T + 60) == ("STOP_LOSS", "STOP_LOSS") and SC.exit_decision(pos(), 98.7, T + 60)[0] is None, "정규 손절 -1.4%")
check(SC.exit_decision(pos("extended", "EXT_CATALYST"), 98.8, T + 60)[0] == "STOP_LOSS", "시간외 손절 -1.2%")
check(SC.exit_decision(pos(), 103.0, T + 60)[0] == "TARGET_HIT" and SC.exit_decision(pos("extended", "EXT_CATALYST"), 102.2, T + 60)[0] == "TARGET_HIT"
      and SC.exit_decision(pos("extended", "EXT_REVERSION"), 102.0, T + 60)[0] == "TARGET_HIT", "목표 +3.0 / +2.2 / 반등 +2.0%")
p_ = pos()
check(SC.exit_decision(p_, 101.3, T + 60)[0] is None and p_["be_active"] and p_["trailing_active"], "+1.3% → 본전 보호 · 트레일링 켜짐")
check(SC.exit_decision(p_, 100.2, T + 120) == ("TRAILING_STOP", "TRAILING"), "고점 101.3 × (1-0.7%) = 100.59 아래 → 트레일링 청산")
p_ = pos()
SC.exit_decision(p_, 102.5, T + 60)
check(SC.exit_decision(p_, 101.7, T + 120) == ("TRAILING_STOP", "TRAILING") and abs(p_["stop"] - 102.5 * 0.993) < 1e-6, "고점 102.5 → -0.7% 트레일링 101.78")
p_ = {**pos(), "be_active": True, "trailing_active": True, "peak": 100.6}
check(SC.exit_decision(p_, 100.1, T + 60) == ("TRAILING_STOP", "BREAKEVEN"), "본전 보호: 진입가 +0.2% 아래면 청산")
check(SC.exit_decision(pos(), 100.3, T + 60 * 60)[1] == "TIME_STOP_INTRADAY" and SC.exit_decision(pos(), 100.3, T + 59 * 60)[0] is None
      and SC.exit_decision(pos(), 100.9, T + 61 * 60)[0] is None, "정규 60분 · -0.5~+0.8% 보합권이면 시간 손절")
check(SC.exit_decision(pos("extended", "EXT_CATALYST"), 100.0, T + 45 * 60)[0] == "TIME_STOP", "시간외 45분 시간 손절")
check(SC.exit_decision(pos(), 101.0, T + 60, eod=True) == ("EOD_CLOSE", "EOD_CLOSE"), "마감 청산 EOD_CLOSE")
check(SC.daily_pnl([{"pnl_pct": -10, "weight": 0.18}, {"pnl_pct": -5, "weight": 0.18}]) == -2.7, "일일 손익 = Σ 수익률 × 비중")
check(not SC.entry_gate(0, 1, -2.6)[0] and SC.entry_gate(0, 1, -2.4)[0] and not SC.entry_gate(4, 1, 0)[0],
      "킬 스위치 -2.5% · 최대 4종목")
check(SC.REG_MAX_TRADES == 20 and SC.EXT_MAX_TRADES == 10 and SC.MAX_TRADES == 30, "하루 한도: 정규장 20 + 시간외 10 = 30")
check(SC.entry_gate(0, 9, 0, session_type="extended")[0] and not SC.entry_gate(0, 10, 0, session_type="extended")[0]
      and "시간외 하루 10회" in SC.entry_gate(0, 10, 0, session_type="extended")[1], "시간외 10회 도달 → 시간외 추가 진입 차단")
check(SC.entry_gate(0, 10, 0, session_type="regular")[0] and SC.entry_gate(0, 19, 0, session_type="regular")[0],
      "시간외 10회를 써도 정규장은 독립 한도(19회까지 통과)")
check(not SC.entry_gate(0, 20, 0, session_type="regular")[0] and "정규장 하루 20회" in SC.entry_gate(0, 20, 0)[1],
      "정규장 20회 도달 → 정규장 추가 진입 차단")
check(not SC.entry_gate(0, 0, -2.6, session_type="extended")[0] and not SC.entry_gate(4, 0, 0, session_type="extended")[0],
      "세션 한도와 무관하게 킬 스위치 · 최대 4종목 유지")
check(SC.fee_side_pct("KR", "regular") == 0.15 and SC.fee_side_pct("US", "extended") == 0.125, "비용: 국내 왕복 0.30% · 미국 0.20% + 시간외 0.05%p (각 절반)")
check("EOD_CLOSE" in __import__("bots.bot_engine", fromlist=["x"]).FINAL_STATUSES and len("EOD_CLOSE") <= 16, "EOD_CLOSE 최종 상태 · 컬럼 16자 안")

# ── 4) run_tick 통합 · API ────────────────────────────────────────────────────
import app as A
import bots.bot_engine as BE
import bots.bot_trader as BT

S = A.AiSignal


def cleanup():
    S.query.filter(S.ticker.like("ZZS%")).delete(synchronize_session=False)
    A.TrendSetup.query.filter(A.TrendSetup.ticker.like("ZZS%")).delete(synchronize_session=False)
    A.DisclosureEvent.query.filter(A.DisclosureEvent.ticker.like("ZZS%")).delete(synchronize_session=False)
    A.db.session.commit()


# ── 감시 레이더 표시 (2단계: 과매도 회귀 라벨 · 근접도 문구, 매매 판정 무관) ──
ind0 = {"vwap": 100.0, "orb_high": 102.0, "pre_high": None, "rvol5": 2.04, "last": 101.0}
check(SC.watch_label({"kind": "reversion"}, "regular", "REG_VWAP_SURGE") == "과매도 회귀", "정규장 reversion → '과매도 회귀'")
check(SC.watch_label({"kind": "momentum"}, "regular", "REG_VWAP_SURGE") == "VWAP 반등", "정규장 모멘텀은 기존 라벨")
check(SC.watch_label({"kind": "reversion"}, "premarket", "EXT_REVERSION") == "시간외 반등", "시간외 reversion 은 기존 라벨")
check(SC.proximity({"ind": ind0, "mins_open": 45, "kind": "momentum"}, "regular", 101.7) == "ORB 고가 -0.3% · 5m 2.0x",
      "정규장 90분 안 돌파형 → ORB 고가 대비")
check(SC.proximity({"ind": ind0, "mins_open": 120, "kind": "momentum"}, "regular", 100.4) == "VWAP +0.4% · 5m 2.0x",
      "정규장 90분 뒤 → VWAP 대비 + 5분 RVOL")
check(SC.proximity({"ind": ind0, "mins_open": 45, "kind": "reversion"}, "regular", 99.5).startswith("VWAP -0.5%"),
      "과매도 회귀는 ORB 대신 VWAP 대비")
check(SC.proximity({"ind": ind0, "mins_open": 10}, "regular", 101.0) == "ORB 형성 중(개장 20분)", "개장 20분 안 → ORB 형성 중")
check(SC.proximity({"ind": {"vwap": 100.0}, "mins_open": 120}, "regular", 100.0) == "VWAP +0.0%", "RVOL 없으면 꼬리 생략")
check(SC.proximity({"kind": "momentum"}, "premarket", 99.8, {"hi15": 100.0, "lo15": 98.0, "last": 99.8}) == "15분 고가 -0.2%",
      "시간외 → 15분 고가 대비")
check(SC.proximity({"kind": "reversion"}, "overnight", 98.6, {"hi15": 100.0, "lo15": 98.0}) == "15분 저가 +0.6%",
      "시간외 반등형 → 15분 저가 대비")
check(SC.proximity({"reg_close": 100.0}, "afterhours", 101.2, {"hi15": 102.0}) == "정규 종가 +1.2%", "애프터 → 정규 종가 대비")
check(SC.proximity({}, "regular", None) is None and SC.proximity({}, "premarket", None, None) is None, "값 없으면 None")

with A.app.app_context():
    A.db.create_all()
    BE.seed_strategies()
    BT.ensure_accounts()
    cleanup()
    saved_sync = BT.sync
    BT.sync = lambda prices=None: {"bought": 0, "sold": 0, "skipped": 0}
    SC._STATE.clear()
    IB.clear_ticks()
    try:
        check(not any(s["kind"] == "scalp" or s["key"] == "conservative_value" for s in BE.load_strategies()),
              "배치 전략 목록: 단타(자체 루프) · 은퇴 안정형 제외")
        cv = A.BotStrategy.query.filter_by(key="conservative_value").first()
        check(cv is None or not cv.enabled, "안정형 가치 DB 행이 있으면 enabled=False (오류 없음)")
        now = k(10, 0)
        day = now.date()
        c = {"ticker": "ZZS1.KS", "name": "시험1", "sector": "semi", "change_pct": 3.5, "prev_close": 99.0, "score": 80,
             "kind": "momentum", "catalyst": "수주 공시", "ind": reg, "near": "REG_SURGE_ORB"}
        SC._STATE["KR"] = {"slot": (day, 10, 0, "regular"), "items": [c]}
        q = {"ZZS1.KS": {"price": 102.5}}
        r1 = SC.run_tick("KR", now, D=BE.D, quotes_fn=lambda ts: {t: q[t] for t in ts if t in q})
        sig = S.query.filter_by(ticker="ZZS1.KS", strategy_key=SC.KEY).first()
        ev = json.loads(sig.evidence_json) if sig else {}
        check(r1["entries"] == 1 and sig and sig.status == "ACTIVE" and ev["scalp_track"] == "REG_SURGE_ORB"
              and ev["session_type"] == "regular" and ev["has_catalyst"] and ev["size_mult"] == 1.0,
              f"run_tick: ORB 진입 → ACTIVE 신호 · evidence(session_type · scalp_track · has_catalyst) {r1}")
        check(abs(sig.stop_price - 102.5 * 0.986) < 1e-6 and abs(sig.target_price - 102.5 * 1.03) < 1e-6, "손절 -1.4% · 목표 +3.0% 저장")
        r2 = SC.run_tick("KR", k(10, 1), D=BE.D, quotes_fn=lambda ts: {t: q[t] for t in ts if t in q})
        check(r2["entries"] == 0, "보유 중 · 쿨다운 종목 재진입 없음")
        q["ZZS1.KS"] = {"price": 104.0}
        SC.run_tick("KR", k(10, 2), D=BE.D, quotes_fn=lambda ts: {t: q[t] for t in ts if t in q})
        A.db.session.refresh(sig)
        ev = json.loads(sig.evidence_json)
        check(sig.status == "ACTIVE" and ev["trailing_active"] and ev["breakeven_active"] and ev["peak_pct"] > 1.3, "+1.46% → 트레일링 · 본전 보호 표시")
        q["ZZS1.KS"] = {"price": 103.1}
        SC.run_tick("KR", k(10, 3), D=BE.D, quotes_fn=lambda ts: {t: q[t] for t in ts if t in q})
        A.db.session.refresh(sig)
        ev = json.loads(sig.evidence_json)
        check(sig.status == "TRAILING_STOP" and ev["exit_reason"] == "TRAILING" and ev["held_minutes"] == 3 and sig.pnl_pct is not None,
              f"고점 104 대비 -0.7% 아래 → 트레일링 청산 ({sig.pnl_pct}%, 수수료 반영)")
        # 마감 청산: 애프터 19:50 이후 시세 없음 → 마지막 가격으로
        c2 = {**c, "ticker": "ZZS2.KS"}
        SC._STATE["KR"] = {"slot": (day, 10, 1, "regular"), "items": [c2]}
        q["ZZS2.KS"] = {"price": 102.5}
        SC.run_tick("KR", k(10, 5), D=BE.D, quotes_fn=lambda ts: {t: q[t] for t in ts if t in q})
        q.pop("ZZS2.KS")
        SC.run_tick("KR", k(19, 51), D=BE.D, quotes_fn=lambda ts: {})
        s2 = S.query.filter_by(ticker="ZZS2.KS").first()
        check(s2 and s2.status == "EOD_CLOSE" and s2.exit_price == 102.5, "19:50 KST 지나면 마감 청산 (시세 없으면 마지막 가격)")
        # 킬 스위치: 오늘 손실 누적 → 신규 중단
        for i in range(3):
            A.db.session.add(S(strategy_key=SC.KEY, ticker=f"ZZSK{i}.KS", name="k", market="KR", signal_date=day, price_at_signal=100,
                               status="STOP_LOSS", fill_price=100, exit_price=95, pnl_pct=-5.0,
                               evidence_json=json.dumps({"scalp_day": day.isoformat(), "weight": 0.18, "session": "regular"})))
        A.db.session.commit()
        c3 = {**c, "ticker": "ZZS3.KS"}
        SC._STATE["KR"] = {"slot": (day, 11, 0, "regular"), "items": [c3]}
        q["ZZS3.KS"] = {"price": 102.5}
        r3 = SC.run_tick("KR", k(11, 0), D=BE.D, quotes_fn=lambda ts: {t: q[t] for t in ts if t in q})
        check(r3["entries"] == 0 and "킬 스위치" in (r3["rejects"].get("ZZS3.KS") or ""), f"일일 손익 -2.7% → 킬 스위치로 신규 중단 {r3['rejects']}")

        # 세션별 진입 수: 시간외 10회 소진 → 시간외 차단 · 정규장은 독립 (손실 없는 별도 하루)
        d2 = day + timedelta(days=10)
        def seed(n, sess, tag):
            for i in range(n):
                A.db.session.add(S(strategy_key=SC.KEY, ticker=f"ZZSC{tag}{i}.KS", name="c", market="KR", signal_date=d2,
                                   price_at_signal=100, status="TAKE_PROFIT", fill_price=100, exit_price=100, pnl_pct=0.0,
                                   evidence_json=json.dumps({"scalp_day": d2.isoformat(), "weight": 0.09, "session": sess,
                                                             "session_type": IB.session_type(sess)})))
            A.db.session.commit()
        seed(6, "premarket", "P"); seed(4, "afterhours", "A")
        reg_n, ext_n = SC.session_counts(BE.D, "KR", d2)
        check((reg_n, ext_n) == (0, 10) and not SC.entry_gate(0, ext_n, 0, session_type="extended")[0]
              and SC.entry_gate(0, reg_n, 0, session_type="regular")[0], f"시간외 10회 소진 → 시간외 차단 · 정규장 허용 ({reg_n}, {ext_n})")
        seed(19, "regular", "R")
        reg_n, ext_n = SC.session_counts(BE.D, "KR", d2)
        check((reg_n, ext_n) == (19, 10) and SC.entry_gate(0, reg_n, 0)[0], "시간외 10회 뒤에도 정규장 19회까지 통과 (20번째 허용)")
        seed(1, "regular", "R2")
        reg_n, ext_n = SC.session_counts(BE.D, "KR", d2)
        check(reg_n == 20 and not SC.entry_gate(0, reg_n, 0)[0] and SC.account_today(BE.D, "KR", d2)[0] == 30,
              "정규장 20회 도달 → 차단, 합계 30회")

        # build_shortlist: DB(trend_setups · 공시) + 가짜 시세 · 1분봉 — 외부 호출 없이 실제 조회 경로
        yday = day - timedelta(days=1)
        for t_, to_ in (("ZZSA.KS", 10e9), ("ZZSN.KS", 10e9), ("ZZST.KS", 1e9)):
            A.db.session.add(A.TrendSetup(ticker=t_, name=t_, market="KR", price=100.0, change_pct=0.5, base_date=yday,
                                          turnover20=to_, avg_volume20=1e8, total_score=70))
        A.db.session.add(A.DisclosureEvent(market="KR", ticker="ZZSN.KS", name="n", source="DART", category="offering",
                                           sentiment="negative", title="유상증자", external_id="TEST:ZZSN-offering",
                                           disclosed_at=datetime.utcnow() - timedelta(days=1)))
        A.DisclosureEvent.query.filter_by(external_id="TEST:ZZSA-bb").delete()
        A.db.session.add(A.DisclosureEvent(market="KR", ticker="ZZSA.KS", name="a", source="DART", category="buyback",
                                           sentiment="positive", title="자사주 취득", external_id="TEST:ZZSA-bb",
                                           disclosed_at=datetime.utcnow() - timedelta(hours=5)))
        A.db.session.commit()
        lq = {"ZZSA.KS": {"price": 104.0}, "ZZSN.KS": {"price": 104.0}, "ZZST.KS": {"price": 104.0}}
        mf_calls = []
        sl = SC.build_shortlist(BE.D, "KR", "regular", k(10, 5), quotes_fn=lambda ts: {t: lq[t] for t in ts if t in lq},
                                minute_fn=lambda t: (mf_calls.append(t), df)[1])
        st_ = {x["ticker"]: x for x in sl}
        check("ZZSA.KS" in st_ and st_["ZZSA.KS"]["change_pct"] == 4.0 and st_["ZZSA.KS"]["catalyst"] == "자사주"
              and st_["ZZSA.KS"]["ind"] and st_["ZZSA.KS"]["near"] == "REG_SURGE_ORB",
              f"build_shortlist: 전일 종가 대비 +4% · 자사주 재료 · 분봉 지표 · 가까운 트랙 {st_.get('ZZSA.KS', {}).get('change_pct')}")
        check("ZZSN.KS" not in st_ and "ZZST.KS" not in st_, "유상증자 공시 · 거래대금 50억 미만 → shortlist 제외")
        check(set(mf_calls) <= {x["ticker"] for x in sl}, "1분봉은 shortlist 종목만 조회")

        # API 스키마
        cl = A.app.test_client()
        ov = cl.get("/api/ai-bots/overview").get_json()
        keys = [b["key"] for b in ov["bots"]]
        check("conservative_value" not in keys and keys[2] == "intraday_scalp", f"overview: 안정형 숨김 · 장중 단타 3번째 {keys}")
        check(next(b for b in ov["bots"] if b["key"] == "intraday_scalp")["color"] == "#14b8a6", "단타 색 #14b8a6")
        check(cl.get("/api/ai-bots/conservative_value").status_code == 404, "은퇴 봇 상세 404")
        d = cl.get("/api/ai-bots/intraday_scalp").get_json()
        ss = d.get("scalp_status") or {}
        need = {"session", "session_label", "trades_today", "max_trades", "daily_pnl_pct", "kill_switch_pct", "kill_switch_active",
                "eod_time_kst", "watchlist", "session_stats", "catalyst_stats"}
        check(need <= set(ss) and ss["max_trades"] == 30 and ss["reg_max_trades"] == 20 and ss["ext_max_trades"] == 10 and ss["kill_switch_pct"] == -2.5, f"scalp_status 필드 {sorted(need - set(ss))}")
        check(set(ss["session_stats"]) == {"regular", "pre_overnight", "afterhours"} and set(ss["catalyst_stats"]) == {"with", "without"}
              and all({"count", "win_rate", "cum_return_pct"} <= set(v) for v in ss["session_stats"].values()), "세션별 · 재료 유무 통계 스키마")
        check(all(k_ in d for k_ in ("positions", "signals", "account", "stats", "summary")), "기존 상세 필드 유지")
        sg = next((x for x in d["signals"] if x["ticker"] == "ZZS1.KS"), None)
        check(sg and sg["scalp"]["track_label"] == "ORB+수급" and sg["scalp"]["limit_minutes"] == 60, "신호 행 scalp 메타(트랙 배지 · 제한 분)")
        check(cl.get("/api/ai-bots/aggressive_momentum").get_json().get("scalp_status") is None, "다른 봇 응답엔 scalp_status 없음")
        # overview: 장중 단타 항목에만 가벼운 scalp_status (일일 손익 · 한도, 감시 목록 · 통계 없음) — 상세 status 와 같은 값
        ov = cl.get("/api/ai-bots/overview").get_json()
        ob = {b["key"]: b for b in ov.get("bots") or []}
        oss = (ob.get("intraday_scalp") or {}).get("scalp_status") or {}
        dfields = {"market", "day", "session", "session_label", "trades_today", "max_trades", "reg_trades_today", "reg_max_trades",
                   "ext_trades_today", "ext_max_trades", "open_positions", "daily_pnl_pct",
                   "kill_switch_pct", "kill_switch_active"}
        omk = oss.get("markets") or {}
        check(set(omk) == {"KR", "US"} and all(dfields <= set(omk[m]) for m in omk) and dfields <= set(oss)
              and oss["kill_switch_pct"] == -2.5, f"overview scalp_status 시장별 일일 필드 {[sorted(dfields - set(omk.get(m, {}))) for m in ('KR', 'US')]}")
        check(not any(x in oss or any(x in v for v in omk.values()) for x in ("watchlist", "session_stats", "catalyst_stats")),
              "overview scalp_status 는 가벼운 요약 (감시 목록 · 통계 없음)")
        check(all("scalp_status" not in b for k_, b in ob.items() if k_ != "intraday_scalp"), "overview 다른 봇엔 scalp_status 없음")
        check(all(omk[m]["max_trades"] == 30 and omk[m]["reg_max_trades"] == 20 and omk[m]["ext_max_trades"] == 10
                  and omk[m]["trades_today"] == omk[m]["reg_trades_today"] + omk[m]["ext_trades_today"] for m in ("KR", "US")),
              "overview markets.KR/US 한도 30 = 정규 20 + 시간외 10 · 오늘 수 = 정규 + 시간외")
        full = (d.get("scalp_status") or {}).get("markets") or {}
        same = all(omk[m][f] == full[m][f] for m in ("KR", "US") if m in full
                   for f in ("daily_pnl_pct", "trades_today", "reg_trades_today", "ext_trades_today", "open_positions", "kill_switch_active", "session"))
        check(same and set(full) == set(omk), "overview 일일 손익 = 상세 scalp_status.markets 와 같은 값")
        # 레이더 항목: 정규장 과매도 회귀 라벨 + 최신 틱 기준 근접도 (status 는 DB · 메모리만)
        n_ = datetime(2026, 12, 7, 11, 0, tzinfo=IB.KST)
        SC._STATE["KR"] = {"items": [{"ticker": "ZZSR.KS", "name": "R", "kind": "reversion", "near": "REG_VWAP_SURGE",
                                      "mins_open": 120, "ind": {"vwap": 100.0, "rvol5": 2.0, "last": 99.0}}]}
        IB.push_tick("KR", "ZZSR.KS", 100.4, 10, ts=n_.timestamp())
        w = (SC.status(now=n_)["watchlist"] or [{}])[0]
        check(w.get("track_label") == "과매도 회귀" and w.get("track") == "REG_VWAP_SURGE", f"레이더 라벨 과매도 회귀 · 트랙 키 유지 {w}")
        check(w.get("near") == "VWAP +0.4% · 5m 2.0x" and w.get("why") == w.get("near"), f"레이더 근접도 = 최신 틱 기준 {w.get('near')}")
        # 한국 | 미국 토글용 markets (최상위는 대표 시장 그대로 하위 호환)
        SC._STATE["US"] = {"items": [{"ticker": "ZZSU", "name": "U", "kind": "momentum", "near": "EXT_CATALYST", "ind": None}],
                           "built_at": "x-us", "last_tick": "t-us"}
        st2 = SC.status(now=n_)
        mk = st2.get("markets") or {}
        fields = {"session", "session_label", "session_type", "trades_today", "max_trades", "open_positions", "daily_pnl_pct",
                  "kill_switch_pct", "kill_switch_active", "eod_time_kst", "watchlist", "watch_built_at", "last_tick"}
        check(set(mk) == {"KR", "US"} and all(fields <= set(mk[m]) for m in mk), f"markets KR · US 필드 {[sorted(fields - set(mk.get(m, {}))) for m in ('KR', 'US')]}")
        check(st2["market"] == "KR" and st2["watchlist"] == mk["KR"]["watchlist"] and st2["session"] == mk["KR"]["session"]
              and "session_stats" in st2, "최상위 = 대표 시장(KR) 하위 호환")
        us_open = IB.session_of("US", n_) != "closed"
        check(mk["US"]["market"] == "US" and mk["US"]["watch_built_at"] == "x-us"
              and len(mk["US"]["watchlist"]) == (1 if us_open else 0) and all(len(mk[m]["watchlist"]) <= 15 for m in mk),
              f"미국 상태 · 감시 목록 분리 (US 세션 {mk['US']['session']})")
        check(mk["KR"]["max_trades"] == 30 and mk["US"]["reg_max_trades"] == 20 and mk["US"]["eod_time_kst"] and mk["KR"]["eod_time_kst"] == "19:50", "시장별 한도 · 마감 시각")
    finally:
        BT.sync = saved_sync
        SC._STATE.clear()
        cleanup()

print(f"\n{passed} passed, {failed} failed")
print("ALL PASS" if not failed else "SOME FAILED")


def test_all_checks_passed():
    """pytest 용: 위 검사는 import 때 실행된다. 하나라도 실패하면 여기서 실패."""
    assert failed == 0, f"{failed} checks failed (위 ✗ 출력 참고)"


if __name__ == "__main__":
    sys.exit(1 if failed else 0)
