"""종목 상세 '중장기 추세' 모드(trend_long_plan · 돈치안 지표 · 거래량 배수 · v2 필드) 단위 테스트 (네트워크 없음).

  봇(trend_long) 자체는 v2 PR 3 에서 '중장기 주도주'(B2)로 교체 — 봇 규칙 검사는 tests/test_bot_v2_pr3.py.
실행:  python tests/test_bot_trend_long.py      (저장소 루트에서 · pytest 도 가능)
"""
import json
import os
import socket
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


class NoNetwork:
    def __enter__(self):
        self.calls, self._orig = [], socket.socket.connect

        def deny(sock, addr, _self=self):
            _self.calls.append(addr)
            raise OSError("network disabled in test")
        socket.socket.connect = deny
        return self

    def __exit__(self, *a):
        socket.socket.connect = self._orig


import app as A
import bots.bot_engine as BE
import bots.bot_risk as R
from analysis import ai_analysis as AA
from analysis.indicators import add_all_indicators

# v2 PR 3: 📈 trend_long 봇은 '중장기 주도주'(B2, RS 순위)로 교체 — 돈치안 55/20 봇 진입 · 청산 · 배치 검사는
# tests/test_bot_v2_pr3.py 로 옮겼다. 아래는 종목 상세 trend_long_plan · 돈치안 지표(화면용, 그대로 유지) 검사.

AS_OF = date(2026, 11, 19)


def make_df(breakout=True, vol=2.0, n=120):
    c = np.r_[np.linspace(90, 100, n - 1), 106.0 if breakout else 99.0]
    v = np.r_[np.full(n - 1, 1e6), 1e6 * vol]
    return pd.DataFrame({"Open": c * 0.995, "High": np.r_[c[:-1] * 1.01, c[-1] * 1.005], "Low": c * 0.99, "Close": c, "Volume": v},
                        index=pd.bdate_range(end=AS_OF, periods=n))


# ── 4) 종목 상세 trend_long_plan · 지표 ─────────────────────────────────────────────
c = np.r_[np.linspace(100, 120, 99), 125.0]
dfi = add_all_indicators(pd.DataFrame({"Open": c, "High": c * 1.01, "Low": c * 0.99, "Close": c, "Volume": np.r_[np.full(99, 1e6), 2e6]},
                                      index=pd.bdate_range("2026-01-01", periods=100)))
check(abs(dfi["DC55_high"].iloc[-1] - dfi["High"].iloc[-56:-1].max()) < 1e-9 and abs(dfi["DC20_low"].iloc[-1] - dfi["Low"].iloc[-21:-1].min()) < 1e-9,
      "indicators: DC55_high = 직전 55일 고가 · DC20_low = 직전 20일 저가 (오늘 제외)")
res = AA.analyze_signals(dfi, {"currency": "USD"})
tp = res.get("trend_long_plan") or {}
check(tp.get("signal_state") == "breakout" and abs(tp["high55"] - dfi["DC55_high"].iloc[-1]) < 1e-3 and abs(tp["vol_ratio"] - 2.0) < 1e-6
      and abs(tp["stop_7pct"] - 125 * 0.93) < 1e-6 and tp["index_above_ma20"] is None and tp["entry_ready"] is False,
      f"analyze_signals trend_long_plan: 돌파 · 거래량 2.0배 · 손절 -7% (지수 필터는 API 가 채움) {tp.get('signal_state')}")
p = AA.trend_long_plan(100, 102, 90, 1.5, True, "KRW")
check(p["signal_state"] == "near" and p["dist_high55_pct"] == 2.0 and p["dist_low20_pct"] == -10.0 and p["stop_7pct"] == 93.0,
      "55일 고점 3% 이내 → near · 거리 % · 손절가")
check(AA.trend_long_plan(100, 110, 90, 1.5, True)["signal_state"] == "holding", "20일 저점 위 · 고점과 거리 있음 → holding")
check(AA.trend_long_plan(85, 110, 90, 1.5, True)["signal_state"] == "below", "20일 저점 아래 → below")
check(AA.trend_long_plan(111, 110, 90, 1.5, True)["entry_ready"] and not AA.trend_long_plan(111, 110, 90, 1.2, True)["entry_ready"]
      and not AA.trend_long_plan(111, 110, 90, 1.5, False)["entry_ready"], "진입 조건 충족 = 돌파 + 거래량 1.2배 초과 + 지수 20일선 위")
r2 = dict(res)
AA.apply_live_price(r2, 118.0)
check(r2["trend_long_plan"]["signal_state"] in ("near", "holding") and r2["trend_long_plan"]["price"] == 118.0,
      "화면 상단 실시간가로 다시 계산")

