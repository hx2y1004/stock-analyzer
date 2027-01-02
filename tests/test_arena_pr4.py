"""AI 아레나 PR 4 — 내장 무료 AI 봇 4종 · 한투 목표 비중 미러링 · 외부 에이전트 온보딩 · 모달 버튼 CSS.
외부 네트워크 호출 0건: LLM · 한투 · 1번 VM HTTP 는 전부 가짜 객체. python tests/test_arena_pr4.py 또는 pytest."""
import hashlib
import json
import logging
import os
import re
import stat
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo
from asset_ver import sw_ver, ver

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("ARENA_SCHEDULER", "0")

import pytest
from flask import Flask
from sqlalchemy.pool import StaticPool

import models
from arena_worker.bots import llm_client as L
from arena_worker.bots import runner as R
from arena_worker.brokers import kis_order as K
from arena_worker import mirror as MI
from arena_worker.hmac_auth import Signer, Verifier
from services import arena_api, arena_exchange as EX

KST, ET = ZoneInfo("Asia/Seoul"), ZoneInfo("America/New_York")
T0 = datetime(2026, 12, 15, 10, 0, tzinfo=KST).timestamp()           # 화 10:00 KST
SECRET = "p" * 40


def _read(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


# ── 가짜 HTTP ─────────────────────────────────────────
class Resp:
    def __init__(self, status=200, body=None, headers=None):
        self.status_code = status
        self._body = body if body is not None else {}
        self.headers = headers or {}

    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


class FakeHttp:
    """route(method, url, kw) → Resp. 호출 기록은 self.calls."""

    def __init__(self, route):
        self.route = route
        self.calls = []

    def _do(self, method, url, **kw):
        self.calls.append((method, url, kw))
        r = self.route(method, url, kw)
        if isinstance(r, Exception):
            raise r
        return r

    def get(self, url, **kw):
        return self._do("GET", url, **kw)

    def post(self, url, **kw):
        return self._do("POST", url, **kw)

    def delete(self, url, **kw):
        return self._do("DELETE", url, **kw)

    def put(self, url, **kw):
        return self._do("PUT", url, **kw)


def chat_resp(content):
    return Resp(200, {"choices": [{"message": {"content": content}}]})


JOURNAL = {"headline": "반도체 업황 회복 초기 진입", "reasoning": "메모리 가격 반등과 재고 감소가 동시에 확인되어 비중을 일부 싣는다.",
           "invalidation": "70,000원 종가 이탈 시 판단 철회"}


# ═══ 1. llm_client ═══════════════════════════════════
def test_extract_json_plain_fenced_and_prose():
    assert L.extract_json('{"actions": []}') == {"actions": []}
    fenced = 'Here you go:\n```json\n{"summary": "s", "actions": [{"type": "HOLD"}]}\n```\nthanks'
    assert L.extract_json(fenced)["actions"][0]["type"] == "HOLD"
    prose = 'I think {"summary": "a {brace} in string", "actions": []} is best'
    assert L.extract_json(prose)["summary"] == "a {brace} in string"
    with pytest.raises(L.LLMError):
        L.extract_json("no json here")


def test_validate_decision_schema_and_journal_gate():
    d = L.validate_decision({"summary": "x", "watchlist": ["aapl", 3, "005930.KS"], "actions": [
        {"type": "ORDER", "ticker": "005930.ks", "side": "buy", "order_type": "LIMIT", "qty": 10, "limit_price": "71000",
         "journal": JOURNAL},
        {"type": "ORDER", "ticker": "AAPL", "side": "BUY", "order_type": "MARKET", "qty": 1},          # 일지 없음
        {"type": "ORDER", "ticker": "AAPL", "side": "BUY", "order_type": "MARKET", "qty": 1,
         "journal": dict(JOURNAL, reasoning="짧음")},                                                    # 길이 미달
        {"type": "ORDER", "ticker": "AAPL", "side": "SELL", "order_type": "MARKET", "qty": 1.5, "journal": JOURNAL},
        {"type": "EXCHANGE", "direction": "KRW_TO_USD", "amount_krw": 1000000},
        {"type": "CANCEL", "order_id": "12"},
        {"type": "BUY_EVERYTHING"},
    ]})
    assert [a["type"] for a in d["actions"]] == ["ORDER", "EXCHANGE", "CANCEL"]
    assert d["actions"][0]["ticker"] == "005930.KS" and d["actions"][0]["side"] == "BUY"
    reasons = dict(d["skipped"])
    assert reasons[1] == "journal_missing" and reasons[2] == "journal_reasoning_length" and reasons[3] == "bad_qty"
    assert reasons[6] == "unknown_type"
    assert d["watchlist"] == ["AAPL", "005930.KS"]


def _llm(http, cap=36, clock=lambda: T0, counter=None, sleeps=None):
    return L.LLMClient("https://llm.example.invalid/v1", "sk-SECRET-LLM-KEY-123456", "m", budget_key="bot-a",
                       max_daily_calls=cap, counter=counter or L.DailyCallCounter(clock=clock), http=http,
                       sleep=(sleeps.append if sleeps is not None else (lambda s: None)), clock=clock, env={})


def test_llm_chat_parses_and_sends_bearer():
    http = FakeHttp(lambda m, u, kw: chat_resp('```json\n{"summary": "ok", "actions": [{"type": "HOLD"}]}\n```'))
    d = _llm(http).decide([{"role": "user", "content": "hi"}])
    assert d["actions"] == [{"type": "HOLD", "reason": ""}]
    m, url, kw = http.calls[0]
    assert m == "POST" and url == "https://llm.example.invalid/v1/chat/completions"
    assert kw["headers"]["Authorization"] == "Bearer sk-SECRET-LLM-KEY-123456" and kw["timeout"] == 90
    assert kw["json"]["max_tokens"] == 4096


def test_llm_429_retry_backoff_then_success():
    seq = [Resp(429, {}, {"Retry-After": "3"}), Resp(503), chat_resp('{"actions": []}')]
    http = FakeHttp(lambda m, u, kw: seq.pop(0))
    sleeps = []
    assert _llm(http, sleeps=sleeps).chat([]) == '{"actions": []}'
    assert len(http.calls) == 3 and len(sleeps) == 2 and sleeps[0] >= 3


def test_llm_retries_exhausted_and_4xx_no_retry_and_key_redacted():
    http = FakeHttp(lambda m, u, kw: Resp(500))
    with pytest.raises(L.LLMError) as ei:
        _llm(http).chat([])
    assert len(http.calls) == 3 and "sk-SECRET" not in str(ei.value)          # 최초 1 + 재시도 2
    http2 = FakeHttp(lambda m, u, kw: Resp(401))
    with pytest.raises(L.LLMError):
        _llm(http2).chat([])
    assert len(http2.calls) == 1
    http3 = FakeHttp(lambda m, u, kw: RuntimeError("boom sk-SECRET-LLM-KEY-123456"))
    with pytest.raises(L.LLMError) as ei:
        _llm(http3).chat([])
    assert "sk-SECRET" not in str(ei.value)


def test_daily_cap_blocks_and_resets_at_kst_midnight(tmp_path):
    clk = {"t": datetime(2026, 12, 15, 23, 50, tzinfo=KST).timestamp()}
    path = str(tmp_path / "calls.json")
    counter = L.DailyCallCounter(path, clock=lambda: clk["t"])
    http = FakeHttp(lambda m, u, kw: chat_resp("{}"))
    llm = _llm(http, cap=2, clock=lambda: clk["t"], counter=counter)
    llm.chat([]); llm.chat([])
    with pytest.raises(L.BudgetExceeded):
        llm.chat([])
    assert len(http.calls) == 2 and llm.calls_left() == 0                    # 상한 초과는 HTTP 0건
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    again = L.DailyCallCounter(path, clock=lambda: clk["t"])                  # 재시작해도 이어짐
    assert again.used("bot-a") == 2
    clk["t"] = datetime(2026, 12, 16, 0, 1, tzinfo=KST).timestamp()           # KST 00:00 리셋
    llm.chat([])
    assert len(http.calls) == 3 and counter.used("bot-a") == 1


def test_retry_attempts_count_against_cap():
    http = FakeHttp(lambda m, u, kw: Resp(429))
    llm = _llm(http, cap=2)
    with pytest.raises(L.BudgetExceeded):
        llm.chat([])
    assert len(http.calls) == 2                                              # 무료 한도 보호: 재시도도 1건씩


# ═══ 2. bots/runner ══════════════════════════════════
SLOT_ENV = {}
for _n, _slug in ((1, "bot-github"), (2, "bot-openrouter"), (3, "bot-mistral"), (4, "bot-cloudflare")):
    SLOT_ENV.update({f"ARENA_BOT_{_n}_ENABLED": "true", f"ARENA_BOT_{_n}_SLUG": _slug,
                     f"ARENA_BOT_{_n}_NICKNAME": f"닉{_n}", f"ARENA_BOT_{_n}_MODEL_LABEL": f"label-{_n}",
                     f"ARENA_BOT_{_n}_BASE_URL": f"https://llm{_n}.example.invalid/v1",
                     f"ARENA_BOT_{_n}_API_KEY": f"llmkey-{_n}-abcdef", f"ARENA_BOT_{_n}_MODEL": f"model-{_n}",
                     f"ARENA_BOT_{_n}_AGENT_KEY": f"ak_{_n}_" + "x" * 30})


def test_load_slots_skips_unsafe_slots_with_one_warning_each(caplog):
    env = dict(SLOT_ENV)
    env["ARENA_BOT_2_API_KEY"] = ""
    env["ARENA_BOT_3_AGENT_KEY"] = "<ARENA_X_AGENT_KEY_3>"                    # 자리표시자 그대로 = 미설정
    env["ARENA_BOT_4_ENABLED"] = "false"
    with caplog.at_level(logging.WARNING, logger="arena_worker.bots.runner"):
        slots, skipped = R.load_slots(env)
    assert [s.slug for s in slots] == ["bot-github"]
    assert {(n, why) for n, _s, why in skipped} == {(2, "api_key_missing"), (3, "agent_key_missing"), (4, "disabled")}
    warns = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warns) == 3
    text = " ".join(r.getMessage() for r in caplog.records) + repr(slots)
    assert "llmkey-1" not in text and "ak_1_" not in text                     # 비밀 값은 repr · 로그에 없음


