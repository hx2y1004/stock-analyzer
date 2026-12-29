"""커스텀 v2.9 PR 3 — ✨ AI로 채우기: AI 답 정리 · 하루 한도 · 권한 · 실패. 네트워크 없음(ai_json 은 가짜)."""
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "tests")]
import pytest

import test_lab_runner_stage4 as S4
from services import lab_ai_draft as AI, lab_config as LC
from test_lab_custom_v2 import v2
from test_lab_phase2_pr2b import dip
from test_lab_runner_stage4 import CLOCK, EX, M, P2, U, kst, web

fresh, _env = S4.fresh, S4._env
CHIPS = [{"label": f"칩{i}", "prompt": f"바꿔 줘 {i}"} for i in range(1, 4)]
URL = f"{U}/ai-draft"


@pytest.fixture(autouse=True)
def ai(_env, monkeypatch):
    """가짜 AI. box["out"] = 답(예외면 던짐), box["calls"] = 받은 것, box["db"] = ai_cache"""
    box = {"out": None, "calls": [], "db": {}, "key": True}

    def ask(system, user, max_tokens, label, **k):
        box["calls"].append(json.loads(user))
        if isinstance(box["out"], Exception):
            raise box["out"]
        return box["out"]

    class Cache:
        get = staticmethod(lambda k, use_mem=True: (box["db"][k], None) if k in box["db"] else None)
        put = staticmethod(lambda k, t, kind, v, model=None, ttl=None, use_mem=True: box["db"].__setitem__(k, v))
    monkeypatch.delenv("LAB_AI_DRAFT_DAILY_CAP", raising=False)
    monkeypatch.setattr(AI, "D", {"ai_json": ask, "ai_cache": Cache, "has_any_ai_key": lambda: box["key"], "kr_ticker": lambda c: c + (".KQ" if c == "247540" else ".KS")})
    AI._MEM.clear()
    CLOCK["t"] = kst(12)
    return box


def out(config, **kw):
    return {"base": "new", "config": config, "summary_1line": "한 줄", "tweak_chips": CHIPS, "warnings": [], **kw}


def build(config, current=None, **kw):
    z = AI.build(out(config, **kw), current)
    assert LC.normalize_config(z["config"]) == z["config"] and LC.pending(z["config"]) == [] and LC.validate_strategy_config(z["config"])["version"] == 2
    return z


# ── 1. 문장 → 설정 ──────────────────────────────────────────────────────
def test_draft_end_to_end(web, ai):
    d = dip()
    ai["out"] = out({k: d[k] for k in ("markets", "sessions", "universe", "buy", "exit", "trade_fill_enabled", "fill_share")}, initial_krw=1_500_000, summary_1line="급등주를 애프터장에서 5% 싸게 사는 전략")
    r = web.post(URL, json={"prompt": "  미국 본장 +16% 소형주\n애프터장 -5% 급락 줍기 "})
    z = r.get_json()
    assert r.status_code == 200 and r.headers["Cache-Control"] == "no-store" and set(z) == {"config", "initial_krw", "summary_1line", "tweak_chips", "warnings"}
    assert z["config"] == LC.normalize_config(d) and (z["initial_krw"], z["summary_1line"], z["tweak_chips"], z["warnings"]) == (1_500_000, "급등주를 애프터장에서 5% 싸게 사는 전략", CHIPS, [])
    assert ai["calls"] == [{"request": "미국 본장 +16% 소형주 애프터장 -5% 급락 줍기", "current_config": None}] and not M.ArenaAgent.query.count()
    made = web.post(f"{U}/agents", json={"name": "저녁", "strategy_config": z["config"], "initial_krw": z["initial_krw"]})
    assert made.status_code == 201


def test_tweak_changes_only_what_was_asked(web, ai):
    cur = LC.normalize_config(dip())
    ai["out"] = out({"exit": {"stop_loss_pct": 10}}, base="current")
    z = web.post(URL, json={"prompt": "손절을 줄여 줘", "current_config": {**cur, "owner_user_id": 99}}).get_json()
    assert z["config"] == {**cur, "exit": {**cur["exit"], "stop_loss_pct": 10}} and "owner_user_id" not in z["config"]
    assert ai["calls"][0]["current_config"] == cur
    ai["out"] = out({"exit": {"max_hold_days": 3}}, base="new")          # 새 전략이라고 하면 처음부터
    assert web.post(URL, json={"prompt": "눌림목", "current_config": cur}).get_json()["config"]["universe"]["source"] == "rule_us_pool"
    ai["out"] = out({"exit": {"take_profit_pct": 12}}, base="current")   # v1 봇 · 매도 조건을 아직 안 적은 폼
    assert web.post(URL, json={"prompt": "익절 12%", "current_config": {**S4.CFG}}).get_json()["config"]["exit"]["take_profit_pct"] == 12
    assert web.post(URL, json={"prompt": "익절 12%", "current_config": v2(exit={})}).status_code == 200
    assert web.post(URL, json={"prompt": "익절 12%", "current_config": {"version": 9}}).status_code == 400


