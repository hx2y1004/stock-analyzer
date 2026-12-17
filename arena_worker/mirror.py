"""AI 아레나 한투(KIS) 목표 비중 미러링 (PR 4) — `python -m arena_worker.mirror [--once]`.

동작 (5분마다, ARENA_MIRROR_INTERVAL_SEC):
 1. 1번 VM 내부 HMAC 엔드포인트 GET /api/arena/v1/internal/mirror-target 로 미러링 설정 · 대상 에이전트 종목별 비중 · 총자산 조회
 2. 한투 실잔고 조회 → 계좌 평가총액(국내 총평가 + 미국 주식 평가 × 1번 VM 평가 환율) × 목표 비중 → 종목별 목표 정수 수량
    (국내 · 미국 호가 단위, 최소 주문 금액 ARENA_MIRROR_MIN_ORDER_KRW 필터)
 3. 매도 먼저, 매수 나중. 매도 수량 = min(목표 대비 초과 수량, 한투 실잔고 매도 가능 수량) — 공매도 · 초과 매도 원천 차단
    정규장이 아닌 시장의 주문은 보류 (held_closed)
 4. 미국 지정가 매도가 다음 점검(ARENA_MIRROR_US_RETRY_SEC 뒤)까지 미체결이면 현재가 -1.0% 로 1번만 정정
 5. 대사 결과를 POST /api/arena/v1/internal/mirror-sync 로 보고 (실잔고 · 목표 수량 · reconcile_status)

안전장치
· 미러링이 관리하는 종목 = 목표에 있거나 미러링이 산 적이 있는 종목만. 그 밖의 한투 보유 종목은 절대 건드리지 않는다
  (그래도 전용 계좌 사용을 권장 — 같은 종목을 사람이 직접 들고 있으면 목표 수량에 맞춰 줄일 수 있다).
· 1번 VM 이 미러링을 끄면(enabled=false) 주문하지 않는다 (기존 보유를 청산하지도 않는다).
· 주문용 키가 없거나 KIS_ENV 가 잘못되면 no-op / 기동 거절 (brokers/kis_order.py).
· 미국 USD 예수금은 평가총액에 넣지 않는다 (국내 총평가 + 미국 주식 평가만) — 통합증거금 계좌는 보수적으로 작게 잡힌다.
"""
import argparse
import json
import logging
import os
import threading
import time
from datetime import datetime
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from arena_worker.brokers.kis_order import (KisEnvError, KisOrderClient, KisOrderError, dec, load_order_config)
from arena_worker.config import redact
from arena_worker.hmac_auth import Signer

log = logging.getLogger("arena_worker.mirror")

ET = ZoneInfo("America/New_York")
TARGET_PATH = "/api/arena/v1/internal/mirror-target"
SYNC_PATH = "/api/arena/v1/internal/mirror-sync"
INTERVAL_SEC = 300
US_RETRY_SEC = 60
US_RETRY_DISCOUNT = Decimal("0.01")        # 현재가 대비 -1.0% · 1회만
MIN_ORDER_KRW = 100_000
INFLIGHT_SEC = 600
HTTP_TIMEOUT = 5


# ── 호가 단위 ─────────────────────────────────────────
def kr_tick(price, is_etf=False):
    p = Decimal(price)
    if is_etf:
        return Decimal(5) if p >= 2000 else Decimal(1)
    for lim, t in ((2000, 1), (5000, 5), (20000, 10), (50000, 50), (200000, 100), (500000, 500)):
        if p < lim:
            return Decimal(t)
    return Decimal(1000)


def us_tick(price):
    return Decimal("0.01") if Decimal(price) >= 1 else Decimal("0.0001")


def round_tick(market, price, up, tick=None):
    p = Decimal(price)
    t = Decimal(tick) if tick is not None else (kr_tick(p) if market == "KR" else us_tick(p))
    if t <= 0:
        return p
    q = (p / t).to_integral_value(rounding=ROUND_CEILING if up else ROUND_FLOOR)
    out = q * t
    return out if market == "US" else out.quantize(Decimal(1))


def norm_odno(x):
    s = str(x or "").strip()
    return s.lstrip("0") or s


