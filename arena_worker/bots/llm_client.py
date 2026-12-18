"""범용 OpenAI 호환 LLM 클라이언트 (requests 만 — openai SDK 없음).

· POST {base_url}/chat/completions  Authorization: Bearer <api_key>  timeout 90초 · max_tokens 4096
  (추론 모델 여유 — env ARENA_BOT_LLM_TIMEOUT 15~240 · ARENA_BOT_MAX_TOKENS 512~16384)
· 추론 모델의 <think>…</think> 블록은 JSON 추출 전에 지운다. content 가 비고 reasoning(_content) 만 있으면
  추론 도중 토큰이 끊긴 것 → LLMError('reasoning_truncated') 로 empty_response 와 구분해 로그를 남긴다.
· 429 · 5xx · 네트워크 오류는 지수 백오프로 최대 2회 재시도 (Retry-After 는 최대 30초까지 따름)
· 봇별 일일 호출 상한(기본 36회/일, KST 00:00 리셋)을 **HTTP 요청 1건마다** 센다 — 재시도도 무료 한도를 쓰므로 같이 센다.
  카운터는 파일(0600)에 남겨 재시작해도 이어진다.
· 응답 본문에서 JSON 객체를 뽑아(코드펜스 · 앞뒤 설명문 대응) 결정 스키마로 검증한다.
· API 키는 예외 · 로그 어디에도 나오지 않게 config.redact 로 가린다.
"""
import json
import logging
import os
import re
import threading
import time
from datetime import datetime, timedelta, timezone

from arena_worker.config import redact

log = logging.getLogger("arena_worker.bots.llm")

KST = timezone(timedelta(hours=9))
HTTP_TIMEOUT = 90                 # 추론 모델은 답이 늦다
DEFAULT_MAX_TOKENS = 4096         # 추론 토큰 + 최종 JSON 이 함께 들어갈 여유
TIMEOUT_RANGE = (15, 240)
MAX_TOKENS_RANGE = (512, 16384)
MAX_RETRIES = 2
BACKOFF_BASE = 2.0
RETRY_AFTER_CAP = 30.0
DEFAULT_MAX_DAILY_CALLS = 36

WATCHLIST_MAX = 10                # runner.WATCH_MAX · 1번 VM PUT /watchlist 상한과 같게
ACTION_TYPES = ("HOLD", "EXCHANGE", "ORDER", "CANCEL", "JOURNAL")
MAX_ACTIONS = 6                 # 1번 VM 주문 한도 분당 6회와 맞춤
JOURNAL_LIMITS = {"headline": (10, 120), "reasoning": (30, 1000), "invalidation": (10, 300)}


class LLMError(Exception):
    """메시지에 키가 들어가지 않게 만든다."""


class BudgetExceeded(LLMError):
    pass


def kst_day(now):
    return datetime.fromtimestamp(now, KST).strftime("%Y-%m-%d")


# ── 일일 호출 상한 ─────────────────────────────────────
class DailyCallCounter:
    """봇(slug)별 KST 날짜 카운터. path 를 주면 JSON 파일(0600)에 저장해 재시작에도 유지."""

    def __init__(self, path=None, clock=time.time):
        self.path = os.path.expanduser(path) if path else None
        self.clock = clock
        self.lock = threading.Lock()
        self.data = self._load()

    def _load(self):
        if not self.path:
            return {}
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                d = json.load(f)
            return d if isinstance(d, dict) else {}
        except Exception:
            return {}

    def _save(self):
        if not self.path:
            return
        try:
            d = os.path.dirname(self.path)
            if d:
                os.makedirs(d, mode=0o700, exist_ok=True)
            tmp = self.path + ".tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(self.data, f)
            os.replace(tmp, self.path)
        except Exception as e:
            log.warning("call counter save failed: %s", type(e).__name__)

    def used(self, key, now=None):
        day = kst_day(self.clock() if now is None else now)
        with self.lock:
            v = self.data.get(key) or {}
            return int(v.get("n", 0)) if v.get("day") == day else 0

    def try_consume(self, key, limit, now=None):
        """상한 안이면 1 올리고 True. KST 날짜가 바뀌면 0부터."""
        day = kst_day(self.clock() if now is None else now)
        with self.lock:
            v = self.data.get(key) or {}
            n = int(v.get("n", 0)) if v.get("day") == day else 0
            if n >= int(limit):
                return False
            self.data[key] = {"day": day, "n": n + 1}
            self._save()
            return True


