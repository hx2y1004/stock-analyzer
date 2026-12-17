"""1차 틱 필터 엔진 — 종목별 1초 막대(최근 2시간) + T1 · T2 · T3 · T8 · T11 · T12.

가격 · 수량 비교는 모두 Decimal(str(x)). 시각은 epoch 초(float).
  tick.ts      거래소 체결 시각 (한투 체결시각 → epoch)
  tick.recv_ts 이 워커가 받은 시각 (없으면 ts)
  now          이 워커의 시계 — 정지 · 지연 · 보류 판정은 모두 수신 시각 기준

T1 무효 틱 폐기 : 가격·수량 ≤ 0 · 체결 시각 역행 · 중복 · 동시호가 예상 체결가.
                  국내는 limit_price_date == 오늘(거래일) 일 때만 종목별 상·하한가 밖을 폐기 (고정 ±30% 아님).
                  KRX 시간외 단일가는 기준 종가 ±10% 밖 폐기. 상·하한가가 없으면 퍼센트 폐기를 건너뛰고 T2 에 맡김.
                  미국은 가격제한폭이 없어 퍼센트 폐기 없음.
T2 의심 틱 보류 : 직전 확인가 대비 정규장 국내 3% · 미국 2% · 장외 5% 초과면 보류.
                  보류 이후 틱이 3건↑ 보류 가격대 ±0.5% 안에 모이고 첫 보류 틱부터 10초↑ 지나면(또는 교차검증 콜백 True) 인정,
                  확인가 근처 정상 틱이 3건 들어오거나 60초 안에 안착하지 못하면 폐기.
T3 확인가      : 최근 30초(장외 120초) 인정 틱의 거래량 가중 중앙값. 유효 틱 3건 미만이면 직전 확인가 유지.
T8 단일가·VI   : 동시호가 · VI(2분) · 거래정지 → 정지(halted). 장운영정보 미수신이면 정규장 A등급 30초 무체결 + 직전 급변을 정지로 간주.
                  개장 첫 체결 후 60초 동안 T3 창을 틱 5건 · 60초로 넓힘.
T11 끊김·지연  : 정규장 A/B등급 60초 무체결 또는 체결→수신 시차 5초 초과 → stale, stale_since_ts 기록.
T12 재연결 보류 : 재연결 · 승격 · 세션 전환 직후, 그 뒤 받은 인정 틱이 T3 최소 건수를 채울 때까지 t12_hold.
"""
from array import array
from collections import deque
from datetime import datetime, timedelta, timezone
from decimal import Decimal

try:
    from zoneinfo import ZoneInfo
    _ET = ZoneInfo("America/New_York")
except Exception:          # tzdata 없는 환경 — 개장 창 판정만 EST 고정으로
    _ET = timezone(timedelta(hours=-5))
_KST = timezone(timedelta(hours=9))

from arena_worker import FILTER_VERSION

D0 = Decimal("0")

T2_THR = {("KR", "regular"): Decimal("0.03"), ("US", "regular"): Decimal("0.02")}
T2_THR_EXT = Decimal("0.05")
SETTLE_BAND = Decimal("0.005")
SETTLE_MIN_FOLLOW = 3
SETTLE_MIN_SEC = 10
PENDING_MAX_SEC = 60
PENDING_MAX_TICKS = 300
REVERT_TICKS = 3
AFTER_SINGLE_BAND = Decimal("0.10")

T3_WIN_REG, T3_WIN_EXT, T3_MIN = 30, 120, 3
OPEN_WIN_SEC, OPEN_T3_WIN, OPEN_T3_MIN = 60, 60, 5
VI_SEC = 120
INFER_PAUSE_SEC = 30
STALE_NO_TRADE_SEC = 60
STALE_LAG_SEC = 5
S3_STALE_SEC = 60
BAR_KEEP_SEC = 7200
BAR_CAP = 7200
DUP_KEEP = 512

SESSIONS = ("regular", "extended", "after_single", "auction")


def dec(x):
    if isinstance(x, Decimal):
        return x
    return Decimal(str(x))


def dstr(x):
    """JSON 직렬화용 — Decimal → 정규화한 문자열, None 그대로."""
    if x is None:
        return None
    s = format(dec(x).normalize(), "f")
    return s


