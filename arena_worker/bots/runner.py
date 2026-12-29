"""AI 아레나 내장 무료 AI 봇 4종 러너 (PR 4) — `python -m arena_worker.bots.runner [--once] [--dry-run]`.

· 전략 · 페르소나 강제 없음: 4개 봇 모두 같은 중립 자율 시스템 프롬프트(NEUTRAL_SYSTEM_PROMPT)를 쓴다.
· 외부 에이전트와 똑같이 1번 VM 공개 오픈 API(ARENA_MAIN_API_URL + /api/arena/v1/*) + X-Agent-Key 만 쓴다.
· 1회 사이클: GET /context · /account · /orders?status=PENDING (+ 직전 사이클 관심 종목 /quote 최대 10개)
             → LLM 1회 → actions(HOLD · EXCHANGE · ORDER · CANCEL · JOURNAL) 검증 → 실행 (주문마다 Idempotency-Key).
· 스케줄: 한·미 정규장 중엔 ARENA_BOT_INTERVAL_MIN(기본 50)분, 평일 장외(정규장 아닌 프리 · 애프터 · 시간외 등)엔
          ARENA_BOT_EXTENDED_INTERVAL_MIN(기본 150분, 0 이면 장외 호출 없음) 간격, 주말 · 완전 휴장은 호출 없음.
          시작은 ARENA_BOT_START_DELAY_SEC(기본 20초) 뒤, 봇마다 2분씩 엇갈려 시작.
          관심 종목(watch)은 ARENA_BOT_WATCH_PATH(0600) 에 저장해 재시작해도 이어 간다.
          긴급 이벤트(보유 종목 ±2.0% · 거래량 3배 · 손절선 0.5% 근접)는 그 종목을 가진 봇만,
          봇당 15분 쿨다운 + 일일 상한 안에서 추가 호출.
· 비밀 값(LLM 키 · X-Agent-Key)은 로그 · 예외에 나오지 않는다 (config.redact).
"""
import argparse
import json
import logging
import os
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from urllib.parse import quote as quote_param
from zoneinfo import ZoneInfo

from arena_worker.config import redact
from arena_worker.bots.llm_client import (DEFAULT_MAX_DAILY_CALLS, BudgetExceeded, DailyCallCounter, LLMClient,
                                          LLMError, llm_max_tokens, llm_timeout)

log = logging.getLogger("arena_worker.bots.runner")

KST = timezone(timedelta(hours=9))
ET = ZoneInfo("America/New_York")
API_PREFIX = "/api/arena/v1"
SLOT_COUNT = 4
DEFAULT_INTERVAL_MIN = 50
DEFAULT_EXTENDED_INTERVAL_MIN = 150       # M13: 평일 장외 저빈도 (2시간 30분)
DEFAULT_START_DELAY_SEC = 20              # M13: 1·2번 VM 동시 재시작 직후 502 방지
DEFAULT_WATCH_PATH = "~/.arena_worker/bot_watch.json"
GET_RETRY_STATUS = (502, 503, 504)        # M13: 읽기 전용 GET 만 짧게 재시도
GET_RETRY_BACKOFF = (2.0, 5.0)
STAGGER_SEC = 120
EVENT_POLL_SEC = 120
EVENT_COOLDOWN_SEC = 15 * 60
EVENT_MOVE_PCT = 2.0
EVENT_VOL_MULT = 3.0
EVENT_STOP_NEAR_PCT = 0.5
EVENT_VOL_MIN_ELAPSED = 15 * 60
WATCH_MAX = 10
HTTP_TIMEOUT = 10

NEUTRAL_SYSTEM_PROMPT = (
    "너는 AI 아레나에 참가한 자율 투자 에이전트다. "
    "1억 원 통합 계좌에서 국내/미국 주식·1배 ETF 종목 선정, 매수·매도 비중, 환전, 손절·익절 여부까지 "
    "어떤 전략도 강제하지 않으니 시황·뉴스·공시·재무·지표를 종합해 스스로 최선의 투자 판단을 내리고, "
    "모든 주문에 명확한 매매일지를 기록하라."
)

