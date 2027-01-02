"""미국 주간거래(뉴욕 20:00~04:00)에 살 저녁 급등주 — 애프터장 마지막 값과 16~20시 거래대금을 20:00 전에 정해 그 주간거래 동안 고정한다.

후보는 market_movers_daily 의 session "after" 기록. 그 기록의 값은 늦을 수 있어 토스로 다시 확인한다.
- pre   19:40 : 전일 지표로 거르는 주간거래 봇이 있을 때만, 그때까지의 급등주 일봉 지표를 미리 더해 둠(D["pre"] = lab_runner.warm_pre)
- warm  19:57 : 지금 값으로 크게 오른 종목만 추리고 1분봉으로 16시부터의 거래대금을 셈. 종목 정보 · 환율도 미리 받아 둠
- final 19:59 : 1분봉을 이어 받고, 20:00 직전까지 현재가를 물어 마지막 값을 정해 저장 → 20:00:00 에 바로 주문(D["open"])
- late        : 20:00 뒤에 켜졌는데 기록이 없으면 1분봉만으로 같은 값을 구함. 일요일 · 휴일 저녁에는 직전 거래일의 기록을 읽어 20:00 에 주문만 함
조기 폐장일 저녁은 만들지 않는다. 새 스레드 없음(app 의 공용 풀), 매매하지 않음. 저장: ai_cache night_movers:{거래일}
"""
import threading
import time
from datetime import datetime, timedelta, timezone

import market.market_hours as mh

D = {}                          # app · db · ai_cache · Movers · submit · floor()(봇들이 정한 가장 낮은 상승률) · ready(종목들)(주문 준비) · open()(주문) · pre(후보를 주는 함수)(전일 지표) · prices(종목들) · bars(종목, 끝)
FLOOR, SLACK = 20, 4            # 기본 상승률 하한 %, 마감 직전에 넘을 수 있어 미리 봐 두는 폭
MOST = 50                       # 1분봉을 받을 종목 수
KEEP_DAYS = 14
WARM_SEC, FINAL_SEC, GAP, PRE_SEC = 180, 55, 0.2, (1200, 600)      # 20:00 몇 초 전부터, 토스 요청 사이 간격
_JOB = threading.Lock()
_mem = {"done": {}, "retry": 0.0, "bars": {}, "picks": {}, "miss": {}}


def init(deps):
    D.update(deps)
    _mem.update(done={}, retry=0.0, bars={}, picks={}, miss={})


def _log(msg, warn=False):
    (D["app"].logger.warning if warn else D["app"].logger.info)(f"[NIGHT] {msg}")


# ── 날짜 ────────────────────────────────────────────────────────────────
def _ny(now):
    return datetime.fromtimestamp(now, mh.TZ["US"])


def _at(d, hm):
    return datetime(d.year, d.month, d.day, *hm, tzinfo=mh.TZ["US"]).timestamp()


def night_day(now):
    """지금이 주간거래면 그것이 속한 거래일 | None"""
    n = _ny(now)
    return None if mh.us_session(n) != "overnight" else n.date() + timedelta(days=(n.hour, n.minute) >= mh.US_NIGHT_OPEN)


def evening_of(day):
    """그 거래일의 주간거래가 보는 저녁 = 직전 거래일"""
    return mh.prev_trading_day("US", day)


def full_day(d):
    """저녁 후보를 만드는 날인지. 휴장 · 조기 폐장이면 False"""
    w = mh.session_window("US", d)
    return bool(w) and w[1] == (16, 0)


# ── 저장된 기록 ─────────────────────────────────────────────────────────
def picks(day):
    """그 거래일 저녁의 후보 {종목: {name, close 본장 종가, last 애프터장 마지막 값, change %, turnover 16~20시 달러, bucket}} | None(기록 없음)"""
    day = str(day)
    if day in _mem["picks"]:
        return _mem["picks"][day]
    if D.get("ai_cache") is None or time.monotonic() < _mem["miss"].get(day, 0):
        return None
    hit = D["ai_cache"].get(f"night_movers:{day}", use_mem=False)
    if hit and hit[0]:
        _mem["picks"] = {day: hit[0]["rows"]}
        return hit[0]["rows"]
    _mem["miss"] = {day: time.monotonic() + 20}
    return None


