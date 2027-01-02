"""추세 셋업 2단 하이브리드 (장 마감 확정 + 장중 경량 갱신).

1단 (장 마감 확정, 무거운 계산은 하루 1번)
  · AI 봇 장 마감 배치(bot_engine.run_market: 한국 15:45, 미국 16:30 ET = 한국 06:30)가 이미 받은
    유니버스 전체 1년 일봉으로 trends_scanner.score_df 를 돌려 trend_setups 표에 저장 (추가 다운로드 없음).
  · 펀더멘탈 점수는 스크리너 스냅샷의 4팩터 점수(7일 순환 갱신)를 쓴다 → 종목별 재무 조회 없음.
  · 표가 비었거나 오래됐으면(배포 직후 등) 백그라운드에서 40종목씩 나눠 한 번 채운다.
2단 (장중 경량 갱신, 계산 없음)
  · 섹터맵 15분 갱신(sector_map.refresh → on_rows)의 현재가·등락률·거래량을 돌파 후보에만 덮어쓴다.
  · 전날 'BB 수축' 또는 '52주 고점 -3% 이내' 후보의 현재가가 돌파 기준가(pivot)를 넘으면 ⚡ 장중 돌파.
  · '현시점 갱신'(refresh_live) 은 돌파 후보 + 화면에 보이는 상위 셋업(합쳐 200종목 이하)을 토스 실시간 시세
    (200종목 1번 호출, 20초 공용 캐시)로 다시 받는다. 토스 미설정·실패 종목만 네이버(한국) / Yahoo(미국)로 채운다.
    등락률은 확정 종가(전일 종가) 대비로 계산하고 거래량은 기존 값을 둔다. 시장별 15초 쿨다운.
요청은 DB 조회만 한다. app.py 와 순환 import 를 피하려고 필요한 것은 init(deps) 로 받는다.
"""
from __future__ import annotations

import gc
import json
import os
import threading
import time
from bisect import bisect_left, bisect_right
from datetime import date, datetime, timedelta
from functools import lru_cache

import bots.bot_risk as bot_risk
import market.market_hours as market_hours

import services.toss_api as toss_api
import screening.trends_scanner as trends_scanner

D = {}
MIN_SCORE = 15            # (예전 기준 — 메타 '후보' 수 비교용) 목록에 올리던 최소 총점
VALID_SCORE = 60          # 유효 셋업: 선행지표 가산 후 최종 총점 60점 이상 + 최소 거래대금 + 종가 > MA60
PERFECT_MA20_MAX = 10.0   # 🔥 Perfect Setup 과열 컷: 20일선 이격도 +10% 미만만
EARLY_MIN, EARLY_MAX = 1.0, 6.0    # ⚡ 돌파 초입: 전일 종가 대비 +1% ~ +6% (초과는 과열 주의)
BONUS = {"leading": 5, "flow": 5, "beat": 4}                       # 선행지표 가산 (주도 테마 · 쌍끌이 · 3연속 어닝 Beat)
LEAD_SECTOR_BONUS = 2              # 주도 테마는 아니고 주도 섹터에만 속한 종목 (leading 과 겹쳐 받지 않으므로 MAX_BONUS 에 넣지 않는다)
MAX_BONUS = sum(BONUS.values())                                    # DB 1차 거르기: 확정 총점 ≥ 60 - 14 만 가산 계산
EARN_BEFORE, EARN_AFTER = 3, 1     # 실적 임박 경고: D-3 ~ D+1
CAUTION_DAYS = 14                  # 주의 공시: 최근 14일 유상증자 · 내부자 대량 매도
CAUTION_CATS = ("offering", "insider_sell")
MAX_BADGES = 4
LIST_LIMIT = 40           # 시장별 최대 표시 개수
REFRESH_MAX = 200         # '현시점 갱신' 대상 상한 (토스 1번 호출 = 200종목)
REFRESH_COOLDOWN = 15     # 초
DROP_LIMIT = 10            # 시장별로 목록 뒤에 붙여 보여 줄 장중 급락 종목 수 (경고 배지와 함께)
INTRADAY_DROP_PCT = -5.0  # 장중 실시간 등락률이 이 이하면 '⚠️ 장중 급락' → 정렬 맨 뒤 그룹 (어제 종가 기준 패턴이 흔들리는 중)
IN_TREND = ("uptrend", "turning_down")      # 진행 중 추세 (시작일 · 수익률 있음)
STATES = ("turning_up", "uptrend", "turning_down")
SORTS = ("score", "early", "return", "rs")
RS_COLS = ("rs_score", "rs_rank", "rs_pct", "high20")    # v2 공통 엔진 (sa-v189)
TREND_COLS = ("trend_state", "trend_since", "trend_days", "trend_entry_price", "trend_ret_pct", "trend_mfe_pct", "trend_note")
# 화면용 추세 (sa-v284): trend_state 와 달리 20일선이 깨져도 50일선 위면 이어진다. 추세 탭 · 장 마감 알림(sa-v285)용 — 봇은 읽지 않는다
VIEW_COLS = ("ma50", "view_state", "view_since", "view_entry_price", "view_mfe_pct", "view_broken_date")
VIEW_STATES = ("pre", "on", "broken")       # 돌파 전 · 진행 중 · 꺾임 (저장값)
VIEW_TABS = ("pre", "new", "on", "broken")  # 화면 상태 칸: 진행 중(on) 가운데 시작 후 3거래일 이내는 막 진입(new)으로 따로 센다
VIEW_BROKEN_DAYS = 5      # 꺾인 날 포함 5거래일 보여 준 뒤 상태를 비운다
VIEW_NEW_DAYS = 3         # '막 진입' = 진행 중이면서 시작 후 3거래일 이내 (저장하지 않고 조회 때 계산)
VIEW_REPLAY_MAX = 20      # 배치가 빠진 날을 RS 순위까지 다시 계산하는 최대 거래일 (그보다 앞은 50일선만 본다)
FRAME_TAIL = 160          # 재스캔 2-Pass 에서 종목당 남겨 두는 최근 일봉 수 (추세 역산 · 20일선 · 20일 고가용)
STATE_LIMIT = 40          # 시장 · 추세 상태별 최대 표시 개수 (유효 셋업 목록과 별도)
_CTX = {"ts": 0, "v": None}
_LIVE_TS = {}             # market → 마지막 현시점 갱신 시각
_REFRESH_LOCK = threading.Lock()
_BUILD_LOCK = threading.Lock()
_STATUS = {}              # market → {state, progress, total, started_at, finished_at, message}
SESSION = {"KR": ((9, 0), (15, 30)), "US": ((9, 30), (16, 0))}


def init(deps):
    D.update(deps)


def log(msg):
    try:
        D["app"].logger.info(f"[TRENDS] {msg}")
    except Exception:
        print(f"[TRENDS] {msg}", flush=True)


def market_of(t):
    return "KR" if t.upper().endswith((".KS", ".KQ")) else "US"


def _tz(market):
    from zoneinfo import ZoneInfo
    return ZoneInfo("Asia/Seoul" if market == "KR" else "America/New_York")


def market_today(market):
    return datetime.now(_tz(market)).date()


def session_progress(market, now=None):
    """정규장 경과 비율 (0~1). 장 밖·주말·거래소 휴장일이면 None."""
    now = now or datetime.now(_tz(market))
    w = market_hours.session_window(market, now.date())      # 휴장일·미국 조기폐장 반영
    if not w:
        return None
    (oh, om), (ch, cm) = w
    o = now.replace(hour=oh, minute=om, second=0, microsecond=0)
    c = now.replace(hour=ch, minute=cm, second=0, microsecond=0)
    if not (o <= now <= c):
        return None
    return (now - o).total_seconds() / (c - o).total_seconds()


def universe_count(market):
    return len(D["universe"](market))


# ── 1단: 장 마감 확정 ────────────────────────────────────────────────────────────
def market_context():
    """S&P500·KOSPI 환경 (1시간 캐시). 새로 받으면 120일선 국면을 ai_cache 에도 남겨 화면(payload)이 DB 만으로 읽는다."""
    if _CTX["v"] is None or time.time() - _CTX["ts"] > 3600:
        _CTX["v"] = trends_scanner.fetch_market_context(D.get("download_daily"))
        _CTX["ts"] = time.time()
        for m in ("KR", "US"):
            g = regime_from_ctx(_CTX["v"], m)
            if g.get("above_ma120") is not None and D.get("kv_put"):
                try:
                    D["kv_put"](f"trend_regime:{m}", g)
                except Exception as e:
                    log(f"{m} 국면 저장 실패: {e}")
    return _CTX["v"]


INDEX_NAME = {"KR": "KOSPI", "US": "S&P 500"}


def regime_from_ctx(ctx, market):
    """시장 환경 → v2 국면 {index, above_ma120, ma120_dist_pct} (값이 없으면 None)."""
    g = ((ctx or {}).get("kr" if market == "KR" else "us")) or {}
    return {"index": INDEX_NAME.get(market), "above_ma120": g.get("above_ma120"), "ma120_dist_pct": g.get("ma120_dist_pct")}


def regime_of(market):
    """v2 국면 필터 (지수 종가 > 120일선). 메모리 캐시 → ai_cache 저장본 순서, 외부 호출 0. 모르면 above_ma120=None."""
    g = regime_from_ctx(_CTX["v"], market) if _CTX["v"] else {}
    if g.get("above_ma120") is None and D.get("kv_get"):
        try:
            v = D["kv_get"](f"trend_regime:{market}")
            if isinstance(v, dict):
                g = {**regime_from_ctx(None, market), **{k: v.get(k) for k in ("above_ma120", "ma120_dist_pct")}}
        except Exception:
            pass
    return g or regime_from_ctx(None, market)


def _fund_map(market):
    S = D["Snap"]
    rows = S.query.filter_by(market=market).with_entities(
        S.ticker, S.fundamental_score, S.growth_score, S.quality_score).all()
    return {t: {"fundamental_score": f, "growth_score": g, "quality_score": q} for t, f, g, q in rows}


def _score_pass1(market, data, names, ctx, funds):
    """1차: 종목별 점수 · 방어선 · rs_score · high20 (추세 3상태는 빈 값, 네트워크 0)."""
    out = []
    for t, df in data.items():
        if market_of(t) != market:
            continue
        r = trends_scanner.score_df(t, names.get(t) or t, df, ctx, funds.get(t), trend=False)
        if r:
            out.append(r)
    return out


def result_turnover(x):
    return x.get("turnover20") or ((x.get("price") or 0) * (x.get("avg_volume20") or 0)) or None


def assign_rs(results, floor):
    """2차 ①: 시장 안에서 거래대금 하한을 통과하고 rs_score 가 있는 종목만 rs_score 내림차순으로 rs_rank(1..N) ·
    rs_pct(rank / N × 100, 소수 1자리) 부여. 나머지는 None. results 를 그대로 고친다."""
    pool = [x for x in results if x.get("rs_score") is not None and (result_turnover(x) or 0) >= floor]
    pool.sort(key=lambda x: (-x["rs_score"], x["ticker"]))
    n = len(pool)
    for x in results:
        x["rs_rank"] = x["rs_pct"] = None
    for i, x in enumerate(pool, 1):
        x["rs_rank"], x["rs_pct"] = i, round(i / n * 100, 1)
    return n


def _prev_ranks(market):
    M = D["Model"]
    if not hasattr(M, "rs_rank"):
        return {}
    return {t: rk for t, rk in M.query.with_entities(M.ticker, M.rs_rank).filter(M.market == market).all()}


def _prev_ranks_for_rebuild(market, results, frames):
    """재스캔용 직전 RS 순위 {ticker: rank}. 이미 확정한 날을 다시 확정할 때 저장된 순위는 직전이 아니라 그날 값이라, 그대로 쓰면
    '강세 15위 밖' 이탈 임박이 지워진다 → 그날 봉을 뺀 일봉으로 시장 순위를 다시 매겨 쓴다. 처음 확정하는 날이면 저장된 순위 그대로."""
    M = D["Model"]
    if not hasattr(M, "rs_rank"):
        return {}
    rows = M.query.with_entities(M.ticker, M.rs_rank, M.base_date).filter(M.market == market).all()
    now = {x["ticker"]: x["base_date"] for x in results}
    again = {t for t, _, d in rows if d and now.get(t) and d >= now[t]}
    out = {t: rk for t, rk, _ in rows}
    if not again:
        return out
    last, pool = max(now[t] for t in again), []
    for t, df in frames.items():
        df = df[OHLCV].dropna()
        pool.append({"ticker": t, **trends_scanner.defense_fields(df[df.index.date < last])})
    assign_rs(pool, bot_risk.min_turnover(market))
    before = {x["ticker"]: x["rs_rank"] for x in pool}
    return {**out, **{t: before.get(t) for t in again}}


