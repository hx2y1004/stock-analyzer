/* /ai-bots '실험실' 탭의 새 화면 (4-1). 자료는 /api/bots/lab(전체) · /api/bots/lab/<봇>(상세), 모양은 style.css 의 .ab-* 부품 */
(function () {
  'use strict';
  const $ = (s, el = document) => el.querySelector(s);
  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const num = (v) => Number(v).toLocaleString('ko-KR');
  const pct = (v, unit = '%') => v == null ? '—' : `${v > 0 ? '+' : ''}${Number(v).toFixed(2)}${unit}`;
  const cls = (v) => v == null ? '' : v > 0 ? 'up' : v < 0 ? 'down' : 'flat';
  const won = (n) => n == null ? '—' : `${num(Math.round(n))}원`;
  const gain = (n) => `${n > 0 ? '+' : ''}${won(n)}`;
  const eok = (n) => n == null ? '—' : Math.abs(n) >= 1e8 ? `${(n / 1e8).toFixed(2)}억원` : `${num(Math.round(n / 1e4))}만원`;
  const px = (v, cur) => v == null ? '—' : cur === 'KRW' ? won(v) : `$${Number(v).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
  const md = (d) => d ? `${+d.slice(5, 7)}/${+d.slice(8, 10)}` : '—';
  const ymd = (d) => d ? d.replace(/-/g, '.') : '—';
  const get = async (u) => { const r = await fetch(u); if (!r.ok) throw new Error(r.status); return r.json(); };

  let OV = null, CUR = null, DAYS = 0, TAB = 'orders', chart = null, lines = [];

  // ── 봇 카드 ───────────────────────────────────────────────────────────
  function cardHtml(b) {
    const cells = [['지수 대비', pct(b.vs, '%p'), cls(b.vs)], ['MDD', pct(b.mdd), b.mdd < 0 ? 'down' : ''], ['보유', `${b.holds}종목`, ''], ['매매', `${num(b.trades)}회`, '']];
    return `<button type="button" class="card ab-card" data-key="${esc(b.id)}" style="--bot:${esc(b.color)}" aria-pressed="false" aria-label="${esc(b.name)} 상세 보기">
      <div class="ab-card-top"><span class="ab-card-name"><span class="ab-swatch" aria-hidden="true"></span>${esc(b.name)}</span>
        ${b.badge ? `<span class="ab-card-bdgs"><span class="ab-lsb ab-lsb-${b.badge === '경고' ? 'warn' : 'wait'}">${esc(b.badge)}</span></span>` : ''}</div>
      <div class="ab-card-mid"><span class="ab-card-ret ${cls(b.ret)}">${pct(b.ret)}</span><span class="ab-card-eq">${eok(b.eq)}</span></div>
      <div class="ab-sbs">${cells.map(([k, v, c]) => `<div class="ab-sb"${k === '지수 대비' ? ` title="${esc(b.index.name)}"` : ''}><span>${k}</span><b class="${c}">${v}</b></div>`).join('')}</div>
      <div class="ab-chips">${b.chips.map((c) => `<span class="ab-chip">${esc(c)}</span>`).join('')}</div>
      <div class="ab-card-mini"><span class="ab-mini-in">${cells.map(([k, v, c]) => `<span>${k} <b class="${c}">${v}</b></span>`).join('')}</span></div></button>`;
  }
  function renderCards() {
    const group = (t, name) => { const L = OV.bots.filter((b) => b.track === t); return `<section class="lab-track"><h2>${name}</h2><div class="ab-cards" style="--n:${L.length}">${L.map(cardHtml).join('')}</div></section>`; };
    $('#labCards').innerHTML = `<div class="lab-grid">${group('core', '코어 규칙')}${group('intraday', '장중 실험')}</div>`;
    $('#labCards').querySelectorAll('.ab-card').forEach((c) => c.addEventListener('click', () => select(c.dataset.key, window.innerWidth < 1100)));
    const first = OV.bots.map((b) => b.start).filter(Boolean).sort()[0];
    $('#labState').innerHTML = OV.preview ? '<span class="ab-freeze">미리 보기</span>' : first ? `${esc(ymd(first))} 시작` : '';
  }

  // ── 누적 수익률 차트: 봇 다섯 + 고른 봇의 기준 지수(점선) ─────────────────
  // 고른 기간의 첫날을 0% 로 다시 맞춘다 (기간이 시작일보다 앞서면 받은 값 그대로)
  function cut(data, days, today) {
    if (!days || !data.length) return data;
    const d = new Date(`${today}T00:00:00Z`);
    d.setUTCDate(d.getUTCDate() - days);
    const from = d.toISOString().slice(0, 10), old = data.filter((p) => p[0] <= from).pop();
    const base = 1 + (old ? old[1] : 0) / 100, out = data.filter((p) => p[0] > from).map((p) => [p[0], ((1 + p[1] / 100) / base - 1) * 100]);
    return old ? [[from, 0], ...out] : out;
  }
  const dayStr = (t) => typeof t === 'string' ? t : t && t.year ? `${t.year}-${String(t.month).padStart(2, '0')}-${String(t.day).padStart(2, '0')}` : '';
  function renderChart() {
    const wrap = $('#abChart');
    if (!window.LightweightCharts) return;
    if (!chart) {
      chart = LightweightCharts.createChart(wrap, {
        autoSize: true,
        layout: { background: { color: 'transparent' }, textColor: '#8b949e', fontFamily: 'inherit' },
        grid: { vertLines: { visible: false }, horzLines: { color: 'rgba(240,246,252,0.06)' } },
        rightPriceScale: { borderVisible: false, entireTextOnly: true, scaleMargins: { top: 0.1, bottom: 0.14 } },
        timeScale: { borderVisible: false, tickMarkFormatter: (t) => md(dayStr(t)) },
        crosshair: { mode: 0 }, handleScroll: false, handleScale: false,
        ...(LightweightCharts.TrackingModeExitMode ? { trackingMode: { exitMode: LightweightCharts.TrackingModeExitMode.OnTouchEnd } } : {}),
        localization: { locale: 'ko-KR', timeFormatter: dayStr, priceFormatter: (v) => (v == null || !isFinite(v)) ? '' : pct(Math.abs(v) < 0.005 ? 0 : v) },
      });
      chart.subscribeCrosshairMove(paintLegend);
      let w0 = 0;                                  // 폭이 바뀌거나 숨어 있던 탭이 보이면 전체 기간을 다시 펼침
      new ResizeObserver(() => { const w = wrap.clientWidth; if (w !== w0) { w0 = w; if (w) requestAnimationFrame(() => chart.timeScale().fitContent()); } }).observe(wrap);
    }
    lines.forEach((l) => chart.removeSeries(l.s));
    const sel = OV.bots.find((b) => b.id === CUR);
    const list = OV.bots.map((b) => ({ name: b.name, color: b.color, data: b.data, w: b === sel ? 3 : 2 }));
    if (sel) list.push({ name: sel.index.name, color: '#9085e9', data: sel.index.data, w: 2, dash: true });
    const small = window.innerWidth < 768;
    lines = list.map((m) => {
      const s = chart.addLineSeries({ color: m.color, lineWidth: m.w, lineStyle: m.dash ? 2 : 0, priceLineVisible: false, lastValueVisible: !small, pointMarkersVisible: m.data.length <= 2 });
      const data = cut(m.data, DAYS, OV.today).map(([time, value]) => ({ time, value }));
      s.setData(data);
      return { s, m, last: data.length ? data[data.length - 1].value : null };
    });
    chart.timeScale().fitContent();
    paintLegend(null);
  }
  function paintLegend(p) {
    $('#labLegend').innerHTML = lines.map(({ s, m, last }) => {
      const at = p && p.seriesData && p.seriesData.get(s);
      return `<span class="ab-leg"><i style="--c:${esc(m.color)}"${m.dash ? ' class="dash"' : ''}></i>${esc(m.name)} <b>${pct(at ? at.value : last)}</b></span>`;
    }).join('');
  }

  // ── 봇 상세 ───────────────────────────────────────────────────────────
  const logo = (t, n) => window.renderStockLogo ? renderStockLogo(t, n, 'sm') : '';
  const link = (x) => `<a href="/stock/${encodeURIComponent(x.ticker)}" title="${esc(x.name)}">${esc(x.name)}</a>`;
  const idCell = (x, sub = '') => `<div class="lg-id">${logo(x.ticker, x.name)}<div class="lg-id-text">${link(x)}<span class="ab-tk">${esc(x.ticker)}${x.part ? ` · ${esc(x.part)}` : ''}${sub}</span></div></div>`;
  const side = (s) => `<span class="ab-side ab-side-${s}">${s === 'sell' ? '매도' : '매수'}</span>`;
  const mark = (r) => (r.cond ? ' <span class="ab-lsb ab-lsb-warn">조건부</span>' : '') + (r.done ? ' <span class="ab-lsb ab-lsb-wait">체결</span>' : '');
  const mrow = (x, tail, right, meta, act = '') => `<div class="ab-mrow"><div class="ab-mr1">${logo(x.ticker, x.name)}<div class="ab-mr-name">${link(x)}<span class="ab-mr-tail">${tail}</span></div><div class="ab-mr-val">${right}</div></div>
    <div class="ab-mr2"><div class="ab-mr-meta">${meta}</div>${act ? `<div class="ab-mr-act">${act}</div>` : ''}</div></div>`;
  const table = (head, rows, mhead, items) => `<div class="ab-scroll"><table class="ab-table ab-compact"><thead><tr>${head.map(([t, n]) => `<th${n ? ' class="num"' : ''}>${t}</th>`).join('')}</tr></thead><tbody>${rows}</tbody></table></div>
    <div class="ab-mtbl-hd" aria-hidden="true"><span>${mhead[0]}</span><span>${mhead[1]}</span></div><div class="ab-mlist">${items}</div>`;
  const empty = (t) => `<p class="ab-empty">${esc(t)}</p>`;

  const ordersHtml = (d) => d.orders.map((o) => {
    const title = [o.part, o.day ? `${md(o.day)} ${o.when}` : ''].filter(Boolean).join(' · ');
    const body = o.rows.length ? table([['구분'], ['종목'], ['주수', 1], ['예상 금액', 1], ['까닭']],
      o.rows.map((r) => `<tr><td>${side(r.side)}${mark(r)}</td><td>${idCell(r)}</td><td class="num">${num(r.shares)}주</td><td class="num">${won(r.amount)}</td><td>${esc(r.why)}</td></tr>`).join(''),
      ['종목 · 구분', '예상 금액'], o.rows.map((r) => mrow(r, side(r.side), `<b>${won(r.amount)}</b>`, `${num(r.shares)}주 · ${esc(r.why)}`, mark(r))).join('')) : '';
    return `<section class="lab-group">${title ? `<h3>${esc(title)}</h3>` : ''}${body}${o.note ? empty(o.note) : ''}</section>`;
  }).join('');

  const follow = (x, name, sm) => `<a class="ab-follow${sm ? ' ab-follow-sm' : ''}" href="/trading?${new URLSearchParams({ buy: x.ticker, memo: `[${name}]` })}" aria-label="${esc(x.name)} 따라 사기 (모의 매수)">따라사기</a>`;
  const holdHtml = (d) => d.positions.length ? table([['종목'], ['평가금', 1], ['매수가', 1], ['현재가', 1], ['수익률', 1], ['산 날', 1], ['다음 점검 · 매도', 1], ['']],
    d.positions.map((p) => `<tr><td>${idCell(p, ` · ${num(p.shares)}주`)}</td><td class="num">${won(p.value)}</td><td class="num">${px(p.avg, p.currency)}</td><td class="num">${px(p.price, p.currency)}</td>
      <td class="num ab-pnlcell"><b class="${cls(p.ret)}">${pct(p.ret)}</b></td><td class="num">${md(p.since)}</td><td class="num">${esc(p.plan)}</td><td>${follow(p, d.name)}</td></tr>`).join(''),
    ['종목 · 매수가 → 현재가', '평가금 · 수익률'], d.positions.map((p) => mrow(p, `${num(p.shares)}주`, `<b>${won(p.value)}</b>`,
      `<span class="ab-nw">${px(p.avg, p.currency)} → ${px(p.price, p.currency)}</span> <span class="ab-nw">· ${md(p.since)} 매수</span> <span class="ab-nw">· ${esc(p.plan)}</span>${p.part ? ` <span class="ab-nw">· ${esc(p.part)}</span>` : ''}`,
      `<b class="${cls(p.ret)}">${pct(p.ret)}</b>`)).join('')) : empty('보유 종목 없음');

  const tradesHtml = (d) => d.trades.length ? table([['날짜'], ['구분'], ['종목'], ['주수', 1], ['체결가', 1], ['손익률', 1], ['까닭']],
    d.trades.map((t) => `<tr><td>${esc(ymd(t.day))}</td><td>${side(t.side)}</td><td>${idCell(t)}</td><td class="num">${num(t.shares)}주</td><td class="num">${px(t.price, t.currency)}</td>
      <td class="num ab-pnlcell">${t.side === 'sell' ? `<b class="${cls(t.ret)}">${pct(t.ret)}</b>` : '—'}</td><td>${esc(t.why)}</td></tr>`).join(''),
    ['종목 · 구분', '손익률'], d.trades.map((t) => mrow(t, side(t.side), t.side === 'sell' ? `<b class="${cls(t.ret)}">${pct(t.ret)}</b>` : '—',
      `${md(t.day)} · <span class="ab-nw">${px(t.price, t.currency)} · ${num(t.shares)}주</span> <span class="ab-nw">· ${esc(t.why)}</span>`)).join('')) : empty('아직 매매 없음');

  const rulesHtml = (d) => `<div class="ab-rules lab-rules">${d.rules.map(([k, v]) => `<div><span>${esc(k)}</span>${esc(v)}</div>`).join('')}</div>`;

  function mixHtml(parts) {
    const sum = parts.reduce((s, p) => s + Math.abs(p.pct), 0);
    return parts.length ? `<div class="ar-mix lab-mix" aria-label="몫마다 보탠 수익률">${sum ? `<div class="ar-mix-bar">${parts.map((p) => `<span class="ar-mix-seg" style="width:${(Math.abs(p.pct) / sum * 100).toFixed(1)}%;background:var(--${p.pct < 0 ? 'down' : 'up'})"></span>`).join('')}</div>` : ''}
      <div class="ar-mix-legend">${parts.map((p) => `<span class="ar-mix-key">${esc(p.name)} <b class="${cls(p.pct)}">${pct(p.pct, '%p')}</b></span>`).join('')}</div></div>` : '';
  }
  const LIMIT = 5;                                 // 휴대폰 목록은 다섯 줄까지만 펼쳐 둠
  function foldList(list) {
    const n = list.children.length;
    if (n <= LIMIT) return;
    list.classList.add('m-cut');
    const btn = document.createElement('button');
    btn.type = 'button'; btn.className = 'ab-mmore';
    const paint = () => { const o = list.classList.contains('m-all'); btn.textContent = o ? '접기 ▴' : `더보기 (${n - LIMIT}건 남음) ▾`; btn.setAttribute('aria-expanded', String(o)); };
    btn.addEventListener('click', () => { list.classList.toggle('m-all'); paint(); });
    list.after(btn); paint();
  }
  const markSel = (id) => document.querySelectorAll('.ab-card, .ab-chipbtn').forEach((c) => { const on = c.dataset.key === id; c.classList.toggle(c.classList.contains('ab-card') ? 'selected' : 'active', on); c.setAttribute('aria-pressed', String(on)); });
  const TABS = [['orders', '다음 장 주문'], ['hold', '보유'], ['trades', '매매 이력'], ['rules', '전략 규칙']];

  function detailHtml(d) {
    const count = { hold: d.positions.length, trades: d.trades_total }, body = { orders: ordersHtml, hold: holdHtml, trades: tradesHtml, rules: rulesHtml };
    const box = (k, v, c = '') => `<span class="ab-sb2"><span>${k}</span><b class="${c}">${v}</b></span>`;
    return `<div class="ab-det-head"><div class="ab-botchips" role="group" aria-label="봇 선택">${(OV ? OV.bots : []).map((b) => `<button type="button" class="ab-chipbtn" data-key="${esc(b.id)}" style="--bot:${esc(b.color)}"><i aria-hidden="true"></i>${esc(b.name.replace(' 매매', ''))}</button>`).join('')}</div></div>
      <div class="ab-det-title"><h2 class="card-title">${esc(d.name)}</h2></div>
      <div class="ab-kline"><div class="ab-sumbar">${box('총 자산', won(d.eq))}${box('누적 손익', gain(d.gain), cls(d.gain))}${box('보유', won(d.hold))}${box('현금', won(d.cash))}</div></div>
      <div class="ab-ustrip-wrap"><div class="ab-ustrip"><div class="ab-us-slots">${d.markets.map((m) => `<span class="ab-us-chip"><span class="ab-us-chip-l"><i class="ab-us-dot ${m.open ? 'live' : 'off'}" aria-hidden="true"></i>${esc(m.name)} ${m.open ? '장중' : '장 마감'}</span></span>`).join('')}</div>
        ${d.slip ? `<div class="ab-us-meta"><span title="최근 30일 · 체결값과 5분 뒤 값의 평균 차이 (불리한 쪽이 +)">체결 차이 <b class="${cls(d.slip.avg)}">${pct(d.slip.avg)}</b> · ${num(d.slip.n)}건</span></div>` : ''}</div></div>
      ${mixHtml(d.parts)}
      <div class="ab-tabbar"><div class="ab-tabs" role="tablist" aria-label="봇 상세">${TABS.map(([k, n]) => `<button type="button" role="tab" class="ab-tab${k === TAB ? ' active' : ''}" id="labTab-${k}" data-tab="${k}" aria-controls="labPanel-${k}" aria-selected="${k === TAB}" tabindex="${k === TAB ? 0 : -1}">${n}${count[k] != null ? ` <span class="ab-count">${num(count[k])}</span>` : ''}</button>`).join('')}</div></div>
      ${TABS.map(([k]) => `<div role="tabpanel" class="ab-panel" id="labPanel-${k}" aria-labelledby="labTab-${k}"${k === TAB ? '' : ' hidden'}>${body[k](d)}</div>`).join('')}`;
  }
  async function select(id, scroll) {
    CUR = id;
    markSel(id);
    renderChart();
    const el = $('#labDetail'), arena = $('#arenaPane');
    if (history.replaceState && !(arena && !arena.hidden)) history.replaceState(null, '', `#${id}`);
    el.classList.add('is-loading');
    let d = null;
    try { d = await get(`/api/bots/lab/${encodeURIComponent(id)}`); } catch (e) { /* 아래에서 안내 */ }
    if (CUR !== id) return;
    el.classList.remove('is-loading');
    if (!d) { el.innerHTML = empty('불러오지 못했습니다. 새로고침해 주세요.'); return; }
    el.style.setProperty('--bot', d.color);
    el.innerHTML = detailHtml(d);
    markSel(id);
    el.querySelectorAll('.ab-chipbtn').forEach((c) => c.addEventListener('click', () => select(c.dataset.key)));
    el.querySelectorAll('.ab-mlist').forEach(foldList);
    const tabs = [...el.querySelectorAll('.ab-tab')];
    const open = (t, focus) => {
      TAB = t.dataset.tab;
      tabs.forEach((x) => { const on = x === t; x.classList.toggle('active', on); x.setAttribute('aria-selected', String(on)); x.tabIndex = on ? 0 : -1; $(`#labPanel-${x.dataset.tab}`, el).hidden = !on; });
      if (focus) t.focus();
    };
    tabs.forEach((t, i) => {
      t.addEventListener('click', () => open(t));
      t.addEventListener('keydown', (e) => { const n = { ArrowRight: 1, ArrowLeft: tabs.length - 1 }[e.key]; if (n) open(tabs[(i + n) % tabs.length], true); });
    });
    if (window.SAUi) SAUi.slideTabs($('.ab-tabs', el));
    if (scroll) window.scrollTo({ top: Math.max(0, el.getBoundingClientRect().top + window.scrollY - 70), left: 0, behavior: 'smooth' });
  }

  // ── 월별 손익 ─────────────────────────────────────────────────────────
  function monthsHtml(m) {
    const td = (v) => `<td class="num ${cls(v)}">${pct(v)}</td>`;
    return `<table class="ab-table ab-compact"><thead><tr><th>구분</th><th class="num">누적</th>${m.months.map((x) => `<th class="num">${esc(x.replace('-', '.'))}</th>`).join('')}</tr></thead><tbody>${m.rows.map((r) =>
      `<tr><td>${r.color ? `<span class="ab-swatch" style="--bot:${esc(r.color)}" aria-hidden="true"></span>` : ''}${esc(r.name)}</td>${td(r.total)}${m.months.map((x) => td(r.months[x])).join('')}</tr>`).join('')}</tbody></table>`;
  }

  // 실험실을 처음 열 때 한 번만 불러온다 (arena.js setMode → SALab.start)
  let started = false;
  function start() {
    if (started) return;
    started = true;
    get('/api/bots/lab').then((d) => {
      OV = d;
      renderCards();
      $('#labMonths').innerHTML = monthsHtml(d.monthly);
      const h = decodeURIComponent(location.hash.slice(1));
      return select(d.bots.some((b) => b.id === h) ? h : d.bots[0].id, false);
    }).catch(() => { if (!OV) $('#labCards').innerHTML = '<div class="card ab-skel">불러오지 못했습니다. 새로고침해 주세요.</div>'; });
  }
  document.querySelectorAll('#abQuantPane .ab-period').forEach((b) => b.addEventListener('click', () => {
    DAYS = +b.dataset.p;
    document.querySelectorAll('#abQuantPane .ab-period').forEach((x) => { x.classList.toggle('active', x === b); x.setAttribute('aria-pressed', String(x === b)); });
    if (OV) renderChart();
  }));
  window.SALab = { start };
  window.__lab = { cut, cardHtml, detailHtml, monthsHtml };
  const pane = $('#abQuantPane');
  if (pane && !pane.hidden) start();
})();
