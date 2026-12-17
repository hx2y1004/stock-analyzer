"""한국투자증권 주문 · 잔고 어댑터 (아레나 PR 4 미러링 전용).

안전 기본값
· KIS_ENV 기본값 = paper → 모의투자 도메인 https://openapivts.koreainvestment.com:29443
· 실전 도메인 https://openapi.koreainvestment.com:9443 은 KIS_ENV=live **그리고** KIS_LIVE_CONFIRMED=true 일 때만.
  live 인데 확인 값이 없으면 load_order_config 가 KisEnvError → 미러링 프로세스는 기동을 거절한다.
· 키 분리: 시세용 KIS_QUOTE_* 와 별개로 주문용 KIS_PAPER_* (실전은 KIS_LIVE_*) 앱키 · 시크릿 · 계좌.
  주문용 키 · 계좌가 비어 있으면 enabled=False → 미러링은 아무 것도 하지 않는다 (no-op).

TR ID · 경로 · 필드는 한투 공식 예제 저장소(koreainvestment/open-trading-api, examples_llm) 기준 (2026-12 확인).
  국내 현금 주문  POST /uapi/domestic-stock/v1/trading/order-cash      매수 TTTC0012U · 매도 TTTC0011U (모의 V…)
  국내 잔고       GET  /uapi/domestic-stock/v1/trading/inquire-balance  TTTC8434R (모의 VTTC8434R)
  해외 주문       POST /uapi/overseas-stock/v1/trading/order           미국 매수 TTTT1002U · 매도 TTTT1006U
                                                                         (모의 매수 VTTT1002U · 매도 VTTT1001U, 지정가 00 만)
  해외 정정취소   POST /uapi/overseas-stock/v1/trading/order-rvsecncl  TTTT1004U (모의 VTTT1004U)
  해외 잔고       GET  /uapi/overseas-stock/v1/trading/inquire-balance TTTS3012R (모의 VTTS3012R)
  해외 체결내역   GET  /uapi/overseas-stock/v1/trading/inquire-ccnl    TTTS3035R (모의 VTTS3035R, 모의는 전체 조회만)
  해외 현재가     GET  /uapi/overseas-price/v1/quotations/price        HHDFS00000300
응답 필드 이름(output1 · output2 · nccs_qty 등)은 이 환경에서 실계좌로 확인하지 못했다 — 없으면 None 으로 다룬다.
비밀 값(앱키 · 시크릿 · 토큰 · 계좌번호)은 어떤 로그 · 예외에도 넣지 않는다.
"""
import json
import logging
import os
import threading
import time
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from arena_worker.config import redact
from arena_worker.brokers.kis_quote import TOKEN_ISSUE_MIN_GAP, TokenBucket, TokenCache, _parse_kst

log = logging.getLogger("arena_worker.kis_order")

PAPER_BASE = "https://openapivts.koreainvestment.com:29443"
LIVE_BASE = "https://openapi.koreainvestment.com:9443"

PATH_TOKEN = "/oauth2/tokenP"
PATH_KR_ORDER = "/uapi/domestic-stock/v1/trading/order-cash"
PATH_KR_BALANCE = "/uapi/domestic-stock/v1/trading/inquire-balance"
PATH_US_ORDER = "/uapi/overseas-stock/v1/trading/order"
PATH_US_RVSE = "/uapi/overseas-stock/v1/trading/order-rvsecncl"
PATH_US_BALANCE = "/uapi/overseas-stock/v1/trading/inquire-balance"
PATH_US_CCNL = "/uapi/overseas-stock/v1/trading/inquire-ccnl"
PATH_US_PRICE = "/uapi/overseas-price/v1/quotations/price"

TR_REAL = {"kr_buy": "TTTC0012U", "kr_sell": "TTTC0011U", "kr_balance": "TTTC8434R",
           "us_buy": "TTTT1002U", "us_sell": "TTTT1006U", "us_rvse": "TTTT1004U",
           "us_balance": "TTTS3012R", "us_ccnl": "TTTS3035R"}
TR_PAPER = {"kr_buy": "VTTC0012U", "kr_sell": "VTTC0011U", "kr_balance": "VTTC8434R",
            "us_buy": "VTTT1002U", "us_sell": "VTTT1001U", "us_rvse": "VTTT1004U",
            "us_balance": "VTTS3012R", "us_ccnl": "VTTS3035R"}
TR_US_PRICE = "HHDFS00000300"

