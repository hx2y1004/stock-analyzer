"""홈 섹터맵 '테마' 버블맵 · 세부 강세 테마 보조 레이어 (market_regime) 단위 테스트 (네트워크 없음).

  1) build_theme_map: 이상치 방어 평균(_robust_ret: 7종목↑ 절사평균 · 6종목↓ 중앙값) · breadth · 뉴스 급증(buzz ≥ 2.0) · 구성 종목 순서
  1-b) cap_weights: 대섹터 한 종목 20% 상한(반복 클리핑) · 5종목↓ 동일 가중 — 섹터맵 당일 · 20일 집계 공용
  2) leading_themes: 유효 4종목↑ · 20일 상승 60%↑ · strength 정렬 · theme_by_ticker · theme_line 문구
  3) combined_bonus: max(주도 섹터 +6, 세부 테마 +4) 1번만 (합산 아님) · 상한 100
  4) get_theme_map: 스냅샷 DB 만 · 30분 캐시 · force 재계산 · 오류 → 이전 값 / [] · leading_theme_for
     · 섹터맵 실시간 price · change_pct 오버레이(ret20 유지) · 섹터맵 updated_at 바뀌면 즉시 재계산 · 오류 폴백
  5) /api/market/sectormap: themes 추가 · 원본 캐시 비오염 · 실패 → [] · 외부 호출 0
  6) 봇 배치 통합: 테마만 +4 · 섹터+테마 +6(중복 없음) · 기준선 정량 미적용 · 프롬프트 '세부 강세 테마' 줄
  7) 자동 포착 세부업종: 포착 조건 · 겹침 · 크기 상한 · 순위 · 강세 테마 제외(today) · 실제 이름표
  8) 약세 테마 종목 · 주도 테마와 겹칠 때
실행:  python tests/test_theme_map.py
"""
import copy
import os
import socket
import sys
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for k in ("BOT_SCHEDULER", "SECTORMAP_SCHEDULER", "SCREENER_SCHEDULER", "TRENDS_SCHEDULER"):
    os.environ.setdefault(k, "0")
os.environ.setdefault("DISCLOSURES_ENABLED", "0")
os.environ.setdefault("THEME_NEWS_ENABLED", "0")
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


class NoNet:
    def __enter__(self):
        self.calls, self._o = [], socket.socket.connect
        socket.socket.connect = lambda s, a, _c=self.calls: (_c.append(a), (_ for _ in ()).throw(OSError("no net")))[1]
        return self

    def __exit__(self, *a):
        socket.socket.connect = self._o


import app as A
import bots.bot_engine as BE
import market.market_regime as MR
import market.sector_map as SM

# ── 1) build_theme_map (이상치 방어 평균 · breadth) ───────────────────────────────────
TH = [{"id": "zz_a", "name": "테마A", "market": "US", "sector": "반도체", "tickers": ["ZZA1", "ZZA2", "ZZA3"]},
      {"id": "zz_b", "name": "테마B", "market": "US", "sector": "소프트웨어", "tickers": ["ZZB1", "ZZB2"]},
      {"id": "zz_c", "name": "테마C", "market": "US", "sector": "에너지", "tickers": ["ZZC1", "ZZC2", "ZZC3", "ZZC4"]},
      {"id": "zz_d", "name": "테마D", "market": "US", "sector": "산업재", "tickers": ["ZZD1", "ZZD2", "ZZD3", "ZZD4"]}]
SN = {"ZZA1": {"name": "에이1", "price": 10.0, "change_pct": 4.0, "ret20": 12.0},
      "ZZA2": {"name": "에이2", "price": 20.0, "change_pct": -1.0, "ret20": 6.0},
      "ZZA3": {"name": "에이3", "price": 30.0, "change_pct": 3.0, "ret20": -3.0},
      "ZZB1": {"name": "비1", "price": 5.0, "change_pct": -2.0, "ret20": 30.0},
      "ZZB2": {"name": "비2", "price": 6.0, "change_pct": -4.0, "ret20": -2.0},
      "ZZC1": {"name": "씨1", "price": 1.0, "change_pct": 0.2, "ret20": 2.0},
      "ZZC2": {"name": "씨2", "price": 1.0, "change_pct": 0.0, "ret20": -1.0},
      "ZZC3": {"name": "씨3", "price": 1.0, "change_pct": None, "ret20": -1.0},       # ZZC4 스냅샷 없음
      "ZZD1": {"name": "디1", "price": 2.0, "change_pct": 0.1, "ret20": 9.0},
      "ZZD2": {"name": "디2", "price": 2.0, "change_pct": 0.05, "ret20": 6.0},
      "ZZD3": {"name": "디3", "price": 2.0, "change_pct": -0.1, "ret20": 4.0},
      "ZZD4": {"name": "디4", "price": 2.0, "change_pct": -0.2, "ret20": -1.0}}
tm = MR.build_theme_map(TH, SN, {"zz_a": 2.4, "zz_b": 1.9})
by = {x["id"]: x for x in tm}
a = by["zz_a"]
check(a["change_pct"] == 3.0 and a["ret20"] == 6.0 and a["adv_count"] == 2 and a["total_count"] == 3,
      f"테마A(3종목): 중앙값 — 당일 [4,-1,3] → 3.0 · 20일 [12,6,-3] → 6.0 · 상승 2/3 → {a['change_pct']} · {a['ret20']}")
check(a["breadth"] == 66.7 and a["breadth20"] == 66.7 and by["zz_b"]["breadth"] == 0.0 and by["zz_b"]["breadth20"] == 50.0,
      "breadth · breadth20 = 당일 · 20일 상승 종목 비율(%)")
check(by["zz_b"]["change_pct"] == -3.0 and by["zz_d"]["ret20"] == 5.0, "짝수 종목 중앙값 = 가운데 두 값 평균 (B -3.0 · D 20일 (6+4)/2=5.0)")
check(a["is_hot_news"] is True and a["buzz_ratio"] == 2.4 and by["zz_b"]["is_hot_news"] is False,
      "뉴스 급증 = 테마 뉴스 평소 2.0배 이상 (2.4 → 표시 · 1.9 → 없음)")
