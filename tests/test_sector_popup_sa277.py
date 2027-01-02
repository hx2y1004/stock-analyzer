"""sa-v277 홈 섹터 창 3초 갱신 (네트워크 없음).

실행:  python -m pytest tests/test_sector_popup_sa277.py -q
"""
import json
import os
import shutil
import subprocess
import sys
import time
from asset_ver import sw_ver, ver

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_sector_live_sa275 import A, ROOT, SL, SM, T, _read, env, make_snap  # noqa: F401  (env 는 fixture)

import pytest


def _reset():
    SL._SEEN.clear(); SL._SEC.clear(); SL._SEC_NEXT["at"] = 0.0
    if SL._SEC_JOB.locked():
        SL._SEC_JOB.release()


@pytest.fixture
def pop(env):
    _reset()
    yield env
    _reset()


def members(market, key):
    return [m["ticker"] for g in SM._MEM[market]["groups"] if g["key"] == key for m in g["members"]]


def ready():
    SL._SEC_NEXT["at"] = 0.0


# ── 1. 서버 ───────────────────────────────────────────────────────────────────
def test_request_never_waits_and_only_that_sector_is_fetched(pop):
    SM._MEM["KR"] = make_snap("KR")
    before = json.dumps(SM._MEM["KR"], sort_keys=True)
    a = SL.sector_payload("KR", "semi")
    assert (a["market_open"], a["refreshing"], a["live"], pop.calls) == (True, True, None, [])
    SL.sector_payload("KR", "semi")
    assert len(pop.jobs) == 1                                            # 여러 명이 물어도 작업은 하나
    pop.run()
    semi = members("KR", "semi")
    assert pop.calls == [(len(semi), 3.0)]
    b = SL.sector_payload("KR", "semi")
    assert b["refreshing"] is False and set(b["live"]["members"]) == set(semi)
    assert b["live"]["group"] == [3.0, len(semi), 0, 0] and set(map(tuple, b["live"]["members"].values())) == {(103.0, 3.0)}
    assert pop.jobs == []                                                # 2.7초 안에는 다시 받지 않음
    assert SL.sector_payload("KR", "semi", b["live"]["updated_at"])["live"] is None      # 화면이 이미 가진 값이면 비워서 보냄
    assert SL.sector_payload("KR", "bio")["refreshing"] is True and pop.jobs == []       # 막 연 다른 섹터는 다음 차례를 기다림
    ready()
    c = SL.sector_payload("KR", "semi")
    assert c["refreshing"] is True and c["live"] and len(pop.jobs) == 1  # 차례가 되면 다시 받기 시작 → 화면은 1초 뒤 가져간다
    assert "KR" not in SL._LIVE and json.dumps(SM._MEM["KR"], sort_keys=True) == before      # 지도 1분 값 · 봇 스냅샷은 그대로


def test_same_group_numbers_as_whole_map(pop):
    snap = SM._MEM["US"] = make_snap("US")
    px = {m["ticker"]: 95.0 + i % 13 for i, m in enumerate(m for g in snap["groups"] for m in g["members"])}
    pop.px = lambda t: px[t]
    whole = SL.overlay("US", snap, {"ts": time.time(), "day": snap["data_date"], "prices": px})
    for g in snap["groups"]:
        SL.sector_payload("US", g["key"])
    pop.run()
    for g in snap["groups"]:
        live = SL.sector_payload("US", g["key"])["live"]
        assert live["group"] == whole["groups"][g["key"]], g["key"]
        assert live["members"] == {m["ticker"]: whole["members"][m["ticker"]] for m in g["members"]}


@pytest.mark.parametrize("market", ["KR", "US"])
def test_every_sector_open_is_still_at_most_one_call_per_second(pop, market):
    snap = SM._MEM[market] = make_snap(market)
    for _ in range(20):                                                  # 20명이 모든 섹터를 열어도
        for g in snap["groups"]:
            SL.sector_payload(market, g["key"])
    assert len(pop.jobs) == 1
    pop.run()
    n = len(pop.calls)
    assert all(c[0] <= 200 for c in pop.calls) and sum(c[0] for c in pop.calls) == len(SM.universe()[market])
    assert pop.sleeps == [1.0] * (n - 1) and n <= 4
    assert SL._SEC_NEXT["at"] - time.time() >= max(2.7, n) - 0.5