class FakeArenaServer:
    """1번 VM 오픈 API 흉내 (FakeHttp route)."""

    def __init__(self, positions=None):
        self.posts = []
        self.deletes = []
        self.positions = positions or []

    def __call__(self, m, url, kw):
        path = url.split("/api/arena/v1", 1)[1]
        assert kw["headers"]["X-Agent-Key"].startswith("ak_")
        if m == "GET" and path == "/context":
            return Resp(200, {"sessions": {"KR": "regular"}, "limits": {"orders_per_min": 6},
                              "market": {"indices": [{"symbol": "^KS11", "value": 2500}]}})
        if m == "GET" and path == "/account":
            return Resp(200, {"equity_krw": 100_000_000, "wallet": {"krw_cash": 100_000_000},
                              "positions": self.positions, "agent": {"kill_switch_on": False}})
        if m == "GET" and path.startswith("/orders"):
            assert path == "/orders?status=PENDING"
            return Resp(200, {"orders": []})
        if m == "GET" and path.startswith("/quote"):
            return Resp(200, {"ticker": path.split("=")[1], "price": "70000.0000", "session": "regular"})
        if m == "POST":
            self.posts.append((path, kw["json"], dict(kw["headers"])))
            if path == "/orders":
                return Resp(201, {"order": {"id": len(self.posts), "status": "FILLED"}})
            return Resp(200, {"ok": True})
        if m == "DELETE":
            self.deletes.append(path)
            return Resp(200, {"order": {"status": "CANCELLED"}})
        return Resp(404, {"error": "not_found"})


class CaptureLLM:
    def __init__(self, decision):
        self.decision = decision
        self.messages = []

    def decide(self, messages):
        self.messages.append(messages)
        return L.validate_decision(self.decision)

    def calls_left(self):
        return 10


def _runner(llms, server, env=SLOT_ENV, clock=lambda: T0, sessions=lambda now: ("regular", "closed"), **kw):
    slots, _ = R.load_slots(env)
    http = FakeHttp(server)
    return R.Runner(slots, api_factory=lambda s: R.ArenaApi("https://main.example.invalid", s.agent_key, http=http),
                    llm_factory=lambda s: llms[s.slug], clock=clock, sessions=sessions, **kw), http


def test_four_bots_share_identical_neutral_prompt():
    llms = {s: CaptureLLM({"actions": [{"type": "HOLD"}]}) for s in ("bot-github", "bot-openrouter", "bot-mistral", "bot-cloudflare")}
    r, _http = _runner(llms, FakeArenaServer())
    res = r.run_once()
    assert len(res) == 4 and all(x["ok"] for x in res)
    systems = {llms[s].messages[0][0]["content"] for s in llms}
    assert len(systems) == 1                                                   # 4개 봇 완전히 같은 시스템 프롬프트
    sp = systems.pop()
    assert sp == R.system_prompt() and R.NEUTRAL_SYSTEM_PROMPT in sp
    assert "어떤 전략도 강제하지 않으니" in sp and "매매일지" in sp
    assert "한국어" in sp                                                       # M11: 출력 언어 규칙
    assert ("- 매매일지(headline, reasoning, invalidation)와 summary·reason은 반드시 한국어로 작성하라 "
            "(티커·고유명사·수치 제외).") in sp
    for n in range(1, 5):                                                      # 봇 이름 · 모델 · 프로바이더를 넣지 않음
        assert f"닉{n}" not in sp and f"model-{n}" not in sp and f"label-{n}" not in sp
    for bad in ("공격형", "안정형", "보수적", "모멘텀 전략", "persona", "페르소나:"):
        assert bad not in sp
    user = llms["bot-github"].messages[0][1]["content"]
    assert '"market"' in user and '"pending_orders"' in user


def test_cycle_executes_order_with_idempotency_and_blocks_missing_journal():
    dec = {"summary": "s", "watchlist": ["000660.KS"], "actions": [
        {"type": "ORDER", "ticker": "005930.KS", "side": "BUY", "order_type": "LIMIT", "qty": 10, "limit_price": "71000",
         "journal": JOURNAL},
        {"type": "ORDER", "ticker": "000660.KS", "side": "BUY", "order_type": "MARKET", "qty": 1},         # 일지 없음
        {"type": "EXCHANGE", "direction": "KRW_TO_USD", "amount_krw": 500000},
        {"type": "CANCEL", "order_id": 7},
        {"type": "JOURNAL", "ticker": "005930.KS", "journal": JOURNAL},
    ]}
    srv = FakeArenaServer()
    llms = {"bot-github": CaptureLLM(dec)}
    env = {k: v for k, v in SLOT_ENV.items() if k.startswith("ARENA_BOT_1_")}
    r, http = _runner(llms, srv, env=env)
    res = r.run_once()[0]
    assert res["ok"] and [x for x in res["skipped"]] == [(1, "journal_missing")]
    order_posts = [p for p in srv.posts if p[0] == "/orders"]
    assert len(order_posts) == 1                                               # 일지 없는 주문은 호출 전에 차단
    path, body, headers = order_posts[0]
    assert headers["Idempotency-Key"] == f"bot-github-{int(T0)}-0" and body["journal"] == JOURNAL
    assert body["tif"] == "DAY" and body["limit_price"] == "71000" and "type" not in body
    assert ("/exchange", {"direction": "KRW_TO_USD", "amount_krw": 500000}) == srv.posts[1][:2]
    assert srv.deletes == ["/orders/7"] and srv.posts[-1][0] == "/journal"
    assert r.state["bot-github"].watch == ["000660.KS"]
    r.run_once(now=T0 + 3000)                                                  # 다음 사이클은 관심 종목 시세를 같이 받음
    assert any("/quote?ticker=000660.KS" in c[1] for c in http.calls)
    assert '"watch_quotes"' in llms["bot-github"].messages[-1][1]["content"]


def test_order_network_retry_reuses_same_idempotency_key():
    srv = FakeArenaServer()
    fails = {"n": 1}

    def route(m, url, kw):
        if m == "POST" and url.endswith("/orders") and fails["n"]:
            fails["n"] -= 1
            return ConnectionError("reset")
        return srv(m, url, kw)
    api = R.ArenaApi("https://main.example.invalid/api/arena/v1".replace("/api/arena/v1", ""), "ak_1_" + "x" * 30,
                     http=FakeHttp(route))
    out = R.execute_actions(api, "bot-a", [L.validate_action({"type": "ORDER", "ticker": "AAPL", "side": "BUY",
                                                              "order_type": "MARKET", "qty": 1, "journal": JOURNAL})[0]], 123)
    assert out[0]["ok"] and len(srv.posts) == 1 and srv.posts[0][2]["Idempotency-Key"] == "bot-a-123-0"


def test_dry_run_and_rate_limit_stop():
    srv = FakeArenaServer()
    api = R.ArenaApi("https://main.example.invalid", "ak_1_" + "x" * 30, http=FakeHttp(srv))
    acts = [L.validate_action({"type": "ORDER", "ticker": "AAPL", "side": "BUY", "order_type": "MARKET", "qty": 1,
                               "journal": JOURNAL})[0]] * 2
    out = R.execute_actions(api, "b", acts, 1, dry_run=True)
    assert all(o.get("dry_run") for o in out) and srv.posts == []

    def limited(m, url, kw):
        return Resp(429, {"error": "rate_limited", "message": "분당 6회"}) if m == "POST" else srv(m, url, kw)
    api2 = R.ArenaApi("https://main.example.invalid", "ak_1_" + "x" * 30, http=FakeHttp(limited))
    out = R.execute_actions(api2, "b", acts, 1)
    assert out[0]["status"] == 429 and out[1]["error"] == "skipped_after_rate_limit"


def test_main_api_base_accepts_prefix():
    assert R.main_api_base({"ARENA_MAIN_API_URL": "https://<YOUR_DOMAIN>"}) == ""
    assert R.main_api_base({"ARENA_MAIN_API_URL": "https://a.example.invalid/api/arena/v1/"}) == "https://a.example.invalid"


def test_schedule_stagger_market_hours_and_events():
    clk = {"t": T0}
    llms = {s: CaptureLLM({"actions": [{"type": "HOLD"}]}) for s in ("bot-github", "bot-openrouter", "bot-mistral", "bot-cloudflare")}
    sess = {"v": ("closed", "closed")}
    pos = [{"ticker": "005930.KS", "price": "70000", "stop_loss_price": None}]
    srv = FakeArenaServer(positions=pos)
    r, _ = _runner(llms, srv, clock=lambda: clk["t"], sessions=lambda now: sess["v"], interval_min=50)
    assert [r.next_due[s.slug] - T0 for s in r.slots] == [0, 120, 240, 360]    # 2분 스태거
    assert r.tick() == []                                                      # 장 밖 = 호출 없음
    sess["v"] = ("regular", "closed")
    done = r.tick()
    assert [d["slug"] for d in done if not d.get("trigger")] == ["bot-github"]
    clk["t"] = T0 + 360
    names = [d["slug"] for d in r.tick() if not d.get("trigger")]
    assert names == ["bot-openrouter", "bot-mistral", "bot-cloudflare"]
    assert r.next_due["bot-github"] == T0 + 3000
    # 긴급 이벤트: +2% 급등 → 쿨다운(15분) 지난 봇만 추가 호출
    pos[0]["price"] = "71500"
    clk["t"] = T0 + 360 + 15 * 60 + 1
    r.last_event_poll = 0
    trig = [d for d in r.tick() if d.get("trigger")]
    assert {d["slug"] for d in trig} == {"bot-github", "bot-openrouter", "bot-mistral", "bot-cloudflare"}
    assert all(d["trigger"] == "price_move" for d in trig)
    r.last_event_poll = 0
    clk["t"] += 60
    assert [d for d in r.tick() if d.get("trigger")] == []                     # 쿨다운 15분


