"""AI 아레나 M1 — OAuth 2.1 (CIMD + DCR) 인가 서버 · Remote MCP (/mcp/arena) · 원장 3건 변경.
네트워크 없음: SQLite 인메모리 + 가짜 2번 VM · 가짜 DNS/HTTP. python tests/test_arena_mcp_m1.py 또는 pytest."""
import base64
import hashlib
import json
import os
import re
import sys
from datetime import datetime
from urllib.parse import parse_qs, urlencode, urlparse
from zoneinfo import ZoneInfo
from asset_ver import sw_ver

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
os.environ.setdefault("ARENA_SCHEDULER", "0")

import pytest
from flask import Flask
from sqlalchemy.pool import StaticPool

import auth
import models
import test_arena_exchange_pr2 as P2            # 가짜 2번 VM · 시세 · 이름표 재사용 (테스트 함수는 가져오지 않음)
from services import arena_api, arena_exchange as EX, arena_fx, arena_mcp, arena_oauth, arena_quotes
import market.splits as splits

KST = ZoneInfo("Asia/Seoul")
BASE = "http://127.0.0.1:5000"
RES = BASE + "/mcp/arena"
CB = "https://claude.ai/api/mcp/auth_callback"
CIMD_ID = "https://client.example.test/oauth/client.json"
CLOCK = P2.CLOCK
MODELS = dict(P2.MODELS)
MODELS.update({n: getattr(models, n) for n in ("ArenaOAuthClient", "ArenaOAuthCode", "ArenaOAuthToken")})
USER = {"u": None}
PROD = {"on": False}
DNS = {}                       # host → [ip]
HTTP = {}                      # url → (status, ctype, bytes)

app = Flask(__name__, template_folder=os.path.join(ROOT, "templates"))
app.secret_key = "test-secret"
app.config.update(SQLALCHEMY_DATABASE_URI="sqlite://", SQLALCHEMY_TRACK_MODIFICATIONS=False, TESTING=True,
                  SQLALCHEMY_ENGINE_OPTIONS={"connect_args": {"check_same_thread": False}, "poolclass": StaticPool})
models.db.init_app(app)


def _resolve(host, port):
    if host not in DNS:
        raise OSError("nxdomain")
    return list(DNS[host])


def _wire():
    clock = lambda: CLOCK["t"]
    P2._wire()
    EX.init({"models": MODELS})
    arena_api.init({"db": models.db, "models": MODELS, "quotes": arena_quotes, "fx": arena_fx, "clock": clock,
                    "is_admin": lambda: P2.ADMIN["on"], "current_user": lambda: USER["u"]})
    arena_oauth.init({"db": models.db, "models": MODELS, "current_user": lambda: USER["u"],
                      "is_production": lambda: PROD["on"], "clock": clock, "resolve": _resolve,
                      "http_get": lambda url: HTTP[url]})
    arena_mcp.init({"db": models.db, "models": MODELS, "exchange": EX, "quotes": arena_quotes, "api": arena_api,
                    "oauth": arena_oauth, "clock": clock})


_wire()
app.register_blueprint(arena_api.bp)
app.register_blueprint(arena_oauth.bp)
app.register_blueprint(arena_mcp.bp)


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    _wire()
    monkeypatch.delenv("BASE_URL", raising=False)
    monkeypatch.delenv("ARENA_OAUTH_EXTRA_REDIRECT_URIS", raising=False)
    ctx = app.app_context()
    ctx.push()
    models.db.drop_all()
    models.db.create_all()
    for dct in (EX._RATE, EX._COOLDOWN, EX._STOP, EX._S3CNT, EX._TP, EX._S2, EX._GUARD, EX._LIMIT_BASE_VOL, P2.QUOTES,
                P2.TOSS, P2.NXT, P2.BARS, arena_quotes._S1, arena_quotes._LAST, arena_fx._MEMO, arena_fx._GOOD,
                splits._CACHE, arena_api._QRATE, arena_oauth._DCR_RATE, arena_oauth._CIMD, DNS, HTTP):
        dct.clear()
    arena_fx._AGREED.update({"rate": None, "ts": None})
    P2.FX.update({"toss": 1300.0, "naver": 1300.0})
    P2.WORKER.fail = False
    USER["u"], P2.ADMIN["on"], PROD["on"] = None, False, False
    CLOCK["t"] = P2.KR_OPEN
    yield
    models.db.session.remove()
    ctx.pop()


# ── 헬퍼 ─────────────────────────────────────────────
def mk_agent(slug="ag-m1", nick="엠원", owner=1, **kw):
    a = P2.mk_agent(slug, nick)
    a.owner_user_id = owner
    for k, v in kw.items():
        setattr(a, k, v)
    models.db.session.commit()
    return a


def pkce():
    v = "v" * 50
    c = base64.urlsafe_b64encode(hashlib.sha256(v.encode()).digest()).rstrip(b"=").decode()
    return v, c


def dcr(client, uris=(CB,), name="My App"):
    r = client.post("/oauth/register", json={"redirect_uris": list(uris), "client_name": name})
    assert r.status_code == 201, r.get_json()
    return r.get_json()["client_id"]


def auth_args(cid, ch, redirect=CB, **kw):
    a = {"response_type": "code", "client_id": cid, "redirect_uri": redirect, "state": "st-1", "code_challenge": ch,
         "code_challenge_method": "S256", "resource": RES, "scope": "arena.read arena.trade"}
    a.update(kw)
    return {k: v for k, v in a.items() if v is not None}


def login(uid=1):
    USER["u"] = P2.FakeUser(uid)


def get_csrf(client, args):
    r = client.get("/oauth/authorize?" + urlencode(args))
    assert r.status_code == 200, r.data[:300]
    html = r.data.decode()
    i = html.index('name="csrf" value="') + len('name="csrf" value="')
    return html[i:html.index('"', i)], html


def authorize(client, agent, scope="arena.read arena.trade", redirect=CB):
    login(agent.owner_user_id)
    cid = dcr(client, uris=(redirect,))
    v, ch = pkce()
    args = auth_args(cid, ch, redirect=redirect, scope=scope)
    csrf, _ = get_csrf(client, args)
    r = client.post("/oauth/authorize", data=dict(args, csrf=csrf, decision="allow", agent_id=str(agent.id)))
    assert r.status_code == 302, r.data[:300]
    q = parse_qs(urlparse(r.headers["Location"]).query)
    return cid, v, q["code"][0], q


def tokens(client, agent, scope="arena.read arena.trade"):
    cid, v, code, _ = authorize(client, agent, scope)
    r = client.post("/oauth/token", data={"grant_type": "authorization_code", "code": code, "code_verifier": v,
                                          "client_id": cid, "redirect_uri": CB, "resource": RES})
    assert r.status_code == 200, r.get_json()
    return cid, r.get_json()


def rpc(client, method, params=None, token=None, mid=1, headers=None):
    h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
         "MCP-Protocol-Version": "2025-11-25"}
    if token:
        h["Authorization"] = "Bearer " + token
    h.update(headers or {})
    msg = {"jsonrpc": "2.0", "method": method}
    if mid is not None:
        msg["id"] = mid
    if params is not None:
        msg["params"] = params
    return client.post("/mcp/arena", data=json.dumps(msg), headers=h)


def call(client, token, name, args=None):
    r = rpc(client, "tools/call", {"name": name, "arguments": args or {}}, token)
    assert r.status_code == 200, (r.status_code, r.data[:300])
    res = r.get_json()["result"]
    return res, json.loads(res["content"][0]["text"])


JR = P2.JR