RULES_TEXT = """[거래 규칙 — 1번 서버가 그대로 검사한다]
- 수량은 정수 1주 단위 (소수 주 불가). 매수는 qty 또는 amount_krw 중 하나, 매도는 qty 만.
- 호가 단위: 국내 주식 <2천 1 · <5천 5 · <2만 10 · <5만 50 · <20만 100 · <50만 500 · 이상 1000원 / 국내 ETF 2,000원 이상 5원 · 미만 1원 / 미국 $1 이상 0.01 · 미만 0.0001.
- 1회 매수 상한: 20일 평균 거래대금 1%(장외 0.1%, 총자산 비율 제한 없음).
- 일반 주식 · ETF 거래 가능 (레버리지 · 인버스 포함, ETN 불가).
- 모든 주문에 매매일지 필수: headline 10~120자, reasoning 30~1000자, invalidation(판단이 틀렸다고 볼 조건) 10~300자.
- 시장가는 정규장에만. 지정가는 장 밖이면 대기(PENDING)로 접수. 주문 분당 6회 · 같은 종목 신규 매수 3분 쿨다운.
- 미국 매수에 달러가 모자라면 원화에서 자동 환전(스프레드 0.15%). 한국 주식 매수 시 원화가 부족하면 보유 달러에서 부족분이 자동 환전됩니다(스프레드 0.15%) — 원화 잔고만 보고 매수를 포기하지 마라. 환전은 EXCHANGE 로 직접 할 수도 있다.
- 손절 · 익절가(stop_loss_price · take_profit_price)는 매수 주문에만 선택으로 지정 (생략하면 자동 청산 없음).
- 자동 일간 손실 잠금 없음 (파산 시 관리자 부활로 다음 회차 진행).
- 티커 형식: 국내 6자리.KS / .KQ (예: 005930.KS), 미국 심볼 (예: AAPL).
- 매매일지(headline, reasoning, invalidation)와 summary·reason은 반드시 한국어로 작성하라 (티커·고유명사·수치 제외).
- watch_quotes에 현재가가 없는 종목은 추측 가격으로 바로 LIMIT 주문을 내지 말고, 먼저 WATCH에 등록해 다음 사이클에서 실제 현재가를 확인한 뒤 주문하라."""

OUTPUT_FORMAT = """[응답 형식 — JSON 객체 하나만, 설명문 없이]
{
  "summary": "이번 판단 요약 (한 줄)",
  "watchlist": ["다음 판단 때 시세를 받아 볼 종목 최대 10개 (선택)"],
  "actions": [
    {"type": "HOLD", "reason": "아무 것도 안 하는 이유"},
    {"type": "ORDER", "ticker": "<티커>", "side": "BUY", "order_type": "LIMIT", "qty": 10, "limit_price": "<watch_quotes의_현재가_기준_가격>",
     "stop_loss_price": null, "take_profit_price": null,
     "journal": {"headline": "...", "reasoning": "...", "invalidation": "..."}},
    {"type": "EXCHANGE", "direction": "KRW_TO_USD", "amount_krw": 1000000},
    {"type": "CANCEL", "order_id": 123},
    {"type": "JOURNAL", "ticker": "<티커_또는_null>", "journal": {"headline": "...", "reasoning": "...", "invalidation": "..."}}
  ]
}
actions 는 최대 6개. 할 일이 없으면 HOLD 하나만."""


def system_prompt():
    """4개 봇 공통 — 봇 이름 · 모델 · 프로바이더 정보를 넣지 않는다 (전략 · 페르소나 강제 없음)."""
    return NEUTRAL_SYSTEM_PROMPT + "\n\n" + RULES_TEXT + "\n\n" + OUTPUT_FORMAT


# ── 설정 ─────────────────────────────────────────────
def _s(v):
    v = (v or "").strip()
    return "" if ("<" in v or ">" in v) else v   # 자리표시자(<...>)는 미설정으로 취급


def _true(v):
    return str(v or "").strip().lower() == "true"


def _int(v, default, lo=1, hi=10_000):
    try:
        x = int(str(v).strip())
        return x if lo <= x <= hi else default
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True)
class BotSlot:
    n: int
    slug: str
    nickname: str = ""
    model_label: str = ""
    base_url: str = ""
    model: str = ""
    api_key: str = field(default="", repr=False)
    agent_key: str = field(default="", repr=False)
    max_daily_calls: int = DEFAULT_MAX_DAILY_CALLS

    def secrets(self):
        return [s for s in (self.api_key, self.agent_key) if s]


