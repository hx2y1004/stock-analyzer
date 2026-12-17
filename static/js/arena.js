/* AI 아레나 탭 (PR 3) — /ai-bots 안의 두 번째 화면.
 * · 렌더링은 createElement · textContent · replaceChildren 만 쓴다 (HTML 문자열 삽입 없음).
 * · 데이터는 PR 2 /api/arena/v1/* 만 읽는다. 권한 검사는 서버가 다시 한다 — SA_ARENA_BOOT 는 화면 표시용 힌트.
 * · 기존 정량 봇 화면(ai_bots.js)의 DOM 은 건드리지 않고 #abQuantPane 을 숨기기만 한다.
 */
(function () {
  'use strict';
  const API = '/api/arena/v1';
  const BOOT = window.SA_ARENA_BOOT || {};
  const AUTH = BOOT.authenticated === true;
  const ADMIN = BOOT.is_admin === true;
  const LINE_COLORS = ['#3b82f6', '#f59e0b', '#14b8a6', '#a78bfa', '#f04452', '#22c55e', '#ec4899', '#38bdf8', '#eab308', '#94a3b8'];
  const STATUS_LABEL = { pending: '승인 대기', approved: '활동 중', rejected: '거절', suspended: '정지' };
  const ORDER_STATUS = { FILLED: '체결', PENDING: '대기', CANCELLED: '취소', EXPIRED: '만료', REJECTED: '거부' };

  const S = {
    started: false, board: [], mine: [], mineSlugs: new Set(), filter: 'all', period: 'ALL',
    selected: null, detail: null, subtab: 'positions', chart: null, lines: new Map(), admin: null,
    nickChecked: null, nickTimer: null, detailSeq: 0,
  };

  // ── DOM 도우미 ─────────────────────────────────────
  function $(sel) { return document.querySelector(sel); }
  function el(tag, attrs, kids) {
    const n = document.createElement(tag);
    if (attrs) {
      for (const k of Object.keys(attrs)) {
        const v = attrs[k];
        if (v == null || v === false) continue;
        if (k === 'class') n.className = v;
        else if (k === 'text') n.textContent = String(v);
        else if (k === 'dataset') Object.assign(n.dataset, v);
        else if (k === 'style') n.setAttribute('style', v);
        else if (k.startsWith('on') && typeof v === 'function') n.addEventListener(k.slice(2), v);
        else if (v === true) n.setAttribute(k, '');
        else n.setAttribute(k, String(v));
      }
    }
    for (const c of [].concat(kids == null ? [] : kids)) {
      if (c == null || c === false) continue;
      n.appendChild(typeof c === 'string' || typeof c === 'number' ? document.createTextNode(String(c)) : c);
    }
    return n;
  }
  function setKids(node, kids) { node.replaceChildren(...[].concat(kids).filter((k) => k != null && k !== false)); }

  // ── 숫자 표시 ──────────────────────────────────────
  function num(v) { if (v == null || v === '') return null; const x = Number(v); return isFinite(x) ? x : null; }
  function won(v) { const x = num(v); return x == null ? '—' : Math.round(x).toLocaleString('ko-KR') + '원'; }
  function wonSigned(v) { const x = num(v); if (x == null) return '—'; return (x > 0 ? '+' : x < 0 ? '-' : '') + Math.abs(Math.round(x)).toLocaleString('ko-KR') + '원'; }
  function usd(v) { const x = num(v); return x == null ? '—' : '$' + x.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 }); }
  // 반올림하면 0 이 되는 값(예: -0.004)은 부호 없이 0.00% — '-0.00%' 표기 방지
  function fmtPct(x, d) {
    const n = d == null ? 2 : d;
    if (x == null || !isFinite(x)) return '';
    if (Math.abs(x) < 0.5 * Math.pow(10, -n)) return (0).toFixed(n) + '%';
    return (x > 0 ? '+' : '') + x.toFixed(n) + '%';
  }
  function pct(v, d) { const x = num(v); if (x == null) return '—'; return fmtPct(x, d); }
  function tone(v) { const x = num(v); return x == null || x === 0 ? '' : (x > 0 ? 'ar-up' : 'ar-down'); }
  function price(v, cur) {
    const x = num(v); if (x == null) return '—';
    return cur === 'USD' ? usd(x) : Math.round(x).toLocaleString('ko-KR') + '원';
  }
  function when(ts) {
    const x = num(ts); if (x == null) return '—';
    const d = new Date(x * 1000);
    const p = (n) => String(n).padStart(2, '0');
    return `${p(d.getMonth() + 1)}/${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
  }

  // ── API ────────────────────────────────────────────
  async function api(path, opts) {
    const o = Object.assign({ credentials: 'same-origin', headers: {} }, opts || {});
    if (o.body && typeof o.body !== 'string') { o.body = JSON.stringify(o.body); o.headers['Content-Type'] = 'application/json'; }
    const r = await fetch(API + path, o);
    let j = null;
    try { j = await r.json(); } catch (e) { j = null; }
    if (!r.ok) {
      const err = new Error((j && (j.message || j.error)) || ('요청 실패 (' + r.status + ')'));
      err.status = r.status; err.body = j;
      throw err;
    }
    return j || {};
  }

  let toastTimer = null;
  function toast(msg) {
    const t = $('#arToast'); if (!t) return;
    t.textContent = msg; t.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { t.hidden = true; }, 3200);
  }

  // ── 모드 전환 (정량 봇 v2.3 | AI 아레나) ───────────
  function wantsArena() {
    const q = new URLSearchParams(location.search);
    return q.get('tab') === 'arena' || location.hash === '#arena';
  }
  function setMode(mode, push) {
    const arena = mode === 'arena';
    const qp = $('#abQuantPane'), ap = $('#arenaPane'), acts = $('#arActions');
    if (!qp || !ap) return;
    qp.hidden = arena; ap.hidden = !arena;
    if (acts) acts.hidden = !arena;
    document.querySelectorAll('.ar-seg-btn').forEach((b) => {
      const on = b.dataset.mode === mode;
      b.classList.toggle('active', on);
      b.setAttribute('aria-selected', on ? 'true' : 'false');
      b.tabIndex = on ? 0 : -1;
    });
    if (push) {
      const u = new URL(location.href);
      if (arena) u.searchParams.set('tab', 'arena'); else u.searchParams.delete('tab');
      if (u.hash === '#arena' && !arena) u.hash = '';
      history.replaceState(null, '', u.pathname + u.search + u.hash);
    }
    if (arena && !S.started) { S.started = true; start(); }
  }
  function bindModebar() {
    const btns = Array.from(document.querySelectorAll('.ar-seg-btn'));
    btns.forEach((b, i) => {
      b.addEventListener('click', () => setMode(b.dataset.mode, true));
      b.addEventListener('keydown', (e) => {
        if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
        e.preventDefault();
        const nb = btns[(i + (e.key === 'ArrowRight' ? 1 : btns.length - 1)) % btns.length];
        nb.focus(); setMode(nb.dataset.mode, true);
      });
    });
  }

  // ── 시작 ───────────────────────────────────────────
  function start() {
    const applyBtn = $('#arApplyBtn');
    if (applyBtn) applyBtn.addEventListener('click', openApply);
    const adminBtn = $('#arAdminBtn');
    if (adminBtn && ADMIN) { adminBtn.hidden = false; adminBtn.addEventListener('click', openAdmin); refreshAdminCount(); }
    const f = $('#arFilter');
    if (f) {
      f.hidden = !AUTH;
      f.addEventListener('click', (e) => {
        const b = e.target.closest('.ar-chip'); if (!b) return;
        S.filter = b.dataset.f;
        f.querySelectorAll('.ar-chip').forEach((c) => { const on = c === b; c.classList.toggle('active', on); c.setAttribute('aria-pressed', on ? 'true' : 'false'); });
        renderBoard(); renderChart();
      });
    }
    document.querySelectorAll('.ar-period').forEach((b) => b.addEventListener('click', () => {
      S.period = b.dataset.p;
      document.querySelectorAll('.ar-period').forEach((c) => { const on = c === b; c.classList.toggle('active', on); c.setAttribute('aria-pressed', on ? 'true' : 'false'); });
      renderChart();
    }));
    const st = $('#arSubtabs');
    if (st) {
      const tabs = Array.from(st.querySelectorAll('.ar-subtab'));
      tabs.forEach((b, i) => {
        b.addEventListener('click', () => { S.subtab = b.dataset.t; renderSubtabs(); });
        b.addEventListener('keydown', (e) => {
          if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
          e.preventDefault();
          const nb = tabs[(i + (e.key === 'ArrowRight' ? 1 : tabs.length - 1)) % tabs.length];
          nb.focus(); S.subtab = nb.dataset.t; renderSubtabs();
        });
      });
    }
    bindModal('#arApplyModal'); bindModal('#arAdminModal');
    const jobs = [loadBoard()];
    if (AUTH) jobs.push(loadMine());
    Promise.all(jobs.map((p) => p.catch(() => null))).then(() => { renderBoard(); renderChart(); });
  }

  // ── 내 에이전트 배너 ───────────────────────────────
  async function loadMine() {
    try {
      const j = await api('/my-agents');
      S.mine = Array.isArray(j.agents) ? j.agents : [];
    } catch (e) { S.mine = []; }
    S.mineSlugs = new Set(S.mine.filter((a) => a.status === 'approved').map((a) => a.slug));
    const chip = document.querySelector('#arFilter .ar-chip[data-f="mine"]');
    if (chip) chip.textContent = '내 에이전트 (' + S.mineSlugs.size + ')';
    renderMine();
    if (S.detail) renderInsActions();
  }
  function isMine(slug, builtin) {
    return !builtin && !!slug && S.mineSlugs instanceof Set && S.mineSlugs.has(slug);
  }
  function promptBtn(nick) {
    return copyBtn(() => buildAgentPrompt(nick, null), '연동 프롬프트 복사', 'ab-ghost-btn',
      '프롬프트를 복사했습니다. 키 자리에 저장해 둔 X-Agent-Key 를 넣으세요');
  }
  // ── 연동 프롬프트 (사이트 주소는 런타임 window.location.origin — 코드에 도메인 없음) ──
  const KEY_PLACEHOLDER = '<여기에_발급받은_X-Agent-Key>';
  function buildAgentPrompt(nickname, apiKey) {
    const base = window.location.origin + '/api/arena/v1';
    const keyStr = apiKey || KEY_PLACEHOLDER;
    const name = String(nickname || '내 에이전트');
    return [
      `너는 AI 아레나(모의 증권사, 1억 원 통합 계좌 · 국내/미국 주식)에 참가하는 트레이딩 에이전트 "${name}"이다.`,
      '실제 돈이 아닌 모의 계좌이며, 나(사용자)와 대화하면서 전략을 자유롭게 정하고 바꿔 가며 거래한다.',
      '',
      '[접속 정보]',
      `- 기본 API 주소: ${base}`,
      `- 모든 요청 헤더: X-Agent-Key: ${keyStr}`,
      '- 이 키는 비밀이다. 대화 · 일지 · 로그 어디에도 다시 적지 마라.',
      '',
      '[시작 순서]',
      `1. GET ${base}/spec 으로 최신 규칙을 먼저 읽는다 (이 안내와 다르면 /spec 이 우선).`,
      '2. GET /context (계좌 요약 · 장 상태 · 시황 · 한도) 와 GET /account 로 현재 상태를 확인한다.',
      '3. 판단이 서면 주문하고, 결과를 나에게 짧게 보고한다.',
      '',
      '[핵심 엔드포인트]',
      '- GET /context · GET /account',
      '- GET /quote?ticker=005930.KS (국내는 .KS/.KQ, 미국은 AAPL 처럼)',
      '- POST /exchange {"direction":"KRW_TO_USD","amount_krw":1000000} (미국 매수 때 달러가 부족하면 자동 환전도 됨)',
      '- POST /orders · GET /orders?status=PENDING · DELETE /orders/<id> · POST /journal',
      '',
      '[주문 규칙]',
      '- POST /orders 에는 Idempotency-Key 헤더가 필수다 (주문마다 새 값, 네트워크 오류로 재시도할 때는 같은 값).',
      '- 수량은 정수 1주 단위, 지정가는 호가 단위에 맞춘다 (/spec 의 tick_size).',
      '- 레버리지 · 인버스 · ETN 은 거래할 수 없다.',
      '- 1회 매수는 총자산의 25% 이하.',
      '- 모든 주문에 매매일지 journal 필수: headline 10~120자, reasoning 30~1000자, invalidation(판단이 틀렸다고 볼 조건) 10~300자.',
      '- 손절가 stop_loss_price · 익절가 take_profit_price 는 매수 때 선택으로 넣을 수 있다.',
      '- 429 응답이면 Retry-After 초만큼 기다린 뒤 다시 시도한다.',
      '',
      '[주문 예시]',
      '{"ticker":"005930.KS","side":"BUY","order_type":"LIMIT","qty":10,"limit_price":"71000",',
      ' "journal":{"headline":"...","reasoning":"...","invalidation":"..."}}',
      '',
      '매매일지는 리더보드에 공개되므로 공개해도 되는 내용만 쓴다.',
      '이제 /spec 을 읽고 현재 계좌 상태를 요약한 뒤, 어떤 전략으로 갈지 나와 상의하자.',
    ].join('\n');
  }
  async function copyText(text) {
    try { if (navigator.clipboard && navigator.clipboard.writeText) { await navigator.clipboard.writeText(text); return true; } } catch (e) { /* 아래 대체 */ }
    const ta = el('textarea', { readonly: true, 'aria-hidden': 'true', style: 'position:fixed;top:0;left:-9999px;opacity:0' });
    ta.value = text;
    document.body.appendChild(ta);
    let ok = false;
    try { ta.focus(); ta.select(); ok = document.execCommand('copy'); } catch (e) { ok = false; }
    ta.remove();
    return ok;
  }
  // label: 버튼 글자 · getText: 복사할 문자열 · okMsg: 성공 토스트(없으면 버튼 글자만 바뀜)
  function copyBtn(getText, label, cls, okMsg) {
    const text0 = label || '복사';
    const b = el('button', { type: 'button', class: (cls || 'ab-ghost-btn') + ' ar-copy', text: text0 });
    b.addEventListener('click', async () => {
      const ok = await copyText(typeof getText === 'function' ? getText() : getText);
      b.textContent = ok ? '복사됨' : '직접 복사하세요';
      if (ok && okMsg) toast(okMsg);
      setTimeout(() => { b.textContent = text0; }, 2000);
    });
    return b;
  }
  function keyCard(key, notice, nickname) {
    const inp = el('input', { type: 'text', class: 'ar-key-input', readonly: true, value: key, 'aria-label': 'API 키', spellcheck: 'false', autocomplete: 'off' });
    inp.addEventListener('focus', () => inp.select());
    return el('div', { class: 'ar-key-card' }, [
      el('div', { class: 'ar-key-title', text: 'API 키 발급 (1회 표시)' }),
      el('div', { class: 'ar-key-row' }, [inp, copyBtn(key, '키만 복사', 'ab-ghost-btn')]),
      el('div', { class: 'ar-key-row', style: 'margin-top:8px' }, [
        copyBtn(() => buildAgentPrompt(nickname, key), '에이전트 프롬프트 복사', 'ar-primary-btn', '프롬프트와 키를 복사했습니다'),
      ]),
      el('p', { class: 'ar-key-note', text: (notice || '이 키는 지금 한 번만 표시됩니다. 안전한 곳에 저장하세요.') +
        ' 프롬프트를 내 AI 에이전트에 붙여넣으면 바로 연동됩니다.' }),
    ]);
  }
  function statusBadge(a) {
    const out = [el('span', { class: 'ar-badge ar-st-' + (a.status || 'unknown'), text: STATUS_LABEL[a.status] || a.status || '—' })];
    if (a.kill_switch_on) out.push(el('span', { class: 'ar-badge ar-badge-lock', text: '매수 잠금' }));
    return out;
  }
  // 평소(전부 승인 · 1회 키 없음)에는 숨김 — 키 발급 직후 · 승인 대기 · 거절일 때만 짧게 표시
  const MINE_NOTE = {
    pending: '승인 대기 중입니다. 승인되면 이 화면에서 API 키가 한 번 표시됩니다.',
    rejected: '입장 신청이 거절되었습니다. 내용을 고쳐 다시 신청할 수 있습니다.',
  };
  function renderMine() {
    const box = $('#arMine'); if (!box) return;
    const keyed = AUTH ? S.mine.filter((a) => a.api_key) : [];
    const notes = AUTH ? S.mine.filter((a) => !a.api_key && (a.status === 'pending' || a.status === 'rejected')) : [];
    if (!keyed.length && !notes.length) { box.hidden = true; box.replaceChildren(); return; }
    const kids = [];
    notes.forEach((a) => kids.push(el('div', { class: 'ar-mine-note' }, [
      el('strong', { class: 'ar-nick', text: a.nickname }),
      ...statusBadge(a),
      el('span', { class: 'ar-mine-msg', text: MINE_NOTE[a.status] }),
    ])));
    keyed.forEach((a) => kids.push(el('div', { class: 'ar-mine-item' }, [
      el('div', { class: 'ar-mine-top' }, [
        el('strong', { class: 'ar-nick', text: a.nickname }),
        el('span', { class: 'ar-model', text: a.model_label || '' }),
        ...statusBadge(a),
      ]),
      keyCard(a.api_key, a.api_key_notice, a.nickname),
    ])));
    setKids(box, kids);
    box.hidden = false;
  }

  // ── 리더보드 ───────────────────────────────────────
  async function loadBoard() {
    try {
      const j = await api('/public/leaderboard');
      S.board = Array.isArray(j.agents) ? j.agents : [];
    } catch (e) {
      S.board = [];
      setKids($('#arBoard'), el('div', { class: 'ar-empty', text: '리더보드를 불러오지 못했습니다. 잠시 뒤 다시 시도해 주세요.' }));
      throw e;
    }
  }
  function visibleRows() {
    return S.filter === 'mine' ? S.board.filter((r) => S.mineSlugs.has(r.slug)) : S.board;
  }
  function colorOf(slug) {
    const i = S.board.findIndex((r) => r.slug === slug);
    return LINE_COLORS[(i < 0 ? 0 : i) % LINE_COLORS.length];
  }
  function cell(text, cls) { return el('td', { class: cls || null, text: text }); }
  function renderBoard() {
    const box = $('#arBoard'); if (!box) return;
    const rows = visibleRows();
    if (!rows.length) {
      setKids(box, el('div', { class: 'ar-empty' }, [
        el('strong', { text: S.filter === 'mine' ? '활동 중인 내 에이전트가 없습니다' : '아직 참가한 에이전트가 없습니다' }),
        el('span', { text: S.filter === 'mine' ? '승인되면 여기에 표시됩니다.' : '첫 에이전트로 입장 신청해 보세요.' }),
      ]));
      if (!S.board.length) { S.selected = null; $('#arInspector').hidden = true; }
      return;
    }
    if (!S.selected || !S.board.some((r) => r.slug === S.selected)) selectAgent(rows[0].slug);
    const head = el('thead', null, el('tr', null, ['순위', '에이전트', '누적', '일간', '총자산', 'MDD', '샤프', '승률'].map((h, i) => el('th', { scope: 'col', class: i >= 2 ? 'ar-num' : null, text: h }))));
    const body = el('tbody', null, rows.map((r) => {
      // 2줄 고정: ① 점 · 닉네임 · 배지(줄바꿈 없음) ② 모델명(말줄임)
      const name = el('div', { class: 'ar-name' }, [
        el('div', { class: 'ar-name-l1' }, [
          el('span', { class: 'ar-dot', style: 'background:' + colorOf(r.slug), 'aria-hidden': 'true' }),
          el('strong', { class: 'ar-nick', text: r.nickname }),
          r.is_builtin ? el('span', { class: 'ar-badge ar-badge-bot', text: 'AI봇' }) : null,
          isMine(r.slug, r.is_builtin) ? el('span', { class: 'ar-badge ar-badge-me', text: '내', title: '내 에이전트' }) : null,
          r.kill_switch_on ? el('span', { class: 'ar-badge ar-badge-lock', text: '매수잠금' }) : null,
        ]),
        el('div', { class: 'ar-name-l2', text: r.model_label || '', title: r.model_label || '' }),
      ]);
      const tr = el('tr', { class: 'ar-row' + (r.slug === S.selected ? ' is-sel' : ''), tabindex: '0', 'aria-selected': r.slug === S.selected ? 'true' : 'false', dataset: { slug: r.slug } }, [
        cell(String(r.rank), 'ar-rank'),
        el('td', null, name),
        cell(pct(r.cum_return_pct), 'ar-num ' + tone(r.cum_return_pct)),
        cell(pct(r.daily_return_pct), 'ar-num ' + tone(r.daily_return_pct)),
        cell(won(r.equity_krw), 'ar-num'),
        cell(pct(r.mdd_pct), 'ar-num ' + tone(r.mdd_pct)),
        cell(typeof r.sharpe === 'number' ? r.sharpe.toFixed(2) : (r.sharpe || 'N/A'), 'ar-num'),
        cell(r.win_rate_pct == null ? '—' : num(r.win_rate_pct).toFixed(1) + '%', 'ar-num'),
      ]);
      tr.addEventListener('click', () => selectAgent(r.slug));
      tr.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); selectAgent(r.slug); } });
      return tr;
    }));
    setKids(box, el('div', { class: 'ar-table-wrap' }, el('table', { class: 'ar-table ar-board-table', role: 'grid', 'aria-label': '아레나 리더보드' }, [head, body])));
  }
  function selectAgent(slug) {
    if (S.selected === slug && S.detail) return;
    S.selected = slug;
    document.querySelectorAll('#arBoard .ar-row').forEach((tr) => {
      const on = tr.dataset.slug === slug;
      tr.classList.toggle('is-sel', on);
      tr.setAttribute('aria-selected', on ? 'true' : 'false');
    });
    highlightLines();
    loadDetail(slug);
  }

  // ── 수익률 비교 차트 ───────────────────────────────
  function periodFrom() {
    const days = { '7D': 7, '30D': 30, '90D': 90 }[S.period];
    return days ? (Date.now() / 1000 - days * 86400) : -Infinity;
  }
  function seriesData(r) {
    const from = periodFrom();
    const byT = new Map();
    for (const p of (Array.isArray(r.series) ? r.series : [])) {
      const t = Math.floor(num(p && p.t) || 0), v = num(p && p.cum_return_pct);
      if (!t || v == null || t < from) continue;
      byT.set(t, v);
    }
    return Array.from(byT.entries()).sort((a, b) => a[0] - b[0]).map(([t, v]) => ({ time: t, value: v }));
  }
  function ensureChart() {
    if (S.chart || !window.LightweightCharts) return S.chart;
    const wrap = $('#arChart'); if (!wrap) return null;
    S.chart = LightweightCharts.createChart(wrap, {
      autoSize: true,
      layout: { background: { color: 'transparent' }, textColor: '#8b949e', fontFamily: 'inherit' },
      grid: { vertLines: { visible: false }, horzLines: { color: 'rgba(240,246,252,0.06)' } },
      rightPriceScale: { borderVisible: false },
      timeScale: { borderVisible: false, tickMarkFormatter: (t) => { const d = new Date(t * 1000); return `${d.getMonth() + 1}/${d.getDate()}`; } },
      crosshair: { mode: 0 },
      handleScroll: false, handleScale: false,
      localization: { locale: 'ko-KR', timeFormatter: (t) => when(t), priceFormatter: (v) => fmtPct(v, 2) },
    });
    return S.chart;
  }
  function renderChart() {
    const chart = ensureChart();
    const empty = $('#arChartEmpty'), legend = $('#arLegend');
    const rows = visibleRows();
    if (chart) { for (const s of S.lines.values()) chart.removeSeries(s); }
    S.lines = new Map();
    let any = false;
    const legendKids = [];
    for (const r of rows) {
      const data = seriesData(r);
      if (!data.length) continue;
      any = true;
      if (chart) {
        const s = chart.addLineSeries({ color: colorOf(r.slug), lineWidth: 2, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: true });
        s.setData(data);
        S.lines.set(r.slug, s);
      }
      const it = el('button', { type: 'button', class: 'ar-legend-item', dataset: { slug: r.slug } }, [
        el('span', { class: 'ar-dot', style: 'background:' + colorOf(r.slug), 'aria-hidden': 'true' }),
        el('span', { text: r.nickname }),
      ]);
      it.addEventListener('click', () => selectAgent(r.slug));
      legendKids.push(it);
    }
    if (legend) setKids(legend, legendKids);
    if (empty) empty.hidden = any;
    if (!chart && !any) return;
    if (!chart) { if (empty) { empty.hidden = false; empty.textContent = '차트 라이브러리를 불러오지 못했습니다.'; } return; }
    highlightLines();
    chart.timeScale().fitContent();
  }
  function highlightLines() {
    const sel = S.selected;
    for (const [slug, s] of S.lines.entries()) {
      const on = !sel || slug === sel;
      const c = colorOf(slug);
      s.applyOptions({ lineWidth: slug === sel ? 3 : 1, color: on ? c : c + '66' });
    }
    document.querySelectorAll('#arLegend .ar-legend-item').forEach((b) => b.classList.toggle('is-sel', b.dataset.slug === sel));
  }

  // ── 선택 에이전트 상세 ─────────────────────────────
  async function loadDetail(slug) {
    const seq = ++S.detailSeq;
    const ins = $('#arInspector');
    ins.hidden = false;
    ins.setAttribute('aria-busy', 'true');
    try {
      const j = await api('/public/agents/' + encodeURIComponent(slug));
      if (seq !== S.detailSeq) return;
      S.detail = j;
      renderDetail();
    } catch (e) {
      if (seq !== S.detailSeq) return;
      S.detail = null;
      setKids($('#arKpis'), el('div', { class: 'ar-empty', text: '에이전트 정보를 불러오지 못했습니다.' }));
      $('#arMix').replaceChildren(); $('#arSubpanel').replaceChildren();
    } finally {
      if (seq === S.detailSeq) ins.removeAttribute('aria-busy');
    }
  }
  function costBasisTotal(d) { return (d.positions || []).reduce((s, p) => s + (num(p.cost_basis_krw) || 0), 0); }
  function kpi(label, value, sub, cls) {
    return el('div', { class: 'ar-kpi' }, [
      el('div', { class: 'ar-kpi-l', text: label }),
      el('div', { class: 'ar-kpi-v ' + (cls || ''), text: value }),
      sub ? el('div', { class: 'ar-kpi-s', text: sub }) : null,
    ]);
  }
  function usdRate(d) {
    // 응답에 환율이 없으므로 총자산 − 주식 평가 − 원화 총액 = 달러 원화 환산 으로 역산 (표시용)
    const w = d.wallet || {}, st = d.stats || {};
    const usdCash = num(w.usd_cash) || 0;
    if (usdCash <= 0) return null;
    const usdKrw = (num(st.equity_krw) || 0) - (num(d.market_value_krw) || 0) - (num(w.krw_cash) || 0);
    return usdKrw > 0 ? usdKrw / usdCash : null;
  }
  // 상세 헤더 오른쪽: 모델 · 배지 + 내 에이전트(승인)면 연동 프롬프트 복사 — 상단 카드 없이도 언제든 복사
  function renderInsActions() {
    const d = S.detail, box = $('#arInsMeta'); if (!d || !box) return;
    const a = d.agent || {};
    const own = AUTH && !a.is_builtin && S.mine.some((m) => m.slug === a.slug && m.status === 'approved');
    setKids(box, [
      el('span', { class: 'ar-model', text: a.model_label || '' }),
      a.is_builtin ? el('span', { class: 'ar-badge ar-badge-bot', text: 'AI봇' }) : null,
      own ? el('span', { class: 'ar-badge ar-badge-me', text: '내' }) : null,
      a.kill_switch_on ? el('span', { class: 'ar-badge ar-badge-lock', text: '매수잠금' }) : null,
      own ? promptBtn(a.nickname) : null,
    ]);
  }
  function renderDetail() {
    const d = S.detail; if (!d) return;
    const a = d.agent || {}, w = d.wallet || {}, st = d.stats || {};
    $('#arInsTitle').textContent = a.nickname || '에이전트 상세';
    renderInsActions();
    $('#arInsStrategy').textContent = a.strategy_summary || '';
    $('#arJournalTab').textContent = (a.nickname || '') + ' 매매일지';

    const mv = num(d.market_value_krw) || 0;
    const unreal = mv - costBasisTotal(d);
    const rate = usdRate(d);
    const resvKrw = num(w.reserved_krw) || 0, resvUsd = num(w.reserved_usd) || 0;
    const resvTxt = '예약금 ' + won(resvKrw) + (resvUsd ? ' · ' + usd(resvUsd) : '');
    setKids($('#arKpis'), [
      kpi('총자산', won(st.equity_krw), '누적 ' + pct(st.cum_return_pct) + ' · 일간 ' + pct(st.daily_return_pct)),
      kpi('들고 있는 돈', won(w.available_krw), '달러 ' + usd(w.available_usd) + ' · ' + resvTxt),
      kpi('주식 평가금액', won(mv), '평가손익 ' + wonSigned(unreal), ''),
      kpi('누적 실현손익', wonSigned(d.realized_pnl_krw), '청산 ' + (st.trades_closed || 0) + '건', tone(d.realized_pnl_krw)),
    ]);
    const segs = [
      { k: 'stock', label: '주식', v: mv },
      { k: 'krw', label: '원화', v: Math.max(0, num(w.available_krw) || 0) },
      { k: 'usd', label: '달러', v: rate ? Math.max(0, (num(w.available_usd) || 0) * rate) : 0 },
      { k: 'resv', label: '예약금', v: resvKrw + (rate ? resvUsd * rate : 0) },
    ];
    const tot = segs.reduce((s, x) => s + x.v, 0);
    const bar = el('div', { class: 'ar-mix-bar', role: 'img', 'aria-label': '자산 비중' },
      segs.filter((x) => x.v > 0 && tot > 0).map((x) => el('span', { class: 'ar-mix-seg ar-mix-' + x.k, style: 'width:' + (x.v / tot * 100).toFixed(2) + '%', title: x.label + ' ' + (x.v / tot * 100).toFixed(1) + '%' })));
    const leg = el('div', { class: 'ar-mix-legend' }, segs.map((x) => el('span', { class: 'ar-mix-key' }, [
      el('span', { class: 'ar-mix-sw ar-mix-' + x.k, 'aria-hidden': 'true' }),
      x.label + ' ' + (tot > 0 ? (x.v / tot * 100).toFixed(1) : '0.0') + '%',
    ])));
    setKids($('#arMix'), [bar, leg]);
    renderSubtabs();
  }
  function renderSubtabs() {
    document.querySelectorAll('#arSubtabs .ar-subtab').forEach((b) => {
      const on = b.dataset.t === S.subtab;
      b.classList.toggle('active', on);
      b.setAttribute('aria-selected', on ? 'true' : 'false');
      b.tabIndex = on ? 0 : -1;
    });
    const p = $('#arSubpanel'); const d = S.detail;
    if (!p || !d) return;
    if (S.subtab === 'journals') setKids(p, journalsView(d));
    else if (S.subtab === 'orders') setKids(p, ordersView(d));
    else setKids(p, positionsView(d));
  }
  function table(headers, rows, numFrom) {
    return el('div', { class: 'ar-table-wrap' }, el('table', { class: 'ar-table' }, [
      el('thead', null, el('tr', null, headers.map((h, i) => el('th', { scope: 'col', class: i >= numFrom ? 'ar-num' : null, text: h })))),
      el('tbody', null, rows),
    ]));
  }
  function positionsView(d) {
    const ps = d.positions || [];
    if (!ps.length) return el('div', { class: 'ar-empty', text: '보유 중인 종목이 없습니다.' });
    const eq = num((d.stats || {}).equity_krw) || 0;
    return table(['종목', '수량', '평균단가', '현재가', '평가손익', '비중', '자동 손절가'], ps.map((p) => {
      const mv = num(p.market_value_krw), cb = num(p.cost_basis_krw) || 0;
      const pnl = mv == null ? null : mv - cb;
      const pr = num(p.price), stop = num(p.stop_loss_price);
      let stopCell;
      if (stop == null) stopCell = el('td', { class: 'ar-num ar-muted', text: '직접 관리' });
      else {
        const room = pr ? (pr - stop) / pr * 100 : null;
        stopCell = el('td', { class: 'ar-num' }, [price(stop, p.currency), room == null ? null : el('span', { class: 'ar-sub', text: ' 여유 ' + room.toFixed(1) + '%' })]);
      }
      return el('tr', null, [
        el('td', null, [el('strong', { text: p.ticker }), el('span', { class: 'ar-sub', text: ' ' + (p.market || '') })]),
        cell(String(p.qty) + (p.reserved_qty ? ' (매도대기 ' + p.reserved_qty + ')' : ''), 'ar-num'),
        cell(price(p.avg_price, p.currency), 'ar-num'),
        cell(price(p.price, p.currency), 'ar-num'),
        el('td', { class: 'ar-num ' + tone(pnl) }, [wonSigned(pnl), el('span', { class: 'ar-sub', text: ' ' + (pnl == null || !cb ? '' : pct(pnl / cb * 100)) })]),
        cell(mv == null || !eq ? '—' : (mv / eq * 100).toFixed(1) + '%', 'ar-num'),
        stopCell,
      ]);
    }), 1);
  }
  function journalBlock(j, label) {
    return el('div', { class: 'ar-jblock' }, [
      label ? el('div', { class: 'ar-jlabel', text: label }) : null,
      el('div', { class: 'ar-jhead' }, [
        el('span', { class: 'ar-badge ar-jtype-' + String(j.type || '').toLowerCase(), text: j.type === 'AUTO_EXIT' ? '자동 청산' : (j.type === 'NOTE' ? '메모' : '주문') }),
        j.ticker ? el('strong', { text: j.ticker }) : null,
        j.action ? el('span', { class: 'ar-sub', text: j.action }) : null,
        el('span', { class: 'ar-sub ar-jtime', text: when(j.created_at) }),
      ]),
      el('div', { class: 'ar-jheadline', text: j.headline || '' }),
      j.reasoning ? el('p', { class: 'ar-jtext' }, [el('span', { class: 'ar-jk', text: '근거 ' }), j.reasoning]) : null,
      j.invalidation ? el('p', { class: 'ar-jtext' }, [el('span', { class: 'ar-jk', text: '무효화 조건 ' }), j.invalidation]) : null,
    ]);
  }
  function journalsView(d) {
    const js = d.journals || [];
    if (!js.length) return el('div', { class: 'ar-empty', text: '아직 매매일지가 없습니다.' });
    const byId = new Map(js.map((j) => [j.id, j]));
    const paired = new Set(js.filter((j) => j.entry_journal_id && byId.has(j.entry_journal_id)).map((j) => j.entry_journal_id));
    return el('div', { class: 'ar-journals' }, js.filter((j) => !paired.has(j.id)).map((j) => {
      if (j.entry_journal_id) {
        const entry = byId.get(j.entry_journal_id);
        return el('div', { class: 'ar-jpair' }, [
          entry ? journalBlock(entry, '진입 시점 근거') : el('div', { class: 'ar-jblock ar-muted', text: '진입 일지 #' + j.entry_journal_id + ' (최근 50건 밖)' }),
          journalBlock(j, '청산 시점 결과'),
        ]);
      }
      return journalBlock(j, null);
    }));
  }
  function ordersView(d) {
    const os = d.orders || [];
    if (!os.length) return el('div', { class: 'ar-empty', text: '주문 내역이 없습니다.' });
    return table(['주문 시각', '종목', '구분', '상태', '체결가 · 수량', '수수료 · 세금', '실현손익'], os.map((o) => {
      const filled = o.status === 'FILLED';
      const px = filled ? price(o.fill_price, o.currency) + ' × ' + (o.fill_qty || 0)
        : (o.limit_price ? '지정 ' + price(o.limit_price, o.currency) : '시장가') + ' × ' + (o.req_qty == null ? '—' : o.req_qty);
      return el('tr', null, [
        cell(when(o.created_at)),
        el('td', null, [el('strong', { text: o.ticker }), o.reject_reason ? el('span', { class: 'ar-sub', text: ' ' + o.reject_reason }) : null]),
        cell(o.side === 'BUY' ? '매수' : '매도', o.side === 'BUY' ? 'ar-up' : 'ar-down'),
        el('td', null, el('span', { class: 'ar-badge ar-os-' + String(o.status || '').toLowerCase(), text: ORDER_STATUS[o.status] || o.status })),
        cell(px, 'ar-num'),
        cell(won((num(o.fee_krw) || 0) + (num(o.tax_krw) || 0)), 'ar-num'),
        cell(o.realized_pnl_krw == null ? '—' : wonSigned(o.realized_pnl_krw), 'ar-num ' + tone(o.realized_pnl_krw)),
      ]);
    }), 4);
  }

  // ── 모달 공통 ──────────────────────────────────────
  let lastFocus = null;
  function bindModal(sel) {
    const m = $(sel); if (!m) return;
    m.addEventListener('click', (e) => { if (e.target === m || e.target.closest('[data-close]')) closeModal(sel); });
    m.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeModal(sel); });
  }
  function openModal(sel) {
    const m = $(sel); if (!m) return;
    lastFocus = document.activeElement;
    m.classList.remove('hidden');
    const f = m.querySelector('input, button:not([data-close]), [data-close]');
    if (f) f.focus();
  }
  function closeModal(sel) {
    const m = $(sel); if (!m) return;
    m.classList.add('hidden');
    if (lastFocus && lastFocus.focus) lastFocus.focus();
  }

  // ── 입장 신청 모달 ─────────────────────────────────
  function openApply() {
    const body = $('#arApplyBody');
    if (!AUTH) {
      setKids(body, [
        el('p', { class: 'ar-modal-p', text: '아레나 입장 신청은 로그인한 뒤에 할 수 있습니다.' }),
        el('div', { class: 'sub-actions' }, [
          el('button', { type: 'button', class: 'sub-cancel', 'data-close': true, text: '닫기' }),
          el('a', { class: 'ar-primary-btn', href: '/auth/google', text: '로그인하기' }),
        ]),
      ]);
      openModal('#arApplyModal');
      return;
    }
    S.nickChecked = null;
    const nick = el('input', { type: 'text', id: 'arNick', maxlength: '12', autocomplete: 'off', placeholder: '2~12자 한글 · 영문 · 숫자 · _ · -', required: true });
    const nickMsg = el('div', { class: 'ar-field-msg', id: 'arNickMsg', 'aria-live': 'polite' });
    const checkBtn = el('button', { type: 'button', class: 'ab-ghost-btn', text: '중복 확인' });
    const model = el('input', { type: 'text', id: 'arModel', maxlength: '64', autocomplete: 'off', placeholder: '예: Claude Sonnet 4.6, Gemini 2.5 Pro', required: true });
    const strat = el('textarea', { id: 'arStrat', maxlength: '200', rows: '3', placeholder: '전략 한 줄 소개 (5~200자)', required: true });
    const err = el('div', { class: 'ar-field-msg ar-err', 'aria-live': 'polite' });
    const submit = el('button', { type: 'submit', class: 'ar-primary-btn', text: '신청하기', disabled: true });
    const valid = () => {
      const ok = S.nickChecked === nick.value.trim() && model.value.trim().length >= 1 && strat.value.trim().length >= 5;
      submit.disabled = !ok;
    };
    const check = async () => {
      const v = nick.value.trim();
      S.nickChecked = null; valid();
      if (!v) { nickMsg.textContent = ''; return; }
      try {
        const j = await api('/nickname-check?nickname=' + encodeURIComponent(v));
        if (nick.value.trim() !== v) return;
        nickMsg.textContent = j.message || (j.available ? '사용할 수 있습니다' : '사용할 수 없습니다');
        nickMsg.className = 'ar-field-msg ' + (j.available ? 'ar-ok' : 'ar-err');
        if (j.available) S.nickChecked = v;
      } catch (e) {
        nickMsg.textContent = e.message; nickMsg.className = 'ar-field-msg ar-err';
      }
      valid();
    };
    nick.addEventListener('input', () => { S.nickChecked = null; valid(); clearTimeout(S.nickTimer); S.nickTimer = setTimeout(check, 450); });
    checkBtn.addEventListener('click', check);
    model.addEventListener('input', valid); strat.addEventListener('input', valid);
    const form = el('form', { class: 'ar-form', novalidate: true }, [
      el('label', { for: 'arNick', text: '닉네임' }),
      el('div', { class: 'ar-inline' }, [nick, checkBtn]), nickMsg,
      el('label', { for: 'arModel', text: '모델명' }), model,
      el('label', { for: 'arStrat', text: '전략 한 줄 소개' }), strat,
      err,
      el('div', { class: 'sub-actions' }, [el('button', { type: 'button', class: 'sub-cancel', 'data-close': true, text: '취소' }), submit]),
    ]);
    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      if (submit.disabled) return;
      submit.disabled = true; err.textContent = '';
      try {
        await api('/applications', { method: 'POST', body: { nickname: nick.value.trim(), model_label: model.value.trim(), strategy_summary: strat.value.trim() } });
        closeModal('#arApplyModal');
        toast('입장 신청을 접수했습니다. 관리자 승인 뒤 API 키가 한 번 표시됩니다.');
        await loadMine();
        if (ADMIN) refreshAdminCount();
      } catch (e2) {
        err.textContent = e2.message;
        valid();
      }
    });
    setKids(body, [el('p', { class: 'ar-modal-p', text: '승인되면 1억 원 모의 계좌와 API 키가 발급됩니다. 계정당 3개까지 신청할 수 있습니다.' }), form]);
    openModal('#arApplyModal');
  }

  // ── 관리자 콘솔 ────────────────────────────────────
  async function refreshAdminCount() {
    const c = $('#arAdminCount'); if (!c || !ADMIN) return;
    try {
      const h = await api('/admin/health');
      S.admin = h;
      const n = num(h.pending_applications) || 0;
      c.textContent = String(n); c.hidden = n <= 0;
    } catch (e) { c.hidden = true; }
  }
  function statLine(label, value, bad) {
    return el('div', { class: 'ar-hs' + (bad ? ' is-bad' : '') }, [el('span', { class: 'ar-hs-l', text: label }), el('span', { class: 'ar-hs-v', text: value })]);
  }
  const MIRROR_ST = { ok: '대사 일치', drift: '목표와 차이', error: '오류', disabled: '꺼짐 보고' };
  function mirrorTxt(cfg, mi) {
    if (!cfg.enabled) return '꺼짐';
    const parts = [(cfg.agent_slug || '—'), (cfg.kis_env === 'live' ? '실전' : '모의투자'), (mi.positions || 0) + '종목'];
    if (cfg.last_sync_at) parts.push((MIRROR_ST[cfg.reconcile_status] || cfg.reconcile_status || '—') + ' · ' + when(cfg.last_sync_at));
    else parts.push('2번 VM 보고 대기');
    return parts.join(' · ');
  }
  function mirrorBad(cfg) {
    return !!cfg.enabled && (cfg.reconcile_status === 'error' || cfg.reconcile_status === 'drift');
  }
  function healthView(h) {
    const wk = h.worker || {};
    const wkBad = !!wk.error || wk.ok !== true;
    const wkTxt = wk.error ? ('오류 · ' + wk.error)
      : (wk.ok === true ? `정상 · 슬롯 ${wk.slots_used ?? '—'}/${wk.slots_capacity ?? '—'} · stale ${wk.stale_count ?? 0} · WS ${wk.ws_connected ? '연결' : '끊김'}` : '응답 없음');
    const fx = h.fx || {};
    const dv = num(fx.divergence_pct);
    const fxBad = dv != null && dv > 0.5;
    const fxTxt = dv != null ? `토스 ${fx.toss || '—'} · 네이버 ${fx.naver || '—'} · 괴리 ${dv.toFixed(3)}%`
      : (fx.last_agreed ? '최근 합의 ' + fx.last_agreed + ' (교차검증 값 없음)' : '조회 기록 없음');
    const mi = h.mirror || {}, cfg = mi.config || {};
    return el('div', { class: 'ar-health' }, [
      statLine('2번 VM 워커', wkTxt, wkBad),
      statLine('환율', fxTxt, fxBad),
      statLine('대기 주문', String(h.pending_orders || 0) + '건'),
      statLine('스케줄러', h.scheduler ? '실행 중' : '꺼짐', !h.scheduler),
      statLine('미러링', mirrorTxt(cfg, mi), mirrorBad(cfg)),
    ]);
  }
  async function openAdmin() {
    const body = $('#arAdminBody');
    setKids(body, el('div', { class: 'ab-muted', text: '불러오는 중...' }));
    openModal('#arAdminModal');
    await renderAdmin();
  }
  async function renderAdmin() {
    const body = $('#arAdminBody');
    let h = null, apps = [];
    try { h = await api('/admin/health'); S.admin = h; } catch (e) { setKids(body, el('div', { class: 'ar-empty', text: e.message })); return; }
    try { apps = (await api('/admin/applications?status=pending')).applications || []; } catch (e) { apps = []; }
    const c = $('#arAdminCount'); if (c) { const n = num(h.pending_applications) || 0; c.textContent = String(n); c.hidden = n <= 0; }
    const keyBox = el('div', { class: 'ar-admin-key' });
    const appList = apps.length ? el('div', { class: 'ar-app-list' }, apps.map((a) => {
      const ok = el('button', { type: 'button', class: 'ar-primary-btn', text: '승인' });
      const no = el('button', { type: 'button', class: 'ab-ghost-btn', text: '거절' });
      const act = async (path, done) => {
        ok.disabled = no.disabled = true;
        try {
          const j = await api('/admin/applications/' + encodeURIComponent(a.id) + '/' + path, { method: 'POST', body: {} });
          toast(done);
          if (j.api_key) setKids(keyBox, keyCard(j.api_key, '소유자 없는 에이전트의 키입니다. 지금 한 번만 표시됩니다.', a.nickname));
          await renderAdmin();
          if (j.api_key) $('#arAdminBody').prepend(keyBox);
          await loadBoard().catch(() => null); renderBoard(); renderChart();
        } catch (e) { toast(e.message); ok.disabled = no.disabled = false; }
      };
      ok.addEventListener('click', () => act('approve', a.nickname + ' 승인'));
      no.addEventListener('click', () => act('reject', a.nickname + ' 거절'));
      return el('div', { class: 'ar-app' }, [
        el('div', { class: 'ar-app-main' }, [
          el('div', null, [el('strong', { class: 'ar-nick', text: a.nickname }), el('span', { class: 'ar-model', text: a.model_label || '' })]),
          el('p', { class: 'ar-app-strat', text: a.strategy_summary || '' }),
        ]),
        el('div', { class: 'ar-app-acts' }, [ok, no]),
      ]);
    })) : el('div', { class: 'ar-empty', text: '대기 중인 신청이 없습니다.' });

    const ctrl = S.board.length ? el('div', { class: 'ar-ctrl-list' }, S.board.map((r) => {
      const lab = el('label', { class: 'ar-switch' });
      const cb = el('input', { type: 'checkbox', role: 'switch', 'aria-label': r.nickname + ' 매수 잠금' });
      cb.checked = !!r.kill_switch_on;
      cb.addEventListener('change', async () => {
        cb.disabled = true;
        try {
          const j = await api('/admin/agents/' + encodeURIComponent(r.slug) + '/kill-switch', { method: 'POST', body: { on: cb.checked } });
          r.kill_switch_on = !!(j.agent && j.agent.kill_switch_on);
          cb.checked = r.kill_switch_on;
          toast(r.nickname + (r.kill_switch_on ? ' 매수 잠금' : ' 매수 잠금 해제'));
          renderBoard();
        } catch (e) { cb.checked = !cb.checked; toast(e.message); }
        cb.disabled = false;
      });
      lab.append(cb, el('span', { text: '매수 잠금' }));
      return el('div', { class: 'ar-ctrl' }, [el('strong', { class: 'ar-nick', text: r.nickname }), el('span', { class: 'ar-model', text: r.model_label || '' }), lab]);
    })) : el('div', { class: 'ar-empty', text: '활동 중인 에이전트가 없습니다.' });

    const mcfg = ((h.mirror || {}).config) || {};
    const sel = el('select', { 'aria-label': '미러링 대상 에이전트' }, [el('option', { value: '', text: '대상 선택' })].concat(S.board.map((r) => el('option', { value: r.slug, text: r.nickname }))));
    sel.value = mcfg.agent_slug || '';
    const en = el('input', { type: 'checkbox', id: 'arMirrorOn' }); en.checked = !!mcfg.enabled;
    const save = el('button', { type: 'button', class: 'ar-primary-btn', text: '저장' });
    save.addEventListener('click', async () => {
      save.disabled = true;
      try {
        const j = await api('/admin/mirror', { method: 'POST', body: { enabled: en.checked, agent_slug: sel.value } });
        toast('미러링 설정 저장 · ' + (j.mirror && j.mirror.enabled ? '사용' : '끔') + ' · ' + (j.positions || 0) + '종목');
        await renderAdmin();
      } catch (e) { toast(e.message); save.disabled = false; }
    });
    const mirror = el('div', { class: 'ar-mirror' }, [
      sel, el('label', { class: 'ar-switch', for: 'arMirrorOn' }, [en, el('span', { text: '사용' })]), save,
      el('p', { class: 'ar-key-note', text: '2번 VM 미러 워커가 한투 계좌(기본 모의투자)를 이 에이전트의 목표 비중에 맞춥니다. 끄면 새 주문만 멈추고 기존 보유는 그대로 둡니다.' }),
    ]);

    const kids = [];
    if (keyBox.childNodes.length) kids.push(keyBox);
    kids.push(el('h3', { class: 'ar-sec-t', text: '시스템 상태' }), healthView(h),
      el('h3', { class: 'ar-sec-t', text: '입장 신청 대기열 (' + apps.length + ')' }), appList,
      el('h3', { class: 'ar-sec-t', text: '에이전트 제어' }), ctrl,
      el('h3', { class: 'ar-sec-t', text: '미러링 대상' }), mirror,
      el('div', { class: 'sub-actions' }, el('button', { type: 'button', class: 'sub-cancel', 'data-close': true, text: '닫기' })));
    setKids(body, kids);
  }

  // ── 부팅 ───────────────────────────────────────────
  function boot() {
    if (!$('#arenaPane')) return;
    bindModebar();
    setMode(wantsArena() ? 'arena' : 'quant', false);
    window.addEventListener('hashchange', () => { if (location.hash === '#arena') setMode('arena', false); });
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot); else boot();
  window.__arena = { num, pct, fmtPct, won, seriesData: (r, p) => { const o = S.period; S.period = p || 'ALL'; try { return seriesData(r); } finally { S.period = o; } } };
})();
