"""PR 2 — 코어-위성 안정형 은퇴 + 섹터 롱숏 (AI) 단위 테스트 (네트워크 없음).

  1) 전략 교체: balanced_swing 은퇴(RETIRED) · regime_longshort 2번째 슬롯 등록 · KILL_KEYS · 파라미터
  2) 유동성 · 데이터: 한국 20일 평균 거래대금 10억 하한 · 일봉 65일 미만 제외
  3) 고변동 차단: 한국 KOSPI RV20 ≥ 28% · 미국 VIX ≥ 30
  4) 레짐: BULL 2일 연속 · BEAR 3일 연속 · NEUTRAL 보유 유지 + RS 1위 12.5% 1개
  5) 과매도 가드 (오늘 -8% 이하 · -8% 뒤 -5% 위 회복 전 보류)
  6) 스퀴즈 배수 LOW 1.0 · MEDIUM 0.5 · HIGH 0.0, 실패 · 예산 초과 → MEDIUM(0.5), HIGH 그림자 ai_cache 무만료
  7) 인버스 손절 ATR 1.5% → -4 · 3% → -6 · 5% → -8, 롱 손절 None
  8) _bar_exit regime_ls 손절 · 트레일링, _advance_active 최대 보유 없음, 갭 가드 미적용(track_signals · intraday_check),
     intraday_check 5분 손절
  9) is_etf 한국 ETF 수수료 0.115 / 0.115
로컬 DB 에 'ZZRLS' 시험 행을 넣으면 끝나고 지운다.
실행:  python tests/test_regime_longshort.py      (저장소 루트에서 · pytest 도 가능)
"""
import json
import os
import socket
import sys
from datetime import date, timedelta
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
import bots.bot_engine as BE
import bots.bot_regime_ls as RL
import bots.bot_risk as R

AS_OF = date(2026, 11, 19)
N = 200


def bars(closes, end=AS_OF, vol=1e6, spread=0.005):
    c = np.asarray(closes, dtype=float)
    return pd.DataFrame({"Open": c, "High": c * (1 + spread), "Low": c * (1 - spread), "Close": c,
                         "Volume": np.full(len(c), vol)}, index=pd.bdate_range(end=end, periods=len(c)))


def flat_then(tail, base=100.0, n=N):
    return [base] * (n - len(tail)) + list(tail)


def trend(slope, n=N, base=100.0):
    return [base * (1 + slope) ** i for i in range(n)]


# ── 1) 전략 교체 ──────────────────────────────────────────────────────────────────
keys = [s["key"] for s in BE.DEFAULT_STRATEGIES]
check("balanced_swing" not in keys and keys[1] == "regime_longshort", f"DEFAULT 순서: 2번째 = regime_longshort {keys}")
check("balanced_swing" in BE.RETIRED_KEYS and any(s["key"] == "balanced_swing" for s in BE.RETIRED_STRATEGIES)
      and "conservative_value" in BE.RETIRED_KEYS, "balanced_swing 은퇴 (RETIRED_KEYS · RETIRED_STRATEGIES)")
rl = BE.DEFAULT_STRATEGIES[1]
p = rl["params"]
check(rl["name"] == "섹터 롱숏 (AI)" and rl["emoji"] == "🔄" and rl["kind"] == "regime_ls" and rl["use_ai"] is True,
      "등록 메타: 이름 · 이모지 · kind regime_ls · use_ai")
check(p["exit"] == {"mode": "regime_ls", "trail_trigger_pct": 4.0, "trail_pct": 3.0, "rr_min": 0}
      and p["risk"] == {"max_positions": 4, "market_max_positions": {"KR": 2, "US": 2}, "max_new_per_day": 4,
                        "max_sector_weight": 1.0, "mdd_kill_pct": -15.0} and "max_market_weight" not in p["risk"],
      "파라미터: exit regime_ls 4/3 · risk 4종목 · 시장별 2 · max_market_weight 없음")
check("regime_longshort" in R.KILL_KEYS and "regime_ls" in BE.V2_KINDS, "KILL_KEYS · V2_KINDS 포함")
check(BE.strategy_params("balanced_swing") is not None and BE.strategy_params("regime_longshort")["exit"]["mode"] == "regime_ls",
      "strategy_params: 은퇴 전략도 조회 가능 (reset_v2_pr3 호환)")
