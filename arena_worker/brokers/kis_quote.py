"""한국투자증권 실전 조회키 시세 어댑터 (주문 기능 없음).

- 도메인 고정: REST https://openapi.koreainvestment.com:9443 · WS ws://ops.koreainvestment.com:21000 (평문).
- OAuth 토큰: 파일 캐시(0600). 유효 1일 · 6시간 안 재발급은 같은 토큰 → 만료 5분 전까지 재사용, 발급 시도는 61초에 1번.
- WS: 재연결마다 approval_key 새로 발급 · PINGPONG 은 같은 데이터로 pong · 다건(건수 필드) 파싱 ·
       재연결 / 미국 주간↔정규 세션 전환 때 현재 슬롯 전부 재구독 + T12 보류 (on_resubscribe 콜백).
- REST 예산: 주문 직전 호가 버킷 초당 6 · 2티어 폴링 버킷 초당 10 (실전 키 초당 20건 한도 안 — 프로브로 재확인).
- 종목 정보: 현재가(FHKST01010100) stck_mxpr · stck_llam = 당일 상·하한가,
             주식기본조회(CTPF1002R) cptt_trad_tr_psbl_yn = NXT 거래종목 여부 · etf_chas_erng_rt_dbnb = ETF 추적수익률 배수.

필드 이름 · 순서는 한투 공식 예제 저장소(open-trading-api, examples_llm) 기준. 실제 응답은 scripts/arena_probe_pr1.py 로 확인.
비밀 값(앱키 · 시크릿 · 토큰 · approval_key)은 어떤 로그 · 예외 메시지에도 넣지 않는다.
"""
import json
import logging
import os
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from arena_worker.config import redact
from arena_worker.tick_filter import dec

log = logging.getLogger("arena_worker.kis")

KST = timezone(timedelta(hours=9))

PATH_TOKEN = "/oauth2/tokenP"
PATH_APPROVAL = "/oauth2/Approval"
PATH_PRICE = "/uapi/domestic-stock/v1/quotations/inquire-price"
PATH_ORDERBOOK = "/uapi/domestic-stock/v1/quotations/inquire-asking-price-exp-ccn"
PATH_STOCK_INFO = "/uapi/domestic-stock/v1/quotations/search-stock-info"
PATH_US_PRICE = "/uapi/overseas-price/v1/quotations/price"

TR_PRICE = "FHKST01010100"
TR_ORDERBOOK = "FHKST01010200"
TR_STOCK_INFO = "CTPF1002R"
TR_US_PRICE = "HHDFS00000300"

WS_TR_KRX = "H0STCNT0"        # 국내 실시간 체결가 (KRX)
WS_TR_TOTAL = "H0UNCNT0"      # 국내 실시간 체결가 (통합 KRX+NXT) — NXT 상장 종목
WS_TR_US = "HDFSCNT0"         # 해외 실시간 (지연)체결가

# PR 2 실측 반영: 실전 키 버스트가 초당 ~5.5건에서 EGW00201 → 합계 5.0/s 로 안전 하향
ORDERBOOK_RATE = 3.0
POLL_RATE = 2.0
TOKEN_REUSE_MARGIN = 300
TOKEN_ISSUE_MIN_GAP = 61
HTTP_TIMEOUT = 5

# 국내 실시간 체결 컬럼 (H0STCNT0 · H0UNCNT0 공통 위치 — 21번 이름만 다름)
KR_COLS = {"code": 0, "hhmmss": 1, "price": 2, "qty": 12, "cum_vol": 13, "bsop_date": 33,
           "mkop": 34, "trht": 35, "hour_cls": 43}
# 해외 실시간 체결 (HDFSCNT0)
US_COLS = {"rsym": 0, "symb": 1, "kymd": 6, "khms": 7, "last": 11, "evol": 19, "tvol": 20}

