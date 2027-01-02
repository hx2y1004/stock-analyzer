"""종목 스크리너 · 종목 비교.

스냅샷(screener_snapshots, 종목당 1행)을 기존 배치가 채우고, 요청은 DB 쿼리만으로 답한다.
  · 가격·등락률·시총  ← 섹터맵 갱신(sector_map.refresh) 때 함께 (장중 15분 · 마감 후)
  · 기술 지표          ← AI 봇 장 마감 배치(bot_engine.run_market)가 계산한 값
  · 펀더멘탈·주당 지표·목표가 ← 7일보다 오래된 종목만 백그라운드로 6초에 1종목씩 (분기 단위로 바뀌는 값)
  · PER·선행PER·PBR·배당률·상승여력은 저장된 주당 지표 × 최신 가격으로 다시 계산 (추가 조회 없음)
처음 배포 직후(기술 지표가 비어 있으면) 40종목씩 나눠 한 번 채운다.

app.py 와 순환 import 를 피하려고 필요한 것은 init(deps) 로 받는다.
"""
from __future__ import annotations

import gc
import math
import os
import threading
import time
from datetime import datetime, timedelta, date

import market.market_hours as market_hours
import screening.chart_shapes as chart_shapes

D = {}
FUND_MAX_AGE = timedelta(days=7)
FUND_PACE_SEC = 6
_HIST = {}                     # 비교용 1년 일봉 메모리 캐시: ticker → (ts, df)
_HIST_TTL, _HIST_MAX = 600, 30
_HIST_LOCK = threading.Lock()
_state = {"warming_tech": False, "fund_running": False}


def init(deps):
    D.update(deps)


def log(msg):
    try:
        D["app"].logger.info(f"[SCREENER] {msg}")
    except Exception:
        print(f"[SCREENER] {msg}", flush=True)


def _f(v):
    try:
        v = float(v)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def _num(s):
    """'1,234원' · '5.69배' · '0.92%' → float"""
    if s is None:
        return None
    t = str(s).replace(",", "").replace("원", "").replace("배", "").replace("%", "").strip()
    return _f(t)


def market_of(t):
    return "KR" if t.upper().endswith((".KS", ".KQ")) else "US"


def _sector_names():
    u = D["universe"]()
    return {m: dict(u["sectors"][m]) for m in ("KR", "US")}


# ── 행 준비 · 파생 지표 ──────────────────────────────────────────────────────────
def seed_rows():
    """유니버스 전체에 빈 행을 만들어 둔다 (펀더멘탈 순환 갱신이 바로 시작할 수 있게)."""
    M, db = D["Model"], D["db"]
    u = D["universe"]()
    names = _sector_names()
    have = {t for (t,) in db.session.query(M.ticker).all()}
    n = 0
    for m in ("KR", "US"):
        for t, v in u[m].items():
            if t in have:
                continue
            db.session.add(M(ticker=t, name=v.get("name") or t, market=m, sector=v.get("sector"),
                             sector_name=names[m].get(v.get("sector"))))
            n += 1
    if n:
        db.session.commit()
        log(f"빈 행 {n}개 생성")
    return n


def derive(r):
    """주당 지표 · 목표가 × 현재가 → PER · 선행PER · PBR · 배당률 · 상승여력"""
    p = r.price
    if not p or p <= 0:
        return
    r.per = round(p / r.eps, 2) if (r.eps and r.eps > 0) else None
    r.forward_per = round(p / r.forward_eps, 2) if (r.forward_eps and r.forward_eps > 0) else None
    r.pbr = round(p / r.bps, 2) if (r.bps and r.bps > 0) else None
    r.dividend_yield = round(r.dps / p * 100, 2) if (r.dps and r.dps > 0) else (0.0 if r.dps == 0 else None)
    r.upside_pct = round((r.target_price / p - 1) * 100, 1) if (r.target_price and r.target_price > 0) else None


def upsert_prices(market, rows, as_of=None):
    """섹터맵 갱신 결과(종목별 price · change_pct · market_cap · sector) 반영.
    as_of: 시세 기준 시각(UTC). 저장된 섹터맵 스냅샷에서 채울 때는 그 스냅샷 시각을 쓴다."""
    M, db = D["Model"], D["db"]
    try:
        with D["app"].app_context():
            existing = {r.ticker: r for r in M.query.filter_by(market=market).all()}
            names = _sector_names()[market]
            now = as_of or datetime.utcnow()
            for x in rows:
                r = existing.get(x["ticker"])
                if r is None:
                    r = M(ticker=x["ticker"], market=market)
                    db.session.add(r)
                r.name = x.get("name") or r.name
                r.sector, r.sector_name = x.get("sector"), names.get(x.get("sector"))
                r.price, r.change_pct = _f(x.get("price")), _f(x.get("change_pct"))
                if x.get("market_cap"):
                    r.market_cap = _f(x["market_cap"])
                r.price_updated_at = r.updated_at = now
                derive(r)
            db.session.commit()
    except Exception as e:
        log(f"가격 반영 실패 {market}: {e}")
        try:
            D["db"].session.rollback()
        except Exception:
            pass


def backfill_prices():
    """가격이 빈 시장이 있으면 이미 저장된 섹터맵 스냅샷으로 채운다.
    가격은 섹터맵이 '갱신될 때'만 넘어오므로, 배포 직후가 주말·휴장이면 다음 장까지 비어 있었다
    (2026-11-21: 토요일 새벽 배포 → 한국 0종목, 미국은 금요일 마감 갱신이 배포 뒤라 정상)."""
    M = D["Model"]
    done = {}
    for market in ("KR", "US"):
        try:
            with D["app"].app_context():
                total = M.query.filter_by(market=market).count()
                priced = M.query.filter_by(market=market).filter(M.price.isnot(None)).count()
            if total and priced >= total * 0.9:
                continue
            snap = D["sector_snapshot"](market) if D.get("sector_snapshot") else None
            rows = [m for g in (snap or {}).get("groups", []) for m in g.get("members", [])]
            if not rows:
                continue
            as_of = None
            try:
                as_of = datetime.fromisoformat(snap["updated_at"].rstrip("Z"))
            except Exception:
                pass
            upsert_prices(market, rows, as_of=as_of)
            done[market] = len(rows)
            log(f"{market} 가격 {len(rows)}종목을 저장된 섹터맵 스냅샷({snap.get('updated_at')})으로 채움")
        except Exception as e:
            log(f"{market} 가격 채우기 실패: {e}")
    return done


