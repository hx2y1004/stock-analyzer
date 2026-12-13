"""AI 인사이트 수치 근거 검증기 (sa-v230 S7, 표준 라이브러리만 · LLM · 네트워크 0).

AI 가 쓴 급등락 사유(move_reason) · DCF 해설(valuation_comment)에 나온 정량 수치가 프롬프트에 넣어 준 숫자와
맞는지만 본다. 맞지 않는 수치는 '환각 의심'으로 모아 돌려주고, 화면은 처음 2주 동안 안내 문구만 붙인다
(app.INSIGHT_GUARD_ENFORCE = False — 원문을 바꾸지 않고 오탐률부터 잰다).

- extract_allowed_numbers(prompt_context) → 허용 숫자 집합 (절댓값 · 한국어 단위 환산 포함)
- verify_insight_numbers(text, allowed) → {"ok", "checked", "unverified"}
검사 대상은 퍼센트(% · %p) · 배수(배 · x) · 금액(원 · 만 · 억 · 조 · 달러 · $) · 지표(RSI · PER · PBR N) 뿐이다.
연도 · 기간(일 · 일선 · 개월 · 년 · 분기 · 주) · 순위 · 횟수 · 문장 수 같은 수치는 단위가 달라 처음부터 검사하지 않는다.
"""
import math
import re

ABS_TOL = 0.15            # 반올림 표기 흡수 (3.48 → 3.5)
REL_TOL = 0.015           # 큰 값(가격 · 금액) 반올림 흡수 1.5%
MAX_UNVERIFIED = 10

_NUM = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?"
_NUM_RE = re.compile(rf"(?<![\d.,])[-+−]?({_NUM})\s*(조|억|만)?")
_COMBO_RE = re.compile(rf"({_NUM})\s*조\s*({_NUM})\s*억")
# 검사 제외(화이트리스트): 연도 · 기간 · 이평선 · 순위 · 횟수 · 문장 수 — 아래 검사 패턴에 걸리지 않게 먼저 지운다
_SKIP_RE = re.compile(
    rf"(?:20[23]\d\s*년(?:\s*\d{{1,2}}\s*월)?)|(?:\d{{1,2}}\s*월\s*\d{{1,2}}\s*일)"
    rf"|(?:(?:{_NUM})\s*(?:[~∼-]\s*(?:{_NUM})\s*)?(?:거래일|일선|일|개월|주|년|분기|위|차|회|문장|명|건|종목|개))")
_IND_RE = re.compile(rf"(RSI|PER|PBR|PSR|ROE|EV/EBITDA)\s*(?:[:은는이가]\s*)?(?:약\s*)?({_NUM})(?!\s*%)", re.I)
_PCT_RE = re.compile(rf"(?:({_NUM})\s*[~∼]\s*)?[-+−]?({_NUM})\s*(%p|%포인트|%|퍼센트)")
_MULT_RE = re.compile(rf"({_NUM})\s*(배|[xX](?![a-zA-Z]))")
_USD_RE = re.compile(rf"\$\s*({_NUM})")
_MONEY_RE = re.compile(rf"({_NUM})\s*(조|억|만)?\s*(원|달러|억|조)")


def _f(s):
    try:
        v = float(str(s).replace(",", ""))
    except (TypeError, ValueError):
        return None
    return abs(v) if math.isfinite(v) else None


def _unit_forms(v, unit):
    """숫자 + 한국어 단위 → 허용할 값들 (원래 값과 억 · 조 환산)."""
    out = {v}
    if unit == "조":
        out.add(v * 10000)          # 억 단위
    elif unit == "억":
        out.add(v / 10000)          # 조 단위
    elif unit == "만":
        out.add(v / 10000)          # 억 단위
    return out


def extract_allowed_numbers(prompt_context):
    """프롬프트 입력 문자열 → 허용 숫자 집합(절댓값). 'N조 M억' 은 합친 억 · 조 값도 넣는다."""
    allowed = set()
    s = str(prompt_context or "")
    for m in _COMBO_RE.finditer(s):
        a, b = _f(m.group(1)), _f(m.group(2))
        if a is not None and b is not None:
            allowed.update({a * 10000 + b, a + b / 10000})
    for m in _NUM_RE.finditer(s):
        v = _f(m.group(1))
        if v is not None:
            allowed.update(_unit_forms(v, m.group(2)))
    return allowed


def _matches(v, allowed):
    for a in allowed:
        if abs(v - a) <= ABS_TOL or (a != 0 and abs(v - a) / abs(a) <= REL_TOL):
            return True
    return False


def _claims(text):
    """검사할 (원문 토큰, 값) 목록. 한 번 잡힌 글자 구간은 다른 패턴이 다시 잡지 않는다."""
    s = _SKIP_RE.sub(lambda m: " " * len(m.group(0)), str(text or ""))
    taken = [False] * len(s)
    out = []

    def take(m, vals):
        if any(taken[m.start():m.end()]):
            return
        for k in range(m.start(), m.end()):
            taken[k] = True
        tok = m.group(0).strip()
        for v in vals:
            if v is not None:
                out.append((tok, v))

    for m in _COMBO_RE.finditer(s):
        a, b = _f(m.group(1)), _f(m.group(2))
        take(m, [a * 10000 + b if a is not None and b is not None else None])
    for m in _IND_RE.finditer(s):
        take(m, [_f(m.group(2))])
    for m in _PCT_RE.finditer(s):
        take(m, [_f(m.group(1)) if m.group(1) else None, _f(m.group(2))])
    for m in _MULT_RE.finditer(s):
        take(m, [_f(m.group(1))])
    for m in _USD_RE.finditer(s):
        take(m, [_f(m.group(1))])
    for m in _MONEY_RE.finditer(s):
        take(m, [_f(m.group(1))])
    return out


def verify_insight_numbers(text, allowed):
    """→ {"ok": bool, "checked": int, "unverified": [원문 토큰]} — 비었거나 검사할 수치가 없으면 ok."""
    allowed = {abs(a) for a in (allowed or ()) if isinstance(a, (int, float)) and math.isfinite(a)}
    claims = _claims(text)
    bad = []
    for tok, v in claims:
        if not _matches(v, allowed) and tok not in bad:
            bad.append(tok)
    return {"ok": not bad, "checked": len(claims), "unverified": bad[:MAX_UNVERIFIED]}
