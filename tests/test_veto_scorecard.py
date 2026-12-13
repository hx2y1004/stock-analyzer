"""PR 1 — AI 봇 측정 인프라 · 공통 리스크 고도화 · AI Veto 짝 비교 단위 테스트 (네트워크 없음).

  1) 전략 버전 태그: 상수 · stamp_evidence · 정수 비교(229 vs 230 · 문자열 · 없음)
  2) 수수료: 한국 개별주 0.115/0.315 · 한국 ETF 0.115/0.115 · 미국 0.20/0.20 · 예전 신호 소급 없음 · _close 손익
  3) bot_trader._sync: 매도 원가 = buy_fee_rate · 매도 = sell_fee_rate · 킬 스위치 WARN 0.5x / NORMAL 1.0x
  4) buy_weight: 변동성 비중 5~12% 클램프 · 촉매 순서 · 최종 상한 12% · vol 없으면 예전 비중 · weight 신호 조기 반환
  5) max_market_weight: 키가 있는 전략만 시장별 50% · 없으면 미적용(phase1 90% 그대로)
  6) check_killswitch 4경로 3-tuple · 무상태 단계
  7) 미국 B4 정렬: 공격형 · 기준선이 같은 순서 (AI 신뢰도 무관)
  8) Veto 스코어카드: catalyst_grade 필터 · 장중 돌파 제외 · 청산만 지표 · ACTIVE 항목 별도
로컬 DB 에 'ZZVS' 시험 행을 넣고 끝나면 지운다.
실행:  python tests/test_veto_scorecard.py      (저장소 루트에서 · pytest 도 가능)
"""
import json
import os
import sys
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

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
import models as MD
import bots.bot_engine as BE
import bots.bot_trader as BT
import bots.bot_risk as BR
import bots.bot_report as REP

# ── 1) 버전 태그 ────────────────────────────────────────────────────────────────
check(BE.STRATEGY_VERSION == "v2.3" and BE.STRATEGY_VERSION_NUM == 230 and BE.FREEZE_START_DATE == "2026-12-12"
      and BE.FEE_SPLIT_MIN_VERSION == 229 and BE.STRATEGY_VERSION_NUM >= BE.FEE_SPLIT_MIN_VERSION,
      "상수: v2.3 · 230 · FREEZE_START_DATE 2026-12-12 (수수료 분리 기준 229 유지)")
_fd = date.fromisoformat(BE.FREEZE_START_DATE)
check(_fd.isoformat() == "2026-12-12", "FREEZE_START_DATE 는 ISO 날짜 문자열")
check(BE.version_num({"strategy_version_num": 230}) >= 229 and BE.version_num({"strategy_version_num": "229"}) >= 229
      and BE.version_num({"strategy_version_num": 228}) < 229 and BE.version_num({}) == 0
      and BE.version_num({"strategy_version_num": "v2"}) == 0 and BE.version_num(None) == 0,
      "정수 비교: 230 · '229' ≥ 229, 228 · 없음 · 이상값 < 229")
check(BE.version_num({"strategy_version_num": 1000}) >= 229, "정수 비교라 1000 도 ≥ 229 (문자열이면 실패)")

idx = pd.date_range("2026-10-01", periods=40, freq="B")
rng = np.random.default_rng(1)
close = 100 * np.cumprod(1 + rng.normal(0, 0.02, 40))
DF = pd.DataFrame({"Close": close}, index=idx)
exp_vol = round(float(pd.Series(close).pct_change().dropna().iloc[-20:].std()), 6)
ev = BE.stamp_evidence({"strategy": "x"}, "KR", "005930.KS", "삼성전자", DF, model_used="gemini-test")
check(ev["strategy_version"] == "v2.3" and ev["strategy_version_num"] == 230 and ev["model_used"] == "gemini-test"
      and ev["buy_fee_pct"] == 0.115 and ev["sell_fee_pct"] == 0.315 and abs(ev["vol_20d"] - exp_vol) < 1e-9,
      f"stamp_evidence: 버전 · 모델 · 수수료 · vol_20d {ev.get('vol_20d')}")
