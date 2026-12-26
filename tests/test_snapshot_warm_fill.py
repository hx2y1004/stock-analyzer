"""스크리너 새 지표(55일 돌파 · 주도 섹터) 배포 직후 0종목 수정 — 워밍업 1회 채우기 · 추세 셋업 방어선 · 안내 메타 (네트워크 없음).

  1) warm_todo: 기술 지표 없는 종목 + (시장별 1회) dc55_high · ma60 이 빈 종목, 완료 표시 뒤에는 다시 안 고름
  2) warm_technicals: 같은 일봉으로 스냅샷 dc/ma 컬럼 + 추세 셋업 방어선(fill_defense) 채움, 완료 표시 저장
  3) 주도 섹터 키 형식: market_regime 주도 섹터 키 = 스냅샷 sector 키(data/sector_universe.json 코드, 이름 아님)
  4) coverage with_dc · with_ma60 · leading_sector 응답 leading 메타
로컬 DB 에 'ZZW' 시험 행을 넣으면 끝나고 지운다.
실행:  python tests/test_snapshot_warm_fill.py
"""
import json
import os
import socket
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
import market.market_regime as MR
import screening.screener as SC
import screening.trend_setups as TS
import screening.trends_scanner as TSC


def mkdf(n=120, last=130.0):
    c = np.r_[np.linspace(100, 125, n - 1), last]
    return pd.DataFrame({"Open": c, "High": c * 1.01, "Low": c * 0.99, "Close": c, "Volume": np.full(n, 2e5)},
                        index=pd.bdate_range(end="2026-11-30", periods=n))


