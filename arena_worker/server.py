"""2번 VM 내부 HTTP 서버 (기본 0.0.0.0:8001) + 1번 VM nudge 송신.

모든 /internal/* 요청은 HMAC(hmac_auth) 필수 — 실패는 401 {"error": "unauthorized"} (사유는 서버 로그에만).

JSON 응답 규격 (PR 1):
  가격(확인가 · 상하한가 · 호가 · 폴링가)  → 문자열 십진수 (예: "70100", "187.25") · 없으면 null
                                             (부동소수점 오차 없이 1번 VM 이 Decimal(str) 로 그대로 읽게)
  시각                                     → Unix epoch 초 (숫자)
  지속 시간                                → 초 (숫자, 소수 3자리)
  상태 status                              → "ok" | "stale" | "halted" | "t12_hold"

  GET  /internal/health
       {ok, uptime_sec, rss_mb, ws_connected, ws_reconnects, slots_used, slots_capacity, stale_count,
        watch_count, kis_enabled, us_realtime_verified, filter_version}
  POST /internal/watchlist   body {"items": [{ticker, market?, exchange?, stop_price?, take_profit_price?,
                                              limit_prices?: [..], holders?, volatility?, ref_price?, grade?,
                                              trail_price?, non_lab_holders?}]}
       {ok, watch_count, slots_used, added, removed, s3_fallback: [ticker..]}
  GET  /internal/quote?ticker=005930.KS&need_orderbook=0|1
       {ticker, tier, confirmed_price, trade_ts, recv_ts, status, halt_reason, stale_duration_sec,
        s3_fallback_required, s3_reasons, filter_version, polled?, orderbook?, orderbook_error?}
  GET  /internal/nxt_list    {items: [nxt_check 항목...], as_of}
  GET  /internal/nxt_check?ticker=005930.KS
       {ticker, is_nxt_listed, upper_limit_price, lower_limit_price, limit_price_date,
        is_leveraged_or_inverse, is_eligible, eligibility_reason, nxt_source}
nudge (2번 → 1번): POST MAIN_VM_NUDGE_URL body {"tickers": ["005930.KS"]} — 가격은 절대 넣지 않는다.
"""
import json
import logging
import os
import queue
import threading
import time
from datetime import datetime
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from arena_worker import FILTER_VERSION
from arena_worker import config as cfgmod
from arena_worker.brokers import kis_quote as kq
from arena_worker.hmac_auth import Signer, Verifier
from arena_worker.slot_manager import SlotManager, WatchItem
from arena_worker.tick_filter import Tick, TickerFilter, dec, dstr

log = logging.getLogger("arena_worker.server")

NUDGE_NEAR = Decimal("0.005")          # 트리거 ±0.5% 근접 · 도달
NUDGE_DEBOUNCE_SEC = 10
NUDGE_BATCH_SEC = 0.3
MAX_BODY = 1 << 20
INSTR_RETRY_SEC = 600
EXCH_PROBE_RETRY_SEC = 60               # M27: WS 슬롯 미국 종목 거래소 판별 실패 시 재시도 간격
NXT_CHECK_RETRY_SEC = 60                # M26: nxt_check 재조회(어제 값 · 상하한가 미확정) 실패 시 짧은 쿨다운
US_EXCHANGES = ("NAS", "NYS", "AMS")    # M7: 한투 해외 시세 EXCD 후보 (판별 순서)


def _positive(v):
    """REST 가격 문자열이 유한 양수인지 (콤마 허용)."""
    if v in (None, ""):
        return False
    try:
        d = dec(str(v).replace(",", ""))
    except Exception:
        return False
    return d is not None and d.is_finite() and d > 0


