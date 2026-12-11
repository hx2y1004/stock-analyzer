"""AI 봇 Phase 1 — 시가 갭 가드 · 최소 거래대금 · 포트폴리오 리스크 단위 테스트 (네트워크 없음).

순수 계산(bot_risk)은 그대로, 체결·계좌 동기화는 로컬 DB(instance/portfolio.db)에 name='ZZTEST' 시험 신호를 만들어
확인하고 끝나면 지운다. 실제 매수 함수(paper_buy)·현재가·알림은 가짜로 바꿔 계좌에는 손대지 않는다.
실행:  python tests/test_bot_phase1.py      (저장소 루트에서, 외부 테스트 도구 불필요)
"""
import json
import os
import sys
from datetime import date, datetime, timedelta
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for k in ("BOT_SCHEDULER", "SECTORMAP_SCHEDULER", "SCREENER_SCHEDULER", "TRENDS_SCHEDULER"):
    os.environ.setdefault(k, "0")
os.environ.setdefault("DISCLOSURES_ENABLED", "0")
os.environ.setdefault("FLASK_SECRET_KEY", "test-only-key")

import pandas as pd

import bots.bot_risk as R

passed = failed = 0


def check(cond, msg):
    global passed, failed
    if cond:
        passed += 1
        print("✓", msg)
    else:
        failed += 1
        print("✗", msg)


# ── 1) 시가 갭 가드 ─────────────────────────────────────────────────────────────
g = R.entry_guard("balanced_swing", {})
check(g == {"max_gap_pct": 0.04, "gap_upside_ratio": 0.35}, "기본값: 균형형 4% · 기대수익 35%")
check([R.entry_guard(k, {})["max_gap_pct"] for k in ("conservative_value", "aggressive_momentum", "baseline_quant")] == [0.03, 0.06, 0.04],
      "기본값: 안정형 3% · 공격형 6% · 기준선 정량 4%")
check(R.entry_guard("balanced_swing", {"entry_guard": {"max_gap_pct": 0.05}})["max_gap_pct"] == 0.05, "DB 파라미터가 기본값보다 우선")
ok, why, info = R.gap_check(101.0, 100.0, 120.0, g)
check(ok and why is None and info["gap_pct"] == 1.0, "정상 체결: 갭 +1% (상한 4%, 기대수익 20%의 35% = 7%)")
ok, why, info = R.gap_check(104.5, 100.0, 130.0, g)
check(not ok and "상한 4.0%" in why, f"절대 갭 상한 초과 기각: {why}")
ok, why, info = R.gap_check(103.0, 100.0, 108.0, g)
check(not ok and "기대수익 8.0%의 35%" in why, f"기대수익 35% 소진 기각 (갭 3% > 8%×0.35=2.8%): {why}")
ok, _, _ = R.gap_check(102.5, 100.0, 108.0, g)
check(ok, "기대수익 35% 미만 소진이면 통과 (2.5% < 2.8%)")
ok, why, info = R.gap_check(103.0, None, 108.0, g)
check(ok and info.get("skipped_guard"), "ref_price 누락 → 가드 건너뛰고 통과 (예외 없음)")
ok, _, info = R.gap_check(103.0, 0, 108.0, g)
check(ok and info.get("skipped_guard"), "ref_price 0 → 통과")
ok, _, _ = R.gap_check(95.0, 100.0, 108.0, g)
check(ok, "갭 하락은 갭 가드 대상 아님 (손절가 판정은 기존 로직)")
ok, _, _ = R.gap_check(101.0, 100.0, 99.0, g)
check(ok, "기대수익이 음수면 35% 규칙 건너뜀")
check(R.pick_ref(100.0, 102.0) == (102.0, "KRX 전일 종가") and R.pick_ref(100.0, None) == (100.0, "신호 종가")
      and R.pick_ref(100.0, 50.0) == (100.0, "신호 종가") and R.pick_ref(None, None) == (None, None),
      "기준가: KRX 전일 종가 우선 · ±30% 밖(분할 등)이면 신호 종가 · 둘 다 없으면 None")

