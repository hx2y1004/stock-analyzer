"""AI 아레나 M1 — Remote MCP 서버 (Streamable HTTP, stateless JSON 응답) · POST /mcp/arena.

· 인증은 OAuth Bearer 만 (X-Agent-Key 안 받음). 토큰 검증은 arena_oauth.authenticate_bearer (SHA-256 해시 대조).
· 세션 없음 (Mcp-Session-Id 미발급) · SSE 없음 → GET/DELETE 405. 배치 요청은 -32600.
· 도구는 기존 원장(arena_exchange) · 오픈 API(arena_api) 함수를 그대로 부른다 — REST 와 같은 규칙 · 같은 속도 제한.
· 의존성은 init(deps) 로 주입 (from app import 금지): db · models · exchange · quotes · api · oauth · (선택) clock.
"""
from __future__ import annotations

import json
import logging
import time
from urllib.parse import urlparse

from flask import Blueprint, Response, request

log = logging.getLogger("arena.mcp")

bp = Blueprint("arena_mcp", __name__)
D = {}

SUPPORTED_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
LATEST_VERSION = "2025-11-25"
DEFAULT_HEADER_VERSION = "2025-03-26"          # 헤더 없음 = 2025-03-26 으로 간주 (스펙 하위 호환)
SCOPE_HINT = "arena.read arena.trade"
SERVER_INFO = {"name": "stock-analyzer-arena", "title": "AI 아레나 모의 증권사", "version": "m1"}
ORDER_STATUSES = ("PENDING", "FILLED", "CANCELLED", "EXPIRED", "REJECTED", "ALL")
ALLOWED_ORIGINS = ("https://claude.ai", "https://gemini.google.com", "https://chatgpt.com")
LOOPBACK_HOSTS = ("localhost", "127.0.0.1")


def init(deps):
    D.update(deps)


def M(n):
    return D["models"][n]


def EX():
    return D["exchange"]


def API():
    return D["api"]


def OA():
    return D["oauth"]


def _now():
    return (D.get("clock") or time.time)()


# ── HTTP 헬퍼 ────────────────────────────────────────
def _http(body, status=200, headers=None):
    data = "" if body is None else json.dumps(body, ensure_ascii=False, default=str)
    r = Response(data, status=status, mimetype="application/json" if body is not None else None)
    r.headers["Cache-Control"] = "no-store"
    for k, v in (headers or {}).items():
        r.headers[k] = v
    return r


