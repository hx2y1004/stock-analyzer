"""AI 봇 ↔ 추세 3상태(trend_setups.trend_state) 선택적 연동 단위 테스트 (네트워크 없음).

다루는 것
  1) 봇별 규칙 (trend_policy): 공격형 하락 임박 차단 · +5(상승 임박 · 상승 지속 D+15 이내) / 균형형 차단 · +4(D+20 이내)
     / 안정형 상승 임박만 +3 (차단 없음) / 중장기 추세 · 기준선 정량은 전부 영향 없음
  2) 공격형 보유 방어 (apply_extra_exits): 하락 임박 + 종가 < MA20 → TREND_EXIT, 수익 중이면 손절을 진입가로 상향.
     기존 손절보다 낮추지 않음 · 균형형 · 중장기 · 기준선 보유는 그대로 · 상태 자료 없으면 기존 그대로
  3) 상향 손절은 기준일 다음 봉부터만 적용 (track_signals 재계산에서 소급 손절 없음) · 장중 체크도 같은 기준
  4) 장 마감 배치 통합 (run_market dry-run): 하락 임박 차단 · 가산 기록 · 기준선 정량 · 중장기 추세 후보 불변 ·
     trend_map 없음/예외 → 기존과 같은 결과 · 외부 호출 0
  5) 장중 돌파 (bot_intraday): 하락 임박 차단 + intraday_status 기각 사유 · +5 정렬 (Track A eff_score · Track B 안정 정렬)
     · evidence 기록 · 자료 없으면 후보 그대로
실행:  python tests/test_bot_trend_integration.py      (저장소 루트에서 · pytest 도 가능)
"""
import json
import os
import socket
import sys
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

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
import bots.bot_engine as BE
import bots.bot_intraday as BI
import screening.trend_setups as TS

KEYS = ("aggressive_momentum", "balanced_swing", "conservative_value", "trend_long", "baseline_quant")

# ── 1) 봇별 규칙 ──────────────────────────────────────────────────────────────────
P = BE.trend_policy
check(P("aggressive_momentum", ("turning_down", None)) == (True, 0, "추세 하락 임박"), "공격형: 하락 임박 → 신규 차단")
check(P("aggressive_momentum", ("turning_up", None)) == (False, 5, "추세 초입(상승 임박)"), "공격형: 상승 임박 +5")
check(P("aggressive_momentum", ("uptrend", 15)) == (False, 5, "추세 초입(상승 D+15)") and P("aggressive_momentum", ("uptrend", 16))[1] == 0,
      "공격형: 상승 지속 D+15 까지만 +5 (D+16 은 0)")
check(P("balanced_swing", ("turning_down", 3))[0] is True and P("balanced_swing", ("turning_up", None))[1] == 4,
      "균형형: 하락 임박 차단 · 상승 임박 +4")
check(P("balanced_swing", ("uptrend", 20)) == (False, 4, "추세 초입(상승 D+20)") and P("balanced_swing", ("uptrend", 21))[1] == 0,
      "균형형: 상승 지속 D+20 까지만 +4")
check(P("conservative_value", ("turning_up", None)) == (False, 3, "추세 초입(상승 임박)"), "안정형: 상승 임박 +3")
check(P("conservative_value", ("uptrend", 2)) == (False, 0, None) and P("conservative_value", ("turning_down", 1)) == (False, 0, None),
      "안정형: 상승 지속 가산 없음 · 하락 임박 차단 없음")
check(all(P(k, (s, 2)) == (False, 0, None) for k in ("trend_long", "baseline_quant")
          for s in ("turning_up", "uptrend", "turning_down")), "중장기 추세 · 기준선 정량: 어떤 상태에도 차단 · 가산 없음")
check(all(P(k, None) == (False, 0, None) and P(k, (None, None)) == (False, 0, None) for k in KEYS),
      "상태 없음(trend_state=None · 행 없음) → 모든 봇 기존 그대로")
