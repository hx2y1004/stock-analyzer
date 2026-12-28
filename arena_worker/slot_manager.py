"""한·미 통합 1티어 40슬롯 (한투 WS 등록 상한) 우선순위 · 선점 핑퐁 방지.

우선순위 (작을수록 먼저):
  0군  손절선 · 추적 익절선 중 가까운 쪽까지 ≤ 5%p (선 아래 = 음수 포함) → 거리 가까운 순
  1군  미체결 지정가 ±5% 이내                                 → 거리 가까운 순
  2군  나머지 보유 (실험실이 아닌 계좌가 1개라도 보유)          → 보유 수 많은 순 → 변동성 높은 순 → 거리 순
  3군  실험실 계좌만 보유                                      → 위와 같은 순
  4군  일반 감시 (보유 없음)
  예전 1번 VM 요청(trail_price · non_lab_holders 키 없음)은 non_lab_holders = holders 로 보아 예전 순서 그대로다.

선점 핑퐁 방지:
  1. 슬롯에 들어온 지 5분 미만인 종목은, 새 후보의 손절(추적) 거리가 1.0%p 이상 더 가까울 때만 밀어냄.
  2. 보호 슬롯(T12 보류 중 · 손절선 아래 T6 판정 중)은 밀어내지 않음 — 보호는 최대 5분.
  3. S3-Fallback 필요: 슬롯 밖(만석 미편입 · 선점 강등 · 자격 없음) · T12 보류 · T11 지연 60초↑.

거리 단위는 %p (Decimal). 손절 거리 = (현재가 − 손절가) ÷ 현재가 × 100 (롱 기준 — 인버스 ETF 도 롱 보유).
"""
import threading
from decimal import Decimal

from arena_worker.tick_filter import dec

CAPACITY = 40
STOP_NEAR_PCT = Decimal("5")
LIMIT_NEAR_PCT = Decimal("5")
HYSTERESIS_SEC = 300
PREEMPT_MARGIN_PCT = Decimal("1.0")
PIN_MAX_SEC = 300
INF = Decimal("Infinity")


class WatchItem:
    __slots__ = ("ticker", "market", "exchange", "stop_price", "take_profit_price", "limit_prices",
                 "holders", "volatility", "ref_price", "grade", "trail_price", "non_lab_holders")

    def __init__(self, ticker, market=None, exchange=None, stop_price=None, take_profit_price=None,
                 limit_prices=None, holders=1, volatility=None, ref_price=None, grade=None,
                 trail_price=None, non_lab_holders=None):
        self.ticker = str(ticker).strip().upper()
        if market:
            self.market = "US" if str(market).upper() == "US" else "KR"
        else:
            self.market = "KR" if self.ticker.endswith((".KS", ".KQ")) or self.ticker.isdigit() else "US"
        self.exchange = (exchange or "").upper() or None
        self.stop_price = _d(stop_price)
        self.take_profit_price = _d(take_profit_price)
        self.limit_prices = [x for x in (_d(v) for v in (limit_prices or [])) if x is not None]
        self.trail_price = _d(trail_price)
        self.holders = _count(holders)
        self.non_lab_holders = self.holders if non_lab_holders is None else min(self.holders, _count(non_lab_holders))
        self.volatility = _d(volatility) or Decimal("0")
        self.ref_price = _d(ref_price)
        self.grade = grade if grade in ("A", "B", "C") else None

    @classmethod
    def from_dict(cls, d):
        return cls(d.get("ticker"), market=d.get("market"), exchange=d.get("exchange"),
                   stop_price=d.get("stop_price"), take_profit_price=d.get("take_profit_price"),
                   limit_prices=d.get("limit_prices"), holders=d.get("holders", 1),
                   volatility=d.get("volatility"), ref_price=d.get("ref_price"), grade=d.get("grade"),
                   trail_price=d.get("trail_price"), non_lab_holders=d.get("non_lab_holders"))


def _count(v):
    try:
        return max(0, int(v or 0))
    except (TypeError, ValueError):
        return 0


def _d(v):
    if v is None or v == "":
        return None
    try:
        x = dec(v)
    except Exception:
        return None
    return x if x.is_finite() and x > 0 else None


