/* sa-v300 유리 내비게이션 동작 (5개 화면 공통, 모양은 nav_glass.css).
   ① 하단 독: 아래로 스크롤하면 아이콘만, 위로 올리면 다시 아이콘 + 이름  ② 헤더 확장 검색  ③ 좌우로 밀어 옆 메뉴로 이동(≤900px)
   pagereveal 은 첫 화면을 그리기 전에 오므로 <head> 에서 바로 실행한다. */
(function () {
  'use strict';
  const TABS = ['/', '/screener', '/ai-bots', '/trading', '/portfolio'];
  const DIR_KEY = 'saNavDir', DEBOUNCE = 200, EDGE = 24;
  const tabOf = (path) => TABS.indexOf(path);
  const root = document.documentElement;
  const mq = (q) => !!window.matchMedia && matchMedia(q).matches;

  // ── 판정 식 (화면 없이 시험할 수 있게 따로 둔다) ──
  const rules = {
    // 8px 움직인 뒤 한 번만 정한다. 수평이 뚜렷할 때만 'h'
    axis: (dx, dy) => (Math.max(Math.abs(dx), Math.abs(dy)) < 8 ? null : Math.abs(dx) > Math.abs(dy) * 1.25 ? 'h' : 'v'),
    // 속도(px/ms, 부호 있음): 놓기 직전 0.1초와 전체 평균 중 빠른 쪽 (느린 기기는 이벤트가 띄엄띄엄 와서 직전 값만으로는 모자란다). 되돌리는 중이면 직전 값
    speed: (dx, recent, avg) => (recent * dx < 0 || Math.abs(recent) >= Math.abs(avg) ? recent : avg),
    // 폭의 22% 이상 밀었거나 빠르게 튕겼을 때. 빠르게 되돌리며 놓으면 취소
    commit: (dx, v, w) => {
      const back = v * dx < 0 && Math.abs(v) >= 0.35;
      return !back && (Math.abs(dx) >= w * 0.22 || (Math.abs(dx) > 48 && Math.abs(v) >= 0.35));
    },
    // 독 접기. y 는 문서 범위로 자른 값 (iOS 끝 튕김을 위로 올린 것으로 보지 않게)
    compact: (on, last, y) => (y <= 24 ? false : y > 48 && y - last > 3 ? true : last - y > 3 ? false : on),
  };

  // ── 화면 전환: 메인 메뉴 사이를 누르거나 밀어 옮길 때만. 뒤로 가기는 브라우저 자체 동작과 겹치지 않게 뺀다 ──
  window.addEventListener('pageswap', (e) => {
    if (!e.viewTransition) return;
    const a = e.activation, to = a && a.entry && a.entry.url ? tabOf(new URL(a.entry.url).pathname) : -1;
    if (to < 0 || tabOf(location.pathname) < 0 || to === tabOf(location.pathname) || a.navigationType === 'traverse') e.viewTransition.skipTransition();
  });
  window.addEventListener('pagereveal', (e) => {
    let dir = null;
    try {
      const s = JSON.parse(sessionStorage.getItem(DIR_KEY) || 'null');
      sessionStorage.removeItem(DIR_KEY);
      if (s && s.to === location.pathname && Date.now() - s.at < 10000) dir = s.dir;
    } catch (err) { /* 저장소를 못 쓰면 방향 없이 */ }
    if (!dir || !e.viewTransition) return;
    root.dataset.saNav = dir;
    const done = () => { delete root.dataset.saNav; };
    e.viewTransition.finished.then(done, done);
  });

  function initDock(dock) {
    let last = window.scrollY, on = false, queued = false;
    const run = () => {
      queued = false;
      const y = Math.max(0, Math.min(window.scrollY, root.scrollHeight - window.innerHeight));
      const next = rules.compact(on, last, y);
      if (Math.abs(y - last) > 3 || y <= 24) last = y;
      if (next !== on) { on = next; dock.classList.toggle('is-compact', on); }
    };
    window.addEventListener('scroll', () => { if (!queued) { queued = true; requestAnimationFrame(run); } }, { passive: true });
    const home = tabOf(location.pathname);
    const set = (i) => {
      dock.style.setProperty('--sa-i', i);
      dock.querySelectorAll('.sa-dock-link').forEach((a, k) => a.classList.toggle('active', k === i));
    };
    dock.addEventListener('click', (e) => {                      // 새 화면이 오기 전에 알약부터 옮긴다
      const a = e.target.closest('.sa-dock-link');
      if (a && !e.defaultPrevented && !e.metaKey && !e.ctrlKey && !e.shiftKey) set(tabOf(a.getAttribute('href')));
    });
    return { set, reset: () => set(Math.max(0, home)) };
  }

  function initSwipe(dockCtl, dock) {
    const at = tabOf(location.pathname);
    if (at < 0) return { reset() {} };                          // 종목 상세 등에서는 쓰지 않는다
    const SKIP = 'canvas, .tv-lightweight-charts, #chartContainer, .subtabs, .screener-table-wrap, table, input, textarea, select, button, '
      + '[contenteditable], [role="tablist"], [role="slider"], [role="dialog"], [aria-modal="true"], .header, .sa-glass-dock';
    const OPEN = '.modal-overlay:not(.hidden):not([hidden]), .al-overlay, .notify-panel';
    // 가로로 스크롤되는 곳이나 화면에 고정된 것(모달 · 비교 바 등) 위에서 시작했으면 그쪽에 맡긴다
    const owned = (el) => {
      for (let n = el; n && n !== document.body; n = n.parentElement) {
        const cs = getComputedStyle(n);
        if (cs.position === 'fixed' || (n.scrollWidth > n.clientWidth + 4 && /auto|scroll/.test(cs.overflowX))) return true;
      }
      return false;
    };
    const shown = (sel) => [...document.querySelectorAll(sel)].some((n) => n.offsetWidth > 0);
    // 화면 안에 이미 좌우로 넘기는 탭이 있으면 그쪽이 먼저다. 끝 탭에서 더 밀 때만 메뉴가 넘어간다 (step: 1 다음 · -1 이전)
    const inner = (el, step) => {
      if (mq('(max-width: 640px)') && el.closest('#mdCardMain')) {                    // 홈 지수 | 매크로 (main.js bindMdSwipe)
        return document.getElementById('mdCardMain').classList.contains('mt-macro') ? step < 0 : step > 0;
      }
      if (mq('(max-width: 767px)') && el.closest('.sc-panel')) {                      // 발굴 하위 탭 (screener.js bindSwipe)
        const tabs = [...document.querySelectorAll('.sc-tab')], k = tabs.findIndex((t) => t.classList.contains('active'));
        return step > 0 ? k < tabs.length - 1 : k > 0;
      }
      return false;
    };
    let s = null, leaving = false;                              // s: 지금 손가락 { x, y, el, mode, pts, step }
    const still = mq('(prefers-reduced-motion: reduce)');
    const body = () => [...document.body.children].filter((n) => n.offsetWidth && !n.matches('.header, .sa-glass-dock')
      && getComputedStyle(n).position !== 'fixed');
    const follow = (dx) => {
      const W = window.innerWidth, step = dx < 0 ? 1 : -1, end = !TABS[at + step];
      dock.style.setProperty('--sa-drag', (Math.max(-1, Math.min(1, -dx / W)) * (end ? 0.12 : 0.7)).toFixed(3));
      if (!still) root.style.setProperty('--sa-dx', `${Math.round(Math.max(-36, Math.min(36, dx * (end ? 0.05 : 0.16))))}px`);
    };
    const settle = () => {
      root.classList.remove('sa-dragging');
      dock.style.removeProperty('--sa-drag');
      root.style.removeProperty('--sa-dx');
      setTimeout(() => { if (!s && !leaving) document.querySelectorAll('.sa-swipe').forEach((n) => n.classList.remove('sa-swipe')); }, 260);
    };
    document.addEventListener('touchstart', (e) => {
      if (s && s.mode === 'h') settle();                        // 두 번째 손가락이 닿으면 그만둔다
      s = null;
      const t = e.touches[0], el = e.target, vv = window.visualViewport;
      if (leaving || e.touches.length !== 1 || !mq('(max-width: 900px)') || !el.closest || (vv && vv.scale > 1.01)) return;
      if (t.clientX < EDGE || t.clientX > window.innerWidth - EDGE) return;           // 화면 끝은 기기의 뒤로 가기 제스처 자리
      if (root.classList.contains('sa-searching') || el.closest(SKIP) || owned(el) || shown(OPEN)) return;
      s = { x: t.clientX, y: t.clientY, at: e.timeStamp, el, mode: null, pts: [[e.timeStamp, t.clientX]] };
    }, { passive: true });
    document.addEventListener('touchmove', (e) => {
      if (!s) return;
      const t = e.touches[0], dx = t.clientX - s.x;
      if (!s.mode) {
        s.mode = rules.axis(dx, t.clientY - s.y);
        if (!s.mode) return;
        if (s.mode === 'v' || !e.cancelable || inner(s.el, dx < 0 ? 1 : -1)) { s = null; return; }
        s.step = dx < 0 ? 1 : -1;
        body().forEach((n) => n.classList.add('sa-swipe'));
        root.classList.add('sa-dragging');
      }
      if (e.cancelable) e.preventDefault();                     // 수평으로 정해진 뒤에는 화면이 위아래로 흔들리지 않게
      s.pts.push([e.timeStamp, t.clientX]);
      while (s.pts.length > 2 && e.timeStamp - s.pts[0][0] > 100) s.pts.shift();
      follow(dx * s.step < 0 ? dx : 0);                         // 처음 정한 방향으로만
    }, { passive: false });
    const end = (e) => {
      const g = s;
      s = null;
      if (!g || g.mode !== 'h') return;
      const t = e.changedTouches[0], dx = t.clientX - g.x, p = g.pts[0];
      const v = rules.speed(dx, (t.clientX - p[1]) / Math.max(1, e.timeStamp - p[0]), dx / Math.max(1, e.timeStamp - g.at));
      const to = TABS[at + g.step];
      if (e.type !== 'touchend' || !to || dx * g.step >= 0 || !rules.commit(dx, v, window.innerWidth)) { settle(); return; }
      leaving = true;
      root.classList.remove('sa-dragging');
      dock.style.removeProperty('--sa-drag');
      dockCtl.set(at + g.step);
      try { sessionStorage.setItem(DIR_KEY, JSON.stringify({ to, dir: g.step > 0 ? 'next' : 'prev', at: Date.now() })); } catch (err) { /* 방향 없이 이동 */ }
      location.href = to;
      setTimeout(() => { if (leaving) reset(); }, 8000);         // 이동이 취소됐으면 제자리로
    };
    document.addEventListener('touchend', end, { passive: true });
    document.addEventListener('touchcancel', end, { passive: true });
    const reset = () => { leaving = false; s = null; dockCtl.reset(); settle(); };
    return { reset };
  }

  function initSearch() {
    const $ = (id) => document.getElementById(id);
    const btn = $('hsOpen'), form = $('hsForm'), input = $('hsInput'), panel = $('hsPanel'), list = $('hsList'), msg = $('hsMsg'), quick = $('hsQuick'), scrim = $('hsScrim');
    if (!btn || !form || !panel) return { close() {} };
    let open = false, items = [], cur = -1, seq = 0, timer = 0, ctrl = null, gotFor = null, composing = false, going = false;
    const goto = (sym) => { going = true; location.href = `/stock/${encodeURIComponent(sym)}`; };
    // 모바일 키보드가 올라오면 보이는 높이가 줄어든다 → 그 안에서 끝까지 스크롤되게
    const fit = () => {
      if (!open) return;
      const top = document.querySelector('.header').getBoundingClientRect().bottom, vv = window.visualViewport;
      panel.style.top = `${top}px`;
      panel.style.maxHeight = `${Math.max(120, (vv ? vv.height + vv.offsetTop : window.innerHeight) - top - 18)}px`;
    };
    const mark = (i) => {
      cur = i;
      [...list.children].forEach((n, k) => n.setAttribute('aria-selected', String(k === i)));
      if (i < 0) { input.removeAttribute('aria-activedescendant'); return; }
      input.setAttribute('aria-activedescendant', list.children[i].id);
      list.children[i].scrollIntoView({ block: 'nearest' });
    };
    // text: 목록 대신 보일 안내 (null 이면 목록). 입력칸이 비어 있으면 빠른 선택. 글자를 치면 첫 답이 올 때까지 그대로 두어 깜빡이지 않게 한다
    const paint = (text) => {
      const chips = open && !text && !input.value.trim();
      quick.hidden = !chips;
      list.replaceChildren(...items.map((it, i) => {
        const a = document.createElement('a'), name = document.createElement('span'), sub = document.createElement('span');
        a.className = 'hs-item'; a.id = `hsItem${i}`; a.href = `/stock/${encodeURIComponent(it.symbol)}`; a.tabIndex = -1;
        a.setAttribute('role', 'option');
        if (window.renderStockLogo) a.insertAdjacentHTML('beforeend', window.renderStockLogo(it.symbol, it.name, 'sm'));
        name.className = 'hs-name'; name.textContent = it.name || it.symbol;
        sub.className = 'hs-sub'; sub.textContent = [it.symbol, it.exchange].filter(Boolean).join(' · ');
        a.append(name, sub);
        return a;
      }));
      mark(-1);
      msg.hidden = !text;
      msg.textContent = text || '';
      panel.hidden = !items.length && !text && !chips;
      input.setAttribute('aria-expanded', String(!!items.length));
      fit();
    };
    async function search(q) {
      const my = ++seq;
      if (ctrl) ctrl.abort();
      ctrl = window.AbortController ? new AbortController() : null;
      try {
        const r = await fetch(`/api/search?q=${encodeURIComponent(q)}`, ctrl ? { signal: ctrl.signal } : {});
        if (!r.ok) throw new Error(r.status);
        const got = await r.json();
        if (my !== seq || !open) return;                        // 늦게 온 예전 답
        items = (Array.isArray(got) ? got : []).filter((x) => x && x.symbol);
        gotFor = q;
        paint(items.length ? null : '검색 결과가 없습니다.');
      } catch (e) {
        if (my !== seq || !open) return;
        items = []; gotFor = null;
        paint('검색하지 못했습니다. 잠시 후 다시 시도해 주세요.');
      }
    }
    const typed = () => {
      clearTimeout(timer);
      const q = input.value.trim();
      if (!q) { seq += 1; items = []; gotFor = null; paint(null); return; }
      if (q !== gotFor) timer = setTimeout(() => search(q), DEBOUNCE);
    };
    function show() {
      open = true;
      going = false;
      form.hidden = false;
      scrim.hidden = false;
      root.classList.add('sa-searching');
      btn.setAttribute('aria-expanded', 'true');
      paint(null);
      input.focus({ preventScroll: true });                     // iOS 는 누른 그 순간에 불러야 키보드가 뜬다
      fit();
    }
    function close(back) {
      if (!open) return;
      open = false;
      clearTimeout(timer);
      seq += 1;
      if (ctrl) ctrl.abort();
      input.value = '';
      items = []; gotFor = null;
      paint(null);
      form.hidden = scrim.hidden = true;
      root.classList.remove('sa-searching');
      btn.setAttribute('aria-expanded', 'false');
      if (back) btn.focus({ preventScroll: true }); else input.blur();
    }
    btn.addEventListener('click', show);
    $('hsCancel').addEventListener('click', () => close(true));
    input.addEventListener('input', typed);
    input.addEventListener('compositionstart', () => { composing = true; });
    input.addEventListener('compositionend', () => { composing = false; });
    input.addEventListener('keydown', (e) => {
      if (e.isComposing || !items.length || (e.key !== 'ArrowDown' && e.key !== 'ArrowUp')) return;
      e.preventDefault();
      mark((cur + (e.key === 'ArrowDown' ? 1 : cur < 0 ? 0 : -1) + items.length) % items.length);
    });
    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      const q = input.value.trim();
      if (composing || going || !q) return;                     // 한글을 조합하는 중의 Enter 는 글자 확정
      if (cur >= 0) { goto(items[cur].symbol); return; }
      const code = items.find((x) => x.symbol.toUpperCase() === q.toUpperCase());
      if (code) { goto(code.symbol); return; }
      if (q !== gotFor) { clearTimeout(timer); await search(q); if (!open || q !== input.value.trim()) return; }
      if (items.length) goto((items.find((x) => x.symbol.toUpperCase() === q.toUpperCase()) || items[0]).symbol);
    });
    document.addEventListener('keydown', (e) => { if (open && e.key === 'Escape' && !e.isComposing) { e.preventDefault(); close(true); } });
    document.addEventListener('click', (e) => { if (open && !e.target.closest('.hs-box, .hs-panel, #hsOpen')) close(false); });
    if (window.visualViewport) ['resize', 'scroll'].forEach((ev) => visualViewport.addEventListener(ev, fit));
    window.addEventListener('resize', fit);
    return { close: () => close(false) };
  }

  function init() {
    const dock = document.getElementById('saDock');
    if (!dock) return;
    const ctl = initDock(dock), swipe = initSwipe(ctl, dock), search = initSearch();
    // 뒤로 가기로 되살아난 화면(bfcache)은 떠날 때 모양 그대로다 → 처음 상태로
    window.addEventListener('pageshow', (e) => { if (e.persisted) { ctl.reset(); swipe.reset(); search.close(); } });
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init); else init();
  window.SANav = { TABS, rules };
})();
