"""홈 섹터맵 '오늘' 보기 전용 1분 시세 (sa-v275).

· 봇 · 스크리너 · 추세 셋업이 읽는 섹터맵 15분 스냅샷(sector_map)과 공용 시세 캐시(toss_api._PX_CACHE)는 건드리지 않는다.
  받은 가격은 이 모듈 메모리에만 두고, 스냅샷 복사본에 덧씌워 화면으로만 보낸다.
· 화면이 물을 때만(/api/market/sectormap-live) 55초 지난 값을 _BG_EXEC 에서 새로 받는다 — 새 스레드 없음,
  요청은 기다리지 않고 지금 가진 값을 바로 돌려준다. 보는 사람이 없으면 토스 호출 0.
· 토스 호출은 한 번에 200종목(한국 2번 · 미국 3번)씩 1초 간격. 최근 1초 호출이 많으면 봇 · 종목 상세에 양보하고,
  실패하면 60초(연속이면 최대 5분) 쉰다. 야후 · 네이버로 대신 받지 않는다(기존 값 유지).
"""
import logging
import threading
import time
from datetime import datetime, timezone

import market.market_hours as market_hours
import market.sector_map as sector_map
import services.toss_api as toss_api

log = logging.getLogger("sector_live")

TTL = 55                 # 화면은 60초마다 묻는다 → 매번 새로 받게 조금 짧게
BATCH = 200
CALL_TIMEOUT = 3.0
BATCH_GAP = 1.0          # 묶음 사이 간격 (초당 한도 15번 중 1번만 쓰게)
BUSY_CALLS = 8           # 최근 1초 현재가 호출이 이만큼이면 양보
BUSY_WAITS = 3
YIELD_SEC = 20
FAIL_BASE, FAIL_MAX = 60, 300
MIN_COVER = 0.5
BAD_REQUEST = (400, 404, 422)   # 묶음 안의 종목 코드 문제 → 그 묶음만 건너뜀

D = {}                   # submit: _BG_EXEC.submit
_LIVE = {}               # market → {"ts": 받은 시각, "day": 현지 날짜, "prices": {ticker: 가격}}
_BODY = {}               # market → ((스냅샷 updated_at, live ts), 화면용 dict)
_JOB = threading.Lock()  # 한 번에 하나만 받는다
_WAIT = {"until": 0.0, "fails": 0, "why": None}


def init(deps):
    D.update(deps)