import bots.bot_engine as BE
ex = {"rr_min": 1.0}
sig = SimpleNamespace(id=1, ticker="T", strategy_key="balanced_swing", stop_price=95.0, target_price=120.0, price_at_signal=100.0,
                      status="PENDING", status_reason=None, fill_price=None, filled_date=None, peak_price=None, holding_days=None)
check(BE._try_fill(sig, 106.0, date(2026, 12, 2), ex, guard=g, ref=100.0) is False and sig.status == "SKIPPED_GAP"
      and sig.fill_price is None and "갭 가드" in sig.status_reason, f"_try_fill: SKIPPED_GAP · 매수가 없음 · 사유 '{sig.status_reason}'")
sig2 = SimpleNamespace(**{**sig.__dict__, "status": "PENDING", "status_reason": None})
check(BE._try_fill(sig2, 101.0, date(2026, 12, 2), ex, guard=g, ref=100.0) is True and sig2.status == "ACTIVE" and sig2.fill_price == 101.0,
      "_try_fill: 정상 체결 ACTIVE")
sig3 = SimpleNamespace(**{**sig.__dict__, "status": "PENDING", "status_reason": None, "price_at_signal": None})
check(BE._try_fill(sig3, 106.0, date(2026, 12, 2), ex, guard=g, ref=None) is True and sig3.status == "ACTIVE", "_try_fill: 기준가 전부 없음 → 가드 통과")
sig4 = SimpleNamespace(**{**sig.__dict__, "status": "PENDING", "status_reason": None})
check(BE._try_fill(sig4, 94.0, date(2026, 12, 2), ex, guard=g, ref=100.0) is False and sig4.status == "CANCELLED", "_try_fill: 손절가 이하 시가는 기존대로 CANCELLED")
check("SKIPPED_GAP" not in BE.FINAL_STATUSES and "SKIPPED_GAP" in BE.UNFILLED_STATUSES, "SKIPPED_GAP 은 청산(성과) 상태가 아닌 체결 전 종료")


# ── 2) 최소 거래대금 ─────────────────────────────────────────────────────────────
def daily(close, volume, n=25):
    idx = pd.bdate_range("2026-10-01", periods=n)
    return pd.DataFrame({"Open": close, "High": close, "Low": close, "Close": close, "Volume": volume}, index=idx)

ok, t, floor = R.liquidity_ok(daily(50_000, 50_000), "KR")             # 25억
check(not ok and round(t) == 2_500_000_000 and floor == 3_000_000_000, "KR 평균 거래대금 25억 < 30억 → 제외")
check(R.liquidity_ok(daily(50_000, 70_000), "KR")[0], "KR 35억 → 통과")
check(not R.liquidity_ok(daily(20.0, 200_000), "US")[0] and R.liquidity_ok(daily(20.0, 300_000), "US")[0], "US $4M 제외 · $6M 통과")
df = daily(100.0, 100_000)
df.iloc[-25:-20, df.columns.get_loc("Volume")] = 1                  # 20일 밖은 보지 않음
check(R.avg_turnover(df) == 10_000_000, "최근 20거래일만 평균")
short = daily(100.0, 100_000, n=7)
check(R.avg_turnover(short) == 10_000_000, "20일 미만이면 있는 구간 평균")
bad = daily(100.0, 100_000)
bad.iloc[-3:, bad.columns.get_loc("Volume")] = 0
bad.iloc[-5, bad.columns.get_loc("Close")] = float("nan")
check(R.avg_turnover(bad) == 10_000_000, "결측(NaN)·거래량 0 은 빼고 평균")
check(R.avg_turnover(daily(100.0, 0)) is None and not R.liquidity_ok(daily(100.0, 0), "US")[0], "전부 0 → None → 제외 (예외 없음)")
check(R.avg_turnover(None) is None, "DataFrame 없음 → None")
os.environ["BOT_MIN_TURNOVER_US"] = "1000000"
check(R.min_turnover("US") == 1_000_000 and R.liquidity_ok(daily(20.0, 200_000), "US")[0], "환경변수로 기준 조정 (US $1M)")
del os.environ["BOT_MIN_TURNOVER_US"]


