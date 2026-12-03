"""국내 종목 공매도 잔고 · 거래 비중 (KRX 정보데이터시스템 외부 제공 화면, 로그인 불필요).

출처: 네이버 증권 '공매도현황' 탭이 iframe 으로 띄우는 KRX 화면(`/comm/srt/srtLoader/index.cmd`)이 부르는
`getJsonData.cmd` 의 외부용(_OUT) 조회. KRX 웹 로그인·증권 계좌 없이 응답한다.

1순위 — 전종목 일괄 (2026-11-30 운영 장애 뒤 변경): 6시간에 한 번, 요청 약 8건으로 코스피·코스닥 전 종목
- MDCSTAT30501_OUT (searchType=1 · mktTpCd 1/2 · trdDd): 그날 전 종목 {ISU_CD, BAL_QTY, LIST_SHRS, BAL_AMT, BAL_RTO}
  잔고는 보고 의무 발생일 기준이라 거래일보다 2영업일(T+2) 늦다 → 최근 거래일부터 거꾸로 짚어 처음 자료가 있는 날.
  직전 거래일 · 5거래일 전 자료로 변화량(%p).
- MDCSTAT30101_OUT (searchType=1 · mktId STK/KSQ · trdDd): 전 종목 공매도 거래대금 비중 TRDVAL_WT (KRX + NXT 합산).
  KRX 는 당일분을 밤 10시 이후 제공 → 그 전에는 직전 거래일.
- 갱신이 실패하면 마지막 성공 자료를 그대로 쓰고(빈 값으로 덮지 않음) 15분 뒤 다시. 성공 자료는 D["save"] 로 저장해
  서버가 재시작돼도 24시간 안의 자료로 바로 표시.
예비 — 종목별 (일괄 자료를 아직 못 받았을 때만): MDCSTAT30502_OUT / MDCSTAT30102_OUT (isuCd = ISIN),
  한 번에 하나씩 · 요청 간격 1초.

이전 장애: 스크리너 선행지표 배치(7단계)가 한국 ~350종목을 종목별로 2건씩(약 700건) 6시간마다 3개씩 동시에 불렀다.

잔고 비중 = 공매도 순보유 잔고수량 ÷ 상장주식수 × 100 (KRX BAL_RTO 와 같은 정의, 소수 둘째 자리까지 직접 계산).
"""
from __future__ import annotations

import threading
import time
from collections import OrderedDict
from datetime import datetime, timedelta, timezone

import market.market_hours as market_hours

