"""주도 섹터 Top 2 · 강세장 Risk-Off 완화 (market_regime) — AI 봇 3종 · 종목 상세 공용 기준 단위 테스트 (네트워크 없음).

다루는 것
  1) 시장별(KR/US) 주도 섹터 Top 2 동적 선정 — 지주·기타 제외 · 3종목 미만 제외 · 시총 가중 · 20일 → 5일 → 당일 기준 폴백
  2) +6점 가산(상한 100) · 20일선 눌림목 통과/탈락 · 배치 통합(균형형·안정형만 눌림목, 기준선 정량은 보정 0)
  3) bull_override: 지수 > MA20 · 5거래일 > 0 · VIX < 28 → 완화 / 20일선 이탈 · VIX ≥ 28 · 자료 없음 → 엄격 유지
  4) AI 봇 완화값(공격 85→78 · 극단 -6만 보류, 균형 82/75→78/70, 현금 버퍼 -10%p) · combine_scores 음수 감점 절반 · 라벨
  5) 기준선 정량(baseline_quant) 미변경
실행:  python tests/test_leading_sector_and_bull_override.py      (저장소 루트에서 · pytest 도 가능)
"""
import os
import socket
import sys
from datetime import date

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


import app as A
import bots.bot_engine as BE
import bots.bot_risk as R
import market.market_regime as MR
from analysis import ai_analysis as AA

# ── 1) 주도 섹터 Top 2 (순수 계산) ────────────────────────────────────────────────
def row(t, sec, r20=None, r5=None, chg=None, cap=1e12):
    return {"ticker": t, "sector": sec, "ret20": r20, "ret5": r5, "change_pct": chg, "market_cap": cap}


kr = ([row(f"S{i}", "semi", 12 + i, cap=100e12 if i == 0 else 1e12) for i in range(3)]         # 반도체 3종목 ≈ +12%
      + [row(f"A{i}", "auto", 5, cap=1e12) for i in range(4)]                                  # 자동차 +5%
      + [row(f"B{i}", "bio", 3) for i in range(5)]                                             # 바이오 +3%
      + [row(f"E{i}", "etc", 40) for i in range(6)]                                            # 지주·기타 +40% → 제외
      + [row(f"D{i}", "defense", 30) for i in range(2)])                                       # 방산 2종목 → 3종목 미만 제외
top = MR.leading_sectors(kr, "KR")
check([z["sector"] for z in top] == ["semi", "auto"] and [z["rank"] for z in top] == [1, 2],
      f"KR Top 2 = 반도체 · 자동차 (지주·기타 +40% · 2종목 방산 +30% 제외) → {[(z['name'], z['ret_pct']) for z in top]}")
check(top[0]["name"] == "반도체" and top[0]["basis"] == "20일" and top[0]["count"] == 3, "섹터 이름 · 기준(20일) · 종목 수")
check(top[0]["ret_pct"] == 13.0, f"유효 시총 5종목↓ → 동일 가중 (12+13+14)/3 = 13.0, 초대형주(100조) 독식 없음 ({top[0]['ret_pct']})")

us = ([row(f"U{i}", "energy", r20=None, r5=6) for i in range(3)] + [row(f"V{i}", "tech", r20=None, r5=2) for i in range(4)]
      + [row(f"W{i}", "utilities", r20=None, r5=-1) for i in range(3)] + [row("X0", "health", r20=50, r5=1)])
tu = MR.leading_sectors(us, "US")
check([z["sector"] for z in tu] == ["energy", "tech"] and tu[0]["basis"] == "5일",
      f"US 는 독립 계산 · 20일 값이 절반 미만이면 5일 기준 → {[(z['name'], z['ret_pct'], z['basis']) for z in tu]}")
only_chg = [row(f"C{i}", "semi", chg=1.5) for i in range(3)] + [row(f"F{i}", "finance", chg=-0.5) for i in range(3)]
check(MR.leading_sectors(only_chg, "KR")[0]["basis"] == "당일", "20 · 5일 값이 없으면 당일 등락률 기준")
check(MR.leading_sectors([row("E1", "etc", 10)] * 5, "KR") == [] and MR.leading_sectors([], "US") == [], "후보 없음 → 빈 목록")
check(top[0]["adv_ratio"] == 100.0 and top[1]["adv_ratio"] == 100.0, "반환 항목에 adv_ratio(기준 수익률 플러스 종목 비율 %)")
check(MR.leading_sectors([row(f"N{i}", "semi", -1 - i) for i in range(4)] + [row(f"M{i}", "auto", 0) for i in range(3)], "KR") == [],
      "약세장(전 섹터 수익률 ≤ 0) → [] (AI 봇 주도 섹터 +6 · 눌림목도 적용 안 됨)")
