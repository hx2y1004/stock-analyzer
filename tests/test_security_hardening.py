"""sa-v233 보안 하드닝 — 인증 이메일 · 웹 푸시 SSRF · 서비스 워커 · 속도 제한 · 입력 검증 · 보안 헤더 (네트워크 없음).

실행:  python tests/test_security_hardening.py      (저장소 루트에서 · pytest 도 가능)
"""
import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for k in ("BOT_SCHEDULER", "SECTORMAP_SCHEDULER", "SCREENER_SCHEDULER", "TRENDS_SCHEDULER"):
    os.environ.setdefault(k, "0")
os.environ.setdefault("DISCLOSURES_ENABLED", "0")
os.environ.setdefault("FLASK_SECRET_KEY", "test-only-key")

import app as A
import auth
import services.webpush as WP
from models import db, User, Holding, PaperHolding

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
passed = failed = 0


def check(cond, msg):
    global passed, failed
    if cond:
        passed += 1
        print("✓", msg)
    else:
        failed += 1
        print("✗", msg)


# ── 1) 인증된 이메일만 ─────────────────────────────────────────────────────────
ve = auth._verified_email
check(ve("google", {"email": "a@example.com", "verified_email": True}) == "a@example.com", "Google verified_email=True → 저장")
check(ve("google", {"email": "a@example.com", "verified_email": False}) == "", "Google verified_email=False → ''")
check(ve("google", {"email": "a@example.com"}) == "" and ve("google", {"email": "a@example.com", "verified_email": "true"}) == "",
      "Google 누락 · 문자열 'true' → ''")
check(ve("kakao", {"email": "k@example.com", "is_email_verified": True, "is_email_valid": True}) == "k@example.com",
      "Kakao 인증 · 유효 둘 다 True → 저장")
check(ve("kakao", {"email": "k@example.com", "is_email_verified": True, "is_email_valid": False}) == ""
      and ve("kakao", {"email": "k@example.com", "is_email_verified": False, "is_email_valid": True}) == ""
      and ve("kakao", {"email": "k@example.com", "is_email_verified": True}) == "", "Kakao 하나라도 False · 누락 → ''")
check(ve("naver", {"email": "x", "verified_email": True}) == "" and ve("google", None) == "", "모르는 공급자 · 잘못된 입력 → ''")
src = open(os.path.join(ROOT, "auth.py"), encoding="utf-8").read()
check(src.count('_verified_email("google", info)') == 1 and src.count('_verified_email("kakao", account)') == 1
      and 'email=info.get("email"' not in src and 'email=account.get("email"' not in src, "신규 가입 2곳만 헬퍼 사용 (기존 사용자 email 갱신 코드 없음)")

# ── 2) 웹 푸시 endpoint 화이트리스트 ───────────────────────────────────────────
ok = WP.is_allowed_push_endpoint
for u in ("https://fcm.googleapis.com/fcm/send/abc", "https://web.push.apple.com/QH1",
          "https://updates.push.services.mozilla.com/wpush/v2/x", "https://wns2.notify.windows.com/w/?token=x",
          "https://wns2-par02p.notify.windows.com/w/?token=x", "https://FCM.googleapis.com:443/fcm/send/a",
          "https://android.googleapis.com/gcm/send/a", "https://api.push.apple.com/3/device/x"):
    check(ok(u), f"허용: {u}")
for u in ("http://fcm.googleapis.com/fcm/send/a", "https://127.0.0.1/fcm", "https://evil.com/fcm.googleapis.com",
          "https://fcm.googleapis.com:8443/x", "https://user@fcm.googleapis.com/x", "https://user:pw@fcm.googleapis.com/x",
          "https://fcm.googleapis.com.evil.com/x", "https://evilfcm.googleapis.com.attacker.io/x", "https://notfcm.googleapis.com/x",
          "https://169.254.169.254/latest", "https://localhost/x", "https://fcm.googleapis.com\\@evil.com/x",
          "https://fcm.googleapis.com:abc/x", "https://fcm.googleapis.com/" + "a" * 1000, "", None):
    check(not ok(u), f"차단: {str(u)[:60]}")
