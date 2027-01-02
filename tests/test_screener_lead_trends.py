"""발굴 고도화 — 🧭 주도 섹터 프리셋 · 추세 셋업 컷오프 / 선행지표 가산 / 경고 / 장중 과열 분리 단위 테스트 (네트워크 없음).

  1) 스크리너 leading_sector: 주도 섹터 Top 2 소속 · 현재가 > MA60 · 펀더멘털 50↑(없으면 뒤) · 정렬(1위 → 눌림목 → 펀더멘털) ·
     근거 배지 값 · 프리셋 10개 · 이모지 중복 없음
  2) 추세 셋업 순수 함수: 유효 셋업 컷오프(총점 60 · 거래대금 · MA60) · 실적 D-3~D+1 · 장중 +1~6% 초입 / +6% 초과 과열 ·
     배지 최대 4개(경고 최우선) · 선행지표 가산(+5 · +5 · +4) · 방어선 값 · Perfect 과열(20일선 +10%) 컷
  3) payload 통합: DB 조인만으로 컷오프 · 가산 · 경고 배지 · 점수순 정렬(돌파 예외 없음)
로컬 DB 에 'ZZL' · 'ZZT' 시험 행을 넣으면 끝나고 지운다.
실행:  python tests/test_screener_lead_trends.py      (저장소 루트에서 · pytest 도 가능)
"""
import json
import os
import socket
import sys
import time
from datetime import date, datetime, timedelta
from types import SimpleNamespace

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
import market.market_regime as MR
import screening.screener as SC
import screening.trend_setups as TS
import screening.trends_scanner as TSC

LEAD_US = [{"rank": 1, "sector": "zz_semi", "name": "반도체", "ret_pct": 8.2, "count": 5, "basis": "20일"},
           {"rank": 2, "sector": "zz_soft", "name": "소프트웨어", "ret_pct": 4.1, "count": 4, "basis": "20일"}]
saved_cache = dict(MR._CACHE["leading"])
saved_tiers = MR.get_theme_tiers
TH = {"rank": 1, "id": "zz_th", "name": "시험 테마", "ret20": 12.34, "market": "US"}
TH2 = {**TH, "rank": 2, "id": "zz_th2", "name": "둘째 테마", "ret20": 6.0}
MR.get_theme_tiers = lambda m: ({"ZZL9": TH, "ZZLA": TH2}, {"ZZLB"}) if m == "US" else ({}, set())
MR._CACHE["leading"]["US"] = {"ts": time.time() + 3600, "data": LEAD_US}       # 30분 캐시에 고정 (DB · 외부 호출 없음)

# ── 1) 스크리너 🧭 주도 섹터 ─────────────────────────────────────────────────────────
M = A.ScreenerSnapshot
#        ticker   sector     price  ma20   ma60  fund  → 기대
ROWS = [("ZZL1", "zz_semi", 100.0, 99.0, 90.0, 60.0),    # 1위 · 눌림목(+1.0%) · 60
        ("ZZL2", "zz_semi", 110.0, 100.0, 90.0, 80.0),   # 1위 · 이격 +10% (눌림목 아님) · 80
        ("ZZL3", "zz_soft", 100.0, 100.0, 95.0, 90.0),   # 2위 · 눌림목(0%) · 90
        ("ZZL4", "zz_semi", 85.0, 88.0, 90.0, 90.0),     # 현재가 < MA60 → 제외
        ("ZZL5", "zz_semi", 100.0, 99.0, 90.0, 40.0),    # 펀더멘털 40 → 제외
        ("ZZL6", "zz_semi", 100.0, 101.0, 90.0, None),   # 1위 · 눌림목(-1.0%) · 점수 없음 → 1위 눌림목 중 뒤
        ("ZZL7", "zz_bank", 100.0, 99.0, 90.0, 90.0),    # 주도 섹터 아님 → 제외
        ("ZZL8", "zz_semi", 100.0, 99.0, None, 90.0),    # MA60 없음 → 제외
        ("ZZL9", "zz_bank", 110.0, 100.0, 90.0, 55.0),   # 주도 섹터는 아니지만 주도 테마 1위 → 맨 앞
        ("ZZLA", "zz_semi", 100.0, 99.0, 90.0, 95.0),    # 주도 테마 2위 + 주도 섹터 1위 → 테마가 먼저
        ("ZZLB", "zz_semi", 100.0, 99.0, 90.0, 99.0)]    # 주도 섹터 1위지만 약세 테마 → 제외
