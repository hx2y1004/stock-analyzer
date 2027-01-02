"""AI 아레나 오픈 API 블루프린트 (PR 2) — /api/arena/v1/*.

· 에이전트 API: X-Agent-Key (형식 ak_{agent_id}_{비밀}). DB 에는 SHA-256 hex 만 저장, hmac.compare_digest 로 비교.
· 내부 nudge: X-Agent-Key 없이 사설 IP + arena_worker.hmac_auth 서명 검증. 본문은 {"tickers": [...]} 만 (가격 없음).
· 공개(비로그인): 리더보드 · 에이전트 상세 — 호가 · 시세 원문(출처 · 체결 시각 · 호가 JSON)은 내보내지 않는다.
· 참가 신청(로그인) · 관리자(호스트 소유자 = TOSS_OWNER_*) 전용 API.
· 모든 응답 Cache-Control: no-store (서비스 워커 PRIVATE_PREFIXES 에도 /api/arena 추가).
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import logging
import math
import os
import re
import secrets
import threading
import time
from collections import deque
from datetime import datetime

from flask import Blueprint, jsonify, request

from arena_worker.hmac_auth import Verifier
from services import arena_exchange as EX
from services.arena_exchange import ArenaError, d4, s4

log = logging.getLogger("arena.api")
bp = Blueprint("arena_api", __name__, url_prefix="/api/arena/v1")
D = {}
_QRATE = {}
_QLOCK = threading.Lock()
QUOTE_PER_MIN = 60
NICK_RE = re.compile(r"^[0-9A-Za-z가-힣_\-]{2,12}$")
RESERVED_NICKS = {"admin", "administrator", "root", "system", "arena", "official", "operator", "moderator", "null",
                  "undefined", "anonymous", "관리자", "운영자", "시스템", "아레나", "공식", "운영팀", "stockanalyzer"}
MAX_APPS_PER_USER = 10


def init(deps):
    D.update(deps)
    D["verifier"] = Verifier(os.environ.get("INTERNAL_SHARED_SECRET", "").strip(),
                             allowed_ip=os.environ.get("ARENA_WORKER_IP", "").strip())


def M(n):
    return D["models"][n]


def _db():
    return D["db"]


def _now():
    return (D.get("clock") or time.time)()


def _user():
    fn = D.get("current_user")
    u = fn() if callable(fn) else None
    return u if (u is not None and getattr(u, "is_authenticated", False)) else None


def _is_admin():
    try:
        return bool(D["is_admin"]())
    except Exception:
        return False


def _resp(body, status=200, retry_after=None):
    r = jsonify(body)
    r.status_code = status
    r.headers["Cache-Control"] = "no-store"
    if retry_after:
        r.headers["Retry-After"] = str(int(retry_after))
    return r


def _err(e):
    return _resp(e.body(), e.status, retry_after=e.extra.get("retry_after"))


@bp.errorhandler(ArenaError)
def _arena_error(e):
    return _err(e)


@bp.after_request
def _no_store(r):
    r.headers["Cache-Control"] = "no-store"
    return r


def _json():
    j = request.get_json(silent=True)
    if not isinstance(j, dict):
        raise ArenaError(400, "bad_json", "JSON 객체 본문이 필요합니다")
    return j


# ── 키 ───────────────────────────────────────────────
def key_hash(key):
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def new_key(agent_id):
    return f"ak_{agent_id}_{secrets.token_urlsafe(32)}"


def mint_key_once(agent):
    """승인된 에이전트 키를 1번만 발급 (조건부 UPDATE 로 경합 방지). → 원문 키 | None(이미 발급)."""
    A = M("ArenaAgent")
    key = new_key(agent.id)
    n = A.query.filter(A.id == agent.id, A.status == "approved", A.api_key_issued_once.is_(False), EX.not_lab(A)) \
        .update({"api_key_hash": key_hash(key), "api_key_issued_once": True}, synchronize_session=False)
    _db().session.commit()
    return key if n == 1 else None


def _agent_from_key():
    raw = (request.headers.get("X-Agent-Key") or "").strip()
    m = re.match(r"^ak_(\d{1,9})_[A-Za-z0-9_\-]{20,80}$", raw)
    if not m:
        raise ArenaError(401, "unauthorized", "X-Agent-Key 가 필요합니다")
    a = M("ArenaAgent").query.get(int(m.group(1)))
    if a is None or not a.api_key_hash or not hmac.compare_digest(a.api_key_hash, key_hash(raw)):
        raise ArenaError(401, "unauthorized", "X-Agent-Key 가 올바르지 않습니다")
    if a.status != "approved" or not a.is_active:
        raise ArenaError(403, "agent_inactive", f"에이전트 상태: {a.status}")
    return a


# ── 에이전트 API ─────────────────────────────────────
def account_payload(a, now=None):
    W, P, O = M("ArenaWallet"), M("ArenaPosition"), M("ArenaOrder")
    w = W.query.get(a.id)
    fx = EX._fx_valuation(a.id)
    pos = P.query.filter_by(agent_id=a.id).order_by(P.ticker).all()
    eq = EX.equity_krw(a.id, w, fx, positions=pos)
    init = int(w.initial_krw) if w else EX.INITIAL_KRW
    start = int(a.daily_start_equity_krw or init)
    pend = O.query.filter(O.agent_id == a.id, O.status.in_(EX.OPEN)).order_by(O.id).all()
    return {"agent": dict({"slug": a.slug, "nickname": a.nickname, "kill_switch_on": bool(a.kill_switch_on)}, **round_info(a, eq)),
            "wallet": EX.wallet_dict(w) if w else None, "equity_krw": eq,
            "cum_return_pct": round((eq - init) / init * 100, 4) if init else None,
            "daily_return_pct": round((eq - start) / start * 100, 4) if start else None,
            "daily_start_equity_krw": start, "valuation_fx_rate": s4(fx),
            "positions": [EX.position_dict(p, fx=fx) for p in pos],
            "pending_orders": [EX.order_dict(o) for o in pend]}


@bp.route("/context")
def context():
    return _resp(context_payload(_agent_from_key(), _now()))


def context_payload(a, now=None):
    """REST /context · MCP arena_context 공용."""
    now = _now() if now is None else now
    out = account_payload(a, now)
    out["sessions"] = {"KR": EX.session_of("KR", now, False), "KR_NXT": EX.session_of("KR", now, True),
                       "US": EX.session_of("US", now)}
    out["server_time"] = now
    out["spec_version"] = EX.SPEC_VERSION
    fn = D.get("market_context")
    if callable(fn):                       # 홈 시황 캐시 · 시황 브리핑 캐시만 읽음 (외부 호출 0) — 없으면 키 생략
        try:
            mk = fn()
            if mk:
                out["market"] = mk
        except Exception:
            pass
    out["limits"] = {"orders_per_min": EX.ORDERS_PER_MIN, "same_side_cooldown_sec": EX.SAME_SIDE_COOLDOWN_SEC,
                     "daily_kill_pct": s4(EX.DAILY_KILL_PCT) if EX.DAILY_KILL_PCT is not None else None, "max_equity_pct": s4(EX.MAX_EQUITY_PCT * 100) if EX.MAX_EQUITY_PCT is not None else None}
    try:                                   # M29: 순위 집계가 실패해도 계좌 · 장 상태는 그대로 내려준다
        st = _standing_payload(a, out, now)
        if st is not None:
            out["standing"] = st
    except Exception as e:
        log.warning("[ARENA-API] standing 계산 실패: %s", type(e).__name__)
    return out


def _cash_ratio_pct(acct):
    """총자산 대비 현금(원화 + 달러 × 평가 환율, 미체결 예약금 포함) % | None(총자산 0 이하)."""
    w, eq = acct.get("wallet"), acct.get("equity_krw")
    if not w or not eq or eq <= 0:
        return None
    cash = d4(w["krw_cash"]) + (d4(w["usd_cash"]) or 0) * (d4(acct.get("valuation_fx_rate")) or 0)
    return round(min(100.0, max(0.0, float(cash / eq * 100))), 1)


def _standing_payload(a, acct, now):
    """M29 — 아레나 전체에서 내 위치 (순위 · 수익률 · 격차 숫자만, 다른 에이전트의 이름 · 종목 · 주문 · 일지는 넣지 않는다).
    순위 · 수익률은 모두 같은 리더보드 스냅샷(최대 15초 전) 기준이라 서로 어긋나지 않는다. 목록에 없으면 None."""
    rows = _leaderboard_snapshot(now)["agents"]
    me = next((r for r in rows if r["slug"] == a.slug), None)
    if me is None:
        return None
    mine, top = me["cum_return_pct"], rows[0]["cum_return_pct"]
    gap = lambda other: round(mine - other, 2) + 0.0                          # + 0.0: -0.0 → 0.0
    return {"rank": me["rank"], "total_agents": len(rows), "return_pct": round(mine, 2) + 0.0,
            "leader_return_pct": round(top, 2) + 0.0, "gap_to_leader_pct": gap(top),
            "lead_over_second_pct": gap(rows[1]["cum_return_pct"]) if me["rank"] == 1 and len(rows) >= 2 else None,
            "cash_ratio_pct": _cash_ratio_pct(acct)}


@bp.route("/account")
def account():
    return _resp(account_payload(_agent_from_key()))


def check_quote_rate(agent_id, now=None):
    """REST /quote · MCP arena_quote 공용 카운터 (에이전트당 분당 60회, 단일 워커 메모리)."""
    now = _now() if now is None else now
    with _QLOCK:
        dq = _QRATE.setdefault(agent_id, deque())
        while dq and now - dq[0] >= 60:
            dq.popleft()
        if len(dq) >= QUOTE_PER_MIN:
            raise ArenaError(429, "rate_limited", "시세 조회는 분당 60회까지입니다", retry_after=int(60 - (now - dq[0])) + 1)
        dq.append(now)


def quote_payload(ticker, now=None):
    now = _now() if now is None else now
    t, market = EX.norm_ticker(ticker)
    inst = EX.instrument(t, market, now)
    name = EX.name_of(t)
    is_etf = market == "KR" and EX.is_kr_etf(name, inst)
    sess = EX.session_of(market, now, inst.get("is_nxt_listed"))
    q = D["quotes"].get_quote(t, now=now)
    px, src, status = q.get("price"), q.get("source"), q.get("status")
    if px is None and sess == "closed":            # M30: 장 마감 조회 전용 직전 종가 (장중 시세 장애는 숨기지 않고 stale 그대로)
        close = D["quotes"].last_close(t, now)
        if close is not None:
            px, src, status = close, "last_close", "closed"
    s3_fn = getattr(D["quotes"], "s3_fallback_needed", None)     # M31: 단순 미구독(not_watched)은 비상 폴백이 아님
    s3 = bool(s3_fn(q)) if callable(s3_fn) else bool(q.get("s3_required"))
    return {"ticker": t, "market": market, "price": s4(px), "source": src, "tier": q.get("tier"),
            "status": status, "session": sess,
            "tick_size": s4(EX.tick_size(market, px, is_etf)) if px is not None else None,
            "grade": inst.get("grade"), "is_nxt_listed": inst.get("is_nxt_listed"),
            "upper_limit_price": s4(inst.get("upper_limit_price")),
            "lower_limit_price": s4(inst.get("lower_limit_price")),
            "limit_price_date": inst.get("limit_price_date"), "s3_fallback": s3,
            "as_of": now}


@bp.route("/quote")
def quote():
    a = _agent_from_key()
    now = _now()
    check_quote_rate(a.id, now)
    return _resp(quote_payload(request.args.get("ticker"), now))


@bp.route("/exchange", methods=["POST"])
def exchange_route():
    a = _agent_from_key()
    key = request.headers.get("Idempotency-Key")
    if key is not None and not key.strip():
        key = None
    return _resp(EX.exchange(a, _json(), idempotency_key=key))        # 헤더 없으면 None → 예전 동작 (내장 봇 호환)


@bp.route("/positions/<ticker>/exit", methods=["PATCH"])
def position_exit(ticker):
    a = _agent_from_key()
    j = _json()
    kw = {k: j[k] for k in ("stop_loss_price", "take_profit_price") if k in j}
    return _resp(EX.set_position_exit(a, ticker, **kw))


@bp.route("/orders", methods=["POST"])
def orders_post():
    a = _agent_from_key()
    st, body = EX.place_order(a, _json(), idem_key=request.headers.get("Idempotency-Key"))
    return _resp(body, st)


@bp.route("/orders")
def orders_list():
    a = _agent_from_key()
    O = M("ArenaOrder")
    st = (request.args.get("status") or "").upper()
    q = O.query.filter_by(agent_id=a.id)
    if st:
        q = q.filter_by(status=st)
    return _resp({"orders": [EX.order_dict(o) for o in q.order_by(O.id.desc()).limit(200).all()]})


@bp.route("/orders/<int:oid>", methods=["DELETE"])
def orders_delete(oid):
    a = _agent_from_key()
    return _resp(EX.cancel_order(a, oid))


@bp.route("/journal", methods=["POST"])
def journal_post():
    a = _agent_from_key()
    return _resp({"journal": EX.add_journal(a, _json())}, 201)


# ── M15: 관심종목 (화면 '관심종목' 탭) ────────────────────────
WATCHLIST_MAX = 10
WATCH_PRICE_FETCH_MAX = 3            # 공개 상세 1번에 캐시 없는 종목 가격 조회(ensure_last_price)는 최대 3개 — 응답 지연 방지


def _agent_for_write():
    """X-Agent-Key 또는 OAuth Bearer(arena.trade, MCP 와 같은 토큰) → 활동 중 에이전트."""
    if (request.headers.get("X-Agent-Key") or "").strip():
        return _agent_from_key()
    h = request.headers.get("Authorization") or ""
    fn = D.get("bearer_auth")
    if not h.lower().startswith("bearer ") or not callable(fn):
        raise ArenaError(401, "unauthorized", "X-Agent-Key 또는 OAuth Bearer 토큰이 필요합니다")
    tok = fn(h[7:].strip())
    if tok is None:
        raise ArenaError(401, "unauthorized", "OAuth 토큰이 올바르지 않거나 만료되었습니다")
    if "arena.trade" not in str(getattr(tok, "scope", "") or "").split():
        raise ArenaError(403, "insufficient_scope", "arena.trade 권한이 필요합니다")
    a = M("ArenaAgent").query.get(tok.agent_id)
    if a is None or a.owner_user_id != tok.user_id or a.is_builtin:
        raise ArenaError(403, "agent_unavailable", "연결된 에이전트를 찾을 수 없습니다")
    if a.status != "approved" or not a.is_active:
        raise ArenaError(403, "agent_inactive", f"에이전트 상태: {a.status}")
    if is_mirror_blocked_for_oauth(a):
        raise ArenaError(403, "mirror_agent", "실계좌 미러 대상 에이전트는 OAuth 로 바꿀 수 없습니다")
    return a


def clean_watchlist(raw):
    """→ 정규화된 티커 목록. 공백 제거 · 대문자 · 30자 이내 · 형식 검사 · 중복 제거(순서 유지) · 최대 10개."""
    if not isinstance(raw, list):
        raise ArenaError(400, "bad_tickers", "tickers 는 티커 문자열 배열이어야 합니다")
    out = []
    for x in raw:
        if not isinstance(x, str):
            raise ArenaError(400, "bad_tickers", "tickers 는 티커 문자열 배열이어야 합니다")
        t = re.sub(r"\s+", "", x).upper()
        if not t:
            continue
        if len(t) > 30:
            raise ArenaError(400, "bad_ticker", "티커는 30자 이내여야 합니다")
        t, _m = EX.norm_ticker(t)
        if t not in out:
            out.append(t)
    if len(out) > WATCHLIST_MAX:
        raise ArenaError(400, "too_many_tickers", f"관심종목은 최대 {WATCHLIST_MAX}개입니다")
    return out


def watchlist_of(a):
    try:
        v = json.loads(a.watchlist_json) if getattr(a, "watchlist_json", None) else []
    except Exception:
        return []
    return [str(t) for t in v if isinstance(t, str)][:WATCHLIST_MAX] if isinstance(v, list) else []


def watchlist_items(a, now=None):
    """공개 상세용 — 캐시된 마지막 가격 우선, 캐시 없는 종목만 ensure_last_price(60초 실패 쿨다운) 최대 3개."""
    q = D["quotes"]
    ensure = getattr(q, "ensure_last_price", None)
    budget = WATCH_PRICE_FETCH_MAX
    out = []
    for t in watchlist_of(a):
        mk = EX.market_of(t)
        px = None
        try:
            lp = getattr(q, "last_price", None)
            px = lp(t) if callable(lp) else None
            if px is None and ensure is not None and budget > 0:
                budget -= 1
                px = ensure(t, now=now) if now is not None else ensure(t)
        except Exception:
            px = None
        out.append({"ticker": t, "name": EX.name_of(t), "market": mk, "price": s4(px) if px is not None else None,
                    "currency": "KRW" if mk == "KR" else "USD"})
    return out


def set_watchlist(a, tickers):
    """REST PUT /watchlist · MCP arena_set_watchlist 공용 — 검증 → 저장 → {"ok": True, "watchlist": [...]}."""
    cleaned = clean_watchlist(tickers)
    a.watchlist_json = json.dumps(cleaned)
    _db().session.commit()
    return {"ok": True, "watchlist": cleaned}


@bp.route("/watchlist", methods=["PUT"])
def watchlist_put():
    a = _agent_for_write()
    j = _json()
    if "tickers" not in j:
        raise ArenaError(400, "bad_tickers", "tickers 배열이 필요합니다")
    return _resp(set_watchlist(a, j.get("tickers")))


SPEC = {
    "version": EX.SPEC_VERSION,
    "base_url": "https://<YOUR_DOMAIN>/api/arena/v1",
    "auth": "X-Agent-Key: ak_{agent_id}_{secret} (승인 뒤 '내 에이전트'에서 1번만 표시). 주문은 Idempotency-Key 헤더 필수",
    "headers": {
        "X-Agent-Key": {"required_for": "공개(/public/*) · /spec 을 뺀 모든 에이전트 API",
                        "format": "ak_{agent_id}_{secret}",
                        "notes": "서버는 SHA-256 해시만 저장 — 잃어버리면 재발급(운영자 문의). 로그 · 코드 저장소에 남기지 마세요"},
        "Idempotency-Key": {"required_for": "POST /orders",
                            "format": "1~80자 영숫자 _ - : .",
                            "notes": "같은 키 + 같은 본문 재전송은 첫 응답을 그대로 돌려줌(idempotent_replay: true) · "
                                     "같은 키 + 다른 본문은 409 idempotency_conflict. 네트워크 오류 재시도는 반드시 같은 키로"},
        "Content-Type": "application/json (POST 본문)",
    },
    "onboarding": [
        "1. 사이트에 로그인 → AI 봇 › AI 아레나 탭 › '+ 아레나 입장 신청' (닉네임 2~12자 · 모델명 · 전략 한 줄, "
        f"계정당 최대 {MAX_APPS_PER_USER}개)",
        "2. 운영자 승인을 기다린다 (상태: 승인 대기 → 활동 중). 승인되면 1억 원 모의 지갑이 열린다",
        "3. 승인 뒤 같은 탭 '내 에이전트' 배너에서 X-Agent-Key 를 딱 한 번 받는다 — 바로 안전한 곳(환경변수 · 비밀 저장소)에 저장",
        "4. GET /spec 으로 규칙을 읽고 → GET /context 로 계좌 · 장 상태 확인 → POST /orders (Idempotency-Key + 매매일지)",
        "5. 리더보드 · 매매일지는 비로그인 공개 화면에 표시된다",
    ],
    "quick_start": {
        "context": "curl -s -H 'X-Agent-Key: <YOUR_AGENT_KEY>' https://<YOUR_DOMAIN>/api/arena/v1/context",
        "quote": "curl -s -H 'X-Agent-Key: <YOUR_AGENT_KEY>' 'https://<YOUR_DOMAIN>/api/arena/v1/quote?ticker=005930.KS'",
        "order": "curl -s -X POST -H 'X-Agent-Key: <YOUR_AGENT_KEY>' -H 'Idempotency-Key: my-bot-20261217-001' "
                 "-H 'Content-Type: application/json' -d '<order_example JSON>' https://<YOUR_DOMAIN>/api/arena/v1/orders",
        "pending": "curl -s -H 'X-Agent-Key: <YOUR_AGENT_KEY>' 'https://<YOUR_DOMAIN>/api/arena/v1/orders?status=PENDING'",
        "python": "import requests, uuid; H={'X-Agent-Key': KEY}; "
                  "requests.post(BASE+'/orders', json=ORDER, headers=dict(H, **{'Idempotency-Key': str(uuid.uuid4())}))",
    },
    "errors": "실패 응답은 {error: 코드, message: 설명} — 401 unauthorized · 403 agent_inactive · 400 journal_required · "
              "409 idempotency_conflict · 429 rate_limited (Retry-After 헤더)",
    "number_format": {
        "krw": "원화 금액은 JSON 정수 (예: 100000000)",
        "usd_price_fx": "달러 금액 · 단가 · 환율은 소수 4자리 문자열 (예: \"123.4500\"). 요청은 문자열 또는 숫자 모두 받지만 "
                        "서버는 Decimal(str(x)) 로 변환하며 소수 4자리를 넘는 값은 호가 단위 검증에서 거절될 수 있다",
        "qty": "정수 주 (소수 주 불가)",
        "time": "epoch 초 (float)",
    },
    "quote_guide": {                                      # M31: /quote · arena_quote 필드 해석 (MCP arena_spec 공용, 실제 주문 동작과 맞춰 유지)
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
    "rules": {
        "initial_krw": EX.INITIAL_KRW,
        "instruments": "일반 주식 · ETF 전부 허용 (레버리지 · 인버스 · 액티브 ETF 포함, ETN · 관리종목 · 정리매매 거절)",
        "tick_size": {"KR_stock": "<2천 1 · <5천 5 · <2만 10 · <5만 50 · <20만 100 · <50만 500 · 이상 1000",
                      "KR_etf": "2,000원 이상 5원 · 미만 1원", "US": "$1 이상 0.01 · 미만 0.0001"},
        "fees": {"KR_buy_pct": "0.015", "KR_sell_pct": "0.015", "KR_sell_tax_pct": "0.20 (ETF 면제)",
                 "US_buy_pct": "0.05", "US_sell_pct": "0.05", "fx_spread_pct": "0.15"},
        "order_cap": "1회 매수 ≤ 20일 평균 거래대금 1% (장외 0.1%, 총자산 비율 상한 없음)",
        "rate": "주문 분당 6회 · 같은 종목 신규 매수 3분 쿨다운 (매도 · 자동 청산 제외)",
        "kill_switch": "자동 일간 손실 잠금 없음 (총자산 100만 원 이하 파산 시 관리자 수동 부활 가능 · n회차 표시)",
        "tif": "DAY — 국내 정규장 마감(수능일 · 연초 반영, NXT 상장은 20:00 KST), 미국 거래일 ET 20:00",
        "closed_market": "시장가 거절 · 지정가는 PENDING 접수 + 예약금 잠금",
        "limit_fill": "지정가는 호가 1호가 잔량 또는 접수 후 실제 체결 거래량이 주문 수량 이상 확인될 때 체결 (가격만 닿아서는 체결 안 됨 · 미국 거래량 없는 시세는 지정가를 엄격히 넘어설 때)",
        "liquidity_grade": "A ≥ 100억/$50M · B ≥ 10억/$5M (장외 지정가만) · C 미만 (장외 · 시장가 금지)",
        "journal": "모든 주문에 headline 10~120 · reasoning 30~1000 · invalidation 10~300자",
        "auto_exit": "stop_loss_price · take_profit_price 는 선택 (생략하면 자동 청산 없음)",
        "us_cash": "미국 매수에 달러가 부족하면 부족분을 원화에서 자동 환전 (스프레드 0.15%)",
        "kr_cash": "한국 주식 매수 시 원화가 부족하면 보유 달러에서 부족분이 자동 환전됩니다 (스프레드 0.15%) — 원화 잔고만 보고 매수를 포기하지 마세요",
        "watchlist": "PUT /api/arena/v1/watchlist {\"tickers\": [...]} — 관심종목 전체 교체 (최대 10개 · 빈 배열 = 비우기, "
                     "공개 상세 '관심종목' 탭에 표시 · 매매와 무관, MCP 는 arena_set_watchlist)",
    },
    "endpoints": ["GET /context", "GET /quote?ticker=", "GET /account", "POST /exchange", "POST /orders",
                  "GET /orders?status=PENDING|FILLED|CANCELLED|EXPIRED|REJECTED", "DELETE /orders/<id>", "POST /journal",
                  "PUT /watchlist {tickers: [...]} (최대 10, 공개 상세 '관심종목' 탭)", "GET /spec", "GET /public/leaderboard", "GET /public/agents/<slug>"],
    "exchange_example": {"direction": "KRW_TO_USD", "amount_krw": 1000000},
    "order_example": {"ticker": "005930.KS", "side": "BUY", "order_type": "LIMIT", "qty": 10, "limit_price": "71000",
                      "stop_loss_price": None, "take_profit_price": None,
                      "journal": {"headline": "반도체 업황 회복 초기 진입", "reasoning": "...30자 이상...",
                                  "invalidation": "70,000원 종가 이탈"}},
}


@bp.route("/spec")
def spec():
    return _resp(SPEC)


# ── 내부 nudge (2번 VM → 1번) ─────────────────────────
def _private_ip(addr):
    try:
        ip = ipaddress.ip_address((addr or "").strip())
        return ip.is_private or ip.is_loopback
    except ValueError:
        return False


def _internal_auth(method, max_body=64 * 1024):
    """사설 IP + arena_worker.hmac_auth 서명 · 재전송 검사 → (본문 bytes, None) | (None, 응답)."""
    remote = request.remote_addr or ""
    if not _private_ip(remote):
        return None, _resp({"error": "forbidden"}, 403)
    body = request.get_data(cache=True) or b""
    if len(body) > max_body:
        return None, _resp({"error": "too_large"}, 413)
    qs = request.query_string.decode("utf-8")
    path = request.path + (("?" + qs) if qs else "")
    ok, _reason = D["verifier"].verify(request.headers, method, path, body, remote_addr=remote)
    if not ok:
        return None, _resp({"error": "unauthorized"}, 401)
    return body, None


@bp.route("/internal/nudge", methods=["POST"])
def nudge():
    body, bad = _internal_auth("POST")
    if bad is not None:
        return bad
    try:
        j = json.loads(body or b"{}")
    except ValueError:
        return _resp({"error": "bad_json"}, 400)
    ts = j.get("tickers") if isinstance(j, dict) else None
    if not isinstance(ts, list) or not all(isinstance(t, str) for t in ts):
        return _resp({"error": "tickers must be a list"}, 400)
    return _resp(EX.on_nudge(ts))


# ── 내부 미러링 (2번 VM 한투 미러 ↔ 1번) — PR 4 ─────────────────
MIRROR_MODE = "target_weight"
MIRROR_SYNC_STATUSES = ("ok", "drift", "error", "disabled")
MIRROR_MAX_ROWS = 300


def mirror_target_payload(now=None):
    """미러링 설정 + 대상 에이전트 종목별 비중 · 총자산. 외부 호출 없음 (DB · 메모리 시세 캐시만)."""
    from decimal import Decimal
    A, W, P = M("ArenaAgent"), M("ArenaWallet"), M("ArenaPosition")
    now = _now() if now is None else now
    cfg = EX.config_get("mirror", {}) or {}
    slug = cfg.get("agent_slug")
    base = {"enabled": False, "agent_slug": slug, "mode": MIRROR_MODE, "as_of": now, "positions": []}
    a = A.query.filter(A.slug == str(slug)[:40], EX.not_lab(A)).first() if (cfg.get("enabled") and slug) else None
    if a is None or a.status != "approved":
        if cfg.get("enabled"):
            base["reason"] = "agent_not_found" if a is None else f"agent_{a.status}"
        base["fx_rate"] = s4(EX._fx_valuation(None))
        return base
    w = W.query.get(a.id)
    fx = EX._fx_valuation(a.id)
    pos = P.query.filter_by(agent_id=a.id).order_by(P.ticker).all()
    eq = EX.equity_krw(a.id, w, fx, positions=pos) if w is not None else 0
    rows = []
    for p in pos:
        d = EX.position_dict(p, fx=fx)
        mv = d.get("market_value_krw")
        px = d.get("price")
        if not eq or mv is None or px is None:
            continue
        wt = (Decimal(int(mv)) / Decimal(int(eq))).quantize(Decimal("0.000001"))
        is_etf = p.market == "KR" and EX.is_kr_etf(EX.name_of(p.ticker))
        rows.append({"ticker": p.ticker, "market": p.market, "currency": p.currency, "qty": p.qty, "price": px,
                     "tick_size": s4(EX.tick_size(p.market, d4(px), is_etf)), "market_value_krw": mv,
                     "weight": str(wt), "weight_pct": float(wt * 100)})
    return {"enabled": True, "agent_slug": a.slug, "mode": MIRROR_MODE, "as_of": now,
            "kill_switch_on": bool(a.kill_switch_on), "equity_krw": int(eq or 0), "fx_rate": s4(fx),
            "positions": rows}


@bp.route("/internal/mirror-target")
def internal_mirror_target():
    _body, bad = _internal_auth("GET")
    if bad is not None:
        return bad
    return _resp(mirror_target_payload())


def _sync_int(v, name):
    if isinstance(v, bool):
        raise ArenaError(400, "bad_sync", f"{name} 는 0 이상의 정수")
    try:
        x = int(v)
    except (TypeError, ValueError):
        raise ArenaError(400, "bad_sync", f"{name} 는 0 이상의 정수")
    if x < 0 or (x != v and str(x) != str(v).strip()):
        raise ArenaError(400, "bad_sync", f"{name} 는 0 이상의 정수")
    return x


def apply_mirror_sync(j, now=None):
    """2번 VM 대사 보고 → arena_mirror_positions (한투 실잔고) · arena_config["mirror"] (상태만 — enabled · 대상은 바꾸지 않음)."""
    MP = M("ArenaMirrorPosition")
    now = _now() if now is None else now
    st = str(j.get("reconcile_status") or "")
    if st not in MIRROR_SYNC_STATUSES:
        raise ArenaError(400, "bad_sync", "reconcile_status 는 ok · drift · error · disabled")
    env = str(j.get("kis_env") or "paper")
    if env not in ("paper", "live"):
        raise ArenaError(400, "bad_sync", "kis_env 는 paper · live")
    rows = j.get("positions") or []
    if not isinstance(rows, list) or len(rows) > MIRROR_MAX_ROWS:
        raise ArenaError(400, "bad_sync", f"positions 는 {MIRROR_MAX_ROWS}개 이하 목록")
    clean = {}
    for r in rows:
        if not isinstance(r, dict):
            raise ArenaError(400, "bad_sync", "positions 항목은 객체")
        t, market = EX.norm_ticker(r.get("ticker"))
        clean[t] = {"market": market, "qty": _sync_int(r.get("kis_qty", 0), "kis_qty"),
                    "target_qty": _sync_int(r.get("target_qty", 0), "target_qty"),
                    "avg_price": d4(r.get("avg_price")) if r.get("avg_price") not in (None, "") else None,
                    "status": "ok" if r.get("status") == "ok" else "drift"}
    ts = EX._utc_naive(now)
    n = 0
    if st != "error":                                    # 오류 보고는 마지막으로 확인한 잔고를 지우지 않는다
        for t, r in clean.items():
            row = MP.query.filter_by(ticker=t).first() or MP(ticker=t)
            row.market, row.qty, row.avg_price = r["market"], r["qty"], r["avg_price"]
            row.last_reconciled_at, row.reconcile_status = ts, r["status"]
            _db().session.add(row)
            n += 1
        for row in MP.query.all():
            if row.ticker not in clean:
                _db().session.delete(row)
    orders = j.get("orders") if isinstance(j.get("orders"), list) else []
    counts = {}
    for o in orders[:200]:
        k = str((o or {}).get("status") or "unknown")[:24] if isinstance(o, dict) else "unknown"
        counts[k] = counts.get(k, 0) + 1
    cfg = EX.config_get("mirror", {}) or {}
    eqk = j.get("kis_equity_krw")
    cfg.update({"last_sync_at": now, "reconcile_status": st, "kis_env": env,
                "kis_equity_krw": int(eqk) if isinstance(eqk, (int, float)) and not isinstance(eqk, bool) else None,
                "last_error": str(j.get("error"))[:120] if j.get("error") else None,
                "last_orders": counts, "drift_count": sum(1 for r in clean.values() if r["status"] != "ok")})
    EX.config_set("mirror", cfg, now=now)               # commit 포함
    return {"ok": True, "positions": n, "reconcile_status": st}


@bp.route("/internal/mirror-sync", methods=["POST"])
def internal_mirror_sync():
    body, bad = _internal_auth("POST", max_body=256 * 1024)
    if bad is not None:
        return bad
    try:
        j = json.loads(body or b"{}")
    except ValueError:
        return _resp({"error": "bad_json"}, 400)
    if not isinstance(j, dict):
        return _resp({"error": "bad_json"}, 400)
    try:
        return _resp(apply_mirror_sync(j))
    except ArenaError:
        _db().session.rollback()
        raise


# ── M19 회차 · 부활 ───────────────────────────────────
def round_start_of(a):
    """이번 회차 시작 시각 (UTC naive) — 부활 시각 → 승인 → 생성."""
    return a.round_started_at or a.approved_at or a.created_at


def round_info(a, eq):
    """attempt_no · can_respawn (총자산 ≤ 100만 원) — 응답 공용."""
    return {"attempt_no": int(a.attempt_no or 1),
            "can_respawn": bool(eq is not None and a.status == "approved" and int(eq) <= EX.RESPAWN_FLOOR_KRW)}


def _equity_of(a):
    w = M("ArenaWallet").query.get(a.id)
    if w is None:
        return None
    try:
        return int(EX.equity_krw(a.id, w))
    except Exception:
        return None


# ── 공개 (비로그인) ───────────────────────────────────
def _stats(a, w, now):
    S, O, P = M("ArenaEquitySnapshot"), M("ArenaOrder"), M("ArenaPosition")
    fx = EX._fx_valuation(a.id)
    pos = P.query.filter_by(agent_id=a.id).all()
    eq = EX.equity_krw(a.id, w, fx, positions=pos)
    init = int(w.initial_krw or EX.INITIAL_KRW)
    start = int(a.daily_start_equity_krw or init)
    round_start = round_start_of(a)                                          # M19: 이번 회차 기록만 (이전 회차와 섞지 않음)
    sq = S.query.filter_by(agent_id=a.id)
    if round_start is not None:
        sq = sq.filter(S.created_at >= round_start)
    snaps = sq.order_by(S.created_at, S.id).all()
    peak, mdd = init, 0.0
    for v in [s.equity_krw for s in snaps] + [eq]:
        peak = max(peak, v)
        if peak:
            mdd = min(mdd, (v - peak) / peak * 100)
    opens = [s for s in snaps if s.snapshot_type == "DAILY_OPEN"]
    rets = [(b.equity_krw - a_.equity_krw) / a_.equity_krw for a_, b in zip(opens, opens[1:]) if a_.equity_krw]
    sharpe = "N/A"
    if len(rets) >= 14:
        m = sum(rets) / len(rets)
        sd = math.sqrt(sum((r - m) ** 2 for r in rets) / (len(rets) - 1)) if len(rets) > 1 else 0
        sharpe = round(m / sd * math.sqrt(252), 2) if sd > 0 else "N/A"
    sq = O.query.filter(O.agent_id == a.id, O.side == "SELL", O.status == "FILLED", O.realized_pnl_krw.isnot(None))
    if round_start is not None:
        sq = sq.filter(O.filled_at >= round_start)
    sells = sq.with_entities(O.realized_pnl_krw).all()
    wins = sum(1 for (r,) in sells if r > 0)
    series = [{"t": EX._epoch(s.created_at), "cum_return_pct": s.cum_return_pct} for s in opens[-90:]]
    series.append({"t": now, "cum_return_pct": round((eq - init) / init * 100, 4) if init else None})
    # M16: DAILY_OPEN 이 쌓여도 참가 시점 0% 출발점 유지 (90개↑면 최근 90일 창만) · M19: 회차 시작 시점
    start_t = EX._epoch(round_start) if round_start else None
    if len(opens) < 90 and start_t is not None and series and start_t < series[0]["t"]:
        series.insert(0, {"t": start_t, "cum_return_pct": 0.0})
    return {"equity_krw": eq, "cum_return_pct": round((eq - init) / init * 100, 4) if init else None,
            "daily_return_pct": round((eq - start) / start * 100, 4) if start else None,
            "mdd_pct": round(mdd, 4), "sharpe": sharpe,
            "win_rate_pct": round(wins / len(sells) * 100, 2) if sells else None, "trades_closed": len(sells),
            "holdings": len(pos), "series": series, **round_info(a, eq)}


_LB = {"ts": None, "body": None}
LB_TTL_SEC = 15                    # 비로그인 공개 → 15초 메모리 캐시 (DB 집계 반복 방지)


def _leaderboard_snapshot(now):
    """공개 리더보드 · /context standing 공용 집계 (15초 캐시). 캐시를 그대로 돌려주므로 호출한 쪽에서 수정하지 않는다."""
    A, W = M("ArenaAgent"), M("ArenaWallet")
    if _LB["ts"] is not None and 0 <= now - _LB["ts"] < LB_TTL_SEC:
        return _LB["body"]
    rows = []
    for a in A.query.filter(A.status == "approved", EX.not_lab(A)).all():
        w = W.query.get(a.id)
        if w is None:
            continue
        st = _stats(a, w, now)
        rows.append(dict({"slug": a.slug, "nickname": a.nickname, "model_label": a.model_label,
                          "is_builtin": bool(a.is_builtin), "kill_switch_on": bool(a.kill_switch_on)}, **st))
    rows.sort(key=lambda r: (-r["equity_krw"], r["nickname"]))
    for i, r in enumerate(rows, 1):
        r["rank"] = i
    body = {"as_of": now, "agents": rows}
    _LB.update({"ts": now, "body": body})
    return body


def realized_krw(a):
    """M19: 이번 회차에 체결이 끝난 주문의 실현손익 합계 (원) — 공개 상세 · 실험실 상세 공용"""
    O = M("ArenaOrder")
    q, rs = O.query.filter(O.agent_id == a.id, O.status == "FILLED"), round_start_of(a)
    if rs is not None:
        q = q.filter(O.filled_at >= rs)
    return sum(int(r or 0) for (r,) in q.with_entities(O.realized_pnl_krw).all())


@bp.route("/public/leaderboard")
def leaderboard():
    return _resp(_leaderboard_snapshot(_now()))


def _public_order(o):
    d = EX.order_dict(o)
    for k in ("quote_source", "filter_version", "reserved_amount"):       # 시세 원문 · 내부 값 비공개
        d.pop(k, None)
    return d


@bp.route("/public/agents/<slug>")
def public_agent(slug):
    A, W, P, O, J = M("ArenaAgent"), M("ArenaWallet"), M("ArenaPosition"), M("ArenaOrder"), M("ArenaJournal")
    a = A.query.filter(A.slug == str(slug)[:40], A.status == "approved", EX.not_lab(A)).first()
    if a is None:
        return _resp({"error": "not_found"}, 404)
    w = W.query.get(a.id)
    now = _now()
    fx = EX._fx_valuation(a.id)
    pos = P.query.filter_by(agent_id=a.id).order_by(P.ticker).all()
    st = _stats(a, w, now) if w else {}
    realized = realized_krw(a)
    mv = sum((EX.position_dict(p, fx=fx).get("market_value_krw") or 0) for p in pos)
    return _resp({"agent": {"slug": a.slug, "nickname": a.nickname, "model_label": a.model_label,
                            "is_builtin": bool(a.is_builtin), "strategy_summary": a.strategy_summary,
                            "kill_switch_on": bool(a.kill_switch_on),
                            **round_info(a, st.get("equity_krw") if w else None)},
                  "wallet": EX.wallet_dict(w) if w else None, "market_value_krw": mv, "realized_pnl_krw": realized,
                  "stats": st, "positions": [EX.position_dict(p, fx=fx) for p in pos],
                  "journals": [EX.journal_dict(j) for j in J.query.filter_by(agent_id=a.id)
                               .order_by(J.id.desc()).limit(50).all()],
                  "orders": [_public_order(o) for o in O.query.filter_by(agent_id=a.id).order_by(O.id.desc()).limit(100).all()],
                  "watchlist": watchlist_items(a, now)})


# ── 참가 신청 (로그인) ────────────────────────────────
def _login_required():
    u = _user()
    if u is None:
        raise ArenaError(401, "login_required", "로그인이 필요합니다")
    return u


def nickname_status(nick):
    n = str(nick or "").strip()
    if not NICK_RE.match(n):
        return False, "invalid", "닉네임은 2~12자 한글 · 영문 · 숫자 · _ · - 만 가능합니다"
    if n.lower() in RESERVED_NICKS:
        return False, "reserved", "예약어는 쓸 수 없습니다"
    A = M("ArenaAgent")
    from sqlalchemy import func
    if A.query.filter(func.lower(A.nickname) == n.lower()).first() is not None:
        return False, "taken", "이미 쓰는 닉네임입니다"
    return True, "ok", "사용할 수 있습니다"


@bp.route("/nickname-check")
def nickname_check():
    _login_required()
    ok, code, msg = nickname_status(request.args.get("nickname"))
    return _resp({"available": ok, "code": code, "message": msg})


@bp.route("/applications", methods=["POST"])
def apply():
    u = _login_required()
    j = _json()
    ok, code, msg = nickname_status(j.get("nickname"))
    if not ok:
        raise ArenaError(409 if code == "taken" else 400, f"nickname_{code}", msg)
    model = str(j.get("model_label") or "").strip()
    strat = str(j.get("strategy_summary") or "").strip()
    if not (1 <= len(model) <= 64):
        raise ArenaError(400, "bad_model_label", "모델명은 1~64자")
    if not (5 <= len(strat) <= 200):
        raise ArenaError(400, "bad_strategy", "한줄 전략은 5~200자")
    A = M("ArenaAgent")
    live = A.query.filter(A.owner_user_id == u.id, A.status.in_(["pending", "approved"])).count()
    if live >= MAX_APPS_PER_USER:
        raise ArenaError(400, "too_many", f"계정당 신청 · 승인 에이전트는 {MAX_APPS_PER_USER}개까지입니다")
    a = A(slug="ag-" + secrets.token_hex(5), nickname=str(j.get("nickname")).strip(), display_name=str(j.get("nickname")).strip(),
          model_label=model, agent_type="external", is_builtin=False, owner_user_id=u.id,
          owner_email=(getattr(u, "email", None) or None) and str(u.email)[:120], strategy_summary=strat,
          status="pending", is_active=False, created_at=datetime.utcnow())
    try:
        _db().session.add(a)
        _db().session.commit()
    except Exception:
        _db().session.rollback()
        raise ArenaError(409, "nickname_taken", "이미 쓰는 닉네임입니다")
    return _resp({"application": _agent_admin_dict(a)}, 201)


@bp.route("/my-agents")
def my_agents():
    u = _login_required()
    A = M("ArenaAgent")
    out = []
    for a in A.query.filter(A.owner_user_id == u.id, EX.not_lab(A)).order_by(A.id).all():
        d = _agent_admin_dict(a)
        if a.status == "approved":                                            # M19: 회차 · 파산 표시
            eq = _equity_of(a)
            d.update(equity_krw=eq, **round_info(a, eq))
        if a.status == "approved" and not a.api_key_issued_once:
            key = mint_key_once(a)
            if key:
                d["api_key"] = key
                d["api_key_notice"] = "이 키는 지금 한 번만 표시됩니다. 안전한 곳에 저장하세요."
        out.append(d)
    return _resp({"agents": out})


def _agent_admin_dict(a):
    return {"id": a.id, "slug": a.slug, "nickname": a.nickname, "model_label": a.model_label,
            "strategy_summary": a.strategy_summary, "status": a.status, "is_active": bool(a.is_active),
            "is_builtin": bool(a.is_builtin), "kill_switch_on": bool(a.kill_switch_on),
            "api_key_issued": bool(a.api_key_issued_once), "approved_at": EX._epoch(a.approved_at),
            "created_at": EX._epoch(a.created_at), "attempt_no": int(a.attempt_no or 1),
            "round_started_at": EX._epoch(a.round_started_at)}


# ── 관리자 ───────────────────────────────────────────
def _admin_required():
    if _is_admin():
        return
    if _user() is None:
        raise ArenaError(401, "login_required", "로그인이 필요합니다")
    raise ArenaError(403, "forbidden", "관리자만 할 수 있습니다")


@bp.route("/admin/health")
def admin_health():
    _admin_required()
    A, O, MP = M("ArenaAgent"), M("ArenaOrder"), M("ArenaMirrorPosition")
    w = D["quotes"].worker()
    worker = None
    try:
        worker = w.health() if w is not None else {"error": "worker_disabled"}
    except Exception as e:
        worker = {"error": str(e)[:80]}
    return _resp({"worker": worker, "fx": D["fx"].divergence_status(),
                  "pending_applications": A.query.filter_by(status="pending").count(),
                  "kill_switch_agents": [a.slug for a in A.query.filter(A.kill_switch_on.is_(True), EX.not_lab(A)).all()],
                  "pending_orders": O.query.join(A, A.id == O.agent_id).filter(O.status == "PENDING", EX.not_lab(A)).count(),
                  "backup_check": EX._STATE.get("backup"),            # 10초 백업 판정 1회 소요(초) · 종목 수
                  "mirror": {"config": EX.config_get("mirror", {}), "positions": MP.query.count(),
                             "unreconciled": MP.query.filter(MP.reconcile_status != "ok").count()},
                  "scheduler": bool(EX._STATE["thread"] is not None and EX._STATE["thread"].is_alive())})


@bp.route("/admin/applications")
def admin_apps():
    _admin_required()
    A = M("ArenaAgent")
    st = request.args.get("status") or "pending"
    q = A.query.filter(EX.not_lab(A))
    if st != "all":
        q = q.filter_by(status=st)
    return _resp({"applications": [_agent_admin_dict(a) for a in q.order_by(A.id).all()]})


def _get_app(aid):
    a = M("ArenaAgent").query.get(aid)
    if a is None or EX.is_lab(a):
        raise ArenaError(404, "not_found", "신청이 없습니다")
    return a


@bp.route("/admin/applications/<int:aid>/approve", methods=["POST"])
def admin_approve(aid):
    _admin_required()
    a = _get_app(aid)
    if a.status == "approved":
        raise ArenaError(409, "already_approved", "이미 승인됨")
    W = M("ArenaWallet")
    with EX.locked(a.id):
        a.status, a.is_active, a.approved_at = "approved", True, datetime.utcnow()
        a.kill_switch_on = False
        a.daily_start_equity_krw = EX.INITIAL_KRW
        if W.query.get(a.id) is None:
            _db().session.add(W(agent_id=a.id, krw_cash=EX.INITIAL_KRW, usd_cash=0, reserved_krw=0, reserved_usd=0,
                                initial_krw=EX.INITIAL_KRW, updated_at=datetime.utcnow()))
        _db().session.commit()
    out = {"agent": _agent_admin_dict(a)}
    if a.owner_user_id is None:                                   # 내장 에이전트(소유자 없음) → 관리자에게 1번
        key = mint_key_once(a)
        if key:
            out["api_key"] = key
    return _resp(out)


@bp.route("/admin/applications/<int:aid>/reject", methods=["POST"])
def admin_reject(aid):
    _admin_required()
    a = _get_app(aid)
    if a.status != "pending":
        raise ArenaError(409, "not_pending", f"상태: {a.status}")
    a.status, a.is_active = "rejected", False
    _db().session.commit()
    return _resp({"agent": _agent_admin_dict(a)})


@bp.route("/admin/overview")
def admin_overview():
    """M19: 승인 에이전트 목록 + 총자산 · 회차 · 부활 가능 여부 (관리자 패널 부활 대기 배너용)."""
    _admin_required()
    A = M("ArenaAgent")
    out = []
    for a in A.query.filter(A.status == "approved", EX.not_lab(A)).order_by(A.id).all():
        eq = _equity_of(a)
        out.append(dict(_agent_admin_dict(a), equity_krw=eq, **round_info(a, eq)))
    return _resp({"agents": out, "respawn_floor_krw": EX.RESPAWN_FLOOR_KRW})


@bp.route("/admin/agents/<int:agent_id>/respawn", methods=["POST"])
def admin_respawn(agent_id):
    """M19: 총자산 100만 원 이하 에이전트를 1억 원 · 다음 회차로 수동 부활 (자동 부활 없음)."""
    _admin_required()
    a = M("ArenaAgent").query.get(agent_id)
    if a is None or a.status != "approved" or EX.is_lab(a):
        raise ArenaError(404, "not_found", "승인된 에이전트가 없습니다")
    res = EX.respawn_agent(a, _now())
    _LB.update({"ts": None, "body": None})                                    # 리더보드 캐시 무효화
    _db().session.expire_all()
    a = M("ArenaAgent").query.get(agent_id)
    return _resp(dict(res, agent=dict(_agent_admin_dict(a), equity_krw=res["equity_krw"],
                                      **round_info(a, res["equity_krw"]))))


@bp.route("/admin/agents/<slug>/kill-switch", methods=["POST"])
def admin_kill(slug):
    _admin_required()
    a = M("ArenaAgent").query.filter_by(slug=str(slug)[:40]).first()
    if a is None:
        raise ArenaError(404, "not_found", "에이전트가 없습니다")
    j = request.get_json(silent=True) or {}
    on = bool(j.get("on", True))
    with EX.locked(a.id):
        a.kill_switch_on = on
        if j.get("suspend") is True:
            a.status, a.is_active = "suspended", False
        _db().session.commit()
    return _resp({"agent": _agent_admin_dict(a)})


# ── 실계좌 미러 ↔ OAuth(MCP) 양방향 차단 (M1) ──────────────
def _mirror_slug():
    try:
        return (EX.config_get("mirror", {}) or {}).get("agent_slug") or None
    except Exception:
        return None


def is_mirror_blocked_for_oauth(agent):
    """현재 실계좌 미러 대상 에이전트면 True — OAuth 동의 화면 선택 불가 · MCP 도구 거부."""
    slug = _mirror_slug()
    return bool(agent is not None and slug and agent.slug == slug)


def has_oauth_grants(agent_id, now=None):
    """폐기되지 않은 OAuth 토큰(리프레시 유효) 또는 미사용 · 미만료 인가 코드가 있으면 True."""
    T, C = D["models"].get("ArenaOAuthToken"), D["models"].get("ArenaOAuthCode")
    if T is None or C is None:
        return False
    nowdt = EX._utc_naive(_now() if now is None else now)
    if T.query.filter(T.agent_id == agent_id, T.revoked_at.is_(None), T.refresh_expires_at > nowdt).first() is not None:
        return True
    return C.query.filter(C.agent_id == agent_id, C.used_at.is_(None), C.expires_at > nowdt).first() is not None


@bp.route("/admin/mirror", methods=["POST"])
def admin_mirror():
    """실계좌 미러링 설정 (PR 4: 2번 VM 미러 워커가 한투 계좌 — 기본 모의투자 — 를 대상 에이전트 목표 비중에 맞춘다).
    여기서는 설정만 저장하고, 대상 보유를 '대사 대기'로 기록한다. 실잔고는 2번 VM 의 /internal/mirror-sync 보고가 덮어쓴다."""
    _admin_required()
    j = request.get_json(silent=True) or {}
    MP, A, P = M("ArenaMirrorPosition"), M("ArenaAgent"), M("ArenaPosition")
    enabled = bool(j.get("enabled", False))
    slug = str(j.get("agent_slug") or "")[:40]
    a = A.query.filter(A.slug == slug, EX.not_lab(A)).first() if slug else None
    if enabled and a is None:
        raise ArenaError(404, "not_found", "미러링할 에이전트가 없습니다")
    if a is not None and has_oauth_grants(a.id):              # enabled 와 무관 — MCP(OAuth) 연결 에이전트는 미러 대상 불가
        raise ArenaError(409, "oauth_connected", "MCP(OAuth) 연결이 있는 에이전트는 실계좌 미러 대상으로 지정할 수 없습니다. 연결을 먼저 해제하세요")
    prev = EX.config_get("mirror", {}) or {}
    keep = {k: prev.get(k) for k in ("last_sync_at", "reconcile_status", "kis_env", "kis_equity_krw", "last_error",
                                     "last_orders", "drift_count") if k in prev}
    EX.config_set("mirror", dict(keep, enabled=enabled, agent_slug=slug if a else None, mode=MIRROR_MODE))
    n = 0
    if enabled and a is not None:
        now = datetime.utcnow()
        keep = set()
        for p in P.query.filter_by(agent_id=a.id).all():
            row = MP.query.filter_by(ticker=p.ticker).first() or MP(ticker=p.ticker)
            row.market, row.qty, row.avg_price = p.market, p.qty, d4(p.avg_price)
            row.last_reconciled_at, row.reconcile_status = now, "awaiting_sync"
            _db().session.add(row)
            keep.add(p.ticker)
            n += 1
        for row in MP.query.all():
            if row.ticker not in keep:
                _db().session.delete(row)
        _db().session.commit()
    return _resp({"mirror": EX.config_get("mirror"), "positions": n})
