"""규칙 봇과 앱의 연결(bots/rule_launch.py): 순위 · 종목 상세 · 알림 설정 · 글자 · 장 마감 배치. 네트워크 없음, 메모리 SQLite.
실행: python -m pytest tests/test_rule_launch_phase4b.py -q
"""
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_rule_direct as RD
from test_rule_direct import _trades, fresh, rules  # noqa: F401

import app as A
import bots.bot_engine as BE
import bots.bot_report as BR
import bots.bot_scalp as BS
import bots.bot_trader as BT
import bots.rule_launch as L
import bots.rule_trader as T
import bots.rule_view as RV
import market.splits as SP
import models as M
import services.notifier as N

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
S, U, PH = M.AiSignal, M.User, M.PaperHolding
q = lambda C, **k: C.query.filter_by(**k)


class Cache:
    def __init__(s): s.d = {}
    def get(s, k, use_mem=True): return (s.d[k], None) if k in s.d else None
    def put(s, k, t, c, v, *a, **kw): s.d[k] = json.loads(json.dumps(v, default=str))
    def invalidate(s, k): s.d.pop(k, None)


@pytest.fixture
def after(rules, monkeypatch):
    """전환을 마친 서버: 예전 봇 다섯은 꺼져 있고, 규칙 봇은 아레나 계좌로 매매. 조용한 소형주가 두 종목을 가짐"""
    keep = [(m.D, dict(m.D)) for m in (BE, BT, BR, N)]
    kv = Cache()
    BE.D.update(ai_cache=kv, db=A.db, AiSignal=S, BotStrategy=M.BotStrategy, AiStockAssessment=M.AiStockAssessment)      # 다른 시험이 바꿔 둔 것도 되돌려 놓고 시작
    BT.D.update(ai_cache=kv, price=lambda t: None, fx=lambda: 1400., breadth=None, macro_cached=None, bull=None, alert_owner=None)
    BR.D.update(ai_cache=kv)
    monkeypatch.setattr(BE, "RETIRED_KEYS", BE.RETIRED_KEYS)
    BE.seed_strategies()
    L.init(AiCache=M.AiCache, User=U, PaperHolding=PH, Sub=M.UserSignalSubscription, engine=BE, trader=BT, notifier=N)
    L._s["rec"] = {"date": "2026-12-15", "done": "x"}
    M.BotStrategy.query.update({"enabled": False})
    M.db.session.add_all([M.BotStrategy(key=k, name=T.NAMES[k], kind="rule", params_json="{}", enabled=True) for k in T.RULE_KEYS])
    RD.bot_users()
    L.boot()
    BE.seed_strategies()
    RD.LR._agents(RD.CLOCK["t"])
    for t in ("111110.KQ", "222220.KS"):
        RD.own(RD.SMALL, t, 100, RD.kst(14, 10), 1000)
        RD.P2.t1(t, 1000)
    RD.own(RD.MIXK, "111110.KQ", 50, RD.kst(14, 10), 1000)
    L.mirror(RD.CLOCK["t"])
    yield rules
    for d, old in keep:
        d.clear()
        d.update(old)


@pytest.fixture
def world(after):
    return after


def test_splits_leave_the_new_accounts_alone(after):
    u = BT.bot_users()["rule_kr_small"]
    t = q(PH, user_id=u.id).first().ticker
    M.db.session.add(PH(user_id=900, ticker=t, name=t, quantity=10, purchase_price=1000., currency="KRW", created_at=datetime(2026, 12, 1)))
    M.db.session.commit()
    n = q(PH, user_id=u.id, ticker=t).one().quantity
    SP.D.update(price=lambda x: 500., fx=lambda: 1400., notify_user=None)
    day = datetime(2026, 12, 30)
    SP._CACHE[t] = (__import__("time").time(), [(day, day.date(), 2.0)])
    try:
        assert t in SP.held_tickers() and SP.apply_tickers([t]) and q(PH, user_id=900, ticker=t).one().quantity == 20 and q(PH, user_id=u.id, ticker=t).one().quantity == n
        M.db.session.delete(q(PH, user_id=900, ticker=t).one())
        assert M.ArenaPosition.query.filter_by(ticker=t).delete() and t not in SP.held_tickers()
    finally:
        SP._CACHE.pop(t)


