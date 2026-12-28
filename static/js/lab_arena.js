/* 실험실 통합 화면 (소유자 전용) — AI 아레나와 같은 배치: 위 = 봇 목록 · 누적 수익률 차트, 아래 = 고른 봇 상세. 권한은 서버가 다시 검사.
   규칙 봇 다섯은 장부 /api/bots/lab(전환 전 = 시험 장부, 뒤 = 정식 장부) 그대로, 아레나 계좌와의 비교는 전환한 뒤 연결된 봇에만. 감시 봇은 /api/arena/v1/lab/*.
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

  const S = { ov: null, filter: 'all', key: null, tab: {}, detail: null, seq: 0, ovSeq: 0, loud: 0, edit: null, busy: false, inFlight: false, poll: null,
    days: 0, hide: new Set(), curves: {}, filling: false };

  // ── 목록 ──────────────────────────────────────────────────────────────
  const keyOf = (b) => b.type === 'nocode' ? `n:${b.id}` : `r:${b.id}`;
  const botsOf = (ov, f = 'all') => [...(f === 'nocode' ? [] : ov.rule_bots), ...(f === 'rule' ? [] : ov.nocode_bots)];
  const statusHtml = (on) => on == null ? '' : `<span class="la-pill${on ? ' is-on' : ''}" title="${on ? '노코드 감시 봇이 새로 사고팝니다' : 'LAB_RUNNER_ENABLED=0 · 새로 사지 않음, 보유 종목 매도는 계속'}">${on ? '가동 중' : '감시 전용'}</span>`;
  const chipsHtml = (ov, f) => [['all', '전체', botsOf(ov).length], ['rule', '정식 규칙', ov.rule_bots.length], ['nocode', '노코드 감시', ov.nocode_bots.length]]
    .map(([k, n, c]) => `<button type="button" class="ar-chip${k === f ? ' active' : ''}" data-f="${k}" aria-pressed="${k === f}">${n} (${c})</button>`).join('');
  const kind = (b) => b.type === 'nocode' ? '<span class="ar-badge la-kind la-kind-n">노코드</span>' : '<span class="ar-badge la-kind">규칙</span>';
  const mkt = (b) => `<span class="ar-mkt">${esc(b.type === 'rule' ? MKT[b.id] : b.market)}</span>`;
  const badge = (t, live, tip = '') => `<span class="ar-badge ${live ? 'ar-st-approved' : 'ar-st-pending'}"${tip ? ` title="${esc(tip)}"` : ''}>${t}</span>`;
  const stateBadge = (b, runner) => b.type === 'rule' ? (b.preview ? badge('시험 중', 0, '예전 봇을 끄기 전의 장부 · 전환한 뒤에도 보유 · 현금 · 기록이 그대로 이어짐') : badge('가동 중', 1))
    : !b.is_enabled ? badge('꺼짐', 0, '새로 사지 않음 · 보유 종목 매도는 계속') : runner === false ? badge('감시 전용', 0, '새로 사지 않음 · 보유 종목 매도는 계속') : badge('가동 중', 1);
  /* 최근 비교한 날들의 평균 체결가 괴리 (체결 수로 가중 — 서버의 계좌별 값과 같은 식) */
  function gapOf(L) {
    const D = L.flatMap((a) => a.daily_diffs || []).filter((d) => num(d.avg_gap_bps) != null && num(d.filled_count) > 0), n = D.reduce((z, d) => z + num(d.filled_count), 0);
    return n ? D.reduce((z, d) => z + num(d.avg_gap_bps) * num(d.filled_count), 0) / n : null;
  }
  const retOf = (b) => b.type === 'nocode' ? b.return_pct : b.ret, eqOf = (b) => b.type === 'nocode' ? b.equity_krw : b.eq;
  const NC = ['#a3e635', '#fb7185', '#c084fc', '#fde047', '#e7e5e4', '#fb923c'];                 // 감시 봇 선 색 (규칙 봇은 서버가 준 색)
  const colorOf = (ov, b) => b.type === 'nocode' ? NC[Math.max(0, ov.nocode_bots.findIndex((x) => x.id === b.id)) % NC.length] : /^#[0-9a-f]{6}$/i.test(b.color) ? b.color : '#8b949e';
  const dot = (c) => `<span class="ar-dot" style="background:${esc(c)}" aria-hidden="true"></span>`;
  function rowHtml(ov, b, sel) {
    const on = keyOf(b) === sel, gap = b.type === 'rule' ? gapOf(linked(ov, b)) : null, st = stateBadge(b, ov.runner_enabled);
    return `<tr class="ar-row${on ? ' is-sel' : ''}" data-key="${esc(keyOf(b))}"><td><div class="ar-name"><div class="la-l1">${dot(colorOf(ov, b))}<button type="button" class="la-pick" title="${esc(b.name)}"${on ? ' aria-current="true"' : ''}>${esc(b.name)}</button></div><div class="la-l2">${kind(b)}${mkt(b)}<span class="la-st-n">${st}</span></div></div></td>
      <td class="ar-num ${tone(retOf(b))}">${sign(retOf(b))}</td><td class="ar-num">${wonOf(eqOf(b))}${gap == null ? '' : `<div class="cell-sub" title="${GAP}">괴리 ${bps(gap)}</div>`}</td><td class="ar-num la-st">${st}</td></tr>`;
  }
  function listHtml(ov, f, sel) {
    const L = botsOf(ov, f), bad = (ov.errs || []).map((t) => `<p class="la-foot">${esc(t)}</p>`).join('');
    return L.length ? `<table class="ar-table ar-board-table la-list"><thead><tr><th>봇</th><th class="ar-num">수익률</th><th class="ar-num">평가자산</th><th class="ar-num la-st">상태</th></tr></thead><tbody>${L.map((b) => rowHtml(ov, b, sel)).join('')}</tbody></table>${bad}`
      : bad || '<div class="ar-empty">아직 감시 봇이 없습니다.</div>';
  }

  // ── 누적 수익률 비교 ──────────────────────────────────────────────────
  const dayOf = (ts) => new Date((ts + 32400) * 1000).toISOString().slice(0, 10);               // 한국 날짜
  /* 감시 봇 기록 → [[날짜, %]]. 07:50 총자산은 전날 장까지의 결과라 전날에 놓아 규칙 봇 장부의 날짜와 맞춘다. 0% 출발점은 시작한 날의 전날 */
  function curveOf(series) {
    const m = {}, L = (series || []).filter((p) => p && num(p.t) != null && num(p.cum_return_pct) != null);
    L.forEach((p, i) => { m[dayOf(num(p.t) - (i === L.length - 1 && i ? 0 : i || num(p.cum_return_pct) ? 28800 : 86400))] = num(p.cum_return_pct); });
    return Object.entries(m).sort((a, b) => a[0] < b[0] ? -1 : 1);
  }
  const withNow = (pts, today, v) => pts.length && num(v) != null ? [...pts.filter((p) => p[0] < today), [today, num(v)]] : pts;
  const BENCH = [['SPY', 'S&P 500 (원화)', '#9085e9', 2], ['KODEX200', '코스피 200', '#f472b6', 1]];
  function linesOf(ov, f, curves, days = 0) {
    const today = ov.today || dayOf(Date.now() / 1000), from = days ? dayOf(Date.parse(`${today}T00:00:00Z`) / 1000 - days * 86400) : '';
    const cutTo = (L) => (L || []).filter((p) => p[0] >= from && num(p[1]) != null);
    const L = botsOf(ov, f).map((b) => ({ id: keyOf(b), name: b.name, color: colorOf(ov, b), dash: 0, data: cutTo(b.type === 'rule' ? b.data : withNow((curves[b.id] || {}).pts || [], today, b.return_pct)) })).filter((x) => x.data.length);
    if (L.length) BENCH.forEach(([k, name, color, dash]) => {                                   // 지수는 규칙 봇 응답에 들어 있는 것 (반반 지수는 두 지수를 섞은 것이라 뺌)
      const all = ov.rule_bots.map((b) => b.index).filter((x) => x && String(x.name).startsWith(k) && !/반반/.test(x.name)).map((x) => cutTo(x.data)).sort((a, b) => b.length - a.length);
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
      <button type="button" class="ab-ghost-btn" data-act="clone">복제</button><button type="button" class="ab-ghost-btn" data-act="edit">수정</button><button type="button" class="ab-ghost-btn" data-act="reset">초기화</button></div>`;
    return `<div class="la-title">${dot(colorOf(ov, b))}<h3 class="card-title">${esc(b.name)}</h3>${kind(b)}${mkt(b)}${stateBadge(b, ov.runner_enabled)}${acts}</div>`;
  }
  /* 요약: 왼쪽 총 평가자산 · 비중, 오른쪽 지표. mix = {us, kr, cash} 원화 (아직 모르면 null) */
  function b1Html(eq, ret, meta, mix, kv) {
    const M = mix ? [['미국', mix.us, 'ar-mix-stock'], ['국내', mix.kr, 'la-mix-kr'], ['현금', mix.cash, 'la-mix-cash']] : [], sum = M.reduce((z, m) => z + Math.max(0, m[1]), 0), pc = (v) => Math.max(0, v) / sum * 100;
    return `<div class="ar-b1-panel"><div class="ar-b1-left"><div class="ar-b1-main"><div class="ar-b1-label">총 평가자산</div><div class="ar-b1-total">${wonOf(eq)}</div><div class="ar-b1-ret">수익률 <b class="${tone(ret)}">${sign(ret)}</b></div>${meta ? `<div class="ar-b1-meta">${meta}</div>` : ''}</div>
      ${sum > 0 ? `<div class="ar-mix"><div class="ar-mix-bar" aria-hidden="true">${M.filter((m) => m[1] > 0).map((m) => `<span class="ar-mix-seg ${m[2]}" style="width:${pc(m[1]).toFixed(2)}%"></span>`).join('')}</div><div class="ar-mix-legend">${M.map((m) => `<span class="ar-mix-key" title="${wonOf(m[1])}"><span class="ar-mix-sw ${m[2]}"></span>${m[0]} ${pc(m[1]).toFixed(1)}%</span>`).join('')}</div></div>` : ''}</div>
      <dl class="ar-b1-right">${kv.map(([k, v, c, tip]) => `<dt class="ar-b1-k"${tip ? ` title="${esc(tip)}"` : ''}>${k}</dt><dd class="ar-b1-v ${c || ''}">${v}</dd>`).join('')}</dl></div>`;
  }
  const partName = (a) => String(a.name || '').replace(/^실험실 (미국 |한국 )?/, '');
  /* 규칙 봇: 아레나 계좌가 둘인 봇은 섞지 않고 계좌마다 적음 */
  function ruleB1(ov, b, d) {
    const L = linked(ov, b), each = (f) => !L.length ? '—' : L.length === 1 ? f(L[0]) : L.map((a) => `<span class="la-each"><span class="ar-b1-vs">${esc(partName(a))}</span> ${f(a)}</span>`).join('');
    const pc = (k) => each((a) => `<span class="${tone(a[k])}">${sign(a[k])}</span>`), since = L.length ? '전환한 날 직전 마감을 0% 로 본 값' : '';
    const mix = d ? { us: 0, kr: 0, cash: num(d.cash) || 0 } : null;
    if (d) d.positions.forEach((p) => { mix[p.currency === 'USD' ? 'us' : 'kr'] += num(p.value) || 0; });
    return b1Html((d || b).eq, b.ret, [b.start && `${esc(b.start)} 시작`, `보유 ${int(d ? d.positions.length : b.holds)}종목`, num(b.mdd) != null && `MDD ${plain(b.mdd)}`].filter(Boolean).join(' · '), mix,
      [['규칙 장부 수익률', L.length ? pc('ledger_return_pct') : `<span class="${tone(b.ret)}">${sign(b.ret)}</span>`, '', since], ['아레나 실체결 수익률', pc('arena_return_pct'), '', since],
        ['평균 체결가 괴리', each((a) => bps(a.avg_gap_bps)), '', GAP], ['미체결률', each((a) => plain(a.unfilled_pct))]]);
  }
  function nocodeB1(b, d) {
    const st = (d && d.stats) || {}, mix = d ? { us: 0, kr: 0, cash: 0 } : null;
    if (d) { d.positions.forEach((p) => { mix[p.currency === 'USD' ? 'us' : 'kr'] += num(p.market_value_krw) || 0; }); mix.cash = Math.max(0, (num(b.equity_krw) || 0) - mix.us - mix.kr); }
    return b1Html(b.equity_krw, b.return_pct, `${int(b.attempt_no)}회차 · 가동 ${int(b.active_days)}일 · 복제 ${int(b.clone_count)}개`, mix,
      [['승률', `${plain(st.win_rate_pct, '%', 1)}${st.trades_closed ? ` <span class="ar-b1-vs">청산 ${int(st.trades_closed)}건</span>` : ''}`], ['MDD', plain(st.mdd_pct), tone(st.mdd_pct)], ['감시 종목 수', `${int(b.watch_count)}종목`], ['보유 슬롯', `${int(b.positions_count)} / ${int(b.max_slots)}`]]);
  }
  const diffsHtml = (rows) => rows && rows.length ? `<div class="ar-table-wrap"><table class="ar-table la-tbl"><thead><tr><th>날짜</th><th class="ar-num">장부</th><th class="ar-num">아레나</th><th class="ar-num" title="아레나 - 장부">격차</th>
      <th class="ar-num" title="${GAP}">체결가 괴리</th><th class="ar-num">체결 / 미체결</th><th class="ar-num">미체결률</th></tr></thead><tbody>${rows.map((r) => `<tr><td>${esc(r.trade_date)}</td><td class="ar-num ${tone(r.ledger_return_pct)}">${sign(r.ledger_return_pct)}</td>
      <td class="ar-num ${tone(r.arena_return_pct)}">${sign(r.arena_return_pct)}</td><td class="ar-num ${tone(r.return_gap_pct)}">${sign(r.return_gap_pct, '%p')}</td><td class="ar-num">${bps(r.avg_gap_bps)}</td>
      <td class="ar-num">${int(r.filled_count)} / ${int(r.unfilled_count)}</td><td class="ar-num">${plain(r.unfilled_pct)}</td></tr>`).join('')}</tbody></table></div>` : empty('아직 비교한 날이 없습니다.');
  const logo = (t, n) => typeof window !== 'undefined' && window.renderStockLogo ? window.renderStockLogo(t, n, 'sm') : '';
  const stock = (t, n, sub = '') => `<div class="lg-id">${logo(t, n)}<div class="lg-id-text"><a href="/stock/${encodeURIComponent(t)}" title="${esc(n || t)}">${esc(n || t)}</a><span class="ab-tk">${esc(t)}${sub}</span></div></div>`;
  function pnl(p) {
    const mv = num(p.market_value_krw), cost = num(p.cost_basis_krw);
    return mv == null || !cost ? [null, null] : [mv - cost, (mv / cost - 1) * 100];
  }
  const holdHtml = (L) => L && L.length ? `<div class="ar-table-wrap"><table class="ar-table la-tbl"><thead><tr><th>종목</th><th class="ar-num">수량</th><th class="ar-num">진입가</th><th class="ar-num">현재가</th><th class="ar-num">평가손익</th></tr></thead><tbody>${L.map((p) => {
    const [g, r] = pnl(p), kr = p.currency === 'KRW';
    return `<tr><td>${stock(p.ticker, p.name)}</td><td class="ar-num">${int(p.qty)}주</td><td class="ar-num">${money(p.entry_price, kr)}</td><td class="ar-num">${money(p.price, kr)}</td><td class="ar-num ${tone(g)}">${gain(g)}<br />${sign(r)}</td></tr>`;
  }).join('')}</tbody></table></div>` : empty('보유 종목이 없습니다.');

  /* 장부의 보유 · 매매. 몫이 둘인 봇은 몫마다 나눔 (서버가 준 part 이름 그대로) */
  const PART = { 한국: '한국 몫', 미국: '미국 몫' };
  function byPart(d, L, table, none) {
    if (!d.parts.length) return L.length ? table(L) : empty(none);
    return d.parts.map((p) => { const M = L.filter((x) => x.part === p.name);
      return `<section><h3 class="la-part">${esc(PART[p.name] || p.name)} <span title="봇 전체 수익률에 보탠 몫">보탠 수익률 <b class="${tone(p.pct)}">${sign(p.pct, '%p')}</b></span></h3>${M.length ? table(M) : empty(none)}</section>`; }).join('');
  }
  const rows3 = (head, L) => `<table class="ar-table la-book"><thead><tr>${head.map((h, i) => `<th${i ? ' class="ar-num"' : ''}>${h}</th>`).join('')}</tr></thead><tbody>${L.map((c) => `<tr>${c.map((h, i) => `<td${i ? ' class="ar-num"' : ''}>${h}</td>`).join('')}</tr>`).join('')}</tbody></table>`;
  const two = (a, b) => `<b>${a}</b><div class="cell-sub">${b}</div>`;
  const bookHold = (d) => byPart(d, d.positions, (L) => rows3(['종목 · 수량', '산 값<br />현재가', '손익률<br />평가금'], L.map((p) => { const kr = p.currency === 'KRW';
    return [stock(p.ticker, p.name, ` · ${int(p.shares)}주`), two(money(p.avg, kr), money(p.price, kr)), two(`<span class="${tone(p.ret)}">${sign(p.ret)}</span>`, wonOf(p.value))]; })), '보유 종목이 없습니다.');
  const RECENT = 30;
  const bookTrades = (d) => byPart(d, d.trades, (L) => rows3(['종목 · 수량', '체결가<br />날짜', '구분 · 손익률<br />까닭'], L.slice(0, RECENT).map((t) => { const sell = t.side === 'sell';
    return [stock(t.ticker, t.name, ` · ${int(t.shares)}주`), two(money(t.price, t.currency === 'KRW'), esc(String(t.day).slice(2).replace(/-/g, '.'))), two(`${sell ? '매도' : '매수'}${sell ? ` <span class="${tone(t.ret)}">${sign(t.ret)}</span>` : ''}`, esc(t.why))]; })) + (L.length > RECENT ? `<p class="la-foot">최근 ${RECENT}건만 표시</p>` : ''), '최근 매매가 없습니다.');
  /* 아레나 계좌: 전환한 뒤, 연결된 봇만. 계좌가 둘이면 나눔 */
  function compareHtml(L, preview) {
    if (!L.length) return empty(preview ? '전환한 날부터 아레나 체결과 비교합니다.' : '아레나 계좌와 연결되지 않은 봇입니다.');
    return L.map((a) => `<section>${L.length > 1 ? `<h4 class="la-part">${esc(partName(a))}</h4>` : ''}${a.id == null ? empty('첫 주문이 나가면 아레나 계좌가 만들어집니다.') : a.error ? empty(a.error) : diffsHtml(a.daily_diffs)}</section>`).join('');
  }
  const arenaPart = (L, what, f) => L.filter((a) => a.id != null).map((a) => `<section><h4 class="la-part">아레나 ${what}${L.length > 1 ? ` · ${esc(partName(a))}` : ''}</h4>${a.error ? empty(a.error) : f(a)}</section>`).join('');
  const kst = (ts) => num(ts) == null ? '—' : new Date((num(ts) + 32400) * 1000).toISOString().slice(2, 16).replace('T', ' ').replace(/-/g, '.');
  const ST = { PENDING: '미체결', CANCELLED: '취소', EXPIRED: '만료', REJECTED: '거부' };
  function ordersHtml(L, journals) {
    if (!L || !L.length) return empty('아직 주문이 없습니다.');
    const J = {};
    (journals || []).forEach((j) => { J[j.id] = j.headline; });
    return rows3(['종목 · 수량', '체결가<br />시각 (한국)', '구분 · 손익<br />까닭'], L.slice(0, RECENT).map((o) => { const done = o.status === 'FILLED', g = num(o.realized_pnl_krw);
      return [stock(o.ticker, o.name, ` · ${int(done ? o.fill_qty : o.req_qty)}주`), two(money(done ? o.fill_price : o.limit_price, o.currency === 'KRW'), kst(done ? o.filled_at : o.created_at)),
        two(`${o.side === 'SELL' ? '매도' : '매수'}${done ? '' : ` <span class="ar-badge">${esc(ST[o.status] || o.status)}</span>`}${g == null ? '' : ` <span class="${tone(g)}">${gain(g)}</span>`}`, esc((!done && o.reject_reason) || J[o.journal_id] || ''))]; }))
      + (L.length > RECENT ? `<p class="la-foot">최근 ${RECENT}건만 표시</p>` : '');
  }

  // ── 감시 봇 상세 ──────────────────────────────────────────────────────
  /* 위치 바에 놓을 값. 추적 익절이 켜진 뒤에는 매도선, 켜지기 전에는 발동 가격을 보여 준다. pos = 왼쪽부터의 % */
  function barOf(p) {
    const v = (k) => num(p[k]), now = v('price'), on = v('trailing_stop_price') != null;
    const L = [['stop', '손절선', v('stop_loss_price')], on ? ['trail', '추적 익절선', v('trailing_stop_price')] : ['trail', '추적 발동가', v('trailing_activate_price')],
      ['entry', '진입가', v('entry_price')], ['now', '현재가', now], ['peak', '최고가', v('peak_price')], ['take', '익절선', v('take_profit_price')]].filter((x) => x[2] != null);
    const vals = L.map((x) => x[2]), lo = Math.min(...vals), hi = Math.max(...vals), at = (x) => hi > lo ? (x - lo) / (hi - lo) * 100 : 50;
    const marks = L.map(([k, label, price]) => ({ k, label, price, pos: at(price), gap: now && k !== 'now' ? (price / now - 1) * 100 : null })), get = (k) => marks.find((m) => m.k === k);
    const low = [get('stop'), on ? get('trail') : null].filter(Boolean).sort((a, b) => b.price - a.price)[0] || null;      // 닿으면 파는 아래쪽 선 가운데 높은 것
    return { marks, on, low, high: get('take') || null, exits: !!(low || get('trail') || get('take')) };
  }
  function posHtml(p) {
    const kr = p.currency === 'KRW', z = barOf(p), [g, r] = pnl(p), order = ['now', 'entry', 'peak', 'stop', 'trail', 'take'], rest = z.marks.filter((m) => m.k !== 'now');
    const say = z.marks.map((m) => `${m.label} ${money(m.price, kr)}`).join(', ');
    const bar = `<div class="la-bar" role="img" aria-label="${esc(say)}">${z.low ? `<span class="la-zone la-zone-low" style="width:calc(${z.low.pos.toFixed(2)}% + 8px)"></span>` : ''}${z.high ? `<span class="la-zone la-zone-high" style="width:calc(${(100 - z.high.pos).toFixed(2)}% + 8px)"></span>` : ''}
      ${[...rest, ...z.marks.filter((m) => m.k === 'now')].map((m) => `<span class="la-mk la-mk-${m.k} la-c-${m.k}" style="left:${m.pos.toFixed(2)}%${m.k === 'now' ? ';background:var(--c)' : ''}" title="${esc(m.label)} ${money(m.price, kr)}"></span>`).join('')}</div>`;
    const keys = [...z.marks].sort((a, b) => order.indexOf(a.k) - order.indexOf(b.k));
    return `<article class="la-pos" data-t="${esc(p.ticker)}"><div class="la-pos-top">${stock(p.ticker, p.name, ` · ${int(p.qty)}주`)}<div class="la-pos-r ${tone(g)}"><b>${sign(r)}</b><small>${gain(g)}</small></div></div>${bar}
      <dl class="la-keys">${keys.map((m) => `<div class="la-key la-c-${m.k}"><dt>${m.label}</dt><dd>${money(m.price, kr)}${m.gap == null ? '' : `<small title="현재가에서">${sign(m.gap, '%', 1)}</small>`}</dd></div>`).join('')}</dl>${z.exits ? '' : '<p class="la-foot">가격으로 파는 조건 없음 · 보유 기간이나 마감 청산으로만 매도</p>'}</article>`;
  }
  const barsHtml = (L) => L && L.length ? L.map(posHtml).join('') : empty('보유 종목이 없습니다.');
  const clock = (ts) => { const d = new Date(ts * 1000); return [d.getHours(), d.getMinutes(), d.getSeconds()].map((x) => String(x).padStart(2, '0')).join(':'); };
  function watchHtml(w, b) {
    const L = [...((w && w.items) || [])].sort((x, y) => (num(x.distance_pct) ?? 1e9) - (num(y.distance_pct) ?? 1e9)), kr = b.market === 'KR';
    if (!L.length) return empty(b.is_enabled ? '아직 감시 기록이 없습니다.' : '꺼진 봇은 감시하지 않습니다.');
    return `<p class="la-asof">${w.at ? `${clock(w.at)} 감시 기준` : ''}${w.dropped ? ` · 전체 감시 한도를 넘어 ${int(w.dropped)}종목 제외` : ''}</p>
      <table class="ar-table la-watch"><thead><tr><th>종목</th><th class="ar-num">현재가<br />목표 체결가</th><th>남은 거리<br />사유</th></tr></thead><tbody>${L.map((x) => { const d = num(x.distance_pct);
      return `<tr><td>${stock(x.ticker, x.name)}</td><td class="ar-num"><b>${money(x.price, kr)}</b><div class="cell-sub">${money(x.target_price, kr)}</div></td>
        <td><b class="${d != null && d <= 0 ? 'la-near' : ''}">${plain(d)}</b><div class="cell-sub la-reason">${esc(x.reason)}</div></td></tr>`; }).join('')}</tbody></table>`;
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
  const FOCUS = 'a, button, input', same = (n) => { const r = n.closest('[data-key]'); return n.getAttribute('href') || (r && r.dataset.key) || n.dataset.f || n.dataset.l || n.dataset.act || null; };
  function put(node, html) {                       // 바뀐 것만 다시 그림 (초점 · 가로 스크롤 유지)
    if (node._html === html) return;
    const xs = [...node.querySelectorAll('.ar-table-wrap')].map((w) => w.scrollLeft), a = document.activeElement, had = a && a !== node && node.contains(a), at = had ? [...node.querySelectorAll(FOCUS)].indexOf(a) : -1, id = had && same(a);
    node._html = html; node.innerHTML = html;
    node.querySelectorAll('.ar-table-wrap').forEach((w, i) => { if (xs[i]) w.scrollLeft = xs[i]; });
    if (!had) return;
    const L = [...node.querySelectorAll(FOCUS)], n = id ? L.find((x) => same(x) === id) : L[at];
    if (n) n.focus({ preventScroll: true });
  }
  const TABS = { rule: [['compare', '일자별 비교'], ['hold', '보유'], ['trades', '체결내역']], nocode: [['watch', '실시간 감시'], ['bars', '보유'], ['orders', '체결내역']] };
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
    if (!b) { put($('#laHead'), ''); put($('#laB1'), ''); tabs.hidden = true; put(panel, empty('봇을 골라 주세요.')); return; }
    const rule = b.type === 'rule', L = rule ? linked(S.ov, b) : [], list = TABS[b.type];
    const tab = S.tab[b.type] || (rule && !L.length ? 'hold' : list[0][0]);                    // 비교할 계좌가 없는 봇은 보유부터
    put($('#laHead'), headHtml(S.ov, b));
    put($('#laB1'), rule ? ruleB1(S.ov, b, d && d.book) : nocodeB1(b, d));
    tabs.hidden = false;
    if (tabs.dataset.kind !== b.type) {
      tabs.dataset.kind = b.type;
      tabs.innerHTML = list.map(([k, n]) => `<button type="button" class="ar-subtab" role="tab" id="laTab-${k}" data-t="${k}" aria-controls="laPanel">${n} <span class="ar-subtab-n"></span></button>`).join('');
      tabs.classList.remove('tab-slide');
    }
    const count = !d ? {} : rule ? { hold: d.book.positions.length, trades: d.book.trades_total } : { bars: d.positions.length, orders: d.orders.length, watch: ((d.watch || {}).items || []).length };
    tabs.querySelectorAll('.ar-subtab').forEach((t) => {
      const on = t.dataset.t === tab, n = t.querySelector('.ar-subtab-n'), c = count[t.dataset.t] ? int(count[t.dataset.t]) : '';
      t.classList.toggle('active', on); t.setAttribute('aria-selected', String(on)); t.tabIndex = on ? 0 : -1;
      if (n.textContent !== c) n.textContent = c;
    });
    if (window.SAUi) window.SAUi.slideTabs(tabs);
    panel.setAttribute('aria-labelledby', `laTab-${tab}`);
    if (!d) return;
    put(panel, { compare: () => compareHtml(d.arena, S.ov.preview), hold: () => bookHold(d.book) + arenaPart(d.arena, '보유', (a) => holdHtml(a.positions)), trades: () => bookTrades(d.book) + arenaPart(d.arena, '체결', (a) => ordersHtml(a.orders, a.journals)),
      watch: () => watchHtml(d.watch, b), bars: () => barsHtml(d.positions), orders: () => ordersHtml(d.orders, d.journals) }[tab]());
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
  /* 목록 응답에는 지난 기록이 없어, 고르지 않은 감시 봇의 선은 한 봇씩 받아 5분 동안 씀 (마지막 점은 목록의 지금 수익률) */
  async function fillCurves() {
    if (S.filling || !S.ov) return;
    S.filling = true;
    try {
      for (const { id, attempt_no: n } of [...S.ov.nocode_bots]) {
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
          ...linked(S.ov, b).map((a) => a.id == null ? a : api(`/agents/${a.id}`).then((d) => ({ ...a, ...d.agent, daily_diffs: d.daily_diffs, positions: d.positions, orders: d.orders, journals: d.journals }), (e) => ({ ...a, error: e.message })))]);
        if (stale()) return;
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
      errs: [!z && `규칙 봇: ${book.reason.message}`, !a && `감시 봇: ${arena.reason.message}`].filter(Boolean) };
    if (!current()) { const f = botsOf(S.ov)[0]; S.key = f ? keyOf(f) : null; S.detail = null; }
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
    $('#laModalTitle').textContent = b ? '감시 봇 설정' : '새 감시 봇';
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
    const m = $('#laModal');
    let down = null;                               // 입력칸에서 끌다가 바깥에서 떼도 닫히지 않게
    m.addEventListener('pointerdown', (e) => { down = e.target; });
    m.addEventListener('click', (e) => { if (e.target.closest('[data-close]') || (e.target === m && down === m)) closeForm(); });
    m.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') { closeForm(); return; }
      if (e.key !== 'Tab') return;
      const L = [...m.querySelectorAll('button, input, select, textarea')].filter((x) => !x.disabled && x.offsetParent), a = L[0], z = L[L.length - 1];
      if (e.shiftKey && document.activeElement === a) { e.preventDefault(); z.focus(); } else if (!e.shiftKey && document.activeElement === z) { e.preventDefault(); a.focus(); }
    });
    form().addEventListener('change', syncForm);
    form().addEventListener('submit', save);
    new MutationObserver(poll).observe($('#abQuantPane'), { attributes: true, attributeFilter: ['hidden'] });
    document.addEventListener('visibilitychange', poll);
    poll();
  }
  window.__labArena = { statusHtml, chipsHtml, listHtml, headHtml, ruleB1, nocodeB1, gapOf, curveOf, linesOf, legendHtml, bookHold, bookTrades, compareHtml, linked, diffsHtml, holdHtml, ordersHtml, barOf, barsHtml, watchHtml, toForm, toConfig, usage, BASE };
  if ($('#laRoot')) bind();
})();