check(P("aggressive_momentum", ("uptrend", None))[1] == 0, "상승 지속인데 경과일 없음 → 가산 없음")
check("trend_long" not in BE.TREND_POLICY and "baseline_quant" not in BE.TREND_POLICY and BE.TREND_DEFEND_KEYS == ("aggressive_momentum",),
      "정책 표: AI 봇 3종만 · 보유 방어는 공격형만")

# ── 2) 공격형 보유 방어 ─────────────────────────────────────────────────────────────
D0 = date(2026, 11, 20)


def sig(key, t="ZZWS", fill=100.0, stop=96.0, ev=None):
    return SimpleNamespace(strategy_key=key, ticker=t, status="ACTIVE", fill_price=fill, stop_price=stop, filled_date=D0 - timedelta(days=5),
                           target_price=112.0, peak_price=fill, holding_days=0, status_reason=None, exit_price=None, exit_date=None,
                           pnl_pct=None, evidence_json=json.dumps(ev) if ev else None)


def fx(close, ma20, d=D0):
    return {"date": d, "close": close, "ma20": ma20, "prev_rsi": 50, "rsi": 50, "macd_dead": False}


with A.app.app_context():
    strategies = BE.load_strategies()
STRAT = {s["key"]: s for s in strategies}
TD = {"ZZWS": ("turning_down", 2)}

s1 = sig("aggressive_momentum")
acts = BE.apply_extra_exits([s1], {"ZZWS": fx(98.0, 99.0)}, strategies, {}, trend_map=TD)
check(s1.status == "TREND_EXIT" and s1.exit_price == 98.0 and s1.exit_date == D0 and "20일선 이탈" in s1.status_reason
      and acts and acts[0]["action"] == "exit", f"공격형 하락 임박 + 종가 < MA20 → 즉시 TREND_EXIT ({s1.status_reason})")
check(s1.pnl_pct == round(BE._fee_adj_pnl(100.0, 98.0, 0.15), 2), "청산 수익률은 기존 비용 차감 식")

s2 = sig("aggressive_momentum")
acts = BE.apply_extra_exits([s2], {"ZZWS": fx(104.0, 101.0)}, strategies, {}, trend_map=TD)
g = BE.trend_guard(s2)
check(s2.status == "ACTIVE" and g == (100.0, D0) and s2.stop_price == 96.0 and acts[0]["action"] == "raise_stop",
      f"공격형 하락 임박 · 수익 중 → 손절을 진입가 100 으로 상향 (기준일 {D0}, 원래 손절 컬럼 96 유지) → {g}")
ev2 = json.loads(s2.evidence_json)["trend_guard"]
check(ev2["prev_stop"] == 96.0 and ev2["state"] == "turning_down", "evidence.trend_guard 에 이전 손절 · 상태 기록")

s3 = sig("aggressive_momentum", stop=101.0)              # 이미 진입가보다 높은 손절 (낮추지 않음)
BE.apply_extra_exits([s3], {"ZZWS": fx(104.0, 101.0)}, strategies, {}, trend_map=TD)
check(s3.status == "ACTIVE" and BE.trend_guard(s3) is None and s3.stop_price == 101.0, "기존 손절 101 > 진입가 → 그대로 (낮추지 않음)")
s4 = sig("aggressive_momentum", ev={"trend_guard": {"stop": 100.0, "from": "2026-11-19"}})
BE.apply_extra_exits([s4], {"ZZWS": fx(105.0, 101.0)}, strategies, {}, trend_map=TD)
check(BE.trend_guard(s4) == (100.0, date(2026, 11, 19)), "이미 상향된 손절과 같으면 기준일도 그대로 (다시 쓰지 않음)")
s5 = sig("aggressive_momentum")                          # 손실 중 · 20일선 위 → 아무것도 안 함
BE.apply_extra_exits([s5], {"ZZWS": fx(99.0, 98.0)}, strategies, {}, trend_map=TD)
check(s5.status == "ACTIVE" and BE.trend_guard(s5) is None, "손실 중 · 20일선 위 → 변경 없음 (손절을 낮추거나 진입가로 끌어올리지 않음)")
for st_state in ("turning_up", "uptrend"):
    s6 = sig("aggressive_momentum")
    BE.apply_extra_exits([s6], {"ZZWS": fx(98.0, 99.0)}, strategies, {}, trend_map={"ZZWS": (st_state, 3)})
    check(s6.status == "ACTIVE" and BE.trend_guard(s6) is None, f"{st_state} 상태면 방어 없음 (20일선 아래여도)")