def target_qty(equity_krw, weight, price_local, fx=None):
    """계좌 평가총액 × 목표 비중 ÷ (현지가 × 환율) → 내림 정수."""
    if not equity_krw or weight is None or price_local is None or price_local <= 0:
        return 0
    unit = Decimal(price_local) * (Decimal(fx) if fx else Decimal(1))
    if unit <= 0:
        return 0
    return max(0, int((Decimal(equity_krw) * Decimal(weight) / unit).to_integral_value(rounding=ROUND_FLOOR)))


def clamp_sell(excess_qty, sellable_qty):
    """초과 매도 안전장치: min(원장 기준 초과 수량, 한투 실잔고 매도 가능 수량), 음수 없음."""
    return max(0, min(int(excess_qty), int(sellable_qty)))


# ── 1번 VM 내부 클라이언트 ─────────────────────────────
class MainInternalClient:
    def __init__(self, base, secret, http=None, clock=time.time):
        if http is None:
            import requests as http
        self.base = str(base or "").rstrip("/")
        self.signer = Signer(secret, clock=clock) if secret else None
        self.http = http
        self._prefix = urlsplit(self.base).path.rstrip("/") if self.base else ""

    @property
    def enabled(self):
        return bool(self.base and self.signer)

    def _req(self, method, path, body=b""):
        full = self._prefix + path
        for attempt in range(2):                      # 다른 프로세스 서명과 seq 가 겹쳐 401(replay) 이면 새 seq 로 1번 더
            h = {"Content-Type": "application/json"}
            h.update(self.signer.headers(method, full, body))
            if method == "GET":
                r = self.http.get(self.base + path, headers=h, timeout=HTTP_TIMEOUT)
            else:
                r = self.http.post(self.base + path, data=body, headers=h, timeout=HTTP_TIMEOUT)
            if r.status_code == 401 and attempt == 0:
                continue
            if r.status_code != 200:
                raise RuntimeError(f"main_http_{r.status_code}")
            return r.json()
        raise RuntimeError("main_http_401")

    def target(self):
        return self._req("GET", TARGET_PATH)

    def sync(self, payload):
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8")
        return self._req("POST", SYNC_PATH, body)


# ── 상태 파일 (관리 종목 · 미국 매도 재시도) ────────────────────
class MirrorState:
    def __init__(self, path=None):
        self.path = os.path.expanduser(path) if path else None
        self.lock = threading.Lock()
        d = self._load()
        self.managed = d.get("managed") or {}          # ticker → {"market", "exch"?}
        self.us_sells = d.get("us_sells") or {}        # odno → {ticker, exch, qty, price, placed_at, retried}
        self.inflight = d.get("inflight") or {}        # ticker → 주문 시각

    def _load(self):
        if not self.path:
            return {}
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                d = json.load(f)
            return d if isinstance(d, dict) else {}
        except Exception:
            return {}

    def save(self):
        if not self.path:
            return
        try:
            d = os.path.dirname(self.path)
            if d:
                os.makedirs(d, mode=0o700, exist_ok=True)
            tmp = self.path + ".tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"managed": self.managed, "us_sells": self.us_sells, "inflight": self.inflight}, f)
            os.replace(tmp, self.path)
        except Exception as e:
            log.warning("mirror state save failed: %s", type(e).__name__)


def _default_sessions(now):
    from arena_worker.server import _sessions
    return _sessions(now)


# ── 계획 ─────────────────────────────────────────────
def kis_equity_krw(kr_bal, us_bal, fx):
    total = kr_bal.get("total_eval_krw")
    if total is None:
        return None
    eq = Decimal(int(total))
    for p in (us_bal or {}).values():
        if p.get("price") is not None and fx:
            eq += Decimal(p["qty"]) * Decimal(p["price"]) * Decimal(fx)
    return int(eq)