def test_unsupported_values_are_removed_with_a_note():
    z = build({"overnight": True, "sessions": {"US": ["regular", "overnight", "lunch"]}, "markets": ["US", "JP"], "sector": "반도체", "buy": {"anchor": "뉴스", "news_score": 5},
               "universe": {"source": "AI추천", "market_na": "exclude"}, "exit": {"stop_loss_pct": 7}, "owner_user_id": 3})
    c, w = z["config"], " / ".join(z["warnings"])
    assert c["overnight"] is False and c["sessions"] == {"US": ["regular"]} and c["markets"] == ["US"] and c["buy"]["anchor"] == "pullback_from_high" and c["universe"]["source"] == "rule_us_pool"
    assert all(t in w for t in ("lunch", "JP", "sector", "news_score", "매수 기준", "종목 고르는 방법")) and "owner_user_id" not in c and c["universe"]["market_na"] == "pass"
    assert build({"overnight": True, "universe": {"source": "top_turnover"}, "exit": {"max_hold_days": 3}})["config"]["sessions"] == {"US": ["regular"]}


@pytest.mark.parametrize("config", [{"universe": {"source": "evening_movers"}, "markets": ["US", "KR"]}, {"buy": {"anchor": "extended_close", "order_near_pct": 2, "entry_window_ny": ["16:01", "17:00"]}}, {"sessions": {"US": ["overnight"]}}, {"sessions": ["overnight"]}, {"overnight": True}])
def test_overnight_needs_the_evening_movers(config):
    """저녁 급등주 · 애프터장 마지막 값 · 주간거래 가운데 하나만 말해도 셋을 함께 채움"""
    c = build({**config, "exit": {"force_close_eod": True, "stop_loss_pct": 20}})["config"]
    assert (c["markets"], c["sessions"], c["overnight"], c["universe"]["source"], c["buy"]["anchor"], c["buy"]["order_near_pct"], c["buy"]["entry_window_ny"], c["buy"]["limit_offset_pct"], c["trade_fill_enabled"], c["exit"]["force_close_eod"]) \
        == (["US"], {"US": ["overnight"]}, False, "evening_movers", "extended_close", None, None, -10, True, True)


def test_numbers_out_of_range_are_clamped():
    z = build({"universe": {"source": "top_turnover", "max_candidates": 40}, "buy": {"max_positions": 99, "max_single_weight_pct": "250%", "pullback_atr": None, "max_positions_by_market": {"US": 50}, "conditions": {"rsi_max": 140, "above_ma50": "true"}},
               "exit": {"stop_loss_pct": -7, "take_profit_pct": "1,200", "max_hold_days": 2.6}, "fill_share": 30})
    c, w = z["config"], " / ".join(z["warnings"])
    assert (c["buy"]["max_positions"], c["buy"]["max_single_weight_pct"], c["buy"]["pullback_atr"], c["buy"]["max_positions_by_market"]["US"]) == (20, 100, 2.5, 20) and c["buy"]["conditions"]["rsi_max"] == 100 and c["buy"]["conditions"]["above_ma50"] is True
    assert (c["exit"]["take_profit_pct"], c["exit"]["max_hold_days"], c["exit"]["tp_mode"], c["fill_share"], c["universe"]["max_candidates"]) == (1000, 3, "single", 1, 15)
    assert "최대 보유 종목 수 값을 쓸 수 있는 범위로 바꿨습니다: 20" in w and "15종목까지만" in w


