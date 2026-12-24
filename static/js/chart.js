/* 종목 상세 기술적 분석 차트 (Lightweight Charts 4.1)
 *
 * - 모바일: 세로로 쓸면 페이지가 스크롤되고(vertTouchDrag 끔), 가로로 쓸면 차트 이동, 터치를 떼면 크로스헤어 해제
 * - 메인(캔들/라인 + 거래량 + MA/BB/일목) · RSI · MACD 세 차트는 같은 날짜 칸(빈 값 포함)을 가져
 *   논리 범위(봉 번호)와 크로스헤어를 그대로 맞춘다
 * - 상단 고정 범례 바: 크로스헤어가 가리키는 봉(없으면 마지막 봉)의 날짜 · 시고저종 · 등락률 · 거래량
 * - 설정(지표 on/off, 보조 차트, 색상, 기간)은 localStorage 에 저장
 *
 * - 분봉(5·10분) 'VWAP · ORB' 오버레이: 이미 받은 분봉 OHLCV 로 브라우저에서 계산 (추가 API 호출 0)
 *   당일(마지막 정규장 봉이 있는 날) 정규장 VWAP + 개장 15분 ORB 상단 · 하단(A1, 10분봉은 첫 2봉) + 당일 고점 HOD(A5).
 *   켜기/끄기는 localStorage sa_chart_scalp_ov,
 *   URL ?overlay=scalp 면 이번 화면에서 켠 상태로 시작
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
  // VWAP · ORB 오버레이: 개장 15분 레인지를 봉으로 나눌 수 있는 분봉만 (5분봉 정확 · 10분봉은 첫 2봉 근사, 1시간봉 · 일봉 이상 제외)
  const OV_IVS = ['5m', '10m', '1h'];   // 1시간봉은 VWAP 만 (ORB · HOD 는 15분 구간이라 1시간 봉으로는 계산 불가)
  const OV_KEY = 'sa_chart_scalp_ov';
  const ORB_MIN = 15;                 // v2 A1: 개장 15분 ORB
  // 정규장 (거래소 현지 분, 봉 시작 시각 기준). 한국 15:30 은 장 마감 동시호가 체결 봉까지 포함
  const REG_SESSION = { 'Asia/Seoul': [540, 930], 'America/New_York': [570, 959] };
  const EXT_COLOR = '#cbd5e1';        // 장외 가격 점선 (sa-v278)
  const VWAP_COLOR = '#14b8a6', ORB_COLOR = 'rgba(245, 158, 11, 0.55)', HOD_COLOR = 'rgba(240, 68, 82, 0.6)';
  const INTRA_BARS = 100;
  const TZ_LABEL = { 'Asia/Seoul': 'KST', 'America/New_York': 'ET' };
  // 분·시간봉 화면 표시 시간대 (X축 · 크로스헤어 · 범례). 세션 · 거래일 판정은 거래소 현지 시계(S.tz, _exDates)로 따로 한다
  const DISPLAY_TZ = 'Asia/Seoul';
  const COLORS = {
    us: { up: '#3fb950', down: '#f85149' },          // 초록 상승 / 빨강 하락
    kr: { up: '#f04452', down: '#3182f6' },          // 빨강 상승 / 파랑 하락
  };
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
    ind: Object.assign({ ma: true, bb: false, ichimoku: false, donchian: false }, store.get('chartInd', {})),
    subs: null,                  // { rsi, macd } — 저장값 없으면 폭에 따라 기본값
    color: store.get('chartColor', 'auto'),   // 'auto' | 'kr' | 'us'
    ov: !!store.get(OV_KEY, false) || new URLSearchParams(location.search).get('overlay') === 'scalp',   // VWAP · ORB (기본 꺼짐)
    range: null,                 // 현재 기간 프리셋 (사용자가 직접 확대·이동하면 null)
    data: null, charts: [], main: null, fs: false, mainFit: 0,
    candle: null, vol: null, hod: null, hoverI: null, liveAt: 0, liveOpen: null,   // 마지막 봉 실시간 반영 (sa-v273)
    ext: null, extLine: null,    // 장외 가격 · 점선 (sa-v278)
    // mainFit: PC 2열에서 Row 1 높이에 맞춘 메인 차트 높이
  };
  const savedSubs = store.get('chartSubs', null);
  S.subs = savedSubs || (isMobile() ? { rsi: false, macd: false } : { rsi: true, macd: true });

  const $ = (id) => document.getElementById(id);
  const stock = () => window._lastStock || {};
  const isKRW = () => stock().currency === 'KRW' || /\.(KS|KQ)$/i.test(stock().ticker || '');
  const isUSD = () => !isKRW() && (stock().currency || 'USD') === 'USD';
  const scheme = () => (S.color === 'auto' ? (isKRW() ? 'kr' : 'us') : S.color);
  const palette = () => COLORS[scheme()];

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
    const s = Number(v).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    return isUSD() ? '$' + s : s;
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

  // ── 일목 구름대: 선행스팬 A·B 사이를 칠하는 시리즈 프리미티브 ─────────────────
  class CloudPrimitive {
    constructor(points, up, down) { this.pts = points; this.up = up; this.down = down; this._views = [new CloudView(this)]; }
    attached(p) { this.chart = p.chart; this.series = p.series; }
    detached() { this.chart = this.series = null; }
    updateAllViews() {}
    paneViews() { return this._views; }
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
            for (let i = i0; i < i1; i++) {
              const p = pts[i], q = pts[i + 1];
              if (!p || !q) continue;
              const x1 = ts.logicalToCoordinate(i), x2 = ts.logicalToCoordinate(i + 1);
              const a1 = src.series.priceToCoordinate(p.a), b1 = src.series.priceToCoordinate(p.b);
              const a2 = src.series.priceToCoordinate(q.a), b2 = src.series.priceToCoordinate(q.b);
              if ([x1, x2, a1, b1, a2, b2].some((v) => v == null)) continue;
              ctx.fillStyle = p.a >= p.b ? src.up : src.down;
              ctx.beginPath();
              ctx.moveTo(x1 * hr, a1 * vr); ctx.lineTo(x2 * hr, a2 * vr);
              ctx.lineTo(x2 * hr, b2 * vr); ctx.lineTo(x1 * hr, b1 * vr);
              ctx.closePath(); ctx.fill();
            }
          });
        },
      };
    }
  }

  // ── 차트 생성 ────────────────────────────────────────────────────────────
  function baseOptions(el, height, timeVisible) {
    return {
      width: el.clientWidth || el.parentElement.clientWidth || 600,
      height,
      localization: Object.assign({ locale: 'ko-KR', priceFormatter: fmtNum },
        S.intra ? { timeFormatter: (t) => isoOf(t).slice(0, 16).replace('T', ' ') + ' ' + TZ_LABEL[DISPLAY_TZ] } : {}),   // 크로스헤어 시간 라벨 YYYY-MM-DD HH:MM KST
      layout: { background: { color: '#161b22' }, textColor: '#8b949e', fontSize: isMobile() ? 11 : 12 },
      grid: { vertLines: { color: '#21262d' }, horzLines: { color: 'rgba(33,38,45,.6)' } },
      crosshair: { mode: LWC.CrosshairMode.Normal },
      rightPriceScale: { borderColor: '#30363d', minimumWidth: isMobile() ? 56 : 70 },
      timeScale: { borderColor: '#30363d', visible: timeVisible, timeVisible: !!S.intra, secondsVisible: false, rightOffset: RIGHT_OFFSET,
        minBarSpacing: 0.02, fixLeftEdge: false, lockVisibleTimeRangeOnResize: true },
      // 모바일 핵심: 세로 드래그는 페이지 스크롤로 넘기고, 가로 드래그만 차트 이동
      handleScroll: { vertTouchDrag: false, horzTouchDrag: true, pressedMouseMove: true, mouseWheel: true },
      handleScale: { axisPressedMouseMove: { time: true, price: true }, mouseWheel: true, pinch: true },
      kineticScroll: { touch: true, mouse: false },
      trackingMode: { exitMode: LWC.TrackingModeExitMode.OnTouchEnd },
    };
  }

  function destroy() {
    S.charts.forEach((c) => { try { c.ro && c.ro.disconnect(); c.chart.remove(); } catch (e) {} });
    S.charts = [];
    S.main = null;
    S.candle = S.vol = S.hod = S.hoverI = S.extLine = null;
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
      main = chart.addLineSeries({ color: '#58a6ff', lineWidth: 2, priceLineVisible: false, priceFormat: priceFormat() });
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
    paintExt();

    if (S.ind.ichimoku && data.senkou_a && data.senkou_a.length) {
      const pts = dates.map((_, i) => (data.senkou_a[i] != null && data.senkou_b[i] != null ? { a: data.senkou_a[i], b: data.senkou_b[i] } : null));
      main.attachPrimitive(new CloudPrimitive(pts, 'rgba(63,185,80,0.14)', 'rgba(248,81,73,0.14)'));
      chart.addLineSeries({ ...ind, color: 'rgba(63,185,80,0.35)', lineWidth: 1 }).setData(withGaps(dates, data.senkou_a));
      chart.addLineSeries({ ...ind, color: 'rgba(248,81,73,0.35)', lineWidth: 1 }).setData(withGaps(dates, data.senkou_b));
      chart.addLineSeries({ ...ind, color: '#ff7b72', lineWidth: 1 }).setData(withGaps(dates, data.tenkan));
      chart.addLineSeries({ ...ind, color: '#79c0ff', lineWidth: 1 }).setData(withGaps(dates, data.kijun));
    }
    if (S.ind.bb) {
      chart.addLineSeries({ ...ind, color: 'rgba(188,140,255,0.7)', lineWidth: 1, lineStyle: 2 }).setData(withGaps(dates, data.bb_upper));
      chart.addLineSeries({ ...ind, color: 'rgba(188,140,255,0.4)', lineWidth: 1, lineStyle: 2 }).setData(withGaps(dates, data.bb_mid));
      chart.addLineSeries({ ...ind, color: 'rgba(188,140,255,0.7)', lineWidth: 1, lineStyle: 2 }).setData(withGaps(dates, data.bb_lower));
    }
    if (brkOn() && data.high && data.high.length > 20) {   // 일봉에서만 (분봉 · 주봉 · 월봉엔 20봉 고가가 '20일'이 아님)
      // v2 추세 기준선: 직전 20봉 고가(오늘 제외) = 돌파선(계단형), 20일선 = 추세 청산선. 받은 봉으로 계산 (추가 호출 0)
      const h20 = data.high.map((_, i) => {
        if (i < 20) return null;
        let m = -Infinity;
        for (let k = i - 20; k < i; k++) if (data.high[k] != null && data.high[k] > m) m = data.high[k];
        return isFinite(m) ? m : null;
      });
      chart.addLineSeries({ ...ind, color: '#22d3ee', lineWidth: 2, lineType: 1, title: '20일 고가' }).setData(withGaps(dates, h20));
      if (data.ma20 && data.ma20.length) {
        chart.addLineSeries({ ...ind, color: '#f59e0b', lineWidth: 2, lineStyle: 2, title: '20일선' }).setData(withGaps(dates, data.ma20));
      }
    }
    if (S.ind.ma) {
      [['ma5', '#f0a500'], ['ma20', '#58a6ff'], ['ma60', '#3fb950'], ['ma120', '#f85149']].forEach(([k, c]) => {
        chart.addLineSeries({ ...ind, color: c, lineWidth: 1 }).setData(withGaps(dates, data[k]));
      });
    }
    S.lv = null;
    if (ovOn()) {
      S.lv = scalpLevels(data);
      if (S.lv) drawScalp(chart, S.lv);
    }
    rec.series = main;
    S.main = rec;
    return rec;
  }

  // ── VWAP · ORB (장중 단타 오버레이) ─────────────────────────────────────
  const ovAvail = () => !!S.intra && OV_IVS.includes(S.interval) && !!REG_SESSION[S.tz];
  const ovOn = () => S.ov && ovAvail();
  const brkAvail = () => !S.intra && S.interval === '1d';   // 20일 돌파 오버레이: 일봉 전용
  const brkOn = () => !!S.ind.donchian && brkAvail();
  const wallMin = (t) => { const x = new Date(t * 1000); return x.getUTCHours() * 60 + x.getUTCMinutes(); };

  // 판정은 거래소 현지 벽시계(ex = _exDates), 그리는 time 은 화면용 d.dates(KST). 마지막 정규장 봉이 있는 날 = '당일' (장 전 · 휴장일엔 직전 거래일)
  function scalpLevels(d) {
    const reg = REG_SESSION[S.tz];
    if (!reg || !d || !d.dates || !d.dates.length) return null;
    const ex = d._exDates || d.dates;
    const inReg = (i) => { const m = wallMin(ex[i]); return m >= reg[0] && m <= reg[1] && d.close[i] != null; };
    const dayOf = (i) => isoOf(ex[i]).slice(0, 10);
    let last = -1;
    for (let i = d.dates.length - 1; i >= 0; i--) if (inReg(i)) { last = i; break; }
    if (last < 0) return null;
    const day = dayOf(last);
    const idx = [];
    for (let i = last; i >= 0 && dayOf(i) === day; i--) if (inReg(i)) idx.unshift(i);
    let pv = 0, vv = 0, hi = -Infinity, lo = Infinity, orbN = 0, done = false, hod = -Infinity;
    const vwap = [];
    idx.forEach((i) => {
      const h = d.high[i], l = d.low[i], c = d.close[i], v = d.volume ? d.volume[i] : null;
      if (v != null && v > 0 && h != null && l != null) { pv += ((h + l + c) / 3) * v; vv += v; }
      if (vv > 0) vwap.push({ time: d.dates[i], value: pv / vv });
      if (h != null && h > hod) hod = h;
      if (wallMin(ex[i]) < reg[0] + ORB_MIN) {
        if (h != null) hi = Math.max(hi, h);
        if (l != null) lo = Math.min(lo, l);
        orbN++;
      } else done = true;
    });
    const orb = S.interval !== '1h' && orbN && isFinite(hi) && isFinite(lo) ? { high: hi, low: lo, done } : null;
    return { day, from: idx[0], to: idx[idx.length - 1], times: idx.map((i) => d.dates[i]), vwap, orb,
      hod: isFinite(hod) ? hod : null,
      vwapLast: vwap.length ? vwap[vwap.length - 1].value : null };
  }

  function drawScalp(chart, lv) {
    const base = { priceLineVisible: false, crosshairMarkerVisible: false, lastValueVisible: true, priceFormat: priceFormat() };
    if (lv.orb) {
      const tag = lv.orb.done ? '' : ' (형성 중)';
      [['high', 'ORB 상단'], ['low', 'ORB 하단']].forEach(([k, t]) => {
        chart.addLineSeries({ ...base, color: ORB_COLOR, lineWidth: 1, lineStyle: 1, title: t + tag })
          .setData(lv.times.map((time) => ({ time, value: lv.orb[k] })));
      });
    }
    if (lv.hod != null && lv.orb && lv.orb.done) {   // A5: 당일 고점(HOD) — ORB 형성 뒤에만
      S.hod = chart.addLineSeries({ ...base, color: HOD_COLOR, lineWidth: 1, lineStyle: 2, title: 'HOD' });
      S.hod.setData(lv.times.map((time) => ({ time, value: lv.hod })));
    }
    if (lv.vwap.length) chart.addLineSeries({ ...base, color: VWAP_COLOR, lineWidth: 2, title: 'VWAP' }).setData(lv.vwap);
  }

  function renderRSI(data, h, last) {
    const wrap = $('rsiChart');
    const rec = addChart(wrap, h, last, 'osc');
    const s = rec.chart.addLineSeries({ color: '#bc8cff', lineWidth: 2, priceLineVisible: false, lastValueVisible: false });
    s.setData(withGaps(data.dates, data.rsi));
    s.createPriceLine({ price: 70, color: 'rgba(248,81,73,0.55)', lineWidth: 1, lineStyle: 2, axisLabelVisible: false });
    s.createPriceLine({ price: 30, color: 'rgba(63,185,80,0.55)', lineWidth: 1, lineStyle: 2, axisLabelVisible: false });
    rec.series = s;
    rec.legend = addLegend(wrap);
    rec.label = (i) => {
      const v = data.rsi[i];
      const zone = v == null ? '' : v >= 70 ? ' <span class="cl-hot">과매수</span>' : v <= 30 ? ' <span class="cl-cold">과매도</span>' : '';
      return `<b>RSI(14)</b> <span class="cl-v" style="color:#bc8cff">${v == null ? '—' : v.toFixed(1)}</span>${zone}`;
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
    const m = rec.chart.addLineSeries({ color: '#58a6ff', lineWidth: 2, priceLineVisible: false, lastValueVisible: false });
    m.setData(withGaps(data.dates, data.macd));
    rec.chart.addLineSeries({ color: '#f0a500', lineWidth: 1.5, priceLineVisible: false, lastValueVisible: false })
      .setData(withGaps(data.dates, data.macd_signal));
    rec.series = m;
    rec.legend = addLegend(wrap);
    rec.label = (i) => `<b>MACD</b> <span class="cl-v" style="color:#58a6ff">${fmtNum(data.macd[i])}</span>`
      + ` <span class="cl-sub">시그널 <span style="color:#f0a500">${fmtNum(data.macd_signal[i])}</span></span>`;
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
    setRange({ from: from - 0.5, to: n - 1 + RIGHT_OFFSET });
    markRange(key);
  }

  function resetView() {
    S.charts.forEach((r) => {
      r.chart.priceScale('right').applyOptions({ autoScale: true });
      r.chart.timeScale().applyOptions({ rightOffset: RIGHT_OFFSET });
    });
    applyRange(defaultRange());
  }
  // 오버레이가 켜진 5분봉은 당일 세션이 한눈에 보이도록 1D
  const defaultRange = () => (ovOn() && S.interval === '5m' ? '1D' : DEFAULT_RANGE[S.interval] || '6M');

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

  // ── 렌더 ────────────────────────────────────────────────────────────────
  function render(data, keepView) {
    if (!data || !data.dates || !LWC) return;
    const prevRange = keepView && S.main ? S.main.chart.timeScale().getVisibleLogicalRange() : null;
    const prevKey = S.range;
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
    wireSync();
    paintToolbar();
    showLegend(null);
    if (prevRange && keepView) {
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
    ['ma', 'bb', 'ichimoku'].forEach((k) => press(document.querySelector(`[data-ind="${k}"]`), !!S.ind[k]));
    // 전략 오버레이 자리: 분봉 = VWAP · ORB, 일봉 = 20일 돌파, 주봉 · 월봉 = 없음 (둘 다 숨으면 앞 구분선도 숨김)
    const bb = $('chartBreakoutBtn');
    const bav = brkAvail();
    if (bb) { bb.hidden = !bav; press(bb, bav && !!S.ind.donchian); }
    const ssep = $('chartStratSep');
    if (ssep) ssep.hidden = !(ovAvail() || (bb && bav));
    ['rsi', 'macd'].forEach((k) => press(document.querySelector(`[data-sub="${k}"]`), !!S.subs[k]));
    const ob = $('chartScalpBtn');
    if (ob) {
      const av = ovAvail();
      ob.hidden = !av;
      press(ob, av && S.ov);
      // 켜진 채 들어오면(레이더 링크 등) 가로 스크롤 줄에서 토글이 보이게 한 번만 옮긴다 (세로 스크롤 없음)
      const row = ob.closest('.ct-scroll');
      if (av && S.ov && !S._ovShown && row && row.scrollWidth > row.clientWidth) {
        S._ovShown = true;
        requestAnimationFrame(() => {
          const over = ob.getBoundingClientRect().right + 8 - row.getBoundingClientRect().right;
          if (over > 0) row.scrollLeft += over;
        });
      }
    }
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
    if (brkOn()) ind.push('20일돌파');
    if (ovAvail() && S.ov) ind.push('VWAP·ORB');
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
    const key = a.tags.join('|');
    if (box.dataset.key === key) return;
    box.dataset.key = key;
    box.textContent = '';
    const shown = a.tags.slice(0, 3);
    const more = a.tags.length - shown.length;
    const add = (txt, cls) => { const t = document.createElement('span'); t.className = cls; t.textContent = txt; box.appendChild(t); };
    shown.forEach((t) => add(t, 'ct-mini-tag'));
    if (more > 0) add(`+${more}`, 'ct-mini-tag ct-mini-more');
    box.hidden = a.tags.length === 0;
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
      else if (b.dataset.ov === 'scalp') {
        const keep = S.range !== defaultRange();        // 기본 기간 그대로였다면 켠/끈 상태의 기본 기간으로 맞춘다
        S.ov = !S.ov; store.set(OV_KEY, S.ov);
        render(S.data, true);
        if (!keep) applyRange(defaultRange());
      }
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
      const step = LIVE_STEP[S.interval], off = (REG_SESSION[tz][0] * 60) % step;     // 미국 1시간봉은 09:30 · 10:30 … 기준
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
    if (S.hod && S.lv && S.lv.day === today && p > S.lv.hod) {
      S.lv.hod = p;
      S.hod.setData(S.lv.times.map((t) => ({ time: t, value: p })));
    }
    if (S.hoverI == null || S.hoverI === i) showLegend(S.hoverI);
    return 'ok';
  }

  // ── 장외 가격 점선 (sa-v278) ─────────────────────────────────────────────
  // 봉은 정규장 기준으로 두고, 프리 · 애프터 · 야간 체결가는 가로 점선 1개로 따로 보여 준다.
  // main.js 의 장외 가격 폴링(한국 30초 · 미국 10초)이 부른다 — 추가 요청 없음. price 가 없으면 지운다
  function setExt(price) {
    const p = Number(price);
    S.ext = price != null && isFinite(p) && p > 0 ? p : null;
    paintExt();
  }
  function paintExt() {
    if (!S.candle) return;                         // 차트보다 먼저 온 값은 S.ext 에 두었다가 render 때 그린다
    if (S.ext == null) {
      if (S.extLine) S.candle.removePriceLine(S.extLine);
      S.extLine = null;
    } else if (S.extLine) S.extLine.applyOptions({ price: S.ext });
    else S.extLine = S.candle.createPriceLine({ price: S.ext, color: EXT_COLOR, lineWidth: 1, lineStyle: 1, axisLabelVisible: true, title: '장외' });
  }
  // 마지막 봉이 보이는 동안은 점선이 화면 밖으로 나가지 않게 가격 범위에 넣는다
  function extScale(original) {
    const res = original();
    const r = S.ext != null && res && res.priceRange && S.main ? S.main.chart.timeScale().getVisibleLogicalRange() : null;
    if (r && r.to >= lastIndex()) {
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
  window.SAChart = { state: S, scalpLevels: (d) => scalpLevels(d || S.data), applyRange, resetView, setFullscreen, fitTo, render: (d) => render(d || S.data, true), liveTick, reload, setExt };
  if (document.readyState !== 'loading') bindToolbar(); else document.addEventListener('DOMContentLoaded', bindToolbar);
})();