check([m["ticker"] for m in a["members"]] == ["ZZA1", "ZZA3", "ZZA2"] and set(a["members"][0]) == {"ticker", "name", "price", "change_pct"},
      "구성 종목: 당일 등락률 큰 순 · {ticker, name, price, change_pct}")
c = by["zz_c"]
check(c["total_count"] == 2 and c["members"][-1]["ticker"] in ("ZZC3", "ZZC4") and c["members"][-1]["change_pct"] is None
      and len(c["members"]) == 4 and next(m for m in c["members"] if m["ticker"] == "ZZC4")["name"] == "ZZC4",
      "스냅샷 없는 대표주도 목록엔 남기되(이름=티커 · 값 None) 평균에서 제외, 값 없는 종목은 뒤로")
check([x["id"] for x in tm] == ["zz_a", "zz_c", "zz_d", "zz_b"], f"테마 목록: 당일 대표 등락률 큰 순 → {[(x['id'], x['change_pct']) for x in tm]}")
check(MR.build_theme_map(TH[:1], {})[0]["change_pct"] is None and MR.build_theme_map(TH[:1], {})[0]["breadth"] is None,
      "스냅샷이 하나도 없으면 change_pct · breadth None (화면은 '—')")

# _robust_ret: 1종목 상한가(+30%) 이상치
R = MR._robust_ret
seven = [30.0, 1.0, 0.5, 0.0, -0.5, 1.5, -1.0]                     # 7종목, 한 종목만 +30%
check(R(seven) == round((1.0 + 0.5 + 0.0 - 0.5 + 1.5) / 5, 2) == 0.5,
      f"7종목↑ 절사평균: 최고(+30) · 최저(-1) 제외 → {R(seven)} (단순 평균이면 {round(sum(seven) / 7, 2)})")
check(R([30.0, 1.0, 0.0, -1.0]) == 0.5 and R([30.0, 1.0, 2.0]) == 2.0 and R([30.0]) == 30.0,
      "1~6종목 중앙값: [+30,1,0,-1] → 0.5 · [+30,1,2] → 2.0 · 1종목은 그 값")
check(R([]) is None and R([None, None]) is None and R([None, 4.0, None]) == 4.0, "값 없음 → None · None 은 빼고 계산")
check(R([30.0, 30.0, 1, 0, 0, -1, -30.0]) == 6.0, "7종목: 최고 · 최저 1개씩만 제외 (+30 두 개면 하나는 남음)")

# ── 1-b) cap_weights: 대섹터 한 종목 20% 상한 ─────────────────────────────────────────
W = MR.cap_weights([600, 50, 50, 50, 50, 50, 50, 50, 50])          # 초대형주 1개가 원래 60%
check(abs(W[0] - 0.20) < 1e-9 and abs(sum(W) - 1) < 1e-9 and all(abs(x - 0.10) < 1e-9 for x in W[1:]),
      f"초대형주 60% → 20% 고정, 넘친 40%p 는 나머지에 시총 비례 (각 10%) → {[round(x, 3) for x in W]}")
W2 = MR.cap_weights([500, 300, 40, 30, 20, 10, 50, 50])            # 두 종목 초과 → 반복 클리핑
check(abs(W2[0] - 0.2) < 1e-9 and abs(W2[1] - 0.2) < 1e-9 and max(W2) <= 0.2 + 1e-9 and abs(sum(W2) - 1) < 1e-9
      and abs(W2[2] / W2[3] - 40 / 30) < 1e-9, f"두 종목 초과도 반복 클리핑으로 모두 ≤ 20% · 나머지는 시총 비율 유지 → {[round(x, 3) for x in W2]}")
check(MR.cap_weights([900, 1, 1]) == [1 / 3] * 3 and MR.cap_weights([0, 0, None]) == [1 / 3] * 3 and MR.cap_weights([]) == [],
      "유효 시총 5개↓ 또는 총 시총 0 → 동일 가중(1/N)")
check(MR.cap_weights([100, None, 10, 10, 10, 10, 10])[1] == 0.0, "시총 없는 종목은 가중 0 (유효 6종목↑일 때)")
chg = [-10.0] + [1.0] * 8
check(round(MR.weighted_avg(chg, [600] + [50] * 8), 2) == round(0.2 * -10 + 0.8 * 1, 2) == -1.2,
      f"초대형주 -10% 영향은 20%만: 원래 시총가중 {round((600 * -10 + 400) / 1000, 2)} → 상한 적용 -1.2")
groups = SM.aggregate([{"ticker": f"T{i}", "name": f"T{i}", "sector": "semi", "market_cap": cap, "change_pct": c_, "price": 1}
                       for i, (cap, c_) in enumerate(zip([600] + [50] * 8, chg))], [("semi", "반도체")])
check(groups[0]["change_pct"] == -1.2 and groups[0]["basis"] == "cap_weighted" and groups[0]["market_cap"] == 1000,
      f"섹터맵 당일 집계도 같은 상한 (basis 'cap_weighted' 유지) → {groups[0]['change_pct']}")
g3 = SM.aggregate([{"ticker": f"K{i}", "name": "", "sector": "tel", "market_cap": cap, "change_pct": c_, "price": 1}
                   for i, (cap, c_) in enumerate([(900, 3.0), (50, 0.0), (50, 0.0)])], [("tel", "통신")])
check(g3[0]["change_pct"] == 1.0 and g3[0]["basis"] == "simple", "섹터맵: 3종목 섹터(KR 통신 등)는 동일 가중 → basis 'simple'")
sr = MR.sector_returns([{"sector": "semi", "ret20": c_, "market_cap": cap} for cap, c_ in zip([600] + [50] * 8, chg)], "ret20", "20일")
check(sr["semi"]["ret_pct"] == -1.2 and sr["semi"]["basis"] == "20일", "20일 대섹터 집계(get_sector_returns_20d)도 같은 상한 · basis 그대로")