def test_event_detector_stop_near_and_volume_surge():
    ev = R.EventDetector()
    pos = [{"ticker": "005930.KS", "price": "70300", "stop_loss_price": "70000"}]
    kinds = [e["kind"] for e in ev.check("b", pos, now=T0)]
    assert kinds == ["stop_near"]                                             # (70300-70000)/70000 = 0.43% ≤ 0.5%
    pos2 = [{"ticker": "000660.KS", "price": "100000"}]
    t1 = datetime(2026, 12, 15, 11, 0, tzinfo=KST).timestamp()
    assert ev.check("b", pos2, {"000660.KS": "1200000"}, now=t1) == []       # 첫 표본
    t2 = t1 + 120                                                             # 2분에 30만주 = 평균의 5배
    evs = ev.check("b", pos2, {"000660.KS": "1500000"}, now=t2)
    assert [e["kind"] for e in evs] == ["volume_surge"] and evs[0]["multiple"] >= 3
    ev.mark_decided("b", [{"ticker": "000660.KS", "price": "102500"}])
    assert ev.check("b", [{"ticker": "000660.KS", "price": "103000"}], now=t2 + 60) == []


def test_runner_llm_budget_and_failures_do_not_crash():
    class Broke:
        def decide(self, m):
            raise L.LLMError("http_500 llmkey-1-abcdef")

        def calls_left(self):
            return 1

    class Out:
        def decide(self, m):
            raise L.BudgetExceeded("daily_cap_reached:36")

        def calls_left(self):
            return 0
    env = {k: v for k, v in SLOT_ENV.items() if k[:12] in ("ARENA_BOT_1_", "ARENA_BOT_2_")}
    r, _ = _runner({"bot-github": Broke(), "bot-openrouter": Out()}, FakeArenaServer(), env=env)
    a, b = r.run_once()
    assert not a["ok"] and a["error"].startswith("llm:") and "llmkey" not in a["error"]
    assert not b["ok"] and "daily_cap" in b["error"]


# ═══ 3. 내장 봇 등록 CLI ══════════════════════════════
import importlib.util

_spec = importlib.util.spec_from_file_location("arena_provision_builtins",
                                               os.path.join(ROOT, "scripts", "arena_provision_builtins.py"))
PROV = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(PROV)

app = Flask(__name__)
app.config.update(SQLALCHEMY_DATABASE_URI="sqlite://", SQLALCHEMY_TRACK_MODIFICATIONS=False, TESTING=True,
                  SQLALCHEMY_ENGINE_OPTIONS={"connect_args": {"check_same_thread": False}, "poolclass": StaticPool})
models.db.init_app(app)
MODELS = {n: getattr(models, n) for n in ("ArenaAgent", "ArenaWallet", "ArenaPosition", "ArenaOrder", "ArenaFxLog",
                                          "ArenaJournal", "ArenaEquitySnapshot", "ArenaLiquidityCache",
                                          "ArenaMirrorPosition", "ArenaConfig")}
PRICES = {}
FXR = {"v": Decimal("1400")}


class StubQuotes:
    def last_price(self, t):
        return PRICES.get(t)

    def worker(self):
        return None


class StubFx:
    def valuation_rate(self):
        return FXR["v"]

    def divergence_status(self):
        return {}


def _wire(market_ctx=None):
    EX.init({"db": models.db, "models": MODELS, "fx": StubFx(), "quotes": StubQuotes(), "clock": lambda: T0,
             "name_of": lambda t: {"069500.KS": "KODEX 200"}.get(t, ""), "kr_warning": lambda t: None})
    arena_api.init({"db": models.db, "models": MODELS, "quotes": StubQuotes(), "fx": StubFx(), "clock": lambda: T0,
                    "is_admin": lambda: False, "current_user": lambda: None, "market_context": market_ctx})
    arena_api.D["verifier"] = Verifier(SECRET)


_wire()
app.register_blueprint(arena_api.bp)


@pytest.fixture()
def db():
    _wire()
    ctx = app.app_context()
    ctx.push()
    models.db.drop_all()
    models.db.create_all()
    PRICES.clear()
    FXR["v"] = Decimal("1400")
    yield models.db
    models.db.session.remove()
    ctx.pop()


def test_provision_builtins_idempotent_hash_only(db):
    specs = PROV.builtin_specs({})
    assert [s["slug"] for s in specs] == ["bot-github", "bot-openrouter", "bot-mistral", "bot-cloudflare"]
    out = PROV.provision(db, models, specs)
    assert [o["action"] for o in out] == ["created"] * 4
    A, W = models.ArenaAgent, models.ArenaWallet
    for o in out:
        a = A.query.filter_by(slug=o["slug"]).one()
        assert a.is_builtin is True and a.agent_type == "builtin" and a.status == "approved" and a.is_active is True
        assert a.strategy_summary == "완전 자율 AI 트레이딩" and a.owner_user_id is None and a.api_key_issued_once
        assert re.match(rf"^ak_{a.id}_[A-Za-z0-9_\-]{{20,80}}$", o["key"])
        assert a.api_key_hash == hashlib.sha256(o["key"].encode()).hexdigest() and o["key"] not in (a.api_key_hash or "")
        w = W.query.get(a.id)
        assert w.krw_cash == EX.INITIAL_KRW and w.initial_krw == EX.INITIAL_KRW
    again = PROV.provision(db, models, specs)
    assert [o["action"] for o in again] == ["exists"] * 4 and all("key" not in o for o in again)
    assert A.query.count() == 4 and W.query.count() == 4
    # 발급 키로 실제 오픈 API 인증이 된다 (외부 에이전트와 같은 경로)
    c = app.test_client()
    r = c.get("/api/arena/v1/account", headers={"X-Agent-Key": out[0]["key"]})
    assert r.status_code == 200 and r.get_json()["agent"]["slug"] == "bot-github"
    # 키 재발급: 예전 키 무효
    new = PROV.rotate(db, models, "bot-github")
    assert new != out[0]["key"]
    assert c.get("/api/arena/v1/account", headers={"X-Agent-Key": out[0]["key"]}).status_code == 401
    assert c.get("/api/arena/v1/account", headers={"X-Agent-Key": new}).status_code == 200


def test_provision_skips_nickname_conflict_and_rejects_non_builtin_rotate(db):
    db.session.add(models.ArenaAgent(slug="ag-x", nickname="깃허브AI", status="approved", is_active=True))
    db.session.commit()
    out = PROV.provision(db, models, PROV.builtin_specs({"ARENA_BOT_2_NICKNAME": "라우터봇"}))
    assert out[0]["action"] == "nickname_taken" and out[1]["action"] == "created"
    assert models.ArenaAgent.query.filter_by(slug="bot-openrouter").one().nickname == "라우터봇"
    with pytest.raises(ValueError):
        PROV.rotate(db, models, "ag-x")


def test_provision_main_prints_key_to_stdout_only_once(tmp_path, capsys, monkeypatch):
    dbfile = tmp_path / "p.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{dbfile}")
    monkeypatch.setattr(PROV, "_make_app", lambda: _mk_file_app(dbfile))
    assert PROV.main([]) == 0
    first = capsys.readouterr().out
    assert first.count("ARENA_BOT_") == 4 and "_AGENT_KEY=ak_" in first
    assert PROV.main([]) == 0
    second = capsys.readouterr().out
    assert "AGENT_KEY=" not in second and second.count("exists") == 4


def _mk_file_app(dbfile):
    a = Flask("prov_test")
    a.config.update(SQLALCHEMY_DATABASE_URI=f"sqlite:///{dbfile}", SQLALCHEMY_TRACK_MODIFICATIONS=False)
    models.db.init_app(a)
    return a, models


# ═══ PR 4.1 추론 모델 대응 ═══════════════════════════
def test_extract_json_strips_think_block():
    txt = '<think>내부 추론... {"actions": [{"type": "ORDER"}]} 같은 초안도 섞여 있음</think>\n{"summary":"관망","actions":[{"type":"HOLD"}]}'
    assert L.extract_json(txt) == {"summary": "관망", "actions": [{"type": "HOLD"}]}
    # 중간에 끼어 있어도 · 닫는 태그만 남은 경우도
    assert L.extract_json('앞말 <think>a</think> {"actions": []}') == {"actions": []}
    assert L.extract_json('생각만 길게...</think>```json\n{"actions": []}\n```') == {"actions": []}
    d = _llm(FakeHttp(lambda m, u, kw: chat_resp(txt))).decide([{"role": "user", "content": "x"}])
    assert d["summary"] == "관망" and d["actions"] == [{"type": "HOLD", "reason": ""}]
    with pytest.raises(L.LLMError, match="reasoning_truncated"):
        L.extract_json("<think>끝까지 생각만 하다 토큰이 끊김")


