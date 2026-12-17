"""환경변수 로드. 비밀 값은 repr · 로그에 나오지 않게 field(repr=False) 로 둔다."""
import os
from dataclasses import dataclass, field

KIS_REST_BASE = "https://openapi.koreainvestment.com:9443"     # 시세 전용 키는 항상 실전 도메인 (주문 없음)
KIS_WS_URL = "ws://ops.koreainvestment.com:21000"              # 실전 WS (평문 — approval_key 로그 금지)

_PLACEHOLDER_PREFIX = "<"


def _b(v, default=False):
    if v is None or str(v).strip() == "":
        return default
    return str(v).strip().lower() in ("1", "true", "yes", "y", "on")


def _s(v):
    v = (v or "").strip()
    return "" if v.startswith(_PLACEHOLDER_PREFIX) else v     # .env.example 자리표시자를 그대로 복사한 경우 = 미설정


REST_ORDERBOOK_RATE = 3.0     # 주문 직전 호가 (초당) — PR 1 실측 ~5.5/s 에서 EGW00201
REST_POLL_RATE = 2.0          # 2티어 폴링 (초당) — 합계 5.0/s


def _rate(v, default, hi):
    try:
        r = float(str(v).strip())
        return r if 0 < r <= hi else default
    except (TypeError, ValueError):
        return default


def _port(v, default):
    try:
        p = int(str(v).strip())
        return p if 0 < p < 65536 else default
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True)
class Config:
    kis_app_key: str = field(default="", repr=False)
    kis_app_secret: str = field(default="", repr=False)
    shared_secret: str = field(default="", repr=False)
    main_vm_nudge_url: str = ""
    bind_host: str = "0.0.0.0"
    bind_port: int = 8001
    us_realtime_verified: bool = False
    allowed_main_vm_ip: str = ""
    token_cache_path: str = "~/.arena_worker/kis_token.json"
    rest_base: str = KIS_REST_BASE
    ws_url: str = KIS_WS_URL
    rest_orderbook_rate: float = REST_ORDERBOOK_RATE
    rest_poll_rate: float = REST_POLL_RATE

    @property
    def kis_enabled(self):
        return bool(self.kis_app_key and self.kis_app_secret)

    def secrets(self):
        """로그 마스킹용 — 비어 있지 않은 비밀 값 목록."""
        return [s for s in (self.kis_app_key, self.kis_app_secret, self.shared_secret) if s]


def load(env=None):
    e = os.environ if env is None else env
    return Config(
        kis_app_key=_s(e.get("KIS_QUOTE_APP_KEY")),
        kis_app_secret=_s(e.get("KIS_QUOTE_APP_SECRET")),
        shared_secret=_s(e.get("INTERNAL_SHARED_SECRET")),
        main_vm_nudge_url=_s(e.get("MAIN_VM_NUDGE_URL")),
        bind_host=_s(e.get("WORKER_BIND_HOST")) or "0.0.0.0",
        bind_port=_port(e.get("WORKER_BIND_PORT"), 8001),
        us_realtime_verified=_b(e.get("KIS_US_REALTIME_VERIFIED"), False),
        allowed_main_vm_ip=_s(e.get("ALLOWED_MAIN_VM_IP")),
        token_cache_path=_s(e.get("KIS_TOKEN_CACHE_PATH")) or "~/.arena_worker/kis_token.json",
        rest_orderbook_rate=_rate(e.get("KIS_REST_ORDERBOOK_RATE"), REST_ORDERBOOK_RATE, 5.0),
        rest_poll_rate=_rate(e.get("KIS_REST_POLL_RATE"), REST_POLL_RATE, 5.0),
    )


def redact(text, secrets):
    """에러 문자열에서 비밀 값을 가린다 (토큰 · approval_key 도 호출 쪽이 secrets 에 넣어 넘김)."""
    s = str(text)
    for v in secrets or ():
        if v and len(v) >= 4:
            s = s.replace(v, "***")
    return s[:300]
