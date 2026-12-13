"""한국 시장경보 (투자위험 · 투자경고 · 관리종목) 수집 · 조회 — sa-v232 D7 · S6 · B7.

수집(`refresh`)은 봇 장 마감 배치 끝(app._on_roi_batch, 한국만)에서만 부른다. 조회(`get_all` · `get_warning`)는
AiCache(use_mem=False) 만 읽는다 — 화면 API 외부 호출 0.

출처: 네이버 증권 '관리 · 거래정지 · 경보' 목록.
  2026-12 확인: 예전 finance.naver.com/sise/investment_alert.naver · management.naver 는 stock.naver.com 새 화면으로
  302 이동하고 HTML 에 종목 링크가 없다(정규식 0건). 새 화면이 쓰는 공개 JSON
  `stock.naver.com/api/domestic/market/stock/default?orderType=marketAlertType&alertType=03|02` · `orderType=statusTag`
  를 1순위로, 예전 HTML 페이지 정규식(`parse_codes`)을 예비로 둔다.
  새 화면 alertType: 01 투자주의 · 02 투자경고 · 03 투자위험 (투자주의는 수집하지 않음).
"""
import re
from datetime import datetime
from zoneinfo import ZoneInfo

KST = ZoneInfo("Asia/Seoul")
CACHE_KEY = "kr_market_warnings"
TTL = 7 * 86400
TIMEOUT = 6
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
API = "https://stock.naver.com/api/domestic/market/stock/default"
PAGE_SIZE = 500

LEVELS = (   # 우선순위 순 (위가 높음)
    {"level": "danger", "label": "투자위험",
     "api": {"orderType": "marketAlertType", "alertType": "03"},
     "html": "https://finance.naver.com/sise/investment_alert.naver?type=risk"},
    {"level": "warning", "label": "투자경고",
     "api": {"orderType": "marketAlertType", "alertType": "02"},
     "html": "https://finance.naver.com/sise/investment_alert.naver?type=warning"},
    {"level": "admin", "label": "관리종목",
     "api": {"orderType": "statusTag"},
     "html": "https://finance.naver.com/sise/management.naver"},
)
RANK = {x["level"]: i for i, x in enumerate(LEVELS)}
_CODE_RE = re.compile(r"/item/main\.naver\?code=(\d{6})")
_KR_CODE_RE = re.compile(r"^([0-9][0-9A-Z]{5})")


def parse_codes(html_text):
    """예전 네이버 금융 HTML → 6자리 종목코드 (등장 순서 · 중복 제거)."""
    seen, out = set(), []
    for c in _CODE_RE.findall(html_text or ""):
        if c not in seen:
            seen.add(c)
            out.append(c)
    return out


def parse_items(items):
    """새 화면 JSON 목록 → 6자리 종목코드 (itemcode, 숫자로 시작하는 영숫자 6자리 · 중복 제거)."""
    seen, out = set(), []
    for it in items if isinstance(items, list) else []:
        c = str((it or {}).get("itemcode") or "").strip().upper() if isinstance(it, dict) else ""
        if re.fullmatch(r"[0-9][0-9A-Z]{5}", c) and c not in seen:
            seen.add(c)
            out.append(c)
    return out


def _default_fetcher(spec):
    """한 등급의 종목코드 목록. 1순위 JSON, 0건 · 실패면 예전 HTML 정규식. 둘 다 실패면 예외."""
    import requests
    err = None
    try:
        params = {"tradeType": "KRX", "marketType": "ALL", "startIdx": "0", "pageSize": str(PAGE_SIZE), **spec["api"]}
        r = requests.get(API, params=params, headers={"User-Agent": UA, "Accept": "application/json"}, timeout=TIMEOUT)
        r.raise_for_status()
        codes = parse_items(r.json())
        if codes:
            return codes
    except Exception as e:
        err = e
    try:
        r = requests.get(spec["html"], headers={"User-Agent": UA}, timeout=TIMEOUT)
        r.raise_for_status()
        return parse_codes(r.content.decode("euc-kr", errors="replace"))
    except Exception as e:
        raise RuntimeError(f"{spec['label']} 조회 실패: {err or e}")


def merge(lists):
    """{level: [codes]} → {code: {level, label}} (danger > warning > admin, 중복은 상위 1개)."""
    out = {}
    for spec in LEVELS:
        for c in lists.get(spec["level"]) or []:
            cur = out.get(c)
            if cur is None or RANK[spec["level"]] < RANK[cur["level"]]:
                out[c] = {"level": spec["level"], "label": spec["label"]}
    return out


def _read(ai_cache):
    if ai_cache is None:
        return None
    try:
        hit = ai_cache.get(CACHE_KEY, use_mem=False)
    except Exception:
        return None
    v = hit[0] if hit else None
    return v if isinstance(v, dict) else None


def refresh(ai_cache, fetcher=None, today=None):
    """3개 목록을 받아 AiCache 저장 → 저장(또는 유지된) payload. 등급별 실패는 그 등급만 빈 목록.
    전체 0건이면(전부 실패 · 빈 응답) 기존 캐시를 덮어쓰지 않고 유지한다."""
    fetch = fetcher or _default_fetcher
    today = today or datetime.now(KST).date()
    lists, errors = {}, []
    for spec in LEVELS:
        try:
            lists[spec["level"]] = list(fetch(spec) or [])
        except Exception as e:
            lists[spec["level"]] = []
            errors.append(str(e)[:120])
    codes = merge(lists)
    if not codes:
        prev = _read(ai_cache)
        return {**(prev or {}), "kept": True, "errors": errors}
    counts = {s["level"]: sum(1 for v in codes.values() if v["level"] == s["level"]) for s in LEVELS}
    payload = {"as_of": today.isoformat(), "counts": counts, "codes": codes}
    if errors:
        payload["errors"] = errors
    if ai_cache is not None:
        ai_cache.put(CACHE_KEY, None, CACHE_KEY, payload, None, TTL, use_mem=False)
    return payload


def get_all(ai_cache):
    """{"as_of", "counts", "codes"} — 없으면 빈 구조 (DB 만, 외부 호출 0)."""
    v = _read(ai_cache) or {}
    return {"as_of": v.get("as_of"), "counts": v.get("counts") or {}, "codes": v.get("codes") or {}}


def code_of(ticker):
    """한국 티커(.KS · .KQ 또는 6자리 코드) → 6자리 코드, 아니면 None."""
    t = str(ticker or "").strip().upper()
    if "." in t:
        base, suf = t.split(".", 1)
        if suf not in ("KS", "KQ"):
            return None
        t = base
    m = _KR_CODE_RE.match(t)
    return m.group(1) if m and len(t) == 6 else None


def lookup(ticker, payload):
    """이미 읽은 payload(get_all) 에서 한 종목 → {level, label, as_of} | None."""
    c = code_of(ticker)
    if not c or not payload:
        return None
    w = (payload.get("codes") or {}).get(c)
    if not w:
        return None
    return {"level": w.get("level"), "label": w.get("label"), "as_of": payload.get("as_of")}


def get_warning(ticker, ai_cache):
    return lookup(ticker, get_all(ai_cache)) if code_of(ticker) else None
