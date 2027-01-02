"""AI 아레나 M1 — OAuth 2.1 인가 서버 (CIMD + DCR) · Remote MCP 보호 리소스 메타데이터.

· 외부 OAuth 프레임워크 없이 Flask + 표준 라이브러리 + requests 만 사용 (1GB VM).
· 기준 주소는 환경변수 BASE_URL 만 (request.host 로 만들지 않음). 운영인데 BASE_URL 이 비었거나 https 가 아니면 503.
· 인가 코드 · 액세스 · 리프레시 토큰은 SHA-256 hex 만 저장, 비교는 hmac.compare_digest. 원문은 로그에 남기지 않는다.
· 공개 클라이언트만 (token_endpoint_auth_method = none, client_secret 미발급) · PKCE S256 필수 · resource 고정.
· 의존성은 init(deps) 로 주입 (from app import 금지): db · models · current_user · is_production · clock · (선택) resolve · http_get.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import socket
import threading
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode, urlparse

from flask import Blueprint, jsonify, redirect, render_template, request, session

log = logging.getLogger("arena.oauth")

bp = Blueprint("arena_oauth", __name__)
D = {}

SCOPES = ("arena.read", "arena.trade")
DEFAULT_REDIRECTS = ("https://claude.ai/api/mcp/auth_callback",
                     "https://chatgpt.com/connector_platform_oauth_redirect")
# 공식 호스트 + 경로 접두어 (뒤에 식별자가 붙는 콜백 — Google Gemini). 임의 도메인은 허용하지 않음.
DEFAULT_REDIRECT_PREFIXES = tuple(f"https://{h}.googleusercontent.com/{p}/"
                                  for h in ("oauth-redirect", "oauth-redirect-sandbox", "oauth-redirect-test")
                                  for p in ("r", "a"))
DCR_MAX_REDIRECTS = 10                  # Gemini 는 릴레이 3호스트 × /r/ · /a/ 조합 6개를 한 번에 등록
LOOPBACK_HOSTS = ("localhost", "127.0.0.1")
CODE_TTL = 300
ACCESS_TTL = 3600
REFRESH_TTL = 30 * 86400
REFRESH_MAX_AGE = 90 * 86400            # 비회전 클라이언트(Gemini) 연결 1개의 절대 수명 — 계열 최초 발급부터
GRACE_SEC = 10
LAST_USED_EVERY = 300
MAX_ACTIVE_PER_USER = 10
DCR_PER_MIN = 10
DCR_GC_AGE = 86400
DCR_GC_BATCH = 50
CIMD_TIMEOUT = 3
CIMD_MAX_BYTES = 64 * 1024
CIMD_CACHE_SEC = 600
VERIFIER_RE = re.compile(r"^[A-Za-z0-9\-._~]{43,128}$")
CHALLENGE_RE = re.compile(r"^[A-Za-z0-9\-_]{43,128}$")

_DCR_RATE = {}
_DCR_LOCK = threading.Lock()
_CIMD = {}                       # client_id → (ts, client dict)
_CIMD_LOCK = threading.Lock()


def init(deps):
    D.update(deps)


def M(n):
    return D["models"][n]


def _db():
    return D["db"]


def _now():
    return (D.get("clock") or time.time)()


def _dt(ts=None):
    return datetime.fromtimestamp(_now() if ts is None else ts, timezone.utc).replace(tzinfo=None)


def _epoch(dt):
    return dt.replace(tzinfo=timezone.utc).timestamp() if dt else None


def _is_prod():
    v = D.get("is_production")
    return bool(v() if callable(v) else v)


def _user():
    fn = D.get("current_user")
    u = fn() if callable(fn) else None
    return u if (u is not None and getattr(u, "is_authenticated", False)) else None


def sha(x):
    return hashlib.sha256(str(x).encode("utf-8")).hexdigest()


# ── 기준 주소 ─────────────────────────────────────────
def base_url():
    """운영: BASE_URL 이 https:// 로 시작해야 함 (아니면 None → 503). 로컬 · 테스트: 비면 http://127.0.0.1:5000."""
    b = os.environ.get("BASE_URL", "").strip().rstrip("/")
    if _is_prod():
        return b if b.startswith("https://") else None
    return b or "http://127.0.0.1:5000"


def resource_url():
    b = base_url()
    return f"{b}/mcp/arena" if b else None


def prm_url():
    b = base_url()
    return f"{b}/.well-known/oauth-protected-resource/mcp/arena" if b else None


def unavailable():
    r = jsonify({"error": "temporarily_unavailable", "error_description": "BASE_URL(https) 설정이 필요합니다"})
    r.status_code = 503
    r.headers["Cache-Control"] = "no-store"
    return r


@bp.before_request
def _guard_base():
    path = request.path or ""
    if (path.startswith("/.well-known/") or path.startswith("/oauth/")) and base_url() is None:
        return unavailable()
    return None