ev2 = BE.stamp_evidence({}, "US", "AAPL", "Apple", DF.iloc[:10])
check("model_used" not in ev2 and "vol_20d" not in ev2 and ev2["buy_fee_pct"] == 0.20 and ev2["sell_fee_pct"] == 0.20,
      "AI 미사용 → model_used 없음 · 일봉 21개 미만 → vol_20d 없음 · 미국 0.20/0.20")

# ── 2) 수수료 ──────────────────────────────────────────────────────────────────
check(BE.fee_split("KR", "005930.KS", "삼성전자") == (0.115, 0.315), "한국 개별주 0.115 / 0.315")
check(BE.fee_split("KR", "069500.KS", "KODEX 200") == (0.115, 0.115)
      and BE.fee_split("KR", "123456.KS", "TIGER 미국S&P500") == (0.115, 0.115)
      and BE.fee_split("KR", "999999.KS", None, {"role": "core"}) == (0.115, 0.115),
      "한국 ETF (코드 · 브랜드 접두 · 코어 역할) 0.115 / 0.115")
check(BE.fee_split("KR", "001234.KS", "SOLUS첨단소재") == (0.115, 0.315), "브랜드 접두와 비슷한 일반 종목명은 개별주")
check(BE.fee_split("US", "AAPL") == (0.20, 0.20) and BE.fee_split("US", "QQQ", "Invesco QQQ") == (0.20, 0.20),
      "미국 주식 · ETF 0.20 / 0.20")
NEW = {"strategy_version_num": 229, "buy_fee_pct": 0.115, "sell_fee_pct": 0.315}
OLD = {"fee_pct": 0.15}
check(BE.signal_fees(NEW, 0.15) == (0.115, 0.315) and BE.signal_fees(OLD, 0.15) == (0.15, 0.15)
      and BE.signal_fees({"strategy_version_num": 228, "buy_fee_pct": 0.1, "sell_fee_pct": 0.3}, 0.15) == (0.15, 0.15),
      "버전 229↑ 만 매수 · 매도 분리, 예전 신호는 전략 fee_pct (소급 없음)")
s_new = SimpleNamespace(fill_price=100.0, evidence_json=json.dumps(NEW), status=None, exit_price=None, exit_date=None, pnl_pct=None)
s_old = SimpleNamespace(fill_price=100.0, evidence_json=json.dumps(OLD), status=None, exit_price=None, exit_date=None, pnl_pct=None)
BE._close(s_new, "STOP_LOSS", 110.0, date(2026, 12, 1), 0.15)
BE._close(s_old, "STOP_LOSS", 110.0, date(2026, 12, 1), 0.15)
exp_new = round(((110 * (1 - 0.00315)) / (100 * (1 + 0.00115)) - 1) * 100, 2)
exp_old = round(((110 * (1 - 0.0015)) / (100 * (1 + 0.0015)) - 1) * 100, 2)
check(s_new.pnl_pct == exp_new and s_old.pnl_pct == exp_old, f"_close pnl: 새 신호 {s_new.pnl_pct} · 예전 신호 {s_old.pnl_pct} 그대로")
P15 = {"fee_pct": 0.15}
sig_new = SimpleNamespace(strategy_key="aggressive_momentum", evidence_json=json.dumps(NEW))
sig_old = SimpleNamespace(strategy_key="aggressive_momentum", evidence_json=json.dumps({}))
check(abs(BT.buy_fee_rate(sig_new, P15) - 0.00115) < 1e-12 and abs(BT.sell_fee_rate(sig_new, P15) - 0.00315) < 1e-12
      and BT.buy_fee_rate(sig_old, P15) == 0.0015 and BT.sell_fee_rate(sig_old, P15) == 0.0015,
      "bot_trader buy/sell_fee_rate: 새 신호 분리 · 예전 신호 전략 값")
pos = SimpleNamespace(entry_price=10_000.0, quantity=10, entry_fx=1.0)
check(abs(BT.position_cost_krw(pos, sig_new, P15) - 100_000 * 1.00115) < 1e-6, "position_cost_krw 는 매수 수수료")


