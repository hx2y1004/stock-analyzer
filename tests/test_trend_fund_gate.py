"""📈 중장기 추세 펀더멘털 45점 안전망 — 봇 · 스크리너 '55일 돌파' 프리셋 · 종목 상세 단위 테스트 (네트워크 없음).

  1) 순수 함수: 점수 출처(배치 펀더멘탈 → 스냅샷) · 45점 판정(None 통과) · 우선순위 정렬 · 종목 상세 tl_fund_ok / entry_ready
  2) 봇 배치: 45점 미만 부실주 제외 · 점수 없는 종목 통과 · 같은 날 펀더멘털 높은 순 · 펀더멘탈/AI/외부 호출 0
  3) 스크리너 trend_long 프리셋: 돌파 완료(종가 ≥ 55일 고가 · 거래량 1.2배) · 돌파 임박(-3%~0% · 20일 저점 위) ·
     45점 미만 제외 · 점수 없으면 뒤로 · 정렬(돌파 → 근접도 → 펀더멘털) · 근거 배지 값 · donchian_fields = 봇 trend_feats
  4) /api/ai-bots/overview 규칙 문구 · 종목 상세 trend_long_plan 재무 주의 분기
로컬 DB 에 'ZZF' 시험 신호 · 스냅샷을 넣으면 끝나고 지운다.
실행:  python tests/test_trend_fund_gate.py      (저장소 루트에서 · pytest 도 가능)
"""
import os
import socket
import sys
from datetime import date, datetime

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
import screening.screener as SC
from analysis import ai_analysis as AA

# ── 1) 순수 함수 ────────────────────────────────────────────────────────────────
check(BE.TREND_FUND_MIN == 45 == SC.TL_FUND_MIN == AA.TL_FUND_MIN, "안전망 기준 45점 — 봇 · 스크리너 · 종목 상세 같은 값")
check(BE.trend_fund_score(62.34, 40) == (62.3, "batch") and BE.trend_fund_score(None, 51) == (51.0, "snapshot")
      and BE.trend_fund_score(None, None) == (None, None), "점수 출처: 배치 펀더멘탈 우선 → 스크리너 스냅샷 → 없음")
check(BE.trend_fund_gate(45) is True and BE.trend_fund_gate(44.9) is False and BE.trend_fund_gate(None) is None,
      "45점 이상 통과 · 미만 제외 · 점수 없음은 None(통과, 거래대금 필터로 방어)")
order = sorted([("c", None, 80), ("a", 72.0, 60), ("d", 55.0, 90), ("e", 72.0, 70)], key=lambda z: BE.trend_priority(z[1], z[2]))
check([z[0] for z in order] == ["e", "a", "d", "c"], f"우선순위: 펀더멘털 높은 순 · 같으면 신뢰도 · 점수 없는 종목은 뒤 → {[z[0] for z in order]}")
check(AA.tl_fund_ok(45) is True and AA.tl_fund_ok(44.6) is False and AA.tl_fund_ok(None) is None, "종목 상세 tl_fund_ok 같은 판정")
p_ok = AA.trend_long_plan(111, 110, 90, 1.5, True, fund_score=72)
p_bad = AA.trend_long_plan(111, 110, 90, 1.5, True, fund_score=38.04)
p_na = AA.trend_long_plan(111, 110, 90, 1.5, True)
check(p_ok["entry_ready"] and p_ok["fund_ok"] is True and p_ok["fund_score"] == 72.0, "돌파 + 거래량 + 지수 + 펀더멘털 72 → 진입 조건 충족")
check(p_bad["signal_state"] == "breakout" and p_bad["entry_ready"] is False and p_bad["fund_ok"] is False and p_bad["fund_score"] == 38.0,
      "55일 돌파여도 펀더멘털 38점(45 미만) → entry_ready False (화면: '55일 돌파 · 재무 주의')")
check(p_na["entry_ready"] is True and p_na["fund_ok"] is None and p_na["fund_min"] == 45, "펀더멘털 자료 없음 → 봇과 같이 통과")
r = {"trend_long_plan": p_bad}
AA.apply_live_price(r, 112.0)
check(r["trend_long_plan"]["fund_score"] == 38.0 and r["trend_long_plan"]["entry_ready"] is False, "실시간가 재계산에도 펀더멘털 판정 유지")
check(A.tl_entry_ready("breakout", True, True, False) is False and A.tl_entry_ready("breakout", True, True, None) is True,
      "/api/analyze 지수 필터 반영 때도 같은 진입 판정(tl_entry_ready)")