def _json(body, status=200, extra_headers=None):
    r = jsonify(body)
    r.status_code = status
    r.headers["Cache-Control"] = "no-store"
    r.headers["Pragma"] = "no-cache"
    for k, v in (extra_headers or {}).items():
        r.headers[k] = v
    return r


def _oauth_err(code, desc, status=400):
    return _json({"error": code, "error_description": desc}, status)


# ── 메타데이터 ────────────────────────────────────────
def prm_doc():
    return {"resource": resource_url(), "authorization_servers": [base_url()], "scopes_supported": list(SCOPES),
            "bearer_methods_supported": ["header"]}


@bp.route("/.well-known/oauth-protected-resource")
@bp.route("/.well-known/oauth-protected-resource/mcp/arena")
def well_known_prm():
    return _json(prm_doc())


@bp.route("/.well-known/oauth-authorization-server")
def well_known_as():
    b = base_url()
    return _json({"issuer": b, "authorization_endpoint": f"{b}/oauth/authorize", "token_endpoint": f"{b}/oauth/token",
                  "registration_endpoint": f"{b}/oauth/register", "revocation_endpoint": f"{b}/oauth/revoke",
                  "response_types_supported": ["code"],
                  "grant_types_supported": ["authorization_code", "refresh_token"],
                  "code_challenge_methods_supported": ["S256"], "token_endpoint_auth_methods_supported": ["none"],
                  "scopes_supported": list(SCOPES), "authorization_response_iss_parameter_supported": True,
                  "client_id_metadata_document_supported": True})


# ── Redirect URI 허용 목록 (CIMD · DCR 공통) ─────────────────
def allowed_exact():
    extra = [u.strip() for u in os.environ.get("ARENA_OAUTH_EXTRA_REDIRECT_URIS", "").split(",") if u.strip()]
    return set(DEFAULT_REDIRECTS) | set(extra)


def _parse_uri(u):
    if not isinstance(u, str) or not u or len(u) > 512 or any(ord(c) < 0x21 for c in u) or "\\" in u:
        return None
    try:
        p = urlparse(u)
        _ = p.port                          # 잘못된 포트면 ValueError
    except Exception:
        return None
    if p.fragment or p.username or p.password or not p.hostname:
        return None
    return p


def _is_loopback(p):
    return p is not None and p.scheme == "http" and (p.hostname or "").lower() in LOOPBACK_HOSTS


def _is_allowed_prefix(u, p):
    """공식 접두어 + 비어 있지 않은 식별자. https · 포트 없음 · 쿼리 없음 · 경로에 '..'(인코딩 포함) 없음."""
    if p is None or p.scheme != "https" or p.port is not None or p.query:
        return False
    path = p.path or ""
    if ".." in path or "%2e" in path.lower():
        return False
    return any(u.startswith(pref) and len(u) > len(pref) for pref in DEFAULT_REDIRECT_PREFIXES)


def uri_allowed(u):
    """등록 단계 허용: 허용 목록 정확 일치 · 공식 접두어(Gemini) · http://localhost · http://127.0.0.1 (포트 무관)."""
    p = _parse_uri(u)
    if p is None:
        return False
    return u in allowed_exact() or _is_allowed_prefix(u, p) or _is_loopback(p)


def uri_matches(u, registered):
    """인가 요청 redirect_uri ↔ 클라이언트 등록 URI: 정확 일치, 루프백은 같은 호스트 · 경로 · 쿼리면 포트 무관."""
    p = _parse_uri(u)
    if p is None or not uri_allowed(u):
        return False
    for r in registered or []:
        if u == r:
            return True
        rp = _parse_uri(r)
        if _is_loopback(p) and _is_loopback(rp) and p.hostname.lower() == rp.hostname.lower() \
                and (p.path or "/") == (rp.path or "/") and p.query == rp.query:
            return True
    return False


# ── CIMD (Client ID Metadata Document) ───────────────────
class ClientError(Exception):
    pass


def _resolve(host, port):
    fn = D.get("resolve")
    if callable(fn):
        return fn(host, port)
    return [ai[4][0] for ai in socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)]


def _public_ip(a):
    try:
        ip = ipaddress.ip_address(str(a).split("%")[0])
    except ValueError:
        return False
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    return ip.is_global and not (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast
                                 or ip.is_reserved or ip.is_unspecified)


def _http_get(url):
    fn = D.get("http_get")
    if callable(fn):
        return fn(url)
    import requests
    r = requests.get(url, timeout=CIMD_TIMEOUT, allow_redirects=False, stream=True,
                     headers={"Accept": "application/json", "User-Agent": "arena-oauth/1"})
    try:
        if r.status_code != 200:
            return r.status_code, r.headers.get("Content-Type", ""), b""
        buf = b""
        for chunk in r.iter_content(8192):
            buf += chunk
            if len(buf) > CIMD_MAX_BYTES:
                raise ClientError("cimd_too_large")
        return r.status_code, r.headers.get("Content-Type", ""), buf
    finally:
        r.close()