def compute_plan(target, kr_bal, us_bal, managed, min_order_krw=MIN_ORDER_KRW, equity_krw=None):
    """→ (orders, rows). orders = [{ticker, market, side, qty, ref_price, exch?, tick?}] (매도 먼저),
    rows = 대사 보고용 [{ticker, market, kis_qty, target_qty, avg_price, status}]."""
    fx = dec(target.get("fx_rate"))
    eq = equity_krw if equity_krw is not None else kis_equity_krw(kr_bal, us_bal, fx)
    tgt = {p["ticker"]: p for p in target.get("positions") or [] if p.get("ticker")}
    tickers = sorted(set(tgt) | set(managed or {}))
    orders, rows = [], []
    for t in tickers:
        tp = tgt.get(t) or {}
        market = tp.get("market") or (managed.get(t) or {}).get("market") or ("KR" if t.endswith((".KS", ".KQ")) else "US")
        if market == "KR":
            held = (kr_bal.get("positions") or {}).get(t[:6]) or {}
        else:
            held = (us_bal or {}).get(t) or {}
        kq, sellable = int(held.get("qty") or 0), int(held.get("sellable") or 0)
        price = dec(tp.get("price")) or held.get("price")
        w = dec(tp.get("weight")) if tp else Decimal(0)
        rate = fx if market == "US" else None
        if market == "US" and not fx:
            tq = kq                                    # 환율을 모르면 미국 종목은 건드리지 않는다
        else:
            tq = target_qty(eq, w, price, rate) if (tp and eq) else 0
        row = {"ticker": t, "market": market, "kis_qty": kq, "target_qty": tq,
               "avg_price": str(held.get("avg_price")) if held.get("avg_price") is not None else None}
        unit_krw = (Decimal(price) * (fx if market == "US" else Decimal(1))) if (price and (market == "KR" or fx)) else None
        if kq > tq:
            q = clamp_sell(kq - tq, sellable)
            if q > 0 and unit_krw is not None and q * unit_krw >= min_order_krw:
                orders.append({"ticker": t, "market": market, "side": "SELL", "qty": q, "ref_price": price,
                               "exch": held.get("exch"), "tick": tp.get("tick_size")})
        elif tq > kq and unit_krw is not None:
            q = tq - kq
            if q * unit_krw >= min_order_krw:
                orders.append({"ticker": t, "market": market, "side": "BUY", "qty": q, "ref_price": price,
                               "exch": held.get("exch"), "tick": tp.get("tick_size")})
        row["status"] = "ok" if kq == tq else "drift"
        rows.append(row)
    orders.sort(key=lambda o: (o["side"] != "SELL", o["ticker"]))
    return orders, rows