# ── 2) leading_themes (유효 4종목↑ · 20일 상승 60%↑ · strength 정렬) ──────────────────
lt = MR.leading_themes(tm)
# A: 3종목 → 제외 · B: 2종목 → 제외 · C: 20일 대표 -1 → 제외 · D: 4종목, 3/4 = 75% · 20일 5.0 → 통과
check([x["id"] for x in lt] == ["zz_d"] and lt[0]["rank"] == 1 and lt[0]["adv20_ratio"] == 75.0,
      f"N≤3 테마(A · B)는 20일 수익률이 높아도 제외 → {[(x['id'], x['ret20'], x['adv20_ratio']) for x in lt]}")
check(lt[0]["strength"] == round(5.0 * (0.5 + 0.5 * 0.75), 2) and lt[0]["tickers"] == ["ZZD1", "ZZD2", "ZZD3", "ZZD4"],
      f"strength = ret20 × (0.5 + 0.5 × 상승 비율) = {lt[0]['strength']} · 대표주 티커 목록")


def mk(id_, r20s):
    th = {"id": id_, "name": id_, "market": "US", "tickers": [f"{id_}{i}" for i in range(len(r20s))]}
    return th, {f"{id_}{i}": {"ret20": v} for i, v in enumerate(r20s)}


cases = [mk("half", [10, 9, -1, -2]),                 # 상승 50% → 60% 미달 제외
         mk("p60", [6, 5, 4, -1, -2]),                # 상승 60% 경계 → 통과 (중앙값 4)
         mk("broad", [5, 4, 3, 3, 2]),                # 100% · 중앙값 3 → strength 3.0
         mk("narrow", [20, 12, 8, -1, -3])]           # 60% · 중앙값 8 → strength 6.4
ths, sn = [c_[0] for c_ in cases], {k: v for c_ in cases for k, v in c_[1].items()}
lt2 = MR.leading_themes(MR.build_theme_map(ths, sn), top_n=5)
check("half" not in [x["id"] for x in lt2], "20일 동반 상승 50%(< 60%) 테마는 가점 대상 제외")
check([x["id"] for x in lt2] == ["narrow", "p60", "broad"] and [x["strength"] for x in lt2] == [6.4, 3.2, 3.0],
      f"60% 경계 포함 · strength 내림차순 → {[(x['id'], x['ret20'], x['adv20_ratio'], x['strength']) for x in lt2]}")
check([x["id"] for x in MR.leading_themes(MR.build_theme_map([mk("s", [9, 9, 9])[0]], mk("s", [9, 9, 9])[1]))] == [],
      "3종목 테마는 100% 상승이어도 제외 (N ≥ 4)")
check(MR.leading_themes([]) == [] and MR.leading_themes(None) == [], "입력 없으면 []")
tbt = MR.theme_by_ticker(lt2 + [{"rank": 9, "id": "zz_x", "name": "X", "ret20": 1, "tickers": ["NARROW0"]}])
check(tbt["NARROW0"]["id"] == "narrow" and tbt["BROAD1"]["id"] == "broad", "theme_by_ticker: 여러 테마 소속이면 순위 높은 테마 · 대문자 키")
check(MR.theme_line(lt[0]) == "세부 강세 테마: 테마D (20일 +5.0%)" and MR.theme_line(None) == "", f"프롬프트 문구: {MR.theme_line(lt[0])}")

# ── 3) combined_bonus ───────────────────────────────────────────────────────────────
li, ti = {"rank": 1}, {"rank": 1}
check([MR.combined_bonus(70, li, None), MR.combined_bonus(70, None, ti), MR.combined_bonus(70, li, ti), MR.combined_bonus(70, None, None)]
      == [76, 74, 76, 70], "섹터 +6 · 테마 +4 · 둘 다 +6(합산 10 아님) · 없음 0")
check(MR.combined_bonus(98, None, ti) == 100 and MR.combined_bonus(99, li, ti) == 100, "상한 100")
check(MR.THEME_BONUS == 4 and MR.LEADING_BONUS == 6, "가산점 상수 (테마 4 · 섹터 6)")

