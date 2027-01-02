/* /screener — 원클릭 종목 스크리너 · 2~3종목 나란히 비교 */
(function () {
  const $ = (s, el = document) => el.querySelector(s);
  const $$ = (s, el = document) => [...el.querySelectorAll(s)];
  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const ICON_X = '<svg viewBox="0 0 24 24" width="14" height="14" aria-hidden="true" focusable="false"><path d="M18 6 6 18M6 6l12 12" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" fill="none"/></svg>';
  const ICON_PLUS = '<svg viewBox="0 0 24 24" width="14" height="14" aria-hidden="true" focusable="false"><path d="M12 5v14M5 12h14" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" fill="none"/></svg>';
  const ICON_CHECK = '<svg viewBox="0 0 24 24" width="14" height="14" aria-hidden="true" focusable="false"><path d="m5 12.5 4.5 4.5L19 7.5" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" fill="none"/></svg>';
  const STAR = (on) => `<svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true" focusable="false"><path d="M12 3.5l2.6 5.3 5.9.9-4.3 4.1 1 5.8L12 16.9l-5.2 2.7 1-5.8-4.3-4.1 5.9-.9z" fill="${on ? 'currentColor' : 'none'}" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/></svg>`;
  const pct = (v, d = 2) => v == null ? '—' : `${v > 0 ? '+' : ''}${Number(v).toFixed(d)}%`;
  const dir = (v) => v == null ? '' : v > 0 ? 'up' : v < 0 ? 'down' : 'flat';
  const num = (v, d = 1, suf = '') => v == null ? '—' : Number(v).toFixed(d) + suf;
  const isKR = (t) => /\.(KS|KQ)$/i.test(t);
  const px = (v, t) => v == null ? '—' : isKR(t) ? Math.round(v).toLocaleString('ko-KR') + '원'
    : '$' + Number(v).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const cap = (v, t) => {
    if (!v) return '—';
    if (isKR(t)) return v >= 1e12 ? (v / 1e12).toFixed(v >= 1e14 ? 0 : 1) + '조' : Math.round(v / 1e8).toLocaleString('ko-KR') + '억';
    return v >= 1e12 ? '$' + (v / 1e12).toFixed(2) + 'T' : '$' + (v / 1e9).toFixed(1) + 'B';
  };
  const store = { get(k, d) { try { return JSON.parse(localStorage.getItem(k)) ?? d; } catch (e) { return d; } },
    set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) {} } };

  const TR_STATES = ['pre', 'new', 'on', 'broken'];
  const TR_OLD = { turning_up: 'pre', uptrend: 'on', turning_down: 'broken' };      // sa-v285 전 링크의 상태 이름
  const S = { tab: 'trends', market: 'ALL', presets: [], meta: null, basket: store.get('scBasket', []), cmp: [], period: '6M', loggedIn: false,
    shapeGo: 0, tMarket: 'ALL', tPattern: 'all', tExclude: false, tState: 'all', tSort: 'score', tPick: 'strong', tKpi: null, trends: null, trendsLoading: false, dMarket: 'ALL', dCat: 'ALL', dSeq: 0, dQ: '', dMine: false,
    nMarket: 'KR', nSort: 'ratio', nSeq: 0, nAt: 0, nOpen: new Set(), nView: 'brief', mb: null, mbAt: 0, mbSeq: 0, mbStage: 'all', sns: null, snsAt: 0, snsSeq: 0 };
  const TABS = ['trends', 'screen', 'disclosures', 'theme-news', 'compare'];
  const OLD_BREAKOUT = 'trend_long';               // 없앤 '20일 돌파 + RS' 프리셋 (sa-v287) — 예전 링크는 추세 셋업 탭으로 연다
  const D_CATS = ['ALL', 'contract', 'buyback', 'insider_buy', 'insider_sell', 'offering'];

  // ── URL ────────────────────────────────────────────────────────────────
  function readUrl() {
    const q = new URLSearchParams(location.search);
    const bt = document.body.dataset.tab;           // 서버가 ?tab= 으로 미리 정한 첫 탭 (새로고침 깜빡임 방지)
    S.tab = TABS.includes(bt) ? bt : TABS.includes(q.get('tab')) ? q.get('tab') : q.get('preset') ? 'screen' : 'trends';   // tab 없는 예전 프리셋 링크는 스크리너
    if (S.tab === 'screen' && q.get('preset') === OLD_BREAKOUT) S.tab = 'trends';
    const qm = (q.get('market') || '').toUpperCase();
    if (['ALL', 'KR', 'US'].includes(qm)) { if (S.tab === 'trends') S.tMarket = qm; else if (S.tab === 'disclosures') S.dMarket = qm; else if (S.tab === 'theme-news') S.nMarket = qm; else S.market = qm; }
    if (S.tab === 'theme-news' && ['ratio', 'count', 'sector'].includes(q.get('sort'))) S.nSort = q.get('sort');
    if (S.tab === 'theme-news' && ['brief', 'sns', 'buzz'].includes(q.get('view'))) S.nView = q.get('view');   // 예전 view=premarket 은 기본(브리핑)
    if (S.tab === 'theme-news' && (q.get('market') || q.get('sort')) && !q.get('view')) S.nView = 'buzz';      // 예전 테마 급증 링크(market · sort) 호환
    if (S.tab === 'disclosures' && D_CATS.includes(q.get('cat'))) S.dCat = q.get('cat');
    if (S.tab === 'disclosures') { S.dQ = (q.get('q') || '').trim().slice(0, 50); S.dMine = q.get('mine') === '1'; }
    if (S.tab === 'trends' && ['all', 'perfect', 'breakout', 'stage2', 'high52', 'b2', 'b4'].includes(q.get('pattern'))) S.tPattern = q.get('pattern');
    fixPattern();
    S.tMoreOpen = S.tab === 'trends' && S.tPattern !== 'all';   // 세부 패턴이 걸린 링크면 펼친 채로
    if (S.tab === 'trends' && q.get('ex') === '1') S.tExclude = true;
    if (S.tab === 'trends' && q.get('pick') === 'all') S.tPick = 'all';
    const st = TR_OLD[q.get('state')] || q.get('state');
    if (S.tab === 'trends' && TR_STATES.includes(st)) S.tState = st;
    if (S.tab === 'trends' && ['rs', 'score', 'early', 'risk', 'return'].includes(q.get('sort'))) S.tSort = q.get('sort');
    S.presets = [...new Set((q.get('preset') || '').split(',').map((x) => x.trim()))].filter((k) => k && k !== OLD_BREAKOUT);
    const t = (q.get('tickers') || '').split(',').map((x) => x.trim().toUpperCase()).filter(Boolean);
    if (t.length) S.cmp = [...new Set(t)].slice(0, 3);
  }
  function writeUrl() {
    const q = new URLSearchParams();
    if (S.tab === 'compare') { q.set('tab', 'compare'); if (S.cmp.length) q.set('tickers', S.cmp.join(',')); }
    else if (S.tab === 'disclosures') { q.set('tab', 'disclosures'); if (S.dMarket !== 'ALL') q.set('market', S.dMarket); if (S.dCat !== 'ALL') q.set('cat', S.dCat);
      if (S.dQ) q.set('q', S.dQ); if (S.dMine) q.set('mine', '1'); }
    else if (S.tab === 'theme-news') { q.set('tab', 'theme-news');
      if (S.nView !== 'brief') q.set('view', S.nView);
      if (S.nView === 'buzz') { if (S.nMarket !== 'KR') q.set('market', S.nMarket); if (S.nSort !== 'ratio') q.set('sort', S.nSort); } }
    else if (S.tab === 'trends') { q.set('tab', 'trends'); if (S.tMarket !== 'ALL') q.set('market', S.tMarket); if (S.tPattern !== 'all') q.set('pattern', S.tPattern); if (S.tPick !== 'strong') q.set('pick', S.tPick);
      if (S.tExclude) q.set('ex', '1'); if (S.tState !== 'all') q.set('state', S.tState); if (S.tSort !== 'score') q.set('sort', S.tSort); }
    else { q.set('tab', 'screen'); if (S.market !== 'ALL') q.set('market', S.market); if (S.presets.length) q.set('preset', S.presets.join(',')); }
    const u = location.pathname + (q.toString() ? '?' + q.toString().replace(/%2C/g, ',') : '');
    history.replaceState(null, '', u);
  }

  // ── 탭 ─────────────────────────────────────────────────────────────────
  // dir: 1 다음 탭(오른쪽에서 들어옴) · -1 이전 탭(왼쪽에서) · 0 모션 없음. 클릭은 인덱스 차이로 자동 계산
  const RM = window.matchMedia ? matchMedia('(prefers-reduced-motion: reduce)') : null;
  function selectTab(t, focus, dir = 0) {
    const prev = S.tab;
    S.tab = t;
    $$('.sc-tab').forEach((b) => {
      const on = b.dataset.tab === t;
      b.classList.toggle('active', on); b.setAttribute('aria-selected', on); b.tabIndex = on ? 0 : -1;
      if (on && focus) b.focus();
    });
    TABS.forEach((x) => {
      const p = $('#scPanel-' + x);
      p.hidden = t !== x;
      p.classList.remove('sc-slide-l', 'sc-slide-r', 'sc-drag', 'sc-snap');
      p.style.removeProperty('--sc-dx');
    });
    if (dir && prev !== t && !(RM && RM.matches)) {
      const p = $('#scPanel-' + t);
      void p.offsetWidth;                               // 애니메이션 다시 시작
      p.classList.add(dir > 0 ? 'sc-slide-r' : 'sc-slide-l');
      p.addEventListener('animationend', () => p.classList.remove('sc-slide-l', 'sc-slide-r'), { once: true });
    }
    renderBasket();
    writeUrl();
    if (t === 'compare') loadCompare();
    if (t === 'trends' && !S.trends) loadTrends();
    if (t === 'disclosures' && Date.now() - (S.dAt || 0) > 60000) loadDisclosures();   // 탭을 다시 열면 1분 지난 경우만 새로
    if (t === 'theme-news') loadNewsView(false);
  }
  $$('.sc-tab').forEach((b, i, all) => {
    b.addEventListener('click', () => selectTab(b.dataset.tab, false, Math.sign(TABS.indexOf(b.dataset.tab) - TABS.indexOf(S.tab))));
    b.addEventListener('keydown', (e) => {
      if (e.key !== 'ArrowRight' && e.key !== 'ArrowLeft') return;
      const n = all[(i + (e.key === 'ArrowRight' ? 1 : all.length - 1)) % all.length].dataset.tab;
      selectTab(n, true, Math.sign(TABS.indexOf(n) - TABS.indexOf(S.tab)));
    });
  });

  // 모바일(≤767px) 본문 좌우 스와이프 — 홈 시장 현황과 같은 손맛: 8px 데드존 후 |dx|>|dy| 일 때만 수평 잠금(세로 스크롤은 그대로)
  (function bindSwipe() {
    const main = $('.sc-main');
    if (!main || !window.matchMedia) return;
    const mq = matchMedia('(max-width: 767px)');
    const SKIP = '.sc-tabs, .sc-seg, .sc-chips, .cmp-wrap, table, input, select, textarea, .modal, [role="dialog"]';
    const hScroll = (el) => {                           // 실제로 가로 스크롤 가능한 조상이 있으면 그쪽 제스처 우선
      for (let n = el; n && n !== main; n = n.parentElement) {
        if (n.scrollWidth > n.clientWidth + 2) { const ox = getComputedStyle(n).overflowX; if (ox === 'auto' || ox === 'scroll') return true; }
      }
      return false;
    };
    let sx = 0, sy = 0, st = 0, mode = null, panel = null;   // mode: null(판정 전) | 'h' | 'v'(무시)
    const idx = () => TABS.indexOf(S.tab);
    main.addEventListener('touchstart', (e) => {
      mode = null; panel = null;
      if (!mq.matches || e.touches.length !== 1 || e.target.closest(SKIP) || hScroll(e.target)) { mode = 'v'; return; }
      panel = $('#scPanel-' + S.tab);
      if (!panel || !panel.contains(e.target)) { mode = 'v'; return; }
      sx = e.touches[0].clientX; sy = e.touches[0].clientY; st = Date.now();
    }, { passive: true });
    main.addEventListener('touchmove', (e) => {
      if (mode === 'v' || !panel) return;
      const dx = e.touches[0].clientX - sx, dy = e.touches[0].clientY - sy;
      if (mode === null) {
        if (Math.abs(dx) < 8 && Math.abs(dy) < 8) return;
        mode = Math.abs(dx) > Math.abs(dy) ? 'h' : 'v';
        if (mode === 'v') return;
        panel.classList.remove('sc-snap', 'sc-slide-l', 'sc-slide-r');
        panel.classList.add('sc-drag');
      }
      const ok = dx < 0 ? idx() < TABS.length - 1 : idx() > 0;   // 끝 탭 바깥쪽은 약한 저항감만
      panel.style.setProperty('--sc-dx', `${Math.round(ok ? dx * 0.6 : dx * 0.15)}px`);
    }, { passive: true });
    const end = (e) => {
      if (mode !== 'h' || !panel) { mode = null; return; }
      mode = null;
      const p = panel; panel = null;
      const t = e.changedTouches && e.changedTouches[0];
      const dx = t ? t.clientX - sx : 0;
      const fast = Math.abs(dx) > 30 && Date.now() - st < 250;
      const d = dx < 0 ? 1 : -1, n = idx() + d;
      if ((Math.abs(dx) > 48 || fast) && n >= 0 && n < TABS.length) { selectTab(TABS[n], false, d); return; }
      p.classList.remove('sc-drag');                    // 제자리로 (transition 후 transform 해제 — 안쪽 sticky · fixed 영향 없음)
      p.classList.add('sc-snap');
      p.style.setProperty('--sc-dx', '0px');
      setTimeout(() => { p.classList.remove('sc-snap'); p.style.removeProperty('--sc-dx'); }, 240);
    };
    main.addEventListener('touchend', end, { passive: true });
    main.addEventListener('touchcancel', end, { passive: true });
  })();

  // ── 스크리너 ───────────────────────────────────────────────────────────
  async function loadMeta() {
    S.meta = await (await fetch('/api/screener/meta')).json();
    $('#scPresets').innerHTML = S.meta.presets.map((p) =>
      `<button type="button" class="sc-preset" data-p="${esc(p.key)}" aria-pressed="false"><span aria-hidden="true">${esc(p.emoji)}</span> ${esc(p.name)}</button>`).join('');
    $$('.sc-preset').forEach((b) => b.addEventListener('click', () => {
      const k = b.dataset.p, on = !S.presets.includes(k), pd = presetOf(k);       // 누를 때마다 켜고 끄기 — 켜진 것을 모두 만족하는 종목만
      S.presets = on ? [...S.presets, k] : S.presets.filter((x) => x !== k);
      const fixed = picked().some((p) => p.market);
      if (on && pd.market && S.market !== pd.market) { S.marketBefore = S.marketBefore || S.market; setMarket(pd.market); }   // 외인·기관 쌍끌이 → 한국 · 당일 모멘텀 등 → 미국 (그 시장에서 못 쓰는 프리셋은 풀림)
      else if (!fixed && S.marketBefore) setMarket(S.marketBefore);                 // 한 시장 전용이 모두 꺼지면 원래 시장으로
      if (!fixed) S.marketBefore = null;
      paintPresets();
      b.blur();                                   // 터치 기기에서 이전 버튼의 포커스·호버 잔상이 남지 않게
      $('#fSort').value = ''; runQuery();
    }));
    $('#fSort').innerHTML = '<option value="">프리셋 기본</option>' + S.meta.sorts.map((s) => `<option value="${s.key}">${esc(s.name)}</option>`).join('');
    fillSectors();
    paintMarketPresets();
  }
  const presetOf = (k) => S.meta && S.meta.presets.find((x) => x.key === k);
  const picked = () => S.presets.map(presetOf).filter(Boolean);                     // 켜진 프리셋 (누른 순서)
  const fits = (p, m) => !(p.hide || []).includes(m) && (!p.market || p.market === m);
  // 고른 시장에서 쓰지 않는 프리셋(서버 PRESETS 의 hide)은 버튼을 숨기고, 켜져 있던 것 중 이 시장에서 못 쓰는 것만 푼다
  function paintMarketPresets() {
    if (!S.meta) return;
    S.meta.presets.forEach((p) => {
      const b = $(`.sc-preset[data-p="${p.key}"]`);
      if (b) b.hidden = (p.hide || []).includes(S.market);
    });
    S.presets = picked().filter((p) => S.market === 'ALL' || fits(p, S.market)).map((p) => p.key);
  }
  function fillSectors() {
    const sel = $('#fSector'); const cur = sel.value;
    const groups = S.market === 'ALL' ? ['KR', 'US'] : [S.market];
    sel.innerHTML = '<option value="">전체 섹터</option>' + groups.map((m) =>
      `<optgroup label="${m === 'KR' ? '한국' : '미국'}">${S.meta.sectors[m].map((s) => `<option value="${esc(s.key)}">${esc(s.name)}</option>`).join('')}</optgroup>`).join('');
    if ([...sel.options].some((o) => o.value === cur)) sel.value = cur;
  }
  function setMarket(m) {
    S.market = m;
    $$('#scMarket button').forEach((x) => { const on = x.dataset.m === m; x.classList.toggle('active', on); x.setAttribute('aria-pressed', on); });
    fillSectors();
    paintMarketPresets();
  }
  $$('#scMarket button').forEach((b) => b.addEventListener('click', () => {
    if (S.meta) S.presets = picked().filter((p) => fits(p, b.dataset.m)).map((p) => p.key);      // 한 시장 전용 프리셋은 다른 시장(전체 포함)을 고르면 해제
    S.marketBefore = null;
    setMarket(b.dataset.m); runQuery();
  }));
  $('#fApply').addEventListener('click', () => runQuery());
  $('#fReset').addEventListener('click', () => {
    ['fSector', 'fFund', 'fRsiMin', 'fRsiMax', 'fPer', 'fUpside', 'fSort'].forEach((id) => { $('#' + id).value = ''; });
    $('#fOrder').value = 'desc'; S.presets = [];
    if (S.marketBefore) setMarket(S.marketBefore);           // 프리셋 때문에 바뀐 시장도 되돌린다
    S.marketBefore = null; runQuery();
  });
  $$('.sc-filter-grid input').forEach((i) => i.addEventListener('keydown', (e) => { if (e.key === 'Enter') runQuery(); }));

  let qSeq = 0;
  // 📐 차트 모양을 켰을 때만 보이는 고르기: 전체 · 위 ↑ · 아래 ↓
  function paintShapeGo() {
    const on = S.presets.includes('chart_shape');
    if (!on) S.shapeGo = 0;
    $('#scShapeGo').hidden = !on;
    $$('#scShapeGo button').forEach((b) => { const x = +b.dataset.go === S.shapeGo; b.classList.toggle('active', x); b.setAttribute('aria-pressed', x); });
  }
  $$('#scShapeGo button').forEach((b) => b.addEventListener('click', () => { S.shapeGo = +b.dataset.go; runQuery(); }));

  function paintPresets() {
    paintShapeGo();
    // 켜진 프리셋을 모두 강조 (모든 버튼의 상태를 매번 다시 씀)
    $$('.sc-preset').forEach((b) => { const on = S.presets.includes(b.dataset.p); b.classList.toggle('active', on); b.setAttribute('aria-pressed', on ? 'true' : 'false'); });
    // 모바일에서 '필터 ▾' 가 접혀 있어도 지금 프리셋이 보이게 (PC 는 CSS 로 숨김)
    const chip = $('#scPresetChip'), ps = picked(), n = ps.length, p0 = ps[0], names = ps.map((p) => p.name).join(' + ');
    if (chip) { chip.hidden = !n; chip.textContent = n ? `${p0.emoji} ${p0.name}${n > 1 ? ` 외 ${n - 1}개` : ''}` : ''; chip.title = n ? `${names} 프리셋 적용 중` : ''; chip.setAttribute('aria-label', n ? `적용 중인 프리셋 ${names} (누르면 필터 펼치기)` : '선택한 프리셋'); }
  }

  async function runQuery() {
    paintPresets();
    const ps = picked(), n = ps.length, names = ps.map((p) => p.name);
    $('#scPresetDesc').textContent = n > 1 ? `선택한 ${n}개 프리셋을 모두 만족하는 종목: ${names.join(' + ')}` : n ? `${ps[0].emoji} ${ps[0].desc}` : '프리셋을 누르면 바로 걸러 드려요. 아래에서 조건을 직접 정할 수도 있습니다.';
    writeUrl();
    const q = new URLSearchParams({ market: S.market, limit: '60' });
    if (n) q.set('preset', S.presets.join(','));
    if (S.shapeGo) q.set('shape_go', S.shapeGo);
    const map = { fSector: 'sector', fFund: 'min_fundamental', fRsiMin: 'min_rsi', fRsiMax: 'max_rsi', fPer: 'max_per', fUpside: 'min_upside', fSort: 'sort_by' };
    Object.entries(map).forEach(([id, k]) => { const v = $('#' + id).value; if (v !== '') q.set(k, v); });
    if ($('#fSort').value) q.set('order', $('#fOrder').value);
    const seq = ++qSeq;
    const list = $('#scList');
    list.classList.add('is-loading');
    let d;
    try { d = await (await fetch('/api/screener?' + q)).json(); } catch (e) { list.innerHTML = '<p class="ab-empty">불러오지 못했습니다.</p>'; return; }
    if (seq !== qSeq) return;
    list.classList.remove('is-loading');
    renderResults(d);
  }

  function coverageNote(c) {
    const parts = [];
    if (c.price_updated_at) parts.push(`시세 ${new Date(c.price_updated_at).toLocaleString('ko-KR', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false })} 기준`);
    if (c.with_fund < c.universe) parts.push(`펀더멘탈 집계 중 ${c.with_fund}/${c.universe}`);
    if (c.with_tech < c.universe) parts.push(`기술 지표 ${c.with_tech}/${c.universe}`);
    return parts.join(' · ');
  }

  // ── 선행지표 프리셋: 결과 행 근거 배지 (screener_signals) ──
  const eok = (v) => (v == null ? '—' : `${v > 0 ? '+' : v < 0 ? '−' : ''}${Math.abs(v / 1e8) >= 100 ? Math.round(Math.abs(v / 1e8)).toLocaleString('ko-KR') : Math.abs(v / 1e8).toFixed(1)}억`);
  function sigBadges(r, kind) {
    const g = r.signals || {}, b = [];
    const B = (t, cls = '') => `<span class="sc-sig ${cls}">${t}</span>`;
    if (kind === 'earn') {
      if (g.earn_beat_streak >= 2) b.push(B(`${g.earn_beat_streak}연속 Beat`, 'good'));
      else if (g.earn_beats_4q != null) b.push(B(`${g.earn_quarters || 4}분기 중 ${g.earn_beats_4q}회 Beat`, 'good'));
      if (g.earn_avg_surprise != null) b.push(B(`평균 ${pct(g.earn_avg_surprise, 1)}`, g.earn_avg_surprise > 0 ? 'up' : 'down'));
      if (g.earn_d_day != null && g.earn_d_day <= 30) b.push(B(`실적 ${g.earn_d_day === 0 ? 'D-DAY' : 'D-' + g.earn_d_day}`, 'hot'));
    } else if (kind === 'flow') {
      b.push(B(`외인 ${eok(g.flow_foreign_5d)}`, g.flow_foreign_5d > 0 ? 'up' : 'down'));
      b.push(B(`기관 ${eok(g.flow_inst_5d)}`, g.flow_inst_5d > 0 ? 'up' : 'down'));
      if (g.flow_foreign_streak >= 3) b.push(B(`외인 ${g.flow_foreign_streak}일 연속`, 'good'));
      if (g.flow_inst_streak >= 3) b.push(B(`기관 ${g.flow_inst_streak}일 연속`, 'good'));
    } else if (kind === 'lead') {                      // 🧭 주도 테마 (없으면 주도 섹터)
      if (r.lead_theme) b.push(B(`주도 테마 ${r.lead_theme.rank}위 · ${esc(r.lead_theme.name)}`, 'good'));
      else if (r.lead) b.push(B(`주도 ${r.lead.rank}위 · ${esc(r.lead.name)}`, 'good'));
      if (r.pullback) b.push(B('20일선 눌림목', 'hot'));
      else if (r.ma20_gap != null) b.push(B(`20일선 ${pct(r.ma20_gap, 1)}`));
      if (r.fundamental_score == null) b.push(B('펀더멘탈 집계 전'));
    } else if (kind === 'shape' && r.shape) {          // 📐 차트 모양
      const g2 = r.shape.gap_pct, { side, go } = r.shape;      // 화살표는 모양의 이름풀이일 뿐 (매수 · 매도 색 없음)
      b.push(B(`${esc(r.shape.name)} ${side > 0 ? '↑' : side < 0 ? '↓' : '↕'}`));
      b.push(B(g2 == null ? '—' : g2 * go >= 0 ? `완성까지 ${pct(g2, 1)}` : go > 0 ? '완성선 위' : '완성선 아래'));
    } else if (kind === 'short') {
      if (isKR(r.ticker)) {
        if (g.short_bal_pct != null) b.push(B(`잔고 ${g.short_bal_pct.toFixed(2)}%`, g.short_bal_pct >= 2 ? 'hot' : ''));
        if (g.short_bal_chg_5d != null) b.push(B(`5일 ${g.short_bal_chg_5d > 0 ? '+' : ''}${g.short_bal_chg_5d.toFixed(2)}%p`, g.short_bal_chg_5d < 0 ? 'good' : 'down'));
      } else {
        if (g.short_pct != null) b.push(B(`공매도 ${g.short_pct.toFixed(1)}%`, g.short_pct >= 15 ? 'hot' : ''));
        if (g.short_ratio != null) b.push(B(`청산 ${g.short_ratio.toFixed(1)}일`));
        if (r.volume_ratio != null) b.push(B(`거래량 ${r.volume_ratio.toFixed(1)}배`, r.volume_ratio >= 1.5 ? 'good' : ''));
      }
    }
    return b.join('') || NO_SIG;
  }
  const NO_SIG = '<span class="ab-muted">—</span>';
  // 켜진 프리셋들의 근거 배지를 누른 순서대로 이어 붙인다 (자료 없는 종류의 '—' 는 모두 없을 때만)
  const allBadges = (r, kinds) => kinds.map((k) => sigBadges(r, k)).filter((h) => h !== NO_SIG).join('') || NO_SIG;
  // 📐 차트 모양 작은 그림: 회색 주가 선 + 흰 모양 선 (서버 chart_shapes.near_shape 값 그대로, 매수 · 매도 색 없음)
  function shapeSpark(x, w, h) {
    const last = x.line.length - 1, gs = x.segs.concat(x.thin);
    const vs = x.line.concat(...gs.map((g) => [g[1], g[3]]));
    const lo = Math.min(...vs), hi = Math.max(...vs), span = (hi - lo) || 1, denom = last || 1;
    const X = (i) => (2 + (i / denom) * (w - 4)).toFixed(1), Y = (v) => (2 + (1 - (v - lo) / span) * (h - 4)).toFixed(1);
    const seg = (g, extra) => `<line x1="${X(g[0])}" y1="${Y(g[1])}" x2="${X(g[2])}" y2="${Y(g[3])}" stroke="var(--text)" ${extra}/>`;
    return `<svg class="shape" viewBox="0 0 ${w} ${h}" width="${w}" height="${h}" fill="none" stroke-linecap="round" aria-hidden="true" focusable="false">`
      + `<polyline points="${x.line.map((v, i) => X(i) + ',' + Y(v)).join(' ')}" stroke="var(--text-soft3, #7d8ca1)" stroke-width="1.2" stroke-linejoin="round"/>`
      + x.segs.map((g) => seg(g, 'stroke-width="1.6"')).join('') + x.thin.map((g) => seg(g, 'stroke-width="1" stroke-dasharray="3 3" opacity=".6"')).join('') + '</svg>';
  }
  function sigCoverage(d, kind) {
    const sm = d.signal_meta || {};
    const have = (kind === 'earn' ? sm.with_earn : kind === 'flow' ? sm.with_flow : sm.with_short) || 0;
    const need = (kind === 'flow' ? (sm.kr_universe || sm.universe) : sm.universe) || 0;
    return { have, need };
  }
  function signalEmpty(d, kind) {
    const { have, need } = sigCoverage(d, kind);
    if (need && have < need * 0.9) {
      return `선행지표를 모으는 중이에요 (${have.toLocaleString('ko-KR')}/${need.toLocaleString('ko-KR')}종목). 서버가 천천히 채우니 잠시 뒤 다시 확인해 주세요.`;
    }
    return '지금은 조건에 맞는 종목이 없어요. 시장을 바꾸거나 다른 프리셋을 눌러 보세요.';
  }

  function renderResults(d) {
    const c = d.meta || {};
    const ps = d.presets || (d.preset ? [d.preset] : []), sigKind = ps.length === 1 && ps[0].signal;
    const bKinds = [...new Set(ps.map((p) => p.signal || p.badges).filter(Boolean))];      // 근거 배지 열: 선행지표 · 주도 섹터 · 차트 모양
    if (d.market && d.market !== S.market) { setMarket(d.market); writeUrl(); }    // 서버가 한 시장 전용 프리셋으로 시장을 맞춘 경우
    const cov = ps.filter((p) => p.signal).map((p) => sigCoverage(d, p.signal)).sort((a, b) => a.have / (a.need || 1) - b.have / (b.need || 1))[0];      // 여러 개면 가장 덜 모인 것
    $('#scAsof').textContent = coverageNote(c) + (cov && cov.need && cov.have < cov.need ? ` · 선행지표 수집 중 ${cov.have}/${cov.need}` : '');
    $('#scCount').textContent = `${d.total.toLocaleString('ko-KR')}종목`;
    $('#scNote').textContent = d.total > d.items.length ? ` · 상위 ${d.items.length}개 표시` : '';
    const list = $('#scList');
    if (!c.with_price) {
      list.innerHTML = '<p class="ab-empty">아직 첫 집계 전입니다. 서버가 시세를 모으는 중이에요 (몇 분 걸려요). 잠시 후 새로고침해 주세요.</p>';
      return;
    }
    if (!d.items.length && ps.length > 1) {
      list.innerHTML = '<p class="ab-empty">선택한 프리셋 조건을 모두 만족하는 종목이 없어요. 일부 프리셋을 해제해 보세요.</p>';
      return;
    }
    if (!d.items.length && d.preset && d.preset.key === 'leading_sector') {
      // 60일선은 서버가 일봉을 받아 채운다 — 비어 있으면 '수집 중'으로 안내
      const have = c.with_ma60 || 0, need = c.with_price || 0;
      const label = '60일선 지표';
      let msg = '지금은 조건에 맞는 종목이 없어요. 시장을 바꾸거나 다른 프리셋을 눌러 보세요.';
      if (need && have < need * 0.9) msg = `${label} 수집 중이에요 (${have.toLocaleString('ko-KR')}/${need.toLocaleString('ko-KR')}종목). 서버가 일봉을 받아 채우는 중이니 잠시 뒤 다시 확인해 주세요.`;
      else if (!(d.leading || []).length && !(d.leading_themes || []).length) msg = '주도 섹터를 계산할 시세가 아직 부족해요. 잠시 뒤 다시 확인해 주세요.';
      list.innerHTML = `<p class="ab-empty">${msg}</p>`;
      return;
    }
    if (!d.items.length && sigKind) {
      list.innerHTML = `<p class="ab-empty">${signalEmpty(d, sigKind)}</p>`;
      return;
    }
    if (!d.items.length && bKinds[0] === 'shape') {
      list.innerHTML = '<p class="ab-empty">지금은 거의 완성된 모양이 없어요. 장이 끝나면 새로 찾아요.</p>';
      return;
    }
    if (!d.items.length) {
      const fundNote = c.with_fund < c.universe ? ` 펀더멘탈 점수는 아직 ${c.with_fund}/${c.universe}종목만 집계돼 결과가 적을 수 있어요.` : '';
      list.innerHTML = `<p class="ab-empty">조건에 맞는 종목이 없습니다.${fundNote}</p>`;
      return;
    }
    list.innerHTML = `<div class="ab-scroll"><table class="ab-table sc-table">
      <thead><tr><th>종목</th><th class="num">현재가</th><th class="num">등락률</th><th class="num">펀더멘탈</th><th class="num">RSI</th>
        <th class="num">PER (TTM)</th><th class="num">상승여력</th>${bKinds.length ? '<th class="sc-sig-h">근거</th>' : ''}<th class="sc-act-h"><span class="sr-only">관심 · 비교</span></th></tr></thead>
      <tbody>${d.items.map((r) => `<tr>
        <td data-label="종목"><div class="lg-id">${(window.renderStockLogo ? renderStockLogo(r.ticker, r.name, 'md') : '')}<div class="lg-id-text"><a href="/stock/${encodeURIComponent(r.ticker)}" class="sc-name" title="${esc(r.name)}">${esc(r.name)}</a>
          <span class="ab-muted">${esc(r.ticker)}${r.sector_name ? ' · ' + esc(r.sector_name) : ''}</span>
          ${r.ai_strategies ? `<span class="sc-ai">AI 신호 ${r.ai_strategies.length}</span>` : ''}</div></div></td>
        <td class="num" data-label="현재가">${px(r.price, r.ticker)}</td>
        <td class="num ${dir(r.change_pct)}" data-label="등락률">${pct(r.change_pct)}</td>
        <td class="num" data-label="펀더멘탈">${r.fundamental_score == null ? '<span class="ab-muted">집계 중</span>' : `<span class="sc-score s${Math.floor(r.fundamental_score / 20)}">${Math.round(r.fundamental_score)}</span>`}</td>
        <td class="num" data-label="RSI">${num(r.rsi14, 0)}</td>
        <td class="num" data-label="PER (TTM)">${r.per == null ? '—' : num(r.per, 1, 'x')}</td>
        <td class="num ${dir(r.upside_pct)}" data-label="상승여력">${pct(r.upside_pct, 1)}</td>
        ${bKinds.length ? `<td class="sc-sig-td" data-label="근거">${bKinds.includes('shape') && r.shape
          ? `<div class="shape-cell">${shapeSpark(r.shape, 84, 34)}<div class="sc-sigs">${allBadges(r, bKinds)}</div></div>` : `<div class="sc-sigs">${allBadges(r, bKinds)}</div>`}</td>` : ''}
        <td class="sc-act" data-label="">
          <button type="button" class="sc-star" data-t="${esc(r.ticker)}" data-n="${esc(r.name)}" aria-pressed="false" aria-label="${esc(r.name)} 관심종목">${STAR(false)}</button>
          <button type="button" class="sc-add" data-t="${esc(r.ticker)}" data-n="${esc(r.name)}"></button>
        </td></tr>`).join('')}</tbody></table></div>
      <div class="sc-mcards">${d.items.map((r) => scCard(r, bKinds)).join('')}</div>`;
    // 모바일 카드: 빈 곳을 누르면 종목 상세 (버튼 · 링크는 각자 동작).
    // 비교 담기 · ★ 는 누르는 순간 안쪽 아이콘을 다시 그려 e.target 이 문서에서 떨어지므로 이벤트 경로로 판정
    $$('.sc-mcard', list).forEach((c) => c.addEventListener('click', (e) => {
      if (e.composedPath().some((el) => el.matches && el.matches('button, a'))) return;
      if (window.getSelection && String(window.getSelection())) return;
      location.href = c.dataset.href;
    }));
    paintRowButtons();
    $$('.sc-add', list).forEach((b) => b.addEventListener('click', () => toggleBasket(b.dataset.t, b.dataset.n)));
    $$('.sc-star', list).forEach((b) => b.addEventListener('click', () => toggleStar(b)));
  }

  // 모바일(≤ 640px) 결과 카드 — 추세 셋업 카드와 같은 3단: ① 로고 · 이름 · 티커·업종 / 펀더 점수 · ★ · + ② 큰 현재가 · 등락률 ③ RSI | PER | 상승여력 스트립
  function scCard(r, bKinds) {
    const t = esc(r.ticker), n = esc(r.name), shape = bKinds.includes('shape');
    const fs = r.fundamental_score;
    const fund = fs == null ? '<span class="scm-fund none">펀더 —</span>' : `<span class="scm-fund s${Math.floor(fs / 20)}">펀더 ${Math.round(fs)}</span>`;
    return `<div class="card sc-mcard" data-href="/stock/${encodeURIComponent(r.ticker)}">
      <div class="scm-r1">
        <div class="tr-id2">${window.renderStockLogo ? renderStockLogo(r.ticker, r.name, 'md') : ''}<div class="tr-nm"><a href="/stock/${encodeURIComponent(r.ticker)}" class="sc-name">${n}</a><span>${t}${r.sector_name ? ' · ' + esc(r.sector_name) : ''}</span></div></div>
        <div class="scm-acts">${fund}
          <button type="button" class="sc-star" data-t="${t}" data-n="${n}" aria-pressed="false" aria-label="${n} 관심종목">${STAR(false)}</button>
          <button type="button" class="sc-add" data-t="${t}" data-n="${n}"></button></div>
      </div>
      <div class="scm-r2${shape ? ' with-shape' : ''}">
        <div class="tr-pr"><strong>${px(r.price, r.ticker)}</strong><span class="${dir(r.change_pct)}">${pct(r.change_pct)}</span>${r.ai_strategies ? `<span class="sc-ai">AI 신호 ${r.ai_strategies.length}</span>` : ''}</div>${shape && r.shape ? shapeSpark(r.shape, 124, 44) : ''}
      </div>
      <div class="scm-strip">
        <div><span>RSI(14)</span><b>${num(r.rsi14, 0)}</b></div>
        <div><span>PER(TTM)</span><b>${r.per == null ? '—' : num(r.per, 1, 'x')}</b></div>
        <div><span>상승여력</span><b class="${dir(r.upside_pct)}">${pct(r.upside_pct, 1)}</b></div>
      </div>
      ${bKinds.length ? `<div class="sc-sigs">${allBadges(r, bKinds)}</div>` : ''}
    </div>`;
  }

  function paintRowButtons() {
    $$('.sc-add').forEach((b) => {
      const on = S.basket.some((x) => x.t === b.dataset.t);
      b.innerHTML = on ? `${ICON_CHECK}<span>담김</span>` : `${ICON_PLUS}<span>비교 담기</span>`;
      b.classList.toggle('on', on); b.setAttribute('aria-pressed', on);
      b.setAttribute('aria-label', `${b.dataset.n} ${on ? '비교에서 빼기' : '비교 담기'}`);   // 모바일에서 글자를 숨겨도 이름이 남게
    });
    $$('.sc-star').forEach((b) => {
      const on = !!(window.SAWatch && S.loggedIn && SAWatch.has(b.dataset.t));
      b.innerHTML = STAR(on); b.classList.toggle('on', on); b.setAttribute('aria-pressed', on);
      b.title = on ? '관심종목에서 빼기' : '관심종목에 추가';
    });
  }

  async function toggleStar(b) {
    if (!S.loggedIn) { toast('관심종목은 로그인 후 쓸 수 있어요.'); return; }
    b.disabled = true;
    try { SAWatch.has(b.dataset.t) ? await SAWatch.remove(b.dataset.t) : await SAWatch.add(b.dataset.t, b.dataset.n); }
    catch (e) { toast(e.message || '처리하지 못했습니다'); }
    b.disabled = false; paintRowButtons();
  }

  // ── 비교 바구니 ────────────────────────────────────────────────────────
  function toggleBasket(t, n) {
    const i = S.basket.findIndex((x) => x.t === t);
    if (i >= 0) S.basket.splice(i, 1);
    else if (S.basket.length >= 3) { toast('비교는 최대 3종목까지 담을 수 있어요.'); return; }
    else S.basket.push({ t, n });
    store.set('scBasket', S.basket); paintRowButtons(); renderBasket();
  }
  const MOB = window.matchMedia('(max-width: 767px)');
  function renderBasket() {
    const el = $('#scBasket');
    // PC: 스크리너·추세 셋업 공용 비교 바구니 · 모바일: 스크리너 탭에서만 (공시·추세 셋업에서는 화면을 가리지 않게 숨김)
    const show = S.basket.length > 0 && (MOB.matches ? S.tab === 'screen' : S.tab !== 'compare');
    el.classList.toggle('hidden', !show);
    document.body.classList.toggle('has-basket', show);
    if (!show) return;
    $('#scBasketItems').innerHTML = S.basket.map((x) =>
      `<span class="sc-chip">${esc(x.n)}<button type="button" data-t="${esc(x.t)}" aria-label="${esc(x.n)} 빼기">${ICON_X}</button></span>`).join('');
    $$('#scBasketItems button').forEach((b) => b.addEventListener('click', () => toggleBasket(b.dataset.t)));
    const go = $('#scBasketGo');
    go.disabled = S.basket.length < 2;
    go.innerHTML = S.basket.length < 2
      ? `<span class="sc-go-pc">${S.basket.length}개 선택됨 · 1개 더 담아 주세요</span><span class="sc-go-m">1개 더 담기</span>`
      : `<span class="sc-go-pc">${S.basket.length}개 선택됨 · 나란히 비교하기 →</span><span class="sc-go-m">나란히 비교 →</span>`;
    $('#scBasketCount').textContent = `${S.basket.length}개 선택됨`;
  }
  if (MOB.addEventListener) MOB.addEventListener('change', renderBasket);
  $('#scBasketClear').addEventListener('click', () => {
    S.basket = []; store.set('scBasket', S.basket); paintRowButtons(); renderBasket();
  });
  // 모바일: 상단 프리셋·안내는 '필터 ▾' 로 접기 (PC 에서는 버튼이 보이지 않음)
  $('#scPresetChip').addEventListener('click', () => { const f = $('#scPanel-screen .sc-mfilter'); if (f && f.getAttribute('aria-expanded') !== 'true') f.click(); });
  $$('.sc-mfilter').forEach((b) => b.addEventListener('click', () => {
    const card = b.closest('.card');
    const open = !card.classList.contains('m-open');
    card.classList.toggle('m-open', open);
    b.setAttribute('aria-expanded', open ? 'true' : 'false');
  }));
  $('#scBasketGo').addEventListener('click', () => {
    S.cmp = S.basket.map((x) => x.t);
    S.basket.forEach((x) => { names[x.t] = x.n; });
    selectTab('compare');
    window.scrollTo({ top: 0, behavior: 'smooth' });
  });

  let toastT;
  function toast(msg) {
    let el = $('#scToast');
    if (!el) { el = document.createElement('div'); el.id = 'scToast'; el.className = 'sc-toast'; el.setAttribute('role', 'status'); document.body.appendChild(el); }
    el.textContent = msg; el.classList.add('show');
    clearTimeout(toastT); toastT = setTimeout(() => el.classList.remove('show'), 2400);
  }

  // ── 비교 ───────────────────────────────────────────────────────────────
  const names = {};
  const COLORS = ['#3987e5', '#d95926', '#199e70'];       // 어두운 바탕 · 흰 바탕 모두 명암비 3 이상이라 테마와 관계없이 같은 색

  function renderPicked() {
    $('#cmpPicked').innerHTML = S.cmp.length ? S.cmp.map((t, i) =>
      `<span class="sc-chip" style="--c:${COLORS[i]}"><i class="sc-dot" aria-hidden="true"></i>${(window.renderStockLogo ? renderStockLogo(t, names[t], 'xs') : '')}${names[t] ? `${esc(names[t])}<span class="ab-muted">${esc(t)}</span>` : esc(t)}
        <button type="button" data-t="${esc(t)}" aria-label="${esc(names[t] || t)} 빼기">${ICON_X}</button></span>`).join('')
      : '<span class="ab-muted">비교할 종목을 2~3개 골라 주세요.</span>';
    $$('#cmpPicked button').forEach((b) => b.addEventListener('click', () => { S.cmp = S.cmp.filter((x) => x !== b.dataset.t); loadCompare(); }));
    $('#cmpInput').disabled = S.cmp.length >= 3;
    $('#cmpInput').placeholder = S.cmp.length >= 3 ? '최대 3종목까지 비교할 수 있어요' : '종목명 또는 티커로 추가 (최대 3개)';
  }

  // 자동완성 (기존 /api/search 재사용)
  let acItems = [], acIdx = -1, acTimer;
  const inp = $('#cmpInput'), ac = $('#cmpAc');
  inp.addEventListener('input', () => {
    clearTimeout(acTimer);
    const q = inp.value.trim();
    if (!q) { ac.classList.add('hidden'); return; }
    acTimer = setTimeout(async () => {
      try { acItems = await (await fetch('/api/search?q=' + encodeURIComponent(q))).json(); } catch (e) { acItems = []; }
      acIdx = -1;
      if (!acItems.length) { ac.classList.add('hidden'); return; }
      ac.innerHTML = acItems.map((it, i) => `<div class="autocomplete-item" role="option" data-i="${i}">
        ${(window.renderStockLogo ? renderStockLogo(it.symbol, it.name, 'xs') : '')}<span class="ac-symbol">${esc(it.symbol)}</span><span class="ac-name">${esc(it.name)}</span><span class="ac-exchange">${esc(it.exchange || '')}</span></div>`).join('');
      $$('.autocomplete-item', ac).forEach((el) => el.addEventListener('mousedown', (e) => { e.preventDefault(); pick(acItems[+el.dataset.i]); }));
      ac.classList.remove('hidden');
    }, 180);
  });
  inp.addEventListener('keydown', (e) => {
    if (ac.classList.contains('hidden')) { if (e.key === 'Enter' && inp.value.trim()) { e.preventDefault(); inp.dispatchEvent(new Event('input')); } return; }
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault(); acIdx = Math.max(0, Math.min(acItems.length - 1, acIdx + (e.key === 'ArrowDown' ? 1 : -1)));
      $$('.autocomplete-item', ac).forEach((el, i) => el.classList.toggle('active', i === acIdx));
    } else if (e.key === 'Enter') { e.preventDefault(); pick(acItems[Math.max(0, acIdx)]); }
    else if (e.key === 'Escape') ac.classList.add('hidden');
  });
  inp.addEventListener('blur', () => setTimeout(() => ac.classList.add('hidden'), 120));
  function pick(it) {
    if (!it) return;
    ac.classList.add('hidden'); inp.value = '';
    const t = it.symbol.toUpperCase();
    if (S.cmp.includes(t)) { toast('이미 담긴 종목이에요.'); return; }
    if (S.cmp.length >= 3) { toast('최대 3종목까지 비교할 수 있어요.'); return; }
    names[t] = it.name; S.cmp.push(t); loadCompare();
  }
  $$('#cmpExamples button').forEach((b) => b.addEventListener('click', () => { S.cmp = b.dataset.t.split(','); loadCompare(); }));

  let cmpSeq = 0, cmpData = null;
  async function loadCompare() {
    writeUrl(); renderPicked();
    const body = $('#cmpBody');
    if (S.cmp.length < 2) {
      body.innerHTML = `<div class="card"><p class="ab-empty">${S.cmp.length ? '한 종목을 더 골라 주세요.' : '위에서 종목을 검색하거나 예시를 눌러 2~3종목을 비교해 보세요.'}</p></div>`;
      cmpData = null; return;
    }
    const seq = ++cmpSeq;
    body.innerHTML = `<div class="card"><p class="ab-muted">불러오는 중... (처음 보는 종목은 재무 데이터를 받느라 몇 초 걸릴 수 있어요)</p></div>`;
    let d;
    try {
      const r = await fetch('/api/compare?tickers=' + encodeURIComponent(S.cmp.join(',')));
      d = await r.json(); if (!r.ok) throw new Error(d.error || '실패');
    } catch (e) { if (seq === cmpSeq) body.innerHTML = `<div class="card"><p class="ab-empty">비교 데이터를 불러오지 못했습니다. ${esc(e.message || '')}</p></div>`; return; }
    if (seq !== cmpSeq) return;
    d.items.forEach((x) => { names[x.ticker] = x.name; });
    renderPicked();
    cmpData = d;
    renderCompare(d);
  }

  let chart = null, lines = [];
  function renderCompare(d) {
    const body = $('#cmpBody');
    body.innerHTML = `
      <section class="card sc-chart-card" aria-labelledby="cmpChartTitle">
        <div class="ab-chart-head">
          <h2 class="card-title" id="cmpChartTitle">상대 수익률 (시작일 0%)</h2>
          <div class="ab-periods" role="group" aria-label="기간">
            ${['3M', '6M', '1Y'].map((p) => `<button type="button" class="ab-period${S.period === p ? ' active' : ''}" data-p="${p}" aria-pressed="${S.period === p}">${p}</button>`).join('')}
          </div>
        </div>
        <div class="ab-legend" id="cmpLegend"></div>
        <div id="cmpChart" class="ab-chart"></div>
        <details class="ab-table-view"><summary>표로 보기</summary><div id="cmpRetTable"></div></details>
      </section>
      <section class="card" aria-labelledby="cmpTblTitle">
        <h2 class="card-title" id="cmpTblTitle">항목별 비교</h2>
        <p class="ab-muted sc-tbl-hint">각 줄에서 더 유리한 값에 <span class="sc-best-badge">우위</span> 표시를 붙였어요. 시세·기간이 다른 시장끼리는 통화가 다릅니다.</p>
        <div class="ab-scroll">${compareTable(d.items)}</div>
      </section>`;
    window.SAUi && SAUi.slideTabs($('.ab-periods', body));
    $$('.ab-period', body).forEach((b) => b.addEventListener('click', () => {
      S.period = b.dataset.p;
      $$('.ab-period', body).forEach((x) => { const on = x === b; x.classList.toggle('active', on); x.setAttribute('aria-pressed', on); });
      drawChart(d);
    }));
    chart = null;
    drawChart(d);
  }

  function drawChart(d) {
    const wrap = $('#cmpChart');
    if (!wrap || !window.LightweightCharts) return;
    if (!chart) {
      const look = window.SATheme.chart();
      chart = LightweightCharts.createChart(wrap, {
        autoSize: true,
        layout: { background: { color: 'transparent' }, textColor: look.text, fontFamily: 'inherit' },
        grid: { vertLines: { visible: false }, horzLines: { color: look.grid } },
        rightPriceScale: { borderVisible: false }, timeScale: { borderVisible: false }, crosshair: { mode: 0 },
        localization: { priceFormatter: (v) => (v == null || !isFinite(v)) ? '' : `${v > 0 ? '+' : ''}${v.toFixed(1)}%` },
      });
      chart.subscribeCrosshairMove((p) => legend(p));
      lines = [];
    }
    lines.forEach((l) => chart.removeSeries(l.s));
    lines = d.items.map((it, i) => {
      const s = chart.addLineSeries({ color: COLORS[i], lineWidth: 2, priceLineVisible: false, lastValueVisible: false });
      const data = ((it.series || {})[S.period] || []).map((p) => ({ time: p.date, value: p.value }));
      s.setData(data);
      return { s, it, data, color: COLORS[i] };
    });
    const n = Math.max(0, ...lines.map((l) => l.data.length));
    if (n > 1) {
      // 첫 봉이 왼쪽 경계에 붙으면 첫 날짜 라벨이 잘린다 → 앞뒤로 데이터 폭의 약 4%(최소 2칸) 여백
      const pad = Math.max(2, Math.round(n * 0.04));
      chart.timeScale().setVisibleLogicalRange({ from: -pad, to: n - 1 + Math.max(1, Math.round(pad / 2)) });
    } else chart.timeScale().fitContent();
    legend(null);
    $('#cmpRetTable').innerHTML = `<table class="ab-table"><thead><tr><th>종목</th><th class="num">3M</th><th class="num">6M</th><th class="num">1Y</th></tr></thead><tbody>${
      d.items.map((it) => `<tr><td>${esc(it.name)}</td>${['3M', '6M', '1Y'].map((k) => `<td class="num ${dir((it.returns || {})[k])}">${pct((it.returns || {})[k], 1)}</td>`).join('')}</tr>`).join('')}</tbody></table>`;
  }
  window.addEventListener('sa:themechange', () => {
    const look = window.SATheme.chart();
    if (chart) chart.applyOptions({ layout: { textColor: look.text }, grid: { horzLines: { color: look.grid } } });
  });
  function legend(param) {
    const el = $('#cmpLegend'); if (!el) return;
    el.innerHTML = lines.map(({ s, it, data, color }) => {
      let v = null;
      if (param && param.seriesData && param.seriesData.get(s)) v = param.seriesData.get(s).value;
      else if (data.length) v = data[data.length - 1].value;
      return `<span class="ab-leg"><i style="background:${color}"></i>${esc(it.name)} <b>${v == null ? '—' : pct(v, 1)}</b></span>`;
    }).join('');
  }

  // 비교 표: [라벨, 값 꺼내기, 표시, 더 좋은 쪽('high'|'low'|null), 섹션]
  function compareTable(items) {
    const yes = (b) => b == null ? '—' : b ? '정배열' : '아님';
    const rows = [
      ['기본 시세'],
      ['현재가', (x) => x.price, (x) => px(x.price, x.ticker), null],
      ['오늘 등락률', (x) => x.change_pct, (x) => `<span class="${dir(x.change_pct)}">${pct(x.change_pct)}</span>`, 'high', 2],
      ['시가총액', (x) => x.market_cap, (x) => cap(x.market_cap, x.ticker), null],
      ['52주 범위 위치', (x) => x.pos52, (x) => x.pos52 == null ? '—' : `<span class="sc-bar52" aria-hidden="true"><i style="left:${x.pos52}%"></i></span> ${x.pos52}%`, null],
      ['펀더멘탈'],
      ['종합 점수', (x) => x.fundamental_score, (x) => num(x.fundamental_score, 0), 'high', 0],
      ['퀄리티', (x) => x.quality_score, (x) => num(x.quality_score, 0), 'high', 0],
      ['가치', (x) => x.value_score, (x) => num(x.value_score, 0), 'high', 0],
      ['성장', (x) => x.growth_score, (x) => num(x.growth_score, 0), 'high', 0],
      ['모멘텀', (x) => x.momentum_score, (x) => num(x.momentum_score, 0), 'high', 0],
      ['밸류에이션'],
      ['PER (TTM)', (x) => (x.per > 0 ? x.per : null), (x) => x.per == null ? '—' : num(x.per, 1, 'x'), 'low'],
      ['선행 PER', (x) => (x.forward_per > 0 ? x.forward_per : null), (x) => x.forward_per == null ? '—' : num(x.forward_per, 1, 'x'), 'low'],
      ['PBR', (x) => (x.pbr > 0 ? x.pbr : null), (x) => x.pbr == null ? '—' : num(x.pbr, 2, 'x'), 'low', 2],
      ['배당수익률', (x) => x.dividend_yield, (x) => x.dividend_yield == null ? '—' : num(x.dividend_yield, 2, '%'), 'high', 2],
      ['목표가 상승여력', (x) => x.upside_pct, (x) => `<span class="${dir(x.upside_pct)}">${pct(x.upside_pct, 1)}</span>`, 'high'],
      ['기술 지표'],
      ['추세 점수', (x) => x.trend_score, (x) => num(x.trend_score, 0), 'high', 0],
      ['이동평균', (x) => (x.ma_aligned == null ? null : x.ma_aligned ? 1 : 0), (x) => yes(x.ma_aligned), 'high', 0],
      ['RSI(14)', (x) => x.rsi14, (x) => num(x.rsi14, 0), null],
      ['볼린저 위치', (x) => x.bb_pos, (x) => num(x.bb_pos, 0, '%'), null],
      ['거래량 (20일 평균 대비)', (x) => x.volume_ratio, (x) => x.volume_ratio == null ? '—' : num(x.volume_ratio, 2, '배'), null],
      ['수익률'],
      ['3개월', (x) => (x.returns || {})['3M'], (x) => `<span class="${dir((x.returns || {})['3M'])}">${pct((x.returns || {})['3M'], 1)}</span>`, 'high'],
      ['6개월', (x) => (x.returns || {})['6M'], (x) => `<span class="${dir((x.returns || {})['6M'])}">${pct((x.returns || {})['6M'], 1)}</span>`, 'high'],
      ['1년', (x) => (x.returns || {})['1Y'], (x) => `<span class="${dir((x.returns || {})['1Y'])}">${pct((x.returns || {})['1Y'], 1)}</span>`, 'high'],
    ];
    const head = `<thead><tr><th scope="col">항목</th>${items.map((x, i) =>
      `<th scope="col"><div class="lg-id sc-cmp-id"><span class="sc-dot" style="--c:${COLORS[i]}" aria-hidden="true"></span>${(window.renderStockLogo ? renderStockLogo(x.ticker, x.name, 'md') : '')}<div class="lg-id-text"><a href="/stock/${encodeURIComponent(x.ticker)}">${esc(x.name)}</a><div class="ab-muted">${esc(x.ticker)}</div></div></div></th>`).join('')}</tr></thead>`;
    const body = rows.map((r) => {
      if (r.length === 1) return `<tr class="sc-sec"><th colspan="${items.length + 1}" scope="rowgroup">${r[0]}</th></tr>`;
      const [label, get, show, better, dec = 1] = r;
      // 화면에 보이는 자릿수로 비교 (3.07 과 3.12 가 둘 다 '3.1x' 로 보이면 동점 → 배지 없음)
      const vals = items.map((x) => { const v = get(x); return v == null || !isFinite(v) ? null : Number(Number(v).toFixed(dec)); });
      let best = -1;
      const valid = vals.map((v, i) => [v, i]).filter(([v]) => v != null && isFinite(v));
      if (better && valid.length >= 2) {
        const tgt = better === 'high' ? Math.max(...valid.map((a) => a[0])) : Math.min(...valid.map((a) => a[0]));
        const winners = valid.filter(([v]) => v === tgt);
        if (winners.length === 1) best = winners[0][1];       // 동점이면 표시 안 함
      }
      return `<tr><th scope="row">${label}</th>${items.map((x, i) =>
        `<td class="num${i === best ? ' sc-best' : ''}">${show(x)}${i === best ? ' <span class="sc-best-badge">우위</span>' : ''}</td>`).join('')}</tr>`;
    }).join('');
    return `<table class="ab-table sc-cmp">${head}<tbody>${body}</tbody></table>`;
  }

  // ── 추세 셋업 (장 마감 확정 + 장중 돌파) ───────────────────────────────
  const PATTERNS = {
    all: () => true, perfect: (i) => i.perfect, breakout: (i) => i.breakout,
    stage2: (i) => i.stage2, high52: (i) => i.new_high,
    b2: (i) => i.rs_rank != null && i.rs_rank <= 6,                                   // 주도주 Top 6 — 미국 시장을 골랐을 때만
    b4: (i) => !!i.breakout20 && i.rs_pct != null && i.rs_pct <= 15,                  // 20일 고가 돌파 · 강세 상위 15%
  };
  function fixPattern() { if (S.tPattern === 'b2' && S.tMarket !== 'US') S.tPattern = 'all'; }   // 숨은 패턴이 걸린 채 남지 않게
  const MK = { KR: '한국', US: '미국' };
  const hm = (iso) => new Date(iso).toLocaleTimeString('ko-KR', { hour: '2-digit', minute: '2-digit', hour12: false });
  const md = (d) => { const [, m, dd] = d.split('-'); return `${+m}/${+dd}`; };
  let trTimer = null;

  function spark(v) {
    if (!v || v.length < 2) return '';
    const w = 120, h = 34, p = 2, st = (w - p * 2) / (v.length - 1);
    const pts = v.map((y, i) => `${(p + i * st).toFixed(1)},${(p + (1 - y) * (h - p * 2)).toFixed(1)}`).join(' ');
    return `<svg class="tr-spark" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none" aria-hidden="true" focusable="false">
      <polygon points="${pts} ${w - p},${h - p} ${p},${h - p}" fill="currentColor" opacity=".12"/>
      <polyline points="${pts}" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round" vector-effect="non-scaling-stroke"/></svg>`;
  }

  async function loadTrends(opts = {}) {
    if (S.trendsLoading) return;
    S.trendsLoading = true;
    let pick = S.tPick;                              // 60점↑ 흑자(strong)는 서버가 표시 개수로 자르기 전에 거른다
    try {
      const r = await fetch(`/api/trends/${opts.refresh ? 'refresh' : 'setups'}?market=ALL&pick=${pick}`,
        { method: opts.refresh ? 'POST' : 'GET', cache: 'no-store' });
      if (!r.ok) throw new Error('HTTP ' + r.status);
      const d = await r.json();
      if (pick === S.tPick) { S.trends = d; renderTrends(); }
      if (opts.refresh) refreshToast(d.refresh || {});
    } catch (e) {
      if (!S.trends) $('#trList').innerHTML = '<p class="card ab-empty">불러오지 못했습니다. 잠시 후 다시 시도해 주세요.</p>';
      else {
        toast('갱신하지 못했습니다. 잠시 후 다시 시도해 주세요.');
        if (pick === S.tPick && S.trends.pick !== pick) { S.tPick = pick = S.trends.pick; writeUrl(); renderTrends(); }   // 보이는 목록과 버튼을 맞춤
      }
    } finally {
      S.trendsLoading = false;
    }
    if (pick !== S.tPick) return loadTrends();       // 받는 동안 목록 기준을 바꿨으면 그 기준으로 다시
    $('#trList').removeAttribute('aria-busy');
    scheduleTrends();
  }

  function scheduleTrends() {
    // 장중에는 섹터맵 15분 시세가 서버에서 덮어써지므로 5분마다 표만 다시 읽는다 (계산·외부 조회 없음). 집계 중이면 10초.
    clearTimeout(trTimer);
    const d = S.trends;
    if (!d) return;
    const open = Object.values(d.meta || {}).some((m) => m.session_open);
    const wait = d.building ? 10000 : open ? 300000 : 0;
    if (wait) trTimer = setTimeout(() => { if (S.tab === 'trends' && !document.hidden) loadTrends(); else scheduleTrends(); }, wait);
  }

  // 쿨다운 중 '현시점 갱신' 버튼에 남은 초를 보여 주고 끝나면 원래대로
  let _trCdTimer = null;
  function _trCooldown(sec) {
    const b = document.getElementById('trRefresh');
    if (!b) return;
    b.dataset.label = '현시점 갱신';
    clearInterval(_trCdTimer);
    let left = sec;
    const tick = () => {
      if (left <= 0) { clearInterval(_trCdTimer); _trCdTimer = null; b.textContent = b.dataset.label; b.removeAttribute('aria-disabled'); return; }
      b.textContent = `${b.dataset.label} (${left}초)`; b.setAttribute('aria-disabled', 'true'); left -= 1;
    };
    tick();
    _trCdTimer = setInterval(tick, 1000);
  }

  function refreshToast(res) {
    const ms = Object.entries(res.markets || {}).filter(([m]) => S.tMarket === 'ALL' || m === S.tMarket);
    if (res.busy) return toast('다른 갱신이 진행 중이에요. 잠시 후 다시 눌러 주세요.');
    if (ms.some(([, v]) => v === 'ok')) {
      _trCooldown((S.trends && S.trends.refresh_cooldown) || 15);
      return toast(`현재가 ${res.refreshed}종목을 실시간으로 다시 받아 갱신했어요.`);
    }
    if (ms.some(([, v]) => v === 'cooldown')) {
      const left = res.cooldown || (S.trends && S.trends.refresh_cooldown) || 15;
      _trCooldown(left);
      return toast(`방금 갱신했어요 (${left}초 후 다시 가능)`);
    }
    toast('지금은 장이 열려 있지 않아 장 마감 종가 기준입니다.');
  }

  function trendAsof(d, markets) {
    const metas = markets.map((m) => [m, d.meta[m]]).filter(([, x]) => x);
    const bases = [...new Set(metas.map(([, x]) => x.base_date).filter(Boolean))];
    let base = '';
    if (bases.length === 1) base = `${md(bases[0])} 마감`;
    else if (bases.length > 1) base = metas.filter(([, x]) => x.base_date).map(([m, x]) => `${MK[m]} ${md(x.base_date)}`).join(' · ') + ' 마감';
    const lives = metas.map(([, x]) => x.live_at).filter(Boolean).sort();
    const anyOpen = metas.some(([, x]) => x.session_open);
    const live = lives.length ? `${hm(lives[lives.length - 1])} 시세 반영` : anyOpen ? '장중 갱신 대기' : '마감 종가';
    return [base || '장 마감 확정', live].join(' · ');
  }

  function paintPick() {
    $$('#trPick button').forEach((b) => { const on = b.dataset.pick === S.tPick; b.classList.toggle('active', on); b.setAttribute('aria-pressed', on ? 'true' : 'false'); });
  }
  function renderTrends() {
    const d = S.trends;
    if (!d) return;
    const markets = S.tMarket === 'ALL' ? ['KR', 'US'] : [S.tMarket];
    $$('#trMarket button').forEach((b) => { const on = b.dataset.m === S.tMarket; b.classList.toggle('active', on); b.setAttribute('aria-pressed', on ? 'true' : 'false'); });
    paintPick();
    // '실적 임박·과열 제외': 실적 D-3~D+1 · 장중 +6% 초과 과열 돌파를 목록과 패턴 개수에서 뺀다 (화면에서만)
    const exOk = (i) => !S.tExclude || (i.earnings_dday == null && !i.overheated);
    const inMarket = d.items.filter((i) => markets.includes(i.market) && exOk(i));
    const ex = $('#trExclude');
    if (ex) {
      ex.checked = S.tExclude;
      const nEx = d.items.filter((i) => markets.includes(i.market) && (i.earnings_dday != null || i.overheated)).length;
      $('#trExcludeN').textContent = nEx ? ` ${nEx}` : '';
    }
    $$('#trPatterns button').forEach((b) => {
      const on = b.dataset.p === S.tPattern;
      const n = b.dataset.p === 'all' ? inMarket.length : inMarket.filter(PATTERNS[b.dataset.p]).length;
      b.classList.toggle('active', on); b.setAttribute('aria-pressed', on ? 'true' : 'false');
      b.dataset.count = n;
      b.hidden = b.dataset.p === 'b2' && S.tMarket !== 'US';
      let c = b.querySelector('.tr-n');
      if (!c) { c = document.createElement('span'); c.className = 'tr-n'; b.appendChild(c); }
      c.textContent = n;
    });
    const uni = markets.reduce((a, m) => a + ((d.meta[m] || {}).universe || 0), 0);
    const hits = markets.reduce((a, m) => a + ((d.meta[m] || {}).hits || 0), 0);
    const asof = $('#trAsof');
    asof.textContent = `${trendAsof(d, markets)} · 유효 ${hits.toLocaleString('ko-KR')}개`;
    asof.title = `${uni.toLocaleString('ko-KR')}종목 중 유효 셋업 ${hits.toLocaleString('ko-KR')}개 — ${d.pick === 'strong' ? `추세 점수 ${d.min_score}점↑ · 최근 4분기 흑자` : `선행지표 가산 후 총점 ${d.min_score}점↑`} · 최소 거래대금(국내 30억 · 미국 $5M) · 종가 > 60일선만 집계`;
    renderTrendState(d, markets);
    renderRegimeChip(d);
    const stOk = (i) => S.tState === 'all' || trTab(i) === S.tState;
    const items = trSort(inMarket.filter(PATTERNS[S.tPattern]).filter(stOk));
    const list = $('#trList');
    const analyzed = markets.reduce((a, m) => a + ((d.meta[m] || {}).analyzed || 0), 0);
    if (!analyzed) {
      const b = d.build;
      list.innerHTML = `<p class="card ab-empty">${d.building && b ? `처음 집계 중이에요 (${b.progress}/${b.total}종목). 몇 분 뒤 자동으로 채워집니다.`
        : '아직 장 마감 확정본이 없습니다. 다음 장 마감 배치 뒤에 채워져요.'}</p>`;
      return;
    }
    if (!items.length) {
      const msg = S.tPattern === 'breakout'
        ? '지금 돌파 기준가를 넘은 후보가 없습니다. 장중에는 15분마다, 또는 ‘현시점 갱신’으로 확인해요.'
        : S.tState !== 'all' ? `지금 ${TR_STATE_TXT[S.tState]} 상태인 종목이 없습니다.` : '이 조건에 맞는 셋업이 없습니다.';
      const more = S.tPick === 'strong' ? ' ‘모두 보기’로 넓혀 볼 수 있어요.' : '';
      list.innerHTML = `<p class="card ab-empty">${msg}${more}</p>`;
      return;
    }
    list.innerHTML = items.map((i, k) => trendCard(i, k + 1)).join('');
  }

  // 국면 칩: 지수 120일선 위/아래 (미국 · 전체 = S&P 500, 한국 = KOSPI). 아래여도 목록은 그대로, 경고만
  function renderRegimeChip(d) {
    const chip = $('#trRegimeChip');
    if (!chip) return;
    const m = S.tMarket === 'KR' ? 'KR' : 'US';
    const g = ((d.meta || {})[m] || {}).regime || (d.regime || {})[m];
    if (!g || g.above_ma120 == null) { chip.hidden = true; return; }
    const dist = g.ma120_dist_pct != null ? pct(g.ma120_dist_pct, 1) : '';
    const ix = g.index || (m === 'KR' ? 'KOSPI' : 'S&P 500');
    chip.hidden = false;
    chip.className = `tr-regime ${g.above_ma120 ? 'on' : 'off'}`;
    chip.innerHTML = g.above_ma120
      ? `${esc(ix)} 120일선 위${dist ? ` <span>(${dist})</span>` : ''}`
      : `${esc(ix)} 120일선 아래 <span>(${dist ? dist + ' · ' : ''}진입 보류)</span>`;
    chip.title = g.above_ma120
      ? `${ix} 종가가 120일 이동평균 위 — v2 국면 필터 통과 (신규 진입 가능 구간)`
      : `${ix} 종가가 120일 이동평균 아래 — v2 국면 필터상 신규 진입 보류 구간. 목록은 참고용으로 그대로 보여 줍니다`;
  }

  // ── 추세 상태 4칸(겹치지 않음): 개수 · 정렬 · 상단 요약 KPI (서버 meta 의 시장별 집계를 합산) ──
  const TR_STATE_TXT = { pre: '돌파 전', new: '막 진입', on: '진행 중', broken: '꺾임' };
  const trTab = (i) => (i.view_new ? 'new' : TR_STATE_TXT[i.view_state] ? i.view_state : '');
  function trSummary(d, markets) {
    const ps = markets.map((m) => (d.meta[m] || {}).summary).filter(Boolean);
    const n = ps.reduce((a, p) => a + (p.count || 0), 0);
    if (!n) return { count: 0 };
    const sr = ps.reduce((a, p) => a + (p.sum_ret || 0), 0), sm = ps.reduce((a, p) => a + (p.sum_mfe || 0), 0);
    const w = ps.reduce((a, p) => a + (p.wins || 0), 0);
    return { count: n, avg_ret_pct: sr / n, win_rate: (w / n) * 100, avg_mfe_pct: sm / n };
  }
  // 신호 전진 검증 요약 (서버 meta 의 시장별 forward_summary 합계를 합산)
  function trForward(d, markets) {
    const ps = markets.map((m) => (d.meta[m] || {}).forward_summary).filter(Boolean);
    const g = (k) => ps.reduce((a, p) => a + (p[k] || 0), 0);
    const n = g('count'), nf = g('n_mfe');
    const since = ps.map((p) => p.since_date).filter(Boolean).sort()[0] || null;
    return {
      open_count: g('open_count'), closed_count: g('closed_count'), total_count: g('total_count'), pending_count: g('pending_count'),
      count: n, since_date: since,
      avg_ret_pct: n ? g('sum_ret') / n : null, win_rate: n ? (g('wins') / n) * 100 : null, avg_mfe_pct: nf ? g('sum_mfe') / nf : null,
      // 지수 대비 초과 수익 (KOSPI · S&P 500 같은 기간 수익률과 짝지은 기록만 — 시장별 합계를 더해 평균)
      bm_count: g('bm_paired_count'),
      avg_excess_pct: g('bm_paired_count') ? g('sum_excess_ret') / g('bm_paired_count') : null,
      excess_win_rate: g('bm_paired_count') ? (g('excess_wins') / g('bm_paired_count')) * 100 : null,
    };
  }
  function renderTrendState(d, markets) {
    const cnt = { all: 0, pre: 0, new: 0, on: 0, broken: 0 };
    markets.forEach((m) => { const c = (d.meta[m] || {}).state_counts || {}; Object.keys(cnt).forEach((k) => { cnt[k] += c[k] || 0; }); });
    $$('#trStates button').forEach((b) => {
      const on = b.dataset.s === S.tState;
      b.classList.toggle('active', on); b.setAttribute('aria-pressed', on ? 'true' : 'false');
      b.dataset.count = cnt[b.dataset.s];
      b.querySelector('.tr-n').textContent = cnt[b.dataset.s].toLocaleString('ko-KR');
    });
    // 좁은 화면(가로 스크롤)에서 고른 칸이 가려져 있으면 보이는 자리로
    const box = $('#trStates'), cur = box && box.querySelector('.active');
    if (cur && box.scrollWidth > box.clientWidth) {
      const l = cur.offsetLeft - box.offsetLeft, over = l + cur.offsetWidth - box.clientWidth;
      if (l < box.scrollLeft) box.scrollLeft = l; else if (over > box.scrollLeft) box.scrollLeft = over;
    }
    const so = $('#trSort'); if (so) so.value = S.tSort;
    const sign = (v) => (v > 0 ? 'up' : v < 0 ? 'down' : 'flat');
    const setV = (el, v, txt) => { el.textContent = txt; el.className = `tr-kpi-v ${v == null ? '' : sign(v)}`; };
    // KPI 기준: 현재 추세(막 진입 · 진행 중, 추세 시작 후 — 직접 고르기 전 기본) | 종료 포함(신호 포착 후 전진 기록, 청산 포함 · 비용 차감)
    const fw = trForward(d, markets);
    const mode = S.tKpi || 'live';
    $$('#trKpiMode button').forEach((b) => { const on = b.dataset.k === mode; b.classList.toggle('active', on); b.setAttribute('aria-pressed', on ? 'true' : 'false'); });
    const cap = $('#trKpiCap'), empty = $('#trKpiEmpty'), grid = $('#trKpiGrid'), ex = $('#trKpiEx');
    empty.hidden = true; grid.classList.remove('is-empty');
    if (ex) { ex.hidden = true; ex.textContent = ''; ex.className = 'tr-kpi-s tr-kpi-x'; }
    if (mode === 'fwd') {
      cap.innerHTML = '종료 포함 누적 수익률 <span>(비용 차감)</span>';
      cap.title = `목록 기준과 관계없이 모든 추세 셋업 신호(돌파 전 · 추세 초입 · 유효 셋업 60점)를 포착 다음 거래일 시가에 산 것으로 보고 매일 장 마감에 기록 — KR 왕복 0.43% · US 0.40% 차감(한국 ETF 0.23%, 2026-12-13 이전 신호는 예전 0.25% · 0.10%), 종가 50일선 이탈 때 청산 (2026-12-26 전에 포착한 신호는 예전 규칙: 20일선 이탈 또는 +15% 도달 뒤 고점 대비 -10%)${fw.since_date ? ` (${fw.since_date}부터)` : ''}`;
      if (!fw.total_count) {
        empty.textContent = `장 마감 배치부터 자동 기록됩니다 (체결 대기 ${fw.pending_count.toLocaleString('ko-KR')}건)`;
        empty.hidden = false; grid.classList.add('is-empty');
      }
      if (fw.count) {
        setV($('#trKpiRet'), fw.avg_ret_pct, pct(fw.avg_ret_pct, 1));
        setV($('#trKpiWin'), null, `${fw.win_rate.toFixed(0)}%`);
        if (fw.avg_mfe_pct != null) setV($('#trKpiMfe'), fw.avg_mfe_pct, pct(fw.avg_mfe_pct, 1)); else setV($('#trKpiMfe'), null, '-');
        // 지수 대비 초과 수익: 짝지은 표본이 0이면 숨김
        if (ex && fw.bm_count && fw.avg_excess_pct != null && isFinite(fw.avg_excess_pct)) {
          const e = fw.avg_excess_pct;
          ex.textContent = `지수 대비 ${e > 0 ? '+' : e < 0 ? '-' : ''}${Math.abs(e).toFixed(1)}%p`;
          ex.className = `tr-kpi-s tr-kpi-x ${sign(e)}`;
          ex.title = `같은 기간 KOSPI · S&P 500 수익률 대비 평균 초과 수익 (${fw.bm_count.toLocaleString('ko-KR')}건, 지수를 이긴 비율 ${fw.excess_win_rate.toFixed(0)}%)`;
          ex.hidden = false;
        }
      } else {
        ['#trKpiRet', '#trKpiWin', '#trKpiMfe'].forEach((q) => setV($(q), null, '-'));
      }
      $('#trKpiN').innerHTML = `<span class="nowrap">진행 ${fw.open_count.toLocaleString('ko-KR')} ·</span> <span class="nowrap">청산 ${fw.closed_count.toLocaleString('ko-KR')}</span>`;   // 좁으면 '·' 뒤에서 줄바꿈
      return;
    }
    cap.innerHTML = '현재 추세 수익률 <span>(익일 시가 기준)</span>';
    cap.title = '막 진입 · 진행 중 종목의 추세 시작 다음 거래일 시가 대비 수익률 (50일선 아래로 꺾인 종목은 빠짐)';
    const sm = trSummary(d, markets);
    if (sm.count) {
      setV($('#trKpiRet'), sm.avg_ret_pct, pct(sm.avg_ret_pct, 1));
      setV($('#trKpiWin'), null, `${sm.win_rate.toFixed(0)}%`);
      setV($('#trKpiMfe'), sm.avg_mfe_pct, pct(sm.avg_mfe_pct, 1));
      $('#trKpiWin').className = 'tr-kpi-v';
    } else {
      ['#trKpiRet', '#trKpiWin', '#trKpiMfe'].forEach((q) => setV($(q), null, '-'));
    }
    $('#trKpiN').textContent = `${(sm.count || 0).toLocaleString('ko-KR')}건`;
  }
  // 매도선(50일선) 여유(%) — 목록의 현재가 기준 (장중이면 실시간가)
  const trMa50 = (i) => (i.ma50 > 0 && i.price > 0 ? (i.price / i.ma50 - 1) * 100 : i.ma50_gap ?? null);
  const nz = (v) => (v == null || !isFinite(v) ? null : v);
  // 정렬: 점수순 = 서버 순서(카드에 보이는 점수 높은 순 · 장중 급락만 맨 뒤) 그대로 · 시장 강세순 = 강세 상위 % → 순위(없으면 뒤)
  // · 진입 임박순 = 돌파 전(20일 고가에 가까운 순) → 진행 중(경과일 짧은 순) · 이탈 위험순 = 꺾임 → 진행 중(50일선 여유 적은 순)
  // · 진입 후 수익률순 = 추세 수익률 높은 순
  function trSort(items) {
    if (S.tSort === 'score') return items;
    const tot = (i) => -(i.total_score || 0);
    const last = (v) => (v == null ? Infinity : v);
    let cmp;
    if (S.tSort === 'rs') {
      cmp = (a, b) => ((a.rs_pct == null) - (b.rs_pct == null)) || (a.rs_pct ?? 0) - (b.rs_pct ?? 0) || (a.rs_rank ?? 0) - (b.rs_rank ?? 0) || tot(a) - tot(b);
    } else if (S.tSort === 'early') {
      const g = (i) => ({ pre: 0, on: 1, broken: 2 }[i.view_state] ?? 3);
      const key = (i) => (i.view_state === 'pre' ? last(nz(i.high20_pct) == null ? null : Math.abs(i.high20_pct))
        : i.view_state === 'on' ? last(i.view_days) : 0);
      cmp = (a, b) => g(a) - g(b) || key(a) - key(b) || tot(a) - tot(b);
    } else if (S.tSort === 'risk') {
      const g = (i) => ({ broken: 0, on: 1, pre: 2 }[i.view_state] ?? 3);
      const key = (i) => (i.view_state === 'broken' || i.view_state === 'on' ? last(nz(trMa50(i))) : 0);
      cmp = (a, b) => g(a) - g(b) || key(a) - key(b) || tot(a) - tot(b);
    } else {
      cmp = (a, b) => ((a.view_ret_pct == null) - (b.view_ret_pct == null)) || (b.view_ret_pct ?? 0) - (a.view_ret_pct ?? 0) || tot(a) - tot(b);
    }
    return items.map((i, k) => [i, k]).sort((x, y) => cmp(x[0], y[0]) || x[1] - y[1]).map((x) => x[0]);
  }
  const mmdd = (iso) => { const m = String(iso || '').match(/^\d{4}-(\d{2})-(\d{2})/); return m ? `${m[1]}.${m[2]}` : ''; };
  function trStatePill(i) {
    const s = trTab(i);
    if (!s) return '';
    const dd = s !== 'pre' && i.view_days != null ? ` · D+${i.view_days}` : '';
    return `<span class="tr-state st-${s}">${TR_STATE_TXT[s]}${dd}</span>`;
  }
  // 점수 칩 (티커 옆): 선행지표 가산 전 추세 점수 — 60점↑ 흑자 기준 · 점수순 정렬과 같은 값
  const trScoreChip = (i) => (i.score_base == null ? '' : `<em class="tr-rs-chip" title="추세 점수 (기술 · 모멘텀 · 펀더멘탈, 100점 만점)">${Math.round(i.score_base)}점</em>`);
  const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
  const trRsMeta = (i) => (i.rs_pct != null ? `강세 상위 ${Math.max(1, Math.round(i.rs_pct))}%` : i.rs_rank != null ? `강세 ${i.rs_rank}위` : '강세 순위 없음');
  // 하단 액션 존: 1줄(핵심 수치) · 기준선 게이지 · 2줄(메타). 상태 없음은 같은 틀(게이지 없음)
  function trActZone(cls, l1, r1, gauge, l2, r2) {
    return `<div class="tr-act ${cls}">
      <div class="tr-act-row tr-act-1"><span class="tr-act-l">${l1}</span><span class="tr-act-r">${r1}</span></div>
      ${gauge == null ? '' : `<div class="tr-gauge" aria-hidden="true"><i style="width:${gauge.toFixed(0)}%"></i></div>`}
      <div class="tr-act-row tr-act-2"><span class="tr-act-l">${l2}</span><span class="tr-act-r">${r2}</span></div>
    </div>`;
  }
  function trStateStrip(i) {
    const s = trTab(i), g = nz(trMa50(i));
    const gTxt = g == null ? '-' : pct(g, 1);
    if (s === 'pre') {
      const h = nz(i.high20_pct);
      const w = h == null ? 12 : 12 + ((clamp(h, -4, 0) + 4) / 4) * 84;
      return trActZone('st-pre', '20일 고가 돌파까지',
        `<b>${h == null ? '-' : pct(h, 1)}</b>${i.high20 ? ` <small>(${px(i.high20, i.ticker)})</small>` : ''}`,
        w, trRsMeta(i), g == null ? '' : `50일선 대비 ${gTxt}`);
    }
    const ret = nz(i.view_ret_pct);
    const l1 = `${mmdd(i.view_since) || '-'} 진입 → <b class="${ret == null ? '' : dir(ret)}">${ret == null ? '-' : pct(ret, 1)}</b>`;
    const r1 = i.view_mfe_pct != null ? `최고 ${pct(i.view_mfe_pct, 1)}` : '';
    const line = `<b class="${g != null && g <= 2.5 ? 'warn' : ''}">${gTxt}</b>${i.ma50 ? ` <small>(${px(i.ma50, i.ticker)})</small>` : ''}`;
    if (s === 'broken') return trActZone('st-broken', l1, r1, 100, `${mmdd(i.view_broken_date) || '-'} 매도선(50일선) 이탈`, line);
    return trActZone(`st-${s}`, l1, r1, g == null ? 15 : 15 + (clamp(g, 0, 20) / 20) * 80, '매도선(50일선) 여유', line);
  }

  // 카드 조건 배지 (서버가 우선순위로 최대 4개: 경고 → 돌파 → Perfect → 선행지표 → 패턴 태그)
  const TR_BADGE = { drop: 'tr-badge drop', brk: 'tr-badge brk', pf: 'tr-badge pf', warn: 'tr-tag alert', hot: 'tr-tag hot', lead: 'tr-tag lead', tag: 'tr-tag' };
  function trBadges(i) {
    const drop = !!i.intraday_drop;
    return (i.badges || []).map((b) => {
      let c = TR_BADGE[b.k] || 'tr-tag';
      if (b.k === 'pf' && drop) c += ' muted';                 // 급락 중 Perfect Setup 은 '어제 종가 기준'으로 낮춰 표시
      if (b.k === 'tag' && b.t.startsWith('⚠')) c = 'tr-tag warn';
      const title = b.title ? b.title : b.k === 'drop' ? `어제 종가 기준 패턴이 오늘 ${pct(i.change_pct)} 급락으로 흔들리고 있어요. 장 마감 뒤 다시 확정됩니다.` : (b.title || '');
      return `<span class="${c}"${title ? ` title="${esc(title)}"` : ''}>${esc(b.t)}</span>`;
    }).join('');
  }
  // 3단 미니멀 카드: ① 종목명 · 티커 | 상태 배지 1개  ② 현재가 · 등락률 | 스파크라인  ③ 상태 스트립. 카드 전체가 종목 상세 링크
  function trSpark(i, k) {
    const v = i.sparkline;
    if (!v || v.length < 2) return '<span class="tr-spark2 empty" aria-hidden="true"></span>';
    const w = 120, h = 40, p = 2, st = (w - p * 2) / (v.length - 1);
    const pts = v.map((y, j) => `${(p + j * st).toFixed(1)},${(p + (1 - y) * (h - p * 2)).toFixed(1)}`);
    const color = v[v.length - 1] >= v[0] ? 'var(--up)' : 'var(--down)';   // 가격 선은 상태와 관계없이 한국식 등락색
    const id = `trg${k}`;
    return `<svg class="tr-spark2" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none" aria-hidden="true" focusable="false">
      <defs><linearGradient id="${id}" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="${color}" stop-opacity=".28"/><stop offset="1" stop-color="${color}" stop-opacity="0"/></linearGradient></defs>
      <polygon points="${pts.join(' ')} ${w - p},${h - p} ${p},${h - p}" fill="url(#${id})"/>
      <polyline points="${pts.join(' ')}" fill="none" stroke="${color}" stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round" vector-effect="non-scaling-stroke"/></svg>`;
  }
  // 상태가 없는 유효 셋업(점수 기준)은 같은 액션 존 틀(중립 톤 · 게이지 없음)에 돌파 · 기준가 정보
  function trNeutralStrip(i) {
    const g = nz(trMa50(i));
    if (i.breakout && i.pivot) {
      return trActZone('st-none', '장중 돌파', `<b>기준가 위 ${pct((i.price / i.pivot - 1) * 100, 1)}</b>`, null,
        `${esc(i.pivot_kind || '기준가')} ${px(i.pivot, i.ticker)}`, trRsMeta(i));
    }
    if (i.pivot) {
      return trActZone('st-none', '돌파 기준가까지', `<b>${pct((i.pivot / i.price - 1) * 100, 1)}</b>`, null,
        `${esc(i.pivot_kind || '기준가')} ${px(i.pivot, i.ticker)}`, trRsMeta(i));
    }
    const sig = (i.signals || []).filter((x) => !/[\u{1F300}-\u{1FAFF}☀-➿]/u.test(x)).slice(0, 2).join(' · ') || '추세 셋업';
    return trActZone('st-none', `<span class="tr-act-why">${esc(sig)}</span>`, '', null, trRsMeta(i), g == null ? '' : `50일선 대비 ${pct(g, 1)}`);
  }
  function trTip(i) {
    const w = (i.badges || []).filter((b) => ['drop', 'warn', 'hot'].includes(b.k)).map((b) => b.t.replace(/[\u{1F300}-\u{1FAFF}☀-➿️]/gu, '').trim());
    const parts = [`추세 점수 ${i.score_base}/100 (기술 ${i.tech_score} · 모멘텀 ${i.momentum_score} · 펀더멘탈 ${i.fund_score})${i.bonus ? ` · 선행지표 가산 +${i.bonus}` : ''}`];
    if (i.rs_score != null) parts.push(`강세 점수 ${i.rs_score > 0 ? '+' : ''}${Number(i.rs_score).toFixed(1)}${i.rs_rank != null ? ` · ${i.rs_rank}위 (상위 ${i.rs_pct}%)` : ''}`);
    if (w.length) parts.push(`주의: ${w.join(' · ')}`);
    return parts.join('\n');
  }
  function trendCard(i, rank) {
    const s = trTab(i);
    const warn = i.intraday_drop || i.earnings_dday != null || i.caution || i.overheated;
    return `<a class="card tr-card2 st-${s || 'none'}${warn ? ' has-warn' : ''}" href="/stock/${encodeURIComponent(i.ticker)}" title="${esc(trTip(i))}" aria-label="${rank}위 ${esc(i.name || i.ticker)}">
      <div class="tr-r1">
        <div class="tr-id2">${window.renderStockLogo ? renderStockLogo(i.ticker, i.name, 'md') : ''}<div class="tr-nm"><strong title="${esc(i.name || i.ticker)}">${esc(i.name || i.ticker)}</strong><span>${esc(i.ticker)}${trScoreChip(i)}</span></div></div>
        <div class="tr-st">${trStatePill(i)}${i.breakout ? '<span class="tr-brk2">장중 돌파</span>' : ''}</div>
      </div>
      <div class="tr-r2">
        <div class="tr-pr"><strong>${px(i.price, i.ticker)}</strong><span class="${dir(i.change_pct)}">${pct(i.change_pct)}</span></div>
        ${trSpark(i, rank)}
      </div>
      ${s ? trStateStrip(i) : trNeutralStrip(i)}
    </a>`;
  }

  function trToggle(btn, open) {
    const panel = document.getElementById(btn.getAttribute('aria-controls'));
    btn.setAttribute('aria-expanded', open ? 'true' : 'false');
    if (panel) panel.hidden = !open;
  }
  const trTgs = $$('#scPanel-trends .tr-tg');
  trTgs.forEach((b) => b.addEventListener('click', () => {
    const open = b.getAttribute('aria-expanded') !== 'true';
    trTgs.forEach((o) => trToggle(o, o === b && open));
  }));
  S._trOpenMore = () => { if (S.tMoreOpen) trToggle($('#trMoreBtn'), true); };
  $$('#trKpiMode button').forEach((b) => b.addEventListener('click', () => { S.tKpi = b.dataset.k; b.blur(); renderTrends(); }));
  $$('#trMarket button').forEach((b) => b.addEventListener('click', () => { S.tMarket = b.dataset.m; fixPattern(); b.blur(); writeUrl(); renderTrends(); }));
  $$('#trPick button').forEach((b) => b.addEventListener('click', () => {
    b.blur();
    if (S.tPick === b.dataset.pick) return;
    S.tPick = b.dataset.pick; writeUrl();
    $('#trList').setAttribute('aria-busy', 'true');
    paintPick();                                      // 버튼은 바로, 목록 · 개수는 새 기준으로 받은 뒤
    loadTrends();
  }));
  $$('#trPatterns button').forEach((b) => b.addEventListener('click', () => { S.tPattern = b.dataset.p; b.blur(); writeUrl(); renderTrends(); }));
  $('#trExclude').addEventListener('change', (e) => { S.tExclude = e.target.checked; writeUrl(); renderTrends(); });
  $$('#trStates button').forEach((b) => b.addEventListener('click', () => { S.tState = b.dataset.s; b.blur(); writeUrl(); renderTrends(); }));
  $('#trSort').addEventListener('change', (e) => { S.tSort = e.target.value; writeUrl(); renderTrends(); });
  $('#trRefresh').addEventListener('click', async () => {
    const b = $('#trRefresh');
    b.disabled = true; b.textContent = '갱신 중…';
    await loadTrends({ refresh: true });
    b.disabled = false;
    if (!_trCdTimer) b.textContent = '현시점 갱신';      // 쿨다운 중이면 남은 초 표시를 유지
  });
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && S.tab === 'trends' && S.trends) loadTrends();
  });

  // ── 공시·수주 레이더 (DART · SEC EDGAR) ──────────────────────────────────
  // 유형 배지: 호재 초록 / 주의 빨강 / 중립 회색 (sentiment 기준)
  const D_LABEL = { contract: '수주', buyback: '자사주', offering: '유상증자 · 주의', insider_buy: '내부자 매수', insider_sell: '내부자 매도 · 주의', material_8k: '8-K' };
  function dTime(iso) {
    const d = new Date(iso);
    if (isNaN(d)) return {};
    const p = (n) => String(n).padStart(2, '0');
    const mins = Math.round((Date.now() - d.getTime()) / 60000);
    const rel = mins < 1 ? '방금' : mins < 60 ? `${mins}분 전` : mins < 1440 ? `${Math.floor(mins / 60)}시간 전` : `${Math.floor(mins / 1440)}일 전`;
    return { abs: `${d.getMonth() + 1}/${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`, rel, iso: d.toISOString() };
  }
  function paintDsFilters() {
    $$('#dsMarket button').forEach((x) => { const on = x.dataset.m === S.dMarket; x.classList.toggle('active', on); x.setAttribute('aria-pressed', on); });
    $$('#dsCats button').forEach((x) => { const on = x.dataset.c === S.dCat; x.classList.toggle('active', on); x.setAttribute('aria-pressed', on); });
    const qi = $('#dsQ');
    if (qi && document.activeElement !== qi && qi.value !== S.dQ) qi.value = S.dQ;
    const cl = $('#dsQClear');
    if (cl) cl.hidden = !(qi && qi.value);
    const mb = $('#dsMine');
    if (mb) { mb.classList.toggle('active', S.dMine); mb.setAttribute('aria-pressed', S.dMine ? 'true' : 'false'); }
  }
  async function loadDisclosures() {
    paintDsFilters();
    S.dAt = Date.now();
    const list = $('#dsList');
    const my = ++S.dSeq;
    list.classList.add('is-loading');
    // 필터를 빨리 여러 번 바꾸면 이전 요청은 취소하고, 늦게 온 응답도 버린다 (마지막 선택만 그린다)
    if (S.dCtrl) S.dCtrl.abort();
    const ctrl = window.AbortController ? new AbortController() : null;
    S.dCtrl = ctrl;
    const want = { market: S.dMarket, category: S.dCat, q: S.dQ, mine: S.dMine };
    let d;
    try {
      const q = new URLSearchParams({ market: want.market, category: want.category, days: '14', limit: '100' });
      if (want.q) q.set('q', want.q);
      if (want.mine) q.set('mine', '1');
      d = await (await fetch('/api/disclosures?' + q, ctrl ? { signal: ctrl.signal } : {})).json();
    } catch (e) {
      if (e && e.name === 'AbortError') return;                 // 더 새 요청이 있음
      d = null;
    }
    if (my !== S.dSeq || want.market !== S.dMarket || want.category !== S.dCat || want.q !== S.dQ || want.mine !== S.dMine) return;
    S.dCtrl = null;
    list.classList.remove('is-loading');
    if (!d) { list.innerHTML = '<div class="card ab-empty">불러오지 못했습니다. 잠시 뒤 다시 시도해 주세요.</div>'; return; }
    const items = d.items || [];
    $('#dsCount').textContent = items.length ? `${items.length}건` : '';
    const st = d.status || {};
    S.dCount = items.length;
    renderDsStatus(st, !!d.can_refresh);
    // '★ 내 종목만' 은 로그인 사용자만 (서버가 알려 줌). 비로그인인데 URL 에 mine=1 이 있으면 조용히 끈다
    const mb = $('#dsMine');
    if (mb) mb.hidden = !d.can_mine;
    if (!d.can_mine && S.dMine) { S.dMine = false; writeUrl(); paintDsFilters(); }
    const asof = $('#dsAsof');
    if (asof) asof.textContent = want.q ? `'${want.q}' 검색 · 저장된 최근 ${d.days || 30}일 공시 전체에서` : '한국 OpenDART 15분 · 미국 SEC EDGAR 30분마다 확인 · 최근 14일';
    if (!items.length) {
      const running = ['KR', 'US'].some((m) => st[m] && st[m].backfill && st[m].backfill.state === 'running');
      const filtered = !!(want.q || (want.mine && d.mine));
      let msg = running ? '최근 14일치 공시를 모으는 중입니다. 찾는 대로 여기에 바로 채워져요.' : '조건에 맞는 공시가 아직 없습니다.';
      if (want.q) msg = `'${esc(want.q)}' 관련 최근 공시가 없어요`;
      else if (want.mine && d.mine) msg = d.mine_count === 0 ? '보유·관심종목이 아직 없어요. 종목을 추가하면 여기에 모아 보여 드려요.' : '내 보유·관심종목의 최근 공시가 없어요';
      list.innerHTML = `<div class="card ab-empty ds-empty">${msg}${filtered ? '<button type="button" class="ds-reset" id="dsReset">검색 초기화</button>' : ''}</div>`;
      return;
    }
    list.innerHTML = items.map((e) => {
      const t = dTime(e.disclosed_at);
      const tone = e.sentiment === 'positive' ? 'pos' : e.sentiment === 'negative' ? 'neg' : 'neu';
      const label = e.category === 'contract' && e.sentiment === 'negative' ? '계약 해지' : (D_LABEL[e.category] || e.category);
      const tk = isKR(e.ticker) ? e.ticker.split('.')[0] : e.ticker;
      const logo = window.renderStockLogo ? renderStockLogo(e.ticker, e.name, 'md') : '';
      const dx = window.DiscExplain ? DiscExplain.controls(e, 'ds') : { button: '', panel: '' };   // sa-v234 AI 해설
      const badge = (cls) => `<span class="ds-badge ${tone} ${cls}">${esc(label)}</span>`;
      // sa-v237 시안 F: 고밀도 행 리스트 + 행 아래 전체 폭 AI 해설 아코디언
      //   PC(641px↑) 3영역 그리드 [로고 · 이름 · 티커·출처 | 배지 · 제목 1줄 · 요약 | 접수시각 · ★ · AI 해설 · 원문]
      //   모바일(≤640px) 4줄 스택 [로고 · 이름 · 배지 · ★ / 제목 전체 / 요약 스트립 / 시각 · AI 해설 · 원문] — CSS 만으로 재배치
      return `<article class="ds-item ds-${tone}" data-t="${esc(e.ticker)}" data-c="${esc(e.category)}">
        <div class="ds-row">
          <div class="ds-who">${logo}
            <div class="ds-id"><a href="/stock/${encodeURIComponent(e.ticker)}" class="sc-name">${esc(e.name || e.ticker)}</a>
              <span class="ab-muted">${esc(tk)} · ${esc(e.source)}</span></div>
            ${badge('ds-badge-m')}
          </div>
          <div class="ds-mid">
            <div class="ds-tl">${badge('ds-badge-pc')}<div class="ds-title" title="${esc(e.title)}">${esc(e.title)}</div></div>
            ${e.summary ? `<div class="ds-sum" title="${esc(e.summary)}">${esc(e.summary)}</div>` : ''}
          </div>
          <div class="ds-side">
            <time datetime="${esc(t.iso || '')}" title="${esc(t.abs || '')} · ${esc(t.rel || '')}">${esc(t.abs || '')}<span class="ds-rel">· ${esc(t.rel || '')}</span></time>
            <button type="button" class="sc-star" data-t="${esc(e.ticker)}" data-n="${esc(e.name)}" aria-pressed="false" aria-label="${esc(e.name)} 관심종목">${STAR(false)}</button>
            <span class="ds-foot-r">${dx.button}
            ${e.source_url ? `<a class="ds-src" href="${esc(e.source_url)}" target="_blank" rel="noopener noreferrer" aria-label="${esc(e.name)} ${esc(e.source)} 공시 원문 (새 창)">공시 원문${DS_EXT}</a>` : ''}</span>
          </div>
        </div>
        ${dx.panel}
      </article>`;
    }).join('');
    $$('.sc-star', list).forEach((b) => b.addEventListener('click', () => toggleStar(b)));
    paintRowButtons();
  }
  const DS_EXT = '<svg class="ds-ext" viewBox="0 0 12 12" width="12" height="12" aria-hidden="true" focusable="false"><path d="M5 2.5H2.5v7h7V7M7 2.5h2.5V5M9.5 2.5 5.5 6.5" fill="none" stroke="currentColor" stroke-width="1.3" stroke-linecap="round" stroke-linejoin="round"/></svg>';
  // 수집 상태 1줄: 한국 DART · 미국 SEC 각각 — 백필 진행률 / 완료 건수 / 마지막 확인 / 오류 사유
  const D_MK = { KR: '한국 DART', US: '미국 SEC' };
  let _dsPoll = null;
  function dsLine(m, s, tick) {
    const bf = s && s.backfill;
    const name = D_MK[m];
    if (bf && bf.state === 'running') {
      const p = bf.progress || {};
      const prog = p.total ? ` (${p.done}/${p.total}${p.unit || ''})` : '';
      return { cls: 'run', txt: `${name}: 14일치 수집 중${prog} · ${bf.saved || 0}건${bf.note ? ' · ' + bf.note : ''}` };
    }
    if (bf && bf.state === 'error') return { cls: 'err', txt: `${name}: ${bf.note || '수집 오류'}${bf.saved ? ` (${bf.saved}건까지 저장)` : ''}` };
    if (s && s.note) return { cls: 'err', txt: `${name}: ${s.note}` };
    const parts = [];
    if (bf && bf.state === 'done') parts.push(`14일치 완료 ${bf.saved || 0}건`);
    if (s && s.last_run) parts.push(`마지막 확인 ${dTime(s.last_run).rel}`);
    if (!parts.length) parts.push(tick && tick.last ? '다음 수집 시간 대기' : '수집기 시작 대기');
    return { cls: bf && bf.state === 'done' || (s && s.last_run) ? 'ok' : 'idle', txt: `${name}: ${parts.join(' · ')}` };
  }
  function renderDsStatus(st, canRefresh) {
    const tick = st.tick || {};
    const lines = ['KR', 'US'].map((m) => dsLine(m, st[m], tick));
    const warn = !tick.last ? '<span class="ds-st idle">수집기가 이 서버에서 아직 한 번도 돌지 않았어요 (서버 시작 직후이거나 봇 스케줄러가 꺼져 있음)</span>' : '';
    $('#dsStatus').innerHTML = lines.map((l) => `<span class="ds-st ${l.cls}"><i aria-hidden="true"></i>${esc(l.txt)}</span>`).join('') + warn;
    const btn = $('#dsRefresh');
    if (btn) btn.classList.toggle('hidden', !canRefresh);
    // 14일치를 모으는 중이면 12초마다 가볍게 다시 불러 채워지는 걸 바로 보여 준다
    clearTimeout(_dsPoll);
    const running = ['KR', 'US'].some((m) => st[m] && st[m].backfill && st[m].backfill.state === 'running') || tick.busy;
    if (running) _dsPoll = setTimeout(() => { if (S.tab === 'disclosures' && !document.hidden) loadDisclosures(); }, 12000);
  }
  const dsBtn = $('#dsRefresh');
  if (dsBtn) dsBtn.addEventListener('click', async () => {
    dsBtn.disabled = true;
    const label = dsBtn.textContent;
    dsBtn.textContent = '⏳ 수집 중…';
    const backfill = !S.dCount;                                // 목록이 비어 있으면 최근 14일치부터
    try {
      const r = await fetch('/api/disclosures/refresh', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(backfill ? { backfill: true } : {}) });
      const j = await r.json().catch(() => ({}));
      if (!r.ok) toast(j.error || `수집하지 못했어요 (${r.status})`);
      else {
        const saved = Object.values(j.saved || {}).reduce((a, b) => a + (Number(b) || 0), 0);
        toast(saved ? `새 공시 ${saved}건을 저장했어요` : backfill ? '최근 14일치를 모으기 시작했어요. 이어서 자동으로 채워져요' : '새로 찾은 공시가 없어요');
      }
    } catch (e) { toast('네트워크 오류로 수집하지 못했어요'); }
    dsBtn.disabled = false; dsBtn.textContent = label;
    loadDisclosures();
  });
  $$('#dsMarket button').forEach((b) => b.addEventListener('click', () => { S.dMarket = b.dataset.m; b.blur(); writeUrl(); loadDisclosures(); }));
  $$('#dsCats button').forEach((b) => b.addEventListener('click', () => { S.dCat = b.dataset.c; b.blur(); writeUrl(); loadDisclosures(); }));
  // 검색: 250ms 디바운스 · Enter 즉시 · ✕ 지우기. 같은 검색어면 다시 부르지 않음
  (function bindDsSearch() {
    const qi = $('#dsQ'), cl = $('#dsQClear'), mb = $('#dsMine');
    if (!qi) return;
    let timer = null;
    const apply = () => {
      clearTimeout(timer); timer = null;
      const v = qi.value.trim().slice(0, 50);
      if (v === S.dQ) return;
      S.dQ = v; writeUrl(); loadDisclosures();
    };
    qi.addEventListener('input', () => { cl.hidden = !qi.value; clearTimeout(timer); timer = setTimeout(apply, 250); });
    qi.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') { e.preventDefault(); apply(); }
      else if (e.key === 'Escape' && qi.value) { e.preventDefault(); qi.value = ''; cl.hidden = true; apply(); }
    });
    qi.addEventListener('search', () => { if (!qi.value) apply(); });       // 브라우저 기본 지우기(type=search)
    cl.addEventListener('click', () => { qi.value = ''; cl.hidden = true; apply(); qi.focus(); });
    mb.addEventListener('click', () => { S.dMine = !S.dMine; mb.blur(); writeUrl(); loadDisclosures(); });
    $('#dsList').addEventListener('click', (e) => {
      if (window.DiscExplain && DiscExplain.handleClick(e)) return;   // sa-v234 AI 해설 아코디언 (위임 1회)
      if (!e.target.closest('#dsReset')) return;
      clearTimeout(timer); qi.value = ''; S.dQ = ''; S.dMine = false; writeUrl(); loadDisclosures();
    });
  })();

  // ── 테마 뉴스 급증 레이더 ───────────────────────────────────────────────────
  function tnSpark(vals) {
    const W = 84, H = 26, P = 2;
    const pts = (vals || []).map((v, i) => [i, v]).filter((p) => p[1] != null);
    if (pts.length < 2) return `<svg class="tn-spark" viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" aria-hidden="true"><line x1="0" y1="${H - P}" x2="${W}" y2="${H - P}" stroke="currentColor" stroke-opacity=".25"/></svg>`;
    const max = Math.max(...pts.map((p) => p[1]), 1), n = (vals.length - 1) || 1;
    const xy = pts.map((p) => [P + (W - 2 * P) * p[0] / n, H - P - (H - 2 * P) * p[1] / max]);
    const d = xy.map((q, k) => `${k ? 'L' : 'M'}${q[0].toFixed(1)} ${q[1].toFixed(1)}`).join(' ');
    const last = xy[xy.length - 1];
    return `<svg class="tn-spark" viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" aria-hidden="true">
      <path d="${d}" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round" stroke-linecap="round"/>
      <circle cx="${last[0].toFixed(1)}" cy="${last[1].toFixed(1)}" r="2.2" fill="currentColor"/></svg>`;
  }
  // '악재 주의' 는 예전 문구(2026-12-04 '약세 주의' 로 변경) — 남아 있는 응답이 와도 같은 하락 배지 · 새 문구로 표시
  const TN_MOOD = { '재료 급등': 'up', '약세 주의': 'down', '악재 주의': 'down', '관심 집중': 'hot' };
  const TN_MOOD_LABEL = { '악재 주의': '약세 주의' };
  const tnMk = (t) => (S.nMarket === 'ALL' ? (t.market === 'KR' ? '한국 · ' : '미국 · ') : '');
  function tnRow(t) {
    const open = S.nOpen.has(t.id);
    const cnt = t.count_24h == null ? '—' : `${t.capped ? '100+' : t.count_24h}건`;
    // 1줄 메타 (시안 B): 상태 배지 1개 → 평소 N배(급증은 앰버 글자) → · 전날 ±N%(뉴스량 증감이라 등락색 없음) → · 대표주 ±N%(한국식 등락색)
    const hot = !t.waiting && !t.collecting && t.buzz_ratio >= 2;
    const DOT = '<span class="tn-dot" aria-hidden="true">·</span>';
    const sns = t.sns_badge ? `<span class="tn-b tn-sns" title="최근 24시간 시황 브리핑의 SNS 이슈가 이 테마 종목 · 이름과 겹쳐요">${esc(t.sns_badge)}</span>` : '';
    const md = t.mood_badge ? `<span class="tn-b tn-m-${TN_MOOD[t.mood_badge] || 'hot'}">${esc(TN_MOOD_LABEL[t.mood_badge] || t.mood_badge)}</span>` : '';
    const ratio = t.waiting ? '<span class="tn-meta-wait">첫 수집 대기</span>'
      : t.collecting ? `<span class="tn-meta-wait">수집 중 ${t.history_days}/7일</span>`
      : `<span class="tn-meta-ratio${hot ? ' hot' : ''}">평소 ${Number(t.buzz_ratio).toFixed(1)}배</span>`;
    const dod = t.dod_pct != null ? `${DOT}<span class="tn-meta-dod">전날 ${pct(t.dod_pct, 0)}</span>` : '';
    const ch = t.avg_chg != null ? `${DOT}<span class="tn-chg ${dir(t.avg_chg)}" title="대표주 평균 등락률">대표주 ${pct(t.avg_chg, 1)}</span>` : '';
    const stocks = (t.stocks || []).map((x) => `<a class="tn-chip" href="/stock/${encodeURIComponent(x.ticker)}">
        <span class="tn-chip-n">${esc(x.name || x.ticker)}</span><span class="tn-chip-p">${px(x.price, x.ticker)}</span>
        <b class="${dir(x.change_pct)}">${pct(x.change_pct, 1)}</b></a>`).join('');
    const heads = (t.headlines || []).length
      ? `<ul class="tn-heads">${t.headlines.map((h) => `<li><a href="${esc(h.link)}" target="_blank" rel="noopener noreferrer">${esc(h.title)}</a>${h.pub ? `<span class="tn-pub">${esc(String(h.pub).slice(5, 16).replace('T', ' '))}</span>` : ''}</li>`).join('')}</ul>`
      : '<p class="ab-muted tn-none">최근 24시간 헤드라인이 아직 없어요.</p>';
    return `
      <article class="tn-row${open ? ' open' : ''}${hot ? ' is-hot' : ''}" data-id="${esc(t.id)}">
        <button type="button" class="tn-head" aria-expanded="${open}" aria-controls="tnBody-${esc(t.id)}">
          <span class="tn-l">
            <span class="tn-name">${esc(t.name)}<span class="tn-sec">${tnMk(t)}${esc(t.sector)}</span></span>
            <span class="tn-badges tn-meta">${md}${sns}${ratio}${dod}${ch}</span>
          </span>
          <span class="tn-r"><b class="tn-cnt">${cnt}</b>${tnSpark(t.sparkline)}</span>
          <svg class="tn-caret" viewBox="0 0 12 12" width="12" height="12" aria-hidden="true"><path d="M3 4.5l3 3 3-3" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg>
        </button>
        <div class="tn-body" id="tnBody-${esc(t.id)}"${open ? '' : ' hidden'}>
          <div class="tn-sub">대표 관련주</div>
          <div class="tn-chips">${stocks}</div>
          <div class="tn-sub">최근 24시간 핵심 헤드라인</div>
          ${heads}
        </div>
      </article>`;
  }
  function renderThemeNews(j) {
    const list = $('#tnList'), ts = j.themes || [];
    if (!ts.length) { list.innerHTML = '<div class="card ab-empty">테마 자료가 아직 없어요. 수집이 시작되면 2시간 안에 채워져요.</div>'; return; }
    const hot = ts.filter((t) => t.buzz_ratio != null && t.buzz_ratio >= 2).length;
    $('#tnCount').textContent = `${ts.length}개 테마${hot ? ` · 급증 ${hot}` : ''}`;
    $('#tnAsof').textContent = `최근 24시간 기사 수 · 평소(직전 평일 7일 평균) 대비 · Google 뉴스 · 테마마다 ${j.refresh_hours}시간에 한 번 갱신`
      + (j.google_backoff ? ' · Google 뉴스 일시 차단으로 1시간 쉬는 중(이전 값 표시)' : '');
    let html = '';
    if (S.nSort === 'sector') {
      let cur = null;
      ts.forEach((t) => {
        const key = `${t.market}·${t.sector}`;
        if (key !== cur) { cur = key; html += `<h3 class="tn-group">${tnMk(t)}${esc(t.sector)}</h3>`; }
        html += tnRow(t);
      });
    } else html = ts.map(tnRow).join('');
    list.innerHTML = `<div class="card tn-card">${html}</div>`;
  }
  async function loadThemeNews() {
    const seq = ++S.nSeq;
    S.nAt = Date.now();
    try {
      const r = await fetch(`/api/screener/theme-news?market=${S.nMarket}&sort=${S.nSort}`);
      const j = await r.json();
      if (seq !== S.nSeq) return;
      renderThemeNews(j);
    } catch (e) {
      if (seq === S.nSeq) $('#tnList').innerHTML = '<div class="card ab-empty">불러오지 못했습니다. 새로고침해 주세요.</div>';
    }
  }
  (function bindThemeNews() {
    const seg = (id, key, attr) => $$(`#${id} button`).forEach((b) => {
      const on = b.dataset[attr] === S[key];
      b.classList.toggle('active', on); b.setAttribute('aria-pressed', on);
      b.onclick = () => { S[key] = b.dataset[attr]; S.nOpen = new Set(); seg(id, key, attr); writeUrl(); loadThemeNews(); };
    });
    S._tnPaint = () => { seg('tnMarket', 'nMarket', 'm'); seg('tnSort', 'nSort', 's'); };
    $('#tnList').addEventListener('click', (e) => {
      const h = e.target.closest('.tn-head');
      if (!h) return;
      const row = h.closest('.tn-row'), id = row.dataset.id, open = !S.nOpen.has(id);
      if (open) S.nOpen.add(id); else S.nOpen = new Set([...S.nOpen].filter((x) => x !== id));
      row.classList.toggle('open', open);
      h.setAttribute('aria-expanded', open);
      $('.tn-body', row).hidden = !open;
    });
  })();

  // ── 시황 브리핑 · SNS 선행 (외부 시황 봇 Webhook · 하루 6회) ──────────────────────────────
  const MB_STAGE = { s1: ['SNS 선행', 'mb-s1'], s2: ['뉴스 확산', 'mb-s2'], s3: ['공식 확인', 'mb-s3'] };
  const MB_SENT = { positive: '호재', negative: '악재' };
  const _kstFmt = (() => { try { return new Intl.DateTimeFormat('ko-KR', { timeZone: 'Asia/Seoul', month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false }); } catch (e) { return null; } })();
  function kstAt(iso, withDay) {
    const d = iso ? new Date(iso) : null;
    if (!d || isNaN(d) || !_kstFmt) return '';
    const p = Object.fromEntries(_kstFmt.formatToParts(d).map((x) => [x.type, x.value]));
    const hm = `${p.hour === '24' ? '00' : p.hour}:${p.minute}`;
    return withDay ? `${p.month}/${p.day} ${hm}` : hm;
  }
  const mbPct = (v) => v == null ? '' : `<b class="mb-chg ${v > 0 ? 'mb-up' : v < 0 ? 'mb-dn' : ''}">${pct(v, 1)}</b>`;
  function mbTicker(e) {
    const vr = e.vol_ratio != null ? `<span class="mb-vr">거래량 ${Number(e.vol_ratio).toFixed(1)}배</span>` : '';
    const tags = (e.tags || []).map((g) => `<span class="mb-tag ${g === '수급 동반' ? 'is-flow' : g === '변동성 주의' ? 'is-warn' : 'is-cold'}">${esc(g)}</span>`).join('');
    return `<a class="mb-tk" href="/stock/${encodeURIComponent(e.ticker)}"><span class="mb-tk-n">${esc(e.name || e.ticker)}</span>${mbPct(e.change_pct)}${vr}${tags}</a>`;
  }
  function mbCard(x, withDay) {
    const [sl, sc] = MB_STAGE[x.stage] || MB_STAGE.s2;
    const mk = x.market ? `<span class="mb-b mb-mk">${x.market === 'KR' ? '한국' : '미국'}</span>` : '';
    const md = x.matched_disclosure && typeof x.matched_disclosure === 'object' ? x.matched_disclosure : null;
    const why = md ? '' : x.matched_theme ? ` · ${esc(x.matched_theme.name)} 급증` : '';
    const mdTxt = md ? `공시 확인 · ${md.source ? `${esc(md.source)}: ` : ''}${esc(md.title || '')}` : '';
    const mdTip = md && md.reason ? ` title="${esc(md.reason)}"` : '';
    const disc = !md ? '' : /^https?:\/\//i.test(md.source_url || '')
      ? `<a class="mb-disc-link" href="${esc(md.source_url)}" target="_blank" rel="noopener noreferrer"${mdTip}>${mdTxt} ↗</a>`
      : `<span class="mb-disc-link"${mdTip}>${mdTxt}</span>`;
    const om = x.official_meta && typeof x.official_meta === 'object' ? x.official_meta : null;
    const cited = om && om.origin === 'reported' ? '<span class="mb-b mb-cited" title="언론 보도를 근거로 확인한 1차 공식 행위 (원문 대조 아님)">보도 인용</span>' : '';
    const offLine = !om || md ? ''
      : om.origin === 'reported' ? `<p class="mb-off-line">공식 행위 · ${esc(om.label || '공식 행위')}${om.reason ? ` — ${esc(om.reason)}` : ''}</p>`
        : om.origin === 'direct' ? `<p class="mb-off-line">공식 출처 · ${esc(om.label || '공식 출처')}</p>` : '';
    const plat = x.platform ? `<span class="mb-b">${esc(x.platform)}</span>` : '';
    const stale = x.is_stale ? `<span class="mb-b mb-stale" title="발행 후 ${Number(x.stale_hours) || 48}시간 이상 지난 기사입니다">이전 기사</span>` : '';
    const sent = MB_SENT[x.sentiment] ? `<span class="mb-b mb-sent-${x.sentiment}">${MB_SENT[x.sentiment]}</span>` : '';
    const at = kstAt(x.at || x.published_at || (S.mb && S.mb.received_at), withDay);
    const mc = x.mention_count ? `<span class="mb-mc">언급 ${Number(x.mention_count).toLocaleString('ko-KR')}회</span>` : '';
    const link = x.source_url ? `<a class="mb-src" href="${esc(x.source_url)}" target="_blank" rel="noopener noreferrer">원문 보기 ↗</a>` : '';
    const tks = (x.enriched_tickers || []).map(mbTicker).join('');
    return `<article class="mb-card ${sc}">
      <div class="mb-badges">${mk}<span class="mb-b mb-stage ${sc}">${sl}${why}</span>${cited}${stale}${plat}${sent}${at ? `<span class="mb-at">${at}</span>` : ''}</div>
      <h4 class="mb-title">${esc(x.title)}</h4>
      ${x.summary ? `<p class="mb-sum">${esc(x.summary)}</p>` : ''}
      ${disc}${offLine}
      ${tks ? `<div class="mb-tks">${tks}</div>` : ''}
      ${link || mc ? `<div class="mb-foot">${mc}${link}</div>` : ''}
    </article>`;
  }
  function renderSlots() {
    const j = S.mb, el = $('#mbSlots');
    if (!j) return;
    el.innerHTML = (j.slots_status || []).map((s) => {
      const on = s.slot === j.slot && j.available;
      return `<button type="button" class="mb-slot${s.received ? '' : ' is-wait'}${on ? ' active' : ''}" data-slot="${esc(s.slot)}"
        aria-pressed="${on}"${s.received ? '' : ' disabled'} title="${esc(s.label)} ${esc(s.time)}${s.received ? ` · ${kstAt(s.received_at, true)} 수신` : ' · 아직 안 옴'}">
        <span class="mb-slot-l">${esc(s.label)}</span><span class="mb-slot-t">${s.received ? esc(s.time) : '대기'}</span></button>`;
    }).join('');
  }
  // 수신 시점 박제 지표 (서버 ingest 때 저장 · 조회 때 외부 호출 없음)
  function mbSnapNum(it) {
    const v = Number(it.value);
    if (!isFinite(v)) return '-';
    const d = it.kind === 'fx' ? (Math.abs(v - Math.round(v)) < 0.05 ? 0 : 1) : 2;
    return v.toLocaleString('ko-KR', { minimumFractionDigits: d, maximumFractionDigits: d });
  }
  function mbSnapStrip(ms) {
    const rows = ms && Array.isArray(ms.items) ? ms.items : [];
    if (!rows.length) return '';
    const cells = rows.slice(0, 6).map((it) => {
      const c = it.change_pct == null || !isFinite(Number(it.change_pct)) ? null : Number(it.change_pct);
      const cls = c == null || it.kind === 'vix' ? '' : c > 0 ? ' is-up' : c < 0 ? ' is-dn' : '';
      const ch = c == null ? '' : `<span class="mb-mkt-c${cls}">${c > 0 ? '+' : ''}${c.toFixed(2)}%</span>`;
      const lbl = it.label || it.symbol || '';
      // sa-v251 시안 A: 현물 · 선물 모두 .mb-mkt-head 한 줄(배지 유무와 관계없이 칸 높이 같음)
      const fut = it.is_futures === true;
      const head = `<div class="mb-mkt-head"><span class="mb-mkt-l">${esc(lbl)}</span>${fut ? '<span class="mb-mkt-fut">선물</span>' : ''}</div>`;
      let tip = '';
      if (fut) {
        const dm = Number(it.delay_min);
        tip = `${lbl} 선물 (${it.futures_symbol || 'CME'})${dm > 0 ? ` · 약 ${dm}분 지연` : ''}${it.futures_closed ? ' · 야간 종가' : ''}`;
        if (it.spot_value != null && isFinite(Number(it.spot_value))) {
          const sc = it.spot_change_pct == null || !isFinite(Number(it.spot_change_pct)) ? null : Number(it.spot_change_pct);
          tip += ` / 직전 현물 ${mbSnapNum({ value: it.spot_value, kind: it.kind })}${sc == null ? '' : ` (${sc > 0 ? '+' : ''}${sc.toFixed(2)}%)`}`;
        }
      }
      return `<div class="mb-mkt-item${fut ? ' is-fut' : ''}"${fut ? ` title="${esc(tip)}"` : ''}>${head}<span class="mb-mkt-v">${mbSnapNum(it)}</span>${ch}</div>`;
    }).join('');
    const anyFut = rows.slice(0, 6).some((it) => it.is_futures === true);
    return `<div class="mb-mkt-strip" title="${esc(kstAt(ms.as_of, true))} 브리핑 수신 시점 시세${anyFut ? ' (정규장 외 선물 반영)' : ''}">${cells}</div>`;
  }
  function renderBrief() {
    const j = S.mb, body = $('#mbBody');
    if (!j) return;
    renderSlots();
    $('#mbAsof').textContent = j.available ? `${kstAt(j.received_at, true)} 수신` : '';
    if (!j.available) {
      const times = (j.slots_status || j.slots || []).map((s) => s.time).filter(Boolean).join(' · ')
        || '08:20 · 12:00 · 15:45 · 20:00 · 22:50 · 06:30';
      body.innerHTML = `<div class="card mb-wait"><p class="mb-wait-t">아직 도착한 시황 브리핑이 없어요</p>
        <p class="mb-wait-s">하루 6번 · ${esc(times)} (KST) 에 자동으로 도착해요.</p></div>`;
      return;
    }
    const items = j.items || [], c = j.stage_counts || {};
    const list = S.mbStage === 'all' ? items : items.filter((x) => x.stage === S.mbStage);
    const mk = j.market === 'KR' ? '한국' : j.market === 'US' ? '미국' : '한국 · 미국';
    const chips = [['all', '전체', items.length], ['s1', 'SNS 선행', c.s1 || 0], ['s2', '뉴스 확산', c.s2 || 0], ['s3', '공식 확인', c.s3 || 0]]
      .map(([k, l, n]) => `<button type="button" data-st="${k}" class="${S.mbStage === k ? 'active' : ''}" aria-pressed="${S.mbStage === k}">${l} <span class="mb-n">${n}</span></button>`).join('');
    body.innerHTML = `<section class="card mb-summary">
        <header class="mb-sum-h"><h3>${esc(j.slot_label)} 브리핑</h3><span class="mb-b mb-mk">${mk}</span><span class="mb-at">${esc(String(j.date).slice(5).replace('-', '/'))} · ${kstAt(j.received_at)} 수신</span>${Number(j.revision) > 1 && j.corrected_at ? `<span class="mb-rev" title="최초 수신 ${esc(kstAt(j.first_received_at, true))} · ${Number(j.revision)}차 수정">수정됨 · ${kstAt(j.corrected_at)}</span>` : ''}</header>
        ${mbSnapStrip(j.market_snapshot)}
        <ul class="mb-lines">${(j.summary_lines || []).slice(0, 3).map((l) => `<li>${esc(l)}</li>`).join('')}</ul>
      </section>
      ${items.length ? `<div class="sc-seg mb-stagef" role="group" aria-label="단계 필터" id="mbStage">${chips}</div>` : ''}
      <div class="mb-list">${list.length ? list.map((x) => mbCard(x, false)).join('')
        : `<div class="card ab-empty">${items.length ? '이 단계의 이슈가 없어요.' : '이번 브리핑에는 개별 이슈가 없어요.'}</div>`}</div>`;
  }
  function renderSns() {
    const j = S.sns, el = $('#snsList');
    if (!j) return;
    el.innerHTML = (j.items || []).length ? `<div class="mb-list">${j.items.map((x) => mbCard(x, true)).join('')}</div>`
      : '<div class="card mb-wait"><p class="mb-wait-t">최근 48시간 SNS 선행 이슈가 없어요</p><p class="mb-wait-s">시황 브리핑이 도착하면 SNS · 커뮤니티 발 이슈만 따로 모아 보여드려요.</p></div>';
  }
  async function loadBrief(slot) {
    const seq = ++S.mbSeq;
    S.mbAt = Date.now();
    const q = slot && S.mb ? `?date=${encodeURIComponent(S.mb.date)}&slot=${encodeURIComponent(slot)}` : '';
    try {
      const j = await (await fetch(`/api/screener/muse-briefing${q}`)).json();
      if (seq !== S.mbSeq) return;
      S.mb = j; renderBrief();
    } catch (e) {
      if (seq === S.mbSeq) $('#mbBody').innerHTML = '<div class="card ab-empty">불러오지 못했습니다. 새로고침해 주세요.</div>';
    }
  }
  async function loadSns() {
    const seq = ++S.snsSeq;
    S.snsAt = Date.now();
    try {
      const j = await (await fetch('/api/screener/muse-briefing?view=sns')).json();
      if (seq !== S.snsSeq) return;
      S.sns = j; renderSns();
    } catch (e) {
      if (seq === S.snsSeq) $('#snsList').innerHTML = '<div class="card ab-empty">불러오지 못했습니다. 새로고침해 주세요.</div>';
    }
  }
  function loadNewsView(force) {
    const stale = (at) => force || Date.now() - (at || 0) > 60000;
    if (S.nView === 'brief') { if (stale(S.mbAt)) loadBrief(); else renderBrief(); }
    else if (S.nView === 'sns') { if (stale(S.snsAt)) loadSns(); else renderSns(); }
    else if (stale(S.nAt)) loadThemeNews();
  }
  function paintNewsView() {
    const v = S.nView;
    $$('#tnView button').forEach((b) => { const on = b.dataset.v === v; b.classList.toggle('active', on); b.setAttribute('aria-pressed', on); });
    $('#mbHead').hidden = v !== 'brief'; $('#mbBody').hidden = v !== 'brief'; $('#mbAsof').hidden = v !== 'brief';
    $('#snsHead').hidden = v !== 'sns'; $('#snsList').hidden = v !== 'sns';
    $('#tnBuzzHead').hidden = v !== 'buzz'; $('#tnList').hidden = v !== 'buzz';
  }
  (function bindNewsViews() {
    $$('#tnView button').forEach((b) => b.addEventListener('click', () => {
      if (S.nView === b.dataset.v) return;
      S.nView = b.dataset.v; paintNewsView(); writeUrl(); loadNewsView(false);
    }));
    $('#mbSlots').addEventListener('click', (e) => {
      const b = e.target.closest('.mb-slot');
      if (!b || b.disabled || (S.mb && S.mb.slot === b.dataset.slot && S.mb.available)) return;
      S.mbStage = 'all'; loadBrief(b.dataset.slot);
    });
    $('#mbBody').addEventListener('click', (e) => {
      const b = e.target.closest('#mbStage button');
      if (!b) return;
      S.mbStage = b.dataset.st; renderBrief();
    });
  })();

  // ── 시작 ───────────────────────────────────────────────────────────────
  (async function init() {
    readUrl();
    if (S._trOpenMore) S._trOpenMore();
    paintPick();
    if (S._tnPaint) S._tnPaint();
    paintNewsView();
    if (S.tab === 'trends' || S.tab === 'disclosures' || S.tab === 'theme-news') { selectTab(S.tab); }   // 메타를 기다리지 않고 바로 표시
    $$('#scMarket button').forEach((x) => { const on = x.dataset.m === S.market; x.classList.toggle('active', on); x.setAttribute('aria-pressed', on); });
    if (window.SAWatch && document.getElementById('notifyBell')) {
      try { await SAWatch.load(); S.loggedIn = true; } catch (e) { S.loggedIn = false; }
      paintRowButtons();
    }
    try { await loadMeta(); } catch (e) { $('#scList').innerHTML = '<p class="ab-empty">불러오지 못했습니다. 새로고침해 주세요.</p>'; }
    selectTab(S.tab);
    if (S.meta) runQuery();
    renderBasket();
  })();
})();