# ── 엔진 ─────────────────────────────────────────────
class MirrorEngine:
    def __init__(self, broker, main, state=None, clock=time.time, sessions=None, min_order_krw=MIN_ORDER_KRW,
                 us_retry_sec=US_RETRY_SEC, kis_env="paper"):
        self.broker = broker
        self.main = main
        self.state = state or MirrorState()
        self.clock = clock
        self.sessions = sessions or _default_sessions
        self.min_order = min_order_krw
        self.us_retry_sec = us_retry_sec
        self.kis_env = kis_env
        self.last = None

    def _open(self, market, now):
        try:
            kr, us = self.sessions(now)
        except Exception:
            return False
        return (kr if market == "KR" else us) == "regular"

    def _secrets(self):
        try:
            return self.broker.cfg.secrets()
        except Exception:
            return []

    def place(self, o, now):
        """주문 1건 → 결과 dict. 정규장이 아니면 보류."""
        t, side, qty = o["ticker"], o["side"], int(o["qty"])
        if not self._open(o["market"], now):
            return {"ticker": t, "side": side, "qty": qty, "status": "held_closed"}
        fl = self.state.inflight.get(t)
        if fl and now - float(fl) < INFLIGHT_SEC:
            return {"ticker": t, "side": side, "qty": qty, "status": "inflight"}
        try:
            if o["market"] == "KR":
                px = round_tick("KR", o["ref_price"], up=(side == "BUY"), tick=o.get("tick"))
                odno = self.broker.kr_order(t[:6], side, qty, px)
            else:
                exch = o.get("exch") or (self.state.managed.get(t) or {}).get("exch") or self.broker.resolve_us_exch(t)
                if not exch:
                    return {"ticker": t, "side": side, "qty": qty, "status": "no_exchange"}
                live = self.broker.us_price(t, exch) or o["ref_price"]
                px = round_tick("US", Decimal(live) * (Decimal("1.002") if side == "BUY" else Decimal(1)), up=(side == "BUY"))
                odno = self.broker.us_order(t, exch, side, qty, px)
                if side == "SELL" and odno:
                    self.state.us_sells[norm_odno(odno)] = {"ticker": t, "exch": exch, "qty": qty, "price": str(px),
                                                            "placed_at": now, "retried": False}
                o["exch"] = exch
        except KisOrderError as e:
            return {"ticker": t, "side": side, "qty": qty, "status": "rejected", "error": redact(e, self._secrets())}
        self.state.inflight[t] = now
        if side == "BUY":
            m = {"market": o["market"]}
            if o.get("exch"):
                m["exch"] = o["exch"]
            self.state.managed[t] = m
        return {"ticker": t, "side": side, "qty": qty, "status": "submitted", "price": str(px), "odno": odno}

    def retry_us_sells(self, now):
        """미국 지정가 매도 미체결 → 현재가 -1.0% 로 1회만 정정. 정정했든 실패했든 다시는 안 한다."""
        due = {k: v for k, v in self.state.us_sells.items()
               if not v.get("retried") and now - float(v.get("placed_at") or 0) >= self.us_retry_sec}
        if not due or not self._open("US", now):
            return []
        try:
            unfilled = self.broker.us_unfilled(datetime.fromtimestamp(now, ET).strftime("%Y%m%d"))
        except KisOrderError:
            return []
        out = []
        for odno, v in due.items():
            left = int(unfilled.get(odno, 0))
            v["retried"] = True
            if left <= 0:
                continue
            live = self.broker.us_price(v["ticker"], v["exch"]) or dec(v.get("price"))
            if live is None:
                continue
            px = round_tick("US", Decimal(live) * (1 - US_RETRY_DISCOUNT), up=False)
            try:
                new = self.broker.us_modify(v["ticker"], v["exch"], odno, left, px)
                out.append({"ticker": v["ticker"], "odno": odno, "new_odno": new, "qty": left, "price": str(px),
                            "status": "repriced"})
            except KisOrderError as e:
                out.append({"ticker": v["ticker"], "odno": odno, "status": "reprice_failed",
                            "error": redact(e, self._secrets())})
        for k in [k for k, v in self.state.us_sells.items() if v.get("retried") and now - float(v.get("placed_at") or 0) > 86400]:
            self.state.us_sells.pop(k, None)
        return out

    def step(self, now=None, report=True):
        """1회: 목표 조회 → 잔고 → 주문 → 미국 매도 재시도 → 대사 보고. → 결과 dict."""
        now = self.clock() if now is None else now
        res = {"at": now, "kis_env": self.kis_env, "orders": [], "retries": []}
        try:
            tgt = self.main.target()
        except Exception as e:
            res.update(reconcile_status="error", error=f"target:{type(e).__name__}")
            self.last = res
            return res
        res["agent_slug"] = tgt.get("agent_slug")
        try:
            kr_bal = self.broker.kr_balance()
            us_bal = self.broker.us_balance()
        except KisOrderError as e:
            res.update(reconcile_status="error", error="balance:" + redact(e, self._secrets()))
            self._report(res, [], report)
            return res
        if not tgt.get("enabled"):
            res["reconcile_status"] = "disabled"
            _orders, rows = compute_plan({"positions": [], "fx_rate": tgt.get("fx_rate")}, kr_bal, us_bal,
                                         self.state.managed, self.min_order)
            self._report(res, rows, report)
            return res
        fx = dec(tgt.get("fx_rate"))
        eq = kis_equity_krw(kr_bal, us_bal, fx)
        res["kis_equity_krw"] = eq
        if eq is None:
            res.update(reconcile_status="error", error="no_total_eval")
            self._report(res, [], report)
            return res
        orders, rows = compute_plan(tgt, kr_bal, us_bal, self.state.managed, self.min_order, equity_krw=eq)
        for o in orders:
            if o["side"] == "BUY" and tgt.get("kill_switch_on"):
                res["orders"].append({"ticker": o["ticker"], "side": "BUY", "qty": o["qty"], "status": "held_kill_switch"})
                continue
            res["orders"].append(self.place(o, now))
        res["retries"] = self.retry_us_sells(now)
        for t in [t for t in list(self.state.managed) if not any(r["ticker"] == t and (r["kis_qty"] or r["target_qty"]) for r in rows)]:
            self.state.managed.pop(t, None)
        for t in [t for t, ts in self.state.inflight.items() if now - float(ts) >= INFLIGHT_SEC]:
            self.state.inflight.pop(t, None)
        self.state.save()
        res["reconcile_status"] = "ok" if all(r["status"] == "ok" for r in rows) else "drift"
        self._report(res, rows, report)
        return res

    def _report(self, res, rows, report):
        self.last = res
        if not report:
            return
        payload = {"reconciled_at": res["at"], "kis_env": self.kis_env, "reconcile_status": res.get("reconcile_status"),
                   "agent_slug": res.get("agent_slug"), "kis_equity_krw": res.get("kis_equity_krw"),
                   "error": res.get("error"), "positions": rows,
                   "orders": [{k: o.get(k) for k in ("ticker", "side", "qty", "status", "price")} for o in res["orders"]],
                   "retries": len(res.get("retries") or [])}
        try:
            self.main.sync(payload)
        except Exception as e:
            log.warning("mirror-sync report failed: %s", type(e).__name__)