URL = "https://data.krx.co.kr/comm/bldAttendant/getJsonData.cmd"
LOADER = "https://data.krx.co.kr/comm/srt/srtLoader/index.cmd?screenId={screen}&isuCd={code}"
BLD_BAL = "dbms/MDC_OUT/STAT/srt/MDCSTAT30502_OUT"     # 종목별 잔고 추이 (예비)
BLD_TRD = "dbms/MDC_OUT/STAT/srt/MDCSTAT30102_OUT"     # 종목별 거래 추이 (예비)
BULK_BAL = "dbms/MDC_OUT/STAT/srt/MDCSTAT30501_OUT"    # 전종목 잔고 (1순위)
BULK_TRD = "dbms/MDC_OUT/STAT/srt/MDCSTAT30101_OUT"    # 전종목 거래 (1순위)
TTL = 12 * 3600           # 정상 12시간 (잔고는 하루 1번 · T+2 → 하루 1~2회 갱신이면 충분, 재차단 위험 최소화)
NEG_TTL = 15 * 60         # 일반 실패 15분 뒤 다시 (그동안 마지막 성공 자료 유지)
BLOCK_BACKOFF = 8 * 3600  # KRX 'IP 접속 제한(자동화 수단·비정상 대량 조회)' 응답이면 8시간 KRX 호출 전부 중단 → 차단 자연 해제 대기
# KRX 차단 안내 문구 (2026-11-30 운영: "자동화 수단을 통한 비정상 대량 조회가 감지되어 해당 IP의 접속이 일시적으로 제한되었습니다")
BLOCK_PATTERNS = ("이용 제한", "이용제한", "자동화 수단", "자동화수단", "비정상 대량", "접속이 일시적으로 제한", "접속이 제한")
STALE_MAX = 24 * 3600     # 재시작 직후 저장 자료를 쓰는 최대 나이
TIMEOUT = 6
PER_STOCK_GAP = 1.0       # 예비 종목별 조회 간격(초)
BULK_PROBE_DAYS = 5       # 잔고 기준일을 찾을 때 거꾸로 볼 거래일 수
BAL_LAG_DAYS = 2          # 잔고 공시 지연 (T+2) — 오늘부터 이만큼 앞 거래일부터 짚는다
TRADE_READY_HOUR = 22     # KRX 당일 공매도 거래 자료 제공 시각(KST)
MAX_ENTRIES = 300
KST = timezone(timedelta(hours=9))
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"
ORIGIN = "https://data.krx.co.kr"
# 2순위 (종목 상세에서만): 에프앤가이드 Snapshot 의 '대차잔고비중'(주간). KRX 공매도 순보유잔고와 다른 지표라 kind="lending" 으로 구분
FNGUIDE_URL = "https://wcomp.fnguide.com/CompanyInfo/Snapshot?cmp_cd={code}"
FN_TTL = 12 * 3600
FN_NEG_TTL = 10 * 60
D = {}

# 잔고 비중(%) 단계: 0.5 미만 낮음 · 0.5~2 보통 · 2~5 주의 · 5 이상 높음
LEVELS = ((5.0, "high", "높음"), (2.0, "caution", "주의"), (0.5, "normal", "보통"), (0.0, "low", "낮음"))

_cache: "OrderedDict[str, tuple[float, dict]]" = OrderedDict()
_lock = threading.Lock()


def init(deps):
    """{"load": () -> dict|None, "save": (dict) -> None} — 마지막 성공 일괄 자료 보관 (app 이 ai_cache 로 연결)."""
    D.update(deps)