# ── 4) get_theme_map (DB 스냅샷 · 30분 캐시) ─────────────────────────────────────────
Snap = A.ScreenerSnapshot
saved_list, saved_buzz = MR._THEMES["list"], MR._theme_buzz
with A.app.app_context():
    try:
        Snap.query.filter(Snap.ticker.like("ZZ%")).delete(synchronize_session=False)
        for t, v in SN.items():
            A.db.session.add(Snap(ticker=t, name=v["name"], market="US", price=v["price"], change_pct=v["change_pct"], ret20=v["ret20"]))
        A.db.session.commit()
        MR._THEMES["list"] = TH + [{"id": "zz_k", "name": "한국테마", "market": "KR", "tickers": ["ZZA1"]}]
        MR._theme_buzz = lambda ths: {"zz_a": 2.4}
        MR._CACHE["themes"].clear()
        with NoNet() as nn:
            g1 = MR.get_theme_map("US", now=1000.0)
        check(nn.calls == [], "get_theme_map: 외부 호출 0 (스냅샷 DB 만)")
        check([x["id"] for x in g1] == ["zz_a", "zz_c", "zz_d", "zz_b"] and g1[0]["is_hot_news"] and g1[0]["members"][0]["name"] == "에이1",
              "DB 스냅샷 → 시장(US) 테마만 · 등락률 순 · 🔥 · 종목명")
        Snap.query.filter_by(ticker="ZZA1").update({"change_pct": -9.0})
        A.db.session.commit()
        check(MR.get_theme_map("US", now=1000.0 + 29 * 60)[0]["change_pct"] == 3.0, "30분 안: 캐시 값 그대로")
        check(next(x for x in MR.get_theme_map("US", now=1000.0 + 31 * 60) if x["id"] == "zz_a")["change_pct"] == -1.0,
              "30분 지나면 재계산")
        Snap.query.filter_by(ticker="ZZA1").update({"change_pct": 4.0})
        A.db.session.commit()
        check(MR.get_theme_map("US", force=True)[0]["change_pct"] == 3.0, "force=True → 즉시 재계산")
        MR._CACHE["themes"].clear()
        MR.get_theme_map("US", now=5000.0)
        check(MR.leading_theme_for("ZZD2")["id"] == "zz_d" and MR.leading_theme_for("ZZC1") is None and MR.leading_theme_for("zzd1")["id"] == "zz_d"
              and MR.leading_theme_for("ZZA1") is None,
              "leading_theme_for: 강세 테마 대표주면 항목 · 아니면 None (소문자 티커도)")
        saved_q = Snap.query
        MR._CACHE["themes"]["US"]["ts"] = 0
        type(Snap).query = property(lambda s: (_ for _ in ()).throw(RuntimeError("db down")))
        try:
            g_err = MR.get_theme_map("US", now=10 ** 9)
        finally:
            del type(Snap).query
        check([x["id"] for x in g_err] == ["zz_a", "zz_c", "zz_d", "zz_b"], "DB 오류 → rollback 후 이전 캐시 값")
        MR._CACHE["themes"].clear()
        type(Snap).query = property(lambda s: (_ for _ in ()).throw(RuntimeError("db down")))
        try:
            check(MR.get_theme_map("US") == [], "DB 오류 · 캐시 없음 → []")
        finally:
            del type(Snap).query
        MR.reset_cache()
        check(MR._CACHE["themes"] == {}, "reset_cache 가 테마 캐시도 비움")
        # 4-b) 섹터맵 실시간 시세 오버레이 · updated_at 동기화
        saved_mem, saved_get = dict(SM._MEM), SM.get
        try:
            Snap.query.filter_by(ticker="ZZA1").update({"change_pct": 4.0, "price": 10.0})
            A.db.session.commit()
            SM._MEM["US"] = {"market": "US", "updated_at": "2026-12-04T01:00:00Z",
                             "groups": [{"key": "semi", "members": [{"ticker": "ZZA1", "price": 12.5, "change_pct": 9.0},
                                                                    {"ticker": "ZZA2", "price": 21.0, "change_pct": 5.0},
                                                                    {"ticker": "NOTHEME", "price": 1.0, "change_pct": 1.0}]}]}
            MR._CACHE["themes"].clear()
            with NoNet() as nn:
                gl = MR.get_theme_map("US", now=7000.0)
            za = next(x for x in gl if x["id"] == "zz_a")
            zm = {m["ticker"]: m for m in za["members"]}
            check(nn.calls == [] and zm["ZZA1"]["price"] == 12.5 and zm["ZZA1"]["change_pct"] == 9.0 and zm["ZZA2"]["price"] == 21.0
                  and zm["ZZA3"]["price"] == 30.0 and zm["ZZA3"]["change_pct"] == 3.0,
                  f"섹터맵 최신 price · change_pct 우선 (없는 종목은 ScreenerSnapshot 폴백) ({zm['ZZA1']})")
            check(za["change_pct"] == 5.0 and za["ret20"] == 6.0 and za["adv_count"] == 3,
                  f"테마 당일 = 실시간 중앙값 [9,5,3] → 5.0 · 20일은 ScreenerSnapshot ret20 유지 6.0 ({za['change_pct']}, {za['ret20']})")
            SM._MEM["US"]["groups"][0]["members"][0]["change_pct"] = -5.0          # 같은 updated_at → 30분 안 캐시
            check(next(x for x in MR.get_theme_map("US", now=7060.0) if x["id"] == "zz_a")["members"][0]["change_pct"] == 9.0,
                  "섹터맵 updated_at 그대로면 30분 안 캐시 유지")
            SM._MEM["US"] = dict(SM._MEM["US"], updated_at="2026-12-04T01:15:00Z")
            g2 = MR.get_theme_map("US", now=7120.0)
            z2 = {m["ticker"]: m for m in next(x for x in g2 if x["id"] == "zz_a")["members"]}
            check(z2["ZZA1"]["change_pct"] == -5.0 and MR._CACHE["themes"]["US"]["sector_updated_at"] == "2026-12-04T01:15:00Z"
                  and MR._CACHE["themes"]["US"]["ts"] == 7120.0,
                  f"섹터맵 updated_at 갱신 → 30분 TTL 안이라도 즉시 새 가격으로 재계산 ({z2['ZZA1']['change_pct']})")
            SM.get = lambda m: 1 / 0
            MR._CACHE["themes"].clear()
            g3 = MR.get_theme_map("US", now=7200.0)
            z3 = {m["ticker"]: m for m in next(x for x in g3 if x["id"] == "zz_a")["members"]}
            check(z3["ZZA1"]["price"] == 10.0 and z3["ZZA1"]["change_pct"] == 4.0 and MR._CACHE["themes"]["US"]["sector_updated_at"] is None,
                  "섹터맵 오류 → ScreenerSnapshot 만으로 폴백")
        finally:
            SM.get = saved_get
            SM._MEM.clear()
            SM._MEM.update(saved_mem)
            MR._CACHE["themes"].clear()
    finally:
        MR._THEMES["list"], MR._theme_buzz = saved_list, saved_buzz
        MR._CACHE["themes"].clear()

# ── 5) /api/market/sectormap themes ───────────────────────────────────────────────────
SNAP = {"market": "US", "updated_at": "2026-12-03T00:00:00Z", "groups": [{"key": "semi", "name": "반도체", "market_cap": 1e12,
        "change_pct": 1.0, "advancing_count": 1, "total_count": 1, "members": []}]}
before = copy.deepcopy(SNAP)
orig = (SM.get, MR.get_theme_map, MR.get_leading, MR.get_sector_returns_20d)
try:
    SM.get = lambda m: SNAP if m == "US" else None
    MR.get_leading = lambda m, force=False, now=None: []
    MR.get_sector_returns_20d = lambda m, force=False, now=None: {}
    MR.get_theme_map = lambda m, force=False, now=None: tm
    with A.app.test_client() as cl, NoNet() as nn:
        j = cl.get("/api/market/sectormap?market=US").get_json()
    check(nn.calls == [], "sectormap: 외부 호출 0")
    check(j["themes"] == tm and j["groups"] == SNAP["groups"], "응답에 themes (테마별 대표주 평균 · 구성 종목)")
    check(j["theme_pool_count"] == len(MR.themes_for("US")) == 24, f"theme_pool_count = 그 시장 세부 테마 전체 수 ({j['theme_pool_count']})")
    check(SNAP == before and "themes" not in SNAP, "원본 섹터맵 캐시 dict 오염 없음")
    MR.get_theme_map = lambda m, force=False, now=None: (_ for _ in ()).throw(RuntimeError("boom"))
    with A.app.test_client() as cl:
        r = cl.get("/api/market/sectormap?market=US")
    check(r.status_code == 200 and r.get_json()["themes"] == [] and r.get_json()["groups"] == SNAP["groups"], "테마 계산 실패 → themes [] · 섹터맵 정상")