US_EXCH_REGULAR = {"NAS": "NAS", "NYS": "NYS", "AMS": "AMS"}
US_EXCH_DAY = {"NAS": "BAQ", "NYS": "BAY", "AMS": "BAA"}        # 미국 주간거래 — 맨 앞 'R'

LEV_KW_KO = ("레버리지", "인버스", "곱버스", "선물인버스")
LEV_KW_EN = re.compile(r"(?<![A-Z0-9])(2X|3X|ULTRA|SHORT|BEAR|BULL 2X|BULL 3X)(?![A-Z0-9])")
ETF_BRANDS = ("KODEX", "TIGER", "KBSTAR", "RISE", "ACE", "ARIRANG", "HANARO", "SOL", "KOSEF", "PLUS",
              "TIMEFOLIO", "KIWOOM", "WOORI", "1Q", "BNK", "FOCUS", "TREX", "마이티", "히어로즈", "파워", "UNICORN")


class KisError(Exception):
    """메시지에 비밀 값이 들어가지 않게 만들 때 redact 를 거친다."""


# ── 토큰 버킷 ─────────────────────────────────────────
class TokenBucket:
    def __init__(self, rate, capacity=None, clock=time.monotonic):
        self.rate = float(rate)
        self.capacity = float(capacity if capacity is not None else rate)
        self.clock = clock
        self.tokens = self.capacity
        self.ts = clock()
        self.lock = threading.Lock()

    def _refill(self):
        now = self.clock()
        self.tokens = min(self.capacity, self.tokens + (now - self.ts) * self.rate)
        self.ts = now

    def try_acquire(self, n=1):
        with self.lock:
            self._refill()
            if self.tokens >= n:
                self.tokens -= n
                return True
            return False

    def available(self):
        with self.lock:
            self._refill()
            return int(self.tokens)

    def acquire(self, timeout=1.0, sleep=time.sleep):
        end = self.clock() + timeout
        while True:
            if self.try_acquire():
                return True
            if self.clock() >= end:
                return False
            sleep(min(0.05, max(0.0, end - self.clock())))


class RestBudget:
    """호가(주문 직전) 버킷과 2티어 폴링 버킷을 분리 — 폴링이 호가 예산을 먹지 않는다."""

    def __init__(self, clock=time.monotonic, orderbook_rate=ORDERBOOK_RATE, poll_rate=POLL_RATE):
        self.orderbook = TokenBucket(orderbook_rate, clock=clock)
        self.poll = TokenBucket(poll_rate, clock=clock)

    def plan_polls(self, items, last_tried=None):
        """items: [(ticker, stop_dist Decimal|None)] → 이번에 폴링할 티커 (버킷 토큰만큼).
        last_tried 없음: 손절 거리 가까운 순(예전 동작). last_tried {ticker: 마지막 폴링 시도 epoch} 있음 (M10):
        한 번도 안 한 종목 → 가장 오래전에 한 종목 순으로 돌아가며(기아 방지), 같은 시각이면 손절 거리 → 티커 순."""
        if last_tried is None:
            key = lambda x: (x[1] is None, x[1] if x[1] is not None else Decimal(0), x[0])  # noqa: E731
        else:
            key = lambda x: (last_tried.get(x[0], -1e18), x[1] is None,  # noqa: E731
                             x[1] if x[1] is not None else Decimal(0), x[0])
        order = sorted(items, key=key)
        out = []
        for t, _sd in order:
            if not self.poll.try_acquire():
                break
            out.append(t)
        return out


# ── OAuth 토큰 파일 캐시 ───────────────────────────────
def _parse_kst(s):
    try:
        return datetime.strptime(str(s).strip(), "%Y-%m-%d %H:%M:%S").replace(tzinfo=KST).timestamp()
    except Exception:
        return None