# ── 기준 주소 · 메타데이터 ──────────────────────────────
def test_metadata_dev_default_and_prod_guard(monkeypatch):
    c = app.test_client()
    for path in ("/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource/mcp/arena"):
        j = c.get(path).get_json()
        assert j["resource"] == RES and j["authorization_servers"] == [BASE]
        assert j["scopes_supported"] == ["arena.read", "arena.trade"]
    j = c.get("/.well-known/oauth-authorization-server").get_json()
    assert j["issuer"] == BASE and j["code_challenge_methods_supported"] == ["S256"]
    assert j["token_endpoint_auth_methods_supported"] == ["none"] and j["client_id_metadata_document_supported"] is True
    assert j["authorization_response_iss_parameter_supported"] is True and j["registration_endpoint"].endswith("/oauth/register")
    PROD["on"] = True                                              # 운영 + BASE_URL 없음 → 503
    for path in ("/.well-known/oauth-authorization-server", "/oauth/authorize", "/oauth/login"):
        assert c.get(path).status_code == 503
    assert c.post("/oauth/token", data={}).status_code == 503
    assert c.post("/mcp/arena", json={}).status_code == 503
    monkeypatch.setenv("BASE_URL", "http://arena.example.test")    # https 아님 → 여전히 503
    assert c.get("/.well-known/oauth-protected-resource").status_code == 503
    monkeypatch.setenv("BASE_URL", "https://arena.example.test/")
    j = c.get("/.well-known/oauth-protected-resource/mcp/arena").get_json()
    assert j["resource"] == "https://arena.example.test/mcp/arena"


# ── Redirect URI · CIMD · DCR ──────────────────────────
def test_redirect_allowlist(monkeypatch):
    assert arena_oauth.uri_allowed(CB)
    assert not arena_oauth.uri_allowed("https://evil.example.test/cb")
    assert not arena_oauth.uri_allowed(CB + "/x") and not arena_oauth.uri_allowed(CB + "#f")
    assert arena_oauth.uri_allowed("http://127.0.0.1:53111/callback")
    assert arena_oauth.uri_allowed("http://localhost/callback")
    assert not arena_oauth.uri_allowed("https://127.0.0.1:5/cb") and not arena_oauth.uri_allowed("http://user@localhost/cb")
    assert arena_oauth.uri_matches("http://127.0.0.1:9999/callback", ["http://127.0.0.1:1234/callback"])
    assert not arena_oauth.uri_matches("http://127.0.0.1:9999/other", ["http://127.0.0.1:1234/callback"])
    monkeypatch.setenv("ARENA_OAUTH_EXTRA_REDIRECT_URIS", "https://app.example.test/cb")
    assert arena_oauth.uri_allowed("https://app.example.test/cb")


def _cimd_doc(**kw):
    d = {"client_id": CIMD_ID, "client_name": "Example Agent", "redirect_uris": [CB, "https://other.example.test/cb"]}
    d.update(kw)
    return json.dumps(d).encode()


def test_cimd_fetch_rules():
    DNS["client.example.test"] = ["93.184.216.34"]
    HTTP[CIMD_ID] = (200, "application/json; charset=utf-8", _cimd_doc())
    c = arena_oauth.fetch_cimd(CIMD_ID)
    assert c["redirect_uris"] == [CB] and c["client_host"] == "client.example.test" and c["client_type"] == "cimd"
    for bad in (["10.0.0.5"], ["127.0.0.1"], ["169.254.169.254"], ["93.184.216.34", "192.168.0.2"], ["::1"]):
        DNS["client.example.test"] = bad
        with pytest.raises(arena_oauth.ClientError):
            arena_oauth.fetch_cimd(CIMD_ID)
    DNS["client.example.test"] = ["93.184.216.34"]
    for resp in ((302, "application/json", b""), (200, "text/html", _cimd_doc()),
                 (200, "application/json", b"x" * (64 * 1024 + 1)), (200, "application/json", _cimd_doc(client_id=CIMD_ID + "x")),
                 (200, "application/json", _cimd_doc(redirect_uris=["https://evil.example.test/cb"]))):
        HTTP[CIMD_ID] = resp
        with pytest.raises(arena_oauth.ClientError):
            arena_oauth.fetch_cimd(CIMD_ID)
    with pytest.raises(arena_oauth.ClientError):
        arena_oauth.fetch_cimd("http://client.example.test/oauth/client.json")


def test_dcr_register_rate_and_gc():
    c = app.test_client()
    r = c.post("/oauth/register", json={"redirect_uris": [CB], "client_name": "App"})
    j = r.get_json()
    assert r.status_code == 201 and j["token_endpoint_auth_method"] == "none" and "client_secret" not in j
    assert j["client_id"].startswith("dcr_")
    assert c.post("/oauth/register", json={"redirect_uris": ["https://evil.example.test/cb"]}).status_code == 400
    for _ in range(8):
        c.post("/oauth/register", json={"redirect_uris": [CB]})
    r = c.post("/oauth/register", json={"redirect_uris": [CB]})
    assert r.status_code == 429 and r.headers.get("Retry-After")
    # 24시간 지난 미사용 DCR 은 정리 (코드 · 토큰 없음)
    CLOCK["t"] += 2 * 86400
    arena_oauth._DCR_RATE.clear()
    n_before = models.ArenaOAuthClient.query.count()
    assert n_before >= 2
    c.post("/oauth/register", json={"redirect_uris": [CB]})
    assert models.ArenaOAuthClient.query.count() == 1


# ── M21 Google(Gemini) · ChatGPT 공식 리디렉션 · Origin ──
GEM_CB = "https://oauth-redirect.googleusercontent.com/r/user_bound_custom-mcp-abc123"
GPT_CB = "https://chatgpt.com/connector_platform_oauth_redirect"


def test_m21_official_redirects_allowed():
    assert arena_oauth.uri_allowed(GEM_CB) and arena_oauth.uri_allowed(GPT_CB)
    assert arena_oauth.uri_matches(GEM_CB, [GEM_CB])
    assert not arena_oauth.uri_matches(GEM_CB, [GEM_CB + "x"])
    for bad in ("https://oauth-redirect.googleusercontent.com/r/",
                "https://oauth-redirect.googleusercontent.com/r/../other",
                "https://oauth-redirect.googleusercontent.com/r/%2e%2e/other",
                "https://oauth-redirect.googleusercontent.com.evil.com/r/abc",
                "http://oauth-redirect.googleusercontent.com/r/abc",
                "https://oauth-redirect.googleusercontent.com:8443/r/abc",
                "https://oauth-redirect.googleusercontent.com/r/abc?x=1",
                "https://oauth-redirect.googleusercontent.com/r/abc#f",
                "https://u@oauth-redirect.googleusercontent.com/r/abc",
                "https://oauth-redirect.googleusercontent.com/r/a\\b",
                "https://oauth-redirect.googleusercontent.com/other/abc",
                GPT_CB + "/x", GPT_CB + "?q=1"):
        assert not arena_oauth.uri_allowed(bad), bad


def test_m21_dcr_register_gemini():
    arena_oauth._DCR_RATE.clear()
    c = app.test_client()
    r = c.post("/oauth/register", json={"redirect_uris": [GEM_CB], "client_name": "Gemini"})
    assert r.status_code == 201 and r.get_json()["redirect_uris"] == [GEM_CB]
    r = c.post("/oauth/register", json={"redirect_uris": [GPT_CB], "client_name": "ChatGPT"})
    assert r.status_code == 201
    for bad in ("https://oauth-redirect.googleusercontent.com/r/",
                "https://oauth-redirect.googleusercontent.com/r/../other",
                "https://oauth-redirect.googleusercontent.com.evil.com/r/abc",
                "http://oauth-redirect.googleusercontent.com/r/abc"):
        assert c.post("/oauth/register", json={"redirect_uris": [bad]}).status_code == 400, bad
    arena_oauth._DCR_RATE.clear()


