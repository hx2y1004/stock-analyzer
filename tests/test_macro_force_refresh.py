"""AI 봇 배치용 매크로 강제 갱신(force_refresh) · 실패 시 기존 캐시 폴백 단위 테스트.

네트워크 없이 동작한다 (가짜 fred_get / yf_get / yf.download 주입).
실행:  python tests/test_macro_force_refresh.py      (저장소 루트에서, 외부 테스트 도구 불필요)
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
# app 을 import 할 때 백그라운드 스케줄러가 돌지 않게
for k in ("BOT_SCHEDULER", "SECTORMAP_SCHEDULER", "SCREENER_SCHEDULER", "TRENDS_SCHEDULER"):
    os.environ.setdefault(k, "0")
os.environ.setdefault("DISCLOSURES_ENABLED", "0")
os.environ.setdefault("FLASK_SECRET_KEY", "test-only-key")

from datetime import date, timedelta

from analysis import macro as M

passed = failed = 0


def check(cond, msg):
    global passed, failed
    if cond:
        passed += 1
        print("✓", msg)
    else:
        failed += 1
        print("✗", msg)


def series(start, vals):
    d0 = date(2026, 9, 1)
    return [(d0 + timedelta(days=i), v) for i, v in enumerate(vals)]


def yf_ok(_symbols):
    n = 60
    return {
        "^TNX": series(0, [4.0 + i * 0.001 for i in range(n)]),
        "2YY=F": series(0, [3.9] * n),
        "HYG": series(0, [80.0] * n), "LQD": series(0, [110.0] * n),
        "HG=F": series(0, [4.5] * n), "GC=F": series(0, [3000.0 + i for i in range(n)]),
    }


def boom(*_a, **_k):
    raise ConnectionError("network down")


def reset(data=None, exp=0.0):
    M._LEAD.update(data=data, exp=exp, busy=False)


# ── 1) macro.leading_force_refresh / leading_snapshot(force_refresh=True) ─────────────────
NOW = 1_000_000.0
reset()
old = M.leading_refresh(lambda s: None, yf_ok, now=NOW)          # 기존 캐시 (6시간 유효)
check(old and M._LEAD["exp"] == NOW + M.LEADING_TTL, "기존 캐시 준비: 6시간")

calls = []
def yf_new(symbols):
    calls.append(1)
    d = yf_ok(symbols)
    d["GC=F"] = series(0, [2000.0] * 60)                          # 값이 바뀐 '최신' 자료
    return d

t1 = NOW + 3600                                                    # 캐시가 아직 유효한 시점
check(M.leading_snapshot(now=t1, background=False) is old, "평소 조회는 6시간 캐시 그대로 (네트워크 안 감)")
new = M.leading_snapshot(now=t1, force_refresh=True, fred_get=lambda s: None, yf_get=yf_new)
check(calls == [1], "force_refresh=True: 캐시가 유효해도 즉시 1회 갱신")
check(new is not old and new is M._LEAD["data"], "갱신 결과가 캐시에도 반영")
check(M._LEAD["exp"] == t1 + M.LEADING_TTL, "갱신 후 캐시 만료는 지금부터 6시간")
check(M.leading_snapshot(now=t1 + 60, background=False) is new, "이후 평소 조회는 새 캐시")

# 실패: 예외가 나도 배치는 멈추지 않고 기존 캐시로
exp_before = M._LEAD["exp"]
r = M.leading_force_refresh(boom, boom, now=t1 + 120)
check(r["ok"] is False and r["fallback"] is True and r["data"] is new, "네트워크 오류 → 예외 없이 기존 캐시 폴백")
check(r["fetched_at"] == new["fetched_at"] and r["error"], "폴백 결과에 기존 캐시 시각 · 오류 사유")
check(M._LEAD["data"] is new and M._LEAD["exp"] == exp_before, "실패해도 기존 캐시와 만료 시각 유지 (15분으로 줄이지 않음)")
check(M._LEAD_FORCE["fallback"] is True and M._LEAD_FORCE["ok"] is False, "마지막 강제 갱신 상태 기록")

# leading_refresh 자체가 예외를 올려도 안전
real = M.leading_refresh
M.leading_refresh = boom
try:
    r2 = M.leading_force_refresh(now=t1 + 180)
finally:
    M.leading_refresh = real
check(r2["fallback"] and r2["data"] is new and "ConnectionError" in (r2["error"] or ""), "갱신 함수가 예외를 올려도 폴백")

# 캐시가 아예 없을 때 실패 → None (예외 없음)
reset()
r3 = M.leading_force_refresh(boom, boom, now=NOW)
check(r3["data"] is None and r3["fallback"] and r3["fetched_at"] is None, "캐시 없음 + 실패 → None, 예외 없음")
check(M.leading_snapshot(force_refresh=True, fred_get=boom, yf_get=boom) is None, "leading_snapshot(force_refresh=True) 실패도 예외 없음")

# ── 2) app.bot_macro_context(force_refresh=True) / get_macro_snapshot 폴백 ───────────────
import pandas as pd
import app as A

app_ = A.app
reset(data=new, exp=time.time() + 3600)


def fake_download_ok(vix=30.0, tnx=4.9):
    def dl(symbols, **_k):
        idx = pd.date_range("2026-11-24", periods=5, freq="D")
        cols = {}
        for s in symbols.split():
            base = {"^VIX": vix, "^TNX": tnx, "GC=F": 3700.0, "DX-Y.NYB": 104.0}.get(s, 100.0)
            cols[(s, "Close")] = [base * 0.98, base * 0.99, base, base, base * 1.01]
        return pd.DataFrame(cols, index=idx)
    return dl


real_dl, real_lf_live, real_nj = A.yf.download, A._live_fetch, A._naver_json
A._naver_json = boom                                               # sa-v270: 네이버 분봉 조회 차단
A._live_fetch = lambda *a, **k: {}                                 # sa-v246: 실시간 지수(토스 · 네이버) 조회 차단
A._INDICES_LIVE_CACHE.update(ts=0.0, items={}, tried={})          # live 캐시 · 소스 쿨다운 초기화
A._INDICES_SRC_FAIL.clear()
try:
    with app_.app_context():
        A.db.create_all()
        # 이전 캐시: 낮은 VIX (우호적 입력) — 오래됨
        A._MARKET_OVERVIEW_CACHE.update(ts=0.0, data=None)
        A.yf.download = fake_download_ok(vix=12.0, tnx=3.5)
        A._market_overview_payload(force_refresh=True)
        prev = A._MARKET_OVERVIEW_CACHE["data"]
        check(A._overview_macro_ok(prev), "이전 시황 캐시 준비")
        A._MARKET_OVERVIEW_CACHE["ts"] = time.time() - 6 * 3600         # 6시간 전

        # 강제 갱신 성공: 높은 VIX → 새 값으로 국면 판정 + 캐시 갱신
        lead_calls = []
        real_lf = M.leading_force_refresh
        M.leading_force_refresh = lambda *a, **k: (lead_calls.append(1), real_lf(lambda s: None, yf_ok))[1]
        A.yf.download = fake_download_ok(vix=38.0, tnx=4.95)
        ctx = A.bot_macro_context("US", force_refresh=True)
        cur = A._MARKET_OVERVIEW_CACHE["data"]
        check(lead_calls == [1], "배치 강제 갱신: 선행지표 1회 갱신")
        check(cur is not prev and time.time() - A._MARKET_OVERVIEW_CACHE["ts"] < 60, "배치 강제 갱신: 시황 캐시도 새 값으로 갱신")
        vix_now = next(it["value"] for it in cur["indices"] if it["symbol"] == "^VIX")
        check(vix_now > 37, f"최신 VIX 반영 ({vix_now})")
        rf = ctx.get("refresh") or {}
        check(rf.get("forced") and rf["macro"]["ok"] and rf["leading"]["ok"], "refresh 상태: 시황 · 선행지표 모두 최신")
        check("시황 최신" in rf.get("note", "") and "선행지표 최신" in rf["note"] and "KST" in rf["note"], f"로그 1줄: {rf.get('note')}")
        check(ctx["regime"] in ("risk_on", "neutral", "risk_off") and ctx["line"].startswith("매크로"), f"국면 {ctx['label']} · {ctx['line'][:40]}")

        # 강제 갱신 실패: 다운로드 예외 + 선행지표 실패 → 기존 캐시 폴백, 예외 없음, 캐시 안 지움
        M.leading_force_refresh = lambda *a, **k: real_lf(boom, boom)
        A.yf.download = boom
        before = A._MARKET_OVERVIEW_CACHE["data"]
        ctx2 = A.bot_macro_context("US", force_refresh=True)
        rf2 = ctx2["refresh"]
        check(rf2["macro"]["fallback"] and rf2["leading"]["fallback"], "실패 → 시황 · 선행지표 모두 폴백 표시")
        check(A._MARKET_OVERVIEW_CACHE["data"] is before, "실패한 응답이 기존 시황 캐시를 덮어쓰지 않음")
        check(ctx2["regime"] == ctx["regime"] and ctx2["score"] == ctx["score"], "폴백 국면 = 기존 캐시 기준 국면")
        check("폴백(기존 캐시" in rf2["note"], f"로그 1줄: {rf2['note']}")

        # 지수는 왔지만 VIX·거시 지표가 비어 있는 응답 → 폴백 (빈 값으로 국면 판정하지 않음)
        def dl_partial(symbols, **_k):
            idx = pd.date_range("2026-11-24", periods=5, freq="D")
            return pd.DataFrame({("^GSPC", "Close"): [1, 2, 3, 4, 5]}, index=idx)
        A.yf.download = dl_partial
        st = {}
        snap = A.get_macro_snapshot(force_refresh=True, status=st)
        check(st["macro"]["fallback"] and A._MARKET_OVERVIEW_CACHE["data"] is before and snap["tnx"], "VIX·거시 빠진 응답 → 기존 캐시 값 사용")

        # 평소 경로(force 아님)는 그대로: 15분 안 캐시면 다운로드 안 함
        A._MARKET_OVERVIEW_CACHE["ts"] = time.time()
        A.yf.download = boom
        ctx3 = A.bot_macro_context("KR")
        check(ctx3["refresh"] == {"forced": False, "note": "캐시 사용"} and ctx3["regime"], "force 없음: 캐시만 사용")
        M.leading_force_refresh = real_lf
finally:
    A.yf.download, A._live_fetch, A._naver_json = real_dl, real_lf_live, real_nj
    A._INDICES_LIVE_CACHE.update(ts=0.0, items={}, tried={})
    A._INDICES_SRC_FAIL.clear()

# ── 3) bot_engine.run_market: 배치 시작 때 force_refresh=True 로 1회, 로그 기록 ─────────────
import bots.bot_engine as BE

seen, logs = [], []
real_ctx, real_log = BE.D.get("macro_ctx"), BE.log
BE.D["macro_ctx"] = lambda m, force_refresh=False: (seen.append((m, force_refresh)) or
                                                      {"regime": "risk_off", "label": "경계", "score": -3, "line": "매크로 경계",
                                                       "refresh": {"forced": force_refresh, "note": "시황 최신 11-30 06:31 KST · 선행지표 폴백(기존 캐시 11-30 00:10 KST)"}})
BE.log = lambda msg: logs.append(msg)
real_lock = BE._RUN_LOCK
try:
    with app_.app_context():
        # 데이터 없음 → 매크로 조회 전에 끝남. 매크로 단계만 보려고 시세를 직접 넘김
        idx = pd.date_range("2026-06-01", periods=260, freq="B")
        df = pd.DataFrame({"Open": 100.0, "High": 101.0, "Low": 99.0, "Close": 100.0, "Volume": 1e6}, index=idx)
        out = BE.run_market("US", dry_run=True, tickers=["AAPL"], data={"AAPL": df}, vix=20.0)
    check(seen == [("US", True)], f"배치 시작 때 force_refresh=True 로 1회 호출 {seen}")
    check(any("매크로 국면 경계(risk_off)" in l and "선행지표 폴백" in l for l in logs), "실행 로그에 국면 · 갱신 상태 1줄")
    summ = (out or {}).get("summary") or out or {}
    mac = summ.get("macro") if isinstance(summ, dict) else None
    check(mac and mac.get("refresh", {}).get("forced") is True, "배치 요약에 refresh 상태 포함")
    seen.clear()
    with app_.app_context():
        BE.run_market("US", dry_run=True, tickers=["AAPL"], data={"AAPL": df}, vix=20.0, fresh_macro=False)
    check(seen == [("US", False)], "fresh_macro=False 면 캐시 사용")
finally:
    BE.D["macro_ctx"], BE.log = real_ctx, real_log

print(f"\n{passed} passed, {failed} failed")
print("ALL PASS" if not failed else "SOME FAILED")


def test_all_checks_passed():
    """pytest 용: 위 검사는 import 때 실행된다. 하나라도 실패하면 여기서 실패."""
    assert failed == 0, f"{failed} checks failed (위 ✗ 출력 참고)"


if __name__ == "__main__":
    sys.exit(1 if failed else 0)