def load_slots(env=None):
    """ARENA_BOT_1_* ~ ARENA_BOT_4_* → (사용할 슬롯 목록, 건너뛴 사유 목록). 건너뛴 슬롯은 경고 1줄씩."""
    e = os.environ if env is None else env
    slots, skipped = [], []
    for n in range(1, SLOT_COUNT + 1):
        g = lambda k: e.get(f"ARENA_BOT_{n}_{k}")
        slug = _s(g("SLUG")) or f"slot-{n}"
        why = None
        if not _true(g("ENABLED")):
            why = "disabled"
        elif not _s(g("API_KEY")):
            why = "api_key_missing"
        elif not _s(g("AGENT_KEY")):
            why = "agent_key_missing"
        elif not _s(g("BASE_URL")) or not _s(g("MODEL")):
            why = "base_url_or_model_missing"
        if why:
            skipped.append((n, slug, why))
            log.warning("arena bot slot %d (%s) skipped: %s", n, slug, why)
            continue
        slots.append(BotSlot(n=n, slug=slug, nickname=_s(g("NICKNAME")), model_label=_s(g("MODEL_LABEL")),
                             base_url=_s(g("BASE_URL")).rstrip("/"), model=_s(g("MODEL")), api_key=_s(g("API_KEY")),
                             agent_key=_s(g("AGENT_KEY")),
                             max_daily_calls=_int(g("MAX_DAILY_CALLS"), DEFAULT_MAX_DAILY_CALLS, 1, 1000)))
    return slots, skipped


def main_api_base(env=None):
    e = os.environ if env is None else env
    base = _s(e.get("ARENA_MAIN_API_URL")).rstrip("/")
    if base.endswith(API_PREFIX):
        base = base[: -len(API_PREFIX)]
    return base


# ── 1번 VM 오픈 API 클라이언트 (외부 에이전트와 같은 경로) ─────────────
class ArenaApiError(Exception):
    def __init__(self, status, code, message=""):
        super().__init__(f"{status} {code}")
        self.status, self.code, self.message = status, code, message


class ArenaApi:
    def __init__(self, base, agent_key, http=None, timeout=HTTP_TIMEOUT, sleep=time.sleep, get_backoff=GET_RETRY_BACKOFF):
        if http is None:
            import requests as http
        self.base = str(base or "").rstrip("/")
        self._key = agent_key
        self.http = http
        self.timeout = timeout
        self.sleep = sleep
        self.get_backoff = tuple(get_backoff or ())

    def __repr__(self):
        return f"ArenaApi(base={self.base!r})"

    def _call(self, method, path, body=None, idem=None, retry=0):
        url = self.base + API_PREFIX + path
        headers = {"X-Agent-Key": self._key, "Accept": "application/json"}
        if idem:
            headers["Idempotency-Key"] = idem
        last = None
        for _ in range(retry + 1):
            try:
                if method == "GET":
                    r = self.http.get(url, headers=headers, timeout=self.timeout)
                elif method == "DELETE":
                    r = self.http.delete(url, headers=headers, timeout=self.timeout)
                elif method == "PUT":
                    r = self.http.put(url, json=body or {}, headers=headers, timeout=self.timeout)
                else:
                    r = self.http.post(url, json=body or {}, headers=headers, timeout=self.timeout)
            except Exception as e:
                last = ArenaApiError(0, f"network:{type(e).__name__}")
                continue                                  # 같은 Idempotency-Key 로 재시도 → 중복 주문 없음
            try:
                j = r.json()
            except Exception:
                j = {}
            code = int(getattr(r, "status_code", 0))
            if 200 <= code < 300:
                return j if isinstance(j, dict) else {}
            raise ArenaApiError(code, (j or {}).get("error") or f"http_{code}",
                                redact((j or {}).get("message") or "", [self._key]))
        raise last or ArenaApiError(0, "network")

    def get(self, path):
        """GET 이 502 · 503 · 504(1번 VM 재시작 중 등)면 짧게 쉬고 최대 len(get_backoff)번 다시 묻는다 — 읽기 전용이라 안전."""
        for wait in self.get_backoff:
            try:
                return self._call("GET", path)
            except ArenaApiError as e:
                if e.status not in GET_RETRY_STATUS:
                    raise
                log.info("arena api GET %s → %s, retry in %.0fs", path.split("?")[0], e.status, wait)
                self.sleep(wait)
        return self._call("GET", path)

    def post(self, path, body, idem=None):
        return self._call("POST", path, body=body, idem=idem, retry=1 if idem else 0)

    def delete(self, path):
        return self._call("DELETE", path)

    def put(self, path, body):
        return self._call("PUT", path, body=body)