def fetch_cimd(client_id):
    """https client_id URL 의 메타데이터 문서를 받아 검증. → {client_id, client_name, client_host, redirect_uris}"""
    p = _parse_uri(client_id)
    if p is None or p.scheme != "https" or not p.path or p.path == "/" or p.query:
        raise ClientError("CIMD client_id 는 경로가 있는 https URL 이어야 합니다")
    port = p.port or 443
    try:
        addrs = _resolve(p.hostname, port)
    except Exception:
        raise ClientError("클라이언트 주소를 확인할 수 없습니다")
    if not addrs or not all(_public_ip(a) for a in addrs):
        raise ClientError("사설 · 루프백 주소의 클라이언트 문서는 받을 수 없습니다")
    try:
        status, ctype, raw = _http_get(client_id)
    except ClientError:
        raise
    except Exception:
        raise ClientError("클라이언트 문서를 받지 못했습니다")
    if status != 200:
        raise ClientError("클라이언트 문서 응답이 200 이 아닙니다")
    if str(ctype or "").split(";")[0].strip().lower() != "application/json":
        raise ClientError("클라이언트 문서가 application/json 이 아닙니다")
    if len(raw or b"") > CIMD_MAX_BYTES:
        raise ClientError("클라이언트 문서가 너무 큽니다")
    try:
        doc = json.loads(raw.decode("utf-8"))
    except Exception:
        raise ClientError("클라이언트 문서 JSON 을 읽지 못했습니다")
    if not isinstance(doc, dict) or doc.get("client_id") != client_id:
        raise ClientError("문서의 client_id 가 요청 주소와 다릅니다")
    uris = doc.get("redirect_uris")
    if not isinstance(uris, list):
        raise ClientError("redirect_uris 가 없습니다")
    ok = [u for u in uris if isinstance(u, str) and uri_allowed(u)]
    if not ok:
        raise ClientError("허용되지 않은 redirect_uri 입니다")
    name = str(doc.get("client_name") or p.hostname)[:120]
    return {"client_id": client_id, "client_name": name, "client_host": p.hostname.lower(),
            "client_type": "cimd", "redirect_uris": ok}


def _upsert_client(c):
    C = M("ArenaOAuthClient")
    row = C.query.filter_by(client_id=c["client_id"]).first()
    if row is None:
        row = C(client_id=c["client_id"], client_type=c["client_type"], created_at=_dt())
        _db().session.add(row)
    row.client_name, row.client_host = c["client_name"], c["client_host"]
    row.redirect_uris_json = json.dumps(c["redirect_uris"])
    return row


def load_client(client_id):
    """→ client dict (client_type cimd | dcr). 실패는 ClientError (리다이렉트하지 않음)."""
    if not isinstance(client_id, str) or not client_id or len(client_id) > 512:
        raise ClientError("client_id 가 없습니다")
    if client_id.startswith("https://"):
        now = _now()
        with _CIMD_LOCK:
            hit = _CIMD.get(client_id)
        if hit and now - hit[0] < CIMD_CACHE_SEC:
            return dict(hit[1])
        c = fetch_cimd(client_id)
        with _CIMD_LOCK:
            _CIMD[client_id] = (now, c)
        return dict(c)
    row = M("ArenaOAuthClient").query.filter_by(client_id=client_id, client_type="dcr").first()
    if row is None:
        raise ClientError("등록되지 않은 client_id 입니다")
    try:
        uris = json.loads(row.redirect_uris_json or "[]")
    except Exception:
        uris = []
    return {"client_id": row.client_id, "client_name": row.client_name or "MCP client", "client_host": row.client_host,
            "client_type": "dcr", "redirect_uris": uris}


# ── DCR ─────────────────────────────────────────────
def _client_ip():
    return request.remote_addr or "?"


def _dcr_rate(now):
    ip = _client_ip()
    with _DCR_LOCK:
        if len(_DCR_RATE) > 5000:
            for k in [k for k, dq in _DCR_RATE.items() if not dq or now - dq[-1] >= 60]:
                _DCR_RATE.pop(k, None)
        dq = _DCR_RATE.setdefault(ip, deque())
        while dq and now - dq[0] >= 60:
            dq.popleft()
        if len(dq) >= DCR_PER_MIN:
            return int(60 - (now - dq[0])) + 1
        dq.append(now)
    return None


def gc_dcr_clients(now=None):
    """24시간 넘게 쓰이지 않은 DCR 클라이언트 중 미만료 코드 · 토큰 행이 없는 것만 최대 50개 삭제 (CIMD 는 대상 아님)."""
    C, Co, T = M("ArenaOAuthClient"), M("ArenaOAuthCode"), M("ArenaOAuthToken")
    nowdt = _dt(now)
    cut = nowdt - timedelta(seconds=DCR_GC_AGE)
    rows = C.query.filter(C.client_type == "dcr", C.created_at < cut,
                          (C.last_used_at.is_(None)) | (C.last_used_at < cut)).order_by(C.id).limit(DCR_GC_BATCH * 4).all()
    n = 0
    for r in rows:
        if n >= DCR_GC_BATCH:
            break
        if Co.query.filter(Co.client_id == r.client_id, Co.expires_at > nowdt).first() is not None:
            continue
        if T.query.filter(T.client_id == r.client_id).first() is not None:
            continue
        _db().session.delete(r)
        n += 1
    if n:
        _db().session.commit()
    return n