finally:
    SM.get, MR.get_theme_map, MR.get_leading, MR.get_sector_returns_20d = orig

# ── 6) 봇 배치 통합 ───────────────────────────────────────────────────────────────────
AS_OF = date(2026, 11, 19)
tickers = ["ZZTH", "ZZTB", "ZZTN"]          # 테마만 · 섹터+테마 · 둘 다 아님


def feat(**kw):
    base = dict(date=AS_OF, close=101.0, open=100.0, high=101.5, low=99.5, prev_close=100.5, ma5=101.0, ma20=100.5, ma60=96.0,
                prev_ma20=99.9, rsi=60.0, prev_rsi=49.0, macd=0.2, macd_signal=0.3, macd_hist=-0.1, prev_macd_hist=-0.12, macd_up=True,
                macd_golden=True, macd_dead=False, cloud_top=97.0, above_cloud=True, bb_pos=55.0, prev_bb_pos=52.0, atr=2.0,
                vol_ratio=1.8, low20=96.0, high60=120.0, bullish_candle=True, chg_pct=0.5, market="US")
    base.update(kw)
    return base


def make_df(n=120):
    idx = pd.bdate_range(end=AS_OF, periods=n)
    cc = np.linspace(90, 101, n)
    return pd.DataFrame({"Open": cc, "High": cc * 1.01, "Low": cc * 0.99, "Close": cc, "Volume": np.full(n, 5e6)}, index=idx)


feats = {t: feat() for t in tickers}
data = {t: make_df() for t in tickers}
lead_us = [{"rank": 1, "sector": "zz_lead", "name": "시험섹터", "ret_pct": 7.5, "count": 5, "basis": "20일"}]
lead_th = [{"rank": 1, "id": "zz_hot", "name": "시험테마", "sector": "시험", "market": "US", "ret20": 12.34, "adv20_ratio": 80.0,
            "tickers": ["ZZTH", "ZZTB"]}]
seen, blog = [], []
saved = {k: getattr(BE, k) for k in ("compute_features", "fundamentals", "_news_for", "_drop_unfinished_bar", "universe", "_final_check")}
saved_d = {k: BE.D.get(k) for k in ("on_features", "snapshot_earnings", "earnings_peek", "recent_disclosures", "split_market",
                                    "drop_decision", "leading_themes")}
saved_cb, saved_map, saved_sleep = MR.combined_bonus, dict(MR._universe()[0]), BE.time.sleep
with A.app.app_context():
    try:
        MR._universe()[0].update({"ZZTB": ("US", "zz_lead"), "ZZTH": ("US", "zz_other"), "ZZTN": ("US", "zz_other")})
        BE.compute_features = lambda df, _m={id(v): k for k, v in data.items()}: dict(feats[_m[id(df)]])
        BE.fundamentals = lambda t, df: {"fund_score": 90, "factors": {}, "dcf_fair": 150, "analyst_target": 150, "earnings_date": None}
        BE._news_for = lambda t: []
        BE._drop_unfinished_bar = lambda m, dd: dd
        BE.universe = lambda m: [(t, t) for t in tickers]
        BE.time.sleep = lambda s: None
        BE._final_check = lambda st, path, x, fd, a_, vix, as_of: (seen.append((st["key"], x.get("ticker"))), "시험 중단")[1]
        MR.combined_bonus = lambda qs, li_, ti_: (blog.append((qs, saved_cb(qs, li_, ti_), bool(li_), bool(ti_))), saved_cb(qs, li_, ti_))[1]
        BE.D.update(on_features=None, snapshot_earnings=lambda ts: {}, earnings_peek=lambda t: None, recent_disclosures=lambda t: [],
                    split_market=None, drop_decision=None, leading_themes=lambda m, force=False: lead_th)
        with NoNet() as nn:
            res = BE.run_market("US", dry_run=True, tickers=tickers, data=data, vix=18.0,
                                macro={"regime": "neutral", "label": "중립", "score": 0, "line": ""},
                                leading=lead_us, bull={"on": False})
        check(nn.calls == [], "배치(세부 테마 포함): 외부 호출 0")
        # v2 PR 3: 활성 봇(B4 두 봇 · 주도주 · 코어-위성)은 주도 섹터 · 세부 테마 가산을 쓰지 않는다 (은퇴한 안정형만 남은 경로)
        check(blog == [] and not any(k in (res.get("theme_hits") or {}) for k in BE.V2_RESET_KEYS)
              and not any(k in (res.get("leading_hits") or {}) for k in BE.V2_RESET_KEYS),
              f"v2 활성 봇: 섹터 · 테마 가산 미적용 → theme_hits {res.get('theme_hits')} · leading_hits {res.get('leading_hits')}")
        check(res["leading_themes"] == [{k: lead_th[0][k] for k in ("rank", "id", "name", "ret20", "adv20_ratio")}],
              "실행 로그(summary)에 세부 강세 테마 Top 2 기록")
        tbt = MR.theme_by_ticker(lead_th)
        ctx = BE._ctx_line("US", "ZZTH", {"line": ""}, {z["sector"]: z for z in lead_us}, tbt)
        check(ctx == "세부 강세 테마: 시험테마 (20일 +12.3%)", f"주도 섹터 줄이 없어도 테마 줄 단독 → {ctx}")
        ctx2 = BE._ctx_line("US", "ZZTB", {"line": "매크로 중립"}, {z["sector"]: z for z in lead_us}, tbt)
        check("주도 섹터 1위" in ctx2 and ctx2.endswith("세부 강세 테마: 시험테마 (20일 +12.3%)"), f"섹터 + 테마 둘 다 → {ctx2}")
        check(BE._ctx_line("US", "ZZTN", {"line": ""}, {}, tbt) is None, "어느 쪽도 아니면 컨텍스트 없음")
        check(BE._ctx_line("US", "ZZTH", {"line": ""}, {}) is None, "theme_by_t 를 안 넘기는 예전 호출도 그대로 동작")
    finally:
        for k, v in saved.items():
            setattr(BE, k, v)
        BE.D.update(saved_d)
        BE.time.sleep = saved_sleep
        MR.combined_bonus = saved_cb
        for t in tickers:
            MR._universe()[0].pop(t, None)
        MR._universe()[0].update(saved_map)
        Snap.query.filter(Snap.ticker.like("ZZ%")).delete(synchronize_session=False)
        A.db.session.commit()

