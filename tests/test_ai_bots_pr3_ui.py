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
css_all = open(os.path.join(ROOT, "static", "css", "style.css"), encoding="utf-8").read()
sw = open(os.path.join(ROOT, "static", "service-worker.js"), encoding="utf-8").read()
_c = re.search(r"style\.css\?v=(\d+)", tpl)
_j = re.search(r"ai_bots\.js\?v=(\d+)", tpl)
_s = re.search(r"const CACHE_VERSION = 'sa-v(\d+)';", sw)
check(_c and int(_c.group(1)) >= 224, "style.css?v=224 이상")
check(_j and int(_j.group(1)) >= 68, "ai_bots.js?v=68 이상")
check(_s and int(_s.group(1)) >= 227, "서비스 워커 sa-v227 이상")
check('id="abRoi"' not in tpl and 'id="abCompare"' in tpl, "AI ROI 실증 섹션은 통합 리포트로 흡수")
check(".ab-vtabs" in css_all and ".ab-pending-fold" in css_all and ".ab-h2h" in css_all, "시안 B CSS")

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
  ...(() => {   // sa-v231 시안 A
    const bb = (ex, ci, st = 'ok') => ({ label: 'x', n: st === 'collecting' ? 8 : 30, status: st, note: st === 'collecting' ? '표본 부족 (8/20거래일 · 수집 중)' : 'n',
      cum_ret_pct: 3, bm_cum: { weighted: 1, kospi: 2, spx_krw: 0.5 }, excess: { weighted: ex, kospi: ex == null ? null : ex - 1, spx_krw: ex },
      ci_95: ci, ci_95_by: { weighted: ci, kospi: ci, spx_krw: ci }, sharpe_ann: 1.2, dsr_prob: { '5': 60.1, '10': 45.2, '20': 30.3 }, dsr_note: '참고' });
    const bm = { start_date: '2026-12-12', weighted_is_approx: true, bots: { aggressive_momentum: bb(2.5, [-1, 6]), baseline_quant: bb(-1.5, [-4, 1]), intraday_scalp: bb(null, null, 'collecting') } };
    const pr = { start_date: '2026-12-12', end_date: '2027-03-12', elapsed_days: 3, remaining_days: 87, min_paired: 20, paired_progress_pct: 35,
      sign_test_p: 0.2512, net_saved_ci_95: [-1.5, 4.2], verdict_track: 'REVIEW_TRACK', criteria_summary: '유지: ≥20쌍' };
    return {
      bh: F.benchHtml(bm), bhk: F.benchHtml(bm, 'kospi', '20'), bh0: F.benchHtml(null),
      pd: F.pairedHtml({ n: 25, status: 'ok', wide_ci: true, note: '25거래일 누적 · 신뢰구간 넓음 (참고)', paired_diff_pct: 1.84, paired_ci_95: [-2.1, 5.6] }),
      pdc: F.pairedHtml({ n: 7, status: 'collecting', paired_diff_pct: null }),
      pr: F.preregHtml(pr, 7), pr0: F.preregHtml(null, 0),
      vpr: F.vetoHtml({ ...veto, preregistered: pr }), v0pr: F.vetoHtml({ ...veto0, preregistered: { ...pr, verdict_track: 'COLLECTING' } }),
      mm: F.maeHtml({ by_bot: { aggressive_momentum: { label: '공격형 모멘텀 (AI)', count: 4, avg_mae_pct: -3.4, avg_mfe_pct: 8.1, avg_giveback_pct: 5.2 } }, basis: '진입 · 청산 당일 봉 제외' }),
      dr: F.droppedHtml({ days: 120, skipped_risk: { n: 4, closed: 3, avg_pnl_pct: -1.8, avoided_pct: 66.7, status: null },
        skipped_slot: { n: 1, closed: 0, status: '표본 수집 중 (0건)' }, cancelled: { n: 3, avg5: -0.9, avg20: null, avoided5_pct: 66.7, status: null } },
        { status: '표본 수집 중 (0건)' }),
      rx0: F.roiExtraHtml({ approval: {} }), rx: F.roiExtraHtml({ mae_mfe: { by_bot: {} }, dropped: { days: 120 } }),
    };
  })(),
  ...(() => {
    const bot = (name, r, w, m, p, t) => ({ name, return_pct: r, win_rate: w, mdd_pct: m, payoff: p, trades: t });
    const cmpUp = { ai: bot('⚡ 공격형 모멘텀 (AI)', 3.5, 60, -4.1, 1.8, 5), baseline: bot('기준선 정량', 1.2, 50, -6.0, 1.1, 6), label: 'L' };
    const cmpDn = { ai: bot('공격형 모멘텀 (AI)', -1.0, 40, -8, 0.9, 3), baseline: bot('기준선 정량', 1.8, 55, -5, 1.3, 4) };
    const cmp0 = { ai: bot('공격형 모멘텀 (AI)', 0, null, null, null, 0), baseline: bot('기준선 정량', 0, null, null, null, 0) };
    const grp = (n, avg5, win5) => ({ n, n20: 0, avg5, avg20: null, win5 });
    const roiReady = { as_of: '2026-12-11', approval: { ready: true, gap5_pp: -2.8, gap20_pp: null, status20: '표본 수집 중 (0건)', min_n: 5,
        approved: grp(7, -0.6, 42.9), rejected: grp(6, 2.2, 66.7) },
      regime: { min_n: 3, rows: [
        { label: 'Risk-On', ai: { n: 0, avg: null }, control: { n: 0, avg: null }, excess_pp: null, status: '표본 수집 중 (0건)' },
        { label: '중립', ai: { n: 1, avg: 2 }, control: { n: 1, avg: 1 }, excess_pp: null, status: '표본 수집 중 (2건)' },
        { label: 'Risk-Off', ai: { n: 6, avg: -2.04 }, control: { n: 6, avg: 1.0 }, excess_pp: -3.04, status: null }] },
      gap_guard: { n: 0, status: '표본 수집 중 (0건)', min_n: 5 } };
    const roiGood = { ...roiReady, approval: { ...roiReady.approval, gap5_pp: 1.5, gap20_pp: 0.7 } };
    const roi0 = { as_of: '2026-12-11', approval: { ready: false, status: '표본 수집 중 (0건)', status20: '표본 수집 중 (0건)', approved: grp(0), rejected: grp(0) },
      regime: { rows: [] }, gap_guard: { status: '표본 수집 중 (0건)' } };
    const ov = { ai_comparison: cmpUp, veto_scorecard: veto, roi: roiReady };
    return { cu: F.compareHtml(cmpUp), cd: F.compareHtml(cmpDn), c0: F.compareHtml(cmp0), cnull: F.compareHtml(null),
      rr: F.roiHtml(roiReady), rg: F.roiHtml(roiGood), r0: F.roiHtml(roi0),
      vr: F.verifyReportHtml(ov, 'compare'), vrv: F.verifyReportHtml(ov, 'veto'), vrr: F.verifyReportHtml(ov, 'roi'),
      vrbad: F.verifyReportHtml(ov, 'zzz'), vr_none: F.verifyReportHtml({}), vr_onlyroi: F.verifyReportHtml({ roi: roi0 }) };
  })(),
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
        # 시안 B: AI 실증 리포트 3탭
        import re as _re
        panel = lambda h, k: h[h.index(f'id="abVp-{k}"'):]
        vr = o["vr"]
        check("AI 실증 리포트" in vr and 'role="tablist"' in vr and "2026-12-11 기준" in vr and "AI가 실제 도움이 되나?" in vr, "리포트 헤더 · 기준일 · tablist")
        check(all(t in vr for t in ("봇 대결", "기각 성적", "ROI 실증")) and vr.count('role="tab"') == 3 and vr.count('role="tabpanel"') == 3, "3탭 · 3패널")
        check(">5건<" in vr and ">2건<" in vr and ">13건<" in vr, "탭 건수 배지 (AI 청산 5 · Veto 짝 2 · ROI 7+6)")
        check('id="abVt-compare"' in vr and _re.search(r'id="abVt-compare"[^>]*aria-selected="true"', vr) and 'id="abVp-veto" aria-labelledby="abVt-veto" hidden' in vr, "기본 탭 = 봇 대결 · 나머지 패널 hidden")
        check(_re.search(r'id="abVt-veto"[^>]*aria-selected="true"', o["vrv"]) and 'id="abVp-compare" aria-labelledby="abVt-compare" hidden' in o["vrv"], "VERIFY_TAB=veto → 기각 성적 탭 선택")
        check(_re.search(r'id="abVt-roi"[^>]*aria-selected="true"', o["vrr"]), "VERIFY_TAB=roi → ROI 탭 선택")
        check(_re.search(r'id="abVt-compare"[^>]*aria-selected="true"', o["vrbad"]), "알 수 없는 탭 → 봇 대결")
        check(o["vr_none"] == "", "세 데이터 모두 없음 → 빈 문자열 (숨김)")
        check("ROI 실증" in o["vr_onlyroi"] and "ab-veto-empty" in o["vr_onlyroi"], "ROI 만 있어도 카드 표시 · 나머지 탭 빈 안내")
        vp = panel(vr, "veto")
        check("AI 기각(Veto) 짝 비교 성적표" in vp and "ab-veto-kpi" in vp and "방어 적중률" in vp and "누적 순방어" in vp, "기각 성적 탭 = 기존 vetoHtml 그대로")
        cu = o["cu"]
        check("ab-verdict is-up" in cu and "AI 검증 봇이 정량 기준선보다 +2.30%p 앞서고 있어요" in cu and ">+2.30%p<" in cu, "봇 대결 결론: AI 우세 +2.30%p")
        check("ab-h2h" in cu and "공격형 모멘텀 (AI)" in cu and "기준선 정량" in cu and ">지표<" in cu and "ab-dot-ai" in cu and "ab-dot-bs" in cu, "대결표 헤더 · 도트")
        check(all(k in cu for k in ("수익률", "승률", "최대 낙폭", "평균 손익비", "청산 거래")), "대결표 5행")
        check(cu.count("ab-win-pill") == 4 and cu.count("is-win") == 4, "우세 배지 4개 (청산 거래 행 제외)")
        check("⚡" not in cu, "봇 이름 이모지 제거")
        cd = o["cd"]
        check("ab-verdict is-dn" in cd and "아직 정량 기준선이 +2.80%p 앞서고 있어요" in cd and ">-2.80%p<" in cd, "봇 대결 결론: 기준선 우세")
        c0 = o["c0"]
        check("아직 청산 거래가 없어 비교 표본을 모으는 중이에요" in c0 and "ab-verdict-n" not in c0 and "ab-win-pill" not in c0, "청산 0건 → 수집 중 · 우세 없음")
        check("ab-veto-empty" in o["cnull"], "비교 데이터 없음 → 안내")
        rr = o["rr"]
        check("ab-roi-hero" in rr and ">-2.80%p<" in rr and "AI 선별 부진" in rr and "기각(거른) 종목이 승인 종목보다 오히려 더 올랐어요" in rr, "ROI 히어로 · 부진 해석")
        check("AI 승인" in rr and "AI 기각" in rr and "n=7" in rr and "n=6" in rr and "42.9%" in rr and "+2.20%" in rr, "승인 vs 기각 2열 박스")
        check("국면별 · Risk-Off" in rr and "AI -2.04% (6건) vs 정량 +1.00% (6건)" in rr and ">-3.04%p<" in rr, "준비된 국면 콤팩트 행")
        fold = rr[rr.index('<details class="ab-pending-fold"'):]
        check("표본 수집 중인 지표 4개" in fold and all(k in fold for k in ("20거래일 격차", "국면별 · Risk-On", "국면별 · 중립", "시가 갭 가드")), "수집 중 4개 → details 접기")
        check("국면별 · Risk-Off" not in fold and "20거래일 격차" not in rr[:rr.index('<details')], "준비된 지표는 접기 밖 · 20일 격차 행 없음")
        rg = o["rg"]
        check("AI 선별 유효" in rg and "승인 종목이 기각 종목보다 더 많이 올랐어요" in rg and "20거래일 격차" in rg and "+0.70%p" in rg and "표본 수집 중인 지표 3개" in rg, "ROI 유효 · 20일 격차 행 · 접기 3개")
        # sa-v231 시안 A
        bh = o["bh"]
        check('id="abBench"' in bh and "벤치마크 초과수익(α)" in bh and bh.count("data-bmb=") == 3 and bh.count("data-dsr=") == 3, "벤치 블록 · 기준 3 · DSR 3 필")
        check(_re.search(r'data-bmb="weighted" aria-pressed="true"', bh) and _re.search(r'data-dsr="10" aria-pressed="true"', bh), "기본: 실제비중 · N=10")
        check("+2.50%p" in bh and "-1.50%p" in bh and "ab-ci-bar" in bh and "ab-ci-pt is-up" in bh and "ab-ci-pt is-dn" in bh and "DSR(N=10) 45.2%" in bh, "CI 레인 · 점추정 · DSR")
        check("표본 부족 (8/20거래일 · 수집 중)" in bh and "참고" in bh and "근사" in bh, "수집 중 봇 · 참고 · 근사 안내")
        check(_re.search(r'data-bmb="kospi" aria-pressed="true"', o["bhk"]) and "DSR(N=20) 30.3%" in o["bhk"] and "+1.50%p" in o["bhk"], "KOSPI · N=20 전환")
        check(o["bh0"] == "", "벤치 없음 → 빈 문자열")
        check("AI 검증 순효과" in o["pd"] and "+1.84%p" in o["pd"] and "[-2.10%p ~ +5.60%p]" in o["pd"] and "신뢰구간 넓음" in o["pd"], "Δr 요약 바 · CI")
        check("수집 중 (7/20거래일)" in o["pdc"], "Δr 수집 중")
        check("90일 사전 등록 판정" in o["pr"] and "검토 구간" in o["pr"] and "D-87" in o["pr"] and "7</b> / 20쌍" in o["pr"]
              and "p 0.251" in o["pr"] and "[-1.50%p ~ +4.20%p]" in o["pr"] and 'role="progressbar"' in o["pr"], "사전 등록 게이지")
        check(o["pr0"] == "", "preregistered 없음 → 게이지 없음 (구버전 호환)")
        vpr = o["vpr"]
        check(vpr.index("ab-prereg") < vpr.index("ab-veto-kpis") and "방어 적중률" in vpr, "게이지가 KPI 위 · 기존 KPI 유지")
        check("표본 수집 중" in o["v0pr"] and "v2.3 동결 이후 AI가 기각한 신호가 쌓이면" in o["v0pr"] and "ab-veto-kpi" not in o["v0pr"], "0건 + 게이지")
        check("MAE -3.4%" in o["mm"] and "MFE +8.1%" in o["mm"] and "반납 <b>-5.2%p</b>" in o["mm"] and "당일 봉 제외" in o["mm"], "MAE · MFE · 반납폭")
        dr = o["dr"]
        check("리스크 가드" in dr and "-1.80%" in dr and "현금 · 슬롯" in dr and "CANCELLED" in dr and "SKIPPED_GAP" in dr and "표본 수집 중 (0건)" in dr, "버린 신호 3+1행")
        check(o["rx0"] == "" and 'id="abAccMae"' in o["rx"] and 'id="abAccDrop"' in o["rx"] and "최근 120일" in o["rx"], "ROI 아코디언 2개 (없으면 없음)")
        r0 = o["r0"]
        check("ab-roi-hero" not in r0 and "표본 수집 중인 지표 3개" in r0 and "AI 승인 vs 기각 (5거래일)" in r0 and "ab-veto-empty" in r0, "ROI 전부 수집 중 → 안내 + 접기")


def test_all_checks_passed():
    bad = [l for ok, l in RESULTS if not ok]
    assert not bad, bad


if __name__ == "__main__":
    print(f"{sum(ok for ok, _ in RESULTS)} passed, {sum(not ok for ok, _ in RESULTS)} failed")
    sys.exit(1 if any(not ok for ok, _ in RESULTS) else 0)