check(not ok("https://evilnotify.windows.com/x"), "접미사는 점 경계에서만 (evilnotify.windows.com 차단)")


class FakeQ:
    def filter_by(self, **k):
        return self

    def first(self):
        return None


WP_saved = dict(WP.D)
WP.D.update({"PushSubscription": SimpleNamespace(query=FakeQ()), "db": SimpleNamespace(session=None)})
row, err = WP.save_subscription(1, {"endpoint": "https://evil.example.com/push", "keys": {"p256dh": "x" * 40, "auth": "y" * 16}})
check(row is None and err == "지원하지 않는 푸시 서버 주소입니다", "save_subscription: 허용 밖 주소 → (None, 안내 문구)")
row, err = WP.save_subscription(1, {"endpoint": "https://fcm.googleapis.com/x", "keys": {"p256dh": "x", "auth": "y"}})
check(row is None and err == "구독 정보가 올바르지 않습니다", "키 형식 검사는 그대로 먼저")
WP.D.clear()
WP.D.update(WP_saved)

# ── 3) 서비스 워커 ─────────────────────────────────────────────────────────────
sw = open(os.path.join(ROOT, "static", "service-worker.js"), encoding="utf-8").read()
check("'/api/notifications'" in sw and "'/api/signal-subscription'" in sw, "PRIVATE_PREFIXES: 알림 · 신호 구독 추가")
import re as _re
_cv = _re.search(r"const CACHE_VERSION = 'sa-v(\d+)';", sw)
check(_cv and int(_cv.group(1)) >= 233, "CACHE_VERSION sa-v233 이상")

# ── 4) 속도 제한 · IP ──────────────────────────────────────────────────────────
A._RL_HITS.clear()
t0 = 1_000_000.0
r = [A.rate_limit_hit("u:7", "/api/portfolio/parse-import", now=t0 + i, rules_map=A._AUTH_RL_RULES) for i in range(6)]
check(r[:5] == [None] * 5 and r[5] and r[5][0] == "min", "로그인 일반 사용자: 잔고 가져오기 분당 5회 뒤 차단")
check(A.rate_limit_hit("u:8", "/api/portfolio/parse-import", now=t0 + 6, rules_map=A._AUTH_RL_RULES) is None, "계정별 독립")
check(A.rate_limit_hit("1.2.3.4", "/api/portfolio/parse-import", now=t0) is None, "비로그인 규칙(_RL_RULES)엔 잔고 가져오기 없음")
A._RL_HITS.clear()
day = [A.rate_limit_hit("u:9", "/api/portfolio/parse-import", now=t0 + i * 61, rules_map=A._AUTH_RL_RULES) for i in range(21)]
check(day[:20] == [None] * 20 and day[20][0] == "day", "하루 20회 상한")
check(A._AUTH_RL_RULES["/api/analyze"] == (("min", 60, 30), ("day", 86400, 300))
      and A._AUTH_RL_RULES["/api/analyze/extra"] == (("min", 60, 15), ("day", 86400, 150)), "로그인 한도 값")
A._RL_HITS.clear()

with A.app.test_request_context("/x", headers={"X-Forwarded-For": "6.6.6.6, 7.7.7.7"}, environ_base={"REMOTE_ADDR": "10.0.0.5"}):
    check(A._client_ip() == "10.0.0.5", "_client_ip: 위조 가능한 X-Forwarded-For 무시 · remote_addr 사용")

from werkzeug.middleware.proxy_fix import ProxyFix
seen = {}


def inner(environ, start_response):
    seen["ip"] = environ.get("REMOTE_ADDR")
    start_response("200 OK", [])
    return [b""]


