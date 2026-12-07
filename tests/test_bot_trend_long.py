"""📈 중장기 추세(trend_long, 돈치안 55/20) 봇 · 종목 상세 '중장기 추세' 모드 단위 테스트 (네트워크 없음).

  1) 진입: 55일 고가 돌파 · 지수 MA20 아래(또는 자료 없음) 차단 · 거래량 1.2배 이하 차단 · 갭 6% 초과 SKIPPED_GAP
  2) 청산: 장중 -7% 손절 · +30% 수익 중 20일 저점 위면 보유(기간 청산 없음) · 종가 < 직전 20일 저점 → LOW20_EXIT · 진입 당일 제외
  3) 배치 통합: AI 호출 0회 · 펀더멘탈 조회 0회(이 봇 후보만인 종목) · 기존 봇 상위 40 후보 영향 없음
  4) 기존 4개 봇 파라미터 미변경 · trend_long_plan · indicators DC55_high / DC20_low
로컬 DB 에 'ZZT' 시험 신호를 넣으면 끝나고 지운다.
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

with A.app.app_context():
    ST = {**{s["key"]: s for s in BE.RETIRED_STRATEGIES}, **{s["key"]: s for s in BE.load_strategies()}}   # 은퇴한 안정형은 기본값으로 (파라미터 회귀 확인용)
tl = ST.get("trend_long")
check(tl is not None and tl["kind"] == "trend" and tl["use_ai"] is False and tl["name"] == "중장기 추세" and tl["emoji"] == "📈",
      "5번째 봇 등록: 📈 중장기 추세 · 정량(AI 미사용)")
with A.app.app_context():
    u = A.bot_trader.bot_users().get("trend_long")
check(u is not None and (u.initial_capital or 0) == 100_000_000, "봇 계좌 1억 원")
P = tl["params"]
check(P["exit"]["mode"] == "donchian" and P["exit"]["stop_pct"] == 7.0 and P["risk"]["max_positions"] == 6
      and abs(P["risk"]["max_weight"] - 0.16) < 1e-9 and R.entry_guard("trend_long", P)["max_gap_pct"] == 0.06,
      "손절 7% · 최대 6종목 · 종목당 16% · 갭 6%")

# ── 기존 4개 봇 미변경 ─────────────────────────────────────────────────────────────
exp = {
    "aggressive_momentum": {"stop_pct": 4.0, "stop_atr_mult": 1.5, "target_pct_min": 8.0, "target_pct_max": 12.0, "rr_min": 1.8,
                            "trail_trigger_pct": 6.0, "trail_pct": 3.0, "time_stop_days": 10},
    "conservative_value": {"stop_pct": 10.0, "target_pct_min": 15.0, "target_pct_max": 25.0, "rr_min": 1.5, "time_stop_days": 60},
    "baseline_quant": {"stop_pct_min": 6.0, "stop_pct_max": 7.0, "stop_atr_mult": 2.0, "rr_min": 2.0, "target_rr": 2.5,
                       "trail_trigger_pct": 10.0, "trail_pct": 5.0, "time_stop_days": 25, "trend_exit": True},
}
for k, ex in exp.items():
    check(ST[k]["params"]["exit"] == ex, f"{k} 청산 파라미터 그대로")
check(ST["balanced_swing"]["params"]["exit"].get("mode") == "ma20", "balanced_swing 20일선 청산(이전 PR) 그대로")
check([s["kind"] for s in ST.values() if s["key"] != "trend_long"].count("trend") == 0, "기존 봇 종류(kind) 그대로")

# ── 1) 진입 ────────────────────────────────────────────────────────────────────────
base = {"close": 110.0, "high55_prev": 105.0, "vol_ratio": 1.5, "index_above_ma20": True}
ok, path, qs, ev = BE.quant_pass(tl, base)
check(ok and path == "donchian_breakout" and 0 < qs <= 100, f"55일 고가 돌파 + 거래량 1.5배 + 지수 MA20 위 → 진입 후보 (점수 {qs})")
check(not BE.quant_pass(tl, dict(base, index_above_ma20=False))[0], "지수 종가 ≤ MA20 → 신규 진입 차단")
check(not BE.quant_pass(tl, dict(base, index_above_ma20=None))[0], "지수 자료 없음 → 신규 진입 보류")
check(not BE.quant_pass(tl, dict(base, vol_ratio=1.2))[0] and not BE.quant_pass(tl, dict(base, vol_ratio=1.1))[0],
      "거래량 1.2배 이하 → 차단 (초과만 통과)")
check(not BE.quant_pass(tl, dict(base, close=105.0))[0], "종가 = 55일 고가(돌파 아님) → 차단")
for k in ("aggressive_momentum", "balanced_swing", "conservative_value", "baseline_quant"):
    check(BE.quant_pass(ST[k], {**base, "ma5": None, "ma20": None, "ma60": None, "above_cloud": False, "macd_up": False,
                                "macd_golden": False, "rsi": 60, "prev_rsi": 55, "prev_close": 100, "prev_ma20": 100, "bb_pos": 50,
                                "prev_bb_pos": 50, "bullish_candle": True})[1] != "donchian_breakout", f"{k} 은 돈치안 경로 없음")

idx = pd.bdate_range("2026-01-01", periods=80)
hi = np.r_[np.full(79, 100.0), 101.0]
df = pd.DataFrame({"Open": 99.0, "High": hi, "Low": np.r_[np.full(59, 90.0), np.full(21, 95.0)], "Close": 99.0, "Volume": 1e6}, index=idx)
tf = BE.trend_feats(df)
check(tf == {"high55_prev": 100.0, "low20_prev": 95.0}, f"trend_feats: 직전 55일 고가 · 직전 20일 저가 (오늘 제외) {tf}")
check(BE.trend_feats(df.iloc[:40]) == {"high55_prev": None, "low20_prev": None}, "봉 부족 → None")

e, stop, target, rr, rej = BE.plan_levels(tl, "donchian_breakout", {"close": 100.0, "atr": 3.0}, {})
check(abs(stop - 93.0) < 1e-9 and target is None and rej is None, "손절 = 진입가 -7% · 목표가 없음(익절 상한 없음)")


class Sig:
    def __init__(self, entry=100.0, stop=93.0, target=None, price_at=100.0):
        self.entry_price, self.stop_price, self.target_price, self.price_at_signal = entry, stop, target, price_at
        self.status, self.status_reason, self.fill_price, self.filled_date = "PENDING", None, None, None
        self.peak_price, self.holding_days, self.evidence_json, self.id, self.ticker, self.strategy_key = None, 0, None, 0, "ZZT", "trend_long"
        self.exit_price = self.exit_date = self.pnl_pct = None


g = R.entry_guard("trend_long", P)
s = Sig()
check(not BE._try_fill(s, 107.0, date(2026, 6, 2), P["exit"], guard=g, ref=100.0) and s.status == "SKIPPED_GAP", "다음 날 시가 갭 +7% → SKIPPED_GAP")
s = Sig()
check(BE._try_fill(s, 105.0, date(2026, 6, 2), P["exit"], guard=g, ref=100.0) and s.status == "ACTIVE" and s.fill_price == 105.0,
      "갭 +5% → 시가 체결 (목표가 없어 손익비 취소 판정 없음)")

# ── 2) 청산 ────────────────────────────────────────────────────────────────────────
s = Sig(); s.status, s.fill_price, s.filled_date, s.peak_price = "ACTIVE", 100.0, date(2026, 6, 2), 100.0
check(BE._bar_exit(s, P["exit"], 99.0, 101.0, 92.5, False) == ("STOP_LOSS", 93.0), "장중 저가 ≤ -7% → 손절 (5분 체크 · 일봉 공통)")
check(BE._bar_exit(s, P["exit"], 140.0, 160.0, 139.0, False) == (None, None), "+60% 고가여도 익절 없음")


def run(dfx, fill_i):
    sg = Sig(); sg.status, sg.fill_price, sg.filled_date = "ACTIVE", float(dfx["Open"].iloc[fill_i]), dfx.index[fill_i].date()
    sg.stop_price, sg.peak_price = sg.fill_price * 0.93, sg.fill_price
    BE._advance_active(sg, dfx[dfx.index.date >= sg.filled_date], tl, 0.15, low20=dfx["Low"].shift(1).rolling(20).min())
    return sg


def bars(c, start="2026-01-01", spread=0.005):
    c = np.asarray(c, float)
    return pd.DataFrame({"Open": c, "High": c * (1 + spread), "Low": c * (1 - spread), "Close": c, "Volume": 1e6},
                        index=pd.bdate_range(start, periods=len(c)))


up = bars(list(np.linspace(80, 100, 60)) + list(np.linspace(101, 135, 90)))
r = run(up, 60)
check(r.status == "ACTIVE" and up["Close"].iloc[-1] / r.fill_price - 1 > 0.30 and r.holding_days > 60,
      f"+{(up['Close'].iloc[-1] / r.fill_price - 1) * 100:.0f}% · 20일 저점 위 · 보유 {r.holding_days}일 → 계속 보유 (최대 보유 기간 없음)")
path_ = list(np.linspace(80, 100, 60)) + list(np.linspace(101, 130, 30)) + [129, 127, 124, 121, 118, 115, 112]
dn = bars(path_)
r = run(dn, 60)
lo = dn["Low"].shift(1).rolling(20).min()
first = next(i for i in range(61, len(dn)) if dn["Close"].iloc[i] < lo.iloc[i])
check(r.status == "LOW20_EXIT" and r.exit_date == dn.index[first].date() and r.status_reason.startswith("20일 저점 이탈 청산"),
      f"종가 < 직전 20일 저점 → '20일 저점 이탈' 청산 ({r.exit_date}, 손익 {r.pnl_pct}%)")
d0 = bars(list(np.linspace(100, 110, 60)) + [96.0, 95.5], spread=0.001)
lo0 = d0["Low"].shift(1).rolling(20).min()
r = run(d0, 60)
check(d0["Close"].iloc[60] < lo0.iloc[60] and r.status != "LOW20_EXIT" or r.exit_date != d0.index[60].date(),
      "진입 당일(종가 < 20일 저점)은 20일 저점 판정 안 함")
r1 = run(d0.iloc[:61], 60)
check(r1.status == "ACTIVE", "진입 당일만 있으면 보유")
check("LOW20_EXIT" in BE.FINAL_STATUSES and "LOW20_EXIT" in A.bot_trader.FINAL, "청산 상태 목록(봇 계좌 매도)에 LOW20_EXIT")

# ── 3) 배치 통합: AI 0회 · 펀더멘탈 0회 · 기존 봇 영향 없음 ───────────────────────────────
AS_OF = date(2026, 11, 19)


def make_df(breakout=True, vol=2.0, n=120):
    c = np.r_[np.linspace(90, 100, n - 1), 106.0 if breakout else 99.0]
    v = np.r_[np.full(n - 1, 1e6), 1e6 * vol]
    return pd.DataFrame({"Open": c * 0.995, "High": np.r_[c[:-1] * 1.01, c[-1] * 1.005], "Low": c * 0.99, "Close": c, "Volume": v},
                        index=pd.bdate_range(end=AS_OF, periods=n))


tickers = ["ZZTL1", "ZZTL2", "ZZTL3"]
data = {"ZZTL1": make_df(True, 2.0), "ZZTL2": make_df(True, 1.1), "ZZTL3": make_df(False, 2.0)}
calls = {"ai": 0, "fund": 0}
S = A.AiSignal
saved = {k: getattr(BE, k) for k in ("fundamentals", "_news_for", "_drop_unfinished_bar", "universe", "_budget_add", "_budget_used", "_ai_pace")}
saved_d = {k: BE.D.get(k) for k in ("ai_json", "macro_ctx", "snapshot_earnings", "earnings_peek", "recent_disclosures", "on_features",
                                     "sync", "snapshot", "notify", "day_change", "split_market", "drop_decision", "roi_batch", "leading", "bull")}
saved_sleep = BE.time.sleep
run_key = f"bot_run:US:{AS_OF}"
with A.app.app_context():
    had_run = A.AiCache.query.filter_by(cache_key=run_key).first() is not None
    S.query.filter(S.ticker.like("ZZT%")).delete(synchronize_session=False)
    A.db.session.commit()
    try:
        BE.fundamentals = lambda t, d: (calls.__setitem__("fund", calls["fund"] + 1), {})[1]
        BE._news_for = lambda t: []
        BE._drop_unfinished_bar = lambda m, dd: dd
        BE.universe = lambda m: [(t, t) for t in tickers]
        BE._budget_add = lambda day, n=1: None
        BE._budget_used = lambda day: 0
        BE._ai_pace = lambda: None
        BE.time.sleep = lambda s: None
        BE.D.update(ai_json=lambda *a, **k: (calls.__setitem__("ai", calls["ai"] + 1), {"confidence": 90, "verdict": "pass"})[1],
                    macro_ctx=lambda m, force_refresh=False: {"regime": "neutral", "label": "중립", "score": 0, "line": ""},
                    snapshot_earnings=lambda ts: {}, earnings_peek=lambda t: None, recent_disclosures=lambda t: [],
                    on_features=None, sync=lambda px: {}, snapshot=lambda px: None, notify=lambda a, b: 0, day_change=lambda k, px: 0.0,
                    split_market=None, drop_decision=None, roi_batch=None, leading=lambda m, force=False: [], bull=lambda m, vix=None: {})
        with NoNetwork() as nn:
            res = BE.run_market("US", tickers=tickers, data=data, vix=15.0, index_above=True)
        sigs = S.query.filter(S.ticker.like("ZZT%")).all()
        check(nn.calls == [], "배치: 외부 네트워크 호출 0건")
        check(calls["ai"] == 0 and calls["fund"] == 0, f"AI 호출 {calls['ai']}회 · 펀더멘탈 조회 {calls['fund']}회 (중장기 추세 후보만인 종목)")
        check([(x.strategy_key, x.ticker) for x in sigs] == [("trend_long", "ZZTL1")],
              f"신호: 돌파 + 거래량 2배만 (1.1배 · 미돌파 제외) → {[(x.strategy_key, x.ticker) for x in sigs]}")
        sg = sigs[0] if sigs else None
        check(sg is not None and sg.target_price is None and abs(sg.stop_price - 106.0 * 0.93) < 1e-6 and sg.assessment_id is None
              and "55일 신고가 돌파" in (sg.reason or ""), f"신호 내용: 목표가 없음 · 손절 -7% · AI 평가 없음 · {sg.reason if sg else ''}")
        check(res["candidates"].get("trend_long") == 1 and all(res["candidates"].get(k, 0) == 0 for k in exp),
              f"후보 수 {res['candidates']}")
        check((res.get("trend_long") or {}).get("index_above_ma20") is True, "실행 기록에 지수 20일선 필터 상태")
        S.query.filter(S.ticker.like("ZZT%")).delete(synchronize_session=False)
        A.db.session.commit()
        res2 = BE.run_market("US", tickers=tickers, data=data, vix=15.0, index_above=False)
        check(res2["candidates"].get("trend_long", 0) == 0 and S.query.filter(S.ticker.like("ZZT%")).count() == 0,
              "지수 20일선 아래 → 신규 진입 0")

        # 추적: 장 마감 배치가 20일 저점(청산선)을 evidence 에 저장 → 보유 화면 '20일 저점까지 여유'
        A.db.session.add(S(strategy_key="trend_long", ticker="ZZTL9", name="ZZTL9", market="US", side="BUY",
                           signal_date=up.index[59].date(), price_at_signal=100.0, entry_price=100.0, target_price=None,
                           stop_price=93.0, rr=0.0, status="ACTIVE", fill_price=float(up["Open"].iloc[60]),
                           filled_date=up.index[60].date(), evidence_json=json.dumps({"path": "donchian_breakout"})))
        A.db.session.flush()
        BE.track_signals("US", {"ZZTL9": up}, BE.load_strategies(), commit=False)
        s9 = S.query.filter_by(ticker="ZZTL9").first()
        el = json.loads(s9.evidence_json).get("exit_line") or {}
        cur = float(up["Close"].iloc[-1])
        check(s9.status == "ACTIVE" and abs(el.get("low20", 0) - float(up["Low"].iloc[-20:].min())) < 1e-3,
              f"추적 후 evidence.exit_line 20일 저점 {el}")
        check(A._to_low20_pct(s9, cur) == round((el["low20"] / cur - 1) * 100, 2) and A._to_low20_pct(s9, cur) < 0,
              f"보유 화면 20일 저점까지 여유 {A._to_low20_pct(s9, cur)}%")
    finally:
        for k, v in saved.items():
            setattr(BE, k, v)
        BE.D.update(saved_d)
        BE.time.sleep = saved_sleep
        A.db.session.rollback()
        S.query.filter(S.ticker.like("ZZT%")).delete(synchronize_session=False)
        if not had_run:
            A.AiCache.query.filter_by(cache_key=run_key).delete(synchronize_session=False)
        A.db.session.commit()

    with A.app.test_client() as c:
        ov = c.get("/api/ai-bots/overview").get_json() or {}
    bm = {b["key"]: b for b in ov.get("bots", [])}
    t5 = bm.get("trend_long") or {}
    check(len(bm) == 5 and t5.get("color") and "55" in t5["summary"]["rule"] and "20거래일 저가" in t5["summary"]["exit"]
          and "익절 상한" in t5["summary"]["exit"], f"/api/ai-bots/overview 5봇 · 규칙: {t5.get('summary', {}).get('exit')}")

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
v2p = AA.trend_long_plan(100, 110, 90, 1.5, True, "KRW", high20=98, ma20=95, rs_score=22.4, rs_rank=4, rs_pct=1.2,
                         ret60=30, ret20=10, index_above_ma120=True, ma120_dist_pct=5.5, index_name="KOSPI")
check(v2p["high20"] == 98 and v2p["ma20"] == 95 and v2p["rs_rank"] == 4 and v2p["rs_pct"] == 1.2 and v2p["rs_score"] == 22.4,
      "v2 필드: high20 · ma20 · rs_rank · rs_pct · rs_score")
check(v2p["trail_trigger_pct"] == 15.0 and v2p["trail_stop_pct"] == 10.0, "v2 트레일링 +15% 후 -10%")
check(v2p["index_above_ma120"] is True and v2p["ma120_dist_pct"] == 5.5 and v2p["index_name"] == "KOSPI", "v2 국면 120일선")
check(v2p["dist_high20_pct"] == -2.0 and v2p["dist_ma20_pct"] == -5.0 and v2p["breakout20"] is True, "v2 거리 % · breakout20")
check(v2p["high55"] == 110 and v2p["low20"] == 90 and v2p["signal_state"] == "holding", "호환: high55 · low20 · signal_state 유지")
check(v2p["v2_state"] == "b2_top", "rank 4 → b2_top")
S = AA.tl_v2_state
check(S(100, 98, 95, 4, 1, False) == "regime_off", "지수 120일선 아래 → regime_off (최우선)")
check(S(94, 98, 95, 4, 1, True) == "below_ma20", "종가 < 20일선 → below_ma20")
check(S(100, 98, 95, 6, 1, True) == "b2_top" and S(100, 98, 95, 7, 1, True) == "b2_buffer", "경계: 6위 b2_top · 7위 b2_buffer")
check(S(100, 98, 95, 15, 1, True) == "b2_buffer" and S(100, 98, 95, 16, 15.0, True) == "b4", "경계: 15위 버퍼 · 16위 + 돌파 + 15% → b4")
check(S(100, 98, 95, 16, 15.1, True) == "none" and S(98, 98, 95, None, 1, True) == "near", "RS 15.1% → none · 돌파 전(=고가) → near")
check(S(100, 98, 95, None, None, None) == "none", "RS · 국면 모름 → none (차단 안 함)")
r5 = {"trend_long_plan": v2p}
AA.apply_live_price(r5, 90.0)
t5 = r5["trend_long_plan"]
check(t5["price"] == 90.0 and t5["dist_high20_pct"] == round((98 / 90 - 1) * 100, 2) and t5["dist_ma20_pct"] == round((95 / 90 - 1) * 100, 2)
      and t5["breakout20"] is False and t5["v2_state"] == "below_ma20" and t5["rs_rank"] == 4 and t5["index_above_ma120"] is True,
      "apply_live_price: 실시간가로 20일 고가 · 20일선 거리 재계산, RS · 국면 유지")
check(AA.trend_long_plan(100, None, None, 1.5, high20=98, ma20=95) is not None, "55/20 없어도 20일 고가 · 20일선만으로 계산")
vi = AA.tl_v2_inputs(make_df(breakout=True))
check(vi.get("high20") and vi.get("ma20") and vi.get("rs_score") is not None, f"tl_v2_inputs: 일봉 → high20 · ma20 · rs_score {vi}")
import screening.trends_scanner as _TS
_cl = make_df(breakout=True)["Close"]
check(abs(vi["rs_score"] - _TS.rs_score_of(_cl)) < 0.05, "RS 점수 식 = 스캐너 rs_score_of (0.6×60일 + 0.4×20일)")
tpa = res.get("trend_long_plan") or {}
check("high20" in tpa and "rs_score" in tpa and "v2_state" in tpa, "analyze_signals 응답에 v2 필드")
import app as _A2
check(int(_A2._ANALYZE_VER[1:]) >= 16, f"분석 캐시 버전 {_A2._ANALYZE_VER} ≥ v16 (v2 필드 없는 옛 응답 재사용 안 함)")

print(f"\n{passed} passed, {failed} failed")
print("ALL PASS" if not failed else "SOME FAILED")


def test_all_checks_passed():
    """pytest 용: 위 검사는 import 때 실행된다. 하나라도 실패하면 여기서 실패."""
    assert failed == 0, f"{failed} checks failed (위 ✗ 출력 참고)"


if __name__ == "__main__":
    sys.exit(1 if failed else 0)