def test_app_answers(after, monkeypatch):
    """순위 · 종목 상세 · 알림 설정 · 실험실"""
    monkeypatch.setattr(A, "_fetch_current_prices", lambda L_: dict.fromkeys(L_, 1000.))
    monkeypatch.setattr(A, "_get_usd_krw_rate", lambda: 1400.)
    monkeypatch.setitem(A._RT_TOTAL_CACHE, "data", None)
    who = type("W", (), dict(id=900, is_authenticated=True))()
    monkeypatch.setattr(A, "current_user", who)
    call = lambda f, path, *a, **k: _json(f, path, *a, **k)

    def _json(f, path, *a, **k):
        with RD.P2.app.test_request_context(path, **k):          # 메모리 DB 를 쓰는 앱
            r = getattr(f, "__wrapped__", f)(*a)
            return (r[0] if isinstance(r, tuple) else r).get_json()
    M.db.session.commit()
    rows = call(A.leaderboard, "/api/leaderboard")["ranks"]
    bots = [r for r in rows if r["is_bot"]]
    assert {r["bot_key"] for r in bots} == set(L.SLUG) and all("rule_" not in json.dumps(r, ensure_ascii=False) for r in rows)
    x = next(r for r in bots if r["bot_key"] == "us-lead")
    assert (x["total_assets_krw"], x["return_pct"]) == (100_000_000, 0)
    b = call(A.stock_bots, "/", "111110.KQ")["bots"]
    assert {z["name"] for z in b} == {"조용한 소형주", "혼합"} and b[0]["holding"]["entry_price"] == 1000. and "rule_" not in json.dumps(b)
    d = call(A.signal_subscription_get, "/")
    assert [z["key"] for z in d["strategies"]] == list(L.SLUG) and d["rule_bots"] and d["subscription"]["strategies"] == [] and d["subscription"]["enabled"] is False
    r = call(A.signal_subscription_put, "/", method="PUT", json=dict(enabled=True, strategies=["kr-small", "aggressive_momentum"], min_confidence=70))
    assert r["subscription"]["strategies"] == ["kr-small"]
    assert A._live_strategies() == [] and RV.launched()


def _screens():
    """랭킹 화면과 스크리너가 쓰는 글자 · 프리셋"""
    import screening.screener as SC
    with A.app.test_client() as c:
        html = c.get("/trading?tab=ranking").get_data(as_text=True)
    return html[html.index('<div class="lb-bot-filter"'):html.index('id="lbMeta"')], [p["key"] for p in SC.presets()]


def test_words_and_preset_change_only_after_the_switch(world, monkeypatch):
    """전환 전: 'AI 봇' · 'AI 봇 최근 신호' 그대로. 전환 뒤: 'AI' 를 빼고 그 프리셋을 없앰(예전 링크로 와도 걸러지지 않음)"""
    import screening.screener as SC
    monkeypatch.setitem(L._s, "rec", {})
    box, keys = _screens()
    assert ['aria-label="AI 봇 표시">' in box, ">AI 봇 포함<" in box, "성적 자세히" in box, "data-bot=" in box] == [True] * 2 + [False] * 2      # 성적 링크는 소유자에게만 (test_ai_bots_tabs_sa279)
    assert keys == [p["key"] for p in SC.PRESETS] and "ai_signals" in keys
    monkeypatch.setitem(L._s, "rec", {"done": "2026-12-29"})
    box, now = _screens()
    assert 'aria-label="봇 표시" data-bot="봇">' in box and ">봇 포함<" in box and "AI" not in box
    assert now == [k for k in keys if k != "ai_signals"]
    with A.app.app_context():
        o = SC.query({"preset": "ai_signals"})
        assert o["presets"] == [] and [p["key"] for p in SC.query({"preset": "ai_signals,value"})["presets"]] == ["value"]


