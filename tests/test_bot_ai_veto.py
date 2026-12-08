"""v2 공격형 모멘텀 (AI) — AI Veto 필터 + 촉매 차등 비중 단위 테스트 (sa-v193, 네트워크 없음).

  1) 프롬프트 입력: RSI · BB위치 · MA5>MA20 · 구름대위 · DCF적정가 · 애널리스트목표가 없음, 모멘텀 문맥 · 뉴스 · 공시 유지, temperature 0.1
  2) 결정적 매핑: veto(4 코드) → reject · size_mult 0 / strong 1.25 · normal 1.0 · none 0.75 · 이상값 보정 · 컬럼(verdict · confidence · fatal · catalyst)
  3) 진입 판정: Veto 만 기각(사유에 veto_code · 요약) · 무촉매(confidence 75) 통과 · 평가 없음 보류 · evidence 필드
  4) bot_trader 비중: 공격형 12 / 16 / 20% · 범위 밖 클램프 · 기준선 정량 16% 고정 · 다른 봇 무영향
로컬 DB 에 'ZZV' 시험 평가를 넣으면 끝나고 지운다.
실행:  python tests/test_bot_ai_veto.py      (저장소 루트에서 · pytest 도 가능)
"""
import json
import os
import socket
import sys
from datetime import date
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for k in ("BOT_SCHEDULER", "SECTORMAP_SCHEDULER", "SCREENER_SCHEDULER", "TRENDS_SCHEDULER"):
    os.environ.setdefault(k, "0")
os.environ.setdefault("DISCLOSURES_ENABLED", "0")
os.environ.setdefault("FLASK_SECRET_KEY", "test-only-key")
os.environ["BOT_AI_INTERVAL"] = "0"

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
import bots.bot_trader as BT

# ── 1) 프롬프트 입력 ─────────────────────────────────────────────────────────────
X = {"close": 106.0, "chg_pct": 3.456, "vol_ratio": 2.31, "high20": 100.0, "rs_pct": 4.2, "rs_rank": 3,
     "rsi": 78.0, "bb_pos": 95.0, "ma5": 105.0, "ma20": 98.0, "above_cloud": True}
FUND = {"fund_score": 62, "factors": {"Q": 70}, "dcf_fair": 80.0, "analyst_target": 90.0}
f = BE.assess_facts(X, FUND)
check(f == {"종가": 106.0, "등락률": 3.46, "거래량_평균대비": 2.31, "20일돌파폭": 6.0, "RS상위%": 4.2, "펀더멘탈점수": 62},
      f"facts = 모멘텀 문맥만 {f}")
check("20일돌파폭" not in BE.assess_facts({"close": 10.0}, None) and "RS상위%" not in BE.assess_facts({"close": 10.0}, None),
      "20일 고가 · RS 없으면 그 항목 생략")

calls = []
OUT = {"bull_case": "대형 수주 공시", "bear_case": "단기 차익 매물", "veto": False, "veto_code": "none",
       "catalyst_grade": "strong", "summary": "수주 촉매 돌파", "positives": ["수주"], "risks": ["차익 매물"]}


def fake_ai(system, user, **kw):
    calls.append((system, user, kw))
    return dict(OUT)


