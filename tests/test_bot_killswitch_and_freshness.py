"""AI 봇 리스크 방어선 — ① 시세 데이터 신선도 가드 ② 계좌 MDD 킬 스위치 단위 테스트 (네트워크 없음).

  1) bot_risk: expected_trading_day · is_stale_daily(주말 · 공휴일은 거래일로만 셈) · is_stale_live · kill_threshold
  2) bot_engine.run_market: 2거래일 이상 지연 종목 제외 · 절반 이상 지연이면 그날 신규 중단 + 경고 1회 (보유 추적은 그대로)
  3) bot_intraday: live_at 35분 넘은 후보 진입 건너뜀
  4) 킬 스위치: -15% 도달 → ai_cache 잠금(만료 없음) · 신규 매수 SKIPPED · 기존 보유 청산 정상 · 알림 1회 ·
     baseline_quant 제외 · 재가동 API(소유자) 후 다시 매수 · overview killswitch 상태
로컬 DB 에 'ZZK' 시험 행 · 킬 스위치 잠금을 넣으면 끝나고 지운다.
실행:  python tests/test_bot_killswitch_and_freshness.py
"""
import json
import os
import socket
import sys
from datetime import date, datetime, timedelta, timezone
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
import bots.bot_risk as R
import bots.bot_trader as BT

ET, KST = ZoneInfo("America/New_York"), ZoneInfo("Asia/Seoul")

# ── 1) 순수 판정 ────────────────────────────────────────────────────────────────
check(R.expected_trading_day("US", datetime(2026, 12, 7, 8, 0, tzinfo=ET)) == date(2026, 12, 4)
      and R.expected_trading_day("US", datetime(2026, 12, 7, 16, 30, tzinfo=ET)) == date(2026, 12, 7)
      and R.expected_trading_day("US", datetime(2026, 11, 26, 12, 0, tzinfo=ET)) == date(2026, 11, 25),
      "expected_trading_day: 월요일 개장 전 → 금요일 · 마감 뒤 → 오늘 · 추수감사절(휴장) → 전날")
check(R.trading_days_after(date(2026, 11, 24), date(2026, 11, 27), "US") == 2, "거래일 수: 11/24 → 11/27 = 2일 (11/26 추수감사절 제외)")
check(not R.is_stale_daily(date(2026, 12, 4), date(2026, 12, 7), "US"), "주말 끼임(금 → 월) 1거래일 → 정상")
check(not R.is_stale_daily(date(2026, 11, 25), date(2026, 11, 27), "US"), "공휴일 끼임(수 → 금, 목 휴장) 1거래일 → 정상")
check(R.is_stale_daily(date(2026, 11, 24), date(2026, 11, 27), "US") and R.is_stale_daily(date(2026, 12, 2), date(2026, 12, 4), "US"),
      "2거래일 이상 지연 → 오래된 시세")
check(not R.is_stale_daily(None, date(2026, 12, 4), "US") and not R.is_stale_daily(date(2026, 12, 4), date(2026, 12, 4), "US"),
      "날짜 모름 · 같은 날 → 정상")
now_u = datetime(2026, 12, 2, 1, 0, tzinfo=timezone.utc)
check(R.is_stale_live(datetime(2026, 12, 2, 0, 20), now_u) and not R.is_stale_live(datetime(2026, 12, 2, 0, 30), now_u)
      and R.is_stale_live(None, now_u), "is_stale_live: 40분 전 → 지연 · 30분 전 → 정상 · 값 없음 → 지연")
check(R.kill_threshold({}) == -15.0 and R.kill_threshold({"risk": {"mdd_kill_pct": -12}}) == -12.0
      and R.kill_threshold({"risk": {"mdd_kill_pct": 20}}) == -20.0, "임계치: 기본 -15 · 전략 params 우선(부호 보정)")
check(R.drawdown_pct(85_000_000, 100_000_000) == -15.0 and R.kill_triggered("balanced_swing", -15.0, -15.0)
      and not R.kill_triggered("balanced_swing", -14.99, -15.0) and not R.kill_triggered("baseline_quant", -40.0, -15.0),
      "낙폭 -15.0% 도달 → 발동 · 대조군 baseline_quant 제외")