class Tick:
    __slots__ = ("ts", "recv_ts", "price", "qty", "cum_vol", "is_expected", "session")

    def __init__(self, ts, price, qty, recv_ts=None, cum_vol=None, is_expected=False, session="regular"):
        self.ts = float(ts)
        self.recv_ts = float(recv_ts) if recv_ts is not None else float(ts)
        self.price = dec(price)
        self.qty = dec(qty)
        self.cum_vol = cum_vol
        self.is_expected = bool(is_expected)
        self.session = session if session in SESSIONS else "regular"

    @classmethod
    def from_dict(cls, d):
        return cls(d["ts"], d["price"], d["qty"], recv_ts=d.get("recv_ts"), cum_vol=d.get("cum_vol"),
                   is_expected=d.get("is_expected", False), session=d.get("session", "regular"))


def is_opening_tick(market, ts):
    """정규장 개장 직후 5분(국내 09:00~09:05 KST · 미국 09:30~09:35 ET) 안의 체결인지."""
    if market == "US":
        hm = datetime.fromtimestamp(ts, _ET).strftime("%H%M")
        return "0930" <= hm < "0935"
    hm = datetime.fromtimestamp(ts, _KST).strftime("%H%M")
    return "0900" <= hm < "0905"


def vw_median(entries):
    """entries: [(price Decimal, qty Decimal)] → 거래량 가중 중앙값 (누적 거래량이 절반에 처음 닿는 가격)."""
    if not entries:
        return None
    rows = sorted(entries, key=lambda e: e[0])
    total = sum((q for _, q in rows), D0)
    if total <= 0:
        return rows[len(rows) // 2][0]
    half = total / 2
    acc = D0
    for p, q in rows:
        acc += q
        if acc >= half:
            return p
    return rows[-1][0]


class BarRing:
    """1초 막대 링 버퍼 (array('d') 열 저장 — 40종목 × 7200초여도 약 16MB). 체결이 있던 초만 저장."""

    COLS = ("sec", "o", "h", "l", "c", "v", "cf")

    def __init__(self, cap=BAR_CAP):
        self.cap = cap
        self.cols = {k: array("d", [0.0]) * cap for k in self.COLS}
        self.n = 0          # 저장 개수 (≤ cap)
        self.head = 0       # 다음에 쓸 위치

    def _last(self):
        return (self.head - 1) % self.cap if self.n else None

    def add(self, ts, price, qty, confirmed=None):
        sec = float(int(ts))
        p, q = float(price), float(qty)
        cf = float(confirmed) if confirmed is not None else float("nan")
        i = self._last()
        if i is not None and sec <= self.cols["sec"][i]:          # 같은 초 (또는 늦게 인정된 과거 틱) → 마지막 막대에 합침
            c = self.cols
            c["h"][i] = max(c["h"][i], p)
            c["l"][i] = min(c["l"][i], p)
            c["c"][i] = p
            c["v"][i] += q
            c["cf"][i] = cf
            return
        i = self.head
        for k, v in (("sec", sec), ("o", p), ("h", p), ("l", p), ("c", p), ("v", q), ("cf", cf)):
            self.cols[k][i] = v
        self.head = (self.head + 1) % self.cap
        self.n = min(self.n + 1, self.cap)

    def set_confirmed(self, confirmed):
        i = self._last()
        if i is not None and confirmed is not None:
            self.cols["cf"][i] = float(confirmed)

    def rows(self, since=None):
        out = []
        start = (self.head - self.n) % self.cap
        for k in range(self.n):
            i = (start + k) % self.cap
            sec = self.cols["sec"][i]
            if since is not None and sec < since:
                continue
            cf = self.cols["cf"][i]
            out.append({"sec": int(sec), "o": self.cols["o"][i], "h": self.cols["h"][i], "l": self.cols["l"][i],
                        "c": self.cols["c"][i], "v": self.cols["v"][i], "cf": None if cf != cf else cf})
        return out


class TickerFilter:
    def __init__(self, ticker, market="KR", grade="B", now=0.0, cross_check=None):
        self.ticker = ticker
        self.market = "US" if str(market).upper() == "US" else "KR"
        self.grade = grade if grade in ("A", "B", "C") else "B"
        self.cross_check = cross_check            # (ticker, Tick) → bool : 같은 거래소 · 같은 시각 외부 교차검증
        self.watch_since = float(now)

        self.confirmed = None
        self.confirmed_ts = None
        self.prov_ref = None                      # 확인가가 아직 없을 때 T2 기준으로 쓰는 직전 인정가
        self.last_trade_ts = None                 # 거래소 시각 (역행 판정)
        self.last_trade_recv = None               # 수신 시각 (무체결 판정)
        self.last_recv_ts = None
        self.session = "regular"

        self._dup_keys = deque()
        self._dup_set = set()
        self.window = deque()                     # (ts, recv_ts, price, qty) 인정 틱
        self.pending = []
        self._revert = 0

        self.upper_limit = None
        self.lower_limit = None
        self.limit_date = None
        self.after_single_base = None

        self.ops_feed_ok = False
        self.halted = False
        self.auction = False
        self.vi_until = None
        self.inferred_pause = False
        self._recent_swing = False
        self.pause_end = 0.0                      # 정지(VI · 거래정지 · 동시호가)가 풀린 시각 — 무체결 시간은 여기서부터 다시 셈

        self.open_day = None
        self.open_window_until = None

        self.stale_since = None
        self.stale_kind = None

        self.t12_hold = False
        self.t12_since = None
        self.t12_reason = None

        self.bars = BarRing()
        self.counts = {}

    # ── 외부 입력 ─────────────────────────────────────
    def set_limits(self, upper, lower, limit_date):
        self.upper_limit = dec(upper) if upper not in (None, "") else None
        self.lower_limit = dec(lower) if lower not in (None, "") else None
        self.limit_date = limit_date or None

    def set_after_single_base(self, close):
        self.after_single_base = dec(close) if close not in (None, "") else None

    def set_market_state(self, now, halted=None, vi=None, auction=None, from_ops=False):
        """장운영정보(H0STMKO0) 또는 체결 필드(TRHT_YN)로 받은 상태. vi=True 면 지금부터 2분."""
        if from_ops:
            self.ops_feed_ok = True
        if halted is not None:
            if self.halted and not halted:
                self.pause_end = max(self.pause_end, float(now))
            self.halted = bool(halted)
        if auction is not None:
            if self.auction and not auction:
                self.pause_end = max(self.pause_end, float(now))
            self.auction = bool(auction)
        if vi:
            self.vi_until = float(now) + VI_SEC
        elif vi is False:
            self.vi_until = None

    def start_t12(self, now, reason="reconnect"):
        self.t12_hold = True
        self.t12_since = float(now)
        self.t12_reason = reason
        self.watch_since = max(self.watch_since, float(now))

    # ── 내부 계산 ─────────────────────────────────────
    def _cnt(self, key):
        self.counts[key] = self.counts.get(key, 0) + 1

    def _thr(self, session):
        if session != "regular":
            return T2_THR_EXT
        return T2_THR[(self.market, "regular")]

    def _t3_params(self, now_ts):
        if self.open_window_until is not None and now_ts <= self.open_window_until:
            return OPEN_T3_WIN, OPEN_T3_MIN
        return (T3_WIN_REG if self.session == "regular" else T3_WIN_EXT), T3_MIN

    def _prune_window(self, now_ts):
        cut = now_ts - (T3_WIN_EXT + 10)
        while self.window and self.window[0][0] < cut:
            self.window.popleft()

    def _recompute(self, now_ts):
        win, need = self._t3_params(now_ts)
        self._prune_window(now_ts)
        rows = [(p, q) for (ts, _r, p, q) in self.window if ts >= now_ts - win]
        if len(rows) >= need:
            self.confirmed = vw_median(rows)
            self.confirmed_ts = now_ts
            self.bars.set_confirmed(self.confirmed)
        # 직전 60초 급변 여부 (T8 정지 추정용)
        ps = [p for (ts, _r, p, _q) in self.window if ts >= now_ts - 60]
        if len(ps) >= 2:
            lo, hi = min(ps), max(ps)
            self._recent_swing = lo > 0 and (hi - lo) / lo >= self._thr("regular")
        else:
            self._recent_swing = False
        self._check_t12()

    def _check_t12(self):
        if not self.t12_hold:
            return
        _win, need = self._t3_params(self.last_trade_ts or 0.0)
        got = sum(1 for (_ts, r, _p, _q) in self.window if r >= self.t12_since)
        if got >= need:
            self.t12_hold = False
            self.t12_reason = None

    def _accept(self, t):
        self.window.append((t.ts, t.recv_ts, t.price, t.qty))
        self.prov_ref = t.price
        self.bars.add(t.ts, t.price, t.qty, self.confirmed)

    def _ref(self):
        return self.confirmed if self.confirmed is not None else self.prov_ref

    def _pending_settled(self, t):
        if self.cross_check is not None:
            try:
                if self.cross_check(self.ticker, t):
                    return True
            except Exception:
                pass
        if len(self.pending) < 1 + SETTLE_MIN_FOLLOW:
            return False
        if self.pending[-1].ts - self.pending[0].ts < SETTLE_MIN_SEC:
            return False
        mid = vw_median([(x.price, x.qty) for x in self.pending])
        if not mid:
            return False
        follow = [x for x in self.pending[1:] if abs(x.price - mid) / mid <= SETTLE_BAND]
        return len(follow) >= SETTLE_MIN_FOLLOW

    def _settle_pending(self, now_ts):
        """보류 묶음 인정 — 새 가격대로 확인 창을 다시 채운다 (이전 가격대 틱은 창에서 뺌)."""
        mid = vw_median([(x.price, x.qty) for x in self.pending])
        keep = [x for x in self.pending if abs(x.price - mid) / mid <= SETTLE_BAND]
        self.window = deque()            # 이전 가격대는 T3 창에서 뺀다 → 확인가가 새 가격대로 바로 옮겨감
        for x in keep:
            self._accept(x)
        self.pending = []
        self._revert = 0
        self._cnt("t2_settled")
        self._recompute(now_ts)

    def _drop_pending(self, reason):
        if self.pending:
            self.counts[reason] = self.counts.get(reason, 0) + len(self.pending)
        self.pending = []
        self._revert = 0

    # ── 틱 처리 ───────────────────────────────────────
    def on_tick(self, t, today=None):
        """→ 'accepted' | 'pending' | 'settled' | 'dropped:<사유>'"""
        if not isinstance(t, Tick):
            t = Tick.from_dict(t)
        self.last_recv_ts = t.recv_ts
        self.session = t.session if t.session in ("regular", "extended", "after_single") else self.session

        # T1
        if t.is_expected or t.session == "auction":
            self._cnt("t1_expected")
            return "dropped:expected"
        if t.price <= 0 or t.qty <= 0:
            self._cnt("t1_invalid")
            return "dropped:invalid"
        if self.last_trade_ts is not None and t.ts < self.last_trade_ts:
            self._cnt("t1_reversal")
            return "dropped:time_reversal"
        key = (t.ts, t.price, t.qty, t.cum_vol)
        if key in self._dup_set:
            self._cnt("t1_duplicate")
            return "dropped:duplicate"
        self._dup_keys.append(key)
        self._dup_set.add(key)
        if len(self._dup_keys) > DUP_KEEP:
            self._dup_set.discard(self._dup_keys.popleft())
        if self.market == "KR":
            if (self.limit_date is not None and today is not None and self.limit_date == today
                    and self.upper_limit is not None and self.lower_limit is not None):
                if t.price > self.upper_limit or t.price < self.lower_limit:
                    self._cnt("t1_out_of_limit")
                    return "dropped:out_of_limit"
            if t.session == "after_single" and self.after_single_base:
                b = self.after_single_base
                if abs(t.price - b) / b > AFTER_SINGLE_BAND:
                    self._cnt("t1_after_single_band")
                    return "dropped:after_single_band"

        # 체결 사실 기록 (T8 · T11 판정용)
        self.last_trade_ts = t.ts
        self.last_trade_recv = t.recv_ts
        self.inferred_pause = False
        if (t.recv_ts - t.ts) > STALE_LAG_SEC:
            if self.stale_since is None:
                self.stale_since = t.recv_ts
            self.stale_kind = "lag"
        elif self.stale_since is not None:
            self.stale_since = None
            self.stale_kind = None
        if t.session == "regular" and today is not None and self.open_day != today:
            self.open_day = today                    # 그날 첫 정규장 체결 — 개장 구간일 때만 확인 창 확대
            if is_opening_tick(self.market, t.ts):
                self.open_window_until = t.ts + OPEN_WIN_SEC

        # T2
        ref = self._ref()
        if ref is None or ref <= 0:
            self._accept(t)
            self._recompute(t.ts)
            return "accepted"
        dev = abs(t.price - ref) / ref
        if dev > self._thr(t.session):
            if self.pending and t.ts - self.pending[0].ts > PENDING_MAX_SEC:
                self._drop_pending("t2_expired")
            self.pending.append(t)
            if len(self.pending) > PENDING_MAX_TICKS:
                self._drop_pending("t2_expired")
                return "dropped:t2_overflow"
            if self._pending_settled(t):
                self._settle_pending(t.ts)
                return "settled"
            self._cnt("t2_pending")
            return "pending"
        # 확인가 근처 정상 틱
        self._accept(t)
        if self.pending:
            self._revert += 1
            if self._revert >= REVERT_TICKS:
                self._drop_pending("t2_spike_dropped")
        self._recompute(t.ts)
        return "accepted"

    # ── 주기 평가 ─────────────────────────────────────
    def evaluate(self, now, session=None):
        """1초 주기 — 보류 만료 · T8 정지 추정 · T11 무체결 stale."""
        if session in ("regular", "extended", "after_single"):
            self.session = session
        if self.pending and (now - self.pending[0].recv_ts) > PENDING_MAX_SEC:
            self._drop_pending("t2_expired")
        if self.vi_until is not None and now >= self.vi_until:
            self.pause_end = max(self.pause_end, self.vi_until)
            self.vi_until = None
        last = max(self.last_trade_recv or 0.0, self.watch_since, self.pause_end)
        quiet = now - last
        regular = self.session == "regular"
        self.inferred_pause = bool(
            not self.ops_feed_ok and self.market == "KR" and regular and self.grade == "A"
            and self.last_trade_recv is not None and quiet >= INFER_PAUSE_SEC and self._recent_swing)
        if self.is_paused(now):
            if self.stale_kind == "no_trade":
                self.stale_since, self.stale_kind = None, None
            return
        if regular and self.grade in ("A", "B") and quiet >= STALE_NO_TRADE_SEC:
            if self.stale_since is None:
                self.stale_since = last + STALE_NO_TRADE_SEC
                self.stale_kind = "no_trade"
        elif self.stale_kind == "no_trade":
            self.stale_since, self.stale_kind = None, None

    def is_paused(self, now):
        return bool(self.halted or self.auction or (self.vi_until is not None and now < self.vi_until)
                    or self.inferred_pause)

    def halt_reason(self, now):
        if self.halted:
            return "halted"
        if self.auction:
            return "auction"
        if self.vi_until is not None and now < self.vi_until:
            return "vi"
        if self.inferred_pause:
            return "inferred_pause"
        return None

    def stale_duration(self, now):
        return max(0.0, now - self.stale_since) if self.stale_since is not None else 0.0

    def status(self, now):
        if self.is_paused(now):
            return "halted"
        if self.t12_hold:
            return "t12_hold"
        if self.stale_since is not None:
            return "stale"
        return "ok"

    def stale_s3(self, now):
        return self.stale_since is not None and self.stale_duration(now) >= S3_STALE_SEC

    def snapshot(self, now):
        return {
            "ticker": self.ticker,
            "market": self.market,
            "confirmed_price": dstr(self.confirmed),
            "confirmed_ts": self.confirmed_ts,
            "trade_ts": self.last_trade_ts,
            "recv_ts": self.last_recv_ts,
            "status": self.status(now),
            "halt_reason": self.halt_reason(now),
            "stale": self.stale_since is not None,
            "stale_kind": self.stale_kind,
            "stale_since_ts": self.stale_since,
            "stale_duration_sec": round(self.stale_duration(now), 3),
            "t12_hold": self.t12_hold,
            "t12_reason": self.t12_reason,
            "pending_count": len(self.pending),
            "open_window": bool(self.open_window_until and (self.last_trade_ts or 0) <= self.open_window_until),
            "filter_version": FILTER_VERSION,
        }