def trend_score(x, high52=None):
    """0~100 추세 점수: 이동평균 정배열 30 · 20일선 위 15 · MACD 상승 15 · RSI 50~70 15 · 일목 구름 위 10 · 52주 고점 10% 이내 15"""
    s = 0
    c = x.get("close")
    if x.get("ma5") and x.get("ma20") and x.get("ma60") and x["ma5"] > x["ma20"] > x["ma60"]:
        s += 30
    if c and x.get("ma20") and c > x["ma20"]:
        s += 15
    if x.get("macd") is not None and x.get("macd_signal") is not None and x["macd"] > x["macd_signal"]:
        s += 15
    r = x.get("rsi")
    if r is not None:
        s += 15 if 50 <= r <= 70 else 7 if (45 <= r < 50 or 70 < r <= 75) else 0
    if x.get("above_cloud"):
        s += 10
    if c and high52 and c >= high52 * 0.9:
        s += 15
    return s


def _ret(df, n):
    """최근 n 거래일 수익률 % (종가 기준). 봉이 모자라면 None."""
    try:
        c = df["Close"].dropna()
        if len(c) <= n:
            return None
        a, b = float(c.iloc[-1]), float(c.iloc[-1 - n])
        return round((a / b - 1) * 100, 2) if b > 0 else None
    except Exception:
        return None


def donchian_fields(df, n_high=55, n_low=20):
    """배치 일봉 기준 돈치안 값 (bot_engine.trend_feats · indicators DC55_high/DC20_low 와 같은 식, 마지막 봉 제외).
    dc_close = 그 마지막 봉 종가 — 중장기 추세 봇이 판정하는 '종가'. 봉이 모자라면 None."""
    try:
        if len(df) < n_high + 1:
            return {"dc55_high": None, "dc20_low": None, "dc_close": None}
        return {"dc55_high": _f(df["High"].iloc[-n_high - 1:-1].max()),
                "dc20_low": _f(df["Low"].iloc[-n_low - 1:-1].min()),
                "dc_close": _f(df["Close"].iloc[-1])}
    except Exception:
        return {"dc55_high": None, "dc20_low": None, "dc_close": None}


def tech_fields(x, df):
    hi = _f(df["High"].iloc[-252:].max()) if len(df) else None
    lo = _f(df["Low"].iloc[-252:].min()) if len(df) else None
    return {**donchian_fields(df), "ma20": _f(x.get("ma20")), "ma60": _f(x.get("ma60")),
        "ret5": _ret(df, 5), "ret20": _ret(df, 20),
        "rsi14": _f(x.get("rsi")), "bb_pos": _f(x.get("bb_pos")), "volume_ratio": _f(x.get("vol_ratio")),
        "ma_aligned": bool(x.get("ma5") and x.get("ma20") and x.get("ma60") and x["ma5"] > x["ma20"] > x["ma60"]),
        "trend_score": trend_score(x, hi), "high52": hi, "low52": lo,
    }


def upsert_technicals(market, feats, data):
    """AI 봇 배치가 계산한 지표(feats: ticker → compute_features 결과, data: ticker → 일봉) 반영."""
    M, db = D["Model"], D["db"]
    try:
        with D["app"].app_context():
            existing = {r.ticker: r for r in M.query.filter_by(market=market).all()}
            now = datetime.utcnow()
            n = 0
            for t, x in feats.items():
                df = data.get(t)
                r = existing.get(t)
                if r is None or df is None:
                    continue
                for k, v in tech_fields(x, df).items():
                    setattr(r, k, v)
                if r.price is None and x.get("close"):         # 섹터맵 가격이 아직 없을 때만 일봉 종가로
                    r.price = _f(x["close"])
                    r.change_pct = round(x["chg_pct"], 2) if x.get("chg_pct") is not None else None
                    # 기준 시각 = 그 일봉의 장 마감 시각(UTC). Yahoo 당일 봉이 비면 전날 종가일 수 있어 '지금'으로 적지 않는다
                    bar = x.get("date")
                    r.price_updated_at = (datetime(bar.year, bar.month, bar.day, 6, 30) if market == "KR"
                                          else datetime(bar.year, bar.month, bar.day, 21, 0)) if bar else now
                    derive(r)
                r.tech_updated_at = r.updated_at = now
                n += 1
            db.session.commit()
            return n
    except Exception as e:
        log(f"기술 지표 반영 실패 {market}: {e}")
        try:
            D["db"].session.rollback()
        except Exception:
            pass
        return 0


SHAPE_WARM_KEY = f"screener_warm_shapes_v{chart_shapes.VER}"    # 차트 모양 목록 1회 채우기 표시 (배포 직후 첫 장 마감 배치 전용) — 모양 기준(VER)이 바뀌면 한 번 더 채운다
DC_WARM_KEY = "snap_dc_warm_v1"        # 새 지표 컬럼(dc55 · dc20 · ma20 · ma60) 1회 채우기 표시 — 키를 바꾸면 한 번 더 채운다


def warm_todo(market):
    """워밍업 대상: 기술 지표가 한 번도 없는 종목 + (시장별 1회) 55일 돌파 · 주도 섹터용 새 컬럼이 비어 있는 종목.
    새 컬럼은 봇 장 마감 배치가 채우므로, 배포 직후 첫 배치 전에도 프리셋이 바로 동작하게 한 번만 미리 채운다."""
    M = D["Model"]
    todo = [r.ticker for r in M.query.filter_by(market=market).filter(M.tech_updated_at.is_(None)).all()]
    if not _flag_done(f"{DC_WARM_KEY}:{market}"):
        seen = set(todo)
        todo += [r.ticker for r in M.query.filter_by(market=market).filter(
            M.price.isnot(None), (M.dc55_high.is_(None)) | (M.ma60.is_(None))).all() if r.ticker not in seen]
    return todo


def _flag_done(key):
    try:
        return bool(D["flag_get"](key)) if D.get("flag_get") else True
    except Exception:
        return True


def _flag_set(key):
    try:
        if D.get("flag_put"):
            D["flag_put"](key)
    except Exception as e:
        log(f"워밍업 표시 저장 실패 {key}: {e}")