def test_llm_reasoning_only_is_reasoning_truncated(caplog):
    for field in ("reasoning_content", "reasoning"):
        http = FakeHttp(lambda m, u, kw, f=field: Resp(200, {"choices": [{"finish_reason": "length",
                                                                         "message": {"content": "", f: "...길게 생각..." * 50}}]}))
        with caplog.at_level("WARNING", logger="arena_worker.bots.llm"):
            with pytest.raises(L.LLMError) as ei:
                _llm(http).chat([{"role": "user", "content": "x"}])
        assert str(ei.value) == "reasoning_truncated" and len(http.calls) == 1     # 재시도 안 함 (한도 낭비 없음)
        assert "reasoning_truncated" in caplog.text and "sk-SECRET" not in caplog.text
        caplog.clear()
    with pytest.raises(L.LLMError, match="empty_response"):
        _llm(FakeHttp(lambda m, u, kw: chat_resp(""))).chat([{"role": "user", "content": "x"}])
    # content 가 None 이어도 reasoning 이 있으면 같은 구분
    with pytest.raises(L.LLMError, match="reasoning_truncated"):
        _llm(FakeHttp(lambda m, u, kw: Resp(200, {"choices": [{"message": {"content": None, "reasoning_content": "x"}}]}))).chat([])


def test_llm_env_tokens_timeout_and_sync_labels(db, tmp_path):
    assert L.llm_timeout({}) == 90 and L.llm_max_tokens({}) == 4096
    assert L.llm_timeout({"ARENA_BOT_LLM_TIMEOUT": "120"}) == 120 and L.llm_max_tokens({"ARENA_BOT_MAX_TOKENS": "8192"}) == 8192
    assert L.llm_timeout({"ARENA_BOT_LLM_TIMEOUT": "5"}) == 15 and L.llm_timeout({"ARENA_BOT_LLM_TIMEOUT": "999"}) == 240
    assert L.llm_max_tokens({"ARENA_BOT_MAX_TOKENS": "100"}) == 512 and L.llm_max_tokens({"ARENA_BOT_MAX_TOKENS": "99999"}) == 16384
    assert L.llm_max_tokens({"ARENA_BOT_MAX_TOKENS": "abc"}) == 4096 and L.llm_timeout({"ARENA_BOT_LLM_TIMEOUT": "<x>"}) == 90
    # 러너 빌드 경로가 env 를 실제 요청에 반영
    http = FakeHttp(lambda m, u, kw: chat_resp('{"actions": []}'))
    env = {"ARENA_BOT_LLM_TIMEOUT": "150", "ARENA_BOT_MAX_TOKENS": "6000", "ARENA_MAIN_API_URL": "https://main.example.invalid",
           "ARENA_BOT_STATE_PATH": str(tmp_path / "calls.json"),
           "ARENA_BOT_1_ENABLED": "true", "ARENA_BOT_1_SLUG": "bot-a", "ARENA_BOT_1_BASE_URL": "https://llm.example.invalid/v1",
           "ARENA_BOT_1_API_KEY": "sk-x", "ARENA_BOT_1_MODEL": "m", "ARENA_BOT_1_AGENT_KEY": "ak_1_" + "x" * 30}
    run = R.build_runner(env, http=http)
    llm = run.llm["bot-a"]
    assert llm.timeout == 150 and llm.max_tokens == 6000
    llm.chat([{"role": "user", "content": "x"}])
    assert http.calls[-1][2]["timeout"] == 150 and http.calls[-1][2]["json"]["max_tokens"] == 6000
    # --sync-labels: 닉네임 · 표시명만 바뀌고 키 · 지갑 · 거래는 그대로, 두 번째는 unchanged
    out = PROV.provision(db, models, PROV.builtin_specs({}))
    A, W = models.ArenaAgent, models.ArenaWallet
    a = A.query.filter_by(slug="bot-github").one()
    h0, w0 = a.api_key_hash, W.query.get(a.id).krw_cash
    db.session.add(models.ArenaJournal(agent_id=a.id, journal_type="NOTE", headline="테스트 메모 일지입니다", reasoning="r" * 40,
                                       created_at=datetime(2026, 12, 17)))
    db.session.commit()
    env2 = {"ARENA_BOT_1_NICKNAME": "큐웬AI", "ARENA_BOT_1_MODEL_LABEL": "Qwen 4 (Reasoning)",
            "ARENA_BOT_2_MODEL_LABEL": "<YOUR_LABEL>", "ARENA_BOT_3_NICKNAME": "오픈라우터AI"}
    r1 = {r["slug"]: r for r in PROV.sync_labels(db, models, env2)}
    assert r1["bot-github"]["action"] == "updated" and r1["bot-github"]["fields"] == ["nickname", "model_label"]
    assert r1["bot-openrouter"]["action"] == "unchanged"          # 자리표시자는 무시
    assert r1["bot-mistral"]["action"] == "nickname_taken"         # 다른 봇 닉네임과 충돌
    a = A.query.filter_by(slug="bot-github").one()
    assert a.nickname == "큐웬AI" and a.display_name == "큐웬AI" and a.model_label == "Qwen 4 (Reasoning)"
    assert a.api_key_hash == h0 and W.query.get(a.id).krw_cash == w0 and a.is_builtin and a.status == "approved"
    assert models.ArenaJournal.query.filter_by(agent_id=a.id).count() == 1
    assert A.query.filter_by(slug="bot-mistral").one().nickname == "미스트랄AI"
    r2 = {r["slug"]: r["action"] for r in PROV.sync_labels(db, models, env2)}
    assert r2["bot-github"] == "unchanged" and A.query.count() == 4
    c = app.test_client()
    assert c.get("/api/arena/v1/account", headers={"X-Agent-Key": out[0]["key"]}).status_code == 200


# ═══ 4. kis_order · mirror ═══════════════════════════
def test_kis_env_live_requires_confirmation():
    with pytest.raises(K.KisEnvError):
        K.load_order_config({"KIS_ENV": "live"})
    with pytest.raises(K.KisEnvError):
        K.load_order_config({"KIS_ENV": "live", "KIS_LIVE_CONFIRMED": "yes"})
    with pytest.raises(K.KisEnvError):
        K.load_order_config({"KIS_ENV": "prod"})
    c = K.load_order_config({})
    assert c.env == "paper" and c.base == "https://openapivts.koreainvestment.com:29443" and not c.enabled
    live = K.load_order_config({"KIS_ENV": "live", "KIS_LIVE_CONFIRMED": "true", "KIS_LIVE_APP_KEY": "LK" * 10,
                                "KIS_LIVE_APP_SECRET": "LS" * 10, "KIS_LIVE_CANO": "12345678",
                                "KIS_LIVE_ACNT_PRDT_CD": "01", "KIS_PAPER_APP_KEY": "PK" * 10})
    assert live.is_live and live.base == "https://openapi.koreainvestment.com:9443" and live.app_key == "LK" * 10
    assert "LK" not in repr(live) and "12345678" not in repr(live)
    with pytest.raises(SystemExit):                                           # 미러링 진입점은 기동 거절
        os.environ["KIS_ENV"] = "live"
        try:
            MI.main(["--once"])
        finally:
            os.environ.pop("KIS_ENV", None)


def test_mirror_noop_without_order_keys():
    assert MI.build_engine({"KIS_ENV": "paper"}) is None
    env = {"KIS_PAPER_APP_KEY": "a" * 20, "KIS_PAPER_APP_SECRET": "b" * 20, "KIS_PAPER_CANO": "50000000",
           "KIS_PAPER_ACNT_PRDT_CD": "01"}
    assert MI.build_engine(env) is None                                       # 1번 VM 주소 · 공유 비밀 없음
    eng = MI.build_engine(dict(env, ARENA_MAIN_INTERNAL_URL="http://10.0.0.1:8000", INTERNAL_SHARED_SECRET=SECRET,
                               ARENA_MIRROR_STATE_PATH=os.path.join(tempfile.mkdtemp(), "s.json")),
                          http=FakeHttp(lambda m, u, kw: Resp(500)))
    assert eng is not None and eng.kis_env == "paper" and eng.broker.tr["kr_buy"] == "VTTC0012U"


def _kis_client(env="paper", route=None):
    cfg = K.OrderConfig(env=env, base=K.LIVE_BASE if env == "live" else K.PAPER_BASE, app_key="APPKEY" * 4,
                        app_secret="APPSECRET" * 4, cano="12345678", acnt_prdt_cd="01",
                        token_cache_path=os.path.join(tempfile.mkdtemp(), "tok.json"))
    http = FakeHttp(route or (lambda m, u, kw: Resp(200, {"rt_cd": "0", "output": {"ODNO": "0000012345"}})))

    def r(m, u, kw):
        if u.endswith("/oauth2/tokenP"):
            return Resp(200, {"access_token": "TOKEN" * 5, "expires_in": 86400})
        return (route or (lambda m, u, kw: Resp(200, {"rt_cd": "0", "output": {"ODNO": "0000012345"}})))(m, u, kw)
    http.route = r
    return K.KisOrderClient(cfg, http=http, clock=lambda: T0), http


def test_kis_order_paper_tr_ids_and_domain():
    cli, http = _kis_client("paper")
    assert cli.kr_order("005930", "BUY", 3, 71000) == "0000012345"
    m, url, kw = http.calls[-1]
    assert url == "https://openapivts.koreainvestment.com:29443/uapi/domestic-stock/v1/trading/order-cash"
    assert kw["headers"]["tr_id"] == "VTTC0012U"
    body = json.loads(kw["data"])
    assert body["ORD_DVSN"] == "00" and body["ORD_QTY"] == "3" and body["ORD_UNPR"] == "71000" and body["PDNO"] == "005930"
    cli.us_order("AAPL", "NASD", "SELL", 2, Decimal("189.50"))
    assert http.calls[-1][2]["headers"]["tr_id"] == "VTTT1001U"
    live, http2 = _kis_client("live")
    live.kr_order("005930", "SELL", 1, 71000)
    assert http2.calls[-1][1].startswith("https://openapi.koreainvestment.com:9443/")
    assert http2.calls[-1][2]["headers"]["tr_id"] == "TTTC0011U"
    live.us_order("AAPL", "NASD", "SELL", 1, Decimal("1"))
    assert http2.calls[-1][2]["headers"]["tr_id"] == "TTTT1006U"


