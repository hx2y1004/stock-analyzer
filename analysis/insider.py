"""내부자 매수 · 매도 분류와 종목 상세용 최근 내부자 거래.

분류(네트워크 없음) — 공시 레이더(disclosures.py)와 종목 상세가 같은 기준을 쓴다.
  한국 (OpenDART elestock.json 1행 = 임원·주요주주 1명의 보고 1건)
    · 증감 주수(sp_stock_lmp_irds_cnt) 양수 → 내부자 매수, 음수 → 내부자 매도
    · 노이즈 제외: 추정 금액(|증감 주수| × 현재가) 1억 원 이상 **또는** 지분율 증감(sp_stock_lmp_irds_rate) |0.05%p| 이상만
  미국 (SEC Form 4 장내 매도 'S')
    · 단일 신고 매도 금액 $1M 이상 · 그 보고자 보유 지분 10% 이상 처분 · 최근 14일 안에 다른 내부자까지 2명 이상 매도(집중 매도)
      중 하나라도 맞으면 '내부자 매도'. 매수(P)는 기존처럼 모두.

종목 상세 (/api/stock/<ticker>/insider)
  · 한국: elestock.json (정상 6시간 · 실패 15분 음성 캐시 · 타임아웃 4초 · 200종목 LRU) — 최근 90일, 위 필터 통과분
  · 미국: yfinance insider_transactions (같은 캐시 규칙) — 매수 전부 + 매도는 $1M 이상 또는 14일 집중 매도
"""
from __future__ import annotations

import re
import threading
import time
from collections import OrderedDict
from datetime import date, datetime, timedelta

KR_MIN_KRW = 100_000_000          # 1억 원
KR_MIN_RATE = 0.05                # 지분율 증감 0.05%p
US_MIN_USD = 1_000_000            # $1M
US_STAKE_PCT = 10.0               # 보유 지분 10% 이상 처분
CLUSTER_DAYS = 14                 # 집중 매도: 14일 안에
CLUSTER_MIN = 2                   # 서로 다른 내부자 2명 이상
SELL_LOG_DAYS = 30                # 집중 매도 판정용 매도 이력 보관
SELL_LOG_MAX = 4000

DETAIL_TTL = 6 * 3600
DETAIL_NEG_TTL = 15 * 60
DETAIL_TIMEOUT = 4
DETAIL_DAYS = 90
DETAIL_LIMIT = 8
DETAIL_CAP = 200


# ── 공용 ─────────────────────────────────────────────────────────────────────────
def to_int(v):
    """'1,234' · '-500' · '+30' → int, '-'·빈 값 → None."""
    t = re.sub(r"[,\s]", "", str(v if v is not None else ""))
    if not re.fullmatch(r"[+-]?\d+(?:\.\d+)?", t):
        return None
    return int(float(t))


def to_float(v):
    t = re.sub(r"[,\s%]", "", str(v if v is not None else ""))
    if not re.fullmatch(r"[+-]?\d*\.?\d+", t):
        return None
    return float(t)


def clean(v):
    t = str(v or "").strip()
    return "" if t in ("-", "없음", "해당없음", "해당사항없음") else t


def fmt_krw(v):
    if v is None:
        return ""
    a = abs(v)
    if a >= 1e12:
        return f"{a / 1e12:,.1f}조 원"
    if a >= 1e8:
        return f"{a / 1e8:,.1f}억 원"
    if a >= 1e4:
        return f"{a / 1e4:,.0f}만 원"
    return f"{a:,.0f}원"


def fmt_usd(v):
    if v is None:
        return ""
    a = abs(v)
    if a >= 1e9:
        return f"${a / 1e9:,.2f}B"
    if a >= 1e6:
        return f"${a / 1e6:,.1f}M"
    if a >= 1e3:
        return f"${a / 1e3:,.0f}K"
    return f"${a:,.0f}"


# ── 한국: elestock.json 1행 분류 ────────────────────────────────────────────────
def kr_change(row, price=None):
    """elestock 1행 → {"side": buy|sell, shares, rate_delta, rate, est_krw, who, position, date, rcept_no, reasons} | None.
    증감 0 · 필터(1억 원 또는 0.05%p) 미달이면 None. 현재가를 모르면 지분율 기준만 본다."""
    irds = to_int(row.get("sp_stock_lmp_irds_cnt"))
    if not irds:
        return None
    rate_d = to_float(row.get("sp_stock_lmp_irds_rate"))
    est = abs(irds) * price if price else None
    reasons = []
    if est is not None and est >= KR_MIN_KRW:
        reasons.append("1억 원 이상")
    if rate_d is not None and abs(rate_d) >= KR_MIN_RATE - 1e-9:
        reasons.append("지분 0.05%p 이상")
    if not reasons:
        return None
    side = "buy" if irds > 0 else "sell"
    if rate_d is not None:                     # 지분율 증감 부호는 주수 방향에 맞춘다 (보고서마다 부호 표기가 섞여 있음)
        rate_d = abs(rate_d) if side == "buy" else -abs(rate_d)
    pos = clean(row.get("isu_exctv_ofcps")) or clean(row.get("isu_main_shrholdr")) or "임원·주요주주"
    d = None
    try:
        d = datetime.strptime(str(row.get("rcept_dt") or "").replace("-", "")[:8], "%Y%m%d").date()
    except ValueError:
        pass
    return {"side": side, "shares": irds, "rate_delta": rate_d, "rate": to_float(row.get("sp_stock_lmp_rate")),
            "est_krw": est, "who": clean(row.get("repror")), "position": pos, "date": d,
            "rcept_no": str(row.get("rcept_no") or ""), "reasons": reasons}