class TokenCache:
    def __init__(self, path, clock=time.time):
        self.path = os.path.expanduser(path)
        self.clock = clock
        self.lock = threading.Lock()

    def load(self):
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                return json.load(f) or {}
        except Exception:
            return {}

    def valid_token(self, now=None):
        now = self.clock() if now is None else now
        d = self.load()
        tok, exp = d.get("access_token"), d.get("expires_at")
        if tok and isinstance(exp, (int, float)) and exp - now > TOKEN_REUSE_MARGIN:
            return tok
        return None

    def last_issue(self):
        v = self.load().get("last_issue_attempt")
        return float(v) if isinstance(v, (int, float)) else 0.0

    def save(self, data):
        d = os.path.dirname(self.path)
        if d:
            os.makedirs(d, mode=0o700, exist_ok=True)
        tmp = self.path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f)
        finally:
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
        os.replace(tmp, self.path)
        os.chmod(self.path, 0o600)

    def mark_attempt(self, now):
        d = self.load()
        d["last_issue_attempt"] = now
        self.save(d)


# ── 레버리지 · 인버스 ETF 판별 ─────────────────────────
def _mult(v):
    try:
        x = dec(str(v).strip())
        return x if x.is_finite() else None
    except Exception:
        return None


def classify_leverage(name, info=None):
    """→ (is_leveraged_or_inverse, is_eligible, reason).
    이름 키워드(한글은 부분 일치 · 영문은 단어 경계) 또는 ETF 배수 ≠ 1 이면 레버리지/인버스로 분류한다.
    M18 부터 레버리지 · 인버스 · 배수 미확인(액티브 · 채권 · 신규 상장) ETF 도 거래 허용 — is_eligible 은 항상 True,
    is_leveraged_or_inverse · reason 은 분류 · 참고용."""
    info = info or {}
    nm = str(name or "")
    up = nm.upper()
    if any(k in nm for k in LEV_KW_KO) or LEV_KW_EN.search(up):
        return True, True, "name_keyword"
    m = _mult(info.get("etf_chas_erng_rt_dbnb"))
    if m is not None and m != 0:
        if m < 0 or abs(m) != 1:
            return True, True, "etf_multiplier"
    is_etf = str(info.get("etf_dvsn_cd") or "").strip() not in ("", "0", "00") \
        or any(up.startswith(b) for b in ETF_BRANDS)
    if is_etf:
        if m is None or m == 0:
            return False, True, "etf_type_unknown"
        return False, True, "etf_1x"
    return False, True, "stock"


# ── NXT 상장 여부 (마지막 성공 값 유지) ──────────────────
class NxtRegistry:
    def __init__(self):
        self.data = {}           # ticker → {"v": bool, "date": "YYYY-MM-DD"}
        self.lock = threading.Lock()

    def update(self, ticker, value, date):
        with self.lock:
            self.data[ticker] = {"v": bool(value), "date": date}

    def get(self, ticker, failed_today=False):
        """→ (is_nxt_listed, nxt_source). 한 번도 확인 못 한 종목만 (False, 'never')."""
        with self.lock:
            d = self.data.get(ticker)
        if not d:
            return False, "never"
        return d["v"], (f"stale:{d['date']}" if failed_today else f"kis:{d['date']}")


# ── WS 메시지 파싱 ─────────────────────────────────────
def parse_ws_message(raw):
    """→ {"kind": "ping"|"system"|"data"|"encrypted"|"unknown", ...}. 다건은 건수 필드로 나눈다."""
    if not raw:
        return {"kind": "unknown"}
    if raw[0] in ("0", "1"):
        parts = raw.split("|", 3)
        if len(parts) < 4:
            return {"kind": "unknown"}
        if parts[0] == "1":
            return {"kind": "encrypted", "tr_id": parts[1]}
        try:
            n = max(1, int(parts[2]))
        except ValueError:
            n = 1
        fields = parts[3].split("^")
        width = len(fields) // n if n else len(fields)
        if width <= 0:
            return {"kind": "unknown"}
        recs = [fields[i * width:(i + 1) * width] for i in range(n)]
        return {"kind": "data", "tr_id": parts[1], "count": n, "records": recs}
    try:
        j = json.loads(raw)
    except ValueError:
        return {"kind": "unknown"}
    h = j.get("header") or {}
    if h.get("tr_id") == "PINGPONG":
        return {"kind": "ping"}
    body = j.get("body") or {}
    return {"kind": "system", "tr_id": h.get("tr_id"), "tr_key": h.get("tr_key"),
            "ok": str(body.get("rt_cd")) == "0", "msg": str(body.get("msg1") or "")[:80]}


