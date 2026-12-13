"""AI 봇 Phase 2 — 공시·내부자 프롬프트 주입 · 실적 발표일 블랙아웃(D-3 ~ D+1) 단위 테스트 (네트워크 없음).

로컬 DB(instance/portfolio.db)에 'ZZT' 로 시작하는 시험 행(공시 · 스냅샷 · 신호 · AI 평가)을 만들었다가 끝나면 지운다.
AI 호출 · 시세 · 계좌 동기화 · 알림 · AI 예산 카운터는 가짜로 바꿔 실제 데이터에 손대지 않는다.
실행:  python tests/test_bot_phase2.py      (저장소 루트에서, 외부 테스트 도구 불필요 · pytest 도 가능)
"""
import os
import socket
import sys
from datetime import date, datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for k in ("BOT_SCHEDULER", "SECTORMAP_SCHEDULER", "SCREENER_SCHEDULER", "TRENDS_SCHEDULER"):
    os.environ.setdefault(k, "0")
os.environ.setdefault("DISCLOSURES_ENABLED", "0")
os.environ.setdefault("FLASK_SECRET_KEY", "test-only-key")

import numpy as np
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


class NoNetwork:
    """with 블록 안에서 소켓 연결을 시도하면 바로 실패 + 기록 (외부 호출 0건 확인용)."""

    def __enter__(self):
        self.calls, self._orig = [], socket.socket.connect

        def deny(sock, addr, _self=self):
            _self.calls.append(addr)
            raise OSError("network disabled in test")
        socket.socket.connect = deny
        return self

    def __exit__(self, *a):
        socket.socket.connect = self._orig


# ── 1) 실적 블랙아웃 경계값 ─────────────────────────────────────────────────────────
AS_OF = date(2026, 11, 19)
d = lambda k: (AS_OF + timedelta(days=k)).isoformat()
check(R.earnings_blackout([d(4)], AS_OF) is None, "D-4 → 통과")
check(R.earnings_blackout([d(3)], AS_OF) == "D-3", "D-3 → 차단")
check(R.earnings_blackout([d(0)], AS_OF) == "D-DAY", "D-DAY → 차단")
check(R.earnings_blackout([d(-1)], AS_OF) == "D+1", "D+1 → 차단")
check(R.earnings_blackout([d(-2)], AS_OF) is None, "D+2 → 통과")
check(R.earnings_blackout([None], AS_OF) is None and R.earnings_blackout([], AS_OF) is None and R.earnings_blackout(None, AS_OF) is None,
      "NULL · 빈 목록 → 통과")
check(R.earnings_blackout(["bad-date", d(10), d(-1)], AS_OF) == "D+1", "여러 후보 중 창 안에 든 것 (잘못된 값은 건너뜀)")
check(R.earnings_blackout([d(2), d(-1)], AS_OF) == "D+1" and R.earnings_blackout([date(2026, 11, 21)], AS_OF) == "D-2",
      "가장 가까운 날짜로 라벨 · date 객체도 됨")

# ── 2) 프롬프트 섹션 ─────────────────────────────────────────────────────────────
import bots.bot_engine as BE

check(BE.disclosure_context([]) == "" and BE.disclosure_context(None) == "", "내역 없음 → 섹션 자체를 넣지 않음")
ctx = BE.disclosure_context([f"11/2{i} [긍정] 수주: 계약 {i}" for i in range(8)])
check(ctx.startswith("[최근 14일 공시·내부자 — 보조 컨텍스트]") and ctx.count("\n- ") == 5 and "보수적으로 감점" in ctx,
      "최대 5건 · 긍정/감점 참고 안내")

# ── 3) DB: 최근 14일 공시·내부자 조회 · 스냅샷 실적일 · 배치 통합 ─────────────────────────────
import app as A
import market.disclosures as DS
import screening.screener as SC

E, SS, S, AS = A.DisclosureEvent, A.ScreenerSnapshot, A.AiSignal, A.AiStockAssessment
now = datetime.utcnow()


