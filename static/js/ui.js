/* 여러 화면이 같이 쓰는 짧은 움직임 (sa-v282). 모양 · 시간은 style.css 'sa-v282' 묶음, 여기서는 위치와 높이만 잰다.
   slideTabs(box): 버튼들의 .active 를 따라 움직이는 표시 1개. 탭을 바꾸는 기존 코드는 그대로 두고 class 변화만 지켜본다.
   fold(panel, open): 버튼으로 여닫는 패널을 높이로 펼치고 접는다. */
window.SAUi = (function () {
  'use strict';
  const SLIDE_MS = 180, FOLD_MS = 200, EASE = 'cubic-bezier(0.22, 1, 0.36, 1)';
  const reduced = () => !!window.matchMedia && matchMedia('(prefers-reduced-motion: reduce)').matches;

  function slideTabs(box) {
    if (!box || box.querySelector(':scope > .tab-ind') || !window.MutationObserver || !window.ResizeObserver) return;
    const ind = document.createElement('span');
    ind.className = 'tab-ind';
    ind.setAttribute('aria-hidden', 'true');
    ind.hidden = true;
    box.classList.add('tab-slide');
    box.appendChild(ind);
    let at = '', moved = -SLIDE_MS;             // at: 지금 놓인 자리 ('' = 아직 없음 · 숨은 화면)
    // 폭은 getComputedStyle, 자리는 버튼 가운데로 잰다: 소수점까지 맞고, 누르는 동안의 scale(0.97) 에도 값이 흔들리지 않는다
    const measure = (b) => {
      const r = b.getBoundingClientRect(), o = box.getBoundingClientRect(), cs = getComputedStyle(b);
      const w = parseFloat(cs.width), h = parseFloat(cs.height);
      return [r.left + r.width / 2 - w / 2 - o.left - box.clientLeft + box.scrollLeft, w, r.top + r.height / 2 - h / 2 - o.top - box.clientTop + box.scrollTop, h]
        .map((v) => Math.round(v * 100) / 100);
    };
    // 처음 놓을 때와 폭이 바뀔 때는 미끄러지지 않고 바로 옮긴다
    const place = (slide) => {
      const b = box.querySelector(':scope > button.active');
      if (!b || !b.offsetWidth) { at = ''; ind.hidden = true; return; }
      const [x, w, y, h] = measure(b), to = [x, w, y, h].join();
      if (to === at) return;
      const jump = !slide || !at;
      at = to;
      ind.hidden = false;
      if (jump) ind.style.transition = 'none'; else moved = performance.now();
      ind.style.width = `${w}px`;
      ind.style.transform = `translateX(${x}px)`;
      ind.style.setProperty('--tab-y', `${y}px`);
      ind.style.setProperty('--tab-h', `${h}px`);
      if (jump) { void ind.offsetWidth; ind.style.transition = ''; }
    };
    new MutationObserver(() => place(true)).observe(box, { subtree: true, attributes: true, attributeFilter: ['class'] });
    // 창 크기 · 글꼴 · 숨은 탭이 다시 보일 때. 움직이는 중에 폭이 바뀌면 끊지 않고 새 자리로 이어 간다
    const ro = new ResizeObserver(() => place(performance.now() - moved < SLIDE_MS));
    ro.observe(box);
    box.querySelectorAll(':scope > button').forEach((b) => ro.observe(b));
    place(false);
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

  ['#dashMarketToggle', '.ct-tf', '#planModeTabs', '.analysis-tabs', '.ar-seg'].forEach((q) => document.querySelectorAll(q).forEach(slideTabs));
  // iOS Safari 는 화면에 터치 리스너가 하나라도 있어야 버튼의 :active 모양을 그린다
  document.addEventListener('touchstart', () => {}, { passive: true });
  return { slideTabs, fold };
})();