for k in ("balanced_swing", "conservative_value", "trend_long", "baseline_quant"):
    s7, s8 = sig(k), sig(k)
    if k in ("balanced_swing", "trend_long", "baseline_quant"):
        s7.target_price = s8.target_price = (None if k == "trend_long" else 112.0)
    BE.apply_extra_exits([s7], {"ZZWS": fx(98.0, 99.0)}, strategies, {}, trend_map=TD)
    BE.apply_extra_exits([s8], {"ZZWS": fx(104.0, 101.0)}, strategies, {}, trend_map=TD)
    check(s7.status == "ACTIVE" and s8.status == "ACTIVE" and BE.trend_guard(s8) is None and s8.stop_price == 96.0,
          f"{k}: 하락 임박이어도 보유 청산 · 손절 변경 없음")
s9 = sig("aggressive_momentum")
check(BE.apply_extra_exits([s9], {"ZZWS": fx(98.0, 99.0)}, strategies, {}) == [] and s9.status == "ACTIVE",
      "trend_map 없음 → 기존 apply_extra_exits 그대로 (추세 방어 없음)")
a_fatal = SimpleNamespace(fatal_risk=True, structural_risk=False, summary="악재")
s10 = sig("aggressive_momentum")
BE.apply_extra_exits([s10], {"ZZWS": fx(98.0, 99.0)}, strategies, {"ZZWS": a_fatal}, trend_map=TD)
check(s10.status == "AI_RISK_EXIT", "AI 악재 청산이 있으면 그 사유 우선 (추세 방어는 다른 사유가 없을 때만)")

# ── 3) 상향 손절은 기준일 다음 봉부터 (소급 없음) ─────────────────────────────────────
check(BE.guard_floor((100.0, D0), D0) is None and BE.guard_floor((100.0, D0), D0 + timedelta(days=1)) == 100.0
      and BE.guard_floor(None, D0) is None, "guard_floor: 기준일 당일은 미적용 · 다음 날부터 적용")
ex = STRAT["aggressive_momentum"]["params"]["exit"]
s11 = sig("aggressive_momentum", stop=96.0)
check(BE._bar_exit(s11, ex, 101, 102, 97, False, floor=None) == (None, None)
      and BE._bar_exit(s11, ex, 101, 102, 97, False, floor=100.0) == ("TRAILING_STOP", 100.0)
      and BE._bar_exit(s11, ex, 101, 102, 97, False, floor=90.0) == (None, None),
      "_bar_exit: floor 가 기존 손절보다 높을 때만 사용 (90 은 무시 — 낮추지 않음)")
idx = pd.bdate_range("2026-11-16", periods=5)          # 11-16(체결) 17 18 19 20
bars = pd.DataFrame({"Open": [100, 100, 103, 102, 101], "High": [101, 103, 104, 102, 102],
                     "Low": [99, 98, 101, 100.5, 99.5], "Close": [100, 102, 103, 101, 100]}, index=idx, dtype=float)


def walk(n, guard_from):
    s = sig("aggressive_momentum", stop=96.0, ev={"trend_guard": {"stop": 100.0, "from": guard_from}})
    s.filled_date = idx[0].date()
    BE._advance_active(s, bars.iloc[:n], STRAT["aggressive_momentum"], 0.15)
    return s


