"""메인 대시보드 섹터맵 — 전체 유니버스 시총가중 집계 + 상승/하락 분포 + 백그라운드 스냅샷.

- 대상: data/sector_universe.json (data/stock_db.json 의 한국 ~350 / 미국 ~537 종목 + 섹터 분류 + 미국 발행주식수)
- 시세
  · 한국: 네이버 모바일 '시가총액순' 목록 API (100종목씩, 현재가·등락률·시가총액 한 번에)
  · 미국: yfinance 일봉 묶음 다운로드(40개씩) → 현재가·전일 대비, 시총 = 현재가 × 발행주식수
- 저장: 종목당 6개 필드(ticker, name, sector, market_cap, price, change_pct)와 섹터 집계만
  ai_cache 테이블의 `sectormap:{KR|US}` 한 줄 + 메모리. API 는 이 스냅샷만 즉시 돌려준다.
- 갱신(백그라운드 스레드, 시장 현지 시각)
  · 장중 15분마다 매시 7·22·37·52분 (봇 장중 체크는 매 5분 정각 → 겹치지 않음, 봇 작업 중이면 잠깐 미룸)
  · 장 마감 후 확정 1회 (한국 15:40, 미국 16:20)
  · 주말 · 휴장일(받은 데이터 날짜가 오늘이 아님) 은 그날 더 조회하지 않음
  · 서버 시작 때 스냅샷이 없으면 한 번 미리 만든다

app.py 와 순환 import 를 피하려고 필요한 것은 init(deps) 로 받는다.
"""
from __future__ import annotations

import gc
import json
import math
import os
import threading
import time
from datetime import date, datetime, timedelta

import market.market_hours as market_hours
from market.market_regime import weighted_avg      # 대섹터 집계 공용 가중(한 종목 20% 상한 · 5종목↓ 동일 가중) — 20일 집계와 같은 식
import market.us_names as us_names

D = {}
_MEM = {}                      # market → payload
_REFRESH_LOCK = threading.Lock()
_UNIV = None
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # 프로젝트 루트
H = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"}

SESSION = {"KR": ((9, 0), (15, 30)), "US": ((9, 30), (16, 0))}
FINAL_AT = {"KR": (15, 40), "US": (16, 20)}