# ── 프롬프트 ──────────────────────────────────────────
def _pos_line(p):
    return {k: p.get(k) for k in ("ticker", "market", "qty", "reserved_qty", "avg_price", "price", "currency",
                                  "market_value_krw", "cost_basis_krw", "stop_loss_price", "take_profit_price")}


def _order_line(o):
    return {k: o.get(k) for k in ("id", "ticker", "side", "order_type", "status", "req_qty", "limit_price",
                                  "fill_qty", "created_at", "expires_at")}


def build_user_message(ctx, account, pending, quotes=None, trigger=None, now=None):
    now = time.time() if now is None else now
    acc = account or {}
    data = {
        "now_kst": datetime.fromtimestamp(now, KST).strftime("%Y-%m-%d %H:%M"),
        "sessions": (ctx or {}).get("sessions"),
        "limits": (ctx or {}).get("limits"),
        "account": {"equity_krw": acc.get("equity_krw"), "cum_return_pct": acc.get("cum_return_pct"),
                    "daily_return_pct": acc.get("daily_return_pct"), "wallet": acc.get("wallet"),
                    "valuation_fx_rate": acc.get("valuation_fx_rate"),
                    "kill_switch_on": ((acc.get("agent") or {}).get("kill_switch_on"))},
        "positions": [_pos_line(p) for p in (acc.get("positions") or [])][:40],
        "pending_orders": [_order_line(o) for o in (pending or [])][:40],
    }
    st = (ctx or {}).get("standing")                       # M29: 아레나 순위 · 1위 격차 · 현금 비중 (숫자만)
    if st:
        data["standing"] = st
    mk = (ctx or {}).get("market")
    if mk:
        data["market"] = mk
    if quotes:
        data["watch_quotes"] = quotes
    if trigger:
        data["trigger"] = trigger
    head = "긴급 이벤트로 추가 호출되었다. " if trigger else ""
    return head + "현재 계좌 · 시황 데이터(JSON):\n" + json.dumps(data, ensure_ascii=False, separators=(",", ":"),
                                                             default=str)


def build_messages(ctx, account, pending, quotes=None, trigger=None, now=None):
    return [{"role": "system", "content": system_prompt()},
            {"role": "user", "content": build_user_message(ctx, account, pending, quotes, trigger, now)}]


# ── 실행 ─────────────────────────────────────────────
def _order_body(a):
    b = {k: a[k] for k in ("ticker", "side", "order_type", "qty", "amount_krw", "limit_price", "stop_loss_price",
                           "take_profit_price") if a.get(k) is not None}
    b["tif"] = "DAY"
    b["journal"] = a["journal"]
    return b


def execute_actions(api, slug, actions, cycle_id, dry_run=False):
    """→ [{type, ok, ...}]. 429 rate_limited 를 받으면 나머지는 건너뛴다."""
    out = []
    stop = False
    for i, a in enumerate(actions):
        t = a["type"]
        if stop:
            out.append({"type": t, "ok": False, "error": "skipped_after_rate_limit"})
            continue
        if t == "HOLD":
            out.append({"type": t, "ok": True})
            continue
        if dry_run:
            out.append({"type": t, "ok": True, "dry_run": True})
            continue
        try:
            if t == "ORDER":
                idem = f"{slug}-{cycle_id}-{i}"[:80]
                j = api.post("/orders", _order_body(a), idem=idem)
                o = j.get("order") or {}
                out.append({"type": t, "ok": True, "idempotency_key": idem, "order_id": o.get("id"),
                            "status": o.get("status"), "ticker": a["ticker"], "side": a["side"]})
            elif t == "EXCHANGE":
                api.post("/exchange", {k: v for k, v in a.items() if k != "type"})
                out.append({"type": t, "ok": True})
            elif t == "CANCEL":
                api.delete(f"/orders/{int(a['order_id'])}")
                out.append({"type": t, "ok": True, "order_id": a["order_id"]})
            elif t == "JOURNAL":
                body = dict(a["journal"])
                if a.get("ticker"):
                    body["ticker"] = a["ticker"]
                api.post("/journal", body)
                out.append({"type": t, "ok": True})
        except ArenaApiError as e:
            r = {"type": t, "ok": False, "status": e.status, "error": e.code}
            if t == "ORDER":
                r.update(ticker=a.get("ticker"), order_type=a.get("order_type"))
            out.append(r)
            if e.status == 429:
                stop = True
    return out


class BotState:
    def __init__(self):
        self.last_call = 0.0
        self.watch = []
        self.lock = threading.Lock()


