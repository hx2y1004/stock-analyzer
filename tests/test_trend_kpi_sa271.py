"""발굴 > 추세 셋업 상단 KPI — '현재 추세 | 종료 포함'. sa-v284 부터 기본은 종료 포함(기록 30건 미만이면 현재 추세). 네트워크 없는 단위 테스트.

① 템플릿 · 스크립트 문구와 캐시 버전  ② (node 있으면) renderTrendState 를 가짜 DOM 에서 실행:
기본 모드와 30건 경계, 직접 고르면 그 선택이 유지, 두 모드의 캡션 · 건수 문구
실행: python tests/test_trend_kpi_sa271.py
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(*p):
    with open(os.path.join(ROOT, *p), encoding="utf-8") as f:
        return f.read()


def _fn(js, name):
    """IIFE 안 2칸 들여쓰기 함수 본문."""
    m = re.search(r"^  function %s\(.*?^  \}\n" % re.escape(name), js, re.S | re.M)
    assert m, name
    return m.group(0)


def test_template_labels_and_versions():
    html = _read("templates", "screener.html")
    mode = html[html.index('id="trKpiMode"'):]
    mode = mode[:mode.index("</div>")]
    assert re.findall(r'data-k="(\w+)" aria-pressed="(\w+)">([^<]+)</button>', mode) == [
        ("live", "false", "현재 추세"), ("fwd", "true", "종료 포함")]
    assert ">종료 포함 누적 수익률 <span>(비용 차감)</span></p>" in html
    assert "누적 검증" not in html                               # 안내 패널도 새 버튼 이름과 같은 말
    assert "종료 포함은 목록과 관계없이 모든 신호를" in html
    assert "screener.js?v=51" in html and "screener.js?v=50" not in html
    assert "CACHE_VERSION = 'sa-v284'" in _read("static", "service-worker.js")


def test_js_default_mode_is_forward():
    js = _read("static", "js", "screener.js")
    fn = _fn(js, "renderTrendState")
    assert "const TR_KPI_MIN = 30;" in js and "const mode = S.tKpi || (fw.total_count >= TR_KPI_MIN ? 'fwd' : 'live');" in fn
    for old in ("신호 포착 후 수익률", "추세 시작 후 수익률 <span>", "· 종료 ${", "누적 검증"):
        assert old not in fn, old


HARNESS = r"""
const fs = require('fs');
const els = {};
const mk = () => ({ textContent: '', innerHTML: '', title: '', className: '', hidden: false, dataset: {}, attrs: {},
  classList: { add() {}, remove() {}, toggle() {} }, setAttribute(k, v) { this.attrs[k] = v; } });
const $ = (q) => (els[q] = els[q] || mk());
const btns = ['live', 'fwd'].map((k) => { const b = mk(); b.dataset.k = k; return b; });
const $$ = (q) => (q === '#trKpiMode button' ? btns : []);
const S = { tKpi: null, tState: 'all', tSort: 'score' };
const TR_KPI_MIN = 30;
const pct = (v, d) => `${v > 0 ? '+' : ''}${Number(v).toFixed(d)}%`;
%s
const fwd = (open, closed) => ({ open_count: open, closed_count: closed, total_count: open + closed, pending_count: 3, count: open + closed,
  sum_ret: 2 * (open + closed), wins: open, n_mfe: open + closed, sum_mfe: 5 * (open + closed), since_date: '2026-12-01' });
const d = { meta: {
  KR: { summary: { count: 20, sum_ret: 100, wins: 15, sum_mfe: 200 }, forward_summary: fwd(700, 500), state_counts: {} },
  US: { summary: { count: 10, sum_ret: 20, wins: 6, sum_mfe: 60 }, forward_summary: fwd(300, 734), state_counts: {} } } };
const txt = (h) => h.replace(/<[^>]+>/g, '');
const snap = () => ({ pressed: btns.filter((b) => b.attrs['aria-pressed'] === 'true').map((b) => b.dataset.k), cap: $('#trKpiCap').innerHTML,
  n: $('#trKpiN').textContent || txt($('#trKpiN').innerHTML), ret: $('#trKpiRet').textContent, win: $('#trKpiWin').textContent });
const run = (d_, ms) => { $('#trKpiN').textContent = $('#trKpiN').innerHTML = ''; renderTrendState(d_, ms); out.push(snap()); };
const only = (n) => ({ meta: { KR: { ...d.meta.KR, forward_summary: fwd(n - 9, 9) } } });
const out = [];
run(d, ['KR', 'US']);                                 // 기본: 종료 포함
S.tKpi = 'live'; run(d, ['KR', 'US']);                // 현재 추세 선택
run(d, ['KR']);                                       // 시장을 바꿔도 직접 고른 탭 유지
S.tKpi = null; run(only(30), ['KR']); run(only(29), ['KR']);      // 30건 경계
S.tKpi = 'fwd'; run(only(29), ['KR']);                // 직접 고르면 30건 미만이어도 그대로
S.tKpi = null; run({ meta: {} }, ['KR', 'US']);       // 자료 없음
process.stdout.write(JSON.stringify(out));
"""


def test_render_node():
    node = shutil.which("node")
    if not node:
        print("  (node 없음 — 건너뜀)")
        return
    js = _read("static", "js", "screener.js")
    src = HARNESS.replace("%s", "".join(_fn(js, n) for n in ("trSummary", "trForward", "renderTrendState")), 1)
    with tempfile.TemporaryDirectory() as td:
        p = os.path.join(td, "h.js")
        with open(p, "w", encoding="utf-8") as f:
            f.write(src)
        r = subprocess.run([node, p], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert r.returncode == 0, r.stderr
    base, live, live_kr, at30, at29, fwd29, empty = json.loads(r.stdout)
    live_cap = "현재 추세 수익률 <span>(익일 시가 기준)</span>"
    fwd_cap = "종료 포함 누적 수익률 <span>(비용 차감)</span>"
    assert base == {"pressed": ["fwd"], "cap": fwd_cap, "n": "진행 1,000 · 청산 1,234", "ret": "+2.0%", "win": "45%"}
    assert live == {"pressed": ["live"], "cap": live_cap, "n": "30건", "ret": "+4.0%", "win": "70%"}
    assert live_kr["pressed"] == ["live"] and live_kr["n"] == "20건"
    assert at30["pressed"] == ["fwd"] and at30["n"] == "진행 21 · 청산 9"
    assert at29["pressed"] == ["live"] and at29["cap"] == live_cap and at29["n"] == "20건"
    assert fwd29["pressed"] == ["fwd"] and fwd29["n"] == "진행 20 · 청산 9"
    assert empty["pressed"] == ["live"] and empty["n"] == "0건" and empty["ret"] == "-"


if __name__ == "__main__":
    for k, v in list(globals().items()):
        if k.startswith("test_") and callable(v):
            v()
            print("ok", k)
    sys.exit(0)
