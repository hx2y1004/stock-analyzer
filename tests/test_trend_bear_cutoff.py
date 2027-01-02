"""추세 셋업 한국 0건 수정 — 약세장 페널티 -15% · 가산 후 최종 총점 60 컷오프 · 점수 식 버전 재확정 단위 테스트 (네트워크 없음).

  1) trends_scanner: 지수 200일선 아래면 점수 × 0.85 (예전 0.7) · '⚠ 약세장' 태그
  2) trend_setups: 유효 셋업은 선행지표 가산 후 최종 total_score ≥ 60 (방어선: 거래대금 · 종가 > MA60 그대로)
  3) SCORE_VERSION 표시가 없으면 시작 때 1회 전체 재확정 → 끝나면 표시 저장, 장 마감 확정도 표시
로컬 DB 에 'ZZB' 시험 행을 넣으면 끝나고 지운다.
실행:  python tests/test_trend_bear_cutoff.py
"""
import json
import os
import sys
import time
from datetime import date, datetime, timedelta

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
import screening.trend_setups as TS
import screening.trends_scanner as TSC

# ── 1) 약세장 페널티 -15% ─────────────────────────────────────────────────────────
n = 300
rng = np.random.default_rng(7)
c = 100 * np.cumprod(1 + 0.004 + rng.normal(0, 0.008, n))
df = pd.DataFrame({"Open": c * 0.995, "High": c * 1.01, "Low": c * 0.99, "Close": c, "Volume": np.r_[np.full(n - 1, 1e6), 2.5e6]},
                  index=pd.bdate_range("2025-09-01", periods=n))
fund = {"fundamental_score": 72, "growth_score": 70, "quality_score": 75}
bull = TSC.score_df("005930.KS", "t", df, {"kr": {"above_ma200": True, "market_return_3m": 2.0}}, fund)
bear = TSC.score_df("005930.KS", "t", df, {"kr": {"above_ma200": False, "market_return_3m": 2.0}}, fund)
check(TSC.BEAR_FACTOR == 0.85 and TSC.SCORE_VERSION >= 2, "약세장 계수 0.85 (-15%) · 점수 식 버전 2 이상")
check(bull and bear and "⚠ 약세장" in bear["signals"] and "⚠ 약세장" not in bull["signals"], "200일선 아래 시장 → '⚠ 약세장' 태그")
ratio = bear["total_score"] / bull["total_score"]
check(0.80 <= ratio <= 0.90 and bear["total_score"] > round(bull["total_score"] * 0.7) + 2,
      f"총점 {bull['total_score']} → {bear['total_score']} (×{ratio:.2f}, 예전 -30% 면 약 {round(bull['total_score'] * 0.7)})")
check(all(abs(bear[k] - round(bull[k] / (1.15 if bull["perfect"] else 1) * 0.85 * (1.15 if bear["perfect"] else 1))) <= 1
          for k in ("tech_score", "momentum_score", "fund_score")) or bull["perfect"] != bear["perfect"],
      "기술 · 모멘텀 · 펀더멘탈 각각 × 0.85 (반올림 ±1)")
us = TSC.score_df("AAPL", "t", df, {"us": {"above_ma200": True, "market_return_3m": 2.0}, "kr": {"above_ma200": False, "market_return_3m": 2.0}}, fund)
check(us and "⚠ 약세장" not in us["signals"] and us["total_score"] == bull["total_score"], "시장별 판정: 한국 약세여도 미국 종목엔 페널티 없음")

# ── 2) 가산 후 최종 총점 60 컷오프 ────────────────────────────────────────────────────
R = lambda **k: type("R", (), {"total_score": 56, "price": 100.0, "avg_volume20": 1e5, "turnover20": 5e9, "ma60": 90.0, **k})()
FL = 3e9
check(not TS.valid_setup(R(), FL) and TS.valid_setup(R(), FL, final_score=61) and not TS.valid_setup(R(turnover20=1e9), FL, final_score=70)
      and not TS.valid_setup(R(price=80.0), FL, final_score=70), "valid_setup: 최종 총점(가산 후) 기준 · 거래대금 · MA60 방어선 그대로")
