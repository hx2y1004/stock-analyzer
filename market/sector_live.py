"""홈 섹터맵 '오늘' 보기 전용 1분 시세 (sa-v275).

· 봇 · 스크리너 · 추세 셋업이 읽는 섹터맵 15분 스냅샷(sector_map)과 공용 시세 캐시(toss_api._PX_CACHE)는 건드리지 않는다.
  받은 가격은 이 모듈 메모리에만 두고, 스냅샷 복사본에 덧씌워 화면으로만 보낸다.
· 화면이 물을 때만(/api/market/sectormap-live) 55초 지난 값을 _BG_EXEC 에서 새로 받는다 — 새 스레드 없음,
  요청은 기다리지 않고 지금 가진 값을 바로 돌려준다. 보는 사람이 없으면 토스 호출 0.
· 토스 호출은 한 번에 200종목(한국 2번 · 미국 3번)씩 1초 간격. 최근 1초 호출이 많으면 봇 · 종목 상세에 양보하고,
  실패하면 60초(연속이면 최대 5분) 쉰다. 야후 · 네이버로 대신 받지 않는다(기존 값 유지).
· 섹터를 눌러 연 창만 약 3초마다(sa-v277, ?sector=): 최근 8초 안에 본 섹터들을 한 작업으로 모아 받는다 —
  몇 명이 보든 호출은 초당 1번 이하, 받은 값은 _SEC 에만 둔다. 지도(1분)와 쉬는 시간(_WAIT)은 같이 쓴다.
· 개장 직후 오늘 첫 스냅샷(7분)이 나오기 전에는 직전 거래일 '마감' 스냅샷의 종가를 전일 종가로 써서 바로 덧씌운다(_base_of).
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
SEC_EVERY = 2.7          # 섹터 창: 화면은 '묻기 → 1초 뒤 새 값 가져가기 → 2초 쉼' 으로 약 3초마다 → 매번 새로 받게 조금 짧게
SEC_WATCH = 8            # 이 안에 물어본 섹터만 받는다 (창을 닫으면 저절로 멈춤)
SEC_FRESH = 4
SEC_FAIL = 15
SEC_BAD_WAIT = 60
OPEN_RATIO = {"KR": (0.69, 1.31), "US": (0.6, 1.6)}   # 개장 직후 전일 종가 대비가 이 밖이면 액면분할 등으로 기준이 다른 것 → 등락률을 비움

D = {}                   # submit: _BG_EXEC.submit
_LIVE = {}               # market → {"ts": 받은 시각, "day": 현지 날짜, "prices": {ticker: 가격}}
_BODY = {}               # market → ((스냅샷 updated_at, live ts), 화면용 dict)
_JOB = threading.Lock()  # 한 번에 하나만 받는다
_WAIT = {"until": 0.0, "fails": 0, "why": None}
_SEEN = {}               # (market, 섹터) → 창에서 마지막으로 물어본 시각 (섹터 수만큼만 생김)
_SEC = {}                # (market, 섹터) → _LIVE 와 같은 모양, 그 섹터 종목만
_SEC_JOB = threading.Lock()
_SEC_NEXT = {"at": 0.0}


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
def _base_of(market, snap, is_open):
    """덧씌울 기준 → 'today' 오늘 스냅샷 · 'prev' 개장 뒤 오늘 첫 스냅샷이 나오기 전, 직전 거래일의 마감 종가 스냅샷 · None 기준 없음.
    장중 스냅샷이나 마감 전에 만든 것은 종가가 아니라서 'prev' 로 쓰지 않는다."""
    if not snap:
        return None
    today = sector_map._today(market)
    if snap.get("data_date") == str(today):
        return "today"
    prev = market_hours.prev_trading_day(market, today)
    if not is_open or snap.get("reason") != "close" or snap.get("data_date") != str(prev):
        return None
    ch, cm = market_hours.session_window(market, prev)[1]
    closed = datetime(prev.year, prev.month, prev.day, ch, cm, tzinfo=sector_map._tz(market))
    return "prev" if _epoch(snap["updated_at"]) >= closed.timestamp() else None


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


def overlay(market, snap, live, base="today"):
    """스냅샷 + 1분 가격 → 화면에 필요한 값만. 스냅샷은 고치지 않는다.
    집계는 15분 갱신과 같은 sector_map.aggregate(시총도 가격만큼 조정) — 칸 크기는 화면이 스냅샷 시총을 그대로 쓴다.
    base='prev' 면 스냅샷의 등락률은 어제 것이라, 오늘 등락률을 모르는 종목은 집계에서 빼고 등락률을 비운다(화면 '—').
    어느 섹터든 절반 넘게 모르면 None (어제 값과 오늘 값이 섞여 보이지 않게)."""
    today = live["day"]
    prev_day = str(market_hours.prev_trading_day(market, datetime.strptime(today, "%Y-%m-%d").date()))
    lo, hi = OPEN_RATIO[market]
    rows, members = [], {}
    for g in snap["groups"]:
        unknown = 0
        for m in g["members"]:
            r = dict(m)
            p, prev = live["prices"].get(m["ticker"]), _prev_close(m, today, prev_day)
            if base == "prev" and not (p and prev and lo <= p / prev <= hi):
                members[m["ticker"]] = [m["price"], None]
                unknown += 1
                continue
            if p and prev:
                r["price"] = round(p, 2) if market == "US" else p
                r["change_pct"] = round((p / prev - 1) * 100, 2)
                if m.get("market_cap"):
                    r["market_cap"] = m["market_cap"] * p / m["price"]
                members[m["ticker"]] = [r["price"], r["change_pct"]]
            rows.append(r)
        if unknown * 2 > len(g["members"]):
            return None
    groups = sector_map.aggregate(rows, sector_map.universe()["sectors"][market])
    cnt = lambda k: sum(g[k] for g in groups)
    return {"updated_at": _iso(live["ts"]),
            "advancing_count": cnt("advancing_count"), "declining_count": cnt("declining_count"),
            "unchanged_count": cnt("unchanged_count"),
            "groups": {g["key"]: [g["change_pct"], g["advancing_count"], g["declining_count"], g["unchanged_count"]] for g in groups},
            "members": members}


def payload(market):
    """→ {market, market_open, snap_updated_at, refreshing, live}. 외부 호출을 기다리지 않는다.
    live 는 오늘 받은 값이 스냅샷보다 새것일 때만."""
    snap = sector_map.get(market)
    is_open = market_hours.is_market_open(market)
    base = _base_of(market, snap, is_open)
    out = {"market": market, "market_open": is_open, "snap_updated_at": (snap or {}).get("updated_at"),
           "refreshing": False, "live": None}
    if not base:
        return out
    if is_open:
        out["refreshing"] = _kick(market, snap)
    live = _LIVE.get(market)
    if live and live["day"] == _today(market) and live["ts"] > _epoch(snap["updated_at"]):
        key = (snap["updated_at"], live["ts"])
        hit = _BODY.get(market)
        if not hit or hit[0] != key:
            hit = _BODY[market] = (key, overlay(market, snap, live, base))
        out["live"] = hit[1]
    return out


# ── 섹터 창 3초 시세 (sa-v277) ────────────────────────────────────────────────────
def _watched(market, snap):
    now = time.time()
    return [g for g in snap["groups"] if now - _SEEN.get((market, g["key"]), 0) < SEC_WATCH]


def _pack(groups):
    """섹터를 쪼개지 않고 200종목 이하 묶음으로 → [[섹터, …], …]"""
    out = []
    for g in sorted(groups, key=lambda g: -len(g["members"])):
        n = len(g["members"])
        box = next((b for b in out if b[0] + n <= BATCH), None)
        if box:
            box[0] += n
            box[1].append(g)
        else:
            out.append([n, [g]])
    return [b[1] for b in out]


def _sector_job(market, day):
    try:
        snap = sector_map.get(market)
        packs = _pack(_watched(market, snap))          # 실행 순간 보고 있는 섹터 (그사이 모두 닫았으면 호출 0)
        _SEC_NEXT["at"] = time.time() + max(SEC_EVERY, len(packs) * BATCH_GAP)
        got_any = False
        for i, pack in enumerate(packs):
            if i:
                time.sleep(BATCH_GAP)
            if toss_api.recent_price_calls(1.0) >= BUSY_CALLS:
                return                                 # 봇 · 종목 상세에 양보, 다음 차례에 다시
            got = toss_api.get_prices([m["ticker"] for g in pack for m in g["members"]], timeout=CALL_TIMEOUT)
            if not got and toss_api.last_price_error() not in BAD_REQUEST:
                return _hold(SEC_FAIL, f"섹터 창: 토스 응답 없음 ({toss_api.last_price_error() or '시간 초과 · 연결 오류'})")
            now = time.time()
            for g in pack:
                prices = {m["ticker"]: float(got[m["ticker"]]["price"]) for m in g["members"]
                          if (got.get(m["ticker"]) or {}).get("price")}
                if prices:
                    got_any = True
                    _SEC[(market, g["key"])] = {"ts": now, "day": day, "prices": prices}
        if packs and not got_any:                      # 종목 코드 거절 등 → 창만 1분 쉰다 (지도 1분 갱신은 그대로)
            _SEC_NEXT["at"] = time.time() + SEC_BAD_WAIT
        elif packs and time.time() >= _WAIT["until"]:  # 그사이 지도 쪽이 쉬기 시작했으면 풀지 않는다
            _WAIT.update(until=0.0, fails=0, why=None)
    except Exception as e:
        _hold(SEC_FAIL, f"섹터 창: 오류 {type(e).__name__}")
    finally:
        _SEC_JOB.release()


def _sector_kick(market, fresh):
    """차례가 됐으면 뒤에서 받기 시작. → 1초쯤 뒤 새 값이 있을 것 같으면 True (쉬는 중 · 토스 꺼짐이면 False)"""
    if time.time() < _WAIT["until"] or not toss_api.is_enabled():
        return False
    wait = _SEC_NEXT["at"] - time.time()
    if _SEC_JOB.locked():
        return True
    if wait > 0:                                       # 방금 받음: 이 섹터 값이 있으면 됐고, 막 연 섹터면 다음 차례를 기다린다
        return not fresh and wait < 5
    if _SEC_JOB.acquire(blocking=False):
        try:
            D["submit"](_sector_job, market, _today(market))
        except Exception as e:
            _SEC_JOB.release()
            log.warning("[sector_live] 섹터 창 시작 실패: %s", e)
            return False
    return True


def sector_payload(market, key, at=None):
    """섹터 창 하나 → {market, sector, market_open, refreshing, live: {updated_at, group, members}}. 외부 호출을 기다리지 않는다.
    refreshing = 곧 새 값이 나온다(화면이 1초 뒤 다시 묻는다). 3초 값과 1분 값 중 새것을 쓰고 빠진 종목은 1분 값으로 채운다.
    at = 화면이 이미 가진 값의 시각 — 그대로면 live 를 비워 응답을 줄인다."""
    snap, is_open = sector_map.get(market), market_hours.is_market_open(market)
    out = {"market": market, "sector": key, "market_open": is_open, "refreshing": False, "live": None}
    g = next((x for x in (snap or {}).get("groups") or [] if x["key"] == key), None)
    base = _base_of(market, snap, is_open)
    if not g or not base:
        return out
    mine = _SEC.get((market, key))
    if is_open:
        _SEEN[(market, key)] = time.time()
        out["refreshing"] = _sector_kick(market, bool(mine and time.time() - mine["ts"] < SEC_FRESH))
    whole, mine = (x if x and x["day"] == _today(market) and x["ts"] > _epoch(snap["updated_at"]) else None
                   for x in (_LIVE.get(market), mine))
    if mine and whole:
        mine = whole if whole["ts"] > mine["ts"] else {**mine, "prices": {**whole["prices"], **mine["prices"]}}
    live = mine or whole
    if live and _iso(live["ts"]) != at:
        o = overlay(market, {"groups": [g]}, live, base)
        out["live"] = o and {"updated_at": o["updated_at"], "group": o["groups"][key], "members": o["members"]}
    return out


def status():
    """/api/debug/toss 진단용."""
    left = round(_WAIT["until"] - time.time())
    now = time.time()
    return {"popup": [f"{m}:{k}" for (m, k), at in list(_SEEN.items()) if now - at < SEC_WATCH],
            "live": {m: {"updated_at": _iso(v["ts"]), "count": len(v["prices"])} for m, v in _LIVE.items()},
            "wait_sec": max(0, left), "fails": _WAIT["fails"], "why": _WAIT["why"]}