# ── M22 Gemini 6개 redirect_uris · sandbox/test 릴레이 ──
GEM_HOSTS = ("oauth-redirect", "oauth-redirect-sandbox", "oauth-redirect-test")


def _gem_uris(n):
    return [f"https://{GEM_HOSTS[i % 3]}.googleusercontent.com/r/user_bound_custom-mcp-{i}" for i in range(n)]


def test_m22_gemini_six_redirects_register():
    arena_oauth._DCR_RATE.clear()
    c = app.test_client()
    uris = _gem_uris(6)
    for u in uris:
        assert arena_oauth.uri_allowed(u), u
    r = c.post("/oauth/register", json={"redirect_uris": uris, "client_name": "Gemini"})
    assert r.status_code == 201 and r.get_json()["redirect_uris"] == uris
    assert c.post("/oauth/register", json={"redirect_uris": _gem_uris(10)}).status_code == 201
    r = c.post("/oauth/register", json={"redirect_uris": _gem_uris(11)})
    assert r.status_code == 400 and r.get_json()["error"] == "invalid_redirect_uri"
    for bad in ("https://oauth-redirect-evil.googleusercontent.com/r/abc",
                "https://oauth-redirect-sandbox.googleusercontent.com/r/",
                "https://oauth-redirect-test.googleusercontent.com.evil.com/r/abc",
                "http://oauth-redirect-sandbox.googleusercontent.com/r/abc",
                "https://oauth-redirect-test.googleusercontent.com/r/../x"):
        assert not arena_oauth.uri_allowed(bad), bad
        r = c.post("/oauth/register", json={"redirect_uris": _gem_uris(5) + [bad]})
        assert r.status_code == 400 and r.get_json()["error"] == "invalid_redirect_uri", bad
    arena_oauth._DCR_RATE.clear()


# ── M23 Gemini /r/ · /a/ 6개 · DCR 거부 요약 로그 ──
def _gem_ra_uris():
    return [f"https://{h}.googleusercontent.com/{p}/user_bound_custom-mcp-9f8e7d"
            for h in GEM_HOSTS for p in ("r", "a")]


def test_m23_gemini_r_and_a_register():
    arena_oauth._DCR_RATE.clear()
    c = app.test_client()
    uris = _gem_ra_uris()
    assert len(uris) == 6 and all(arena_oauth.uri_allowed(u) for u in uris)
    r = c.post("/oauth/register", json={"redirect_uris": uris, "client_name": "Gemini"})
    assert r.status_code == 201 and r.get_json()["redirect_uris"] == uris
    cid = r.get_json()["client_id"]
    assert arena_oauth.uri_matches(uris[1], json.loads(
        models.ArenaOAuthClient.query.filter_by(client_id=cid).first().redirect_uris_json))
    for bad in ("https://oauth-redirect.googleusercontent.com/a/",
                "https://oauth-redirect-sandbox.googleusercontent.com/a/",
                "https://oauth-redirect.googleusercontent.com/x/foo",
                "https://oauth-redirect.googleusercontent.com/a/../x",
                "https://oauth-redirect-test.googleusercontent.com/a/%2e%2e/x",
                "https://oauth-redirect.googleusercontent.com/a/abc?code=1",
                "https://oauth-redirect.googleusercontent.com.evil.com/a/abc",
                "http://oauth-redirect.googleusercontent.com/a/abc"):
        assert not arena_oauth.uri_allowed(bad), bad
        r = c.post("/oauth/register", json={"redirect_uris": uris[:5] + [bad]})
        assert r.status_code == 400 and r.get_json()["error"] == "invalid_redirect_uri", bad
    arena_oauth._DCR_RATE.clear()


def test_m23_dcr_reject_log_is_summarized(caplog):
    arena_oauth._DCR_RATE.clear()
    c = app.test_client()
    secret_id = "user_bound_SECRET123"
    bad = ["https://oauth-redirect.googleusercontent.com/a/" + secret_id + "?state=TOPSECRET",
           "https://u:pw@evil.example.test/cb/deep/" + secret_id + "#frag\nX"]
    with caplog.at_level("WARNING", logger="arena.oauth"):
        assert c.post("/oauth/register", json={"redirect_uris": bad}).status_code == 400
        assert c.post("/oauth/register", json={"redirect_uris": [CB], "grant_types": ["password"]}).status_code == 400
        assert c.post("/oauth/register", data="x", content_type="text/plain").status_code == 400
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "code=invalid_redirect_uri count=2" in text
    assert "https://oauth-redirect.googleusercontent.com/a/" in text and "https://evil.example.test/cb/" in text
    assert text.count("code=invalid_client_metadata") == 2
    for leak in ("SECRET123", "TOPSECRET", "pw@", "u:pw", "frag", "deep"):
        assert leak not in text, leak
    assert arena_oauth._uri_summary("https://h.example.test") == "https://h.example.test/"
    assert arena_oauth._uri_summary(123) == "<non-str>"
    assert arena_oauth._uri_summary("https://h.example.test/a\nb/c") .count("\n") == 0
    arena_oauth._DCR_RATE.clear()


# ── 동의 화면 · 인가 ─────────────────────────────────
def test_authorize_errors_never_redirect_on_bad_client_or_uri():
    c = app.test_client()
    v, ch = pkce()
    r = c.get("/oauth/authorize?" + urlencode(auth_args("dcr_nope", ch)))
    assert r.status_code == 400 and "Location" not in r.headers
    cid = dcr(c)
    r = c.get("/oauth/authorize?" + urlencode(auth_args(cid, ch, redirect="https://evil.example.test/cb")))
    assert r.status_code == 400 and "Location" not in r.headers
    r = c.get("/oauth/authorize?" + urlencode(auth_args(cid, ch, code_challenge_method="plain")))
    q = parse_qs(urlparse(r.headers["Location"]).query)
    assert r.status_code == 302 and q["error"] == ["invalid_request"] and q["iss"] == [BASE] and q["state"] == ["st-1"]
    r = c.get("/oauth/authorize?" + urlencode(auth_args(cid, ch, resource=BASE + "/other")))
    assert parse_qs(urlparse(r.headers["Location"]).query)["error"] == ["invalid_target"]
    r = c.get("/oauth/authorize?" + urlencode(auth_args(cid, ch, scope="admin")))
    assert parse_qs(urlparse(r.headers["Location"]).query)["error"] == ["invalid_scope"]


def test_authorize_login_redirect_and_oauth_next():
    c = app.test_client()
    cid = dcr(c)
    v, ch = pkce()
    r = c.get("/oauth/authorize?" + urlencode(auth_args(cid, ch)))
    assert r.status_code == 302 and r.headers["Location"].endswith("/oauth/login")
    with c.session_transaction() as s:
        nxt = s["oauth_next"]
    assert auth.safe_oauth_next(nxt) == nxt and nxt.startswith("/oauth/authorize?")
    r = c.get("/oauth/login")
    assert r.status_code == 200 and "/auth/google" in r.data.decode() and "/auth/kakao" in r.data.decode()
    # oauth_next 안전 검사
    assert auth.safe_oauth_next("/oauth/authorize?client_id=a%3Ab") == "/oauth/authorize?client_id=a%3Ab"
    for bad in ("https://evil.test/oauth/authorize?", "//evil.test", "/oauth/authorize?x=//evil", "/oauth/authorize?a=b:c",
                "/oauth/authorize?a=\\b", "/ai-bots", None, 5):
        assert auth.safe_oauth_next(bad) is None