def _sessions(now):
    """→ (kr_session, us_session). market.market_hours 가 있으면 그대로 읽고, 없으면 간이 규칙.
    market/ 만 바뀌면 이 프로세스가 재시작되지 않으므로 세션 시각을 고칠 때는 이 파일도 같이 고친다 (주간거래 20:00 ET 시작)."""
    try:
        from market import market_hours as mh
        dt = datetime.fromtimestamp(now, kq.KST)
        return mh.kr_session(dt), mh.us_session(dt)
    except Exception:
        dt = datetime.fromtimestamp(now, kq.KST)
        hm = dt.strftime("%H%M")
        wk = dt.weekday() < 5
        kr = "regular" if wk and "0900" <= hm < "1530" else ("closed" if not wk else "afterhours")
        return kr, "closed"


def _kr_filter_session(s):
    return "regular" if s == "regular" else "extended"


def _us_filter_session(s):
    return "regular" if s == "regular" else "extended"


def rss_mb():
    try:
        with open("/proc/self/status", encoding="ascii") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return round(int(line.split()[1]) / 1024.0, 1)
    except Exception:
        pass
    return None


# ── nudge 송신 ─────────────────────────────────────────
class NudgeClient:
    def __init__(self, url, secret, http=None, clock=time.time):
        self.url = url
        self.signer = Signer(secret, clock=clock) if secret else None
        self.http = http
        self.q = queue.Queue(maxsize=10000)
        self.sent = 0
        self.errors = 0
        self._thread = None
        parts = urlsplit(url) if url else None
        self.path = (parts.path or "/") + (("?" + parts.query) if parts and parts.query else "") if parts else ""

    @property
    def enabled(self):
        return bool(self.url and self.signer)

    def push(self, ticker):
        if not self.enabled:
            return False
        try:
            self.q.put_nowait(ticker)
            return True
        except queue.Full:
            return False

    @staticmethod
    def body_for(tickers):
        return json.dumps({"tickers": sorted(set(tickers))}, separators=(",", ":")).encode("utf-8")

    def send_now(self, tickers):
        if not self.enabled or not tickers:
            return False
        http = self.http
        if http is None:
            import requests as http
        body = self.body_for(tickers)
        headers = {"Content-Type": "application/json"}
        headers.update(self.signer.headers("POST", self.path, body))
        try:
            r = http.post(self.url, data=body, headers=headers, timeout=2)
            ok = 200 <= r.status_code < 300
        except Exception as e:
            log.warning("nudge failed: %s", type(e).__name__)
            ok = False
        if ok:
            self.sent += 1
        else:
            self.errors += 1
        return ok

    def start(self):
        if self.enabled and self._thread is None:
            self._thread = threading.Thread(target=self._run, name="nudge", daemon=True)
            self._thread.start()

    def _run(self):
        while True:
            first = self.q.get()
            batch = {first}
            end = time.monotonic() + NUDGE_BATCH_SEC
            while True:
                left = end - time.monotonic()
                if left <= 0:
                    break
                try:
                    batch.add(self.q.get(timeout=left))
                except queue.Empty:
                    break
            self.send_now(batch)