def _uri_summary(u):
    """로그용 요약: scheme://host/첫경로/ 만 (식별자 · 쿼리 · 조각 · userinfo 제외, 허용 문자만)."""
    if not isinstance(u, str):
        return "<non-str>"
    try:
        p = urlparse(u[:512])
        host = p.hostname or ""
    except Exception:
        return "<unparsable>"
    clean = lambda x, n: re.sub(r"[^A-Za-z0-9._-]", "?", x)[:n]
    seg = (p.path or "/").lstrip("/").split("/", 1)[0]
    return f"{clean(p.scheme, 10)}://{clean(host, 80)}/" + (f"{clean(seg, 24)}/" if seg else "")


def _log_dcr_reject(code, uris):
    try:
        n = len(uris) if isinstance(uris, list) else None
        summ = [_uri_summary(u) for u in uris[:10]] if isinstance(uris, list) else [type(uris).__name__]
        log.warning("[arena-oauth] DCR 거부 code=%s count=%s uris=%s", code, n, summ)
    except Exception:
        pass


@bp.route("/oauth/register", methods=["POST"])
def register():
    now = _now()
    wait = _dcr_rate(now)
    if wait:
        r = _oauth_err("rate_limited", "등록 요청이 너무 많습니다", 429)
        r.headers["Retry-After"] = str(wait)
        return r
    try:
        gc_dcr_clients(now)
    except Exception:
        _db().session.rollback()
    j = request.get_json(silent=True)
    if not isinstance(j, dict):
        _log_dcr_reject("invalid_client_metadata", None)
        return _oauth_err("invalid_client_metadata", "JSON 객체 본문이 필요합니다")
    uris = j.get("redirect_uris")
    if not isinstance(uris, list) or not uris or len(uris) > DCR_MAX_REDIRECTS or not all(uri_allowed(u) for u in uris):
        _log_dcr_reject("invalid_redirect_uri", uris)
        return _oauth_err("invalid_redirect_uri", "허용되지 않은 redirect_uri 입니다")
    gts = j.get("grant_types") or ["authorization_code", "refresh_token"]
    if not isinstance(gts, list) or any(g not in ("authorization_code", "refresh_token") for g in gts):
        _log_dcr_reject("invalid_client_metadata", uris)
        return _oauth_err("invalid_client_metadata", "grant_types 는 authorization_code · refresh_token 만")
    name = re.sub(r"[\x00-\x1f]", "", str(j.get("client_name") or "MCP client"))[:120] or "MCP client"
    cid = "dcr_" + secrets.token_urlsafe(24)
    C = M("ArenaOAuthClient")
    _db().session.add(C(client_id=cid, client_name=name, client_type="dcr", client_host=None,
                        redirect_uris_json=json.dumps(uris), created_at=_dt(now)))
    _db().session.commit()
    return _json({"client_id": cid, "client_name": name, "redirect_uris": uris, "client_id_issued_at": int(now),
                  "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
                  "token_endpoint_auth_method": "none"}, 201)


# ── 동의 화면 ────────────────────────────────────────
def _render(mode, status=200, **ctx):
    html = render_template("arena_oauth_consent.html", mode=mode, **ctx)
    return html, status, {"Cache-Control": "no-store", "X-Frame-Options": "DENY",
                          "Content-Security-Policy": "frame-ancestors 'none'"}


def _err_page(msg, status=400):
    return _render("error", status, message=msg)


def _redirect_with(uri, params):
    params = {k: v for k, v in params.items() if v is not None}
    params["iss"] = base_url()
    sep = "&" if urlparse(uri).query else "?"
    return redirect(uri + sep + urlencode(params), code=302)


def _scope_of(raw):
    want = [s for s in str(raw or "").split() if s]
    if not want:
        return " ".join(SCOPES)
    if any(s not in SCOPES for s in want):
        return None
    return " ".join(s for s in SCOPES if s in want)


