"""종목 상세(/api/analyze) 외부 자료 준비 — 동시에 받기 · 재무 자료 보관 · 야후 차단 대응 (sa-v274).

점수 계산 코드는 그대로 두고, 그 코드가 읽을 자료만 먼저 준비한다.
  ① run_jobs   : 종목당 최대 PER_STOCK 건, 서버 전체 최대 POOL_MAX 건까지 동시에 받는다 (여러 종목이면 한 건씩 번갈아).
                 야후 접속 키가 필요한 자료(LANE)만은 한 종목 안에서 차례로 받는다.
  ② FinStore   : 재무제표 · 이익 전망 · 내부자 거래 · 실적 이력 · 실적 발표일을 6시간 보관 (실적 발표 전후 30분,
                 빈 결과 5분). 종목 수를 제한한다 (운영 메모리 1GB).
  ③ YahooGuard : 야후가 429(요청 과다)로 막으면 2분 → 4분 → … 최대 15분 쉰다. 그동안 회사 정보 · 이익 전망 등은 요청하지
                 않고 보관분을 쓰며, 보관분도 없으면 '빠진 자료'로 남긴다 (StockData.missing).
StockData 는 yf.Ticker 처럼 읽히는 껍데기라 analyze_signals(stock=…) · fetch_upcoming_events 등에 그대로 넘긴다.
앱을 import 하지 않는다 (단일 프로세스 전제 · 메모리만 · DB 없음).
"""
import logging
import re
import threading
import time
from collections import OrderedDict, deque
from concurrent.futures import ThreadPoolExecutor

import pandas as pd

log = logging.getLogger("app.analyze_data")

PER_STOCK = 4                   # 종목 하나를 열 때 동시에 받는 최대 건수
POOL_MAX = 8                    # 서버 전체 동시 건수 상한 (예전 최대치 = 요청 스레드 8개가 1건씩)
WAIT_SEC = 40                   # 이 시간 안에 안 끝난 자료는 빠진 것으로 보고 분석을 진행

FIN_TTL = 6 * 3600              # 재무 자료 보관 시간
NEAR_TTL = 1800                 # 실적 발표 하루 전 ~ 사흘 뒤
EMPTY_TTL = 300                 # 빈 결과 (원인을 모르는 실패일 수 있음)
NODATA_TTL = 1800               # 야후가 '자료 없음'이라고 답한 경우 (ETF · 일부 소형주)
KEEP_FIN = 7 * 86400            # 야후가 막혔을 때 쓸 수 있는 보관분의 최대 나이 — 재무 자료
KEEP_INFO = 86400               # 〃 — 회사 기본 정보
MAX_TICKERS = 100               # 보관 종목 수 (넘으면 오래 안 본 종목부터 삭제)

_POOL = ThreadPoolExecutor(max_workers=POOL_MAX, thread_name_prefix="analyze-pre")


# ── ① 동시에 받기 ─────────────────────────────────────────────────────────────
class _Batch:
    def __init__(self, jobs, wrap):
        self.q, self.wrap = deque(jobs), wrap
        self.out, self.left = {}, len(jobs)
        self.lock, self.done = threading.Lock(), threading.Event()
        if not jobs:
            self.done.set()

    def step(self):
        """한 건만 처리하고, 남았으면 줄 맨 뒤에 다시 선다 → 다른 종목과 번갈아 진행."""
        with self.lock:
            if not self.q:
                return
            name, fn = self.q.popleft()
        try:
            res = (True, self.wrap(fn) if self.wrap else fn())
        except Exception as e:                       # noqa: BLE001 — 실패도 결과로 남겨 계산 코드가 예전처럼 처리
            res = (False, e)
        with self.lock:
            self.out[name] = res
            self.left -= 1
            more, fin = bool(self.q), self.left <= 0
        if fin:
            self.done.set()
        elif more:
            try:
                _POOL.submit(self.step)
            except RuntimeError:                     # 서버 종료 중
                self.done.set()


