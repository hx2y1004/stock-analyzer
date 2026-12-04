"""추세 3상태(상승 임박 · 상승 지속 · 하락 임박) · 추세 시작일 / 수익률 / MFE 역산 · API 단위 테스트 (네트워크 없음).

  1) trends_scanner.trend_fields — 합성 일봉으로 상태 판정
     · 상승 지속: 종가 > 20일선 > 60일선 · 20일선 5일 전보다 높음 → 시작일 · 익일 시가 진입가 · 경과일 · 수익률 · MFE
     · 시작일 역산: 20일선 2일 이탈(60일선 위)은 같은 추세 · 3일 이탈이면 새 추세
     · 하락 임박: 한국 2일 연속 이탈 / 1일 이탈은 거래량 1.3배 음봉일 때만 · 미국은 1일 이탈 · 60일선 -3% 아래로 붕괴면 제외
     · 상승 임박: 20일선 근접 · BB 수축 · 저점 상승 → 시작일 없음
  2) score_df 기존 키(total_score · pivot 등, bot_intraday 호환) 유지 + 추세 7필드 추가
  3) /api/screener/trend-setups (= /api/trends/setups): state_counts · summary · state 필터 · sort=return · 장중 live_price 반영
  4) 배포 직후 1회 채움 판정(_state_missing): 표시 없음 + 전부 비었으면 True

로컬 DB(instance/portfolio.db)에 'ZZQ' 시험 행을 만들었다가 끝나면 지운다.
실행:  python tests/test_trend_states.py      (저장소 루트에서 · pytest 도 가능)
"""
import os
import sys
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for k in ("BOT_SCHEDULER", "SECTORMAP_SCHEDULER", "SCREENER_SCHEDULER", "TRENDS_SCHEDULER"):
    os.environ.setdefault(k, "0")
os.environ.setdefault("DISCLOSURES_ENABLED", "0")
os.environ.setdefault("FLASK_SECRET_KEY", "test-only-key")

passed = failed = 0


def check(cond, msg):
    global passed, failed
    if cond:
        passed += 1
        print("✓", msg)
    else:
        failed += 1
        print("✗", msg)


import screening.trends_scanner as T


def mk(closes, opens=None, vols=None):
    c = np.array(closes, float)
    n = len(c)
    idx = pd.bdate_range("2025-12-01", periods=n)
    o = np.array(opens, float) if opens is not None else c * 0.995
    h = np.maximum(c, o) * 1.005
    lo = np.minimum(c, o) * 0.995
    v = np.array(vols, float) if vols is not None else np.full(n, 1e6)
    return pd.DataFrame({"Open": o, "High": h, "Low": lo, "Close": c, "Volume": v}, index=idx)


# ── 1) 상태 판정 · 역산 ─────────────────────────────────────────────────────────────
UP = [100.0] * 140 + [100 * 1.005 ** k for k in range(1, 81)]          # 140봉 횡보 후 하루 +0.5% 상승 80일
df = mk(UP)
f = T.trend_fields(df, "KR")
L = len(UP) - 1
check(f["trend_state"] == "uptrend", f"상승 지속 판정 ({f['trend_state']})")
check(f["trend_since"] == df.index[140].date() and f["trend_days"] == L - 140,
      f"시작일 = 종가 > 20일선 > 60일선 첫 성립일 · 경과 {f['trend_days']}거래일 ({f['trend_since']})")
exp_entry = float(df["Open"].iloc[141])
check(abs(f["trend_entry_price"] - round(exp_entry, 4)) < 1e-6, f"진입가 = 시작 다음 거래일 시가 ({f['trend_entry_price']})")
exp_ret = round((UP[-1] / exp_entry - 1) * 100, 2)
exp_mfe = round((float(df["High"].iloc[141:].max()) / exp_entry - 1) * 100, 2)
check(f["trend_ret_pct"] == exp_ret and f["trend_mfe_pct"] == exp_mfe and f["trend_mfe_pct"] >= f["trend_ret_pct"],
      f"수익률 {f['trend_ret_pct']}% · MFE {f['trend_mfe_pct']}% (시작 이후 최고가)")
check(isinstance(f["trend_ret_pct"], float) and type(f["trend_mfe_pct"]) is float, "수익률 · MFE 는 파이썬 float (DB · JSON 안전)")
check("정배열" in f["trend_note"], f"근거 한 줄 ({f['trend_note']})")

