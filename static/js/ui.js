/* 여러 화면이 같이 쓰는 짧은 움직임 (sa-v282). 모양 · 시간은 style.css 'sa-v282' 묶음, 여기서는 위치와 높이만 잰다.
   slideTabs(box): 켜진 버튼(.active · .on)을 따라 움직이는 표시 1개. 탭을 바꾸는 기존 코드는 그대로 두고 class 변화만 지켜본다.
   fold(panel, open): 버튼으로 여닫는 패널을 높이로 펼치고 접는다. */
window.SAUi = (function () {
  'use strict';
  const SLIDE_MS = 180, FOLD_MS = 200, EASE = 'cubic-bezier(0.22, 1, 0.36, 1)';
  // 화면에 처음부터 있는 탭 묶음 (다섯 화면 공통). 나중에 그리는 묶음은 그린 쪽에서 slideTabs 를 부른다
  const GROUPS = '.ah-period-tabs, .mv-tabs, .md-mtabs, .hb-news-tabs, .ct-tf, #planModeTabs, .analysis-tabs, .ar-seg, .ar-subtabs, '
    + '.sc-tabs, .sc-seg, .lb-bot-filter, .pa-seg, .im-tabs, .hm-mode, .tr-kpi-mode';
  const reduced = () => !!window.matchMedia && matchMedia('(prefers-reduced-motion: reduce)').matches;

  // 주소(?tab=) · 저장된 탭으로 첫 화면을 맞추는 동안에는 미끄러지지 않는다
  let settled = document.readyState !== 'loading';
  if (!settled) document.addEventListener('DOMContentLoaded', () => requestAnimationFrame(() => { settled = true; }));

  function slideTabs(box) {
    if (!box || box.querySelector(':scope > .tab-ind') || !window.MutationObserver || !window.ResizeObserver) return;
    const ind = document.createElement('span');
    ind.className = 'tab-ind';
    ind.setAttribute('aria-hidden', 'true');
    ind.hidden = true;
    box.classList.add('tab-slide');
    box.appendChild(ind);
    let at = '', last = null, moved = -SLIDE_MS;   // at: 지금 놓인 자리 ('' = 아직 없음 · 숨은 화면), last: 그 자리의 버튼
    // 폭은 getComputedStyle, 자리는 버튼 가운데로 잰다: 소수점까지 맞고, 누르는 동안의 scale(0.97) 에도 값이 흔들리지 않는다
    const measure = (b) => {
      const r = b.getBoundingClientRect(), o = box.getBoundingClientRect(), cs = getComputedStyle(b);
      const w = parseFloat(cs.width), h = parseFloat(cs.height);
      return [r.left + r.width / 2 - w / 2 - o.left - box.clientLeft + box.scrollLeft, w, r.top + r.height / 2 - h / 2 - o.top - box.clientTop + box.scrollTop, h]
        .map((v) => Math.round(v * 100) / 100);
    };
    // 다른 버튼이 켜졌을 때만 미끄러진다. 처음 놓을 때와 폭이 바뀔 때(창 크기 · 글꼴 · 숨은 탭이 다시 보일 때 · 옆 버튼이 생길 때)는 바로 옮기고,
    // 움직이는 중에 폭이 바뀌면 끊지 않고 새 자리로 이어 간다
    const place = () => {
      const b = box.querySelector(':scope > button.active, :scope > button.on');
      if (!b || !b.offsetWidth) { at = ''; ind.hidden = true; return; }
      const [x, w, y, h] = measure(b), to = [x, w, y, h].join();
      if (to === at) return;
      const jump = !at || !settled || (b === last && performance.now() - moved >= SLIDE_MS);
      at = to;
      last = b;
      ind.hidden = false;
      if (jump) ind.style.transition = 'none'; else moved = performance.now();
      ind.style.width = `${w}px`;
      ind.style.transform = `translateX(${x}px)`;
      ind.style.setProperty('--tab-y', `${y}px`);
      ind.style.setProperty('--tab-h', `${h}px`);
      if (jump) { void ind.offsetWidth; ind.style.transition = ''; }
    };
    new MutationObserver(place).observe(box, { subtree: true, attributes: true, attributeFilter: ['class'] });
    const ro = new ResizeObserver(place);
    ro.observe(box);
    box.querySelectorAll(':scope > button').forEach((b) => ro.observe(b));
    place();
  }

  const running = new WeakMap();                // panel → { anim, open }
  function fold(panel, open) {
    const cur = running.get(panel);
    if (cur) {                                   // 움직이는 중에 다시 누르면 그 자리에서 되돌아간다
      if (cur.open !== open) { cur.open = open; cur.anim.reverse(); }
      return;
    }
    panel.hidden = false;
    if (reduced() || !panel.animate || !panel.offsetHeight) { panel.hidden = !open; return; }
    const cs = getComputedStyle(panel), gap = parseFloat(getComputedStyle(panel.parentElement).rowGap) || 0;
    const full = { height: `${panel.offsetHeight}px`, paddingTop: cs.paddingTop, paddingBottom: cs.paddingBottom, marginBottom: cs.marginBottom, opacity: 1 };
    const none = { height: '0px', paddingTop: '0px', paddingBottom: '0px', marginBottom: `${-gap}px`, opacity: 0 };
    panel.style.overflow = 'hidden';
    const st = { open, anim: panel.animate(open ? [none, full] : [full, none], { duration: FOLD_MS, easing: EASE }) };
    running.set(panel, st);
    st.anim.onfinish = st.anim.oncancel = () => {
      running.delete(panel);
      panel.style.overflow = '';
      panel.hidden = !st.open;
    };
  }

  document.querySelectorAll(GROUPS).forEach(slideTabs);
  // iOS Safari 는 화면에 터치 리스너가 하나라도 있어야 버튼의 :active 모양을 그린다
  document.addEventListener('touchstart', () => {}, { passive: true });
  return { slideTabs, fold };
})();