check(A.BOT_COLORS.get("regime_longshort") == "#3b82f6", "BOT_COLORS regime_longshort")
check(len(RL.KR_LONG) == 11 and len(RL.US_LONG) == 11 and set(RL.KR_SHORT) == {"114800.KS", "251340.KS"}
      and set(RL.US_SHORT) == {"SH", "PSQ", "RWM"}, "ETF 유니버스 (한국 롱 11 · 인버스 2 · 미국 롱 11 · 인버스 3)")

# ── 2) 유동성 · 데이터 ─────────────────────────────────────────────────────────────
ok_lo, why_lo = RL.eligible(bars([10_000.0] * 120, vol=99_999), "KR")       # 20일 평균 9.99억
ok_hi, _ = RL.eligible(bars([10_000.0] * 120, vol=100_001), "KR")           # 10.0001억
check(not ok_lo and ok_hi and "거래대금" in why_lo, f"한국 10억 하한 ({why_lo})")
ok_us, _ = RL.eligible(bars([100.0] * 120, vol=49_000), "US")
check(not ok_us and RL.eligible(bars([100.0] * 120, vol=51_000), "US")[0], "미국 $5M 하한")
ok64, why64 = RL.eligible(bars([10_000.0] * 64, vol=1e6), "KR")
check(not ok64 and RL.eligible(bars([10_000.0] * 65, vol=1e6), "KR")[0], f"일봉 65일 미만 제외 ({why64})")
d_skip = {t: bars(trend(0.002 + i * 0.0001), vol=1e6) for i, t in enumerate(RL.US_LONG)}
d_skip["XLK"] = bars(trend(0.01)[-64:], vol=1e6)                            # 최강 추세지만 64일
d_skip["XLF"] = bars(trend(0.009), vol=10)                                  # 거래대금 미달
rk = [t for t, _ in RL.long_ranking(d_skip, "US")]
check("XLK" not in rk and "XLF" not in rk and len(rk) == 9, f"순위에서 조용히 제외 ({len(rk)}개)")

# ── 3) 고변동 차단 ────────────────────────────────────────────────────────────────
hi = [100.0]
for i in range(150):
    hi.append(hi[-1] * (1.02 if i % 2 else 0.98))
lo = [100.0]
for i in range(150):
    hi_ = 1.005 if i % 2 else 0.995
    lo.append(lo[-1] * hi_)
rv_hi, rv_lo = RL.kr_rv20(bars(hi)), RL.kr_rv20(bars(lo))
check(rv_hi >= 28 and RL.high_vol("KR", rv20=rv_hi)[0] and not RL.high_vol("KR", rv20=rv_lo)[0] and rv_lo < 28,
      f"한국 RV20 {rv_hi} ≥ 28 차단 · {rv_lo} 통과")
check(RL.high_vol("KR", rv20=28.0)[0] and not RL.high_vol("KR", rv20=27.99)[0], "한국 경계값 28 차단")
check(RL.high_vol("US", vix=30.0)[0] and not RL.high_vol("US", vix=29.9)[0] and not RL.high_vol("US", vix=None)[0],
      "미국 VIX ≥ 30 차단 · 29.9 · 값 없음 통과")

# ── 4) 레짐 ─────────────────────────────────────────────────────────────────────────
check(RL.regime_state(bars(flat_then([110, 110])))[0] == "BULL", "BULL: 120일선 위 2일 연속")
check(RL.regime_state(bars(flat_then([100, 110])))[0] == "NEUTRAL", "120일선 위 1일만 → NEUTRAL")
check(RL.regime_state(bars(flat_then([94, 94, 94])))[0] == "BEAR", "BEAR: 120일선 · 20일선 아래 3일 연속")
check(RL.regime_state(bars(flat_then([100, 94, 94])))[0] == "NEUTRAL", "아래 2일만 → NEUTRAL")
check(RL.regime_state(bars([100.0] * 100))[0] is None, "일봉 부족 → 판정 보류(None)")