def run_jobs(jobs, limit=PER_STOCK, timeout=WAIT_SEC, wrap=None):
    """[(이름, 함수)] → {이름: (성공 여부, 값 | 예외)}. timeout 안에 못 끝난 이름은 결과에 없다 (작업은 뒤에서 마저 돈다)."""
    b = _Batch(list(jobs), wrap)
    for _ in range(min(limit, len(b.q))):
        _POOL.submit(b.step)
    if not b.done.wait(timeout):
        with b.lock:
            b.q.clear()                              # 아직 시작하지 않은 작업은 취소
    with b.lock:
        return dict(b.out)


# ── ③ 야후 차단 감지 ──────────────────────────────────────────────────────────
# yfinance 는 대부분의 실패를 예외 없이 로그로만 남기고 빈 값을 돌려준다 → 같은 스레드에서 나온 로그 문구로 원인을 가린다.
_SIGNALS = (
    ("block", re.compile(r"too many requests|rate.?limit|http(?: error)? ?(?:403|429|999)", re.I)),     # 요청 과다
    ("auth", re.compile(r"invalid crumb|unauthorized|http(?: error)? ?401", re.I)),                      # 접속 키 거절
    ("fail", re.compile(r"http(?: error)? ?5\d\d|timed? ?out|connection|could not resolve|ssl", re.I)),  # 시간 초과 · 연결
    ("nodata", re.compile(r"http(?: error)? ?404|not found|no fundamentals data", re.I)),                # 야후에 없는 자료
)
_TL = threading.local()


def _tap(record):
    buf = getattr(_TL, "buf", None)
    if buf is not None and record.levelno >= logging.WARNING:
        try:
            buf.append(record.getMessage()[:400])
        except Exception:
            pass
    return True                                      # 로그는 그대로 통과


logging.getLogger("yfinance").addFilter(_tap)


def classify(texts):
    """실패 문구 → 'block' | 'auth' | 'fail' | 'nodata' | None (위 순서대로 먼저 맞는 것)."""
    s = " | ".join(texts)
    return next((k for k, rx in _SIGNALS if rx.search(s)), None)


def _call(fn):
    """fn() → (값 | None, classify 결과). 예외도 문구로 남긴다."""
    _TL.buf = buf = []
    val = None
    try:
        val = fn()
    except Exception as e:                           # noqa: BLE001
        buf.append(f"{type(e).__name__}: {e}")
    finally:
        _TL.buf = None
    return val, classify(buf)


class YahooGuard:
    BASE, MAX = 120, 900

    def __init__(self):
        self._lock = threading.Lock()
        self.until, self.streak = 0.0, 0

    def blocked(self):
        return time.time() < self.until

    def needs_probe(self):
        """쉬는 시간이 끝났지만 아직 성공을 확인하지 못함 → 여러 건을 보내기 전에 1건으로 먼저 확인."""
        return self.streak > 0 and not self.blocked()

    def note_block(self):
        with self._lock:
            if time.time() < self.until:
                return
            self.streak += 1
            sec = min(self.MAX, self.BASE * 2 ** (self.streak - 1))
            self.until = time.time() + sec
        log.warning(f"[analyze_data] 야후 요청 제한 감지 → 재무 자료 요청 {sec}초 중지 (연속 {self.streak}회)")
        _forget_yf()

    def note_ok(self):
        if self.streak and not self.blocked():
            with self._lock:
                self.streak = 0


def _forget_yf():
    """yfinance 는 받은 응답을 주소별로 기억해 실패 응답까지 계속 돌려준다 → 다시 받을 때는 비운다."""
    try:
        from yfinance.data import YfData
        YfData.cache_get.cache_clear()
    except Exception:
        pass


# ── ② 재무 자료 보관 ──────────────────────────────────────────────────────────
def is_empty(v):
    if v is None:
        return True
    if isinstance(v, (pd.DataFrame, pd.Series)):
        return v.empty
    if isinstance(v, dict):
        return all(is_empty(x) for x in v.values())
    return False