# ── 5) 거래량 배수: 마지막 봉 거래량 0(개장 전 빈 당일 봉) → 직전 완료 거래일 기준 ─────────────
vidx = pd.bdate_range("2026-01-01", periods=30)
vol = pd.DataFrame({"Volume": np.r_[np.full(28, 1e6), 1.5e6, 0.0]}, index=vidx)
r0, prev0 = AA.tl_vol_ratio(vol)
check(abs(r0 - 1.5) < 1e-9 and prev0 is True, f"마지막 봉 거래량 0 → 직전 거래일 1.5배 (폴백 {prev0})")
vol2 = pd.DataFrame({"Volume": np.r_[np.full(29, 1e6), 2e6]}, index=vidx)
r1, prev1 = AA.tl_vol_ratio(vol2)
check(abs(r1 - 2.0) < 1e-9 and prev1 is False, "마지막 봉 거래량 정상 → 그대로 2.0배")
volp = pd.DataFrame({"Volume": np.r_[np.full(28, 200e6), 260e6, 913e3]}, index=vidx)
rp_, pp_ = AA.tl_vol_ratio(volp)
check(abs(rp_ - 1.3) < 1e-9 and pp_ is True, f"장전 소량 봉(913K vs 평균 200M, 5% 미만) → 직전 거래일 {rp_:.2f}배 (0.0배 아님)")
volq = pd.DataFrame({"Volume": np.r_[np.full(29, 1e6), 6e4]}, index=vidx)
check(AA.tl_vol_ratio(volq) == (0.06, False) or abs(AA.tl_vol_ratio(volq)[0] - 0.06) < 1e-9 and AA.tl_vol_ratio(volq)[1] is False,
      "평균의 5% 이상(0.06배)은 마지막 봉 그대로")
vol3 = pd.DataFrame({"Volume": np.r_[np.full(28, 1e6), np.nan, 0.0]}, index=vidx)
check(AA.tl_vol_ratio(vol3) == (None, False), "직전 거래일도 비어 있으면 None (0.0배로 표시하지 않음)")
c2 = np.r_[np.linspace(100, 120, 99), 125.0]
d2 = add_all_indicators(pd.DataFrame({"Open": c2, "High": c2 * 1.01, "Low": c2 * 0.99, "Close": c2,
                                      "Volume": np.r_[np.full(98, 1e6), 1.8e6, 0.0]}, index=pd.bdate_range("2026-01-01", periods=100)))
tp2 = AA.analyze_signals(d2, {"currency": "USD"}).get("trend_long_plan") or {}
check(abs((tp2.get("vol_ratio") or 0) - 1.8) < 1e-6 and tp2.get("vol_prev_day") is True,
      f"analyze_signals: 빈 당일 봉이면 trend_long_plan.vol_ratio = 직전 거래일 {tp2.get('vol_ratio')}배")
r3 = dict(tp2=None)
res3 = {"trend_long_plan": tp2}
AA.apply_live_price(res3, 126.0)
check(res3["trend_long_plan"]["vol_prev_day"] is True and res3["trend_long_plan"]["vol_ratio"] == tp2["vol_ratio"],
      "실시간가 재계산에도 폴백 표시 유지")

# ── 6) 공통 volume_bar: 종목 상세 '거래량 (평균 대비)'도 같은 폴백 ───────────────────────────
vb = AA.volume_bar(volp)
check(vb and vb["prev_day"] is True and vb["volume"] == 260e6 and abs(vb["avg"] - 200e6) < 1 and abs(vb["ratio"] - 1.3) < 1e-9,
      f"volume_bar: 장전 913K 봉 → 직전 거래일 거래량 260M / 평균 200M (주요 지표 {vb['volume'] / vb['avg'] * 100:.0f}%)")
vb2 = AA.volume_bar(vol2)
check(vb2 and vb2["prev_day"] is False and vb2["volume"] == 2e6, "정상 봉이면 마지막 봉 그대로")
check(AA.volume_bar(vol3) is None, "직전 거래일도 비면 None (화면 '—')")

# ── 5) v2 trend_long_plan 필드 · 배너 상태 · apply_live_price 재계산 ─────────────────
v2p = AA.trend_long_plan(100, 110, 90, 1.5, True, "KRW", high20=98, ma20=97, ma50=95, rs_score=22.4, rs_rank=4, rs_pct=1.2,
                         ret60=30, ret20=10, index_above_ma120=True, ma120_dist_pct=5.5, index_name="KOSPI")