s12 = walk(4, "2026-11-17")
check(s12.status == "ACTIVE", "11-17 저가 98(상향 손절 100 아래)은 기준일 당일이라 재계산해도 손절 안 됨 (소급 없음)")
s13 = walk(5, "2026-11-17")
check(s13.status == "TRAILING_STOP" and s13.exit_price == 100.0 and s13.exit_date == idx[4].date(),
      f"기준일 이후 저가 99.5 ≤ 100 → 상향 손절 체결 ({s13.status}, {s13.exit_price}, {s13.exit_date})")
s14 = sig("aggressive_momentum", stop=96.0)
s14.filled_date = idx[0].date()
BE._advance_active(s14, bars, STRAT["aggressive_momentum"], 0.15)
check(s14.status == "ACTIVE", "trend_guard 없으면 같은 봉에서 기존처럼 보유 (손절 96)")

# ── 4) 장 마감 배치 통합 ───────────────────────────────────────────────────────────
AS_OF = date(2026, 11, 19)
tickers = ["ZZWA", "ZZWB", "ZZWC", "ZZWD"]
TMAP = {"ZZWA": ("turning_down", 2), "ZZWB": ("turning_up", None), "ZZWC": ("uptrend", 18)}


def feat(close):
    return dict(date=AS_OF, close=close, open=100.0, high=close + 0.5, low=99.5, prev_close=100.5, ma5=101.0, ma20=100.5, ma60=96.0,
                prev_ma20=99.9, rsi=60.0, prev_rsi=58.0, macd=0.2, macd_signal=0.1, macd_hist=0.1, prev_macd_hist=0.05, macd_up=True,
                macd_golden=True, macd_dead=False, cloud_top=97.0, above_cloud=True, bb_pos=60.0, prev_bb_pos=55.0, atr=2.0,
                vol_ratio=1.8, low20=96.0, high60=120.0, bullish_candle=True, chg_pct=0.5, market="US")


CLOSE = {"ZZWA": 101.0, "ZZWB": 101.1, "ZZWC": 101.2, "ZZWD": 101.3}
BY_CLOSE = {v: k for k, v in CLOSE.items()}


def make_df(n=120):
    ix = pd.bdate_range(end=AS_OF, periods=n)
    c = np.linspace(90, 101, n)
    return pd.DataFrame({"Open": c, "High": c * 1.01, "Low": c * 0.99, "Close": c, "Volume": np.full(n, 5e6)}, index=ix)


data = {t: make_df() for t in tickers}
fund_order = []
saved = {k: getattr(BE, k) for k in ("compute_features", "fundamentals", "_news_for", "_drop_unfinished_bar", "universe", "_final_check")}
saved_d = {k: BE.D.get(k) for k in ("on_features", "snapshot_earnings", "earnings_peek", "recent_disclosures", "split_market",
                                     "drop_decision", "leading_themes", "trend_map", "snapshot_fund")}
saved_sleep = BE.time.sleep


class NoNetwork:
    def __enter__(self):
        self.calls, self._orig = [], socket.socket.connect
        socket.socket.connect = lambda s_, a_: (self.calls.append(a_), (_ for _ in ()).throw(OSError("no net")))[1]
        return self

    def __exit__(self, *a):
        socket.socket.connect = self._orig


def run(tmap_fn):
    seen = []
    BE._final_check = lambda st, path, x, fd, a, vix, as_of: (seen.append((st["key"], BY_CLOSE.get(x["close"]))), "시험 중단")[1]
    BE.D["trend_map"] = tmap_fn
    fund_order.clear()
    with NoNetwork() as nn:
        res = BE.run_market("US", dry_run=True, tickers=tickers, data=data, vix=18.0,
                            macro={"regime": "neutral", "label": "중립", "score": 0, "line": ""}, leading=[], bull={}, index_above=True)
    return res, sorted(seen), nn.calls


