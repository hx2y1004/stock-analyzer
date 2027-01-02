// 회사 로고 공통 컴포넌트 — 모든 페이지가 notify.js 보다 먼저 불러온다.
//   renderStockLogo(ticker, name, 'xs' | 'sm' | 'md' | 'lg')  →  HTML 문자열
//   xs 22px (자동완성·비교 칩) · sm 24px (AI 봇·거래 내역) · md 32px (포트폴리오·모의투자, 촘촘한 표·카드에선 CSS 로 28px) · lg 40px (종목 상세 헤더)
//
// 구조: 이니셜 배지(티커별 고유 색)가 바닥에 깔리고, 로고 <img> 는 다 받아진 뒤에만 보인다.
//   실패(onerror)·1x1 투명 이미지(naturalWidth < 8)·그림이 없는 이미지면 <img> 를 지워 이니셜만 남는다 → 깨진 이미지가 보이지 않는다.
//   투명 배경에 흰색으로 그린 로고(Roblox·AppLovin·Uber·Visa 등)는 흰 원에 묻혀 빈 원처럼 보인다 → 픽셀을 보고 어두운 원(.on-dark)에 올린다.
//   한 번 실패한 티커는 메모리(Set)에 기록해, 다른 목록·자동완성에서는 요청 없이 바로 이니셜로 그린다 (같은 탭 안에서는 페이지를 옮겨도 유지).
// 로고 주소는 서버 LOGO_URL_TEMPLATE ({symbol}) → window.SA_LOGO_TPL. 지수(^)·환율(=)은 이니셜만.
//   한국 종목(.KS·.KQ)은 LOGO_KR_URL_TEMPLATE ({symbol} 005930.KS · {code} 005930) → window.SA_LOGO_KR_TPL, 비어 있으면 이니셜만.
(function () {
  const SIZES = { xs: 22, sm: 24, md: 32, lg: 40 };
  const failed = new Set();           // 로고가 실패한 티커 (대문자) — 메모리 Set 이 기준
  const loaded = new Set();           // 성공한 티커 (디버그·테스트용)
  // 같은 탭에서 다른 페이지로 옮겨도 다시 404 를 요청하지 않게 sessionStorage 에도 적어 둔다 (탭을 닫으면 사라짐).
  // 저장소를 못 쓰는 환경(사생활 보호 모드 등)에서도 메모리 Set 만으로 동작한다.
  const KEY = 'sa_logo_failed';
  try { (JSON.parse(sessionStorage.getItem(KEY) || '[]') || []).forEach((t) => failed.add(String(t))); } catch (e) { /* 무시 */ }
  const persist = () => { try { sessionStorage.setItem(KEY, JSON.stringify([...failed].slice(-500))); } catch (e) { /* 무시 */ } };

  // 받은 로고를 32×32 로 줄여 어느 배경에 올릴지 고른다. 'blank' 그림 없음 → 이니셜 · 'dark' 어두운 원 · 'light' 흰 원(기본)
  //   그림 픽셀(투명 제외) 중 흰 바탕에서 보이는 비율이 70% 미만이고 어두운 바탕에서 75% 이상 보이면 'dark'.
  //   배경까지 칠해진 이미지는 그대로 흰 원. 이미지 서버가 픽셀 읽기(CORS)를 막으면 판정 없이 흰 원.
  const N = 32, DARK = [42, 50, 64];  // DARK = style.css .sa-logo img.on-dark 배경
  const tones = new Map();            // 티커 → 판정 (같은 페이지에서 다시 계산하지 않게)
  const LIN = Array.from({ length: 256 }, (_, i) => { const c = i / 255; return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4; });
  const lum = (r, g, b) => 0.2126 * LIN[Math.round(r)] + 0.7152 * LIN[Math.round(g)] + 0.0722 * LIN[Math.round(b)];
  const seen = (x, y) => (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05) >= 1.3;   // 배경과 구분되는 밝기 차이
  const LD = lum(...DARK);
  let ctx = null;
  function toneOf(img) {
    try {
      if (!ctx) {
        const c = document.createElement('canvas');
        c.width = c.height = N;
        ctx = c.getContext('2d', { willReadFrequently: true });
        ctx.imageSmoothingQuality = 'high';
      }
      ctx.clearRect(0, 0, N, N);
      ctx.drawImage(img, 0, 0, N, N);
      const d = ctx.getImageData(0, 0, N, N).data;
      let ink = 0, onW = 0, onD = 0;
      for (let i = 0; i < d.length; i += 4) {
        if (d[i + 3] <= 40) continue;
        const a = d[i + 3] / 255, mix = (bg, k) => d[i + k] * a + bg * (1 - a);
        ink += 1;
        if (seen(lum(mix(255, 0), mix(255, 1), mix(255, 2)), 1)) onW += 1;
        if (seen(lum(mix(DARK[0], 0), mix(DARK[1], 1), mix(DARK[2], 2)), LD)) onD += 1;
      }
      const all = N * N;
      if (ink < all * 0.005 || (ink >= all * 0.97 && onW < all * 0.005)) return 'blank';   // 투명하거나 온통 흰 이미지
      if (ink < all * 0.97 && onW < ink * 0.7 && onD >= ink * 0.75) return 'dark';
    } catch (e) { /* 픽셀을 읽을 수 없음 → 기본 */ }
    return 'light';
  }

  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const norm = (t) => String(t || '').trim().toUpperCase();

  const SALogo = {
    SIZES,
    failed,
    loaded,
    initials(ticker, name) {
      const t = norm(ticker), n = String(name || '').trim();
      if (/\.(KS|KQ)$/.test(t) || /[가-힣]/.test(n.slice(0, 2))) return (n || t).replace(/\s+/g, '').slice(0, 2);
      return t.replace(/[^A-Z0-9]/g, '').slice(0, 2) || n.slice(0, 2).toUpperCase();
    },
    hue(ticker) {
      let h = 0;
      for (const c of norm(ticker)) h = (h * 31 + c.charCodeAt(0)) >>> 0;
      return h % 360;
    },
    url(ticker) {
      const t = norm(ticker), kr = /\.(KS|KQ)$/.test(t), tpl = kr ? window.SA_LOGO_KR_TPL : window.SA_LOGO_TPL;
      if (!t || !tpl || failed.has(t) || /[\^=]/.test(t)) return null;
      const u = tpl.replace('{symbol}', encodeURIComponent(t));
      return kr ? u.replace('{code}', encodeURIComponent(t.slice(0, -3))) : u;
    },
    // <img> 이벤트 처리 (인라인 핸들러에서 호출)
    _ok(img) {
      if (img.naturalWidth < 8) return this._drop(img);    // 1x1 투명 "없음" 이미지
      const t = img.dataset.t;
      if (!tones.has(t)) tones.set(t, toneOf(img));
      if (tones.get(t) === 'blank') return this._drop(img);
      loaded.add(t);
      if (tones.get(t) === 'dark') img.classList.add('on-dark');
      img.classList.add('ok');
    },
    _fail(img) {
      // 아직 한 장도 못 받았으면 이미지 서버가 CORS 를 막는 것일 수 있다 → 픽셀 읽기를 포기하고 한 번만 다시
      if (!loaded.size && img.hasAttribute('crossorigin')) {
        const src = img.getAttribute('src');
        img.removeAttribute('crossorigin');
        img.setAttribute('src', src);
        return;
      }
      this._drop(img);
    },
    _drop(img) {
      const t = img.dataset.t;
      if (t && !failed.has(t)) { failed.add(t); persist(); }
      img.remove();
    },
    html(ticker, name, size = 'md') {
      const cls = typeof size === 'string' && SIZES[size] ? size : null;
      const px = cls ? SIZES[cls] : (Number(size) || SIZES.md);
      const u = this.url(ticker);
      const t = norm(ticker);
      // 크기 클래스가 있으면 CSS 가 크기를 정한다 (화면별로 md 를 28px 로 줄이는 등). 숫자로 주면 그 크기 그대로.
      const sizeStyle = cls ? '' : `--lg-size:${px}px;`;
      return `<span class="sa-logo${cls ? ' sa-logo--' + cls : ''}" style="${sizeStyle}--lg-hue:${this.hue(t)}" aria-hidden="true">` +
        `<span class="sa-logo-init">${esc(this.initials(ticker, name))}</span>` +
        (u ? `<img src="${esc(u)}" alt="" width="${px}" height="${px}" loading="lazy" decoding="async" crossorigin="anonymous" referrerpolicy="no-referrer" data-t="${esc(t)}"` +
             ` onload="SALogo._ok(this)" onerror="SALogo._fail(this)">` : '') +
        `</span>`;
    },
  };
  window.SALogo = SALogo;
  window.renderStockLogo = (ticker, name, sizeClass) => SALogo.html(ticker, name, sizeClass);
})();