# ── 3) _sync: 매도 원가 · WARN 0.5x ──────────────────────────────────────────────
class Fake:
    """_sync 가 쓰는 D 의존성을 메모리로 흉내 (DB 없음)."""

    def __init__(self, todo=(), open_pos=(), sigs=None, params=None):
        self.bought, self.sold, self.added = [], [], []
        self.Sig = MagicMock()
        self.Sig.query.filter.return_value.order_by.return_value.all.return_value = list(todo)
        self.Sig.query.get.side_effect = lambda i: (sigs or {}).get(i)
        self.P = MagicMock(side_effect=lambda **kw: self.added.append(kw) or SimpleNamespace(**kw))
        self.P.query.with_entities.return_value.all.return_value = []
        self.P.query.filter_by.return_value.all.return_value = list(open_pos)
        st = SimpleNamespace(key="aggressive_momentum", name="공격형", params_json=json.dumps(params or BE.B4_PARAMS))
        self.Strat = MagicMock()
        self.Strat.query.all.return_value = [st]
        self.D = {"AiSignal": self.Sig, "BotPosition": self.P, "db": MagicMock(), "BotStrategy": self.Strat,
                  "fx": lambda: 1400.0,
                  "paper_buy": lambda u, t, n, q, px, fee_rate=0, note=None, fx=None, commit=False:
                      (self.bought.append((t, q, fee_rate)) or SimpleNamespace(currency="KRW"), None),
                  "paper_sell": lambda u, t, q, px, fee_rate=0, note=None, fx=None, commit=False:
                      (self.sold.append((t, q, fee_rate)) or object(), None)}


def run_sync(fake, kill=(False, None, 0.0)):
    saved_D = dict(BT.D)
    saved = {k: getattr(BT, k) for k in ("bot_users", "check_killswitch", "holding_values", "equity", "regime_for", "open_count")}
    BT.D.clear()
    BT.D.update(fake.D)
    BT.bot_users = lambda: {"aggressive_momentum": SimpleNamespace(id=1)}
    BT.check_killswitch = lambda *a, **k: kill
    BT.holding_values = lambda *a, **k: []
    BT.equity = lambda *a, **k: (100_000_000.0, 100_000_000.0, 0.0)
    BT.regime_for = lambda mk: ("normal", "", False)
    BT.open_count = lambda u, s: 0
    try:
        return BT._sync({})
    finally:
        BT.D.clear()
        BT.D.update(saved_D)
        for k, v in saved.items():
            setattr(BT, k, v)


def buy_sig(ev):
    return SimpleNamespace(id=11, strategy_key="aggressive_momentum", ticker="005930.KS", name="삼성전자", market="KR",
                           fill_price=10_000.0, reason="t", evidence_json=json.dumps(ev), filled_date=date(2026, 12, 1))


f_norm = Fake(todo=[buy_sig({})])
run_sync(f_norm, (False, None, -5.0))
f_warn = Fake(todo=[buy_sig({})])
run_sync(f_warn, (False, None, -12.0))
f_stop = Fake(todo=[buy_sig({})])
run_sync(f_stop, (True, "[리스크] MDD 킬 스위치 정지 중 (-16.0%)", -16.0))
check(f_norm.bought and f_norm.bought[0][1] == 1000, f"NORMAL(-5%) 1.0x: 총자산 1억 × 10% ÷ 1만 = 1000주 {f_norm.bought}")
check(f_warn.bought and f_warn.bought[0][1] == 500, f"WARN(-12%) 0.5x: 500주 {f_warn.bought}")
check(not f_stop.bought and f_stop.added and f_stop.added[0]["status"] == "SKIPPED"
      and "킬 스위치" in f_stop.added[0]["skip_reason"], "STOPPED: 매수 없음 · SKIPPED 사유")
f_fee = Fake(todo=[buy_sig(dict(NEW))])
run_sync(f_fee)
check(f_fee.bought and abs(f_fee.bought[0][2] - 0.00115) < 1e-12, "_sync 매수는 매수 수수료 0.115%")


def sell_case(ev):
    sig = SimpleNamespace(id=21, status="STOP_LOSS", exit_price=11_000.0, evidence_json=json.dumps(ev))
    p = SimpleNamespace(id=1, signal_id=21, strategy_key="aggressive_momentum", ticker="005930.KS", quantity=100,
                        entry_price=10_000.0, entry_fx=1.0, currency="KRW", status="OPEN")
    f = Fake(open_pos=[p], sigs={21: sig})
    run_sync(f)
    return f, p