c = np.r_[np.linspace(100, 120, 99), 125.0]
dfi = pd.DataFrame({"Open": c, "High": c * 1.01, "Low": c * 0.99, "Close": c, "Volume": np.full(100, 1e6)},
                   index=pd.bdate_range("2026-01-01", periods=100))
dcf = SC.donchian_fields(dfi)
tf = BE.trend_feats(dfi)
check(abs(dcf["dc55_high"] - tf["high55_prev"]) < 1e-9 and abs(dcf["dc20_low"] - tf["low20_prev"]) < 1e-9 and dcf["dc_close"] == 125.0,
      f"스냅샷 donchian_fields = 봇 trend_feats (마지막 봉 제외) · dc_close = 마지막 종가 → {dcf}")
check(SC.donchian_fields(dfi.iloc[:40]) == {"dc55_high": None, "dc20_low": None, "dc_close": None}, "봉 56개 미만 → None")
check(all(k in SC.tech_fields({"close": 125.0}, dfi) for k in ("dc55_high", "dc20_low", "dc_close")),
      "봇 배치 → 스크리너 기술 지표 반영(tech_fields)에 dc 3필드 포함 (추가 호출 0)")

# ── 2) 봇 배치 ──────────────────────────────────────────────────────────────────
AS_OF = date(2026, 11, 19)


def make_df(n=120):
    cc = np.r_[np.linspace(90, 100, n - 1), 106.0]
    v = np.r_[np.full(n - 1, 1e6), 2e6]
    return pd.DataFrame({"Open": cc * 0.995, "High": np.r_[cc[:-1] * 1.01, cc[-1] * 1.005], "Low": cc * 0.99, "Close": cc, "Volume": v},
                        index=pd.bdate_range(end=AS_OF, periods=n))


# 5종목 모두 55일 돌파 + 거래량 2배. 스냅샷 펀더멘털: 72 · 38(부실) · 없음 · 55 · 60 → 하루 신규 3건이면 72 · 60 · 55
FS = {"ZZFA": 72.0, "ZZFB": 38.0, "ZZFD": 55.0, "ZZFE": 60.0}
tickers = ["ZZFA", "ZZFB", "ZZFC", "ZZFD", "ZZFE"]
data = {t: make_df() for t in tickers}
calls = {"ai": 0, "fund": 0, "snap": []}
S = A.AiSignal
saved = {k: getattr(BE, k) for k in ("fundamentals", "_news_for", "_drop_unfinished_bar", "universe", "_budget_add", "_budget_used", "_ai_pace")}
saved_d = {k: BE.D.get(k) for k in ("ai_json", "macro_ctx", "snapshot_earnings", "snapshot_fund", "earnings_peek", "recent_disclosures",
                                     "on_features", "sync", "snapshot", "notify", "day_change", "split_market", "drop_decision",
                                     "roi_batch", "leading", "bull")}