with A.app.app_context():
    M.query.filter(M.ticker.like("ZZL%")).delete(synchronize_session=False)
    A.db.session.commit()
    try:
        for t, sec, p, m20, m60, fs in ROWS:
            A.db.session.add(M(ticker=t, name=t, market="US", sector=sec, price=p, change_pct=0.3, market_cap=1e9,
                               fundamental_score=fs, ma20=m20, ma60=m60, updated_at=datetime.utcnow()))
        A.db.session.commit()
        with NoNetwork() as nn:
            out = SC.query({"preset": "leading_sector", "market": "US", "limit": 200})
        items = [x for x in out["items"] if x["ticker"].startswith("ZZL")]
        got = [x["ticker"] for x in items]
        check(nn.calls == [], "주도 섹터 프리셋: 외부 호출 0 (market_regime 캐시 · DB 만)")
        check(got == ["ZZL9", "ZZLA", "ZZL1", "ZZL6", "ZZL2", "ZZL3"],
              f"포함 · 정렬: 주도 테마 1위 → 2위 → 주도 섹터 1위 → 20일선 눌림목 먼저 → 점수 없는 종목 뒤 → 2위 섹터 → {got}")
        b1 = next(x for x in items if x["ticker"] == "ZZL1")
        b2 = next(x for x in items if x["ticker"] == "ZZL2")
        b3 = next(x for x in items if x["ticker"] == "ZZL3")
        check(b1["lead"]["rank"] == 1 and b1["lead"]["name"] == "반도체" and b1["pullback"] is True and b1["ma20_gap"] == 1.01,
              f"근거 배지: 주도 1위 · 반도체 · 20일선 눌림목 {b1['lead']} {b1['ma20_gap']}")
        check(b2["pullback"] is False and b2["ma20_gap"] == 10.0 and b3["lead"]["rank"] == 2 and b3["lead"]["name"] == "소프트웨어",
              "이격 +10% 는 눌림목 아님 · 2위 섹터 배지")
        t9, tA = items[0], items[1]
        check(t9["lead_theme"] == {"rank": 1, "name": "시험 테마", "ret20": 12.34} and t9["lead"] is None and tA["lead_theme"]["rank"] == 2
              and b1["lead_theme"] is None and [x["name"] for x in out["leading_themes"]] == ["시험 테마", "둘째 테마"], "테마 배지 값 · 응답 leading_themes")
        srt = [x["ticker"] for x in SC.query({"market": "US", "sort_by": "leading", "limit": 200})["items"] if x["ticker"].startswith("ZZL")]
        check(srt[:2] == ["ZZL9", "ZZLA"] and set(srt[-2:]) == {"ZZLB", "ZZL7"}, f"프리셋 없이 정렬만 써도 약세 테마는 맨 뒤 {srt}")
        out_kr = SC.query({"preset": "leading_sector", "market": "KR", "limit": 200})
        check(not [x for x in out_kr["items"] if x["ticker"].startswith("ZZL")], "시장별 주도 섹터: 한국 선택이면 미국 종목 없음")
        with A.app.test_client() as cl:
            meta = cl.get("/api/screener/meta").get_json()
        ps = meta["presets"]
        emo = [p["emoji"] for p in ps]
        check(len(ps) == 10 and ps[8]["key"] == "leading_sector" and ps[8]["emoji"] == "🧭" and ps[8]["badges"] == "lead"
              and ps[9]["key"] == "chart_shape", f"프리셋 10개 · 9번째 🧭 주도 섹터 · 10번째 📐 차트 모양 ({len(ps)})")
        check(len(set(emo)) == len(emo) and next(p for p in ps if p["key"] == "earnings_beat")["emoji"] == "🎯"
              and "trend_long" not in {p["key"] for p in ps}, f"이모지 중복 없음 (어닝 Beat 🎯) · 20일 돌파 + RS 는 추세 셋업 탭으로 통합 {emo}")
    finally:
        A.db.session.rollback()
        M.query.filter(M.ticker.like("ZZL%")).delete(synchronize_session=False)
        A.db.session.commit()

c = np.r_[np.linspace(100, 130, 80)]
dfx = pd.DataFrame({"Open": c, "High": c * 1.01, "Low": c * 0.99, "Close": c, "Volume": np.full(80, 1e5)},
                   index=pd.bdate_range("2026-01-01", periods=80))
tf = SC.tech_fields({"close": 130.0, "ma20": 125.0, "ma60": 115.0}, dfx)
check(tf["ma20"] == 125.0 and tf["ma60"] == 115.0, "스크리너 기술 지표 반영(tech_fields)에 ma20 · ma60 (봇 배치 값, 추가 호출 0)")

