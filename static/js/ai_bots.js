/* /ai-bots '실험실' 탭 — AI 봇 검증 대시보드 */
(function () {
  const $ = (s, el = document) => el.querySelector(s);
  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  // 접는 화살표(열리면 180도) · 버튼으로 여닫는 패널 (ui.js SAUi.fold)
  const CHEV = '<svg class="fold-chev" viewBox="0 0 12 12" width="12" height="12" aria-hidden="true" focusable="false"><path d="M2.5 4.5L6 8l3.5-3.5" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg>';
  const foldPanel = (panel, open) => { if (window.SAUi) window.SAUi.fold(panel, open); else panel.hidden = !open; };
  const pct = (v, d = 2) => v == null ? '—' : `${v > 0 ? '+' : ''}${Number(v).toFixed(d)}%`;
  const dirCls = (v) => v == null ? '' : v > 0 ? 'up' : v < 0 ? 'down' : 'flat';
  function krw(n) {
    if (n == null) return '—';
    const a = Math.abs(n), sign = n < 0 ? '-' : '';
    if (a >= 1e8) return sign + (a / 1e8).toFixed(2) + '억원';
    if (a >= 1e4) return sign + Math.round(a / 1e4).toLocaleString('ko-KR') + '만원';
    return sign + Math.round(a).toLocaleString('ko-KR') + '원';
  }
  // 손익 금액: 부호 + 천 단위 콤마 원화 (+14,230원 · -1,280,399원), 0원은 부호 없음 — 자산 규모(총 자산 · 현금 · 평가금)는 krw() 축약 유지
  function won(n) {
    if (n == null || !isFinite(n)) return '—';
    const r = Math.round(n);
    if (r === 0) return '0원';
    return (r > 0 ? '+' : '-') + Math.abs(r).toLocaleString('ko-KR') + '원';
  }
  // sa-v214: 봇 상세 계좌 · 평가금 1원 단위 (상단 요약 카드는 krw() 축약 유지)
  const krwExact = (n) => (n == null || !isFinite(n)) ? '—' : Math.round(n).toLocaleString('ko-KR') + '원';
  const px = (v, cur) => v == null ? '—' : cur === 'KRW' ? Math.round(v).toLocaleString('ko-KR') + '원'
    : '$' + Number(v).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });

  const STATUS = {
    PENDING: ['체결 대기', 'wait'], ACTIVE: ['진행 중', 'live'], TARGET_HIT: ['익절', 'win'],
    STOP_LOSS: ['손절', 'loss'], TRAILING_STOP: ['트레일링', 'trail'], TIME_STOP: ['기간만료', 'time'],
    TREND_EXIT: ['추세 이탈', 'time'], MA20_EXIT: ['20일선 이탈', 'trail'], LOW20_EXIT: ['20일 저점 이탈', 'trail'], RS_EXIT: ['RS 순위 이탈', 'trail'], REGIME_EXIT: ['120일선 이탈', 'trail'], AI_RISK_EXIT: ['AI 악재 청산', 'loss'], CANCELLED: ['취소', 'off'],
    SKIPPED_GAP: ['갭 과열 보류', 'gap'], EOD_CLOSE: ['마감 청산', 'time'],
  };
  // sa-v222 초단기 한국 오버나잇 가드 청산 세부 사유 (evidence exit_reason) — 상태 배지 이름만 바꿈
  const SCALP_EXIT = {
    EOD_LOSS_CUT: ['마감 손실 컷', 'loss'], AI_EOD_EXIT: ['AI 마감 청산', 'time'], BREAKEVEN_STOP: ['본전 스탑', 'trail'],
    CIRCUIT_BREAKER: ['갭 서킷브레이커', 'loss'], WAIT_5M_FAILED: ['5분 쿨다운 청산', 'loss'],
  };
  const stInfo = (x) => (x.exit_reason && SCALP_EXIT[x.exit_reason]) || STATUS[x.status] || [x.status, 'off'];
  const PNL_COLOR = new Set(['TRAILING_STOP', 'MA20_EXIT', 'LOW20_EXIT', 'RS_EXIT', 'REGIME_EXIT']);   // 손익 부호로 색
  const badge = (st, pnl) => {
    const [label, cls] = STATUS[st] || [st, 'off'];
    const c = PNL_COLOR.has(st) ? (pnl >= 0 ? 'win' : 'loss') : cls;   // 수익 여부로 색
    return `<span class="ab-badge ab-b-${c}">${label}</span>`;
  };

  let OV = null;

  // ── 개요 ──────────────────────────────────────────────────────────────
  // 봇 계좌 수치(수익률·평가금액)는 이 OV 하나만 쓴다 → 상단 카드와 상세 패널이 항상 같은 값 (서버도 60초 공용 스냅샷)
  async function loadOverview() {
    const r = await fetch('/api/ai-bots/overview');
    OV = await r.json();
    renderStatus();
    renderLog();
    renderCards();
    renderRegimeRisk(OV);
    renderVerifyReport();
    renderPostmortem();
  }

  function fmtWhen(iso) {
    const d = new Date(iso);
    return d.toLocaleString('ko-KR', { month: 'numeric', day: 'numeric', weekday: 'short', hour: '2-digit', minute: '2-digit', hour12: false });
  }

  function renderStatus() {
    const nb = OV.next_batch || {};
    $('#abNext').innerHTML = `다음 배치 <span title="장 마감 15:45 KST">🇰🇷 ${nb.KR ? esc(fmtWhen(nb.KR)) : '—'}</span><span class="ab-dot">·</span>`
      + `<span title="장 마감 16:30 뉴욕 (내 시각으로 표시)">🇺🇸 ${nb.US ? esc(fmtWhen(nb.US)) : '—'}</span>${freezeBadge(OV)}`;
  }
  // PR 3: v2.3 규칙 동결 배지 — 동결 시작일(freeze_start_date)부터 오늘(KST)까지 N일차 (최소 1)
  const FREEZE_TARGET_DAYS = 90;
  function freezeDays(fs, nowMs) {
    const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(fs || '');
    if (!m) return null;
    const kst = new Date((nowMs ?? Date.now()) + 9 * 3600e3);          // KST 달력 날짜
    const today = Date.UTC(kst.getUTCFullYear(), kst.getUTCMonth(), kst.getUTCDate());
    const start = Date.UTC(+m[1], +m[2] - 1, +m[3]);
    return Math.max(1, Math.floor((today - start) / 86400e3) + 1);
  }
  function freezeBadge(ov, nowMs) {
    const n = ov ? freezeDays(ov.freeze_start_date, nowMs) : null;
    if (n == null) return '';
    const v = ov.strategy_version || 'v2.3';
    const tip = `${v} 규칙 동결 ${ov.freeze_start_date} 시작 · ${FREEZE_TARGET_DAYS}일 동안 전략 규칙과 파라미터를 바꾸지 않고 실제 성과를 측정합니다 (목표 ${FREEZE_TARGET_DAYS}일 중 ${Math.min(n, FREEZE_TARGET_DAYS)}일째)`;
    return `<span class="ab-freeze" title="${esc(tip)}">${esc(v)} 동결 · ${n}일차</span>`;
  }

  // 'ⓘ 실행 로그 · 규칙' 패널: 최근 실행 4줄 + 진행 방식 + 봇별 전체 규칙
  function renderLog() {
    const runs = OV.recent_runs || [];
    $('#abLog').innerHTML = `
      <div class="ab-log-grid">
        <section><h3 class="ab-h3">최근 실행</h3>
          ${runs.length ? `<ul class="ab-log-list">${runs.map((x) => `<li><b>${esc(x.market)}</b> ${esc(x.as_of)} · ${x.skipped ? '휴장/장중 — 추적만' : `${x.tickers}종목 분석 · 신호 ${x.signals}건 · AI ${x.ai_calls ?? 0}회`}${runMacro(x)}</li>`).join('')}</ul>`
            : '<p class="ab-muted">아직 실행된 배치가 없습니다.</p>'}</section>
        <section><h3 class="ab-h3">진행 방식</h3>
          <p class="ab-log-p">장 마감 후 신호 → 다음 장 시가 체결 → 장중 5분마다 손절·익절 확인 · AI 평가 하루 최대 ${OV.ai_budget_limit}회 · 수수료 매수·매도 각 0.15%</p>
          <ul class="ab-log-guards">
            <li><b>최소 거래대금</b> 최근 20일 평균 국내 30억 원 · 미국 $5M 미만은 후보 제외</li>
            <li><b>시가 갭 가드 (B4 두 봇)</b> 6% 넘게 갭상승하거나 기대수익의 35% 이상을 이미 소진하면 <em>갭 과열 보류</em> — 주도주 · 섹터 롱숏은 미적용</li>
            <li><b>실적 블랙아웃 (B4 두 봇)</b> 실적 발표 D-3 ~ D+1 신규 매수 보류 (한국 · 미국 동일, 실적 일정이 없는 종목만 생략)</li>
            <li><b>포트폴리오 리스크</b> B4 두 봇 동일 섹터 35% 상한(지주·기타 제외) · 매크로 현금 버퍼 미적용 · 5개 봇 모두 누적 MDD -15% 킬 스위치</li>
            <li><b>공격형 모멘텀 (AI) vs 기준선 정량 (B4)</b> 종가가 직전 20거래일 고가 돌파 + RS 상위 15% → 공격형만 AI 검증(최종 신뢰도 75↑) · 손절 -7%(장중 5분 체크) · +15% 뒤 고점 대비 -10% 트레일링 · 종가 20일선 이탈 청산 · 최대 6종목 × 16% · 하루 신규 3건 — 같은 규칙에서 AI 유무만 다름</li>
            <li><b>중장기 주도주 (B2)</b> 지수(KOSPI · S&amp;P 500) 종가 &gt; 120일선일 때 RS 순위 6위 안 종목으로 빈 슬롯 채움 · 최대 6종목 × 17% · RS 15위 밖 또는 지수 120일선 이탈 시 종가 청산 · 고정 손절 없음 · AI 호출 0회</li>
            <li><b>섹터 롱숏 (AI)</b> 고정 ETF 유니버스 · 대표 지수 레짐 BULL(120일선 위 2일) → 섹터 ETF RS 상위 2 × 25% · BEAR(120일선 · 20일선 아래 3일) → 인버스 ETF 최대 2 × 20% × AI 스퀴즈 배수(LOW 1.0 · MEDIUM 0.5 · HIGH 0) · 인버스 손절 -4~-8%(ATR) · 최대 15거래일 · +4% 뒤 고점 -3% 트레일링 · 고변동(VIX 30 · KOSPI RV20 28%) 신규 차단</li>
            <li><b>초단기 모멘텀 (A5+A1, 1분 감시)</b> A1 오전 갭 15분 ORB (갭 +3% 이상 · 개장 15분 고가 돌파) · A5 오후 HOD 재돌파 (20일선 위 · 당일 고가 재돌파) · 시장별 4×12.5% 슬롯 (한국 50% · 미국 50%) · 손절 -3% · +3% 이후 고점 대비 -3% 트레일링 · 최대 5거래일 보유(오버나잇 허용) · 누적 MDD -15% 킬 스위치 · AI 호출 0회</li>
            <li><b>RS 순위</b> 0.6 × 60일 + 0.4 × 20일 수익률 — 20일 평균 거래대금 국내 30억 · 미국 $5M 이상 종목 중 시장별 순위 (장 마감 배치 확정)</li>
          </ul></section>
      </div>
      <h3 class="ab-h3">봇별 규칙</h3>
      <div class="ab-log-rules">${OV.bots.map((b) => `
        <div class="ab-log-rule" style="--bot:${esc(b.color)}"><b>${esc(bname(b.name))}</b>
          <div><span>진입</span>${esc(b.summary.rule)}</div><div><span>청산</span>${esc(b.summary.exit)}</div>
          <div><span>한도</span>${esc(b.summary.limits)}</div>
          ${b.summary.macro ? `<div><span>국면</span>${esc(b.summary.macro)}</div>` : ''}
          ${b.summary.guard ? `<div><span>방어</span>${esc(b.summary.guard)}</div>` : ''}
          ${b.summary.data ? `<div><span>AI 맥락</span>${esc(b.summary.data)}</div>` : ''}
          ${b.summary.lead ? `<div><span>주도 섹터</span>${esc(b.summary.lead)}</div>` : ''}
          ${b.summary.intraday ? `<div><span>장중</span>${esc(b.summary.intraday)}</div>` : ''}</div>`).join('')}</div>`;
  }
  // 최근 실행 줄 끝: 국면 · 보류 집계 (8단계)
  function runMacro(x) {
    if (x.skipped || !x.macro) return '';
    const h = x.holds || {}, lab = { risk_on: 'Risk-On', neutral: '중립', risk_off: 'Risk-Off' }[x.macro] || x.macro;
    const extra = [h.earnings ? `실적 보류 ${h.earnings}` : '', h.macro ? `국면 보류 ${h.macro}` : ''].filter(Boolean).join(' · ');
    const bo = x.bull_override || {};
    const bull = bo.applied ? ` · <span class="ab-rg rg-bull" title="${esc(bo.reason || '')}">지수 강세 완화</span>` : '';
    const lead = (x.leading || []).length ? ` · 주도 ${(x.leading || []).map((z) => `${esc(z.name)} ${z.ret_pct >= 0 ? '+' : ''}${Number(z.ret_pct).toFixed(1)}%`).join(' · ')}` : '';
    return ` · <span class="ab-rg rg-${esc(x.macro)}" title="${esc(Object.values(x.macro_adjust || {}).join(' / '))}">국면 ${esc(lab)}</span>${bull}${extra ? ` · ${esc(extra)}` : ''}${lead}`;
  }

  // 전략 성격 키워드 칩 (긴 규칙 문장은 'ⓘ 실행 로그 · 규칙'과 상세 패널에서)
  const CHIPS = {
    aggressive_momentum: ['KR 단기RS · US 돌파', 'AI 검증'], regime_longshort: ['레짐 롱숏 ETF', 'AI 스퀴즈 심사'],
    intraday_scalp: ['A5+A1 돌파', '시장별 4×12.5%'], baseline_quant: ['KR 단기RS · US 돌파', 'AI 미적용'],
    trend_long: ['B2 주도주', 'RS Top 6'],
  };
  // UI 통일 2차: 봇 이름은 이모지 없이 표시 (DB 이름 · emoji 필드는 그대로, 색 막대가 구분 역할)
  const bname = (v) => String(v == null ? '' : v).replace(/^[\p{Extended_Pictographic}\uFE0F\u200D\s]+/u, '');
  const SHORT = { aggressive_momentum: '공격형(AI)', regime_longshort: '섹터 롱숏', intraday_scalp: '초단기', baseline_quant: '기준선',
                  trend_long: '주도주' };
  // 봇 성격 배지: AI 검증 / 정량 추세추종 / 정량 모멘텀(teal 소프트) / 정량만
  const tagHtml = (b) => b.use_ai ? '<span class="ab-tag ai">AI 검증</span>'
    : b.kind === 'scalp' ? '<span class="ab-tag scalp">정량 모멘텀</span>'
    : `<span class="ab-tag">${({ trend: '정량 추세추종', leader: '정량 RS 주도주', core: '정량 코어-위성', b4: '정량만' })[b.kind] || '정량만'}</span>`;
  // v2 보유 표의 '목표까지' 칸: 주도주 · 코어-위성 = 현재 RS 순위 / B4 = 20일선까지 / 예전 돈치안 = 20일 저점까지
  const ROT_KINDS = new Set(['leader', 'core']);
  const posCol = (b) => ROT_KINDS.has(b.kind) ? 'RS 순위' : (b.kind === 'b4' || b.kind === 'regime_ls') ? '청산 기준' : b.kind === 'trend' ? '20일 저점까지' : '목표까지';
  const roleLab = (r) => ({ core: '코어 ETF', satellite: '위성', leader: '주도주' })[r] || '';
  const posVal = (p, b) => ROT_KINDS.has(b.kind) ? (p.role === 'core' ? '코어 ETF' : p.rs_rank == null ? '순위 밖' : `${p.rs_rank}위`)
    : b.kind === 'b4' ? b3Main(p) : b.kind === 'regime_ls' ? `${lsMain(p)} · ${lsSub(p)}` : b.kind === 'trend' ? `20일 저점 ${pct(p.to_low20_pct)}` : `목표 ${pct(p.to_target_pct)}`;
  // sa-v210 B3: 한국 = 단기 RS 순위(20위 이탈 · KOSPI 120일선 청산) / 미국 = 20일선까지 여유
  const isKrB3 = (p) => p.role === 'kr_short_rs' || /\.(KS|KQ)$/i.test(p.ticker || '');
  const b3Main = (p) => isKrB3(p) ? (p.short_rs_rank == null ? '단기RS 순위 밖' : `단기RS ${p.short_rs_rank}위`) : `20일선 ${pct(p.to_ma20_pct)}`;
  const b3Sub = (p) => isKrB3(p) ? '20위 이탈 · KOSPI 120일선' : '손절 -7% · S&P500 120일선';
  // PR 3 섹터 롱숏: 레그 배지(롱 · 섹터 빨강 / 숏 · 인버스 파랑) · 목표 비중 칩 · 청산 기준
  const isInv = (p) => p.leg_type === 'SHORT_INVERSE';
  const wtTxt = (w) => (w == null || !isFinite(w) || w <= 0) ? '' : `${Math.round(Number(w) * 1000) / 10}%`;
  const legBadge = (p) => {
    if (!p || !p.leg_type) return '';
    const leg = isInv(p) ? '<span class="ab-leg-b short" title="하락 레짐 인버스 ETF 레그">숏 · 인버스</span>'
      : '<span class="ab-leg-b long" title="상승 레짐 섹터 ETF 레그">롱 · 섹터</span>';
    const w = wtTxt(p.weight);
    return leg + (w ? ` <span class="ab-wt-chip" title="진입 목표 비중">${w}</span>` : '');
  };
  const lsMain = (p) => isInv(p) ? `보유 ${p.holding_days ?? 0}/15일` : 'RS 5위 밖';
  const lsSub = (p) => isInv(p) ? '손절 · 15일 · BULL 전환' : 'BEAR 전환 시 청산';
  // 섹터 롱숏 레짐 (overview regime_ls_status 만)
  const LS_REG = { BULL: ['BULL', 'up'], BEAR: ['BEAR', 'short'], NEUTRAL: ['NEUTRAL', 'neu'] };
  const lsStatus = (m) => ((OV && OV.regime_ls_status) || {})[m] || {};
  const lsRegBadge = (x) => {
    const r = LS_REG[x && x.regime];
    return r ? `<span class="ab-lsb ab-lsb-${r[1]}">${r[0]}</span>` : '<span class="ab-lsb ab-lsb-wait">대기</span>';
  };
  // 상단 카드 배지: KR/US 중 BEAR 하나라도 → BEAR 숏 / 기록 있는 시장 모두 BULL → BULL 섹터 / 그 외 중립 / 기록 없음 → 배치 대기
  function lsCardBadge(st) {
    st = st || {};
    const regs = ['KR', 'US'].map((m) => (st[m] || {}).regime).filter(Boolean);
    const tip = ['KR', 'US'].map((m) => `${m} ${(st[m] || {}).regime || '대기'}`).join(' · ');
    if (!regs.length) return `<span class="ab-lsb ab-lsb-wait" title="${tip}">배치 대기</span>`;
    if (regs.includes('BEAR')) return `<span class="ab-lsb ab-lsb-short" title="${tip}">BEAR 숏</span>`;
    if (regs.every((r) => r === 'BULL')) return `<span class="ab-lsb ab-lsb-up" title="${tip}">BULL 섹터</span>`;
    return `<span class="ab-lsb ab-lsb-neu" title="${tip}">중립</span>`;
  }
  const warnBadge = (ks) => ks && !ks.active && ks.stage === 'WARN'
    ? `<span class="ab-lsb ab-lsb-warn" title="누적 낙폭 ${ks.drawdown_pct != null ? Number(ks.drawdown_pct).toFixed(1) : '—'}% (경고 ${ks.warn_pct ?? -10}%) — 신규 매수 수량 0.5배">주의 0.5x</span>` : '';
  const sqMult = (x) => x && x.size_multiplier != null ? `${Number(x.size_multiplier).toFixed(1)}x` : '—';
  const sub2 = (k, v, cls = '') => `<div class="ab-sb"><span>${k}</span><b class="${cls}">${v}</b></div>`;

  function renderCards() {
    const el = $('#abCards');
    el.classList.toggle('n5', OV.bots.length === 5);           // 5봇: PC 5열 · 2열 화면은 마지막 카드 풀폭
    el.innerHTML = OV.bots.map((b) => {
      const a = b.account || {}, s = b.stats || {};
      const ks = b.killswitch;
      // MDD 킬 스위치 발동 봇만: 카드 위 경고 배너 (+ 소유자에게만 '수동 재가동'). 평소에는 아무것도 추가하지 않음
      const kill = ks && ks.active ? `
        <div class="ab-kill" role="alert" style="--bot:${esc(b.color)}">
          <span class="ab-kill-t"><svg class="ui-ic" viewBox="0 0 16 16" width="14" height="14" aria-hidden="true" focusable="false"><path d="M5.4 1.8h5.2l3.6 3.6v5.2l-3.6 3.6H5.4l-3.6-3.6V5.4z" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round"/><path d="M8 5v3.6" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/><circle cx="8" cy="11" r=".9" fill="currentColor"/></svg>MDD 킬 스위치 정지 중 (${ks.dd_pct != null ? Number(ks.dd_pct).toFixed(1) : '—'}%)</span>
          ${OV.can_manage ? `<button type="button" class="ab-kill-btn" data-key="${esc(b.key)}">수동 재가동</button>` : ''}
        </div>` : '';
      return `${kill ? `<div class="ab-card-kill">${kill}` : ''}
      <button type="button" class="ab-card" data-key="${esc(b.key)}" style="--bot:${esc(b.color)}" aria-pressed="false" aria-label="${esc(bname(b.name))} 상세 보기">
        <div class="ab-card-top">
          <span class="ab-card-name"><span class="ab-swatch" aria-hidden="true"></span>${esc(bname(b.name))}</span>
          <span class="ab-card-bdgs">${b.kind === 'regime_ls' ? lsCardBadge(OV.regime_ls_status) : ''}${warnBadge(ks)}${tagHtml(b)}</span>
        </div>
        <div class="ab-card-mid">
          <span class="ab-card-ret ${dirCls(a.return_pct)}">${pct(a.return_pct)}</span>
          <span class="ab-card-eq">${krw(a.total_krw)}</span>
        </div>
        <div class="ab-sbs">
          ${sub2('승률', s.win_rate == null ? '—' : s.win_rate + '%')}
          ${sub2('MDD', s.mdd_pct == null ? '—' : pct(s.mdd_pct), s.mdd_pct < 0 ? 'down' : '')}
          ${sub2('보유', `${s.open || 0}종목`)}
          ${sub2('청산', `${s.trades || 0}회`)}
        </div>
        <div class="ab-chips">${(CHIPS[b.key] || []).map((c) => `<span class="ab-chip">${esc(c)}</span>`).join('')}</div>
        <div class="ab-card-mini"><span class="ab-mini-in">
          <span>승률 <b>${s.win_rate == null ? '—' : s.win_rate + '%'}</b></span><span>보유 <b>${s.open || 0}</b></span><span>MDD <b class="${s.mdd_pct < 0 ? 'down' : ''}">${s.mdd_pct == null ? '—' : pct(s.mdd_pct)}</b></span>
        </span></div>
      </button>${kill ? '</div>' : ''}`;
    }).join('');
    el.querySelectorAll('.ab-kill-btn').forEach((btn) => btn.addEventListener('click', async (e) => {
      e.stopPropagation();
      if (!confirm('MDD 킬 스위치를 해제하고 신규 매수를 다시 시작할까요?')) return;
      btn.disabled = true;
      try {
        const r = await fetch(`/api/ai-bots/${encodeURIComponent(btn.dataset.key)}/killswitch/reset`, { method: 'POST' });
        if (!r.ok) throw new Error(r.status);
        await loadOverview();
      } catch (err) { btn.disabled = false; alert('재가동하지 못했습니다. 잠시 후 다시 시도해 주세요.'); }
    }));
    el.querySelectorAll('.ab-card').forEach((c) => c.addEventListener('click', () => openDetail(c.dataset.key, window.innerWidth < 1100)));
  }

  // ── 시장 국면 & 리스크 (차트 오른쪽 · overview 응답만) ─────────────────────────────
  // 국면: 시장별 가장 최근 배치(휴장 · 장중 추적만 회차 제외). 손실 한도: 킬 스위치 대상 4봇 누적 MDD vs 한도(-15%)
  let REG_OPEN = false;
  const REG_ORDER = ['trend_long', 'aggressive_momentum', 'regime_longshort', 'intraday_scalp', 'baseline_quant'];
  const fix2 = (v) => `${Number(v) > 0 ? "+" : ""}${Number(v).toFixed(2)}%`;
  function regTone(x) {
    const bo = x.bull_override || {};
    if (x.macro === 'risk_on') return 'pill-on';
    if (bo.applied) return 'pill-warn';
    return x.macro === 'risk_off' ? 'pill-off' : 'pill-neu';
  }
  function regBadge(x) {
    const bo = x.bull_override || {};
    return bo.applied && bo.label ? bo.label : (x.macro_label || '—');
  }
  // PR 3: 국면 행에 섹터 롱숏 레짐(3상태) · 변동성 · 차단 사유 1줄
  function lsRegLine(mkt) {
    const x = lsStatus(mkt);
    const vol = mkt === 'KR' ? (x.kr_rv20 != null ? `KR RV20 <b>${Number(x.kr_rv20).toFixed(1)}%</b>` : 'KR RV20 —')
      : (x.us_vix != null ? `US VIX <b>${Number(x.us_vix).toFixed(1)}</b>` : 'US VIX —');
    const og = x.oversold_guard;
    const flags = [x.high_vol ? `<span class="ab-ls-flag" title="${esc(x.high_vol_why || '')}">고변동 차단</span>` : '',
      og && og.blocked ? `<span class="ab-ls-flag" title="${esc(og.why || '')}">과매도 보류</span>` : ''].join('');
    return `<div class="ab-reg-ls" title="${esc(x.why || '섹터 롱숏 레짐 — 장 마감 배치 기준')}"><span class="ab-reg-ls-t">섹터 롱숏</span>${lsRegBadge(x)}<span class="ab-reg-ls-v">${vol}</span>${flags}</div>`;
  }
  // AI 스퀴즈 심사 1줄 + 근거 버튼 (근거 모달은 openSqueeze)
  function squeezeText() {
    const parts = ['KR', 'US'].map((m) => [m, lsStatus(m)]).filter(([, x]) => x.squeeze_risk);
    if (!parts.length) return 'AI 스퀴즈 심사 · 하락 배치 대기';
    return 'AI 스퀴즈 심사 · ' + parts.map(([m, x]) => `${m} ${x.squeeze_risk} (${sqMult(x)})`).join(' · ');
  }
  const squeezeLine = () => `<div class="ab-reg-sq"><span class="ab-reg-sq-t">${esc(squeezeText())}</span><button type="button" class="ab-sq-btn" data-sq="1" aria-haspopup="dialog">근거</button></div>`;
  function renderRegimeRisk(ov) {
    const el = $('#abRegime');
    if (!el || !ov) return;
    const runs = ov.recent_runs || [];
    const lastRun = (mkt) => runs.find((x) => x.market === mkt && !x.skipped && x.macro);
    const m120 = ov.ma120_regime || {};
    // v2: 대표 지수 120일선 칩 (위 = 주도주 · 코어-위성 진입 허용 / 아래 = 신규 없음 · 보유 청산)
    const maPill = (mkt) => {
      const g = m120[mkt] || {}, idx = g.index || (mkt === 'US' ? 'S&P 500' : 'KOSPI');
      if (g.above_ma120 == null) return `<span class="ab-reg-pill pill-neu" title="${esc(idx)} 120일선 자료 수집 중">${esc(idx)} 120일선 —</span>`;
      const d = g.ma120_dist_pct == null ? '' : ` ${g.ma120_dist_pct >= 0 ? '+' : ''}${Number(g.ma120_dist_pct).toFixed(1)}%`;
      return `<span class="ab-reg-pill ${g.above_ma120 ? 'pill-on' : 'pill-off'}" title="${esc(idx)} 종가 vs 120일선 — ${g.above_ma120 ? '위: 주도주 진입 허용' : '아래: 주도주 신규 없음 · 보유 청산'}">${esc(idx)} 120일선 ${g.above_ma120 ? '위' : '아래'}${d}</span>`;
    };
    const rows = [['KR', '한국'], ['US', '미국']].map(([mkt, lab]) => {
      const x = lastRun(mkt);
      if (!x) return { mkt, html: `<div class="ab-reg-row"><div class="ab-reg-top"><span class="ab-reg-mkt">${lab}</span>${maPill(mkt)}</div>
        <div class="ab-reg-line ab-muted">최근 실행 기록 없음</div>${lsRegLine(mkt)}</div>`, chip: '—', tone: 'pill-neu' };
      const bo = x.bull_override || {}, tone = regTone(x), badge = regBadge(x);
      const lead = (x.leading || []).slice(0, 2).filter((z) => z && z.name);
      return { mkt, chip: badge, tone, html: `<div class="ab-reg-row">
        <div class="ab-reg-top"><span class="ab-reg-mkt">${lab}</span><span class="ab-reg-pill ${tone}">${esc(badge)}</span>${maPill(mkt)}${x.as_of ? `<span class="ab-reg-asof" title="이 시장 마지막 장 마감 배치 기준">${esc(String(x.as_of).slice(5, 10).replace('-', '/'))} 배치</span>` : ''}</div>
        <div class="ab-reg-line">${esc(bo.reason || x.macro_label || '—')}</div>
        ${lead.length ? `<div class="ab-reg-lead">주도: ${lead.map((z) => `${esc(z.name)} <b class="${dirCls(z.ret_pct)}">${z.ret_pct == null ? '—' : `${z.ret_pct >= 0 ? '+' : ''}${Number(z.ret_pct).toFixed(1)}%`}</b>`).join(' · ')}</div>` : ''}
        ${lsRegLine(mkt)}
      </div>` };
    });
    const by = Object.fromEntries((ov.bots || []).map((b) => [b.key, b]));
    const gauges = REG_ORDER.map((k) => by[k]).filter((b) => b && (b.killswitch || b.key === 'intraday_scalp')).map((b) => {   // 초단기도 누적 MDD -15% (다른 봇과 동일)
      const s = b.stats || {}, ks = b.killswitch;
      let name = bname(b.name), val = s.mdd_pct, limit = ks && ks.threshold != null ? Number(ks.threshold) : -15.0, active = !!(ks && ks.active), tip = 'MDD vs 킬 스위치 한도';
      const v = val == null || !isFinite(val) ? null : Number(val);
      const use = v != null && v < 0 && limit ? Math.abs(v / limit) * 100 : 0;
      const w = use > 0 ? Math.max(4, Math.min(100, use)) : 0;
      const color = active ? '#f04452' : use > 60 ? '#f59e0b' : 'var(--bot)';
      return { v, mdd: s.mdd_pct == null || !isFinite(s.mdd_pct) ? null : Number(s.mdd_pct), html: `<div class="ab-mdd-row${active ? ' is-kill' : ''}" style="--bot:${esc(b.color)}" title="${esc(tip)}">
        <div class="ab-mdd-lab"><span class="ab-mdd-dot" aria-hidden="true"></span><span class="ab-mdd-name">${esc(name)}</span>${active ? '<span class="ab-mdd-badge">발동</span>' : ''}</div>
        <div class="ab-mdd-val"><b class="${v != null && v < 0 ? 'down' : ''}">${v == null ? '—' : fix2(v)}</b><small> / ${fix2(limit)}</small></div>
        <div class="ab-mdd-track" role="meter" aria-label="${esc(name)} 손실 한도 사용률" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${Math.round(Math.min(100, use))}"><div class="ab-mdd-fill" style="width:${w.toFixed(1)}%;background:${color}"></div></div>
      </div>` };
    });
    const vs = gauges.map((g) => g.mdd).filter((v) => v != null);   // '최대 MDD' = 봇별 누적 MDD 중 최저
    const worst = vs.length ? Math.min(...vs) : null;
    const chev = '<svg class="ab-racc-chev" viewBox="0 0 16 16" width="14" height="14" aria-hidden="true" focusable="false"><path d="M4 6l4 4 4-4" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg>';
    el.classList.toggle('is-open', REG_OPEN);
    el.innerHTML = `
      <button type="button" class="ab-regime-acc" aria-expanded="${REG_OPEN}" aria-controls="abRegimeBody">
        <span class="ab-racc-t">시장 국면 &amp; 리스크</span>
        <span class="ab-racc-sum">${rows.map((r) => `<span class="ab-racc-chip">${r.mkt} <b class="ab-reg-pill ${r.tone}">${esc(r.chip)}</b></span>`).join('<span class="ab-racc-sep" aria-hidden="true">|</span>')}<span class="ab-racc-chip">최대 MDD <b class="${worst != null && worst < 0 ? 'down' : ''}">${worst == null ? '—' : fix2(worst)}</b></span></span>
        ${chev}
      </button>
      <div class="p-head ab-regime-head"><h2 class="card-title" id="abRegimeTitle">시장 국면 &amp; 리스크</h2><span class="ab-regime-sub">실시간 국면 · 킬스위치</span></div>
      <div class="ab-regime-body" id="abRegimeBody">
        <div class="ab-reg-rows">${rows.map((r) => r.html).join('')}</div>
        ${squeezeLine()}
        <div class="ab-mdd-sec">
          <div class="ab-mdd-h">봇별 손실 한도 여유 <span>(누적 MDD -15%)</span></div>
          ${gauges.length ? gauges.map((g) => g.html).join('') : '<div class="ab-muted">표시할 봇 없음</div>'}
        </div>
      </div>`;
    el.querySelector('.ab-regime-acc').addEventListener('click', (e) => {
      REG_OPEN = !REG_OPEN;
      el.classList.toggle('is-open', REG_OPEN);
      e.currentTarget.setAttribute('aria-expanded', String(REG_OPEN));
    });
  }

  // ── 시안 B: AI 실증 리포트 (봇 대결 · 기각 성적 · ROI 실증 3탭 단일 카드) — overview 응답만 ──
  let VERIFY_TAB = 'compare';
  const VR_TABS = ['compare', 'veto', 'roi'];
  const vrEmpty = (t) => `<p class="ab-veto-empty">${t}</p>`;
  const gapCls = (v) => v == null || v === 0 ? 'is-flat' : v > 0 ? 'is-up' : 'is-dn';
  function compareHtml(c) {
    if (!c || !c.ai || !c.baseline) return vrEmpty('공격형 모멘텀 (AI)과 기준선 정량 봇 기록이 모두 있어야 비교할 수 있어요.');
    const A = c.ai, B = c.baseline;
    const trades = (A.trades || 0) + (B.trades || 0);
    const gap = A.return_pct != null && B.return_pct != null ? Math.round((A.return_pct - B.return_pct) * 100) / 100 : null;
    let msg, cls = gapCls(gap);
    if (!trades || gap == null) { msg = '아직 청산 거래가 없어 비교 표본을 모으는 중이에요'; cls = 'is-flat'; }
    else if (gap > 0) msg = `AI 검증 봇이 정량 기준선보다 ${pp2(gap)} 앞서고 있어요`;
    else if (gap < 0) msg = `아직 정량 기준선이 ${pp2(-gap)} 앞서고 있어요`;
    else msg = '두 봇의 수익률이 같아요';
    const verdict = `<div class="ab-verdict ${cls}"><p class="ab-verdict-t">${msg}</p>
      ${trades && gap != null ? `<b class="ab-verdict-n">${pp2(gap)}</b>` : ''}</div>`;
    const rows = [
      ['수익률', (x) => pct(x.return_pct), (x) => x.return_pct],
      ['승률', (x) => x.win_rate == null ? '—' : x.win_rate + '%', (x) => x.win_rate],
      ['최대 낙폭', (x) => x.mdd_pct == null ? '—' : pct(x.mdd_pct), (x) => x.mdd_pct],
      ['평균 손익비', (x) => x.payoff == null ? '—' : Number(x.payoff).toFixed(2), (x) => x.payoff],
      ['청산 거래', (x) => (x.trades || 0) + '건', null],
    ];
    const win = (f) => {
      if (!f || !trades) return 0;
      const va = f(A), vb = f(B);
      if (va == null || vb == null || va === vb) return 0;
      return va > vb ? 1 : 2;
    };
    const pill = '<span class="ab-win-pill">우세</span>';
    const body = rows.map(([k, f, raw]) => {
      const w = win(raw);
      return `<div class="ab-h2h-row" role="row">
        <span role="cell" class="ab-h2h-ai${w === 1 ? ' is-win' : ''}">${w === 1 ? pill : ''}${f(A)}</span>
        <span role="rowheader" class="ab-h2h-k">${k}</span>
        <span role="cell" class="ab-h2h-bs${w === 2 ? ' is-win' : ''}">${f(B)}${w === 2 ? pill : ''}</span></div>`;
    }).join('');
    return `${verdict}
      <div class="ab-h2h" role="table" aria-label="${esc(c.label || '동일 B4 정량 규칙에서 AI 검증 유무 비교')}">
        <div class="ab-h2h-row ab-h2h-head" role="row">
          <span role="columnheader" class="ab-h2h-ai"><i class="ab-dot-ai" aria-hidden="true"></i>${esc(bname(A.name) || '공격형 모멘텀 (AI)')}</span>
          <span role="columnheader" class="ab-h2h-k">지표</span>
          <span role="columnheader" class="ab-h2h-bs">${esc(bname(B.name) || '기준선 정량')}<i class="ab-dot-bs" aria-hidden="true"></i></span></div>
        ${body}</div>
      <p class="ab-note">${esc(c.label || '동일 B4 정량 규칙에서 AI 검증 유무 비교')} · 거래가 적을 때는 차이가 우연일 수 있어요.</p>`;
  }
  function roiHtml(r) {
    if (!r) return vrEmpty('장 마감 배치가 한 번 돌면 AI 승인 · 기각 사후 수익률이 집계돼요.');
    const a = r.approval || {}, ap = a.approved || {}, rj = a.rejected || {};
    const g = r.gap_guard || {}, reg = r.regime || {};
    const pend = [];
    let hero = '';
    if (a.ready && a.gap5_pp != null) {
      const good = a.gap5_pp > 0;
      const box = (cls, lab, x) => `<div class="ab-roi-box"><span class="ab-roi-box-l"><i class="${cls}" aria-hidden="true"></i>${lab}</span>
        <b class="${dirCls(x.avg5)}">${pct(x.avg5)}</b><em>승률 ${x.win5 == null ? '—' : x.win5 + '%'} · n=${x.n || 0}</em></div>`;
      hero = `<div class="ab-roi-hero">
        <div class="ab-roi-hero-h"><span class="ab-roi-hero-t">AI 승인 vs 기각 <small>5거래일 뒤 수익률</small></span></div>
        <div class="ab-roi-hero-m"><b class="ab-roi-gap ${gapCls(a.gap5_pp)}">${pp2(a.gap5_pp)}</b>
          <span class="ab-roi-tag ${good ? 'is-good' : 'is-bad'}">${good ? 'AI 선별 유효' : 'AI 선별 부진'}</span></div>
        <p class="ab-roi-why">${good ? '승인 종목이 기각 종목보다 더 많이 올랐어요' : '기각(거른) 종목이 승인 종목보다 오히려 더 올랐어요'}</p>
        <div class="ab-roi-split">${box('ab-dot-ai', 'AI 승인', ap)}${box('ab-dot-bs', 'AI 기각', rj)}</div>
        ${a.gap20_pp != null ? `<p class="ab-roi-20">20거래일 격차 <b class="${gapCls(a.gap20_pp)}">${pp2(a.gap20_pp)}</b></p>` : ''}</div>`;
    } else {
      pend.push(['AI 승인 vs 기각 (5거래일)', a.status || '표본 수집 중']);
    }
    if (a.gap20_pp == null) pend.push(['20거래일 격차', a.status20 || '표본 수집 중']);
    const rows = [];
    for (const x of reg.rows || []) {
      const lab = `국면별 · ${x.label}`;
      if (x.excess_pp != null) {
        rows.push(`<div class="ab-roi-row"><div class="ab-roi-row-l"><span>${esc(lab)}</span>
          <em>AI ${pct((x.ai || {}).avg)} (${(x.ai || {}).n || 0}건) vs 정량 ${pct((x.control || {}).avg)} (${(x.control || {}).n || 0}건)</em></div>
          <b class="${gapCls(x.excess_pp)}">${pp2(x.excess_pp)}</b></div>`);
      } else pend.push([lab, x.status || '표본 수집 중']);
    }
    if (r.gap_guard && !g.status && g.avoided_pct != null) {
      rows.push(`<div class="ab-roi-row"><div class="ab-roi-row-l"><span>시가 갭 가드</span>
        <em>보류 뒤 평균 ${pct(g.avg_after)} · 손실 회피 ${g.avoided}/${g.n}건 (${esc(g.basis || '5거래일 뒤')})</em></div>
        <b>${g.avoided_pct}%</b></div>`);
    } else if (r.gap_guard) pend.push(['시가 갭 가드', g.status || '표본 수집 중']);
    const fold = pend.length ? `<details class="ab-pending-fold"><summary>표본 수집 중인 지표 ${pend.length}개${CHEV}</summary>
      <ul>${pend.map(([k, st]) => `<li><span>${esc(k)}</span><em>${esc(st)}</em></li>`).join('')}</ul>
      <p class="ab-note">표본이 적으면 우연일 수 있어 기준(승인 · 기각 · 갭 가드 ${a.min_n || 5}건, 국면별 ${reg.min_n || 3}건) 전에는 접어 둡니다.</p></details>` : '';
    const none = !hero && !rows.length ? vrEmpty('아직 기준 표본을 채운 지표가 없어요. 장 마감 배치마다 하루 1번 집계됩니다.') : '';
    return `${hero}${none}${rows.length ? `<div class="ab-roi-rows">${rows.join('')}</div>` : ''}${fold}`;
  }
  // ── sa-v231 시안 A: 2차 지표 (B1 벤치마크 α · CI · B2 DSR · B4 MAE/MFE · B3 버린 신호 · B5 사전 등록 판정) ──
  let BM_BASIS = 'weighted', DSR_N = '10';
  const BM_BASIS_LAB = { weighted: '실제비중', kospi: 'KOSPI', spx_krw: '원화 S&P' };
  const BENCH_ORDER = ['aggressive_momentum', 'baseline_quant', 'regime_longshort', 'trend_long', 'intraday_scalp'];
  const AI_BOT_KEYS = ['aggressive_momentum', 'regime_longshort'];
  const BENCH_LAB = { aggressive_momentum: '공격형 모멘텀 (AI)', baseline_quant: '기준선 정량', regime_longshort: '섹터 롱숏 (AI)',
    trend_long: '중장기 주도주', intraday_scalp: '초단기 모멘텀' };
  const ciTxt = (ci) => ci && ci.length === 2 ? `[${pp2(ci[0])} ~ ${pp2(ci[1])}]` : '';
  const botDot = (k) => `<i class="${AI_BOT_KEYS.includes(k) ? 'ab-dot-ai' : 'ab-dot-bs'}" aria-hidden="true"></i>`;
  function pairedHtml(p) {
    if (!p) return '';
    const coll = p.status === 'collecting' || p.paired_diff_pct == null;
    const val = coll
      ? `<b class="ab-dr-v is-flat">수집 중 (${p.n || 0}/20거래일)</b>`
      : `<b class="ab-dr-v ${gapCls(p.paired_diff_pct)}">${pp2(p.paired_diff_pct)}</b>${p.paired_ci_95 ? `<em class="ab-dr-ci">95% CI ${ciTxt(p.paired_ci_95)}</em>` : ''}`;
    return `<div class="ab-dr" aria-label="AI 검증 순효과">
      <div class="ab-dr-l"><span>AI 검증 순효과</span><small>Δr = AI − 정량 · 공통 거래일 누적</small></div>
      <div class="ab-dr-r">${val}</div>
      ${!coll && p.wide_ci ? `<p class="ab-dr-note">${esc(p.note || '')}</p>` : ''}</div>`;
  }
  function benchHtml(bm, basis = BM_BASIS, dsrN = DSR_N) {
    if (!bm || !bm.bots) return '';
    if (!BM_BASIS_LAB[basis]) basis = 'weighted';
    if (!['5', '10', '20'].includes(String(dsrN))) dsrN = '10';
    const rows = BENCH_ORDER.filter((k) => bm.bots[k]).map((k) => [k, bm.bots[k]]);
    let mx = 1;
    rows.forEach(([, b]) => {
      const e = (b.excess || {})[basis], ci = (b.ci_95_by || {})[basis] || (basis === 'weighted' ? b.ci_95 : null);
      [e, ...(ci || [])].forEach((v) => { if (v != null && isFinite(v)) mx = Math.max(mx, Math.abs(v)); });
    });
    const X = (v) => Math.round((50 + Math.max(-1, Math.min(1, v / mx)) * 50) * 10) / 10;
    const lanes = rows.map(([k, b]) => {
      const e = (b.excess || {})[basis], bc = (b.bm_cum || {})[basis];
      const ci = (b.ci_95_by || {})[basis] || (basis === 'weighted' ? b.ci_95 : null);
      const coll = b.status === 'collecting' || e == null;
      const dsr = (b.dsr_prob || {})[dsrN];
      const name = esc(bname(b.label) || BENCH_LAB[k] || k);
      const track = coll
        ? `<div class="ab-ci-track is-empty"><span>${esc(b.note || '수집 중')}</span></div>`
        : `<div class="ab-ci-track" role="img" aria-label="${name} 초과수익 ${pp2(e)} ${ci ? '95% 신뢰구간 ' + ciTxt(ci) : ''}">
            <i class="ab-ci-zero"></i>${ci ? `<i class="ab-ci-bar" style="left:${X(ci[0])}%;width:${Math.max(0.6, X(ci[1]) - X(ci[0]))}%"></i>` : ''}
            <i class="ab-ci-pt ${gapCls(e)}" style="left:${X(e)}%"></i></div>`;
      const meta = coll ? '' : `<p class="ab-ci-meta">봇 ${pct(b.cum_ret_pct)} · ${ci ? `95% CI ${ciTxt(ci)} · ` : ''}Sharpe ${b.sharpe_ann == null ? '—' : Number(b.sharpe_ann).toFixed(2)}
        · DSR(N=${dsrN}) ${dsr == null ? '—' : Number(dsr).toFixed(1) + '%'}${b.dsr_note ? ' <span class="ab-ref">참고</span>' : ''}</p>`;
      return `<div class="ab-ci-row"><div class="ab-ci-top"><span class="ab-ci-nm">${botDot(k)}${name}</span>
          <span class="ab-ci-v">${coll ? '<b class="is-flat">—</b>' : `<b class="${gapCls(e)}">${pp2(e)}</b><em>벤치 ${pct(bc)}</em>`}</span></div>
        ${track}${meta}</div>`;
    }).join('');
    const pill = (attr, k, lab, cur) => `<button type="button" class="ab-pill" ${attr}="${k}" aria-pressed="${k === cur}">${lab}</button>`;
    const anyFull = rows.some(([, b]) => (b.n || 0) >= 60);
    return `<div class="ab-bench" id="abBench">
      <div class="ab-bench-h"><h3 class="ab-h3">벤치마크 초과수익(α) · 95% CI · 보정 Sharpe</h3>
        <span class="ab-muted">${esc(bm.start_date || '')} 동결 이후</span></div>
      <div class="ab-bench-ctl">
        <div class="ab-pills" role="group" aria-label="벤치마크 기준">${Object.keys(BM_BASIS_LAB).map((k) => pill('data-bmb', k, BM_BASIS_LAB[k], basis)).join('')}</div>
        <div class="ab-pills" role="group" aria-label="DSR 시도 횟수">${['5', '10', '20'].map((k) => pill('data-dsr', k, `N=${k}`, String(dsrN))).join('')}${anyFull ? '' : '<span class="ab-ref">참고</span>'}</div>
      </div>
      <div class="ab-ci-list">${lanes}</div>
      <p class="ab-note">${BM_BASIS_LAB[basis]} 기준 누적 초과수익(%p) · 막대 = 3일 블록 부트스트랩 1,000회 95% 신뢰구간 · 가운데 선 = 0.
        ${bm.weighted_is_approx ? '실제비중은 그날 보유 원가 비중으로 KOSPI · 원화 S&P 를 섞은 근사입니다. ' : ''}DSR 은 시도 N개 중 우연히 고른 전략일 확률을 뺀 Sharpe 유의 확률(60거래일 미만은 참고).</p>
    </div>`;
  }
  function wireBench(el) {
    if (!el || el.dataset.benchWired) return;
    el.dataset.benchWired = '1';
    el.addEventListener('click', (e) => {
      const b = e.target.closest('[data-bmb],[data-dsr]');
      if (!b || !el.contains(b)) return;
      if (b.dataset.bmb) BM_BASIS = b.dataset.bmb; else DSR_N = b.dataset.dsr;
      const box = $('#abBench', el);
      const bm = ((OV || {}).roi || {}).benchmark;
      if (box && bm) box.outerHTML = benchHtml(bm);
    });
  }
  const TRACK_LAB = { COLLECTING: ['표본 수집 중', 'is-col'], KEEP_TRACK: ['유지 트랙', 'is-keep'],
    REVIEW_TRACK: ['검토 구간', 'is-rev'], DROP_TRACK: ['폐기 검토', 'is-drop'] };
  function preregHtml(pr, paired) {
    if (!pr) return '';
    const [lab, cls] = TRACK_LAB[pr.verdict_track] || TRACK_LAB.COLLECTING;
    const need = pr.min_paired || 20, n = paired || 0;
    const prog = Math.max(0, Math.min(100, pr.paired_progress_pct != null ? pr.paired_progress_pct : n / need * 100));
    const p = pr.sign_test_p == null ? '—' : Number(pr.sign_test_p).toFixed(3);
    const ci = pr.net_saved_ci_95 ? ciTxt(pr.net_saved_ci_95) : '— (5쌍부터)';
    return `<div class="ab-prereg" aria-label="90일 사전 등록 판정">
      <div class="ab-prereg-top"><span class="ab-prereg-t">90일 사전 등록 판정</span><span class="ab-track ${cls}">${lab}</span></div>
      <p class="ab-prereg-d">경과 ${pr.elapsed_days ?? 0}일 · D-${pr.remaining_days ?? 0} <small>(${esc(pr.start_date || '')} ~ ${esc(pr.end_date || '')})</small></p>
      <div class="ab-prog" role="progressbar" aria-valuemin="0" aria-valuemax="${need}" aria-valuenow="${Math.min(n, need)}" aria-label="청산 짝 진행">
        <i style="width:${prog}%"></i></div>
      <p class="ab-prereg-n"><span>청산 짝 <b>${n}</b> / ${need}쌍</span><span>부호검정 p ${p} · 순절감 CI ${ci}</span></p>
      <p class="ab-prereg-c">${esc(pr.criteria_summary || '')}</p></div>`;
  }
  function maeHtml(m) {
    if (!m || !m.by_bot) return '';
    const keys = [...BENCH_ORDER, ...Object.keys(m.by_bot).filter((k) => !BENCH_ORDER.includes(k))].filter((k) => m.by_bot[k]);
    if (!keys.length) return `<p class="ab-muted">동결 이후 실제 체결 포지션이 쌓이면 표시돼요.</p>`;
    let mx = 1;
    keys.forEach((k) => { const b = m.by_bot[k]; [b.avg_mae_pct, b.avg_mfe_pct].forEach((v) => { if (v != null) mx = Math.max(mx, Math.abs(v)); }); });
    const w = (v) => v == null ? 0 : Math.round(Math.min(1, Math.abs(v) / mx) * 500) / 10;
    return keys.map((k) => {
      const b = m.by_bot[k];
      return `<div class="ab-mm-row"><div class="ab-mm-top"><span class="ab-ci-nm">${botDot(k)}${esc(bname(b.label) || BENCH_LAB[k] || k)}</span>
          <span class="ab-mm-n">${b.count || 0}건${b.avg_giveback_pct != null ? ` · 반납 <b>-${Math.abs(Number(b.avg_giveback_pct)).toFixed(1)}%p</b>` : ''}</span></div>
        <div class="ab-mm-bar" role="img" aria-label="MAE ${pct(b.avg_mae_pct, 1)} MFE ${pct(b.avg_mfe_pct, 1)}">
          <span class="ab-mm-l"><i style="width:${w(b.avg_mae_pct) * 2}%"></i></span><span class="ab-mm-r"><i style="width:${w(b.avg_mfe_pct) * 2}%"></i></span></div>
        <p class="ab-mm-v"><span class="down">MAE ${pct(b.avg_mae_pct, 1)}</span><span class="up">MFE ${pct(b.avg_mfe_pct, 1)}</span></p></div>`;
    }).join('') + `<p class="ab-note">${esc(m.basis || '진입 · 청산 당일 봉 제외')} · 반납폭 = 평균 MFE − 청산 수익률 (청산 건만)</p>`;
  }
  function droppedHtml(d, g) {
    if (!d) return '';
    const grp = (lab, x, sub) => `<div class="ab-roi-row"><div class="ab-roi-row-l"><span>${lab}</span>
      <em>${x.status ? esc(x.status) : `규칙 청산 평균 ${pct(x.avg_pnl_pct)} · 손실 회피 ${x.avoided_pct}%`} · 총 ${x.n || 0}건 (청산 ${x.closed || 0})${sub ? ' · ' + sub : ''}</em></div>
      <b class="${x.status ? 'is-flat' : dirCls(x.avg_pnl_pct)}">${x.status ? '—' : pct(x.avg_pnl_pct)}</b></div>`;
    const c = d.cancelled || {};
    const canc = `<div class="ab-roi-row"><div class="ab-roi-row-l"><span>미체결 취소 (CANCELLED)</span>
      <em>${c.status ? esc(c.status) : `5일 뒤 ${pct(c.avg5)} · 20일 뒤 ${c.avg20 == null ? '수집 중' : pct(c.avg20)} · 하락 ${c.avoided5_pct}%`} · ${c.n || 0}건</em></div>
      <b class="${c.status ? 'is-flat' : dirCls(c.avg5)}">${c.status ? '—' : pct(c.avg5)}</b></div>`;
    const gap = g ? `<div class="ab-roi-row"><div class="ab-roi-row-l"><span>시가 갭 보류 (SKIPPED_GAP)</span>
      <em>${g.status ? esc(g.status) : `보류 뒤 평균 ${pct(g.avg_after)} · 손실 회피 ${g.avoided}/${g.n}건`}</em></div>
      <b class="${g.status ? 'is-flat' : ''}">${g.status || g.avoided_pct == null ? '—' : g.avoided_pct + '%'}</b></div>` : '';
    return `<div class="ab-roi-rows">${grp('계좌 미체결 · 리스크 가드', d.skipped_risk || {})}${grp('계좌 미체결 · 현금 · 슬롯', d.skipped_slot || {})}${canc}${gap}</div>
      <p class="ab-note">${esc(d.basis || '')}</p>`;
  }
  function roiExtraHtml(r) {
    if (!r || (!r.mae_mfe && !r.dropped)) return '';
    const acc = (id, title, body) => `<details class="ab-acc" id="${id}"><summary><span>${title}</span>${CHEV}</summary><div class="ab-acc-b">${body}</div></details>`;
    return `<div class="ab-acc-wrap">${r.mae_mfe ? acc('abAccMae', '보유 중 사후 일봉 MAE · MFE · 반납폭 <small>(B4)</small>', maeHtml(r.mae_mfe)) : ''}
      ${r.dropped ? acc('abAccDrop', `버린 신호 사후 추적 <small>(B3 · 최근 ${r.dropped.days || 120}일)</small>`, droppedHtml(r.dropped, r.gap_guard)) : ''}</div>`;
  }
  function verifyReportHtml(ov, tab = VERIFY_TAB) {
    const c = ov.ai_comparison || ov.comparison, v = ov.veto_scorecard, r = ov.roi;
    if (!c && !v && !r) return '';
    const ap = ((r || {}).approval || {});
    const tabs = [
      ['compare', '봇 대결', c && c.ai ? (c.ai.trades || 0) : null,
        () => compareHtml(c) + (r && r.benchmark ? pairedHtml(r.benchmark.paired) + benchHtml(r.benchmark) : '')],
      ['veto', '기각 성적', v ? (v.paired_count || 0) : null, () => (v ? vetoHtml(v) : vrEmpty(VETO_EMPTY))],
      ['roi', 'ROI 실증', r ? ((ap.approved || {}).n || 0) + ((ap.rejected || {}).n || 0) : null, () => roiHtml(r) + roiExtraHtml(r)],
    ];
    const cur = VR_TABS.includes(tab) ? tab : 'compare';
    return `<div class="ab-vr-head"><h2 class="card-title" id="abCmpTitle">AI 실증 리포트</h2>
        <span class="ab-muted">${r && r.as_of ? esc(r.as_of) + ' 기준 · ' : ''}AI가 실제 도움이 되나?</span></div>
      <div class="ab-vtabs" role="tablist" aria-label="AI 실증 리포트">${tabs.map(([k, lab, n]) => `
        <button type="button" class="ab-vtab${k === cur ? ' active' : ''}" role="tab" id="abVt-${k}" data-vtab="${k}" aria-controls="abVp-${k}"
          aria-selected="${k === cur}" tabindex="${k === cur ? 0 : -1}">${lab}${n == null ? '' : ` <span class="ab-vtab-n">${n}건</span>`}</button>`).join('')}</div>
      ${tabs.map(([k, , , f]) => `<div class="ab-vpanel" role="tabpanel" id="abVp-${k}" aria-labelledby="abVt-${k}"${k === cur ? '' : ' hidden'}>${f()}</div>`).join('')}`;
  }
  function renderVerifyReport() {
    const el = $('#abCompare');
    if (!el) return;
    const html = verifyReportHtml(OV, VERIFY_TAB);
    if (!html) { el.classList.add('hidden'); return; }
    el.classList.remove('hidden');
    el.innerHTML = html;
    window.SAUi && SAUi.slideTabs($('.ab-vtabs', el));
    wireVeto(el);
    wireBench(el);
    const btns = Array.from(el.querySelectorAll('[data-vtab]'));
    const pick = (k, focus) => {
      VERIFY_TAB = k;
      btns.forEach((b) => {
        const on = b.dataset.vtab === k;
        b.classList.toggle('active', on);
        b.setAttribute('aria-selected', String(on));
        b.setAttribute('tabindex', on ? '0' : '-1');
        if (on && focus) b.focus();
      });
      el.querySelectorAll('.ab-vpanel').forEach((p) => { p.hidden = p.id !== `abVp-${k}`; });
    };
    btns.forEach((b, i) => {
      b.addEventListener('click', () => pick(b.dataset.vtab));
      b.addEventListener('keydown', (e) => {
        if (e.key !== 'ArrowRight' && e.key !== 'ArrowLeft') return;
        e.preventDefault();
        const n = btns[(i + (e.key === 'ArrowRight' ? 1 : btns.length - 1)) % btns.length];
        pick(n.dataset.vtab, true);
      });
    });
  }

  // ── PR 3: AI 기각(Veto) 짝 비교 성적표 (1안) — overview veto_scorecard 만 ──
  let VETO_OPEN = false;
  const VETO_EMPTY = 'v2.3 동결 이후 AI가 기각한 신호가 쌓이면 기준선 정량과 1:1 대조 결과가 표시됩니다.';
  const pp2 = (v) => v == null ? '—' : `${v > 0 ? '+' : ''}${Number(v).toFixed(2)}%p`;
  function vetoHtml(v) {
    if (!v) return '';
    const items = v.items || [];
    const n = v.paired_count || 0, act = v.active_count || 0;
    const head = `<div class="ab-veto-head"><h3 class="ab-h3" id="abVetoTitle">AI 기각(Veto) 짝 비교 성적표</h3>
      ${items.length ? `<button type="button" class="ab-veto-tg" aria-expanded="${VETO_OPEN}" aria-controls="abVetoTbl">종목별 대조 <span aria-hidden="true">${VETO_OPEN ? '▴' : '▾'}</span></button>` : ''}</div>`;
    if (!n && !act) {
      return `<div class="ab-veto" aria-labelledby="abVetoTitle">${head}${preregHtml(v.preregistered, n)}<p class="ab-veto-empty">${VETO_EMPTY}</p>${v.basis ? `<p class="ab-veto-basis">${esc(v.basis)}</p>` : ''}</div>`;
    }
    const kpi = (lab, big, sub, cls = '') => `<div class="ab-veto-kpi"><span>${lab}</span><b class="${cls}">${big}</b><em>${sub}</em></div>`;
    const kpis = kpi('기각 대조', `${n}건`, `진행 중 ${act}건`)
      + kpi('방어 적중률', v.hit_rate_pct == null ? '수집 중' : `${Number(v.hit_rate_pct).toFixed(1)}%`, `${v.avoided_loss_count || 0}/${n}건 회피`)
      + kpi('누적 순방어', n ? pp2(v.net_saved_pct) : '—', `평균 기준선 ${pct(v.avg_vetoed_base_pnl_pct)}`, n ? dirCls(v.net_saved_pct) : '');
    const rows = items.map((x) => {
      const on = x.status === 'ACTIVE';
      return `<tr><td class="ab-nowrap">${esc(mmdd(x.date))}</td>
        <td><a href="${stockHref(x.ticker)}" class="ab-veto-nm">${esc(x.name || x.ticker)}</a> <span class="ab-tk">${esc(x.ticker)}</span>
          <div class="ab-veto-why">${esc(x.veto_reason || 'AI 기각')}${x.model_used ? ` <small>· ${esc(x.model_used)}</small>` : ''}</div></td>
        <td class="num">${on ? '<span class="ab-badge ab-b-live">진행 중</span>' : `<span class="${dirCls(x.baseline_pnl_pct)}">${pct(x.baseline_pnl_pct)}</span>`}</td>
        <td class="num">${on ? '—' : `<b class="${dirCls(x.saved_pct)}">${pp2(x.saved_pct)}</b>`}</td></tr>`;
    }).join('');
    return `<div class="ab-veto" aria-labelledby="abVetoTitle">${head}${preregHtml(v.preregistered, n)}
      <div class="ab-veto-kpis">${kpis}</div>
      ${items.length ? `<div class="ab-veto-tbl" id="abVetoTbl" ${VETO_OPEN ? '' : 'hidden'}><div class="ab-scroll"><table class="ab-table ab-compact">
        <thead><tr><th>일자</th><th>AI 기각 종목 · 사유</th><th class="num">기준선 손익</th><th class="num">방어 효과</th></tr></thead>
        <tbody>${rows}</tbody></table></div></div>` : ''}
      ${v.basis ? `<p class="ab-veto-basis">${esc(v.basis)}</p>` : ''}</div>`;
  }
  function wireVeto(el) {
    const tg = $('.ab-veto-tg', el);
    if (!tg) return;
    tg.addEventListener('click', () => {
      VETO_OPEN = !VETO_OPEN;
      tg.setAttribute('aria-expanded', String(VETO_OPEN));
      tg.querySelector('span').textContent = VETO_OPEN ? '▴' : '▾';
      const t = $('#abVetoTbl', el); if (t) t.hidden = !VETO_OPEN;
    });
  }

  // ── Phase 4: 주간 손절 오답노트 (AI ROI 실증은 위 AI 실증 리포트 ROI 탭으로 통합) ──
  function renderPostmortem() {
    const p = OV.weekly_postmortem, el = $('#abPm');
    if (!el) return;
    el.hidden = false;
    if (!p) {
      el.innerHTML = `<div class="ab-cmp-head2"><h2 class="card-title" id="abPmTitle">주간 손절 오답노트</h2></div>
        <p class="ab-muted">매주 토요일 오전에 최근 30일 청산 거래를 돌아봅니다. 아직 만든 오답노트가 없어요.</p>`;
      return;
    }
    const weak = p.weak || [];
    el.innerHTML = `<div class="ab-cmp-head2"><h2 class="card-title" id="abPmTitle">주간 손절 오답노트</h2>
      <span class="ab-muted">${esc(p.week || '')} · ${esc((p.generated_at || '').slice(0, 10))} 생성</span></div>
      ${p.total ? `<p class="ab-pm-sum">최근 ${p.days}일 청산 <b>${p.total}건</b> · 승률 <b>${p.win_rate}%</b> · 평균 ${pct(p.avg_pnl)} · 손절 ${p.stop_losses}건</p>
      <h3 class="ab-h3">승률 하위 패턴 Top ${weak.length}</h3>
      <ol class="ab-pm-list">${weak.map((w) => `<li><span class="ab-pm-pat"><b>${esc(w.bot_label)}</b> · ${esc(w.tag)} · ${esc(w.rr)}</span>
        <span class="ab-pm-num"><b class="ab-pm-wr">승률 ${w.win_rate}%</b> · 평균 ${pct(w.avg_pnl)} · ${w.n}건${w.n < 2 ? ' <small>(표본 1건)</small>' : ''}</span></li>`).join('')}</ol>`
        : '<p class="ab-muted">최근 30일 동안 청산된 거래가 없어 돌아볼 패턴이 없습니다. (알림도 보내지 않았어요)</p>'}`;
  }

  // ── 차트 ──────────────────────────────────────────────────────────────
  let chart = null, lines = [];
  // 차트 시간(문자열 'YYYY-MM-DD' · 영업일 객체 · 초 단위 숫자) → 'YYYY-MM-DD'
  const dayStr = (t) => {
    if (typeof t === 'string') return t.slice(0, 10);
    if (t && t.year) return `${t.year}-${String(t.month).padStart(2, '0')}-${String(t.day).padStart(2, '0')}`;
    if (typeof t === 'number') return new Date(t * 1000).toISOString().slice(0, 10);
    return '';
  };
  const MOBILE = window.matchMedia('(max-width: 767px)');
  const onMobileChange = () => lines.forEach((l) => l.s.applyOptions({ lastValueVisible: !MOBILE.matches }));
  if (MOBILE.addEventListener) MOBILE.addEventListener('change', onMobileChange); else if (MOBILE.addListener) MOBILE.addListener(onMobileChange);
  async function loadChart(period) {
    document.querySelectorAll('.ab-period').forEach((b) => {
      const on = b.dataset.p === period;
      b.classList.toggle('active', on);
      b.setAttribute('aria-pressed', on ? 'true' : 'false');
    });
    const d = await (await fetch('/api/ai-bots/chart?period=' + period)).json();
    const wrap = $('#abChart');
    if (!chart) {
      chart = LightweightCharts.createChart(wrap, {
        autoSize: true,
        layout: { background: { color: 'transparent' }, textColor: '#8b949e', fontFamily: 'inherit' },
        grid: { vertLines: { visible: false }, horzLines: { color: 'rgba(240,246,252,0.06)' } },
        rightPriceScale: { borderVisible: false, entireTextOnly: true, scaleMargins: { top: 0.1, bottom: 0.14 } },   // 최저점 선 · 축 글자가 아래에서 잘리지 않게
        // X축: '20일' 대신 '11/20' (모의투자 자산 추이 차트와 같은 형식)
        timeScale: { borderVisible: false, tickMarkFormatter: (t) => { const s = dayStr(t); return s ? `${+s.slice(5, 7)}/${+s.slice(8, 10)}` : ''; } },
        crosshair: { mode: 0 },
        // 모바일 세로 스크롤을 가로채지 않게 고정 — 기간은 7D/30D/90D/전체 버튼 + fitContent() 로만 (드래그 · 핀치 · 휠 · 축 드래그 없음)
        handleScroll: false,
        handleScale: false,
        // 터치를 떼면 크로스헤어 해제 (enum 이 없는 버전이면 옵션 생략)
        ...(LightweightCharts.TrackingModeExitMode ? { trackingMode: { exitMode: LightweightCharts.TrackingModeExitMode.OnTouchEnd } } : {}),
        localization: { locale: 'ko-KR', timeFormatter: (t) => dayStr(t),
          priceFormatter: (v) => (v == null || !isFinite(v)) ? '' : `${v > 0 ? '+' : ''}${v.toFixed(2)}%` },
      });
      chart.subscribeCrosshairMove((p) => paintLegend(p));
      // 폭이 바뀌거나 숨어 있던 탭이 다시 보이면 전체 기간을 새 폭에 다시 펼친다. 자료를 받는 중에 탭을 옮기면
      // 차트가 폭 0 에서 만들어지므로, 만들 때의 폭 기준으로 시간축을 잠그면 선이 오른쪽 끝에 몰린다 (sa-v283)
      let fitW = 0;
      new ResizeObserver(() => {
        const w = wrap.clientWidth;
        if (w === fitW) return;
        fitW = w;
        if (w) requestAnimationFrame(() => chart.timeScale().fitContent());
      }).observe(wrap);
    }
    lines.forEach((l) => chart.removeSeries(l.s));
    lines = d.series.map((s) => {
      const ser = chart.addLineSeries({
        color: s.color, lineWidth: 2, lineStyle: s.kind === 'benchmark' ? 2 : 0,
        priceLineVisible: false, lastValueVisible: !MOBILE.matches,
        pointMarkersVisible: s.data.length <= 2,
      });
      ser.setData(s.data.map((p) => ({ time: p.date, value: p.return_pct })));
      return { s: ser, meta: s };
    });
    chart.timeScale().fitContent();
    paintLegend(null);
    const bench = d.series.filter((s) => s.kind === 'benchmark' && s.data.length).length;
    $('#abChartNote').innerHTML = d.points < 2
      ? `봇 계좌는 ${esc(d.start)}에 1억 원으로 시작했습니다. 장 마감 배치가 하루씩 쌓이면 봇 곡선이 이어집니다.${bench ? ' 점선은 같은 기간 KOSPI·S&P 500입니다.' : ''}`
      : `${esc(d.start)} 기준 0%. 실선은 봇, 점선은 지수입니다. 봇 자산은 원화 기준(미국 종목은 환율 반영)입니다.`;
    renderTable(d);
  }

  function paintLegend(param) {
    $('#abLegend').innerHTML = lines.map(({ s, meta }) => {
      let v = null;
      if (param && param.seriesData && param.seriesData.get(s)) v = param.seriesData.get(s).value;
      else if (meta.data.length) v = meta.data[meta.data.length - 1].return_pct;
      // 색은 --c 로 넘긴다: 점선(지수)은 border 로 그리므로 background 만 주면 회색(currentColor)이 됐다
      return `<span class="ab-leg"><i style="--c:${esc(meta.color)}" class="${meta.kind === 'benchmark' ? 'dash' : ''}"></i>${esc(bname(meta.name))} <b>${v == null ? '—' : pct(v)}</b></span>`;
    }).join('');
  }

  function renderTable(d) {
    let det = $('#abTable');
    if (!det) {
      det = document.createElement('details');
      det.id = 'abTable';
      det.className = 'ab-table-view';
      $('#abChartNote').after(det);
    }
    det.innerHTML = `<summary>표로 보기</summary><div class="ab-scroll"><table class="ab-table ab-compact"><thead><tr><th>구분</th><th>시작일</th><th>마지막 날짜</th><th class="num">수익률</th></tr></thead><tbody>
      ${d.series.map((s) => { const a = s.data[0], z = s.data[s.data.length - 1]; return `<tr><td>${esc(bname(s.name))}</td><td>${a ? esc(a.date) : '—'}</td><td>${z ? esc(z.date) : '—'}</td><td class="num ${dirCls(z && z.return_pct)}">${z ? pct(z.return_pct) : '—'}</td></tr>`; }).join('')}
    </tbody></table></div>`;
  }

  // ── 봇 상세 ───────────────────────────────────────────────────────────
  // 초단기 모멘텀 종목은 5분봉 + VWAP · ORB 오버레이가 켜진 종목 상세로 바로 연결
  const SCALP_Q = '?chart=5m&overlay=scalp';
  const stockHref = (t, scalp) => `/stock/${encodeURIComponent(t)}${scalp ? SCALP_Q : ''}`;
  const logoId = (t, n, extra = '', below = '', href = '', sub = '') => `<div class="lg-id">${window.renderStockLogo ? renderStockLogo(t, n, 'sm') : ''}<div class="lg-id-text">`
    + `<a href="${href || stockHref(t)}" title="${esc(n || t)}">${esc(n || t)}</a><span class="ab-tk">${esc(t)}${extra}</span>${sub ? `<span class="ab-tk">${sub}</span>` : ''}${below ? `<span class="ab-sc-bdg">${below}</span>` : ''}</div></div>`;
  const sortSel = (id, opts) => `<label class="ab-sort"><span class="sr-only">정렬</span><select id="${id}">${opts.map(([v, l]) => `<option value="${v}">${l}</option>`).join('')}</select></label>`;
  let CUR = null;                                   // 지금 열린 봇 key (빠른 전환 시 늦게 온 응답 무시)
  let SHOW_GAP = false;                             // '신호 사후 검증' 보류 포함 토글 (기본 OFF, 봇을 바꿔도 유지)

  function markSelected(key) {
    document.querySelectorAll('.ab-card').forEach((c) => { const on = c.dataset.key === key; c.classList.toggle('selected', on); c.setAttribute('aria-pressed', on ? 'true' : 'false'); });
    document.querySelectorAll('.ab-chipbtn').forEach((c) => { const on = c.dataset.key === key; c.classList.toggle('active', on); c.setAttribute('aria-pressed', on ? 'true' : 'false'); });
  }

  // ── 모바일(≤767px) 세 탭 공통 2줄 리스트 카드: [로고 · 이름/티커 · 오른쪽 핵심 수치] / [보조 정보 · 액션] ──
  // 시안 A (2026-12-06): PC 표와 같은 리듬의 2줄 행 — 1줄 [24px 로고 · 종목명 · 꼬리(일수/배지)] | 수치, 2줄(31px 들여쓰기) 보조 정보 | 액션
  const mItem = (t, n, tail, right, meta, act, extra = '', href = '') => `<div class="ab-mrow">
      <div class="ab-mr1">${window.renderStockLogo ? renderStockLogo(t, n, 'sm') : ''}
        <div class="ab-mr-name"><a href="${href || stockHref(t)}" title="${esc(n || t)} · ${esc(t)}">${esc(n || t)}</a>${tail ? `<span class="ab-mr-tail">${tail}</span>` : ''}</div>
        <div class="ab-mr-val">${right}</div></div>
      <div class="ab-mr2"><div class="ab-mr-meta">${meta}</div>${act ? `<div class="ab-mr-act">${act}</div>` : ''}</div>${extra}</div>`;
  const nw = (h) => `<span class="ab-nw">${h}</span>`;   // 2줄 보조 정보: 조각 단위로만 줄바꿈
  const mHead = (l, r, tip = '') => `<div class="ab-mtbl-hd" aria-hidden="true"><span>${l}</span><span${tip ? ` title="${tip}"` : ''}>${r}</span></div>`;
  // Phase 3: 공격형 장중 돌파 진입 표시 (번개 SVG 아이콘 + 텍스트 배지)
  const ibBadge = (x) => (x && x.entry_source === 'intraday_breakout'
    ? (x.entry_mode === 'intraday_pullback'
      ? ' <span class="ab-ib" title="과열 뒤 고점에서 눌렸다가 다시 오를 때 35% 비중 · 타이트 손절로 진입"><svg class="ui-ic" viewBox="0 0 16 16" width="11" height="11" aria-hidden="true" focusable="false"><path d="M9 1.5 3.5 9h4l-1 5.5L12.5 7h-4z" fill="currentColor"/></svg>눌림 재돌파</span>'
      : ' <span class="ab-ib" title="장중 돌파로 분할 진입 (기본 50% · 당일 +8% 초과는 35%)"><svg class="ui-ic" viewBox="0 0 16 16" width="11" height="11" aria-hidden="true" focusable="false"><path d="M9 1.5 3.5 9h4l-1 5.5L12.5 7h-4z" fill="currentColor"/></svg>장중 돌파</span>') : '');
  const pnl2 = (p, v) => `<b class="${dirCls(p)}">${pct(p)}</b><span class="ab-pnl2 ${dirCls(v)}">${won(v)}</span>`;   // 수익률 + 손익 금액 2줄
  // sa-v212: 트랙 · 장중 돌파 배지는 가격 줄 위 별도 줄 (모바일 좁은 폭에서 배지 · 가격이 섞여 줄바꿈되지 않게)
  const posBadges = (p) => {
    const h = `${p.scalp ? scBadges(p.scalp).trim() : ''}${ibBadge(p) ? ' ' + ibBadge(p).trim() : ''}${legBadge(p) ? ' ' + legBadge(p) : ''}`.trim();
    return h ? `<div class="ab-mi-badges">${h}</div>` : '';
  };
  const posRight = (p) => {
    const rp = p.unrealized_pnl_pct ?? p.return_pct;
    return `<b class="ab-mval">${krwExact(p.value_krw)}</b><span class="ab-pnl2 ${dirCls(p.unrealized_pnl_krw)}">${won(p.unrealized_pnl_krw)} <em>(${pct(rp)})</em></span>`;
  };
  // sa-v215 시안 1: 보유 포지션 전용 행 — 종목명 · 평가금 상단 기준선 일치, 가격 · 보유일을 이름 바로 아래(손익 줄과 나란히)
  const posItems = (list, b) => list.map((p) => {
    const dayTxt = p.scalp ? scElapsed(p.scalp) : `${p.holding_days ?? 0}일`;
    const href = p.scalp ? stockHref(p.ticker, true) : stockHref(p.ticker);
    return `<div class="ab-mrow ab-pos-mrow">
      <div class="ab-mr1 ab-pm-top">${window.renderStockLogo ? renderStockLogo(p.ticker, p.name, 'sm') : ''}
        <div class="ab-pm-mid">
          <div class="ab-pm-name"><a href="${href}" title="${esc(p.name || p.ticker)} · ${esc(p.ticker)}">${esc(p.name || p.ticker)}</a></div>
          <div class="ab-mpx">${px(p.entry_price, p.currency)} → ${px(p.current_price, p.currency)} <span class="ab-pm-day">· ${esc(dayTxt)}</span></div>
          ${posBadges(p)}
        </div>
        <div class="ab-mr-val">${posRight(p)}</div></div>
      <div class="ab-mr2 ab-pm-bot"><div class="ab-mcond">${esc(posVal(p, b))}</div><div class="ab-mr-act">${followLink(p.ticker, p.target_price, p.stop_price, p.currency, b.name, p.name, true)}</div></div></div>`;
  }).join('');
  // 미국 23시간 2단계: 체결 대기(PENDING) 미국 신호의 야간 · 프리마켓 예상 갭 프리뷰 1줄 (읽기 전용 — 실제 체결은 정규장 시가)
  const GP_SES = { overnight: '야간장', premarket: '프리마켓' };
  const GP_WHY = { gap_guard: '정규장 시가까지 유지 시 갭 과열 보류 가능', low_rr: '정규장 시가까지 유지 시 손익비 미달로 취소 가능',
    below_stop: '정규장 시가까지 유지 시 손절가 이하로 취소 가능' };
  const gapPrev = (x) => {
    const g = x && x.status === 'PENDING' ? x.gap_preview : null;
    if (!g) return '';
    const ses = GP_SES[g.session] || '시간외';
    const gp = `${g.gap_pct > 0 ? '+' : ''}${Number(g.gap_pct).toFixed(2)}%`;
    const tip = `신호 종가 ${px(g.base, 'USD')} 대비 · 실제 체결은 다음 정규장 시가 기준${g.reason ? ' · ' + g.reason : ''}`;
    if (g.risk_flag === 'ok') {
      return `<div class="ab-gap-prev" title="${esc(tip)}">${ses} ${px(g.ext_price, 'USD')} (${gp})${g.est_rr != null ? ` · 예상 손익비 ${Number(g.est_rr).toFixed(2)}x` : ''} · ${esc(g.label)}</div>`;
    }
    return `<div class="ab-gap-prev warn" title="${esc(tip)}"><span class="ab-gp-badge">갭 취소 경계</span>`
      + `<span class="ab-gp-text">${ses} ${gp} — ${esc(GP_WHY[g.risk_flag] || g.label)}</span></div>`;
  };
  // sa-v216 시안 1: 계좌 미체결(BotPosition SKIPPED) 신호 — 실제 손실과 구분 (주 배지 · 사유 · 톤다운 '신호 추적' 수익률)
  const isUnfilled = (x) => Boolean(x && x.account && x.account.status === 'SKIPPED');
  const skipReasonTxt = (x) => {
    const r = String((x.account && x.account.skip_reason) || '').replace(/^\s*\[리스크\]\s*/, '').trim();
    return r || '계좌 리스크 가드 미체결';
  };
  const stLabel = (st) => (STATUS[st] || [st])[0];
  const unfilledBadge = '<span class="ab-badge ab-b-unfilled">계좌 미체결</span>';
  const mutedPnl = (p) => p == null ? '—'
    : `<div class="ab-pnl-lbl">신호 추적</div><b class="ab-pnl-muted ${dirCls(p)}">${pct(p)}</b>`;
  const sigItems = (list, b) => list.map((x) => {
    const cur = x.market === 'KR' ? 'KRW' : 'USD';
    if (isUnfilled(x)) {
      const row = mItem(x.ticker, x.name, unfilledBadge, mutedPnl(x.pnl_pct),
        `${esc(mmdd(x.signal_date))} · ${nw(`${px(x.fill_price || x.entry_price, cur)} → ${x.exit_price ? px(x.exit_price, cur) : '—'}`)}`
          + ` · ${nw(`신호 ${esc(stLabel(x.status))}`)}${ibBadge(x)}${scBadges(x.scalp, true)}`
          + `<div class="ab-sig-reason">사유: ${esc(skipReasonTxt(x))}</div>`,
        whyBtn(x), gapPrev(x));
      return row.replace('<div class="ab-mrow">', '<div class="ab-mrow is-unfilled">');
    }
    return mItem(x.ticker, x.name, x.status_reason ? reasonBadge(x) : badge(x.status, x.pnl_pct),
      `<b class="${dirCls(x.pnl_pct)}">${pct(x.pnl_pct)}</b>`,
      `${esc(mmdd(x.signal_date))} · ${nw(`${px(x.fill_price || x.entry_price, cur)} → ${x.exit_price ? px(x.exit_price, cur) : '—'}`)}`
        + `${ibBadge(x)}${scBadges(x.scalp, true)}`,
      whyBtn(x) + (x.status === 'ACTIVE' && x.side !== 'SELL' ? followLink(x.ticker, x.target_price, x.stop_price, cur, b.name, x.name, true) : ''),
      gapPrev(x));
  }).join('');
  const whyBtn = (x) => `<button type="button" class="ab-why" data-id="${x.id}" title="${x.has_ai ? 'AI 검증 근거' : '정량 근거'}${x.confidence != null ? ` · 신뢰도 ${x.confidence}` : ''}">근거${x.confidence != null ? ` <b>${esc(x.confidence)}</b>` : ''}</button>`;

  // 모바일 리스트: 내부 스크롤 없이(페이지 단일 스크롤) 5개만 보이고 '더보기 (N건 남음) ▾' ↔ '접기 ▴'
  // total = 전체 건수(매매 이력은 서버 전체 건수). open = 펼친 상태로 그릴지(매매 이력 서버 더보기 뒤에만 유지)
  const M_LIMIT = 5;
  function mMore(list, total, open) {
    if (!list) return;
    const n = list.querySelectorAll('.ab-mrow').length;
    total = Math.max(total ?? n, n);
    let btn = list.nextElementSibling;
    if (!btn || !btn.classList.contains('ab-mmore')) btn = null;
    const cut = total > M_LIMIT;
    list.classList.toggle('m-cut', cut);
    list.classList.toggle('m-all', cut && !!open);
    if (!cut) { if (btn) btn.remove(); return; }
    if (!btn) {
      btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'ab-mmore';
      list.after(btn);
      btn.addEventListener('click', () => {
        const o = !list.classList.contains('m-all');
        list.classList.toggle('m-all', o);
        if (list.onMore) list.onMore(o);
        if (list._mPaint) list._mPaint();
        if (!o) list.closest('.ab-panel').scrollIntoView({ block: 'nearest' });
      });
    }
    const paint = () => {
      const o = list.classList.contains('m-all');
      btn.textContent = o ? '접기 ▴' : `더보기 (${total - M_LIMIT}건 남음) ▾`;
      btn.setAttribute('aria-expanded', o ? 'true' : 'false');
    };
    paint();
    list._mPaint = paint;
  }
  const mReset = (root) => root.querySelectorAll('.ab-mlist.m-all').forEach((l) => { l.classList.remove('m-all'); if (l.onMore) l.onMore(false); if (l._mPaint) l._mPaint(); });

  function posRows(list, b, totalKrw) {
    return list.map((p) => {
      const wt = totalKrw > 0 && p.value_krw != null ? (p.value_krw / totalKrw * 100).toFixed(1) + '%' : '—';
      return `<tr>
      <td>${logoId(p.ticker, p.name, ` · ${p.quantity}주${ibBadge(p)}`, (scBadges(p.scalp).trim() + legBadge(p)).trim(), p.scalp ? stockHref(p.ticker, true) : '')}</td>
      <td class="num ab-valcell"><b>${krwExact(p.value_krw)}</b><div class="ab-muted">${wt}</div></td>
      <td class="num">${px(p.entry_price, p.currency)}<div class="ab-muted">현재 ${px(p.current_price, p.currency)}</div></td>
      <td class="num ab-pnlcell">${pnl2(p.unrealized_pnl_pct ?? p.return_pct, p.unrealized_pnl_krw)}</td>
      ${ROT_KINDS.has(b.kind)
        ? `<td class="num">${p.role === 'core' ? '—' : p.rs_rank == null ? '순위 밖' : `${p.rs_rank}위`}<div class="ab-muted">${esc(roleLab(p.role))}</div></td>`
        : b.kind === 'b4'
        ? `<td class="num">${b3Main(p)}<div class="ab-muted">${b3Sub(p)}</div></td>`
        : b.kind === 'regime_ls'
        ? `<td class="num">${lsMain(p)}<div class="ab-muted">${lsSub(p)}</div></td>`
        : b.kind === 'trend'
        ? `<td class="num">${pct(p.to_low20_pct)}<div class="ab-muted">${px(p.low20, p.currency)}</div></td>`
        : `<td class="num">${pct(p.to_target_pct)}<div class="ab-muted">${px(p.target_price, p.currency)}</div></td>`}
      <td class="num">${pct(p.to_stop_pct)}<div class="ab-muted">${px(p.stop_price, p.currency)}</div></td>
      <td class="num">${p.scalp ? scElapsedPc(p.scalp) : `${p.holding_days ?? 0}일`}</td>
      <td>${followLink(p.ticker, p.target_price, p.stop_price, p.currency, b.name, p.name)}</td></tr>`;
    }).join('');
  }

  const mmdd = (d) => { const m = /^\d{4}-(\d{2})-(\d{2})/.exec(d || ''); return m ? `${m[1]}.${m[2]}` : (d || '—'); };
  // 사유가 있는 결과(주로 '취소')는 배지 1줄 + ⓘ: 마우스를 올리면 사유 전체(title), 누르면 근거 모달(맨 위에 사유)
  const reasonBadge = (x) => {
    const [label, cls] = stInfo(x);
    const c = PNL_COLOR.has(x.status) ? ((x.pnl_pct || 0) >= 0 ? 'win' : 'loss') : cls;
    return `<button type="button" class="ab-badge ab-b-${c} ab-badge-info" data-id="${x.id}" title="${esc(x.status_reason)}"
      aria-label="${esc(label)} 사유: ${esc(x.status_reason)}">${esc(label)} <span aria-hidden="true">ⓘ</span></button>`;
  };

  function sigRows(list, b) {
    return list.map((x) => {
      const cur = x.market === 'KR' ? 'KRW' : 'USD';
      const un = isUnfilled(x);
      return `<tr${un ? ' class="ab-sig-unfilled"' : ''}>
      <td class="ab-nowrap"><span title="${esc(x.signal_date)}">${esc(mmdd(x.signal_date))}</span></td>
      <td>${logoId(x.ticker, x.name, ibBadge(x), scBadges(x.scalp, true).trim())}${un ? `<div class="ab-sig-reason">${esc(skipReasonTxt(x))}</div>` : ''}</td>
      <td class="ab-nowrap">${un ? `${unfilledBadge}<div class="ab-muted">신호 ${esc(stLabel(x.status))}</div>` : (x.status_reason ? reasonBadge(x) : badge(x.status, x.pnl_pct))}</td>
      <td class="num">${px(x.fill_price || x.entry_price, cur)}<div class="ab-muted">→ ${x.exit_price ? px(x.exit_price, cur) : '—'}</div></td>
      ${un ? `<td class="num">${x.pnl_pct != null ? `<div class="ab-pnl-lbl">신호 추적</div><span class="ab-pnl-muted ${dirCls(x.pnl_pct)}">${pct(x.pnl_pct)}</span>` : '—'}</td>`
    : `<td class="num ${dirCls(x.pnl_pct)}">${pct(x.pnl_pct)}</td>`}
      <td class="ab-acts-td"><div class="signal-actions">${whyBtn(x)}
        ${x.status === 'ACTIVE' && x.side !== 'SELL' ? followLink(x.ticker, x.target_price, x.stop_price, cur, b.name, x.name, true) : ''}</div></td></tr>`
        + (gapPrev(x) ? `<tr class="ab-gp-tr"><td colspan="6">${gapPrev(x)}</td></tr>` : '');
    }).join('');
  }

  // ── 초단기 모멘텀 (A5+A1): 실시간 상태 바 · 접이식 감시 레이더 · 트랙/트레일링 배지 · 트랙별 사후 검증 스트립 ──
  let SCALP = null, RADAR_OPEN = false, SCALP_TIMER = null;
  let SC_MKT = null;                                 // 상태 바 한국 | 미국 선택 (null = 서버 대표 시장, 바꾸면 이 페이지 동안 유지)
  const SC_TRACKS = [
    ['A1 오전 갭 15분 ORB', '정규장 개장 15분 ~ 3시간 · 갭 +3% 이상 · 개장 15분 고가 돌파'],
    ['A5 오후 HOD 재돌파', '개장 3시간 이후 · 종가 20일선 위 · 30분 이상 지난 당일 고가(HOD) 재돌파'],
  ];
  const scalpRules = () => `<div class="ab-sc-rules"><span>진입 2트랙</span><ol>${SC_TRACKS.map(([n, d]) => `<li><b>${n}</b> ${d}</li>`).join('')}</ol></div>
    <div><span>청산</span>손절 -3% · +3% 이후 고점 대비 -3% 트레일링 · 최대 5거래일 보유 + 트레일링 (오버나잇 허용 · 5일째 마감 10분 전 정리)</div>
    <div><span>한도</span>시장별 4×12.5% 슬롯 (한국 · 미국 각 최대 4종목 · 종목당 12.5%) · 누적 MDD -15% 킬 스위치 · 같은 종목 60분 쿨다운</div>`;
  const SC_SES = { regular: 'live', premarket: 'ext', overnight: 'ext', afterhours: 'ext', closed: 'off' };
  const SC_MKTS = [['KR', '한국'], ['US', '미국']];
  const MK_COLOR = { KR: '#38bdf8', US: '#a78bfa' };
  // sa-v211 상세 패널 공통 상태 스트립: 왼쪽 시장별 슬롯 칩(보유/상한 + 대기) · 오른쪽 봇별 핵심 규칙
  const US_LABELS = {
    aggressive_momentum: { KR: '단기RS', US: 'B4돌파' }, baseline_quant: { KR: '단기RS', US: 'B4돌파' },
    trend_long: { KR: '중장기 RS', US: '중장기 RS' },
  };
  const US_META = {
    aggressive_momentum: '종목당 10% · AI Veto · 120일선', baseline_quant: '종목당 10% · AI 미적용 · 120일선',
    trend_long: '종목당 17% · 120일선 · 손절 없음',
  };
  function scalpRadar(ss) {
    const w = ss.watchlist || [];
    return `<div class="ab-radar" id="abRadar" ${RADAR_OPEN && w.length ? '' : 'hidden'}>${w.map((x) => {
        const cur = ss.market === 'KR' ? 'KRW' : 'USD';
        return `<a class="ab-rd" href="${stockHref(x.ticker, true)}" title="${esc((x.why ? x.why + ' · ' : '') + '5분봉 VWAP · ORB 차트로 보기')}">
          <div class="ab-rd-1">${window.renderStockLogo ? renderStockLogo(x.ticker, x.name, 'sm') : ''}<span class="ab-rd-name" title="${esc(x.name || x.ticker)}">${esc(x.name || x.ticker)}</span>
            <b class="${dirCls(x.change_pct)}">${pct(x.change_pct)}</b></div>
          <div class="ab-rd-2"><span class="ab-sc-track">${esc(x.track_label || '—')}</span><span>점수 <b>${x.score != null ? Math.round(x.score) : '—'}</b></span>
            <span>RVOL ${x.rvol5 != null ? Number(x.rvol5).toFixed(1) + '배' : (x.vol_ratio != null ? Number(x.vol_ratio).toFixed(1) + '배' : '—')}</span>
            ${x.catalyst ? `<span class="ab-sc-cat">${esc(x.catalyst)}</span>` : (x.theme ? `<span class="ab-sc-cat">${esc(x.theme)}</span>` : '')}</div>
          ${x.near ? `<div class="ab-rd-3">${esc(x.near)}</div>` : ''}</a>`;
      }).join('')}</div>`;
  }
  // 손익비: 상단 카드와 같은 OV stats 우선 (repaintScalp 때도 SCALP 로 다시 계산)
  const payoffTxt = (b) => {
    const ov = (OV && OV.bots.find((x) => x.key === b.key)) || {};
    const s = ov.stats || b.stats || {};
    return `<span title="평균 수익 ÷ 평균 손실">손익비 <b>${s.payoff == null ? '—' : Number(s.payoff).toFixed(2)}</b></span>`;
  };
  function scalpStatusStrip(ss0, pf = '') {
    if (!ss0) return '<p class="ab-muted">초단기 상태를 불러오지 못했습니다.</p>';
    const all = ss0.markets || {};
    const sel = SC_MKT && all[SC_MKT] ? SC_MKT : ss0.market;
    const ss = all[sel] ? { ...all[sel], market: sel } : ss0;      // 예전 응답(markets 없음)이면 최상위 그대로
    const w = ss.watchlist || [];
    const mdd = ss.mdd_pct;
    const mk = Object.keys(all).length ? SC_MKTS.map(([m]) => m) : [ss.market];
    const chips = mk.map((m) => {
      const x = m === sel ? ss : all[m];
      const lab = SC_MKTS.find((y) => y[0] === m)[1];
      if (!x) return `<button type="button" class="ab-us-chip is-btn" data-scm="${m}" aria-pressed="false" disabled style="--mc:${MK_COLOR[m]}"><span class="ab-us-chip-l"><i class="ab-us-dot off" aria-hidden="true"></i>${m} · 상태 없음</span></button>`;
      const cls = SC_SES[x.session] || 'off';
      return `<button type="button" class="ab-us-chip is-btn" data-scm="${m}" aria-pressed="${m === sel}" style="--mc:${MK_COLOR[m]}"
        title="${esc(`${lab} · ${x.session_label || ''} · 동시 보유 최대 ${x.max_positions ?? 4}종목 · 종목당 ${x.slot_weight_pct ?? 12.5}%`)}">
        <span class="ab-us-chip-l"><i class="ab-us-dot ${cls}" aria-hidden="true"></i>${m} <em>${esc(x.session_label || '—')}</em></span><span class="ab-us-chip-r"><b>${x.open_positions ?? 0}/${x.max_positions ?? 4}</b></span></button>`;
    }).join('');
    return `<div class="ab-ustrip" role="status" aria-live="polite">
        <div class="ab-us-slots" role="group" aria-label="초단기 시장 선택">${chips}</div>
        <div class="ab-us-meta">
          <span class="ab-us-rule">${pf ? pf + ' · ' : ''}누적 MDD <b class="${dirCls(mdd)}">${mdd == null ? '—' : `${Number(mdd).toFixed(1)}%`}</b> / ${ss.kill_switch_pct ?? -15}% · 최대 ${ss.max_hold_days ?? 5}거래일</span>
          ${ss.kill_switch_active ? '<span class="ab-sc-kill">킬 스위치 · 신규 중단</span>' : ''}
          <button type="button" class="ab-sc-radar-btn" id="abRadarBtn" aria-expanded="${RADAR_OPEN}" aria-controls="abRadar" ${w.length ? '' : 'disabled'}>
            감시 중 <b>${w.length}</b>종목 ${RADAR_OPEN ? '접기' : '보기'}
            <svg viewBox="0 0 12 12" width="11" height="11" aria-hidden="true"><path d="M3 4.5l3 3 3-3" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg></button>
        </div>
      </div>${scalpRadar(ss)}`;
  }
  function botStatusStrip(b) {
    if (b.kind === 'scalp') return scalpStatusStrip(b.scalp_status, payoffTxt(b));
    const ac = b.active_by_market || {}, pe = b.pending_by_market || {}, mx = b.market_max_positions || {};
    const ls = b.kind === 'regime_ls';
    const labs = ls ? { KR: lsStatus('KR').regime || '대기', US: lsStatus('US').regime || '대기' } : (US_LABELS[b.key] || { KR: '', US: '' });
    const chip = (m) => {
      const n = ac[m] || 0, p = pe[m] || 0, cap = mx[m] ?? '—';
      return `<span class="ab-us-chip" style="--mc:${MK_COLOR[m]}" title="${m} 보유 ${n} / 상한 ${cap}${p ? ` · 체결 대기 ${p}` : ''}">
        <span class="ab-us-chip-l"><i class="ab-us-dot" aria-hidden="true"></i>${m}${labs[m] ? ` <em>${esc(labs[m])}</em>` : ''}</span><span class="ab-us-chip-r"><b>${n}/${cap}</b>${p ? `<span class="ab-us-pend">(+대기 ${p})</span>` : ''}</span></span>`;
    };
    return `<div class="ab-ustrip" aria-label="시장별 슬롯 · 핵심 규칙">
      <div class="ab-us-slots">${chip('KR')}${chip('US')}</div>
      <div class="ab-us-meta"><span class="ab-us-rule">${payoffTxt(b)} · ${ls
        ? `스퀴즈 KR <b>${sqMult(lsStatus('KR'))}</b> · US <b>${sqMult(lsStatus('US'))}</b> · 인버스 손절 -4~-8% / 최대 15일`
        : esc(US_META[b.key] || '')}</span>${ls ? '<button type="button" class="ab-sq-btn" data-sq="1" aria-haspopup="dialog">심사 근거</button>' : ''}</div>
    </div>`;
  }
  function wireScalp(box) {
    if (!box) return;
    const btn = $('#abRadarBtn', box);
    if (btn) btn.addEventListener('click', () => { RADAR_OPEN = !RADAR_OPEN; repaintScalp(SCALP && SCALP.scalp_status); });
    box.querySelectorAll('[data-scm]').forEach((b) => b.addEventListener('click', () => {
      if (b.getAttribute('aria-pressed') === 'true') return;
      SC_MKT = b.dataset.scm;
      repaintScalp(SCALP && SCALP.scalp_status);
      const nb = $(`#abStatusStrip [data-scm="${SC_MKT}"]`);
      if (nb) nb.focus();
    }));
  }
  function bindScalp(el) {
    wireScalp($('#abStatusStrip', el) || el);
    clearInterval(SCALP_TIMER);
    SCALP_TIMER = setInterval(async () => {                // 1분마다 상태 바 · 레이더만 새로 (표는 그대로)
      if (!SCALP || CUR !== SCALP.key || document.hidden) return;
      try {
        const r = await fetch('/api/ai-bots/' + encodeURIComponent(SCALP.key));
        if (!r.ok) return;
        const d = await r.json();
        if (CUR !== d.key) return;
        SCALP.scalp_status = d.scalp_status;
        repaintScalp(d.scalp_status);
      } catch (e) { /* 다음 회차에 다시 */ }
    }, 60000);
  }
  function repaintScalp(ss) {
    const box = $('#abStatusStrip');
    if (!box) return;
    box.innerHTML = botStatusStrip({ ...(SCALP || {}), kind: 'scalp', scalp_status: ss });
    wireScalp(box);
  }
  const winTxt = (x) => x && x.count ? `${x.win_rate != null ? Number(x.win_rate).toFixed(0) + '%' : '—'}` : '—';
  function scalpStrip(ss) {
    const ts = (ss && ss.track_stats) || {}, tr = ts.tracks || {};
    const cell = (k, x) => `<div class="ab-sc-cell"><span>${k}</span><b>${winTxt(x)}</b><em>${x && x.count ? `${x.count}건 · 누적 ${pct(x.cum_return_pct)}` : '거래 없음'}</em></div>`;
    const n = ts.closed || 0;
    return `<div class="ab-sc-strip" aria-label="트랙별 승률 · 보유 · 청산">
      ${cell('A1 오전 ORB 승률', tr.A1_GAP_ORB)}${cell('A5 오후 HOD 승률', tr.A5_HOD_REBREAK)}
      <div class="ab-sc-cell"><span>평균 보유일</span><b>${n && ts.avg_hold_days != null ? `${Number(ts.avg_hold_days).toFixed(1)}일` : '—'}</b><em>${n ? `청산 ${n}건` : '거래 없음'}</em></div>
      <div class="ab-sc-cell"><span>트레일링 청산 비중</span><b>${n && ts.trailing_share_pct != null ? `${Number(ts.trailing_share_pct).toFixed(0)}%` : '—'}</b><em>${n ? `청산 ${n}건 중` : '거래 없음'}</em></div>
    </div>`;
  }
  const scElapsed = (m) => `${m.held_days ?? 1}일 / ${m.max_hold_days ?? 5}일`;
  const scElapsedPc = (m) => `<span class="ab-nowrap" title="보유 ${m.held_days ?? 1}거래일 · 최대 ${m.max_hold_days ?? 5}거래일">${m.held_days ?? 1}일</span><div class="ab-muted ab-sc-lim">/${m.max_hold_days ?? 5}일</div>`;
  const scBadges = (m, trackOnly) => {
    if (!m || !m.track_label) return '';
    let h = ` <span class="ab-sc-track" title="정규장 진입 · 종목당 12.5%">${esc(m.track_label)}</span>`;
    if (!trackOnly) {
      if (m.trailing_active) h += ' <span class="ab-sc-prot">트레일링</span>';
    }
    return h;
  };

  const LS_TAX_NOTE = '실전 국내 인버스 ETF는 기타 ETF 분류로 매매차익 과세(15.4%) 대상입니다.';
  async function openDetail(key, scroll) {
    const el = $('#abDetail');
    CUR = key;
    markSelected(key);
    const arPane = document.getElementById('arenaPane');               // M12: 아레나 탭이 보일 땐 정량 봇 해시를 쓰지 않음
    if (history.replaceState && !(arPane && !arPane.hidden)) history.replaceState(null, '', '#' + key);
    if (!el.querySelector('.ab-det-head')) el.innerHTML = '<div class="ab-muted">불러오는 중...</div>';
    else el.classList.add('is-loading');
    const r = await fetch('/api/ai-bots/' + encodeURIComponent(key));
    if (CUR !== key) return;
    el.classList.remove('is-loading');
    if (!r.ok) { el.innerHTML = '<div class="ab-muted">봇을 찾지 못했습니다.</div>'; return; }
    const b = await r.json();
    if (CUR !== key) return;
    const ov = (OV && OV.bots.find((x) => x.key === key)) || {};
    const a = ov.account || b.account || {}, s = ov.stats || b.stats || {};   // 계좌 수치는 상단 카드와 같은 OV
    // 평가손익은 상세 응답(b.account)에만 있음 — 없으면 보유 행 합계
    const ba = b.account || {}, poss = b.positions || [];
    const ua = ba.unrealized_pnl_krw ?? poss.reduce((t, x) => t + (x.unrealized_pnl_krw || 0), 0);
    const up = ba.unrealized_pnl_pct ?? null;
    const rz = s.realized_pnl_krw ?? 0;
    const posVal = poss.reduce((t, x) => t + (x.value_krw || 0), 0);
    el.style.setProperty('--bot', b.color);
    // 갭 과열 보류(SKIPPED_GAP)는 기본 목록·탭 숫자에서 뺀다 — '보류 포함 (N)' 토글로 함께 보기
    const gapN = b.signals_gap_total ?? b.signals.filter((x) => x.status === 'SKIPPED_GAP').length;
    // 최근 14일 미국 신호 중 갭 과열 보류 · 취소 (23/5 도입 전후 추이)
    const usGapMeta = (g) => (g && g.total > 0)
      ? `<span class="ab-gap-chip${(g.unfilled_pct || 0) >= 50 ? ' hot' : ''}" title="최근 14일 US 갭 보류·취소 · 신호일 ${esc(g.since || '')} 이후 미국 신호 ${g.total}건 중 갭 과열 보류 ${g.skipped_gap}건 · 취소 ${g.cancelled}건">US 14일 갭 ${g.skipped_gap + g.cancelled}/${g.total} (${g.unfilled_pct != null ? Number(g.unfilled_pct).toFixed(0) : 0}%)</span>` : '';
    const scalp = b.kind === 'scalp';
    SCALP = scalp ? b : null;
    const sigAll = b.signals_total ?? b.signals.length;
    const sigReal = Math.max(0, sigAll - gapN);
    el.innerHTML = `
      <div class="ab-det-head">
        <div class="ab-botchips" role="group" aria-label="봇 선택">${(OV ? OV.bots : []).map((x) =>
          `<button type="button" class="ab-chipbtn" data-key="${esc(x.key)}" style="--bot:${esc(x.color)}"><i aria-hidden="true"></i>${esc(SHORT[x.key] || bname(x.name))}</button>`).join('')}</div>
      </div>
      <div class="ab-det-title" style="--bot:${esc(b.color)}"><h2 class="card-title">${esc(bname(b.name))} ${tagHtml(b)}</h2>
        <button type="button" class="ab-rules-btn" id="abRulesBtn" aria-expanded="false" aria-controls="abRules">전략 규칙
          <svg viewBox="0 0 12 12" width="11" height="11" aria-hidden="true"><path d="M3 4.5l3 3 3-3" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg></button></div>
      <div class="ab-kline">
        <div class="ab-sumbar" aria-label="계좌 손익 요약">
          <span class="ab-sb2"><span>총 자산</span><b>${krwExact(a.total_krw)}</b></span>
          <span class="ab-sb2" title="보유 종목 평가손익 (매입원가는 매수 수수료 포함)"><span>평가손익</span><b class="${dirCls(ua)}">${won(ua)}</b>${up != null && (b.positions || []).length ? `<em class="${dirCls(up)}">${pct(up)}</em>` : ''}</span>
          <span class="ab-sb2" title="청산 ${s.trades || 0}건 누적 · 매수·매도 비용 반영"><span>실현손익</span><b class="${dirCls(rz)}">${won(rz)}</b></span>
          <span class="ab-sb2"><span>현금</span><b>${krwExact(a.cash_krw)}</b></span>
        </div>
      </div>
      <div class="ab-rules" id="abRules" hidden>
        ${scalp ? scalpRules() : `<div><span>진입</span>${esc(b.summary.rule)}</div><div><span>청산</span>${esc(b.summary.exit)}</div>`}
        ${scalp ? `<div><span>비용</span>${esc(b.summary.fee)}</div>` : `<div><span>한도</span>${esc(b.summary.limits)} · ${esc(b.summary.fee)}</div>
        ${b.summary.macro ? `<div><span>국면</span>${esc(b.summary.macro)}</div>` : ''}
        ${b.summary.guard ? `<div><span>방어</span>${esc(b.summary.guard)}</div>` : ''}
        ${b.summary.data ? `<div><span>AI 맥락</span>${esc(b.summary.data)}</div>` : ''}
        ${b.summary.lead ? `<div><span>주도 섹터</span>${esc(b.summary.lead)}</div>` : ''}
        ${b.summary.intraday ? `<div><span>장중</span>${esc(b.summary.intraday)}</div>` : ''}`}
        <div><span>성적</span>평균 수익 ${pct(s.avg_win_pct)} / 손실 ${pct(s.avg_loss_pct)} · 청산 ${s.trades || 0}회${s.skipped ? ` · 계좌 사정으로 건너뜀 ${s.skipped}` : ''}</div></div>
      <div class="ab-ustrip-wrap" id="abStatusStrip">${botStatusStrip(b)}</div>
      <div class="ab-tabbar">
        <div class="ab-tabs" role="tablist" aria-label="봇 상세">
          <button type="button" role="tab" class="ab-tab" id="abTab-pos" data-tab="pos" aria-controls="abPanel-pos">보유 포지션 <span class="ab-count">${b.positions.length}</span></button>
          <button type="button" role="tab" class="ab-tab" id="abTab-trades" data-tab="trades" aria-controls="abPanel-trades">매매 이력 <span class="ab-count" id="abTradeCount">${b.trades_total ?? 0}</span></button>
          <button type="button" role="tab" class="ab-tab" id="abTab-sig" data-tab="sig" aria-controls="abPanel-sig">신호 사후 검증 <span class="ab-count" id="abSigCount">${sigReal}</span></button>
        </div>
      </div>
      <div class="ab-panels" id="abPanels">
      <div role="tabpanel" class="ab-panel" id="abPanel-pos" aria-labelledby="abTab-pos">
        <div class="ab-tot" aria-label="보유 포지션 합계">
          <span class="ab-tot-l"><span class="ab-tot-x">보유 </span>평가금 <b>${krwExact(posVal)}</b> <em>(${b.positions.length}종목)</em></span>
          <span class="ab-tot-r"><span class="ab-tot-x">평가</span>손익 <b class="${dirCls(ua)}">${won(ua)}</b>${b.positions.length ? ` <em class="${dirCls(up)}">(${pct(up)})</em>` : ''}</span>
        </div>
        ${b.positions.length ? `<div class="ab-panel-bar ab-pos-sort"><div class="ab-pb-r">${sortSel('abSortPos', [['ret', '수익률순'], ['value', '평가금액순'], ['days', '보유일순']])}</div></div>` : ''}
      ${b.positions.length ? `<div class="ab-scroll"><table class="ab-table ab-compact">
        <thead><tr><th>종목</th><th class="num">평가금<span class="ab-th2">비중</span></th><th class="num">진입가</th><th class="num" title="원화 기준 수익률 · 평가손익 (환율·매수 수수료 반영)">수익률<span class="ab-th2">손익</span></th><th class="num">${posCol(b)}</th><th class="num">손절까지</th><th class="num">${scalp ? '보유일' : '보유'}</th><th><span class="sr-only">모의 매수</span></th></tr></thead>
        <tbody id="abPosBody"></tbody></table></div>${mHead('종목 · 가격', '평가금 · 손익', '원화 기준 평가금 · 평가손익 · 수익률 (환율·매수 수수료 반영)')}<div class="ab-mlist" id="abPosList"></div>`
        : `<p class="ab-empty">${scalp ? '지금 보유 중인 종목이 없습니다. 감시 종목이 A1 · A5 조건을 채우면 1분 안에 매수하고, 손절 · 트레일링 · 최대 5거래일 보유 규칙으로 청산합니다.'
          : '지금 보유 중인 종목이 없습니다. 신호가 나오면 다음 장 시가에 자동으로 매수합니다.'}</p>`}
      </div>
      <div role="tabpanel" class="ab-panel" id="abPanel-trades" aria-labelledby="abTab-trades">
        <div class="ab-tot" aria-label="매매 이력 합계">
          <span class="ab-tot-l">청산 <b>${s.trades || 0}</b>건 · 승률 <b>${s.win_rate == null ? '—' : Number(s.win_rate).toFixed(0) + '%'}</b> · 손익비 <b>${s.payoff == null ? '—' : Number(s.payoff).toFixed(2)}</b></span>
          <span class="ab-tot-r">누적 실현손익 <b class="${dirCls(rz)}">${won(rz)}</b></span>
        </div>
        <div class="ab-panel-bar">
          <div class="ab-pb-l">
            <div class="ah-period-tabs ab-filter" role="group" aria-label="매매 구분">
              <button type="button" class="ah-period-btn ab-fbtn active" data-side="all" aria-pressed="true">전체</button>
              <button type="button" class="ah-period-btn ab-fbtn" data-side="buy" aria-pressed="false">매수</button>
              <button type="button" class="ah-period-btn ab-fbtn" data-side="sell" aria-pressed="false">매도</button>
            </div>
            <span class="ab-muted ab-trade-sum" id="abTradeSum" aria-live="polite"></span>
          </div>
          <div class="ab-pb-r">${sortSel('abSortTr', [['new', '최신순'], ['ret', '수익률순']])}</div>
        </div>
        <div id="abTrades"><div class="ab-muted">불러오는 중...</div></div>
        <div class="ab-panel-foot" id="abTradeFoot"></div>
      </div>
      <div role="tabpanel" class="ab-panel" id="abPanel-sig" aria-labelledby="abTab-sig">
        ${scalp ? scalpStrip(b.scalp_status) : ''}
        <div class="ab-panel-bar">
          <div class="ab-pb-l">${gapN > 0
            ? `<button type="button" class="ab-gap-toggle" id="abGapToggle" aria-pressed="${SHOW_GAP}" title="시가 갭 과열로 매수를 보류한 신호(SKIPPED_GAP)도 함께 보기"><i aria-hidden="true"></i>보류 포함 <span class="ab-gap-n">(${gapN})</span></button>` : ''}${usGapMeta(b.us_gap_stats_14d)}</div>
          <div class="ab-pb-r">${sortSel('abSortSig', [['new', '최신순'], ['ret', '수익률순']])}</div>
        </div>
      ${b.signals.length ? `<div class="ab-sig-wrap" id="abSigWrap"><div class="ab-scroll"><table class="ab-table ab-compact ab-log ab-sig">
        <thead><tr><th>신호일</th><th>종목</th><th>결과</th><th class="num">진입 → 청산</th><th class="num">수익률</th><th>근거 · 신뢰도</th></tr></thead>
        <tbody id="abSigBody"></tbody></table></div>${mHead('종목 · 결과', '수익률')}<div class="ab-mlist ab-sig-m" id="abSigList"></div></div>
        <p class="ab-empty" id="abSigEmpty" hidden>실제 진입 신호가 아직 없습니다. 갭 과열 보류 ${gapN}건은 '보류 포함'을 켜면 볼 수 있습니다.</p>
        <div class="ab-panel-foot" id="abSigFoot" hidden><p class="ab-muted ab-sig-note" id="abSigNote"></p></div>`
        : `<p class="ab-empty">아직 이 봇의 신호가 없습니다. 다음 장 마감 배치에서 조건에 맞는 종목이 있으면 신호가 생깁니다.</p>`}
      </div>
      </div>${b.kind === 'regime_ls' ? `<p class="ab-note ab-tax-note">${LS_TAX_NOTE}</p>` : ''}`;
    markSelected(key);
    if (scalp) bindScalp(el);
    el.querySelectorAll('.ab-chipbtn').forEach((c) => c.addEventListener('click', () => openDetail(c.dataset.key, false)));
    const rb = $('#abRulesBtn', el);
    rb.addEventListener('click', () => { const open = rb.getAttribute('aria-expanded') !== 'true'; rb.setAttribute('aria-expanded', open ? 'true' : 'false'); foldPanel($('#abRules', el), open); });
    // 정렬
    const by = {
      ret: (x) => (x.unrealized_pnl_pct ?? x.return_pct ?? x.pnl_pct ?? -Infinity),   // 보유는 화면 % (원화 기준) 순
      value: (x) => (x.value_krw ?? -Infinity),
      days: (x) => (x.holding_days ?? -Infinity),
    };
    const sorted = (list, k, dateKey) => k === 'new' ? [...list].sort((p, q) => String(q[dateKey] || '').localeCompare(String(p[dateKey] || '')))
      : [...list].sort((p, q) => by[k](q) - by[k](p));
    const paintPos = () => {
      const tb = $('#abPosBody', el);
      if (!tb) return;
      const list = sorted(b.positions, $('#abSortPos', el).value);
      tb.innerHTML = posRows(list, b, a.total_krw || posVal);
      $('#abPosList', el).innerHTML = posItems(list, b);
      mMore($('#abPosList', el), list.length);
    };
    const paintSig = () => {
      const tb = $('#abSigBody', el);
      if (!tb) return;
      const src = SHOW_GAP ? b.signals : b.signals.filter((x) => x.status !== 'SKIPPED_GAP');
      const list = sorted(src, $('#abSortSig', el).value, 'signal_date');
      tb.innerHTML = sigRows(list, b);
      $('#abSigList', el).innerHTML = sigItems(list, b);
      mMore($('#abSigList', el), list.length);
      $('#abSigWrap', el).hidden = !list.length;
      $('#abSigEmpty', el).hidden = list.length > 0;
      const total = SHOW_GAP ? sigAll : sigReal;               // 지금 보이는 기준의 전체 건수
      $('#abSigFoot', el).hidden = !(total > list.length && list.length);
      $('#abSigNote', el).textContent = `최근 ${list.length}건만 표시합니다 (${SHOW_GAP ? '보류 포함 ' : ''}전체 ${total}건).`;
      $('#abSigCount', el).textContent = String(SHOW_GAP ? sigAll : sigReal);
      $('#abSigCount', el).title = SHOW_GAP ? `갭 과열 보류 ${gapN}건 포함` : (gapN ? `갭 과열 보류 ${gapN}건 제외` : '');
      const gt = $('#abGapToggle', el);
      if (gt) gt.setAttribute('aria-pressed', SHOW_GAP ? 'true' : 'false');
      el.querySelectorAll('#abPanel-sig .ab-why, #abPanel-sig .ab-badge-info').forEach((btn) => btn.addEventListener('click', () => openWhy(btn.dataset.id)));
    };
    const sortPos = $('#abSortPos', el);                  // 보유 0종목이면 정렬 select 없음
    if (sortPos) sortPos.addEventListener('change', paintPos);
    $('#abSortSig', el).addEventListener('change', paintSig);
    const gapBtn = $('#abGapToggle', el);
    if (gapBtn) gapBtn.addEventListener('click', () => { SHOW_GAP = !SHOW_GAP; paintSig(); });
    paintPos(); paintSig();
    // 탭: 기본은 보유 포지션, 보유가 0건이면 매매 이력
    const tabs = [...el.querySelectorAll('.ab-tab')];
    const selectTab = (t, focus) => {
      tabs.forEach((x) => {
        const on = x.dataset.tab === t;
        x.classList.toggle('active', on);
        x.setAttribute('aria-selected', on ? 'true' : 'false');
        x.tabIndex = on ? 0 : -1;
        $('#abPanel-' + x.dataset.tab, el).hidden = !on;
        if (on && focus) x.focus();
      });
      mReset(el);                                       // 탭을 바꾸면 펼침 상태 초기화
      const pn = $('#abPanels', el); if (pn) pn.scrollTop = 0;
    };
    tabs.forEach((x, i) => {
      x.addEventListener('click', () => selectTab(x.dataset.tab));
      x.addEventListener('keydown', (e) => {
        if (e.key !== 'ArrowRight' && e.key !== 'ArrowLeft') return;
        const n = tabs[(i + (e.key === 'ArrowRight' ? 1 : tabs.length - 1)) % tabs.length];
        selectTab(n.dataset.tab, true);
      });
    });
    selectTab(b.positions.length ? 'pos' : 'trades');
    window.SAUi && SAUi.slideTabs($('.ab-tabs', el));
    window.SAUi && SAUi.slideTabs($('.ab-filter', el));
    // 매매 이력
    const T = { key, side: 'all', page: 1, items: [], sort: 'new' };
    el.querySelectorAll('.ab-fbtn').forEach((f) => f.addEventListener('click', () => {
      el.querySelectorAll('.ab-fbtn').forEach((g) => { const on = g === f; g.classList.toggle('active', on); g.setAttribute('aria-pressed', on ? 'true' : 'false'); });
      Object.assign(T, { side: f.dataset.side, page: 1, items: [] });
      loadTrades(T);
    }));
    $('#abSortTr', el).addEventListener('change', (e) => {   // PC · 모바일 단일 정렬
      T.sort = e.target.value; T.mAll = false;          // 정렬을 바꾸면 5개로
      loadTrades(T, true);
    });
    loadTrades(T);
    // 세로로만 이동 (scrollIntoView 는 가로로도 밀어 표 왼쪽이 잘렸다)
    if (scroll) window.scrollTo({ top: Math.max(0, el.getBoundingClientRect().top + window.scrollY - 70), left: 0, behavior: 'smooth' });
  }

  // ── 매매 이력 ─────────────────────────────────────────────────────────
  const EXIT = {
    TARGET_HIT: ['목표가 익절', 'win'], STOP_LOSS: ['손절', 'loss'], TRAILING_STOP: ['트레일링 스탑', 'trail'],
    TIME_STOP: ['시간 청산', 'time'], EOD_CLOSE: ['마감 청산', 'time'], TREND_EXIT: ['추세 이탈', 'time'], MA20_EXIT: ['20일선 이탈', 'trail'], LOW20_EXIT: ['20일 저점 이탈', 'trail'], RS_EXIT: ['RS 순위 이탈', 'trail'], REGIME_EXIT: ['120일선 이탈', 'trail'], AI_RISK_EXIT: ['AI 악재 매도', 'loss'],
  };
  // sa-v224 매매 이력 매도 배지: 초단기 세부 사유(SCALP_EXIT)가 최우선 → 신호 사후 검증과 같은 이름 · 색.
  // 신호가 연결돼 있으면 ⓘ 버튼으로 같은 근거 모달(openWhy)을 연다.
  const tradeExitBadge = (t) => {
    const sc = t.scalp_exit_reason && SCALP_EXIT[t.scalp_exit_reason];
    const ex = sc || EXIT[t.exit_status];
    if (!ex) return '';
    const cls = !sc && PNL_COLOR.has(t.exit_status) ? ((t.pnl_pct || 0) >= 0 ? 'win' : 'loss') : ex[1];
    const why = t.signal_id && (sc || t.exit_status === 'AI_RISK_EXIT' || t.exit_reason);
    if (!why) return `<span class="ab-badge ab-b-${cls}">${esc(ex[0])}</span>`;
    const tip = t.exit_reason || ex[0];
    return `<button type="button" class="ab-badge ab-b-${cls} ab-badge-info ab-tr-exit" data-id="${t.signal_id}" title="${esc(tip)}"
      aria-label="${esc(ex[0])} 근거 보기: ${esc(tip)}">${esc(ex[0])} <span aria-hidden="true">ⓘ</span></button>`;
  };
  const fmtShort = (iso) => { if (!iso) return '—'; const d = new Date(iso); if (isNaN(d)) return '—'; const z = (n) => String(n).padStart(2, '0'); return `${z(d.getMonth() + 1)}.${z(d.getDate())} ${z(d.getHours())}:${z(d.getMinutes())}`; };
  const fmtTime = (iso) => iso ? new Date(iso).toLocaleString('ko-KR', { year: '2-digit', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false }) : '—';

  async function loadTrades(T, resortOnly) {
    const box = $('#abTrades');
    if (!box) return;
    if (resortOnly && T.last) { paintTrades(T, T.last); return; }
    const req = (T.req = (T.req || 0) + 1);          // 필터를 빠르게 바꿔도 마지막 요청 결과만 그린다
    if (T.page === 1) {
      if (box.querySelector('.ab-trades, .ab-empty:not(.ab-loading)')) {
        // 필터 전환: 기존 내용을 흐리게 남기고 높이를 고정 → 영역이 줄었다 늘어나지 않음
        box.style.minHeight = box.offsetHeight + 'px';
        box.classList.add('is-loading');
        box.setAttribute('aria-busy', 'true');
      } else {
        box.innerHTML = '<p class="ab-empty ab-loading">불러오는 중...</p>';
      }
    }
    let d;
    try {
      const r = await fetch(`/api/ai-bots/${encodeURIComponent(T.key)}/trades?side=${T.side}&page=${T.page}&per=20`);
      if (!r.ok) throw new Error();
      d = await r.json();
    } catch (e) {
      if (req !== T.req) return;
      box.classList.remove('is-loading'); box.style.minHeight = ''; box.removeAttribute('aria-busy');
      box.innerHTML = '<p class="ab-empty">매매 이력을 불러오지 못했습니다.</p>';
      return;
    }
    if (req !== T.req) return;
    box.classList.remove('is-loading'); box.style.minHeight = ''; box.removeAttribute('aria-busy');
    const cnt = $('#abTradeCount');
    if (cnt) cnt.textContent = d.counts.all;
    T.items = T.items.concat(d.items);
    T.last = d;
    paintTrades(T, d);
  }

  function paintTrades(T, d) {
    const box = $('#abTrades');
    if (!box) return;
    const label = { all: '', buy: '매수 ', sell: '매도 ' }[T.side];
    const sum = $('#abTradeSum'), foot = $('#abTradeFoot');
    const prevTop = T.page > 1 ? (box.querySelector('.ab-scroll') || {}).scrollTop || 0 : 0;   // 더보기: 표 스크롤 위치 유지
    if (sum) sum.textContent = d.counts.all ? `전체 ${d.counts.all}건 · 매수 ${d.counts.buy} · 매도 ${d.counts.sell}` : '';
    if (foot) foot.innerHTML = '';
    if (!T.items.length) {
      box.innerHTML = d.counts.all
        ? `<p class="ab-empty">${label}체결 내역이 없습니다.</p>`
        : '<p class="ab-empty">아직 체결된 매매 이력이 없습니다. 다음 장 시작 시 승인된 신호에 따라 첫 매수가 자동 실행됩니다.</p>';
      return;
    }
    box.innerHTML = `
      <div class="ab-scroll"><table class="ab-table ab-compact ab-trades">
        <thead><tr><th>체결 일시</th><th>구분</th><th>종목</th><th class="num">수량</th><th class="num">체결 단가</th>
          <th class="num">거래 금액</th><th class="num">수수료</th><th class="num">실현 손익</th><th>사유 / 근거</th></tr></thead>
        <tbody>${(T.sort === 'ret' ? [...T.items].sort((p, q) => (q.pnl_pct ?? -Infinity) - (p.pnl_pct ?? -Infinity)) : T.items).map((t) => {
          const sell = t.side === 'sell';
          const reason = sell
            ? (tradeExitBadge(t) || '<span class="ab-muted">—</span>')
              + (t.holding_days != null ? ` <span class="ab-muted">보유 ${t.holding_days}일</span>` : '')
            : (t.signal_id ? `<button type="button" class="ab-why" data-id="${t.signal_id}">${t.has_ai ? 'AI 근거' : '진입 근거'}</button>` : '<span class="ab-muted">—</span>');
          return `<tr>
            <td data-label="체결 일시">${esc(fmtTime(t.time))}</td>
            <td data-label="구분"><span class="ab-side ${sell ? 'ab-side-sell' : 'ab-side-buy'}">${sell ? '매도' : '매수'}</span></td>
            <td data-label="종목">${logoId(t.ticker, t.name)}</td>
            <td class="num" data-label="수량">${Number(t.quantity).toLocaleString('ko-KR')}주</td>
            <td class="num" data-label="체결 단가">${px(t.price, t.currency)}${t.currency === 'USD' && t.exchange_rate ? `<div class="ab-muted">환율 ${Math.round(t.exchange_rate).toLocaleString('ko-KR')}</div>` : ''}</td>
            <td class="num" data-label="거래 금액">${Math.round(t.amount_krw).toLocaleString('ko-KR')}원</td>
            <td class="num" data-label="수수료">${Math.round(t.fee_krw).toLocaleString('ko-KR')}원${t.fee_pct != null ? `<div class="ab-muted">${t.fee_pct.toFixed(2)}%</div>` : ''}</td>
            <td class="num ab-pnlcell" data-label="실현 손익">${sell ? `<span title="실현 손익 ${t.realized_pnl_krw > 0 ? '+' : ''}${Math.round(t.realized_pnl_krw || 0).toLocaleString('ko-KR')}원">${pnl2(t.pnl_pct, t.realized_pnl_krw)}</span>` : '<span class="ab-muted">—</span>'}</td>
            <td data-label="사유 / 근거">${reason}</td></tr>`;
        }).join('')}</tbody></table></div>
      ${mHead('종목 · 구분', '실현 손익 · 금액')}<div class="ab-mlist">${(T.sort === 'ret' ? [...T.items].sort((p, q) => (q.pnl_pct ?? -Infinity) - (p.pnl_pct ?? -Infinity)) : T.items).map((t) => {
        const sell = t.side === 'sell';
        const act = sell
          ? tradeExitBadge(t)
          : (t.signal_id ? `<button type="button" class="ab-why" data-id="${t.signal_id}">근거</button>` : '');
        const right = sell ? pnl2(t.pnl_pct, t.realized_pnl_krw) : `<span class="ab-muted ab-amt" title="거래 금액">${krw(t.amount_krw)}</span>`;
        const meta = `<span title="${esc(fmtTime(t.time))}">${esc(fmtShort(t.time))}</span> · ${px(t.price, t.currency)} · ${Number(t.quantity).toLocaleString('ko-KR')}주`;
        return mItem(t.ticker, t.name, `<span class="ab-side ${sell ? 'ab-side-sell' : 'ab-side-buy'}">${sell ? '매도' : '매수'}</span>`, right, meta, act);
      }).join('')}</div>
`;
    if (foot) foot.innerHTML = `${d.has_more ? '<button type="button" class="ab-more" id="abMore">더보기</button>' : ''}
      <p class="ab-muted ab-trade-note">${SCALP && T.key === SCALP.key ? '실현 손익은 왕복 비용(국내 0.30% · 미국 0.20%)을 매수 · 매도에 나눠 뺀 원화 기준입니다.' : '실현 손익은 매수·매도 수수료(각 0.15%)를 모두 뺀 원화 기준입니다.'} 미국 종목은 체결 당시 환율로 환산합니다.</p>`;
    box.querySelectorAll('.ab-why, .ab-tr-exit').forEach((btn) => btn.addEventListener('click', () => openWhy(btn.dataset.id)));
    if (prevTop) { const sc = box.querySelector('.ab-scroll'); if (sc) sc.scrollTop = prevTop; }
    const ml = box.querySelector('.ab-mlist');
    if (T.page === 1) T.mAll = false;                   // 필터·정렬 변경(1쪽부터 다시) → 5개로
    if (ml) { ml.onMore = (o) => { T.mAll = o; }; mMore(ml, d.counts[T.side] ?? d.counts.all, T.mAll); }
    const more = $('#abMore');
    if (more) more.onclick = () => { more.disabled = true; more.textContent = '불러오는 중...'; T.page += 1; loadTrades(T); };
  }

  function statLine(k, v) { return `<div class="ab-stat"><span>${k}</span><strong>${v}</strong></div>`; }

  // ── 근거 모달 ─────────────────────────────────────────────────────────
  const modal = $('#abModal');
  const closeModal = () => modal.classList.add('hidden');
  modal.addEventListener('click', (e) => { if (e.target === modal || e.target.closest('[data-close]')) closeModal(); });
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeModal(); });

  // '따라 사기' → /trading?buy=…&target=…&stop=…&memo=[봇 이름 신호] (로그인 상태면 모의 매수 창이 바로 열림)
