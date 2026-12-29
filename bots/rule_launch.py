"""실험실 규칙 봇의 바깥 연결: 예전 봇을 끄고 전환했는지, 순위 계좌에 옮겨 적기, 종목 상세의 보유 배지, 하루 한 통 알림.

원본은 아레나 모의 계좌(rule_trader.agents)뿐이고 여기서는 읽어서 옮기기만 함. 전환은 2026-12-29 에 끝났고 상태는 ai_cache 한 줄(KEY, 만료 없음: date · done).
"""
import json
import time
from datetime import datetime, timedelta, timezone

import bots.rule_data as R
import bots.rule_trader as T
import market.market_hours as MH
from services import arena_exchange as EX

D = {}                                          # AiCache · User · PaperHolding · Sub, engine · trader · notifier
KEY = "rule_launch"
OLD = ("aggressive_momentum", "regime_longshort", "trend_long", "baseline_quant", "intraday_scalp")
SLUG = {k.removeprefix("rule_").replace("_", "-"): k for k in T.RULE_KEYS}      # 주소 · 알림 설정에 쓰는 이름
MIRROR_SEC = 1800                               # 매매가 없어도 순위 계좌를 다시 맞추는 간격(달러 현금의 원화 값 · 그날 총자산)
_s = {"rec": None, "mail": 0., "sent": set(), "seen": {}}


def slug(key):
    """봇 키 → 주소에 쓰는 이름. 옛 봇은 그대로"""
    return next((s for s, k in SLUG.items() if k == key), key)


def init(**k):
    D.update(k)
    _s.update(rec=None, mail=0., sent=set(), seen={})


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


def day():
    """전환한 날. 전환 전이면 None"""
    return rec()["date"] if launched() else None


def boot():
    """서버가 켜질 때, 옛 봇의 행을 만들기 전에: 옛 봇 다섯을 은퇴 목록에 넣음(메모리)"""
    if launched():
        E = D["engine"]
        E.RETIRED_KEYS = tuple(dict.fromkeys((*E.RETIRED_KEYS, *OLD)))


# ── 순위 계좌 = 아레나 계좌 ──────────────────────────────────────────────
def _accounts(key, agents):
    """그 봇의 아레나 계좌(혼합 · 미국 장중은 둘). 하나라도 없으면 []"""
    L = [agents.get(f"{key}/{s}") for s in T.BOOKS[key]]
    return L if all(L) else []


def _merged(key, L):
    """→ {종목: [주수, 산 값의 합, 산 날들, 시장]}. 두 계좌가 같은 종목을 가질 수 있어 종목별로 합침"""
    out = {}
    for a in L:
        for t, h in T.holdings(a).items():
            z = out.setdefault(t, [0, 0., [], h.market])
            z[0], z[1] = z[0] + h.qty, z[1] + h.qty * h.avg
            z[2].append(h.day)
    return out


def _mirror(key, L):
    """순위에 쓰는 봇 계좌(provider="bot")의 현금 · 보유 · 오늘 총자산을 아레나 계좌 값으로. 다른 사용자의 행은 건드리지 않음"""
    H, N, s = D["PaperHolding"], R.D["Universe"], R.D["db"].session
    u = D["User"].query.filter_by(provider="bot", provider_id=key).first()
    if u is None:
        return
    fx, own = [EX._fx_valuation(a.id) or 0 for a in L], [h for a in L for h in T.holdings(a).values()]
    if any(not x and (T.cash_of(a, 1) != T.cash_of(a) or any(h.market == "US" for h in T.holdings(a).values())) for a, x in zip(L, fx)) or any(EX.position_price(h.row) is None for h in own):
        raise RuntimeError("환율이나 시세를 못 받음")
    have, cash = _merged(key, L), round(sum(T.cash_of(a, float(x)) for a, x in zip(L, fx)))
    total = sum(EX.equity_krw(a.id, fx=x) for a, x in zip(L, fx))
    nm = dict(s.query(N.ticker, N.name).filter(N.ticker.in_(have))) if have else {}
    u.cash_balance = cash
    old = {h.ticker: h for h in H.query.filter_by(user_id=u.id)}
    for t in old.keys() - have.keys():
        s.delete(old[t])
    for t, (q, v, _, m) in have.items():
        h = old.get(t)
        if h is None:
            h = H(user_id=u.id, ticker=t)
            s.add(h)
        h.name, h.quantity, h.purchase_price, h.currency = nm.get(t) or EX.name_of(t) or t, q, v / q, "USD" if m == "US" else "KRW"
    s.commit()
    D["trader"].D["save_snapshot"](u.id, total, cash, total - cash)
    s.commit()


