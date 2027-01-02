/**
 * 내 자산 (/portfolio) — 실계좌 포트폴리오 · 관심종목 · 내 알림.
 * 홈에서 분리한 기능을 그대로 옮긴 페이지 전용 스크립트 (main.js 를 불러오지 않는다).
 * 로그인 사용자에게만 로드된다 (비로그인은 템플릿이 로그인 카드만 그림).
 */
(function () {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const esc = (t) => String(t == null ? '' : t).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const store = {
    get(k) { try { return localStorage.getItem(k); } catch (e) { return null; } },
    set(k, v) { try { localStorage.setItem(k, v); } catch (e) {} },
  };

  const S = {
    holdings: [], summary: null, me: null,
    mask: store.get('sa_pf_mask') === '1',
    sort: ['weight', 'ret', 'value'].includes(store.get('sa_pf_sort')) ? store.get('sa_pf_sort') : 'weight',
    sub: 'hold', tab: 'portfolio',
    risk: { data: null, stale: true, loading: false },
  };
  const MASK = '••••••••';

  // ── 숫자 표기 ──
  // 통화 기호 (sa-v220): KRW 원 · USD $ · JPY ¥(정수~소수 1자리) · HKD HK$
  const CUR_SYM = { USD: '$', JPY: '¥', HKD: 'HK$' };
  const curSym = (cur) => (cur === 'KRW' ? '원' : CUR_SYM[cur] || '$');
  function money(v, cur, signed, plain) {
    if (v == null || isNaN(v)) return '—';
    if (S.mask && !plain) return cur === 'KRW' ? MASK + '원' : curSym(cur) + MASK;
    const n = Number(v), sign = signed ? (n > 0 ? '+' : n < 0 ? '-' : '') : (n < 0 ? '-' : '');
    const a = Math.abs(n);
    if (cur === 'KRW') return sign + Math.round(a).toLocaleString('ko-KR') + '원';
    if (cur === 'JPY') return sign + '¥' + a.toLocaleString('ja-JP', { maximumFractionDigits: 1 });
    return sign + curSym(cur) + a.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }
  const won = (v, signed) => money(v, 'KRW', signed);
  const qtyTxt = (q) => (q == null ? '—' : Number(q).toLocaleString('en-US', { maximumFractionDigits: 2 }) + '주');
  const pctTxt = (p, d = 2) => (p == null ? '—' : `${p > 0 ? '+' : p < 0 ? '-' : ''}${Math.abs(p).toFixed(d)}%`);
  const tone = (v) => (v == null ? '' : v > 0 ? 'up' : v < 0 ? 'down' : '');
  const krwShort = (v) => {
    if (v == null) return '—';
    if (S.mask) return MASK + '원';
    const a = Math.abs(v), sg = v < 0 ? '-' : '';
    if (a >= 1e8) return `${sg}${(a / 1e8).toFixed(2)}억원`;
    if (a >= 1e4) return `${sg}${(a / 1e4).toLocaleString('ko-KR', { maximumFractionDigits: a >= 1e6 ? 0 : 1 })}만원`;
    return `${sg}${Math.round(a).toLocaleString('ko-KR')}원`;
  };
  const fx = () => (S.summary && S.summary.fx_usd_krw) || 1400;
  // 통화 → 원화 환율: 서버 summary.fx_rates 우선 (JPY 등을 달러 환율로 잘못 곱하지 않게, sa-v220)
  const rateOf = (cur) => {
    cur = cur || 'USD';
    if (cur === 'KRW') return 1;
    const r = S.summary && S.summary.fx_rates && +S.summary.fx_rates[cur];
    if (r > 0) return r;
    return cur === 'USD' ? fx() : null;
  };
  const valueKrw = (h) => {
    if (h.current_price == null) return null;
    const v = h.current_price * (Number(h.quantity) || 0);
    const r = rateOf(h.currency || 'USD');
    return r == null ? null : v * r;
  };
  const mkOf = (h) => {
    const t = (h.ticker || '').toUpperCase(), c = h.currency || '';
    if (c === 'KRW' || /\.(KS|KQ)$/.test(t)) return ['kr', '국내'];
    if (c === 'JPY' || /\.T$/.test(t)) return ['jp', '일본'];
    if (c === 'HKD' || /\.HK$/.test(t)) return ['hk', '홍콩'];
    return ['us', '미국'];
  };

  const ICON = {
    eye: '<svg viewBox="0 0 24 24" width="17" height="17" aria-hidden="true" focusable="false"><path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12z" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round"/><circle cx="12" cy="12" r="3" fill="none" stroke="currentColor" stroke-width="2"/></svg>',
    eyeOff: '<svg viewBox="0 0 24 24" width="17" height="17" aria-hidden="true" focusable="false"><path d="M3 3l18 18M10.6 5.1A10.8 10.8 0 0 1 12 5c6.4 0 10 7 10 7a17.6 17.6 0 0 1-3.2 4.1M6.6 6.6C3.7 8.4 2 12 2 12s3.6 7 10 7a9.7 9.7 0 0 0 5.4-1.6M9.9 9.9a3 3 0 0 0 4.2 4.2" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    edit: '<svg viewBox="0 0 24 24" width="15" height="15" aria-hidden="true" focusable="false"><path d="M4 20h4L19 9l-4-4L4 16v4zM14 6l4 4" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    del: '<svg viewBox="0 0 24 24" width="15" height="15" aria-hidden="true" focusable="false"><path d="M18 6 6 18M6 6l12 12" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" fill="none"/></svg>',
  };

  // ── 상단 탭 (?tab=portfolio|watch|alerts) ──
  const TABS = ['portfolio', 'watch', 'alerts'];
  function setTab(tab, opts = {}) {
    if (!TABS.includes(tab)) tab = 'portfolio';
    S.tab = tab;
    TABS.forEach((t) => {
      const b = $('paTab-' + t), p = $('paPanel-' + t);
      const on = t === tab;
      if (b) { b.classList.toggle('active', on); b.setAttribute('aria-selected', on ? 'true' : 'false'); b.tabIndex = on ? 0 : -1; if (on && opts.focus) b.focus(); }
      if (p) p.classList.toggle('hidden', !on);
    });
    if (opts.push !== false) {
      const u = new URL(location.href);
      if (tab === 'portfolio') u.searchParams.delete('tab'); else u.searchParams.set('tab', tab);
      history.replaceState(null, '', u.pathname + u.search + u.hash);
    }
    if (tab === 'watch' && window.SAWatch) SAWatch.renderList($('watchList'), (t) => { location.href = '/stock/' + encodeURIComponent(t); });
    if (tab === 'alerts' && window.SAAlerts) SAAlerts.renderHome($('paAlerts'));
  }
  function setCount(tab, n) {
    const el = $('paN-' + tab);
    if (el) el.textContent = n == null ? '' : `(${n})`;
  }
  function initTabs() {
    const btns = TABS.map((t) => $('paTab-' + t)).filter(Boolean);
    btns.forEach((b, i) => {
      b.addEventListener('click', () => setTab(b.dataset.tab));
      b.addEventListener('keydown', (e) => {
        if (e.key !== 'ArrowRight' && e.key !== 'ArrowLeft') return;
        e.preventDefault();
        const j = (i + (e.key === 'ArrowRight' ? 1 : btns.length - 1)) % btns.length;
        setTab(btns[j].dataset.tab, { focus: true });
      });
    });
    // 관심종목 · 알림 목록이 바뀌면(삭제 등) 탭 숫자도 따라간다
    const wl = $('watchList');
    if (wl && window.MutationObserver) new MutationObserver(() => { if (window.SAWatch && !wl.querySelector('.pf-loading')) setCount('watch', SAWatch.size()); }).observe(wl, { childList: true });
    const al = $('paAlerts');
    if (al && window.MutationObserver) new MutationObserver(() => { const n = al.querySelector('.al-n'); if (n) setCount('alerts', +n.textContent || 0); }).observe(al, { childList: true, subtree: true });
  }
  async function loadCounts() {
    if (window.SAWatch) SAWatch.load(true).then((m) => setCount('watch', m.size)).catch(() => {});
    try {
      const r = await fetch('/api/alerts/rules');
      if (r.ok) { const d = await r.json(); setCount('alerts', (d.rules || []).length); }
    } catch (e) { /* 숫자만 비워 둔다 */ }
  }

  // ── 포트폴리오 ──
  async function loadPortfolio() {
    const box = $('paHold');
    if (!S.holdings.length && box) box.innerHTML = '<div class="pf-loading">불러오는 중...</div>';
    try {
      const r = await fetch('/api/portfolio?summary=1');
      const d = await r.json();
      S.holdings = Array.isArray(d) ? d : (d.holdings || []);
      S.summary = Array.isArray(d) ? null : d.summary;
    } catch (e) {
      if (box) box.innerHTML = '<div class="pf-loading">불러오기 실패</div>';
      return;
    }
    S.risk.stale = true;                                    // 보유 종목이 바뀌었을 수 있음 → 리스크는 다음에 열 때 다시
    setCount('portfolio', S.holdings.length);
    renderAll();
    if (S.sub === 'risk') loadRisk();
  }
  function renderAll() {
    renderSummary();
    renderWeights();
    renderHoldings();
    paintMask();
    if (S.sub === 'risk' && S.risk.data) renderRisk(S.risk.data);
  }

  function renderSummary() {
    const s = S.summary;
    const n = S.holdings.length;
    $('paTotal').textContent = s && s.count ? won(s.total_value_krw) : (n ? '—' : won(0));
    const pl = $('paPl');
    if (s && s.count) {
      pl.className = 'pa-pl ' + tone(s.pl_krw);
      pl.textContent = `${won(s.pl_krw, true)}${s.pl_pct != null ? ` (${pctTxt(s.pl_pct)})` : ''}`;
    } else { pl.className = 'pa-pl'; pl.textContent = n ? '' : '보유 종목을 추가하면 평가금액과 손익을 계산해 드려요.'; }
    $('paCost').textContent = s && s.count ? won(s.total_cost_krw) : '—';
    $('paCount').textContent = `${n}개`;
    const cur = $('paCur');
    const cw = (s && s.currency_weights) || {};
    const usd = +cw.USD || 0, krw = +cw.KRW || 0;
    const oth = Math.max(0, Math.round((Object.values(cw).reduce((a, v) => a + (+v || 0), 0) - usd - krw) * 10) / 10);
    if (!s || !s.count || usd + krw + oth <= 0) { cur.innerHTML = ''; return; }
    const othNames = Object.keys(cw).filter((c) => c !== 'USD' && c !== 'KRW');
    const othLbl = othNames.map((c) => ({ JPY: '엔화', HKD: '홍콩달러' }[c] || c)).join(' · ') || '기타';
    const othFx = othNames.map((c) => (s.fx_rates && s.fx_rates[c] ? ` · 1${c === 'JPY' ? '엔' : c} ${(+s.fx_rates[c]).toLocaleString('ko-KR', { maximumFractionDigits: 2 })}원` : '')).join('');
    const missing = s.priced_count < s.count ? ` 현재가를 못 가져온 ${s.count - s.priced_count}개 종목은 손익 계산에서 뺐어요.` : '';
    cur.innerHTML = `
      <div class="pa-stack" role="img" aria-label="통화 비중 달러 ${usd}% · 원화 ${krw}%${oth ? ` · ${othLbl} ${oth}%` : ''}">
        ${usd ? `<i class="pa-c-usd" style="width:${usd}%"></i>` : ''}${krw ? `<i class="pa-c-krw" style="width:${krw}%"></i>` : ''}${oth ? `<i class="pa-c-oth" style="width:${oth}%"></i>` : ''}</div>
      <div class="pa-legend"><span><i class="pa-c-usd"></i>달러 <b>${usd}%</b></span><span><i class="pa-c-krw"></i>원화 <b>${krw}%</b></span>${oth ? `<span><i class="pa-c-oth"></i>${esc(othLbl)} <b>${oth}%</b></span>` : ''}</div>
      <p class="pa-note">외화 종목은 현재 환율(1달러 ${Math.round(s.fx_usd_krw || 0).toLocaleString('ko-KR')}원${othFx})로 환산했어요. 매입 당시 환율은 반영되지 않아요.${missing}</p>`;
  }

  function renderWeights() {
    const el = $('paWeights');
    const top = (S.summary && S.summary.top_weights) || [];
    if (!top.length) { el.innerHTML = '<div class="pa-wempty">보유 종목을 추가하면 비중이 큰 순서로 보여 드려요.</div>'; return; }
    el.innerHTML = top.slice(0, 5).map((t, i) => `
      <a class="pa-wrow" href="/stock/${encodeURIComponent(t.ticker)}">
        <span class="pa-wname" title="${esc(t.name || t.ticker)}">${esc(t.name || t.ticker)}</span>
        <span class="pa-wbar"><i style="width:${Math.max(2, Math.min(100, t.pct))}%;opacity:${(1 - i * 0.14).toFixed(2)}"></i></span>
        <span class="pa-wpct">${(+t.pct).toFixed(1)}%</span></a>`).join('');
  }

  function sorted() {
    const tot = S.holdings.reduce((a, h) => a + (valueKrw(h) || 0), 0);
    const rows = S.holdings.map((h) => {
      const v = valueKrw(h);
      return { h, v, w: v != null && tot > 0 ? v / tot * 100 : null };
    });
    const nz = (x) => (x == null ? -Infinity : x);
    const key = { weight: (r) => nz(r.w), value: (r) => nz(r.v), ret: (r) => nz(r.h.return_pct) }[S.sort];
    return rows.sort((a, b) => key(b) - key(a));
  }

  function rowHTML({ h, w }) {
    const cur = h.currency || 'USD';
    const q = Number(h.quantity) || 0;
    const hasPx = h.current_price != null;
    const value = hasPx ? h.current_price * q : null;
    const cls = tone(h.return_pct) || 'flat';
    const tk = esc(h.ticker), nm = esc(h.name || h.ticker);
    const [mkc, mkt] = mkOf(h);
    const mk = `<span class="pa-mk ${mkc}">${mkt}</span>`;
    const logo = window.renderStockLogo ? renderStockLogo(h.ticker, h.name, 'md') : '';
    const wTxt = w == null ? '—' : `${w.toFixed(1)}%`;
    return `
      <div class="pa-row" role="row" tabindex="0" data-t="${tk}" aria-label="${nm} 종목 분석 보기">
        <div class="pa-c-stock" role="cell">${logo}<div class="pa-id"><div class="pa-nm"><span class="pa-nm-t" title="${nm}">${nm}</span>${mk}</div><div class="pa-tk">${tk}</div></div></div>
        <div class="pa-c-mk" role="cell">${mk}</div>
        <div class="pa-c-qty" role="cell"><div>${qtyTxt(q)}</div><div class="pa-sub">평균 ${money(h.purchase_price, cur, false, true)}</div></div>
        <div class="pa-c-w" role="cell">${wTxt}</div>
        <div class="pa-c-val" role="cell">${hasPx ? money(value, cur) : '<span class="pa-sub">시세 대기</span>'}</div>
        <div class="pa-c-pl ${cls}" role="cell"><div>${pctTxt(h.return_pct)}</div><div class="pa-sub">${money(h.return_amount, cur, true)}</div></div>
        <div class="pa-c-m2" aria-hidden="true">${qtyTxt(q)} · 비중 ${wTxt}</div>
        <div class="pa-c-acts" role="cell">
          ${window.SAAlerts ? `<button type="button" class="pft-btn pa-al" data-act="alert" data-id="${h.id}" title="알림 설정" aria-label="${nm} 알림 설정">${SAAlerts.bellSvg(15)}</button>` : ''}
          <button type="button" class="pft-btn" data-act="edit" data-id="${h.id}" title="매입가·수량 수정" aria-label="${nm} 매입가·수량 수정">${ICON.edit}</button>
          <button type="button" class="pft-btn del" data-act="del" data-id="${h.id}" title="삭제" aria-label="${nm} 삭제">${ICON.del}</button>
        </div>
      </div>`;
  }

  function renderHoldings() {
    const box = $('paHold');
    $('paHoldN').textContent = S.holdings.length || '';
    if (!S.holdings.length) {
      box.innerHTML = '<div class="pf-empty">보유 종목이 없습니다. <b>+ 종목 추가</b>로 실제 보유 종목을 등록해 보세요.</div>';
      return;
    }
    box.innerHTML = `
      <div class="pa-table" role="table" aria-label="내 포트폴리오 보유 종목">
        <div class="pa-head" role="row">
          <span role="columnheader">종목</span><span role="columnheader">시장</span><span role="columnheader">수량 · 평균가</span>
          <span role="columnheader">비중</span><span role="columnheader">평가금액</span><span role="columnheader">수익률 · 손익</span><span role="columnheader" class="pa-h-acts">관리</span>
        </div>
        ${sorted().map(rowHTML).join('')}
      </div>`;
  }

  function onHoldClick(e) {
    const btn = e.target.closest('button[data-act]');
    const row = e.target.closest('.pa-row');
    if (btn) {
      e.stopPropagation();
      const h = S.holdings.find((x) => String(x.id) === btn.dataset.id);
      if (!h) return;
      if (btn.dataset.act === 'edit') openEdit(h);
      else if (btn.dataset.act === 'del') delHolding(h);
      else if (btn.dataset.act === 'alert' && window.SAAlerts) SAAlerts.open(h.ticker, h.name || h.ticker, h.current_price, h.currency || 'USD');
      return;
    }
    if (row && !e.target.closest('a')) location.href = '/stock/' + encodeURIComponent(row.dataset.t);
  }

  async function delHolding(h) {
    if (!confirm(`${h.name || h.ticker} 을(를) 포트폴리오에서 삭제할까요?`)) return;
    try { await fetch(`/api/portfolio/${h.id}`, { method: 'DELETE' }); } catch (e) { alert('네트워크 오류로 삭제하지 못했습니다.'); return; }
    loadPortfolio();
  }

  // ── 금액 가리기 ──
  function paintMask() {
    const b = $('paMask');
    if (!b) return;
    b.innerHTML = S.mask ? ICON.eyeOff : ICON.eye;
    b.setAttribute('aria-pressed', S.mask ? 'true' : 'false');
    const t = S.mask ? '금액 보이기' : '금액 가리기';
    b.setAttribute('aria-label', t); b.title = t;
    document.body.classList.toggle('pa-masked', S.mask);
  }
  function toggleMask() {
    S.mask = !S.mask;
    store.set('sa_pf_mask', S.mask ? '1' : '0');
    renderAll();
  }

  // ── 보기 전환: 보유 종목 | 리스크 · 배당 ──
  function setSub(sub, focus) {
    S.sub = sub;
    document.querySelectorAll('#paSeg .pa-seg-b').forEach((b) => {
      const on = b.dataset.sub === sub;
      b.classList.toggle('on', on); b.setAttribute('aria-selected', on ? 'true' : 'false'); b.tabIndex = on ? 0 : -1;
      if (on && focus) b.focus();
    });
    $('paHold').classList.toggle('hidden', sub !== 'hold');
    $('pfSubRisk').classList.toggle('hidden', sub !== 'risk');
    $('paSortWrap').classList.toggle('hidden', sub !== 'hold');
    if (sub === 'risk') { if (S.risk.stale || !S.risk.data) loadRisk(); else renderRisk(S.risk.data); }
  }

  // ── 리스크 · 배당 (홈에서 옮긴 패널, 금액은 가리기 상태를 따른다) ──
  const ER_SESS = { BMO: '장전', AMC: '장후' };
  const mmdd = (iso) => (iso ? iso.slice(5).replace('-', '.') : '');
  const eps = (v, cur) => (v == null ? '—' : cur === 'KRW' ? `${Math.round(v).toLocaleString('ko-KR')}원` : `${cur ? curSym(cur) : ''}${(+v).toFixed(2)}`);
  const SEC_COLORS = ['#38BDF8', '#34D399', '#A78BFA', '#FBBF24'];
  const secColor = (name, i) => window.SATheme.ink(name === '기타' ? '#94A3B8' : SEC_COLORS[i] || '#94A3B8');
  window.addEventListener('sa:themechange', () => { if (S.risk.data) renderRisk(S.risk.data); });

  async function loadRisk() {
    const el = $('pfSubRisk');
    if (!el || S.risk.loading) return;
    S.risk.loading = true;
    if (!S.risk.data) el.innerHTML = '<div class="pf-loading">진단하는 중... (처음엔 배당 정보를 모으느라 몇 초 걸릴 수 있어요)</div>';
    else el.classList.add('is-loading');
    try {
      const r = await fetch('/api/portfolio/analytics');
      if (!r.ok) throw new Error(r.status);
      S.risk.data = await r.json();
      S.risk.stale = false;
      renderRisk(S.risk.data);
    } catch (e) {
      el.innerHTML = '<div class="pf-empty pr-empty">진단을 불러오지 못했습니다. 잠시 후 다시 시도해 주세요.</div>';
    } finally {
      S.risk.loading = false;
      el.classList.remove('is-loading');
    }
  }

  let earnCache = null;
  async function loadEarnings() {
    if (!earnCache) {
      try { const r = await fetch('/api/portfolio/earnings'); earnCache = r.ok ? await r.json() : null; } catch (e) { earnCache = null; }
    }
    const d = earnCache;
    const box = $('prEarn');
    if (!box) return;
    const up = (d && d.upcoming) || [];
    const head = '<h4 class="pr-h">다가오는 실적 발표 <span class="pr-sub">60일 이내</span></h4>';
    if (!d) { box.innerHTML = `${head}<p class="pr-note">실적 일정을 불러오지 못했습니다.</p>`; return; }
    if (!up.length) { box.innerHTML = `${head}<p class="pr-note">60일 안에 실적을 발표하는 보유 종목이 없어요.</p>`; return; }
    box.innerHTML = `${head}<ul class="pr-ups">${up.map((u) => `
      <li><a href="/stock/${encodeURIComponent(u.ticker)}" class="pr-up">
        ${window.renderStockLogo ? renderStockLogo(u.ticker, u.name, 'sm') : ''}
        <span class="pr-up-id"><b>${esc(u.name)}</b><small>${esc(u.ticker)} · ${mmdd(u.date)}${ER_SESS[u.session] ? ` ${ER_SESS[u.session]}` : ''}${u.eps_estimate != null ? ` · 예상 EPS ${eps(u.eps_estimate, u.currency)}` : ''}</small></span>
        ${u.beat_streak >= 2 ? `<span class="er-badge beat pr-er-badge">${u.beat_streak}연속 Beat</span>` : ''}
        <span class="pr-dday ${u.d_day <= 7 ? 'soon' : ''}">${u.d_day === 0 ? 'D-DAY' : `D-${u.d_day}`}</span></a></li>`).join('')}</ul>
      <p class="pr-note">발표일은 현지 날짜, D-day 는 한국시간 기준이에요. 예상 EPS 는 yfinance 컨센서스.</p>`;
  }

  function renderRisk(d) {
    const el = $('pfSubRisk');
    if (!el) return;
    if (!d || !d.count) {
      el.innerHTML = '<div class="pf-empty pr-empty">보유 종목을 추가하면 섹터 편중 · 환율 노출 · 월별 예상 배당을 진단해 드려요.</div>';
      return;
    }
    const dv = d.dividends || {};
    const curName = { KRW: '원화', USD: '달러' };
    const curCls = (c) => ({ KRW: 'krw', USD: 'usd' }[c] || 'etc');
    const pt = (v) => (v == null ? '—' : `${(+v).toFixed(1)}%`);
    const usd = (d.currencies || []).find((c) => c.currency === 'USD');
    const kpis = `
      <div class="pr-kpis">
        <div class="pr-kpi">
          <span class="pr-k">최대 섹터 비중</span>
          <b class="pr-v">${pt(d.max_sector_pct)}</b>
          <span class="pr-s">${esc(d.max_sector_name || '업종 정보 없음')}${(d.sectors || []).some((s) => s.name === 'ETF') ? ' · ETF 제외' : ''}${d.concentrated ? ' <span class="pr-badge warn">편중 주의</span>' : ''}</span>
        </div>
        <div class="pr-kpi">
          <span class="pr-k">외화(환율) 노출</span>
          <b class="pr-v">${pt(d.fx_exposure_pct)}</b>
          <span class="pr-s">${(d.currencies || []).map((c) => `${esc(c.currency)} ${c.pct.toFixed(0)}%`).join(' · ')}</span>
        </div>
        <div class="pr-kpi pr-kpi-div">
          <span class="pr-k">연간 예상 배당금</span>
          <b class="pr-v pr-green">${dv.annual_dividend_krw ? krwShort(dv.annual_dividend_krw) : '—'}</b>
          <span class="pr-s">${dv.annual_dividend_krw
            ? `<span class="pr-s-pc">세전 · 월 평균 약 ${krwShort(dv.monthly_avg_krw)} (${(dv.portfolio_yield_pct || 0).toFixed(2)}%)</span><span class="pr-s-m">세전 · 월 약 ${krwShort(dv.monthly_avg_krw)} · ${(dv.portfolio_yield_pct || 0).toFixed(2)}%</span>`
            : '배당 종목 없음'}</span>
        </div>
      </div>`;
    const sectors = `
      <section class="pr-box">
        <h4 class="pr-h">섹터별 비중</h4>
        <div class="pr-bars">${(d.sectors || []).map((s, i) => `
          <div class="pr-bar-row"><span class="pr-bar-name">${esc(s.name)}</span>
            <span class="pr-bar-track"><i style="width:${Math.max(1.5, s.pct)}%;background:${secColor(s.name, i)}"></i></span>
            <span class="pr-bar-pct">${s.pct.toFixed(1)}%</span></div>`).join('')}</div>
      </section>`;
    const curr = `
      <section class="pr-box">
        <h4 class="pr-h">통화(환율) 노출</h4>
        <div class="pr-stack" role="img" aria-label="${(d.currencies || []).map((c) => `${c.currency} ${c.pct}%`).join(', ')}">${(d.currencies || []).map((c) =>
          `<i class="pr-cur-${curCls(c.currency)}" style="width:${c.pct}%"></i>`).join('')}</div>
        <div class="pr-legend">${(d.currencies || []).map((c) => `
          <span><i class="pr-cur-${curCls(c.currency)}"></i>${esc(curName[c.currency] || c.currency)} <b>${c.pct.toFixed(1)}%</b> <em>${krwShort(c.value_krw)}</em></span>`).join('')}</div>
        <p class="pr-note">${usd ? `달러 자산 ${usd.pct.toFixed(1)}%는 원/달러 환율이 1% 움직이면 평가금액이 약 ${krwShort(usd.value_krw * 0.01)} 달라집니다 (적용 환율 ${Math.round(d.fx_usd_krw).toLocaleString('ko-KR')}원).` : '외화 자산이 없어 환율 변동 영향이 없습니다.'}</p>
      </section>`;
    const months = dv.months || [];
    const mx = Math.max(1, ...months);
    const mAmt = (v) => (S.mask ? MASK + '원' : `${v.toLocaleString('ko-KR')}원`);
    const monthChart = `
      <section class="pr-box">
        <h4 class="pr-h">월별 예상 배당금 <span class="pr-sub">배당락 월 기준 · 세전</span></h4>
        ${dv.annual_dividend_krw ? `
        <div class="pr-months" role="list">${months.map((v, i) => `
          <button type="button" class="pr-mcol" role="listitem" data-m="${i + 1}" data-v="${v}" title="${i + 1}월 ${mAmt(v)}" aria-label="${i + 1}월 예상 배당 ${mAmt(v)}">
            <span class="pr-mbar"><i style="height:${v ? Math.max(4, v / mx * 100) : 0}%"></i></span><span class="pr-mlab">${i + 1}</span></button>`).join('')}</div>
        <p class="pr-mcap" id="prMcap">막대를 누르면 그 달 금액이 보여요.</p>`
        : '<div class="pf-empty pr-empty">배당을 주는 보유 종목이 없어요.</div>'}
      </section>`;
    const up = dv.upcoming || [];
    const upcoming = `
      <section class="pr-box">
        <h4 class="pr-h">다가오는 배당락일</h4>
        ${up.length ? `<ul class="pr-ups">${up.map((u) => `
          <li><a href="/stock/${encodeURIComponent(u.ticker)}" class="pr-up">
            ${window.renderStockLogo ? renderStockLogo(u.ticker, u.name, 'sm') : ''}
            <span class="pr-up-id"><b>${esc(u.name)}</b><small>${esc(u.ticker)} · ${esc(u.ex_date.slice(5).replace('-', '.'))}${u.estimated ? ' (추정)' : ''}</small></span>
            <span class="pr-dday ${u.d_day <= 7 ? 'soon' : ''}">${u.d_day === 0 ? 'D-DAY' : `D-${u.d_day}`}</span>
            <span class="pr-up-amt">${krwShort(u.est_payout_krw)}</span></a></li>`).join('')}</ul>
          <p class="pr-note">배당락일 전날까지 보유해야 배당을 받습니다. '추정'은 지난 배당 간격으로 계산한 날짜예요.</p>`
        : '<div class="pf-empty pr-empty">400일 안에 예정된 배당락일이 없어요.</div>'}
      </section>`;
    el.innerHTML = `${kpis}<div class="pr-row">${sectors}${curr}</div><div class="pr-row">${monthChart}${upcoming}</div>`
      + '<section class="pr-box pr-earn" id="prEarn"><h4 class="pr-h">다가오는 실적 발표 <span class="pr-sub">60일 이내</span></h4><p class="pr-note">불러오는 중...</p></section>';
    loadEarnings();
    const cap = $('prMcap');
    el.querySelectorAll('.pr-mcol').forEach((b) => {
      const show = () => {
        el.querySelectorAll('.pr-mcol.on').forEach((x) => x.classList.remove('on'));
        b.classList.add('on');
        if (cap) cap.textContent = `${b.dataset.m}월 예상 배당 ${mAmt(+b.dataset.v)}`;
      };
      b.addEventListener('click', show);
      b.addEventListener('mouseenter', show);
      b.addEventListener('focus', show);
    });
  }

  // ── 토스 계좌 불러오기 (연동 권한이 있는 소유자 계정만 '토스 자동 연동' 탭 표시) ──
  // 토스 잔고(source=toss)만 다시 넣고, 스크린샷 · 텍스트로 가져온 다른 증권사 종목은 그대로 둔다 (sa-v219).
  async function importToss(btn) {
    if (!confirm('토스증권 계좌의 보유종목을 불러옵니다.\n토스 잔고만 최신 상태로 바뀌고, 다른 증권사 종목은 유지됩니다. 계속할까요?')) return false;
    const orig = btn.textContent;
    btn.disabled = true; btn.textContent = '불러오는 중...';
    try {
      const r = await fetch('/api/portfolio/import-toss', { method: 'POST' });
      const d = await r.json();
      if (!r.ok) { alert(d.error || '불러오기 실패'); return false; }
      await loadPortfolio();
      toast(`토스 계좌에서 ${d.imported}개 종목을 불러왔습니다.`);
      return true;
    } catch (e) {
      alert('네트워크 오류로 불러오지 못했습니다.');
      return false;
    } finally { btn.disabled = false; btn.textContent = orig; }
  }

  // ── 잔고 가져오기 (sa-v219, 시안 C): 스크린샷 AI · 텍스트 · 토스 → 검수 → 일괄 반영 ──
  // 이미지는 브라우저 canvas 에서 상단 가림 · 1400px · JPEG 0.85 로 줄여 보내고, 서버는 메모리에서만 처리한다.
  const IM = { tab: 'image', img: null, items: [], busy: false };
  const IM_TICKER = /^[A-Z0-9][A-Z0-9.\-]{0,19}$/;
  let toastT;
  function toast(msg) {
    let el = $('paToast');
    if (!el) { el = document.createElement('div'); el.id = 'paToast'; el.className = 'sc-toast'; el.setAttribute('role', 'status'); document.body.appendChild(el); }
    el.textContent = msg; el.classList.add('show');
    clearTimeout(toastT); toastT = setTimeout(() => el.classList.remove('show'), 2600);
  }
  const imFmt = (v, cur) => (v == null || isNaN(v) ? '—' : cur === 'KRW'
    ? '₩' + Math.round(v).toLocaleString('ko-KR')
    : cur === 'JPY' ? '¥' + Number(v).toLocaleString('ja-JP', { maximumFractionDigits: 1 })
      : curSym(cur) + Number(v).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 }));
  const tickerCur = (t, fb) => (/\.(KS|KQ)$/.test(t) ? 'KRW' : /\.T$/.test(t) ? 'JPY' : /\.HK$/.test(t) ? 'HKD' : (/^[A-Z]/.test(t) ? 'USD' : fb));
  const imQty = (q) => Number(q || 0).toLocaleString('en-US', { maximumFractionDigits: 4 }) + '주';
  function imMsg(t, kind) {
    const el = $('imMsg');
    el.textContent = t || '';
    el.className = 'im-msg' + (t ? '' : ' hidden') + (kind ? ' im-msg-' + kind : '');
  }
  function setImTab(t) {
    IM.tab = t;
    document.querySelectorAll('#imTabs .im-tab').forEach((b) => {
      const on = b.dataset.im === t;
      b.classList.toggle('on', on); b.setAttribute('aria-selected', on ? 'true' : 'false'); b.tabIndex = on ? 0 : -1;
    });
    ['image', 'text', 'toss'].forEach((k) => $('imPane-' + k).classList.toggle('hidden', k !== t));
    if (t === 'toss') $('imReview').classList.add('hidden');
    else if (IM.items.length) $('imReview').classList.remove('hidden');
    imMsg('');
  }
  function openImport() {
    IM.items = []; IM.img = null;
    $('imTabToss').classList.toggle('hidden', !(S.me && S.me.can_import_toss === true));
    $('imPrev').classList.add('hidden'); $('imDrop').classList.remove('hidden');
    $('imFile').value = ''; $('imText').value = '';
    $('imReview').classList.add('hidden'); $('imList').innerHTML = '';
    document.querySelector('input[name="imDup"][value="overwrite"]').checked = true; paintDup();
    setImTab('image');
    $('importModal').classList.remove('hidden');
  }
  function closeImport(e) {
    if (e && e.target !== $('importModal')) return;
    $('importModal').classList.add('hidden');
    IM.img = null;                                              // 미리보기 이미지 참조도 바로 놓는다
    const c = $('imCanvas'); c.width = c.height = 0;
  }
  function imLoad(file) {
    if (!file || !/^image\//.test(file.type)) { imMsg('이미지 파일(PNG · JPG · WEBP)만 올릴 수 있습니다.', 'err'); return; }
    const url = URL.createObjectURL(file);
    const img = new Image();
    img.onload = () => { URL.revokeObjectURL(url); IM.img = img; $('imDrop').classList.add('hidden'); $('imPrev').classList.remove('hidden'); imMsg(''); imDraw(); };
    img.onerror = () => { URL.revokeObjectURL(url); imMsg('이미지를 열 수 없습니다.', 'err'); };
    img.src = url;
  }
  function imDraw() {
    const img = IM.img, c = $('imCanvas');
    if (!img) return;
    const w = Math.min(1400, img.naturalWidth), h = Math.round(img.naturalHeight * (w / img.naturalWidth));
    c.width = w; c.height = h;
    const g = c.getContext('2d');
    g.drawImage(img, 0, 0, w, h);
    const pct = +$('imMaskPct').value;
    $('imMaskV').textContent = pct + '%';
    $('imMaskPct').disabled = !$('imMaskOn').checked;
    if ($('imMaskOn').checked && pct > 0) {
      // 가림은 이미지에 그대로 칠해 보내는 것이라 테마와 관계없이 늘 검은색
      g.fillStyle = '#0b0f17'; g.fillRect(0, 0, w, Math.round(h * pct / 100));
      g.fillStyle = '#647082'; g.font = `${Math.max(14, Math.round(w / 40))}px sans-serif`; g.textAlign = 'center'; g.textBaseline = 'middle';
      if (h * pct / 100 > 24) g.fillText('가림 처리됨', w / 2, h * pct / 200);
    }
  }
  async function imPost(body, btn) {
    if (IM.busy) return null;
    IM.busy = true;
    const orig = btn.textContent;
    btn.disabled = true; btn.textContent = body.mode === 'image' ? 'AI가 읽는 중...' : '분석 중...';
    imMsg('');
    try {
      const r = await fetch('/api/portfolio/parse-import', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) { imMsg(d.error || '분석에 실패했습니다.', 'err'); return null; }
      return d.items || [];
    } catch (e) { imMsg('네트워크 오류로 분석하지 못했습니다.', 'err'); return null; }
    finally { IM.busy = false; btn.disabled = false; btn.textContent = orig; }
  }
  async function imExtract() {
    if (!IM.img) return;
    imDraw();
    let data = $('imCanvas').toDataURL('image/jpeg', 0.85);
    const items = await imPost({ mode: 'image', image_data: data }, $('imExtract'));
    data = null;
    if (items) imSetItems(items);
  }
  async function imParseText() {
    const t = $('imText').value.trim();
    if (!t) { imMsg('붙여넣을 내용을 입력해 주세요.', 'err'); return; }
    const items = await imPost({ mode: 'text', text: t }, $('imParseText'));
    if (items) imSetItems(items);
  }
  function imSetItems(items) {
    IM.items = items.map((it) => ({
      ...it, sel: !!it.resolved && it.quantity > 0 && it.purchase_price > 0,
      ticker: it.ticker || '', qty: it.quantity || '', price: it.purchase_price || '',
    }));
    if (!IM.items.length) { $('imReview').classList.add('hidden'); imMsg('보유 종목을 찾지 못했습니다. 종목명 · 수량 · 평단가가 보이는지 확인해 주세요.', 'err'); return; }
    const miss = IM.items.filter((x) => !x.resolved).length;
    imMsg(`${IM.items.length}개 종목을 찾았습니다.` + (miss ? ` 확인이 필요한 ${miss}개는 티커를 입력해 주세요.` : ' 값을 확인한 뒤 반영해 주세요.'), 'ok');
    $('imReview').classList.remove('hidden');
    imRender();
  }
  const imMode = () => (document.querySelector('input[name="imDup"]:checked') || {}).value || 'overwrite';
  const imValid = (x) => IM_TICKER.test(x.ticker) && +x.qty > 0 && +x.price > 0;
  function imBadge(x) {
    if (!x.resolved && !IM_TICKER.test(x.ticker)) return ['miss', '종목 미확인'];
    if (!x.existing) return ['new', '신규 추가'];
    return imMode() === 'sum' ? ['sum', '합산 예정'] : ['upd', '갱신 예정'];
  }
  function imPreview(x) {
    const dup = x.ticker && IM.items.filter((y) => y.sel && y.ticker === x.ticker).length > 1
      ? ' <span class="im-warn">· 같은 종목 여러 줄은 합쳐서 반영</span>' : '';
    return imPreview1(x) + dup;
  }
  function imPreview1(x) {
    const q = +x.qty, p = +x.price, cur = x.currency;
    if (!(q > 0) || !(p > 0)) return '<span class="im-warn">수량 · 평단가를 입력해 주세요</span>';
    const e = x.existing;
    if (!e) return `${imQty(q)} · 평단 ${imFmt(p, cur)}`;
    if (imMode() === 'sum') {
      const tq = e.quantity + q, ap = (e.quantity * e.purchase_price + q * p) / tq;
      return `${imQty(e.quantity)} + ${imQty(q)} = <b>${imQty(tq)}</b> · 가중평균 ${imFmt(ap, cur)}`;
    }
    return `${imQty(e.quantity)} → <b>${imQty(q)}</b> · 평단 ${imFmt(e.purchase_price, cur)} → ${imFmt(p, cur)}`;
  }
  function imRow(x, i) {
    const [bk, bt] = imBadge(x);
    const tk = x.resolved
      ? `<span class="im-tk">${esc(x.ticker)}</span>`
      : `<input class="im-tk-in" data-k="ticker" data-i="${i}" value="${esc(x.ticker)}" placeholder="티커 입력 (예: 005930.KS)" maxlength="20" autocapitalize="characters" aria-label="${esc(x.raw_name || x.name)} 티커" />`;
    const toss = x.existing && x.existing.source === 'toss' ? '<div class="im-note-s">토스 연동 종목 — 다음 토스 동기화 때 토스 잔고로 다시 바뀝니다</div>' : '';
    return `<div class="im-item${x.sel ? '' : ' off'}" data-i="${i}">
      <div class="im-item-h">
        <input type="checkbox" class="im-sel" data-i="${i}" ${x.sel ? 'checked' : ''} aria-label="${esc(x.name)} 선택" />
        <div class="im-nm"><b title="${esc(x.raw_name || x.name)}">${esc(x.name || x.raw_name)}</b>${tk}</div>
        <span class="im-bdg im-bdg-${bk}">${bt}</span>
      </div>
      <div class="im-item-f">
        <label>수량<input class="im-num" data-k="qty" data-i="${i}" type="number" min="0" step="any" inputmode="decimal" value="${esc(x.qty)}" /></label>
        <label>평단가 (${curSym(x.currency)})${x.price_estimated ? '<span class="im-est" data-est="' + i + '" title="평가금액과 손익에서 계산된 평단가입니다. 필요시 수정하세요">역산됨</span>' : ''}<input class="im-num" data-k="price" data-i="${i}" type="number" min="0" step="any" inputmode="decimal" value="${esc(x.price)}" /></label>
      </div>
      <div class="im-pv" data-pv="${i}">${imPreview(x)}</div>${toss}
    </div>`;
  }
  function imRender() {
    $('imList').innerHTML = IM.items.map(imRow).join('');
    imCount();
  }
  function imRefreshRow(i) {
    const x = IM.items[i], row = $('imList').querySelector(`.im-item[data-i="${i}"]`);
    if (!row) return;
    const [bk, bt] = imBadge(x), b = row.querySelector('.im-bdg');
    b.className = 'im-bdg im-bdg-' + bk; b.textContent = bt;
    row.querySelector('.im-pv').innerHTML = imPreview(x);
    row.classList.toggle('off', !x.sel);
  }
  function imCount() {
    const n = IM.items.filter((x) => x.sel && imValid(x)).length;
    const all = IM.items.filter((x) => x.sel).length;
    $('imApply').textContent = `선택한 ${n}개 종목 반영하기`;
    $('imApply').disabled = n === 0;
    $('imCount').textContent = all > n ? `값 확인 필요 ${all - n}개` : '';
    $('imAll').checked = IM.items.length > 0 && IM.items.every((x) => x.sel);
  }
  function paintDup() {
    document.querySelectorAll('.im-dup-c').forEach((c) => c.classList.toggle('on', c.querySelector('input').checked));
  }
  async function imApply() {
    const rows = IM.items.filter((x) => x.sel && imValid(x))
      .map((x) => ({ ticker: x.ticker, name: x.name || x.raw_name, quantity: +x.qty, purchase_price: +x.price, currency: x.currency }));
    if (!rows.length) return;
    const btn = $('imApply'), orig = btn.textContent;
    btn.disabled = true; btn.textContent = '반영하는 중...';
    try {
      const r = await fetch('/api/portfolio/bulk-import', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ duplicate_mode: imMode(), items: rows }) });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) { imMsg(d.error || '반영에 실패했습니다.', 'err'); btn.disabled = false; btn.textContent = orig; return; }
      closeImport();
      await loadPortfolio();
      toast(`신규 ${d.added}개 · 갱신 ${d.updated}개 종목을 반영했습니다.`);
    } catch (e) {
      imMsg('네트워크 오류로 반영하지 못했습니다.', 'err'); btn.disabled = false; btn.textContent = orig;
    }
  }
  function bindImport() {
    $('paImport').addEventListener('click', openImport);
    $('imClose').addEventListener('click', () => closeImport());
    $('importModal').addEventListener('click', closeImport);
    const tabs = [...document.querySelectorAll('#imTabs .im-tab')];
    tabs.forEach((b) => {
      b.addEventListener('click', () => setImTab(b.dataset.im));
      b.addEventListener('keydown', (e) => {
        if (e.key !== 'ArrowRight' && e.key !== 'ArrowLeft') return;
        e.preventDefault();
        const vis = tabs.filter((t) => !t.classList.contains('hidden'));
        const n = vis[(vis.indexOf(b) + (e.key === 'ArrowRight' ? 1 : vis.length - 1)) % vis.length];
        setImTab(n.dataset.im); n.focus();
      });
    });
    const drop = $('imDrop');
    $('imFile').addEventListener('change', (e) => imLoad(e.target.files && e.target.files[0]));
    drop.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); $('imFile').click(); } });
    ['dragenter', 'dragover'].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.add('drag'); }));
    ['dragleave', 'drop'].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.remove('drag'); }));
    drop.addEventListener('drop', (e) => imLoad(e.dataTransfer.files && e.dataTransfer.files[0]));
    document.addEventListener('paste', (e) => {
      if ($('importModal').classList.contains('hidden') || IM.tab !== 'image') return;
      const f = [...((e.clipboardData && e.clipboardData.items) || [])].find((it) => it.kind === 'file' && /^image\//.test(it.type));
      if (f) { e.preventDefault(); imLoad(f.getAsFile()); }
    });
    $('imMaskOn').addEventListener('change', imDraw);
    $('imMaskPct').addEventListener('input', imDraw);
    $('imReset').addEventListener('click', () => { IM.img = null; $('imFile').value = ''; $('imPrev').classList.add('hidden'); $('imDrop').classList.remove('hidden'); });
    $('imExtract').addEventListener('click', imExtract);
    $('imParseText').addEventListener('click', imParseText);
    $('imApply').addEventListener('click', imApply);
    $('imToss').addEventListener('click', async (e) => { if (await importToss(e.currentTarget)) closeImport(); });
    document.querySelectorAll('input[name="imDup"]').forEach((r) => r.addEventListener('change', () => {
      paintDup(); IM.items.forEach((_, i) => imRefreshRow(i));
    }));
    $('imAll').addEventListener('change', (e) => { IM.items.forEach((x) => { x.sel = e.target.checked; }); imRender(); });
    const list = $('imList');
    list.addEventListener('change', (e) => {
      const t = e.target;
      if (!t.classList.contains('im-sel')) return;
      IM.items[+t.dataset.i].sel = t.checked; IM.items.forEach((_, j) => imRefreshRow(j)); imCount();
    });
    list.addEventListener('input', (e) => {
      const t = e.target, i = +t.dataset.i, k = t.dataset.k;
      if (!k || isNaN(i)) return;
      const x = IM.items[i];
      if (k === 'ticker') {
        const v = t.value.toUpperCase().replace(/\s+/g, '');
        if (v !== t.value) t.value = v;
        x.ticker = v; x.existing = null;
        x.currency = tickerCur(v, x.currency);
        if (IM_TICKER.test(v) && x.qty > 0 && x.price > 0) { x.sel = true; const cb = list.querySelector(`.im-sel[data-i="${i}"]`); if (cb) cb.checked = true; }
      } else {
        x[k] = t.value;
        if (k === 'price' && x.price_estimated) {                // 직접 고치면 '역산됨' 표시를 뗀다
          x.price_estimated = false;
          const b = list.querySelector(`.im-est[data-est="${i}"]`); if (b) b.remove();
        }
      }
      if (k === 'ticker') IM.items.forEach((_, j) => imRefreshRow(j)); else imRefreshRow(i);
      imCount();
    });
  }


  // ── 숫자 입력 (종목 추가 · 수정 모달 공용): 원화 매입가 100원 · 달러 1달러 · 수량 1주 단위 ──
  const curOf = (kind) => ($(kind === 'add' ? 'addCurrency' : 'editCurrency').value || 'USD');
  function step(kind, id, dir) {
    const input = $(id);
    if (!input) return;
    const isKRW = curOf(kind) === 'KRW';
    const isPrice = /Price$/.test(id);
    let next = (parseFloat(input.value) || 0) + dir * (isPrice && isKRW ? 100 : 1);
    if (next < 0) next = 0;
    next = (isPrice && !isKRW) ? Math.round(next * 100) / 100 : Math.round(next);
    input.value = next;
  }
  function bindNum(kind, priceId, qtyId) {
    const p = $(priceId), q = $(qtyId);
    if (p) {
      p.addEventListener('input', (e) => {
        let v = e.target.value.replace(/^-+/, '');
        if (curOf(kind) === 'KRW') v = v.replace(/[.,].*$/, '');
        if (v !== e.target.value) e.target.value = v;
      });
    }
    if (q) {
      q.addEventListener('input', (e) => {
        const v = e.target.value.replace(/^-+/, '').replace(/[.,].*$/, '');
        if (v !== e.target.value) e.target.value = v;
      });
    }
    [p, q].forEach((el) => el && el.addEventListener('keydown', (e) => {
      if (e.key === 'ArrowUp') { e.preventDefault(); step(kind, el.id, 1); }
      if (e.key === 'ArrowDown') { e.preventDefault(); step(kind, el.id, -1); }
    }));
  }

  // ── 종목 추가 모달 + 자동완성 ──
  const currencyFromTicker = (t) => (/\.(KS|KQ)$/i.test(t) ? 'KRW' : /\.T$/i.test(t) ? 'JPY' : /\.HK$/i.test(t) ? 'HKD' : 'USD');
  const ac = { items: [], idx: -1, timer: null };
  function openAdd() {
    $('addTicker').value = ''; $('addName').value = ''; $('addCurrency').value = 'USD';
    $('addCurrencyLabel').textContent = '(USD)';
    $('addTickerInput').value = ''; $('addTickerBadge').textContent = '';
    $('addPrice').value = ''; $('addQty').value = '';
    hideAC();
    $('addModal').classList.remove('hidden');
    setTimeout(() => $('addTickerInput').focus(), 50);
  }
  function closeAdd(e) {
    if (!e || e.target === $('addModal')) { $('addModal').classList.add('hidden'); hideAC(); }
  }
  function hideAC() {
    const l = $('addAcList');
    if (l) l.classList.add('hidden');
    ac.items = []; ac.idx = -1;
  }
  async function fetchAC(q) {
    try {
      const r = await fetch(`/api/search?q=${encodeURIComponent(q)}`);
      ac.items = await r.json(); ac.idx = -1;
      renderAC();
    } catch (e) { hideAC(); }
  }
  function renderAC() {
    const l = $('addAcList');
    if (!l || !Array.isArray(ac.items) || !ac.items.length) { hideAC(); return; }
    l.innerHTML = ac.items.map((it, i) => `
      <div class="autocomplete-item" data-i="${i}">
        ${window.renderStockLogo ? renderStockLogo(it.symbol, it.name, 'xs') : ''}
        <span class="ac-symbol">${esc(it.symbol)}</span>
        <span class="ac-name">${esc(it.name)}</span>
        <span class="ac-exchange">${esc(it.exchange)}</span>
        ${it.type === 'ETF' ? '<span class="ac-type">ETF</span>' : ''}
      </div>`).join('');
    l.querySelectorAll('.autocomplete-item').forEach((el) => el.addEventListener('mousedown', (e) => { e.preventDefault(); selectAC(ac.items[+el.dataset.i]); }));
    l.classList.remove('hidden');
  }
  function selectAC(it) {
    if (!it) return;
    const cur = currencyFromTicker(it.symbol);
    $('addTicker').value = it.symbol; $('addName').value = it.name; $('addCurrency').value = cur;
    $('addTickerInput').value = `${it.name} (${it.symbol})`;
    $('addCurrencyLabel').textContent = `(${cur})`;
    $('addTickerBadge').textContent = `✅ ${it.symbol} · ${{ KRW: '원화(KRW)', JPY: '엔화(JPY)', HKD: '홍콩달러(HKD)' }[cur] || '달러(USD)'}`;
    hideAC();
    $('addPrice').focus();
  }
  function bindAC() {
    const inp = $('addTickerInput');
    inp.addEventListener('input', () => {
      clearTimeout(ac.timer);
      $('addTicker').value = '';                             // 다시 입력하면 이전 선택은 무효
      const q = inp.value.trim();
      if (!q) { hideAC(); return; }
      ac.timer = setTimeout(() => fetchAC(q), 280);
    });
    inp.addEventListener('keydown', (e) => {
      const l = $('addAcList');
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        e.preventDefault();
        ac.idx = Math.max(-1, Math.min(ac.items.length - 1, ac.idx + (e.key === 'ArrowDown' ? 1 : -1)));
        l.querySelectorAll('.autocomplete-item').forEach((el, i) => el.classList.toggle('active', i === ac.idx));
      }
      if (e.key === 'Escape') hideAC();
      if (e.key === 'Enter') { e.preventDefault(); if (ac.idx >= 0) selectAC(ac.items[ac.idx]); }
    });
    document.addEventListener('click', (e) => { if (!e.target.closest('#addTickerField')) hideAC(); });
  }
  async function submitAdd() {
    const ticker = $('addTicker').value;
    const name = $('addName').value || ticker;
    const currency = $('addCurrency').value || 'USD';
    let price = parseFloat($('addPrice').value);
    let qty = parseFloat($('addQty').value);
    if (!ticker) { alert('종목을 검색해서 선택해주세요'); return; }
    if (!price || !qty) { alert('매입가와 수량을 입력해주세요'); return; }
    if (price <= 0 || qty <= 0) { alert('매입가와 수량은 0보다 커야 합니다'); return; }
    if (currency === 'KRW') price = Math.round(price);
    qty = Math.floor(qty);
    try {
      const r = await fetch('/api/portfolio', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ticker, name, quantity: qty, purchase_price: price, currency }),
      });
      const d = await r.json();
      if (!r.ok) { alert(d.error || '추가 실패'); return; }
    } catch (e) { alert('네트워크 오류로 추가하지 못했습니다.'); return; }
    closeAdd();
    loadPortfolio();
  }

  // ── 포지션 수정 모달 ──
  function openEdit(h) {
    $('editHoldingId').value = h.id;
    $('editCurrency').value = h.currency || 'USD';
    $('editPrice').value = h.purchase_price;
    $('editQty').value = h.quantity;
    $('editCurrencyLabel').textContent = `(${h.currency || 'USD'})`;
    $('editModalDesc').textContent = `${h.name || h.ticker} (${h.ticker}) 의 매입가·수량을 수정합니다`;
    $('editModal').classList.remove('hidden');
    setTimeout(() => $('editPrice').focus(), 50);
  }
  function closeEdit(e) {
    if (!e || e.target === $('editModal')) $('editModal').classList.add('hidden');
  }
  async function submitEdit() {
    const hid = parseInt($('editHoldingId').value, 10);
    const currency = $('editCurrency').value || 'USD';
    let price = parseFloat($('editPrice').value);
    let qty = parseFloat($('editQty').value);
    if (!hid) { alert('종목 정보를 찾을 수 없습니다'); return; }
    if (!price || !qty) { alert('매입가와 수량을 입력해주세요'); return; }
    if (price <= 0 || qty <= 0) { alert('매입가와 수량은 0보다 커야 합니다'); return; }
    if (currency === 'KRW') price = Math.round(price);
    qty = Math.floor(qty);
    try {
      const r = await fetch(`/api/portfolio/${hid}`, {
        method: 'PUT', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ quantity: qty, purchase_price: price }),
      });
      const d = await r.json();
      if (!r.ok) { alert(d.error || '수정 실패'); return; }
    } catch (e) { alert('네트워크 오류: ' + (e.message || e)); return; }
    closeEdit();
    loadPortfolio();
  }

  // 템플릿 onclick 에서 쓰는 이름
  window.PA = { step, submitAdd, submitEdit, setTab };
  window.closeAddModal = closeAdd;
  window.closeEditModal = closeEdit;
  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape') return;
    if (!$('addModal').classList.contains('hidden')) closeAdd();
    if (!$('editModal').classList.contains('hidden')) closeEdit();
    if (!$('importModal').classList.contains('hidden')) closeImport();
  });

  // ── 시작 ──
  async function initMe() {
    try {
      const r = await fetch('/api/me');
      const d = await r.json();
      S.me = d && d.user;
    } catch (e) { S.me = null; }
    if (S.me && window.SAProfile && $('authArea')) $('authArea').innerHTML = SAProfile.html(S.me);
    $('imTabToss').classList.toggle('hidden', !(S.me && S.me.can_import_toss === true));
  }

  function init() {
    if (!$('paTabs')) return;                                // 비로그인 화면
    initTabs();
    const seg = [...document.querySelectorAll('#paSeg .pa-seg-b')];
    seg.forEach((b, i) => {
      b.addEventListener('click', () => setSub(b.dataset.sub));
      b.addEventListener('keydown', (e) => {
        if (e.key !== 'ArrowRight' && e.key !== 'ArrowLeft') return;
        e.preventDefault();
        setSub(seg[(i + 1) % seg.length].dataset.sub, true);
      });
    });
    const sel = $('paSort');
    sel.value = S.sort;
    sel.addEventListener('change', () => { S.sort = sel.value; store.set('sa_pf_sort', S.sort); renderHoldings(); });
    $('paMask').addEventListener('click', toggleMask);
    $('paHold').addEventListener('click', onHoldClick);
    $('paHold').addEventListener('keydown', (e) => {
      const row = e.target.closest('.pa-row');
      if (row && e.target === row && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); location.href = '/stock/' + encodeURIComponent(row.dataset.t); }
    });
    $('paAdd').addEventListener('click', openAdd);
    bindImport();
    bindAC();
    bindNum('add', 'addPrice', 'addQty');
    bindNum('edit', 'editPrice', 'editQty');
    paintMask();
    setTab(new URLSearchParams(location.search).get('tab') || 'portfolio', { push: false });
    initMe();
    loadPortfolio();
    loadCounts();
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