saved_sleep = BE.time.sleep
saved_rows = []
run_key = f"bot_run:US:{AS_OF}"
with A.app.app_context():
    had_run = A.AiCache.query.filter_by(cache_key=run_key).first() is not None
    S.query.filter(S.ticker.like("ZZF%")).delete(synchronize_session=False)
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
                    snapshot_earnings=lambda ts: {},
                    snapshot_fund=lambda ts: (calls["snap"].append(sorted(ts)), {t: FS[t] for t in ts if t in FS})[1],
                    earnings_peek=lambda t: None, recent_disclosures=lambda t: [],
                    on_features=None, sync=lambda px: {}, snapshot=lambda px: None, notify=lambda a, b: 0, day_change=lambda k, px: 0.0,
                    split_market=None, drop_decision=None, roi_batch=None, leading=lambda m, force=False: [], bull=lambda m, vix=None: {})
        with NoNetwork() as nn:
            res = BE.run_market("US", tickers=tickers, data=data, vix=15.0, index_above=True)
        sigs = S.query.filter(S.ticker.like("ZZF%"), S.strategy_key == "trend_long").order_by(S.id).all()
        got = [x.ticker for x in sigs]
        rej = res["rejected"].get("trend_long", [])
        check(nn.calls == [] and calls["ai"] == 0 and calls["fund"] == 0,
              f"배치: 외부 호출 0 · AI {calls['ai']}회 · 펀더멘탈 조회 {calls['fund']}회 (스냅샷 DB 값만)")
        check(calls["snap"] == [sorted(tickers)], f"스냅샷 펀더멘털은 중장기 후보만 1번 조회 → {calls['snap']}")
        check(any(z["ticker"] == "ZZFB" and "부실주 안전망" in z["why"] and "38" in z["why"] for z in rej),
              f"펀더멘털 38 < 45 → 신규 진입 제외 사유 기록 {[z for z in rej if z['ticker'] == 'ZZFB']}")
        check(got == ["ZZFA", "ZZFE", "ZZFD"], f"하루 신규 3건: 펀더멘털 높은 순 72 · 60 · 55 (점수 없는 ZZFC 는 뒤로 밀림) → {got}")
        check("ZZFB" not in got and any("하루 신규" in z["why"] for z in rej), "부실주 미진입 · 점수 없는 종목은 슬롯 부족으로 보류")
        sa = sigs[0] if sigs else None
        check(sa is not None and "펀더멘털 72점" in (sa.reason or ""), f"신호 한 줄에 펀더멘털 표시: {sa.reason if sa else ''}")
        import json as _json
        ev = _json.loads(sa.evidence_json) if sa else {}
        check(ev.get("features", {}).get("trend_fund") == 72.0 and ev.get("features", {}).get("trend_fund_src") == "snapshot",
              "근거(evidence)에 trend_fund · 출처 snapshot")
        check(all(res["candidates"].get(k, 0) == 0 for k in ("aggressive_momentum", "balanced_swing", "conservative_value", "baseline_quant")),
              f"기존 4개 봇 후보 영향 없음 {res['candidates']}")
        # 점수 없는 종목만 있으면 통과 (최소 거래대금 필터로만 방어)
        S.query.filter(S.ticker.like("ZZF%")).delete(synchronize_session=False)
        A.db.session.commit()
        BE.universe = lambda m: [("ZZFC", "ZZFC")]
        res2 = BE.run_market("US", tickers=["ZZFC"], data={"ZZFC": data["ZZFC"]}, vix=15.0, index_above=True)
        s2 = [x.ticker for x in S.query.filter(S.ticker.like("ZZF%"), S.strategy_key == "trend_long").all()]
        check(s2 == ["ZZFC"] and "펀더멘털 자료 없음" in (S.query.filter_by(ticker="ZZFC").first().reason or ""),
              f"펀더멘털 점수 없음 → 진입 허용 · 사유에 '자료 없음' → {s2}")
    finally:
        for k, v in saved.items():
            setattr(BE, k, v)
        BE.D.update(saved_d)
        BE.time.sleep = saved_sleep
        A.db.session.rollback()
        S.query.filter(S.ticker.like("ZZF%")).delete(synchronize_session=False)
        if not had_run:
            A.AiCache.query.filter_by(cache_key=run_key).delete(synchronize_session=False)
        A.db.session.commit()

    p = BE.load_strategies()
    tl = next(s for s in p if s["key"] == "trend_long")
    base = {s["key"]: s["params"] for s in p if s["key"] != "trend_long"}
    check(tl["params"]["entry"].get("fund_min") == 45, "trend_long 파라미터 entry.fund_min = 45 (기존 DB 행에도 새 키만 채움)")
    check(all("fund_min" not in (v.get("entry") or {}) or k != "aggressive_momentum" for k, v in base.items()),
          "기존 봇 파라미터에 trend 안전망 키 추가 없음")

    with A.app.test_client() as cl:
        ov = cl.get("/api/ai-bots/overview").get_json() or {}
    t5 = next((b for b in ov.get("bots", []) if b["key"] == "trend_long"), {})
    check("펀더멘털 45점↑ 안전망 (부실주 제외 · 우량주 우선)" in t5.get("summary", {}).get("rule", "")
          and "45점 미만 제외" in t5.get("summary", {}).get("guard", ""), f"/ai-bots 규칙 문구: {t5.get('summary', {}).get('rule')}")
    for b in ov.get("bots", []):
        if b["key"] != "trend_long":
            check("안전망" not in (b.get("summary") or {}).get("rule", ""), f"{b['key']} 규칙 문구 그대로")