def test_kis_order_error_redacts_secrets():
    cli, _ = _kis_client("paper", route=lambda m, u, kw: Resp(200, {"rt_cd": "1", "msg_cd": "APBK0013",
                                                                    "msg1": "계좌 12345678 주문 불가 APPKEYAPPKEY"}))
    with pytest.raises(K.KisOrderError) as ei:
        cli.kr_order("005930", "BUY", 1, 70000)
    s = str(ei.value)
    assert "12345678" not in s and "APPKEYAPPKEYAPPKEYAPPKEY" not in s and "APBK0013" in s


def test_target_qty_ticks_and_sell_clamp():
    assert MI.target_qty(50_000_000, Decimal("0.2"), Decimal("71000")) == 140          # 1천만 ÷ 71,000 = 140.8 → 140
    assert MI.target_qty(50_000_000, Decimal("0.1"), Decimal("190"), Decimal("1400")) == 18   # 5백만 ÷ 266,000
    assert MI.target_qty(0, Decimal("0.1"), Decimal("1")) == 0
    assert MI.round_tick("KR", Decimal("71020"), up=True) == Decimal("71100")
    assert MI.round_tick("KR", Decimal("71020"), up=False) == Decimal("71000")
    assert MI.round_tick("KR", Decimal("10003"), up=True, tick="5") == Decimal("10005")   # ETF 5원
    assert MI.round_tick("US", Decimal("189.237"), up=False) == Decimal("189.23")
    assert MI.round_tick("US", Decimal("0.51237"), up=True) == Decimal("0.5124")
    assert MI.clamp_sell(10, 4) == 4 and MI.clamp_sell(3, 10) == 3 and MI.clamp_sell(5, 0) == 0 and MI.clamp_sell(-2, 5) == 0


def _target(positions, fx="1400.0000", enabled=True, kill=False):
    return {"enabled": enabled, "agent_slug": "bot-github", "fx_rate": fx, "kill_switch_on": kill, "positions": positions}


def test_compute_plan_weights_clamp_and_unmanaged_untouched():
    tgt = _target([{"ticker": "005930.KS", "market": "KR", "price": "70000.0000", "weight": "0.200000"},
                   {"ticker": "AAPL", "market": "US", "price": "200.0000", "weight": "0.100000"}])
    kr = {"total_eval_krw": 50_000_000, "positions": {
        "005930": {"qty": 300, "sellable": 50, "avg_price": Decimal("65000"), "price": Decimal("70000")},
        "035720": {"qty": 100, "sellable": 100, "price": Decimal("40000")}}}               # 사람이 산 종목 (관리 밖)
    orders, rows = MI.compute_plan(tgt, kr, {}, managed={}, equity_krw=50_000_000)
    # 삼성: 목표 = 1천만 ÷ 7만 = 142주, 보유 300 → 초과 158 이지만 매도 가능 50 → 50 으로 클램프
    sell = [o for o in orders if o["side"] == "SELL"]
    assert sell == [{"ticker": "005930.KS", "market": "KR", "side": "SELL", "qty": 50, "ref_price": Decimal("70000.0000"),
                     "exch": None, "tick": None}]
    buy = [o for o in orders if o["side"] == "BUY"]
    assert buy[0]["ticker"] == "AAPL" and buy[0]["qty"] == 17                           # 5백만 ÷ (200 × 1400) = 17.8
    assert orders[0]["side"] == "SELL"                                                   # 매도 먼저
    assert all(o["ticker"] != "035720.KS" for o in orders) and all(r["ticker"] != "035720.KS" for r in rows)
    # 미러링이 산 적 있는 종목이 목표에서 빠지면 전량(매도 가능 한도 안) 매도
    orders2, _ = MI.compute_plan(_target([]), kr, {}, managed={"005930.KS": {"market": "KR"}}, equity_krw=50_000_000)
    assert orders2 == [dict(sell[0], qty=50, ref_price=Decimal("70000"))]


def test_compute_plan_min_order_filter_and_unknown_fx():
    tgt = _target([{"ticker": "005930.KS", "market": "KR", "price": "70000", "weight": "0.0015"}])
    orders, _ = MI.compute_plan(tgt, {"total_eval_krw": 50_000_000, "positions": {}}, {}, {}, equity_krw=50_000_000)
    assert orders == []                                                                   # 1주 7만 원 < 10만 원
    tgt2 = _target([{"ticker": "AAPL", "market": "US", "price": "200", "weight": "0.5"}], fx=None)
    orders, rows = MI.compute_plan(tgt2, {"total_eval_krw": 50_000_000, "positions": {}},
                                   {"AAPL": {"qty": 3, "sellable": 3, "price": Decimal("200")}}, {}, equity_krw=50_000_000)
    assert orders == [] and rows[0]["target_qty"] == 3                                    # 환율 모르면 미국은 손대지 않음


class FakeBroker:
    def __init__(self):
        self.orders = []
        self.modifies = []
        self.unfilled = {}
        self.kr = {"total_eval_krw": 50_000_000, "positions": {}}
        self.us = {}
        self.cfg = K.OrderConfig()

    def kr_balance(self):
        return self.kr

    def us_balance(self):
        return self.us

    def kr_order(self, code, side, qty, price):
        self.orders.append(("KR", code, side, qty, price))
        return f"{len(self.orders):010d}"

    def us_order(self, sym, exch, side, qty, price):
        self.orders.append(("US", sym, side, qty, price, exch))
        return f"{len(self.orders):010d}"

    def us_modify(self, sym, exch, odno, qty, price):
        self.modifies.append((sym, odno, qty, price))
        return "0000099999"

    def us_unfilled(self, date):
        return dict(self.unfilled)

    def us_price(self, sym, exch):
        return Decimal("200.00")

    def resolve_us_exch(self, sym):
        return "NASD"


class FakeMain:
    def __init__(self, tgt):
        self.tgt = tgt
        self.synced = []

    def target(self):
        return self.tgt

    def sync(self, payload):
        self.synced.append(payload)
        return {"ok": True}


def test_mirror_engine_sessions_kill_and_us_retry_once():
    tgt = _target([{"ticker": "005930.KS", "market": "KR", "price": "70000.0000", "weight": "0.2"},
                   {"ticker": "AAPL", "market": "US", "price": "200.0000", "weight": "0.1"}])
    b, main = FakeBroker(), FakeMain(tgt)
    sess = {"v": ("closed", "closed")}
    clk = {"t": T0}
    eng = MI.MirrorEngine(b, main, state=MI.MirrorState(), clock=lambda: clk["t"], sessions=lambda now: sess["v"])
    res = eng.step()
    assert {o["status"] for o in res["orders"]} == {"held_closed"} and b.orders == []    # 정규장 외 보류
    assert main.synced[-1]["reconcile_status"] == "drift" and main.synced[-1]["kis_env"] == "paper"
    sess["v"] = ("regular", "closed")
    res = eng.step()
    st = {o["ticker"]: o["status"] for o in res["orders"]}
    assert st == {"005930.KS": "submitted", "AAPL": "held_closed"}
    assert b.orders == [("KR", "005930", "BUY", 142, Decimal("70000"))]
    res = eng.step()                                                                     # 같은 종목 미체결 중복 주문 방지
    assert {o["ticker"]: o["status"] for o in res["orders"]}["005930.KS"] == "inflight"
    # 킬 스위치 켜진 대상 → 매수 보류
    main.tgt = dict(tgt, kill_switch_on=True)
    eng.state.inflight.clear()
    assert eng.step()["orders"][0]["status"] == "held_kill_switch"
    # 미국 매도 → 60초 뒤 미체결 → -1.0% 로 1번만 정정
    main.tgt = _target([])
    eng.state.managed["AAPL"] = {"market": "US", "exch": "NASD"}
    b.us = {"AAPL": {"qty": 5, "sellable": 5, "price": Decimal("200"), "exch": "NASD"}}
    sess["v"] = ("closed", "regular")
    res = eng.step()
    sell = [o for o in b.orders if o[0] == "US"][-1]
    assert sell[2] == "SELL" and sell[3] == 5 and sell[4] == Decimal("200.00")
    odno = MI.norm_odno(res["orders"][-1]["odno"])
    b.unfilled = {odno: 5}
    clk["t"] += 30
    assert eng.retry_us_sells(clk["t"]) == []                                            # 아직 60초 전
    clk["t"] += 31
    out = eng.retry_us_sells(clk["t"])
    assert out[0]["status"] == "repriced" and b.modifies == [("AAPL", odno, 5, Decimal("198.00"))]
    clk["t"] += 120
    assert eng.retry_us_sells(clk["t"]) == [] and len(b.modifies) == 1                   # 1회만


def test_mirror_engine_disabled_reports_without_orders():
    b, main = FakeBroker(), FakeMain(_target([], enabled=False))
    eng = MI.MirrorEngine(b, main, state=MI.MirrorState(), clock=lambda: T0, sessions=lambda n: ("regular", "regular"))
    assert eng.step()["reconcile_status"] == "disabled" and b.orders == []
    assert main.synced[-1]["reconcile_status"] == "disabled"