def test_consent_page_content_and_disabled_agents():
    c = app.test_client()
    a = mk_agent()
    mk_agent("ag-kill", "잠금봇", kill_switch_on=True)
    mk_agent("ag-mir", "미러봇")
    mk_agent("ag-other", "남의봇", owner=2)
    mk_agent("ag-built", "내장봇", is_builtin=True)
    EX.config_set("mirror", {"enabled": True, "agent_slug": "ag-mir"})
    login(1)
    cid = dcr(c, name="Claude Desktop")
    v, ch = pkce()
    csrf, html = get_csrf(c, auth_args(cid, ch))
    assert "Claude Desktop" in html and "미검증 클라이언트(DCR)" in html and "공식" not in html
    assert "엠원" in html and "잠금봇" in html and "미러봇" in html and "남의봇" not in html and "내장봇" not in html
    assert "실계좌 미러 대상" in html and "매수 잠금" in html and "/ai-bots" in html
    assert 'value="allow"' in html
    # 선택 불가 에이전트로 허용 → 거절
    r = c.post("/oauth/authorize", data=dict(auth_args(cid, ch), csrf=csrf, decision="allow", agent_id="2"))
    assert r.status_code == 400
    # 루프백 redirect 는 경고
    cid2 = dcr(c, uris=("http://127.0.0.1:33333/callback",))
    _, html = get_csrf(c, auth_args(cid2, ch, redirect="http://127.0.0.1:45555/callback"))
    assert "로컬 앱" in html and "127.0.0.1" in html


def test_consent_no_selectable_agent_shows_only_deny():
    c = app.test_client()
    mk_agent("ag-kill", "잠금봇", kill_switch_on=True)
    login(1)
    cid = dcr(c)
    v, ch = pkce()
    _, html = get_csrf(c, auth_args(cid, ch))
    assert 'value="allow"' not in html and 'value="deny"' in html and "연결할 수 있는 에이전트가 없습니다" in html


def test_consent_csrf_and_deny():
    c = app.test_client()
    a = mk_agent()
    login(1)
    cid = dcr(c)
    v, ch = pkce()
    csrf, _ = get_csrf(c, auth_args(cid, ch))
    r = c.post("/oauth/authorize", data=dict(auth_args(cid, ch), csrf="wrong", decision="allow", agent_id=str(a.id)))
    assert r.status_code == 400 and "Location" not in r.headers
    csrf, _ = get_csrf(c, auth_args(cid, ch))
    r = c.post("/oauth/authorize", data=dict(auth_args(cid, ch), csrf=csrf, decision="deny"))
    q = parse_qs(urlparse(r.headers["Location"]).query)
    assert q["error"] == ["access_denied"] and q["iss"] == [BASE] and q["state"] == ["st-1"]


def test_cimd_client_consent_shows_host():
    DNS["client.example.test"] = ["93.184.216.34"]
    HTTP[CIMD_ID] = (200, "application/json", _cimd_doc())
    c = app.test_client()
    a = mk_agent()
    login(1)
    v, ch = pkce()
    csrf, html = get_csrf(c, auth_args(CIMD_ID, ch))
    assert "Example Agent" in html and "client.example.test" in html and "미검증" not in html
    r = c.post("/oauth/authorize", data=dict(auth_args(CIMD_ID, ch), csrf=csrf, decision="allow", agent_id=str(a.id)))
    assert r.status_code == 302 and "code=" in r.headers["Location"]
    assert models.ArenaOAuthClient.query.filter_by(client_id=CIMD_ID).first().last_used_at is not None


# ── 토큰 ─────────────────────────────────────────────
def test_token_code_flow_pkce_reuse_and_hash_only():
    c = app.test_client()
    a = mk_agent()
    cid, v, code, q = authorize(c, a)
    assert q["iss"] == [BASE] and q["state"] == ["st-1"]
    base = {"grant_type": "authorization_code", "code": code, "client_id": cid, "redirect_uri": CB, "resource": RES}
    assert c.post("/oauth/token", json=dict(base, code_verifier=v)).status_code == 400      # JSON 거부
    assert c.post("/oauth/token", data=dict(base, code_verifier="w" * 50)).get_json()["error"] == "invalid_grant"
    assert c.post("/oauth/token", data=dict(base, code_verifier=v, resource=BASE + "/x")).get_json()["error"] == "invalid_target"
    r = c.post("/oauth/token", data=dict(base, code_verifier=v))
    j = r.get_json()
    assert r.status_code == 200 and j["token_type"] == "Bearer" and j["expires_in"] == 3600 and r.headers["Cache-Control"] == "no-store"
    # 평문은 DB 어디에도 없음
    for row in list(models.ArenaOAuthToken.query.all()) + list(models.ArenaOAuthCode.query.all()):
        dump = json.dumps({k: str(v2) for k, v2 in row.__dict__.items() if not k.startswith("_")})
        assert j["access_token"] not in dump and j["refresh_token"] not in dump and code not in dump
    # 재사용 → 계열 전체 폐기
    r = c.post("/oauth/token", data=dict(base, code_verifier=v))
    assert r.get_json()["error"] == "invalid_grant"
    assert models.ArenaOAuthToken.query.filter(models.ArenaOAuthToken.revoked_at.is_(None)).count() == 0
    assert rpc(c, "tools/list", token=j["access_token"]).status_code == 401


def test_token_code_expired():
    c = app.test_client()
    a = mk_agent()
    cid, v, code, _ = authorize(c, a)
    CLOCK["t"] += 301
    r = c.post("/oauth/token", data={"grant_type": "authorization_code", "code": code, "code_verifier": v,
                                     "client_id": cid, "redirect_uri": CB})
    assert r.get_json()["error"] == "invalid_grant"


def test_refresh_rotation_grace_and_reuse():
    c = app.test_client()
    a = mk_agent()
    cid, t0 = tokens(c, a)
    rf = lambda tok: c.post("/oauth/token", data={"grant_type": "refresh_token", "refresh_token": tok, "client_id": cid})
    r1 = rf(t0["refresh_token"])
    assert r1.status_code == 200
    t1 = r1.get_json()
    T = models.ArenaOAuthToken
    old = T.query.filter_by(rotation_slot=None).first()
    assert old.rotated_at is not None and old.revoked_at is None                    # 옛 행 유지 + rotated_at
    CLOCK["t"] += 5                                                                  # 10초 안 재전송 → 형제 1개
    r2 = rf(t0["refresh_token"])
    assert r2.status_code == 200 and T.query.filter_by(parent_id=old.id).count() == 2
    assert rf(t0["refresh_token"]).get_json()["error"] == "invalid_grant"            # 형제는 최대 1개
    r3 = rf(t1["refresh_token"])                                                     # 정상 다음 회전
    assert r3.status_code == 200
    CLOCK["t"] += 20                                                                 # 유예 지난 재사용 → 계열 폐기
    assert rf(t0["refresh_token"]).get_json()["error"] == "invalid_grant"
    assert T.query.filter(T.revoked_at.is_(None)).count() == 0
    assert rf(r3.get_json()["refresh_token"]).get_json()["error"] == "invalid_grant"


# ── Gemini(Google 릴레이 전용 DCR) 비회전 리프레시 ──
DAY = 86400


def _connect(client, agent, uris):
    """uris 로 등록 → 동의 → 토큰. → (client_id, 토큰 본문, 갱신 함수)"""
    arena_oauth._DCR_RATE.clear()
    login(agent.owner_user_id)
    cid, (v, ch) = dcr(client, uris, "Gemini"), pkce()
    args = auth_args(cid, ch, redirect=uris[0])
    csrf, _ = get_csrf(client, args)
    r = client.post("/oauth/authorize", data=dict(args, csrf=csrf, decision="allow", agent_id=str(agent.id)))
    code = parse_qs(urlparse(r.headers["Location"]).query)["code"][0]
    r = client.post("/oauth/token", data={"grant_type": "authorization_code", "code": code, "code_verifier": v,
                                          "client_id": cid, "redirect_uri": uris[0], "resource": RES})
    assert r.status_code == 200, r.get_json()
    return cid, r.get_json(), lambda tok, **kw: client.post("/oauth/token", data={"grant_type": "refresh_token", "refresh_token": tok, **kw})