# ── 워커 상태 ──────────────────────────────────────────
class Worker:
    def __init__(self, cfg, clock=time.time, kis=None, ws=None, nudger=None, sessions=_sessions):
        self.cfg = cfg
        self.clock = clock
        self.kis = kis
        self.ws = ws
        self.nudger = nudger or NudgeClient(cfg.main_vm_nudge_url, cfg.shared_secret, clock=clock)
        self.sessions = sessions
        self.started_at = clock()
        self.lock = threading.RLock()
        self.filters = {}
        self.instruments = {}
        self.instr_tried = {}
        self.exch_probe_tried = {}   # M27: ticker → WS 슬롯 거래소 판별 시도 epoch
        self.nxt_tried = {}          # M26: nxt_check 온디맨드 재조회 시도 epoch
        self.polled = {}
        self.ws_vol = {}             # ticker → WS 누적 거래량 (PR 4 봇 긴급 이벤트 · 거래량 급증 판정용)
        self.code_map = {}
        self.us_exch = {}            # M7: 미국 ticker → 한투 거래소 코드 "NAS" | "NYS" | "AMS" (REST 로 판별해 캐시)
        self.poll_tried = {}         # M10: ticker → 마지막 2티어 폴링 시도 epoch (라운드 로빈)
        self.us_exch_cursor = {}     # M10: ticker → 토큰 부족으로 멈춘 다음 후보 거래소 (다음 폴링에서 이어 감)
        self.last_nudge = {}
        self.us_session = None
        self.slots = SlotManager(price_of=self._price, is_pinned=self._pinned, eligible=self._eligible,
                                 on_change=self._on_slots)

    # 슬롯 콜백
    def _price(self, ticker):
        f = self.filters.get(ticker)
        return f.confirmed if f is not None else None

    def _pinned(self, ticker):
        f = self.filters.get(ticker)
        return bool(f and f.t12_hold)

    def _eligible(self, item):
        return item.market == "KR" or bool(self.cfg.us_realtime_verified)

    def _filter_for(self, item, now):
        f = self.filters.get(item.ticker)
        if f is None:
            f = TickerFilter(item.ticker, market=item.market, grade=item.grade or "B", now=now)
            self.filters[item.ticker] = f
            inf = self.instruments.get(item.ticker)
            if inf:
                f.set_limits(inf.get("upper_limit_price"), inf.get("lower_limit_price"), inf.get("limit_price_date"))
        elif item.grade:
            f.grade = item.grade
        return f

    def _on_slots(self, added, removed):
        now = self.clock()
        for t in added:
            item = self.slots.watch.get(t)
            if item is not None:
                self._filter_for(item, now).start_t12(now, "promoted")
        self._push_subscriptions()

    def ws_pairs(self):
        out = []
        day = self.us_session == "overnight"
        for t in sorted(self.slots.slots):
            item = self.slots.watch.get(t)
            if item is None:
                continue
            if item.market == "KR":
                nxt = (self.instruments.get(t) or {}).get("is_nxt_listed")
                out.append((kq.WS_TR_TOTAL if nxt else kq.WS_TR_KRX, kq.kr_code(t)))
            else:
                out.append((kq.WS_TR_US, kq.us_tr_key(t, self.us_exchange_of(t, item), day=day)))
        return out

    def _push_subscriptions(self):
        pairs = self.ws_pairs()
        self.code_map = {}
        for t in self.slots.slots:
            item = self.slots.watch.get(t)
            if item is None:
                continue
            self.code_map[kq.kr_code(t) if item.market == "KR" else t.upper()] = t
        if self.ws is not None:
            self.ws.set_subscriptions(pairs)

    # 입력
    def set_watchlist(self, items):
        now = self.clock()
        with self.lock:
            parsed = [it if isinstance(it, WatchItem) else WatchItem.from_dict(it) for it in items or []]
            parsed = [it for it in parsed if it.ticker]
            for it in parsed:
                self._filter_for(it, now)
            keep = {it.ticker for it in parsed}
            for t in list(self.filters):
                if t not in keep:
                    self.filters.pop(t, None)
            for dct in (self.poll_tried, self.us_exch_cursor, self.exch_probe_tried):   # M10 · M27: 감시 해제 종목 정리
                for t in [k for k in dct if k not in keep]:
                    dct.pop(t, None)
            added, removed = self.slots.set_watchlist(parsed, now)
            self._push_subscriptions()
            return {"ok": True, "watch_count": len(parsed), "slots_used": self.slots.used(),
                    "added": added, "removed": removed,
                    "s3_fallback": [t for t in keep if self.s3(t, now)[0]]}

    def on_records(self, tr_id, records, recv_ts):
        with self.lock:
            for rec in records:
                if tr_id == kq.WS_TR_US:
                    sess = _us_filter_session(self.us_session or "regular")
                    tk = kq.us_tick_from_record(rec, recv_ts, session=sess)
                    t = self.code_map.get(str(tk.get("code") or "").upper()) if tk else None
                else:
                    tk = kq.kr_tick_from_record(rec, recv_ts, tr_id=tr_id)
                    t = self.code_map.get(tk.get("code")) if tk else None
                if not tk or not t:
                    continue
                f = self.filters.get(t)
                if f is None:
                    continue
                if tk.get("halted") is not None:
                    f.set_market_state(recv_ts, halted=tk["halted"])
                if tk.get("cum_vol") not in (None, ""):
                    self.ws_vol[t] = tk.get("cum_vol")
                today = datetime.fromtimestamp(tk["ts"], kq.KST).strftime("%Y-%m-%d")
                try:
                    f.on_tick(Tick.from_dict(tk), today=today)
                except Exception as e:
                    log.debug("tick error %s: %s", t, type(e).__name__)
                    continue
                self.check_trigger(t, recv_ts)

    def on_resubscribe(self, keys, reason):
        now = self.clock()
        with self.lock:
            for t in self.slots.slots:
                f = self.filters.get(t)
                if f is not None:
                    f.start_t12(now, reason)

    # 트리거 근접 → nudge (가격 없음)
    def trigger_near(self, ticker):
        item = self.slots.watch.get(ticker)
        f = self.filters.get(ticker)
        if item is None or f is None or f.confirmed is None:
            return False
        p = f.confirmed
        if item.stop_price is not None and p <= item.stop_price * (1 + NUDGE_NEAR):
            return True
        if item.take_profit_price is not None and p >= item.take_profit_price * (1 - NUDGE_NEAR):
            return True
        return any(abs(p - lp) / lp <= NUDGE_NEAR for lp in item.limit_prices)

    def check_trigger(self, ticker, now):
        f = self.filters.get(ticker)
        if f is None or f.is_paused(now) or f.t12_hold:
            return False
        if not self.trigger_near(ticker):
            return False
        if now - self.last_nudge.get(ticker, 0.0) < NUDGE_DEBOUNCE_SEC:
            return False
        self.last_nudge[ticker] = now
        return self.nudger.push(ticker)

    # 주기 작업
    def tick(self, now=None):
        now = self.clock() if now is None else now
        kr_s, us_s = self.sessions(now)
        with self.lock:
            if self.us_session is not None and us_s != self.us_session:
                prev_day = self.us_session == "overnight"
                self.us_session = us_s
                if prev_day != (us_s == "overnight"):          # 주간거래 ↔ 정규 키 교체 → 재구독 + T12
                    for t in self.slots.slots:
                        item = self.slots.watch.get(t)
                        f = self.filters.get(t)
                        if item is not None and item.market == "US" and f is not None:
                            f.start_t12(now, "session_change")
                    self._push_subscriptions()
                    if self.ws is not None:
                        self.ws.resubscribe_all("session_change")
            else:
                self.us_session = us_s
            for t, f in self.filters.items():
                sess = _kr_filter_session(kr_s) if f.market == "KR" else _us_filter_session(us_s)
                f.evaluate(now, session=sess)
            self.slots.rebalance(now)
            for t in list(self.slots.slots):
                self.check_trigger(t, now)

    def sync_instruments(self, now=None, limit=5):
        """국내 감시 종목 종목 정보(NXT · 상하한가 · 레버리지) — 하루 1번, 실패면 10분 뒤 재시도. 폴링 버킷 사용."""
        if self.kis is None:
            return 0
        now = self.clock() if now is None else now
        today = datetime.fromtimestamp(now, kq.KST).strftime("%Y-%m-%d")
        done = 0
        for t, item in list(self.slots.watch.items()):
            if item.market != "KR" or done >= limit:
                continue
            inf = self.instruments.get(t) or {}
            complete = inf.get("synced") == today and inf.get("limit_price_date") == today and not inf.get("errors")
            if complete or now - self.instr_tried.get(t, -1e12) < INSTR_RETRY_SEC:
                continue
            self.instr_tried[t] = now
            info = self.kis.instrument_info(t, now=now, bucket=self.kis.budget.poll)
            info["synced"] = today
            with self.lock:
                old_nxt = (self.instruments.get(t) or {}).get("is_nxt_listed")
                self.instruments[t] = info
                f = self.filters.get(t)
                if f is not None:
                    f.set_limits(info.get("upper_limit_price"), info.get("lower_limit_price"),
                                 info.get("limit_price_date"))
                if old_nxt != info.get("is_nxt_listed") and t in self.slots.slots:
                    self._push_subscriptions()
            done += 1
        return done

    def poll_tier2(self, now=None):
        """슬롯 밖 감시 종목 REST 폴링 — 초당 2건 버킷(PR 2 하향), 손절선 가까운 순. 누적 거래량(acml_vol)도 넘긴다 (1번 서버 S2)."""
        if self.kis is None:
            return []
        now = self.clock() if now is None else now
        self.probe_slot_exchanges(now)
        with self.lock:
            cands = [(t, self.slots.stop_dist(it)) for t, it in self.slots.watch.items() if t not in self.slots.slots]
        plan = self.kis.budget.plan_polls
        try:
            picked = plan(cands, last_tried=self.poll_tried)                   # M10: 라운드 로빈 (기아 방지)
        except TypeError:                                                      # last_tried 를 모르는 예전 목 · 버킷
            picked = plan(cands)
        for t in picked:
            self.poll_tried[t] = now
            item = self.slots.watch.get(t)
            if item is None:
                continue
            try:
                if item.market == "KR":
                    row = self.kis.inquire_price(kq.kr_code(t)) or {}
                    px, vol = row.get("stck_prpr"), row.get("acml_vol")
                else:
                    row = self._us_poll(t, item)
                    px, vol = row.get("last"), row.get("tvol")
                v = dec(str(px).replace(",", "")) if px not in (None, "") else None
                if v is not None and v.is_finite() and v > 0:
                    av = dec(str(vol).replace(",", "")) if vol not in (None, "") else None
                    self.polled[t] = {"price": dstr(v), "ts": now, "source": "kis_rest",
                                      "acml_vol": dstr(av) if (av is not None and av.is_finite() and av >= 0) else None}
            except Exception as e:
                log.debug("poll %s: %s", t, type(e).__name__)
        return picked

    def probe_slot_exchanges(self, now=None, limit=1):
        """M27 — WS 슬롯에 올라간 미국 종목 중 거래소를 모르는(watchlist exchange 없음 · 판별 캐시 없음) 종목을
        REST 로 판별. 회차당 `limit` 종목 · 종목당 EXCH_PROBE_RETRY_SEC 쿨다운 · 첫 조회도 폴링 버킷 토큰을 쓴다
        (추가 거래소 조회는 `_us_poll` 이 토큰 1개씩). 판별되면 `_us_poll` 이 바로 재구독한다."""
        if self.kis is None:
            return []
        now = self.clock() if now is None else now
        with self.lock:
            todo = [(t, self.slots.watch.get(t)) for t in sorted(self.slots.slots)]
        todo = [(t, it) for t, it in todo if it is not None and it.market == "US" and not it.exchange
                and t not in self.us_exch and now - self.exch_probe_tried.get(t, -1e12) >= EXCH_PROBE_RETRY_SEC]
        budget = getattr(getattr(self.kis, "budget", None), "poll", None)
        done = []
        for t, it in todo[:max(0, limit)]:
            if budget is not None and not budget.try_acquire():
                break
            self.exch_probe_tried[t] = now
            try:
                self._us_poll(t, it)
            except Exception as e:
                log.debug("exch probe %s: %s", t, type(e).__name__)
            done.append(t)
        return done

    def us_exchange_of(self, ticker, item=None):
        """WS · REST 공용 거래소: watchlist 의 exchange → 판별 캐시 → NAS."""
        ex = getattr(item, "exchange", None) if item is not None else None
        return (ex or self.us_exch.get(ticker) or "NAS").upper()

    def _us_poll(self, ticker, item):
        """M7 — 미국 REST 시세. 아는 거래소(watchlist exchange → 캐시)로 먼저 1회, last 가 비면 남은 후보
        (NAS · NYS · AMS 순)를 차례로 조회해 양수 last 가 나오면 멈추고 캐시. 첫 조회 뒤 추가 조회는
        폴링 버킷 토큰을 1개씩 더 써서 초당 한도를 넘지 않는다 (토큰이 없으면 다음 폴링에서 이어 감)."""
        known = (item.exchange or self.us_exch.get(ticker) or "").upper() or None
        order = ([known] if known else []) + [ex for ex in US_EXCHANGES if ex != known]
        cur = self.us_exch_cursor.get(ticker)
        if cur in order:                                                       # M10: 지난번 멈춘 거래소부터 회전
            i0 = order.index(cur)
            order = order[i0:] + order[:i0]
        budget = getattr(getattr(self.kis, "budget", None), "poll", None)
        if self.us_session == "overnight":                                     # M26: 주간거래 코드(BAQ · BAY · BAA) 먼저
            tries = [(ex, c) for ex in order for c in dict.fromkeys((kq.US_EXCH_DAY.get(ex, ex), ex))]
        else:
            tries = [(ex, ex) for ex in order]
        for i, (ex, code) in enumerate(tries):
            if i and budget is not None and not budget.try_acquire():
                self.us_exch_cursor[ticker] = ex                               # 토큰 부족 → 다음 폴링에서 여기부터
                return {}
            row = self.kis.us_price(ticker, code) or {}
            if _positive(row.get("last")):
                if self.us_exch.get(ticker) != ex:
                    self.us_exch[ticker] = ex
                    with self.lock:                                            # M27: WS 슬롯이면 올바른 거래소 키로 재구독
                        if ticker in self.slots.slots:
                            self._push_subscriptions()
                self.us_exch_cursor.pop(ticker, None)
                return row
        self.us_exch_cursor.pop(ticker, None)                                  # 전부 돌았는데 없음 → 캐시 안 함
        return {}

    # 조회
    def s3(self, ticker, now):
        f = self.filters.get(ticker)
        reasons = self.slots.s3_reasons(ticker, now, t12_hold=bool(f and f.t12_hold),
                                        stale_s3=bool(f and f.stale_s3(now)))
        return bool(reasons), reasons

    def quote(self, ticker, need_orderbook=False):
        now = self.clock()
        t = str(ticker or "").strip().upper()
        with self.lock:
            f = self.filters.get(t)
            snap = f.snapshot(now) if f is not None else None
            s3, reasons = self.s3(t, now)
            tier = 1 if t in self.slots.slots else (2 if t in self.slots.watch else 0)
        out = {
            "ticker": t, "tier": tier,
            "confirmed_price": snap["confirmed_price"] if snap else None,
            "trade_ts": snap["trade_ts"] if snap else None,
            "recv_ts": snap["recv_ts"] if snap else None,
            "status": snap["status"] if (snap and tier == 1) else ("stale" if tier != 1 else "ok"),
            "halt_reason": snap["halt_reason"] if snap else None,
            "stale_duration_sec": snap["stale_duration_sec"] if snap else 0.0,
            "s3_fallback_required": s3,
            "s3_reasons": reasons,
            "filter_version": FILTER_VERSION,
        }
        if tier != 1 and t in self.polled:
            out["polled"] = dict(self.polled[t])
        av = self.ws_vol.get(t) if tier == 1 else (self.polled.get(t) or {}).get("acml_vol")
        try:
            out["acml_vol"] = dstr(dec(str(av).replace(",", ""))) if av not in (None, "") else None
        except Exception:
            out["acml_vol"] = None
        if need_orderbook:
            item = self.slots.watch.get(t)
            market = item.market if item else ("KR" if t.endswith((".KS", ".KQ")) else "US")
            if self.kis is None:
                out["orderbook"], out["orderbook_error"] = None, "kis_disabled"
            elif market != "KR":
                out["orderbook"], out["orderbook_error"] = None, "us_orderbook_not_supported"
            else:
                try:
                    out["orderbook"] = self.kis.orderbook(kq.kr_code(t))
                except kq.KisError as e:
                    out["orderbook"], out["orderbook_error"] = None, str(e)[:120]
        return out

    def nxt_check(self, ticker):
        t = str(ticker or "").strip().upper()
        inf = self.instruments.get(t)
        if self.kis is not None and t.endswith((".KS", ".KQ")) and self._nxt_needs_refresh(t, inf):
            inf = self._nxt_refresh(t, inf)
        keys = ("is_nxt_listed", "upper_limit_price", "lower_limit_price", "limit_price_date",
                "is_leveraged_or_inverse", "is_eligible", "eligibility_reason", "nxt_source")
        base = {"ticker": t}
        for k in keys:
            base[k] = (inf or {}).get(k)
        if inf is None:
            base.update({"is_nxt_listed": False, "is_eligible": False, "eligibility_reason": "unknown",
                         "nxt_source": "never", "is_leveraged_or_inverse": False})
        return base

    def _nxt_needs_refresh(self, t, inf):
        """M26 — 캐시 없음은 바로, 캐시가 어제 것(synced) 이거나 KST 08:00 이후 상·하한가가 오늘 것이 아니면
        NXT_CHECK_RETRY_SEC 쿨다운 뒤 재조회."""
        if inf is None:
            return True
        now = self.clock()
        kst = datetime.fromtimestamp(now, kq.KST)
        today = kst.strftime("%Y-%m-%d")
        stale = inf.get("synced") != today or (kst.hour >= 8 and inf.get("limit_price_date") != today)
        return stale and now - self.nxt_tried.get(t, -1e12) >= NXT_CHECK_RETRY_SEC

    def _nxt_refresh(self, t, old):
        now = self.clock()
        self.nxt_tried[t] = now
        try:
            info = self.kis.instrument_info(t, now=now, bucket=self.kis.budget.poll)
        except Exception as e:                                             # 예상 밖 오류 → 기존 캐시 유지
            log.warning("[ARENA-W] nxt_check %s 재조회 실패: %s", t, type(e).__name__)
            return old
        if old and not (info.get("upper_limit_price") and info.get("lower_limit_price")):
            for k in ("upper_limit_price", "lower_limit_price", "limit_price_date"):   # 상하한가 실패 → 직전 값 유지
                info[k] = old.get(k)
        info["synced"] = datetime.fromtimestamp(now, kq.KST).strftime("%Y-%m-%d")
        with self.lock:
            self.instruments[t] = info
            f = self.filters.get(t)
            if f is not None:
                f.set_limits(info.get("upper_limit_price"), info.get("lower_limit_price"),
                             info.get("limit_price_date"))
        return info

    def nxt_list(self):
        with self.lock:
            ts = list(self.instruments)
        return {"items": [self.nxt_check(t) for t in sorted(ts)], "as_of": self.clock()}

    def health(self):
        now = self.clock()
        with self.lock:
            stale = sum(1 for f in self.filters.values() if f.stale_since is not None)
            return {
                "ok": True,
                "uptime_sec": round(now - self.started_at, 1),
                "rss_mb": rss_mb(),
                "ws_connected": bool(self.ws and self.ws.connected),
                "ws_reconnects": getattr(self.ws, "reconnects", 0) if self.ws else 0,
                "slots_used": self.slots.used(),
                "slots_capacity": self.slots.capacity,
                "stale_count": stale,
                "watch_count": len(self.slots.watch),
                "kis_enabled": self.kis is not None,
                "us_realtime_verified": bool(self.cfg.us_realtime_verified),
                "nudge_sent": self.nudger.sent,
                "nudge_errors": self.nudger.errors,
                "filter_version": FILTER_VERSION,
            }