# ═══ 5. 1번 VM 내부 엔드포인트 (HMAC + 사설 IP) ═════════════
def _flask_http(client, remote="10.0.0.5"):
    def route(m, url, kw):
        path = url.split("//", 1)[1]
        path = path[path.index("/"):]
        if m == "GET":
            r = client.get(path, headers=kw["headers"], environ_base={"REMOTE_ADDR": remote})
        else:
            r = client.post(path, data=kw["data"], headers=kw["headers"], environ_base={"REMOTE_ADDR": remote})
        return Resp(r.status_code, r.get_json())
    return FakeHttp(route)


def _seed_target_agent(db):
    a = models.ArenaAgent(slug="bot-github", nickname="깃허브AI", status="approved", is_active=True, is_builtin=True,
                          daily_start_equity_krw=EX.INITIAL_KRW)
    db.session.add(a)
    db.session.flush()
    db.session.add(models.ArenaWallet(agent_id=a.id, krw_cash=60_000_000, usd_cash=Decimal("0"), reserved_krw=0,
                                      reserved_usd=Decimal("0"), initial_krw=EX.INITIAL_KRW))
    db.session.add(models.ArenaPosition(agent_id=a.id, ticker="005930.KS", market="KR", qty=300,
                                        avg_price=Decimal("65000"), cost_basis_krw=19_500_000, currency="KRW"))
    db.session.add(models.ArenaPosition(agent_id=a.id, ticker="AAPL", market="US", qty=50, avg_price=Decimal("190"),
                                        avg_fx_rate=Decimal("1380"), cost_basis_krw=13_110_000, currency="USD"))
    db.session.commit()
    PRICES.update({"005930.KS": Decimal("70000"), "AAPL": Decimal("200")})
    return a


def test_internal_mirror_target_hmac_private_ip_and_weights(db):
    c = app.test_client()
    path = "/api/arena/v1/internal/mirror-target"
    h = Signer(SECRET).headers("GET", path, b"")
    assert c.get(path, headers=h, environ_base={"REMOTE_ADDR": "8.8.8.8"}).status_code == 403
    bad = dict(h, **{"X-Internal-Sig": "0" * 64})
    assert c.get(path, headers=bad, environ_base={"REMOTE_ADDR": "10.0.0.5"}).status_code == 401
    r = c.get(path, headers=h, environ_base={"REMOTE_ADDR": "10.0.0.5"})
    assert r.status_code == 200 and r.get_json()["enabled"] is False and r.headers["Cache-Control"] == "no-store"
    assert c.get(path, headers=h, environ_base={"REMOTE_ADDR": "10.0.0.5"}).status_code == 401      # 재전송
    _seed_target_agent(db)
    EX.config_set("mirror", {"enabled": True, "agent_slug": "bot-github", "mode": "target_weight"})
    main = MI.MainInternalClient("http://10.0.0.1:8000", SECRET, http=_flask_http(c))
    t = main.target()
    # 총자산 = 6천만 + 300×7만(2,100만) + 50×200×1400(1,400만) = 9,500만
    assert t["enabled"] and t["equity_krw"] == 95_000_000 and t["fx_rate"] == "1400.0000"
    w = {p["ticker"]: p for p in t["positions"]}
    assert w["005930.KS"]["weight"] == "0.221053" and w["AAPL"]["weight"] == "0.147368"
    assert w["005930.KS"]["tick_size"] == "100.0000" and w["AAPL"]["price"] == "200.0000"
    EX.config_set("mirror", {"enabled": True, "agent_slug": "nope"})
    assert main.target()["enabled"] is False


def test_internal_mirror_sync_updates_positions_and_config(db):
    c = app.test_client()
    db.session.add(models.ArenaMirrorPosition(ticker="035720.KS", market="KR", qty=7, reconcile_status="awaiting_sync"))
    db.session.commit()
    EX.config_set("mirror", {"enabled": True, "agent_slug": "bot-github", "mode": "target_weight"})
    main = MI.MainInternalClient("http://10.0.0.1:8000", SECRET, http=_flask_http(c))
    out = main.sync({"reconciled_at": T0, "kis_env": "paper", "reconcile_status": "drift", "kis_equity_krw": 50_000_000,
                     "positions": [{"ticker": "005930.KS", "market": "KR", "kis_qty": 100, "target_qty": 142,
                                    "avg_price": "65000", "status": "drift"},
                                   {"ticker": "AAPL", "market": "US", "kis_qty": 17, "target_qty": 17, "status": "ok"}],
                     "orders": [{"ticker": "005930.KS", "status": "submitted"}, {"ticker": "AAPL", "status": "held_closed"}],
                     "enabled": False, "agent_slug": "hijack"})
    assert out == {"ok": True, "positions": 2, "reconcile_status": "drift"}
    rows = {m.ticker: m for m in models.ArenaMirrorPosition.query.all()}
    assert set(rows) == {"005930.KS", "AAPL"} and rows["005930.KS"].qty == 100 and rows["AAPL"].reconcile_status == "ok"
    cfg = EX.config_get("mirror")
    assert cfg["enabled"] is True and cfg["agent_slug"] == "bot-github"                   # 2번 VM 은 설정을 못 바꿈
    assert cfg["reconcile_status"] == "drift" and cfg["kis_env"] == "paper" and cfg["drift_count"] == 1
    assert cfg["last_orders"] == {"submitted": 1, "held_closed": 1}
    # 오류 보고는 마지막 잔고를 지우지 않는다
    main.sync({"kis_env": "paper", "reconcile_status": "error", "error": "balance:HTTP 500", "positions": []})
    assert models.ArenaMirrorPosition.query.count() == 2 and EX.config_get("mirror")["last_error"] == "balance:HTTP 500"
    # 잘못된 본문 · 서명
    path = "/api/arena/v1/internal/mirror-sync"
    signer = Signer(SECRET)
    for body in ({"reconcile_status": "great"}, {"reconcile_status": "ok", "kis_env": "prod"},
                 {"reconcile_status": "ok", "positions": [{"ticker": "BAD TICKER!", "kis_qty": 1}]},
                 {"reconcile_status": "ok", "positions": [{"ticker": "AAPL", "kis_qty": -1}]}):
        raw = json.dumps(body).encode()
        h = signer.headers("POST", path, raw)
        r = c.post(path, data=raw, headers=dict(h, **{"Content-Type": "application/json"}),
                   environ_base={"REMOTE_ADDR": "10.0.0.5"})
        assert r.status_code == 400, body
    raw = b'{"reconcile_status":"ok"}'
    h = Signer("w" * 40).headers("POST", path, raw)
    assert c.post(path, data=raw, headers=h, environ_base={"REMOTE_ADDR": "10.0.0.5"}).status_code == 401


def test_end_to_end_mirror_step_through_real_endpoints(db):
    c = app.test_client()
    _seed_target_agent(db)
    EX.config_set("mirror", {"enabled": True, "agent_slug": "bot-github", "mode": "target_weight"})
    b = FakeBroker()
    b.kr = {"total_eval_krw": 95_000_000, "positions": {}}
    eng = MI.MirrorEngine(b, MI.MainInternalClient("http://10.0.0.1:8000", SECRET, http=_flask_http(c)),
                          state=MI.MirrorState(), clock=lambda: T0, sessions=lambda n: ("regular", "closed"))
    res = eng.step()
    assert b.orders[0][:4] == ("KR", "005930", "BUY", 300)                               # 같은 총자산 → 같은 수량
    assert res["reconcile_status"] == "drift"
    rows = {m.ticker: m.qty for m in models.ArenaMirrorPosition.query.all()}
    assert rows == {"005930.KS": 0, "AAPL": 0} and EX.config_get("mirror")["last_sync_at"] == T0


# ═══ 6. 온보딩 · /spec · /context ════════════════════
def test_spec_onboarding_headers_and_placeholders(db):
    c = app.test_client()
    spec = c.get("/api/arena/v1/spec").get_json()
    assert "X-Agent-Key" in spec["headers"] and "Idempotency-Key" in spec["headers"]
    assert "idempotency_conflict" in spec["headers"]["Idempotency-Key"]["notes"]
    assert len(spec["onboarding"]) >= 4 and any("1번만" in s or "한 번" in s for s in spec["onboarding"])
    assert set(spec["quick_start"]) >= {"context", "order", "pending"} and spec["version"] == "arena-v1-pr4"
    blob = json.dumps(spec, ensure_ascii=False)
    assert "<YOUR_DOMAIN>" in blob and "<YOUR_AGENT_KEY>" in blob
    assert not re.search(r"https?://(?!<)[a-z0-9.-]+\.(com|net|io|kr|dev)", blob)      # 실제 도메인 없음
    doc = _read("docs/arena_agent_onboarding.md")
    assert "<YOUR_DOMAIN>" in doc and "X-Agent-Key" in doc and "Idempotency-Key" in doc and "/spec" in doc
    assert not re.search(r"https?://(?!<)[a-z0-9.-]+\.(com|net|io|kr|dev)", doc)


def test_context_includes_market_summary_when_available(db):
    _wire(market_ctx=lambda: {"indices": [{"symbol": "^KS11", "value": 2500.5}], "regime": "neutral"})
    out = PROV.provision(db, models, PROV.builtin_specs({}))
    c = app.test_client()
    j = c.get("/api/arena/v1/context", headers={"X-Agent-Key": out[0]["key"]}).get_json()
    assert j["market"]["indices"][0]["symbol"] == "^KS11" and j["spec_version"] == "arena-v1-pr4"

    def boom():
        raise RuntimeError("x")
    _wire(market_ctx=boom)
    j = c.get("/api/arena/v1/context", headers={"X-Agent-Key": out[1]["key"]}).get_json()
    assert "market" not in j and "equity_krw" in j