g2 = list(UP)
g2[180] = g2[181] = g2[179] * 0.93                                      # 20일선 아래 2일 (60일선 위)
check(T.trend_fields(mk(g2), "KR")["trend_since"] == df.index[140].date(), "20일선 2일 이탈 · 60일선 위 → 같은 추세로 시작일 유지")
g3 = list(UP)
g3[180] = g3[181] = g3[182] = g3[179] * 0.93                            # 3일 이탈 → 새 추세
f3 = T.trend_fields(mk(g3), "KR")
check(f3["trend_state"] == "uptrend" and f3["trend_since"] > df.index[182].date(), f"20일선 3일 이탈 → 새 추세 시작일 ({f3['trend_since']})")

D2 = UP + [UP[-1] * 0.955, UP[-1] * 0.925]                              # 2일 연속 이탈 · 고점 -8%
fd = T.trend_fields(mk(D2), "KR")
check(fd["trend_state"] == "turning_down" and fd["trend_since"] == df.index[140].date() and "2일 연속 20일선 이탈" in fd["trend_note"]
      and "고점 -" in fd["trend_note"], f"한국 하락 임박: 2일 연속 20일선 이탈 · 시작일 유지 ({fd['trend_note']})")
check(fd["trend_ret_pct"] < fd["trend_mfe_pct"], f"하락 임박도 시작가 대비 수익률 · MFE ({fd['trend_ret_pct']} < {fd['trend_mfe_pct']})")
D1 = UP + [UP[-1] * 0.93]                                               # 하루 이탈 · 고점 -7.5%
check(T.trend_fields(mk(D1), "KR")["trend_state"] != "turning_down", "한국 1일 이탈 · 거래량 평범 → 하락 임박 아님")
check(T.trend_fields(mk(D1), "US")["trend_state"] == "turning_down", "미국은 1일 20일선 이탈로 하락 임박 (고점 -7% 이하)")
vols = [1e6] * len(D1)
vols[-1] = 1.5e6
opens = list(np.array(D1) * 0.995)
opens[-1] = D1[-2]                                                      # 시가 > 종가 = 음봉
fv = T.trend_fields(mk(D1, opens=opens, vols=vols), "KR")
check(fv["trend_state"] == "turning_down" and "거래량 음봉" in fv["trend_note"], f"한국 1일 이탈 + 거래량 1.5배 음봉 → 하락 임박 ({fv['trend_note']})")
US_SOFT = UP + [UP[-1] * 0.96]                                          # 미국 1일 이탈이지만 고점 -4.5% · RSI 50↑
check(T.trend_fields(mk(US_SOFT), "US")["trend_state"] != "turning_down", "미국 1일 이탈이라도 고점 -7% · RSI 50 미만이 아니면 아님")
CRASH = UP + [UP[-1] * 0.80, UP[-1] * 0.75]                             # 60일선 -3% 아래로 붕괴 → 경고 구간 지남
check(T.trend_fields(mk(CRASH), "KR")["trend_state"] != "turning_down", "60일선 × 0.97 아래로 무너지면 하락 임박에서 제외")

TU = [100 + 3 * np.sin(k / 4) for k in range(200)] + [100.3 + 0.6 * np.sin(k / 2) for k in range(10)]
ft = T.trend_fields(mk(TU), "KR")
check(ft["trend_state"] == "turning_up" and ft["trend_since"] is None and ft["trend_ret_pct"] is None
      and "BB 수축" in ft["trend_note"] and "저점 상승" in ft["trend_note"], f"상승 임박: 20일선 근접 · BB 수축 · 저점 상승 ({ft['trend_note']})")
DOWN = [200 * 0.995 ** k for k in range(220)]
check(T.trend_fields(mk(DOWN), "KR")["trend_state"] is None, "꾸준한 하락 추세 → 상태 없음")
check(T.trend_fields(mk(UP[:60]), "KR") == T.TREND_EMPTY, "일봉 66개 미만 → 전부 None")

# ── 2) score_df 호환 ─────────────────────────────────────────────────────────────
sd = T.score_df("ZZQ0.KS", "시험", df)
old_keys = {"ticker", "name", "price", "change_pct", "tech_score", "momentum_score", "fund_score", "total_score", "signals",
            "sparkline", "stage2", "perfect", "new_high", "near_high", "bb_squeeze", "pivot", "pivot_kind", "high52",
            "avg_volume20", "base_date", "ma20", "ma60", "low20", "turnover20"}