def cleanup():
    E.query.filter(E.external_id.like("ZZT:%")).delete(synchronize_session=False)
    SS.query.filter(SS.ticker.like("ZZT%")).delete(synchronize_session=False)
    S.query.filter(S.ticker.like("ZZT%")).delete(synchronize_session=False)
    AS.query.filter(AS.ticker.like("ZZT%")).delete(synchronize_session=False)
    A.db.session.commit()


def ev(xid, cat, days_ago, sent="positive", ticker="ZZT001.KS", market="KR", summary="요약"):
    return E(market=market, ticker=ticker, name="제타", source="DART" if market == "KR" else "SEC", category=cat, sentiment=sent,
             title=f"{cat} 제목", summary=summary, source_url="https://example.invalid/", external_id=xid,
             disclosed_at=now - timedelta(days=days_ago))


with A.app.app_context():
    A.db.create_all()
    cleanup()
    A.db.session.add_all([
        ev("ZZT:1", "insider_sell", 1, "negative", summary="부사장 홍길동 -12,000주 (추정 약 23.0억 원)"),
        ev("ZZT:2", "contract", 3, summary="계약금액 1,234억 원 · 최근 매출 대비 5%"),
        ev("ZZT:3", "offering", 5, "negative", summary="신주 발행 — 주식 수 희석 주의"),
        ev("ZZT:4", "buyback", 7, summary="주주환원 (자사주)"),
        ev("ZZT:5", "insider_buy", 9, summary="사장 +3,000주"),
        ev("ZZT:6", "material_8k", 2, "neutral", summary="Item 5.02"),         # 8-K 기타는 제외
        ev("ZZT:7", "contract", 20, summary="20일 전 계약"),                     # 14일 밖
        ev("ZZT:8", "contract", 2, ticker="ZZT002.KS", summary="다른 종목"),
    ])
    A.db.session.commit()
    with NoNetwork() as nn:
        lines = DS.recent_for_prompt("zzt001.ks", days=14, limit=4)
        none_lines = DS.recent_for_prompt("ZZT999.KS")
    check(nn.calls == [], "최근 14일 조회: 외부 네트워크 호출 0건 (DB 만)")
    check(len(lines) == 4 and "[주의] 내부자 매도: 부사장 홍길동" in lines[0] and "[긍정] 수주: 계약금액" in lines[1]
          and "[주의] 유상증자" in lines[2] and "[긍정] 자사주" in lines[3], f"최신순 · 최대 4건 · 긍정/주의 표시 {lines}")
    check(not any("Item 5.02" in l or "20일 전" in l or "다른 종목" in l for l in DS.recent_for_prompt("ZZT001.KS", limit=10)),
          "8-K 기타 · 14일 밖 · 다른 종목은 제외")
    check(none_lines == [], "내역 없는 종목 → 빈 목록")

    # 스냅샷 next_earnings_date 저장 (펀더멘탈 순환 편승) · 조회
    check("next_earnings_date" in {c["name"] for c in __import__("sqlalchemy").inspect(A.db.engine).get_columns("screener_snapshots")},
          "screener_snapshots.next_earnings_date 컬럼 (시작 때 없으면 추가)")
    A.db.session.add(SS(ticker="ZZT001.KS", market="KR", name="제타"))
    A.db.session.add(SS(ticker="ZZTETF", market="US", name="ETF"))
    A.db.session.commit()
    real_ff, real_e = SC.fetch_fundamentals, SC.D.get("earnings")
    SC.fetch_fundamentals = lambda t: {"per": 10.0}
    try:
        SC.D["earnings"] = lambda t: {"available": True, "next_earnings": {"date": "2026-12-10", "date_kst": "2026-12-11"}}
        SC.refresh_fundamentals("ZZT001.KS")
        r = SS.query.filter_by(ticker="ZZT001.KS").first()
        check(r.next_earnings_date == "2026-12-11" and r.per == 10.0, "펀더멘탈 갱신 때 다음 실적일(한국 날짜) 함께 저장")
        SC.D["earnings"] = lambda t: (_ for _ in ()).throw(TimeoutError("slow"))
        SC.refresh_fundamentals("ZZTETF")
        r2 = SS.query.filter_by(ticker="ZZTETF").first()
        check(r2.next_earnings_date is None and r2.fund_updated_at is not None, "실적 조회 실패(ETF 등) → 조용히 NULL, 순환은 계속")
        SC.D["earnings"] = lambda t: {"available": False, "reason": "not_supported"}
        r.next_earnings_date = (datetime.utcnow() - timedelta(days=1)).date().isoformat()
        A.db.session.commit()
        SC.refresh_fundamentals("ZZT001.KS")
        check(SS.query.filter_by(ticker="ZZT001.KS").first().next_earnings_date is not None, "새 값이 없을 때 어제 실적일은 남김 (D+1 블랙아웃 유지)")
        with NoNetwork() as nn:
            got = SC.earnings_dates(["zzt001.ks", "ZZTETF", "ZZTNONE"])
        check(nn.calls == [] and set(got) == {"ZZT001.KS"}, f"실적일 조회: DB 만 · NULL 은 빠짐 {got}")
    finally:
        SC.fetch_fundamentals = real_ff
        SC.D["earnings"] = real_e

    # _final_check: 대조군 정책 · 라벨
    ST = {**{s["key"]: s for s in BE.RETIRED_STRATEGIES}, **{s["key"]: s for s in BE.load_strategies()}}   # 은퇴한 안정형은 기본값으로 (파라미터 회귀 확인용)

    def feat(**kw):
        base = dict(date=AS_OF, close=100.0, open=98.0, high=101.0, low=97.5, prev_close=97.0, ma5=99.0, ma20=96.0, ma60=92.0,
                    prev_ma20=95.8, rsi=60.0, prev_rsi=55.0, macd=1.2, macd_signal=1.0, macd_hist=0.2, prev_macd_hist=0.1, macd_up=True,
                    macd_golden=True, macd_dead=False, cloud_top=94.0, above_cloud=True, bb_pos=70.0, prev_bb_pos=60.0, atr=2.0,
                    vol_ratio=1.8, low20=93.0, high60=99.0, bullish_candle=True, chg_pct=3.1, market="US")
        base.update(kw)
        return base

    class Asm:
        confidence, verdict, catalyst, fatal_risk, structural_risk, summary, id = 88, "pass", True, False, False, "ok", None

    fd = {"fund_score": 90, "earnings_dates": [None, None, None, d(-1)]}
    check(BE._final_check(ST["aggressive_momentum"], "b4_breakout", feat(market="KR"), fd, Asm(), 15, AS_OF) == "실적 블랙아웃 D+1",
          "AI 봇: 직전 발표 D+1 → '실적 블랙아웃 D+1'")
    check(BE._final_check(ST["baseline_quant"], "b4_breakout", feat(market="US"), fd, None, 15, AS_OF) == "실적 블랙아웃 D+1",
          "기준선 정량: 미국 종목 실적 블랙아웃 적용")
    check(BE._final_check(ST["baseline_quant"], "b4_breakout", feat(market="KR"), fd, None, 15, AS_OF) == "실적 블랙아웃 D+1",
          "v2: 기준선 정량도 한국 실적일 적용 (공격형(AI)과 같은 B4 규칙)")
    check(BE._final_check(ST["aggressive_momentum"], "b4_breakout", feat(market="KR"), {"fund_score": 90, "earnings_date": d(2)}, Asm(), 15, AS_OF)
          == "실적 블랙아웃 D-2", "earnings_dates 가 없으면 기존 earnings_date 로 (호환)")
    check("macro" not in ST["baseline_quant"]["params"] and not ST["baseline_quant"]["use_ai"]
          and R.cash_buffer("baseline_quant", ST["baseline_quant"]["params"], "danger") is None
          and R.entry_guard("baseline_quant", ST["baseline_quant"]["params"])["max_gap_pct"] == 0.06
          == R.entry_guard("aggressive_momentum", ST["aggressive_momentum"]["params"])["max_gap_pct"],
          "기준선 정량: AI · 매크로 · 현금 버퍼 미적용, 갭 가드 6% 는 공격형(AI)과 동일")

    # ── 배치 통합: 블랙아웃 종목은 AI 예산을 쓰지 않음 · 프롬프트에 공시 주입 · 사유 기록 ──
    tickers = ["ZZTA", "ZZTB", "ZZTC", "ZZTD"]

    def make_df(n=120, start=100.0):
        idx = pd.bdate_range(end=AS_OF, periods=n)
        c = np.linspace(start * 0.9, start, n)
        return pd.DataFrame({"Open": c * 0.995, "High": c * 1.01, "Low": c * 0.99, "Close": c, "Volume": np.full(n, 1e6)}, index=idx)

    data = {t: make_df() for t in tickers}
    feats = {t: feat(close=102.0 + i) for i, t in enumerate(tickers)}               # 직전 20일 고가(≈101) 돌파 (B4)
    RS = {t: {"rs_rank": i + 1, "rs_pct": float(i + 1), "rs_score": 30.0 - i} for i, t in enumerate(tickers)}   # 모두 RS 상위 15%
    SNAP = {"ZZTA": d(2), "ZZTB": d(-1), "ZZTC": d(4)}                      # D-2 · D+1 차단, D-4 · 없음 통과
    prompts, disc_calls = {}, []
    saved = {k: getattr(BE, k) for k in ("compute_features", "fundamentals", "_news_for", "_drop_unfinished_bar", "universe",
                                          "_budget_add", "_budget_used", "_ai_pace", "b3_rebalance")}
    saved_d = {k: BE.D.get(k) for k in ("ai_json", "macro_ctx", "snapshot_earnings", "earnings_peek", "recent_disclosures", "on_features",
                                         "sync", "snapshot", "notify", "day_change", "split_market", "drop_decision")}
    saved_sleep = BE.time.sleep
    run_key = f"bot_run:US:{AS_OF}"
    had_run = A.AiCache.query.filter_by(cache_key=run_key).first() is not None    # 원래 있던 실행 기록은 지우지 않음
    try:
        BE.compute_features = lambda df, _m={id(v): k for k, v in data.items()}: dict(feats[_m[id(df)]])
        BE.fundamentals = lambda t, df: {"fund_score": 90, "factors": {}, "dcf_fair": 160, "analyst_target": 150, "earnings_date": None}
        BE._news_for = lambda t: []
        BE._drop_unfinished_bar = lambda m, dd: dd
        BE.universe = lambda m: [(t, t) for t in tickers]
        BE._budget_add = lambda day, n=1: None
        BE._budget_used = lambda day: 0
        BE._ai_pace = lambda: None
        BE.b3_rebalance = lambda *a, **kw: {"status": "skipped"}      # 1회 재판단은 tests/test_bot_b3.py (로컬 DB 표시를 남기지 않게)
        BE.time.sleep = lambda s: None

        def ai_json(sysm, user, **k):
            prompts[k.get("ticker")] = user
            return {"confidence": 88, "verdict": "pass", "catalyst": True, "fatal_risk": False, "structural_risk": False, "summary": "s"}

        BE.D.update(ai_json=ai_json, macro_ctx=lambda m, force_refresh=False: {"regime": "neutral", "label": "중립", "score": 0, "line": ""},
                    snapshot_earnings=lambda ts: {t: v for t, v in SNAP.items() if t in ts}, earnings_peek=lambda t: None,
                    recent_disclosures=lambda t: (disc_calls.append(t), ["11/27 [긍정] 수주: 계약금액 500억 원"] if t == "ZZTC" else [])[1],
                    on_features=None, sync=lambda px: {}, snapshot=lambda px: None, notify=lambda a, b: 0, day_change=lambda k, px: 0.0,
                    split_market=None, drop_decision=None)
        import bots.bot_report as REP_
        saved_bm = REP_.D.get("fetch_benchmark")
        REP_.D["fetch_benchmark"] = lambda *a, **k: []   # sa-v231: 배치 끝 ROI 후처리의 지수 · 환율 조회는 tests/test_bot_benchmark_ci.py 에서 검증
        try:
            with NoNetwork() as nn:
                res = BE.run_market("US", tickers=tickers, data=data, vix=15.0, rs=RS, regime=True)
        finally:
            REP_.D["fetch_benchmark"] = saved_bm
        check(nn.calls == [], "배치(공시 조회 · 실적일 조회 · 프롬프트 생성): 외부 네트워크 호출 0건")
        check(res["earnings_blackout"] == {"ZZTA": "D-2", "ZZTB": "D+1"}, f"실적 블랙아웃 후보 {res['earnings_blackout']}")
        check(set(prompts) == {"ZZTC", "ZZTD"}, f"블랙아웃 종목은 AI 평가 호출 안 함 (AI 예산 절약) → 호출 {sorted(prompts)}")
        check("[최근 14일 공시·내부자 — 보조 컨텍스트]" in prompts.get("ZZTC", "") and "수주: 계약금액 500억 원" in prompts["ZZTC"],
              "공시 있는 종목 프롬프트에 최근 14일 섹션")
        check("최근 14일 공시" not in prompts.get("ZZTD", "x"), "공시 없는 종목은 섹션 생략")
        rej = res["rejected"]
        why = [z["why"] for k in rej for z in rej[k] if z["ticker"] in ("ZZTA", "ZZTB")]
        check(any(w == "실적 블랙아웃 D-2" for w in why) and any(w == "실적 블랙아웃 D+1" for w in why)
              and any(z["ticker"] == "ZZTA" and z["why"].startswith("실적 블랙아웃") for z in rej.get("baseline_quant", [])),
              "실행 로그(rejected)에 'D-2' · 'D+1' 사유 · 기준선 정량(미국)도 동일 적용")
        # (regime=True 라 회전형 봇도 신호를 낸다 — 실적 블랙아웃은 B4 쌍만 대상)
        check(res["holds"]["earnings"] >= 4 and not any(t in ("ZZTA", "ZZTB") for k, v in res["signals"].items()
                                                        if k in ("aggressive_momentum", "baseline_quant") for t in v),
              f"블랙아웃 종목 신규 신호 0 · 보류 집계 {res['holds']['earnings']}건")
        check(any(t in ("ZZTC", "ZZTD") for v in res["signals"].values() for t in v), "D-4 · 실적일 없음 종목은 정상 신호")
        check("ZZTC" in disc_calls and "ZZTA" not in disc_calls, "공시 조회는 AI 평가하는 종목만")
        asm = AS.query.filter_by(ticker="ZZTC").first()
        check(asm is not None and "500억" in (asm.payload_json or ""), "AI 평가 기록(payload)에 넣은 공시 줄 보관")
    finally:
        for k, v in saved.items():
            setattr(BE, k, v)
        BE.D.update(saved_d)
        BE.time.sleep = saved_sleep
        if not had_run:                                       # 이 테스트가 만든 실행 기록만 정리
            A.AiCache.query.filter_by(cache_key=run_key).delete(synchronize_session=False)
        A.db.session.commit()
        cleanup()

print(f"\n{passed} passed, {failed} failed")
print("ALL PASS" if not failed else "SOME FAILED")


def test_all_checks_passed():
    """pytest 용: 위 검사는 import 때 실행된다. 하나라도 실패하면 여기서 실패."""
    assert failed == 0, f"{failed} checks failed (위 ✗ 출력 참고)"


if __name__ == "__main__":
    sys.exit(1 if failed else 0)