with A.app.app_context():
    try:
        BE.compute_features = lambda df, _m={id(v): k for k, v in data.items()}: feat(CLOSE[_m[id(df)]])
        BE.fundamentals = lambda t, df: (fund_order.append(t), {"fund_score": 90, "factors": {}, "dcf_fair": 150, "analyst_target": 150,
                                                               "earnings_date": None})[1]
        BE._news_for = lambda t: []
        BE._drop_unfinished_bar = lambda m, dd: dd
        BE.universe = lambda m: [(t, t) for t in tickers]
        BE.time.sleep = lambda s: None
        BE.D.update(on_features=None, snapshot_earnings=lambda ts: {}, earnings_peek=lambda t: None, recent_disclosures=lambda t: [],
                    split_market=None, drop_decision=None, leading_themes=None, snapshot_fund=lambda ts: {})
        r0, seen0, net0 = run(None)
        r1, seen1, net1 = run(lambda m: dict(TMAP))
        f1 = list(fund_order)
        r2, seen2, net2 = run(lambda m: (_ for _ in ()).throw(RuntimeError("db down")))
        check(net0 == net1 == net2 == [], "배치(추세 연동 포함): 외부 네트워크 호출 0건")
        by0 = {}
        for k, t in seen0:
            by0.setdefault(k, set()).add(t)
        by1 = {}
        for k, t in seen1:
            by1.setdefault(k, set()).add(t)
        check(by0.get("aggressive_momentum") == set(tickers) and by0.get("balanced_swing") == set(tickers),
              f"(대조) 상태 자료 없으면 공격형 · 균형형 모두 4종목 심사 → {by0}")
        check(by1.get("aggressive_momentum") == {"ZZWB", "ZZWC", "ZZWD"} and by1.get("balanced_swing") == {"ZZWB", "ZZWC", "ZZWD"},
              f"하락 임박 ZZWA → 공격형 · 균형형 신규 차단 → {by1.get('aggressive_momentum')}")
        check(by1.get("baseline_quant") == by0.get("baseline_quant") and "ZZWA" in (by1.get("baseline_quant") or set()),
              "기준선 정량: 하락 임박이어도 그대로 심사 (대조군 불변)")
        check(by1.get("trend_long") == by0.get("trend_long") and by1.get("conservative_value") == by0.get("conservative_value"),
              "중장기 추세 · 안정형 후보 불변")
        check(r1["trend_blocked"] == {"aggressive_momentum": 1, "balanced_swing": 1} and r1["trend_states"] == 3,
              f"summary.trend_blocked · trend_states → {r1['trend_blocked']} / {r1['trend_states']}")
        check(r1["trend_bonus"] == {"aggressive_momentum": 1, "balanced_swing": 2},
              f"가산: 공격형 1(상승 임박만, D+18 은 15 초과) · 균형형 2(상승 임박 + D+18) → {r1['trend_bonus']}")
        rj = r1["rejected"]
        check(any(z["ticker"] == "ZZWA" and z["why"] == BE.TREND_BLOCK_WHY for z in rj.get("aggressive_momentum", []))
              and not any(z["ticker"] == "ZZWA" and z["why"] == BE.TREND_BLOCK_WHY for z in rj.get("baseline_quant", [])),
              "실행 로그 기각 사유 '추세 하락 임박 (신규 진입 차단)' (공격형 · 균형형만)")
        check(r1["candidates"]["baseline_quant"] == r0["candidates"]["baseline_quant"]
              and r1["candidates"]["trend_long"] == r0["candidates"]["trend_long"], "후보 수: 기준선 · 중장기 동일")
        check(f1 and f1[0] == "ZZWB", f"펀더멘탈 상위 순서: 가산 받은 상승 임박 ZZWB 가 먼저 → {f1}")
        check(seen2 == seen0 and r2["trend_blocked"] == {} and r2["trend_bonus"] == {} and r2["trend_states"] == 0,
              "trend_map 조회 예외 → {} 로 처리, 기존과 완전히 같은 심사")
        check(r0["trend_blocked"] == {} and r0["trend_bonus"] == {} and r0["trend_defense"] == [], "trend_map 없음 → 기록도 비어 있음")
    finally:
        for k, v in saved.items():
            setattr(BE, k, v)
        BE.D.update(saved_d)
        BE.time.sleep = saved_sleep
        A.db.session.rollback()

