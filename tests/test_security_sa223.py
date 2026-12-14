"""sa-v223 보안 정비 — OAuth state(CSRF) · 로그아웃 Clear-Site-Data · 비로그인 속도 제한 · /api/analyze 티커 검증 ·
쿠키 설정 · 서비스 워커 개인 경로 (네트워크 없음).

Flask 테스트 클라이언트로 실제 라우트를 태운다. 외부 호출이 생길 자리(토큰 교환 · 시세 조회)는 가짜로 바꿔 둔다.
실행:  python tests/test_security_sa223.py      (저장소 루트에서 · pytest 도 가능)
"""
import os
import re
import sys
from urllib.parse import urlsplit, parse_qs

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
for k in ("BOT_SCHEDULER", "SECTORMAP_SCHEDULER", "SCREENER_SCHEDULER", "TRENDS_SCHEDULER"):
    os.environ.setdefault(k, "0")
os.environ.setdefault("DISCLOSURES_ENABLED", "0")
os.environ.setdefault("FLASK_SECRET_KEY", "test-only-key")

passed = failed = 0


def check(cond, msg):
    global passed, failed
    if cond:
        passed += 1
        print("✓", msg)
    else:
        failed += 1
        print("✗", msg)


import app as A
import auth as AU
from flask_login import UserMixin

A.app.config["TESTING"] = True
client = A.app.test_client()


# ── 1. OAuth state ─────────────────────────────────────────────────────────────
calls = []
_orig_post, _orig_get = AU.http.post, AU.http.get
AU.http.post = lambda *a, **k: calls.append(("post", a)) or (_ for _ in ()).throw(RuntimeError("no network"))
AU.http.get = lambda *a, **k: calls.append(("get", a)) or (_ for _ in ()).throw(RuntimeError("no network"))
try:
    for prov in ("google", "kakao"):
        c = A.app.test_client()
        r = c.get(f"/auth/{prov}")
        loc = r.headers.get("Location", "")
        st = (parse_qs(urlsplit(loc).query).get("state") or [""])[0]
        with c.session_transaction() as s:
            saved = s.get(f"oauth_state_{prov}")
        check(r.status_code == 302 and len(st) >= 24 and st == saved, f"{prov}: 로그인 시작 때 state 를 세션에 저장하고 공급자 주소에 붙임")

        calls.clear()
        r = c.get(f"/auth/{prov}/callback?code=abc")                    # state 없음
        check(r.status_code == 400 and not calls, f"{prov}: state 없는 콜백 400 · 토큰 교환 안 함")

        c.get(f"/auth/{prov}")
        calls.clear()
        r = c.get(f"/auth/{prov}/callback?code=abc&state=forged-value")  # 다른 값
        check(r.status_code == 400 and not calls, f"{prov}: state 불일치 콜백 400 · 토큰 교환 안 함")
        with c.session_transaction() as s:
            check(f"oauth_state_{prov}" not in s, f"{prov}: 실패해도 state 는 1회용으로 지워짐")

        c2 = A.app.test_client()
        r = c2.get(f"/auth/{prov}/callback?code=abc&state={st}")          # 다른 브라우저(세션 없음)
        check(r.status_code == 400, f"{prov}: 세션에 state 가 없는 브라우저는 400")

        c.get(f"/auth/{prov}")
        with c.session_transaction() as s:
            good = s.get(f"oauth_state_{prov}")
        calls.clear()
        r = c.get(f"/auth/{prov}/callback?code=abc&state={good}")         # 일치 → 토큰 교환 시도 (가짜 실패 → / 로)
        check(r.status_code == 302 and calls and calls[0][0] == "post", f"{prov}: state 일치하면 통과해 토큰 교환 단계로")
        calls.clear()
        r = c.get(f"/auth/{prov}/callback?code=abc&state={good}")         # 같은 state 재사용
        check(r.status_code == 400 and not calls, f"{prov}: 같은 state 재사용은 400")
finally:
    AU.http.post, AU.http.get = _orig_post, _orig_get


# ── 2. 로그아웃 Clear-Site-Data ───────────────────────────────────────────────
r = client.get("/auth/logout")
check(r.status_code == 302 and r.headers.get("Clear-Site-Data") == '"cache"', "로그아웃 응답에 Clear-Site-Data: \"cache\"")


