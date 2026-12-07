"""균형형 스윙 20일선 추세 청산 · 종목 상세 '20일선 추세 보유 기준' 단위 테스트 (네트워크 없음).

  1) 균형형: 고정 손절 -5% (장중 · 일봉), +15% 이상 수익에도 20일선 위면 보유, 종가 < MA20 → MA20_EXIT('20일선 이탈'),
     진입 당일은 20일선 판정 안 함, 최대 60거래일
  2) 공격형 · 안정형 · 기준선 정량 청산 규칙 미변경 (파라미터 · 목표 익절 · 트레일링 · 기간)
  3) 종목 상세 ma20_guide 페이로드 · 원화/달러 표기 · 실시간가 재계산
로컬 DB 에 'ZZT' 시험 신호를 넣으면 끝나고 지운다.
실행:  python tests/test_balanced_ma20_exit.py      (저장소 루트에서 · pytest 도 가능)
"""
import os
import sys
from datetime import date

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


import app as A
import bots.bot_engine as BE
from analysis import ai_analysis as AA
from analysis.indicators import add_all_indicators

with A.app.app_context():
    ST = {**{s["key"]: s for s in BE.RETIRED_STRATEGIES}, **{s["key"]: s for s in BE.load_strategies()}}   # 은퇴한 안정형은 기본값으로 (파라미터 회귀 확인용)
bs, ag, cv, bq = ST["balanced_swing"], ST["aggressive_momentum"], ST["conservative_value"], ST["baseline_quant"]


class Sig:
    def __init__(self, fill, stop, target, filled_date, evidence=None):
        self.fill_price, self.stop_price, self.target_price = fill, stop, target
        self.filled_date, self.peak_price, self.holding_days = filled_date, fill, 0
        self.status, self.status_reason, self.exit_price, self.exit_date, self.pnl_pct = "ACTIVE", None, None, None, None
        self.evidence_json = evidence


def bars(closes, start="2026-06-01", spread=0.01):
    c = np.asarray(closes, dtype=float)
    idx = pd.bdate_range(start, periods=len(c))
    return pd.DataFrame({"Open": c, "High": c * (1 + spread), "Low": c * (1 - spread), "Close": c, "Volume": 1e6}, index=idx)


def run(st, df, fill_i, stop, target):
    """df 의 fill_i 번째 봉 시가 체결 → track_signals 와 같은 방식(MA20 시리즈 · 진입일부터 재계산)으로 진행."""
    s = Sig(float(df["Open"].iloc[fill_i]), stop, target, df.index[fill_i].date())
    ex = st["params"]["exit"]
    ma20 = df["Close"].rolling(20).mean() if BE.ma20_mode(ex) else None
    BE._advance_active(s, df[df.index.date >= s.filled_date], st, st["params"].get("fee_pct", 0.15), ma20=ma20)
    return s


# ── 0) 파라미터 ──────────────────────────────────────────────────────────────────
exb = bs["params"]["exit"]
check(BE.ma20_mode(exb) and exb["ma20_stop_pct"] == 5.0 and exb["ma20_max_days"] == 60, "균형형: 20일선 모드 · 손절 5% · 최대 60거래일")
check(not any(BE.ma20_mode(s["params"]["exit"]) for s in (ag, cv, bq)), "공격형 · 안정형 · 기준선 정량: 20일선 모드 아님")
check(not any(k in bq["params"]["exit"] for k in BE.MA20_EXIT_KEYS), "기준선 정량 파라미터에 20일선 청산 키 없음 (균형형 복사에서 제외)")
check(bq["params"]["exit"] == {k: v for k, v in exb.items() if k not in BE.MA20_EXIT_KEYS},
      "기준선 정량 청산 = 균형형의 기존(20일선 이전) 청산 그대로")
