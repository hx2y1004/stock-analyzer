"""sa-v231 B4 보유 중 사후 일봉 MAE · MFE + B3 버린 신호 사후 추적 (네트워크 없음).

  1) 대상: 동결 이후 filled_date · fill_price 있음 · FINAL/ACTIVE · BotPosition ≠ SKIPPED · 같은 시장 · 배치 일봉 있음
  2) 경계: 진입 당일 · 청산 당일 봉 제외 (진입 익일 ~ 청산 전일, ACTIVE 는 최신 봉까지), 중간 봉 0개면 청산가 · 최신 종가 폴백
  3) closed 표본은 다음 배치에서 재계산 안 함 · SAMPLE_DAYS 120 컷 · use_mem=False
  4) B3: 계좌 SKIPPED(리스크 vs 슬롯) → 신호 pnl_pct 재사용 · CANCELLED → 신호 가격 대비 5 · 20거래일 뒤 종가
  5) 봇별 요약 avg_mae · avg_mfe · avg_giveback(MFE − 청산 수익률) · postmortem by_bot
로컬 DB 에 'ZZMM' 시험 행을 넣고 끝나면 지운다.
실행:  python tests/test_bot_mae_mfe.py      (저장소 루트에서 · pytest 도 가능)
"""
import os
import sys
from datetime import date, datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for k in ("BOT_SCHEDULER", "SECTORMAP_SCHEDULER", "SCREENER_SCHEDULER", "TRENDS_SCHEDULER"):
    os.environ.setdefault(k, "0")
os.environ.setdefault("DISCLOSURES_ENABLED", "0")
os.environ.setdefault("FLASK_SECRET_KEY", "test-only-key")

import pandas as pd

import app as A
import bots.bot_report as REP
from models import db, AiSignal, BotPosition, AiStockAssessment

passed = failed = 0


def check(cond, msg):
    global passed, failed
    if cond:
        passed += 1
        print("✓", msg)
    else:
        failed += 1
        print("✗", msg)


class FakeCache:
    def __init__(self):
        self.store, self.mem = {}, []

    def get(self, key, use_mem=True):
        self.mem.append(("get", key, use_mem))
        return (self.store[key], None) if key in self.store else None

    def put(self, key, ticker, ct, payload, model=None, ttl_seconds=None, use_mem=True, **kw):
        self.mem.append(("put", key, use_mem, ttl_seconds))
        self.store[key] = payload


# 일봉: 11월은 종가 100+i (CANCELLED 사후 수익률용), 12월은 종가 100 · 저가 99 · 고가 101 기본
idx = pd.bdate_range("2026-11-02", "2026-12-31")
rows = []
for i, ts in enumerate(idx):
    d = ts.date()
    c = 100.0 + i if d.month == 11 else 100.0
    rows.append({"Open": c, "High": c + 1, "Low": c - 1, "Close": c})
DF = pd.DataFrame(rows, index=idx)
OVR = {date(2026, 12, 14): (50, 101), date(2026, 12, 15): (97, 104), date(2026, 12, 16): (95, 106),
       date(2026, 12, 17): (98, 103), date(2026, 12, 18): (99, 150), date(2026, 12, 29): (99, 110)}
for d, (lo, hi) in OVR.items():
    DF.loc[pd.Timestamp(d), ["Low", "High"]] = [lo, hi]
TODAY = date(2026, 12, 31)