def kr_summary(c):
    """'+12,345주 (추정 약 12.3억 원, 지분 +0.06%p → 1.23%)'"""
    extra = [f"추정 약 {fmt_krw(c['est_krw'])}" if c.get("est_krw") is not None else "",
             (f"지분 {c['rate_delta']:+.2f}%p" + (f" → {c['rate']:g}%" if c.get("rate") is not None else ""))
             if c.get("rate_delta") is not None else (f"지분 {c['rate']:g}%" if c.get("rate") is not None else "")]
    extra = ", ".join(x for x in extra if x)
    return f"{c['shares']:+,}주" + (f" ({extra})" if extra else "")


# ── 미국: Form 4 매도 분류 · 집중 매도 이력 ────────────────────────────────────────
def us_sell_reasons(value, stake_pct, cluster_n):
    """→ 사유 목록 (빈 목록이면 노이즈). value: 이번 신고 매도 금액 USD, stake_pct: 보유 지분 중 처분 %, cluster_n: 14일 안 매도 내부자 수."""
    r = []
    if value is not None and value >= US_MIN_USD:
        r.append(f"{fmt_usd(value)} 매도")
    if stake_pct is not None and stake_pct >= US_STAKE_PCT:
        r.append(f"보유 {stake_pct:.0f}% 처분")
    if cluster_n >= CLUSTER_MIN:
        r.append(f"{CLUSTER_DAYS}일 내 {cluster_n}명 집중 매도")
    return r


def _d(v):
    if isinstance(v, date):
        return v
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


class SellLog:
    """종목별 최근 내부자 매도(필터 미달 소액 포함) — 집중 매도 판정용. JSON 으로 저장·복원 (재시작에도 유지)."""

    def __init__(self):
        self.rows = {}          # ticker -> [{"owner", "date", "value", "acc"}]
        self.lock = threading.Lock()
        self.dirty = False

    def load(self, data):
        with self.lock:
            self.rows = {t: [dict(x) for x in v] for t, v in (data or {}).items() if isinstance(v, list)}

    def dump(self):
        with self.lock:
            self.dirty = False
            return {t: list(v) for t, v in self.rows.items() if v}

    def add(self, ticker, owner, d, value=None, acc=None, today=None):
        d = _d(d)
        if not d or not owner:
            return
        t = ticker.upper()
        with self.lock:
            lst = self.rows.setdefault(t, [])
            if acc and any(x.get("acc") == acc and x.get("owner") == owner for x in lst):
                return
            lst.append({"owner": owner.strip().upper(), "date": d.isoformat(), "value": value, "acc": acc})
            cut = (today or date.today()) - timedelta(days=SELL_LOG_DAYS)
            self.rows[t] = [x for x in lst if (_d(x["date"]) or cut) >= cut]
            total = sum(len(v) for v in self.rows.values())
            if total > SELL_LOG_MAX:                   # 오래된 것부터
                allr = sorted(((x["date"], tk, i) for tk, v in self.rows.items() for i, x in enumerate(v)))
                drop = {(tk, i) for _, tk, i in allr[:total - SELL_LOG_MAX]}
                self.rows = {tk: [x for i, x in enumerate(v) if (tk, i) not in drop] for tk, v in self.rows.items()}
            self.dirty = True

    def owners_near(self, ticker, d, days=CLUSTER_DAYS):
        """d 기준 앞뒤 days 일 안에 매도한 서로 다른 내부자 이름 집합."""
        d = _d(d)
        if not d:
            return set()
        with self.lock:
            return {x["owner"] for x in self.rows.get(ticker.upper(), [])
                    if _d(x["date"]) and abs((_d(x["date"]) - d).days) <= days}


# ── 종목 상세용 캐시 (정상 6시간 · 실패 15분 · 200종목 LRU) ─────────────────────────────
_cache = OrderedDict()           # key -> (expires, value)
_clock = threading.Lock()


def cached(key, fn, now=None):
    now = time.time() if now is None else now
    with _clock:
        hit = _cache.get(key)
        if hit and hit[0] > now:
            _cache.move_to_end(key)
            return hit[1]
    try:
        val = fn()
        ttl = DETAIL_TTL if val is not None else DETAIL_NEG_TTL
    except Exception:
        val, ttl = None, DETAIL_NEG_TTL
    with _clock:
        _cache[key] = (now + ttl, val)
        _cache.move_to_end(key)
        while len(_cache) > DETAIL_CAP:
            _cache.popitem(last=False)
    return val