def finalize(market, results, frames, prev=None):
    """2차 ②: RS 순위 → 종목별 trend_fields(일봉, 순위, 백분위, 직전 순위) 로 추세 3상태 확정. frames = ticker → 일봉."""
    assign_rs(results, bot_risk.min_turnover(market))
    prev = prev or {}
    for x in results:
        df = frames.get(x["ticker"])
        if df is None:
            continue
        x.update(trends_scanner.trend_fields(df, market, x.get("rs_rank"), x.get("rs_pct"), prev.get(x["ticker"])))
    return results


# ── 화면용 추세 (sa-v284): 돌파 전 → 진행 중 → 꺾임 ─────────────────────────────────────
OHLCV = ["Open", "High", "Low", "Close", "Volume"]


def _ma50(closes):
    """종가 배열의 마지막 50개 평균. 50개 미만이면 None. 앞쪽 일봉이 얼마나 있든 같은 값(rolling 의 누적 오차 없음)."""
    return float(closes[-50:].mean()) if len(closes) >= 50 else None


def ma50_of(df):
    """50일 이동평균 (마지막 봉 포함)."""
    return _ma50(df["Close"].dropna().to_numpy(dtype=float))


def _view_perf(df, days, since, end, prev):
    """시작 다음 거래일 시가 · end 봉까지 최고 수익률 (trend_fields 와 같은 식). 매번 일봉으로 다시 계산해 분할도 저절로 맞는다.
    시작일이 받은 일봉보다 앞이면 저장된 진입가를 쓰고 최고 수익률은 저장값과 비교해 큰 쪽."""
    o, h, c = df["Open"], df["High"], df["Close"]
    old = 0.0
    if since < days[0]:
        entry, first, old = prev.get("view_entry_price"), 0, prev.get("view_mfe_pct") or 0.0
    else:
        st = bisect_left(days, since)
        entry = float(o.iloc[st + 1]) if st + 1 < len(days) and o.iloc[st + 1] > 0 else float(c.iloc[st])
        first = st + 1
    if not entry or entry <= 0:
        return None, None
    peak = float(h.iloc[first:end + 1].max()) if first <= end else float(c.iloc[end])
    return round(float(entry), 4), round(max(old, 0.0, (peak / entry - 1) * 100), 2)


def view_fields(df, trends, prev=None):
    """확정 일봉 + 날짜별 추세 3상태 → 화면용 추세 6컬럼 (순수 계산).
    trends: {날짜: trend_fields 결과}. prev: 직전 확정 행 {base_date, view_*} — 그 뒤의 봉을 하루씩 모두 지나며 판정하므로
    배치가 며칠 빠져도 날마다 계산한 것과 같다. trends 에 없는 날은 상태를 모르는 날이라 50일선 이탈만 본다.
      진행 중(on)  uptrend 가 되면 시작(시작일 = trend_since) · 종가가 50일선 아래로 내려가기 전까지 유지 (20일선 이탈은 무관)
      꺾임(broken) 진행 중에 종가 < 50일선 이고 uptrend 도 아닌 날. 꺾인 날 포함 5거래일 뒤 비움
      돌파 전(pre) 진행 중이 아니고 turning_up 인 날"""
    prev = prev or {}
    df = df[OHLCV].dropna()
    days = list(df.index.date)
    out = {"ma50": ma50_of(df), **{k: prev.get(k) for k in VIEW_COLS[1:]}}
    base, last = prev.get("base_date"), len(days) - 1
    if last < 0 or (base and days[last] < base):           # 저장된 것보다 과거 일봉 → 상태는 그대로
        return out
    c = df["Close"].to_numpy(dtype=float)
    state, since, broken = out["view_state"], out["view_since"], out["view_broken_date"]
    # 새로 생긴 봉부터. 같은 날 다시 돌리면(새 봉 없음) 마지막 봉만 다시 판정
    for i in range(min(bisect_right(days, base), last) if base else last, last + 1):
        t = trends.get(days[i]) or {}
        ts = t.get("trend_state")
        if state == "broken" and broken == days[i]:         # 같은 날 재실행: 꺾이기 전(진행 중)으로 되돌려 다시 판정
            state, broken = "on", None
        if state == "on":
            m50 = _ma50(c[:i + 1])
            if ts != "uptrend" and m50 is not None and c[i] < m50:
                state, broken = "broken", days[i]
        elif ts == "uptrend":
            state, since, broken = "on", t["trend_since"], None
        elif ts == "turning_up":
            state, since, broken = "pre", None, None
        elif not (state == "broken" and i + 1 - bisect_left(days, broken) <= VIEW_BROKEN_DAYS):
            state = since = broken = None
    out.update(view_state=state, view_since=since, view_broken_date=broken, view_entry_price=None, view_mfe_pct=None)
    if state in ("on", "broken") and since:
        end = max(0, bisect_right(days, broken) - 1) if broken else last
        out["view_entry_price"], out["view_mfe_pct"] = _view_perf(df, days, since, end, prev)
    return out


def _prev_views(market):
    """직전 확정 행의 화면용 상태 {ticker: {base_date, rs_rank, view_*}} (DB 1회)."""
    M = D["Model"]
    if not hasattr(M, "view_state"):
        return {}
    cols = ("base_date", "rs_rank") + VIEW_COLS[1:]
    rows = M.query.with_entities(M.ticker, *(getattr(M, k) for k in cols)).filter(M.market == market).all()
    return {r[0]: dict(zip(cols, r[1:])) for r in rows}


def _missed_trends(market, results, frames, prev):
    """직전 확정일 뒤로 봉이 2개 이상 생긴 종목(배치가 빠졌거나 그 종목 일봉만 빠졌던 경우) → {ticker: {날짜: 추세 3상태}}.
    그날까지의 일봉으로 시장 RS 순위부터 다시 매겨 그날 배치가 돌았을 때와 같은 판정을 만든다. 빠진 날이 없으면 {} (계산 없음)."""
    need = {}
    for x in results:
        df, base = frames.get(x["ticker"]), (prev.get(x["ticker"]) or {}).get("base_date")
        if df is None or base is None:
            continue
        new = [d for d in df.index[-(VIEW_REPLAY_MAX + 1):].date if d > base]
        if len(new) > 1:
            for d in new:
                need.setdefault(d, set()).add(x["ticker"])
    if not need:
        return {}
    log(f"{market} 화면용 추세: 빠진 거래일 이어 계산 {min(need)} ~ {max(need)} ({len(set().union(*need.values()))}종목)")
    clean = {x["ticker"]: frames[x["ticker"]][OHLCV].dropna() for x in results if frames.get(x["ticker"]) is not None}
    days = {t: list(df.index.date) for t, df in clean.items()}
    now = {x["ticker"]: x for x in results}
    rank = {t: p.get("rs_rank") for t, p in prev.items()}
    floor, out = bot_risk.min_turnover(market), {}
    for d in sorted(need):
        sub = {t: df.iloc[:bisect_right(days[t], d)] for t, df in clean.items()}
        pool = [{"ticker": t, **trends_scanner.defense_fields(df)} for t, df in sub.items()]
        assign_rs(pool, floor)
        for x in pool:
            t = x["ticker"]
            if t not in need[d]:
                continue
            if days[t][-1] == d:                            # 마지막 봉은 이번 확정 순위 그대로 (직전 순위만 하루 전 것으로)
                x = now[t]
            out.setdefault(t, {})[d] = trends_scanner.trend_fields(sub[t], market, x.get("rs_rank"), x.get("rs_pct"), rank.get(t))
            rank[t] = x.get("rs_rank")
    return out


def attach_view(market, results, frames):
    """확정 결과에 화면용 추세 컬럼을 붙인다 (같은 일봉 · 외부 호출 0). 실패해도 기존 점수 · 추세 3상태 저장은 그대로 진행하고,
    실패한 종목은 저장돼 있던 화면용 값을 유지한다."""
    try:
        prev = _prev_views(market)
    except Exception as e:                                   # 직전 상태를 모르면 처음부터가 아니라 저장된 값을 그대로 둔다
        log(f"{market} 화면용 추세: 직전 상태 조회 실패: {e}")
        return results
    missed, bad = {}, []
    try:
        missed = _missed_trends(market, results, frames, prev)
    except Exception as e:                                   # 빠진 날을 못 구하면 그날들은 50일선 이탈만 본다
        log(f"{market} 화면용 추세: 빠진 날 이어 계산 실패: {e}")
    for x in results:
        t, df = x["ticker"], frames.get(x["ticker"])
        if df is None:
            continue
        try:
            x.update(view_fields(df, missed.get(t) or {x["base_date"]: x}, prev.get(t)))
        except Exception as e:
            bad.append(f"{t}: {e}")
    if bad:
        log(f"{market} 화면용 추세 계산 실패 {len(bad)}종목 ({bad[0]})")
    return results


def _score_all(market, data, names, ctx, funds):
    """2-Pass 확정: 1차 종목별 점수 → 2차 시장 RS 순위 · 추세 3상태 → 화면용 추세 (같은 일봉, 추가 네트워크 0)."""
    return attach_view(market, finalize(market, _score_pass1(market, data, names, ctx, funds), data, _prev_ranks(market)), data)


def _save(market, results):
    """점수 결과 저장. 패턴을 새로 확정했으니 장중 값(live_*)은 비운다."""
    M, db = D["Model"], D["db"]
    existing = {r.ticker: r for r in M.query.filter(M.ticker.in_([x["ticker"] for x in results])).all()} if results else {}
    now = datetime.utcnow()
    for x in results:
        r = existing.get(x["ticker"])
        if r is None:
            r = M(ticker=x["ticker"], market=market)
            db.session.add(r)
        r.name = x["name"]
        r.price, r.change_pct = x["price"], x["change_pct"]
        r.tech_score, r.momentum_score, r.fund_score, r.total_score = (
            x["tech_score"], x["momentum_score"], x["fund_score"], x["total_score"])
        r.signals = json.dumps(x["signals"], ensure_ascii=False)
        r.sparkline = json.dumps(x["sparkline"])
        for k in ("stage2", "perfect", "new_high", "near_high", "bb_squeeze", "pivot", "pivot_kind",
                  "high52", "avg_volume20", "base_date"):
            setattr(r, k, x[k])
        for k in ("ma20", "ma60", "low20", "turnover20") + RS_COLS + TREND_COLS:   # 방어선 · 컷오프 · 추세 3상태 (컬럼 추가 전 행 호환)
            if hasattr(r, k):
                setattr(r, k, x.get(k))
        for k in VIEW_COLS:                         # 화면용 추세: 이번에 계산된 것만 (계산 실패면 저장된 값 유지)
            if k in x and hasattr(r, k):
                setattr(r, k, x[k])
        r.computed_at = now
        r.live_price = r.live_change_pct = r.live_volume = r.live_at = r.breakout_at = None
    db.session.commit()
    return len(results)


def fill_defense(market, data):
    """이미 받은 일봉(data)으로 기존 확정 행의 방어선 값만 채운다 (점수 · 플래그 · 장중 값은 그대로, 추가 다운로드 없음).
    스크리너 기술 지표 워밍업이 같은 일봉으로 부른다 → 배포 직후 첫 장 마감 전에도 카드 방어선 · MA60 컷오프가 바로 동작."""
    M, db = D["Model"], D["db"]
    if not data:
        return 0
    n = 0
    with D["app"].app_context():
        rows = M.query.filter(M.market == market, M.ticker.in_(list(data))).all()
        for r in rows:
            df = data.get(r.ticker)
            if df is None or len(df) < 20:
                continue
            for k, v in trends_scanner.defense_fields(df).items():
                if v is not None:
                    setattr(r, k, v)
            r.ma50 = ma50_of(df) or r.ma50              # 화면용 상태(view_*)는 날짜 순서가 필요해 장 마감 확정에서만 바꾼다
            if len(df) >= 66:                           # 추세 3상태도 같은 일봉 + 저장된 RS 순위로 (상태 없음 = None 으로 덮어씀)
                for k, v in trends_scanner.trend_fields(df, market, getattr(r, "rs_rank", None), getattr(r, "rs_pct", None)).items():
                    setattr(r, k, v)
            n += 1
        db.session.commit()
    return n