def _final_at(market, w):
    """장 마감 스냅샷 시각: 평소 FINAL_AT, 마감이 다른 날(미국 조기폐장 13:00 · 한국 수능일 16:30)은 그 마감 + 같은 간격."""
    if w[1] == SESSION[market][1]:
        return FINAL_AT[market]
    gap = (FINAL_AT[market][0] * 60 + FINAL_AT[market][1]) - (SESSION[market][1][0] * 60 + SESSION[market][1][1])
    t = w[1][0] * 60 + w[1][1] + gap
    return (t // 60, t % 60)
SLOT_MIN, SLOT_OFFSET = 15, 7  # 장중 15분 간격, 매 슬롯 7분째
FINAL_RETRY_MIN, FINAL_MAX_TRIES = 15, 6   # 마감 갱신이 아직 그날 종가가 아니면 15분 뒤 다시 (최대 6회)


def init(deps):
    D.update(deps)


def log(msg):
    try:
        D["app"].logger.info(f"[SECTORMAP] {msg}")
    except Exception:
        print(f"[SECTORMAP] {msg}", flush=True)


def warn(msg):
    try:
        D["app"].logger.warning(f"[SECTORMAP] {msg}")
    except Exception:
        print(f"[SECTORMAP] 경고: {msg}", flush=True)


def _tz(market):
    from zoneinfo import ZoneInfo
    return ZoneInfo("Asia/Seoul" if market == "KR" else "America/New_York")


def _today(market):
    """그 시장 현지 오늘 날짜 (테스트에서 고정할 수 있게 함수로 분리)."""
    return datetime.now(_tz(market)).date()


def _to_date(v):
    """datetime · date · 'YYYY-MM-DD…' 문자열 → date. 그 외 · 실패면 None (market_hours 는 문자열을 받지 못한다)."""
    try:
        if isinstance(v, datetime):          # datetime 은 date 의 하위 클래스라 먼저 본다 (pandas Timestamp 포함)
            return v.date() if v == v else None      # NaT 는 자기 자신과도 다르다
        if isinstance(v, date):
            return v
        if isinstance(v, str) and len(v) >= 10:
            return date.fromisoformat(v[:10])
    except (TypeError, ValueError):
        pass
    return None


def universe():
    global _UNIV
    if _UNIV is None:
        with open(os.path.join(HERE, "data", "sector_universe.json"), encoding="utf-8") as f:
            _UNIV = json.load(f)
        names = {s["symbol"]: s.get("name") for s in json.load(open(os.path.join(HERE, "data", "stock_db.json"), encoding="utf-8"))}
        for m in ("KR", "US"):
            for t, v in _UNIV[m].items():
                v["name"] = names.get(t) or v.get("name") or t   # stock_db 에 없는 테마 대표주(sa-v204)는 sector_universe name
                if m == "US":                                    # 'NVIDIA (엔비디아)' — data/us_name_ko.json (sa-v207)
                    v["name"] = us_names.format_display_name(t, v["name"])
    return _UNIV


def _num(s):
    """'1,234' → 1234.0, 'N/A'·빈 값·NaN·무한대 → None"""
    try:
        v = float(str(s).replace(",", ""))
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


# ── 전일 종가 앵커 ───────────────────────────────────────────────────────────────
# 하루치 확정 종가를 ai_cache `sectormap:prev_close:{시장}` 한 줄에 둔다: {"date", "prices": {ticker: 종가}, "saved_at"}.
# Yahoo 일봉에서 직전 거래일 봉이 통째로 비면(2026-12-22 사례) 그저께 종가 대비 2일 누적 등락률이 되므로, 그때 이 값을 전일 종가로 쓴다.
# 수동 복구: 잘못된 앵커가 저장되면 ai_cache 의 `sectormap:prev_close:US` 행을 지우고 서버를 재시작한다 (메모리 _PREV_ANCHOR 도 비워짐).
_PREV_ANCHOR = {}              # market → 앵커 payload
_SPLIT_WARNED = set()          # (오늘 날짜, ticker) — 앵커와 토스 전일 종가 괴리 경고는 종목당 하루 1회
_US_GAP = {"excluded": 0}      # 이번 fetch_us 가 전일 종가를 알 수 없어 뺀 종목 수 (refresh 가 과반 제외를 판정)


def _prev_key(market):
    return f"sectormap:prev_close:{market}"


def _get_prev_anchor_raw(market):
    """저장된 앵커 payload (메모리 → DB). 없으면 None."""
    if _PREV_ANCHOR.get(market):
        return _PREV_ANCHOR[market]
    try:
        with D["app"].app_context():
            hit = D["ai_cache"].get(_prev_key(market), use_mem=False)
    except Exception:
        hit = None
    if hit and hit[0]:
        _PREV_ANCHOR[market] = hit[0]
        return hit[0]
    return None


def _save_prev_close_anchor(market, anchor_date, entries, allow_same_date=False):
    """anchor_date 의 확정 종가를 저장. entries = (ticker, price, row_date) 시퀀스 — 날짜가 anchor_date 인 종목만 담는다
    (정산 지연 · 거래정지 종목의 더 오래된 종가가 섞이지 않게). 저장된 앵커보다 과거 날짜는 거부, 같은 날짜는 allow_same_date 일 때만.
    → 저장했으면 True."""
    d = _to_date(anchor_date)
    if d is None:
        return False
    d_str, prices = str(d), {}
    for t, price, row_date in entries:
        px = _num(price)
        if px and px > 0 and _to_date(row_date) == d:
            prices[t] = round(px, 4)
    if not prices:
        return False
    cur_date = (_get_prev_anchor_raw(market) or {}).get("date")
    if cur_date and (d_str < cur_date or (d_str == cur_date and not allow_same_date)):
        return False
    payload = {"date": d_str, "prices": prices, "saved_at": datetime.utcnow().isoformat() + "Z"}
    _PREV_ANCHOR[market] = payload
    try:
        with D["app"].app_context():
            D["ai_cache"].put(_prev_key(market), None, "sectormap_prev", payload, None, None, use_mem=False)
        log(f"{market} 전일 종가 앵커 저장 date={d_str} {len(prices)}종목")
    except Exception as e:
        warn(f"{market} 전일 종가 앵커 DB 저장 실패: {e}")
    total = len(universe().get(market) or {})
    if len(prices) < total * 0.5:
        warn(f"{market} 앵커 date={d_str} 종목이 절반 미만 ({len(prices)}/{total}) → 정산 지연 가능")
    return True


def _load_prev_close_anchor(market, target_date):
    """target_date 의 직전 거래일 종가 {ticker: 종가}. 앵커 날짜가 그 직전 거래일과 다르면 {} (오래된 앵커 사용 금지)."""
    d = _to_date(target_date)
    if d is None:
        return {}
    raw = _get_prev_anchor_raw(market) or {}
    if raw.get("date") != str(market_hours.prev_trading_day(market, d)):
        return {}
    return raw.get("prices") or {}


def _promote_old_close(market, old, data_date):
    """날짜가 바뀌는 순간, 저장돼 있던 '마감' 스냅샷의 종가를 앵커로 올린다 (장중 스냅샷은 종가가 아니므로 제외)."""
    if not old or old.get("reason") != "close" or not is_regression(data_date, old.get("data_date")):
        return False
    return _save_prev_close_anchor(market, old["data_date"],
                                   [(m.get("ticker"), m.get("price"), m.get("date"))
                                    for g in old.get("groups") or [] for m in g.get("members") or []])


def _session_done(market, day):
    """day 의 마감 갱신 시각이 지났으면 True. 장중에 서버가 다시 떠서 도는 'close' 복구 갱신은 진행 중 가격이라 앵커로 쓰지 않는다."""
    d, last = _to_date(day), last_closed_day(market, datetime.now(_tz(market)))
    return bool(d and last and d <= last)


# ── 시세 받기 ──────────────────────────────────────────────────────────────────
def fetch_kr():
    """→ (rows, 데이터 날짜). 네이버 시총순 목록에서 우리 종목을 찾을 때까지 페이지를 넘긴다(시장당 최대 10쪽)."""
    import requests
    univ = universe()["KR"]
    want = {t.split(".")[0]: t for t in univ}
    found, dates = {}, {}
    for cat in ("KOSPI", "KOSDAQ"):
        need = {c for c, t in want.items() if t.endswith(".KS" if cat == "KOSPI" else ".KQ")}
        for page in range(1, 11):
            if need <= set(found):
                break
            r = requests.get(f"https://m.stock.naver.com/api/stocks/marketValue/{cat}?page={page}&pageSize=100",
                             headers=H, timeout=10)
            r.raise_for_status()
            stocks = r.json().get("stocks") or []
            for s in stocks:
                code = s.get("itemCode")
                if code in want:
                    found[code] = s
                    d = (s.get("localTradedAt") or "")[:10]
                    if d:
                        dates[d] = dates.get(d, 0) + 1
            if len(stocks) < 100:
                break
            time.sleep(0.2)
    rows = []
    for code, t in want.items():
        s = found.get(code)
        if not s:
            continue
        price, chg, mv = _num(s.get("closePrice")), _num(s.get("fluctuationsRatio")), _num(s.get("marketValue"))
        if price is None or chg is None:
            continue
        rows.append({"ticker": t, "name": univ[t]["name"], "sector": univ[t]["sector"],
                     "market_cap": mv * 1e8 if mv else None,          # 네이버 시총 단위: 억원
                     "price": price, "change_pct": round(chg, 2),
                     # KRX 공식 전일 종가 (종가 − 전일 대비). 토스 경량 갱신 때 등락률 기준으로 쓴다
                     "prev_close": (price - _num(s.get("compareToPreviousClosePrice"))) if _num(s.get("compareToPreviousClosePrice")) is not None else None,
                     "volume": _num(s.get("accumulatedTradingVolume")),
                     "date": (s.get("localTradedAt") or "")[:10] or None})          # 시세 날짜 (장중 돌파 판정용)
    data_date = max(dates, key=dates.get) if dates else None
    return rows, data_date


def us_last_bar(frame, pd=None):
    """티커 하나의 일봉 → (cur, prev, date, volume) | None. 날짜 확정은 Close 만으로 —
    Yahoo 정산 직후 마지막 봉 Volume 이 잠시 NaN 이어도 최신 종가 봉이 빠지지 않게(Volume 은 그 날짜 값, 없으면 None)."""
    if frame is None or "Close" not in frame:
        return None
    close = frame["Close"].dropna()
    if len(close) < 2:
        return None
    cur, prev = _num(close.iloc[-1]), _num(close.iloc[-2])
    if not cur or not prev:
        return None
    vol = None
    if "Volume" in frame:
        try:
            v = frame["Volume"].get(close.index[-1])
            vol = _num(v) if v is not None and v == v else None      # NaN → None
        except Exception:
            vol = None
    return cur, prev, str(close.index[-1].date()), vol


def us_last_bar_checked(frame):
    """us_last_bar + 직전 거래일 봉이 빠졌는지 검사 → (cur, prev, cur_date, prev_date, prev_gap, volume) | None.
    prev_gap=True 면 prev 는 전일 종가가 아니다: ① 마지막 유효 봉 바로 앞 행의 Close 가 NaN ② prev_date 가 cur_date 의 직전 거래일이 아님(행 자체가 빠짐)."""
    if frame is None or "Close" not in frame:
        return None
    raw = frame["Close"]
    pos = [i for i, ok in enumerate(raw.notna()) if ok]
    if len(pos) < 2:
        return None
    cur, prev = _num(raw.iloc[pos[-1]]), _num(raw.iloc[pos[-2]])
    cur_d, prev_d = _to_date(raw.index[pos[-1]]), _to_date(raw.index[pos[-2]])
    if not cur or not prev or not cur_d or not prev_d:
        return None
    prev_gap = pos[-2] != pos[-1] - 1 or prev_d != market_hours.prev_trading_day("US", cur_d)
    vol = _num(frame["Volume"].iloc[pos[-1]]) if "Volume" in frame else None      # NaN → None
    return cur, prev, str(cur_d), str(prev_d), prev_gap, vol


def fetch_us(chunk=40, pause=1.0):
    """→ (rows, 데이터 날짜). 7일 일봉 묶음 다운로드(연휴 · 주말 여유): 마지막 봉 = 오늘(장중이면 진행 중 값), 그 전 봉 = 전일 종가.
    직전 거래일 봉이 빠진 종목(prev_gap)은 Yahoo 의 그 전 봉을 쓰지 않고 앵커 → 토스 정규장 전일 종가로 바꾸고, 둘 다 없으면 뺀다."""
    import pandas as pd
    import yfinance as yf
    univ = universe()["US"]
    tickers = list(univ)
    # 1단계: 전 종목의 마지막 두 봉을 모아 데이터 날짜(다수결)를 정한다
    bars, dates = [], {}
    for i in range(0, len(tickers), chunk):
        part = tickers[i:i + chunk]
        try:
            raw = yf.download(part, period="7d", interval="1d", group_by="ticker", auto_adjust=False,
                              threads=True, progress=False)
        except Exception as e:
            log(f"US 다운로드 실패 {part[0]}…: {e}")
            continue
        for t in part:
            try:
                bar = us_last_bar_checked(raw[t] if isinstance(raw.columns, pd.MultiIndex) else raw)
            except Exception:
                continue
            if bar:
                bars.append((t, bar))
                dates[bar[2]] = dates.get(bar[2], 0) + 1
        del raw
        time.sleep(pause)
    data_date = max(dates, key=dates.get) if dates else None

    # 2단계: 종목별 전일 종가 확정
    anchor_cache, prevs, need_toss = {}, {}, []           # anchor_cache: 마지막 봉 날짜 → 그 직전 거래일 종가 (날짜당 1번만 조회)
    for t, (_cur, prev, cur_date, _pd, prev_gap, _vol) in bars:
        if not prev_gap:
            prevs[t] = prev
            continue
        if cur_date not in anchor_cache:
            anchor_cache[cur_date] = _load_prev_close_anchor("US", cur_date)
        px = _num(anchor_cache[cur_date].get(t))
        if px and px > 0:
            prevs[t] = px
        else:
            need_toss.append(t)
    from_toss = 0
    if need_toss and _toss_enabled():
        try:
            import services.toss_api as toss_api
            got = toss_api.get_prices_cached(need_toss) or {}
        except Exception as e:
            log(f"US 결측 보완용 토스 시세 실패: {e}")
            got = {}
        for t in need_toss:
            px = _toss_regular_prev(got.get(t))
            if px:
                prevs[t] = px
                from_toss += 1
    rows = []
    for t, (cur, _prev, cur_date, _pd, _gap, vol) in bars:
        prev = prevs.get(t)
        if not prev:
            continue
        sh = univ[t].get("shares")
        rows.append({"ticker": t, "name": univ[t]["name"], "sector": univ[t]["sector"],
                     "market_cap": cur * sh if sh else None,
                     "price": round(cur, 2), "change_pct": round((cur / prev - 1) * 100, 2),
                     "prev_close": round(prev, 4), "volume": vol, "date": cur_date})
    _US_GAP["excluded"] = len(need_toss) - from_toss
    gaps = sum(1 for _t, b in bars if b[4])
    if gaps:
        log(f"US Yahoo 직전 거래일 봉 결측 {gaps}종목 → 앵커 {gaps - len(need_toss)} · 토스 {from_toss} · 제외 {len(need_toss) - from_toss}"
            f" (covered={len(rows)}, anchor_cnt={sum(len(v) for v in anchor_cache.values())})")

    # 정상으로 받은 날은 그 전일 종가를 앵커로 심어 둔다 (이미 같은 날짜 · 더 최신 앵커가 있으면 그대로)
    today = _today("US")
    if data_date == str(today):
        expected_prev = str(market_hours.prev_trading_day("US", today))
        seed = [(t, b[1], b[3]) for t, b in bars if not b[4] and b[3] == expected_prev]
        if seed and len(seed) >= len(tickers) * 0.5:
            _save_prev_close_anchor("US", expected_prev, seed)
    return rows, data_date


# ── 토스 실시간 경량 갱신 ─────────────────────────────────────────────────────────
# 전체 받기(네이버 시총순 목록 / Yahoo 5일 일봉 묶음)는 무겁고(미국 540종목 다운로드) 시세가 늦다.
# 그날 처음(또는 1시간마다) 한 번 전체로 받아 전일 종가·시총·거래량 기준을 잡아 두고,
# 그 사이 15분 슬롯은 토스 실시간 시세(200종목씩 묶음, 공용 20초 캐시)만 받아 현재가·등락률·시총을 다시 계산한다.
_BASE = {}                  # market → {"date": 시세 날짜, "rows": {ticker: row}, "full_at": epoch}
FULL_EVERY = 3600           # 이 간격마다는 전체로 받아 거래량·기준을 새로 고침


def _toss_enabled():
    try:
        import services.toss_api as toss_api
        return toss_api.is_enabled()
    except Exception:
        return False


def _toss_regular_prev(info):
    """토스 응답이 정규장 시세일 때만 그 전일 종가 (장외 · 세션 모름 · 값 없음이면 None — 장외 응답은 기준일이 다를 수 있다)."""
    if not info or info.get("session") != "regular":
        return None
    px = _num(info.get("prev_close"))
    return px if px and px > 0 else None


def _warn_anchor_gap(today, ticker, anchor_px, toss_px):
    """앵커와 토스 전일 종가가 5% 넘게 다르면(액면분할 등) 종목당 하루 1회 경고만 남긴다. 앵커는 고치지 않는다."""
    if not toss_px or abs(anchor_px / toss_px - 1) <= 0.05 or (today, ticker) in _SPLIT_WARNED:
        return
    for k in [k for k in _SPLIT_WARNED if k[0] != today]:
        _SPLIT_WARNED.discard(k)
    _SPLIT_WARNED.add((today, ticker))
    warn(f"{ticker} 전일 종가 괴리: 앵커 {anchor_px} vs 토스 {toss_px} (분할 · 권리락 확인 필요)")


def fetch_toss(market):
    """→ (rows, 데이터 날짜) | None. 오늘 기준(_BASE)이 없거나 토스가 절반 이상 실패하면 None → 전체 받기.
    전일 종가: ① 기준 행이 오늘 봉이면 그 prev_close — fetch_us 가 결측을 이미 걸렀고 액면분할이 반영된 값
    ② 미국 앵커 — 분할 전 종가일 수 있어 ① 다음 ③ 오늘 봉인데 prev_close 가 없으면 역산 ④ 직전 거래일 봉이면 그 가격
    ⑤ 토스 정규장 전일 종가 ⑥ 모두 없으면 기준 행 그대로."""
    import services.toss_api as toss_api
    base = _BASE.get(market)
    today_d = _today(market)
    today = str(today_d)
    if not base or base["date"] != today:
        return None
    tickers = list(base["rows"])
    got = toss_api.get_prices_cached(tickers)
    if len(got) < len(tickers) * 0.5:
        log(f"{market} 토스 시세 {len(got)}/{len(tickers)} → 전체 받기로")
        return None
    expected_prev = str(market_hours.prev_trading_day(market, today_d))
    anchor = _load_prev_close_anchor(market, today_d) if market == "US" else {}
    rows = []
    for t, b in base["rows"].items():
        info = got.get(t)
        r = dict(b)
        prev = None
        if info and info.get("price") and b.get("price"):
            toss_prev = _toss_regular_prev(info)
            anchor_px = anchor.get(t) or 0
            if anchor_px > 0:
                _warn_anchor_gap(today, t, anchor_px, toss_prev)
            if b.get("date") == today and b.get("prev_close"):
                prev = b["prev_close"]
            elif anchor_px > 0:
                prev = anchor_px
            elif b.get("date") == today:
                if b.get("change_pct") is not None:
                    prev = b["price"] / (1 + b["change_pct"] / 100)
            elif b.get("date") == expected_prev:
                prev = b["price"]            # 어제 봉 → 그 가격이 곧 전일 종가 (b["prev_close"] 는 그저께 종가라 쓰지 않음)
            prev = prev or toss_prev
        if prev:
            p = float(info["price"])
            r["price"] = round(p, 2) if market == "US" else p
            r["change_pct"] = round((p / prev - 1) * 100, 2)
            r["prev_close"] = round(prev, 4)
            if b.get("market_cap"):
                r["market_cap"] = b["market_cap"] * p / b["price"]
            r["date"] = today
        rows.append(r)
    return rows, today


# ── 집계 ───────────────────────────────────────────────────────────────────────
def aggregate(rows, sector_defs):
    """섹터별 시총가중 등락률(한 종목 비중 20% 상한, 넘친 몫은 나머지에 시총 비례 재분배)·총시총·상승/하락/보합 수.
    시총 없는 종목은 가중치에서만 빠지고 분포에는 들어간다. 유효 시총 종목 5개↓ · 총 시총 0 이면 전 종목 단순 평균('simple')."""
    by = {}
    for r in rows:
        by.setdefault(r["sector"], []).append(r)
    total_cap = sum(r["market_cap"] or 0 for r in rows) or 0
    groups = []
    for key, name in sector_defs:
        mem = by.get(key) or []
        if not mem:
            continue
        capped = [r for r in mem if r["market_cap"] and r["market_cap"] > 0]
        cap = sum(r["market_cap"] for r in capped)
        chg = weighted_avg([r["change_pct"] for r in mem], [r["market_cap"] for r in mem])
        basis = "cap_weighted" if len(capped) >= 6 and cap > 0 else "simple"
        adv = sum(1 for r in mem if r["change_pct"] > 0)
        dec = sum(1 for r in mem if r["change_pct"] < 0)
        mem.sort(key=lambda r: -(r["market_cap"] or 0))
        groups.append({
            "key": key, "name": name, "market_cap": round(cap), "cap_share": round(cap / total_cap * 100, 2) if total_cap else 0,
            "change_pct": round(chg, 2), "basis": basis,
            "total_count": len(mem), "advancing_count": adv, "declining_count": dec,
            "unchanged_count": len(mem) - adv - dec, "no_cap_count": len(mem) - len(capped),
            "members": mem,
        })
    groups.sort(key=lambda g: -g["market_cap"])
    return groups


# ── 스냅샷 ─────────────────────────────────────────────────────────────────────
def _key(market):
    return f"sectormap:{market}"


def get(market):
    """최신 스냅샷 (메모리 → DB). 없으면 None."""
    if market in _MEM:
        return _MEM[market]
    try:
        with D["app"].app_context():          # 백그라운드 스레드에서도 부를 수 있게
            hit = D["ai_cache"].get(_key(market), use_mem=False)
    except Exception:
        hit = None
    if hit and hit[0]:
        _MEM[market] = hit[0]
        return hit[0]
    return None


def refresh(market, reason="manual"):
    """시세를 받아 집계하고 스냅샷 저장. → payload | None (실패 시 이전 스냅샷 유지)"""
    if not _REFRESH_LOCK.acquire(blocking=False):
        return None
    t0 = time.time()
    try:
        _US_GAP["excluded"] = 0
        got, via = None, "full"
        base = _BASE.get(market)
        if reason == "intraday" and _toss_enabled() and base and time.time() - base["full_at"] < FULL_EVERY:
            got = fetch_toss(market)
            via = "toss" if got else "full"
        if got:
            rows, data_date = got
        else:
            rows, data_date = fetch_kr() if market == "KR" else fetch_us()
        old = get(market)
        _promote_old_close(market, old, data_date)      # rows 가 비어도(결측 종목 전부 제외) 먼저 → 다음 슬롯부터 앵커로 복구
        if not rows:
            log(f"{market} 시세 없음 ({reason}) → 이전 스냅샷 유지")
            return None
        if _US_GAP["excluded"] > len(rows):             # 몇 종목만 남은 섹터맵 · 시장 폭 · 앵커가 저장되지 않게
            warn(f"{market} 전일 종가를 알 수 없는 종목이 과반 (제외 {_US_GAP['excluded']} · 남음 {len(rows)}, {reason}) → 이전 스냅샷 유지")
            return None
        if is_regression((old or {}).get("data_date"), data_date):
            log(f"{market} 받은 시세 날짜 {data_date} < 저장된 {old.get('data_date')} ({reason}) → 이전 스냅샷 유지")
            return None
        if not got:
            _BASE[market] = {"date": data_date, "rows": {r["ticker"]: r for r in rows}, "full_at": time.time()}
        if reason == "close" and via == "full" and _session_done(market, data_date):
            _save_prev_close_anchor(market, data_date, [(r["ticker"], r["price"], r.get("date")) for r in rows],
                                    allow_same_date=True)
        univ = universe()
        groups = aggregate(rows, univ["sectors"][market])
        payload = {
            "market": market, "updated_at": datetime.utcnow().isoformat() + "Z", "data_date": data_date,
            "reason": reason, "universe_count": len(univ[market]), "covered_count": len(rows),
            "advancing_count": sum(g["advancing_count"] for g in groups),
            "declining_count": sum(g["declining_count"] for g in groups),
            "unchanged_count": sum(g["unchanged_count"] for g in groups),
            "basis": "시가총액 가중 평균 등락률", "groups": groups,
            "source": ("토스증권 실시간 (전일 종가·거래량은 " + ("네이버 증권" if market == "KR" else "Yahoo Finance") + ")") if via == "toss"
                      else ("네이버 증권" if market == "KR" else "Yahoo Finance (시총 = 현재가 × 발행주식수)"),
            "via": via,
        }
        _MEM[market] = payload
        if D.get("on_breadth"):
            try:
                D["on_breadth"](market, payload)    # 시장 폭 일별 스냅샷 UPSERT (추가 외부 호출 없음)
            except Exception as e:
                log(f"{market} 시장 폭 저장 실패: {e}")
        if D.get("on_rows"):
            try:
                D["on_rows"](market, rows)          # 스크리너 스냅샷의 가격·등락률·시총 갱신
            except Exception as e:
                log(f"{market} 스크리너 반영 실패: {e}")
        try:
            with D["app"].app_context():
                D["ai_cache"].put(_key(market), None, "sectormap", payload, None, None, use_mem=False)
        except Exception as e:
            log(f"{market} DB 저장 실패: {e}")
        log(f"{market} 갱신({reason}, {via}) {len(rows)}/{len(univ[market])}종목 data_date={data_date} {time.time() - t0:.1f}s")
        return payload
    except Exception as e:
        log(f"{market} 갱신 실패({reason}): {e}")
        return None
    finally:
        _REFRESH_LOCK.release()
        gc.collect()


def is_regression(old_date, new_date):
    """새 시세 날짜가 저장된 스냅샷보다 과거면 True (덮어쓰지 않음). 날짜를 모르면 False."""
    return bool(old_date and new_date and str(new_date) < str(old_date))


def last_closed_day(market, now):
    """now 기준 이미 마감 갱신 시각이 지난 가장 최근 거래일 (오늘 포함). 10일 안에 없으면 None."""
    d = now.date()
    w = market_hours.session_window(market, d)
    if w and (now.hour, now.minute) >= _final_at(market, w):
        return d
    for _ in range(10):
        d -= timedelta(days=1)
        if market_hours.session_window(market, d):
            return d
    return None


def stale_close(market, now):
    """저장된 스냅샷이 이미 마감된 직전 거래일보다 과거면 True (시작 직후 마감 종가로 1회 복구)."""
    snap = get(market)
    day = last_closed_day(market, now)
    return bool(snap and snap.get("data_date") and day and snap["data_date"] < str(day))


def warmup_async(markets=("KR", "US")):
    """스냅샷이 없는 시장만 백그라운드로 한 번 만든다."""
    todo = [m for m in markets if get(m) is None]
    if not todo:
        return False

    def _run():
        for m in todo:
            if get(m) is None:
                refresh(m, "warmup")
    threading.Thread(target=_run, daemon=True, name="sectormap-warmup").start()
    return True


# ── 스케줄러 ──────────────────────────────────────────────────────────────────
# holiday: 장중 조회가 그날 데이터가 아니면 그날 장중 슬롯만 멈춤 (마감 갱신은 따로 재시도)
# final: 그날 마감 갱신 완료(또는 재시도 소진) · final_day/final_attempts/final_retry_at: 마감 재시도 상태
_state = {m: {"slot": None, "holiday": None, "final": None, "final_day": None, "final_attempts": 0, "final_retry_at": None}
          for m in ("KR", "US")}


def _busy():
    lock = D.get("bot_lock")
    return bool(lock and lock.locked())


def _tick(market, now):
    st = _state[market]
    today = now.date()
    if now.weekday() >= 5:
        return None
    w = market_hours.session_window(market, today)
    if not w:                                 # 거래소 휴장일 (시세 조회 없이 바로)
        return None
    (oh, om), (ch, cm) = w
    hm = (now.hour, now.minute)
    if (oh, om) <= hm < (ch, cm) and now.minute % SLOT_MIN >= SLOT_OFFSET:
        if st["holiday"] == today:
            return None
        slot = (today, now.hour, now.minute // SLOT_MIN)
        if st["slot"] != slot:
            if _busy():
                return "deferred"            # 봇 작업 중 → 다음 확인(30초 뒤)에 다시
            st["slot"] = slot
            p = refresh(market, "intraday")
            if p and p.get("data_date") and p["data_date"] != str(today):
                st["holiday"] = today        # 오늘 데이터가 아님 → 오늘 장중 슬롯은 쉼 (마감 갱신은 그대로 시도)
                log(f"{market} {today} 장중 시세가 오늘 날짜가 아님 → 오늘 장중 조회 중단 (마감 갱신은 시도)")
            return "intraday"
    elif hm >= _final_at(market, w) and st["final"] != today:
        if st["final_day"] != today:
            st.update(final_day=today, final_attempts=0, final_retry_at=None)
        if st["final_retry_at"] and now < st["final_retry_at"]:
            return None
        if _busy():
            return "deferred"
        st["final_attempts"] += 1
        p = refresh(market, "close")
        if p and p.get("data_date") == str(today):
            st["final"] = today              # 그날 본장 종가 반영 → 확정
            return "close"
        if st["final_attempts"] >= FINAL_MAX_TRIES:
            st["final"] = today
            log(f"{market} {today} 마감 갱신 {FINAL_MAX_TRIES}회 모두 그날 종가가 아님 → 오늘은 중단")
            return "close"
        # 공식 휴장일은 session_window 가 이미 걸렀다 → Yahoo 정산 지연으로 보고 15분 뒤 다시
        st["final_retry_at"] = now + timedelta(minutes=FINAL_RETRY_MIN)
        log(f"{market} {today} 마감 갱신 {st['final_attempts']}회: data_date={(p or {}).get('data_date')} → {FINAL_RETRY_MIN}분 뒤 재시도")
        return "close_retry"
    return None


def _loop():
    time.sleep(20)
    warmup_async()
    for m in ("KR", "US"):                    # 저장된 스냅샷이 이미 마감된 직전 거래일보다 과거면 바로 마감 종가로 복구
        try:
            if stale_close(m, datetime.now(_tz(m))):
                log(f"{m} 저장된 섹터맵이 직전 마감일보다 과거 → 마감 종가로 다시 받음")
                refresh(m, "close")
        except Exception as e:
            log(f"{m} 시작 마감 복구 오류: {e}")
    while True:
        try:
            for m in ("KR", "US"):
                _tick(m, datetime.now(_tz(m)))
        except Exception as e:
            log(f"scheduler 오류: {e}")
        time.sleep(30)


_started = False


def start():
    global _started
    if _started or os.environ.get("SECTORMAP_SCHEDULER", "1") == "0":
        return
    _started = True
    threading.Thread(target=_loop, daemon=True, name="sectormap").start()
    log("scheduler 시작 (SECTORMAP_SCHEDULER=0 으로 끌 수 있음)")