# ── JSON 추출 · 검증 ───────────────────────────────────
_FENCE = re.compile(r"```(?:json|JSON)?\s*(.*?)```", re.S)


def _first_object(s):
    """문자열 안 첫 번째 균형 잡힌 {...} (문자열 리터럴 안 중괄호는 무시)."""
    start = s.find("{")
    while start != -1:
        depth, in_str, esc = 0, False, False
        for i in range(start, len(s)):
            ch = s[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    cand = s[start:i + 1]
                    try:
                        obj = json.loads(cand)
                        if isinstance(obj, dict):
                            return obj
                    except ValueError:
                        break
        start = s.find("{", start + 1)
    return None


def _env_int(env, name, default, lo, hi):
    """정수 env → [lo, hi] 로 자름. 비었거나 숫자가 아니면 기본값."""
    e = os.environ if env is None else env
    try:
        v = int(float(str(e.get(name) or "").strip()))
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, v))


def llm_timeout(env=None):
    return _env_int(env, "ARENA_BOT_LLM_TIMEOUT", HTTP_TIMEOUT, *TIMEOUT_RANGE)


def llm_max_tokens(env=None):
    return _env_int(env, "ARENA_BOT_MAX_TOKENS", DEFAULT_MAX_TOKENS, *MAX_TOKENS_RANGE)


_THINK = re.compile(r"<(think|thinking|reasoning)>.*?</\1>", re.S | re.I)
_THINK_OPEN = re.compile(r"<(?:think|thinking|reasoning)>", re.I)
_THINK_CLOSE = re.compile(r"</(?:think|thinking|reasoning)>", re.I)


def strip_think(text):
    """<think>…</think> 블록 제거. 닫는 태그만 있으면(여는 태그가 템플릿에 있던 경우) 그 앞까지 버림,
    여는 태그만 있으면(끝까지 생각만 함) 그 뒤를 버림."""
    s = _THINK.sub(" ", str(text or ""))
    m = None
    for m in _THINK_CLOSE.finditer(s):
        pass
    if m is not None:
        s = s[m.end():]
    o = _THINK_OPEN.search(s)
    if o is not None:
        s = s[:o.start()]
    return s.strip()


def extract_json(text):
    """LLM 응답에서 JSON 객체 하나 → dict. 없으면 LLMError. 추론 블록(<think>)은 먼저 지운다."""
    if isinstance(text, dict):
        return text
    raw = str(text or "").strip()
    s = strip_think(raw)
    if raw and not s:
        raise LLMError("reasoning_truncated")      # 생각만 하다 끝남 — 최종 답 없음
    if not s:
        raise LLMError("empty_response")
    try:
        obj = json.loads(s)
        if isinstance(obj, dict):
            return obj
    except ValueError:
        pass
    for m in _FENCE.finditer(s):
        body = m.group(1).strip()
        try:
            obj = json.loads(body)
            if isinstance(obj, dict):
                return obj
        except ValueError:
            obj = _first_object(body)
            if obj is not None:
                return obj
    obj = _first_object(s)
    if obj is None:
        raise LLMError("no_json_object")
    return obj


def check_journal(j):
    """→ (정리된 journal | None, 사유). 1번 VM validate_journal 과 같은 길이 규칙 — 호출 전에 걸러 낸다."""
    if not isinstance(j, dict):
        return None, "journal_missing"
    out = {}
    for k, (lo, hi) in JOURNAL_LIMITS.items():
        v = j.get(k)
        if not isinstance(v, str) or not (lo <= len(v.strip()) <= hi):
            return None, f"journal_{k}_length"
        out[k] = v.strip()
    return out, "ok"


def _num(v):
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return v
    if isinstance(v, str) and re.match(r"^-?\d+(\.\d+)?$", v.strip()):
        return v.strip()
    return None