def _validate_request(args):
    """→ (client, req dict, error_response|None). client · redirect_uri 실패는 리다이렉트 없이 오류 화면."""
    try:
        client = load_client(args.get("client_id"))
    except ClientError as e:
        return None, None, _err_page(f"클라이언트를 확인할 수 없습니다: {e}")
    ru = args.get("redirect_uri")
    if not ru or not uri_matches(ru, client["redirect_uris"]):
        return None, None, _err_page("허용되지 않은 redirect_uri 입니다. 연결을 중단했습니다.")
    state = args.get("state")
    base = {"state": state}
    if args.get("response_type") != "code":
        return client, None, _redirect_with(ru, dict(base, error="unsupported_response_type"))
    ch = args.get("code_challenge") or ""
    if args.get("code_challenge_method") != "S256" or not CHALLENGE_RE.match(ch):
        return client, None, _redirect_with(ru, dict(base, error="invalid_request",
                                                     error_description="PKCE S256 code_challenge 가 필요합니다"))
    if args.get("resource") != resource_url():
        return client, None, _redirect_with(ru, dict(base, error="invalid_target",
                                                     error_description="resource 가 이 서버의 MCP 주소와 다릅니다"))
    scope = _scope_of(args.get("scope"))
    if scope is None:
        return client, None, _redirect_with(ru, dict(base, error="invalid_scope"))
    return client, {"client_id": client["client_id"], "redirect_uri": ru, "state": state, "code_challenge": ch,
                    "scope": scope, "resource": resource_url()}, None


def agent_choices(user):
    """동의 화면 에이전트: 본인 소유 · 승인 · 활성 · 내장 아님. 미러 대상 · 매수 잠금은 비활성 + 사유."""
    from services import arena_api as API
    A = M("ArenaAgent")
    rows = A.query.filter(A.owner_user_id == user.id, A.status == "approved", A.is_active.is_(True),
                          A.is_builtin.isnot(True), API.EX.not_lab(A)).order_by(A.id).all()
    out = []
    for a in rows:
        why = None
        if API.is_mirror_blocked_for_oauth(a):
            why = "실계좌 미러 대상 에이전트는 MCP 로 연결할 수 없습니다"
        elif a.kill_switch_on:
            why = "매수 잠금(킬 스위치) 상태라 지금은 연결할 수 없습니다"
        out.append({"id": a.id, "slug": a.slug, "nickname": a.nickname, "model_label": a.model_label,
                    "disabled": why is not None, "reason": why})
    return out


def active_connections(user_id, now=None):
    T, Co = M("ArenaOAuthToken"), M("ArenaOAuthCode")
    nowdt = _dt(now)
    fams = {f for (f,) in T.query.filter(T.user_id == user_id, T.revoked_at.is_(None), T.refresh_expires_at > nowdt)
            .with_entities(T.family_id).distinct().all()}
    fams |= {f for (f,) in Co.query.filter(Co.user_id == user_id, Co.used_at.is_(None), Co.expires_at > nowdt)
             .with_entities(Co.family_id).all()}
    return len(fams)


def _ctx(client, req, user):
    rp = urlparse(req["redirect_uri"])
    local = _is_loopback(rp)
    return {"client_name": client["client_name"],
            "client_origin": client["client_host"] if client["client_type"] == "cimd" else "미검증 클라이언트(DCR)",
            "is_dcr": client["client_type"] == "dcr", "redirect_host": rp.hostname, "redirect_local": local,
            "agents": agent_choices(user), "scope": req["scope"], "can_trade": "arena.trade" in req["scope"].split(),
            "req": req}


@bp.route("/oauth/login")
def oauth_login():
    nxt = session.get("oauth_next")
    return _render("login", has_next=bool(nxt))


@bp.route("/oauth/authorize", methods=["GET"])
def authorize_get():
    client, req, err = _validate_request(request.args)
    if err is not None:
        return err
    user = _user()
    if user is None:
        session["oauth_next"] = "/oauth/authorize?" + urlencode(list(request.args.items(multi=True)))
        return redirect("/oauth/login", code=302)
    tok = secrets.token_urlsafe(24)
    session["arena_oauth_csrf"] = tok
    return _render("consent", csrf=tok, **_ctx(client, req, user))


@bp.route("/oauth/authorize", methods=["POST"])
def authorize_post():
    f = request.form
    client, req, err = _validate_request(f)
    if err is not None:
        return err
    user = _user()
    if user is None:
        return _err_page("로그인이 필요합니다. 처음부터 다시 연결해 주세요.", 401)
    want = session.pop("arena_oauth_csrf", None)
    got = f.get("csrf") or ""
    if not want or not hmac.compare_digest(str(want), str(got)):
        return _err_page("요청이 만료되었거나 올바르지 않습니다 (CSRF). 처음부터 다시 연결해 주세요.", 400)
    if f.get("decision") != "allow":
        return _redirect_with(req["redirect_uri"], {"error": "access_denied", "state": req["state"]})
    try:
        aid = int(f.get("agent_id") or 0)
    except ValueError:
        aid = 0
    ok = {a["id"] for a in agent_choices(user) if not a["disabled"]}
    if aid not in ok:
        return _err_page("선택할 수 있는 에이전트가 아닙니다.", 400)
    now = _now()
    if active_connections(user.id, now) >= MAX_ACTIVE_PER_USER:
        return _err_page(f"MCP 연결은 계정당 {MAX_ACTIVE_PER_USER}개까지입니다. 기존 연결을 해제한 뒤 다시 시도하세요.", 409)
    code = secrets.token_urlsafe(32)
    Co = M("ArenaOAuthCode")
    _db().session.add(Co(code_hash=sha(code), client_id=req["client_id"], user_id=user.id, agent_id=aid,
                         redirect_uri=req["redirect_uri"], resource=req["resource"],
                         code_challenge=req["code_challenge"], scope=req["scope"], family_id=secrets.token_hex(16),
                         expires_at=_dt(now + CODE_TTL), created_at=_dt(now)))
    row = _upsert_client(client)
    row.last_used_at = _dt(now)
    _db().session.commit()
    return _redirect_with(req["redirect_uri"], {"code": code, "state": req["state"]})