# ── 2) 추세 셋업 순수 함수 ─────────────────────────────────────────────────────────
df_ = TSC.defense_fields(dfx)
check(abs(df_["ma20"] - c[-20:].mean()) < 1e-9 and abs(df_["ma60"] - c[-60:].mean()) < 1e-9
      and abs(df_["low20"] - (c[-21:-1] * 0.99).min()) < 1e-9 and abs(df_["turnover20"] - (c[-20:] * 1e5).mean()) < 1e-6,
      "방어선 값: 20·60일선(마지막 봉 포함) · 직전 20일 저가(마지막 봉 제외) · 20일 평균 거래대금")
check(TSC.defense_fields(dfx.iloc[:15]) == {"ma20": None, "ma60": None, "low20": None, "turnover20": None, "high20": None, "rs_score": None},
      "봉이 모자라면 None (v2 high20 · rs_score 포함)")
R = lambda **k: SimpleNamespace(**{"total_score": 70, "price": 100.0, "avg_volume20": 1e5, "turnover20": 6e6, "ma60": 90.0, **k})
FL = 5e6
check(TS.valid_setup(R(), FL) and not TS.valid_setup(R(total_score=59), FL) and not TS.valid_setup(R(turnover20=4e6), FL)
      and not TS.valid_setup(R(price=89.0), FL), "유효 셋업: 총점 60↑ · 거래대금 ≥ 기준 · 종가 > MA60 (하나라도 빠지면 제외)")
check(TS.valid_setup(R(turnover20=None, avg_volume20=6e4), FL) and not TS.valid_setup(R(turnover20=None, avg_volume20=4e4), FL)
      and TS.valid_setup(R(ma60=None), FL), "이전 확정본(새 컬럼 없음): 거래대금 = 종가×20일 평균 거래량 근사 · MA60 은 다음 확정까지 통과")
T0 = date(2026, 12, 2)
check([TS.earnings_dday(T0 + timedelta(days=n), T0) for n in (-2, -1, 0, 3, 4)] == [None, -1, 0, 3, None]
      and TS.earnings_dday("2026-12-04", T0) == 2 and TS.earnings_dday(None, T0) is None and TS.earnings_dday("bad", T0) is None,
      "실적 임박: D-3 ~ D+1 만 (문자열 · 잘못된 값 처리)")
check([TS.intraday_phase(True, v) for v in (0.5, 1.0, 6.0, 6.01)] == ["plain", "early", "early", "hot"]
      and TS.intraday_phase(False, 3.0) is None, "장중 돌파: +1~+6% 초입 · +6% 초과 과열 · 돌파 아니면 None")
d = {"ticker": "X", "total_score": 70, "signals": ["Stage2", "BB 수축", "⚠ 약세장"], "breakout": True, "phase": "hot", "change_pct": 7.2,
     "perfect": True, "intraday_drop": False}
ctx = {"leading": [dict(LEAD_US[0])], "themes": {"X": TH}, "weak": set(), "flow": {"X"}, "beat": {"X"}, "earn": {"X": 2}, "caution": {"X": {"유상증자"}}}
e = TS.enrich(dict(d), ctx, sector_of=lambda t: ("US", "zz_semi"))
check(e["base_score"] == 70 and e["bonus"] == 14 and e["total_score"] == 84 and e["leading_theme"]["rank"] == 1 and e["leading"] is None and e["flow_double"] and e["beat"],
      f"선행지표 가산: 주도 테마 +5 · 쌍끌이 +5 · 어닝 Beat +4 → {e['base_score']}+{e['bonus']}={e['total_score']}")
plain = dict(d, breakout=False, phase=None, perfect=False, signals=[])
fe = lambda **k: TS.enrich(dict(plain), {"leading": [dict(LEAD_US[0])], **k}, sector_of=lambda t: ("US", "zz_semi"))
b_th, b_sec, b_weak = fe(themes={"X": TH}), fe(themes={"Y": TH}), fe(weak={"X"})
check([x["bonus"] for x in (b_th, b_sec, b_weak)] == [5, 2, 0], "가산 차등: 주도 테마 +5 / 주도 섹터만 +2 / 약세 테마 소속이면 0")
check([[b["t"] for b in x["badges"]] for x in (b_th, b_sec, b_weak)] == [["주도 테마 1위"], ["주도 섹터 1위"], []]
      and b_th["badges"][0]["title"] == "시험 테마 20일 +12.3%" and b_sec["badges"][0]["title"] == "반도체 +8.2%", "배지: 테마는 ret20 · 섹터는 ret_pct, 둘 중 하나만")