# ── 6) data/theme_universe.json 정합성 (실제 파일 · 네트워크 없음)
print("\n[6] data/theme_universe.json 정합성")
import json as _json
_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
with open(os.path.join(_root, "data", "theme_universe.json"), encoding="utf-8") as _f:
    _TU = _json.load(_f)
with open(os.path.join(_root, "data", "sector_universe.json"), encoding="utf-8") as _f:
    _SU = _json.load(_f)
_themes = _TU["themes"]
_ORIG_IDS = {
    "kr_ssb", "kr_glass_sub", "kr_fuelcell", "kr_mlcc", "kr_hbm", "kr_humanoid", "kr_smr", "kr_defense",
    "kr_ship", "kr_grid", "kr_obesity", "kr_autonomous", "kr_space", "kr_battery_mat", "kr_semi_equip",
    "kr_kbeauty", "kr_kfood", "kr_ent", "kr_cdmo", "kr_game",
    "us_ai_power", "us_smr", "us_humanoid", "us_quantum", "us_glp1", "us_robotaxi", "us_ssb", "us_cyber",
    "us_space", "us_defense", "us_ai_chip", "us_ai_software",
    "kr_bank", "kr_broker", "kr_auto", "kr_medtech", "kr_telecom_eq",
    "us_semi_equip", "us_network", "us_storage", "us_bigtech", "us_fintech", "us_payments", "us_banks", "us_energy",
    "us_travel", "us_medtech", "us_retail", "us_ecommerce",
}
_ids = [t["id"] for t in _themes]
check(_ORIG_IDS <= set(_ids) and len(_ids) == len(set(_ids)), f"49개 테마 id 전부 유지 · id 중복 없음 ({len(_ids)}개)")
check(sum(t["market"] == "KR" for t in _themes) == 25 and sum(t["market"] == "US" for t in _themes) == 24,
      "한국 25 · 미국 24 (전체 49)")
_badsec = [(t["id"], t["sector"]) for t in _themes if t["sector"] not in {n for _, n in _SU["sectors"][t["market"]]}]
check(not _badsec, f"모든 sector 가 그 시장의 한글 대섹터 이름 → 아닌 것 {_badsec}")
check(all(t.get("query") and t.get("name") for t in _themes), "모든 테마에 name · query")
_missing = [(t["id"], x) for t in _themes for x in t["tickers"] if x not in _SU[t["market"]]]
check(not _missing, f"모든 티커가 data/sector_universe.json[market] 안 (외부 시세 호출 증가 0) → 없는 것 {_missing}")
_small = [(t["id"], len(t["tickers"])) for t in _themes if len(t["tickers"]) < 5]
check(not _small, f"모든 테마 5종목 이상 (N<4 자동 탈락 0건) → 미달 {_small}")
_big = [(t["id"], len(t["tickers"])) for t in _themes if len(t["tickers"]) > 10]
check(not _big, f"테마당 10종목 이하 → 초과 {_big}")
_dup = [t["id"] for t in _themes if len(t["tickers"]) != len(set(t["tickers"]))]
check(not _dup, f"테마 안 중복 티커 0건 → {_dup}")
from collections import Counter as _Counter
_cnt = _Counter(x for t in _themes for x in t["tickers"])
_over = {k: v for k, v in _cnt.items() if v > 3}
check(not _over, f"한 종목이 3개 초과 테마에 들어가지 않음 → {_over}")
_byid = {t["id"]: set(t["tickers"]) for t in _themes}
_ov = len(_byid["us_smr"] & _byid["us_ai_power"]) / len(_byid["us_smr"])
check(_ov <= 0.5, f"US SMR 원전 ↔ AI 데이터센터·전력 겹침 50% 이하 ({_ov:.0%})")
check(sum(len(t["tickers"]) >= 7 for t in _themes) >= 20, "대부분(20개↑) 테마가 7종목 이상 → 절사평균 작동")

# ── 7) 자동 포착 세부업종 (auto_subsector_themes) ─────────────────────────────────────────
print("\n[7] 자동 포착 세부업종")
saved_subs = MR._SUBS["map"]


def sub(id_, n, sec="bio"):
    return {"id": f"auto_kr_{id_}", "name": id_, "sectors": {f"{id_}{i}": sec for i in range(n)}}


def auto(subs, snaps, fixed=()):
    MR._SUBS["map"] = {"KR": subs}
    try:
        return MR.auto_subsector_themes("KR", list(fixed), snaps)
    finally:
        MR._SUBS["map"] = saved_subs


def sn_of(id_, chg, r20=None, caps=None):
    n = len(chg)
    return {f"{id_}{i}": {"name": f"{id_}{i}", "price": 1.0, "change_pct": chg[i], "ret20": (r20 or [0.0] * n)[i],
                          "market_cap": (caps or [1.0] * n)[i]} for i in range(n)}


def fixed_of(tks):
    return MR.build_theme_map([{"id": "kr_fix", "name": "고정", "market": "KR", "sector": "반도체", "tickers": tks}], {})


