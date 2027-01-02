/* 종목 상세 기술적 분석 차트 (Lightweight Charts 4.1)
 *
 * - 모바일: 세로로 쓸면 페이지가 스크롤되고(vertTouchDrag 끔), 가로로 쓸면 차트 이동, 터치를 떼면 크로스헤어 해제
 * - 메인(캔들/라인 + 거래량 + MA/BB/일목) · RSI · MACD 세 차트는 같은 날짜 칸(빈 값 포함)을 가져
 *   논리 범위(봉 번호)와 크로스헤어를 그대로 맞춘다
 * - 상단 고정 범례 바: 크로스헤어가 가리키는 봉(없으면 마지막 봉)의 날짜 · 시고저종 · 등락률 · 거래량
 * - 설정(지표 on/off, 보조 차트, 색상, 기간)은 localStorage 에 저장
 *
 * main.js 가 renderCharts(data) · setChartType · setChartInterval 을 부른다. data 는 /api/chart 의 chart 객체.
 */
(function () {
  const LWC = window.LightweightCharts;
  const RIGHT_OFFSET = 5;
  const RANGE_DAYS = { '1M': 31, '3M': 92, '6M': 183, '1Y': 366 };
  const TRADING_DAYS = { '1D': 1, '3D': 3, '5D': 5 };            // 분·시간봉: 최근 N 거래일
  // 봉 단위별 기간 버튼과 기본 범위 ('BARS' = 최근 INTRA_BARS 봉, 버튼 강조 없음)
  const RANGE_KEYS = { '5m': ['1D', '3D', '5D', 'ALL'], '10m': ['1D', '3D', '5D', '1M', 'ALL'], '1h': ['5D', '1M', '3M', 'ALL'], day: ['1M', '3M', '6M', '1Y', 'ALL'] };
  const DEFAULT_RANGE = { '5m': 'BARS', '10m': 'BARS', '1h': 'BARS', '1d': '6M', '1wk': '1Y', '1mo': 'ALL' };
  const INTRA_IVS = ['5m', '10m', '1h'];
  const REG_OPEN = { 'Asia/Seoul': 540, 'America/New_York': 570, 'Asia/Tokyo': 540, 'Asia/Hong_Kong': 570 };   // 정규장 시작 (거래소 현지 분)
  const REG_CLOSE = { 'Asia/Seoul': 930, 'America/New_York': 960, 'Asia/Tokyo': 930, 'Asia/Hong_Kong': 960 };  // 정규장 마감
  // 화면 테마별 차트 색. render 가 시작할 때 P 에 담는다 (테마가 바뀌면 세 차트를 통째로 다시 그림)
  // grid: 격자는 구름 · 볼린저 채움 위에 그려진다 → 불투명한 색이면 밝은 구름 안에서 검은 십자로 보여 늘 비치는 색을 쓴다
  // ma: 긴 기간일수록 굵게, 긴 것부터 그려 짧은 선이 위에 온다 / bb: [위아래 선, 중심선, 사이 채움] / lines: [전환선, 기준선, 후행선]
  // cloud: [선행스팬 A 선, 선행스팬 B 선, A 가 위일 때 채움, B 가 위일 때 채움] — 봉 색(빨강↑/초록↑)을 따라간다
  const DARK = {
    bg: '#161b22', text: '#8b949e', border: '#30363d', grid: 'rgba(255,255,255,0.03)', ext: '#cbd5e1',
    candle: { us: { up: '#3fb950', down: '#f85149' }, kr: { up: '#f04452', down: '#3182f6' } },      // 초록↑ 빨강↓ / 빨강↑ 파랑↓
    line: '#58a6ff', rsi: '#bc8cff', macd: '#58a6ff', signal: '#f0a500',
    bb: ['#f0c35c', 'rgba(240,195,92,0.45)', 'rgba(215,206,158,0.12)'],
    ma: [['ma120', '#9333b5', 2], ['ma60', '#17a5a6', 2], ['ma20', '#d9273b', 1.5], ['ma5', '#0b9a60', 1.5]],
    cloud: {
      kr: ['#f0727c', '#4f93ea', 'rgba(207,175,175,0.45)', 'rgba(165,185,207,0.45)'],
      us: ['#5cbf72', '#f0727c', 'rgba(172,205,180,0.4)', 'rgba(207,175,175,0.45)'],
    },
    lines: ['#eeac4b', '#2bb97f', '#8b95a1'],
  };
  const LIGHT = {
    bg: '#ffffff', text: '#4e5968', border: 'rgba(15,23,42,0.12)', grid: 'rgba(15,23,42,0.07)', ext: '#475569',
    candle: { us: { up: '#15803d', down: '#dc2626' }, kr: { up: '#d11a3d', down: '#2563eb' } },
    line: '#1d6fd8', rsi: '#7c3aed', macd: '#1d6fd8', signal: '#a16207',
    bb: ['#b7791f', 'rgba(183,121,31,0.5)', 'rgba(217,160,60,0.12)'],
    ma: [['ma120', '#9333b5', 2], ['ma60', '#0f8a8b', 2], ['ma20', '#d9273b', 1.5], ['ma5', '#0b8a55', 1.5]],
    cloud: {
      kr: ['#d9505d', '#2f74d6', 'rgba(224,90,104,0.16)', 'rgba(60,125,220,0.16)'],
      us: ['#2f9a4b', '#d9505d', 'rgba(47,154,75,0.16)', 'rgba(224,90,104,0.16)'],
    },
    lines: ['#c27803', '#16935f', '#7b8794'],
  };
  const _chartPalette = () => ((document.documentElement || {}).dataset || {}).colorMode === 'light' ? LIGHT : DARK;
  let P = DARK;
  const INTRA_BARS = 100;
  const TZ_LABEL = { 'Asia/Seoul': 'KST', 'America/New_York': 'ET' };
  // 분·시간봉 화면 표시 시간대 (X축 · 크로스헤어 · 범례). 세션 · 거래일 판정은 거래소 현지 시계(S.tz, _exDates)로 따로 한다
  const DISPLAY_TZ = 'Asia/Seoul';
  const store = {
    get(k, d) { try { const v = JSON.parse(localStorage.getItem(k)); return v == null ? d : v; } catch (e) { return d; } },
    set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) {} },
  };
  const isMobile = () => window.matchMedia('(max-width: 640px)').matches;
  // main.js 의 최상위 let currentInterval (window 속성이 아니라 이름으로 읽는다)
  // eslint-disable-next-line no-undef
  const curInterval = () => (typeof currentInterval !== 'undefined' ? currentInterval : '1d');

  // ── 상태 ────────────────────────────────────────────────────────────────
  const S = {
    type: 'candlestick',
    ind: Object.assign({ ma: true, bb: false, ichimoku: false, level: false, pattern: false }, store.get('chartInd', {})),
    subs: null,                  // { rsi, macd } — 저장값 없으면 폭에 따라 기본값
    color: store.get('chartColor', 'auto'),   // 'auto' | 'kr' | 'us'
    range: null,                 // 현재 기간 프리셋 (사용자가 직접 확대·이동하면 null)
    data: null, charts: [], main: null, fs: false, mainFit: 0,
    candle: null, vol: null, hoverI: null, liveAt: 0, liveOpen: null,   // 마지막 봉 실시간 반영 (sa-v273)
    ext: null, extLine: null,    // 장외 가격 · 축 라벨 (sa-v278)
    cloud: null, pad: RIGHT_OFFSET, tickLen: 8, tickUnit: 2,          // 일목 구름의 점들 · 마지막 봉 오른쪽 여백(봉 수)
    // mainFit: PC 2열에서 Row 1 높이에 맞춘 메인 차트 높이
  };
  // 없앤 겹쳐 보기(20일 돌파 · VWAP·ORB)의 예전 저장값 정리 (sa-v287)
  delete S.ind.donchian;
  try { localStorage.removeItem('sa_chart_scalp_ov'); } catch (e) {}
  const savedSubs = store.get('chartSubs', null);
  S.subs = savedSubs || (isMobile() ? { rsi: false, macd: false } : { rsi: true, macd: true });

  const $ = (id) => document.getElementById(id);
  const stock = () => window._lastStock || {};
  const isKRW = () => stock().currency === 'KRW' || /\.(KS|KQ)$/i.test(stock().ticker || '');
  const isUSD = () => !isKRW() && (stock().currency || 'USD') === 'USD';
  const exchTz = () => (isKRW() ? 'Asia/Seoul' : { JPY: 'Asia/Tokyo', HKD: 'Asia/Hong_Kong' }[stock().currency] || 'America/New_York');
  const scheme = () => (S.color === 'auto' ? (isKRW() ? 'kr' : 'us') : S.color);
  const palette = () => P.candle[scheme()];

  // ── 분·시간봉 시간 ─────────────────────────────────────────────────────────
  // LWC 는 Unix 초를 UTC 시계로 그린다 → 'tz 벽시계 시각을 UTC 로 본 값'으로 옮겨 그린다 (서머타임도 봉마다 Intl 로 계산).
  // 화면(dates)은 한국 시간(DISPLAY_TZ), 정규장 · 거래일 판정(_exDates)은 거래소 현지 시계(S.tz).
  const _dtf = {};
  function tzShift(ts, tz) {
    if (!tz) return ts;
    const f = _dtf[tz] || (_dtf[tz] = new Intl.DateTimeFormat('en-US', { timeZone: tz, hourCycle: 'h23',
      year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit' }));
    const p = Object.fromEntries(f.formatToParts(new Date(ts * 1000)).map((x) => [x.type, x.value]));
    return Date.UTC(+p.year, +p.month - 1, +p.day, +p.hour % 24, +p.minute, +p.second) / 1000;
  }
  const isoOf = (t) => new Date(t * 1000).toISOString();           // 옮긴 값 → 'YYYY-MM-DDTHH:MM…' (현지 시계)
  function barLabel(i) {
    const t = S.data.dates[i];
    if (!S.intra) return t;
    return isoOf(t).slice(0, 16).replace('T', ' ') + ' ' + TZ_LABEL[DISPLAY_TZ];
  }

  // ── 숫자 형식 ────────────────────────────────────────────────────────────
  function fmtPrice(v) {
    if (v == null || !isFinite(v)) return '—';
    if (isKRW()) return Math.round(v).toLocaleString('ko-KR');
    const yen = stock().currency === 'JPY';
    const s = Number(v).toLocaleString('en-US', { minimumFractionDigits: yen ? 0 : 2, maximumFractionDigits: yen ? 1 : 2 });
    return ({ USD: '$', JPY: '¥', HKD: 'HK$' }[stock().currency || 'USD'] || '') + s;
  }
  function fmtNum(v) {           // MACD 등 통화 단위지만 기호 없이
    if (v == null || !isFinite(v)) return '—';
    return isKRW() ? Math.round(v).toLocaleString('ko-KR')
      : Number(v).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }
  function fmtVol(v) {
    if (v == null || !isFinite(v)) return '—';
    if (isKRW()) {
      if (v >= 1e8) return (v / 1e8).toFixed(2) + '억';
      if (v >= 1e4) return Math.round(v / 1e4).toLocaleString('ko-KR') + '만';
      return Math.round(v).toLocaleString('ko-KR');
    }
    if (v >= 1e9) return (v / 1e9).toFixed(2) + 'B';
    if (v >= 1e6) return (v / 1e6).toFixed(2) + 'M';
    if (v >= 1e3) return (v / 1e3).toFixed(1) + 'K';
    return String(Math.round(v));
  }
  const priceFormat = () => (isKRW() ? { type: 'price', precision: 0, minMove: 1 } : { type: 'price', precision: 2, minMove: 0.01 });

  // ── 두 선 a·b 사이를 칠하는 시리즈 프리미티브 (일목 구름대 · 볼린저 밴드) ───────
  // edges: [a 선 색, b 선 색] 을 주면 두 선도 여기서 그리고 가격 범위에 넣는다 (마지막 봉 다음 칸은 시리즈로 그릴 수 없음)
  class CloudPrimitive {
    constructor(points, up, down, edges) { Object.assign(this, { pts: points, up, down, edges, _views: [new CloudView(this)] }); }
    attached(p) { this.chart = p.chart; this.series = p.series; }
    detached() { this.chart = this.series = null; }
    updateAllViews() {}
    paneViews() { return this._views; }
    autoscaleInfo(from, to) {
      if (!this.edges) return null;
      let lo = Infinity, hi = -Infinity;
      for (let i = Math.max(0, Math.floor(from)); i <= Math.min(this.pts.length - 1, Math.ceil(to)); i++) {
        const p = this.pts[i];
        if (p) { lo = Math.min(lo, p.a, p.b); hi = Math.max(hi, p.a, p.b); }
      }
      return hi < lo ? null : { priceRange: { minValue: lo, maxValue: hi } };
    }
  }
  class CloudView {
    constructor(src) { this.src = src; }
    zOrder() { return 'bottom'; }
    renderer() {
      const src = this.src;
      return {
        draw(target) {
          if (!src.chart || !src.series) return;
          const ts = src.chart.timeScale();
          const lr = ts.getVisibleLogicalRange();
          if (!lr) return;
          const pts = src.pts;
          const i0 = Math.max(0, Math.floor(lr.from) - 1), i1 = Math.min(pts.length - 1, Math.ceil(lr.to) + 1);
          target.useBitmapCoordinateSpace((scope) => {
            const ctx = scope.context, hr = scope.horizontalPixelRatio, vr = scope.verticalPixelRatio;
            const path = (xy) => xy.forEach(([x, y], k) => (k ? ctx.lineTo(x * hr, y * vr) : ctx.moveTo(x * hr, y * vr)));
            // 같은 색으로 이어지는 구간은 도형 하나로 칠한다 (봉마다 나눠 칠하면 맞닿은 자리에 세로줄이 비친다)
            const runs = [];                    // 빈 칸 없이 이어지는 구간 [a 선 점들, b 선 점들]
            let top = [], bot = [], color = '', run = null;
            const flush = () => {
              if (top.length > 1) {
                ctx.fillStyle = color;
                ctx.beginPath(); path(top.concat(bot.reverse())); ctx.closePath(); ctx.fill();
              }
              top = []; bot = [];
            };
            for (let i = i0; i <= i1; i++) {
              const p = pts[i], x = p && ts.logicalToCoordinate(i);
              const a = p && src.series.priceToCoordinate(p.a), b = p && src.series.priceToCoordinate(p.b);
              if ([x, a, b].some((v) => v == null)) { flush(); run = null; continue; }
              if (!run) runs.push(run = [[], []]);
              run[0].push([x, a]); run[1].push([x, b]);
              top.push([x, a]); bot.push([x, b]);
              const next = p.a >= p.b ? src.up : src.down;      // 이 봉에서 다음 봉까지의 색
              if (top.length > 1 && next !== color) { flush(); top.push([x, a]); bot.push([x, b]); }
              color = next;
            }
            flush();
            (src.edges || []).forEach((c, k) => {
              ctx.strokeStyle = c; ctx.lineWidth = vr; ctx.lineJoin = 'round';
              ctx.beginPath(); runs.forEach((r) => path(r[k])); ctx.stroke();
            });
          });
        },
      };
    }
  }

  // ── 장외 가격: 마지막 봉에서 가격 축까지만 짧은 점선 + 글자 (지난 봉 위로는 긋지 않는다) ───────
  const extMark = {
    zOrder: () => 'top',
    renderer: () => ({
      draw(target) {
        const ts = S.main && S.main.chart.timeScale(), i = lastIndex();
        const x = ts && ts.logicalToCoordinate(i), y = S.ext != null && S.candle ? S.candle.priceToCoordinate(S.ext) : null;
        if (x == null || y == null) return;
        const x0 = x + (x - ts.logicalToCoordinate(i - 1)) / 2;      // 마지막 봉의 오른쪽 끝
        target.useMediaCoordinateSpace(({ context: ctx, mediaSize: { width } }) => {
          if (x >= width) return;                     // 마지막 봉이 화면 밖 (지난 구간을 보는 중)
          ctx.strokeStyle = ctx.fillStyle = P.ext;
          ctx.lineWidth = 1; ctx.setLineDash([2, 2]);
          ctx.beginPath(); ctx.moveTo(x0, y); ctx.lineTo(width, y); ctx.stroke();
          ctx.setLineDash([]);
          ctx.font = '600 10px sans-serif'; ctx.textAlign = 'right';
          ctx.lineWidth = 3; ctx.strokeStyle = P.bg;
          ctx.strokeText('장외', width - 3, y - 5); ctx.fillText('장외', width - 3, y - 5);
        });
      },
    }),
  };

  // ── 차트 생성 ────────────────────────────────────────────────────────────
  function baseOptions(el, height, timeVisible) {
    return {
      width: el.clientWidth || el.parentElement.clientWidth || 600,
      height,
      localization: Object.assign({ locale: 'ko-KR', priceFormatter: fmtNum },
        S.intra ? { timeFormatter: (t) => isoOf(t).slice(0, 16).replace('T', ' ') + ' ' + TZ_LABEL[DISPLAY_TZ] } : {}),   // 크로스헤어 시간 라벨 YYYY-MM-DD HH:MM KST
      layout: { background: { color: P.bg }, textColor: P.text, fontSize: isMobile() ? 11 : 12 },
      grid: { vertLines: { color: P.grid }, horzLines: { color: P.grid } },
      crosshair: { mode: LWC.CrosshairMode.Normal },
      rightPriceScale: { borderColor: P.border, minimumWidth: isMobile() ? 56 : 70 },
      timeScale: { borderColor: P.border, visible: timeVisible, timeVisible: !!S.intra, secondsVisible: false, rightOffset: S.pad, tickMarkMaxCharacterLength: S.tickLen,
        tickMarkFormatter: (time, type) => (!S.intra && type > S.tickUnit ? '' : null),      // 고른 간격보다 작은 단위의 글자가 끝에 홀로 남지 않게
        minBarSpacing: 0.02, fixLeftEdge: false, lockVisibleTimeRangeOnResize: true },
      // 모바일 핵심: 세로 드래그는 페이지 스크롤로 넘기고, 가로 드래그만 차트 이동
      handleScroll: { vertTouchDrag: false, horzTouchDrag: true, pressedMouseMove: true, mouseWheel: true },
      handleScale: { axisPressedMouseMove: { time: true, price: true }, mouseWheel: true, pinch: true },
      kineticScroll: { touch: true, mouse: false },
      trackingMode: { exitMode: LWC.TrackingModeExitMode.OnTouchEnd },
    };
  }

  // ── 날짜 축 간격 ──────────────────────────────────────────────────────────
  // 라이브러리는 글자마다 같은 자리(8글자 ≈ 80px)를 잡고 앞 글자와 그만큼 못 떨어진 달을 건너뛴다 → 거래일이 적은 달만 빠져 듬성듬성해진다.
  // 그래서 글자가 안 겹치는 가장 촘촘한 간격(매달 · 2 · 3 · 4 · 6개월 · 1년 …)을 고르고, 딱 그 간격만 남는 봉 수를 자리 폭으로 준다.
  // days: 달 사이에 날짜도 넣을 때의 봉 수 / months: [남길 최소 봉 수(한 단계 짧은 간격보다 크고 이 간격보다 작음), 이 간격의 봉 수] / year: 1년 봉 수
  const TICKS = {
    '1d': { days: [1, 2, 3, 5, 9], months: [[15, 19], [30, 38], [51, 58], [71, 78], [112, 118]], year: 247 },
    '1wk': { days: [1, 2], months: [[3, 4], [7, 8], [11, 13], [16, 17], [24, 26]], year: 52 },
    '1mo': { days: [], months: [[1, 1], [2, 2], [3, 3], [4, 4], [6, 6]], year: 12 },
  };
  function tickGap(px, font) {      // px = 봉 하나의 폭 → [자리 봉 수, 가장 작은 글자 단위(라이브러리 번호: 0 연 · 1 월 · 2 일)]
    const t = TICKS[S.interval], d = t.days.find((n) => n * px >= 64);
    if (d) return [d, 2];
    const m = t.months.find((x) => x[1] * px >= font * 3.2);
    if (m) return [m[0], 1];
    const y = [1, 2, 5, 10, 20].find((k) => k * t.year * px >= font * 4.3) || 50;
    return [Math.round((y - 0.3) * t.year), 0];
  }
  function fitTicks() {
    if (!S.main) return;
    const c = S.main.chart, px = c.timeScale().options().barSpacing, font = c.options().layout.fontSize;
    const [gap, unit] = S.intra ? [0, 2] : tickGap(px, font);
    const len = S.intra ? 8 : (gap - 0.5) * px * 8 / (5 * (font + 4));      // 라이브러리 식 ceil(자리 폭 ÷ 봉 폭)을 거꾸로
    if (unit === S.tickUnit && Math.abs(len / S.tickLen - 1) < 0.03) return;
    S.tickLen = len;
    S.tickUnit = unit;
    S.charts.forEach((r) => r.chart.timeScale().applyOptions({ tickMarkMaxCharacterLength: len }));
  }

  function destroy() {
    S.charts.forEach((c) => { try { c.ro && c.ro.disconnect(); c.chart.remove(); } catch (e) {} });
    S.charts = [];
    S.main = null;
    S.candle = S.vol = S.hoverI = S.extLine = null;
  }

  // 모든 날짜 칸을 가진 시리즈 데이터 (값이 없으면 빈 칸) → 세 차트의 봉 번호가 같아진다
  const withGaps = (dates, values) => dates.map((d, i) => (values && values[i] != null ? { time: d, value: values[i] } : { time: d }));

  function heights() {
    const vh = window.innerHeight;
    if (S.fs) {
      const card = document.querySelector('.chart-card');
      const top = $('mainChart').getBoundingClientRect().top - card.getBoundingClientRect().top;
      const padB = parseFloat(getComputedStyle(card).paddingBottom) || 10;
      const avail = vh - top - padB - 2;
      const nSub = (S.subs.rsi ? 1 : 0) + (S.subs.macd ? 1 : 0);
      const sub = Math.max(84, Math.round(avail * 0.17));
      // 보조 차트마다 위 여백 4 + 구분선 1, MACD(마지막)는 시간축 22 추가
      const extra = nSub * 5 + (S.subs.macd ? 22 : (S.subs.rsi ? 22 : 0));
      return { main: Math.max(200, avail - nSub * sub - extra), sub };
    }
    if (isMobile()) return { main: 340, sub: 104 };
    if (window.innerWidth <= 1024) return { main: 380, sub: 120 };
    return { main: S.mainFit || 420, sub: 130 };
  }

  // Row 1: 차트 카드 높이가 우측 컬럼(sideH)과 같아지도록 메인 차트 높이만 조정 (360~760px).
  // 보조 차트 구성이 바뀌거나 우측 카드 높이가 바뀌면 main.js 가 다시 부른다.
  const FIT_MIN = 360, FIT_MAX = 760;
  function fitTo(sideH) {
    if (S.fs || isMobile() || window.innerWidth <= 1024 || !S.main || !sideH) { if (S.mainFit && !S.fs) { S.mainFit = 0; } return; }
    const card = document.querySelector('.chart-card');
    const mainEl = $('mainChart');
    if (!card || !mainEl) return;
    const cur = S.main.chart.options().height;
    // 카드의 '자연 높이' = 카드 안 내용 합 (stretch 로 늘어난 부분 제외)
    const cs = getComputedStyle(card);
    const natural = [...card.children].filter((c) => !c.hidden && getComputedStyle(c).display !== 'none' && getComputedStyle(c).position !== 'absolute')
      .reduce((a, c) => { const m = getComputedStyle(c); return a + c.getBoundingClientRect().height + parseFloat(m.marginTop) + parseFloat(m.marginBottom); }, 0)
      + parseFloat(cs.paddingTop) + parseFloat(cs.paddingBottom) + parseFloat(cs.borderTopWidth) + parseFloat(cs.borderBottomWidth);
    const want = Math.max(FIT_MIN, Math.min(FIT_MAX, Math.round(cur + (sideH - natural))));
    if (Math.abs(want - cur) < 2) return;
    S.mainFit = want;
    S.main.chart.applyOptions({ height: want });
  }

  function addChart(el, height, timeVisible, kind) {
    el.innerHTML = '';
    const chart = LWC.createChart(el, baseOptions(el, height, timeVisible));
    if (kind === 'price') chart.applyOptions({ localization: { priceFormatter: fmtPrice } });
    if (kind === 'osc') chart.applyOptions({ localization: { priceFormatter: (v) => v.toFixed(1) } });
    const rec = { el, chart, kind, series: null };
    rec.ro = new ResizeObserver(() => {
      const w = el.clientWidth;
      if (w > 0) { chart.applyOptions({ width: w }); clearTimeout(S._psT); S._psT = setTimeout(syncPriceScaleWidths, 80); }
    });
    rec.ro.observe(el);
    S.charts.push(rec);
    return rec;
  }

  // 마감이 확정된 봉까지의 개수: 정규장이 끝나기 전이면 오늘 봉을 뺀다 (지지·저항 · 패턴이 장중에 흔들리지 않게)
  function closedCount(data) {
    const i = lastIndex(), tz = exchTz(), now = isoOf(tzShift(Math.floor(Date.now() / 1000), tz));
    const open = i >= 0 && data.dates[i] === now.slice(0, 10) && +now.slice(11, 13) * 60 + +now.slice(14, 16) < REG_CLOSE[tz];
    return open ? i : i + 1;
  }

  function renderMain(data, h, last) {
    const rec = addChart($('mainChart'), h, last, 'price');
    const chart = rec.chart, pal = palette(), dates = data.dates;
    const ind = { priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false };
    let main;
    if (S.type === 'candlestick') {
      main = chart.addCandlestickSeries({
        upColor: pal.up, downColor: pal.down, borderUpColor: pal.up, borderDownColor: pal.down,
        wickUpColor: pal.up, wickDownColor: pal.down, priceLineVisible: false, priceFormat: priceFormat(),
      });
      main.setData(dates.map((d, i) => (data.close[i] != null && data.open[i] != null
        ? { time: d, open: data.open[i], high: data.high[i], low: data.low[i], close: data.close[i] } : { time: d })));
    } else {
      main = chart.addLineSeries({ color: P.line, lineWidth: 2, priceLineVisible: false, priceFormat: priceFormat() });
      main.setData(withGaps(dates, data.close));
    }
    // 캔들은 위 80%, 거래량은 아래 약 18%에 겹쳐 그림
    main.priceScale().applyOptions({ scaleMargins: { top: 0.06, bottom: 0.2 } });
    const vol = chart.addHistogramSeries({ priceScaleId: 'vol', priceFormat: { type: 'volume' }, priceLineVisible: false,
      lastValueVisible: false });
    chart.priceScale('vol').applyOptions({ scaleMargins: { top: 0.82, bottom: 0 }, visible: false });
    const upA = hexA(pal.up, 0.45), dnA = hexA(pal.down, 0.45);
    vol.setData(dates.map((d, i) => (data.volume && data.volume[i] != null
      ? { time: d, value: data.volume[i], color: (data.close[i] ?? 0) >= (data.open[i] ?? 0) ? upA : dnA } : { time: d })));

    S.candle = main;
    S.vol = vol;
    main.applyOptions({ autoscaleInfoProvider: extScale });
    main.attachPrimitive({ paneViews: () => [extMark] });
    paintExt();

    if (S.cloud) {
      const [ca, cb, up, down] = P.cloud[scheme()], close = data.close;
      main.attachPrimitive(new CloudPrimitive(S.cloud, up, down, [ca, cb]));
      [data.tenkan, data.kijun, close.map((_, i) => close[i + 26])].forEach((v, k) => {
        chart.addLineSeries({ ...ind, color: P.lines[k], lineWidth: 1 }).setData(withGaps(dates, v));
      });
    }
    if (S.ind.bb) {      // 위아래 선 사이를 옅게 채운 띠 (중심선은 MA20 과 같은 값이라 MA 를 켜면 그 선에 덮인다)
      const up = data.bb_upper || [], lo = data.bb_lower || [], [edge, mid, fill] = P.bb;
      main.attachPrimitive(new CloudPrimitive(dates.map((_, i) => (up[i] != null && lo[i] != null ? { a: up[i], b: lo[i] } : null)), fill, fill));
      [[up, edge], [data.bb_mid, mid], [lo, edge]].forEach(([v, color]) => {
        chart.addLineSeries({ ...ind, color, lineWidth: 1 }).setData(withGaps(dates, v));
      });
    }
    if (S.ind.ma) {
      P.ma.forEach(([k, color, lineWidth]) => {
        chart.addLineSeries({ ...ind, color, lineWidth }).setData(withGaps(dates, data[k]));
      });
    }
    if (S.interval === '1d' && (S.ind.level || S.ind.pattern)) {
      const n = closedCount(data);
      if (S.ind.level) window.ChartLevel.draw(chart, LWC, data, n);
      if (S.ind.pattern) window.ChartPattern.draw(chart, LWC, data, n);
    }
    rec.series = main;
    S.main = rec;
    return rec;
  }

  function renderRSI(data, h, last) {
    const wrap = $('rsiChart');
    const rec = addChart(wrap, h, last, 'osc');
    const s = rec.chart.addLineSeries({ color: P.rsi, lineWidth: 2, priceLineVisible: false, lastValueVisible: false });
    s.setData(withGaps(data.dates, data.rsi));
    s.createPriceLine({ price: 70, color: 'rgba(248,81,73,0.55)', lineWidth: 1, lineStyle: 2, axisLabelVisible: false });
    s.createPriceLine({ price: 30, color: 'rgba(63,185,80,0.55)', lineWidth: 1, lineStyle: 2, axisLabelVisible: false });
    rec.series = s;
    rec.legend = addLegend(wrap);
    rec.label = (i) => {
      const v = data.rsi[i];
      const zone = v == null ? '' : v >= 70 ? ' <span class="cl-hot">과매수</span>' : v <= 30 ? ' <span class="cl-cold">과매도</span>' : '';
      return `<b>RSI(14)</b> <span class="cl-v" style="color:${P.rsi}">${v == null ? '—' : v.toFixed(1)}</span>${zone}`;
    };
    return rec;
  }

  function renderMACD(data, h, last) {
    const wrap = $('macdChart');
    const rec = addChart(wrap, h, last, 'num');
    const pal = palette();
    const hist = rec.chart.addHistogramSeries({ priceLineVisible: false, lastValueVisible: false, priceFormat: priceFormat() });
    hist.setData(data.dates.map((d, i) => (data.macd_hist[i] != null
      ? { time: d, value: data.macd_hist[i], color: hexA(data.macd_hist[i] >= 0 ? pal.up : pal.down, 0.7) } : { time: d })));
    const m = rec.chart.addLineSeries({ color: P.macd, lineWidth: 2, priceLineVisible: false, lastValueVisible: false });
    m.setData(withGaps(data.dates, data.macd));
    rec.chart.addLineSeries({ color: P.signal, lineWidth: 1.5, priceLineVisible: false, lastValueVisible: false })
      .setData(withGaps(data.dates, data.macd_signal));
    rec.series = m;
    rec.legend = addLegend(wrap);
    rec.label = (i) => `<b>MACD</b> <span class="cl-v" style="color:${P.macd}">${fmtNum(data.macd[i])}</span>`
      + ` <span class="cl-sub">시그널 <span style="color:${P.signal}">${fmtNum(data.macd_signal[i])}</span></span>`;
    return rec;
  }

  function addLegend(el) {
    const lg = document.createElement('div');
    lg.className = 'chart-legend';
    el.appendChild(lg);
    return lg;
  }

  function hexA(hex, a) {
    const n = parseInt(hex.slice(1), 16);
    return `rgba(${(n >> 16) & 255},${(n >> 8) & 255},${n & 255},${a})`;
  }

  // ── 범례 · 동기화 ────────────────────────────────────────────────────────
  function lastIndex() {
    const c = S.data.close;
    for (let i = c.length - 1; i >= 0; i--) if (c[i] != null) return i;
    return -1;
  }

  function showLegend(i) {
    const d = S.data, el = $('chartLegend'), auto = i == null;
    if (!el || i == null || i < 0 || i >= d.dates.length || d.close[i] == null) i = lastIndex();
    if (i < 0) { if (el) el.innerHTML = ''; return; }
    let pi = i - 1;
    while (pi >= 0 && d.close[pi] == null) pi--;
    const chg = pi >= 0 && d.close[pi] ? (d.close[i] / d.close[pi] - 1) * 100 : null;
    const pal = palette();
    const col = chg == null ? 'var(--text2)' : chg > 0 ? pal.up : chg < 0 ? pal.down : 'var(--text2)';
    const isLast = i === lastIndex();
    el.innerHTML = `<span class="ol-date">${barLabel(i)}</span>`
      + `<span class="ol-kv"><i>시</i>${fmtPrice(d.open[i])}</span><span class="ol-kv"><i>고</i>${fmtPrice(d.high[i])}</span>`
      + `<span class="ol-kv"><i>저</i>${fmtPrice(d.low[i])}</span><span class="ol-kv"><i>종</i><b style="color:${col}">${fmtPrice(d.close[i])}</b></span>`
      + `<span class="ol-kv" style="color:${col}">${chg == null ? '—' : (chg > 0 ? '+' : '') + chg.toFixed(2) + '%'}</span>`
      + `<span class="ol-kv"><i>거래량</i>${fmtVol(d.volume && d.volume[i])}</span>`;
    el.classList.toggle('is-hover', !isLast);
    S.charts.forEach((r) => {
      if (!r.legend || !r.label) return;
      let k = i;                       // 실시간으로 새로 생긴 봉은 지표가 아직 없음 → 마우스가 없을 때는 마지막으로 계산된 값
      if (auto) while (k > 0 && seriesValue(r, k) == null) k--;
      r.legend.innerHTML = r.label(k);
    });
  }

  function indexOfTime(t) {
    if (t == null) return null;
    if (typeof t === 'number') { const v = S.idx.get(t); return v == null ? null : v; }
    const key = typeof t === 'string' ? t : (t.year ? `${t.year}-${String(t.month).padStart(2, '0')}-${String(t.day).padStart(2, '0')}` : null);
    return key ? S.idx.get(key) : null;
  }

  function wireSync() {
    let syncing = false;
    S.charts.forEach((src) => {
      // 시간축: 봉 번호(논리 범위)를 그대로 복사 — 세 차트가 같은 날짜 칸을 가져 정확히 일치
      src.chart.timeScale().subscribeVisibleLogicalRangeChange((r) => {
        if (syncing || !r) return;
        syncing = true;
        S.charts.forEach((t) => { if (t !== src) t.chart.timeScale().setVisibleLogicalRange(r); });
        syncing = false;
        fitTicks();
        if (S.extLine && S.extLine.options().axisLabelVisible !== lastVisible()) paintExt();
        // 사용자가 직접 확대·이동하면 프리셋 강조 해제 (LWC 범위 이벤트는 비동기라 '우리가 정한 범위'와 비교)
        // 그린 직후(400ms)는 보조 차트의 늦은 초기 범위 이벤트라 사용자 조작이 아님 → 강조 유지
        const e = S._setRange;
        if (performance.now() < (S._quietUntil || 0)) return;
        if (!e || Math.abs(r.from - e.from) > 0.01 || Math.abs(r.to - e.to) > 0.01) { S._setRange = null; if (S.range) markRange(null); }
      });
      // 크로스헤어: 다른 차트에도 같은 봉 위치로
      src.chart.subscribeCrosshairMove((p) => {
        if (syncing) return;
        syncing = true;
        const i = p && p.time != null ? indexOfTime(p.time) : null;
        S.charts.forEach((t) => {
          if (t === src) return;
          if (i == null) { t.chart.clearCrosshairPosition(); return; }
          const v = seriesValue(t, i);
          if (v == null) t.chart.clearCrosshairPosition();
          else t.chart.setCrosshairPosition(v, p.time, t.series);
        });
        syncing = false;
        S.hoverI = i;
        showLegend(i);
      });
    });
  }

  function seriesValue(rec, i) {
    const d = S.data;
    if (rec === S.main) return d.close[i];
    if (rec.el.id === 'rsiChart') return d.rsi[i];
    if (rec.el.id === 'macdChart') return d.macd[i];
    return null;
  }

  // 가격축 폭을 맞춰 세 차트의 세로 격자를 정렬
  function syncPriceScaleWidths() {
    try {
      const ws = S.charts.map((r) => { try { return r.chart.priceScale('right').width(); } catch (e) { return 0; } });
      const w = Math.max(0, ...ws);
      if (w > 0) S.charts.forEach((r) => { try { r.chart.priceScale('right').applyOptions({ minimumWidth: w }); } catch (e) {} });
      fitTicks();      // 폭만 바뀌면(회전 · 접기) 범위 이벤트가 없다
    } catch (e) {}
  }

  // ── 기간 프리셋 ──────────────────────────────────────────────────────────
  function markRange(key) {
    S.range = key;
    document.querySelectorAll('#chartRanges [data-range]').forEach((b) => {
      const on = b.dataset.range === key;
      b.classList.toggle('active', on); b.setAttribute('aria-pressed', on ? 'true' : 'false');
    });
    syncSettingsSummary();
  }

  function setRange(r) {
    S._setRange = { from: r.from, to: r.to };
    S.charts.forEach((t) => t.chart.timeScale().setVisibleLogicalRange(r));
  }

  function applyRange(key) {
    const d = S.data;
    if (!d || !S.main) return;
    const n = d.dates.length;
    let from = 0;
    if (S.intra && key !== 'ALL') {
      const ex = d._exDates || d.dates;   // 거래일은 거래소 현지 날짜 (미국 장이 KST 자정에서 둘로 쪼개지지 않게)
      const day = (i) => isoOf(ex[i]).slice(0, 10);
      if (key === 'BARS') from = n - INTRA_BARS;
      else if (TRADING_DAYS[key]) {
        // 최근 N 거래일 (주말·휴장일은 봉이 없으니 날짜가 바뀌는 지점을 센다)
        let days = 0, i = n - 1, cur = day(n - 1);
        for (; i >= 0; i--) { const di = day(i); if (di !== cur) { days++; cur = di; if (days >= TRADING_DAYS[key]) break; } }
        from = i + 1;
      } else {
        const cut = d.dates[n - 1] - RANGE_DAYS[key] * 86400;
        from = d.dates.findIndex((x) => x >= cut);
      }
      from = Math.max(0, Math.min(from < 0 ? 0 : from, n - 12));
    } else if (key !== 'ALL') {
      const last = new Date(d.dates[n - 1] + 'T00:00:00Z');
      const cut = new Date(last.getTime() - RANGE_DAYS[key] * 86400000).toISOString().slice(0, 10);
      from = d.dates.findIndex((x) => x >= cut);
      if (from < 0) from = 0;
      from = Math.max(0, Math.min(from, n - 12));        // 월봉 1M 같은 경우에도 최소 12봉
    }
    setRange({ from: from - 0.5, to: n - 1 + S.pad });
    markRange(key);
  }

  function resetView() {
    S.charts.forEach((r) => {
      r.chart.priceScale('right').applyOptions({ autoScale: true });
      r.chart.timeScale().applyOptions({ rightOffset: S.pad });
    });
    applyRange(defaultRange());
  }
  const defaultRange = () => DEFAULT_RANGE[S.interval] || '6M';

  // 봉 단위에 맞는 기간 버튼 (10분: 1D·3D·5D·1M·전체 / 1시간: 5D·1M·3M·전체 / 일·주·월: 1M·3M·6M·1Y·전체)
  function paintRangeButtons() {
    const box = $('chartRanges');
    if (!box) return;
    const keys = (S.intra && RANGE_KEYS[S.interval]) || RANGE_KEYS.day;
    if (box.dataset.keys === keys.join(',')) return;
    box.dataset.keys = keys.join(',');
    box.innerHTML = keys.map((k) => `<button type="button" data-range="${k}" aria-pressed="false">${k === 'ALL' ? '전체' : k}</button>`).join('');
  }

  // 한국 종목 분·시간봉이 순수 Yahoo 폴백(chart_source='yfinance')일 때만 '지연 시세' 안내.
  // 'toss' · 'toss_hybrid'(최신 구간이 토스 1분봉으로 채워짐)이면 숨김
  function paintSourceNote() {
    const el = $('chartDelay');
    if (!el) return;
    const show = S.intra && S.source === 'yfinance' && isKRW();
    el.hidden = !show;
    if (show) el.title = '토스 실시간 분봉을 받지 못해 Yahoo Finance 시세로 표시 중입니다. 실시간보다 늦고 장 막판(14:50 이후) 봉이 빠질 수 있어요.';
  }

  // 일목 구름의 점들: 봉마다 1개 + 마지막 봉 다음 26칸(data.ahead). 분봉이 화면에서 늘어나도 자리가 밀리지 않게 받은 직후 한 번만 만든다
  function cloudOf(data) {
    if (!data._cloud) {
      const f = data.ahead || { a: [], b: [] }, b = (data.senkou_b || []).concat(f.b);
      data._cloud = (data.senkou_a || []).concat(f.a).map((v, i) => (v != null && b[i] != null ? { a: v, b: b[i] } : null));
      while (data._cloud.length && !data._cloud[data._cloud.length - 1]) data._cloud.pop();
    }
    return data._cloud.length ? data._cloud : null;
  }

  // ── 렌더 ────────────────────────────────────────────────────────────────
  function render(data, keepView) {
    if (!data || !data.dates || !LWC) return;
    P = _chartPalette();
    const prevRange = keepView && S.main ? S.main.chart.timeScale().getVisibleLogicalRange() : null;
    const prevKey = S.range, prevPad = S.pad;
    S.intra = !!data.intraday;
    S.tz = data.tz || null;
    S.source = data.source || null;
    // 일봉 데이터인데 분봉 버튼이 선택된 순간(종합 분석이 일봉으로 먼저 그린 뒤 분봉을 다시 받는 사이)은 일봉으로 본다
    S.interval = S.intra ? (INTRA_IVS.includes(curInterval()) ? curInterval() : '10m')
      : (INTRA_IVS.includes(curInterval()) ? '1d' : curInterval());
    // 분·시간봉: Unix 초 → 화면용 한국 시계 값 dates(세 차트 · 범례 · 크로스헤어 공용) + 거래소 현지 시계 값 _exDates(세션 · 거래일 판정)
    if (S.intra && !data._shifted) {
      const dates = data.dates.map((t) => tzShift(t, DISPLAY_TZ));
      const _exDates = S.tz && S.tz !== DISPLAY_TZ ? data.dates.map((t) => tzShift(t, S.tz)) : dates;
      data = Object.assign({}, data, { dates, _exDates, _unix: data.dates, _shifted: true });
    }
    S.data = data;
    S._quietUntil = performance.now() + 400;
    S.idx = new Map(data.dates.map((d, i) => [d, i]));
    const n = data.dates.length;
    const cloud = cloudOf(data);
    S.cloud = S.ind.ichimoku ? cloud : null;
    S.pad = Math.max(RIGHT_OFFSET, S.cloud ? S.cloud.length - n + 2 : 0);      // 오른쪽 여백: 구름을 켜면 앞으로의 구름까지
    paintRangeButtons();
    paintSourceNote();
    destroy();
    $('rsiChart').hidden = !S.subs.rsi;
    $('macdChart').hidden = !S.subs.macd;
    const h = heights();
    const lastIsMain = !S.subs.rsi && !S.subs.macd;
    renderMain(data, h.main, lastIsMain);
    if (S.subs.rsi) renderRSI(data, h.sub + (S.subs.macd ? 0 : 22), !S.subs.macd);   // 맨 아래면 시간축 높이만큼 더
    if (S.subs.macd) renderMACD(data, h.sub + 22, true);   // 마지막 차트는 시간축 높이만큼 더
    if (S.cloud && data.ahead && data.ahead.dates.length) {      // 앞으로의 구름 아래에도 날짜가 나오게 빈 칸을 이어 붙임 (봉 번호는 그대로)
      S.charts.forEach((c) => c.chart.addLineSeries({ priceLineVisible: false, lastValueVisible: false }).setData(data.ahead.dates.map((time) => ({ time }))));
    }
    wireSync();
    paintToolbar();
    showLegend(null);
    if (prevRange && keepView) {
      if (S.pad !== prevPad && prevRange.to >= n - 1) prevRange.to = n - 1 + S.pad;      // 구름을 켜고 끔 → 최근 봉을 보던 중이면 오른쪽 여백만 바꿈
      setRange(prevRange);
      markRange(prevKey);
    } else {
      applyRange(defaultRange());
    }
    requestAnimationFrame(() => {
      // 다른 차트들도 메인과 같은 범위로 (구독 연결 전에 그려진 범위 보정)
      const r = S._setRange || (S.main && S.main.chart.timeScale().getVisibleLogicalRange());
      if (r) S.charts.forEach((t) => t.chart.timeScale().setVisibleLogicalRange(r));
      syncPriceScaleWidths();
      setTimeout(syncPriceScaleWidths, 250);
      if (typeof window._fitRow1 === 'function') window._fitRow1();   // Row 1: 우측 높이에 메인 차트 높이 맞춤
    });
  }

  // ── 툴바 ────────────────────────────────────────────────────────────────
  function paintToolbar() {
    const press = (el, on) => { if (!el) return; el.classList.toggle('active', on); el.setAttribute('aria-pressed', on ? 'true' : 'false'); };
    document.querySelectorAll('[data-ctype]').forEach((b) => press(b, b.dataset.ctype === S.type));
    ['ma', 'bb', 'ichimoku', 'level', 'pattern'].forEach((k) => {
      const b = document.querySelector(`[data-ind="${k}"]`);
      press(b, !!S.ind[k]);
      if (b && (k === 'level' || k === 'pattern')) b.hidden = S.interval !== '1d';      // 일봉에서만
    });
    ['rsi', 'macd'].forEach((k) => press(document.querySelector(`[data-sub="${k}"]`), !!S.subs[k]));
    const cb = $('chartColorBtn');
    if (cb) {
      const sc = scheme();
      cb.innerHTML = sc === 'kr' ? '🇰🇷 <span>빨강↑</span>' : '🇺🇸 <span>초록↑</span>';
      cb.title = `캔들 색상: ${sc === 'kr' ? '한국식(빨강 상승·파랑 하락)' : '미국식(초록 상승·빨강 하락)'}${S.color === 'auto' ? ' · 시장에 맞춰 자동' : ' · 직접 고정'} (눌러서 전환)`;
      cb.setAttribute('aria-label', cb.title);
    }
    syncSettingsSummary();
  }

  // ── sa-v250 AB-1: 설정 서랍 · 접힌 상태 미니태그 ─────────────────────────────
  const RANGE_LABEL = { ALL: '전체' };
  function activeSettings() {
    const tags = [];   // 미니태그 순서: 세부 분봉 → 기간 → 지표
    if (S.interval === '5m') tags.push('5분');
    else if (S.interval === '1h') tags.push('1시간');
    if (S.range && S.range !== 'BARS') tags.push(RANGE_LABEL[S.range] || S.range);
    const ind = [];
    if (S.ind.ma) ind.push('MA');
    if (S.ind.bb) ind.push('BB');
    if (S.ind.ichimoku) ind.push('일목');
    if (S.interval === '1d' && S.ind.level) ind.push('지지');
    if (S.interval === '1d' && S.ind.pattern) ind.push('패턴');
    if (S.subs.rsi) ind.push('RSI');
    if (S.subs.macd) ind.push('MACD');
    if (S.type === 'line') ind.push('라인');
    return { tags: tags.concat(ind), count: ind.length };
  }
  function syncSettingsSummary() {
    const a = activeSettings();
    const cnt = $('chartSettingsCount');
    if (cnt) { cnt.textContent = String(a.count); cnt.hidden = a.count === 0; }
    const box = $('chartSummaryTags');
    if (!box) return;
    const key = a.tags.join('|') + '|' + ($('chartToolbar') || box).clientWidth;
    if (box.dataset.key === key) return;
    box.dataset.key = key;
    const add = (txt, cls) => { const t = document.createElement('span'); t.className = cls; t.textContent = txt; box.appendChild(t); };
    box.hidden = a.tags.length === 0;
    for (let n = 3; n > 0; n--) {                    // 좁아서 맨 앞 기간 태그가 잘리면 하나씩 줄여 +N 으로
      box.textContent = '';
      a.tags.slice(0, n).forEach((t) => add(t, 'ct-mini-tag'));
      const more = a.tags.length - n;
      if (more > 0) add(`+${more}`, 'ct-mini-tag ct-mini-more');
      const first = box.firstElementChild;
      if (!first || first.getBoundingClientRect().left >= box.getBoundingClientRect().left - 0.5) break;
    }
    box.setAttribute('aria-label', `차트 설정 열기${a.tags.length ? ' · 현재 ' + a.tags.join(', ') : ''}`);
  }
  function setDrawer(open) {
    const dr = $('chartSettingsDrawer');
    if (!dr) return;
    dr.hidden = !open;
    const btn = $('chartSettingsBtn');
    if (btn) { btn.setAttribute('aria-expanded', open ? 'true' : 'false'); btn.classList.toggle('open', open); }
    const sum = $('chartSummaryTags');
    if (sum) sum.setAttribute('aria-expanded', open ? 'true' : 'false');
    // 서랍 높이만큼 카드가 바뀌므로 메인 차트 높이 다시 맞춤 (전체화면은 높이 재계산)
    if (S.fs && S.data) render(S.data, true);
    else if (typeof window._fitRow1 === 'function') window._fitRow1();
  }
  const drawerOpen = () => { const dr = $('chartSettingsDrawer'); return !!dr && !dr.hidden; };

  function setFullscreen(on) {
    const card = document.querySelector('.chart-card');
    if (!card) return;
    S.fs = on;
    card.classList.toggle('is-fullscreen', on);
    document.body.classList.toggle('chart-fs-open', on);
    const b = $('chartFsBtn');
    if (b) {
      b.innerHTML = on ? `${ICON_CLOSE}<span>닫기</span>` : `${ICON_EXPAND}<span>확대</span>`;
      b.setAttribute('aria-label', on ? '전체화면 닫기' : '차트 전체화면으로 보기');
      b.setAttribute('aria-pressed', on ? 'true' : 'false');
    }
    if (S.data) render(S.data, true);   // 높이 다시 계산 + resize
    if (on) b && b.focus();
  }
  const ICON_EXPAND = '<svg viewBox="0 0 24 24" width="15" height="15" aria-hidden="true" focusable="false"><path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>';
  const ICON_CLOSE = '<svg viewBox="0 0 24 24" width="15" height="15" aria-hidden="true" focusable="false"><path d="M18 6 6 18M6 6l12 12" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"/></svg>';

  function bindToolbar() {
    const tb = $('chartToolbar');
    if (!tb || tb.dataset.bound) return;
    tb.dataset.bound = '1';
    tb.addEventListener('click', (e) => {
      const b = e.target.closest('button');
      if (!b) return;
      if (b.id === 'chartSettingsBtn' || b.id === 'chartSummaryTags') setDrawer(!drawerOpen());
      else if (b.id === 'chartSettingsCloseBtn') { setDrawer(false); const sb = $('chartSettingsBtn'); if (sb) sb.focus(); }
      else if (b.dataset.ctype) { S.type = b.dataset.ctype; render(S.data, true); }
      else if (b.dataset.ind) { S.ind[b.dataset.ind] = !S.ind[b.dataset.ind]; store.set('chartInd', S.ind); render(S.data, true); }
      else if (b.dataset.sub) { S.subs[b.dataset.sub] = !S.subs[b.dataset.sub]; store.set('chartSubs', S.subs); render(S.data, true); }
      else if (b.dataset.range) applyRange(b.dataset.range);
      else if (b.id === 'chartResetBtn') resetView();
      else if (b.id === 'chartFsBtn') setFullscreen(!S.fs);
      else if (b.id === 'chartColorBtn') { S.color = scheme() === 'kr' ? 'us' : 'kr'; store.set('chartColor', S.color); render(S.data, true); }
    });
    document.addEventListener('keydown', (e) => {
      if (e.key !== 'Escape') return;
      // 서랍 안에 포커스가 있으면 서랍만 닫고 설정 버튼으로 포커스 복귀
      const dr = $('chartSettingsDrawer');
      if (drawerOpen() && dr.contains(document.activeElement)) { setDrawer(false); const sb = $('chartSettingsBtn'); if (sb) sb.focus(); return; }
      if (S.fs) setFullscreen(false);
    });
    let rt;
    window.addEventListener('resize', () => {
      clearTimeout(rt);
      rt = setTimeout(() => {
        if (!S.data || !S.main) return;
        const h = heights();
        const lastSub = S.charts[S.charts.length - 1];
        syncSettingsSummary();
        S.charts.forEach((r) => r.chart.applyOptions({ height: r === S.main ? h.main : (r === lastSub ? h.sub + 22 : h.sub) }));
      }, 150);
    });
  }

  // ── 마지막 봉 실시간 반영 (sa-v273) ──────────────────────────────────────
  // main.js 의 현재가 폴링(정규장 1초)이 부른다 — 이 기능을 위한 추가 요청 없음. 고가 · 저가 · 종가만 움직이고
  // 거래량 · 이동평균 · RSI · MACD 는 서버 계산값이라 다음에 차트를 받을 때 바뀐다.
  const LIVE_STEP = { '5m': 300, '10m': 600, '1h': 3600 };
  const LIVE_GAP_MS = 90000;           // 이보다 오래 끊기면(앱 전환 · 절전) 그사이 봉 · 고저가를 모르므로 다시 받아야 함
  const mondayOf = (iso) => { const t = Date.parse(iso + 'T00:00:00Z') / 86400000; return t - ((t + 3) % 7); };

  // price: 정규장 현재가, nowSec: 서버 시각(Unix 초) → 'ok' 반영(변화 없음 포함) | 'skip' 대상 아님 | 'stale' 차트를 다시 받아야 함
  function liveTick(price, nowSec) {
    const d = S.data, p = Number(price);
    if (!d || !S.candle || !isFinite(p) || p <= 0 || !isFinite(nowSec) || !(isKRW() || isUSD())) return 'skip';
    const i = lastIndex(), tz = isKRW() ? 'Asia/Seoul' : 'America/New_York', now = Date.now();
    if (i < 0) return 'skip';
    const today = isoOf(tzShift(nowSec, tz)).slice(0, 10);
    if (S.intra) {
      const step = LIVE_STEP[S.interval], off = (REG_OPEN[tz] * 60) % step;     // 미국 1시간봉은 09:30 · 10:30 … 기준
      const slot = Math.floor((nowSec - off) / step) * step + off, last = d._unix[i];
      if (slot < last) return 'skip';
      if (now - S.liveAt > LIVE_GAP_MS) return 'stale';
      if (slot > last) {
        if (S.source === 'yfinance' && slot - last > step) return 'skip';             // 분봉 자체가 지연 자료 → 빈 구간을 두고 잇지 않음
        S.liveAt = now;
        if (!S.liveOpen || S.liveOpen.slot !== slot) S.liveOpen = { slot, px: p };
        if (p === d.close[i]) return 'ok';                                            // 새 체결인지 알 수 없음 → 값이 바뀔 때 봉을 만든다
        pushLiveBar(slot, S.liveOpen.px);
        return liveTick(p, nowSec);
      }
    } else {
      const lastD = d.dates[i];
      const same = S.interval === '1wk' ? mondayOf(lastD) === mondayOf(today)         // 주봉 날짜: 토스 금요일 · Yahoo 월요일
        : S.interval === '1mo' ? lastD.slice(0, 7) === today.slice(0, 7) : lastD === today;
      if (!same) return lastD < today ? 'stale' : 'skip';                             // 오늘 봉이 아직 없음 (시가를 지어내지 않음)
    }
    S.liveAt = now;
    const hi = Math.max(d.high[i], p), lo = Math.min(d.low[i], p);
    if (p === d.close[i] && hi === d.high[i] && lo === d.low[i]) return 'ok';
    const wasUp = d.close[i] >= d.open[i], time = d.dates[i];
    d.close[i] = p; d.high[i] = hi; d.low[i] = lo;
    S.candle.update(S.type === 'candlestick' ? { time, open: d.open[i], high: hi, low: lo, close: p } : { time, value: p });
    const isUp = p >= d.open[i];
    if (S.vol && isUp !== wasUp && d.volume && d.volume[i] != null) {
      const pal = palette();
      S.vol.update({ time, value: d.volume[i], color: hexA(isUp ? pal.up : pal.down, 0.45) });
    }
    if (S.hoverI == null || S.hoverI === i) showLegend(S.hoverI);
    return 'ok';
  }

  // ── 장외 가격 (sa-v278) ─────────────────────────────────────────────────
  // 봉은 정규장 기준으로 두고, 프리 · 애프터 · 야간 체결가는 마지막 봉 오른쪽의 짧은 점선(extMark)과 축 라벨로 따로 보여 준다.
  // main.js 의 장외 가격 폴링(한국 30초 · 미국 10초)이 부른다 — 추가 요청 없음. price 가 없으면 지운다
  function setExt(price) {
    const p = Number(price);
    S.ext = price != null && isFinite(p) && p > 0 ? p : null;
    paintExt();
  }
  const lastVisible = () => { const r = S.main && S.main.chart.timeScale().getVisibleLogicalRange(); return !r || r.to >= lastIndex(); };
  function paintExt() {
    if (!S.candle) return;                         // 차트보다 먼저 온 값은 S.ext 에 두었다가 render 때 그린다
    const o = { price: S.ext, axisLabelVisible: lastVisible() };      // 지난 구간을 보는 동안은 축 라벨도 숨김
    if (S.ext == null) {
      if (S.extLine) S.candle.removePriceLine(S.extLine);
      S.extLine = null;
    } else if (S.extLine) S.extLine.applyOptions(o);
    else S.extLine = S.candle.createPriceLine(Object.assign(o, { color: P.ext, lineVisible: false, title: '' }));
  }
  // 마지막 봉이 보이는 동안은 점선이 화면 밖으로 나가지 않게 가격 범위에 넣는다
  function extScale(original) {
    const res = original();
    if (S.ext != null && res && res.priceRange && S.main && lastVisible()) {
      res.priceRange.minValue = Math.min(res.priceRange.minValue, S.ext);
      res.priceRange.maxValue = Math.max(res.priceRange.maxValue, S.ext);
    }
    return res;
  }

  // 분·시간봉이 다음 칸으로 넘어갔을 때 빈 봉 1개를 끝에 붙인다 (지표 · 거래량은 비움)
  function pushLiveBar(unix, open) {
    const d = S.data, n = d.dates.length, seen = new Set();
    const t = tzShift(unix, DISPLAY_TZ), ex = tzShift(unix, S.tz || DISPLAY_TZ);
    const val = { dates: t, _exDates: ex, _unix: unix, open, high: open, low: open, close: open };
    Object.keys(d).forEach((k) => {
      const a = d[k];
      if (!Array.isArray(a) || a.length !== n || seen.has(a)) return;                 // 한국은 dates 와 _exDates 가 같은 배열
      seen.add(a);
      a.push(k in val ? val[k] : null);
    });
    S.idx.set(t, n);
    S._quietUntil = performance.now() + 400;                                          // 새 봉으로 화면이 한 칸 밀리는 것은 사용자 조작이 아님
    S.candle.update(S.type === 'candlestick' ? { time: t, open, high: open, low: open, close: open } : { time: t, value: open });
    S.charts.forEach((r) => { if (r !== S.main && r.series) r.series.update({ time: t }); });   // 보조 차트도 칸 수를 같게
    requestAnimationFrame(() => {
      const r = S.main && S.main.chart.timeScale().getVisibleLogicalRange();
      if (r && S._setRange) S._setRange = { from: r.from, to: r.to };
      syncPriceScaleWidths();
    });
  }

  // 같은 종목 · 같은 봉의 새 자료로 교체. 보던 위치(확대 · 이동)는 유지. final: 마지막 봉이 확정값 → 화면에서 본 고가 · 저가를 합치지 않음
  function reload(data, final) {
    const old = S.data, iv = S.interval, key = S.range;
    const r = old && S.main ? S.main.chart.timeScale().getVisibleLogicalRange() : null;
    fresh();
    if (!r) { render(data, false); return; }
    const n0 = old.dates.length, last0 = old.dates[n0 - 1], i0 = lastIndex();
    const bar = i0 >= 0 ? { h: old.high[i0], l: old.low[i0], t: old.dates[i0] } : null;
    const di = data.dates.length - 1, dt = data.intraday ? tzShift(data.dates[di], DISPLAY_TZ) : data.dates[di];
    if (bar && dt === bar.t && !final) {                                              // 서버 캐시가 조금 전 자료여도 이미 본 고가 · 저가는 줄이지 않음
      data.high[di] = Math.max(data.high[di], bar.h); data.low[di] = Math.min(data.low[di], bar.l);
    }
    render(data, true);
    if (S.interval !== iv) { applyRange(defaultRange()); return; }
    const n1 = S.data.dates.length, at = S.idx.get(last0);
    const shift = r.to >= n0 - 1 || at == null ? n1 - n0 : at - (n0 - 1);             // 오른쪽 끝을 보고 있었으면 끝에 맞춤, 아니면 보던 날짜 그대로
    if (shift) { setRange({ from: r.from + shift, to: r.to + shift }); markRange(key); }
  }
  const fresh = () => { S.liveAt = Date.now(); S.liveOpen = null; };

  // ── main.js 가 부르는 전역 함수 ───────────────────────────────────────────
  window.renderCharts = function (data) { bindToolbar(); fresh(); render(data, false); };
  window.setChartType = function (type) { S.type = type; if (S.data) render(S.data, true); };
  window.addEventListener('sa:themechange', () => { if (S.data) render(S.data, true); });      // 색은 만들 때 정해지므로 메인 · RSI · MACD 를 보던 자리 그대로 다시 그린다
  window.SAChart = { state: S, applyRange, resetView, setFullscreen, fitTo, render: (d) => render(d || S.data, true), liveTick, reload, setExt };
  if (document.readyState !== 'loading') bindToolbar(); else document.addEventListener('DOMContentLoaded', bindToolbar);
})();