f_s, p_s = sell_case(dict(NEW))
cost = 10_000 * 100 * (1 + 0.00115)
proc = 11_000 * 100 * (1 - 0.00315)
check(f_s.sold and abs(f_s.sold[0][2] - 0.00315) < 1e-12, "_sync 매도는 매도 수수료 0.315%")
check(p_s.status == "CLOSED" and p_s.realized_pnl_krw == round(proc - cost)
      and p_s.pnl_pct == round((proc / cost - 1) * 100, 2),
      f"_sync 매도 원가는 buy_fee_rate (실현 {p_s.realized_pnl_krw:,} = {round(proc - cost):,})")
f_o, p_o = sell_case({})
cost_o, proc_o = 10_000 * 100 * 1.0015, 11_000 * 100 * 0.9985
check(abs(f_o.sold[0][2] - 0.0015) < 1e-12 and p_o.realized_pnl_krw == round(proc_o - cost_o),
      "예전 신호 매도: 전략 fee_pct 0.15% 그대로 (소급 없음)")

# ── 4) buy_weight ─────────────────────────────────────────────────────────────
RISK = {"max_weight": 0.10}


def wsig(key, ev):
    return SimpleNamespace(strategy_key=key, evidence_json=json.dumps(ev))


w_lo = BT.buy_weight(wsig("baseline_quant", {"vol_20d": 0.001}), RISK)
w_mid = BT.buy_weight(wsig("baseline_quant", {"vol_20d": 0.03}), RISK)
w_hi = BT.buy_weight(wsig("baseline_quant", {"vol_20d": 0.10}), RISK)
check(abs(w_lo - 0.12) < 1e-9 and abs(w_mid - 0.0025 / 0.03) < 1e-9 and abs(w_hi - 0.05) < 1e-9,
      f"변동성 비중: 낮음 12% 상한 · 3% → {w_mid * 100:.2f}% · 높음 5% 하한")
check(abs(BT.buy_weight(wsig("baseline_quant", {}), RISK) - 0.10) < 1e-9, "vol_20d 없으면 예전 max_weight 10%")
ws = {g: BT.buy_weight(wsig("aggressive_momentum", {"vol_20d": 0.04, "size_mult": m}), RISK)
      for g, m in (("none", 0.75), ("normal", 1.0), ("strong", 1.25))}
check(ws["none"] < ws["normal"] < ws["strong"] <= 0.12 and abs(ws["normal"] - 0.0625) < 1e-9,
      f"촉매 순서 none < normal < strong · 최종 ≤ 12% {ws}")
check(abs(BT.buy_weight(wsig("aggressive_momentum", {"vol_20d": 0.02, "size_mult": 1.25}), RISK) - 0.12) < 1e-9,
      "배수 적용 뒤 최종 상한 12%")
check(BT.buy_weight(wsig("balanced_swing", {"weight": 0.25, "vol_20d": 0.05}), RISK) == 0.25,
      "evidence weight 신호(코어 · 회전형)는 조기 반환 (vol 무시)")

# ── 5) max_market_weight ──────────────────────────────────────────────────────
H = [("005930.KS", 30.0), ("000660.KS", 15.0), ("AAPL", 10.0)]
kw = dict(open_count=0, total=100.0, cash=45.0, new_amount=10.0, holdings=H, fee=0.0)
ok1, why1, info1 = BR.portfolio_check("aggressive_momentum", {"risk": {"max_sector_weight": 1.0, "max_market_weight": 0.5}},
                                      ticker="035420.KS", **kw)
ok2, _, _ = BR.portfolio_check("aggressive_momentum", {"risk": {"max_sector_weight": 1.0, "max_market_weight": 0.5}},
                               ticker="MSFT", **kw)
ok3, _, _ = BR.portfolio_check("trend_long", {"risk": {"max_sector_weight": 1.0}}, ticker="035420.KS", **kw)
check(not ok1 and "한국 시장 비중 55%" in (why1 or "") and info1.get("market") == "KR", f"한국 45% + 10% > 50% → 보류 ({why1})")
check(ok2 and ok3, "미국 20% 는 통과 · 키 없는 전략은 시장 비중 미적용")
check(BE.B4_PARAMS["risk"].get("max_market_weight") == 0.50
      and all("max_market_weight" not in (s["params"].get("risk") or {}) for s in BE.DEFAULT_STRATEGIES if s["kind"] != "b4"),
      "max_market_weight 0.50 은 B4(공격형 · 기준선)에만")