def _kst_epoch(ymd, hms):
    try:
        return datetime.strptime(f"{ymd}{hms[:6]}", "%Y%m%d%H%M%S").replace(tzinfo=KST).timestamp()
    except Exception:
        return None


def kr_session_of(hhmmss):
    """국내 체결 시각(KST) → 필터 세션. 09:00~15:30 정규(종가 단일가 15:20~ 는 예상가 코드로 걸러짐) ·
    16:00~18:00 KRX 시간외 단일가 · 그 밖 NXT 장외."""
    hm = hhmmss[:4]
    if "0900" <= hm < "1530":
        return "regular"
    if "1600" <= hm < "1800":
        return "after_single"
    return "extended"


def kr_tick_from_record(rec, recv_ts, tr_id=WS_TR_KRX):
    """국내 체결 레코드 → tick dict. HOUR_CLS_CODE ≠ '0' (장전·장후·VI 예상가) 는 is_expected."""
    try:
        code = rec[KR_COLS["code"]]
        hms = rec[KR_COLS["hhmmss"]]
        ymd = rec[KR_COLS["bsop_date"]] if len(rec) > KR_COLS["bsop_date"] else ""
        ts = _kst_epoch(ymd, hms) if ymd else None
        if ts is None:
            d = datetime.fromtimestamp(recv_ts, KST).strftime("%Y%m%d")
            ts = _kst_epoch(d, hms) or recv_ts
        hour_cls = rec[KR_COLS["hour_cls"]] if len(rec) > KR_COLS["hour_cls"] else "0"
        session = kr_session_of(hms)
        return {
            "code": code,
            "ts": ts,
            "recv_ts": recv_ts,
            "price": rec[KR_COLS["price"]],
            "qty": rec[KR_COLS["qty"]],
            "cum_vol": rec[KR_COLS["cum_vol"]],
            "is_expected": hour_cls not in ("0", "", None),
            "session": session,
            "halted": (rec[KR_COLS["trht"]] == "Y") if len(rec) > KR_COLS["trht"] else None,
        }
    except (IndexError, TypeError):
        return None


def us_tick_from_record(rec, recv_ts, session="regular"):
    try:
        ts = _kst_epoch(rec[US_COLS["kymd"]], rec[US_COLS["khms"]]) or recv_ts
        return {"code": rec[US_COLS["symb"]], "ts": ts, "recv_ts": recv_ts, "price": rec[US_COLS["last"]],
                "qty": rec[US_COLS["evol"]], "cum_vol": rec[US_COLS["tvol"]], "is_expected": False,
                "session": session}
    except (IndexError, TypeError):
        return None


def us_tr_key(symbol, exchange="NAS", day=False):
    ex = (exchange or "NAS").upper()
    if day:
        return "R" + US_EXCH_DAY.get(ex, "BAQ") + symbol.upper()
    return "D" + US_EXCH_REGULAR.get(ex, "NAS") + symbol.upper()


def kr_code(ticker):
    t = str(ticker).upper()
    for suf in (".KS", ".KQ"):
        if t.endswith(suf):
            return t[: -len(suf)]
    return t