def _int_env(v, default, lo, hi):
    try:
        x = int(str(v).strip())
        return x if lo <= x <= hi else default
    except (TypeError, ValueError):
        return default


def build_engine(env=None, http=None):
    """→ MirrorEngine | None(주문용 키 없음 = no-op). KIS_ENV 오류는 KisEnvError 그대로."""
    e = os.environ if env is None else env
    cfg = load_order_config(e)
    if not cfg.enabled:
        log.warning("KIS order keys not set (%s) — mirror disabled (no-op)", cfg.env)
        return None
    base = (e.get("ARENA_MAIN_INTERNAL_URL") or "").strip()
    secret = (e.get("INTERNAL_SHARED_SECRET") or "").strip()
    main = MainInternalClient("" if ("<" in base or ">" in base) else base, secret, http=http)
    if not main.enabled:
        log.warning("ARENA_MAIN_INTERNAL_URL / INTERNAL_SHARED_SECRET not set — mirror disabled (no-op)")
        return None
    return MirrorEngine(KisOrderClient(cfg, http=http), main,
                        state=MirrorState((e.get("ARENA_MIRROR_STATE_PATH") or "").strip() or "~/.arena_worker/mirror_state.json"),
                        min_order_krw=_int_env(e.get("ARENA_MIRROR_MIN_ORDER_KRW"), MIN_ORDER_KRW, 0, 10**10),
                        us_retry_sec=_int_env(e.get("ARENA_MIRROR_US_RETRY_SEC"), US_RETRY_SEC, 10, 3600),
                        kis_env=cfg.env)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m arena_worker.mirror")
    ap.add_argument("--once", action="store_true", help="1회 대사 · 주문만 하고 끝")
    args = ap.parse_args(argv)
    logging.basicConfig(level=os.environ.get("ARENA_LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    try:
        eng = build_engine()
    except KisEnvError as e:
        raise SystemExit(str(e))
    if eng is None:
        return 0
    interval = _int_env(os.environ.get("ARENA_MIRROR_INTERVAL_SEC"), INTERVAL_SEC, 60, 3600)
    log.info("arena mirror started (env=%s, interval=%ss)", eng.kis_env, interval)
    while True:
        try:
            res = eng.step()
            log.info("mirror step: %s · orders %d · retries %d", res.get("reconcile_status"), len(res["orders"]),
                     len(res.get("retries") or []))
        except Exception as ex:
            log.warning("mirror step error: %s", type(ex).__name__)
        if args.once:
            return 0
        end = time.time() + interval
        while time.time() < end:               # 미국 매도 재시도는 대사 주기보다 자주 확인
            time.sleep(min(US_RETRY_SEC / 2, max(1, end - time.time())))
            try:
                eng.retry_us_sells(time.time())
                eng.state.save()
            except Exception:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
