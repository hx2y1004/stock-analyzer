"""실험실 규칙 봇 5개의 판단. 현금과 보유의 원본은 아레나 모의 계좌 하나뿐이고, 여기서는 계좌를 읽어 '무엇을 몇 주 가질지'만 정함.

순환 스레드가 rule_data.tick 을 거쳐 부름(새 스레드 없음, 봇 작업 중이면 안 부름). 하루의 차례:
  장 마감 계산(calc) : 두 시장이 모두 쉴 때. 미국은 그날 SEC 접수 목록까지 받은 뒤. 계좌의 보유와 종가로 다음 장에 사고팔 종목을 정함
  다음 장(decide)    : 개장 6분 뒤 시가로 목표 주수를 정함
  장중 봇            : 분봉 미리 받기 → 고르기 → 목표 주수에 더함
주문은 services/lab_rules 가 아레나 순환에서 목표 주수와 계좌의 차이만큼 냄. 여기서는 주문을 내지 않음(순환이 분봉을 받느라 40초쯤 멈출 수 있음).
저장: ai_cache rule_plan:{봇/몫} 한 줄(만료 없음) = 목표 주수 · 다음 점검일 · 팔 날. 현금 · 보유 · 체결은 적지 않음.
예전 장부 표(rule_state · rule_sub_book · rule_slippage_log)는 처음 한 번 이어받을 때 읽기만 하고 쓰지 않음.
"""
import json
import os
import threading
import time
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import numpy as np

import bots.intraday_rule as IR
import bots.rule_book as RB
import bots.rule_core as RC
import bots.rule_data as R
import market.market_hours as MH
import market.splits as SP
from services import arena_exchange as EX

NAMES = {"rule_us_lead": "실적 주도주", "rule_kr_small": "조용한 소형주", "rule_hybrid": "혼합",
         "rule_us_intraday": "미국 장중 매매", "rule_kr_intraday": "한국 장중 매매"}
RULE_KEYS = tuple(NAMES)
BOOKS = {"rule_us_lead": {"us": ("lead", "US", 1e8)}, "rule_kr_small": {"kr": ("small", "KR", 1e8)},
         "rule_hybrid": {"us": ("lead", "US", 5e7), "kr": ("small", "KR", 5e7)},
         "rule_us_intraday": {"day": ("day", "US", 5e7), "earn": ("earn", "US", 5e7)}, "rule_kr_intraday": {"day": ("day", "KR", 1e8)}}
SPEC = {f"{k}/{s}": v for k, z in BOOKS.items() for s, v in z.items()}      # 봇/몫 → (종류, 시장, 시작금)
SUBS = {"us": "미국", "kr": "한국", "day": "하루 보유", "earn": "실적 급등주"}
CORE = ("lead", "small")                        # 며칠 넘게 들고 가는 종류
SLOTS = {"lead": 10, "small": 20, "day": IR.SLOTS, "earn": RC.EARN["slots"]}
PAD = {"US": .005, "KR": .006}                  # 살 돈에서 떼어 두는 여유: 지정가 0.3%(시장가 0.5%) + 수수료 + 환전 0.15%
BUY_DAYS = 20                                   # 조용한 소형주를 나눠 사는 기한(거래일). rule_book.daily_limit 의 설명
OPEN_FROM, OPEN_ALL, OPEN_END = 6, 30, 60       # 개장 뒤 몇 분: 목표를 정하기 시작 · 시가가 아직 없는 종목을 기다리는 끝 · 포기
BUY_FOR = 1800                                  # 장중에 고른 종목을 이 초 안에 못 사면 그만 삼
MAX_TRY = 6
FULL = 390
US_VOLUME = 1 / .82                             # 토스 미국 분봉 거래량을 연구 자료의 크기로(2026-12 같은 종목 · 같은 날 비교에서 0.82배)
PRE = 45                                        # 첫 판단 몇 분 전부터 분봉을 미리 받을지(미국 15:00, 한국 12:15)
HOLD = 40                                       # 장중 일이 순환 스레드를 한 번에 붙잡는 시간(초). 넘으면 다음 차례에 이어서
KEY = "rule_plan:"
_memo, _LOCK = {}, threading.RLock()            # _LOCK = 계획을 읽고 고쳐 쓰는 동안(순환 스레드와 아레나 순환이 함께 고침)