def _rows():
    models.db.session.expire_all()
    return models.ArenaOAuthToken.query.order_by(models.ArenaOAuthToken.id).all()


def test_gemini_refresh_keeps_the_same_token(caplog):
    c, a = app.test_client(), mk_agent()
    start = CLOCK["t"]
    cid, t0, rf = _connect(c, a, _gem_ra_uris())
    rt, prev = t0["refresh_token"], t0["access_token"]
    for kw in ({}, {"client_id": cid}, {}):                                          # 유예 10초를 훨씬 지나 같은 토큰을 다시 보냄
        CLOCK["t"] += 2 * 3600
        with caplog.at_level("INFO", logger="arena.oauth"):
            r = rf(rt, **kw)
        j = r.get_json()
        assert r.status_code == 200 and j["refresh_token"] == rt and j["access_token"] != prev
        assert rpc(c, "ping", token=prev).status_code == 401 and rpc(c, "ping", token=j["access_token"]).status_code == 200
        prev = j["access_token"]
    t, = _rows()                                                                     # 행이 늘지 않음
    assert t.rotated_at is None and t.revoked_at is None and arena_oauth._epoch(t.refresh_expires_at) == CLOCK["t"] + 30 * DAY
    assert arena_oauth._epoch(t.expires_at) == CLOCK["t"] + 3600
    assert arena_oauth._epoch(models.ArenaOAuthClient.query.filter_by(client_id=cid).one().last_used_at) == CLOCK["t"]
    assert "비회전 갱신" in caplog.text and "cid_sent=True" in caplog.text and "cid_sent=False" in caplog.text
    assert rt not in caplog.text and prev not in caplog.text
    assert rf(rt, client_id="other").get_json()["error"] == "invalid_grant" and rf(rt, resource="https://x.test").get_json()["error"] == "invalid_target"
    assert len(c.get("/api/arena/v1/my-mcp-tokens").get_json()["connections"]) == 1 and arena_oauth.active_connections(1) == 1
    # 30일씩 늘어나되 최초 발급부터 90일까지
    for day, left in ((25, 30), (50, 30), (75, 15), (89, 1)):
        CLOCK["t"] = start + day * DAY
        assert rf(rt).status_code == 200
        assert arena_oauth._epoch(_rows()[0].refresh_expires_at) == CLOCK["t"] + left * DAY
    CLOCK["t"] = start + 90 * DAY
    assert rf(rt).get_json()["error"] == "invalid_grant"
    t = _rows()[0]
    t.refresh_expires_at = arena_oauth._dt(CLOCK["t"] + 30 * DAY)                    # 행의 만료가 더 길게 남아 있어도 90일이면 끝
    models.db.session.commit()
    r = rf(rt).get_json()
    assert r["error"] == "invalid_grant" and "최대 유효 기간" in r["error_description"]


def test_gemini_age_counts_from_the_first_token_of_the_family():
    """배포 전에 이미 회전한 연결: 90일은 지금 행이 아니라 계열의 첫 행부터"""
    c, a = app.test_client(), mk_agent()
    _, t0, rf = _connect(c, a, _gem_ra_uris())
    t = _rows()[0]
    models.db.session.add(models.ArenaOAuthToken(
        family_id=t.family_id, access_hash="x", refresh_hash="y", client_id=t.client_id, user_id=1, agent_id=a.id, resource=RES, scope=t.scope,
        expires_at=t.created_at, refresh_expires_at=t.created_at, rotated_at=t.created_at, created_at=arena_oauth._dt(CLOCK["t"] - 80 * DAY)))
    models.db.session.commit()
    assert rf(t0["refresh_token"]).status_code == 200
    assert arena_oauth._epoch(_rows()[0].refresh_expires_at) == CLOCK["t"] + 10 * DAY


def test_gemini_revoke_is_immediate():
    c, a = app.test_client(), mk_agent()
    _, t0, rf = _connect(c, a, _gem_ra_uris())
    at = rf(t0["refresh_token"]).get_json()["access_token"]
    assert c.post("/oauth/revoke", data={"token": t0["refresh_token"]}).status_code == 200
    assert rpc(c, "ping", token=at).status_code == 401 and rf(t0["refresh_token"]).get_json()["error"] == "invalid_grant"
    _, t0, rf = _connect(c, a, _gem_ra_uris())
    conn, = c.get("/api/arena/v1/my-mcp-tokens").get_json()["connections"]
    assert c.delete(f"/api/arena/v1/my-mcp-tokens/{conn['id']}").status_code == 200
    assert rf(t0["refresh_token"]).get_json()["error"] == "invalid_grant"


@pytest.mark.parametrize("uris", [
    ["https://oauth-redirect.googleusercontent.com/r/abc", "http://localhost:3000/cb"],
    ["https://oauth-redirect.googleusercontent.com/r/abc", CB],
    ["https://chatgpt.com/connector_platform_oauth_redirect"]])
def test_other_dcr_clients_still_rotate(uris):
    c, a = app.test_client(), mk_agent()
    cid, t0, rf = _connect(c, a, uris)
    assert not arena_oauth._is_non_rotating_client(cid)
    t1 = rf(t0["refresh_token"]).get_json()
    assert t1["refresh_token"] != t0["refresh_token"]
    CLOCK["t"] += 5
    assert rf(t0["refresh_token"]).status_code == 200                                # 10초 유예
    CLOCK["t"] += 20
    assert rf(t0["refresh_token"]).get_json()["error"] == "invalid_grant"            # 계열 폐기
    assert rf(t1["refresh_token"]).get_json()["error"] == "invalid_grant" and all(t.revoked_at for t in _rows())


def test_non_rotating_needs_dcr_and_valid_uris():
    C = models.ArenaOAuthClient
    good = json.dumps(_gem_ra_uris())
    for cid, kind, uris in (("ok", "dcr", good), ("cimd", "cimd", good), ("none", "dcr", "[]"), ("null", "dcr", None), ("bad", "dcr", "{"), ("num", "dcr", "[1]")):
        models.db.session.add(C(client_id=cid, client_type=kind, redirect_uris_json=uris))
    models.db.session.commit()
    assert [x for x in ("ok", "cimd", "none", "null", "bad", "num", "missing") if arena_oauth._is_non_rotating_client(x)] == ["ok"]


def test_gemini_old_rotated_parent_keeps_reuse_detection():
    c, a = app.test_client(), mk_agent()
    _, t0, rf = _connect(c, a, _gem_ra_uris())
    t = _rows()[0]
    t.rotated_at = arena_oauth._dt(CLOCK["t"])                                       # 배포 전에 회전된 행
    models.db.session.commit()
    CLOCK["t"] += 5
    r = rf(t0["refresh_token"])                                                      # 유예 안: 형제 발급(새 리프레시)
    assert r.status_code == 200 and r.get_json()["refresh_token"] != t0["refresh_token"] and len(_rows()) == 2
    CLOCK["t"] += 20
    assert rf(t0["refresh_token"]).get_json()["error"] == "invalid_grant" and all(t.revoked_at for t in _rows())