def _copy(v):
    if isinstance(v, (pd.DataFrame, pd.Series)):
        return v.copy()
    if isinstance(v, dict):
        return {k: _copy(x) for k, x in v.items()}
    return v


class FinStore:
    def __init__(self, max_tickers=MAX_TICKERS):
        self.max = max_tickers
        # 종목 → {"parts": {이름: [받은 시각, 값, 재시도 보류 시각, 빈 값 보관 초]}, "earn": [발표 시각], "skip": {이름: 시각}}
        self._d = OrderedDict()
        self._lock = threading.Lock()

    def _near(self, ent, now):
        return any(-86400 <= now - t <= 3 * 86400 for t in ent["earn"])

    def _get(self, ticker, part):
        ent = self._d.get(ticker)
        return ent, (ent["parts"].get(part) if ent else None)

    def fresh(self, ticker, part):
        """→ (있음, 값). 보관 시간 안이거나, 방금 다시 받기에 실패해 잠시 보류 중인 값."""
        now = time.time()
        with self._lock:
            ent, p = self._get(ticker, part)
            if not p:
                return False, None
            self._d.move_to_end(ticker)
            ttl = p[3] if is_empty(p[1]) else (NEAR_TTL if self._near(ent, now) else FIN_TTL)
            ok = now - p[0] < ttl or now < p[2]
            val = p[1]
        return ok, val

    def last_good(self, ticker, part, max_age=KEEP_FIN):
        with self._lock:
            _e, p = self._get(ticker, part)
            if p and not is_empty(p[1]) and time.time() - p[0] < max_age:
                return p[1]
        return None

    def has(self, ticker, part):
        with self._lock:
            return self._get(ticker, part)[1] is not None

    def put(self, ticker, part, val, empty_ttl=EMPTY_TTL):
        """저장 → 실제로 쓸 값. 있던 자료가 갑자기 비면 일시 오류로 보고 예전 값을 유지한 채 잠시 뒤 다시 받는다."""
        now = time.time()
        with self._lock:
            ent = self._d.setdefault(ticker, {"parts": {}, "earn": []})
            self._d.move_to_end(ticker)
            old = ent["parts"].get(part)
            if is_empty(val) and old and not is_empty(old[1]) and now - old[0] < KEEP_FIN:
                old[2] = now + empty_ttl
                val = old[1]
            else:
                ent["parts"][part] = [now, val, 0.0, empty_ttl]
            self._trim()
        return val

    def _trim(self):
        while len(self._d) > self.max:
            self._d.popitem(last=False)

    def skip(self, ticker, part, until):
        """야후가 막힌 동안 빈 값만 오는 자료는 until 까지 다시 요청하지 않는다."""
        with self._lock:
            self._d.setdefault(ticker, {"parts": {}, "earn": []}).setdefault("skip", {})[part] = until
            self._d.move_to_end(ticker)
            self._trim()

    def skipped(self, ticker, part):
        with self._lock:
            return time.time() < ((self._d.get(ticker) or {}).get("skip") or {}).get(part, 0)

    def set_earnings(self, ticker, stamps):
        with self._lock:
            ent = self._d.get(ticker)
            if ent and stamps:
                ent["earn"] = stamps

    def clear(self):
        with self._lock:
            self._d.clear()


STORE = FinStore()
GUARD = YahooGuard()


def _stamps(values):
    """실적 발표일 목록 → [epoch 초]. 읽을 수 없는 값은 건너뛴다."""
    out = []
    for v in values:
        try:
            ts = pd.Timestamp(v)
            out.append((ts.tz_localize("UTC") if ts.tzinfo is None else ts).timestamp())
        except Exception:
            continue
    return out


# ── 종목 1개의 자료 묶음 ──────────────────────────────────────────────────────
_LOST = ("block", "auth", "fail")      # 자료가 있는데 받지 못한 경우


def _or_none(fn):
    """항목 하나가 없어서 나는 예외는 None, 차단 · 시간 초과는 그대로 올린다."""
    try:
        return fn()
    except Exception as e:                           # noqa: BLE001
        if classify([f"{type(e).__name__}: {e}"]) in _LOST:
            raise
        return None