skew = [row("BIG", "semi", 40, cap=300e12)] + [row(f"q{i}", "semi", -3) for i in range(3)] + [row(f"A{i}", "auto", 2) for i in range(3)]
check([z["sector"] for z in MR.leading_sectors(skew, "KR")] == ["auto"], "초대형주 1개 쏠림(상승 비율 25%) 섹터 제외 → 확산된 자동차만")
check(MR.sector_of("005930.KS") == ("KR", "semi") and MR.sector_of("NVDA") == ("US", "semi"), "sector_universe.json 매핑")
check(MR.leading_line("KR", top[0]) == "현재 KR 시장 주도 섹터 1위(반도체 · +13.0%)", f"프롬프트 1줄: {MR.leading_line('KR', top[0])}")

# ── 2) +6점 · 20일선 눌림목 ────────────────────────────────────────────────────────
li = top[0]
check(MR.bonus_score(70, li) == 76 and MR.bonus_score(97, li) == 100 and MR.bonus_score(70, None) == 70, "주도 섹터 +6 (상한 100) · 비주도 0")
base_x = dict(close=101.0, ma20=100.0, ma60=95.0, rsi=50.0)
check(MR.pullback_ok(base_x, li)[0], "종가 > MA60 · MA20 +1% · RSI 50 → 눌림목 통과")
for name, kw in (("MA20 +3.5%", dict(close=103.5)), ("MA20 -2.5%", dict(close=97.5)), ("RSI 60", dict(rsi=60.0)),
                 ("RSI 38", dict(rsi=38.0)), ("종가 ≤ MA60", dict(ma60=102.0))):
    check(not MR.pullback_ok(dict(base_x, **kw), li)[0], f"눌림목 탈락: {name}")
check(not MR.pullback_ok(base_x, None)[0], "주도 섹터가 아니면 눌림목 심사 안 함")
check(MR.pullback_ok(dict(base_x, close=98.0), li)[0] and MR.pullback_ok(dict(base_x, close=103.0), li)[0], "경계값 -2% · +3% 포함")

# ── 3) bull_override ──────────────────────────────────────────────────────────────
up = MR.index_stats(list(np.linspace(100, 110, 30)))
check(up and up["close"] > up["ma20"] and up["ret5"] > 0, f"index_stats: 상승 지수 MA20 {up['ma20']:.2f} · 5일 {up['ret5']:+.2f}%")
check(MR.index_stats([100] * 20) is None, "21개 미만이면 판정 자료 없음")
b = MR.bull_override(up, 18.0, "KR")
check(b["on"] and b["label"] == "경계 · 지수 강세" and "KOSPI" in b["reason"], f"KOSPI 20일선 위 · 5일 상승 · VIX 18 → 완화 ({b['reason']})")
down = MR.index_stats(list(np.linspace(110, 100, 30)))
check(not MR.bull_override(down, 18.0, "US")["on"], "지수 20일선 아래 → 엄격 유지")
check(not MR.bull_override(up, 28.0, "US")["on"] and not MR.bull_override(up, 35.0, "US")["on"], "VIX ≥ 28 → 엄격 유지")
check(not MR.bull_override(dict(up, ret5=-0.1), 15.0, "US")["on"], "5거래일 수익률 ≤ 0 → 엄격 유지")
check(not MR.bull_override(None, 15.0, "KR")["on"] and not MR.bull_override(up, None, "KR")["on"], "지수 · VIX 자료 없음 → 엄격 유지")

saved_mr = dict(MR.D)
try:
    MR.reset_cache()
    MR.D.update(index_trend=lambda m: dict(up, source="test"), vix=lambda: 20.0)
    with NoNetwork() as nn:
        g = MR.get_bull("US", force=True)
    check(g["on"] and nn.calls == [], "get_bull: 주입된 캐시 공급자만 사용 · 네트워크 0건")
    MR.D.update(vix=lambda: 31.0)
    check(MR.get_bull("US")["on"], "10분 메모리 캐시 (같은 시장 재호출은 캐시)")
    check(not MR.get_bull("US", force=True)["on"], "force=True → 다시 판정 (VIX 31 → 엄격)")
finally:
    MR.D.clear()
    MR.D.update(saved_mr)
    MR.reset_cache()

# ── 4) AI 봇 완화 · 대조군 미변경 · combine_scores ─────────────────────────────────
with A.app.app_context():
    ST = {**{s["key"]: s for s in BE.RETIRED_STRATEGIES}, **{s["key"]: s for s in BE.load_strategies()}}   # 은퇴한 안정형은 기본값으로 (파라미터 회귀 확인용)