check(ag["params"]["exit"] == {"stop_pct": 4.0, "stop_atr_mult": 1.5, "target_pct_min": 8.0, "target_pct_max": 12.0, "rr_min": 1.8,
                               "trail_trigger_pct": 6.0, "trail_pct": 3.0, "time_stop_days": 10}, "공격형 청산 파라미터 미변경")
check(cv["params"]["exit"] == {"stop_pct": 10.0, "target_pct_min": 15.0, "target_pct_max": 25.0, "rr_min": 1.5, "time_stop_days": 60},
      "안정형 청산 파라미터 미변경")

# ── 1) 균형형 손절 · 보유 · 20일선 이탈 ──────────────────────────────────────────────
x = dict(close=100.0, atr=3.0, low20=90.0, high60=130.0)
e, stop, target, rr, rej = BE.plan_levels(bs, "breakout", x, {})
check(abs(stop - 95.0) < 1e-9, f"균형형 신규 신호 손절 = 진입가 -5% ({stop:.2f})")
e2, stop2, *_ = BE.plan_levels(bq, "breakout", x, {})
check(abs(stop2 - 94.0) < 1e-9 or 93.0 <= stop2 <= 94.0, f"기준선 정량 손절은 기존 6~7% 규칙 그대로 ({stop2:.2f})")

s = Sig(100.0, 95.0, 110.0, date(2026, 6, 1))
check(BE._bar_exit(s, exb, 99.0, 101.0, 94.5, False) == ("STOP_LOSS", 95.0), "장중 저가 ≤ 손절가 → -5% 손절 (5분 체크 · 일봉 공통)")
check(BE._bar_exit(s, exb, 93.0, 96.0, 92.0, False) == ("STOP_LOSS", 93.0), "갭 하락 시가 ≤ 손절가 → 시가 손절")
check(BE._bar_exit(s, exb, 112.0, 125.0, 111.0, False) == (None, None), "목표가(110) 위 +25% 고가여도 익절 없음 (익절 상한 제거)")
s.peak_price = 130.0
check(BE._bar_exit(s, exb, 118.0, 119.0, 117.0, False) == (None, None), "+30% 고점 뒤 -10% 되밀려도 단기 트레일링 없음")

# 30일 오르며 MA20 위 유지 (+15% 이상) → 보유
up = bars(list(np.linspace(80, 100, 25)) + list(np.linspace(101, 120, 30)))
r = run(bs, up, 25, 101 * 0.95, 101 * 1.10)
check(r.status == "ACTIVE" and up["Close"].iloc[-1] / r.fill_price - 1 > 0.15, f"+{(up['Close'].iloc[-1] / r.fill_price - 1) * 100:.0f}% · 20일선 위 → 보유 유지")
rb = run(bq, up, 25, 101 * 0.94, 101 * 1.10)
check(rb.status in ("TARGET_HIT", "TRAILING_STOP"), f"같은 흐름에서 기준선 정량은 기존대로 익절/트레일링 ({rb.status})")

# 상승 뒤 종가가 MA20 아래로 → MA20_EXIT (종가 청산 · 사유)
path = list(np.linspace(80, 100, 25)) + list(np.linspace(101, 118, 15)) + [117, 115, 112, 108, 104, 100]
dn = bars(path)
r = run(bs, dn, 25, 101 * 0.95, 200)
ma = dn["Close"].rolling(20).mean()
first_below = next(i for i in range(26, len(dn)) if dn["Close"].iloc[i] < ma.iloc[i])
check(r.status == "MA20_EXIT" and r.exit_date == dn.index[first_below].date() and abs(r.exit_price - dn["Close"].iloc[first_below]) < 1e-9,
      f"종가 < MA20 첫날 종가로 '20일선 이탈' 청산 ({r.exit_date}, {r.exit_price:.2f}, 손익 {r.pnl_pct}%)")
check((r.status_reason or "").startswith("20일선 이탈 청산"), f"매도 사유: {r.status_reason}")