saved = {k: REP.D.get(k) for k in ("ai_cache", "scope", "freeze_start_date", "BotPosition")}
with A.app.app_context():
    def cleanup():
        BotPosition.query.filter(BotPosition.ticker.like("ZZMM%")).delete(synchronize_session=False)
        AiSignal.query.filter(AiSignal.ticker.like("ZZMM%")).delete(synchronize_session=False)
        db.session.commit()

    def sig(t, status, filled=None, exit_d=None, fill=100.0, exit_px=None, pnl=None, key="aggressive_momentum", sd=None, px=100.0):
        s = AiSignal(strategy_key=key, ticker=t, name=t, market="US", side="BUY", signal_date=sd or (filled or date(2026, 12, 11)) - timedelta(days=1),
                     price_at_signal=px, entry_price=px, status=status, filled_date=filled, fill_price=fill if filled else None,
                     exit_date=exit_d, exit_price=exit_px, pnl_pct=pnl)
        db.session.add(s)
        db.session.flush()
        return s

    def pos(s, status="OPEN", reason=None, opened=None):
        db.session.add(BotPosition(signal_id=s.id, strategy_key=s.strategy_key, user_id=990299, ticker=s.ticker, currency="USD",
                                   quantity=10, entry_price=s.fill_price or s.price_at_signal, status=status, skip_reason=reason,
                                   opened_at=opened or datetime(2026, 12, 14, 23)))

    cleanup()
    try:
        cache = FakeCache()
        REP.D.update({"ai_cache": cache, "freeze_start_date": "2026-12-12", "BotPosition": BotPosition,
                      "scope": lambda m, q: q.filter(m.ticker.like("ZZMM%")) if hasattr(m, "ticker") else q.filter(m.id < 0)})
        s1 = sig("ZZMM1", "STOP_LOSS", date(2026, 12, 14), date(2026, 12, 18), exit_px=98.0, pnl=-2.5); pos(s1, "CLOSED")
        s2 = sig("ZZMM2", "ACTIVE", date(2026, 12, 22)); pos(s2)
        s3 = sig("ZZMM3", "STOP_LOSS", date(2026, 12, 15), date(2026, 12, 15), exit_px=97.0, pnl=-3.4); pos(s3, "CLOSED")
        s3b = sig("ZZMM3B", "TRAILING_STOP", date(2026, 12, 15), date(2026, 12, 16), exit_px=101.0, pnl=0.6, key="baseline_quant"); pos(s3b, "CLOSED")
        s4 = sig("ZZMM4", "STOP_LOSS", date(2026, 12, 14), date(2026, 12, 18), pnl=-3.0); pos(s4, "SKIPPED", "[리스크] 섹터 비중 30% 초과")
        s5 = sig("ZZMM5", "STOP_LOSS", date(2026, 12, 10), date(2026, 12, 18), pnl=-4.0); pos(s5, "CLOSED")          # 동결 전 체결
        s6 = sig("ZZMM6", "CANCELLED", None, sd=date(2026, 11, 10), px=100.0)                                          # 미체결 취소
        s7 = sig("ZZMM7", "TARGET_HIT", date(2026, 12, 14), date(2026, 12, 18), pnl=2.0); pos(s7, "SKIPPED", "현금 부족")
        s8 = sig("ZZMM8", "STOP_LOSS", date(2026, 12, 14), date(2026, 12, 18), pnl=-1.0)                              # 포지션 없음
        db.session.commit()
        data = {t: DF for t in ("ZZMM1", "ZZMM2", "ZZMM3", "ZZMM3B", "ZZMM4", "ZZMM5", "ZZMM6", "ZZMM7", "ZZMM8")}
        samples = {"p": {"999999": {"bot": "x", "d": "2026-08-01", "mae": -1, "mfe": 1, "closed": True}},
                   "d": {"999998": {"bot": "x", "d": "2026-08-01", "r5": 1.0}}}
        cache.store[REP.SAMPLE_KEY] = samples

        n = REP.update_samples("US", data, TODAY)
        sm = cache.store[REP.SAMPLE_KEY]
        p = sm["p"]
        check(set(p) == {str(s1.id), str(s2.id), str(s3.id), str(s3b.id)},
              f"대상: 체결 · 동결 이후 · 포지션 ≠ SKIPPED · 포지션 있음 ({sorted(p)})")
        r1 = p[str(s1.id)]
        check(r1["mae"] == -5.0 and r1["mfe"] == 6.0 and r1["closed"] is True and r1["fallback"] is False
              and r1["boundary_mode"] == "excl_entry_exit" and r1["pnl"] == -2.5,
              f"진입 당일 저가 50 · 청산 당일 고가 150 제외 → MAE -5 · MFE +6 ({r1})")
        r2 = p[str(s2.id)]
        check(r2["mfe"] == 10.0 and r2["mae"] == -1.0 and r2["closed"] is False and r2["pnl"] is None, f"ACTIVE: 진입 익일 ~ 최신 봉 ({r2})")
        r3 = p[str(s3.id)]
        check(r3["fallback"] is True and r3["mae"] == -3.0 and r3["mfe"] == -3.0, f"당일 청산 → 청산가 폴백 ({r3})")
        r3b = p[str(s3b.id)]
        check(r3b["fallback"] is True and r3b["mae"] == 1.0 and r3b["mfe"] == 1.0, "익일 청산(중간 봉 0개) → 청산가 폴백")
        check("999999" not in p and "999998" not in sm["d"], "SAMPLE_DAYS 120일 지난 표본 삭제")
        check(REP.SAMPLE_DAYS == 120 and any(m[0] == "put" and m[1] == REP.SAMPLE_KEY and m[2] is False and m[3] == 120 * 86400 for m in cache.mem)
              and all(m[2] is False for m in cache.mem), "use_mem=False · 표본 120일 보관")
        d6 = sm["d"].get(str(s6.id))
        after = [float(x) for x in DF["Close"][DF.index.date > date(2026, 11, 10)]]
        check(d6 and d6["r5"] == round((after[4] / 100 - 1) * 100, 2) and d6["r20"] == round((after[19] / 100 - 1) * 100, 2),
              f"CANCELLED → 신호일 뒤 5 · 20거래일 종가 ({d6})")
        check(n >= 5, f"갱신 수 {n}")

        # closed 표본은 다음 배치에서 다시 계산하지 않음 (ACTIVE 는 갱신)
        p[str(s1.id)]["mae"] = -99.0
        n2 = REP.update_samples("US", data, TODAY)
        check(cache.store[REP.SAMPLE_KEY]["p"][str(s1.id)]["mae"] == -99.0, "closed 표본 재계산 생략")
        check(REP.update_samples("KR", data, TODAY) == 0, "다른 시장 배치는 대상 아님")

        # 요약
        mm = REP.mae_mfe_summary(cache.store[REP.SAMPLE_KEY])
        ag = mm["by_bot"]["aggressive_momentum"]
        check(ag["count"] == 3 and ag["closed"] == 2 and ag["avg_mae_pct"] == round((-99.0 - 1.0 - 3.0) / 3, 2)
              and ag["avg_mfe_pct"] == round((6.0 + 10.0 - 3.0) / 3, 2), f"봇별 평균 MAE · MFE ({ag})")
        check(ag["avg_giveback_pct"] == round(((6.0 - -2.5) + (-3.0 - -3.4)) / 2, 2), f"반납폭 = MFE − 청산 수익률 (청산 건만) {ag['avg_giveback_pct']}")
        check(mm["by_bot"]["baseline_quant"]["count"] == 1 and "당일 봉 제외" in mm["basis"], "기준선 · basis 문구")

        # B3 버린 신호
        dr = REP.dropped_summary(cache.store[REP.SAMPLE_KEY], TODAY)
        check(dr["skipped_risk"]["n"] == 1 and dr["skipped_risk"]["closed"] == 1 and dr["skipped_risk"]["avg_pnl_pct"] == -3.0
              and dr["skipped_risk"]["avoided_pct"] == 100.0, f"[리스크] SKIPPED → 신호 pnl 재사용 {dr['skipped_risk']}")
        check(dr["skipped_slot"]["n"] == 1 and dr["skipped_slot"]["avg_pnl_pct"] == 2.0 and dr["skipped_slot"]["avoided_pct"] == 0.0,
              f"현금 · 슬롯 SKIPPED {dr['skipped_slot']}")
        check(dr["cancelled"]["n"] == 1 and dr["cancelled"]["avg5"] == d6["r5"] and dr["cancelled"]["avg20"] == d6["r20"]
              and dr["days"] == 120, f"CANCELLED 집계 {dr['cancelled']}")

        # 스냅샷 · postmortem 연결
        snap = REP.build_snapshot(datetime(2026, 12, 31, 8, tzinfo=REP.KST))
        check(snap["mae_mfe"]["by_bot"]["aggressive_momentum"]["count"] == 3 and snap["dropped"]["skipped_risk"]["n"] == 1,
              "build_snapshot: mae_mfe · dropped")
        pm = REP.postmortem(TODAY, days=30)
        b = pm["by_bot"].get("aggressive_momentum") or {}
        check(b.get("mae_count") == 2 and b.get("avg_mfe_pct") == round((6.0 - 3.0) / 2, 2) and "avg_giveback_pct" in b,
              f"postmortem by_bot: 이번 기간 청산 신호의 MAE · MFE · 반납폭 {b}")
    finally:
        for k, v in saved.items():
            if v is None:
                REP.D.pop(k, None)
            else:
                REP.D[k] = v
        cleanup()

print(f"\n{passed} passed, {failed} failed")


def test_all_checks_passed():
    assert failed == 0, f"{failed} checks failed (위 ✗ 출력 참고)"


if __name__ == "__main__":
    sys.exit(1 if failed else 0)