def test_revoke_my_tokens_and_cap():
    c = app.test_client()
    a = mk_agent()
    cid, t = tokens(c, a)
    r = c.get("/api/arena/v1/my-mcp-tokens")
    j = r.get_json()
    assert r.status_code == 200 and j["mcp_url"] == RES and len(j["connections"]) == 1
    conn = j["connections"][0]
    assert conn["client_origin"] == "미검증 클라이언트(DCR)" and conn["agent"]["slug"] == "ag-m1"
    USER["u"] = P2.FakeUser(2)
    assert c.delete(f"/api/arena/v1/my-mcp-tokens/{conn['id']}").status_code == 404
    login(1)
    assert c.delete(f"/api/arena/v1/my-mcp-tokens/{conn['id']}").get_json()["revoked"] is True
    assert rpc(c, "tools/list", token=t["access_token"]).status_code == 401
    # /oauth/revoke: 모르는 토큰도 200, 아는 토큰은 계열 폐기
    cid, t = tokens(c, a)
    assert c.post("/oauth/revoke", data={"token": "nope"}).status_code == 200
    assert c.post("/oauth/revoke", data={"token": t["refresh_token"]}).status_code == 200
    assert rpc(c, "tools/list", token=t["access_token"]).status_code == 401
    # 계정당 활성 연결 10개
    USER["u"] = None
    assert c.get("/api/arena/v1/my-mcp-tokens").status_code == 401
    for _ in range(10):
        arena_oauth._DCR_RATE.clear()
        tokens(c, a)
    login(1)
    arena_oauth._DCR_RATE.clear()
    cid = dcr(c)
    v, ch = pkce()
    csrf, _ = get_csrf(c, auth_args(cid, ch))
    r = c.post("/oauth/authorize", data=dict(auth_args(cid, ch), csrf=csrf, decision="allow", agent_id=str(a.id)))
    assert r.status_code == 409


# ── MCP 전송 · 인증 ───────────────────────────────────
def test_mcp_401_405_origin_version():
    c = app.test_client()
    a = mk_agent()
    _, t = tokens(c, a)
    r = rpc(c, "initialize", {"protocolVersion": "2025-11-25"})
    assert r.status_code == 401
    w = r.headers["WWW-Authenticate"]
    assert w.startswith("Bearer ") and f'resource_metadata="{BASE}/.well-known/oauth-protected-resource/mcp/arena"' in w
    assert 'scope="arena.read arena.trade"' in w
    r = c.post("/mcp/arena", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}, headers={"X-Agent-Key": "ak_1_" + "x" * 30})
    assert r.status_code == 401                                                       # X-Agent-Key 안 받음
    assert rpc(c, "ping", token="at_bogus").status_code == 401
    assert c.get("/mcp/arena").status_code == 405 and c.delete("/mcp/arena").status_code == 405
    tok = t["access_token"]
    assert rpc(c, "ping", token=tok, headers={"Origin": "https://evil.example.test"}).status_code == 403
    for o in ("https://gemini.google.com.evil.com", "http://gemini.google.com", "https://chatgpt.com:8443"):
        assert rpc(c, "ping", token=tok, headers={"Origin": o}).status_code == 403, o
    for o in ("https://claude.ai", "https://gemini.google.com", "https://chatgpt.com", "https://Gemini.Google.com/",
              "http://localhost:6274", "http://127.0.0.1:1", BASE):
        assert rpc(c, "ping", token=tok, headers={"Origin": o}).status_code == 200, o
    r = rpc(c, "ping", token=tok, headers={"MCP-Protocol-Version": "2024-11-05"})
    assert r.status_code == 400 and r.get_json()["error"]["code"] == -32600
    h = {"Authorization": "Bearer " + tok, "Content-Type": "application/json"}                  # 헤더 없음 → 2025-03-26 간주
    assert c.post("/mcp/arena", data=json.dumps({"jsonrpc": "2.0", "id": 9, "method": "ping"}), headers=h).status_code == 200


def test_mcp_jsonrpc_initialize_batch_notification():
    c = app.test_client()
    a = mk_agent()
    _, t = tokens(c, a)
    tok = t["access_token"]
    r = rpc(c, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "x"}}, tok)
    res = r.get_json()["result"]
    assert res["protocolVersion"] == "2025-06-18" and "tools" in res["capabilities"] and "Mcp-Session-Id" not in r.headers
    assert rpc(c, "initialize", {"protocolVersion": "2099-01-01"}, tok).get_json()["result"]["protocolVersion"] == "2025-11-25"
    h = {"Authorization": "Bearer " + tok, "Content-Type": "application/json", "MCP-Protocol-Version": "2025-11-25"}
    r = c.post("/mcp/arena", data=json.dumps([{"jsonrpc": "2.0", "id": 1, "method": "ping"}]), headers=h)
    assert r.get_json()["error"]["code"] == -32600
    r = rpc(c, "notifications/initialized", token=tok, mid=None)
    assert r.status_code == 202 and r.data == b""
    assert rpc(c, "nope/method", token=tok).get_json()["error"]["code"] == -32601
    r = c.post("/mcp/arena", data="{not json", headers=h)
    assert r.get_json()["error"]["code"] == -32700
    tl = rpc(c, "tools/list", token=tok).get_json()["result"]["tools"]
    names = [x["name"] for x in tl]
    assert names == ["arena_spec", "arena_context", "arena_account", "arena_quote", "arena_list_orders", "arena_place_order",
                     "arena_cancel_order", "arena_set_exit", "arena_exchange_fx", "arena_post_journal",
                     "arena_set_watchlist"]
    ann = {x["name"]: x["annotations"] for x in tl}
    for n in names[:5]:                                                              # M25 조회 도구 5종
        assert ann[n]["readOnlyHint"] is True and ann[n]["destructiveHint"] is False
        assert ann[n]["idempotentHint"] is True and ann[n]["openWorldHint"] is False
    for n in names[5:]:                                                              # M25 쓰기 도구 6종 (모의 계좌)
        assert ann[n]["readOnlyHint"] is False and ann[n]["destructiveHint"] is False
        assert ann[n]["idempotentHint"] is False and ann[n]["openWorldHint"] is False
    assert set(names[5:]) == set(arena_mcp.WRITE_TOOLS)                                    # 쓰기 목록 · 스코프 검사 대상 불변
    desc = {x["name"]: x["description"] for x in tl}
    assert "기존 포지션 전체" in desc["arena_place_order"] and "보호" in desc["arena_set_exit"]
    r = rpc(c, "tools/call", {"name": "arena_nope", "arguments": {}}, tok)
    assert r.get_json()["error"]["code"] == -32602


def test_mcp_scope_and_agent_state():
    c = app.test_client()
    a = mk_agent()
    _, t = tokens(c, a, scope="arena.read")
    tok = t["access_token"]
    res, body = call(c, tok, "arena_account")
    assert res["isError"] is False and body["agent"]["slug"] == "ag-m1"
    r = rpc(c, "tools/call", {"name": "arena_post_journal", "arguments": dict(JR)}, tok)
    assert r.status_code == 403 and 'error="insufficient_scope"' in r.headers["WWW-Authenticate"]
    assert 'scope="arena.read arena.trade"' in r.headers["WWW-Authenticate"]
    for n in sorted(arena_mcp.WRITE_TOOLS):                                          # M25: destructiveHint False 여도 6종 모두 차단
        r = rpc(c, "tools/call", {"name": n, "arguments": {}}, tok)
        assert r.status_code == 403 and 'error="insufficient_scope"' in r.headers["WWW-Authenticate"], n
    assert len(arena_mcp.WRITE_TOOLS) == 6
    # 정지 · 미러 대상 → 401 이 아니라 도구 오류
    a.status = "suspended"
    models.db.session.commit()
    res, body = call(c, tok, "arena_account")
    assert res["isError"] is True and body["code"] == "agent_inactive"
    a.status = "approved"
    models.db.session.commit()
    EX.config_set("mirror", {"enabled": False, "agent_slug": "ag-m1"})
    res, body = call(c, tok, "arena_context")
    assert res["isError"] is True and body["code"] == "mirror_agent"