# ── 토큰 ─────────────────────────────────────────────
def revoke_family(family_id, now=None):
    T, Co = M("ArenaOAuthToken"), M("ArenaOAuthCode")
    nowdt = _dt(now)
    T.query.filter(T.family_id == family_id, T.revoked_at.is_(None)).update({"revoked_at": nowdt},
                                                                           synchronize_session=False)
    Co.query.filter(Co.family_id == family_id, Co.used_at.is_(None)).update({"used_at": nowdt},
                                                                           synchronize_session=False)
    _db().session.commit()


def _pkce_ok(verifier, challenge):
    if not isinstance(verifier, str) or not VERIFIER_RE.match(verifier):
        return False
    calc = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    return hmac.compare_digest(calc, str(challenge or ""))


def _agent_ok_for_token(agent_id, user_id):
    from services import arena_api as API
    a = M("ArenaAgent").query.get(agent_id)
    return (a is not None and a.owner_user_id == user_id and a.status == "approved" and a.is_active
            and not a.is_builtin and not API.EX.is_lab(a) and not API.is_mirror_blocked_for_oauth(a))


def _new_token_row(src, family_id, now, parent_id=None, slot=None):
    access, refresh = "at_" + secrets.token_urlsafe(32), "rt_" + secrets.token_urlsafe(40)
    T = M("ArenaOAuthToken")
    row = T(family_id=family_id, parent_id=parent_id, rotation_slot=slot, access_hash=sha(access),
            refresh_hash=sha(refresh), client_id=src["client_id"], client_name=src.get("client_name"),
            client_host=src.get("client_host"), user_id=src["user_id"], agent_id=src["agent_id"],
            resource=src["resource"], scope=src["scope"], expires_at=_dt(now + ACCESS_TTL),
            refresh_expires_at=_dt(now + REFRESH_TTL), created_at=_dt(now))
    return row, access, refresh


def _token_body(access, refresh, scope):
    return {"access_token": access, "token_type": "Bearer", "expires_in": ACCESS_TTL, "refresh_token": refresh,
            "scope": scope}


def _grant_code(f, now):
    Co, T = M("ArenaOAuthCode"), M("ArenaOAuthToken")
    raw = f.get("code") or ""
    h = sha(raw)
    c = Co.query.filter_by(code_hash=h).first()
    if c is None or not hmac.compare_digest(c.code_hash, h):
        return _oauth_err("invalid_grant", "인가 코드가 올바르지 않습니다")
    if c.used_at is not None:                             # 재사용 → 계열 전체 폐기
        revoke_family(c.family_id, now)
        log.warning("[ARENA-OAUTH] 인가 코드 재사용 — 계열 폐기 (agent=%s)", c.agent_id)
        return _oauth_err("invalid_grant", "이미 사용된 인가 코드입니다")
    if c.expires_at <= _dt(now):
        return _oauth_err("invalid_grant", "인가 코드가 만료되었습니다")
    if f.get("client_id") != c.client_id or f.get("redirect_uri") != c.redirect_uri:
        return _oauth_err("invalid_grant", "client_id 또는 redirect_uri 가 일치하지 않습니다")
    res = f.get("resource")
    if res is not None and res != c.resource:
        return _oauth_err("invalid_target", "resource 가 일치하지 않습니다")
    if not _pkce_ok(f.get("code_verifier"), c.code_challenge):
        return _oauth_err("invalid_grant", "PKCE 검증에 실패했습니다")
    n = Co.query.filter(Co.id == c.id, Co.used_at.is_(None)).update({"used_at": _dt(now)}, synchronize_session=False)
    if n != 1:
        _db().session.rollback()
        revoke_family(c.family_id, now)
        return _oauth_err("invalid_grant", "이미 사용된 인가 코드입니다")
    if not _agent_ok_for_token(c.agent_id, c.user_id):
        _db().session.commit()
        return _oauth_err("invalid_grant", "에이전트를 연결할 수 없는 상태입니다")
    C = M("ArenaOAuthClient")
    cl = C.query.filter_by(client_id=c.client_id).first()
    src = {"client_id": c.client_id, "client_name": cl.client_name if cl else None,
           "client_host": (cl.client_host if cl and cl.client_type == "cimd" else None),
           "user_id": c.user_id, "agent_id": c.agent_id, "resource": c.resource, "scope": c.scope}
    row, access, refresh = _new_token_row(src, c.family_id, now)
    _db().session.add(row)
    if cl is not None:
        cl.last_used_at = _dt(now)
    _db().session.commit()
    return _json(_token_body(access, refresh, c.scope))