# 우선순위: 정렬 키 · 근거 문구 (신뢰도 · 정량 점수 자체는 불변)
z_plain = {"conf": 80, "rr": 2.0, "ev": {}}
z_up = {"conf": 77, "rr": 1.9, "ev": {"trend_entry": "추세 초입(상승 임박)", "trend_bonus": 5}}
check(BE._tbonus(z_up["ev"]) == 5 and BE._tbonus({}) == 0 and BE._tbonus(None) == 0, "_tbonus")
check(sorted([z_plain, z_up], key=lambda z: (-(z["conf"] + BE._tbonus(z["ev"])), -z["rr"]))[0] is z_up and z_up["conf"] == 77,
      "신뢰도 77 + 5 가 80 보다 먼저 (conf 값은 그대로)")
line = BE._one_line({"use_ai": False}, {"a": None, "path": "momentum", "rr": 2.0, "x": {"rsi": 60.0}, "target": 110.0,
                                        "ev": {"trend_entry": "추세 초입(상승 D+4)"}})
check("추세 초입(상승 D+4)" in line, f"신호 한 줄 근거에 추세 초입 표기 → {line}")

# ── 5) 장중 돌파 ─────────────────────────────────────────────────────────────────
KST = ZoneInfo("Asia/Seoul")
NOW = datetime(2026, 12, 2, 10, 0, tzinfo=KST)
TODAY = NOW.date()
S = A.AiSignal


def cand(t, score=70, track=BI.TRACK_A, eff=None, vol=1.5):
    return {"ticker": t, "name": t, "prev_close": 100.0, "price": 101.0, "pivot": 99.0, "pivot_kind": "20일 고점",
            "avg_volume20": 50_000_000, "total_score": score, "eff_score": eff if eff is not None else score,
            "leading_today": None, "fund_score": 60, "change_pct": 1.0, "breakout_at": None, "track": track, "vol_ratio": vol}


saved_map = BE.D.get("trend_map")
try:
    BE.D["trend_map"] = lambda m: {"ZZWJ1.KS": ("turning_up", None), "ZZWJ3.KS": ("uptrend", 9), "ZZWJ4.KS": ("uptrend", 30),
                                   "ZZWJ5.KS": ("turning_down", 1), "ZZWJ7.KS": ("turning_up", None)}
    cs = [cand("ZZWJ2.KS", 74), cand("ZZWJ1.KS", 72), cand("ZZWJ3.KS", 66), cand("ZZWJ4.KS", 80), cand("ZZWJ5.KS", 90),
          cand("ZZWJ6.KS", 60, BI.TRACK_B, eff=65), cand("ZZWJ7.KS", 60, BI.TRACK_B, eff=65)]
    out, tmap = BI.apply_trend("KR", cs)
    order = [c["ticker"] for c in out]
    by = {c["ticker"]: c for c in out}
    check(order[:5] == ["ZZWJ5.KS", "ZZWJ4.KS", "ZZWJ1.KS", "ZZWJ2.KS", "ZZWJ3.KS"],
          f"Track A: eff_score +5 후 재정렬 (72→77 이 74 보다 먼저, D+30 은 가산 없음) → {order[:5]}")
    check(by["ZZWJ1.KS"]["eff_score"] == 77 and by["ZZWJ1.KS"]["total_score"] == 72 and by["ZZWJ1.KS"]["trend_entry"] == "추세 초입(상승 임박)"
          and by["ZZWJ3.KS"]["trend_entry"] == "추세 초입(상승 D+9)" and "trend_bonus" not in by["ZZWJ4.KS"],
          "eff_score(정렬) +5 · total_score(신뢰도용) 그대로 · 근거 문구")
    check(order[5:] == ["ZZWJ7.KS", "ZZWJ6.KS"] and by["ZZWJ7.KS"]["eff_score"] == 70, f"Track B: 가산 종목 먼저 (안정 정렬) → {order[5:]}")
    check(by["ZZWJ5.KS"].get("trend_blocked") is True, "하락 임박 → trend_blocked 표시 (루프에서 기각)")
    again, _ = BI.apply_trend("KR", [dict(by["ZZWJ1.KS"], _watch=True)])
    check(again[0]["eff_score"] == 77, "눌림목 감시로 되살린 후보는 원래 점수에서 다시 가산 (중복 +5 없음)")
    BE.D["trend_map"] = None
    same, tm = BI.apply_trend("KR", cs)
    check(same == cs and tm == {}, "상태 자료 없음 → 후보 · 순서 그대로")
    BE.D["trend_map"] = lambda m: (_ for _ in ()).throw(RuntimeError("db down"))
    check(BI.apply_trend("KR", cs)[0] == cs, "조회 예외 → 후보 그대로")