@pytest.mark.parametrize("config, check, note", [
    ({"buy": {"anchor": "regular_close"}, "markets": ["US", "KR"], "exit": {"take_profit_pct": 4, "force_close_eod": True}}, lambda c: (c["universe"]["source"], c["markets"], c["sessions"], c["buy"]["limit_offset_pct"], c["exit"]["max_hold_days"]) == ("market_movers", ["US"], {"US": ["after"]}, -5, 2), "다음 거래일까지"),
    ({"buy": {"anchor": "high20_break", "order_near_pct": 2}, "sessions": {"US": ["regular", "after"]}, "exit": {"tp_stages": [{"pct": 20, "sell_pct": 60}, {"pct": 10, "sell_pct": 60}]}}, lambda c: (c["buy"]["limit_offset_pct"], c["buy"]["order_near_pct"], c["sessions"]["US"], c["exit"]["tp_mode"], [s["pct"] for s in c["exit"]["tp_stages"]], sum(s["sell_pct"] for s in c["exit"]["tp_stages"])) == (1, None, ["regular"], "fixed_stages", [10, 20], 100), "정규장에서만"),
    ({"markets": ["KR", "KR_ETF"], "exit": {"max_hold_days": 5}}, lambda c: c["universe"]["source"] == "top_turnover" and c["sessions"] == {"KR": ["regular"]}, None),
    ({"exit": {}}, lambda c: c["exit"]["stop_loss_pct"] == 8, "매도 조건이 없어"),
    ({"exit": {"tp_mode": "atr_mult", "max_hold_days": 3}}, lambda c: c["exit"]["tp_mode"] == "none", "익절 방식"),
    ({"exit": {"stop_loss_pct": 5, "stop_basis": "close"}}, lambda c: c["exit"]["stop_basis"] == "touch", "비상 손절"),
    ({"exit": {"stop_loss_pct": 5, "trailing_activate_pct": 5}}, lambda c: c["exit"]["trailing_activate_pct"] is None, "추적 익절"),
    ({"buy": {"anchor": "vwap"}, "exit": {"vwap_loss": True, "force_close_eod": True}}, lambda c: c["exit"]["vwap_loss"] is False, "VWAP"),
    ({"buy": {"entry_window_ny": ["아침", "저녁"]}, "exit": {"stop_loss_pct": 5}}, lambda c: c["buy"]["entry_window_ny"] is None, "매수 시간"),
    ({"universe": {"source": "manual"}, "exit": {"stop_loss_pct": 5}}, lambda c: c["universe"]["source"] == "top_turnover", "종목 코드가 없어"),
    ({"markets": ["KR"], "universe": {"source": "manual", "manual_tickers": ["247540.KS", "005930", "삼성전자", "AAPL"]}, "exit": {"stop_loss_pct": 5}}, lambda c: c["universe"]["manual_tickers"] == ["247540.KQ", "005930.KS"], "알아볼 수 없어"),
    ({"universe": {"source": "top_turnover", "reg_turnover_usd_min": 5e6, "reg_turnover_usd_max": 2e5}, "exit": {"stop_loss_pct": 5}}, lambda c: c["universe"]["reg_turnover_usd_min"] == 2e5, None)])
def test_impossible_combinations_are_repaired(config, check, note):
    z = build(config)
    assert check(z["config"]), z
    assert note is None or note in " / ".join(z["warnings"]), z["warnings"]


def test_text_is_trimmed_and_chips_are_filled():
    z = build({"exit": {"stop_loss_pct": 5}}, summary_1line=" 가\n나 " + "다" * 300, tweak_chips=[{"label": "하나", "prompt": "a"}, {"label": "하나", "prompt": "b"}, "x", {"label": "빈"}], warnings=["뉴스 점수는 쓸 수 없습니다", 3, ""], initial_krw=12_345_678)
    assert z["summary_1line"].startswith("가 나 다") and len(z["summary_1line"]) == 120 and [c["label"] for c in z["tweak_chips"]] == ["하나"] + [c["label"] for c in AI.CHIPS[:2]] and z["warnings"] == ["뉴스 점수는 쓸 수 없습니다"] and z["initial_krw"] == 12_350_000
    assert build({"exit": {"stop_loss_pct": 5}}, initial_krw=5)["initial_krw"] == 1_000_000 and build({"exit": {"stop_loss_pct": 5}}, initial_krw="많이", tweak_chips=None, warnings=None)["initial_krw"] is None


