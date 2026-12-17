"""1번 ↔ 2번 VM 사설망 양방향 HMAC-SHA256 인증.

헤더:
  X-Internal-Ts   송신 Unix 시각(초, 정수). 수신 시각과 ±30초 넘게 차이 나면 거절.
  X-Internal-Seq  송신측 Lock 으로 보호된 밀리초 단조 증가 정수 = max(now_ms, last_seq + 1).
                  수신측은 순서 역행(멀티스레드 송신)은 허용하고, 최근 60초 안에 이미 본 seq 만 거절.
  X-Internal-Sig  hex(HMAC-SHA256(secret, f"{ts}:{seq}:{METHOD}:{path}:{sha256(body)}"))
                  path 는 쿼리 문자열 포함 원문 (예: "/internal/quote?ticker=005930.KS&need_orderbook=0").

검증 실패 사유 문자열에는 비밀 값 · 서명 값을 넣지 않는다.
"""
import hashlib
import hmac
import threading
import time
from collections import deque

H_TS = "X-Internal-Ts"
H_SEQ = "X-Internal-Seq"
H_SIG = "X-Internal-Sig"

MAX_SKEW_SEC = 30
DEDUP_WINDOW_SEC = 60
DEDUP_MAX = 200_000          # 메모리 상한 (60초 안 요청이 이보다 많으면 가장 오래된 것부터 버림)


def body_sha256(body):
    return hashlib.sha256(body or b"").hexdigest()


def canonical(ts, seq, method, path, body):
    return f"{int(ts)}:{int(seq)}:{str(method).upper()}:{path}:{body_sha256(body)}"


def sign(secret, ts, seq, method, path, body=b""):
    if not secret:
        raise ValueError("shared secret not configured")
    msg = canonical(ts, seq, method, path, body).encode("utf-8")
    return hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()


class Signer:
    """송신측. seq 는 Lock 안에서 max(now_ms, last + 1) — 같은 ms 에 여러 스레드가 보내도 겹치지 않는다."""

    def __init__(self, secret, clock=time.time):
        self._secret = secret
        self._clock = clock
        self._lock = threading.Lock()
        self._last = 0

    def next_seq(self, now=None):
        now_ms = int((self._clock() if now is None else now) * 1000)
        with self._lock:
            self._last = max(now_ms, self._last + 1)
            return self._last

    def headers(self, method, path, body=b"", now=None):
        now = self._clock() if now is None else now
        ts = int(now)
        seq = self.next_seq(now)
        return {
            H_TS: str(ts),
            H_SEQ: str(seq),
            H_SIG: sign(self._secret, ts, seq, method, path, body),
        }


class Verifier:
    """수신측. verify() → (ok: bool, reason: str). reason 은 로그용 짧은 코드."""

    def __init__(self, secret, allowed_ip="", clock=time.time,
                 max_skew=MAX_SKEW_SEC, dedup_window=DEDUP_WINDOW_SEC):
        self._secret = secret
        self._allowed_ip = (allowed_ip or "").strip()
        self._clock = clock
        self._max_skew = max_skew
        self._window = dedup_window
        self._lock = threading.Lock()
        self._seen = set()
        self._order = deque()            # (수신 시각, seq) — 60초 지난 것부터 정리

    def _purge(self, now):
        cut = now - self._window
        while self._order and (self._order[0][0] < cut or len(self._order) > DEDUP_MAX):
            _, s = self._order.popleft()
            self._seen.discard(s)

    def verify(self, headers, method, path, body=b"", remote_addr=None, now=None):
        if not self._secret:
            return False, "secret_not_configured"
        if self._allowed_ip and remote_addr is not None and remote_addr != self._allowed_ip:
            return False, "ip_not_allowed"
        get = headers.get if hasattr(headers, "get") else dict(headers).get
        ts_s, seq_s, sig = get(H_TS), get(H_SEQ), get(H_SIG)
        if not ts_s or not seq_s or not sig:
            return False, "missing_headers"
        try:
            ts, seq = int(ts_s), int(seq_s)
        except (TypeError, ValueError):
            return False, "bad_headers"
        now = self._clock() if now is None else now
        if abs(now - ts) > self._max_skew:
            return False, "ts_skew"
        try:
            expect = sign(self._secret, ts, seq, method, path, body)
        except ValueError:
            return False, "secret_not_configured"
        if not hmac.compare_digest(expect, str(sig)):
            return False, "bad_signature"
        with self._lock:                   # 서명이 맞은 요청만 seq 집합에 넣는다 (위조 요청으로 집합을 채우지 못하게)
            self._purge(now)
            if seq in self._seen:
                return False, "replay"
            self._seen.add(seq)
            self._order.append((now, seq))
        return True, "ok"
