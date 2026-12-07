"""📈 중장기 추세 펀더멘털 45점 안전망 — 봇 · 스크리너 '55일 돌파' 프리셋 · 종목 상세 단위 테스트 (네트워크 없음).

  1) 순수 함수: 점수 출처(배치 펀더멘탈 → 스냅샷) · 45점 판정(None 통과) · 우선순위 정렬 · 종목 상세 tl_fund_ok / entry_ready
  2) (v2 PR 3 에서 제거 — 봇은 중장기 주도주 B2 로 교체)
  3) 스크리너 trend_long 프리셋 (sa-v192 부터 '20일 돌파 + RS'): TrendSetup 종가 > 20일 고가 · rs_pct ≤ 15 · rs_score 순
  5) v1 주간 오답노트 캐시 1회 정리(bot_v2_clean_postmortem) 멱등
  4) 종목 상세 trend_long_plan 재무 주의 분기
로컬 DB 에 'ZZF' 시험 신호 · 스냅샷을 넣으면 끝나고 지운다.
실행:  python tests/test_trend_fund_gate.py      (저장소 루트에서 · pytest 도 가능)
"""
import os
import socket
import sys
from datetime import date, datetime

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
import screening.screener as SC
from analysis import ai_analysis as AA

# ── 1) 순수 함수 ────────────────────────────────────────────────────────────────
check(BE.TREND_FUND_MIN == 45 == SC.TL_FUND_MIN == AA.TL_FUND_MIN, "안전망 기준 45점 — 봇 · 스크리너 · 종목 상세 같은 값")
check(BE.trend_fund_score(62.34, 40) == (62.3, "batch") and BE.trend_fund_score(None, 51) == (51.0, "snapshot")
      and BE.trend_fund_score(None, None) == (None, None), "점수 출처: 배치 펀더멘탈 우선 → 스크리너 스냅샷 → 없음")
check(BE.trend_fund_gate(45) is True and BE.trend_fund_gate(44.9) is False and BE.trend_fund_gate(None) is None,
      "45점 이상 통과 · 미만 제외 · 점수 없음은 None(통과, 거래대금 필터로 방어)")
order = sorted([("c", None, 80), ("a", 72.0, 60), ("d", 55.0, 90), ("e", 72.0, 70)], key=lambda z: BE.trend_priority(z[1], z[2]))
check([z[0] for z in order] == ["e", "a", "d", "c"], f"우선순위: 펀더멘털 높은 순 · 같으면 신뢰도 · 점수 없는 종목은 뒤 → {[z[0] for z in order]}")
check(AA.tl_fund_ok(45) is True and AA.tl_fund_ok(44.6) is False and AA.tl_fund_ok(None) is None, "종목 상세 tl_fund_ok 같은 판정")
p_ok = AA.trend_long_plan(111, 110, 90, 1.5, True, fund_score=72)
p_bad = AA.trend_long_plan(111, 110, 90, 1.5, True, fund_score=38.04)
p_na = AA.trend_long_plan(111, 110, 90, 1.5, True)
check(p_ok["entry_ready"] and p_ok["fund_ok"] is True and p_ok["fund_score"] == 72.0, "돌파 + 거래량 + 지수 + 펀더멘털 72 → 진입 조건 충족")
check(p_bad["signal_state"] == "breakout" and p_bad["entry_ready"] is False and p_bad["fund_ok"] is False and p_bad["fund_score"] == 38.0,
      "55일 돌파여도 펀더멘털 38점(45 미만) → entry_ready False (화면: '55일 돌파 · 재무 주의')")
check(p_na["entry_ready"] is True and p_na["fund_ok"] is None and p_na["fund_min"] == 45, "펀더멘털 자료 없음 → 봇과 같이 통과")
r = {"trend_long_plan": p_bad}
AA.apply_live_price(r, 112.0)
check(r["trend_long_plan"]["fund_score"] == 38.0 and r["trend_long_plan"]["entry_ready"] is False, "실시간가 재계산에도 펀더멘털 판정 유지")
check(A.tl_entry_ready("breakout", True, True, False) is False and A.tl_entry_ready("breakout", True, True, None) is True,
      "/api/analyze 지수 필터 반영 때도 같은 진입 판정(tl_entry_ready)")