check(v2p["high20"] == 98 and v2p["ma20"] == 97 and v2p["ma50"] == 95 and v2p["rs_rank"] == 4 and v2p["rs_pct"] == 1.2 and v2p["rs_score"] == 22.4,
      "v2 필드: high20 · ma20 · ma50 · rs_rank · rs_pct · rs_score")
check("trail_trigger_pct" not in v2p and "trail_stop_pct" not in v2p, "매도선은 50일선 하나 — 트레일링 필드 없음")
check(v2p["index_above_ma120"] is True and v2p["ma120_dist_pct"] == 5.5 and v2p["index_name"] == "KOSPI", "v2 국면 120일선")
check(v2p["dist_high20_pct"] == -2.0 and v2p["dist_ma50_pct"] == -5.0 and v2p["breakout20"] is True, "v2 거리 % · breakout20")
check(v2p["high55"] == 110 and v2p["low20"] == 90 and v2p["signal_state"] == "holding", "호환: high55 · low20 · signal_state 유지")
check(v2p["v2_state"] == "b2_top", "rank 4 → b2_top")
S = AA.tl_v2_state
check(S(100, 98, 95, 4, 1, False) == "regime_off", "지수 120일선 아래 → regime_off")
check(S(94, 98, 95, 4, 1, True) == S(94, 98, 95, 4, 1, False) == "below_ma50", "종가 < 50일선 → below_ma50 (지수 국면보다 먼저)")
check(S(95, 98, 95, 4, 1, True) == "b2_top" and S(94, 98, None, 4, 1, True) == "b2_top", "50일선과 같거나 50일선이 없으면 below 아님")
check(S(100, 98, 95, 6, 1, True) == "b2_top" and S(100, 98, 95, 7, 1, True) == "b2_buffer", "경계: 6위 b2_top · 7위 b2_buffer")
check(S(100, 98, 95, 15, 1, True) == "b2_buffer" and S(100, 98, 95, 16, 15.0, True) == "b4", "경계: 15위 버퍼 · 16위 + 돌파 + 15% → b4")
check(S(100, 98, 95, 16, 15.1, True) == "none" and S(98, 98, 95, None, 1, True) == "near", "RS 15.1% → none · 돌파 전(=고가) → near")
check(S(100, 98, 95, None, None, None) == "none", "RS · 국면 모름 → none (차단 안 함)")
r5 = {"trend_long_plan": v2p}
AA.apply_live_price(r5, 90.0)
t5 = r5["trend_long_plan"]
check(t5["price"] == 90.0 and t5["dist_high20_pct"] == round((98 / 90 - 1) * 100, 2) and t5["dist_ma50_pct"] == round((95 / 90 - 1) * 100, 2)
      and t5["breakout20"] is False and t5["v2_state"] == "below_ma50" and t5["rs_rank"] == 4 and t5["index_above_ma120"] is True,
      "apply_live_price: 실시간가로 20일 고가 · 50일선 거리 재계산, RS · 국면 유지")
check(AA.trend_long_plan(100, None, None, 1.5, high20=98, ma20=95) is not None, "55/20 없어도 20일 고가 · 20일선만으로 계산")
vi = AA.tl_v2_inputs(make_df(breakout=True))
check(vi.get("high20") and vi.get("ma20") and vi.get("ma50") and vi.get("rs_score") is not None, f"tl_v2_inputs: 일봉 → high20 · ma20 · ma50 · rs_score {vi}")
import screening.trends_scanner as _TS
_cl = make_df(breakout=True)["Close"]
check(abs(vi["rs_score"] - _TS.rs_score_of(_cl)) < 0.05, "RS 점수 식 = 스캐너 rs_score_of (0.6×60일 + 0.4×20일)")
tpa = res.get("trend_long_plan") or {}
check("high20" in tpa and "rs_score" in tpa and "v2_state" in tpa, "analyze_signals 응답에 v2 필드")
import app as _A2
check(int(_A2._ANALYZE_VER[1:]) >= 20, f"분석 캐시 버전 {_A2._ANALYZE_VER} ≥ v20 (50일선 필드 없는 옛 응답 재사용 안 함)")

print(f"\n{passed} passed, {failed} failed")
print("ALL PASS" if not failed else "SOME FAILED")


def test_all_checks_passed():
    """pytest 용: 위 검사는 import 때 실행된다. 하나라도 실패하면 여기서 실패."""
    assert failed == 0, f"{failed} checks failed (위 ✗ 출력 참고)"


if __name__ == "__main__":
    sys.exit(1 if failed else 0)