def warm_technicals(markets=("KR", "US")):
    """기술 지표가 비어 있는 종목(+ 시장별 1회 새 지표 컬럼이 빈 종목)을 40종목씩 받아 채운다 (한 번에 한 묶음만 메모리에).
    같은 일봉으로 추세 셋업 방어선(ma20 · low20 · ma60 · turnover20)도 채운다 (D['on_warm'], 추가 다운로드 없음)."""
    if _state["warming_tech"]:
        return
    _state["warming_tech"] = True
    try:
        M = D["Model"]
        for market in markets:
            with D["app"].app_context():
                todo = warm_todo(market)
            if todo:
                log(f"{market} 기술 지표 워밍업 {len(todo)}종목")
            for i in range(0, len(todo), 40):
                while D["bot_lock"]():          # 봇 배치·장중 체크 중이면 기다림
                    time.sleep(10)
                part = todo[i:i + 40]
                data = D["download_daily"](part, period="1y", chunk=40, pause=0)
                feats = {}
                for t, df in data.items():
                    try:
                        feats[t] = D["compute_features"](df)
                    except Exception:
                        pass
                upsert_technicals(market, feats, data)
                if D.get("on_warm"):
                    try:
                        D["on_warm"](market, data)
                    except Exception as e:
                        log(f"추세 셋업 방어선 채우기 실패: {e}")
                del data, feats
                gc.collect()
                time.sleep(2)
            _flag_set(f"{DC_WARM_KEY}:{market}")
            _warm_shapes(market)
        log("기술 지표 워밍업 끝")
    except Exception as e:
        log(f"기술 지표 워밍업 실패: {e}")
    finally:
        _state["warming_tech"] = False


def _warm_shapes(market):
    """차트 모양 목록이 비어 있으면 시장별 1회 채운다 (배포 직후 첫 장 마감 배치 전용). 실패해도 다른 워밍업에 영향 없음."""
    key = f"{SHAPE_WARM_KEY}:{market}"
    try:
        if not D.get("shape_put") or _flag_done(key):
            return
        if shape_map(market):                       # 장 마감 배치가 먼저 채웠음
            _flag_set(key)
            return
        M = D["Model"]
        with D["app"].app_context():
            todo = [t for (t,) in M.query.with_entities(M.ticker).filter(M.market == market, M.price.isnot(None)).order_by(M.ticker)]
        out, n_ok = {}, 0
        for i in range(0, len(todo), 40):
            while D["bot_lock"]():                  # 봇 배치·장중 체크 중이면 기다림
                time.sleep(10)
            data = D["download_daily"](todo[i:i + 40], period="1y", chunk=40, pause=0)
            n_ok += len(data)
            out.update(_shapes_of(data, _open_day(market)))
            del data
            gc.collect()
            time.sleep(2)
        if not n_ok:
            log(f"{market} 차트 모양 초기 워밍업: 일봉을 받지 못함 (다음 시작 때 다시)")
            return
        if not shape_map(market):                   # 받는 동안 장 마감 배치가 저장했으면 그 목록을 둔다
            D["shape_put"](market, out)
        _flag_set(key)
        log(f"{market} 차트 모양 초기 워밍업 {len(out)}종목 (일봉 {n_ok}종목)")
    except Exception as e:
        log(f"경고: {market} 차트 모양 초기 워밍업 실패: {e}")


def _open_day(market):
    """정규장이 열려 있으면 그 날짜 (아직 안 끝난 오늘 봉을 빼려고), 아니면 None."""
    now = market_hours._local(market, None)
    return now.date() if market_hours.is_market_open(market, now) else None


# ── 펀더멘탈 (7일 순환) ─────────────────────────────────────────────────────────
def fetch_fundamentals(ticker):
    """종목 1개의 주당 지표·목표가·52주 고저·4팩터 점수. 실패한 항목은 None."""
    import yfinance as yf
    out = {}
    stock = yf.Ticker(ticker)
    try:
        info = stock.info or {}
    except Exception:
        info = {}
    if market_of(ticker) == "KR":
        # 종목 상세와 같은 함수: 최근 4분기(TTM) EPS 우선, 없으면 직전 연간 EPS (app.kr_per_basis)
        code = ticker.split(".")[0]
        try:
            integ = D["kr_integration"](code) or {}
            eps, basis = D["kr_per_basis"](code)
            if eps is None and basis == "TTM":      # 적자: 빈 값 대신 실제 음수 EPS 저장 → '자료 없음'과 구분, 흑자이던 때 값이 남지 않음
                eps = integ.get("eps")
            out.update(eps=eps, forward_eps=integ.get("cns_eps"), bps=integ.get("bps"), dps=integ.get("dps"),
                       high52=integ.get("high52"), low52=integ.get("low52"), target_price=integ.get("target"))
        except Exception as e:
            log(f"{ticker} 네이버 지표 실패: {e}")
    else:
        out.update(eps=_f(info.get("trailingEps")), forward_eps=_f(info.get("forwardEps")),
                   bps=_f(info.get("bookValue")), dps=_f(info.get("dividendRate")) or (0.0 if info else None),
                   target_price=_f(info.get("targetMeanPrice")),
                   high52=_f(info.get("fiftyTwoWeekHigh")), low52=_f(info.get("fiftyTwoWeekLow")))
    try:
        from analysis.advanced import compute_advanced_metrics
        hist = stock.history(period="1y", interval="1d", auto_adjust=False)
        fac = (compute_advanced_metrics(stock, info, hist) or {}).get("factors") or {}
        sc = {k: _f((fac.get(k) or {}).get("score")) for k in ("quality", "value", "growth", "momentum")}
        qvg = [sc[k] for k in ("quality", "value", "growth") if sc[k] is not None]
        out.update(quality_score=sc["quality"], value_score=sc["value"], growth_score=sc["growth"],
                   momentum_score=sc["momentum"], fundamental_score=round(sum(qvg) / len(qvg), 1) if qvg else None)
    except Exception as e:
        log(f"{ticker} 4팩터 실패: {e}")
    return out


def next_earnings_of(ticker, today=None):
    """다음 실적 발표일 'YYYY-MM-DD'(한국 날짜) | None. analysis/earnings.get_earnings(6시간 캐시)를 그대로 쓰고,
    ETF·미지원·실패는 조용히 None — 펀더멘탈 6초 순환을 멈추거나 늦추지 않는다 (earnings 자체가 4초 제한)."""
    fn = D.get("earnings")
    if not fn:
        return None
    try:
        r = fn(ticker) or {}
        n = r.get("next_earnings") if r.get("available") else None
        return str(n.get("date_kst") or n.get("date"))[:10] if n else None
    except Exception:
        return None