def kr_recent_from_rows(rows, price=None, today=None, days=DETAIL_DAYS, limit=DETAIL_LIMIT):
    """elestock 행 목록 → 최근 days 일 필터 통과 거래 (최신 먼저)."""
    today = today or date.today()
    out = []
    for r in rows or []:
        c = kr_change(r, price)
        if not c or not c["date"] or (today - c["date"]).days > days or c["date"] > today + timedelta(days=1):
            continue
        out.append({"date": c["date"].isoformat(), "side": c["side"], "who": c["who"] or "임원·주요주주",
                    "role": c["position"], "shares": c["shares"], "value": c["est_krw"], "value_text": fmt_krw(c["est_krw"]) if c["est_krw"] else "",
                    "rate_delta": c["rate_delta"], "rate": c["rate"], "reasons": c["reasons"],
                    "url": f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={c['rcept_no']}" if c["rcept_no"] else None})
    out.sort(key=lambda x: (x["date"], x["url"] or ""), reverse=True)
    return out[:limit]


def kr_fetch_rows(key, corp_code, get, timeout=DETAIL_TIMEOUT, keep_days=DETAIL_DAYS + 7, today=None):
    """elestock.json → 최근 keep_days 일 행만 (메모리 절약). 오류 → 예외 (호출 쪽 cached 가 15분 음성 캐시)."""
    r = get("https://opendart.fss.or.kr/api/elestock.json", params={"crtfc_key": key, "corp_code": corp_code}, timeout=timeout)
    j = r.json()
    st = str(j.get("status") or "")
    if st == "013":
        return []
    if st != "000":
        raise RuntimeError(f"DART elestock {st}")
    cut = ((today or date.today()) - timedelta(days=keep_days)).strftime("%Y%m%d")
    keep = ("rcept_no", "rcept_dt", "repror", "isu_exctv_ofcps", "isu_main_shrholdr", "sp_stock_lmp_cnt",
            "sp_stock_lmp_irds_cnt", "sp_stock_lmp_rate", "sp_stock_lmp_irds_rate")
    return [{k: x.get(k) for k in keep} for x in (j.get("list") or [])
            if str(x.get("rcept_dt") or "").replace("-", "")[:8] >= cut]


def _txt_of(r, cols):
    return " ".join(str(r.get(c, "") or "") for c in cols).lower()


def us_recent_from_df(df, today=None, days=DETAIL_DAYS, limit=DETAIL_LIMIT):
    """yfinance insider_transactions → 매수 전부 + 매도는 $1M 이상 또는 14일 집중 매도 (최신 먼저).
    yfinance 에는 거래 후 보유 주식 수가 없어 '보유 10% 처분'은 공시 레이더(SEC Form 4) 쪽에서만 판정한다."""
    import pandas as pd
    if df is None or getattr(df, "empty", True):
        return []
    pick = lambda names: next((c for c in names if c in df.columns), None)
    date_col = pick(["Start Date", "startDate", "Date"])
    text_cols = [c for c in ("Transaction", "transactionText", "Text", "Type") if c in df.columns]
    if not date_col or not text_cols:
        return []
    val_col, sh_col = pick(["Value", "valueAtTransaction"]), pick(["Shares", "shares"])
    who_col, pos_col = pick(["Insider", "filerName", "Name"]), pick(["Position", "filerRelation", "Relation"])
    today = today or date.today()
    rows = []
    for _, r in df.iterrows():
        txt = _txt_of(r, text_cols)
        side = "buy" if ("purchase" in txt or re.search(r"\bbuy\b", txt)) else "sell" if re.search(r"\b(sale|sell|sold)\b", txt) else None
        if not side:
            continue                                   # 옵션 행사 · 증여 · 보상 지급 등은 제외
        d = pd.to_datetime(r.get(date_col), errors="coerce")
        if pd.isna(d):
            continue
        d = d.tz_localize(None).date() if getattr(d, "tzinfo", None) else d.date()
        if (today - d).days > days or d > today:
            continue
        def num(c):
            try:
                v = float(r.get(c)) if c else None
                return v if v == v else None
            except (TypeError, ValueError):
                return None
        rows.append({"date": d, "side": side, "who": str(r.get(who_col) or "").strip()[:80] if who_col else "",
                     "role": str(r.get(pos_col) or "").strip()[:60] if pos_col else "", "shares": num(sh_col), "value": num(val_col)})
    out = []
    for x in rows:
        reasons = []
        if x["side"] == "sell":
            near = {y["who"].upper() for y in rows if y["side"] == "sell" and y["who"] and abs((y["date"] - x["date"]).days) <= CLUSTER_DAYS}
            reasons = us_sell_reasons(x["value"], None, len(near))
            if not reasons:
                continue
        out.append({"date": x["date"].isoformat(), "side": x["side"], "who": x["who"] or "내부자", "role": x["role"],
                    "shares": -abs(x["shares"]) if x["side"] == "sell" and x["shares"] else x["shares"],
                    "value": x["value"], "value_text": fmt_usd(x["value"]) if x["value"] else "",
                    "rate_delta": None, "rate": None, "reasons": reasons, "url": None})
    out.sort(key=lambda x: x["date"], reverse=True)
    return out[:limit]