# v2 PR 2: ⚡ 초단기 모멘텀도 일일 -2.5% 예외 대신 같은 누적 MDD -15% 킬 스위치
import bots.bot_engine as _BE
_sp = next(x for x in _BE.DEFAULT_STRATEGIES if x["key"] == "intraday_scalp")["params"]
check("intraday_scalp" in R.KILL_KEYS and R.kill_threshold(_sp) == -15.0 and R.kill_triggered("intraday_scalp", -15.0, R.kill_threshold(_sp))
      and not R.kill_triggered("intraday_scalp", -2.6, R.kill_threshold(_sp)), "초단기 모멘텀: 누적 MDD -15% 공용 킬 스위치 (일일 -2.5% 아님)")
check("daily_loss_limit_pct" not in (_sp.get("risk") or {}) and _sp["risk"]["max_weight"] == 0.25 and _sp["risk"]["max_positions"] == 4,
      "초단기 모멘텀 params: 4 × 25% 슬롯 · 일일 손실 한도 없음")

# ── 2) 정규 배치 신선도 가드 ───────────────────────────────────────────────────────
AS_OF = date(2026, 11, 19)


def make_df(end, n=120):
    c = np.r_[np.linspace(90, 100, n - 1), 106.0]
    v = np.r_[np.full(n - 1, 1e6), 2e6]
    return pd.DataFrame({"Open": c * 0.995, "High": np.r_[c[:-1] * 1.01, c[-1] * 1.005], "Low": c * 0.99, "Close": c, "Volume": v},
                        index=pd.bdate_range(end=end, periods=n))


S = A.AiSignal
alerts = []
saved = {k: getattr(BE, k) for k in ("fundamentals", "_news_for", "_drop_unfinished_bar", "universe", "_budget_add", "_budget_used", "_ai_pace")}
saved_d = {k: BE.D.get(k) for k in ("ai_json", "macro_ctx", "snapshot_earnings", "snapshot_fund", "earnings_peek", "recent_disclosures",
                                     "on_features", "sync", "snapshot", "notify", "day_change", "split_market", "drop_decision",
                                     "roi_batch", "leading", "bull", "alert_owner")}