check(sd is not None and old_keys <= set(sd) and sd["trend_state"] == "uptrend" and set(T.TREND_EMPTY) <= set(sd),
      "score_df: 기존 키(total_score · pivot 등 장중 봇 입력) 그대로 + 추세 7필드")

# ── 3) API ───────────────────────────────────────────────────────────────────────
import app as A
import screening.trend_setups as TS

M = A.TrendSetup if hasattr(A, "TrendSetup") else __import__("models").TrendSetup


def cleanup():
    M.query.filter(M.ticker.like("ZZQ%")).delete(synchronize_session=False)
    A.db.session.commit()


def row(t, state, ret=None, mfe=None, score=20, since=None, days=None, entry=100.0, turnover=5e9, **kw):
    now = datetime.utcnow()
    return M(ticker=t, name=t, market="KR", price=100.0 * (1 + (ret or 0) / 100), change_pct=0.5, tech_score=10, momentum_score=5,
             fund_score=5, total_score=score, signals="[]", sparkline="[]", base_date=date(2026, 12, 3), computed_at=now - timedelta(hours=2),
             turnover20=turnover, ma60=80.0, ma20=95.0, trend_state=state, trend_since=since, trend_days=days,
             trend_entry_price=entry if state in ("uptrend", "turning_down") else None, trend_ret_pct=ret, trend_mfe_pct=mfe,
             trend_note=f"{state} 근거", **kw)


