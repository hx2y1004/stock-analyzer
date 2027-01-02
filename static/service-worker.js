/* StockAnalyzer Service Worker
 * - 정적 자산(쉘) 캐싱: cache-first
 * - API/HTML: network-first (오프라인 시 캐시 폴백)
 *
 * 캐시 버전을 올리면 사용자는 다음 방문 시 새 자산을 받습니다.
 */
const CACHE_VERSION = 'sa-v309';
const STATIC_CACHE  = `${CACHE_VERSION}-static`;
const RUNTIME_CACHE = `${CACHE_VERSION}-runtime`;
const RUNTIME_MAX   = 50;    // 런타임 캐시 최대 항목 수 (넘으면 오래된 것부터 삭제)

// 개인 데이터 API: 기기에 남지 않도록 캐시에 절대 저장하지 않고 네트워크로만 보낸다
const PRIVATE_PREFIXES = ['/api/portfolio', '/api/trading', '/api/me', '/api/watchlist',
                          '/api/alerts', '/api/admin', '/api/push', '/api/bots/',
                          '/api/notifications', '/api/signal-subscription', '/api/arena'];
const isPrivate = (path) => PRIVATE_PREFIXES.some((p) => path.startsWith(p));

// 런타임 캐시 상한: cache.keys() 는 넣은 순서이므로 앞쪽(오래된 것)부터 지운다
function trimCache(name, max) {
  return caches.open(name).then((c) => c.keys().then((keys) => {
    if (keys.length <= max) return;
    return Promise.all(keys.slice(0, keys.length - max).map((k) => c.delete(k)));
  })).catch(() => {});
}
function putRuntime(req, res) {
  const copy = res.clone();
  caches.open(RUNTIME_CACHE)
    .then((c) => c.put(req, copy))
    .then(() => trimCache(RUNTIME_CACHE, RUNTIME_MAX))
    .catch(() => {});
}

const PRECACHE_URLS = [
  '/',
  '/trading',
  '/portfolio',
  '/static/css/style.css',
  '/static/css/nav_glass.css',
  '/static/js/theme.js',
  '/static/js/main.js',
  '/static/js/nav_glass.js',
  '/static/js/logo.js',
  '/static/js/hsort.js',
  '/static/manifest.json',
  '/static/icons/icon-192.png',
  '/static/icons/icon-512.png',
  '/static/icons/icon-180.png',
];

// ── 설치: 핵심 정적 자원 프리캐시 ──
self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(STATIC_CACHE)
      .then((cache) => cache.addAll(PRECACHE_URLS).catch(() => {}))
      .then(() => self.skipWaiting())
  );
});

// ── 활성화: 옛 버전 캐시 정리 ──
self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(
        keys.filter((k) => !k.startsWith(CACHE_VERSION))
            .map((k) => caches.delete(k))
      ))
      .then(() => self.clients.claim())
  );
});