# ── 3) 포트폴리오 리스크 ─────────────────────────────────────────────────────────
P = {"risk": {"max_positions": 6, "max_sector_weight": 0.30}, "macro": {"cash_buffer": {"defensive": 0.20, "danger": 0.50}}}
base = dict(total=100.0, cash=60.0, new_amount=10.0, holdings=[], fee=0.0)
ok, why, _ = R.portfolio_check("aggressive_momentum", P, open_count=6, ticker="035420.KS", **base)
check(not ok and "최대 보유 6종목" in why, "최대 보유 종목 수 (기존 max_positions 6 존중) 도달 → 차단")
check(R.max_positions("conservative_value", {}) == 12 and R.max_positions("aggressive_momentum", {}) == 8
      and R.max_positions("balanced_swing", {"max_positions": 10}) == 10, "max_positions 없을 때만 성향별 기본값(공격 8 · 균형 10 · 안정 12)")
ok, why, info = R.portfolio_check("aggressive_momentum", P, open_count=2, ticker="005930.KS",
                                  **{**base, "holdings": [("000660.KS", 25.0), ("035420.KS", 10.0)]})
check(not ok and "섹터 semi" in why and info["weight"] == 0.35, f"동일 섹터(반도체) 25% + 신규 10% = 35% > 30% → 차단: {why}")
ok, _, _ = R.portfolio_check("aggressive_momentum", P, open_count=2, ticker="005930.KS",
                             **{**base, "holdings": [("000660.KS", 15.0)]})
check(ok, "동일 섹터 15% + 10% = 25% → 통과")
check(R.sector_of("005930.KS") == "KR:semi" and R.sector_of("NVDA") is not None and R.sector_of("ZZZZ") is None,
      "sector_universe.json 매핑 (1회 캐시)")
ok, _, _ = R.portfolio_check("aggressive_momentum", P, open_count=2, ticker="ZZZZ.KS", **{**base, "new_amount": 90.0, "cash": 95.0})
check(ok, "섹터 미매핑 종목 → 섹터 체크 통과 (예외 없음)")
etc = next((t for t, v in __import__("json").load(open("data/sector_universe.json", encoding="utf-8"))["KR"].items() if v.get("sector") == "etc"), None)
check(etc is None or R.sector_of(etc) is None, f"'지주·기타' 섹터는 미매핑 취급 ({etc})")
# 국면 매핑
check(R.regime_level("weak", None)[0] == "danger" and R.regime_level("weakening", None)[0] == "defensive"
      and R.regime_level("bearish_divergence", None)[0] == "defensive" and R.regime_level("healthy", None)[0] == "normal"
      and R.regime_level("collecting", None)[0] == "normal", "시장 폭: 약세 동조=위험 · 약화/고점 다이버전스=방어 · 그 외 정상")
check(R.regime_level(None, {"regime": "risk_off", "score": -3, "label": "경계"})[0] == "defensive"
      and R.regime_level(None, {"regime": "risk_off", "score": -5})[0] == "danger"
      and R.regime_level("weakening", {"regime": "risk_off", "score": -6})[0] == "danger"
      and R.regime_level(None, {"regime": "risk_on", "score": 3})[0] == "normal", "매크로: Risk-Off=방어 · 점수 ≤ -5=위험 · 둘 중 높은 단계")
check(R.regime_level(None, None) == ("normal", ""), "국면 자료 없음 → 정상(통과)")
ok, _, info = R.portfolio_check("aggressive_momentum", P, open_count=2, ticker="035420.KS",
                                **{**base, "cash": 40.0, "new_amount": 25.0}, level="defensive")