ag, bs, cv, bq = ST["aggressive_momentum"], ST["balanced_swing"], ST["conservative_value"], ST["baseline_quant"]
ro = {"regime": "risk_off", "label": "경계", "score": -5}

q, note, block = BE.macro_adjust(ag, ro)
check(block and "-5" in block, "공격형 · 완화 없음: 국면 -5 → 신규 보류 (기존)")
q, note, block = BE.macro_adjust(ag, dict(ro, bull_override=True))
check(block is None and q["ai_conf_min"] == 75 and note is None, f"공격형 · 강세장: -5 보류 해제 · 신뢰도 기본 75 유지 ({note})")
q, note, block = BE.macro_adjust(ag, dict(ro, score=-6, bull_override=True))
check(block is not None, "공격형 · 강세장이어도 극단(-6)은 신규 보류 유지")
q, note, block = BE.macro_adjust(ag, dict(ro, score=-3))
check(block is None and q["ai_conf_min"] == 75 and note is None, "공격형 · 일반 경계 -3: 신뢰도 75 유지 (상향 없음)")
q, note, block = BE.macro_adjust(ag, dict(ro, score=-2))
check(block is None and q["ai_conf_min"] == 75 and q is ag["params"], "공격형 · 경계 -2: 파라미터 그대로 (75)")
q, note, block = BE.macro_adjust(ag, dict(ro, score=-4))
check(block is None and q["ai_conf_min"] == 75, "공격형 · 경계 -4: 아직 보류 아님 · 75")
q, _, _ = BE.macro_adjust(bs, dict(ro, score=-3))
check(q["ai_conf_min"] == 82 and q["fund_min"] == 75, "균형형 · 완화 없음: 82 / 75 (기존)")
q, _, _ = BE.macro_adjust(bs, dict(ro, score=-3, bull_override=True))
check(q["ai_conf_min"] == 78 and q["fund_min"] == 70, "균형형 · 강세장: 78 / 70")
q, _, _ = BE.macro_adjust(bs, {"regime": "neutral", "score": 0, "bull_override": True})
check(q == bs["params"], "Risk-Off 가 아니면 bull_override 가 있어도 파라미터 그대로")
q, note, block = BE.macro_adjust(bq, dict(ro, bull_override=True))
check(q is bq["params"] and note is None and block is None, "기준선 정량: 매크로 · 강세장 완화 모두 미적용")

check([R.cash_buffer(k, ST[k]["params"], "defensive", bull=True) for k in ("aggressive_momentum", "balanced_swing", "conservative_value")]
      == [None, 0.20, 0.30], "강세장 완화: 방어 현금 버퍼 공격형 없음 · 30→20 · 40→30")
check([R.cash_buffer(k, ST[k]["params"], "defensive") for k in ("aggressive_momentum", "balanced_swing", "conservative_value")]
      == [None, 0.30, 0.40], "완화 없음: 공격형 방어 버퍼 없음 · 균형 30 · 안정 40 (기존)")
check(R.cash_buffer("aggressive_momentum", ag["params"], "danger") == 0.50, "공격형 위험(danger) 단계 버퍼 50% 는 그대로")
check(R.cash_buffer("balanced_swing", bs["params"], "danger", bull=True) == 0.50, "위험(danger) 단계 버퍼 50% 는 그대로")
check(R.cash_buffer("baseline_quant", bq["params"], "defensive", bull=True) is None, "기준선 정량: 현금 버퍼 미적용 그대로")
check("macro" not in bq["params"] and "bull_override" not in str(bq["params"]), "기준선 정량 파라미터에 매크로 · 강세장 키 없음")

m = {"available": True, "score": -5, "regime": "risk_off", "label": "경계", "summary": "VIX 높음"}
c0, b0 = AA.combine_scores({"value": 50}, None, m)
c1, b1 = AA.combine_scores({"value": 50}, None, dict(m, bull_override=True, bull_reason="KOSPI 20일선 위"))
check(c0 == -5 and b0["macro"]["label"] == "경계", "종목 상세 · 완화 없음: 매크로 -5 · '경계'")
check(c1 == -3 and b1["macro"]["score"] == -3 and b1["macro"]["label"] == "경계 · 지수 강세" and b1["macro"]["raw_score"] == -5,
      f"종목 상세 · 강세장: -5 → -3 (절반 반올림) · '경계 · 지수 강세' ({b1['macro']['summary']})")
