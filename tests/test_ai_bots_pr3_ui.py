"""PR 3 /ai-bots UI 통합 (네트워크 없음).

① 백엔드: 섹터 롱숏 보유 행 레그 메타 `_regime_ls_pos_meta` (evidence leg_type · weight)
② 자산 버전: style.css?v=223↑ · ai_bots.js?v=67↑ · 서비스 워커 sa-v225↑
③ 프론트 (node 로 ai_bots.js 전체를 DOM 스텁 위에서 실행 → window.__abPr3 순수 함수 검사):
   v2.3 동결 N일차(KST · 최소 1) · 섹터 롱숏 카드 레짐 배지 · WARN '주의 0.5x' · 레그 배지/비중 칩 ·
   Veto 성적표(0건 안내 · KPI · 진행 중 배지 · model_used) · 스퀴즈 근거 모달 본문
"""
import json
import os
import re
import shutil
import subprocess
import sys
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
for _k in ("BOT_SCHEDULER", "SECTORMAP_SCHEDULER", "SCREENER_SCHEDULER", "TRENDS_SCHEDULER"):
    os.environ.setdefault(_k, "0")
os.environ.setdefault("DISCLOSURES_ENABLED", "0")
os.environ.setdefault("FLASK_SECRET_KEY", "t")

RESULTS = []


def check(cond, label):
    RESULTS.append((bool(cond), label))
    print(("✓ " if cond else "✗ ") + label)


# ── ① 백엔드 ───────────────────────────────────────────────────────────────
import app as A  # noqa: E402

sig = SimpleNamespace(evidence_json=json.dumps({"leg_type": "SHORT_INVERSE", "weight": 0.1, "is_etf": True}))
m = A._regime_ls_pos_meta(sig)
check(m == {"leg_type": "SHORT_INVERSE", "weight": 0.1}, f"인버스 레그 메타 {m}")
m = A._regime_ls_pos_meta(SimpleNamespace(evidence_json=json.dumps({"leg_type": "LONG_SECTOR", "weight": "0.25"})))
check(m == {"leg_type": "LONG_SECTOR", "weight": 0.25}, f"롱 레그 메타 (문자열 비중) {m}")
m = A._regime_ls_pos_meta(SimpleNamespace(evidence_json="{bad"))
check(m == {"leg_type": None, "weight": None}, "evidence 파싱 실패 → None")
check(A._regime_ls_pos_meta(None) == {"leg_type": None, "weight": None}, "신호 없음 → None")
check(A._regime_ls_pos_meta(SimpleNamespace(evidence_json=json.dumps({"leg_type": "X"})))["leg_type"] is None, "알 수 없는 레그 → None")

# ── ② 자산 버전 ─────────────────────────────────────────────────────────────
tpl = open(os.path.join(ROOT, "templates", "ai_bots.html"), encoding="utf-8").read()
sw = open(os.path.join(ROOT, "static", "service-worker.js"), encoding="utf-8").read()
_c = re.search(r"style\.css\?v=(\d+)", tpl)
_j = re.search(r"ai_bots\.js\?v=(\d+)", tpl)
_s = re.search(r"const CACHE_VERSION = 'sa-v(\d+)';", sw)
check(_c and int(_c.group(1)) >= 223, "style.css?v=223 이상")
check(_j and int(_j.group(1)) >= 67, "ai_bots.js?v=67 이상")
check(_s and int(_s.group(1)) >= 225, "서비스 워커 sa-v225 이상")

src = open(os.path.join(ROOT, "static", "js", "ai_bots.js"), encoding="utf-8").read()
check("balanced_swing" not in src, "ai_bots.js 에 은퇴 봇(balanced_swing) 키 없음")
check("regime_longshort" in src and "'섹터 롱숏'" in src, "섹터 롱숏 칩 · 약칭")
check("실전 국내 인버스 ETF는 기타 ETF 분류로 매매차익 과세(15.4%) 대상입니다." in src, "인버스 과세 안내 문구")
css = open(os.path.join(ROOT, "static", "css", "style.css"), encoding="utf-8").read()
pr3 = css[css.index("PR 3 (/ai-bots v2.3"):]
check("gradient" not in pr3, "PR 3 CSS 그라데이션 없음")
check("#3182f6" in pr3 and "#f04452" in pr3 and "#14b8a6" in pr3, "PR 3 CSS 팔레트 (숏 파랑 · 상승 빨강 · 활성 teal)")