def refresh_fundamentals(ticker):
    """펀더멘탈을 받아 스냅샷에 저장. 실패해도 갱신 시각은 남겨 같은 종목만 계속 붙잡지 않게 한다.
    다음 실적일(next_earnings_date)도 함께 — 새 값이 없을 때 기존 값이 최근(어제 이후)이면 남겨 D+1 블랙아웃을 지킨다."""
    M, db = D["Model"], D["db"]
    data = fetch_fundamentals(ticker)
    ned = next_earnings_of(ticker)
    with D["app"].app_context():
        r = M.query.filter_by(ticker=ticker).first()
        if r is None:
            return None
        for k, v in data.items():
            if v is not None or k in ("target_price",):
                setattr(r, k, v)
        if hasattr(r, "next_earnings_date"):
            keep = r.next_earnings_date and r.next_earnings_date >= (datetime.utcnow() - timedelta(days=2)).date().isoformat()
            if ned or not keep:
                r.next_earnings_date = ned
        r.fund_updated_at = r.updated_at = datetime.utcnow()
        derive(r)
        db.session.commit()
        return {k: getattr(r, k) for k in ("fundamental_score", "per", "pbr", "upside_pct")}


def fund_scores(tickers):
    """{ticker: fundamental_score} — DB 조회만 (외부 호출 0). 중장기 추세 봇 펀더멘털 안전망 예비 값."""
    M = D["Model"]
    want = sorted({(t or "").upper() for t in tickers if t})
    out = {}
    for i in range(0, len(want), 300):
        for t, v in M.query.with_entities(M.ticker, M.fundamental_score).filter(M.ticker.in_(want[i:i + 300])).all():
            if v is not None:
                out[t] = v
    return out


def earnings_dates(tickers):
    """{ticker: next_earnings_date} — DB 조회만 (외부 호출 0). AI 봇 실적 블랙아웃 1순위."""
    M = D["Model"]
    want = sorted({(t or "").upper() for t in tickers if t})
    if not want or not hasattr(M, "next_earnings_date"):
        return {}
    out = {}
    for i in range(0, len(want), 300):
        for t, d in M.query.with_entities(M.ticker, M.next_earnings_date).filter(M.ticker.in_(want[i:i + 300])).all():
            if d:
                out[t] = d
    return out


def _next_stale():
    M = D["Model"]
    cutoff = datetime.utcnow() - FUND_MAX_AGE
    with D["app"].app_context():
        # 한 번도 안 받은 종목 → 오래된 종목 순, 같은 조건이면 시총 큰 종목부터
        r = (M.query.filter((M.fund_updated_at.is_(None)) | (M.fund_updated_at < cutoff))
             .order_by(M.fund_updated_at.isnot(None), M.fund_updated_at.asc(), M.market_cap.is_(None), M.market_cap.desc())
             .first())
        return r.ticker if r else None


def _theme_tick():
    f = D.get("theme_tick")
    if f:
        try:
            f()
        except Exception as e:
            log(f"테마 뉴스 오류: {e}")


def _idle(seconds):
    """seconds 동안 쉬되 FUND_PACE_SEC 마다 테마 뉴스 차례를 확인 (봇 작업 중엔 건너뜀)."""
    end = time.time() + seconds
    while time.time() < end:
        time.sleep(FUND_PACE_SEC)
        if not D["bot_lock"]():
            _theme_tick()


def _loop():
    time.sleep(40)
    try:
        with D["app"].app_context():
            seed_rows()
    except Exception as e:
        log(f"빈 행 생성 실패: {e}")
    try:
        backfill_prices()
    except Exception as e:
        log(f"가격 채우기 오류: {e}")
    try:
        warm_technicals()
    except Exception as e:
        log(f"워밍업 오류: {e}")
    while True:
        try:
            if D["bot_lock"]():
                time.sleep(15)
                continue
            _theme_tick()                              # 테마 뉴스: 25초에 최대 1건 (새 스레드 없음)
            t = _next_stale()
            if not t:
                backfill_prices()                      # 할 일이 없을 때 빈 가격만 확인 (DB 개수 조회 2번)
                _idle(600)                             # 10분 쉬는 동안에도 6초마다 테마 뉴스 차례만 확인
                continue
            _state["fund_running"] = True
            refresh_fundamentals(t)
            gc.collect()
        except Exception as e:
            log(f"펀더멘탈 갱신 오류: {e}")
            try:
                D["db"].session.rollback()
            except Exception:
                pass
        finally:
            _state["fund_running"] = False
        time.sleep(FUND_PACE_SEC)


_started = False


def start():
    global _started
    if _started or os.environ.get("SCREENER_SCHEDULER", "1") == "0":
        return
    _started = True
    threading.Thread(target=_loop, daemon=True, name="screener").start()
    log("백그라운드 시작 (SCREENER_SCHEDULER=0 으로 끌 수 있음)")


# ── 조회 ───────────────────────────────────────────────────────────────────────
# market: 그 시장 종목만 거른다 (query 가 시장을 바꿈) · hide: 이 시장을 고르면 버튼을 숨긴다 (screener.js)
PRESETS = [
    {"key": "quality_oversold", "emoji": "💎", "name": "우량주 과매도",
     "desc": "펀더멘탈 70점 이상인데 RSI 35 이하 또는 볼린저 밴드 하단 25% 이내로 눌린 종목", "sort": "fundamental"},
    {"key": "breakout_volume", "emoji": "🚀", "name": "추세 돌파 + 수급", "market": "US", "hide": ["KR"],
     "desc": "미국 종목만: 5·20·60일 이동평균 정배열, 거래량이 평균의 130% 이상, RSI 45~70", "sort": "volume_ratio"},
    {"key": "value", "emoji": "🏷️", "name": "저평가 가치주",
     "desc": "펀더멘탈 75점 이상, PER 0~15배, 목표가까지 상승여력 15% 이상", "sort": "upside_pct"},
    {"key": "momentum_today", "emoji": "🔥", "name": "당일 모멘텀", "market": "US", "hide": ["KR"],
     "desc": "미국 종목만: 오늘 3% 이상 오르고 거래량이 평균의 150% 이상", "sort": "change_pct"},
    {"key": "ai_signals", "emoji": "🤖", "name": "AI 봇 최근 신호",
     "desc": "최근 7일 안에 AI 봇 매수 신호가 나온 종목", "sort": "fundamental"},
    # ── 선행지표 프리셋 (7단계, screener_signals 표만 조인 — 요청 중 외부 호출 없음) ──
    {"key": "earnings_beat", "emoji": "🎯", "name": "연속 어닝 Beat", "signal": "earn",
     "desc": "최근 3분기 이상 연속으로 예상 EPS 를 넘었거나, 최근 4분기 중 3번 이상 Beat · 평균 서프라이즈 플러스인 종목", "sort": "beat"},
    {"key": "flow_double", "emoji": "🤝", "name": "외인·기관 쌍끌이", "signal": "flow", "market": "KR",
     "desc": "최근 5일 외국인과 기관이 함께 순매수한 한국 종목 (5일 합산 순매수 금액 순)", "sort": "flow"},
    {"key": "short_squeeze", "emoji": "🩳", "name": "공매도 스퀴즈/커버링", "signal": "short",
     "desc": "미국: 공매도 비율 5% 이상 또는 청산 3일 이상 + 상승·거래량 활성 / 한국: 잔고 1% 이상이면서 5일 감소(커버링) 또는 잔고 2% 이상",
     "sort": "squeeze"},
    # ── 🧭 주도 테마 Top 2 + 주도 섹터 Top 2 (market_regime 30분 캐시 · 스냅샷 DB 만, 외부 호출 0) ──
    {"key": "leading_sector", "emoji": "🧭", "name": "주도 섹터", "badges": "lead",
     "desc": "시장별 20일 주도 테마 2개의 종목 먼저, 다음은 20일 수익률 상위 2개 섹터(지주·기타 제외) 종목(20일 수익률이 마이너스인 테마의 종목은 제외) "
             "· 현재가 > 60일선 · 펀더멘털 50점 이상(점수 없는 종목은 뒤로) · 20일선 -2% ~ +3% 눌림목 우선", "sort": "leading"},
    # ── 📐 차트 모양 (장 마감 배치가 chart_shapes.near_shape 로 찾아 ai_cache 에 저장한 목록만, 점수 · 순위에는 쓰지 않음) ──
    {"key": "chart_shape", "emoji": "📐", "name": "차트 모양", "badges": "shape",
     "desc": "헤드앤숄더 · 쌍바닥 · 쐐기 · 깃발 등이 거의 완성된 종목", "sort": "shape"},
]