finally:
    BE.D["trend_map"] = saved_map


def cleanup():
    with A.app.app_context():
        ids = [s.id for s in S.query.filter(S.ticker.like("ZZWJ%")).all()]
        if ids:
            A.BotPosition.query.filter(A.BotPosition.signal_id.in_(ids)).delete(synchronize_session=False)
        S.query.filter(S.ticker.like("ZZWJ%")).delete(synchronize_session=False)
        A.AiStockAssessment.query.filter(A.AiStockAssessment.ticker.like("ZZWJ%")).delete(synchronize_session=False)
        A.db.session.commit()


with A.app.app_context():
    cleanup()
    ai_calls = []
    saved = {k_: getattr(BE, k_) for k_ in ("_budget_used", "_budget_add", "_ai_pace", "_news_for")}
    saved_d = {k_: BE.D.get(k_) for k_ in ("ai_json", "notify", "sync", "snapshot", "macro_cached", "snapshot_earnings", "earnings_peek",
                                           "recent_disclosures", "krx_prev", "trend_map")}
    saved_fetch = BI.fetch_news
    cap_key = BI._cap_key("KR", TODAY)
    had_cap = A.AiCache.query.filter_by(cache_key=cap_key).first()
    had_payload = had_cap.payload_json if had_cap else None
    try:
        BE._budget_used = lambda day: 0
        BE._budget_add = lambda day, n=1: None
        BE._ai_pace = lambda: None
        BE._news_for = lambda t: []
        BI.fetch_news = lambda t, timeout=None: []
        BE.D.update(ai_json=lambda sysm, user, **kw: (ai_calls.append(kw.get("ticker")),
                                                      {"confidence": 90, "verdict": "pass", "catalyst": True, "fatal_risk": False,
                                                       "structural_risk": False, "summary": "돌파"})[1],
                    notify=lambda new, closed: 0, sync=lambda px: {"bought": 0}, snapshot=lambda px: None,
                    macro_cached=lambda m: None, snapshot_earnings=lambda ts: {}, earnings_peek=lambda t: None,
                    recent_disclosures=lambda t: [], krx_prev=lambda t: None,
                    trend_map=lambda m: {"ZZWJ8.KS": ("turning_down", 1), "ZZWJ9.KS": ("turning_up", None)})
        BE.D["ai_cache"].put(cap_key, None, "bot_ai_budget", {"n": 0}, None, 3 * 86400, use_mem=False)
        orig = socket.socket.connect
        net = []
        socket.socket.connect = lambda s_, a_: (net.append(a_), (_ for _ in ()).throw(OSError("no net")))[1]
        try:
            r = BI.run("KR", now=NOW, cands=[cand("ZZWJ8.KS", 90), cand("ZZWJ9.KS", 70)])
        finally:
            socket.socket.connect = orig
        check(r["entered"] == ["ZZWJ9.KS"] and net == [] and "ZZWJ8.KS" not in ai_calls,
              f"장중: 하락 임박 ZZWJ8 차단(AI 호출도 없음) · 상승 임박 ZZWJ9 진입 · 외부 호출 0 → {r['entered']}")
        check(r["rejected"].get("ZZWJ8.KS") == BE.TREND_BLOCK_WHY and r["trend_blocked"] == 1 and r["trend_bonus"] == 1,
              f"intraday 기각 사유 · trend_blocked/trend_bonus 집계 → {r['rejected'].get('ZZWJ8.KS')}")
        last = (BI.last_status() or {}).get("KR") or {}
        check(last.get("trend_blocked") == 1 and last.get("trend_bonus") == 1
              and any(z["reason"] == BE.TREND_BLOCK_WHY for z in last.get("rejected") or []),
              "intraday_status(last_status)에 하락 임박 차단 반영")
        s9 = S.query.filter_by(ticker="ZZWJ9.KS").first()
        e9 = json.loads(s9.evidence_json)
        check(e9.get("trend_entry") == "추세 초입(상승 임박)" and e9.get("trend_bonus") == 5 and e9.get("eff_score") == 75
              and s9.confidence == round(0.6 * 90 + 0.4 * 70) and s9.quant_score == 70,
              f"evidence 에 추세 초입 근거 · 신뢰도 · 정량 점수는 원래 점수 기준 (신뢰도 {s9.confidence})")
        check(S.query.filter(S.ticker.like("ZZWJ%"), S.strategy_key != "aggressive_momentum").count() == 0,
              "장중 연동은 공격형만 (다른 봇 신호 없음)")
    finally:
        for k_, v in saved.items():
            setattr(BE, k_, v)
        BE.D.update(saved_d)
        BI.fetch_news = saved_fetch
        if had_cap is None:
            A.AiCache.query.filter_by(cache_key=cap_key).delete(synchronize_session=False)
        else:
            row = A.AiCache.query.filter_by(cache_key=cap_key).first()
            if row:
                row.payload_json = had_payload
        A.db.session.commit()
        A.db.session.rollback()
    cleanup()