_FETCH = {
    "info": lambda s: s.info,
    "earnings_dates": lambda s: s.get_earnings_dates(limit=20),
    "income": lambda s: s.financials,
    "q_income": lambda s: s.quarterly_income_stmt,
    "cashflow": lambda s: s.cashflow,
    "balance": lambda s: s.balance_sheet,
    # 두 값은 야후 요청 1건(earningsTrend)을 함께 쓴다
    "trend": lambda s: {"eps_revisions": _or_none(lambda: s.eps_revisions),
                        "revenue_estimate": _or_none(lambda: s.revenue_estimate)},
    "insider": lambda s: s.insider_transactions,
    "earnings_history": lambda s: s.earnings_history,
    "calendar": lambda s: s.calendar,
}
PARTS = ("earnings_dates", "info", "income", "q_income", "cashflow", "balance", "trend", "insider", "earnings_history")
# 야후가 막은 동안 보내도 거절되는 자료 → 쉬는 시간에는 요청하지 않는다 (재무제표 · 시세는 막힌 동안에도 받아져서 제외)
GUARDED = frozenset(("info", "earnings_dates", "trend", "insider", "earnings_history", "calendar"))
# 야후 접속 키(crumb)가 필요한 자료. yfinance 는 키 · 쿠키를 서버 전체가 하나로 나눠 쓰고, 한 건이 거절되면 쿠키를 지우고 키를
# 새로 받는다 → 동시에 보내면 나가 있던 요청까지 연달아 거절된다. 그래서 한 종목 안에서는 한 줄로 차례로 받는다 (예전과 같은 방식).
LANE = ("info", "trend", "insider", "earnings_history")
_LRU_BACKED = ("earnings_dates", "income", "q_income", "cashflow", "balance")


def _known(info):
    """야후가 이 종목의 기본 시세 응답은 줬는가 (이 응답도 접속 키가 있어야 온다 → 왔으면 막힌 게 아니다)."""
    return bool(info and (info.get("quoteType") or info.get("shortName") or info.get("longName")))


def _is_equity(info):
    return ((info or {}).get("quoteType") or "").upper() == "EQUITY"


def _info_ok(info, signal):
    """회사 정보가 쓸 만한가. 받다가 실패한 게 있으면 상세 모듈(maxAge 는 상세 응답에만 있음)까지 왔는지도 본다.
    주식이 아니면(ETF 등) 상세 모듈이 원래 없을 수 있어 접속 키 거절(401)로 끝나도 그대로 쓴다."""
    if not _known(info):
        return False
    return info.get("maxAge") is not None or signal not in _LOST or (signal == "auth" and not _is_equity(info))


# 보관해 둔 회사 정보를 쓸 때 지금 가격에 맞춰 다시 맞추는 값 (가격에 비례)
_PRICE_LINEAR = ("trailingPE", "forwardPE", "priceToBook", "priceToSalesTrailing12Months", "marketCap")