// ── fetch 핸들러 ──
self.addEventListener('fetch', (event) => {
  const req = event.request;
  if (req.method !== 'GET') return;

  const url = new URL(req.url);

  // 외부 도메인은 패스 (CDN 등)
  if (url.origin !== self.location.origin) return;

  // 로그인(OAuth)·로그아웃은 서비스 워커가 손대지 않는다: 리다이렉트·쿠키 응답을 캐시하거나 오프라인 폴백으로
  // 옛 화면을 돌려주면 iOS PWA(standalone)에서 로그인이 꼬일 수 있다
  if (url.pathname.startsWith('/auth/') || url.pathname.startsWith('/oauth/') || url.pathname.startsWith('/mcp/') || url.pathname.startsWith('/.well-known/') || url.pathname.startsWith('/login') || url.pathname.startsWith('/logout')) return;

  // 핵심 정적 자산(JS/CSS): network-first (배포 시 즉시 반영되도록)
  // 오프라인이거나 네트워크 실패 시에만 캐시 사용
  // /static/js/* · /static/css/* 전체와 manifest 포함
  if (url.pathname.startsWith('/static/js/')
      || url.pathname.startsWith('/static/css/')
      || url.pathname === '/static/manifest.json') {
    event.respondWith(
      fetch(req)
        .then((res) => {
          const copy = res.clone();
          caches.open(STATIC_CACHE).then((c) => c.put(req, copy)).catch(() => {});
          return res;
        })
        .catch(() => caches.match(req))
    );
    return;
  }

  // 개인 데이터(포트폴리오 · 모의투자 · 관심종목 · 알림 등): 캐시 저장 · 폴백 없이 네트워크만
  if (isPrivate(url.pathname)) {
    event.respondWith(fetch(req));
    return;
  }

  // 폴링용 엔드포인트: 절대 캐싱 안 함 (실시간 진행률 · sa-v246 홈 주요 지수 15초 · sa-v275 섹터맵 1분 · sa-v277 섹터 창 3초 갱신)
  if (url.pathname === '/api/trends/status' || url.pathname === '/api/market/indices-live'
      || url.pathname === '/api/market/sectormap-live') {
    event.respondWith(fetch(req));
    return;
  }

  // API 경로: network-first (실시간성 중요)
  if (url.pathname.startsWith('/api/') || url.pathname.startsWith('/analyze')) {
    event.respondWith(
      fetch(req)
        .then((res) => {
          if (res.ok && !res.redirected && res.type === 'basic') {      // 정상 응답만 (리다이렉트·오류는 저장 안 함)
            putRuntime(req, res);
          }
          return res;
        })
        .catch(() => caches.match(req))
    );
    return;
  }

  // HTML 네비게이션: network-first → 오프라인이면 캐시된 '/' 반환
  if (req.mode === 'navigate' || (req.headers.get('accept') || '').includes('text/html')) {
    event.respondWith(
      fetch(req)
        .then((res) => {
          if (res.ok && !res.redirected && res.type === 'basic') {      // 정상 응답만 (리다이렉트·오류는 저장 안 함)
            putRuntime(req, res);
          }
          return res;
        })
        .catch(() => caches.match(req).then((m) => m || caches.match('/')))
    );
    return;
  }

  // 정적 자산: cache-first
  event.respondWith(
    caches.match(req).then((cached) => {
      if (cached) return cached;
      return fetch(req).then((res) => {
        if (res.ok && res.type === 'basic') putRuntime(req, res);
        return res;
      });
    })
  );
});

// ── 웹 푸시: 서버 JSON {title, body, url, tag} → 알림 표시 ──
self.addEventListener('push', (event) => {
  let d = {};
  try { d = event.data ? event.data.json() : {}; } catch (e) { d = { body: event.data ? event.data.text() : '' }; }
  const title = d.title || 'StockAnalyzer';
  const options = {
    body: d.body || '',
    icon: '/static/icons/icon-192.png',
    badge: '/static/icons/badge-96.png',   // 상단바용: 투명 배경 + 흰 모양 (안드로이드는 알파만 사용)
    data: { url: d.url || '/' },
    tag: d.tag || undefined,          // 같은 tag 는 새 알림이 이전 것을 대체 (중복 방지)
    renotify: !!d.tag,
  };
  event.waitUntil(self.registration.showNotification(title, options));
});

// ── 알림 클릭: 열린 앱/탭이 있으면 그 창으로 이동, 없으면 새로 열기 ──
self.addEventListener('notificationclick', (event) => {
  event.notification.close();
  const target = new URL((event.notification.data && event.notification.data.url) || '/', self.location.origin).href;
  event.waitUntil((async () => {
    const wins = await clients.matchAll({ type: 'window', includeUncontrolled: true });
    // 이미 그 종목(/stock/<ticker>) 화면이 열려 있으면 그 탭을 앞으로
    const same = wins.find((w) => w.url === target);
    if (same) { try { await same.focus(); return; } catch (e) { /* 아래로 */ } }
    for (const w of wins) {
      if (new URL(w.url).origin === self.location.origin) {
        try { await w.focus(); } catch (e) { /* 포커스 불가 환경 */ }
        if ('navigate' in w) { try { await w.navigate(target); return; } catch (e) { /* 아래에서 새 창 */ } }
        else return;
      }
    }
    if (clients.openWindow) await clients.openWindow(target);
  })());
});

