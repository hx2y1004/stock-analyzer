/* 헤더 알림 종 + 신호 알림 설정 + 관심종목 (모든 페이지 공통)
 * - 종(#notifyBell)은 로그인 상태일 때 서버가 그려 둔다. 여기서 안 읽은 개수와 목록을 채운다.
 * - window.SAWatch: 관심종목 조회·추가·삭제 (분석 페이지의 ☆ 버튼, 메인의 '관심종목' 탭이 사용)
 */
(function () {
  const POLL_MS = 60000;
  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  async function api(url, opts) {
    const r = await fetch(url, Object.assign({ headers: { 'Content-Type': 'application/json' } }, opts || {}));
    if (r.status === 401) throw Object.assign(new Error('login'), { code: 401 });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(data.error || '요청 실패');
    return data;
  }

  // 일부 기기 글꼴에 없는 ✕ 문자가 ☒ 처럼 깨져 보여 SVG 로 그린다
  const ICON_X = '<svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true" focusable="false">' +
    '<path d="M18 6 6 18M6 6l12 12" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" fill="none"/></svg>';

  // 회사 로고는 static/js/logo.js (window.SALogo · renderStockLogo) — 이 파일보다 먼저 불러온다

  function fmtPx(v, cur) {
    if (v == null) return '—';
    return cur === 'KRW' ? Math.round(v).toLocaleString('ko-KR') + '원'
      : '$' + Number(v).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }

  function ago(iso) {
    if (!iso) return '';
    const s = (Date.now() - new Date(iso).getTime()) / 1000;
    if (s < 60) return '방금';
    if (s < 3600) return Math.floor(s / 60) + '분 전';
    if (s < 86400) return Math.floor(s / 3600) + '시간 전';
    return Math.floor(s / 86400) + '일 전';
  }

  // ── 종 ──────────────────────────────────────────────────────────────────
  let bell, badge, panel, pollTimer;

  function setBadge(n) {
    if (!badge) return;
    badge.textContent = n > 99 ? '99+' : String(n);
    badge.classList.toggle('hidden', !n);
    bell.setAttribute('aria-label', n ? `알림 ${n}개 안 읽음` : '알림');
    if (typeof setCountPill === 'function' && panel) setCountPill(n);
  }

  async function refreshCount() {
    try {
      const d = await api('/api/notifications?limit=0');
      setBadge(d.unread || 0);
    } catch (e) {
      if (e.code === 401 && bell) bell.closest('.notify-wrap').classList.add('hidden');
    }
  }

  function startPolling() {
    clearInterval(pollTimer);
    pollTimer = setInterval(() => { if (!document.hidden) refreshCount(); }, POLL_MS);
    document.addEventListener('visibilitychange', () => { if (!document.hidden) refreshCount(); });
  }

  // ── 알림 센터: 배경 딤 + PC 우측 드로어 / 모바일 바텀시트 (위치 계산 없음 — CSS 고정 배치) ──
  const ICON_GEAR = '<svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true" focusable="false"><circle cx="12" cy="12" r="3" fill="none" stroke="currentColor" stroke-width="1.8"/>' +
    '<path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/></svg>';
  // 표시용 정리: 제목 · 본문의 이모지는 화면에서만 뗀다 (DB 원본 문자열은 그대로)
  const noEmoji = (s) => String(s == null ? '' : s).replace(/[\p{Extended_Pictographic}️‍]/gu, '').replace(/\s{2,}/g, ' ').trim();
  // 수익률(+X.XX% / -X.XX%)만 한국식 색 강조 — esc 뒤에 감싼다
  const pctHi = (s) => esc(s).replace(/([+\-−]\d+(?:[.,]\d+)?%)/g, (m) => `<b class="ni-pct ${m[0] === '+' ? 'up' : 'down'}">${m}</b>`);
  const EXIT_LABELS = ['RS 순위 이탈 청산', '지수 120일선 이탈 청산', '20일 저점 이탈 청산', '20일선 이탈 청산', '보유 기간 만료', '트레일링 스탑', '목표가 도달', '추세 이탈', 'AI 악재 감지', '손절'];
  const NF_TABS = [['all', '전체'], ['bot', 'AI 봇'], ['trend', '추세'], ['disc', '공시·수주']];
  // 추세 셋업 장 마감 알림 (services/trend_alerts.py): kind → [배지 색, 배지 이름] — 제목 앞의 같은 말은 화면에서 뗀다
  // trend_warn(꺾임 직전)은 sa-v285 부터 보내지 않는다. 그 전에 받은 알림은 그때 기준(20일선) 이름 그대로 보여 준다
  const TREND_KINDS = { trend_entry: ['up', '막 진입'], trend_warn: ['amber', '꺾임 직전'], trend_exit: ['down', '50일선 이탈'] };
  const TREND_TITLE = /^추세 (막 진입|50일선 이탈|진입 적기|꺾임 직전|이탈 임박) · /;
  // 종류 → 시맨틱 배지(tone: up 빨강 · down 파랑 · amber 앰버 · slate 중립) + 필터 분류 + 정제된 제목 · 본문
  function classify(n) {
    let title = noEmoji(n.title), body = noEmoji(n.body), tag = '';
    const m = title.match(/^\[([^\]]+)\]\s*(.*)$/);
    if (m) { tag = m[1].trim(); title = m[2]; }
    const k = n.kind;
    if (k === 'signal_new') return { cat: 'bot', tone: 'up', badge: '매수 신호', title: title.replace(/\s*매수 신호$/, ''), body };
    if (k === 'signal_exit') {
      const L = EXIT_LABELS.find((l) => title.endsWith(' ' + l));
      if (L) title = title.slice(0, -(L.length + 1));
      return { cat: 'bot', tone: 'down', badge: L === '손절' ? '손절' : '청산', title, body: L && L !== '손절' ? `${L} · ${body}` : body };
    }
    if (k === 'signal_cancel') return { cat: 'bot', tone: 'slate', badge: '신호 취소', title: title.replace(/\s*신호 취소$/, ''), body };
    if (k === 'rule_trade') return { cat: 'bot', tone: 'slate', badge: '봇 매매', title, body };
    if (k === 'bot_risk') return { cat: 'bot', tone: 'slate', badge: '봇 리스크', title, body };
    if (TREND_KINDS[k]) {
      const t = title.match(TREND_TITLE);
      return { cat: 'trend', tone: TREND_KINDS[k][0], badge: t ? t[1] : TREND_KINDS[k][1], title: title.replace(TREND_TITLE, ''), body };
    }
    if (k === 'disclosure') return { cat: 'disc', tone: 'amber', badge: tag || '공시', title, body };
    if (k === 'paper_exit') {
      const loss = /손절/.test(tag + title);
      return { cat: 'other', tone: loss ? 'down' : 'up', badge: loss ? '자동 손절' : '자동 익절', title, body };
    }
    if (k === 'stock_alert') return { cat: 'other', tone: /공시|내부자|계약|수주/.test(title) ? 'amber' : 'slate', badge: '내 종목', title, body };
    return { cat: 'other', tone: 'slate', badge: tag || '알림', title, body };
  }

  let dim, nfItems = [], nfTab = 'all', nfUnread = 0;
  function setCountPill(n) {
    nfUnread = n;
    const pill = panel && panel.querySelector('.nd-count');
    if (pill) { pill.textContent = n > 99 ? '99+' : String(n); pill.hidden = !n; }
  }
  function renderList() {
    const list = panel.querySelector('.notify-list');
    const rows = nfItems.filter((x) => nfTab === 'all' || x.c.cat === nfTab);
    if (!rows.length) {
      list.innerHTML = `<div class="notify-empty">${nfTab === 'all' ? '아직 알림이 없습니다.' : '이 분류의 알림이 없습니다.'}</div>`;
      return;
    }
    list.innerHTML = rows.map(({ n, c }) => `
      <a class="notify-item${n.read ? '' : ' unread'}" href="${esc(n.link || '#')}" data-id="${n.id}">
        <span class="ni-r1"><span class="ni-dot" aria-hidden="true"></span><span class="ni-badge tone-${c.tone}">${esc(c.badge)}</span>
          <span class="ni-time">${esc(ago(n.created_at))}</span></span>
        <span class="ni-title">${pctHi(c.title)}</span>
        ${c.body ? `<span class="ni-body">${pctHi(c.body)}</span>` : ''}
      </a>`).join('') +
      `<div class="notify-foot">알고리즘 검증용 가상 신호이며 실제 투자 권유가 아닙니다.</div>`;
    list.querySelectorAll('.notify-item').forEach((a) => {
      a.addEventListener('click', () => {
        if (!a.classList.contains('unread')) return;
        const body = JSON.stringify({ ids: [Number(a.dataset.id)] });
        try { navigator.sendBeacon('/api/notifications/read', new Blob([body], { type: 'application/json' })); }
        catch (e) { fetch('/api/notifications/read', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body, keepalive: true }); }
      });
    });
  }
  function setTab(t, focus) {
    nfTab = t;
    panel.querySelectorAll('.nd-tab').forEach((b) => {
      const on = b.dataset.tab === t;
      b.classList.toggle('active', on); b.setAttribute('aria-selected', on ? 'true' : 'false'); b.tabIndex = on ? 0 : -1;
      if (on && focus) b.focus();
    });
    if (nfItems.length || t !== 'all') renderList();
  }

  async function openPanel() {
    if (window.SAProfile) window.SAProfile.close(false);
    if (!panel) {
      dim = document.createElement('div');
      dim.className = 'notify-dim hidden';
      dim.addEventListener('click', () => closePanel());
      document.body.appendChild(dim);
      panel = document.createElement('div');
      panel.className = 'notify-panel hidden';
      panel.setAttribute('role', 'dialog');
      panel.setAttribute('aria-modal', 'true');
      panel.setAttribute('aria-labelledby', 'ndTitle');
      document.body.appendChild(panel);
      document.addEventListener('keydown', (ev) => { if (ev.key === 'Escape' && !panel.classList.contains('hidden')) closePanel(true); });
      panelDrag = attachSheetDrag(panel, dim, '.nd-handle, .notify-head', () => closePanel());
    }
    panel.innerHTML = `
      <div class="nd-handle" aria-hidden="true"></div>
      <div class="notify-head">
        <div class="nd-title-wrap"><strong id="ndTitle">알림</strong><span class="nd-count" hidden></span></div>
        <div class="notify-head-actions">
          <button type="button" class="notify-link" data-act="readall">모두 읽음</button>
          <button type="button" class="nd-icon-btn" data-act="settings" aria-label="알림 설정" title="알림 설정">${ICON_GEAR}</button>
          <button type="button" class="nd-icon-btn" data-act="close" aria-label="닫기" title="닫기">${ICON_X}</button>
        </div>
      </div>
      <div class="nd-tabs" role="tablist" aria-label="알림 분류">${NF_TABS.map(([k, l]) =>
        `<button type="button" class="nd-tab" role="tab" data-tab="${k}" aria-selected="false" tabindex="-1">${l}</button>`).join('')}</div>
      <div class="notify-list"><div class="notify-empty">불러오는 중...</div></div>`;
    nfItems = [];
    setTab(nfTab);
    dim.classList.remove('hidden');
    panel.classList.remove('hidden');
    document.documentElement.classList.add('nd-lock');
    bell.setAttribute('aria-expanded', 'true');
    panel.querySelector('[data-act="close"]').focus({ preventScroll: true });
    panel.querySelector('[data-act="close"]').onclick = () => closePanel(true);
    panel.querySelector('[data-act="readall"]').onclick = async () => {
      try { await api('/api/notifications/read', { method: 'POST', body: JSON.stringify({ all: true }) }); } catch (e) {}
      panel.querySelectorAll('.notify-item.unread').forEach((el) => el.classList.remove('unread'));
      nfItems.forEach((x) => { x.n.read = true; });
      setBadge(0); setCountPill(0);
    };
    panel.querySelector('[data-act="settings"]').onclick = () => { closePanel(); openSettings(); };
    const tabs = panel.querySelector('.nd-tabs');
    tabs.addEventListener('click', (e) => { const b = e.target.closest('.nd-tab'); if (b) setTab(b.dataset.tab); });
    tabs.addEventListener('keydown', (e) => {
      const i = NF_TABS.findIndex(([k]) => k === nfTab);
      const j = e.key === 'ArrowRight' ? (i + 1) % NF_TABS.length : e.key === 'ArrowLeft' ? (i - 1 + NF_TABS.length) % NF_TABS.length : -1;
      if (j >= 0) { e.preventDefault(); setTab(NF_TABS[j][0], true); }
    });
    const list = panel.querySelector('.notify-list');
    try {
      const d = await api('/api/notifications?limit=20');
      setBadge(d.unread || 0); setCountPill(d.unread || 0);
      if (!d.items.length) {
        list.innerHTML = `<div class="notify-empty">아직 알림이 없습니다.<br>
          <button type="button" class="notify-cta">AI 봇 신호 알림 받기</button></div>`;
        list.querySelector('.notify-cta').onclick = () => { closePanel(); openSettings(); };
        return;
      }
      nfItems = d.items.map((n) => ({ n, c: classify(n) }));
      renderList();
    } catch (e) {
      list.innerHTML = `<div class="notify-empty">${e.code === 401 ? '로그인이 필요합니다' : '불러오지 못했습니다'}</div>`;
    }
  }

  // ── 모바일 바텀시트 공용: 핸들 · 헤더를 아래로 끌어 닫기 (PC 에서는 무시, 본문 스크롤은 건드리지 않음) ──
  // 알림 드로어(panel · dim)와 알림 설정 모달(.sub-modal · 오버레이)이 함께 쓴다.
  // dimEl 이 시트를 감싸는 오버레이면(모달) opacity 를 낮추면 시트까지 흐려지므로 배경색만 옅게 한다.
  const SHEET_MQ = window.matchMedia ? window.matchMedia('(max-width: 767px)') : { matches: false };
  const DRAG_START = 6, DRAG_CLOSE = 80, DRAG_VEL = 0.4;   // px · px · px/ms
  function attachSheetDrag(sheetEl, dimEl, handleSelector, onClose) {
    let st = null;   // { y0, dy, dragging, samples: [[t, y]] }
    let swallowClick = false, closing = false;
    const wraps = !!(dimEl && dimEl.contains(sheetEl));
    const setDim = (k) => {   // k: 1 = 원래 · 0 = 투명, null = 인라인 해제
      if (!dimEl) return;
      if (wraps) dimEl.style.backgroundColor = k == null ? '' : (document.documentElement.dataset.colorMode === 'light' ? `rgba(15, 23, 42, ${(0.42 * k).toFixed(3)})` : `rgba(0, 0, 0, ${(0.6 * k).toFixed(3)})`);
      else dimEl.style.opacity = k == null ? '' : String(k);
    };
    const setTrans = (v) => {
      sheetEl.style.transition = v ? 'transform 0.2s ease' : (v === null ? '' : 'none');
      if (dimEl) dimEl.style.transition = v ? (wraps ? 'background-color 0.2s ease' : 'opacity 0.2s ease') : (v === null ? '' : 'none');
    };
    const reset = () => { st = null; closing = false; sheetEl.style.transform = ''; sheetEl.style.opacity = ''; setTrans(null); setDim(null); };
    sheetEl.addEventListener('touchstart', (e) => {
      if (!SHEET_MQ.matches || closing || e.touches.length !== 1) { st = null; return; }
      if (!e.target.closest(handleSelector)) { st = null; return; }
      const y = e.touches[0].clientY;
      st = { y0: y, dy: 0, dragging: false, samples: [[e.timeStamp, y]] };
    }, { passive: true });
    sheetEl.addEventListener('touchmove', (e) => {
      if (!st) return;
      const y = e.touches[0].clientY, dy = y - st.y0;
      if (!st.dragging) {
        if (dy <= DRAG_START) { if (dy < -DRAG_START) st = null; return; }   // 위로 끌면 드래그 아님
        st.dragging = true;
        setTrans(false);
      }
      e.preventDefault();   // 당겨서 새로고침 · 페이지 스크롤 방지
      st.dy = Math.max(0, dy);
      st.samples.push([e.timeStamp, y]);
      while (st.samples.length > 2 && e.timeStamp - st.samples[0][0] > 100) st.samples.shift();
      sheetEl.style.transform = `translateY(${st.dy}px)`;
      const h = sheetEl.offsetHeight || 1;
      setDim(1 - Math.min(st.dy / h, 1) * 0.6);
    }, { passive: false });
    const end = (e) => {
      if (!st) return;
      const s0 = st; st = null;
      if (!s0.dragging) return;
      swallowClick = true; setTimeout(() => { swallowClick = false; }, 350);   // 끌기 뒤 버튼 click 오작동 방지
      const [t0, y0] = s0.samples[0], last = s0.samples[s0.samples.length - 1];
      const dt = last[0] - t0, held = e && e.type === 'touchend' ? e.timeStamp - last[0] : 0;
      const v = dt > 0 && held <= 100 ? (last[1] - y0) / dt : 0;   // 멈췄다 떼면(100ms↑) 플릭 아님
      setTrans(true);
      if (e && e.type === 'touchend' && (s0.dy >= DRAG_CLOSE || v >= DRAG_VEL)) {
        closing = true;
        sheetEl.style.transform = 'translateY(100%)'; setDim(0);
        setTimeout(() => { closing = false; onClose(); }, 200);
      } else {
        sheetEl.style.transform = 'translateY(0)'; setDim(null);
        setTimeout(() => { if (!closing && !st) reset(); }, 220);
      }
    };
    sheetEl.addEventListener('touchend', end);
    sheetEl.addEventListener('touchcancel', end);
    sheetEl.addEventListener('click', (e) => { if (swallowClick) { e.preventDefault(); e.stopPropagation(); } }, true);
    return { reset };
  }
  let panelDrag = null;
  function resetSheetStyle() { if (panelDrag) panelDrag.reset(); }

  function closePanel(focusBell) {
    resetSheetStyle();
    if (panel) panel.classList.add('hidden');
    if (dim) dim.classList.add('hidden');
    document.documentElement.classList.remove('nd-lock');
    if (bell) { bell.setAttribute('aria-expanded', 'false'); if (focusBell) bell.focus({ preventScroll: true }); }
  }

  // ── 알림 설정 모달 (시안 A: 고정 헤더 · 스크롤 본문 · 고정 푸터, 모바일은 바텀시트) ─────────
  // 봇 색은 /ai-bots 와 같은 값(app.BOT_COLORS) — API 에 color 가 오면 그것을 우선
  const SUB_BOT_COLOR = { aggressive_momentum: '#f59e0b', regime_longshort: '#3b82f6', intraday_scalp: '#14b8a6',
    trend_long: '#38bdf8', baseline_quant: '#94a3b8' };
  const SUB_SCOPE_SHORT = { all: '전체 종목', portfolio: '보유 종목', watchlist: '관심종목' };
  const SUB_PRESETS = [50, 65, 70, 80, 95];
  const ICON_BELL = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9"/><path d="M10.3 21a1.94 1.94 0 0 0 3.4 0"/></svg>';
  const subTag = (s) => s.use_ai ? '<span class="sub-badge ai">AI 검증</span>'
    : s.kind === 'scalp' ? '<span class="sub-badge scalp">정량 모멘텀</span>' : '<span class="sub-badge">정량</span>';
  const subSwitch = (id, on, label) => `<span class="sub-tg"><input type="checkbox" role="switch" id="${id}" ${on ? 'checked' : ''} aria-label="${esc(label)}" /><span class="sub-tg-ui" aria-hidden="true"></span></span>`;
  let modal, subDrag = null;
  function closeModal() {
    if (!modal) return;
    if (subDrag) subDrag.reset();   // 시트 transform · 오버레이 배경 인라인 스타일 정리
    modal.style.backgroundColor = ''; modal.style.transition = '';
    modal.classList.add('hidden');
  }
  async function openSettings() {
    if (!modal) {
      modal = document.createElement('div');
      modal.className = 'modal-overlay sub-overlay hidden';
      modal.addEventListener('click', (ev) => { if (ev.target === modal) closeModal(); });
      document.body.appendChild(modal);
    }
    modal.innerHTML = `<div class="modal-box sub-modal" role="dialog" aria-modal="true" aria-labelledby="subTitle">
      <div class="sub-grab" aria-hidden="true"></div>
      <div class="sub-head">
        <span class="sub-head-ic">${ICON_BELL}</span>
        <div class="sub-head-t"><h2 id="subTitle">알림 설정</h2><p>AI 봇 신호 · 핵심 공시 · 추세 · 기기 푸시</p></div>
        <button type="button" class="sub-x" aria-label="닫기" data-act="close">${ICON_X}</button>
      </div>
      <div class="sub-body"><div class="notify-empty">불러오는 중...</div></div>
      <div class="sub-foot" hidden>
        <div class="sub-msg" id="subMsg" role="status"></div>
        <div class="sub-foot-btns">
          <button type="button" class="sub-btn" data-act="close2">닫기</button>
          <button type="button" class="sub-btn primary" id="subSave">저장</button>
        </div>
      </div></div>`;
    const root = modal.querySelector('.sub-modal');
    // 시트는 열 때마다 새로 그리므로 끌어 닫기도 새로 연결 (예전 시트는 리스너와 함께 버려짐)
    subDrag = attachSheetDrag(root, modal, '.sub-grab, .sub-head', () => closeModal());
    modal.style.backgroundColor = ''; modal.style.transition = '';
    modal.classList.remove('hidden');
    modal.querySelectorAll('[data-act="close"], [data-act="close2"]').forEach((b) => { b.onclick = closeModal; });
    if (!modal._escBound) {
      modal._escBound = true;
      document.addEventListener('keydown', (ev) => { if (ev.key === 'Escape' && !modal.classList.contains('hidden')) closeModal(); });
    }
    const box = modal.querySelector('.sub-body');
    let d;
    try { d = await api('/api/signal-subscription'); }
    catch (e) { box.innerHTML = `<div class="notify-empty">${e.code === 401 ? '로그인이 필요합니다' : '불러오지 못했습니다'}</div>`; return; }
    const sub = d.subscription;
    const nBots = d.strategies.length;
    const rule = !!d.rule_bots;                 // 새 규칙 봇: 하루 한 통, 신뢰도 없음
    box.innerHTML = `
      <div class="sub-card sub-master">
        <div class="sub-row">
          <label class="sub-row-t" for="subEnabled"><b>${rule ? '봇 매매 알림 받기' : 'AI 봇 신호 알림 받기'}</b><span>${rule ? '고른 봇이 그날 사고판 것을 하루 한 번 묶어서 알려 드려요' : '고른 봇이 조건에 맞는 신호를 내면 바로 알려 드려요'}</span></label>
          ${subSwitch('subEnabled', sub.enabled, rule ? '봇 매매 알림 받기' : 'AI 봇 신호 알림 받기')}
        </div>
      </div>
      <div class="sub-card sub-dep" role="group" aria-labelledby="subBotsT">
        <div class="sub-card-h"><span id="subBotsT">받을 봇</span><span class="sub-meta" id="subBotCnt"></span></div>
        <div class="sub-bots">
          ${d.strategies.map((s) => `
          <label class="sub-bot">
            <i class="sub-bar" style="--c:${esc(window.SATheme ? window.SATheme.ink(s.color || SUB_BOT_COLOR[s.key] || '#94a3b8') : s.color || SUB_BOT_COLOR[s.key] || '#94a3b8')}" aria-hidden="true"></i>
            <span class="sub-bot-n">${esc(s.name)}</span>
            ${subTag(s)}
            <span class="sub-ck"><input type="checkbox" name="subBot" value="${esc(s.key)}" ${sub.strategies.includes(s.key) ? 'checked' : ''} /><span class="sub-ck-ui" aria-hidden="true"></span></span>
          </label>`).join('')}
        </div>
      </div>
      <div class="sub-card sub-dep" role="radiogroup" aria-labelledby="subScopeT">
        <div class="sub-card-h"><span id="subScopeT">종목 범위</span><span class="sub-meta" id="subScopeMeta"></span></div>
        <div class="sub-seg">
          ${d.scopes.map((sc) => `
          <label class="sub-seg-i" title="${esc(sc.label)}">
            <input type="radio" name="subScope" value="${esc(sc.key)}" ${sub.scope === sc.key ? 'checked' : ''} />
            <span>${esc(SUB_SCOPE_SHORT[sc.key] || sc.label)}</span>
          </label>`).join('')}
        </div>
      </div>
      ${rule ? '' : `<div class="sub-card sub-dep">
        <div class="sub-card-h"><label for="subConf">최소 신뢰도</label><span class="sub-chip"><strong id="subConfVal">${sub.min_confidence}</strong>점 이상</span></div>
        <input type="range" class="sub-range" id="subConf" min="50" max="95" step="5" value="${sub.min_confidence}" />
        <div class="sub-ticks">${SUB_PRESETS.map((v) => `<button type="button" class="sub-tick" data-v="${v}" style="--p:${((v - 50) / 45 * 100).toFixed(2)}%">${v}</button>`).join('')}</div>
        <div class="sub-hint">AI 봇은 AI 확신도와 정량 점수를 합친 값, 기준선 봇은 정량 점수입니다.</div>
      </div>`}
      <div class="sub-card">
        <div class="sub-row">
          <label class="sub-row-t" for="subDisc"><b>핵심 공시 · 수주 · 내부자 매수</b><span>보유(실제·모의투자) · 관심종목에 한국 DART 공급계약·자사주·유상증자, 미국 SEC Form 4 장내 매수·8-K 가 올라오면 알려 드려요. 봇 신호 알림과 따로 켜고 끕니다.</span></label>
          ${subSwitch('subDisc', sub.disclosure_alerts, '핵심 공시 · 수주 · 내부자 매수 알림')}
        </div>
      </div>
      <div class="sub-card">
        <div class="sub-row">
          <label class="sub-row-t" for="subTrendEntry"><b>추세 막 진입 요약</b><span>장 마감 · 60점↑ 흑자 · 강세 15위 이내 · 실적/과열 제외 (주식 대상 · 미국은 한국 시각 아침)</span></label>
          ${subSwitch('subTrendEntry', sub.trend_entry_alerts, '추세 막 진입 요약 알림')}
        </div>
      </div>
      <div class="sub-card">
        <div class="sub-row">
          <label class="sub-row-t" for="subTrendExit"><b>보유·관심종목 50일선 이탈</b><span>추세 종목이 장 마감 종가로 50일선 아래로 내려가면 알려 드려요 (ETF 제외)</span></label>
          ${subSwitch('subTrendExit', sub.trend_exit_alerts, '보유·관심종목 50일선 이탈 알림')}
        </div>
      </div>
      <div class="sub-card sub-push" id="pushBox">
        <div class="sub-card-h"><span>이 기기 푸시 알림</span><span class="push-state" id="pushState">확인 중...</span></div>
        <div class="sub-push-row">
          <div class="sub-hint" id="pushHint">앱을 닫아 두어도 이 기기로 알림이 옵니다. 위에서 고른 봇 · 범위${rule ? '' : ' · 신뢰도'} 조건을 따릅니다.</div>
          <div class="sub-push-btns">
            <button type="button" class="sub-btn sm push-test" id="pushTest" hidden>테스트 발송</button>
            <button type="button" class="sub-btn sm push-toggle" id="pushToggle" hidden>푸시 켜기</button>
          </div>
        </div>
        <div class="sub-msg" id="pushMsg" role="status"></div>
      </div>
      <p class="sub-disclaimer">${rule ? '가상 계좌의 매매입니다.' : '장 마감 후 하루 한 번 만들어지는 가상 신호입니다.'} 알고리즘 검증용 모의 데이터이며 실제 투자 권유가 아닙니다.</p>`;
    root.querySelector('.sub-foot').hidden = false;
    initPush(box);
    // 마스터 스위치 → 하위 3개 카드 dim (inert 로 키보드 초점도 막음)
    const en = box.querySelector('#subEnabled');
    const paintEnabled = () => box.querySelectorAll('.sub-dep').forEach((c) => { c.classList.toggle('is-off', !en.checked); c.inert = !en.checked; });
    en.onchange = paintEnabled; paintEnabled();
    // 봇 선택 카운터
    const paintBots = () => { box.querySelector('#subBotCnt').textContent = `${box.querySelectorAll('input[name="subBot"]:checked').length} / ${nBots} 선택`; };
    box.querySelectorAll('input[name="subBot"]').forEach((i) => { i.onchange = paintBots; }); paintBots();
    // 범위 세그먼트 · 보유 종목이면 메타
    const paintScope = () => { const c = box.querySelector('input[name="subScope"]:checked');
      box.querySelector('#subScopeMeta').textContent = c && c.value === 'portfolio' ? '실제 + 모의투자 포함' : ''; };
    box.querySelectorAll('input[name="subScope"]').forEach((i) => { i.onchange = paintScope; }); paintScope();
    // 신뢰도 슬라이더 · 프리셋
    const conf = box.querySelector('#subConf');
    const paintConf = () => {
      box.querySelector('#subConfVal').textContent = conf.value;
      conf.style.setProperty('--fill', `${(conf.value - conf.min) / (conf.max - conf.min) * 100}%`);
      box.querySelectorAll('.sub-tick').forEach((t) => t.classList.toggle('on', t.dataset.v === conf.value));
    };
    if (conf) { conf.oninput = paintConf; paintConf(); }
    box.querySelectorAll('.sub-tick').forEach((t) => { t.onclick = () => { conf.value = t.dataset.v; paintConf(); }; });
    root.querySelector('#subSave').onclick = async () => {
      const msg = root.querySelector('#subMsg');
      const bots = [...box.querySelectorAll('input[name="subBot"]:checked')].map((i) => i.value);
      const enabled = en.checked;
      if (enabled && !bots.length) { msg.textContent = '받을 봇을 하나 이상 골라 주세요.'; msg.className = 'sub-msg err'; return; }
      const scopeEl = box.querySelector('input[name="subScope"]:checked');
      const disc = box.querySelector('#subDisc').checked;
      try {
        const r = await api('/api/signal-subscription', { method: 'PUT', body: JSON.stringify({
          enabled, strategies: bots, scope: scopeEl ? scopeEl.value : 'all', min_confidence: conf ? Number(conf.value) : sub.min_confidence, disclosure_alerts: disc,
          trend_entry_alerts: box.querySelector('#subTrendEntry').checked, trend_exit_alerts: box.querySelector('#subTrendExit').checked }) });
        const on = [r.subscription.enabled ? (rule ? '봇 매매' : '봇 신호') : '', r.subscription.disclosure_alerts ? '보유·관심종목 공시' : '',
          r.subscription.trend_entry_alerts ? '추세 막 진입 요약' : '', r.subscription.trend_exit_alerts ? '추세 50일선 이탈' : ''].filter(Boolean);
        msg.textContent = on.length ? `저장했습니다. ${on.join(' · ')} 알림을 보내 드립니다.` : '알림을 모두 껐습니다.';
        msg.className = 'sub-msg ok';
        if (r.subscription.scope === 'watchlist') { try { await SAWatch.load(true); } catch (e) {} }
        if (r.subscription.scope === 'watchlist' && SAWatch.size() === 0) {
          msg.textContent += ' 관심종목이 비어 있어요. 종목 분석 화면의 ☆로 추가해 주세요.';
        }
      } catch (e) { msg.textContent = e.message || '저장 실패'; msg.className = 'sub-msg err'; }
    };
  }

  // ── 웹 푸시 (이 기기) ───────────────────────────────────────────────────
  const pushSupported = () => 'serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window;
  const isIOS = () => /iPhone|iPad|iPod/.test(navigator.userAgent);
  const isStandalone = () => window.matchMedia('(display-mode: standalone)').matches || navigator.standalone === true;
  function b64ToBytes(b64) {
    const pad = '='.repeat((4 - (b64.length % 4)) % 4);
    const raw = atob((b64 + pad).replace(/-/g, '+').replace(/_/g, '/'));
    return Uint8Array.from(raw, (c) => c.charCodeAt(0));
  }
  async function swReg() {
    // 페이지가 이미 서비스워커를 등록해 두므로 준비될 때까지 기다린다 (최대 5초)
    return Promise.race([navigator.serviceWorker.ready, new Promise((_, rej) => setTimeout(() => rej(new Error('sw')), 5000))]);
  }

  async function initPush(box) {
    const st = box.querySelector('#pushState'), tg = box.querySelector('#pushToggle'),
      tb = box.querySelector('#pushTest'), msg = box.querySelector('#pushMsg'), hint = box.querySelector('#pushHint');
    const say = (t, cls) => { msg.textContent = t || ''; msg.className = 'sub-msg' + (cls ? ' ' + cls : ''); };
    const paint = (state, label) => { st.textContent = label; st.className = 'push-state ' + state; };
    if (!pushSupported()) {
      paint('off', '이 환경은 푸시 미지원');
      hint.textContent = isIOS()
        ? 'iPhone·iPad는 Safari에서 "홈 화면에 추가"한 앱으로 열었을 때만 푸시를 받을 수 있어요 (iOS 16.4 이상).'
        : '이 브라우저는 웹 푸시를 지원하지 않아요. 크롬·엣지·삼성 인터넷·파이어폭스 최신 버전에서 이용해 주세요.';
      return;
    }
    let cfg;
    try { cfg = await api('/api/push/vapid-public-key'); } catch (e) { paint('off', '상태 확인 실패'); return; }
    if (!cfg.enabled) { paint('off', '서버 미설정'); hint.textContent = cfg.reason || '서버에 푸시 알림이 아직 설정되지 않았습니다.'; return; }
    if (isIOS() && !isStandalone()) hint.textContent = 'iPhone은 Safari 공유 버튼 → "홈 화면에 추가" 후 그 앱에서 켜야 푸시가 와요.';

    let reg, sub;
    const refresh = async () => {
      say('');
      if (Notification.permission === 'denied') {
        paint('blocked', '브라우저 알림 차단됨');
        tg.hidden = true; tb.hidden = true;
        hint.textContent = '주소창 왼쪽 자물쇠(사이트 설정) → 알림을 "허용"으로 바꾼 뒤 다시 열어 주세요.';
        return;
      }
      try { reg = await swReg(); sub = await reg.pushManager.getSubscription(); }
      catch (e) { paint('off', '서비스워커 준비 안 됨'); tg.hidden = true; tb.hidden = true; return; }
      // 서버 공개키가 바뀌었으면 예전 구독은 쓸 수 없음 → 꺼진 것으로 표시
      const keyOk = sub && sub.options && sub.options.applicationServerKey
        ? btoa(String.fromCharCode(...new Uint8Array(sub.options.applicationServerKey))).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '') === cfg.public_key
        : !!sub;
      const on = !!sub && keyOk;
      paint(on ? 'on' : 'off', on ? '켜짐' : '꺼짐');
      tg.hidden = false; tg.textContent = on ? '푸시 끄기' : '푸시 켜기';
      tg.setAttribute('aria-pressed', on ? 'true' : 'false');
      tb.hidden = !on;
    };
    tg.onclick = async () => {
      tg.disabled = true;
      try {
        if (sub && tg.getAttribute('aria-pressed') === 'true') {
          await api('/api/push/unsubscribe', { method: 'POST', body: JSON.stringify({ endpoint: sub.endpoint }) }).catch(() => {});
          await sub.unsubscribe();
          sub = null;
          await refresh(); say('이 기기의 푸시를 껐습니다.', 'ok');
        } else {
          const perm = await Notification.requestPermission();
          if (perm !== 'granted') { await refresh(); if (perm !== 'denied') say('알림 권한을 허용해야 푸시를 받을 수 있어요.', 'err'); return; }
          if (sub) { try { await sub.unsubscribe(); } catch (e) {} }        // 예전 키로 만든 구독 정리
          sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64ToBytes(cfg.public_key) });
          const r = await api('/api/push/subscribe', { method: 'POST', body: JSON.stringify({ subscription: sub.toJSON() }) });
          await refresh(); say(`켜졌습니다 (${r.device || '이 기기'}). '테스트 발송'으로 확인해 보세요.`, 'ok');
        }
      } catch (e) {
        say(e.code === 401 ? '로그인이 필요합니다.' : `푸시를 켜지 못했습니다: ${e.message || e}`, 'err');
      } finally { tg.disabled = false; }
    };
    tb.onclick = async () => {
      tb.disabled = true; say('보내는 중...');
      try {
        const r = await api('/api/push/test', { method: 'POST' });
        say(r.sent ? `테스트 푸시를 보냈습니다 (성공 ${r.sent}${r.failed ? ` · 실패 ${r.failed}` : ''}${r.removed ? ` · 만료 정리 ${r.removed}` : ''}). 몇 초 안에 도착해요.`
          : `보내지 못했습니다 (실패 ${r.failed}, 만료 정리 ${r.removed}).`, r.sent ? 'ok' : 'err');
      } catch (e) { say(e.message || '테스트 푸시 실패', 'err'); }
      finally { tb.disabled = false; }
    };
    await refresh();
  }

  // ── 관심종목 ─────────────────────────────────────────────────────────────
  let watchSet = null;
  const SAWatch = {
    async load(force) {
      if (watchSet && !force) return watchSet;
      try {
        const d = await api('/api/watchlist');
        watchSet = new Map(d.items.map((i) => [i.ticker.toUpperCase(), i]));
      } catch (e) { watchSet = new Map(); if (e.code === 401) throw e; }
      return watchSet;
    },
    size() { return watchSet ? watchSet.size : 0; },
    has(t) { return !!(watchSet && watchSet.has(String(t).toUpperCase())); },
    async add(ticker, name) {
      const d = await api('/api/watchlist', { method: 'POST', body: JSON.stringify({ ticker, name }) });
      await this.load(true);
      return d;
    },
    async remove(ticker) {
      await api('/api/watchlist/' + encodeURIComponent(ticker), { method: 'DELETE' });
      await this.load(true);
    },
    /** 분석 화면 ☆ 버튼 연결. 로그인 안 했으면 숨김 */
    async bindStar(btn, ticker, name) {
      if (!btn) return;
      try { await this.load(); } catch (e) { btn.classList.add('hidden'); return; }
      const paint = () => {
        const on = this.has(ticker);
        btn.textContent = on ? '★' : '☆';
        btn.classList.toggle('on', on);
        btn.setAttribute('aria-pressed', on ? 'true' : 'false');
        btn.title = on ? '관심종목에서 빼기' : '관심종목에 추가';
        btn.setAttribute('aria-label', btn.title);
      };
      paint();
      btn.classList.remove('hidden');
      btn.onclick = async () => {
        btn.disabled = true;
        try { this.has(ticker) ? await this.remove(ticker) : await this.add(ticker, name); }
        catch (e) { alert(e.message || '처리하지 못했습니다'); }
        btn.disabled = false;
        paint();
      };
    },
    /** 카드에 현재가·전일 대비 등락률 채우기 (상승 초록 / 하락 빨강, 사이트 색 규칙) */
    async fillQuotes(el) {
      let q = {};
      try { q = (await api('/api/watchlist/quotes')).quotes || {}; } catch (e) {}
      el.querySelectorAll('.watch-quote').forEach((box) => {
        const d = q[box.dataset.q] || {};
        box.querySelector('.watch-px').textContent = fmtPx(d.price, d.currency);
        const c = box.querySelector('.watch-chg');
        if (d.change_pct == null) { c.textContent = ''; return; }
        c.textContent = `${d.change_pct > 0 ? '+' : ''}${d.change_pct.toFixed(2)}%`;
        c.className = 'watch-chg ' + (d.change_pct > 0 ? 'up' : d.change_pct < 0 ? 'down' : 'flat');
      });
    },
    /** 메인 '관심종목' 탭 목록 */
    async renderList(el, onOpen) {
      if (!el) return;
      el.innerHTML = '<div class="pf-loading">불러오는 중...</div>';
      let m;
      try { m = await this.load(true); } catch (e) { el.innerHTML = '<div class="pf-loading">로그인이 필요합니다</div>'; return; }
      if (!m.size) {
        el.innerHTML = '<div class="watch-empty">관심종목이 없습니다. 종목 분석 화면에서 ☆를 눌러 추가하세요.<br>' +
          '<span>알림 범위를 \'관심종목\'으로 정하면 이 종목들의 봇 신호만 받습니다.</span></div>';
        return;
      }
      el.innerHTML = [...m.values()].map((i) => `
        <div class="watch-row">
          <button type="button" class="watch-open" data-t="${esc(i.ticker)}">
            ${window.renderStockLogo ? renderStockLogo(i.ticker, i.name, 'md') : ''}
            <span class="watch-id"><span class="watch-name">${esc(i.name)}</span><span class="watch-tk">${esc(i.ticker)}</span></span>
          </button>
          <span class="watch-quote" data-q="${esc(i.ticker)}"><span class="watch-px">…</span><span class="watch-chg"></span></span>
          ${window.SAAlerts ? `<button type="button" class="watch-bell" data-t="${esc(i.ticker)}" data-n="${esc(i.name)}" title="알림 설정" aria-label="${esc(i.name)} 알림 설정">${SAAlerts.bellSvg(15)}</button>` : ''}
          <button type="button" class="watch-del" data-t="${esc(i.ticker)}" aria-label="${esc(i.name)} 관심종목에서 빼기">${ICON_X}</button>
        </div>`).join('');
      this.fillQuotes(el);
      el.querySelectorAll('.watch-open').forEach((b) => { b.onclick = () => onOpen && onOpen(b.dataset.t); });
      el.querySelectorAll('.watch-bell').forEach((b) => { b.onclick = () => window.SAAlerts && SAAlerts.open(b.dataset.t, b.dataset.n); });
      el.querySelectorAll('.watch-del').forEach((b) => {
        b.onclick = async () => {
          b.disabled = true;
          try { await this.remove(b.dataset.t); } catch (e) {}
          this.renderList(el, onOpen);
        };
      });
    },
  };
  window.SAWatch = SAWatch;

  // ── 다른 화면(내 종목 알림)에서 쓰는 이 기기 푸시 상태·켜기 (위 initPush 와 같은 절차) ──
  window.SAPush = {
    supported: pushSupported, isIOS, isStandalone,
    /** → {supported, server, permission, subscribed, iosNeedsInstall, reason} */
    async status() {
      const out = { supported: pushSupported(), server: false, permission: 'default', subscribed: false,
        iosNeedsInstall: isIOS() && !isStandalone(), reason: null };
      if (!out.supported) return out;
      out.permission = Notification.permission;
      try {
        const cfg = await api('/api/push/vapid-public-key');
        out.server = !!cfg.enabled; out.reason = cfg.reason || null;
        if (!out.server) return out;
        const reg = await swReg();
        const sub = await reg.pushManager.getSubscription();
        const key = sub && sub.options && sub.options.applicationServerKey
          ? btoa(String.fromCharCode(...new Uint8Array(sub.options.applicationServerKey))).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '') : null;
        out.subscribed = !!sub && (!key || key === cfg.public_key);
      } catch (e) { /* 서비스워커 준비 안 됨 등 → 꺼짐으로 */ }
      return out;
    },
    /** 권한 요청 → 구독 → 서버 저장. → {ok, error} */
    async enable() {
      if (!pushSupported()) return { ok: false, error: isIOS() ? 'iPhone은 Safari 공유 → "홈 화면에 추가" 후 그 앱에서 알림을 허용해 주세요.' : '이 브라우저는 웹 푸시를 지원하지 않아요.' };
      try {
        const cfg = await api('/api/push/vapid-public-key');
        if (!cfg.enabled) return { ok: false, error: cfg.reason || '서버에 푸시 알림이 아직 설정되지 않았습니다' };
        const perm = await Notification.requestPermission();
        if (perm !== 'granted') return { ok: false, error: perm === 'denied' ? '브라우저에서 알림이 차단돼 있어요. 주소창 왼쪽 사이트 설정에서 알림을 허용해 주세요.' : '알림 권한을 허용해야 푸시를 받을 수 있어요.' };
        const reg = await swReg();
        let sub = await reg.pushManager.getSubscription();
        if (sub) { try { await sub.unsubscribe(); } catch (e) {} }
        sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64ToBytes(cfg.public_key) });
        const r = await api('/api/push/subscribe', { method: 'POST', body: JSON.stringify({ subscription: sub.toJSON() }) });
        return { ok: true, device: r.device };
      } catch (e) { return { ok: false, error: e.code === 401 ? '로그인이 필요합니다.' : `푸시를 켜지 못했습니다: ${e.message || e}` }; }
    },
  };
  window.SANotify = { openSettings, refresh: refreshCount };

  // ── 프로필 메뉴 (헤더 우측 아바타 → 드롭다운: 이름·이메일 · 알림 설정 · 로그아웃) ──────────────
  // 서버(_auth_area.html)가 같은 마크업을 먼저 그리고, 각 페이지 JS 가 /api/me 뒤에 SAProfile.html(user) 로 다시 그린다.
  const CARET = '<svg class="profile-caret" viewBox="0 0 24 24" width="14" height="14" aria-hidden="true" focusable="false"><path d="m6 9 6 6 6-6" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/></svg>';
  // 화면 테마 3단 버튼 (_auth_area.html 과 같은 마크업). 누르는 동작 · 켜진 표시 갱신은 theme.js, 라이트 모드가 꺼져 있으면 CSS 로 숨김
  const THEMES = [
    ['system', '시스템', '<rect x="3" y="4" width="18" height="12" rx="2"/><path d="M8 20h8M12 16v4"/>'],
    ['light', '라이트', '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>'],
    ['dark', '다크', '<path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/>'],
  ];
  function themeHTML() {
    let cur = 'system';
    try { const v = localStorage.getItem('sa_theme'); if (v === 'light' || v === 'dark') cur = v; } catch (e) { /* 저장소를 못 쓰면 theme.js 가 기억하는 값 */ cur = window.SATheme ? SATheme.getPreference() : 'dark'; }
    return `<div class="pd-theme" role="group" aria-label="화면 테마" data-pref="${cur}">
          <span class="pd-theme-label" aria-hidden="true">화면 테마</span>
          <div class="pd-theme-track"><span class="pd-theme-pill" aria-hidden="true"></span>
            ${THEMES.map(([k, n, d]) => `<button type="button" class="pd-theme-btn" role="menuitemradio" aria-checked="${k === cur}" data-theme-set="${k}"><svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">${d}</svg><span>${n}</span></button>`).join('')}
          </div>
        </div>`;
  }
  function profileHTML(u) {
    u = u || {};
    const name = u.name || '사용자';
    const img = u.profile_image
      ? `<img class="profile-img" src="${esc(u.profile_image)}" alt="" onerror="this.style.visibility='hidden'" />`
      : '<span class="profile-img profile-img-ph" aria-hidden="true">👤</span>';
    return `<div class="profile-menu">
      <button type="button" class="profile-area profile-trigger" aria-haspopup="menu" aria-expanded="false" aria-controls="profileDropdown" aria-label="${esc(name)} 계정 메뉴">
        ${img}<span class="profile-name">${esc(name)}</span>${CARET}
      </button>
      <div class="profile-dropdown" id="profileDropdown" role="menu" aria-label="계정" hidden>
        <div class="pd-head"><span class="pd-name">${esc(name)}</span>${u.email ? `<span class="pd-email">${esc(u.email)}</span>` : ''}</div>
        ${themeHTML()}
        <button type="button" class="pd-item" role="menuitem" data-act="notify">알림 설정</button>
        <a class="pd-item pd-logout" role="menuitem" href="/auth/logout">로그아웃</a>
      </div>
    </div>`;
  }
  function pmParts() {
    const t = document.querySelector('.header-right .profile-trigger');
    return t ? { t, m: t.parentElement.querySelector('.profile-dropdown') } : {};
  }
  function closeProfile(focusTrigger) {
    const { t, m } = pmParts();
    if (!m || m.hidden) return;
    m.hidden = true; t.setAttribute('aria-expanded', 'false');
    if (focusTrigger) t.focus();
  }
  function openProfile() {
    const { t, m } = pmParts();
    if (!m) return;
    closePanel();                                   // 알림 패널과 동시에 열리지 않게
    m.hidden = false; t.setAttribute('aria-expanded', 'true');
    const first = m.querySelector('[role="menuitem"]');
    if (first) first.focus();
  }
  document.addEventListener('click', (ev) => {
    const trg = ev.target.closest('.profile-trigger');
    const { m } = pmParts();
    if (trg) { ev.preventDefault(); (m && m.hidden) ? openProfile() : closeProfile(false); return; }
    if (m && !m.hidden && !ev.target.closest('.profile-dropdown')) closeProfile(false);
    const act = ev.target.closest('.profile-dropdown [data-act="notify"]');
    if (act) { closeProfile(false); openSettings(); }
  });
  document.addEventListener('keydown', (ev) => {
    const { m } = pmParts();
    if (!m || m.hidden) return;
    if (ev.key === 'Escape') { ev.preventDefault(); closeProfile(true); return; }
    if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') {
      const items = [...m.querySelectorAll('[role^="menuitem"]')].filter((x) => x.getClientRects().length);   // 숨은 테마 버튼 제외
      const i = items.indexOf(document.activeElement);
      const n = ev.key === 'ArrowDown' ? (i + 1) % items.length : (i - 1 + items.length) % items.length;
      ev.preventDefault(); items[n].focus();
    }
    if (ev.key === 'ArrowLeft' || ev.key === 'ArrowRight') {     // 나란히 놓인 테마 버튼 사이
      const g = document.activeElement && document.activeElement.closest('.pd-theme');
      if (!g) return;
      const bs = [...g.querySelectorAll('[role="menuitemradio"]')];
      ev.preventDefault(); bs[(bs.indexOf(document.activeElement) + (ev.key === 'ArrowRight' ? 1 : bs.length - 1)) % bs.length].focus();
    }
    if (ev.key === 'Tab') closeProfile(false);
  });
  window.SAProfile = { html: profileHTML, close: closeProfile };


  function init() {
    bell = document.getElementById('notifyBell');
    if (!bell) return;
    badge = document.getElementById('notifyBadge');
    bell.addEventListener('click', (ev) => {
      ev.stopPropagation();
      (panel && !panel.classList.contains('hidden')) ? closePanel() : openPanel();
    });
    refreshCount();
    startPolling();
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init); else init();
})();