def latest(now):
    """가장 최근 저녁의 기록 → (날짜, 후보) | (None, {}). 화면의 미리보기용"""
    n = _ny(now)
    d = n.date() if mh.is_trading_day("US", n.date()) and (n.hour, n.minute) >= mh.US_NIGHT_OPEN else mh.prev_trading_day("US", n.date())
    z = picks(d)
    return (str(d), z) if z is not None else (None, {})


def _save(day, rows, now):
    _mem["picks"] = {str(day): rows}
    D["ai_cache"].put(f"night_movers:{day}", None, "night_movers", {"at": now, "rows": rows}, None, KEEP_DAYS * 86400, use_mem=False)


# ── 자료 ────────────────────────────────────────────────────────────────
def _prices(tickers):
    """→ {종목: (가격, 체결 시각)}"""
    from services.arena_quotes import parse_ts
    f = D.get("prices")
    if f is None:
        import services.toss_api as toss
        f = toss.get_prices
    try:
        got = f(list(tickers)) or {}
    except Exception as e:
        _log(f"현재가 {type(e).__name__}", True)
        return {}
    return {t: (float(z["price"]), parse_ts(z.get("timestamp"))) for t, z in got.items() if z.get("price")}


def _toss_bars(ticker, before):
    """before(epoch) 앞의 1분봉 최대 200개 → [(끝 시각, 종가, 거래량)]"""
    import services.toss_api as toss
    L, _ = toss._get_candles_page(toss.to_toss_symbol(ticker), before=_ny(before).isoformat(timespec="seconds"), interval="1m")
    out = [(toss._f(c.get("closePrice")), toss._f(c.get("volume")), c.get("timestamp")) for c in L]
    return [(datetime.fromisoformat(t).timestamp(), px, vol) for px, vol, t in out if px and vol and t]


def _load(ticker, a, now):
    """a(16:00)부터 now 까지의 1분봉을 _mem 에 이어 붙임. 봉이 분마다 있으면 두 번이면 닿음"""
    z, before = _mem["bars"].setdefault(ticker, {}), now
    have = max(z, default=a) - 60                                      # 마지막 봉은 덜 끝난 채 받았을 수 있어 다시 받음
    for _ in range(3):
        L = (D.get("bars") or _toss_bars)(ticker, before)
        if D.get("bars") is None:
            time.sleep(GAP)
        z.update({t: (px, vol) for t, px, vol in L if a < t})
        first = min((t for t, _, _ in L), default=None)
        if first is None or first <= max(a, have) or first >= before:
            break
        before = first
    return z


def _turnover(bars, a, b):
    return sum(px * vol for t, (px, vol) in bars.items() if a < t <= b)


def _rows(day):
    """애프터장 기록 가운데 보통주 → {종목: {name, close, change, bucket}}. 본장 종가 기록이 있으면 그것을 씀"""
    from services import arena_exchange as EX
    T = D["Movers"]
    q = T.query.filter(T.market == "US", T.trade_date == str(day))
    close = {t: c for t, c in q.filter(T.session == "regular").with_entities(T.ticker, T.close_price) if c}
    return {r.ticker: {"name": r.name, "close": close.get(r.ticker) or r.prev_close, "change": r.change_pct or 0, "bucket": r.cap_bucket}
            for r in q.filter(T.session == "after", T.is_common.is_(True)) if (close.get(r.ticker) or r.prev_close) and EX.TICKER_RE["US"].match(r.ticker)}