ORDER_EXCH = ("NASD", "NYSE", "AMEX")                 # 주문 · 잔고용 거래소 코드
QUOTE_EXCD = {"NASD": "NAS", "NYSE": "NYS", "AMEX": "AMS"}   # 현재가 조회용
HTTP_TIMEOUT = 8
PAPER_RATE = 2.0             # 모의투자 초당 한도가 실전보다 낮다
LIVE_RATE = 4.0
MAX_PAGES = 5


class KisEnvError(Exception):
    """KIS_ENV 설정 오류 — 기동 거절."""


class KisOrderError(Exception):
    """메시지에 비밀 값이 들어가지 않게 redact 를 거친다."""


def _s(v):
    v = (v or "").strip()
    return "" if ("<" in v or ">" in v) else v


@dataclass(frozen=True)
class OrderConfig:
    env: str = "paper"
    base: str = PAPER_BASE
    app_key: str = field(default="", repr=False)
    app_secret: str = field(default="", repr=False)
    cano: str = field(default="", repr=False)
    acnt_prdt_cd: str = field(default="", repr=False)
    token_cache_path: str = "~/.arena_worker/kis_order_token_paper.json"

    @property
    def enabled(self):
        return bool(self.app_key and self.app_secret and self.cano and self.acnt_prdt_cd)

    @property
    def is_live(self):
        return self.env == "live"

    def secrets(self):
        return [s for s in (self.app_key, self.app_secret, self.cano) if s]


def load_order_config(env=None):
    """KIS_ENV (기본 paper) · KIS_LIVE_CONFIRMED → OrderConfig. live 인데 확인이 없으면 KisEnvError."""
    e = os.environ if env is None else env
    kis_env = (_s(e.get("KIS_ENV")) or "paper").lower()
    if kis_env not in ("paper", "live"):
        raise KisEnvError("KIS_ENV must be 'paper' or 'live'")
    if kis_env == "live":
        if str(e.get("KIS_LIVE_CONFIRMED") or "").strip().lower() != "true":
            raise KisEnvError("KIS_ENV=live requires KIS_LIVE_CONFIRMED=true — refusing to start")
        pre, base = "KIS_LIVE_", LIVE_BASE
    else:
        pre, base = "KIS_PAPER_", PAPER_BASE
    return OrderConfig(env=kis_env, base=base, app_key=_s(e.get(pre + "APP_KEY")),
                       app_secret=_s(e.get(pre + "APP_SECRET")), cano=_s(e.get(pre + "CANO")),
                       acnt_prdt_cd=_s(e.get(pre + "ACNT_PRDT_CD")),
                       token_cache_path=_s(e.get("KIS_ORDER_TOKEN_CACHE_PATH"))
                       or f"~/.arena_worker/kis_order_token_{kis_env}.json")


def dec(v):
    if v is None:
        return None
    try:
        x = Decimal(str(v).replace(",", "").strip())
        return x if x.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def _int(v):
    x = dec(v)
    return int(x) if x is not None else 0