function followLink(ticker, target, stop, currency, botName, name, compact) {
  const krw = currency === 'KRW';
  const r = (v) => krw ? String(Math.round(v)) : Number(v).toFixed(2);
  const q = new URLSearchParams({ buy: ticker });
  if (target > 0) q.set('target', r(target));
  if (stop > 0) q.set('stop', r(stop));
  q.set('memo', `[${botName} 신호]`);
  if (compact) return `<a class="ab-follow ab-follow-sm" href="/trading?${q.toString()}" aria-label="${esc(name || ticker)} 따라 사기 (모의 매수)">따라사기</a>`;
  return `<a class="ab-follow" href="/trading?${q.toString()}" aria-label="${esc(name || ticker)} 따라 사기 (모의 매수)"><svg viewBox="0 0 24 24" width="13" height="13" aria-hidden="true"><path d="M3 17l6-6 4 4 8-8M15 7h6v6" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/></svg>따라 사기</a>`;
}

// 진입 근거 모달: 내부 키 → 한국어 라벨. bot_engine.fundamentals_for() 의 missing 은 지금
// fund_score · dcf_fair · analyst_target 세 가지이고, 나머지는 앞으로 늘어날 수 있는 키를 미리 둔 것.
// 표에 없는 키는 원문 그대로(이스케이프) 보여 준다.
const MISSING_LABELS = {
  fund_score: '펀더멘탈 점수', dcf_fair: 'DCF 적정가', dcf_reliability: 'DCF 신뢰도', analyst_target: '애널리스트 목표가',
  earnings_date: '실적 발표일', events: '일정(실적·배당)', news: '뉴스', fundamentals: '재무 데이터', financials: '재무제표',
  per: 'PER', forward_per: '선행 PER', pbr: 'PBR', eps: 'EPS', roe: 'ROE', dividend_yield: '배당수익률',
  market_cap: '시가총액', revenue_growth: '매출 성장률', sector: '섹터', vix: 'VIX', volume: '거래량', rsi: 'RSI',
  price: '현재가', ai: 'AI 평가',
};
const missingLabel = (k) => MISSING_LABELS[k] || String(k);
const VERDICT_LABELS = { pass: '통과', caution: '주의', reject: '제외' };
const verdictLabel = (v) => VERDICT_LABELS[String(v || '').toLowerCase()] || (v || '—');

