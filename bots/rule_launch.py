"""실험실 전환(4단계). 전환하는 날 아침에 옛 봇 다섯을 닫고, 숨겨 돌리던 새 규칙 봇의 장부를 이름만 바꿔 정식 장부로 이어 씀. 그 뒤에는 계좌를 장부 값으로 맞추고 하루 한 통 알림을 보냄.

전환하는 날(rule_trader.RULE_LAUNCH_DATE)이 비어 있으면 아무 일도 하지 않음. 상태는 ai_cache 한 줄(KEY, 만료 없음):
  const 코드에 적힌 날 · date 실제로 전환할 날(미뤄지면 바뀜) · log 미룬 까닭 · done 전환을 마친 시각 · result 결과
순환 스레드가 rule_trader.urgent 를 거쳐 부름(새 스레드 없음). 전환은 한 트랜잭션이라 도중에 꺼지면 처음부터 다시 함.
전환을 마치기 전에는 정식 이름의 장부가 하나도 없고, 미뤄지는 동안 숨긴 장부는 쉬지 않고 매매함.
"""
import json
import threading
import time
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import bots.rule_data as R
import bots.rule_trader as T
import market.market_hours as MH

D = {}                                          # AiCache · User · PaperHolding · BotStrategy · AiSignal · BotPosition · Sub, engine · trader · scalp · report · notifier, last_price
KEY, ARCHIVE = "rule_launch", "bot_v23_final"
OLD = ("aggressive_momentum", "regime_longshort", "trend_long", "baseline_quant", "intraday_scalp")
SLUG = {k.removeprefix("rule_").replace("_", "-"): k for k in T.RULE_KEYS}      # 주소 · 알림 설정에 쓰는 이름
FROM, UNTIL = (5, 0), (8, 50)                   # 전환하는 시각(한국). 넘으면 두 시장이 모두 여는 다음 날로 미룸
BATCH_MAX = 60                                  # 미국 장 마감 배치가 실패해 결과가 없을 때 기다리는 분
RESTART = "rule_restart:"                       # 장부를 1억으로 새로 시작한 봇의 표시(만료 없음). 읽기만 함
_s = {"rec": None, "wait": "", "mail": 0., "sent": set()}


def slug(key):
    """봇 키 → 주소에 쓰는 이름. 옛 봇은 그대로"""
    return next((s for s, k in SLUG.items() if k == key), key)


def init(**k):
    D.update(k)
    _s.update(rec=None, wait="", mail=0., sent=set())


# ── 상태 ─────────────────────────────────────────────────────────────────
def rec():
    if _s["rec"] is None:
        if "AiCache" not in D:
            return {}
        r = D["AiCache"].query.filter_by(cache_key=KEY).first()
        _s["rec"] = json.loads(r.payload_json) if r else {}
    return _s["rec"]


def _put(key, kind, v, days=None):
    """ai_cache 한 줄을 지금 세션에 적음. 저장(commit)은 부르는 쪽"""
    A, now = D["AiCache"], datetime.utcnow()
    r = A.query.filter_by(cache_key=key).first()
    if r is None:
        r = A(cache_key=key, cache_type=kind)
        R.D["db"].session.add(r)
    r.payload_json, r.created_at, r.expires_at = json.dumps(v, ensure_ascii=False, default=str), now, days and now + timedelta(days=days)


def launched():
    """전환을 마쳤는지"""
    return bool(rec().get("done"))


def restarted(key):
    """전환 뒤에 장부를 1억으로 새로 시작한 봇인지"""
    return "AiCache" in D and D["AiCache"].query.filter_by(cache_key=RESTART + key).first() is not None


def day():
    """전환하는 날(미뤄졌으면 미뤄진 날). 정하지 않았으면 None"""
    z, c = rec(), T.RULE_LAUNCH_DATE
    return z["date"] if z.get("done") else None if not c else z["date"] if z.get("const") == c else c


def _retire():
    """옛 봇 다섯을 은퇴 목록에 넣음(메모리). 서버가 켜질 때마다, 그리고 전환 직후"""
    E = D["engine"]
    E.RETIRED_KEYS = tuple(dict.fromkeys((*E.RETIRED_KEYS, *OLD)))


def boot():
    """서버가 켜질 때, 옛 봇의 행을 만들기 전에"""
    if launched():
        _retire()