def on_batch(market, data):
    """AI 봇 장 마감 배치 훅: 이미 받은 일봉(data: ticker → df)으로 유니버스 전체를 다시 확정."""
    t0 = time.time()
    try:
        with D["app"].app_context():
            names = dict(D["universe"](market))
            results = _score_all(market, data, names, market_context(), _fund_map(market))
            n = _save(market, results)
            if n:
                _mark_score_current(market)          # 장 마감 확정도 지금 점수 식 → 다음 시작 때 재확정 불필요
                _mark_state_filled(market)
                _mark_view_filled(market)
            fwd = update_signal_logs(market, data, results)
            if market == "KR":                 # sa-v232 D3: Skip-5 RS 섀도우 (순수 계산 · 외부 호출 0, 실패 격리)
                try:
                    record_rs_shadow(market, data, results)
                except Exception as e:
                    log(f"{market} RS 섀도우 기록 실패: {e}")
        log(f"{market} 장 마감 확정 {n}종목 ({time.time() - t0:.1f}s) · 전진 검증 {fwd}")
        return n
    except Exception as e:
        log(f"{market} 장 마감 확정 실패: {e}")
        try:
            D["db"].session.rollback()
        except Exception:
            pass
        return 0


def rebuild(market, chunk=40):
    """일봉을 40종목씩 직접 받아 확정 (배포 직후 워밍업 · 소유자 진단용 전체 재스캔). 진행률 = 유니버스 종목 수 기준."""
    if not _BUILD_LOCK.acquire(blocking=False):
        return False
    try:
        univ = D["universe"](market)
        names = dict(univ)
        tickers = list(names)
        _STATUS[market] = {"state": "running", "progress": 0, "total": len(tickers), "started_at": time.time()}
        ctx = market_context()
        with D["app"].app_context():
            funds = _fund_map(market)
        saved = 0
        results, frames = [], {}                        # 2-Pass: 시장 전체 RS 순위가 필요해 끝까지 모은 뒤 한 번에 확정 · 저장
        for i in range(0, len(tickers), chunk):
            while D["bot_lock"]():                     # 봇 배치·장중 체크 중이면 기다림
                time.sleep(10)
            part = tickers[i:i + chunk]
            data = D["download_daily"](part, period="1y", chunk=chunk, pause=0)
            data = D["drop_unfinished"](market, data)    # 장중이면 미완성 오늘 봉은 뺀다
            for x in _score_pass1(market, data, names, ctx, funds):
                results.append(x)
                frames[x["ticker"]] = data[x["ticker"]].tail(FRAME_TAIL)     # 추세 역산용 최근 일봉만 (메모리 절약)
            _STATUS[market]["progress"] = min(len(tickers), i + len(part))
            del data
            gc.collect()
            time.sleep(1)
        with D["app"].app_context():
            prev = _prev_ranks_for_rebuild(market, results, frames)
            saved = _save(market, attach_view(market, finalize(market, results, frames, prev), frames))
        del frames
        _STATUS[market].update(state="done", finished_at=time.time(), saved=saved)
        log(f"{market} 재스캔 끝: {saved}/{len(tickers)}종목")
        return True
    except Exception as e:
        _STATUS[market] = {"state": "error", "message": str(e)}
        log(f"{market} 재스캔 실패: {e}")
        try:
            D["db"].session.rollback()
        except Exception:
            pass
        return False
    finally:
        _BUILD_LOCK.release()


def start_rebuild(market):
    """소유자 진단: 백그라운드 전체 재스캔. market=ALL 이면 한국 → 미국 순서."""
    markets = ["KR", "US"] if market == "ALL" else [market]
    if _BUILD_LOCK.locked():
        return {"state": "running"}
    for m in markets:
        _STATUS[m] = {"state": "queued", "progress": 0, "total": universe_count(m)}

    def run():
        for m in markets:
            rebuild(m)
    threading.Thread(target=run, daemon=True, name="trends-rebuild").start()
    return {"state": "running", "markets": markets}


def build_status(market):
    markets = ["KR", "US"] if market == "ALL" else [market]
    st = {m: dict(_STATUS.get(m) or {"state": "idle"}) for m in markets}
    total = sum(universe_count(m) for m in markets)
    progress = sum((st[m].get("progress") or 0) if st[m].get("state") != "done" else universe_count(m)
                   for m in markets if st[m].get("state") in ("running", "done", "queued"))
    states = {s["state"] for s in st.values()}
    state = "running" if states & {"running", "queued"} else ("error" if "error" in states else
                                                               ("done" if states == {"done"} else "idle"))
    return {"state": state, "progress": progress, "total": total, "markets": st}


# ── 2단: 장중 경량 갱신 ──────────────────────────────────────────────────────────
def apply_live(market, rows):
    """현재가 목록(rows: ticker·price·change_pct·volume)을 셋업 종목에 덮어쓴다. 돌파 판정은 기준가(pivot)가 있는 종목만.
    → 반영한 종목 수"""
    M, db = D["Model"], D["db"]
    try:
        with D["app"].app_context():
            today = market_today(market)
            want = {x.get("ticker") for x in rows if x.get("ticker")}
            if not want:
                return 0
            cands = {r.ticker: r for r in M.query.filter(M.market == market).all() if r.ticker in want}
            if not cands:
                return 0
            now = datetime.utcnow()
            n = 0
            for x in rows:
                r = cands.get(x.get("ticker"))
                p = x.get("price")
                if r is None or not p:
                    continue
                # 패턴 확정일(또는 그 이전) 시세 = 확정에 쓴 종가 → 장중 값이 아니다.
                # 시세 날짜를 모르면 현지 오늘 날짜로 대신 판단 (주말엔 금요일 종가가 오므로 날짜가 있으면 그걸 쓴다)
                d = _as_date(x.get("date")) or today
                if r.base_date and d <= r.base_date:
                    continue
                r.live_price = float(p)
                r.live_change_pct = x.get("change_pct")
                if x.get("volume") is not None:
                    r.live_volume = x.get("volume")
                r.live_at = now
                if r.pivot and r.live_price > r.pivot and r.breakout_at is None:
                    r.breakout_at = now
                n += 1
            db.session.commit()
            return n
    except Exception as e:
        log(f"{market} 장중 반영 실패: {e}")
        try:
            D["db"].session.rollback()
        except Exception:
            pass
        return 0