def mirror(now):
    """계좌가 바뀐 봇만 순위 계좌에 옮겨 적음. 매매가 없어도 MIRROR_SEC 마다"""
    if "User" not in D or not launched():
        return 0
    A, W, err = T.agents(), EX.M("ArenaWallet"), None
    for key in T.RULE_KEYS:
        L = _accounts(key, A)
        w = [W.query.get(a.id) for a in L]
        sig = (int(now // MIRROR_SEC), [(int(x.krw_cash), str(x.usd_cash)) for x in w], sorted((t, *z[:2]) for t, z in _merged(key, L).items()))
        if L and _s["seen"].get(key) != sig:
            try:
                _mirror(key, L)
                _s["seen"][key] = sig
            except Exception as e:                  # 한 봇이 실패해도 나머지는 옮기고 다음 차례에 다시
                R.D["db"].session.rollback()
                err = e
    if err:
        raise err
    return 0


def holding(ticker):
    """이 종목을 가진 규칙 봇 → [(봇, 주수, 평균 매수가, 산 날)]"""
    out, A = [], T.agents()
    for key in T.RULE_KEYS:
        z = _merged(key, [a for s in T.BOOKS[key] if (a := A.get(f"{key}/{s}"))]).get(ticker)
        if z:
            out.append((key, z[0], z[1] / z[0], min(filter(None, z[2]), default=None)))
    return out


# ── 알림: 봇마다 하루 한 통 ──────────────────────────────────────────────
def _local(market, d):
    """그 시장의 하루 → (시작, 끝) UTC"""
    z = R.KST if market == "KR" else R.ET
    return [datetime(x.year, x.month, x.day, tzinfo=z).astimezone(timezone.utc).replace(tzinfo=None) for x in (d, d + timedelta(days=1))]


def _done(key, sub, d, now):
    """그 계좌가 d 의 매매를 마쳤는지. 며칠 넘게 드는 봇은 목표 주수를 다 채웠을 때(아니면 장이 끝난 뒤), 장중 봇은 장이 끝난 뒤"""
    kind, m, _ = T.BOOKS[key][sub]
    w = MH.session_window(m, d)
    if not w:
        return True
    n = now.astimezone(R.KST if m == "KR" else R.ET)
    end = n >= datetime(d.year, d.month, d.day, *w[1], tzinfo=n.tzinfo) + timedelta(minutes=20)
    return end or kind in T.CORE and T._memo.get(f"done {key}/{sub}") == str(d)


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
    """그날 아레나 계좌에서 체결된 것을 고른 사람에게 한 통으로. 보냈다고 먼저 적으므로 두 번 가지 않음"""
    s, O, A, side = R.D["db"].session, EX.M("ArenaOrder"), T.agents(), {"BUY": [], "SELL": []}
    for sub, (_, m, _) in T.BOOKS[key].items():
        a, (since, until) = A.get(f"{key}/{sub}"), _local(m, d)
        if a:
            for t, w in O.query.filter(O.agent_id == a.id, O.fill_qty > 0, O.created_at >= since, O.created_at < until).order_by(O.id).with_entities(O.ticker, O.side):
                side[w].append(t)
    buy, sell = (list(dict.fromkeys(side[w])) for w in ("BUY", "SELL"))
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
        L = [(w, [t for t in x if mine is None or t in mine]) for w, x in (("매도", sell), ("매수", buy))]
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
    return dict(day=day(), done=z.get("done"), result=z.get("result"))