# ── ③ 프론트 (node) ─────────────────────────────────────────────────────────
HARNESS = r"""
const fs = require('fs'), vm = require('vm');
const mk = () => { const e = { hidden: false, innerHTML: '', textContent: '', dataset: {}, value: '',
  style: { setProperty() {} }, classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
  addEventListener() {}, setAttribute() {}, getAttribute() { return null; }, querySelector() { return mk(); },
  querySelectorAll() { return []; }, closest() { return null; }, after() {}, remove() {} }; return e; };
const document = { querySelector: () => mk(), querySelectorAll: () => [], addEventListener() {}, createElement: () => mk(), hidden: false };
const window = { matchMedia: () => ({ matches: false, addEventListener() {} }), innerWidth: 1280 };
const ctx = { document, window, location: { hash: '' }, history: {}, console,
  fetch: () => new Promise(() => {}), setInterval() {}, clearInterval() {} };
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), ctx);
const F = window.__abPr3;
const D = Date.UTC(2026, 11, 12, 3, 0);            // 2026-12-12 12:00 KST
const ks = (stage, active) => ({ stage, active, drawdown_pct: -11.2, warn_pct: -10 });
const veto0 = { paired_count: 0, active_count: 0, items: [], basis: 'B' };
const veto = { paired_count: 2, active_count: 1, avoided_loss_count: 1, hit_rate_pct: 50, net_saved_pct: 3.4, avg_vetoed_base_pnl_pct: -1.7,
  basis: '청산 건만', items: [
    { date: '2026-12-15', ticker: 'AAA', name: '에이', veto_reason: '희석 위험', baseline_pnl_pct: -5.2, saved_pct: 5.2, status: 'STOP_LOSS', model_used: 'm-fast' },
    { date: '2026-12-16', ticker: 'BBB', name: '비', veto_reason: '루머', baseline_pnl_pct: null, saved_pct: null, status: 'ACTIVE', model_used: null }] };
const st = { KR: { regime: 'BEAR', index: 'KOSPI', squeeze_risk: 'MEDIUM', size_multiplier: 0.5, summary: '요약', bull_case: ['숏 커버링'], bear_case: '추세 지속', model_used: 'm-x', llm_date: '2026-12-12' },
             US: { regime: 'BULL', index: 'S&P 500' } };
console.log(JSON.stringify({
  d_start: F.freezeDays('2026-12-12', D), d_before: F.freezeDays('2026-12-12', Date.UTC(2026, 11, 11, 3)),
  d_kst_mid: F.freezeDays('2026-12-12', Date.UTC(2026, 11, 12, 16)),   // UTC 12/12 16:00 = KST 12/13 01:00 → 2일차
  d_bad: F.freezeDays('', D),
  fb: F.freezeBadge({ strategy_version: 'v2.3', freeze_start_date: '2026-12-12' }, Date.UTC(2026, 11, 21, 3)),
  c_none: F.lsCardBadge(null), c_bear: F.lsCardBadge({ KR: { regime: 'BEAR' }, US: { regime: 'BULL' } }),
  c_bull: F.lsCardBadge({ KR: { regime: 'BULL' }, US: { regime: 'BULL' } }), c_neu: F.lsCardBadge({ KR: { regime: 'NEUTRAL' }, US: { regime: 'BULL' } }),
  w_warn: F.warnBadge(ks('WARN', false)), w_norm: F.warnBadge(ks('NORMAL', false)), w_stop: F.warnBadge(ks('STOPPED', true)),
  l_long: F.legBadge({ leg_type: 'LONG_SECTOR', weight: 0.25 }), l_inv: F.legBadge({ leg_type: 'SHORT_INVERSE', weight: 0.1 }),
  l_none: F.legBadge({ leg_type: null }), l_half: F.legBadge({ leg_type: 'LONG_SECTOR', weight: 0.125 }),
  v0: F.vetoHtml(veto0), v: F.vetoHtml(veto), vnull: F.vetoHtml({ ...veto, hit_rate_pct: null }),
  sq: F.squeezeBody(st), sq0: F.squeezeBody({}), sqt: F.squeezeText(),
}));
"""

node = shutil.which("node")
if not node:
    print("! node 없음 — 프론트 실행 검사는 건너뜀")
