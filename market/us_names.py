"""미국 종목 한글명 (sa-v207). data/us_name_ko.json({티커: 한글명}) 한 곳에서 관리, 표준 라이브러리만.

- get_ko_name(ticker)               → 한글명 또는 None
- format_display_name(ticker, name) → 미국 종목이고 한글명이 있으며 name 에 한글이 아직 없으면 'name (한글)'
- search_ko(query)                  → 한글명(공백 제거 · 소문자)으로 찾은 티커 목록 (정확 → 시작 → 포함 순)
"""
import json
import os
import re

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_KO = None
_HANGUL = re.compile(r"[가-힣]")


def _load():
    global _KO
    if _KO is None:
        try:
            with open(os.path.join(HERE, "data", "us_name_ko.json"), encoding="utf-8") as f:
                _KO = {str(k).upper(): str(v).strip() for k, v in json.load(f).items() if v}
        except Exception:
            _KO = {}
    return _KO


def is_kr(ticker):
    return (ticker or "").upper().endswith((".KS", ".KQ"))


def get_ko_name(ticker):
    if not ticker or is_kr(ticker):
        return None
    return _load().get(ticker.upper())


_CLASS_PAREN = re.compile(r"\s*\((Class [A-Z])\)")
_TAIL_PAREN = re.compile(r"^(.*\S)\s*\(([A-Za-z.]+)\)$")


def _clean_en(nm):
    """S&P 500 표기의 괄호를 풀어 이중 괄호를 막는다: 'Home Depot (The)' → 'The Home Depot',
    'Lilly (Eli)' → 'Eli Lilly', 'Alphabet Inc. (Class A)' → 'Alphabet Inc. Class A'."""
    nm = _CLASS_PAREN.sub(r" \1", nm)
    m = _TAIL_PAREN.match(nm)
    return f"{m.group(2)} {m.group(1)}" if m else nm


def format_display_name(ticker, name):
    """'NVIDIA' → 'NVIDIA (엔비디아)'. 국내 종목 · 매핑 없음 · 이미 한글 포함 · 영문명이 곧 한글명과 같으면 그대로."""
    nm = name or ticker or ""
    ko = get_ko_name(ticker)
    if not ko or _HANGUL.search(nm) or ko.lower() == nm.lower():
        return nm
    return f"{_clean_en(nm)} ({ko})"


def _norm(s):
    return re.sub(r"\s+", "", (s or "")).lower()


def search_ko(query):
    q = _norm(query)
    if not q:
        return []
    exact, start, part = [], [], []
    for t, ko in _load().items():
        k = _norm(ko)
        if k == q:
            exact.append(t)
        elif k.startswith(q):
            start.append(t)
        elif q in k:
            part.append(t)
    return exact + start + part
