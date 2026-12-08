"""LLM 호출 계층 (sa-v194) 단위 테스트 — 네트워크 없음 (HTTP 세션 · 공급자를 가짜로 바꿔 검사).

  1) _gemini_once: 400 thinkingConfig · temperature · responseSchema → 그 키만 빼고 재시도 성공 · responseSchema 전달
  2) _openai_compat_once: qwen3 추론 계열 · <think> 제거
  3) _pick_gemini_models / _ai_models: fast = Flash-Lite 우선, smart = 정식 Flash 우선, GEMINI_MODELS 순서 존중, 기본 목록
  4) _extract_json_obj · _ai_json: <think> 응답 파싱 · 1순위 깨진 JSON → 2순위 폴백 · 파싱 실패 재시도 상한 · 한자 정화
  5) _has_any_ai_key: AI_BACKUP_* 만 있어도 True · 하나라도 빠지면 False
실행:  python tests/test_ai_provider_layer.py      (저장소 루트에서 · pytest 도 가능)
"""
import json
import os
import socket
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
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


class NoNetwork:
    def __enter__(self):
        self.calls, self._orig = [], socket.socket.connect

        def deny(sock, addr, _self=self):
            _self.calls.append(addr)
            raise OSError("network disabled in test")
        socket.socket.connect = deny
        return self

    def __exit__(self, *a):
        socket.socket.connect = self._orig


import app as A


class Resp:
    def __init__(self, status, payload=None, text=""):
        self.status_code, self._p, self.headers = status, payload, {}
        self.text = text or (json.dumps(payload) if payload is not None else "")

    def json(self):
        return self._p


class FakeSession:
    """post 호출마다 응답 목록에서 하나씩 꺼내고, 보낸 json 을 기록."""
    def __init__(self, responses):
        self.responses, self.sent = list(responses), []

    def post(self, url, **kw):
        self.sent.append(json.loads(json.dumps(kw.get("json"))))
        return self.responses.pop(0)


def gem_ok(text):
    return Resp(200, {"candidates": [{"content": {"parts": [{"text": text}]}}]})


def with_session(sess):
    A._AI_HTTP.s = sess
    return sess


ENV_KEYS = ("GEMINI_API_KEY", "GROQ_API_KEY", "AI_BACKUP_BASE_URL", "AI_BACKUP_API_KEY", "AI_BACKUP_MODEL",
            "GEMINI_MODELS", "GROQ_MODELS")
saved_env = {k: os.environ.get(k) for k in ENV_KEYS}
saved_sess = getattr(A._AI_HTTP, "s", None)
saved_cache = dict(A._AI_MODEL_CACHE)
saved_providers = A._ai_providers