check(TS.MAX_BONUS == 14 and TS.VALID_SCORE == 60, "가산 최대 14점 → DB 1차는 확정 총점 46↑ 만 계산")
check(TS.LEAD_SECTOR_BONUS == 2 and "leading_sector" not in TS.BONUS, "주도 섹터 +2 는 BONUS 밖 상수 (최대 가산 14 그대로)")

TM, G = A.TrendSetup, A.ScreenerSignal
now = datetime.utcnow()
today = TS.market_today("KR")


def tr(t, score, turnover=5e9, price=100.0, ma60=90.0):
    return TM(ticker=t, name=t, market="KR", price=price, change_pct=0.5, tech_score=20, momentum_score=20, fund_score=10,
              total_score=score, signals=json.dumps(["Stage2", "⚠ 약세장"], ensure_ascii=False), sparkline="[]", stage2=True,
              perfect=False, new_high=False, near_high=False, bb_squeeze=False, pivot=None, avg_volume20=5e7 / price,
              base_date=today - timedelta(days=1), computed_at=now, ma20=95.0, ma60=ma60, low20=88.0, turnover20=turnover)


with A.app.app_context():
    for Mdl in (TM, G):
        Mdl.query.filter(Mdl.ticker.like("ZZB%")).delete(synchronize_session=False)
    A.db.session.commit()
    import market.market_regime as MR
    saved_sec, saved_tiers = TS._sector_of, MR.get_theme_tiers
    try:
        A.db.session.add_all([
            tr("ZZB1", 56),            # +5 주도 테마 → 61 포함
            tr("ZZB2", 50),            # +5 → 55 제외
            tr("ZZB3", 46),            # +5 +5 +4 → 60 포함 (경계)
            tr("ZZB4", 45),            # +14 → 59 제외 (DB 1차에서 제외)
            tr("ZZB5", 62),            # 가산 없이 62 포함
            tr("ZZB8", 57),            # +2 주도 섹터만 → 59 제외 (예전 +5 → 62)
            tr("ZZBA", 58),            # +2 → 60 포함 (경계)
            tr("ZZBB", 58),            # 주도 섹터지만 약세 테마 → 가산 0 → 제외
            tr("ZZBC", 60),            # 약세 테마여도 60 이면 포함, 가산만 0
            tr("ZZB6", 70, turnover=1e9),           # 거래대금 미달 → 제외
            tr("ZZB7", 70, price=85.0),             # 종가 < MA60 → 제외
        ])
        A.db.session.add_all([G(ticker="ZZB3", market="KR", flow_foreign_5d=1e9, flow_inst_5d=2e9, earn_beat_streak=3),
                              G(ticker="ZZB4", market="KR", flow_foreign_5d=1e9, flow_inst_5d=2e9, earn_beat_streak=3)])
        A.db.session.commit()
        lead = [{"rank": 1, "sector": "zz_lead", "name": "시험 섹터", "ret_pct": 5.0, "count": 3, "basis": "20일"}]
        saved_lead = dict(MR._CACHE["leading"])
        th = {"rank": 1, "id": "zz", "name": "시험 테마", "ret20": 12.0, "market": "KR"}
        MR.get_theme_tiers = lambda m: ({t: th for t in ("ZZB1", "ZZB2", "ZZB3", "ZZB4")}, {"ZZBB", "ZZBC"}) if m == "KR" else ({}, set())
        MR._CACHE["leading"]["KR"] = {"ts": time.time() + 3600, "data": lead}
        TS._sector_of = lambda t: ("KR", "zz_lead") if t in ("ZZB1", "ZZB8", "ZZBA", "ZZBB", "ZZBC") else None
        pl = TS.payload("KR")
        its = {x["ticker"]: x for x in pl["items"] if x["ticker"].startswith("ZZB")}
        check(set(its) == {"ZZB1", "ZZB3", "ZZB5", "ZZBA", "ZZBC"}, f"가산 후 60↑ 만: 테마 56+5 · 46+14 · 62 · 섹터 58+2 · 60+0 포함 / 50+5 · 45+14 · 섹터 57+2 · 약세 테마 58+0 · 방어선 미달 제외 → {sorted(its)}")
        check(its["ZZB1"]["base_score"] == 56 and its["ZZB1"]["total_score"] == 61 and its["ZZB3"]["total_score"] == 60
              and its["ZZB3"]["bonus"] == 14, "응답: base_score(확정) · bonus · 최종 total_score")
        check(its["ZZB1"]["leading_theme"] == {"rank": 1, "name": "시험 테마", "ret20": 12.0} and its["ZZB1"]["leading"] is None
              and its["ZZBA"]["bonus"] == 2 and its["ZZBA"]["leading"]["ret_pct"] == 5.0 and its["ZZBA"]["leading_theme"] is None
              and its["ZZBC"]["bonus"] == 0 and its["ZZBC"]["leading"] is None, "테마와 섹터가 겹치면 테마 +5 만 · 섹터만 +2 · 약세 테마 0")
        check(pl["bonus"] == {"leading": 5, "flow": 5, "beat": 4, "leading_sector": 2}, "응답 가산표에 섹터 +2")
        check(pl["meta"]["KR"]["hits"] >= 3, f"한국 유효 셋업 개수 {pl['meta']['KR']['hits']} (0건 아님)")
    finally:
        TS._sector_of = saved_sec
        MR.get_theme_tiers = saved_tiers
        MR._CACHE["leading"].clear()
        MR._CACHE["leading"].update(saved_lead)
        A.db.session.rollback()
        for Mdl in (TM, G):
            Mdl.query.filter(Mdl.ticker.like("ZZB%")).delete(synchronize_session=False)
        A.db.session.commit()

