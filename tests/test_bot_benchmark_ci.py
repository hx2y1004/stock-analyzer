"""sa-v231 B1 · B2 — 원화 · 실제비중 벤치마크 초과수익 · 블록 부트스트랩 CI · Deflated Sharpe (네트워크 · yfinance 없음).

  1) KST 날짜 정렬: KOSPI 당일(이하 최근) · S&P 500 미국 직전 거래일 · KRW=X 이하 최근 → 원화 S&P = (1+r_spx)(1+r_fx)-1
  2) 실제비중 가중 근사: 그날 보유 원가 ÷ 전일 총자산 · SKIPPED · 청산 전/후 제외 · 합 1 초과 정규화
  3) 결정론적 블록 부트스트랩(seed 20261212) · 표본 규칙 n<20 collecting / 20≤n<60 wide_ci / n≥60 정상
  4) DSR N=5/10/20 단조 감소
  5) build_benchmark(로컬 DB 'ZZBM' 시험 사용자 스냅샷) · get_snapshot 즉석 계산은 fetch_benchmark 미호출 (외부 호출 0)
실행:  python tests/test_bot_benchmark_ci.py      (저장소 루트에서 · pytest 도 가능)
"""
import os
import random
import sys
from datetime import date, datetime, timedelta
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for k in ("BOT_SCHEDULER", "SECTORMAP_SCHEDULER", "SCREENER_SCHEDULER", "TRENDS_SCHEDULER"):
    os.environ.setdefault(k, "0")
os.environ.setdefault("DISCLOSURES_ENABLED", "0")
os.environ.setdefault("FLASK_SECRET_KEY", "test-only-key")

import app as A
import bots.bot_report as REP
from models import db, AssetSnapshot, BotPosition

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
        self.mem.append(("put", key, use_mem))
        self.store[key] = payload


def bd(a, b):
    """a~b 평일 목록."""
    out, d = [], a
    while d <= b:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


# ── 1) 날짜 정렬 ────────────────────────────────────────────────────────────────
K = [(date(2026, 12, 14), 100.0), (date(2026, 12, 15), 102.0), (date(2026, 12, 16), 101.0)]
S = [(date(2026, 12, 11), 50.0), (date(2026, 12, 14), 51.0), (date(2026, 12, 15), 49.0)]   # 12/15 (미국 장) 은 KST 12/16 아침에 확정
F = [(date(2026, 12, 14), 1400.0), (date(2026, 12, 15), 1414.0)]
bm = {"^KS11": K, "^GSPC": S, "KRW=X": F}
check(REP._close_le(K, date(2026, 12, 15)) == 102.0 and REP._close_le(K, date(2026, 12, 13)) is None
      and REP._close_le(K, date(2026, 12, 20)) == 101.0, "KOSPI: d 이하 최근 (당일 우선 · 이전 없으면 None)")
check(REP._close_lt(S, date(2026, 12, 15)) == 51.0 and REP._close_lt(S, date(2026, 12, 14)) == 50.0
      and REP._close_lt(S, date(2026, 12, 11)) == 50.0, "S&P: d 미만 직전 거래일 (없으면 d 이하)")
r = REP.bm_daily(bm, date(2026, 12, 15), date(2026, 12, 14))
check(abs(r["kospi"] - 0.02) < 1e-12, f"KOSPI 당일 수익률 +2% ({r['kospi']})")
check(abs(r["spx"] - (51 / 50 - 1)) < 1e-12 and abs(r["fx"] - 0.01) < 1e-12, "S&P 12/15(KST) = 미국 12/14 vs 12/11 · 환율 +1%")
check(abs(r["spx_krw"] - ((1 + 0.02) * 1.01 - 1)) < 1e-12, f"원화 S&P = (1+r_spx)(1+r_fx)-1 ({r['spx_krw']:.6f})")
r0 = REP.bm_daily({"^KS11": K}, date(2026, 12, 15), date(2026, 12, 14))
check(r0["spx_krw"] is None and r0["spx"] is None, "S&P · 환율 자료 없으면 None")
check(REP._norm_points([{"date": "2026-12-14", "close": 1}, ("2026-12-13", "2"), {"date": "x", "close": 3},
                        {"date": "2026-12-15", "close": float("nan")}]) == [(date(2026, 12, 13), 2.0), (date(2026, 12, 14), 1.0)],
      "포인트 정리: dict · tuple · 잘못된 날짜 · NaN")