def test_closed_popups_and_closed_market_cost_nothing(pop, monkeypatch):
    SM._MEM["KR"] = make_snap("KR")
    SL.sector_payload("KR", "semi"); SL.sector_payload("KR", "bio")
    SL._SEEN[("KR", "bio")] -= SL.SEC_WATCH + 1                          # 창을 닫음 → 다음 차례에서 빠짐
    pop.run()
    assert [c[0] for c in pop.calls] == [len(members("KR", "semi"))]
    ready(); pop.calls.clear(); SL.sector_payload("KR", "semi")
    SL._SEEN.clear(); pop.run()                                          # 줄 서 있는 사이 모두 닫음
    assert pop.calls == [] and not SL._SEC_JOB.locked() and SL._WAIT["fails"] == 0
    ready(); monkeypatch.setattr(SL.market_hours, "is_market_open", lambda m, now=None: False)
    r = SL.sector_payload("KR", "semi")
    assert r["market_open"] is False and r["refreshing"] is False and pop.jobs == [] and r["live"]
    SM._MEM["KR"] = make_snap("KR", age=0, reason="close")               # 마감 스냅샷이 더 새것
    assert SL.sector_payload("KR", "semi")["live"] is None


def test_unknown_sector_or_yesterday_snapshot(pop):
    SM._MEM["KR"] = make_snap("KR")
    r = SL.sector_payload("KR", "nope")
    assert r["live"] is None and r["refreshing"] is False and not SL._SEEN and pop.jobs == []
    SM._MEM["KR"] = make_snap("KR", day="2026-01-05")
    assert SL.sector_payload("KR", "semi")["refreshing"] is False and not SL._SEEN and pop.jobs == []


def test_newer_of_popup_and_map_values_and_missing_ones_filled(pop):
    SM._MEM["KR"] = make_snap("KR")
    SL.payload("KR"); pop.run()                                          # 지도 1분 값 103
    first = SL.sector_payload("KR", "semi")
    assert first["refreshing"] is True and first["live"]["group"][0] == 3.0     # 새 값이 오기 전엔 지도 값
    t0 = members("KR", "semi")[0]
    pop.px = lambda t: None if t == t0 else 105.0
    pop.run()
    SL._LIVE["KR"]["ts"] -= 5
    m = SL.sector_payload("KR", "semi")["live"]["members"]
    assert m[t0] == [103.0, 3.0] and {tuple(v) for t, v in m.items() if t != t0} == {(105.0, 5.0)}
    SL._LIVE["KR"]["ts"] = time.time() + 1                               # 지도가 더 새것이면 지도 값
    assert SL.sector_payload("KR", "semi")["live"]["group"][0] == 3.0


def test_slow_toss_rests_together_with_map(pop):
    SM._MEM["KR"] = make_snap("KR")
    pop.fail = lambda n: True                                            # 시간 초과
    waits = []
    for _ in range(6):
        SL._WAIT["until"] = 0; ready()
        SL.sector_payload("KR", "semi"); pop.run()
        waits.append(round(SL._WAIT["until"] - time.time()))
        r = SL.sector_payload("KR", "semi")
        assert r["refreshing"] is False and pop.jobs == [] and SL.payload("KR")["refreshing"] is False
    assert waits == [15, 30, 60, 120, 240, 300] and len(pop.calls) == 6 and not SL._SEC_JOB.locked()
    pop.fail = None; SL._WAIT["until"] = 0; ready()
    SL.sector_payload("KR", "semi"); pop.run()
    assert SL._WAIT["fails"] == 0


def test_bad_symbol_rests_popup_only(pop):
    SM._MEM["KR"] = make_snap("KR")
    pop.fail = lambda n: 404
    SL.sector_payload("KR", "semi"); pop.run()
    assert SL._WAIT["until"] == 0 and 55 < SL._SEC_NEXT["at"] - time.time() <= 60
    assert SL.sector_payload("KR", "semi")["refreshing"] is False and pop.jobs == []
    assert SL.payload("KR")["refreshing"] is True                        # 지도 1분 갱신은 그대로


def test_success_does_not_cancel_a_rest_the_map_just_started(pop):
    SM._MEM["KR"] = make_snap("KR")
    SL.sector_payload("KR", "semi")
    SL._hold(60, "지도 429"); pop.run()
    assert SL._WAIT["fails"] == 1 and SL._WAIT["until"] - time.time() > 50