def _num(v):
    if v is None:
        return None
    s = str(v).replace(",", "").replace("%", "").strip()
    if s in ("", "-"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def code_of(ticker):
    """'005930.KS' → '005930'. 국내 종목이 아니면 None."""
    t = (ticker or "").strip().upper()
    if not t.endswith((".KS", ".KQ")):
        return None
    c = t.rsplit(".", 1)[0]
    return c if len(c) == 6 and c.isalnum() else None


def is_supported(ticker):
    """보통주만: 우선주(끝자리 0 아님: 005935·00088K 등)는 잔고 자료가 거의 없어 제외."""
    c = code_of(ticker)
    return bool(c) and c.isdigit() and c[-1] == "0"


def isin(code):
    """6자리 단축코드 → 보통주 ISIN (KR7 + 코드 + 00 + 검증숫자). 005930 → KR7005930003."""
    body = f"KR7{code}00"
    digits = "".join(str(int(ch, 36)) for ch in body)        # 문자는 10~35 로
    total = 0
    for i, ch in enumerate(reversed(digits)):                # 오른쪽부터 홀수 자리 ×2 (Luhn)
        n = int(ch)
        if i % 2 == 0:
            n *= 2
            n = n - 9 if n > 9 else n
        total += n
    return body + str((10 - total % 10) % 10)


def level_of(pct):
    for th, lv, label in LEVELS:
        if pct >= th:
            return lv, label
    return "low", "낮음"


def _date(s):
    try:
        return datetime.strptime(str(s).strip(), "%Y/%m/%d").date()
    except (TypeError, ValueError):
        return None


def parse_balance(rows):
    """MDCSTAT30502_OUT OutBlock_1 → 최신 먼저 [{date, qty, shares, amt, pct}] (값이 이상한 행은 버림)."""
    out = []
    for r in rows or []:
        d, q, sh = _date(r.get("RPT_DUTY_OCCR_DD")), _num(r.get("BAL_QTY")), _num(r.get("LIST_SHRS"))
        if not d or q is None or q < 0 or not sh or sh <= 0:
            continue
        out.append({"date": d, "qty": int(q), "shares": int(sh), "amt": _num(r.get("BAL_AMT")), "pct": q / sh * 100})
    out.sort(key=lambda x: x["date"], reverse=True)
    return out


def parse_trade(rows, now_kst=None):
    """MDCSTAT30102_OUT OutBlock_1 → 최신 먼저 [{date, pct, value, total}] (거래대금 비중 %).
    오늘 행은 KRX 가 밤 10시 이후에 채워서 그 전엔 0 으로 온다 → 그 전엔 오늘 행을 버린다('거래 비중 0.0%' 오표시 방지)."""
    now_kst = now_kst or datetime.now(KST)
    skip_today = now_kst.hour < TRADE_READY_HOUR
    out = []
    for r in rows or []:
        d = _date(r.get("TRD_DD"))
        if d and skip_today and d >= now_kst.date():
            continue
        wt, val, tot = _num(r.get("TRDVAL_WT")), _num(r.get("CVSRTSELL_TRDVAL")), _num(r.get("ACC_TRDVAL"))
        if wt is None and val is not None and tot:
            wt = val / tot * 100
        if not d or wt is None or wt < 0 or wt > 100:
            continue
        out.append({"date": d, "pct": wt, "value": val, "total": tot})
    out.sort(key=lambda x: x["date"], reverse=True)
    return out


def summarize(bal, trd=None):
    """잔고 행(필수) + 거래 행(선택) → 화면·프롬프트용 dict. 잔고가 없으면 None."""
    if not bal:
        return None
    b0 = bal[0]
    pct = round(b0["pct"], 2)
    def chg(i):
        return round(b0["pct"] - bal[i]["pct"], 2) + 0.0 if len(bal) > i else None   # -0.0 방지
    lv, label = level_of(pct)
    t0 = (trd or [None])[0]
    return {
        "available": True,
        "balance_pct": pct,
        "balance_qty": b0["qty"],
        "balance_amt": int(b0["amt"]) if b0["amt"] is not None else None,
        "listed_shares": b0["shares"],
        "change_1d_pp": chg(1),
        "change_5d_pp": chg(5),
        "as_of": b0["date"].isoformat(),
        "as_of_label": b0["date"].strftime("%m.%d"),
        "trade_pct": round(t0["pct"], 1) if t0 else None,
        "trade_as_of": t0["date"].isoformat() if t0 else None,
        "trade_as_of_label": t0["date"].strftime("%m.%d") if t0 else None,
        "level": lv,
        "label": label,
        "source": "KRX",
    }


def _default_get():
    import requests
    return requests.post


def describe_response(r, limit=200):
    """진단 문구: 'HTTP 403 · title=Access Denied · body=…(태그 제거 앞 200자)'. 차단 페이지가 왜 막았는지 바로 보이게."""
    import html as _html
    import re as _re
    text = getattr(r, "text", "") or ""
    m = _re.search(r"<title[^>]*>(.*?)</title>", text, _re.I | _re.S)
    title = _html.unescape(" ".join(m.group(1).split()))[:80] if m else ""
    body = _re.sub(r"(?is)<(script|style|title)[^>]*>.*?</\1>", " ", text)
    body = _html.unescape(_re.sub(r"<[^>]+>", " ", body))
    body = " ".join(body.split())[:limit]
    parts = [f"HTTP {getattr(r, 'status_code', '?')}"]
    if title:
        parts.append(f"title={title}")
    parts.append(f"body={body}" if body else "body=(비어 있음)")
    return " · ".join(parts)


class KRXBlocked(RuntimeError):
    """KRX 가 이 IP 를 일시 차단 (BLOCK_BACKOFF 동안 KRX 호출 금지)."""


_block = {"until": 0.0, "reason": None, "loaded": False}


def is_block_message(text):
    t = text or ""
    return any(p in t for p in BLOCK_PATTERNS)


def blocked_until(now=None):
    """차단 백오프가 끝나는 시각(ts) | 0. 재시작 직후엔 저장해 둔 값을 한 번 읽는다."""
    now = time.time() if now is None else now
    if not _block["loaded"]:
        _block["loaded"] = True
        try:
            saved = D["load_block"]() if D.get("load_block") else None
            if saved and (saved.get("until") or 0) > now:
                _block.update(until=float(saved["until"]), reason=saved.get("reason"))
        except Exception:
            pass
    return _block["until"] if _block["until"] > now else 0.0


def _mark_blocked(reason, now=None):
    now = time.time() if now is None else now
    _block.update(until=now + BLOCK_BACKOFF, reason=(reason or "")[:300], loaded=True)
    try:
        if D.get("save_block"):
            D["save_block"]({"until": _block["until"], "reason": _block["reason"]})
    except Exception:
        pass


def _rows(post, bld, screen, ref_code, data):
    """KRX getJsonData 1회 → OutBlock_1 목록 | None (HTTP 오류 · JSON 아님 · 'LOGOUT' 등 차단 응답).
    IP 차단 안내가 오면 KRXBlocked — 같은 배치의 나머지 요청도 보내지 않고 BLOCK_BACKOFF 동안 KRX 를 부르지 않는다."""
    if blocked_until():
        raise KRXBlocked(_block["reason"] or "KRX 접속 제한 백오프 중")
    r = post(URL, data={"bld": bld, "locale": "ko_KR", "share": "1", "money": "1", "csvxls_isNo": "false", **data},
             headers={"Referer": LOADER.format(screen=screen, code=ref_code), "Origin": ORIGIN, "X-Requested-With": "XMLHttpRequest",
                      "User-Agent": UA, "Accept": "application/json, text/javascript, */*; q=0.01",
                      "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.8"},
             timeout=TIMEOUT)
    if getattr(r, "status_code", 0) != 200:
        _note_fail(describe_response(r))
        if is_block_message(getattr(r, "text", "")):
            _mark_blocked(_diag["last_error"])
            raise KRXBlocked(_diag["last_error"])
        return None
    try:
        js = r.json()
    except Exception:
        _note_fail("JSON 아님 · " + describe_response(r))
        if is_block_message(getattr(r, "text", "")):
            _mark_blocked(_diag["last_error"])
            raise KRXBlocked(_diag["last_error"])
        return None
    rows = js.get("OutBlock_1") if isinstance(js, dict) else None
    return rows if isinstance(rows, list) else None


def _query(post, bld, screen, code, start, end):
    """종목별 조회 (예비 경로)."""
    return _rows(post, bld, screen, code, {"searchType": "2", "isuCd": isin(code), "strtDd": start, "endDd": end})


_diag = {"last_error": None, "last_error_at": None, "fnguide_error": None}


def _note_fail(msg):
    _diag["last_error"], _diag["last_error_at"] = msg, datetime.now(KST).isoformat(timespec="seconds")


# ════════════════════════════════════════════════════════════════════════════════
# 1순위: 전종목 일괄 조회 (요청 약 8건으로 코스피·코스닥 전 종목) — 종목별 수백 건 연속 호출로 KRX 가 막던 문제 방지
#   MDCSTAT30501_OUT (searchType=1, mktTpCd 1=코스피 2=코스닥, trdDd) → ISU_CD 별 BAL_QTY · LIST_SHRS
#   MDCSTAT30101_OUT (searchType=1, mktId STK/KSQ, trdDd)            → ISU_CD 별 TRDVAL_WT (공매도 거래대금 비중)
#   잔고는 T+2 공시라 오늘부터 거래일을 거꾸로 짚어 처음으로 자료가 있는 날을 기준일로 쓴다.
# ════════════════════════════════════════════════════════════════════════════════
_bulk = {"data": {}, "exp": 0.0, "as_of": None, "trade_as_of": None, "fetched_at": None, "loaded": False}
_bulk_lock = threading.Lock()
_per_lock = threading.Lock()          # 예비 종목별 조회는 한 번에 하나 + 간격
_per_last = [0.0]


def _trading_days_back(d, n):
    """d 에서 거래일 n 개 전 (d 가 휴일이어도 거래일만 셈)."""
    for _ in range(n):
        d = market_hours.prev_trading_day("KR", d)
    return d


def _latest_trading_days(today, k, skip=0):
    """오늘 포함 최근 거래일 k 개 (최신 먼저). skip: 앞에서 건너뛸 거래일 수 (잔고는 T+2 라 2)."""
    d = today if market_hours.is_trading_day("KR", today) else market_hours.prev_trading_day("KR", today)
    for _ in range(skip):
        d = market_hours.prev_trading_day("KR", d)
    out = [d]
    while len(out) < k:
        d = market_hours.prev_trading_day("KR", d)
        out.append(d)
    return out


def _bal_map(post, d):
    """그날 코스피+코스닥 잔고 {code: (qty, shares, amt)} — 둘 다 비면 {} (아직 공시 전)."""
    out = {}
    for mk in ("1", "2"):
        rows = _rows(post, BULK_BAL, "MDCSTAT305", "005930", {"searchType": "1", "mktTpCd": mk, "trdDd": d.strftime("%Y%m%d")})
        if rows is None:
            if not out:
                raise ConnectionError("KRX 일괄 조회 실패")
            continue
        for r in rows:
            c, q, sh = str(r.get("ISU_CD") or "").strip(), _num(r.get("BAL_QTY")), _num(r.get("LIST_SHRS"))
            if len(c) == 6 and q is not None and q >= 0 and sh and sh > 0:
                out[c] = (int(q), int(sh), _num(r.get("BAL_AMT")))
        if mk == "1" and not out:
            return {}                                   # 코스피가 비면 그날은 아직 공시 전 → 코스닥은 묻지 않음
    return out


def _trade_map(post, d):
    out = {}
    for mk in ("STK", "KSQ"):
        rows = _rows(post, BULK_TRD, "MDCSTAT301", "005930", {"searchType": "1", "mktId": mk, "trdDd": d.strftime("%Y%m%d"),
                                                             "inqCond": "STMFRTSCIFDRFS"})
        for r in rows or []:
            c = str(r.get("ISU_CD") or "").strip()
            wt, val, tot = _num(r.get("TRDVAL_WT")), _num(r.get("CVSRTSELL_TRDVAL")), _num(r.get("ACC_TRDVAL"))
            if wt is None and val is not None and tot:
                wt = val / tot * 100
            if len(c) == 6 and wt is not None and 0 <= wt <= 100:
                out[c] = wt
    return out


def trade_day(now_kst):
    """확정된 공매도 거래 자료가 있는 날: KRX 는 당일분을 밤 10시 이후 제공 → 그 전엔 직전 거래일."""
    today = now_kst.date()
    if market_hours.is_trading_day("KR", today) and now_kst.hour >= TRADE_READY_HOUR:
        return today
    return market_hours.prev_trading_day("KR", today)


def fetch_bulk(post, now=None):
    """전종목 잔고·변화·거래 비중 → {"data": {code: summary}, "as_of", "trade_as_of"}. 잔고 기준일을 못 찾으면 예외."""
    now_kst = datetime.fromtimestamp(time.time() if now is None else now, KST)
    base, cur = None, {}
    for d in _latest_trading_days(now_kst.date(), BULK_PROBE_DAYS, skip=BAL_LAG_DAYS):   # T+2 공시 → 그날부터 거꾸로
        cur = _bal_map(post, d)
        if cur:
            base = d
            break
    if not base:
        raise LookupError("최근 거래일 잔고 자료 없음")
    d1, d5 = _trading_days_back(base, 1), _trading_days_back(base, 5)
    prev1, prev5 = {}, {}
    try:
        prev1 = _bal_map(post, d1)
        prev5 = _bal_map(post, d5)
    except Exception:
        pass                                            # 변화량만 빠짐
    td, trade = trade_day(now_kst), {}
    try:
        trade = _trade_map(post, td)
        if not trade:                                   # 그날 자료가 아직 없으면 하루 전
            td = market_hours.prev_trading_day("KR", td)
            trade = _trade_map(post, td)
    except Exception:
        trade = {}

    def pct(m, c):
        v = m.get(c)
        return v[0] / v[1] * 100 if v else None
    data = {}
    for c, (q, sh, amt) in cur.items():
        p = q / sh * 100
        p1, p5 = pct(prev1, c), pct(prev5, c)
        lv, label = level_of(round(p, 2))
        t = trade.get(c)
        data[c] = {"available": True, "balance_pct": round(p, 2), "balance_qty": q,
                   "balance_amt": int(amt) if amt is not None else None, "listed_shares": sh,
                   "change_1d_pp": round(p - p1, 2) + 0.0 if p1 is not None else None,
                   "change_5d_pp": round(p - p5, 2) + 0.0 if p5 is not None else None,
                   "as_of": base.isoformat(), "as_of_label": base.strftime("%m.%d"),
                   "trade_pct": round(t, 1) if t is not None else None,
                   "trade_as_of": td.isoformat() if t is not None else None,
                   "trade_as_of_label": td.strftime("%m.%d") if t is not None else None,
                   "level": lv, "label": label, "source": "KRX"}
    return {"data": data, "as_of": base.isoformat(), "trade_as_of": td.isoformat() if trade else None}


def bulk_get(post=None, now=None, wait=20, background=True):
    """일괄 자료 (만료면 갱신 — 한 번에 하나만). 갱신이 실패하면 **마지막 성공 자료를 그대로** 쓰고 15분 뒤 다시,
    KRX 가 IP 를 차단했으면(KRXBlocked) BLOCK_BACKOFF(8시간) 뒤 다시."""
    now = time.time() if now is None else now
    post = post or _default_get()
    if not _bulk["loaded"]:
        _bulk["loaded"] = True
        try:                                            # 서버 재시작 직후: 저장해 둔 마지막 성공 자료(24시간 이내)
            saved = D["load"]() if D.get("load") else None
            if saved and saved.get("data") and now - (saved.get("fetched_ts") or 0) < STALE_MAX:
                _bulk.update(data=saved["data"], as_of=saved.get("as_of"), trade_as_of=saved.get("trade_as_of"),
                             fetched_at=saved.get("fetched_at"), exp=min(now + NEG_TTL, (saved.get("fetched_ts") or 0) + TTL))
        except Exception:
            pass
    if now < _bulk["exp"]:
        return _bulk["data"]
    bu = blocked_until(now)
    if bu:                                              # 차단 백오프 중: KRX 를 부르지 않고 있는 자료로
        _bulk["exp"] = max(_bulk["exp"], bu)
        return _bulk["data"]
    if _bulk["data"] and background:                    # 이미 자료가 있으면 갱신은 뒤에서 — 요청은 기다리지 않음
        if not _bulk_lock.locked():
            threading.Thread(target=bulk_get, kwargs={"post": post, "now": None, "background": False},
                             daemon=True, name="kr-short-bulk").start()
        return _bulk["data"]
    if not _bulk_lock.acquire(timeout=wait):
        return _bulk["data"]                            # 다른 요청이 갱신 중 → 지금 있는 자료로
    try:
        if now < _bulk["exp"]:
            return _bulk["data"]
        try:
            got = fetch_bulk(post, now)
        except KRXBlocked as e:
            _note_fail(f"KRX IP 접속 제한 — {BLOCK_BACKOFF // 3600}시간 호출 중단 · {str(e)[:220]}")
            _bulk["exp"] = max(now + BLOCK_BACKOFF, _block["until"])
            return _bulk["data"]
        except Exception as e:
            cause = _diag["last_error"] if _diag["last_error_at"] and _diag["last_error"] and not _diag["last_error"].startswith("일괄") else str(e)[:80]
            _note_fail(f"일괄 조회 실패 — {cause}")        # 원인(HTTP 코드·차단 응답)을 남김
            _bulk["exp"] = now + NEG_TTL                # 기존 자료 유지 (빈 값으로 덮지 않음)
            return _bulk["data"]
        if not got["data"]:
            _bulk["exp"] = now + NEG_TTL
            return _bulk["data"]
        _bulk.update(data=got["data"], as_of=got["as_of"], trade_as_of=got["trade_as_of"],
                     fetched_at=datetime.fromtimestamp(now, KST).isoformat(timespec="seconds"), exp=now + TTL)
        try:
            if D.get("save"):
                D["save"]({"data": got["data"], "as_of": got["as_of"], "trade_as_of": got["trade_as_of"],
                           "fetched_at": _bulk["fetched_at"], "fetched_ts": now})
        except Exception:
            pass
        return _bulk["data"]
    finally:
        _bulk_lock.release()


def status():
    """진단용: 일괄 자료 기준일·종목 수·마지막 오류·차단 백오프."""
    bu = blocked_until()
    return {"bulk_count": len(_bulk["data"]), "as_of": _bulk["as_of"], "trade_as_of": _bulk["trade_as_of"],
            "fetched_at": _bulk["fetched_at"], "next_refresh_in_sec": max(0, round(_bulk["exp"] - time.time())),
            "blocked_until": datetime.fromtimestamp(bu, KST).isoformat(timespec="seconds") if bu else None,
            "block_reason": _block["reason"] if bu else None, **_diag}


def _per_stock(code, post, now):
    """예비: 종목별 조회 (일괄 자료에 없는 종목만). 한 번에 하나씩 · 요청 간격 PER_STOCK_GAP 초. 차단 백오프 중이면 안 부름."""
    if blocked_until():
        return None
    today = datetime.fromtimestamp(now, KST).date()
    start, end = (today - timedelta(days=21)).strftime("%Y%m%d"), today.strftime("%Y%m%d")
    with _per_lock:
        gap = _per_last[0] + PER_STOCK_GAP - time.time()
        if gap > 0:
            time.sleep(gap)
        try:
            bal = parse_balance(_query(post, BLD_BAL, "MDCSTAT305", code, start, end))
            trd = []
            if bal:
                try:
                    trd = parse_trade(_query(post, BLD_TRD, "MDCSTAT301", code, (today - timedelta(days=10)).strftime("%Y%m%d"), end),
                                      now_kst=datetime.fromtimestamp(now, KST))
                except Exception:
                    trd = []
            return summarize(bal, trd)
        except Exception as e:
            _note_fail(f"종목별 조회 실패: {str(e)[:60]}")
            return None
        finally:
            _per_last[0] = time.time()


# ── 2순위: 에프앤가이드 대차잔고 (종목 상세에서만 · 스크리너 배치 금지) ─────────────────────────────
_fn_cache: "OrderedDict[str, tuple[float, dict | None]]" = OrderedDict()
_fn_lock = threading.Lock()


def parse_fnguide(text):
    """Snapshot HTML 의 snpBalanceChart(대차잔고비중, 주간) → {"lending_pct", "as_of"} | None."""
    import json as _json
    import re as _re
    m = _re.search(r'snpBalanceChart\s*:\s*(\{"header".*?\]\})\s*,', text or "", _re.S)
    if not m:
        return None
    try:
        rows = _json.loads(m.group(1)).get("data") or []
    except Exception:
        return None
    rows = [r for r in rows if _num(r.get("BALANCE_RT")) is not None and _date(r.get("TRD_DT"))]
    if not rows:
        return None
    last = max(rows, key=lambda r: _date(r["TRD_DT"]))
    v = _num(last["BALANCE_RT"])
    return {"lending_pct": round(v, 2), "as_of": _date(last["TRD_DT"])} if 0 <= v <= 100 else None


def _fnguide(code, get=None, now=None):
    """에프앤가이드 대차잔고 요약 | None. 정상 12시간 · 실패 10분 캐시. ETF 는 ETF 화면으로 이동(302) → None."""
    now = time.time() if now is None else now
    with _fn_lock:
        hit = _fn_cache.get(code)
        if hit and hit[0] > now:
            return hit[1]
    out = None
    try:
        if get is None:
            import requests
            get = requests.get
        r = get(FNGUIDE_URL.format(code=code), headers={"User-Agent": UA, "Accept-Language": "ko-KR,ko;q=0.9"},
                timeout=TIMEOUT, allow_redirects=False)
        if getattr(r, "status_code", 0) == 200:
            p = parse_fnguide(getattr(r, "text", ""))
            if p:
                out = {"available": True, "kind": "lending", "lending_pct": p["lending_pct"], "balance_pct": None,
                       "as_of": p["as_of"].isoformat(), "as_of_label": p["as_of"].strftime("%m.%d"),
                       "change_1d_pp": None, "change_5d_pp": None, "trade_pct": None, "trade_as_of": None, "trade_as_of_label": None,
                       "level": None, "label": "참고", "source": "FnGuide"}
        elif not (300 <= getattr(r, "status_code", 0) < 400):   # 3xx = ETF 등 대상 아님 (오류 아님)
            _diag["fnguide_error"] = describe_response(r, 80)
    except Exception as e:
        _diag["fnguide_error"] = f"FnGuide 실패: {str(e)[:60]}"
    with _fn_lock:
        _fn_cache[code] = (now + (FN_TTL if out else FN_NEG_TTL), out)
        _fn_cache.move_to_end(code)
        while len(_fn_cache) > MAX_ENTRIES:
            _fn_cache.popitem(last=False)
    return out


def get_short(ticker, post=None, now=None, fallback=True, fn_get=None):
    """→ 잔고 요약 dict 또는 {"available": False, "reason": ...}.
    1순위 전종목 일괄 자료(12시간, 실패 시 마지막 성공 자료 유지 · IP 차단이면 8시간 KRX 중단) → 일괄 자료를 아직 못 받았을 때만
    예비 ① KRX 종목별(한 번에 하나 · 1초 간격) ② 에프앤가이드 대차잔고(kind="lending", 12시간 · 실패 10분).
    fallback=False(스크리너 배치)면 예비를 전혀 쓰지 않는다 — KRX·에프앤가이드에 수백 건을 보내 재차단되지 않게."""
    if not is_supported(ticker):
        return {"available": False, "reason": "not_supported"}
    code = code_of(ticker)
    now = time.time() if now is None else now
    post = post or _default_get()
    data = bulk_get(post, now)
    if code in data:
        return data[code]
    with _lock:
        hit = _cache.get(code)
        if hit and hit[0] > now:
            _cache.move_to_end(code)
            return hit[1]
    res = _per_stock(code, post, now) if (not data and fallback) else None   # 일괄 자료에 없는 종목 = KRX 잔고 대상 아님 (ETF 등)
    if res is None and not data and fallback:
        fn = _fnguide(code, fn_get, now)                # 자체 캐시(12시간 · 실패 10분)
        if fn:
            return fn
    out = res or {"available": False, "reason": "not_listed" if data else "fetch_failed"}
    if not data and not fallback:
        return out                                      # 배치용 실패는 캐시하지 않음 (일괄 자료가 오면 바로 반영)
    with _lock:
        _cache[code] = (now + (TTL if (res or data) else NEG_TTL), out)
        _cache.move_to_end(code)
        while len(_cache) > MAX_ENTRIES:
            _cache.popitem(last=False)
    return out