bt = [b["t"] for b in e["badges"]]
check(len(bt) == 4 and bt[0] == "실적 임박 D-2" and bt[1] == "주의 공시" and bt[2].startswith("과열 주의") and bt[3] == "🔥 Perfect Setup",
      f"배지 최대 4개 · 경고(실적 임박 → 주의 공시 → 과열) 최우선 → {bt}")
e2 = TS.enrich(dict(d, phase="early", perfect=False, change_pct=3.0), {"leading": [], "flow": set(), "beat": {"X"}, "earn": {}, "caution": {}},
               sector_of=lambda t: None)
check([b["t"] for b in e2["badges"]] == ["⚡ 돌파 초입", "어닝 Beat", "Stage2", "BB 수축"] and e2["total_score"] == 74 and not e2["overheated"],
      f"경고 없으면 돌파 초입 → 선행지표 → 패턴 태그 순 {[b['t'] for b in e2['badges']]}")
check(TS.enrich(dict(d, total_score=98), ctx, sector_of=lambda t: ("US", "zz_semi"))["total_score"] == 100, "가산 후 총점 상한 100")
RK = lambda base, tot=None, **k: TS._rank({"score_base": base, "total_score": tot or base, "tech_score": 5, **k})
check(RK(80) < RK(60, phase="early", breakout=True) < RK(59) and RK(70, 79) < RK(70, 70) and RK(71, 71) < RK(70, 84),
      "점수순: 돌파 여부와 관계없이 카드에 보이는 가산 전 점수 → 같으면 가산 후 총점")
check(RK(99, intraday_drop=True) > RK(1), "점수순: 장중 급락은 맨 뒤 그대로")

# ── 3) payload 통합 (DB 조인만) ──────────────────────────────────────────────────────
TM, G, E, SN = A.TrendSetup, A.ScreenerSignal, A.DisclosureEvent, A.ScreenerSnapshot
today_us = TS.market_today("US")
now = datetime.utcnow()


def tr(t, score, price=100.0, ma60=90.0, ma20=95.0, turnover=1e7, perfect=False, live=None, pivot=None):
    r = TM(ticker=t, name=t, market="US", price=price, change_pct=0.5, tech_score=20, momentum_score=20, fund_score=10,
           total_score=score, signals=json.dumps(["Stage2"]), sparkline="[]", stage2=True, perfect=perfect, new_high=False,
           near_high=bool(pivot), bb_squeeze=False, pivot=pivot, pivot_kind=("52주 고점" if pivot else None), high52=pivot,
           avg_volume20=1e5, base_date=today_us - timedelta(days=1), computed_at=now - timedelta(hours=10),
           ma20=ma20, ma60=ma60, low20=88.0, turnover20=turnover)
    if live:
        r.live_price, r.live_change_pct, r.live_volume, r.live_at = live[0], live[1], 2e5, now
    return r