with A.app.app_context():
    A.db.create_all()
    cleanup()
    c = A.app.test_client()
    base = c.get("/api/screener/trend-setups?market=KR").get_json()
    b_cnt, b_sum = base["state_counts"], base["summary"]
    try:
        live_at = datetime.utcnow()
        A.db.session.add_all([
            row("ZZQ1.KS", "uptrend", ret=10.0, mfe=14.0, since=date(2026, 11, 2), days=23),
            row("ZZQ2.KS", "uptrend", ret=-4.0, mfe=3.0, since=date(2026, 11, 25), days=6),
            row("ZZQ3.KS", "turning_down", ret=6.0, mfe=20.0, since=date(2026, 10, 1), days=45),
            row("ZZQ4.KS", "turning_up"),
            row("ZZQ5.KS", "uptrend", ret=50.0, mfe=60.0, turnover=1e8),             # 거래대금 미달 → 제외
            row("ZZQ6.KS", None, score=20),                                         # 상태 없음 · 저점수 → 제외
            row("ZZQ7.KS", "uptrend", ret=2.0, mfe=5.0, since=date(2026, 11, 20), days=10, live_price=110.0, live_at=live_at,
                live_change_pct=1.0),                                               # 장중 110 → 진입가 100 대비 +10%
        ])
        A.db.session.commit()
        j = c.get("/api/screener/trend-setups?market=KR").get_json()
        cnt, sm = j["state_counts"], j["summary"]
        check(cnt["uptrend"] - b_cnt["uptrend"] == 3 and cnt["turning_down"] - b_cnt["turning_down"] == 1
              and cnt["turning_up"] - b_cnt["turning_up"] == 1 and cnt["all"] - b_cnt["all"] == 5,
              f"state_counts: 거래대금 하한만 통과하면 상태 종목 포함 · 미달 · 상태 없음 제외 ({cnt})")
        mine = {d["ticker"]: d for d in j["items"] if d["ticker"].startswith("ZZQ")}
        check(set(mine) == {"ZZQ1.KS", "ZZQ2.KS", "ZZQ3.KS", "ZZQ4.KS", "ZZQ7.KS"}, f"목록에 상태 종목 포함 ({sorted(mine)})")
        q7 = mine.get("ZZQ7.KS", {})
        check(q7.get("trend_ret_pct") == 10.0 and q7.get("trend_mfe_pct") == 10.0 and q7.get("live"),
              f"장중 live_price 기준으로 수익률 · MFE 즉시 반영 ({q7.get('trend_ret_pct')}, {q7.get('trend_mfe_pct')})")
        q1 = mine.get("ZZQ1.KS", {})
        check(q1.get("trend_since") == "2026-11-02" and q1.get("trend_days") == 23 and q1.get("trend_note") == "uptrend 근거"
              and q1.get("trend_entry_price") == 100.0, "항목에 추세 시작일 · 경과일 · 진입가 · 근거")
        add_n = sm["count"] - b_sum["count"]
        add_ret = sm["sum_ret"] - b_sum["sum_ret"]
        add_mfe = sm["sum_mfe"] - b_sum["sum_mfe"]
        add_w = sm["wins"] - b_sum["wins"]
        check(add_n == 4 and abs(add_ret - (10 - 4 + 6 + 10)) < 1e-6 and abs(add_mfe - (14 + 3 + 20 + 10)) < 1e-6 and add_w == 3,
              f"summary: 진행 중(상승 지속 + 하락 임박)만 · 상승 임박 제외 · 장중가 반영 (+{add_n}건 · 합 {add_ret} · 승 {add_w})")
        if b_sum["count"] == 0:
            check(sm["avg_ret_pct"] == 5.5 and sm["win_rate"] == 75.0 and sm["avg_mfe_pct"] == 11.75,
                  f"평균 수익 5.5% · 승률 75% · 평균 최고수익 11.75% ({sm})")
        s = TS.trend_summary([{"trend_state": "uptrend", "trend_ret_pct": 4.0, "trend_mfe_pct": 8.0},
                              {"trend_state": "turning_up", "trend_ret_pct": None}])
        check(s["count"] == 1 and s["avg_ret_pct"] == 4.0 and s["win_rate"] == 100.0, "trend_summary 순수 계산")
        mg = TS.merge_summary([TS.trend_summary([{"trend_state": "uptrend", "trend_ret_pct": 10.0, "trend_mfe_pct": 10.0}]),
                               TS.trend_summary([{"trend_state": "turning_down", "trend_ret_pct": -2.0, "trend_mfe_pct": 4.0}])])
        check(mg["count"] == 2 and mg["avg_ret_pct"] == 4.0 and mg["win_rate"] == 50.0 and mg["avg_mfe_pct"] == 7.0, "시장 합산 요약")

        j2 = c.get("/api/screener/trend-setups?market=KR&state=uptrend&sort=return").get_json()
        rets = [d["trend_ret_pct"] for d in j2["items"]]
        check(j2["state"] == "uptrend" and all(d["trend_state"] == "uptrend" for d in j2["items"])
              and rets == sorted(rets, reverse=True) and j2["state_counts"] == cnt,
              f"state=uptrend 필터 · sort=return 수익률 높은 순 · 개수는 전체 기준 ({[d['ticker'] for d in j2['items'] if d['ticker'].startswith('ZZQ')]})")
        j3 = c.get("/api/trends/setups?market=KR&state=turning_up&sort=early").get_json()
        check([d["ticker"] for d in j3["items"] if d["ticker"].startswith("ZZQ")] == ["ZZQ4.KS"], "기존 경로 /api/trends/setups 도 같은 응답 · state=turning_up")
        j4 = c.get("/api/trends/setups?market=KR&state=zzz&sort=zzz").get_json()
        check(j4["state"] == "all" and j4["sort"] == "score", "잘못된 state · sort → all · score")
        early = sorted([mine["ZZQ1.KS"], mine["ZZQ4.KS"], mine["ZZQ2.KS"]], key=TS.sort_key("early"))
        check([d["ticker"] for d in early] == ["ZZQ4.KS", "ZZQ2.KS", "ZZQ1.KS"], "추세 초입순: 상승 임박 → 경과일 짧은 순")

        # ── 4) 배포 직후 1회 채움 판정 ──
        saved = {k: TS.D.get(k) for k in ("flag_get",)}
        try:
            TS.D["flag_get"] = lambda k: None
            check(TS._state_missing("KR") is False, "상태가 채워진 행이 있으면 채움 불필요")
            check(TS._state_missing("US") is (M.query.filter(M.market == "US", M.trend_state.isnot(None)).count() == 0),
                  "표시 없음 + 상태 전부 비었으면 1회 채움 대상")
            TS.D["flag_get"] = lambda k: {"done": 1} if k == TS._state_key("US") else None
            check(TS._state_missing("US") is False, "채움 표시(ai_cache trend_state_v1:{시장})가 있으면 다시 안 함")
        finally:
            TS.D.update(saved)
    finally:
        cleanup()

import subprocess
rc = subprocess.run([sys.executable, "-c", "import app"], cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                    capture_output=True, env=dict(os.environ)).returncode
check(rc == 0, "python -c \"import app\" 성공")

print(f"\n{passed} passed, {failed} failed")
print("ALL PASS" if not failed else "SOME FAILED")


def test_all_checks_passed():
    """pytest 용: 위 검사는 import 때 실행된다. 하나라도 실패하면 여기서 실패."""
    assert failed == 0, f"{failed} checks failed (위 ✗ 출력 참고)"


if __name__ == "__main__":
    sys.exit(1 if failed else 0)