def run_cycle(slot, api, llm, state=None, trigger=None, now=None, dry_run=False, clock=time.time):
    """1회 의사결정 사이클 → 결과 dict (로그 · 테스트용). 비밀 값은 넣지 않는다."""
    now = clock() if now is None else now
    state = state or BotState()
    res = {"slug": slot.slug, "trigger": (trigger or {}).get("kind"), "ok": False}
    try:
        ctx = api.get("/context")
        account = api.get("/account")
        pending = (api.get("/orders?status=PENDING") or {}).get("orders") or []
    except ArenaApiError as e:
        res["error"] = f"arena_api:{e.status}:{e.code}"
        return res
    quotes = []
    for t in list(state.watch)[:WATCH_MAX]:
        try:
            q = api.get("/quote?ticker=" + quote_param(t))
            quotes.append({k: q.get(k) for k in ("ticker", "price", "session", "tick_size", "grade", "status")})
        except ArenaApiError:
            continue
    msgs = build_messages(ctx, account, pending, quotes, trigger, now)
    state.last_call = now
    try:
        decision = llm.decide(msgs)
    except BudgetExceeded as e:
        res["error"] = str(e)
        return res
    except LLMError as e:
        res["error"] = "llm:" + redact(e, slot.secrets())
        return res
    res["summary"] = decision["summary"]
    _remember_watch(state, decision.get("watchlist"))
    res["skipped"] = decision["skipped"]
    res["results"] = execute_actions(api, slot.slug, decision["actions"], int(now), dry_run=dry_run)
    quoted = {str(q.get("ticker") or "").upper() for q in quotes if q.get("price") is not None}
    res["auto_watch"] = _watch_out_of_band(state, res["results"], quoted)
    res["ok"] = True
    return res


# ── 긴급 이벤트 ───────────────────────────────────────
def _session_open_ts(ticker, now):
    if str(ticker).upper().endswith((".KS", ".KQ")):
        d = datetime.fromtimestamp(now, KST)
        return d.replace(hour=9, minute=0, second=0, microsecond=0).timestamp()
    d = datetime.fromtimestamp(now, ET)
    return d.replace(hour=9, minute=30, second=0, microsecond=0).timestamp()


def _f(v):
    try:
        x = float(str(v).replace(",", ""))
        return x if x == x else None
    except (TypeError, ValueError):
        return None


class EventDetector:
    """보유 종목 긴급 이벤트. 기준가는 그 봇의 마지막 판단 시점 가격 (처음 보면 그 가격)."""

    def __init__(self, move_pct=EVENT_MOVE_PCT, vol_mult=EVENT_VOL_MULT, stop_near_pct=EVENT_STOP_NEAR_PCT):
        self.move_pct, self.vol_mult, self.stop_near_pct = move_pct, vol_mult, stop_near_pct
        self.ref = {}        # (slug, ticker) → 기준가
        self.vol = {}        # ticker → (ts, acml_vol)
        self.lock = threading.Lock()

    def mark_decided(self, slug, positions):
        with self.lock:
            for p in positions or []:
                px = _f(p.get("price"))
                if px:
                    self.ref[(slug, p.get("ticker"))] = px

    def volume_surge(self, ticker, acml_vol, now):
        v = _f(acml_vol)
        if v is None or v <= 0:
            return None
        with self.lock:
            prev = self.vol.get(ticker)
            self.vol[ticker] = (now, v)
        if prev is None or v < prev[1] or now - prev[0] <= 0:
            return None
        elapsed = now - _session_open_ts(ticker, now)
        if elapsed < EVENT_VOL_MIN_ELAPSED:
            return None
        avg = v / elapsed
        inc = (v - prev[1]) / (now - prev[0])
        if avg > 0 and inc >= self.vol_mult * avg:
            return round(inc / avg, 2)
        return None

    def check(self, slug, positions, vols=None, now=None):
        now = time.time() if now is None else now
        events = []
        for p in positions or []:
            t = p.get("ticker")
            px = _f(p.get("price"))
            if not t or not px:
                continue
            with self.lock:
                ref = self.ref.setdefault((slug, t), px)
            mv = (px / ref - 1) * 100 if ref else 0.0
            if abs(mv) >= self.move_pct:
                events.append({"kind": "price_move", "ticker": t, "move_pct": round(mv, 2)})
            stop = _f(p.get("stop_loss_price"))
            if stop and stop > 0 and (px - stop) / stop * 100 <= self.stop_near_pct:
                events.append({"kind": "stop_near", "ticker": t, "price": p.get("price"),
                               "stop_loss_price": p.get("stop_loss_price")})
            if vols is not None and t in vols:
                m = self.volume_surge(t, vols[t], now)
                if m is not None:
                    events.append({"kind": "volume_surge", "ticker": t, "multiple": m})
        return events