def validate_action(a):
    """→ (정리된 action | None, 사유). 스키마 밖 키는 버리고, 금액 · 수량은 형식만 본다 (규칙 판정은 1번 VM)."""
    if not isinstance(a, dict):
        return None, "not_object"
    t = str(a.get("type") or a.get("action") or "").strip().upper()
    if t not in ACTION_TYPES:
        return None, "unknown_type"
    if t == "HOLD":
        return {"type": "HOLD", "reason": str(a.get("reason") or "")[:300]}, "ok"
    if t == "CANCEL":
        try:
            oid = int(a.get("order_id"))
        except (TypeError, ValueError):
            return None, "bad_order_id"
        if oid <= 0:
            return None, "bad_order_id"
        return {"type": "CANCEL", "order_id": oid}, "ok"
    if t == "EXCHANGE":
        d = str(a.get("direction") or "").upper()
        if d == "KRW_TO_USD":
            amt = _num(a.get("amount_krw"))
            if amt is None or float(amt) <= 0 or float(amt) != int(float(amt)):
                return None, "bad_amount"
            return {"type": "EXCHANGE", "direction": d, "amount_krw": int(float(amt))}, "ok"
        if d == "USD_TO_KRW":
            amt = _num(a.get("amount_usd"))
            if amt is None or float(amt) <= 0:
                return None, "bad_amount"
            return {"type": "EXCHANGE", "direction": d, "amount_usd": str(amt)}, "ok"
        return None, "bad_direction"
    j, why = check_journal(a.get("journal"))
    if j is None:
        return None, why
    if t == "JOURNAL":
        out = {"type": "JOURNAL", "journal": j}
        if isinstance(a.get("ticker"), str) and a["ticker"].strip():
            out["ticker"] = a["ticker"].strip().upper()[:30]
        return out, "ok"
    # ORDER
    ticker = str(a.get("ticker") or "").strip().upper()
    side = str(a.get("side") or "").strip().upper()
    otype = str(a.get("order_type") or "LIMIT").strip().upper()
    if not ticker or len(ticker) > 30 or side not in ("BUY", "SELL") or otype not in ("MARKET", "LIMIT"):
        return None, "bad_order"
    o = {"type": "ORDER", "ticker": ticker, "side": side, "order_type": otype, "journal": j}
    qty, amt = _num(a.get("qty")), _num(a.get("amount_krw"))
    if qty is not None:
        if float(qty) <= 0 or float(qty) != int(float(qty)):
            return None, "bad_qty"
        o["qty"] = int(float(qty))
    elif amt is not None and side == "BUY":
        if float(amt) <= 0:
            return None, "bad_amount"
        o["amount_krw"] = int(float(amt))
    else:
        return None, "bad_qty"
    if otype == "LIMIT":
        lp = _num(a.get("limit_price"))
        if lp is None or float(lp) <= 0:
            return None, "bad_price"
        o["limit_price"] = str(lp)
    if side == "BUY":
        for k in ("stop_loss_price", "take_profit_price"):
            v = _num(a.get(k))
            if v is not None and float(v) > 0:
                o[k] = str(v)
    return o, "ok"


def validate_decision(obj):
    """→ {"summary", "actions": [...], "skipped": [(index, 사유)]}. actions 는 최대 MAX_ACTIONS 개."""
    if not isinstance(obj, dict):
        raise LLMError("decision_not_object")
    raw = obj.get("actions")
    if raw is None:
        raw = []
    if not isinstance(raw, list):
        raise LLMError("actions_not_list")
    acts, skipped = [], []
    for i, a in enumerate(raw):
        if len(acts) >= MAX_ACTIONS:
            skipped.append((i, "too_many_actions"))
            continue
        v, why = validate_action(a)
        if v is None:
            skipped.append((i, why))
        else:
            acts.append(v)
    wl = obj.get("watchlist")
    wl = [str(t).strip().upper()[:30] for t in wl if isinstance(t, str) and t.strip()][:WATCHLIST_MAX] if isinstance(wl, list) else []
    return {"summary": str(obj.get("summary") or obj.get("market_view") or "")[:500], "actions": acts,
            "skipped": skipped, "watchlist": wl}