def presets():
    """지금 쓰는 프리셋. 새 규칙 봇으로 바뀐 뒤에는 옛 봇 신호만 보는 'AI 봇 최근 신호'를 뺀다."""
    off = D["rules_on"]() if D.get("rules_on") else False
    return [p for p in PRESETS if not (off and p["key"] == "ai_signals")]


LS_FUND_MIN = 50                                    # 🧭 주도 섹터 펀더멘털 하한
LS_PULL_MIN, LS_PULL_MAX = -2.0, 3.0                # 20일선 근접 눌림목 (market_regime.PULLBACK 과 같은 범위)
TL_FUND_MIN, TL_VOL_MIN, TL_NEAR_PCT = 45, 1.2, 3.0          # (v1 돈치안 55/20 — dc 근거 계산 · 종목 상세 호환용으로만 유지)
EARN_MIN_STREAK, EARN_MIN_BEATS = 3, 3
SQ_US_PCT, SQ_US_DAYS, SQ_KR_COVER, SQ_KR_HIGH = 5.0, 3.0, 1.0, 2.0
SORTS = {"fundamental": "fundamental_score", "change_pct": "change_pct", "upside_pct": "upside_pct",
         "volume_ratio": "volume_ratio", "market_cap": "market_cap", "rsi": "rsi14", "per": "per",
         "trend": "trend_score"}


def _ai_signal_tickers(days=7):
    S = D["AiSignal"]
    since = date.today() - timedelta(days=days)
    rows = S.query.filter(S.signal_date >= since, S.side == "BUY").all()
    out = {}
    for s in rows:
        out.setdefault(s.ticker, []).append(s.strategy_key)
    return out


def preset_cond(key, M, S):
    """프리셋 조건식 목록 | None. 발굴 목록(query)과 종목 상세 발굴 배지(stock_facts)가 같은 조건을 쓴다."""
    if key == "quality_oversold":
        return [M.fundamental_score >= 70, (M.rsi14 <= 35) | (M.bb_pos <= 25)]
    if key == "value":
        return [M.fundamental_score >= 75, M.per > 0, M.per <= 15, M.upside_pct >= 15]
    if key == "earnings_beat":
        return [(S.earn_beat_streak >= EARN_MIN_STREAK) | ((S.earn_beats_4q >= EARN_MIN_BEATS) & (S.earn_avg_surprise > 0))]
    if key == "flow_double":
        return [M.market == "KR", S.flow_foreign_5d > 0, S.flow_inst_5d > 0]
    return None


def _won(v):
    """순매수 금액(원) → '+320억' · '+1.2조'."""
    e = v / 1e8
    return f"{e / 1e4:+.1f}조" if abs(e) >= 1e4 else f"{e:+,.0f}억" if abs(e) >= 1 else f"{v / 1e4:+,.0f}만원"


def _hit_line(key, m, s):
    """걸린 기준의 근거 한 줄 (저장된 값 그대로)."""
    if key == "quality_oversold":
        low = [f"RSI {m.rsi14:.0f}" if m.rsi14 is not None and m.rsi14 <= 35 else "",
               "볼린저 하단" if m.bb_pos is not None and m.bb_pos <= 25 else ""]
        return " · ".join([f"재무 {m.fundamental_score:.0f}점"] + [x for x in low if x])
    if key == "value":
        return f"재무 {m.fundamental_score:.0f}점 · PER {m.per:.1f} · 상승여력 {m.upside_pct:+.0f}%"
    if key == "earnings_beat":
        n = s.earn_beat_streak or 0
        head = f"{n}분기 연속" if n >= EARN_MIN_STREAK else f"최근 4분기 중 {s.earn_beats_4q}번"
        return head + (f" · 평균 {s.earn_avg_surprise:+.1f}%" if s.earn_avg_surprise is not None else "")
    return f"5일 외국인 {_won(s.flow_foreign_5d)} · 기관 {_won(s.flow_inst_5d)}"


HIT_PRESETS = (("earnings_beat", "어닝 Beat"), ("quality_oversold", "우량주 과매도"), ("value", "저평가 가치주"), ("flow_double", "외인 · 기관 수급"))


def stock_facts(ticker):
    """종목 상세용: 지금 걸려 있는 발굴 프리셋 [{key, name, lines}] 와 저장된 EPS. 스냅샷 · 선행지표 표만 읽는다 (외부 호출 0)."""
    from sqlalchemy import and_, case
    M, S = D["Model"], D["Signal"]
    flags = [case((and_(*preset_cond(k, M, S)), 1), else_=0) for k, _ in HIT_PRESETS]
    row = D["db"].session.query(M, S, *flags).outerjoin(S, S.ticker == M.ticker).filter(M.ticker == ticker).first()
    if row is None:
        return {"hits": [], "eps": None}
    m, s = row[0], row[1]
    return {"eps": _f(m.eps), "hits": [{"key": k, "name": n, "lines": [_hit_line(k, m, s)]}
                                       for (k, n), on in zip(HIT_PRESETS, row[2:]) if on]}