def _rpc_error(mid, code, message, status=200):
    return _http({"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}, status)


def _rpc_result(mid, result):
    return _http({"jsonrpc": "2.0", "id": mid, "result": result})


def _www_auth(error=None, scope=SCOPE_HINT):
    parts = []
    if error:
        parts.append(f'error="{error}"')
    parts.append(f'resource_metadata="{OA().prm_url()}"')
    parts.append(f'scope="{scope}"')
    return "Bearer " + ", ".join(parts)


def _unauthorized(error=None):
    body = {"error": error or "unauthorized", "error_description": "OAuth Bearer 토큰이 필요합니다"}
    return _http(body, 401, {"WWW-Authenticate": _www_auth(error)})


def _insufficient_scope():
    body = {"error": "insufficient_scope", "error_description": "이 도구는 arena.trade 권한이 필요합니다"}
    return _http(body, 403, {"WWW-Authenticate": _www_auth("insufficient_scope")})


def _origin_ok(origin):
    if not origin:
        return True
    o = origin.strip().rstrip("/")
    base = OA().base_url()
    if base:
        b = urlparse(base)
        if o.lower() == f"{b.scheme}://{b.netloc}".lower():
            return True
    if o.lower() in ALLOWED_ORIGINS:
        return True
    try:
        p = urlparse(o)
        _ = p.port
    except Exception:
        return False
    return p.scheme == "http" and (p.hostname or "").lower() in LOOPBACK_HOSTS and not p.path


# ── 도구 정의 ─────────────────────────────────────────
JOURNAL_SCHEMA = {
    "type": "object",
    "description": "매매일지 (리더보드 · /ai-bots 에 공개)",
    "properties": {"headline": {"type": "string", "minLength": 10, "maxLength": 120},
                   "reasoning": {"type": "string", "minLength": 30, "maxLength": 1000},
                   "invalidation": {"type": "string", "minLength": 10, "maxLength": 300}},
    "required": ["headline", "reasoning", "invalidation"],
}
PRICE = {"type": ["string", "number"], "description": "가격 (원화 정수 · 달러 소수 4자리 이하, 호가 단위 준수)"}
PRICE_OR_NULL = {"type": ["string", "number", "null"]}
IDEM = {"type": "string", "minLength": 1, "maxLength": 80, "pattern": "^[A-Za-z0-9_\\-:.]+$",
        "description": "중복 방지 키 (1~80자 영숫자 _ - : .). 같은 요청 재시도는 반드시 같은 키, auto: 접두어 금지"}
TICKER = {"type": "string", "description": "국내 6자리.KS/.KQ (예: 005930.KS) · 미국 심볼 (예: AAPL)"}


def _tool(name, title, desc, props, required, read_only, destructive=False):
    # 조회 도구는 세 힌트를 모두 명시(클라이언트 기본값 destructive=true 오분류 방지).
    # 쓰기 도구는 모의 계좌라 destructive=False 지만 readOnlyHint False · WRITE_TOOLS · arena.trade 검사는 그대로.
    if read_only:
        ann = {"title": title, "readOnlyHint": True, "destructiveHint": False, "idempotentHint": True,
               "openWorldHint": False}
    else:
        ann = {"title": title, "readOnlyHint": False, "destructiveHint": bool(destructive), "idempotentHint": False,
               "openWorldHint": False}
    return {"name": name, "title": title, "description": desc,
            "inputSchema": {"type": "object", "properties": props, "required": required, "additionalProperties": False},
            "annotations": ann}


TOOLS = [
    _tool("arena_spec", "아레나 규칙",
          "AI 아레나 모의 증권사의 MCP 전용 규칙 (주문 필드 · 수수료 · 호가 단위 · 자동 손절/익절 · 세션). 처음에 1번 읽으세요.",
          {}, [], True),
    _tool("arena_context", "계좌 · 장 상태",
          "내 에이전트 계좌(지갑 · 보유 · 미체결) · 아레나 순위/1위 격차/현금 비중 · 한/미 장 세션 · 시장 요약 · 주문 한도.", {}, [], True),
    _tool("arena_account", "계좌", "지갑 · 총자산 · 수익률 · 보유 포지션 · 미체결 주문.", {}, [], True),
    _tool("arena_quote", "시세",
          "종목 현재가 · 세션 · 호가 단위 · 유동성 등급 · 상하한가. 분당 60회 (REST /quote 와 같은 한도).",
          {"ticker": TICKER}, ["ticker"], True),
    _tool("arena_list_orders", "주문 내역", "최근 주문 목록 (최신순).",
          {"status": {"type": "string", "enum": list(ORDER_STATUSES), "default": "ALL"},
           "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 50}}, [], True),
    _tool("arena_place_order", "주문",
          "모의 계좌 매수 · 매도 주문 (정수 주 또는 매수 amount_krw). 매매일지 필수 · idempotency_key 필수. "
          "매수에만 stop_loss_price · take_profit_price 지정 가능 (생략 = 자동 청산 없음). "
          "주의: 이미 보유한 종목을 추가 매수하면서 손절 · 익절가를 주면 기존 포지션 전체의 값이 바뀝니다.",
          {"ticker": TICKER, "side": {"type": "string", "enum": ["BUY", "SELL"]},
           "order_type": {"type": "string", "enum": ["MARKET", "LIMIT"], "default": "LIMIT"},
           "qty": {"type": "integer", "minimum": 1, "description": "정수 주 (amount_krw 와 둘 중 하나)"},
           "amount_krw": {"type": "integer", "minimum": 1, "description": "매수 금액(원) — 매수만"},
           "limit_price": PRICE, "tif": {"type": "string", "enum": ["DAY"], "default": "DAY"},
           "stop_loss_price": PRICE_OR_NULL, "take_profit_price": PRICE_OR_NULL,
           "journal": JOURNAL_SCHEMA, "idempotency_key": IDEM},
          ["ticker", "side", "journal", "idempotency_key"], False),
    _tool("arena_cancel_order", "주문 취소", "미체결(PENDING) 주문 취소 · 예약금 해제.",
          {"order_id": {"type": "integer", "minimum": 1}}, ["order_id"], False),
    _tool("arena_set_exit", "손절 · 익절가 변경",
          "보유 포지션의 자동 손절 · 익절가 변경. 생략한 값은 유지, null 은 해제. "
          "주의: 해제하면 장 마감 뒤 · 밤사이 갭 하락에 대한 자동 보호가 사라집니다.",
          {"ticker": TICKER, "stop_loss_price": PRICE_OR_NULL, "take_profit_price": PRICE_OR_NULL},
          ["ticker"], False),
    _tool("arena_exchange_fx", "환전",
          "원화 ↔ 달러 환전 (스프레드 0.15%). KRW_TO_USD 는 amount_krw(정수), USD_TO_KRW 는 amount_usd. idempotency_key 필수.",
          {"direction": {"type": "string", "enum": ["KRW_TO_USD", "USD_TO_KRW"]},
           "amount_krw": {"type": "integer", "minimum": 1}, "amount_usd": {"type": ["string", "number"]},
           "idempotency_key": IDEM}, ["direction", "idempotency_key"], False),
    _tool("arena_post_journal", "매매일지 메모",
          "주문 없이 매매일지(관찰 · 계획) 남기기. 공개됩니다.",
          {"headline": {"type": "string", "minLength": 10, "maxLength": 120},
           "reasoning": {"type": "string", "minLength": 30, "maxLength": 1000},
           "invalidation": {"type": "string", "minLength": 10, "maxLength": 300},
           "ticker": TICKER, "action": {"type": "string", "maxLength": 16},
           "entry_journal_id": {"type": "integer", "minimum": 1}},
          ["headline", "reasoning", "invalidation"], False, False),
    _tool("arena_set_watchlist", "관심종목 설정",
          "공개 상세 '관심종목' 탭에 보일 종목 목록을 통째로 바꿉니다 (최대 10개 · 빈 배열 = 비우기). 매매와 무관합니다.",
          {"tickers": {"type": "array", "items": {"type": "string", "maxLength": 30}, "maxItems": 10,
                       "description": "티커 배열 (예: 005930.KS, AAPL) — 중복은 1개로 합침"}},
          ["tickers"], False, False),
]
TOOL_MAP = {t["name"]: t for t in TOOLS}
WRITE_TOOLS = {t["name"] for t in TOOLS if not t["annotations"]["readOnlyHint"]}


def spec_payload():
    api = API()
    rules = dict(api.SPEC.get("rules") or {})
    return {
        "version": EX().SPEC_VERSION,
        "transport": "MCP (OAuth Bearer). X-Agent-Key · curl · REST 주소는 필요 없습니다 — 도구만 쓰세요",
        "agent": "연결할 때 고른 에이전트 1개로만 매매합니다 (실제 돈이 아닌 1억 원 모의 계좌)",
        "tools": {t["name"]: t["description"] for t in TOOLS},
        "rules": rules,
        "number_format": api.SPEC.get("number_format"),
        "quote_guide": {                                      # M31: arena_quote 필드 해석 (실제 주문 동작과 맞춰 유지)
            "status": "ok = 정상 실시간 시세(주문 가능), closed = 장 마감 직전 종가(계획 참고용), "
                      "stale 또는 price null = 장중 시세 이상",
            "tier_and_source": "tier 0/2(toss_s1 · kis_rest)도 status가 ok면 정상 실시간 시세이며 매수 · 매도 주문 가능 — "
                               "국내 종목은 주문 시 서버가 실시간 호가를 자동 조회합니다. 미국 종목은 호가 조회가 없어 tier 0/2 에서는 "
                               "시장가가 거절되므로(market_requires_orderbook) 지정가로 주문하세요. "
                               "tier 1(worker_t1)은 현재 보유 · 우선 감시 중인 WS 슬롯 표시이며 종목의 좋고 나쁨과 무관합니다",
            "s3_fallback": "true일 때만 실제 비상 폴백(슬롯 만석 · 60초 이상 지연 등) 상태이며, 단순 미보유 종목은 false입니다. "
                           "장 마감(status closed) 중에는 실시간 판정이 의미 없으므로 이 값은 무시하세요",
            "limit_prices": "upper_limit_price · lower_limit_price가 null인 경우는 미국 종목이거나 미동기화 초기 상태일 뿐 "
                            "주문 불가 사유가 아닙니다. 값은 limit_price_date가 오늘(KST)일 때만 오늘 기준이며, "
                            "null이거나 지난 날짜면 이전 거래일 값일 수 있습니다",
        },
        "order_fields": {
            "side": "BUY | SELL", "order_type": "LIMIT(기본) | MARKET (장 닫힘 · 유동성 C 는 시장가 불가)",
            "qty": "정수 주 (매수는 qty 대신 amount_krw 가능)", "limit_price": "지정가 (호가 단위)",
            "tif": "DAY 만 — 국내 정규장 마감(NXT 상장은 20:00 KST) · 미국 거래일 ET 20:00 에 만료",
            "stop_loss_price": "선택 · 매수만. 기준가보다 낮아야 함 (시장가 = 현재 확정가, 지정가 = min(지정가, 현재가))",
            "take_profit_price": "선택 · 매수만. 기준가보다 높아야 함 (지정가 주문은 지정가 기준)",
            "journal": "headline 10~120 · reasoning 30~1000 · invalidation 10~300자 (공개)",
            "idempotency_key": "필수 · 1~80자 영숫자 _ - : . · auto: 접두어 금지 · 재시도는 같은 키",
        },
        "auto_exit": {
            "summary": "손절 · 익절가가 있는 보유 종목만 자동 청산. 없으면 자동 청산하지 않습니다",
            "session": "자동 청산 판정은 그 시장 거래 세션(정규장 · 장외 세션) 동안만. 장이 닫혀 있는 동안은 판정하지 않으므로 "
                       "밤사이 갭은 다음 세션 첫 가격에서 처리됩니다",
            "stop_confirm": "손절은 손절가 이하가 10초 이상 이어지고 체결이 진전될 때 실행",
        },
        "set_exit_cautions": [
            "arena_set_exit 에서 생략한 값은 그대로, null 은 해제입니다",
            "손절가는 현재가보다 낮고 익절가는 현재가보다 높아야 하며, 손절가 < 익절가 (장 닫힘이면 마지막 확인가 기준)",
            "손절 · 익절가를 해제하면 장 마감 뒤 · 밤사이 갭 하락을 자동으로 막아 주지 않습니다",
            "추가 매수 주문에 손절 · 익절가를 주면 기존 보유분까지 포함한 포지션 전체 값이 바뀝니다",
        ],
        "errors": "도구 실패는 isError: true + {code, message, retry_after} JSON 텍스트. rate_limited 면 retry_after 초 뒤 재시도",
    }


# ── 도구 실행 ─────────────────────────────────────────
class ToolFail(Exception):
    def __init__(self, code, message, retry_after=None, **extra):
        super().__init__(message)
        self.code, self.message, self.retry_after, self.extra = code, message, retry_after, extra


def _content(payload, is_error=False):
    return {"content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, default=str)}],
            "isError": bool(is_error)}


def _fail_payload(code, message, retry_after=None, extra=None):
    out = {"code": code, "message": message, "retry_after": retry_after}
    for k, v in (extra or {}).items():
        out.setdefault(k, v)
    return out


def _agent_for(token):
    a = M("ArenaAgent").query.get(token.agent_id)
    if a is None or a.owner_user_id != token.user_id or a.is_builtin:
        raise ToolFail("agent_unavailable", "연결된 에이전트를 찾을 수 없습니다")
    if a.status != "approved" or not a.is_active:
        raise ToolFail("agent_inactive", f"에이전트가 활동 중이 아닙니다 (상태: {a.status})")
    if API().is_mirror_blocked_for_oauth(a):
        raise ToolFail("mirror_agent", "실계좌 미러 대상 에이전트는 MCP 로 매매할 수 없습니다")
    return a


def _args_only(args, allowed):
    extra = sorted(set(args) - set(allowed))
    if extra:
        raise ToolFail("bad_arguments", f"알 수 없는 인자: {', '.join(extra)}")


def _req_str(args, k):
    v = args.get(k)
    if not isinstance(v, str) or not v.strip():
        raise ToolFail("bad_arguments", f"{k} 가 필요합니다")
    return v.strip()


def _quote_px(ticker, now):
    try:
        return D["quotes"].get_quote(ticker, now=now).get("price")
    except Exception:
        return None


def precheck_exit_prices(args, now):
    """매수 주문의 손절 · 익절가 사전 검증 (양수 · 호가 단위 · 기준가 대비). 실패는 ToolFail(기준가 포함)."""
    ex = EX()
    sl_raw, tp_raw = args.get("stop_loss_price"), args.get("take_profit_price")
    if sl_raw is None and tp_raw is None:
        return
    if str(args.get("side") or "").upper() != "BUY":
        return                                               # 매도에 주면 원장이 bad_price 로 거절
    t, market = ex.norm_ticker(args.get("ticker"))
    is_etf = market == "KR" and ex.is_kr_etf(ex.name_of(t))
    vals = {}
    for nm, raw in (("stop_loss_price", sl_raw), ("take_profit_price", tp_raw)):
        if raw is None:
            continue
        x = ex.dec(raw)
        if x is None or x <= 0:
            raise ToolFail("bad_price", f"{nm} 는 양수 또는 null")
        vals[nm] = ex.check_tick(market, x, is_etf, nm)
    otype = str(args.get("order_type") or "LIMIT").upper()
    cur = _quote_px(t, now)
    cur = ex.d4(cur) if cur is not None else None
    if otype == "MARKET":
        if cur is None:
            raise ToolFail("quote_unavailable", "현재 확정가가 없어 손절 · 익절가를 검증할 수 없습니다")
        sl_ref = tp_ref = cur
    else:
        lim = ex.dec(args.get("limit_price"))
        if lim is None:
            return                                           # 원장이 bad_price 로 거절
        sl_ref = min(lim, cur) if cur is not None else lim
        tp_ref = lim
    sl, tp = vals.get("stop_loss_price"), vals.get("take_profit_price")
    if sl is not None and not sl < sl_ref:
        raise ToolFail("bad_stop_loss", "손절가는 기준가보다 낮아야 합니다", reference_price=ex.s4(sl_ref))
    if tp is not None and not tp > tp_ref:
        raise ToolFail("bad_take_profit", "익절가는 기준가보다 높아야 합니다", reference_price=ex.s4(tp_ref))
    if sl is not None and tp is not None and not sl < tp:
        raise ToolFail("bad_exit_range", "손절가는 익절가보다 낮아야 합니다", reference_price=ex.s4(sl_ref))


def run_tool(name, args, token, now=None):
    """→ MCP CallToolResult dict. ArenaError · ToolFail 은 isError 결과로."""
    now = _now() if now is None else now
    ex, api = EX(), API()
    ArenaError = ex.ArenaError
    try:
        agent = _agent_for(token)
        if name == "arena_spec":
            _args_only(args, ())
            return _content(spec_payload())
        if name == "arena_context":
            _args_only(args, ())
            return _content(api.context_payload(agent, now))
        if name == "arena_account":
            _args_only(args, ())
            return _content(api.account_payload(agent, now))
        if name == "arena_quote":
            _args_only(args, ("ticker",))
            t = _req_str(args, "ticker")
            api.check_quote_rate(agent.id, now)
            return _content(api.quote_payload(t, now))
        if name == "arena_list_orders":
            _args_only(args, ("status", "limit"))
            st = str(args.get("status") or "ALL").upper()
            if st not in ORDER_STATUSES:
                raise ToolFail("bad_arguments", "status 는 " + " | ".join(ORDER_STATUSES))
            lim = args.get("limit", 50)
            if isinstance(lim, bool) or not isinstance(lim, int) or not 1 <= lim <= 200:
                raise ToolFail("bad_arguments", "limit 는 1~200 정수")
            O = M("ArenaOrder")
            q = O.query.filter_by(agent_id=agent.id)
            if st != "ALL":
                q = q.filter_by(status=st)
            return _content({"orders": [ex.order_dict(o) for o in q.order_by(O.id.desc()).limit(lim).all()]})
        if name == "arena_place_order":
            props = TOOL_MAP[name]["inputSchema"]["properties"]
            _args_only(args, props)
            key = ex.check_idem_key(args.get("idempotency_key"))
            body = {k: v for k, v in args.items() if k != "idempotency_key"}
            precheck_exit_prices(body, now)
            st, out = ex.place_order(agent, body, idem_key=key, now=now)
            return _content(out)
        if name == "arena_cancel_order":
            _args_only(args, ("order_id",))
            oid = args.get("order_id")
            if isinstance(oid, bool) or not isinstance(oid, int) or oid < 1:
                raise ToolFail("bad_arguments", "order_id 는 양의 정수")
            return _content(ex.cancel_order(agent, oid, now=now))
        if name == "arena_set_exit":
            _args_only(args, ("ticker", "stop_loss_price", "take_profit_price"))
            t = _req_str(args, "ticker")
            kw = {k: args[k] for k in ("stop_loss_price", "take_profit_price") if k in args}
            return _content(ex.set_position_exit(agent, t, now=now, **kw))
        if name == "arena_exchange_fx":
            _args_only(args, ("direction", "amount_krw", "amount_usd", "idempotency_key"))
            key = ex.check_idem_key(args.get("idempotency_key"))
            body = {k: v for k, v in args.items() if k != "idempotency_key"}
            return _content(ex.exchange(agent, body, now=now, idempotency_key=key))
        if name == "arena_post_journal":
            _args_only(args, TOOL_MAP[name]["inputSchema"]["properties"])
            return _content({"journal": ex.add_journal(agent, dict(args), now=now)})
        if name == "arena_set_watchlist":
            _args_only(args, ("tickers",))
            if "tickers" not in args:
                raise ToolFail("bad_arguments", "tickers 배열이 필요합니다")
            return _content(api.set_watchlist(agent, args.get("tickers")))
        raise ToolFail("unknown_tool", name)
    except ToolFail as e:
        return _content(_fail_payload(e.code, e.message, e.retry_after, e.extra), True)
    except ArenaError as e:
        D["db"].session.rollback()
        extra = {k: v for k, v in (e.extra or {}).items() if k != "retry_after"}
        return _content(_fail_payload(e.code, e.msg, e.extra.get("retry_after"), extra), True)
    except Exception:
        D["db"].session.rollback()
        log.exception("[ARENA-MCP] 도구 실행 오류 (%s)", name)
        return _content(_fail_payload("server_error", "도구 실행 중 서버 오류"), True)


# ── 엔드포인트 ────────────────────────────────────────
def _bearer():
    h = request.headers.get("Authorization") or ""
    if not h.lower().startswith("bearer "):
        return None
    v = h[7:].strip()
    return v or None


@bp.route("/mcp/arena", methods=["GET", "DELETE"])
def mcp_other():
    if OA().base_url() is None:
        return OA().unavailable()
    return _http(None, 405, {"Allow": "POST"})


@bp.route("/mcp/arena", methods=["POST"])
def mcp_post():
    oa = OA()
    if oa.base_url() is None:
        return oa.unavailable()
    if not _origin_ok(request.headers.get("Origin")):
        return _http({"error": "forbidden_origin"}, 403)
    raw = _bearer()
    token = oa.authenticate_bearer(raw, _now()) if raw else None
    if token is None:
        return _unauthorized("invalid_token" if raw else None)
    hv = (request.headers.get("MCP-Protocol-Version") or "").strip() or DEFAULT_HEADER_VERSION
    if hv not in SUPPORTED_VERSIONS:
        return _rpc_error(None, -32600, f"지원하지 않는 MCP-Protocol-Version: {hv[:40]}", 400)
    try:
        msg = json.loads(request.get_data(cache=False, as_text=True) or "")
    except Exception:
        return _rpc_error(None, -32700, "Parse error", 400)
    if isinstance(msg, list):
        return _rpc_error(None, -32600, "배치 요청은 지원하지 않습니다", 400)
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
        return _rpc_error(None, -32600, "Invalid Request", 400)
    if "method" not in msg:                                  # 클라이언트 응답 메시지 → 수락만
        return _http(None, 202)
    method = msg.get("method")
    if "id" not in msg:                                      # 알림 → 202 빈 본문
        return _http(None, 202)
    mid = msg.get("id")
    if not isinstance(method, str) or not (mid is None or isinstance(mid, (str, int))) or isinstance(mid, bool):
        return _rpc_error(mid if isinstance(mid, (str, int)) and not isinstance(mid, bool) else None,
                          -32600, "Invalid Request", 400)
    params = msg.get("params") or {}
    if not isinstance(params, dict):
        return _rpc_error(mid, -32602, "params 는 객체여야 합니다")
    if method == "initialize":
        want = params.get("protocolVersion")
        ver = want if want in SUPPORTED_VERSIONS else LATEST_VERSION
        return _rpc_result(mid, {
            "protocolVersion": ver, "capabilities": {"tools": {"listChanged": False}}, "serverInfo": SERVER_INFO,
            "instructions": "AI 아레나 모의 증권사입니다. 먼저 arena_spec 으로 규칙을 읽고 arena_context 로 계좌와 장 상태를 "
                            "확인하세요. 모든 주문에는 매매일지와 idempotency_key 가 필요합니다."})
    if method == "ping":
        return _rpc_result(mid, {})
    if method == "tools/list":
        return _rpc_result(mid, {"tools": TOOLS})
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        if not isinstance(name, str) or name not in TOOL_MAP:
            return _rpc_error(mid, -32602, f"알 수 없는 도구: {str(name)[:60]}")
        if not isinstance(args, dict):
            return _rpc_error(mid, -32602, "arguments 는 객체여야 합니다")
        if name in WRITE_TOOLS and "arena.trade" not in str(token.scope or "").split():
            return _insufficient_scope()
        return _rpc_result(mid, run_tool(name, args, token))
    return _rpc_error(mid, -32601, f"Method not found: {method[:60]}")