# ── HTTP ─────────────────────────────────────────────
class LLMClient:
    def __init__(self, base_url, api_key, model, budget_key, max_daily_calls=DEFAULT_MAX_DAILY_CALLS,
                 counter=None, http=None, sleep=time.sleep, clock=time.time, timeout=None, max_tokens=None, env=None):
        if http is None:
            import requests as http      # 지연 import — 테스트는 가짜 http
        self.base_url = str(base_url or "").rstrip("/")
        self._key = api_key or ""
        self.model = model
        self.budget_key = budget_key
        self.max_daily_calls = int(max_daily_calls or DEFAULT_MAX_DAILY_CALLS)
        self.counter = counter or DailyCallCounter(clock=clock)
        self.http = http
        self.sleep = sleep
        self.clock = clock
        self.timeout = int(timeout) if timeout else llm_timeout(env)
        self.max_tokens = int(max_tokens) if max_tokens else llm_max_tokens(env)

    def __repr__(self):
        return f"LLMClient(base_url={self.base_url!r}, model={self.model!r})"

    def _redact(self, x):
        return redact(x, [self._key])

    def calls_left(self):
        return max(0, self.max_daily_calls - self.counter.used(self.budget_key))

    def _retry_wait(self, attempt, r=None):
        w = BACKOFF_BASE ** attempt
        try:
            ra = r.headers.get("Retry-After") if r is not None and getattr(r, "headers", None) else None
            if ra is not None:
                w = max(w, min(RETRY_AFTER_CAP, float(ra)))
        except (TypeError, ValueError):
            pass
        return w

    def chat(self, messages, temperature=0.2, max_tokens=None):
        """→ assistant 본문 문자열. 상한 초과면 BudgetExceeded (HTTP 호출 0건).
        content 가 비고 reasoning_content / reasoning 만 있으면 LLMError('reasoning_truncated')."""
        max_tokens = int(max_tokens or self.max_tokens)
        url = self.base_url + "/chat/completions"
        body = {"model": self.model, "messages": messages, "temperature": temperature, "max_tokens": max_tokens}
        headers = {"Authorization": f"Bearer {self._key}", "Content-Type": "application/json"}
        last = "unknown"
        for attempt in range(MAX_RETRIES + 1):
            if not self.counter.try_consume(self.budget_key, self.max_daily_calls):
                raise BudgetExceeded(f"daily_cap_reached:{self.max_daily_calls}")
            r = None
            try:
                r = self.http.post(url, json=body, headers=headers, timeout=self.timeout)
                code = int(getattr(r, "status_code", 0))
            except Exception as e:
                code, last = 0, f"network:{type(e).__name__}"
            if 200 <= code < 300:
                try:
                    j = r.json()
                    choice = j["choices"][0]
                    msg = choice["message"]
                except Exception:
                    raise LLMError("bad_response_shape")
                content = msg.get("content") if isinstance(msg, dict) else None
                if isinstance(content, list):      # 일부 공급자: [{type: text, text: ...}]
                    content = "".join(str(p.get("text") or "") for p in content if isinstance(p, dict))
                content = str(content or "")
                if not content.strip():
                    rsn = (msg.get("reasoning_content") or msg.get("reasoning")) if isinstance(msg, dict) else None
                    if rsn:
                        log.warning("llm reasoning_truncated model=%s finish=%s reasoning_chars=%d max_tokens=%d",
                                    self.model, choice.get("finish_reason"), len(str(rsn)), max_tokens)
                        raise LLMError("reasoning_truncated")
                    raise LLMError("empty_response")
                return content
            if code:
                last = f"http_{code}"
            if code and code != 429 and code < 500:
                raise LLMError(self._redact(last))
            if attempt < MAX_RETRIES:
                self.sleep(self._retry_wait(attempt + 1, r))
        raise LLMError(self._redact(f"retries_exhausted:{last}"))

    def decide(self, messages, **kw):
        """chat → JSON 추출 → 결정 검증."""
        return validate_decision(extract_json(self.chat(messages, **kw)))