def query(args):
    """GET /api/screener 파라미터 → 결과 dict. DB 쿼리만 사용 (선행지표는 screener_signals 를 바깥 조인).
    preset 은 쉼표로 여러 개 — 모두 만족하는 종목만, 기본 정렬은 마지막 프리셋."""
    from sqlalchemy import and_, or_
    M, S = D["Model"], D["Signal"]
    q = D["db"].session.query(M, S).outerjoin(S, S.ticker == M.ticker).filter(M.price.isnot(None))
    by_key = {p["key"]: p for p in presets()}
    preset_keys = [k for k in dict.fromkeys(x.strip() for x in (args.get("preset") or "").split(",")) if k in by_key]
    pdefs = [by_key[k] for k in preset_keys]
    market = (args.get("market") or "ALL").upper()
    req_markets = {p["market"] for p in pdefs if p.get("market")}      # 한 시장 전용: 외인·기관 쌍끌이 = 한국 · 추세 돌파 + 수급, 당일 모멘텀 = 미국
    if len(req_markets) > 1:                         # 한국 전용 + 미국 전용: 함께 만족하는 종목이 없다
        q = q.filter(M.ticker == "__none__")
    elif req_markets:
        market = next(iter(req_markets))
    if market in ("KR", "US"):
        q = q.filter(M.market == market)
    ai_map, lead_map, tiers, shapes = {}, None, None, None
    for key in preset_keys:
        cond = preset_cond(key, M, S)
        if cond is not None:
            q = q.filter(*cond)
        elif key == "breakout_volume":
            q = q.filter(M.ma_aligned.is_(True), M.volume_ratio >= 1.3, M.rsi14 >= 45, M.rsi14 <= 70)
        elif key == "momentum_today":
            q = q.filter(M.change_pct >= 3, M.volume_ratio >= 1.5)
        elif key == "ai_signals":
            ai_map = _ai_signal_tickers()
            q = q.filter(M.ticker.in_(list(ai_map) or ["__none__"]))
        elif key == "leading_sector":
            lead_map, tiers = leading_map(market), theme_tiers(market)
            conds = [and_(M.market == mk, M.sector.in_([s for (m2, s) in lead_map if m2 == mk]), M.ticker.notin_(list(tiers[1])))
                     for mk in sorted({m2 for (m2, _) in lead_map})]
            if tiers[0]:
                conds.append(M.ticker.in_(list(tiers[0])))
            q = q.filter(or_(*conds) if conds else M.ticker == "__none__", M.ma60.isnot(None), M.price > M.ma60,
                         or_(M.fundamental_score.is_(None), M.fundamental_score >= LS_FUND_MIN))
        elif key == "chart_shape":
            shapes = shape_map(market)
            if args.get("shape_go") in ("1", "-1"):          # 위 ↑ · 아래 ↓ 고르기: 완성선이 있는 쪽
                shapes = {t: x for t, x in shapes.items() if x["go"] == int(args["shape_go"])}
            q = q.filter(M.ticker.in_(list(shapes) or ["__none__"]))
        elif key == "short_squeeze":
            us = and_(M.market == "US", or_(S.short_pct >= SQ_US_PCT, S.short_ratio >= SQ_US_DAYS),
                      or_(M.change_pct > 0, M.volume_ratio >= 1.0))
            kr = and_(M.market == "KR", or_(and_(S.short_bal_pct >= SQ_KR_COVER, S.short_bal_chg_5d < 0), S.short_bal_pct >= SQ_KR_HIGH))
            q = q.filter(or_(us, kr))

    def num(k):
        v = args.get(k)
        return _f(v) if v not in (None, "") else None
    if args.get("sector"):
        q = q.filter(M.sector == args.get("sector"))
    if num("min_fundamental") is not None:
        q = q.filter(M.fundamental_score >= num("min_fundamental"))
    if num("min_rsi") is not None:
        q = q.filter(M.rsi14 >= num("min_rsi"))
    if num("max_rsi") is not None:
        q = q.filter(M.rsi14 <= num("max_rsi"))
    if num("max_per") is not None:
        q = q.filter(M.per > 0, M.per <= num("max_per"))
    if num("min_upside") is not None:
        q = q.filter(M.upside_pct >= num("min_upside"))

    sort_key = args.get("sort_by") or (pdefs[-1]["sort"] if pdefs else "market_cap")
    asc = (args.get("order") or "desc").lower() == "asc"
    special = _signal_sort(sort_key, M, S)
    if sort_key == "leading":
        special = leading_order(M, leading_map(market) if lead_map is None else lead_map, *(tiers or theme_tiers(market)))
    if sort_key == "shape":
        special = shape_order(M, shape_map(market) if shapes is None else shapes)
    if special is not None:                          # 선행지표 프리셋 기본 정렬 (여러 열)
        q = q.order_by(*special, M.market_cap.desc())
    else:
        col = getattr(M, SORTS.get(sort_key, "market_cap"))
        q = q.order_by(col.is_(None), col.asc() if asc else col.desc(), M.market_cap.desc())
    try:
        limit = max(1, min(200, int(args.get("limit", 50))))
    except ValueError:
        limit = 50
    total = q.count()
    rows = q.limit(limit).all()
    sig_meta = D["signals"].coverage(market) if any(p.get("signal") for p in pdefs) and D.get("signals") else None
    items = [row_dict(r, ai_map.get(r.ticker), s) for r, s in rows]
    lead_meta = theme_meta = None
    if lead_map is not None:
        lead_meta = [{"market": mk, "rank": it["rank"], "name": it["name"], "ret_pct": it["ret_pct"], "basis": it.get("basis")}
                     for (mk, _s), it in sorted(lead_map.items(), key=lambda z: (z[0][0], z[1]["rank"]))]
        for d, (r, _s) in zip(items, rows):
            d.update(lead_badge(r, lead_map, tiers[0]))
        theme_meta = [{"market": x["market"], "rank": x["rank"], "name": x["name"], "ret20": x["ret20"]}
                      for x in sorted({x["id"]: x for x in tiers[0].values()}.values(), key=lambda x: (x["market"] or "", x["rank"]))]
    if shapes is not None:
        for d in items:
            x, p = shapes[d["ticker"]], d.get("price")
            d["shape"] = {**x, "gap_pct": round((x["to"] / p - 1) * 100, 2) if p and p > 0 else None}
    return {"total": total, "items": items,
            "preset": pdefs[-1] if pdefs else None, "presets": pdefs, "sort_by": sort_key, "order": "asc" if asc else "desc", "market": market,
            "meta": coverage(market), "signal_meta": sig_meta, "leading": lead_meta, "leading_themes": theme_meta}