try:
    hit = auto([sub("bt", 5)], sn_of("bt", [4, 3.5, 3.5, 3, -1], [1, 1, 1, 1, 1]))
    check(len(hit) == 1 and hit[0]["auto_basis"] == "today" and hit[0]["is_auto"] is True and hit[0]["change_pct"] == 3.5
          and hit[0]["breadth"] == 80.0, "순환매 급등(+3.5% · 상승 80%) → 포착 (today)")
    base_keys = set(fixed_of(["A"])[0])
    check(set(hit[0]) == base_keys | {"is_auto", "auto_basis"} and hit[0]["is_hot_news"] is False and hit[0]["buzz_ratio"] is None
          and hit[0]["market"] == "KR" and hit[0]["sector"] == "바이오·헬스케어" and hit[0]["ret20_count"] == 5 and hit[0]["adv20_count"] == 5
          and len(hit[0]["members"]) == 5, "항목 모양 = 고정 테마와 같은 키 + is_auto · auto_basis (sector 는 한글)")
    check(auto([sub("bt", 5)], sn_of("bt", [30, -1, -1, -1, -1], [49, -1, -1, -1, -1])) == [],
          "상승 1/5종목(단순 평균은 20일 +9%) → 탈락")
    check(auto([sub("bt", 5)], sn_of("bt", [0] * 5, [20, 12, 9, -1, -2])) == [], "20일 대표 +9% 라도 상승 3/5(60%) → 탈락")
    check(auto([sub("bt", 5), sub("cc", 8)], {**sn_of("bt", [0.5] * 5, [2] * 5), **sn_of("cc", [0.5] * 8, [3] * 8)}) == [],
          "평소 장세(+0.5%) → []")
    many = auto([sub(k, 5) for k in ("s1", "s2", "s3", "s4")],
                {**sn_of("s1", [3.5] * 5), **sn_of("s2", [5] * 5), **sn_of("s3", [2.5] * 5), **sn_of("s4", [0.1] * 5, [16.4] * 5)})
    check([(x["name"], x["auto_basis"]) for x in many] == [("s2", "today"), ("s4", "20d")],
          "여러 업종 급등 → 최대 2개, max(당일, 20일/4) 순 (5.0 · 16.4/4 · 3.5 · 2.5)")
    edge = lambda c_, r_, n=10, up=7: bool(auto([sub("e", n)], sn_of("e", [c_] * up + [-1] * (n - up), [r_] * up + [-1] * (n - up))))
    check([auto([sub("e", 4)], sn_of("e", [v] * 4)) != [] for v in (2.0, 1.99)] == [True, False]
          and [auto([sub("e", 4)], sn_of("e", [0] * 4, [v] * 4)) != [] for v in (8.0, 7.99)] == [True, False]
          and edge(5, 0) and not edge(5, 0, up=6), "경계: 당일 2.0% · 20일 8.0% · 상승 70% 는 포함, 바로 아래는 탈락")
    check(auto([sub("t", 3)], sn_of("t", [9] * 3)) == [] and auto([sub("t", 5)], sn_of("t", [9, 9, 9, None, None])) == []
          and auto([sub("t", 5)], sn_of("t", [0] * 5, [20, 20, 20, None, None])) == [] and auto([sub("t", 5)], {}) == [],
          "유효 종목 4개 미만(값 없음 포함) → 탈락")
    both = auto([sub("b", 4)], sn_of("b", [5] * 4, [20] * 4))
    check(both[0]["auto_basis"] == "20d", "당일 · 20일을 모두 채우면 20d")

    big = sn_of("g", [5] * 45, caps=[100 - i for i in range(45)])
    ten = [f"g{i}" for i in range(30, 40)]                    # 시총 상위 10종목 밖에 있는 테마
    check(auto([sub("g", 45, "semi")], big, fixed_of(ten)) == [], "45종목 업종이 10종목 테마를 품고 있으면 탈락 (시총 상위로 줄이기 전 기준)")
    capd = auto([sub("g", 45, "semi")], dict(big, g44=dict(big["g44"], market_cap=999.0)))
    check({m["ticker"] for m in capd[0]["members"]} == {"g44"} | {f"g{i}" for i in range(9)}, "12종목 초과 → 시총 상위 10종목만")
    check(len(auto([sub("g", 12)], sn_of("g", [5] * 12))[0]["members"]) == 12, "12종목은 그대로")
    ov = lambda k: auto([sub("o", 8)], sn_of("o", [5] * 8), fixed_of([f"o{i}" for i in range(k)] + [f"z{i}" for i in range(6 - k)]))
    check(ov(3) == [] and len(ov(2)) == 1, "겹침 3/6 = 50% → 탈락 · 2/6 → 통과")
    mix = {"id": "auto_kr_m", "name": "m", "sectors": {"m0": "auto", "m1": "bio", "m2": "bio", "m3": "bio", "m4": "auto"}}
    check(auto([mix], sn_of("m", [5] * 5))[0]["sector"] == "바이오·헬스케어", "대섹터가 섞이면 많은 쪽")

    # 강세 테마(leading_themes): 당일만 오른 항목 제외 · 20일 항목은 포함
    td = auto([sub("bt", 5)], sn_of("bt", [5] * 5, [6, 6, 6, 6, 6]))
    d20 = auto([sub("dd", 5)], sn_of("dd", [0] * 5, [12] * 5))
    check(td[0]["auto_basis"] == "today" and MR.leading_themes(td) == [] and MR.leading_themes([dict(td[0], auto_basis=None)]) != [],
          "auto_basis='today' 는 20일 +6% · 상승 100% 여도 주도 테마에서 제외")
    lead = MR.leading_themes(td + d20)
    check([x["id"] for x in lead] == ["auto_kr_dd"] and lead[0]["rank"] == 1, "auto_basis='20d' 는 주도 테마 후보")

    # 실제 이름표 · 유니버스
    with open(os.path.join(_root, "data", "subsector_names.json"), encoding="utf-8") as _f:
        _NM = _json.load(_f)
    MR._SUBS["map"] = None
    real = {m: MR._subsectors(m) for m in ("KR", "US")}
    raw = {m: {v.get(k) for v in _SU[m].values()} for m, k in (("KR", "industry"), ("US", "sub"))}
    check(all((k in raw["KR"]) != (k in raw["US"]) for k in _NM), "이름표의 업종 원문이 모두 유니버스에 있음")
    for m in ("KR", "US"):
        pairs = {(v["id"], v["name_ko"]) for k, v in _NM.items() if k in raw[m]}
        check(len(pairs) == len({i for i, _ in pairs}) == len({n for _, n in pairs}) == len(real[m]), f"{m}: id ↔ 한글명 1:1 ({len(pairs)}개)")
        check(not {n for _, n in pairs} & {t["name"] for t in _themes if t["market"] == m}, f"{m}: 고정 테마와 같은 이름 없음")
        check(not any(s_ == "etc" for x in real[m] for s_ in x["sectors"].values()), f"{m}: 지주·기타 종목 없음")
    _all = [x["id"] for m in real for x in real[m]] + _ids
    check(len(_all) == len(set(_all)), "자동 항목 id 는 한국 · 미국 · 고정 테마를 통틀어 유일")
    check("복합기업" not in _NM and not {"028260.KS", "001120.KS"} & {t for x in real["KR"] for t in x["sectors"]}, "표에 없는 업종(복합기업 · 무역회사) 제외")
    for m in ("KR", "US"):                                    # 전 종목 급등: 실제 고정 테마와 겹치지 않는 업종만 최대 2개
        allup = {t: {"change_pct": 5.0, "ret20": 1.0, "market_cap": 1.0} for t in _SU[m]}
        fx = MR.build_theme_map(MR.themes_for(m), allup)
        au = MR.auto_subsector_themes(m, fx, allup)
        check(len(au) == 2 and all(4 <= len(x["members"]) <= 12 for x in au)
              and all(len({z["ticker"] for z in x["members"]} & {z["ticker"] for z in f["members"]}) * 2 < min(len(x["members"]), len(f["members"]))
                      for x in au for f in fx), f"{m} 전 종목 급등 → {[x['name'] for x in au]}")

    # get_theme_map: 실시간 등락률로 포착 · 다른 시장 행 미사용 · 실패해도 고정 테마 유지
    saved_get2, saved_auto = SM.get, MR.auto_subsector_themes
    saved_list, saved_buzz = MR._THEMES["list"], MR._theme_buzz
    with A.app.app_context():
        try:
            for i in range(5):
                A.db.session.add(Snap(ticker=f"ZZS{i}", name=f"에스{i}", market="KR", price=1.0, change_pct=0.0, ret20=1.0, market_cap=5.0))
            A.db.session.commit()
            MR._THEMES["list"] = [{"id": "zz_f", "name": "고정", "market": "KR", "sector": "반도체", "tickers": ["ZZF1"]}]
            MR._theme_buzz = lambda ths: {}
            MR._SUBS["map"] = {m: [{"id": f"auto_{m.lower()}_zz", "name": "시험업종", "sectors": {f"ZZS{i}": "semi" for i in range(5)}}] for m in ("KR", "US")}
            SM.get = lambda m: {"updated_at": "x", "groups": [{"members": [{"ticker": f"ZZS{i}", "price": 2.0, "change_pct": 4.0} for i in range(5)]}]}
            MR._CACHE["themes"].clear()
            with NoNet() as nn:
                gk, gu = MR.get_theme_map("KR"), MR.get_theme_map("US")
            check([x["id"] for x in gk] == ["auto_kr_zz", "zz_f"] and gk[0]["change_pct"] == 4.0 and gk[0]["members"][0]["price"] == 2.0
                  and nn.calls == [], "get_theme_map: 섹터맵 실시간 등락률로 포착 → 등락률 순으로 고정 테마와 함께 · 외부 호출 0")
            check(gu == [] and MR.get_leading_themes("KR") == [], "다른 시장 종목은 안 씀 · today 는 주도 테마 아님")
            MR.auto_subsector_themes = lambda *a_, **k_: 1 / 0
            check([x["id"] for x in MR.get_theme_map("KR", force=True)] == ["zz_f"], "자동 포착이 실패해도 고정 테마는 그대로")
        finally:
            SM.get, MR.auto_subsector_themes = saved_get2, saved_auto
            MR._THEMES["list"], MR._theme_buzz = saved_list, saved_buzz
            Snap.query.filter(Snap.ticker.like("ZZ%")).delete(synchronize_session=False)
            A.db.session.commit()
            MR._CACHE["themes"].clear()
