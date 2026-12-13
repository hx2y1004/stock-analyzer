"""AI 인사이트 수치 근거 검증기 analysis/insight_guard.py + app.get_stock_insight 연동 (sa-v230 S7) — 네트워크 · LLM 없음.

실행:  python tests/test_insight_guard.py      (저장소 루트에서 · pytest 도 가능)
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for k in ("BOT_SCHEDULER", "SECTORMAP_SCHEDULER", "SCREENER_SCHEDULER", "TRENDS_SCHEDULER"):
    os.environ.setdefault(k, "0")
os.environ.setdefault("DISCLOSURES_ENABLED", "0")
os.environ.setdefault("FLASK_SECRET_KEY", "test-only-key")

from analysis import insight_guard as G

passed = failed = 0


def check(cond, msg):
    global passed, failed
    if cond:
        passed += 1
        print("✓", msg)
    else:
        failed += 1
        print("✗", msg)


def v(text, ctx):
    return G.verify_insight_numbers(text, G.extract_allowed_numbers(ctx))


def test_unit_cases():
    # 1) 반올림 표기
    r = v("오늘 3.5% 상승했습니다.", "오늘 +3.48% 움직임")
    check(r["ok"] and r["checked"] == 1, f"[1] +3.48% → 3.5% 반올림 통과 ({r})")
    # 2) 한국어 단위 환산: 1,500억 ↔ 0.15조 (양방향)
    check(v("계약 규모 0.15조 원", "공급계약 1,500억원")["ok"], "[2] 1,500억 → 0.15조 통과")
    check(v("계약 규모 1,500억 원", "공급계약 0.15조원")["ok"], "[2] 0.15조 → 1,500억 통과")
    # 3) 5,000만 ↔ 0.5억
    check(v("임원이 0.5억 원어치 매수", "장내 매수 5,000만원")["ok"], "[3] 5,000만 → 0.5억 통과")
    # 4) N조 M억 합친 표기
    check(v("매출 1조 5,000억원 규모", "매출 1.5조")["ok"], "[4] 1조 5,000억 ↔ 1.5조 통과")
    # 5) 날짜 · 연도 · 이평선 · 기간 · 순위 · 문장 수는 검사 제외
    r = v("2026년 3분기 실적 이후 20일선과 60일선 위에서 7일째 강세, 주도 섹터 1위, 3개월 만의 2회째 돌파. 12월 13일 기준 2~3문장 요약.", "종목: A")
    check(r["ok"] and r["checked"] == 0, f"[5] 화이트리스트(연도 · 분기 · 이평선 · 기간 · 순위 · 횟수 · 날짜) 검사 0건 ({r})")
    # 6) 입력에 없는 등락률 환각
    r = v("오늘 7.2% 급등했습니다.", "오늘 +3.48% 움직임")
    check(not r["ok"] and r["unverified"] == ["7.2%"], f"[6] 없는 등락률 7.2% 적발 ({r})")
    # 7) 입력에 없는 적정가(금액) 환각
    r = v("적정가는 152,000원으로 추정됩니다.", "[DCF] 적정가 120,500원, 현재가 98,000원")
    check(not r["ok"] and "152,000원" in r["unverified"], f"[7] 없는 적정가 적발 ({r})")
    check(v("적정가는 120,500원 수준입니다.", "[DCF] 적정가 120,500원")["ok"], "[7] 입력에 있는 적정가는 통과")
    # 8) 입력에 없는 배수 · 지표 환각
    r = v("거래량이 평균의 4.5배로 늘었고 PER 35 수준", "RSI 61.2, 거래량 평균의 1.8배, PER 12.4")
    check(not r["ok"] and set(r["unverified"]) == {"4.5배", "PER 35"}, f"[8] 없는 배수 · PER 적발 ({r})")
    r = v("RSI 61, 거래량 1.8배, PER 12.4배", "RSI 61.2, 거래량 평균의 1.8배, PER 12.4")
    check(r["ok"] and r["checked"] == 3, f"[8] 있는 지표 · 배수는 통과 ({r})")
    # 9) 빈 문자열 · 숫자 없는 문장
    check(G.verify_insight_numbers("", set()) == {"ok": True, "checked": 0, "unverified": []}, "[9] 빈 문자열 → ok")
    check(v("특별한 재료 없이 수급에 따라 움직였습니다.", "")["ok"], "[9] 숫자 없는 문장 → ok")
    check(G.verify_insight_numbers(None, None)["ok"] and G.extract_allowed_numbers(None) == set(), "[9] None 입력 안전")
    # 10) 달러 · 범위 · %p
    check(v("목표가 $185 제시", "애널리스트 목표가 185.3달러")["ok"], "[10] $185 ↔ 185.3달러 통과")
    r = v("3~5% 범위 변동", "변동 +3.02% 와 5.1%")
    check(r["ok"] and r["checked"] == 2, f"[10] 범위 3~5% 두 값 모두 검사 ({r})")
    check(not v("지수 대비 2.4%p 앞섬", "+3.48%")["ok"], "[10] 입력에 없는 %p 적발")
    # 11) 큰 값 상대 오차 1.5% · 부호 무시
    check(v("시가총액 약 12조", "시가총액 11.9조")["ok"], "[11] 12조 ↔ 11.9조 (상대 0.8%) 통과")
    check(not v("시가총액 약 13조", "시가총액 11.9조")["ok"], "[11] 13조 ↔ 11.9조 (상대 9%) 적발")
    check(v("1.61% 하락", "오늘 -1.61% 움직임")["ok"], "[11] 부호 무시 (절댓값)")
    # 12) 미확인 목록 최대 10개 · 중복 1번
    r = v(" ".join(f"{k}.7%" for k in range(11, 25)) + " 11.7%", "")
    check(len(r["unverified"]) == 10 and r["unverified"].count("11.7%") == 1, f"[12] 미확인 최대 10개 · 중복 제거 ({len(r['unverified'])})")
    # 13) 숫자가 한글에 붙어 있어도 허용값 추출
    check(v("약 3% 상승", "등락률약3%")["ok"], "[13] 붙은 숫자도 허용값으로 추출")
    print(f"\n[insight_guard] {passed} passed, {failed} failed")
    assert failed == 0


def test_app_integration():
    """get_stock_insight: 새로 쓴 문장만 검증 · 플래그 저장 · 예전 캐시(키 없음) None · ENFORCE False 면 원문 유지."""
    global passed, failed
    p0, f0 = passed, failed
    import app as A
    ac = A.ai_cache
    saved = {k: getattr(ac, k) for k in ("get", "put", "single_flight")}
    orig = (A._ai_providers, A._ai_json)
    store = {}
    try:
        ac.get = lambda key, use_mem=True: (store[key], "m") if key in store else None
        ac.put = lambda key, ticker, ct, payload, model=None, ttl_seconds=None, **kw: store.__setitem__(key, payload)
        ac.single_flight = lambda key, fn, wait_timeout=None: fn()
        A._ai_providers = lambda: ["fake"]
        A._ai_json = lambda sys_m, user, **kw: {"move_reason": "오늘 3.5% 올랐고 목표가 150,000원까지 여력이 있습니다.",
                                                "valuation_comment": None, "news": []}
        with A.app.app_context():
            sd = {"price_change_pct": 3.48, "dcf": None}
            r = A.get_stock_insight("ZZG", "시험", sd, None, [], False)
            ent = store.get("daily_insight:ZZG") or {}
            check(A.INSIGHT_GUARD_ENFORCE is False, "[앱] INSIGHT_GUARD_ENFORCE = False (표시 · 로그 전용)")
            check(ent.get("move_num_verified") is False and ent.get("unverified_nums") == ["150,000원"],
                  f"[앱] 새 사유 검증 → False · 미확인 150,000원 저장 ({ent.get('unverified_nums')})")
            check(r["move_reason"].startswith("오늘 3.5%") and r["move_num_verified"] is False and r["val_num_verified"] is None,
                  "[앱] 원문 유지 · move_num_verified False · 해설 없음 → val None")
            # 예전 캐시(플래그 키 없음) → None
            store["daily_insight:ZZH"] = {"move_reason": "예전 사유 5%", "valuation_comment": "예전 해설", "chg": 3.48, "disc": ""}
            A._ai_providers = lambda: []
            r = A.get_stock_insight("ZZH", "시험", {"price_change_pct": 3.48, "dcf": {"x": 1}}, None, [], False)
            check(r["move_reason"] == "예전 사유 5%" and r["move_num_verified"] is None and r["val_num_verified"] is None,
                  "[앱] 예전 캐시 → 플래그 None (안전)")
            check(A._insight_guard(None, set()) == (None, []) and A._insight_guard("3% 상승", {3.0}) == (True, []), "[앱] _insight_guard 헬퍼")
            # 사유를 쓰지 않는 경우(등락 0.5% 미만) → 규칙 기반 폴백이라 None
            r = A.get_stock_insight("ZZG", "시험", {"price_change_pct": 0.1, "dcf": None}, None, [], False)
            check(r["move_num_verified"] is None, "[앱] 사유 미요청 → None")
    finally:
        for k, fn in saved.items():
            setattr(ac, k, fn)
        A._ai_providers, A._ai_json = orig
    print(f"\n[앱 연동] {passed - p0} passed, {failed - f0} failed")
    assert failed == f0


if __name__ == "__main__":
    try:
        test_unit_cases()
        test_app_integration()
    except AssertionError:
        sys.exit(1)