ProxyFix(inner, x_for=1, x_proto=1, x_host=1)({"REMOTE_ADDR": "127.0.0.1", "HTTP_X_FORWARDED_FOR": "6.6.6.6, 203.0.113.9",
                                               "wsgi.url_scheme": "http", "REQUEST_METHOD": "GET", "PATH_INFO": "/"}, lambda *a: None)
check(seen["ip"] == "203.0.113.9", "ProxyFix(x_for=1): 프록시가 붙인 마지막 값만 신뢰 (요청자 위조 앞 값 무시)")
appsrc = open(os.path.join(ROOT, "app.py"), encoding="utf-8").read()
check("ProxyFix(app.wsgi_app, x_for=_hops, x_proto=_hops, x_host=_hops)" in appsrc and "if IS_PRODUCTION:" in appsrc,
      "운영에서만 ProxyFix 적용 (기본 1단)")

# 요청 경로: 소유자 면제 vs 일반 사용자 계정 한도
client = A.app.test_client()
with A.app.app_context():
    users = []
    for pid in ("sec233-a", "sec233-b"):
        u = User.query.filter_by(provider="test", provider_id=pid).first()
        if not u:
            u = User(provider="test", provider_id=pid, name="t", email="")
            db.session.add(u)
            db.session.commit()
        users.append(u.id)
ua, ub = users


def login(c, uid):
    with c.session_transaction() as s:
        s["_user_id"] = str(uid)
        s["_fresh"] = True


saved_env = {k: os.environ.get(k) for k in ("TOSS_OWNER_USER_IDS", "TOSS_OWNER_EMAIL")}
os.environ["TOSS_OWNER_USER_IDS"] = str(ua)
os.environ.pop("TOSS_OWNER_EMAIL", None)
saved_rules = dict(A._AUTH_RL_RULES)
A._AUTH_RL_RULES["/api/analyze"] = (("min", 60, 2),)       # 요청 2번 넘기면 차단 (실제 분석은 티커 검증 400 에서 끝남)
try:
    A._RL_HITS.clear()
    c1 = A.app.test_client()
    login(c1, ub)
    codes = [c1.get("/api/analyze?ticker=").status_code for _ in range(3)]
    r3 = c1.get("/api/analyze?ticker=")
    check(codes[:2] != [429, 429] and codes[2] == 429 and r3.status_code == 429 and r3.headers.get("Retry-After")
          and r3.headers.get("Cache-Control") == "no-store" and r3.get_json().get("rate_limited") is True,
          f"일반 로그인 사용자: 계정 한도 초과 → 429 · Retry-After · no-store ({codes})")
    c2 = A.app.test_client()
    login(c2, ua)
    oc = [c2.get("/api/analyze?ticker=").status_code for _ in range(4)]
    check(429 not in oc, f"소유자(TOSS_OWNER_USER_IDS) 면제 ({oc})")
    A._RL_HITS.clear()
    c3 = A.app.test_client()
    an = [c3.get("/api/analyze?ticker=", environ_base={"REMOTE_ADDR": "198.51.100.7"}).status_code for _ in range(21)]
    check(an[20] == 429 and 429 not in an[:20], "비로그인: 기존 IP 분당 20회 그대로")
    an2 = c3.get("/api/analyze?ticker=", environ_base={"REMOTE_ADDR": "198.51.100.7"}, headers={"X-Forwarded-For": "1.1.1.1"})
    check(an2.status_code == 429, "X-Forwarded-For 를 바꿔도 같은 접속 주소면 계속 차단")
finally:
    A._AUTH_RL_RULES.clear()
    A._AUTH_RL_RULES.update(saved_rules)
    A._RL_HITS.clear()
    for k, v in saved_env.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v