with NoNetwork() as nn:
    try:
        # ── 1) _gemini_once ──────────────────────────────────────────────────────
        for word, key in (("thinking", "thinkingConfig"), ("temperature", "temperature"), ("schema", "responseSchema")):
            s = with_session(FakeSession([Resp(400, text=f'{{"error": "Invalid {word} parameter"}}'), gem_ok('{"a": 1}')]))
            out = A._gemini_once("k", "gemini-x", "sys", "user", 100, 0.1, True, 5, response_schema={"type": "OBJECT"})
            check(out[0] == '{"a": 1}' and out[1] == "ok" and len(s.sent) == 2
                  and key in s.sent[0]["generationConfig"] and key not in s.sent[1]["generationConfig"]
                  and all(k2 in s.sent[1]["generationConfig"] for k2 in ("thinkingConfig", "temperature", "responseSchema") if k2 != key),
                  f"400 '{word}' → {key} 만 빼고 재시도 성공")
        s = with_session(FakeSession([Resp(400, text="thinking unsupported"), Resp(400, text="temperature deprecated"),
                                      Resp(400, text="responseSchema invalid"), gem_ok("{}")]))
        out = A._gemini_once("k", "gemini-x", "sys", "user", 100, 0.1, True, 5, response_schema={"type": "OBJECT"})
        check(out[1] == "ok" and len(s.sent) == 4 and set(s.sent[3]["generationConfig"]) == {"maxOutputTokens", "responseMimeType"},
              "세 가지 400 이 연달아 와도 최대 4회 안에 성공")
        s = with_session(FakeSession([gem_ok("{}")]))
        A._gemini_once("k", "gemini-x", "sys", "user", 100, 0.1, True, 5, response_schema={"type": "OBJECT"})
        g = s.sent[0]["generationConfig"]
        check(g.get("responseSchema") == {"type": "OBJECT"} and g.get("responseMimeType") == "application/json",
              "json_mode + response_schema → generationConfig.responseSchema")
        s = with_session(FakeSession([gem_ok("hi")]))
        A._gemini_once("k", "gemini-x", "sys", "user", 100, 0.1, False, 5, response_schema={"type": "OBJECT"})
        check("responseSchema" not in s.sent[0]["generationConfig"], "json_mode 가 아니면 responseSchema 안 보냄")
        s = with_session(FakeSession([Resp(400, text="other bad request")]))
        out = A._gemini_once("k", "gemini-x", "sys", "user", 100, 0.1, True, 5)
        check(out[2] == 400 and len(s.sent) == 1, "관계없는 400 은 재시도 없이 그대로 실패")
        check(A._ai_http() is A._ai_http(), "_ai_http: 같은 스레드는 같은 세션 재사용")

        # ── 2) _openai_compat_once ───────────────────────────────────────────────
        s = with_session(FakeSession([Resp(200, {"choices": [{"message": {"content": "<think>음…</think>\n{\"a\": 1}"}}]})]))
        out = A._openai_compat_once("https://x", "k", "qwen/qwen3.8-27b", "sys", "user", 100, 0.1, True, 5, response_schema={"x": 1})
        check(out[0] == '{"a": 1}' and s.sent[0]["max_tokens"] == 300 and s.sent[0].get("reasoning_effort") == "low",
              "qwen3 = 추론 계열(한도 3배 · reasoning_effort) · <think> 제거 · response_schema 무시")
        s = with_session(FakeSession([Resp(200, {"choices": [{"message": {"content": "<think>x</think>"}}]})]))
        out = A._openai_compat_once("https://x", "k", "openai/gpt-oss-20b", "sys", "user", 100, 0.1, False, 5)
        check(out[0] is None and out[1] == "error", "생각만 있고 본문이 없으면 error")

        # ── 3) 모델 티어 ─────────────────────────────────────────────────────────
        names = ["gemini-2.5-flash-lite", "gemini-3.5-flash-lite", "gemini-3.5-flash", "gemini-3.1-flash",
                 "gemini-flash-latest", "gemini-flash-lite-latest", "gemini-3.5-pro", "gemini-3.5-flash-lite-tts"]
        fast, smart = A._pick_gemini_models(names), A._pick_gemini_models(names, tier="smart")
        check(fast[:3] == ["gemini-3.5-flash-lite", "gemini-2.5-flash-lite", "gemini-3.5-flash"]
              and fast[3:] == ["gemini-flash-lite-latest", "gemini-flash-latest"], f"fast: Flash-Lite 우선 → Flash → 별칭 {fast}")
        check(smart[:3] == ["gemini-3.5-flash", "gemini-3.1-flash", "gemini-3.5-flash-lite"]
              and smart[3:] == ["gemini-flash-latest", "gemini-flash-lite-latest"], f"smart: 정식 Flash 우선 → Lite → 별칭 {smart}")
        check(A._pick_gemini_models(names, "fast") == fast, "tier 기본값 = fast (기존 호출 그대로)")
        os.environ.pop("GEMINI_MODELS", None)
        A._AI_MODEL_CACHE["gemini"] = (__import__("time").time(), names, "discovered")
        check(A._ai_models("gemini", "k") == fast and A._ai_models("gemini", "k", "smart") == smart,
              "_ai_models: 목록 API 원본 캐시에서 티어별로 고름")
        A._AI_MODEL_CACHE["gemini"] = (__import__("time").time(), list(A._GEMINI_FALLBACK_MODELS), "fallback")
        check(A._ai_models("gemini", "k") == A._GEMINI_FALLBACK_MODELS
              and A._ai_models("gemini", "k", "smart")[0] == "gemini-flash-latest", "기본 목록: fast 그대로 · smart 는 Flash 먼저")
        check("gemini-2.5-flash" not in A._GEMINI_FALLBACK_MODELS and "gemini-3.5-flash-lite" in A._GEMINI_FALLBACK_MODELS
              and A._GROQ_FALLBACK_MODELS == ["openai/gpt-oss-120b", "qwen/qwen3.8-27b", "openai/gpt-oss-20b"], "기본 목록 최신화")
        os.environ["GEMINI_MODELS"] = "gemini-a-lite, gemini-b"
        check(A._ai_models("gemini", "k", "smart") == ["gemini-a-lite", "gemini-b"], "GEMINI_MODELS 가 있으면 순서 그대로 (티어 무시)")
        os.environ.pop("GEMINI_MODELS", None)

        # ── 4) JSON 파싱 · 폴백 · 한자 ─────────────────────────────────────────────
        check(A._extract_json_obj('<think>{"x": 0}</think>앞말 {"a": [1, 2]} 뒷말') == {"a": [1, 2]}, "<think> 제거 후 { ~ } 파싱")
        check(A._extract_json_obj("[1, 2]") is None and A._extract_json_obj("{깨짐") is None and A._extract_json_obj(None) is None,
              "dict 아님 · 깨짐 · None → None")
        calls = []

        def prov(name, replies):
            def call(model, *a, **k):
                calls.append((name, model, k))
                return replies.pop(0)
            return (name, call, [f"{name}-m"])

        ok = lambda t: (t, "ok", 200, "", {})
        A._ai_providers = lambda tier="fast": [prov("p1", [ok('{"summary": "깨진 JSON')]),
                                               prov("p2", [ok('{"summary": "投資 확대", "risks": ["市場 경쟁"], "n": {"t": "株價"}, "v": true}')])]
        out = A._ai_json("sys", "user", 100, "t", tier="smart", schema={"type": "OBJECT"})
        check(out == {"summary": "투자 확대", "risks": ["시장 경쟁"], "n": {"t": "주가"}, "v": True},
              f"1순위 깨진 JSON → 2순위 폴백 성공 · 중첩 문자열 한자 정화 {out}")
        check([c[0] for c in calls] == ["p1", "p2"] and all(c[2].get("response_schema") == {"type": "OBJECT"} for c in calls),
              "schema 가 각 공급자 호출에 response_schema 로 전달")
        calls.clear()
        A._ai_providers = lambda tier="fast": [prov(f"p{i}", [ok("not json")]) for i in range(5)]
        check(A._ai_json("sys", "user", 100, "t") is None and len(calls) == 3, f"파싱 실패 재시도는 최대 2번 더 (총 {len(calls)}회)")
        calls.clear()
        A._ai_providers = lambda tier="fast": [prov("p1", [ok('<think>음</think>{"ok": 1}')])]
        check(A._ai_json("sys", "user", 100, "t") == {"ok": 1} and "response_schema" not in calls[0][2],
              "<think> 섞인 응답 파싱 · schema 없으면 response_schema 인자 안 넘김 (기존 호출 호환)")
        seen = []
        A._ai_providers = lambda tier="fast": (seen.append(tier), [prov("p1", [ok("안녕 世界")])])[1]
        check(A._ai_chat("s", "u") == "안녕 세계" and seen == ["fast"], "_ai_chat 기본 tier fast · 텍스트 한자 정화 그대로")
        check(list(A._HANJA_MAP).count("産業") == 1, "_HANJA_MAP 중복 키 정리")

        # ── 5) _has_any_ai_key ───────────────────────────────────────────────────
        for k in ENV_KEYS:
            os.environ.pop(k, None)
        check(not A._has_any_ai_key() and A._ai_status()["state"] == "no_key", "키 없음 → False · no_key")
        os.environ.update(AI_BACKUP_BASE_URL="https://backup.invalid/v1", AI_BACKUP_API_KEY="dummy", AI_BACKUP_MODEL="m1")
        check(A._has_any_ai_key() and "backup" in A._ai_status()["providers"], "AI_BACKUP_* 만 있어도 True · 상태 공급자 backup")
        os.environ.pop("AI_BACKUP_MODEL")
        check(not A._has_any_ai_key(), "AI_BACKUP_MODEL 이 빠지면 False")
        os.environ["GROQ_API_KEY"] = "dummy"
        check(A._has_any_ai_key(), "GROQ_API_KEY 만 → True")
    finally:
        A._ai_providers = saved_providers
        A._AI_HTTP.s = saved_sess
        A._AI_MODEL_CACHE.clear()
        A._AI_MODEL_CACHE.update(saved_cache)
        for k, v in saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    check(not nn.calls, "외부 네트워크 호출 0")

print(f"\n{passed} passed, {failed} failed")
print("ALL PASS" if not failed else "SOME FAILED")


def test_all_checks_passed():
    """pytest 용: 위 검사는 import 때 실행된다. 하나라도 실패하면 여기서 실패."""
    assert failed == 0, f"{failed} checks failed (위 ✗ 출력 참고)"


if __name__ == "__main__":
    sys.exit(1 if failed else 0)