check(ok and not info.get("buffer"), "방어 국면 · 공격형: 방어 현금 버퍼 없음 → 매수 후 현금 15% 여도 통과")
ok, _, _ = R.portfolio_check("balanced_swing", P, open_count=2, ticker="035420.KS",
                             **{**base, "cash": 50.0, "new_amount": 25.0}, level="defensive")
check(ok, "방어 국면 · 균형형(파라미터 버퍼 20%): 매수 후 현금 25% → 통과")
ok, why, info = R.portfolio_check("balanced_swing", P, open_count=2, ticker="035420.KS",
                                  **{**base, "cash": 40.0, "new_amount": 25.0}, level="defensive")
check(not ok and "현금 버퍼" in why and info["buffer"] == 0.20, f"매크로 약세(방어) 균형형 현금 버퍼 20% 미달(15%) → 차단: {why}")
ok, why, _ = R.portfolio_check("aggressive_momentum", P, open_count=2, ticker="035420.KS",
                               **{**base, "cash": 60.0, "new_amount": 20.0}, level="danger")
check(not ok and "50%" in why, f"위험 국면 50% 버퍼: 매수 후 40% → 차단")
ok, _, _ = R.portfolio_check("aggressive_momentum", P, open_count=2, ticker="035420.KS",
                             **{**base, "cash": 60.0, "new_amount": 20.0}, level="normal")
check(ok, "정상 국면: 현금 버퍼 없음")
ok, _, _ = R.portfolio_check("baseline_quant", {"risk": {"max_positions": 10}}, open_count=2, ticker="035420.KS",
                             **{**base, "cash": 20.0, "new_amount": 19.0}, level="danger")
check(ok, "기준선 정량(대조군)은 매크로 현금 버퍼 미적용")
check(R.cash_buffer("conservative_value", {}, "defensive") == 0.40 and R.cash_buffer("conservative_value", {}, "danger") == 0.50
      and R.cash_buffer("balanced_swing", {}, "defensive") is None and R.cash_buffer("aggressive_momentum", {}, "danger") is None,
      "버퍼 기본값: (은퇴) 안정 40% · 위험 50% — v2 활성 봇(B4 · 코어-위성)은 현금 버퍼 미적용")


# ── 4) DB 통합: 장중 체결 갭 가드 · 계좌 동기화 리스크 가드 · 대시보드 호환 ────────────────────
import app as A
import bots.bot_trader as BT

S, Pos = A.AiSignal, A.BotPosition


def cleanup():
    ids = [s.id for s in S.query.filter(S.name == "ZZTEST").all()]
    if ids:
        Pos.query.filter(Pos.signal_id.in_(ids)).delete(synchronize_session=False)
        S.query.filter(S.id.in_(ids)).delete(synchronize_session=False)
    A.db.session.commit()


def mk(ticker, status="PENDING", key="aggressive_momentum", market="KR", close=100_000.0, target=112_000.0, stop=95_000.0, fill=None):
    today = BE.market_today(market)
    s = S(strategy_key=key, ticker=ticker, name="ZZTEST", market=market, signal_date=today - timedelta(days=1),
          price_at_signal=close, entry_price=close, target_price=target, stop_price=stop, rr=2.0, confidence=80, quant_score=70,
          reason="test", status=status, fill_price=fill, filled_date=(today if fill else None), peak_price=fill, holding_days=0)
    A.db.session.add(s); A.db.session.commit()
    return s