@pytest.mark.skipif(not shutil.which("node"), reason="node 없음")
@pytest.mark.parametrize("word", [None, "봇"])
def test_ranking_words(word):
    """leaderboard.js: 화면에 적힌 말(data-bot)을 따름. 없으면 예전 그대로"""
    js = """
const W = %s, el = {lbList: {}, lbMeta: {}};
global.localStorage = {getItem: () => null, setItem() {}};
global.document = {readyState: 'complete', addEventListener() {}, getElementById: (i) => el[i], querySelectorAll: () => [],
  querySelector: (s) => s === '.lb-bot-filter' ? {dataset: W ? {bot: W} : {}} : null};
global.window = global;
global.fetch = async () => ({ok: true, json: async () => ({total_participants: 3, ranks: [{rank: 1, is_bot: true, bot_key: 'us-lead', nickname: '봇', return_pct: 1, total_assets_krw: 1e8},
  {rank: 2, is_bot: false, nickname: '사람', return_pct: 0, total_assets_krw: 1e8}]})});
(0, eval)(require('fs').readFileSync('static/js/leaderboard.js', 'utf8'));
loadLeaderboard('total', null).then(() => console.log(JSON.stringify([el.lbMeta.textContent, el.lbList.innerHTML.match(/lb-bot-tag"[^>]*>([^<]*)</)[1]])));
""" % json.dumps(word)
    r = subprocess.run(["node", "-e", js], capture_output=True, text=True, cwd=ROOT, timeout=30)
    assert r.returncode == 0, r.stderr[-800:]
    assert json.loads(r.stdout.strip().splitlines()[-1]) == ["전체 누적 수익률 기준 · 2명 참여 · " + ("봇 1개" if word else "AI 봇 1개"), "BOT" if word else "AI BOT"]


@pytest.mark.parametrize("market", ["KR", "US"])
def test_batch_runs_to_the_end_without_old_bots(after, monkeypatch, market):
    n, rng, seen = 260, np.random.default_rng(3), []
    names = [f"{i:06d}.KS" for i in range(8)] if market == "KR" else [f"T{i}" for i in range(8)]
    day = pd.date_range(end=BE.market_today(market), periods=n)
    data = {}
    for t in names:
        c = 100 * np.cumprod(1 + rng.normal(.002, .02, n))
        data[t] = pd.DataFrame(dict(Open=c, High=c * 1.01, Low=c * .99, Close=c, Volume=np.full(n, 5e8)), day)
    monkeypatch.setattr(BE, "_drop_unfinished_bar", lambda m, d: d)
    monkeypatch.setattr(BE, "universe", lambda m: [(t, t) for t in names])
    no = lambda *a, **k: pytest.fail("옛 봇의 AI 호출")
    BE.D.update(ai_json=no, macro_ctx=lambda m, force_refresh=False: {}, leading=None, leading_themes=None, bull=None, split_market=None, drop_decision=None, trend_map=None,
                on_features=lambda m, f, d: seen.append(("features", len(f))), sync=BT.sync, snapshot=lambda px: seen.append("snapshot"), notify=N.dispatch,
                roi_batch=lambda m, d: seen.append(("roi", A._on_roi_batch(m, d))))
    monkeypatch.setattr(A.kr_warnings, "refresh", lambda c: seen.append("warn"))
    monkeypatch.setattr(BR, "on_batch", no)
    monkeypatch.setattr(BR, "record_warning_shadow", no)
    monkeypatch.setattr(BR, "weekly_tick", no)
    monkeypatch.setattr(A.trend_setups, "update_signal_benchmarks", lambda m: seen.append("bench"))
    monkeypatch.setattr(A.verdict_forward, "settle_batch", lambda *a: seen.append("settle"))
    r = BE.run_market(market, data=data, vix=15.)
    assert r["ok"] and r["ai_calls_used"] == 0 and r["signals"] == {} and r["notified"] == 0
    assert seen == [("features", 8), "snapshot", *(["warn"] if market == "KR" else []), "bench", "settle", ("roi", None)]
    assert BE.D["weekly_tick"]() is None and BS._strategy(BE.D) is None and BE.intraday_check(market, quotes={})["checked"] == 0