check([MR.halve_negative(v) for v in (-1, -2, -3, -4, -5, -6, 0, 3)] == [-1, -1, -2, -2, -3, -3, 0, 3], "감점 절반 규칙 (크기 기준 반올림)")
c2, b2 = AA.combine_scores({"value": 50}, None, {"available": True, "score": 3, "regime": "risk_on", "label": "우호", "bull_override": True})
check(c2 == 3 and b2["macro"]["label"] == "우호", "가점(양수)은 그대로")

# ── 5) 배치 통합: 눌림목 · +6 · 대조군 · 프롬프트 · 실행 로그 ─────────────────────────
AS_OF = date(2026, 11, 19)
tickers = ["ZZTP", "ZZTN", "ZZTK"]


def feat(**kw):
    base = dict(date=AS_OF, close=101.0, open=100.0, high=101.5, low=99.5, prev_close=100.5, ma5=100.8, ma20=100.0, ma60=95.0,
                prev_ma20=99.9, rsi=50.0, prev_rsi=49.0, macd=0.2, macd_signal=0.3, macd_hist=-0.1, prev_macd_hist=-0.12, macd_up=False,
                macd_golden=False, macd_dead=False, cloud_top=97.0, above_cloud=True, bb_pos=55.0, prev_bb_pos=52.0, atr=2.0,
                vol_ratio=1.0, low20=96.0, high60=120.0, bullish_candle=True, chg_pct=0.5, market="US")
    base.update(kw)
    return base


feats = {"ZZTP": feat(), "ZZTN": feat(),                                                         # 눌림목 모양 (P 는 주도 섹터, N 은 아님)
         "ZZTK": feat(ma5=101.0, ma20=100.5, ma60=96.0, rsi=60.0, macd_up=True, macd_golden=True, vol_ratio=1.8)}   # 균형형 돌파 · 공격형 통과


def make_df(n=120):
    idx = pd.bdate_range(end=AS_OF, periods=n)
    c = np.linspace(90, 101, n)
    return pd.DataFrame({"Open": c, "High": c * 1.01, "Low": c * 0.99, "Close": c, "Volume": np.full(n, 5e6)}, index=idx)


