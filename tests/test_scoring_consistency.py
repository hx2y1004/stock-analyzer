"""종목 상세 '종합 분석 판단' 카드 · 기술/종합 점수 일관성 단위 테스트 (네트워크 · DB 없음).

다루는 것
  1) 목표가 = 위쪽 실제 저항선(20·60일 고점 · 52주 고점 · BB 상단 · 애널리스트 목표가), 신고가 구간만 ATR 폴백
  2) 손익비 한 식(rr_ratio) — 카드 risk_reward_ratio = price_plan.rr_entry, 1.5 미만이면 avoid
  3) diff_pct = (현재가 - 진입 추천가) / 현재가 × 100 · 카드 % 기준(진입 추천가) 일관성
  4) RSI · BB 과매수 -10 / 과매도 +10 대칭, 강한 상승 + BB 상단 → 축 50, MACD 교차 감쇠 15 · 11 · 8 · 5
  5) combine_scores 는 Quality·Value·Growth 평균만 (Momentum 제외), FCF Yield 점수 단조성
실행:  python tests/test_scoring_consistency.py      (저장소 루트에서 · pytest 도 가능)
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np
import pandas as pd

from analysis import ai_analysis as AA
from analysis.advanced import _yield_band
from analysis.indicators import add_all_indicators

passed = failed = 0


def check(cond, msg):
    global passed, failed
    if cond:
        passed += 1
        print("✓", msg)
    else:
        failed += 1
        print("✗", msg)


def make_df(closes, hi=1.005, lo=0.98, vol=1_000_000):
    c = np.asarray(closes, dtype=float)
    idx = pd.bdate_range("2025-01-01", periods=len(c))
    df = pd.DataFrame({"Open": c * 0.997, "High": c * hi, "Low": c * lo, "Close": c,
                       "Volume": np.full(len(c), vol, dtype=float)}, index=idx)
    return add_all_indicators(df)


def run(df, info=None):
    return AA.analyze_signals(df, info or {"currency": "USD"})


def axes(res):
    return [d.get("axis") for d in res["details"][:6]]      # MA · BB · 일목 · RSI · MACD · 수급


def force_last(df, **cols):
    df = df.copy()
    for k, v in cols.items():
        df.loc[df.index[-1], k] = v
    return df


# ── 1) 저항선 목표가 · 신고가 폴백 · 손익비 회피 ─────────────────────────
rising = make_df(100 * (1.003 ** np.arange(300)))              # 꾸준한 상승 → 마지막 봉이 52주 고점
r = run(rising)
close, atr = r["analysis_price"], r["atr"]
levels = AA.resistance_levels(rising, bb_upper=float(rising["BB_upper"].iloc[-1]))
check(all(v < close + atr * AA.RES_MIN_GAP_ATR for v, _ in levels),
      "상승 시계열: 모든 저항선이 현재가 + 0.5 ATR 아래 (신고가 구간)")
check(r["trade_recommendation"] in ("strong", "neutral", "avoid") and r["target_price"] is not None
      and (r["target_basis"] or "").startswith("ATR×"),
      f"신고가 구간 → ATR 폴백 목표 ({r['target_basis']})")
mult = 4 if r["trend_score"] >= 60 else 3
check(abs(r["target_price"] - round(close + atr * mult, 2)) < 0.02, f"폴백 목표 = 현재가 + ATR×{mult}")

# 애널리스트 목표가가 현재가 바로 위(+0.6 ATR) → 그것이 목표 → 손익비 부족이면 avoid
an = round(close + atr * 0.6, 2)
r2 = run(rising, {"currency": "USD", "targetMeanPrice": an})
check(r2["target_basis"] == "애널리스트 목표가" and abs(r2["target_price"] - an) < 0.01,
      "현재가 위 가장 가까운 저항 = 애널리스트 목표가 → 목표가로 채택")
rr2 = AA.rr_ratio(r2["entry_price"], r2["stop_loss"], r2["target_price"])
check(r2["risk_reward_ratio"] == rr2 and rr2 is not None and rr2 < AA.RR_MIN,
      f"손익비 = (목표 − 진입) / (진입 − 손절) = {rr2} < 1.5")
check(r2["trade_recommendation"] == "avoid" and r2["rr_avoid"] is True, "R:R < 1.5 → 진입 비추천(avoid) · rr_avoid 표시")
check(r2["price_plan"]["rr_entry"] == r2["risk_reward_ratio"], "가격 구간 맵 rr_entry = 카드 risk_reward_ratio (같은 식)")

# 0.5 ATR 안의 애널리스트 목표가는 '이미 맞닿은 고점' → 건너뛰고 폴백
r3 = run(rising, {"currency": "USD", "targetMeanPrice": round(close + atr * 0.2, 2)})
check((r3["target_basis"] or "").startswith("ATR×"), "현재가 + 0.5 ATR 안의 저항은 목표에서 제외")

# 고점(60일 안) 뒤 눌림 → 다시 오르는 중: 가장 가까운 위쪽 저항이 목표
c = list(100 * (1.004 ** np.arange(240)))
peak = c[-1]
c += list(peak * (1 - 0.006 * np.arange(1, 26)))               # 25일 하락
c += list(c[-1] * (1.004 ** np.arange(1, 16)))                 # 15일 반등
pull = make_df(c)
rp = run(pull)
lv = AA.resistance_levels(pull, bb_upper=float(pull["BB_upper"].iloc[-1]))
above = sorted(v for v, _ in lv if v >= rp["analysis_price"] + rp["atr"] * AA.RES_MIN_GAP_ATR)
if rp["target_price"] is not None:
    check(above and abs(rp["target_price"] - round(above[0], 2)) < 0.01 and not rp["target_basis"].startswith("ATR"),
          f"눌림 뒤 반등: 목표 = 가장 가까운 위 저항 ({rp['target_basis']} {rp['target_price']})")
    check(rp["risk_reward_ratio"] == AA.rr_ratio(rp["entry_price"], rp["stop_loss"], rp["target_price"])
          and (rp["risk_reward_ratio"] < AA.RR_MIN) == (rp["trade_recommendation"] == "avoid" and rp["rr_avoid"]),
          f"눌림 뒤 반등: R:R {rp['risk_reward_ratio']} 과 avoid 판정 일치")
else:
    check(False, "눌림 뒤 반등 시나리오에서 목표가가 계산되어야 함")

# pick_target · rr_ratio 단위
check(AA.pick_target(100, 2, [(103, "20일 고점"), (110, "52주 고점"), (100.5, "BB 상단")], 4) == (103.0, "20일 고점", False),
      "pick_target: +0.5 ATR 이상 중 가장 가까운 저항")
check(AA.pick_target(100, 2, [(95, "20일 고점"), (100.8, "BB 상단")], 4) == (108.0, "ATR×4 (신고가 구간)", True),
      "pick_target: 위 저항 없음 → 현재가 + ATR×4")
check(AA.rr_ratio(100, 95, 110) == 2.0 and AA.rr_ratio(100, 100, 110) is None and AA.rr_ratio(None, 1, 2) is None,
      "rr_ratio: 정상 · 손절 ≥ 진입 · 값 없음")

# ── 2) diff_pct · 카드 기준 일관성 ───────────────────────────────────
for name, res in (("상승", r), ("애널리스트", r2), ("눌림", rp)):
    e, cl = res["entry_price"], res["analysis_price"]
    if e is None:
        continue
    exp = round((cl - e) / cl * 100, 2)
    check(res["diff_pct"] == exp, f"[{name}] diff_pct = (현재가 − 진입) / 현재가 × 100 = {exp}")
    conf = "immediate" if exp < 0.5 else "wait" if exp < 2.0 else "patient"
    check(res["entry_confidence"] == conf, f"[{name}] entry_confidence({res['entry_confidence']}) 가 diff_pct 와 같은 값으로 판정")
    check(res["plan_ref"] == "entry"
          and res["target_pct"] == round((res["target_price"] / e - 1) * 100, 1)
          and res["stop_pct"] == round((res["stop_loss"] / e - 1) * 100, 1)
          and res["stop_distance_pct"] == round((e - res["stop_loss"]) / e * 100, 1),
          f"[{name}] 목표 · 손절 % · 손절 거리 모두 진입 추천가 기준")
check(rp["entry_price"] < rp["analysis_price"] and rp["diff_pct"] > 0.5,
      f"진입 추천가 < 현재가 → diff_pct {rp['diff_pct']}% (예전 화면 '풀백 대기 (0.0%)' 버그는 이 값을 쓰도록 수정)")

# 화면 상단 실시간가로 diff_pct · 진입 신뢰도 재계산 (진입 · 목표 · 손절 · R:R 은 그대로)
live = dict(rp)
before = {k: live[k] for k in ("entry_price", "target_price", "stop_loss", "risk_reward_ratio")}
AA.apply_live_price(live, rp["entry_price"] * 1.012)
check(live["diff_pct"] == round((rp["entry_price"] * 1.012 - rp["entry_price"]) / (rp["entry_price"] * 1.012) * 100, 2)
      and live["entry_confidence"] == "wait" and live["ref_price"] == round(rp["entry_price"] * 1.012, 4)
      and all(live[k] == v for k, v in before.items()),
      f"apply_live_price: 실시간가 기준 diff_pct {live['diff_pct']}% → wait, 진입·목표·손절·R:R 불변")
AA.apply_live_price(live, None)
check(live["ref_price"] == round(rp["entry_price"] * 1.012, 4), "apply_live_price: 값 없음 → 그대로")

# ── 3) 과매수 · 과매도 대칭, 강한 상승 + BB 상단 = 50, MACD 감쇠 ───────────
base = make_df(100 + 3 * np.sin(np.arange(300) / 9.0))          # 횡보
cl = float(base["Close"].iloc[-1])
weak = dict(MA5=cl * 1.0, MA20=cl * 1.01, MA60=cl * 1.02, MA120=cl * 1.03, ADX=12.0, PLUS_DI=15.0, MINUS_DI=20.0)
ob = run(force_last(base, RSI=76.0, BB_upper=cl * 0.995, BB_mid=cl * 0.97, BB_lower=cl * 0.945, **weak))
os_ = run(force_last(base, RSI=24.0, BB_upper=cl * 1.055, BB_mid=cl * 1.03, BB_lower=cl * 1.005, **weak))
a_ob, a_os = axes(ob), axes(os_)
check(a_ob[1] == 0.0 and a_os[1] == 100.0, f"BB 상단 돌파 축 {a_ob[1]} · 하단 이탈 축 {a_os[1]} (−10 / +10 대칭, 0~100 끝까지)")
check(a_ob[3] == 0.0 and a_os[3] == 100.0, f"RSI ≥ 70 축 {a_ob[3]} · RSI ≤ 30 축 {a_os[3]} (−10 / +10 대칭)")
check(not ob["strong_up"] and ob["overheat"], "약한 추세의 과매수 → strong_up 아님 · 과열 표시")

strong = dict(MA5=cl * 0.99, MA20=cl * 0.97, MA60=cl * 0.94, MA120=cl * 0.90, ADX=30.0, PLUS_DI=30.0, MINUS_DI=12.0)
su = run(force_last(base, RSI=76.0, BB_upper=cl * 0.995, BB_mid=cl * 0.97, BB_lower=cl * 0.945, **strong))
a_su = axes(su)
check(su["strong_up"] and a_su[1] == 50.0, f"강한 상승 + BB 상단 돌파 → BB 축 {a_su[1]} (예전 75 → 50)")
check(a_su[3] == 50.0 and "BB 상단 돌파" in su["overheat_reasons"], "강한 상승 + RSI 76 → RSI 축 50, 과열 경고만")
mid = run(force_last(base, RSI=55.0, BB_upper=cl * 1.04, BB_mid=cl, BB_lower=cl * 0.96, **weak))
check(25.0 <= axes(mid)[1] <= 75.0, f"밴드 안(가감점 0)은 위치로 25~75 유지 ({axes(mid)[1]})")


def with_macd(df, m, s):
    df = df.copy()
    n = len(m)
    df.loc[df.index[-n:], "MACD"] = m
    df.loc[df.index[-n:], "MACD_signal"] = s
    return df


sig = [0.0, 0.0, 0.0, 0.0, 0.0]
cases = {0: [-1, -1, -1, -1, 1], 1: [-1, -1, -1, 1, 1], 2: [-1, -1, 1, 1, 1], 3: [-1, 1, 1, 1, 1]}
exp_axis = {0: 100.0, 1: round(50 + 50 * 11 / 15, 1), 2: round(50 + 50 * 8 / 15, 1), 3: round(50 + 50 * 5 / 15, 1)}
for age, m in cases.items():
    d = with_macd(base, m, sig)
    if age < 3:
        check(AA.macd_cross_age(d) == (1, age), f"macd_cross_age: 골든크로스 {age}일 전 인식")
    ax = axes(run(d))[4]
    check(ax == exp_axis[age], f"골든크로스 {age}일 뒤 MACD 축 {ax} (가점 {(15, 11, 8, 5)[age]})")
    dd = with_macd(base, [-x for x in m], sig)
    axd = axes(run(dd))[4]
    check(axd == round(100 - exp_axis[age], 1), f"데드크로스 {age}일 뒤 MACD 축 {axd} (대칭)")
check(AA.macd_cross_age(with_macd(base, [-1, -1, -1, 1, -1], sig)) == (-1, 0), "골든 직후 다시 내려오면 가장 최근 교차(데드 0일) 기준")
check(AA.macd_cross_age(with_macd(base, [1, 1, 1, 1, 1], sig)) == (0, 0), "3일 안 교차 없음 → 일반 위·아래 ±5")

# ── 4) combine_scores = Q·V·G 평균 (Momentum 제외) · FCF Yield ─────────────
sc = {"factors": {"quality": {"score": 80}, "value": {"score": 60}, "growth": {"score": 70},
                  "momentum": {"score": 10}, "overall": {"score": 55, "grade": "C"}}}
comb, bd = AA.combine_scores({"value": 50}, sc)
check(bd["fund"]["score"] == 70 and comb == round(0.45 * (70 - 50) * 2), f"Q·V·G 평균 70 사용, Momentum 10 · overall 55 무시 → 종합 {comb}")
sc2 = {"factors": {"quality": {"score": 80}, "value": {"score": None}, "growth": {"score": 60}, "momentum": {"score": 99}}}
_, bd2 = AA.combine_scores({"value": 50}, sc2)
check(bd2["fund"]["score"] == 70 and bd2["fund"]["factors"] == ["quality", "growth"], "값 없는 팩터는 빼고 평균")
comb3, bd3 = AA.combine_scores({"value": 60}, {"factors": {"momentum": {"score": 90}}})
check(bd3["fund"] is None and comb3 == 20 and bd3["weights"]["tech"] == 1.0, "Q·V·G 모두 없으면 기술 100% (Momentum 만으로 펀더멘털 만들지 않음)")
for k in ("tech", "fund", "weights", "macro"):
    check(k in bd, f"score_breakdown 키 '{k}' 유지 (화면 하위 호환)")

fy = [_yield_band(v, [(0, 20), (1, 35), (3, 50), (5, 75), (7, 90), (10, 100)]) for v in (-3, 0, 0.5, 2, 4, 6, 8, 12)]
check(fy == sorted(fy) and fy[0] == 15 and fy[2] == 20 and fy[-1] == 100 and _yield_band(None, [(0, 20)]) is None,
      f"FCF Yield 점수 단조 증가 · 적자 15 < 0~1% 20 ({fy})")

# ── 5) 종합 판정 · 타이밍 배너 톤 (avoid_kind) ───────────────────────────
K = AA.avoid_kind
check(K("avoid", True, 40, "매수") == "pullback" and K("avoid", True, 30, "강한 매수") == "pullback",
      "매수 · 강한 매수 + 추세 ≥ 30 + R:R < 1.5 → 'pullback' (노란 '눌림목 대기')")
check(K("avoid", True, 29, "매수") == "avoid", "추세 < 30 이면 매수여도 빨간 '진입 비추천'")
check(all(K("avoid", True, 60, v) == "avoid" for v in ("중립 / 관망", "매도", "강한 매도")),
      "종합 판정 중립 · 매도 · 강한 매도 → 빨간 '진입 비추천'")
check(K("avoid", False, 60, "매수") == "avoid", "손익비가 아닌 이유의 avoid → 빨간 '진입 비추천'")
check(K("strong", False, 80, "매수") is None and K("neutral", False, 40, "매수") is None, "avoid 가 아니면 None")
for name, res in (("상승", r), ("애널리스트", r2), ("눌림", rp)):
    check(res["avoid_kind"] == K(res["trade_recommendation"], res["rr_avoid"], res["trend_score"], res["verdict"]),
          f"[{name}] analyze_signals 응답 avoid_kind = {res['avoid_kind']}")

print(f"\n{passed} passed, {failed} failed")
print("ALL PASS" if not failed else "SOME FAILED")


def test_all_checks_passed():
    """pytest 용: 위 검사는 import 때 실행된다. 하나라도 실패하면 여기서 실패."""
    assert failed == 0, f"{failed} checks failed (위 ✗ 출력 참고)"


if __name__ == "__main__":
    sys.exit(1 if failed else 0)