# ── HTTP ──────────────────────────────────────────────
class Handler(BaseHTTPRequestHandler):
    server_version = "arena-worker"
    sys_version = ""

    def log_message(self, fmt, *args):          # 기본 접근 로그 끔 (쿼리 · 헤더 노출 방지)
        return

    def _send(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _auth(self, body):
        ip = self.client_address[0]
        # 같은 VM 의 봇 러너(루프백)는 출발지 IP 고정 검사만 건너뛴다 — HMAC 서명 · 재전송 검사는 그대로
        remote = None if ip in ("127.0.0.1", "::1") else ip
        ok, why = self.server.verifier.verify(self.headers, self.command, self.path, body, remote_addr=remote)
        if not ok:
            log.warning("auth reject %s %s: %s", self.command, urlsplit(self.path).path, why)
            self._send(401, {"error": "unauthorized"})
        return ok

    def _read_body(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = -1
        if n < 0 or n > MAX_BODY:
            return None
        return self.rfile.read(n) if n else b""

    def do_GET(self):
        if not self._auth(b""):
            return
        w = self.server.worker
        u = urlsplit(self.path)
        q = parse_qs(u.query)
        try:
            if u.path == "/internal/health":
                return self._send(200, w.health())
            if u.path == "/internal/quote":
                t = (q.get("ticker") or [""])[0]
                if not t:
                    return self._send(400, {"error": "ticker required"})
                ob = (q.get("need_orderbook") or ["0"])[0] == "1"
                return self._send(200, w.quote(t, need_orderbook=ob))
            if u.path == "/internal/nxt_list":
                return self._send(200, w.nxt_list())
            if u.path == "/internal/nxt_check":
                t = (q.get("ticker") or [""])[0]
                if not t:
                    return self._send(400, {"error": "ticker required"})
                return self._send(200, w.nxt_check(t))
            return self._send(404, {"error": "not found"})
        except Exception as e:
            log.warning("GET %s error: %s", u.path, type(e).__name__)
            return self._send(500, {"error": "internal"})

    def do_POST(self):
        body = self._read_body()
        if body is None:
            return self._send(413, {"error": "body too large"})
        if not self._auth(body):
            return
        u = urlsplit(self.path)
        if u.path != "/internal/watchlist":
            return self._send(404, {"error": "not found"})
        try:
            j = json.loads(body or b"{}")
            items = j.get("items") if isinstance(j, dict) else None
            if not isinstance(items, list):
                return self._send(400, {"error": "items must be a list"})
            return self._send(200, self.server.worker.set_watchlist(items))
        except ValueError:
            return self._send(400, {"error": "bad json"})
        except Exception as e:
            log.warning("POST watchlist error: %s", type(e).__name__)
            return self._send(500, {"error": "internal"})


def make_server(worker, cfg, host=None, port=None, verifier=None):
    srv = ThreadingHTTPServer((host or cfg.bind_host, cfg.bind_port if port is None else port), Handler)
    srv.daemon_threads = True
    srv.worker = worker
    srv.verifier = verifier or Verifier(cfg.shared_secret, allowed_ip=cfg.allowed_main_vm_ip)
    return srv


def _loop(worker, stop):
    while not stop.is_set():
        try:
            worker.tick()
        except Exception as e:
            log.warning("tick error: %s", type(e).__name__)
        stop.wait(1.0)


def _poller(worker, stop):
    while not stop.is_set():
        try:
            worker.sync_instruments()
            worker.poll_tier2()
        except Exception as e:
            log.warning("poller error: %s", type(e).__name__)
        stop.wait(1.0)


def main():
    logging.basicConfig(level=os.environ.get("ARENA_LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    cfg = cfgmod.load()
    if not cfg.shared_secret:
        raise SystemExit("INTERNAL_SHARED_SECRET is required")
    kis = ws = None
    worker = Worker(cfg)
    if cfg.kis_enabled:
        kis = kq.KisQuoteClient(cfg)
        ws = kq.KisWsClient(cfg, kis, on_records=worker.on_records, on_resubscribe=worker.on_resubscribe)
        worker.kis, worker.ws = kis, ws
        ws.start()
    else:
        log.warning("KIS_QUOTE_APP_KEY/SECRET not set — WS · REST disabled")
    worker.nudger.start()
    stop = threading.Event()
    threading.Thread(target=_loop, args=(worker, stop), name="tick-loop", daemon=True).start()
    threading.Thread(target=_poller, args=(worker, stop), name="poller", daemon=True).start()
    srv = make_server(worker, cfg)
    log.info("arena worker listening on %s:%s", cfg.bind_host, cfg.bind_port)
    try:
        srv.serve_forever()
    finally:
        stop.set()
        if ws is not None:
            ws.stop()


if __name__ == "__main__":
    main()