data = {t: make_df() for t in tickers}
lead_us = [{"rank": 1, "sector": "zz_lead", "name": "시험섹터", "ret_pct": 7.5, "count": 5, "basis": "20일"}]
seen, bonus_log, prompts = [], [], {}
saved = {k: getattr(BE, k) for k in ("compute_features", "fundamentals", "_news_for", "_drop_unfinished_bar", "universe", "_final_check")}
saved_d = {k: BE.D.get(k) for k in ("on_features", "snapshot_earnings", "earnings_peek", "recent_disclosures", "split_market", "drop_decision", "leading_themes")}
saved_bonus, saved_map = MR.combined_bonus, dict(MR._universe()[0])
saved_sleep = BE.time.sleep
with A.app.app_context():
    try:
        MR._universe()[0].update({"ZZTP": ("US", "zz_lead"), "ZZTK": ("US", "zz_lead"), "ZZTN": ("US", "zz_other")})
        BE.compute_features = lambda df, _m={id(v): k for k, v in data.items()}: dict(feats[_m[id(df)]])
        BE.fundamentals = lambda t, df: {"fund_score": 90, "factors": {}, "dcf_fair": 150, "analyst_target": 150, "earnings_date": None}
        BE._news_for = lambda t: []
        BE._drop_unfinished_bar = lambda m, dd: dd
        BE.universe = lambda m: [(t, t) for t in tickers]
        BE.time.sleep = lambda s: None
        BE._final_check = lambda st, path, x, fd, a, vix, as_of: (seen.append((st["key"], path, x["close"])), "시험 중단")[1]
        MR.combined_bonus = lambda qs, li, ti: (bonus_log.append((qs, saved_bonus(qs, li, ti))), saved_bonus(qs, li, ti))[1]
        BE.D.update(on_features=None, snapshot_earnings=lambda ts: {}, earnings_peek=lambda t: None, recent_disclosures=lambda t: [],
                    split_market=None, drop_decision=None, leading_themes=None)
        with NoNetwork() as nn:
            res = BE.run_market("US", dry_run=True, tickers=tickers, data=data, vix=18.0,
                                macro={"regime": "risk_off", "label": "경계", "score": -3, "line": "매크로 경계"},
                                leading=lead_us, bull={"on": True, "reason": "S&P 500 20일선 위", "label": "경계 · 지수 강세"})
        check(nn.calls == [], "배치(주도 섹터 · 강세장 판정 포함): 외부 네트워크 호출 0건")
        by = {}
        for k, path, _ in seen:
            by.setdefault(k, set()).add(path)
        check("leading_pullback" in by.get("balanced_swing", set()) and not by.get("conservative_value"),
              f"주도 섹터 20일선 눌림목 → 균형형 심사 후보 · 은퇴한 안정형은 신규 심사 없음 ({sorted(by.get('balanced_swing', set()))})")
        check("leading_pullback" not in by.get("baseline_quant", set()) and "leading_pullback" not in by.get("aggressive_momentum", set()),
              "기준선 정량 · 공격형은 눌림목 경로 없음")
        cands = res["candidates"]
        check(cands.get("balanced_swing") == 2 and "conservative_value" not in cands and "intraday_scalp" not in cands
              and cands.get("baseline_quant") == 1,
              f"후보 수: 균형형 2(돌파+눌림목) · 기준선 1(돌파만, ZZTN 비주도 제외) · 안정형(은퇴) · 단타(배치 밖) 없음 → {cands}")
        check(res["leading_hits"].get("baseline_quant") is None and res["leading_hits"].get("balanced_swing") == 2,
              f"+6 가산은 AI 봇만 (기준선 0) → {res['leading_hits']}")
        check(bonus_log and all(b == min(100, a + 6) for a, b in bonus_log), f"가산 내역 {bonus_log}")
        check(res["leading"] == lead_us and res["bull_override"]["on"] and res["bull_override"]["applied"],
              "실행 로그(summary)에 주도 섹터 Top 2 · 강세장 완화 적용 기록")
        check("강세장 완화" in (res["macro_adjust"].get("balanced_swing") or "") and not res["macro_adjust"].get("aggressive_momentum")
              and "baseline_quant" not in res["macro_adjust"],
              f"macro_adjust 메모: {res['macro_adjust']}")
        ctx = BE._ctx_line("US", "ZZTP", {"line": "매크로 경계", "regime": "risk_off", "bull_override": True},
                           {z["sector"]: z for z in lead_us})
        check("현재 US 시장 주도 섹터 1위(시험섹터 · +7.5%)" in ctx and "경계 · 지수 강세" in ctx, f"AI 프롬프트 컨텍스트: {ctx}")
        check(BE._ctx_line("US", "ZZTN", {"line": "", "regime": "neutral"}, {z["sector"]: z for z in lead_us}) is None,
              "비주도 · 중립이면 컨텍스트 줄 없음")
    finally:
        for k, v in saved.items():
            setattr(BE, k, v)
        BE.D.update(saved_d)
        BE.time.sleep = saved_sleep
        MR.combined_bonus = saved_bonus
        for t in tickers:
            MR._universe()[0].pop(t, None)
        MR._universe()[0].update(saved_map)
        A.db.session.rollback()

    # /ai-bots 규칙 문구
    with A.app.test_client() as c:
        ov = c.get("/api/ai-bots/overview").get_json() or {}
    sm = {b["key"]: b["summary"] for b in ov.get("bots", [])}
    check(isinstance(ov.get("intraday_status"), dict), "overview 에 intraday_status (장중 마지막 체크 요약) 필드")
    check("+6" in (sm.get("aggressive_momentum") or {}).get("lead", "") and "눌림목" in (sm.get("balanced_swing") or {}).get("lead", "")
          and "눌림목" not in (sm.get("aggressive_momentum") or {}).get("lead", ""), "봇별 전략 규칙 '주도 섹터' 줄")
    check("미적용" in (sm.get("baseline_quant") or {}).get("lead", ""), "기준선 정량 규칙: 주도 섹터 · 강세장 완화 미적용 표기")
    am = (sm.get("aggressive_momentum") or {}).get("macro", "")
    check("75 유지" in am and "-6" in am and "78" not in am and "현금 버퍼 -10%p" not in am,
          f"공격형 국면 규칙: 경계 75 유지 · 강세장이면 극단 -6 만 보류 ({am})")
    check("방어 없음" in (sm.get("aggressive_momentum") or {}).get("guard", "") and "방어 30%" in (sm.get("balanced_swing") or {}).get("guard", ""),
          "현금 버퍼 문구: 공격형 방어 없음 · 균형형 30% 그대로")
check(BE.ai_budget_limit() == 60 or os.environ.get("AI_DAILY_BUDGET"), "AI 하루 예산 기본 60 유지")

print(f"\n{passed} passed, {failed} failed")
print("ALL PASS" if not failed else "SOME FAILED")


def test_all_checks_passed():
    """pytest 용: 위 검사는 import 때 실행된다. 하나라도 실패하면 여기서 실패."""
    assert failed == 0, f"{failed} checks failed (위 ✗ 출력 참고)"


if __name__ == "__main__":
    sys.exit(1 if failed else 0)