# trend_setups.trend_state_map: 상태 있는 종목만 · 시장 필터
with A.app.app_context():
    M = A.TrendSetup
    M.query.filter(M.ticker.like("ZZWM%")).delete(synchronize_session=False)
    A.db.session.add_all([M(ticker="ZZWM1.KS", market="KR", name="a", trend_state="turning_up", trend_days=None),
                          M(ticker="ZZWM2.KS", market="KR", name="b", trend_state=None),
                          M(ticker="ZZWM3", market="US", name="c", trend_state="uptrend", trend_days=4)])
    A.db.session.commit()
    try:
        kr = {k: v for k, v in TS.trend_state_map("KR").items() if k.startswith("ZZWM")}
        us = {k: v for k, v in TS.trend_state_map("US").items() if k.startswith("ZZWM")}
        check(kr == {"ZZWM1.KS": ("turning_up", None)} and us == {"ZZWM3": ("uptrend", 4)},
              f"trend_state_map: 상태 있는 행만 · 시장별 → {kr} / {us}")
        check(BE.D.get("trend_map") is TS.trend_state_map, "app 연결: bot_engine.D['trend_map'] = trend_setups.trend_state_map")
    finally:
        M.query.filter(M.ticker.like("ZZWM%")).delete(synchronize_session=False)
        A.db.session.commit()

print(f"\n{passed} passed, {failed} failed")
print("ALL PASS" if not failed else "SOME FAILED")


def test_all_checks_passed():
    """pytest 용: 위 검사는 import 때 실행된다. 하나라도 실패하면 여기서 실패."""
    assert failed == 0, f"{failed} checks failed (위 ✗ 출력 참고)"


if __name__ == "__main__":
    sys.exit(1 if failed else 0)