// AI 평가가 없는 신호의 안내 문구: 이유가 다르다.
// 공격형 등 AI 봇이 1차 시가 갭 가드에서 먼저 보류한 SKIPPED_GAP 은 AI 를 부르기 전이고,
// 기준선 정량(AI 미적용 대조군)만 원래 AI 를 쓰지 않는다.
const NO_AI_STRATEGIES = new Set(['baseline_quant', 'trend_long', 'intraday_scalp']);
const REGIME_LS_NOTE = '이 신호는 지수 레짐 정량 규칙으로 만들어졌습니다. 인버스 비중만 시장별 하루 1회 AI 스퀴즈 심사 배수를 따릅니다.';
// sa-v222 초단기 한국 오버나잇 가드 근거 (evidence eod_ai · preopen_ai · open_5m_low)
const EOD_ACT = { HOLD: '보유', REDUCE_50: '절반 축소 + 본전 스탑', EXIT_EOD: '장 마감 청산' };
const GAP_POL = { EXIT_NOW: '개장 즉시 청산', WAIT_5M: '5분 쿨다운 뒤 판단' };
const GAP_CAUSE = { IDIOSYNCRATIC: '개별 악재', MACRO_SYMPATHY: '미국 · 섹터 동반 약세', NONE: '특이 악재 없음' };
function scalpGuard(ev, cur) {
  const e = ev.eod_ai, p = ev.preopen_ai;
  if (!e && !p) return '';
  const esc2 = (v) => String(v ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const rows = [];
  if (e) {
    const how = e.rule === 'EOD_LOSS_CUT' ? `수익률 ${Number(e.ret_pct).toFixed(1)}% · -1% 이하 자동 청산 (AI 미호출)`
      : `${EOD_ACT[e.action] || e.action}${e.risk_score != null ? ` · 위험 ${e.risk_score}점` : ''}${e.forced ? ' · 코드 가드레일로 하향' : ''}${e.failsafe ? ' · AI 응답 없음(자동 판단)' : ''}`;
    rows.push(`<div class="ab-why-status"><b>${esc2(e.date)} 15:10 오버나잇 심사</b><span>${esc2(how)}${e.reason_short ? ` — ${esc2(e.reason_short)}` : ''}${e.bear_case ? `<br>위험: ${esc2(e.bear_case)}` : ''}${e.bull_case ? `<br>보유 근거: ${esc2(e.bull_case)}` : ''}</span></div>`);
  }
  if (p) {
    const low = ev.open_5m_low != null && ev.open_5m_day === p.date ? ` · 개장 5분 저점 ${esc2(Number(ev.open_5m_low).toLocaleString())}` : '';
    rows.push(`<div class="ab-why-status"><b>${esc2(p.date)} 08:50 장전 갭 정책</b><span>${esc2(GAP_POL[p.gap_policy] || p.gap_policy)} · ${esc2(GAP_CAUSE[p.cause_type] || p.cause_type)}${low}${p.reason_short ? ` — ${esc2(p.reason_short)}` : ''}</span></div>`);
  }
  return rows.join('');
}

function noAiNote(d) {
  // 기준선 정량은 갭 가드로 보류돼도 원래 AI 를 쓰지 않는 봇이라 기존 문구 그대로
  if (d.strategy === 'regime_longshort') return REGIME_LS_NOTE;
  if (NO_AI_STRATEGIES.has(d.strategy)) return '이 신호는 AI 검증 없이 정량 규칙으로만 만들어졌습니다.';
  if (d.status === 'SKIPPED_GAP') return 'AI 검증 전 시가 갭 가드에서 먼저 보류되어 AI 호출을 생략했습니다.';
  return '이 신호에 연결된 AI 평가 기록이 없습니다.';
}

  // PR 3: 섹터 롱숏 AI 스퀴즈 심사 근거 (기존 abModal 재사용, overview regime_ls_status 만 — 추가 요청 없음)
  const txtList = (v) => Array.isArray(v) ? (v.length ? `<ul class="ab-sq-ul">${v.map((t) => `<li>${esc(t)}</li>`).join('')}</ul>` : '—') : (v ? esc(v) : '—');
  function squeezeBody(st) {
    return ['KR', 'US'].map((m) => {
      const x = (st || {})[m] || {};
      const head = `<h3 class="ab-h3 ab-sq-h">${m} · ${esc(x.index || (m === 'KR' ? 'KOSPI' : 'S&P 500'))} ${lsRegBadge(x)}</h3>`;
      if (!x.squeeze_risk) return `<section class="ab-sq-m">${head}<p class="ab-muted">하락(BEAR) 배치에서 인버스 후보가 있을 때만 하루 1번 심사합니다. 아직 심사 기록이 없습니다.</p></section>`;
      return `<section class="ab-sq-m">${head}
        <div class="ab-sq-kv">판정 <b>${esc(x.squeeze_risk)}</b> · 비중 배수 <b>${sqMult(x)}</b></div>
        ${x.summary ? `<p class="ab-sq-sum">${esc(x.summary)}</p>` : ''}
        <div class="ab-sq-case"><span>반등 · 스퀴즈 위험</span>${txtList(x.bull_case)}</div>
        <div class="ab-sq-case"><span>추세 지속 근거</span>${txtList(x.bear_case)}</div>
        <p class="ab-muted ab-sq-meta">${x.model_used ? `모델 ${esc(x.model_used)} · ` : ''}심사일 ${esc(x.llm_date || '—')}</p></section>`;
    }).join('');
  }
  function openSqueeze() {
    $('#abModalTitle').textContent = 'AI 스퀴즈 심사 근거';
    $('#abModalBody').innerHTML = squeezeBody(OV && OV.regime_ls_status);
    modal.classList.remove('hidden');
  }
  document.addEventListener('click', (e) => {
    const t = e.target.closest && e.target.closest('[data-sq]');
    if (t) { e.preventDefault(); e.stopPropagation(); openSqueeze(); }
  });
  // 테스트용 순수 함수 노출 (node 단위 테스트)
  if (typeof window !== 'undefined') window.__abPr3 = { freezeDays, freezeBadge, lsCardBadge, warnBadge, legBadge, vetoHtml, pairedHtml, benchHtml, preregHtml, maeHtml, droppedHtml, roiExtraHtml, squeezeBody, squeezeText,
    compareHtml, roiHtml, verifyReportHtml };

async function openWhy(id) {
    const body = $('#abModalBody');
    body.innerHTML = '<div class="ab-muted">불러오는 중...</div>';
    modal.classList.remove('hidden');
    const d = await (await fetch('/api/bots/signals/' + id)).json();
    const ev = d.evidence || {}, f = ev.features || {}, fd = ev.fundamentals || {}, lv = ev.levels || {};
    const cur = d.market === 'KR' ? 'KRW' : 'USD';
    const ai = d.ai;
    // ⚡ 장중 진입 요약: 눌림 재돌파면 '고점 → 눌림(-X.X%) → 재돌파' 한 줄, Track B 면 주도 모멘텀 표시
    const pb = ev.entry_mode === 'intraday_pullback' && ev.pullback ? ev.pullback : null;
    const ibLine = ev.entry_source === 'intraday_breakout'
      ? statLine(pb ? '눌림 재돌파' : '장중 진입', pb
        ? `고점 ${px(pb.peak_price, cur)} → 눌림(${Number(pb.pullback_pct).toFixed(1)}%) → 재돌파 ${px(d.fill_price, cur)} <span class="ab-muted">· 비중 ${Math.round((ev.size_mult || 0.35) * 100)}%</span>`
        : `${ev.track === 'leading_momentum' ? `주도 모멘텀${ev.leading_theme ? ` · ${esc(ev.leading_theme.name)}` : ''}` : '추세 셋업 돌파'} <span class="ab-muted">· 비중 ${Math.round((ev.size_mult || 0.5) * 100)}%</span>`)
      : '';
    const path = WHY_PATH[ev.path] || (ev.scalp_track ? `초단기 · ${SCALP_TRACK[ev.scalp_track] || ev.scalp_track}` : (ev.path || '—'));
    $('#abModalTitle').textContent = `${d.name || d.ticker} · ${d.signal_date} 진입 근거`;
    const st = stInfo({ status: d.status, exit_reason: ev.exit_reason })[0];
    const kind = ai ? ['ai', 'AI 검증 적용'] : (d.strategy === 'regime_longshort' ? ['quant', '레짐 정량 · AI 스퀴즈 심사'] : NO_AI_STRATEGIES.has(d.strategy) ? ['quant', '순수 정량 · AI 미사용'] : ['quant', '정량 단계 · AI 검증 전']);
    body.innerHTML = `
      <div class="ab-tl-sub"><span class="ab-tl-kind is-${kind[0]}">${kind[1]}</span><span class="ab-tl-path">${esc(path)}</span></div>
      ${d.account && d.account.status === 'SKIPPED' ? `<div class="ab-why-unfilled"><b>계좌 미체결 · 실제 손실 0원</b><span>${esc(d.account.skip_reason || '계좌 리스크 가드로 매수 보류')} — 실제 봇 계좌에서는 매수하지 않았으며, 표시된 수익률은 AI 신호 자체의 사후 추적 결과입니다.</span></div>` : ''}
      ${d.status_reason ? `<div class="ab-why-status"><b>${esc(st)} 사유</b><span>${esc(d.status_reason)}</span></div>` : ''}
      ${scalpGuard(ev, cur)}
      ${ai ? tlAi(d, ev, f, fd, lv, cur, ai, path, ibLine) : tlQuant(d, ev, f, fd, lv, cur, path, ibLine)}
      ${(fd.missing || []).length ? `<p class="ab-muted">당시 비어 있던 데이터: ${esc(fd.missing.map(missingLabel).join(', '))}</p>` : ''}`;
  }

  // ── 진입 근거 모달 시안 B · 세로 의사결정 타임라인 (sa-v209) ───────────────
  // AI 봇 4단계(정량 → 4대 함정 → 호재·Bull/Bear → 비중·청산) / AI 미사용 2단계(정량 → 주문·청산)
  function tlStep(n, tone, title, sub, badge, inner) {
    return `<li class="ab-tl-step is-${tone}"><span class="ab-tl-node" aria-hidden="true">${n}</span>
      <div class="ab-tl-box"><div class="ab-tl-head"><div class="ab-tl-ttl"><b>STEP ${n} · ${title}</b>${sub ? `<small>${sub}</small>` : ''}</div>
      <span class="ab-tl-badge is-${tone}">${badge}</span></div>${inner}</div></li>`;
  }
  function tlChips(d, ev, f, fd, path) {
    const q = ev.quant || {};
    const close = num(f.close), h20 = num(f.high20) ?? num(q.high20);
    const brk = num(q.breakout_pct) ?? ((close && h20) ? (close / h20 - 1) * 100 : null);
    const rank = num(ev.rs_rank) ?? num(f.rs_rank) ?? num(q.rs_rank), rp = num(ev.rs_pct) ?? num(f.rs_pct) ?? num(q.rs_pct);
    const vr = num(f.vol_ratio) ?? num(ev.rvol5), rsi = num(f.rsi);
    const fs = num(fd.fund_score) ?? num(f.trend_fund), w = num(ev.weight);
    const c = [`<span class="ab-tl-chip is-path">${esc(path)}</span>`];
    if (ev.path === 'b4_breakout' && brk != null) c.push(`<span class="ab-tl-chip">20일 돌파 <b>${brk >= 0 ? '+' : ''}${brk.toFixed(1)}%</b></span>`);
    if (ev.path === 'kr_short_rs') {             // sa-v210 B3 한국: 단기 RS 순위 · 20일 거래대금 · KOSPI 국면
      const srk = num(ev.short_rs_rank) ?? num(q.short_rs_rank) ?? num(f.short_rs_rank);
      const to = num(ev.turnover20) ?? num(q.turnover20) ?? num(f.turnover20);
      if (srk != null) c.push(`<span class="ab-tl-chip">단기RS <b>${srk}위</b></span>`);
      if (to != null) c.push(`<span class="ab-tl-chip">20일 거래대금 <b>${Math.round(to / 1e8).toLocaleString('ko-KR')}억</b></span>`);
      if (!ev.regime || ev.regime.above_ma120 !== false) c.push('<span class="ab-tl-chip">KOSPI <b>&gt; 120일선</b></span>');
    }
    if (ev.path === 'b4_breakout' && ev.regime && ev.regime.above_ma120) c.push('<span class="ab-tl-chip">S&amp;P 500 <b>&gt; 120일선</b></span>');
    if (ev.path !== 'kr_short_rs' && (rank != null || rp != null)) c.push(`<span class="ab-tl-chip">시장 강세 <b>${rank != null ? `${rank}위` : ''}${rp != null ? `${rank != null ? ' ' : ''}(상위 ${rp}%)` : ''}</b></span>`);
    if (vr != null) c.push(`<span class="ab-tl-chip">거래량 <b>${vr.toFixed(1)}배</b></span>`);
    if (fs != null) c.push(`<span class="ab-tl-chip">펀더멘털 <b>${fs.toFixed(0)}점</b></span>`);
    if (w != null) c.push(`<span class="ab-tl-chip">목표 비중 <b>${(w * 100).toFixed(1).replace(/\.0$/, '')}%</b></span>`);
    if (rsi != null) c.push(`<span class="ab-tl-chip is-ref">RSI ${rsi.toFixed(0)} <i>참고</i></span>`);
    return `<div class="ab-tl-chips">${c.join('')}</div>`;
  }
  function tlOrder(d, ev, lv, cur) {
    return `<div class="ab-wg ab-tl-wg">${whyEntryCell(d, ev, lv, cur)}${whyExitCell(d, ev, cur)}</div>`
      + (num(d.target_price) != null && num(d.rr) ? `<p class="ab-tl-meta">청산 규칙: ${esc(exitRule(d, ev))}</p>` : '');
  }
  function tlQuant(d, ev, f, fd, lv, cur, path, ibLine) {
    return `<ol class="ab-tl">
      ${tlStep(1, 'ok', '정량 조건 통과', '규칙 기반 자동 선별', `정량 ${esc(d.quant_score ?? '—')}점`,
        `${tlChips(d, ev, f, fd, path)}${ibLine ? `<div class="ab-kpis ab-kpis-sm">${ibLine}</div>` : ''}<p class="ab-tl-meta">${esc(noAiNote(d))}</p>`)}
      ${tlStep(2, 'info', '주문 · 청산 규칙 확정', '', '규칙 진입', tlOrder(d, ev, lv, cur))}
    </ol>`;
  }
  function tlAi(d, ev, f, fd, lv, cur, ai, path, ibLine) {
    const news = ai.news || [], disc = ai.disclosures || [];
    const veto = !!ai.veto, hasV2 = ai.veto_code != null || ai.catalyst_grade != null;
    const code = veto ? String(ai.veto_code || '').toLowerCase() : 'none';
    // STEP 2 · 4대 함정
    const vgrid = hasV2 || veto ? `<div class="ab-wv">${VETO_ITEMS.map(([k, lbl]) => {
      const hit = veto && code === k;
      return `<div class="ab-wv-i ${hit ? 'is-hit' : ''}"><span>${esc(lbl)}</span><b>${hit ? '차단 사유' : '해당 없음'}</b></div>`;
    }).join('')}</div>${veto && !VETO_ITEMS.some(([k]) => k === code) ? '<p class="ab-muted">개편 전 평가라 차단 항목 구분이 없습니다 (치명적 악재 · 제외 판정).</p>' : ''}`
      : '<p class="ab-muted">개편 전 AI 평가라 4대 함정 항목별 점검 기록이 없습니다.</p>';
    const meta2 = `<p class="ab-tl-meta">검토 자료: 최근 뉴스 ${news.length}건 · 공시 ${disc.length}건 (${esc(ai.model || 'LLM')}, 과열 지표 제외 · 판단일 ${esc(ai.as_of || '—')})</p>`;
    // STEP 3 · 호재 강도
    let tone3, badge3, mult = null;
    if (veto) { tone3 = 'bad'; badge3 = '차단됨 (Veto)'; mult = 0; }
    else if (GRADE[ai.catalyst_grade]) {
      const g = GRADE[ai.catalyst_grade];
      tone3 = { strong: 'ok', normal: 'info', none: 'warn' }[ai.catalyst_grade];
      badge3 = { strong: '강한 호재 (strong)', normal: '일반 재료 (normal)', none: '재료 없음 (none)' }[ai.catalyst_grade];
      mult = num(ai.size_mult) ?? g[2];
    } else {
      const v = String(ai.verdict || '').toLowerCase();
      tone3 = v === 'pass' ? 'info' : v === 'reject' ? 'bad' : 'warn';
      badge3 = `AI 판정 ${esc(verdictLabel(ai.verdict))}`;
    }
    const li = (a) => a.map((t) => `<li>${esc(t)}</li>`).join('');
    const pos = ai.positives || [], risk = ai.risks || [];
    const fold = (news.length || disc.length || pos.length || risk.length) ? `<details class="ab-wf ab-tl-fold">
      <summary>참고 뉴스 (${news.length}건) · 공시 (${disc.length}건) · 세부 긍정/위험 보기${CHEV}</summary>
      <div class="ab-wf-body">
        ${news.length ? `<h4>참고 뉴스</h4><ul class="ab-wf-list">${li(news)}</ul>` : ''}
        ${disc.length ? `<h4>참고 공시</h4><ul class="ab-wf-list">${li(disc)}</ul>` : ''}
        ${pos.length || risk.length ? `<div class="ab-why-cols">
          <div><strong>긍정</strong><ul>${li(pos) || '<li>—</li>'}</ul></div>
          <div><strong>위험</strong><ul>${li(risk) || '<li>—</li>'}</ul></div></div>` : ''}
      </div></details>` : '';
    const conf = ai.confidence != null ? `<span class="ab-muted"> · AI 확신도 ${esc(ai.confidence)}</span>` : '';
    const inner3 = `${ai.summary ? `<p class="ab-tl-sum">${esc(ai.summary)}${hasV2 ? '' : conf}</p>` : ''}${whyCases(ai, ev)}${fold}`;
    // STEP 4 · 비중
    const baseW = baseWOf(ev);
    const pct = mult != null ? w1(baseW * mult) : null;
    const badge4 = veto ? '0% 차단' : pct != null ? `비중 ${pct}%` : '기본 비중';
    const formula = veto
      ? `<div class="ab-tl-formula is-bad"><span>호재 등급 → 결정적 비중 매핑</span><b>Veto 적발 → 0% (매수 차단)</b></div>`
      : pct != null
        ? `<div class="ab-tl-formula"><span>호재 등급 → 결정적 비중 매핑</span><b>기본 ${w1(baseW)}% × ${mult} = ${pct}%</b></div>`
        : `<div class="ab-tl-formula"><span>개편 전 평가 · 호재 등급 없음</span><b>기본 비중 규칙 적용</b></div>`;
    return `<ol class="ab-tl">
      ${tlStep(1, 'ok', '정량 1차 필터 통과', '코드 자동 선별', `정량 ${esc(d.quant_score ?? '—')}점`,
        `${tlChips(d, ev, f, fd, path)}${ibLine ? `<div class="ab-kpis ab-kpis-sm">${ibLine}</div>` : ''}`)}
      ${tlStep(2, veto ? 'bad' : (hasV2 ? 'ok' : 'info'), 'AI 4대 치명적 함정(Veto) 점검', '',
        veto ? '함정 적발 · 즉시 기각' : (hasV2 ? '4개 항목 모두 통과' : '항목별 기록 없음'), vgrid + meta2)}
      ${tlStep(3, tone3, 'AI 호재 강도 분류 · Bull/Bear 검토', '', badge3, inner3)}
      ${tlStep(4, veto ? 'bad' : 'ok', '최종 비중 계산 · 주문/청산 규칙 확정', '', badge4, formula + tlOrder(d, ev, lv, cur))}
    </ol>`;
  }

  // ── 진입 근거 모달 v2 (sa-v200) ─────────────────────────────────────────
  const WHY_PATH = {
    momentum: '모멘텀 돌파', breakout: '추세 돌파', rebound: '과매도 반등', value_rebound: '가치 반등',
    leading_pullback: '주도 섹터 눌림목', donchian_breakout: '55일 신고가 돌파',
    b4_breakout: '20일 돌파 모멘텀 (B4)', kr_short_rs: '한국 단기RS Top 6 (20/5일)', rs_leader: '주도주 Top 6 (B2)',
    core_etf: '코어-위성 · 코어 ETF (B5)', rs_satellite: '코어-위성 · 위성 (B5)',
  };
  const SCALP_TRACK = { A1_GAP_ORB: 'A1 15분 ORB 돌파', A5_HOD_REBREAK: 'A5 당일 고가 재돌파' };
  // 공격형 모멘텀 (AI) 기본 비중 % (촉매 배수 1.0x) — 신호 당시 params.risk.max_weight (B3 10%, 예전 16%)
  const baseWOf = (ev) => Math.round((((ev.params && ev.params.risk && ev.params.risk.max_weight) || 0.10) * 100) * 10) / 10;
  const w1 = (v) => (Math.round(v * 10) / 10).toFixed(1).replace(/\.0$/, '');
  const GRADE = {
    strong: ['ok', 'AI 검증 통과 · 강한 호재', 1.25],
    normal: ['info', 'AI 검증 통과 · 일반 재료', 1.0],
    none: ['mute', 'AI 검증 통과 · 재료 없음', 0.75],
  };
  const VETO_ITEMS = [
    ['mna_cap', '피인수·가격고정'], ['dilution', '유상증자·CB 희석'],
    ['fatal_event', '대주주 매도·소송·규제'], ['rumor_only', '근거 없는 루머 급등'],
  ];
  const num = (v) => (v == null || v === '' || !isFinite(Number(v))) ? null : Number(v);


  function whyCell(k, v, sub) {
    return `<div class="ab-wc"><span class="ab-wc-k">${k}</span><strong class="ab-wc-v">${v}</strong>${sub ? `<span class="ab-wc-s">${sub}</span>` : ''}</div>`;
  }
  function whyEntryCell(d, ev, lv, cur) {
    const e = num(lv.entry) ?? num(d.fill_price) ?? num(d.entry_price) ?? num(d.price_at_signal);
    const s = num(d.stop_price) ?? num(lv.stop);
    const sp = (e && s) ? ((s - e) / e) * 100 : null;
    return whyCell('진입가 · 손절선', `${px(e, cur)} <span class="ab-wc-sep">/</span> ${px(s, cur)}`,
      sp != null ? `손절 <em class="ab-neg">${sp.toFixed(1)}%</em>` : (s == null ? '손절선 없음 (규칙 청산)' : ''));
  }
  function exitRule(d, ev) {
    if (ev.path === 'kr_short_rs') return '단기RS 20위 밖 · KOSPI 120일선 이탈 (장중 손절 없음)';
    if (ev.path === 'b4_breakout') return '손절 -7% · +15% 뒤 고점 -10% · 20일선 · S&P500 120일선 이탈';
    if (ev.path === 'rs_leader' || ev.path === 'rs_satellite') return '강세 15위 밖 · 지수 120일선 이탈';
    if (ev.path === 'core_etf') return '지수 120일선 이탈';
    if (ev.scalp_track || d.strategy === 'intraday_scalp') return '+3% 뒤 고점 -3% · 최대 5거래일';
    if (ev.path === 'donchian_breakout') return '20일 저점 이탈';
    const p = ev.params && ev.params.exit;
    if (p && p.mode === 'ma20') return '20일선 이탈';
    return '규칙 청산';
  }
  function whyExitCell(d, ev, cur) {
    const t = num(d.target_price), rr = num(d.rr);
    if (t == null || !rr) {
      const trail = ev.path === 'b4_breakout' || !!ev.scalp_track || d.strategy === 'intraday_scalp';
      return whyCell('청산 규칙', trail ? '트레일링 청산' : '규칙 청산', esc(exitRule(d, ev)));
    }
    return whyCell('목표가 · 손익비', `${px(t, cur)}`, `손익비 ${rr.toFixed(2)}`);
  }

  function whyCases(ai, ev) {
    const bull = (ai && ai.bull_case) || ev.bull_case, bear = (ai && ai.bear_case) || ev.bear_case;
    if (!bull && !bear) return '';
    const veto = !!(ai && ai.veto);
    return `<div class="ab-wcase">
      ${bull ? `<div class="ab-wcase-c ab-wcase--bull"><b>돌파 지속 근거 (Bull)</b><p>${esc(bull)}</p></div>` : ''}
      ${bear ? `<div class="ab-wcase-c ${veto ? 'ab-wcase--veto' : 'ab-wcase--bear'}"><b>${veto ? '치명적 차단 사유' : '단기 핵심 리스크 (Bear)'}</b><p>${esc(bear)}</p></div>` : ''}
    </div>`;
  }


  // ── 시작 ──────────────────────────────────────────────────────────────
  document.querySelectorAll('.ab-period').forEach((b) => b.addEventListener('click', () => loadChart(b.dataset.p)));
  // 'ⓘ 실행 로그 · 규칙' 토글
  const logBtn = $('#abLogBtn'), logBox = $('#abLog');
  logBtn.addEventListener('click', () => {
    const open = logBtn.getAttribute('aria-expanded') !== 'true';
    logBtn.setAttribute('aria-expanded', open ? 'true' : 'false');
    foldPanel(logBox, open);
  });
  // 기본 탭이 AI 아레나라 실험실을 처음 열 때 한 번만 불러온다 (arena.js setMode → SALab.start, sa-v279)
  let started = false;
  function startLab() {
    if (started) return;
    started = true;
    loadOverview().then(() => {
      const k = decodeURIComponent(location.hash.slice(1));
      const key = (k && OV.bots.some((b) => b.key === k)) ? k : (OV.bots[0] && OV.bots[0].key);
      if (key) openDetail(key, false);
    }).catch(() => { $('#abCards').innerHTML = '<div class="card ab-skel">불러오지 못했습니다. 새로고침해 주세요.</div>'; });
    loadChart('ALL').catch(() => { $('#abChartNote').textContent = '차트를 불러오지 못했습니다.'; });
  }
  window.SALab = { start: startLab };
  const labPane = $('#abQuantPane');
  if (!labPane || !labPane.hidden) startLab();
})();