# ── 6) 킬 스위치 3-tuple ───────────────────────────────────────────────────────
saved = {k: getattr(BT, k) for k in ("killswitch_state", "equity", "peak_equity")}
saved_D = dict(BT.D)
cache = MagicMock()
try:
    BT.D["ai_cache"] = cache
    BT.D.pop("alert_owner", None)
    u = SimpleNamespace(id=1)
    r1 = BT.check_killswitch("no_such_bot", u, {})
    BT.killswitch_state = lambda k: {"dd_pct": -16.2}
    r2 = BT.check_killswitch("aggressive_momentum", u, {})
    BT.killswitch_state = lambda k: None
    BT.peak_equity = lambda user: 100_000_000.0
    BT.equity = lambda *a, **k: (95_000_000.0, 0.0, 0.0)
    r3 = BT.check_killswitch("aggressive_momentum", u, {})
    BT.equity = lambda *a, **k: (80_000_000.0, 0.0, 0.0)
    r4 = BT.check_killswitch("aggressive_momentum", u, {})
    check(r1 == (False, None, 0.0), f"대상 아님 → (False, None, 0.0) {r1}")
    check(r2[0] is True and "정지 중" in r2[1] and r2[2] == -16.2, f"잠금 중 → (True, 사유, -16.2) {r2}")
    check(r3 == (False, None, -5.0), f"미발동 → (False, None, -5.0) {r3}")
    check(r4[0] is True and r4[2] == -20.0 and cache.put.called, f"발동 → (True, 사유, -20.0) + 잠금 저장 {r4}")
    check(all(len(r) == 3 for r in (r1, r2, r3, r4)), "4경로 모두 3-tuple")
    BT.equity = lambda *a, **k: (88_000_000.0, 0.0, 0.0)
    st_w = BT.killswitch_stage("aggressive_momentum", u)
    st_n = BT.killswitch_stage("aggressive_momentum", u, total=95_000_000)
    BT.killswitch_state = lambda k: {"dd_pct": -15.5}
    st_s = BT.killswitch_stage("aggressive_momentum", u)
    check(st_w == {"stage": "WARN", "drawdown_pct": -12.0} and st_n["stage"] == "NORMAL" and st_s == {"stage": "STOPPED", "drawdown_pct": -15.5}
          and BT.killswitch_stage("no_such_bot") is None, f"무상태 단계: WARN · NORMAL · STOPPED {st_w} {st_n} {st_s}")
    check(BR.kill_stage(-10.0) == "WARN" and BR.kill_stage(-9.99) == "NORMAL" and BR.kill_stage(-20, True) == "STOPPED",
          "kill_stage 경계 -10% 포함")
finally:
    for k, v in saved.items():
        setattr(BT, k, v)
    BT.D.clear()
    BT.D.update(saved_D)

# ── 7) 미국 B4 정렬 ────────────────────────────────────────────────────────────
props = [{"t": "AAA", "qs": 70, "conf": 95, "x": {"rs_rank": 5}}, {"t": "BBB", "qs": 90, "conf": 60, "x": {"rs_rank": 2}},
         {"t": "CCC", "qs": 80, "conf": 80, "x": {"rs_rank": 2}}, {"t": "DDD", "qs": 99, "conf": 99, "x": {}}]
base = [dict(z, conf=z["qs"]) for z in props]                 # 기준선은 conf = qs
o_ai = [z["t"] for z in sorted(props, key=BE.b4_us_order)]
o_bq = [z["t"] for z in sorted(base, key=BE.b4_us_order)]
check(o_ai == o_bq == ["BBB", "CCC", "AAA", "DDD"], f"미국 B4 정렬: RS 순위 → 정량 점수, AI 신뢰도 무관 {o_ai}")