class SlotManager:
    def __init__(self, capacity=CAPACITY, price_of=None, is_pinned=None, eligible=None, on_change=None):
        self.capacity = capacity
        self.price_of = price_of or (lambda t: None)          # ticker → 확인가(Decimal) | None
        self.is_pinned = is_pinned or (lambda t: False)       # ticker → T12 보류 · 손절 아래 판정 중
        self.eligible = eligible or (lambda item: True)       # WatchItem → WS 슬롯 자격 (미국 실시간 미검증이면 False)
        self.on_change = on_change                            # (added, removed) → None
        self.watch = {}
        self.slots = {}           # ticker → 편입 시각
        self.demoted = {}         # ticker → 강등 시각
        self.pinned_since = {}
        self._lock = threading.RLock()

    # ── 거리 ──────────────────────────────────────────
    def _price(self, item):
        p = None
        try:
            p = self.price_of(item.ticker)
        except Exception:
            p = None
        p = _d(p) if p is not None else None
        return p or item.ref_price

    def stop_dist(self, item):
        p = self._price(item)
        if p is None or item.stop_price is None:
            return None
        return (p - item.stop_price) / p * 100

    def exit_dist(self, item):
        """손절선 · 추적 익절선 중 가까운 쪽까지 거리 (%p) | None."""
        p, sd = self._price(item), self.stop_dist(item)
        if p is None or item.trail_price is None:
            return sd
        td = (p - item.trail_price) / p * 100
        return td if sd is None else min(sd, td)

    def limit_dist(self, item):
        p = self._price(item)
        if p is None or not item.limit_prices:
            return None
        return min(abs(p - lp) / p * 100 for lp in item.limit_prices)

    def key(self, item):
        sd, ld = self.exit_dist(item), self.limit_dist(item)
        if sd is not None and sd <= STOP_NEAR_PCT:
            return (0, sd, Decimal(0), Decimal(0), item.ticker)
        if ld is not None and ld <= LIMIT_NEAR_PCT:
            return (1, ld, Decimal(0), Decimal(0), item.ticker)
        group = 2 if item.non_lab_holders else 3 if item.holders else 4
        return (group, -Decimal(item.non_lab_holders or item.holders), -item.volatility, sd if sd is not None else INF, item.ticker)

    # ── 보호 ──────────────────────────────────────────
    def protected(self, ticker, now):
        try:
            pin = bool(self.is_pinned(ticker))
        except Exception:
            pin = False
        item = self.watch.get(ticker)
        if not pin and item is not None:
            sd = self.exit_dist(item)
            pin = sd is not None and sd <= 0          # 손절선 · 추적선 아래 → T6 판정 중
        if not pin:
            self.pinned_since.pop(ticker, None)
            return False
        since = self.pinned_since.setdefault(ticker, now)
        return (now - since) < PIN_MAX_SEC

    def _can_preempt(self, cand, victim_t, now):
        victim = self.watch[victim_t]
        if self.protected(victim_t, now):
            return False
        if not self.key(cand) < self.key(victim):
            return False
        held = now - self.slots[victim_t]
        if held >= HYSTERESIS_SEC:
            return True
        sc, sv = self.exit_dist(cand), self.exit_dist(victim)
        if sc is None:
            return False
        if sv is None:
            return True
        return sc <= sv - PREEMPT_MARGIN_PCT

    # ── 갱신 ──────────────────────────────────────────
    def set_watchlist(self, items, now):
        with self._lock:
            w = {}
            for it in items:
                if not isinstance(it, WatchItem):
                    it = WatchItem.from_dict(it)
                if it.ticker:
                    w[it.ticker] = it
            self.watch = w
            for t in list(self.demoted):
                if t not in w:
                    self.demoted.pop(t, None)
            return self.rebalance(now)

    def rebalance(self, now):
        with self._lock:
            added, removed = [], []
            for t in list(self.slots):
                if t not in self.watch or not self._eligible(self.watch[t]):
                    self.slots.pop(t)
                    removed.append(t)
            cands = sorted((it for t, it in self.watch.items() if t not in self.slots and self._eligible(it)),
                           key=self.key)
            rest = []
            for it in cands:
                if len(self.slots) < self.capacity:
                    self.slots[it.ticker] = now
                    self.demoted.pop(it.ticker, None)
                    added.append(it.ticker)
                else:
                    rest.append(it)
            for it in rest:
                victims = [v for v in self.slots if self._can_preempt(it, v, now)]
                if not victims:
                    continue
                v = max(victims, key=lambda t: self.key(self.watch[t]))
                self.slots.pop(v)
                self.demoted[v] = now
                removed.append(v)
                self.slots[it.ticker] = now
                self.demoted.pop(it.ticker, None)
                added.append(it.ticker)
            # 같은 회차에 들어왔다 나간 종목 정리
            added_set = set(added)
            removed = [t for t in dict.fromkeys(removed) if t not in self.slots and t not in added_set]
            added = [t for t in dict.fromkeys(added) if t in self.slots]
            if (added or removed) and self.on_change:
                try:
                    self.on_change(added, removed)
                except Exception:
                    pass
            return added, removed

    def _eligible(self, item):
        try:
            return bool(self.eligible(item))
        except Exception:
            return False

    # ── 조회 ──────────────────────────────────────────
    def in_slot(self, ticker):
        return ticker in self.slots

    def used(self):
        return len(self.slots)

    def s3_reasons(self, ticker, now, t12_hold=False, stale_s3=False):
        reasons = []
        with self._lock:
            item = self.watch.get(ticker)
            if item is not None and ticker not in self.slots:
                if ticker in self.demoted:
                    reasons.append("demoted")
                elif not self._eligible(item):
                    reasons.append("not_eligible")
                else:
                    reasons.append("slots_full")
            elif item is None and ticker not in self.slots:
                reasons.append("not_watched")
        if t12_hold:
            reasons.append("t12_hold")
        if stale_s3:
            reasons.append("stale_60s")
        return reasons