with A.app.app_context():
    A.db.create_all()
    BE.seed_strategies()
    cleanup()
    real = {k: BE.D.get(k) for k in ("sync", "snapshot", "notify", "krx_prev", "split_guard", "drop_decision")}
    synced = []
    BE.D.update(sync=lambda px: synced.append(px) or {}, snapshot=lambda px: None, notify=lambda a, b: 0,
                split_guard=None, drop_decision=None)
    try:
        today = BE.market_today("KR")
        s_gap = mk("005930.KS")
        BE.D["krx_prev"] = lambda t: None
        BE.intraday_check("KR", quotes={"005930.KS": (107_000.0, 108_000.0, 106_000.0, 107_500.0, today)})
        A.db.session.refresh(s_gap)
        check(s_gap.status == "SKIPPED_GAP" and s_gap.fill_price is None and "+7.00%" in (s_gap.status_reason or "") and "신호 종가" in s_gap.status_reason,
              f"장중 체결: 신호 종가 기준 갭 +7% > 6%(B4) → SKIPPED_GAP '{s_gap.status_reason}'")
        check(synced == [], "기각되면 봇 계좌 동기화(매수) 없음")
        # 손익비(기존 rr_min 2.0)도 통과하게 목표 130,000 · 손절 100,000. 신호 종가 100,000 기준이면 갭 +6% → 기각될 값
        s_krx = mk("000660.KS", target=130_000.0, stop=100_000.0)
        BE.D["krx_prev"] = lambda t: 104_000.0 if t == "000660.KS" else None     # KRX 공식 전일 종가 104,000 → 갭 +1.9%
        BE.intraday_check("KR", quotes={"000660.KS": (106_000.0, 107_000.0, 105_500.0, 106_500.0, today)})
        A.db.session.refresh(s_krx)
        check(s_krx.status == "ACTIVE" and s_krx.fill_price == 106_000.0 and len(synced) == 1,
              "국내: KRX 전일 종가(104,000) 기준 갭 +1.9% (신호 종가 기준이면 +6%로 기각될 값) → 체결 · 동기화 호출")
        s_up = mk("035420.KS", close=100_000.0, target=105_000.0)
        BE.D["krx_prev"] = lambda t: None
        BE.intraday_check("KR", quotes={"035420.KS": (102_000.0, 102_500.0, 101_500.0, 102_000.0, today)})
        A.db.session.refresh(s_up)
        check(s_up.status == "SKIPPED_GAP" and "기대수익 5.0%의 35%" in s_up.status_reason, f"장중: 기대수익 35% 소진 → SKIPPED_GAP")
        # 대시보드 · 신호 목록 API 호환
        c = A.app.test_client()
        ov = c.get("/api/ai-bots/overview")
        j = ov.get_json() or {}
        bal = next((b for b in j.get("bots", []) if b["key"] == "aggressive_momentum"), {})
        check(ov.status_code == 200 and bal.get("signals", {}).get("skipped_gap", 0) >= 2 and "win_rate" in (bal.get("stats") or {}),
              f"/api/ai-bots/overview 정상 · skipped_gap {bal.get('signals', {}).get('skipped_gap')} · 승률·MDD 집계 유지")
        r2 = c.get("/api/bots/signals?status=SKIPPED_GAP&limit=50")
        check(r2.status_code == 200, "/api/bots/signals?status=SKIPPED_GAP 정상")
    finally:
        BE.D.update(real)

    # 계좌 동기화 리스크 가드 (paper_buy · 현재가 가짜, 실제 계좌 변경 없음)
    cleanup()
    linked = {p.signal_id for p in Pos.query.with_entities(Pos.signal_id).all()}
    others = [s.id for s in S.query.filter(S.fill_price.isnot(None), S.status.in_(["ACTIVE"] + list(BT.FINAL))).all() if s.id not in linked]
    if others:
        print(f"! 로컬 DB 에 계좌 반영 전 신호 {len(others)}건이 있어 계좌 동기화 통합 확인은 건너뜀")
    else:
        realT = {k: BT.D.get(k) for k in ("paper_buy", "price", "breadth", "macro_cached")}
        real_hv = BT.holding_values
        bought = []
        # 새 DB(CI)에는 은퇴 전략 행 · 계좌가 없다 → 이 검사 동안만 임시로 만들고 끝나면 지운다 (기존 DB 는 그대로 사용)
        tmp_rows = []
        if not A.BotStrategy.query.filter_by(key="conservative_value").first():
            _rs = next(x for x in BE.RETIRED_STRATEGIES if x["key"] == "conservative_value")
            _st = A.BotStrategy(key=_rs["key"], name=_rs["name"], emoji=_rs["emoji"], kind=_rs["kind"], use_ai=_rs["use_ai"],
                                enabled=False, params_json=json.dumps(_rs["params"], ensure_ascii=False))
            A.db.session.add(_st); A.db.session.commit(); tmp_rows.append(_st)
        if "conservative_value" not in BT.bot_users():
            _u = A.User(provider="bot", provider_id="conservative_value", name="ZZTEST 안정형", email=None,
                        nickname="ZZTEST 안정형 봇", is_public=False, cash_balance=BT.INITIAL, initial_capital=BT.INITIAL)
            A.db.session.add(_u); A.db.session.commit(); tmp_rows.append(_u)
        BT.D.update(paper_buy=lambda u, t, n, q, px, **k: (bought.append((t, q)) or (SimpleNamespace(currency="KRW"), None)),
                    price=lambda t: None)
        try:
            u = BT.bot_users()["conservative_value"]     # 현금 버퍼 · 섹터 30% 규칙이 남은 (은퇴) 안정형 계좌로 가드 동작 확인
            # 보유: 반도체 9억 원 → 총자산 ≈ 현금 + 9억
            BT.holding_values = lambda user, prices=None, fx=None: [("000660.KS", 900_000_000.0)]
            BT.D.update(breadth=lambda m: {"state": "healthy"}, macro_cached=lambda m: None)
            s_sec = mk("005930.KS", status="ACTIVE", fill=100_000.0, key="conservative_value")
            out = BT.sync()
            p = Pos.query.filter_by(signal_id=s_sec.id).first()
            check(p and p.status == "SKIPPED" and "섹터 semi" in (p.skip_reason or "") and not bought,
                  f"계좌 동기화: 같은 섹터 30% 초과 → SKIPPED '{p and p.skip_reason}'")
            s_cash = mk("035420.KS", status="ACTIVE", fill=100_000.0, key="conservative_value")
            BT.D.update(breadth=lambda m: {"state": "weak"})                       # 약세 동조 → 위험 50%
            BT.sync()
            p = Pos.query.filter_by(signal_id=s_cash.id).first()
            check(p and p.status == "SKIPPED" and "현금 버퍼" in (p.skip_reason or "") and "시장 폭 weak" in p.skip_reason and not bought,
                  f"계좌 동기화: 위험 국면 현금 버퍼 미달 → SKIPPED '{p and p.skip_reason}'")
            BT.holding_values = lambda user, prices=None, fx=None: []
            s_ok = mk("035720.KS", status="ACTIVE", fill=50_000.0, key="conservative_value")
            BT.D.update(breadth=lambda m: (_ for _ in ()).throw(RuntimeError("db down")), macro_cached=lambda m: None)
            BT.sync()
            p = Pos.query.filter_by(signal_id=s_ok.id).first()
            check(p and p.status == "OPEN" and bought and bought[-1][0] == "035720.KS",
                  "국면 조회 실패 · 보유 없음 → 안전 통과해 매수")
        finally:
            BT.D.update(realT)
            BT.holding_values = real_hv
            cleanup()
            for _row in reversed(tmp_rows):            # 임시로 만든 은퇴 전략 계좌 정리
                A.db.session.delete(_row)
            A.db.session.commit()
    cleanup()

print(f"\n{passed} passed, {failed} failed")
print("ALL PASS" if not failed else "SOME FAILED")


def test_all_checks_passed():
    """pytest 용: 위 검사는 import 때 실행된다. 하나라도 실패하면 여기서 실패."""
    assert failed == 0, f"{failed} checks failed (위 ✗ 출력 참고)"


if __name__ == "__main__":
    sys.exit(1 if failed else 0)