# ── 언제 바꿀지 ──────────────────────────────────────────────────────────
def _both(d):
    return bool(MH.session_window("KR", d) and MH.session_window("US", d))


def _pick(d, now):
    """d 부터(지난 날이면 오늘부터) 두 시장이 모두 여는 첫날. 오늘은 UNTIL 전일 때만"""
    n = now.astimezone(R.KST)
    d = max(d, n.date() + timedelta(days=(n.hour, n.minute) >= UNTIL))
    while not _both(d):
        d += timedelta(days=1)
    return d


def _set(new, why, now):
    """전환할 날을 정하거나 미룸. 장부는 건드리지 않음"""
    z = rec()
    old = z.get("date") if z.get("const") == T.RULE_LAUNCH_DATE else None
    z = dict(const=T.RULE_LAUNCH_DATE, date=str(new), log=[*z.get("log", []), [now.astimezone(R.KST).isoformat(timespec="minutes"), str(new), why]][-20:])
    _put(KEY, "rule_launch", z)
    R.D["db"].session.commit()
    _s.update(rec=z, wait="")
    R.log(f"전환하는 날 {old or T.RULE_LAUNCH_DATE} → {new} {why}")
    return str(new)


def _why_not(d):
    """아직 바꿀 수 없는 까닭(없으면 '')"""
    A, us = D["AiCache"], MH.prev_trading_day("US", d)
    lock = A.query.filter_by(cache_key=f"bot_lock:US:{us}").first()
    if not lock or not A.query.filter_by(cache_key=f"bot_run:US:{us}").first() and datetime.utcnow() - lock.created_at < timedelta(minutes=BATCH_MAX):
        return "미국 장 마감 배치가 안 끝남"
    prev = str(MH.prev_trading_day("KR", d))
    miss = [k for k, s in T.subs("KR", ("small", "day")) if (T.entry(k, prev)[1].get(s) or {}).get("status") != "wait"]
    if miss:
        z = (R.state().get("calc") or {}).get("KR") or {}
        return f"한국 첫 주문이 없음: {', '.join(T.NAMES[k.removeprefix(T.DRY)] for k in miss)}" + (f" ({z['why']})" if z.get("day") == prev and z.get("why") else "")
    return ""


def step(now):
    """전환과 관련해 지금 할 일 (이름, 함수, {}) 또는 None"""
    if "AiCache" not in D or launched():
        return None
    z, c, n = rec(), T.RULE_LAUNCH_DATE, now.astimezone(R.KST)
    today = n.date()
    if not c:
        return ("launch off", _cancel, {}) if z else None
    if z.get("const") != c:
        want = date.fromisoformat(c)
        new = _pick(want, now)
        return "launch plan", lambda: _set(new, "" if new == want else "쉬는 시장이 있어 다음 날로" if want > today else "이미 지난 때라 다음 날로", now), {}
    d = date.fromisoformat(z["date"])
    if today < d:
        return None
    if today > d or (n.hour, n.minute) >= UNTIL:
        return "launch plan", lambda: _set(_pick(today, now), _s["wait"] or "그날 아침에 서버가 쉼", now), {}
    if (n.hour, n.minute) < FROM or time.time() < R._mem["retry"].get("launch switch", 0):
        return None
    why = _why_not(d)
    if why:
        _s["wait"] = why
        return None
    return "launch switch", lambda: switch(now), {}


def _cancel():
    """날짜를 다시 비움. 숨긴 장부는 그대로 이어서 매매함"""
    D["AiCache"].query.filter_by(cache_key=KEY).delete(synchronize_session=False)
    R.D["db"].session.commit()
    _s.update(rec={}, wait="")
    return 1


# ── 전환 ─────────────────────────────────────────────────────────────────
class _Flush:
    """bot_trader 는 건마다 저장함. 전환하는 동안 이 스레드의 commit 은 모아 두고(flush), 되돌리기는 전환 전체의 실패로 봄"""
    def __init__(s, real):
        s._real, s._me = real, threading.get_ident()

    def __getattr__(s, k):
        return getattr(s._real, k)

    def commit(s):
        (s._real.flush if threading.get_ident() == s._me else s._real.commit)()

    def rollback(s):
        if threading.get_ident() == s._me:
            raise RuntimeError("옛 봇 계좌를 정리하지 못함")
        s._real.rollback()