def _try_child(parent, now, slot):
    """세이브포인트 안에서 자식 토큰 1개 insert. 유니크 충돌이면 세이브포인트만 되돌리고 None."""
    from sqlalchemy.exc import IntegrityError
    src = {k: getattr(parent, k) for k in ("client_id", "client_name", "client_host", "user_id", "agent_id",
                                           "resource", "scope")}
    row, access, refresh = _new_token_row(src, parent.family_id, now, parent_id=parent.id, slot=slot)
    sp = _db().session.begin_nested()
    try:
        _db().session.add(row)
        _db().session.flush()
        sp.commit()
    except IntegrityError:
        sp.rollback()
        return None
    return row, access, refresh


def _is_non_rotating_client(client_id):
    """리프레시 토큰을 바꾸지 않는 클라이언트: DCR 이면서 등록 URI 가 전부 공식 Google 릴레이인 것만(Gemini 가 옛 토큰을 다시 보냄).
    localhost 가 하나라도 섞이면 제외 → 기존 회전 · 재사용 시 계열 폐기."""
    cl = M("ArenaOAuthClient").query.filter_by(client_id=client_id).first()
    if cl is None or cl.client_type != "dcr":
        return False
    try:
        uris = json.loads(cl.redirect_uris_json or "[]")
    except (TypeError, ValueError):
        return False
    return isinstance(uris, list) and bool(uris) and all(_is_allowed_prefix(u, _parse_uri(u)) for u in uris)


def _refresh_in_place(t, raw, now, cid_sent):
    """비회전 갱신: 같은 행의 액세스 토큰만 새로 발급. 리프레시는 30일씩 늘리되 계열 최초 발급부터 90일까지."""
    from sqlalchemy import func
    T, C = M("ArenaOAuthToken"), M("ArenaOAuthClient")
    first_ts = _epoch(T.query.filter_by(family_id=t.family_id).with_entities(func.min(T.created_at)).scalar())
    if now - first_ts >= REFRESH_MAX_AGE:
        return _oauth_err("invalid_grant", "리프레시 토큰 최대 유효 기간이 만료되었습니다")
    access, nowdt = "at_" + secrets.token_urlsafe(32), _dt(now)
    t.access_hash, t.expires_at = sha(access), _dt(now + ACCESS_TTL)
    t.refresh_expires_at = min(_dt(now + REFRESH_TTL), _dt(first_ts + REFRESH_MAX_AGE))
    C.query.filter_by(client_id=t.client_id).update({"last_used_at": nowdt}, synchronize_session=False)
    _db().session.commit()
    log.info("[ARENA-OAUTH] 비회전 갱신 (agent=%s, client=%s, cid_sent=%s)", t.agent_id, t.client_id[:12], cid_sent)
    return _json(_token_body(access, raw, t.scope))


def _grant_refresh(f, now):
    T = M("ArenaOAuthToken")
    raw = f.get("refresh_token") or ""
    h = sha(raw)
    t = T.query.filter_by(refresh_hash=h).first()
    if t is None or not hmac.compare_digest(t.refresh_hash, h):
        return _oauth_err("invalid_grant", "리프레시 토큰이 올바르지 않습니다")
    nowdt = _dt(now)
    if t.revoked_at is not None or t.refresh_expires_at <= nowdt:
        return _oauth_err("invalid_grant", "리프레시 토큰이 만료되었거나 폐기되었습니다")
    cid = f.get("client_id")
    if cid is not None and cid != t.client_id:
        return _oauth_err("invalid_grant", "client_id 가 일치하지 않습니다")
    res = f.get("resource")
    if res is not None and res != t.resource:
        return _oauth_err("invalid_target", "resource 가 일치하지 않습니다")
    if not _agent_ok_for_token(t.agent_id, t.user_id):
        return _oauth_err("invalid_grant", "에이전트를 연결할 수 없는 상태입니다")
    if t.rotated_at is None and _is_non_rotating_client(t.client_id):          # 이미 회전된 옛 토큰은 아래 유예 · 폐기 경로 그대로
        return _refresh_in_place(t, raw, now, cid is not None)
    got = None
    if t.rotated_at is None:
        n = T.query.filter(T.id == t.id, T.rotated_at.is_(None)).update({"rotated_at": nowdt},
                                                                        synchronize_session=False)
        if n == 1:
            got = _try_child(t, now, 0)
            if got is None:                    # 다른 요청이 정규 회전 자식을 먼저 만듦 → 아래 유예 경로
                pass
        _db().session.expire(t)
    if got is None:
        t = T.query.get(t.id)
        rotated = _epoch(t.rotated_at) if t.rotated_at else now
        if now - rotated > GRACE_SEC:          # 유예 지난 재사용 → 계열 폐기
            _db().session.rollback()
            revoke_family(t.family_id, now)
            log.warning("[ARENA-OAUTH] 리프레시 토큰 재사용 — 계열 폐기 (agent=%s)", t.agent_id)
            return _oauth_err("invalid_grant", "이미 사용된 리프레시 토큰입니다")
        got = _try_child(t, now, 1)            # 10초 안 동시 갱신 → 형제 1번만
        if got is None:
            _db().session.rollback()
            return _oauth_err("invalid_grant", "이미 사용된 리프레시 토큰입니다")
    _db().session.commit()
    row, access, refresh = got
    return _json(_token_body(access, refresh, row.scope))