# ── 3) 점수 식 버전 → 시작 때 1회 재확정 ─────────────────────────────────────────────
flags = {}
saved_d = {k: TS.D.get(k) for k in ("flag_get", "flag_put")}
saved_fn = (TS.rebuild, TS._needs_build, TS.time.sleep)
try:
    TS.D["flag_get"] = lambda k: flags.get(k)
    TS.D["flag_put"] = lambda k: flags.__setitem__(k, True)
    key = TS._score_key("KR")
    check(key == f"trend_score_v{TSC.SCORE_VERSION}:KR" and TS._score_current("KR") is False, f"표시 없음 → 지금 점수 식 아님 ({key})")
    with A.app.app_context():
        TM.query.filter(TM.ticker == "ZZB9").delete()
        A.db.session.add(TM(ticker="ZZB9", name="x", market="KR", price=1.0, total_score=1, base_date=TS.market_today("KR"), computed_at=now))
        A.db.session.commit()
        # 실제 KR 행이 더 최근일 수 있으니 base_date 는 오늘 (가장 최신)
    check(TS._needs_build("KR") is True, "최근 확정본이 있어도 점수 식 버전 표시가 없으면 재확정 필요")
    flags[key] = True
    flags[TS._state_key("KR")] = flags[TS._view_key("KR")] = True     # 추세 3상태 · 50일선 1회 채움 표시도 있으면 (컬럼이 비어 있어도) 재확정 없음
    check(TS._needs_build("KR") is False, "표시가 있으면 재확정 안 함 (재시작마다 재다운로드 없음)")
    flags.clear()
    calls = []
    TS.rebuild = lambda m, chunk=40: (calls.append(m), True)[1]
    TS._needs_build = lambda m: True
    TS.time.sleep = lambda s: None
    TS._warm()
    check(calls == ["KR", "US"] and flags.get(TS._score_key("KR")) and flags.get(TS._score_key("US")),
          "워밍업: 시장별 재확정 후 버전 표시 저장")
    flags.clear()
    TS.rebuild = lambda m, chunk=40: False
    TS._warm()
    check(not flags, "재확정 실패면 표시를 남기지 않음 (다음 시작 때 다시 시도)")
finally:
    TS.rebuild, TS._needs_build, TS.time.sleep = saved_fn
    for k, v in saved_d.items():
        if v is None:
            TS.D.pop(k, None)
        else:
            TS.D[k] = v
    with A.app.app_context():
        TM.query.filter(TM.ticker == "ZZB9").delete()
        A.db.session.commit()

print(f"\n{passed} passed, {failed} failed")
print("ALL PASS" if not failed else "SOME FAILED")


def test_all_checks_passed():
    """pytest 용: 위 검사는 import 때 실행된다. 하나라도 실패하면 여기서 실패."""
    assert failed == 0, f"{failed} checks failed (위 ✗ 출력 참고)"


if __name__ == "__main__":
    sys.exit(1 if failed else 0)