# ── 5) 과매도 가드 ─────────────────────────────────────────────────────────────────
g_today = RL.oversold_guard(bars(flat_then([90])))
g_stuck = RL.oversold_guard(bars(flat_then([88, 91, 91, 91])))
g_recov = RL.oversold_guard(bars(flat_then([90, 99, 96, 96])))
g_clean = RL.oversold_guard(bars(flat_then([96, 96, 96])))
check(g_today[0] and "≤" in g_today[1], f"오늘 이격 ≤ -8% → 보류 ({g_today[1]})")
check(g_stuck[0] and "회복 전" in g_stuck[1], f"-8% 뒤 -5% 위 회복 전 → 보류 ({g_stuck[1]})")
check(not g_recov[0] and not g_clean[0], "-5% 위 회복 뒤 · 과매도 없음 → 통과")

# ── 6) 스퀴즈 배수 · 판정 파싱 ──────────────────────────────────────────────────────
check(RL.SQUEEZE_MULT == {"LOW": 1.0, "MEDIUM": 0.5, "HIGH": 0.0} and RL.squeeze_mult("low") == 1.0
      and RL.squeeze_mult(None) == 0.5 and RL.squeeze_mult("??") == 0.5, "SQUEEZE_MULT · 모르는 값 → 0.5")
check(RL.parse_judge("not json")["squeeze_risk"] == "MEDIUM" and RL.parse_judge({"squeeze_risk": "EXTREME"})["squeeze_risk"] == "MEDIUM"
      and RL.parse_judge({"squeeze_risk": "HIGH", "summary": "x"})["squeeze_risk"] == "HIGH", "파싱 실패 · 이상값 → MEDIUM")

# ── 7) 손절 식 ──────────────────────────────────────────────────────────────────────
check(RL.inverse_stop_pct(1.5) == -4.0 and RL.inverse_stop_pct(3.0) == -6.0 and RL.inverse_stop_pct(5.0) == -8.0
      and RL.inverse_stop_pct(None) == -8.0, "인버스 손절 % = max(-8, min(-4, -2×ATR%))")
check(RL.inverse_stop_price(10_000, 3.0) == 9400.0 and RL.inverse_stop_price(41.37, 1.5) == round(41.37 * 0.96, 2),
      "손절가 = round(종가 × (1 + 손절%/100), 2)")
check(abs(RL.atr_pct(bars([100.0] * 40, spread=0.015)) - 3.0) < 1e-6, "ATR20% (고저폭 3%)")

# ── 8) _bar_exit · _advance_active ──────────────────────────────────────────────────
EX = p["exit"]
sg = SimpleNamespace(stop_price=95.0, fill_price=100.0, peak_price=103.0, target_price=None)
check(BE._bar_exit(sg, EX, 99, 100, 94, False) == ("STOP_LOSS", 95.0), "regime_ls 손절 (저가 94 ≤ 95)")
sg.peak_price = 105.0                                              # +5% ≥ +4% → 고점 -3% = 101.85
st_, px_ = BE._bar_exit(sg, EX, 103, 104, 101.5, False)
check(st_ == "TRAILING_STOP" and abs(px_ - 101.85) < 1e-9, f"+4% 뒤 고점 -3% 트레일링 ({st_} {px_})")
check(BE._bar_exit(sg, EX, 101.0, 102, 100.5, False)[0] == "TRAILING_STOP" and BE._bar_exit(sg, EX, 101.0, 102, 100.5, False)[1] == 101.0,
      "시가가 트레일링선 아래면 시가 청산")
check(BE._bar_exit(SimpleNamespace(stop_price=None, fill_price=100.0, peak_price=130.0, target_price=None), EX, 80, 81, 70, False)
      == (None, None), "롱 레그(stop None) → 장중 판정 없음")
sa = SimpleNamespace(stop_price=None, fill_price=100.0, peak_price=None, target_price=None, filled_date=AS_OF - timedelta(days=60),
                     holding_days=0, status="ACTIVE", evidence_json="{}")
stx = {"key": "regime_longshort", "params": p}
try:
    BE._advance_active(sa, bars([100.0] * 60), stx, 0.15)
    adv_ok = sa.status == "ACTIVE" and (sa.holding_days or 0) >= 40
except KeyError as e:
    adv_ok = False
    print("  KeyError", e)
check(adv_ok and BE.regime_ls_mode(EX) and BE.no_gap_guard(EX), "_advance_active: time_stop_days 없이 최대 보유 없음 (KeyError 없음)")
check(not BE.ma20_close_exit(EX) and not BE.is_kr_short_rs(SimpleNamespace(market="KR", ticker="091160.KS", evidence_json="{}"), EX),
      "20일선 청산 · 한국 단기 RS 경로 미적용")