# ── REST 클라이언트 ────────────────────────────────────
class KisQuoteClient:
    def __init__(self, cfg, http=None, clock=time.time, token_cache=None, budget=None):
        if http is None:
            import requests as http      # 지연 import — 테스트는 가짜 http 를 넣는다
        self.cfg = cfg
        self.http = http
        self.clock = clock
        self.cache = token_cache or TokenCache(cfg.token_cache_path, clock=clock)
        self.budget = budget or RestBudget(orderbook_rate=getattr(cfg, "rest_orderbook_rate", ORDERBOOK_RATE),
                                           poll_rate=getattr(cfg, "rest_poll_rate", POLL_RATE))
        self.nxt = NxtRegistry()
        self._tok_lock = threading.Lock()
        self._token = None
        self._approval = None

    def _secrets(self):
        return [s for s in (self.cfg.kis_app_key, self.cfg.kis_app_secret, self._token, self._approval) if s]

    def _err(self, where, e):
        return KisError(f"{where}: {redact(e, self._secrets())}")

    # 토큰
    def access_token(self):
        with self._tok_lock:
            now = self.clock()
            tok = self.cache.valid_token(now)
            if tok:
                self._token = tok
                return tok
            if now - self.cache.last_issue() < TOKEN_ISSUE_MIN_GAP:
                raise KisError("token: issue throttled (1/min)")
            self.cache.mark_attempt(now)
            try:
                r = self.http.post(self.cfg.rest_base + PATH_TOKEN, timeout=HTTP_TIMEOUT,
                                   headers={"content-type": "application/json"},
                                   data=json.dumps({"grant_type": "client_credentials",
                                                    "appkey": self.cfg.kis_app_key,
                                                    "appsecret": self.cfg.kis_app_secret}))
                if r.status_code != 200:
                    raise KisError(f"HTTP {r.status_code}")
                j = r.json()
            except KisError as e:
                raise self._err("token", e)
            except Exception as e:
                raise self._err("token", type(e).__name__)
            tok = j.get("access_token")
            if not tok:
                raise KisError("token: empty")
            exp = _parse_kst(j.get("access_token_token_expired")) or (now + int(j.get("expires_in") or 86400))
            d = self.cache.load()
            d.update({"access_token": tok, "expires_at": exp, "issued_at": now})
            self.cache.save(d)
            self._token = tok
            return tok

    def approval_key(self):
        """WS 접속키 — 재연결마다 새로 발급 (값은 메모리에만)."""
        try:
            r = self.http.post(self.cfg.rest_base + PATH_APPROVAL, timeout=HTTP_TIMEOUT,
                               headers={"content-type": "application/json"},
                               data=json.dumps({"grant_type": "client_credentials",
                                                "appkey": self.cfg.kis_app_key,
                                                "secretkey": self.cfg.kis_app_secret}))
            if r.status_code != 200:
                raise KisError(f"HTTP {r.status_code}")
            k = (r.json() or {}).get("approval_key")
        except KisError as e:
            raise self._err("approval", e)
        except Exception as e:
            raise self._err("approval", type(e).__name__)
        if not k:
            raise KisError("approval: empty")
        self._approval = k
        return k

    def _get(self, path, tr_id, params, bucket=None, wait=1.0):
        if bucket is not None and not bucket.acquire(timeout=wait):
            raise KisError("budget: rate limited")
        tok = self.access_token()
        headers = {"content-type": "application/json; charset=utf-8", "authorization": f"Bearer {tok}",
                   "appkey": self.cfg.kis_app_key, "appsecret": self.cfg.kis_app_secret,
                   "tr_id": tr_id, "custtype": "P"}
        try:
            r = self.http.get(self.cfg.rest_base + path, headers=headers, params=params, timeout=HTTP_TIMEOUT)
            if r.status_code != 200:
                code = ""
                try:                                    # 초당 한도 초과는 HTTP 500 + msg_cd EGW00201 로 오기도 함
                    code = str((r.json() or {}).get("msg_cd") or "")[:16]
                except Exception:
                    pass
                raise KisError(f"HTTP {r.status_code} {code}".strip())
            j = r.json()
        except KisError as e:
            raise self._err(tr_id, e)
        except Exception as e:
            raise self._err(tr_id, type(e).__name__)
        if str(j.get("rt_cd", "0")) != "0":
            raise KisError(f"{tr_id}: {str(j.get('msg_cd') or '')} {redact(j.get('msg1') or '', self._secrets())}"[:200])
        return j

    def inquire_price(self, code, bucket=None):
        return (self._get(PATH_PRICE, TR_PRICE, {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": code},
                          bucket=bucket) or {}).get("output") or {}

    def orderbook(self, code):
        """주문 직전 호가 — 호가 전용 버킷(초당 6)."""
        j = self._get(PATH_ORDERBOOK, TR_ORDERBOOK, {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": code},
                      bucket=self.budget.orderbook)
        o = j.get("output1") or {}
        return {"ask1": o.get("askp1"), "bid1": o.get("bidp1"),
                "ask1_qty": o.get("askp_rsqn1"), "bid1_qty": o.get("bidp_rsqn1"),
                "hour": o.get("aspr_acpt_hour")}

    def stock_info(self, code, bucket=None):
        return (self._get(PATH_STOCK_INFO, TR_STOCK_INFO, {"PRDT_TYPE_CD": "300", "PDNO": code},
                          bucket=bucket) or {}).get("output") or {}

    def us_price(self, symbol, exchange="NAS", bucket=None):
        o = (self._get(PATH_US_PRICE, TR_US_PRICE, {"AUTH": "", "EXCD": (exchange or "NAS").upper(),
                                                    "SYMB": symbol.upper()}, bucket=bucket) or {}).get("output") or {}
        return o

    # 종목 정보
    def instrument_info(self, ticker, now=None, bucket=None):
        """국내 종목 → NXT · 당일 상하한가 · 레버리지/인버스 판별. 실패한 부분은 이전 값/None 으로 채운다.
        limit_price_date 는 KST 거래일 08:00 이후 받은 상·하한가에만 붙인다 (그 전에는 전일 값일 수 있어 None)."""
        now = self.clock() if now is None else now
        kst = datetime.fromtimestamp(now, KST)
        today = kst.strftime("%Y-%m-%d")
        code = kr_code(ticker)
        out = {"ticker": ticker, "is_nxt_listed": False, "upper_limit_price": None, "lower_limit_price": None,
               "limit_price_date": None, "is_leveraged_or_inverse": False, "is_eligible": False,
               "eligibility_reason": "unknown", "nxt_source": "never", "name": None, "errors": []}
        info = {}
        try:
            info = self.stock_info(code, bucket=bucket)
            self.nxt.update(ticker, str(info.get("cptt_trad_tr_psbl_yn") or "").upper() == "Y", today)
            out["is_nxt_listed"], out["nxt_source"] = self.nxt.get(ticker)
        except KisError as e:
            out["errors"].append(str(e))
            out["is_nxt_listed"], out["nxt_source"] = self.nxt.get(ticker, failed_today=True)
        name = info.get("prdt_abrv_name") or info.get("prdt_name") or ""
        out["name"] = name or None
        try:
            p = self.inquire_price(code, bucket=bucket)
            up, lo = _mult(p.get("stck_mxpr")), _mult(p.get("stck_llam"))
            if up and lo and up > 0 and lo > 0:
                out["upper_limit_price"], out["lower_limit_price"] = str(up), str(lo)
                if kst.hour >= 8:
                    out["limit_price_date"] = today
        except KisError as e:
            out["errors"].append(str(e))
        if info:
            lev, ok, why = classify_leverage(name, info)
            out.update({"is_leveraged_or_inverse": lev, "is_eligible": ok, "eligibility_reason": why})
        else:
            lev, _ok, why = classify_leverage(name, {})
            out.update({"is_leveraged_or_inverse": lev, "is_eligible": False,
                        "eligibility_reason": "name_keyword" if lev else "info_unavailable"})
        return out


# ── WS 클라이언트 ─────────────────────────────────────
class KisWsClient:
    """한투 실시간 WS (websocket-client, 스레드 1개). 구독 목록은 subscriptions 로 갱신 — 루프 스레드가 보냄.
    on_records(tr_id, records, recv_ts) · on_resubscribe(tr_keys, reason) 콜백."""

    RECONNECT_MIN, RECONNECT_MAX = 2.0, 60.0

    def __init__(self, cfg, rest, on_records, on_resubscribe=None, clock=time.time):
        self.cfg = cfg
        self.rest = rest
        self.on_records = on_records
        self.on_resubscribe = on_resubscribe
        self.clock = clock
        self.lock = threading.Lock()
        self.wanted = {}            # (tr_id, tr_key) → True
        self.active = set()
        self.connected = False
        self.last_error = None
        self.reconnects = 0
        self._stop = threading.Event()
        self._thread = None
        self._ws = None

    def set_subscriptions(self, pairs):
        with self.lock:
            self.wanted = {p: True for p in pairs}

    def resubscribe_all(self, reason="session_change"):
        """세션 전환 — 연결은 그대로, 현재 목록을 해제 후 다시 등록 (루프 스레드가 처리)."""
        with self.lock:
            self.active = set()
        if self.on_resubscribe:
            self.on_resubscribe([k for (_tr, k) in self.wanted], reason)

    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="kis-ws", daemon=True)
            self._thread.start()

    def stop(self):
        self._stop.set()

    def _msg(self, approval, tr_id, tr_key, tr_type):
        return json.dumps({"header": {"approval_key": approval, "custtype": "P", "tr_type": tr_type,
                                      "content-type": "utf-8"},
                           "body": {"input": {"tr_id": tr_id, "tr_key": tr_key}}})

    def _sync(self, ws, approval):
        with self.lock:
            want = set(self.wanted)
            have = set(self.active)
        for tr_id, key in have - want:
            ws.send(self._msg(approval, tr_id, key, "2"))
            with self.lock:
                self.active.discard((tr_id, key))
        for tr_id, key in want - have:
            ws.send(self._msg(approval, tr_id, key, "1"))
            with self.lock:
                self.active.add((tr_id, key))

    def _run(self):
        try:
            import websocket          # websocket-client
        except ImportError:
            self.last_error = "websocket-client not installed"
            return
        backoff = self.RECONNECT_MIN
        while not self._stop.is_set():
            ws = None
            try:
                approval = self.rest.approval_key()
                ws = websocket.create_connection(self.cfg.ws_url, timeout=10)
                ws.settimeout(1.0)
                self._ws = ws
                with self.lock:
                    self.active = set()
                    keys = [k for (_tr, k) in self.wanted]
                self.connected = True
                if self.reconnects and self.on_resubscribe:
                    self.on_resubscribe(keys, "reconnect")
                backoff = self.RECONNECT_MIN
                while not self._stop.is_set():
                    self._sync(ws, approval)
                    try:
                        raw = ws.recv()
                    except websocket.WebSocketTimeoutException:
                        continue
                    if not raw:
                        raise KisError("closed")
                    m = parse_ws_message(raw)
                    if m["kind"] == "ping":
                        ws.pong(raw)
                    elif m["kind"] == "data":
                        self.on_records(m["tr_id"], m["records"], self.clock())
                    elif m["kind"] == "system" and not m["ok"]:
                        log.warning("kis ws system msg tr=%s ok=False msg=%s", m.get("tr_id"), m.get("msg"))
            except Exception as e:
                self.last_error = redact(type(e).__name__ + ":" + str(e), self.rest._secrets())
                log.warning("kis ws error: %s", self.last_error)
            finally:
                self.connected = False
                self._ws = None
                if ws is not None:
                    try:
                        ws.close()
                    except Exception:
                        pass
            self.reconnects += 1
            self._stop.wait(backoff)
            backoff = min(self.RECONNECT_MAX, backoff * 2)