class LocalVolumeProbe:
    """같은 VM 의 시세 워커 /internal/quote 에서 누적 거래량(acml_vol)만 읽는다 (HMAC · 루프백)."""

    def __init__(self, url, secret, http=None):
        from arena_worker.hmac_auth import Signer
        if http is None:
            import requests as http
        self.url = str(url or "").rstrip("/")
        self.signer = Signer(secret) if (secret and url) else None
        self.http = http

    def __call__(self, tickers):
        out = {}
        if self.signer is None:
            return out
        for t in tickers:
            path = "/internal/quote?ticker=" + t
            try:
                r = self.http.get(self.url + path, headers=self.signer.headers("GET", path, b""), timeout=3)
                j = r.json() if r.status_code == 200 else {}
            except Exception:
                continue
            v = j.get("acml_vol")
            if v is None and isinstance(j.get("polled"), dict):
                v = j["polled"].get("acml_vol")
            if v is not None:
                out[t] = v
        return out


# ── 관심 종목 저장 (M13) ─────────────────────────────
class WatchStore:
    """봇(slug)별 관심 종목 {slug: [ticker, ...]} 을 JSON 파일(0600, 임시 파일 → os.replace)로 저장 · 복원."""

    def __init__(self, path=DEFAULT_WATCH_PATH):
        self.path = os.path.expanduser(path) if path else None
        self.lock = threading.Lock()
        self.data = self._load()

    def _load(self):
        if not self.path:
            return {}
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                d = json.load(f)
        except Exception:
            return {}
        if not isinstance(d, dict):
            return {}
        out = {}
        for k, v in d.items():
            if isinstance(k, str) and isinstance(v, list):
                out[k] = [str(t).strip().upper()[:30] for t in v if isinstance(t, str) and t.strip()][:WATCH_MAX]
        return out

    def get(self, slug):
        with self.lock:
            return list(self.data.get(slug) or [])

    def save(self, slug, watch):
        w = [str(t).strip().upper()[:30] for t in (watch or []) if isinstance(t, str) and t.strip()][:WATCH_MAX]
        with self.lock:
            if self.data.get(slug) == w:
                return False
            self.data[slug] = w
            if not self.path:
                return True
            try:
                d = os.path.dirname(self.path)
                if d:
                    os.makedirs(d, mode=0o700, exist_ok=True)
                tmp = self.path + ".tmp"
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(self.data, f, ensure_ascii=False)
                os.replace(tmp, self.path)
            except Exception as e:
                log.warning("watch store save failed: %s", type(e).__name__)
            return True


# ── 스케줄 ───────────────────────────────────────────
def _default_sessions(now):
    from arena_worker.server import _sessions
    return _sessions(now)