def test_yields_when_calls_are_crowded_and_errors_release_lock(pop, monkeypatch):
    SM._MEM["KR"] = make_snap("KR")
    monkeypatch.setattr(T, "recent_price_calls", lambda w=1.0: SL.BUSY_CALLS)
    SL.sector_payload("KR", "semi"); pop.run()
    assert pop.calls == [] and pop.sleeps == [] and SL._WAIT["fails"] == 0 and not SL._SEC_JOB.locked()
    monkeypatch.setattr(T, "recent_price_calls", lambda w=1.0: 1 / 0)
    ready(); SL.sector_payload("KR", "semi"); pop.run()
    assert not SL._SEC_JOB.locked() and "ZeroDivisionError" in SL.status()["why"]
    SL._WAIT.update(until=0, fails=0); ready()
    monkeypatch.setitem(SL.D, "submit", lambda *a: 1 / 0)
    assert SL.sector_payload("KR", "semi")["refreshing"] is False and not SL._SEC_JOB.locked()


def test_route(pop, monkeypatch):
    SM._MEM["KR"] = make_snap("KR")
    c = A.app.test_client()
    r = c.get("/api/market/sectormap-live?market=KR&sector=semi")
    assert r.status_code == 200 and r.headers["Cache-Control"] == "no-store" and r.get_json()["sector"] == "semi"
    assert SL.status()["popup"] == ["KR:semi"]
    assert "sector" not in c.get("/api/market/sectormap-live?market=KR").get_json()
    monkeypatch.setattr(A.sector_live, "sector_payload", lambda m, k: 1 / 0)
    assert c.get("/api/market/sectormap-live?market=KR&sector=semi").get_json()["live"] is None