AS = A.AiStockAssessment
AS_OF = date(2026, 12, 4)
with A.app.app_context(), NoNetwork() as nn:
    saved = {k: BE.D.get(k) for k in ("ai_json", "last_model")}
    AS.query.filter(AS.ticker.like("ZZV%")).delete(synchronize_session=False)
    A.db.session.commit()
    try:
        BE.D.update(ai_json=fake_ai, last_model=lambda: "test")
        a = BE.get_or_create_assessment("ZZV1", "시험", AS_OF, X, FUND,
                                        [{"title": "대형 수주", "desc": "1조 원 공급계약"}], macro_line="중립",
                                        disclosures=["12/03 공급계약 1조"])
        sysm, user, kw = calls[0]
        check(all(w not in user for w in ("RSI", "BB위치", "MA5>MA20", "구름대위", "DCF적정가", "애널리스트목표가")),
              "프롬프트에 RSI · BB위치 · MA5>MA20 · 구름대위 · DCF적정가 · 애널리스트목표가 없음")
        check(all(w in user for w in ("20일돌파폭", "RS상위%", "거래량_평균대비", "대형 수주", "공급계약 1조", "veto_code", "catalyst_grade")),
              "모멘텀 문맥 · 뉴스 · 공시 · 출력 스키마 포함")
        check(kw.get("temperature") == 0.1 and kw.get("max_tokens") == 500 and kw.get("label") == "bot_assess" and kw.get("ticker") == "ZZV1",
              f"ai_json 호출 인자 temperature 0.1 · max_tokens 500 {kw}")
        check(kw.get("tier") == "smart" and kw.get("schema") is BE.VETO_SCHEMA
              and kw["schema"]["properties"]["veto_code"]["enum"] == ["none", "mna_cap", "dilution", "fatal_event", "rumor_only"]
              and set(kw["schema"]["required"]) == {"bull_case", "bear_case", "veto", "veto_code", "catalyst_grade", "summary", "positives", "risks"},
              "sa-v194: tier='smart' · schema=VETO_SCHEMA (enum · required)")
        check("리스크 검증관" in sysm and "기각하지 마세요" in sysm, "시스템 페르소나: 모멘텀 돌파 리스크 검증관")
        po = json.loads(a.payload_json)["out"]
        check(a.verdict == "pass" and a.confidence == 92 and a.catalyst and not a.fatal_risk
              and po["size_mult"] == 1.25 and po["catalyst_grade"] == "strong" and po["veto"] is False and po["bull_case"] == "대형 수주 공시",
              f"strong → pass · 92 · catalyst · payload size_mult 1.25 ({a.verdict}, {a.confidence})")
        check("RSI" not in json.dumps(json.loads(a.payload_json)["facts"], ensure_ascii=False), "저장 facts 에도 과열 지표 없음")
        n = len(calls)
        check(BE.get_or_create_assessment("ZZV1", "시험", AS_OF, X, FUND, [], None, []).id == a.id and len(calls) == n,
              "같은 종목 · 날짜는 재사용 (추가 LLM 호출 0)")
    finally:
        BE.D.update(saved)
        A.db.session.rollback()
        AS.query.filter(AS.ticker.like("ZZV%")).delete(synchronize_session=False)
        A.db.session.commit()
    check(not nn.calls, "외부 네트워크 호출 0")

# ── 2) 결정적 매핑 ───────────────────────────────────────────────────────────────
for code in ("mna_cap", "dilution", "fatal_event", "rumor_only"):
    m = BE.veto_mapping({"veto": False, "veto_code": code, "catalyst_grade": "strong"})
    check(m["veto"] and m["verdict"] == "reject" and m["size_mult"] == 0.0 and m["fatal_risk"] and not m["catalyst"] and m["confidence"] == 25,
          f"veto_code {code} → reject · size_mult 0 · confidence 25 (veto=false 여도)")
m = BE.veto_mapping({"veto": True, "veto_code": "none", "catalyst_grade": "normal"})
check(m["veto"] and m["verdict"] == "reject" and m["size_mult"] == 0.0, "veto=true 면 코드 none 이어도 reject")
for g, mult, verdict, conf in (("strong", 1.25, "pass", 92), ("normal", 1.0, "pass", 85), ("none", 0.75, "caution", 75)):
    m = BE.veto_mapping({"veto": False, "veto_code": "none", "catalyst_grade": g})
    check(m["size_mult"] == mult and m["verdict"] == verdict and m["confidence"] == conf and not m["fatal_risk"]
          and m["catalyst"] == (g == "strong"), f"catalyst {g} → {mult}x · {verdict} · {conf}")
m = BE.veto_mapping({"veto": "false", "veto_code": "weird", "catalyst_grade": "huge", "size_mult": 3})
check(not m["veto"] and m["veto_code"] == "none" and m["catalyst_grade"] == "none" and m["size_mult"] == 0.75,
      "이상값: 문자열 'false' · 모르는 코드/등급 → none · LLM size_mult 무시(0.75)")
check(BE.veto_mapping(None)["size_mult"] == 0.75, "빈 출력 → none 0.75")

# ── 3) 진입 판정 ─────────────────────────────────────────────────────────────────
ST = {s["key"]: dict(s, params=BE.strategy_params(s["key"])) for s in BE.DEFAULT_STRATEGIES}
am, bq = ST["aggressive_momentum"], ST["baseline_quant"]


def assess(out, summary="요약"):
    m = BE.veto_mapping(out)
    o = dict(out, **{k: m[k] for k in ("veto", "veto_code", "catalyst_grade", "size_mult")})
    return SimpleNamespace(id=1, verdict=m["verdict"], fatal_risk=m["fatal_risk"], catalyst=m["catalyst"], structural_risk=False,
                           confidence=m["confidence"], summary=summary, payload_json=json.dumps({"out": o}, ensure_ascii=False))