def _shortlist(day, floor):
    """지금 값으로 하한 가까이 오른 종목 (많이 오른 순)"""
    L = {t: z for t, z in _rows(day).items() if z["change"] >= floor / 2}
    px = _prices(sorted(L)) if L else {}
    now = {t: max(z["change"], (px[t][0] / z["close"] - 1) * 100) if t in px else z["change"] for t, z in L.items()}
    top = sorted((t for t in L if now[t] >= floor - SLACK), key=lambda t: -now[t])[:MOST]
    return {t: L[t] for t in top}


def _build(L, last, a, b, floor):
    """→ 저장할 후보: 마지막 값이 하한 이상 오른 것만. 거래대금 하한은 봇마다 달라 여기서 거르지 않음"""
    out = {}
    for t, z in L.items():
        px = last.get(t)
        if px and (pct := (px / z["close"] - 1) * 100) >= floor:
            out[t] = {"name": z["name"], "close": z["close"], "last": px, "change": round(pct, 4), "turnover": round(_turnover(_mem["bars"].get(t, {}), a, b)), "bucket": z["bucket"]}
    return out


# ── 할 일 ───────────────────────────────────────────────────────────────
def _floor():
    try:
        return min(FLOOR, D["floor"]()) if D.get("floor") else FLOOR
    except Exception:
        D["db"].session.rollback()
        return FLOOR


def _each(names, f):
    """종목마다 f. 하나가 실패해도 나머지는 계속"""
    for t in names:
        try:
            f(t)
        except Exception as e:
            D["db"].session.rollback()
            _log(f"{t} 1분봉 {type(e).__name__}", True)


def warm(day, now):
    a, L = _at(day, (16, 0)), _shortlist(day, _floor())
    _mem["bars"] = {}
    _each(L, lambda t: _load(t, a, time.time() if D.get("bars") is None else now))
    if D.get("ready"):
        D["ready"](list(L))
    return len(L)


def pre(day, now):
    return D["pre"](lambda: list(_shortlist(day, _floor())))


def final(day, now, clock=time.time, sleep=time.sleep):
    """20:00 직전까지 마지막 값을 확인해 저장"""
    a, b, floor = _at(day, (16, 0)), _at(day, mh.US_NIGHT_OPEN), _floor()
    L, last = _shortlist(day, floor), {}
    _each(L, lambda t: _load(t, a, clock()))
    if D.get("ready"):
        D["ready"](list(L))
    for t in L:                                                        # 현재가를 못 받으면 마지막 1분봉의 종가
        z = _mem["bars"].get(t) or {}
        end = max((x for x in z if x <= b), default=None)
        if end:
            last[t] = z[end][0]
    D["db"].session.commit()                                           # 기다리는 동안 DB 연결을 잡아 두지 않음
    while L:
        for t, (px, ts) in _prices(sorted(L)).items():
            if t in L and ts and a <= ts < b:
                last[t] = px
        if clock() >= b - 1.2:
            break
        sleep(1)
    if L and not last:
        raise RuntimeError("마지막 값을 하나도 못 받음")
    _save(day, _build(L, last, a, b, floor), clock())
    return len(_mem["picks"][str(day)])


def settle(day, now):
    """마지막 1~2분의 거래대금을 더함. 값(last)은 바꾸지 않음"""
    a, b, rows = _at(day, (16, 0)), _at(day, mh.US_NIGHT_OPEN), {t: dict(z) for t, z in (picks(day) or {}).items()}
    _each(rows, lambda t: _load(t, a, b))
    for t, z in rows.items():
        z["turnover"] = max(z["turnover"], round(_turnover(_mem["bars"].get(t, {}), a, b)))
    if rows:
        _save(day, rows, now)
    _mem["bars"] = {}
    return len(rows)