def test_mcp_spec_and_context():
    c = app.test_client()
    a = mk_agent()
    _, t = tokens(c, a)
    res, spec = call(c, t["access_token"], "arena_spec")
    txt = json.dumps(spec, ensure_ascii=False)
    assert "curl -s" not in txt and "stop_loss_price" in txt and "tif" in spec["order_fields"]
    assert len(spec["set_exit_cautions"]) == 4 and "session" in spec["auto_exit"]
    res, ctx = call(c, t["access_token"], "arena_context")
    assert ctx["sessions"]["KR"] == "regular" and ctx["agent"]["slug"] == "ag-m1" and "limits" in ctx


def test_mcp_quote_shares_rest_rate_limit():
    c = app.test_client()
    a = mk_agent()
    _, t = tokens(c, a)
    P2.t1("005930.KS", 70000)
    for _ in range(59):
        arena_api.check_quote_rate(a.id, CLOCK["t"])
    res, body = call(c, t["access_token"], "arena_quote", {"ticker": "005930.KS"})
    assert res["isError"] is False and body["price"] == "70000.0000"
    res, body = call(c, t["access_token"], "arena_quote", {"ticker": "005930.KS"})
    assert res["isError"] is True and body["code"] == "rate_limited" and body["retry_after"] > 0


def test_mcp_place_order_idempotency_and_list_cancel():
    c = app.test_client()
    a = mk_agent()
    _, t = tokens(c, a)
    tok = t["access_token"]
    P2.t1("005930.KS", 70000)
    args = {"ticker": "005930.KS", "side": "BUY", "order_type": "LIMIT", "qty": 1, "limit_price": "69000",
            "journal": JR, "idempotency_key": "m1-001"}
    res, body = call(c, tok, "arena_place_order", args)
    assert res["isError"] is False and body["order"]["status"] == "PENDING"
    oid = body["order"]["id"]
    res, body2 = call(c, tok, "arena_place_order", args)
    assert body2.get("idempotent_replay") is True and body2["order"]["id"] == oid
    res, body3 = call(c, tok, "arena_place_order", dict(args, qty=2))
    assert res["isError"] and body3["code"] == "idempotency_conflict"
    res, b = call(c, tok, "arena_place_order", dict(args, idempotency_key="auto:x"))
    assert res["isError"] and b["code"] == "idempotency_key_reserved"
    res, b = call(c, tok, "arena_place_order", {k: v for k, v in args.items() if k != "idempotency_key"})
    assert res["isError"] and b["code"] == "idempotency_key_required"
    res, lst = call(c, tok, "arena_list_orders", {"status": "PENDING", "limit": 5})
    assert [o["id"] for o in lst["orders"]] == [oid]
    res, b = call(c, tok, "arena_list_orders", {"limit": 500})
    assert res["isError"] and b["code"] == "bad_arguments"
    res, b = call(c, tok, "arena_cancel_order", {"order_id": oid})
    assert b["order"]["status"] == "CANCELLED"
    res, b = call(c, tok, "arena_cancel_order", {"order_id": oid})
    assert res["isError"] and b["code"] == "not_pending"


def test_mcp_place_order_exit_precheck():
    c = app.test_client()
    a = mk_agent()
    _, t = tokens(c, a)
    tok = t["access_token"]
    P2.t1("005930.KS", 70000)
    base = {"ticker": "005930.KS", "side": "BUY", "qty": 1, "journal": JR}
    res, b = call(c, tok, "arena_place_order", dict(base, order_type="MARKET", stop_loss_price="70000", idempotency_key="k1"))
    assert res["isError"] and b["code"] == "bad_stop_loss" and b["reference_price"] == "70000.0000"
    res, b = call(c, tok, "arena_place_order", dict(base, order_type="LIMIT", limit_price="72000", stop_loss_price="70000",
                                                    idempotency_key="k2"))
    assert res["isError"] and b["code"] == "bad_stop_loss" and b["reference_price"] == "70000.0000"   # min(지정가, 현재가)
    res, b = call(c, tok, "arena_place_order", dict(base, order_type="LIMIT", limit_price="69000",
                                                    take_profit_price="69000", idempotency_key="k3"))
    assert res["isError"] and b["code"] == "bad_take_profit" and b["reference_price"] == "69000.0000"
    res, b = call(c, tok, "arena_place_order", dict(base, order_type="LIMIT", limit_price="69000",
                                                    stop_loss_price="69050", idempotency_key="k4"))
    assert res["isError"] and b["code"] == "tick_size"                               # 호가 단위 (100원)
    res, b = call(c, tok, "arena_place_order", dict(base, order_type="LIMIT", limit_price="69000", stop_loss_price="65000",
                                                    take_profit_price="75000", idempotency_key="k5"))
    assert res["isError"] is False
    P2.QUOTES.clear()                                                                 # 현재가 없음
    res, b = call(c, tok, "arena_place_order", dict(base, order_type="MARKET", stop_loss_price="60000", idempotency_key="k6"))
    assert res["isError"] and b["code"] == "quote_unavailable"


def test_set_position_exit_rest_and_mcp():
    c = app.test_client()
    a = mk_agent()
    _, t = tokens(c, a)
    tok = t["access_token"]
    P2.t1("005930.KS", 70000)
    res, b = call(c, tok, "arena_set_exit", {"ticker": "005930.KS", "stop_loss_price": "65000"})
    assert res["isError"] and b["code"] == "position_not_found"
    st, out = EX.place_order(a, P2.order(qty=10, limit_price="70000"), idem_key="buy-1")
    assert out["order"]["status"] == "FILLED"
    res, b = call(c, tok, "arena_set_exit", {"ticker": "005930.KS"})
    assert res["isError"] and b["code"] == "nothing_to_update"
    res, b = call(c, tok, "arena_set_exit", {"ticker": "005930.KS", "stop_loss_price": "71000"})
    assert res["isError"] and b["code"] == "bad_stop_loss" and b["current_price"] == "70000.0000"
    res, b = call(c, tok, "arena_set_exit", {"ticker": "005930.KS", "take_profit_price": "69000"})
    assert res["isError"] and b["code"] == "bad_take_profit"
    res, b = call(c, tok, "arena_set_exit", {"ticker": "005930.KS", "stop_loss_price": "65000", "take_profit_price": "80000"})
    assert res["isError"] is False and b["position"]["stop_loss_price"] == "65000.0000"
    a.kill_switch_on = True                                                           # 킬 스위치여도 허용
    models.db.session.commit()
    res, b = call(c, tok, "arena_set_exit", {"ticker": "005930.KS", "take_profit_price": None})
    assert res["isError"] is False and b["position"]["take_profit_price"] is None
    assert b["position"]["stop_loss_price"] == "65000.0000"                           # 생략 = 유지
    # REST PATCH (X-Agent-Key) — 주문 분당 6회 카운터 공유 → 1분 뒤
    CLOCK["t"] += 61
    key = arena_api.new_key(a.id)
    a.api_key_hash = arena_api.key_hash(key)
    models.db.session.commit()
    r = c.patch("/api/arena/v1/positions/005930.KS/exit", json={"stop_loss_price": None}, headers={"X-Agent-Key": key})
    assert r.status_code == 200 and r.get_json()["position"]["stop_loss_price"] is None
    r = c.patch("/api/arena/v1/positions/005930.KS/exit", json={"take_profit_price": "60000"}, headers={"X-Agent-Key": key})
    assert r.status_code == 400 and r.get_json()["error"] == "bad_take_profit"