with A.app.app_context():
    for Mdl in (TM, SN, G):
        Mdl.query.filter(Mdl.ticker.like("ZZT%")).delete(synchronize_session=False)
    E.query.filter(E.ticker.like("ZZT%")).delete(synchronize_session=False)
    A.db.session.commit()
    saved_sec = TS._sector_of
    try:
        A.db.session.add_all([
            tr("ZZT1", 70), tr("ZZT2", 59), tr("ZZT3", 80, turnover=1e6), tr("ZZT4", 75, price=80.0),
            tr("ZZT5", 65, ma60=None, turnover=None),                                  # 이전 확정본: 근사 거래대금 1,000만 달러
            tr("ZZT6", 62, live=(106.0, 3.0), pivot=104.0),                              # ⚡ 돌파 초입
            tr("ZZT7", 90, live=(115.0, 8.0), pivot=104.0),                              # 과열 주의
            tr("ZZT8", 66, price=112.0, ma20=100.0, perfect=True),                       # 이격 +12% → Perfect 배지 제외
            tr("ZZT9", 64, price=104.0, ma20=100.0, perfect=True),                       # 이격 +4% → Perfect 유지 · 주의 공시
        ])
        A.db.session.add(SN(ticker="ZZT1", name="ZZT1", market="US", price=100.0, next_earnings_date=str(today_us + timedelta(days=2)),
                            updated_at=now))
        A.db.session.add(G(ticker="ZZT1", market="US", earn_beat_streak=3))
        A.db.session.add(E(market="US", ticker="ZZT9", name="ZZT9", source="SEC", category="offering", title="유상증자 시험",
                           external_id="zzt9-test-offering", disclosed_at=now - timedelta(days=3)))
        A.db.session.add(E(market="US", ticker="ZZT8", name="ZZT8", source="SEC", category="offering", title="오래된 유상증자",
                           external_id="zzt8-test-old", disclosed_at=now - timedelta(days=20)))
        A.db.session.commit()
        TS._sector_of = lambda t: ("US", "zz_semi") if t == "ZZT1" else None
        with NoNetwork() as nn:
            pl = TS.payload("US")
        its = {x["ticker"]: x for x in pl["items"] if x["ticker"].startswith("ZZT")}
        order = [x["ticker"] for x in pl["items"] if x["ticker"].startswith("ZZT")]
        check(nn.calls == [], "추세 셋업 payload: 외부 호출 0 (DB 조인 · 캐시만)")
        check(set(its) == {"ZZT1", "ZZT5", "ZZT6", "ZZT7", "ZZT8", "ZZT9"},
              f"컷오프: 총점 59 · 거래대금 $1M · 종가 < MA60 제외 → {sorted(its)}")
        z1 = its["ZZT1"]
        check(z1["base_score"] == 70 and z1["bonus"] == 6 and z1["total_score"] == 76 and z1["earnings_dday"] == 2
              and z1["badges"][0]["t"] == "실적 임박 D-2", f"ZZT1: 주도 섹터 +2 · 어닝 Beat +4 · 실적 D-2 경고 최우선 → {[b['t'] for b in z1['badges']]}")
        check(its["ZZT9"]["caution"] == "유상증자" and its["ZZT9"]["badges"][0]["t"] == "주의 공시" and its["ZZT8"]["caution"] is None,
              "주의 공시: 최근 14일 유상증자만 (20일 전 공시는 제외)")
        check(its["ZZT8"]["perfect"] is False and its["ZZT8"]["ma20_gap"] == 12.0 and its["ZZT9"]["perfect"] is True,
              "🔥 Perfect Setup: 20일선 이격 +12% 과열이면 제외 · +4% 면 유지")
        check(its["ZZT6"]["phase"] == "early" and its["ZZT7"]["phase"] == "hot" and its["ZZT7"]["overheated"] is True
              and order == ["ZZT7", "ZZT1", "ZZT8", "ZZT5", "ZZT9", "ZZT6"], f"점수순(90 → 70 → 66 → 65 → 64 → 62): 돌파 초입(ZZT6)을 맨 위로 올리지 않음 → 순서 {order}")
        check(its["ZZT6"]["def_ma20_pct"] == round((95 / 106 - 1) * 100, 2) and its["ZZT6"]["def_low20_pct"] == round((88 / 106 - 1) * 100, 2),
              f"방어선: 현재가(장중) 대비 20일선 {its['ZZT6']['def_ma20_pct']}% · 20일 저점 {its['ZZT6']['def_low20_pct']}%")
        mt = pl["meta"]["US"]
        check(mt["earnings_soon"] >= 1 and mt["overheated"] >= 1 and mt["legacy_hits"] >= mt["hits"] and pl["min_score"] == 60,
              f"메타: 실적 임박 {mt['earnings_soon']} · 과열 {mt['overheated']} · 예전 기준 {mt['legacy_hits']} ≥ 유효 {mt['hits']}")
        with A.app.test_client() as cl:
            j = cl.get("/api/trends/setups?market=US").get_json()
        check([x["ticker"] for x in j["items"] if x["ticker"].startswith("ZZT")] == order and "cutoff" in j, "/api/trends/setups 같은 결과 · cutoff 메타")
    finally:
        TS._sector_of = saved_sec
        A.db.session.rollback()
        for Mdl in (TM, SN, G):
            Mdl.query.filter(Mdl.ticker.like("ZZT%")).delete(synchronize_session=False)
        E.query.filter(E.ticker.like("ZZT%")).delete(synchronize_session=False)
        A.db.session.commit()

MR._CACHE["leading"].clear()
MR._CACHE["leading"].update(saved_cache)
MR.get_theme_tiers = saved_tiers

print(f"\n{passed} passed, {failed} failed")
print("ALL PASS" if not failed else "SOME FAILED")


def test_all_checks_passed():
    """pytest 용: 위 검사는 import 때 실행된다. 하나라도 실패하면 여기서 실패."""
    assert failed == 0, f"{failed} checks failed (위 ✗ 출력 참고)"


if __name__ == "__main__":
    sys.exit(1 if failed else 0)