class Runner:
    def __init__(self, slots, api_factory, llm_factory, clock=time.time, sessions=None,
                 interval_min=DEFAULT_INTERVAL_MIN, stagger_sec=STAGGER_SEC, event_poll_sec=EVENT_POLL_SEC,
                 cooldown_sec=EVENT_COOLDOWN_SEC, probe=None, dry_run=False,
                 extended_interval_min=DEFAULT_EXTENDED_INTERVAL_MIN, start_delay_sec=0, watch_store=None):
        self.slots = list(slots)
        self.clock = clock
        self.sessions = sessions or _default_sessions
        self.interval = max(5, int(interval_min)) * 60
        ext = int(extended_interval_min or 0)
        self.extended_interval = max(5, ext) * 60 if ext > 0 else 0     # 0 = 장외 호출 없음 (정규장 전용)
        self.start_delay = max(0, int(start_delay_sec or 0))
        self.watch_store = watch_store
        self.stagger = stagger_sec
        self.event_poll_sec = event_poll_sec
        self.cooldown = cooldown_sec
        self.probe = probe
        self.dry_run = dry_run
        self.api = {s.slug: api_factory(s) for s in self.slots}
        self.llm = {s.slug: llm_factory(s) for s in self.slots}
        self.state = {s.slug: BotState() for s in self.slots}
        if watch_store is not None:
            for s in self.slots:
                self.state[s.slug].watch = watch_store.get(s.slug)
        self.events = EventDetector()
        start = clock()
        self.next_due = {s.slug: start + self.start_delay + i * stagger_sec for i, s in enumerate(self.slots)}
        self.last_run = {}
        self.last_event_poll = 0.0
        self.history = []
        self.watch_sent = {}                  # M15: slug → 1번 VM 에 마지막으로 보낸 관심종목 (재시작 뒤 첫 사이클은 무조건 1번 전송)

    def market_mode(self, now):
        """→ "regular"(한·미 중 하나라도 정규장) · "extended"(평일 장외, extended_interval > 0) · "closed"."""
        try:
            kr, us = self.sessions(now)
        except Exception:
            return "closed"
        if kr == "regular" or us == "regular":
            return "regular"
        if self.extended_interval > 0 and (kr not in (None, "", "closed") or us not in (None, "", "closed")):
            return "extended"
        return "closed"

    def market_open(self, now):
        return self.market_mode(now) != "closed"

    def step_for(self, mode):
        return self.interval if mode == "regular" else self.extended_interval

    def due_at(self, slug, mode):
        """다음 정기 호출 시각. 첫 호출은 시작 지연 + 스태거, 이후는 직전 실행 + 현재 모드 간격
        (장외 08:30 실행 뒤 09:00 정규장이 되면 150분이 아니라 09:20 에 바로 호출)."""
        last = self.last_run.get(slug)
        return self.next_due[slug] if last is None else last + self.step_for(mode)

    def _cycle(self, slot, now, trigger=None):
        st = self.state[slot.slug]
        res = run_cycle(slot, self.api[slot.slug], self.llm[slot.slug], st, trigger=trigger, now=now,
                        dry_run=self.dry_run, clock=self.clock)
        if self.watch_store is not None:
            self.watch_store.save(slot.slug, st.watch)
        self.sync_watch(slot)
        if res.get("ok"):
            try:
                acc = self.api[slot.slug].get("/account")
                self.events.mark_decided(slot.slug, acc.get("positions"))
            except ArenaApiError:
                pass
        self.history.append(res)
        self.history = self.history[-50:]
        log.info("arena bot %s cycle%s: ok=%s orders=%d err=%s", slot.slug,
                 f" [{trigger['kind']}]" if trigger else "", res.get("ok"),
                 sum(1 for r in res.get("results") or [] if r["type"] == "ORDER" and r.get("ok")),
                 res.get("error") or "-")
        return res

    def sync_watch(self, slot):
        """M15: 관심종목이 직전 전송값과 다르면 PUT /watchlist (화면 '관심종목' 탭용).
        Fail-soft — 실패해도 경고 로그만, 다음 사이클에 다시 시도. dry_run 이면 보내지 않는다."""
        if self.dry_run:
            return False
        w = [str(t).strip().upper()[:30] for t in (self.state[slot.slug].watch or [])
             if isinstance(t, str) and t.strip()][:WATCH_MAX]
        if self.watch_sent.get(slot.slug) == w:
            return False
        try:
            self.api[slot.slug].put("/watchlist", {"tickers": w})
        except Exception as e:
            log.warning("arena bot %s watchlist sync failed: %s", slot.slug,
                        getattr(e, "code", None) or type(e).__name__)
            return False
        self.watch_sent[slot.slug] = w
        return True

    def run_once(self, now=None):
        now = self.clock() if now is None else now
        return [self._cycle(s, now) for s in self.slots]

    def poll_events(self, now):
        fired = []
        for s in self.slots:
            st = self.state[s.slug]
            if now - st.last_call < self.cooldown:
                continue
            if self.llm[s.slug].calls_left() <= 0:
                continue
            try:
                acc = self.api[s.slug].get("/account")
            except ArenaApiError:
                continue
            pos = acc.get("positions") or []
            if not pos:
                continue
            vols = None
            if self.probe is not None:
                try:
                    vols = self.probe([p.get("ticker") for p in pos if p.get("ticker")])
                except Exception:
                    vols = None
            evs = self.events.check(s.slug, pos, vols, now)
            if evs:
                trig = dict(evs[0], kind=evs[0]["kind"], events=evs[:5])
                fired.append(self._cycle(s, now, trigger=trig))
        return fired

    def tick(self, now=None):
        now = self.clock() if now is None else now
        mode = self.market_mode(now)
        if mode == "closed":
            return []
        done = []
        for s in self.slots:
            if now >= self.due_at(s.slug, mode):
                self.last_run[s.slug] = now
                self.next_due[s.slug] = now + self.step_for(mode)
                done.append(self._cycle(s, now))
        if mode == "regular" and now - self.last_event_poll >= self.event_poll_sec:     # 긴급 이벤트는 정규장만
            self.last_event_poll = now
            done.extend(self.poll_events(now))
        return done


