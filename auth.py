import hmac
import os
import secrets
import requests as http
from flask import Blueprint, redirect, request, current_app, session
from flask_login import login_user, logout_user
from urllib.parse import urlencode
from models import db, User

auth_bp = Blueprint("auth", __name__)


def _base():
    return os.environ.get("BASE_URL", "http://127.0.0.1:5000").rstrip("/")

def _cb(provider):
    return f"{_base()}/auth/{provider}/callback"


# ── AI 아레나 MCP OAuth 동의 화면 복귀 (M1) ─────────────────────────────────────
OAUTH_NEXT_PREFIX = "/oauth/authorize?"


def safe_oauth_next(v):
    """같은 출처 /oauth/authorize?... 상대 경로만 허용 (오픈 리다이렉트 차단). 아니면 None."""
    if not isinstance(v, str) or len(v) > 4096 or not v.startswith(OAUTH_NEXT_PREFIX):
        return None
    if "//" in v or "\\" in v or ":" in v or any(ord(c) < 0x20 for c in v):
        return None
    return v


def _after_login():
    """로그인 성공 직후: session 의 oauth_next 를 꺼내 안전하면 그곳으로, 아니면 '/'."""
    return safe_oauth_next(session.pop("oauth_next", None)) or "/"


# ── OAuth state (CSRF 방어) ──────────────────────────────────────────────────────
# 로그인 시작 때 임의 값을 세션에 두고 공급자에게 state 로 보낸다. 콜백에서 세션 값을 꺼내(1회용)
# 돌아온 state 와 상수 시간 비교 — 없거나 다르면 남이 만든 콜백 링크로 보고 토큰 교환 전에 거절한다.
def _new_state(provider):
    st = secrets.token_urlsafe(24)
    session[f"oauth_state_{provider}"] = st
    return st


def _state_ok(provider):
    expected = session.pop(f"oauth_state_{provider}", None)
    got = request.args.get("state") or ""
    return bool(expected) and bool(got) and hmac.compare_digest(str(expected), str(got))


def _state_fail(provider):
    current_app.logger.warning(f"[auth] {provider} OAuth state 불일치 — 로그인 거절")
    html = ('<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            '<title>로그인 실패</title><body style="font-family:sans-serif;padding:24px;line-height:1.6">'
            '<p>로그인 요청이 만료되었거나 올바르지 않습니다. 다시 시도해 주세요.</p>'
            '<p><a href="/">처음 화면으로</a></p></body>')
    return html, 400, {"Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store"}


# ── Google ─────────────────────────────────────────────────────────────────────
@auth_bp.route("/auth/google")
def google_login():
    params = {
        "client_id":     os.environ.get("GOOGLE_CLIENT_ID", ""),
        "redirect_uri":  _cb("google"),
        "response_type": "code",
        "scope":         "openid email profile",
        "state":         _new_state("google"),
    }
    return redirect("https://accounts.google.com/o/oauth2/v2/auth?" + urlencode(params))


@auth_bp.route("/auth/google/callback")
def google_callback():
    if not _state_ok("google"):
        return _state_fail("google")
    code = request.args.get("code")
    if not code:
        return redirect("/")
    try:
        token = http.post("https://oauth2.googleapis.com/token", data={
            "client_id":     os.environ.get("GOOGLE_CLIENT_ID"),
            "client_secret": os.environ.get("GOOGLE_CLIENT_SECRET"),
            "code":          code,
            "redirect_uri":  _cb("google"),
            "grant_type":    "authorization_code",
        }, timeout=10).json()

        info = http.get(
            "https://www.googleapis.com/oauth2/v2/userinfo",
            headers={"Authorization": f"Bearer {token['access_token']}"},
            timeout=10,
        ).json()

        user = User.query.filter_by(provider="google", provider_id=str(info["id"])).first()
        if not user:
            user = User(
                provider="google",
                provider_id=str(info["id"]),
                name=info.get("name", ""),
                email=_verified_email("google", info),
                profile_image=info.get("picture", ""),
            )
            db.session.add(user)
            db.session.commit()

        login_user(user, remember=True)
        return redirect(_after_login())
    except Exception as e:
        current_app.logger.error(f"Google OAuth error: {e}")
    return redirect("/")


def _verified_email(provider, payload):
    """OAuth 응답에서 '공급자가 인증한' 이메일만 → 문자열 (인증 안 됐거나 형식이 다르면 "").
    신규 가입 때만 쓴다 — 기존 사용자 행의 email 은 바꾸지 않는다(소유자 TOSS_OWNER_EMAIL 판별 호환).
    google: userinfo v2 의 verified_email is True / kakao: kakao_account 의 is_email_verified · is_email_valid 둘 다 True."""
    if not isinstance(payload, dict):
        return ""
    if provider == "google":
        ok = payload.get("verified_email") is True
    elif provider == "kakao":
        ok = payload.get("is_email_verified") is True and payload.get("is_email_valid") is True
    else:
        ok = False
    email = payload.get("email") if ok else ""
    return email.strip() if isinstance(email, str) else ""


# ── Kakao ──────────────────────────────────────────────────────────────────────
@auth_bp.route("/auth/kakao")
def kakao_login():
    params = {
        "client_id":     os.environ.get("KAKAO_REST_API_KEY", ""),
        "redirect_uri":  _cb("kakao"),
        "response_type": "code",
        "state":         _new_state("kakao"),
    }
    return redirect("https://kauth.kakao.com/oauth/authorize?" + urlencode(params))


@auth_bp.route("/auth/kakao/callback")
def kakao_callback():
    if not _state_ok("kakao"):
        return _state_fail("kakao")
    code = request.args.get("code")
    if not code:
        return redirect("/")
    try:
        token_res = http.post(
            "https://kauth.kakao.com/oauth/token",
            data={
                "grant_type":    "authorization_code",
                "client_id":     os.environ.get("KAKAO_REST_API_KEY"),
                "client_secret": os.environ.get("KAKAO_CLIENT_SECRET", ""),
                "redirect_uri":  _cb("kakao"),
                "code":          code,
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            timeout=10,
        )
        token = token_res.json()

        info = http.get(
            "https://kapi.kakao.com/v2/user/me",
            headers={"Authorization": f"Bearer {token['access_token']}"},
            timeout=10,
        ).json()

        kakao_id = str(info["id"])
        account  = info.get("kakao_account", {})
        profile  = account.get("profile", {})

        user = User.query.filter_by(provider="kakao", provider_id=kakao_id).first()
        if not user:
            user = User(
                provider="kakao",
                provider_id=kakao_id,
                name=profile.get("nickname", ""),
                email=_verified_email("kakao", account),
                profile_image=profile.get("profile_image_url", ""),
            )
            db.session.add(user)
            db.session.commit()

        login_user(user, remember=True)
        return redirect(_after_login())
    except Exception as e:
        current_app.logger.error(f"Kakao OAuth error: {e}")
    return redirect("/")


# ── Logout ─────────────────────────────────────────────────────────────────────
@auth_bp.route("/auth/logout")
def logout():
    logout_user()
    resp = redirect("/")
    # 공용 기기에서 로그아웃 뒤 브라우저 · 서비스 워커 캐시에 남은 개인 화면 · API 응답을 지운다
    resp.headers["Clear-Site-Data"] = '"cache"'
    return resp