# ── 3. 쿠키 · CORS · debug 설정 ───────────────────────────────────────────────
cfg = A.app.config
check(cfg.get("SESSION_COOKIE_HTTPONLY") is True and cfg.get("SESSION_COOKIE_SAMESITE") == "Lax"
      and cfg.get("REMEMBER_COOKIE_HTTPONLY") is True and cfg.get("REMEMBER_COOKIE_SAMESITE") == "Lax",
      "세션 · remember 쿠키 HttpOnly + SameSite=Lax")
check(bool(cfg.get("SESSION_COOKIE_SECURE")) == bool(A._COOKIE_SECURE), "Secure 는 운영(HTTPS)일 때만")
r = client.get("/static/manifest.json", headers={"Origin": "https://evil.example"})
check(r.headers.get("Access-Control-Allow-Origin") in (None, A._base_origin()), "다른 출처에 CORS 허용 안 함")
src = open(os.path.join(ROOT, "app.py"), encoding="utf-8").read()
check("debug=True" not in src and 'os.environ.get("FLASK_DEBUG") == "1"' in src, "app.run debug 는 FLASK_DEBUG=1 일 때만")


# ── 4. 비로그인 속도 제한 ─────────────────────────────────────────────────────
A._RL_HITS.clear()
codes = [client.get("/api/analyze?ticker=BAD!", environ_base={"REMOTE_ADDR": "203.0.113.7"}).status_code
         for _ in range(21)]
check(codes[:20] == [400] * 20 and codes[20] == 429, "비로그인 /api/analyze 1분 20회까지, 21번째 429")
r = client.get("/api/analyze?ticker=BAD!", environ_base={"REMOTE_ADDR": "203.0.113.7"})
j = r.get_json() or {}
check(r.status_code == 429 and "로그인" in (j.get("error") or "") and int(r.headers.get("Retry-After", "0")) >= 1,
      "429 응답은 한국어 안내 + Retry-After")
check(client.get("/api/analyze?ticker=BAD!", environ_base={"REMOTE_ADDR": "198.51.100.9"}).status_code == 400,
      "다른 IP 는 영향 없음 (sa-v233: 접속 주소 remote_addr 기준)")
check(client.get("/api/chart?ticker=", environ_base={"REMOTE_ADDR": "203.0.113.7"}).status_code == 400,
      "경로별로 따로 셈 (/api/chart 는 별도 창)")
codes = [client.get("/api/analyze/extra?ticker=", environ_base={"REMOTE_ADDR": "203.0.113.8"}).status_code for _ in range(7)]
check(codes[:6] == [400] * 6 and codes[6] == 429, "비로그인 /api/analyze/extra 1분 6회까지, 7번째 429")
check(client.get("/api/search?q=", environ_base={"REMOTE_ADDR": "203.0.113.7"}).status_code != 429,
      "제한 대상이 아닌 API 는 그대로")

# 하루 30회: 1분 창을 넘겨 가며 기록
A._RL_HITS.clear()
t0 = 1_000_000.0
res = [A.rate_limit_hit("ip-day", "/api/analyze/extra", now=t0 + i * 61) for i in range(31)]
check(all(x is None for x in res[:30]) and res[30] and res[30][0] == "day", "/api/analyze/extra 하루 30회 뒤 day 제한")
check(A.rate_limit_hit("ip-day", "/api/analyze/extra", now=t0 + 86400 + 1) is None, "하루가 지나면 다시 허용")
check(A.rate_limit_hit("ip-min", "/api/analyze", now=t0) is None and A.rate_limit_hit("x", "/api/screener", now=t0) is None,
      "규칙 없는 경로는 기록도 안 함")

# 키 5,000개 상한
A._RL_HITS.clear()
for i in range(A._RL_MAX_KEYS + 50):
    A.rate_limit_hit(f"10.{i // 65536}.{i // 256 % 256}.{i % 256}", "/api/compare", now=t0 + i * 0.001)
check(len(A._RL_HITS) <= A._RL_MAX_KEYS, f"IP 키 {A._RL_MAX_KEYS}개 넘으면 오래된 것부터 정리 ({len(A._RL_HITS)})")


class _FakeUser(UserMixin):
    id = 987654321