# ── 2. 화면 ───────────────────────────────────────────────────────────────────
JS = r"""
const src = require('fs').readFileSync('static/js/main.js', 'utf8');
const cut = (a, b) => src.slice(src.indexOf(a), src.indexOf(b));
let now = Date.parse('2026-12-24T05:10:30Z'), timers = [], urls = [], res = null, draws = 0, paints = 0;
Date.now = () => now;
const node = (cls = '') => { const n = { _t: '', w: 0, className: cls, attrs: {}, setAttribute(k, v) { n.attrs[k] = v; },
  classList: { s: new Set(['hidden']), add(x) { this.s.add(x); }, remove(x) { this.s.delete(x); }, contains(x) { return this.s.has(x); }, toggle() {} } };
  Object.defineProperty(n, 'textContent', { get: () => n._t, set: (v) => { n._t = v; n.w++; } }); return n; };
const chg = node(), bar = node(), cnt = [node(), node(), node()], asof = node(), btns = ['cap', 'up', 'down'].map((k) => Object.assign(node(), { dataset: { sort: k } }));
bar.children = [node(), node(), node()];
const list = { scrollTop: 0, children: [] };
Object.defineProperty(list, 'innerHTML', { set(h) { draws++; list.children = [...h.matchAll(/data-t="(\w+)"[\s\S]*?smi-price">([^<]*)<[\s\S]*?class="(smi-chg \w*)">([^<]*)</g)].map((m) => {
  const p = node(), c = node(m[3]); p._t = m[2]; c._t = m[4]; return { dataset: { t: m[1] }, p, c, querySelector: (q) => (q === '.smi-price' ? p : c) }; }); } });
const desc = { innerHTML: '', querySelector: (q) => (q === '.sm-chg' ? chg : bar), querySelectorAll: (q) => (q === '[data-sm-cnt]' ? cnt : btns) };
const modal = Object.assign(node(), { dataset: {} }), on = {};
const els = { sectorModalTitle: node(), sectorModalDesc: desc, sectorModalList: list, sectorModal: modal, smAsof: asof };
const document = { hidden: false, getElementById: (i) => els[i], addEventListener: (k, f) => { on[k] = f; } }, window = { addEventListener() {} };
globalThis.setTimeout = (f, ms) => { timers.push([f, ms]); return timers.length; }; globalThis.clearTimeout = (i) => { if (i) timers[i - 1] = [() => {}, 0]; };
const fetch = async (u) => { urls.push(u); if (!res) throw new Error('net'); return { ok: true, json: async () => JSON.parse(JSON.stringify(res)) }; };
let reduce = true; const matchMedia = () => ({ matches: reduce });                           // 가격 틱 색은 test_ui_moments_sa282.py 에서
let _dashMarket = 'KR', _hmMode = 'today', _sectorSort = 'up'; const _sectorMapCache = {}; let _sectorMapData = null;
const _repaintSectorMap = () => { paints++; }, renderSectorMap = () => {};
eval((cut('function _fmtCap(', '// 스퀘어리파이드') + cut('function fmtPct(', 'function escapeHtmlMain(') + 'var escapeHtmlMain = (x) => x;'
  + cut('// ── sa-v277 섹터 창 3초 갱신 ──', 'async function loadMovers()')).replace(/^(const|let) /gm, 'var ')
  + '; globalThis.open_ = toggleSectorDrill; globalThis.tick = _smTick; globalThis.close_ = closeSectorModal; globalThis.st = () => _sm;');
const mem = (t, p, c, cap) => ({ ticker: t, name: t, price: p, change_pct: c, market_cap: cap });
const grp = (key, ms) => ({ key, name: key, change_pct: 1, advancing_count: 2, declining_count: 0, unchanged_count: 1, total_count: 3, market_cap: 5e12, cap_share: 9, members: ms });
const load = (at) => { _sectorMapData = _sectorMapCache.KR = { market: 'KR', updated_at: at, reason: 'intraday', data_date: '2026-12-24', advancing_count: 4, declining_count: 0, unchanged_count: 2,
  groups: [grp('semi', [mem('A', 100, 3, 9e12), mem('B', 200, 2, 8e12), mem('C', 300, 0, 7e12)]), grp('bio', [])] }; };
const lv = (at, a, b) => ({ updated_at: at, group: [-1.5, 1, 2, 0], members: { A: [a, -4], B: [b, 5] } });
const wait = () => timers.length && timers[timers.length - 1][1], flush = () => new Promise((r) => setImmediate(() => setImmediate(r)));
const rows = () => list.children.map((r) => [r.dataset.t, r.p._t, r.c._t, r.c.className]);
(async () => {
  const o = {};
  load('2026-12-24T05:07:00.5Z');
  res = { market_open: true, refreshing: true, live: null };
  open_('semi'); o.asof0 = asof._t; await flush();
  o.first = [urls[0], wait(), rows()];                                                       // 새 값이 아직 없음 → 1초 뒤
  list.scrollTop = 77; const d0 = draws; list.children.forEach((r) => { r.p.w = r.c.w = 0; });
  res = { market_open: true, refreshing: false, live: lv('2026-12-24T05:10:31Z', 96, 210) }; await tick();
  o.patched = [draws - d0, list.scrollTop, wait(), rows(), chg._t, chg.className, bar.children.map((x) => x.attrs.style), cnt.map((x) => x._t), asof._t.includes('기준'), list.children.map((r) => r.p.w + r.c.w)];
  await tick(); o.same = list.children.map((r) => r.p.w + r.c.w); o.at = urls[urls.length - 1].split('&at=')[1];
  res.live = null; await tick(); await tick(); await tick(); o.dry = wait(); res.live = lv('2026-12-24T05:10:32Z', 96, 210); await tick(); o.wet = wait();                              // 값이 그대로면 DOM 을 건드리지 않음
  btns[1].onclick(); o.sorted = rows().map((r) => r[0]);                                      // 정렬 버튼을 눌러야 순서가 바뀜
  document.hidden = true; let n = urls.length; await tick(); o.hidden = urls.length - n; document.hidden = false;
  now += 299000; await tick(); o.before5 = urls.length - n;
  now += 2000; n = urls.length; await tick(); o.idle = [urls.length - n, st().paused, asof._t];
  on.pointerdown(); await flush(); o.resume = [urls.length - n, st().paused, asof._t.includes('기준')];
  res = null; await tick(); o.err = wait();
  _sectorMapCache.KR.groups[0].change_pct = 9;                                               // 그사이 지도 1분 갱신(조금 앞선 값)이 덮어씀
  _sectorMapCache.KR._liveAt = '2026-12-24T05:10:30Z';
  close_(); const g = _sectorMapCache.KR.groups[0];
  o.closed = [paints, g.change_pct, g.members.map((m) => m.price), g.members[0].market_cap, _sectorMapCache.KR.advancing_count, _sectorMapCache.KR.declining_count, _sectorMapCache.KR._liveAt, modal.classList.contains('hidden'), st()];
  n = urls.length; await tick(); on.pointerdown(); o.after = urls.length - n;
  res = { market_open: true, refreshing: false, live: lv('2026-12-24T05:10:40Z', 97, 211) }; open_('semi'); await flush();
  load('2026-12-24T05:22:00Z'); close_(); o.newer_map = [paints, _sectorMapCache.KR.groups[0].change_pct];   // 지도가 더 새것이면 그대로
  _hmMode = '20d'; res.live.updated_at = '2026-12-24T05:23:00Z'; open_('semi'); await flush(); on.keydown({ key: 'Escape' }); o.d20 = [paints, _sectorMapCache.KR.groups[0].change_pct, st()];
  _hmMode = 'today'; res = { market_open: false, refreshing: false, live: null }; _sectorMapCache.KR.reason = 'close';
  open_('semi'); await flush(); n = urls.length; await tick(); o.market_closed = [urls.length - n, asof._t]; close_();
  let k = 0; const ws = []; res = { market_open: true, refreshing: true, live: null }; load('2026-12-24T05:37:00Z'); open_('semi'); await flush(); for (; k < 12; k++) { ws.push(wait()); await tick(); } o.soon = ws;
  console.log(JSON.stringify(o));
})();
"""


