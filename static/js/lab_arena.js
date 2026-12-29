/* 실험실 통합 화면 (소유자 전용) — AI 아레나와 같은 배치: 위 = 봇 목록 · 누적 수익률 차트, 아래 = 고른 봇 상세. 권한은 서버가 다시 검사.
   아레나 계좌(/api/arena/v1/lab/*)가 있는 봇은 그 계좌 하나로만 보여 주고 규칙 장부(/api/bots/lab)는 접어 둔다. 계좌가 없는 규칙 봇은 장부 그대로 + '규칙 장부' 배지.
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

  // 규칙 봇: 시장 표시 · 장부 체결을 따라 하는 아레나 계좌
  const MKT = { 'us-lead': 'US', 'kr-small': 'KR', hybrid: 'KR+US', 'us-intraday': 'US', 'kr-intraday': 'KR' };
  const ARENA = { 'us-lead': ['lab-us-lead'], 'us-intraday': ['lab-us-day', 'lab-us-earn'], 'kr-intraday': ['lab-kr-day'] };
  const linked = (ov, b) => ov.preview ? [] : (ov.arena || []).filter((a) => (ARENA[b.id] || []).includes(a.key));
  /* 규칙 봇의 아레나 계좌. 하나라도 아직 없으면 [] → 규칙 장부로 보여 줌 */
  const acctsOf = (ov, b) => { const L = b.type === 'rule' ? linked(ov, b) : []; return L.every((a) => a.id != null && num(a.equity_krw) != null && num(a.arena_return_pct) != null) ? L : []; };
  const seedOf = (a) => num(a.equity_krw) / (1 + num(a.arena_return_pct) / 100);                 // 시작금
  /* 화면에 쓰는 평가자산 · 수익률. 계좌가 둘이면 합친 값 */
  function totalOf(ov, b) {
    if (b.type === 'nocode') return { eq: b.equity_krw, ret: b.return_pct };
    const L = acctsOf(ov, b);
    if (!L.length) return { eq: b.eq, ret: b.ret };
    const eq = L.reduce((z, a) => z + num(a.equity_krw), 0);
    return { eq, ret: L.length === 1 ? num(L[0].arena_return_pct) : (eq / L.reduce((z, a) => z + seedOf(a), 0) - 1) * 100 };
  }

  const S = { ov: null, filter: 'all', key: null, tab: {}, detail: null, seq: 0, ovSeq: 0, loud: 0, edit: null, busy: false, inFlight: false, poll: null,
    days: 0, hide: new Set(), curves: {}, filling: false, sort: 'mv', pick: {}, fold: false };       // sort · pick[봇] = 보유 표의 정렬 · 필터, fold = 규칙 장부 비교를 펼쳤는지

  // ── 목록 ──────────────────────────────────────────────────────────────
  const keyOf = (b) => b.type === 'nocode' ? `n:${b.id}` : `r:${b.id}`;
  const botsOf = (ov, f = 'all') => [...(f === 'nocode' ? [] : ov.rule_bots), ...(f === 'rule' ? [] : ov.nocode_bots)];
  const statusHtml = (on) => on == null ? '' : `<span class="la-pill${on ? ' is-on' : ''}" title="${on ? '커스텀 봇이 새로 사고팝니다' : 'LAB_RUNNER_ENABLED=0 · 새로 사지 않음, 보유 종목 매도는 계속'}">${on ? '가동 중' : '감시 전용'}</span>`;
  const chipsHtml = (ov, f) => [['all', '전체', botsOf(ov).length], ['rule', '정식 규칙', ov.rule_bots.length], ['nocode', '커스텀', ov.nocode_bots.length]]
    .map(([k, n, c]) => `<button type="button" class="ar-chip${k === f ? ' active' : ''}" data-f="${k}" aria-pressed="${k === f}">${n} (${c})</button>`).join('');
  const kind = (b) => b.type === 'nocode' ? '<span class="ar-badge la-kind la-kind-n">커스텀</span>' : '<span class="ar-badge la-kind">규칙</span>';
  const mkt = (b) => `<span class="ar-mkt">${esc(b.type === 'rule' ? MKT[b.id] : b.market)}</span>`;
  const badge = (t, live, tip = '') => `<span class="ar-badge ${live ? 'ar-st-approved' : 'ar-st-pending'}"${tip ? ` title="${esc(tip)}"` : ''}>${t}</span>`;
  const stateBadge = (b, runner) => b.type === 'rule' ? (b.preview ? badge('시험 중', 0, '예전 봇을 끄기 전의 장부 · 전환한 뒤에도 보유 · 현금 · 기록이 그대로 이어짐') : badge('가동 중', 1))
    : !b.is_enabled ? badge('꺼짐', 0, '새로 사지 않음 · 보유 종목 매도는 계속') : runner === false ? badge('감시 전용', 0, '새로 사지 않음 · 보유 종목 매도는 계속') : badge('가동 중', 1);
  const ledgerBadge = (ov, b) => b.type === 'rule' && !acctsOf(ov, b).length ? '<span class="ar-badge la-kind" title="아레나 계좌가 없어 규칙 장부의 계산 체결로 보여 주는 봇">규칙 장부</span>' : '';
  const NC = ['#a3e635', '#fb7185', '#c084fc', '#fde047', '#e7e5e4', '#fb923c'];                 // 커스텀 봇 선 색 (규칙 봇은 서버가 준 색)
  const colorOf = (ov, b) => b.type === 'nocode' ? NC[Math.max(0, ov.nocode_bots.findIndex((x) => x.id === b.id)) % NC.length] : /^#[0-9a-f]{6}$/i.test(b.color) ? b.color : '#8b949e';
  const dot = (c) => `<span class="ar-dot" style="background:${esc(c)}" aria-hidden="true"></span>`;
  function rowHtml(ov, b, sel) {
    const on = keyOf(b) === sel, { eq, ret } = totalOf(ov, b), st = stateBadge(b, ov.runner_enabled);
    return `<tr class="ar-row${on ? ' is-sel' : ''}" data-key="${esc(keyOf(b))}"><td><div class="ar-name"><div class="la-l1">${dot(colorOf(ov, b))}<button type="button" class="la-pick" title="${esc(b.name)}"${on ? ' aria-current="true"' : ''}>${esc(b.name)}</button></div><div class="la-l2">${kind(b)}${mkt(b)}${ledgerBadge(ov, b)}<span class="la-st-n">${st}</span></div></div></td>
      <td class="ar-num ${tone(ret)}">${sign(ret)}</td><td class="ar-num">${wonOf(eq)}</td><td class="ar-num la-st">${st}</td></tr>`;
  }
  function listHtml(ov, f, sel) {
    const L = botsOf(ov, f), bad = (ov.errs || []).map((t) => `<p class="la-foot">${esc(t)}</p>`).join('');
    return L.length ? `<table class="ar-table ar-board-table la-list"><thead><tr><th>봇</th><th class="ar-num">수익률</th><th class="ar-num">평가자산</th><th class="ar-num la-st">상태</th></tr></thead><tbody>${L.map((b) => rowHtml(ov, b, sel)).join('')}</tbody></table>${bad}`
      : bad || '<div class="ar-empty">아직 커스텀 봇이 없습니다.</div>';
  }

  // ── 누적 수익률 비교 ──────────────────────────────────────────────────
  const dayOf = (ts) => new Date((ts + 32400) * 1000).toISOString().slice(0, 10);               // 한국 날짜
  /* 커스텀 봇 기록 → [[날짜, %]]. 07:50 총자산은 전날 장까지의 결과라 전날에 놓아 규칙 봇 장부의 날짜와 맞춘다. 0% 출발점은 시작한 날의 전날 */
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
  const lineData = (ov, b, curves, today) => { const L = acctsOf(ov, b); return L.length ? withNow(acctCurve(L, curves), today, totalOf(ov, b).ret) : b.type === 'rule' ? from0(b, b.data) : withNow((curves[b.id] || {}).pts || [], today, b.return_pct); };
  function linesOf(ov, f, curves, days = 0) {
    const today = ov.today || dayOf(Date.now() / 1000), from = days ? dayOf(Date.parse(`${today}T00:00:00Z`) / 1000 - days * 86400) : '';
    const cutTo = (L) => (L || []).filter((p) => p[0] >= from && num(p[1]) != null);
    const L = botsOf(ov, f).map((b) => ({ id: keyOf(b), name: b.name, color: colorOf(ov, b), dash: 0, data: cutTo(lineData(ov, b, curves, today)) })).filter((x) => x.data.length);
    if (L.length) BENCH.forEach(([k, name, color, dash]) => {                                   // 지수는 규칙 봇 응답에 들어 있는 것 (반반 지수는 두 지수를 섞은 것이라 뺌)
      const all = ov.rule_bots.filter(({ index: x }) => x && String(x.name).startsWith(k) && !/반반/.test(x.name)).map((b) => cutTo(from0(b, b.index.data))).sort((a, b) => b.length - a.length);
      if (all.length && all[0].length) L.push({ id: `i:${k}`, name, color, dash, data: all[0] });
    });
    return L;
  }
  const legendHtml = (L, hide, sel) => L.map((x) => `<button type="button" class="ar-legend-item la-leg${x.id === sel ? ' is-sel' : ''}${hide.has(x.id) ? ' is-off' : ''}" data-l="${esc(x.id)}" aria-pressed="${!hide.has(x.id)}" title="누르면 선을 켜고 끕니다"><i style="--c:${esc(x.color)}"${x.dash ? ` class="${x.dash === 1 ? 'dash is-dot' : 'dash'}"` : ''} aria-hidden="true"></i>${esc(x.name)} <b></b></button>`).join('');

  // ── 정식 규칙 봇 상세 ─────────────────────────────────────────────────
  const GAP = '+ 는 아레나가 장부보다 불리하게 체결된 것 (비싸게 사거나 싸게 판 것)';
  const bps = (v) => sign(v, 'bps', 1);
  const empty = (t) => `<div class="ar-empty">${esc(t)}</div>`;
  const wonOf = (v) => num(v) == null ? '—' : `${int(v)}원`;
  function headHtml(ov, b) {
    const acts = b.type === 'rule' ? '' : `<div class="la-acts"><label class="la-switch" title="끄면 새로 사지 않습니다. 보유 종목 매도는 계속합니다"><span>${b.is_enabled ? 'ON' : 'OFF'}</span><input type="checkbox" role="switch" data-toggle="${esc(b.id)}" aria-label="${esc(b.name)} 켜기"${b.is_enabled ? ' checked' : ''} /><i aria-hidden="true"></i></label>
      <button type="button" class="ab-ghost-btn" data-act="clone">복제</button><button type="button" class="ab-ghost-btn" data-act="edit">수정</button><button type="button" class="ab-ghost-btn" data-act="reset">초기화</button><button type="button" class="ab-ghost-btn la-del" data-act="delete">삭제</button></div>`;
    return `<div class="la-title">${dot(colorOf(ov, b))}<h3 class="card-title">${esc(b.name)}</h3>${kind(b)}${mkt(b)}${ledgerBadge(ov, b)}${stateBadge(b, ov.runner_enabled)}${acts}</div><p class="ar-ins-strategy">${esc(b.type === 'rule' ? (RULE_BOTS[b.id] || {}).line || '' : summary(b).line)}</p>`;
  }
  /* 요약: 왼쪽 총 평가자산 · 비중, 오른쪽 지표. mix = {us, kr, cash} 원화 (아직 모르면 null) */
  function b1Html(eq, ret, meta, mix, kv) {
    const M = mix ? [['미국', mix.us, 'ar-mix-stock'], ['국내', mix.kr, 'la-mix-kr'], ['현금', mix.cash, 'la-mix-cash']] : [], sum = M.reduce((z, m) => z + Math.max(0, m[1]), 0), pc = (v) => Math.max(0, v) / sum * 100;
    return `<div class="ar-b1-panel"><div class="ar-b1-left"><div class="ar-b1-main"><div class="ar-b1-label">총 평가자산</div><div class="ar-b1-total">${wonOf(eq)}</div><div class="ar-b1-ret">수익률 <b class="${tone(ret)}">${sign(ret)}</b></div>${meta ? `<div class="ar-b1-meta">${meta}</div>` : ''}</div>
      ${sum > 0 ? `<div class="ar-mix"><div class="ar-mix-bar" aria-hidden="true">${M.filter((m) => m[1] > 0).map((m) => `<span class="ar-mix-seg ${m[2]}" style="width:${pc(m[1]).toFixed(2)}%"></span>`).join('')}</div><div class="ar-mix-legend">${M.map((m) => `<span class="ar-mix-key" title="${wonOf(m[1])}"><span class="ar-mix-sw ${m[2]}"></span>${m[0]} ${pc(m[1]).toFixed(1)}%</span>`).join('')}</div></div>` : ''}</div>
      <dl class="ar-b1-right">${kv.map(([k, v, c, tip]) => `<dt class="ar-b1-k"${tip ? ` title="${esc(tip)}"` : ''}>${k}</dt><dd class="ar-b1-v ${c || ''}">${v}</dd>`).join('')}</dl></div>`;
  }
  const partName = (a) => String(a.name || '').replace(/^실험실 (미국 |한국 )?/, '');
  const mixOf = (L, val, cash) => { const m = { us: 0, kr: 0, cash: 0 }; L.forEach((p) => { m[p.currency === 'USD' ? 'us' : 'kr'] += num(val(p)) || 0; }); m.cash = Math.max(0, cash == null ? 0 : cash(m)); return m; };
  const winOf = (st) => `${plain(st.win_rate_pct, '%', 1)}${st.trades_closed ? ` <span class="ar-b1-vs">청산 ${int(st.trades_closed)}건</span>` : ''}`;
  /* 규칙 봇: 아레나 계좌가 있으면 그 계좌(둘이면 합치고 오른쪽에 계좌마다), 없으면 장부 */
  function ruleB1(ov, b, d) {
    const L = acctsOf(ov, b), { eq, ret } = totalOf(ov, b);
    if (!L.length) {
      return b1Html((d && d.book || b).eq, ret, [b.start && `${esc(b.start)} 시작`, `보유 ${int(d ? d.book.positions.length : b.holds)}종목`].filter(Boolean).join(' · '), d ? mixOf(d.book.positions, (p) => p.value, () => num(d.book.cash) || 0) : null,
        [['MDD', plain(b.mdd), tone(b.mdd)], ['현금', d ? wonOf(d.book.cash) : '—']]);
    }
    const D = d ? d.arena.filter((a) => a.positions) : [], full = D.length === L.length, st = (a) => (D.find((x) => x.id === a.id) || {}).stats || {};
    const each = (f) => L.length === 1 ? f(L[0]) : L.map((a) => `<span class="la-each"><span class="ar-b1-vs">${esc(partName(a))}</span> ${f(a)}</span>`).join('');
    const sum = (k) => L.reduce((z, a) => z + (num(a[k]) || 0), 0);
    return b1Html(eq, ret, [L[0].start_date && `${esc(L[0].start_date)} 시작`, `보유 ${int(sum('positions_count'))}종목`].filter(Boolean).join(' · '), full ? mixOf(D.flatMap((a) => a.positions), (p) => p.market_value_krw, (m) => eq - m.us - m.kr) : null,
      [L.length > 1 && ['계좌별 수익률', each((a) => `<span class="${tone(a.arena_return_pct)}">${sign(a.arena_return_pct)}</span>`)], ['승률', each((a) => winOf(st(a)))], ['MDD', each((a) => `<span class="${tone(st(a).mdd_pct)}">${plain(st(a).mdd_pct)}</span>`)],
        ['보유 슬롯', each((a) => `${int(a.positions_count)} / ${int(a.max_slots)}`)]].filter(Boolean));
  }
  function nocodeB1(b, d) {
    const st = (d && d.stats) || {}, mix = d ? mixOf(d.positions, (p) => p.market_value_krw, (m) => (num(b.equity_krw) || 0) - m.us - m.kr) : null;
    return b1Html(b.equity_krw, b.return_pct, `${int(b.attempt_no)}회차 · 가동 ${int(b.active_days)}일 · 복제 ${int(b.clone_count)}개`, mix,
      [['승률', winOf(st)], ['MDD', plain(st.mdd_pct), tone(st.mdd_pct)], ['감시 종목 수', `${int(b.watch_count)}종목`], ['보유 슬롯', `${int(b.positions_count)} / ${int(b.max_slots)}`]]);
  }
  const diffsHtml = (rows) => rows && rows.length ? `<div class="ar-table-wrap"><table class="ar-table la-tbl"><thead><tr><th>날짜</th><th class="ar-num">장부</th><th class="ar-num">아레나</th><th class="ar-num" title="아레나 - 장부">격차</th>
      <th class="ar-num" title="${GAP}">체결가 괴리</th><th class="ar-num">체결 / 미체결</th><th class="ar-num">미체결률</th></tr></thead><tbody>${rows.map((r) => `<tr><td>${esc(r.trade_date)}</td><td class="ar-num ${tone(r.ledger_return_pct)}">${sign(r.ledger_return_pct)}</td>
      <td class="ar-num ${tone(r.arena_return_pct)}">${sign(r.arena_return_pct)}</td><td class="ar-num ${tone(r.return_gap_pct)}">${sign(r.return_gap_pct, '%p')}</td><td class="ar-num">${bps(r.avg_gap_bps)}</td>
      <td class="ar-num">${int(r.filled_count)} / ${int(r.unfilled_count)}</td><td class="ar-num">${plain(r.unfilled_pct)}</td></tr>`).join('')}</tbody></table></div>` : empty('아직 비교한 날이 없습니다.');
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
      const cells = [stockCell(p.ticker, p.name, ` · ${int(p.qty)}주${num(p.reserved) ? ` (매도대기 ${int(p.reserved)})` : ''}`) + line2(avg + more, 'ar-only-narrow ar-pos-aux'), line1(money(pr, kr)) + line2(avg),
        line1(wonOf(mv)) + line2(`비중 ${mv == null || !num(eq) ? '—' : `${(mv / num(eq) * 100).toFixed(1)}%`}<span class="ar-only-mid">${more}</span>`),
        line1(wonOf(mv), 'ar-only-narrow ar-pos-mv') + line1(gain(p.pnl), t) + line2(sign(p.ret), t)];
      return mode ? [...cells, [`<div${p.tip ? ` title="${esc(p.tip)}"` : ''}>${line1(last)}${sub ? line2(sub) : ''}</div>`, last === '직접 관리' || last === '—' ? 'ar-muted' : '']] : cells;
    }), 'la-scroll');
  }
  /* 아레나 계좌 · 커스텀 봇의 보유 */
  const holdHtml = (L, eq, o) => L && L.length ? posTable(L.map((p) => {
    const mv = num(p.market_value_krw), cost = num(p.cost_basis_krw) || 0, kr = p.currency === 'KRW', pnl = mv == null ? null : mv - cost;
    const tip = [['손절', p.stop_loss_price], ['추적 익절선', p.trailing_stop_price], ['추적 발동가', num(p.trailing_stop_price) == null ? p.trailing_activate_price : null], ['익절', p.take_profit_price], ['최고가', p.peak_price]].filter((x) => num(x[1]) != null).map(([k, v]) => `${k} ${money(v, kr)}`).join(' · ');
    return { ticker: p.ticker, name: p.name, part: p.part, currency: p.currency, qty: p.qty, reserved: p.reserved_qty, avg: p.avg_price ?? p.entry_price, price: p.price, mv, pnl, ret: pnl == null || !cost ? null : pnl / cost * 100, stop: p.stop_loss_price, trail: p.trailing_stop_price, since: num(p.opened_at) == null ? null : localDay(kr ? 'KR' : 'US', num(p.opened_at) * 1000), tip };
  }), eq, { custom: true, ...o }) : empty('보유 중인 종목이 없습니다.');

  /* 장부의 보유 · 매매. 몫이 둘인 봇은 몫마다 나눔 (서버가 준 part 이름 그대로) */
  const PART = { 한국: '한국 몫', 미국: '미국 몫' };
  function byPart(d, L, table, none) {
    if (!d.parts.length) return L.length ? table(L) : empty(none);
    return d.parts.map((p) => { const M = L.filter((x) => x.part === p.name);
      return `<section><h3 class="la-part">${esc(PART[p.name] || p.name)} <span title="봇 전체 수익률에 보탠 몫">보탠 수익률 <b class="${tone(p.pct)}">${sign(p.pct, '%p')}</b></span></h3>${M.length ? table(M) : empty(none)}</section>`; }).join('');
  }
  /* 장부의 보유: 손익 금액은 장부가 준 손익률(살 때 비용 포함)로 평가금액에서 되돌려 구함 */
  const toolsOf = (d) => {                          // 보유 필터: 두 시장을 함께 들면 시장, 한 시장에서 몫이 둘이면 몫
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
  const bookHold = (d, k, sort) => {
    const on = pickOf(d, k), add = d.parts.length ? `<p class="la-adds" title="봇 전체 수익률에 보탠 몫">보탠 수익률 ${d.parts.map((p) => `<span>${esc(p.name)} <b class="${tone(p.pct)}">${sign(p.pct, '%p')}</b></span>`).join('')}</p>` : '';
    return add + (d.positions.length ? posTable(d.positions.map((p) => { const v = num(p.value), r = num(p.ret);
      return { ticker: p.ticker, name: p.name, part: p.part, currency: p.currency, qty: p.shares, avg: p.avg, price: p.price, mv: v, pnl: v == null || r == null ? null : v - v / (1 + r / 100), ret: r, stop: p.stop_loss_price, trail: p.trailing_stop_price,
        since: p.since, tip: p.plan && p.plan !== '—' ? p.plan : '' }; }), d.eq, { sort, only: on && on[3] }) : empty('보유 중인 종목이 없습니다.'));
  };
  const RECENT = 30, more = (L) => L.length > RECENT ? `<p class="la-foot">최근 ${RECENT}건만 표시</p>` : '';
  const ORD = (a, z) => [['c-stock', a], ['c-side', '구분 · 상태'], ['c-px', '체결가 · 수량', 1], ['c-pnl', z, 1]];
  const sideOf = (sell) => ['매수', 'ar-up', '매도', 'ar-down'].slice(sell ? 2 : 0, sell ? 4 : 2);
  const bookTrades = (d) => byPart(d, d.trades, (L) => stackTable('ar-ord-table', ORD('종목 · 날짜', '손익률'), L.slice(0, RECENT).map((t) => {
    const sell = t.side === 'sell', [txt, c] = sideOf(sell), kr = t.currency === 'KRW', why = esc(t.why), amt = num(t.price) == null ? null : num(t.price) * num(t.shares);
    return [stockCell(t.ticker, t.name) + line2(`<span class="ar-only-narrow"><span class="${c}">${txt}</span> · </span>${esc(String(t.day).slice(2).replace(/-/g, '.'))}`) + line2(why, 'ar-only-narrow la-reason'),
      line1(txt, c) + line2(why, 'la-reason'), line1(`${money(t.price, kr)} × ${int(t.shares)}`) + line2(`체결금액 ${money(amt, kr)}`) + (sell ? line2(sign(t.ret), `ar-only-narrow ${tone(t.ret)}`) : ''), line1(sell ? sign(t.ret) : '—', sell ? tone(t.ret) : '')];
  })) + more(L), '최근 매매가 없습니다.');
  /* 규칙 장부 비교 (접어 둠): 계좌마다 괴리 요약 · 날짜별 표 */
  const compareHtml = (L) => L.map((a) => `<section>${L.length > 1 ? `<h4 class="la-part">${esc(partName(a))}</h4>` : ''}<p class="la-adds" title="전환한 날 직전 마감을 0% 로 본 값"><span>장부 수익률 <b class="${tone(a.ledger_return_pct)}">${sign(a.ledger_return_pct)}</b></span><span title="${GAP}">평균 체결가 괴리 <b>${bps(a.avg_gap_bps)}</b></span><span>미체결률 <b>${plain(a.unfilled_pct)}</b></span></p>${a.error ? empty(a.error) : diffsHtml(a.daily_diffs)}</section>`).join('');
  const foldHtml = (label, inner) => `<details class="la-fold"${S.fold ? ' open' : ''}><summary>${label}<svg class="fold-chev" viewBox="0 0 12 12" width="12" height="12" aria-hidden="true" focusable="false"><path d="M2.5 4.5L6 8l3.5-3.5" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg></summary>${inner}</details>`;
  /* 아레나 계좌의 보유 · 주문을 한 표로. 계좌가 둘이면 part = 계좌 이름 (필터에 씀) */
  function acctData(D) {
    const L = D.filter((a) => a.positions), many = D.length > 1;
    return { bad: D.filter((a) => a.error).map((a) => empty(`${partName(a)}: ${a.error}`)).join(''), parts: many ? D.map((a) => ({ name: partName(a) })) : [], positions: L.flatMap((a) => a.positions.map((p) => ({ ...p, part: many ? partName(a) : '' }))),
      orders: L.flatMap((a) => a.orders || []).sort((x, y) => (num(y.created_at) || 0) - (num(x.created_at) || 0)), journals: L.flatMap((a) => a.journals || []) };
  }
  /* 규칙 봇의 보유 · 체결내역. on = 아레나 계좌로 보여 줄지 */
  function ruleHold(d, on, eq, pick, sort) {
    if (!on) return bookHold(d.book, pick, sort);
    const A = acctData(d.arena), n = d.book.positions.length, f = pickOf(A, pick);
    const main = A.positions.length ? holdHtml(A.positions, eq, { custom: false, sort, only: f && f[3] }) : A.bad ? '' : empty(n ? '아레나 계좌에는 아직 보유 종목이 없습니다.' : '보유 중인 종목이 없습니다.');
    return A.bad + main + foldHtml(`규칙 장부 비교 보기 <span>장부 ${int(n)}종목</span>`, `${compareHtml(d.arena)}<section><h4 class="la-part">규칙 장부 보유</h4>${bookHold(d.book, '', sort)}</section>`);
  }
  function ruleTrades(d, on) {
    if (!on) return bookTrades(d.book);
    const A = acctData(d.arena);
    return A.bad + (A.bad && !A.orders.length ? '' : ordersHtml(A.orders, A.journals)) + foldHtml(`규칙 장부 체결 보기 <span>${int(d.book.trades_total)}건</span>`, bookTrades(d.book));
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
      ['1년 수익률(최근 한 달 제외) 상위 30% 가운데 매출 증가율 · 이익 개선 · 매출 가속 점수가 높은 순', '남는 돈으로 1년 수익률 상위 20% 종목의 짧은 급락을 매수', '장 마감 뒤 정하고 다음 거래일 시가에 매수'],
      ['20거래일마다 점검해 20위 밖이면 다음 거래일 시가에 교체', '새 실적에서 매출 증가율이 둔화하고 순이익이 줄면 점검일을 기다리지 않고 매도', '급락 매수분은 5일선을 회복하거나 5거래일이 지나면 매도'],
      ['가격 손절 없음 · 순위와 실적으로만 매도', '왕복 비용 0.20% 반영']]],
    small: ['조용한 소형주', [
      ['한국 보통주 시가총액 40억 원 이상 가운데 하위 20%, 20일 평균 거래대금 1억 원 이상, 상장 1년 이상', '20종목 · 종목당 5%'],
      ['최근 60거래일 변동성이 가장 큰 3분의 1을 뺀 뒤 시가총액이 작은 순', '하루 거래대금의 5%까지만 최대 20거래일에 나눠 매수', '시가가 상한가 근처(+29%)면 매수하지 않음'],
      ['120거래일(약 반년)마다 점검해 40위 밖이면 매도', '매도도 하루 거래대금의 5%까지 다 팔릴 때까지 나눠서'],
      ['가격 손절 없음 · 순위로만 매도', '왕복 비용 0.80% 반영']]],
    day: ['하루 보유', [
      ['미국 500위 안 1년 수익률 상위 20%, 거래대금이 급증한 종목, 실적 주도주 점수 상위 20종목', '최대 5종목 · 종목당 이 규칙 자금의 20%'],
      ['뉴욕 오후 3시 45분에 오늘 분봉과 일봉으로 점수를 한 번 매김', '예상 초과 수익이 왕복 비용의 2배 이상인 종목만 점수 순으로 매수'],
      ['다음 거래일 뉴욕 오전 10시에 모두 매도'],
      ['가격 손절 없음 · 하루만 보유', '맞는 종목이 없으면 현금 · 조기 폐장일에는 매수하지 않음', '왕복 비용 0.20% 반영']]],
    earn: ['실적 급등주', [
      ['미국 시가총액 1,000위 안, 20일 평균 거래대금 2,000만 달러 이상, 전 거래일 마감 뒤 실적을 공시한 회사', '최대 5종목 · 종목당 이 규칙 자금의 20%'],
      ['뉴욕 오전 10시에 전일 종가보다 10% 이상 오른 종목', '평소보다 거래대금이 많이 몰린 순으로 바로 매수'],
      ['산 날부터 20거래일 뒤 뉴욕 오후 3시 55분에 매도 (조기 폐장일은 오후 12시 55분)'],
      ['가격 손절 없음 · 기간으로만 매도', '맞는 종목이 없으면 현금', '왕복 비용 0.20% 반영']]],
    etf: ['한국 장중 ETF', [
      ['국내 지수 · 업종 · 테마 ETF 거래대금 상위 100개 (레버리지 · 인버스 · 채권 · 커버드콜 제외)', '최대 5종목 · 종목당 20%'],
      ['오후 1시부터 3시 10분까지 10분마다 점수를 매겨 예상 초과 수익이 왕복 비용보다 큰 ETF 매수', '1,000원 미만이거나 당일 29% 이상 오른 것, 이미 든 ETF 와 거의 같이 움직이는 것은 제외'],
      ['다음 거래일 오전 9시 30분에 모두 매도'],
      ['가격 손절 없음 · 하루만 보유', '맞는 ETF 가 없으면 현금', '왕복 비용 0.13% 반영']]] };
  const RULE_BOTS = { 'us-lead': { line: '실적이 빠르게 느는 미국 강세주 10종목을 20거래일마다 점검해 교체', rules: ['lead'] }, 'kr-small': { line: '변동성이 낮은 한국 초소형주 20종목을 약 반년마다 점검해 교체', rules: ['small'] },
    hybrid: { line: '실적 주도주와 조용한 소형주에 5천만 원씩 · 두 쪽의 돈은 서로 옮기지 않음', rules: ['lead', 'small'] }, 'us-intraday': { line: '하루 보유와 실적 급등주에 5천만 원씩 · 장중 점수와 실적 공시로 매매', rules: ['day', 'earn'] },
    'kr-intraday': { line: '오후에 점수가 높은 국내 ETF 를 사서 다음 거래일 오전 9시 30분에 매도', rules: ['etf'] } };
  const cardsHtml = (C) => `<div class="la-rules">${C.map((L, i) => `<article class="la-rule"><h4>${CARDS[i]}</h4><ul>${L.map((x) => `<li>${esc(x)}</li>`).join('')}</ul></article>`).join('')}</div>`;
  /* 커스텀 봇 설정 → 한 줄 요약 · 카드 네 장 */
  function summary(b) {
    const c = b.strategy_config;
    if (!c || !c.entry || !c.exit || !c.watchlist) return { line: '', cards: [] };
    const w = c.watchlist, e = c.entry, x = c.exit, kr = c.market === 'KR', has = (k) => num(x[k]) != null, vwap = e.anchor === 'vwap', ext = c.sessions.some((s) => s !== 'regular');
    const ses = `${kr ? '한국' : '미국'} ${c.sessions.map((s) => ({ regular: '정규장', pre: '프리마켓', after: '애프터마켓', nxt: 'NXT 장전 · 장후' }[s] || s)).join(' · ')}`;
    const src = w.source === 'manual' ? `직접 고른 ${w.manual_tickers.length}종목` : `${w.source === 'rule_us_pool' ? '미국 규칙 봇 후보' : '거래대금 상위'} ${int(w.max_candidates)}종목`;
    const trail = has('trailing_stop_pct') && `${num(x.trailing_activate_pct) ? `평단보다 ${x.trailing_activate_pct}% 오른 뒤부터 ` : ''}최고가에서 ${x.trailing_stop_pct}% 내리면 매도 (추적 익절)`;
    const out = [has('take_profit_pct') && `매수가보다 ${x.take_profit_pct}% 오르면 익절`, trail, x.force_close_eod ? '산 날 정규장 마감 전에 모두 매도' : has('max_hold_days') && `산 날 포함 ${int(x.max_hold_days)}거래일째 마감 전에 매도`].filter(Boolean);
    return { line: [ses, src, vwap ? 'VWAP 눌림 매수' : `고점 대비 변동폭 ${e.pullback_atr}배 눌림 매수`, has('stop_loss_pct') ? `손절 ${x.stop_loss_pct}%` : '가격 손절 없음'].join(' · '),
      cards: [[ses, src + (w.source === 'manual' ? `: ${w.manual_tickers.join(', ')}` : ''), num(w.min_avg_turnover_20d) ? `20일 평균 거래대금 ${kr ? `${int(w.min_avg_turnover_20d)}원` : `$${int(w.min_avg_turnover_20d)}`} 이상` : '', `최대 ${int(e.max_slots)}종목 · 종목당 ${e.slot_weight_pct}%`].filter(Boolean),
        [vwap ? '당일 VWAP 위에 있던 종목이 VWAP까지 내려오면 지정가 매수' : `최근 20거래일과 오늘의 고점에서 20일 평균 변동폭의 ${e.pullback_atr}배만큼 내려오면 지정가 매수`, vwap ? `시가에서 ±${e.vwap_prefilter_open_pct}% 안에 있는 종목만` : '', ext ? `정규장 밖에서는 목표가보다 ${+(e.extended_slippage_bps / 100).toFixed(2)}% 더 내려와야 매수` : '', '같은 종목은 하루에 한 번만 매수'].filter(Boolean),
        out.length ? out : ['익절 · 만기 조건 없음 · 손절로만 매도'],
        [has('stop_loss_pct') ? `매수가보다 ${x.stop_loss_pct}% 내리면 손절` : '가격 손절 없음', '봇을 끄면 새 매수만 멈추고 보유 종목 매도는 계속']] };
  }
  function rulesHtml(b) {
    if (b.type !== 'rule') { const C = summary(b).cards; return C.length ? cardsHtml(C) : empty('설정을 읽지 못했습니다.'); }
    const L = ((RULE_BOTS[b.id] || {}).rules || []).map((k) => RULES[k]);
    return L.map(([n, C]) => `<section>${L.length > 1 ? `<h3 class="la-part">${esc(n)} <span>5천만 원</span></h3>` : ''}${cardsHtml(C)}</section>`).join('') || empty('규칙 설명이 없습니다.');
  }

  // ── 커스텀 봇 상세 ──────────────────────────────────────────────────────
  const clock = (ts) => { const d = new Date(ts * 1000); return [d.getHours(), d.getMinutes(), d.getSeconds()].map((x) => String(x).padStart(2, '0')).join(':'); };
  function watchHtml(w, b) {
    const L = [...((w && w.items) || [])].sort((x, y) => (num(x.distance_pct) ?? 1e9) - (num(y.distance_pct) ?? 1e9)), kr = b.market === 'KR';
    if (!L.length) return empty(b.is_enabled ? '아직 감시 기록이 없습니다.' : '꺼진 봇은 감시하지 않습니다.');
    return `<p class="la-asof">${w.at ? `${clock(w.at)} 감시 기준` : ''}${w.dropped ? ` · 전체 감시 한도를 넘어 ${int(w.dropped)}종목 제외` : ''}</p>
      ${stackTable('la-watch', [['c-stock', '종목'], ['c-px', '현재가 · 목표가', 1], ['c-gap', '남은 거리 · 사유']], L.map((x) => { const d = num(x.distance_pct);
      return [stockCell(x.ticker, x.name), line1(money(x.price, kr)) + line2(`목표 ${money(x.target_price, kr)}`), line1(plain(d), d != null && d <= 0 ? 'la-near' : '') + line2(esc(x.reason), 'la-reason')]; }))}`;
  }

  // ── 설정 ↔ 입력칸 ─────────────────────────────────────────────────────
  const SESS = { US: ['regular', 'pre', 'after'], KR: ['regular', 'nxt'] };
  const BASE = { version: 1, market: 'US', sessions: ['regular'], watchlist: { source: 'rule_us_pool', manual_tickers: [], max_candidates: 15, min_avg_turnover_20d: null },
    entry: { order_type: 'LIMIT', anchor: 'pullback_from_high', pullback_atr: 2.5, vwap_prefilter_open_pct: 3, max_slots: 5, slot_weight_pct: 20, extended_slippage_bps: 40 },
    exit: { stop_loss_pct: null, take_profit_pct: null, trailing_activate_pct: null, trailing_stop_pct: null, max_hold_days: null, force_close_eod: false } };
  const EXITS = ['stop_loss_pct', 'take_profit_pct', 'trailing_activate_pct', 'trailing_stop_pct', 'max_hold_days'];
  // [칸, 묶음, 이름, 최소, 최대, 정수만, 비워도 됨]
  const NUMS = [['max_candidates', 'watchlist', '감시 종목 수', 1, 15, 1], ['min_avg_turnover_20d', 'watchlist', '거래대금 하한', 0, 1e15, 0, 1], ['pullback_atr', 'entry', '눌림 폭', 0.1, 20],
    ['vwap_prefilter_open_pct', 'entry', '시가 대비 허용 범위', 0.1, 30], ['max_slots', 'entry', '최대 보유 종목 수', 1, 20, 1], ['slot_weight_pct', 'entry', '종목당 비중', 1, 100], ['extended_slippage_bps', 'entry', '장외 추가 하락 조건', 0, 500],
    ['stop_loss_pct', 'exit', '손절', 0.1, 90, 0, 1], ['take_profit_pct', 'exit', '익절', 0.1, 1000, 0, 1], ['trailing_activate_pct', 'exit', '추적 익절 발동', 0, 1000, 0, 1], ['trailing_stop_pct', 'exit', '추적 익절 폭', 0.1, 90, 0, 1],
    ['max_hold_days', 'exit', '최대 보유 거래일', 1, 250, 1, 1]];
  function toForm(c) {
    const f = { market: c.market, source: c.watchlist.source, anchor: c.entry.anchor, manual_tickers: (c.watchlist.manual_tickers || []).join(', '), force_close_eod: !!c.exit.force_close_eod };
    ['regular', 'pre', 'after', 'nxt'].forEach((s) => { f[`s_${s}`] = c.sessions.includes(s); });
    NUMS.forEach(([k, g]) => { f[k] = c[g][k] == null ? '' : String(c[g][k]); });
    return f;
  }
  /* 지금 고른 값으로 쓰이는 칸 · 고를 수 없는 것 */
  function usage(f) {
    const ses = SESS[f.market].filter((s) => f[`s_${s}`]), ext = ses.some((s) => s !== 'regular'), vwap = f.anchor === 'vwap';
    return { ses, ext, vwap, show: { manual_tickers: f.source === 'manual', max_candidates: f.source !== 'manual', pullback_atr: !vwap, vwap_prefilter_open_pct: vwap, extended_slippage_bps: ext,
      s_pre: f.market === 'US', s_after: f.market === 'US', s_nxt: f.market === 'KR' }, off: { vwap: ext, sessions: vwap, pool: f.market !== 'US' } };
  }
  /* 입력칸 → 설정. 안 쓰는 칸은 예전 값(base)을 그대로 둔다 */
  function toConfig(f, base = BASE) {
    const u = usage(f), c = JSON.parse(JSON.stringify(BASE)), bad = (error) => ({ error });
    ['trade_fill_enabled', 'fill_share'].forEach((k) => { if (base[k] != null) c[k] = base[k]; });      // 입력칸이 없는 실체결 설정은 그대로 이어 감
    c.market = f.market; c.sessions = u.ses; c.watchlist.source = f.source; c.entry.anchor = f.anchor; c.exit.force_close_eod = !!f.force_close_eod;
    if (!u.ses.length) return bad('거래 시간을 하나는 골라 주세요.');
    if (u.vwap && u.ext) return bad('VWAP 은 정규장에서만 쓸 수 있습니다.');
    if (f.source === 'rule_us_pool' && f.market !== 'US') return bad('미국 규칙 봇 후보는 미국 봇만 쓸 수 있습니다.');
    const typed = [...new Set(String(f.manual_tickers || '').toUpperCase().split(/[\s,]+/).filter(Boolean))];
    if (f.source === 'manual') {
      if (!typed.length) return bad('감시할 종목 코드를 입력해 주세요.');
      if (typed.length > 15) return bad('종목은 15개까지 넣을 수 있습니다.');
      c.watchlist.manual_tickers = typed;
    } else if (base.market === f.market) c.watchlist.manual_tickers = (base.watchlist.manual_tickers || []).slice();
    for (const [k, g, name, lo, hi, whole, none] of NUMS) {
      const t = String(f[k] == null ? '' : f[k]).replace(/,/g, '').trim();
      if (u.show[k] === false) { c[g][k] = base[g][k]; continue; }
      if (!t) { if (!none) return bad(`${name} 값을 입력해 주세요.`); c[g][k] = null; continue; }
      const x = Number(t);
      if (!isFinite(x) || x < lo || x > hi || (whole && x % 1)) return bad(`${name}: ${lo}~${hi.toLocaleString('ko-KR')} 사이의 ${whole ? '정수' : '숫자'}를 입력해 주세요.`);
      c[g][k] = x;
    }
    const x = c.exit;
    if (!x.force_close_eod && EXITS.every((k) => k === 'trailing_activate_pct' || x[k] == null)) return bad('매도 조건을 하나 이상 입력해 주세요. (손절 · 익절 · 추적 익절 폭 · 보유 거래일 · 당일 청산)');
    if (x.trailing_activate_pct != null && x.trailing_stop_pct == null) return bad('추적 익절 발동을 쓰려면 추적 익절 폭도 입력해 주세요.');
    return { config: c };
  }

  // ── 받기 · 그리기 ─────────────────────────────────────────────────────
  async function api(path, method, body, base = API) {
    const o = { credentials: 'same-origin', method: method || 'GET', headers: {} }, stop = method && method !== 'GET' ? null : new AbortController();
    const t = stop && setTimeout(() => stop.abort(), 20000);                 // 멈춘 조회가 자동 갱신을 막지 않게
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
    const rule = b.type === 'rule', on = acctsOf(S.ov, b).length > 0, tab = S.tab[b.type] || 'hold';
    const H = !d ? null : !rule ? { positions: d.positions, parts: [], orders: d.orders } : on ? acctData(d.arena) : { ...d.book, orders: null };
    put($('#laHead'), headHtml(S.ov, b));
    put($('#laB1'), rule ? ruleB1(S.ov, b, d) : nocodeB1(b, d));
    tabs.hidden = false;
    if (tabs.dataset.kind !== b.type) {
      tabs.dataset.kind = b.type;
      tabs.innerHTML = TABS[b.type].map(([k, n]) => `<button type="button" class="ar-subtab" role="tab" id="laTab-${k}" data-t="${k}" aria-controls="laPanel">${n} <span class="ar-subtab-n"></span></button>`).join('');
      tabs.classList.remove('tab-slide');
    }
    const count = !d ? {} : { hold: H.positions.length, trades: H.orders ? H.orders.length : d.book && d.book.trades_total, orders: H.orders && H.orders.length, watch: ((d.watch || {}).items || []).length };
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
    put(panel, { rules: () => rulesHtml(b), hold: () => rule ? ruleHold(d, on, totalOf(S.ov, b).eq, S.pick[S.key], S.sort) : holdHtml(d.positions, b.equity_krw, { sort: S.sort }), trades: () => ruleTrades(d, on),
      watch: () => watchHtml(d.watch, b), orders: () => ordersHtml(d.orders, d.journals) }[tab]());
  }

  // 차트: 선은 그대로 두고 값만 바꿈
  let chart = null, series = {}, drawn = [], span = '';
  function ensureChart() {
    const box = $('#laChart'), LC = window.LightweightCharts;
    if (chart || !LC) return chart;
    chart = LC.createChart(box, { autoSize: true, layout: { background: { color: 'transparent' }, textColor: '#8b949e', fontFamily: 'inherit' },
      grid: { vertLines: { visible: false }, horzLines: { color: 'rgba(240,246,252,0.06)' } }, rightPriceScale: { borderVisible: false, entireTextOnly: true, scaleMargins: { top: 0.1, bottom: 0.14 } },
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
        const [book, ...arena] = await Promise.all([api(`/${b.id}`, 'GET', null, BOOK),
          ...linked(S.ov, b).map((a) => a.id == null ? a : api(`/agents/${a.id}`).then((d) => ({ ...a, ...d.agent, daily_diffs: d.daily_diffs, stats: d.stats, raw: d, positions: d.positions, orders: d.orders, journals: d.journals }), (e) => ({ ...a, error: e.message })))]);
        if (stale()) return;
        arena.forEach((a) => {                     // 최신 총자산 · 기록을 목록과 차트에도
          if (!a.raw) return;
          setCurve(a.raw);
          S.ov.arena = S.ov.arena.map((x) => x.id === a.id ? { ...x, ...a.raw.agent } : x);
          delete a.raw;
        });
        S.detail = { book, arena };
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
    S.key = key; S.detail = null; S.fold = false; S.hide.delete(key);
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
  let back = null;
  const form = () => $('#laForm');
  const readForm = () => { const o = {}; [...form().elements].forEach((e) => { if (e.name) o[e.name] = e.type === 'checkbox' ? e.checked : e.value; }); return o; };
  function err(msg) { const e = $('#laErr'); e.textContent = msg || ''; e.hidden = !msg; if (msg) e.scrollIntoView({ block: 'nearest' }); }
  function syncForm() {
    const F = form().elements, u0 = usage(readForm());
    if (u0.off.pool && F.source.value === 'rule_us_pool') F.source.value = 'top_turnover';
    const u = usage(readForm());
    Object.entries(u.show).forEach(([k, on]) => { const n = form().querySelector(`[data-for="${k}"]`); if (n) n.hidden = !on; });
    F.source.querySelector('[value="rule_us_pool"]').disabled = u.off.pool;
    F.anchor.querySelector('[value="vwap"]').disabled = u.off.vwap && !u.vwap;
    ['s_pre', 's_after', 's_nxt'].forEach((k) => { F[k].disabled = u.off.sessions && !F[k].checked; });
    $('#laCur').textContent = F.market.value === 'KR' ? '원' : '달러';
  }
  function openForm(b) {
    S.edit = b || null;
    const F = form().elements, v = toForm(b ? b.strategy_config : BASE);
    Object.entries(v).forEach(([k, x]) => { if (F[k].type === 'checkbox') F[k].checked = x; else F[k].value = x; });
    F.name.value = b ? b.name : ''; F.name.disabled = !!b;
    F.initial_krw.value = '100,000,000';
    form().querySelector('[data-for="initial_krw"]').hidden = !!b;
    $('#laModalTitle').textContent = b ? '커스텀 수정' : '새 커스텀 만들기';
    $('#laSave').textContent = b ? '저장' : '만들기';
    $('#laEditNote').hidden = !b;
    if (b) $('#laNextRound').textContent = b.attempt_no + 1;
    err(''); syncForm();
    back = document.activeElement;
    $('#laModal').classList.remove('hidden');
    $('.la-modal').scrollTop = 0;
    (b ? F.market : F.name).focus();
  }
  function closeForm() { $('#laModal').classList.add('hidden'); if (back && back.isConnected) back.focus(); }
  async function save(e) {
    e.preventDefault();
    if (S.busy) return;
    const f = readForm(), b = S.edit, z = toConfig(f, b ? b.strategy_config : BASE), name = form().elements.name.value.trim(), krw = Number(String(f.initial_krw).replace(/,/g, ''));
    const wrong = !b && !name ? '이름을 입력해 주세요.' : z.error || (!b && !(krw >= 1e6 && krw <= 1e10 && krw % 1 === 0) ? '시작금은 100만~100억 원 사이의 정수여야 합니다.' : '');
    err(wrong);
    if (wrong) return;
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
      const L = [...m.querySelectorAll('button, input, select, textarea')].filter((x) => !x.disabled && x.offsetParent), a = L[0], z = L[L.length - 1];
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
    $('#laPanel').addEventListener('toggle', (e) => { if (e.target.isConnected && e.target.matches('.la-fold')) S.fold = e.target.open; }, true);
    window.addEventListener('hashchange', () => { if (S.ov && botsOf(S.ov).some((b) => keyOf(b) === hashKey())) select(hashKey()); });
    bindModal($('#laModal'), closeForm); bindModal($('#laDelModal'), closeDel);
    $('#laDelOk').addEventListener('click', remove);
    form().addEventListener('change', syncForm);
    form().addEventListener('submit', save);
    new MutationObserver(poll).observe($('#abQuantPane'), { attributes: true, attributeFilter: ['hidden'] });
    document.addEventListener('visibilitychange', poll);
    poll();
  }
  window.__labArena = { statusHtml, chipsHtml, listHtml, headHtml, ruleB1, nocodeB1, acctsOf, totalOf, ruleHold, ruleTrades, curveOf, linesOf, legendHtml, bookHold, holdTools, TABS, rulesHtml, RULE_BOTS, bookTrades, compareHtml, linked, diffsHtml, holdHtml, ordersHtml, stockCell, watchHtml, toForm, toConfig, usage, BASE };
  if ($('#laRoot')) bind();
})();
