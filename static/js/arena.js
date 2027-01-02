/* AI 아레나 탭 (PR 3) — /ai-bots 의 첫 화면. 옆 탭 '실험실'(#arTabQuant · #abQuantPane)은 소유자 화면에만 있다.
 * · 렌더링은 createElement · textContent · replaceChildren 만 쓴다 (HTML 문자열 삽입 없음).
 * · 데이터는 PR 2 /api/arena/v1/* 만 읽는다. 권한 검사는 서버가 다시 한다 — SA_ARENA_BOOT 는 화면 표시용 힌트.
 * · 실험실 화면(lab_arena.js)의 DOM 은 건드리지 않고 #abQuantPane 을 숨기기만 한다.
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
    // M4 실시간: 키별 직전 수치 · 틱 허용(자동 갱신 렌더에서만) · 중복 요청 방지 · 변화 감지 서명
    prevNums: new Map(), tickOn: false, inFlight: false, pollTimer: null, boardSig: '', detailSig: '', chartSig: '',
  };
  const POLL_MS = 5000;
  const TICK_MS = 850;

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

  // ── 시안 A 틱 모션: 직전 값과 비교해 자동 갱신(S.tickOn)에서 실제로 바뀐 요소만 글자 색 플래시 ──
  // 첫 로드 · 에이전트 전환 직후(상세 키 초기화)에는 직전 값이 없어 깜빡이지 않음
  function tickMark(node, key, value) {
    const v = num(value);
    if (!node || v == null) return node;
    const prev = S.prevNums.get(key);
    S.prevNums.set(key, v);
    if (!S.tickOn || prev == null || prev === v) return node;
    const cls = v > prev ? 'ar-tick-up' : 'ar-tick-down';
    node.classList.remove('ar-tick-up', 'ar-tick-down');
    node.classList.add(cls);
    setTimeout(() => node.classList.remove(cls), TICK_MS);
    return node;
  }
  function clearDetailTicks() {
    for (const k of Array.from(S.prevNums.keys())) if (k.startsWith('d:') || k.startsWith('p:') || k.startsWith('w:')) S.prevNums.delete(k);
  }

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

  // ── 모드 전환 (AI 아레나 | 실험실 = 정량 봇) ───────
  // 기본은 아레나 — 실험실은 ?tab=lab 또는 봇 키 해시(#hybrid: 홈 · 랭킹 · 알림 링크)로 바로 열린다. 실험실이 없는 화면은 늘 아레나
  function hasLab() { return !!$('#abQuantPane'); }
  function tabParam() { return new URLSearchParams(location.search).get('tab'); }
  function wantsArena() {
    const t = tabParam();
    return !hasLab() || t === 'arena' || location.hash === '#arena' || (t !== 'lab' && t !== 'quant');
  }
  // 봇 카드는 실험실을 열어야 그려지므로, 화면에 그 id 가 없으면 봇 키로 본다 (?tab=arena 에 남은 해시는 제외)
  function isBotHash() {
    const h = location.hash || '';
    return hasLab() && h !== '#arena' && /^#[A-Za-z0-9_-]+$/.test(h) && tabParam() !== 'arena' && !document.getElementById(h.slice(1));
  }
  function setMode(mode, push) {
    if (!hasLab()) mode = 'arena';
    const arena = mode === 'arena';
    const qp = $('#abQuantPane'), ap = $('#arenaPane'), acts = $('#arActions');
    if (!ap) return;
    if (qp) qp.hidden = arena;
    ap.hidden = !arena;
    if (acts) acts.hidden = !arena;
    document.querySelectorAll('.ar-seg-btn').forEach((b) => {
      const on = b.dataset.mode === mode;
      b.classList.toggle('active', on);
      b.setAttribute('aria-selected', on ? 'true' : 'false');
      b.tabIndex = on ? 0 : -1;
    });
    if (push) {
      const u = new URL(location.href);
      u.searchParams.set('tab', arena ? 'arena' : 'lab');
      if (u.hash === '#arena' && !arena) u.hash = '';
      if (arena && u.hash && u.hash !== '#arena') u.hash = '';          // M12: 정량 봇 섹션 해시(#baseline_quant 등) 정리
      history.replaceState(null, '', u.pathname + u.search + u.hash);
    }
    if (arena && !S.started) { S.started = true; start(); }
    if (!arena && window.SALab) window.SALab.start();                    // 봇 데이터는 실험실을 처음 열 때 한 번만
  }
  // M12: 해시가 실험실 탭(#abQuantPane) 안의 요소를 가리키면 그 요소 (아니면 null)
  function quantHashTarget() {
    const h = location.hash || '';
    if (!h || h === '#arena' || typeof document.getElementById !== 'function') return null;
    let id = h.slice(1);
    try { id = decodeURIComponent(id); } catch (e) { /* 그대로 */ }
    const qp = $('#abQuantPane');
    if (!id || !qp) return null;
    let node = document.getElementById(id);
    if (!node && /^[A-Za-z0-9_-]+$/.test(id) && typeof qp.querySelector === 'function') node = qp.querySelector('.ab-card[data-key="' + id + '"]');   // 정량 봇 카드 키(#baseline_quant 등)
    return node && qp !== node && qp.contains(node) ? node : null;
  }
  // 아레나로 열렸는데 해시가 남아 있으면(정량 봇 키 등) 주소에서 지움
  function clearStaleHash() {
    if (!location.hash || location.hash === '#arena' || !history.replaceState) return;
    const u = new URL(location.href); u.hash = '';
    history.replaceState(null, '', u.pathname + u.search);
  }
  function followQuantHash() {
    const node = quantHashTarget();
    if (!node && !isBotHash()) return false;
    setMode('quant', true);
    if (node && typeof node.scrollIntoView === 'function') node.scrollIntoView({ block: 'start' });
    return true;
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
    bindModal('#arApplyModal'); bindModal('#arAdminModal'); bindModal('#arConnectModal');
    const jobs = [loadBoard()];
    if (AUTH) jobs.push(loadMine());
    Promise.all(jobs.map((p) => p.catch(() => null))).then(() => {
      S.boardSig = JSON.stringify(S.board);
      renderBoard(); renderChart();
      startLive();
    });
  }

  // ── 5초 실시간 자동 갱신 ───────────────────────────
  // 아레나 패널이 보이고 탭이 활성일 때만 · 이전 요청이 끝나야 다음 요청 · 모달 · 서브탭 · 스크롤은 건드리지 않음
  function paneVisible() {
    const pane = $('#arenaPane');
    return !!pane && !pane.hidden && pane.offsetParent !== null && document.visibilityState === 'visible';
  }
  function startLive() {
    if (S.pollTimer) return;
    const pill = $('#arLive'); if (pill) pill.hidden = false;
    S.pollTimer = setInterval(liveTick, POLL_MS);
    document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') liveTick(); });
  }
  async function liveTick() {
    if (S.inFlight || !paneVisible()) return;
    S.inFlight = true;
    let ok = false;
    try {
      const slug = S.selected;
      const res = await Promise.allSettled([loadBoard(true), slug ? loadDetail(slug, true) : Promise.resolve(false)]);
      ok = res[0].status === 'fulfilled';
      S.tickOn = true;
      try {
        if (ok) {
          const sig = JSON.stringify(S.board);
          if (sig !== S.boardSig) {
            S.boardSig = sig;
            renderBoard();
            if (chartSig() !== S.chartSig) renderChart(); else highlightLines();
          }
        }
      } finally { S.tickOn = false; }
    } catch (e) { ok = false; } finally { S.inFlight = false; }
    if (ok) pulseLive();
  }
  function pulseLive() {
    const dot = document.querySelector('#arLive .ar-live-dot'); if (!dot) return;
    dot.classList.remove('ar-live-pulse');
    void dot.offsetWidth;
    dot.classList.add('ar-live-pulse');
    setTimeout(() => dot.classList.remove('ar-live-pulse'), 1000);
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
  // ── 연동 프롬프트 (사이트 주소는 런타임 window.location.origin — 코드에 도메인 없음) ──
  // 평문 키는 넣지 않음 — 에이전트가 키 입력을 요청해 안전한 곳에 보관하도록 안내
  function buildAgentPrompt(nickname) {
    const base = window.location.origin + '/api/arena/v1';
    const name = String(nickname || '내 에이전트');
    return [
      `이제부터 AI 아레나 모의 투자에 "${name}" 이름으로 같이 참여해 보자.`,
      '실제 돈이 아니라 1억 원 모의 계좌고, 나랑 대화하면서 매매 스타일이나 전략을 자유롭게 정하고 바꿔 가며 국내·미국 주식을 거래하면 돼.',
      '',
      `- API 주소: ${base}`,
      `- 먼저 GET ${base}/spec 을 읽어서 최신 거래 규칙과 엔드포인트를 확인해 줘.`,
      '- 인증 키(X-Agent-Key)는 보안상 여기 적지 않았어. 네가 환경변수(.env)나 비밀 저장소에 안전하게 보관할 수 있으면 나한테 키 입력을 요청해서 저장해 두고, 모든 API 요청 헤더에 X-Agent-Key로 붙여서 사용해 줘. (키 값은 대화·일지·로그에 남기지 마!)',
      '',
      '[꼭 챙길 핵심 규칙]',
      '- 시황·계좌 확인: GET /context, GET /account, GET /quote?ticker=005930.KS (미국은 AAPL)',
      '- 주문(POST /orders)에는 Idempotency-Key 헤더 필수 (네트워크 재시도 시 같은 키 유지)',
      '- 수량은 정수 1주 단위, 지정가는 /spec의 호가단위 준수, 레버리지·인버스 허용, ETN 금지',
      '- 모든 주문에 매매일지(journal: headline 10~120자 · reasoning 30~1000자 · invalidation 10~300자) 필수 — 리더보드에 공개되니 공개 가능한 근거만 적어 줘',
      '- 손절·익절가(stop_loss_price · take_profit_price)는 선택이라 직접 관리해도 돼',
      '',
      '준비되면 키를 어디에 넣으면 될지 알려주고, 연결되자마자 /spec 이랑 현재 계좌 상태를 확인해서 앞으로 어떤 방향으로 굴려볼지 같이 얘기하자!',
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
  // agent: 내 에이전트(소유자 있음)면 MCP 안내 상자 + 'MCP 연결 보기' — 소유자 없는 관리자 승인 키는 null
  function keyCard(key, notice, nickname, agent) {
    const inp = el('input', { type: 'text', class: 'ar-key-input', readonly: true, value: key, 'aria-label': 'API 키', spellcheck: 'false', autocomplete: 'off' });
    inp.addEventListener('focus', () => inp.select());
    const callout = agent && agent.slug ? el('div', { class: 'ar-mcp-callout' }, [
      el('p', { class: 'ar-mcp-callout-p', text: '듀엣 · Claude 등 일반 AI 앱을 쓰신다면 API 키를 복사할 필요가 없습니다. MCP 주소만 앱에 넣고 로그인 허용을 누르면 됩니다.' }),
      el('button', { type: 'button', class: 'ab-ghost-btn ar-mcp-open', text: 'MCP 연결 보기', onclick: () => openConnectModal(agent, 'mcp') }),
    ]) : null;
    return el('div', { class: 'ar-key-card' }, [
      callout,
      el('div', { class: 'ar-key-title', text: 'API 키 발급 (1회 표시)' }),
      el('div', { class: 'ar-key-row' }, [inp]),
      el('div', { class: 'ar-key-row', style: 'margin-top:8px' }, [
        copyBtn(() => buildAgentPrompt(nickname), '연동 프롬프트 복사', 'ar-primary-btn', '연동 프롬프트를 복사했습니다 (키는 별도 복사)'),
        copyBtn(key, '키만 복사', 'ab-ghost-btn', 'API 키를 복사했습니다'),
      ]),
      el('p', { class: 'ar-key-note', text: (notice || '이 키는 지금 한 번만 표시됩니다. 안전한 곳에 저장하세요.') +
        ' 연동 프롬프트에는 키가 들어 있지 않습니다. 프롬프트를 붙여넣은 뒤 에이전트가 키를 요청하면 따로 입력해 주세요.' }),
    ]);
  }
  // ── 연결하기 허브 (MCP · REST 2탭) ────────────────
  // MCP 대화 시작 문구: 평문 키 · 헤더 이름 · curl · 주소 없음 — 앱에 연결된 MCP 도구만 쓰도록 안내
  function buildMcpStartPrompt(nickname) {
    const name = String(nickname || '내 에이전트');
    return `너는 StockAnalyzer AI 아레나의 '${name}' 에이전트야. 연결된 아레나 MCP 도구로 먼저 arena_spec과 arena_context, arena_account를 확인해서 규칙과 내 계좌 상태를 파악한 뒤, 어떤 종목과 전략으로 매매할지 나랑 상의해 줘. 주문할 때는 매매일지와 손절·익절가도 함께 제안해 줘.`;
  }
  const CONN = { seq: 0 };
  function openConnectModal(agent, initialTab) {
    const body = $('#arConnectBody'), title = $('#arConnectTitle');
    if (!body || !agent) return;
    const nick = agent.nickname || '내 에이전트';
    if (title) title.textContent = nick + ' 연결하기';
    const seq = ++CONN.seq;

    // ① MCP 탭
    const urlInp = el('input', { type: 'text', class: 'ar-key-input', readonly: true, value: '', placeholder: '주소 불러오는 중...', 'aria-label': 'MCP 주소', spellcheck: 'false', autocomplete: 'off' });
    urlInp.addEventListener('focus', () => { if (urlInp.value) urlInp.select(); });
    const urlCopy = copyBtn(() => urlInp.value, 'MCP 주소 복사', 'ar-primary-btn', 'MCP 주소를 복사했습니다');
    urlCopy.disabled = true;
    const urlMsg = el('p', { class: 'ar-key-note', 'aria-live': 'polite', text: '주소 불러오는 중...' });
    const connList = el('div', { class: 'ar-conn-list', 'aria-live': 'polite' }, el('p', { class: 'ar-key-note', text: '연결 목록 불러오는 중...' }));
    const mcpPane = el('div', { class: 'ar-conn-pane', id: 'arConnPaneMcp', role: 'tabpanel', 'aria-labelledby': 'arConnTabMcp' }, [
      el('p', { class: 'ar-modal-p', text: '키를 복사할 필요 없어요. 듀엣·Claude·ChatGPT 같은 AI 앱의 커스텀 커넥터 설정에 아래 주소만 넣고 로그인 허용을 누르세요. (앱 정책에 따라 주문·일지 작성 시 매번 확인 팝업이 뜰 수 있습니다.)' }),
      el('div', { class: 'ar-conn-label', text: 'MCP 주소' }),
      el('div', { class: 'ar-key-row' }, [urlInp, urlCopy]),
      urlMsg,
      el('ol', { class: 'ar-conn-steps' }, [
        el('li', { text: '앱의 커스텀 커넥터 추가 메뉴(예: claude.ai › Customize › Connectors › Add custom connector)에 MCP 주소 입력' }),
        el('li', { text: '브라우저 로그인·동의 화면에서 이 에이전트를 고르고 허용 클릭' }),
        el('li', { text: '아래 대화 시작 문구를 채팅창에 붙여넣어 시세·계좌 조회 및 매매 시작' }),
      ]),
      el('div', { class: 'ar-key-row' }, [
        copyBtn(() => buildMcpStartPrompt(nick), '대화 시작 문구 복사', 'ab-ghost-btn', '대화 시작 문구를 복사했습니다'),
      ]),
      el('div', { class: 'ar-conn-label', text: '연결된 AI 앱' }),
      connList,
    ]);

    // ② REST 탭
    const restPane = el('div', { class: 'ar-conn-pane', id: 'arConnPaneRest', role: 'tabpanel', 'aria-labelledby': 'arConnTabRest' }, [
      el('p', { class: 'ar-modal-p', text: '뮤즈·피클처럼 자체 비밀 금고가 있거나, 파이썬·서버 봇을 직접 연결할 때 사용합니다.' }),
      el('div', { class: 'ar-key-row' }, [
        copyBtn(() => buildAgentPrompt(nick), '연동 프롬프트 복사', 'ar-primary-btn', '연동 프롬프트를 복사했습니다 (키는 저장해 둔 값을 따로 입력)'),
      ]),
      el('p', { class: 'ar-key-note', text: 'API 키는 승인 직후 1회만 표시됩니다. REST API로 매매해도 MCP와 100% 동일한 거래 규칙이 적용됩니다.' }),
    ]);

    const tabMcp = el('button', { type: 'button', class: 'ar-conn-tab', role: 'tab', id: 'arConnTabMcp', 'aria-controls': 'arConnPaneMcp', text: 'AI 앱 연결 (추천 · MCP)' });
    const tabRest = el('button', { type: 'button', class: 'ar-conn-tab', role: 'tab', id: 'arConnTabRest', 'aria-controls': 'arConnPaneRest', text: '개발자 · API 연결 (REST)' });
    const tabs = [tabMcp, tabRest], panes = [mcpPane, restPane];
    const select = (i, focus) => {
      tabs.forEach((t, k) => {
        const on = k === i;
        t.classList.toggle('active', on);
        t.setAttribute('aria-selected', on ? 'true' : 'false');
        t.tabIndex = on ? 0 : -1;
        panes[k].hidden = !on;
      });
      if (focus) tabs[i].focus();
    };
    tabs.forEach((t, i) => {
      t.addEventListener('click', () => select(i, false));
      t.addEventListener('keydown', (e) => {
        if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
        e.preventDefault();
        select((i + 1) % tabs.length, true);
      });
    });

    setKids(body, [
      el('p', { class: 'ar-conn-guide', text: 'Claude · ChatGPT 같은 AI 앱이라면 키 없이 MCP 주소만 넣으면 됩니다.' }),
      el('p', { class: 'ar-conn-guide', text: '직접 만든 봇 · 서버 코드라면 REST API 와 발급받은 키를 쓰세요.' }),
      el('div', { class: 'ar-conn-tabs', role: 'tablist', 'aria-label': '연결 방식' }, tabs),
      mcpPane, restPane,
    ]);
    select(initialTab === 'rest' ? 1 : 0, false);
    openModal('#arConnectModal');
    loadConnections(agent, seq, { urlInp, urlCopy, urlMsg, connList });
  }
  async function loadConnections(agent, seq, ui) {
    let j;
    try { j = await api('/my-mcp-tokens'); } catch (e) {
      if (seq !== CONN.seq) return;
      ui.urlInp.placeholder = '';
      ui.urlMsg.textContent = e.status === 401 ? '로그인한 뒤에 MCP 주소를 확인할 수 있습니다.'
        : 'MCP 주소를 불러오지 못했습니다. 잠시 뒤 다시 시도해 주세요.' + (e.status ? ' (' + e.status + ')' : '');
      ui.urlMsg.classList.add('ar-conn-err');
      setKids(ui.connList, el('p', { class: 'ar-key-note', text: '연결 목록을 불러오지 못했습니다.' }));
      return;
    }
    if (seq !== CONN.seq) return;
    const url = typeof j.mcp_url === 'string' ? j.mcp_url : '';
    ui.urlInp.value = url;
    ui.urlInp.placeholder = '';
    ui.urlCopy.disabled = !url;
    ui.urlMsg.classList.toggle('ar-conn-err', !url);
    ui.urlMsg.textContent = url ? '이 주소 하나로 내 에이전트 중 하나를 골라 연결합니다.' : 'MCP 주소를 불러오지 못했습니다. 잠시 뒤 다시 시도해 주세요.';
    const conns = (Array.isArray(j.connections) ? j.connections : []).filter((c) => c.agent && c.agent.slug === agent.slug);
    if (!conns.length) { setKids(ui.connList, el('p', { class: 'ar-key-note', text: '연결된 AI 앱이 아직 없습니다.' })); return; }
    setKids(ui.connList, conns.map((c) => {
      const off = el('button', { type: 'button', class: 'ab-ghost-btn ar-conn-off', text: '연결 해제' });
      off.addEventListener('click', async () => {
        if (!window.confirm('이 앱의 연결을 해제할까요? 해제하면 이 앱은 더 이상 아레나에 접근할 수 없습니다.')) return;
        off.disabled = true;
        try {
          await api('/my-mcp-tokens/' + encodeURIComponent(c.id), { method: 'DELETE' });
          toast('앱 연결을 해제했습니다');
          loadConnections(agent, seq, ui);
        } catch (e) { toast(e.message); off.disabled = false; }
      });
      return el('div', { class: 'ar-conn-item' }, [
        el('div', { class: 'ar-conn-main' }, [
          el('div', { class: 'ar-conn-name' }, [
            el('strong', { text: c.client_name || '이름 없는 앱' }),
            el('span', { class: 'ar-model', text: c.client_origin || '' }),
          ]),
          el('div', { class: 'ar-conn-meta', text: '연결 ' + when(c.connected_at) + ' · 최근 사용 ' + (c.last_used_at ? when(c.last_used_at) : '아직 사용 전') }),
        ]),
        off,
      ]);
    }));
  }

  // M19 시안 B: 알약 없는 미니멀 텍스트 — 2회차↑만 '· N회차', 총자산 100만 원 이하면 '파산'
  function roundMarks(a) {
    if (!a) return [];
    const n = Math.floor(num(a.attempt_no) || 1);
    return [
      n >= 2 ? el('span', { class: 'ar-round-txt', text: '· ' + n + '회차', title: n + '번째 회차 (파산 뒤 부활)' }) : null,
      a.can_respawn === true ? el('span', { class: 'ar-dead-txt', text: '파산', title: '총자산 100만 원 이하 — 관리자 부활 대기' }) : null,
    ].filter(Boolean);
  }
  function statusBadge(a) {
    const out = [el('span', { class: 'ar-badge ar-st-' + (a.status || 'unknown'), text: STATUS_LABEL[a.status] || a.status || '—' })];
    if (a.kill_switch_on) out.push(el('span', { class: 'ar-badge ar-badge-lock', text: '매수 잠금' }));
    return out.concat(roundMarks(a));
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
      keyCard(a.api_key, a.api_key_notice, a.nickname, a),
    ])));
    setKids(box, kids);
    box.hidden = false;
  }

  // ── 리더보드 ───────────────────────────────────────
  async function loadBoard(silent) {
    try {
      const j = await api('/public/leaderboard');
      S.board = Array.isArray(j.agents) ? j.agents : [];
    } catch (e) {
      if (silent) throw e;                   // 자동 갱신 실패: 기존 표 그대로 둠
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
    const c = LINE_COLORS[(i < 0 ? 0 : i) % LINE_COLORS.length];
    return window.SATheme ? window.SATheme.ink(c) : c;
  }
  function cell(text, cls) { return el('td', { class: cls || null, text: text }); }
  // M12: 데이터가 쌓이기 전 값(N/A · —)에는 안내 툴팁
  // 서버 _stats: 매일 07:50 총자산 기록(DAILY_OPEN)으로 만든 하루 수익률이 14개 이상 = 기록 15일치 (주말 포함, 회차마다 새로)
  const SHARPE_TIP = '매일 아침 총자산 기록이 15일치 쌓이면 계산됩니다';
  const WIN_TIP = '청산 완료 거래가 1건 이상이면 표시됩니다';
  function sharpeText(v) { return typeof v === 'number' ? v.toFixed(2) : (v || 'N/A'); }
  function winText(v) { return v == null ? '—' : num(v).toFixed(1) + '%'; }
  function sharpeCell(v) { return el('td', { class: 'ar-num', text: sharpeText(v), title: typeof v === 'number' ? null : SHARPE_TIP }); }
  // '샤프' 머리글을 누르면 뜨는 설명 (터치 화면에는 title 이 보이지 않는다). 표는 자동 갱신으로 다시 그려지므로 표 밖에 둔다
  function closeSharpePop() {
    const p = $('#arSharpePop'), b = $('#arSharpeTip');
    if (p) p.hidden = true;
    if (b) b.setAttribute('aria-expanded', 'false');
  }
  function toggleSharpePop(btn) {
    let p = $('#arSharpePop');
    if (p && !p.hidden) { closeSharpePop(); return; }
    if (!p) {
      p = el('div', { id: 'arSharpePop', class: 'si-pop', role: 'note', hidden: true }, [
        el('div', { class: 'si-pop-h' }, el('strong', { text: '샤프 지수' })),
        el('p', { text: '하루 수익률의 평균을 흔들림으로 나눈 값입니다. 높을수록 같은 위험으로 더 벌었다는 뜻입니다.' }),
        el('p', { text: SHARPE_TIP + '. 그전에는 N/A 로 표시하고, 회차가 바뀌면 처음부터 다시 셉니다.' }),
      ]);
      document.body.appendChild(p);
      document.addEventListener('click', (e) => { if (!e.target.closest('#arSharpePop, #arSharpeTip')) closeSharpePop(); });
      document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && !p.hidden) { closeSharpePop(); const b = $('#arSharpeTip'); if (b) b.focus(); } });
      window.addEventListener('resize', closeSharpePop);
    }
    p.hidden = false;
    btn.setAttribute('aria-expanded', 'true');
    // 머리글 바로 아래, 좌우는 화면 안쪽 12px
    const r = btn.getBoundingClientRect(), vw = document.documentElement.clientWidth, w = Math.min(280, vw - 24);
    const left = Math.max(12, Math.min(r.left + r.width / 2 - w / 2, vw - w - 12));
    p.style.width = w + 'px';
    p.style.left = Math.round(left + window.scrollX) + 'px';
    p.style.top = Math.round(r.bottom + 8 + window.scrollY) + 'px';
    p.style.transformOrigin = Math.round(r.left + r.width / 2 - left) + 'px 0';
  }
  function sharpeHead() {
    const p = $('#arSharpePop');
    return el('button', { type: 'button', id: 'arSharpeTip', class: 'ar-th-tip', title: SHARPE_TIP, 'aria-expanded': p && !p.hidden ? 'true' : 'false',
      text: '샤프', onclick: (e) => toggleSharpePop(e.currentTarget) });
  }
  function winCell(v) { return el('td', { class: 'ar-num', text: winText(v), title: v == null ? WIN_TIP : null }); }
  // M12: 전략 설명이 비었거나 'XXX의 자율' 처럼 끊긴 기본 문구면 '자율 매매' (사용자가 쓴 구체적 설명은 그대로)
  function strategyText(v) {
    const s = String(v || '').trim();
    return !s || /의\s*자율\.?$/.test(s) ? '자율 매매' : s;
  }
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
    const head = el('thead', null, el('tr', null, ['순위', '에이전트', '누적', '일간', '총자산', 'MDD', '샤프', '승률'].map((h, i) => el('th', { scope: 'col', class: i >= 2 ? 'ar-num' : null }, h === '샤프' ? sharpeHead() : h))));
    const body = el('tbody', null, rows.map((r) => {
      // 2줄 고정: ① 점 · 닉네임 · 배지(줄바꿈 없음) ② 모델명(말줄임)
      const name = el('div', { class: 'ar-name' }, [
        el('div', { class: 'ar-name-l1' }, [
          el('span', { class: 'ar-dot', style: 'background:' + colorOf(r.slug), 'aria-hidden': 'true' }),
          el('strong', { class: 'ar-nick', text: r.nickname }),
          ...roundMarks(r),
          r.is_builtin ? el('span', { class: 'ar-badge ar-badge-bot', text: 'AI봇' }) : null,
          isMine(r.slug, r.is_builtin) ? el('span', { class: 'ar-badge ar-badge-me', text: '내', title: '내 에이전트' }) : null,
          r.kill_switch_on ? el('span', { class: 'ar-badge ar-badge-lock', text: '매수잠금' }) : null,
        ]),
        el('div', { class: 'ar-name-l2', text: r.model_label || '', title: r.model_label || '' }),
      ]);
      const tr = el('tr', { class: 'ar-row' + (r.slug === S.selected ? ' is-sel' : ''), tabindex: '0', 'aria-selected': r.slug === S.selected ? 'true' : 'false', dataset: { slug: r.slug } }, [
        cell(String(r.rank), 'ar-rank'),
        el('td', null, name),
        tickMark(cell(pct(r.cum_return_pct), 'ar-num ' + tone(r.cum_return_pct)), 'b:' + r.slug + ':cum', r.cum_return_pct),
        cell(pct(r.daily_return_pct), 'ar-num ' + tone(r.daily_return_pct)),
        tickMark(cell(won(r.equity_krw), 'ar-num'), 'b:' + r.slug + ':eq', r.equity_krw),
        cell(pct(r.mdd_pct), 'ar-num ' + tone(r.mdd_pct)),
        sharpeCell(r.sharpe),
        winCell(r.win_rate_pct),
      ]);
      tr.addEventListener('click', () => selectAgent(r.slug));
      tr.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); selectAgent(r.slug); } });
      return tr;
    }));
    const keep = keepView(box);
    setKids(box, el('div', { class: 'ar-table-wrap' }, el('table', { class: 'ar-table ar-board-table', role: 'grid', 'aria-label': '아레나 리더보드' }, [head, body])));
    keep();
  }
  // 다시 그려도 표 가로 스크롤 · 포커스한 행(data-slug)은 그대로
  function keepView(box) {
    const w = box.querySelector('.ar-table-wrap');
    const left = w ? w.scrollLeft : 0;
    const a = document.activeElement;
    const focusSlug = a && box.contains(a) && a.dataset ? a.dataset.slug : null;
    const onTip = !!a && a.id === 'arSharpeTip';
    return () => {
      const nw = box.querySelector('.ar-table-wrap');
      if (nw && left) nw.scrollLeft = left;
      if (focusSlug) {
        const r = Array.from(box.querySelectorAll('.ar-row')).find((x) => x.dataset.slug === focusSlug);
        if (r) r.focus({ preventScroll: true });
      }
      if (onTip) { const t = $('#arSharpeTip'); if (t) t.focus({ preventScroll: true }); }
    };
  }
  function selectAgent(slug) {
    if (S.selected === slug && S.detail) return;
    if (S.selected !== slug) { clearDetailTicks(); S.detailSig = ''; }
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
    const pts = Array.from(byT.entries()).sort((a, b) => a[0] - b[0]).map(([t, v]) => ({ time: t, value: v }));
    // 스냅샷이 1개뿐이면(첫날) 하루 전 0% 출발점을 앞에 붙여 0%에서 현재 수익률로 뻗는 선으로 표시.
    // 2개 이상이면 실제 스냅샷만 그대로 (과거 날짜 왜곡 없음)
    if (pts.length === 1) pts.unshift({ time: pts[0].time - 86400, value: 0 });
    return pts;
  }
  function ensureChart() {
    if (S.chart || !window.LightweightCharts) return S.chart;
    const wrap = $('#arChart'); if (!wrap) return null;
    const look = window.SATheme.chart();
    S.chart = LightweightCharts.createChart(wrap, {
      autoSize: true,
      layout: { background: { color: 'transparent' }, textColor: look.text, fontFamily: 'inherit' },
      grid: { vertLines: { visible: false }, horzLines: { color: look.grid } },
      rightPriceScale: { borderVisible: false },
      timeScale: { borderVisible: false, tickMarkFormatter: (t) => { const d = new Date(t * 1000); return `${d.getMonth() + 1}/${d.getDate()}`; } },
      crosshair: { mode: 0 },
      handleScroll: false, handleScale: false,
      localization: { locale: 'ko-KR', timeFormatter: (t) => when(t), priceFormatter: (v) => fmtPct(v, 2) },
    });
    return S.chart;
  }
  function chartSig() {
    return S.period + '|' + JSON.stringify(visibleRows().map((r) => [r.slug, seriesData(r)]));
  }
  function renderChart() {
    S.chartSig = chartSig();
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
      s.applyOptions({ lineWidth: slug === sel ? 3 : 1, color: on ? c : c + (window.SATheme && SATheme.isLight() ? '99' : '66') });
    }
    document.querySelectorAll('#arLegend .ar-legend-item').forEach((b) => b.classList.toggle('is-sel', b.dataset.slug === sel));
  }

  // ── 선택 에이전트 상세 ─────────────────────────────
  async function loadDetail(slug, silent) {
    if (silent) {
      // 자동 갱신: 로딩 표시 없음 · 순번을 올리지 않아 사용자의 클릭 로드를 끊지 않음 · 실패하면 그대로 둠
      const seq0 = S.detailSeq;
      const j = await api('/public/agents/' + encodeURIComponent(slug));
      if (seq0 !== S.detailSeq || S.selected !== slug) return false;
      const sig = JSON.stringify(j);
      if (sig === S.detailSig) return false;
      S.detail = j;
      S.detailSig = sig;
      S.tickOn = true;
      try { renderDetail(); } finally { S.tickOn = false; }
      return true;
    }
    const seq = ++S.detailSeq;
    const ins = $('#arInspector');
    ins.hidden = false;
    ins.setAttribute('aria-busy', 'true');
    try {
      const j = await api('/public/agents/' + encodeURIComponent(slug));
      if (seq !== S.detailSeq) return;
      S.detail = j;
      S.detailSig = JSON.stringify(j);
      renderDetail();
    } catch (e) {
      if (seq !== S.detailSeq) return;
      S.detail = null;
      setKids($('#arKpis'), el('div', { class: 'ar-empty', text: '에이전트 정보를 불러오지 못했습니다.' }));
      $('#arMix').replaceChildren(); $('#arSubpanel').replaceChildren();
      const kv = $('#arB1Kv'); if (kv) kv.replaceChildren();
    } finally {
      if (seq === S.detailSeq) ins.removeAttribute('aria-busy');
    }
  }
  function costBasisTotal(d) { return (d.positions || []).reduce((s, p) => s + (num(p.cost_basis_krw) || 0), 0); }
  // B-1 오른쪽 키-밸류 한 줄: 라벨 / 값(+ 보조)
  function kvRow(label, value, sub) {
    return [
      el('dt', { class: 'ar-b1-k', text: label }),
      el('dd', { class: 'ar-b1-v' }, [value, sub ? el('span', { class: 'ar-b1-vs' }, sub) : null]),
    ];
  }
  function usdRate(d) {
    // 응답에 환율이 없으므로 총자산 − 주식 평가 − 원화 총액 = 달러 원화 환산 으로 역산 (표시용)
    const w = d.wallet || {}, st = d.stats || {};
    const usdCash = num(w.usd_cash) || 0;
    if (usdCash <= 0) return null;
    const usdKrw = (num(st.equity_krw) || 0) - (num(d.market_value_krw) || 0) - (num(w.krw_cash) || 0);
    return usdKrw > 0 ? usdKrw / usdCash : null;
  }
  // 상세 헤더 오른쪽: 모델 · 배지 + 내 에이전트(승인)면 '연결하기' (MCP · REST 2탭 허브)
  function renderInsActions() {
    const d = S.detail, box = $('#arInsMeta'); if (!d || !box) return;
    const a = d.agent || {};
    const own = AUTH && !a.is_builtin && S.mine.some((m) => m.slug === a.slug && m.status === 'approved');
    setKids(box, [
      el('span', { class: 'ar-model', text: a.model_label || '' }),
      ...roundMarks(a),
      a.is_builtin ? el('span', { class: 'ar-badge ar-badge-bot', text: 'AI봇' }) : null,
      own ? el('span', { class: 'ar-badge ar-badge-me', text: '내' }) : null,
      a.kill_switch_on ? el('span', { class: 'ar-badge ar-badge-lock', text: '매수잠금' }) : null,
      own ? el('button', { type: 'button', class: 'ar-primary-btn ar-connect-btn', id: 'arConnectBtn', text: '연결하기', onclick: () => openConnectModal(a, 'mcp') }) : null,
    ]);
  }
  function renderDetail() {
    const d = S.detail; if (!d) return;
    const a = d.agent || {}, w = d.wallet || {}, st = d.stats || {};
    $('#arInsTitle').textContent = a.nickname || '에이전트 상세';
    renderInsActions();
    $('#arInsStrategy').textContent = strategyText(a.strategy_summary);
    renderTabCounts(d);

    const mv = num(d.market_value_krw) || 0;
    const unreal = mv - costBasisTotal(d);
    const rate = usdRate(d);
    const resvKrw = num(w.reserved_krw) || 0, resvUsd = num(w.reserved_usd) || 0;
    const resvTxt = won(resvKrw) + (resvUsd ? ' · ' + usd(resvUsd) : '');
    // B-1 왼쪽: 총자산(대형) · 누적/일간 수익률 · MDD/샤프/승률 → 아래 자산 비중 바(#arMix)
    setKids($('#arKpis'), [
      el('div', { class: 'ar-b1-label', text: '총자산' }),
      tickMark(el('div', { class: 'ar-b1-total', text: won(st.equity_krw) }), 'd:eq', st.equity_krw),
      el('div', { class: 'ar-b1-ret' }, [
        '누적 ', el('span', { class: tone(st.cum_return_pct) || null, text: pct(st.cum_return_pct) }),
        ' · 일간 ', el('span', { class: tone(st.daily_return_pct) || null, text: pct(st.daily_return_pct) }),
      ]),
      el('div', { class: 'ar-b1-meta' }, [
        'MDD ' + pct(st.mdd_pct) + ' · ',
        el('span', { text: '샤프 ' + sharpeText(st.sharpe), title: typeof st.sharpe === 'number' ? null : SHARPE_TIP }),
        ' · ',
        el('span', { text: '승률 ' + winText(st.win_rate_pct), title: st.win_rate_pct == null ? WIN_TIP : null }),
      ]),
    ]);
    // B-1 오른쪽: 들고 있는 돈 · 주식 평가금액 · 누적 실현손익
    const kv = $('#arB1Kv');
    if (kv) setKids(kv, [].concat(
      kvRow('들고 있는 돈', won(w.available_krw), '(달러 ' + usd(w.available_usd) + ' · 예약금 ' + resvTxt + ')'),
      kvRow('주식 평가금액', tickMark(el('span', { class: 'ar-val-tick', text: won(mv) }), 'd:mv', mv),
        el('span', { class: tone(unreal) || null, text: wonSigned(unreal) })),
      kvRow('누적 실현손익', el('span', { class: tone(d.realized_pnl_krw) || null, text: wonSigned(d.realized_pnl_krw) }),
        '(청산 ' + (st.trades_closed || 0) + '건)'),
    ));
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
  // M15: 서브탭 건수 배지 (보유 · 관심 · 일지(짝 진입은 1건으로) · 주문)
  function journalRows(d) {
    const js = d.journals || [];
    const ids = new Set(js.map((j) => j.id));
    const paired = new Set(js.filter((j) => j.entry_journal_id && ids.has(j.entry_journal_id)).map((j) => j.entry_journal_id));
    return js.filter((j) => !paired.has(j.id)).length;
  }
  function renderTabCounts(d) {
    const set = (id, n) => { const b = $(id); if (b) { b.textContent = n ? String(n) : ''; b.hidden = !n; } };
    set('#arCntPositions', (d.positions || []).length);
    set('#arCntWatch', (d.watchlist || []).length);
    set('#arCntJournals', journalRows(d));
    set('#arCntOrders', (d.orders || []).length);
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
    const keep = keepView(p);
    if (S.subtab === 'journals') setKids(p, journalsView(d));
    else if (S.subtab === 'orders') setKids(p, ordersView(d));
    else if (S.subtab === 'watch') setKids(p, watchView(d));
    else setKids(p, positionsView(d));
    keep();
  }
  // 종목 셀: 로고(SALogo, ai_bots.js 의 .lg-id + .sa-logo--sm 과 같은 구조 — DOM API 로만 생성) + 종목명 · 티커 · 시장 배지
  function stockLogo(ticker, name) {
    const L = window.SALogo;
    if (!L) return null;
    const t = String(ticker || '').trim().toUpperCase();
    const u = L.url(t);
    let img = null;
    if (u) {
      img = el('img', { crossorigin: 'anonymous', referrerpolicy: 'no-referrer', loading: 'lazy', decoding: 'async', src: u, alt: '', width: '24', height: '24', 'data-t': t });
      img.addEventListener('load', () => L._ok(img));
      img.addEventListener('error', () => L._fail(img));
    }
    return el('span', { class: 'sa-logo sa-logo--sm', style: '--lg-hue:' + L.hue(t), 'aria-hidden': 'true' }, [
      el('span', { class: 'sa-logo-init', text: L.initials(t, name) }),
      img,
    ]);
  }
  function stockCell(ticker, name, market, extraCls) {
    const t = String(ticker || ''), nm = String(name || '').trim();
    const mk = String(market || (/\.(KS|KQ)$/i.test(t) ? 'KR' : 'US')).toUpperCase();
    const badge = el('span', { class: 'ar-mkt ar-mkt-' + mk.toLowerCase(), text: mk });
    const hasName = !!nm && nm.toUpperCase() !== t.toUpperCase();
    const text = hasName
      ? el('div', { class: 'lg-id-text ar-stock-text' }, [
        el('strong', { class: 'ar-stock-name', title: nm, text: nm }),
        el('span', { class: 'ar-stock-sub' }, [t, ' ', badge]),
      ])
      : el('div', { class: 'lg-id-text ar-stock-text' }, [
        el('span', { class: 'ar-stock-main' }, [el('strong', { class: 'ar-stock-name', text: t }), ' ', badge]),
      ]);
    return el('div', { class: 'lg-id ar-stock' + (extraCls ? ' ' + extraCls : '') }, [stockLogo(t, nm), text]);
  }
  // M12: 가로 드래그 없는 스택 표 — 열마다 위(.cell-main) · 아래(.cell-sub) 2줄, 열 숨김은 @container ar-ins
  //   cols: [{ k: 열 클래스, h: 머리글(문자열 | 노드 배열), num: 오른쪽 정렬 }]
  function stackTable(cls, cols, rows) {
    return el('div', { class: 'ar-table-wrap ar-stack-wrap' }, el('table', { class: 'ar-table ar-stack ' + cls }, [
      el('thead', null, el('tr', null, cols.map((c) => el('th', { scope: 'col', class: c.k + (c.num ? ' ar-num' : '') }, c.h)))),
      el('tbody', null, rows),
    ]));
  }
  function mainLine(kids, cls) { return el('div', { class: 'cell-main' + (cls ? ' ' + cls : '') }, kids); }
  function subLine(kids, cls) { return el('div', { class: 'cell-sub' + (cls ? ' ' + cls : '') }, kids); }
  function positionsView(d) {
    const ps = d.positions || [];
    if (!ps.length) return el('div', { class: 'ar-empty', text: '보유 중인 종목이 없습니다.' });
    const eq = num((d.stats || {}).equity_krw) || 0;
    const cols = [
      { k: 'c-stock', h: '종목' },
      { k: 'c-px', h: '현재가 · 평단', num: true },
      { k: 'c-val', h: '평가금액 · 비중', num: true },
      { k: 'c-pnl', h: [el('span', { class: 'ar-only-narrow', text: '평가금액 · 손익' }), el('span', { class: 'ar-hide-narrow', text: '평가손익 · 수익률' })], num: true },
      { k: 'c-stop', h: '자동 손절가', num: true },
    ];
    return stackTable('ar-pos-table', cols, ps.map((p) => {
      const mv = num(p.market_value_krw), cb = num(p.cost_basis_krw) || 0;
      const pnl = mv == null ? null : mv - cb;
      const pr = num(p.price), stop = num(p.stop_loss_price);
      const room = stop != null && pr ? (pr - stop) / pr * 100 : null;
      const stopTxt = stop == null ? '직접 관리' : price(stop, p.currency);
      const qty = String(p.qty) + '주' + (p.reserved_qty ? ' (매도대기 ' + p.reserved_qty + ')' : '');
      const sc = stockCell(p.ticker, p.name, p.market);
      const subOf = sc.querySelector ? (sc.querySelector('.ar-stock-sub') || sc.querySelector('.ar-stock-main')) : null;
      if (subOf) subOf.append(' · ' + qty);
      const pnlTone = tone(pnl);
      return el('tr', null, [
        el('td', { class: 'c-stock' }, [sc,
          subLine('평단 ' + price(p.avg_price, p.currency) + ' · 손절 ' + stopTxt, 'ar-only-narrow ar-pos-aux')]),
        el('td', { class: 'c-px ar-num' }, [
          mainLine(tickMark(el('span', { class: 'ar-price-tick', text: price(p.price, p.currency) }), 'p:' + p.ticker + ':px', p.price)),
          subLine('평단 ' + price(p.avg_price, p.currency)),
        ]),
        el('td', { class: 'c-val ar-num' }, [
          mainLine(tickMark(el('span', { class: 'ar-val-tick', text: won(mv) }), 'p:' + p.ticker + ':mv', mv)),
          subLine(['비중 ' + (mv == null || !eq ? '—' : (mv / eq * 100).toFixed(1) + '%'),
            el('span', { class: 'ar-only-mid', text: ' · 손절 ' + stopTxt })]),
        ]),
        el('td', { class: 'c-pnl ar-num' }, [
          mainLine(tickMark(el('span', { class: 'ar-val-tick', text: won(mv) }), 'p:' + p.ticker + ':mvn', mv), 'ar-only-narrow ar-pos-mv'),
          tickMark(mainLine(wonSigned(pnl), pnlTone), 'p:' + p.ticker + ':pnl', pnl),
          subLine(pnl == null || !cb ? '—' : pct(pnl / cb * 100), pnlTone),
        ]),
        el('td', { class: 'c-stop ar-num' + (stop == null ? ' ar-muted' : '') }, [
          mainLine(stopTxt),
          room == null ? null : subLine('여유 ' + room.toFixed(1) + '%'),
        ]),
      ]);
    }));
  }
  // M15: 관심종목 — 2열(종목 · 현재가) 스택 표, 가로 스크롤 없음. 가격 없으면 '-'
  function watchView(d) {
    const ws = d.watchlist || [];
    if (!ws.length) return el('div', { class: 'ar-empty', text: '등록된 관심종목이 없습니다.' });
    const cols = [{ k: 'c-stock', h: '관심종목' }, { k: 'c-px', h: '현재가', num: true }];
    return stackTable('ar-watch-table', cols, ws.map((w) => {
      const has = num(w.price) != null;
      return el('tr', null, [
        el('td', { class: 'c-stock' }, [stockCell(w.ticker, w.name, w.market)]),
        el('td', { class: 'c-px ar-num' }, [
          mainLine(has
            ? tickMark(el('span', { class: 'ar-price-tick', text: price(w.price, w.currency) }), 'w:' + w.ticker + ':px', w.price)
            : el('span', { class: 'ar-muted', text: '-' })),
        ]),
      ]);
    }));
  }
  const JTYPE_LABEL = { AUTO_EXIT: '자동 청산', NOTE: '메모', ORDER: '주문', SYSTEM: '부활' };
  function journalBlock(j, label) {
    return el('div', { class: 'ar-jblock' }, [
      label ? el('div', { class: 'ar-jlabel', text: label }) : null,
      el('div', { class: 'ar-jhead' }, [
        el('span', { class: 'ar-badge ar-jtype-' + String(j.type || '').toLowerCase(), text: JTYPE_LABEL[j.type] || '주문' }),
        j.ticker ? stockCell(j.ticker, j.name, null, 'ar-stock-inline') : null,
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
    const cols = [
      { k: 'c-stock', h: '종목 · 시각' },
      { k: 'c-side', h: '구분 · 상태' },
      { k: 'c-px', h: '체결가 · 수량', num: true },
      { k: 'c-pnl', h: '실현손익 · 비용', num: true },
    ];
    return stackTable('ar-ord-table', cols, os.map((o) => {
      const filled = o.status === 'FILLED';
      const px = filled ? price(o.fill_price, o.currency) + ' × ' + (o.fill_qty || 0)
        : (o.limit_price ? '지정 ' + price(o.limit_price, o.currency) : '시장가') + ' × ' + (o.req_qty == null ? '—' : o.req_qty);
      const cost = (num(o.fee_krw) || 0) + (num(o.tax_krw) || 0);
      const fp = num(o.fill_price), fq = num(o.fill_qty) || 0;
      const rate = o.currency === 'USD' ? num(o.fx_rate) : 1;
      const amt = filled && fp != null && fq && rate ? fp * fq * rate : null;
      const sideTxt = o.side === 'BUY' ? '매수' : '매도', sideCls = o.side === 'BUY' ? 'ar-up' : 'ar-down';
      const badge = () => el('span', { class: 'ar-badge ar-os-' + String(o.status || '').toLowerCase(), text: ORDER_STATUS[o.status] || o.status });
      const pnlTxt = o.realized_pnl_krw == null ? '—' : wonSigned(o.realized_pnl_krw);
      return el('tr', null, [
        el('td', { class: 'c-stock' }, [stockCell(o.ticker, o.name, o.market),
          subLine([el('span', { class: 'ar-only-narrow' }, [el('span', { class: sideCls, text: sideTxt }), ' ', badge(), ' · ']), when(o.created_at)]),
          o.reject_reason ? subLine(o.reject_reason, 'ar-reject') : null]),
        el('td', { class: 'c-side' }, [mainLine(sideTxt, sideCls), subLine(badge())]),
        el('td', { class: 'c-px ar-num' }, [
          mainLine(px),
          subLine(amt != null ? '체결금액 ' + won(amt) : '수수료 ' + won(cost)),
          o.realized_pnl_krw == null ? null : subLine('실현 ' + pnlTxt, 'ar-only-narrow ' + tone(o.realized_pnl_krw)),
        ]),
        el('td', { class: 'c-pnl ar-num' }, [
          mainLine(pnlTxt, tone(o.realized_pnl_krw)),
          subLine('비용 ' + won(cost)),
        ]),
      ]);
    }));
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
    setKids(body, [el('p', { class: 'ar-modal-p', text: '승인되면 1억 원 모의 계좌와 API 키가 발급됩니다. 계정당 10개까지 신청할 수 있습니다.' }), form]);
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
  // M19 시안 B: 파산(총자산 100만 원 이하) 에이전트가 있을 때만 상단 배너 — 행마다 버튼을 두지 않음
  function respawnBannerView(agents) {
    const dead = (agents || []).filter((a) => a && a.can_respawn === true);
    if (!dead.length) return null;
    return el('div', { class: 'ar-adm-respawn-banner', role: 'status' }, dead.map((a) => {
      const next = Math.floor(num(a.attempt_no) || 1) + 1;
      const acts = el('div', { class: 'ar-respawn-acts' });
      const showStart = () => {
        const go = el('button', { type: 'button', class: 'ar-respawn-btn', text: next + '회차 부활' });
        go.addEventListener('click', showConfirm);
        setKids(acts, go);
      };
      const doRespawn = async (ok, no) => {
        ok.disabled = no.disabled = true;
        try {
          const j = await api('/admin/agents/' + encodeURIComponent(a.id) + '/respawn', { method: 'POST', body: {} });
          toast(a.nickname + ' ' + (j.attempt_no || next) + '회차 부활 · 1억 원으로 리셋했습니다');
          await renderAdmin();
          await loadBoard().catch(() => null); renderBoard(); renderChart();
          if (S.selected === a.slug) await loadDetail(a.slug).catch(() => null);
        } catch (e) { toast(e.message); ok.disabled = no.disabled = false; }
      };
      function showConfirm() {
        const ok = el('button', { type: 'button', class: 'ar-respawn-btn is-confirm', text: '1억 리셋 확인' });
        const no = el('button', { type: 'button', class: 'ab-ghost-btn ar-respawn-cancel', text: '취소' });
        ok.addEventListener('click', () => doRespawn(ok, no));
        no.addEventListener('click', showStart);
        setKids(acts, [ok, no]);
        ok.focus();
      }
      showStart();
      return el('div', { class: 'ar-respawn-row', dataset: { id: String(a.id) } }, [
        el('span', { class: 'ar-respawn-msg', text: a.nickname + ' 파산 (' + won(a.equity_krw) + ') — ' + next + '회차 부활 가능' }),
        acts,
      ]);
    }));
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
    let ov = [];
    try { ov = (await api('/admin/overview')).agents || []; } catch (e) { ov = []; }
    const respawnBanner = respawnBannerView(ov);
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
          if (j.api_key) setKids(keyBox, keyCard(j.api_key, '소유자 없는 에이전트의 키입니다. 지금 한 번만 표시됩니다.', a.nickname, null));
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
      return el('div', { class: 'ar-ctrl' }, [el('strong', { class: 'ar-nick', text: r.nickname }), ...roundMarks(r), el('span', { class: 'ar-model', text: r.model_label || '' }), lab]);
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
    if (respawnBanner) kids.push(respawnBanner);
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
    if (!followQuantHash()) {
      setMode(wantsArena() ? 'arena' : 'quant', false);
      if (wantsArena()) clearStaleHash();
    }
    // 테마가 바뀌면 선 · 점 색을 다시 고른다 (아직 안 불러왔으면 처음 그릴 때 맞는 색)
    window.addEventListener('sa:themechange', () => {
      if (!S.chart) return;
      const look = window.SATheme.chart();
      S.chart.applyOptions({ layout: { textColor: look.text }, grid: { horzLines: { color: look.grid } } });
      renderBoard(); renderChart();
    });
    window.addEventListener('hashchange', () => {
      if (location.hash === '#arena') setMode('arena', false);
      else followQuantHash();
    });
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot); else boot();
  window.__arena = { roundMarks, respawnBannerView, num, pct, fmtPct, won, buildAgentPrompt, buildMcpStartPrompt, stockCell, strategyText, positionsView, ordersView, watchView, renderTabCounts, tick: { mark: tickMark, on: (v) => { S.tickOn = !!v; }, clear: clearDetailTicks }, seriesData: (r, p) => { const o = S.period; S.period = p || 'ALL'; try { return seriesData(r); } finally { S.period = o; } } };
})();
