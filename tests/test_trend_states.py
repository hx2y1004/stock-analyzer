"""추세 3상태(상승 임박 · 상승 지속 · 하락 임박) · 추세 시작일 / 수익률 / MFE 역산 · API 단위 테스트 (네트워크 없음).

  1) trends_scanner.trend_fields v2 — 합성 일봉 + RS 순위 · 백분위로 상태 판정
     · 상승 지속: 종가 > 20일선 + (B2 RS 15위 이내 또는 B4 RS 상위 15% + 최근 20거래일 20일 고가 돌파)
     · 시작일 역산: 20일선 위 연속 구간의 첫 20일 고가 돌파 봉 · 익일 시가 진입가 · 룩어헤드 0
     · 하락 임박: ① 20일선 이탈(한국 2일 연속 / 거래량 1.3배 음봉, 미국 1일) ② +15% 후 고점 -10% ③ 15위 버퍼 이탈
     · 상승 임박: RS 상위 20%(또는 15위) · 종가 ≥ 20일선 · 직전 20일 고가 -3% 이내
     · 국면 market_context_from_df(above_ma120) · defense_fields(high20 · rs_score)
  2) score_df 기존 키(total_score · pivot 등, bot_intraday 호환) 유지 + 추세 7필드 + rs_score · high20
  3) /api/screener/trend-setups (= /api/trends/setups): state_counts · summary · state 필터 · sort=return|rs · 장중 live_price 반영
     · 신규 4컬럼 · RS 필드 · breakout20 · meta regime · 2-Pass assign_rs / finalize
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


# ── 1) v2 상태 판정 · 역산 ─────────────────────────────────────────────────────────
FLAT = [100.0] * 140
UP = FLAT + [100 * 1.01 ** k for k in range(1, 81)]                     # 140봉 횡보 후 하루 +1% 상승 80일 (매일 20일 고가 돌파)
df = mk(UP)
L = len(UP) - 1
f = T.trend_fields(df, "KR", rs_rank=3, rs_pct=1.0)
check(f["trend_state"] == "uptrend" and "주도주 #3 (B2)" in f["trend_note"], f"B2 주도주(RS #3) · 종가 > 20일선 → 상승 지속 ({f['trend_note']})")
check(f["trend_since"] == df.index[140].date() and f["trend_days"] == L - 140,
      f"시작일 = 20일선 위 연속 구간의 첫 20일 고가 돌파 봉 · 경과 {f['trend_days']}거래일 ({f['trend_since']})")
exp_entry = float(df["Open"].iloc[141])
check(abs(f["trend_entry_price"] - round(exp_entry, 4)) < 1e-6, f"진입가 = 시작 다음 거래일 시가 ({f['trend_entry_price']})")
exp_ret = round((UP[-1] / exp_entry - 1) * 100, 2)
exp_mfe = round((float(df["High"].iloc[141:].max()) / exp_entry - 1) * 100, 2)
check(f["trend_ret_pct"] == exp_ret and f["trend_mfe_pct"] == exp_mfe and f["trend_mfe_pct"] >= f["trend_ret_pct"],
      f"수익률 {f['trend_ret_pct']}% · MFE {f['trend_mfe_pct']}% (시작 이후 최고가)")
check(isinstance(f["trend_ret_pct"], float) and type(f["trend_mfe_pct"]) is float, "수익률 · MFE 는 파이썬 float (DB · JSON 안전)")
fb4 = T.trend_fields(df, "KR", rs_rank=40, rs_pct=10.0)
check(fb4["trend_state"] == "uptrend" and "(B4)" in fb4["trend_note"] and "RS 상위 10%" in fb4["trend_note"],
      f"B4: RS 상위 15% 이내 + 최근 20거래일 돌파 → 상승 지속 ({fb4['trend_note']})")
check(T.trend_fields(df, "KR")["trend_state"] is None, "RS 순위를 모르면(단일 호출) B2 · B4 · 상승 임박 모두 성립 안 함")
check(T.trend_fields(df, "KR", rs_rank=40, rs_pct=30.0)["trend_state"] is None, "RS 16위↓ · 상위 15% 밖 → 상승 지속 아님")
check(T.trend_fields(df, "KR", rs_rank=12, rs_pct=8.0, prev_rs_rank=11)["trend_state"] == "uptrend", "7~15위는 버퍼 안 → 상승 지속 유지")

STALE = UP + [UP[-1] * 1.001 ** k for k in range(1, 26)]                # 이후 25일 완만(+0.1%/일) — 20일 고가 돌파 없음
fs = T.trend_fields(mk(STALE), "KR", rs_rank=40, rs_pct=10.0)
check(fs["trend_state"] != "uptrend", f"B4: 마지막 20일 고가 돌파가 20거래일보다 오래되면 B4 아님 ({fs['trend_state']})")
check(T.trend_fields(mk(STALE), "KR", rs_rank=5, rs_pct=3.0)["trend_state"] == "uptrend", "같은 일봉이라도 B2(Top 15)는 상승 지속")

# 하락 임박 ① 20일선 이탈 (MFE +15% 미만인 짧은 상승으로 트레일링과 분리)
SH = FLAT + [100 * 1.01 ** k for k in range(1, 13)]                     # 12일 +1% (최고 약 +12%)
D2 = SH + [102.0, 102.0]
fd = T.trend_fields(mk(D2), "KR", rs_rank=3, rs_pct=1.0, prev_rs_rank=3)
check(fd["trend_state"] == "turning_down" and "2일 연속 20일선 이탈" in fd["trend_note"] and fd["trend_since"] == mk(D2).index[140].date(),
      f"한국 하락 임박 ①: 2일 연속 종가 < 20일선 · 시작일 유지 ({fd['trend_note']})")
check(fd["trend_ret_pct"] < fd["trend_mfe_pct"], f"하락 임박도 시작가 대비 수익률 · MFE ({fd['trend_ret_pct']} < {fd['trend_mfe_pct']})")
D1 = SH + [102.0]
check(T.trend_fields(mk(D1), "KR", rs_rank=3, rs_pct=1.0, prev_rs_rank=3)["trend_state"] != "turning_down", "한국 1일 이탈 · 거래량 평범 → 하락 임박 아님")
check(T.trend_fields(mk(D1), "US", rs_rank=3, rs_pct=1.0, prev_rs_rank=3)["trend_state"] == "turning_down", "미국은 1일 20일선 이탈로 하락 임박")
vols = [1e6] * len(D1)
vols[-1] = 1.5e6
opens = list(np.array(D1) * 0.995)
opens[-1] = D1[-2]                                                      # 시가 > 종가 = 음봉
fv = T.trend_fields(mk(D1, opens=opens, vols=vols), "KR", rs_rank=3, rs_pct=1.0, prev_rs_rank=3)
check(fv["trend_state"] == "turning_down" and "거래량 음봉" in fv["trend_note"], f"한국 1일 이탈 + 거래량 1.5배 음봉 → 하락 임박 ({fv['trend_note']})")

# 하락 임박 ② +15% 도달 후 고점 대비 -10% 트레일링 (종가는 아직 20일선 위)
TR = [100.0] * 160 + [101.0] + [101 * 1.04 ** k for k in range(1, 6)] + [110.5]
ftr = T.trend_fields(mk(TR), "KR", rs_rank=3, rs_pct=1.0, prev_rs_rank=3)
ma20_last = float(pd.Series(TR).rolling(20).mean().iloc[-1])
check(TR[-1] > ma20_last and ftr["trend_state"] == "turning_down" and "고점 -10% 이탈" in (ftr["trend_note"] or ""),
      f"MFE +15%↑ 뒤 고점 -10% 이하 종가 → 20일선 위여도 하락 임박 ({ftr['trend_note']}, MFE {ftr['trend_mfe_pct']}%)")
TR_OK = TR[:-1] + [113.0]                                                # 고점 대비 -9% 수준 → 유지
check(T.trend_fields(mk(TR_OK), "KR", rs_rank=3, rs_pct=1.0, prev_rs_rank=3)["trend_state"] == "uptrend", "고점 -10% 전이면 상승 지속 유지")

# 하락 임박 ③ B2 15위 버퍼 이탈
fbuf = T.trend_fields(df, "KR", rs_rank=20, rs_pct=30.0, prev_rs_rank=5)
check(fbuf["trend_state"] == "turning_down" and "RS 15위 밖 (#5→#20)" in fbuf["trend_note"], f"직전 15위 안 → 지금 16위↓ · 상위 15% 밖 → 하락 임박 ({fbuf['trend_note']})")
check(T.trend_fields(df, "KR", rs_rank=20, rs_pct=10.0, prev_rs_rank=5)["trend_state"] == "uptrend", "15위 밖이어도 B4(상위 15% + 돌파)면 상승 지속")

# 상승 임박: RS 상위 20% · 종가 ≥ 20일선 · 직전 20일 고가 -3% 이내 (아직 돌파 전)
NEAR = [100.0] * 160
ft = T.trend_fields(mk(NEAR), "KR", rs_rank=30, rs_pct=10.0)
check(ft["trend_state"] == "turning_up" and ft["trend_since"] is None and ft["trend_ret_pct"] is None
      and "RS 상위 10%" in ft["trend_note"] and "20일 고가 -0.5% 근접" in ft["trend_note"], f"상승 임박 ({ft['trend_note']})")
check(T.trend_fields(mk(NEAR), "KR", rs_rank=30, rs_pct=25.0)["trend_state"] is None, "RS 상위 20% 밖 → 상승 임박 아님")
check(T.trend_fields(mk(NEAR), "KR", rs_rank=12, rs_pct=25.0)["trend_state"] == "turning_up", "15위 이내면 백분위와 무관하게 상승 임박 후보")
FAR = [100.0] * 150 + [100.0] * 9 + [97.0]
check(T.trend_fields(mk(FAR), "KR", rs_rank=30, rs_pct=10.0)["trend_state"] is None, "20일 고가 -3% 밖 · 20일선 아래 → 상승 임박 아님")
DOWN = [200 * 0.995 ** k for k in range(220)]
check(T.trend_fields(mk(DOWN), "KR", rs_rank=1, rs_pct=0.5)["trend_state"] is None, "꾸준한 하락 추세 → RS 1위여도 상태 없음")
check(T.trend_fields(mk(UP[:40]), "KR", rs_rank=1, rs_pct=1.0) == T.TREND_EMPTY, "일봉 45개 미만 → 전부 None")

# 룩어헤드 0: 시작일 역산은 anchor 이후 봉을 보지 않는다
c_ = np.array(UP, float)
m20_ = pd.Series(c_).rolling(20).mean().to_numpy()
h_ = c_ * 1.005
h20_ = pd.Series(h_).rolling(20).max().shift(1).to_numpy()
c2_ = c_.copy()
c2_[200:] = 1.0                                                          # anchor(190) 이후를 망가뜨려도
m20b = pd.Series(c2_).rolling(20).mean().to_numpy()
h20b = pd.Series(c2_ * 1.005).rolling(20).max().shift(1).to_numpy()
check(T.trend_start(c_, m20_, h20_, 190) == T.trend_start(c2_, m20b, h20b, 190) == 140, "trend_start: anchor 이후 봉과 무관 (룩어헤드 0)")

# 국면 · 방어선 · RS 점수
idx = pd.bdate_range("2025-01-01", periods=250)
up_ix = pd.DataFrame({"Close": np.linspace(100, 150, 250)}, index=idx)
mc = T.market_context_from_df(up_ix)
ma120 = float(up_ix["Close"].iloc[-120:].mean())
check(mc["above_ma120"] is True and mc["ma120_dist_pct"] == round((150 / ma120 - 1) * 100, 2) and "above_ma200" in mc and "market_return_3m" in mc,
      f"지수 120일선 위 · 이격 {mc['ma120_dist_pct']}% · 기존 ma200 · 3개월 수익률 유지")
dn = T.market_context_from_df(pd.DataFrame({"Close": np.linspace(150, 100, 150)}, index=idx[:150]))
check(dn.get("above_ma120") is False and dn["ma120_dist_pct"] < 0 and "above_ma200" not in dn, f"120일선 아래 → 진입 보류 판정 ({dn})")
check(T.market_context_from_df(pd.DataFrame({"Close": np.linspace(1, 2, 100)}, index=idx[:100])) == {}, "120일 미만 → {}")
dfz = T.defense_fields(df)
exp_rs = round(0.6 * (UP[-1] / UP[-61] - 1) * 100 + 0.4 * (UP[-1] / UP[-21] - 1) * 100, 2)
check(dfz["rs_score"] == exp_rs and abs(dfz["high20"] - float(df["High"].iloc[-21:-1].max())) < 1e-9,
      f"defense_fields: rs_score = 0.6×60일 + 0.4×20일 ({dfz['rs_score']}) · high20 = 직전 20일 고가(마지막 봉 제외)")
check(T.rs_score_of(pd.Series([1.0] * 60)) is None, "61봉 미만이면 rs_score 없음")

# ── 2) score_df 호환 ─────────────────────────────────────────────────────────────
sd = T.score_df("ZZQ0.KS", "시험", df)
old_keys = {"ticker", "name", "price", "change_pct", "tech_score", "momentum_score", "fund_score", "total_score", "signals",
            "sparkline", "stage2", "perfect", "new_high", "near_high", "bb_squeeze", "pivot", "pivot_kind", "high52",
            "avg_volume20", "base_date", "ma20", "ma60", "low20", "turnover20"}
check(sd is not None and old_keys <= set(sd) and set(T.TREND_EMPTY) <= set(sd) and {"rs_score", "high20"} <= set(sd),
      "score_df: 기존 키(total_score · pivot 등 장중 봇 입력) 그대로 + 추세 7필드 + rs_score · high20")
sd0 = T.score_df("ZZQ0.KS", "시험", df, trend=False)
check(all(sd0[k] is None for k in T.TREND_EMPTY) and sd0["total_score"] == sd["total_score"], "score_df(trend=False): 추세 필드만 비우고 점수는 같음 (2-Pass 1차)")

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
             trend_note=f"{state} 근거", **{"view_state": {"uptrend": "on", "turning_up": "pre", "turning_down": "broken"}.get(state), "view_since": since,
                                         "view_entry_price": entry if state in ("uptrend", "turning_down") else None, "view_mfe_pct": mfe, **kw})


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
              f"state_counts(예전 이름): 거래대금 하한만 통과하면 상태 종목 포함 · 미달 · 상태 없음 제외 ({cnt})")
        vadd = {k: cnt[k] - b_cnt[k] for k in TS.VIEW_TABS}
        check(vadd == {"pre": 1, "new": 0, "on": 3, "broken": 1} and cnt["all"] >= sum(cnt[k] for k in TS.VIEW_TABS), f"화면 4칸은 서로 겹치지 않음 ({vadd})")
        mine = {d["ticker"]: d for d in j["items"] if d["ticker"].startswith("ZZQ")}
        check(set(mine) == {"ZZQ1.KS", "ZZQ2.KS", "ZZQ3.KS", "ZZQ4.KS", "ZZQ7.KS"}, f"목록에 상태 종목 포함 ({sorted(mine)})")
        q7 = mine.get("ZZQ7.KS", {})
        check(q7.get("trend_ret_pct") == q7.get("view_ret_pct") == 10.0 and q7.get("trend_mfe_pct") == q7.get("view_mfe_pct") == 10.0 and q7.get("live"),
              f"장중 live_price 기준으로 수익률 · MFE 즉시 반영 ({q7.get('trend_ret_pct')}, {q7.get('trend_mfe_pct')})")
        q1 = mine.get("ZZQ1.KS", {})
        check(q1.get("trend_since") == "2026-11-02" and q1.get("trend_days") == 23 and q1.get("trend_note") == "uptrend 근거"
              and q1.get("trend_entry_price") == 100.0, "항목에 추세 시작일 · 경과일 · 진입가 · 근거")
        add_n = sm["count"] - b_sum["count"]
        add_ret = sm["sum_ret"] - b_sum["sum_ret"]
        add_mfe = sm["sum_mfe"] - b_sum["sum_mfe"]
        add_w = sm["wins"] - b_sum["wins"]
        check(add_n == 3 and abs(add_ret - (10 - 4 + 10)) < 1e-6 and abs(add_mfe - (14 + 3 + 10)) < 1e-6 and add_w == 2,
              f"summary: 현재 추세(막 진입 + 진행 중)만 · 돌파 전 · 꺾임 제외 · 장중가 반영 (+{add_n}건 · 합 {add_ret} · 승 {add_w})")
        if b_sum["count"] == 0:
            check(sm["avg_ret_pct"] == 5.33 and sm["win_rate"] == 66.7 and sm["avg_mfe_pct"] == 9.0,
                  f"평균 수익 5.33% · 승률 66.7% · 평균 최고수익 9.0% ({sm})")
        s = TS.trend_summary([{"view_state": "on", "view_ret_pct": 4.0, "view_mfe_pct": 8.0},
                              {"view_state": "pre", "view_ret_pct": None}, {"view_state": "broken", "view_ret_pct": -9.0, "view_mfe_pct": 1.0}])
        check(s["count"] == 1 and s["avg_ret_pct"] == 4.0 and s["win_rate"] == 100.0, "trend_summary 순수 계산")
        mg = TS.merge_summary([TS.trend_summary([{"view_state": "on", "view_ret_pct": 10.0, "view_mfe_pct": 10.0}]),
                               TS.trend_summary([{"view_state": "on", "view_ret_pct": -2.0, "view_mfe_pct": 4.0}])])
        check(mg["count"] == 2 and mg["avg_ret_pct"] == 4.0 and mg["win_rate"] == 50.0 and mg["avg_mfe_pct"] == 7.0, "시장 합산 요약")

        j2 = c.get("/api/screener/trend-setups?market=KR&state=uptrend&sort=return").get_json()
        rets = [d["view_ret_pct"] for d in j2["items"]]
        check(j2["state"] == "uptrend" and all(d["trend_state"] == "uptrend" for d in j2["items"])
              and rets == sorted(rets, reverse=True) and j2["state_counts"] == cnt,
              f"state=uptrend 필터 · sort=return 수익률 높은 순 · 개수는 전체 기준 ({[d['ticker'] for d in j2['items'] if d['ticker'].startswith('ZZQ')]})")
        jv = {k: [d["ticker"] for d in c.get(f"/api/screener/trend-setups?market=KR&state={k}").get_json()["items"] if d["ticker"].startswith("ZZQ")] for k in TS.VIEW_TABS}
        check(jv["pre"] == ["ZZQ4.KS"] and set(jv["on"]) == {"ZZQ1.KS", "ZZQ2.KS", "ZZQ7.KS"} and jv["broken"] == ["ZZQ3.KS"] and jv["new"] == [], f"state=pre|new|on|broken 필터 ({jv})")
        j3 = c.get("/api/trends/setups?market=KR&state=turning_up&sort=early").get_json()
        check([d["ticker"] for d in j3["items"] if d["ticker"].startswith("ZZQ")] == ["ZZQ4.KS"], "기존 경로 /api/trends/setups 도 같은 응답 · state=turning_up")
        j4 = c.get("/api/trends/setups?market=KR&state=zzz&sort=zzz").get_json()
        check(j4["state"] == "all" and j4["sort"] == "score", "잘못된 state · sort → all · score")
        early = sorted([mine["ZZQ1.KS"], mine["ZZQ4.KS"], mine["ZZQ2.KS"]], key=TS.sort_key("early"))
        check([d["ticker"] for d in early] == ["ZZQ4.KS", "ZZQ2.KS", "ZZQ1.KS"], "추세 초입순: 돌파 전 → 시작일이 가까운 순")

        # ── v2: 신규 컬럼 · RS 필드 · sort=rs · 국면 meta ──
        from sqlalchemy import inspect as _insp
        cols = {c_["name"] for c_ in _insp(A.db.engine).get_columns("trend_setups")}
        check({"rs_score", "rs_rank", "rs_pct", "high20"} <= cols, "trend_setups 신규 4컬럼 자동 추가 (SQLite)")
        A.db.session.add_all([row("ZZQ8.KS", "uptrend", ret=3.0, mfe=4.0, since=date(2026, 11, 30), days=3,
                                  rs_score=42.5, rs_rank=2, rs_pct=0.6, high20=98.0),
                              row("ZZQ9.KS", "uptrend", ret=1.0, mfe=2.0, since=date(2026, 12, 1), days=2,
                                  rs_score=20.0, rs_rank=30, rs_pct=9.0, high20=120.0)])
        A.db.session.commit()
        jr = c.get("/api/screener/trend-setups?market=KR&sort=rs").get_json()
        mr = {d["ticker"]: d for d in jr["items"] if d["ticker"].startswith("ZZQ")}
        q8 = mr.get("ZZQ8.KS", {})
        check(q8.get("rs_rank") == 2 and q8.get("rs_pct") == 0.6 and q8.get("rs_score") == 42.5 and q8.get("high20") == 98.0
              and q8.get("breakout20") is True and mr.get("ZZQ9.KS", {}).get("breakout20") is False,
              f"항목에 rs_score · rs_rank · rs_pct · high20 · breakout20(현재가 > high20) ({q8.get('breakout20')})")
        order = [d["ticker"] for d in jr["items"] if d["ticker"] in ("ZZQ8.KS", "ZZQ9.KS", "ZZQ1.KS")]
        check(jr["sort"] == "rs" and order == ["ZZQ8.KS", "ZZQ9.KS", "ZZQ1.KS"], f"sort=rs: RS 백분위 낮은 순 · 순위 없음은 뒤 ({order})")
        rg = jr["meta"]["KR"].get("regime") or {}
        check(set(rg) >= {"index", "above_ma120", "ma120_dist_pct"} and rg["index"] == "KOSPI" and jr.get("regime", {}).get("KR") == rg,
              f"meta.KR.regime = 지수 120일선 국면 ({rg})")
        saved_ctx = dict(TS._CTX)
        try:
            TS._CTX.update(v={"kr": {"above_ma120": False, "ma120_dist_pct": -3.2}, "us": {"above_ma120": True, "ma120_dist_pct": 4.1}}, ts=1e18)
            check(TS.regime_of("KR") == {"index": "KOSPI", "above_ma120": False, "ma120_dist_pct": -3.2}
                  and TS.regime_of("US")["index"] == "S&P 500" and TS.regime_of("US")["above_ma120"] is True, "regime_of: 메모리 캐시 국면 (외부 호출 0)")
            TS._CTX.update(v=None)
            kv = TS.D.get("kv_get")
            TS.D["kv_get"] = lambda k: {"above_ma120": False, "ma120_dist_pct": -1.5} if k == "trend_regime:US" else None
            check(TS.regime_of("US") == {"index": "S&P 500", "above_ma120": False, "ma120_dist_pct": -1.5}
                  and TS.regime_of("KR")["above_ma120"] is None, "regime_of: 메모리 없으면 ai_cache 저장본 · 없으면 None")
            TS.D["kv_get"] = kv
        finally:
            TS._CTX.clear()
            TS._CTX.update(saved_ctx)

        # 2-Pass: 거래대금 하한 통과 종목만 rs_score 내림차순 순위 · 백분위
        rs_in = [{"ticker": "A", "rs_score": 10.0, "turnover20": 5e9}, {"ticker": "B", "rs_score": 30.0, "turnover20": 5e9},
                 {"ticker": "C", "rs_score": 50.0, "turnover20": 1e8}, {"ticker": "D", "rs_score": None, "turnover20": 5e9},
                 {"ticker": "E", "rs_score": 20.0, "turnover20": 5e9}, {"ticker": "F", "rs_score": 5.0, "turnover20": 5e9}]
        n_rs = TS.assign_rs(rs_in, 3e9)
        got = {x["ticker"]: (x["rs_rank"], x["rs_pct"]) for x in rs_in}
        check(n_rs == 4 and got == {"A": (3, 75.0), "B": (1, 25.0), "C": (None, None), "D": (None, None), "E": (2, 50.0), "F": (4, 100.0)},
              f"assign_rs: 하한 미달 · rs_score 없음 제외, rank/N×100 ({got})")
        fin = TS.finalize("KR", [{"ticker": "ZZQX.KS", "rs_score": 99.0, "turnover20": 9e12, "price": 1}], {"ZZQX.KS": df}, {"ZZQX.KS": 2})
        check(fin[0]["rs_rank"] == 1 and fin[0]["trend_state"] == "uptrend" and "B2" in fin[0]["trend_note"],
              f"finalize: 순위 부여 후 trend_fields 로 상태 확정 ({fin[0]['trend_state']}, {fin[0]['trend_note']})")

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