c = np.r_[np.linspace(100, 120, 99), 125.0]
dfi = pd.DataFrame({"Open": c, "High": c * 1.01, "Low": c * 0.99, "Close": c, "Volume": np.full(100, 1e6)},
                   index=pd.bdate_range("2026-01-01", periods=100))
dcf = SC.donchian_fields(dfi)
tf = BE.trend_feats(dfi)
check(abs(dcf["dc55_high"] - tf["high55_prev"]) < 1e-9 and abs(dcf["dc20_low"] - tf["low20_prev"]) < 1e-9 and dcf["dc_close"] == 125.0,
      f"스냅샷 donchian_fields = 봇 trend_feats (마지막 봉 제외) · dc_close = 마지막 종가 → {dcf}")
check(SC.donchian_fields(dfi.iloc[:40]) == {"dc55_high": None, "dc20_low": None, "dc_close": None}, "봉 56개 미만 → None")
check(all(k in SC.tech_fields({"close": 125.0}, dfi) for k in ("dc55_high", "dc20_low", "dc_close")),
      "봇 배치 → 스크리너 기술 지표 반영(tech_fields)에 dc 3필드 포함 (추가 호출 0)")

# (2) 봇 배치 검사는 v2 PR 3 에서 trend_long 봇이 '중장기 주도주'(B2, RS 순위)로 바뀌어 제거 — tests/test_bot_v2_pr3.py

# ── 3) 스크리너 trend_long 프리셋 → v2 '20일 돌파 + RS' (sa-v192) ─────────────────────────
M, T = A.ScreenerSnapshot, A.TrendSetup
#        ticker   close  high20  rs_pct rs_rank rs_score → 기대
ROWS = [("ZZFS1", 106.0, 100.0, 3.0, 2, 40.0),     # 돌파 · 상위 3% · 점수 40
        ("ZZFS2", 104.0, 100.0, 15.0, 9, 25.0),    # 돌파 · 상위 15% (경계 포함) · 25
        ("ZZFS3", 99.0, 100.0, 2.0, 1, 50.0),      # 20일 고가 미돌파 → 제외
        ("ZZFS4", 110.0, 100.0, 16.0, 10, 22.0),   # 돌파지만 RS 16% → 제외
        ("ZZFS5", 101.0, 100.0, 8.0, 5, 33.0),     # 돌파 · 8% · 33
        ("ZZFS6", 120.0, 100.0, None, None, None),  # RS 없음 → 제외
        ("ZZFS7", 100.0, 100.0, 1.0, 1, 60.0)]     # 종가 = 고가 (초과 아님) → 제외
with A.app.app_context():
    for X in (M, T):
        X.query.filter(X.ticker.like("ZZFS%")).delete(synchronize_session=False)
    A.db.session.commit()
    try:
        for t, c, h, pc, rk, sc in ROWS:
            A.db.session.add(M(ticker=t, name=t, market="US", price=c, change_pct=0.5, market_cap=1e9, volume_ratio=1.0,
                               fundamental_score=50.0, dc55_high=200.0, updated_at=datetime.utcnow()))
            A.db.session.add(T(ticker=t, name=t, market="US", price=c, high20=h, rs_pct=pc, rs_rank=rk, rs_score=sc,
                               computed_at=datetime.utcnow()))
        A.db.session.commit()
        rmap = SC.rs20_map("US")
        check({k for k in rmap if k.startswith("ZZFS")} == {"ZZFS1", "ZZFS2", "ZZFS5"},
              f"rs20_map: 종가 > 20일 고가 · rs_pct ≤ 15 만 → {sorted(k for k in rmap if k.startswith('ZZFS'))}")
        out = SC.query({"preset": "trend_long", "market": "US", "limit": 200})
        items = [x for x in out["items"] if x["ticker"].startswith("ZZFS")]
        got = [x["ticker"] for x in items]
        check(got == ["ZZFS1", "ZZFS5", "ZZFS2"], f"포함 · rs_score 내림차순 (40 > 33 > 25) → {got}")
        r1 = items[0]["rs20"]
        check(r1["rs_pct"] == 3.0 and r1["rs_rank"] == 2 and r1["dist_high20_pct"] == 6.0,
              f"근거 배지 값: 20일 돌파 +6% · RS 상위 3% · 2위 {r1}")
        check(out["preset"]["badges"] == "trend" and out["preset"]["name"] == "20일 돌파 + RS" and out["preset"]["emoji"] == "📈",
              "프리셋 메타: 📈 20일 돌파 + RS · 근거 배지 종류 trend")
        check((out.get("rs_meta") or {}).get("rs_pct_max") == 15 and out["rs_meta"]["ranked"] >= 5, f"rs_meta {out.get('rs_meta')}")
        check(SC.query({"preset": "earnings_beat", "market": "US", "limit": 5}).get("rs_meta") is None, "다른 프리셋은 rs_meta 없음")
        with A.app.test_client() as cl:
            meta = cl.get("/api/screener/meta").get_json()
            j = cl.get("/api/screener?preset=trend_long&market=US&limit=200").get_json()
        check(len(meta["presets"]) >= 9 and meta["presets"][8]["key"] == "trend_long" and meta["presets"][8]["name"] == "20일 돌파 + RS",
              f"9번째 프리셋 20일 돌파 + RS (키 trend_long 유지, 전체 {len(meta['presets'])}개)")
        check([x["ticker"] for x in j["items"] if x["ticker"].startswith("ZZFS")] == got, "/api/screener 같은 결과")
    finally:
        A.db.session.rollback()
        for X in (M, T):
            X.query.filter(X.ticker.like("ZZFS%")).delete(synchronize_session=False)
        A.db.session.commit()