def late(day, now):
    """20:00 뒤에 켜졌는데 기록이 없음: 1분봉의 마지막 종가를 마지막 값으로"""
    a, b, floor = _at(day, (16, 0)), _at(day, mh.US_NIGHT_OPEN), _floor()
    L = {t: z for t, z in sorted(_rows(day).items(), key=lambda x: -x[1]["change"]) if z["change"] >= floor / 2}
    L = {t: L[t] for t in list(L)[:MOST]}
    _mem["bars"] = {}
    _each(L, lambda t: _load(t, a, b))
    last = {t: _mem["bars"][t][max(x for x in _mem["bars"][t] if x <= b)][0] for t in L if any(x <= b for x in _mem["bars"].get(t, {}))}
    if L and not last:
        raise RuntimeError("저녁 1분봉을 하나도 못 받음")
    _save(day, _build(L, last, a, b, floor), now)
    _mem["bars"] = {}
    return len(_mem["picks"][str(day)])


# ── 차례 ────────────────────────────────────────────────────────────────
def _due(now):
    """지금 할 일 → (이름, 저녁의 날짜) | None"""
    done, n = _mem["done"], _ny(now)
    left = _at(n.date(), mh.US_NIGHT_OPEN) - now
    if D.get("pre") and PRE_SEC[1] < left <= PRE_SEC[0] and _mem["retry"] <= now:
        today = n.date()
        if mh.is_trading_day("US", today) and full_day(today) and done.get("pre") != (str(today), str(today)):
            return "pre", today
    if 0 < left <= WARM_SEC:
        today, opens = n.date(), mh.us_session(now=_ny(now + left)) == "overnight"
        if mh.is_trading_day("US", today):
            if not full_day(today):
                return None
            job = "final" if left <= FINAL_SEC else "warm"
        elif opens and left <= FINAL_SEC:                              # 일요일 · 휴일 저녁: 기록은 이미 있음
            today, job = evening_of(today + timedelta(days=1)), "open"
        else:
            return None
        return (job, today) if done.get(job) != (str(today), str(n.date())) else None
    night = night_day(now)
    if night is None or _mem["retry"] > now:
        return None
    day = evening_of(night)
    if not full_day(day):
        return None
    if picks(day) is None:
        return "late", day
    return ("settle", day) if _mem["bars"] and done.get("settle") != (str(day), str(day)) and now - _at(day, mh.US_NIGHT_OPEN) < 600 else None


def _open_at(b):
    """20:00:00 에 맞춰 주문"""
    while (left := b - time.time()) > 0:
        time.sleep(min(left, 1))
    if D.get("open"):
        D["open"]()


def _run(job, day, now):
    t0 = time.monotonic()
    try:
        with D["app"].app_context():
            try:
                here = _ny(now).date()
                b = _at(here, mh.US_NIGHT_OPEN)
                if job == "open":
                    rows = picks(day) or {}
                    if D.get("ready"):
                        D["ready"](list(rows))
                    n = len(rows)
                else:
                    n = {"pre": pre, "warm": warm, "final": final, "settle": settle, "late": late}[job](day, now)
                _mem["done"][job] = str(day), str(day if job == "settle" else here)
                _log(f"{job} {day}: {n}종목 ({time.monotonic() - t0:.1f}초)")
                if job == "open" or job == "final" and mh.us_session(_ny(b)) == "overnight":
                    D["db"].session.commit()                           # 기다리는 동안 DB 연결을 잡아 두지 않음
                    _open_at(b)
            except Exception as e:
                D["db"].session.rollback()
                _mem["retry"] = now + 30
                _log(f"{job} {day} 실패: {type(e).__name__}: {str(e)[:200]}", True)
            finally:
                D["db"].session.remove()
    finally:
        _JOB.release()


def tick(now=None):
    """아레나 루프가 자주 부름. 기다리지 않고, 어떤 예외도 밖으로 내지 않음"""
    if not D or not _JOB.acquire(blocking=False):
        return None
    now, handed = time.time() if now is None else now, False
    try:
        z = _due(now)
        if z:
            D["submit"](_run, *z, now)
            handed = True
        return z
    except Exception as e:
        D["db"].session.rollback()
        _log(f"tick 실패: {type(e).__name__}: {str(e)[:200]}", True)
        return None
    finally:
        if not handed:
            _JOB.release()
