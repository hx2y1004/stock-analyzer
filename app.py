import hmac
import json
import math
import os
import re
import time
import threading
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from dotenv import load_dotenv
load_dotenv()
import numpy as np
import pandas as pd
import requests
import yfinance as yf
import market.market_hours as market_hours
import services.portfolio_analytics as portfolio_analytics
import services.toss_api as toss_api
import services.ai_cache as ai_cache
import services.analyze_data as analyze_data        # sa-v274 종목 상세 외부 자료: 동시에 받기 · 재무 보관 · 야후 차단 대응
import market.kr_daily as kr_daily                  # sa-v278 한국 일봉을 거래소 정규장 기준으로 맞춤
try:
    from deep_translator import GoogleTranslator as _GTrans
    from concurrent.futures import ThreadPoolExecutor as _TPE

    def _has_korean(text):
        """문자열에 한글 문자가 일정 비율 이상 포함됐는지."""
        if not text:
            return False
        ko_chars = sum(1 for c in text[:200] if '가' <= c <= '힯')
        return ko_chars >= 10   # 200자 중 10자 이상이면 이미 한글

    def _translate_ko(text, max_chars=2000, timeout=4):
        """영문 → 한글 번역. timeout 초과 시 원문 반환."""
        global _TR_LAST_WARN
        if not text or not text.strip():
            return text
        # 이미 한글이면 번역 스킵 (불필요한 외부 호출 방지)
        if _has_korean(text):
            return text
        # 최근 10분 안에 Google 번역이 막혔으면 바로 원문 (서버 IP 는 자주 막혀 요청마다 수 초를 낭비했다)
        if time.time() - _TR_LAST_WARN < 600:
            return text
        # ThreadPoolExecutor 로 timeout 강제 (deep_translator 자체엔 timeout 없음)
        with _TPE(max_workers=1) as ex:
            fut = ex.submit(
                lambda: _GTrans(source='auto', target='ko').translate(text[:max_chars])
            )
            try:
                return fut.result(timeout=timeout)
            except Exception as e:
                # timeout 또는 네트워크 에러 → 원문 그대로. 원인은 10분에 한 번 로그로 남긴다
                # (데이터센터 IP 는 Google 이 /sorry 봇 확인 페이지로 돌려보내 실패하는 경우가 많다)
                if time.time() - _TR_LAST_WARN > 600:
                    _TR_LAST_WARN = time.time()
                    print(f"[translate] google 번역 실패 → 원문 사용: {type(e).__name__}: {str(e)[:160]}", flush=True)
                return text

    _TR_LAST_WARN = 0.0

    def _translate_batch(texts):
        with _TPE(max_workers=6) as ex:
            return list(ex.map(_translate_ko, texts))
except ImportError:
    def _translate_ko(text, max_chars=2000, timeout=4): return text
    def _translate_batch(texts): return texts
from flask import Flask, jsonify, render_template, request, redirect
from flask_cors import CORS
from flask_login import LoginManager, login_required, current_user

from analysis.ai_analysis import analyze_signals, fmt_price, tl_entry_ready, trend_long_plan as _tl_plan, TL_V2_KEYS
from analysis.indicators import add_all_indicators
from analysis.valuation import compute_dcf, ttm_from_quarters
from analysis import macro as macro_mod
from analysis.short_interest import short_interest as short_interest_from_info
from analysis import kr_flow
from analysis import kr_short
from analysis import earnings as earnings_mod
from models import AppliedStockSplit, DropHoldState, DisclosureEvent, StockAlertRule, StockAlertLog, MarketBreadthDaily
import market.market_breadth as market_breadth
import market.kr_warnings as kr_warnings        # sa-v232 시장경보 (수집은 _on_roi_batch 에서만)
import analysis.verdict_forward as verdict_forward  # sa-v232 S1 종합 판정 전진 기록
import market.market_regime as market_regime
import market.us_names as us_names
from analysis import theme_news
from analysis import insight_guard
from models import (db, User, Holding, PaperHolding, Transaction, AssetSnapshot, UserBadge, AiCache, INITIAL_CAPITAL_KRW,
                    BotStrategy, AiStockAssessment, AiSignal, UserSignalSubscription, WatchlistItem, Notification,
                    BotPosition, PushSubscription, ScreenerSnapshot, TrendSetup, TrendSignalLog, RuleUniverse, RuleFund,
                    RuleState, RuleSubBook)
from auth import auth_bp

# ── DB URL (로컬: SQLite, Railway: PostgreSQL) ─────────────────────────────────
_db_url = os.environ.get("DATABASE_URL", "sqlite:///portfolio.db")
if _db_url.startswith("postgres://"):          # Railway 구버전 호환
    _db_url = _db_url.replace("postgres://", "postgresql://", 1)

app = Flask(__name__)

# 로그 레벨: 설정하지 않으면 app.logger 의 유효 레벨이 루트 기본값 WARNING 이라 운영(gunicorn)에서 info 가 모두 버려졌다
# ([BOT]·[TRENDS]·[SCREENER]·[SECTORMAP]·[AI] 등 배치·스케줄러 진행 로그). LOG_LEVEL 로 조정 (DEBUG/INFO/WARNING/ERROR).
# 출력은 Flask 기본 핸들러(요청 중엔 wsgi.errors, 그 밖엔 stderr) → systemd 저널. 핸들러를 더 붙이지 않아 줄이 중복되지 않는다.
import logging as _logging
_LOG_LEVEL_NAME = (os.environ.get("LOG_LEVEL") or "INFO").strip().upper()
_lvl = _logging.getLevelName(_LOG_LEVEL_NAME)          # 'INFO' → 20, 모르는 이름이면 문자열이 돌아온다
app.logger.setLevel(_lvl if isinstance(_lvl, int) else _logging.INFO)

# 운영 여부: 운영 DB(DATABASE_URL)가 있거나 예전 Railway 배포면 운영으로 본다.
# (예전에는 RAILWAY_ENVIRONMENT 만 봐서 Oracle 서버에서는 운영 보호가 꺼져 있었다)
IS_PRODUCTION = bool(os.environ.get("DATABASE_URL") or os.environ.get("RAILWAY_ENVIRONMENT"))

_secret = os.environ.get("FLASK_SECRET_KEY", "").strip()
if not _secret:
    if IS_PRODUCTION:
        # 공개된 기본 키를 쓰면 누구나 세션 쿠키를 위조할 수 있다. 기동을 막으면 자동 롤백되므로
        # 대신 프로세스마다 임의 키를 만든다 (재시작 시 로그인이 풀리는 것 외에는 안전).
        import secrets as _secrets
        _secret = _secrets.token_hex(32)
        print("[security] FLASK_SECRET_KEY 미설정 — 임시 랜덤 키 사용 (재시작 시 로그인 해제). "
              ".env 에 FLASK_SECRET_KEY 를 설정하세요.", flush=True)
    else:
        _secret = "dev-only-change-in-production"
app.secret_key = _secret
app.config["SQLALCHEMY_DATABASE_URI"]        = _db_url
# 보안 하드닝 (sa-v233): 요청 본문 12MB 상한 — 스크린샷 잔고 가져오기(이미지 디코딩 4MB 상한 · base64 약 5.4MB)는 충분히 수용,
# 그 이상은 Flask 가 413 으로 끊어 1GB 메모리 고갈을 막는다.
app.config["MAX_CONTENT_LENGTH"] = 12 * 1024 * 1024
if IS_PRODUCTION:
    # 앞단 리버스 프록시(nginx) N단만 신뢰해 remote_addr · scheme · host 를 복원한다 (기본 1단, PROXY_FIX_HOPS 로 조정).
    # 요청자가 직접 넣은 X-Forwarded-For 앞쪽 값은 신뢰 구간 밖이라 무시된다.
    from werkzeug.middleware.proxy_fix import ProxyFix
    try:
        _hops = max(0, min(3, int(os.environ.get("PROXY_FIX_HOPS", "1") or 1)))
    except ValueError:
        _hops = 1
    if _hops:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=_hops, x_proto=_hops, x_host=_hops)


@app.after_request
def _security_headers(resp):
    """기본 보안 응답 헤더 (sa-v233). 이미 정한 값은 덮어쓰지 않는다."""
    try:
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    except Exception:
        pass
    return resp


@app.after_request
def _gzip_large_json(resp):
    """큰 JSON 응답(분석·차트: 수백 KB~수 MB)을 gzip 으로 압축한다. 의존성 없이 표준 라이브러리만 사용.
    이미 인코딩된 응답, 스트리밍 응답, 작은 응답, gzip 미지원 클라이언트는 건드리지 않는다."""
    try:
        if (resp.status_code != 200 or resp.direct_passthrough
                or resp.mimetype != "application/json"
                or "Content-Encoding" in resp.headers
                or "gzip" not in (request.headers.get("Accept-Encoding") or "").lower()):
            return resp
        data = resp.get_data()
        if len(data) < 32 * 1024:
            return resp
        import gzip as _gzip
        resp.set_data(_gzip.compress(data, compresslevel=5))
        resp.headers["Content-Encoding"] = "gzip"
        resp.headers["Content-Length"] = str(len(resp.get_data()))
        resp.headers.add("Vary", "Accept-Encoding")
    except Exception:
        pass
    return resp


# 미국 종목 표시명 `영문 (한글)` — DB name 컬럼은 그대로 두고 응답 직렬화 시점에만 변환한다.
# after_request 는 등록 역순으로 실행되므로 gzip 훅보다 아래에 둬야 압축 전에 돈다.
_US_NAME_PREFIXES = ("/api/ai-bots", "/api/bots/", "/api/stock-bots/", "/api/trading/", "/api/leaderboard",
                     "/api/portfolio", "/api/screener", "/api/trends", "/api/watchlist", "/api/alerts/")
_US_NAME_KEYS = ("name", "stock_name")


def _us_name_walk(o):
    """dict 에 ticker/symbol 문자열이 있으면 같은 dict 의 name · stock_name 을 표시명으로 바꾼다. 바뀌면 True."""
    changed = False
    if isinstance(o, dict):
        tk = o.get("ticker") or o.get("symbol")
        if isinstance(tk, str) and tk:
            for k in _US_NAME_KEYS:
                v = o.get(k)
                if isinstance(v, str) and v:
                    nv = us_names.format_display_name(tk, v)
                    if nv != v:
                        o[k] = nv
                        changed = True
        for v in o.values():
            if isinstance(v, (dict, list)) and _us_name_walk(v):
                changed = True
    elif isinstance(o, list):
        for v in o:
            if isinstance(v, (dict, list)) and _us_name_walk(v):
                changed = True
    return changed


@app.after_request
def _us_display_names(resp):
    try:
        if (resp.status_code != 200 or resp.direct_passthrough
                or resp.mimetype != "application/json"
                or "Content-Encoding" in resp.headers
                or not request.path.startswith(_US_NAME_PREFIXES)):
            return resp
        obj = json.loads(resp.get_data())
        if _us_name_walk(obj):
            resp.set_data(app.json.dumps(obj))
    except Exception:
        pass
    return resp
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False

# ── 쿠키 보안 (sa-v223) ── JS 접근 차단 · 다른 사이트에서 보낸 POST 에 쿠키 미첨부(Lax: OAuth 콜백 같은 최상위 GET 이동은 허용)
# 운영은 HTTPS 전용(Secure). BASE_URL 을 일부러 http:// 로 둔 운영이면 로그인이 끊기지 않게 Secure 를 켜지 않는다.
_COOKIE_SECURE = IS_PRODUCTION and not os.environ.get("BASE_URL", "").strip().lower().startswith("http://")
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    REMEMBER_COOKIE_HTTPONLY=True,
    REMEMBER_COOKIE_SAMESITE="Lax",
)
if _COOKIE_SECURE:
    app.config.update(SESSION_COOKIE_SECURE=True, REMEMBER_COOKIE_SECURE=True)

# ── CORS ── 예전엔 모든 출처 허용(CORS(app)). 화면은 같은 출처에서만 API 를 부르고 웹훅은 서버 간 호출이라
# CORS 가 필요 없으므로, BASE_URL 이 있을 때 그 출처 하나만 허용한다(없으면 CORS 헤더 없음 = 같은 출처만).
def _base_origin():
    from urllib.parse import urlsplit
    u = urlsplit(os.environ.get("BASE_URL", "").strip())
    return f"{u.scheme}://{u.netloc}" if u.scheme in ("http", "https") and u.netloc else None


if _base_origin():
    CORS(app, origins=[_base_origin()])

db.init_app(app)
ai_cache.init(app, db, AiCache, app.logger)   # AI 결과 영구 캐시 (ai_cache 테이블은 아래 db.create_all() 이 만든다)

login_manager = LoginManager(app)
login_manager.login_view = None   # API 위주라 리다이렉트 없음

@login_manager.user_loader
def load_user(user_id):
    return User.query.get(int(user_id))

@login_manager.unauthorized_handler
def unauthorized():
    return jsonify({"error": "로그인이 필요합니다"}), 401

app.register_blueprint(auth_bp)


# ── 비로그인 무거운 API 속도 제한 (sa-v223) ──────────────────────────────────────
# 메모리 슬라이딩 윈도(IP 별 deque, 단일 프로세스 전제 — gunicorn 워커 1개). 로그인 사용자는 제외.
# 규칙: (규칙 이름, 창 길이 초, 허용 횟수). 같은 경로에 여러 규칙이면 모두 통과해야 한다.
_RL_HEAVY = (("min", 60, 20),)
_RL_RULES = {
    "/api/analyze":        _RL_HEAVY,
    "/api/chart":          _RL_HEAVY,
    "/api/compare":        _RL_HEAVY,
    "/api/trends/refresh": _RL_HEAVY,
    "/api/analyze/extra":  (("min", 60, 6), ("day", 86400, 30)),
}
# 로그인 일반 사용자 (sa-v233, 계정별 · 넉넉한 한도). 소유자(TOSS_OWNER_*)는 면제
_AUTH_RL_RULES = {
    "/api/portfolio/parse-import": (("min", 60, 5), ("day", 86400, 20)),
    "/api/analyze/extra":          (("min", 60, 15), ("day", 86400, 150)),
    "/api/analyze":                (("min", 60, 30), ("day", 86400, 300)),
    # sa-v234 공시 AI 해설: 실제 요청 경로는 /api/disclosures/<id>/explain — 미들웨어가 아니라
    # disclosure_explain.explain_disclosure 가 전역 상한 잠금 안에서 이 규칙으로 직접 센다 (캐시 히트 · busy 는 안 셈)
    "/api/disclosures/explain":    (("min", 60, 5), ("day", 86400, 8)),
}
_AUTH_RL_MSG = {
    "min": "요청이 너무 잦습니다. 1분 뒤 다시 시도해 주세요.",
    "day": "오늘 이용 한도를 모두 썼습니다. 내일 다시 이용해 주세요.",
}
_RL_MAX_KEYS = 5000
_RL_HITS = {}                 # (ip, 경로, 규칙) → deque[시각]
_RL_LOCK = threading.Lock()
_RL_MSG = {
    "min": "요청이 너무 잦습니다. 1분 뒤 다시 시도하거나 로그인하면 제한 없이 이용할 수 있습니다.",
    "day": "오늘 비로그인 이용 한도를 모두 썼습니다. 로그인하면 계속 이용할 수 있습니다.",
}


def _finite_num(v):
    """요청 값 → 유한한 float, 아니면 None (sa-v233: NaN · Infinity · -Infinity · 숫자 아님 · bool 거부).
    NaN 은 `qty <= 0` 같은 비교를 그대로 통과해 잔고 · 평단을 오염시킬 수 있다."""
    if isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _client_ip():
    """접속 주소 (sa-v233). 운영은 ProxyFix 가 신뢰한 프록시 단계만큼 X-Forwarded-For 를 풀어 remote_addr 에 넣어 둔다 —
    요청자가 위조할 수 있는 X-Forwarded-For 첫 값은 직접 읽지 않는다."""
    return (request.remote_addr or "unknown")[:64]


def _rl_prune(now):
    """키가 너무 많으면 창이 지난 항목을 지우고, 그래도 많으면 가장 오래 안 쓴 것부터 지운다. 락 안에서 호출."""
    for k in [k for k, dq in _RL_HITS.items() if not dq or now - dq[-1] > 86400]:
        _RL_HITS.pop(k, None)
    if len(_RL_HITS) > _RL_MAX_KEYS:
        for k in sorted(_RL_HITS, key=lambda k: _RL_HITS[k][-1])[:len(_RL_HITS) - _RL_MAX_KEYS]:
            _RL_HITS.pop(k, None)


def rate_limit_hit(key, path, now=None, rules_map=None):
    """허용이면 None, 초과면 (규칙 이름, 재시도까지 초). 허용일 때만 기록한다(초과 요청은 창을 늘리지 않음).
    key = 비로그인 IP 또는 로그인 사용자 'u:{id}', rules_map 기본 _RL_RULES(비로그인) · 로그인은 _AUTH_RL_RULES."""
    from collections import deque
    ip = key
    rules = (_RL_RULES if rules_map is None else rules_map).get(path)
    if not rules:
        return None
    now = time.time() if now is None else now
    with _RL_LOCK:
        qs = []
        for name, win, limit in rules:
            dq = _RL_HITS.get((ip, path, name))
            if dq is None:
                dq = _RL_HITS[(ip, path, name)] = deque()
            while dq and now - dq[0] >= win:
                dq.popleft()
            if len(dq) >= limit:
                return name, max(1, int(win - (now - dq[0])) + 1)
            qs.append(dq)
        for dq in qs:
            dq.append(now)
        if len(_RL_HITS) > _RL_MAX_KEYS:
            _rl_prune(now)
    return None


@app.before_request
def _anon_rate_limit():
    """무거운 API 속도 제한: 비로그인 = IP 별 _RL_RULES, 로그인 일반 사용자 = 계정별 _AUTH_RL_RULES(sa-v233), 소유자 면제."""
    if request.method == "OPTIONS" or (request.path not in _RL_RULES and request.path not in _AUTH_RL_RULES):
        return None
    authed = False
    try:
        authed = bool(current_user.is_authenticated)
    except Exception:
        authed = False
    if authed:
        if request.path not in _AUTH_RL_RULES:
            return None
        try:
            if _is_toss_owner():
                return None
        except Exception:
            pass
        hit = rate_limit_hit(f"u:{current_user.id}", request.path, rules_map=_AUTH_RL_RULES)
        msgs = _AUTH_RL_MSG
    else:
        if request.path not in _RL_RULES:
            return None
        hit = rate_limit_hit(_client_ip(), request.path)
        msgs = _RL_MSG
    if not hit:
        return None
    name, retry = hit
    resp = jsonify({"error": msgs[name], "rate_limited": True, "retry_after": retry})
    resp.status_code = 429
    resp.headers["Retry-After"] = str(retry)
    resp.headers["Cache-Control"] = "no-store"
    return resp


def ensure_holdings_source(engine):
    """holdings.source 컬럼이 없으면 추가하고 기존 행을 'manual' 로 채운다 (PostgreSQL · SQLite 공통, 멱등). 추가했으면 True."""
    from sqlalchemy import inspect as _sa_insp, text as _sa_text
    if "source" in {c["name"] for c in _sa_insp(engine).get_columns("holdings")}:
        return False
    with engine.begin() as conn:
        conn.execute(_sa_text("ALTER TABLE holdings ADD COLUMN source VARCHAR(20) DEFAULT 'manual'"))
        conn.execute(_sa_text("UPDATE holdings SET source = 'manual' WHERE source IS NULL"))
    return True

with app.app_context():
    # ⚠️ create_all() 이 paper_holdings 를 만들기 전에, 테이블이 원래 있었는지 먼저 확인.
    # (없었다 = 최초 분리 → 기존 holdings 를 모의투자로 1회 이전해야 함)
    _paper_holdings_existed = True
    try:
        from sqlalchemy import text as _text0
        with db.engine.begin() as _c0:
            _paper_holdings_existed = bool(
                _c0.execute(_text0("SELECT to_regclass('public.paper_holdings')")).scalar()
            )
    except Exception:
        _paper_holdings_existed = True   # 알 수 없으면 이전 안 함 (안전)

    db.create_all()
    # ── 기존 User 마이그레이션: cash_balance / initial_capital 컬럼 추가 후
    # 기존 유저들에게도 1억원 초기 자본 부여 ──
    try:
        from sqlalchemy import text
        # PostgreSQL: ALTER TABLE 가 안전하게 동작 (이미 있으면 IF NOT EXISTS 패턴)
        with db.engine.begin() as conn:
            conn.execute(text(
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS cash_balance DOUBLE PRECISION DEFAULT 100000000"
            ))
            conn.execute(text(
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS initial_capital DOUBLE PRECISION DEFAULT 100000000"
            ))
            # NULL 인 경우 기본값 부여 (기존 유저)
            conn.execute(text(
                "UPDATE users SET cash_balance = 100000000 WHERE cash_balance IS NULL"
            ))
            conn.execute(text(
                "UPDATE users SET initial_capital = 100000000 WHERE initial_capital IS NULL"
            ))
            # asset_snapshots 테이블 (자산 변화 차트용)
            conn.execute(text("""
                CREATE TABLE IF NOT EXISTS asset_snapshots (
                    id SERIAL PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    date DATE NOT NULL,
                    total_assets_krw DOUBLE PRECISION NOT NULL,
                    cash_krw DOUBLE PRECISION NOT NULL,
                    positions_value_krw DOUBLE PRECISION NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    CONSTRAINT uq_user_snapshot_date UNIQUE (user_id, date)
                )
            """))
            conn.execute(text(
                "CREATE INDEX IF NOT EXISTS ix_asset_snapshots_user_date "
                "ON asset_snapshots (user_id, date)"
            ))
            # 랭킹/프로필: nickname + is_public
            conn.execute(text(
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS nickname VARCHAR(30) UNIQUE"
            ))
            conn.execute(text(
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS is_public BOOLEAN DEFAULT TRUE"
            ))
            # user_badges 테이블
            conn.execute(text("""
                CREATE TABLE IF NOT EXISTS user_badges (
                    id SERIAL PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    badge_key VARCHAR(50) NOT NULL,
                    earned_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    CONSTRAINT uq_user_badge_key UNIQUE (user_id, badge_key)
                )
            """))
            conn.execute(text(
                "CREATE INDEX IF NOT EXISTS ix_user_badges_user "
                "ON user_badges (user_id)"
            ))
            # 포지션 노트: 거래별 매매 이유 메모
            conn.execute(text(
                "ALTER TABLE transactions ADD COLUMN IF NOT EXISTS note VARCHAR(300)"
            ))
            # 모의투자 초기화 횟수
            conn.execute(text(
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS reset_count INTEGER DEFAULT 0"
            ))
            # 일회성 보정: 컬럼 도입 전 초기화 이력 반영 (멱등 — 이미 값 있으면 스킵)
            conn.execute(text(
                "UPDATE users SET reset_count = 2 WHERE nickname = '안기명' AND COALESCE(reset_count, 0) = 0"
            ))
            # ── paper_holdings: 모의투자 보유종목 (실제 포트폴리오 holdings와 분리) ──
            # 테이블(create_all 이 이미 생성)이 '원래 없었을 때만' 기존 holdings 를 1회 이전.
            conn.execute(text(
                "CREATE INDEX IF NOT EXISTS ix_paper_holdings_user "
                "ON paper_holdings (user_id)"
            ))
            if not _paper_holdings_existed:
                # 최초 분리: 기존 holdings(모의+실제 혼재)를 모의투자로 이전,
                # 실제 포트폴리오(holdings)는 빈 상태로 시작.
                conn.execute(text("""
                    INSERT INTO paper_holdings
                        (user_id, ticker, name, quantity, purchase_price, currency, created_at)
                    SELECT user_id, ticker, name, quantity, purchase_price, currency, created_at
                    FROM holdings
                """))
                conn.execute(text("DELETE FROM holdings"))
                print("[migration] holdings → paper_holdings 이전 완료 (실제 포트폴리오 초기화)")
    except Exception as e:
        # SQLite 등에서는 ALTER TABLE 문법이 다를 수 있어 무시
        # (db.create_all() 가 새 컬럼 만들었으면 OK)
        print(f"[migration] User cash columns: {e}")

    # 모의투자 자동 청산 예약 컬럼 (2026-11). 이미 있으면 건너뛴다 — 운영 PostgreSQL · 로컬 SQLite 모두 무중단
    try:
        from sqlalchemy import inspect as _sa_inspect, text as _text_m
        _cols = {c["name"] for c in _sa_inspect(db.engine).get_columns("paper_holdings")}
        with db.engine.begin() as _cm:
            for _col in ("target_price", "stop_loss_price"):
                if _col not in _cols:
                    _cm.execute(_text_m(f"ALTER TABLE paper_holdings ADD COLUMN {_col} DOUBLE PRECISION"))
                    print(f"[migration] paper_holdings.{_col} 추가")
    except Exception as e:
        print(f"[migration] paper_holdings 예약 컬럼: {e}")

    # 공시·수주 알림 설정 컬럼 (2026-11). disclosure_events 테이블은 위 create_all 이 만든다
    try:
        from sqlalchemy import inspect as _sa_inspect2, text as _text_d
        _cols2 = {c["name"] for c in _sa_inspect2(db.engine).get_columns("user_signal_subscriptions")}
        if "disclosure_alerts" not in _cols2:
            with db.engine.begin() as _cd:
                _cd.execute(_text_d("ALTER TABLE user_signal_subscriptions ADD COLUMN disclosure_alerts BOOLEAN DEFAULT FALSE"))
            print("[migration] user_signal_subscriptions.disclosure_alerts 추가")
    except Exception as e:
        print(f"[migration] disclosure_alerts 컬럼: {e}")

    # 추세 셋업 알림 설정 컬럼 2개 (2026-12, sa-v272). 없는 컬럼만 하나씩 추가 — PostgreSQL · SQLite 공통
    try:
        from sqlalchemy import inspect as _sa_inspect_ta, text as _text_ta
        _cols_ta = {c["name"] for c in _sa_inspect_ta(db.engine).get_columns("user_signal_subscriptions")}
        for _col in ("trend_entry_alerts", "trend_exit_alerts"):
            if _col not in _cols_ta:
                with db.engine.begin() as _cta:
                    _cta.execute(_text_ta(f"ALTER TABLE user_signal_subscriptions ADD COLUMN {_col} BOOLEAN DEFAULT FALSE"))
                print(f"[migration] user_signal_subscriptions.{_col} 추가")
    except Exception as e:
        print(f"[migration] 추세 알림 컬럼: {e}")

    # 스크리너 스냅샷 다음 실적일 (2026-12, AI 봇 Phase 2 실적 블랙아웃). 없을 때만 추가 — PostgreSQL · SQLite 공통
    #   (SQLite 는 ADD COLUMN IF NOT EXISTS 를 지원하지 않아, 컬럼 목록을 먼저 보고 없을 때만 ALTER 하는 같은 효과의 방식)
    try:
        from sqlalchemy import inspect as _sa_inspect4, text as _text_e
        _cols4 = {c["name"] for c in _sa_inspect4(db.engine).get_columns("screener_snapshots")}
        if "next_earnings_date" not in _cols4:
            with db.engine.begin() as _ce:
                _ce.execute(_text_e("ALTER TABLE screener_snapshots ADD COLUMN next_earnings_date VARCHAR(10)"))
            print("[migration] screener_snapshots.next_earnings_date 추가")
    except Exception as e:
        print(f"[migration] next_earnings_date 컬럼: {e}")

    # 스크리너 스냅샷 5·20거래일 수익률 (2026-12, 주도 섹터 Top 2 — market_regime). 없을 때만 추가 — PostgreSQL · SQLite 공통
    try:
        from sqlalchemy import inspect as _sa_inspect5, text as _text_r
        _cols5 = {c["name"] for c in _sa_inspect5(db.engine).get_columns("screener_snapshots")}
        for _cn in ("ret5", "ret20", "dc55_high", "dc20_low", "dc_close", "ma20", "ma60"):     # dc*: 📈 55일 돌파 · ma*: 🧭 주도 섹터 (2026-12)
            if _cn not in _cols5:
                with db.engine.begin() as _ce:
                    _ce.execute(_text_r(f"ALTER TABLE screener_snapshots ADD COLUMN {_cn} DOUBLE PRECISION"
                                        if db.engine.dialect.name == "postgresql" else f"ALTER TABLE screener_snapshots ADD COLUMN {_cn} FLOAT"))
                print(f"[migration] screener_snapshots.{_cn} 추가")
    except Exception as e:
        print(f"[migration] ret5/ret20 컬럼: {e}")

    # AI 아레나 M1: 환전 멱등성 컬럼 3개 + (agent_id, idempotency_key) 유니크 인덱스 (NULL 은 여러 개 허용 — PG · SQLite 공통)
    try:
        from sqlalchemy import inspect as _sa_inspect_fx, text as _text_fx
        _cols_fx = {c["name"] for c in _sa_inspect_fx(db.engine).get_columns("arena_fx_logs")}
        for _cn, _ct in (("idempotency_key", "VARCHAR(80)"), ("request_hash", "VARCHAR(64)"),
                         ("first_response_json", "TEXT")):
            if _cn not in _cols_fx:
                with db.engine.begin() as _ce:
                    _ce.execute(_text_fx(f"ALTER TABLE arena_fx_logs ADD COLUMN {_cn} {_ct}"))
                print(f"[migration] arena_fx_logs.{_cn} 추가")
        with db.engine.begin() as _ce:
            _ce.execute(_text_fx("CREATE UNIQUE INDEX IF NOT EXISTS uq_arena_fx_idem ON arena_fx_logs (agent_id, idempotency_key)"))
    except Exception as e:
        print(f"[migration] arena_fx_logs 멱등성: {e}")

    # AI 아레나 M15: 에이전트 관심종목 (JSON 배열 문자열) — 없을 때만 추가 (PG · SQLite 공통 TEXT)
    try:
        from sqlalchemy import inspect as _sa_inspect_wl, text as _text_wl
        if "watchlist_json" not in {c["name"] for c in _sa_inspect_wl(db.engine).get_columns("arena_agents")}:
            with db.engine.begin() as _ce:
                _ce.execute(_text_wl("ALTER TABLE arena_agents ADD COLUMN watchlist_json TEXT"))
            print("[migration] arena_agents.watchlist_json 추가")
    except Exception as e:
        print(f"[migration] arena_agents.watchlist_json: {e}")

    # AI 아레나 M19: 회차 · 회차 시작 시각 — 없을 때만 추가 (PG · SQLite 공통)
    for _col, _ddl in (("attempt_no", "INTEGER DEFAULT 1"), ("round_started_at", "TIMESTAMP")):
        try:
            from sqlalchemy import inspect as _sa_inspect_rs, text as _text_rs
            if _col not in {c["name"] for c in _sa_inspect_rs(db.engine).get_columns("arena_agents")}:
                with db.engine.begin() as _ce:
                    _ce.execute(_text_rs(f"ALTER TABLE arena_agents ADD COLUMN {_col} {_ddl}"))
                print(f"[migration] arena_agents.{_col} 추가")
        except Exception as e:
            print(f"[migration] arena_agents.{_col}: {e}")

    # AI 아레나 실험실 계좌 · 추적 익절 컬럼 — 없을 때만 추가 (PG · SQLite 공통)
    for _tb, _cols_lab in (("arena_agents", (("is_enabled", "BOOLEAN DEFAULT true"), ("strategy_config_json", "TEXT"),
                                             ("rule_book", "VARCHAR(40)"), ("cloned_from_agent_id", "INTEGER"))),
                           ("arena_positions", (("peak_price", "NUMERIC(18,4)"), ("trailing_stop_pct", "NUMERIC(18,4)"),
                                                ("trailing_activate_pct", "NUMERIC(18,4)"))),
                           ("lab_position_state", (("buy_stage", "INTEGER NOT NULL DEFAULT 1"), ("last_buy_price", "DOUBLE PRECISION"),
                                                   ("target_total_krw", "DOUBLE PRECISION"), ("be_stop_price", "DOUBLE PRECISION")))):
        try:
            from sqlalchemy import inspect as _sa_inspect_lab, text as _text_lab
            _have = {c["name"] for c in _sa_inspect_lab(db.engine).get_columns(_tb)}
            for _col, _ddl in _cols_lab:
                if _col not in _have:
                    with db.engine.begin() as _ce:
                        _ce.execute(_text_lab(f"ALTER TABLE {_tb} ADD COLUMN {_col} {_ddl}"))
                    print(f"[migration] {_tb}.{_col} 추가")
        except Exception as e:
            print(f"[migration] {_tb} 실험실 컬럼: {e}")

    # 추세 셋업 방어선 · 컷오프 값 (2026-12, 추세 셋업 고도화). 없을 때만 추가 — 다음 장 마감 확정 때 채워진다
    try:
        from sqlalchemy import inspect as _sa_inspect6, text as _text_t
        _cols6 = {c["name"] for c in _sa_inspect6(db.engine).get_columns("trend_setups")}
        _pg6 = db.engine.dialect.name == "postgresql"
        _flt6 = "DOUBLE PRECISION" if _pg6 else "FLOAT"
        # 방어선 4개 + 추세 3상태 7개 (2026-12) — 운영 PostgreSQL · 로컬 SQLite 모두 무중단
        for _cn, _ct in (("ma20", _flt6), ("ma60", _flt6), ("low20", _flt6), ("turnover20", _flt6),
                         ("trend_state", "VARCHAR(20)"), ("trend_since", "DATE"), ("trend_days", "INTEGER"),
                         ("trend_entry_price", _flt6), ("trend_ret_pct", _flt6), ("trend_mfe_pct", _flt6),
                         ("trend_note", "VARCHAR(160)"),
                         # v2 공통 엔진 (2026-12, sa-v189): RS 점수 · 시장별 순위 · 상위 백분위 · 직전 20일 고가
                         ("rs_score", _flt6), ("rs_rank", "INTEGER"), ("rs_pct", _flt6), ("high20", _flt6),
                         # 화면용 추세 (sa-v284): 50일선 · 상태(pre/on/broken) · 시작일 · 진입가 · 최고 수익률 · 꺾인 날
                         ("ma50", _flt6), ("view_state", "VARCHAR(20)"), ("view_since", "DATE"),
                         ("view_entry_price", _flt6), ("view_mfe_pct", _flt6), ("view_broken_date", "DATE")):
            if _cn not in _cols6:
                with db.engine.begin() as _ce:
                    _ce.execute(_text_t(f"ALTER TABLE trend_setups ADD COLUMN {_cn} {_ct}"))
                print(f"[migration] trend_setups.{_cn} 추가")
        if "view_state" not in _cols6:         # 컬럼을 처음 만든 때 1회: 지금 추세 진행(uptrend)인 종목만 '진행 중'으로 시작
            with db.engine.begin() as _ce:
                _nv = _ce.execute(_text_t(
                    "UPDATE trend_setups SET view_state = 'on', view_since = trend_since, "
                    "view_entry_price = trend_entry_price, view_mfe_pct = trend_mfe_pct WHERE trend_state = 'uptrend'")).rowcount
            print(f"[migration] trend_setups.view_* 초기값 {_nv}종목")
        _idx6 = {i["name"] for i in _sa_inspect6(db.engine).get_indexes("trend_setups")}
        if "ix_trend_setups_trend_state" not in _idx6:
            with db.engine.begin() as _ce:
                _ce.execute(_text_t("CREATE INDEX IF NOT EXISTS ix_trend_setups_trend_state ON trend_setups (trend_state)"))
    except Exception as e:
        print(f"[migration] trend_setups 방어선 컬럼: {e}")

    # 보유 종목 등록 경로 (2026-12, sa-v219 잔고 가져오기). 없을 때만 추가 — PostgreSQL · SQLite 공통, 기존 행은 'manual'
    try:
        if ensure_holdings_source(db.engine):
            print("[migration] holdings.source 추가")
    except Exception as e:
        print(f"[migration] holdings.source 컬럼: {e}")

    # 공시 백필 표시 컬럼 (2026-12, 내부자 매도 PR). 백필로 저장한 행은 어떤 알림도 보내지 않는다. 운영 PostgreSQL · 로컬 SQLite 모두 무중단
    try:
        from sqlalchemy import inspect as _sa_inspect3, text as _text_b
        _cols3 = {c["name"] for c in _sa_inspect3(db.engine).get_columns("disclosure_events")}
        if "is_backfill" not in _cols3:
            with db.engine.begin() as _cb:
                _cb.execute(_text_b("ALTER TABLE disclosure_events ADD COLUMN is_backfill BOOLEAN DEFAULT FALSE"))
            print("[migration] disclosure_events.is_backfill 추가")
    except Exception as e:
        print(f"[migration] is_backfill 컬럼: {e}")


class NumpyEncoder(json.JSONEncoder):
    def default(self, obj):
        if isinstance(obj, np.bool_):
            return bool(obj)
        if isinstance(obj, np.integer):
            return int(obj)
        if isinstance(obj, np.floating):
            return None if (np.isnan(obj) or np.isinf(obj)) else float(obj)
        if isinstance(obj, np.ndarray):
            return obj.tolist()
        return super().default(obj)

    def encode(self, obj):
        return super().encode(self._sanitize(obj))

    def _sanitize(self, obj):
        if isinstance(obj, float) and (obj != obj or obj == float('inf') or obj == float('-inf')):
            return None
        if isinstance(obj, dict):
            return {k: self._sanitize(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [self._sanitize(v) for v in obj]
        return obj


# Flask 3 JSON provider 로 NumpyEncoder 등록 (NaN → null 자동 변환)
try:
    from flask.json.provider import DefaultJSONProvider

    class _SafeJSONProvider(DefaultJSONProvider):
        ensure_ascii = False   # 한글 그대로

        def dumps(self, obj, **kwargs):
            return json.dumps(obj, cls=NumpyEncoder, ensure_ascii=False)

        def loads(self, s, **kwargs):
            return json.loads(s, **kwargs)

    app.json = _SafeJSONProvider(app)
except Exception as _e:
    app.logger.warning(f"JSON provider registration failed: {_e}")


def safe_float(val):
    try:
        if val is None or (isinstance(val, float) and np.isnan(val)):
            return None
        return float(val)
    except Exception:
        return None


def _cf(val):
    """차트용 실수: 소수 넷째 자리로 반올림 (352.45001220703125 → 352.45).
    분석 응답의 99% 가 차트 배열이라 자릿수만 줄여도 전송량이 절반 가까이 준다."""
    v = safe_float(val)
    return None if v is None else round(v, 4)


def _cv(val):
    """차트용 거래량: 정수."""
    v = safe_float(val)
    return None if v is None else int(round(v))


def _clean_num(s):
    """문자열 숫자 → float 변환 (쉼표, 공백 제거)"""
    if not s:
        return None
    try:
        return float(s.replace(",", "").strip())
    except Exception:
        return None


def _calc_dividend_yield(info, current_price):
    """
    배당수익률 계산 (소수점 형태 반환, 예: 0.0063 = 0.63%).
    yfinance의 dividendYield 필드는 % 형태(0.02=0.02%, 0.55=0.55%)로
    반환되어 신뢰할 수 없으므로, 아래 우선순위로 직접 계산:
      1. 한국 주식: 네이버 DPS/price (info["_naver_div_yield"])
      2. 미국/기타: dividendRate / currentPrice
    """
    price = current_price or safe_float(info.get("currentPrice"))
    if not price or price <= 0:
        return None

    # 1순위: 한국 주식 — 네이버 DPS/price (정확한 소수점 값)
    naver_dy = safe_float(info.get("_naver_div_yield"))
    if naver_dy:
        return naver_dy

    # 2순위: dividendRate / price (미국/ETF 등)
    rate = safe_float(info.get("dividendRate"))
    if rate and rate > 0:
        return rate / price

    return None


KST = ZoneInfo("Asia/Seoul")
US_TZ = ZoneInfo("America/New_York")


def _parse_ts(val, tz):
    """ISO 문자열 · epoch(초/밀리초, 숫자 또는 숫자 문자열) → aware datetime. 시간대 없는 값은 tz 로 본다. 실패하면 None."""
    if val is None or val == "" or isinstance(val, bool):
        return None
    try:
        if isinstance(val, (int, float)) or (isinstance(val, str) and re.fullmatch(r"\d{9,14}(\.\d+)?", val.strip())):
            v = float(val)
            if not math.isfinite(v) or v <= 0:
                return None
            return datetime.fromtimestamp(v / 1000.0 if v > 1e11 else v, tz)
        if isinstance(val, datetime):
            dt = val
        else:
            sv = str(val).strip()
            if sv.endswith("Z"):
                sv = sv[:-1] + "+00:00"
            dt = datetime.fromisoformat(sv)
        return dt if dt.tzinfo else dt.replace(tzinfo=tz)
    except Exception:
        return None


# 네이버 실시간 시세 캐시 (남용 방지 — 30초)
_NAVER_RT_CACHE = {}
_NAVER_RT_TTL = 30  # seconds


_NAVER_FALL = ("FALLING", "LOWER_LIMIT")


def _naver_over_market(om, _n):
    """overMarketPriceInfo → {price, change, change_pct, base_price, status, session_type, traded_at} | None.
    부호는 compareToPreviousPrice(하락 · 하한)로 한 번 더 맞춘다 (전일 대비 값이 부호 없이 올 때 대비)."""
    if not isinstance(om, dict):
        return None
    price = _n(om.get("overPrice"))
    if not price or not math.isfinite(price) or price <= 0:
        return None
    diff = _n(om.get("compareToPreviousClosePrice"))
    pct = _n(om.get("fluctuationsRatio"))
    cmp_name = ((om.get("compareToPreviousPrice") or {}).get("name") or "").upper()
    if cmp_name in _NAVER_FALL:
        diff = -abs(diff) if diff is not None else None
        pct = -abs(pct) if pct is not None else None
    return {
        "price": price,
        "change": diff,
        "change_pct": pct,
        "base_price": (price - diff) if diff is not None else None,
        "status": om.get("overMarketStatus"),
        "session_type": om.get("tradingSessionType"),
        "traded_at": om.get("localTradedAt"),
    }


def _share_krx_ref(krx_code, d, close, diff, ts, num):
    """방금 받은 네이버 실시간 응답을 krx_ref(KRX 기준가 1분 캐시)에도 넣는다 — 같은 주소를 두 번 부르지 않게 (sa-v274).
    값은 krx_ref.refs 와 같은 식 · 같은 필드로 만든다 (tests/test_analyze_speed_sa274.py 가 두 결과를 대조)."""
    if not close or diff is None or d.get("itemCode") != krx_code:
        return
    try:
        day = datetime.fromisoformat(str(d.get("localTradedAt"))).astimezone(KST).date()
    except (TypeError, ValueError):
        day = None
    ref = {"close": close, "prev": close - diff, "date": day, "status": d.get("marketStatus"),
           "change_pct": num(d.get("fluctuationsRatio")),
           "volume": num(d.get("accumulatedTradingVolumeRaw") or d.get("accumulatedTradingVolume"))}
    with krx_ref._LOCK:
        for t in (krx_code + ".KS", krx_code + ".KQ"):
            krx_ref._CACHE[t] = (ts, ref)


def fetch_naver_realtime_price(krx_code: str):
    """네이버 금융 폴링 API → 한국 주식 실시간 시세 (~1분 지연).

    yfinance(15~20분 지연)보다 훨씬 빠름. 장중 한국 종목에 우선 사용.

    Returns:
        dict {current_price, previous_close, market_status, source, market_session_type, local_traded_at,
              over_market(sa-v235), open, high, low, volume(sa-v278, 거래소 정규장)} 또는 None
    """
    if not krx_code:
        return None

    # 30초 캐시
    now_ts = time.time()
    cached = _NAVER_RT_CACHE.get(krx_code)
    if cached and (now_ts - cached[0]) < _NAVER_RT_TTL:
        return cached[1]

    try:
        url = f"https://polling.finance.naver.com/api/realtime/domestic/stock/{krx_code}"
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            ),
            "Referer": f"https://finance.naver.com/item/main.naver?code={krx_code}",
            "Accept": "application/json, text/plain, */*",
        }
        r = requests.get(url, headers=headers, timeout=5)
        if r.status_code != 200:
            return None
        data = r.json() or {}
        # 2026-11 확인: 응답이 {"datas": [...]} (새 형식)으로 바뀌어 예전 파서가 늘 None 을 돌려줬다.
        # 새 형식: closePrice(현재가), compareToPreviousClosePrice(전일 대비), marketStatus. 예전 형식도 계속 지원.
        def _n(v):
            return safe_float(str(v).replace(",", "")) if v not in (None, "") else None
        if data.get("datas"):
            d = data["datas"][0]
            current = _n(d.get("closePrice"))
            diff    = _n(d.get("compareToPreviousClosePrice"))
            prev    = (current - diff) if (current is not None and diff is not None) else None
            status  = d.get("marketStatus")
            # sa-v235: 세션 구분(regularMarket · afterMarket 등) · 체결 시각 · 대체거래소(NXT) 장외 시세
            session_type = d.get("marketSessionType")
            local_at     = d.get("localTradedAt")
            over_market  = _naver_over_market(d.get("overMarketPriceInfo"), _n)
            _share_krx_ref(krx_code, d, current, diff, now_ts, _n)
            day_bar = {k: _n(d.get(src)) for k, src in (("open", "openPrice"), ("high", "highPrice"), ("low", "lowPrice"),
                                                       ("volume", "accumulatedTradingVolume"))}
        else:
            areas = (data.get("result") or {}).get("areas") or []
            datas = (areas[0].get("datas") or []) if areas else []
            if not datas:
                return None
            d = datas[0]
            current = safe_float(d.get("nv"))    # 현재가
            prev    = safe_float(d.get("pcv"))   # 전일 종가
            status  = d.get("ms")
            session_type = local_at = over_market = None
            day_bar = {}
        if not current:
            return None
        result = {
            "current_price":  current,
            "previous_close": prev,
            "market_status":  status,   # "OPEN" / "CLOSE"
            "source":         "naver",
            "market_session_type": session_type,   # "regularMarket" | "afterMarket" | … (구형 응답은 None)
            "local_traded_at":     local_at,       # 체결 시각 ISO (KST)
            "over_market":         over_market,    # NXT 프리 · 애프터 시세 dict | None
            **day_bar,
        }
        _NAVER_RT_CACHE[krx_code] = (now_ts, result)
        return result
    except Exception as e:
        try:
            app.logger.warning(f"[naver-realtime] {krx_code}: {e}")
        except Exception:
            pass
        return None




def _ttl_cached(cache: dict, key, ttl_ok: int, ttl_empty: int, is_empty, fetch, max_entries: int = 300):
    """종목별 결과 메모리 캐시 (단일 프로세스 전제).

    - 데이터가 있으면 ttl_ok 초, 비어 있으면(일시 오류 가능) ttl_empty 초만 보관
    - 호출 측이 결과를 수정해도 캐시가 오염되지 않도록 깊은 복사본을 반환
    - 항목이 max_entries 를 넘으면 가장 오래된 것부터 제거
    """
    import copy
    now_ts = time.time()
    hit = cache.get(key)
    if hit and (now_ts - hit[0]) < hit[1]:
        return copy.deepcopy(hit[2])
    result = fetch()
    ttl = ttl_empty if is_empty(result) else ttl_ok
    with _TTL_CACHE_LOCK:   # gthread 다중 스레드에서 정리 중 dict 변경 충돌 방지
        cache[key] = (now_ts, ttl, copy.deepcopy(result))
        if len(cache) > max_entries:
            for k, _ in sorted(cache.items(), key=lambda kv: kv[1][0])[: len(cache) - max_entries]:
                cache.pop(k, None)
    return result


_TTL_CACHE_LOCK = threading.Lock()
_KR_ANNUAL_CACHE = {}              # 네이버 연간 재무 (sa-v274, integration 과 같은 10분 · 빈 결과 2분)
_DART_YEAR_CACHE = {}              # (종목코드, 연도) → 그 해 분기 원자료 (sa-v274)
_SUMMARY_KO_CACHE = {}             # 회사 소개 번역 (sa-v274)
_KR_QUARTERLY_CACHE = {}
_KR_QUARTERLY_TTL = 6 * 3600       # 분기 실적: 자주 바뀌지 않음
_KR_ANALYST_CACHE = {}
_KR_ANALYST_TTL = 3600             # 증권사 리포트: 하루 몇 건 수준
_KR_EMPTY_TTL = 600                # 빈 결과(조회 실패 포함)는 10분만 보관


# ── 섹터/테마 강도 (Sector Strength) ───────────────────────────
US_SECTOR_ETFS = [
    ("XLK",  "기술 (Technology)"),
    ("XLC",  "통신 서비스"),
    ("XLY",  "임의 소비재"),
    ("XLP",  "필수 소비재"),
    ("XLF",  "금융"),
    ("XLV",  "헬스케어"),
    ("XLI",  "산업재"),
    ("XLE",  "에너지"),
    ("XLB",  "소재"),
    ("XLU",  "유틸리티"),
    ("XLRE", "부동산"),
]

_SECTOR_CACHE = {}
_SECTOR_TTL = 300  # 5분


def _fetch_us_sector_strength():
    """미국 11개 SPDR 섹터 ETF 강도 점수."""
    import math
    now_ts = time.time()
    cached = _SECTOR_CACHE.get("US")
    if cached and (now_ts - cached[0]) < _SECTOR_TTL:
        return cached[1]

    results = []
    try:
        tickers = [t for t, _ in US_SECTOR_ETFS]
        data = yf.download(
            " ".join(tickers),
            period="3mo", interval="1d",
            group_by="ticker", progress=False, threads=True, auto_adjust=False,
        )
    except Exception as e:
        app.logger.warning(f"[sector US] download failed: {e}")
        return []

    for ticker, name in US_SECTOR_ETFS:
        try:
            try:
                df = data[ticker]
            except (KeyError, TypeError):
                continue
            df = df.dropna(subset=["Close"])
            if df.empty or len(df) < 22:
                continue
            close = df["Close"]; vol = df["Volume"]
            cur = float(close.iloc[-1])
            chg_1d = (cur / float(close.iloc[-2])  - 1) * 100 if len(close) >= 2  else 0.0
            chg_1w = (cur / float(close.iloc[-6])  - 1) * 100 if len(close) >= 6  else 0.0
            chg_1m = (cur / float(close.iloc[-22]) - 1) * 100 if len(close) >= 22 else 0.0
            avg_vol = float(vol.tail(20).mean()) or 1.0
            vol_ratio = float(vol.iloc[-1]) / avg_vol if avg_vol else 1.0
            # 강도 점수: 모멘텀 가중 + 거래량 로그 보정
            score = (0.3 * chg_1d + 0.4 * chg_1w + 0.3 * chg_1m
                     + math.log(max(vol_ratio, 0.1)) * 3.0)
            results.append({
                "ticker":    ticker,
                "name":      name,
                "price":     round(cur, 2),
                "change_1d": round(chg_1d, 2),
                "change_1w": round(chg_1w, 2),
                "change_1m": round(chg_1m, 2),
                "vol_ratio": round(vol_ratio, 2),
                "score":     round(score, 2),
            })
        except Exception as e:
            app.logger.warning(f"[sector US] {ticker}: {e}")
            continue

    results.sort(key=lambda x: x["score"], reverse=True)
    _SECTOR_CACHE["US"] = (now_ts, results)
    return results


def _fetch_kr_theme_strength():
    """네이버 금융 테마 페이지(6페이지) 스크래핑 → 한국 테마 강도."""
    from bs4 import BeautifulSoup
    now_ts = time.time()
    cached = _SECTOR_CACHE.get("KR")
    if cached and (now_ts - cached[0]) < _SECTOR_TTL:
        return cached[1]

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Safari/537.36"
        ),
        "Referer": "https://finance.naver.com/sise/theme.naver",
    }
    results = []
    seen_names = set()

    def _parse_num(text):
        if not text: return None
        t = text.strip().replace(",", "").replace("+", "").replace("%", "")
        if not t or t == "-": return None
        try: return float(t)
        except ValueError: return None

    for page in range(1, 7):  # ~200개
        try:
            url = f"https://finance.naver.com/sise/theme.naver?&page={page}"
            r = requests.get(url, headers=headers, timeout=8)
            if r.status_code != 200:
                continue
            # 네이버는 EUC-KR
            try:
                html = r.content.decode("euc-kr", errors="replace")
            except Exception:
                html = r.text
            soup = BeautifulSoup(html, "html.parser")
            # 테마 테이블 — class type_1 theme
            table = soup.find("table", class_=lambda c: c and "type_1" in c)
            if not table:
                continue
            for tr in table.find_all("tr"):
                tds = tr.find_all("td")
                if len(tds) < 7:
                    continue
                name_a = tds[0].find("a")
                if not name_a:
                    continue
                theme_name = name_a.get_text(strip=True)
                if not theme_name or theme_name in seen_names:
                    continue
                href = name_a.get("href", "")
                theme_url = "https://finance.naver.com" + href if href.startswith("/") else href
                # 테마 번호 추출 (?no=123)
                m_no = re.search(r"[?&]no=(\d+)", href or "")
                theme_no = m_no.group(1) if m_no else None
                # 컬럼: [0]테마명 [1]전일대비 [2]최근3일 [3]전일대비등락그래프?
                # 실제 네이버 구조: [0]테마명 [1]전일대비 [2]최근3일등락률 [3]전일대비등락그래프
                #                  [4]상승 [5]보합 [6]하락 [7]주도주
                chg_1d = _parse_num(tds[1].get_text(strip=True))
                chg_3d = _parse_num(tds[2].get_text(strip=True))
                # 일부 페이지에서 컬럼 위치가 다를 수 있어 안전하게
                up = flat = down = None
                # 마지막 직전 세 컬럼이 상승/보합/하락
                if len(tds) >= 7:
                    up   = _parse_num(tds[-4].get_text(strip=True)) if len(tds) >= 8 else _parse_num(tds[4].get_text(strip=True))
                    flat = _parse_num(tds[-3].get_text(strip=True)) if len(tds) >= 8 else _parse_num(tds[5].get_text(strip=True))
                    down = _parse_num(tds[-2].get_text(strip=True)) if len(tds) >= 8 else _parse_num(tds[6].get_text(strip=True))
                if chg_1d is None:
                    continue
                if chg_3d is None: chg_3d = chg_1d
                up   = int(up)   if up   is not None else 0
                flat = int(flat) if flat is not None else 0
                down = int(down) if down is not None else 0
                total = max(up + flat + down, 1)
                breadth = (up - down) / total * 100  # -100 ~ +100
                # 강도 점수: 모멘텀 가중 + 폭(breadth) 보정
                score = 0.45 * chg_1d + 0.35 * chg_3d + 0.20 * (breadth * 0.5)
                # 주도주(있으면)
                leaders = []
                if len(tds) >= 8:
                    leader_cell = tds[-1]
                    for a in leader_cell.find_all("a")[:3]:
                        nm = a.get_text(strip=True)
                        if nm:
                            leaders.append(nm)
                seen_names.add(theme_name)
                results.append({
                    "name":      theme_name,
                    "url":       theme_url,
                    "theme_no":  theme_no,
                    "change_1d": round(chg_1d, 2),
                    "change_3d": round(chg_3d, 2),
                    "up":        up,
                    "flat":      flat,
                    "down":      down,
                    "breadth":   round(breadth, 1),
                    "leaders":   leaders,
                    "score":     round(score, 2),
                })
        except Exception as e:
            app.logger.warning(f"[sector KR] page {page}: {e}")
            continue

    results.sort(key=lambda x: x["score"], reverse=True)
    _SECTOR_CACHE["KR"] = (now_ts, results)
    return results


# ── 홈 시황 대시보드 ────────────────────────────────────────
_MARKET_OVERVIEW_CACHE = {"ts": 0.0, "data": None}
_MARKET_OVERVIEW_TTL = 60          # 지수는 1분 캐시

_OVERVIEW_INDICES = [
    # (symbol, label, market, kind)  kind: index|fx|vix
    # sa-v246: 지수 4개(한국 → 미국) 먼저, 보조 2개(환율 · VIX) 뒤 — 화면 .md-idx-main / .md-idx-aux 순서와 같다
    ("^KS11",  "KOSPI",   "KR", "index"),
    ("^KQ11",  "KOSDAQ",  "KR", "index"),
    ("^GSPC",  "S&P 500", "US", "index"),
    ("^IXIC",  "나스닥",   "US", "index"),
    ("KRW=X",  "USD/KRW", "KR", "fx"),
    ("^VIX",   "VIX",     "US", "vix"),
]


_NAVER_INDEX = {"^KS11": "KOSPI", "^KQ11": "KOSDAQ"}

# ── sa-v246 주요 지수 경량 실시간(15초) ─────────────────────────────────────────
# 한국 지수는 Yahoo 일봉이 장 마감 후 당일 봉 종가가 비어(NaN) 전날 값이 '오늘'로 보이는 일이 있어
# (2026-11-20: KOSPI 실제 4,869.96 -5.21% 인데 5,137.89 +1.39% 로 표시) 실시간 소스를 먼저 본다.
# 소스 우선순위: KOSPI · KOSDAQ 토스 → 네이버 → Yahoo / S&P 500 · 나스닥 네이버 → Yahoo / USD/KRW 네이버 환율 → Yahoo.
# VIX 는 기존 60초 overview(Yahoo)만. Yahoo 폴백은 overview 재구성(yf.download 1회)에서만 — 15초 live 는 토스 · 네이버만.
_INDICES_LIVE_TTL = 15
_INDICES_LIVE_LOCK = threading.Lock()
_INDICES_LIVE_CACHE = {"ts": 0.0, "items": {}, "tried": {}}   # items: 심볼 → {"value", "change_pct", "ts", "src"}
_INDICES_LIVE_TIMEOUT = 3.0
_INDICES_LIVE_REUSE = 30            # overview 재구성 때 이 초 안의 live 값은 다시 받지 않고 재사용
_INDICES_SRC_COOLDOWN = 60          # 소스별 실패 쿨다운 (overview · live 공용)
_INDICES_SRC_FAIL = {}              # 소스 → 쿨다운 끝 시각
_INDICES_LIVE_KR = ("^KS11", "^KQ11", "KRW=X")
_INDICES_LIVE_US = ("^GSPC", "^IXIC")
_TOSS_INDEX = {"^KS11": "KOSPI", "^KQ11": "KOSDAQ"}
_NAVER_WORLD_INDEX = {"^GSPC": ".INX", "^IXIC": ".IXIC"}
_NAVER_FX_URL = "https://m.stock.naver.com/front-api/marketIndex/productDetail?category=exchange&reutersCode=FX_USDKRW"
_NAVER_FALLING = ("FALLING", "LOWER_LIMIT")
_NAVER_US_DELAY_LOGGED = {"done": False}


def _src_ok(src, now=None):
    return (now if now is not None else time.time()) >= _INDICES_SRC_FAIL.get(src, 0.0)


def _src_fail(src, now=None):
    _INDICES_SRC_FAIL[src] = (now if now is not None else time.time()) + _INDICES_SRC_COOLDOWN


def _naver_num(v):
    return safe_float(str(v if v is not None else "").replace(",", "").strip())


def _naver_signed(ratio, type_name):
    """네이버 등락률 — 하락(FALLING · LOWER_LIMIT)인데 양수로 오면 음수로 보정."""
    v = _naver_num(ratio)
    if v is not None and v > 0 and str(type_name or "").upper() in _NAVER_FALLING:
        v = -v
    return v


def _parse_naver_index_basic(j):
    """m.stock.naver.com/api/index/{코드}/basic · api.stock.naver.com/index/{코드}/basic → {value, change_pct} | None."""
    if not isinstance(j, dict):
        return None
    val = _naver_num(j.get("closePrice"))
    chg = _naver_signed(j.get("fluctuationsRatio"), (j.get("compareToPreviousPrice") or {}).get("name"))
    if not val or val <= 0 or chg is None:
        return None
    return {"value": round(val, 2), "change_pct": round(chg, 2)}


def _parse_naver_fx(j):
    """네이버 환율 productDetail(FX_USDKRW) → {value, change_pct} | None. 값은 result.closePrice(콤마 제거)."""
    r = (j or {}).get("result") if isinstance(j, dict) else None
    if not isinstance(r, dict):
        return None
    val = _naver_num(r.get("closePrice"))
    chg = _naver_signed(r.get("fluctuationsRatio"), (r.get("fluctuationsType") or {}).get("name"))
    if not val or val <= 0 or chg is None:
        return None
    return {"value": round(val, 2), "change_pct": round(chg, 2)}


def _naver_json(url, timeout):
    """200 이 아니면(401/403/429/5xx 등) · 타임아웃 · JSON 파싱 실패 → 예외 (호출 쪽이 쿨다운)."""
    r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=timeout)
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}")
    return r.json()


def _live_fetch(syms, timeout=_INDICES_LIVE_TIMEOUT, now=None):
    """외부 조회(토스 · 네이버). → {심볼: {"value", "change_pct", "src"}} — 받은 것만. 예외 없음.
    소스마다 실패(HTTP 오류 · 타임아웃 · 파싱 실패 · 일부 누락)면 60초 쿨다운, 쿨다운 중인 소스는 건너뛴다.
    토스 자격증명이 없으면(is_enabled False) 실패로 세지 않고 바로 네이버로."""
    want = [s for s in dict.fromkeys(syms or []) if s in _NAVER_INDEX or s in _NAVER_WORLD_INDEX or s == "KRW=X"]
    got = {}
    # ① 토스 (KOSPI · KOSDAQ)
    tsyms = [s for s in want if s in _TOSS_INDEX]
    if tsyms and toss_api.is_enabled() and _src_ok("toss", now):
        try:
            r = toss_api.get_market_indicator_prices([_TOSS_INDEX[s] for s in tsyms], timeout=timeout) or {}
        except Exception:
            r = {}
        for s in tsyms:
            q = r.get(_TOSS_INDEX[s])
            if q and q.get("value") and q.get("change_pct") is not None:
                got[s] = {"value": round(float(q["value"]), 2), "change_pct": round(float(q["change_pct"]), 2), "src": "toss"}
        if any(s not in got for s in tsyms):
            _src_fail("toss", now)
    # ② 네이버 한국 지수 · ③ 네이버 해외 지수 · ④ 네이버 환율 — 소스 단위로 첫 실패에서 멈추고 쿨다운
    plans = (
        ("naver_kr", [s for s in want if s in _NAVER_INDEX and s not in got],
         lambda s: f"https://m.stock.naver.com/api/index/{_NAVER_INDEX[s]}/basic", _parse_naver_index_basic),
        ("naver_us", [s for s in want if s in _NAVER_WORLD_INDEX],
         lambda s: f"https://api.stock.naver.com/index/{_NAVER_WORLD_INDEX[s]}/basic", _parse_naver_index_basic),
        ("naver_fx", [s for s in want if s == "KRW=X"], lambda s: _NAVER_FX_URL, _parse_naver_fx),
    )
    for src, ss, url_of, parse in plans:
        if not ss or not _src_ok(src, now):
            continue
        for s in ss:
            try:
                j = _naver_json(url_of(s), timeout)
                q = parse(j)
                if not q:
                    raise ValueError("parse")
                if src == "naver_us" and not _NAVER_US_DELAY_LOGGED["done"]:
                    _NAVER_US_DELAY_LOGGED["done"] = True
                    dt = j.get("delayTime", (j.get("stockExchangeType") or {}).get("delayTime"))
                    app.logger.info(f"[indices-live] 네이버 해외 지수 delayTime={dt} ({j.get('delayTimeName')})")
                got[s] = {**q, "src": src}
            except Exception as e:
                app.logger.warning(f"[indices-live] {src} {s} 실패 → {_INDICES_SRC_COOLDOWN}초 쿨다운: {e}")
                _src_fail(src, now)
                break
    return got


# ── sa-v251 시황 브리핑 장외 선물 (수신 때만 호출) ───────────────────────────────────
# 네이버 CME 연결 선물 → (오류 · 타임아웃 칸만) Yahoo ES=F · NQ=F 폴백. 네이버 marketStatus CLOSE(주말 · 점검)는
# 정상 휴장이라 쿨다운 · 폴백 없이 건너뛴다(브리핑은 현물 종가 유지). 전체 3초 예산.
_US_FUTURES = (("^GSPC", "EScv1", "ES=F", "S&P 500"), ("^IXIC", "NQcv1", "NQ=F", "나스닥100"))
_US_FUTURES_BUDGET = 3.0
_US_FUTURES_MIN_LEFT = 0.4
_NAVER_FUT_DELAY_LOGGED = {"done": False}


def _fetch_us_futures_snapshot():
    """→ {"^GSPC"|"^IXIC": {value, change_pct, label, futures_symbol, src, (delay_min)}} — 받은 것만. 예외 없음."""
    deadline = time.monotonic() + _US_FUTURES_BUDGET
    left = lambda: deadline - time.monotonic()
    tmo = lambda: min(1.8, max(0.4, left()))
    got, retry = {}, []
    naver_on, yahoo_on = _src_ok("naver_fut"), _src_ok("yahoo_fut")   # 쿨다운은 호출 시작 때 1번만 본다(칸끼리 막지 않음)
    for i, (sym, nsym, ysym, label) in enumerate(_US_FUTURES):
        if not naver_on:
            retry.append((sym, ysym, label))
            continue
        if i > 0 and left() < _US_FUTURES_MIN_LEFT:          # 두 번째 네이버 요청 앞 예산 가드
            retry.append((sym, ysym, label))
            continue
        try:
            j = _naver_json(f"https://api.stock.naver.com/futures/{nsym}/basic", tmo())
            if isinstance(j, dict) and str(j.get("marketStatus") or "").upper() == "CLOSE":
                continue                                    # 정상 휴장 — 쿨다운 · 폴백 없음
            q = _parse_naver_index_basic(j)
            if not q:
                raise ValueError("parse")
            dt = j.get("delayTime", (j.get("stockExchangeType") or {}).get("delayTime"))
            if not _NAVER_FUT_DELAY_LOGGED["done"]:
                _NAVER_FUT_DELAY_LOGGED["done"] = True
                app.logger.info(f"[us-futures] 네이버 CME 선물 delayTime={dt} ({j.get('delayTimeName')})")
            row = {**q, "label": label, "futures_symbol": nsym, "src": "naver_fut"}
            dm = _naver_num(dt)
            if dm and dm > 0:
                row["delay_min"] = int(dm) if float(dm).is_integer() else dm
            got[sym] = row
        except Exception as e:
            app.logger.warning(f"[us-futures] naver_fut {nsym} 실패 → {_INDICES_SRC_COOLDOWN}초 쿨다운: {e}")
            _src_fail("naver_fut")
            retry.append((sym, ysym, label))
    for sym, ysym, label in retry:                           # 실패한 칸만 Yahoo (delay_min 없음)
        if left() < _US_FUTURES_MIN_LEFT or not yahoo_on:
            break
        try:
            r = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{ysym}?interval=1d&range=1d",
                             headers={"User-Agent": _IMP_BROWSER_UA}, timeout=tmo())
            if r.status_code != 200:
                raise RuntimeError(f"HTTP {r.status_code}")
            meta = ((r.json().get("chart") or {}).get("result") or [{}])[0].get("meta") or {}
            px, prev = safe_float(meta.get("regularMarketPrice")), safe_float(meta.get("chartPreviousClose"))
            if not px or px <= 0:
                raise ValueError("price")
            chg = round((px / prev - 1) * 100, 2) if prev and prev > 0 else None
            got[sym] = {"value": round(px, 2), "change_pct": chg, "label": label, "futures_symbol": ysym, "src": "yahoo_fut"}
        except Exception as e:
            app.logger.warning(f"[us-futures] yahoo_fut {ysym} 실패 → {_INDICES_SRC_COOLDOWN}초 쿨다운: {e}")
            _src_fail("yahoo_fut")
    return got


def _live_store(got, ts=None):
    """받은 값을 live 캐시에 넣는다 — 기존 dict 를 고치지 않고 새 dict 로 바꿔 끼움(읽는 쪽과 경합 없음)."""
    if not got:
        return
    ts = ts if ts is not None else time.time()
    items = dict(_INDICES_LIVE_CACHE.get("items") or {})
    for s, q in got.items():
        items[s] = {"value": q["value"], "change_pct": q["change_pct"], "ts": ts, "src": q.get("src")}
    _INDICES_LIVE_CACHE["items"] = items
    _INDICES_LIVE_CACHE["ts"] = ts


def _live_recent(sym, max_age, now=None):
    it = (_INDICES_LIVE_CACHE.get("items") or {}).get(sym)
    now = now if now is not None else time.time()
    return it if it and now - it.get("ts", 0) < max_age else None


def _refresh_indices_live(syms, now=None):
    """15초 캐시 · non-blocking 락. 이미 다른 요청이 갱신 중이면 기다리지 않고 False(기존 캐시를 그대로 씀)."""
    now = now if now is not None else time.time()
    tried = _INDICES_LIVE_CACHE.get("tried") or {}
    need = [s for s in syms if now - max((_live_recent(s, 10 ** 9, now) or {}).get("ts", 0), tried.get(s, 0)) >= _INDICES_LIVE_TTL]
    if not need:
        return False
    if not _INDICES_LIVE_LOCK.acquire(blocking=False):
        return False
    try:
        t2 = dict(_INDICES_LIVE_CACHE.get("tried") or {})
        for s in need:
            t2[s] = now
        _INDICES_LIVE_CACHE["tried"] = t2
        _live_store(_live_fetch(need, timeout=_INDICES_LIVE_TIMEOUT))
        return True
    finally:
        _INDICES_LIVE_LOCK.release()


def _overlay_live_indices(payload):
    """응답 복사본의 indices value · change_pct(+ 5분봉 끝점 · prev_close)에만 더 최신(ts 큰) live 값을 덮어쓴다. trend · 공유 캐시는 그대로."""
    items = _INDICES_LIVE_CACHE.get("items") or {}
    if not payload or not items:
        return payload
    out = dict(payload)
    rows = []
    for it in payload.get("indices") or []:
        lv = items.get(it.get("symbol"))
        if lv and lv.get("ts", 0) > (it.get("ts") or 0):
            it = {**it, "value": lv["value"], "change_pct": lv["change_pct"], "ts": lv["ts"]}
            # sa-v270: 당일 5분봉이면 기준가와 끝점도 같은 실시간 값으로 (복사본만 — 공유 캐시의 spark 는 그대로).
            # 20일 일봉 폴백은 기준가(점선) 없이 그대로 둔다
            if it.get("spark_mode") == "intraday":
                it["prev_close"] = _calc_prev_close(lv["value"], lv["change_pct"])
                if len(it.get("spark") or []) >= 2 and _is_finite(lv["value"]):
                    it["spark"] = it["spark"][:-1] + [round(float(lv["value"]), 4)]
        rows.append(it)
    out["indices"] = rows
    return out


@app.route("/api/market/overview")
def market_overview():
    """홈 대시보드용 주요 지수 + 거시 지표 스냅샷 (1분 캐시). 장 상태(장중·마감·휴장 사유)는 캐시와 별개로 매번 계산."""
    kr, us = market_hours.market_status("KR"), market_hours.market_status("US")
    return jsonify({**_overlay_live_indices(_market_overview_payload()), "kr_open": kr["open"], "us_open": us["open"],
                    "kr_status": kr, "us_status": us, "kr_holiday": kr["holiday"], "us_holiday": us["holiday"]})


def _index_trend_from(data, sym, mkt, live=None):
    """홈 시황 yf.download 결과(2개월 일봉)에서 지수 {close, ma20, ret5}. live(네이버 현재가)가 있으면 오늘 값으로 덮어쓴다
    (Yahoo 한국 지수 일봉은 하루 늦는 일이 잦다). 21개 미만 · 실패면 None. 추가 네트워크 호출 없음."""
    try:
        df = data[sym].dropna(subset=["Close"])
        closes = [float(v) for v in df["Close"].tolist()]
        if live:
            tz = market_hours.TZ.get(mkt) or market_hours.TZ["US"]
            today = datetime.now(tz).date()
            last_d = df.index[-1].date() if len(df) else None
            if last_d == today:
                closes[-1] = float(live)
            elif abs(closes[-1] - float(live)) > 1e-6:
                closes.append(float(live))
        st = market_regime.index_stats(closes)
        return {k: round(v, 4) for k, v in st.items()} if st else None
    except Exception:
        return None


def _index_trend(market):
    """대표 지수(KR KOSPI · US S&P 500) {close, ma20, ret5, source} — 이미 조회된 값만 (네트워크 호출 0).
    ① 홈 시황 캐시(24시간 안) → ② 벤치마크 일봉 캐시(/ai-bots 차트 · 랭킹, 나이 무관) → ③ market_breadth_daily 지수 종가(DB)."""
    sym = market_breadth.INDEX_SYMBOL[market]
    c = _MARKET_OVERVIEW_CACHE
    if c.get("data") and time.time() - c.get("ts", 0) < 86400:
        it = next((x for x in (c["data"].get("indices") or []) if x.get("symbol") == sym), None)
        if it and it.get("trend"):
            return dict(it["trend"], source="홈 시황 캐시")
    b = _BENCHMARK_CACHE.get(sym)
    if b and b.get("data"):
        st = market_regime.index_stats([r["close"] for r in b["data"]])
        if st:
            return dict(st, source="벤치마크 캐시")
    try:
        rows = MarketBreadthDaily.query.filter_by(market=market).order_by(MarketBreadthDaily.trade_date.desc()).limit(40).all()
        st = market_regime.index_stats([r.index_close for r in reversed(rows)])
        if st:
            return dict(st, source="시장 폭 지수 종가")
    except Exception:
        db.session.rollback()
    return None


def _cached_vix():
    """홈 시황 캐시의 VIX (24시간 안) | None — 네트워크 호출 없음."""
    c = _MARKET_OVERVIEW_CACHE
    if c.get("data") and time.time() - c.get("ts", 0) < 86400:
        it = next((x for x in (c["data"].get("indices") or []) if x.get("symbol") == "^VIX"), None)
        return (it or {}).get("value")
    return None


def _spark_from(data, sym, n=20):
    """sa-v269 홈 지수 미니 스파크라인(sa-v270 부터 5분봉이 없을 때만 쓰는 폴백): 이미 받은 일봉 Close 에서 최근 최대 n개 종가 (추가 호출 0).
    2개 미만 · 실패면 [], NaN/inf 는 제외."""
    try:
        closes = data[sym]["Close"].dropna().tail(n)
        vals = [round(float(v), 4) for v in closes.tolist() if math.isfinite(float(v))]
        return vals if len(vals) >= 2 else []
    except Exception:
        return []


# sa-v270 홈 지수 스파크라인: 당일 분봉 (시황 1분 캐시와 별개로 3분, 두 시장 모두 마감이면 10분)
# 네이버 실시간 1분봉(지수 4 · 환율) 우선 → 못 채운 심볼과 VIX 만 야후 5분봉(한국 지수는 약 20분 지연)
_INTRADAY_SPARK_TTL = 180
_INTRADAY_SPARK_TTL_CLOSED = 600
_INTRADAY_SPARK_RETRY = 60        # 실패 뒤 재시도 간격 (시황 응답이 매번 느려지지 않게)
_INTRADAY_SPARK_LOCK = threading.Lock()
_INTRADAY_SPARK_CACHE = {"ts": 0.0, "tried": 0.0, "items": {}}   # items[sym] = {"points": [...], "session_date": "YYYY-MM-DD"}


def _is_finite(v):
    try:
        return v is not None and math.isfinite(float(v))
    except (TypeError, ValueError):
        return False


def _spark_tz(sym, mkt):
    """5분봉을 하루로 자르는 시간대. 환율은 야후 원본 시간대(런던) — 자정이 한국 외환시장 개장(09:00 KST, 서머타임 08:00)과 맞는다."""
    if sym == "KRW=X":
        from zoneinfo import ZoneInfo
        return ZoneInfo("Europe/London")
    return market_hours.TZ.get(mkt) or market_hours.TZ["US"]


def _parse_intraday(data, sym, mkt):
    """5일치 5분봉에서 가장 최근 거래일만 {"points", "session_date"} | None."""
    try:
        close = data[sym]["Close"].dropna()
        close = close[[math.isfinite(float(v)) for v in close.tolist()]]
        if close.empty:
            return None
        if close.index.tz is None:
            close = close.tz_localize("UTC")
        close = close.tz_convert(_spark_tz(sym, mkt))
        last = close.index[-1].date()
        return {"points": [round(float(v), 4) for v in close[close.index.date == last].tolist()], "session_date": str(last)}
    except Exception:
        return None


_SPARK_MAX_POINTS = 80
_NAVER_CHART_SRC = {s: "naver_chart_kr" for s in _NAVER_INDEX} | {s: "naver_chart_us" for s in _NAVER_WORLD_INDEX} | {"KRW=X": "naver_chart_fx"}


def _naver_chart_url(sym):
    if sym in _NAVER_INDEX:
        return f"https://api.stock.naver.com/chart/domestic/index/{_NAVER_INDEX[sym]}?periodType=day"
    if sym in _NAVER_WORLD_INDEX:
        return f"https://api.stock.naver.com/chart/foreign/index/{_NAVER_WORLD_INDEX[sym]}?periodType=day"
    return ("https://m.stock.naver.com/front-api/chart/pricesByPeriod?reutersCode=FX_USDKRW"
            "&category=exchange&chartInfoType=marketindex&scriptChartType=day")


def _downsample(pts, limit=_SPARK_MAX_POINTS):
    """균일 간격으로 limit 개까지 줄인다. 첫 점과 마지막 점은 항상 남는다."""
    n = len(pts)
    if n <= limit:
        return list(pts)
    return [pts[round(i * (n - 1) / (limit - 1))] for i in range(limit)]


def _parse_naver_chart(j, sym):
    """네이버 당일 분봉 → {"points", "session_date"} | None. priceInfos = 가장 최근 세션만(직전 세션은 lastPriceInfos 로 따로 옴),
    시각 localDateTime(현지 YYYYMMDDHHMMSS) · 값 currentPrice. 환율은 result 안에 있고 고시마다 1건이라 분당 마지막 값만 쓴다."""
    if not isinstance(j, dict):
        return None
    box = j.get("result") if sym == "KRW=X" else j
    bars = {}
    for b in sorted(((box or {}).get("priceInfos") or []), key=lambda b: str(b.get("localDateTime") or "")):
        t, v = str(b.get("localDateTime") or ""), _naver_num(b.get("currentPrice"))
        if len(t) >= 12 and t[:12].isdigit() and _is_finite(v) and v > 0:
            bars[t[:12]] = round(float(v), 4)
    if not bars:
        return None
    if sym != "KRW=X":                             # 지수는 하루 안에서 끝난다 — 날짜가 섞여 오면 최근 날짜만 (환율은 자정을 넘김)
        last = max(bars)[:8]
        bars = {t: v for t, v in bars.items() if t[:8] == last}
    d = min(bars)
    return {"points": _downsample(list(bars.values())), "session_date": f"{d[:4]}-{d[4:6]}-{d[6:8]}"}


def _naver_sparks():
    """네이버로 채운 심볼만 {심볼: 엔트리}. 실패한 소스는 60초 쿨다운(현재가 조회의 쿨다운과는 별개), 예외 없음.
    점이 2개 미만(개장 직후 · 개장 전)은 정상 응답이라 쿨다운 없이 그 심볼만 야후로 넘긴다."""
    from concurrent.futures import ThreadPoolExecutor
    ok = {src: _src_ok(src) for src in set(_NAVER_CHART_SRC.values())}      # 쿨다운은 시작 때 1번만 — 같은 소스의 다른 심볼은 막지 않음
    want = [s for s, src in _NAVER_CHART_SRC.items() if ok[src]]
    if not want:
        return {}

    def one(sym):
        src = _NAVER_CHART_SRC[sym]
        try:
            return _parse_naver_chart(_naver_json(_naver_chart_url(sym), _INDICES_LIVE_TIMEOUT), sym)
        except Exception as ex:
            app.logger.warning(f"[intraday_spark] {src} {sym} 실패 → {_INDICES_SRC_COOLDOWN}초 쿨다운: {ex}")
            _src_fail(src)
            return None
    with ThreadPoolExecutor(max_workers=len(want)) as ex:                   # 동시에 받아 홈 응답 지연을 요청 1건 수준으로
        return {s: e for s, e in zip(want, ex.map(one, want)) if e and len(e["points"]) >= 2}


def _yahoo_sparks(syms):
    """야후 5분봉 요청 1번(5일 — 주말 · 휴일 · 개장 전에도 직전 세션이 있도록). 예외 없음."""
    if not syms:
        return {}
    try:
        data = yf.download(" ".join(syms), period="5d", interval="5m",
                           group_by="ticker", progress=False, threads=True, auto_adjust=False)
    except Exception as e:
        app.logger.warning(f"[intraday_spark] yahoo {e}")
        return {}
    return {s: e for s, _l, m, _k in _OVERVIEW_INDICES if s in syms and (e := _parse_intraday(data, s, m))}


def _intraday_sparks(force_refresh=False):
    """지수 6개의 최근 거래일 분봉 — 네이버 우선, 못 채운 심볼(VIX 는 항상)만 야후.
    실패하면 기존 캐시 유지(없으면 {}), 예외를 밖으로 내지 않는다."""
    c = _INTRADAY_SPARK_CACHE

    def fresh():
        now = time.time()
        if now - c["tried"] < _INTRADAY_SPARK_RETRY:
            return True
        opened = any(market_hours.market_status(m)["open"] for m in ("KR", "US"))
        return bool(c["items"]) and now - c["ts"] < (_INTRADAY_SPARK_TTL if opened else _INTRADAY_SPARK_TTL_CLOSED)

    locked = False
    try:
        if not force_refresh and fresh():
            return c["items"]
        # 다른 요청이 받는 중이면 기존 값으로, 아직 아무것도 없으면 잠깐만 기다림
        locked = _INTRADAY_SPARK_LOCK.acquire(blocking=False) if c["items"] else _INTRADAY_SPARK_LOCK.acquire(timeout=5)
        if not locked or (not force_refresh and fresh()):
            return c["items"]
        c["tried"] = time.time()
        got = _naver_sparks()
        got.update(_yahoo_sparks([s for s, *_ in _OVERVIEW_INDICES if s not in got]))
        if got:
            c["items"] = {**c["items"], **got}      # 일부만 받았으면 나머지는 기존 값
            c["ts"] = time.time()
    except Exception as e:
        app.logger.warning(f"[intraday_spark] {e}")
    finally:
        if locked:
            _INTRADAY_SPARK_LOCK.release()
    return c["items"]


def _calc_prev_close(value, change_pct):
    """화면의 현재가 · 등락률에서 역산한 전 영업일 종가 — 끝점과 점선의 위아래가 등락 부호와 항상 맞는다. 계산 불가면 None."""
    if not (_is_finite(value) and _is_finite(change_pct)):
        return None
    base = 1.0 + float(change_pct) / 100.0
    return round(float(value) / base, 4) if base else None


def _build_intraday_spark(sym, mkt, value, change_pct, is_open, intraday_map, daily_data):
    """(spark, prev_close, spark_mode). 5분봉이 아예 없을 때만 20일 종가("daily", 점선 없음)로 폴백."""
    entry = (intraday_map or {}).get(sym)
    if entry:
        prev_close = _calc_prev_close(value, change_pct)
        pts = list(entry.get("points") or [])
        today = datetime.now(_spark_tz(sym, mkt)).date().isoformat()
        # 개장 직후 야후 지연: 어제 5분봉(또는 오늘 봉 1개)에 오늘 시세를 잇지 않고 [전일 종가 → 현재가]
        if len(pts) < 2 or (is_open and entry.get("session_date") != today):
            if prev_close is not None:
                return [prev_close, round(float(value), 4)], prev_close, "intraday"
        else:
            if _is_finite(value):
                v = round(float(value), 4)
                if round(pts[-1], 2) == round(v, 2):
                    pts[-1] = v                     # 소수 자리만 다른 같은 값이면 점을 늘리지 않음
                else:
                    pts.append(v)
            return pts, prev_close, "intraday"
    return _spark_from(daily_data, sym), None, "daily"


def _market_overview_payload(force_refresh=False):
    """6개 지수 + 미 10년물·금·달러 인덱스 + 매크로 국면. 홈 시황 캐시(1분)를 공유한다 (한 번의 yf.download).
    force_refresh=True (AI 봇 배치): 캐시를 건너뛰고 새로 받는다. 이때는 VIX·거시 지표를 실제로 받았을 때만 캐시를 덮어쓴다
    (실패한 응답이 기존 캐시를 지우지 않게 — 호출 쪽이 기존 캐시로 폴백)."""
    now = time.time()
    c = _MARKET_OVERVIEW_CACHE
    if not force_refresh and c["data"] and (now - c["ts"]) < _MARKET_OVERVIEW_TTL:
        # 선행지표가 비어 있던 응답인데 그새 백그라운드 갱신이 끝났으면 1분을 기다리지 않고 다시 만든다
        if not (c["data"].get("leading_indicators") is None and macro_mod.leading_snapshot(background=False)):
            return c["data"]

    out = []
    macro = {}
    try:
        symbols = [s for s, *_ in _OVERVIEW_INDICES] + [s for s, *_ in macro_mod.MACRO_SYMBOLS]
        # 같은 1회 요청에서 기간만 2개월 → 대표 지수 MA20 · 5거래일 수익률(강세장 Risk-Off 완화, market_regime)을 추가 호출 없이 계산
        data = yf.download(
            " ".join(symbols), period="2mo", interval="1d",
            group_by="ticker", progress=False, threads=True, auto_adjust=False,
        )
        # 실시간 소스: 30초 안의 live 캐시는 재사용, 나머지만 1번 조회(쿨다운 공용) → live 캐시에도 저장
        live_syms = _INDICES_LIVE_KR + _INDICES_LIVE_US
        fresh = {s: q for s in live_syms if (q := _live_recent(s, _INDICES_LIVE_REUSE, now))}
        need = [s for s in live_syms if s not in fresh]
        got = _live_fetch(need) if need else {}
        _live_store(got)
        opens = {m: bool(market_hours.market_status(m)["open"]) for m in ("KR", "US")}
        intraday = _intraday_sparks()              # 별도 3분 캐시 — force_refresh(봇 배치)여도 캐시를 그대로 씀

        def spark_fields(sym, mkt, value, chg):
            sp, pc, mode = _build_intraday_spark(sym, mkt, value, chg, opens[mkt], intraday, data)
            return {"spark": sp, "prev_close": pc, "spark_mode": mode}

        for sym, label, mkt, kind in _OVERVIEW_INDICES:
            nv = fresh.get(sym) or got.get(sym)
            if nv:
                # AI 봇 대표 지수 추세: 실시간 값은 한국만 오늘 봉으로 넣는다. 미국은 장 시작 전에도 네이버가 값을 주므로
                # 넣으면 '오늘' 봉이 생겨 MA20 · 5일 수익률이 바뀐다 → 미국은 무조건 Yahoo 일봉만(None).
                out.append({"symbol": sym, "label": label, "market": mkt, "kind": kind,
                            "value": nv["value"], "change_pct": nv["change_pct"], "ts": nv.get("ts") or now,
                            "trend": _index_trend_from(data, sym, mkt, nv.get("value") if mkt == "KR" else None),
                            **spark_fields(sym, mkt, nv["value"], nv["change_pct"])})
                continue
            try:
                df = data[sym].dropna(subset=["Close"])
                if df.empty:
                    continue
                cur = float(df["Close"].iloc[-1])
                prev = float(df["Close"].iloc[-2]) if len(df) >= 2 else None
                chg = ((cur / prev - 1) * 100) if prev else None
                val, chg = round(cur, 2), (round(chg, 2) if chg is not None else None)
                out.append({
                    "symbol": sym, "label": label, "market": mkt, "kind": kind,
                    "value": val,
                    "change_pct": chg,
                    "ts": now,
                    "trend": _index_trend_from(data, sym, mkt, None),
                    **spark_fields(sym, mkt, val, chg),
                })
            except Exception:
                continue
        # 거시 지표: 티커별로 실패해도 그 지표만 None
        for sym, key, label, kind in macro_mod.MACRO_SYMBOLS:
            try:
                q = macro_mod.parse_quote(data[sym]["Close"].tolist(), kind)
            except Exception:
                q = None
            macro[key] = {"symbol": sym, "label": label, "kind": kind, **q} if q else None
    except Exception as e:
        app.logger.warning(f"[market_overview] {e}")

    vix = next((it for it in out if it.get("symbol") == "^VIX"), None)
    lead = macro_mod.leading_snapshot()        # 선행지표 3종 (6시간 캐시 · 만료면 백그라운드 갱신, 여기서 기다리지 않음)
    macro["leading"] = lead
    macro["regime"] = macro_mod.macro_regime(vix, macro.get("tnx"), macro.get("gold"), macro.get("dxy"), is_korean=False, leading=lead)
    macro["regime_kr"] = macro_mod.macro_regime(vix, macro.get("tnx"), macro.get("gold"), macro.get("dxy"), is_korean=True, leading=lead)
    breadth = {}
    from flask import has_app_context
    if has_app_context():                      # 백그라운드에서 앱 컨텍스트 없이 불려도 시황 자체는 동작하게
        for _m in ("US", "KR"):
            try:                               # 홈 시황에 이미 있는 S&P 500 / KOSPI 값으로 오늘 시장 폭 줄의 지수 종가를 채움 (추가 호출 없음)
                ix = next((it for it in out if it.get("symbol") == market_breadth.INDEX_SYMBOL[_m]), None)
                if ix and ix.get("value"):
                    market_breadth.set_index_close(_m, datetime.now(market_hours.TZ[_m]).date(), ix["value"])
            except Exception:
                db.session.rollback()
            breadth[_m] = market_breadth.trend(_m)
    payload = {
        "indices": out,
        "macro": macro,
        # 8단계 AI 봇 등에서 바로 쓰는 구조화 필드 (macro.regime 과 같은 값)
        "regime": macro["regime"].get("regime"),
        "leading_indicators": lead,
        "breadth": breadth,
        "kr_open": _is_market_open("005930.KS"),
        "us_open": _is_market_open("AAPL"),
        "fetched_at": datetime.utcnow().isoformat() + "Z",
    }
    if out and (not force_refresh or _overview_macro_ok(payload)):
        _MARKET_OVERVIEW_CACHE.update(ts=now, data=payload)
    return payload


def _overview_macro_ok(d):
    """시황 응답에 국면 판정 입력(VIX + 거시 지표 1개 이상)이 실제로 들어 있는지."""
    d = d or {}
    vix = any(it.get("symbol") == "^VIX" and it.get("value") is not None for it in (d.get("indices") or []))
    m = d.get("macro") or {}
    return vix and any(m.get(k) for k in ("tnx", "gold", "dxy"))


@app.route("/api/market/indices-live")
def market_indices_live():
    """sa-v246 홈 주요 지수 15초 경량 갱신. 장 상태는 매 요청 계산 — 한국 장중이면 KOSPI · KOSDAQ · USD/KRW,
    미국 장중이면 S&P 500 · 나스닥만 갱신(15초 캐시 · non-blocking 락). 둘 다 마감이면 외부 호출 0.
    값은 overview 캐시 위에 더 최신 live 값을 덮은 복사본(trend 없음). overview 캐시가 없으면(콜드 스타트) live 값만."""
    kr_open = bool(market_hours.market_status("KR")["open"])
    us_open = bool(market_hours.market_status("US")["open"])
    syms = (_INDICES_LIVE_KR if kr_open else ()) + (_INDICES_LIVE_US if us_open else ())
    if syms:
        try:
            _refresh_indices_live(syms)
        except Exception as e:
            app.logger.warning(f"[indices-live] {e}")
    base = _MARKET_OVERVIEW_CACHE.get("data")
    items = _INDICES_LIVE_CACHE.get("items") or {}
    rows = []
    if base:
        for it in (_overlay_live_indices(base).get("indices") or []):
            rows.append({k: it.get(k) for k in ("symbol", "label", "market", "kind", "value", "change_pct")})
    else:
        for sym, label, mkt, kind in _OVERVIEW_INDICES:
            lv = items.get(sym) if sym in syms else None
            if lv:
                rows.append({"symbol": sym, "label": label, "market": mkt, "kind": kind,
                             "value": lv["value"], "change_pct": lv["change_pct"]})
    resp = jsonify({"indices": rows, "kr_open": kr_open, "us_open": us_open})
    resp.headers["Cache-Control"] = "no-store"
    return resp


def _kst_hm(iso):
    """UTC ISO('...Z') → 'MM-DD HH:MM KST' (실패하면 원문)."""
    try:
        from zoneinfo import ZoneInfo
        t = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
        return t.astimezone(ZoneInfo("Asia/Seoul")).strftime("%m-%d %H:%M KST")
    except Exception:
        return str(iso or "—")


def _save_breadth(market, payload):
    """섹터맵 스냅샷(백그라운드 스레드) → market_breadth_daily UPSERT. 지수 종가는 홈 시황 캐시에 오늘 값이 있으면 함께."""
    dd = (payload or {}).get("data_date")
    if not dd:
        return
    close = None
    c = _MARKET_OVERVIEW_CACHE.get("data") or {}
    if str(datetime.now(market_hours.TZ[market]).date()) == str(dd)[:10] and time.time() - _MARKET_OVERVIEW_CACHE.get("ts", 0) < 30 * 60:
        ix = next((it for it in (c.get("indices") or []) if it.get("symbol") == market_breadth.INDEX_SYMBOL[market]), None)
        close = (ix or {}).get("value")
    with app.app_context():
        try:
            market_breadth.upsert(market, dd, payload.get("advancing_count"), payload.get("declining_count"),
                                  payload.get("unchanged_count"), close)
        except Exception as e:
            db.session.rollback()
            app.logger.warning(f"[breadth] {market} {dd} 저장 실패: {e}")


_REGIME_EN = {"risk_on": "Risk-On", "neutral": "중립", "risk_off": "Risk-Off"}


def bot_macro_context(market, force_refresh=False):
    """AI 봇 배치용 매크로 국면 + 선행지표 1줄 (배치 시작 때 1회). 기본은 홈 시황 캐시·선행지표 6시간 캐시·시장 폭 표만 읽는다.
    force_refresh=True (장 마감 배치): 선행지표 3종 → 홈 시황(VIX·10년물·금·달러)을 지금 1회 새로 받아 캐시까지 갱신한 뒤 국면 판정.
    실패한 항목은 예외 없이 기존 캐시로 폴백. 시장 폭은 캐시 없이 DB(market_breadth_daily)를 매번 직접 읽으므로 항상 저장된 최신값.
    → {"regime", "label", "score", "line", "leading", "refresh"} — 자료가 없으면 regime neutral (봇은 기존 규칙 그대로).
    refresh = {"forced", "leading", "macro", "note"} — 로그용 갱신 상태 (note 는 1줄)."""
    refresh = {"forced": bool(force_refresh)}
    if force_refresh:
        try:
            lf = macro_mod.leading_force_refresh()          # 먼저 선행지표 → 아래 시황 국면 판정에 반영
            refresh["leading"] = {"ok": lf["ok"], "fallback": lf["fallback"], "fetched_at": lf["fetched_at"], "error": lf["error"]}
        except Exception as e:                              # 이론상 안 오지만 배치를 멈추지 않게
            refresh["leading"] = {"ok": False, "fallback": True, "fetched_at": None, "error": str(e)[:200]}
    snap = get_macro_snapshot(is_korean=(market == "KR"), force_refresh=force_refresh, status=refresh)
    reg = snap.get("regime") or {}
    regime = reg.get("regime") or "neutral"
    parts = [f"매크로 {reg.get('label') or '중립'}({_REGIME_EN.get(regime, '중립')}, 점수 {int(reg.get('score') or 0):+d})"]
    lead = macro_mod.leading_snapshot() or {}
    yc, hy, cg = lead.get("t10y2y"), lead.get("hy"), lead.get("copper_gold")
    if yc:
        parts.append(f"10Y-2Y {yc['badge']} {yc['value']:+.2f}%p")
    if hy:
        parts.append(f"하이일드 {hy['badge']}" + (f" {hy['value']:.2f}%" if hy.get("value") is not None else ""))
    if cg:
        parts.append(f"구리/금 {cg['badge']} {cg['change_20d']:+.1f}%")
    try:
        br = market_breadth.trend(market)
        if br.get("state") != "collecting":
            parts.append(f"시장 폭 {br['label']}")
    except Exception:
        db.session.rollback()
    if force_refresh:
        lr, mr = refresh.get("leading") or {}, refresh.get("macro") or {}
        def _p(name, r):
            if r.get("ok"):
                return f"{name} 최신 {_kst_hm(r.get('fetched_at'))}"
            return f"{name} 폴백(기존 캐시 {_kst_hm(r['fetched_at']) if r.get('fetched_at') else '없음'})"
        refresh["note"] = f"{_p('시황', mr)} · {_p('선행지표', lr)}"
    else:
        refresh["note"] = "캐시 사용"
    return {"regime": regime, "label": reg.get("label") or "중립", "score": reg.get("score"),
            "line": " · ".join(parts), "leading": reg.get("leading_indicators") or {}, "refresh": refresh}


_MACRO_FAIL = {"ts": 0.0}
_MACRO_MAX_AGE = 15 * 60          # 종목 분석은 15분 안의 홈 시황 캐시를 그대로 쓴다 (없으면 한 번 받아 채움)


def get_macro_snapshot(is_korean=False, force_refresh=False, status=None):
    """→ {tnx, gold, dxy, regime} (각 지표는 없으면 None). 실패해도 예외 없이 빈 국면(0점)을 돌려준다.
    force_refresh=True (AI 봇 배치): 15분 캐시를 무시하고 지금 새로 받는다. 받지 못하면 기존 캐시(나이 무관)로 폴백.
    status(dict) 를 넘기면 status["macro"] = {"ok", "fallback", "fetched_at", "error"} 를 채운다."""
    if force_refresh:
        c = _MARKET_OVERVIEW_CACHE
        prev = c.get("data")
        try:
            d, err = _market_overview_payload(force_refresh=True), None
        except Exception as e:
            d, err = None, f"{type(e).__name__}: {e}"[:200]
        ok = _overview_macro_ok(d)
        if not ok:
            app.logger.warning(f"[macro] 봇 배치 강제 갱신 실패 → 기존 캐시 사용 ({err or 'VIX·거시 지표 없음'})")
            d = prev if _overview_macro_ok(prev) else (prev or d)
        if status is not None:
            status["macro"] = {"ok": ok, "fallback": not ok, "fetched_at": (d or {}).get("fetched_at"),
                               "error": None if ok else (err or "VIX·거시 지표를 받지 못함")}
        m = (d or {}).get("macro") or {}
        reg = m.get("regime_kr" if is_korean else "regime") or macro_mod.macro_regime()
        return {"tnx": m.get("tnx"), "gold": m.get("gold"), "dxy": m.get("dxy"), "regime": reg}
    try:
        c = _MARKET_OVERVIEW_CACHE
        now = time.time()
        if c.get("data") and (now - c["ts"]) < _MACRO_MAX_AGE:
            d = c["data"]
        elif now - _MACRO_FAIL["ts"] < 60:          # 직전 1분 안에 실패했으면 다시 받지 않는다 (분석 지연 방지)
            d = None
        else:
            d = _market_overview_payload()
            if not (d or {}).get("indices"):
                _MACRO_FAIL["ts"] = now
        m = (d or {}).get("macro") or {}
    except Exception as e:
        app.logger.debug(f"[macro] {e}")
        m = {}
    reg = m.get("regime_kr" if is_korean else "regime") or macro_mod.macro_regime()
    return {"tnx": m.get("tnx"), "gold": m.get("gold"), "dxy": m.get("dxy"), "regime": reg}


# ── 섹터맵: 전체 유니버스 시총가중 + 상승/하락 분포 (sector_map.py 가 백그라운드로 스냅샷 갱신) ─────
def _stock_name(ticker, market):
    for s in STOCK_DB:
        if s.get("symbol") == ticker:
            return s.get("name") or ticker
    if market == "US":
        return _lookup_us_name(ticker) or ticker
    return ticker


@app.route("/api/market/sectormap")
def market_sectormap():
    """최신 섹터맵 스냅샷을 즉시 돌려준다 (요청 때 시세를 받지 않음).
    스냅샷이 아직 없으면 백그라운드로 한 번 만들기 시작하고 warming=true 를 돌려준다."""
    market = "KR" if (request.args.get("market") or "US").upper() == "KR" else "US"
    snap = sector_map.get(market)
    if not snap:
        sector_map.warmup_async((market,))
        return jsonify({"market": market, "warming": True, "groups": []})
    # 캐시 dict 는 그대로 두고 얕은 복사에만 붙인다 (market_regime 30분 캐시 · 스냅샷 DB, 외부 호출 0). 각각 실패하면 [] / {}
    out = dict(snap)
    out["leading_today"] = _sectormap_safe(lambda: _sectormap_today(market, snap), [], "오늘의 주도 섹터")
    out["leading_20d"] = _sectormap_safe(lambda: [
        {k: x.get(k) for k in ("rank", "sector", "name", "ret_pct", "basis", "adv_ratio")}
        for x in (market_regime.get_leading(market) or [])], [], "20일 주도 섹터")
    out["sector_ret20"] = _sectormap_safe(lambda: market_regime.get_sector_returns_20d(market) or {}, {}, "섹터 20일 수익률")
    out["leading_sectors"] = out["leading_20d"]          # 예전 화면(캐시된 main.js) 호환
    out["themes"] = _sectormap_safe(lambda: market_regime.get_theme_map(market) or [], [], "세부 테마")   # 홈 '테마' 버블맵
    out["theme_pool_count"] = len(market_regime.themes_for(market))      # 세부 테마 전체 수 (파일 1회 읽은 값)
    # 20일 주도 테마 Top 2 (종목 상세 '20일 주도' 배지와 같은 기준) — 위 themes 로 메모리 계산만, 추가 조회 0
    out["leading_themes"] = _sectormap_safe(lambda: [
        {"id": x["id"], "rank": x["rank"], "name": x["name"], "ret20": x["ret20"]}
        for x in market_regime.leading_themes(out["themes"])], [], "20일 주도 테마")
    return jsonify(out)


@app.route("/api/market/sectormap-live")
def market_sectormap_live():
    """sa-v275 홈 섹터맵 '오늘' 보기 1분 갱신. 스냅샷에 덧씌울 값만 준다 (외부 호출은 뒤에서 — 응답은 기다리지 않음).
    sa-v277: ?sector= 가 있으면 섹터 창 하나의 3초 시세."""
    market = "KR" if (request.args.get("market") or "US").upper() == "KR" else "US"
    sector = request.args.get("sector")
    try:
        out = sector_live.sector_payload(market, sector, request.args.get("at")) if sector else sector_live.payload(market)
    except Exception as e:
        app.logger.warning(f"[sectormap-live] {market} {e}")
        out = {"market": market, "live": None, "refreshing": False}
    resp = jsonify(out)
    resp.headers["Cache-Control"] = "no-store"
    return resp


def _sectormap_safe(fn, fallback, what):
    try:
        return fn()
    except Exception as e:
        try:
            db.session.rollback()
        except Exception:
            pass
        app.logger.info(f"[sectormap] {what} 계산 실패 → 강조 없이 응답: {e}")
        return fallback


def _sectormap_today(market, snap):
    """오늘의 주도 섹터 Top 2: 섹터맵 groups + 스크리너 스냅샷에 이미 저장된 거래량 배수(외부 호출 0)."""
    vols = dict(db.session.query(ScreenerSnapshot.ticker, ScreenerSnapshot.volume_ratio)
                .filter(ScreenerSnapshot.market == market, ScreenerSnapshot.volume_ratio.isnot(None)).all())
    return market_regime.today_leading_sectors(snap.get("groups") or [], vols)


# 급등/급락 관찰 유니버스 — 유동성 큰 대표주 (한국 25 + 미국 30)
_MOVERS_KR = [
    "005930.KS", "000660.KS", "373220.KS", "207940.KS", "005380.KS",
    "000270.KS", "068270.KS", "005490.KS", "035420.KS", "035720.KS",
    "051910.KS", "006400.KS", "012450.KS", "042700.KS", "011200.KS",
    "086520.KQ", "247540.KQ", "028300.KQ", "196170.KQ", "066970.KS",
    "105560.KS", "055550.KS", "329180.KS", "010130.KS", "009540.KS",
]
_MOVERS_US = [
    "AAPL", "MSFT", "NVDA", "GOOGL", "AMZN", "META", "TSLA", "AVGO",
    "AMD", "NFLX", "CRM", "ORCL", "ADBE", "INTC", "QCOM", "MU",
    "PLTR", "COIN", "UBER", "SMCI", "ARM", "MRVL", "TSM", "ASML",
    "JPM", "V", "LLY", "UNH", "XOM", "BA",
]
_MOVERS_CACHE = {"ts": 0.0, "data": None}
_MOVERS_TTL = 60 * 10              # 10분 캐시
_MOVERS_BASE = {}                  # market → {ticker: row(전일 종가 포함)}


@app.route("/api/market/movers")
def market_movers():
    """홈 '오늘의 시장 랭킹': 시장별 거래대금 Top 8(섹터맵 스냅샷) · 급등 · 급락(대표주 유니버스, 10분 캐시)."""
    now = time.time()
    c = _MOVERS_CACHE
    if c["data"] and (now - c["ts"]) < _MOVERS_TTL:
        return jsonify(_movers_live(c["data"]))

    def _calc(tickers, market):
        rows = []
        try:
            data = yf.download(
                " ".join(tickers), period="5d", interval="1d",
                group_by="ticker", progress=False, threads=True, auto_adjust=False,
            )
        except Exception as e:
            app.logger.warning(f"[movers {market}] download: {e}")
            return rows
        for t in tickers:
            try:
                df = data[t].dropna(subset=["Close"])
                if df is None or len(df) < 2:
                    continue
                cur = float(df["Close"].iloc[-1])
                prev = float(df["Close"].iloc[-2])
                if not prev:
                    continue
                vol = _last_volume(df)                       # 같은 다운로드의 Volume (추가 호출 0)
                last_ts = df.index[-1]                       # 마지막 봉 날짜 — 장중 오늘 봉이 아직 없으면 어제 (실시간 기준가 판단용)
                last_day = last_ts.date().isoformat() if hasattr(last_ts, "date") else str(last_ts)[:10]
                # 종목명: STOCK_DB 우선
                name = t
                for s in STOCK_DB:
                    if s.get("symbol") == t:
                        name = s.get("name") or t
                        break
                if name == t and market == "US":
                    name = _lookup_us_name(t) or t
                if market == "US":
                    name = us_names.format_display_name(t, name)
                rows.append({
                    "ticker": t, "name": name, "market": market,
                    "price": round(cur, 2),
                    "change_pct": round((cur / prev - 1) * 100, 2),
                    "prev_close": prev,
                    "last_bar_date": last_day,
                    "last_close": cur,
                    "volume": vol,
                    "turnover": round(cur * vol, 2) if vol else None,   # 거래대금: KR 원 · US 달러
                })
            except Exception:
                continue
        return rows

    kr = _calc(_MOVERS_KR, "KR")
    us = _calc(_MOVERS_US, "US")
    for m, rows in (("KR", kr), ("US", us)):
        if rows:
            _MOVERS_BASE[m] = {r["ticker"]: r for r in rows}      # 전체 30종목 (실시간 순위 재계산용)

    def _split(rows):
        s = sorted(rows, key=lambda r: r["change_pct"], reverse=True)
        n = min(8, len(s) // 2)                      # 급등·급락 각 8개 (유니버스 30종목이라 겹치지 않음)
        return {"gainers": s[:n], "losers": s[-n:][::-1] if n else []}

    payload = {
        "KR": _split(kr),
        "US": _split(us),
        "fetched_at": datetime.utcnow().isoformat() + "Z",
    }
    if kr or us:
        _MOVERS_CACHE.update(ts=now, data=payload)
    return jsonify(_movers_live(payload))


def _last_volume(df):
    """마지막 봉 Volume, NaN · 0 이면 직전 유효 봉 (미국 최신 봉은 Volume 이 비는 경우가 있음). 없으면 None."""
    try:
        vs = df["Volume"]
    except Exception:
        return None
    for v in reversed(list(vs)):
        try:
            f = float(v)
        except (TypeError, ValueError):
            continue
        if f == f and f > 0:
            return f
    return None


def _turnover_top(market, n=8):
    """거래대금(가격 × 거래량) 상위 n — 섹터맵 스냅샷(메모리 → DB, 한국 350 · 미국 569종목)에서 계산, 외부 호출 0.
    스냅샷이 없으면 급등락 대표주(_MOVERS_BASE) 중 상위로 폴백."""
    rows = []
    try:
        snap = sector_map.get(market)
    except Exception:
        snap = None
    seen = set()
    for g in (snap or {}).get("groups") or []:
        for r in g.get("members") or []:
            t, p, v = r.get("ticker"), r.get("price"), r.get("volume")
            if not t or t in seen or not p or not v or p <= 0 or v <= 0:
                continue
            seen.add(t)
            rows.append({"ticker": t, "name": us_names.format_display_name(t, r.get("name") or t), "market": market,
                         "price": p, "change_pct": r.get("change_pct"), "volume": v, "turnover": round(p * v, 2),
                         "prev_close": r.get("prev_close"), "source": "sectormap"})
    if not rows:
        rows = [dict(r, source="movers") for r in (_MOVERS_BASE.get(market) or {}).values() if r.get("turnover")]
    rows.sort(key=lambda r: -(r.get("turnover") or 0))
    return rows[:n]


def _live_row(r, info, prev):
    """실시간가로 현재가 · 등락률 · 거래대금(가격 × 기존 거래량) 갱신 — volume · turnover 필드는 유지."""
    px = round(float(info["price"]), 2)
    out = {**r, "price": px, "change_pct": toss_api.change_pct(info["price"], prev), "live": True,
           "prev_close": round(float(prev), 4)}                 # 계산에 실제로 쓴 기준가 (디버깅 · 일관성)
    if r.get("volume"):
        out["turnover"] = round(px * r["volume"], 2)
    return out


def _movers_today(market):
    """그 시장 현지 오늘 날짜(ISO). 실패하면 KST(한국) · 미국 동부(미국) 기준으로 폴백."""
    try:
        import bots.intraday_bars as intraday_bars
        return intraday_bars.local(market).date().isoformat()
    except Exception:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("Asia/Seoul" if market == "KR" else "America/New_York")).date().isoformat()


def _toss_prev(info):
    """토스 시세 응답의 유효한 전일 종가 (없거나 0 이하면 None)."""
    try:
        v = info.get("prev_close") if info else None
        return float(v) if v and float(v) > 0 else None
    except (TypeError, ValueError):
        return None


def _movers_prev(r, info, kprev, market, today_iso):
    """급등락 실시간 등락률의 전일 종가: 한국 KRX 공식 전일 종가 → 토스 전일 종가 → yfinance 일봉
    (마지막 봉이 오늘보다 과거 = 오늘 봉 미포함이면 그 봉 종가가 곧 전일 종가, 오늘 봉이 있으면 iloc[-2])."""
    if market == "KR" and kprev.get(r["ticker"]):
        return kprev[r["ticker"]]
    tp = _toss_prev(info)
    if tp:
        return tp
    lb = r.get("last_bar_date")
    if lb and today_iso and lb < today_iso:
        return r.get("last_close") or r.get("price")
    return r.get("prev_close")


def _movers_live(payload):
    """급등락: 10분 캐시의 종목·전일 종가는 그대로 두고, 장이 열린 시장은 현재가·등락률을 토스 실시간(20초 공용 캐시)으로
    다시 계산해 순위를 매긴다. 토스 미설정·실패면 캐시 그대로. 거래대금 Top 8(`turnover`)은 매번 섹터맵 스냅샷에서."""
    import copy
    out = copy.deepcopy(payload)
    for m in ("KR", "US"):
        blk = out.get(m) or {}
        try:
            tv = _turnover_top(m)
        except Exception as e:
            app.logger.debug(f"[movers {m}] turnover: {e}")
            tv = []
        if tv and _session_open(m):
            try:
                got = toss_api.get_prices_cached([r["ticker"] for r in tv]) or {}
            except Exception:
                got = {}
            if got:
                kp = prev_closes_today([r["ticker"] for r in tv]) if m == "KR" else {}
                new = []
                for r in tv:
                    info = got.get(r["ticker"])
                    prev = kp.get(r["ticker"]) or _toss_prev(info) or r.get("prev_close")
                    if not prev and r.get("change_pct") is not None and r.get("price"):
                        prev = r["price"] / (1 + r["change_pct"] / 100)     # 미국 스냅샷: 전일 종가 역산
                    new.append(_live_row(r, info, prev) if info and info.get("price") and prev else r)
                tv = sorted(new, key=lambda r: -(r.get("turnover") or 0))
        blk["turnover"] = tv
        out[m] = blk
        rows = (blk.get("gainers") or []) + (blk.get("losers") or [])
        if not rows or not _session_open(m):
            continue
        base = _MOVERS_BASE.get(m) or {}
        try:
            got = toss_api.get_prices_cached([r["ticker"] for r in base.values()] or [r["ticker"] for r in rows])
        except Exception:
            got = {}
        if not got:
            continue
        pool = list(base.values()) or rows
        kprev = prev_closes_today([r["ticker"] for r in pool]) if m == "KR" else {}
        today_iso = _movers_today(m)
        live = []
        for r in pool:
            info = got.get(r["ticker"])
            prev = _movers_prev(r, info, kprev, m, today_iso)
            if info and info.get("price") and prev:
                live.append(_live_row(r, info, prev))
            else:
                live.append(r)
        srt = sorted([r for r in live if r.get("change_pct") is not None], key=lambda r: r["change_pct"], reverse=True)
        n = min(8, len(srt) // 2)
        out[m] = {"turnover": tv, "gainers": srt[:n], "losers": srt[-n:][::-1] if n else []}
        out["live"] = True
    return out


@app.route("/api/sectors/strength", methods=["GET"])
def sectors_strength():
    """섹터(미국 ETF) / 테마(한국 네이버) 강도 점수 랭킹."""
    market = (request.args.get("market") or "US").upper()
    force  = request.args.get("force") == "1"
    if force:
        _SECTOR_CACHE.pop(market, None)
    if market == "KR":
        data = _fetch_kr_theme_strength()
    else:
        data = _fetch_us_sector_strength()
        market = "US"
    return jsonify({
        "market": market,
        "sectors": data,
        "count": len(data),
        "fetched_at": datetime.utcnow().isoformat() + "Z",
    })


# ── 섹터 구성종목 (대표 종목 상승률 순) ───────────────────────
# SPDR 11개 섹터 ETF의 대표 종목 ~15개 (구성 비중 상위, 2025 기준)
US_SECTOR_HOLDINGS = {
    "XLK":  ["NVDA","MSFT","AAPL","AVGO","ORCL","CRM","CSCO","AMD","ACN","ADBE","IBM","TXN","NOW","INTU","QCOM","PLTR","ADI","AMAT","MU","LRCX"],
    "XLC":  ["META","GOOGL","GOOG","NFLX","TMUS","DIS","CMCSA","VZ","T","CHTR","WBD","EA","TTWO","FOX","FOXA","OMC","IPG"],
    "XLY":  ["AMZN","TSLA","HD","MCD","BKNG","LOW","TJX","NKE","SBUX","CMG","ABNB","ORLY","AZO","MAR","GM","F","DRI","HLT","ROST","LULU"],
    "XLP":  ["COST","WMT","PG","KO","PEP","PM","MO","MDLZ","CL","TGT","KMB","GIS","KHC","SYY","STZ","HSY","KR","ADM","DG","EL"],
    "XLF":  ["BRK-B","JPM","V","MA","BAC","WFC","GS","MS","AXP","BLK","C","SPGI","PGR","CB","MMC","SCHW","BX","FI","CME","ICE"],
    "XLV":  ["LLY","UNH","JNJ","ABBV","MRK","TMO","ABT","PFE","DHR","ISRG","AMGN","BMY","SYK","GILD","MDT","CI","BSX","ELV","VRTX","REGN"],
    "XLI":  ["GE","RTX","CAT","UBER","HON","UNP","BA","ETN","LMT","DE","ADP","UPS","NOC","WM","GD","ITW","CSX","EMR","MMM","FDX"],
    "XLE":  ["XOM","CVX","COP","WMB","EOG","SLB","KMI","PSX","MPC","OXY","VLO","HES","FANG","OKE","BKR","TRGP","HAL","DVN","EQT","APA"],
    "XLB":  ["LIN","SHW","FCX","ECL","APD","DD","NUE","NEM","CTVA","DOW","PPG","VMC","MLM","IFF","STLD","CF","ALB","LYB","PKG","IP"],
    "XLU":  ["NEE","SO","DUK","CEG","SRE","AEP","D","PCG","XEL","EXC","ED","WEC","ETR","ES","DTE","PEG","EIX","AWK","FE","AEE"],
    "XLRE": ["PLD","AMT","EQIX","WELL","SPG","CCI","DLR","O","PSA","CBRE","EXR","VICI","AVB","SBAC","CSGP","WY","ARE","EQR","IRM","INVH"],
}

_CONSTITUENTS_CACHE = {}
_CONSTITUENTS_TTL = 300  # 5분

# 미국 주요 ETF/대형주 영문명 매핑 (STOCK_DB에 없는 것 보강)
_US_NAME_FALLBACK = {
    "BRK-B": "Berkshire Hathaway", "GOOGL": "Alphabet Class A", "GOOG": "Alphabet Class C",
    "META": "Meta Platforms", "BKNG": "Booking Holdings", "TMUS": "T-Mobile US",
    "CMCSA": "Comcast", "WBD": "Warner Bros. Discovery", "EA": "Electronic Arts",
    "TTWO": "Take-Two Interactive", "OMC": "Omnicom Group", "IPG": "Interpublic Group",
    "ORLY": "O'Reilly Automotive", "AZO": "AutoZone", "MAR": "Marriott International",
    "HLT": "Hilton Worldwide", "DRI": "Darden Restaurants", "TJX": "TJX Companies",
    "ROST": "Ross Stores", "LULU": "Lululemon", "STZ": "Constellation Brands",
    "MDLZ": "Mondelez", "KMB": "Kimberly-Clark", "GIS": "General Mills",
    "KHC": "Kraft Heinz", "SYY": "Sysco", "EL": "Estee Lauder", "DG": "Dollar General",
    "SPGI": "S&P Global", "PGR": "Progressive", "BLK": "BlackRock", "BX": "Blackstone",
    "FI": "Fiserv", "CME": "CME Group", "ICE": "Intercontinental Exchange",
    "MS": "Morgan Stanley", "GS": "Goldman Sachs", "AXP": "American Express",
    "LLY": "Eli Lilly", "UNH": "UnitedHealth Group", "JNJ": "Johnson & Johnson",
    "ABBV": "AbbVie", "TMO": "Thermo Fisher", "ABT": "Abbott Labs", "DHR": "Danaher",
    "ISRG": "Intuitive Surgical", "AMGN": "Amgen", "BMY": "Bristol-Myers Squibb",
    "SYK": "Stryker", "GILD": "Gilead Sciences", "MDT": "Medtronic", "CI": "Cigna",
    "BSX": "Boston Scientific", "ELV": "Elevance Health", "VRTX": "Vertex Pharma",
    "REGN": "Regeneron", "MRK": "Merck", "PFE": "Pfizer",
    "RTX": "RTX Corp", "HON": "Honeywell", "UNP": "Union Pacific", "ETN": "Eaton",
    "LMT": "Lockheed Martin", "ADP": "Automatic Data Processing", "UPS": "UPS",
    "NOC": "Northrop Grumman", "WM": "Waste Management", "GD": "General Dynamics",
    "ITW": "Illinois Tool Works", "CSX": "CSX Corp", "EMR": "Emerson Electric",
    "FDX": "FedEx",
    "WMB": "Williams Companies", "EOG": "EOG Resources", "SLB": "Schlumberger",
    "KMI": "Kinder Morgan", "PSX": "Phillips 66", "MPC": "Marathon Petroleum",
    "OXY": "Occidental Petroleum", "VLO": "Valero Energy", "FANG": "Diamondback Energy",
    "OKE": "Oneok", "BKR": "Baker Hughes", "TRGP": "Targa Resources",
    "HAL": "Halliburton", "DVN": "Devon Energy", "EQT": "EQT Corp", "APA": "APA Corp",
    "LIN": "Linde", "SHW": "Sherwin-Williams", "FCX": "Freeport-McMoRan", "ECL": "Ecolab",
    "APD": "Air Products", "DD": "DuPont", "NUE": "Nucor", "NEM": "Newmont",
    "CTVA": "Corteva", "DOW": "Dow Inc", "PPG": "PPG Industries", "VMC": "Vulcan Materials",
    "MLM": "Martin Marietta", "IFF": "Intl Flavors & Fragrances", "STLD": "Steel Dynamics",
    "CF": "CF Industries", "ALB": "Albemarle", "LYB": "LyondellBasell",
    "PKG": "Packaging Corp", "IP": "International Paper",
    "NEE": "NextEra Energy", "SO": "Southern Company", "DUK": "Duke Energy",
    "CEG": "Constellation Energy", "SRE": "Sempra", "AEP": "American Electric Power",
    "D": "Dominion Energy", "PCG": "PG&E", "XEL": "Xcel Energy", "EXC": "Exelon",
    "ED": "Consolidated Edison", "WEC": "WEC Energy", "ETR": "Entergy", "ES": "Eversource",
    "DTE": "DTE Energy", "PEG": "Public Service Enterprise", "EIX": "Edison Intl",
    "AWK": "American Water Works", "FE": "FirstEnergy", "AEE": "Ameren",
    "PLD": "Prologis", "AMT": "American Tower", "EQIX": "Equinix", "WELL": "Welltower",
    "SPG": "Simon Property Group", "CCI": "Crown Castle", "DLR": "Digital Realty",
    "O": "Realty Income", "PSA": "Public Storage", "CBRE": "CBRE Group",
    "EXR": "Extra Space Storage", "VICI": "VICI Properties", "AVB": "AvalonBay",
    "SBAC": "SBA Communications", "CSGP": "CoStar Group", "WY": "Weyerhaeuser",
    "ARE": "Alexandria Real Estate", "EQR": "Equity Residential", "IRM": "Iron Mountain",
    "INVH": "Invitation Homes",
    "NVDA": "NVIDIA", "MSFT": "Microsoft", "AAPL": "Apple", "AVGO": "Broadcom",
    "ORCL": "Oracle", "CRM": "Salesforce", "CSCO": "Cisco", "AMD": "AMD",
    "ACN": "Accenture", "ADBE": "Adobe", "IBM": "IBM", "TXN": "Texas Instruments",
    "NOW": "ServiceNow", "INTU": "Intuit", "QCOM": "Qualcomm", "PLTR": "Palantir",
    "ADI": "Analog Devices", "AMAT": "Applied Materials", "MU": "Micron", "LRCX": "Lam Research",
    "NFLX": "Netflix", "DIS": "Disney", "VZ": "Verizon", "T": "AT&T", "CHTR": "Charter Comm.",
    "FOX": "Fox Corp", "FOXA": "Fox Corp A",
    "AMZN": "Amazon", "TSLA": "Tesla", "HD": "Home Depot", "MCD": "McDonald's",
    "LOW": "Lowe's", "NKE": "Nike", "SBUX": "Starbucks", "CMG": "Chipotle",
    "ABNB": "Airbnb", "GM": "General Motors", "F": "Ford",
    "COST": "Costco", "WMT": "Walmart", "PG": "Procter & Gamble", "KO": "Coca-Cola",
    "PEP": "PepsiCo", "PM": "Philip Morris", "MO": "Altria", "CL": "Colgate-Palmolive",
    "TGT": "Target", "HSY": "Hershey", "KR": "Kroger", "ADM": "Archer-Daniels-Midland",
    "JPM": "JPMorgan Chase", "V": "Visa", "MA": "Mastercard", "BAC": "Bank of America",
    "WFC": "Wells Fargo", "C": "Citigroup", "CB": "Chubb", "MMC": "Marsh McLennan",
    "SCHW": "Charles Schwab",
    "GE": "General Electric", "CAT": "Caterpillar", "UBER": "Uber", "BA": "Boeing",
    "DE": "Deere", "MMM": "3M",
    "XOM": "ExxonMobil", "CVX": "Chevron", "COP": "ConocoPhillips", "HES": "Hess Corp",
}


def _display_name(ticker: str, info: dict) -> str:
    """분석 화면용 종목명. 한국 종목(.KS/.KQ)은 STOCK_DB의 한글명을 우선 쓰고,
    그 외는 yfinance 영문명(longName → shortName) → 티커 순."""
    if ticker and ticker.upper().endswith((".KS", ".KQ")):
        kr = _lookup_us_name(ticker)
        if kr and kr.upper() != ticker.upper():
            return kr
    return (info or {}).get("longName") or (info or {}).get("shortName") or ticker


def _lookup_us_name(ticker: str) -> str:
    """STOCK_DB → 폴백 매핑 → 티커 자체 순으로 종목명 반환."""
    if not ticker:
        return ""
    # 1) STOCK_DB
    try:
        for s in STOCK_DB:
            if s.get("symbol", "").upper() == ticker.upper():
                return s.get("name") or ticker
    except Exception:
        pass
    # 2) 폴백 매핑
    return _US_NAME_FALLBACK.get(ticker.upper(), ticker)


def _fetch_us_sector_constituents(etf_ticker: str, limit: int = 15):
    """미국 섹터 ETF의 대표 종목들 + 당일 변화율 (상승률 순)."""
    holdings = US_SECTOR_HOLDINGS.get(etf_ticker.upper())
    if not holdings:
        return []

    cache_key = f"US:{etf_ticker.upper()}"
    now_ts = time.time()
    cached = _CONSTITUENTS_CACHE.get(cache_key)
    if cached and (now_ts - cached[0]) < _CONSTITUENTS_TTL:
        return cached[1]

    results = []
    try:
        data = yf.download(
            " ".join(holdings), period="5d", interval="1d",
            group_by="ticker", progress=False, threads=True, auto_adjust=False,
        )
    except Exception as e:
        app.logger.warning(f"[constituents US] download failed: {e}")
        return []

    for tk in holdings:
        try:
            try:
                df = data[tk]
            except (KeyError, TypeError):
                continue
            df = df.dropna(subset=["Close"])
            if df.empty or len(df) < 2:
                continue
            cur  = float(df["Close"].iloc[-1])
            prev = float(df["Close"].iloc[-2])
            chg  = (cur / prev - 1) * 100 if prev else 0.0
            results.append({
                "ticker":    tk,
                "name":      _lookup_us_name(tk),
                "price":     round(cur, 2),
                "change_1d": round(chg, 2),
                "currency":  "USD",
            })
        except Exception:
            continue

    results.sort(key=lambda x: x["change_1d"], reverse=True)
    results = results[:limit]
    _CONSTITUENTS_CACHE[cache_key] = (now_ts, results)
    return results


def _fetch_kr_theme_constituents(theme_no: str, limit: int = 20):
    """네이버 테마 상세 페이지 → 구성 종목 + 당일 등락률 (상승률 순)."""
    if not theme_no:
        return []
    cache_key = f"KR:{theme_no}"
    now_ts = time.time()
    cached = _CONSTITUENTS_CACHE.get(cache_key)
    if cached and (now_ts - cached[0]) < _CONSTITUENTS_TTL:
        return cached[1]

    from bs4 import BeautifulSoup
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Safari/537.36"
        ),
        "Referer": "https://finance.naver.com/sise/theme.naver",
    }
    url = f"https://finance.naver.com/sise/sise_group_detail.naver?type=theme&no={theme_no}"

    def _parse_num(text):
        if not text: return None
        t = text.strip().replace(",", "").replace("+", "").replace("%", "")
        if not t or t in ("-", ""): return None
        try: return float(t)
        except ValueError: return None

    try:
        r = requests.get(url, headers=headers, timeout=8)
        if r.status_code != 200:
            app.logger.warning(f"[constituents KR] {theme_no}: HTTP {r.status_code}")
            return []
        # 인코딩: 자동 감지 → euc-kr 폴백
        html = None
        for enc in ("euc-kr", "cp949", "utf-8"):
            try:
                html = r.content.decode(enc, errors="strict")
                break
            except UnicodeDecodeError:
                continue
        if html is None:
            html = r.content.decode("euc-kr", errors="replace")

        soup = BeautifulSoup(html, "html.parser")

        # 종목 행을 가진 모든 테이블 후보 수집 (code= 링크가 3개 이상 있는 테이블)
        candidate_table = None
        max_rows = 0
        for tbl in soup.find_all("table"):
            stock_links = tbl.find_all("a", href=lambda h: h and "code=" in h)
            if len(stock_links) > max_rows:
                candidate_table = tbl
                max_rows = len(stock_links)
        if not candidate_table or max_rows < 1:
            app.logger.warning(f"[constituents KR] {theme_no}: no stock table found")
            return []

        results = []
        seen_codes = set()

        for tr in candidate_table.find_all("tr"):
            tds = tr.find_all("td")
            if len(tds) < 4:
                continue
            name_a = tds[0].find("a", href=lambda h: h and "code=" in h)
            if not name_a:
                continue
            name = name_a.get_text(strip=True)
            if not name:
                continue
            href = name_a.get("href", "")
            m = re.search(r"code=(\d+)", href)
            if not m:
                continue
            code = m.group(1)
            if code in seen_codes:
                continue
            seen_codes.add(code)

            # 컬럼 위치 — 네이버 테마 상세는 보통:
            # [0]종목명 [1]현재가 [2]전일비(이미지) [3]등락률 [4]매수호가 [5]매도호가 [6]거래량 [7]전일거래량
            price   = _parse_num(tds[1].get_text(strip=True)) if len(tds) > 1 else None
            chg_pct = _parse_num(tds[3].get_text(strip=True)) if len(tds) > 3 else None
            if chg_pct is None:
                # 폴백: 마지막 % 숫자 셀 찾기
                for td in tds[1:6]:
                    txt = td.get_text(strip=True)
                    if "%" in txt:
                        chg_pct = _parse_num(txt)
                        if chg_pct is not None:
                            break
            if chg_pct is None:
                continue

            # 부호 보정: 네이버 등락률은 절대값으로 표기 → 색상/이미지로 음수 판별
            is_down = False
            for cell in tds[:5]:
                # 이미지 alt/src
                for im in cell.find_all("img"):
                    src = ((im.get("src") or "") + " " + (im.get("alt") or "")).lower()
                    if "down" in src or "ico_d" in src or "low" in src or "하락" in src:
                        is_down = True
                # 색상 클래스
                cls_str = " ".join(cell.get("class", []))
                if "nv01" in cls_str or "down" in cls_str:
                    is_down = True
                # 텍스트에 '-' 직접 (드물지만)
                txt = cell.get_text(strip=True)
                if txt.startswith("-") and "%" in txt:
                    is_down = True

            if is_down and chg_pct > 0:
                chg_pct = -chg_pct

            results.append({
                "ticker":    f"{code}.KS",
                "code":      code,
                "name":      name,
                "price":     price,
                "change_1d": round(chg_pct, 2),
                "currency":  "KRW",
            })

        if not results:
            app.logger.warning(f"[constituents KR] {theme_no}: parsed 0 rows from {max_rows} links")

        # 상승률 순 정렬
        results.sort(key=lambda x: x["change_1d"] if x["change_1d"] is not None else -999, reverse=True)
        results = results[:limit]
        _CONSTITUENTS_CACHE[cache_key] = (now_ts, results)
        return results
    except Exception as e:
        app.logger.warning(f"[constituents KR] {theme_no}: {e}")
        return []


@app.route("/api/sectors/constituents", methods=["GET"])
def sector_constituents():
    """섹터/테마 구성 종목을 등락률 순으로 반환.

    Query:
        market: US | KR
        ticker (US): SPDR ETF 티커 (XLK 등)
        theme_no (KR): 네이버 테마 번호
    """
    market = (request.args.get("market") or "US").upper()
    if market == "KR":
        theme_no = (request.args.get("theme_no") or "").strip()
        stocks = _fetch_kr_theme_constituents(theme_no)
    else:
        ticker = (request.args.get("ticker") or "").strip().upper()
        stocks = _fetch_us_sector_constituents(ticker)
    return jsonify({
        "market": market,
        "stocks": stocks,
        "count": len(stocks),
    })


_KR_INTEG_CACHE = {}


def fetch_naver_integration(krx_code):
    """네이버 종목 요약(integration) 한 번으로 최근 4분기(TTM) EPS·추정 EPS·BPS·주당배당금·목표가·52주 고저.
    종목 상세·스크리너·비교가 같은 값을 쓰도록 한국 PER 의 기준으로 삼는다. 10분 캐시 (빈 결과 2분)."""
    def _fetch():
        try:
            j = requests.get(f"https://m.stock.naver.com/api/stock/{krx_code}/integration",
                             headers={"User-Agent": "Mozilla/5.0"}, timeout=8).json()
        except Exception:
            return {}
        def n(v):
            return safe_float(str(v).replace(",", "").replace("원", "").replace("배", "").replace("%", "").strip()) if v not in (None, "", "-", "N/A") else None
        tot = {x.get("code"): x.get("value") for x in (j.get("totalInfos") or [])}
        out = {"eps": n(tot.get("eps")), "cns_eps": n(tot.get("cnsEps")), "bps": n(tot.get("bps")),
               "dps": n(tot.get("dividend")), "high52": n(tot.get("highPriceOf52Weeks")),
               "low52": n(tot.get("lowPriceOf52Weeks")),
               "target": n((j.get("consensusInfo") or {}).get("priceTargetMean"))}
        return {k: v for k, v in out.items() if v is not None}
    return _ttl_cached(_KR_INTEG_CACHE, krx_code, 600, 120, is_empty=lambda d: not d, fetch=_fetch, max_entries=200)


def kr_per_basis(krx_code):
    """한국 종목 PER 기준 EPS: 최근 4분기(TTM) 우선, TTM 값 자체가 없을 때만 직전 확정 연간 EPS.
    → (eps, 'TTM'|'연간') | (None, 'TTM')=적자 | (None, None)=자료 없음"""
    integ = fetch_naver_integration(krx_code) or {}
    if integ.get("eps") is not None:
        # TTM 이 적자(0 이하)면 PER 은 의미가 없어 표시하지 않는다 (흑자였던 연간 값으로 바꾸지 않음)
        return (integ["eps"], "TTM") if integ["eps"] > 0 else (None, "TTM")
    annual = fetch_naver_fundamentals(krx_code) or {}
    if annual.get("eps") and annual["eps"] > 0:
        return annual["eps"], "연간"
    return None, None


def fetch_naver_fundamentals(krx_code):
    """_fetch_naver_fundamentals_uncached 의 캐시 래퍼 (10분, 빈 결과 2분 — fetch_naver_integration 과 같음)."""
    return _ttl_cached(_KR_ANNUAL_CACHE, krx_code, 600, 120, is_empty=lambda d: not d,
                       fetch=lambda: _fetch_naver_fundamentals_uncached(krx_code), max_entries=200)


def _fetch_naver_fundamentals_uncached(krx_code):
    """
    네이버 금융 API로 한국 주식 EPS/BPS를 가져옵니다.
    가장 최근 확정(non-consensus) 연간 실적 기준.
    PER/PBR은 호출 측에서 현재가 기준으로 직접 계산합니다.
    """
    try:
        url = f"https://m.stock.naver.com/api/stock/{krx_code}/finance/annual"
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/120.0.0.0 Safari/537.36"
            )
        }
        resp = requests.get(url, headers=headers, timeout=8)
        if resp.status_code != 200:
            return {}

        data = resp.json()
        fi = data.get("financeInfo", {})
        title_list = fi.get("trTitleList", [])
        row_list   = fi.get("rowList", [])

        # 가장 최근 확정(non-consensus) 컬럼 키 찾기
        confirmed = [t for t in title_list if t.get("isConsensus") == "N"]
        if not confirmed:
            return {}
        latest_key = sorted([t["key"] for t in confirmed], reverse=True)[0]
        # 확정 다음 해 컨센서스(추정) 컬럼 → 선행 EPS (기준 연도가 분명해 Yahoo forwardPE 대신 쓴다)
        cns = sorted([t["key"] for t in title_list if t.get("isConsensus") == "Y" and t["key"] > latest_key])

        result = {}
        for row in row_list:
            title  = row.get("title", "")
            cols   = row.get("columns", {})
            if title == "EPS" and cns:
                ce = _clean_num((cols.get(cns[0]) or {}).get("value"))
                if ce and ce > 0:
                    result["cns_eps"], result["cns_year"] = ce, cns[0][:4]
            latest = cols.get(latest_key, {})
            val    = _clean_num(latest.get("value"))
            if val is None or val == 0:
                continue
            if title == "EPS":
                result["eps"] = val
            elif title == "BPS":
                result["bps"] = val
            elif "배당금" in title or title == "DPS":   # 주당배당금
                result["dps"] = val

        return result
    except Exception:
        return {}


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/stock/<path:ticker>")
def stock_page(ticker):
    """종목 분석 전용 페이지. 같은 템플릿을 쓰고 JS가 URL 경로를 보고
    홈(시황 대시보드) / 분석 모드를 전환한다.
    /stock/삼성전자 처럼 종목명으로 들어오면 STOCK_DB 에서 티커를 찾아 넘겨준다."""
    if not ticker.isascii():
        q = ticker.replace(" ", "")
        names = [(s.get("name", "").replace(" ", ""), s.get("symbol")) for s in STOCK_DB if s.get("symbol")]
        sym = next((sy for nm, sy in names if nm == q), None) \
           or next((sy for nm, sy in names if nm.startswith(q)), None)
        if sym:
            from urllib.parse import quote
            return redirect("/stock/" + quote(sym), code=302)
    return render_template("index.html")


# ── PWA: Service Worker (루트 스코프로 서빙) ─────────────
@app.route("/service-worker.js")
def service_worker():
    """SW를 루트(/)에서 서빙해야 전체 사이트 스코프를 가질 수 있음."""
    from flask import send_from_directory, make_response
    resp = make_response(send_from_directory("static", "service-worker.js"))
    resp.headers["Content-Type"] = "application/javascript"
    resp.headers["Service-Worker-Allowed"] = "/"
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.route("/manifest.json")
def manifest():
    """편의를 위해 루트에서도 manifest 접근 가능."""
    from flask import send_from_directory
    return send_from_directory("static", "manifest.json")


# ── 추세 셋업 (장 마감 확정 + 장중 경량 갱신, trend_setups.py) ──────────────────
import screening.trend_setups as trend_setups


# 회사 로고: 키 없는 공개 로고 경로 ({symbol} 자리에 티커). 환경변수로 바꿀 수 있고 빈 값이면 이니셜 배지만.
LOGO_URL_TEMPLATE = os.environ.get("LOGO_URL_TEMPLATE", "https://financialmodelingprep.com/image-stock/{symbol}.png")
# 한국 종목(.KS · .KQ) 로고 (선택): {symbol} = 005930.KS · {code} = 005930. 둘 다 비우면 이니셜 배지만.
#   토큰은 화면 HTML 에 그대로 나가므로 Logo.dev 의 공개용 키(pk_)만 쓴다 — 비밀 키(sk_)를 잘못 넣으면 무시한다.
LOGO_DEV_TOKEN = os.environ.get("LOGO_DEV_TOKEN", "").strip()
LOGO_KR_URL_TEMPLATE = os.environ.get("LOGO_KR_URL_TEMPLATE", "").strip()
if not LOGO_KR_URL_TEMPLATE and LOGO_DEV_TOKEN and not LOGO_DEV_TOKEN.startswith("sk_"):
    LOGO_KR_URL_TEMPLATE = f"https://img.logo.dev/ticker/{{symbol}}?token={LOGO_DEV_TOKEN}&size=64&format=png&fallback=404"


@app.context_processor
def _inject_logo_tpl():
    return {"logo_url_template": LOGO_URL_TEMPLATE, "logo_kr_url_template": LOGO_KR_URL_TEMPLATE}
import market.krx_ref as krx_ref
import bots.bot_risk as bot_risk
import bots.bot_regime_ls as bot_regime_ls


def _no_store(resp):
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0, private"
    resp.headers["Pragma"] = "no-cache"
    return resp


def _trends_market():
    m = (request.args.get("market") or "ALL").upper()
    return m if m in ("ALL", "KR", "US") else "ALL"


def _trends_args():
    return {"state": (request.args.get("state") or "all").lower(), "sort": (request.args.get("sort") or "score").lower(),
            "pick": (request.args.get("pick") or "all").lower()}


@app.route("/api/trends/setups")
@app.route("/api/screener/trend-setups")
def api_trends_setups():
    """장 마감 확정 셋업 + 추세 3상태(상승 임박 · 상승 지속 · 하락 임박) + 장중 돌파 덮어쓰기. DB 조회만 (즉시 응답).
    state=all|turning_up|uptrend|turning_down · sort=score|early|return|rs → state_counts · summary 포함.
    pick=all(기본) | strong — strong 은 가산 전 점수 60↑ · 흑자만 (표시 개수로 자르기 전에 거름)."""
    return _no_store(jsonify(trend_setups.payload(_trends_market(), **_trends_args())))


@app.route("/api/screener/trend-signal-logs")
def api_trend_signal_logs():
    """추세 셋업 신호 전진 검증 기록 (최근 목록 + 요약). DB 조회만.
    market=ALL|KR|US · status=all|pending|open|closed · limit (기본 50, 최대 200)."""
    try:
        limit = int(request.args.get("limit") or 50)
    except ValueError:
        limit = 50
    return _no_store(jsonify(trend_setups.signal_logs(_trends_market(), (request.args.get("status") or "all").lower(), limit)))


@app.route("/api/trends/refresh", methods=["POST"])
def api_trends_refresh():
    """'현시점 갱신': 장이 열린 시장의 돌파 후보 + 화면 상위 셋업(200종목 이하) 현재가를 토스 실시간으로 다시 받아
    돌파 여부 갱신 (토스 실패분은 네이버/Yahoo, 시장별 15초 쿨다운)."""
    market = _trends_market()
    res = trend_setups.refresh_live(market)
    out = trend_setups.payload(market, **_trends_args())
    out["refresh"] = res
    return _no_store(jsonify(out))


@app.route("/api/trends/scan", methods=["POST"])
def api_trends_scan():
    """소유자 진단: 유니버스 전체 재스캔(백그라운드, 40종목씩). 일반 사용자는 장 마감 확정본만 본다."""
    if not _is_toss_owner():
        return jsonify({"error": "소유자만 전체 재스캔을 실행할 수 있습니다. 셋업은 장 마감 배치로 자동 갱신됩니다."}), 403
    return jsonify(trend_setups.start_rebuild(_trends_market()))


@app.route("/api/trends/status")
def api_trends_status():
    """전체 재스캔 진행률 (분모 = 실제 유니버스 종목 수)."""
    return _no_store(jsonify(trend_setups.build_status(_trends_market())))


@app.route("/api/trends")
def api_trends():
    """(호환) 예전 경로 → 셋업 목록."""
    return _no_store(jsonify(trend_setups.payload(_trends_market())))


# ── 종목 DB 로드 (앱 시작 시 1회) ─────────────────────
import os

STOCK_DB = []

def load_stock_db():
    global STOCK_DB
    db_path = os.path.join(os.path.dirname(__file__), "data", "stock_db.json")
    if os.path.exists(db_path):
        with open(db_path, encoding="utf-8") as f:
            STOCK_DB = json.load(f)

load_stock_db()


def search_local(query, limit=10):
    q = query.lower().replace(" ", "")
    exact, starts, contains = [], [], []
    for s in STOCK_DB:
        name = s["name"].lower().replace(" ", "")
        sym  = s["symbol"].lower().replace(".", "")
        if name == q or sym == q:
            exact.append(s)
        elif name.startswith(q) or sym.startswith(q):
            starts.append(s)
        elif q in name or q in sym:
            contains.append(s)
    # 미국 종목 한글명(data/us_name_ko.json, sa-v207): '엔비디아' · '팔란티어' 등. stock_db 에 없는 테마 대표주는 섹터 유니버스 이름으로
    ko_hits = us_names.search_ko(query) if any('가' <= c <= '힣' for c in query) else []
    if ko_hits:
        by_sym = {s["symbol"]: s for s in STOCK_DB}
        try:
            su = sector_map.universe().get("US") or {}
        except Exception:
            su = {}
        extra = []
        for t in ko_hits:
            if t in by_sym:
                extra.append(by_sym[t])
            elif t in su:
                extra.append({"symbol": t, "name": su[t].get("name") or t, "exchange": "", "market": "US", "type": "EQUITY"})
        kq = us_names._norm(query)
        exact_ko = [x for x in extra if us_names._norm(us_names.get_ko_name(x["symbol"])) == kq]
        results = exact + exact_ko + starts + [x for x in extra if x not in exact_ko] + contains
    else:
        results = exact + starts + contains
    seen, deduped = set(), []
    for s in results:
        if s["symbol"] not in seen:
            deduped.append(dict(s, name=us_names.format_display_name(s["symbol"], s.get("name"))))
            seen.add(s["symbol"])
    return deduped[:limit]


@app.route("/api/search")
def search():
    query = request.args.get("q", "").strip()
    if not query:
        return jsonify([])

    # 로컬 DB 먼저 검색 (한글 포함 or 2글자 이상 한글)
    has_korean = any('가' <= c <= '힣' or 'ㄱ' <= c <= 'ㆎ' for c in query)
    local = search_local(query, limit=10)

    if has_korean:
        return jsonify(local)

    # 영문: 로컬 DB + yfinance 검색 병합
    try:
        results = yf.Search(query, max_results=8)
        remote = []
        local_syms = {s["symbol"] for s in local}
        for q in results.quotes:
            if q.get("quoteType") not in ("EQUITY", "ETF"):
                continue
            sym = q.get("symbol", "")
            if sym in local_syms:
                continue
            remote.append({
                "symbol": sym,
                "name": us_names.format_display_name(sym, q.get("shortname") or q.get("longname") or sym),
                "exchange": q.get("exchange", ""),
                "market": q.get("quoteType", ""),
                "type": q.get("quoteType", ""),
            })
        return jsonify((local + remote)[:10])
    except Exception:
        return jsonify(local)


@app.route("/trading")
def trading():
    return render_template("trading.html", rules_on=rule_launch.launched())      # 새 규칙 봇은 AI 를 쓰지 않으므로 랭킹에서 'AI' 를 뺌


@app.route("/portfolio")
def portfolio_page():
    """내 자산: 실제 포트폴리오 · 관심종목 · 내 알림 (홈에서 분리). 비로그인은 로그인 안내 카드."""
    return render_template("portfolio.html")


_KR_REFS = {}            # 티커 → (받은 시각, 결과). 일봉 · 주봉이 이어서 쓰므로 10초만 — 네이버가 멈춘 때도 두 번 기다리지 않음


def _kr_quote_refs(ticker):
    """(네이버 거래소 시세, 장 마감 때 확정 종가). 여러 작업이 동시에 부르면 한 번만 조회한다."""
    def run():
        hit = _KR_REFS.get(ticker)
        if hit and time.time() - hit[0] < 10:
            return hit[1]
        nv = fetch_naver_realtime_price(ticker.split(".")[0])          # krx_ref 기준가도 이 응답으로 채워진다 (_share_krx_ref)
        out = (nv, None if _is_market_open(ticker) else _kr_regular_close(ticker))
        if len(_KR_REFS) >= 200:
            _KR_REFS.clear()
        _KR_REFS[ticker] = (time.time(), out)
        return out
    return ai_cache.single_flight(f"kr_refs:{ticker}", run, 6) or (None, None)


def _kr_day_history(ticker):
    return ai_cache.single_flight(f"kr_day:{ticker}", lambda: kr_daily.history(ticker), 5)


def _kr_regular_df(ticker, interval, min_bars):
    """토스 일봉(장외 합산)을 정규장 기준으로 맞춘 뒤 주봉 · 월봉으로 묶는다 (sa-v278). 맞추지 못하면 토스 봉 그대로."""
    df = toss_api.get_candles_df(ticker, interval="1d", min_bars=toss_api.daily_bars_for(interval, min_bars))
    if df is None:
        return None
    try:
        quote, confirmed = _kr_quote_refs(ticker)
        df = kr_daily.regularize(df, _kr_day_history(ticker), quote, confirmed)
    except Exception as e:
        app.logger.warning(f"[price_df] {ticker} 정규장 일봉 맞춤 실패: {e}")
    return toss_api.resample_days(df, interval)


def _us_regular_df(ticker, interval, min_bars):
    """토스 미국 일봉은 정규장 값이지만, 개장 전 장외 체결만으로 다음 거래일 봉을 미리 붙인다.
    아직 시작하지 않은 정규장의 봉은 뺀다 (장외 가격은 화면이 '장외' 점선으로 따로 그림)."""
    df = toss_api.get_candles_df(ticker, interval="1d", min_bars=toss_api.daily_bars_for(interval, min_bars))
    if df is None:
        return None
    idx = df.index if df.index.tz is None else df.index.tz_convert("America/New_York").tz_localize(None)
    keep = idx.normalize() <= pd.Timestamp(market_hours.last_started_day("US"))
    return toss_api.resample_days(df if keep.all() or not keep.any() else df[keep], interval)


def _get_price_df(ticker, interval, min_bars, yf_period="max"):
    """가격 DataFrame (OHLCV) 반환. 토스 우선, yfinance 폴백.
    Returns: (df, source)  — source ∈ {"toss", "yfinance"}, 실패 시 (None, None)
    """
    # 1순위: 토스증권 캔들
    if toss_api.is_enabled() and toss_api.is_eligible(ticker):
        try:
            if ticker.upper().endswith((".KS", ".KQ")):
                tdf = _kr_regular_df(ticker, interval, min_bars)
            else:
                tdf = _us_regular_df(ticker, interval, min_bars)
            # 지표 계산에 충분한 최소량 확보됐을 때만 채택
            if tdf is not None and len(tdf) >= max(20, int(min_bars * 0.4)):
                return tdf, "toss"
        except Exception as e:
            app.logger.warning(f"[price_df] toss {ticker} {interval} failed: {e}")
    # 2순위: yfinance
    try:
        df = yf.Ticker(ticker).history(period=yf_period, interval=interval)
        if df is not None and not df.empty:
            return df, "yfinance"
    except Exception as e:
        app.logger.warning(f"[price_df] yfinance {ticker} {interval} failed: {e}")
    return None, None


# ── 분봉(10m) · 시간봉(1h): 토스 우선 → yfinance 폴백, 짧은 메모리 캐시 ──────────────
INTRADAY_INTERVALS = ("5m", "10m", "1h")
# 분·시간봉 출처 로그 (앱 로거의 자식: LOG_LEVEL 과 앱 핸들러를 그대로 따른다)
_intra_log = app.logger.getChild("intraday")
_INTRA_CACHE = {}                         # (ticker, interval) → (ts, df, source)
_INTRA_TTL = {"5m": 60, "10m": 60, "1h": 180}
_INTRA_LOCK = threading.Lock()


def _yf_intraday(ticker, interval):
    """yfinance 분·시간봉 (과거 구간 베이스). 1h: 3개월, 5m: 5분봉 1개월, 10m: 5분봉 1개월 → 10분 리샘플 (yfinance 에 10m 없음)."""
    if interval == "1h":
        ydf = yf.Ticker(ticker).history(period="3mo", interval="1h")
    elif interval == "5m":
        ydf = yf.Ticker(ticker).history(period="1mo", interval="5m")
    else:
        ydf = yf.Ticker(ticker).history(period="1mo", interval="5m")
        if ydf is not None and not ydf.empty:
            ydf = toss_api.resample_minutes(ydf, 10, toss_api.market_of(ticker))
    if ydf is None or ydf.empty:
        return None
    ydf = ydf[["Open", "High", "Low", "Close", "Volume"]]
    tz = toss_api.EXCHANGE_TZ[toss_api.market_of(ticker)]
    return ydf.tz_convert(tz) if ydf.index.tz is not None else ydf.tz_localize("UTC").tz_convert(tz)


def merge_intraday(base, latest):
    """과거(yfinance) 위에 최신(토스 1분봉 리샘플) 구간을 덮어쓴다.
    토스 구간의 첫 봉 시각 이후의 base 봉은 모두 버리고 토스 봉으로 잇는다 → 중복 시각 없음, 오름차순."""
    if latest is None or latest.empty:
        return base
    if base is None or base.empty:
        return latest
    latest = latest.tz_convert(base.index.tz)
    cut = latest.index.min()
    out = pd.concat([base[base.index < cut], latest])
    out = out[~out.index.duplicated(keep="last")].sort_index()
    return out


def _get_intraday_df(ticker, interval):
    """분·시간봉. 토스 1분봉 리샘플(최신 3~4거래일, 한국 장 마감 동시호가·당일 실시간 포함)을
    yfinance 과거 구간 위에 덮어써 지표 워밍업 봉 수를 확보한다.
    Returns (df, source) — source: 'toss_hybrid'(병합) | 'toss'(토스만) | 'yfinance'(토스 실패) | None."""
    key = (ticker, interval)
    now = time.time()
    with _INTRA_LOCK:
        hit = _INTRA_CACHE.get(key)
        if hit and now - hit[0] < _INTRA_TTL[interval]:
            return hit[1], hit[2]
    tdf, n_min = None, 0
    if toss_api.is_enabled() and toss_api.is_eligible(ticker):
        try:
            tdf, n_min = toss_api.get_intraday_df(ticker, interval)
        except Exception as e:
            app.logger.warning(f"[intraday] toss 1m {ticker} {interval} failed: {e}")
            tdf, n_min = None, 0
    ydf = None
    try:
        ydf = _yf_intraday(ticker, interval)
    except Exception as e:
        app.logger.warning(f"[intraday] yfinance {ticker} {interval} failed: {e}")
    if tdf is not None and not tdf.empty:
        df = merge_intraday(ydf, tdf)
        src = "toss_hybrid" if ydf is not None and not ydf.empty else "toss"
    else:
        df, src = ydf, ("yfinance" if ydf is not None else None)
    _intra_log.info(f"[intraday] {ticker} {interval}: toss_1m={n_min} → resampled={0 if tdf is None else len(tdf)}, "
                    f"total={0 if df is None else len(df)}, source={src}")
    if df is not None:
        with _INTRA_LOCK:
            _INTRA_CACHE[key] = (now, df, src)
            if len(_INTRA_CACHE) > 60:                   # 메모리 보호: 오래된 것부터 정리
                for k, _ in sorted(_INTRA_CACHE.items(), key=lambda kv: kv[1][0])[:20]:
                    _INTRA_CACHE.pop(k, None)
    return df, src


def _cloud_ahead(df, ticker, interval):
    """일목 구름의 마지막 봉 다음 26칸 — 선행스팬(analysis/indicators.py 의 shift(26))에서 잘려 나가는 값과 그 날짜 (차트 표시용).
    일봉은 휴장일을 뺀 거래일, 주봉 · 월봉은 한 칸씩. 분·시간봉은 날짜 없이 값만."""
    last, days = df.index[-1], []
    if interval == "1d":
        mkt = market_hours.market_of(ticker)
        d = last.date()
        for _ in range(26):
            d = market_hours.next_trading_day(mkt, d)
            days.append(str(d))
    elif interval in ("1wk", "1mo"):
        unit = "weeks" if interval == "1wk" else "months"
        days = [str((last + pd.DateOffset(**{unit: i})).date()) for i in range(1, 27)]
    b = (df["High"].rolling(52).max() + df["Low"].rolling(52).min()) / 2
    pad = [None] * max(0, 26 - len(df))
    return {"dates": days, "a": pad + [_cf(v) for v in ((df["tenkan"] + df["kijun"]) / 2).tail(26)],
            "b": pad + [_cf(v) for v in b.tail(26)]}


def build_chart_data(ticker, interval):
    """차트 데이터만 반환 (봉 전환 시 사용).
    일·주·월봉: dates = 'YYYY-MM-DD'. 10분·1시간봉: dates = Unix 초(정수), tz = 거래소 시간대.
    chart_data["source"] 에 'toss' | 'toss_hybrid' | 'yfinance'."""
    if interval not in ("5m", "10m", "1h", "1d", "1wk", "1mo"):
        interval = "1d"

    INTERVAL_LABELS = {"5m": "5분", "10m": "10분", "1h": "1시간", "1d": "일봉", "1wk": "주봉", "1mo": "월봉"}
    intraday = interval in INTRADAY_INTERVALS

    if intraday:
        df, _src = _get_intraday_df(ticker, interval)
    else:
        # 봉별 목표 봉 수 (지표 + 충분한 히스토리)
        CHART_MIN_BARS = {"1d": 600, "1wk": 250, "1mo": 130}
        df, _src = _get_price_df(ticker, interval, CHART_MIN_BARS.get(interval, 600))
    if df is None or df.empty:
        return None, f"'{ticker}' 데이터를 찾을 수 없습니다."

    df = df.dropna(subset=["Close", "Open", "High", "Low"])
    if df.empty:
        return None, f"'{ticker}' 유효한 가격 데이터가 없습니다."

    df = add_all_indicators(df)
    ahead = _cloud_ahead(df, ticker, interval)
    tz_name = None
    if intraday:
        idx = df.index
        if getattr(idx, "tz", None) is None:
            idx = idx.tz_localize("UTC")
        tz_name = market_hours.TZ[market_hours.market_of(ticker)].key
        df.index = [int(t.timestamp()) for t in idx]
    else:
        df.index = df.index.strftime("%Y-%m-%d")

    def series(col):
        return [_cf(v) for v in df[col]] if col in df.columns else []

    chart_data = {
        "dates":     df.index.tolist(),
        "open":      [_cf(v) for v in df["Open"]],
        "high":      [_cf(v) for v in df["High"]],
        "low":       [_cf(v) for v in df["Low"]],
        "close":     [_cf(v) for v in df["Close"]],
        "volume":    [_cv(v) for v in df["Volume"]],
        "ma5":       series("MA5"),   "ma20": series("MA20"),
        "ma60":      series("MA60"),  "ma120": series("MA120"),
        "bb_upper":  series("BB_upper"), "bb_mid": series("BB_mid"),
        "bb_lower":  series("BB_lower"),
        "dc55_high": series("DC55_high"), "dc20_low": series("DC20_low"),
        "tenkan":    series("tenkan"), "kijun": series("kijun"),
        "senkou_a":  series("senkou_a"), "senkou_b": series("senkou_b"),
        "ahead":     ahead,
        "rsi":       series("RSI"),
        "macd":      series("MACD"),  "macd_signal": series("MACD_signal"),
        "macd_hist": series("MACD_hist"),
        "source":    _src, "intraday": intraday, "tz": tz_name,
    }
    return chart_data, INTERVAL_LABELS[interval]


@app.route("/api/chart", methods=["GET"])
def chart_only():
    ticker = request.args.get("ticker", "").strip().upper()
    interval = request.args.get("interval", "1d")
    if not ticker:
        return jsonify({"error": "티커를 입력해주세요"}), 400
    try:
        chart_data, interval_label = build_chart_data(ticker, interval)
        if chart_data is None:
            return jsonify({"error": interval_label}), 404
        return app.response_class(
            response=json.dumps(
                {"chart": chart_data, "interval": interval, "interval_label": interval_label,
                 "chart_source": chart_data.get("source")},
                cls=NumpyEncoder, ensure_ascii=False,
            ),
            status=200, mimetype="application/json",
        )
    except Exception as e:
        return jsonify({"error": str(e)}), 500


GRADE_SCORE = {
    "strong buy": 5, "buy": 4, "outperform": 4, "overweight": 4,
    "market outperform": 4, "sector outperform": 4, "accumulate": 4,
    "neutral": 3, "hold": 3, "equal-weight": 3, "market perform": 3,
    "sector perform": 3, "equal weight": 3, "in-line": 3,
    "underperform": 2, "underweight": 2, "sector underperform": 2,
    "sell": 1, "strong sell": 1, "reduce": 1,
}

def fetch_kr_quarterly_data(krx_code):
    """fetch_kr_quarterly_data 의 캐시 래퍼 (6시간, 빈 결과는 10분)."""
    return _ttl_cached(
        _KR_QUARTERLY_CACHE, krx_code, _KR_QUARTERLY_TTL, _KR_EMPTY_TTL,
        is_empty=lambda d: not any((d or {}).get(k) for k in ("rev_act", "oi_act", "rev_est", "oi_est")),
        fetch=lambda: _fetch_kr_quarterly_data_uncached(krx_code),
    )


def _fetch_kr_quarterly_data_uncached(krx_code):
    """네이버 금융 분기 API → actuals + 컨센서스 estimates 동시 수집.

    yfinance 가 한국 종목 실적 업데이트가 느려서, 네이버 데이터를
    우선적으로 사용하기 위함.

    Returns:
        dict {
            "rev_act":  {"YYYY-MM": value_krw},   # 발표치 매출
            "oi_act":   {"YYYY-MM": value_krw},   # 발표치 영업이익
            "rev_est":  {"YYYY-MM": value_krw},   # 컨센서스 매출
            "oi_est":   {"YYYY-MM": value_krw},   # 컨센서스 영업이익
        }
    """
    _hdrs = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Safari/537.36"
        ),
        "Referer": f"https://m.stock.naver.com/domestic/stock/{krx_code}/finance/quarterly",
        "Accept": "application/json",
    }

    def _parse_period(key):
        """컬럼 키 → "YYYY-MM" (다양한 형식 대응)."""
        # "2025.03", "2025.03E", "2025.09(E)"
        m = re.match(r'(\d{4})[.\-_](\d{2})', key)
        if m:
            return f"{m.group(1)}-{m.group(2)}"
        # "2025.1Q" / "2025.2Q" / "25.1Q"
        m = re.match(r'(\d{2,4})[.\-_](\d)Q', key, re.I)
        if m:
            y = m.group(1)
            if len(y) == 2:
                y = '20' + y
            q_month = {'1': '03', '2': '06', '3': '09', '4': '12'}
            return f"{y}-{q_month.get(m.group(2), '12')}"
        # "202503"
        m = re.match(r'^(\d{4})(\d{2})$', key)
        if m:
            return f"{m.group(1)}-{m.group(2)}"
        return None

    rev_act, oi_act = {}, {}
    rev_est, oi_est = {}, {}

    def _parse_naver_finance(fi: dict):
        """공통 파서: financeInfo 딕셔너리에서 actual/estimate 추출."""
        title_list = fi.get("trTitleList", [])
        row_list   = fi.get("rowList", [])

        act_keys, est_keys = set(), set()
        for t in title_list:
            k = t.get("key")
            if not k:
                continue
            cv = t.get("isConsensus")
            if cv in ("Y", True, "true", "TRUE", 1):
                est_keys.add(k)
            else:
                act_keys.add(k)

        app.logger.debug(
            f"[KR qtr] actual={sorted(act_keys)} estimate={sorted(est_keys)}"
        )

        for row in row_list:
            title = row.get("title", "")
            is_rev = title in ("매출액", "매출", "수익", "Revenue", "총매출")
            is_oi  = title in ("영업이익", "영업이익(손실)", "OperatingIncome")
            if not (is_rev or is_oi):
                continue
            for key_set, target_rev, target_oi in (
                (act_keys, rev_act, oi_act),
                (est_keys, rev_est, oi_est),
            ):
                for key in key_set:
                    cell = row.get("columns", {}).get(key, {})
                    if not cell:
                        continue
                    raw = cell.get("value") or cell.get("val") or ""
                    val = _clean_num(str(raw))
                    if val is None:
                        continue
                    period = _parse_period(key)
                    if not period:
                        continue
                    krw_val = val * 1e8
                    if is_rev: target_rev[period] = krw_val
                    else:      target_oi[period]  = krw_val

    # ── 시도 1: m.stock.naver.com/api/stock/.../finance/quarter ──
    # (2026-11 확인: 예전 경로 .../finance/quarterly 는 404, 단수형 quarter 가 정상)
    try:
        url  = f"https://m.stock.naver.com/api/stock/{krx_code}/finance/quarter"
        resp = requests.get(url, headers=_hdrs, timeout=8)
        if resp.status_code == 200:
            _parse_naver_finance(resp.json().get("financeInfo", {}))
        else:
            app.logger.warning(f"[KR qtr] mobile quarter API → {resp.status_code}")
    except Exception as e:
        app.logger.error(f"[KR qtr] mobile quarterly error: {e}")

    # 시도 1 로 발표치를 얻었으면 아래 폴백(요청 최대 5개, 수 초 소요)은 건너뛴다
    if rev_act and oi_act:
        app.logger.debug(f"[KR qtr] FINAL(api): rev_act_periods={sorted(rev_act.keys())}")
        return {
            "rev_act": rev_act, "oi_act":  oi_act,
            "rev_est": rev_est, "oi_est":  oi_est,
        }

    # ── 시도 2: integration 엔드포인트 (항상 시도, 데이터 머지) ──
    try:
        url2 = f"https://m.stock.naver.com/api/stock/{krx_code}/integration"
        r2 = requests.get(url2, headers=_hdrs, timeout=8)
        if r2.status_code == 200:
            payload = r2.json()
            fi = (payload.get("financeInfo")
                  or payload.get("quarterly")
                  or {})
            if fi:
                before = len(rev_act)
                _parse_naver_finance(fi)
                after = len(rev_act)
                app.logger.debug(f"[KR qtr] integration: {before}→{after} periods")
    except Exception as e:
        app.logger.warning(f"[KR qtr] integration failed: {e}")

    # ── 시도 3: wisereport (여러 fin_typ 파라미터 시도) ──
    try:
        from bs4 import BeautifulSoup
        wisereport_urls = [
            f"https://navercomp.wisereport.co.kr/v2/company/cF1002.aspx?cmp_cd={krx_code}&fin_typ=0&freq_typ=Q",
            f"https://navercomp.wisereport.co.kr/v2/company/cF1002.aspx?cmp_cd={krx_code}&fin_typ=4&freq_typ=Q",
            f"https://navercomp.wisereport.co.kr/v2/company/c1030001.aspx?cmp_cd={krx_code}",  # 종합 페이지
        ]
        wisereport_hdrs = {**_hdrs,
            "Referer": f"https://navercomp.wisereport.co.kr/v2/company/c1010001.aspx?cmp_cd={krx_code}",
            "Accept": "text/html,application/xhtml+xml,*/*",
        }
        for u in wisereport_urls:
            try:
                r3 = requests.get(u, headers=wisereport_hdrs, timeout=10)
                app.logger.debug(f"[KR qtr] wisereport try {u[-60:]} → {r3.status_code} {len(r3.text)}b")
                if r3.status_code != 200 or not r3.text:
                    continue
                soup = BeautifulSoup(r3.text, "html.parser")
                tables = soup.find_all("table")
                if not tables:
                    app.logger.debug(f"[KR qtr] wisereport no tables")
                    continue
                before = len(rev_act)
                # 모든 테이블 순회 (페이지에 여러 표가 있음 — 분기 표를 찾아야 함)
                for table in tables:
                    # 헤더: 분기 컬럼명 (예: 2024/12, 2025/03, ..., 2026/03)
                    headers_parsed = []
                    thead = table.find("thead") or table
                    for th in thead.find_all("th"):
                        txt = th.get_text(strip=True)
                        m = re.match(r'(\d{4})[./](\d{2})', txt)
                        headers_parsed.append(f"{m.group(1)}-{m.group(2)}" if m else None)
                    if not any(headers_parsed):
                        continue

                    for tr in table.find_all("tr"):
                        th = tr.find("th")
                        if not th:
                            continue
                        label = th.get_text(strip=True)
                        is_rev = label in ("매출액", "매출", "수익")
                        is_oi  = label in ("영업이익", "영업이익(손실)")
                        if not (is_rev or is_oi):
                            continue
                        tds = tr.find_all("td")
                        data_cols = [h for h in headers_parsed if h]
                        for i, td in enumerate(tds):
                            if i >= len(data_cols):
                                break
                            period = data_cols[i]
                            val = _clean_num(td.get_text(strip=True))
                            if val is None:
                                continue
                            krw_val = val * 1e8
                            if is_rev: rev_act[period] = krw_val
                            else:      oi_act[period]  = krw_val

                after = len(rev_act)
                if after > before:
                    app.logger.debug(
                        f"[KR qtr] wisereport SUCCESS: {before}→{after} periods, "
                        f"periods={sorted(rev_act.keys())}"
                    )
                    break   # 성공하면 추가 URL 시도 안 함
            except Exception as e:
                app.logger.warning(f"[KR qtr] wisereport {u[-40:]} failed: {e}")
    except Exception as e:
        app.logger.warning(f"[KR qtr] wisereport block failed: {e}")

    # ── 시도 4: m.stock.naver.com 모바일 페이지 HTML 직접 스크래핑 ──
    # API 가 못 가져오는 최신 분기가 페이지에는 렌더링 되어 있을 수 있음
    try:
        from bs4 import BeautifulSoup
        page_url = f"https://m.stock.naver.com/domestic/stock/{krx_code}/finance/quarterly"
        rp = requests.get(page_url, headers=_hdrs, timeout=10)
        app.logger.debug(f"[KR qtr] mobile page → {rp.status_code} {len(rp.text)}b")
        if rp.status_code == 200 and rp.text:
            soup = BeautifulSoup(rp.text, "html.parser")
            tables = soup.find_all("table")
            before = len(rev_act)
            for table in tables:
                # 같은 파싱 로직
                headers_parsed = []
                thead = table.find("thead") or table
                for th in thead.find_all("th"):
                    txt = th.get_text(strip=True)
                    m = re.match(r'(\d{4})[./](\d{2})', txt)
                    headers_parsed.append(f"{m.group(1)}-{m.group(2)}" if m else None)
                if not any(headers_parsed):
                    continue
                for tr in table.find_all("tr"):
                    th = tr.find("th")
                    if not th:
                        continue
                    label = th.get_text(strip=True)
                    is_rev = label in ("매출액", "매출", "수익")
                    is_oi  = label in ("영업이익", "영업이익(손실)")
                    if not (is_rev or is_oi):
                        continue
                    tds = tr.find_all("td")
                    data_cols = [h for h in headers_parsed if h]
                    for i, td in enumerate(tds):
                        if i >= len(data_cols):
                            break
                        period = data_cols[i]
                        val = _clean_num(td.get_text(strip=True))
                        if val is None:
                            continue
                        krw_val = val * 1e8
                        if is_rev: rev_act[period] = krw_val
                        else:      oi_act[period]  = krw_val
            after = len(rev_act)
            if after > before:
                app.logger.debug(
                    f"[KR qtr] mobile page scrape: {before}→{after} periods, "
                    f"periods={sorted(rev_act.keys())}"
                )
    except Exception as e:
        app.logger.warning(f"[KR qtr] mobile page scrape failed: {e}")

    app.logger.debug(f"[KR qtr] FINAL: rev_act_periods={sorted(rev_act.keys())}")

    return {
        "rev_act": rev_act, "oi_act":  oi_act,
        "rev_est": rev_est, "oi_est":  oi_est,
    }


# 하위 호환: 기존 호출부가 (rev_est, oi_est) 튜플을 기대하면 그것만 반환
def fetch_kr_quarterly_estimates(krx_code):
    data = fetch_kr_quarterly_data(krx_code)
    return data["rev_est"], data["oi_est"]


# ── DART (전자공시시스템) 통합 ─────────────────────────────────
# 금융감독원 공식 공시 데이터 — 가장 빠르고 정확
# 사용 조건: DART_API_KEY 환경변수 설정 (https://opendart.fss.or.kr 무료 발급)

_DART_CORP_CODE_MAP = None   # {stock_code: corp_code} 캐시
_DART_LOAD_LOCK = threading.Lock()


def _load_dart_corp_codes():
    """DART corpCode.xml → {KRX_종목코드: DART_corp_code} 캐싱."""
    global _DART_CORP_CODE_MAP
    if _DART_CORP_CODE_MAP is not None:
        return _DART_CORP_CODE_MAP
    with _DART_LOAD_LOCK:
        if _DART_CORP_CODE_MAP is not None:
            return _DART_CORP_CODE_MAP
        api_key = os.environ.get("DART_API_KEY", "").strip()
        if not api_key:
            _DART_CORP_CODE_MAP = {}
            return _DART_CORP_CODE_MAP
        try:
            import zipfile, io, xml.etree.ElementTree as ET
            url = "https://opendart.fss.or.kr/api/corpCode.xml"
            resp = requests.get(url, params={"crtfc_key": api_key}, timeout=20)
            if resp.status_code != 200:
                app.logger.warning(f"[DART] corp_code download failed: {resp.status_code}")
                _DART_CORP_CODE_MAP = {}
                return _DART_CORP_CODE_MAP
            mapping = {}
            with zipfile.ZipFile(io.BytesIO(resp.content)) as z:
                with z.open(z.namelist()[0]) as f:
                    tree = ET.parse(f)
                    for c in tree.getroot().findall("list"):
                        sc = (c.findtext("stock_code") or "").strip()
                        cc = (c.findtext("corp_code") or "").strip()
                        if sc and cc:
                            mapping[sc] = cc
            _DART_CORP_CODE_MAP = mapping
            app.logger.info(f"[DART] corp_code map loaded: {len(mapping)} stocks")
            return _DART_CORP_CODE_MAP
        except Exception as e:
            app.logger.error(f"[DART] corp_code load error: {e}")
            _DART_CORP_CODE_MAP = {}
            return _DART_CORP_CODE_MAP


def _dart_parse_amount(text):
    """DART 금액 문자열(억원 단위 X — KRW 그대로) → float."""
    if not text:
        return None
    text = str(text).replace(",", "").strip()
    if text in ("-", "", "—"):
        return None
    try:
        return float(text)
    except ValueError:
        return None


def dart_single_quarters(raw):
    """DART 손익 항목 → 분기 단독(3개월) 금액 {"YYYY-MM": KRW}. 네트워크 없음.

    raw: {(year, q): (thstrm_amount, thstrm_add_amount)}  q = 1(11013) · 2(11012) · 3(11014) · 4(11011 사업보고서)
      - 분기·반기 보고서(q=1~3): thstrm_amount = 그 분기 3개월 단독, thstrm_add_amount = 연초부터 누적.
        → 누적값이 있으면 '누적(q) - 누적(q-1)' 로 단독을 구하고(정의에 상관없이 맞는 값), 없으면 thstrm_amount 를 그대로 단독으로 쓴다.
          예전 코드는 thstrm_amount 를 누적으로 보고 직전 분기를 또 빼서
          삼성전자 영업이익이 26.Q2 89.5조 → 32.3조, 26.Q3 107.4조 → 17.9조 로 나왔다 (2026-11 수정).
      - 사업보고서(q=4): thstrm_amount = 연간 → 4분기 단독 = 연간 - 3분기 누적.
        3분기 누적을 모르면(Q1~Q3 단독 합도 없으면) 4분기는 비운다 (연간 값을 4분기로 잘못 그리지 않게).
    """
    month = {1: "03", 2: "06", 3: "09", 4: "12"}
    cum, single = {}, {}
    for (y, q), (amt, add) in raw.items():
        if q == 4:
            cum[(y, 4)] = amt
        elif q == 1:
            cum[(y, 1)] = add if add is not None else amt
            single[(y, 1)] = amt
        else:
            if add is not None:
                cum[(y, q)] = add
            single[(y, q)] = amt                     # 분·반기 보고서의 당기금액 = 3개월 단독
    for (y, q) in list(single):
        if q in (2, 3) and (y, q) in cum and (y, q - 1) in cum:
            single[(y, q)] = cum[(y, q)] - cum[(y, q - 1)]
    for (y, q), annual in [(k, v) for k, v in cum.items() if k[1] == 4]:
        q3 = cum.get((y, 3))
        if q3 is None and all((y, k) in single for k in (1, 2, 3)):
            q3 = single[(y, 1)] + single[(y, 2)] + single[(y, 3)]
        if q3 is not None:
            single[(y, 4)] = annual - q3
    return {f"{y}-{month[q]}": v for (y, q), v in single.items()}


def fetch_dart_quarterly(krx_code: str) -> dict:
    """DART API → 최근 2~3년 분기 매출·영업이익 (분기 단독 3개월 기준, 변환은 dart_single_quarters).

    Returns:
        {"rev_act": {"YYYY-MM": KRW}, "oi_act": {"YYYY-MM": KRW}}
    """
    api_key = os.environ.get("DART_API_KEY", "").strip()
    if not api_key:
        app.logger.warning(f"[DART] {krx_code}: DART_API_KEY 미설정")
        return {"rev_act": {}, "oi_act": {}}

    corp_codes = _load_dart_corp_codes()
    corp_code = corp_codes.get(krx_code)
    if not corp_code:
        app.logger.warning(
            f"[DART] {krx_code}: corp_code 매핑 없음 (corp_codes map size={len(corp_codes)})"
        )
        return {"rev_act": {}, "oi_act": {}}
    app.logger.debug(f"[DART] {krx_code}: corp_code={corp_code}")

    rev_raw, oi_raw = {}, {}
    for y in dart_years():
        yr = _dart_year(krx_code, corp_code, y, api_key)
        rev_raw.update(yr["rev"])
        oi_raw.update(yr["oi"])

    result = {
        "rev_act": dart_single_quarters(rev_raw),
        "oi_act":  dart_single_quarters(oi_raw),
    }
    app.logger.debug(
        f"[DART] {krx_code}: rev_periods={sorted(result['rev_act'].keys())[-4:]} "
        f"oi_periods={sorted(result['oi_act'].keys())[-4:]}"
    )
    return result


def dart_years():
    cur_year = datetime.now().year
    return (cur_year - 1, cur_year)


def prefetch_dart_year(krx_code, y):
    """한 해 치만 먼저 받아 캐시에 넣는다 (종목 상세가 두 해를 동시에 받을 때)."""
    api_key = os.environ.get("DART_API_KEY", "").strip()
    corp_code = _load_dart_corp_codes().get(krx_code) if api_key else None
    if corp_code:
        _dart_year(krx_code, corp_code, y, api_key)


def _dart_year(krx_code, corp_code, y, api_key):
    """한 해 분기 원자료 {"rev": {(연, 분기): (당기, 누적)}, "oi": …, "err": 오류 여부}. 6시간 캐시 (오류 · 빈 결과 10분, sa-v274)."""
    return _ttl_cached(_DART_YEAR_CACHE, (krx_code, y), _KR_QUARTERLY_TTL, _KR_EMPTY_TTL,
                       is_empty=lambda d: d["err"] or not (d["rev"] or d["oi"]),
                       fetch=lambda: _fetch_dart_year(krx_code, corp_code, y, api_key), max_entries=400)


def _fetch_dart_year(krx_code, corp_code, y, api_key):
    rev_raw = {}   # (year, qtr_idx) → (thstrm_amount, thstrm_add_amount)
    oi_raw  = {}
    err = False

    # 분기 보고서 코드
    quarters = [(1, "11013", "03"), (2, "11012", "06"),
                (3, "11014", "09"), (4, "11011", "12")]

    today = datetime.now()
    cur_year = today.year
    # CFS 우선, 실패 시 OFS 도 시도
    for qi, reprt, month in quarters:
        found = False
        for fs_div in ("CFS", "OFS"):
            try:
                resp = requests.get(
                    "https://opendart.fss.or.kr/api/fnlttSinglAcntAll.json",
                    params={
                        "crtfc_key": api_key,
                        "corp_code": corp_code,
                        "bsns_year": str(y),
                        "reprt_code": reprt,
                        "fs_div":     fs_div,
                    },
                    timeout=12,
                )
                d = resp.json()
                status = d.get("status", "?")
                msg    = d.get("message", "")
                if status != "000":
                    err = err or status != "013"      # 013 = 조회된 데이터 없음(정상), 그 외는 한도 초과 · 점검 등
                    app.logger.debug(
                        f"[DART] {krx_code} {y}Q{qi} {fs_div}: status={status} msg={msg}"
                    )
                    continue
                rev_found, oi_found = False, False
                for item in d.get("list", []):
                    nm = item.get("account_nm", "")
                    amt = _dart_parse_amount(item.get("thstrm_amount", ""))
                    if amt is None:
                        continue
                    add = _dart_parse_amount(item.get("thstrm_add_amount", ""))
                    if nm in ("매출액", "수익(매출액)", "영업수익", "매출") and (y, qi) not in rev_raw:
                        rev_raw[(y, qi)] = (amt, add)
                        rev_found = True
                    elif nm in ("영업이익", "영업이익(손실)") and (y, qi) not in oi_raw:
                        oi_raw[(y, qi)] = (amt, add)
                        oi_found = True
                if rev_found or oi_found:
                    app.logger.debug(
                        f"[DART] {krx_code} {y}Q{qi} {fs_div}: "
                        f"rev={'✓' if rev_found else '✗'} "
                        f"oi={'✓' if oi_found else '✗'}"
                    )
                    found = True
                    break    # 이 분기 데이터 잡았으면 다음 fs_div 시도 안 함
            except Exception as e:
                err = True
                app.logger.warning(f"[DART] {krx_code} {y}Q{qi} {fs_div} error: {e}")
        if not found:
            # 발표 안 된 분기 (정상). 단, Q1 of current year missing 일 수 있어 로그
            if y == cur_year and qi == 1 and today.month >= 5:
                app.logger.warning(
                    f"[DART] {krx_code} {y}Q1 데이터 없음 (5월인데도 미공시?)"
                )

    return {"rev": rev_raw, "oi": oi_raw, "err": err}


def fetch_kr_analysts(code):
    """fetch_kr_analysts 의 캐시 래퍼 (1시간, 빈 결과는 10분)."""
    return _ttl_cached(
        _KR_ANALYST_CACHE, code, _KR_ANALYST_TTL, _KR_EMPTY_TTL,
        is_empty=lambda d: not (d or {}).get("targets"),
        fetch=lambda: _fetch_kr_analysts_uncached(code),
    )


def _fetch_kr_analysts_uncached(code):
    """네이버 증권 리서치에서 국내 증권사 목표가·투자의견 수집.

    2026-11 확인: finance.naver.com/research/* HTML 페이지가 stock.naver.com
    (클라이언트 렌더링)으로 리다이렉트되어 예전 HTML 파싱이 동작하지 않음.
    모바일 JSON API 를 사용한다.
      1) /api/research/stock/{code}       → 종목 리포트 목록 (id, 증권사, 날짜)
      2) /api/research/company/{id}       → 리포트별 goalPrice, opinion (병렬)
      3) 수집 결과로 컨센서스 요약 계산
    """
    from concurrent.futures import ThreadPoolExecutor as _TPE, as_completed as _as_completed

    GRADE_MAP = {
        '강력매수': 5, '매수': 4, '비중확대': 4,
        '중립': 3, '보유': 3, '시장수익률': 3,
        '비중축소': 2, '매도': 1,
    }
    # API 의 영문 투자의견 → 화면용 한글
    OPINION_KO = {
        'strong buy': '강력매수', 'buy': '매수', 'trading buy': '매수',
        'outperform': '비중확대', 'overweight': '비중확대',
        'hold': '중립', 'neutral': '중립', 'marketperform': '시장수익률',
        'market perform': '시장수익률',
        'underperform': '비중축소', 'underweight': '비중축소', 'reduce': '비중축소',
        'sell': '매도',
        '없음': '의견 없음', 'nr': '의견 없음', 'not rated': '의견 없음',
    }
    hdrs = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
        'Accept-Language': 'ko-KR,ko;q=0.9',
        'Referer': 'https://m.stock.naver.com/',
    }

    # ── 1. 종목 리포트 목록 → (id, 증권사, 날짜), 증권사 중복 제거 최대 6개 ──
    items = []
    try:
        r = requests.get(f"https://m.stock.naver.com/api/research/stock/{code}",
                         headers=hdrs, timeout=8)
        if r.status_code != 200:
            app.logger.warning(f"[kr_analysts] list {code} → {r.status_code}")
        else:
            seen_firms = set()
            for it in r.json() or []:
                rid  = it.get('researchId')
                firm = (it.get('brokerName') or '').strip()
                if not rid or not firm or firm in seen_firms:
                    continue
                seen_firms.add(firm)
                items.append((rid, firm, it.get('writeDate') or ''))
                if len(items) >= 6:
                    break
    except Exception as e:
        app.logger.error(f"KR analyst list fetch: {e}")

    if not items:
        return {"targets": [], "summary": {}}

    # ── 2. 리포트별 목표가·투자의견 (병렬) ─────────────────────────────
    def _fetch_detail(item):
        rid, firm, date = item
        try:
            rd = requests.get(f"https://m.stock.naver.com/api/research/company/{rid}",
                              headers=hdrs, timeout=8)
            rc = (rd.json() or {}).get('researchContent') or {}
            target_price = None
            gp = str(rc.get('goalPrice') or '').replace(',', '').strip()
            if gp:
                try:
                    target_price = float(gp) or None   # 0 = 목표가 없음
                except ValueError:
                    pass
            return firm, date, target_price, (rc.get('opinion') or '').strip() or None
        except Exception:
            return firm, date, None, None

    details = []
    with _TPE(max_workers=6) as ex:
        futures = {ex.submit(_fetch_detail, it): it for it in items}
        try:
            for fut in _as_completed(futures, timeout=20):
                details.append(fut.result())
        except Exception as e:
            app.logger.warning(f"[kr_analysts] overall timeout/error: {e}")
            for fut, it in futures.items():
                if not fut.done():
                    details.append((it[1], it[2], None, None))
    details.sort(key=lambda d: d[1], reverse=True)   # 최신 리포트 먼저

    # ── 3. 결과 정리 ──────────────────────────────────────────────────
    targets = []
    for firm, date, target_price, opinion in details:
        grade = OPINION_KO.get((opinion or '').lower(), opinion)
        targets.append({
            'firm':         firm,
            'grade':        grade if grade else '의견 없음',
            'target':       target_price,
            'prior_target': None,
            'action':       '',
            'date':         date,
            'score':        GRADE_MAP.get(grade),   # 알 수 없는 의견은 None (평균에서 제외)
        })

    # ── 4. 컨센서스 요약 계산 ─────────────────────────────────────────
    summary = {}
    prices = [t['target'] for t in targets if t['target']]
    if prices:
        summary['mean'] = round(sum(prices) / len(prices))
        summary['high'] = max(prices)
        summary['low']  = min(prices)
    scores = [t['score'] for t in targets if t['score'] is not None]
    if scores:
        avg_sc = sum(scores) / len(scores)
        summary['recommendation'] = (
            'strong_buy' if avg_sc >= 4.5 else
            'buy'        if avg_sc >= 3.5 else
            'sell'       if avg_sc <  2.5 else 'hold'
        )
    if targets:
        summary['num_analysts'] = len(targets)

    return {"targets": targets, "summary": summary}


def fetch_analysts(stock, info):
    try:
        ud = stock.upgrades_downgrades
        if ud is None or ud.empty:
            return {"consensus": None, "targets": [], "summary": {}}

        ud = ud.reset_index()
        ud["GradeDate"] = pd.to_datetime(ud["GradeDate"], utc=True)
        # 최근 90일 이내 (sa-v202: 목표가 없는 투자의견 상향·하향 리포트도 포함)
        cutoff = pd.Timestamp.now(tz="UTC") - pd.Timedelta(days=90)
        recent = ud[ud["GradeDate"] >= cutoff].copy()
        if recent.empty:
            recent = ud.head(20).copy()

        def _col(name):
            return recent[name] if name in recent.columns else pd.Series([None] * len(recent), index=recent.index)

        # 등급(ToGrade)도 목표가도 없는 행은 제외
        to_grade = _col("ToGrade").fillna("").astype(str).str.strip()
        tgt_num = pd.to_numeric(_col("currentPriceTarget"), errors="coerce")
        recent = recent[(to_grade != "") | (tgt_num > 0)].copy()

        # 최신 날짜순 · 같은 날짜는 등급 변동(down / up) 먼저 → 회사별 가장 최근 의견만 → 최근 8건
        recent["_act"] = _col("Action").fillna("").astype(str).str.strip().str.lower()
        recent["_day"] = recent["GradeDate"].dt.normalize()
        recent["_chg"] = recent["_act"].isin(["down", "up"]).astype(int)
        recent = recent.sort_values(["_day", "_chg", "GradeDate"], ascending=[False, False, False], kind="mergesort")
        recent = recent.drop_duplicates(subset=["Firm"], keep="first").head(8)

        # 등급 점수 계산
        def grade_score(g):
            return GRADE_SCORE.get(str(g).lower().strip(), 3)

        recent["score"] = recent["ToGrade"].apply(grade_score)

        def _txt(v):
            return "" if (v is None or (isinstance(v, float) and np.isnan(v))) else str(v).strip()

        def _pos(v):
            f = safe_float(v)
            return f if (f is not None and f > 0) else None

        targets = []
        for _, row in recent.iterrows():
            targets.append({
                "firm": row["Firm"],
                "grade": _txt(row.get("ToGrade")),
                "from_grade": _txt(row.get("FromGrade")),
                "target": _pos(row.get("currentPriceTarget")),
                "prior_target": _pos(row.get("priorPriceTarget")),
                "action": row["_act"],
                "date": row["GradeDate"].strftime("%Y-%m-%d"),
                "score": int(row["score"]),
            })

        # 컨센서스 요약
        apt = info.get("targetMeanPrice") or info.get("targetMedianPrice")
        summary = {
            "mean": safe_float(info.get("targetMeanPrice")),
            "high": safe_float(info.get("targetHighPrice")),
            "low":  safe_float(info.get("targetLowPrice")),
            "recommendation": info.get("recommendationKey", ""),
            "num_analysts": info.get("numberOfAnalystOpinions"),
        }
        return {"targets": targets, "summary": summary}
    except Exception:
        return {"targets": [], "summary": {}}


# ── 시장 컨텍스트 & 이벤트 캘린더 ─────────────────────────
_MARKET_CACHE = {}   # market_kind → (timestamp, data)
_MARKET_TTL   = 600  # 10분 (지수는 빨리 안 바뀜)


def fetch_market_context(is_korean: bool) -> dict:
    """시장 인덱스(S&P/Nasdaq/VIX 또는 KOSPI/KOSDAQ/환율) 현재가·등락률."""
    key = 'KR' if is_korean else 'US'
    now = time.time()
    cached = _MARKET_CACHE.get(key)
    if cached and (now - cached[0]) < _MARKET_TTL:
        return cached[1]

    if is_korean:
        tickers_map = [
            ('KOSPI',   '^KS11'),
            ('KOSDAQ',  '^KQ11'),
            ('환율',     'KRW=X'),
        ]
    else:
        tickers_map = [
            ('S&P 500', '^GSPC'),
            ('Nasdaq',  '^IXIC'),
            ('VIX',     '^VIX'),
        ]

    result = {}
    for label, sym in tickers_map:
        try:
            t = yf.Ticker(sym)
            hist = t.history(period='5d', interval='1d', auto_adjust=False)
            if hist is None or hist.empty or len(hist) < 2:
                continue
            closes = hist['Close'].dropna()
            if len(closes) < 2:
                continue
            last = float(closes.iloc[-1])
            prev = float(closes.iloc[-2])
            if prev == 0 or pd.isna(last) or pd.isna(prev):
                continue
            chg_pct = (last - prev) / prev * 100
            result[label] = {
                'symbol':     sym,
                'value':      round(last, 2),
                'change_pct': round(chg_pct, 2),
            }
        except Exception as e:
            app.logger.debug(f"market context {sym}: {e}")

    _MARKET_CACHE[key] = (now, result)
    return result


def extended_hours_flag(current_price, regular_close, live, market_open, is_korean, session=None):
    """상단 현재가가 정규장 종가가 아닌 시간외(프리·애프터마켓, 국내 시간외·대체거래소) 체결가인가.
    live: 현재가가 실시간 시세(토스·네이버·Yahoo)이거나 일봉 끝에 붙은 시간외 봉에서 왔는가.
    정규장이 아닐 때 정규장 종가와 0.05% 이상이면서 최소 단위(1원 / 0.01달러) 이상 다르면 True.
    토스 응답에 세션 필드가 있으면(현재 토스 시세 응답에는 없음) 'extended' 는 작은 차이도 True, 'regular' 는 False."""
    if not live or market_open or not current_price or not regular_close:
        return False
    diff = abs(current_price - regular_close)
    if session == "regular":
        return False
    if session == "extended":
        return diff > 1e-9
    unit = 1.0 if is_korean else 0.01
    return diff >= unit - 1e-9 and diff / regular_close * 100 >= 0.05


def last_regular_session_date(is_korean, now=None, market=None):
    """가장 최근에 '끝난' 정규장 날짜 (시장 현지). 휴장일 · 미국 조기 폐장(13:00 ET)을 반영한다. market 은 일본 · 홍콩용."""
    m = market or ("KR" if is_korean else "US")
    now = market_hours._local(m, now)
    w = market_hours.session_window(m, now.date())
    return market_hours.prev_trading_day(m, now.date(), include=w is not None and (now.hour, now.minute) >= w[1])


def regular_session_close(df, is_korean, market_open, now=None, market=None):
    """일봉에서 '끝난 정규장'의 종가를 찾는다. 토스 일봉은 프리마켓·주간거래 체결로 다음 거래일 봉을 미리 만들 때가 있어
    마지막 봉 종가가 시간외 가격일 수 있다. → (정규장 종가, 그 전 종가, 끝에 시간외 봉이 붙었나, 정규장 봉 시각)"""
    n = len(df)
    last = (safe_float(df["Close"].iloc[-1]), safe_float(df["Close"].iloc[-2]) if n >= 2 else None, False, df.index[-1])
    if market_open or n == 0:
        return last
    try:
        sess = last_regular_session_date(is_korean, now, market)
        tz = market_hours.TZ[market or ("KR" if is_korean else "US")]
        idx = df.index
        if getattr(idx, "tz", None) is not None:
            idx = idx.tz_convert(tz)
        dates = [ts.date() for ts in idx]
        i = max((k for k, d in enumerate(dates) if d <= sess), default=None)
        if i is None or i == n - 1:
            return last
        return (safe_float(df["Close"].iloc[i]), safe_float(df["Close"].iloc[i - 1]) if i >= 1 else None, True, df.index[i])
    except Exception:
        return last


_CTX_REUSE_MAX_AGE = 12 * 3600    # 다른 화면이 받아 둔 캐시는 12시간까지 재사용 (주말·장 마감 뒤에도 마지막 값)


def _cached_quote(label_or_symbol):
    """이미 메모리에 있는 지수·환율 값만 찾는다 (외부 호출 없음).
    순서: 종목 상세 시장 컨텍스트 캐시(KR/US) → 홈 시황 대시보드 캐시. → {value, change_pct} | None"""
    now = time.time()
    names = {"S&P 500": ("S&P 500", "^GSPC"), "VIX": ("VIX", "^VIX"), "USD/KRW": ("환율", "KRW=X")}
    label, sym = names.get(label_or_symbol, (label_or_symbol, None))
    for key in ("US", "KR"):
        hit = _MARKET_CACHE.get(key)
        if hit and (now - hit[0]) < _CTX_REUSE_MAX_AGE:
            v = hit[1].get(label)
            if v and v.get("value") is not None:
                return {"value": v["value"], "change_pct": v.get("change_pct")}
    ov = _MARKET_OVERVIEW_CACHE
    if ov.get("data") and (now - ov["ts"]) < _CTX_REUSE_MAX_AGE:
        for it in ov["data"].get("indices") or []:
            if sym and it.get("symbol") == sym and it.get("value") is not None:
                return {"value": it["value"], "change_pct": it.get("change_pct")}
    return None


def _stock_sector_context(ticker, market):
    """섹터맵 스냅샷(메모리 → DB)에서 이 종목이 속한 섹터의 시총가중 등락률·상승/하락 수. 미매칭이면 None."""
    try:
        meta = (sector_map.universe().get(market) or {}).get(ticker)
        if not meta or not meta.get("sector"):
            return None
        snap = sector_map.get(market)
        if not snap:
            return None
        g = next((g for g in snap.get("groups") or [] if g.get("key") == meta["sector"]), None)
        if not g:
            return None
        return {"kind": "sector", "name": g.get("name"), "change_pct": g.get("change_pct"),
                "advancing": g.get("advancing_count"), "declining": g.get("declining_count"),
                "total": g.get("total_count"), "data_date": snap.get("data_date")}
    except Exception as e:
        app.logger.debug(f"[market_ctx] sector {ticker}: {e}")
        return None


def build_market_context(ticker, is_korean, stock_change_pct=None):
    """종목 상세 '시장 컨텍스트' 5줄 + 규칙 기반 '시장 분위기 요약'.
    기본 3줄은 fetch_market_context(10분 캐시), 추가 2줄은 이미 메모리·DB에 있는 값만 쓴다.
      - 미국 종목: S&P 500 · Nasdaq · VIX + USD/KRW 환율 + 소속 섹터
      - 한국 종목: KOSPI · KOSDAQ · 환율 + S&P 500 + 소속 섹터
    → (rows: {label: {...}}, mood: {tone, title, text} | None)"""
    base = fetch_market_context(is_korean)
    rows = dict(base)                      # 캐시 dict 를 건드리지 않게 복사
    if is_korean:
        sp = _cached_quote("S&P 500")
        if sp:
            rows["S&P 500"] = {"symbol": "^GSPC", **sp}
    else:
        fx = _cached_quote("USD/KRW")
        if not fx and _FX_CACHE.get("rate") and (time.time() - _FX_CACHE["ts"]) < _CTX_REUSE_MAX_AGE:
            fx = {"value": round(_FX_CACHE["rate"], 2), "change_pct": None}     # 모의투자 환율 캐시 (등락률 없음)
        if fx:
            rows["USD/KRW 환율"] = {"symbol": "KRW=X", "kind": "fx", **fx}
    sec = _stock_sector_context(ticker, "KR" if is_korean else "US")
    if sec:
        rows["소속 섹터"] = sec
    vix = (rows.get("VIX") or _cached_quote("VIX") or {}).get("value")
    if is_korean:
        idx_label = "KOSDAQ" if ticker.endswith(".KQ") else "KOSPI"
    else:
        idx_label = "S&P 500"
    idx = (rows.get(idx_label) or {}).get("change_pct")
    mood = market_mood(vix, idx_label, idx, sec, stock_change_pct)
    # 국채 금리·금·달러 흐름 1줄 (홈 시황 캐시 재사용)
    try:
        m = get_macro_snapshot(is_korean)
        line = macro_mod.macro_line(m.get("tnx"), m.get("gold"), m.get("dxy"), m.get("regime"))
    except Exception:
        line = None
    if line:
        mood = dict(mood) if mood else {"tone": "neutral", "title": "시장 분위기", "text": ""}
        mood["macro"] = line
        mood["macro_regime"] = (m.get("regime") or {}).get("regime")
    return rows, mood


def market_mood(vix, idx_label, idx_chg, sector, stock_chg):
    """VIX · 대표 지수 · 소속 섹터 · 종목 등락을 조합한 1~2줄 요약 (규칙 기반, AI 호출 없음).
    tone: danger | caution | good | info | neutral"""
    sec_chg = sector.get("change_pct") if sector else None
    sec_name = (sector or {}).get("name")
    f = lambda v: f"{'+' if v > 0 else ''}{v:.2f}%"
    if vix is not None and vix >= 30:
        return {"tone": "danger", "title": f"변동성 경계 (VIX {vix:.2f})",
                "text": "시장 전반 약세 구간, 신규 진입·추격 매수 주의"}
    if idx_chg is None:
        return None
    up, down = idx_chg >= 0.3, idx_chg <= -0.3
    strong = (sec_chg is not None and sec_chg > 0) or (sec_chg is None and stock_chg is not None and stock_chg > 0)
    if down and strong:
        who = f"소속 섹터({sec_name} {f(sec_chg)})" if sec_chg is not None else f"종목({f(stock_chg)})"
        return {"tone": "info", "title": "시장 대비 상대 강세",
                "text": f"{idx_label} {f(idx_chg)} 약세장 속에서도 {who} 방어력 양호"}
    if vix is not None and vix >= 20 and down:
        return {"tone": "caution", "title": f"변동성 확대 (VIX {vix:.2f})",
                "text": f"{idx_label} {f(idx_chg)} 약세, 분할 접근·손절 기준 점검"}
    if up and sec_chg is not None and sec_chg > 0:
        return {"tone": "good", "title": "우호적 시장 환경",
                "text": f"지수({idx_label} {f(idx_chg)})와 소속 섹터({sec_name} {f(sec_chg)})가 함께 강세 흐름"}
    if down and sec_chg is not None and sec_chg < 0:
        return {"tone": "caution", "title": "동반 약세",
                "text": f"지수({idx_label} {f(idx_chg)})와 소속 섹터({sec_name} {f(sec_chg)})가 함께 하락, 보수적 접근"}
    if up and sec_chg is not None and sec_chg < 0:
        return {"tone": "neutral", "title": "섹터 소외",
                "text": f"지수({idx_label} {f(idx_chg)})는 올랐지만 소속 섹터({sec_name} {f(sec_chg)})는 약세"}
    if up:
        return {"tone": "good", "title": "지수 강세", "text": f"{idx_label} {f(idx_chg)} 상승 흐름"}
    if down:
        return {"tone": "caution", "title": "지수 약세", "text": f"{idx_label} {f(idx_chg)} 하락, 보수적 접근"}
    return {"tone": "neutral", "title": "보합권", "text": f"{idx_label} {f(idx_chg)}, 뚜렷한 방향성 없는 시장"}


def _norm_dt(d):
    """다양한 타입(timestamp/int/datetime/str)을 tz-naive Timestamp 로 통일."""
    if d is None:
        return None
    try:
        if isinstance(d, (int, float)):
            return pd.Timestamp(d, unit='s')
        ts = pd.Timestamp(d)
        if ts.tz is not None:
            ts = ts.tz_localize(None)
        return ts
    except Exception:
        return None


# ── 매크로 이벤트 스케줄 (FOMC / CPI / 한국 금통위) ──
# 2026년 일정 (필요 시 매년 업데이트)
_FOMC_DATES = [
    "2026-01-28", "2026-03-18", "2026-04-29", "2026-06-17",
    "2026-07-29", "2026-09-16", "2026-11-04", "2026-12-16",
]
_CPI_DATES = [   # 미국 노동통계국 CPI 발표 (월간)
    "2026-01-13", "2026-02-11", "2026-03-11", "2026-04-14",
    "2026-05-13", "2026-06-10", "2026-07-15", "2026-08-12",
    "2026-09-10", "2026-10-15", "2026-11-12", "2026-12-10",
]
_BOK_DATES = [   # 한국 금통위
    "2026-01-22", "2026-02-26", "2026-04-09", "2026-05-28",
    "2026-07-09", "2026-08-27", "2026-10-22", "2026-11-26",
]
# 한국 분기/반기/사업 보고서 마감일
_KR_REPORT_DATES = [
    ("2026-03-31", "사업보고서 마감"),
    ("2026-05-15", "1분기 보고서 마감"),
    ("2026-08-14", "반기 보고서 마감"),
    ("2026-11-14", "3분기 보고서 마감"),
]


def _add_macro_events(events: list, is_kr: bool, today: pd.Timestamp) -> None:
    """매크로/시장 이벤트 추가 (가까운 1개씩만 부착)."""
    def _push_first(dates: list, icon: str, label: str, window_days: int):
        for d_str in dates:
            ts = pd.Timestamp(d_str)
            days = (ts.normalize() - today).days
            if 0 <= days <= window_days:
                events.append({
                    'type':  'macro', 'icon': icon, 'label': label,
                    'date':  d_str, 'days': int(days),
                })
                return

    # FOMC (모든 주식에 영향 - 미국 금리)
    _push_first(_FOMC_DATES, '🏦', 'FOMC 회의 (미국 금리)', 90)

    if is_kr:
        # 한국 금통위
        _push_first(_BOK_DATES, '🏦', '한국 금통위 (기준금리)', 90)
        # 분기 보고서 마감 (가장 가까운 것)
        for d_str, label in _KR_REPORT_DATES:
            ts = pd.Timestamp(d_str)
            days = (ts.normalize() - today).days
            if 0 <= days <= 60:
                events.append({
                    'type':  'filing', 'icon': '📑', 'label': label,
                    'date':  d_str, 'days': int(days),
                })
                break
    else:
        # 미국 CPI 발표
        _push_first(_CPI_DATES, '📊', '미국 CPI 발표', 45)


def fetch_upcoming_events(stock, info: dict, ticker: str = "") -> list:
    """다음 실적 발표 / 배당 / 매크로 이벤트 (여러 소스 시도)."""
    events = []
    today = pd.Timestamp.utcnow().tz_localize(None).normalize()
    is_kr = ticker.endswith(".KS") or ticker.endswith(".KQ")
    next_earnings_ts = None

    # ── 1) get_earnings_dates ──
    try:
        ed = stock.get_earnings_dates(limit=12)
        if ed is not None and not ed.empty:
            for d in ed.index:
                ts = _norm_dt(d)
                if ts is None:
                    continue
                if ts.normalize() >= today and (next_earnings_ts is None or ts < next_earnings_ts):
                    next_earnings_ts = ts
            app.logger.debug(f"[events] get_earnings_dates → next={next_earnings_ts}")
    except Exception as e:
        app.logger.warning(f"[events] get_earnings_dates failed: {e}")

    # ── 2) stock.calendar (Earnings Date) ──
    if next_earnings_ts is None:
        try:
            cal = stock.calendar
            if cal is not None:
                # pandas DataFrame 또는 dict 둘 다 처리
                edates = None
                if hasattr(cal, 'get'):
                    edates = cal.get('Earnings Date') or cal.get('earnings_date')
                elif hasattr(cal, 'loc'):
                    try: edates = cal.loc['Earnings Date'].tolist()
                    except Exception: pass
                if edates:
                    if not isinstance(edates, (list, tuple)):
                        edates = [edates]
                    for d in edates:
                        ts = _norm_dt(d)
                        if ts and ts.normalize() >= today:
                            if next_earnings_ts is None or ts < next_earnings_ts:
                                next_earnings_ts = ts
                    app.logger.debug(f"[events] calendar → next={next_earnings_ts}")
        except Exception as e:
            app.logger.warning(f"[events] calendar failed: {e}")

    # ── 3) info 에 있는 earningsTimestamp / earningsDate ──
    if next_earnings_ts is None:
        try:
            for key in ('earningsTimestamp', 'earningsTimestampStart',
                        'earningsTimestampEnd', 'earningsDate'):
                v = info.get(key)
                if v:
                    ts = _norm_dt(v)
                    if ts and ts.normalize() >= today:
                        if next_earnings_ts is None or ts < next_earnings_ts:
                            next_earnings_ts = ts
                        break
            app.logger.debug(f"[events] info → next={next_earnings_ts}")
        except Exception as e:
            app.logger.warning(f"[events] info earnings failed: {e}")

    if next_earnings_ts is not None:
        days = (next_earnings_ts.normalize() - today).days
        if 0 <= days <= 180:
            events.append({
                'type':  'earnings',
                'icon':  '📊',
                'label': '실적 발표',
                'date':  next_earnings_ts.strftime('%Y-%m-%d'),
                'days':  int(days),
            })

    # ── 배당락일 ──
    try:
        ex_div = info.get('exDividendDate')
        ts = _norm_dt(ex_div)
        if ts is not None:
            days = (ts.normalize() - today).days
            if 0 <= days <= 365:
                events.append({
                    'type':  'dividend',
                    'icon':  '💰',
                    'label': '배당락일',
                    'date':  ts.strftime('%Y-%m-%d'),
                    'days':  int(days),
                })
    except Exception as e:
        app.logger.warning(f"[events] ex-dividend failed: {e}")

    # ── 배당 지급일 ──
    try:
        div_pay = info.get('dividendDate') or info.get('lastDividendDate')
        ts = _norm_dt(div_pay)
        if ts is not None:
            days = (ts.normalize() - today).days
            if 0 <= days <= 180:
                events.append({
                    'type':  'dividend-pay',
                    'icon':  '💵',
                    'label': '배당 지급일',
                    'date':  ts.strftime('%Y-%m-%d'),
                    'days':  int(days),
                })
    except Exception as e:
        app.logger.warning(f"[events] dividend pay failed: {e}")

    # ── 매크로 이벤트 (FOMC / CPI / 금통위 / 보고서 마감) ──
    try:
        _add_macro_events(events, is_kr, today)
    except Exception as e:
        app.logger.warning(f"[events] macro events failed: {e}")

    events.sort(key=lambda e: e.get('days', 999))
    return events[:7]   # 너무 많으면 잘림 (가까운 7개만)


_KR_NEWS_CACHE = {}
_KR_NEWS_TTL = 600        # 10분


def fetch_kr_news(krx_code, limit=8):
    """한국 종목 뉴스: 네이버 모바일 API (한글 기사라 번역 불필요). 10분 캐시.

    yfinance 1.3.0 의 stock.news 는 Yahoo 가 /xhr/ncp 를 폐기해 404 로 항상 빈 목록이다.
    """
    return _ttl_cached(
        _KR_NEWS_CACHE, krx_code, _KR_NEWS_TTL, 120,
        is_empty=lambda v: not v,
        fetch=lambda: _fetch_kr_news_uncached(krx_code, limit),
    )


def _fetch_kr_news_uncached(krx_code, limit=8):
    import html as _html
    try:
        r = requests.get(
            f"https://m.stock.naver.com/api/news/stock/{krx_code}?pageSize={limit}&page=1",
            headers={"User-Agent": "Mozilla/5.0", "Referer": "https://m.stock.naver.com/"},
            timeout=8,
        )
        if r.status_code != 200:
            app.logger.warning(f"[kr_news] {krx_code} → {r.status_code}")
            return []
        out = []
        for group in r.json() or []:
            # 같은 사건의 기사 묶음 → 대표 기사 1건만
            items = (group or {}).get("items") or []
            if not items:
                continue
            it = items[0]
            title = _html.unescape(re.sub(r"<[^>]+>", "", it.get("titleFull") or it.get("title") or "")).strip()
            if not title:
                continue
            desc = _html.unescape(re.sub(r"<[^>]+>", "", it.get("body") or "")).strip()[:200]
            dt = str(it.get("datetime") or "")          # YYYYMMDDHHMM
            pub = f"{dt[0:4]}-{dt[4:6]}-{dt[6:8]} {dt[8:10]}:{dt[10:12]}" if len(dt) >= 12 else ""
            url = it.get("mobileNewsUrl") or (
                f"https://n.news.naver.com/mnews/article/{it.get('officeId')}/{it.get('articleId')}"
                if it.get("officeId") and it.get("articleId") else "")
            out.append({"title": title, "title_orig": title, "desc": desc, "pub": pub,
                        "url": url, "provider": it.get("officeName") or ""})
            if len(out) >= limit:
                break
        return out
    except Exception as e:
        app.logger.warning(f"[kr_news] {krx_code}: {e}")
        return []


# 느린 외부 호출(AI 등)을 시간 예산 안에서만 기다리기 위한 공용 실행기.
# 예산을 넘긴 작업은 버리지 않고 끝까지 돌아 각자의 캐시를 채운다 → 다음 조회에서 바로 쓰인다.
from concurrent.futures import ThreadPoolExecutor as _BgTPE
_BG_EXEC = _BgTPE(max_workers=6, thread_name_prefix="bg-extra")


def fetch_news(stock):
    try:
        news_list = stock.news or []
        raw = []
        for item in news_list[:8]:
            c = item.get("content", {})
            if not c:
                continue
            title = c.get("title", "")
            desc  = c.get("description") or c.get("summary", "")
            desc  = re.sub(r"<[^>]+>", "", desc or "")[:200]
            pub   = c.get("pubDate", "") or c.get("displayTime", "")
            url   = ""
            cu = c.get("canonicalUrl") or c.get("clickThroughUrl") or {}
            if isinstance(cu, dict):
                url = cu.get("url", "")
            provider = ""
            pv = c.get("provider", {})
            if isinstance(pv, dict):
                provider = pv.get("displayName", "")
            if title:
                raw.append({"title": title, "desc": desc, "pub": pub[:10], "url": url, "provider": provider})

        if not raw:
            return []

        # 제목 + 설명 번역 (AI 일괄 → Google → 원문)
        # 번역은 종목 통합 AI 호출(get_stock_insight)에서 기사별로 한 번만 하고 영구 캐시한다
        titles, descs = [r["title"] for r in raw], [r["desc"] for r in raw]

        return [
            {**r, "title": titles[i], "title_orig": r["title"], "desc": descs[i]}
            for i, r in enumerate(raw)
        ]
    except Exception:
        return []



# ── DCF 입력 ──────────────────────────────────────────────
# 재무제표 6시간 보관은 services/analyze_data.py (stock = StockData) 가 맡는다. DCF 계산 자체는 순수 수학이라
# 매 요청마다 실시간 가격으로 재계산한다(역산 성장률이 현재가를 반영해야 함).
def _get_financials(stock):
    """연간 재무제표 3종 → (income_stmt, cashflow, balance_sheet). 받지 못한 것은 None."""
    out = []
    for name in ("income_stmt", "cashflow", "balance_sheet"):
        try:
            out.append(getattr(stock, name))
        except Exception:
            out.append(None)
    return tuple(out)


def _get_consensus_rev_growth(stock):
    """애널리스트 '내년(+1y)' 매출 성장률 컨센서스(소수). 없으면 None.

    info.revenueGrowth 는 최근 분기 실적의 전년 대비 성장률이라 컨센서스가 아니다.
    """
    g = None
    try:
        re_df = stock.revenue_estimate
        if re_df is not None and not re_df.empty and "growth" in re_df.columns:
            for row in ("+1y", "0y"):
                if row in re_df.index:
                    g = safe_float(re_df.loc[row, "growth"])
                    if g is not None:
                        break
    except Exception:
        g = None
    return g


_RF_CACHE = {"ts": 0.0, "value": None}
_RF_TTL   = 60 * 60 * 12          # 12시간

def _get_risk_free_rate(currency):
    """무위험수익률. 미국은 홈 시황 캐시의 실시간 10년물(^TNX / 100, 2%~7% 클램핑), 없으면 12시간 캐시 조회, 그래도 없으면 4.5%.
    한국은 yfinance 미제공 → None(모듈 기본가정 사용)."""
    if currency == "KRW":
        return None
    tnx = (get_macro_snapshot(False) or {}).get("tnx")
    if tnx and tnx.get("value"):
        return macro_mod.risk_free_from_tnx(tnx)[0]
    now = time.time()
    if _RF_CACHE["value"] and (now - _RF_CACHE["ts"]) < _RF_TTL:
        return _RF_CACHE["value"]
    try:
        h = yf.Ticker("^TNX").history(period="5d")
        if h is not None and not h.empty:
            v = float(h["Close"].iloc[-1]) / 100
            if 0.001 < v < 0.15:
                v = macro_mod.risk_free_from_tnx(v * 100)[0]
                _RF_CACHE.update(ts=now, value=v)
                return v
    except Exception:
        pass
    return _RF_CACHE["value"] or macro_mod.RF_DEFAULT


# ── Groq 응답 캐시 (rate limit 회피) ──

# ── AI 모델 선택 ──────────────────────────────────────────────────────────────
# 모델 이름을 코드에 고정하면 제공사가 모델을 종료할 때 AI 기능이 조용히 전부 멈춘다
# (2026-08 Groq Llama 3.x 종료, Gemini 2.5 도 종료 일정). 그래서
#   1) 환경변수 GEMINI_MODELS / GROQ_MODELS (콤마 구분) 가 있으면 그대로 쓰고
#   2) 없으면 각 제공사의 모델 목록 API 로 "지금 쓸 수 있는" 모델을 골라 6시간 캐시하고
#   3) 목록 조회도 실패하면 아래 기본 목록을 쓴다.
# 요약·번역·짧은 해설 위주라 빠르고 무료 한도가 넉넉한 Flash-Lite 를 먼저 쓴다
# (2026-12: gemini-2.5-flash 종료 예정 제외 · Groq Llama 3.x 무료 플랜 종료 → qwen 프리뷰 · gpt-oss-20b)
_GEMINI_FALLBACK_MODELS = ["gemini-flash-lite-latest", "gemini-flash-latest",
                           "gemini-3.5-flash-lite", "gemini-2.5-flash-lite"]
_GROQ_FALLBACK_MODELS   = ["openai/gpt-oss-120b", "qwen/qwen3.8-27b", "openai/gpt-oss-20b"]
_AI_MODEL_CACHE = {}          # provider → (ts, [모델 이름 — gemini 는 목록 API 원본, 티어별로 _pick_gemini_models], source)
_AI_MODEL_TTL = 6 * 3600
_AI_LAST_ERROR = {}           # provider → (ts, message)  (진단용, 키 값은 넣지 않음)


_AI_LAST_OK = {}              # provider → ts (마지막 성공)


def _ai_note_error(provider, msg):
    _AI_LAST_ERROR[provider] = (time.time(), str(msg)[:300])


def _ai_note_ok(provider):
    _AI_LAST_OK[provider] = time.time()


def _ai_error_kind(msg):
    """오류 문구 → 화면에 보여줄 분류 (키 값·원문은 노출하지 않는다)."""
    m = (msg or "").lower()
    if "http 401" in m or "http 403" in m or "api key" in m or "api_key" in m or "permission" in m:
        return "auth"
    if "http 429" in m or "quota" in m or "rate" in m or "exhausted" in m:
        return "quota"
    if "http 404" in m or "not found" in m or "decommission" in m or "deprecat" in m:
        return "model"
    if "timeout" in m or "connection" in m or "proxy" in m:
        return "network"
    return "unknown"


def _backup_ai_configured():
    return bool(os.environ.get("AI_BACKUP_BASE_URL", "").strip() and os.environ.get("AI_BACKUP_API_KEY", "").strip()
                and any(m.strip() for m in os.environ.get("AI_BACKUP_MODEL", "").split(",")))


def _has_any_ai_key():
    """AI 공급자가 하나라도 설정됐는지: GEMINI_API_KEY · GROQ_API_KEY · 또는 AI_BACKUP_BASE_URL + _API_KEY + _MODEL."""
    return bool(os.environ.get("GEMINI_API_KEY", "").strip() or os.environ.get("GROQ_API_KEY", "").strip()
                or _backup_ai_configured())


def _ai_status():
    """화면용 AI 상태 요약: ok / no_key / auth / quota / model / network / unknown."""
    providers = [p for p, env in (("gemini", "GEMINI_API_KEY"), ("groq", "GROQ_API_KEY"))
                 if os.environ.get(env, "").strip()]
    if _backup_ai_configured():
        providers.append("backup")
    if not providers:
        return {"state": "no_key", "providers": []}
    last_ok = max((_AI_LAST_OK.get(p, 0) for p in providers), default=0)
    last_err = max((_AI_LAST_ERROR.get(p, (0, ""))  for p in providers), key=lambda x: x[0], default=(0, ""))
    if last_ok and last_ok >= last_err[0]:
        return {"state": "ok", "providers": providers}
    if not last_err[0]:
        return {"state": "ok", "providers": providers}      # 아직 호출 기록 없음
    return {"state": _ai_error_kind(last_err[1]), "providers": providers}


def _pick_gemini_models(names, tier="fast"):
    """정식 Flash 계열(gemini-<버전>-flash[-lite])만 → 같은 종류 안에선 최신 버전 먼저, 상위 3개 + 별칭(-latest) 보험.
    tier="fast"(기본 — 기업 소개 · 뉴스 요약 등): Flash-Lite 우선(빠르고 한도 넉넉) → Flash.
    tier="smart"(bot_assess 등 핵심 매매 판정): 정식 Flash 우선 → Flash-Lite."""
    smart = tier == "smart"
    picked = []
    for n in names:
        m = re.fullmatch(r"gemini-(\d+(?:\.\d+)?)-flash(-lite)?", n)
        if m:
            lite = bool(m.group(2))
            picked.append(((1 if lite else 0) if smart else (0 if lite else 1), -float(m.group(1)), n))
    picked.sort()
    out = [n for _, _, n in picked][:3]
    # 별칭(-latest)이 있으면 마지막 보험으로
    aliases = ("gemini-flash-latest", "gemini-flash-lite-latest") if smart else ("gemini-flash-lite-latest", "gemini-flash-latest")
    out += [n for n in aliases if n in names and n not in out]
    return out


def _tier_order(models, tier="fast"):
    """고정 목록(기본 목록)의 티어 순서: smart 면 Flash-Lite 가 아닌 모델을 앞으로 (안정 정렬). fast 는 그대로."""
    if tier != "smart":
        return list(models)
    return sorted(models, key=lambda n: "lite" in n)


def _pick_groq_models(ids):
    """대화용 모델만, 큰 모델 우선."""
    ids = [i for i in ids if not re.search(r"whisper|guard|tts|playai|compound|prompt|embed|vision|orpheus", i, re.I)]
    order = [r"gpt-oss-120b", r"qwen", r"llama.*70b", r"llama-4", r"gpt-oss-20b", r"llama.*(8b|instant)"]
    out = []
    for pat in order:
        for i in ids:
            if re.search(pat, i, re.I) and i not in out:
                out.append(i)
    return out[:3]


def _ai_models(provider, api_key, tier="fast"):
    """공급자 모델 순서. 환경변수 GEMINI_MODELS / GROQ_MODELS 가 있으면 그 순서 그대로 (티어 무시).
    gemini 는 목록 API 원본 이름을 캐시하고 tier 마다 _pick_gemini_models 로 고른다."""
    env = os.environ.get("GEMINI_MODELS" if provider == "gemini" else "GROQ_MODELS", "").strip()
    if env:
        return [m.strip() for m in env.split(",") if m.strip()]
    hit = _AI_MODEL_CACHE.get(provider)
    if not (hit and (time.time() - hit[0]) < _AI_MODEL_TTL):
        _ai_discover(provider, api_key)
        hit = _AI_MODEL_CACHE.get(provider)
    names, source = hit[1], hit[2]
    if provider == "gemini":
        return (_pick_gemini_models(names, tier) if source == "discovered" else _tier_order(names, tier)) \
            or _tier_order(_GEMINI_FALLBACK_MODELS, tier)
    return list(names)


def _ai_discover(provider, api_key):
    """모델 목록 API 1회 → _AI_MODEL_CACHE (6시간). gemini 는 원본 이름, groq 는 골라 둔 목록."""
    models, source = [], "fallback"
    try:
        if provider == "gemini":
            r = requests.get("https://generativelanguage.googleapis.com/v1beta/models",
                             params={"key": api_key, "pageSize": 200}, timeout=10)
            if r.status_code == 200:
                names = [m.get("name", "").split("/", 1)[-1] for m in r.json().get("models", [])
                         if "generateContent" in (m.get("supportedGenerationMethods") or [])]
                models = names if _pick_gemini_models(names) else []
            else:
                _ai_note_error(provider, f"models list HTTP {r.status_code}: {r.text[:150]}")
        else:
            r = requests.get("https://api.groq.com/openai/v1/models",
                             headers={"Authorization": f"Bearer {api_key}"}, timeout=10)
            if r.status_code == 200:
                ids = [m.get("id", "") for m in r.json().get("data", []) if m.get("active", True)]
                models = _pick_groq_models(ids)
            else:
                _ai_note_error(provider, f"models list HTTP {r.status_code}: {r.text[:150]}")
        if models:
            source = "discovered"
    except Exception as e:
        _ai_note_error(provider, f"models list {type(e).__name__}: {e}")
    if not models:
        models = list(_GEMINI_FALLBACK_MODELS if provider == "gemini" else _GROQ_FALLBACK_MODELS)
    _AI_MODEL_CACHE[provider] = (time.time(), models, source)
    app.logger.info(f"[ai] {provider} models ({source}): "
                    f"{_pick_gemini_models(models) if (provider == 'gemini' and source == 'discovered') else models}")
    return models


# 한자 정규식 (CJK 통합 한자 + 확장 A + 호환 한자)
_HANJA_RE = re.compile(r"[㐀-䶿一-鿿豈-﫿]")

# 자주 등장하는 한자 → 한글 (보험용 후처리)
_HANJA_MAP = {
    "倉庫": "창고", "賣出": "매출", "賣買": "매매", "投資": "투자",
    "經濟": "경제", "産業": "산업", "企業": "기업", "電子商去來": "전자상거래",
    "電子商": "전자상", "販賣": "판매", "會員": "회원", "專用": "전용",
    "收益": "수익", "利益": "이익", "市場": "시장", "競爭": "경쟁",
    "成長": "성장", "增加": "증가", "減少": "감소", "業界": "업계",
    "供給": "공급", "需要": "수요", "金融": "금융", "證券": "증권",
    "株式": "주식", "株價": "주가", "去來": "거래", "報告": "보고",
    "發表": "발표", "豫想": "예상", "戰略": "전략", "技術": "기술",
    "革新": "혁신", "規制": "규제", "海外": "해외",
    "國內": "국내", "全世界": "전세계", "世界": "세계",
}


def _strip_hanja(text: str, label: str = "") -> str:
    """한자가 섞여 있으면 일반 매핑으로 변환 + 남은 한자는 로그."""
    if not text:
        return text
    if not _HANJA_RE.search(text):
        return text
    cleaned = text
    for hanja, hangul in _HANJA_MAP.items():
        cleaned = cleaned.replace(hanja, hangul)
    # 잔여 한자 카운트 로깅 (디버깅용)
    remaining = _HANJA_RE.findall(cleaned)
    if remaining:
        try:
            app.logger.warning(
                f"[hanja-detected] {label}: {len(remaining)} chars left -> {''.join(remaining[:30])}"
            )
        except Exception:
            pass
        # 남은 한자도 제거 (괄호 등은 살리고)
        cleaned = _HANJA_RE.sub("", cleaned)
    return cleaned


def _strip_hanja_deep(obj, label=""):
    """JSON 파싱 결과(dict · list · str 중첩)의 문자열 값에 _strip_hanja 를 재귀 적용. 키 · 숫자 · bool 은 그대로."""
    if isinstance(obj, str):
        return _strip_hanja(obj, label=label)
    if isinstance(obj, list):
        return [_strip_hanja_deep(v, label) for v in obj]
    if isinstance(obj, dict):
        return {k: _strip_hanja_deep(v, label) for k, v in obj.items()}
    return obj


_THINK_RE = re.compile(r"<think>.*?</think>", re.S)


def _strip_think(text):
    """추론 모델(qwen3 등)이 본문에 섞는 <think>...</think> 제거."""
    return _THINK_RE.sub("", text).strip() if (text and "<think>" in text) else text


def _extract_json_obj(text):
    """<think> 제거 → 첫 '{' ~ 마지막 '}' → json.loads → dict 면 반환, 아니면 None."""
    try:
        t = _strip_think(text or "")
        obj = json.loads(t[t.index("{"): t.rindex("}") + 1])
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


# ── AI 공급자 호출 (공통) ────────────────────────────────────────────────────
# 순서: Gemini(주력) → Groq → (선택) OpenAI 호환 백업(AI_BACKUP_*). 한도(429)·5xx·타임아웃이면 다음으로.
# 429 를 받은 모델은 다시 두드리지 않는다: 분당 한도면 잠시, 일일 한도면 리셋 시각까지 건너뛴다.
# (예전엔 429 마다 같은 모델 2번 재시도 + 모델 4개 순회 → 논리 호출 1번이 실제 요청 최대 8번이었다)
_AI_COOLDOWN = {}           # (provider, model) → (until_ts, status)
_AI_LAST_MODEL = threading.local()   # 이 스레드에서 마지막으로 성공한 "provider/model" (캐시 model_used 기록용)
_AI_COOLDOWN_LOCK = threading.Lock()


def _ai_log(ticker, task, cache_hit, provider, model, latency_ms, status):
    """원인 추적용 한 줄 로그. 분당(429_rpm)/일일(429_rpd) 한도를 구분해 남긴다."""
    app.logger.info(f"[AI] ticker={ticker or '-'} task={task} cache_hit={'true' if cache_hit else 'false'} "
                    f"provider={provider} model={model or '-'} latency_ms={int(latency_ms)} status={status}")


def _next_pacific_midnight_ts():
    """Gemini 일일 한도는 미국 태평양 자정에 리셋된다."""
    try:
        from zoneinfo import ZoneInfo
        from datetime import timedelta as _td
        now = datetime.now(ZoneInfo("America/Los_Angeles"))
        nxt = (now + _td(days=1)).replace(hour=0, minute=1, second=0, microsecond=0)
        return nxt.timestamp()
    except Exception:
        return time.time() + 3600


def _classify_429(body, headers):
    """429 응답 → ('429_rpd' | '429_rpm', 쉬어야 할 초)."""
    t = (body or "").lower()
    daily = any(k in t for k in ("perday", "per day", "per_day", "requests per day", "(rpd)", "rpd", "daily"))
    if daily:
        return "429_rpd", None
    try:
        ra = float((headers or {}).get("retry-after") or 0)
    except (TypeError, ValueError):
        ra = 0
    return "429_rpm", max(20.0, min(ra or 60.0, 300.0))


def _cooldown_set(provider, model, status, seconds=None, until=None):
    with _AI_COOLDOWN_LOCK:
        _AI_COOLDOWN[(provider, model)] = (until or time.time() + (seconds or 60), status)


def _cooldown_active(provider, model):
    with _AI_COOLDOWN_LOCK:
        hit = _AI_COOLDOWN.get((provider, model))
        if hit and hit[0] > time.time():
            return hit[1]
        return None


_AI_HTTP = threading.local()


def _ai_http():
    """스레드당 requests.Session 1개 재사용 (gthread 8개 — 세션을 스레드끼리 공유하지 않는다)."""
    s = getattr(_AI_HTTP, "s", None)
    if s is None:
        s = _AI_HTTP.s = requests.Session()
    return s


def _gemini_once(api_key, model, system_msg, user_msg, max_tokens, temperature, json_mode, timeout,
                 response_schema=None):
    """Gemini 1회 호출 → (text, status, http_status, body, headers).
    json_mode + response_schema 면 generationConfig.responseSchema (Structured Output).
    400 이 모르는/지원 안 하는 선택 파라미터 때문이면 그 키만 빼고 다시 (최대 4회): thinkingConfig · temperature · responseSchema."""
    gen_cfg = {"temperature": temperature, "maxOutputTokens": max(max_tokens, 256),
               "thinkingConfig": {"thinkingBudget": 0}}
    if json_mode:
        gen_cfg["responseMimeType"] = "application/json"
        if response_schema:
            gen_cfg["responseSchema"] = response_schema
    for _ in range(4):
        resp = _ai_http().post(
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
            params={"key": api_key},
            json={"system_instruction": {"parts": [{"text": system_msg}]},
                  "contents": [{"role": "user", "parts": [{"text": user_msg}]}],
                  "generationConfig": gen_cfg},
            timeout=timeout)
        if resp.status_code != 400:
            break
        low = resp.text.lower()
        if "thinking" in low and "thinkingConfig" in gen_cfg:
            gen_cfg.pop("thinkingConfig"); continue
        if "temperature" in low and "temperature" in gen_cfg:
            gen_cfg.pop("temperature"); continue
        if "schema" in low and "responseSchema" in gen_cfg:
            gen_cfg.pop("responseSchema"); continue
        break
    if resp.status_code != 200:
        return None, None, resp.status_code, resp.text[:400], resp.headers
    data = resp.json()
    cands = data.get("candidates") or []
    parts = ((cands[0].get("content") or {}).get("parts") or []) if cands else []
    text = "".join(p.get("text", "") for p in parts).strip()
    return (text or None), ("ok" if text else "error"), 200, "" if text else str(data)[:300], resp.headers


def _openai_compat_once(base_url, api_key, model, system_msg, user_msg, max_tokens, temperature,
                        json_mode, timeout, response_schema=None):
    """OpenAI 호환 Chat Completions 1회 호출 (Groq / 백업 공급자). response_schema 는 쓰지 않음(json_object 만).
    추론 계열(gpt-oss · qwen3)은 출력 한도를 넉넉히, 본문에 섞인 <think>…</think> 는 지운다."""
    ml = (model or "").lower()
    is_reasoning = "gpt-oss" in ml or "qwen3" in ml or "qwq" in ml
    body = {"model": model,
            "messages": [{"role": "system", "content": system_msg},
                         {"role": "user", "content": user_msg}],
            "temperature": temperature,
            # 추론 모델은 생각 토큰도 출력 한도에 포함 → 넉넉히
            "max_tokens": max_tokens * 3 if is_reasoning else max_tokens}
    if is_reasoning:
        body["reasoning_effort"] = "low"
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    for _ in range(3):      # 모르는 선택 파라미터면 빼고 재시도
        resp = _ai_http().post(f"{base_url.rstrip('/')}/chat/completions",
                             headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                             json=body, timeout=timeout)
        low = resp.text.lower() if resp.status_code == 400 else ""
        if "reasoning" in low and "reasoning_effort" in body:
            body.pop("reasoning_effort"); continue
        if "response_format" in low and "response_format" in body:
            body.pop("response_format"); continue
        break
    if resp.status_code != 200:
        return None, None, resp.status_code, resp.text[:400], resp.headers
    data = resp.json()
    ch = data.get("choices") or []
    text = ((ch[0].get("message") or {}).get("content") or "").strip() if ch else ""
    text = _strip_think(text) or ""
    return (text or None), ("ok" if text else "error"), 200, "" if text else str(data)[:300], resp.headers


def _ai_providers(tier="fast"):
    """설정된 공급자 목록 [(이름, 호출함수, 모델들)]. tier 는 Gemini 모델 순서에만 쓴다."""
    out = []
    g = os.environ.get("GEMINI_API_KEY", "").strip()
    if g:
        out.append(("gemini", lambda m, *a, **k: _gemini_once(g, m, *a, **k), _ai_models("gemini", g, tier)))
    q = os.environ.get("GROQ_API_KEY", "").strip()
    if q:
        out.append(("groq", lambda m, *a, **k: _openai_compat_once("https://api.groq.com/openai/v1", q, m, *a, **k),
                    _ai_models("groq", q, tier)))
    bu, bk = os.environ.get("AI_BACKUP_BASE_URL", "").strip(), os.environ.get("AI_BACKUP_API_KEY", "").strip()
    bm = [m.strip() for m in os.environ.get("AI_BACKUP_MODEL", "").split(",") if m.strip()]
    if bu and bk and bm:
        out.append(("backup", lambda m, *a, **k: _openai_compat_once(bu, bk, m, *a, **k), bm))
    return out


_AI_PARSE_RETRY_MAX = 2      # 응답은 왔는데 JSON 이 깨졌을 때 다음 모델로 더 시도하는 횟수 (논리 호출 1번당)


def _ai_chat(system_msg, user_msg, max_tokens=800, temperature=0.4, label="generic",
             ticker=None, json_mode=False, timeout=25, tier="fast", response_schema=None, _parse=None):
    """모든 AI 기능의 공통 진입점. 공급자/모델을 차례로 시도하고 텍스트(또는 None)를 돌려준다.
    tier: "fast"(기본) | "smart" — Gemini 모델 순서. response_schema: json_mode 일 때 Gemini responseSchema.
    _parse(내부용, _ai_json): 성공 응답을 변환 — None 이면 '파싱 실패'로 보고 다음 모델로 (최대 _AI_PARSE_RETRY_MAX 번 더)."""
    task = label.split(":")[0]
    parse_fails = 0
    for provider, call, models in _ai_providers(tier):
        for model in models:
            if _cooldown_active(provider, model):
                continue
            t0 = time.time()
            try:
                text, status, http, body, headers = call(model, system_msg, user_msg, max_tokens,
                                                         temperature, json_mode, timeout,
                                                         **({"response_schema": response_schema} if response_schema else {}))
            except requests.exceptions.Timeout:
                _ai_log(ticker, task, False, provider, model, (time.time() - t0) * 1000, "error")
                _ai_note_error(provider, f"{model} timeout")
                _cooldown_set(provider, model, "error", seconds=30)
                continue
            except Exception as e:
                _ai_log(ticker, task, False, provider, model, (time.time() - t0) * 1000, "error")
                _ai_note_error(provider, f"{model} {type(e).__name__}: {e}")
                continue
            ms = (time.time() - t0) * 1000
            if status == "ok":
                if _parse is not None:
                    val = _parse(text)
                    if val is None:
                        parse_fails += 1
                        _ai_log(ticker, task, False, provider, model, ms, "parse_error")
                        _ai_note_error(provider, f"{model} JSON parse error")
                        if parse_fails > _AI_PARSE_RETRY_MAX:
                            return None
                        continue
                    _ai_log(ticker, task, False, provider, model, ms, "ok")
                    _ai_note_ok(provider)
                    _AI_LAST_MODEL.v = f"{provider}/{model}"
                    return val
                _ai_log(ticker, task, False, provider, model, ms, "ok")
                _ai_note_ok(provider)
                _AI_LAST_MODEL.v = f"{provider}/{model}"
                return text if json_mode else _strip_hanja(text, label=label)
            if http == 429:
                kind, wait = _classify_429(body, headers)
                _ai_log(ticker, task, False, provider, model, ms, kind)
                _ai_note_error(provider, f"{model} HTTP 429 {'quota per day' if kind == '429_rpd' else 'rate per minute'}")
                if kind == "429_rpd":
                    _cooldown_set(provider, model, kind,
                                  until=_next_pacific_midnight_ts() if provider == "gemini" else time.time() + 3600)
                else:
                    _cooldown_set(provider, model, kind, seconds=wait)
                continue
            _ai_log(ticker, task, False, provider, model, ms, "error")
            _ai_note_error(provider, f"{model} HTTP {http}: {(body or '')[:150]}")
            if http == 404:                      # 모델 종료 → 오래 건너뛰고 목록 다시 조회
                _cooldown_set(provider, model, "error", seconds=6 * 3600)
                _AI_MODEL_CACHE.pop(provider, None)
            elif http and http >= 500:
                _cooldown_set(provider, model, "error", seconds=30)
    return None


def _ai_json(system_msg, user_msg, max_tokens, label, ticker=None, temperature=0.3, tier="fast", schema=None):
    """JSON 객체를 돌려받는 호출. 응답 JSON 이 깨졌으면 다음 모델/공급자로 최대 2번 더 시도, 그래도 실패면 None.
    문자열 값(중첩 포함)은 한자 정화. schema: Gemini responseSchema (다른 공급자는 json_object 만)."""
    def _parse(text):
        obj = _extract_json_obj(text)
        if obj is None:
            app.logger.warning(f"[AI] ticker={ticker or '-'} task={label} JSON 파싱 실패 — 다음 모델로")
        return obj
    obj = _ai_chat(system_msg, user_msg, max_tokens=max_tokens, temperature=temperature,
                   label=label, ticker=ticker, json_mode=True, tier=tier, response_schema=schema, _parse=_parse)
    return _strip_hanja_deep(obj, label=label) if obj is not None else None


_PROFILE_TTL = 30 * 24 * 3600     # 기업 소개는 자주 안 바뀐다 → 30일 (DB 영구 캐시)


def fetch_company_overview(ticker, name, info, revenue_quarters, currency, cached_only=False):
    """기업 소개·주요 사업·분석 (AI). DB 캐시 30일 + 같은 종목 동시 생성 1회로 제한.
    cached_only: 회사 정보를 받지 못한 상태 → 빈 자료로 만든 소개가 30일 남지 않게 새로 만들지 않는다 (sa-v274)."""
    key = f"company_profile:{ticker}"
    t0 = time.time()
    hit = ai_cache.get(key)
    if hit:
        _ai_log(ticker, "company_profile", True, "cache", hit[1], (time.time() - t0) * 1000, "ok")
        return hit[0]
    if cached_only:
        return None

    def _make():
        again = ai_cache.get(key)               # 기다리는 사이 다른 요청이 만들었으면 그대로
        if again:
            return again[0]
        result = _generate_company_overview(ticker, name, info, revenue_quarters, currency)
        if result:
            ai_cache.put(key, ticker, "company_profile", result, getattr(_AI_LAST_MODEL, "v", None), _PROFILE_TTL)
        return result

    return ai_cache.single_flight(key, _make, wait_timeout=30)


def _generate_company_overview(ticker, name, info, revenue_quarters, currency):
    now = time.time()
    if not _has_any_ai_key():
        app.logger.warning(f"[company_overview] {ticker}: AI 키 미설정 (GEMINI_API_KEY / GROQ_API_KEY / AI_BACKUP_*)")
        return None

    is_krw = (currency == "KRW")
    market = "한국" if is_krw else "미국"

    # 기본 정보 구성
    sector   = info.get("sector", "") or ""
    industry = info.get("industry", "") or ""
    mktcap   = info.get("marketCap")
    pe       = info.get("trailingPE")
    fwd_pe   = info.get("forwardPE")
    eng_desc = (info.get("longBusinessSummary") or "")[:600]

    # 시가총액 포맷 (None 대응)
    if is_krw and mktcap:
        if mktcap >= 1e12:
            mktcap_str = f"{mktcap/1e12:.1f}조원"
        elif mktcap >= 1e8:
            mktcap_str = f"{mktcap/1e8:.0f}억원"
        else:
            mktcap_str = f"{mktcap:,.0f}원"
    elif mktcap:
        if mktcap >= 1e9:
            mktcap_str = f"${mktcap/1e9:.1f}B"
        elif mktcap >= 1e6:
            mktcap_str = f"${mktcap/1e6:.0f}M"
        else:
            mktcap_str = f"${mktcap:,.0f}"
    else:
        mktcap_str = "정보 없음"

    pe_str     = f"{pe:.1f}" if pe else "정보 없음"
    fwd_pe_str = f"{fwd_pe:.1f}" if fwd_pe else "정보 없음"

    # 매출 추이 텍스트
    rev_ctx = ""
    if revenue_quarters:
        lines = []
        for q in revenue_quarters:
            v = q.get("actual") or q.get("value")
            if v is None:
                continue
            if is_krw:
                if abs(v) >= 1e12:
                    fv = f"{v/1e12:.1f}조원"
                elif abs(v) >= 1e8:
                    fv = f"{v/1e8:.0f}억원"
                else:
                    fv = f"{v:,.0f}원"
            else:
                if abs(v) >= 1e9:
                    fv = f"${v/1e9:.1f}B"
                elif abs(v) >= 1e6:
                    fv = f"${v/1e6:.0f}M"
                else:
                    fv = f"${v:,.0f}"
            lines.append(f"{q['period']}: {fv}")
        if lines:
            rev_ctx = "\n분기 매출 (최신순): " + " / ".join(lines)

    # 국내 종목은 "한국의 애플+인텔" 같은 해외 기업 비유가 오히려 어색하다 → 비유 지시를 빼고 실제 사업으로 설명
    _is_kr = ticker.upper().endswith((".KS", ".KQ"))
    intro_rule = (
        "- 핵심 비즈니스 한 줄 정의. 국내 기업이므로 다른 기업(특히 해외 기업)에 빗대는 비유는 쓰지 말고 실제 제품·서비스로 설명\n"
        "- 주요 시장 (내수/수출 비중이나 주요 고객)"
        if _is_kr else
        "- 핵심 비즈니스 한 줄 정의 + 한국 투자자에게 친숙한 유사 기업/서비스로 비유 (예: 월마트 = 이마트+홈플러스+코스트코, Visa = 비씨카드 결제망 글로벌판)\n"
        "- 본사 위치와 주요 시장 (미국/글로벌/특정 지역)"
    )
    analogy_rule = (
        "4) 비유 대신 실제 사업 내용과 숫자로 설명 (국내 기업을 해외 기업에 빗대지 말 것)."
        if _is_kr else
        "4) 한국 투자자가 직관적으로 이해할 비유 적극 활용."
    )

    prompt = f"""당신은 {market} 주식 시장의 시니어 애널리스트로, 한국 개인 투자자를 위한 리서치 리포트를 작성합니다.

[기업 기본 정보]
- 종목: {name} ({ticker})
- 섹터/산업: {sector} / {industry}
- 시가총액: {mktcap_str}
- PER: {pe_str} / 선행PER: {fwd_pe_str}{rev_ctx}
- 영문 사업 개요: {eng_desc}

아래 3개 섹션을 정확한 레이블로 시작해 작성하세요. 각 섹션은 의사결정에 활용 가능한 깊이로.

[기업소개]
2~3문장. 다음을 포함:
{intro_rule}
- 위상감을 알 수 있는 한 줄 (시가총액 순위·점유율·매출 규모 중 가장 인상적인 것)

[주요사업]
3~4개의 핵심 매출원. 각 항목은 다음 형식의 bullet:
"• [사업부문명]: 1문장 설명 (가능하면 매출 비중 % 또는 규모 명시)"
나열이 아니라 비즈니스 모델이 한눈에 보이도록.

[기업분석]
4~5문장. 다음 4가지를 모두 다루되, **위에 주어진 숫자(매출 추이, PER 등)를 직접 인용**해 구체적으로 작성:
1) **시장 지위 & 경쟁 구도**: 동종 산업 핵심 경쟁사 1~2곳을 실명 거론 (예: 코카콜라 vs 펩시, 엔비디아 vs AMD). 차별화 포인트(브랜드·기술·네트워크 효과·원가 우위 등)를 구체적으로.
2) **산업의 중장기 흐름**: {industry} 산업이 어디로 가고 있는지 — AI/금리/규제/인구·소비 트렌드/구조 변화 등 외부 동인과 연결.
3) **이 기업의 현 위치**: 주어진 매출 추이를 보고 가속화/안정/둔화/턴어라운드 중 어느 국면인지 판단. PER이 동종 대비 비싼지/싼지 한 줄 평가.
4) **핵심 리스크 1~2가지**: 단기(분기 실적) 또는 중기(구조적). "어떤 시그널이 나오면 위험한가"를 구체적으로 적기.

[작성 규칙 — 반드시 준수]
1) 모든 텍스트를 **순수 한글**로만 작성. **한자(漢字) 절대 사용 금지**.
   - 잘못된 예: 倉庫, 賣出, 投資, 産業, 經濟 / 올바른 예: 창고, 매출, 투자, 산업, 경제
   - 일본식 약자 한자도 금지 (国, 経, 経済, 売 등)
2) 영문 회사명·티커·약어(AI, EPS, ROE, GDP 등)는 영문 그대로 OK.
3) 모호한 일반론("성장 가능성 있다", "주의가 필요하다") 금지. 주어진 데이터를 인용해 구체적으로.
{analogy_rule}
5) 각 섹션은 정확한 레이블 [기업소개] / [주요사업] / [기업분석] 로 시작.
6) 불필요한 서론·결론·인사말 없이 바로 본문."""

    text = _ai_chat(
        system_msg=(
            "당신은 한국 투자자를 위한 시니어 주식 애널리스트입니다. "
            "반드시 순수 한글로만 답변하며, 한자(漢字)는 절대 사용하지 않습니다. "
            "한자어로 표현되는 모든 단어(倉庫·賣出·投資·經濟 등)도 반드시 한글(창고·매출·투자·경제)로 풀어 씁니다. "
            "영문 약어와 회사명만 영어 그대로 사용 가능합니다."
        ),
        user_msg=prompt,
        max_tokens=900,
        temperature=0.35,
        label="company_profile",
        ticker=ticker,
    )
    if not text:
        return None

    # 파싱: [기업소개], [주요사업], [기업분석] 섹션 분리
    import re as _re
    sections = {}
    for key in ["기업소개", "주요사업", "기업분석"]:
        m = _re.search(rf'\[{key}\]\s*(.*?)(?=\[(?:기업소개|주요사업|기업분석)\]|$)', text, _re.DOTALL)
        if m:
            sections[key] = m.group(1).strip()
    return sections if sections else {"기업소개": text}


def us_market_session(now=None):
    """미국 24시간(5일) 세션 — 'overnight'|'premarket'|'regular'|'afterhours'|'closed'.
    외부 호출 없는 순수 함수(market_hours.us_session, America/New_York · 서머타임 자동 · 미국 휴장일 반영).
    표시(배지 · 화면 폴링 주기)용이며, is_market_open · regular_session_close · AI 봇 · 일봉 지표 · 청산은 정규장 기준 그대로."""
    return market_hours.us_session(now)


def _us_session_fields(ticker):
    """미국 종목이면 {us_session, us_session_kst(현재 구간 KST 'HH:MM~HH:MM' | None)}, 한국 · 일본 · 홍콩 종목은 둘 다 None."""
    if not ticker or market_hours.market_of(ticker) != "US":
        return {"us_session": None, "us_session_kst": None}
    try:
        return {"us_session": us_market_session(), "us_session_kst": market_hours.us_session_window()}
    except Exception:
        return {"us_session": None, "us_session_kst": None}


def _kr_session_fields(ticker):
    """한국 종목이면 {kr_session, kr_session_kst('HH:MM~HH:MM' | None)}, 미국 종목은 둘 다 None (sa-v235)."""
    t = (ticker or "").upper()
    if not t.endswith((".KS", ".KQ")):
        return {"kr_session": None, "kr_session_kst": None}
    try:
        return {"kr_session": market_hours.kr_session(), "kr_session_kst": market_hours.kr_session_window()}
    except Exception:
        return {"kr_session": None, "kr_session_kst": None}


def _asia_market(ticker):
    """일본 'JP' · 홍콩 'HK' 종목이면 그 시장, 아니면 None. (시세는 Yahoo 15분 지연뿐 · 장외 거래 없음)"""
    m = market_hours.market_of(ticker)
    return m if m in market_hours.LUNCH else None


def _asia_session_fields(ticker):
    """일본 · 홍콩 종목이면 {asia_session, asia_session_kst, quote_delay_min}, 그 외 모두 None (sa-v305)."""
    m = _asia_market(ticker)
    if not m:
        return {"asia_session": None, "asia_session_kst": None, "quote_delay_min": None}
    return {"asia_session": market_hours.asia_session(m), "asia_session_kst": market_hours.asia_session_window(m),
            "quote_delay_min": market_hours.ASIA_DELAY_MIN}


def _cur_session(ticker, now=None):
    """지금 세션 문자열 (한국 kr_session · 미국 us_session · 일본/홍콩 asia_session) — 분석 캐시 세션 무효화용."""
    try:
        t, asia = (ticker or "").upper(), _asia_market(ticker)
        if asia:
            return market_hours.asia_session(asia, now)
        return market_hours.kr_session(now) if t.endswith((".KS", ".KQ")) else market_hours.us_session(now)
    except Exception:
        return None


def _next_session_fields(ticker, now=None):
    """{next_session_at(ISO), next_session_in(초)} — 2시간 안의 다음 세션 전환 (없으면 None)."""
    try:
        at, sec = market_hours.next_session_info(market_hours.market_of(ticker), now)
    except Exception:
        at, sec = None, None
    return {"next_session_at": at, "next_session_in": sec}


# ── 한국 정규장 확정 종가 (sa-v235) ──────────────────────────────────────────────
# 장외(프리 · 애프터 · 마감)에 상단 '정규장 종가'를 확정값으로 보여 주기 위한 조회. 딕셔너리만 락으로 감싸고
# 네트워크(네이버 · Yahoo)는 락 밖에서 부른다. 항목마다 expires_at 을 따로 둔다 (확정 24시간 · 직후 10분 · 실패 60초).
_KR_REG_CLOSE_CACHE = {}           # (ticker, target_date) → {"expires_at": epoch, "val": dict | None}
_KR_REG_CLOSE_LOCK = threading.Lock()
_KR_REG_CLOSE_MAX = 500


def _kr_reg_cache_get(key):
    with _KR_REG_CLOSE_LOCK:
        ent = _KR_REG_CLOSE_CACHE.get(key)
        if ent and time.time() < ent["expires_at"]:
            return ent
    return None


def _kr_reg_cache_put(key, val, ttl):
    with _KR_REG_CLOSE_LOCK:
        _KR_REG_CLOSE_CACHE[key] = {"expires_at": time.time() + ttl, "val": val}
        if len(_KR_REG_CLOSE_CACHE) > _KR_REG_CLOSE_MAX:
            for k, _v in sorted(_KR_REG_CLOSE_CACHE.items(), key=lambda kv: kv[1]["expires_at"])[:len(_KR_REG_CLOSE_CACHE) - _KR_REG_CLOSE_MAX]:
                _KR_REG_CLOSE_CACHE.pop(k, None)


def _kr_regular_close(ticker, target_date=None, now=None):
    """한국 종목의 '끝난 정규장' 확정 종가 → {close, prev, source, date} | None.
    정규 마감 그 1분(15:30, 수능일 16:30)은 종가 단일가 확정 전이라 None. 마감 직후 30분은 네이버(마감 확정 + 당일 체결)를
    먼저 보고, 그 외엔 Yahoo 일봉 5일에서 target_date 봉과 직전 거래일 봉이 모두 맞을 때만 채택한다."""
    now_kst = market_hours._local("KR", now)
    today = now_kst.date()
    now_hm = (now_kst.hour, now_kst.minute)
    w = market_hours.session_window("KR", today)
    target_date = target_date or market_hours.prev_trading_day("KR", today, include=(w is not None and now_hm >= w[1]))
    expected_prev_date = market_hours.prev_trading_day("KR", target_date, include=False)
    if w is not None and now_hm == w[1]:
        return None                                                   # 종가 단일가 확정 직전 — 미확정
    key = (ticker, target_date)
    ent = _kr_reg_cache_get(key)
    if ent and ent["val"]:
        return dict(ent["val"])
    code = ticker.split(".")[0]
    in_post_30m = w is not None and w[1] < now_hm < market_hours._add_min(w[1], 30)
    if in_post_30m:
        try:
            nv = fetch_naver_realtime_price(code) or {}
        except Exception:
            nv = {}
        td = _parse_ts(nv.get("local_traded_at"), KST)
        if (td is not None and td.date() == target_date and nv.get("market_status") == "CLOSE"
                and nv.get("current_price") and nv.get("previous_close")):
            val = {"close": nv["current_price"], "prev": nv["previous_close"], "source": "naver_close",
                   "date": target_date.isoformat()}
            _kr_reg_cache_put(key, val, 86400)
            return dict(val)
    if ent:                                                           # 실패 네거티브 캐시 (60초)
        return None
    val = None
    try:
        h = yf.Ticker(ticker).history(period="5d", auto_adjust=False)      # 락 밖 네트워크
        if h is not None and not h.empty and "Close" in h:
            c = pd.to_numeric(h["Close"], errors="coerce")
            c = c[c.notna() & (c > 0)]
            idx = c.index
            idx = idx.tz_localize("Asia/Seoul") if getattr(idx, "tz", None) is None else idx.tz_convert("Asia/Seoul")
            rows = [(ts.date(), float(v)) for ts, v in zip(idx, c.values) if math.isfinite(float(v))]
            pos = next((i for i, (dd, _v) in enumerate(rows) if dd == target_date), None)
            if pos is not None and pos >= 1 and rows[pos - 1][0] == expected_prev_date:
                val = {"close": rows[pos][1], "prev": rows[pos - 1][1], "source": "yahoo", "date": target_date.isoformat()}
    except Exception as e:
        app.logger.debug(f"[kr_reg_close] {ticker}: {e}")
        val = None
    if val is None:
        _kr_reg_cache_put(key, None, 60)
        return None
    a30, a60 = market_hours._add_min(w[1], 30) if w else None, market_hours._add_min(w[1], 60) if w else None
    if w is not None and target_date == today and now_hm < a60:
        ttl = 600                                                     # 마감 직후(~16:30)는 Yahoo 수정 가능성 → 10분
    else:
        ttl = 86400
    _kr_reg_cache_put(key, val, ttl)
    return dict(val)


_KR_EXT_ACTIVE = ("premarket", "afterhours")
_US_EXT_ACTIVE = ("overnight", "premarket", "afterhours")


def _ext_quote(ticker, now=None, regular_close=None):
    """지금 진행 중인 장외 세션의 '실제 체결' 시세 → {price, as_of, source, session} | None.
    체결 시각이 이번 세션 시작 이후인 것만 인정한다 (전날 체결 · 파싱 실패는 버림).
    한국: NXT(네이버 overMarketPriceInfo) → KRX 시간외 단일가(16:00↑, 수능일 17:00↑). 미국: 토스 시세 timestamp ≥ 세션 시작
    (timestamp 가 없으면 정규장 종가 regular_close 와 0.05% 이상 다를 때만)."""
    t = (ticker or "").upper()
    if _asia_market(t):
        return None
    try:
        if t.endswith((".KS", ".KQ")):
            kr_ses = market_hours.kr_session(now)
            if kr_ses not in _KR_EXT_ACTIVE:
                return None
            nv = fetch_naver_realtime_price(t.split(".")[0]) or {}
            start = market_hours.session_start_dt("KR", now)
            om = nv.get("over_market") or None
            if om and om.get("status") == "OPEN" and om.get("price") and start is not None:
                traded_dt = _parse_ts(om.get("traded_at"), KST)
                if traded_dt is not None and traded_dt >= start:
                    return {"price": om["price"], "as_of": om.get("traded_at"), "source": "naver_nxt", "session": kr_ses}
            if kr_ses == "afterhours":
                krx_start = market_hours.kr_krx_after_start_dt(now)
                now_kst = market_hours._local("KR", now)
                if (krx_start is not None and now_kst >= krx_start and nv.get("market_session_type") == "afterMarket"
                        and nv.get("market_status") == "OPEN" and nv.get("current_price")):
                    traded_dt = _parse_ts(nv.get("local_traded_at"), KST)
                    if traded_dt is not None and traded_dt >= krx_start:
                        return {"price": nv["current_price"], "as_of": nv.get("local_traded_at"),
                                "source": "naver_krx", "session": "afterhours"}
            return None
        us_ses = market_hours.us_session(now)
        if us_ses not in _US_EXT_ACTIVE:
            return None
        tp = (toss_api.get_prices_cached([t], ttl=_CURRENT_PRICE_TTL) or {}).get(t) or {}
        price = safe_float(tp.get("price"))
        if not price or price <= 0:
            return None
        as_of = tp.get("timestamp")
        if as_of:
            start = market_hours.session_start_dt("US", now)
            traded_dt = _parse_ts(as_of, US_TZ)
            if start is None or traded_dt is None or traded_dt < start:
                return None
        else:
            rc = safe_float(regular_close)
            if not (rc and rc > 0 and abs(price - rc) / rc >= 0.0005):
                return None
        return {"price": price, "as_of": as_of, "source": "toss", "session": us_ses}
    except Exception as e:
        app.logger.debug(f"[ext_quote] {ticker}: {e}")
        return None


_EXT_LABEL_KR = {"premarket": "프리마켓", "afterhours": "애프터마켓"}
_EXT_LABEL_US = {"overnight": "야간장", "premarket": "프리마켓", "afterhours": "애프터마켓"}


_EXT_BASE_LABEL = "정규장 대비"


def build_ext_market(is_korean, is_market_open, session, ext_quote, regular_close,
                     fallback_price, is_extended_hours_price):
    """종목 상세 '장외 시세 1줄'(시안 D) 데이터 — 순수 함수. 정규장 중이면 None.
    등락은 한 · 미 모두 마지막 정규장 종가(상단 큰 가격) 대비 (sa-v278 — 한국도 전일 대비 → 정규장 대비).
    활성 장외 세션 + 체결 근거(ext_quote) → is_live True. 비활성(마감)인데 상단 가격이 시간외 체결가면 '시간외 마감'."""
    if is_market_open:
        return None
    labels = _EXT_LABEL_KR if is_korean else _EXT_LABEL_US

    def _chg(price, base):
        if price is None or not base:
            return None, None
        ch = round(price - base, 4)
        return ch, round(ch / base * 100, 2)

    if session in labels:
        q = ext_quote or {}
        price = safe_float(q.get("price"))
        if not price or price <= 0:
            return None
        base = safe_float(regular_close)
        ch, pct = _chg(price, base)
        return {"session": session, "label": labels[session], "is_live": True, "price": price,
                "change": ch, "change_pct": pct, "base_price": base, "base_label": _EXT_BASE_LABEL,
                "as_of": q.get("as_of"), "source": q.get("source")}
    price, rc = safe_float(fallback_price), safe_float(regular_close)
    if not (is_extended_hours_price and price and rc):
        return None
    unit = 1.0 if is_korean else 0.01
    if abs(price - rc) < unit - 1e-9 or abs(price - rc) / rc * 100 < 0.05:
        return None
    ch, pct = _chg(price, rc)
    return {"session": session, "label": "시간외 마감", "is_live": False, "price": price,
            "change": ch, "change_pct": pct, "base_price": rc, "base_label": _EXT_BASE_LABEL,
            "as_of": None, "source": None}


def _is_market_open(ticker: str) -> bool:
    """정규장 개장 여부 (market_hours: 주말·거래소 휴장일·미국 조기폐장 13:00 ET·한국 연초/수능일 개장 시각 반영)."""
    try:
        return market_hours.is_market_open(market_hours.market_of(ticker))
    except Exception:
        return False


def _position_for(ticker, stock_data, current_price, ai_result):
    """분석 응답의 '내 포지션' (로그인 사용자별). 분석 캐시와 분리해 요청마다 계산한다."""
    position_data = None
    if current_user.is_authenticated:
        holding = Holding.query.filter_by(
            user_id=current_user.id, ticker=ticker
        ).first()
        if holding:
            # ticker 기준 정확한 통화
            correct_currency = _currency_for_ticker(ticker, holding.currency or "USD")
            # 이름이 티커로 저장된 경우 stock_data 또는 STOCK_DB에서 교정
            correct_name = holding.name
            if (not correct_name) or correct_name == ticker:
                correct_name = stock_data.get("name") or correct_name
                if (not correct_name) or correct_name == ticker:
                    for s in STOCK_DB:
                        if s.get("symbol") == ticker:
                            correct_name = s.get("name") or correct_name
                            break

            # 변경 사항 silent 마이그레이션
            changed = False
            if holding.currency != correct_currency:
                holding.currency = correct_currency
                changed = True
            if correct_name and holding.name != correct_name:
                holding.name = correct_name
                changed = True
            if changed:
                try:
                    db.session.commit()
                    app.logger.info(f"[holding] {ticker} migrated → {correct_name}/{correct_currency}")
                except Exception:
                    db.session.rollback()

            position_data = {
                **holding.to_dict(),
                "name":             correct_name,
                "currency":         correct_currency,
                "current_price":    current_price,
                "current_value":    round(current_price * holding.quantity, 2) if current_price else None,
                "purchase_value":   round(holding.purchase_price * holding.quantity, 2),
                "recommendation":   _position_recommendation(
                    current_price, holding.purchase_price, ai_result.get("score", 0),
                    ai_result=ai_result,
                ),
                "portfolio":        _portfolio_weight(holding, current_price, correct_currency),
            }
    return position_data


def _portfolio_weight(holding, current_price, currency):
    """내 포트폴리오 안에서 이 종목의 평가금 비중(%). 외부 시세는 부르지 않는다.
    이 종목은 분석 현재가, 다른 종목은 스크리너 스냅샷 가격(섹터맵이 장중 15분마다 갱신)을 쓰고,
    스냅샷에 없으면 매입가로 본다. 통화가 섞여 있으면 환율로 원화 환산한다."""
    try:
        rows = Holding.query.filter_by(user_id=holding.user_id).all()
        if not rows:
            return None
        if len(rows) == 1:
            return {"weight_pct": 100.0, "count": 1, "estimated": 0}
        others = [h.ticker for h in rows if h.id != holding.id]
        snap = dict(db.session.query(ScreenerSnapshot.ticker, ScreenerSnapshot.price)
                    .filter(ScreenerSnapshot.ticker.in_(others), ScreenerSnapshot.price.isnot(None)).all())
        curs = {_currency_for_ticker(h.ticker, h.currency or "USD") for h in rows}
        rates = {c: _paper_rate(c) for c in curs} if len(curs) > 1 else {}
        total = mine = 0.0
        estimated = 0
        for h in rows:
            cur = _currency_for_ticker(h.ticker, h.currency or "USD")
            if h.id == holding.id:
                price = current_price or h.purchase_price
            else:
                price = snap.get(h.ticker)
                if not price:
                    price = h.purchase_price
                    estimated += 1
            v = float(price or 0) * float(h.quantity or 0) * rates.get(cur, 1.0)
            total += v
            if h.id == holding.id:
                mine = v
        if total <= 0:
            return None
        return {"weight_pct": round(mine / total * 100, 1), "count": len(rows), "estimated": estimated}
    except Exception as e:
        app.logger.debug(f"[position] 비중 계산 실패: {e}")
        return None


# ── 분석 응답 캐시 (종목·봉 단위, 5분) ─────────────────────────────────────
# 같은 종목을 여러 사람이 보거나 새로고침할 때 15~20초 걸리는 분석을 반복하지 않는다.
# 본문은 직렬화된 JSON 문자열로 보관하고(파이썬 객체보다 작음), 전체 크기를 제한한다.
# 현재가는 화면이 따로 폴링해 갱신하므로 5분 지연돼도 표시 가격은 최신이다.
_ANALYZE_CACHE = {}                 # (ticker, interval) → (ts, body, ctx, ses, open)  — sa-v235 세션 · 개장 여부 추가
_ANALYZE_TTL = 300
_ANALYZE_VER = "v25"      # 응답 필드가 바뀌면 올린다 → 재시작 전 DB 에 남은 옛 형식 본문을 쓰지 않음
_ANALYZE_CACHE_MAX_BYTES = 40 * 1024 * 1024
_ANALYZE_LOCK = threading.Lock()


def _analyze_cache_get(key):
    hit = _ANALYZE_CACHE.get(key)
    if hit and (time.time() - hit[0]) < _ANALYZE_TTL:
        return hit
    return None


def _analyze_cache_put(key, body, ctx, ts=None, ses=None, open_=None):
    # 앞 3칸 (ts, body, ctx) 은 예전과 같고, 만든 시점의 세션 · 개장 여부를 뒤에 붙인다 (sa-v235, /api/analyze 읽기에서만 비교)
    with _ANALYZE_LOCK:
        _ANALYZE_CACHE[key] = (ts or time.time(), body, ctx, ses, open_)
        # 오래된 것부터 지워 전체 크기를 제한 (운영 메모리 1GB)
        total = sum(len(v[1]) for v in _ANALYZE_CACHE.values())
        for k, v in sorted(_ANALYZE_CACHE.items(), key=lambda kv: kv[1][0]):
            if total <= _ANALYZE_CACHE_MAX_BYTES or k == key:
                continue
            total -= len(v[1])
            _ANALYZE_CACHE.pop(k, None)


_ANALYZE_UNSURE_TTL = 60          # 장외인데 확정 정규장 종가를 못 받은 본문은 60초만 (sa-v235)


def _analyze_body_ttl(stock_data):
    sd = stock_data or {}
    if sd.get("fund_missing"):            # 재무 자료를 받지 못한 결과도 60초만 (sa-v274)
        return _ANALYZE_UNSURE_TTL
    return _ANALYZE_UNSURE_TTL if (not sd.get("is_market_open") and sd.get("regular_close_exact") is False) else _ANALYZE_TTL


def _analyze_cache_fresh(hit, ticker):
    """/api/analyze 읽기 경로 전용: 만든 시점과 지금의 세션 · 정규장 개장 여부가 같고, 미확정 본문이면 60초 이내.
    (extras 등 _analyze_cache_get 다른 사용처는 영향 없음)"""
    try:
        if len(hit) < 5:
            return False
        if hit[3] != _cur_session(ticker) or bool(hit[4]) != bool(_is_market_open(ticker)):
            return False
        sd = (hit[2] or {}).get("stock_data") or {}
        age = time.time() - hit[0]
        return age < _analyze_body_ttl(sd)
    except Exception:
        return False


def _analyze_response(base_body, position_data, ticker=None):
    # 분석 본문은 5분 캐시라, 미국 · 한국 세션과 다음 세션 전환 시각은 응답 때마다 새로 계산해 최상위에 붙인다
    sess = json.dumps({**_us_session_fields(ticker), **_kr_session_fields(ticker), **_asia_session_fields(ticker),
                       **_next_session_fields(ticker)},
                      ensure_ascii=False)[1:-1]
    body = (base_body[:-1] + ', "position": ' + json.dumps(position_data, cls=NumpyEncoder, ensure_ascii=False)
            + (", " + sess if ticker else "") + "}")
    return app.response_class(response=body, status=200, mimetype="application/json")


# ── 종목 AI 인사이트: 급등락 사유 + 밸류에이션 해설 + 미번역 뉴스 → 단 1회 JSON 호출 ────────
_INSIGHT_TTL = 4 * 3600          # daily_insight: 4시간
_INSIGHT_REFRESH_PCT = 2.0       # 장중 등락률이 이만큼(%p) 바뀌면 사유를 새로 만든다
_NEWS_ONLY_GAP = 30 * 60         # 인사이트는 캐시돼 있고 새 기사만 있을 때, 번역 호출은 종목당 30분에 1번
_NEWS_ONLY_LAST = {}             # ticker → ts
_INSIGHT_FAIL = {}               # ticker → ts  (실패 직후 5분은 재시도 안 함)


def _news_id(n):
    """기사 식별자: URL(없으면 원문 제목) 해시. 같은 기사는 다시 번역하지 않는다."""
    import hashlib
    basis = n.get("url") or n.get("title_orig") or n.get("title") or ""
    return hashlib.sha1(basis.encode("utf-8")).hexdigest()[:20]


def _lead(text, max_chars=160):
    """본문 대신 앞 1~2문장만 (입력 토큰 절약)."""
    t = re.sub(r"\s+", " ", (text or "")).strip()
    parts = re.split(r"(?<=[.!?])\s+", t)
    out = " ".join(parts[:2])
    return out[:max_chars]


# 공시·수주 레이더(disclosure_events) → 종목 상세 · AI 급등락 사유. DB 조회만 (외부 호출 없음)
DISC_LABEL_KO = {"contract": "수주·계약", "buyback": "자사주·소각", "insider_buy": "내부자 매수", "insider_sell": "내부자 매도",
                 "offering": "유상증자·주의", "material_8k": "8-K 주요사항"}


def _recent_disclosures(ticker, days, limit):
    """최근 N일 공시 (최신순, 최대 limit 건). 실패해도 빈 목록."""
    try:
        return disclosures.query("ALL", "ALL", ticker, days, limit)
    except Exception as e:
        db.session.rollback()
        app.logger.warning(f"[disclosure] {ticker} 조회 실패: {e}")
        return []


def _disc_label(d):
    if d.get("category") == "contract" and d.get("sentiment") == "negative":
        return "계약 해지"
    return DISC_LABEL_KO.get(d.get("category"), d.get("category") or "공시")


def _disc_day(d):
    """공시일 'MM/DD' (한국 종목은 한국 시각, 미국 종목은 뉴욕 시각 기준)."""
    from zoneinfo import ZoneInfo
    try:
        t = datetime.fromisoformat(str(d.get("disclosed_at")).replace("Z", "+00:00"))
        tz = ZoneInfo("Asia/Seoul" if d.get("market") == "KR" else "America/New_York")
        t = t.astimezone(tz)
        return f"{t.month}/{t.day:02d}"
    except Exception:
        return ""


def _disc_line(d):
    """AI 입력 한 줄: '11/24 [수주·계약] 단일판매·공급계약체결 — 계약금액 1조 2,345억원 · 최근 매출 대비 11.62% (DART)'"""
    summ = f" — {d['summary']}" if d.get("summary") else ""
    return f"{_disc_day(d)} [{_disc_label(d)}] {d.get('title') or ''}{summ} ({d.get('source') or ''})".strip()


def _move_reason_fallback(chg, news, disc=None):
    if chg is None or abs(chg) < 0.5:
        return None
    kind = "급등" if chg >= 5 else ("급락" if chg <= -5 else ("상승" if chg > 0 else "하락"))
    parts = []
    if disc:                                          # 공시가 있으면 공시를 먼저
        parts.append("최근 공시: " + " / ".join(f"[{_disc_label(d)}] {d.get('title')}"
                                               + (f" ({d['summary']})" if d.get("summary") else "") for d in disc[:3]))
    if news:
        parts.append("관련 뉴스: " + " / ".join(n["title"] for n in news[:3]))
    if not parts:
        return f"현재 {kind} 관련 정보를 찾을 수 없습니다. 거시경제 지표나 시장 전반의 흐름을 함께 확인해 보세요."
    return " · ".join(parts)


def _dcf_brief(dcf):
    a = dcf.get("assumptions") or {}
    if dcf.get("model") == "pb_roe":
        return (f"금융주라 DCF 대신 적정 PBR 모델. 현재가 {dcf.get('current_price')}, 적정가 {dcf.get('fair_value')} "
                f"(상승여력 {dcf.get('upside_pct')}%), ROE {a.get('roe_pct')}%, 자기자본비용 {a.get('cost_equity_pct')}%, "
                f"적정 PBR {a.get('fair_pb')} / 현재 PBR {a.get('pbr_now')}, 현재가가 반영한 ROE {dcf.get('implied_roe_pct')}%, "
                f"애널리스트 목표가 {dcf.get('analyst_target')}")
    return (f"현재가 {dcf.get('current_price')}, DCF 적정주가 {dcf.get('fair_value')} "
            f"(상승여력 {dcf.get('upside_pct')}%), 시나리오 비관/기본/낙관 "
            f"{(dcf.get('scenarios') or {}).get('bear', {}).get('fair_value')}/"
            f"{(dcf.get('scenarios') or {}).get('base', {}).get('fair_value')}/"
            f"{(dcf.get('scenarios') or {}).get('bull', {}).get('fair_value')}, "
            f"현재가가 반영한 매출성장률(역산) {dcf.get('implied_growth_pct')}%, 역산 영업이익률 {dcf.get('implied_margin_pct')}% "
            f"(현재 {a.get('ebit_margin_pct')}%), 적용 성장률 {a.get('base_growth_pct')}% "
            f"(애널리스트 내년 매출 성장률 {a.get('consensus_growth_pct')}%, 최근 분기 YoY {a.get('recent_growth_pct')}%, "
            f"과거 CAGR {a.get('hist_cagr_pct')}%), WACC {a.get('wacc_pct')}%, "
            f"애널리스트 목표가 {dcf.get('analyst_target')}, 신뢰도 {dcf.get('reliability')}")


def _flow_brief(ticker):
    """국내 종목 수급 요약 1줄 (kr_flow 30분 캐시 재사용 · 종목 상세 수급 카드와 같은 캐시). 실패·미지원이면 None."""
    try:
        f = kr_flow.get_flow(ticker)
    except Exception:
        return None
    if not f or not f.get("available"):
        return None
    def eok(v):
        return f"{v / 1e8:+,.0f}억원" if v is not None else "?"
    s5, s20 = f.get("sum_5d") or {}, f.get("sum_20d") or {}
    who = [("외국인", "foreign"), ("기관", "inst"), ("개인", "retail")]
    parts = [f"{k} 5일 {eok(s5.get(f'{c}_krw'))} / 20일 {eok(s20.get(f'{c}_krw'))}" for k, c in who]
    st = []
    for k, v in (("외국인", f.get("foreign_streak")), ("기관", f.get("inst_streak"))):
        if v:
            st.append(f"{k} {abs(v)}일 연속 {'순매수' if v > 0 else '순매도'}")
    out = "; ".join(parts)
    if st:
        out += " · " + ", ".join(st)
    if f.get("badges"):
        out += " · 신호: " + ", ".join(b["text"] for b in f["badges"])
    if f.get("foreign_hold_ratio") is not None:
        out += f" · 외국인 보유율 {f['foreign_hold_ratio']:.1f}%"
    return f"{out} ({f.get('as_of')} 기준, 순매수 주수×종가 추정{', 개인은 추정' if f.get('retail_estimated') else ''})"


def _kr_short_brief(ticker, stock_data=None):
    """국내 종목 공매도 잔고 요약 1줄 (kr_short 2시간 캐시 = 종목 상세 공매도 칸과 같은 캐시). ETF·우선주·실패면 None."""
    if (stock_data or {}).get("quote_type") == "ETF":
        return None
    try:
        k = kr_short.get_short(ticker)
    except Exception:
        return None
    if not k or not k.get("available"):
        return None
    if k.get("kind") == "lending":                     # 에프앤가이드 예비 — 공매도 잔고가 아님을 분명히
        return f"대차잔고 비중 {k['lending_pct']:.2f}% ({k['as_of']} 기준, 에프앤가이드 주간 — 공매도 순보유잔고 아님, 참고)"
    out = f"상장주식 대비 공매도 순보유잔고 {k['balance_pct']:.2f}% ({k['as_of']} 기준, T+2 공시)"
    ch = [f"{lab} {k[key]:+.2f}%p" for lab, key in (("전일 대비", "change_1d_pp"), ("5거래일 대비", "change_5d_pp")) if k.get(key) is not None]
    if ch:
        out += " · " + ", ".join(ch)
    if k.get("trade_pct") is not None:
        out += f" · 공매도 거래대금 비중 {k['trade_pct']:.1f}% ({k['trade_as_of']})"
    return out + f" · 단계: {k['label']} (KRX)"


def _earnings_brief(ticker, stock_data=None):
    """어닝 요약 1줄 — 종목 상세 실적 카드가 채운 earnings 6시간 캐시에 있을 때만 (여기서 새로 조회하지 않음). ETF 면 None."""
    if (stock_data or {}).get("quote_type") == "ETF":
        return None
    try:
        return earnings_mod.brief(earnings_mod.peek(ticker))
    except Exception:
        return None


def _short_brief(si):
    """미국 종목 공매도 요약 1줄 (분석 응답의 short_interest = 이미 받은 info 그대로). 값이 없으면 None."""
    if not si:
        return None
    p = []
    if si.get("short_pct") is not None:
        p.append(f"유동주식 대비 공매도 {si['short_pct']}%")
    if si.get("short_ratio") is not None:
        p.append(f"청산 소요 {si['short_ratio']}일")
    if si.get("mom_change_pct") is not None:
        p.append(f"공매도 잔고 전월 대비 {si['mom_change_pct']:+.1f}%")
    if not p:
        return None
    return ", ".join(p) + f" · 단계: {si.get('label')} (FINRA 반월 공시, 약 2주 지연)"


INSIGHT_GUARD_ENFORCE = False     # sa-v230 S7: 처음 2주는 표시 · 로그 전용 (원문 대체 없음) → 오탐률 측정 뒤 결정


def _insight_guard(text, allowed):
    """AI 인사이트 문장 1개 수치 검증 → (bool | None, [미확인 토큰]). 문장이 없으면 (None, [])."""
    if not text:
        return None, []
    try:
        r = insight_guard.verify_insight_numbers(text, allowed)
        return bool(r["ok"]), list(r["unverified"])
    except Exception as e:
        app.logger.warning(f"[AI-GUARD] 검증 실패: {e}")
        return None, []


def get_stock_insight(ticker, name, stock_data, ai_result, news, is_kr, disclosures_recent=None):
    """→ {"move_reason", "valuation_comment", "news_tr": {id: {"title","summary"}}, "ai": bool}

    캐시 우선: daily_insight(4시간) · news_translation(영구). 필요한 것만 모아 AI 를 최대 1번 부른다.
    disclosures_recent: 최근 7일 공시(최대 3건, DB). 있으면 급등락 사유의 최우선 근거로 프롬프트에 넣고,
    공시 구성이 바뀌면 캐시된 사유를 새로 만든다.
    """
    disc = list(disclosures_recent or [])[:3]
    disc_sig = ",".join(str(d.get("id")) for d in disc)
    chg = stock_data.get("price_change_pct")
    dcf = stock_data.get("dcf")
    want_move = chg is not None and abs(chg) >= 0.5
    want_val = bool(dcf)
    t0 = time.time()

    key = f"daily_insight:{ticker}"
    hit = ai_cache.get(key)
    ins = hit[0] if hit else None
    stale = (ins is None) or (want_move and abs((ins.get("chg") or 0) - chg) >= _INSIGHT_REFRESH_PCT) \
        or (want_move and (ins.get("disc") or "") != disc_sig)          # 새 공시가 들어오면 사유를 다시

    tr, pending = {}, []
    if not is_kr:                                   # 한국 종목 뉴스는 이미 한글
        for n in news[:8]:
            nid = _news_id(n)
            h = ai_cache.get(f"news_translation:{nid}")
            if h:
                tr[nid] = h[0]
            else:
                pending.append((nid, n))

    need_ins = stale and (want_move or want_val)
    news_ok = pending and (need_ins or time.time() - _NEWS_ONLY_LAST.get(ticker, 0) > _NEWS_ONLY_GAP)
    recently_failed = time.time() - _INSIGHT_FAIL.get(ticker, 0) < 300
    has_ai = bool(_ai_providers())

    def _result(src, used_ai):
        mv = (src or {}).get("move_reason") if want_move else None
        vc = (src or {}).get("valuation_comment") if want_val else None
        return {"move_reason": mv or _move_reason_fallback(chg, [
                    {"title": (tr.get(_news_id(n)) or {}).get("title") or n["title"]} for n in news], disc),
                "valuation_comment": vc,
                # 수치 검증(S7): AI 문장을 그대로 쓸 때만 · 예전 캐시(키 없음)와 규칙 기반 폴백은 None
                "move_num_verified": (src or {}).get("move_num_verified") if mv else None,
                "val_num_verified": (src or {}).get("val_num_verified") if vc else None,
                "news_tr": tr, "ai": used_ai}

    if not has_ai or recently_failed or (not need_ins and not news_ok):
        if ins:
            _ai_log(ticker, "daily_insight", True, "cache", hit[1], (time.time() - t0) * 1000, "ok")
        return _result(ins, bool(ins))

    def _make():
        nonlocal ins
        ask_move, ask_val = need_ins and want_move, need_ins and want_val
        items = pending if news_ok else []
        lines = [f"종목: {name} ({ticker})"]
        req = []
        if ask_move and disc:
            req.append(f'- "move_reason": 오늘 {chg:+.2f}% 움직임의 가능한 원인 2~3문장. 아래 [최근 7일 주요 공시]를 뉴스보다 '
                       "최우선 근거로 삼아, 공시 종류와 핵심 수치(계약금액·매출 대비 %, 자사주 취득·소각, 유상증자 희석, 임원 장내 매수액 등)를 "
                       "먼저 짚을 것. 뉴스·기술적 요인은 보조 근거로만. 공시가 원인이라고 단정하지 말고 가능성으로 표현할 것.")
        elif ask_move:
            req.append(f'- "move_reason": 오늘 {chg:+.2f}% 움직임의 가능한 원인 2~3문장. 아래 헤드라인에 근거가 있으면 짧게 인용, '
                       "없으면 기술적·시장 요인. [수급]·[공매도] 자료가 있으면 보조 근거로 한 번만 짚을 것. 단정하지 말 것.")
        if ask_val:
            req.append('- "valuation_comment": 아래 DCF 결과 해설 2~3문장. 주어진 숫자만 인용, 역산 값 중심, '
                       "신뢰도 low면 모델 한계를 언급, 매수·매도 권유 금지.")
        if items:
            req.append('- "news": 번역할 기사마다 {"id": 그대로, "title": 자연스러운 한국어 제목, '
                       '"summary": 한국어 한 줄 요약(40자 안팎)}')
        lines.append("[작성할 항목]\n" + "\n".join(req))
        if ask_move and disc:                        # 공시가 먼저 (최우선 근거)
            lines.append("[최근 7일 주요 공시 — 최우선 근거]\n" + "\n".join(f"- {_disc_line(d)}" for d in disc))
        if ask_move and ai_result:
            vr = ""
            if stock_data.get("volume") and stock_data.get("avg_volume"):
                vr = f", 거래량 평균의 {stock_data['volume'] / stock_data['avg_volume']:.1f}배"
            lines.append(f"[기술 지표] 판단 {ai_result.get('verdict')}, 추세 {ai_result.get('trend')}, "
                         f"RSI {ai_result.get('rsi')}{vr}")
            heads = [n.get("title_orig") or n["title"] for n in news[:6]]
            if heads:
                lines.append("[최근 헤드라인]\n" + "\n".join(f"- {h}" for h in heads))
            # 보조 근거: 국내 = 외국인·기관·개인 수급, 미국 = 공매도 (정량 점수에는 쓰지 않음 · 있을 때만)
            if is_kr:
                for tag, ctx in (("[수급 — 보조 근거] ", _flow_brief(ticker)), ("[공매도 — 보조 근거] ", _kr_short_brief(ticker, stock_data))):
                    if ctx:
                        lines.append(tag + ctx)
            else:
                ctx = _short_brief(stock_data.get("short_interest"))
                if ctx:
                    lines.append("[공매도 — 보조 근거] " + ctx)
            ectx = _earnings_brief(ticker, stock_data)
            if ectx:
                lines.append("[실적 — 보조 근거] " + ectx)
            try:                                     # 소속 테마 뉴스 급증 (평소 2.5배 이상일 때만, DB 캐시)
                _tl = theme_news.prompt_line(ticker)
                if _tl:
                    lines.append(f"[테마 뉴스 — 보조 근거] {_tl}")
            except Exception:
                db.session.rollback()
            try:                                     # 주도 섹터 Top 2 (AI 봇과 같은 기준, DB·캐시만)
                _li = market_regime.leading_for(ticker)
                if _li:
                    lines.append(f"[시장 흐름 — 보조 근거] 현재 시장 주도 섹터 {_li['rank']}위({_li['name']}) 소속")
            except Exception:
                db.session.rollback()
        if ask_val:
            lines.append("[DCF] " + _dcf_brief(dcf))
        if items:
            lines.append("[번역할 기사]\n" + json.dumps(
                [{"id": nid, "t": n.get("title_orig") or n["title"], "s": _lead(n.get("desc"))} for nid, n in items],
                ensure_ascii=False))
        lines.append('출력: JSON 객체 하나 {"move_reason": ..., "valuation_comment": ..., "news": [...]} '
                     "— 요청하지 않은 항목은 null.")
        max_tok = 120 + (220 if ask_move else 0) + (240 if ask_val else 0) + 70 * len(items)
        if items:
            _NEWS_ONLY_LAST[ticker] = time.time()
        out = _ai_json(
            "당신은 한국 개인 투자자를 위한 증권 애널리스트입니다. 순수 한글로 쓰고 한자는 쓰지 않습니다. "
            "영문 약어·회사명·티커는 그대로 둡니다. 반드시 JSON 객체 하나만 출력합니다.",
            "\n\n".join(lines), max_tokens=max_tok, label="daily_insight", ticker=ticker)
        if not out:
            _INSIGHT_FAIL[ticker] = time.time()
            return ins
        model = getattr(_AI_LAST_MODEL, "v", None)
        # 기사 번역: 기사별 영구 캐시
        valid = {nid for nid, _ in items}
        for o in (out.get("news") or []):
            if isinstance(o, dict) and o.get("id") in valid and o.get("title"):
                val = {"title": _strip_hanja(str(o["title"]).strip()),
                       "summary": _strip_hanja(str(o.get("summary") or "").strip())}
                tr[o["id"]] = val
                ai_cache.put(f"news_translation:{o['id']}", ticker, "news_translation", val, model, None)
        if need_ins:
            new = dict(ins or {})
            if ask_move and out.get("move_reason"):
                new["move_reason"] = _strip_hanja(str(out["move_reason"]).strip())
            if ask_val and out.get("valuation_comment"):
                new["valuation_comment"] = _strip_hanja(str(out["valuation_comment"]).strip())
            new["chg"] = chg
            if ask_move:
                new["disc"] = disc_sig               # 이 사유가 어떤 공시 구성으로 만들어졌는지
            # S7 수치 근거 검증: 이번에 새로 쓴 문장만 이번 프롬프트 숫자와 대조 (이어받은 문장은 예전 판정 유지)
            allowed = insight_guard.extract_allowed_numbers("\n\n".join(lines))
            for fld, flag, lst, asked in (("move_reason", "move_num_verified", "unv_move", ask_move and out.get("move_reason")),
                                          ("valuation_comment", "val_num_verified", "unv_val", ask_val and out.get("valuation_comment"))):
                if asked:
                    ok, miss = _insight_guard(new.get(fld), allowed)
                    new[flag], new[lst] = ok, miss[:10]
                    if ok is False:
                        app.logger.warning(f"[AI-GUARD] ticker={ticker} field={fld} unverified={miss[:10]}")
            new["unverified_nums"] = (list(new.get("unv_move") or []) + list(new.get("unv_val") or []))[:10]
            if new.get("move_reason") or new.get("valuation_comment"):
                ai_cache.put(key, ticker, "daily_insight", new, model, _INSIGHT_TTL)
                ins = new
        return ins

    try:
        res = ai_cache.single_flight(f"insight:{ticker}", _make, wait_timeout=25)
    except Exception as e:
        app.logger.warning(f"[AI] ticker={ticker} task=daily_insight 실패: {e}")
        res = ins
    # 다른 요청이 만든 결과를 기다렸다면 번역도 캐시에서 다시 읽는다
    for nid, _ in pending:
        if nid not in tr:
            h = ai_cache.get(f"news_translation:{nid}")
            if h:
                tr[nid] = h[0]
    return _result(res, bool(res))


# ── 느린 부가 섹션 (뉴스·애널리스트·AI 기업 소개·AI 급등락 사유) ─────────────────
_EXTRA_CACHE = {}          # ticker → (ts, payload)
_EXTRA_TTL = 300


@app.route("/api/analyze/extra", methods=["GET"])
def analyze_extra():
    """/api/analyze 가 먼저 화면을 그린 뒤 부르는 부가 섹션 (뉴스·애널리스트·AI 3종).

    어떤 부분이 실패해도 나머지는 돌려준다(항상 200). 뉴스·애널리스트는 분석 맥락 없이 바로 시작하고,
    AI 는 분석 맥락(메모리 → DB → 백그라운드 재분석 순)을 찾은 경우에만 돌린다.
    """
    ticker = request.args.get("ticker", "").strip().upper()
    interval = request.args.get("interval", "1d")
    if interval not in ("1d", "1wk", "1mo"):
        interval = "1d"
    if not ticker:
        return jsonify({"error": "티커를 입력해주세요"}), 400

    hit = _EXTRA_CACHE.get(ticker)
    if hit and (time.time() - hit[0]) < _EXTRA_TTL:
        return jsonify(hit[1])

    t_start = time.time()
    is_kr = ticker.endswith((".KS", ".KQ"))
    stock = yf.Ticker(ticker)
    code = ticker.split(".")[0]
    out = {"news": [], "analysts": None, "move_reason": None, "company_overview": None,
           "valuation_comment": None, "move_num_verified": None, "val_num_verified": None}
    timing, problems = {}, []

    def _timed(name, fn, *a):
        t0 = time.time()
        try:
            return fn(*a)
        finally:
            timing[name] = round(time.time() - t0, 2)

    # ① 외부 데이터: 분석 맥락과 무관하게 바로 시작
    f_news = _BG_EXEC.submit(_timed, "news", lambda: fetch_kr_news(code) if is_kr else fetch_news(stock))
    # 방금 끝난 분석의 회사 정보를 그대로 쓴다 (먼저 넣어 두지 않으면 아래 작업이 야후에 회사 정보를 또 요청했다, sa-v274)
    mem = _analyze_cache_get((ticker, interval)) or _analyze_cache_get((ticker, "1d"))
    ctx_holder = {"ctx": mem[2] if mem else None}

    def _analysts():
        if is_kr:
            return fetch_kr_analysts(code)
        info = (ctx_holder.get("ctx") or {}).get("info")
        if not info:
            info = {} if analyze_data.GUARD.blocked() else (stock.info or {})
        return fetch_analysts(stock, info)
    f_an = _BG_EXEC.submit(_timed, "analysts", _analysts)

    # ② 분석 맥락: 메모리(같은 프로세스) → DB(다른 프로세스·재시작 후) → 백그라운드 재분석(8초까지만 대기)
    ctx = None
    try:
        if mem:
            ctx = mem[2]
        else:
            dbh = ai_cache.get(f"analysis_ctx:{ticker}")
            if dbh:
                ctx = dbh[0]
            else:
                problems.append("ctx_miss")
                def _reanalyze():
                    with app.test_request_context(f"/api/analyze?ticker={ticker}&interval={interval}"):
                        analyze()
                    m = _analyze_cache_get((ticker, interval))
                    return m[2] if m else None
                # 재분석은 백그라운드에서 끝까지 돌고(결과는 메모리·DB 맥락 캐시에 남음), 여기선 8초까지만 기다린다
                fut = _BG_EXEC.submit(lambda: ai_cache.single_flight(f"reanalyze:{ticker}", _reanalyze))
                try:
                    ctx = fut.result(timeout=8)
                except Exception:
                    ctx = None
    except Exception as e:
        problems.append(f"ctx_error:{type(e).__name__}")
        app.logger.warning(f"[extra] ticker={ticker} 분석 맥락 조회 실패: {e}")
    ctx_holder["ctx"] = ctx

    deadline = time.time() + 10

    def _take(fut, key, default):
        try:
            out[key] = fut.result(timeout=max(0.1, deadline - time.time()))
            return True
        except Exception as e:
            if not fut.done():
                problems.append(f"{key}_slow")
                return False            # 시간 초과 — 백그라운드에서 계속 돈다
            problems.append(f"{key}_error:{type(e).__name__}")
            app.logger.warning(f"[extra] ticker={ticker} {key} 실패: {e}")
            out[key] = default
            return True

    done_news = _take(f_news, "news", [])
    news_list = out["news"] or []
    done_an = _take(f_an, "analysts", None)

    # ③ AI: 맥락이 있을 때만. 뉴스·애널리스트 결과와 무관하게 진행(뉴스가 없으면 없는 대로)
    ai_done = False
    if ctx:
        stock_data = dict(ctx.get("stock_data") or {})
        info = ctx.get("info") or {}
        ai_result = ctx.get("ai_result") or {}
        name = stock_data.get("name") or ticker
        f_ov = _BG_EXEC.submit(_timed, "overview", fetch_company_overview, ticker, name, info,
                               stock_data.get("revenue_quarters", []), stock_data.get("currency", "USD"),
                               bool(stock_data.get("fund_missing")))
        disc7 = _recent_disclosures(ticker, 7, 3)      # 요청 스레드에서 DB 조회 (백그라운드 스레드엔 앱 맥락이 없음)
        f_ins = _BG_EXEC.submit(_timed, "insight", get_stock_insight, ticker, name, stock_data, ai_result,
                                news_list, is_kr, disc7)
        deadline = min(deadline, time.time() + 3) if (done_news and done_an) else deadline
        done_ov = _take(f_ov, "company_overview", None)
        ins = None
        try:
            ins = f_ins.result(timeout=max(0.1, deadline - time.time()))
            done_ins = True
        except Exception as e:
            done_ins = f_ins.done()
            if not done_ins:
                problems.append("insight_slow")
            else:
                problems.append(f"insight_error:{type(e).__name__}")
                app.logger.warning(f"[extra] ticker={ticker} insight 실패: {e}")
        if ins:
            out["move_reason"] = ins.get("move_reason")
            out["valuation_comment"] = ins.get("valuation_comment")
            out["move_num_verified"] = ins.get("move_num_verified")
            out["val_num_verified"] = ins.get("val_num_verified")
            tr = ins.get("news_tr") or {}
            for n in news_list:
                t = tr.get(_news_id(n))
                if t:
                    n["title_orig"] = n.get("title_orig") or n["title"]
                    n["title"] = t.get("title") or n["title"]
                    if t.get("summary"):
                        n["desc"] = t["summary"]
        else:
            out["move_reason"] = _move_reason_fallback(stock_data.get("price_change_pct"), news_list, disc7)
        ai_done = done_ov and done_ins
    partial = not (done_news and done_an and ai_done)
    out["partial"] = partial
    out["ai_status"] = _ai_status()
    # 이번 응답이 아직 AI 를 기다리는 중이면 '실패'로 표시하지 않는다 (화면 깜빡임 방지)
    out["ai_pending"] = bool(partial)
    app.logger.info(f"[extra] ticker={ticker} total={time.time() - t_start:.2f}s parts={timing} "
                    f"partial={partial} ctx={'yes' if ctx else 'no'} problems={problems or '-'}")
    try:
        out = json.loads(json.dumps(out, cls=NumpyEncoder, ensure_ascii=False))
    except Exception as e:
        app.logger.warning(f"[extra] ticker={ticker} 직렬화 실패: {e}")
    with _ANALYZE_LOCK:
        # 부분 결과는 캐시하지 않는다 → 화면이 다시 요청하면 그 사이 끝난 AI 결과(DB 캐시)로 채워진다
        if not partial:
            _EXTRA_CACHE[ticker] = (time.time(), out)
        if len(_EXTRA_CACHE) > 200:   # 오래된 것 정리
            for k, _ in sorted(list(_EXTRA_CACHE.items()), key=lambda kv: kv[1][0])[:50]:
                _EXTRA_CACHE.pop(k, None)
    return jsonify(out)


def _month_no(period):
    """'YYYY-MM' → 달 번호 (연 × 12 + 월)."""
    return int(period[:4]) * 12 + int(period[5:7])


def _near_period_exists(period, d):
    """period 와 한 달 이내(= 예전 '1일 기준 ±45일' 과 같은 판정)인 키가 d 에 있으면 True."""
    if period in d:
        return True
    try:
        n = _month_no(period)
        return any(abs(_month_no(p) - n) <= 1 for p in d)
    except (TypeError, ValueError):
        return False


def _match_estimate(period, est_dict):
    """period 에 맞는 추정치: 같은 달 → 없으면 한 달 이내의 첫 값."""
    v = est_dict.get(period)
    if v is not None:
        return v
    for p, e in est_dict.items():
        try:
            if abs(_month_no(p) - _month_no(period)) <= 1:
                return e
        except (TypeError, ValueError):
            pass
    return None


def _summary_ko(text):
    """회사 소개 번역. 번역에 성공한 문장만 메모리에 보관해 다시 열 때 번역을 또 요청하지 않는다 (sa-v274)."""
    key = hash(text or "")
    hit = _SUMMARY_KO_CACHE.get(key)
    if hit and hit[0] == text:
        return hit[1]
    out = _translate_ko(text, max_chars=1500)
    if out and out != text:
        if len(_SUMMARY_KO_CACHE) >= 200:
            _SUMMARY_KO_CACHE.clear()
        _SUMMARY_KO_CACHE[key] = (text, out)
    return out


def _with_app_context(fn):
    with app.app_context():
        return fn()


def _prefetch_analysis(ticker, interval, df_min_bars, period):
    """분석에 쓸 외부 자료를 한꺼번에 받아 둔다 (종목당 4건 · 서버 전체 8건까지 동시, services/analyze_data.py).
    여기서 부르는 함수는 모두 아래 analyze() 가 차례로 부르던 것과 같고, 결과는 StockData 나 각 함수의 캐시에 담긴다."""
    is_kr = ticker.endswith((".KS", ".KQ"))
    code = ticker.split(".")[0]
    data = analyze_data.StockData(ticker, lambda: yf.Ticker(ticker))
    use_toss = toss_api.is_enabled() and toss_api.is_eligible(ticker)

    def price():
        return _get_price_df(ticker, interval, df_min_bars, yf_period=period)

    def week():
        return _get_price_df(ticker, "1wk", 104, yf_period="2y")

    first = [("price", price)]
    if ticker not in _stock_db_symbol_set():       # 처음 보는 종목: 시세가 있는지 먼저 확인 (없는 종목이면 1건으로 끝)
        res = price()
        if res[0] is None or res[0].empty:
            return data, res
        first = [("price", lambda: res)]
    if use_toss:                                   # 토스 주봉은 일봉 캐시로 만든다 → 일봉 다음에 받아야 두 번 받지 않음
        inner = first[0][1]

        def price_then_week():
            res = inner()
            data.put_extra("week", week())
            return res
        first = [("price", price_then_week)]
        if is_kr:                                  # 정규장 일봉에 필요한 자료 → 토스 일봉과 동시에 받는다
            first += [("kr_day", lambda: _kr_day_history(ticker)), ("naver_rt", lambda: _kr_quote_refs(ticker))]
    else:
        first.append(("week", week))

    extra = [("market", lambda: fetch_market_context(is_kr)), ("macro", lambda: get_macro_snapshot(is_kr))]
    if is_kr:
        if not use_toss:
            extra.append(("naver_rt", lambda: _kr_quote_refs(ticker)))
        extra += [("naver_annual", lambda: fetch_naver_fundamentals(code)),
                  ("naver_integ", lambda: fetch_naver_integration(code)),
                  ("naver_quarter", lambda: fetch_kr_quarterly_data(code)),
                  ("summary", lambda: _summary_ko(data.info.get("longBusinessSummary", "")))]
        extra += [(f"dart_{y}", lambda y=y: prefetch_dart_year(code, y)) for y in dart_years()]
    elif not use_toss:
        extra.append(("last_price", lambda: safe_float(getattr(data.fast_info, "last_price", None))))
    data.prefetch(first=first, extra=extra, wrap=_with_app_context)
    return data, data.take("price", price)


def _record_verdict_view(ticker, name, ai_result, price):
    """sa-v232 S1: 백그라운드에서 일봉 종합 판정 1건 기록 (월별 AiCache, use_mem=False · 외부 호출 0)."""
    try:
        with app.app_context():
            verdict_forward.record_view(ticker, name, verdict_forward.market_of(ticker), ai_result, price, ai_cache)
    except Exception as e:
        try:
            db.session.rollback()
        except Exception:
            pass
        app.logger.warning(f"[verdict_fwd] {ticker} 기록 실패: {e}")


@app.route("/api/analyze/verdict-forward", methods=["GET"])
def analyze_verdict_forward():
    """종목 상세 종합 판정 전진 성과 요약 (캐시만 읽음, 외부 호출 0)."""
    try:
        return jsonify(verdict_forward.summary(ai_cache))
    except Exception as e:
        db.session.rollback()
        app.logger.warning(f"[verdict_fwd] 요약 실패: {e}")
        return jsonify({"error": "요약을 불러오지 못했습니다."}), 500


@app.route("/api/analyze", methods=["GET"])
def analyze():
    ticker = request.args.get("ticker", "").strip().upper()
    period = "max"
    interval = request.args.get("interval", "1d")

    if interval not in ("1d", "1wk", "1mo"):
        interval = "1d"

    INTERVAL_LABELS = {"1d": "일봉", "1wk": "주봉", "1mo": "월봉"}
    interval_label = INTERVAL_LABELS[interval]

    # period별 차트 봉 수 (선택한 기간 전체 표시)
    PERIOD_BARS = {
        "3mo": 65,   "6mo": 130,  "1y": 260,
        "2y": 520,   "5y": 1300,  "10y": 2600, "max": 99999,
    }
    chart_bars = PERIOD_BARS.get(period, 130)

    # 주봉/월봉인데 기간이 너무 짧으면 자동 확장
    MIN_PERIOD = {"1wk": "1y", "1mo": "5y"}
    SHORT_PERIODS = ("3mo", "6mo")
    if interval in MIN_PERIOD and period in SHORT_PERIODS:
        period = MIN_PERIOD[interval]

    if not ticker:
        return jsonify({"error": "티커를 입력해주세요"}), 400
    # 비정상 티커는 외부 조회 · 캐시 기록 전에 바로 거절 (관심종목과 같은 규칙: 영문 대문자 · 숫자 · . - ^ =, 30자 이하)
    if not _norm_ticker(ticker):
        return jsonify({"error": "종목 코드 형식이 올바르지 않습니다"}), 400

    # 5분 안에 같은 종목·봉을 분석했으면 그 결과를 쓰고, 내 포지션만 새로 붙인다
    cached = _analyze_cache_get((ticker, interval))
    if not cached:
        # 다른 프로세스나 재시작 전에 만든 결과가 DB 에 있으면 그것을 쓴다
        try:
            dbb = ai_cache.get(f"analysis_body:{_ANALYZE_VER}:{ticker}:{interval}", use_mem=False)
            dbc = ai_cache.get(f"analysis_ctx:{ticker}") if dbb else None
            if dbb and dbc:
                import gzip as _gz, base64 as _b64
                body = _gz.decompress(_b64.b64decode(dbb[0]["b"])).decode("utf-8")
                _analyze_cache_put((ticker, interval), body, dbc[0], ts=dbb[0].get("ts"),   # 남은 수명만큼만
                                   ses=dbb[0].get("ses"), open_=dbb[0].get("open"))
                cached = _analyze_cache_get((ticker, interval))
                app.logger.debug(f"[analyze] ticker={ticker} DB 캐시 사용")
        except Exception as e:
            app.logger.warning(f"[analyze] ticker={ticker} DB 캐시 읽기 실패: {e}")
    if cached and not _analyze_cache_fresh(cached, ticker):
        cached = None                      # 세션(정규 ↔ 장외)이 바뀌었거나 미확정 종가 본문이 60초 지남 → 새로 계산
    if cached:
        ctx = cached[2]
        try:
            pos = _position_for(ticker, ctx["stock_data"], ctx["current_price"], ctx["ai_result"])
        except Exception:
            pos = None
        return _analyze_response(cached[1], pos, ticker)

    try:
        # 가격 df: 토스 우선, yfinance 폴백 (펀더멘털용 stock 객체는 yfinance 유지)
        # 지표(MA120 등) 계산 위해 chart_bars + 버퍼만큼 확보
        df_min_bars = max(chart_bars + 130, 260) if chart_bars < 99999 else 800
        # sa-v274: 아래에서 쓸 외부 자료를 먼저 동시에 받아 둔다. stock 은 yf.Ticker 처럼 읽히는 StockData
        stock, (df, price_source) = _prefetch_analysis(ticker, interval, df_min_bars, period)

        if df is None or df.empty:
            return jsonify({"error": f"'{ticker}' 데이터를 찾을 수 없습니다. 티커를 확인해주세요."}), 404

        info = stock.info_at(safe_float(df["Close"].dropna().iloc[-1]) if df["Close"].notna().any() else None)

        # ── 한국 주식 재무 데이터 보완 (네이버 금융) ────────────────
        is_korean = ticker.upper().endswith(".KS") or ticker.upper().endswith(".KQ")
        if is_korean:
            krx_code = ticker.split(".")[0]
            naver = fetch_naver_fundamentals(krx_code)

            # 현재가 기준 PER/PBR 직접 계산 (네이버 역사 테이블 값 ×)
            ref_price = safe_float(info.get("currentPrice")) or safe_float(info.get("previousClose"))
            # PER: 스크리너·비교와 같은 기준 = 최근 4분기(TTM) EPS, 없으면 직전 연간 EPS
            integ = fetch_naver_integration(krx_code) or {}
            kr_eps, kr_basis = kr_per_basis(krx_code)
            if kr_basis and not kr_eps:                    # 최근 4분기 적자 → PER 없음
                info["trailingPE"] = None
                info["_pe_basis"] = kr_basis
            if kr_eps:
                info["trailingEps"] = kr_eps
                info["_pe_basis"] = kr_basis
                if ref_price:
                    info["trailingPE"] = round(ref_price / kr_eps, 2)
            kr_bps = integ.get("bps") or (naver or {}).get("bps")
            if kr_bps and ref_price:
                info["bookValue"]   = kr_bps
                info["priceToBook"] = round(ref_price / kr_bps, 2)
            if integ.get("dps"):
                naver = dict(naver or {}, dps=integ["dps"])        # 배당도 같은 출처
            if naver and ref_price:
                # 선행PER: Yahoo forwardPE 는 어느 해 추정치인지 불분명하고(삼성전자 2.4x 등) 네이버와 어긋난다.
                # 네이버 컨센서스(확정 다음 해) EPS 로 계산하고 기준 연도를 같이 내려준다.
                if naver.get("cns_eps"):
                    info["forwardPE"] = round(ref_price / naver["cns_eps"], 2)
                    info["_fwd_pe_year"] = naver["cns_year"][2:]
                    info["_fwd_pe_basis"] = f"네이버 컨센서스 {naver['cns_year']}년 추정 EPS {naver['cns_eps']:,.0f}원 기준"
                else:
                    info["forwardPE"] = None       # 출처가 불분명한 값은 표시하지 않음

            # 배당수익률: 네이버 DPS / 현재가로 직접 계산
            if naver.get("dps") and ref_price:
                info["_naver_div_yield"] = naver["dps"] / ref_price

        # NaN 행 제거 (한국 주식 등 마지막 행이 NaN일 수 있음)
        df = df.dropna(subset=["Close", "Open", "High", "Low"])
        if df.empty:
            return jsonify({"error": f"'{ticker}' 유효한 가격 데이터가 없습니다."}), 404

        df = add_all_indicators(df)

        # ── 주봉 데이터 (추세 보조 지표용) ──────────────────────────────
        df_weekly = None
        try:
            df_w_raw, _wsrc = stock.take("week", lambda: _get_price_df(ticker, "1wk", 104, yf_period="2y"))
            if df_w_raw is not None:
                df_w_raw = df_w_raw.dropna(subset=["Close", "Open", "High", "Low"])
                if not df_w_raw.empty:
                    df_weekly = add_all_indicators(df_w_raw)
        except Exception:
            df_weekly = None

        try:
            _macro = get_macro_snapshot(is_korean)
        except Exception:
            _macro = None
        # 강세장 Risk-Off 완화 (AI 봇과 같은 market_regime 기준, 캐시만): 매크로 칸 '경계 · 지수 강세' · 음수 감점 절반
        try:
            _bull = market_regime.get_bull("KR" if is_korean else "US")
        except Exception:
            _bull = {"on": False}
        _mreg = (_macro or {}).get("regime")
        if _mreg:
            _mreg = dict(_mreg, bull_override=bool(_bull.get("on")), bull_reason=_bull.get("reason"))
        # 주봉 · 월봉 분석이어도 매도선(50일선) · 20일 고가는 일봉으로 (토스는 60초 일봉 캐시, 못 받으면 매도선 없음 → 손절 -7%)
        _day = None
        if interval != "1d":
            _day = _get_price_df(ticker, "1d", 260, yf_period="1y")[0]
            _day = _day.dropna(subset=["Close", "High"]) if _day is not None else df.iloc[:0]
        ai_result = analyze_signals(df, info, df_weekly=df_weekly, stock=stock, macro=_mreg, df_daily=_day)
        ai_result["bull_override"] = {k: _bull.get(k) for k in ("on", "label", "reason", "index", "close", "ma20", "ret5", "vix")}
        # 📈 중장기 추세 모드: 대표 지수 종가 > MA20 (봇과 같은 시장 필터, 이미 조회된 지수 캐시만)
        if ai_result.get("trend_long_plan"):
            try:
                _it = _index_trend("KR" if is_korean else "US")
                _tp = ai_result["trend_long_plan"]
                _tp["index_above_ma20"] = (bool(_it["close"] > _it["ma20"]) if (_it and _it.get("ma20")) else None)
                _tp["entry_ready"] = tl_entry_ready(_tp["signal_state"], _tp.get("vol_ok"), _tp["index_above_ma20"], _tp.get("fund_ok"))
            except Exception:
                pass
            # v2: 저장된 RS 순위 · 백분위 · 점수(trend_setups DB) + 지수 120일선 국면(메모리 · ai_cache) — 외부 호출 0
            try:
                _tp = ai_result["trend_long_plan"]
                _v2 = {k: _tp.get(k) for k in TL_V2_KEYS}
                _mk = "KR" if is_korean else "US"
                _row = (TrendSetup.query.filter_by(market=_mk, ticker=ticker)
                        .with_entities(TrendSetup.rs_rank, TrendSetup.rs_pct, TrendSetup.rs_score).first())
                if _row and _row[0] is not None:
                    _v2.update(rs_rank=_row[0], rs_pct=_row[1], rs_score=_row[2] if _row[2] is not None else _v2.get("rs_score"))
                _rg = trend_setups.regime_of(_mk) or {}
                _v2.update(index_above_ma120=_rg.get("above_ma120"), ma120_dist_pct=_rg.get("ma120_dist_pct"),
                           index_name=_rg.get("index") or _v2.get("index_name"))
                _new = _tl_plan(_tp["price"], _tp.get("high55"), _tp.get("low20"), _tp.get("vol_ratio"),
                                _tp.get("index_above_ma20"), _tp.get("currency"), _tp.get("vol_prev_day"),
                                fund_score=_tp.get("fund_score"), **_v2)
                if _new:
                    ai_result["trend_long_plan"] = _new
            except Exception as _e:
                app.logger.debug(f"[analyze] trend v2 주입 실패 {ticker}: {_e}")

        # 차트용 데이터
        chart_df = df.tail(chart_bars).copy()
        chart_df.index = chart_df.index.strftime("%Y-%m-%d")

        def series(col):
            return [_cf(v) for v in chart_df[col]] if col in chart_df.columns else []

        chart_data = {
            "dates": chart_df.index.tolist(),
            "open": [_cf(v) for v in chart_df["Open"]],
            "high": [_cf(v) for v in chart_df["High"]],
            "low": [_cf(v) for v in chart_df["Low"]],
            "close": [_cf(v) for v in chart_df["Close"]],
            "volume": [_cv(v) for v in chart_df["Volume"]],
            "ma5": series("MA5"),
            "ma20": series("MA20"),
            "ma60": series("MA60"),
            "ma120": series("MA120"),
            "bb_upper": series("BB_upper"),
            "bb_mid": series("BB_mid"),
            "bb_lower": series("BB_lower"),
            "dc55_high": series("DC55_high"),        # 돈치안: 직전 55일 고가(돌파선) · 직전 20일 저가(청산선)
            "dc20_low": series("DC20_low"),
            "tenkan": series("tenkan"),
            "kijun": series("kijun"),
            "senkou_a": series("senkou_a"),
            "senkou_b": series("senkou_b"),
            "ahead": _cloud_ahead(df, ticker, interval),
            "rsi": series("RSI"),
            "macd": series("MACD"),
            "macd_signal": series("MACD_signal"),
            "macd_hist": series("MACD_hist"),
        }

        # ── 실시간 가격 시도 ──────────────────────────────────────────
        # 우선순위:
        #   1. 한국 종목 → 네이버 폴링 API (~1분 지연)
        #   2. 폴백 → yfinance fast_info.last_price (15~20분 지연)
        # ⚠️ fast_info.previous_close는 가끔 틀린 값을 줘서(이틀 전 종가 등)
        #    이전 종가는 항상 히스토리(df)에서 직접 계산합니다.
        history_close      = safe_float(df["Close"].iloc[-1])
        history_prev_close = safe_float(df["Close"].iloc[-2]) if len(df) >= 2 else None

        # 마지막 히스토리 봉이 '오늘' 인지 판별 → prev_close 정확도 결정
        is_last_bar_today = False
        try:
            last_ts = df.index[-1]
            market_tz = market_hours.TZ[market_hours.market_of(ticker)]
            if hasattr(last_ts, "tz"):
                last_ts_local = (
                    last_ts.tz_localize(market_tz) if last_ts.tz is None
                    else last_ts.tz_convert(market_tz)
                )
                today_market = pd.Timestamp.now(tz=market_tz).normalize()
                is_last_bar_today = last_ts_local.normalize() >= today_market
        except Exception:
            pass

        realtime_price  = None
        realtime_source = None  # "toss" | "naver" | "yfinance"
        toss_session    = None  # 토스 응답에 세션 구분 필드가 있을 때만 "extended" | "regular"

        # 1) 토스증권 우선 (한국+미국 모두 실시간)
        if toss_api.is_enabled() and toss_api.is_eligible(ticker):
            try:
                tp = toss_api.get_price_info(ticker)
                if tp and tp.get("price"):
                    realtime_price  = safe_float(tp["price"])
                    realtime_source = "toss"
                    toss_session    = tp.get("session")
            except Exception:
                pass

        # 2) 한국 종목 → 네이버 폴백 (~1분 지연)
        if not realtime_price and is_korean:
            nv = fetch_naver_realtime_price(ticker.split(".")[0])
            if nv and nv.get("current_price"):
                realtime_price  = nv.get("current_price")
                realtime_source = "naver"

        # 3) 폴백: yfinance fast_info.last_price (previous_close는 신뢰 안함)
        if not realtime_price:
            try:
                realtime_price = stock.take(
                    "last_price", lambda: safe_float(getattr(stock.fast_info, "last_price", None)))
                if realtime_price:
                    realtime_source = "yfinance"
            except Exception:
                pass

        # 시장 개장 여부 (대략적 — KST/EST 기준)
        is_market_open_now = _is_market_open(ticker)

        # ── 가격/이전 종가 결정 (히스토리 우선) ──
        # 실시간가가 있고 (장중 OR 히스토리 종가와 다름)면 실시간 사용
        realtime_useful = (
            realtime_price is not None and
            (is_market_open_now or
             (history_close and abs(realtime_price - history_close) > 1e-6))
        )

        if realtime_useful:
            current_price = realtime_price
            # 마지막 봉이 오늘 인트라데이면 → 이전 종가는 iloc[-2] (어제)
            # 마지막 봉이 어제 종가면 → iloc[-1] 자체가 이전 종가
            prev_close  = history_prev_close if is_last_bar_today else history_close
            is_realtime = is_market_open_now
        else:
            # 실시간 데이터 없음 → 가장 최근 종가 표시
            current_price = history_close
            prev_close    = history_prev_close
            is_realtime   = False
            realtime_source = None

        price_change     = round(current_price - prev_close, 2) if (current_price and prev_close) else None
        price_change_pct = round((price_change / prev_close) * 100, 2) if (price_change and prev_close) else None
        # 정규장 종가: 장이 닫혀 있을 때 일봉 끝에 시간외 봉(토스 프리마켓·주간거래)이 붙어 있으면 그 앞 봉
        regular_close, regular_prev, extended_bar, regular_bar_ts = regular_session_close(
            df, is_korean, is_market_open_now, market=market_hours.market_of(ticker))
        if extended_bar:
            # 마지막 봉 종가(=시간외 가격)와 토스 실시간가가 같아 '실시간 아님'으로 빠지던 경우도 시간외 가격으로 본다
            if not realtime_useful:
                current_price = history_close
                realtime_source = price_source
            prev_close = regular_close
            price_change     = round(current_price - prev_close, 2) if (current_price and prev_close) else None
            price_change_pct = round((price_change / prev_close) * 100, 2) if (price_change and prev_close) else None
        is_extended_hours_price = extended_hours_flag(
            current_price, regular_close, bool(realtime_source) or extended_bar, is_market_open_now, is_korean, toss_session)
        asia_market = _asia_market(ticker)
        if asia_market:
            is_extended_hours_price = is_realtime = False      # 일본 · 홍콩: 장외 시세 없음 · 15분 지연 시세뿐

        # 한국 종목: 전일 종가·정규장 종가는 KRX 공식값(네이버 closePrice − 전일 대비)으로 맞춘다.
        # 토스 일봉은 대체거래소(NXT) 시간외 체결이 섞여 전날 봉 종가가 KRX 종가와 다를 수 있어
        # (253450 11/20: 토스 30,600 vs KRX 31,350) 화면마다 등락률이 달라지던 것을 막는다.
        # sa-v235 장외 시세: 기본값을 먼저 두고(정규장 · 미확정이면 그대로) 장외에서만 채운다
        regular_close_exact = False
        ext_market = None
        regular_change = None
        regular_change_pct = None
        ext_quote = None
        cur_session = _cur_session(ticker)
        if not is_korean and not is_market_open_now:
            regular_close_exact = bool(regular_close)
            if regular_close and regular_prev:
                regular_change = round(regular_close - regular_prev, 4)
                regular_change_pct = round(regular_change / regular_prev * 100, 2)
            ext_quote = _ext_quote(ticker, regular_close=regular_close)
            if cur_session == "overnight" and is_extended_hours_price:
                # 자정 전 야간장: 마지막 봉이 '오늘'이라 위에서 하루 전 종가와 비교된다 → 방금 끝난 정규장 종가 대비
                prev_close = regular_close
                price_change     = round(current_price - prev_close, 2) if (current_price and prev_close) else None
                price_change_pct = round((price_change / prev_close) * 100, 2) if (price_change and prev_close) else None
        if is_korean and current_price:
            try:
                kref = krx_ref.refs([ticker]).get(ticker)
            except Exception:
                kref = None
            if kref:
                if is_market_open_now:
                    if kref.get("date") == krx_ref.today_kst():
                        prev_close = kref["prev"]
                else:
                    _krc = _kr_regular_close(ticker)
                    if _krc and _krc.get("close") and _krc.get("prev"):
                        # 확정 정규장 종가(네이버 마감 확정 · Yahoo 당일 봉) — 상단은 정규장, 장외 체결은 따로 1줄
                        regular_close_exact = True
                        regular_close = _krc["close"]
                        regular_prev = _krc["prev"]
                        regular_change = round(regular_close - regular_prev, 2)
                        regular_change_pct = round(regular_change / regular_prev * 100, 2)
                        ext_quote = _ext_quote(ticker, regular_close=regular_close)
                        if ext_quote:
                            current_price = ext_quote["price"]
                            is_extended_hours_price = True
                            prev_close = regular_close
                            realtime_source = "naver"
                        elif cur_session in _KR_EXT_ACTIVE:
                            current_price = regular_close             # 장외 세션인데 아직 체결 없음 (비NXT 08:00~08:50 · ETF 등)
                            is_extended_hours_price = False
                            prev_close = regular_prev
                        else:
                            # 마감(closed): 토스 · 네이버 마지막가를 후보로 두고 확정 종가와 비교 → '시간외 마감' 여부
                            _cand = realtime_price if realtime_price else (current_price if extended_bar else None)
                            current_price = _cand or regular_close
                            is_extended_hours_price = extended_hours_flag(
                                current_price, regular_close, True, False, True, toss_session)
                            prev_close = regular_close if is_extended_hours_price else regular_prev
                    else:
                        regular_close = kref["close"]                  # 마지막 정규장(KRX) 종가
                        if not (realtime_useful or extended_bar):
                            current_price = regular_close              # 실시간가가 없으면 토스 일봉 대신 KRX 종가
                        is_extended_hours_price = extended_hours_flag(
                            current_price, regular_close, bool(realtime_source) or extended_bar, False, True, toss_session)
                        prev_close = regular_close if is_extended_hours_price else kref["prev"]
                price_change     = round(current_price - prev_close, 2) if (current_price and prev_close) else None
                price_change_pct = round((price_change / prev_close) * 100, 2) if (price_change and prev_close) else None

        if not is_market_open_now and (regular_close_exact or not is_korean):
            try:
                ext_market = build_ext_market(is_korean, is_market_open_now, cur_session, ext_quote, regular_close,
                                              current_price, is_extended_hours_price)
            except Exception as _e:
                app.logger.debug(f"[analyze] ext_market {ticker}: {_e}")
                ext_market = None

        # 데이터 기준 시각 (정규장 마지막 봉; 시간외 봉은 '장 마감 · ○/○ 기준' 에 쓰지 않는다)
        try:
            last_bar_ts = regular_bar_ts if extended_bar else df.index[-1]
            data_timestamp = last_bar_ts.isoformat() if last_bar_ts else None
        except Exception:
            data_timestamp = None

        # 카드 '현재가 대비' · 풀백 배너 · 진입 신뢰도를 화면 상단 현재가(실시간가)와 같은 기준으로
        try:
            from analysis.ai_analysis import apply_live_price
            apply_live_price(ai_result, current_price)
        except Exception:
            pass

        # 52주 고가/저가
        year_high = safe_float(df["High"].tail(252).max())
        year_low = safe_float(df["Low"].tail(252).min())

        # ── 분기 실적 (매출 + EPS, 발표치 + 추정치) ──────────────────────
        revenue_quarters = []
        eps_quarters     = []
        try:
            # 1. 실제 매출 from quarterly_income_stmt
            qf = None
            try:
                qf = stock.quarterly_income_stmt
            except Exception:
                try:
                    qf = stock.quarterly_financials
                except Exception:
                    pass
            rev_by_period = {}          # "YYYY-MM" → actual_revenue
            if qf is not None and not qf.empty:
                rev_row = None
                # 야후 분기 자료는 2026-12 현재 'Total Revenue' 없이 'Operating Revenue' 만 준다 (sa-v287)
                for key in ["Total Revenue", "Revenue", "TotalRevenue", "Operating Revenue", "OperatingRevenue"]:
                    if key in qf.index and qf.loc[key].notna().any():
                        rev_row = qf.loc[key]
                        break
                if rev_row is not None:
                    rev = rev_row.dropna().sort_index(ascending=False)
                    for i, (idx, val) in enumerate(rev.items()):
                        if i >= 5:
                            break
                        rev_by_period[str(idx)[:7]] = safe_float(val)

            # 2. EPS 발표치 from quarterly_income_stmt (Diluted EPS / Basic EPS)
            eps_act_by_period = {}   # "YYYY-MM" → actual_eps
            if qf is not None and not qf.empty:
                eps_inc_row = None
                for key in ["Diluted EPS", "Basic EPS", "EPS"]:
                    if key in qf.index:
                        eps_inc_row = qf.loc[key]
                        break
                if eps_inc_row is not None:
                    eps_inc = eps_inc_row.dropna().sort_index(ascending=False)
                    for i, (idx, val) in enumerate(eps_inc.items()):
                        if i >= 5:
                            break
                        eps_act_by_period[str(idx)[:7]] = safe_float(val)

            # 3. EPS 추정치 + 매출 추정치 from earnings_dates / earnings_history
            rev_est_by_period = {}   # "YYYY-MM" → revenue_estimate
            eps_est_by_period = {}   # "YYYY-MM" → eps_estimate
            eps_surp_by_period = {}  # "YYYY-MM" → surprise_pct

            def _get_col(r, *keys):
                """컬럼명 변형 대응: 공백·대소문자 무시 fuzzy match"""
                for k in keys:
                    v = safe_float(r.get(k))
                    if v is not None:
                        return v
                    for col in (r.index if hasattr(r, 'index') else []):
                        if col.strip().lower() == k.strip().lower():
                            return safe_float(r[col])
                return None

            def _earnings_period(ts):
                """earnings 발표일 → 해당 분기 말 월 문자열 (YYYY-MM)"""
                t = pd.Timestamp(ts)
                return (t - pd.Timedelta(days=30)).strftime('%Y-%m')

            # --- 소스 1: get_earnings_dates (Yahoo Finance 컨센서스) ---
            try:
                try:
                    ed = stock.get_earnings_dates(limit=20)
                except Exception:
                    ed = getattr(stock, 'earnings_dates', None)

                if ed is not None and not ed.empty:
                    for date, row in ed.sort_index(ascending=False).iterrows():
                        period  = _earnings_period(date)
                        eps_est = _get_col(row, 'EPS Estimate', 'epsestimate', 'eps estimate')
                        eps_rep = _get_col(row, 'Reported EPS', 'epsactual', 'reported eps')
                        surp    = _get_col(row, 'Surprise(%)', 'epssurprisepct', 'surprise(%)')
                        rev_est = _get_col(row, 'Revenue Estimate', 'revenueestimate')
                        if rev_est and not _near_period_exists(period, rev_est_by_period):
                            rev_est_by_period[period] = rev_est
                        if eps_est is not None and not _near_period_exists(period, eps_est_by_period):
                            eps_est_by_period[period] = eps_est
                        if surp is not None and not _near_period_exists(period, eps_surp_by_period):
                            eps_surp_by_period[period] = surp
                        # 발표치는 quarterly_income_stmt 가 우선 → 근접 분기 없을 때만 보완
                        if eps_rep is not None and not _near_period_exists(period, eps_act_by_period):
                            eps_act_by_period[period] = eps_rep
            except Exception:
                pass

            # --- 소스 2: earnings_history (epsEstimate/epsActual 컬럼 직접 제공) ---
            try:
                eh = getattr(stock, 'earnings_history', None)
                if eh is not None and not eh.empty:
                    for date, row in eh.sort_index(ascending=False).iterrows():
                        period  = _earnings_period(date)
                        eps_est = _get_col(row, 'epsEstimate', 'eps_estimate', 'EPS Estimate')
                        eps_rep = _get_col(row, 'epsActual', 'eps_actual', 'Reported EPS')
                        surp_pct = _get_col(row, 'surprisePercent', 'surprise_percent', 'Surprise(%)')
                        if eps_est is not None and not _near_period_exists(period, eps_est_by_period):
                            eps_est_by_period[period] = eps_est
                        if surp_pct is not None and not _near_period_exists(period, eps_surp_by_period):
                            eps_surp_by_period[period] = round(surp_pct * 100, 1) if abs(surp_pct) < 5 else round(surp_pct, 1)
                        if eps_rep is not None and not _near_period_exists(period, eps_act_by_period):
                            eps_act_by_period[period] = eps_rep
            except Exception:
                pass

            app.logger.debug(f"[EPS est] {ticker}: act={list(eps_act_by_period.keys())[:6]} est={list(eps_est_by_period.keys())[:6]}")

            # 4. 매출 리스트 (추정치 매칭, 최신순)
            for period, actual in sorted(rev_by_period.items(), reverse=True)[:5]:
                revenue_quarters.append({
                    "period":   period,
                    "actual":   actual,
                    "estimate": _match_estimate(period, rev_est_by_period),
                })

            # 5. EPS 리스트 (추정치·surprise 매칭, 최신순 5개로 컷)
            #    earnings_dates/history 합치면 20+ 개 쌓일 수 있으므로 명시적 제한
            sorted_eps = sorted(eps_act_by_period.items(), reverse=True)[:5]
            for period, actual in sorted_eps:
                estimate = _match_estimate(period, eps_est_by_period)
                surp     = eps_surp_by_period.get(period)
                if surp is None and actual is not None and estimate is not None and estimate != 0:
                    surp = round((actual - estimate) / abs(estimate) * 100, 1)
                eps_quarters.append({
                    "period":       period,
                    "actual":       actual,
                    "estimate":     estimate,
                    "surprise_pct": surp,
                })

        except Exception as e:
            app.logger.error(f"quarter_results fetch: {e}")
            revenue_quarters = []
            eps_quarters     = []

        # ── 분기 영업이익: 미국 = quarterly_income_stmt 발표치, 한국 = 네이버·DART (발표치 + 추정치) ──
        oi_quarters = []
        if not is_korean:
            try:
                if qf is not None and not qf.empty:
                    for key in ["Operating Income", "OperatingIncome", "EBIT"]:
                        if key in qf.index:
                            for idx, val in qf.loc[key].dropna().sort_index(ascending=False).items():
                                v = safe_float(val)
                                if v is not None and len(oi_quarters) < 5:
                                    oi_quarters.append({"period": str(idx)[:7], "actual": v, "estimate": None})
                            break
            except Exception as e:
                app.logger.debug(f"us oi_quarters: {e}")
        if is_korean:
            try:
                krx_code = ticker.split(".")[0]

                # 네이버 분기 API → actuals + estimates 모두 수집
                kr_data = fetch_kr_quarterly_data(krx_code)
                kr_rev_act = kr_data["rev_act"]
                kr_oi_act  = kr_data["oi_act"]
                kr_rev_est = kr_data["rev_est"]
                kr_oi_est  = kr_data["oi_est"]

                # DART (전자공시) 데이터 머지 (가장 빠르고 정확, API key 있을 때만)
                dart_data = fetch_dart_quarterly(krx_code)
                if dart_data["rev_act"]:
                    # DART 값으로 덮어쓰기 (가장 신뢰)
                    for p, v in dart_data["rev_act"].items():
                        kr_rev_act[p] = v
                    for p, v in dart_data["oi_act"].items():
                        kr_oi_act[p] = v
                    app.logger.debug(f"[KR qtr] DART merged for {krx_code}")

                app.logger.debug(
                    f"[KR qtr] {krx_code}: act_periods={sorted(kr_rev_act.keys())} "
                    f"est_periods={sorted(kr_rev_est.keys())}"
                )

                # ── 매출: 네이버 actuals 우선 머지 (yfinance 보다 최신) ──
                existing_periods = {q["period"] for q in revenue_quarters}
                # 네이버에만 있는 더 최신 actual 분기 추가
                for period, val in sorted(kr_rev_act.items(), reverse=True):
                    if period not in existing_periods:
                        revenue_quarters.append({
                            "period":   period,
                            "actual":   val,
                            "estimate": _match_estimate(period, kr_rev_est),
                        })
                        existing_periods.add(period)
                # 앞으로 발표될 분기 (actual 없고 estimate만 있는 경우) - 1개까지 추가
                future_est_periods = sorted(
                    [p for p in kr_rev_est.keys()
                     if p not in existing_periods
                     and p > max(kr_rev_act.keys(), default="")]
                )
                for period in future_est_periods[:1]:    # 가장 가까운 1개만
                    revenue_quarters.append({
                        "period":   period,
                        "actual":   None,                # 아직 미발표
                        "estimate": kr_rev_est[period],
                    })
                # yfinance actual 보강
                for q in revenue_quarters:
                    if q["period"] in kr_rev_act and q.get("actual") is None:
                        q["actual"] = kr_rev_act[q["period"]]
                    if q.get("estimate") is None:
                        q["estimate"] = _match_estimate(q["period"], kr_rev_est)
                # 최신 5개로 컷 (period DESC)
                revenue_quarters.sort(key=lambda x: x["period"], reverse=True)
                revenue_quarters[:] = revenue_quarters[:5]

                # ── 영업이익: 네이버 actuals + estimates 우선 ──
                yf_oi_act = {}
                if qf is not None and not qf.empty:
                    oi_row = None
                    for key in ["Operating Income", "OperatingIncome", "EBIT"]:
                        if key in qf.index:
                            oi_row = qf.loc[key]
                            break
                    if oi_row is not None:
                        for idx, val in oi_row.dropna().items():
                            period = str(idx)[:7]
                            v = safe_float(val)
                            if v is not None:
                                yf_oi_act[period] = v

                # 네이버 actuals 머지 (네이버가 더 최신)
                merged_oi_act = {**yf_oi_act, **kr_oi_act}
                merged_periods = set(merged_oi_act.keys())

                # 앞으로 발표될 분기 (estimate만 있음) 1개 추가
                future_oi_est = sorted(
                    [p for p in kr_oi_est.keys()
                     if p not in merged_periods
                     and p > max(merged_oi_act.keys(), default="")]
                )
                for period in future_oi_est[:1]:
                    oi_quarters.append({
                        "period":   period,
                        "actual":   None,
                        "estimate": kr_oi_est[period],
                    })
                for period, actual in sorted(merged_oi_act.items(), reverse=True):
                    oi_quarters.append({
                        "period":   period,
                        "actual":   actual,
                        "estimate": _match_estimate(period, kr_oi_est),
                    })

                # 최신 5개로 컷 (period DESC)
                oi_quarters.sort(key=lambda x: x["period"], reverse=True)
                oi_quarters[:] = oi_quarters[:5]
            except Exception as e:
                app.logger.error(f"oi_quarters fetch: {e}")

        try:
            from analysis.ai_analysis import volume_bar as _volume_bar
            _vb = _volume_bar(df)
        except Exception:
            _vb = None
        stock_data = {
            "ticker": ticker,
            "name": us_names.format_display_name(ticker, _display_name(ticker, info)),   # 미국: 'NVIDIA (엔비디아)' (sa-v207)
            "current_price": current_price,
            "prev_close": prev_close,
            "price_change": price_change,
            "price_change_pct": price_change_pct,
            "is_realtime": is_realtime,
            "is_market_open": is_market_open_now,
            **_us_session_fields(ticker),        # 미국 23시간 세션 (한국 종목은 None) — 응답 최상위에도 새로 붙음
            **_kr_session_fields(ticker),        # 한국 장외 세션 (sa-v235, 미국 종목은 None)
            **_asia_session_fields(ticker),      # 일본 · 홍콩 장 상태 (sa-v305, 그 외는 None)
            "data_timestamp": data_timestamp,
            "fetched_at": datetime.utcnow().isoformat() + "Z",
            "realtime_source": realtime_source,  # "toss" | "naver" | "yfinance" | null
            "regular_close": regular_close,      # 최신 일봉(정규장) 종가
            "is_extended_hours_price": is_extended_hours_price,   # 현재가에 시간외(프리·애프터마켓) 체결 반영
            "regular_prev": regular_prev,                # 정규장 종가의 직전 거래일 종가 (sa-v235)
            "regular_change": regular_change,            # 정규장 등락 (장외에서만, 확정 종가 기준)
            "regular_change_pct": regular_change_pct,
            "regular_close_exact": regular_close_exact,  # 한국: 확정 정규장 종가 조회 성공 · 미국: 장외 + 정규장 종가 있음
            "ext_market": ext_market,                    # 장외 시세 1줄 (시안 D) | None
            "chart_source": price_source,        # "toss" | "yfinance" (디버그용)
            "market_cap": info.get("marketCap"),
            # 거래량 (평균 대비): 마지막 봉이 0 · 평균의 5% 미만(장전 미완성 봉)이면 직전 완료 거래일 기준 (ai_analysis.volume_bar 공통)
            "volume": (_vb["volume"] if _vb else safe_float(df["Volume"].iloc[-1])),
            "avg_volume": (_vb["avg"] if _vb else safe_float(df["Volume"].tail(20).mean())),
            "volume_prev_day": bool(_vb and _vb["prev_day"]),
            "year_high": year_high,
            "year_low": year_low,
            "pe_ratio": (round(current_price / info["trailingEps"], 2)
                         if (is_korean and info.get("_pe_basis") and current_price and info.get("trailingEps"))
                         else safe_float(info.get("trailingPE"))),
            "pe_basis": info.get("_pe_basis") or ("TTM" if info.get("trailingPE") else None),
            "forward_pe": safe_float(info.get("forwardPE")),
            "forward_pe_year": info.get("_fwd_pe_year"),
            "forward_pe_basis": info.get("_fwd_pe_basis") or ("Yahoo 애널리스트 추정 EPS 기준" if info.get("forwardPE") else None),
            "pb_ratio": (round(current_price / info["bookValue"], 2)
                         if (is_korean and current_price and safe_float(info.get("bookValue")))
                         else safe_float(info.get("priceToBook"))),
            "eps": safe_float(info.get("trailingEps")),
            "dividend_yield": _calc_dividend_yield(info, current_price),
            # 미국 종목 공매도 (info 그대로, 추가 호출 없음). 한국 종목·자료 없음이면 None
            "short_interest": short_interest_from_info(info, ticker, info.get("currency", "USD")),
            "quote_type": (info.get("quoteType") or "").upper() or None,   # ETF 면 국내 공매도 잔고 칸을 띄우지 않음
            "sector": info.get("sector"),
            "industry": info.get("industry"),
            "currency": "KRW" if is_korean else info.get("currency", "USD"),   # 한국 종목은 Yahoo info 가 비어도 원화 (sa-v235)
            "financial_currency": info.get("financialCurrency"),        # 재무제표 통화 (홍콩 상장사는 위안 · 달러가 많음)
            "exchange": info.get("exchange"),
            "business_summary": (
                # 한국 종목인데 영문 summary 만 있으면 자동 번역
                _summary_ko(info.get("longBusinessSummary", ""))
                if (ticker.endswith(".KS") or ticker.endswith(".KQ"))
                else info.get("longBusinessSummary", "")
            ),
            "revenue_quarters": revenue_quarters,
            "eps_quarters":     eps_quarters,
            "oi_quarters":      oi_quarters,
        }
        # sa-v274: 야후가 막혀 받지 못했고 보관분도 없는 재무 자료 → 화면 '재무 자료 일부 누락', 본문 60초만 보관
        stock_data["fund_missing"] = fund_missing = stock.missing
        if fund_missing:
            app.logger.warning(f"[analyze] ticker={ticker} 재무 자료 누락: {','.join(fund_missing)}")
        try:                                   # 주도 섹터 Top 2 소속이면 헤더 배지 (AI 봇과 같은 market_regime 기준)
            stock_data["leading_sector"] = market_regime.leading_for(ticker)
        except Exception:
            db.session.rollback()
            stock_data["leading_sector"] = None
        try:                                   # 세부 강세 테마 Top 2 대표주면 보조 배지 (주도 섹터 배지가 없을 때만 표시)
            stock_data["leading_theme"] = market_regime.leading_theme_for(ticker)
        except Exception:
            db.session.rollback()
            stock_data["leading_theme"] = None
        stock_data.update(_discovery_facts(ticker, stock_data))      # sa-v286: 발굴 기준 배지 · 추세 점수 · 흑자 여부 (DB 만)
        try:                                   # sa-v232 S6: KRX 시장경보 배지 (AiCache 만, 외부 호출 0)
            stock_data["market_warning"] = kr_warnings.get_warning(ticker, ai_cache)
        except Exception:
            db.session.rollback()
            stock_data["market_warning"] = None

        def calc_return(days):
            if len(df) > days:
                try:
                    past = float(df["Close"].iloc[-(days + 1)])
                    cur  = float(df["Close"].iloc[-1])
                    return round((cur / past - 1) * 100, 2) if past else None
                except Exception:
                    return None
            return None

        stock_data["return_5d"]  = calc_return(5)
        stock_data["return_1m"]  = calc_return(21)
        stock_data["return_3m"]  = calc_return(63)
        stock_data["return_1y"]  = calc_return(252)

        # 기간별 고점 대비 현재가 하락률 (drawdown) — 현재가가 고점이면 신고가 갱신
        def calc_drawdown(days=None):
            try:
                sub = df if days is None else df.tail(days)
                if sub is None or len(sub) == 0:
                    return None
                col = "High" if "High" in sub.columns else "Close"
                high = float(sub[col].max())
                if not high or high <= 0 or current_price is None:
                    return None
                pct = (current_price / high - 1) * 100
                return {
                    "high":    round(high, 4),
                    "pct":     round(pct, 2),                      # 0 또는 음수 (고점 아래일 때)
                    "at_high": current_price >= high - 1e-9,       # 신고가 갱신 중
                }
            except Exception:
                return None

        stock_data["drawdowns"] = {
            "1w":  calc_drawdown(5),
            "1m":  calc_drawdown(21),
            "all": calc_drawdown(None),
        }

        # ── DCF 밸류에이션 ────────────────────────────────
        # 재무제표 조회(네트워크 3회)만 캐시하고, DCF 계산은 순수 수학이라
        # 매번 실시간 가격으로 재계산 → 역산 성장률이 항상 현재가 기준.
        try:
            stock_data["dcf"] = compute_dcf(
                ticker, info,
                *_get_financials(stock),
                current_price, stock_data.get("currency", "USD"),
                risk_free_rate=_get_risk_free_rate(stock_data.get("currency")),
                consensus_growth=_get_consensus_rev_growth(stock),
                # 최근 4개 분기 확정 실적(위에서 모은 분기 매출·영업이익)이 다 있으면 TTM 으로 출발
                ttm=ttm_from_quarters(revenue_quarters, oi_quarters),
            )
        except Exception as e:
            app.logger.warning(f"[dcf] {ticker}: {e}")
            stock_data["dcf"] = None

        # ── 밸류에이션 풋볼필드: DCF 범위 · 애널리스트 목표가 범위 · 52주 범위 (DCF 가 없어도 나머지는 그린다) ──
        _d = stock_data.get("dcf") or {}
        _sc = _d.get("scenarios") or {}
        _vals = [(_sc.get(k) or {}).get("fair_value") for k in ("bear", "base", "bull")]
        stock_data["valuation_ranges"] = {
            "current": current_price,
            "dcf": ({"low": min(v for v in _vals if v), "mid": _vals[1], "high": max(v for v in _vals if v),
                     "label": "적정 PBR" if _d.get("model") == "pb_roe" else "DCF 적정가"}
                    if _vals[1] and all(_vals) else None),
            "analyst": ({"low": safe_float(info.get("targetLowPrice")), "mid": safe_float(info.get("targetMeanPrice")),
                         "high": safe_float(info.get("targetHighPrice")), "count": info.get("numberOfAnalystOpinions")}
                        if safe_float(info.get("targetLowPrice")) and safe_float(info.get("targetHighPrice")) else None),
            "week52": ({"low": year_low, "high": year_high} if year_low and year_high else None),
        }

        is_kr_stock  = ticker.endswith('.KS') or ticker.endswith('.KQ')

        # ── 시장 컨텍스트 + 다가오는 이벤트 ──────────────────────────────
        try:
            stock_data["market_context"], stock_data["market_mood"] = build_market_context(
                ticker, is_kr_stock, stock_data.get("price_change_pct"))
        except Exception as e:
            app.logger.warning(f"market_context: {e}")
        try:
            stock_data["upcoming_events"] = fetch_upcoming_events(stock, info, ticker)
        except Exception as e:
            app.logger.warning(f"upcoming_events: {e}")

        # 뉴스·애널리스트·AI 기업 소개·AI 급등락 사유는 느려서(특히 AI 호출) 첫 화면을 붙잡지 않도록
        # /api/analyze/extra 로 분리했다. 화면은 시세·차트·판단을 먼저 그리고 이 섹션들을 나중에 채운다.
        news_data = analyst_data = move_reason = None

        # ── 내 포지션 데이터 (로그인된 경우) ──────────────────────────────
        position_data = _position_for(ticker, stock_data, current_price, ai_result)

        # 사용자와 무관한 본문은 캐시해 두고, 포지션만 요청마다 붙인다
        base_body = json.dumps(
            {
                "stock": stock_data, "analysis": ai_result, "chart": chart_data,
                "interval": interval, "interval_label": interval_label,
                "news": news_data, "analysts": analyst_data, "move_reason": move_reason,
                "extras_pending": True,
            },
            cls=NumpyEncoder, ensure_ascii=False,
        )
        _ctx = {"stock_data": stock_data, "info": info, "current_price": current_price, "ai_result": ai_result}
        _analyze_cache_put((ticker, interval), base_body, _ctx, ses=cur_session, open_=is_market_open_now)
        if interval == "1d" and not fund_missing:      # 자료가 빠진 점수는 성과 기록에 섞지 않는다. sa-v232 S1: 일봉 종합 판정 전진 기록 (종목당 하루 1건, 백그라운드 · 외부 호출 0)
            try:
                _BG_EXEC.submit(_record_verdict_view, ticker, stock_data.get("name"), ai_result, current_price)
            except Exception as e:
                app.logger.warning(f"[verdict_fwd] {ticker} 기록 예약 실패: {e}")
        if fund_missing:                       # 부실한 결과는 DB 에 남기지 않는다 (메모리 60초만)
            return _analyze_response(base_body, position_data, ticker)
        try:
            # numpy 값 등을 JSON 으로 정리해 DB 에 1시간 보관 (가벼운 맥락만, 차트 제외)
            _ctx_json = json.loads(json.dumps(_ctx, cls=NumpyEncoder, ensure_ascii=False))
            _BG_EXEC.submit(ai_cache.put, f"analysis_ctx:{ticker}", ticker, "analysis_ctx", _ctx_json, None, 3600)
            # 분석 본문(차트 포함, 수 MB)도 압축해 5분 보관 → 다른 프로세스·재시작 후 재진입도 즉시
            import gzip as _gz, base64 as _b64
            _packed = {"b": _b64.b64encode(_gz.compress(base_body.encode("utf-8"), 5)).decode("ascii"), "ts": time.time(),
                       "ses": cur_session, "open": is_market_open_now}
            _BG_EXEC.submit(ai_cache.put, f"analysis_body:{_ANALYZE_VER}:{ticker}:{interval}", ticker, "analysis_body",
                            _packed, None, _analyze_body_ttl(stock_data), False, True)
        except Exception as e:
            app.logger.warning(f"[analyze] ticker={ticker} 맥락 저장 실패: {e}")
        return _analyze_response(base_body, position_data, ticker)

    except Exception as e:
        import traceback
        app.logger.error(f"[analyze] {ticker if 'ticker' in locals() else '?'} failed: {e}\n{traceback.format_exc()}")
        return jsonify({"error": f"분석 중 오류 발생: {str(e)}"}), 500


# ── 종목 상세 발굴 기준 · 추세 점수 (sa-v286) ─────────────────────────────────────
def _lead_lines(ls, lt):
    """주도 섹터 · 강세 테마 근거 (이미 구한 market_regime 항목만 사용)."""
    pc = lambda v: "—" if safe_float(v) is None else f"{float(v):+.1f}%"
    out = []
    if ls:
        out.append(f"{ls.get('name')} 섹터 {ls.get('rank')}위 · {ls.get('basis') or '20일'} {pc(ls.get('ret_pct'))}")
    if lt:
        out.append(f"{lt.get('name')} 테마 {lt.get('rank')}위 · 20일 {pc(lt.get('ret20'))} · 오늘 {pc(lt.get('change_pct'))}")
    return out


def _discovery_facts(ticker, sd):
    """{discovery: [{key, name, lines}], setup_score: {...}|None, profit: True|False|None}.
    추세 셋업 · 스크리너 저장 표만 읽는다(외부 호출 0). 한쪽이 실패해도 나머지는 보여 준다."""
    tr, sc = {"score": None, "hit": None}, {"hits": [], "eps": None}
    try:
        tr = trend_setups.stock_facts(ticker)          # sa-v288: 배지는 추세 탭 기본 목록(60점 이상 · 흑자)과 같은 조건일 때만
    except Exception as e:
        db.session.rollback()
        app.logger.warning(f"[analyze] {ticker} 추세 점수 조회 실패: {e}")
    try:
        sc = screener.stock_facts(ticker)
    except Exception as e:
        db.session.rollback()
        app.logger.warning(f"[analyze] {ticker} 발굴 기준 조회 실패: {e}")
    lead = _lead_lines(sd.get("leading_sector"), sd.get("leading_theme"))
    strong = trend_setups.is_strong({"score_base": (tr["score"] or {}).get("total"), "profit": sc["eps"] is not None and sc["eps"] > 0})
    hits = ([tr["hit"]] if tr["hit"] and strong else []) + ([{"key": "leading", "name": "주도 섹터 · 테마", "lines": lead}] if lead else []) + sc["hits"]
    eps = sc["eps"] if sc["eps"] is not None else safe_float(sd.get("eps"))      # 추세 탭 '흑자' 와 같은 저장 값이 먼저
    return {"discovery": hits, "setup_score": tr["score"], "profit": None if eps is None else eps > 0}


# ── 트렌드 신호 태그 ─────────────────────────────────────────────────────────
def _signal_tags(r):
    """ai_result에서 추세 결정에 기여한 핵심 신호를 짧은 문자열로 반환."""
    parts = []
    if r.get("new_52w_high"):        parts.append("52주 신고가")
    elif r.get("near_52w_high"):     parts.append("신고가 근방")
    if r.get("near_52w_low"):        parts.append("52주 신저가 근방")
    if r.get("recent_golden"):       parts.append("골든크로스")
    if r.get("recent_dead"):         parts.append("데드크로스")
    if r.get("vol_up_confirm"):      parts.append("거래량 동반 상승")
    elif r.get("vol_down_confirm"):  parts.append("거래량 동반 하락")
    if r.get("bb_expanding"):        parts.append("밴드 확장")
    elif r.get("bb_contracting"):    parts.append("밴드 수축")
    return f" [{' · '.join(parts)}]" if parts else ""


# ── 포지션 매매 추천 ───────────────────────────────────────────────────────────
def _position_recommendation(current_price, purchase_price, score, ai_result=None):
    if not (current_price and purchase_price):
        return None

    pct = (current_price - purchase_price) / purchase_price * 100

    # ai_result에서 추세·구간 데이터 추출
    r          = ai_result or {}
    trend      = r.get("trend", "sideways")
    stop_loss  = r.get("stop_loss")
    entry_high = r.get("entry_high")
    target_low = r.get("target_low")
    month_low  = r.get("month_low")

    is_up    = trend in ("strong-uptrend", "uptrend")
    is_down  = trend in ("strong-downtrend", "downtrend")
    is_strong= trend in ("strong-uptrend", "strong-downtrend")

    in_buy_zone  = entry_high and current_price <= entry_high
    in_sell_zone = target_low and current_price >= target_low
    below_stop   = stop_loss  and current_price <= stop_loss
    great_entry  = month_low  and purchase_price < month_low

    tags = _signal_tags(r)   # e.g. " [52주 신고가 · 골든크로스]"

    # ── 손절선 이탈 ──────────────────────────────────────
    if below_stop:
        if pct > 0:
            action, color = "익절 매도 권장", "bearish"
            reason = f"1개월 지지선 이탈{tags}. {pct:.1f}% 수익이지만 하락 전환 신호로 수익 확정 권장"
        else:
            action, color = "손절 매도 권장", "bearish"
            reason = f"1개월 지지선 이탈{tags} ({pct:.1f}% 손실). 추가 손실 방지를 위해 손절 권장"

    # ── 상승 추세 ────────────────────────────────────────
    elif is_up:
        trend_label = "강한 상승 추세" if is_strong else "상승 추세"
        if in_buy_zone:
            action, color = "추가매수 고려", "bullish"
            reason = f"{trend_label} 눌림목 구간{tags}. 현 {pct:.1f}%, 분할 추가매수 기회"
        elif in_sell_zone:
            if great_entry or pct >= 25:
                action, color = "일부 익절 후 보유", "bullish"
                reason = f"{trend_label} 고점 부근{tags} + {pct:.1f}% 수익. 20~30% 분할 익절 후 나머지 보유 추천"
            else:
                action, color = "보유 유지", "bullish"
                reason = f"{trend_label} 고점 부근{tags}. 수익({pct:.1f}%)이 크지 않아 보유 유지 권장"
        else:
            action, color = "보유 유지", "bullish"
            reason = f"{trend_label} 진행 중{tags}. 현 {pct:.1f}%, 추세가 유지되는 동안 보유 유지"

    # ── 하락 추세 ────────────────────────────────────────
    elif is_down:
        trend_label = "강한 하락 추세" if is_strong else "하락 추세"
        if pct >= 10:
            action, color = "익절 매도 권장", "bearish"
            reason = f"{trend_label} 전환 감지{tags}. {pct:.1f}% 수익 중, 추세 역행 전에 수익 확정 권장"
        elif pct >= 0:
            action, color = "매도 고려", "bearish"
            reason = f"{trend_label}{tags} + 소폭 수익({pct:.1f}%). 반등 시 매도 기회 노리기"
        elif pct >= -10:
            action, color = "손절 고려", "bearish"
            reason = f"{trend_label}{tags} + {pct:.1f}% 손실. 추가 하락 가능성 높아 손절 검토"
        else:
            action, color = "손절 매도 권장", "bearish"
            reason = f"{trend_label}{tags} + {pct:.1f}% 큰 손실. 추세 반전 신호 없으면 추가 손실 방지 우선"

    # ── 횡보 ─────────────────────────────────────────────
    else:
        if in_buy_zone:
            if pct <= -10:
                action, color = "분할매수 또는 손절", "neutral"
                reason = f"횡보 지지선 부근{tags} + {pct:.1f}% 손실. 지지 확인 후 추가매수, 이탈 시 손절"
            else:
                action, color = "보유 관망", "neutral"
                reason = f"횡보 지지선 부근{tags}. 현 {pct:.1f}%, 지지 유지되면 보유 유지"
        elif in_sell_zone:
            action, color = "익절 고려", "neutral"
            reason = f"횡보 저항선 부근{tags} ({pct:.1f}% 수익). 분할 익절로 수익 확정 권장"
        else:
            action, color = "관망", "neutral"
            reason = f"횡보 중간 구간{tags}. 현 {pct:.1f}%, 매수·매도 구간 진입 시 행동 권장"

    return {"action": action, "color": color, "reason": reason,
            "return_pct": round(pct, 2)}


# ── 현재 사용자 정보 ──────────────────────────────────────────────────────────
@app.route("/api/me")
def me():
    if not current_user.is_authenticated:
        return jsonify({"user": None})
    return jsonify({
        "user": {
            "id":            current_user.id,
            "name":          current_user.name,
            "email":         current_user.email,
            "profile_image": current_user.profile_image,
            "provider":      current_user.provider,
            # 토스 계좌 불러오기 버튼 노출용. 실제 권한 검사는 POST /api/portfolio/import-toss 가 그대로 한다(403).
            "can_import_toss": _can_import_toss(),
        }
    })


def _can_import_toss() -> bool:
    """토스 계좌 연동이 가능한 계정인가: 토스 API 설정 + 소유자(TOSS_OWNER_EMAIL / TOSS_OWNER_USER_IDS).
    소유자 판정은 import-toss 와 같은 _is_toss_owner() (소유자 미지정이면 로컬 개발에서만 허용)."""
    try:
        return bool(toss_api.is_enabled() and _is_toss_owner())
    except Exception:
        return False


# ── 포트폴리오 조회 ───────────────────────────────────────────────────────────
@app.route("/api/portfolio")
def get_portfolio():
    if not current_user.is_authenticated:
        return jsonify([])
    try:
        splits.check_user(current_user.id)  # 하루 1회 액면분할 반영 (실제 포트폴리오 수량·매입가)
    except Exception as e:
        app.logger.warning(f"[SPLIT] 포트폴리오 점검 실패: {e}")

    holdings = Holding.query.filter_by(user_id=current_user.id)\
                            .order_by(Holding.created_at.desc()).all()
    want_summary = request.args.get("summary") == "1"
    if not holdings:
        return jsonify({"holdings": [], "summary": None} if want_summary else [])

    # 현재가 일괄 조회: 토스 1회 배치(20초 공용 캐시) → 없는 종목만 yfinance fast_info 병렬
    tickers = list({h.ticker for h in holdings})
    prices  = {}
    try:
        for t, info in toss_api.get_prices_cached(tickers).items():
            if info.get("price"):
                prices[t] = float(info["price"])
    except Exception:
        pass

    def _fetch_price(ticker):
        try:
            fi = yf.Ticker(ticker).fast_info
            p  = getattr(fi, "last_price", None) or getattr(fi, "regular_market_price", None)
            return ticker, float(p) if p else None
        except Exception:
            return ticker, None

    rest = [t for t in tickers if t not in prices]
    if rest:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=min(8, len(rest))) as ex:
            for t, p in ex.map(_fetch_price, rest):
                if p:
                    prices[t] = p

    # 통화·이름 자동 보정 (잘못 저장된 KRW 종목 USD 표시 / 이름이 티커로 저장된 경우)
    # STOCK_DB lookup helper
    db_name_map = {s.get("symbol"): s.get("name") for s in STOCK_DB if s.get("symbol")}

    needs_migration = False
    for h in holdings:
        # 통화
        correct_cur = _currency_for_ticker(h.ticker, h.currency or "USD")
        if h.currency != correct_cur:
            h.currency = correct_cur
            needs_migration = True
        # 이름 (티커와 같으면 STOCK_DB에서 찾아 교체)
        if (not h.name) or h.name == h.ticker:
            db_name = db_name_map.get(h.ticker)
            if db_name and db_name != h.ticker:
                h.name = db_name
                needs_migration = True
    if needs_migration:
        try:
            db.session.commit()
            app.logger.info("[portfolio] migration applied (currency/name)")
        except Exception:
            db.session.rollback()

    result = []
    for h in holdings:
        d = h.to_dict()
        cp = prices.get(h.ticker)
        d["current_price"] = cp
        if cp and h.purchase_price:
            d["return_pct"]    = round((cp - h.purchase_price) / h.purchase_price * 100, 2)
            d["return_amount"] = round((cp - h.purchase_price) * h.quantity, 2)
        else:
            d["return_pct"] = d["return_amount"] = None
        result.append(d)
    if want_summary:
        return jsonify({"holdings": result, "summary": _portfolio_summary(result)})
    return jsonify(result)


def _portfolio_summary(rows):
    """실제 포트폴리오 요약 (원화 환산). 달러 종목은 현재 환율로 환산한다.

    매입 당시 환율은 저장돼 있지 않으므로 투자금도 현재 환율로 환산한다 → 환차손익은 반영되지 않음.
    현재가를 못 가져온 종목은 평가금액을 투자금과 같다고 보고, 손익 계산에서는 제외한다.
    """
    fx = _get_usd_krw_rate()
    total_value = total_cost = pl_value = pl_cost = 0.0
    by_cur, by_stock = {}, []
    priced = 0
    rates = {}                                                   # 통화 → 원화 환율 (JPY 등은 _fx_to_krw, 실패하면 1.0)
    for r in rows:
        qty  = float(r.get("quantity") or 0)
        cost = float(r.get("purchase_price") or 0) * qty
        cp   = r.get("current_price")
        value = float(cp) * qty if cp else cost
        cur = (r.get("currency") or "USD").upper()
        if cur not in rates:
            rates[cur] = 1.0 if cur == "KRW" else (fx if cur == "USD" else (_fx_to_krw(cur) or 1.0))
        rate = rates[cur]
        v_krw, c_krw = value * rate, cost * rate
        total_value += v_krw
        total_cost  += c_krw
        if cp:
            priced += 1
            pl_value += v_krw
            pl_cost  += c_krw
        by_cur[cur] = by_cur.get(cur, 0) + v_krw
        by_stock.append({"ticker": r.get("ticker"), "name": r.get("name") or r.get("ticker"), "value_krw": v_krw})
    pl = pl_value - pl_cost
    weights = lambda v: round(v / total_value * 100, 1) if total_value > 0 else 0
    by_stock.sort(key=lambda x: -x["value_krw"])
    return {
        "total_value_krw": round(total_value),
        "total_cost_krw":  round(total_cost),
        "pl_krw":          round(pl),
        "pl_pct":          round(pl / pl_cost * 100, 2) if pl_cost > 0 else None,
        "fx_usd_krw":      round(fx, 2),
        "fx_rates":        {c: round(v, 4) for c, v in rates.items()},
        "currency_weights": {c: weights(v) for c, v in sorted(by_cur.items(), key=lambda x: -x[1])},
        "top_weights": [{"ticker": s["ticker"], "name": s["name"], "pct": weights(s["value_krw"])} for s in by_stock[:5]],
        "count": len(rows),
        "priced_count": priced,
    }


# ── 포트폴리오 리스크 · 배당 진단 (/api/portfolio/analytics) ─────────────────────
# 새 테이블 없이: 보유 종목 + 공용 시세 캐시 + 스크리너 스냅샷(섹터·배당수익률) + 종목별 배당 프로필(12시간 메모리 캐시)
_SECTOR_KO = {
    "Technology": "기술", "Financial Services": "금융", "Healthcare": "헬스케어", "Consumer Cyclical": "경기소비재",
    "Consumer Defensive": "필수소비재", "Communication Services": "커뮤니케이션", "Industrials": "산업재", "Energy": "에너지",
    "Basic Materials": "소재", "Real Estate": "부동산", "Utilities": "유틸리티",
}
_DIV_PROFILE = {}                 # ticker -> (ts, profile)
_DIV_PROFILE_TTL = 12 * 3600
_DIV_PROFILE_LOCK = threading.Lock()
_PF_ANALYTICS = {}                # user_id -> (ts, 보유 서명, payload)
_PF_ANALYTICS_TTL = 5 * 60


def _dividend_yield_pct(info, price=None):
    """배당수익률 % (2.4 = 2.4%). yfinance dividendYield 는 버전에 따라 소수(0.024)·퍼센트(2.4) 둘 다 나와서,
    기준값(trailingAnnualDividendYield 소수 → %, 또는 dividendRate ÷ 현재가)과 가까운 쪽으로 단위를 정한다. 30% 이상은 버림."""
    dy = safe_float(info.get("dividendYield"))
    if dy is None or dy <= 0:
        return None
    ref = None
    tdy = safe_float(info.get("trailingAnnualDividendYield"))
    if tdy and 0 < tdy < 1:
        ref = tdy * 100
    rate = safe_float(info.get("dividendRate"))
    if ref is None and rate and price:
        ref = rate / price * 100
    if ref:
        pct = dy if abs(dy - ref) <= abs(dy * 100 - ref) else dy * 100
    else:
        pct = dy                                                 # 기준값이 없으면 최근 yfinance 관례(퍼센트)
    return round(pct, 4) if 0 < pct < 30 else None


def _dividend_profile(ticker, snap=None):
    """종목 배당·섹터 프로필 (portfolio_analytics 입력). yfinance info + 최근 1년 배당 이력, 12시간 캐시.
    큰 info 딕셔너리는 들고 있지 않고 필요한 값만 남긴다."""
    now = time.time()
    with _DIV_PROFILE_LOCK:
        hit = _DIV_PROFILE.get(ticker)
    if hit and now - hit[0] < _DIV_PROFILE_TTL:
        return hit[1]
    snap = snap or {}
    prof = {"sector_name": snap.get("sector_name"), "yield_pct": snap.get("dividend_yield"), "history": []}
    is_kr = ticker.upper().endswith((".KS", ".KQ"))
    try:
        tk = yf.Ticker(ticker)
        info = tk.info or {}
        if (info.get("quoteType") or "").upper() == "ETF":
            prof["sector_name"] = "ETF"                       # 여러 업종을 담은 상품 → 업종 편중 판정에서 뺀다
        prof["sector_name"] = prof["sector_name"] or _SECTOR_KO.get(info.get("sector")) or info.get("sector")
        prof["dividend_rate"] = safe_float(info.get("dividendRate"))
        prof["trailing_rate"] = safe_float(info.get("trailingAnnualDividendRate"))
        prof["price"] = safe_float(info.get("currentPrice")) or safe_float(info.get("regularMarketPrice"))
        if prof["yield_pct"] is None:
            prof["yield_pct"] = _dividend_yield_pct(info, prof["price"])
        ex = info.get("exDividendDate")
        if ex:
            try:
                prof["ex_date"] = datetime.fromtimestamp(int(ex), tz=market_hours.TZ["KR"]).date()   # 화면·D-Day 는 한국 날짜 기준
            except Exception:
                pass
        try:
            dv = tk.dividends
            if dv is not None and len(dv):
                cut = pd.Timestamp.now(tz=dv.index.tz) - pd.Timedelta(days=365)
                recent = dv[dv.index >= cut]
                prof["history"] = sorted((ix.date(), float(v)) for ix, v in recent.items() if v and v > 0)
                prof["last_ex"] = dv.index[-1].date()
        except Exception:
            pass
    except Exception as e:
        app.logger.warning(f"[pf-analytics] {ticker} 배당 정보 실패: {str(e)[:80]}")
    prof["annual"] = is_kr and len(prof["history"]) <= 1          # 한국은 대개 연 1회(결산) 배당
    if not prof.get("ex_date") and prof.get("last_ex"):
        prof["ex_date"] = prof["last_ex"]
    with _DIV_PROFILE_LOCK:
        _DIV_PROFILE[ticker] = (now, prof)
    return prof


_FX_OTHER = {}                    # 통화 -> (ts, KRW 환율 | None, ttl초)
_CUR_SUFFIX = ((".KS", "KRW"), (".KQ", "KRW"), (".T", "JPY"), (".HK", "HKD"))


def _currency_for_ticker(ticker, fallback="USD"):
    """티커 접미사 → 통화 (sa-v220). .KS/.KQ KRW · .T JPY · .HK HKD, 그 외(미국 등)는 fallback."""
    t = (ticker or "").strip().upper()
    for suf, cur in _CUR_SUFFIX:
        if t.endswith(suf):
            return cur
    return fallback or "USD"


def _krw_rate(cur, usd_rate=None):
    """통화 1단위 → 원화. KRW 1 · USD 는 _get_usd_krw_rate · 기타는 _fx_to_krw (없으면 None)."""
    cur = (cur or "USD").upper()
    if cur == "KRW":
        return 1.0
    if cur == "USD":
        return usd_rate or _get_usd_krw_rate()
    return _fx_to_krw(cur)


def _paper_rate(cur, usd_rate=None):
    """모의투자 · 비중 계산용: 통화 1단위 → 원화 (엔 · 홍콩 달러 포함). 모르는 통화는 1.0."""
    return _krw_rate(cur, usd_rate) or 1.0


_FX_OTHER_LAST = {}                                     # 통화 → 마지막 성공 환율 (sa-v221)
_FX_OTHER_DEFAULT = {"JPY": 9.2, "HKD": 180.0}          # 한 번도 성공 못 했을 때만 쓰는 근사값


def _fx_to_krw(cur):
    """KRW·USD 외 통화(JPY·HKD·EUR 등) → 1단위당 원화 (yfinance '{CUR}KRW=X', 1시간 캐시).
    실패하면 직전 성공 환율(_FX_OTHER_LAST) → 기본값(JPY 9.2 · HKD 180) → None. 실패 값은 5분만 캐시."""
    cur = (cur or "").upper()
    hit = _FX_OTHER.get(cur)
    if hit and time.time() - hit[0] < hit[2]:
        return hit[1]
    rate = None
    try:
        fi = yf.Ticker(f"{cur}KRW=X").fast_info
        rate = safe_float(getattr(fi, "last_price", None))
    except Exception:
        rate = None
    if rate and rate > 0:
        _FX_OTHER_LAST[cur] = rate
        _FX_OTHER[cur] = (time.time(), rate, 3600)
    else:
        rate = _FX_OTHER_LAST.get(cur) or _FX_OTHER_DEFAULT.get(cur)
        _FX_OTHER[cur] = (time.time(), rate, 300)
    return rate


@app.route("/api/portfolio/analytics")
def portfolio_analytics_api():
    """로그인 사용자 실제 포트폴리오의 섹터 편중 · 통화 노출 · 월별 예상 배당 · 다가오는 배당락일 (사용자별 5분 캐시)."""
    if not current_user.is_authenticated:
        return jsonify({"error": "로그인이 필요합니다"}), 401
    holdings = Holding.query.filter_by(user_id=current_user.id).all()
    sig = tuple(sorted((h.ticker, float(h.quantity or 0)) for h in holdings))
    hit = _PF_ANALYTICS.get(current_user.id)
    if hit and time.time() - hit[0] < _PF_ANALYTICS_TTL and hit[1] == sig and request.args.get("fresh") != "1":
        return jsonify(hit[2])
    tickers = sorted({h.ticker for h in holdings})
    prices = {}
    if tickers:
        try:
            for t, inf in toss_api.get_prices_cached(tickers).items():
                if inf.get("price"):
                    prices[t] = float(inf["price"])
        except Exception:
            pass
    snaps = {}
    if tickers:
        try:
            for t, sn, dy, px in (db.session.query(ScreenerSnapshot.ticker, ScreenerSnapshot.sector_name,
                                                    ScreenerSnapshot.dividend_yield, ScreenerSnapshot.price)
                                  .filter(ScreenerSnapshot.ticker.in_(tickers)).all()):
                snaps[t] = {"sector_name": sn, "dividend_yield": dy, "price": px}
        except Exception:
            db.session.rollback()
    profiles = {}
    if tickers:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=min(6, len(tickers))) as ex:
            for t, prof in zip(tickers, ex.map(lambda t: _dividend_profile(t, snaps.get(t)), tickers)):
                profiles[t] = prof
    rows = []
    for h in holdings:
        cur = _currency_for_ticker(h.ticker, h.currency or "USD")
        rows.append({"ticker": h.ticker, "name": h.name or h.ticker, "currency": cur, "quantity": h.quantity,
                     "purchase_price": h.purchase_price,
                     "current_price": prices.get(h.ticker) or (snaps.get(h.ticker) or {}).get("price")})
    others = sorted({r["currency"].upper() for r in rows} - {"KRW", "USD"})
    fx_rates = {c: _fx_to_krw(c) for c in others}
    payload = portfolio_analytics.compute(rows, _get_usd_krw_rate(), profiles, today=datetime.now(market_hours.TZ["KR"]).date(),
                                          fx_rates={c: v for c, v in fx_rates.items() if v})
    payload["as_of"] = datetime.utcnow().isoformat() + "Z"
    _PF_ANALYTICS[current_user.id] = (time.time(), sig, payload)
    return jsonify(payload)


_PF_EARNINGS = {}                 # user_id -> (ts, 보유 서명, payload)


@app.route("/api/portfolio/earnings")
def portfolio_earnings_api():
    """보유 종목의 향후 60일 실적 발표 일정 (종목별 earnings 6시간 캐시 재사용, 동시 조회 최대 4 · 사용자별 5분 캐시)."""
    if not current_user.is_authenticated:
        return jsonify({"error": "로그인이 필요합니다"}), 401
    holdings = Holding.query.filter_by(user_id=current_user.id).all()
    names = {h.ticker.upper(): (h.name or h.ticker) for h in holdings}
    sig = tuple(sorted(names))
    hit = _PF_EARNINGS.get(current_user.id)
    if hit and time.time() - hit[0] < _PF_ANALYTICS_TTL and hit[1] == sig:
        return jsonify(hit[2])
    res = earnings_mod.get_many(list(names), max_workers=4)
    payload = {"days": 60, "upcoming": earnings_mod.upcoming(res, names, today=datetime.now(market_hours.TZ["KR"]).date(), days=60),
               "checked": len(res)}
    _PF_EARNINGS[current_user.id] = (time.time(), sig, payload)
    return jsonify(payload)


# ── 포트폴리오 추가 ───────────────────────────────────────────────────────────
@app.route("/api/portfolio", methods=["POST"])
@login_required
def add_holding():
    data = request.get_json() or {}
    ticker   = data.get("ticker", "").strip().upper()
    name     = (data.get("name") or "").strip() or ticker
    qty      = _finite_num(data.get("quantity", 0))
    price    = _finite_num(data.get("purchase_price", 0))
    if qty is None or price is None:
        return jsonify({"error": "수량·매입가는 유한한 숫자여야 합니다"}), 400
    # 통화는 ticker 기준으로 강제 보정
    currency = _currency_for_ticker(ticker, (data.get("currency") or "USD").upper())

    # 이름이 티커와 같으면(자동완성 미사용 등) STOCK_DB 에서 조회
    if name == ticker:
        for s in STOCK_DB:
            if s.get("symbol") == ticker:
                name = s.get("name") or name
                break

    if not ticker or qty <= 0 or price <= 0:
        return jsonify({"error": "티커·수량·매입가를 올바르게 입력해주세요"}), 400

    # 같은 티커 이미 존재하면 수량/단가 업데이트 (평균단가)
    existing = Holding.query.filter_by(user_id=current_user.id, ticker=ticker).first()
    if existing:
        total_qty   = existing.quantity + qty
        avg_price   = (existing.purchase_price * existing.quantity + price * qty) / total_qty
        existing.quantity       = round(total_qty, 6)
        existing.purchase_price = round(avg_price, 6)
        db.session.commit()
        return jsonify({"ok": True, "holding": existing.to_dict()})

    holding = Holding(
        user_id=current_user.id, ticker=ticker, name=name,
        quantity=qty, purchase_price=price, currency=currency, source="manual",
    )
    db.session.add(holding)
    db.session.commit()
    return jsonify({"ok": True, "holding": holding.to_dict()})


# ── 포트폴리오 수정 ───────────────────────────────────────────────────────────
@app.route("/api/portfolio/<int:hid>", methods=["PUT"])
@login_required
def update_holding(hid):
    holding = Holding.query.filter_by(id=hid, user_id=current_user.id).first_or_404()
    data = request.get_json() or {}
    vals = {k: _finite_num(data[k]) for k in ("quantity", "purchase_price") if k in data}
    if any(v is None or v <= 0 for v in vals.values()):
        return jsonify({"error": "수량·매입가는 0보다 큰 유한한 숫자여야 합니다"}), 400
    if "quantity"       in vals: holding.quantity       = vals["quantity"]
    if "purchase_price" in vals: holding.purchase_price = vals["purchase_price"]
    db.session.commit()
    return jsonify({"ok": True, "holding": holding.to_dict()})


# ── 포트폴리오 삭제 ───────────────────────────────────────────────────────────
@app.route("/api/portfolio/<int:hid>", methods=["DELETE"])
@login_required
def delete_holding(hid):
    holding = Holding.query.filter_by(id=hid, user_id=current_user.id).first_or_404()
    db.session.delete(holding)
    db.session.commit()
    return jsonify({"ok": True})


# ── 토스 계좌 → 실제 포트폴리오 import ─────────────────────────────────────────
_STOCK_DB_SYMBOLS = None

def _stock_db_symbol_set():
    """STOCK_DB의 심볼 집합 (한 번만 빌드)."""
    global _STOCK_DB_SYMBOLS
    if _STOCK_DB_SYMBOLS is None:
        _STOCK_DB_SYMBOLS = {s.get("symbol") for s in STOCK_DB if s.get("symbol")}
    return _STOCK_DB_SYMBOLS


def _toss_symbol_to_ticker(symbol, market):
    """토스 심볼 → 앱 티커. 미국=그대로, 한국=.KS/.KQ 판별(STOCK_DB), 기본 .KS."""
    s = (symbol or "").upper()
    if market == "KR" or s.isdigit() or (s[:1].isdigit() and _IMP_KR_CODE_RE.match(s)):   # 신규 ETF 영숫자 코드 0023A0 (sa-v221)
        syms = _stock_db_symbol_set()
        for suf in (".KS", ".KQ"):
            if (s + suf) in syms:
                return s + suf
        return s + ".KS"
    return s


@app.route("/api/portfolio/import-toss", methods=["POST"])
@login_required
def import_toss_portfolio():
    """토스 계좌 보유종목을 실제 포트폴리오(Holding)로 동기화.
    토스 계좌는 앱 소유자 키에 연동된 것이므로 TOSS_OWNER_EMAIL로 권한 제한.
    """
    if not toss_api.is_enabled():
        return jsonify({"error": "토스 API가 설정되지 않았습니다"}), 400

    # 소유자 게이팅: 토스 API는 client_credentials(소유자 본인 계좌)만 지원.
    # 같은 사람이 카카오/구글 등 여러 로그인을 쓰므로, 둘 중 하나로 허용:
    #   - TOSS_OWNER_EMAIL: 콤마구분 이메일 목록 (구글 등)
    #   - TOSS_OWNER_USER_IDS: 콤마구분 user id 목록 (카카오는 이메일 미제공 → id로)
    owner_emails = {e.strip() for e in os.environ.get("TOSS_OWNER_EMAIL", "").lower().split(",") if e.strip()}
    owner_ids    = {i.strip() for i in os.environ.get("TOSS_OWNER_USER_IDS", "").split(",") if i.strip()}
    if not (owner_emails or owner_ids) and IS_PRODUCTION:
        # 소유자 미지정 상태의 운영에서는 아무나 소유자 계좌를 불러올 수 있으므로 차단
        return jsonify({"error": "토스 계좌 연동 소유자가 설정되지 않았습니다 (TOSS_OWNER_EMAIL 또는 TOSS_OWNER_USER_IDS)"}), 403
    if owner_emails or owner_ids:
        my_email = (current_user.email or "").strip().lower()
        my_id    = str(current_user.id)
        allowed = (my_email and my_email in owner_emails) or (my_id in owner_ids)
        if not allowed:
            return jsonify({
                "error": f"이 계정은 토스 계좌 연동 권한이 없습니다. "
                         f"본인 계정이면 환경변수에 추가하세요 → "
                         f"user_id={my_id}, email={my_email or '(없음)'}, provider={current_user.provider}"
            }), 403

    # 토큰 발급 가능 여부 먼저 확인 (IP 미등록/프록시 미설정 시 여기서 막힘)
    if not toss_api._get_token():
        return jsonify({
            "error": "토스 인증 실패 — 서버 IP가 토스 콘솔에 등록되지 않았습니다. "
                     "고정 IP 프록시(TOSS_PROXY_URL) 설정 또는 현재 서버 IP 등록이 필요합니다. "
                     "(/api/debug/toss 로 현재 IP 확인)"
        }), 502

    try:
        items = toss_api.get_account_holdings()
    except Exception as e:
        return jsonify({"error": f"토스 보유종목 조회 실패: {e}"}), 502
    if items is None:
        return jsonify({"error": "토스 계좌를 찾을 수 없습니다 (계좌 미연동 또는 일시적 오류)"}), 404
    if not items:
        # 빈 응답일 때 그대로 진행하면 기존 포트폴리오만 전부 삭제됨 → 중단
        return jsonify({"error": "토스 보유종목이 비어 있습니다 — 기존 포트폴리오를 유지합니다"}), 404

    imported = _sync_toss_holdings(current_user.id, items)
    return jsonify({"ok": True, "imported": len(imported), "tickers": imported})


def _sync_toss_holdings(user_id, items):
    """토스 잔고 동기화 (sa-v219): source='toss' 행만 지우고 다시 넣는다. 잔고 가져오기(import) 행은 절대 건드리지 않음.
    같은 티커의 직접 입력(manual · 예전 NULL) 행이 있으면 새로 넣지 않고 그 행을 토스 값으로 갱신 + source='toss' 로 전환.
    → 커밋 후 반영한 티커 목록."""
    Holding.query.filter_by(user_id=user_id, source="toss").delete(synchronize_session=False)
    manual = {}
    for h in Holding.query.filter(Holding.user_id == user_id,
                                  db.or_(Holding.source == "manual", Holding.source.is_(None))).all():
        manual.setdefault(h.ticker, h)
    imported = []
    for it in items:
        qty = it.get("quantity")
        avg = it.get("avg_price")
        if not qty or not avg or qty <= 0:
            continue
        ticker = _toss_symbol_to_ticker(it.get("symbol"), it.get("market"))
        currency = _currency_for_ticker(ticker, "USD")
        name = it.get("name") or ticker
        h = manual.pop(ticker, None)
        if h is not None:
            h.quantity, h.purchase_price, h.name, h.currency, h.source = round(qty, 6), round(avg, 6), name, currency, "toss"
        else:
            db.session.add(Holding(
                user_id=user_id, ticker=ticker, name=name,
                quantity=round(qty, 6), purchase_price=round(avg, 6), currency=currency, source="toss",
            ))
        imported.append(ticker)
    db.session.commit()
    return imported


# ── 잔고 가져오기 (sa-v219, 시안 C): 스크린샷 AI · 텍스트 붙여넣기 → 검수 → 일괄 반영 ─────────────────────
IMPORT_IMG_MAX = 4 * 1024 * 1024          # 디코딩 후 이미지 상한
IMPORT_TEXT_MAX = 64 * 1024
IMPORT_ITEMS_MAX = 200
_IMP_TICKER_RE = re.compile(r"^[A-Z0-9][A-Z0-9.\-]{0,19}$")
_IMP_US_TICKER_RE = re.compile(r"^[A-Z]{1,5}([.\-][A-Z])?$")
_IMP_NUM_RE = re.compile(r"[-+]?[$₩]?\d[\d,]*(?:\.\d+)?\s*(?:주|원|%)?")
_IMP_SKIP_WORDS = ("합계", "총계", "총 평가", "총평가", "총 매입", "계좌", "예수금", "평가손익 합계",
                   "외화잔고", "현금잔고", "외화예수금", "현금")       # 현금성 항목 (sa-v220)
_IMP_CASH_RE = re.compile(r"^(RP|CMA|MMF|MMW|USD|KRW|JPY|원화|달러|엔화)(\s*\(.*\))?$", re.I)
_IMP_JP_TICKER_RE = re.compile(r"^\d{4}\.T$")
_IMP_KR_CODE_RE = re.compile(r"^(?=.*\d)[0-9A-Z]{6}$")     # 국내 6자리 코드 (신규 ETF 영숫자 0023A0 · 0173Y0 포함, sa-v221)
_IMP_CURRENCIES = ("KRW", "USD", "JPY", "HKD")
_IMP_HEADER_WORDS = ("종목명", "종목", "수량", "매입가", "평단", "평균단가", "평가금액", "보유수량", "현재가", "수익률")
IMPORT_IMAGE_PROMPT = (
    "이 이미지는 증권사 앱/웹의 보유 잔고 화면 캡처다. 보유 종목 목록만 추출해 JSON 으로 답하라.\n"
    '형식: {"items": [{"name": "종목명", "ticker_hint": "Yahoo Finance 티커 또는 6자리 종목코드(모르면 빈 문자열)", '
    '"quantity": 보유수량(숫자), "purchase_price": 1주당 평균 매입가(숫자, 없으면 0), '
    '"currency": "종목 자체의 거래 통화 KRW | USD | JPY", "eval_amount": 평가금액(숫자, 없으면 0), '
    '"pnl_amount": 평가손익(숫자, 손실은 음수, 없으면 null), "display_currency": "화면에 표시된 금액의 통화 KRW | USD | JPY"}]}\n'
    "- 계좌번호 · 이름 · 총합계 · 평가금액 합계 행은 무시한다.\n"
    "- 현금성 항목은 반드시 제외한다: 예수금 · 외화예수금 · 외화잔고 · 현금잔고 · USD(외화예수금) · RP · CMA · MMF.\n"
    "- ticker_hint: 화면에 티커가 안 보여도 알고 있는 공식 Yahoo Finance 티커를 적극적으로 추론해 적는다 "
    "(예: 테슬라 → TSLA, 미쓰비시상사 → 8058.T, 미쓰이물산 → 8031.T). "
    "국내 주식 · ETF 는 6자리 종목코드(신규 ETF 는 0023A0 처럼 영문이 섞일 수 있다). 확신이 없으면 빈 문자열.\n"
    "- 'GX ' 로 시작하는 ETF(예: GX ROBOTICS & AI ETF)는 미국 Global X(BOTZ)가 아니라 일본 상장 Global X Japan ETF(예: 2638.T)일 수 있다. "
    "1주 가격(평가금액 ÷ 수량)이 미국 ETF 가격과 크게 다르면 일본 티커를 적는다.\n"
    "- purchase_price 는 평균 매입 단가(평단가)다. 현재가 · 평가금액 · 손익 금액과 헷갈리지 마라. 화면에 없으면 0 으로 두고 "
    "eval_amount · pnl_amount 를 꼭 채운다(서버가 평단가를 계산한다).\n"
    "- currency 는 종목이 거래되는 통화(미국 주식 USD, 일본 주식 JPY, 국내 KRW)이고, display_currency 는 화면 금액이 표시된 통화다. "
    "미국 주식이 원화로 표시돼 있으면 currency USD · display_currency KRW.\n"
    "- 숫자에 쉼표 · 기호를 넣지 마라. 확실하지 않은 종목은 빼지 말고 보이는 그대로 적는다. 종목이 없으면 {\"items\": []}."
)


def _imp_num(tok):
    """'1,234주' · '$118.50' · '₩66,200' → float | None (퍼센트는 None)."""
    t = (tok or "").strip()
    if not t or t.endswith("%"):
        return None
    t = re.sub(r"[,\s주원₩$¥円+]", "", t.replace("−", "-").replace("▼", "-").replace("▲", ""))
    try:
        return float(t)
    except ValueError:
        return None


def _imp_norm(s):
    return re.sub(r"[\s·.()\-_/]", "", (s or "")).lower()


_IMP_NAME_IDX = {"at": 0.0, "by_name": None}


def _imp_name_index():
    """정규화 종목명 → STOCK_DB 항목 (6시간 메모)."""
    if _IMP_NAME_IDX["by_name"] is None or time.time() - _IMP_NAME_IDX["at"] > 6 * 3600:
        by = {}
        for s in STOCK_DB:
            if s.get("symbol") and s.get("name"):
                by.setdefault(_imp_norm(s["name"]), s)
        _IMP_NAME_IDX.update(at=time.time(), by_name=by)
    return _IMP_NAME_IDX["by_name"]


_IMP_REMOTE = {}                   # (kind, q) -> (ts, 결과 | None, ttl) — 네이버 · 야후 검색 메모
_IMP_REMOTE_TTL = 6 * 3600         # 찾은 결과
_IMP_REMOTE_MISS_TTL = 300         # 정상 응답인데 못 찾음 (sa-v221: 6시간 → 5분). 예외는 캐시 안 함


def _imp_remote_cached(kind, q, fn):
    key = (kind, q)
    hit = _IMP_REMOTE.get(key)
    if hit and time.time() - hit[0] < hit[2]:
        return hit[1]
    try:
        val = fn(q)
    except Exception as e:
        app.logger.warning(f"[IMPORT] {kind} 검색 실패 q={q!r}: {type(e).__name__}")
        return None                                               # 네트워크 오류 · 타임아웃은 다음 요청에서 다시 시도
    if len(_IMP_REMOTE) > 2000:
        _IMP_REMOTE.clear()
    _IMP_REMOTE[key] = (time.time(), val, _IMP_REMOTE_TTL if val else _IMP_REMOTE_MISS_TTL)
    return val


_IMP_BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


def _imp_naver_ac(q):
    """네이버 증권 자동완성 → (ticker, name) | None. 첫 번째 국내 종목만 (KOSPI .KS · KOSDAQ .KQ).
    sa-v221: 영숫자 6자리 신규 ETF 코드 허용 · 6초 · 브라우저 UA · 실패 로그 · 빈 결과면 공백 뺀 질의로 1번 더."""
    got = _imp_naver_ac_once(q)
    q2 = re.sub(r"\s+", "", q or "")
    if got is None and q2 and q2 != q:
        got = _imp_naver_ac_once(q2)
    return got


def _imp_naver_ac_once(q):
    try:
        r = requests.get("https://ac.stock.naver.com/ac", params={"q": q, "target": "stock"}, timeout=6,
                         headers={"User-Agent": _IMP_BROWSER_UA, "Referer": "https://m.stock.naver.com/",
                                  "Accept": "application/json, text/plain, */*"})
    except Exception as e:
        app.logger.warning(f"[IMPORT] naver ac fail q={q!r} status=EXC:{type(e).__name__}")
        raise
    if r.status_code != 200:
        app.logger.warning(f"[IMPORT] naver ac fail q={q!r} status={r.status_code}")
        return None
    for it in (r.json() or {}).get("items") or []:
        if not isinstance(it, dict):
            continue
        code = str(it.get("code") or "").strip().upper()
        nation = str(it.get("nationCode") or "KOR").upper()
        if not _IMP_KR_CODE_RE.match(code) or not code[:1].isdigit() or nation not in ("KOR", "KR"):
            continue
        tc = f'{it.get("typeCode") or ""} {it.get("typeName") or ""}'.upper()
        if "KOSDAQ" in tc or "코스닥" in tc:
            t = code + ".KQ"
        elif "KOSPI" in tc or "코스피" in tc:
            t = code + ".KS"
        else:
            t = _toss_symbol_to_ticker(code, "KR")
        return t, (str(it.get("name") or "").strip() or None)
    return None


def _imp_yahoo_search(q):
    """야후 검색 → (symbol, shortname) | None. EQUITY · ETF 중 미국(접미사 없음) · 일본 .T · 홍콩 .HK · 국내만."""
    r = requests.get("https://query1.finance.yahoo.com/v1/finance/search",
                     params={"q": q, "quotesCount": 3, "newsCount": 0, "listsCount": 0}, timeout=3,
                     headers={"User-Agent": "Mozilla/5.0"})
    if r.status_code != 200:
        return None
    for it in (r.json() or {}).get("quotes") or []:
        sym = str(it.get("symbol") or "").upper()
        if it.get("quoteType") not in ("EQUITY", "ETF") or not _IMP_TICKER_RE.match(sym):
            continue
        if "." in sym and not sym.endswith((".T", ".HK", ".KS", ".KQ")):
            continue
        return sym, (it.get("shortname") or it.get("longname") or None)
    return None


def _imp_yahoo_search_candidates(q):
    """야후 검색 → [(symbol, shortname)] 최대 5개 (EQUITY · ETF, 미국 · .T · .HK · 국내만). sa-v221 동명이인 구분용.
    'GX ' 로 시작하면 'Global X ' · 'Global X Japan ' 으로도 검색 (일본 상장 Global X Japan ETF — 2638.T 등)."""
    qs = [q]
    m = re.match(r"(?i)^GX\s+(.+)$", (q or "").strip())
    if m:
        qs += [f"Global X {m.group(1)}", f"Global X Japan {m.group(1)}"]
    out, seen = [], set()
    for qq in qs:
        r = requests.get("https://query1.finance.yahoo.com/v1/finance/search",
                         params={"q": qq, "quotesCount": 6, "newsCount": 0, "listsCount": 0}, timeout=4,
                         headers={"User-Agent": _IMP_BROWSER_UA})
        if r.status_code != 200:
            continue
        for it in (r.json() or {}).get("quotes") or []:
            sym = str(it.get("symbol") or "").upper()
            if it.get("quoteType") not in ("EQUITY", "ETF") or not _IMP_TICKER_RE.match(sym) or sym in seen:
                continue
            if "." in sym and not sym.endswith((".T", ".HK", ".KS", ".KQ")):
                continue
            seen.add(sym)
            out.append((sym, it.get("shortname") or it.get("longname") or None))
    return out[:5]


_IMP_QUOTE = {}                    # symbol -> (ts, (price, currency))  30분 메모, 실패는 캐시 안 함


def _imp_quote_px(sym):
    """야후 차트 메타 → (현재가, 통화) | None. 잔고 가져오기 동명이인 구분 전용 (4초)."""
    hit = _IMP_QUOTE.get(sym)
    if hit and time.time() - hit[0] < 1800:
        return hit[1]
    try:
        r = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}",
                         params={"range": "1d", "interval": "1d"}, timeout=4, headers={"User-Agent": _IMP_BROWSER_UA})
        if r.status_code != 200:
            return None
        meta = (((r.json() or {}).get("chart") or {}).get("result") or [{}])[0].get("meta") or {}
        px = safe_float(meta.get("regularMarketPrice"))
        cur = str(meta.get("currency") or "").upper() or _currency_for_ticker(sym, "USD")
    except Exception as e:
        app.logger.info(f"[IMPORT] quote 실패 {sym}: {type(e).__name__}")
        return None
    if not px or px <= 0:
        return None
    if len(_IMP_QUOTE) > 2000:
        _IMP_QUOTE.clear()
    _IMP_QUOTE[sym] = (time.time(), (px, cur))
    return (px, cur)


def _imp_quote_krw(sym, budget=None):
    """종목 1주 현재가(원화) | None. budget = {"q": 남은 시세 조회 수}."""
    if budget is not None:
        if budget.get("q", 0) <= 0:
            return None
        budget["q"] -= 1
    got = _imp_quote_px(sym)
    if not got:
        return None
    rate = _krw_rate(got[1] or _currency_for_ticker(sym, "USD"))
    return got[0] * rate if rate else None


def _imp_pick_by_price(nm, ticker, unit_krw, how, remote):
    """sa-v221 동명이인 구분: 화면의 1주 평가액(원화) unit_krw 와 후보 현재가(원화)를 비교.
    야후 후보 2개↑ 또는 지금 티커 현재가가 40%↑ 다르면 → 35% 안에서 가장 가까운 후보 (symbol, shortname) | None.
    국내 .KS/.KQ 는 건너뜀 (코드가 곧 종목)."""
    if not unit_krw or unit_krw <= 0 or remote is None or (ticker or "").endswith((".KS", ".KQ")):
        return None
    prices = {}
    if ticker:
        prices[ticker] = _imp_quote_krw(ticker, remote)
    p0 = prices.get(ticker)
    mismatch = bool(p0) and abs(p0 / unit_krw - 1) >= 0.40
    cands = []
    has_ko = any("가" <= c <= "힣" for c in (nm or ""))
    if nm and not has_ko and (mismatch or not ticker or how in ("yahoo", "partial")) and remote.get("n", 0) > 0:
        remote["n"] -= 1
        cands = _imp_remote_cached("yahoo_c", nm, _imp_yahoo_search_candidates) or []
    if not (len(cands) >= 2 or mismatch):
        return None
    names = {sym: nm2 for sym, nm2 in cands}
    best, best_d = None, None
    order = ([ticker] if ticker else []) + [c[0] for c in cands if c[0] != ticker]
    for sym in order:
        if sym not in prices:
            prices[sym] = _imp_quote_krw(sym, remote)
        p = prices[sym]
        if not p:
            continue
        d = abs(p / unit_krw - 1)
        if d <= 0.35 and (best_d is None or d < best_d):
            best, best_d = sym, d
    if not best or best == ticker:
        return None
    return best, names.get(best)


def _imp_resolve(name, hint, cur_hint=None, remote=None):
    """종목명 · 티커 힌트 → (ticker, name, currency, resolved, how). 실패면 ('', name, cur, False, None).
    1단계(로컬): 6자리 국내 코드 · STOCK_DB 티커 · 섹터 유니버스 미국 티커 · 일본 4자리.T → 종목명 정확 일치(미국 한글명 포함)
                 → 이름이 곧 티커 → 정규화 부분 일치(후보 1개일 때만).
    2단계(네이버 자동완성, 한글 이름 또는 KRW) · 3단계(야후 검색, 영문 · 일본 티커 · 해외 종목명): remote = {"n": 남은 호출 수} 일 때만,
    결과는 6시간 메모. 실패는 조용히 건너뜀."""
    syms = _stock_db_symbol_set()
    by_sym = {s["symbol"]: s for s in STOCK_DB if s.get("symbol")}
    nm = (name or "").strip()
    h = re.sub(r"\s+", "", (hint or "")).upper()
    m6 = (re.search(r"(?<!\d)(\d{6})(?!\d)", h) or re.fullmatch(r"A?(\d[0-9A-Z]{5})(?:\.K[SQ])?", h)
          or re.search(r"(?<![0-9A-Z])(\d{4}[A-Z]\d)(?![0-9A-Z])", h))    # 신규 ETF 영숫자 코드 0023A0 · (0173Y0)
    if m6 and not _IMP_KR_CODE_RE.match(m6.group(1)):
        m6 = None

    def out(t, how, nm2=None):
        s = by_sym.get(t) or {}
        return t, (s.get("name") or nm2 or nm or t), _currency_for_ticker(t, "USD"), True, how

    if m6:
        return out(_toss_symbol_to_ticker(m6.group(1), "KR"), "code")
    if h and h in syms:
        return out(h, "ticker")
    if h and _IMP_JP_TICKER_RE.match(h):
        return out(h, "ticker")
    if h and _IMP_US_TICKER_RE.match(h):
        try:
            if h in (sector_map.universe().get("US") or {}):
                return out(h, "ticker")
        except Exception:
            pass
    key = _imp_norm(nm)
    if key:
        s = _imp_name_index().get(key)
        if s:
            return out(s["symbol"], "name")
        if any("가" <= c <= "힣" for c in nm):
            ko = [t for t in us_names.search_ko(nm) if us_names._norm(us_names.get_ko_name(t)) == us_names._norm(nm)]
            if ko:
                return out(ko[0], "name_ko")
        up = nm.upper().replace(" ", "")
        if up in syms:
            return out(up, "ticker")
        if len(key) >= 2:
            cands = {s["symbol"] for k, s in _imp_name_index().items() if len(k) >= 2 and (key in k or k in key)}
            if len(cands) == 1:
                return out(cands.pop(), "partial")
    cur = (cur_hint or "").upper()
    has_ko = any("가" <= c <= "힣" for c in nm)
    if remote is not None and remote.get("n", 0) > 0:
        # 2단계: 신규 국내 주식 · ETF (STOCK_DB 에 없는 종목) — 네이버 자동완성
        if nm and (has_ko or cur == "KRW") and cur not in ("USD", "JPY", "HKD"):
            remote["n"] -= 1
            got = _imp_remote_cached("naver", nm, _imp_naver_ac)
            if got:
                return out(got[0], "naver", got[1])
        # 3단계: 해외 주식 · ETF · 일본 주식 — 야후 검색 (힌트가 영문/일본 티커면 힌트로, 아니면 해외 종목명으로)
        q = None
        if h and (_IMP_US_TICKER_RE.match(h) or re.fullmatch(r"\d{4}\.T|\d{4,5}\.HK", h)):
            q = h
        elif nm and (not has_ko or cur in ("USD", "JPY", "HKD")):
            q = nm
        if q and remote.get("n", 0) > 0:
            remote["n"] -= 1
            got = _imp_remote_cached("yahoo", q, _imp_yahoo_search)
            if got and (q != h or got[0] == h):                      # 힌트로 찾았으면 같은 심볼일 때만 (BOTZ → BOTZ)
                return out(got[0], "yahoo", got[1])
    return "", nm or h, (cur if cur in _IMP_CURRENCIES else ("USD" if _IMP_US_TICKER_RE.match(h or nm.upper()) else "KRW")), False, None


def _imp_parse_text(text):
    """붙여넣기 텍스트 → [{name, ticker_hint, quantity, purchase_price, currency}] (AI 0회, 로컬 규칙).
    한 줄 = 한 종목. 이름(또는 티커/6자리 코드) 다음에 나오는 숫자 2개를 수량 · 평단가로 본다 (나머지 열은 무시)."""
    out = []
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line or any(w in line for w in _IMP_SKIP_WORDS):
            continue
        toks = [t for t in re.split(r"\t|\s{2,}|\s*[;|]\s*|(?<=[^\d\s]),\s*|,\s+|\s", line) if t and t.strip(" ,")]
        toks = [t.strip(" ,") for t in toks]
        code, name_parts, nums = "", [], []
        for t in toks:
            if not nums and re.fullmatch(r"A?(\d{6}|\d{4}[A-Z]\d)", t.upper()) and not code:
                code = t.upper()[-6:]
                continue
            v = _imp_num(t) if re.fullmatch(r"[-+]?[$₩¥]?\d[\d,]*(\.\d+)?(주|원|円|%)?", t) else None
            if v is None:
                if nums:                  # 숫자 뒤 글자(통화 표기 등)는 무시
                    continue
                if t.endswith("%"):
                    continue
                name_parts.append(t)
            else:
                nums.append((v, t))
        if not name_parts and not code:
            continue
        if not nums or (len(nums) < 2):
            if any(w in line for w in _IMP_HEADER_WORDS) or not nums:
                continue
        qty, price = nums[0][0], (nums[1][0] if len(nums) > 1 else 0)
        name = " ".join(name_parts).strip()
        usd = "$" in line or (not code and bool(_IMP_US_TICKER_RE.match(name.upper())) and name.isascii())
        jp = "¥" in line or "円" in line or bool(_IMP_JP_TICKER_RE.match(name.upper()))
        out.append({"name": name, "ticker_hint": code or (name.upper() if (_IMP_US_TICKER_RE.match(name.upper())
                                                                           or _IMP_JP_TICKER_RE.match(name.upper())) else ""),
                    "quantity": qty, "purchase_price": price, "currency": "JPY" if jp else ("USD" if usd else "KRW")})
        if len(out) >= IMPORT_ITEMS_MAX:
            break
    return out


def _imp_gemini_image(img_bytes, mime):
    """Gemini REST 1회(모델 순서대로, 최대 2개) → 항목 리스트 | None. 이미지는 저장 · 로그하지 않는다."""
    import base64 as _b64
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    b64 = _b64.b64encode(img_bytes).decode("ascii")
    tried = 0
    try:
        for model in _ai_models("gemini", key, tier="fast"):
            if _cooldown_active("gemini", model):
                continue
            tried += 1
            t0 = time.time()
            try:
                resp = _ai_http().post(
                    f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                    params={"key": key},
                    json={"contents": [{"role": "user", "parts": [{"inline_data": {"mime_type": mime, "data": b64}},
                                                                  {"text": IMPORT_IMAGE_PROMPT}]}],
                          "generationConfig": {"temperature": 0.0, "responseMimeType": "application/json",
                                               "maxOutputTokens": 4096}},
                    timeout=45)
            except requests.RequestException as e:
                _ai_log(None, "portfolio_image_import", False, "gemini", model, (time.time() - t0) * 1000, f"error:{type(e).__name__}")
                if tried >= 2:
                    break
                continue
            _ai_log(None, "portfolio_image_import", False, "gemini", model, (time.time() - t0) * 1000, resp.status_code)
            if resp.status_code == 429:
                st, sec = _classify_429(resp.text, resp.headers)
                _cooldown_set("gemini", model, st, seconds=sec, until=_next_pacific_midnight_ts() if st == "429_rpd" else None)
            if resp.status_code != 200:
                if tried >= 2:
                    break
                continue
            data = resp.json()
            cands = data.get("candidates") or []
            parts = ((cands[0].get("content") or {}).get("parts") or []) if cands else []
            text = "".join(p.get("text", "") for p in parts).strip()
            try:
                obj = json.loads(text)
            except ValueError:
                obj = _extract_json_obj(text)
            if isinstance(obj, dict):
                obj = obj.get("items")
            if isinstance(obj, list):
                return obj
            if tried >= 2:
                break
        return None
    finally:
        del b64


def _imp_existing_map(user_id):
    """ticker → 갱신 대상 행 (같은 티커가 여러 행이면 토스 아닌 행 우선)."""
    m = {}
    for h in Holding.query.filter_by(user_id=user_id).order_by(Holding.id).all():
        cur = m.get(h.ticker)
        if cur is None or ((cur.source or "manual") == "toss" and (h.source or "manual") != "toss"):
            m[h.ticker] = h
    return m


@app.route("/api/portfolio/parse-import", methods=["POST"])
@login_required
def portfolio_parse_import():
    """스크린샷(AI) · 텍스트(로컬 규칙)에서 보유 종목 초안 추출 → 검수용 미리보기. DB 쓰기 없음, 이미지는 메모리에서만."""
    if (request.content_length or 0) > 7 * 1024 * 1024:
        return jsonify({"error": "이미지가 너무 큽니다 (최대 4MB)"}), 400
    data = request.get_json(silent=True) or {}
    mode = data.get("mode")
    if mode == "image":
        if not os.environ.get("GEMINI_API_KEY", "").strip():
            return jsonify({"error": "AI 이미지 분석 키가 설정되지 않았습니다. 텍스트 붙여넣기를 이용해 주세요."}), 503
        raw = str(data.get("image_data") or "")
        data["image_data"] = None
        mime = "image/jpeg"
        mm = re.match(r"^data:(image/(?:jpeg|png|webp));base64,", raw)
        if mm:
            mime, raw = mm.group(1), raw[mm.end():]
        if not raw or len(raw) > (IMPORT_IMG_MAX * 4) // 3 + 8:
            return jsonify({"error": "이미지가 없거나 너무 큽니다 (최대 4MB)"}), 400
        import base64 as _b64
        import binascii as _ba
        try:
            img = _b64.b64decode(raw, validate=True)
        except (_ba.Error, ValueError):
            return jsonify({"error": "이미지 형식을 읽을 수 없습니다"}), 400
        finally:
            raw = None
        if len(img) > IMPORT_IMG_MAX:
            return jsonify({"error": "이미지가 너무 큽니다 (최대 4MB)"}), 400
        try:
            items = _imp_gemini_image(img, mime)
        finally:
            img = None                                            # 이미지는 응답 파싱 직후 참조 해제 (디스크 · DB · 로그 저장 없음)
        if items is None:
            return jsonify({"error": "이미지에서 종목을 읽지 못했습니다. 잠시 뒤 다시 시도하거나 텍스트 붙여넣기를 이용해 주세요."}), 502
    elif mode == "text":
        text = str(data.get("text") or "")
        if len(text.encode("utf-8")) > IMPORT_TEXT_MAX:
            return jsonify({"error": "텍스트가 너무 깁니다 (최대 64KB)"}), 400
        items = _imp_parse_text(text)
    else:
        return jsonify({"error": "mode 는 image 또는 text 여야 합니다"}), 400

    exist = _imp_existing_map(current_user.id)
    remote = {"n": 12, "q": 20}                                   # 요청당 네이버 · 야후 검색 12회 · 시세 20회 상한
    out = []
    for it in items[:IMPORT_ITEMS_MAX]:
        if not isinstance(it, dict):
            continue
        qty, price = _imp_num(str(it.get("quantity") or "")), _imp_num(str(it.get("purchase_price") or ""))
        nm = str(it.get("name") or "").strip()[:100]
        hint = str(it.get("ticker_hint") or "").strip()[:20]
        if not nm and not hint:
            continue
        if _imp_is_cash(nm):                                      # USD(외화예수금) · 현금잔고(예수금) 등
            continue
        t, name, cur, ok, how = _imp_resolve(nm, hint, it.get("currency"), remote=remote)
        qty = qty if qty and qty > 0 else 0
        ev = _imp_num(str(it.get("eval_amount") or ""))
        if ev and ev > 0 and qty > 0:                             # sa-v221: 1주 평가액(원화)으로 동명이인 구분 (BOTZ vs 2638.T)
            dcur = str(it.get("display_currency") or it.get("currency") or cur or "KRW").upper()
            rate = _krw_rate(dcur if dcur in _IMP_CURRENCIES else "KRW")
            pick = _imp_pick_by_price(nm, t, (ev / qty) * rate if rate else None, how, remote) if rate else None
            if pick:
                t, cur, ok, how = pick[0], _currency_for_ticker(pick[0], "USD"), True, "price"
                name = next((x.get("name") for x in STOCK_DB if x.get("symbol") == t), None) or pick[1] or nm or t
        h = exist.get(t) if t else None
        price = price if price and price > 0 else 0
        est = False
        if not price and qty:
            p2 = _imp_estimate_price(qty, it.get("eval_amount"), it.get("pnl_amount"),
                                     it.get("display_currency") or it.get("currency") or cur, cur)
            if p2:
                price, est = p2, True
        row = {"ticker": t, "name": name, "raw_name": nm or hint, "currency": cur, "resolved": ok, "match": how,
               "quantity": qty, "purchase_price": price,
               "existing": ({"id": h.id, "quantity": h.quantity, "purchase_price": h.purchase_price,
                             "currency": h.currency, "source": h.source or "manual"} if h else None)}
        if est:
            row["price_estimated"] = True
        out.append(row)
    return jsonify({"ok": True, "mode": mode, "items": out})


def _imp_is_cash(name):
    n = (name or "").strip()
    return bool(n) and (any(w in n for w in ("예수금", "외화잔고", "현금잔고", "현금")) or bool(_IMP_CASH_RE.match(n)))


def _imp_estimate_price(qty, eval_amount, pnl_amount, display_cur, cur):
    """평단가가 없는 잔고 화면(삼성증권 종합잔고 등): (평가금액 − 평가손익) ÷ 수량 → 종목 통화 평단가. 못 구하면 None.
    표시 통화가 종목 통화와 다르면 현재 환율로 환산(매입 당시 환율이 아니라 근사치 → 화면에 '역산됨' 표시)."""
    ev = _imp_num(str(eval_amount if eval_amount is not None else ""))
    if pnl_amount is None or (isinstance(pnl_amount, str) and not pnl_amount.strip()):
        return None
    pnl = _imp_num(str(pnl_amount))
    if not ev or ev <= 0 or pnl is None or not qty or qty <= 0:
        return None
    cost = ev - pnl
    if cost <= 0:
        return None
    unit = cost / qty
    dc, cur = (display_cur or cur or "KRW").upper(), (cur or "KRW").upper()
    if dc not in _IMP_CURRENCIES:
        dc = cur
    if dc != cur:
        usd = _get_usd_krw_rate() if "USD" in (dc, cur) else None
        r_from, r_to = _krw_rate(dc, usd), _krw_rate(cur, usd)
        if not r_from or not r_to:
            return None
        unit = unit * r_from / r_to
    nd = {"KRW": 0, "JPY": 1}.get(cur, 2)
    p = round(unit, nd) if nd else float(round(unit))
    return p if p > 0 else None


@app.route("/api/portfolio/bulk-import", methods=["POST"])
@login_required
def portfolio_bulk_import():
    """검수 확정 종목 일괄 반영. duplicate_mode overwrite(기본, 최신 값) | sum(기존 수량에 가중평균 합산)."""
    data = request.get_json(silent=True) or {}
    mode = data.get("duplicate_mode") or "overwrite"
    if mode not in ("overwrite", "sum"):
        return jsonify({"error": "duplicate_mode 는 overwrite 또는 sum"}), 400
    items = data.get("items")
    if not isinstance(items, list) or len(items) > IMPORT_ITEMS_MAX:
        return jsonify({"error": f"items 는 최대 {IMPORT_ITEMS_MAX}개 배열이어야 합니다"}), 400
    merged = {}                                                   # 같은 요청 안 같은 티커는 가중평균으로 먼저 합친다
    skipped = 0
    for it in items:
        if not isinstance(it, dict):
            skipped += 1
            continue
        t = str(it.get("ticker") or "").strip().upper()
        try:
            q, p = float(it.get("quantity") or 0), float(it.get("purchase_price") or 0)
        except (TypeError, ValueError):
            q = p = 0
        if not t or not _IMP_TICKER_RE.match(t) or not (q > 0) or not (p > 0) or q != q or p != p:
            skipped += 1
            continue
        cur = _currency_for_ticker(t, "USD")                     # .KS/.KQ KRW · .T JPY · .HK HKD · 그 외 USD
        # 아는 티커면 STOCK_DB 이름 우선 (미확인 행에 사용자가 티커를 직접 넣은 경우 원문 이름 대신)
        nm = next((s.get("name") for s in STOCK_DB if s.get("symbol") == t), None) or str(it.get("name") or "").strip()[:200] or t
        if t in merged:
            m = merged[t]
            tq = m["q"] + q
            m["p"], m["q"] = (m["q"] * m["p"] + q * p) / tq, tq
        else:
            merged[t] = {"q": q, "p": p, "cur": cur, "name": nm}
    exist = _imp_existing_map(current_user.id)
    added = updated = 0
    for t, m in merged.items():
        h = exist.get(t)
        if h is None:
            db.session.add(Holding(user_id=current_user.id, ticker=t, name=m["name"], quantity=round(m["q"], 6),
                                   purchase_price=round(m["p"], 6), currency=m["cur"], source="import"))
            added += 1
            continue
        if mode == "sum":
            oq, op = float(h.quantity or 0), float(h.purchase_price or 0)
            tq = oq + m["q"]
            h.purchase_price = round((oq * op + m["q"] * m["p"]) / tq, 6) if tq > 0 else round(m["p"], 6)
            h.quantity = round(tq, 6)
        else:
            h.quantity, h.purchase_price = round(m["q"], 6), round(m["p"], 6)
        if (h.source or "manual") != "toss":
            h.source = "import"
        updated += 1
    db.session.commit()
    return jsonify({"ok": True, "added": added, "updated": updated, "skipped": skipped})


# ══════════════════════════════════════════════════════════════
# 모의투자 API (Paper Trading)
# ══════════════════════════════════════════════════════════════
_FX_CACHE = {"rate": None, "ts": 0}
_FX_TTL   = 10 * 60   # 10분


def _get_usd_krw_rate():
    """USD/KRW 환율 (10분 캐시). 토스 우선, yfinance 폴백, 기본 1380."""
    now = time.time()
    if _FX_CACHE["rate"] and (now - _FX_CACHE["ts"]) < _FX_TTL:
        return _FX_CACHE["rate"]

    # 1순위: 토스증권 환율 API
    if toss_api.is_enabled():
        try:
            rate = toss_api.get_exchange_rate("USD", "KRW")
            if rate and rate > 0:
                _FX_CACHE["rate"] = rate
                _FX_CACHE["ts"]   = now
                return rate
        except Exception as e:
            app.logger.warning(f"[FX] toss rate failed: {e}")

    # 2순위: yfinance KRW=X
    try:
        df = yf.Ticker("KRW=X").history(period="5d", interval="1d", auto_adjust=False)
        if df is not None and not df.empty:
            rate = float(df["Close"].iloc[-1])
            if rate > 0:
                _FX_CACHE["rate"] = rate
                _FX_CACHE["ts"]   = now
                return rate
    except Exception as e:
        app.logger.warning(f"[FX] USD/KRW fetch failed: {e}")
    return _FX_CACHE.get("rate") or 1380.0


def _to_krw(amount, currency, exchange_rate=None):
    """amount 를 KRW 환산. exchange_rate 명시되면 사용, 아니면 현재 환율."""
    if currency == "KRW":
        return amount
    if exchange_rate is None:
        exchange_rate = _get_usd_krw_rate()
    return amount * exchange_rate


_CURRENT_PRICE_CACHE = {}   # ticker -> (epoch, price)
_CURRENT_PRICE_TTL = 3       # 3초 — 1초 폴링 부하 완화 (모의투자 체결 정확도엔 영향 미미)

def _fetch_current_price(ticker):
    """종목 실시간 현재가 (native currency). 토스 → 네이버(한국) → yfinance 순. 3초 캐시."""
    now = time.time()
    cached = _CURRENT_PRICE_CACHE.get(ticker)
    if cached and (now - cached[0]) < _CURRENT_PRICE_TTL:
        return cached[1]
    price = _fetch_current_price_uncached(ticker)
    if price:
        _CURRENT_PRICE_CACHE[ticker] = (now, price)
    return price


def _toss_batch_prices(tickers):
    """토스 묶음 조회(200종목에 1번) → {ticker: price}. 종목 코드 하나 때문에 묶음이 통째로 거절되면(400 · 404 · 422)
    반으로 나눠 다시 묻는다(추가 최대 8번). 한도 초과 · 장애 · 시간 초과면 더 묻지 않는다."""
    out, todo, extra = {}, [tickers[i:i + 200] for i in range(0, len(tickers), 200)], 8
    while todo:
        part = todo.pop(0)
        got = toss_api.get_prices_cached(part, ttl=_CURRENT_PRICE_TTL)
        out.update({t: float(v["price"]) for t, v in got.items() if v.get("price")})
        if not got and len(part) > 1 and extra >= 2 and toss_api.last_price_error() in (400, 404, 422):
            extra -= 2
            todo += [part[:len(part) // 2], part[len(part) // 2:]]
    return out


def _fallback_price(ticker):
    """토스에 없는 종목 현재가: 네이버(한국) → yfinance. _fetch_current_price_uncached 의 2 · 3순위와 같다."""
    if ticker.upper().endswith((".KS", ".KQ")):
        try:
            nv = fetch_naver_realtime_price(ticker.split(".")[0])
            if nv and nv.get("current_price"):
                return float(nv["current_price"])
        except Exception:
            pass
    try:
        fi = yf.Ticker(ticker).fast_info
        p = getattr(fi, "last_price", None) or getattr(fi, "regular_market_price", None)
        return float(p) if p else None
    except Exception:
        return None


def _fetch_current_prices(tickers):
    """여러 종목 현재가 {ticker: price | None} — _fetch_current_price 를 종목 수만큼 부르는 대신 토스를 묶음으로 1번 묻는다.
    (잔고 20종목이면 토스 20번 → 1번. 초당 15번 한도 초과 방지, sa-v275) 3초 캐시는 같이 쓴다."""
    now, out = time.time(), {}
    for t in dict.fromkeys(tickers):
        hit = _CURRENT_PRICE_CACHE.get(t)
        out[t] = hit[1] if hit and now - hit[0] < _CURRENT_PRICE_TTL else None
    miss = [t for t, p in out.items() if not p]
    if miss and toss_api.is_enabled():
        # 한국 · 미국 종목만 (도쿄 · 홍콩 등 다른 거래소는 토스에 없음)
        ask = [t for t in miss if toss_api.is_eligible(t) and ("." not in t or t.upper().endswith((".KS", ".KQ")))]
        try:
            out.update(_toss_batch_prices(ask))
        except Exception as e:
            app.logger.warning(f"[PRICE] 토스 묶음 조회 실패: {e}")
    rest = [t for t in miss if not out[t]]
    if rest:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=8) as ex:
            out.update(zip(rest, ex.map(_fallback_price, rest)))
    now = time.time()
    for t in miss:
        if out[t]:
            _CURRENT_PRICE_CACHE[t] = (now, out[t])
    return out


def _fetch_current_price_uncached(ticker):
    """종목 실시간 현재가 (캐시 없음). 토스 → 네이버(한국) → yfinance 순."""
    # 1순위: 토스
    if toss_api.is_enabled() and toss_api.is_eligible(ticker):
        try:
            info = toss_api.get_prices_cached([ticker], ttl=_CURRENT_PRICE_TTL)   # 공용 캐시 (다른 화면의 배치 결과 재사용)
            p = (info.get(ticker) or {}).get("price")
            if p:
                return float(p)
        except Exception:
            pass
    # 2순위: 한국 종목은 네이버 실시간 폴링 (~1분 지연, yfinance보다 빠름)
    if ticker.upper().endswith(".KS") or ticker.upper().endswith(".KQ"):
        try:
            nv = fetch_naver_realtime_price(ticker.split(".")[0])
            if nv and nv.get("current_price"):
                return float(nv["current_price"])
        except Exception:
            pass
    # 3순위: yfinance fast_info
    try:
        fi = yf.Ticker(ticker).fast_info
        p  = getattr(fi, "last_price", None) or getattr(fi, "regular_market_price", None)
        return float(p) if p else None
    except Exception:
        return None


_BENCHMARK_CACHE = {}   # symbol -> {"ts": epoch, "data": [{date, close}, ...]}
_BENCHMARK_TTL = 3600   # 1시간 캐시

def _fetch_benchmark_history(symbol, lookback_days=400):
    """KOSPI/S&P500 일봉 히스토리 (1시간 캐시).
    Returns: list of {"date": "YYYY-MM-DD", "close": float}
    """
    import time
    now = time.time()
    cached = _BENCHMARK_CACHE.get(symbol)
    if cached and (now - cached["ts"] < _BENCHMARK_TTL):
        return cached["data"]
    try:
        days = max(lookback_days, 30) + 10
        df = yf.Ticker(symbol).history(period=f"{days}d", auto_adjust=False)
        by_date = {}
        if df is not None and not df.empty:
            for idx, row in df.iterrows():
                c = safe_float(row.get("Close"))          # NaN(장 마감 뒤 빈 당일 봉) 은 버린다
                if c and c > 0:
                    by_date[idx.strftime("%Y-%m-%d")] = c
        # 한국 지수는 Yahoo 일봉이 하루 이상 늦거나 당일 종가가 비는 일이 잦다
        # (2026-11-25 새벽: ^KS11 이 11/23 까지만 있고 11/24 종가 5,006.03 이 없음) → 네이버 일별 종가로 덮어쓰고 이어 붙인다
        if symbol in _NAVER_INDEX:
            for d, c in _naver_index_daily(_NAVER_INDEX[symbol]).items():
                by_date[d] = c
        if not by_date:
            return cached["data"] if cached else []
        data = [{"date": d, "close": by_date[d]} for d in sorted(by_date)]
        _BENCHMARK_CACHE[symbol] = {"ts": now, "data": data}
        return data
    except Exception as e:
        app.logger.warning(f"[benchmark] {symbol} fetch failed: {e}")
        return cached["data"] if cached else []


def _naver_index_daily(code, n=20):
    """네이버 지수 일별 종가 {YYYY-MM-DD: close} (최근 n 거래일, 장중이면 오늘 현재가 포함). 실패하면 {}."""
    try:
        r = requests.get(f"https://m.stock.naver.com/api/index/{code}/price",
                         params={"pageSize": n, "page": 1},
                         headers={"User-Agent": "Mozilla/5.0"}, timeout=5)
        if r.status_code != 200:
            return {}
        out = {}
        for it in r.json() or []:
            d = str(it.get("localTradedAt") or "")[:10]
            c = safe_float(str(it.get("closePrice", "")).replace(",", ""))
            if len(d) == 10 and c and c > 0:
                out[d] = c
        return out
    except Exception as e:
        app.logger.debug(f"[benchmark] naver {code}: {e}")
        return {}


def _ffill_benchmark(series, extra_dates):
    """주말·휴장일(내 자산 스냅샷은 있는데 지수 종가가 없는 날)에 직전 거래일 수익률을 채워 선이 끊기지 않게.
    series: [{date, return_pct}] (오름차순), extra_dates: 'YYYY-MM-DD' 목록. 첫 지수 값 이전 날짜는 채우지 않는다."""
    if not series:
        return series
    have = {p["date"]: p["return_pct"] for p in series}
    first = series[0]["date"]
    dates = sorted(set(have) | {d for d in extra_dates if d and d >= first})
    out, last = [], None
    for d in dates:
        if d in have:
            last = have[d]
            out.append({"date": d, "return_pct": last})
        elif last is not None:
            out.append({"date": d, "return_pct": last, "filled": True})
    return out


def _max_drawdown_pct(user_id):
    """일별 자산 스냅샷 기준 최대 낙폭(%). 고점 대비 가장 크게 빠진 비율, 데이터 2개 미만이면 0."""
    rows = [r[0] for r in db.session.query(AssetSnapshot.total_assets_krw)
            .filter_by(user_id=user_id).order_by(AssetSnapshot.date.asc()).all() if r[0]]
    peak, mdd = None, 0.0
    for v in rows:
        peak = v if peak is None or v > peak else peak
        if peak > 0:
            mdd = min(mdd, (v / peak - 1) * 100)
    return round(mdd, 2)


def _normalize_benchmark(history, start_date_str):
    """벤치마크 종가 시계열을 start_date 기준 % 수익률로 변환.
    Returns: list of {"date": "YYYY-MM-DD", "return_pct": float}
    """
    if not history or not start_date_str:
        return []
    # 기준 = 시작일 당일(또는 그 직전 거래일) 종가. 주말·휴장일에 시작해도 그날 0% 로 선이 시작되고
    # 다음 거래일까지 비지 않는다 (예전엔 '시작일 이후 첫 종가'라 주말 시작이면 월요일까지 지수선이 없었다)
    before = [pt for pt in history if pt["date"] <= start_date_str and pt.get("close")]
    after = [pt for pt in history if pt["date"] > start_date_str and pt.get("close")]
    if before:
        base_pt = before[-1]
    elif after:
        base_pt = after[0]
    else:
        return []
    baseline = base_pt["close"]
    if not baseline or baseline <= 0:
        return []
    out = []
    if base_pt["date"] < start_date_str:
        out.append({"date": start_date_str, "return_pct": 0.0, "filled": True})
    for pt in history:
        if pt["date"] < start_date_str or not pt.get("close"):
            continue
        out.append({"date": pt["date"], "return_pct": round((pt["close"] / baseline - 1) * 100, 3)})
    return out


def _build_badge_context(user, dashboard_summary, positions, holdings_count):
    """배지 평가용 context 빌더.
    dashboard_summary: dict with total_assets_krw, total_return_pct, realized_pnl_krw, etc.
    positions: 보유 종목 (KRW 평가금액 포함)
    holdings_count: 동시 보유 종목 수
    """
    txs = Transaction.query.filter_by(user_id=user.id).all()
    buy_count  = sum(1 for t in txs if t.type == "buy")
    sell_count = sum(1 for t in txs if t.type == "sell")
    sells      = [t for t in txs if t.type == "sell"]
    wins       = sum(1 for s in sells if (s.realized_pnl_krw or 0) > 0)
    win_rate   = (wins / len(sells) * 100) if sells else 0

    # 단일 매도 최대 실현 수익률 (price 기준)
    max_single_pct = 0.0
    loss_cut_count = 0
    for s in sells:
        # 매수 평균가를 정확히 다시 찾기 어려우므로, realized_pnl_krw 기반 근사
        if s.amount_krw and s.amount_krw > 0:
            pct = (s.realized_pnl_krw or 0) / s.amount_krw * 100
            if pct > max_single_pct:
                max_single_pct = pct
            if -15 <= pct <= -1:
                loss_cut_count += 1

    # 한국/미국 종목 누적 매수
    kr_tickers = set()
    us_tickers = set()
    for t in txs:
        if t.type != "buy":
            continue
        if t.currency == "KRW":
            kr_tickers.add(t.ticker)
        elif t.currency == "USD":
            us_tickers.add(t.ticker)

    # 현재 보유 한/미 여부
    has_kr = any(p.get("currency") == "KRW" for p in positions)
    has_us = any(p.get("currency") == "USD" for p in positions)

    # 단일 종목 최대 평가금액
    max_pos_value = max((p.get("value_krw") or 0) for p in positions) if positions else 0

    # 스냅샷 일수
    snapshot_days = AssetSnapshot.query.filter_by(user_id=user.id).count()

    # ── 재미 배지용 추가 통계 ──
    from collections import Counter
    # 올빼미: 한국시간 0~6시(미국장 시간대) 거래 수 (timestamp는 UTC 저장)
    night_owl_count = sum(
        1 for t in txs if t.timestamp and 0 <= ((t.timestamp.hour + 9) % 24) < 6
    )
    # 단일 거래 최대 금액 (KRW)
    max_single_trade_krw = max((t.amount_krw or 0) for t in txs) if txs else 0
    # 1주 매매 경험
    has_single_share = any(abs((t.quantity or 0) - 1) < 1e-9 for t in txs)
    # 동일 종목 최다 매수 횟수 (물타기)
    buy_ticker_counts = Counter(t.ticker for t in txs if t.type == "buy")
    max_same_ticker_buys = max(buy_ticker_counts.values()) if buy_ticker_counts else 0
    # 누적 거래 고유 종목 수
    unique_tickers_traded = len({t.ticker for t in txs})
    # 현재 보유 중 최저 손익률 (가장 큰 평가손실, 다이아몬드 핸드)
    worst_holding_pct = min((p.get("pnl_pct") or 0) for p in positions) if positions else 0
    # 최대 연속 익절 (시간순 매도)
    sorted_sells = sorted(sells, key=lambda s: s.timestamp or datetime.min)
    max_win_streak = _cur_streak = 0
    for s in sorted_sells:
        if (s.realized_pnl_krw or 0) > 0:
            _cur_streak += 1
            max_win_streak = max(max_win_streak, _cur_streak)
        else:
            _cur_streak = 0
    # 현금 비중 (풀베팅)
    _total = dashboard_summary["total_assets_krw"]
    cash_ratio = ((user.cash_balance or 0) / _total) if _total > 0 else 1.0
    # 매수 당일 매도 (광속 매매) — 같은 종목 같은 날 buy+sell
    _buy_days, _sell_days = {}, {}
    for t in txs:
        if not t.timestamp:
            continue
        d = t.timestamp.date()
        (_buy_days if t.type == "buy" else _sell_days).setdefault(t.ticker, set()).add(d)
    same_day_flip = any(_buy_days.get(tk, set()) & days for tk, days in _sell_days.items())

    return {
        "user_id":                 user.id,
        "total_assets_krw":        dashboard_summary["total_assets_krw"],
        "total_return_pct":        dashboard_summary["total_return_pct"],
        "realized_pnl_krw":        dashboard_summary["realized_pnl_krw"],
        "tx_count":                len(txs),
        "buy_count":               buy_count,
        "sell_count":              sell_count,
        "win_rate":                win_rate,
        "max_single_realized_pct": max_single_pct,
        "loss_cut_count":          loss_cut_count,
        "holdings_count":          holdings_count,
        "max_position_value_krw":  max_pos_value,
        "has_kr":                  has_kr,
        "has_us":                  has_us,
        "kr_unique_buys":          len(kr_tickers),
        "us_unique_buys":          len(us_tickers),
        "snapshot_days":           snapshot_days,
        # 재미 배지용
        "night_owl_count":         night_owl_count,
        "max_single_trade_krw":    max_single_trade_krw,
        "has_single_share":        has_single_share,
        "max_same_ticker_buys":    max_same_ticker_buys,
        "unique_tickers_traded":   unique_tickers_traded,
        "worst_holding_pct":       worst_holding_pct,
        "max_win_streak":          max_win_streak,
        "cash_ratio":              cash_ratio,
        "same_day_flip":           same_day_flip,
    }


def _check_and_award_badges(user, ctx):
    """ctx에 따라 새로 자격이 된 배지 부여. 새로 받은 키 리스트 반환."""
    from services.badges import evaluate_badges
    earned = {b.badge_key for b in UserBadge.query.filter_by(user_id=user.id).all()}
    new_keys = evaluate_badges(ctx, earned)
    if not new_keys:
        return []
    try:
        for k in new_keys:
            db.session.add(UserBadge(user_id=user.id, badge_key=k))
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        app.logger.warning(f"[badge] award failed for user {user.id}: {e}")
        return []
    return new_keys


def _save_today_snapshot(user_id, total_assets_krw, cash_krw, positions_value_krw):
    """오늘 날짜로 자산 스냅샷 upsert (시장 타임존 KST 기준)."""
    try:
        from datetime import date
        import pytz
        today = datetime.now(pytz.timezone("Asia/Seoul")).date()
    except Exception:
        from datetime import date
        today = date.today()

    try:
        existing = AssetSnapshot.query.filter_by(user_id=user_id, date=today).first()
        if existing:
            existing.total_assets_krw    = total_assets_krw
            existing.cash_krw            = cash_krw
            existing.positions_value_krw = positions_value_krw
        else:
            snap = AssetSnapshot(
                user_id=user_id, date=today,
                total_assets_krw=total_assets_krw,
                cash_krw=cash_krw,
                positions_value_krw=positions_value_krw,
            )
            db.session.add(snap)
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        app.logger.warning(f"[snapshot] failed for user {user_id}: {e}")


@app.route("/api/trading/dashboard")
@login_required
def trading_dashboard():
    """모의투자 대시보드: 총 자산, 현금, 보유 종목, 평가 손익."""
    user = current_user
    try:
        splits.check_user(user.id)          # 하루 1회: 보유 종목에 미반영 액면분할이 있으면 수량·단가 보정
    except Exception as e:
        app.logger.warning(f"[SPLIT] 대시보드 점검 실패: {e}")
    # 기존 유저 보호: NULL 이면 1억으로 초기화
    if user.cash_balance is None:
        user.cash_balance = INITIAL_CAPITAL_KRW
    if user.initial_capital is None:
        user.initial_capital = INITIAL_CAPITAL_KRW
    db.session.commit()

    fx = _get_usd_krw_rate()
    holdings = PaperHolding.query.filter_by(user_id=user.id).all()

    positions = []
    positions_value_krw = 0.0
    unrealized_pnl_krw  = 0.0

    if holdings:
        tickers = list({h.ticker for h in holdings})
        prices = _fetch_current_prices(tickers)

        # 종목별 최근 포지션 노트 (최신 거래 메모 1개)
        latest_notes = {}
        note_txs = Transaction.query.filter(
            Transaction.user_id == user.id,
            Transaction.ticker.in_(tickers),
            Transaction.note.isnot(None),
        ).order_by(Transaction.timestamp.desc()).all()
        for t in note_txs:
            latest_notes.setdefault(t.ticker, t.note)

        for h in holdings:
            cp  = prices.get(h.ticker)
            cur = h.currency or "USD"
            value_native = (cp or 0) * h.quantity
            cost_native  = h.purchase_price * h.quantity
            # KRW 환산
            rate = _paper_rate(cur, fx)
            value_krw = value_native * rate
            cost_krw  = cost_native  * rate
            pnl_krw = value_krw - cost_krw
            pnl_pct = ((cp or 0) - h.purchase_price) / h.purchase_price * 100 if h.purchase_price else 0
            positions_value_krw += value_krw
            unrealized_pnl_krw  += pnl_krw
            positions.append({
                "id":             h.id,
                "ticker":         h.ticker,
                "name":           h.name,
                "currency":       cur,
                "quantity":       h.quantity,
                "purchase_price": h.purchase_price,
                "current_price":  cp,
                "value_krw":      round(value_krw),
                "cost_krw":       round(cost_krw),
                "pnl_krw":        round(pnl_krw),
                "pnl_pct":        round(pnl_pct, 2),
                "note":           latest_notes.get(h.ticker),
                "target_price":   h.target_price,
                "stop_loss_price": h.stop_loss_price,
            })

    total_assets_krw = user.cash_balance + positions_value_krw
    total_return_pct = ((total_assets_krw - user.initial_capital) / user.initial_capital * 100) \
                       if user.initial_capital > 0 else 0

    # 실현 손익 (모든 매도 거래 합)
    realized_pnl_krw = db.session.query(
        db.func.coalesce(db.func.sum(Transaction.realized_pnl_krw), 0)
    ).filter_by(user_id=user.id).scalar() or 0

    # 거래 통계
    tx_count = Transaction.query.filter_by(user_id=user.id).count()
    sells    = Transaction.query.filter_by(user_id=user.id, type="sell").all()
    wins     = sum(1 for s in sells if (s.realized_pnl_krw or 0) > 0)
    win_rate = (wins / len(sells) * 100) if sells else 0

    # 오늘 자산 스냅샷 저장 (자산 변화 차트용)
    _save_today_snapshot(
        user.id,
        total_assets_krw=total_assets_krw,
        cash_krw=user.cash_balance,
        positions_value_krw=positions_value_krw,
    )

    # 배지 자동 부여
    dashboard_summary = {
        "total_assets_krw": total_assets_krw,
        "total_return_pct": total_return_pct,
        "realized_pnl_krw": realized_pnl_krw,
    }
    new_badges = _check_and_award_badges(
        user,
        _build_badge_context(user, dashboard_summary, positions, len(holdings)),
    )

    return jsonify({
        "cash_krw":            round(user.cash_balance),
        "initial_capital_krw": round(user.initial_capital),
        "positions_value_krw": round(positions_value_krw),
        "total_assets_krw":    round(total_assets_krw),
        "total_return_pct":    round(total_return_pct, 2),
        "unrealized_pnl_krw":  round(unrealized_pnl_krw),
        "realized_pnl_krw":    round(realized_pnl_krw),
        "exchange_rate":       round(fx, 2),
        "fx_rates":            {c: round(_paper_rate(c, fx), 4) for c in {p["currency"] for p in positions} - {"KRW", "USD"}},
        "positions":           positions,
        "stats": {
            "total_trades": tx_count,
            "total_sells":  len(sells),
            "wins":         wins,
            "win_rate":     round(win_rate, 1),
            "max_drawdown_pct": _max_drawdown_pct(user.id),
        },
        "real_holdings_count": Holding.query.filter_by(user_id=user.id).count(),
        "newly_earned_badges": new_badges,   # 이번 호출에 새로 받은 배지 키 목록
        "nickname":            user.nickname,
    })


@app.route("/api/realtime-price")
@login_required
def realtime_price():
    """종목 실시간 단가 (모의 매수/매도 모달 1초 폴링용).
    Returns: { ticker, price, currency } / 실패 시 price=null
    """
    ticker = (request.args.get("ticker") or "").strip().upper()
    if not ticker:
        return jsonify({"error": "ticker 필요"}), 400
    price = _fetch_current_price(ticker)
    currency = _currency_for_ticker(ticker)
    # 정규장 시간인지 (모달의 '실시간' / '장 마감 종가' 배지) — market_hours: 주말 · 거래소 휴장일 · 조기폐장 반영
    market_open = _is_market_open(ticker)
    # sa-v235: 장외 세션 체결 근거가 있는 시세만 ext_* 로 (ref = 화면이 가진 정규장 종가, 유효한 양수만)
    ref = safe_float(request.args.get("ref"))
    if not (ref is not None and math.isfinite(ref) and ref > 0):
        ref = None
    ext = None if market_open else _ext_quote(ticker, regular_close=ref)
    return jsonify({
        "ticker": ticker,
        "price": round(float(price), 6) if price else None,
        "currency": currency,
        "market_open": market_open,
        "us_session": _us_session_fields(ticker)["us_session"],   # 미국 23시간 세션 (한국 종목은 None)
        "kr_session": _kr_session_fields(ticker)["kr_session"],   # 한국 장외 세션 (미국 종목은 None)
        "asia_session": _asia_session_fields(ticker)["asia_session"],   # 일본 · 홍콩 장 상태 (그 외 None)
        "krw_rate": round(_paper_rate(currency), 4) if currency not in ("KRW", "USD") else None,   # 엔 · 홍콩 달러 1단위 → 원
        "ext_price": round(float(ext["price"]), 6) if ext else None,
        "ext_base_price": ref if ext else None,       # 등락 기준 = 마지막 정규장 종가 (한 · 미 공통, sa-v278)
        "ext_session": ext.get("session") if ext else None,
        "ext_source": ext.get("source") if ext else None,
        "ext_as_of": ext.get("as_of") if ext else None,
        **_next_session_fields(ticker),
    })


PAPER_FEE_RATE = 0.001        # 사용자 모의투자 수수료 0.1% (봇은 0.15%를 따로 넘긴다)


def _stock_db_name(ticker, fallback):
    for s in STOCK_DB:
        if s.get("symbol") == ticker:
            return s.get("name") or fallback
    return fallback


def paper_buy(user, ticker, name, qty, price, fee_rate=PAPER_FEE_RATE, note=None, fx=None, commit=True):
    """모의투자 매수 공용 로직 (사용자 화면 매수 · AI 봇 자동 매수가 함께 쓴다).
    price 는 호출 측이 정한 체결가(사용자: 서버 실시간가, 봇: 신호 체결가). → (Transaction, None) | (None, 오류 문구)"""
    if user.cash_balance is None:
        user.cash_balance = INITIAL_CAPITAL_KRW
    currency = _currency_for_ticker(ticker)
    if name == ticker:
        name = _stock_db_name(ticker, name)
    existing = PaperHolding.query.filter_by(user_id=user.id, ticker=ticker).first()
    if existing and (existing.currency or "USD") != currency:      # sa-v305 전에 달러로 계산돼 산 일본 · 홍콩 보유분
        return None, "예전에 달러로 계산돼 담긴 보유분이 있습니다. 먼저 모두 매도한 뒤 다시 매수해 주세요"
    rate = _paper_rate(currency, fx)
    amount_native = price * qty
    amount_krw    = amount_native * rate
    fee_krw       = round(amount_krw * fee_rate)
    total_krw     = amount_krw + fee_krw
    if user.cash_balance < total_krw:
        return None, f"현금 부족 (필요 {round(total_krw):,}원, 보유 {round(user.cash_balance):,}원)"

    user.cash_balance -= total_krw
    if existing:
        new_qty = existing.quantity + qty
        avg     = (existing.purchase_price * existing.quantity + price * qty) / new_qty
        existing.quantity       = round(new_qty, 6)
        existing.purchase_price = round(avg, 6)
        existing.name           = name
        existing.currency       = currency
    else:
        db.session.add(PaperHolding(user_id=user.id, ticker=ticker, name=name,
                                    quantity=qty, purchase_price=price, currency=currency))
    tx = Transaction(
        user_id=user.id, ticker=ticker, name=name,
        type="buy", price=price, quantity=qty,
        currency=currency, exchange_rate=rate,
        fee_krw=fee_krw, amount_krw=round(amount_krw),
        realized_pnl_krw=0, note=note,
    )
    db.session.add(tx)
    if commit:
        db.session.commit()
    return tx, None


def paper_sell(user, ticker, qty, price, fee_rate=PAPER_FEE_RATE, note=None, fx=None, commit=True):
    """모의투자 매도 공용 로직. → (Transaction, None) | (None, 오류 문구)"""
    if user.cash_balance is None:
        user.cash_balance = INITIAL_CAPITAL_KRW
    holding = PaperHolding.query.filter_by(user_id=user.id, ticker=ticker).first()
    if not holding:
        return None, "보유하지 않은 종목입니다"
    if qty > holding.quantity:
        return None, f"보유 수량 초과 (보유 {holding.quantity}, 매도 시도 {qty})"
    currency = holding.currency or "USD"
    rate = _paper_rate(currency, fx)
    amount_native = price * qty
    amount_krw    = amount_native * rate
    fee_krw       = round(amount_krw * fee_rate)
    proceeds_krw  = amount_krw - fee_krw
    # 실현 손익 = (매도가 - 매입가) * 수량 (KRW 환산)
    pnl_native = (price - holding.purchase_price) * qty
    pnl_krw    = pnl_native * rate
    user.cash_balance += proceeds_krw
    hold_name = holding.name
    if qty >= holding.quantity:
        db.session.delete(holding)
    else:
        holding.quantity = round(holding.quantity - qty, 6)
    tx = Transaction(
        user_id=user.id, ticker=ticker, name=hold_name or ticker,
        type="sell", price=price, quantity=qty,
        currency=currency, exchange_rate=rate,
        fee_krw=fee_krw, amount_krw=round(amount_krw),
        realized_pnl_krw=round(pnl_krw), note=note,
    )
    db.session.add(tx)
    if commit:
        db.session.commit()
    return tx, None


@app.route("/api/trading/buy", methods=["POST"])
@login_required
def trading_buy():
    """모의 매수.
    Body: { ticker, name?, quantity, note? }
    ⚠️ 체결가는 클라이언트 입력이 아닌 서버 실시간가로 강제 (수익률 조작 방지).
    """
    data = request.get_json() or {}
    ticker = (data.get("ticker") or "").strip().upper()
    name   = (data.get("name") or "").strip() or ticker
    qty    = _finite_num(data.get("quantity") or 0)
    note   = (data.get("note") or "").strip()[:300] or None

    if qty is None:
        return jsonify({"error": "수량은 유한한 숫자여야 합니다"}), 400
    if not ticker or qty <= 0:
        return jsonify({"error": "티커/수량을 올바르게 입력해주세요"}), 400
    targets, terr = _parse_exit_targets(data)
    if terr:
        return jsonify({"error": terr}), 400

    # 체결가 = 서버 실시간가 (클라이언트가 보낸 price 무시 → 조작 차단)
    price = _fetch_current_price(ticker)
    if not price or price <= 0:
        return jsonify({"error": "현재가를 가져올 수 없어 매수할 수 없습니다. 잠시 후 다시 시도해주세요"}), 503
    # 예약은 체결가 기준으로 검증 (목표가 > 체결가 > 손절가). 어긋나면 매수 자체를 하지 않는다
    verr = _validate_exit_targets(targets, float(price))
    if verr:
        return jsonify({"error": verr, "price": float(price)}), 400

    tx, err = paper_buy(current_user, ticker, name, qty, float(price), note=note, commit=False)
    if err:
        return jsonify({"error": err}), 400
    if targets:
        db.session.flush()
        h = PaperHolding.query.filter_by(user_id=current_user.id, ticker=ticker).first()
        for k, v in targets.items():
            setattr(h, k, v)
    db.session.commit()
    h = PaperHolding.query.filter_by(user_id=current_user.id, ticker=ticker).first()
    return jsonify({
        "ok": True,
        "transaction": tx.to_dict(),
        "cash_balance": round(current_user.cash_balance),
        "targets": {"target_price": h.target_price, "stop_loss_price": h.stop_loss_price} if h else None,
    })


def _parse_exit_targets(data):
    """body 의 target_price · stop_loss_price → ({필드: 값|None}, 오류). 키가 없으면 그 필드는 건드리지 않는다.
    빈 문자열·null·0 은 '해제'(None)."""
    import math
    out = {}
    for k in ("target_price", "stop_loss_price"):
        if k not in data:
            continue
        v = data.get(k)
        if v in (None, "", 0, "0"):
            out[k] = None
            continue
        try:
            v = float(v)
        except (TypeError, ValueError):
            return None, ("목표가" if k == "target_price" else "손절가") + "는 숫자로 입력해 주세요"
        if not math.isfinite(v) or v <= 0:
            return None, ("목표가" if k == "target_price" else "손절가") + "는 0보다 커야 합니다"
        out[k] = round(v, 4)
    return out, None


def _validate_exit_targets(targets, price):
    """목표가 > 현재가, 손절가 < 현재가. → 오류 문구 | None"""
    t, s = (targets or {}).get("target_price"), (targets or {}).get("stop_loss_price")
    if t is not None and not t > price:
        return f"목표가는 현재가({price:,.2f})보다 높아야 합니다"
    if s is not None and not s < price:
        return f"손절가는 현재가({price:,.2f})보다 낮아야 합니다"
    return None


@app.route("/api/trading/holdings/<path:ticker>/targets", methods=["PATCH", "PUT"])
@login_required
def trading_holding_targets(ticker):
    """보유 종목의 목표가·손절가 수정/해제.
    Body: { target_price?: number|null, stop_loss_price?: number|null }  (보낸 키만 바뀜, null = 해제)"""
    ticker = (ticker or "").strip().upper()
    h = PaperHolding.query.filter_by(user_id=current_user.id, ticker=ticker).first()
    if not h:
        return jsonify({"error": "보유하지 않은 종목입니다"}), 404
    targets, terr = _parse_exit_targets(request.get_json(silent=True) or {})
    if terr:
        return jsonify({"error": terr}), 400
    if any(v is not None for v in targets.values()):
        price = _fetch_current_price(ticker)
        if not price or price <= 0:
            return jsonify({"error": "현재가를 가져올 수 없어 예약을 검증하지 못했습니다. 잠시 후 다시 시도해주세요"}), 503
        verr = _validate_exit_targets({k: v for k, v in targets.items() if v is not None}, float(price))
        if verr:
            return jsonify({"error": verr, "price": float(price)}), 400
    for k, v in targets.items():
        setattr(h, k, v)
    db.session.commit()
    return jsonify({"ok": True, "ticker": ticker, "target_price": h.target_price, "stop_loss_price": h.stop_loss_price})


def _live_quotes(tickers):
    """{ticker: 현재가}. 토스 1회 배치(20초 공용 캐시) → 없는 종목만 기존 경로(토스 단건 → 네이버 → yfinance, 3초 캐시, 동시 4)."""
    quotes = {}
    if not tickers:
        return quotes
    try:
        quotes = {t: float(i["price"]) for t, i in toss_api.get_prices_cached(tickers).items() if i.get("price")}
    except Exception:
        pass
    rest = [t for t in tickers if t not in quotes]
    if rest:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=min(4, len(rest))) as ex:
            quotes.update({t: p for t, p in zip(rest, ex.map(_fetch_current_price, rest)) if p})
    return quotes


def paper_auto_exits(market, quotes=None):
    """장중 5분 체크(bot_engine 스케줄러)에서 호출: 목표가·손절가가 예약된 사용자 모의 보유 종목만 시세 확인 → 전량 자동 매도.
    예약이 하나도 없으면 쿼리 1번 후 바로 끝 (시세 조회 없음). quotes 는 테스트용 {ticker: 현재가}.
    중복 체결 방지: 체결 직전에 행을 잠그고(PostgreSQL FOR UPDATE) 예약·수량을 다시 확인한 뒤 예약을 지우고 매도한다."""
    rows = (PaperHolding.query
            .filter((PaperHolding.target_price.isnot(None)) | (PaperHolding.stop_loss_price.isnot(None)))
            .with_entities(PaperHolding.id, PaperHolding.ticker).all())
    rows = [r for r in rows if market_hours.market_of(r.ticker) == market]
    if not rows:
        return {"checked": 0, "closed": 0}
    tickers = sorted({r.ticker for r in rows})
    if quotes is None:
        quotes = _live_quotes(tickers)
    # 오손절 방어: 매입가 대비 -40% 이상(분할 비율만큼 떨어진 것처럼 보임)이면 먼저 액면분할 여부를 확인.
    # 분할이면 수량·매입가·목표가·손절가를 보정하고 이번 회차 자동 청산은 건너뛴다 (다음 5분 체크에서 보정값으로 판정)
    split_hit = set()
    try:
        held = PaperHolding.query.filter(PaperHolding.id.in_([r.id for r in rows])).all()
        # 같은 종목을 여러 사람이 들고 있을 수 있어 보유 건마다 본다 (한 건이라도 -40% 이하면 확인)
        sus = sorted({h.ticker for h in held if h.purchase_price and quotes.get(h.ticker)
                      and quotes[h.ticker] <= h.purchase_price * splits.DROP_GUARD})
        if sus:
            split_hit = splits.guard_drop(sus)
            if split_hit:
                app.logger.info(f"[paper_exit] 액면분할 반영 → 이번 회차 자동 청산 건너뜀: {sorted(split_hit)}")
    except Exception as e:
        db.session.rollback()
        app.logger.warning(f"[paper_exit] 분할 확인 실패: {e}")
    # 이중 방어: yfinance splits 가 아직 비어 있어도 (a) 가격 기록이 분할을 가리키면 보류, (b) 첫 감지면 1회 보류 후 재판정
    hold_ids = set()
    try:
        for h in PaperHolding.query.filter(PaperHolding.id.in_([r.id for r in rows])).all():
            px = quotes.get(h.ticker)
            if (h.ticker in split_hit or not px or h.stop_loss_price is None or px > h.stop_loss_price
                    or not h.purchase_price or px > h.purchase_price * splits.DROP_GUARD):
                continue
            first = (Transaction.query.filter(Transaction.user_id == h.user_id, Transaction.ticker == h.ticker,
                                              db.func.lower(Transaction.type) == "buy")
                     .order_by(Transaction.timestamp).first())
            bdt = (first.timestamp if first else h.created_at)
            verdict, why = splits.drop_decision("paper", h.id, h.ticker, h.purchase_price, bdt.date() if bdt else None, px)
            if verdict == "hold":
                hold_ids.add(h.id)
                app.logger.info(f"[paper_exit] {h.ticker} #{h.id} 손절 보류: {why}")
    except Exception as e:
        db.session.rollback()
        app.logger.warning(f"[paper_exit] 급락 보류 판정 실패: {e}")
    fx = _get_usd_krw_rate()
    closed = []
    for r in rows:
        px = quotes.get(r.ticker)
        if not px or px <= 0 or r.ticker in split_hit or r.id in hold_ids:
            continue
        try:
            h = PaperHolding.query.filter_by(id=r.id).with_for_update().first()
            if not h or not h.quantity or h.quantity <= 0:
                db.session.rollback()
                continue
            kind = None
            if h.target_price is not None and px >= h.target_price:
                kind = "익절"
            elif h.stop_loss_price is not None and px <= h.stop_loss_price:
                kind = "손절"
            if not kind:
                db.session.rollback()
                continue
            user = User.query.get(h.user_id)
            level = h.target_price if kind == "익절" else h.stop_loss_price
            pnl_pct = (px / h.purchase_price - 1) * 100 if h.purchase_price else 0.0
            ticker, name, qty, cur = h.ticker, h.name, h.quantity, h.currency or "USD"
            h.target_price = h.stop_loss_price = None          # 같은 예약으로 두 번 팔지 않게 먼저 지운다
            fmt = lambda v: fmt_price(v, cur)
            tx, err = paper_sell(user, ticker, qty, float(px), fx=fx, commit=False,
                                 note=f"[자동 {kind}] {'목표가' if kind == '익절' else '손절가'} {fmt(level)} 도달")
            if err:
                db.session.rollback()
                continue
            db.session.commit()
            closed.append((user.id, ticker, name, kind, pnl_pct, px, tx.realized_pnl_krw, cur, qty))
        except Exception as e:
            db.session.rollback()
            app.logger.warning(f"[paper_exit] {r.ticker} 실패: {e}")
    for uid, ticker, name, kind, pnl_pct, px, pnl_krw, cur, qty in closed:
        fmt_px = fmt_price(px, cur)
        label = ticker if cur != "KRW" else name
        try:
            notifier.notify_user(uid, "paper_exit", f"[모의투자 자동 {kind}] {label} {pnl_pct:+.1f}% 체결",
                                 f"{name} {qty:g}주 · 체결가 {fmt_px} · 실현 손익 {int(round(pnl_krw or 0)):+,}원",
                                 "/trading", tag=f"paper-exit-{ticker}")
        except Exception as e:
            app.logger.warning(f"[paper_exit] 알림 실패 user={uid}: {e}")
    if closed:
        app.logger.info(f"[paper_exit] {market} 자동 청산 {len(closed)}건")
    return {"checked": len(rows), "closed": len(closed)}


@app.route("/api/trading/sell", methods=["POST"])
@login_required
def trading_sell():
    """모의 매도.
    Body: { ticker, quantity, note? }
    ⚠️ 체결가는 클라이언트 입력이 아닌 서버 실시간가로 강제 (수익률 조작 방지).
    """
    data = request.get_json() or {}
    ticker = (data.get("ticker") or "").strip().upper()
    qty    = _finite_num(data.get("quantity") or 0)
    note   = (data.get("note") or "").strip()[:300] or None

    if qty is None:
        return jsonify({"error": "수량은 유한한 숫자여야 합니다"}), 400
    if not ticker or qty <= 0:
        return jsonify({"error": "티커/수량을 올바르게 입력해주세요"}), 400

    holding = PaperHolding.query.filter_by(user_id=current_user.id, ticker=ticker).first()
    if not holding:
        return jsonify({"error": "보유하지 않은 종목입니다"}), 400
    if qty > holding.quantity:
        return jsonify({
            "error": f"보유 수량 초과 (보유 {holding.quantity}, 매도 시도 {qty})"
        }), 400

    # 체결가 = 서버 실시간가 (클라이언트가 보낸 price 무시 → 조작 차단)
    price = _fetch_current_price(ticker)
    if not price or price <= 0:
        return jsonify({"error": "현재가를 가져올 수 없어 매도할 수 없습니다. 잠시 후 다시 시도해주세요"}), 503

    tx, err = paper_sell(current_user, ticker, qty, float(price), note=note)
    if err:
        return jsonify({"error": err}), 400
    return jsonify({
        "ok": True,
        "transaction": tx.to_dict(),
        "cash_balance": round(current_user.cash_balance),
        "realized_pnl_krw": tx.realized_pnl_krw,
    })


@app.route("/api/trading/transactions")
@login_required
def trading_transactions():
    """거래 내역 (최신순)."""
    limit = min(int(request.args.get("limit", 50)), 200)
    txs = Transaction.query.filter_by(user_id=current_user.id)\
            .order_by(Transaction.timestamp.desc()).limit(limit).all()
    return jsonify([t.to_dict() for t in txs])


# ── AI 매매 코치 ────────────────────────────────────────────
# 허용 문자: ASCII(영문·숫자·문장부호), 한글(음절·자모), 일반 문장부호(·…—– 따옴표), ₩
_COACH_FOREIGN_RE = re.compile(
    "[^ -~가-힣ㄱ-ㆎ"
    "·–—‘’“”…₩\n]+"
)
def _coach_stats_block(txs):
    """거래 목록에서 결정적 통계를 계산해 프롬프트용 텍스트 블록 생성.
    FIFO로 매수-매도를 짝지어 라운드트립별 보유기간·손익을 구한다.
    (해석을 AI에 맡기지 않고 수치를 직접 계산해야 피드백이 구체적이 됨)
    """
    chrono = sorted(txs, key=lambda t: t.timestamp or datetime.min)
    buys  = [t for t in chrono if t.type == "buy"]
    sells = [t for t in chrono if t.type == "sell"]
    total_fees = sum((t.fee_krw or 0) for t in chrono)

    # FIFO 라운드트립 매칭
    lots, trips = {}, []
    for t in chrono:
        if t.type == "buy":
            lots.setdefault(t.ticker, []).append([t.quantity, t.price, t.timestamp])
            continue
        fxk = (t.exchange_rate or 1.0) if t.currency != "KRW" else 1.0
        remain = t.quantity
        q = lots.get(t.ticker) or []
        while remain > 1e-9 and q:
            lot = q[0]
            take = min(lot[0], remain)
            days = None
            if t.timestamp and lot[2]:
                days = max(0, (t.timestamp - lot[2]).days)
            trips.append({
                "ticker": t.ticker, "name": t.name, "days": days,
                "pnl": (t.price - lot[1]) * take * fxk,
            })
            lot[0] -= take
            remain -= take
            if lot[0] <= 1e-9:
                q.pop(0)

    out = [f"[통계] (단위: KRW)"]
    out.append(f"- 총 거래 {len(chrono)}건 (매수 {len(buys)}, 매도 {len(sells)}), "
               f"수수료 합계 {round(total_fees):,}원")

    if trips:
        wins = [r for r in trips if r["pnl"] > 0]
        win_rate = len(wins) / len(trips) * 100
        total_pnl = sum(r["pnl"] for r in trips)
        out.append(f"- 완결 매매(매수→매도 짝) {len(trips)}건: 승 {len(wins)} / "
                   f"패 {len(trips)-len(wins)} (승률 {win_rate:.0f}%), "
                   f"실현손익 합 {round(total_pnl):+,}원")

        dated = [r for r in trips if r["days"] is not None]
        if dated:
            avg_days = sum(r["days"] for r in dated) / len(dated)
            short  = [r for r in dated if r["days"] < 3]
            longer = [r for r in dated if r["days"] >= 3]
            def _seg(rs):
                if not rs:
                    return "0건"
                w = sum(1 for r in rs if r["pnl"] > 0)
                return (f"{len(rs)}건 승률 {w/len(rs)*100:.0f}% "
                        f"손익 {round(sum(r['pnl'] for r in rs)):+,}원")
            out.append(f"- 평균 보유 {avg_days:.1f}일 / "
                       f"3일 미만 단타: {_seg(short)} / 3일 이상: {_seg(longer)}")

        best = max(trips, key=lambda r: r["pnl"])
        worst = min(trips, key=lambda r: r["pnl"])
        out.append(f"- 최고 수익 매매: {best['name']}({best['ticker']}) "
                   f"{round(best['pnl']):+,}원 (보유 {best['days']}일) / "
                   f"최대 손실 매매: {worst['name']}({worst['ticker']}) "
                   f"{round(worst['pnl']):+,}원 (보유 {worst['days']}일)")

        # 종목별 회전 (거래 많은 순 TOP3)
        per = {}
        for r in trips:
            d = per.setdefault(r["ticker"], {"name": r["name"], "n": 0, "pnl": 0.0})
            d["n"] += 1
            d["pnl"] += r["pnl"]
        top = sorted(per.values(), key=lambda d: -d["n"])[:3]
        out.append("- 같은 종목 반복 매매 TOP3: " + ", ".join(
            f"{d['name']} {d['n']}회(손익 {round(d['pnl']):+,}원)" for d in top))

    noted = [t for t in chrono if t.note]
    out.append(f"- 메모 있는 거래 {len(noted)}건 / 전체 {len(chrono)}건")
    if noted and trips:
        noted_tickers = {t.ticker for t in noted if t.type == "buy"}
        nt = [r for r in trips if r["ticker"] in noted_tickers]
        if nt:
            out.append(f"- 메모를 남긴 종목의 완결 매매 {len(nt)}건 "
                       f"손익 합 {round(sum(r['pnl'] for r in nt)):+,}원")
    return "\n".join(out)


_COACH_CACHE = {}            # user_id -> {"text", "ts", "iso", "tx_count"}
_COACH_TTL      = 6 * 3600   # 같은 거래 수면 6시간 캐시
_COACH_COOLDOWN = 10 * 60    # 강제 재분석 최소 간격 10분
_COACH_MIN_TX   = 5


@app.route("/api/trading/coach", methods=["GET", "POST"])
@login_required
def trading_coach():
    """매매 기록(+포지션 노트)을 AI에 보내 패턴 피드백 생성.
    GET: 캐시된 분석만 반환 (없으면 204) — 페이지 로드 시 표시용.
    POST: 새 분석 생성 (캐시/쿨다운 적용).
    """
    user = current_user
    cached = _COACH_CACHE.get(user.id)
    now = time.time()

    if request.method == "GET":
        if cached and (now - cached["ts"] < _COACH_TTL):
            return jsonify({"ok": True, "feedback": cached["text"],
                            "generated_at": cached["iso"], "cached": True})
        return ("", 204)

    txs = Transaction.query.filter_by(user_id=user.id)\
            .order_by(Transaction.timestamp.desc()).limit(200).all()
    if len(txs) < _COACH_MIN_TX:
        return jsonify({
            "error": f"거래가 {_COACH_MIN_TX}건 이상 쌓이면 분석할 수 있어요 (현재 {len(txs)}건)"
        }), 400

    # 거래 수 그대로면 캐시 반환, 쿨다운 내 재요청도 캐시 반환
    if cached:
        same_data = cached.get("tx_count") == len(txs) and (now - cached["ts"] < _COACH_TTL)
        in_cooldown = (now - cached["ts"]) < _COACH_COOLDOWN
        if same_data or in_cooldown:
            return jsonify({"ok": True, "feedback": cached["text"],
                            "generated_at": cached["iso"], "cached": True})

    if not _has_any_ai_key():
        return jsonify({"error": "AI 분석을 사용할 수 없습니다 (API 키 미설정)"}), 503

    stats_block = _coach_stats_block(txs)

    # 최근 거래 20건만 원본 첨부 (통계가 본체, 원본은 참고)
    lines = []
    for t in list(reversed(txs))[-20:]:
        d = t.timestamp.strftime("%m/%d") if t.timestamp else "?"
        pnl  = f" 실현손익 {round(t.realized_pnl_krw or 0):+,}원" if t.type == "sell" else ""
        note = f' 메모:"{t.note}"' if t.note else ""
        lines.append(
            f"{d} {'매도' if t.type == 'sell' else '매수'} {t.name}({t.ticker}) "
            f"{t.quantity}주 @{t.price:,g} {t.currency}{pnl}{note}"
        )

    system_msg = (
        "너는 모의투자 사용자의 매매 기록을 분석하는 한국어 투자 코치다. "
        "투자 권유나 종목 추천은 절대 하지 않는다. 매매 '습관과 패턴'에 대해서만 피드백한다.\n"
        "규칙:\n"
        "1. 모든 피드백은 [통계] 블록의 구체적 수치를 반드시 인용한다.\n"
        "2. '모니터링이 필요합니다', '주의가 필요합니다', '도움이 될 수 있습니다', "
        "'영향을 미치는 요인을 분석할 필요가 있습니다' 같은 모호한 마무리는 금지. "
        "각 항목은 사용자가 다음 매매에서 시도할 수 있는 구체적 행동 하나로 끝낸다.\n"
        "3. 통계에서 손익에 가장 크게 기여한/깎은 패턴부터 우선 다룬다. "
        "단순 사실 나열(거래가 많았다 등)만으로 한 항목을 쓰지 않는다.\n"
        "4. 출력: 피드백 2~4개, 각 줄 '- '로 시작하는 목록만. 항목당 1~2문장, 존댓말. "
        "마크다운 강조(**) 금지.\n"
        "5. 한국어로만 작성 (종목명·티커는 영문 허용). "
        "러시아어·중국어·일본어 등 다른 언어 문자 절대 금지."
    )
    user_msg = stats_block + "\n\n[최근 거래 20건]\n" + "\n".join(lines)

    text = _ai_chat(system_msg, user_msg,
                    max_tokens=600, temperature=0.5, label="coach")
    if not text:
        return jsonify({"error": "AI 분석 생성에 실패했습니다. 잠시 후 다시 시도해주세요."}), 502

    # 다국어 모델이 흘리는 외국어 토큰(러시아어 등) 제거 — 한글/영문/숫자/문장부호만 허용
    text = _COACH_FOREIGN_RE.sub("", text)
    text = re.sub(r"  +", " ", text).strip()

    iso = datetime.utcnow().isoformat() + "Z"
    _COACH_CACHE[user.id] = {"text": text, "ts": now, "iso": iso, "tx_count": len(txs)}
    return jsonify({"ok": True, "feedback": text, "generated_at": iso, "cached": False})


# ── AI DCF 해설 ────────────────────────────────────────────
# 숫자는 valuation.py 가 결정적으로 계산. AI는 '해석'만 한다.


@app.route("/api/dcf/comment")
def dcf_comment():
    """밸류에이션 AI 해설. 이제 종목 인사이트 통합 호출(/api/analyze/extra)이 만들어 캐시에 둔 것을 돌려준다.
    (예전처럼 여기서 따로 AI 를 부르지 않는다 → 종목당 호출 1회 절약)"""
    ticker = (request.args.get("ticker") or "").strip().upper()
    if not ticker:
        return jsonify({"error": "ticker 필요"}), 400
    hit = ai_cache.get(f"daily_insight:{ticker}")
    text = (hit[0] or {}).get("valuation_comment") if hit else None
    if not text:
        return jsonify({"error": "아직 해설이 없습니다"}), 404
    return jsonify({"ok": True, "comment": text, "cached": True, "val_num_verified": (hit[0] or {}).get("val_num_verified")})


# ── AI 포트폴리오 점검 ──────────────────────────────────────
_REVIEW_CACHE = {}             # (user_id, mode) -> {"text", "ts", "iso"}
_REVIEW_COOLDOWN = 10 * 60     # 10분


@app.route("/api/portfolio/review", methods=["GET", "POST"])
@login_required
def portfolio_review():
    """포트폴리오 점검: 비중·집중도·통화 편중·손익 분포를 계산해 AI 의견 생성.
    mode=paper(모의투자) | real(실제 포트폴리오)
    GET: 캐시만 반환 (없으면 204). POST: 새 점검 생성 (10분 쿨다운).
    """
    if request.method == "GET":
        mode = (request.args.get("mode") or "paper").strip()
    else:
        mode = ((request.get_json(silent=True) or {}).get("mode") or "paper").strip()
    if mode not in ("paper", "real"):
        return jsonify({"error": "mode는 paper 또는 real이어야 합니다"}), 400

    user = current_user
    key = (user.id, mode)
    cached = _REVIEW_CACHE.get(key)
    now = time.time()

    if request.method == "GET":
        if cached and (now - cached["ts"] < _REVIEW_COOLDOWN * 6):   # 1시간 표시 유지
            return jsonify({"ok": True, "feedback": cached["text"],
                            "generated_at": cached["iso"], "cached": True})
        return ("", 204)

    if cached and (now - cached["ts"] < _REVIEW_COOLDOWN):
        return jsonify({"ok": True, "feedback": cached["text"],
                        "generated_at": cached["iso"], "cached": True})

    Model = PaperHolding if mode == "paper" else Holding
    holdings = Model.query.filter_by(user_id=user.id).all()
    if len(holdings) < 2:
        return jsonify({"error": "보유 종목이 2개 이상일 때 점검할 수 있어요 "
                                 f"(현재 {len(holdings)}개)"}), 400

    if not _has_any_ai_key():
        return jsonify({"error": "AI 분석을 사용할 수 없습니다 (API 키 미설정)"}), 503

    # 현재가 + 평가액 계산
    fx = _get_usd_krw_rate()
    tickers = list({h.ticker for h in holdings})
    prices = _fetch_current_prices(tickers)

    rows = []
    for h in holdings:
        cp = prices.get(h.ticker) or h.purchase_price
        cur = h.currency or "USD"
        value_krw = cp * h.quantity * _paper_rate(cur, fx)
        pnl_pct = ((cp - h.purchase_price) / h.purchase_price * 100) if h.purchase_price else 0
        rows.append({"name": h.name, "ticker": h.ticker, "currency": cur,
                     "value": value_krw, "pnl_pct": pnl_pct})

    pos_total = sum(r["value"] for r in rows) or 1
    cash = (user.cash_balance or 0) if mode == "paper" else None
    grand = pos_total + (cash or 0)
    rows.sort(key=lambda r: -r["value"])

    krw_w = sum(r["value"] for r in rows if r["currency"] == "KRW") / pos_total * 100
    top1_w = rows[0]["value"] / pos_total * 100
    top3_w = sum(r["value"] for r in rows[:3]) / pos_total * 100

    lines = [f"[포트폴리오] ({'모의투자' if mode == 'paper' else '실제 보유'}, "
             f"종목 {len(rows)}개, 주식 평가액 {round(pos_total):,}원)"]
    if cash is not None:
        lines.append(f"- 현금 {round(cash):,}원 (총자산의 {cash/grand*100:.1f}%)")
    lines.append(f"- 집중도: 1위 종목 {top1_w:.1f}%, 상위 3종목 {top3_w:.1f}% (주식 내 비중)")
    lines.append(f"- 통화: 한국주식 {krw_w:.1f}% / 미국주식 {100-krw_w:.1f}%")
    lines.append("- 종목별 (비중은 주식 내, 수익률은 평가손익):")
    for r in rows:
        lines.append(f"  · {r['name']}({r['ticker']}) {r['value']/pos_total*100:.1f}% "
                     f"수익률 {r['pnl_pct']:+.1f}%")

    system_msg = (
        "너는 개인 포트폴리오 점검 코치다. 새 종목 매수 추천은 절대 하지 않는다. "
        "대신 '현재 보유 중인 종목'에 한해 비중 확대/축소/유지 의견은 수치 근거와 함께 제시할 수 있다.\n"
        "점검 관점: 1) 특정 종목 집중도 2) 한/미 통화 편중 3) 현금 비중(있는 경우) "
        "4) 손익 분포 (큰 손실 종목 방치, 수익 종목 비중 등).\n"
        "규칙:\n"
        "1. 모든 의견은 [포트폴리오] 블록의 구체적 수치를 인용한다.\n"
        "2. '모니터링 필요', '주의가 필요' 같은 모호한 마무리 금지. "
        "각 항목은 구체적이고 실행 가능한 의견으로 끝낸다.\n"
        "3. 출력: 2~4개 항목, 각 줄 '- '로 시작하는 목록만. 항목당 1~2문장, 존댓말. "
        "마크다운 강조(**) 금지.\n"
        "4. 한국어로만 작성 (종목명·티커는 영문 허용). "
        "러시아어·중국어·일본어 등 다른 언어 문자 절대 금지."
    )

    text = _ai_chat(system_msg, "\n".join(lines),
                    max_tokens=600, temperature=0.4, label="review")
    if not text:
        return jsonify({"error": "AI 점검 생성에 실패했습니다. 잠시 후 다시 시도해주세요."}), 502

    text = _COACH_FOREIGN_RE.sub("", text)
    text = re.sub(r"  +", " ", text).strip()

    iso = datetime.utcnow().isoformat() + "Z"
    _REVIEW_CACHE[key] = {"text": text, "ts": now, "iso": iso}
    return jsonify({"ok": True, "feedback": text, "generated_at": iso, "cached": False})


@app.route("/api/trading/history")
@login_required
def trading_history():
    """자산 변화 차트 데이터.
    Query: days=7|30|90|365|all (default 30)
    Returns: { snapshots, benchmarks: {kospi, sp500}, initial_capital_krw }
    """
    from datetime import date, timedelta
    days_param = (request.args.get("days") or "30").strip().lower()
    if days_param == "all":
        cutoff = None
    else:
        try:
            n = int(days_param)
        except Exception:
            n = 30
        cutoff = date.today() - timedelta(days=n)

    user = current_user
    q = AssetSnapshot.query.filter_by(user_id=user.id)
    if cutoff:
        q = q.filter(AssetSnapshot.date >= cutoff)
    snaps = q.order_by(AssetSnapshot.date.asc()).all()

    initial = user.initial_capital or INITIAL_CAPITAL_KRW

    snap_series = []
    for s in snaps:
        snap_series.append({
            "date":             s.date.isoformat() if s.date else None,
            "total_assets_krw": round(s.total_assets_krw),
            "return_pct":       round((s.total_assets_krw / initial - 1) * 100, 3) if initial > 0 else 0,
        })

    # 벤치마크 시작일 = 사용자 첫 스냅샷일 (없으면 오늘)
    start_date_str = snap_series[0]["date"] if snap_series else date.today().isoformat()

    lookback = 400 if days_param == "all" else max(int(days_param) if days_param.isdigit() else 30, 30) + 30

    kospi_hist = _fetch_benchmark_history("^KS11", lookback_days=lookback)
    sp500_hist = _fetch_benchmark_history("^GSPC", lookback_days=lookback)

    snap_dates = [s["date"] for s in snap_series if s["date"]]
    return jsonify({
        "snapshots":           snap_series,
        "initial_capital_krw": round(initial),
        "benchmarks": {
            "kospi": _ffill_benchmark(_normalize_benchmark(kospi_hist, start_date_str), snap_dates),
            "sp500": _ffill_benchmark(_normalize_benchmark(sp500_hist, start_date_str), snap_dates),
        },
        "start_date": start_date_str,
    })


@app.route("/api/me/badges")
@login_required
def my_badges():
    """획득한 배지 목록 + 전체 배지 정의."""
    from services.badges import BADGES, badge_public_dict
    earned = {b.badge_key: b.earned_at for b in UserBadge.query.filter_by(user_id=current_user.id).all()}
    all_badges = []
    for b in BADGES:
        pub = badge_public_dict(b)
        pub["earned"]    = b["key"] in earned
        pub["earned_at"] = earned[b["key"]].isoformat() if pub["earned"] else None
        all_badges.append(pub)
    return jsonify({
        "badges":      all_badges,
        "earned_count": len(earned),
        "total_count":  len(BADGES),
    })


@app.route("/api/me/nickname", methods=["GET", "POST"])
@login_required
def my_nickname():
    """닉네임 조회/설정.
    POST body: { "nickname": "..." } — 2~20자, 한글/영문/숫자/_ 만
    """
    if request.method == "GET":
        return jsonify({"nickname": current_user.nickname})

    import re
    data = request.get_json() or {}
    nick = (data.get("nickname") or "").strip()
    if not nick:
        return jsonify({"error": "닉네임을 입력해주세요"}), 400
    if len(nick) < 2 or len(nick) > 20:
        return jsonify({"error": "닉네임은 2~20자여야 합니다"}), 400
    if not re.fullmatch(r"[가-힣a-zA-Z0-9_]+", nick):
        return jsonify({"error": "한글, 영문, 숫자, 언더스코어만 사용 가능합니다"}), 400

    # 중복 확인 (자기 자신 제외)
    existing = User.query.filter(User.nickname == nick, User.id != current_user.id).first()
    if existing:
        return jsonify({"error": "이미 사용 중인 닉네임입니다"}), 400

    current_user.nickname = nick
    db.session.commit()
    return jsonify({"ok": True, "nickname": nick})


# ── 랭킹 실시간 평가 (본인 접속과 무관하게 전 참가자 수익률 갱신) ──
_RT_TOTAL_CACHE = {"ts": 0.0, "data": {}}   # {user_id: total_assets_krw}
_RT_TOTAL_TTL = 90                          # 90초 — 시세 일괄 조회 부하 완화

def _realtime_total_map(users):
    """랭킹 후보 유저들의 현재 총자산(KRW) 맵을 실시간 계산.
    모든 보유종목을 모아 고유 티커만 일괄 시세 조회 → 유저별 (현금 + 평가금액).
    90초 캐시 (누가 랭킹을 열든 그 시점 최신가로 전원 재평가)."""
    now = time.time()
    if _RT_TOTAL_CACHE["data"] and (now - _RT_TOTAL_CACHE["ts"]) < _RT_TOTAL_TTL:
        return _RT_TOTAL_CACHE["data"]

    fx = _get_usd_krw_rate()
    user_ids = [u.id for u in users]
    holdings = PaperHolding.query.filter(PaperHolding.user_id.in_(user_ids)).all() if user_ids else []

    # 고유 티커만 묶음 시세 조회 (dashboard와 동일)
    tickers = list({h.ticker for h in holdings})
    prices = {}
    if tickers:
        prices = _fetch_current_prices(tickers)

    pos_value = {}
    holders = set()
    for h in holdings:
        holders.add(h.user_id)
        cp = prices.get(h.ticker) or 0
        val_native = cp * h.quantity
        val_krw = val_native * _paper_rate(h.currency or "USD", fx)
        pos_value[h.user_id] = pos_value.get(h.user_id, 0.0) + val_krw

    out = {}
    for u in users:
        cash = u.cash_balance if u.cash_balance is not None else INITIAL_CAPITAL_KRW
        out[u.id] = {
            "total":        cash + pos_value.get(u.id, 0.0),
            "has_holdings": u.id in holders,
        }

    _RT_TOTAL_CACHE["ts"] = now
    _RT_TOTAL_CACHE["data"] = out
    return out


@app.route("/api/leaderboard")
def leaderboard():
    """전체 랭킹.
    Query: metric=total|7d|30d (default total), limit=50
    Returns: [{rank, nickname, profile_image, return_pct, total_assets_krw, is_me}]
    수익률은 실시간 평가 — 각 참가자의 보유종목을 현재가로 재계산하므로
    본인 로그인 여부와 무관하게 항상 최신.
    """
    from datetime import date, timedelta
    metric = (request.args.get("metric") or "total").lower()
    limit  = min(int(request.args.get("limit", 50)), 100)
    if metric not in ("total", "7d", "30d"):
        metric = "total"
    include_bots = (request.args.get("bots", "1") != "0")     # AI 봇 포함(기본) / 유저만

    # 닉네임 설정 + 공개 유저만
    users = User.query.filter(
        User.nickname.isnot(None),
        User.is_public.is_(True),
    ).all()

    # 전 참가자 현재 총자산 실시간 평가 (본인 접속과 무관하게 갱신)
    totals = _realtime_total_map(users)

    rows = []
    for u in users:
        info = totals.get(u.id)
        if not info:
            continue
        cur_total = info["total"]
        initial = u.initial_capital or INITIAL_CAPITAL_KRW
        is_bot = (u.provider == "bot")
        if is_bot and not include_bots:
            continue
        if is_bot and u.provider_id in bot_engine.RETIRED_KEYS:      # 은퇴한 봇 계좌는 랭킹에서 뺀다
            continue
        # 보유 종목 없고 초기금(1억) 그대로면 = 사실상 미참여 → 랭킹 제외 (AI 봇은 첫 거래 전에도 표시)
        if not is_bot and not info["has_holdings"] and abs(cur_total - initial) < 1:
            continue
        if metric == "total":
            ret_pct = (cur_total / initial - 1) * 100 if initial > 0 else 0
            total_krw = cur_total
        else:
            # 시작점은 과거 스냅샷, 끝점은 실시간 총자산 (끝점은 본인 접속 무관 갱신)
            days = 7 if metric == "7d" else 30
            cutoff = date.today() - timedelta(days=days)
            start_snap = AssetSnapshot.query.filter(
                AssetSnapshot.user_id == u.id,
                AssetSnapshot.date >= cutoff,
            ).order_by(AssetSnapshot.date.asc()).first()
            if not start_snap and is_bot:
                start_snap = type("S", (), {"total_assets_krw": initial})()   # 봇은 스냅샷이 쌓이기 전이면 시작 자본 기준
            if not start_snap:
                continue
            start_v = start_snap.total_assets_krw
            end_v   = cur_total
            if start_v <= 0:
                continue
            ret_pct = (end_v / start_v - 1) * 100
            total_krw = end_v
        # 방어: 비현실적/손상 데이터 제외 (모의투자는 1억 시작 → +100000%(1000배) 초과는 쓰레기)
        import math
        if ret_pct is None or math.isnan(ret_pct) or math.isinf(ret_pct):
            continue
        if ret_pct > 100000 or total_krw > 1e13:   # 100조원 초과 = 손상 데이터
            app.logger.warning(f"[leaderboard] 비정상 데이터 제외: user={u.id} ret={ret_pct}")
            continue
        rows.append({
            "user_id":          u.id,
            "nickname":         u.nickname,
            "profile_image":    u.profile_image,
            "return_pct":       round(ret_pct, 2),
            "total_assets_krw": round(total_krw),
            "reset_count":      u.reset_count or 0,
            "is_bot":           is_bot,
            "bot_key":          rule_launch.slug(u.provider_id) if is_bot else None,
        })

    # 정렬 + 랭크 부여
    rows.sort(key=lambda r: r["return_pct"], reverse=True)
    for i, r in enumerate(rows):
        r["rank"] = i + 1
        r["is_me"] = (current_user.is_authenticated and r["user_id"] == current_user.id)
        # 다른 사람의 user_id는 노출 안함 (is_me만 필요)
        if not r["is_me"]:
            r.pop("user_id", None)

    return jsonify({
        "metric": metric,
        "ranks":  rows[:limit],
        "total_participants": len(rows),
        "include_bots": include_bots,
    })


@app.route("/leaderboard")
def leaderboard_page():
    """랭킹은 모의투자 5번째 탭으로 흡수 — 옛 북마크 · 외부 링크 호환 (비로그인도 랭킹 탭은 볼 수 있음)."""
    return redirect("/trading?tab=ranking", code=302)


@app.route("/api/trading/reset", methods=["POST"])
@login_required
def trading_reset():
    """모의투자 초기화: 현금 1억으로, 모의 보유종목·거래내역 삭제.
    (실제 포트폴리오 Holding은 건드리지 않음)
    """
    user = current_user
    PaperHolding.query.filter_by(user_id=user.id).delete()
    Transaction.query.filter_by(user_id=user.id).delete()
    AssetSnapshot.query.filter_by(user_id=user.id).delete()
    UserBadge.query.filter_by(user_id=user.id).delete()
    user.cash_balance    = INITIAL_CAPITAL_KRW
    user.initial_capital = INITIAL_CAPITAL_KRW
    user.reset_count     = (user.reset_count or 0) + 1
    db.session.commit()
    return jsonify({"ok": True, "cash_balance": INITIAL_CAPITAL_KRW, "reset_count": user.reset_count})


def _is_toss_owner() -> bool:
    """TOSS_OWNER_EMAIL / TOSS_OWNER_USER_IDS 기준 소유자 여부.
    소유자 목록이 비어 있으면 로컬 개발 환경에서만 허용 (운영에선 차단)."""
    owner_emails = {e.strip() for e in os.environ.get("TOSS_OWNER_EMAIL", "").lower().split(",") if e.strip()}
    owner_ids    = {i.strip() for i in os.environ.get("TOSS_OWNER_USER_IDS", "").split(",") if i.strip()}
    if not (owner_emails or owner_ids):
        return not IS_PRODUCTION      # 소유자 미지정: 로컬 개발에서만 허용
    if not current_user.is_authenticated:
        return False
    my_email = (current_user.email or "").strip().lower()
    return bool(my_email and my_email in owner_emails) or (str(current_user.id) in owner_ids)


@app.route("/api/debug/ai")
def debug_ai():
    """AI 진단: 키 설정 여부(값은 숨김), 선택된 모델, 최근 오류. 소유자 전용 (외부인에겐 404).
    ?refresh=1 이면 모델 목록을 다시 조회한다."""
    if not _is_toss_owner():
        return jsonify({"error": "Not Found"}), 404
    if request.args.get("refresh") == "1":
        _AI_MODEL_CACHE.clear()
    out = {}
    for provider, env in (("gemini", "GEMINI_API_KEY"), ("groq", "GROQ_API_KEY")):
        key = os.environ.get(env, "").strip()
        info = {"key_set": bool(key)}
        if key:
            info["models"] = _ai_models(provider, key)
            if provider == "gemini":
                info["models_smart"] = _ai_models(provider, key, "smart")
            hit = _AI_MODEL_CACHE.get(provider)
            info["source"] = hit[2] if hit else ("env" if os.environ.get(provider.upper() + "_MODELS") else None)
        err = _AI_LAST_ERROR.get(provider)
        if err:
            info["last_error"] = {"at": datetime.utcfromtimestamp(err[0]).isoformat() + "Z", "message": err[1]}
        out[provider] = info
    # 운영 설정 점검: 값은 절대 내보내지 않고 "설정됨(True)/미설정(False)"만 (SSH 없이 .env 확인용)
    def _has(name):
        return bool(os.environ.get(name, "").strip())
    out["config"] = {
        "is_production": IS_PRODUCTION,
        "set": {name: _has(name) for name in (
            "FLASK_SECRET_KEY", "TOSS_OWNER_EMAIL", "TOSS_OWNER_USER_IDS", "DATABASE_URL", "BASE_URL",
            "GOOGLE_CLIENT_ID", "KAKAO_REST_API_KEY", "TOSS_CLIENT_ID", "DART_API_KEY", "AI_BACKUP_API_KEY")},
        "warnings": [w for w, bad in (
            ("FLASK_SECRET_KEY 미설정: 재시작·배포 때마다 모든 사용자 로그인이 풀립니다",
             IS_PRODUCTION and not _has("FLASK_SECRET_KEY")),
            ("AI 키가 하나도 없음: AI 해설·번역·AI 봇 평가가 동작하지 않습니다",
             not _has_any_ai_key()),
        ) if bad],
        "bot": {"scheduler": os.environ.get("BOT_SCHEDULER", "1") != "0", "ai_daily_budget": bot_engine.ai_budget_limit()},
        "push": {"enabled": webpush.status()[0], "reason": webpush.status()[1],
                 "vapid_subject_set": _has("VAPID_SUBJECT"), "devices": PushSubscription.query.count()},
    }
    test = request.args.get("test") == "1"
    if test:
        out["test_reply"] = _ai_chat("짧게 답하세요.", "한국어로 '정상'이라고만 답하세요.", max_tokens=20, label="debug")
    # 국내 공매도(KRX) 일괄 자료 상태: 종목 수 · 기준일 · 다음 갱신 · 마지막 오류(HTTP 코드·차단 응답)
    out["kr_short"] = kr_short.status()
    try:
        out["theme_news"] = theme_news.status()        # 테마 뉴스 레이더: 소스 · 백오프 · 최근 오류
        out["premarket_news"] = premarket_news.status()
    except Exception as e:
        out["theme_news"] = {"error": str(e)[:200]}
    return jsonify(out)


@app.route("/api/debug/toss")
def debug_toss():
    """토스 API 진단: 서버 egress IP + 토큰 발급 성공 여부.
    배포 환경의 outbound IP를 토스 콘솔 허용목록에 등록할 때 사용.
    소유자 전용 — 외부인에게는 존재하지 않는 경로처럼 404.
    """
    if not _is_toss_owner():
        return jsonify({"error": "Not Found"}), 404
    if request.args.get("night"):                           # 미국 주간거래 체결 · 1분봉 · 장 운영 시간을 토스가 주는지
        return jsonify(toss_api.night_check() if toss_api.is_enabled() else {"toss_enabled": False})
    out = {"toss_enabled": toss_api.is_enabled()}
    # 1) 서버 직접 egress IP (프록시 미사용 시 토스가 보는 IP)
    try:
        out["egress_ip"] = requests.get("https://api.ipify.org", timeout=5).text
    except Exception as e:
        out["egress_ip"] = None
        out["egress_ip_error"] = str(e)
    # 1-b) 프록시 설정 시: 프록시 경유 egress IP (이게 토스 콘솔에 등록할 고정 IP)
    _px = os.environ.get("TOSS_PROXY_URL", "").strip()
    out["toss_proxy_set"] = bool(_px)
    if _px:
        try:
            out["proxy_egress_ip"] = requests.get(
                "https://api.ipify.org", timeout=8,
                proxies={"http": _px, "https": _px},
            ).text
        except Exception as e:
            out["proxy_egress_ip"] = None
            out["proxy_egress_ip_error"] = str(e)
    # 2) 토스 토큰 발급 테스트 (성공 = IP 등록됨)
    try:
        tok = toss_api._get_token()
        out["toss_token_ok"] = bool(tok)
    except Exception as e:
        out["toss_token_ok"] = False
        out["toss_token_error"] = str(e)
    # 3) 환율 한 번 호출해보기 (실데이터 확인)
    try:
        out["toss_fx_usdkrw"] = toss_api.get_exchange_rate("USD", "KRW")
    except Exception:
        out["toss_fx_usdkrw"] = None
    out["price_cache"] = toss_api.price_cache_stats()       # 공용 실시간 시세 캐시 (적중·호출·크기)
    out["sector_live"] = sector_live.status()               # 홈 섹터맵 1분 시세 (마지막 시각 · 쉬는 이유)
    return jsonify(out)

# ── AI 매매 신호 봇 (Step 1: 신호 생성 파이프라인, Step 2: 관심종목·구독·알림) ──────────
import bots.bot_engine as bot_engine
import bots.bot_trader as bot_trader
import services.notifier as notifier

import services.webpush as webpush
webpush.init({"app": app, "db": db, "PushSubscription": PushSubscription})
notifier.init({
    "app": app, "db": db, "Notification": Notification, "UserSignalSubscription": UserSignalSubscription,
    "WatchlistItem": WatchlistItem, "Holding": Holding, "PaperHolding": PaperHolding, "BotStrategy": BotStrategy,
    "webpush": webpush,
})

bot_engine.init({
    "app": app, "db": db, "ai_cache": ai_cache, "STOCK_DB": STOCK_DB,
    "BotStrategy": BotStrategy, "AiStockAssessment": AiStockAssessment, "AiSignal": AiSignal, "AiCache": AiCache,
    "Transaction": Transaction,       # sa-v210 B3 비중 조절 부분 매도 거래 기록
    "BotPosition": BotPosition,       # sa-v195: 초단기 모멘텀 계좌 미체결 신호 취소 · 슬롯 카운트 (bot_scalp 가 bot_engine.D 를 씀)
    "ai_json": _ai_json, "last_model": lambda: getattr(_AI_LAST_MODEL, "v", None),
    "compute_dcf": compute_dcf, "get_financials": _get_financials, "get_risk_free_rate": _get_risk_free_rate,
    "fetch_upcoming_events": fetch_upcoming_events, "fetch_kr_news": fetch_kr_news, "fetch_news": fetch_news,
    "earnings": earnings_mod.get_earnings,                       # 한국 종목 실적일 (6시간 캐시, 8단계)
    "earnings_peek": earnings_mod.peek,                          # 실적 블랙아웃 폴백: 메모리 캐시만 (Phase 2)
    "recent_disclosures": lambda t: disclosures.recent_for_prompt(t, days=14, limit=4),   # AI 프롬프트 공시·내부자 (DB 만)
    "macro_ctx": lambda m, force_refresh=False: bot_macro_context(m, force_refresh=force_refresh),   # 매크로 국면 + 선행지표 (배치당 1회, 8단계 · 배치는 강제 갱신)
    "index_trend": lambda m: _index_trend(m),
    "theme_line": lambda t: theme_news.prompt_line(t),    # 소속 테마 뉴스 평소 2.5배↑ 급증이면 AI 검증 프롬프트 1줄 (DB 캐시만)     # 📈 중장기 추세 시장 필터: 대표 지수 종가 > MA20 (이미 조회된 캐시만)
    # 주도 섹터 Top 2 · 강세장 Risk-Off 완화 (market_regime — 스냅샷 DB · 이미 조회된 지수/VIX 캐시만, 외부 호출 0)
    "leading": lambda m, force=False: market_regime.get_leading(m, force=force),
    "leading_themes": lambda m, force=False: market_regime.get_leading_themes(m, force=force),   # 세부 강세 테마 Top 2 (+4, 섹터와 max)
    "bull": lambda m, vix=None: market_regime.get_bull(m, vix=vix),
    "notify": notifier.dispatch,
    "sync": bot_trader.sync, "snapshot": bot_trader.snapshot_all, "day_change": bot_trader.day_change_pct,
})
bot_trader.init({
    "app": app, "db": db, "User": User, "PaperHolding": PaperHolding, "AssetSnapshot": AssetSnapshot,
    "BotStrategy": BotStrategy, "AiSignal": AiSignal, "BotPosition": BotPosition,
    "paper_buy": paper_buy, "paper_sell": paper_sell, "fx": _get_usd_krw_rate, "price": _fetch_current_price,
    "save_snapshot": _save_today_snapshot,
    # 포트폴리오 리스크 가드(Phase 1) 국면: 시장 폭 추세(DB) · 홈 시황 매크로 국면 캐시 — 네트워크 호출 없음
    "breadth": lambda m: market_breadth.trend(m),
    "macro_cached": lambda m: ((_MARKET_OVERVIEW_CACHE.get("data") or {}).get("macro") or {}).get("regime_kr" if m == "KR" else "regime"),
    "bull": lambda m: market_regime.get_bull(m),          # 강세장 완화 → 방어 국면 현금 버퍼 -10%p
})
# 실험실 규칙 봇의 바깥 연결(순위 계좌 · 보유 배지 · 알림). 전환을 마쳤으면 옛 봇을 은퇴 목록에 넣고 시작
import bots.rule_launch as rule_launch
rule_launch.init(AiCache=AiCache, User=User, PaperHolding=PaperHolding, Sub=UserSignalSubscription, engine=bot_engine, trader=bot_trader, notifier=notifier)
with app.app_context():
    try:
        rule_launch.boot()
        bot_engine.seed_strategies()
        bot_trader.ensure_accounts()          # 전략마다 1억 원 봇 계좌
        # v2 PR 2: ⚡ 초단기 모멘텀(intraday_scalp) 표시명 동기화 + 1억 1회 리셋 (ai_cache bot_v2_reset_intraday_scalp 로 멱등)
        import bots.bot_scalp as _bot_scalp
        _bot_scalp.sync_name({"db": db, "BotStrategy": BotStrategy})
        _rs = _bot_scalp.reset_v2({"db": db, "User": User, "BotStrategy": BotStrategy, "AiSignal": AiSignal,
                                   "BotPosition": BotPosition, "PaperHolding": PaperHolding, "Transaction": Transaction,
                                   "AssetSnapshot": AssetSnapshot, "AiCache": AiCache, "Notification": Notification,
                                   "ai_cache": ai_cache},
                                  params=next(s_["params"] for s_ in bot_engine.DEFAULT_STRATEGIES if s_["key"] == _bot_scalp.KEY))
        if _rs == "done":
            app.logger.warning("[BOT] 초단기 모멘텀 v2 전환: 계좌 1억 원 리셋 완료 (1회)")
        # sa-v195: 초단기 모멘텀 시장별 4 × 12.5% — 전략 max_weight 0.125 + 계좌 미체결 ACTIVE 잔여 신호 취소
        # (ai_cache bot_v2_scalp_slot125_fix 로 1회, 보유 포지션 · 현금 무변경)
        try:
            _fx125 = _bot_scalp.fix_slot_125({"db": db, "BotStrategy": BotStrategy, "AiSignal": AiSignal,
                                               "BotPosition": BotPosition, "AiCache": AiCache})
            if _fx125["status"] == "done":
                app.logger.warning(f"[BOT] 초단기 모멘텀 슬롯 12.5% 전환 · 미체결 신호 취소 {_fx125['cancelled']}")
        except Exception as _e125:
            db.session.rollback()
            app.logger.warning(f"[BOT] 초단기 모멘텀 슬롯 정리 실패: {_e125}")
        # sa-v196: 구 25% 슬롯으로 들어간 열린 포지션만 수량 절반 매도 → 현금 확보 (ai_cache bot_v2_scalp_rebalance_half_125 로 1회,
        # 포지션 OPEN · 신호 ACTIVE 유지, 다른 봇 무변경)
        try:
            _rb = _bot_scalp.rebalance_half_125({"db": db, "User": User, "BotPosition": BotPosition,
                                                 "PaperHolding": PaperHolding, "AiSignal": AiSignal,
                                                 "Transaction": Transaction, "AiCache": AiCache,
                                                 "AssetSnapshot": AssetSnapshot}, fx_fn=_get_usd_krw_rate)
            if _rb["status"] == "done":
                app.logger.warning(f"[BOT] 초단기 모멘텀 25%→12.5% 절반 리밸런싱 {_rb['trimmed']}")
        except Exception as _erb:
            db.session.rollback()
            app.logger.warning(f"[BOT] 초단기 모멘텀 절반 리밸런싱 실패: {_erb}")
        # v2 PR 3: 나머지 4개 봇(B2 주도주 · B5 코어-위성 · B4 공격형(AI) · B4 기준선) 이름·규칙 동기화 + 1억 1회 리셋
        # (ai_cache bot_v2_reset_pr3_4bots 로 멱등, 초단기 모멘텀 · 은퇴 전략은 건드리지 않음)
        _r3 = bot_engine.reset_v2_pr3({"db": db, "User": User, "BotStrategy": BotStrategy, "AiSignal": AiSignal,
                                       "BotPosition": BotPosition, "PaperHolding": PaperHolding, "Transaction": Transaction,
                                       "AssetSnapshot": AssetSnapshot, "AiCache": AiCache, "Notification": Notification,
                                       "ai_cache": ai_cache})
        if _r3 == "done":
            app.logger.warning("[BOT] v2 PR 3: 4개 봇 규칙 교체 · 계좌 1억 원 리셋 완료 (1회)")
        # sa-v210 B3: 공격형 모멘텀 (AI) · 기준선 정량 params 를 한 · 미 분리 B3(10% × 시장별 5슬롯)로 1회 동기화 (리셋 없음)
        try:
            if bot_engine.sync_b3_params({"db": db, "AiCache": AiCache, "BotStrategy": BotStrategy}) == "done":
                app.logger.warning("[BOT] B3 전환: 공격형 모멘텀 · 기준선 정량 params 동기화 (1회)")
        except Exception as _eb3:
            db.session.rollback()
            app.logger.warning(f"[BOT] B3 params 동기화 실패: {_eb3}")
    except Exception as e:
        db.session.rollback()
        app.logger.warning(f"[BOT] 전략·계좌 초기화 실패: {e}")
bot_engine.D["paper_exit"] = paper_auto_exits           # 장중 5분 체크 → 모의투자 목표가·손절가 자동 청산
# 액면분할 자동 반영 (모의·봇·신호·실제 포트폴리오). 봇 장 마감 배치 시작 · 장중 급락 방어에서 부른다
import market.splits as splits
splits.init({
    "app": app, "db": db, "AppliedStockSplit": AppliedStockSplit, "PaperHolding": PaperHolding, "Holding": Holding,
    "Transaction": Transaction, "User": User, "BotPosition": BotPosition, "AiSignal": AiSignal,
    "DropHoldState": DropHoldState,           # 급락 손절 보류 상태 (재시작에도 유지)
    "bot_users": bot_trader.bot_users, "price": lambda t: _fetch_current_price(t), "fx": lambda: _get_usd_krw_rate(),
    "notify_user": notifier.notify_user,
})
bot_engine.D["split_market"] = splits.check_market
bot_engine.D["split_guard"] = splits.guard_drop
bot_engine.D["krx_prev"] = krx_ref.cached_prev_today        # 시가 갭 가드 기준가 (캐시만, 네트워크 없음)
bot_engine.D["TrendSetup"] = TrendSetup                        # Phase 3 장중 돌파 후보 (DB 만)
bot_engine.D["trend_map"] = trend_setups.trend_state_map         # 추세 3상태 → AI 봇 3종 선택적 연동 (DB 만)
bot_engine.D["regime"] = trend_setups.regime_of                 # v2 B2 · B5: 지수 종가 > 120일선 (메모리 → ai_cache)
bot_engine.D["rs_map"] = lambda m: trend_setups.rs_map(m)        # v2 B2 · B5 · B4: TrendSetup RS 순위 (DB 1회)
bot_engine.D["ScreenerSnapshot"] = ScreenerSnapshot            # 장중 돌파: 오늘의 주도 섹터 거래량 배수 (DB 만)
bot_engine.D["DisclosureEvent"] = DisclosureEvent            # 초단기 모멘텀 후보: 악재 제외 · 호재 재료 (DB 만)


def _alert_owner(title, body, tag):
    """소유자(TOSS_OWNER_*) 웹 푸시 · 인앱 알림 — 봇 리스크(시세 장애 · MDD 킬 스위치)."""
    for uid in _owner_user_ids():
        try:
            notifier.notify_user(uid, "bot_risk", title, body, "/ai-bots?tab=lab", tag=tag)
        except Exception as e:
            app.logger.warning(f"[BOT] 소유자 알림 실패: {e}")


bot_engine.D["alert_owner"] = lambda t, b, tag: _alert_owner(t, b, tag)
bot_trader.D["alert_owner"] = lambda t, b, tag: _alert_owner(t, b, tag)
bot_trader.D["ai_cache"] = ai_cache
bot_trader.D["AiCache"] = AiCache
# Phase 4: AI ROI 실증 스냅샷 · 주간 손절 오답노트 (AI 호출 0, 새 스레드 없음)
import bots.bot_report as bot_report


def _owner_user_ids():
    """주간 오답노트 알림 받을 소유자 user_id 목록 (TOSS_OWNER_USER_IDS · TOSS_OWNER_EMAIL)."""
    ids = {int(i) for i in os.environ.get("TOSS_OWNER_USER_IDS", "").replace(" ", "").split(",") if i.isdigit()}
    emails = [e.strip().lower() for e in os.environ.get("TOSS_OWNER_EMAIL", "").split(",") if e.strip()]
    if emails:
        ids |= {u.id for u in User.query.filter(db.func.lower(User.email).in_(emails)).all()}
    return sorted(ids)


def _latest_prices(tickers):
    """스크리너 스냅샷의 최근 가격 {ticker: price} (DB 만) — ROI ③ 5거래일이 안 된 갭 보류 종목의 대체 기준."""
    want = sorted({t for t in tickers if t})
    return {r.ticker: r.price for r in ScreenerSnapshot.query.with_entities(ScreenerSnapshot.ticker, ScreenerSnapshot.price)
            .filter(ScreenerSnapshot.ticker.in_(want)).all() if r.price} if want else {}


bot_report.init({"app": app, "db": db, "ai_cache": ai_cache, "AiStockAssessment": AiStockAssessment, "AiSignal": AiSignal,
                 "AiCache": AiCache,
                 "notify_user": notifier.notify_user, "owner_ids": _owner_user_ids, "latest_prices": _latest_prices,
                 # sa-v231 B1 · B4 · B5: 읽기 전용 의존성 (동결 봇 파일은 수정 없이 값만 읽음). 지수 · 환율 조회는 on_batch 에서만
                 "AssetSnapshot": AssetSnapshot, "BotPosition": BotPosition, "bot_users": bot_trader.bot_users,
                 "fetch_benchmark": _fetch_benchmark_history, "freeze_start_date": bot_engine.FREEZE_START_DATE})
with app.app_context():
    try:   # v2 마무리(sa-v192): PR 3 이전 v1 주간 손절 오답노트 캐시 1회 정리 (ai_cache bot_v2_clean_postmortem 으로 멱등)
        bot_report.clean_v1_postmortem()
    except Exception as e:
        db.session.rollback()
        app.logger.warning(f"[BOTREPORT] v1 오답노트 정리 실패: {e}")


def _on_roi_batch(market, data):
    """봇 장 마감 배치 맨 끝 후처리 (외부 호출은 trend_setups.on_batch(on_features 훅) 가 아니라 여기서만, 단계별 실패 격리):
    ① 한국 시장경보 수집(sa-v232) → ② AI ROI 실증(bot_report) → ③ 한국 시장경보 봇 섀도우 기록(sa-v232 B7) →
    ④ 추세 셋업 전진 검증 지수 초과수익(sa-v230 D1) → ⑤ 종목 상세 종합 판정 전진 정산(sa-v232 S1)."""
    res, err = None, None
    if market == "KR":
        try:
            kr_warnings.refresh(ai_cache)
        except Exception as e:
            db.session.rollback()
            app.logger.warning(f"[KRWARN] 시장경보 수집 실패: {e}")
    old_bots = not rule_launch.launched()     # 옛 봇을 닫은 뒤에는 AI 실증 집계 ② · ③ 만 멈춤
    try:
        res = bot_report.on_batch(market, data) if old_bots else None
    except Exception as e:                    # ROI 실패도 아래 단계는 진행, 끝에서 다시 올려 기존 'ROI 스냅샷 실패' 로그 유지
        db.session.rollback()
        err = e
    if market == "KR" and old_bots:
        try:
            bot_report.record_warning_shadow(market)
        except Exception as e:
            db.session.rollback()
            app.logger.warning(f"[BOTREPORT] 시장경보 섀도우 기록 실패: {e}")
    try:
        trend_setups.update_signal_benchmarks(market)
    except Exception as e:
        db.session.rollback()
        app.logger.warning(f"[TRENDS] {market} 지수 초과수익 갱신 실패: {e}")
    try:
        verdict_forward.settle_batch(market, data, _fetch_benchmark_history, ai_cache)
    except Exception as e:
        db.session.rollback()
        app.logger.warning(f"[verdict_fwd] {market} 정산 실패: {e}")
    if err is not None:
        raise err
    return res


bot_engine.D["roi_batch"] = _on_roi_batch
bot_engine.D["weekly_tick"] = lambda: None if rule_launch.launched() else bot_report.weekly_tick()
bot_engine.D["macro_cached"] = lambda m: ((_MARKET_OVERVIEW_CACHE.get("data") or {}).get("macro") or {}).get("regime_kr" if m == "KR" else "regime")
bot_engine.D["drop_decision"] = splits.drop_decision       # 이중 방어: 분할 의심 보류 · 급락 1회 보류
bot_engine.D["split_evidence"] = splits.history_evidence
# 1회 정리: 2026-12-03 구버전 갭 가드로 대량 기각된 공격형 장중 돌파 SKIPPED_GAP (ai_cache 완료 플래그, 실패해도 시작은 계속)
with app.app_context():
    try:
        import bots.bot_intraday as _bi_cleanup
        _bi_cleanup.cleanup_legacy_gap_skips()
    except Exception as e:
        app.logger.warning(f"[BOT] 구버전 장중 SKIPPED_GAP 정리 건너뜀: {e}")
        try:
            db.session.rollback()
        except Exception:
            pass
# 공시·수주 레이더 (DART · SEC EDGAR). 새 스레드 없이 봇 스케줄러 루프에서 주기적으로 (DART 15분 · SEC 30분)
import market.disclosures as disclosures


def _disc_kr_prices():
    """섹터맵 스냅샷의 한국 종목 현재가 {ticker: price} (메모리 · DB 에 이미 있는 값, 네트워크 없음)."""
    import market.sector_map as _sm
    return {m_["ticker"]: m_["price"] for g_ in ((_sm.get("KR") or {}).get("groups") or [])
            for m_ in (g_.get("members") or []) if m_.get("price")}


def _disc_state_load(key):
    """공시 레이더 작은 상태(집중 매도 판정용 매도 이력 · 매도 백필 끝 표시)를 ai_cache 에서 읽는다 → dict | None."""
    with app.app_context():
        hit = ai_cache.get(key, use_mem=False)
        return hit[0] if hit else None


def _disc_state_save(key, payload, ttl):
    with app.app_context():
        ai_cache.put(key, None, key[:40], payload, None, int(ttl), use_mem=False)
import market.sector_map as _sector_map_for_disc
disclosures.init({
    "app": app, "db": db, "DisclosureEvent": DisclosureEvent, "Holding": Holding, "PaperHolding": PaperHolding,
    "WatchlistItem": WatchlistItem, "StockAlertRule": StockAlertRule,
    "universe": _sector_map_for_disc.universe, "notify": notifier.dispatch_disclosures,
    "kr_prices": lambda: _disc_kr_prices(),                  # 내부자 매수·매도 소액 필터용 (네트워크 없음)
    "state_load": lambda k: _disc_state_load(k), "state_save": lambda k, v, ttl: _disc_state_save(k, v, ttl),
})
with app.app_context():
    disclosures.migrate_8k_contract()

# ── 내 종목 맞춤 알림 (stock_alerts.py): 목표가·손절가·RSI(장중 5분) · 공시·내부자 매수·실적 D-1(30분) ─────────
import services.stock_alerts as stock_alerts
from analysis.advanced import recent_insider_buys as _recent_insider_buys


def _alert_rsi_fetch(tickers, live):
    """RSI(14) — 일봉 3개월 한 번에 받고 마지막 값을 현재가로 (오늘 봉이 없으면 덧붙임). → {ticker: rsi | None}"""
    import yfinance as yf
    from analysis.indicators import rsi_series
    out = {t: None for t in tickers}
    df = yf.download(tickers, period="3mo", interval="1d", group_by="ticker", auto_adjust=False, progress=False, threads=False)
    if df is None or df.empty:
        return out
    for t in tickers:
        try:
            c = (df[t]["Close"] if isinstance(df.columns, pd.MultiIndex) else df["Close"]).dropna()
            if len(c) < 20:
                continue
            px = (live or {}).get(t)
            if px:
                today = datetime.now(market_hours.TZ[market_hours.market_of(t)]).date()
                if c.index[-1].date() >= today:
                    c.iloc[-1] = px
                else:
                    c = pd.concat([c, pd.Series([px], index=[pd.Timestamp(today)])])
            v = rsi_series(c, 14).iloc[-1]
            out[t] = round(float(v), 1) if v == v else None
        except Exception:
            continue
    return out


stock_alerts.init({
    "app": app, "db": db, "StockAlertRule": StockAlertRule, "StockAlertLog": StockAlertLog, "Notification": Notification,
    "DisclosureEvent": DisclosureEvent, "webpush": webpush, "quotes": _live_quotes, "rsi_fetch": _alert_rsi_fetch,
    "insider_buys": lambda t: _recent_insider_buys(yf.Ticker(t), days=stock_alerts.INSIDER_DAYS),
    "earnings_many": lambda ts: earnings_mod.get_many(ts, max_workers=4),
    "radar_receivers": notifier.disclosure_receivers,
})
bot_engine.D["stock_alerts"] = stock_alerts.check_prices          # 장중 5분 (시장별 정규장 · _RUN_LOCK 안)
_ASIA_SLOT = {}                          # 시장 → 마지막으로 확인한 5분 칸


def _asia_exits_tick(now=None):
    """일본 · 홍콩 모의투자 자동 청산 · 가격 알림. 봇 스케줄러의 5분 체크는 한 · 미 장중에만 불리므로 그 시장 시간에 맞춰 5분마다 여기서 한다."""
    for m in market_hours.LUNCH:
        n = market_hours._local(m, now)
        slot = (n.date(), n.hour, n.minute // 5)
        # 시세가 15분 늦으므로 개장 20분 뒤 ~ 마감 20분 뒤에 확인한다 (개장 직후에는 어제 종가가 온다)
        if _ASIA_SLOT.get(m) == slot or not market_hours.is_market_open(m, n - timedelta(minutes=20)):
            continue
        _ASIA_SLOT[m] = slot
        for job in (paper_auto_exits, stock_alerts.check_prices):
            try:
                job(m)
            except Exception as e:
                db.session.rollback()
                app.logger.warning(f"[asia] {m} {job.__name__} 실패: {e}")


def _stock_alert_events():
    try:
        return stock_alerts.check_events()
    finally:
        try:
            _asia_exits_tick()
        finally:
            market_movers.tick()                          # 아레나 루프가 바쁘거나 꺼져 있어도 돌게 두 곳에서 부름 (겹치면 한쪽은 바로 끝)


bot_engine.D["stock_alert_events"] = _stock_alert_events    # 30분 주기 (루프 매 회차 호출, 주기 안 되면 바로 끝)          # 예전 8-K Item 1.01(material_8k) → 수주·계약(contract)
bot_engine.D["disclosures_tick"] = disclosures.tick
bot_engine.start_scheduler()

# ── AI 아레나 모의 증권사 (PR 2) — 원장 · 오픈 API · 승인 대기열. 동결 봇 파일 0줄, yfinance 미사용 ─────────
# 2번 VM 주소 · 공유 비밀은 환경변수만 (ARENA_WORKER_URL · INTERNAL_SHARED_SECRET). 배경 루프는 ARENA_SCHEDULER=1 일 때만.
import models as _arena_models
import services.arena_fx as arena_fx
import services.arena_quotes as arena_quotes
import services.arena_exchange as arena_exchange
import services.arena_api as arena_api
from flask_login import current_user as _arena_cu

_ARENA_MODELS = {n: getattr(_arena_models, n) for n in (
    "ArenaAgent", "ArenaWallet", "ArenaPosition", "ArenaOrder", "ArenaFxLog", "ArenaJournal", "ArenaEquitySnapshot",
    "ArenaLiquidityCache", "ArenaMirrorPosition", "ArenaConfig", "LabOrderFillState",
    "ArenaOAuthClient", "ArenaOAuthCode", "ArenaOAuthToken")}


def _arena_fx_agreed_load():
    with app.app_context():
        row = _ARENA_MODELS["ArenaConfig"].query.get("fx_last_agreed")
        return json.loads(row.value_json) if row and row.value_json else None


def _arena_fx_agreed_save(v):
    try:
        arena_exchange.config_set("fx_last_agreed", v)
    except Exception:
        db.session.rollback()


def _load_kr_etf_names():
    """국내 주요 ETF 정적 사전 data/kr_etf_names.json ({'091160.KS': 'KODEX 반도체'}) — 실패하면 {}."""
    try:
        with open(os.path.join(os.path.dirname(__file__), "data", "kr_etf_names.json"), encoding="utf-8") as f:
            return {str(k).upper(): str(v).strip() for k, v in json.load(f).items() if v and str(v).strip()}
    except Exception as e:
        app.logger.warning(f"[arena] kr_etf_names.json 로드 실패: {e}")
        return {}


_KR_ETF_NAMES = _load_kr_etf_names()
_KR_NAME_MEM = {}                    # code → (name, expires_at epoch) — 성공 30일 · 실패 10분
_KR_NAME_MEM_MAX = 500
_KR_NAME_MEM_LOCK = threading.Lock()
_KR_NAME_OK_TTL = 30 * 86400
_KR_NAME_FAIL_TTL = 600
_KR_CODE6_RE = re.compile(r"[0-9][0-9A-Z]{5}")   # arena_exchange.TICKER_RE["KR"] 와 같은 6자리 KRX 코드 (신규 영숫자 ETF 0080G0 포함)


def _kr_name_mem_put(code, name, ttl):
    with _KR_NAME_MEM_LOCK:
        _KR_NAME_MEM.pop(code, None)
        while len(_KR_NAME_MEM) >= _KR_NAME_MEM_MAX:
            _KR_NAME_MEM.pop(next(iter(_KR_NAME_MEM)))          # 가장 먼저 넣은 것부터
        _KR_NAME_MEM[code] = (name, time.time() + ttl)


def _lookup_kr_name_fallback(ticker):
    """STOCK_DB · ETF 사전에 없는 국내 종목명(6자리 영숫자 KRX 코드) — 메모리 → ai_cache(kr_name:{code}) → 네이버 모바일 basic 의 stockName.
    성공 30일 · 실패/빈값 10분 네거티브 캐시. 예외를 던지지 않는다 (실패면 '')."""
    try:
        code = str(ticker or "").split(".")[0].strip().upper()
        if not _KR_CODE6_RE.fullmatch(code):
            return ""
        now = time.time()
        with _KR_NAME_MEM_LOCK:
            hit = _KR_NAME_MEM.get(code)
        if hit and hit[1] > now:
            return hit[0]
        key = f"kr_name:{code}"
        try:
            cached = ai_cache.get(key, use_mem=False)
        except Exception:
            cached = None
        if cached and isinstance(cached[0], dict):
            nm = str(cached[0].get("name") or "")
            _kr_name_mem_put(code, nm, _KR_NAME_OK_TTL if nm else _KR_NAME_FAIL_TTL)
            return nm
        nm = ""
        try:
            r = requests.get(f"https://m.stock.naver.com/api/stock/{code}/basic",
                             headers={"User-Agent": "Mozilla/5.0"}, timeout=2.5)
            if r.status_code == 200:
                j = r.json()
                nm = str((j or {}).get("stockName") or "").strip() if isinstance(j, dict) else ""
        except Exception as e:
            app.logger.info(f"[arena] 국내 종목명 조회 실패 {code}: {type(e).__name__}")
            nm = ""
        ttl = _KR_NAME_OK_TTL if nm else _KR_NAME_FAIL_TTL
        _kr_name_mem_put(code, nm, ttl)
        try:
            ai_cache.put(key, f"{code}.KS", "kr_name", {"name": nm}, ttl_seconds=ttl, use_mem=False)
        except Exception:
            pass
        return nm
    except Exception:
        return ""


def _arena_name_of(t):
    """아레나 종목 표시명: 국내 = 한글 종목명(STOCK_DB → ETF 사전 → 네이버 폴백 캐시), 미국 = 'NVIDIA (엔비디아)' 표시명 —
    영문명을 모르면 한글명만(us_name_ko.json, 주요 ETF 포함). 국내 ETF 이름이 'KODEX …' 로 나오면 is_kr_etf 판별도 정확해진다.
    미국 ETN 판별은 영문명이 그대로라 영향 없음 (M18 부터 레버리지 · 인버스는 거래 허용)."""
    t = str(t or "")
    if not t:
        return ""
    if t.upper().endswith((".KS", ".KQ")):
        nm = _stock_name(t, "KR")
        if nm and nm != t:
            return nm
        nm = _KR_ETF_NAMES.get(t.upper())
        if nm:
            return nm
        return _lookup_kr_name_fallback(t) or t
    raw = _stock_name(t, "US")
    if raw and raw.upper() != t.upper():
        return us_names.format_display_name(t, raw)
    return us_names.get_ko_name(t) or raw


arena_quotes.init({"worker": arena_quotes.from_env()})
arena_exchange.init({
    "db": db, "models": _ARENA_MODELS, "fx": arena_fx, "quotes": arena_quotes,
    "guard_drop": splits.guard_drop, "alert_owner": lambda t, b, tag: _alert_owner(t, b, tag),
    "name_of": _arena_name_of,
    "kr_warning": lambda t: kr_warnings.get_warning(t, ai_cache),
})
def _arena_market_context():
    """아레나 /context 의 market 요약 — 홈 시황 1분 캐시 · 시황 브리핑 캐시만 읽는다 (외부 호출 0, 만료돼도 새로 받지 않음).
    내장 봇 · 외부 에이전트 모두 같은 값을 받는다."""
    out = {}
    d = _MARKET_OVERVIEW_CACHE.get("data") or {}
    if d:
        out["indices"] = [{k: it.get(k) for k in ("symbol", "label", "value", "change_pct")}
                          for it in (d.get("indices") or [])[:8] if isinstance(it, dict)]
        out["regime"] = d.get("regime")
        out["as_of"] = d.get("fetched_at")
    try:
        latest = muse_briefing._cache_get("muse_briefing:latest") or {}
        body = muse_briefing._cache_get(muse_briefing._key(latest["date"], latest["slot"])) if latest.get("slot") else None
        if body:
            out["briefing"] = {"date": body.get("date"), "slot": body.get("slot"),
                               "summary_lines": [str(x)[:200] for x in (body.get("summary_lines") or [])[:6]],
                               "headlines": [{"title": str(it.get("title") or "")[:160], "tickers": (it.get("tickers") or [])[:3],
                                              "sentiment": it.get("sentiment")}
                                             for it in (body.get("items") or [])[:8] if isinstance(it, dict)]}
    except Exception:
        db.session.rollback()
    return out or None


arena_api.init({"db": db, "models": _ARENA_MODELS, "quotes": arena_quotes, "fx": arena_fx,
                "is_admin": _is_toss_owner, "current_user": lambda: _arena_cu,
                "market_context": _arena_market_context})
with app.app_context():
    try:
        arena_fx.init({"load_agreed": _arena_fx_agreed_load, "save_agreed": _arena_fx_agreed_save})
    except Exception as e:
        db.session.rollback()
        app.logger.warning(f"[ARENA] 환율 기준 불러오기 실패: {e}")
splits.D.update({k: _ARENA_MODELS[k] for k in ("ArenaPosition", "ArenaOrder", "ArenaWallet", "ArenaMirrorPosition")})
splits.D["arena_lock"] = arena_exchange.split_lock
splits.D["arena_peak"] = arena_exchange.split_peak
splits.D["arena_close"] = arena_exchange._close_remainder
app.register_blueprint(arena_api.bp)
arena_exchange.start_scheduler(app)

# ── AI 아레나 M1 — OAuth 2.1 (CIMD + DCR) 인가 서버 · Remote MCP (/mcp/arena). 기준 주소는 BASE_URL 만 ─────────
import services.arena_oauth as arena_oauth
import services.arena_mcp as arena_mcp

arena_oauth.init({"db": db, "models": _ARENA_MODELS, "current_user": lambda: _arena_cu,
                  "is_production": IS_PRODUCTION})
arena_mcp.init({"db": db, "models": _ARENA_MODELS, "exchange": arena_exchange, "quotes": arena_quotes,
                "api": arena_api, "oauth": arena_oauth, "is_production": IS_PRODUCTION})
app.register_blueprint(arena_oauth.bp)
app.register_blueprint(arena_mcp.bp)
arena_api.D["bearer_auth"] = arena_oauth.authenticate_bearer      # M15: PUT /watchlist 는 OAuth Bearer 도 받음

import market.sector_map as sector_map
import screening.screener as screener
import screening.screener_signals as screener_signals
from models import ScreenerSignal
# 테마 뉴스 급증 레이더 (발굴 > 테마 뉴스): 새 스레드 없이 스크리너 순환 스레드가 theme_news.tick() 을 부른다
theme_news.init({"app": app, "db": db, "Snapshot": ScreenerSnapshot})
# 장전 뉴스 브리핑 (발굴 > 테마 뉴스 > 장전 뉴스): theme_news.tick() 안에서 한국 거래일 08:40 이후 하루 1번
from analysis import premarket_news


def _premarket_recipients():
    """장전 3관왕 요약 푸시 받는 사람: 소유자 + 공시 알림을 켠 사용자."""
    ids = set(_owner_user_ids())
    ids |= {s.user_id for s in UserSignalSubscription.query.filter_by(disclosure_alerts=True).all()}
    return sorted(ids)


# 시황 브리핑 Webhook (발굴 > 시황 · 뉴스): 외부 시황 봇이 POST → AiCache 저장, 조회는 DB/캐시만 (새 스레드 · 외부 호출 0)
from analysis import muse_briefing
muse_briefing.init({"app": app, "db": db, "ai_cache": ai_cache, "Snapshot": ScreenerSnapshot, "Disclosure": DisclosureEvent,
                    "theme_news": theme_news, "ai_json": _ai_json,   # ai_json: 수신 때만 공식 확인 LLM 판정 1회
                    "market_snapshot": lambda: _market_overview_payload(force_refresh=False),   # 수신 때만 6대 지표 박제
                    "us_futures_snapshot": _fetch_us_futures_snapshot,   # sa-v251: 미국 정규장 밖 수신이면 CME 선물로 치환
                    "is_market_open": market_hours.is_market_open})
premarket_news.init({"app": app, "db": db, "ai_cache": ai_cache, "ai_json": _ai_json, "Disclosure": DisclosureEvent,
                     "notify_user": notifier.notify_user, "recipients": _premarket_recipients,
                     "last_model": lambda: getattr(_AI_LAST_MODEL, "v", None)})
# 공시 AI 해설 (sa-v234): 사용자가 누를 때만 1건 생성 · AiCache 캐시 · 하루 전역 상한 (새 스레드 0)
from analysis import disclosure_explain
disclosure_explain.init({"app": app, "db": db, "ai_cache": ai_cache, "AiCache": AiCache, "Disclosure": DisclosureEvent,
                         "ai_json": _ai_json, "ai_last_model": _AI_LAST_MODEL, "has_any_ai_key": _has_any_ai_key,
                         "rate_limit_hit": rate_limit_hit, "auth_rl_rules": _AUTH_RL_RULES, "auth_rl_msg": _AUTH_RL_MSG,
                         "is_toss_owner": lambda: _is_toss_owner()})
# 홈 실시간 속보 · 화제 뉴스 바 (sa-v239): 네이버 증권 공개 피드 3개, 요청 때만 120초 캐시 갱신 (새 스레드 · DB 0)
from analysis import breaking_news
breaking_news.init({"logger": app.logger})


@app.route("/api/market/breaking-news")
def market_breaking_news():
    try:
        data = breaking_news.payload()
    except Exception as e:
        app.logger.warning(f"[BREAKING] 응답 실패: {e}")
        data = {"available": False, "ticker_items": [], "items": []}
    resp = jsonify(data)
    resp.headers["Cache-Control"] = "no-cache"       # 서버 120초 캐시 · 화면이 신선도 컷을 한 번 더 적용
    return resp


with app.app_context():
    try:
        theme_news.ensure_table()                         # CREATE TABLE IF NOT EXISTS (PostgreSQL · SQLite 공통)
    except Exception as e:
        app.logger.warning(f"[THEME] 테이블 생성 실패: {e}")
# 실험실 규칙 봇의 자료 받기 · 판단: 테마 뉴스와 같은 순환 스레드에서 한 번에 일 하나 (새 스레드 없음). 예전 장부 표는 이어받을 때 읽기만 함
import bots.rule_data as rule_data
rule_data.init({"app": app, "db": db, "ai_cache": ai_cache, "sec": disclosures, "Universe": RuleUniverse, "Fund": RuleFund,
                "State": RuleState, "SubBook": RuleSubBook, "fx": lambda: (_get_usd_krw_rate(), _FX_CACHE["rate"])[1],
                "bot_lock": lambda: bot_engine._RUN_LOCK.locked()})
# 규칙 봇의 주문: 규칙이 정한 목표 주수와 아레나 계좌의 차이만큼. 아레나 10초 루프(ARENA_SCHEDULER=1) 끝에서만 돎
import services.lab_rules as lab_rules
import services.market_movers as market_movers
market_movers.init({"app": app, "db": db, "ai_cache": ai_cache, "Movers": _arena_models.MarketMoversDaily, "submit": _BG_EXEC.submit})
lab_rules.init({"db": db})
# 통합 4단계: 노코드 감시형 봇. 같은 루프에서 lab_rules 다음에 20초마다 (LAB_RUNNER_ENABLED=1 일 때만 새로 삼) + 소유자 전용 API
import services.lab_runner as lab_runner
import services.lab_api as lab_api
lab_runner.init({"db": db, "Universe": RuleUniverse, "Snapshot": ScreenerSnapshot, "Disclosure": DisclosureEvent, "Holding": Holding,
                 "Signal": _arena_models.LabDryRunSignal, "PosState": _arena_models.LabPositionState, "Movers": _arena_models.MarketMoversDaily,
                 "Trend": TrendSetup, "Liquidity": _arena_models.ArenaLiquidityCache, "Breadth": MarketBreadthDaily, "Lead": ScreenerSignal, "ai_cache": ai_cache,
                 "bg": lambda f: _BG_EXEC.submit(_with_app_context, f)})
# 주간거래 급락 줍기: 저녁 급등주를 20:00(뉴욕) 전에 정해 두고 20:00:00 에 주문
import services.night_movers as night_movers
night_movers.init({"app": app, "db": db, "ai_cache": ai_cache, "Movers": _arena_models.MarketMoversDaily, "submit": _BG_EXEC.submit,
                   "floor": lab_runner.night_floor, "ready": lab_runner.warm_night, "open": lab_runner.open_night, "pre": lab_runner.warm_pre})
lab_api.AI.init({"ai_json": _ai_json, "ai_cache": ai_cache, "has_any_ai_key": _has_any_ai_key, "kr_ticker": lambda code: _toss_symbol_to_ticker(code, "KR"), "sectors": lab_api.sectors})
app.register_blueprint(lab_api.bp)


def _arena_after_tick():
    night_movers.tick()                                   # 시각만 보고 할 일은 _BG_EXEC 로 넘김
    try:
        lab_rules.tick()                                  # 두 함수 모두 예외를 안에서 삼키지만, 하나가 실패해도 다른 하나는 돌게
    finally:
        try:
            lab_runner.tick()
        finally:
            market_movers.tick()                          # 시각만 보고 할 일은 _BG_EXEC 로 넘김 (기다리지 않음)


arena_exchange.D["after_tick"] = _arena_after_tick


def _slow_tick():
    try:
        theme_news.tick()
    finally:
        rule_data.tick()


@app.route("/api/debug/rule-data")
def debug_rule_data():
    """새 규칙 봇 자료 상태: 시총 상위 50 · 큰 회사 재무 · 장 마감 계산 메모리. 소유자 전용 (외부인에겐 404), 외부 호출 없음."""
    if not _is_toss_owner():
        return jsonify({"error": "Not Found"}), 404
    resp = jsonify(rule_data.status())
    resp.headers["Cache-Control"] = "no-store"
    return resp


screener.init({
    "theme_tick": _slow_tick,
    "app": app, "db": db, "Model": ScreenerSnapshot, "AiSignal": AiSignal, "universe": sector_map.universe,
    "Signal": ScreenerSignal, "signals": screener_signals,
    "download_daily": bot_engine.download_daily, "compute_features": bot_engine.compute_features,
    "bot_lock": lambda: bot_engine._RUN_LOCK.locked(), "rules_on": rule_launch.launched,
    "name_of": lambda t: _stock_name(t, "KR" if t.endswith((".KS", ".KQ")) else "US"),
    "kr_integration": fetch_naver_integration, "kr_per_basis": kr_per_basis,
    "sector_snapshot": lambda m: sector_map.get(m),
    "earnings": earnings_mod.get_earnings,                       # 펀더멘탈 7일 순환 때 다음 실적일도 저장 (Phase 2)
    # 새 지표 컬럼 1회 채우기 표시 (재시작해도 다시 받지 않게) · 같은 일봉으로 추세 셋업 방어선 채우기
    "flag_get": lambda k: ai_cache.get(k, use_mem=False),
    "flag_put": lambda k: ai_cache.put(k, None, "warm_flag", {"done": 1}, ttl_seconds=90 * 86400),
    "on_warm": lambda m, data: trend_setups.fill_defense(m, data),
    # 차트 모양 목록: 시장별 ai_cache 1행 (장 마감 배치가 새로 씀, 새 테이블 없음 — sa-v289). 기준(VER)이 바뀌면 이름도 바뀌어 옛 목록을 읽지 않는다
    "shape_get": lambda m: (ai_cache.get(f"chart_shapes:v{screener.chart_shapes.VER}:{m}", use_mem=False) or ({},))[0],
    "shape_put": lambda m, v: ai_cache.put(f"chart_shapes:v{screener.chart_shapes.VER}:{m}", None, "chart_shapes", v, ttl_seconds=14 * 86400, use_mem=False),
})
bot_engine.D["snapshot_earnings"] = screener.earnings_dates     # 실적 블랙아웃 1순위: 스냅샷 DB 조회만
bot_engine.D["snapshot_fund"] = screener.fund_scores            # 중장기 추세 펀더멘털 안전망 예비 값: 스냅샷 DB 조회만
trend_setups.init({
    "app": app, "db": db, "Model": TrendSetup, "Snap": ScreenerSnapshot, "universe": bot_engine.universe,
    "LogModel": TrendSignalLog,                                       # 신호 전진 검증 기록 (장 마감 배치가 채움)
    "Signal": ScreenerSignal, "Disclosure": DisclosureEvent,          # 선행지표 4종 · 주의 공시 (DB 조인만)
    # 점수 식 버전 표시 (trends_scanner.SCORE_VERSION) — 바뀐 뒤 첫 시작 때 시장별 1회 전체 재확정
    "flag_get": lambda k: ai_cache.get(k, use_mem=False),
    "flag_put": lambda k: ai_cache.put(k, None, "warm_flag", {"done": 1}, ttl_seconds=180 * 86400),
    # v2 국면(지수 120일선) — 시장 환경을 새로 받을 때 저장, 화면 · 종목 상세는 이 값만 읽는다 (외부 호출 0)
    "kv_get": lambda k: (ai_cache.get(k) or (None,))[0],
    "kv_put": lambda k, v: ai_cache.put(k, None, "trend_regime", v, ttl_seconds=7 * 86400),
    "download_daily": bot_engine.download_daily, "drop_unfinished": bot_engine._drop_unfinished_bar,
    "bot_lock": lambda: bot_engine._RUN_LOCK.locked(),
    # sa-v230: 전진 검증 월별 메타(trend_sig_meta:YYYY-MM, use_mem=False) · 지수 일봉(봇 배치 끝 _on_roi_batch 에서만 호출)
    "ai_cache": ai_cache, "fetch_benchmark": _fetch_benchmark_history,
})
# 추세 셋업 장 마감 알림 (sa-v272 · 50일선 기준 sa-v285): 막 진입 요약 · 보유/관심종목 50일선 이탈 (DB 만, 외부 시세 호출 0)
import services.trend_alerts as trend_alerts
trend_alerts.init({
    "app": app, "db": db, "ai_cache": ai_cache, "UserSignalSubscription": UserSignalSubscription, "Notification": Notification,
    "StockAlertLog": StockAlertLog, "Holding": Holding, "PaperHolding": PaperHolding, "WatchlistItem": WatchlistItem,
    "TrendSetup": TrendSetup, "webpush": webpush, "stock_alerts": stock_alerts, "regime_of": trend_setups.regime_of,
    "context_enrich": trend_setups._context, "market_today": trend_setups.market_today,
})


def _on_batch_features(market, feats, data):
    """장 마감 배치 → 스크리너 기술 지표 + 추세 셋업 확정 (같은 일봉 재사용, 추가 다운로드 없음) → 추세 알림.
    봇 _RUN_LOCK 안이라 여기서는 배지 비교 · 스냅샷 저장까지만 하고 발송은 _BG_EXEC 로 넘긴다 (sa-v272)."""
    screener.upsert_technicals(market, feats, data)
    try:
        screener.save_shapes(market, data)
    except Exception as e:
        app.logger.warning(f"[SCREENER] {market} 차트 모양 저장 실패: {e}")
    n = trend_setups.on_batch(market, data)
    if n > 0:
        try:
            with app.app_context():
                rows = TrendSetup.query.filter_by(market=market).all()
                events = trend_alerts.prepare_events(market, rows, max((r.base_date for r in rows if r.base_date), default=None))
            if events:
                _BG_EXEC.submit(trend_alerts.dispatch_events, events)
        except Exception as e:
            app.logger.warning(f"[TREND-ALERT] {market} 알림 준비 실패: {e}")


def _on_sector_rows(market, rows):
    """섹터맵 15분 갱신 → 스크리너 가격 + 추세 셋업 장중 돌파."""
    screener.upsert_prices(market, rows)
    trend_setups.apply_live(market, rows)


bot_engine.D["on_features"] = _on_batch_features
sector_map.init({"app": app, "ai_cache": ai_cache, "bot_lock": bot_engine._RUN_LOCK,
                 "on_rows": _on_sector_rows,
                 "on_breadth": lambda m, p: _save_breadth(m, p)})   # 시장 폭 일별 스냅샷 (market_breadth_daily, 추가 호출 없음)
market_breadth.init({"app": app, "db": db, "MarketBreadthDaily": MarketBreadthDaily})
# 주도 섹터 Top 2 · 강세장 Risk-Off 완화 (AI 봇 · 종목 상세 공용, 새 스레드 · 외부 호출 0)
market_regime.init({"app": app, "db": db, "Snapshot": ScreenerSnapshot,
                    "index_trend": _index_trend, "vix": _cached_vix})
import market.sector_live as sector_live          # 홈 섹터맵 1분 시세 (화면 전용 — 봇이 읽는 스냅샷 · 공용 캐시는 그대로)
sector_live.init({"submit": _BG_EXEC.submit})
sector_map.start()
screener.start()


def _scr_us_short(t):
    """미국 공매도 — yfinance info 1회 (종목당 72시간에 한 번, 스크리너 선행지표 배치만)."""
    try:
        info = yf.Ticker(t).info or {}
    except Exception:
        return None
    return short_interest_from_info(info, t, info.get("currency", "USD"))


screener_signals.init({
    "app": app, "db": db, "Model": ScreenerSignal, "Snapshot": ScreenerSnapshot,
    "bot_lock": lambda: bot_engine._RUN_LOCK.locked(),
    # 국내 공매도는 전종목 일괄 자료만 (종목별 예비 조회 금지 — KRX 에 수백 건을 연속으로 보내지 않게)
    "fetch": {"earn": earnings_mod.get_earnings, "flow": kr_flow.get_flow,
              "kr_short": lambda t: kr_short.get_short(t, fallback=False), "us_short": _scr_us_short},
})
screener_signals.start()                  # 선행지표 요약을 백그라운드로 천천히 (동시 3개)

# 국내 공매도 전종목 일괄 자료: 마지막 성공 자료를 ai_cache 에 보관 → 재시작 직후에도 바로 표시, KRX 장애 때도 유지
_KR_SHORT_KEY = "kr_short_bulk"


def _kr_short_load():
    with app.app_context():
        hit = ai_cache.get(_KR_SHORT_KEY, use_mem=False)
        return hit[0] if hit else None


def _kr_short_save(payload):
    with app.app_context():
        ai_cache.put(_KR_SHORT_KEY, None, "kr_short_bulk", payload, None, 2 * 86400, use_mem=False)


def _kr_short_block_load():
    with app.app_context():
        hit = ai_cache.get("kr_short_block", use_mem=False)
        return hit[0] if hit else None


def _kr_short_block_save(payload):
    with app.app_context():          # 차단 백오프 시각을 저장 → 재시작해도 KRX 를 바로 다시 두드리지 않음
        ai_cache.put("kr_short_block", None, "kr_short_block", payload, None,
                     max(60, int(payload.get("until", 0) - time.time())), use_mem=False)


kr_short.init({"load": _kr_short_load, "save": _kr_short_save,
               "load_block": _kr_short_block_load, "save_block": _kr_short_block_save})
if os.environ.get("SCREENER_SCHEDULER", "1") != "0":
    _krs_warm = threading.Timer(45, lambda: kr_short.bulk_get())   # 서버 시작 45초 뒤 한 번 미리 받아 둠 (백그라운드)
    _krs_warm.daemon = True
    _krs_warm.start()
trend_setups.start()


def _signal_dict(s):
    return {
        "id": s.id, "strategy": s.strategy_key, "ticker": s.ticker, "name": s.name, "market": s.market,
        "side": s.side, "signal_date": s.signal_date.isoformat() if s.signal_date else None,
        "price_at_signal": s.price_at_signal, "entry_price": s.entry_price, "target_price": s.target_price,
        "stop_price": s.stop_price, "rr": s.rr, "confidence": s.confidence, "quant_score": s.quant_score,
        "reason": s.reason, "status": s.status, "status_reason": s.status_reason,
        "fill_price": s.fill_price, "filled_date": s.filled_date.isoformat() if s.filled_date else None,
        "exit_price": s.exit_price, "exit_date": s.exit_date.isoformat() if s.exit_date else None,
        "pnl_pct": s.pnl_pct, "holding_days": s.holding_days,
        "entry_source": "intraday_breakout" if (s.evidence_json and "intraday_breakout" in s.evidence_json) else "batch",
        "entry_mode": "intraday_pullback" if (s.evidence_json and "intraday_pullback" in s.evidence_json) else None,   # ⚡ 눌림 재돌파
        "exit_reason": _scalp_exit_reason(s),          # sa-v222 초단기 청산 세부 사유 (EOD_LOSS_CUT · AI_EOD_EXIT 등, 그 외 None)
    }


def _scalp_exit_reason(s):
    if s.strategy_key != "intraday_scalp" or not s.evidence_json or '"exit_reason"' not in s.evidence_json:
        return None
    try:
        return (json.loads(s.evidence_json) or {}).get("exit_reason")
    except (TypeError, ValueError):
        return None


@app.route("/api/bots/signals")
def bot_signals():
    """최근 봇 신호 목록 (공개 읽기). ?strategy=&status=&market=&limit="""
    q = AiSignal.query
    strategy = (request.args.get("strategy") or "").strip()
    status = (request.args.get("status") or "").strip().upper()
    market = (request.args.get("market") or "").strip().upper()
    if strategy:
        q = q.filter(AiSignal.strategy_key == strategy)
    if status:
        q = q.filter(AiSignal.status == status)
    if market:
        q = q.filter(AiSignal.market == market)
    try:
        limit = max(1, min(200, int(request.args.get("limit", 50))))
    except ValueError:
        limit = 50
    rows = q.order_by(AiSignal.created_at.desc(), AiSignal.id.desc()).limit(limit).all()
    strategies = [{"key": s.key, "name": s.name, "emoji": s.emoji, "kind": s.kind, "use_ai": s.use_ai,
                   "enabled": s.enabled} for s in _live_strategies()]
    return jsonify({"strategies": strategies, "signals": [_signal_dict(s) for s in rows],
                    "kr_earnings_filter": "skipped",
                    "disclaimer": "알고리즘 검증용 가상 모의 데이터이며 실제 투자 권유가 아닙니다."})


@app.route("/api/bots/signals/<int:sid>")
def bot_signal_detail(sid):
    s = AiSignal.query.get_or_404(sid)
    out = _signal_dict(s)
    try:
        out["evidence"] = json.loads(s.evidence_json) if s.evidence_json else None
    except Exception:
        out["evidence"] = None
    if s.assessment_id:
        a = AiStockAssessment.query.get(s.assessment_id)
        if a:
            out["ai"] = {"confidence": a.confidence, "verdict": a.verdict, "summary": a.summary,
                         "catalyst": a.catalyst, "fatal_risk": a.fatal_risk, "structural_risk": a.structural_risk,
                         "model": a.model_used, "as_of": a.as_of.isoformat(),
                         # payload 를 못 읽어도 화면이 그릴 수 있게 기본값 (Veto 는 판정 · 치명적 악재로 폴백)
                         "veto": a.verdict == "reject" or bool(a.fatal_risk), "news": [], "disclosures": []}
            try:
                payload_raw = json.loads(a.payload_json or "{}") or {}
                out_data = payload_raw.get("out") or {}
                if not isinstance(out_data, dict):
                    out_data = {}
                out["ai"]["positives"], out["ai"]["risks"] = out_data.get("positives"), out_data.get("risks")
                # sa-v200 진입 근거 모달 v2: Veto · 촉매 등급 · Bull/Bear · 참고 뉴스/공시 (개편 전 평가는 없음 → 화면 폴백)
                veto = out_data.get("veto")
                out["ai"]["veto"] = bool(veto) if veto is not None else (a.verdict == "reject" or bool(a.fatal_risk))
                for k in ("veto_code", "catalyst_grade", "size_mult", "bull_case", "bear_case"):
                    out["ai"][k] = out_data.get(k)
                out["ai"]["news"] = [n.get("t") for n in (payload_raw.get("news") or [])
                                     if isinstance(n, dict) and n.get("t")][:6]
                out["ai"]["disclosures"] = [str(x) for x in (payload_raw.get("disclosures") or []) if x][:5]
            except Exception:
                pass
    pos = BotPosition.query.filter_by(signal_id=s.id).first()      # 계좌 상태 (SKIPPED = 리스크 가드 미체결)
    out["account"] = {"status": pos.status, "skip_reason": pos.skip_reason} if pos else None
    return jsonify(out)


@app.route("/api/bots/runs")
def bot_runs():
    """최근 배치 요약 (후보 수, 기각 사유, 생성 신호, AI 호출 수)."""
    rows = (AiCache.query.filter_by(cache_type="bot_run").order_by(AiCache.created_at.desc()).limit(10).all())
    out = []
    for r in rows:
        try:
            out.append(json.loads(r.payload_json))
        except Exception:
            pass
    return jsonify({"runs": out, "ai_budget_limit": bot_engine.ai_budget_limit()})


@app.route("/api/admin/bots/run", methods=["POST"])
def admin_bots_run():
    """소유자 전용 수동 실행. JSON {"market": "KR"|"US", "dry_run": bool}. 백그라운드로 돌고 즉시 응답."""
    if not _is_toss_owner():
        return jsonify({"error": "Not Found"}), 404
    body = request.get_json(silent=True) or {}
    market = str(body.get("market", "KR")).upper()
    if market not in ("KR", "US"):
        return jsonify({"error": "market 은 KR 또는 US"}), 400
    dry = bool(body.get("dry_run"))

    def _job():
        with app.app_context():
            try:
                bot_engine.run_market(market, dry_run=dry)
            finally:
                db.session.remove()
    _BG_EXEC.submit(_job)
    return jsonify({"ok": True, "started": market, "dry_run": dry,
                    "note": "결과는 /api/bots/runs 에서 확인 (수 분 소요)"})



# ── 관심종목 ─────────────────────────────────────────────────────────────────
_WATCHLIST_MAX = 100
_WATCH_NAME_MAP = None


def _watch_stock_name(ticker):
    global _WATCH_NAME_MAP
    if _WATCH_NAME_MAP is None:
        _WATCH_NAME_MAP = {s.get("symbol", "").upper(): s.get("name") for s in STOCK_DB if s.get("symbol")}
    return _WATCH_NAME_MAP.get(ticker.upper())


def _norm_ticker(raw):
    t = (raw or "").strip().upper()
    return t if (1 <= len(t) <= 30 and re.fullmatch(r"[A-Z0-9.\-^=]+", t)) else None


@app.route("/api/watchlist")
@login_required
def watchlist_list():
    rows = WatchlistItem.query.filter_by(user_id=current_user.id).order_by(WatchlistItem.created_at.desc()).all()
    return jsonify({"items": [{"ticker": r.ticker, "name": r.name or r.ticker,
                               "added": r.created_at.isoformat() if r.created_at else None} for r in rows],
                    "max": _WATCHLIST_MAX})


@app.route("/api/watchlist", methods=["POST"])
@login_required
def watchlist_add():
    body = request.get_json(silent=True) or {}
    ticker = _norm_ticker(body.get("ticker"))
    if not ticker:
        return jsonify({"error": "종목 코드가 올바르지 않습니다"}), 400
    if WatchlistItem.query.filter_by(user_id=current_user.id, ticker=ticker).first():
        return jsonify({"ok": True, "ticker": ticker, "already": True})
    if WatchlistItem.query.filter_by(user_id=current_user.id).count() >= _WATCHLIST_MAX:
        return jsonify({"error": f"관심종목은 최대 {_WATCHLIST_MAX}개까지 담을 수 있습니다"}), 400
    name = _watch_stock_name(ticker) or str(body.get("name") or ticker)[:200]
    db.session.add(WatchlistItem(user_id=current_user.id, ticker=ticker, name=name))
    try:
        db.session.commit()
    except Exception:
        db.session.rollback()          # 동시에 두 번 눌러 유니크 충돌 → 이미 추가된 것
    return jsonify({"ok": True, "ticker": ticker, "name": name})


@app.route("/api/watchlist/<path:ticker>", methods=["DELETE"])
@login_required
def watchlist_remove(ticker):
    t = _norm_ticker(ticker)
    if t:
        WatchlistItem.query.filter_by(user_id=current_user.id, ticker=t).delete()
        db.session.commit()
    return jsonify({"ok": True})


def _mkt_of(t):
    return "KR" if t.upper().endswith((".KS", ".KQ")) else "US"


def _session_open(market):
    return trend_setups.session_progress(market) is not None


def _snapshot_prev_closes(tickers):
    """스크리너 스냅샷(섹터맵이 장중 15분마다 갱신)에서 '오늘 기준 전일 종가'. 외부 호출 없음.
    스냅샷 가격이 오늘(시장 현지) 것이면 price / (1 + 등락률), 그 전 날짜 것이면 그 가격 자체가 전일 종가."""
    if not tickers:
        return {}
    out = {}
    try:
        rows = (ScreenerSnapshot.query.filter(ScreenerSnapshot.ticker.in_(list(tickers)), ScreenerSnapshot.price.isnot(None))
                .with_entities(ScreenerSnapshot.ticker, ScreenerSnapshot.market, ScreenerSnapshot.price,
                               ScreenerSnapshot.change_pct, ScreenerSnapshot.price_updated_at).all())
        for t, m, price, chg, at in rows:
            if not price:
                continue
            today = trend_setups.market_today(m)
            d = None
            if at:
                try:
                    d = pd.Timestamp(at, tz="UTC").tz_convert(trend_setups._tz(m)).date()
                except Exception:
                    d = None
            if d == today and chg is not None:
                out[t] = price / (1 + chg / 100)
            elif d is not None and d < today:
                out[t] = price
    except Exception as e:
        app.logger.debug(f"[live] 전일 종가 조회 실패: {e}")
    return out


def prev_closes_today(tickers):
    """오늘 시세의 등락률 기준이 되는 전일 종가. 한국 종목은 KRX 공식 기준가(krx_ref), 그 외·실패는 스크리너 스냅샷.
    종목 상세·추세 셋업·스크리너·관심종목·급등락·섹터맵이 같은 값을 쓰게 하는 공용 함수."""
    tickers = list(dict.fromkeys(t for t in tickers if t))
    out = {}
    try:
        out.update(krx_ref.prev_closes_today([t for t in tickers if krx_ref.is_kr(t)]))
    except Exception as e:
        app.logger.debug(f"[live] KRX 기준가 실패: {e}")
    rest = [t for t in tickers if t not in out]
    if rest:
        out.update(_snapshot_prev_closes(rest))
    return out


def live_quotes(tickers, ttl=20, fallback=True):
    """여러 종목 실시간 현재가·등락률. 토스 get_prices(200종목 묶음, 공용 캐시) 1순위 →
    등락률은 저장된 전일 종가(스냅샷) 대비 → 토스에 없거나 전일 종가를 모르는 종목만 기존 _quote(네이버·yfinance).
    → {ticker: {"price", "prev_close", "change_pct", "source"}}"""
    tickers = list(dict.fromkeys(t for t in tickers if t))
    if not tickers:
        return {}
    got = {}
    try:
        got = toss_api.get_prices_cached(tickers, ttl=ttl)
    except Exception as e:
        app.logger.debug(f"[live] 토스 실패: {e}")
    prevs = prev_closes_today([t for t in got]) if got else {}
    out, rest = {}, []
    for t in tickers:
        info = got.get(t)
        if info and info.get("price"):
            prev = prevs.get(t) or info.get("prev_close")
            out[t] = {"price": float(info["price"]), "prev_close": prev,
                      "change_pct": toss_api.change_pct(info["price"], prev, info), "source": "toss"}
            if out[t]["change_pct"] is None:
                rest.append(t)                         # 등락률 기준(전일 종가)만 기존 경로에서
        else:
            rest.append(t)
    if fallback and rest:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=min(8, len(rest))) as ex:
            for t, q in zip(rest, ex.map(_quote, rest)):
                if t in out:                           # 토스 현재가 + 기존 경로의 전일 종가
                    prev = q.get("prev_close")
                    out[t].update(prev_close=prev, change_pct=toss_api.change_pct(out[t]["price"], prev))
                elif q.get("price"):
                    out[t] = {**q, "source": "fallback"}
    return out


_QUOTE_CACHE = {}            # ticker → (ts, {"price", "prev_close", "change_pct"})
_QUOTE_TTL = 30


def _quote(ticker):
    """현재가 + 전일 대비 등락률. 한국: 토스 현재가(가능할 때) + 네이버 전일 종가, 그 외 yfinance. 30초 캐시."""
    hit = _QUOTE_CACHE.get(ticker)
    if hit and time.time() - hit[0] < _QUOTE_TTL:
        return hit[1]
    price = prev = None
    try:
        if ticker.endswith((".KS", ".KQ")):
            nv = fetch_naver_realtime_price(ticker.split(".")[0]) or {}
            price, prev = nv.get("current_price"), nv.get("previous_close")
            if toss_api.is_enabled() and toss_api.is_eligible(ticker):
                price = _fetch_current_price(ticker) or price
        else:
            fi = yf.Ticker(ticker).fast_info
            price = getattr(fi, "last_price", None)
            prev = getattr(fi, "previous_close", None)
    except Exception:
        pass
    out = {"price": float(price) if price else None, "prev_close": float(prev) if prev else None,
           "change_pct": round((price / prev - 1) * 100, 2) if (price and prev) else None}
    if price:
        _QUOTE_CACHE[ticker] = (time.time(), out)
    return out


@app.route("/api/watchlist/quotes")
@login_required
def watchlist_quotes():
    """관심종목 현재가·등락률 (목록은 /api/watchlist 로 먼저 그리고, 시세는 이걸로 채운다)."""
    rows = WatchlistItem.query.filter_by(user_id=current_user.id).all()
    tickers = [r.ticker for r in rows]
    quotes = live_quotes(tickers)          # 토스 1회 배치(20초 공용 캐시) → 없으면 네이버·yfinance
    return jsonify({"quotes": {t: {**quotes.get(t, {"price": None, "prev_close": None, "change_pct": None}),
                                   "currency": "KRW" if t.endswith((".KS", ".KQ")) else "USD"}
                               for t in tickers}})


# ── 신호 알림 구독 ─────────────────────────────────────────────────────────────
def _strategies_public():
    if rule_launch.launched():
        return [{"key": s, "name": rule_view.T.NAMES[k], "emoji": "", "kind": "rule", "use_ai": False, "color": BOT_COLORS.get(rule_view.OLD[k])}
                for s, k in rule_launch.SLUG.items()]
    return [{"key": s.key, "name": s.name, "emoji": s.emoji, "kind": s.kind, "use_ai": s.use_ai}
            for s in _live_strategies(enabled_only=True)]


@app.route("/api/signal-subscription")
@login_required
def signal_subscription_get():
    sub = UserSignalSubscription.query.filter_by(user_id=current_user.id).first()
    cfg = ({"enabled": bool(sub.enabled), "strategies": [k for k in (sub.strategy_keys or "").split(",") if k],
            "scope": sub.scope, "min_confidence": sub.min_confidence, "disclosure_alerts": bool(sub.disclosure_alerts),
            "trend_entry_alerts": bool(sub.trend_entry_alerts), "trend_exit_alerts": bool(sub.trend_exit_alerts)}
           if sub else {"enabled": False, "strategies": [], "scope": "all", "min_confidence": 70, "disclosure_alerts": False,
                        "trend_entry_alerts": False, "trend_exit_alerts": False})
    extra = {}
    if rule_launch.launched():                   # 옛 봇 알림을 켜 둔 사람도 새 봇을 골라야 받음. 신뢰도 칸은 없음
        cfg["strategies"] = [k for k in cfg["strategies"] if k in rule_launch.SLUG]
        cfg["enabled"], extra = cfg["enabled"] and bool(cfg["strategies"]), {"rule_bots": True}
    return jsonify({**extra, "subscription": cfg, "strategies": _strategies_public(),
                    "scopes": [{"key": "all", "label": "전체 종목"}, {"key": "portfolio", "label": "보유 종목 (실제 + 모의투자)"},
                               {"key": "watchlist", "label": "관심종목"}]})


@app.route("/api/signal-subscription", methods=["PUT", "POST"])
@login_required
def signal_subscription_put():
    body = request.get_json(silent=True) or {}
    valid = {s["key"] for s in _strategies_public()}
    keys = [k for k in (body.get("strategies") or []) if isinstance(k, str) and k in valid]
    scope = body.get("scope") if body.get("scope") in ("all", "portfolio", "watchlist") else "all"
    try:
        min_conf = max(0, min(100, int(body.get("min_confidence", 70))))
    except (TypeError, ValueError):
        min_conf = 70
    enabled = bool(body.get("enabled", True)) and bool(keys)
    sub = UserSignalSubscription.query.filter_by(user_id=current_user.id).first()
    if not sub:
        sub = UserSignalSubscription(user_id=current_user.id, strategy_keys="")
        db.session.add(sub)
    sub.strategy_keys, sub.scope, sub.min_confidence, sub.enabled = ",".join(keys), scope, min_conf, enabled
    if "disclosure_alerts" in body:              # 보유·관심종목 핵심 공시 알림 (봇 신호 알림과 따로)
        sub.disclosure_alerts = bool(body.get("disclosure_alerts"))
    for k in ("trend_entry_alerts", "trend_exit_alerts"):      # 추세 셋업 장 마감 알림 (sa-v272, 봇 신호 알림과 따로)
        if k in body:
            setattr(sub, k, bool(body.get(k)))
    sub.updated_at = datetime.utcnow()
    db.session.commit()
    return jsonify({"ok": True, "subscription": {"enabled": enabled, "strategies": keys, "scope": scope,
                                                 "min_confidence": min_conf, "disclosure_alerts": bool(sub.disclosure_alerts),
                                                 "trend_entry_alerts": bool(sub.trend_entry_alerts),
                                                 "trend_exit_alerts": bool(sub.trend_exit_alerts)}})


# ── 공시·수주 레이더 ─────────────────────────────────────────────────────────────
@app.route("/api/disclosures")
def disclosures_list():
    """?market=ALL|KR|US &category(=cat)=ALL|contract|buyback|insider_buy|insider_sell|offering|material_8k &ticker= &days=14 &limit=50
    &q=검색어 (DB 에 저장된 공시 전체에서 티커·종목명·제목·요약, 대소문자 무시) &mine=1 (로그인 사용자의 보유(실제·모의)+관심종목만, 비로그인은 무시)
    외부 호출 없음 — DB 조회만."""
    a = request.args
    market = (a.get("market") or "ALL").upper()
    category = (a.get("category") or a.get("cat") or "ALL").lower()
    q = (a.get("q") or "").strip()[:disclosures.SEARCH_MAX_LEN]
    logged_in = bool(getattr(current_user, "is_authenticated", False))
    mine = logged_in and a.get("mine") in ("1", "true")
    tickers = None
    if mine:
        try:
            tickers = notifier._user_tickers(current_user.id, "portfolio") | notifier._user_tickers(current_user.id, "watchlist")
        except Exception:
            db.session.rollback()
            tickers = set()
    try:
        days = max(1, min(30, int(a.get("days", 14))))
        limit = max(1, min(200, int(a.get("limit", 50))))
    except ValueError:
        days, limit = 14, 50
    items = disclosures.query(market, category if category in disclosures.CATEGORIES else "ALL",
                              (a.get("ticker") or "").strip() or None, days, limit, q=q or None, tickers=tickers)
    try:
        can_refresh = bool(current_user.is_authenticated and _is_toss_owner())
    except Exception:
        can_refresh = False
    # sa-v234: 각 공시에 AI 해설 캐시 여부 (DB 조회 2번 · 외부 호출 0, external_id 는 응답에 넣지 않는다)
    try:
        ids = [it["id"] for it in items if it.get("id") is not None]
        rows = db.session.query(DisclosureEvent.id, DisclosureEvent.external_id).filter(DisclosureEvent.id.in_(ids)).all() if ids else []
        have = disclosure_explain.has_explain_map(rows)
    except Exception:
        db.session.rollback()
        have = {}
    for it in items:
        it["has_ai_explain"] = bool(have.get(it.get("id")))
    return jsonify({"items": items, "status": disclosures.STATUS, "days": disclosures.RETENTION_DAYS if q else days,
                    "can_refresh": can_refresh, "sources": {"KR": "OpenDART", "US": "SEC EDGAR"},
                    "q": q, "mine": mine, "can_mine": logged_in, "mine_count": len(tickers) if tickers is not None else None})


def _disc_explain_resp(res, uid):
    """explain_disclosure 결과 → (응답, 상태). 원본 dict 은 다른 대기자와 공유되므로 복사해서 고친다."""
    body = dict(res)
    st = body.pop("_status", None)
    body.pop("_uid", None)
    if not st:
        return jsonify(body), 200
    retry = body.pop("retry_after", None)
    msg = body.pop("msg", None)
    body["ok"] = False
    if st == "busy":
        body["error"] = "지금 다른 공시 해설을 만드는 중입니다. 잠시 후 다시 눌러 주세요."
        resp = jsonify(body); resp.status_code = 429
    elif st == "rate_limited":
        body.update({"error": msg or _AUTH_RL_MSG["min"], "rate_limited": True, "retry_after": retry})
        resp = jsonify(body); resp.status_code = 429
        resp.headers["Retry-After"] = str(max(1, int(retry or 60)))
        resp.headers["Cache-Control"] = "no-store"
    elif st == "cap":
        body["error"] = "오늘 공시 AI 해설 생성 한도를 모두 썼습니다. 이미 만든 해설은 계속 볼 수 있어요."
        resp = jsonify(body); resp.status_code = 503
    else:
        body["error"] = "AI 해설을 만들지 못했습니다. 잠시 후 다시 시도해 주세요."
        resp = jsonify(body); resp.status_code = 503
    return resp, resp.status_code


@app.route("/api/disclosures/<int:disc_id>/explain", methods=["POST"])
def disclosure_explain_api(disc_id):
    """공시 AI 해설 (sa-v234). 캐시 히트는 누구나 즉시, 새 생성은 로그인 · 하루 전역 상한 · 계정 한도 안에서만."""
    ev = db.session.get(DisclosureEvent, disc_id)
    if ev is None:
        return jsonify({"ok": False, "error": "공시를 찾을 수 없습니다."}), 404
    hit = disclosure_explain.cached(ev)
    if hit:
        return jsonify({"ok": True, "cached": True, "explain": hit})
    if not current_user.is_authenticated:
        return jsonify({"ok": False, "login_required": True,
                        "error": "새 공시 AI 해설 생성은 로그인 후 이용할 수 있습니다."}), 401
    if disclosure_explain.daily_cap() <= 0 or not _has_any_ai_key():
        return jsonify({"ok": False, "error": "지금은 공시 AI 해설을 새로 만들 수 없습니다. 이미 만든 해설만 볼 수 있어요."}), 503
    uid = current_user.id
    try:
        is_owner = bool(_is_toss_owner())
    except Exception:
        is_owner = False
    res = disclosure_explain.explain_disclosure(ev, uid, is_owner)
    if res is None:
        return jsonify({"ok": False, "error": "다른 요청에서 해설을 생성 중입니다. 잠시 후 다시 눌러 캐시된 해설을 확인해 주세요."}), 503
    other = res.get("_uid") is not None and res.get("_uid") != uid
    if other and (res.get("_status") == "rate_limited" or (res.get("_status") == "cap" and is_owner)):
        # 같은 공시를 동시에 누른 다른 사람의 계정 한도 · 일반 상한 결과 → 내 자격으로 1번 다시
        res = disclosure_explain.explain_disclosure(ev, uid, is_owner)
        if res is None:
            return jsonify({"ok": False, "error": "다른 요청에서 해설을 생성 중입니다. 잠시 후 다시 눌러 캐시된 해설을 확인해 주세요."}), 503
        if res.get("_status") and res.get("_uid") is not None and res.get("_uid") != uid:
            resp = jsonify({"ok": False, "error": "잠시 후 다시 시도해 주세요."})
            resp.status_code = 429
            resp.headers["Cache-Control"] = "no-store"
            return resp
    return _disc_explain_resp(res, uid)


@app.route("/api/disclosures/refresh", methods=["POST"])
@login_required
def disclosures_refresh():
    """소유자 전용: 주기와 상관없이 지금 수집 (운영 점검·로컬 확인용)"""
    if not _is_toss_owner():
        return jsonify({"error": "권한이 없습니다"}), 403
    body = request.get_json(silent=True) or {}
    if body.get("backfill") or request.args.get("backfill") in ("1", "true"):
        # 최근 14일 백필 (알림 없음). 이 요청에서 최대 90초 하고, 남은 건 스케줄러 tick 이 이어서 한다
        markets = [m for m in (body.get("markets") or ["KR", "US"]) if m in ("KR", "US")] or ["KR", "US"]
        disclosures.start_backfill(markets)
        res = disclosures.run(names=["-"], backfill_budget=40)  # 정기 수집기는 돌리지 않음, 시장마다 40초 · 나머지는 스케줄러가
        if res.get("busy"):
            return jsonify({"ok": False, "busy": True, "error": "지금 수집이 진행 중이에요. 잠시 뒤 다시 확인해 주세요.",
                            "status": disclosures.STATUS}), 409
        return jsonify({"ok": True, "backfill": {m: disclosures._backfilled[m] for m in markets}, "saved": res,
                        "status": disclosures.STATUS})
    names = [n for n in body.get("sources") or [] if n in ("dart", "sec")] or None
    res = disclosures.run(names=names, force=True)          # 진행 중인 백필도 시장마다 20초씩 이어서
    if res.get("busy"):
        return jsonify({"ok": False, "busy": True, "error": "지금 수집이 진행 중이에요. 잠시 뒤 다시 확인해 주세요.",
                        "status": disclosures.STATUS}), 409
    return jsonify({"ok": True, "saved": res, "status": disclosures.STATUS})


# ── 알림 (헤더 종 아이콘) ─────────────────────────────────────────────────────
@app.route("/api/notifications")
@login_required
def notifications_list():
    try:
        limit = max(0, min(50, int(request.args.get("limit", 20))))
    except ValueError:
        limit = 20
    q = Notification.query.filter_by(user_id=current_user.id)
    unread = q.filter_by(is_read=False).count()
    rows = q.order_by(Notification.created_at.desc(), Notification.id.desc()).limit(limit).all() if limit else []
    return jsonify({"unread": unread, "items": [
        {"id": n.id, "kind": n.kind, "title": n.title, "body": n.body, "signal_id": n.signal_id,
         # 예전에 저장된 봇 알림 링크(탭 없음) → 실험실 탭 (sa-v279: /ai-bots 기본 탭은 AI 아레나)
         "link": "/ai-bots?tab=lab" if n.link == "/ai-bots" else n.link,
         "read": bool(n.is_read), "created_at": n.created_at.isoformat() + "Z" if n.created_at else None}
        for n in rows]})


@app.route("/api/notifications/read", methods=["POST"])
@login_required
def notifications_read():
    """{"ids": [..]} 이면 그것만, {"all": true} 이면 전부 읽음 처리."""
    body = request.get_json(silent=True) or {}
    q = Notification.query.filter_by(user_id=current_user.id, is_read=False)
    if not body.get("all"):
        ids = [i for i in (body.get("ids") or []) if isinstance(i, int)][:200]
        if not ids:
            return jsonify({"ok": True, "updated": 0})
        q = q.filter(Notification.id.in_(ids))
    n = q.update({"is_read": True}, synchronize_session=False)
    db.session.commit()
    return jsonify({"ok": True, "updated": n})



# ── AI 봇 검증 대시보드 (Step 3) ─────────────────────────────────────────────
BOT_DISCLAIMER = "AI 매매 신호 및 가상 봇 수익률은 알고리즘 검증용 모의 데이터이며 실제 투자 권유가 아닙니다."
# 전략 색 (카드 왼쪽 3px 막대 · 누적 수익률 차트 · 범례 공통, 표시 전용 — UI 통일 2차)
BOT_COLORS = {"aggressive_momentum": "#f59e0b", "balanced_swing": "#3b82f6",
              "conservative_value": "#22c55e", "baseline_quant": "#94a3b8", "trend_long": "#38bdf8",
              "intraday_scalp": "#14b8a6", "regime_longshort": "#3b82f6"}


def _live_strategies(enabled_only=False):
    """화면 · API 목록용 전략 행: 은퇴 전략(conservative_value 등) 제외, DEFAULT_STRATEGIES 순서 (초단기 모멘텀 = 3번째)."""
    q = BotStrategy.query.filter_by(enabled=True) if enabled_only else BotStrategy.query
    rows = [r for r in q.all() if r.key not in bot_engine.RETIRED_KEYS and r.kind != "rule"]
    return sorted(rows, key=lambda r: (bot_engine.strategy_order(r.key), r.id))


def _exit_line(sig):
    """중장기 추세 신호 evidence.exit_line ({low20, as_of}) — 장 마감 배치가 이미 받은 일봉으로 저장한 값 (조회 0)."""
    try:
        return (json.loads(sig.evidence_json or "{}") or {}).get("exit_line") or {}
    except Exception:
        return {}


def _to_low20_pct(sig, cur):
    """현재가 대비 20일 저점까지 여유 % (음수 = 그만큼 내려가면 청산선). 자료 없으면 None."""
    lo = _exit_line(sig).get("low20") if sig else None
    try:
        return round((float(lo) / float(cur) - 1) * 100, 2) if (lo and cur) else None
    except Exception:
        return None
def _v2_pos_meta(kind, sig, ticker, cur, rs, short_rs=None):
    """v2 보유 표시: rs_rank(현재 순위, 없으면 None) · role(core/satellite/leader/b4) · to_ma20_pct(B4: 20일선까지 여유 %)."""
    ev = {}
    try:
        ev = json.loads(sig.evidence_json or "{}") if sig else {}
    except Exception:
        pass
    r = rs.get(ticker) or {}
    out = {"rs_rank": r.get("rs_rank"), "role": ev.get("role") or kind, "to_ma20_pct": None}
    if kind == "b4" and (ticker or "").upper().endswith((".KS", ".KQ")):
        # sa-v210 B3 한국: 단기 RS(20일 60% + 5일 40%) 현재 순위(마지막 배치) → 없으면 진입 때 순위, 20일선 청산 없음
        out["role"] = "kr_short_rs"
        cur_rk = (short_rs or {}).get(ticker)
        out["short_rs_rank"] = cur_rk if cur_rk is not None else (ev.get("short_rs_rank") if short_rs is None else None)
        out["short_rs_rank_entry"] = ev.get("short_rs_rank")
        return out
    if kind == "b4":
        out["role"] = "b4_breakout"
    if kind == "b4" and r.get("ma20") and cur:
        try:
            out["to_ma20_pct"] = round((float(r["ma20"]) / float(cur) - 1) * 100, 2)
        except Exception:
            pass
    return out


def _regime_ls_pos_meta(sig):
    """PR 3 섹터 롱숏 보유 표시: evidence leg_type(LONG_SECTOR · SHORT_INVERSE) · weight(목표 비중 0~1)."""
    ev = {}
    try:
        ev = json.loads(sig.evidence_json or "{}") if sig else {}
    except Exception:
        pass
    w = ev.get("weight")
    try:
        w = round(float(w), 4) if w is not None else None
    except (TypeError, ValueError):
        w = None
    leg = ev.get("leg_type")
    return {"leg_type": leg if leg in ("LONG_SECTOR", "SHORT_INVERSE") else None, "weight": w}


BENCH_COLORS = {"KOSPI": "#d55181", "S&P 500": "#9085e9"}


def _bot_summary(st, p):
    ex, r = p.get("exit", {}), p.get("risk", {})
    lim = (f"종목당 최대 {int(r.get('max_weight', 0) * 100)}% · 최대 {r.get('max_positions')}종목 · "
           f"하루 신규 {r.get('max_new_per_day')}건 · 하루 손실 -{r.get('daily_loss_limit_pct')}%면 신규 중단")
    mc = p.get("macro") or {}
    macro_txt = ""
    if st.kind == "scalp":
        import bots.bot_scalp as bot_scalp
        return {"rule": (f"순수 정량 초단기 모멘텀 2트랙 (진입은 LLM 호출 0 · 정규장만) — A1 오전 갭(시가 +{bot_scalp.A1_GAP_MIN:g}%↑, 전일 종가 대비) "
                         f"종목이 개장 {bot_scalp.A1_FROM_MIN}분 고가(15분 ORB) 돌파 · A5 오후(개장 {bot_scalp.AFTERNOON_MIN}분 뒤) "
                         f"20일선 위 종목이 당일 고점을 다시 돌파(고점 형성 {bot_scalp.HOD_MIN_AGE}분 뒤) · "
                         "한국은 15:10 AI 오버나잇 심사 · 08:50 장전 갭 대응 정책(개별 악재 즉시 청산 / 동반 투매 5분 쿨다운)"),
                "exit": (f"초기 손절 -{bot_scalp.STOP_PCT:g}% · +{bot_scalp.TRAIL_TRIGGER:g}% 도달 뒤 고점 대비 -{bot_scalp.TRAIL_PCT:g}% 트레일링 · "
                         f"최대 {bot_scalp.MAX_HOLD_DAYS}거래일 보유(만료일 정규장 마감 {bot_scalp.HOLD_EXIT_BEFORE_CLOSE}분 전 청산) — "
                         "오버나잇 허용 · 시간 손절 없음. 한국 오버나잇 가드: 15:10 수익률 -1% 이하 종가 청산 · 나머지 AI 심사 "
                         "(보유 / 절반 축소 + 본전 스탑 / 종가 청산) · 08:50 장전 AI 갭 정책 → 09:00 개별 악재 즉시 청산 · "
                         f"동반 투매 5분 쿨다운(-{abs(bot_scalp.CIRCUIT_PCT):g}% 이하 즉시)"),
                "limits": (f"시장별 {bot_scalp.MAX_POSITIONS}종목 × {bot_scalp.BASE_WEIGHT * 100:g}% 슬롯 "
                           f"(한국 {bot_scalp.MAX_POSITIONS * bot_scalp.BASE_WEIGHT * 100:g}% · 미국 {bot_scalp.MAX_POSITIONS * bot_scalp.BASE_WEIGHT * 100:g}%) · "
                           f"계좌 미체결 신호는 자동 취소 · 종목 {bot_scalp.COOLDOWN_MIN}분 쿨다운 · "
                           f"누적 MDD {bot_scalp.KILL_PCT:g}%면 신규 매수 정지(다른 봇과 같은 킬 스위치)"),
                "fee": "왕복 비용 국내 0.30% · 미국 0.20%",
                "macro": None,
                "guard": ("후보: 20일 평균 거래대금 국내 50억 · 미국 $10M↑ · 유상증자 · 내부자 매도 공시 · 실적 D-1~D+1 제외 · "
                          "섹터당 3종목 · 같은 섹터 보유 50%까지"),
                "data": "토스 묶음 시세(1분) · 후보 15종목만 1분봉(15분 ORB · 시가 · 당일 고점 · VWAP · RVOL) + 일봉 20일선(DB) — "
                        "진입 AI 0회 · 한국 오버나잇 가드만 하루 최대 2회(15:10 · 08:50, 보유 종목 없으면 0회)",
                "intraday": "정규장 1분마다 보유 + 감시 종목 시세 확인 · 5분마다 후보 15종목 재선정",
                "lead": "섹터맵 오늘의 주도 섹터 · 강세 테마 Top 3 소속이면 후보 점수 +12~20"}
    if st.kind in ("leader", "core"):
        # v2 B2 중장기 주도주 · B5 코어-위성 안정형 (순수 정량 — AI 호출 0, RS 순위 · 120일선 국면만)
        en = p.get("entry", {})
        rx = ex.get("rs_exit_rank", 15)
        mmp = r.get("market_max_positions") or {}
        per = f"시장별 {mmp.get('KR', '-')} · {mmp.get('US', '-')}슬롯(한국 · 미국)" if mmp else ""
        common_exit = f"종가 기준 — RS 순위 {rx}위 밖 또는 대표 지수 종가 < 120일선이면 다음 장 아닌 그날 종가로 청산 · 고정 손절 · 익절 상한 · 최대 보유 기간 없음"
        if st.kind == "leader":
            rule = (f"대표 지수(KOSPI · S&P 500) 종가 > 120일선일 때만 · RS 순위(0.6×60일 + 0.4×20일 수익률, 거래대금 하한 통과 종목 중) "
                    f"{en.get('rs_rank_max', 6)}위 안 종목으로 빈 슬롯 채움 (AI 미사용 · 60일선 필터 없음)")
            limits = (f"종목당 {r.get('max_weight', 0.17) * 100:g}% · 최대 {r.get('max_positions', 6)}종목"
                      + (f" ({per})" if per else "") + " · 순위 높은 순")
            exit_ = common_exit
        else:
            core = en.get("core") or {}
            cn = en.get("core_name") or {}
            rule = (f"코어 50%: {cn.get('US', 'QQQ')}({core.get('US', 'QQQ')}) · {cn.get('KR', 'KODEX 200')}({core.get('KR', '069500.KS')}) "
                    f"각 {en.get('core_weight', 0.25) * 100:g}% — 그 시장 지수 종가 > 120일선이면 보유 · "
                    f"위성 50%: RS 순위 {en.get('rs_rank_max', 4)}위 안 종목 각 {en.get('sat_weight', 0.125) * 100:g}% "
                    f"(최대 4종목, 지수 120일선 위일 때만 · AI 미사용)")
            limits = (f"코어 ETF 2 × {en.get('core_weight', 0.25) * 100:g}% + 위성 최대 4 × {en.get('sat_weight', 0.125) * 100:g}%"
                      + (f" ({per} — 코어 1 + 위성 2)" if per else ""))
            exit_ = (f"코어: 그 시장 지수 종가 < 120일선이면 청산 · 위성: {common_exit}")
        return {"rule": rule, "exit": exit_, "limits": limits, "fee": f"매수·매도 수수료 각 {p.get('fee_pct', 0.15)}%",
                "macro": "대표 지수 120일선 국면만 사용 (매크로 Risk-Off · 강세장 완화 · 현금 버퍼 미적용)",
                "guard": "시가 갭 가드 · 실적 블랙아웃 · 섹터 상한 미적용(순위 회전 전략) · 최소 거래대금은 RS 순위 산정 단계에서 적용 · 누적 MDD -15% 킬 스위치",
                "data": "AI 호출 0회 — 장 마감 배치 일봉으로 확정한 RS 순위(추세 셋업 DB) · 지수 120일선",
                "intraday": None, "lead": "주도 섹터 · 테마 보정 미적용 (RS 순위만)"}
    if st.kind == "regime_ls":
        # PR 2: 🔄 섹터 롱숏 (AI) — 지수 레짐별 섹터 ETF 롱 / 인버스 ETF 숏, AI 는 인버스 스퀴즈 위험 심판만
        mmp = r.get("market_max_positions") or {"KR": 2, "US": 2}
        return {"rule": ("대표 지수(KOSPI · S&P 500) 레짐 — BULL(종가 > 120일선 2일 연속): 섹터 ETF RS(0.6×60일 + 0.4×20일, 최근 5일 제외) "
                         "상위 2개 × 25% · BEAR(종가 < 120일선 · 20일선 3일 연속): 기초지수가 가장 약한 인버스 ETF 최대 2개 × 20% × 스퀴즈 배수 "
                         "(과매도 가드 · 고변동 차단) · NEUTRAL: 보유 유지, 저변동일 때만 RS 1위 × 12.5%"),
                "exit": (f"롱 섹터: RS {bot_regime_ls.LONG_EXIT_RANK}위 밖 또는 BEAR 전환 시 종가 청산 (손절 없음) · "
                         f"인버스: 손절 max(-8%, min(-4%, -2×ATR20%)) · +{ex.get('trail_trigger_pct', 4):g}% 뒤 고점 -{ex.get('trail_pct', 3):g}% 트레일링 · "
                         f"보유 {bot_regime_ls.SHORT_MAX_HOLD}거래일 또는 BULL 전환 시 종가 청산"),
                "limits": f"시장별 {mmp.get('KR', 2)} · {mmp.get('US', 2)}슬롯(한국 · 미국) · 최대 {r.get('max_positions', 4)}종목 · ETF 만",
                "fee": "한국 ETF 매수 · 매도 각 0.115% · 미국 각 0.20%",
                "macro": (f"고변동 차단(BEAR · NEUTRAL 신규): 미국 VIX ≥ {bot_regime_ls.VIX_BLOCK:g} · "
                          f"한국 KOSPI 20일 실현 변동성 ≥ {bot_regime_ls.KR_RV20_BLOCK:g}%"),
                "guard": (f"최소 20일 평균 거래대금 한국 {bot_regime_ls.REGIME_LS_MIN_TURNOVER_KR / 1e8:g}억 · 미국 "
                          f"${bot_regime_ls.REGIME_LS_MIN_TURNOVER_US / 1e6:g}M · 일봉 {bot_regime_ls.MIN_BARS}일 미만 제외 · "
                          "시가 갭 가드 미적용 · 누적 MDD -15% 킬 스위치"),
                "data": "AI 는 인버스 진입 후보가 있을 때만 시장별 하루 1회 스퀴즈 위험(LOW · MEDIUM · HIGH) 판정 — 실패하면 MEDIUM(비중 50%)",
                "intraday": "인버스만 장중 5분 손절 · 트레일링", "lead": "주도 섹터 · 테마 보정 미적용 (ETF RS 순위만)"}
    if st.kind == "b4":
        # sa-v210 B3: 공격형 모멘텀 (AI) · 기준선 정량 — 한 · 미 분리 규칙, 차이는 AI 검증 유무 하나
        en, g = p.get("entry", {}), bot_risk.entry_guard(st.key, p)
        k = en.get("kr_short_rs") or {}
        mmp = r.get("market_max_positions") or {"KR": 5, "US": 5}
        mw = r.get("max_weight", 0.10)
        ai = (" + AI Veto 필터(피인수 · 유증 · 악재 · 루머만 차단, 과열 · 밸류 · 신뢰도 컷 없음) + 촉매 차등 비중(0.75x~1.25x)" if st.use_ai
              else " (AI 미적용 — 공격형 모멘텀 (AI)과 같은 규칙의 대조군 · 비중 1.0x 고정)")
        kr = (f"KR {mmp.get('KR', 5)}슬롯 · 단기RS 20일 {k.get('w_long', 0.6) * 100:g}%+5일 {k.get('w_short', 0.4) * 100:g}% · "
              f"거래대금 {k.get('min_turnover_krw', 10_000_000_000) / 1e8:,.0f}억↑ · 상위 {k.get('rs_rank_max', 6)}위 진입 · "
              f"{ex.get('kr_rs_exit_rank', 20)}위 밖/KOSPI 120일선 청산 · 장중 손절 없음")
        us = (f"US {mmp.get('US', 5)}슬롯 · {en.get('breakout_days', 20)}일 고가 돌파 · RS 상위 {en.get('rs_pct_max', 15):g}% · "
              f"S&P 500 120일선 위 · 손절 -{ex.get('stop_pct', 7):g}%/트레일링/20일선·120일선 청산")
        return {"rule": f"{kr} | {us}{ai}",
                "kr": kr, "us": us,
                "exit": (f"한국: 종가 기준 단기 RS {ex.get('kr_rs_exit_rank', 20)}위 밖 · KOSPI 120일선 이탈 (장중 손절 없음) | "
                         f"미국: 손절 -{ex.get('stop_pct', 7):g}%(장중 5분 체크) · +{ex.get('trail_trigger_pct', 15):g}% 도달 뒤 고점 대비 "
                         f"-{ex.get('trail_pct', 10):g}% 트레일링 · 종가 20일선 · S&P 500 120일선 이탈 — 목표가 · 최대 보유 기간 없음"),
                "limits": (f"기본 비중 {mw * 100:g}%" + (f" (AI 촉매 차등 {mw * 75:g}%~{mw * 125:g}%)" if st.use_ai else " 고정(1.0x)")
                           + f" · 시장별 {mmp.get('KR', 5)} · {mmp.get('US', 5)}슬롯(한국 · 미국, 최대 {r.get('max_positions', 10)}종목)"
                           + f" · 시장별 하루 신규 {r.get('max_new_per_day', 3)}건"),
                "fee": f"매수·매도 수수료 각 {p.get('fee_pct', 0.15)}%",
                "macro": "대표 지수 120일선 국면만 사용 (매크로 Risk-Off · 강세장 완화 · 현금 버퍼 미적용, 두 봇 동일)",
                "guard": (f"시가 갭 {g['max_gap_pct'] * 100:g}% 초과 시 보류 · "
                          f"실적 D-3~D+1 신규 보류(한국 · 미국) · 동일 섹터 {r.get('max_sector_weight', 0.35) * 100:g}% 상한(지주·기타 제외) · "
                          "최소 거래대금 · 누적 MDD -15% 킬 스위치 — 두 봇 동일"),
                "data": ("AI 검증에 최근 14일 공시·수주·내부자 매수/매도 · 뉴스 반영" if st.use_ai
                         else "AI 호출 0회 — 장 마감 배치 일봉 · RS 순위(추세 셋업 DB) · 한국 단기 RS(배치 일봉)만 사용"),
                "intraday": None, "lead": "주도 섹터 · 테마 보정 · 추세 3상태 가산 미적용 (두 봇 동일 — AI 유무만 비교)"}
    if st.kind == "trend":
        # 📈 중장기 추세 (돈치안 55/20, 순수 정량 — AI 호출 0 · 매크로 · 주도 섹터 보정 없음)
        en, g = p.get("entry", {}), bot_risk.entry_guard(st.key, p)
        return {"rule": (f"대표 지수(KOSPI · S&P 500) 종가 > 20일선 + 종가가 직전 {en.get('breakout_days', 55)}거래일 고가 돌파 + "
                         f"거래량 20일 평균 × {en.get('vol_ratio_min', 1.2):g}배 초과 · "
                         f"펀더멘털 {en.get('fund_min', bot_engine.TREND_FUND_MIN):g}점↑ 안전망 (부실주 제외 · 우량주 우선) "
                         f"(AI 미사용 · 정량 추세추종)"),
                "exit": (f"장중 손절 -{ex.get('stop_pct', 7):g}% · 익절 상한 · 최대 보유 기간 없음 · "
                         f"종가가 직전 {ex.get('exit_low_days', 20)}거래일 저가 아래면 청산"),
                "limits": lim, "fee": f"매수·매도 수수료 각 {p.get('fee_pct', 0.15)}%",
                "macro": "대표 지수가 20일선 아래면 신규 진입 차단 (매크로 Risk-Off 강화 · 강세장 완화 미적용)",
                "guard": (f"시가 갭 {g['max_gap_pct'] * 100:g}% 초과 시 갭 과열 보류 · 실적 D-3~D+1 신규 보류 · "
                          f"동일 섹터 {r.get('max_sector_weight', bot_risk.SECTOR_MAX) * 100:g}% 상한(지주·기타 제외) · 최소 거래대금 · 현금 버퍼 미적용 · "
                          f"펀더멘털 {en.get('fund_min', bot_engine.TREND_FUND_MIN):g}점 미만 제외(점수 없으면 거래대금 필터로 방어) · 같은 날은 펀더멘털 높은 순"),
                "data": "AI 호출 0회 — 이미 받은 일봉 OHLCV 만 사용",
                "intraday": None, "lead": "주도 섹터 보정 미적용 (순수 정량 추세추종)"}
    if st.key == "aggressive_momentum":
        rule = (f"단기 상승 돌파: 5일선>20일선, 구름대 위, 거래량 평균의 {p['entry']['vol_ratio_min']}배 이상, MACD 상승, "
                f"RSI {p['entry']['rsi_min']}~{p['entry']['rsi_max']} + AI 단기 호재 확인(신뢰도 {p['ai_conf_min']}↑)")
        if mc:
            macro_txt = (f"매크로 Risk-Off(경계)여도 신뢰도 {p['ai_conf_min']} 유지 · 방어 현금 버퍼 없음"
                         + (f", 국면 점수 {mc['risk_off_block_score']} 이하(극단)면 신규 보류" if mc.get("risk_off_block_score") is not None else ""))
        exit_ = (f"손절 -{ex['stop_pct']:g}% 또는 1.5ATR 중 가까운 쪽 · 목표 +{ex['target_pct_min']:g}~{ex['target_pct_max']:g}% · "
                 f"+{ex['trail_trigger_pct']:g}% 이후 고점 대비 -{ex['trail_pct']:g}% 트레일링 · 최대 {ex['time_stop_days']}거래일")
    elif st.kind == "swing":
        ai = f" + AI 검증(신뢰도 {p['ai_conf_min']}↑)" if st.use_ai else " (AI 검증 없음 · 균형형과 같은 규칙의 대조군)"
        rule = f"추세 돌파 또는 과매도 반등 + 펀더멘탈 {p['fund_min']}점↑{ai}"
        if st.use_ai and mc:
            macro_txt = f"매크로 Risk-Off면 신뢰도 {mc.get('risk_off_conf_min', p['ai_conf_min'])}↑ · 펀더멘탈 {mc.get('risk_off_fund_min', p['fund_min'])}점↑로 강화"
        elif not st.use_ai:
            macro_txt = "매크로 국면·한국 실적일 연동 미적용 (효과 비교용 대조군)"
        if bot_engine.ma20_mode(ex) and st.key not in bot_engine.CONTROL_KEYS:
            # 균형형 20일선 추세 청산 (기준선 정량은 아래 기존 문구 그대로)
            exit_ = (f"손절 -{ex.get('ma20_stop_pct', 5):g}% · 익절 상한 없음 · 종가 20일선 이탈 시 청산 "
                     f"(최대 {ex.get('ma20_max_days', 60)}거래일)")
        else:
            exit_ = (f"손절 {ex['stop_pct_min']:g}~{ex['stop_pct_max']:g}% · 목표 {ex.get('target_rr', ex['rr_min']):g}R(저항선 우선) · "
                     f"+{ex['trail_trigger_pct']:g}% 이후 -{ex['trail_pct']:g}% 트레일링 · 추세 이탈 · 최대 {ex['time_stop_days']}거래일")
    else:
        rule = (f"펀더멘탈 {p['fund_min']}점↑ + 적정가·목표가 대비 {p['upside_min_pct']:g}%↑ 저평가 + 하단 반등 확인 + "
                f"AI 구조적 악재 없음(신뢰도 {p['ai_conf_min']}↑) · VIX {p['vix_max']} 이상이면 신규 보류")
        if mc:
            macro_txt = "매크로 Risk-Off면 AI 검증에 경계 국면을 반영해 보수적으로 판단"
        exit_ = f"손절 -{ex['stop_pct']:g}% · 목표 +{ex['target_pct_min']:g}~{ex['target_pct_max']:g}% · 최대 {ex['time_stop_days']}거래일"
    # Phase 1·2 방어 규칙 (bot_risk 기본값과 같은 값을 파라미터에서 읽음)
    g = bot_risk.entry_guard(st.key, p)
    sec = r.get("max_sector_weight", bot_risk.SECTOR_MAX)
    cb = None if st.key in bot_risk.CONTROL_KEYS else ((mc.get("cash_buffer") if mc else None) or bot_risk.CASH_BUFFER_DEFAULTS.get(st.key))
    earn = ("실적 D-3~D+1 신규 보류(미국 종목만 · 한국 실적일 미적용)" if st.key in bot_risk.CONTROL_KEYS
            else "실적 D-3~D+1 신규 보류")
    guard = (f"시가 갭 {g['max_gap_pct'] * 100:g}% 초과 또는 기대수익 {g['gap_upside_ratio'] * 100:g}% 소진 시 갭 과열 보류 · {earn} · "
             f"동일 섹터 {sec * 100:g}% 상한(지주·기타 제외) · "
             + ((f"현금 버퍼 방어 {'없음' if st.key in bot_risk.DEFENSIVE_BUFFER_EXEMPT else format(cb['defensive'] * 100, 'g') + '%'}"
                 f" / 위험 {cb['danger'] * 100:g}%") if cb else "현금 버퍼 미적용(대조군)"))
    data_ = ("AI 검증에 최근 14일 공시·수주·내부자 매수/매도 반영" if st.use_ai
             else "AI·매크로·현금 버퍼 미적용 — 갭 가드·최소 거래대금·섹터 상한은 적용")
    intraday = None
    if st.key == "aggressive_momentum":                 # Phase 3 (공격형 전용)
        import bots.bot_intraday as bot_intraday
        intraday = (f"장중 돌파 50% 분할 진입 — 한국 09:10~15:10 · 미국 개장 10분 후~마감 20분 전, "
                    f"추세 셋업 돌파(Track A) + 주도 섹터 · 강세 테마 모멘텀(Track B: 당일 +3~9% · 거래량 1.3배↑ · "
                    f"20일 수익률 -15% 초과) · 추격 과열 보류(돌파선 +{bot_risk.intraday_guard(p)['max_above_pivot'] * 100:g}% · "
                    f"당일 +{bot_risk.intraday_guard(p)['max_day_gain'] * 100:g}% 초과) · 3일 안 AI 평가 재사용 · "
                    f"시장별 일일 AI 최대 {bot_intraday.ai_cap()}회 · 그 밖의 방어 규칙 동일 적용")
    # 주도 섹터 Top 2 · 강세장 Risk-Off 완화 (market_regime — AI 봇 3종만, 기준선 정량은 미적용)
    bo = (mc.get("bull_override") or {}) if mc else {}
    if st.key in bot_risk.CONTROL_KEYS:
        lead = "주도 섹터 보정 · 강세장 완화 미적용 (효과 비교용 대조군)"
    else:
        lead = "주도 섹터 Top 2 소속이면 정량 점수 +6"
        if st.key in market_regime.PULLBACK_BOTS:
            lead += " · 20일선 눌림목(종가 > 60일선 · 20일선 -2~+3% · RSI 40~58)도 심사"
        if macro_txt:
            relax = []
            light = st.key in bot_engine.RISK_OFF_LIGHT_KEYS     # 공격형: 경계 강화 자체가 없어 극단 기준만 완화
            if bo.get("risk_off_conf_min") and not light:
                relax.append(f"신뢰도 {bo['risk_off_conf_min']}↑")
            if bo.get("risk_off_fund_min"):
                relax.append(f"펀더멘탈 {bo['risk_off_fund_min']}점↑")
            if bo.get("risk_off_block_score") is not None:
                relax.append(f"국면 {bo['risk_off_block_score']}(극단)만 보류")
            if not light:
                relax.append("방어 현금 버퍼 -10%p")
            macro_txt += f" · 지수 강세(20일선 위 · 5일 상승 · VIX<28)면 {' · '.join(relax)}로 완화"
    return {"rule": rule, "exit": exit_, "limits": lim, "fee": f"매수·매도 수수료 각 {p.get('fee_pct', 0.15)}%",
            "macro": macro_txt or None, "guard": guard, "data": data_, "intraday": intraday, "lead": lead}


_BOT_ACCT_CACHE = {}                 # user_id -> (시각, 계좌 dict). 개요·상세·차트 마지막 점이 같은 평가를 쓰도록
_BOT_ACCT_TTL = 60
_BOT_ACCT_LOCK = threading.Lock()


def _bot_account(u, fx=None):
    now = time.time()
    with _BOT_ACCT_LOCK:
        hit = _BOT_ACCT_CACHE.get(u.id)
    if hit and now - hit[0] < _BOT_ACCT_TTL:
        return dict(hit[1])
    tot, cash, pos = bot_trader.equity(u, fx=fx)
    init = u.initial_capital or bot_trader.INITIAL
    acc = {"total_krw": round(tot), "cash_krw": round(cash), "positions_krw": round(pos),
           "initial_krw": round(init), "return_pct": round((tot / init - 1) * 100, 2) if init else 0}
    with _BOT_ACCT_LOCK:
        _BOT_ACCT_CACHE[u.id] = (now, acc)
    return dict(acc)


# 실험실 화면의 규칙 봇 이름 · 색 · 비교 지수. 전환 전에는 소유자만
import bots.rule_view as rule_view
rule_view.init(prices=lambda L: _fetch_current_prices(L), history=lambda s, n: _fetch_benchmark_history(s, n), colors=BOT_COLORS)


@app.route("/api/bots/lab")
def lab_bots():
    """규칙 봇의 이름 · 색 · 비교 지수. 전환 전에는 소유자가 아니면 404."""
    data = rule_view.overview() if rule_view.launched() or _is_toss_owner() else None
    resp = jsonify(data or {"error": "Not Found"})
    resp.headers["Cache-Control"] = "no-store"
    return resp, 200 if data else 404


@app.context_processor
def _lab_flag():
    """화면에서 실험실(탭 · 링크)을 보여 줄지 = 로그인한 소유자. 표시용일 뿐, 권한은 API 가 다시 검사"""
    def sees_lab():
        try:
            return bool(current_user.is_authenticated and _is_toss_owner())
        except Exception:
            return False
    return {"sees_lab": sees_lab}


@app.route("/ai-bots")
def ai_bots_page():
    return render_template("ai_bots.html", arena_authenticated=bool(current_user.is_authenticated), arena_is_admin=_lab_flag()["sees_lab"]())


def _intraday_status():
    """공격형 장중 돌파 마지막 체크 요약 (진단용 · 메모리만)."""
    try:
        import bots.bot_intraday as bot_intraday
        return bot_intraday.last_status()
    except Exception:
        return {}


@app.route("/api/ai-bots/overview")
def ai_bots_overview():
    users = bot_trader.bot_users()
    fx = _get_usd_krw_rate()
    bots = []
    for st in _live_strategies():
        p = json.loads(st.params_json)
        u = users.get(st.key)
        sig_counts = dict(db.session.query(AiSignal.status, db.func.count(AiSignal.id))
                          .filter(AiSignal.strategy_key == st.key).group_by(AiSignal.status).all())
        bots.append({
            "key": st.key, "name": st.name, "emoji": st.emoji, "kind": st.kind, "use_ai": st.use_ai,
            "enabled": st.enabled, "color": BOT_COLORS.get(st.key, "#3987e5"),
            "nickname": u.nickname if u else None, "summary": _bot_summary(st, p),
            "account": _bot_account(u, fx) if u else None, "stats": bot_trader.stats(st.key),
            "killswitch": _killswitch_info(st.key, p, u),
            **({"scalp_status": _scalp_daily()} if st.key == "intraday_scalp" else {}),
            **_market_slots(st.key, p, u.id if u else None, st.kind),
            "signals": {"total": sum(sig_counts.values()), "pending": sig_counts.get("PENDING", 0),
                        "active": sig_counts.get("ACTIVE", 0), "cancelled": sig_counts.get("CANCELLED", 0),
                        "skipped_gap": sig_counts.get("SKIPPED_GAP", 0)},
        })
    by = {b["key"]: b for b in bots}
    cmp_ = None
    if "aggressive_momentum" in by and "baseline_quant" in by:     # v2 PR 3: 같은 B4 규칙에서 AI 검증 유무 비교
        def pick(b):
            st = b["stats"]
            return {"key": b["key"], "name": b["name"], "emoji": b["emoji"],
                    "return_pct": (b["account"] or {}).get("return_pct"), "win_rate": st["win_rate"],
                    "mdd_pct": st["mdd_pct"], "payoff": st["payoff"], "trades": st["trades"]}
        cmp_ = {"ai": pick(by["aggressive_momentum"]), "baseline": pick(by["baseline_quant"]),
                "rule": "B4", "label": "동일 B4 정량 규칙에서 AI 검증 유무 비교"}
    runs = []
    for r in AiCache.query.filter_by(cache_type="bot_run").order_by(AiCache.created_at.desc()).limit(4).all():
        try:
            d = json.loads(r.payload_json)
            runs.append({"market": d.get("market"), "as_of": d.get("as_of"), "tickers": d.get("tickers"),
                         "signals": sum(len(v) for v in (d.get("signals") or {}).values()),
                         "ai_calls": d.get("ai_calls_used"), "skipped": d.get("skipped"),
                         "macro": (d.get("macro") or {}).get("regime"), "macro_label": (d.get("macro") or {}).get("label"),
                         "holds": d.get("holds"), "macro_adjust": d.get("macro_adjust"),
                         "leading": [{"rank": z.get("rank"), "name": z.get("name"), "ret_pct": z.get("ret_pct"), "basis": z.get("basis")}
                                     for z in (d.get("leading") or [])],
                         "bull_override": d.get("bull_override")})
        except Exception:
            pass
    try:
        roi = bot_report.get_snapshot()                 # 저장된 스냅샷 (없으면 1회 즉석 계산 · 저장)
        postmortem = bot_report.latest_postmortem()
    except Exception as e:
        db.session.rollback()
        app.logger.warning(f"[BOTREPORT] overview: {e}")
        roi, postmortem = None, None
    try:
        veto_sc = bot_report.build_veto_scorecard()     # PR 1: AI Veto ↔ 기준선 정량 1:1 짝 비교 (DB 만)
    except Exception as e:
        db.session.rollback()
        app.logger.warning(f"[BOTREPORT] veto scorecard: {e}")
        veto_sc = None
    try:
        rls_status = bot_regime_ls.overview_status(ai_cache)   # PR 2: 섹터 롱숏 (AI) 시장별 레짐 · 스퀴즈 판정 (ai_cache 만)
    except Exception as e:
        db.session.rollback()
        app.logger.warning(f"[BOT] regime_ls status: {e}")
        rls_status = None
    return jsonify({"bots": bots, "comparison": cmp_, "ai_comparison": cmp_, "next_batch": bot_engine.next_batch_times(),
                    "ma120_regime": _ma120_regime(),
                    "can_manage": _is_toss_owner(),
                    "roi": roi, "weekly_postmortem": postmortem, "veto_scorecard": veto_sc,
                    "regime_ls_status": rls_status,
                    "strategy_version": bot_engine.STRATEGY_VERSION,
                    "strategy_version_num": bot_engine.STRATEGY_VERSION_NUM,
                    "freeze_start_date": bot_engine.FREEZE_START_DATE,
                    "intraday_status": _intraday_status(),
                    "initial_capital": bot_trader.INITIAL, "recent_runs": runs,
                    "ai_budget_limit": bot_engine.ai_budget_limit(), "kr_earnings_filter": "active",
                    "disclaimer": BOT_DISCLAIMER})


def _ma120_regime():
    """/ai-bots 국면 칩: 대표 지수(S&P 500 · KOSPI) 종가 vs 120일선 (trend_setups.regime_of — 메모리 → ai_cache, 외부 호출 0).
    → {"US": {index, above_ma120, ma120_dist_pct}, "KR": {...}} — 모르면 above_ma120 None."""
    out = {}
    for m in ("US", "KR"):
        try:
            g = trend_setups.regime_of(m) or {}
        except Exception:
            g = {}
        out[m] = {"index": g.get("index") or ("S&P 500" if m == "US" else "KOSPI"),
                  "above_ma120": g.get("above_ma120"), "ma120_dist_pct": g.get("ma120_dist_pct")}
    return out


def _killswitch_info(key, params, u=None):
    """/ai-bots 카드용 킬 스위치 상태. 대상 아니면 None. PR 1: 무상태 단계 stage(NORMAL · WARN · STOPPED) · drawdown_pct
    — 계좌 평가는 _bot_account 60초 캐시 재사용 (역대 최고 총자산 대비)."""
    if key not in bot_risk.KILL_KEYS:
        return None
    st = bot_trader.killswitch_state(key)
    stage = {"stage": "STOPPED" if st else "NORMAL", "drawdown_pct": (st or {}).get("dd_pct") or 0.0}
    if u is not None and not st:
        try:
            stage = bot_trader.killswitch_stage(key, u, total=(_bot_account(u) or {}).get("total_krw")) or stage
        except Exception:
            db.session.rollback()
    return {"active": bool(st), "dd_pct": (st or {}).get("dd_pct"), "triggered_at": (st or {}).get("triggered_at"),
            "threshold": (st or {}).get("threshold", bot_risk.kill_threshold(params)),
            "stage": stage["stage"], "drawdown_pct": stage["drawdown_pct"], "warn_pct": bot_risk.KILL_WARN_PCT}


@app.route("/api/ai-bots/<key>/killswitch/reset", methods=["POST"])
def ai_bots_killswitch_reset(key):
    """MDD 킬 스위치 수동 재가동 (소유자 전용 — 다른 봇 관리 API 와 같은 _is_toss_owner, 외부인에겐 404)."""
    if not _is_toss_owner():
        return jsonify({"error": "Not Found"}), 404
    st = BotStrategy.query.filter_by(key=key).first_or_404()
    prev = bot_trader.killswitch_reset(key)
    return jsonify({"ok": True, "key": key, "was_active": bool(prev), "previous": prev,
                    "killswitch": _killswitch_info(key, json.loads(st.params_json))})


@app.route("/api/ai-bots/chart")
def ai_bots_chart():
    """봇 4개 + KOSPI + S&P 500 수익률(%) 곡선. 기간 시작일을 0%로 맞춘다. ?period=7D|30D|90D|ALL"""
    from datetime import date as _date, timedelta as _td
    period = (request.args.get("period") or "ALL").upper()
    days = {"7D": 7, "30D": 30, "90D": 90}.get(period)
    users = bot_trader.bot_users()
    today = datetime.now(bot_engine._tz("KR")).date()
    live = [(st, users.get(st.key)) for st in _live_strategies() if users.get(st.key)]
    # sa-v203: 시작일 = 실제 스냅샷 최초일. v2 리셋으로 스냅샷은 지워졌지만 User.created_at 은 v1 생성일 그대로라
    # created_at 을 쓰면 봇은 0% 평선인데 지수만 리셋 전 구간 등락이 누적되는 비교 왜곡이 생긴다.
    bot_snaps = {st.key: AssetSnapshot.query.filter_by(user_id=u.id).order_by(AssetSnapshot.date).all() for st, u in live}
    snap_dates = [snp.date for lst in bot_snaps.values() for snp in lst]
    first = min(snap_dates) if snap_dates else today
    start = max(first, today - _td(days=days)) if days else first
    fx = _get_usd_krw_rate()
    series = []
    for st, u in live:
        init = u.initial_capital or bot_trader.INITIAL
        pts = {snp.date: snp.total_assets_krw for snp in bot_snaps[st.key]}
        if first not in pts:
            pts[first] = init                                 # 스냅샷이 늦게 시작한 봇도 first 에서 출발
        pts[today] = _bot_account(u, fx)["total_krw"]       # 마지막 점: 카드·상세와 같은 60초 스냅샷
        ordered = sorted(pts.items())
        base = next((v for d_, v in reversed(ordered) if d_ <= start), ordered[0][1])
        data = [{"date": d_.isoformat(), "return_pct": round((v / base - 1) * 100, 3)}
                for d_, v in ordered if d_ >= start]
        series.append({"key": st.key, "name": st.name, "color": BOT_COLORS.get(st.key),
                       "kind": "bot", "data": data})
    for label, sym in (("KOSPI", "^KS11"), ("S&P 500", "^GSPC")):
        hist = _fetch_benchmark_history(sym, lookback_days=max(30, (today - start).days + 10))
        # 시작일 당일(휴장일이면 직전 거래일) 종가를 0%로 — _normalize_benchmark 가 기준점이 시작일보다 앞이면
        # start 에 0% 점을 넣고 start 이후 점만 반환 (X축이 리셋일 이전으로 늘어지지 않게, sa-v203)
        data = [{"date": x["date"], "return_pct": x["return_pct"]} for x in _normalize_benchmark(hist, start.isoformat())]
        series.append({"key": label, "name": label, "color": BENCH_COLORS[label], "kind": "benchmark", "data": data})
    return jsonify({"period": period, "start": start.isoformat(), "series": series,
                    "points": max((len(s["data"]) for s in series if s["kind"] == "bot"), default=0)})


# ── 미국 23시간 2단계: 체결 대기(PENDING) 신호 야간 · 프리마켓 갭 프리뷰 (읽기 전용 — 체결 · 청산 로직 불변) ──
_GAP_PREV_PX = {}            # ticker → (ts, price)  — 기존 _fetch_current_price 결과를 60초만 재사용
_GAP_PREV_TTL = 60


def _gap_preview_price(ticker):
    now = time.time()
    hit = _GAP_PREV_PX.get(ticker)
    if hit and now - hit[0] < _GAP_PREV_TTL:
        return hit[1]
    try:
        px = _fetch_current_price(ticker)
    except Exception:
        px = None
    px = float(px) if px else None
    _GAP_PREV_PX[ticker] = (now, px)
    if len(_GAP_PREV_PX) > 300:                                   # 오래된 것부터 정리 (메모리 상한)
        for k, _ in sorted(_GAP_PREV_PX.items(), key=lambda kv: kv[1][0])[:100]:
            _GAP_PREV_PX.pop(k, None)
    return px


def _attach_gap_previews(log, params):
    """미국 야간장 · 프리마켓일 때만, PENDING 미국 신호 dict 에 gap_preview 를 붙인다 (대기 신호가 없으면 외부 호출 0)."""
    try:
        ses = us_market_session()
    except Exception:
        return
    if ses not in ("overnight", "premarket"):
        return
    for d in log:
        if d.get("status") != "PENDING" or d.get("market") != "US":
            continue
        px = _gap_preview_price(d.get("ticker"))
        try:
            d["gap_preview"] = bot_engine.compute_pending_gap_preview(d, px, ses, params) if px else None
        except Exception as e:
            app.logger.debug(f"[gap_preview] {d.get('ticker')}: {e}")
            d["gap_preview"] = None


def _us_gap_stats_14d(key):
    """최근 14일(신호일 기준) 이 봇의 미국 신호 중 갭 과열 보류 · 취소 비율 — DB 집계만 (23/5 도입 전후 추이 확인용)."""
    from datetime import timedelta as _td
    since = (datetime.now(market_hours.TZ["US"]) - _td(days=14)).date()
    from sqlalchemy import func as _f
    rows = (db.session.query(AiSignal.status, _f.count(AiSignal.id))
            .filter(AiSignal.strategy_key == key, AiSignal.market == "US", AiSignal.signal_date >= since)
            .group_by(AiSignal.status).all())
    cnt = {st_: n for st_, n in rows}
    total = sum(cnt.values())
    sk, ca = cnt.get("SKIPPED_GAP", 0), cnt.get("CANCELLED", 0)
    return {"total": total, "skipped_gap": sk, "cancelled": ca,
            "unfilled_pct": round((sk + ca) / total * 100, 1) if total else None, "since": since.isoformat()}


def _display_holding_days(sig, pos):
    """보유 포지션 화면용 보유일수: 진입(체결)일 포함 오늘(그 시장 현지 날짜)까지의 거래일 수, 진입 당일 = 1.
    표시 전용 — DB `holding_days`(배치 갱신, 청산 판정 `max_days` · `TIME_STOP` 기준)는 그대로 둔다.
    초단기는 `bot_scalp.position_meta` 의 `held_days` 와 같은 진입일(evidence `scalp_day`)을 쓴다. 실패하면 DB 값."""
    try:
        import bots.bot_scalp as bot_scalp
        import bots.intraday_bars as intraday_bars
        mk = sig.market if (sig and sig.market) else ("US" if pos.currency == "USD" else "KR")
        entry_day = sig.filled_date if (sig and sig.filled_date) else None
        if sig is not None:
            ev = bot_scalp._ev(sig)
            if ev.get("scalp_day"):
                entry_day = bot_scalp._entry_day(sig, ev)
        if not entry_day:
            return sig.holding_days if sig else None
        today = intraday_bars.local(mk).date()
        return bot_scalp.trading_days_held(mk, entry_day, today, cap=2000)
    except Exception:
        return sig.holding_days if sig else None


@app.route("/api/ai-bots/<key>")
def ai_bots_detail(key):
    if key in bot_engine.RETIRED_KEYS or key.startswith("rule_"):       # 새 규칙 봇은 /api/bots/lab
        return jsonify({"error": "retired"}), 404
    st = BotStrategy.query.filter_by(key=key).first_or_404()
    is_scalp = st.kind == "scalp"
    v2_rs = {}
    if st.kind in ("leader", "core", "b4"):            # v2: 보유 종목 현재 RS 순위 (TrendSetup DB 1회 · 시장별)
        for _m in ("KR", "US"):
            try:
                v2_rs.update(trend_setups.rs_map(_m))
            except Exception:
                db.session.rollback()
    b3_srs = (bot_engine.short_rs_ranks() or None) if st.kind == "b4" else None   # 한국 단기 RS 현재 순위 (ai_cache)
    if is_scalp:
        import bots.bot_scalp as bot_scalp
    u = bot_trader.bot_users().get(key)
    p = json.loads(st.params_json)
    fx = _get_usd_krw_rate()
    positions = []
    if u:
        for pos in BotPosition.query.filter_by(user_id=u.id, status="OPEN").all():
            sig = AiSignal.query.get(pos.signal_id)
            cur = _fetch_current_price(pos.ticker) or pos.entry_price
            value_krw = round(cur * pos.quantity * (fx if pos.currency == "USD" else 1))
            cost_krw = round(bot_trader.position_cost_krw(pos, sig, p))    # 매수 수수료 포함 (청산 손익과 같은 기준)
            positions.append({
                "ticker": pos.ticker, "name": pos.name, "currency": pos.currency, "quantity": pos.quantity,
                "entry_price": pos.entry_price, "current_price": cur,
                "return_pct": round((cur / pos.entry_price - 1) * 100, 2) if pos.entry_price else None,
                "target_price": sig.target_price if sig else None, "stop_price": sig.stop_price if sig else None,
                "to_target_pct": round((sig.target_price / cur - 1) * 100, 2) if (sig and cur and sig.target_price) else None,
                "to_stop_pct": round((sig.stop_price / cur - 1) * 100, 2) if (sig and cur and sig.stop_price) else None,
                "value_krw": value_krw, "cost_krw": cost_krw,
                "unrealized_pnl_krw": value_krw - cost_krw,                                  # 평가손익(미실현, 원화)
                "unrealized_pnl_pct": round((value_krw / cost_krw - 1) * 100, 2) if cost_krw else None,
                "filled_date": sig.filled_date.isoformat() if (sig and sig.filled_date) else None,
                "holding_days": _display_holding_days(sig, pos), "signal_id": pos.signal_id,
                "entry_source": "intraday_breakout" if (sig and sig.evidence_json and "intraday_breakout" in sig.evidence_json) else "batch",
                "entry_mode": "intraday_pullback" if (sig and sig.evidence_json and "intraday_pullback" in sig.evidence_json) else None,
                "to_low20_pct": _to_low20_pct(sig, cur) if key == "trend_long" else None,   # 📈 중장기 추세: 20일 저점까지 여유
                "low20": _exit_line(sig).get("low20") if key == "trend_long" else None,
                "scalp": bot_scalp.position_meta(sig) if (is_scalp and sig) else None,      # ⚡ 트랙 · 보유일/5일 · 트레일링 배지
                **(_v2_pos_meta(st.kind, sig, pos.ticker, cur, v2_rs, short_rs=b3_srs) if v2_rs is not None and st.kind in ("leader", "core", "b4") else {}),
                **(_regime_ls_pos_meta(sig) if st.kind == "regime_ls" else {}),
            })
    account = _bot_account(u, fx) if u else None
    if account is not None:
        _cost = sum(x["cost_krw"] for x in positions)
        account["unrealized_pnl_krw"] = sum(x["unrealized_pnl_krw"] for x in positions)   # 보유 0종목이면 0
        account["unrealized_pnl_pct"] = round(account["unrealized_pnl_krw"] / _cost * 100, 2) if _cost else 0.0
        account["cost_krw"] = _cost
    acct = {p_.signal_id: p_ for p_ in BotPosition.query.filter_by(strategy_key=key).all()}
    # 신호 사후 검증 목록: 갭 과열 보류(SKIPPED_GAP)가 많아도 실제 신호 최근 100건이 밀려나지 않게 따로 뽑아 합친다
    # (화면 기본은 보류 제외, '보류 포함' 토글로 함께 표시. 매수 기준 · Phase 4 갭 회피 통계와는 무관한 표시용)
    from sqlalchemy import or_ as _or
    _sq = AiSignal.query.filter_by(strategy_key=key)
    _gap = AiSignal.status == "SKIPPED_GAP"
    _order = (AiSignal.signal_date.desc(), AiSignal.id.desc())
    real_rows = _sq.filter(_or(AiSignal.status.is_(None), AiSignal.status != "SKIPPED_GAP")).order_by(*_order).limit(100).all()
    gap_rows = _sq.filter(_gap).order_by(*_order).limit(100).all()
    log_rows = sorted(real_rows + gap_rows, key=lambda s_: (s_.signal_date.isoformat() if s_.signal_date else "", s_.id), reverse=True)
    log = []
    for s_ in log_rows:
        d = _signal_dict(s_)
        a = acct.get(s_.id)
        d["account"] = ({"status": a.status, "quantity": a.quantity, "skip_reason": a.skip_reason,
                         "realized_pnl_krw": a.realized_pnl_krw, "pnl_pct": a.pnl_pct} if a else None)
        d["has_ai"] = bool(s_.assessment_id)
        if is_scalp:
            d["scalp"] = bot_scalp.position_meta(s_)
        log.append(d)
    _attach_gap_previews(log, p)
    try:
        gap_stats = _us_gap_stats_14d(key)
    except Exception as e:
        app.logger.debug(f"[gap_stats] {key}: {e}")
        gap_stats = None
    return jsonify({"key": st.key, "name": st.name, "emoji": st.emoji, "kind": st.kind, "use_ai": st.use_ai,
                    "signals_total": AiSignal.query.filter_by(strategy_key=key).count(),          # 보류 포함 전체 (하위 호환)
                    "signals_gap_total": _sq.filter(_gap).count(),                              # 갭 과열 보류 건수
                    "trades_total": Transaction.query.filter_by(user_id=u.id).count() if u else 0,
                    "color": BOT_COLORS.get(st.key), "summary": _bot_summary(st, p),
                    "account": account, "stats": bot_trader.stats(key),
                    "positions": positions, "signals": log, "disclaimer": BOT_DISCLAIMER,
                    "us_gap_stats_14d": gap_stats, **({"scalp_status": _scalp_status()} if is_scalp else {}),
                    **_market_slots(key, p, u.id if u else None, st.kind)})


_MARKET_SLOT_DEFAULTS = {"b4": {"KR": 5, "US": 5}, "scalp": {"KR": 4, "US": 4},
                         "core": {"KR": 3, "US": 3}, "leader": {"KR": 3, "US": 3}}


def _market_slots(key, p, user_id=None, kind=None):
    """sa-v211 상태 스트립: 시장별 보유(계좌 OPEN) · 대기(PENDING 신호) · 합계 · 슬롯 상한 (DB 조회만).
    보유는 BotPosition(user_id, OPEN) — currency USD 면 US, 그 외 KR. 실패하면 0 으로."""
    active = {"KR": 0, "US": 0}
    pending = {"KR": 0, "US": 0}
    try:
        if user_id:
            for cur, n in (db.session.query(BotPosition.currency, db.func.count(BotPosition.id))
                           .filter(BotPosition.user_id == user_id, BotPosition.status == "OPEN")
                           .group_by(BotPosition.currency).all()):
                active["US" if cur == "USD" else "KR"] += int(n)
        for m, n in (db.session.query(AiSignal.market, db.func.count(AiSignal.id))
                     .filter(AiSignal.strategy_key == key, AiSignal.status == "PENDING")
                     .group_by(AiSignal.market).all()):
            pending["US" if m == "US" else "KR"] += int(n)
    except Exception as e:
        print(f"[ai-bots] market slots {key}: {e}")
    if kind is None:
        st = BotStrategy.query.filter_by(key=key).first()
        kind = st.kind if st else None
    mmp = (p.get("risk") or {}).get("market_max_positions") or _MARKET_SLOT_DEFAULTS.get(kind) or {"KR": 5, "US": 5}
    return {"active_by_market": active, "pending_by_market": pending,
            "open_by_market": {k: active[k] + pending[k] for k in ("KR", "US")},
            "market_max_positions": {k: int(v) for k, v in mmp.items()}}


def _b3_slots(key, p, user_id=None):
    """sa-v210 호환 별칭."""
    return _market_slots(key, p, user_id, "b4")


def _scalp_daily():
    """overview 용 초단기 모멘텀 슬롯 · 누적 MDD 요약 (DB · 메모리만, 감시 목록 없음). 실패하면 None."""
    try:
        import bots.bot_scalp as bot_scalp
        return bot_scalp.daily_summary()
    except Exception as e:
        db.session.rollback()
        app.logger.warning(f"[SCALP] daily: {e}")
        return None


def _scalp_status():
    """초단기 모멘텀 실시간 상태 (DB · 메모리만). 실패해도 상세 응답은 살린다."""
    try:
        import bots.bot_scalp as bot_scalp
        return bot_scalp.status()
    except Exception as e:
        db.session.rollback()
        app.logger.warning(f"[SCALP] status: {e}")
        return None



_BOT_SIG_RE = re.compile(r"신호 #(\d+)")


@app.route("/api/stock/<path:ticker>/earnings")
def stock_earnings(ticker):
    """다음 실적 발표일 · 최근 4~8분기 어닝 서프라이즈 (yfinance, 6시간 캐시 · 실패 15분). 자료 없으면 {"available": false}."""
    t = (ticker or "").strip().upper()
    try:
        return jsonify(earnings_mod.get_earnings(t))
    except Exception as e:
        app.logger.warning(f"[earnings] {t}: {str(e)[:80]}")
        return jsonify({"available": False, "reason": "error"})


@app.route("/api/stock/<path:ticker>/short")
def stock_kr_short(ticker):
    """국내 보통주 공매도 순보유잔고 비중 · 거래대금 비중 (KRX, 2시간 캐시 · 실패 5분). 해외·우선주는 {"available": false}."""
    t = (ticker or "").strip().upper()
    try:
        return jsonify(kr_short.get_short(t))
    except Exception as e:
        app.logger.warning(f"[kr_short] {t}: {str(e)[:80]}")
        return jsonify({"available": False, "reason": "error"})


@app.route("/api/stock/<path:ticker>/insider")
def stock_insider(ticker):
    """종목 상세 '최근 내부자 거래' (최근 90일, 최대 8건). 정상 6시간 · 실패 15분 음성 캐시 · 외부 요청 타임아웃 4초.
    한국: OpenDART elestock.json — 추정 1억 원 이상 또는 지분율 0.05%p 이상 매수·매도.
    미국: yfinance insider_transactions — 매수 전부 + 매도는 $1M 이상 또는 14일 안 2명 이상 집중 매도,
          여기에 공시 레이더(SEC Form 4)가 저장한 '보유 10% 이상 처분' 등 매도 신고를 더한다.
    → {"available", "market", "items":[{date, side, who, role, shares, value, value_text, rate_delta, rate, reasons, url}], "source"}"""
    from datetime import date
    from analysis import insider as _ins
    t = (ticker or "").strip().upper()[:30]
    kr = t.endswith((".KS", ".KQ"))
    try:
        if kr:
            key = os.environ.get("DART_API_KEY", "").strip()
            cc = _load_dart_corp_codes().get(t.split(".")[0]) if key else None
            if not cc:
                return jsonify({"available": False, "market": "KR", "reason": "no_dart" if not key else "no_corp", "items": []})
            rows = _ins.cached(f"kr:{t}", lambda: _ins.kr_fetch_rows(key, cc, requests.get))
            if rows is None:
                return jsonify({"available": False, "market": "KR", "reason": "error", "items": []})
            items = _ins.kr_recent_from_rows(rows, price=_disc_kr_prices().get(t))
            return jsonify({"available": bool(items), "market": "KR", "items": items, "source": "OpenDART 임원·주요주주 소유보고",
                            "rule": "추정 1억 원 이상 또는 지분율 0.05%p 이상"})
        if not re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,9}", t):
            return jsonify({"available": False, "market": "US", "items": []})

        def _us():
            import concurrent.futures as _cf
            with _cf.ThreadPoolExecutor(max_workers=1) as ex:     # yfinance 는 타임아웃 인자가 없어 4초로 묶는다
                return _ins.us_recent_from_df(ex.submit(lambda: yf.Ticker(t).insider_transactions).result(timeout=_ins.DETAIL_TIMEOUT))
        items = _ins.cached(f"us:{t}", _us)
        if items is None:
            items = []
        items = [dict(x, who=disclosures._name_order(x["who"])) for x in items]   # 'TETER TIMOTHY S' → 'Timothy S Teter' (레이더와 같은 표기)
        # 공시 레이더 SEC Form 4 매도(보유 10% 처분 등) 중 yfinance 목록에 ±4일(신고는 거래 후 영업일 2일 안) 매도가 없는 것만 더한다
        try:
            for e in disclosures.query("US", "insider_sell", t, 30, 10):
                d = (e.get("disclosed_at") or "")[:10]
                if d and not any(x["side"] == "sell" and abs((date.fromisoformat(x["date"]) - date.fromisoformat(d)).days) <= 4 for x in items):
                    items.append({"date": d, "side": "sell", "who": (e.get("summary") or "").split(" · ")[0][:80] or "내부자",
                                  "role": "", "shares": None, "value": None, "value_text": "", "rate_delta": None, "rate": None,
                                  "reasons": [(e.get("summary") or "").split(" — ")[-1][:80]] if " — " in (e.get("summary") or "") else [],
                                  "url": e.get("source_url")})
        except Exception:
            db.session.rollback()
        items.sort(key=lambda x: x["date"], reverse=True)
        items = items[:_ins.DETAIL_LIMIT]
        return jsonify({"available": bool(items), "market": "US", "items": items, "source": "SEC Form 4 (yfinance)",
                        "rule": "매수 전부 · 매도는 $1M 이상, 보유 10% 이상 처분, 14일 내 2명 이상 집중 매도"})
    except Exception as e:
        app.logger.warning(f"[insider] {t}: {str(e)[:80]}")
        return jsonify({"available": False, "reason": "error", "items": []})


@app.route("/api/stock/<path:ticker>/flow")
def stock_flow(ticker):
    """국내 종목 외국인·기관·개인 수급 (최근 20거래일, 30분 캐시). 해외 종목은 {"available": false}."""
    t = (ticker or "").strip().upper()
    try:
        return jsonify(kr_flow.get_flow(t))
    except Exception as e:
        app.logger.warning(f"[flow] {t}: {str(e)[:80]}")
        return jsonify({"available": False, "reason": "error"})


@app.route("/api/stock-bots/<path:ticker>")
def stock_bots(ticker):
    """종목 상세의 'AI 봇 현황' 미니 카드. 이 종목을 지금 보유 중이거나 최근 7일 안에 신호를 낸 봇만.
    DB만 읽는다(시세 조회 없음). 수익률은 화면이 분석 현재가로 계산한다."""
    from datetime import timedelta as _td
    ticker = (ticker or "").strip().upper()[:30]
    if not ticker:
        return jsonify({"ticker": ticker, "bots": []})
    since = datetime.utcnow() - _td(days=7)
    open_pos = {p.strategy_key: p for p in BotPosition.query.filter_by(ticker=ticker, status="OPEN").all()}
    recent = {}
    for sg in (AiSignal.query.filter(AiSignal.ticker == ticker, AiSignal.created_at >= since)
               .order_by(AiSignal.created_at.desc(), AiSignal.id.desc()).all()):
        recent.setdefault(sg.strategy_key, sg)
    keys = set(open_pos) | set(recent)
    bots = []
    for st in _live_strategies():
        if st.key not in keys:
            continue
        pos = open_pos.get(st.key)
        sig = AiSignal.query.get(pos.signal_id) if pos else recent.get(st.key)
        bots.append({
            "key": st.key, "name": st.name, "emoji": st.emoji, "color": BOT_COLORS.get(st.key),
            "holding": ({"entry_price": pos.entry_price, "quantity": pos.quantity, "currency": pos.currency,
                         "opened_at": pos.opened_at.isoformat() + "Z" if pos.opened_at else None} if pos else None),
            "signal": ({"id": sig.id, "side": sig.side, "status": sig.status, "signal_date": sig.signal_date.isoformat() if sig.signal_date else None,
                        "entry_price": sig.entry_price, "target_price": sig.target_price, "stop_price": sig.stop_price,
                        "pnl_pct": sig.pnl_pct} if sig else None),
        })
    if rule_launch.launched():                    # 규칙 봇은 아레나 계좌의 보유로
        bots += [{"key": rule_launch.slug(k), "name": rule_view.T.NAMES[k], "emoji": "", "color": BOT_COLORS.get(rule_view.OLD[k]), "signal": None,
                  "holding": {"entry_price": a, "quantity": n, "currency": "KRW" if ticker.endswith((".KS", ".KQ")) else "USD", "opened_at": d}}
                 for k, n, a, d in rule_launch.holding(ticker)]
    return jsonify({"ticker": ticker, "bots": bots})


@app.route("/api/ai-bots/<key>/trades")
def ai_bots_trades(key):
    """봇 계좌의 실제 체결 내역 (모의투자 거래 내역 테이블 재사용). 최신순.
    ?side=all|buy|sell &page=1 &per=20 (최대 100)"""
    BotStrategy.query.filter_by(key=key).first_or_404()
    u = bot_trader.bot_users().get(key)
    side = (request.args.get("side") or "all").lower()
    try:
        page = max(1, int(request.args.get("page", 1)))
        per = max(1, min(100, int(request.args.get("per", 20))))
    except ValueError:
        page, per = 1, 20
    if not u:
        return jsonify({"items": [], "page": page, "has_more": False, "counts": {"all": 0, "buy": 0, "sell": 0}})
    base = Transaction.query.filter_by(user_id=u.id)
    counts = {"all": base.count(), "buy": base.filter_by(type="buy").count(), "sell": base.filter_by(type="sell").count()}
    q = base.filter_by(type=side) if side in ("buy", "sell") else base
    rows = q.order_by(Transaction.timestamp.desc(), Transaction.id.desc()).offset((page - 1) * per).limit(per + 1).all()
    has_more = len(rows) > per
    rows = rows[:per]
    # 거래 메모의 "신호 #id" 로 신호·포지션을 찾아 사유와 수수료 반영 손익을 붙인다
    sig_ids = {int(m.group(1)) for r in rows for m in [_BOT_SIG_RE.search(r.note or "")] if m}
    sigs = {x.id: x for x in AiSignal.query.filter(AiSignal.id.in_(sig_ids)).all()} if sig_ids else {}
    poss = {x.signal_id: x for x in BotPosition.query.filter(BotPosition.signal_id.in_(sig_ids)).all()} if sig_ids else {}
    items = []
    for r in rows:
        m = _BOT_SIG_RE.search(r.note or "")
        sid = int(m.group(1)) if m else None
        sig, pos = sigs.get(sid), poss.get(sid)
        fee_rate = (r.fee_krw / r.amount_krw * 100) if r.amount_krw else None
        it = {
            "id": r.id, "time": r.timestamp.isoformat() + "Z" if r.timestamp else None, "side": r.type,
            "ticker": r.ticker, "name": r.name, "currency": r.currency, "quantity": r.quantity, "price": r.price,
            "exchange_rate": r.exchange_rate, "amount_krw": round(r.amount_krw or 0), "fee_krw": round(r.fee_krw or 0),
            "fee_pct": round(fee_rate, 3) if fee_rate is not None else None,
            "signal_id": sid, "has_ai": bool(sig and sig.assessment_id),
        }
        if r.type == "sell":
            if pos and pos.status == "CLOSED" and pos.realized_pnl_krw is not None:
                # 매수·매도 수수료까지 반영한 원화 손익 (봇 성적표와 같은 기준)
                it["realized_pnl_krw"], it["pnl_pct"], it["pnl_basis"] = round(pos.realized_pnl_krw), pos.pnl_pct, "net"
            else:
                cost = (r.amount_krw or 0) - (r.realized_pnl_krw or 0)
                it["realized_pnl_krw"] = round(r.realized_pnl_krw or 0)
                it["pnl_pct"] = round((r.realized_pnl_krw or 0) / cost * 100, 2) if cost else None
                it["pnl_basis"] = "gross"
            it["exit_status"] = sig.status if sig else None
            it["exit_reason"] = sig.status_reason if sig else None          # 하위 호환: 상태 사유 문구
            # sa-v224 초단기 세부 청산 사유(EOD_LOSS_CUT · AI_EOD_EXIT · BREAKEVEN_STOP 등) — 신호 사후 검증 배지와 1:1
            it["scalp_exit_reason"] = _scalp_exit_reason(sig) if sig else None
            it["holding_days"] = sig.holding_days if sig else None
        else:
            it["realized_pnl_krw"] = None          # 매수는 실현손익 없음 (화면은 거래금액 표시)
        items.append(it)
    return jsonify({"items": items, "page": page, "per": per, "has_more": has_more, "side": side, "counts": counts})



# ── 웹 푸시 (PWA 모바일·브라우저 알림) ─────────────────────────────────────────
@app.route("/api/push/vapid-public-key")
def push_vapid_public_key():
    """푸시 켜짐 여부와 공개키. 로그인했다면 등록된 기기 수도."""
    ok, reason = webpush.status()
    out = {"enabled": ok, "public_key": webpush.public_key() if ok else None, "reason": None if ok else reason}
    if current_user.is_authenticated:
        out["devices"] = [{"device": r.user_agent, "created_at": r.created_at.isoformat() + "Z" if r.created_at else None}
                          for r in PushSubscription.query.filter_by(user_id=current_user.id).all()]
    if not ok:
        out["reason"] = "서버에 푸시 알림이 아직 설정되지 않았습니다"   # 상세 원인(키·라이브러리)은 소유자 진단 화면에서
    return jsonify(out)


@app.route("/api/push/subscribe", methods=["POST"])
@login_required
def push_subscribe():
    """현재 기기의 PushSubscription.toJSON() 저장 (같은 기기면 갱신)."""
    if not webpush.enabled():
        return jsonify({"error": "서버에 푸시 알림이 설정되지 않았습니다"}), 503
    body = request.get_json(silent=True) or {}
    row, err = webpush.save_subscription(current_user.id, body.get("subscription") or body,
                                         request.headers.get("User-Agent", ""))
    if err:
        return jsonify({"error": err}), 400
    return jsonify({"ok": True, "device": row.user_agent,
                    "devices": PushSubscription.query.filter_by(user_id=current_user.id).count()})


@app.route("/api/push/unsubscribe", methods=["POST"])
@login_required
def push_unsubscribe():
    body = request.get_json(silent=True) or {}
    n = webpush.remove_subscription(current_user.id, body.get("endpoint"))
    return jsonify({"ok": True, "removed": n})


@app.route("/api/push/test", methods=["POST"])
@login_required
def push_test():
    """내 등록 기기 전체로 테스트 푸시 1건."""
    if not webpush.enabled():
        return jsonify({"error": "서버에 푸시 알림이 설정되지 않았습니다"}), 503
    if not PushSubscription.query.filter_by(user_id=current_user.id).count():
        return jsonify({"error": "이 계정에 푸시를 켠 기기가 없습니다"}), 400
    r = webpush.send_to_user(current_user.id, {
        "title": "StockAnalyzer 테스트 알림",
        "body": "푸시 알림이 정상적으로 연결됐어요. AI 봇 신호가 나오면 이렇게 알려 드립니다.",
        "url": "/ai-bots", "tag": "push-test"})
    return jsonify({"ok": r["sent"] > 0, **r})




# ── 내 종목 맞춤 알림 API (stock_alerts.py) ─────────────────────────────────────────
_ALERT_TICKER_RE = re.compile(r"^[A-Z0-9][A-Z0-9.\-^=]{0,19}$")


def _alert_push_state():
    ok, _ = webpush.status()
    return {"enabled": ok, "devices": PushSubscription.query.filter_by(user_id=current_user.id).count()}


@app.route("/api/alerts/rules", methods=["GET", "POST", "DELETE"])
@login_required
def alert_rules():
    """GET: 내 알림 규칙 전체 · POST: 한 종목 규칙 저장(전체 덮어쓰기, 없으면 생성) · DELETE: ?ticker= 삭제."""
    if request.method == "GET":
        rows = (StockAlertRule.query.filter_by(user_id=current_user.id)
                .order_by(StockAlertRule.enabled.desc(), StockAlertRule.updated_at.desc()).all())
        return jsonify({"rules": [stock_alerts.rule_dict(r) for r in rows], "push": _alert_push_state()})
    if request.method == "DELETE":
        return alert_rule_one((request.args.get("ticker") or (request.get_json(silent=True) or {}).get("ticker") or ""))
    body = request.get_json(silent=True) or {}
    return _alert_save(body.get("ticker"), body, partial=False)


def _alert_save(ticker, body, partial):
    t = (ticker or "").strip().upper()
    if not _ALERT_TICKER_RE.match(t):
        return jsonify({"error": "종목 코드가 올바르지 않습니다"}), 400
    r = StockAlertRule.query.filter_by(user_id=current_user.id, ticker=t).first()
    if r is None:
        if partial:
            return jsonify({"error": "이 종목에 설정된 알림이 없습니다"}), 404
        if StockAlertRule.query.filter_by(user_id=current_user.id).count() >= stock_alerts.MAX_RULES_PER_USER:
            return jsonify({"error": f"알림은 종목 {stock_alerts.MAX_RULES_PER_USER}개까지 설정할 수 있어요"}), 400
        r = StockAlertRule(user_id=current_user.id, ticker=t, stock_name=t, enabled=True)
        db.session.add(r)
    try:
        stock_alerts.apply_fields(r, body, partial=partial)
    except ValueError as e:
        db.session.rollback()
        return jsonify({"error": str(e)}), 400
    if not stock_alerts.has_condition(r) and not partial:
        db.session.rollback()
        return jsonify({"error": "알림 조건을 하나 이상 켜 주세요"}), 400
    try:
        db.session.commit()
    except Exception:
        db.session.rollback()                              # 같은 종목을 동시에 저장한 경우 (유니크)
        return jsonify({"error": "잠시 후 다시 시도해 주세요"}), 409
    return jsonify({"ok": True, "rule": stock_alerts.rule_dict(r), "push": _alert_push_state()})


@app.route("/api/alerts/rules/<path:ticker>", methods=["GET", "POST", "DELETE"])
@login_required
def alert_rule_one(ticker):
    """GET: 한 종목 규칙(없으면 rule: null) · POST: 일부 항목만 수정(on/off 토글 등) · DELETE: 삭제."""
    t = (ticker or "").strip().upper()
    if request.method == "POST":
        return _alert_save(t, request.get_json(silent=True) or {}, partial=True)
    r = StockAlertRule.query.filter_by(user_id=current_user.id, ticker=t).first()
    if request.method == "GET":
        return jsonify({"rule": stock_alerts.rule_dict(r) if r else None, "push": _alert_push_state()})
    if not r:
        return jsonify({"ok": True, "removed": 0})
    db.session.delete(r)
    db.session.commit()
    return jsonify({"ok": True, "removed": 1})


@app.route("/api/alerts/logs")
@login_required
def alert_logs():
    rows = (StockAlertLog.query.filter_by(user_id=current_user.id)
            .filter(~StockAlertLog.rule_type.like("trend_%"))        # 추세 알림(trend_alerts)은 종목 규칙 기록이 아님 (요약의 ticker 는 시장)
            .order_by(StockAlertLog.fired_at.desc(), StockAlertLog.id.desc()).limit(20).all())
    return jsonify({"logs": [stock_alerts.log_dict(g) for g in rows]})


@app.route("/api/alerts/test", methods=["POST"])
@login_required
def alert_test():
    """로그인한 본인 기기 전체로 테스트 푸시 1건 (배포 후 실기 확인용)."""
    if not webpush.enabled():
        return jsonify({"error": "서버에 푸시 알림이 설정되지 않았습니다"}), 503
    if not PushSubscription.query.filter_by(user_id=current_user.id).count():
        return jsonify({"error": "이 계정에 푸시를 켠 기기가 없습니다. 먼저 '이 기기에서 알림 받기'를 눌러 주세요"}), 400
    r = webpush.send_to_user(current_user.id, {
        "title": "🔔 내 종목 알림 테스트",
        "body": "목표가·손절가·RSI·공시·실적 알림이 이렇게 도착해요. 누르면 내 알림 화면으로 이동합니다.",
        "url": "/portfolio?tab=alerts", "tag": "stock-alert-test"})
    return jsonify({"ok": r["sent"] > 0, **r})


# ── 스크리너 · 종목 비교 ─────────────────────────────────────────────────────────
@app.route("/screener")
def screener_page():
    return render_template("screener.html")


@app.route("/api/screener/theme-news")
def screener_theme_news():
    """테마 뉴스 급증 레이더 (DB 만, 요청 중 외부 호출 0). ?market=KR|US|ALL(기본 KR) · ?sort=ratio|count|sector"""
    market = (request.args.get("market") or "KR").upper()
    market = market if market in ("KR", "US", "ALL") else "KR"
    sort = (request.args.get("sort") or "ratio").lower()
    sort = sort if sort in ("ratio", "count", "sector") else "ratio"
    try:
        items = theme_news.board(market, sort)
    except Exception as e:
        db.session.rollback()
        app.logger.warning(f"[THEME] board: {e}")
        items = []
    try:
        muse_briefing.sns_tags_for_themes(items)          # 시황 브리핑 SNS 항목과 겹치면 sns_badge (캐시 · DB 만)
    except Exception as e:
        db.session.rollback()
        app.logger.warning(f"[MUSE] sns_badge: {e}")
    st = theme_news.status()
    return jsonify({"market": market, "sort": sort, "themes": items, "updated_at": max((x.get("updated_at") or "" for x in items), default=None) or None,
                    "source": "google_rss", "google_backoff": st["google_backoff"],
                    "refresh_hours": round(theme_news.THEME_REFRESH / 3600, 1)})


@app.route("/api/screener/muse-briefing", methods=["POST"])
def screener_muse_briefing_ingest():
    """시황 브리핑 Webhook 수신. Authorization: Bearer <MUSE_WEBHOOK_TOKEN>. 토큰 미설정 503 · 불일치 401 · 형식 오류 400."""
    token = os.environ.get("MUSE_WEBHOOK_TOKEN") or ""
    if not token:
        return jsonify({"ok": False, "error": "webhook disabled"}), 503
    auth = request.headers.get("Authorization") or ""
    given = auth[7:].strip() if auth[:7].lower() == "bearer " else ""
    if not given or not hmac.compare_digest(given.encode("utf-8"), token.encode("utf-8")):
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    if (request.content_length or 0) > 256 * 1024:
        return jsonify({"ok": False, "error": "payload too large"}), 413
    payload = request.get_json(silent=True)
    try:
        res, err = muse_briefing.ingest(payload)
    except Exception as e:
        db.session.rollback()
        app.logger.warning(f"[MUSE] ingest: {type(e).__name__}: {e}")
        return jsonify({"ok": False, "error": "save failed"}), 500
    if err:
        return jsonify({"ok": False, "error": err}), 400
    return jsonify(res)


@app.route("/api/screener/muse-briefing")
def screener_muse_briefing():
    """시황 브리핑 조회 (공개, 캐시 · DB 만). ?date=YYYY-MM-DD&slot=kr_pre|…&view=brief|sns"""
    view = (request.args.get("view") or "brief").lower()
    try:
        if view == "sns":
            return jsonify(dict(muse_briefing.get_sns_feed(48), view="sns"))
        d = request.args.get("date") or None
        if d is not None:
            try:
                d = datetime.strptime(d, "%Y-%m-%d").date().isoformat()
            except ValueError:
                d = None
        slot = request.args.get("slot")
        slot = slot if slot in muse_briefing.SLOT_KEYS else None
        return jsonify(dict(muse_briefing.get_briefing(d, slot), view="brief"))
    except Exception as e:
        db.session.rollback()
        app.logger.warning(f"[MUSE] get: {type(e).__name__}: {e}")
        return jsonify({"available": False, "view": view, "items": [], "slots": [muse_briefing.SLOT_META[k] for k in muse_briefing.SLOT_KEYS],
                        "slots_status": []})


_PM_REFRESH = {"at": 0.0}


@app.route("/api/screener/premarket-news")
def screener_premarket_news():
    """장전 뉴스 브리핑 (ai_cache 만, 요청 중 외부 호출 0). 오늘 것이 없으면 가장 최근 거래일 브리핑."""
    try:
        p = premarket_news.latest()
    except Exception as e:
        db.session.rollback()
        app.logger.warning(f"[PREMARKET] latest: {e}")
        p = None
    today = datetime.now(premarket_news.KST)
    can_refresh = bool(current_user.is_authenticated and _is_toss_owner())
    if not p:
        return jsonify({"available": False, "today": str(today.date()), "ready_at": "08:40", "can_refresh": can_refresh})
    return jsonify(dict(p, available=True, today=str(today.date()), ready_at="08:40", can_refresh=can_refresh))


@app.route("/api/screener/premarket-news/refresh", methods=["POST"])
@login_required
def screener_premarket_news_refresh():
    """소유자 전용: 지금 장전 뉴스 브리핑 1회 생성 (DB 헤드라인 · 공시 + AI 1회, RSS 보충 없음). 60초에 1번."""
    if not _is_toss_owner():
        return jsonify({"error": "권한이 없습니다"}), 403
    if time.time() - _PM_REFRESH["at"] < 60:
        return jsonify({"ok": False, "error": "잠시 뒤 다시 시도해 주세요 (60초에 1번)."}), 429
    _PM_REFRESH["at"] = time.time()
    body = request.get_json(silent=True) or {}
    now_kst = datetime.now(premarket_news.KST)
    day = now_kst.date()
    if not market_hours.is_trading_day("KR", day) or (now_kst.hour, now_kst.minute) < premarket_news.READY_AT:
        day = market_hours.prev_trading_day("KR", day)      # 주말 · 08:40 전에는 직전 거래일 브리핑을 다시 만든다
    try:
        p = premarket_news.generate(day, now_kst, push=bool(body.get("push")))
    except Exception as e:
        db.session.rollback()
        app.logger.warning(f"[PREMARKET] refresh: {e}")
        return jsonify({"ok": False, "error": str(e)[:200]}), 500
    return jsonify({"ok": True, "date": p["date"], "mode": p["mode"], "items": p["items_total"],
                    "triple": p["triple_count"], "pushed": p.get("pushed", 0)})


@app.route("/api/screener/meta")
def screener_meta():
    return jsonify({"presets": screener.presets(), "sectors": screener.sectors(), "coverage": screener.coverage("ALL"),
                    "sorts": [{"key": "fundamental", "name": "펀더멘탈 점수"}, {"key": "change_pct", "name": "등락률"},
                              {"key": "upside_pct", "name": "목표가 상승여력"}, {"key": "volume_ratio", "name": "거래량 배수"},
                              {"key": "market_cap", "name": "시가총액"}, {"key": "trend", "name": "추세 점수"},
                              {"key": "rsi", "name": "RSI"}, {"key": "per", "name": "PER"}]})


@app.route("/api/screener")
def screener_api():
    """스냅샷 DB 쿼리만으로 필터·정렬. market, preset, sector, min_fundamental, min_rsi, max_rsi, max_per,
    min_upside, sort_by, order, limit"""
    t0 = time.time()
    out = screener.query(request.args)
    out["live"] = _screener_live_overlay(out.get("items") or [])
    out["took_ms"] = round((time.time() - t0) * 1000, 1)
    return jsonify(out)


SCREENER_LIVE_MAX = 60


def _screener_live_overlay(items):
    """필터·정렬은 DB 스냅샷 그대로, 반환되는 상위 60종목 중 장이 열린 시장 종목의 현재가·등락률만
    토스 실시간(20초 공용 캐시)으로 덧씌운다. 등락률은 스냅샷에서 구한 전일 종가 대비. → {count, at}"""
    open_m = {m for m in ("KR", "US") if _session_open(m)}
    targets = [it for it in items[:SCREENER_LIVE_MAX] if it.get("market") in open_m]
    if not targets:
        return {"count": 0}
    try:
        got = toss_api.get_prices_cached([it["ticker"] for it in targets])
    except Exception:
        got = {}
    if not got:
        return {"count": 0}
    prevs = prev_closes_today(list(got))
    n = 0
    for it in targets:
        info = got.get(it["ticker"])
        if not info or not info.get("price"):
            continue
        p = float(info["price"])
        chg = toss_api.change_pct(p, prevs.get(it["ticker"]), info)
        if chg is None:
            continue
        if it.get("price") and it.get("market_cap"):
            it["market_cap"] = it["market_cap"] * p / it["price"]
        it["price"], it["change_pct"], it["live"] = p, chg, True
        n += 1
    return {"count": n, "at": datetime.utcnow().isoformat() + "Z"}


_COMPARE_TICKER_RE = re.compile(r"^[A-Z0-9.\-^=]{1,30}$")


@app.route("/api/compare")
def compare_api():
    """?tickers=005930.KS,000660.KS (최대 3개)"""
    raw = [t.strip().upper() for t in (request.args.get("tickers") or "").split(",") if t.strip()]
    tickers = [t for t in raw if _COMPARE_TICKER_RE.match(t)][:3]
    if not tickers:
        return jsonify({"error": "비교할 종목을 1~3개 골라 주세요"}), 400
    t0 = time.time()
    out = screener.compare(tickers)
    out["took_ms"] = round((time.time() - t0) * 1000)
    return app.response_class(json.dumps(out, cls=NumpyEncoder, ensure_ascii=False), mimetype="application/json")


if __name__ == "__main__":
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1", host="0.0.0.0", port=5000)