# ── 5) v1 주간 오답노트 캐시 1회 정리 (bot_v2_clean_postmortem, sa-v192) ─────────────────
import bots.bot_report as BR
with A.app.app_context():
    AC = A.AiCache
    saved = [(r.cache_key, r.ticker, r.cache_type, r.payload_json, r.expires_at)
             for r in AC.query.filter(AC.cache_key.in_([BR.PM_KEY, BR.PM_CLEAN_FLAG])).all()]
    try:
        AC.query.filter(AC.cache_key.in_([BR.PM_KEY, BR.PM_CLEAN_FLAG])).delete(synchronize_session=False)
        A.db.session.commit()
        A.ai_cache.put(BR.PM_KEY, None, "bot_report", {"week": "2026-W49", "items": [{"bot": "중장기 추세 · 55일 신고가 돌파"}]}, ttl_seconds=86400 * 30)
        check(BR.latest_postmortem() is not None, "정리 전: v1 오답노트 캐시 있음")
        r1 = BR.clean_v1_postmortem()
        check(r1 == "done" and BR.latest_postmortem() is None and A.ai_cache.get(BR.PM_KEY) is None,
              f"1회차: 캐시 삭제(DB · 메모리) → {r1}")
        check(AC.query.filter_by(cache_key=BR.PM_CLEAN_FLAG).count() == 1, "표시 행 bot_v2_clean_postmortem 저장")
        A.ai_cache.put(BR.PM_KEY, None, "bot_report", {"week": "2026-W50", "items": []}, ttl_seconds=86400 * 30)
        r2 = BR.clean_v1_postmortem()
        check(r2 == "skipped" and BR.latest_postmortem() is not None and AC.query.filter_by(cache_key=BR.PM_CLEAN_FLAG).count() == 1,
              f"2회차: 멱등 — v2 로 새로 만든 오답노트는 지우지 않음 → {r2}")
    finally:
        A.db.session.rollback()
        AC.query.filter(AC.cache_key.in_([BR.PM_KEY, BR.PM_CLEAN_FLAG])).delete(synchronize_session=False)
        for k, tk, ct, pj, ex in saved:
            A.db.session.add(AC(cache_key=k, ticker=tk, cache_type=ct, payload_json=pj, expires_at=ex))
        A.db.session.commit()
        A.ai_cache.invalidate(BR.PM_KEY)

print(f"\n{passed} passed, {failed} failed")
print("ALL PASS" if not failed else "SOME FAILED")


def test_all_checks_passed():
    """pytest 용: 위 검사는 import 때 실행된다. 하나라도 실패하면 여기서 실패."""
    assert failed == 0, f"{failed} checks failed (위 ✗ 출력 참고)"


if __name__ == "__main__":
    sys.exit(1 if failed else 0)