# 진입 당일 종가가 MA20 아래여도 청산 안 함, 다음 날도 아래면 청산
d0 = bars(list(np.linspace(100, 110, 25)) + [104, 103.5])
r = run(bs, d0, 25, 104 * 0.95, 200)
ma0 = d0["Close"].rolling(20).mean()
check(d0["Close"].iloc[25] < ma0.iloc[25] and r.status == "MA20_EXIT" and r.exit_date == d0.index[26].date(),
      "진입 당일(종가 < MA20)은 판정하지 않고 1거래일 경과 후 청산")
r1 = run(bs, d0.iloc[:26], 25, 104 * 0.95, 200)
check(r1.status == "ACTIVE", "진입 당일만 있을 때는 보유 유지")

# 최대 60거래일
long_up = bars(list(np.linspace(60, 100, 25)) + list(np.linspace(100.5, 160, 70)), spread=0.002)
r = run(bs, long_up, 25, 100.5 * 0.95, 1e9)
check(r.status == "TIME_STOP" and r.holding_days == 60, f"계속 20일선 위면 60거래일째 기간 청산 (보유 {r.holding_days}일)")

# ── 2) 다른 봇 규칙 미변경 ──────────────────────────────────────────────────────────
s = Sig(100.0, 96.0, 110.0, date(2026, 6, 1))
check(BE._bar_exit(s, ag["params"]["exit"], 101, 111, 100, False) == ("TARGET_HIT", 110.0), "공격형: 목표가 익절 그대로")
s.peak_price = 107.0
check(BE._bar_exit(s, ag["params"]["exit"], 104, 105, 103.5, False)[0] == "TRAILING_STOP", "공격형: +6% 후 -3% 트레일링 그대로")
s = Sig(100.0, 90.0, 120.0, date(2026, 6, 1))
check(BE._bar_exit(s, cv["params"]["exit"], 101, 121, 100, False) == ("TARGET_HIT", 120.0), "안정형: 목표가 익절 그대로")
s = Sig(100.0, 94.0, 110.0, date(2026, 6, 1))
check(BE._bar_exit(s, bq["params"]["exit"], 101, 111, 100, False) == ("TARGET_HIT", 110.0), "기준선 정량: 목표가 익절 그대로")
flat = bars([100.0] * 25 + [101, 100.5] + [100.8] * 30, spread=0.001)
r = run(bq, flat, 25, 94.0, 130.0)
check(r.status == "TIME_STOP" and r.holding_days == 25, f"기준선 정량: 기존 최대 25거래일 ({r.holding_days})")
r = run(ag, flat, 25, 96.0, 112.0)
check(r.status == "TIME_STOP" and r.holding_days == 10, f"공격형: 기존 최대 10거래일 ({r.holding_days})")