def _as_date(v):
    if not v:
        return None
    try:
        return v if hasattr(v, "year") else datetime.strptime(str(v)[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def _fetch_toss_live(market, base):
    """토스 실시간 시세 (공용 20초 캐시, 200종목씩). base: {ticker: (확정 종가, 확정일)} → rows.
    등락률은 확정 종가가 오늘 이전 것이면 그것을 전일 종가로 보고 계산한다. 거래량은 넣지 않는다(기존 값 유지)."""
    got = toss_api.get_prices_cached(list(base))
    if not got:
        return []
    today = market_today(market)
    kprev = {}
    if market == "KR":
        try:
            import market.krx_ref as krx_ref                                  # 한국: KRX 공식 전일 종가 (종목 상세와 같은 기준)
            kprev = krx_ref.prev_closes_today(list(got))
        except Exception:
            kprev = {}
    out = []
    for t, info in got.items():
        p = info.get("price")
        if not p:
            continue
        close, bdate = base.get(t, (None, None))
        prev = kprev.get(t) or (close if (close and bdate and bdate < today) else None)
        out.append({"ticker": t, "price": float(p), "change_pct": toss_api.change_pct(p, prev, info),
                    "volume": None, "date": today, "source": "toss"})
    return out


def _fetch_kr_live(tickers):
    """네이버 실시간 폴링 (한 요청에 여러 종목, 약 1분 지연)."""
    import requests
    H = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                       "Chrome/124.0.0.0 Safari/537.36", "Referer": "https://finance.naver.com/"}
    code2t = {t.split(".")[0]: t for t in tickers}
    codes = list(code2t)
    out = []

    def num(v):
        try:
            return float(str(v).replace(",", ""))
        except (TypeError, ValueError):
            return None
    for i in range(0, len(codes), 50):          # 한 요청에 50종목까지 확인 (약 1초)
        try:
            r = requests.get("https://polling.finance.naver.com/api/realtime/domestic/stock/" + ",".join(codes[i:i + 50]),
                             headers=H, timeout=4)
            for d in (r.json() or {}).get("datas") or []:
                t = code2t.get(d.get("itemCode"))
                p = num(d.get("closePrice"))
                if t and p:
                    out.append({"ticker": t, "price": p, "change_pct": num(d.get("fluctuationsRatio")),
                                "volume": num(d.get("accumulatedTradingVolume")),
                                "date": (d.get("localTradedAt") or "")[:10] or None})
        except Exception as e:
            log(f"네이버 시세 실패: {e}")
    return out


def _fetch_us_live(tickers):
    """Yahoo 묶음 다운로드 (5일 일봉: 마지막 봉 = 오늘 진행 중 값)."""
    import pandas as pd
    import yfinance as yf
    out = []
    if not tickers:
        return out
    try:
        raw = yf.download(tickers, period="5d", interval="1d", group_by="ticker", auto_adjust=False,
                          threads=True, progress=False, timeout=8)
    except Exception as e:
        log(f"Yahoo 시세 실패: {e}")
        return out
    for t in tickers:
        try:
            df = (raw[t] if isinstance(raw.columns, pd.MultiIndex) else raw)[["Close", "Volume"]].dropna()
            if len(df) < 2:
                continue
            cur, prev = float(df["Close"].iloc[-1]), float(df["Close"].iloc[-2])
            if cur > 0 and prev > 0:
                out.append({"ticker": t, "price": round(cur, 4), "change_pct": round((cur / prev - 1) * 100, 2),
                            "volume": float(df["Volume"].iloc[-1]), "date": df.index[-1].date()})
        except Exception:
            continue
    return out


def refresh_live(market="ALL"):
    """'현시점 갱신': 장이 열린 시장의 돌파 후보 상위 50개 이하만 다시 받는다. → {refreshed, skipped, ...}"""
    markets = ["KR", "US"] if market == "ALL" else [market]
    res = {"refreshed": 0, "markets": {}}
    if not _REFRESH_LOCK.acquire(blocking=False):
        res["busy"] = True
        return res
    try:
        M = D["Model"]
        open_m = [m for m in markets if session_progress(m) is not None]
        for m in markets:
            if m not in open_m:
                res["markets"][m] = "closed"
                continue
            left = REFRESH_COOLDOWN - (time.time() - _LIVE_TS.get(m, 0))
            if left > 0:
                res["markets"][m] = "cooldown"
                res["cooldown"] = max(res.get("cooldown", 0), int(left) + 1)
                continue
        todo = [m for m in open_m if res["markets"].get(m) is None]
        if not todo:
            return res
        per = max(1, REFRESH_MAX // len(todo))
        res["sources"] = {}
        for m in todo:
            with D["app"].app_context():
                # 대상: 돌파 후보(점수순) + 화면에 보이는 상위 셋업 → 합쳐 per 개 이하
                cand = M.query.filter(M.market == m, M.pivot.isnot(None)).order_by(M.total_score.desc()).limit(per).all()
                top = M.query.filter(M.market == m, M.total_score >= MIN_SCORE).order_by(M.total_score.desc()).limit(LIST_LIMIT).all()
                base = {}
                for r in top + cand:
                    if len(base) >= per:
                        break
                    base.setdefault(r.ticker, (r.price, r.base_date))
            rows = _fetch_toss_live(m, base)
            got = {x["ticker"] for x in rows}
            rest = [t for t in base if t not in got]           # 토스 미설정·실패·미지원 → 기존 경로
            if rest:
                rows += _fetch_kr_live(rest) if m == "KR" else _fetch_us_live(rest)
            n = apply_live(m, rows)
            _LIVE_TS[m] = time.time()
            res["markets"][m] = "ok"
            res["refreshed"] += n
            res["sources"][m] = {"toss": len(got), "fallback": len(rest), "targets": len(base)}
        return res
    finally:
        _REFRESH_LOCK.release()


# ── 조회 ───────────────────────────────────────────────────────────────────────
def _iso(dt):
    return dt.isoformat() + "Z" if dt else None


def _gap(a, b):
    """a 대비 b 의 위치 % (b/a - 1). 값이 없으면 None."""
    try:
        return round((float(b) / float(a) - 1) * 100, 2) if a and b and float(a) > 0 else None
    except (TypeError, ValueError):
        return None


def turnover_of(r):
    """최근 20거래일 평균 거래대금. 새 컬럼이 비었으면(이전 확정본) 확정 종가 × 20일 평균 거래량으로 근사."""
    t = getattr(r, "turnover20", None)
    if t:
        return float(t)
    return float(r.price * r.avg_volume20) if (r.price and r.avg_volume20) else None


def passes_floor(r, floor):
    """방어선: 최근 20일 평균 거래대금 ≥ 국내 30억 · 미국 $5M + 확정 종가 > MA60.
    MA60 이 아직 없는 행(컬럼 추가 전 확정본)은 그 조건만 다음 확정까지 통과."""
    t = turnover_of(r)
    if t is None or t < floor:
        return False
    ma60 = getattr(r, "ma60", None)
    return ma60 is None or (r.price is not None and r.price > ma60)


def valid_setup(r, floor, final_score=None):
    """유효 셋업 = 최종 총점(선행지표 가산 후, 없으면 확정 총점) 60↑ + 방어선(거래대금 · 종가 > MA60)."""
    score = final_score if final_score is not None else (r.total_score or 0)
    return score >= VALID_SCORE and passes_floor(r, floor)


def earnings_dday(ed, today):
    """실적일까지 남은 일수 (발표 다음 날 = -1). D-3 ~ D+1 범위면 정수, 아니면 None."""
    try:
        d = ed if isinstance(ed, date) else date.fromisoformat(str(ed)[:10])
    except (TypeError, ValueError):
        return None
    n = (d - today).days
    return n if -EARN_AFTER <= n <= EARN_BEFORE else None


def intraday_phase(breakout, change_pct):
    """⚡ 장중 돌파 구분: 'early'(전일 대비 +1% ~ +6% · 우선 정렬) · 'hot'(+6% 초과 · 과열 주의) · 'plain'(+1% 미만) · None."""
    if not breakout or change_pct is None:
        return None
    if change_pct > EARLY_MAX:
        return "hot"
    return "early" if change_pct >= EARLY_MIN else "plain"


def compose_badges(d):
    """카드 조건 배지 최대 4개: 경고(장중 급락 · 실적 임박 · 주의 공시 · 과열 주의) → 돌파 → Perfect → 선행지표 → 패턴 태그."""
    out = []
    if d.get("intraday_drop"):
        out.append({"t": "⚠️ 장중 급락 · 추세 훼손 주의", "k": "drop"})
    w = d.get("market_warning")
    if w:                                      # sa-v232 D7: KRX 시장경보 (투자위험 · 투자경고 · 관리종목)
        out.append({"t": f"⚠ {w['label']}", "k": "drop", "title": f"KRX {w['label']} 지정 종목 (기준 {w.get('as_of') or ''})"})
    e = d.get("earnings_dday")
    if e is not None:
        out.append({"t": f"실적 임박 D-{e}" if e > 0 else ("실적 발표 D-DAY" if e == 0 else f"실적 발표 D+{-e}"), "k": "warn"})
    if d.get("caution"):
        out.append({"t": "주의 공시", "k": "warn", "title": d["caution"]})
    ph = d.get("phase")
    if ph == "hot":
        out.append({"t": f"과열 주의 {d['change_pct']:+.1f}%", "k": "hot"})
    elif ph == "early":
        out.append({"t": "⚡ 돌파 초입", "k": "brk"})
    elif d.get("breakout"):
        out.append({"t": "⚡ 장중 돌파", "k": "brk"})
    if d.get("perfect"):
        out.append({"t": "🔥 Perfect Setup" + (" (어제 종가 기준)" if d.get("intraday_drop") else ""), "k": "pf"})
    th, lead = d.get("leading_theme"), d.get("leading")
    if th:
        out.append({"t": f"주도 테마 {th['rank']}위", "k": "lead", "title": f"{th['name']} 20일 {th['ret20']:+.1f}%"})
    elif lead:
        out.append({"t": f"주도 섹터 {lead['rank']}위", "k": "lead", "title": f"{lead['name']} {lead['ret_pct']:+.1f}%"})
    if d.get("flow_double"):
        out.append({"t": "쌍끌이", "k": "lead", "title": "최근 5일 외국인 · 기관 동반 순매수"})
    if d.get("beat"):
        out.append({"t": "어닝 Beat", "k": "lead", "title": "3분기 이상 연속 예상 EPS 상회"})
    for s in d.get("signals") or []:
        if s == "🔥 Perfect Setup":
            continue
        out.append({"t": s, "k": "warn" if s.startswith("⚠") else "tag"})
    return out[:MAX_BADGES]


@lru_cache(maxsize=4096)
def view_days(market, since, base):
    """추세 시작일부터 확정일까지 지난 거래일 수 (시작일 = 0, 거래소 달력 기준). 날짜가 없으면 None."""
    if not since or not base:
        return None
    n, d = 0, since
    while d < base and n < 400:
        d = market_hours.next_trading_day(market, d)
        n += 1
    return n


def is_view_new(r):
    """'막 진입': 진행 중이면서 시작 후 3거래일 이내 (저장하지 않고 조회 때 계산)."""
    n = view_days(r.market, getattr(r, "view_since", None), r.base_date) if getattr(r, "view_state", None) == "on" else None
    return n is not None and n <= VIEW_NEW_DAYS


def view_tab(d):
    """화면 상태 칸: pre · new · on · broken · None."""
    return "new" if d.get("view_new") else d.get("view_state")


VIEW_LABEL = {"pre": "돌파 전", "new": "막 진입", "on": "진행 중"}


def stock_facts(ticker):
    """종목 상세용 (DB 1행, 외부 호출 0): score = 추세 탭 카드와 같은 가산 전 점수와 세부 3개 | None,
    hit = 추세 탭에 올라 있는 상태(돌파 전 · 막 진입 · 진행 중, 거래대금 하한 통과) | None. 꺾임은 걸려 있는 기준으로 세지 않는다."""
    r = D["Model"].query.filter_by(ticker=ticker).first()
    if r is None or r.total_score is None:
        return {"score": None, "hit": None}
    score = {"total": r.total_score, "tech": r.tech_score, "momentum": r.momentum_score, "fund": r.fund_score,
             "perfect": bool(r.perfect), "base_date": r.base_date.isoformat() if r.base_date else None}
    lab = VIEW_LABEL.get("new" if is_view_new(r) else r.view_state)
    t = turnover_of(r)
    ok = lab and t is not None and t >= bot_risk.min_turnover(r.market)
    return {"score": score, "hit": {"key": "trend", "name": "추세 셋업", "lines": [f"{lab} · {r.total_score}점"]} if ok else None}


def item_dict(r):
    live = bool(r.live_at and r.computed_at and r.live_at >= r.computed_at and r.live_price)
    breakout = bool(live and r.pivot and r.live_price > r.pivot)
    # 장중 급락: 확정(어제 종가 기준) 이후 받은 실시간 등락률이 -5% 이하. 장 마감 배치가 다시 확정하면 live 값이 지워져 자연히 풀린다
    intraday_drop = bool(live and r.live_change_pct is not None and r.live_change_pct <= INTRADAY_DROP_PCT)
    vol_pace = None
    if live and breakout and r.live_volume and r.avg_volume20:
        prog = session_progress(r.market)
        vol_pace = round(r.live_volume / (r.avg_volume20 * max(0.1, prog if prog is not None else 1.0)), 2)
    try:
        signals = json.loads(r.signals or "[]")
    except ValueError:
        signals = []
    try:
        spark = json.loads(r.sparkline or "[]")
    except ValueError:
        spark = []
    ma20, low20 = getattr(r, "ma20", None), getattr(r, "low20", None)
    ma20_gap = _gap(ma20, r.price)                 # 확정 종가의 20일선 이격도 (Perfect 과열 판정)
    cur = r.live_price if live else r.price
    chg = r.live_change_pct if live and r.live_change_pct is not None else r.change_pct
    tst = getattr(r, "trend_state", None)
    ent = getattr(r, "trend_entry_price", None)
    t_ret, t_mfe = getattr(r, "trend_ret_pct", None), getattr(r, "trend_mfe_pct", None)
    if live and ent and tst in IN_TREND and cur:
        t_ret = round((cur / ent - 1) * 100, 2)               # 장중 현재가 기준으로 즉시 반영
        t_mfe = round(max(t_mfe or 0.0, t_ret), 2)
    since = getattr(r, "trend_since", None)
    high20 = getattr(r, "high20", None)
    vst, v_since, v_brk = getattr(r, "view_state", None), getattr(r, "view_since", None), getattr(r, "view_broken_date", None)
    v_ent, v_mfe = getattr(r, "view_entry_price", None), getattr(r, "view_mfe_pct", None)
    v_ret = _gap(v_ent, cur) if vst in ("on", "broken") else None    # 시작 다음 거래일 시가 → 지금 가격
    if live and vst == "on" and v_ret is not None:            # 장중 새 고점이면 최고 수익률도 즉시 (추세 3상태와 같은 방식)
        v_mfe = round(max(v_mfe or 0.0, v_ret), 2)
    ma50 = getattr(r, "ma50", None)
    return {
        "ma50": ma50, "ma50_gap": _gap(ma50, cur),              # 매도선(50일선) 여유: 지금 가격이 50일선보다 몇 % 위인지
        "view_state": vst, "view_since": v_since.isoformat() if v_since else None,
        "view_entry_price": v_ent, "view_ret_pct": v_ret, "view_mfe_pct": v_mfe, "view_broken_date": v_brk.isoformat() if v_brk else None,
        "view_days": view_days(r.market, v_since, r.base_date), "view_new": is_view_new(r), "score_base": r.total_score,
        "rs_score": getattr(r, "rs_score", None), "rs_rank": getattr(r, "rs_rank", None), "rs_pct": getattr(r, "rs_pct", None),
        "high20": high20, "breakout20": bool(high20 and cur and cur > high20), "high20_pct": _gap(high20, cur),
        "trend_state": tst, "trend_since": since.isoformat() if since else None, "trend_days": getattr(r, "trend_days", None),
        "trend_entry_price": ent, "trend_ret_pct": t_ret, "trend_mfe_pct": t_mfe, "trend_note": getattr(r, "trend_note", None),
        "ma20": ma20, "low20": low20, "ma60": getattr(r, "ma60", None), "ma20_gap": ma20_gap,
        "def_ma20_pct": _gap(cur, ma20), "def_low20_pct": _gap(cur, low20),      # 방어선: 현재가 대비 20일선 · 20일 저점
        "turnover20": turnover_of(r), "phase": intraday_phase(breakout, chg),
        "ticker": r.ticker, "name": r.name, "market": r.market,
        "currency": "KRW" if r.market == "KR" else "USD",
        "price": r.live_price if live else r.price,
        "change_pct": r.live_change_pct if live and r.live_change_pct is not None else r.change_pct,
        "base_price": r.price, "live": live, "live_at": _iso(r.live_at) if live else None,
        "live_label": ("장중" if session_progress(r.market) is not None else "마감 시세") if live else None,
        "tech_score": r.tech_score, "momentum_score": r.momentum_score, "fund_score": r.fund_score,
        "total_score": r.total_score, "signals": signals, "sparkline": spark,
        # Perfect Setup = 핵심 신호 3개↑(확정 점수) + 과열 아님(20일선 이격도 < +10%). 20일선 값이 없으면(이전 확정본) 기존 판정
        "stage2": bool(r.stage2), "perfect": bool(r.perfect) and (ma20_gap is None or ma20_gap < PERFECT_MA20_MAX),
        "new_high": bool(r.new_high) or bool(
            breakout and r.pivot_kind == "52주 고점"),
        "near_high": bool(r.near_high), "bb_squeeze": bool(r.bb_squeeze),
        "pivot": r.pivot, "pivot_kind": r.pivot_kind, "breakout": breakout,
        "breakout_at": _iso(r.breakout_at) if breakout else None,
        "intraday_drop": intraday_drop,
        "volume_pace": vol_pace, "base_date": r.base_date.isoformat() if r.base_date else None,
    }


def _rank(d):
    """점수순: 카드에 보이는 가산 전 점수(score_base) → 가산 후 총점 → 기술 점수. 장중 급락만 맨 뒤 (돌파 여부는 순서에 영향 없음)."""
    return (bool(d.get("intraday_drop")), -(d.get("score_base") or 0), -(d["total_score"] or 0), -(d["tech_score"] or 0))


def _context(market, tickers, today):
    """선행지표 4종 · 경고 (DB 조인 · 메모리 캐시만, 외부 호출 0): 주도 테마 · 주도 섹터 Top 2 · 외인·기관 5일 쌍끌이(한국) ·
    3연속 어닝 Beat · 실적일(스냅샷 next_earnings_date) · 최근 14일 유상증자 · 내부자 대량 매도."""
    ctx = {"leading": [], "themes": {}, "weak": set(), "flow": set(), "beat": set(), "earn": {}, "caution": {}, "warnings": None, "profit": {}}
    if not tickers:
        return ctx
    db = D["db"]
    if market == "KR":                         # sa-v232 D7: 시장경보 (AiCache use_mem=False 1회 읽기, 외부 호출 0)
        try:
            import market.kr_warnings as kr_warnings
            ctx["warnings"] = kr_warnings.get_all(D.get("ai_cache"))
        except Exception:
            db.session.rollback()
    try:
        import market.market_regime as market_regime
        ctx["leading"] = market_regime.get_leading(market) or []
        ctx["themes"], ctx["weak"] = market_regime.get_theme_tiers(market)
    except Exception:
        db.session.rollback()
    want = list(tickers)
    try:
        G = D.get("Signal")
        if G is not None:
            for i in range(0, len(want), 300):
                for t, ff, fi, bs in (G.query.with_entities(G.ticker, G.flow_foreign_5d, G.flow_inst_5d, G.earn_beat_streak)
                                      .filter(G.ticker.in_(want[i:i + 300])).all()):
                    if market == "KR" and ff is not None and fi is not None and ff > 0 and fi > 0:
                        ctx["flow"].add(t)
                    if bs is not None and bs >= 3:
                        ctx["beat"].add(t)
    except Exception:
        db.session.rollback()
    try:
        S = D["Snap"]
        for i in range(0, len(want), 300):
            for t, ed, eps in (S.query.with_entities(S.ticker, S.next_earnings_date, S.eps)
                               .filter(S.ticker.in_(want[i:i + 300])).all()):
                if eps is not None:                 # 흑자 True · 적자 False · 이익 자료 없음은 넣지 않음(None)
                    ctx["profit"][t] = eps > 0
                n = earnings_dday(ed, today) if ed else None
                if n is not None:
                    ctx["earn"][t] = n
    except Exception:
        db.session.rollback()
    try:
        E = D.get("Disclosure")
        if E is not None:
            since = datetime.utcnow() - timedelta(days=CAUTION_DAYS)
            ko = {"offering": "유상증자", "insider_sell": "내부자 대량 매도"}
            for i in range(0, len(want), 300):
                for t, cat in (E.query.with_entities(E.ticker, E.category)
                               .filter(E.ticker.in_(want[i:i + 300]), E.category.in_(CAUTION_CATS), E.disclosed_at >= since).all()):
                    ctx["caution"].setdefault(t, set()).add(ko.get(cat, cat))
    except Exception:
        db.session.rollback()
    return ctx


def enrich(d, ctx, sector_of=None):
    """선행지표 가산 · 경고 · 배지 (순수 계산). 주도 테마 +5, 아니면 주도 섹터 +2(약세 테마 종목은 0). base_score = 확정 총점, total_score = 가산 후(상한 100)."""
    t = d["ticker"]
    lead, th = None, ctx.get("themes", {}).get(t.upper())
    if not th and ctx.get("leading") and t.upper() not in ctx.get("weak", ()):
        so = (sector_of or _sector_of)(t)
        if so:
            lead = next((x for x in ctx["leading"] if x["sector"] == so[1]), None)
    bonus = BONUS["leading"] if th else LEAD_SECTOR_BONUS if lead else 0
    flow, beat = t in ctx.get("flow", ()), t in ctx.get("beat", ())
    bonus += BONUS["flow"] if flow else 0
    bonus += BONUS["beat"] if beat else 0
    d["base_score"] = d["total_score"]
    d["bonus"] = bonus
    d["total_score"] = min(100, (d["total_score"] or 0) + bonus)
    d["leading"] = {k: lead[k] for k in ("rank", "name", "ret_pct")} if lead else None
    d["leading_theme"] = {k: th[k] for k in ("rank", "name", "ret20")} if th else None
    d["flow_double"], d["beat"] = flow, beat
    d["profit"] = ctx.get("profit", {}).get(t)
    d["earnings_dday"] = ctx.get("earn", {}).get(t)
    cs = ctx.get("caution", {}).get(t)
    d["caution"] = " · ".join(sorted(cs)) if cs else None
    d["overheated"] = d.get("phase") == "hot"
    d["market_warning"] = None
    if ctx.get("warnings"):
        try:
            import market.kr_warnings as kr_warnings
            d["market_warning"] = kr_warnings.lookup(t, ctx["warnings"])
        except Exception:
            d["market_warning"] = None
    d["badges"] = compose_badges(d)
    return d


def _sector_of(t):
    try:
        import market.market_regime as market_regime
        return market_regime.sector_of(t)
    except Exception:
        return None


def trend_summary(ds):
    """현재 추세(막 진입 + 진행 중) 요약: 평균 수익 · 승률(수익 > 0) · 평균 최고수익. 합계도 같이(시장 합산용).
    50일선 아래로 꺾인 종목은 끝난 추세라 넣지 않는다 (끝난 것까지 보려면 forward_summary)."""
    xs = [d for d in ds if d.get("view_state") == "on" and d.get("view_ret_pct") is not None]
    n = len(xs)
    sr = sum(d["view_ret_pct"] for d in xs)
    sm = sum((d.get("view_mfe_pct") or 0.0) for d in xs)
    wins = sum(1 for d in xs if d["view_ret_pct"] > 0)
    return {"count": n, "wins": wins, "sum_ret": round(sr, 4), "sum_mfe": round(sm, 4),
            "avg_ret_pct": round(sr / n, 2) if n else None, "win_rate": round(wins / n * 100, 1) if n else None,
            "avg_mfe_pct": round(sm / n, 2) if n else None}


def merge_summary(parts):
    n = sum(p["count"] for p in parts)
    sr, sm, w = sum(p["sum_ret"] for p in parts), sum(p["sum_mfe"] for p in parts), sum(p["wins"] for p in parts)
    return {"count": n, "wins": w, "sum_ret": round(sr, 4), "sum_mfe": round(sm, 4),
            "avg_ret_pct": round(sr / n, 2) if n else None, "win_rate": round(w / n * 100, 1) if n else None,
            "avg_mfe_pct": round(sm / n, 2) if n else None}


def state_counts(ds):
    """전체 · 추세 3상태(예전 이름, 호환용) · 화면 상태 4칸(겹치지 않음)."""
    out = {"all": len(ds)}
    for k in STATES:
        out[k] = sum(1 for d in ds if d.get("trend_state") == k)
    for k in VIEW_TABS:
        out[k] = sum(1 for d in ds if view_tab(d) == k)
    return out


def sort_key(sort):
    """score: 점수순(_rank) · early: 돌파 전 → 추세 경과일 짧은 순 · return: 추세 수익률 높은 순
    · rs: RS 주도주순(시장별 순위 백분위 낮은 순 — 한국 · 미국을 같이 볼 때도 공정하게, 순위 없음은 뒤)."""
    if sort == "rs":
        return lambda d: (d.get("rs_pct") is None, d.get("rs_pct") if d.get("rs_pct") is not None else 0,
                          d.get("rs_rank") or 0, -(d["total_score"] or 0))
    if sort == "early":
        return lambda d: ({"pre": 0, "on": 1, "broken": 2}.get(d.get("view_state"), 3),
                          d.get("view_days") if d.get("view_days") is not None else 0, -(d["total_score"] or 0))
    if sort == "return":
        return lambda d: (d.get("view_ret_pct") is None, -(d.get("view_ret_pct") or 0), -(d["total_score"] or 0))
    return _rank


# ── 신호 전진(Forward) 검증: 포착 → 익일 시가 체결 → 매일 종가 · MFE · MAE → 청산 (장 마감 배치에 동기 흡수) ──
SIG_TYPES = ("turning_up", "uptrend", "setup_60")
# 왕복 거래비용 % (수익률에서 차감). sa-v230(B12): 봇 기준(bot_engine.fee_split)과 맞춤 — 한국 개별주 0.115+0.315 · 한국 ETF
# 0.115+0.115 · 미국 0.20+0.20. 포착일이 SIG_FEE_V2_SINCE 이전인 기록은 pending · open 이어도 예전 비용을 계속 쓴다
# (같은 기록의 수익률이 배포일에 갑자기 바뀌지 않게). 요약은 avg_ret_pct(적용 비용) 와 avg_ret_pct_v2_fee(전부 신기준 환산)를 함께 준다.
SIG_FEE_LEGACY = {"KR": 0.25, "US": 0.10}
SIG_FEE = {"KR": 0.43, "US": 0.40}
SIG_FEE_KR_ETF = 0.23
SIG_FEE_V2_SINCE = date(2026, 12, 13)
SIG_META_PREFIX = "trend_sig_meta:"      # 월별 AiCache (use_mem=False): {log.id: {fee_pct, bm_ret_pct, excess_ret_pct, bm_end_date, score_parts}}
SIG_META_TTL = 365 * 86400
BM_SYMBOL = {"KR": "^KS11", "US": "^GSPC"}
BM_LOOKBACK_DAYS = 180                    # 지수 초과수익 계산 대상: 포착일 최근 180일
BM_MAX_GAP_DAYS = 5                       # 진입일 · 종료일 이하 가장 가까운 지수 종가가 이보다 멀면 계산 안 함
# 청산 규칙 (sa-v285): 포착일이 SIG_MA50_SINCE 이후면 종가 < 50일선(ma50_break) 하나 — 추세 탭 '꺾임' · 종목 상세 매도선과 같은 기준.
# 그 전에 포착한 기록은 pending · open 이어도 예전 규칙을 끝까지 쓴다: 종가 < 20일선(ma20_break) 또는 MFE +15% 뒤 고점 대비 -10%(trail_10pct).
# 이미 closed 된 기록은 다시 계산하지 않으므로 그대로 남는다.
SIG_EXIT_MA = 50
SIG_MA50_SINCE = date(2026, 12, 26)
SIG_EXIT_MA_LEGACY = 20
SIG_TRAIL_TRIGGER = 0.15
SIG_TRAIL_STOP = 0.10
SIG_UPTREND_MAX_DAYS = 3             # 상승 지속은 초입(추세 경과 3거래일 이하)만 신호
SIG_PENDING_MAX_BARS = 5             # 포착 뒤 5거래일 동안 유효 시가가 없으면 기록 정리
SIG_PENDING_MAX_DAYS = 14            # 일봉 자체가 안 들어오는(유니버스 이탈 등) 체결 대기 기록 정리 (달력일)


def _bar_date(ix):
    return ix.date() if hasattr(ix, "date") else ix


def _pos(v):
    """양수 실수만 (NaN · 0 · 음수 · 변환 실패 → None)."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f and f > 0 else None


def _as_day(v):
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


def _is_kr_etf(ticker, name=None):
    """봇과 같은 한국 ETF 판별(bot_engine.is_kr_etf 읽기만, 수정 없음). 불러오기 실패면 개별주로 본다."""
    try:
        import bots.bot_engine as bot_engine
        return bool(bot_engine.is_kr_etf(ticker, name))
    except Exception:
        return False


def _sig_fee_for(market, ticker=None, name=None, signal_date=None):
    """기록 1건에 적용하는 왕복 비용 %. 포착일이 신기준일 이전이면 예전 비용, 아니면(또는 날짜 없음) 신기준(한국 ETF 0.23)."""
    sd = _as_day(signal_date)
    if sd is not None and sd < SIG_FEE_V2_SINCE:
        return SIG_FEE_LEGACY.get(market, 0.0)
    if market == "KR" and ticker and _is_kr_etf(ticker, name):
        return SIG_FEE_KR_ETF
    return SIG_FEE.get(market, 0.0)


def _exit_ma_for(signal_date):
    """기록 1건의 매도선 이동평균 일수: 새 기준일 이후 포착 50 · 그 전 20 (_sig_fee_for 와 같은 날짜 분기, 날짜 없음은 새 기준)."""
    sd = _as_day(signal_date)
    return SIG_EXIT_MA_LEGACY if sd is not None and sd < SIG_MA50_SINCE else SIG_EXIT_MA


def _meta_key(month):
    return f"{SIG_META_PREFIX}{month}"


def _month_of(d):
    d = _as_day(d)
    return d.strftime("%Y-%m") if d else None


def _meta_get(month):
    """월별 메타 1개 (DB 만 · use_mem=False — 메모리 LRU 에 올리지 않음). 없거나 실패면 {}."""
    c = D.get("ai_cache")
    if c is None or not month:
        return {}
    try:
        hit = c.get(_meta_key(month), use_mem=False)
        v = hit[0] if hit else None
        return dict(v) if isinstance(v, dict) else {}
    except Exception as e:
        log(f"전진 검증 메타 읽기 실패 {month}: {e}")
        return {}


def _meta_merge(month, updates):
    """월별 메타에 {id: {필드}} 를 항목 단위로 병합 저장 (use_mem=False)."""
    c = D.get("ai_cache")
    if c is None or not month or not updates:
        return False
    cur = _meta_get(month)
    for k, v in updates.items():
        e = dict(cur.get(str(k)) or {})
        e.update(v)
        cur[str(k)] = e
    try:
        c.put(_meta_key(month), None, "trend_sig_meta", cur, ttl_seconds=SIG_META_TTL, use_mem=False)
        return True
    except Exception as e:
        log(f"전진 검증 메타 저장 실패 {month}: {e}")
        return False


def _meta_for(rows):
    """기록들이 속한 달의 메타만 읽어 {str(id): 엔트리} 로 합침 (조회 때 외부 호출 0)."""
    out = {}
    for m in sorted({_month_of(r.signal_date) for r in rows if r.signal_date} - {None}):
        out.update(_meta_get(m))
    return out


def _applied_fee(r, meta=None):
    m = (meta or {}).get(str(r.id)) or {}
    f = m.get("fee_pct")
    return float(f) if isinstance(f, (int, float)) else _sig_fee_for(r.market, r.ticker, r.name, r.signal_date)


def _v2_ret(r, meta=None):
    """적용 비용 대신 신기준 비용으로 환산한 수익률 (구기준 기록: 한국 -0.18%p · 미국 -0.30%p)."""
    ret = _log_ret(r)
    if ret is None:
        return None
    return ret + _applied_fee(r, meta) - _sig_fee_for(r.market, r.ticker, r.name, None)


def valid_result(x, floor):
    """score_df 결과(dict)로 본 유효 셋업: 확정 총점 60↑ · 최소 거래대금 · 종가 > MA60 (선행지표 가산 전 — 배치는 DB 조인 없이)."""
    if (x.get("total_score") or 0) < VALID_SCORE:
        return False
    t = x.get("turnover20") or ((x.get("price") or 0) * (x.get("avg_volume20") or 0)) or None
    if t is None or t < floor:
        return False
    ma60 = x.get("ma60")
    return ma60 is None or (x.get("price") is not None and x["price"] > ma60)


def signal_types_of(x, floor):
    """이번 장 마감 결과 1건이 해당하는 전진 검증 신호 종류."""
    out = []
    st = x.get("trend_state")
    if st == "turning_up":
        out.append("turning_up")
    if st == "uptrend" and x.get("trend_days") is not None and x["trend_days"] <= SIG_UPTREND_MAX_DAYS:
        out.append("uptrend")
    if valid_result(x, floor):
        out.append("setup_60")
    return out


def track_log(r, df, market):
    """기록 1건을 일봉 df 로 다시 계산 (멱등 — 매번 체결일부터 다시 훑는다). 반환: 'pending' | 'open' | 'closed' | 'drop'.
    pending → 포착일 다음 첫 유효 시가로 체결. open → 체결일부터 봉마다 MFE(고가) · MAE(저가) 갱신,
    종가 기준 청산: 종가 < 50일선(ma50_break). SIG_MA50_SINCE 전에 포착한 기록만 예전 규칙 — 종가 < 20일선(ma20_break) 또는
    체결 이후 최고가가 +15% 이상이었고 종가 ≤ 최고가 × 0.90(trail_10pct).
    수익률은 왕복 비용 차감 후. closed 기록은 부르지 않는다(update_signal_logs 가 pending · open 만)."""
    if df is None or len(df) == 0:
        return r.status
    dates = [_bar_date(i) for i in df.index]
    if r.status == "pending":
        after = [k for k, d in enumerate(dates) if d > r.signal_date]
        hit = None
        for k in after[:SIG_PENDING_MAX_BARS]:
            o = _pos(df["Open"].iloc[k])
            if o:
                hit, price = k, o
                break
        if hit is None:
            return "drop" if len(after) >= SIG_PENDING_MAX_BARS else "pending"
        r.entry_date, r.entry_price, r.status = dates[hit], price, "open"
    if r.entry_date not in dates or not _pos(r.entry_price):
        return r.status
    k0 = dates.index(r.entry_date)
    e = float(r.entry_price)
    fee = _sig_fee_for(market, r.ticker, r.name, r.signal_date)
    exit_ma = _exit_ma_for(r.signal_date)
    if exit_ma == SIG_EXIT_MA_LEGACY:
        ma = df["Close"].rolling(exit_ma).mean()
        ma_at = lambda k: ma.iloc[k]
    else:                                                   # 화면용 상태의 '꺾임'과 같은 식(_ma50) — 종가가 빈 날은 빼고 50개
        seen = df["Close"].notna().cumsum().to_numpy()
        closes = df["Close"].dropna().to_numpy(dtype=float)
        ma_at = lambda k: _ma50(closes[:seen[k]])
    hi = lo = last = None
    n = 0
    exit_ = None
    for k in range(k0, len(df)):
        c = _pos(df["Close"].iloc[k])
        if c is None:
            continue
        h = _pos(df["High"].iloc[k]) or c
        lw = _pos(df["Low"].iloc[k]) or c
        hi = h if hi is None else max(hi, h)
        lo = lw if lo is None else min(lo, lw)
        n += 1
        last = (dates[k], c)
        m = ma_at(k)
        reason = None
        if m is not None and m == m and c < m:
            reason = f"ma{exit_ma}_break"
        elif exit_ma == SIG_EXIT_MA_LEGACY and round(hi / e - 1, 10) >= SIG_TRAIL_TRIGGER and round(c / hi, 10) <= 1 - SIG_TRAIL_STOP:
            reason = "trail_10pct"
        if reason:
            exit_ = (dates[k], c, reason)
            break
    if not n:
        return r.status
    net = lambda p: round((p / e - 1) * 100 - fee, 2)
    r.hold_days = n
    r.mfe_pct = round((hi / e - 1) * 100, 2)
    r.mae_pct = round((lo / e - 1) * 100, 2)
    r.current_price, r.current_ret_pct = last[1], net(last[1])
    if exit_:
        r.status = "closed"
        r.exit_date, r.exit_price, r.exit_reason = exit_
        r.final_ret_pct = net(exit_[1])
    else:
        r.status = "open"
        r.exit_date = r.exit_price = r.exit_reason = r.final_ret_pct = None
    return r.status


def trend_state_map(market):
    """AI 봇 연동용: {ticker: (trend_state, trend_days)} — 상태가 있는 종목만 (DB 1회, 외부 호출 0)."""
    M = D.get("Model")
    if M is None:
        return {}
    rows = (M.query.with_entities(M.ticker, M.trend_state, M.trend_days)
            .filter(M.market == market, M.trend_state.isnot(None)).all())
    return {t: (s, d) for t, s, d in rows}


def rs_map(market):
    """v2 봇(B2 주도주 · B5 위성 · B4 쌍)용: {ticker: {rs_rank, rs_pct, rs_score, high20, ma20}} — RS 순위가 있는 종목만
    (DB 1회, 외부 호출 0). 장 마감 배치 on_batch 가 방금 저장한 순위를 그대로 읽는다."""
    M = D.get("Model")
    if M is None:
        return {}
    rows = (M.query.with_entities(M.ticker, M.rs_rank, M.rs_pct, M.rs_score, M.high20, M.ma20)
            .filter(M.market == market, M.rs_rank.isnot(None)).all())
    return {t: {"rs_rank": r, "rs_pct": p, "rs_score": s, "high20": h, "ma20": m} for t, r, p, s, h, m in rows}


# ── sa-v232 D3: 한국 Skip-5 RS 섀도우 (기존 rs_score · rs_rank 무변경, 비교 기록만) ──────────────
RS_SHADOW_KEY = "trend_rs_shadow:"
RS_SHADOW_TOP = 30
RS_SHADOW_DAYS = 90          # 최근 90거래일(배치 날짜) 롤링


def rs_shadow_snapshot(results, data, floor):
    """거래대금 하한 통과 종목 중 기존 rs_score 상위 30 ∪ Skip-5 RS 상위 30 → {ticker: [close, rs, rs_rank, s5, s5_rank]}.
    순위는 각 풀 안 1..N 이고 30 밖이면 None. 합집합 티커는 1번만 저장."""
    pool = [x for x in results if (result_turnover(x) or 0) >= floor]
    rs_pool = sorted((x for x in pool if x.get("rs_score") is not None), key=lambda x: (-x["rs_score"], x["ticker"]))
    s5 = {}
    for x in pool:
        df = data.get(x["ticker"])
        if df is None or "Close" not in getattr(df, "columns", ()):
            continue
        v = trends_scanner.rs_score_skip5_of(df["Close"])
        if v is not None:
            s5[x["ticker"]] = v
    s5_pool = sorted(s5.items(), key=lambda kv: (-kv[1], kv[0]))
    rs_rank = {x["ticker"]: i for i, x in enumerate(rs_pool[:RS_SHADOW_TOP], 1)}
    s5_rank = {t: i for i, (t, _) in enumerate(s5_pool[:RS_SHADOW_TOP], 1)}
    by_t = {x["ticker"]: x for x in pool}
    items = {}
    for t in list(rs_rank) + [t for t in s5_rank if t not in rs_rank]:
        x = by_t.get(t) or {}
        px = x.get("price")
        items[t] = [round(float(px), 4) if px is not None else None, x.get("rs_score"), rs_rank.get(t), s5.get(t), s5_rank.get(t)]
    return items


def record_rs_shadow(market, data, results, today=None):
    """AiCache trend_rs_shadow:{시장} (use_mem=False) 에 날짜별 [{d, items}] — 같은 날은 덮어쓰고 최근 90개만."""
    c = D.get("ai_cache")
    if c is None or market != "KR" or not results:
        return 0
    items = rs_shadow_snapshot(results, data, bot_risk.min_turnover(market))
    if not items:
        return 0
    if today is None:
        from zoneinfo import ZoneInfo
        today = datetime.now(ZoneInfo("Asia/Seoul")).date()
    d = today.isoformat() if hasattr(today, "isoformat") else str(today)
    key = RS_SHADOW_KEY + market
    try:
        hit = c.get(key, use_mem=False)
        cur = hit[0] if hit and isinstance(hit[0], list) else []
    except Exception:
        cur = []
    cur = [e for e in cur if isinstance(e, dict) and e.get("d") != d] + [{"d": d, "items": items}]
    cur.sort(key=lambda e: e["d"])
    cur = cur[-RS_SHADOW_DAYS:]
    c.put(key, None, "trend_rs_shadow", cur, None, 400 * 86400, use_mem=False)
    return len(items)


def update_signal_logs(market, data, results):
    """장 마감 배치 말미(on_batch): 이미 받은 일봉(data)으로 기존 기록 체결 · 갱신 · 청산 → 이번 결과에서 신규 신호 기록.
    같은 (종목, 신호 종류)의 pending · open 기록이 있으면 새로 만들지 않는다 (연속 포착 중복 방지). 외부 호출 0건."""
    L = D.get("LogModel")
    if L is None:
        return {}
    db = D["db"]
    now = datetime.utcnow()
    stat = {"filled": 0, "closed": 0, "dropped": 0, "new": 0}
    fresh = []                                            # (새 기록, 결과) — 커밋 뒤 월별 메타에 점수 구성 · 적용 비용 저장
    try:
        for r in L.query.filter(L.market == market, L.status.in_(("pending", "open"))).all():
            before = r.status
            df = data.get(r.ticker) if data else None
            if df is None or len(df) == 0:
                if before == "pending" and r.signal_date and (market_today(market) - r.signal_date).days > SIG_PENDING_MAX_DAYS:
                    db.session.delete(r)
                    stat["dropped"] += 1
                continue
            res = track_log(r, df, market)
            if res == "drop":
                db.session.delete(r)
                stat["dropped"] += 1
                continue
            r.updated_at = now
            if before == "pending" and res in ("open", "closed"):
                stat["filled"] += 1
            if res == "closed":
                stat["closed"] += 1
        db.session.flush()
        floor = bot_risk.min_turnover(market)
        active = {(t, s) for t, s in L.query.with_entities(L.ticker, L.signal_type)
                  .filter(L.market == market, L.status.in_(("pending", "open"))).all()}
        bases = {x.get("base_date") for x in (results or []) if x.get("base_date")}
        taken = {(t, s, d) for t, s, d in L.query.with_entities(L.ticker, L.signal_type, L.signal_date)
                 .filter(L.market == market, L.signal_date.in_(list(bases))).all()} if bases else set()
        for x in results or []:
            bd = x.get("base_date")
            if not bd:
                continue
            for st in signal_types_of(x, floor):
                if (x["ticker"], st) in active or (x["ticker"], st, bd) in taken:
                    continue
                row = L(ticker=x["ticker"], name=x.get("name"), market=market, signal_type=st, signal_date=bd,
                        status="pending", current_price=x.get("price"), hold_days=0, created_at=now, updated_at=now)
                db.session.add(row)
                fresh.append((row, x))
                active.add((x["ticker"], st))
                stat["new"] += 1
        db.session.flush()                                # id 확보
        db.session.commit()
    except Exception as e:
        log(f"{market} 전진 검증 기록 실패: {e}")
        db.session.rollback()
        stat["error"] = str(e)[:120]
        return stat
    stat["meta"] = _save_new_meta(market, fresh)
    return stat


def score_parts_of(x):
    """신호 포착 시점 점수 구성 스냅샷 (D2)."""
    return {"total": x.get("total_score"), "tech": x.get("tech_score"), "momentum": x.get("momentum_score"),
            "fund": x.get("fund_score"), "rs_score": x.get("rs_score"), "rs_pct": x.get("rs_pct"),
            "trend_state": x.get("trend_state")}


def _save_new_meta(market, fresh):
    """새 기록의 적용 비용 · 점수 구성을 포착 월 메타에 저장. 실패해도 기록 자체는 이미 커밋됨. → 저장한 건수."""
    by = {}
    for row, x in fresh:
        if row.id is None or not row.signal_date:
            continue
        by.setdefault(_month_of(row.signal_date), {})[row.id] = {
            "fee_pct": _sig_fee_for(market, row.ticker, row.name, row.signal_date), "score_parts": score_parts_of(x)}
    n = 0
    for m, ups in by.items():
        if _meta_merge(m, ups):
            n += len(ups)
    return n


def _bm_points(series):
    """[{date, close}] 또는 [(date, close)] → 날짜순 [(date, close)] (양수 종가만)."""
    pts = []
    for p in series or []:
        d, c = (p.get("date"), p.get("close")) if isinstance(p, dict) else (p[0], p[1]) if len(p) >= 2 else (None, None)
        d, c = _as_day(d), _pos(c)
        if d and c:
            pts.append((d, c))
    pts.sort()
    return pts


def _close_on_or_before(pts, d):
    d = _as_day(d)
    best = None
    for pd_, c in pts:
        if pd_ > d:
            break
        best = (pd_, c)
    if best is None or (d - best[0]).days > BM_MAX_GAP_DAYS:
        return None
    return best


def _bm_return(series, entry_date, end_date):
    """지수 수익률 % = 종료일 이하 가장 가까운 종가 ÷ 진입일 이하 가장 가까운 종가 - 1 (각각 최대 5일 안). 못 구하면 None."""
    pts = series if series and isinstance(series[0], tuple) and isinstance(series[0][0], date) else _bm_points(series)
    if not pts or not entry_date or not end_date:
        return None
    a, b = _close_on_or_before(pts, entry_date), _close_on_or_before(pts, end_date)
    if not a or not b or b[0] < a[0]:
        return None
    return round((b[1] / a[1] - 1) * 100, 2)


def update_signal_benchmarks(market, today=None):
    """봇 배치 맨 끝(app._on_roi_batch, on_batch 밖)에서만 호출 — 지수 일봉 1회 조회 후 최근 180일 open · closed 기록의
    지수 수익률 · 초과수익을 월별 메타에 저장. 이미 지수 값이 있는 closed 기록은 건너뜀. 실패는 로그만."""
    L, fb = D.get("LogModel"), D.get("fetch_benchmark")
    if L is None or not callable(fb) or D.get("ai_cache") is None or market not in BM_SYMBOL:
        return {"skipped": "no_deps"}
    try:
        pts = _bm_points(fb(BM_SYMBOL[market], lookback_days=400))
    except Exception as e:
        log(f"{market} 지수 벤치마크 조회 실패: {e}")
        return {"skipped": "fetch_error"}
    if not pts:
        log(f"{market} 지수 벤치마크 비어 있음")
        return {"skipped": "empty"}
    since = (today or market_today(market)) - timedelta(days=BM_LOOKBACK_DAYS)
    rows = (L.query.filter(L.market == market, L.status.in_(("open", "closed")), L.entry_date.isnot(None),
                           L.signal_date >= since).all())
    meta = _meta_for(rows)
    ups, stat = {}, {"updated": 0, "skipped_closed": 0, "no_bm": 0}
    for r in rows:
        m = meta.get(str(r.id)) or {}
        if r.status == "closed" and m.get("bm_ret_pct") is not None:
            stat["skipped_closed"] += 1
            continue
        end = r.exit_date if r.status == "closed" else pts[-1][0]
        bm = _bm_return(pts, r.entry_date, end)
        if bm is None:
            stat["no_bm"] += 1
            continue
        ret = _log_ret(r)
        ups.setdefault(_month_of(r.signal_date), {})[r.id] = {
            "bm_ret_pct": bm, "excess_ret_pct": round(ret - bm, 2) if ret is not None else None,
            "bm_end_date": _as_day(end).isoformat()}
        stat["updated"] += 1
    for mo, u in ups.items():
        _meta_merge(mo, u)
    return stat


def _log_ret(r):
    return r.final_ret_pct if r.status == "closed" else r.current_ret_pct


def forward_summary_of(rows, meta=None):
    """기록 목록 → 요약 (비용 차감 후 평균 수익 · 승률(> 0) · 평균 MFE · MAE + 신호 종류별). 합계도 같이 (시장 합산용).
    meta(월별 메타 {id: …}, 없으면 DB 에서 읽음): 신기준 비용 환산 평균 · 지수 대비 초과수익(지수 값이 있는 기록만)."""
    if meta is None:
        meta = _meta_for(rows)
    pend = sum(1 for r in rows if r.status == "pending")
    opened = [r for r in rows if r.status == "open"]
    closed = [r for r in rows if r.status == "closed"]
    xs = [r for r in opened + closed if _log_ret(r) is not None]
    n = len(xs)
    sr = sum(_log_ret(r) for r in xs)
    w = sum(1 for r in xs if _log_ret(r) > 0)
    mf = [r.mfe_pct for r in xs if r.mfe_pct is not None]
    ma = [r.mae_pct for r in xs if r.mae_pct is not None]
    by = {}
    for k in SIG_TYPES:
        ks = [r for r in xs if r.signal_type == k]
        kn, ksr, kw = len(ks), sum(_log_ret(r) for r in ks), sum(1 for r in ks if _log_ret(r) > 0)
        by[k] = {"count": kn, "sum_ret": round(ksr, 4), "wins": kw,
                 "avg_ret_pct": round(ksr / kn, 2) if kn else None, "win_rate": round(kw / kn * 100, 1) if kn else None}
    dates = [r.signal_date for r in rows if r.signal_date]
    v2 = [_v2_ret(r, meta) for r in xs]
    sv2 = sum(v for v in v2 if v is not None)
    bm = [(m["bm_ret_pct"], m["excess_ret_pct"]) for m in ((meta.get(str(r.id)) or {}) for r in xs)
          if m.get("bm_ret_pct") is not None and m.get("excess_ret_pct") is not None]
    bn, sb, se = len(bm), sum(b for b, _ in bm), sum(e for _, e in bm)
    ew = sum(1 for _, e in bm if e > 0)
    return {
        "open_count": len(opened), "closed_count": len(closed), "total_count": len(opened) + len(closed), "pending_count": pend,
        "since_date": min(dates).isoformat() if dates else None,
        "count": n, "wins": w, "sum_ret": round(sr, 4), "sum_mfe": round(sum(mf), 4), "n_mfe": len(mf),
        "sum_mae": round(sum(ma), 4), "n_mae": len(ma),
        "avg_ret_pct": round(sr / n, 2) if n else None, "win_rate": round(w / n * 100, 1) if n else None,
        "avg_mfe_pct": round(sum(mf) / len(mf), 2) if mf else None, "avg_mae_pct": round(sum(ma) / len(ma), 2) if ma else None,
        "by_signal_type": by,
        **_bm_fields(n, sv2, bn, sb, se, ew),
    }


def _bm_fields(n, sv2, bn, sb, se, ew):
    return {"sum_ret_v2_fee": round(sv2, 4), "avg_ret_pct_v2_fee": round(sv2 / n, 2) if n else None,
            "bm_paired_count": bn, "sum_bm_ret": round(sb, 4), "sum_excess_ret": round(se, 4), "excess_wins": ew,
            "avg_bm_ret_pct": round(sb / bn, 2) if bn else None, "avg_excess_ret_pct": round(se / bn, 2) if bn else None,
            "excess_win_rate": round(ew / bn * 100, 1) if bn else None}


def merge_forward(parts):
    """시장별 forward_summary 합산."""
    parts = [p for p in parts if p]
    g = lambda k: sum(p.get(k) or 0 for p in parts)
    n, sr, w = g("count"), g("sum_ret"), g("wins")
    nf, nm = g("n_mfe"), g("n_mae")
    since = [p["since_date"] for p in parts if p.get("since_date")]
    by = {}
    for k in SIG_TYPES:
        bs = [(p.get("by_signal_type") or {}).get(k) or {} for p in parts]
        kn, ksr, kw = sum(b.get("count") or 0 for b in bs), sum(b.get("sum_ret") or 0 for b in bs), sum(b.get("wins") or 0 for b in bs)
        by[k] = {"count": kn, "sum_ret": round(ksr, 4), "wins": kw,
                 "avg_ret_pct": round(ksr / kn, 2) if kn else None, "win_rate": round(kw / kn * 100, 1) if kn else None}
    return {
        "open_count": g("open_count"), "closed_count": g("closed_count"), "total_count": g("total_count"),
        "pending_count": g("pending_count"), "since_date": min(since) if since else None,
        "count": n, "wins": w, "sum_ret": round(sr, 4), "sum_mfe": round(g("sum_mfe"), 4), "n_mfe": nf,
        "sum_mae": round(g("sum_mae"), 4), "n_mae": nm,
        "avg_ret_pct": round(sr / n, 2) if n else None, "win_rate": round(w / n * 100, 1) if n else None,
        "avg_mfe_pct": round(g("sum_mfe") / nf, 2) if nf else None, "avg_mae_pct": round(g("sum_mae") / nm, 2) if nm else None,
        "by_signal_type": by,
        **_bm_fields(n, g("sum_ret_v2_fee"), g("bm_paired_count"), g("sum_bm_ret"), g("sum_excess_ret"), g("excess_wins")),
    }


def forward_summary(market):
    """시장 1곳 요약 (DB 조회만). 기록 표가 없으면(모델 미연결) None."""
    L = D.get("LogModel")
    if L is None:
        return None
    try:
        return forward_summary_of(L.query.filter(L.market == market).all())
    except Exception as e:
        log(f"{market} 전진 검증 요약 실패: {e}")
        D["db"].session.rollback()
        return None


def log_dict(r, meta=None):
    d = lambda v: v.isoformat() if v else None
    m = (meta or {}).get(str(r.id)) or {}
    return {"fee_pct": _applied_fee(r, meta), "bm_ret_pct": m.get("bm_ret_pct"), "excess_ret_pct": m.get("excess_ret_pct"),
            "bm_end_date": m.get("bm_end_date"), "score_parts": m.get("score_parts"),
            "id": r.id, "ticker": r.ticker, "name": r.name, "market": r.market, "signal_type": r.signal_type,
            "signal_date": d(r.signal_date), "status": r.status, "entry_date": d(r.entry_date), "entry_price": r.entry_price,
            "current_price": r.current_price, "current_ret_pct": r.current_ret_pct, "mfe_pct": r.mfe_pct, "mae_pct": r.mae_pct,
            "exit_date": d(r.exit_date), "exit_price": r.exit_price, "exit_reason": r.exit_reason,
            "final_ret_pct": r.final_ret_pct, "hold_days": r.hold_days or 0}


def signal_logs(market="ALL", status="all", limit=50):
    """GET /api/screener/trend-signal-logs → 최근 기록(포착일 최신순) + 요약. DB 조회만."""
    L = D.get("LogModel")
    markets = ["KR", "US"] if market == "ALL" else [market]
    status = status if status in ("pending", "open", "closed") else "all"
    limit = max(1, min(int(limit or 50), 200))
    if L is None:
        return {"market": market, "status": status, "items": [], "summary": None}
    q = L.query.filter(L.market.in_(markets))
    if status != "all":
        q = q.filter(L.status == status)
    rows = q.order_by(L.signal_date.desc(), L.id.desc()).limit(limit).all()
    meta = _meta_for(rows)
    return {"market": market, "status": status, "limit": limit, "items": [log_dict(r, meta) for r in rows],
            "summary": merge_forward([forward_summary(m) for m in markets]),
            "fee_pct": SIG_FEE, "fee_pct_kr_etf": SIG_FEE_KR_ETF, "fee_pct_legacy": SIG_FEE_LEGACY,
            "fee_v2_since": SIG_FEE_V2_SINCE.isoformat(), "rules": {"exit_ma": SIG_EXIT_MA, "exit_ma_since": SIG_MA50_SINCE.isoformat(),
                                          "legacy": {"exit_ma": SIG_EXIT_MA_LEGACY, "trail_trigger_pct": SIG_TRAIL_TRIGGER * 100,
                                                     "trail_stop_pct": SIG_TRAIL_STOP * 100},
                                          "uptrend_max_days": SIG_UPTREND_MAX_DAYS}}


def is_strong(d):
    """pick=strong: 가산 전 점수 60점 이상 + 흑자 (이익 자료 없음 · 적자 제외)."""
    return (d.get("score_base") or 0) >= VALID_SCORE and d.get("profit") is True


def payload(market="ALL", state="all", sort="score", pick="all"):
    """GET /api/trends/setups (= /api/screener/trend-setups) → 시장별 유효 셋업 + 추세 상태가 있는 종목, 상태 개수 · 현재 추세 요약.
    state=all|pre|new|on|broken(화면 상태 · 겹치지 않음) 또는 예전 이름 turning_up|uptrend|turning_down · sort=score|early|return|rs.
    DB 조회만. pick=strong 이면 is_strong 종목만 — 상태별 개수로 자르기 전에 거른다(개수 · 요약도 거른 뒤 기준)."""
    M = D["Model"]
    state = state if state in STATES + VIEW_TABS else "all"
    sort = sort if sort in SORTS else "score"
    strong = pick == "strong"
    markets = ["KR", "US"] if market == "ALL" else [market]
    items, meta = [], {}
    for m in markets:
        q = M.query.filter(M.market == m)
        analyzed = q.count()
        legacy = q.filter((M.total_score >= MIN_SCORE) | (M.live_price > M.pivot)).count()     # 예전 기준 후보 수 (비교용)
        floor = bot_risk.min_turnover(m)
        # 1차(DB): 가산을 다 받아도 60 에 못 미치는 행은 제외 → 방어선 → 선행지표 가산 → 최종 총점 60↑ 만
        rows = [r for r in q.filter(M.total_score >= VALID_SCORE - MAX_BONUS).all() if passes_floor(r, floor)]
        # 추세 상태가 있으면 최소 거래대금만 통과해도 포함 (꺾인 종목은 60일선 아래일 수 있음)
        srows = []
        if hasattr(M, "trend_state"):
            seen = {r.ticker for r in rows}
            has = M.trend_state.in_(STATES)
            if hasattr(M, "view_state"):
                has = has | M.view_state.in_(VIEW_STATES)
            for r in q.filter(has).all():
                t_ = turnover_of(r)
                if t_ is not None and t_ >= floor and r.ticker not in seen:
                    srows.append(r)
        ctx = _context(m, [r.ticker for r in rows] + [r.ticker for r in srows], market_today(m))
        ds = [d for d in (enrich(item_dict(r), ctx) for r in rows) if (d["total_score"] or 0) >= VALID_SCORE]
        ds.sort(key=_rank)
        valid_t = {d["ticker"] for d in ds}
        sds = [enrich(item_dict(r), ctx) for r in rows if r.ticker not in valid_t
               and (getattr(r, "trend_state", None) in STATES or getattr(r, "view_state", None) in VIEW_STATES)]
        sds += [enrich(item_dict(r), ctx) for r in srows]
        if strong:
            ds, sds = [d for d in ds if is_strong(d)], [d for d in sds if is_strong(d)]
        everything = ds + sds                                   # 상태 집계 · 요약은 표시 개수 제한 전 전체 기준
        newest = M.query.filter(M.market == m).order_by(M.computed_at.desc()).first()
        lives = [d["live_at"] for d in ds if d["live_at"]]
        summ = trend_summary(everything)
        meta[m] = {
            "universe": universe_count(m), "analyzed": analyzed, "hits": len(ds), "legacy_hits": legacy,
            "earnings_soon": sum(1 for d in ds if d.get("earnings_dday") is not None),
            "overheated": sum(1 for d in ds if d.get("overheated")),
            "breakouts": sum(1 for d in ds if d["breakout"]),
            "intraday_drops": sum(1 for d in ds if d.get("intraday_drop")),
            "base_date": newest.base_date.isoformat() if newest and newest.base_date else None,
            "computed_at": _iso(newest.computed_at) if newest else None,
            "live_at": max(lives) if lives else None,
            "session_open": session_progress(m) is not None,
            "state_counts": state_counts(everything), "summary": summ,
            "forward_summary": forward_summary(m),
            "regime": regime_of(m),
        }
        # 급락 종목은 맨 뒤 그룹이라 상위 LIST_LIMIT 에서 잘려 사라지지 않게 따로 최대 DROP_LIMIT 개를 뒤에 붙인다
        normal = [d for d in ds if not d.get("intraday_drop")][:LIST_LIMIT]
        drops = [d for d in ds if d.get("intraday_drop")][:DROP_LIMIT]
        shown = {d["ticker"] for d in normal + drops}
        extra = []
        pools = [[d for d in everything if view_tab(d) == k] for k in VIEW_TABS] + [[d for d in everything if d.get("trend_state") == k] for k in STATES]
        for pool in pools:                                       # 상태별 상위 STATE_LIMIT (정렬 기준 그대로) — 상태 칸 전환용
            pool.sort(key=sort_key(sort))
            for d in pool[:STATE_LIMIT]:
                if d["ticker"] not in shown:
                    shown.add(d["ticker"])
                    extra.append(d)
        items.extend(normal + drops + extra)
    if state != "all":
        items = [d for d in items if state in (view_tab(d), d.get("trend_state"))]
    items.sort(key=sort_key(sort))
    st = build_status(market)
    return {
        "market": market, "state": state, "sort": sort, "pick": "strong" if strong else "all", "items": items, "meta": meta,
        "universe": sum(meta[m]["universe"] for m in markets),
        "analyzed": sum(meta[m]["analyzed"] for m in markets),
        "hits": sum(meta[m]["hits"] for m in markets),
        "state_counts": {k: sum(meta[m]["state_counts"][k] for m in markets) for k in ("all",) + STATES + VIEW_TABS},
        "summary": merge_summary([meta[m]["summary"] for m in markets]),
        "forward_summary": merge_forward([meta[m]["forward_summary"] for m in markets]),
        "state_limit": STATE_LIMIT, "regime": {m: meta[m]["regime"] for m in markets},
        "building": st["state"] == "running", "build": st if st["state"] != "idle" else None,
        "min_score": VALID_SCORE, "bonus": {**BONUS, "leading_sector": LEAD_SECTOR_BONUS},
        "cutoff": {"score": VALID_SCORE, "turnover": {"KR": bot_risk.min_turnover("KR"), "US": bot_risk.min_turnover("US")},
                   "above_ma60": True, "perfect_ma20_max": PERFECT_MA20_MAX, "early": [EARLY_MIN, EARLY_MAX]}, "intraday_drop_pct": INTRADAY_DROP_PCT, "refresh_cooldown": REFRESH_COOLDOWN,
    }


# ── 백그라운드 워밍업 ────────────────────────────────────────────────────────────
def _score_key(market):
    return f"trend_score_v{trends_scanner.SCORE_VERSION}:{market}"


def _score_current(market):
    """저장된 점수가 지금 점수 식(SCORE_VERSION)으로 계산된 것인지 (ai_cache 표시, 표시 함수가 없으면 True)."""
    try:
        return bool(D["flag_get"](_score_key(market))) if D.get("flag_get") else True
    except Exception:
        return True


def _mark_score_current(market):
    try:
        if D.get("flag_put"):
            D["flag_put"](_score_key(market))
    except Exception as e:
        log(f"{market} 점수 버전 표시 저장 실패: {e}")


def _state_key(market):
    return f"trend_state_v1:{market}"


def _mark_state_filled(market):
    try:
        if D.get("flag_put"):
            D["flag_put"](_state_key(market))
    except Exception as e:
        log(f"{market} 추세 상태 채움 표시 저장 실패: {e}")


def _state_missing(market):
    """배포 직후: 추세 3상태를 한 번도 채운 적 없고(ai_cache 표시 없음) 기존 행의 trend_state 가 모두 비었으면 True."""
    M = D["Model"]
    if not hasattr(M, "trend_state"):
        return False
    try:
        if D.get("flag_get") and D["flag_get"](_state_key(market)):
            return False
    except Exception:
        return False
    return M.query.filter(M.market == market, M.trend_state.isnot(None)).count() == 0


def _view_key(market):
    return f"trend_view_v1:{market}"


def _mark_view_filled(market):
    try:
        if D.get("flag_put"):
            D["flag_put"](_view_key(market))
    except Exception as e:
        log(f"{market} 화면용 추세 채움 표시 저장 실패: {e}")


def _view_missing(market):
    """배포 직후: 50일선 · 화면용 상태를 시장 전체로 채운 적이 없으면 True (ai_cache 표시 없음 + ma50 이 절반 미만).
    0건만 보지 않는 이유: 재시작 때 스크리너 워밍업(fill_defense)이 일부 종목의 ma50 만 먼저 채울 수 있다."""
    M = D["Model"]
    if not hasattr(M, "ma50"):
        return False
    try:
        if D.get("flag_get") and D["flag_get"](_view_key(market)):
            return False
    except Exception:
        return False
    q = M.query.filter(M.market == market)
    return q.filter(M.ma50.isnot(None)).count() * 2 < q.count()


def _needs_build(market):
    M = D["Model"]
    with D["app"].app_context():
        newest = M.query.filter(M.market == market).order_by(M.base_date.desc()).first()
        if newest is None or newest.base_date is None:
            return True
        if (market_today(market) - newest.base_date) > timedelta(days=5):
            return True
        if _state_missing(market):              # 추세 3상태 컬럼 추가 직후 → 1회 전체 재확정으로 채움
            return True
        if _view_missing(market):               # 50일선 · 화면용 상태 추가 직후 → 1회 전체 재확정으로 채움
            return True
        return not _score_current(market)       # 점수 식이 바뀐 뒤 처음 시작 → 1회 전체 재확정


def _warm():
    time.sleep(70)                      # 스크리너·섹터맵 시작과 겹치지 않게 조금 늦게
    for m in ("KR", "US"):
        try:
            if _needs_build(m):
                log(f"{m} 셋업 표가 비었거나 오래됨 · 점수 식 변경(v{trends_scanner.SCORE_VERSION}) · 추세 상태/50일선 미채움 → 워밍업")
                if rebuild(m):
                    with D["app"].app_context():
                        _mark_score_current(m)
                        _mark_state_filled(m)
                        _mark_view_filled(m)
        except Exception as e:
            log(f"{m} 워밍업 오류: {e}")


_started = False


def start():
    global _started
    if _started or os.environ.get("TRENDS_SCHEDULER", "1") == "0":
        return
    _started = True
    threading.Thread(target=_warm, daemon=True, name="trends-warm").start()
    log("워밍업 확인 시작 (TRENDS_SCHEDULER=0 으로 끌 수 있음)")