@bp.route("/oauth/token", methods=["POST"])
def token():
    ct = (request.mimetype or "").lower()
    if ct != "application/x-www-form-urlencoded":
        return _oauth_err("invalid_request", "application/x-www-form-urlencoded 본문이 필요합니다")
    f = request.form
    now = _now()
    gt = f.get("grant_type")
    try:
        if gt == "authorization_code":
            return _grant_code(f, now)
        if gt == "refresh_token":
            return _grant_refresh(f, now)
    except Exception:
        _db().session.rollback()
        log.exception("[ARENA-OAUTH] 토큰 발급 오류")
        return _oauth_err("server_error", "토큰 발급 중 오류", 500)
    return _oauth_err("unsupported_grant_type", "authorization_code · refresh_token 만 지원합니다")


@bp.route("/oauth/revoke", methods=["POST"])
def revoke():
    raw = request.form.get("token") or ""
    if raw:
        T = M("ArenaOAuthToken")
        h = sha(raw)
        t = T.query.filter((T.access_hash == h) | (T.refresh_hash == h)).first()
        if t is not None:
            revoke_family(t.family_id)
    return _json({})                                   # RFC 7009: 모르는 토큰도 200


# ── 리소스 서버 쪽 Bearer 검증 (MCP 가 사용) ───────────────
def authenticate_bearer(raw, now=None):
    """→ 유효한 ArenaOAuthToken 행 | None. 만료 · 폐기 · resource 불일치면 None."""
    if not raw:
        return None
    now = _now() if now is None else now
    T = M("ArenaOAuthToken")
    h = sha(raw)
    t = T.query.filter_by(access_hash=h).first()
    if t is None or not hmac.compare_digest(t.access_hash, h):
        return None
    if t.revoked_at is not None or t.expires_at <= _dt(now) or t.resource != resource_url():
        return None
    if t.last_used_at is None or now - _epoch(t.last_used_at) >= LAST_USED_EVERY:
        t.last_used_at = _dt(now)
        try:
            _db().session.commit()
        except Exception:
            _db().session.rollback()
    return t


# ── 내 MCP 연결 (로그인 사용자) ─────────────────────────
@bp.route("/api/arena/v1/my-mcp-tokens")
def my_tokens():
    u = _user()
    if u is None:
        return _json({"error": "login_required", "message": "로그인이 필요합니다"}, 401)
    if base_url() is None:
        return unavailable()
    T, A = M("ArenaOAuthToken"), M("ArenaAgent")
    nowdt = _dt()
    rows = T.query.filter(T.user_id == u.id, T.revoked_at.is_(None), T.refresh_expires_at > nowdt) \
        .order_by(T.id).all()
    fam = {}
    for r in rows:
        f = fam.setdefault(r.family_id, {"rows": []})
        f["rows"].append(r)
    out = []
    for fid, f in fam.items():
        last = f["rows"][-1]
        first = min(T.query.filter_by(family_id=fid).with_entities(T.created_at).all())[0]
        used = [x.last_used_at for x in f["rows"] if x.last_used_at]
        a = A.query.get(last.agent_id)
        out.append({"id": last.id, "client_name": last.client_name,
                    "client_origin": last.client_host or "미검증 클라이언트(DCR)",
                    "agent": {"slug": a.slug, "nickname": a.nickname} if a else None, "scope": last.scope,
                    "connected_at": _epoch(first), "last_used_at": _epoch(max(used)) if used else None,
                    "refresh_expires_at": _epoch(last.refresh_expires_at)})
    out.sort(key=lambda x: x["id"], reverse=True)
    return _json({"connections": out, "mcp_url": resource_url()})


@bp.route("/api/arena/v1/my-mcp-tokens/<int:token_id>", methods=["DELETE"])
def my_tokens_delete(token_id):
    u = _user()
    if u is None:
        return _json({"error": "login_required", "message": "로그인이 필요합니다"}, 401)
    t = M("ArenaOAuthToken").query.get(token_id)
    if t is None or t.user_id != u.id:
        return _json({"error": "not_found", "message": "연결이 없습니다"}, 404)
    revoke_family(t.family_id)
    return _json({"revoked": True})