else:
    hp = os.path.join(ROOT, "tests", "_pr3_harness.js")
    try:
        with open(hp, "w", encoding="utf-8") as f:
            f.write(HARNESS)
        r = subprocess.run([node, hp, os.path.join(ROOT, "static", "js", "ai_bots.js")], capture_output=True, text=True, timeout=60)
    finally:
        try:
            os.remove(hp)
        except OSError:
            pass
    check(r.returncode == 0, "node 실행 " + (r.stderr[-300:] if r.returncode else "OK"))
    o = json.loads(r.stdout.strip().splitlines()[-1]) if r.returncode == 0 else {}
    if o:
        check(o["d_start"] == 1, "동결 시작일 = 1일차")
        check(o["d_before"] == 1, "시작 전에도 최소 1일차")
        check(o["d_kst_mid"] == 2, "KST 자정 넘으면 2일차 (UTC 아님)")
        check(o["d_bad"] is None, "동결일 없음 → 배지 없음")
        check("v2.3 동결 · 10일차" in o["fb"] and "90일" in o["fb"] and 'class="ab-freeze"' in o["fb"], "동결 배지 문구 · 90일 툴팁")
        check("배치 대기" in o["c_none"] and "ab-lsb-wait" in o["c_none"], "레짐 없음 → 배치 대기 (회색)")
        check("BEAR 숏" in o["c_bear"] and "ab-lsb-short" in o["c_bear"], "KR BEAR → BEAR 숏 (파랑)")
        check("BULL 섹터" in o["c_bull"] and "ab-lsb-up" in o["c_bull"], "모두 BULL → BULL 섹터 (빨강)")
        check("중립" in o["c_neu"] and "ab-lsb-neu" in o["c_neu"], "NEUTRAL 섞임 → 중립 (앰버)")
        check("주의 0.5x" in o["w_warn"], "WARN → 주의 0.5x")
        check(o["w_norm"] == "" and o["w_stop"] == "", "NORMAL · STOPPED 는 WARN 배지 없음")
        check("롱 · 섹터" in o["l_long"] and "long" in o["l_long"] and ">25%<" in o["l_long"], "롱 레그 · 25% 칩")
        check("숏 · 인버스" in o["l_inv"] and "short" in o["l_inv"] and ">10%<" in o["l_inv"], "인버스 레그 · 10% 칩")
        check(o["l_none"] == "", "레그 없음 → 배지 없음")
        check(">12.5%<" in o["l_half"], "비중 12.5% 표기")
        check("v2.3 동결 이후 AI가 기각한 신호가 쌓이면" in o["v0"] and "ab-veto-kpi" not in o["v0"], "Veto 0건 → 안내 문구")
        v = o["v"]
        check("AI 기각(Veto) 짝 비교 성적표" in v and "종목별 대조" in v, "Veto 헤더 · 토글")
        check("2건" in v and "진행 중 1건" in v and "50.0%" in v and "1/2건 회피" in v, "Veto KPI 1 · 2")
        check("+3.40%p" in v and "평균 기준선 -1.70%" in v, "Veto KPI 3 누적 순방어 · 평균 기준선")
        check("진행 중</span>" in v and "m-fast" in v and "희석 위험" in v, "표: 진행 중 배지 · model_used · 사유")
        check("청산 건만" in v, "basis 각주")
        check("수집 중" in o["vnull"], "적중률 null → 수집 중")
        sq = o["sq"]
        check("MEDIUM" in sq and "0.5x" in sq and "숏 커버링" in sq and "추세 지속" in sq and "m-x" in sq and "2026-12-12" in sq, "스퀴즈 근거 KR 본문")
        check("아직 심사 기록이 없습니다" in sq, "US 심사 없음 안내")
        check(o["sq0"].count("아직 심사 기록이 없습니다") == 2, "상태 없음 → 두 시장 모두 안내")
        check(o["sqt"] == "AI 스퀴즈 심사 · 하락 배치 대기", "OV 없음 → 하락 배치 대기")


def test_all_checks_passed():
    bad = [l for ok, l in RESULTS if not ok]
    assert not bad, bad


if __name__ == "__main__":
    print(f"{sum(ok for ok, _ in RESULTS)} passed, {sum(not ok for ok, _ in RESULTS)} failed")
    sys.exit(1 if any(not ok for ok, _ in RESULTS) else 0)