fc = lambda st, a: BE._final_check(st, "b4_breakout", X, {}, a, None, AS_OF)
why = fc(am, assess({"veto": True, "veto_code": "dilution", "catalyst_grade": "none"}, "유상증자 결정"))
check(why and "dilution" in why and "유상증자 결정" in why, f"Veto → 기각 사유에 veto_code · 요약 '{why}'")
check(fc(am, assess({"veto": False, "veto_code": "none", "catalyst_grade": "none"})) is None,
      "무촉매 돌파(none · confidence 75) 통과 — 과열 · 신뢰도 컷 없음")
check(fc(am, None) == "AI 평가 없음 (예산 초과 또는 실패)", "평가 없음 → 보류")
check(fc(bq, None) is None, "기준선 정량은 AI 평가 없이 통과")
legacy = SimpleNamespace(id=2, verdict="caution", fatal_risk=False, catalyst=False, structural_risk=False, confidence=40, summary="",
                         payload_json=json.dumps({"out": {"confidence": 40}}))
check(fc(am, legacy) is None and BE.assessment_veto(legacy)["size_mult"] == 1.0,
      "개편 전 형식 평가(같은 날 재사용)는 컬럼으로 판정 · 비중 1.0x")
z = dict(t="ZZV1", path="b4_breakout", qs=80, ev={}, x=X, fd={}, a=assess({"veto": False, "veto_code": "none", "catalyst_grade": "strong",
                                                                          "bull_case": "수주", "bear_case": "매물"}),
         e=106.0, stop=98.58, target=None, rr=0.0, conf=88)
ev = BE._evidence(am, z)
check(ev["ai_veto"] is False and ev["catalyst_grade"] == "strong" and ev["size_mult"] == 1.25 and ev["bull_case"] == "수주"
      and ev["bear_case"] == "매물", "공격형 evidence: ai_veto · catalyst_grade · size_mult · bull/bear")
check("size_mult" not in BE._evidence(bq, dict(z, a=None)), "기준선 정량 evidence 에 size_mult 없음")

# ── 4) bot_trader 비중 ───────────────────────────────────────────────────────────
RISK = {"max_weight": 0.16}


def sig(key, ev):
    return SimpleNamespace(strategy_key=key, evidence_json=json.dumps(ev))


for g, w in (("none", 0.12), ("normal", 0.16), ("strong", 0.20)):
    s = sig("aggressive_momentum", BE._evidence(am, dict(z, a=assess({"veto": False, "veto_code": "none", "catalyst_grade": g}))))
    check(abs(BT.buy_weight(s, RISK) - w) < 1e-9, f"공격형 {g} → 비중 {w * 100:g}%")
check(abs(BT.buy_weight(sig("aggressive_momentum", {"size_mult": 3.0}), RISK) - 0.20) < 1e-9
      and abs(BT.buy_weight(sig("aggressive_momentum", {"size_mult": 0.1}), RISK) - 0.12) < 1e-9
      and abs(BT.buy_weight(sig("aggressive_momentum", {"size_mult": "x"}), RISK) - 0.16) < 1e-9
      and abs(BT.buy_weight(sig("aggressive_momentum", {}), RISK) - 0.16) < 1e-9,
      "범위 밖 [0.75, 1.25] 클램프 · 값 이상/없음 1.0x")
check(abs(BT.buy_weight(sig("baseline_quant", {"size_mult": 1.25}), RISK) - 0.16) < 1e-9
      and abs(BT.buy_weight(sig("baseline_quant", {}), RISK) - 0.16) < 1e-9, "기준선 정량은 항상 1.0x (16%)")
check(BT.buy_weight(sig("balanced_swing", {"weight": 0.25}), {"max_weight": 0.125}) == 0.25
      and BT.buy_weight(sig("intraday_scalp", {"size_mult": 1.25}), {"max_weight": 0.25}) == 0.25,
      "코어-위성 weight · 초단기 슬롯 비중은 그대로")

print(f"\n{passed} passed, {failed} failed")
print("ALL PASS" if not failed else "SOME FAILED")


def test_all_checks_passed():
    """pytest 용: 위 검사는 import 때 실행된다. 하나라도 실패하면 여기서 실패."""
    assert failed == 0, f"{failed} checks failed (위 ✗ 출력 참고)"


if __name__ == "__main__":
    sys.exit(1 if failed else 0)
