/* 실험실 통합 화면 (소유자 전용) — AI 아레나와 같은 배치: 위 = 봇 목록 · 누적 수익률 차트, 아래 = 고른 봇 상세. 권한은 서버가 다시 검사.
   봇마다 아레나 모의 계좌(/api/arena/v1/lab/*) 하나로만 보여 준다. /api/bots/lab 은 규칙 봇의 이름 · 선 색 · 비교 지수.
   글자는 모두 esc() 를 거쳐 넣는다. 실험실 탭이 보이는 동안만 5초마다 목록과 고른 봇을 다시 받고, 숨으면 멈춘다. */
(function () {
  'use strict';
  const API = '/api/arena/v1/lab', BOOK = '/api/bots/lab', POLL_MS = 5000, CURVE_MS = 300000;
  const $ = (s, el = document) => el.querySelector(s);
  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const num = (v) => { if (v == null || v === '' || typeof v === 'boolean') return null; const x = Number(v); return isFinite(x) ? x : null; };
  const sign = (v, unit = '%', d = 2) => { const x = num(v); if (x == null) return '—'; const r = Number(x.toFixed(d)); return `${r > 0 ? '+' : ''}${(r || 0).toFixed(d)}${unit}`; };
  const plain = (v, unit = '%', d = 2) => { const x = num(v); return x == null ? '—' : `${x.toFixed(d)}${unit}`; };
  const tone = (v) => { const x = num(v); return !x ? '' : x > 0 ? 'ar-up' : 'ar-down'; };
  const int = (v) => num(v) == null ? '—' : Math.round(num(v)).toLocaleString('ko-KR');
  const money = (v, kr) => { const x = num(v); return x == null ? '—' : kr ? `${int(x)}원` : `$${x.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`; };
  const gain = (v) => { const x = num(v); return x == null ? '—' : `${x > 0 ? '+' : ''}${int(x)}원`; };

  // 규칙 봇: 시장 표시 · 아레나 계좌
  const MKT = { 'us-lead': 'US', 'kr-small': 'KR', hybrid: 'KR+US', 'us-intraday': 'US', 'kr-intraday': 'KR' };
  const ARENA = { 'us-lead': ['lab-us-lead'], 'kr-small': ['lab-kr-small'], hybrid: ['lab-mix-kr', 'lab-mix-us'], 'us-intraday': ['lab-us-day', 'lab-us-earn'], 'kr-intraday': ['lab-kr-day'] };
  const linked = (ov, b) => (ov.arena || []).filter((a) => (ARENA[b.id] || []).includes(a.key));
  /* 규칙 봇의 아레나 계좌. 하나라도 아직 없으면 [] */
  const acctsOf = (ov, b) => { const L = b.type === 'rule' ? linked(ov, b) : []; return L.every((a) => a.id != null && num(a.equity_krw) != null && num(a.arena_return_pct) != null) ? L : []; };
  const seedOf = (a) => num(a.equity_krw) / (1 + num(a.arena_return_pct) / 100);                 // 시작금
  /* 화면에 쓰는 평가자산 · 수익률. 계좌가 둘이면 합친 값 */
  function totalOf(ov, b) {
    if (b.type === 'nocode') return { eq: b.equity_krw, ret: b.return_pct };
    const L = acctsOf(ov, b);
    if (!L.length) return { eq: null, ret: null };
    const eq = L.reduce((z, a) => z + num(a.equity_krw), 0);
    return { eq, ret: L.length === 1 ? num(L[0].arena_return_pct) : (eq / L.reduce((z, a) => z + seedOf(a), 0) - 1) * 100 };
  }

  const S = { ov: null, filter: 'all', key: null, tab: {}, detail: null, seq: 0, ovSeq: 0, loud: 0, edit: null, busy: false, inFlight: false, poll: null,
    days: 0, hide: new Set(), curves: {}, filling: false, sort: 'mv', pick: {} };       // sort · pick[봇] = 보유 표의 정렬 · 필터

  // ── 목록 ──────────────────────────────────────────────────────────────
  const keyOf = (b) => b.type === 'nocode' ? `n:${b.id}` : `r:${b.id}`;
  const botsOf = (ov, f = 'all') => [...(f === 'nocode' ? [] : ov.rule_bots), ...(f === 'rule' ? [] : ov.nocode_bots)];
  const statusHtml = (on) => on == null ? '' : `<span class="la-pill${on ? ' is-on' : ''}" title="${on ? '커스텀 봇이 새로 사고팝니다' : 'LAB_RUNNER_ENABLED=0 · 새로 사지 않음, 보유 종목 매도는 계속'}">${on ? '가동 중' : '감시 전용'}</span>`;
  const chipsHtml = (ov, f) => [['all', '전체', botsOf(ov).length], ['rule', '정식 규칙', ov.rule_bots.length], ['nocode', '커스텀', ov.nocode_bots.length]]
    .map(([k, n, c]) => `<button type="button" class="ar-chip${k === f ? ' active' : ''}" data-f="${k}" aria-pressed="${k === f}">${n} (${c})</button>`).join('');
  const kind = (b) => b.type === 'nocode' ? '<span class="ar-badge la-kind la-kind-n">커스텀</span>' : '<span class="ar-badge la-kind">규칙</span>';
  const mkt = (b) => `<span class="ar-mkt">${esc(b.type === 'rule' ? MKT[b.id] : [...new Set((b.markets || [b.market]).map((m) => String(m).slice(0, 2)))].reverse().join('+'))}</span>`;
  const badge = (t, live, tip = '') => `<span class="ar-badge ${live ? 'ar-st-approved' : 'ar-st-pending'}"${tip ? ` title="${esc(tip)}"` : ''}>${t}</span>`;
  const stateBadge = (b, runner) => b.type === 'rule' ? (b.preview ? badge('시작 전', 0) : badge('가동 중', 1))
    : !b.is_enabled ? badge('꺼짐', 0, '새로 사지 않음 · 보유 종목 매도는 계속') : runner === false ? badge('감시 전용', 0, '새로 사지 않음 · 보유 종목 매도는 계속') : badge('가동 중', 1);
  const NC = ['#a3e635', '#fb7185', '#c084fc', '#fde047', '#e7e5e4', '#fb923c'];                 // 커스텀 봇 선 색 (규칙 봇은 서버가 준 색)
  const ink = (c) => window.SATheme ? window.SATheme.ink(c) : c;                                    // 라이트 모드에서만 흰 바탕에 보이게 어둡게
  const colorOf = (ov, b) => ink(b.type === 'nocode' ? NC[Math.max(0, ov.nocode_bots.findIndex((x) => x.id === b.id)) % NC.length] : /^#[0-9a-f]{6}$/i.test(b.color) ? b.color : '#8b949e');
  const dot = (c) => `<span class="ar-dot" style="background:${esc(c)}" aria-hidden="true"></span>`;
  function rowHtml(ov, b, sel) {
    const on = keyOf(b) === sel, { eq, ret } = totalOf(ov, b), st = stateBadge(b, ov.runner_enabled);
    return `<tr class="ar-row${on ? ' is-sel' : ''}" data-key="${esc(keyOf(b))}"><td><div class="ar-name"><div class="la-l1">${dot(colorOf(ov, b))}<button type="button" class="la-pick" title="${esc(b.name)}"${on ? ' aria-current="true"' : ''}>${esc(b.name)}</button></div><div class="la-l2">${kind(b)}${mkt(b)}<span class="la-st-n">${st}</span></div></div></td>
      <td class="ar-num ${tone(ret)}">${sign(ret)}</td><td class="ar-num">${wonOf(eq)}</td><td class="ar-num la-st">${st}</td></tr>`;
  }
  function listHtml(ov, f, sel) {
    const L = botsOf(ov, f), bad = (ov.errs || []).map((t) => `<p class="la-foot">${esc(t)}</p>`).join('');
    return L.length ? `<table class="ar-table ar-board-table la-list"><thead><tr><th>봇</th><th class="ar-num">수익률</th><th class="ar-num">평가자산</th><th class="ar-num la-st">상태</th></tr></thead><tbody>${L.map((b) => rowHtml(ov, b, sel)).join('')}</tbody></table>${bad}`
      : bad || '<div class="ar-empty">아직 커스텀 봇이 없습니다.</div>';
  }

  // ── 누적 수익률 비교 ──────────────────────────────────────────────────
  const dayOf = (ts) => new Date((ts + 32400) * 1000).toISOString().slice(0, 10);               // 한국 날짜
  /* 커스텀 봇 기록 → [[날짜, %]]. 07:50 총자산은 전날 장까지의 결과라 전날에 놓아 지수의 날짜와 맞춘다. 0% 출발점은 시작한 날의 전날 */
  function curveOf(series) {
    const m = {}, L = (series || []).filter((p) => p && num(p.t) != null && num(p.cum_return_pct) != null);
    L.forEach((p, i) => { m[dayOf(num(p.t) - (i === L.length - 1 && i ? 0 : i || num(p.cum_return_pct) ? 28800 : 86400))] = num(p.cum_return_pct); });
    return Object.entries(m).sort((a, b) => a[0] < b[0] ? -1 : 1);
  }
  const withNow = (pts, today, v) => pts.length && num(v) != null ? [...pts.filter((p) => p[0] < today), [today, num(v)]] : pts;
  const BENCH = [['SPY', 'S&P 500 (원화)', '#9085e9', 2], ['KODEX200', '코스피 200', '#f472b6', 1]];
  /* 서버 자료는 시작일부터라 0% 로 본 직전 마감이 빠져 있음 → 시작일 전날에 0% 를 붙임 (커스텀 봇과 같은 자리) */
  const from0 = (b, L) => {
    const d0 = b.start && dayOf(Date.parse(`${b.start}T00:00:00Z`) / 1000 - 118800);
    return d0 && L && L.length && d0 < L[0][0] ? [[d0, 0], ...L] : L;
  };
  /* 아레나 계좌의 기록. 둘이면 시작금 비율대로 합침 (한쪽이라도 아직 못 받았으면 빈 선) */
  function acctCurve(L, curves) {
    const P = L.map((a) => (curves[a.id] || {}).pts || []), days = [...new Set(P.flatMap((p) => p.map((x) => x[0])))].sort(), seed = L.map(seedOf), all = seed.reduce((z, v) => z + v, 0);
    if (P.some((p) => !p.length)) return [];
    return days.map((d) => [d, L.length === 1 ? P[0].find((x) => x[0] === d)[1] : +P.reduce((z, p, i) => z + (p.filter((x) => x[0] <= d).pop() || [0, 0])[1] * seed[i] / all, 0).toFixed(4)]);
  }
  const lineData = (ov, b, curves, today) => { const L = acctsOf(ov, b); return L.length ? withNow(acctCurve(L, curves), today, totalOf(ov, b).ret) : b.type === 'rule' ? [] : withNow((curves[b.id] || {}).pts || [], today, b.return_pct); };
  function linesOf(ov, f, curves, days = 0) {
    const today = ov.today || dayOf(Date.now() / 1000), from = days ? dayOf(Date.parse(`${today}T00:00:00Z`) / 1000 - days * 86400) : '';
    const cutTo = (L) => (L || []).filter((p) => p[0] >= from && num(p[1]) != null);
    const L = botsOf(ov, f).map((b) => ({ id: keyOf(b), name: b.name, color: colorOf(ov, b), dash: 0, data: cutTo(lineData(ov, b, curves, today)) })).filter((x) => x.data.length);
    if (L.length) BENCH.forEach(([k, name, color, dash]) => {                                   // 지수는 규칙 봇 응답에 들어 있는 것 (반반 지수는 두 지수를 섞은 것이라 뺌)
      const all = ov.rule_bots.filter(({ index: x }) => x && String(x.name).startsWith(k) && !/반반/.test(x.name)).map((b) => cutTo(from0(b, b.index.data))).sort((a, b) => b.length - a.length);
      if (all.length && all[0].length) L.push({ id: `i:${k}`, name, color: ink(color), dash, data: all[0] });
    });
    return L;
  }
  const legendHtml = (L, hide, sel) => L.map((x) => `<button type="button" class="ar-legend-item la-leg${x.id === sel ? ' is-sel' : ''}${hide.has(x.id) ? ' is-off' : ''}" data-l="${esc(x.id)}" aria-pressed="${!hide.has(x.id)}" title="누르면 선을 켜고 끕니다"><i style="--c:${esc(x.color)}"${x.dash ? ` class="${x.dash === 1 ? 'dash is-dot' : 'dash'}"` : ''} aria-hidden="true"></i>${esc(x.name)} <b></b></button>`).join('');

  // ── 정식 규칙 봇 상세 ─────────────────────────────────────────────────
  const empty = (t) => `<div class="ar-empty">${esc(t)}</div>`;
  const wonOf = (v) => num(v) == null ? '—' : `${int(v)}원`;
  function headHtml(ov, b) {
    const acts = b.type === 'rule' ? '' : `<div class="la-acts"><label class="la-switch" title="끄면 새로 사지 않습니다. 보유 종목 매도는 계속합니다"><span>${b.is_enabled ? 'ON' : 'OFF'}</span><input type="checkbox" role="switch" data-toggle="${esc(b.id)}" aria-label="${esc(b.name)} 켜기"${b.is_enabled ? ' checked' : ''} /><i aria-hidden="true"></i></label>
      <button type="button" class="ab-ghost-btn" data-act="clone">복제</button><button type="button" class="ab-ghost-btn" data-act="edit">수정</button><button type="button" class="ab-ghost-btn" data-act="reset">초기화</button><button type="button" class="ab-ghost-btn la-del" data-act="delete">삭제</button></div>`;
    return `<div class="la-title">${dot(colorOf(ov, b))}<h3 class="card-title">${esc(b.name)}</h3>${kind(b)}${mkt(b)}${stateBadge(b, ov.runner_enabled)}${b.dry_run ? '<span class="ar-badge">가상 매수</span>' : ''}${acts}</div><p class="ar-ins-strategy">${esc(b.type === 'rule' ? (RULE_BOTS[b.id] || {}).line || '' : summary(b).line)}</p>`;
  }
  /* 요약(아레나 상세와 같은 배치): 왼쪽 총 평가자산 · 누적/일간 · 비중, 오른쪽 지표. mix = {us, kr, cash} 원화 (아직 모르면 null) */
  function b1Html(eq, ret, day, meta, mix, kv) {
    const M = mix ? [['미국', mix.us, 'ar-mix-stock'], ['국내', mix.kr, 'la-mix-kr'], ['현금', mix.cash, 'la-mix-cash']] : [], sum = M.reduce((z, m) => z + Math.max(0, m[1]), 0), pc = (v) => Math.max(0, v) / sum * 100;
    return `<div class="ar-b1-panel"><div class="ar-b1-left"><div class="ar-b1-main"><div class="ar-b1-label">총 평가자산</div><div class="ar-b1-total">${wonOf(eq)}</div><div class="ar-b1-ret">누적 <b class="${tone(ret)}">${sign(ret)}</b> · 일간 <b class="${tone(day)}">${sign(day)}</b></div>${meta ? `<div class="ar-b1-meta">${meta}</div>` : ''}</div>
      ${sum > 0 ? `<div class="ar-mix"><div class="ar-mix-bar" aria-hidden="true">${M.filter((m) => m[1] > 0).map((m) => `<span class="ar-mix-seg ${m[2]}" style="width:${pc(m[1]).toFixed(2)}%"></span>`).join('')}</div><div class="ar-mix-legend">${M.map((m) => `<span class="ar-mix-key" title="${wonOf(m[1])}"><span class="ar-mix-sw ${m[2]}"></span>${m[0]} ${pc(m[1]).toFixed(1)}%</span>`).join('')}</div></div>` : ''}</div>
      <dl class="ar-b1-right">${kv.map(([k, v, c, tip]) => `<dt class="ar-b1-k"${tip ? ` title="${esc(tip)}"` : ''}>${k}</dt><dd class="ar-b1-v ${c || ''}">${v}</dd>`).join('')}</dl></div>`;
  }
  const partName = (a) => String(a.name || '').replace(/^실험실 (미국 |한국 )?/, '');
  const mixOf = (L, val, cash) => { const m = { us: 0, kr: 0, cash: 0 }; L.forEach((p) => { m[p.currency === 'USD' ? 'us' : 'kr'] += num(val(p)) || 0; }); m.cash = Math.max(0, cash == null ? 0 : cash(m)); return m; };
  /* 상세 응답(계좌마다 하나) → 합친 요약 값. 하나라도 아직 못 받았으면 모두 비움 */
  function sumOf(D, n) {
    if (!n || D.length !== n) return {};
    const st = D.map((a) => a.stats || {}), add = (f) => D.reduce((z, a) => z + (num(f(a)) || 0), 0), P = D.flatMap((a) => a.positions || []), known = P.filter((p) => num(p.market_value_krw) != null);
    const closed = st.reduce((z, x) => z + (num(x.trades_closed) || 0), 0), won = st.reduce((z, x) => z + (num(x.win_rate_pct) || 0) * (num(x.trades_closed) || 0), 0);
    // 일간: 계좌마다 하루 기준 금액을 되돌려 합친 뒤 다시 계산
    const open = st.map((x) => { const e = num(x.equity_krw), r = num(x.daily_return_pct); return e == null || r == null || r <= -100 ? null : e / (1 + r / 100); });
    const base = open.reduce((z, x) => z + (x || 0), 0), day = n === 1 ? num(st[0].daily_return_pct) : open.includes(null) || !base ? null : (st.reduce((z, x) => z + num(x.equity_krw), 0) / base - 1) * 100;
    return { day, closed, win: closed ? won / closed : null, mdd: st.map((x) => x.mdd_pct), mv: P.length && !known.length ? null : add((a) => a.market_value_krw), real: D.every((a) => num(a.realized_pnl_krw) != null) ? add((a) => a.realized_pnl_krw) : null,
      pnl: P.length && !known.length ? null : known.reduce((z, p) => z + num(p.market_value_krw) - (num(p.cost_basis_krw) || 0), 0) };          // 시세를 모르는 종목은 평가손익에서 뺌
  }
  /* 왼쪽 작은 줄 끝의 MDD · 승률 (계좌가 둘이면 MDD 는 계좌 순서대로) */
  const riskOf = (z, names = []) => [`<span${names.length > 1 ? ` title="${esc(names.join(' / '))} 순서"` : ''}>MDD ${(z.mdd || [null]).map((v) => plain(v)).join(' / ')}</span>`, `<span${z.closed === 0 ? ' title="아직 청산한 거래가 없습니다"' : ''}>승률 ${plain(z.win, '%', 1)}</span>`];
  const moneyRows = (z) => [['주식 평가금액', `${wonOf(z.mv)}${z.pnl == null ? '' : ` <span class="ar-b1-vs ${tone(z.pnl)}" title="평가손익">${gain(z.pnl)}</span>`}`],
    ['누적 실현손익', `<span class="${tone(z.real)}">${gain(z.real)}</span>${z.closed == null ? '' : ` <span class="ar-b1-vs">(청산 ${int(z.closed)}건)</span>`}`]];
  /* 규칙 봇: 아레나 계좌 (둘이면 합치고 오른쪽에 계좌마다) */
  function ruleB1(ov, b, d) {
    const L = acctsOf(ov, b), { eq, ret } = totalOf(ov, b);
    if (!L.length) return b1Html(null, null, null, '', null, []);
    const D = d ? L.map((a) => d.arena.find((x) => x.id === a.id && x.positions)).filter(Boolean) : [], full = D.length === L.length, z = sumOf(D, L.length);
    const each = (f) => L.length === 1 ? f(L[0]) : L.map((a) => `<span class="la-each"><span class="ar-b1-vs">${esc(partName(a))}</span> ${f(a)}</span>`).join('');
    const held = L.reduce((n, a) => n + (num(a.positions_count) || 0), 0);
    return b1Html(eq, ret, z.day, [L[0].start_date && `${esc(L[0].start_date)} 시작`, `보유 ${int(held)}종목`, ...riskOf(z, L.map(partName))].filter(Boolean).join(' · '), full ? mixOf(D.flatMap((a) => a.positions), (p) => p.market_value_krw, (m) => eq - m.us - m.kr) : null,
      [...moneyRows(z), L.length > 1 && ['계좌별 수익률', each((a) => `<span class="${tone(a.arena_return_pct)}">${sign(a.arena_return_pct)}</span>`)], ['보유 슬롯', each((a) => `${int(a.positions_count)} / ${int(a.max_slots)}`)]].filter(Boolean));
  }
  function nocodeB1(b, d) {
    const z = sumOf(d ? [d] : [], 1), mix = d ? mixOf(d.positions, (p) => p.market_value_krw, (m) => (num(b.equity_krw) || 0) - m.us - m.kr) : null;
    return b1Html(b.equity_krw, b.return_pct, z.day, [`${int(b.attempt_no)}회차`, `가동 ${int(b.active_days)}일`, `복제 ${int(b.clone_count)}개`, ...riskOf(z)].join(' · '), mix,
      [...moneyRows(z), ['감시 종목 수', `${int(b.watch_count)}종목`], ['보유 슬롯', `${int(b.positions_count)} / ${int(b.max_slots)}`], (b.dry_run || b.dry_run_count) && ['가상 매수', `${int(b.dry_run_count)}건`]].filter(Boolean));
  }
  // 종목 칸 · 표는 아레나(arena.js stockCell · positionsView · ordersView)와 같은 모양. 로고는 logo.js(SALogo)가 그리고 실패하면 이니셜만 남긴다
  const logo = (t, n) => window.renderStockLogo ? window.renderStockLogo(t, n, 'sm') : '';
  function stockCell(ticker, name, sub = '') {
    const t = String(ticker || ''), nm = String(name || '').trim(), mk = /\.(KS|KQ)$/i.test(t) ? 'KR' : 'US', has = !!nm && nm.toUpperCase() !== t.toUpperCase();
    const tag = `<span class="ar-mkt ar-mkt-${mk.toLowerCase()}">${mk}</span>${sub}`, link = (x) => `<strong class="ar-stock-name" title="${esc(x)}"><a href="/stock/${encodeURIComponent(t)}">${esc(x)}</a></strong>`;
    return `<div class="lg-id ar-stock">${logo(t, nm)}<div class="lg-id-text ar-stock-text">${has ? `${link(nm)}<span class="ar-stock-sub">${esc(t)} ${tag}</span>` : `<span class="ar-stock-main">${link(t)} ${tag}</span>`}</div></div>`;
  }
  const line1 = (h, c = '') => `<div class="cell-main${c ? ` ${c}` : ''}">${h}</div>`, line2 = (h, c = '') => `<div class="cell-sub${c ? ` ${c}` : ''}">${h}</div>`;
  /* cols: [열 클래스, 머리글, 오른쪽 정렬], rows: 줄마다 [칸 내용, 더할 클래스?] */
  const stackTable = (cls, cols, rows, wrap = '') => `<div class="ar-table-wrap ar-stack-wrap${wrap ? ` ${wrap}` : ''}"><table class="ar-table ar-stack ${cls}"><thead><tr>${cols.map(([k, h, r]) => `<th scope="col" class="${k}${r ? ' ar-num' : ''}">${h}</th>`).join('')}</tr></thead>
    <tbody>${rows.map((r) => `<tr>${r.map((c, i) => { const [h, x] = Array.isArray(c) ? c : [c]; return `<td class="${cols[i][0]}${cols[i][2] ? ' ar-num' : ''}${x ? ` ${x}` : ''}">${h}</td>`; }).join('')}</tr>`).join('')}</tbody></table></div>`;
  /* 산 날부터 그 시장의 오늘까지 (달력 날짜) */
  const localDay = (market, ms) => new Intl.DateTimeFormat('en-CA', { timeZone: market === 'KR' ? 'Asia/Seoul' : 'America/New_York', year: 'numeric', month: '2-digit', day: '2-digit' }).format(ms);
  const heldDays = (since, market) => { const n = Math.round((Date.parse(localDay(market, Date.now())) - Date.parse(since)) / 864e5); return Number.isFinite(n) ? Math.max(0, n) : null; };
  const SORTS = { mv: ['평가금액순', (a, b) => (num(b.mv) ?? -1) - (num(a.mv) ?? -1)], up: ['수익률 높은순', (a, b) => (num(b.ret) ?? -1e9) - (num(a.ret) ?? -1e9)], down: ['수익률 낮은순', (a, b) => (num(a.ret) ?? 1e9) - (num(b.ret) ?? 1e9)] };
  const POS = [['c-stock', '종목'], ['c-px', '현재가 · 평단', 1], ['c-val', '평가금액 · 비중', 1], ['c-pnl', '<span class="ar-only-narrow">평가금액 · 손익</span><span class="ar-hide-narrow">평가손익 · 수익률</span>', 1]];
  /* 보유 표. p: {ticker, name, currency, qty, reserved, avg, price, mv(원), pnl(원), ret, stop, trail, since(YYYY-MM-DD), tip}
     5번째 열: 커스텀 봇이거나 손절가가 하나라도 있으면 자동 손절가, 없으면 보유일, 산 날도 모르면 열을 뺌 */
  function posTable(all, eq, { custom = false, sort = 'mv', only = null } = {}) {
    const lineOf = (p) => num(p.trail) ?? num(p.stop), mode = custom || all.some((p) => lineOf(p) != null) ? 'stop' : all.some((p) => p.since) ? 'days' : '';
    const L = (only ? all.filter(only) : all.slice()).sort((SORTS[sort] || SORTS.mv)[1]);
    return stackTable('ar-pos-table', mode ? [...POS, ['c-stop', mode === 'stop' ? '자동 손절가' : '보유일', 1]] : POS, L.map((p) => {
      const kr = p.currency === 'KRW', pr = num(p.price), stop = lineOf(p), avg = `평단 ${money(p.avg, kr)}`, t = tone(p.pnl), mv = num(p.mv), n = mode === 'days' && p.since ? heldDays(p.since, kr ? 'KR' : 'US') : null;
      const last = mode === 'stop' ? (stop == null ? '직접 관리' : money(stop, kr)) : n == null ? '—' : `D+${n}`, more = mode ? ` · ${mode === 'stop' ? '손절 ' : ''}${last}` : '';
      const sub = mode === 'stop' ? (stop == null || !pr ? '' : `여유 ${((pr - stop) / pr * 100).toFixed(1)}%`) : n == null ? '' : esc(p.since);
      const cells = [stockCell(p.ticker, p.name, ` · ${int(p.qty)}주${num(p.reserved) ? ` (매도대기 ${int(p.reserved)})` : ''}${p.delisted ? ' · 상장폐지' : ''}`) + line2(avg + more, 'ar-only-narrow ar-pos-aux'), line1(money(pr, kr)) + line2(avg),
        line1(wonOf(mv)) + line2(`비중 ${mv == null || !num(eq) ? '—' : `${(mv / num(eq) * 100).toFixed(1)}%`}<span class="ar-only-mid">${more}</span>`),
        line1(wonOf(mv), 'ar-only-narrow ar-pos-mv') + line1(gain(p.pnl), t) + line2(sign(p.ret), t)];
      return mode ? [...cells, [`<div${p.tip ? ` title="${esc(p.tip)}"` : ''}>${line1(last)}${sub ? line2(sub) : ''}</div>`, last === '직접 관리' || last === '—' ? 'ar-muted' : '']] : cells;
    }), 'la-scroll');
  }
  /* 아레나 계좌 · 커스텀 봇의 보유 */
  const holdHtml = (L, eq, o) => L && L.length ? posTable(L.map((p) => {
    const mv = num(p.market_value_krw), cost = num(p.cost_basis_krw) || 0, kr = p.currency === 'KRW', pnl = mv == null ? null : mv - cost;
    const tip = [['손절', p.stop_loss_price], ['추적 익절선', p.trailing_stop_price], ['추적 발동가', num(p.trailing_stop_price) == null ? p.trailing_activate_price : null], ['익절', p.take_profit_price], ['최고가', p.peak_price]].filter((x) => num(x[1]) != null).map(([k, v]) => `${k} ${money(v, kr)}`).join(' · ');
    return { ticker: p.ticker, name: p.name, part: p.part, currency: p.currency, qty: p.qty, reserved: p.reserved_qty, avg: p.avg_price ?? p.entry_price, price: p.price, mv, pnl, ret: pnl == null || !cost ? null : pnl / cost * 100, stop: p.stop_loss_price, trail: p.trailing_stop_price, since: num(p.opened_at) == null ? null : localDay(kr ? 'KR' : 'US', num(p.opened_at) * 1000), tip, delisted: p.delisted };
  }), eq, { custom: true, ...o }) : empty('보유 중인 종목이 없습니다.');

  const toolsOf = (d) => {                          // 보유 필터: 두 시장을 함께 들면 시장, 한 시장에서 계좌가 둘이면 계좌
    const mk = (c) => d.positions.filter((p) => p.currency === c).length, us = mk('USD'), kr = mk('KRW');
    if (us && kr) return [['US', '미국', us, (p) => p.currency === 'USD'], ['KR', '한국', kr, (p) => p.currency === 'KRW']];
    const L = d.parts.map(({ name }) => [name, name, d.positions.filter((p) => p.part === name).length, (p) => p.part === name]);
    return L.length > 1 && L.every((x) => x[2]) ? L : [];
  };
  const pickOf = (d, k) => toolsOf(d).find((x) => x[0] === k) || null;
  const holdTools = (d, k, sort) => {
    if (d.positions.length < 2) return '';
    const L = toolsOf(d), on = pickOf(d, k), chip = (id, n, c, act) => `<button type="button" class="ar-chip${act ? ' active' : ''}" data-m="${esc(id)}" aria-pressed="${act}">${esc(n)} ${c}</button>`;
    return `${L.length ? `<div class="ar-chips" role="group" aria-label="보유 종목 필터">${chip('', '전체', d.positions.length, !on)}${L.map((x) => chip(x[0], x[1], x[2], x === on || !!on && x[0] === on[0])).join('')}</div>` : ''}
      <select class="la-sort" aria-label="보유 종목 정렬">${Object.entries(SORTS).map(([v, [n]]) => `<option value="${v}"${v === sort ? ' selected' : ''}>${n}</option>`).join('')}</select>`;
  };
  const RECENT = 30, more = (L) => L.length > RECENT ? `<p class="la-foot">최근 ${RECENT}건만 표시</p>` : '';
  const ORD = (a, z) => [['c-stock', a], ['c-side', '구분 · 상태'], ['c-px', '체결가 · 수량', 1], ['c-pnl', z, 1]];
  const sideOf = (sell) => ['매수', 'ar-up', '매도', 'ar-down'].slice(sell ? 2 : 0, sell ? 4 : 2);
  /* 아레나 계좌의 보유 · 주문을 한 표로. 계좌가 둘이면 part = 계좌 이름 (필터에 씀) */
  function acctData(D) {
    const L = D.filter((a) => a.positions), many = D.length > 1;
    return { bad: D.filter((a) => a.error).map((a) => empty(`${partName(a)}: ${a.error}`)).join(''), parts: many ? D.map((a) => ({ name: partName(a) })) : [], positions: L.flatMap((a) => a.positions.map((p) => ({ ...p, part: many ? partName(a) : '' }))),
      orders: L.flatMap((a) => a.orders || []).sort((x, y) => (num(y.created_at) || 0) - (num(x.created_at) || 0)), journals: L.flatMap((a) => a.journals || []) };
  }
  /* 규칙 봇의 보유 · 체결내역 */
  function ruleHold(d, eq, pick, sort) {
    const A = acctData(d.arena), f = pickOf(A, pick);
    return A.bad + (A.positions.length || !A.bad ? holdHtml(A.positions, eq, { custom: false, sort, only: f && f[3] }) : '');
  }
  function ruleTrades(d) {
    const A = acctData(d.arena);
    return A.bad + (A.bad && !A.orders.length ? '' : ordersHtml(A.orders, A.journals));
  }
  const REASON = { user_cancel: '미체결로 취소', lab_reset: '초기화로 취소', day_expired: '당일 만료', partial_cancelled: '일부 체결 후 취소', partial_expired: '일부 체결 후 만료' };
  const kst = (ts) => num(ts) == null ? '—' : new Date((num(ts) + 32400) * 1000).toISOString().slice(2, 16).replace('T', ' ').replace(/-/g, '.');
  const ST = { FILLED: '체결', PENDING: '대기', PARTIAL: '부분 체결', CANCELLED: '취소', EXPIRED: '만료', REJECTED: '거부' };
  function ordersHtml(L, journals) {
    if (!L || !L.length) return empty('주문 내역이 없습니다.');
    const J = {};
    (journals || []).forEach((j) => { J[j.id] = j.headline; });
    return stackTable('ar-ord-table', ORD('종목 · 시각', '실현손익 · 비용'), L.slice(0, RECENT).map((o) => {
      const live = o.status === 'PARTIAL', done = o.status === 'FILLED' || live, part = done && num(o.fill_qty) < num(o.req_qty), kr = o.currency === 'KRW', [txt, c] = sideOf(o.side === 'SELL'), g = num(o.realized_pnl_krw), cost = (num(o.fee_krw) || 0) + (num(o.tax_krw) || 0), why = J[o.journal_id] || '';
      const rate = kr ? 1 : num(o.fx_rate), amt = done && num(o.fill_price) != null && num(o.fill_qty) && rate ? num(o.fill_price) * num(o.fill_qty) * rate : null, badge = `<span class="ar-badge ar-os-${live ? 'pending' : esc(String(o.status || '').toLowerCase())}">${part ? `부분 체결 (${int(o.fill_qty)}/${int(o.req_qty)}주)` : esc(ST[o.status] || o.status)}</span>`;
      const px = done ? `${money(o.fill_price, kr)} × ${int(o.fill_qty)}` : `${num(o.limit_price) == null ? '시장가' : `지정 ${money(o.limit_price, kr)}`} × ${int(o.req_qty)}`;
      return [stockCell(o.ticker, o.name) + line2(`<span class="ar-only-narrow"><span class="${c}">${txt}</span> ${badge} · </span>${kst(done ? o.filled_at : o.created_at)}`) + (o.reject_reason ? line2(esc(REASON[o.reject_reason] || o.reject_reason), 'ar-reject') : ''),
        `<div${why ? ` title="${esc(why)}"` : ''}>${line1(txt, c)}${line2(badge)}</div>`, line1(px) + line2(amt == null ? `수수료 ${wonOf(cost)}` : `체결금액 ${wonOf(amt)}`) + (g == null ? '' : line2(`실현 ${gain(g)}`, `ar-only-narrow ${tone(g)}`)), line1(g == null ? '—' : gain(g), tone(g)) + line2(`비용 ${wonOf(cost)}`)];
    })) + more(L);
  }

  // ── 규칙 ──────────────────────────────────────────────────────────────
  /* 정식 규칙. 숫자는 bots/rule_core · rule_book · intraday_rule · rule_data 와 같아야 함 (tests/test_lab_ui_stage5.py 가 견줌) */
  const CARDS = ['유니버스 · 비중', '종목 선정 · 진입', '교체 · 청산', '손절 · 리스크'];
  const RULES = {
    lead: ['실적 주도주', [
      ['미국 시가총액 500위 안, 20일 평균 거래대금 500만 달러 이상, 상장 1년 이상', '10종목 · 종목당 10%'],
      ['1년 수익률(최근 한 달 제외) 상위 30% 가운데 매출 증가율 · 이익 개선 · 매출 가속 점수가 높은 순', '남는 돈으로 1년 수익률 상위 20% 종목의 짧은 급락을 매수', '장 마감 뒤 정하고 다음 거래일 개장 직후부터 매수'],
      ['20거래일마다 점검해 20위 밖이면 다음 거래일에 교체', '새 실적에서 매출 증가율이 둔화하고 순이익이 줄면 점검일을 기다리지 않고 매도', '급락 매수분은 5일선을 회복하거나 5거래일이 지나면 매도'],
      ['가격 손절 없음 · 순위와 실적으로만 매도', '거래 비용은 모의 계좌에 실제로 든 만큼']]],
    small: ['조용한 소형주', [
      ['한국 보통주 시가총액 40억 원 이상 가운데 하위 20%, 20일 평균 거래대금 1억 원 이상, 상장 1년 이상', '20종목 · 종목당 5%'],
      ['최근 60거래일 변동성이 가장 큰 3분의 1을 뺀 뒤 시가총액이 작은 순', '하루 거래대금의 5%까지만 최대 20거래일에 나눠 매수', '시가가 상한가 근처(+29%)면 매수하지 않음'],
      ['120거래일(약 반년)마다 점검해 40위 밖이면 매도', '매도도 하루 거래대금의 5%까지 다 팔릴 때까지 나눠서'],
      ['가격 손절 없음 · 순위로만 매도', '거래 비용은 모의 계좌에 실제로 든 만큼']]],
    day: ['하루 보유', [
      ['미국 500위 안 1년 수익률 상위 20%, 거래대금이 급증한 종목, 실적 주도주 점수 상위 20종목', '최대 5종목 · 종목당 이 규칙 자금의 20%'],
      ['뉴욕 오후 3시 45분에 오늘 분봉과 일봉으로 점수를 한 번 매김', '예상 초과 수익이 왕복 비용의 2배 이상인 종목만 점수 순으로 매수'],
      ['다음 거래일 뉴욕 오전 10시에 모두 매도'],
      ['가격 손절 없음 · 하루만 보유', '맞는 종목이 없으면 현금 · 조기 폐장일에는 매수하지 않음', '거래 비용은 모의 계좌에 실제로 든 만큼']]],
    earn: ['실적 급등주', [
      ['미국 시가총액 1,000위 안, 20일 평균 거래대금 2,000만 달러 이상, 전 거래일 마감 뒤 실적을 공시한 회사', '최대 5종목 · 종목당 이 규칙 자금의 20%'],
      ['뉴욕 오전 10시에 전일 종가보다 10% 이상 오른 종목', '평소보다 거래대금이 많이 몰린 순으로 바로 매수'],
      ['산 날부터 20거래일 뒤 뉴욕 오후 3시 55분에 매도 (조기 폐장일은 오후 12시 55분)'],
      ['가격 손절 없음 · 기간으로만 매도', '맞는 종목이 없으면 현금', '거래 비용은 모의 계좌에 실제로 든 만큼']]],
    etf: ['한국 장중 ETF', [
      ['국내 지수 · 업종 · 테마 ETF 거래대금 상위 100개 (레버리지 · 인버스 · 채권 · 커버드콜 제외)', '최대 5종목 · 종목당 20%'],
      ['오후 1시부터 3시 10분까지 10분마다 점수를 매겨 예상 초과 수익이 왕복 비용보다 큰 ETF 매수', '1,000원 미만이거나 당일 29% 이상 오른 것, 이미 든 ETF 와 거의 같이 움직이는 것은 제외'],
      ['다음 거래일 오전 9시 30분에 모두 매도'],
      ['가격 손절 없음 · 하루만 보유', '맞는 ETF 가 없으면 현금', '거래 비용은 모의 계좌에 실제로 든 만큼']]] };
  const RULE_BOTS = { 'us-lead': { line: '실적이 빠르게 느는 미국 강세주 10종목을 20거래일마다 점검해 교체', rules: ['lead'] }, 'kr-small': { line: '변동성이 낮은 한국 초소형주 20종목을 약 반년마다 점검해 교체', rules: ['small'] },
    hybrid: { line: '실적 주도주와 조용한 소형주에 5천만 원씩 · 두 쪽의 돈은 서로 옮기지 않음', rules: ['lead', 'small'] }, 'us-intraday': { line: '하루 보유와 실적 급등주에 5천만 원씩 · 장중 점수와 실적 공시로 매매', rules: ['day', 'earn'] },
    'kr-intraday': { line: '오후에 점수가 높은 국내 ETF 를 사서 다음 거래일 오전 9시 30분에 매도', rules: ['etf'] } };
  const cardsHtml = (C) => `<div class="la-rules">${C.map((L, i) => `<article class="la-rule"><h4>${CARDS[i]}</h4><ul>${L.map((x) => `<li>${esc(x)}</li>`).join('')}</ul></article>`).join('')}</div>`;
  // 조건식 지표: 묶음 → {이름: [화면 이름, 기본 비교, 기본 값]}. 서버(services/lab_rules_eval.py BUY_INDS · SELL_INDS)와 같은 표
  const IND = { buy: { '돌파 · 가격': { dc20_break: ['20일 고가 대비 %', '>=', 0], high55_break: ['55일 고가 대비 %', '>=', 0], high52_near: ['52주 고가까지 남은 %', '<=', 5], ts_pivot_break: ['피벗(돌파 기준가) 대비 %', '>=', 0], orb_break: ['개장 15분 고가 대비 %', '>=', 0], prev_high: ['전일 고가 대비 %', '>=', 0], gap_open_max: ['시가 갭 %', '<=', 3], strong_bull: ['전일 양봉의 종가 위치 (0~100)', '>=', 70], vwap_reclaim: ['VWAP 대비 %', '>=', 0] },
    '추세': { ma_align: ['이평 정배열 5>20>60 (1 · 0)', '>=', 1], ts_stage2_sqz: ['Stage 2 + 볼린저 스퀴즈 (1 · 0)', '>=', 1], golden_cross: ['최근 5일 골든크로스 (1 · 0)', '>=', 1], ma20_disp: ['20일선 이격도 %', '<=', 5], trend_score: ['추세 점수', '>=', 60], ts_rs_pct: ['상대강도 (0~100)', '>=', 80], ret20: ['20일 수익률 %', '>=', 5] },
    '과열 · 거래량': { rsi14: ['RSI (14일)', '>=', 50], macd_gc: ['MACD 히스토그램 (종가 대비 %)', '>', 0], stoch_k: ['스토캐스틱 %K', '<=', 30], bb_pos: ['볼린저 밴드 위치 (0~100)', '<=', 30], vol_ratio: ['거래량, 평소 같은 시각의 배수', '>=', 1.5], atr_pct: ['하루 평균 변동폭 %', '<=', 5] },
    '수급 · 실적 · 뉴스': { kr_foreign_streak: ['외국인 연속 순매수 일수', '>=', 3], kr_inst_streak: ['기관 연속 순매수 일수', '>=', 3], kr_foreign_5d: ['외국인 5일 순매수 (1 · 0)', '>=', 1], earn_beat_streak: ['연속 어닝 서프라이즈 횟수', '>=', 2], short_pct: ['공매도 비중 %', '<=', 10], theme_buzz_24h: ['테마 뉴스 24시간 건수', '>=', 10] } },
    sell: { '손익': { pnl_pct: ['현재 수익률 %', '>=', 10], peak_dd: ['최고 수익률에서 반납한 %p', '>=', 7], liq_upper_tp: ['상한가까지 남은 %', '<=', 2] },
    '추세 이탈': { ma5_break: ['5일선 아래로 내려온 %', '>=', 0], ma20_break: ['20일선 아래로 내려온 %', '>=', 0], dead_cross: ['5 · 20일선 데드크로스 (1 · 0)', '>=', 1], ts_stage2_exit: ['Stage 2 상승 추세 끝남 (1 · 0)', '>=', 1], dc20_low: ['20일 저가 아래로 내려온 %', '>=', 0], vwap_loss: ['VWAP 이탈 (1 · 0)', '>=', 1], idx_ma20_break: ['시장 지수가 20일선 아래 %', '>=', 0] },
    '과열 · 변동': { rsi_over: ['RSI (14일)', '>=', 75], macd_dc: ['MACD 데드크로스 (1 · 0)', '>=', 1], bb_upper_re: ['볼린저 상단 이탈 뒤 재진입 (1 · 0)', '>=', 1], bear_dump: ['대량 거래 음봉 하락 %', '>=', 3], upper_wick: ['오늘 고점에서 밀린 %', '>=', 5], atr_spike: ['전일 변동폭, 평소의 배수', '>=', 2.5] },
    '수급 · 공시': { disc_neg_exit: ['보유 중 악재 공시 (1 · 0)', '>=', 1], kr_foreign_out: ['외국인 연속 순매도 일수', '>=', 3], kr_inst_out: ['기관 연속 순매도 일수', '>=', 3] } } };
  const indOf = (kind, k) => Object.values(IND[kind]).map((g) => g[k]).find(Boolean) || [k, '>=', 0];
  const SIGN = { '>=': '≥', '<=': '≤', '>': '>', '<': '<' }, ruleText = (kind, L) => L.map((r, i) => `${i ? (r.op === 'OR' ? ' 또는 ' : ' 그리고 ') : ''}${indOf(kind, r.ind)[0]} ${SIGN[r.cmp]} ${r.val}${kind === 'sell' && r.sell_pct !== 100 ? ` (${r.sell_pct}% 매도)` : ''}`).join('');
  const UPWARD = ['high20_break', 'high55_break', 'orb_15m', 'pivot_break', 'rsi_bounce'], DAY_ONLY = ['vwap', 'high20_break', 'high55_break', 'orb_15m', 'pivot_break', 'kr_day_open'], DAYS = ['월', '화', '수', '목', '금'], MOVE = { breakeven: '본절로 손절 이동', prev_stage: '앞 단계 익절가로 손절 이동' };
  const SPLIT = { '2_pyramid': ['2번에 나눠 매수', '절반을 사고, 오르면'], '2_dip': ['2번에 나눠 매수', '절반을 사고, 내리면'], '3_split': ['3번에 나눠 매수', '40%를 사고, 내릴 때마다'] };
  /* 커스텀 봇 설정 → 한 줄 요약 · 카드 네 장 */
  const MK = { US: '미국', KR: '한국', KR_ETF: '한국 ETF' }, SN = { regular: '정규장', pre: '프리마켓', after: '애프터마켓', overnight: '주간거래', nxt: 'NXT 장전 · 장후' };
  const haltW = (g) => +Math.min(100, g.halt_loss_cap_pct / g.halt_worst_drop_pct * 100).toFixed(2);       // 거래정지 뒤 이만큼 떨어져도 총자산 손실이 한도 안인 비중
  function summary(b) {
    let z;
    try { z = up(b.strategy_config); } catch (e) { return { line: '', cards: [] }; }
    const u = z.universe, e = z.buy, x = z.exit, g = z.guardrails, on = (v) => num(v) != null, has = (k) => on(x[k]), many = z.markets.length > 1, cash = (v, m) => m === 'US' ? `$${int(v)}` : `${int(v)}원`, per = (o, f) => z.markets.filter((m) => on(o[m])).map((m) => `${many ? `${MK[m]} ` : ''}${f(o[m], m)}`).join(' · ');
    const eve = u.source === 'evening_movers', surge = u.source === 'kr_prev_surge', lands = ['US', 'KR'].filter((l) => z.markets.some((m) => m.slice(0, 2) === l)), ext = lands.some((l) => z.sessions[l].some((s) => s !== 'regular'));
    const ses = lands.map((l) => `${z.markets.filter((m) => m.slice(0, 2) === l).map((m) => MK[m]).join(' · ')} ${z.sessions[l].map((s) => SN[s] || s).join(' · ')}`).join(' · ');
    const src = u.source === 'manual' ? `직접 고른 ${u.manual_tickers.length}종목` : `${{ rule_us_pool: '미국 규칙 봇 후보', market_movers: '그날 본장 급등주', evening_movers: '저녁 급등주', kr_prev_surge: '전일 급등주' }[u.source] || '거래대금 상위'} ${int(Math.min(u.max_candidates, e.order_near_pct == null && !eve ? 15 : u.max_watch_per_bot))}종목`;
    const [short, long] = { pullback_from_high: [`고점 대비 변동폭 ${e.pullback_atr}배 눌림 매수`, `최근 20거래일과 오늘의 고점에서 20일 평균 변동폭의 ${e.pullback_atr}배만큼 내려오면 지정가 매수`], vwap: ['VWAP 눌림 매수', '당일 VWAP 위에 있던 종목이 VWAP까지 내려오면 지정가 매수'],
      high20_break: ['20일 고점 돌파 매수', `최근 20거래일 고점을 넘으면 그 가격의 ${e.limit_offset_pct}% 위까지 지정가 매수`], regular_close: [`종가 대비 ${sign(e.limit_offset_pct, '%', 1)} 지정가 매수`, `미국 정규장이 끝난 뒤 그날 종가의 ${sign(e.limit_offset_pct, '%', 1)} 가격에 지정가 매수 (조기 폐장일은 쉼)${(z.sessions.US || []).includes('pre') ? '. 다음 날 프리마켓에서도 같은 종가를 씀' : ''}`], kr_day_open: [`시가 대비 ${sign(e.limit_offset_pct, '%', 1)} 지정가 매수`, `한국 정규장이 열리면 그날 시가의 ${sign(e.limit_offset_pct, '%', 1)} 가격에 지정가 매수`], high55_break: ['55일 신고가 돌파 매수', `최근 55거래일 고점을 넘으면 그 가격의 ${e.limit_offset_pct}% 위까지 지정가 매수`], pivot_break: ['피벗 돌파 매수', `추세 셋업의 돌파 기준가를 넘으면 그 가격의 ${e.limit_offset_pct}% 위까지 지정가 매수`],
      orb_15m: ['개장 15분 고가 돌파 매수', `개장 첫 15분의 고가를 넘으면 그 가격의 ${e.limit_offset_pct}% 위까지 지정가 매수`], ma20_pullback: ['20일선 눌림 매수', '이평 정배열(5 > 20 > 60일선)인 종목이 20일선까지 내려오면 지정가 매수'],
      rsi_bounce: ['RSI 과매도 반등 매수', `전일 RSI(14)가 ${e.conditions.rsi_min || 30} 이하였다가 다시 넘어서면 ${e.limit_offset_pct}% 위까지 지정가 매수`], extended_close: eve ? [`애프터장 마지막 값 대비 ${sign(e.limit_offset_pct, '%', 1)} 지정가 매수`, `주간거래가 시작하는 뉴욕 20:00에 애프터장 마지막 값의 ${sign(e.limit_offset_pct, '%', 1)} 가격으로 지정가 매수, 04:00에 취소 (조기 폐장일 저녁은 쉼)`] : ['장외 종가 기준 매수', '장외 종가 기준 매수 (준비 중이라 아직 매수하지 않음)'] }[e.anchor];
    const trail = has('trailing_stop_pct') && `${num(x.trailing_activate_pct) ? `평단보다 ${x.trailing_activate_pct}% 오른 뒤부터 ` : ''}최고가에서 ${x.trailing_stop_pct}% 내리면 매도 (추적 익절)`;
    const out = [x.tp_mode === 'single' && `매수가보다 ${x.take_profit_pct}% 오르면 익절`, x.tp_mode === 'fixed_stages' && `나눠서 익절: ${x.tp_stages.map((t) => `${sign(t.pct, '%', 1)} 에 ${t.sell_pct}%${MOVE[t.move_stop] ? ` (뒤에 ${MOVE[t.move_stop]})` : ''}`).join(' · ')}`, x.tp_mode === 'drop_retrace' && `고점(종가)에서 내려온 폭의 ${x.tp_retrace_pct}% 를 되돌리면 익절`, x.tp_mode === 'atr_mult' && `하루 평균 변동폭의 ${x.tp_atr_mult}배 오르면 익절`, x.vwap_loss && '당일 VWAP 아래로 내려오면 매도', trail, on(x.max_hold_minutes) && `산 지 ${int(x.max_hold_minutes)}분이 지나면 매도`, x.force_close_eod ? '산 날 정규장 마감 전에 모두 매도' : has('max_hold_days') && `산 날 포함 ${int(x.max_hold_days)}거래일째 마감 전에 매도`, x.sell_before_earnings && '실적 발표 전 거래일 마감 무렵 모두 매도', on(x.stale_hold_days) && `${int(x.stale_hold_days)}거래일이 지나도 수익률이 ${sign(x.stale_min_pnl_pct, '%', 1)} 아래면 매도`, x.rules.length && `조건식 매도: ${ruleText('sell', x.rules)}`].filter(Boolean);
    const stopT = { atr: `손절 변동폭 ${x.stop_atr_mult}배`, swing_low: `${x.stop_swing_days}일 저점 손절` }[x.stop_mode], stopL = { atr: `매수가에서 하루 평균 변동폭의 ${x.stop_atr_mult}배 내리면 손절`, swing_low: `살 때의 최근 ${x.stop_swing_days}거래일 저점 아래로 내려가면 손절` }[x.stop_mode];
    const pool = u.source === 'manual' ? [] : [!HOT.includes(u.source) && u.sort_by !== 'turnover' && `${SORT_BY[u.sort_by]} 높은 순`, on(u.cap_rank_max) && `시가총액 ${int(u.cap_rank_max)}위 안`, u.liq_grade_min && `유동성 ${u.liq_grade_min === 'A' ? 'A' : 'A · B'}등급`, u.ma_aligned_only && '이평 정배열', u.stage2_only && 'Stage 2 상승 추세', u.bb_squeeze_only && '볼린저 스퀴즈', u.profitable_only && '흑자 기업', u.exclude_leveraged_inverse && '레버리지 · 인버스 제외', u.nxt_only && lands.includes('KR') && '한국은 NXT 거래 종목만',
      on(u.momentum_score_min) && `모멘텀 ${u.momentum_score_min}점 이상`, on(u.trend_score_min) && `추세 ${u.trend_score_min}점 이상`, on(u.fundamental_score_min) && `펀더멘털 ${u.fundamental_score_min}점 이상`, on(u.rs_pct_min) && `상대강도 상위 ${+(100 - u.rs_pct_min).toFixed(1)}%`, on(u.per_max) && `PER ${u.per_max} 이하`, on(u.pbr_max) && `PBR ${u.pbr_max} 이하`, on(u.high52_gap_max_pct) && `52주 고가에서 ${u.high52_gap_max_pct}% 이내`,
      u.ma120_rising_only && '120일선 상승', u.golden_cross_only && '최근 5일 골든크로스', on(u.macd_hist_min) && `MACD 히스토그램 ${u.macd_hist_min}% 초과`, on(u.strong_bull_min) && `전일 양봉 종가 위치 ${u.strong_bull_min} 이상`, on(u.stoch_k_min) && `스토캐스틱 ${u.stoch_k_min} 이상`, on(u.stoch_k_max) && `스토캐스틱 ${u.stoch_k_max} 이하`, on(u.atr_pct_min) && `하루 변동폭 ${u.atr_pct_min}% 이상`, on(u.atr_pct_max) && `하루 변동폭 ${u.atr_pct_max}% 이하`,
      ...(z.markets.includes('KR') ? [on(u.kr_foreign_streak_min) && `외국인 ${u.kr_foreign_streak_min}일 연속 순매수`, on(u.kr_inst_streak_min) && `기관 ${u.kr_inst_streak_min}일 연속 순매수`, u.kr_foreign_5d_only && '외국인 5일 순매수'] : []), on(u.earn_beat_streak_min) && `어닝 서프라이즈 ${u.earn_beat_streak_min}회 연속`, on(u.short_pct_min) && `공매도 비중 ${u.short_pct_min}% 이상`, on(u.short_pct_max) && `공매도 비중 ${u.short_pct_max}% 이하`, on(u.theme_buzz_min) && `테마 뉴스 24시간 ${u.theme_buzz_min}건 이상`].filter(Boolean);
    const guard = [on(g.breadth_min_pct) && `오른 종목이 ${g.breadth_min_pct}% 아래면 매수 중단`, on(g.loss_streak_pause_cnt) && `오늘 손실 매도가 ${int(g.loss_streak_pause_cnt)}번 이어지면 매수 중단`, on(g.reentry_cooldown_days) && `손실로 판 종목은 ${int(g.reentry_cooldown_days)}거래일 동안 다시 사지 않음`, on(g.sector_cap_pct) && `한 섹터는 총자산의 ${g.sector_cap_pct}%까지`, on(g.upper_limit_guard_pct) && lands.includes('KR') && `한국 상한가까지 ${g.upper_limit_guard_pct}% 안이면 매수하지 않음`];
    const turn = per(u.min_avg_turnover_20d, (v, m) => num(v) ? cash(v, m) : ''), usd = [on(u.reg_turnover_usd_min) && `$${int(u.reg_turnover_usd_min)} 이상`, on(u.reg_turnover_usd_max) && `$${int(u.reg_turnover_usd_max)} 이하`].filter(Boolean).join(' '), skip = [u.exclude_tickers.join(', '), u.source !== 'manual' && u.excluded_sectors.join(', '), u.exclude_my_holdings && '내 실제 보유 종목', u.exclude_non_common_us && '미국 워런트 · 우선주'].filter(Boolean).join(' · ');
    const c = e.conditions, cond = [c.above_ma20 && '20일선 위', c.above_ma50 && '50일선 위', c.above_ma120 && '120일선 위', c.ma120_rising && '120일선 상승', on(c.rsi_min) && `RSI ${c.rsi_min} 이상`, on(c.rsi_max) && `RSI ${c.rsi_max} 이하`, on(c.high55_gap_max_pct) && `55일 고가에서 ${c.high55_gap_max_pct}% 이내`, on(c.ret120_min_pct) && `120일 수익률 ${sign(c.ret120_min_pct, '%', 1)} 이상`, on(c.live_vol_ratio_min) && `거래량 평소의 ${c.live_vol_ratio_min}배 이상`].filter(Boolean).join(' · ');
    const cap = per(e.max_positions_by_market, (v) => `${int(v)}종목`), wt = per(e.max_weight_by_market, (v) => `${v}%`), fresh = per(e.max_new_per_day_by_market, (v) => `${int(v)}종목`), stop = [g.earnings_block && earnT(g.earnings_block_before_d, g.earnings_block_after_d), g.disclosure_block && `최근 ${hours(g.disc_block_hours)} 악재 공시(${g.disc_block_cats.map((k) => CATS[k]).join(' · ')})`].filter(Boolean).join(' · ');
    return { line: [z.dry_run && '가상 매수', ses, src, short, stopT || (has('stop_loss_pct') ? `손절 ${x.stop_loss_pct}%` : '가격 손절 없음')].filter(Boolean).join(' · '),
      cards: [[ses, src + (u.source === 'manual' ? `: ${u.manual_tickers.join(', ')}` : ''), u.pins.length && `늘 감시: ${u.pins.join(', ')}`, pool.length && `조건: ${pool.join(' · ')}`, turn && `20일 평균 거래대금 ${turn} 이상`, on(u.reg_change_min_pct) && `${eve ? '애프터장' : surge ? '전일' : '정규장'} 등락률 ${sign(u.reg_change_min_pct, '%', 1)} 이상`, lands.includes('KR') && on(u.prev_turnover_krw_min) && `전일 거래대금 ${int(u.prev_turnover_krw_min / 1e8)}억 원 이상`, lands.includes('KR') && on(u.min_price_krw) && `주가 ${int(u.min_price_krw)}원 이상`, usd && `${eve ? '저녁(뉴욕 16~20시)' : '미국 하루'} 거래대금 ${usd}`, skip && `제외: ${skip}`,
        `최대 ${int(e.max_positions)}종목 · 종목당 ${e.max_single_weight_pct}%`, cap && `시장별 최대 ${cap}`, wt && `시장별 종목당 최대 ${wt}`].filter(Boolean),
        [long, e.anchor === 'vwap' && `시가에서 ±${e.vwap_prefilter_open_pct}% 안에 있는 종목만`, ![...UPWARD, ...CLOSES, 'kr_day_open'].includes(e.anchor) && num(e.limit_offset_pct) && `목표가를 ${sign(e.limit_offset_pct, '%', 1)} 조정`, on(e.order_near_pct) && `목표가의 ${e.order_near_pct}% 안으로 가까워지면 미리 주문`, cond && `추가 조건: ${cond}`, e.rules.length && `조건식: ${ruleText('buy', e.rules)}`,
          e.sizing_mode === 'atr_risk' && `비중: 손절되면 총자산의 ${e.risk_pct}%를 잃는 크기 (종목당 상한 안에서)`, e.sizing_mode === 'score_weight' && '비중: 후보 가운데 점수가 높을수록 크게 (종목당 상한 안에서)', on(e.min_cash_pct) && num(e.min_cash_pct) > 0 && `현금을 ${e.min_cash_pct}% 남김`,
          SPLIT[e.split_buy] && `${SPLIT[e.split_buy][0]}: ${SPLIT[e.split_buy][1]} ${e.split_gap_pct}% 간격으로 더 매수`, e.weekdays && `${e.weekdays.map((d) => DAYS[d]).join(' · ')}요일에만`, num(e.open_wait_min) > 0 && `개장 ${int(e.open_wait_min)}분 뒤부터`, num(e.close_cut_min) > 0 && `마감 ${int(e.close_cut_min)}분 전까지`,
          e.exec_freq === 'close_only' && '정규장 마감 15분 전부터 마감까지만 매수', e.exec_freq === 'weekly' && '매주 첫 거래일에만 매수', ext && ![...UPWARD, ...CLOSES].includes(e.anchor) && `정규장 밖에서는 목표가보다 ${+(e.extended_slippage_bps / 100).toFixed(2)}% 더 내려와야 매수`, e.entry_window_ny && `미국은 뉴욕 ${e.entry_window_ny.join('~')} 에만`, e.entry_window_kr && `한국은 ${e.entry_window_kr.join('~')} 에만`, fresh && `하루 신규 ${fresh}`, '같은 종목은 하루에 한 번만 매수', z.dry_run && '가상 매수: 주문 없이 기록만'].filter(Boolean),
        out.length ? out : ['익절 · 만기 조건 없음 · 손절로만 매도'],
        [stopL || (has('stop_loss_pct') ? x.stop_basis === 'close' ? `마감 무렵 매수가보다 ${x.stop_loss_pct}% 아래면 손절 · 장중 비상 손절 ${x.hard_stop_pct}%` : `매수가보다 ${x.stop_loss_pct}% 내리면 손절` : '가격 손절 없음'), stop && `매수하지 않음: ${stop}`, ...guard, on(g.index_drop_stop_pct) && `지수가 ${g.index_drop_stop_pct}% 내리면 매수 중단`, on(g.big_loss_pause_pct) && `오늘 총자산이 ${g.big_loss_pause_pct}% 줄면 매수 중단`, on(g.month_mdd_stop_pct) && `이번 달 최고점에서 ${g.month_mdd_stop_pct}% 내리면 그 달 매수 중단`, on(g.swap_loss_pct) && `빈 자리가 없으면 ${g.swap_loss_pct}% 넘게 잃은 종목 하나와 교체 (하루 한 번)`, on(g.halt_loss_cap_pct) && `거래정지 대비 ${g.halt_cap_scope === 'all' ? '' : '소형주 · C등급은 '}종목당 최대 ${haltW(g)}%`, z.trade_fill_enabled && `실제 체결량의 ${+(z.fill_share * 100).toFixed(1)}%까지만 체결`, '봇을 끄면 새 매수만 멈추고 보유 종목 매도는 계속'].filter(Boolean)] };
  }
  function rulesHtml(b) {
    if (b.type !== 'rule') { const C = summary(b).cards; return C.length ? cardsHtml(C) : empty('설정을 읽지 못했습니다.'); }
    const L = ((RULE_BOTS[b.id] || {}).rules || []).map((k) => RULES[k]);
    return L.map(([n, C]) => `<section>${L.length > 1 ? `<h3 class="la-part">${esc(n)} <span>5천만 원</span></h3>` : ''}${cardsHtml(C)}</section>`).join('') || empty('규칙 설명이 없습니다.');
  }

  // ── 커스텀 봇 상세 ──────────────────────────────────────────────────────
  const clock = (ts) => { const d = new Date(ts * 1000); return [d.getHours(), d.getMinutes(), d.getSeconds()].map((x) => String(x).padStart(2, '0')).join(':'); };
  function watchHtml(w, b) {
    const L = [...((w && w.items) || [])].sort((x, y) => (num(x.distance_pct) ?? 1e9) - (num(y.distance_pct) ?? 1e9)), isKr = (t) => /\.(KS|KQ)$/.test(t);
    const wait = w && w.notice ? `${w.notice} · 준비될 때까지 새로 사지 않습니다.` : '';
    if (!L.length) return empty(b.is_enabled ? wait || '아직 감시 기록이 없습니다.' : '꺼진 봇은 감시하지 않습니다.');
    return `${wait ? `<p class="la-asof">${esc(wait)}</p>` : ''}<p class="la-asof">${w.at ? `${clock(w.at)} 감시 기준` : ''}${w.dropped ? ` · 전체 감시 한도를 넘어 ${int(w.dropped)}종목 제외` : ''}</p>
      ${stackTable('la-watch', [['c-stock', '종목'], ['c-px', '현재가 · 목표가', 1], ['c-gap', '남은 거리 · 사유']], L.map((x) => { const d = num(x.distance_pct), kr = isKr(x.ticker);
      return [stockCell(x.ticker, x.name), line1(money(x.price, kr)) + line2(`목표 ${money(x.target_price, kr)}`), line1(plain(d), d != null && d <= 0 ? 'la-near' : '') + line2(esc(x.reason), 'la-reason')]; }))}`;
  }

  // ── 설정 ↔ 입력칸 ─────────────────────────────────────────────────────
  // 서버(services/lab_config.py)의 v1 · v2 와 같은 모양. 화면은 늘 v2 로 다루고, 예전 봇은 v1 으로 적을 수 있으면 v1 으로 돌려줌
  const HOT = ['market_movers', 'evening_movers', 'kr_prev_surge'], CLOSES = ['regular_close', 'extended_close'];      // 끝난 장의 급등주 · 그 마지막 값 기준 매수
  const SESS = { US: ['regular', 'pre', 'after', 'overnight'], KR: ['regular', 'nxt'] }, MARKETS = ['US', 'KR', 'KR_ETF'], land = (m) => m.slice(0, 2);
  const BASE = { version: 1, market: 'US', sessions: ['regular'], watchlist: { source: 'rule_us_pool', manual_tickers: [], max_candidates: 15, min_avg_turnover_20d: null },
    entry: { order_type: 'LIMIT', anchor: 'pullback_from_high', pullback_atr: 2.5, vwap_prefilter_open_pct: 3, max_slots: 5, slot_weight_pct: 20, extended_slippage_bps: 40 },
    exit: { stop_loss_pct: null, take_profit_pct: null, trailing_activate_pct: null, trailing_stop_pct: null, max_hold_days: null, force_close_eod: false } };
  const none3 = () => ({ US: null, KR: null, KR_ETF: null }), copy = (z) => JSON.parse(JSON.stringify(z));
  /* 나중에 더한 칸의 기본값 (lab_config.py UNI_NEW · GUARD_NEW · BUY_NEW · EXIT_NEW). 기본값인 칸은 설정에 적지 않음 → 예전 봇을 그대로 저장해도 새 회차가 되지 않음 */
  const UNI_NEW = { sort_by: 'turnover', cap_rank_max: null, exclude_tickers: [], excluded_sectors: [], ma_aligned_only: false, stage2_only: false, bb_squeeze_only: false, profitable_only: false, exclude_leveraged_inverse: false, nxt_only: false, ma120_rising_only: false, golden_cross_only: false, liq_grade_min: null,
    momentum_score_min: null, trend_score_min: null, fundamental_score_min: null, rs_pct_min: null, per_max: null, pbr_max: null, high52_gap_max_pct: null, macd_hist_min: null, strong_bull_min: null, stoch_k_min: null, stoch_k_max: null, atr_pct_min: null, atr_pct_max: null, kr_foreign_streak_min: null, kr_inst_streak_min: null, kr_foreign_5d_only: false, earn_beat_streak_min: null, short_pct_min: null, short_pct_max: null, theme_buzz_min: null, prev_turnover_krw_min: null, min_price_krw: null };
  const GUARD_NEW = { breadth_min_pct: null, earnings_block_before_d: 1, earnings_block_after_d: 1, disc_block_hours: 336, disc_block_cats: ['offering', 'insider_sell'], upper_limit_guard_pct: null, sector_cap_pct: null, reentry_cooldown_days: null, loss_streak_pause_cnt: null };
  const BUY_NEW = { sizing_mode: 'equal', risk_pct: null, min_cash_pct: null, split_buy: '1_full', split_gap_pct: null, weekdays: null, open_wait_min: null, close_cut_min: null, exec_freq: 'intraday_20s', entry_window_kr: null, rules: [] };
  const EXIT_NEW = { stop_mode: 'fixed', stop_atr_mult: null, stop_swing_days: null, sell_before_earnings: false, stale_hold_days: null, stale_min_pnl_pct: 0, max_hold_minutes: null, rules: [] };
  const NEW = { universe: UNI_NEW, guardrails: GUARD_NEW, buy: BUY_NEW, exit: EXIT_NEW };
  const BASE2 = { version: 2, markets: ['US'], sessions: { US: ['regular'] }, overnight: false,
    universe: { source: 'rule_us_pool', manual_tickers: [], pins: [], max_candidates: 15, max_watch_per_bot: 15, min_avg_turnover_20d: none3(), reg_change_min_pct: null, reg_turnover_usd_min: null, reg_turnover_usd_max: null, exclude_non_common_us: false, exclude_half_day_after: false, exclude_my_holdings: false, market_na: 'pass', row_missing: 'exclude', ...copy(UNI_NEW) },
    buy: { anchor: 'pullback_from_high', pullback_atr: 2.5, vwap_prefilter_open_pct: 3, limit_offset_pct: 0, order_near_pct: null, entry_window_ny: null, extended_slippage_bps: 40, max_positions: 5, max_positions_by_market: none3(), max_single_weight_pct: 20, max_weight_by_market: none3(), max_new_per_day_by_market: none3(),
      conditions: { above_ma20: false, above_ma50: false, rsi_min: null, rsi_max: null, high55_gap_max_pct: null, live_vol_ratio_min: null, above_ma120: false, ma120_rising: false, ret120_min_pct: null }, ...copy(BUY_NEW) },
    guardrails: { halt_loss_cap_pct: null, halt_worst_drop_pct: 50, halt_cap_scope: 'small_or_grade_c', big_loss_pause_pct: null, month_mdd_stop_pct: null, swap_loss_pct: null, index_drop_stop_pct: null, earnings_block: false, disclosure_block: false, ...copy(GUARD_NEW) },
    exit: { stop_loss_pct: null, stop_basis: 'touch', hard_stop_pct: null, vwap_loss: false, tp_mode: 'none', take_profit_pct: null, tp_stages: [], tp_retrace_pct: null, tp_atr_mult: null, trailing_activate_pct: null, trailing_stop_pct: null, max_hold_days: null, force_close_eod: false, ...copy(EXIT_NEW) }, trade_fill_enabled: false, fill_share: 1, dry_run: false };
  /* 프리셋: BASE2 에서 바뀌는 값만. krw = 시작금 */
  const PRESETS = { dip: { krw: 1500000, sessions: { US: ['after'] }, universe: { source: 'market_movers', max_candidates: 50, max_watch_per_bot: 50, reg_change_min_pct: 16, reg_turnover_usd_min: 200000, reg_turnover_usd_max: 5000000, exclude_non_common_us: true, exclude_half_day_after: true },
    buy: { anchor: 'regular_close', limit_offset_pct: -5, order_near_pct: 2, entry_window_ny: ['16:01', '17:15'], max_positions: 17, max_single_weight_pct: 6 }, exit: { stop_loss_pct: 20, tp_mode: 'single', take_profit_pct: 4, max_hold_days: 2 }, trade_fill_enabled: true, fill_share: 1 },
    night: { krw: 1500000, sessions: { US: ['overnight'] }, universe: { source: 'evening_movers', max_candidates: 50, max_watch_per_bot: 50, reg_change_min_pct: 20, reg_turnover_usd_min: 100000, exclude_non_common_us: true },
      buy: { anchor: 'extended_close', limit_offset_pct: -10, max_positions: 17, max_single_weight_pct: 6 }, exit: { stop_loss_pct: 20, tp_mode: 'single', take_profit_pct: 10, max_hold_days: 1 }, trade_fill_enabled: true, fill_share: 1 },
    kropen: { krw: 100000000, markets: ['KR'], sessions: { KR: ['regular'] }, universe: { source: 'kr_prev_surge', max_candidates: 5, reg_change_min_pct: 15, prev_turnover_krw_min: 3e10, min_price_krw: 1000 },
      buy: { anchor: 'kr_day_open', limit_offset_pct: -8, order_near_pct: 2, entry_window_kr: ['09:00', '09:15'], max_positions: 5, max_single_weight_pct: 20 }, exit: { stop_loss_pct: 20, tp_mode: 'single', take_profit_pct: 4, max_hold_minutes: 60, force_close_eod: true }, trade_fill_enabled: true, fill_share: 0.1 },
    lead: { krw: 100000000, markets: ['US', 'KR'], sessions: { US: ['regular'], KR: ['regular'] }, universe: { source: 'top_turnover', sort_by: 'rs_pct', rs_pct_min: 80, stage2_only: true, ma_aligned_only: true, exclude_leveraged_inverse: true },
      buy: { anchor: 'high20_break', limit_offset_pct: 1, max_positions: 8, max_single_weight_pct: 12 }, exit: { stop_loss_pct: 7, trailing_activate_pct: 15, trailing_stop_pct: 10 }, guardrails: { earnings_block: true } },
    scalp: { krw: 100000000, universe: { source: 'top_turnover', sort_by: 'momentum_score', cap_rank_max: 100, momentum_score_min: 60, ma_aligned_only: true },
      buy: { anchor: 'vwap', max_positions: 5, max_single_weight_pct: 20 }, exit: { stop_loss_pct: 2, tp_mode: 'single', take_profit_pct: 3, force_close_eod: true }, guardrails: { earnings_block: true, disclosure_block: true } },
    krpull: { krw: 100000000, markets: ['KR', 'KR_ETF'], sessions: { KR: ['regular'] }, universe: { source: 'top_turnover', sort_by: 'trend_score', cap_rank_max: 200, liq_grade_min: 'B' },
      buy: { anchor: 'pullback_from_high', pullback_atr: 2, max_positions: 8, max_single_weight_pct: 12 }, exit: { stop_loss_pct: 7, tp_mode: 'single', take_profit_pct: 12, max_hold_days: 15 }, guardrails: { upper_limit_guard_pct: 5 } } };
  function preset(k) {
    const { krw, ...p } = PRESETS[k], z = copy(BASE2);
    Object.entries(copy(p)).forEach(([n, v]) => { z[n] = v && typeof v === 'object' && n !== 'sessions' && !Array.isArray(v) ? { ...z[n], ...v } : v; });
    return z;
  }
  /* v1 → 같은 일을 하는 v2 */
  function up(c) {
    if (c.version === 2) { const z = copy(c); Object.entries(NEW).forEach(([g, D]) => { z[g] = { ...copy(D), ...z[g] }; }); return z; }
    const z = copy(BASE2), m = c.market, w = c.watchlist, e = c.entry;
    z.markets = [m]; z.sessions = { [m]: c.sessions.slice() };
    Object.assign(z.universe, { source: w.source, manual_tickers: w.manual_tickers.slice(), max_candidates: w.max_candidates }); z.universe.min_avg_turnover_20d[m] = w.min_avg_turnover_20d;
    ['anchor', 'pullback_atr', 'vwap_prefilter_open_pct', 'extended_slippage_bps'].forEach((k) => { z.buy[k] = e[k]; });
    z.buy.max_positions = e.max_slots; z.buy.max_single_weight_pct = e.slot_weight_pct;
    Object.assign(z.exit, c.exit, { tp_mode: c.exit.take_profit_pct == null ? 'none' : 'single' });
    ['trade_fill_enabled', 'fill_share', 'dry_run'].forEach((k) => { if (c[k] != null) z[k] = c[k]; });
    return z;
  }
  /* 기본값인 새 칸을 뺀 설정 (서버가 저장하는 모양) */
  function slim(z) {
    const o = copy(z);
    Object.entries(NEW).forEach(([g, D]) => Object.keys(D).forEach((k) => { if (JSON.stringify(o[g][k]) === JSON.stringify(D[k])) delete o[g][k]; }));
    return o;
  }
  const flat = (o) => JSON.stringify(o, (k, v) => v && typeof v === 'object' && !Array.isArray(v) ? Object.fromEntries(Object.keys(v).sort().map((x) => [x, v[x]])) : v);
  /* v2 → v1. v1 으로 적을 수 없으면 null */
  function down(z) {
    const m = z.markets[0], u = z.universe, e = z.buy, x = z.exit, c = copy(BASE);
    if (z.markets.length > 1 || m === 'KR_ETF') return null;
    c.market = m; c.sessions = z.sessions[m].slice();
    c.watchlist = { source: u.source, manual_tickers: u.manual_tickers.slice(), max_candidates: u.max_candidates, min_avg_turnover_20d: u.min_avg_turnover_20d[m] };
    Object.assign(c.entry, { anchor: e.anchor, pullback_atr: e.pullback_atr, vwap_prefilter_open_pct: e.vwap_prefilter_open_pct, extended_slippage_bps: e.extended_slippage_bps, max_slots: e.max_positions, slot_weight_pct: e.max_single_weight_pct });
    Object.keys(c.exit).forEach((k) => { c.exit[k] = x[k]; });
    if (z.trade_fill_enabled) c.trade_fill_enabled = true;
    if (z.fill_share !== 1) c.fill_share = z.fill_share;
    if (z.dry_run) c.dry_run = true;
    return u.max_candidates <= 15 && u.manual_tickers.length <= 15 && ['pullback_from_high', 'vwap'].includes(e.anchor) && flat(up(c)) === flat(z) ? c : null;
  }
  // [칸, 자리, 이름, 최소, 최대, 정수만, 비워도 됨, 프로]
  const tri = (key, path, name, lo, hi, whole) => MARKETS.map((m) => [`${key}_${m}`, `${path}.${m}`, `${name} (${MK[m]})`, lo, hi, whole, 1, 1]);
  const NUMS = [['max_candidates', 'universe.max_candidates', '감시 종목 수', 1, 50, 1], ...tri('turn', 'universe.min_avg_turnover_20d', '거래대금 하한', 0, 1e15), ['reg_change_min_pct', 'universe.reg_change_min_pct', '정규장 등락률 하한', -100, 1000, 0, 1, 1],
    ['reg_turnover_usd_min', 'universe.reg_turnover_usd_min', '하루 거래대금 하한', 0, 1e13, 0, 1, 1], ['reg_turnover_usd_max', 'universe.reg_turnover_usd_max', '하루 거래대금 상한', 0, 1e13, 0, 1, 1],
    ['pullback_atr', 'buy.pullback_atr', '눌림 폭', 0.1, 20], ['vwap_prefilter_open_pct', 'buy.vwap_prefilter_open_pct', '시가 대비 허용 범위', 0.1, 30], ['limit_offset_pct', 'buy.limit_offset_pct', '목표가 조정', -30, 30, 0, 0, 1],
    ['order_near_pct', 'buy.order_near_pct', '근접 주문', 0.1, 30, 0, 1, 1], ['rsi_min', 'buy.conditions.rsi_min', 'RSI 하한', 0, 100, 0, 1, 1], ['rsi_max', 'buy.conditions.rsi_max', 'RSI 상한', 0, 100, 0, 1, 1], ['high55_gap_max_pct', 'buy.conditions.high55_gap_max_pct', '55일 고가와의 거리', 0, 100, 0, 1, 1],
    ['live_vol_ratio_min', 'buy.conditions.live_vol_ratio_min', '거래량 배수', 0.1, 100, 0, 1, 1], ['ret120_min_pct', 'buy.conditions.ret120_min_pct', '120일 수익률', -100, 1000, 0, 1, 1],
    ['max_positions', 'buy.max_positions', '최대 보유 종목 수', 1, 20, 1], ['max_single_weight_pct', 'buy.max_single_weight_pct', '종목당 비중', 1, 100], ['extended_slippage_bps', 'buy.extended_slippage_bps', '장외 추가 하락 조건', 0, 500, 0, 0, 1],
    ...tri('pos', 'buy.max_positions_by_market', '시장별 최대 보유', 0, 20, 1), ...tri('wt', 'buy.max_weight_by_market', '시장별 종목당 비중', 1, 100), ...tri('new', 'buy.max_new_per_day_by_market', '하루 신규 매수', 0, 20, 1),
    ['stop_loss_pct', 'exit.stop_loss_pct', '손절', 0.1, 90, 0, 1], ['take_profit_pct', 'exit.take_profit_pct', '익절', 0.1, 1000, 0, 1], ['trailing_activate_pct', 'exit.trailing_activate_pct', '추적 익절 발동', 0, 1000, 0, 1, 1], ['trailing_stop_pct', 'exit.trailing_stop_pct', '추적 익절 폭', 0.1, 90, 0, 1, 1],
    ['max_hold_days', 'exit.max_hold_days', '최대 보유 거래일', 1, 250, 1, 1], ['max_hold_minutes', 'exit.max_hold_minutes', '최대 보유 시간(분)', 1, 390, 1, 1], ['index_drop_stop_pct', 'guardrails.index_drop_stop_pct', '지수 하락 매수 중단', 0.1, 30, 0, 1, 1], ['big_loss_pause_pct', 'guardrails.big_loss_pause_pct', '총자산 감소 매수 중단', 0.1, 100, 0, 1, 1],
    ['tp_retrace_pct', 'exit.tp_retrace_pct', '되돌림 비율', 1, 200, 0, 1, 1], ['tp_atr_mult', 'exit.tp_atr_mult', '변동폭 배수', 0.1, 20, 0, 1, 1], ['hard_stop_pct', 'exit.hard_stop_pct', '장중 비상 손절', 0.1, 90, 0, 1, 1], ['month_mdd_stop_pct', 'guardrails.month_mdd_stop_pct', '이번 달 낙폭 매수 중단', 0.1, 100, 0, 1, 1], ['swap_loss_pct', 'guardrails.swap_loss_pct', '종목 교체', 0.1, 90, 0, 1, 1],
    ['halt_loss_cap_pct', 'guardrails.halt_loss_cap_pct', '거래정지 손실 한도', 0.1, 100, 0, 1, 1], ['halt_worst_drop_pct', 'guardrails.halt_worst_drop_pct', '거래정지 뒤 하락 가정', 1, 100, 0, 0, 1], ['fill_share', 'fill_share', '체결량 중 내 몫', 0.01, 1, 0, 0, 1],
    ['cap_rank_max', 'universe.cap_rank_max', '시가총액 순위', 1, 2000, 1, 1, 1], ['momentum_score_min', 'universe.momentum_score_min', '모멘텀 점수 하한', 0, 100, 0, 1, 1], ['trend_score_min', 'universe.trend_score_min', '추세 점수 하한', 0, 100, 0, 1, 1], ['fundamental_score_min', 'universe.fundamental_score_min', '펀더멘털 점수 하한', 0, 100, 0, 1, 1],
    ['rs_pct_min', 'universe.rs_pct_min', '상대강도 하한', 0, 100, 0, 1, 1], ['per_max', 'universe.per_max', 'PER 상한', 0.1, 1000, 0, 1, 1], ['pbr_max', 'universe.pbr_max', 'PBR 상한', 0.1, 100, 0, 1, 1], ['high52_gap_max_pct', 'universe.high52_gap_max_pct', '52주 고가와의 거리', 0, 99, 0, 1, 1],
    ['macd_hist_min', 'universe.macd_hist_min', 'MACD 히스토그램 하한', -100, 100, 0, 1, 1], ['strong_bull_min', 'universe.strong_bull_min', '전일 양봉의 종가 위치', 0, 100, 0, 1, 1], ['stoch_k_min', 'universe.stoch_k_min', '스토캐스틱 하한', 0, 100, 0, 1, 1], ['stoch_k_max', 'universe.stoch_k_max', '스토캐스틱 상한', 0, 100, 0, 1, 1],
    ['atr_pct_min', 'universe.atr_pct_min', '하루 변동폭 하한', 0, 100, 0, 1, 1], ['atr_pct_max', 'universe.atr_pct_max', '하루 변동폭 상한', 0, 100, 0, 1, 1],
    ['kr_foreign_streak_min', 'universe.kr_foreign_streak_min', '외국인 연속 순매수 일수', 1, 20, 1, 1, 1], ['kr_inst_streak_min', 'universe.kr_inst_streak_min', '기관 연속 순매수 일수', 1, 20, 1, 1, 1], ['earn_beat_streak_min', 'universe.earn_beat_streak_min', '연속 어닝 서프라이즈 횟수', 1, 20, 1, 1, 1],
    ['short_pct_min', 'universe.short_pct_min', '공매도 비중 하한', 0, 100, 0, 1, 1], ['short_pct_max', 'universe.short_pct_max', '공매도 비중 상한', 0, 100, 0, 1, 1], ['theme_buzz_min', 'universe.theme_buzz_min', '테마 뉴스 건수 하한', 1, 100, 1, 1, 1], ['prev_turnover_krw_min', 'universe.prev_turnover_krw_min', '전일 거래대금 하한', 0, 1e15, 0, 1, 1], ['min_price_krw', 'universe.min_price_krw', '주가 하한', 0, 1e8, 0, 1, 1],
    ['breadth_min_pct', 'guardrails.breadth_min_pct', '시장 폭 하한', 1, 99, 0, 1, 1], ['earnings_block_before_d', 'guardrails.earnings_block_before_d', '실적 발표 전 일수', 0, 14, 1, 0, 1], ['earnings_block_after_d', 'guardrails.earnings_block_after_d', '실적 발표 뒤 일수', 0, 7, 1, 0, 1],
    ['disc_block_hours', 'guardrails.disc_block_hours', '악재 공시 시간', 1, 720, 1, 0, 1], ['upper_limit_guard_pct', 'guardrails.upper_limit_guard_pct', '상한가 근접', 0.1, 30, 0, 1, 1], ['sector_cap_pct', 'guardrails.sector_cap_pct', '섹터 비중 상한', 5, 100, 0, 1, 1],
    ['reentry_cooldown_days', 'guardrails.reentry_cooldown_days', '손실 매도 뒤 쉬는 거래일', 1, 60, 1, 1, 1], ['loss_streak_pause_cnt', 'guardrails.loss_streak_pause_cnt', '연속 손실 횟수', 1, 20, 1, 1, 1],
    ['risk_pct', 'buy.risk_pct', '종목당 위험', 0.1, 10, 0, 1, 1], ['min_cash_pct', 'buy.min_cash_pct', '최소 현금', 0, 90, 0, 1, 1], ['split_gap_pct', 'buy.split_gap_pct', '분할 간격', 0.5, 30, 0, 1, 1], ['open_wait_min', 'buy.open_wait_min', '개장 후 대기', 0, 120, 1, 1, 1], ['close_cut_min', 'buy.close_cut_min', '마감 전 중단', 0, 120, 1, 1, 1],
    ['stop_atr_mult', 'exit.stop_atr_mult', '손절 변동폭 배수', 0.5, 10, 0, 1], ['stop_swing_days', 'exit.stop_swing_days', '저점을 보는 거래일', 2, 30, 1, 1], ['stale_hold_days', 'exit.stale_hold_days', '정체 종목 경과 거래일', 1, 250, 1, 1, 1], ['stale_min_pnl_pct', 'exit.stale_min_pnl_pct', '정체 종목 기준 수익률', -50, 100, 0, 0, 1]];
  // [칸, 자리, 프로]
  const BOXES = [['exclude_my_holdings', 'universe.exclude_my_holdings', 1], ['exclude_non_common_us', 'universe.exclude_non_common_us', 1], ['exclude_half_day_after', 'universe.exclude_half_day_after', 1], ['force_close_eod', 'exit.force_close_eod'], ['dry_run', 'dry_run'],
    ['earnings_block', 'guardrails.earnings_block'], ['disclosure_block', 'guardrails.disclosure_block'], ['trade_fill_enabled', 'trade_fill_enabled', 1], ['vwap_loss', 'exit.vwap_loss', 1], ['sell_before_earnings', 'exit.sell_before_earnings', 1], ...['above_ma20', 'above_ma50', 'above_ma120', 'ma120_rising'].map((k) => [k, `buy.conditions.${k}`, 1]),
    ...['ma_aligned_only', 'stage2_only', 'bb_squeeze_only', 'profitable_only', 'exclude_leveraged_inverse', 'nxt_only', 'ma120_rising_only', 'golden_cross_only', 'kr_foreign_5d_only'].map((k) => [k, `universe.${k}`, 1])];
  const PRE = ['ma120_rising_only', 'golden_cross_only', 'macd_hist_min', 'strong_bull_min', 'stoch_k_min', 'stoch_k_max', 'atr_pct_min', 'atr_pct_max'];      // 전일 일봉 지표로 거르는 1단계 칸
  const KR_FLOW = ['kr_foreign_streak_min', 'kr_inst_streak_min', 'kr_foreign_5d_only'], FLOW = [...KR_FLOW, 'earn_beat_streak_min', 'short_pct_min', 'short_pct_max', 'theme_buzz_min'];      // 수급 · 실적 · 뉴스로 거르는 1단계 칸 (앞의 셋은 한국 주식만)
  const STAGES = [1, 2, 3], CATS = { offering: '유상증자', insider_sell: '내부자 매도', material_8k: '미국 주요 8-K', negative_any: '부정 공시 전체' }, SORT_BY = { turnover: '거래대금', total_score: '종합 점수', rs_pct: '상대강도', momentum_score: '모멘텀', trend_score: '추세', fundamental_score: '펀더멘털', quality_score: '퀄리티', upside_pct: '상승여력' };
  const MINE = ['sort_by', 'liq_grade_min', 'exclude_tickers', 'excluded_sectors', ...Object.keys(CATS).map((k) => `dc_${k}`), 'sizing_mode', 'split_buy', 'exec_freq', 'buy_rules', 'sell_rules', 'st1_move', 'st2_move', 'st3_move', ...DAYS.map((_, i) => `wd_${i}`)];      // NUMS · BOXES 밖의 새 칸
  const BASIC = ['sizing_mode', 'risk_pct', 'tp_retrace_pct', 'tp_atr_mult', 'st1_move', 'st2_move', 'st3_move'];      // 접히지 않는 칸
  const hours = (h) => h % 24 ? `${h}시간` : `${h / 24}일`, earnT = (b, a) => `실적 발표일 D-${b} ~ D+${a}`;
  const at = (z, p) => p.split('.').reduce((o, k) => o[k], z), set = (z, p, v) => { const k = p.split('.'), last = k.pop(); k.reduce((o, x) => o[x], z)[last] = v; };
  function toForm(c) {
    const z = up(c), f = { source: z.universe.source, anchor: z.buy.anchor, manual_tickers: z.universe.manual_tickers.join(', '), pins: z.universe.pins.join(', '), row_missing: z.universe.row_missing, win_from: (z.buy.entry_window_ny || [])[0] || '', win_to: (z.buy.entry_window_ny || [])[1] || '', wkr_from: (z.buy.entry_window_kr || [])[0] || '', wkr_to: (z.buy.entry_window_kr || [])[1] || '', tp_mode: z.exit.tp_mode === 'none' ? 'single' : z.exit.tp_mode, stop_close: z.exit.stop_basis === 'close', halt_all: z.guardrails.halt_cap_scope === 'all' };
    Object.assign(f, { sort_by: z.universe.sort_by, liq_grade_min: z.universe.liq_grade_min || '', exclude_tickers: z.universe.exclude_tickers.join(', '), excluded_sectors: z.universe.excluded_sectors.join('|') });
    Object.keys(CATS).forEach((k) => { f[`dc_${k}`] = z.guardrails.disc_block_cats.includes(k); });
    STAGES.forEach((i) => { const t = z.exit.tp_stages[i - 1]; f[`st${i}_pct`] = t ? String(t.pct) : ''; f[`st${i}_sell`] = t ? String(t.sell_pct) : ''; f[`st${i}_move`] = (t && t.move_stop) || 'none'; });
    Object.assign(f, { sizing_mode: z.buy.sizing_mode, split_buy: z.buy.split_buy, exec_freq: z.buy.exec_freq, stop_mode: z.exit.stop_mode, buy_rules: JSON.stringify(z.buy.rules), sell_rules: JSON.stringify(z.exit.rules) });
    DAYS.forEach((_, i) => { f[`wd_${i}`] = !z.buy.weekdays || z.buy.weekdays.includes(i); });
    MARKETS.forEach((m) => { f[`m_${m}`] = z.markets.includes(m); });
    Object.entries(SESS).forEach(([l, S0]) => S0.forEach((s) => { f[`s_${l}_${s}`] = z.sessions[l] ? z.sessions[l].includes(s) : s === 'regular'; }));
    NUMS.forEach(([k, p]) => { const v = at(z, p); f[k] = v == null ? '' : String(v); });
    BOXES.forEach(([k, p]) => { f[k] = at(z, p); });
    return f;
  }
  /* 지금 고른 값으로 쓰이는 칸 · 고를 수 없는 것 */
  function usage(f) {
    const markets = MARKETS.filter((m) => f[`m_${m}`]), has = (l) => markets.some((m) => land(m) === l), ses = {};
    ['US', 'KR'].filter(has).forEach((l) => { ses[l] = SESS[l].filter((s) => f[`s_${l}_${s}`]); });
    const ext = Object.values(ses).some((L) => L.some((s) => s !== 'regular')), day = DAY_ONLY.includes(f.anchor), up2 = UPWARD.includes(f.anchor), flat0 = f.anchor === 'vwap' || up2 || f.anchor === 'ma20_pullback', fixed = f.stop_mode === 'fixed', show = { manual_tickers: f.source === 'manual', max_candidates: f.source !== 'manual', pins: f.source !== 'manual', reg_change_min_pct: f.source !== 'manual',
      pullback_atr: f.anchor === 'pullback_from_high', vwap_prefilter_open_pct: f.anchor === 'vwap', extended_slippage_bps: ext && !up2, ses_US: has('US'), ses_KR: has('KR'), window: has('US'), window_kr: has('KR'), exclude_non_common_us: has('US'), exclude_half_day_after: has('US') && !!f.s_US_after, fill_share: !!f.trade_fill_enabled,
      reg_turnover_usd_min: has('US') && f.source !== 'manual', reg_turnover_usd_max: has('US') && f.source !== 'manual',
      order_near_pct: f.anchor !== 'vwap' && !up2, risk_pct: f.sizing_mode === 'atr_risk', split_gap_pct: f.split_buy !== '1_full', stop_loss_pct: fixed, stop_close: fixed, stop_atr_mult: f.stop_mode === 'atr', stop_swing_days: f.stop_mode === 'swing_low', stale_min_pnl_pct: String(f.stale_hold_days || '').trim() !== '',
       take_profit_pct: f.tp_mode === 'single', stages: f.tp_mode === 'fixed_stages', tp_retrace_pct: f.tp_mode === 'drop_retrace', tp_atr_mult: f.tp_mode === 'atr_mult', hard_stop_pct: fixed && !!f.stop_close, vwap_loss: f.anchor !== 'vwap', halt_worst_drop_pct: String(f.halt_loss_cap_pct || '').trim() !== '', halt_all: String(f.halt_loss_cap_pct || '').trim() !== '' };
    ['cap_rank_max', 'sectors', 'filters', 'scores', 'liq_grade_min', 'momentum_score_min', 'trend_score_min', 'fundamental_score_min', 'rs_pct_min', 'per_max', 'pbr_max', 'high52_gap_max_pct', 'ma_aligned_only', 'stage2_only', 'bb_squeeze_only', 'profitable_only', 'exclude_leveraged_inverse', 'pre', ...PRE, 'flow', ...FLOW].forEach((k) => { show[k] = f.source !== 'manual'; });
    KR_FLOW.forEach((k) => { show[k] = f.source !== 'manual' && markets.includes('KR'); });
    Object.assign(show, { sort_by: f.source !== 'manual' && !HOT.includes(f.source), nxt_only: f.source !== 'manual' && has('KR'), upper_limit_guard_pct: has('KR'), earn_days: !!f.earnings_block, earnings_block_before_d: !!f.earnings_block, earnings_block_after_d: !!f.earnings_block, disc_block_hours: !!f.disclosure_block, disc_cats: !!f.disclosure_block });
    ['prev_turnover_krw_min', 'min_price_krw'].forEach((k) => { show[k] = f.source !== 'manual' && has('KR'); });
    show.cutnote = !!f.trade_fill_enabled && String(f.max_hold_minutes || '').trim() !== '';
    if (HOT.includes(f.source)) show.pins = false;
    if (f.source === 'evening_movers') show.order_near_pct = show.window = show.extended_slippage_bps = show.vwap_loss = false;
    if (f.anchor === 'regular_close') show.extended_slippage_bps = false;
    MARKETS.forEach((m) => { show[`turn_${m}`] = show[`pos_${m}`] = show[`wt_${m}`] = show[`new_${m}`] = markets.includes(m); });
    return { markets, ses, ext, day, up: up2, flat: flat0, fixed, show, off: { day: ext, sessions: day, pool: markets.join() !== 'US' } };
  }
  const codes = (t) => [...new Set(String(t || '').toUpperCase().split(/[\s,]+/).filter(Boolean))];
  /* 입력칸 → 설정. 안 쓰는 칸은 예전 값(base)을 그대로 둔다. draft = 미리보기(매도 조건이 아직 없어도 됨). 틀리면 {error, field} */
  function toConfig(f, base = BASE, draft = false) {
    const u = usage(f), b = up(base), z = copy(b), bad = (error, field) => ({ error, field }), keep = (L) => L.filter((t) => u.markets.some((m) => land(m) === (/\.(KS|KQ)$/.test(t) ? 'KR' : 'US')));
    if (!u.markets.length) return bad('시장을 하나는 골라 주세요.', 'm_US');
    z.markets = u.markets; z.sessions = u.ses; z.universe.source = f.source; z.buy.anchor = f.anchor; z.universe.row_missing = f.row_missing;
    if ((f.source === 'market_movers') !== (f.anchor === 'regular_close')) return bad('본장 급등주와 정규장 종가 기준은 함께 골라야 합니다.', f.source === 'market_movers' ? 'anchor' : 'source');
    if (f.source === 'market_movers' && (u.markets.join() !== 'US' || !u.ses.US.includes('after'))) return bad('본장 급등주는 미국 애프터마켓만 쓸 수 있습니다.', 's_US_after');
    const eve = f.source === 'evening_movers', night = (u.ses.US || []).includes('overnight');
    if (eve ? f.anchor !== 'extended_close' || u.markets.join() !== 'US' || u.ses.US.join() !== 'overnight' : night) return bad('주간거래는 저녁 급등주 · 애프터장 마지막 값과 함께, 다른 거래 시간 없이 골라야 합니다.', eve && f.anchor !== 'extended_close' ? 'anchor' : 's_US_overnight');
    if (eve && !f.trade_fill_enabled) return bad('주간거래는 실제 체결량만큼만 체결을 켜야 합니다.', 'trade_fill_enabled');
    if ((f.source === 'kr_prev_surge') !== (f.anchor === 'kr_day_open')) return bad('전일 급등주와 당일 시가 기준은 함께 골라야 합니다.', f.source === 'kr_prev_surge' ? 'anchor' : 'source');
    if (f.source === 'kr_prev_surge' && u.markets.join() !== 'KR') return bad('전일 급등주는 한국만 고른 봇이 쓸 수 있습니다.', 'm_KR');
    const shut = Object.keys(u.ses).find((l) => !u.ses[l].length);
    if (shut) return bad('거래 시간을 하나는 골라 주세요.', `s_${shut}_regular`);
    if (u.day && u.ext) return bad(`${{ vwap: 'VWAP은', high20_break: '20일 고점 돌파는', high55_break: '55일 신고가 돌파는', orb_15m: '개장 15분 고가 돌파는', pivot_break: '피벗 돌파는', kr_day_open: '당일 시가 기준은' }[f.anchor]} 정규장에서만 쓸 수 있습니다.`, 'anchor');
    const wd = DAYS.map((_, i) => i).filter((i) => f[`wd_${i}`]);
    if (!wd.length) return bad('매수할 요일을 하나는 골라 주세요.', 'wd_0');
    Object.assign(z.buy, { sizing_mode: f.sizing_mode, split_buy: f.split_buy, exec_freq: f.exec_freq, weekdays: wd.length === 5 ? null : wd }); z.exit.stop_mode = f.stop_mode;
    for (const [k, g, name] of [['buy_rules', 'buy', '매수 조건식'], ['sell_rules', 'exit', '매도 조건식']]) {
      z[g].rules = JSON.parse(f[k] || '[]').map((r, i) => ({ ...r, op: i ? (r.op === 'OR' ? 'OR' : 'AND') : 'FIRST', val: String(r.val).trim() === '' ? NaN : Number(String(r.val).replace(/,/g, '')) }));
      if (z[g].rules.some((r) => !(Math.abs(r.val) <= 100000))) return bad(`${name}의 값을 숫자로 입력해 주세요.`, k);
    }
    if (f.source === 'rule_us_pool' && u.off.pool) return bad('미국 규칙 봇 후보는 미국만 고른 봇이 쓸 수 있습니다.', 'source');
    for (const [k, most] of [['manual_tickers', 50], ['pins', 15]]) {
      const L = codes(f[k]);
      if (!u.show[k]) { z.universe[k] = keep(b.universe[k]); continue; }
      if (k === 'manual_tickers' && !L.length) return bad('감시할 종목 코드를 입력해 주세요.', k);
      if (L.length > most) return bad(`종목은 ${most}개까지 넣을 수 있습니다.`, k);
      z.universe[k] = L;
    }
    const drop = codes(f.exclude_tickers), cats = Object.keys(CATS).filter((k) => f[`dc_${k}`]);
    if (drop.length > 50) return bad('제외할 종목은 50개까지 넣을 수 있습니다.', 'exclude_tickers');
    z.universe.exclude_tickers = drop;
    if (u.show.sort_by) z.universe.sort_by = f.sort_by;
    if (u.show.sectors) { z.universe.liq_grade_min = f.liq_grade_min || null; z.universe.excluded_sectors = f.excluded_sectors ? f.excluded_sectors.split('|') : []; }
    if (z.universe.excluded_sectors.length > 30) return bad('제외할 섹터는 30개까지 고를 수 있습니다.', 'liq_grade_min');
    if (u.show.disc_cats) { if (!cats.length) return bad('막을 악재 공시를 하나는 골라 주세요.', 'dc_offering'); z.guardrails.disc_block_cats = cats; }
    for (const [k, p, name, lo, hi, whole, blank] of NUMS) {
      const t = String(f[k] == null ? '' : f[k]).replace(/,/g, '').trim();
      if (u.show[k] === false) { set(z, p, /_(US|KR|KR_ETF)$/.test(k) ? null : at(b, p)); continue; }
      if (!t) { if (!blank) return bad(`${name} 값을 입력해 주세요.`, k); set(z, p, null); continue; }
      const x = Number(t);
      if (!isFinite(x) || x < lo || x > hi || (whole && x % 1)) return bad(`${name}: ${lo}~${hi.toLocaleString('ko-KR')} 사이의 ${whole ? '정수' : '숫자'}를 입력해 주세요.`, k);
      set(z, p, x);
    }
    BOXES.forEach(([k, p]) => { if (u.show[k] !== false) set(z, p, !!f[k]); });
    if (!u.show.order_near_pct) z.buy.order_near_pct = null;
    if (!u.show.vwap_loss) z.exit.vwap_loss = false;
    z.exit.stop_basis = u.fixed && f.stop_close ? 'close' : 'touch';
    if (u.show.halt_all) z.guardrails.halt_cap_scope = f.halt_all ? 'all' : 'small_or_grade_c';
    const n = f.source === 'manual' ? z.universe.manual_tickers.length : z.universe.max_candidates, n0 = b.universe.source === 'manual' ? b.universe.manual_tickers.length : b.universe.max_candidates;
    if (n !== n0) z.universe.max_watch_per_bot = Math.max(15, n);
    if (u.show.window) {
      if (!f.win_from !== !f.win_to || (f.win_from && !(f.win_from >= '04:00' && f.win_from < f.win_to && f.win_to <= '20:00'))) return bad('매수 시간은 뉴욕 04:00~20:00 안에서 시작과 끝을 모두 정해 주세요.', 'win_from');
      z.buy.entry_window_ny = f.win_from ? [f.win_from, f.win_to] : null;
    } else if (eve || f.source === 'kr_prev_surge') z.buy.entry_window_ny = null;
    if (u.show.window_kr) {
      if (!f.wkr_from !== !f.wkr_to || (f.wkr_from && !(f.wkr_from >= '09:00' && f.wkr_from < f.wkr_to && f.wkr_to <= '15:30'))) return bad('매수 시간은 한국 09:00~15:30 안에서 시작과 끝을 모두 정해 주세요.', 'wkr_from');
      z.buy.entry_window_kr = f.wkr_from ? [f.wkr_from, f.wkr_to] : null;
    } else z.buy.entry_window_kr = null;
    const { reg_turnover_usd_min: lo, reg_turnover_usd_max: hi } = z.universe, x = z.exit;
    if (lo != null && hi != null && lo > hi) return bad('하루 거래대금 하한이 상한보다 큽니다.', 'reg_turnover_usd_min');
    for (const [k, name] of [['stoch_k', '스토캐스틱'], ['atr_pct', '하루 변동폭'], ['short_pct', '공매도 비중']]) if (u.show.pre && z.universe[`${k}_min`] != null && z.universe[`${k}_max`] != null && z.universe[`${k}_min`] > z.universe[`${k}_max`]) return bad(`${name} 하한이 상한보다 큽니다.`, `${k}_min`);
    if (u.up && !(z.buy.limit_offset_pct > 0)) return bad('돌파(반등) 뒤 허용 폭은 0보다 커야 합니다.', 'limit_offset_pct');
    x.tp_mode = f.tp_mode === 'single' && x.take_profit_pct == null ? 'none' : f.tp_mode;
    if (u.show.stages) {
      x.tp_stages = [];
      for (const i of STAGES) {
        const [p, q] = ['pct', 'sell'].map((k) => String(f[`st${i}_${k}`] || '').trim());
        if (!p && !q) continue;
        const pct = Number(p), sell = Number(q), last = x.tp_stages[x.tp_stages.length - 1];
        if (!p || !(pct >= 0.1 && pct <= 1000) || (last && pct <= last.pct)) return bad(`${i}단계 익절은 앞 단계보다 큰 0.1~1,000 사이의 숫자여야 합니다.`, `st${i}_pct`);
        if (!q || !(sell >= 1 && sell <= 100) || x.tp_stages.reduce((n, t) => n + t.sell_pct, sell) > 100) return bad('나눠 파는 비율은 1~100 사이이고 모두 합쳐 100 이하여야 합니다.', `st${i}_sell`);
        x.tp_stages.push({ pct, sell_pct: sell, ...(f[`st${i}_move`] !== 'none' && { move_stop: f[`st${i}_move`] }) });
      }
      if (!x.tp_stages.length) return bad('나눠서 익절할 단계를 하나는 적어 주세요.', 'st1_pct');
    }
    if (x.tp_mode === 'drop_retrace' && u.flat) return bad('낙폭 되돌림 익절은 고점 눌림 · 종가 기준 매수에서만 쓸 수 있습니다.', 'tp_mode');
    const b2 = z.buy, gap = b2.split_gap_pct, worst = x.stop_basis === 'close' ? x.hard_stop_pct : x.stop_loss_pct;
    if (b2.sizing_mode === 'atr_risk' && b2.risk_pct == null) return bad('종목당 위험(총자산의 %)을 입력해 주세요.', 'risk_pct');
    if (b2.split_buy !== '1_full' && gap == null) return bad('분할 간격을 입력해 주세요.', 'split_gap_pct');
    if (['2_dip', '3_split'].includes(b2.split_buy) && u.fixed && worst != null && gap >= worst) return bad('내릴 때 나눠 사는 간격은 손절보다 작아야 합니다.', 'split_gap_pct');
    if (b2.split_buy === '2_pyramid' && x.tp_mode === 'single' && gap >= x.take_profit_pct) return bad('오를 때 나눠 사는 간격은 익절보다 작아야 합니다.', 'split_gap_pct');
    if (b2.exec_freq === 'close_only' && (f.anchor === 'regular_close' || Object.values(u.ses).some((L) => !L.includes('regular')) || b2.close_cut_min >= 15 || x.force_close_eod || x.max_hold_days === 1)) return bad('종가 1회 매수는 정규장을 켠 봇만 쓸 수 있고, 당일 청산이나 15분 이상의 마감 전 중단과 함께 쓸 수 없습니다.', 'exec_freq');
    if (x.stop_mode === 'atr' && x.stop_atr_mult == null) return bad('손절에 쓸 변동폭 배수를 입력해 주세요.', 'stop_atr_mult');
    if (x.stop_mode === 'swing_low' && x.stop_swing_days == null) x.stop_swing_days = 5;
    for (const [m, k] of [['drop_retrace', 'tp_retrace_pct'], ['atr_mult', 'tp_atr_mult']]) if (x.tp_mode === m && x[k] == null) return bad('익절 값을 입력해 주세요.', k);
    if (x.stop_basis === 'close' && !(x.stop_loss_pct != null && x.hard_stop_pct > x.stop_loss_pct)) return bad('종가 손절은 손절과 그보다 큰 장중 비상 손절을 함께 적어야 합니다.', x.stop_loss_pct == null ? 'stop_loss_pct' : 'hard_stop_pct');
    if (x.vwap_loss && Object.values(u.ses).some((L) => !L.includes('regular'))) return bad('VWAP 이탈 매도는 정규장을 켜야 쓸 수 있습니다.', 'vwap_loss');
    if (f.anchor === 'regular_close' && (x.force_close_eod || x.max_hold_days === 1)) return bad('장이 끝난 뒤에 사므로 당일 청산과 함께 쓸 수 없습니다.', x.force_close_eod ? 'force_close_eod' : 'max_hold_days');
    if (!draft && !x.force_close_eod && x.tp_mode === 'none' && u.fixed && !x.rules.length && ['stop_loss_pct', 'trailing_stop_pct', 'max_hold_days', 'max_hold_minutes', 'stale_hold_days'].every((k) => x[k] == null)) return bad('매도 조건을 하나 이상 입력해 주세요. (손절 · 익절 · 추적 익절 폭 · 보유 거래일 · 보유 시간 · 당일 청산)', 'stop_loss_pct');
    if (x.trailing_activate_pct != null && x.trailing_stop_pct == null) return bad('추적 익절 발동을 쓰려면 추적 익절 폭도 입력해 주세요.', 'trailing_stop_pct');
    return { config: (base.version === 1 && down(z)) || slim(z) };
  }
  /* 기본값과 다른 고급 설정의 이름들 (고급에서 기본 칸으로 나온 비중 방식 · 익절 방식은 뺌) */
  function proDiff(f) {
    const u = usage(f), d = toForm(BASE2), diff = (k) => u.show[k.startsWith('dc_') ? 'disc_cats' : k === 'excluded_sectors' ? 'sectors' : k.endsWith('_move') ? 'stages' : k === 'win_from' ? 'window' : k === 'wkr_from' ? 'window_kr' : k] !== false && String(f[k]) !== String(d[k]);
    return [...[...NUMS.filter((n) => n[7] && !BASIC.includes(n[0])), ...BOXES.filter((n) => n[2])].filter(([k]) => k === 'limit_offset_pct' && u.up ? Number(f[k]) !== 1 : diff(k)).map((x) => x[0]), ...['pins', 'row_missing', 'win_from', 'wkr_from', 'stop_close', 'halt_all', ...MINE].filter((k) => !BASIC.includes(k) && diff(k))];
  }
  const proCount = (f) => proDiff(f).length;

  // ── 입력 도움 (저장하는 값은 바꾸지 않음) ──────────────────────────────
  const val = (v) => { const t = String(v == null ? '' : v).replace(/,/g, '').trim(); return t === '' || !isFinite(t) ? null : Number(t); }, r1 = (v) => +v.toFixed(1);
  /* 1단계에 같은 칸이 있어 새 조건식 줄에서는 숨기는 지표 → [1단계 칸들, 방향(0 = 켜고 끄기 · 1 이상 · -1 이하 · 2 = 하한 칸과 상한 칸이 모두 있음), 최소, 최대, 1단계 이름, 정수만].
     IND 에는 그대로 두어 이미 저장한 조건식은 예전처럼 보이고 저장됨 */
  const LEGACY = { ma_align: [['ma_aligned_only'], 0, 0, 1, '이평 정배열'], ts_stage2_sqz: [['stage2_only', 'bb_squeeze_only'], 0, 0, 1, 'Stage 2 상승 추세 · 볼린저 스퀴즈'], trend_score: [['trend_score_min'], 1, 0, 100, '추세 점수 하한'],
    ts_rs_pct: [['rs_pct_min'], 1, 0, 100, '상대강도 하한'], high52_near: [['high52_gap_max_pct'], -1, 0, 99, '52주 고가에서 이 안쪽'],
    golden_cross: [['golden_cross_only'], 0, 0, 1, '최근 5일 골든크로스'], macd_gc: [['macd_hist_min'], 1, -100, 100, 'MACD 히스토그램 하한'], strong_bull: [['strong_bull_min'], 1, 0, 100, '전일 양봉의 종가 위치'], stoch_k: [['stoch_k_min', 'stoch_k_max'], 2, 0, 100, '스토캐스틱 %K'], atr_pct: [['atr_pct_min', 'atr_pct_max'], 2, 0, 100, '하루 평균 변동폭 %'],
    kr_foreign_streak: [['kr_foreign_streak_min'], 1, 1, 20, '외국인 연속 순매수 일수', 1], kr_inst_streak: [['kr_inst_streak_min'], 1, 1, 20, '기관 연속 순매수 일수', 1], kr_foreign_5d: [['kr_foreign_5d_only'], 0, 0, 1, '외국인 5일 순매수'], earn_beat_streak: [['earn_beat_streak_min'], 1, 1, 20, '연속 어닝 서프라이즈 횟수', 1],
    short_pct: [['short_pct_min', 'short_pct_max'], 2, 0, 100, '공매도 비중 %'], theme_buzz_24h: [['theme_buzz_min'], 1, 1, 100, '테마 뉴스 24시간 건수', 1] };
  const DAILY = ['golden_cross', 'macd_gc', 'strong_bull', 'stoch_k', 'atr_pct'];      // 이 가운데 전일 일봉 지표
  const LATE = ['kr_foreign_streak', 'kr_inst_streak', 'kr_foreign_5d', 'earn_beat_streak', 'short_pct', 'theme_buzz_24h'];      // 이 가운데 수급 · 실적 · 뉴스
  /* 조건식에 남아 있는 LEGACY 지표마다 1단계로 옮길 수 있는지 → [{ind, text, why(못 옮기는 까닭) | set(1단계 칸 값) · rules(남는 조건식)}].
     '또는' 묶음 모두에 똑같은 줄이 있을 때만 결과가 그대로: (가 그리고 나) 또는 (가 그리고 다) = 가 그리고 (나 또는 다) */
  function legacyMoves(f) {
    const L = JSON.parse(f.buy_rules || '[]'), G = [];
    L.forEach((r, i) => { if (!i || r.op === 'OR') G.push([]); G[G.length - 1].push(r); });
    return Object.keys(LEGACY).filter((k) => L.some((r) => r.ind === k)).map((k) => {
      const [cells0, way, lo, hi, name0, whole] = LEGACY[k], ups = ['>=', '>'], cell = (r) => { const v = val(r.val); return v == null || !whole ? v : r.cmp === '>' ? Math.floor(v) + 1 : Math.ceil(v); }, out = { ind: k, text: indOf('buy', k)[0] };
      const fits = (r) => { const v = cell(r); return r.ind === k && v != null && (way ? (way === 2 ? [...ups, '<=', '<'] : way > 0 ? ups : ['<=', '<']).includes(r.cmp) && v >= lo && v <= hi : r.cmp === '>=' ? v > 0 && v <= 1 : r.cmp === '>' && v >= 0 && v < 1); };
      const same = (a, b) => a.ind === b.ind && a.cmp === b.cmp && val(a.val) === val(b.val), good = L.filter(fits), one = good.find((r) => G.every((g) => g.some((x) => same(x, r))));
      if (f.source === 'manual') return { ...out, why: '직접 고른 종목은 1단계에서 거르지 않아 옮길 수 없습니다' };
      if (k.startsWith('kr_') && !f.m_KR) return { ...out, why: '1단계 수급 자료는 한국 주식에만 있어 옮길 수 없습니다' };
      if (k.startsWith('kr_') && f.m_KR_ETF) return { ...out, why: '한국 ETF는 1단계 수급 자료가 없어, 함께 고른 봇은 옮기지 않습니다' };
      if (!good.length) return { ...out, why: '비교 방향이나 값이 1단계 칸과 달라 옮길 수 없습니다' };
      if (!one) return { ...out, why: "모든 '또는' 묶음에 같은 조건이 있어야 옮길 수 있습니다" };
      const left = G.map((g) => g.filter((r) => !same(r, one)));
      if (G.length > 1 && left.some((g) => !g.length)) return { ...out, why: "이 조건만 있는 '또는' 묶음이 있어 옮길 수 없습니다" };
      const dir = way === 2 ? (ups.includes(one.cmp) ? 1 : -1) : way, cells = way === 2 ? [cells0[dir > 0 ? 0 : 1]] : cells0, name = way === 2 ? `${name0} ${dir > 0 ? '하한' : '상한'}` : name0;
      const v = cell(one), set1 = Object.fromEntries(cells.map((c) => { const old = val(f[c]); return [c, !dir ? true : String(old == null ? v : dir > 0 ? Math.max(old, v) : Math.min(old, v))]; }));
      return { ...out, to: dir ? `${name} ${set1[cells[0]]}` : name, set: set1, rules: JSON.stringify(left.flatMap((g, i) => g.map((r, j) => ({ ...r, op: j ? 'AND' : i ? 'OR' : 'FIRST' })))) };
    });
  }
  function legacyHtml(f) {
    const L = legacyMoves(f), go = L.some((x) => x.set), etf = f.m_KR_ETF && L.some((x) => x.set && x.ind === 'ma_align'), daily = L.filter((x) => x.set && DAILY.includes(x.ind)), late = L.filter((x) => x.set && LATE.includes(x.ind));
    const more = [daily.length && '전일 지표를 계산해 둔 종목(시장별 거래대금 상위 · 그날의 급등주) 밖은 자료 없음으로 봅니다', daily.some((x) => x.ind === 'atr_pct') && '하루 변동폭은 현재가 대신 전일 종가로 나눠 조금 다를 수 있습니다', late.length && '수급 · 실적 · 뉴스는 스크리너가 모아 둔 값으로 봐서, 모으지 않은 종목은 확인 전으로 빠집니다', late.length && f.m_KR_ETF && '한국 ETF는 이 자료로 거르지 않습니다', String(f.pins || '').trim() && '핀으로 정한 종목은 1단계에서 거르지 않습니다', etf && '한국 ETF는 1단계 정배열 자료가 없어 거르지 않습니다', f.row_missing === 'pass' && '자료가 없는 종목도 통과합니다'].filter(Boolean);
    return L.map((x) => `<div class="la-tip"><span><b>${esc(x.text)}</b> ${x.set ? `→ 1단계 ${esc(x.to)}` : esc(x.why)}</span>${x.set ? `<button type="button" class="ab-ghost-btn" data-move="${esc(x.ind)}">1단계로 옮기기</button>` : ''}</div>`).join('')
      + (go && more.length ? `<p class="la-foot">옮기면 ${esc(more.join(' · '))}.</p>` : '');
  }
  /* 추가 조건 칸과 조건식에 같은 지표가 함께 있는 것 */
  function dupes(f) {
    const has = new Set(JSON.parse(f.buy_rules || '[]').map((r) => r.ind)), on = (k) => val(f[k]) != null;
    return [[f.above_ma20, 'ma20_disp', '20일선'], [(on('rsi_min') && f.anchor !== 'rsi_bounce') || on('rsi_max'), 'rsi14', 'RSI'], [on('high55_gap_max_pct'), 'high55_break', '55일 고가'], [on('live_vol_ratio_min'), 'vol_ratio', '거래량 배수']].filter(([a, k]) => a && has.has(k)).map((x) => x[2]);
  }
  /* 변동성에 맞춘 비중의 어림값. 실행기(lab_runner _weight)와 같은 식: 종목당 위험 ÷ 손절까지의 폭, 종목당 · 시장별 상한까지만 */
  function sizeText(f) {
    if (f.sizing_mode !== 'atr_risk') return '';
    const risk = val(f.risk_pct), cap = val(f.max_single_weight_pct), ATR = 3, mul = val(f.stop_atr_mult), sl = val(f.stop_close ? f.hard_stop_pct : f.stop_loss_pct);
    if (!(risk > 0) || !(cap > 0)) return '종목당 위험을 적으면 예상 비중을 보여 줍니다.';
    if (f.stop_mode === 'atr' && !(mul > 0)) return '3단계에서 손절 배수를 적으면 예상 비중을 보여 줍니다.';
    const [width, from] = f.stop_mode === 'atr' ? [mul * ATR, `하루 변동폭이 ${ATR}%인 종목이면 `] : f.stop_mode === 'swing_low' ? [7, '최근 저점이 매수가보다 7% 아래인 종목이면 '] : sl > 0 ? [sl, ''] : [2 * ATR, `손절이 없어 변동폭의 2배로 계산 · 하루 변동폭이 ${ATR}%인 종목이면 `];
    const raw = risk / width * 100, by = usage(f).markets.map((m) => [m, Math.min(cap, val(f[`wt_${m}`]) || cap)]), one = by.every((x) => x[1] === by[0][1]), w = (c) => `약 ${r1(Math.min(raw, c))}%`, cut = by.some((x) => raw > x[1]);
    return `${from}손절 -${r1(width)}% 기준 ${one ? w(by.length ? by[0][1] : cap) : by.map(([m, c]) => `${MK[m]} ${w(c)}`).join(' · ')}${cut ? ` (계산값 ${r1(raw)}%, 상한까지만)` : ''}`;
  }
  function rrHtml(f) {
    const a = f.stop_mode === 'fixed' ? val(f.stop_loss_pct) : null, b = f.tp_mode === 'single' ? val(f.take_profit_pct) : null;
    if (!(a > 0 && b > 0)) return '';
    const w = Math.min(92, Math.max(8, a / (a + b) * 100));
    return `<div class="la-rr-t"><span class="ar-down">손절 -${a}%</span><b>손익비 1 : ${+(b / a).toFixed(2)}</b><span class="ar-up">익절 +${b}%</span></div><div class="la-rr-b" aria-hidden="true"><i class="is-lose" style="width:${w.toFixed(1)}%"></i><i class="is-win"></i></div>`;
  }
  const ANCHOR_S = { pullback_from_high: '고점 눌림', vwap: 'VWAP 눌림', ma20_pullback: '20일선 눌림', high20_break: '20일 돌파', high55_break: '55일 돌파', pivot_break: '피벗 돌파', orb_15m: '개장 15분 돌파', rsi_bounce: 'RSI 반등', regular_close: '정규장 종가', extended_close: '애프터장 마지막 값', kr_day_open: '당일 시가' };
  const FILTERS = ['cap_rank_max', 'liq_grade_min', 'rs_pct_min', 'momentum_score_min', 'trend_score_min', 'fundamental_score_min', 'per_max', 'pbr_max', 'high52_gap_max_pct', 'ma_aligned_only', 'stage2_only', 'bb_squeeze_only', 'profitable_only', 'exclude_leveraged_inverse', 'nxt_only', 'reg_change_min_pct', 'reg_turnover_usd_min', 'reg_turnover_usd_max', 'turn_US', 'turn_KR', 'turn_KR_ETF', 'excluded_sectors', 'exclude_non_common_us', 'prev_turnover_krw_min', 'min_price_krw', ...PRE, ...FLOW];
  const filterN = (f, u = usage(f)) => f.source === 'manual' ? 0 : FILTERS.filter((k) => u.show[k === 'excluded_sectors' ? 'sectors' : k] !== false && f[k] !== false && String(f[k] == null ? '' : f[k]).trim() !== '').length;
  /* 왼쪽 단계 목록에 보이는 지금 설정 한 줄씩 */
  function stepSums(f) {
    const u = usage(f), n = filterN(f, u), rules = (k) => JSON.parse(f[k] || '[]').length, v = (k) => val(f[k]), j = (...L) => L.filter(Boolean).join(' · ');
    const src = { rule_us_pool: '규칙 봇 후보', top_turnover: '거래대금 상위', market_movers: '본장 급등주', evening_movers: '저녁 급등주', kr_prev_surge: '전일 급등주', manual: `직접 고른 ${codes(f.manual_tickers).length}종목` }[f.source];
    const stop = f.stop_mode === 'atr' ? `손절 변동폭 ${f.stop_atr_mult || '?'}배` : f.stop_mode === 'swing_low' ? '저점 손절' : v('stop_loss_pct') != null && `손절 ${v('stop_loss_pct')}%`;
    const tp = f.tp_mode === 'single' ? v('take_profit_pct') != null && `익절 ${v('take_profit_pct')}%` : { fixed_stages: '나눠서 익절', drop_retrace: '되돌림 익절', atr_mult: '변동폭 익절' }[f.tp_mode];
    const halts = ['index_drop_stop_pct', 'big_loss_pause_pct', 'month_mdd_stop_pct', 'breadth_min_pct', 'loss_streak_pause_cnt', 'sector_cap_pct', 'reentry_cooldown_days', 'upper_limit_guard_pct', 'halt_loss_cap_pct'].filter((k) => u.show[k] !== false && v(k) != null).length;
    return { pool: j(u.markets.map((m) => MK[m]).join('+') || '시장 없음', src, n && `필터 ${n}`), buy: j(ANCHOR_S[f.anchor], `${f.max_positions || '?'}종목 × ${f.max_single_weight_pct || '?'}%`, f.sizing_mode === 'atr_risk' && '변동성 비중', rules('buy_rules') && `조건식 ${rules('buy_rules')}`),
      sell: j(stop, tp, v('trailing_stop_pct') != null && '추적 익절', f.force_close_eod ? '당일 청산' : v('max_hold_days') != null && `${v('max_hold_days')}거래일`, v('max_hold_minutes') != null && `${v('max_hold_minutes')}분`, rules('sell_rules') && `조건식 ${rules('sell_rules')}`) || '매도 조건 없음',
      guard: j(f.dry_run && '가상 매수', f.earnings_block && '실적 회피', f.disclosure_block && '공시 회피', f.trade_fill_enabled && '실제 체결량', halts && `한도 ${halts}`) || '기본값' };
  }
  function anchorNote(f) {
    const off = val(f.limit_offset_pct), at1 = off == null ? '정한 폭만큼 떨어진' : `${sign(off, '%', 1)}`;
    return { regular_close: `미국 정규장이 끝난 뒤 그날 종가의 ${at1} 가격에 지정가로 삽니다 (폭은 고급 설정의 목표가 조정). 그날 본장 급등주 · 애프터마켓과 늘 함께 쓰고, 조기 폐장일에는 사지 않습니다.${f.s_US_pre ? ' 프리마켓에서는 전날 종가를 이어 쓰므로, 매수 시간을 정했다면 프리마켓 시각도 들어가야 합니다.' : ''}`,
      kr_day_open: `한국 정규장이 열리면 그날 시가의 ${at1} 가격에 지정가로 삽니다 (폭은 고급 설정의 목표가 조정). 전일 급등주 · 한국 정규장과 늘 함께 쓰고, 등락률이 높은 순서로 감시 종목 수만큼만 봅니다. 시가는 첫 1분봉으로 확인하므로 주문은 9시 1분이 지나서 나갑니다.`,
      extended_close: `주간거래가 시작하는 뉴욕 20:00에 애프터장 마지막 값의 ${at1} 가격에 지정가를 겁니다 (폭은 고급 설정의 목표가 조정). 저녁 급등주 · 주간거래와 늘 함께 씁니다.`,
      rsi_bounce: `어제 RSI(14)가 ${val(f.rsi_min) || 30} 이하였다가 오늘 다시 넘어서면 삽니다. 반등 기준선은 고급 설정의 추가 조건에서 바꿉니다.` }[f.anchor] || '';
  }
  /* 1단계 조건에 쓸 자료가 얼마나 있는지. 서버가 주는 것은 전체 합계뿐이라 조건마다 나누지는 못함 */
  const preText = (q) => !q ? '' : `${q.ready ? '' : '전일 지표 준비 중 · 준비될 때까지 새로 사지 않습니다 · '}전일 지표 ${int(q.have)}/${int(q.total)}종목 (${Number(q.day.slice(5, 7))}월 ${Number(q.day.slice(8, 10))}일 마감 기준)`;
  const coverText = (f, p) => !filterN(f) ? '' : (f.row_missing === 'pass' ? `1단계 조건에 맞는 종목 ${int(p.matched)}개 (자료가 없는 종목도 포함)` : `1단계 조건에 맞는 종목 ${int(p.matched)}개 · 자료가 없어 빠진 종목 ${int(p.funnel.missing)}개`) + (p.funnel.unknown ? ` · 수급 · 실적 확인 전 ${int(p.funnel.unknown)}개` : '') + (p.prefilter ? ` · ${preText(p.prefilter)}` : '');

  // ── 미리보기 ──────────────────────────────────────────────────────────
  const pvSum = (p) => `조건 통과 ${int(p.matched)} · 감시 ${int(p.rows.length)}${p.funnel.missing ? ` · 자료 없음 ${int(p.funnel.missing)}` : ''}${p.funnel.unknown ? ` · 확인 전 ${int(p.funnel.unknown)}` : ''}`;
  /* 전체 후보 → 기본 · 전일 지표 → 수급 · 실적 → 감시 */
  function funnelHtml(p) {
    const q = p.funnel, step = (name, k, n, more) => `<li class="is-${k}"><span>${name}${more ? `<small>${more}</small>` : ''}</span><b>${int(n)}개</b><i style="width:${(n / Math.max(q.total, 1) * 100).toFixed(1)}%"></i></li>`;
    const unknown = q.unknown ? `확인 전 ${int(q.unknown)} ${p.missing > q.missing ? '제외' : '포함'}` : !q.flow && '조건 없음', late = q.late && `2단계 수급 · 실적까지 맞음 ${int(q.late.ok)}${q.late.unknown ? ` · 확인 전 ${int(q.late.unknown)}` : ''}`;
    return `<ul class="la-fn">${step('전체 후보', 'all', q.total)}${step('기본 · 전일 지표 통과', 'ok', q.after_daily, q.missing && `자료 없음 ${int(q.missing)}`)}${step('수급 · 실적 통과', 'flow', q.after_flow, unknown)}${step(`감시 (최대 ${int(p.limits.watch)})`, 'watch', q.watch, late)}</ul>`;
  }
  function previewHtml(p) {
    const L = p.limits, ms = Object.entries(L.by_market), many = ms.length > 1, per = (x) => `최대 ${int(x.positions)}종목 · 종목당 ${x.weight_pct}%${x.new_per_day == null ? '' : ` · 하루 신규 ${int(x.new_per_day)}종목`}`;
    const caps = many ? [`전체 최대 ${int(L.positions)}종목`, ...ms.map(([m, x]) => `${MK[m]} ${per(x)}`)] : [per({ ...ms[0][1], positions: L.positions })], e = p.breakeven;
    const halt = L.halt_weight_pct != null && ms.some(([, x]) => x.weight_pct > L.halt_weight_pct) ? `<li>소형주 · C등급은 종목당 ${+L.halt_weight_pct.toFixed(2)}%</li>` : '';
    const notes = [...caps.map((t) => `<li>${esc(t)}</li>`), halt, e ? `<li${e.warn ? ' class="la-bad"' : ''}>본전에 필요한 승률 ${plain(e.win_rate_pct, '%', 1)}${e.warn ? ' · 익절보다 손절이 커서 절반 넘게 이겨야 합니다' : ''}</li>` : '', p.dry_run_count ? `<li>가상 매수 ${int(p.dry_run_count)}건</li>` : '', p.prefilter ? `<li${p.prefilter.ready ? '' : ' class="la-bad"'}>${esc(preText(p.prefilter))}</li>` : '',
      p.pending.length ? `<li class="la-bad">아직 실행되지 않는 설정: ${esc(p.pending.join(' · '))} · 저장해도 매수하지 않습니다</li>` : ''].join('');
    const info = (x) => { const t = [x.sector_name, x.liq_grade && `유동성 ${x.liq_grade}`, num(x.score) != null && `${SORT_BY[x.score_by] || '점수'} ${+num(x.score).toFixed(1)}${x.score_by === 'upside_pct' ? '%' : ''}`].filter(Boolean).join(' · '); return t ? `<span class="la-pv-info">${esc(t)}</span>` : ''; };
    const rows = p.rows.map((x) => `<li class="la-pv${x.blocked ? ' is-off' : ''}"${x.blocked ? ` title="${esc(x.blocked)}: 매수하지 않음"` : ''}><span class="la-pv-n">${int(x.rank)}</span><span class="la-pv-id"><b>${esc(x.name)}</b><span class="la-pv-sub">${esc(x.ticker)}${x.badges.map((b) => `<span class="ar-badge la-b-${esc(b.kind)}">${esc(b.label)}</span>`).join('')}</span>${info(x)}</span>
      <span class="la-pv-px"><b>${money(x.price, x.market !== 'US')}</b><span class="${tone(x.change_pct)}">${x.change_pct == null ? '—' : sign(x.change_pct)}</span></span></li>`).join('');
    return `<h3 class="la-pv-t">지금 감시할 종목 <span>${int(p.rows.length)}${p.matched > p.rows.length ? ` / 조건에 맞는 ${int(p.matched)}` : ''}개</span></h3>${funnelHtml(p)}<ul class="la-pv-notes">${notes}</ul>${rows ? `<ol class="la-pv-list">${rows}</ol>` : empty('조건에 맞는 종목이 없습니다.')}
      ${rows ? `<p class="la-foot">가격은 ${p.price_at ? `${clock(p.price_at).slice(0, 5)} 기준` : '저장된 값'}${p.rows.some((x) => x.daily_price) ? ' · 등락률이 없는 종목은 하루 한 번 받은 가격' : ''}</p>` : ''}`;
  }

  // ── 받기 · 그리기 ─────────────────────────────────────────────────────
  async function api(path, method, body, base = API, limit = 0) {
    const o = { credentials: 'same-origin', method: method || 'GET', headers: {} }, stop = method && method !== 'GET' && !limit ? null : new AbortController();
    const t = stop && setTimeout(() => stop.abort(), limit || 20000);        // 멈춘 조회가 자동 갱신을 막지 않게
    if (stop) o.signal = stop.signal;
    if (body) { o.body = JSON.stringify(body); o.headers['Content-Type'] = 'application/json'; }
    let r, j;
    try { r = await fetch(base + path, o); j = await r.json().catch(() => null); } catch (e) { throw new Error('서버에 연결하지 못했습니다.'); } finally { clearTimeout(t); }
    if (!r.ok || !j) throw new Error((j && j.message) || `요청 실패 (${r.status})`);
    return j;
  }
  let toastT = null;
  function toast(msg) {
    const t = $('#arToast');
    if (!t) return;
    t.textContent = msg; t.hidden = false;
    clearTimeout(toastT);
    toastT = setTimeout(() => { t.hidden = true; }, 4000);
  }
  const FOCUS = 'a, button, input, select, summary', same = (n) => { const r = n.closest('[data-key]'); return n.getAttribute('href') || (r && r.dataset.key) || n.dataset.f || n.dataset.l || n.dataset.act || n.dataset.m || (n.matches('.la-sort') ? 'sort' : n.matches('summary') ? 'fold' : null); };
  function put(node, html) {                       // 바뀐 것만 다시 그림 (초점 · 표 스크롤 유지)
    if (node._html === html) return;
    const xs = [...node.querySelectorAll('.ar-table-wrap')].map((w) => [w.scrollLeft, w.scrollTop]), a = document.activeElement, had = a && a !== node && node.contains(a), at = had ? [...node.querySelectorAll(FOCUS)].indexOf(a) : -1, id = had && same(a);
    node._html = html; node.innerHTML = html;
    node.querySelectorAll('.ar-table-wrap').forEach((w, i) => { if (xs[i]) [w.scrollLeft, w.scrollTop] = xs[i]; });
    if (!had) return;
    const L = [...node.querySelectorAll(FOCUS)], n = id ? L.find((x) => same(x) === id) : L[at];
    if (n) n.focus({ preventScroll: true });
  }
  const TABS = { rule: [['hold', '보유'], ['trades', '체결내역'], ['rules', '규칙']], nocode: [['hold', '보유'], ['watch', '실시간 감시'], ['orders', '체결내역'], ['rules', '규칙']] };
  const hashKey = () => `r:${((window.location || {}).hash || '').slice(1)}`;                 // 알림 · 랭킹 링크 #hybrid → 그 봇
  const current = () => S.ov && botsOf(S.ov).find((b) => keyOf(b) === S.key);
  const visible = () => { const p = $('#abQuantPane'); return !!p && !p.hidden && !document.hidden; };

  function paintList() {
    put($('#laStatus'), statusHtml(S.ov.runner_enabled));
    put($('#laFilter'), chipsHtml(S.ov, S.filter));
    put($('#laList'), listHtml(S.ov, S.filter, S.key));
    $('#laLive').hidden = !!(S.ov.errs || []).length;
  }
  function paintDetail() {
    const b = current(), d = S.detail, tabs = $('#laTabs'), panel = $('#laPanel');
    if (!b) { put($('#laHead'), ''); put($('#laB1'), ''); tabs.hidden = true; $('#laTools').hidden = true; put(panel, empty('봇을 골라 주세요.')); return; }
    const rule = b.type === 'rule', tab = S.tab[b.type] || 'hold';
    const H = !d ? null : !rule ? { positions: d.positions, parts: [], orders: d.orders } : acctData(d.arena);
    put($('#laHead'), headHtml(S.ov, b));
    put($('#laB1'), rule ? ruleB1(S.ov, b, d) : nocodeB1(b, d));
    tabs.hidden = false;
    if (tabs.dataset.kind !== b.type) {
      tabs.dataset.kind = b.type;
      tabs.innerHTML = TABS[b.type].map(([k, n]) => `<button type="button" class="ar-subtab" role="tab" id="laTab-${k}" data-t="${k}" aria-controls="laPanel">${n} <span class="ar-subtab-n"></span></button>`).join('');
      tabs.classList.remove('tab-slide');
    }
    const count = !d ? {} : { hold: H.positions.length, trades: H.orders && H.orders.length, orders: H.orders && H.orders.length, watch: ((d.watch || {}).items || []).length };
    tabs.querySelectorAll('.ar-subtab').forEach((t) => {
      const on = t.dataset.t === tab, n = t.querySelector('.ar-subtab-n'), c = count[t.dataset.t] ? int(count[t.dataset.t]) : '';
      t.classList.toggle('active', on); t.setAttribute('aria-selected', String(on)); t.tabIndex = on ? 0 : -1;
      if (n.textContent !== c) n.textContent = c;
    });
    if (window.SAUi) window.SAUi.slideTabs(tabs);
    panel.setAttribute('aria-labelledby', `laTab-${tab}`);
    const tools = $('#laTools'), T = d && tab === 'hold' ? holdTools(H, S.pick[S.key], S.sort) : '';
    tools.hidden = !T; put(tools, T);
    if (!d) return;
    put(panel, { rules: () => rulesHtml(b), hold: () => rule ? ruleHold(d, totalOf(S.ov, b).eq, S.pick[S.key], S.sort) : holdHtml(d.positions, b.equity_krw, { sort: S.sort }), trades: () => ruleTrades(d),
      watch: () => watchHtml(d.watch, b), orders: () => ordersHtml(d.orders, d.journals) }[tab]());
  }

  // 차트: 선은 그대로 두고 값만 바꿈
  let chart = null, series = {}, drawn = [], span = '';
  function ensureChart() {
    const box = $('#laChart'), LC = window.LightweightCharts;
    if (chart || !LC) return chart;
    const look = window.SATheme.chart();
    chart = LC.createChart(box, { autoSize: true, layout: { background: { color: 'transparent' }, textColor: look.text, fontFamily: 'inherit' },
      grid: { vertLines: { visible: false }, horzLines: { color: look.grid } }, rightPriceScale: { borderVisible: false, entireTextOnly: true, scaleMargins: { top: 0.1, bottom: 0.14 } },
      timeScale: { borderVisible: false, tickMarkFormatter: (t) => { const [, m, d] = timeStr(t).split('-'); return `${+m}/${+d}`; } }, crosshair: { mode: 0 }, handleScroll: false, handleScale: false,
      ...(LC.TrackingModeExitMode ? { trackingMode: { exitMode: LC.TrackingModeExitMode.OnTouchEnd } } : {}),
      localization: { locale: 'ko-KR', timeFormatter: timeStr, priceFormatter: (v) => sign(v) } });
    chart.subscribeCrosshairMove(paintLegend);
    let w0 = 0;                                    // 폭이 바뀌거나 숨어 있던 탭이 보이면 전체 기간을 다시 펼침
    new ResizeObserver(() => { const w = box.clientWidth; if (w !== w0) { w0 = w; if (w) requestAnimationFrame(() => chart.timeScale().fitContent()); } }).observe(box);
    return chart;
  }
  const timeStr = (t) => typeof t === 'string' ? t : `${t.year}-${String(t.month).padStart(2, '0')}-${String(t.day).padStart(2, '0')}`;
  let hover = null;
  function paintLegend(p) {
    hover = p && p.time && p.seriesData ? p : null;
    $('#laLegend').querySelectorAll('[data-l]').forEach((n) => {
      const x = drawn.find((l) => l.id === n.dataset.l), at = hover && series[n.dataset.l] && hover.seriesData.get(series[n.dataset.l].s);
      n.querySelector('b').textContent = !x ? '' : hover ? sign(at && at.value) : sign(x.data[x.data.length - 1][1]);
    });
  }
  function paintChart() {
    if (!S.ov) return;
    const ch = ensureChart(), note = $('#laChartEmpty');
    drawn = linesOf(S.ov, S.filter, S.curves, S.days);
    put($('#laLegend'), legendHtml(drawn, S.hide, S.key));
    const ready = !!S.ov.today || S.ov.nocode_bots.length > 0 || !!(S.ov.errs || []).length || S.filter !== 'all';
    note.textContent = ch ? '아직 수익률 기록이 없습니다.' : '차트를 불러오지 못했습니다.';
    note.hidden = ch ? !!drawn.length || !ready : false;
    if (!ch) return;
    Object.keys(series).forEach((id) => { if (!drawn.some((x) => x.id === id)) { ch.removeSeries(series[id].s); delete series[id]; } });
    drawn.forEach((x) => {
      const z = series[x.id] || (series[x.id] = { s: ch.addLineSeries({ priceLineVisible: false, lastValueVisible: false }) }), sel = x.id === S.key;
      const look = { color: sel || x.dash ? x.color : `${x.color}b3`, lineWidth: sel ? 3 : x.dash || !S.key ? 2 : 1, lineStyle: x.dash, visible: !S.hide.has(x.id), pointMarkersVisible: x.data.length < 2 }, l = JSON.stringify(look), v = JSON.stringify(x.data);
      if (z.look !== l) { z.look = l; z.s.applyOptions(look); }
      if (z.v !== v) { z.v = v; z.s.setData(x.data.map(([time, value]) => ({ time, value }))); }
    });
    const now = `${S.days}|${drawn.map((x) => `${x.id}:${x.data[0][0]}:${x.data.length}`).join()}`;
    if (now !== span) { span = now; ch.timeScale().fitContent(); }
    paintLegend(hover);
  }
  const setCurve = (d) => { S.curves[d.agent.id] = { at: Date.now(), n: d.agent.attempt_no, pts: curveOf(d.stats && d.stats.series) }; };
  /* 목록 응답에는 지난 기록이 없어, 고르지 않은 봇의 선은 한 계좌씩 받아 5분 동안 씀 (마지막 점은 목록의 지금 수익률) */
  async function fillCurves() {
    if (S.filling || !S.ov) return;
    S.filling = true;
    try {
      for (const { id, attempt_no: n } of [...S.ov.nocode_bots, ...S.ov.rule_bots.flatMap((b) => acctsOf(S.ov, b))]) {
        const c = S.curves[id];
        if (!visible() || S.busy) break;
        if (c && c.n === n && Date.now() - c.at < CURVE_MS) continue;
        try { setCurve(await api(`/agents/${id}`)); paintChart(); } catch (e) { S.curves[id] = { pts: [], ...c, n, at: Date.now() - CURVE_MS + 60000 }; }
      }
    } finally { S.filling = false; }
  }
  function merge(agent) {                          // 상세 · 변경 응답의 최신 값을 목록에도
    if (!S.ov || !agent) return;
    const L = S.ov.nocode_bots, i = L.findIndex((b) => keyOf(b) === keyOf(agent));
    if (i >= 0) L[i] = { ...L[i], ...agent };
  }
  const repaint = () => { paintList(); paintDetail(); paintChart(); };
  /* quiet = 자동 갱신: 표시 없이 받고, 실패하면 지금 화면을 그대로 둠. 사용자가 고른 봇을 받는 중이면 끼어들지 않음 */
  async function loadDetail(quiet) {
    const b = current(), box = $('#laDetail');
    if (quiet && S.loud === S.seq && S.loud) return;
    const my = quiet ? S.seq : ++S.seq;
    if (!b) { S.detail = null; box.removeAttribute('aria-busy'); paintDetail(); return; }
    if (!quiet) { S.loud = my; box.setAttribute('aria-busy', 'true'); }
    const stale = () => my !== S.seq || S.key !== keyOf(b);
    try {
      if (b.type === 'rule') {
        const arena = await Promise.all(linked(S.ov, b).map((a) => a.id == null ? a : api(`/agents/${a.id}`).then((d) => ({ ...a, ...d.agent, stats: d.stats, market_value_krw: d.market_value_krw, realized_pnl_krw: d.realized_pnl_krw, raw: d, positions: d.positions, orders: d.orders, journals: d.journals }), (e) => ({ ...a, error: e.message }))));
        if (stale()) return;
        arena.forEach((a) => {                     // 최신 총자산 · 기록을 목록과 차트에도
          if (!a.raw) return;
          setCurve(a.raw);
          S.ov.arena = S.ov.arena.map((x) => x.id === a.id ? { ...x, ...a.raw.agent } : x);
          delete a.raw;
        });
        S.detail = { arena };
      } else {
        const d = await api(`/agents/${b.id}`);
        if (stale()) return;
        S.detail = d;
        merge(d.agent); setCurve(d);
        S.ov.runner_enabled = d.runner_enabled;
      }
      repaint();
    } catch (e) {
      if (!stale() && !quiet) { S.detail = null; put($('#laPanel'), empty(e.message)); }
    } finally { if (S.loud === my) { S.loud = 0; box.removeAttribute('aria-busy'); } }
  }
  async function loadOverview() {
    const my = ++S.ovSeq;
    const [arena, book] = await Promise.allSettled([api('/overview'), api('', 'GET', null, BOOK)]);
    if (my !== S.ovSeq) return;
    const old = S.ov || { runner_enabled: null, preview: true, today: null, rule_bots: [], nocode_bots: [], arena: [] }, a = arena.value, z = book.value;
    S.ov = { runner_enabled: a ? a.runner_enabled : old.runner_enabled, nocode_bots: a ? a.nocode_bots : old.nocode_bots, arena: a ? a.rule_bots : old.arena,
      preview: z ? z.preview : old.preview, today: z ? z.today : old.today, rule_bots: z ? z.bots.map((b) => ({ ...b, type: 'rule', preview: z.preview })) : old.rule_bots,
      errs: [!z && `규칙 봇: ${book.reason.message}`, !a && `커스텀: ${arena.reason.message}`].filter(Boolean) };
    if (!current()) { const f = botsOf(S.ov).find((b) => keyOf(b) === hashKey()) || botsOf(S.ov)[0]; S.key = f ? keyOf(f) : null; S.detail = null; }
    repaint();
    fillCurves();
  }
  const reload = async () => { await loadOverview(); await loadDetail(!!S.detail); };
  function select(key) {
    if (key === S.key) return;
    S.key = key; S.detail = null; S.hide.delete(key);
    put($('#laPanel'), '<div class="ab-muted">불러오는 중...</div>');
    repaint(); loadDetail();
  }
  /* 5초마다 목록과 고른 봇을 함께. 앞의 것이 안 끝났거나 바꾸는 중이면 건너뜀 */
  async function tick() {
    if (S.inFlight || S.busy || !visible()) return;
    S.inFlight = true;
    try {
      if (S.ov) await Promise.all([loadOverview(), S.loud ? null : loadDetail(!!S.detail)]); else await reload();
    } finally { S.inFlight = false; }
  }
  function poll() {                                // 실험실 탭이 보이는 동안만. 다시 보이면 바로 한 번
    const on = visible();
    if (on && !S.poll) { S.poll = setInterval(tick, POLL_MS); tick(); }
    if (!on && S.poll) { clearInterval(S.poll); S.poll = null; }
  }

  // ── 바꾸기 ────────────────────────────────────────────────────────────
  async function change(fn) {                      // 한 번에 하나만
    if (S.busy) return null;
    S.busy = true; S.seq++; S.ovSeq++; S.loud = 0;             // 먼저 보낸 조회가 바뀌기 전 값으로 덮지 않게
    try { return await fn(); } catch (e) { toast(e.message); return null; } finally { S.busy = false; $('#laDetail').removeAttribute('aria-busy'); }
  }
  async function toggle(input) {
    const id = +input.dataset.toggle, on = input.checked;
    input.disabled = true;
    const r = await change(() => api(`/agents/${id}`, 'PATCH', { is_enabled: on }));
    if (r) merge(r.agent); else input.checked = !on;
    input.disabled = false;
    $('#laHead')._html = null;                      // 스위치를 손으로 바꿨으니 다시 그림
    repaint();
    if (r) toast(on ? `${r.agent.name}: 켰습니다` : `${r.agent.name}: 껐습니다 (보유 종목 매도는 계속)`);
    if (r && S.key === `n:${id}`) loadDetail(true);
  }
  async function act(name) {
    const b = current();
    if (!b || b.type !== 'nocode' || S.busy) return;
    if (name === 'edit') { openForm(b); return; }
    if (name === 'delete') { openDel(b); return; }
    if (name === 'reset' && !window.confirm(`${b.name}의 보유 종목과 잔고를 초기화하고 ${b.attempt_no + 1}회차로 새로 시작할까요?`)) return;
    const r = await change(() => api(`/agents/${b.id}/${name}`, 'POST', {}));
    if (!r) return;
    if (name === 'clone') { S.key = `n:${r.agent.id}`; S.detail = null; if (S.filter === 'rule') S.filter = 'all'; }
    toast(name === 'clone' ? `${r.agent.name} 봇을 꺼진 채로 만들었습니다` : `${r.agent.attempt_no}회차로 새로 시작합니다`);
    await reload();
  }

  // ── 만들기 · 설정 모달 ────────────────────────────────────────────────
  let back = null, pvT = null, pvN = 0, anchorWas = '';
  const form = () => $('#laForm'), LEVEL = 'laLevel';
  const readForm = () => { const o = {}; [...form().elements].forEach((e) => { if (e.name) o[e.name] = e.type === 'checkbox' ? e.checked : e.value; }); return o; };
  function err(msg, field) {
    const e = $('#laErr');
    if ($('#laErrT').textContent !== (msg || '')) $('#laErrT').textContent = msg || '';
    S.bad = field || ''; $('#laErrGo').hidden = !field; e.hidden = !msg;
  }
  const paneOf = (field) => { const n = field && form().elements[field], p = n && n.closest('[id^="laPane_"]'); return p ? p.id.slice(7) : ''; };
  function formTab(k, focus) {
    $('#laFormTabs').querySelectorAll('[data-ft]').forEach((t) => { const on = t.dataset.ft === k; t.classList.toggle('active', on); t.setAttribute('aria-selected', String(on)); t.tabIndex = on ? 0 : -1; $(`#laPane_${t.dataset.ft}`).hidden = !on; if (on && focus) t.focus(); });
    $('.la-left').scrollTop = 0;
  }
  /* 간편 = 고급 설정을 접어 둠, 프로 = 모두 펼침. 접혀 있어도 단계마다 따로 펼칠 수 있음 */
  function level(v) {
    form().querySelectorAll('.la-adv').forEach((d) => { d.open = v === 'pro'; });
    $('#laLevel').querySelectorAll('[data-lv]').forEach((b) => { const on = b.dataset.lv === v; b.classList.toggle('active', on); b.setAttribute('aria-pressed', String(on)); });
    try { localStorage.setItem(LEVEL, v); } catch (e) { /* 저장 못 해도 됨 */ }
  }
  /* 그 칸이 있는 단계를 열고, 접힌 고급 설정을 펼치고, 가운데로 옮겨 잠깐 테두리를 보여 줌 */
  let hitT = null;
  function goto(field) {
    let n = field && form().elements[field];
    if (!n) return;
    const pane = paneOf(field), m = /^(buy|sell)_rules$/.exec(field);
    if (m) n = [...ruleBox(m[1]).querySelectorAll('[data-r="val"]')].find((x) => !(Math.abs(val(x.value) ?? NaN) <= 100000)) || ruleAdd(m[1]);
    sheet(false);
    if (pane) formTab(pane);
    const d = n.closest('details'), box = n.closest('.la-rl, label') || n;
    if (d) d.open = true;
    n.focus({ preventScroll: true }); box.scrollIntoView({ block: 'center' });
    form().querySelectorAll('.la-hit').forEach((x) => x.classList.remove('la-hit'));
    box.classList.add('la-hit'); clearTimeout(hitT); hitT = setTimeout(() => box.classList.remove('la-hit'), 2400);
  }
  /* 좁은 화면의 미리보기: 중간 폭은 오른쪽 서랍, 그보다 좁으면 바텀시트. 열린 동안 뒤쪽은 누를 수 없음 */
  const sheetOn = () => form().classList.contains('is-pv');
  function sheet(on) {
    if (on === sheetOn()) return;
    form().classList.toggle('is-pv', on); $('#laScrim').hidden = !on; $('#laPvBar').setAttribute('aria-expanded', String(on));
    form().querySelectorAll('.la-mhead, .la-rail, .la-left, .la-mfoot, #laErr, #laPvBar').forEach((x) => { x.inert = on; });
    if (on) $('#laPvClose').focus(); else $('#laPvBar').focus();
  }
  /* 저장할 수 없는 까닭 → [문구, 칸]. draft = 이름 · 시작금 · 매도 조건은 아직 안 봄 */
  function check(draft, f = readForm()) {
    const b = S.edit, z = toConfig(f, b ? b.strategy_config : BASE2, draft), krw = Number(String(f.initial_krw).replace(/,/g, ''));
    if (!draft && !b && !form().elements.name.value.trim()) return ['이름을 입력해 주세요.', 'name'];
    if (z.error) return [z.error, z.field];
    return !draft && !b && !(krw >= 1e6 && krw <= 1e10 && krw % 1 === 0) ? ['시작금은 100만~100억 원 사이의 정수여야 합니다.', 'initial_krw'] : ['', ''];
  }
  /* 글자를 칠 때마다 바뀌는 것: 단계 요약 · 빨간 점 · 계산기 · 안내. 빨간 점은 늘, 위쪽 오류 줄은 저장을 한 번 누른 뒤부터 */
  function live() {
    const f = readForm(), u = usage(f), sums = stepSums(f), [msg, field] = check(!S.tried, f), bad = paneOf(field), diff = proDiff(f), text = (id, t) => { const n = $(id); n.textContent = t; n.hidden = !t; };
    $('#laFormTabs').querySelectorAll('[data-ft]').forEach((t) => { const k = t.dataset.ft; $('[data-sum]', t).textContent = sums[k]; $('.la-dot', t).hidden = k !== bad; });
    if (S.tried) err(msg, field);
    form().querySelectorAll('.la-adv').forEach((d) => { const n = diff.filter((k) => { const x = form().elements[k]; return x && d.contains(x); }).length, c = $('[data-adv-n]', d); c.textContent = n ? `${n}개 바꿈` : ''; c.hidden = !n; });
    $('#laProN').textContent = diff.length; $('#laProN').hidden = !diff.length;
    text('#laSize', sizeText(f)); text('#laAnchorNote', anchorNote(f));
    const same = dupes(f);
    text('#laDup', same.length ? `${same.join(' · ')}: 추가 조건과 조건식에 모두 있습니다. 둘 다 맞아야 매수합니다.` : '');
    put($('#laRR'), rrHtml(f)); $('#laRR').hidden = !$('#laRR').innerHTML;
    put($('#laLegacy'), legacyHtml(f));
    $('#laRsiMinT').textContent = f.anchor === 'rsi_bounce' ? '반등 기준선 (RSI, 비우면 30)' : 'RSI 하한 (14일)';
    $('#laWeightT').textContent = f.sizing_mode === 'equal' ? '종목당 비중 (%, 1~100)' : '종목당 비중 상한 (%, 1~100)';
    $('#laNight').hidden = !(u.ses.US || []).includes('overnight'); $('#laNightGo').hidden = !!S.edit;
    const lose = u.fixed ? val(f.stop_loss_pct) : null, win = f.tp_mode === 'single' ? val(f.take_profit_pct) : null;
    text('#laRisk', lose > 0 && win > 0 && lose >= win * 2 ? `이기는 날이 많아도 한 번 손절(-${lose}%)하면 익절(+${win}%) ${+(lose / win).toFixed(1)}번 몫을 잃습니다.` : '');
  }
  function usePreset(k, label) {
    const F = form().elements;
    fill(toForm(preset(k)));
    F.initial_krw.value = PRESETS[k].krw.toLocaleString('ko-KR');
    if (!F.name.value.trim()) F.name.value = label;
    err(''); syncForm(); preview(0);
  }
  function moveLegacy(ind) {
    const x = legacyMoves(readForm()).find((q) => q.ind === ind), b = S.edit, F = form().elements;
    if (!x || !x.set || b && !window.confirm(`'${x.text}' 조건을 1단계 '${x.to}'(으)로 옮길까요?\n저장하면 매매한 적이 있는 봇은 보유 종목과 잔고가 초기화되고 ${b.attempt_no + 1}회차로 새로 시작합니다.`)) return;
    Object.entries(x.set).forEach(([k, v]) => { if (F[k].type === 'checkbox') F[k].checked = v; else F[k].value = v; });
    F.buy_rules.value = x.rules;
    syncForm(); preview(); toast(`1단계로 옮겼습니다: ${x.to}`); ruleAdd('buy').focus();
  }
  function syncForm() {
    const F = form().elements, u0 = usage(readForm());
    if (u0.off.pool && F.source.value === 'rule_us_pool') F.source.value = 'top_turnover';
    const f = readForm(), u = usage(f);
    Object.entries(u.show).forEach(([k, on]) => { const x = form().querySelector(`[data-for="${k}"]`); if (x) x.hidden = !on; });
    F.source.querySelector('[value="rule_us_pool"]').disabled = u.off.pool;
    DAY_ONLY.forEach((k) => { F.anchor.querySelector(`[value="${k}"]`).disabled = u.off.day && F.anchor.value !== k; });
    const eve = f.source === 'evening_movers';
    $('#laChgT').textContent = `${eve ? '애프터장' : f.source === 'kr_prev_surge' ? '전일' : '정규장'} 등락률 하한 (%)`;
    ['하한', '상한'].forEach((t, i) => { $(`#laUsd${i}`).textContent = `${eve ? '저녁(뉴욕 16~20시)' : '미국 하루'} 거래대금 ${t} (달러)`; });
    ['US_pre', 'US_after', 'KR_nxt'].forEach((k) => { const x = F[`s_${k}`]; x.disabled = u.off.sessions && !x.checked; });
    if (u.flat && F.tp_mode.value === 'drop_retrace') { F.tp_mode.value = 'single'; syncForm(); return; }
    F.tp_mode.querySelector('[value="drop_retrace"]').disabled = u.flat;
    $('#laOffset').textContent = f.anchor === 'rsi_bounce' ? '반등 뒤 허용 폭 (%)' : u.up ? '돌파 뒤 허용 폭 (%)' : f.anchor === 'ma20_pullback' ? '20일선 대비 지정가 (%)' : '목표가 조정 (%)';
    $('#laEarnT').textContent = u.show.earn_days && num(f.earnings_block_before_d) != null && num(f.earnings_block_after_d) != null ? earnT(f.earnings_block_before_d, f.earnings_block_after_d) : earnT(1, 1);
    $('#laDiscT').textContent = `최근 ${hours(num(u.show.disc_cats && f.disc_block_hours) || 336)} 악재 공시`;
    form().querySelectorAll('[data-set]').forEach((c) => { const [k, v] = c.dataset.set.split(':'), on = String(f[k]).trim() === v; c.classList.toggle('active', on); c.setAttribute('aria-pressed', String(on)); });
    paintSectors(f, u); paintRules('buy', f.buy_rules); paintRules('sell', f.sell_rules);
    live();
  }
  /* 제외 섹터: 이름은 서버 표에 있는 것 그대로. 이미 고른 이름은 표에서 사라졌어도 보여 줌 */
  let sectors = null;
  function paintSectors(f, u) {
    const got = f.excluded_sectors ? f.excluded_sectors.split('|') : [], all = [...new Set([...['US', 'KR'].filter((l) => u.ses[l]).flatMap((l) => (sectors || {})[l] || []), ...got])];
    put($('#laSectors'), all.map((n) => `<button type="button" class="ar-chip${got.includes(n) ? ' active' : ''}" data-m="${esc(n)}" aria-pressed="${got.includes(n)}">${esc(n)}</button>`).join('') || `<span class="ab-muted">${sectors ? '섹터 자료가 없습니다.' : '불러오는 중...'}</span>`);
  }
  // ── 조건식 ────────────────────────────────────────────────────────────
  /* 줄은 숨은 칸(buy_rules · sell_rules)의 JSON 이 원본. 줄 수가 바뀔 때만 다시 그려 입력하던 자리를 지킴 */
  const RULES_MAX = { buy: 8, sell: 6 }, ruleBox = (kind) => $(kind === 'buy' ? '#laBuyRules' : '#laSellRules'), ruleAdd = (kind) => $(kind === 'buy' ? '#laBuyAdd' : '#laSellAdd');
  function ruleRow(kind, r, i) {
    const opt = (v, t, on) => `<option value="${esc(v)}"${on ? ' selected' : ''}>${esc(t)}</option>`;
    return `<div class="la-rl la-rl-${kind}">${i ? `<div class="la-op" role="group" aria-label="앞 줄과 잇는 방법"><input type="hidden" data-r="op" value="${r.op === 'OR' ? 'OR' : 'AND'}" />${[['AND', '그리고'], ['OR', '또는']].map(([v, t]) => `<button type="button" data-op="${v}" aria-pressed="${(r.op === 'OR') === (v === 'OR')}">${t}</button>`).join('')}</div>` : '<span class="la-rl-1">조건</span>'}
      <select data-r="ind" aria-label="지표">${Object.entries(IND[kind]).filter(([, L]) => Object.keys(L).some((k) => k === r.ind || kind !== 'buy' || !LEGACY[k])).map(([g, L]) => `<optgroup label="${esc(g)}">${Object.entries(L).filter(([k]) => k === r.ind || kind !== 'buy' || !LEGACY[k]).map(([k, v]) => opt(k, v[0] + (kind === 'buy' && k === 'rsi14' ? ' · 전일 종가 기준' : ''), k === r.ind)).join('')}</optgroup>`).join('')}</select>
      <select data-r="cmp" aria-label="비교">${Object.entries(SIGN).map(([k, t]) => opt(k, t, k === r.cmp)).join('')}</select><input data-r="val" inputmode="decimal" aria-label="값" value="${esc(r.val)}" />
      ${kind === 'sell' ? `<select data-r="sell_pct" aria-label="매도 비율">${[100, 50, 30].map((p) => opt(String(p), `${p}% 매도`, p === Number(r.sell_pct))).join('')}</select>` : ''}<button type="button" class="ab-ghost-btn" data-rdel aria-label="${i + 1}번째 조건 삭제">삭제</button></div>`;
  }
  function paintRules(kind, raw) {
    const box = ruleBox(kind), L = JSON.parse(raw || '[]'), full = L.length >= RULES_MAX[kind];
    ruleAdd(kind).disabled = full;
    if (box.dataset.raw === raw) return;
    box.dataset.raw = raw; box.innerHTML = L.map((r, i) => ruleRow(kind, r, i)).join('');
  }
  const readRules = (kind) => [...ruleBox(kind).querySelectorAll('.la-rl')].map((n, i) => { const o = { op: 'FIRST' }; n.querySelectorAll('[data-r]').forEach((e) => { o[e.dataset.r] = e.dataset.r === 'sell_pct' ? Number(e.value) : e.value; }); if (!i) o.op = 'FIRST'; return o; });
  function setRules(kind, L, redraw) { const raw = JSON.stringify(L); form().elements[`${kind}_rules`].value = raw; if (!redraw) ruleBox(kind).dataset.raw = raw; }
  function bindRules(kind) {
    const box = ruleBox(kind);
    ['input', 'change'].forEach((ev) => box.addEventListener(ev, (e) => {
      if (e.target.dataset.r === 'ind' && ev === 'change') { const n = e.target.closest('.la-rl'), [, cmp, val] = indOf(kind, e.target.value); n.querySelector('[data-r="cmp"]').value = cmp; n.querySelector('[data-r="val"]').value = val; }
      setRules(kind, readRules(kind));
    }));
    const edit = (del1) => {
      const L = readRules(kind), k = Object.keys(Object.values(IND[kind])[0])[0], [, cmp, val] = indOf(kind, k);
      if (!del1) L.push({ op: L.length ? 'AND' : 'FIRST', ind: k, cmp, val, ...(kind === 'sell' && { sell_pct: 100 }) });
      else { L.splice([...box.children].indexOf(del1.closest('.la-rl')), 1); if (L[0]) L[0].op = 'FIRST'; }
      setRules(kind, L, true); syncForm(); preview();
      const to = del1 ? ruleAdd(kind) : box.querySelector('.la-rl:last-child [data-r="ind"]');
      if (to) to.focus();
    };
    ruleAdd(kind).addEventListener('click', () => edit(null));
    box.addEventListener('click', (e) => {
      const d = e.target.closest('[data-rdel]'), o = e.target.closest('[data-op]');
      if (d) edit(d);
      if (!o) return;
      const g = o.closest('.la-op');
      $('input', g).value = o.dataset.op; g.querySelectorAll('[data-op]').forEach((x) => x.setAttribute('aria-pressed', String(x === o)));
      setRules(kind, readRules(kind)); live(); preview();
    });
  }
  async function loadMeta() {
    if (sectors) return;
    try { sectors = (await api('/meta')).sectors; } catch (e) { return; }
    if (!$('#laModal').classList.contains('hidden')) syncForm();
  }
  const paintJson = (z) => { $('#laJson').textContent = z.error || JSON.stringify(z.config, null, 2); };
  // ── AI로 채우기 ───────────────────────────────────────────────────────
  let aiN = 0;
  function aiHtml(r) {
    return `${r.summary_1line ? `<p class="la-ai-sum">${esc(r.summary_1line)}</p>` : ''}${r.warnings.length ? `<ul class="la-ai-warn">${r.warnings.map((w) => `<li>${esc(w)}</li>`).join('')}</ul>` : ''}
      ${r.tweak_chips.length ? `<div class="ar-chips" role="group" aria-label="보정">${r.tweak_chips.map((c) => `<button type="button" class="ar-chip" data-tweak="${esc(c.prompt)}" title="${esc(c.prompt)}">${esc(c.label)}</button>`).join('')}</div>` : ''}`;
  }
  function aiBusy(on) {
    const go = $('#laAiGo');
    go.disabled = on; go.textContent = on ? '채우는 중' : '채우기';
    $('#laAi').toggleAttribute('aria-busy', on);
    $('#laAi').querySelectorAll('.ar-chip').forEach((c) => { c.disabled = on; });
  }
  function aiOut(html) { const o = $('#laAiOut'); o.innerHTML = html; o.hidden = !html; }
  function aiReset() { aiN++; aiBusy(false); aiOut(''); $('#laAiText').value = ''; }
  /* keep = 지금 폼의 설정을 바탕으로 고침 */
  async function aiFill(text, keep) {
    if ($('#laAiGo').disabled) return;
    const bad = (m) => aiOut(`<p class="la-ai-bad" role="alert">${esc(m)}</p>`);
    if (!text.trim()) { bad('전략을 적어 주세요.'); $('#laAiText').focus(); return; }
    const b = S.edit, body = { prompt: text.trim() }, n = ++aiN;
    if (keep) {
      const z = toConfig(readForm(), b ? b.strategy_config : BASE2, true);
      if (z.error) { bad(z.error); return; }
      body.current_config = z.config;
    }
    aiBusy(true);
    let r, msg = '';
    try { r = await api('/ai-draft', 'POST', body, API, 90000); } catch (e) { msg = e.message; }
    if (n !== aiN) return;                          // 그새 모달을 닫았거나 다른 봇을 열었음
    aiBusy(false);
    if (!r) { bad(msg); return; }
    const F = form().elements;
    fill(toForm(r.config));
    if (!b && r.initial_krw) F.initial_krw.value = r.initial_krw.toLocaleString('ko-KR');
    aiOut(aiHtml(r)); err(''); syncForm(); preview();
  }
  /* 저장하지 않고 후보만 다시 봄. 서버는 자기 DB 만 읽음 */
  function preview(wait = 350) {
    clearTimeout(pvT);
    const n = ++pvN, side = $('#laSide');
    pvT = setTimeout(async () => {
      const b = S.edit, z = toConfig(readForm(), b ? b.strategy_config : BASE2, true);
      paintJson(z);
      const cover = (t) => { $('#laCover').textContent = t; $('#laCover').hidden = !t; }, f = readForm();
      if (z.error) { side.removeAttribute('aria-busy'); cover(''); $('#laPvSum').textContent = z.error; put($('#laPreview'), `<h3 class="la-pv-t">지금 감시할 종목</h3>${empty(z.error)}<button type="button" class="ab-ghost-btn" data-goto="${esc(z.field)}">해당 칸으로 이동</button>`); return; }
      side.setAttribute('aria-busy', 'true');
      let html, sum = '미리보기를 받지 못했습니다', cov = '';
      try { const p = await api('/preview', 'POST', { strategy_config: z.config, ...(b ? { agent_id: b.id } : {}) }); html = previewHtml(p); sum = pvSum(p); cov = coverText(f, p); } catch (e) { html = `<h3 class="la-pv-t">지금 감시할 종목</h3>${empty(e.message)}`; }
      if (n !== pvN) return;                        // 그새 다시 바꿨으면 버림
      side.removeAttribute('aria-busy'); $('#laPvSum').textContent = sum; cover(cov); put($('#laPreview'), html);
    }, wait);
  }
  const fill = (v) => { const F = form().elements; Object.entries(v).forEach(([k, x]) => { if (F[k].type === 'checkbox') F[k].checked = x; else F[k].value = x; }); anchorWas = v.anchor; };
  function openForm(b) {
    let v;
    try { v = toForm(b ? b.strategy_config : BASE2); } catch (e) { toast('설정을 읽지 못해 수정할 수 없습니다. 새로 만들고 이 봇은 삭제해 주세요.'); return; }
    S.edit = b || null; S.tried = false; aiReset(); sheet(false);
    const F = form().elements;
    fill(v);
    F.name.value = b ? b.name : ''; F.name.disabled = !!b;
    F.initial_krw.value = '100,000,000';
    form().querySelector('[data-for="initial_krw"]').hidden = $('#laPreset').hidden = !!b;
    $('#laFormDel').hidden = !b; loadMeta();
    $('#laModalTitle').textContent = b ? '커스텀 수정' : '새 커스텀 만들기';
    $('#laSave').textContent = b ? '저장' : '만들기';
    $('#laEditNote').hidden = !b;
    if (b) $('#laNextRound').textContent = b.attempt_no + 1;
    let lv = 'easy';
    try { lv = localStorage.getItem(LEVEL) || lv; } catch (e) { /* 기본값 */ }
    level(lv === 'pro' ? 'pro' : 'easy'); formTab('pool'); err(''); syncForm();
    put($('#laPreview'), '<div class="ab-muted">불러오는 중...</div>');
    preview(0);
    back = document.activeElement;
    $('#laModal').classList.remove('hidden');
    $('.la-left').scrollTop = 0;
    (b ? $('#laTab_pool') : F.name).focus();
  }
  function closeForm() { sheet(false); clearTimeout(pvT); pvN++; aiN++; $('#laModal').classList.add('hidden'); if (back && back.isConnected) back.focus(); }
  async function save(e) {
    e.preventDefault();
    if (S.busy) return;
    S.tried = true;
    const [wrong, field] = check(false);
    live();
    if (wrong) { goto(field); return; }
    const f = readForm(), b = S.edit, z = toConfig(f, b ? b.strategy_config : BASE2), name = form().elements.name.value.trim(), krw = Number(String(f.initial_krw).replace(/,/g, ''));
    const btn = $('#laSave');
    btn.disabled = true;
    let msg = '';
    const r = await change(() => (b ? api(`/agents/${b.id}`, 'PATCH', { strategy_config: z.config }) : api('/agents', 'POST', { name, initial_krw: krw, strategy_config: z.config })).catch((x) => { msg = x.message; return null; }));
    btn.disabled = false;
    if (!r) { err(msg || '저장하지 못했습니다.'); return; }
    closeForm();
    S.key = `n:${r.agent.id}`; S.detail = null;
    if (S.filter === 'rule') S.filter = 'all';
    toast(!b ? `${r.agent.name} 봇을 만들었습니다` : r.reset ? `설정을 바꾸고 ${r.agent.attempt_no}회차로 새로 시작합니다` : '설정을 저장했습니다');
    await reload();
  }

  // ── 삭제 확인 ─────────────────────────────────────────────────────────
  let del = null;
  const delErr = (m) => { $('#laDelErr').textContent = m || ''; $('#laDelErr').hidden = !m; };
  function openDel(b) {
    const n = num(b.positions_count) || 0;
    del = b; delErr(n ? `보유 종목이 ${n}개 있습니다. ${b.is_enabled ? '봇을 끄고 ' : ''}초기화한 뒤 삭제해 주세요.` : '');
    $('#laDelOk').disabled = !!n;
    $('#laDelName').textContent = b.name;
    back = document.activeElement;
    $('#laDelModal').classList.remove('hidden');
    $('#laDelModal [data-close].ab-ghost-btn').focus();
  }
  function closeDel() { $('#laDelModal').classList.add('hidden'); if (back && back.isConnected) back.focus(); }
  function forget(id) {                             // 지운 봇을 화면의 모든 곳에서 뺌. 고른 봇이었으면 남은 첫 봇으로
    const key = `n:${id}`;
    S.ov.nocode_bots = S.ov.nocode_bots.filter((x) => x.id !== id);
    delete S.curves[id]; S.hide.delete(key);
    if (S.key !== key) { repaint(); return; }
    const f = botsOf(S.ov, S.filter)[0] || botsOf(S.ov)[0];
    S.key = f ? keyOf(f) : null; S.detail = null;
    put($('#laPanel'), '<div class="ab-muted">불러오는 중...</div>');
    repaint();
  }
  async function remove() {
    if (S.busy || !del) return;
    const { id, name } = del, ok = $('#laDelOk');
    ok.disabled = true; delErr('');
    let msg = '';
    const r = await change(() => api(`/agents/${id}`, 'DELETE').catch((e) => { msg = e.message; return null; }));
    ok.disabled = false;
    if (!r) { delErr(msg || '삭제하지 못했습니다.'); return; }
    closeDel(); forget(id);
    toast(`${name} 봇을 삭제했습니다`);
    await reload();
  }

  /* 모달 공통: 닫기 단추 · 바깥 누르기 · Esc · 초점을 안에 가둠 */
  function bindModal(m, close) {
    let down = null;                               // 입력칸에서 끌다가 바깥에서 떼도 닫히지 않게
    m.addEventListener('pointerdown', (e) => { down = e.target; });
    m.addEventListener('click', (e) => { if (e.target.closest('[data-close]') || (e.target === m && down === m)) close(); });
    m.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') { close(); return; }
      if (e.key !== 'Tab') return;
      const L = [...m.querySelectorAll('button, input, select, textarea, summary, [tabindex="0"]')].filter((x) => !x.disabled && x.offsetParent && x.tabIndex >= 0 && !x.closest('[inert]')), a = L[0], z = L[L.length - 1];
      if (e.shiftKey && document.activeElement === a) { e.preventDefault(); z.focus(); } else if (!e.shiftKey && document.activeElement === z) { e.preventDefault(); a.focus(); }
    });
  }
  function bind() {
    $('#laNew').addEventListener('click', () => openForm(null));
    $('#laFilter').addEventListener('click', (e) => { const c = e.target.closest('[data-f]'); if (c && S.ov) { S.filter = c.dataset.f; paintList(); paintChart(); } });
    $('#laList').addEventListener('click', (e) => { const r = e.target.closest('tr[data-key]'); if (r) select(r.dataset.key); });
    $('#laPeriod').addEventListener('click', (e) => {
      const p = e.target.closest('[data-p]');
      if (!p) return;
      S.days = +p.dataset.p;
      $('#laPeriod').querySelectorAll('[data-p]').forEach((x) => { x.classList.toggle('active', x === p); x.setAttribute('aria-pressed', String(x === p)); });
      paintChart();
    });
    $('#laLegend').addEventListener('click', (e) => { const l = e.target.closest('[data-l]'), id = l && l.dataset.l; if (id) { if (!S.hide.delete(id)) S.hide.add(id); paintChart(); } });
    $('#laHead').addEventListener('change', (e) => { if (e.target.dataset.toggle) toggle(e.target); });
    $('#laHead').addEventListener('click', (e) => { const b = e.target.closest('[data-act]'); if (b) act(b.dataset.act); });
    const pick = (t, focus) => { const b = current(); if (!t || !b) return; S.tab[b.type] = t.dataset.t; paintDetail(); if (focus) t.focus(); };
    $('#laTabs').addEventListener('click', (e) => pick(e.target.closest('.ar-subtab')));
    $('#laTabs').addEventListener('keydown', (e) => { const t = [...$('#laTabs').querySelectorAll('.ar-subtab')], i = t.indexOf(e.target), n = { ArrowRight: 1, ArrowLeft: t.length - 1 }[e.key]; if (n && i >= 0) { e.preventDefault(); pick(t[(i + n) % t.length], true); } });
    const view = () => { $('#laPanel').querySelectorAll('.la-scroll').forEach((w) => { w.scrollTop = 0; }); paintDetail(); };       // 고르면 맨 위부터
    $('#laTools').addEventListener('click', (e) => { const c = e.target.closest('[data-m]'); if (c) { S.pick[S.key] = c.dataset.m; view(); } });
    $('#laTools').addEventListener('change', (e) => { if (e.target.matches('.la-sort')) { S.sort = e.target.value; view(); } });
    window.addEventListener('hashchange', () => { if (S.ov && botsOf(S.ov).some((b) => keyOf(b) === hashKey())) select(hashKey()); });
    bindModal($('#laModal'), closeForm); bindModal($('#laDelModal'), closeDel);
    $('#laDelOk').addEventListener('click', remove);
    $('#laPreset').addEventListener('click', (e) => {
      const c = e.target.closest('[data-preset]');
      if (c) usePreset(c.dataset.preset, c.textContent.trim());
    });
    $('#laNightGo').addEventListener('click', () => usePreset('night', '주간거래 급락 줍기'));
    $('#laFormReset').addEventListener('click', () => { fill(toForm(BASE2)); aiOut(''); err(''); syncForm(); preview(0); });      // 이름 · 시작금은 그대로. 저장하기 전에는 봇이 바뀌지 않음
    $('#laFormDel').addEventListener('click', () => { const b = S.edit; if (!b || S.busy) return; closeForm(); openDel(b); });
    $('#laJsonBtn').addEventListener('click', () => { const on = $('#laJson').hidden; $('#laJson').hidden = !on; $('#laJsonBtn').setAttribute('aria-expanded', String(on)); });
    form().addEventListener('click', (e) => {
      const F = form().elements, c = e.target.closest('[data-set]'), q = e.target.closest('#laSectors [data-m]');
      if (c) { const [k, v] = c.dataset.set.split(':'); F[k].value = v; }
      if (q) { const L = F.excluded_sectors.value ? F.excluded_sectors.value.split('|') : [], n = q.dataset.m; F.excluded_sectors.value = (L.includes(n) ? L.filter((x) => x !== n) : [...L, n]).sort().join('|'); }
      if (c || q) { syncForm(); preview(); }
    });
    bindRules('buy'); bindRules('sell');
    const ask = () => aiFill($('#laAiText').value, !!S.edit || Object.entries(toForm(BASE2)).some(([k, v]) => String(readForm()[k]) !== String(v)));      // 손댄 폼이면 지금 설정도 함께 보냄. 새 전략인지 지금 설정을 고치는 말인지는 AI 가 가림
    $('#laAiGo').addEventListener('click', ask);
    $('#laAiText').addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); ask(); } });
    ['input', 'change'].forEach((k) => $('#laAi').addEventListener(k, (e) => e.stopPropagation()));      // 전략 글은 설정 칸이 아님
    $('#laAiEx').addEventListener('click', (e) => { const c = e.target.closest('.ar-chip'); if (c) { $('#laAiText').value = c.textContent; aiFill(c.textContent, false); } });
    $('#laAiOut').addEventListener('click', (e) => { const c = e.target.closest('[data-tweak]'); if (c) aiFill(c.dataset.tweak, true); });
    form().addEventListener('change', (e) => {
      const F = form().elements, x = F.limit_offset_pct;
      if (e.target === F.source && F.source.value === 'market_movers' || e.target === F.anchor && F.anchor.value === 'regular_close') {        // 둘은 늘 함께: 미국 애프터마켓
        F.source.value = 'market_movers'; F.anchor.value = 'regular_close'; F.m_US.checked = F.s_US_after.checked = true; F.m_KR.checked = F.m_KR_ETF.checked = false;
        F.s_US_overnight.checked = false;
      } else if (e.target === F.source && F.source.value === 'evening_movers' || e.target === F.anchor && F.anchor.value === 'extended_close' || e.target === F.s_US_overnight && F.s_US_overnight.checked) {      // 셋은 늘 함께: 미국 주간거래
        F.source.value = 'evening_movers'; F.anchor.value = 'extended_close'; F.m_US.checked = F.s_US_overnight.checked = F.trade_fill_enabled.checked = true;
        ['m_KR', 'm_KR_ETF', 's_US_regular', 's_US_pre', 's_US_after'].forEach((k) => { F[k].checked = false; });
      } else if (e.target === F.source && F.source.value === 'kr_prev_surge' || e.target === F.anchor && F.anchor.value === 'kr_day_open') {      // 둘은 늘 함께: 한국 정규장
        F.source.value = 'kr_prev_surge'; F.anchor.value = 'kr_day_open'; F.m_KR.checked = F.s_KR_regular.checked = true;
        ['m_US', 'm_KR_ETF', 's_KR_nxt', 's_US_overnight'].forEach((k) => { F[k].checked = false; });
      } else {
        if (e.target === F.source && [...CLOSES, 'kr_day_open'].includes(F.anchor.value) || /^s_US_/.test(e.target.name) && F.anchor.value === 'extended_close') F.anchor.value = 'pullback_from_high';
        if (e.target !== F.source && (e.target === F.anchor && HOT.includes(F.source.value) || /^s_US_/.test(e.target.name) && F.source.value === 'evening_movers')) F.source.value = 'top_turnover';
        if (F.s_US_overnight.checked && F.source.value !== 'evening_movers') { F.s_US_overnight.checked = false; if (!F.s_US_pre.checked && !F.s_US_after.checked) F.s_US_regular.checked = true; }
      }
      if (e.target === F.anchor || e.target === F.source || /^s_US_/.test(e.target.name)) {           // 가격 조정값은 매수 방식마다 뜻이 달라, 방식을 바꾸면 그 방식의 기본값으로
        const now = F.anchor.value;
        if (now !== anchorWas) x.value = UPWARD.includes(now) ? '1' : now === 'regular_close' ? '-5' : now === 'extended_close' ? '-10' : now === 'kr_day_open' ? '-8' : '0';
        anchorWas = now;
      }
      syncForm(); preview();
    });
    form().addEventListener('input', (e) => { live(); if (!['name', 'initial_krw'].includes(e.target.name)) preview(); });
    form().addEventListener('keydown', (e) => { if (e.key === 'Escape' && sheetOn()) { e.stopPropagation(); sheet(false); } });      // 시트가 열려 있으면 Esc 는 시트만 닫음
    $('#laPvBar').addEventListener('click', () => sheet(true)); $('#laPvClose').addEventListener('click', () => sheet(false)); $('#laScrim').addEventListener('click', () => sheet(false));
    window.addEventListener('resize', () => { if (sheetOn() && getComputedStyle($('#laPvClose')).display === 'none') sheet(false); });      // 넓어져 3단이 되면 뒤쪽을 다시 풀어 줌
    $('#laErrGo').addEventListener('click', () => goto(S.bad));
    $('#laPreview').addEventListener('click', (e) => { const g = e.target.closest('[data-goto]'); if (g) goto(g.dataset.goto); });
    $('#laLegacy').addEventListener('click', (e) => { const m = e.target.closest('[data-move]'); if (m) moveLegacy(m.dataset.move); });
    $('#laToPool').addEventListener('click', () => goto(form().elements.source.value === 'manual' ? 'source' : 'ma_aligned_only'));
    $('#laLevel').addEventListener('click', (e) => { const b = e.target.closest('[data-lv]'); if (b) level(b.dataset.lv); });
    const ft = $('#laFormTabs');
    ft.addEventListener('click', (e) => { const t = e.target.closest('[data-ft]'); if (t) formTab(t.dataset.ft); });
    ft.addEventListener('keydown', (e) => { const L = [...ft.querySelectorAll('[data-ft]')], i = L.indexOf(e.target), n = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: L.length - 1, ArrowUp: L.length - 1 }[e.key]; if (n && i >= 0) { e.preventDefault(); formTab(L[(i + n) % L.length].dataset.ft, true); } });
    form().addEventListener('submit', save);
    new MutationObserver(poll).observe($('#abQuantPane'), { attributes: true, attributeFilter: ['hidden'] });
    document.addEventListener('visibilitychange', poll);
    window.addEventListener('sa:themechange', () => {
      if (!S.ov) return;
      const look = window.SATheme.chart();
      if (chart) chart.applyOptions({ layout: { textColor: look.text }, grid: { horzLines: { color: look.grid } } });
      paintList(); paintDetail(); paintChart();
    });
    poll();
  }
  window.__labArena = { statusHtml, chipsHtml, listHtml, headHtml, ruleB1, nocodeB1, acctsOf, totalOf, ruleHold, ruleTrades, curveOf, linesOf, legendHtml, holdTools, TABS, rulesHtml, RULE_BOTS, linked, holdHtml, ordersHtml, stockCell, watchHtml, toForm, toConfig, usage, up, down, proCount, proDiff, LEGACY, legacyMoves, legacyHtml, dupes, sizeText, rrHtml, stepSums, anchorNote, coverText, previewHtml, NUMS, BOXES, BASE, BASE2, IND, ruleRow, PRESETS, preset, aiHtml, slim };
  if ($('#laRoot')) bind();
})();