# ── 9) 수수료 ───────────────────────────────────────────────────────────────────────
check(BE.fee_split("KR", "466920.KS", None, {"is_etf": True}) == (0.115, 0.115)
      and BE.fee_split("KR", "466920.KS", None, {}) == (0.115, 0.315), "is_etf → 한국 ETF 0.115/0.115 (없으면 개별주 0.315)")


# ── DB 통합 ─────────────────────────────────────────────────────────────────────────
S, Pos, AC = A.AiSignal, A.BotPosition, A.AiCache
ZK = "zz_regime_ls_test"
ST = {"key": ZK, "name": "섹터 롱숏 (AI)", "kind": "regime_ls", "use_ai": True, "params": json.loads(json.dumps(p))}


def cleanup():
    ids = [s.id for s in S.query.filter((S.strategy_key == ZK) | (S.reason == "ZZRLS")).all()]
    if ids:
        Pos.query.filter(Pos.signal_id.in_(ids)).delete(synchronize_session=False)
        S.query.filter(S.id.in_(ids)).delete(synchronize_session=False)
    for k in ("regime_ls_llm:%", "regime_shadow:%"):
        AC.query.filter(AC.cache_key.like(k), AC.cache_key.like(f"%{AS_OF}")).delete(synchronize_session=False)
    A.db.session.commit()
    try:
        for m in ("US", "KR"):
            A.ai_cache.invalidate(f"regime_ls_llm:{m}:{AS_OF}")
            A.ai_cache.invalidate(f"regime_shadow:{m}:{AS_OF}")
    except Exception:
        pass


def us_data(index_tail, vix_ok=True, rut_weak=False):
    d = {}
    for i, t in enumerate(RL.US_LONG):                      # XLK 가장 강함 → XLRE 가장 약함
        d[t] = bars(trend(0.004 - i * 0.0004), vol=1e6)
    for t in RL.US_SHORT:
        d[t] = bars([40.0] * N, vol=1e6, spread=0.015)       # ATR 3% → 손절 -6%
    d["^GSPC"] = bars(flat_then(index_tail), vol=0)
    d["^NDX"] = bars(flat_then([96, 95, 94, 93, 92]), vol=0)   # 20일 약 -8% (가장 약함)
    d["^RUT"] = bars(flat_then([99, 98]) if rut_weak else flat_then([101, 103]), vol=0)   # 기본은 MA20 위 → 제외
    return d


def held(ticker, leg, status="ACTIVE", hd=0, stop=None, market="US"):
    ev = {"leg_type": leg, "is_etf": True, "strategy_version_num": 229, "buy_fee_pct": 0.2, "sell_fee_pct": 0.2}
    s = S(strategy_key=ZK, ticker=ticker, name=RL.etf_name(ticker), market=market, side="BUY", signal_date=AS_OF - timedelta(days=30),
          price_at_signal=40.0, entry_price=40.0, target_price=None, stop_price=stop, rr=None, reason="ZZRLS",
          evidence_json=json.dumps(ev), status=status, fill_price=(40.0 if status == "ACTIVE" else None),
          filled_date=(AS_OF - timedelta(days=29) if status == "ACTIVE" else None), holding_days=hd, peak_price=40.0)
    A.db.session.add(s)
    A.db.session.commit()
    return s


def evs(objs):
    return [json.loads(o.evidence_json) for o in objs]