def _closes(names, now):
    """→ {종목: (마지막 정규장 종가, 그 날)}. 일봉이 안 오는 종목은 스크리너에 저장된 마지막 가격"""
    out, end = {}, {m: date.fromisoformat(R._closed_day(m, now, 0)) for m in ("US", "KR")}
    m = D["engine"].market_of
    for t, x in (D["engine"].download_daily(sorted(names), period="1mo", pause=0, min_rows=1) if names else {}).items():
        x = x[x.index.date <= end[m(t)]]
        if len(x):
            out[t] = float(x["Close"].iloc[-1]), x.index[-1].date()
    miss = names - set(out)
    out |= {t: (float(v), end[m(t)]) for t, v in (D["last_price"](miss) if miss else {}).items() if v}
    if names - set(out):
        raise RuntimeError(f"종가를 못 받음 {', '.join(sorted(names - set(out)))}")
    return out


def _archive(users, px, now):
    """옛 봇의 마지막 모습: 계좌 · 보유 · 신호 상태, AI 실증 리포트, AI 판단 비교"""
    BT, S, H, out = D["trader"], D["AiSignal"], D["PaperHolding"], {}
    cols = lambda r, L: {k: getattr(r, k) for k in L}
    for k in OLD:
        u, sig = users.get(k), S.query.filter_by(strategy_key=k)
        n = {}
        for x, in sig.with_entities(S.status):
            n[x] = n.get(x, 0) + 1
        out[k] = dict(stats=BT.stats(k), signals=n,
                      open=[cols(x, ("id", "ticker", "name", "status", "signal_date", "fill_price", "filled_date", "stop_price", "holding_days")) for x in sig.filter(S.status.in_(("PENDING", "ACTIVE")))],
                      account=u and dict(zip(("total", "cash", "positions"), BT.equity(u, {t: v[0] for t, v in px.items()}))),
                      holdings=[cols(h, ("ticker", "name", "quantity", "purchase_price", "currency")) for h in H.query.filter_by(user_id=u.id)] if u else [])
    return dict(at=now.astimezone(R.KST).isoformat(timespec="minutes"), note="그날까지의 결과로 마감(미리 정한 검증 종료일 2027-03-12 전)", bots=out,
                roi=D["report"].get_snapshot(), postmortem=D["report"].latest_postmortem(), veto=D["report"].build_veto_scorecard())


def _rename():
    """숨긴 장부의 이름에서 앞머리만 뗌. 보유 · 현금 · 주문 · 지난 체결은 한 글자도 바꾸지 않음"""
    for M in (R.D[k] for k in ("State", "SubBook", "Slip")):
        if M.query.filter(M.bot_key.in_(T.RULE_KEYS)).first():
            raise RuntimeError("정식 이름의 장부가 이미 있음")
        for r in M.query.filter(M.bot_key.in_([T.DRY + k for k in T.RULE_KEYS])):
            r.bot_key = r.bot_key.removeprefix(T.DRY)
    R.D["db"].session.flush()


def _past(users):
    """전환 전 날들의 총자산을 계좌의 자산 기록으로(랭킹의 7 · 30일 수익률이 처음부터 이어지게)"""
    A, s = D["trader"].D["AssetSnapshot"], R.D["db"].session
    for key in T.RULE_KEYS:
        eq = {k: v[2] for k, v in T.BOOKS[key].items()}
        cash = dict(eq)
        for r in R.D["State"].query.filter_by(bot_key=key).order_by(R.D["State"].check_date):
            z = {k: e for k, e in json.loads(r.orders_json).items() if e.get("eq") is not None}
            if z:
                eq.update({k: e["eq"] for k, e in z.items()})
                n, c = sum(eq.values()), sum(cash.values())
                s.add(A(user_id=users[key].id, date=date.fromisoformat(r.check_date), total_assets_krw=n, cash_krw=c, positions_value_krw=n - c))
                cash.update({k: e["cash"] for k, e in z.items() if e.get("cash") is not None})      # 줄에는 다음 날 매매까지 마친 현금이 적힘