# ── 나눠 사고팔기 ─────────────────────────────────────────────────────────
class SlowSmall(RB.Small):
    """조용한 소형주를 하루 거래대금의 5% 까지만 나눠 사고팖(PLAN84). 한도에 걸리지 않으면 rule_book.Small 과 같은 거래.
    want = {종목: [남은 금액, 사기 시작한 날 번호]}. 다 못 판 종목은 자리로 세지 않음(파는 데 오래 걸려도 새 종목을 사기 시작)"""
    def __init__(s, *a, **k):
        super().__init__(*a, **k)
        s.want, s.given = {}, {}                    # given = 이번에 새로 정한 한 몫

    def after_close(s, close, ranked, check):
        r = super().after_close(close, ranked, check)
        if check:
            s.want = {t: w for t, w in s.want.items() if t in ranked[:2 * s.n]}
        return r

    def _sell_part(s, t, q, px, why):
        have, close, i = s.main[t]
        s.main[t][0] = q
        s._out(s.main, t, px, 1, why)
        if have > q:
            s.main[t] = [have - q, close, i]
        else:
            s.sell.discard(t)

    def _buy_part(s, t, q, px):
        old = s.main.get(t)
        s._in(s.main, t, q, px, 1, "시총 작은 순")
        if old:
            s.main[t] = [old[0] + q, px, old[2]]

    def at_open(s, px, to20, no_buy=(), no_sell=(), gone=None):
        gone = gone or {}
        for t in list(s.main):
            if t in gone:
                s._out(s.main, t, gone[t], 1, "상장폐지")
                s.sell.discard(t)
                s.want.pop(t, None)
            elif t in s.sell and t in px and t not in no_sell:
                s._sell_part(t, RB.daily_limit(s.main[t][0], to20.get(t) or 0, px[t], selling=True), px[t], "40위 밖")
        cash = lambda: max(s.cash, 0) / (1 + s.bc)
        room = s.n - sum(t not in s.sell for t in s.main) - sum(t not in s.main for t in s.want)
        pot = cash() + sum(s.main[t][0] * s.main[t][1] for t in s.sell if t in s.main) * (1 - s.sc) / (1 + s.bc) - sum(w for w, _ in s.want.values())
        for t in s.buy:                             # 한 몫 정하기: rule_book.Small.at_open 과 같은 식(팔고 있는 종목의 돈까지 셈)
            if room <= 0:
                break
            if t not in px or t in no_buy or t in s.want:
                continue
            w = min(s.eq / s.n, max(pot, 0) / room)
            q = int(w // px[t])
            if q > 0:
                s.want[t], s.given[t] = [w, s.i], w
                pot -= q * px[t]
                room -= 1
        s.buy = []
        for t in list(s.want):
            left, day0 = s.want[t]
            if s.i - day0 >= BUY_DAYS:
                del s.want[t]
                continue
            if t not in px or t in no_buy:
                continue
            q = RB.daily_limit(int(min(left, cash()) // px[t]), to20.get(t) or 0, px[t])
            if q > 0:
                s._buy_part(t, q, px[t])
                s.want[t][0] = left = left - q * px[t]
            if left < px[t]:
                del s.want[t]


# ── 계좌 · 계획 ──────────────────────────────────────────────────────────
def agents(market=None, kinds=None):
    """→ {봇/몫: 아레나 계좌}. 전환 전이면 {}"""
    import bots.rule_launch as L
    if not L.launched():
        return {}
    A, out = EX.M("ArenaAgent"), {}
    for a in A.query.filter(A.agent_type == EX.LAB, A.rule_book.in_(SPEC), A.cloned_from_agent_id.is_(None)).order_by(A.id):
        kind, m, _ = SPEC[a.rule_book]
        if market in (None, m) and (kinds is None or kind in kinds):
            out.setdefault(a.rule_book, a)
    return out


def blank():
    """for = 이 주문을 쓸 거래일, set = 목표를 정한 거래일, target = 계좌가 가져야 할 주수, dips = {급락 매수분: 산 날}, want = {종목: [한 몫(원), 사기 시작한 날, 다 사면 그만둘 주수]}(마지막 것은 이번 목표로 한 몫을 다 채울 때만 있음),
    due = {종목: 팔 날}, until = {종목: 그만 살 시각}, cut = 여기까지의 액면분할은 target 에 반영함"""
    return dict(as_of=None, next=None, todo=False, status="new", why="", eq=None, set=None, cut=0, target={}, dips={}, sell=[], dsell=[], buy=[], dip=[], close={}, to20={},
                want={}, seen={}, gone=[], splits=[], due={}, until={}, pool=[], k=-1) | {"for": None}


def _splits(aid, after=0):
    """이 계좌의 보유에 반영된 액면분할 [(번호, 종목, 비율, 날)]"""
    S, P = SP.D.get("AppliedStockSplit"), EX.M("ArenaPosition")
    if S is None:
        return []
    return R.D["db"].session.query(S.id, P.ticker, S.ratio, S.split_date).join(P, P.id == S.holding_id).filter(S.account_type == "arena", P.agent_id == aid, S.id > after).order_by(S.id).all()


def _fold(p, aid):
    """목표를 정한 뒤 계좌에 반영된 분할만큼 목표 주수도 바꿈"""
    for i, t, r, _ in _splits(aid, p["cut"]):
        if p["target"].get(t):
            p["target"][t] = int(p["target"][t] * r + 1e-9)
        p["cut"] = i
    return p


def _row(rb):
    import bots.rule_launch as L
    return L.D["AiCache"].query.filter_by(cache_key=KEY + rb).first()


def plan(rb, a):
    """이 계좌의 계획. 아직 없으면 예전 장부에서 한 번 이어받음"""
    r = _row(rb)
    if r is None:
        with _LOCK:
            if _row(rb) is None:
                write(rb, a, _adopt(rb, a))
        r = _row(rb)
    return _fold(blank() | json.loads(r.payload_json), a.id)


def write(rb, a, p):
    import bots.rule_launch as L
    S, s = SP.D.get("AppliedStockSplit"), R.D["db"].session
    p["cut"] = max(p["cut"], S is not None and s.query(R.D["db"].func.max(S.id)).scalar() or 0)
    L._put(KEY + rb, "rule_plan", p)
    s.commit()


def update(rb, a, f):
    """계획을 새로 읽어 f 로 고쳐 저장"""
    with _LOCK:
        R.D["db"].session.commit()                  # 다른 스레드가 그 사이 저장한 것까지 새로 읽음
        p = plan(rb, a)
        f(p)
        write(rb, a, p)
    return p


def holdings(a):
    """→ {종목: 주수 · 평단 · 산 돈 · 산 날(그 시장 날짜) · 시장 · 행}"""
    P, out = EX.M("ArenaPosition"), {}
    for x in P.query.filter_by(agent_id=a.id):
        if x.qty:
            t = datetime.fromtimestamp(EX._epoch(x.opened_at), R.KST if x.market == "KR" else R.ET) if x.opened_at else None
            out[x.ticker] = SimpleNamespace(qty=int(x.qty), avg=float(x.avg_price or 0), cost=float(x.cost_basis_krw or 0), day=t and str(t.date()), market=x.market, row=x)
    return out


def cash_of(a, fx=None):
    """계좌의 돈(원). fx 가 없으면 원화만"""
    w = EX.M("ArenaWallet").query.get(a.id)
    return float(w.krw_cash or 0) + float(w.usd_cash or 0) * (fx or 0)


def _adopt(rb, a):
    """예전 장부에서 이어받을 계획: 점검일 · 목표 주수 · 아직 안 낸 주문 · 팔 날. 장부는 읽기만 함"""
    p, (bot, sub), (kind, market, _) = blank(), rb.split("/"), SPEC[rb]
    B, S = R.D.get("SubBook"), R.D.get("State")
    r = B.query.filter_by(bot_key=bot, sub_key=sub).first() if B is not None else None
    if r is None:
        return p
    z, H, O = json.loads(r.holdings_json), holdings(a), EX.M("ArenaOrder")
    x, have = z["extra"], {**z["main"], **z["dips"]}
    e = S.query.filter_by(bot_key=bot, check_date=str(x["as_of"])).first()
    e = (json.loads(e.orders_json).get(sub) if e else None) or {}
    p.update(as_of=x["as_of"], next=x["next"], todo=bool(x["todo"]), seen=x.get("seen") or {}, why=e.get("why") or "", status=e.get("status") or "new", pool=e.get("pool") or [], to20=e.get("to20") or {})
    p["for"] = e.get("for")
    if kind in CORE:
        p.update(target={t: int(q[0]) for t, q in have.items()}, dips={t: x["bought"].get(t) or x["as_of"] for t in z["dips"]}, sell=z["sell"], dsell=z["dsell"], buy=z["buy"], dip=z["dip"],
                 close={t: q[1] for t, q in have.items()} | (e.get("px") or {}) | {t: c for t, c in z["dip"]}, set=e.get("for") if e.get("status") == "done" else None)
        if kind == "small":
            for t in {*have, *z["want"]} - set(z["sell"]):
                q, left = have.get(t, (0,))[0], z["want"].get(t, (0,))[0]
                if left or q > (H[t].qty if t in H else 0):
                    p["want"][t] = [q * ((x.get("cost") or {}).get(t) or (0, have[t][1]))[1] * (1 + RB.Small().bc) + left if q else left, x["bought"].get(t) or _next_day(market, x["as_of"])]
    else:
        live = {o.ticker: o.req_qty - (o.fill_qty or 0) for o in O.query.filter(O.agent_id == a.id, O.side == "BUY", O.status.in_(EX.OPEN))}
        p.update(due=x.get("due") or {}, k=e.get("k", -1) if e.get("status") == "wait" else IR.RULE[market]["buy"][-1], target={t: (H[t].qty if t in H else 0) + live.get(t, 0) for t in {*H, *live}},
                 until=dict.fromkeys(live, EX._now() + BUY_FOR))
    R.log(f"{NAMES[bot]} {SUBS[sub]}: 예전 장부에서 이어받음 (목표 {len(p['target'])}종목)")
    return p


def _fx(market):
    v = R.D["fx"]() if market == "US" else 1.
    if not v:
        raise RuntimeError("환율을 못 받음")
    return float(v)


def _days(market, a, b):
    """a 부터 b 까지(둘 다 포함) 거래일 수"""
    n, a, b = 0, date.fromisoformat(a), date.fromisoformat(b)
    while a <= b:
        n += MH.is_trading_day(market, a)
        a += timedelta(days=1)
    return n


def _book(rb, a, p, close, fx, day):
    """계좌의 지금 모습을 규칙 계산에 넣을 객체로. 저장하지 않고 버림. 아직 다 못 산 종목은 목표 주수로 보고 그만큼 돈을 뺌"""
    kind, market, _ = SPEC[rb]
    b, H = RB.Lead() if kind == "lead" else SlowSmall(), holdings(a)
    b.cash = cash_of(a, fx)
    for t in dict.fromkeys((*p["dips"], *H, *(t for t, q in p["target"].items() if q and kind == "lead"))):      # 급락 매수분은 산 순서대로(자리를 만들 때 먼저 산 것부터 팖)
        if t in p["gone"]:
            continue
        h, q = H.get(t), H[t].qty if t in H else 0
        px = close.get(t) or (float(EX.position_price(h.row) or h.avg) if h else 0)
        goal = p["target"].get(t, 0) if kind == "lead" else q
        if not px:
            continue
        if goal > q:
            b.cash -= (goal - q) * px * fx * (1 + PAD[market])
        (b.dips if t in p["dips"] else b.main)[t] = [max(goal, q), px, 1 - _days(market, p["dips"][t], day) if t in p["dips"] else 1]      # 산 날이 1일째(b.i 는 0). 날 수는 급락 매수분만 씀
        if not goal:                                # 팔기로 했는데 아직 남은 것
            (b.dsell if t in p["dips"] else b.sell).add(t)
    b.sell |= {t for t in p["sell"] if t in b.main}     # 이미 다 판 종목은 뺌(다시 살 수 있게)
    b.dsell |= {t for t in p["dsell"] if t in b.dips}
    b.eq = b.cash + sum(q * px * fx for box in (b.main, b.dips) for q, px, _ in box.values())
    if kind == "small":
        for t, (w, since, *full) in p["want"].items():
            if not full or (H[t].qty if t in H else 0) < full[0]:
                b.want[t] = [w - (H[t].cost if t in H else 0), 1 - _days(market, since, day)]
    return b


# ── 일봉으로 보는 것: 분할 · 오늘 시가 · 종가 ─────────────────
def day_bars(names, day):
    """→ ({종목: 오늘 시가}, {종목: [(날, 비율), …]} 최근 열흘의 분할)"""
    import pandas as pd
    px, sp, names = {}, {}, sorted(names)
    d = date.fromisoformat(day)
    for i in range(0, len(names), R.BARS_CHUNK):
        part = names[i:i + R.BARS_CHUNK]
        z = R._download(part, d - timedelta(days=10), d + timedelta(days=1), actions=True)
        for t in part:
            x = z[t] if isinstance(z.columns, pd.MultiIndex) and t in z.columns.get_level_values(0) else z if len(part) == 1 else None
            if x is None:
                continue
            for ts, r in x.iterrows():
                at, o, v, k = str(ts.date()), r.get("Open"), r.get("Volume"), r.get("Stock Splits")
                if at == day and o and v and np.isfinite(o) and v > 0:
                    px[t] = float(o)
                if k and np.isfinite(k) and k != 1:
                    sp.setdefault(t, []).append((at, float(k)))
    return px, sp


def closes(names, day):
    """→ {종목: (종가, 20일 평균 거래대금, 마지막으로 종가가 있던 날)}"""
    if not names:
        return {}
    try:
        P = R.panel(sorted(names), day, rows=20, min_days=1, days=40)
    except RuntimeError:
        return {}                                   # 하나도 안 옴(상장폐지된 종목만 남은 때 등) → 장부의 마지막 값
    return {t: (float(c), 0. if np.isnan(v) else float(v), d) for t, c, v, d in zip(P["names"], P["close"], P["to20"], P["last"])}


def _alias(names, listed):
    """코스닥에서 코스피로 옮긴 종목은 코드 뒤가 바뀜(.KQ → .KS) → {새 이름: 계좌에 있는 이름}"""
    M = {t: t[:-1] + ("S" if t[-1] == "Q" else "Q") for t in names if t.endswith((".KS", ".KQ")) and t not in listed}
    return {z: a for a, z in M.items() if z in listed}


def _gone(p, market, day, listed, H):
    """상장폐지: 목록에 없고 5거래일 동안 종가도 없음. 아레나에서 팔 수 없어 계좌에 남고 계산에서는 뺌"""
    old = date.fromisoformat(day)
    for _ in range(5):
        old = MH.prev_trading_day(market, old)
    return sorted(t for t in H if t not in listed and p["seen"].get(t, day) <= str(old))


# ── 장 마감 계산 ─────────────────────────────────────────────────────────
def _next_day(market, day):
    return str(MH.next_trading_day(market, date.fromisoformat(day)))


def _check_due(p, day):
    return p["next"] is None or day >= p["next"] or p["todo"]


def _begin(p, kind, market, day):
    """점검일이면 다음 점검일을 정함. → 점검일인지"""
    due = _check_due(p, day)
    if kind in RC.CHECK and due:
        p["todo"], d = True, date.fromisoformat(p["next"] or day)
        while str(d) <= day:                        # 첫 점검일에서 20 · 120거래일 간격을 지킴
            for _ in range(RC.CHECK[kind]):
                d = MH.next_trading_day(market, d)
        p["next"] = str(d)
    return due


def _todo(market, day):
    """아직 day 를 계산하지 않은 계좌 → [(봇/몫, 계좌, 계획)]"""
    return [(rb, a, p) for rb, a in agents(market).items() if (p := plan(rb, a)) and (p["as_of"] or "") < day]


def _names(L):
    """계좌와 계획에 있는 종목 전부"""
    return {t for _, a, p in L for t in (*holdings(a), *(t for t, q in p["target"].items() if q), *p["want"], *p["buy"], *p["sell"], *p["dsell"], *(t for t, _ in p["dip"]))}


def _finish(rb, a, p, day, C, **new):
    """계산을 마친 계획을 저장. 끝난 종목은 지움"""
    kind, market, _ = SPEC[rb]
    H = holdings(a)
    if kind in CORE:
        p["target"] = {t: q for t, q in p["target"].items() if q}
        p["dips"] = {t: d for t, d in p["dips"].items() if t in H or t in p["target"]}
    else:
        p.update(target={t: h.qty for t, h in H.items()}, due={t: d for t, d in p["due"].items() if t in H}, until={}, k=-1)
    p["seen"] = {t: max(C[t][2] if t in C else "", p["seen"].get(t, "") or day) for t in H}
    p.update(as_of=day, status="wait", why="", **new)
    p["for"] = _next_day(market, day)
    with _LOCK:
        write(rb, a, p)


def _marks(b, C):
    """가진 종목의 종가. 자료가 없으면 마지막 값"""
    return {t: C[t][0] if t in C else p[1] for t, p in {**b.main, **b.dips}.items()}


def us_pool(x, r, P):
    """미국 하루 보유의 다음 날 대상(rules_research intra.prep9 와 같은 식): 500위 안 1년 수익 상위 20% + 거래대금 100위 안에서 5달러↑ · 1년 평균의 1.5배↑ + 실적 주도주 점수 20위"""
    with np.errstate(all="ignore"):
        base = (x["days"] >= 252) & (x["to20"] >= 5e6) & x["traded"]
        E = base & (RC.rank(x["cap"], base, True) <= 500)
        p2 = E & (RC.pct(r["mom"], E) >= .8)
        p3 = x["traded"] & (RC.rank(x["to20"], x["traded"], True) <= 100) & (P["close"] >= 5) & (x["to20"] >= 1.5 * P["to252"])
    s = np.where(np.isfinite(r["score"]), r["score"], -np.inf)
    p1 = np.zeros(len(s), bool)
    p1[np.argsort(-s, kind="stable")[:20]] = True
    return [t for t, k in zip(P["names"], (p1 & np.isfinite(s)) | p2 | p3) if k]


def us_close(day):
    L, fx = _todo("US", day), _fx("US")
    held = _names(L)
    x, names, bad, P = R.us_inputs(day, held)
    if P["cal"][-1] != day:
        raise RuntimeError(f"{day} 일봉이 아직 없음")
    r = RC.us_day(**x)
    C = {t: (float(c), float(np.nan_to_num(v)), d) for t, c, v, d in zip(names, P["close"], P["to20"], P["last"])}
    C.update(closes(held - set(C), day))
    s = np.where(np.isfinite(r["score"]), r["score"], -np.inf)
    ranked = [names[i] for i in np.argsort(-s, kind="stable")[:int(np.isfinite(s).sum())]]
    dp = np.flatnonzero(r["dip"])
    dips, up5 = [names[i] for i in dp[np.argsort(r["z"][dp], kind="stable")]], {names[i] for i in np.flatnonzero(r["up5"])}
    pool, listed = us_pool(x, r, P) if any(SPEC[rb][0] == "day" for rb, *_ in L) else [], _listed("US")
    for rb, a, _ in L:
        p, kind = plan(rb, a), SPEC[rb][0]
        if kind != "lead":
            _finish(rb, a, p, day, C, pool=pool if kind == "day" else [])
            continue
        p["gone"] = _gone(p, "US", day, listed, holdings(a))
        b, chk = _book(rb, a, p, {t: v[0] for t, v in C.items()}, fx, day), _begin(p, kind, "US", day)
        b.after_close({**{t: v[0] for t, v in C.items()}, **_marks(b, C)}, ranked, dips, bad, up5, chk, fx)
        _finish(rb, a, p, day, C, eq=b.eq, sell=sorted(b.sell), dsell=sorted(b.dsell), buy=b.buy, dip=[list(q) for q in b.dip],
                close=_marks(b, C) | {t: C[t][0] for t in b.buy} | dict(b.dip))
    return len(L)


def kr_close(day):
    L, listed = _todo("KR", day), _listed("KR")
    held = _names([z for z in L if SPEC[z[0]][0] == "small"])
    back, ranked = _alias(held, listed), []
    if any(SPEC[rb][0] == "small" and _check_due(p, day) for rb, _, p in L):
        x, names, P = R.kr_inputs(day)
        if P["cal"][-1] != day:
            raise RuntimeError(f"{day} 일봉이 아직 없음")
        ranked = [names[i] for i in RC.kr_day(**x)[:2 * SLOTS["small"]]]
        del x, P
    need = {*held, *back, *ranked} - set(back.values())
    C = closes(need, day)
    if need and max((v[2] for v in C.values()), default="") != day:
        raise RuntimeError(f"{day} 일봉이 아직 없음")
    C, ranked = {back.get(t, t): v for t, v in C.items()}, [back.get(t, t) for t in ranked]        # 계좌에 있는 이름으로
    U = R.D["Universe"]
    pool = [u.ticker for u in U.query.filter(U.market == "KR_ETF", U.cap_rank.isnot(None)).order_by(U.cap_rank)]
    for rb, a, _ in L:
        p, kind = plan(rb, a), SPEC[rb][0]
        if kind != "small":
            _finish(rb, a, p, day, C, pool=pool)
            continue
        p["gone"] = _gone(p, "KR", day, listed | set(back.values()), holdings(a))
        b, chk = _book(rb, a, p, {t: v[0] for t, v in C.items()}, 1., day), _begin(p, kind, "KR", day)
        b.after_close(_marks(b, C), ranked, chk)
        now = {*b.sell, *b.buy, *b.want}
        _finish(rb, a, p, day, C, eq=b.eq, sell=sorted(b.sell), buy=b.buy, want={t: w for t, w in p["want"].items() if t in b.want},
                close=_marks(b, C) | {t: C[t][0] for t in now if t in C}, to20={t: round(C[t][1]) for t in now if t in C})
    return len(L)


def _listed(market):
    U = R.D["Universe"]
    return {t for t, in R.D["db"].session.query(U.ticker).filter(U.market == market, U.cap_rank.isnot(None))}


def _blocked(market, day, now):
    """아직 계산할 수 없는 까닭(없으면 '')"""
    s = R.state()
    if (s.get({"US": "us_day", "KR": "kr_day"}[market]) or "") < day:
        return "종목 목록을 못 받음"
    if market == "US":
        if (s.get("index") or "") < day and s.get("sec_closed") != day:
            return "그날 SEC 접수 목록을 못 받음"
        U = R.D["Universe"]
        if R.D["db"].session.query(U.id).filter(U.market == "US", U.cik.isnot(None), U.fund_at.is_(None), U.cap_rank <= R.FUND_TOP).first():
            return "새 보고서의 재무를 다 못 받음"
    return ""


def _note(market, day, why, tries=None):
    """계산하지 못하고 있는 까닭을 남겨 둠(다음 장에서 건너뛸 때 적음)"""
    z = R.state().get("calc") or {}
    old = z.get(market) or {}
    new = dict(day=day, why=why, tries=(old.get("tries", 0) if old.get("day") == day else 0) if tries is None else tries)
    if new != old:
        R.save_state(calc={**z, market: new})


def _sec_day(day):
    c = R.sec_closed(day)
    if c:
        R.save_state(sec_closed=day)
    elif c is None:
        raise RuntimeError("SEC 접수 목록 확인 실패")
    return int(bool(c))


def calc(now):
    """장 마감 계산 차례면 (이름, 함수, {}). 두 시장이 모두 쉴 때만"""
    if not R._quiet(now) or not agents():
        return None
    ok = lambda job: time.time() >= R._mem["retry"].get(job, 0)
    for m, f in (("US", us_close), ("KR", kr_close)):
        day, job = R._closed_day(m, now, 90), f"calc {m}"
        if _memo.get(job) == day or not ok(job):
            continue
        if not _todo(m, day):
            _memo[job] = day
            continue
        why = _blocked(m, day, now)
        if why:
            _note(m, day, why)
            R._mem["retry"][job] = time.time() + 120
            n = now.astimezone(R.ET)
            if "SEC" in why and (str(n.date()) > day or n.hour >= 23) and ok("secday"):
                R._mem["retry"]["secday"] = time.time() + 1800
                return "secday", lambda: _sec_day(day), {}
            continue
        z = (R.state().get("calc") or {}).get(m) or {}
        n = z.get("tries", 0) if z.get("day") == day else 0
        if n >= MAX_TRY:
            continue

        def run():
            _note(m, day, "계산이 도중에 끊김", n + 1)
            _memo.pop("daily", None)
            _memo.pop("min", None)
            try:
                r = f(day)
            except Exception as e:
                R.D["db"].session.rollback()
                _note(m, day, f"계산 실패: {str(e)[:120]}")
                raise
            _note(m, day, "", 0)
            return r
        return job, run, {}
    return None


# ── 다음 장: 시가로 목표 주수 정하기 ─────────────────────────────────────
def _minute(market, now):
    """→ (오늘 날짜, 개장 뒤 몇 분째, 정규장 길이). 휴장이면 (날짜, None, 0)"""
    n = now.astimezone(R.KST if market == "KR" else R.ET)
    w = MH.session_window(market, n.date())
    if not w:
        return str(n.date()), None, 0
    a, z = (h * 60 + m for h, m in w)
    return str(n.date()), n.hour * 60 + n.minute - a, z - a


def _odd(market, r):
    """전날 종가와 시가의 비가 하루에 나오기 어려운 값(아직 안 알려진 분할 · 권리락일 수 있음)"""
    return not (.69 < r < 1.31 if market == "KR" else .6 < r < 1.67)


def _needs_to20_fix(rb, p, day):
    """조용한 소형주: 살 종목은 있는데 거래대금 자료가 하나도 없어 오늘 목표가 빈 채로 끝난 계획. 다시 정하면 to20 이나 why 가 남으므로 한 번만"""
    return SPEC[rb][0] == "small" and p["set"] == day and not p["target"] and bool(p["want"]) and not p["why"] and not any(p["to20"].get(t) for t in p["want"])


def decide(market, day, minute, late=False):
    """목표를 아직 안 정한 계좌마다 시가로 목표 주수를 정함. 시가가 없는 종목이 있으면 개장 30분까지 기다림. late = 시가를 끝내 못 받아 새로 사지 않고 이어 가던 것만"""
    L = [(rb, a, p) for rb, a in agents(market).items() if (p := plan(rb, a))["set"] != day or not late and _needs_to20_fix(rb, p, day)]
    core, fx = [z for z in L if SPEC[z[0]][0] in CORE], _fx(market)
    names, back, to20 = _names(L), {}, {}
    quotes = R.kr_quotes() if market == "KR" and core and not late else {}
    px, sp = day_bars(names, day) if names and not late else ({}, {})
    listed = set(quotes) or _listed(market)
    if quotes:
        back = _alias(names, listed)
        quotes = {back.get(t, t): q for t, q in quotes.items()}
        listed |= set(back.values())
        px = {t: quotes[t]["open"] for t in names if t in quotes and quotes[t]["open"] and not quotes[t]["halted"]}
    orders = {t for _, _, p in core for t in (*p["sell"], *p["dsell"], *p["buy"], *p["want"], *(t for t, _ in p["dip"]))}
    miss = [t for t in orders if t not in px and t in listed and not (quotes.get(t) or {}).get("halted")]
    if miss and minute < OPEN_ALL:
        R._mem["retry"][f"open {market}"] = time.time() + 180
        return 0
    if market == "KR" and not late:                 # 예전 장부에서 이어받은 종목 등 거래대금이 빈 것은 전 거래일 기준으로 다시 받음
        miss_to20, new = {t for rb, _, p in core if SPEC[rb][0] == "small" for t in (*p["want"], *p["sell"], *p["buy"]) if not p["to20"].get(t)}, {a: z for z, a in back.items()}
        C = closes({new.get(t, t) for t in miss_to20}, str(MH.prev_trading_day(market, date.fromisoformat(day)))) if miss_to20 else {}
        to20 = {back.get(t, t): round(v[1]) for t, v in C.items() if v[1] > 0}
    for rb, a, _ in L:
        update(rb, a, lambda p: _decide(rb, a, p, market, day, fx, px, sp, quotes, late, to20))
    return len(L)


def _decide(rb, a, p, market, day, fx, px, sp, quotes, late, to20):
    kind, prev = SPEC[rb][0], str(MH.prev_trading_day(market, date.fromisoformat(day)))
    H, ok = holdings(a), p["for"] == day and not late          # ok = 어젯밤 계산이 오늘 것이고 시가도 있음
    p["splits"] = [[t, d] for t, h in H.items() for d, _ in sp.get(t, []) if d > (h.day or day)]
    p.update(set=day, why="개장 60분 안에 시가를 못 받음" if late else "" if ok or p["for"] is None else (((R.state().get("calc") or {}).get(market) or {}).get("why") or "장 마감 계산이 돌지 못함(서버가 쉼)"))
    if kind not in CORE:
        return
    cut = {t: r for t, x in sp.items() for d, r in x if d == day}
    done = {t for _, t, _, d in _splits(a.id) if str(d) == day}                       # 오늘 분할을 계좌가 이미 맞춘 종목
    close = {t: c / cut[t] if t in cut and (t in done or t not in H) else c for t, c in p["close"].items()}
    odd = {t for t in px if close.get(t) and (t in cut and t in H and t not in done or _odd(market, px[t] / close[t]))}       # 아직 안 맞춘 분할이거나, 하루에 나오기 어려운 값
    b, P = _book(rb, a, p, close, fx, prev), {t: v for t, v in px.items() if t not in odd}
    b.i, b.eq, b.buy = 1, p["eq"] or b.eq, p["buy"] if ok else []       # b.i: 어제 종가(0) 다음 장
    if kind == "lead":
        b.bc, b.dip = PAD["US"], [(t, close.get(t, c)) for t, c in p["dip"]] if ok else []
        b.at_open(P, fx)
        p["dips"] = {t: day if q[2] == b.i else p["dips"][t] for t, q in b.dips.items()}      # 같은 날 팔고 다시 산 것은 오늘부터 다시 셈
        p["target"] = {t: q[0] for t, q in {**b.main, **b.dips}.items() if t not in b.sell | b.dsell or t in odd}
    else:                                           # 상 · 하한가: 오늘 기준가(상한가와 하한가의 가운데)에서 29% 이상
        base = {t: (q["upper"] + q["lower"]) / 2 for t, q in quotes.items() if t in P and q["upper"] and q["lower"]}
        b.bc, old = max(b.bc, PAD["KR"]), dict(p["want"])
        p["to20"].update({t: to20[t] for t in (*old, *p["sell"], *p["buy"]) if t in to20 and not p["to20"].get(t)})
        b.at_open(P, p["to20"], {t for t, v in base.items() if P[t] >= v * 1.29}, {t for t, v in base.items() if P[t] <= v * .71})
        now, p["target"], p["want"] = {t for _, w, t, *_ in b.log if w == "사기"}, {t: q[0] for t, q in b.main.items()}, {}
        for t in dict.fromkeys((*old, *b.given)):   # 산 순서대로. 오늘 목표를 다 못 채우면 다음 거래일에 계좌의 산 돈을 다시 재서 이어 감
            if t in b.want or t in now:
                p["want"][t] = [*(old[t][:2] if t in old else (b.given[t], day)), *([] if t in b.want else [p["target"][t]])]
    p["target"].update({t: H[t].qty for t in p["gone"] if t in H})
    p.update(sell=sorted(b.sell), dsell=sorted(b.dsell), status="done" if ok else "skip")       # sell · dsell: 오늘 못 판 것만 남김(팔고 같은 날 다시 산 것이 또 팔리지 않게)
    if ok:
        p["todo"] = False
    if odd and not p["why"]:
        p["why"] = f"분할 확인 필요 {', '.join(sorted(odd))}"
    if kind == "small" and p["want"] and not p["why"] and not any(p["to20"].get(t) for t in p["want"]):
        p["why"] = "거래대금(to20) 자료 없음"


def goals(rb, p, H, now):
    """지금 계좌가 가져야 할 주수. 정할 수 없으면(휴장, 오늘 목표를 아직 안 정함) None. 장중 봇은 팔 날의 정해진 분이 되면 0, 사는 시간이 지나면 산 만큼만"""
    kind, market, _ = SPEC[rb]
    day, minute, length = _minute(market, now)
    if minute is None or kind in CORE and p["set"] != day:
        return None
    if kind in CORE:
        return dict(p["target"])
    at, out = IR.RULE[market]["sell"] + 1 if kind == "day" else _hm(RC.EARN["sell" if length == FULL else "half_sell"]), {}
    for t in {*H, *p["target"]}:
        due = p["due"].get(t, day)
        have = H[t].qty if t in H else 0
        out[t] = 0 if due < day and kind == "earn" or due <= day and minute >= at else max(have, p["target"].get(t, 0)) if p["until"].get(t, 0) > now.timestamp() else have
    return out


# ── 장중 봇 ──────────────────────────────────────────────────────────────
def daily_bars(names, day, etf=False, end=None):
    """day 까지의 일봉 → intraday_rule 에 넣을 {종목: {o,h,l,c,v}}(320일). 그날 거래가 없던 종목은 뺌. end 가 지나면 None(다음에 이어서).
    연구와 같은 기준: 미국 주식은 분할만 반영한 값 그대로, 한국 ETF(etf)는 배당까지 반영하고 거래량은 같은 배수로 나눔"""
    import pandas as pd
    if _memo.get("daily", (0,))[0] != (day, etf, len(names)):
        _memo["daily"] = ((day, etf, len(names)), {}, list(names))
    _, out, left = _memo["daily"]
    d = date.fromisoformat(day)
    while left:
        if end and time.time() >= end:
            return None
        part = left[:R.BARS_CHUNK]
        z = R._download(part, d - timedelta(days=480), d + timedelta(days=1))
        for t in part:
            if isinstance(z.columns, pd.MultiIndex) and t not in z.columns.get_level_values(0):
                continue
            x = z[t] if isinstance(z.columns, pd.MultiIndex) else z
            x = x[x["Close"].notna()].iloc[-320:]
            if len(x) and str(x.index[-1].date()) == day and x["Volume"].iloc[-1] > 0:
                f, ok = (x["Adj Close"] / x["Close"]).to_numpy(float) if etf else 1., (x["Volume"] > 0).to_numpy()
                out[t] = {k: np.where(ok, x[c].to_numpy(float) * f, np.nan) for k, c in (("o", "Open"), ("h", "High"), ("l", "Low"))}
                out[t] |= {"c": x["Close"].to_numpy(float) * f, "v": np.where(ok, x["Volume"].to_numpy(float) / f, np.nan)}
        del left[:R.BARS_CHUNK]
        time.sleep(R.BARS_PAUSE)
    if len(out) < len(names) * .8:                  # 한 묶음이 통째로 빠지면 순위가 틀어짐
        del _memo["daily"]
        raise RuntimeError(f"일봉이 덜 옴 {len(out)}/{len(names)}")
    return out


def _bars(market, day):
    """오늘 받은 분봉 {종목: [어디까지 받았는지, 봉(토스 값 그대로), 못 받은 횟수]}. 메모리에만 둠(다시 켜지면 다시 받음)"""
    if _memo.get("min", (0,))[0] != (market, day):
        _memo["min"] = ((market, day), {})
    return _memo["min"][1]


def _live(t, market, day, until):
    """오늘 until 분째 앞까지의 분봉(받은 것 뒤만 이어 받음). 거래량은 연구 자료의 크기로"""
    import bots.rule_volume as V
    import services.toss_api as toss
    x = _bars(market, day).setdefault(t, [0, [], 0])
    if x[0] < until:
        if not toss.is_enabled():
            raise RuntimeError("토스 키 없음")
        v = V.minute_bars(t, market, day, until=until, have=x[1])
        x[:] = [x[0], x[1], x[2] + 1] if v is None else [until, v, 0]
    return [(*q[:5], q[5] * (US_VOLUME if market == "US" else 1)) for q in x[1] if q[0] < until]


def _pull(names, market, day, until, end, least=None):
    """모두 until 분째 앞까지 받아 둠(least 가 있으면 거기까지라도 받은 종목은 넘어감). 못 받은 종목은 한 번 더. → 다 끝났는지(end 가 지나면 False)"""
    L, least = _bars(market, day), least or until
    left = sorted((t for t in names if t not in L or L[t][0] < least and L[t][2] < 2), key=lambda t: t in L and L[t][2])      # 답이 없는 종목이 앞을 막지 않게
    while left:
        if time.time() >= end:
            return False
        t = left.pop(0)
        _live(t, market, day, until)
        if L[t][0] < least and L[t][2] < 2:
            left.append(t)
    return True


def _whole(names, market, day, until):
    """받은 종목 → ({종목: 분봉}, 못 받은 종목). 많이 빠지면 순위가 틀어지므로 멈추고 다시 받음"""
    L = _bars(market, day)
    miss = sorted(t for t in names if L[t][0] < until)
    for t in miss:                                  # 다음 판단 때는 다시 받아 봄
        L[t][2] = 0
    if len(miss) > max(2, len(names) * .05) or miss and len(miss) == len(names):
        raise RuntimeError(f"분봉이 덜 옴 {len(names) - len(miss)}/{len(names)}")
    return {t: x for t in names if t not in miss and (x := _live(t, market, day, until))}, miss


def _hm(hm):
    h, m = map(int, hm.split(":"))
    return h * 60 + m - 570                         # 뉴욕 9:30 에서 몇 분


def _have(p, H):
    """가진 종목과 지금 사는 중인 종목"""
    return {*H, *(t for t, q in p["target"].items() if q and p["until"].get(t, 0) > EX._now())}


def _take(rb, a, names, last, day, hold, **mark):
    """고른 종목의 목표 주수와 팔 날을 적음. 한 칸 = 그날 시작 금액 ÷ 5(현금이 모자라면 있는 만큼, 한 칸의 5% 도 안 되면 안 삼). last = {종목: 마지막 분봉 값}"""
    import services.toss_api as toss
    kind, market, _ = SPEC[rb]
    now, fx, due = toss.get_prices(names, timeout=3) or {} if names else {}, _fx(market), date.fromisoformat(day)
    for _ in range(hold):
        due = MH.next_trading_day(market, due)

    def f(p):
        H = holdings(a)
        have, slot = _have(p, H), float(a.daily_start_equity_krw or EX.equity_krw(a.id)) / SLOTS[kind]
        free = cash_of(a, fx if market == "US" else None)
        for t in have:                              # 사는 중인 것의 돈은 뺌
            free -= max(0, p["target"].get(t, 0) - (H[t].qty if t in H else 0)) * p["close"].get(t, 0) * fx * (1 + PAD[market])
        for t in names:
            px = (now.get(t) or {}).get("price") or last[t]
            q = int(min(slot, free / (1 + PAD[market])) // (px * fx)) if len(have) < SLOTS[kind] and free >= slot * .05 and t not in have else 0
            if q > 0:
                p["target"][t], p["due"][t], p["until"][t], p["close"][t] = q, str(due), EX._now() + BUY_FOR, px
                have.add(t)
                free -= q * px * fx * (1 + PAD[market])
        p.update(mark)
    return update(rb, a, f)


def _bought(a, market, day):
    """오늘 산 종목"""
    O, d = EX.M("ArenaOrder"), date.fromisoformat(day)
    since = EX._utc_naive(datetime(d.year, d.month, d.day, tzinfo=R.KST if market == "KR" else R.ET).timestamp())
    return [t for t, in O.query.filter(O.agent_id == a.id, O.side == "BUY", O.fill_qty > 0, O.created_at >= since).with_entities(O.ticker).distinct()]


def pre_step(rb, a, day, minute):
    """일봉과 분봉을 몇 종목씩 미리 받아 둠"""
    market, p, end = SPEC[rb][1], plan(rb, a), time.time() + R.STEP_SEC
    if len(_have(p, holdings(a))) < SLOTS["day"]:
        D = daily_bars(p["pool"], str(MH.prev_trading_day(market, date.fromisoformat(day))), market == "KR", end)
        if D is None or not _pull(D, market, day, minute, end, 1):
            return 0
        for x in _bars(market, day).values():
            x[2] = 0
    _memo[f"pre {market}"] = day
    return 1


def day_step(rb, a, day, minute):
    """하루 보유: 판단할 분봉이 끝날 때마다 점수를 매김. 지금 바로 주문하므로 늦어서 지나친 때는 다시 보지 않고 마지막 것만"""
    end, market, p = time.time() + HOLD, SPEC[rb][1], plan(rb, a)
    k, have, got, last = max(x for x in IR.RULE[market]["buy"] if x < minute), _have(p, holdings(a)), [], {}
    if len(have) < SLOTS["day"]:
        D = daily_bars(p["pool"], str(MH.prev_trading_day(market, date.fromisoformat(day))), market == "KR", end)
        if D is None or not _pull(D, market, day, k + 1, end):
            return 0                                # 덜 받음: 다음 차례에 이어서
        bars, miss = _whole(D, market, day, k + 1)
        if miss:
            R.log(f"{market} 분봉을 못 받음 {', '.join(miss)}")
        model = IR.load_model(os.path.join(os.path.dirname(__file__), f"intraday_{market.lower()}.json"))
        got = [t for t, _ in IR.pick(model, market, k, D, bars, held=sorted(have), done=_bought(a, market, day))]
        last = {t: bars[t][-1][4] for t in got}
    _take(rb, a, got, last, day, 1, k=k)
    return len(got)


def earn_step(rb, a, day, minute):
    """미국 실적 급등주: 10시 1분에 공시 목록을 직접 이어 받고 나서 고름. 받을 것이 많으면 여러 차례로 나눔"""
    end, w = time.time() + HOLD, _memo.get("earn work")
    if not w or w["day"] != day:
        R.scan_8k()
        ciks, ok = R.earn_reports(day)
        if not ok:
            if minute < _hm(RC.EARN["signal"]) + 9:     # 이 뒤로는 scan_8k 가 다음 날 것을 봄
                raise RuntimeError("실적 공시 목록을 다 못 봄")
            update(rb, a, lambda p: p.update(k=0, why="실적 공시 목록을 다 못 봄"))
            return 0
        U, best = R.D["Universe"], {}
        for u in U.query.filter(U.market == "US", U.cik.in_(sorted(ciks)), U.cap_rank <= RC.EARN["rank"]):
            if u.cik not in best or (u.turnover or 0) > (best[u.cik].turnover or 0):       # 종류가 둘인 회사는 거래가 많은 쪽
                best[u.cik] = u
        rank_ = {u.ticker: u.cap_rank for u in best.values()}
        w = _memo["earn work"] = dict(day=day, rank=rank_, left=sorted(rank_), C={})
    prev = str(MH.prev_trading_day("US", date.fromisoformat(day)))
    while w["left"]:
        if time.time() >= end:
            return 0
        part = w["left"][:R.BARS_CHUNK]
        C = closes(part, prev)
        if len(part) >= 5 and not C:
            raise RuntimeError("일봉을 하나도 못 받음")
        w["C"].update(C)
        del w["left"][:R.BARS_CHUNK]
    m = _hm(RC.EARN["buy"])
    C = {t: x for t, x in w["C"].items() if x[2] == prev and x[1] >= RC.EARN["to20"]}      # 거래대금이 모자란 종목은 어차피 못 고르므로 분봉도 안 받음
    if not _pull(C, "US", day, m, end):
        return 0
    bars, miss = _whole(C, "US", day, m)
    got = RC.earn_pick([(t, C[t][0], x[-1][4], sum(q[4] * q[5] for q in x), C[t][1], w["rank"][t]) for t, x in bars.items()], sorted(_have(plan(rb, a), holdings(a))))
    _take(rb, a, got, {t: bars[t][-1][4] for t in got}, day, RC.EARN["hold"], k=0, why=f"분봉을 못 받음 {', '.join(miss)}" if miss else "")
    _memo.pop("earn work")
    return len(bars)


def urgent(now):
    """시각이 정해진 일 하나 (이름, 함수, {}) 또는 None"""
    import bots.rule_launch as L
    ok = lambda job: time.time() >= R._mem["retry"].get(job, 0)
    for m in ("US", "KR"):
        day, k, n = _minute(m, now)
        if k is None or not OPEN_FROM <= k < n:
            continue
        P = [(rb, a, plan(rb, a), SPEC[rb][0]) for rb, a in agents(m).items()]
        times = IR.RULE[m]["buy"]
        for rb, a, p, kind in P:
            if p["for"] != day:                     # 어젯밤 계산이 없으면 새로 고르지 않음
                continue
            if kind == "day" and n == FULL:         # 반일장 오후에는 사지 않음
                if k > times[0] and p["k"] != max(x for x in times if x < k) and ok(f"intra buy {m}"):
                    return f"intra buy {m}", lambda: day_step(rb, a, day, k), {}
            if kind == "earn" and p["k"] < 0 and _hm(RC.EARN["buy"]) <= k < 90 and ok("intra earn"):
                return "intra earn", lambda: earn_step(rb, a, day, k), {}
        if any(p["set"] != day for _, _, p, _ in P):
            if k >= OPEN_END:
                return f"late {m}", lambda: decide(m, day, k, True), {}
            if ok(f"open {m}"):
                return f"open {m}", lambda: decide(m, day, k), {}
        elif any(_needs_to20_fix(rb, p, day) for rb, _, p, _ in P) and ok(f"open {m}"):      # 개장 60분이 지났어도 한 번 다시 정함
            return f"open {m}", lambda: decide(m, day, k), {}
        for rb, a, p, kind in P:
            if kind == "day" and n == FULL and p["for"] == day and times[0] - PRE <= k <= times[0] and _memo.get(f"pre {m}") != day and ok(f"intra pre {m}"):
                return f"intra pre {m}", lambda: pre_step(rb, a, day, k), {}
    return L.mail(now)


# ── 다른 곳에서 읽는 것 ──────────────────────────────────────────────────
def us_day_pool():
    """미국 하루 보유의 가장 최근 대상 종목. 이레 넘게 지난 것이면 []. 커스텀 봇의 '미국 규칙 봇 후보'"""
    for rb, a in agents("US", ("day",)).items():
        p = plan(rb, a)
        if p["pool"] and p["as_of"] and date.fromisoformat(p["as_of"]) >= EX.kst_date(EX._now()) - timedelta(days=7):
            return p["pool"]
    return []


def report():
    """소유자 확인 화면: 계좌마다 계획 · 보유 · 최근 주문. 외부 호출 없음"""
    import bots.rule_launch as L
    O, out = EX.M("ArenaOrder") if EX.D.get("models") else None, []
    for rb, a in agents().items():
        p, (bot, sub) = plan(rb, a), rb.split("/")
        out.append({"bot": NAMES[bot] + (f" ({SUBS[sub]})" if len(BOOKS[bot]) > 1 else ""), "account": a.slug, **{k: p[k] for k in ("as_of", "for", "set", "status", "why", "eq", "target", "sell", "dsell", "buy", "dip", "want", "due", "gone")},
                    "next_check": p["next"], "to20_count": len(p["to20"]), "holdings": {t: {"shares": h.qty, "avg": h.avg, "since": h.day} for t, h in holdings(a).items()},
                    "orders": [{"at": EX._epoch(o.created_at), "ticker": o.ticker, "side": o.side, "status": o.status, "qty": o.req_qty, "filled": o.fill_qty, "price": EX.s4(o.fill_price), "why": o.reject_reason}
                               for o in O.query.filter_by(agent_id=a.id).order_by(O.id.desc()).limit(40)]})
    return {"launch": L.status(), "calc": R.state().get("calc"), "books": out}