_orig_loader = A.login_manager._user_callback
A.login_manager._user_callback = lambda uid: _FakeUser() if str(uid) == "987654321" else None
try:
    A._RL_HITS.clear()
    lc = A.app.test_client()
    with lc.session_transaction() as s:
        s["_user_id"] = "987654321"
        s["_fresh"] = True
    codes = [lc.get("/api/analyze?ticker=BAD!", environ_base={"REMOTE_ADDR": "203.0.113.7"}).status_code for _ in range(30)]
    check(codes == [400] * 30, "로그인 사용자는 IP 제한 없음 (sa-v233 계정 한도 분당 30회 안 · 소유자 미설정 로컬은 면제)")
    codes = [lc.get("/api/analyze/extra?ticker=", environ_base={"REMOTE_ADDR": "203.0.113.7"}).status_code for _ in range(10)]
    check(codes == [400] * 10, "로그인 사용자는 /api/analyze/extra 도 제한 없음")
finally:
    A.login_manager._user_callback = _orig_loader


# ── 5. /api/analyze 티커 검증 ─────────────────────────────────────────────────
A._RL_HITS.clear()
seen = []
_orig_cache_get, _orig_aic_get, _orig_df = A._analyze_cache_get, A.ai_cache.get, A._get_price_df
A._analyze_cache_get = lambda key: seen.append(key[0]) or None
A.ai_cache.get = lambda *a, **k: None
A._get_price_df = lambda *a, **k: (None, None)          # 외부 시세 조회 대신 '데이터 없음'
try:
    for bad in ("BAD!", "<script>", "AAA%20BBB", "A" * 31, "../../etc", "삼성전자"):
        seen.clear()
        r = client.get("/api/analyze", query_string={"ticker": bad}, environ_base={"REMOTE_ADDR": "192.0.2.1"})
        check(r.status_code == 400 and not seen, f"비정상 티커 {bad[:12]!r} → 400 · 캐시 · 외부 조회 없음")
    for good in ("005930.KS", "035720.KQ", "0023A0.KS", "8058.T", "0700.HK", "BRK-B", "^KS11", "KRW=X", "aapl"):
        seen.clear()
        r = client.get("/api/analyze", query_string={"ticker": good}, environ_base={"REMOTE_ADDR": "192.0.2.2"})
        check(r.status_code != 400 and seen == [good.upper()], f"정상 티커 {good} 는 검증 통과 ({r.status_code})")
finally:
    A._analyze_cache_get, A.ai_cache.get, A._get_price_df = _orig_cache_get, _orig_aic_get, _orig_df
A._RL_HITS.clear()


# ── 6. 서비스 워커 ────────────────────────────────────────────────────────────
sw = open(os.path.join(ROOT, "static", "service-worker.js"), encoding="utf-8").read()
_cv = re.search(r"const CACHE_VERSION = 'sa-v(\d+)';", sw)
check(_cv and int(_cv.group(1)) >= 223, "서비스 워커 캐시 버전 sa-v223 이상")
m = re.search(r"PRIVATE_PREFIXES\s*=\s*\[(.*?)\]", sw, re.S)
pref = re.findall(r"'([^']+)'", m.group(1)) if m else []
check(pref[:8] == ['/api/portfolio', '/api/trading', '/api/me', '/api/watchlist', '/api/alerts', '/api/admin', '/api/push', '/api/bots/'],
      "개인 경로 8개 목록 유지 (sa-v233 에서 뒤에 추가)")
i_priv, i_api = sw.find("if (isPrivate(url.pathname))"), sw.find("url.pathname.startsWith('/api/')")
check(0 < i_priv < i_api, "개인 경로 분기가 API 캐시 분기보다 먼저")
check("RUNTIME_MAX   = 50" in sw and "trimCache(RUNTIME_CACHE, RUNTIME_MAX)" in sw
      and "caches.open(RUNTIME_CACHE).then((c) => c.put(req, copy))" not in sw,
      "런타임 캐시 저장은 모두 putRuntime(상한 50) 경유")

# ── 7. CDN SRI ────────────────────────────────────────────────────────────────
for t in ("index", "ai_bots", "screener", "trading"):
    html = open(os.path.join(ROOT, "templates", f"{t}.html"), encoding="utf-8").read()
    tag = re.search(r'<script src="https://cdn\.jsdelivr\.net/npm/lightweight-charts@4\.1\.3/[^>]*>', html)
    check(bool(tag) and 'integrity="sha384-' in tag.group(0) and 'crossorigin="anonymous"' in tag.group(0),
          f"{t}.html lightweight-charts SRI")


def test_all_checks_passed():
    assert failed == 0, f"{failed} checks failed"


if __name__ == "__main__":
    print(f"\n{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