# ── 3) track_signals 통합 (DB, 커밋 없음) ────────────────────────────────────────────
S = A.AiSignal
with A.app.app_context():
    try:
        S.query.filter(S.ticker.like("ZZT%")).delete(synchronize_session=False)
        sd = dn.index[24].date()
        for key, t in (("balanced_swing", "ZZTB1"), ("baseline_quant", "ZZTQ1")):
            A.db.session.add(S(strategy_key=key, ticker=t, name=t, market="US", side="BUY", signal_date=sd, price_at_signal=100.0,
                               entry_price=100.0, target_price=200.0, stop_price=101 * (0.95 if key == "balanced_swing" else 0.94),
                               rr=2.0, status="ACTIVE", fill_price=float(dn["Open"].iloc[25]), filled_date=dn.index[25].date()))
        A.db.session.flush()
        BE.track_signals("US", {"ZZTB1": dn, "ZZTQ1": dn}, BE.load_strategies(), commit=False)
        b1 = S.query.filter_by(ticker="ZZTB1").first()
        q1 = S.query.filter_by(ticker="ZZTQ1").first()
        check(b1.status == "MA20_EXIT" and b1.status_reason.startswith("20일선 이탈"), f"배치 추적: 균형형 → {b1.status}")
        check(q1.status != "MA20_EXIT", f"배치 추적: 같은 시세에서 기준선 정량은 20일선 청산 없음 ({q1.status})")
        check("MA20_EXIT" in BE.FINAL_STATUSES and "MA20_EXIT" in A.bot_trader.FINAL, "청산 상태 목록(봇 계좌 매도 파이프라인)에 MA20_EXIT")
    finally:
        A.db.session.rollback()
        S.query.filter(S.ticker.like("ZZT%")).delete(synchronize_session=False)
        A.db.session.commit()

    with A.app.test_client() as c:
        ov = c.get("/api/ai-bots/overview").get_json() or {}
    sm = {b["key"]: b["summary"] for b in ov.get("bots", [])}
    check(sm.get("balanced_swing", {}).get("exit") == "손절 -5% · 익절 상한 없음 · 종가 20일선 이탈 시 청산 (최대 60거래일)",
          f"/api/ai-bots/overview 균형형 청산 문구: {sm.get('balanced_swing', {}).get('exit')}")
    check("트레일링" in sm.get("baseline_quant", {}).get("exit", "") and "20일선 이탈 시" not in sm.get("baseline_quant", {}).get("exit", ""),
          "기준선 정량 청산 문구는 기존 그대로")

# ── 4) 종목 상세 ma20_guide ─────────────────────────────────────────────────────────
g = AA.ma20_guide(195300, 182450.6, "KRW")
check(g["above"] and g["text"] == "추세 보유 기준: 20일선 182,451원 (현재가 대비 -6.6%) 종가 이탈 시 청산", f"원화 · 20일선 위: {g['text']}")
g = AA.ma20_guide(180000, 189000, "KRW")
check(not g["above"] and g["text"] == "20일선 189,000원 (+5.0%) 하회 중 · 추세 회복 확인 필요", f"원화 · 20일선 아래: {g['text']}")
g = AA.ma20_guide(228.4, 220.15, "USD")
check(g["text"] == "추세 보유 기준: 20일선 $220.15 (현재가 대비 -3.6%) 종가 이탈 시 청산", f"달러 · 위: {g['text']}")
g = AA.ma20_guide(210.0, 220.15, "USD")
check(g["text"] == "20일선 $220.15 (+4.8%) 하회 중 · 추세 회복 확인 필요", f"달러 · 아래: {g['text']}")
check(not AA.ma20_guide(100, 100, "USD")["above"] and AA.ma20_guide(None, 100, "USD") is None, "같으면 '하회 중' · 값 없으면 None")

df = add_all_indicators(bars(list(np.linspace(100, 130, 300)), start="2025-01-01"))
res = AA.analyze_signals(df, {"currency": "USD"})
mg = res.get("ma20_guide") or {}
check(abs(mg.get("ma20", 0) - float(df["Close"].rolling(20).mean().iloc[-1])) < 1e-3 and mg.get("above") and mg["text"].startswith("추세 보유 기준"),
      f"analyze_signals 응답 ma20_guide (indicators MA20 재사용): {mg.get('text')}")
AA.apply_live_price(res, mg["ma20"] * 0.98)
check(res["ma20_guide"]["above"] is False and "하회 중" in res["ma20_guide"]["text"], "화면 상단 실시간가로 다시 계산 (20일선 아래로 내려가면 '하회 중')")

print(f"\n{passed} passed, {failed} failed")
print("ALL PASS" if not failed else "SOME FAILED")


def test_all_checks_passed():
    """pytest 용: 위 검사는 import 때 실행된다. 하나라도 실패하면 여기서 실패."""
    assert failed == 0, f"{failed} checks failed (위 ✗ 출력 참고)"


if __name__ == "__main__":
    sys.exit(1 if failed else 0)