def _switch(now):
    E, BT, db, S, M = D["engine"], D["trader"], R.D["db"], D["AiSignal"], D["BotStrategy"]
    users = BT.bot_users()
    live = S.query.filter(S.status.in_(("PENDING", "ACTIVE"))).order_by(S.id).all()
    ids = [users[k].id for k in OLD if k in users]
    px = _closes({x.ticker for x in live if x.status == "ACTIVE"} | {h.ticker for h in D["PaperHolding"].query.filter(D["PaperHolding"].user_id.in_(ids))}, now)
    z = _archive(users, px, now)                    # 여기까지는 읽기만. 아래부터 한 번에 씀
    _put(ARCHIVE, "bot_archive", z)
    fee = {x.key: json.loads(x.params_json or "{}").get("fee_pct", .15) for x in M.query}
    n = dict(closed=0, cancelled=0)
    for x in live:
        if x.status == "PENDING":
            x.status, x.status_reason = "CANCELLED", "실험실 개편으로 취소"
            n["cancelled"] += 1
        else:
            E._close(x, "TIME_STOP", *px[x.ticker], fee.get(x.strategy_key, .15))
            x.status_reason, x.evidence_json = "실험실 개편으로 마지막 종가에 정리", json.dumps({**json.loads(x.evidence_json or "{}"), "exit_reason": "RETIRE_EXIT"}, ensure_ascii=False)
            n["closed"] += 1
    db.session.flush()
    real, BT.D["db"] = BT.D["db"], SimpleNamespace(session=_Flush(db.session), func=db.func)
    try:
        BT.sync({t: v[0] for t, v in px.items()})
        left = D["BotPosition"].query.filter(D["BotPosition"].status == "OPEN").count()
        if left:
            raise RuntimeError(f"옛 봇 보유 {left}건이 안 팔림")
        for x in M.query.filter(M.key.in_(OLD)):
            x.enabled = False
        for k, name in T.NAMES.items():
            db.session.add(M(key=k, name=name, emoji="", kind="rule", use_ai=False, enabled=True, params_json="{}"))
            db.session.flush()                      # 카드 순서대로
        BT.ensure_accounts()
    finally:
        BT.D["db"] = real
    _rename()
    _mirror(T.RULE_KEYS)
    _past(BT.bot_users())
    r = {**rec(), "done": now.astimezone(R.KST).isoformat(timespec="minutes"), "result": n}
    _put(KEY, "rule_launch", r)
    db.session.commit()
    _s.update(rec=r, wait="")
    _retire()
    R.log(f"전환 끝: {n}")
    try:
        BT.snapshot_all({t: v[0] for t, v in px.items()})
    except Exception as e:                          # 자산 기록은 다음 배치가 다시 씀
        db.session.rollback()
        R.log(f"전환 뒤 자산 기록 실패: {e}")
    return n["closed"]


def switch(now):
    """옛 봇이 쉬는 동안(두 잠금을 잡고) 한 번에 바꿈"""
    L = D["engine"]._RUN_LOCK
    if not L.acquire(blocking=False):
        return 0
    _s["wait"] = "전환이 도중에 끊김"
    try:
        with D["scalp"]._LOCK:
            return _switch(now)
    except Exception as e:
        _s["wait"] = f"전환 실패: {str(e)[:150]}"
        raise
    finally:
        L.release()


# ── 계좌 = 장부 ──────────────────────────────────────────────────────────
def _mirror(keys):
    U, H, N, s = D["User"], D["PaperHolding"], R.D["Universe"], R.D["db"].session
    for key in keys:
        u = U.query.filter_by(provider="bot", provider_id=key).first()
        B = [T.load_book(key, x) for x in T.BOOKS[key]]
        have = {}                                   # 두 몫이 같은 종목을 가질 수 있어 종목별로 합침
        for b in B:
            for t, p in (*b.main.items(), *b.dips.items()):
                q, a, _ = have.get(t, (0, 0., 0))
                have[t] = q + p[0], a + p[0] * (b.extra["cost"].get(t) or (0, p[1]))[1], b.market
        nm = dict(s.query(N.ticker, N.name).filter(N.ticker.in_(have))) if have else {}
        u.cash_balance = sum(b.cash for b in B)
        H.query.filter_by(user_id=u.id).delete(synchronize_session=False)
        s.add_all(H(user_id=u.id, ticker=t, name=nm.get(t) or t, quantity=q, purchase_price=a / q, currency="USD" if m == "US" else "KRW") for t, (q, a, m) in have.items() if q)


def mirror(books):
    """장부를 저장하는 쪽이 저장 직전에 부름(장부와 계좌가 한 번에 저장됨). 전환 전 · 숨긴 장부면 아무것도 안 함"""
    keys = {b.key for b in books} & set(T.RULE_KEYS)
    if keys and launched():
        _mirror(sorted(keys))