M, TM = A.ScreenerSnapshot, A.TrendSetup
flags = {}
saved = {k: SC.D.get(k) for k in ("flag_get", "flag_put", "download_daily", "compute_features", "bot_lock", "on_warm", "shape_put")}
with A.app.app_context():
    M.query.filter(M.ticker.like("ZZW%")).delete(synchronize_session=False)
    TM.query.filter(TM.ticker.like("ZZW%")).delete(synchronize_session=False)
    A.db.session.commit()
    # 다른 실제 행은 고르지 않게: 이 테스트는 시험 시장 'ZW' 를 쓴다 (KR/US 실제 데이터와 분리)
    now = datetime.utcnow()
    try:
        A.db.session.add_all([
            M(ticker="ZZW1", name="w1", market="ZW", price=130.0, tech_updated_at=None, updated_at=now),              # 기술 지표 없음
            M(ticker="ZZW2", name="w2", market="ZW", price=130.0, tech_updated_at=now, dc55_high=None, ma60=None, updated_at=now),  # 새 컬럼만 빔
            M(ticker="ZZW3", name="w3", market="ZW", price=130.0, tech_updated_at=now, dc55_high=120.0, ma60=110.0, updated_at=now),  # 다 있음
            M(ticker="ZZW4", name="w4", market="ZW", price=None, tech_updated_at=now, updated_at=now),                # 가격 없음
        ])
        A.db.session.add(TM(ticker="ZZW2", name="w2", market="ZW", price=130.0, total_score=70, signals="[]", sparkline="[]",
                            base_date=date(2026, 11, 30), computed_at=now))
        A.db.session.commit()
        SC.D["flag_get"] = lambda k: flags.get(k)
        SC.D["flag_put"] = lambda k: flags.__setitem__(k, True)
        t1 = SC.warm_todo("ZW")
        check(sorted(t1) == ["ZZW1", "ZZW2"], f"warm_todo: 기술 지표 없음 + 새 컬럼 빈 종목(가격 있는 것만) → {sorted(t1)}")
        flags["snap_dc_warm_v1:ZW"] = True
        check(SC.warm_todo("ZW") == ["ZZW1"], "완료 표시 뒤에는 새 컬럼 빈 종목을 다시 고르지 않음 (재시작마다 재다운로드 없음)")
        flags.clear()

        calls = []
        SC.D["download_daily"] = lambda part, **k: (calls.append(list(part)), {t: mkdf() for t in part})[1]
        SC.D["compute_features"] = A.bot_engine.compute_features
        SC.D["bot_lock"] = lambda: False
        SC.D["on_warm"] = lambda m, data: TS.fill_defense(m, data)
        SC.D["shape_put"] = None                          # 차트 모양 1회 채우기는 tests/test_chart_shapes_sa289.py 에서 확인
        orig_sleep, SC.time.sleep = SC.time.sleep, (lambda s: None)
        try:
            SC.warm_technicals(markets=("ZW",))
        finally:
            SC.time.sleep = orig_sleep
        A.db.session.expire_all()
        w1, w2 = M.query.filter_by(ticker="ZZW1").first(), M.query.filter_by(ticker="ZZW2").first()
        ex = SC.donchian_fields(mkdf())
        check(any(sorted(c) == ["ZZW1", "ZZW2"] for c in calls), f"워밍업: ZZW1 · ZZW2 일봉 1번 묶음으로 받음 → {calls[-1:] }")
        check(w2.dc55_high == ex["dc55_high"] and w2.dc20_low == ex["dc20_low"] and w2.dc_close == 130.0 and w2.ma60 is not None and w2.ma20 is not None
              and w1.dc55_high is not None, "스냅샷 dc55_high · dc20_low · dc_close · ma20 · ma60 채움 (봇 배치와 같은 식)")
        tr = TM.query.filter_by(ticker="ZZW2").first()
        dfv = TSC.defense_fields(mkdf())
        check(tr.ma20 == dfv["ma20"] and tr.low20 == dfv["low20"] and tr.ma60 == dfv["ma60"] and tr.turnover20 == dfv["turnover20"]
              and tr.total_score == 70, "같은 일봉으로 추세 셋업 방어선(ma20 · low20 · ma60 · turnover20) 채움 · 점수는 그대로")
        check(flags.get("snap_dc_warm_v1:ZW") is True, "끝나면 시장별 완료 표시 저장")
        cov = SC.coverage("ZW")
        check(cov["with_dc"] >= 3 and cov["with_ma60"] >= 3 and cov["with_dc"] <= cov["with_price"],
              f"coverage: with_dc · with_ma60 (가격 있는 종목 중 채워진 수) → {cov['with_dc']}/{cov['with_price']}")
        check(TS.fill_defense("ZW", {}) == 0, "fill_defense: 일봉 없으면 아무것도 안 함")
    finally:
        for k, v in saved.items():
            if v is None:
                SC.D.pop(k, None)
            else:
                SC.D[k] = v
        A.db.session.rollback()
        M.query.filter(M.ticker.like("ZZW%")).delete(synchronize_session=False)
        TM.query.filter(TM.ticker.like("ZZW%")).delete(synchronize_session=False)
        A.db.session.commit()

    # 3) 주도 섹터 키 형식: 코드(예: 'semi') — 이름('반도체')이 아님. 스냅샷 sector 도 같은 코드
    uni, names = MR._universe()
    kr_keys = {s for (m, s) in uni.values() if m == "KR"}
    snap_keys = {s for (s,) in M.query.with_entities(M.sector).filter(M.market == "KR", M.sector.isnot(None)).distinct().all()}
    if snap_keys:
        check(snap_keys <= kr_keys | {"etf"}, f"스냅샷 sector = sector_universe 코드 형식 ({sorted(snap_keys)[:5]})")
    else:                                   # 새 DB(CI): 스냅샷이 아직 없으면 비교할 대상이 없다 — 데이터가 있을 때만 확인
        print("! 한국 스크리너 스냅샷이 없어 sector 코드 형식 확인은 건너뜀")
    check(bool(kr_keys) and all(k and k == k.lower() and " " not in k for k in kr_keys),
          f"sector_universe 한국 섹터 키는 코드 형식 ({sorted(kr_keys)[:5]})")
    rows = [{"ticker": f"Z{i}", "sector": s, "ret20": r, "market_cap": 1e9} for i, (s, r) in
            enumerate([("semi", 9.0)] * 3 + [("bio", 5.0)] * 3 + [("etc", 20.0)] * 3)]
    ls = MR.leading_sectors(rows, "KR")
    check([x["sector"] for x in ls] == ["semi", "bio"] and ls[0]["name"] != "semi",
          f"leading_sectors: sector = 코드('semi') · name = 표시 이름({ls[0]['name']}) · 지주·기타 제외")
    saved_lead = dict(MR._CACHE["leading"])
    MR._CACHE["leading"]["KR"] = {"ts": time.time() + 3600, "data": ls}
    try:
        lm = SC.leading_map("KR")
        check(set(lm) == {("KR", "semi"), ("KR", "bio")}, "screener.leading_map 키 = (시장, 섹터 코드) — 스냅샷 sector 와 바로 매칭")
        out = SC.query({"preset": "leading_sector", "market": "KR", "limit": 5})
        check([x["name"] for x in (out.get("leading") or [])] == [ls[0]["name"], ls[1]["name"]] and "with_ma60" in out["meta"],
              "응답 leading 메타(주도 섹터 이름) · coverage with_ma60 (빈 결과 안내용)")
    finally:
        MR._CACHE["leading"].clear()
        MR._CACHE["leading"].update(saved_lead)

print(f"\n{passed} passed, {failed} failed")
print("ALL PASS" if not failed else "SOME FAILED")


def test_all_checks_passed():
    """pytest 용: 위 검사는 import 때 실행된다. 하나라도 실패하면 여기서 실패."""
    assert failed == 0, f"{failed} checks failed (위 ✗ 출력 참고)"


if __name__ == "__main__":
    sys.exit(1 if failed else 0)