def _shapes_of(data, skip_day=None):
    """{ticker: 일봉} → {ticker: near_shape}. 못 읽는 종목은 건너뛴다. skip_day: 이 날짜의 봉은 뺀다 (장중의 오늘 봉)."""
    out = {}
    for t, df in (data or {}).items():
        try:
            x = df[["High", "Low", "Close"]].dropna()
            if skip_day is not None and len(x) and x.index[-1].date() == skip_day:
                x = x.iloc[:-1]
            s = chart_shapes.near_shape(x["High"].tolist(), x["Low"].tolist(), x["Close"].tolist())
        except Exception:
            continue
        if s:
            out[t] = s
    return out


def save_shapes(market, data):
    """장 마감 배치 일봉 → 거의 완성된 차트 모양 {ticker: near_shape} 저장 (추가 다운로드 0)."""
    out = _shapes_of(data)
    if data:                                         # 일봉을 하나도 못 받은 날은 직전 목록을 둔다
        D["shape_put"](market, out)
        log(f"{market} 차트 모양 {len(out)}종목 (일봉 {len(data)}종목)")
    return len(out)


def shape_map(market="ALL"):
    """{ticker: 모양} — 저장된 목록만 읽는다. 아직 채워지지 않았으면 {}."""
    out = {}
    for mk in ([market] if market in ("KR", "US") else ["KR", "US"]):
        out.update((D["shape_get"](mk) if D.get("shape_get") else None) or {})
    return out


def shape_order(M, shapes):
    """📐 완성선까지 남은 폭이 작은 순 (이미 넘은 종목 먼저 — 아래로 완성되는 모양은 아래로 넘은 것), 모양 · 가격이 없는 종목은 뒤."""
    from sqlalchemy import case, func
    if not shapes:
        return []
    to, go = (case({t: x[k] for t, x in shapes.items()}, value=M.ticker) for k in ("to", "go"))
    gap = (to / func.nullif(M.price, 0) - 1.0) * go                        # 가격 0 이어도 0 으로 나누지 않게
    return [gap.is_(None), gap.asc()]


def leading_map(market="ALL"):
    """{(market, sector_key): 주도 섹터 항목} — market_regime.get_leading (30분 메모리 캐시 · 스냅샷 DB, 외부 호출 0)."""
    import market.market_regime as market_regime
    out = {}
    for mk in (["KR", "US"] if market not in ("KR", "US") else [market]):
        try:
            for it in market_regime.get_leading(mk) or []:
                out[(mk, it["sector"])] = it
        except Exception:
            D["db"].session.rollback()
    return out


def theme_tiers(market="ALL"):
    """({종목: 주도 테마 항목}, 약세 테마 종목 집합) — market_regime.get_theme_tiers 를 시장마다 (30분 메모리 캐시, 외부 호출 0)."""
    import market.market_regime as market_regime
    lead, weak = {}, set()
    for mk in (["KR", "US"] if market not in ("KR", "US") else [market]):
        try:
            a, b = market_regime.get_theme_tiers(mk)
            lead.update(a)
            weak |= b
        except Exception:
            D["db"].session.rollback()
    return lead, weak


def leading_order(M, lead_map, themes=None, weak=()):
    """🧭 주도 섹터 정렬: 주도 테마 1위 → 2위 → 주도 섹터 1위 → 2위(약세 테마 종목은 맨 뒤), 그 안에서
    20일선 -2%~+3% 눌림목 먼저, 펀더멘털 점수 없는 종목 뒤, 펀더멘털 높은 순."""
    from sqlalchemy import and_, case
    themes = themes or {}
    whens = [(M.ticker.in_([t for t, x in themes.items() if x["rank"] == n]), n) for n in sorted({x["rank"] for x in themes.values()})]
    if weak:
        whens.append((M.ticker.in_(list(weak)), 99))
    whens += [(and_(M.market == mk, M.sector == sec), 10 + it["rank"]) for (mk, sec), it in lead_map.items()]
    rank = case(*whens, else_=99) if whens else case((M.id.isnot(None), 99), else_=99)
    gap = (M.price / M.ma20 - 1) * 100
    pull = case((and_(M.ma20.isnot(None), M.ma20 > 0, gap >= LS_PULL_MIN, gap <= LS_PULL_MAX), 0), else_=1)
    return [rank, pull, M.fundamental_score.is_(None), M.fundamental_score.desc()]


def lead_badge(r, lead_map, themes=None):
    """결과 행 근거: 주도 테마(있으면 화면은 이것만) · 주도 섹터 N위 (+ 기준 수익률), 20일선 이격도 · 눌림목 여부."""
    th = (themes or {}).get(r.ticker.upper())
    it = lead_map.get((r.market, r.sector))
    gap = round((r.price / r.ma20 - 1) * 100, 2) if (r.price and getattr(r, "ma20", None)) else None
    return {"lead": ({"rank": it["rank"], "name": it["name"], "ret_pct": it["ret_pct"], "basis": it.get("basis")} if it else None),
            "lead_theme": {k: th[k] for k in ("rank", "name", "ret20")} if th else None,
            "ma20_gap": gap, "pullback": gap is not None and LS_PULL_MIN <= gap <= LS_PULL_MAX}


def _signal_sort(key, M, S):
    """선행지표 프리셋 정렬 → order_by 인자들 | None."""
    from sqlalchemy import case, func
    if key == "beat":
        return [S.earn_beat_streak.is_(None), S.earn_beat_streak.desc(), S.earn_avg_surprise.is_(None), S.earn_avg_surprise.desc()]
    if key == "flow":
        tot = func.coalesce(S.flow_foreign_5d, 0) + func.coalesce(S.flow_inst_5d, 0)
        return [tot.desc()]
    if key == "squeeze":
        # 단위가 다른 미국(유동주식 대비 %)·한국(상장주식 대비 잔고 %)을 각 기준선의 배수로 맞춰 한 줄로 정렬
        mult = case((M.market == "US", func.coalesce(S.short_pct, 0) / SQ_US_PCT), else_=func.coalesce(S.short_bal_pct, 0) / SQ_KR_COVER)
        return [mult.desc()]
    return None