# ═══ 7. 가드레일 · CSS · 버전 · 의존성 ═══════════════════
def test_nickname_check_button_nowrap_css_and_versions():
    css = _read("static/css/style.css")
    i = css.index("PR 3")
    rule = re.search(r"\.ar-inline\s*>\s*button\s*\{([^}]*)\}", css[i:])
    assert rule and "white-space: nowrap" in rule.group(1) and "flex-shrink: 0" in rule.group(1)
    assert "gradient" not in css[i:]
    for t in ("ai_bots", "index", "portfolio", "screener", "trading"):
        assert ver(_read(f"templates/{t}.html"), "style.css") >= 267, t
    assert sw_ver(_read("static/service-worker.js")) >= 305
    js = _read("static/js/arena.js")
    assert "innerHTML" not in js and "paper_only" not in js and ver(_read("templates/ai_bots.html"), "arena.js") >= 19


def test_worker_stays_zero_pandas_and_requests_only():
    req = "\n".join(ln.split("#", 1)[0] for ln in _read("arena_worker/requirements.txt").lower().splitlines())
    for bad in ("pandas", "numpy", "yfinance", "openai", "sqlalchemy", "psycopg"):
        assert bad not in req
    for f in ("arena_worker/bots/llm_client.py", "arena_worker/bots/runner.py", "arena_worker/brokers/kis_order.py",
              "arena_worker/mirror.py"):
        src = _read(f)
        for bad in ("import openai", "import pandas", "import numpy", "yfinance", "sqlalchemy", "from app import",
                    "from services", "import models"):
            assert bad not in src, (f, bad)
    env = _read("arena_worker/.env.example")
    for n in range(1, 5):
        assert f"ARENA_BOT_{n}_ENABLED=false" in env and f"ARENA_BOT_{n}_AGENT_KEY=<" in env
    for host in ("https://models.github.ai/inference", "https://openrouter.ai/api/v1", "https://api.mistral.ai/v1",
                 "https://api.cloudflare.com/client/v4/accounts/<ACCOUNT_ID>/ai/v1"):
        assert host in env
    assert "KIS_ENV=paper" in env and "KIS_LIVE_CONFIRMED=false" in env
    for k in re.findall(r"^([A-Z0-9_]*(?:KEY|SECRET|TOKEN))=(.*)$", env, re.M):
        assert k[1] == "" or k[1].startswith("<"), k                                    # 비밀 값은 비우거나 자리표시자


def test_server_loopback_skips_ip_pin_but_keeps_hmac():
    from arena_worker import config as cfgmod
    from arena_worker.server import Worker, make_server
    import http.client
    import threading
    cfg = cfgmod.Config(shared_secret=SECRET, allowed_main_vm_ip="10.9.9.9")
    w = Worker(cfg, clock=lambda: T0)
    srv = make_server(w, cfg, host="127.0.0.1", port=0)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        port = srv.server_address[1]
        path = "/internal/quote?ticker=005930.KS"

        def get(headers):
            cn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            cn.request("GET", path, headers=headers)
            r = cn.getresponse()
            return r.status, json.loads(r.read() or b"{}")
        st, j = get(Signer(SECRET).headers("GET", path, b""))
        assert st == 200 and "acml_vol" in j
        assert get({})[0] == 401
    finally:
        srv.shutdown()


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))


# ── M6: 시세 미확인 지정가 → limit_price_out_of_band 면 다음 사이클 watch 자동 등록 ──────────
def test_m6_prompt_has_quote_check_rule_and_stays_neutral():
    sp = R.system_prompt()
    assert ("watch_quotes에 현재가가 없는 종목은 추측 가격으로 바로 LIMIT 주문을 내지 말고, 먼저 WATCH에 등록해 "
            "다음 사이클에서 실제 현재가를 확인한 뒤 주문하라.") in sp
    assert "어떤 전략도 강제하지 않으니" in sp
    for bad in ("공격형", "안정형", "보수적", "모멘텀 전략", "persona", "페르소나:"):
        assert bad not in sp


class BandServer(FakeArenaServer):
    """NVDA · TSLA 지정가는 ±30% 밖으로 거부, 나머지는 기본 흉내."""

    def __call__(self, m, url, kw):
        path = url.split("/api/arena/v1", 1)[1]
        if m == "POST" and path == "/orders" and kw["json"]["ticker"] in ("NVDA", "TSLA", "005930.KS"):
            self.posts.append((path, kw["json"], dict(kw["headers"])))
            return Resp(400, {"error": "limit_price_out_of_band", "message": "지정가가 현재가(129) 대비 ±30% 범위를 벗어났습니다",
                              "current_price": "129.0000"})
        return super().__call__(m, url, kw)


def _ord(t, lim, otype="LIMIT"):
    a = {"type": "ORDER", "ticker": t, "side": "BUY", "order_type": otype, "qty": 1, "journal": JOURNAL}
    if otype == "LIMIT":
        a["limit_price"] = lim
    return a


def test_m6_out_of_band_unquoted_limit_auto_watch():
    srv = BandServer()
    dec = {"summary": "s", "watchlist": ["AAPL"], "actions": [_ord("NVDA", "800.00"), _ord("MSFT", "400.00")]}
    llms = {"bot-github": CaptureLLM(dec)}
    env = {k: v for k, v in SLOT_ENV.items() if k.startswith("ARENA_BOT_1_")}
    r, http = _runner(llms, srv, env=env)
    res = r.run_once()[0]
    assert res["ok"] and len([p for p in srv.posts if p[0] == "/orders"]) == 2      # 주문은 그대로 보냄
    nv = res["results"][0]
    assert nv["error"] == "limit_price_out_of_band" and nv["ticker"] == "NVDA" and nv["order_type"] == "LIMIT"
    assert res["auto_watch"] == ["NVDA"]
    assert r.state["bot-github"].watch == ["NVDA", "AAPL"]                          # 다음 사이클 맨 앞
    r.run_once(now=T0 + 3000)
    assert any("/quote?ticker=NVDA" in c[1] for c in http.calls)                    # 다음 턴 실제 시세 조회


def test_m6_auto_watch_skips_quoted_other_errors_and_caps():
    st = R.BotState()
    st.watch = ["A1", "A2", "A3", "A4", "A5", "A6", "A7", "A8", "A9", "A10"]
    results = [
        {"type": "ORDER", "ok": False, "status": 400, "error": "limit_price_out_of_band", "ticker": "005930.KS",
         "order_type": "LIMIT"},                                                    # 이번 사이클 시세 있음 → 제외
        {"type": "ORDER", "ok": False, "status": 400, "error": "tick_size", "ticker": "TSLA", "order_type": "LIMIT"},
        {"type": "ORDER", "ok": False, "status": 400, "error": "limit_price_out_of_band", "ticker": "nvda",
         "order_type": "LIMIT"},
        {"type": "ORDER", "ok": False, "status": 400, "error": "limit_price_out_of_band", "ticker": "NVDA",
         "order_type": "LIMIT"},                                                    # 중복
        {"type": "ORDER", "ok": True, "ticker": "AMD", "status": "PENDING"},
    ]
    added = R._watch_out_of_band(st, results, {"005930.KS"})
    assert added == ["NVDA"] and st.watch == ["NVDA", "A1", "A2", "A3", "A4", "A5", "A6", "A7", "A8", "A9"]  # 최대 10개 유지
    assert R._watch_out_of_band(st, [], set()) == [] and st.watch[0] == "NVDA"


def test_m6_quoted_ticker_out_of_band_not_rewatched():
    srv = BandServer()
    dec = {"summary": "s", "watchlist": [], "actions": [_ord("005930.KS", "40000")]}
    llms = {"bot-github": CaptureLLM(dec)}
    env = {k: v for k, v in SLOT_ENV.items() if k.startswith("ARENA_BOT_1_")}
    r, _http = _runner(llms, srv, env=env)
    r.state["bot-github"].watch = ["005930.KS"]                                     # 이번 사이클 watch_quotes 에 현재가 있음
    res = r.run_once()[0]
    assert res["results"][0]["error"] == "limit_price_out_of_band" and res["auto_watch"] == []
    assert r.state["bot-github"].watch == []                                        # LLM 이 비운 watchlist 그대로


# ── PR M13 — 장외 저빈도 사이클 · 동시 재시작 502 재시도 · 관심 종목 디스크 영속화 ──
_BOTS4 = ("bot-github", "bot-openrouter", "bot-mistral", "bot-cloudflare")


def _hold_llms():
    return {s: CaptureLLM({"actions": [{"type": "HOLD"}]}) for s in _BOTS4}


def test_m13_extended_low_frequency_cycle():
    clk = {"t": T0}
    sess = {"v": ("afterhours", "closed")}
    pos = [{"ticker": "005930.KS", "price": "70000", "stop_loss_price": None}]
    r, _ = _runner(_hold_llms(), FakeArenaServer(positions=pos), clock=lambda: clk["t"],
                   sessions=lambda now: sess["v"], interval_min=50, stagger_sec=0)
    assert r.extended_interval == 150 * 60 and r.market_mode(T0) == "extended" and r.market_open(T0)
    assert len([d for d in r.tick() if not d.get("trigger")]) == 4                # 장외 첫 사이클
    pos[0]["price"] = "75000"                                                       # +7% 급등이어도
    r.last_event_poll = 0
    clk["t"] = T0 + 50 * 60
    assert r.tick() == []                                                           # 50분 뒤 장외: 건너뜀 · 긴급 이벤트도 없음
    clk["t"] = T0 + 150 * 60
    assert len(r.tick()) == 4 and all(not d.get("trigger") for d in r.history[-4:])  # 150분 뒤 실행
    sess["v"] = ("closed", "closed")                                                # 주말 · 완전 휴장
    clk["t"] = T0 + 1000 * 60
    assert r.market_mode(clk["t"]) == "closed" and r.tick() == []
    # extended_interval_min=0 이면 예전처럼 정규장 전용
    r0, _ = _runner(_hold_llms(), FakeArenaServer(), sessions=lambda now: ("afterhours", "overnight"),
                    extended_interval_min=0)
    assert r0.market_mode(T0) == "closed" and r0.tick() == []