class KisOrderClient:
    def __init__(self, cfg, http=None, clock=time.time, token_cache=None, bucket=None):
        if http is None:
            import requests as http
        self.cfg = cfg
        self.http = http
        self.clock = clock
        self.cache = token_cache or TokenCache(cfg.token_cache_path, clock=clock)
        self.bucket = bucket or TokenBucket(LIVE_RATE if cfg.is_live else PAPER_RATE)
        self.tr = TR_REAL if cfg.is_live else TR_PAPER
        self._tok_lock = threading.Lock()
        self._token = None

    def __repr__(self):
        return f"KisOrderClient(env={self.cfg.env!r})"

    def _secrets(self):
        return self.cfg.secrets() + ([self._token] if self._token else [])

    def _err(self, where, e):
        return KisOrderError(f"{where}: {redact(e, self._secrets())}")

    # 토큰 (주문용 키 전용 파일 캐시 — 시세용 토큰과 섞지 않는다)
    def access_token(self):
        with self._tok_lock:
            now = self.clock()
            tok = self.cache.valid_token(now)
            if tok:
                self._token = tok
                return tok
            if now - self.cache.last_issue() < TOKEN_ISSUE_MIN_GAP:
                raise KisOrderError("token: issue throttled (1/min)")
            self.cache.mark_attempt(now)
            try:
                r = self.http.post(self.cfg.base + PATH_TOKEN, timeout=HTTP_TIMEOUT,
                                   headers={"content-type": "application/json"},
                                   data=json.dumps({"grant_type": "client_credentials", "appkey": self.cfg.app_key,
                                                    "appsecret": self.cfg.app_secret}))
                if r.status_code != 200:
                    raise KisOrderError(f"HTTP {r.status_code}")
                j = r.json()
            except KisOrderError as e:
                raise self._err("token", e)
            except Exception as e:
                raise self._err("token", type(e).__name__)
            tok = j.get("access_token")
            if not tok:
                raise KisOrderError("token: empty")
            exp = _parse_kst(j.get("access_token_token_expired")) or (now + int(j.get("expires_in") or 86400))
            d = self.cache.load()
            d.update({"access_token": tok, "expires_at": exp, "issued_at": now})
            self.cache.save(d)
            self._token = tok
            return tok

    def _call(self, method, path, tr_id, params=None, body=None, tr_cont=""):
        if not self.bucket.acquire(timeout=3.0):
            raise KisOrderError("budget: rate limited")
        tok = self.access_token()
        headers = {"content-type": "application/json; charset=utf-8", "authorization": f"Bearer {tok}",
                   "appkey": self.cfg.app_key, "appsecret": self.cfg.app_secret, "tr_id": tr_id,
                   "custtype": "P", "tr_cont": tr_cont}
        url = self.cfg.base + path
        try:
            if method == "GET":
                r = self.http.get(url, headers=headers, params=params or {}, timeout=HTTP_TIMEOUT)
            else:
                r = self.http.post(url, headers=headers, data=json.dumps(body or {}), timeout=HTTP_TIMEOUT)
            j = r.json()
        except Exception as e:
            raise self._err(tr_id, type(e).__name__)
        if r.status_code != 200 or str(j.get("rt_cd")) != "0":
            raise self._err(tr_id, f"HTTP {r.status_code} {j.get('msg_cd') or ''} {str(j.get('msg1') or '')[:80]}")
        nxt = ""
        try:
            nxt = (r.headers or {}).get("tr_cont") or ""
        except Exception:
            nxt = ""
        return j, nxt

    def _acct(self):
        return {"CANO": self.cfg.cano, "ACNT_PRDT_CD": self.cfg.acnt_prdt_cd}

    # ── 잔고 ───────────────────────────────────────────
    def kr_balance(self):
        """→ {"positions": {code: {qty, sellable, avg_price, price}}, "total_eval_krw", "cash_krw"}"""
        params = dict(self._acct(), AFHR_FLPR_YN="N", OFL_YN="", INQR_DVSN="02", UNPR_DVSN="01",
                      FUND_STTL_ICLD_YN="N", FNCG_AMT_AUTO_RDPT_YN="N", PRCS_DVSN="00",
                      CTX_AREA_FK100="", CTX_AREA_NK100="")
        pos, total, cash, cont = {}, None, None, ""
        for _ in range(MAX_PAGES):
            j, nxt = self._call("GET", PATH_KR_BALANCE, self.tr["kr_balance"], params=params, tr_cont=cont)
            for row in j.get("output1") or []:
                code = str(row.get("pdno") or "").strip()
                q = _int(row.get("hldg_qty"))
                if not code or q <= 0:
                    continue
                pos[code] = {"qty": q, "sellable": _int(row.get("ord_psbl_qty")),
                             "avg_price": dec(row.get("pchs_avg_pric")), "price": dec(row.get("prpr"))}
            o2 = j.get("output2") or []
            o2 = o2[0] if isinstance(o2, list) and o2 else (o2 if isinstance(o2, dict) else {})
            if total is None:
                total, cash = dec(o2.get("tot_evlu_amt")), dec(o2.get("dnca_tot_amt"))
            if nxt not in ("F", "M"):
                break
            params["CTX_AREA_FK100"] = j.get("ctx_area_fk100") or ""
            params["CTX_AREA_NK100"] = j.get("ctx_area_nk100") or ""
            cont = "N"
        return {"positions": pos, "total_eval_krw": int(total) if total is not None else None,
                "cash_krw": int(cash) if cash is not None else None}

    def us_balance(self):
        """→ {symbol: {qty, sellable, avg_price, price, exch}}. 모의는 거래소별로 따로, 실전은 NASD(미국 전체) 1번."""
        exchs = ("NASD",) if self.cfg.is_live else ORDER_EXCH
        out = {}
        for ex in exchs:
            params = dict(self._acct(), OVRS_EXCG_CD=ex, TR_CRCY_CD="USD", CTX_AREA_FK200="", CTX_AREA_NK200="")
            cont = ""
            for _ in range(MAX_PAGES):
                j, nxt = self._call("GET", PATH_US_BALANCE, self.tr["us_balance"], params=params, tr_cont=cont)
                for row in j.get("output1") or []:
                    sym = str(row.get("ovrs_pdno") or "").strip().upper()
                    q = _int(row.get("ovrs_cblc_qty"))
                    if not sym or q <= 0 or sym in out:
                        continue
                    out[sym] = {"qty": q, "sellable": _int(row.get("ord_psbl_qty")),
                                "avg_price": dec(row.get("pchs_avg_pric")), "price": dec(row.get("now_pric2")),
                                "exch": (str(row.get("ovrs_excg_cd") or ex).strip().upper() or ex)}
                if nxt not in ("F", "M"):
                    break
                params["CTX_AREA_FK200"] = j.get("ctx_area_fk200") or ""
                params["CTX_AREA_NK200"] = j.get("ctx_area_nk200") or ""
                cont = "N"
        return out

    # ── 주문 ───────────────────────────────────────────
    def kr_order(self, code, side, qty, price):
        """지정가(00) 현금 주문 → 주문번호."""
        body = dict(self._acct(), PDNO=str(code), ORD_DVSN="00", ORD_QTY=str(int(qty)), ORD_UNPR=str(int(price)),
                    EXCG_ID_DVSN_CD="KRX", SLL_TYPE="01" if side == "SELL" else "", CNDT_PRIC="")
        j, _ = self._call("POST", PATH_KR_ORDER, self.tr["kr_sell" if side == "SELL" else "kr_buy"], body=body)
        return str((j.get("output") or {}).get("ODNO") or "")

    def us_order(self, symbol, exch, side, qty, price):
        """미국 지정가(00) 주문 → 주문번호."""
        body = dict(self._acct(), OVRS_EXCG_CD=exch, PDNO=str(symbol).upper(), ORD_QTY=str(int(qty)),
                    OVRS_ORD_UNPR=str(price), CTAC_TLNO="", MGCO_APTM_ODNO="", SLL_TYPE="00" if side == "SELL" else "",
                    ORD_SVR_DVSN_CD="0", ORD_DVSN="00")
        j, _ = self._call("POST", PATH_US_ORDER, self.tr["us_sell" if side == "SELL" else "us_buy"], body=body)
        return str((j.get("output") or {}).get("ODNO") or "")

    def us_modify(self, symbol, exch, orig_odno, qty, price):
        """미국 주문 정정(01) → 새 주문번호."""
        body = dict(self._acct(), OVRS_EXCG_CD=exch, PDNO=str(symbol).upper(), ORGN_ODNO=str(orig_odno),
                    RVSE_CNCL_DVSN_CD="01", ORD_QTY=str(int(qty)), OVRS_ORD_UNPR=str(price), MGCO_APTM_ODNO="",
                    ORD_SVR_DVSN_CD="0")
        j, _ = self._call("POST", PATH_US_RVSE, self.tr["us_rvse"], body=body)
        return str((j.get("output") or {}).get("ODNO") or "")

    def us_unfilled(self, date_us):
        """→ {주문번호: 미체결 수량}. date_us = 미국 현지 YYYYMMDD. 모의는 전체 조회만 가능."""
        wild = "%" if self.cfg.is_live else ""
        params = dict(self._acct(), PDNO=wild, ORD_STRT_DT=date_us, ORD_END_DT=date_us, SLL_BUY_DVSN="00",
                      CCLD_NCCS_DVSN="00", OVRS_EXCG_CD=wild, SORT_SQN="DS", ORD_DT="", ORD_GNO_BRNO="", ODNO="",
                      CTX_AREA_NK200="", CTX_AREA_FK200="")
        j, _ = self._call("GET", PATH_US_CCNL, self.tr["us_ccnl"], params=params)
        out = {}
        for row in j.get("output") or []:
            odno = str(row.get("odno") or "").strip()
            if odno:
                out[odno.lstrip("0") or odno] = _int(row.get("nccs_qty"))
        return out

    def us_price(self, symbol, exch):
        try:
            j, _ = self._call("GET", PATH_US_PRICE, TR_US_PRICE,
                              params={"AUTH": "", "EXCD": QUOTE_EXCD.get(exch, "NAS"), "SYMB": str(symbol).upper()})
        except KisOrderError:
            return None
        v = dec((j.get("output") or {}).get("last"))
        return v if v is not None and v > 0 else None

    def resolve_us_exch(self, symbol):
        """신규 매수 종목의 거래소 — 현재가가 나오는 첫 거래소 (NASD → NYSE → AMEX)."""
        for ex in ORDER_EXCH:
            if self.us_price(symbol, ex) is not None:
                return ex
        return None