def test_form_keeps_every_drafted_value():
    """AI 가 채운 설정을 폼에 넣었다가 그대로 저장해도 같은 설정"""
    L = [build(c)["config"] for c in (
        {k: v for k, v in dip().items() if k != "version"},
        {"markets": ["US", "KR"], "universe": {"source": "top_turnover", "min_avg_turnover_20d": {"US": 2e7, "KR": 5e9}, "pins": ["NVDA"], "exclude_my_holdings": True, "row_missing": "pass"},
         "buy": {"anchor": "high20_break", "conditions": {"high55_gap_max_pct": 1, "above_ma120": True}, "max_new_per_day_by_market": {"KR": 2}, "entry_window_ny": ["09:45", "15:00"]},
         "exit": {"stop_loss_pct": 7, "tp_stages": [{"pct": 5, "sell_pct": 30}, {"pct": 10, "sell_pct": 30}], "trailing_stop_pct": 8}, "guardrails": {"earnings_block": True, "halt_loss_cap_pct": 1, "halt_cap_scope": "all", "month_mdd_stop_pct": 10}},
        {"sessions": {"US": ["regular", "pre"]}, "buy": {"order_near_pct": 2}, "universe": {"max_candidates": 30}, "exit": {"stop_loss_pct": 5, "stop_basis": "close", "hard_stop_pct": 12, "tp_mode": "atr_mult", "tp_atr_mult": 2}, "dry_run": True})]
    code = "global.window={};global.document={querySelector:()=>null,querySelectorAll:()=>[]};eval(require('fs').readFileSync('static/js/lab_arena.js','utf8'));const L=window.__labArena;console.log(JSON.stringify(" + json.dumps(L) + ".map((c)=>L.toConfig(L.toForm(c),L.BASE2))));"
    r = subprocess.run(["node", "-e", code], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr[-500:]
    for a, b in zip(L, json.loads(r.stdout)):
        assert b.get("config") and LC.normalize_config(b["config"]) == a, b


# ── 2. 한도 · 권한 · 실패 ───────────────────────────────────────────────
def test_daily_cap(web, ai, monkeypatch):
    monkeypatch.setenv("LAB_AI_DRAFT_DAILY_CAP", "2")
    ai["out"] = out({"exit": {"stop_loss_pct": 5}})
    ask = lambda: web.post(URL, json={"prompt": "눌림목"})
    assert ask().status_code == 200
    ai["out"] = None                                                     # 실패해도 센 것은 되돌리지 않음
    assert ask().status_code == 503
    r = ask()
    assert r.status_code == 429 and "한도(2번)" in r.get_json()["message"] and int(r.headers["Retry-After"]) == 12 * 3600 and len(ai["calls"]) == 2
    assert ai["db"] == {"ai_draft_daily_count:2026-12-15": {"count": 2}}
    AI._MEM.clear()                                                      # 서버가 다시 켜져도 이어 셈
    assert ask().status_code == 429
    AI._MEM["2026-12-15"] = 2; ai["db"].clear()                          # DB 를 못 읽어도 메모리로 막음
    assert ask().status_code == 429
    CLOCK["t"] += 86400
    ai["out"] = out({"exit": {"stop_loss_pct": 5}})
    assert ask().status_code == 200 and list(AI._MEM) == ["2026-12-16"]
    monkeypatch.setenv("LAB_AI_DRAFT_DAILY_CAP", "0")
    assert ask().status_code == 503 and len(ai["calls"]) == 3


def test_owner_only(web, ai):
    P2.ADMIN["on"] = False
    for user, code in ((P2.FakeUser(2), 403), (None, 401)):
        P2.USER["u"] = user
        r = web.post(URL, json={"prompt": "눌림목"})
        assert r.status_code == code and r.headers["Cache-Control"] == "no-store"
    assert not ai["calls"] and not ai["db"]


@pytest.mark.parametrize("body", [{}, {"prompt": ""}, {"prompt": "  \n"}, {"prompt": 5}, {"prompt": "가" * 501}, {"prompt": "가", "x": 1}, []])
def test_bad_input(web, ai, body):
    r = web.post(URL, json=body)
    assert r.status_code == 400 and r.get_json()["message"] and not ai["calls"] and not ai["db"]


@pytest.mark.parametrize("answer", [TimeoutError("느림"), RuntimeError("고장"), None, [], {}, {"config": None}, {"config": {}}, {"config": {"exit": {"stop_loss_pct": 5}, "buy": {"anchor": ["x"]}}}])
def test_failure_is_503_and_does_not_break_the_next_one(web, ai, answer):
    ai["out"] = answer
    r = web.post(URL, json={"prompt": "눌림목"})
    assert r.status_code == 503 and "다시" in r.get_json()["message"] or "자세히" in r.get_json()["message"]
    assert "느림" not in r.get_data(as_text=True)
    ai["out"] = out({"exit": {"stop_loss_pct": 5}})
    assert web.post(URL, json={"prompt": "눌림목"}).status_code == 200


def test_busy_and_no_key(web, ai):
    AI._ONE.acquire()
    try:
        assert web.post(URL, json={"prompt": "눌림목"}).status_code == 429 and not ai["db"]
    finally:
        AI._ONE.release()
    ai["key"] = False
    assert web.post(URL, json={"prompt": "눌림목"}).status_code == 503 and not ai["db"]


def test_app_wires_the_real_ai():
    src = open(os.path.join(ROOT, "app.py"), encoding="utf-8").read()
    assert 'lab_api.AI.init({"ai_json": _ai_json, "ai_cache": ai_cache' in src and "disc_explain" not in open(os.path.join(ROOT, "services", "lab_ai_draft.py"), encoding="utf-8").read()


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