def holding(ticker):
    """이 종목을 가진 새 봇 → [(봇, 주수, 평균 매수가, 산 날)]"""
    out = []
    for key in T.RULE_KEYS:
        q = a = 0
        since = []
        for b in (T.load_book(key, x) for x in T.BOOKS[key]):
            for p in (b.main.get(ticker), b.dips.get(ticker)):
                if p:
                    q, a = q + p[0], a + p[0] * (b.extra["cost"].get(ticker) or (0, p[1]))[1]
                    since.append(b.extra["bought"].get(ticker))
        if q:
            out.append((key, q, a / q, min(filter(None, since), default=None)))
    return out


# ── 알림: 봇마다 하루 한 통 ──────────────────────────────────────────────
def _done(key, sub, d, now):
    """그 몫이 d 의 매매를 마쳤는지. 시가에 사고파는 봇은 체결 뒤, 장중 봇은 장이 끝난 뒤"""
    kind, m, _ = T.BOOKS[key][sub]
    w = MH.session_window(m, d)
    if not w:
        return True
    n = now.astimezone(R.KST if m == "KR" else R.ET)
    late = lambda hm, wait: n >= datetime(d.year, d.month, d.day, *hm, tzinfo=n.tzinfo) + timedelta(minutes=wait)
    if kind in ("day", "earn"):
        return late(w[1], 20)
    e = T.entry(key, MH.prev_trading_day(m, d))[1].get(sub)
    return bool(e) and e["status"] != "wait" or late(w[0], T.OPEN_END + 15)


def _ready(now):
    """보낼 때가 된 (봇, 날)"""
    for d in sorted({now.astimezone(z).date() for z in (R.KST, R.ET)}):
        for key in T.RULE_KEYS:
            if (key, d) in _s["sent"] or str(d) < day() or not all(_done(key, s, d, now) for s in T.BOOKS[key]):
                continue
            if D["AiCache"].query.filter_by(cache_key=f"rule_mail:{d}:{key}").first():
                _s["sent"].add((key, d))
                continue
            return key, d
    return None


def _mail(key, d):
    """그날 사고판 것을 고른 사람에게 한 통으로. 보냈다고 먼저 적으므로 두 번 가지 않음"""
    s, buy, sell = R.D["db"].session, [], []
    for sub, (_, m, _) in T.BOOKS[key].items():
        e = T.entry(key, MH.prev_trading_day(m, d))[1].get(sub) or {}
        for t, w, *_ in e.get("fills", ()) if e.get("for") == str(d) else ():
            (buy if w == "사기" else sell).append(t)
    _put(f"rule_mail:{d}:{key}", "rule_mail", dict(buy=buy, sell=sell), 10)
    s.commit()
    _s["sent"].add((key, d))
    N, name, sent = D["notifier"], slug(key), 0
    if not buy and not sell:
        return 0
    U = R.D["Universe"]
    nm = dict(s.query(U.ticker, U.name).filter(U.ticker.in_({*buy, *sell})))
    for uid, keys, scope in [(x.user_id, x.strategy_keys, x.scope) for x in D["Sub"].query.filter_by(enabled=True)]:
        if name not in (keys or "").split(","):
            continue
        mine = N._user_tickers(uid, scope) if scope in N.SCOPES else None
        L = [(w, [t for t in dict.fromkeys(x) if mine is None or t in mine]) for w, x in (("매도", sell), ("매수", buy))]
        L = [(w, x) for w, x in L if x]
        if L:
            body = " / ".join(f"{w} {', '.join(nm.get(t) or t for t in x[:5])}" + (f" 외 {len(x) - 5}종목" if len(x) > 5 else "") for w, x in L)
            sent += N.notify_user(uid, "rule_trade", " · ".join((T.NAMES[key], *(f"{len(x)}종목 {w}" for w, x in L))), body, f"/ai-bots?tab=lab#{name}", tag=f"rule-{name}-{d}")
    return sent


def mail(now):
    if "AiCache" not in D or not launched() or time.time() - _s["mail"] < 60:
        return None
    z = _ready(now)
    if z:
        return "launch mail", lambda: _mail(*z), {}
    _s["mail"] = time.time()
    return None


def status():
    """소유자 확인 화면용"""
    z = rec()
    return dict(date=T.RULE_LAUNCH_DATE, day=day(), done=z.get("done"), result=z.get("result"), log=z.get("log", []), waiting=_s["wait"] or None)