def row_dict(r, ai=None, sig=None):
    d = {k: getattr(r, k) for k in ("ticker", "name", "market", "sector", "sector_name", "price", "change_pct", "market_cap",
                                     "per", "forward_per", "pbr", "dividend_yield", "rsi14", "bb_pos", "volume_ratio",
                                     "ma_aligned", "trend_score", "fundamental_score", "upside_pct")}
    dch, dcl, dcc = getattr(r, "dc55_high", None), getattr(r, "dc20_low", None), getattr(r, "dc_close", None)
    if dch and dcc:                                  # 📈 55일 돌파 근거 배지 (마지막 장 마감 종가 기준)
        brk = dcc >= dch and (r.volume_ratio or 0) >= TL_VOL_MIN
        d["dc"] = {"state": "breakout" if brk else ("near" if dcc < dch and dcc >= dch * (1 - TL_NEAR_PCT / 100) else "other"),
                   "high55": dch, "low20": dcl, "close": dcc, "dist_high55_pct": round((dcc / dch - 1) * 100, 2),
                   "dist_low20_pct": round((dcl / dcc - 1) * 100, 2) if dcl else None}
    if ai:
        d["ai_strategies"] = sorted(set(ai))
    if sig is not None and D.get("signals"):
        d["signals"] = D["signals"].sig_dict(sig)
    return d


def coverage(market="ALL"):
    """기준 시각과 채워진 정도 (빈 상태·집계 중 안내용)."""
    M = D["Model"]
    q = M.query
    if market in ("KR", "US"):
        q = q.filter(M.market == market)
    total = q.count()

    def latest(col):
        r = q.with_entities(col).filter(col.isnot(None)).order_by(col.desc()).first()
        return r[0].isoformat() + "Z" if r else None
    return {"universe": total,
            "with_price": q.filter(M.price.isnot(None)).count(),
            "with_tech": q.filter(M.tech_updated_at.isnot(None)).count(),
            "with_fund": q.filter(M.fund_updated_at.isnot(None)).count(),
            "with_dc": q.filter(M.price.isnot(None), M.dc55_high.isnot(None)).count(),     # 📈 55일 돌파 지표
            "with_ma60": q.filter(M.price.isnot(None), M.ma60.isnot(None)).count(),        # 🧭 주도 섹터 지표
            "price_updated_at": latest(M.price_updated_at), "tech_updated_at": latest(M.tech_updated_at),
            "fund_updated_at": latest(M.fund_updated_at),
            "warming": _state["warming_tech"]}


def sectors():
    names = _sector_names()
    return {m: [{"key": k, "name": n} for k, n in names[m].items()] for m in ("KR", "US")}


# ── 비교 ───────────────────────────────────────────────────────────────────────
def _history(tickers):
    """1년 일봉 (10분 메모리 캐시, 없는 종목만 한 번에 받음)."""
    now = time.time()
    with _HIST_LOCK:
        have = {t: v[1] for t, v in _HIST.items() if t in tickers and now - v[0] < _HIST_TTL}
    need = [t for t in tickers if t not in have]
    if need:
        got = D["download_daily"](need, period="1y", chunk=len(need), pause=0, min_rows=20)
        with _HIST_LOCK:
            for t, df in got.items():
                _HIST[t] = (now, df)
                have[t] = df
            for k in sorted(_HIST, key=lambda k: _HIST[k][0])[:max(0, len(_HIST) - _HIST_MAX)]:
                _HIST.pop(k, None)
    return have


def compare(tickers):
    """최대 3종목 비교 데이터. 스냅샷 재사용 + 1년 일봉 한 번 + (없을 때만) 펀더멘탈 1회."""
    M = D["Model"]
    tickers = [t for t in dict.fromkeys(t.strip().upper() for t in tickers if t.strip())][:3]
    hist = _history(tickers)
    stale = []
    for t in tickers:
        r = M.query.filter_by(ticker=t).first()
        if r is None or r.fund_updated_at is None or r.fund_updated_at < datetime.utcnow() - FUND_MAX_AGE:
            stale.append(t)
    for t in stale:                                    # 스냅샷에 없으면 행 만들고 펀더멘탈 1회
        if not M.query.filter_by(ticker=t).first():
            u = D["universe"]()
            info = u.get(market_of(t), {}).get(t, {})
            D["db"].session.add(M(ticker=t, market=market_of(t), name=info.get("name") or D["name_of"](t) or t,
                                  sector=info.get("sector"), sector_name=_sector_names()[market_of(t)].get(info.get("sector"))))
            D["db"].session.commit()
    if stale:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=3) as ex:
            list(ex.map(lambda t: _safe_refresh(t), stale))
        D["db"].session.expire_all()
    out = []
    for t in tickers:
        r = M.query.filter_by(ticker=t).first()
        df = hist.get(t)
        item = row_dict(r) if r else {"ticker": t, "name": t, "market": market_of(t)}
        item.update({k: getattr(r, k) for k in ("quality_score", "value_score", "growth_score", "momentum_score",
                                                "target_price", "high52", "low52")} if r else {})
        if df is not None and len(df) >= 20:
            x = D["compute_features"](df) if len(df) >= 70 else None
            close = float(df["Close"].iloc[-1])
            prev = float(df["Close"].iloc[-2])
            if r is None or r.price is None:
                item["price"], item["change_pct"] = close, round((close / prev - 1) * 100, 2)
            if x:
                tf = tech_fields(x, df)
                item.update({k: v for k, v in tf.items() if k not in ("high52", "low52") or not item.get(k)})
                item["ma"] = {"ma5": x.get("ma5"), "ma20": x.get("ma20"), "ma60": x.get("ma60")}
            hi = item.get("high52") or _f(df["High"].max())
            lo = item.get("low52") or _f(df["Low"].min())
            px = item.get("price") or close
            item["pos52"] = round((px - lo) / (hi - lo) * 100, 1) if (hi and lo and hi > lo) else None
            s = df["Close"]
            series = {}
            for label, n in (("3M", 63), ("6M", 126), ("1Y", len(s))):
                part = s.iloc[-min(n, len(s)):]
                base = float(part.iloc[0])
                series[label] = [{"date": idx.strftime("%Y-%m-%d"), "value": round((float(v) / base - 1) * 100, 2)}
                                 for idx, v in part.items()] if base else []
            item["returns"] = {k: (v[-1]["value"] if v else None) for k, v in series.items()}
            item["series"] = series
        else:
            item["series"], item["returns"] = {}, {}
        out.append(item)
    return {"items": out, "tickers": tickers}


def _safe_refresh(t):
    try:
        with D["app"].app_context():
            return refresh_fundamentals(t)
    except Exception as e:
        log(f"{t} 비교용 펀더멘탈 실패: {e}")