# ── 2) 실제비중 가중 근사 ─────────────────────────────────────────────────────────
dt = lambda y, m, d: datetime(y, m, d, 9, 0)
pos = [SimpleNamespace(status="OPEN", opened_at=dt(2026, 12, 14), closed_at=None, entry_price=10000, quantity=1000, entry_fx=None, currency="KRW"),
       SimpleNamespace(status="CLOSED", opened_at=dt(2026, 12, 10), closed_at=dt(2026, 12, 15), entry_price=100, quantity=100, entry_fx=1400, currency="USD"),
       SimpleNamespace(status="SKIPPED", opened_at=dt(2026, 12, 14), closed_at=None, entry_price=1e6, quantity=100, entry_fx=None, currency="KRW"),
       SimpleNamespace(status="CLOSED", opened_at=dt(2026, 12, 1), closed_at=dt(2026, 12, 12), entry_price=1e6, quantity=10, entry_fx=None, currency="KRW")]
w = REP.position_weights(pos, date(2026, 12, 15), 100_000_000)
check(abs(w[0] - 0.10) < 1e-12 and abs(w[1] - 0.14) < 1e-12, f"보유 원가 ÷ 전일 총자산: KR 10% · US 14% (SKIPPED · 이미 청산 제외) {w}")
w2 = REP.position_weights(pos, date(2026, 12, 16), 100_000_000)
check(abs(w2[0] - 0.10) < 1e-12 and w2[1] == 0.0, "청산 다음날 US 비중 0")
w3 = REP.position_weights(pos, date(2026, 12, 15), 10_000_000)
check(abs(w3[0] + w3[1] - 1.0) < 1e-12 and w3[0] < w3[1], f"합 1 초과 → 정규화 {w3}")
check(REP.position_weights(pos, date(2026, 12, 15), 0) == (0.0, 0.0), "전일 총자산 0 → 0")

# ── 3) 블록 부트스트랩 · 표본 규칙 ──────────────────────────────────────────────────
rng = random.Random(7)
xs = [rng.gauss(0.001, 0.01) for _ in range(40)]
c1, c2 = REP._block_bootstrap_ci(xs), REP._block_bootstrap_ci(xs)
check(c1 == c2 and c1[0] < REP._compound(xs) * 100 < c1[1], f"결정론적(seed 20261212) · 점추정이 CI 안 {c1}")
check(REP._block_bootstrap_ci(xs, seed=1) != c1, "seed 바꾸면 다른 CI")
check(REP.BOOT_SEED == 20261212 and REP.BLOCK_LEN == 3 and REP.BOOT_N == 1000, "상수: seed 20261212 · 블록 3일 · 1,000회")
pairs = [(x, x / 2) for x in xs]
pc = REP._block_bootstrap_ci(pairs, stat=REP._pair_diff)
check(pc and pc[0] < REP._pair_diff(pairs) < pc[1], f"쌍 통계량(누적 차이) CI {pc}")
check(REP._block_bootstrap_ci([0.01]) is None and REP._block_bootstrap_ci([]) is None, "표본 1개 이하 → None")
s19, s20, s59, s60 = (REP.sample_status(n) for n in (19, 20, 59, 60))
check(s19["status"] == "collecting" and s19["note"] == "표본 부족 (19/20거래일 · 수집 중)", "n=19 → collecting")
check(s20["status"] == "ok" and s20["wide_ci"] is True and s20["note"] == "20거래일 누적 · 신뢰구간 넓음 (참고)", "n=20 → wide_ci")
check(s59["wide_ci"] is True and s60["wide_ci"] is False, "n=59 wide · n=60 정상")

# ── 4) DSR ────────────────────────────────────────────────────────────────────
st = REP.sharpe_stats(xs)
d5, d10, d20 = (REP.deflated_sharpe(st, n) for n in (5, 10, 20))
check(None not in (d5, d10, d20) and d5 >= d10 >= d20 and 0 <= d20 <= 100, f"DSR 단조 감소 {d5} ≥ {d10} ≥ {d20}")
check(REP.sharpe_stats(xs[:19]) is None and REP.sharpe_stats([0.01] * 30) is None, "n<20 · 변동 0 → None")
check(abs(REP._ncdf(0) - 0.5) < 1e-12 and abs(REP._ncdf(1.96) - 0.975) < 1e-3, "정규 CDF (math.erf)")