# ── 8) Veto 스코어카드 ─────────────────────────────────────────────────────────
D1, D2 = date(2026, 11, 2), date(2026, 11, 3)
TODAY = date(2026, 12, 11)                                   # 조회 범위 기준일 고정 (180일 창 — 실행 날짜와 무관하게)
D_OLD, D_EDGE = TODAY - timedelta(days=181), TODAY - timedelta(days=180)
GOOD = {"veto": True, "veto_code": "dilution", "catalyst_grade": "none", "bear_case": "유상증자 공시"}
with A.app.app_context():
    db, AS, SG = MD.db, MD.AiStockAssessment, MD.AiSignal

    def cleanup():
        SG.query.filter(SG.ticker.like("ZZVS%")).delete(synchronize_session=False)
        AS.query.filter(AS.ticker.like("ZZVS%")).delete(synchronize_session=False)
        db.session.commit()

    def asm(t, d, out, verdict="reject", model="gemini-x"):
        db.session.add(AS(ticker=t, as_of=d, confidence=25, verdict=verdict, fatal_risk=True, summary="요약",
                          payload_json=json.dumps({"out": out} if out is not None else {"legacy": 1}), model_used=model))

    def sig(t, d, pnl, status="STOP_LOSS", key="baseline_quant", ev=None):
        db.session.add(SG(strategy_key=key, ticker=t, name=t + " 이름", market="US", side="BUY", signal_date=d,
                          price_at_signal=10.0, entry_price=10.0, fill_price=10.0, status=status, pnl_pct=pnl,
                          evidence_json=json.dumps(ev or {"path": "b4_breakout"})))

    saved_scope = REP.D.get("scope")
    cleanup()
    try:
        asm("ZZVS1", D1, GOOD); sig("ZZVS1", D1, -5.0); sig("ZZVS1", D1, -9.0, key="aggressive_momentum")
        asm("ZZVS2", D1, dict(GOOD, veto_code="fatal_event")); sig("ZZVS2", D1, 3.0, status="RS_EXIT")
        asm("ZZVS3", D1, None); sig("ZZVS3", D1, -4.0)                                   # 개편 전 형식 거부 → 제외
        asm("ZZVS4", D1, GOOD); sig("ZZVS4", D1, -6.0, ev={"entry_source": "intraday_breakout"})   # 장중 돌파 → 제외
        asm("ZZVS5", D2, GOOD); sig("ZZVS5", D2, None, status="ACTIVE")                  # 진행 중 → items 만
        asm("ZZVS6", D1, GOOD, verdict="pass"); sig("ZZVS6", D1, -7.0)                   # 거부 아님 → 제외
        asm("ZZVS7", D1, GOOD); sig("ZZVS7", D2, -8.0)                                   # 날짜 다름 → 제외
        asm("ZZVS8", D1, GOOD); sig("ZZVS8", D1, None, status="CANCELLED")               # 매매 없음 → 제외
        asm("ZZVS9", D_OLD, GOOD); sig("ZZVS9", D_OLD, -12.0)                            # 181일 전 → 조회 범위 밖 제외
        db.session.commit()
        REP.D["scope"] = lambda m, q: q.filter(m.ticker.like("ZZVS%"))
        sc = REP.build_veto_scorecard(today=TODAY)
        check(sc["paired_count"] == 2 and sc["active_count"] == 1, f"짝: 청산 2 · 진행 1 ({sc['paired_count']}, {sc['active_count']})")
        check(sc["avoided_loss_count"] == 1 and sc["hit_rate_pct"] == 50.0, f"손실 회피 1 · 적중률 50% ({sc['hit_rate_pct']})")
        check(sc["net_saved_pct"] == 2.0 and sc["avg_vetoed_base_pnl_pct"] == -1.0,
              f"순 절감 = Σ(-pnl) = 5 - 3 = 2.0 · 평균 -1.0 ({sc['net_saved_pct']}, {sc['avg_vetoed_base_pnl_pct']})")
        tk = [i["ticker"] for i in sc["items"]]
        check(tk == ["ZZVS5", "ZZVS2", "ZZVS1"] or tk == ["ZZVS5", "ZZVS1", "ZZVS2"], f"items 최신순 · 제외 종목 없음 {tk}")
        it5 = sc["items"][0]
        check(it5["status"] == "ACTIVE" and it5["baseline_pnl_pct"] is None and it5["saved_pct"] is None,
              "진행 중 항목: ACTIVE · 손익 None · 절감 None")
        it1 = next(i for i in sc["items"] if i["ticker"] == "ZZVS1")
        check(it1["baseline_pnl_pct"] == -5.0 and it1["saved_pct"] == 5.0 and it1["status"] == "STOP_LOSS"
              and it1["model_used"] == "gemini-x" and "희석" in it1["veto_reason"] and "유상증자 공시" in it1["veto_reason"]
              and it1["date"] == "2026-11-02" and it1["market"] == "US" and it1["name"] == "ZZVS1 이름",
              f"항목 필드 {it1}")
        REP.D["scope"] = lambda m, q: q.filter(m.ticker.like("ZZVSNONE%"))
        e = REP.build_veto_scorecard(today=TODAY)
        # 180일 경계: 오래된 기각(181일 전)은 빠지고, 정확히 180일 전은 포함
        check(REP.VETO_LOOKBACK_DAYS == 180, "Veto 조회 범위 180일")
        REP.D["scope"] = lambda m, q: q.filter(m.ticker.like("ZZVS9%"))
        o9 = REP.build_veto_scorecard(today=TODAY)
        check(o9["paired_count"] == 0 and o9["items"] == [], f"180일 이전 오래된 기각은 스코어카드에서 제외 {o9['paired_count']}")
        o9b = REP.build_veto_scorecard(today=D_OLD + timedelta(days=10))
        check(o9b["paired_count"] == 1, "같은 기각도 기준일이 180일 안이면 포함 (필터가 날짜로만 거름)")
        asm("ZZVSE", D_EDGE, GOOD); sig("ZZVSE", D_EDGE, -3.0); db.session.commit()
        REP.D["scope"] = lambda m, q: q.filter(m.ticker.like("ZZVSE%"))
        check(REP.build_veto_scorecard(today=TODAY)["paired_count"] == 1, "정확히 180일 전 기각은 포함 (경계)")
        REP.D["scope"] = lambda m, q: q.filter(m.ticker.like("ZZVSNONE%"))
        check(e["paired_count"] == 0 and e["hit_rate_pct"] is None and e["net_saved_pct"] == 0 and e["items"] == []
              and e["avg_vetoed_base_pnl_pct"] is None, "표본 0: hit_rate None · 빈 items")
    finally:
        if saved_scope is None:
            REP.D.pop("scope", None)
        else:
            REP.D["scope"] = saved_scope
        cleanup()

    # ── sa-v231 B5: 90일 사전 등록 판정 ──
    pr0 = REP.veto_prereg()
    check(pr0["start_date"] == "2026-12-12" and pr0["end_date"] == "2027-03-12" and pr0["min_paired"] == 20
          and pr0["keep_hit_min"] == 55.0 and pr0["sign_p_max"] == 0.10 and pr0["drop_hit_max"] == 45.0 and pr0["drop_net_max"] == -5.0,
          "사전 등록 상수: 2026-12-12 ~ 2027-03-12 · 20쌍 · 55% · p 0.10 · 45% · -5%p")
    check(abs(REP._binom_sign_test_p(11, 20) - 0.4119) < 1e-3 and abs(REP._binom_sign_test_p(15, 20) - 0.0207) < 1e-3
          and REP._binom_sign_test_p(0, 5) == 1.0 and REP._binom_sign_test_p(3, 0) is None, "단측 부호 검정 P(X ≥ k)")
    T0 = date(2026, 12, 13)
    loss = lambda k, n, lv=-1.0, gv=1.2: [lv] * k + [gv] * (n - k)
    p19 = REP.veto_preregistered(loss(15, 19, -2.0, 1.0), T0)
    check(p19["verdict_track"] == "COLLECTING" and p19["paired_progress_pct"] == 95.0 and p19["sign_test_p"] is not None,
          f"n=19 → COLLECTING (진행 95%) {p19['verdict_track']}")
    p11 = REP.veto_preregistered(loss(11, 20), T0)
    check(p11["verdict_track"] == "REVIEW_TRACK" and p11["sign_test_p"] > 0.10 and p11["net_saved_ci_95"][0] <= 0,
          f"n=20 적중 55% · p {p11['sign_test_p']} > 0.10 · CI 하한 {p11['net_saved_ci_95']} ≤ 0 → REVIEW_TRACK")
    p15 = REP.veto_preregistered(loss(15, 20, -2.0, 1.0), T0)
    check(p15["verdict_track"] == "KEEP_TRACK" and p15["sign_test_p"] < 0.10, f"n=20 적중 75% · p {p15['sign_test_p']} → KEEP_TRACK")
    p8 = REP.veto_preregistered(loss(8, 20), T0)
    check(p8["verdict_track"] == "DROP_TRACK", f"n=20 적중 40% → DROP_TRACK {p8['verdict_track']}")
    pn = REP.veto_preregistered(loss(10, 20, -0.5, 1.5), T0)
    check(pn["verdict_track"] == "DROP_TRACK", "순절감 ≤ -5%p → DROP_TRACK (적중 50%)")
    check(REP.veto_preregistered([], T0)["sign_test_p"] is None and REP.veto_preregistered([-1, 1, 2, 3], T0)["net_saved_ci_95"] is None
          and REP.veto_preregistered([-1, 1, 2, 3, -2], T0)["net_saved_ci_95"] is not None, "p 는 n≥1 · CI 는 n≥5 부터")
    check(p15["elapsed_days"] == 1 and p15["remaining_days"] == 89 and "유지: ≥20쌍" in p15["criteria_summary"],
          "경과일 · 남은 일수 · 기준 요약")
    check(REP.veto_preregistered(loss(15, 20, -2.0, 1.0), T0) == p15, "결정론적 (같은 입력 → 같은 CI)")
    check(REP.prereg_verdict(20, 60.0, 1.0, 0.2, [0.1, 3.0]) == "KEEP_TRACK", "p ≥ 0.10 이어도 CI 하한 > 0 이면 KEEP_TRACK")
    check(REP.prereg_verdict(20, 50.0, 1.0, 0.3, [-4.0, -0.1]) == "DROP_TRACK", "CI 상한 < 0 → DROP_TRACK")
    with A.app.app_context():
        saved_scope = REP.D.get("scope")
        REP.D["scope"] = lambda m, q: q.filter(m.ticker.like("ZZVSNONE%"))
        try:
            e2 = REP.build_veto_scorecard(today=T0)
        finally:
            if saved_scope is None:
                REP.D.pop("scope", None)
            else:
                REP.D["scope"] = saved_scope
    check(e2["preregistered"]["verdict_track"] == "COLLECTING" and all(k in e2 for k in (
        "paired_count", "active_count", "avoided_loss_count", "hit_rate_pct", "net_saved_pct", "avg_vetoed_base_pnl_pct", "items", "basis")),
          "build_veto_scorecard: preregistered 추가 · 기존 필드 유지")

    # overview 키
    import socket
    net_calls, orig_connect = [], socket.socket.connect

    def deny(sock, addr):
        net_calls.append(addr)
        raise OSError("network disabled in test")
    saved_fx, saved_price = A._get_usd_krw_rate, BT.D.get("price")
    A._get_usd_krw_rate = lambda *a, **k: 1400.0
    BT.D["price"] = lambda t: None                   # 현재가 조회 없음 → 매입가로 평가
    A._BOT_ACCT_CACHE.clear()
    socket.socket.connect = deny
    try:
        r = A.app.test_client().get("/api/ai-bots/overview")
        j = r.get_json() or {}
    finally:
        socket.socket.connect = orig_connect
        A._get_usd_krw_rate = saved_fx
        BT.D["price"] = saved_price
        A._BOT_ACCT_CACHE.clear()
    check(not net_calls and "roi" in j and "preregistered" in (j.get("veto_scorecard") or {}), "overview: 외부 호출 0 · roi · 사전 등록 판정")
    check(r.status_code == 200 and "veto_scorecard" in j and j.get("strategy_version") == "v2.3"
          and j.get("strategy_version_num") == 230 and j.get("freeze_start_date") == "2026-12-12",
          "overview: veto_scorecard · strategy_version · strategy_version_num · freeze_start_date")
    ks = [b["killswitch"] for b in j.get("bots", []) if b.get("killswitch")]
    check(all(k.get("stage") in ("NORMAL", "WARN", "STOPPED") and "drawdown_pct" in k for k in ks),
          f"overview killswitch: stage · drawdown_pct ({len(ks)}개 봇)")

print(f"\n{passed} passed, {failed} failed")
print("ALL PASS" if not failed else "SOME FAILED")


def test_all_checks_passed():
    """pytest 용: 위 검사는 import 때 실행된다. 하나라도 실패하면 여기서 실패."""
    assert failed == 0, f"{failed} checks failed (위 ✗ 출력 참고)"


if __name__ == "__main__":
    sys.exit(1 if failed else 0)