# ── 3) 스크리너 trend_long 프리셋 ────────────────────────────────────────────────────
M = A.ScreenerSnapshot
#        ticker   dc_close dc55   dc20   vol   fund   → 기대
ROWS = [("ZZFS1", 106.0, 100.0, 90.0, 2.0, 70.0),    # 돌파 · 70
        ("ZZFS2", 104.0, 100.0, 90.0, 1.5, 40.0),    # 돌파지만 40 → 제외
        ("ZZFS3", 101.0, 100.0, 90.0, 1.1, 80.0),    # 종가 ≥ 고가지만 거래량 1.1 → 돌파 아님 · 임박도 아님 → 제외
        ("ZZFS4", 98.5, 100.0, 90.0, 0.8, 50.0),     # 임박 -1.5% · 50
        ("ZZFS5", 99.2, 100.0, 90.0, 0.8, None),     # 임박 -0.8% · 점수 없음 → 임박 그룹 맨 뒤
        ("ZZFS6", 97.5, 100.0, 98.0, 0.8, 90.0),     # 임박 범위지만 종가 ≤ 20일 저점 → 제외
        ("ZZFS7", 95.0, 100.0, 90.0, 2.0, 90.0),     # -5% → 제외
        ("ZZFS8", 98.8, 100.0, 90.0, 0.9, 65.0),     # 임박 -1.2% · 65 (-1.5% 와 같은 1% 구간 → 펀더멘털 순)
        ("ZZFS9", 110.0, 100.0, 90.0, 1.3, 45.0)]    # 돌파 · 45 (경계 통과)
with A.app.app_context():
    M.query.filter(M.ticker.like("ZZFS%")).delete(synchronize_session=False)
    A.db.session.commit()
    try:
        for t, cl_, h, lo, vr, fs in ROWS:
            A.db.session.add(M(ticker=t, name=t, market="US", price=cl_, change_pct=0.5, market_cap=1e9, volume_ratio=vr,
                               fundamental_score=fs, dc55_high=h, dc20_low=lo, dc_close=cl_, updated_at=datetime.utcnow()))
        A.db.session.commit()
        out = SC.query({"preset": "trend_long", "market": "US", "limit": 200})
        items = [x for x in out["items"] if x["ticker"].startswith("ZZFS")]
        got = [x["ticker"] for x in items]
        check(set(got) == {"ZZFS1", "ZZFS9", "ZZFS4", "ZZFS5", "ZZFS8"},
              f"포함: 돌파(거래량 1.2↑) · 임박(-3%~0% · 20일 저점 위) · 45점 이상 또는 점수 없음 → {sorted(got)}")
        check(got[:2] == ["ZZFS1", "ZZFS9"] or got[:2] == ["ZZFS9", "ZZFS1"], f"돌파 완료가 먼저 → {got}")
        check(got.index("ZZFS5") == len(got) - 1, f"점수 없는 종목은 같은 그룹 맨 뒤 → {got}")
        check(got.index("ZZFS8") < got.index("ZZFS4"), "같은 근접 구간(1~2%)이면 펀더멘털 높은 순 (65 > 50)")
        d1 = next(x for x in items if x["ticker"] == "ZZFS1")["dc"]
        d4 = next(x for x in items if x["ticker"] == "ZZFS4")["dc"]
        check(d1["state"] == "breakout" and d1["dist_high55_pct"] == 6.0 and d1["dist_low20_pct"] == round((90 / 106 - 1) * 100, 2),
              f"근거 배지 값: 55일 돌파 · 20일 저점 거리 {d1}")
        check(d4["state"] == "near" and d4["dist_high55_pct"] == -1.5, f"근거 배지 값: 돌파 임박 (-1.5%) {d4}")
        check(out["preset"]["badges"] == "trend" and out["preset"]["name"] == "55일 돌파" and out["preset"]["emoji"] == "📈",
              "프리셋 메타: 📈 55일 돌파 · 근거 배지 종류 trend")
        with A.app.test_client() as cl:
            meta = cl.get("/api/screener/meta").get_json()
            j = cl.get("/api/screener?preset=trend_long&market=US&limit=200").get_json()
        check(len(meta["presets"]) >= 9 and meta["presets"][8]["key"] == "trend_long", f"9번째 프리셋 55일 돌파 (전체 {len(meta['presets'])}개)")
        check([x["ticker"] for x in j["items"] if x["ticker"].startswith("ZZFS")] == got, "/api/screener 같은 결과")
    finally:
        A.db.session.rollback()
        M.query.filter(M.ticker.like("ZZFS%")).delete(synchronize_session=False)
        A.db.session.commit()

print(f"\n{passed} passed, {failed} failed")
print("ALL PASS" if not failed else "SOME FAILED")


def test_all_checks_passed():
    """pytest 용: 위 검사는 import 때 실행된다. 하나라도 실패하면 여기서 실패."""
    assert failed == 0, f"{failed} checks failed (위 ✗ 출력 참고)"


if __name__ == "__main__":
    sys.exit(1 if failed else 0)