# ── 5) NaN · Infinity 입력 거부 ────────────────────────────────────────────────
fn = A._finite_num
check(fn("3") == 3.0 and fn(2.5) == 2.5 and fn(0) == 0.0, "_finite_num: 정상 숫자")
check(all(fn(v) is None for v in ("nan", "NaN", "inf", "-Infinity", float("nan"), float("inf"), "abc", None, True, [])),
      "_finite_num: NaN · inf · 문자 · None · bool 거부")
cu = A.app.test_client()
login(cu, ub)
H = {"Content-Type": "application/json"}
for body in ('{"ticker":"AAPL","quantity":NaN,"purchase_price":100}', '{"ticker":"AAPL","quantity":1,"purchase_price":Infinity}',
             '{"ticker":"AAPL","quantity":-Infinity,"purchase_price":100}'):
    r = cu.post("/api/portfolio", data=body, headers=H)
    check(r.status_code == 400, f"POST /api/portfolio 거부: {body[18:50]}")
for path in ("/api/trading/buy", "/api/trading/sell"):
    for lit in ("NaN", "Infinity", "-Infinity"):
        r = cu.post(path, data='{"ticker":"AAPL","quantity":%s}' % lit, headers=H)
        check(r.status_code == 400 and "유한한" in (r.get_json() or {}).get("error", ""), f"{path} quantity={lit} → 400")
with A.app.app_context():
    h = Holding(user_id=ub, ticker="ZZSEC", name="t", quantity=1, purchase_price=10, currency="USD", source="manual")
    db.session.add(h)
    db.session.commit()
    hid = h.id
try:
    r = cu.put(f"/api/portfolio/{hid}", data='{"quantity":NaN}', headers=H)
    r2 = cu.put(f"/api/portfolio/{hid}", data='{"purchase_price":Infinity}', headers=H)
    r3 = cu.put(f"/api/portfolio/{hid}", data='{"quantity":3,"purchase_price":12.5}', headers=H)
    with A.app.app_context():
        hh = db.session.get(Holding, hid)
        check(r.status_code == 400 and r2.status_code == 400 and r3.status_code == 200 and hh.quantity == 3 and hh.purchase_price == 12.5,
              "PUT /api/portfolio/<id>: NaN · Infinity 거부 · 정상 값 저장")
finally:
    with A.app.app_context():
        Holding.query.filter_by(user_id=ub, ticker="ZZSEC").delete()
        Holding.query.filter_by(user_id=ub, ticker="AAPL").delete()
        PaperHolding.query.filter_by(user_id=ub).delete()
        db.session.commit()

# ── 6) 요청 크기 · 보안 헤더 ───────────────────────────────────────────────────
check(A.app.config["MAX_CONTENT_LENGTH"] == 12 * 1024 * 1024, "MAX_CONTENT_LENGTH 12MB")
big = cu.post("/api/portfolio/bulk-import", data=b"x" * (12 * 1024 * 1024 + 10), headers=H)
check(big.status_code == 413, f"12MB 초과 본문 → 413 ({big.status_code})")
r = client.get("/sw.js") if any(rule.rule == "/sw.js" for rule in A.app.url_map.iter_rules()) else client.get("/api/analyze/verdict-forward")
r404 = client.get("/api/__nope__")
for resp in (r, r404):
    check(resp.headers.get("X-Content-Type-Options") == "nosniff" and resp.headers.get("X-Frame-Options") == "SAMEORIGIN"
          and resp.headers.get("Referrer-Policy") == "strict-origin-when-cross-origin", f"보안 헤더 3종 ({resp.status_code})")

with A.app.app_context():
    User.query.filter(User.provider == "test", User.provider_id.in_(["sec233-a", "sec233-b"])).delete(synchronize_session=False)
    db.session.commit()

print(f"\n{passed} passed, {failed} failed")


def test_all_checks_passed():
    assert failed == 0, f"{failed} checks failed (위 ✗ 출력 참고)"


if __name__ == "__main__":
    sys.exit(1 if failed else 0)
