/* 화면 테마 (시스템 · 라이트 · 다크) — window.SATheme. 첫 그리기는 templates/_theme_boot.html 이 맡는다.
 * SA_LIGHT_ENABLED 가 true 가 아니면 늘 다크로 고정하고 아무것도 바꾸지 않는다 (켜고 끄는 곳은 _theme_boot.html 한 곳).
 * 색이 JS 에 있는 화면(차트 등)은 'sa:themechange' 를 듣고 다시 그린다. */
(function () {
  const KEY = 'sa_theme', PREFS = ['system', 'light', 'dark'], NAME = { system: '시스템', light: '라이트', dark: '다크' };
  const root = document.documentElement;
  const enabled = () => window.SA_LIGHT_ENABLED === true;
  const mq = window.matchMedia ? window.matchMedia('(prefers-color-scheme: dark)') : null;
  const still = () => !!window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  const clean = (v) => (PREFS.includes(v) ? v : 'system');

  function read() {
    try { return clean(localStorage.getItem(KEY)); } catch (e) { return null; }
  }
  // 저장소를 못 쓰면(사생활 보호 모드 등) 첫 화면과 같은 다크에서 시작하고, 고른 값은 이 화면에서만 기억한다
  let pref = enabled() ? (read() || 'dark') : 'dark';
  const getPreference = () => (enabled() ? pref : 'dark');
  function resolve(p) {
    if (!enabled()) return 'dark';
    if (p === 'system') return mq && !mq.matches ? 'light' : 'dark';
    return p;
  }
  let shown = root.dataset.colorMode === 'light' ? 'light' : 'dark';

  // 드롭다운 3단 버튼 · 비로그인 순환 버튼의 켜진 표시
  function syncUI() {
    if (!enabled()) return;
    root.dataset.themePref = pref;
    document.querySelectorAll('.pd-theme').forEach((g) => {
      g.dataset.pref = pref;
      g.querySelectorAll('[data-theme-set]').forEach((b) => b.setAttribute('aria-checked', b.dataset.themeSet === pref ? 'true' : 'false'));
    });
    const next = PREFS[(PREFS.indexOf(pref) + 1) % PREFS.length];
    document.querySelectorAll('.theme-cycle').forEach((b) => {
      const t = `화면 테마: ${NAME[pref]} · 누르면 ${NAME[next]}`;
      b.setAttribute('aria-label', t); b.title = t;
    });
  }
  function apply() {
    shown = resolve(pref);
    root.dataset.colorMode = shown;
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute('content', shown === 'light' ? '#ffffff' : '#0b0e14');
    syncUI();
    window.dispatchEvent(new CustomEvent('sa:themechange', { detail: { pref, theme: shown } }));
  }

  function set(p, { animate = true } = {}) {
    if (!enabled() || !PREFS.includes(p) || p === pref) return;
    pref = p;
    try { localStorage.setItem(KEY, p); } catch (e) { /* 이 화면에서만 적용 */ }
    if (!animate || resolve(p) === shown || still() || document.hidden || !document.startViewTransition) { apply(); return; }
    // 콜백 안에서는 화면 그리기가 멈춰 requestAnimationFrame 이 오지 않는다 (기다리면 4초 뒤 전환이 취소됨) → 바로 끝낸다
    root.dataset.themeVt = '';
    const done = () => { if (last === t) delete root.dataset.themeVt; };
    const t = document.startViewTransition(apply);
    last = t;
    t.ready.catch(() => {});
    t.finished.then(done, done);
  }
  let last = null;

  // 다른 탭에서 바꿈 · 기기 설정이 바뀜 → 움직임 없이 바로
  window.addEventListener('storage', (e) => {
    if (!enabled() || (e.key !== KEY && e.key !== null)) return;
    const p = read() || pref;
    if (p !== pref) { pref = p; apply(); }
  });
  // 뒤로 가기로 되살아난 화면은 그동안의 storage 신호를 받지 못했다 → 저장된 값으로 다시 맞춘다
  window.addEventListener('pageshow', (e) => {
    if (!enabled() || !e.persisted) return;
    const p = read() || pref;
    if (p !== pref || resolve(p) !== shown) { pref = p; apply(); }
  });
  const onSystem = () => { if (enabled() && pref === 'system' && resolve(pref) !== shown) apply(); };
  if (mq && mq.addEventListener) mq.addEventListener('change', onSystem);
  else if (mq && mq.addListener) mq.addListener(onSystem);              // iOS 13 이하

  // 프로필 메뉴는 /api/me 뒤에 다시 그려지므로 document 에서 받는다
  document.addEventListener('click', (ev) => {
    const b = ev.target.closest && ev.target.closest('[data-theme-set], .theme-cycle');
    if (!b) return;
    set(b.dataset.themeSet || PREFS[(PREFS.indexOf(pref) + 1) % PREFS.length]);
  });

  // 자료 색(봇 · 비교 선처럼 JS 나 서버가 정한 #rrggbb)을 흰 바탕에서도 보이게 색조는 두고 어둡게만 한다. 다크에서는 그대로.
  // min: 흰색과의 명암비 — 선 · 점 3, 글자 4.5
  function ink(hex, min = 3) {
    if (resolve(getPreference()) !== 'light' || !/^#[0-9a-f]{6}$/i.test(hex)) return hex;
    const c = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
    const lum = (k) => c.reduce((a, v, i) => { const x = Math.floor(v * k) / 255; return a + [0.2126, 0.7152, 0.0722][i] * (x <= 0.04045 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4); }, 0);
    let k = 1;
    while (k > 0 && 1.05 / (lum(k) + 0.05) < min) k -= 0.02;
    return '#' + c.map((v) => Math.floor(v * k).toString(16).padStart(2, '0')).join('');
  }
  // 작은 수익률 비교 차트(아레나 · 실험실 · 모의투자 · 종목 비교)의 글자 · 격자 · 축 색
  const chart = (dark) => (resolve(getPreference()) === 'light'
    ? { text: '#4e5968', grid: 'rgba(15,23,42,0.07)', border: 'rgba(15,23,42,0.12)' }
    : dark || { text: '#8b949e', grid: 'rgba(240,246,252,0.06)' });

  window.SATheme = { ink, chart, getPreference, getResolved: () => resolve(getPreference()), isLight: () => resolve(getPreference()) === 'light', set };

  if (!enabled()) root.dataset.colorMode = 'dark';
  else if (resolve(pref) !== shown) apply();
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', syncUI); else syncUI();
})();