with A.app.app_context(), NoNetwork() as nn:
    A.db.create_all()
    BE.seed_strategies()
    cleanup()
    real = {k: BE.D.get(k) for k in ("ai_json", "last_model", "sync", "snapshot", "notify", "krx_prev", "split_guard", "drop_decision")}
    real_fn = (BE._budget_used, BE._budget_add, BE._ai_pace)
    calls = []
    judge_out = {"v": {"regime_confirm": True, "squeeze_risk": "LOW", "bull_case": "b", "bear_case": "s", "summary": "요약"}}

    def fake_ai(system, user, **kw):
        calls.append(kw)
        if isinstance(judge_out["v"], Exception):
            raise judge_out["v"]
        return judge_out["v"]

    BE.D.update(ai_json=fake_ai, last_model=lambda: "test-model")
    BE._budget_used, BE._budget_add, BE._ai_pace = (lambda d: 0), (lambda d, n=1: None), (lambda: None)
    try:
        # BULL: 상위 2개 × 25% · 손절 없음 · 인버스 보유 청산
        sh = held("SH", "SHORT_INVERSE", stop=37.0)
        objs, info = RL.run("US", us_data([110, 110]), AS_OF, ST, vix=20.0)
        A.db.session.commit(); A.db.session.refresh(sh)
        e = evs(objs)
        check(info["regime"] == "BULL" and [o.ticker for o in objs] == ["XLK", "XLF"]
              and all(x["weight"] == 0.25 and x["leg_type"] == "LONG_SECTOR" and x["is_etf"] is True for x in e)
              and all(o.stop_price is None and o.target_price is None for o in objs), f"BULL: RS 상위 2 × 25% · 손절 없음 {[o.ticker for o in objs]}")
        check(all(x["strategy_version"] == BE.STRATEGY_VERSION and x["strategy_version_num"] == BE.STRATEGY_VERSION_NUM for x in e),
              "evidence strategy_version · num (현재 버전)")
        check(sh.status == "REGIME_EXIT" and sh.exit_price == 40.0 and "BULL" in (sh.status_reason or ""), f"BULL 전환 → 인버스 종가 청산 ({sh.status})")
        check(calls == [], "BULL 은 LLM 호출 없음")
        cleanup()

        # NEUTRAL: 기존 보유 유지 + RS 1위 12.5% 1개
        xk = held("XLF", "LONG_SECTOR")
        objs, info = RL.run("US", us_data([100, 110]), AS_OF, ST, vix=20.0)
        A.db.session.commit(); A.db.session.refresh(xk)
        check(info["regime"] == "NEUTRAL" and xk.status == "ACTIVE" and [o.ticker for o in objs] == ["XLK"]
              and evs(objs)[0]["weight"] == 0.125, f"NEUTRAL: 보유 유지 · RS 1위 12.5% 1개 {[o.ticker for o in objs]}")
        objs, info = RL.run("US", us_data([100, 110]), AS_OF, ST, vix=31.0)
        check(objs == [] and info["high_vol"], "NEUTRAL + VIX 31 → 신규 없음")
        cleanup()

        # BEAR + LOW: 기초지수 약한 인버스 최대 2 · 20% · ATR 손절 · 롱 섹터 청산
        xk = held("XLK", "LONG_SECTOR")
        judge_out["v"] = {"regime_confirm": True, "squeeze_risk": "LOW", "bull_case": "b", "bear_case": "s", "summary": "요약"}
        objs, info = RL.run("US", us_data([94, 94, 94]), AS_OF, ST, vix=20.0)
        A.db.session.commit(); A.db.session.refresh(xk)
        e = evs(objs)
        check(info["regime"] == "BEAR" and [o.ticker for o in objs] == ["PSQ", "SH"]
              and all(x["weight"] == 0.20 and x["leg_type"] == "SHORT_INVERSE" and x["squeeze_risk"] == "LOW" for x in e),
              f"BEAR: 기초지수 MA20 아래 · 약한 순 최대 2 × 20% (RWM 제외) {[o.ticker for o in objs]}")
        check(all(o.stop_price == round(40.0 * 0.94, 2) for o in objs) and all(x["stop_pct"] == -6.0 for x in e),
              "인버스 손절: ATR 3% → -6% (37.6)")
        check(xk.status == "REGIME_EXIT", "BEAR 전환 → 롱 섹터 종가 청산")
        check(len(calls) == 1 and calls[0].get("temperature") == 0.0 and e[0]["model_used"] == "test-model",
              "LLM 1회 · temperature 0 · model_used")
        cleanup()

        # 같은 날 두 번 → 판정 재사용 (하루 1회)
        calls.clear()
        RL.run("US", us_data([94, 94, 94]), AS_OF, ST, vix=20.0)
        RL.run("US", us_data([94, 94, 94]), AS_OF, ST, vix=20.0)
        check(len(calls) == 1, f"시장별 하루 최대 1회 ({len(calls)}회)")
        cleanup()

        # MEDIUM: 0.10 · shadow_full_weight 0.20
        calls.clear()
        judge_out["v"] = {"regime_confirm": True, "squeeze_risk": "MEDIUM", "summary": "중간"}
        objs, _ = RL.run("US", us_data([94, 94, 94]), AS_OF, ST, vix=20.0)
        e = evs(objs)
        check(objs and all(x["weight"] == 0.10 and x["shadow_full_weight"] == 0.20 and x["squeeze_risk"] == "MEDIUM"
                           and x["model_used"] == "test-model" for x in e), "MEDIUM: 비중 10% · shadow_full_weight 0.20 · model_used")
        cleanup()

        # 실패 → MEDIUM(0.5)
        judge_out["v"] = RuntimeError("boom")
        objs, info = RL.run("US", us_data([94, 94, 94]), AS_OF, ST, vix=20.0)
        check(objs and all(x["weight"] == 0.10 for x in evs(objs)) and info["llm"]["squeeze_risk"] == "MEDIUM"
              and info["llm"]["size_multiplier"] == 0.5, "LLM 실패 → MEDIUM · 배수 0.5")
        cleanup()
        BE._budget_used = lambda d: 10 ** 9
        calls.clear()
        objs, info = RL.run("US", us_data([94, 94, 94]), AS_OF, ST, vix=20.0)
        check(calls == [] and info["llm"]["fallback"] == "budget" and all(x["weight"] == 0.10 for x in evs(objs)),
              "예산 소진 → 호출 없이 MEDIUM 0.5")
        BE._budget_used = lambda d: 0
        cleanup()

        # HIGH: 신규 없음 · 그림자 무만료
        judge_out["v"] = {"regime_confirm": True, "squeeze_risk": "HIGH", "bull_case": "b", "bear_case": "s", "summary": "위험"}
        objs, info = RL.run("US", us_data([94, 94, 94]), AS_OF, ST, vix=20.0)
        row = AC.query.filter_by(cache_key=f"regime_shadow:US:{AS_OF}").first()
        pay = json.loads(row.payload_json) if row else {}
        check(objs == [] and row is not None and row.expires_at is None and row.cache_type == "regime_shadow"
              and pay.get("squeeze_risk") == "HIGH" and [x["ticker"] for x in pay.get("shadow_skipped_etfs", [])] == ["PSQ", "SH"]
              and all(x["full_weight"] == 0.20 and x["close_price"] == 40.0 for x in pay["shadow_skipped_etfs"])
              and set(pay) >= {"date", "market", "model_used", "bull_case", "bear_case", "summary"},
              "HIGH: 신규 없음 · regime_shadow 무만료 기록 (ETF · 종가 · full_weight)")
        st_row = AC.query.filter_by(cache_key="regime_ls_status:US").first()
        check(st_row is not None and st_row.expires_at is None and json.loads(st_row.payload_json)["regime"] == "BEAR",
              "일일 상태 regime_ls_status:US 저장")
        ov = RL.overview_status(A.ai_cache)
        check(ov["US"]["regime"] == "BEAR" and ov["US"]["squeeze_risk"] == "HIGH" and ov["US"]["size_multiplier"] == 0.0
              and ov["US"]["us_vix"] == 20.0 and "kr_rv20" in ov["KR"] and ov["US"]["model_used"] == "test-model"
              and ov["US"]["summary"] == "위험", "overview_status: 레짐 · VIX · squeeze_risk · 배수 · 요약 · model_used")
        cleanup()

        # BEAR + VIX 30 → LLM 없이 신규 없음 / 과매도 가드
        calls.clear()
        objs, info = RL.run("US", us_data([94, 94, 94]), AS_OF, ST, vix=30.0)
        check(objs == [] and calls == [] and info["high_vol"], "BEAR + VIX 30 → 신규 · LLM 없음")
        objs, info = RL.run("US", us_data([90, 90, 90]), AS_OF, ST, vix=20.0)
        check(objs == [] and calls == [] and info["oversold_guard"]["blocked"], "BEAR + 과매도 가드 → 보류")

        # 인버스 15거래일 기간 청산 · 롱 RS 5위 밖 청산
        sh = held("SH", "SHORT_INVERSE", hd=15, stop=37.0)
        xl = held("XLRE", "LONG_SECTOR")
        RL.run("US", us_data([100, 110]), AS_OF, ST, vix=31.0)
        A.db.session.commit(); A.db.session.refresh(sh); A.db.session.refresh(xl)
        check(sh.status == "TIME_STOP" and xl.status == "RS_EXIT", f"인버스 15거래일 TIME_STOP · 롱 RS 5위 밖 RS_EXIT ({sh.status} {xl.status})")
        cleanup()

        # 핫픽스: 거래대금 하한은 신규 진입 후보에만 — 보유 롱 섹터 청산은 일봉 있는 전체 풀 RS 순위로 판정
        d_tv = us_data([110, 110])
        UL = list(RL.US_LONG)                              # us_data: 앞쪽일수록 강함
        top1, top2 = UL[0], UL[1]                          # RS 1 · 2위
        d_tv[top1] = bars(trend(0.004), vol=10)            # 보유 · 20일 평균 거래대금 $5M 미만
        d_tv[top2] = bars(trend(0.004 - 0.0004), vol=10)   # 미보유 · 같은 조건
        gone = UL[6]
        d_tv.pop(gone)                                     # 일봉 자체가 없는 보유(대기) 종목
        check(not RL.eligible(d_tv[top1], "US")[0] and RL.long_ranking(d_tv, "US", min_turnover=False)[0][0] == top1,
              "거래대금 미달 ETF: 신규 자격 없음 · 청산용 전체 순위는 1위")
        hold_lo = held(top1, "LONG_SECTOR")                # 시장 슬롯 2 중 1 → 신규 1자리
        objs, info = RL.run("US", d_tv, AS_OF, ST, vix=20.0)
        A.db.session.commit(); A.db.session.refresh(hold_lo)
        picked = [o.ticker for o in objs]
        check(info["regime"] == "BULL" and hold_lo.status == "ACTIVE" and all(x["ticker"] != top1 for x in info["exits"]),
              f"보유 롱 섹터: 거래대금 하한 미달이어도 전체 RS 5위 안이면 유지 ({hold_lo.status} {info['exits']})")
        check(top2 not in picked and top1 not in picked and top2 not in [x["ticker"] for x in info["long_rank"]],
              f"미보유 거래대금 미달 ETF 는 신규 후보 제외 ({picked})")
        check(picked == [UL[2]], f"신규는 거래대금 통과 상위 종목 ({picked})")
        cleanup()
        hold_gone = held(gone, "LONG_SECTOR", status="PENDING")
        objs, info = RL.run("US", d_tv, AS_OF, ST, vix=20.0)
        A.db.session.commit(); A.db.session.refresh(hold_gone)
        check(hold_gone.status == "PENDING" and all(x["ticker"] != gone for x in info["exits"]),
              f"일봉 없는 날은 청산(취소) 없이 유지 ({hold_gone.status})")
        cleanup()

        # 한국: RV20 ≥ 28 차단 · ETF 수수료 0.115/0.115
        kd = {t: bars(trend(0.004 - i * 0.0003, base=10_000.0), vol=1e6) for i, t in enumerate(RL.KR_LONG)}
        kd["^KS11"] = bars(hi[-N:] if len(hi) >= N else ([100.0] * (N - len(hi)) + hi), vol=0)
        objs, info = RL.run("KR", kd, AS_OF, ST)
        check(info["kr_rv20"] >= 28 and info["high_vol"] and (info["regime"] == "BULL" or objs == []),
              f"한국 RV20 {info['kr_rv20']} ≥ 28 → 고변동 (BEAR · NEUTRAL 신규 차단)")
        kd["^KS11"] = bars(flat_then([2600, 2600], base=2500.0), vol=0)
        objs, info = RL.run("KR", kd, AS_OF, ST)
        e = evs(objs)
        check(info["regime"] == "BULL" and objs and all(x["buy_fee_pct"] == 0.115 and x["sell_fee_pct"] == 0.115 for x in e)
              and BE.signal_fees(json.loads(objs[0].evidence_json), 0.15) == (0.115, 0.115),
              f"한국 섹터 ETF 수수료 0.115/0.115 {[o.ticker for o in objs]}")
        cleanup()

        # 갭 가드 미적용: track_signals · intraday_check
        dd = us_data([110, 110])
        dd["XLK"] = bars([40.0] * 59 + [46.0], end=AS_OF + timedelta(days=1), vol=1e6)    # 다음 봉 시가 +15% 갭
        pg = S(strategy_key=ZK, ticker="XLK", name="XLK", market="US", side="BUY", signal_date=AS_OF, price_at_signal=40.0,
               entry_price=40.0, target_price=None, stop_price=None, reason="ZZRLS", status="PENDING",
               evidence_json=json.dumps({"leg_type": "LONG_SECTOR", "is_etf": True}))
        A.db.session.add(pg); A.db.session.commit()
        BE.track_signals("US", {"XLK": dd["XLK"]}, [ST])
        A.db.session.refresh(pg)
        check(pg.status == "ACTIVE" and pg.fill_price == 46.0, f"track_signals: +15% 갭이어도 체결 (갭 가드 없음, {pg.status})")
        cleanup()

        BE.D.update(sync=lambda px: {}, snapshot=lambda px: None, notify=lambda a, b: 0, krx_prev=lambda t: None,
                    split_guard=None, drop_decision=None)
        today = BE.market_today("US")
        pg = S(strategy_key="regime_longshort", ticker="ZZRLSA", name="ZZRLS", market="US", side="BUY",
               signal_date=today - timedelta(days=1), price_at_signal=40.0, entry_price=40.0, target_price=None,
               stop_price=None, reason="ZZRLS", status="PENDING", evidence_json=json.dumps({"leg_type": "LONG_SECTOR", "is_etf": True}))
        ac = S(strategy_key="regime_longshort", ticker="ZZRLSB", name="ZZRLS", market="US", side="BUY",
               signal_date=today - timedelta(days=3), price_at_signal=40.0, entry_price=40.0, target_price=None,
               stop_price=37.6, reason="ZZRLS", status="ACTIVE", fill_price=40.0, filled_date=today - timedelta(days=2),
               peak_price=40.5, holding_days=1, evidence_json=json.dumps({"leg_type": "SHORT_INVERSE", "is_etf": True}))
        A.db.session.add_all([pg, ac]); A.db.session.commit()
        BE.intraday_check("US", quotes={"ZZRLSA": (46.0, 46.5, 45.8, 46.2, today), "ZZRLSB": (39.0, 39.2, 37.0, 37.5, today)})
        A.db.session.refresh(pg); A.db.session.refresh(ac)
        check(pg.status == "ACTIVE" and pg.fill_price == 46.0, f"intraday_check: +15% 갭이어도 체결 ({pg.status})")
        check(ac.status == "STOP_LOSS" and ac.exit_price == 37.6, f"intraday_check 5분 손절: 인버스 저가 37 ≤ 37.6 ({ac.status} {ac.exit_price})")

        # overview 응답 regime_ls_status
        real_rate = A._get_usd_krw_rate
        A._get_usd_krw_rate = lambda *a, **k: 1400.0
        try:
            A._BOT_ACCT_CACHE.clear()
        except Exception:
            pass
        with A.app.test_client() as cl:
            j = cl.get("/api/ai-bots/overview").get_json() or {}
        A._get_usd_krw_rate = real_rate
        bm = {b["key"]: b for b in j.get("bots", [])}
        check(set((j.get("regime_ls_status") or {}).keys()) == {"KR", "US"} and "regime_longshort" in bm and "balanced_swing" not in bm
              and {"squeeze_risk", "size_multiplier", "bull_case", "bear_case", "summary", "model_used", "kr_rv20", "us_vix"}
              <= set(j["regime_ls_status"]["US"]), "overview: regime_ls_status{KR, US} · 섹터 롱숏 노출 · 코어-위성 숨김")
    finally:
        BE.D.update(real)
        BE._budget_used, BE._budget_add, BE._ai_pace = real_fn
        cleanup()
        AC.query.filter(AC.cache_key.in_(["regime_ls_status:US", "regime_ls_status:KR"])).delete(synchronize_session=False)
        A.db.session.commit()
        for m in ("US", "KR"):
            try:
                A.ai_cache.invalidate("regime_ls_status:" + m)
            except Exception:
                pass
    check(nn.calls == [], f"네트워크 호출 0 ({nn.calls[:3]})")


def test_all_checks_passed():
    assert failed == 0, f"{failed} checks failed"


if __name__ == "__main__":
    print(f"\n{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