saved_sleep = BE.time.sleep
run_key = f"bot_run:US:{AS_OF}"
NOW_US = datetime(2026, 11, 19, 17, 0, tzinfo=ET)          # 11/19(목) 마감 뒤 → 기대 거래일 11/19
with A.app.app_context():
    had_run = A.AiCache.query.filter_by(cache_key=run_key).first() is not None
    stale_keys = [f"bot_stale_alert:US:{AS_OF}"]
    S.query.filter(S.ticker.like("ZZK%")).delete(synchronize_session=False)
    A.AiCache.query.filter(A.AiCache.cache_key.in_(stale_keys)).delete(synchronize_session=False)
    A.db.session.commit()
    try:
        BE.fundamentals = lambda t, d: {}
        BE._news_for = lambda t: []
        BE._drop_unfinished_bar = lambda m, dd: dd
        BE._budget_add = lambda day, n=1: None
        BE._budget_used = lambda day: 0
        BE._ai_pace = lambda: None
        BE.time.sleep = lambda s: None
        BE.D.update(ai_json=lambda *a, **k: {"confidence": 90, "verdict": "pass"},
                    macro_ctx=lambda m, force_refresh=False: {"regime": "neutral", "label": "중립", "score": 0, "line": ""},
                    snapshot_earnings=lambda ts: {}, snapshot_fund=lambda ts: {}, earnings_peek=lambda t: None, recent_disclosures=lambda t: [],
                    on_features=None, sync=lambda px: {}, snapshot=lambda px: None, notify=lambda a, b: 0, day_change=lambda k, px: 0.0,
                    split_market=None, drop_decision=None, roi_batch=None, leading=lambda m, force=False: [], bull=lambda m, vix=None: {},
                    alert_owner=lambda t, b, tag: alerts.append((t, tag)))
        # 4종목 중 3종목이 11/16(2거래일 이상 전)에 멈춤 → 절반 이상 → 신규 중단
        tickers = ["ZZK1", "ZZK2", "ZZK3", "ZZK4"]
        data = {"ZZK1": make_df(AS_OF), "ZZK2": make_df(date(2026, 11, 16)), "ZZK3": make_df(date(2026, 11, 16)), "ZZK4": make_df(date(2026, 11, 16))}
        BE.universe = lambda m: [(t, t) for t in tickers]
        res = BE.run_market("US", tickers=tickers, data=data, vix=15.0, index_above=True, now=NOW_US)
        check(res.get("stale_halt") is True and res["stale"] == {"expected": "2026-11-19", "count": 3, "total": 4}
              and S.query.filter(S.ticker.like("ZZK%")).count() == 0, f"절반 이상(3/4) 지연 → 그날 신규 매수 신호 0 · {res.get('skipped')}")
        check(len(alerts) == 1 and "시세 지연" in alerts[0][0], "외부 시세 장애 경고 1회")
        A.AiCache.query.filter_by(cache_key=run_key).delete(synchronize_session=False)
        A.db.session.commit()
        BE.run_market("US", tickers=tickers, data=data, vix=15.0, index_above=True, now=NOW_US)
        check(len(alerts) == 1, "같은 날 다시 돌아도 경고는 1회만")
        # 4종목 중 1종목만 지연 → 그 종목만 제외, 나머지는 정상 심사
        data2 = {"ZZK1": make_df(AS_OF), "ZZK2": make_df(AS_OF), "ZZK3": make_df(AS_OF), "ZZK4": make_df(date(2026, 11, 16))}
        A.AiCache.query.filter_by(cache_key=run_key).delete(synchronize_session=False)
        A.db.session.commit()
        res2 = BE.run_market("US", tickers=tickers, data=data2, vix=15.0, index_above=True, now=NOW_US)
        got = sorted(x.ticker for x in S.query.filter(S.ticker.like("ZZK%"), S.strategy_key == "trend_long").all())
        check(not res2.get("stale_halt") and res2["stale"]["count"] == 1 and "ZZK4" not in got and got == ["ZZK1", "ZZK2", "ZZK3"],
              f"1/4 지연 → 그 종목만 후보 제외, 나머지는 신호 → {got}")
        res3 = BE.run_market("US", tickers=tickers, data=data, vix=15.0, index_above=True)
        check("stale" not in res3, "테스트처럼 데이터를 직접 넘기고 now 가 없으면 신선도 검사 생략 (기존 테스트 호환)")
    finally:
        for k, v in saved.items():
            setattr(BE, k, v)
        BE.D.update(saved_d)
        BE.time.sleep = saved_sleep
        A.db.session.rollback()
        S.query.filter(S.ticker.like("ZZK%")).delete(synchronize_session=False)
        A.AiCache.query.filter(A.AiCache.cache_key.in_(stale_keys)).delete(synchronize_session=False)
        if not had_run:
            A.AiCache.query.filter_by(cache_key=run_key).delete(synchronize_session=False)
        A.db.session.commit()

    # ── 3) 장중 돌파 live_at 35분 ─────────────────────────────────────────────────────
    NOW_KR = datetime(2026, 12, 2, 10, 0, tzinfo=KST)
    nu = NOW_KR.astimezone(timezone.utc).replace(tzinfo=None)
    c_old = {"ticker": "ZZKO.KS", "name": "o", "prev_close": 100.0, "price": 101.0, "pivot": 99.0, "avg_volume20": 5e7,
             "total_score": 70, "live_at": nu - timedelta(minutes=40)}
    c_new = dict(c_old, ticker="ZZKN.KS", live_at=nu - timedelta(minutes=10), avg_volume20=1)     # 신선 → 다음 단계(거래대금)에서 걸림
    saved_mc = BE.D.get("macro_cached")
    try:
        BE.D["macro_cached"] = lambda m: None
        r = BI.run("KR", now=NOW_KR, cands=[c_old, c_new], macro={})
        check(r["rejected"].get("ZZKO.KS", "").startswith("실시간 시세 지연 (40분") and "거래대금" in r["rejected"].get("ZZKN.KS", "")
              and not r["entered"], f"live_at 40분 전 후보 → 진입 건너뜀 · 10분 전은 다음 심사로 → {r['rejected']}")
    finally:
        BE.D["macro_cached"] = saved_mc

    # ── 4) MDD 킬 스위치 ────────────────────────────────────────────────────────────
    P, U = A.BotPosition, A.User
    users = BT.bot_users()
    agg, base = users.get("aggressive_momentum"), users.get("baseline_quant")
    keys = ["aggressive_momentum", "baseline_quant"]
    saved_bt = {k: getattr(BT, k) for k in ("peak_equity",)}
    saved_btd = {k: BT.D.get(k) for k in ("paper_buy", "paper_sell", "alert_owner", "price")}
    kill_alerts, buys, sells = [], [], []
    had_locks = {k: BT.killswitch_state(k) for k in BT.bot_risk.KILL_KEYS}

    def mk_sig(t, key, status="ACTIVE", exit_price=None):
        s_ = S(strategy_key=key, ticker=t, name=t, market="US", side="BUY", signal_date=date(2026, 12, 2), price_at_signal=10.0,
               entry_price=10.0, target_price=12.0, stop_price=9.0, status=status, fill_price=10.0, filled_date=date(2026, 12, 2),
               exit_price=exit_price, evidence_json="{}")
        A.db.session.add(s_)
        A.db.session.flush()
        return s_

    def cleanup():
        ids = [s_.id for s_ in S.query.filter(S.ticker.like("ZZK%")).all()]
        if ids:
            P.query.filter(P.signal_id.in_(ids)).delete(synchronize_session=False)
        S.query.filter(S.ticker.like("ZZK%")).delete(synchronize_session=False)
        A.db.session.commit()

    try:
        cleanup()
        for k in BT.bot_risk.KILL_KEYS:
            BT.killswitch_reset(k)
        tot_agg = BT.equity(agg, {})[0]
        BT.peak_equity = lambda u: (tot_agg / 0.84) if u.id == agg.id else max(BT.equity(u, {})[0] / 0.5, 1)   # 낙폭 -16% · 기준선 -50%
        BT.D.update(paper_buy=lambda u, t, n, q, px, **k: (buys.append((u.id, t)), (SimpleNamespace(currency="USD"), None))[1],
                    paper_sell=lambda u, t, q, px, **k: (sells.append((u.id, t)), (SimpleNamespace(currency="USD"), None))[1],
                    alert_owner=lambda t, b, tag: kill_alerts.append((t, tag)), price=lambda t: 10.0)
        # 기존 보유(이미 손절 확정된 신호) — 킬 스위치 중에도 매도돼야 함
        held = mk_sig("ZZKH", "aggressive_momentum", status="STOP_LOSS", exit_price=9.0)
        A.db.session.add(P(signal_id=held.id, strategy_key="aggressive_momentum", user_id=agg.id, ticker="ZZKH", name="h",
                           currency="USD", quantity=10, entry_price=10.0, entry_fx=1350.0, status="OPEN"))
        new_a = mk_sig("ZZKA", "aggressive_momentum")
        new_b = mk_sig("ZZKB", "baseline_quant")
        A.db.session.commit()
        out = BT.sync({"ZZKA": 10.0, "ZZKB": 10.0, "ZZKH": 9.0})
        pa = P.query.filter_by(signal_id=new_a.id).first()
        pb = P.query.filter_by(signal_id=new_b.id).first()
        ph = P.query.filter_by(signal_id=held.id).first()
        st = BT.killswitch_state("aggressive_momentum")
        check(st and st["dd_pct"] <= -15 and st["threshold"] == -15.0 and st["peak_equity"] and st["cur_equity"] and st["triggered_at"],
              f"-16% 도달 → ai_cache 잠금 저장 {st and {k: st[k] for k in ('dd_pct', 'threshold')}}")
        row = A.AiCache.query.filter_by(cache_key="bot_killswitch:aggressive_momentum").first()
        check(row is not None and row.expires_at is None, "잠금은 만료 없음 (재시작에도 유지)")
        check(pa and pa.status == "SKIPPED" and pa.skip_reason.startswith("[리스크] MDD 킬 스위치 정지 중 (-16"),
              f"신규 매수 SKIPPED · '{pa and pa.skip_reason}'")
        check(ph.status == "CLOSED" and (agg.id, "ZZKH") in sells, "기존 보유 종목 청산(손절)은 정상 작동")
        check(pb and pb.status == "OPEN" and (base.id, "ZZKB") in buys and BT.killswitch_state("baseline_quant") is None,
              "대조군 baseline_quant 는 낙폭 -50% 여도 킬 스위치 대상 아님 (정상 매수)")
        check(len(kill_alerts) == 1 and "고점 대비" in kill_alerts[0][0] and "신규 매수 자동 정지" in kill_alerts[0][0],
              f"최초 발동 알림 1회: {kill_alerts and kill_alerts[0][0]}")
        new_a2 = mk_sig("ZZKC", "aggressive_momentum")
        A.db.session.commit()
        BT.peak_equity = lambda u: max(BT.equity(u, {})[0], 1)        # 낙폭이 회복돼도 잠금은 유지
        BT.sync({"ZZKC": 10.0})
        pc = P.query.filter_by(signal_id=new_a2.id).first()
        check(pc and pc.status == "SKIPPED" and "킬 스위치" in pc.skip_reason and len(kill_alerts) == 1, "잠금 중엔 낙폭과 상관없이 차단 · 알림 추가 없음")
        with A.app.test_client() as cl:
            ov = cl.get("/api/ai-bots/overview").get_json()
            bm = {b["key"]: b for b in ov["bots"]}
            check(bm["aggressive_momentum"]["killswitch"]["active"] is True and bm["aggressive_momentum"]["killswitch"]["dd_pct"] <= -15
                  and bm["baseline_quant"]["killswitch"] is None and bm["balanced_swing"]["killswitch"]["active"] is False
                  and "can_manage" in ov, "overview: 봇별 killswitch(active · dd_pct · threshold), 대조군 None, can_manage")
            rr = cl.post("/api/ai-bots/aggressive_momentum/killswitch/reset")
            j = rr.get_json()
        check(rr.status_code == 200 and j["was_active"] is True and j["killswitch"]["active"] is False
              and BT.killswitch_state("aggressive_momentum") is None, "수동 재가동 API → 잠금 해제 (로컬: 소유자 미지정이면 허용)")
        new_a3 = mk_sig("ZZKD", "aggressive_momentum")
        A.db.session.commit()
        BT.sync({"ZZKD": 10.0})
        pd_ = P.query.filter_by(signal_id=new_a3.id).first()
        check(pd_ and pd_.status == "OPEN" and (agg.id, "ZZKD") in buys, f"재가동 뒤 신규 매수 다시 정상 ({pd_ and pd_.status} {pd_ and pd_.skip_reason})")
        os.environ["TOSS_OWNER_USER_IDS"] = "999999999"
        try:
            with A.app.test_client() as cl:
                check(cl.post("/api/ai-bots/aggressive_momentum/killswitch/reset").status_code == 404, "소유자가 아니면 재가동 API 404")
        finally:
            os.environ.pop("TOSS_OWNER_USER_IDS", None)
    finally:
        for k, v in saved_bt.items():
            setattr(BT, k, v)
        BT.D.update(saved_btd)
        A.db.session.rollback()
        cleanup()
        for k, v in had_locks.items():
            BT.killswitch_reset(k)
            if v:
                BT.D["ai_cache"].put(BT.KILL_PREFIX + k, None, "bot_killswitch", v, None, None, use_mem=False)

print(f"\n{passed} passed, {failed} failed")
print("ALL PASS" if not failed else "SOME FAILED")


def test_all_checks_passed():
    """pytest 용: 위 검사는 import 때 실행된다. 하나라도 실패하면 여기서 실패."""
    assert failed == 0, f"{failed} checks failed (위 ✗ 출력 참고)"


if __name__ == "__main__":
    sys.exit(1 if failed else 0)