def _iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _epoch(iso):
    try:
        return datetime.fromisoformat(str(iso).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def _today(market):
    return str(sector_map._today(market))


def _hold(sec, why, failed=True):
    if failed:
        _WAIT["fails"] += 1
        sec = min(FAIL_MAX, sec * 2 ** (_WAIT["fails"] - 1))
    _WAIT.update(until=time.time() + sec, why=why)
    log.info("[sector_live] %s → %d초 쉼", why, sec)


# ── 받기 (백그라운드) ───────────────────────────────────────────────────────────
def _my_turn():
    """최근 1초에 현재가 호출이 몰려 있으면 1초씩 최대 3번 기다린다. 계속 많으면 False."""
    for i in range(BUSY_WAITS):
        if toss_api.recent_price_calls(1.0) < BUSY_CALLS:
            return True
        if i < BUSY_WAITS - 1:
            time.sleep(1.0)
    return False


def _job(market, tickers, day):
    try:
        prices = {}
        for i in range(0, len(tickers), BATCH):
            if i:
                time.sleep(BATCH_GAP)
            if not _my_turn():
                return _hold(YIELD_SEC, "호출이 몰려 양보", failed=False)
            got = toss_api.get_prices(tickers[i:i + BATCH], timeout=CALL_TIMEOUT)
            if not got and toss_api.last_price_error() not in BAD_REQUEST:
                return _hold(FAIL_BASE, f"토스 응답 없음 ({toss_api.last_price_error() or '시간 초과 · 연결 오류'})")
            prices.update({t: float(v["price"]) for t, v in got.items() if v.get("price")})
        if len(prices) < len(tickers) * MIN_COVER:
            return _hold(FAIL_BASE, f"시세 {len(prices)}/{len(tickers)}종목")
        _LIVE[market] = {"ts": time.time(), "day": day, "prices": prices}
        _WAIT.update(until=0.0, fails=0, why=None)
    except Exception as e:
        _hold(FAIL_BASE, f"오류 {type(e).__name__}")
    finally:
        _JOB.release()


def _fresh(market):
    live = _LIVE.get(market)
    return bool(live and time.time() - live["ts"] < TTL)


def _kick(market, snap):
    """오래됐으면 뒤에서 새로 받기 시작. → 지금 받는 중이면 True (화면이 몇 초 뒤 한 번 더 묻는다)"""
    if _fresh(market) or time.time() < _WAIT["until"] or not toss_api.is_enabled():
        return False
    if not _JOB.acquire(blocking=False):
        return True
    try:
        if _fresh(market):                       # 방금 다른 작업이 끝낸 경우
            _JOB.release()
            return False
        tickers = [m["ticker"] for g in snap["groups"] for m in g["members"]]
        D["submit"](_job, market, tickers, _today(market))
        return True
    except Exception as e:
        _JOB.release()
        log.warning("[sector_live] 시작 실패: %s", e)
        return False


# ── 덧씌우기 ───────────────────────────────────────────────────────────────────
def _prev_close(m, today, prev_day):
    """전일 종가 — sector_map.fetch_toss 와 같은 순서(오늘 봉의 prev_close → 역산 → 직전 거래일 봉의 가격). 모르면 None."""
    px, d = m.get("price"), m.get("date")
    if not px:
        return None
    if d == today:
        if m.get("prev_close"):
            return m["prev_close"]
        return px / (1 + m["change_pct"] / 100) if m.get("change_pct") is not None else None
    return px if d == prev_day else None


def overlay(market, snap, live):
    """스냅샷 + 1분 가격 → 화면에 필요한 값만. 스냅샷은 고치지 않는다.
    집계는 15분 갱신과 같은 sector_map.aggregate(시총도 가격만큼 조정) — 칸 크기는 화면이 스냅샷 시총을 그대로 쓴다."""
    today = live["day"]
    prev_day = str(market_hours.prev_trading_day(market, datetime.strptime(today, "%Y-%m-%d").date()))
    rows, members = [], {}
    for g in snap["groups"]:
        for m in g["members"]:
            r = dict(m)
            p, prev = live["prices"].get(m["ticker"]), _prev_close(m, today, prev_day)
            if p and prev:
                r["price"] = round(p, 2) if market == "US" else p
                r["change_pct"] = round((p / prev - 1) * 100, 2)
                if m.get("market_cap"):
                    r["market_cap"] = m["market_cap"] * p / m["price"]
                members[m["ticker"]] = [r["price"], r["change_pct"]]
            rows.append(r)
    groups = sector_map.aggregate(rows, sector_map.universe()["sectors"][market])
    cnt = lambda k: sum(g[k] for g in groups)
    return {"updated_at": _iso(live["ts"]),
            "advancing_count": cnt("advancing_count"), "declining_count": cnt("declining_count"),
            "unchanged_count": cnt("unchanged_count"),
            "groups": {g["key"]: [g["change_pct"], g["advancing_count"], g["declining_count"], g["unchanged_count"]] for g in groups},
            "members": members}


def payload(market):
    """→ {market, market_open, snap_updated_at, refreshing, live}. 외부 호출을 기다리지 않는다.
    live 는 오늘 받은 값이 스냅샷보다 새것일 때만. 오늘 첫 스냅샷이 나오기 전(개장 직후 몇 분)에는 전일 종가 기준이 없어 비운다."""
    snap = sector_map.get(market)
    is_open = market_hours.is_market_open(market)
    out = {"market": market, "market_open": is_open, "snap_updated_at": (snap or {}).get("updated_at"),
           "refreshing": False, "live": None}
    if not snap or snap.get("data_date") != _today(market):
        return out
    if is_open:
        out["refreshing"] = _kick(market, snap)
    live = _LIVE.get(market)
    if live and live["day"] == snap["data_date"] and live["ts"] > _epoch(snap["updated_at"]):
        key = (snap["updated_at"], live["ts"])
        hit = _BODY.get(market)
        if not hit or hit[0] != key:
            hit = _BODY[market] = (key, overlay(market, snap, live))
        out["live"] = hit[1]
    return out


def status():
    """/api/debug/toss 진단용."""
    left = round(_WAIT["until"] - time.time())
    return {"live": {m: {"updated_at": _iso(v["ts"]), "count": len(v["prices"])} for m, v in _LIVE.items()},
            "wait_sec": max(0, left), "fails": _WAIT["fails"], "why": _WAIT["why"]}