def test_frontend_flow():
    node = shutil.which("node")
    if not node:
        pytest.skip("node 없음")
    r = subprocess.run([node, "-e", JS], capture_output=True, text=True, timeout=60, cwd=ROOT, env={**os.environ, "TZ": "Asia/Seoul"})
    assert r.returncode == 0, r.stderr[-1500:]
    o = json.loads(r.stdout.strip().splitlines()[-1])
    assert o["asof0"] == "14:07:00 기준"
    assert o["first"] == ["/api/market/sectormap-live?market=KR&sector=semi", 1000,
                          [["A", "100원", "+3.00%", "smi-chg up"], ["B", "200원", "+2.00%", "smi-chg up"], ["C", "300원", "0.00%", "smi-chg "]]]
    draws, scroll, wait, rows, chg, cls, bars, cnt, asof, writes = o["patched"]
    assert (draws, scroll, wait) == (0, 77, 2000)                         # 다시 그리지 않음 · 스크롤 유지 · 1초(받기) + 2초(쉼)
    assert rows == [["A", "96원", "-4.00%", "smi-chg down"], ["B", "210원", "+5.00%", "smi-chg up"], ["C", "300원", "0.00%", "smi-chg "]]
    assert (chg, cls, cnt, asof) == ("-1.50%", "sm-chg down", ["상승 1", "보합 0", "하락 2"], True)
    assert bars[1] == "width:0%" and writes == [2, 2, 0] == o["same"]
    assert o["at"] == "2026-12-24T05%3A10%3A31Z" and (o["dry"], o["wet"]) == (10000, 2000)     # 새 값이 계속 없으면 10초마다, 나오면 다시 3초
    assert o["sorted"] == ["B", "C", "A"]
    assert o["hidden"] == 0 and o["before5"] == 1
    assert o["idle"] == [0, True, "갱신 쉬는 중 · 누르면 이어짐"] and o["resume"] == [1, False, True] and o["err"] == 10000
    assert o["closed"] == [1, -1.5, [96, 210, 300], 9e12, 3, 2, "2026-12-24T05:10:30Z", True, None] and o["after"] == 0
    assert o["newer_map"] == [1, 1] and o["d20"] == [1, -1.5, None]
    assert o["market_closed"] == [0, "12/24 장 마감 기준"] and o["soon"] == [1000] * 4 + [2000] + [1000] * 4 + [2000] + [1000] * 2


def test_static_files_and_frozen_boundary():
    js = _read("static", "js", "main.js")
    assert ver(_read("templates", "index.html"), "main.js") >= 187 and sw_ver(_read("static", "service-worker.js")) >= 305
    assert "SM_SOON = 1000, SM_REST = 2000" in js and "SM_IDLE_MS = 300000" in js
    theme = js[js.index("function openThemeDrill("):js.index("let _smResize")]
    assert "_smStop();" in theme and "_smTick" not in theme                # 테마 창은 3초 갱신 없음
    src = _read("market", "sector_live.py")
    assert "threading.Thread" not in src and "_LIVE[" not in src[src.index("# ── 섹터 창 3초 시세"):]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