def test_m13_extended_to_regular_transition():
    t0830 = datetime(2026, 12, 15, 8, 30, tzinfo=KST).timestamp()
    clk = {"t": t0830}

    def sess(now):
        hm = datetime.fromtimestamp(now, KST).strftime("%H%M")
        return ("regular" if hm >= "0900" else "premarket", "closed")

    r, _ = _runner(_hold_llms(), FakeArenaServer(), clock=lambda: clk["t"], sessions=sess, stagger_sec=0)
    assert len(r.tick()) == 4                                                       # 08:30 장외 실행
    assert r.next_due["bot-github"] == t0830 + 150 * 60
    clk["t"] = t0830 + 30 * 60                                                      # 09:00 정규장 — 아직 50분 안 지남
    assert r.tick() == []
    clk["t"] = t0830 + 50 * 60                                                      # 09:20 — 150분이 아니라 바로 실행
    assert len([d for d in r.tick() if not d.get("trigger")]) == 4
    assert r.next_due["bot-github"] == t0830 + 100 * 60


def test_m13_get_retry_on_502_and_start_delay():
    n = {"ctx": 0}
    base = FakeArenaServer()

    def flaky(m, url, kw):
        if m == "GET" and url.endswith("/context"):
            n["ctx"] += 1
            if n["ctx"] <= 2:
                return Resp(502, {"error": "bad_gateway"})
        return base(m, url, kw)

    waits = []
    api = R.ArenaApi("https://main.example.invalid", "ak_1_" + "x" * 30, http=FakeHttp(flaky), sleep=waits.append)
    assert api.get("/context")["sessions"] == {"KR": "regular"} and n["ctx"] == 3 and waits == [2.0, 5.0]
    # 3번 연속 502 면 실패 (재시도 최대 2회)
    n["ctx"] = -10
    with pytest.raises(R.ArenaApiError) as ei:
        api.get("/context")
    assert ei.value.status == 502 and n["ctx"] == -7
    # 4xx 는 재시도 없음 · POST 는 GET 재시도 규칙 밖
    calls = []

    def bad(m, url, kw):
        calls.append(m)
        return Resp(502 if m == "POST" else 404, {"error": "x"})

    api2 = R.ArenaApi("https://main.example.invalid", "ak_1_" + "x" * 30, http=FakeHttp(bad), sleep=lambda s: None)
    with pytest.raises(R.ArenaApiError):
        api2.get("/context")
    with pytest.raises(R.ArenaApiError):
        api2.post("/journal", {"x": 1})
    assert calls == ["GET", "POST"]
    # start_delay: 0초엔 실행 안 함, 20초 뒤 실행
    clk = {"t": T0}
    r, _ = _runner(_hold_llms(), FakeArenaServer(), clock=lambda: clk["t"], start_delay_sec=20)
    assert [r.next_due[s.slug] - T0 for s in r.slots] == [20, 140, 260, 380]
    assert r.tick() == []
    clk["t"] = T0 + 20
    assert [d["slug"] for d in r.tick() if not d.get("trigger")] == ["bot-github"]
    # build_runner: 기본 시작 지연 20초 · 장외 150분 · env 로 조정
    br = R.build_runner(dict(SLOT_ENV, ARENA_MAIN_API_URL="https://main.example.invalid",
                             ARENA_BOT_WATCH_PATH=os.path.join(tempfile.mkdtemp(), "w.json")), http=FakeHttp(base))
    assert br.start_delay == 20 and br.extended_interval == 150 * 60 and br.watch_store is not None
    br2 = R.build_runner(dict(SLOT_ENV, ARENA_BOT_START_DELAY_SEC="0", ARENA_BOT_EXTENDED_INTERVAL_MIN="0",
                              ARENA_BOT_WATCH_PATH=os.path.join(tempfile.mkdtemp(), "w.json")), http=FakeHttp(base))
    assert br2.start_delay == 0 and br2.extended_interval == 0


def test_m13_watch_store_persists_across_restart():
    path = os.path.join(tempfile.mkdtemp(), "sub", "bot_watch.json")
    llms = {s: CaptureLLM({"actions": [{"type": "HOLD"}], "watchlist": ["nvda", "005930.KS"]}) for s in _BOTS4}
    r, _ = _runner(llms, FakeArenaServer(), watch_store=R.WatchStore(path))
    r.run_once()
    assert r.state["bot-github"].watch == ["NVDA", "005930.KS"]
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600 and not os.path.exists(path + ".tmp")
    with open(path, encoding="utf-8") as f:
        assert json.load(f)["bot-mistral"] == ["NVDA", "005930.KS"]
    # 재시작: 새 Runner 가 파일에서 watch 복원 → 첫 사이클부터 watch_quotes 로 시세 확인
    llms2 = _hold_llms()
    r2, http2 = _runner(llms2, FakeArenaServer(), watch_store=R.WatchStore(path))
    assert all(r2.state[s].watch == ["NVDA", "005930.KS"] for s in _BOTS4)
    r2.run_once()
    assert any(u.endswith("/quote?ticker=NVDA") for m, u, _kw in http2.calls if m == "GET")
    user = llms2["bot-github"].messages[0][-1]["content"]
    assert "watch_quotes" in user and "NVDA" in user and "005930.KS" in user
    # 깨진 파일 · 메모리 전용은 빈 목록
    with open(path, "w", encoding="utf-8") as f:
        f.write("{broken")
    assert R.WatchStore(path).get("bot-github") == [] and R.WatchStore(None).get("x") == []


def test_m14_system_prompt_has_no_example_numbers():
    sp = R.system_prompt()
    assert "71000" not in sp and "005930.KS" not in R.OUTPUT_FORMAT and '"AAPL"' not in R.OUTPUT_FORMAT
    assert "<티커>" in sp and "<watch_quotes의_현재가_기준_가격>" in sp


# ── M15: 관심종목 PUT /watchlist 동기화 (fail-soft) ─────────────────────────
class WatchServer(FakeArenaServer):
    def __init__(self, fail=False):
        super().__init__()
        self.puts, self.fail = [], fail

    def __call__(self, m, url, kw):
        if m == "PUT":
            path = url.split("/api/arena/v1", 1)[1]
            self.puts.append((path, kw["json"], kw["headers"].get("X-Agent-Key", "")[:3]))
            if self.fail:
                return ConnectionError("down")
            return Resp(200, {"ok": True, "watchlist": kw["json"]["tickers"]})
        return super().__call__(m, url, kw)


def test_m15_runner_puts_watchlist_only_when_changed():
    slugs = ("bot-github", "bot-openrouter", "bot-mistral", "bot-cloudflare")
    llms = {s: CaptureLLM({"actions": [{"type": "HOLD"}], "watchlist": ["nvda", "005930.KS"]}) for s in slugs}
    srv = WatchServer()
    r, _http = _runner(llms, srv)
    assert all(x["ok"] for x in r.run_once())
    assert len(srv.puts) == 4 and all(p == ("/watchlist", {"tickers": ["NVDA", "005930.KS"]}, "ak_") for p in srv.puts)
    r.run_once()                                                                # 그대로면 다시 보내지 않음
    assert len(srv.puts) == 4
    llms["bot-github"].decision = {"actions": [{"type": "HOLD"}], "watchlist": ["AMD"]}
    r.run_once()
    assert len(srv.puts) == 5 and srv.puts[-1][1] == {"tickers": ["AMD"]}


def test_m15_runner_watchlist_put_failure_is_fail_soft_and_dry_run_skips():
    slugs = ("bot-github", "bot-openrouter", "bot-mistral", "bot-cloudflare")
    order = {"type": "ORDER", "ticker": "005930.KS", "side": "BUY", "order_type": "MARKET", "qty": 1,
             "journal": JOURNAL}
    llms = {s: CaptureLLM({"actions": [order], "watchlist": ["NVDA"]}) for s in slugs}
    srv = WatchServer(fail=True)
    r, _http = _runner(llms, srv)
    res = r.run_once()
    assert all(x["ok"] for x in res) and len(srv.puts) == 4                    # 사이클 · 주문은 그대로
    assert sum(1 for p in srv.posts if p[0] == "/orders") == 4
    assert r.watch_sent == {}                                                   # 실패 → 다음 사이클에 다시 시도
    srv.fail = False
    r.run_once()
    assert len(srv.puts) == 8 and r.watch_sent["bot-github"] == ["NVDA"]
    # 복원된 관심종목은 재시작 뒤 첫 사이클에 1번 전송, dry_run 은 전송 안 함
    srv2 = WatchServer()
    rd, _h = _runner({s: CaptureLLM({"actions": [{"type": "HOLD"}]}) for s in slugs}, srv2, dry_run=True)
    rd.state["bot-github"].watch = ["AAPL"]
    rd.run_once()
    assert srv2.puts == []


def test_m15_watch_cap_is_ten_everywhere():
    assert R.WATCH_MAX == 10 and L.WATCHLIST_MAX == 10
    assert "최대 10개" in R.OUTPUT_FORMAT and "최대 5개" not in R.OUTPUT_FORMAT
    d = L.validate_decision({"actions": [{"type": "HOLD"}], "watchlist": [f"T{i}" for i in range(12)]})
    assert d["watchlist"] == [f"T{i}" for i in range(10)]