class StockData:
    """yf.Ticker 대신 쓰는 껍데기: 미리 받은 자료 · 보관분을 돌려주고, 없는 것만 그때 받는다."""

    def __init__(self, ticker, make_yt, store=None, guard=None):
        self.ticker = ticker
        self._make, self._yt = make_yt, make_yt()    # make_yt: 새 yf.Ticker 를 만드는 함수 (다시 받을 때는 새 객체로)
        self._store, self._guard = store or STORE, guard or GUARD
        self._got, self._extra, self._missing, self._busy = {}, {}, set(), {}
        self._auth, self._alive, self._stale_info = [], False, False      # _alive: 이번에 야후 응답을 제대로 받음
        self._lock = threading.Lock()

    # -- 받기 --
    def _load(self, part):
        st, tk, g = self._store, self.ticker, self._guard
        if part != "info":
            ok, val = st.fresh(tk, part)
            if ok:
                return val, False
        if (part in GUARDED and g.blocked()) or st.skipped(tk, part):
            return self._fallback(part)
        val, sig = _call(lambda: _FETCH[part](self._yt))
        if part == "info":
            if sig == "auth" and not _known(val):
                val, sig = _call(lambda: _FETCH[part](self._make()))      # 접속 키가 바뀌는 순간과 겹쳤을 수 있다 → 1번만 다시
            self._alive = _known(val)
        if _info_ok(val, sig) if part == "info" else not is_empty(val):
            if part in GUARDED:
                g.note_ok()
            val = st.put(tk, part, val)
            self._note_earnings(part, val)
            return val, False
        if sig in _LOST and part in _LRU_BACKED:
            _forget_yf()                                         # 실패 응답을 기억해 두고 계속 돌려주지 않게
        if sig == "block" or (sig == "auth" and part == "info" and not self._alive):
            g.note_block()
        elif sig == "auth":
            self._auth.append(part)                              # 막힌 것인지 자료가 없는 것인지는 info 결과로 가린다
        if part not in GUARDED and g.blocked():
            st.skip(tk, part, g.until)
            return self._fallback(part, val)
        if sig in _LOST or (part == "info" and sig != "nodata"):
            return self._fallback(part, val)                     # 받지 못함
        if part == "info":
            return val, False                                    # 야후에 없는 종목
        return st.put(tk, part, val, NODATA_TTL if sig == "nodata" else EMPTY_TTL), False

    def _resolve_auth(self):
        """'접속 키 거절(401)'로 끝난 자료 정리. yfinance 는 자료가 없다는 응답(404)을 받아도 접속 키를 바꿔 다시 묻기 때문에,
        야후가 멀쩡해도 ETF 처럼 자료가 없는 종목은 401 로 끝날 수 있다. 기본 시세 응답을 받았으면 막힌 게 아니다.
        주식이면 동시에 받다가 겹쳐서 거절됐을 수 있으므로 다른 요청이 끝난 지금 1번만 다시 받는다."""
        todo = list(self._auth)
        if not todo:
            return
        if not self._alive:
            self._guard.note_block()
            return
        equity = _is_equity(self._got.get("info"))
        for part in todo:
            val, sig = _call(lambda: _FETCH[part](self._make())) if equity else (None, "nodata")
            if sig == "block":
                self._guard.note_block()
                return
            if part == "info":
                if not _info_ok(val, sig):
                    continue
                self._stale_info = False
            elif sig == "fail":
                continue
            val = self._store.put(self.ticker, part, val, NODATA_TTL if sig == "nodata" else EMPTY_TTL)
            with self._lock:
                self._got[part] = val
                self._missing.discard(part)

    def _fallback(self, part, partial=None):
        """받지 못한 자료: 보관분 → 일부만 온 값 → 없음. 보관분이 아니면 빠진 자료로 표시한다."""
        old = self._store.last_good(self.ticker, part, KEEP_INFO if part == "info" else KEEP_FIN)
        if old is not None:
            if part == "info":
                self._stale_info = True
            return old, False
        return partial, True

    def _note_earnings(self, part, val):
        try:
            if part == "earnings_dates":
                self._store.set_earnings(self.ticker, _stamps(val.index))
            elif part == "info" and not self._store.has(self.ticker, "earnings_dates"):
                t = val.get("earningsTimestamp") or val.get("earningsTimestampStart")
                if t:
                    self._store.set_earnings(self.ticker, [float(t)])
        except Exception:
            pass

    def _part(self, part):
        with self._lock:
            if part in self._got:
                return self._got[part]
            busy = self._busy.get(part)
            if busy is None:
                mine = self._busy[part] = threading.Event()
        if busy is not None:                         # 다른 작업이 이미 받는 중 → 두 번 요청하지 않고 기다린다
            busy.wait(WAIT_SEC)
            return self._got.get(part)
        try:
            val, miss = self._load(part)
            self._settle(part, val, miss)
        finally:
            mine.set()
        return self._got[part]

    def _settle(self, part, val, miss):
        with self._lock:
            if part not in self._got:                # 기다리다 포기한 뒤 늦게 온 값은 쓰지 않는다 (보관소에는 이미 저장)
                self._got[part] = val
                if miss:
                    self._missing.add(part)

    def prefetch(self, first=(), extra=(), wrap=None, timeout=WAIT_SEC):
        """재무 자료 전부 + extra([(이름, 함수)])를 동시에 받는다 (LANE 은 그중 한 자리에서 차례로).
        first 는 계산에 꼭 필요한 시세 작업이라 맨 앞에 선다."""
        if any(self._store.has(self.ticker, p) and not self._store.fresh(self.ticker, p)[0] for p in _LRU_BACKED):
            _forget_yf()                             # 보관 시간이 지나 다시 받는 경우
        if self._guard.needs_probe():
            self._part("info")                       # 1건으로 야후가 풀렸는지 먼저 확인
        late = threading.Event()

        def lane():
            for p in LANE:
                if not late.is_set():
                    self._part(p)
        parts = [("lane", lane)] + [(p, lambda p=p: self._part(p)) for p in PARTS if p not in LANE]
        res = run_jobs(list(first) + parts + list(extra), timeout=timeout, wrap=wrap)
        late.set()
        for name, _fn in list(first) + list(extra):
            if name in res:
                self._extra[name] = res[name]
        for p in PARTS:
            if p not in self._got:                   # 시간 초과
                self._settle(p, *self._fallback(p))
        self._resolve_auth()
        return self

    def put_extra(self, name, val):
        self._extra[name] = (True, val)

    # -- 읽기 --
    def take(self, name, fn):
        """미리 받아 둔 작업 결과. 실패했거나 받지 않았으면 예전처럼 그 자리에서 fn()."""
        ok, val = self._extra.get(name, (False, None))
        return val if ok else fn()

    @property
    def missing(self):
        """받지 못했고 보관분도 없는 자료 이름 (화면 '재무 자료 일부 누락')."""
        return sorted(self._missing - {"calendar"})

    @property
    def info(self):
        return dict(self._part("info") or {})        # analyze() 가 한국 종목 값을 덮어쓰므로 항상 복사본

    def info_at(self, price):
        """회사 정보. 야후가 막혀 보관분(최대 24시간)을 쓸 때는 PER · 시가총액 등을 지금 가격에 맞춘다."""
        info = self.info
        if self._stale_info and price:
            old = info.get("currentPrice") or info.get("regularMarketPrice")
            try:
                k = float(price) / float(old)
            except (TypeError, ValueError, ZeroDivisionError):
                k = None
            if k:
                for f in _PRICE_LINEAR:
                    if isinstance(info.get(f), (int, float)):
                        info[f] = info[f] * k
                info["currentPrice"] = info["regularMarketPrice"] = float(price)
        return info

    financials = property(lambda self: _copy(self._part("income")))
    income_stmt = financials
    cashflow = property(lambda self: _copy(self._part("cashflow")))
    balance_sheet = property(lambda self: _copy(self._part("balance")))
    quarterly_income_stmt = property(lambda self: _copy(self._part("q_income")))
    quarterly_financials = quarterly_income_stmt
    insider_transactions = property(lambda self: _copy(self._part("insider")))
    earnings_history = property(lambda self: _copy(self._part("earnings_history")))
    calendar = property(lambda self: _copy(self._part("calendar")))
    eps_revisions = property(lambda self: _copy((self._part("trend") or {}).get("eps_revisions")))
    revenue_estimate = property(lambda self: _copy((self._part("trend") or {}).get("revenue_estimate")))

    def get_earnings_dates(self, limit=12, offset=0):
        return _copy(self._part("earnings_dates"))   # 야후는 limit 25 이하면 같은 25건을 준다 (yfinance 도 자르지 않음)

    @property
    def earnings_dates(self):
        return self.get_earnings_dates()

    def __getattr__(self, name):                     # fast_info · history 등 나머지는 yf.Ticker 그대로
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self._yt, name)