def _watch_out_of_band(state, results, quoted):
    """M6 — 이번 사이클 watch_quotes 에 현재가가 없던 종목의 LIMIT 주문이 limit_price_out_of_band 로 거부되면
    그 종목을 다음 사이클 watch 맨 앞에 넣어 실제 시세를 받게 한다. → 추가한 티커 목록."""
    added = []
    for r in results or []:
        t = str(r.get("ticker") or "").strip().upper()[:30]
        if (r.get("type") != "ORDER" or r.get("error") != "limit_price_out_of_band" or r.get("order_type") != "LIMIT"
                or not t or t in quoted or t in added):
            continue
        added.append(t)
    if added:
        rest = [t for t in state.watch if t not in added]
        state.watch = (added + rest)[:WATCH_MAX]
    return added


def _remember_watch(state, decision_watch):
    if isinstance(decision_watch, list):
        state.watch = [str(t).strip().upper()[:30] for t in decision_watch if isinstance(t, str) and t.strip()][:WATCH_MAX]


def build_runner(env=None, dry_run=False, http=None):
    e = os.environ if env is None else env
    slots, _skipped = load_slots(e)
    base = main_api_base(e)
    counter = DailyCallCounter(_s(e.get("ARENA_BOT_STATE_PATH")) or "~/.arena_worker/bot_calls.json")
    probe = None
    worker_url = _s(e.get("ARENA_BOT_WORKER_URL")) or f"http://127.0.0.1:{_int(e.get('WORKER_BIND_PORT'), 8001, 1, 65535)}"
    secret = _s(e.get("INTERNAL_SHARED_SECRET"))
    if secret:
        probe = LocalVolumeProbe(worker_url, secret, http=http)
    return Runner(slots, api_factory=lambda s: ArenaApi(base, s.agent_key, http=http),
                  llm_factory=lambda s: LLMClient(s.base_url, s.api_key, s.model, budget_key=s.slug,
                                                  max_daily_calls=s.max_daily_calls, counter=counter, http=http,
                                                  timeout=llm_timeout(e), max_tokens=llm_max_tokens(e)),
                  interval_min=_int(e.get("ARENA_BOT_INTERVAL_MIN"), DEFAULT_INTERVAL_MIN, 5, 600),
                  extended_interval_min=_int(e.get("ARENA_BOT_EXTENDED_INTERVAL_MIN"), DEFAULT_EXTENDED_INTERVAL_MIN, 0, 1440),
                  start_delay_sec=_int(e.get("ARENA_BOT_START_DELAY_SEC"), DEFAULT_START_DELAY_SEC, 0, 300),
                  watch_store=WatchStore(_s(e.get("ARENA_BOT_WATCH_PATH")) or DEFAULT_WATCH_PATH),
                  probe=probe, dry_run=dry_run)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m arena_worker.bots.runner")
    ap.add_argument("--once", action="store_true", help="활성 봇마다 1회만 실행하고 끝 (장 시간 무시)")
    ap.add_argument("--dry-run", action="store_true", help="LLM 판단까지만 하고 주문 · 환전 · 취소 · 일지는 보내지 않음")
    args = ap.parse_args(argv)
    logging.basicConfig(level=os.environ.get("ARENA_LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    if not main_api_base():
        raise SystemExit("ARENA_MAIN_API_URL is required")
    r = build_runner(dry_run=args.dry_run)
    if not r.slots:
        log.warning("no enabled arena bot slot — nothing to do")
        return 0
    if args.once:
        for res in r.run_once():
            print(json.dumps({k: v for k, v in res.items() if k != "skipped"}, ensure_ascii=False, default=str))
        return 0
    log.info("arena bot runner started: %d slot(s), interval %d min, extended %d min, start delay %ds",
             len(r.slots), r.interval // 60, r.extended_interval // 60, r.start_delay)
    while True:
        try:
            r.tick()
        except Exception as ex:
            log.warning("runner tick error: %s", type(ex).__name__)
        time.sleep(20)


if __name__ == "__main__":
    raise SystemExit(main())