# ── 5) build_benchmark · get_snapshot (로컬 DB 시험 사용자) ───────────────────────────
UA, UB = 990231, 990232
days = bd(date(2026, 12, 14), date(2027, 1, 15))[:24]           # 24 거래일 → wide_ci
bm_series = {"^KS11": [{"date": d.isoformat(), "close": 100 + i} for i, d in enumerate(bd(date(2026, 12, 1), date(2027, 1, 20)))],
             "^GSPC": [{"date": d.isoformat(), "close": 50 + i * 0.3} for i, d in enumerate(bd(date(2026, 12, 1), date(2027, 1, 20)))],
             "KRW=X": [{"date": d.isoformat(), "close": 1400 + i} for i, d in enumerate(bd(date(2026, 12, 1), date(2027, 1, 20)))]}
calls = []


def fake_fetch(sym, lookback_days=400):
    calls.append((sym, lookback_days))
    return bm_series[sym]


saved = {k: REP.D.get(k) for k in ("ai_cache", "fetch_benchmark", "bot_users", "scope", "freeze_start_date")}
with A.app.app_context():
    def cleanup():
        AssetSnapshot.query.filter(AssetSnapshot.user_id.in_([UA, UB])).delete(synchronize_session=False)
        BotPosition.query.filter(BotPosition.ticker.like("ZZBM%")).delete(synchronize_session=False)
        db.session.commit()
    cleanup()
    try:
        cache = FakeCache()
        REP.D.update({"ai_cache": cache, "fetch_benchmark": fake_fetch, "freeze_start_date": "2026-12-12",
                      "bot_users": lambda: {"aggressive_momentum": SimpleNamespace(id=UA), "baseline_quant": SimpleNamespace(id=UB)},
                      "scope": lambda m, q: (q.filter(m.user_id.in_([UA, UB])) if hasattr(m, "user_id") else q.filter(m.id < 0))})
        va = vb = 100_000_000.0
        db.session.add(AssetSnapshot(user_id=UA, date=date(2026, 12, 11), total_assets_krw=va, cash_krw=va, positions_value_krw=0))
        db.session.add(AssetSnapshot(user_id=UB, date=date(2026, 12, 11), total_assets_krw=vb, cash_krw=vb, positions_value_krw=0))
        db.session.add(AssetSnapshot(user_id=UA, date=date(2026, 12, 10), total_assets_krw=50.0, cash_krw=50, positions_value_krw=0))
        rr = random.Random(3)
        for d in days:
            va *= 1 + rr.gauss(0.002, 0.01)
            vb *= 1 + rr.gauss(0.001, 0.01)
            db.session.add(AssetSnapshot(user_id=UA, date=d, total_assets_krw=va, cash_krw=0, positions_value_krw=va))
            db.session.add(AssetSnapshot(user_id=UB, date=d, total_assets_krw=vb, cash_krw=0, positions_value_krw=vb))
        db.session.add(BotPosition(signal_id=99023101, strategy_key="aggressive_momentum", user_id=UA, ticker="ZZBM1", currency="KRW",
                                   quantity=1000, entry_price=50000, status="OPEN", opened_at=datetime(2026, 12, 14, 9)))
        db.session.commit()

        b = REP.build_benchmark(date(2027, 1, 31), allow_fetch=False)
        check(calls == [] and b["bm_available"] == {"^KS11": False, "^GSPC": False, "KRW=X": False},
              "allow_fetch=False → fetch_benchmark 미호출 · 캐시 없으면 벤치 없음")
        ag = b["bots"]["aggressive_momentum"]
        check(ag["n"] == 24 and ag["wide_ci"] is True and ag["excess"]["kospi"] is None, f"벤치 없어도 봇 수익률 집계 (n={ag['n']})")
        b = REP.build_benchmark(date(2027, 1, 31), allow_fetch=True)
        check(sorted(c[0] for c in calls) == sorted(REP.BM_SYMBOLS) and all(c[1] == 400 for c in calls),
              "allow_fetch=True → ^KS11 · ^GSPC · KRW=X 400일 1회씩")
        check(("put", REP.BM_KEY, False) in cache.mem and all(m[2] is False for m in cache.mem), "bot_bm_history 저장 · 모든 캐시 use_mem=False")
        ag, bq = b["bots"]["aggressive_momentum"], b["bots"]["baseline_quant"]
        exp_cum = round((va / 100_000_000 - 1) * 100, 2)
        check(ag["cum_ret_pct"] == exp_cum, f"누적 수익률 = 기준(12/11 스냅샷) 대비 ({ag['cum_ret_pct']} vs {exp_cum}) · 12/10 이상값 무시")
        check(all(ag["excess"][k] is not None and ag["bm_cum"][k] is not None for k in ("weighted", "kospi", "spx_krw")),
              "벤치마크 3종 누적 · 초과수익")
        check(abs(ag["excess"]["kospi"] - (ag["cum_ret_pct"] - ag["bm_cum"]["kospi"])) < 0.02, "초과수익 ≈ 봇 누적 − 벤치 누적")
        check(ag["ci_95"] == ag["ci_95_by"]["weighted"] and ag["ci_95"][0] <= ag["excess"]["weighted"] <= ag["ci_95"][1],
              f"weighted 초과수익 CI 가 점추정 포함 {ag['ci_95']} ∋ {ag['excess']['weighted']}")
        check(ag["avg_w_kr"] > 0 and ag["avg_w_us"] == 0 and bq["avg_w_kr"] == 0, f"실제비중: 공격형 KR 보유 반영 (평균 {ag['avg_w_kr']}%) · 기준선 현금")
        check(bq["excess"]["weighted"] == bq["cum_ret_pct"], "보유 없는 봇의 실제비중 벤치 = 0% (현금)")
        check(set(ag["dsr_prob"]) == {"5", "10", "20"} and ag["dsr_note"] == "참고", "DSR 3구간 · 60거래일 미만 참고")
        dp = [ag["dsr_prob"][k] for k in ("5", "10", "20")]
        check(None not in dp and dp[0] >= dp[1] >= dp[2], f"봇 DSR 단조 {dp}")
        p = b["paired"]
        check(p["n"] == 24 and p["wide_ci"] is True and p["paired_ci_95"] and p["paired_ci_95"][0] <= p["paired_diff_pct"] <= p["paired_ci_95"][1],
              f"AI vs 기준선 Δr 누적 {p['paired_diff_pct']} · CI {p['paired_ci_95']}")
        check(b["bots"]["intraday_scalp"]["status"] == "collecting" and b["weighted_is_approx"] is True, "계좌 없는 봇 collecting · weighted_is_approx")
        b2 = REP.build_benchmark(date(2027, 1, 31), allow_fetch=True)
        check(b2["bots"]["aggressive_momentum"]["ci_95"] == ag["ci_95"], "같은 입력 → 같은 CI (결정론)")

        # 조회 실패 → 기존 캐시 유지
        n_calls = len(calls)
        REP.D["fetch_benchmark"] = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down"))
        b3 = REP.build_benchmark(date(2027, 1, 31), allow_fetch=True)
        check(b3["bm_available"]["^KS11"] and b3["bots"]["aggressive_momentum"]["excess"] == ag["excess"], "조회 실패 → 캐시 폴백")

        # get_snapshot 즉석 계산: 외부 호출 0
        REP.D["fetch_benchmark"] = fake_fetch
        cache.store.pop(REP.SNAP_KEY, None)
        snap = REP.get_snapshot()
        check(len(calls) == n_calls, "get_snapshot 즉석 계산 → fetch_benchmark 미호출 (외부 호출 0)")
        check(snap and snap.get("benchmark") and snap["benchmark"]["bm_available"]["^KS11"]
              and "mae_mfe" in snap and "dropped" in snap and "approval" in snap and "gap_guard" in snap,
              "스냅샷: benchmark(캐시 사용) · mae_mfe · dropped + 기존 ROI 키 유지")
        check(REP.get_snapshot() is snap or REP.get_snapshot() == snap, "저장된 스냅샷 재사용")
        REP.on_batch("US", {"ZZBMX": None}, now=datetime(2027, 1, 31, 7, tzinfo=REP.KST))
        check(len(calls) > n_calls, "on_batch(장 마감 배치) 에서만 지수 · 환율 조회")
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