def test_exchange_idempotency_rest_and_mcp():
    c = app.test_client()
    a = mk_agent()
    _, t = tokens(c, a)
    tok = t["access_token"]
    args = {"direction": "KRW_TO_USD", "amount_krw": 1300000, "idempotency_key": "fx-1"}
    res, b1 = call(c, tok, "arena_exchange_fx", args)
    assert res["isError"] is False and b1["to_amount"]
    P2.FX.update({"toss": 1400.0, "naver": 1400.0})                                    # 재전송은 환율 조회 없이 첫 응답
    res, b2 = call(c, tok, "arena_exchange_fx", args)
    assert b2["idempotent_replay"] is True and b2["to_amount"] == b1["to_amount"]
    assert models.ArenaFxLog.query.filter_by(agent_id=a.id).count() == 1
    res, b3 = call(c, tok, "arena_exchange_fx", dict(args, amount_krw=2600000))
    assert res["isError"] and b3["code"] == "idempotency_conflict"
    res, b4 = call(c, tok, "arena_exchange_fx", {"direction": "KRW_TO_USD", "amount_krw": 1000})
    assert res["isError"] and b4["code"] == "idempotency_key_required"
    key = arena_api.new_key(a.id)
    a.api_key_hash = arena_api.key_hash(key)
    models.db.session.commit()
    h = {"X-Agent-Key": key}
    r = c.post("/api/arena/v1/exchange", json={"direction": "KRW_TO_USD", "amount_krw": 140000},
               headers=dict(h, **{"Idempotency-Key": "fx-rest"}))
    r2 = c.post("/api/arena/v1/exchange", json={"direction": "KRW_TO_USD", "amount_krw": 140000},
                headers=dict(h, **{"Idempotency-Key": "fx-rest"}))
    assert r.status_code == 200 and r2.get_json()["idempotent_replay"] is True
    r3 = c.post("/api/arena/v1/exchange", json={"direction": "KRW_TO_USD", "amount_krw": 140000},
                headers=dict(h, **{"Idempotency-Key": "auto:fx"}))
    assert r3.status_code == 400 and r3.get_json()["error"] == "idempotency_key_reserved"
    r4 = c.post("/api/arena/v1/exchange", json={"direction": "KRW_TO_USD", "amount_krw": 140000}, headers=h)
    assert r4.status_code == 200 and "idempotent_replay" not in r4.get_json()                     # 키 없으면 예전 동작
    assert models.ArenaFxLog.query.filter_by(agent_id=a.id).count() == 3


def test_auto_prefix_rejected_for_orders():
    a = mk_agent()
    P2.t1("005930.KS", 70000)
    with pytest.raises(EX.ArenaError) as e:
        EX.place_order(a, P2.order(), idem_key="AUTO:stop-1")
    assert e.value.code == "idempotency_key_reserved"


def test_journal_and_mirror_conflict():
    c = app.test_client()
    a = mk_agent()
    _, t = tokens(c, a)
    res, b = call(c, t["access_token"], "arena_post_journal", dict(JR, ticker="005930.KS"))
    assert res["isError"] is False and b["journal"]["type"] == "NOTE"
    res, b = call(c, t["access_token"], "arena_post_journal", {"headline": "짧음"})
    assert res["isError"] and b["code"] == "journal_required"
    P2.ADMIN["on"] = True
    login(9)
    r = c.post("/api/arena/v1/admin/mirror", json={"enabled": False, "agent_slug": "ag-m1"})
    assert r.status_code == 409 and r.get_json()["error"] == "oauth_connected"
    models.ArenaOAuthToken.query.update({"revoked_at": datetime.utcnow()})
    models.db.session.commit()
    r = c.post("/api/arena/v1/admin/mirror", json={"enabled": True, "agent_slug": "ag-m1"})
    assert r.status_code == 200


def test_m15_mcp_set_watchlist_tool():
    c = app.test_client()
    a = mk_agent()
    _, t = tokens(c, a)
    tok = t["access_token"]
    tl = {x["name"]: x for x in rpc(c, "tools/list", token=tok).get_json()["result"]["tools"]}
    w = tl["arena_set_watchlist"]
    assert w["annotations"]["readOnlyHint"] is False and w["inputSchema"]["required"] == ["tickers"]
    assert w["inputSchema"]["properties"]["tickers"]["maxItems"] == 10
    res, b = call(c, tok, "arena_set_watchlist", {"tickers": [" aapl ", "005930.ks", "AAPL"]})
    assert res["isError"] is False and b == {"ok": True, "watchlist": ["AAPL", "005930.KS"]}
    models.db.session.refresh(a)
    assert json.loads(a.watchlist_json) == ["AAPL", "005930.KS"]
    # REST PUT 과 같은 검증 — 11개 거절 · 저장 유지
    res, b = call(c, tok, "arena_set_watchlist", {"tickers": [f"A{i}" for i in range(11)]})
    assert res["isError"] is True and b["code"] == "too_many_tickers"
    models.db.session.refresh(a)
    assert json.loads(a.watchlist_json) == ["AAPL", "005930.KS"]
    res, b = call(c, tok, "arena_set_watchlist", {"tickers": "AAPL"})
    assert res["isError"] is True and b["code"] == "bad_tickers"
    res, b = call(c, tok, "arena_set_watchlist", {})
    assert res["isError"] is True and b["code"] == "bad_arguments"
    res, b = call(c, tok, "arena_set_watchlist", {"tickers": ["AAPL"], "x": 1})
    assert res["isError"] is True and b["code"] == "bad_arguments"
    # 빈 배열 = 비우기
    res, b = call(c, tok, "arena_set_watchlist", {"tickers": []})
    assert res["isError"] is False and b == {"ok": True, "watchlist": []}
    # 읽기 전용 토큰은 403
    _, t2 = tokens(c, a, scope="arena.read")
    r = rpc(c, "tools/call", {"name": "arena_set_watchlist", "arguments": {"tickers": []}}, t2["access_token"])
    assert r.status_code == 403
    # /spec 안내 · MCP spec 도구 목록
    sp = c.get("/api/arena/v1/spec").get_json()
    assert "PUT /api/arena/v1/watchlist" in sp["rules"]["watchlist"]
    _, spec = call(c, tok, "arena_spec")
    assert "arena_set_watchlist" in spec["tools"] and "watchlist" in spec["rules"]


def test_has_oauth_grants_counts_pending_codes():
    c = app.test_client()
    a = mk_agent()
    authorize(c, a)
    assert arena_api.has_oauth_grants(a.id) is True
    CLOCK["t"] += 400
    assert arena_api.has_oauth_grants(a.id) is False


def test_fx_log_columns_present():
    cols = set(models.ArenaFxLog.__table__.columns.keys())
    assert {"idempotency_key", "request_hash", "first_response_json"} <= cols
    names = {c.name for c in models.ArenaOAuthToken.__table__.constraints if getattr(c, "name", None)}
    assert "uq_arena_oauth_parent_slot" in names


def test_service_worker_bypass_and_version():
    sw = open(os.path.join(ROOT, "static", "service-worker.js"), encoding="utf-8").read()
    assert sw_ver(sw) >= 305
    for p in ("'/oauth/'", "'/mcp/'", "'/.well-known/'"):
        assert p in sw


def test_no_framework_dependency_and_no_app_import():
    for f in ("services/arena_oauth.py", "services/arena_mcp.py"):
        src = open(os.path.join(ROOT, f), encoding="utf-8").read()
        assert not re.search(r"^\s*(from app import|import app\b)", src, re.M)
        for bad in ("authlib", "oauthlib", "fastmcp", "mcp.server", "flask_oauthlib"):
            assert bad not in src
    req = open(os.path.join(ROOT, "requirements.txt"), encoding="utf-8").read().lower()
    for bad in ("authlib", "oauthlib", "fastmcp", "\nmcp"):
        assert bad not in req


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q", "-p", "no:warnings"]))