finally:
    MR._SUBS["map"] = saved_subs

# ── 8) 약세 테마 · 주도/약세 겹침 (스크리너 · 추세 셋업 공용) ────────────────────────────────
def _it(i, ret, n=4, pos=4, tk=(), **k):
    return {"id": i, "name": i, "sector": "반도체", "market": "US", "ret20": ret, "ret20_count": n, "adv20_count": pos, "members": [{"ticker": t} for t in tk], **k}


_items = [_it("up", 10.0, tk=("A", "B", "C")), _it("dn", -3.0, pos=1, tk=("C", "D")), _it("dn3", -9.0, n=3, pos=0, tk=("E",)),
          _it("zero", 0.0, tk=("F",)), _it("none", None, n=0, pos=0, tk=("G",)), _it("auto", -5.0, pos=0, tk=("H",), is_auto=True, auto_basis="today")]
check(MR.weak_theme_tickers(_items) == {"C", "D"} and MR.weak_theme_tickers(None) == set(), "약세 테마: 고정 테마 · 20일 < 0 · 4종목↑ 만 (3종목 · 0% · 값 없음 · 자동 포착 제외)")
saved_gtm = MR.get_theme_map
try:
    MR.get_theme_map = lambda m: _items
    _ld, _wk = MR.get_theme_tiers("US")
    check(set(_ld) == {"A", "B", "C"} and _ld["C"]["id"] == "up" and _wk == {"D"}, "주도 · 약세에 모두 속하면 주도가 먼저")
finally:
    MR.get_theme_map = saved_gtm

print(f"\n{passed} passed, {failed} failed")
print("ALL PASS" if not failed else "SOME FAILED")


def test_all_checks_passed():
    assert failed == 0, f"{failed} checks failed (위 ✗ 출력 참고)"


if __name__ == "__main__":
    sys.exit(1 if failed else 0)
