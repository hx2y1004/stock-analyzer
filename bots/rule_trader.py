"""실험실 새 규칙 봇. 가상 장부만 다룸 — 전환 전에는 숨긴 장부, 전환을 마치면 그 장부가 이름만 바뀌어 정식 장부(계좌 · 알림 · 전환은 rule_launch).

순환 스레드가 rule_data.tick 을 거쳐 부름(새 스레드 없음, 봇 작업 중이면 안 부름). 하루의 차례:
  장 마감 계산(calc) : 두 시장이 모두 쉴 때. 미국은 그날 SEC 접수 목록까지 받은 뒤. 장부를 종가로 매기고 다음 장 주문을 적음
  다음 장(urgent)    : 시가로 팔기 → 사기, 5분 뒤 값 기록, 장중 봇의 정해진 시각 일
  장중 봇            : 분봉 미리 받기 → 고르기(고른 것을 저장) → 다음 분이 끝나면 사기. 한 번에 HOLD 초쯤만 하고 나머지는 다음 차례에 이어서
고르기 · 장부 계산은 rule_core · rule_book · intraday_rule 을 그대로 부르고, 여기에는 때 · 자료 · 저장만 있음.
저장: rule_sub_book = 장부(봇 × 나눈 몫), rule_state = 판단한 날마다 한 줄 {몫: 다음 장 주문 · 체결 · 까닭}, rule_slippage_log = 5분 뒤 값.
"""
import json
import os
import time
from datetime import date, datetime, timedelta

import numpy as np

import bots.intraday_rule as IR
import bots.rule_book as RB
import bots.rule_core as RC
import bots.rule_data as R
import market.market_hours as MH

RULE_LAUNCH_DATE = "2026-12-29"                 # 예전 봇을 끄고 전환하는 날(YYYY-MM-DD). 비어 있으면 언제까지나 숨긴 장부만 씀
START_DATE = "2026-12-28"                       # 기록상 시작일(처음 사고판 날). 화면 표시에만 씀
DRY = "dry:"                                    # 숨겨 돌리는 장부의 이름 앞머리. 전환할 때 앞머리만 떼고 그대로 이어 씀
NAMES = {"rule_us_lead": "실적 주도주", "rule_kr_small": "조용한 소형주", "rule_hybrid": "혼합",
         "rule_us_intraday": "미국 장중 매매", "rule_kr_intraday": "한국 장중 매매"}
RULE_KEYS = ON = tuple(NAMES)                    # ON = 켜 둔 봇
BOOKS = {"rule_us_lead": {"us": ("lead", "US", 1e8)}, "rule_kr_small": {"kr": ("small", "KR", 1e8)},
         "rule_hybrid": {"us": ("lead", "US", 5e7), "kr": ("small", "KR", 5e7)},
         "rule_us_intraday": {"day": ("day", "US", 5e7), "earn": ("earn", "US", 5e7)}, "rule_kr_intraday": {"day": ("day", "KR", 1e8)}}
SUBS = {"us": "미국", "kr": "한국", "day": "하루 보유", "earn": "실적 급등주"}
KR_ETF_COST = .0013 / 2                         # 장부 비용(왕복 0.13%). 사는 기준은 intraday_rule.round_trip 이 값마다 따로 셈
BUY_DAYS = 20                                   # 조용한 소형주를 나눠 사는 기한(거래일). rule_book.daily_limit 의 설명
OPEN_FROM, OPEN_ALL, OPEN_END = 6, 30, 60       # 개장 뒤 몇 분: 시가 체결 시작 · 시가가 아직 없는 종목을 기다리는 끝 · 포기
MAX_TRY = 6
FULL = 390
US_VOLUME = 1 / .82                             # 토스 미국 분봉 거래량을 연구 자료의 크기로(2026-12 같은 종목 · 같은 날 비교에서 0.82배)
PRE = 45                                        # 첫 판단 몇 분 전부터 분봉을 미리 받을지(미국 15:00, 한국 12:15)
HOLD = 40                                       # 장중 일이 순환 스레드를 한 번에 붙잡는 시간(초). 넘으면 다음 차례에 이어서
WAIT = RC.EARN["wait_min"]                      # 살 값을 기다리는 분 수. 이 안에 거래가 없으면 안 삼(하루 보유 · 한국 장중도 연구에서 5분)
_memo = {}


# ── 장부 ─────────────────────────────────────────────────────────────────
class SlowSmall(RB.Small):
    """조용한 소형주를 하루 거래대금의 5% 까지만 나눠 사고팖(PLAN84). 한도에 걸리지 않으면 rule_book.Small 과 같은 거래.
    want = {종목: [남은 금액, 사기 시작한 날 번호]}. 다 못 판 종목은 자리로 세지 않음(파는 데 오래 걸려도 새 종목을 사기 시작)"""
    def __init__(s, *a, **k):
        super().__init__(*a, **k)
        s.want = {}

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
                s.want[t] = [w, s.i]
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


class Slots(RB.Book):
    """장중 규칙의 장부: 5칸, 한 칸 = 전날 마감 금액 ÷ 5(현금이 모자라면 있는 만큼, 한 칸의 5% 도 안 되면 안 삼)"""
    def __init__(s, cash, cost, n=IR.SLOTS):
        super().__init__(cash, n, cost, cost)

    def after_close(s, close, fx):
        s._mark(close, fx)
        s.i += 1

    def buy_one(s, t, px, fx, why):
        slot, free = s.eq / s.n, max(s.cash, 0)
        q = int(min(slot, free / (1 + s.bc)) // (px * fx)) if len(s.main) < s.n and free >= slot * .05 and t not in s.main else 0
        if q > 0:
            s._in(s.main, t, q, px, fx, why)
        return q

    def sell_one(s, t, px, fx, why):
        s._out(s.main, t, px, fx, why)


def new_book(kind, market, cash):
    if kind == "lead":
        b = RB.Lead(cash)
    elif kind == "small":
        b = SlowSmall(cash)
    else:
        b = Slots(cash, RB.Lead().bc if market == "US" else KR_ETF_COST)
    # 규칙 밖의 것: 매긴 날, 다음 점검일, 점검 결과를 아직 사고팔지 못함, 산 날, 이미 맞춘 분할, 마지막으로 종가가 있던 날, 팔 날, 평균 매수가(화면용)
    b.extra = dict(as_of=None, next=None, todo=False, bought={}, split=[], seen={}, due={}, cost={}, start=cash)
    return b


FIELDS = ("eq", "main", "dips", "sell", "dsell", "buy", "dip", "i", "want")


def launch_day():
    """예전 봇을 끄고 전환하는 날. 비어 있으면 None. 미뤄진 날은 rule_launch 가 적어 둠"""
    import bots.rule_launch as L
    return L.day()


def ledger(bot):
    """지금 쓰는 장부 이름. 전환을 마치기 전에는 날짜와 상관없이 숨긴 장부"""
    import bots.rule_launch as L
    return bot if L.launched() else DRY + bot


def _commit(books):
    """저장. 정식으로 시작한 뒤에는 계좌도 같은 순간에 장부 값으로"""
    import bots.rule_launch as L
    L.mirror(books)
    R.D["db"].session.commit()


def load_book(key, sub):
    """→ 장부. 없으면 처음 돈으로 새로 만듦(저장은 save 때)"""
    kind, market, cash = BOOKS[key.removeprefix(DRY)][sub]
    b = new_book(kind, market, cash)
    r = R.D["SubBook"].query.filter_by(bot_key=key, sub_key=sub).first()
    if r:
        z = json.loads(r.holdings_json)
        for k in FIELDS:
            if k in z and hasattr(b, k):
                setattr(b, k, set(z[k]) if isinstance(getattr(b, k), set) else [tuple(x) if isinstance(x, list) else x for x in z[k]] if isinstance(z[k], list) else z[k])
        b.cash, b.extra = r.cash_krw, {**b.extra, **z["extra"]}
        if "cost" not in z["extra"]:                # 평균 매수가를 적기 전에 산 것
            b.extra["cost"] = _old_cost(key, sub, {**b.main, **b.dips})
    b.key, b.sub, b.kind, b.market = key, sub, kind, market
    return b


def paid(cost, t, w, q, px):
    """사고판 것 하나를 cost = {종목: [주수, 평균 매수가]} 에 더함(나눠 사면 가중평균). → 판 것이면 그 종목의 평균 매수가"""
    n, a = cost.get(t, (0, 0.))
    if w == "사기":
        cost[t] = [n + q, (n * a + q * px) / (n + q)]
        return None
    if n > q:
        cost[t] = [n - q, a]
    else:
        cost.pop(t, None)
    return a or None


def _old_cost(key, sub, have):
    """지난 체결에서 평균 매수가를 되짚음. 그 사이 분할이 있었으면 지금 주수에 맞춤"""
    cost = {}
    for r in R.D["State"].query.filter_by(bot_key=key).order_by(R.D["State"].check_date):
        for t, w, q, px, _ in json.loads(r.orders_json).get(sub, {}).get("fills", []):
            paid(cost, t, w, q, px)
    return {t: [p[0], cost[t][1] * cost[t][0] / p[0]] for t, p in have.items() if t in cost and p[0]}


def save_book(b):
    T, s = R.D["SubBook"], R.D["db"].session
    r = T.query.filter_by(bot_key=b.key, sub_key=b.sub).first()
    if r is None:
        r = T(bot_key=b.key, sub_key=b.sub)
        s.add(r)
    have = {**b.main, **b.dips}
    for k in ("bought", "seen", "due", "cost"):
        b.extra[k] = {t: v for t, v in b.extra[k].items() if t in have}
    b.extra["split"] = [x for x in b.extra["split"] if x.split("|")[0] in have]
    r.cash_krw, r.updated_at = b.cash, R._utcnow()
    r.holdings_json = json.dumps({**{k: sorted(v) if isinstance(v, set) else v for k in FIELDS if (v := getattr(b, k, None)) is not None}, "extra": b.extra}, ensure_ascii=False)


def entry(key, day):
    """판단한 날 한 줄 → (행, {몫: 내용}). 없으면 (None, {})"""
    r = R.D["State"].query.filter_by(bot_key=key, check_date=str(day)).first()
    return r, json.loads(r.orders_json) if r else {}


def save_entry(key, day, sub, e, nxt=None):
    r, z = entry(key, day)
    if r is None:
        r = R.D["State"](bot_key=key, check_date=str(day))
        R.D["db"].session.add(r)
    z[sub] = e
    r.orders_json, r.updated_at = json.dumps(z, ensure_ascii=False), R._utcnow()
    if nxt:
        r.next_check_date = min(nxt, r.next_check_date or nxt)
    R.D["db"].session.flush()


def subs(market, kinds):
    """켜 둔 봇의 (장부 이름, 몫)"""
    return [(ledger(bot), sub) for bot in ON for sub, (kind, m, _) in BOOKS[bot].items() if m == market and kind in kinds]


def fills(b, day, e):
    """이번에 사고판 것을 그날 줄에 더함: [종목, 사기/팔기, 주수, 값, 까닭]. 산 날과 평균 매수가도 적어 둠(e["avg"] = 판 종목의 평균 매수가)"""
    for _, w, t, q, px, why in b.log:
        e["fills"].append([t, w, q, px, why])
        a = paid(b.extra["cost"], t, w, q, px)
        if a:
            e.setdefault("avg", {})[t] = a
        if w == "사기":
            b.extra["bought"].setdefault(t, day)
            b.extra["seen"][t] = day
        elif a and t not in b.extra["cost"]:        # 다 판 날 다시 산 종목은 산 날도 새로
            b.extra["bought"].pop(t, None)
    b.log = []


def _fx(market):
    v = R.D["fx"]() if market == "US" else 1.
    if not v:
        raise RuntimeError("환율을 못 받음")
    return float(v)


# ── 일봉으로 보는 것: 분할 · 오늘 시가 · 가진 종목의 종가 ─────────────────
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


def do_splits(b, sp, day, fx):
    """산 날 뒤에 난 분할을 한 번만 맞춤. 단주는 현금으로. → {오늘 나뉜 종목: 비율}(장부 밖 종목도)"""
    for t in {**b.main, **b.dips}:
        for at, r in sp.get(t, []):
            if f"{t}|{at}" in b.extra["split"] or not b.extra["bought"].get(t, day) < at <= day:
                continue
            b.split(t, r)
            for box in (b.main, b.dips):
                if t in box:
                    q = int(box[t][0] + 1e-9)
                    b.cash += (box[t][0] - q) * box[t][1] * fx
                    box[t][0] = q
                    if t in b.extra["cost"]:
                        b.extra["cost"][t] = [q, b.extra["cost"][t][1] / r]
                    if not q:
                        del box[t]
            b.extra["split"].append(f"{t}|{at}")
    return {t: r for t, L in sp.items() for at, r in L if at == day}


def closes(names, day):
    """→ {종목: (종가, 20일 평균 거래대금, 마지막으로 종가가 있던 날)}"""
    if not names:
        return {}
    try:
        P = R.panel(sorted(names), day, rows=20, min_days=1, days=40)
    except RuntimeError:
        return {}                                   # 하나도 안 옴(상장폐지된 종목만 남은 때 등) → 장부의 마지막 값
    return {t: (float(c), 0. if np.isnan(v) else float(v), d) for t, c, v, d in zip(P["names"], P["close"], P["to20"], P["last"])}


def _moved(b, e, listed):
    """코스닥에서 코스피로 옮긴 종목은 코드 뒤가 바뀜(.KQ → .KS). 장부와 주문의 이름을 바꿈"""
    M = {t: t[:-1] + ("S" if t[-1] == "Q" else "Q") for t in {*b.main, *e["sell"], *e["buy"], *b.want} if t not in listed}
    M = {a: z for a, z in M.items() if z in listed}
    for a, z in M.items():
        for d in (b.main, b.want, e["to20"], *(b.extra[k] for k in ("bought", "seen", "due", "cost"))):
            if a in d:
                d[z] = d.pop(a)
        if a in b.sell:
            b.sell = b.sell - {a} | {z}
        b.buy = [z if t == a else t for t in b.buy]


def _gone(b, day, listed):
    """상장폐지: 목록에 없고 5거래일 동안 종가도 없음 → {종목: 정리할 값}. 한국은 마지막 값의 절반(연구와 같음)"""
    old = date.fromisoformat(day)
    for _ in range(5):
        old = MH.prev_trading_day(b.market, old)
    return {t: p[1] * (.5 if b.market == "KR" else 1) for t, p in {**b.main, **b.dips}.items()
            if t not in listed and b.extra["seen"].get(t, day) <= str(old)}


# ── 장 마감 계산 ─────────────────────────────────────────────────────────
def _next_day(market, day):
    return str(MH.next_trading_day(market, date.fromisoformat(day)))


def _check_due(b, day):
    x = b.extra
    return x["next"] is None or day >= x["next"] or x["todo"]


def _begin(b, day):
    """장부를 이번 판단 날로 옮김. 계산을 거른 날도 날 수로 셈. → 점검일인지"""
    x, due = b.extra, _check_due(b, day)
    if x["as_of"]:
        d = date.fromisoformat(x["as_of"])
        while (d := MH.next_trading_day(b.market, d)) < date.fromisoformat(day):
            b.i += 1
    if b.kind in RC.CHECK and due:
        x["todo"], d = True, date.fromisoformat(x["next"] or day)
        while str(d) <= day:                        # 첫 점검일에서 20 · 120거래일 간격을 지킴
            for _ in range(RC.CHECK[b.kind]):
                d = MH.next_trading_day(b.market, d)
        x["next"] = str(d)
    x["as_of"] = day
    return due


def _finish(b, day, e, C):
    for t, (_, _, last) in C.items():
        if t in b.main or t in b.dips:
            b.extra["seen"][t] = max(last, b.extra["seen"].get(t, last))
    save_book(b)
    save_entry(b.key, day, b.sub, {"for": _next_day(b.market, day), "status": "wait", "eq": round(b.eq), "cash": round(b.cash), "fills": [], **e}, b.extra["next"])


def _books(market, day):
    L = [load_book(*x) for x in subs(market, ("lead", "small", "day", "earn"))]
    return [b for b in L if (b.extra["as_of"] or "") < day]


def _mark_prices(b, C):
    """가진 종목의 종가. 자료가 없으면 장부의 마지막 값"""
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
    B, fx = _books("US", day), _fx("US")
    held = {t for b in B for t in (*b.main, *b.dips)}
    _, sp = day_bars(held, day) if held else ({}, {})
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
    pool = us_pool(x, r, P) if any(b.kind == "day" for b in B) else []
    for b in B:
        do_splits(b, sp, day, fx)
        chk = _begin(b, day)
        if b.kind == "lead":
            o = b.after_close({**{t: v[0] for t, v in C.items()}, **_mark_prices(b, C)}, ranked, dips, bad, up5, chk, fx)
            e = dict(check=chk, sell=o["sell"], buy=o["buy"], dip=o["dip"], px={t: C[t][0] for t in o["buy"]})
        else:
            b.after_close(_mark_prices(b, C), fx)
            e = dict(pool=pool) if b.kind == "day" else {}
        _finish(b, day, e, C)
    _commit(B)
    return len(B)


def kr_close(day):
    B = _books("KR", day)
    small = [b for b in B if b.kind == "small"]
    ranked = []
    if any(_check_due(b, day) for b in small):
        x, names, P = R.kr_inputs(day)
        if P["cal"][-1] != day:
            raise RuntimeError(f"{day} 일봉이 아직 없음")
        ranked = [names[i] for i in RC.kr_day(**x)[:2 * small[0].n]]
        del x, P
    need = {t for b in B for t in (*b.main, *getattr(b, "want", ()))} | set(ranked)
    _, sp = day_bars(need, day) if need else ({}, {})
    C = closes(need, day)
    if need and max((v[2] for v in C.values()), default="") != day:
        raise RuntimeError(f"{day} 일봉이 아직 없음")
    for b in B:
        do_splits(b, sp, day, 1.)
        chk = _begin(b, day)
        if b.kind == "small":
            o = b.after_close(_mark_prices(b, C), ranked, chk)
            e = dict(check=chk, sell=o["sell"], buy=o["buy"], to20={t: round(C[t][1]) for t in {*o["sell"], *o["buy"], *b.want} if t in C},
                     px={t: C[t][0] for t in {*o["buy"], *b.want} if t in C})
        else:
            b.after_close(_mark_prices(b, C), 1.)
            U = R.D["Universe"]
            e = dict(pool=[u.ticker for u in U.query.filter(U.market == "KR_ETF", U.cap_rank.isnot(None)).order_by(U.cap_rank)])
        _finish(b, day, e, C)
    _commit(B)
    return len(B)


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


def _enabled():
    return bool(R.D.get("State"))


def calc(now):
    """장 마감 계산 차례면 (이름, 함수, {}). 두 시장이 모두 쉴 때만(예전 봇이 도는 때와 겹치지 않게)"""
    if not _enabled() or not R._quiet(now):
        return None
    ok = lambda job: time.time() >= R._mem["retry"].get(job, 0)
    for m, f in (("US", us_close), ("KR", kr_close)):
        day, job = R._closed_day(m, now, 90), f"calc {m}"
        if _memo.get(job) == day or not ok(job):
            continue
        if not _books(m, day):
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


# ── 다음 장: 시가로 팔기 → 사기 ─────────────────────────────────────────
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


def open_step(market, day, minute):
    """시가 체결. 시가가 아직 없는 종목이 있으면 개장 30분까지 기다림(값은 늘 그날 시가)"""
    prev, fx = str(MH.prev_trading_day(market, date.fromisoformat(day))), _fx(market)
    B = []
    for key, sub in subs(market, ("lead", "small")):
        e = entry(key, prev)[1].get(sub)
        if e and e["status"] == "wait":
            B.append((load_book(key, sub), e))
    U, quotes = R.D["Universe"], R.kr_quotes() if market == "KR" else {}
    if quotes:
        for b, e in B:
            _moved(b, e, quotes)
    orders = {t for b, _ in B for t in (*b.sell, *b.dsell, *b.buy, *(t for t, _ in b.dip), *getattr(b, "want", ()))}
    names = orders | {t for b, _ in B for t in (*b.main, *b.dips)}
    px, sp = day_bars(names, day) if names else ({}, {})
    if quotes:
        px = {t: quotes[t]["open"] for t in names if t in quotes and quotes[t]["open"] and not quotes[t]["halted"]}
    listed = set(quotes) or {t for t, in R.D["db"].session.query(U.ticker).filter(U.market == market, U.cap_rank.isnot(None))}
    late = [t for t in orders if t not in px and t in listed and not (quotes.get(t) or {}).get("halted")]
    if late and minute < OPEN_ALL:
        R._mem["retry"][f"open {market}"] = time.time() + 180
        return 0
    n = 0
    for b, e in B:
        cut = do_splits(b, sp, day, fx)
        last = {t: p[1] for t, p in {**b.main, **b.dips}.items()} | {t: c / cut.get(t, 1) for t, c in b.dip}
        odd = {t for t in px if last.get(t) and t not in cut and _odd(market, px[t] / last[t])}
        P = {t: v for t, v in px.items() if t not in odd}
        gone = _gone(b, prev, listed)
        if b.kind == "lead":
            b.at_open(P, fx, gone, cut)
        else:                                       # 상 · 하한가: 오늘 기준가(상한가와 하한가의 가운데)에서 29% 이상
            base = {t: (q["upper"] + q["lower"]) / 2 for t, q in quotes.items() if t in P and q["upper"] and q["lower"]}
            b.at_open(P, e["to20"], {t for t, v in base.items() if P[t] >= v * 1.29}, {t for t, v in base.items() if P[t] <= v * .71}, gone)
        b.extra["todo"] = False
        fills(b, day, e)
        e.update(status="done", cash=round(b.cash))
        why = [f"시가 없음 {', '.join(sorted(late))}"] if late else []
        if odd:
            why.append(f"분할 확인 필요 {', '.join(sorted(odd))}")
        if why:
            e["why"] = " / ".join(why)
        n += len(e["fills"])
        save_book(b)
        save_entry(b.key, prev, b.sub, e)
    _commit([b for b, _ in B])
    return n


def skip_day(market, day, late):
    """그날 사고팔지 않은 까닭을 남김. 점검 결과를 못 쓴 장부는 다음 계산 때 다시 점검(todo 가 남아 있음)"""
    prev, n = str(MH.prev_trading_day(market, date.fromisoformat(day))), 0
    z = (R.state().get("calc") or {}).get(market) or {}
    for key, sub in subs(market, ("lead", "small", "day", "earn")):
        e = entry(key, prev)[1].get(sub)
        if e is None:
            why = z["why"] if z.get("day") == prev and z.get("why") else "장 마감 계산이 돌지 못함(서버가 쉼)"
            if load_book(key, sub).extra["as_of"] is None and not (z.get("day") == prev and z.get("why")):
                continue                            # 아직 한 번도 시작하지 않은 장부(그날 계산은 다른 봇만 했음)
            e = {"for": day, "fills": []}
        elif late and e["status"] == "wait" and BOOKS[key.removeprefix(DRY)][sub][0] in ("lead", "small"):
            why = f"개장 {OPEN_END}분 안에 시가를 못 받음"
        else:
            continue
        save_entry(key, prev, sub, {**e, "status": "skip", "why": why})
        n += 1
    R.D["db"].session.commit()
    return n


def slip_step(market, day):
    """오늘 시가에 사고판 종목의 5분 뒤 값(토스 1분봉). HOLD 초를 넘으면 다음 차례에 이어서"""
    import bots.rule_volume as V
    import services.toss_api as toss
    end, prev, T, s, memo = time.time() + HOLD, str(MH.prev_trading_day(market, date.fromisoformat(day))), R.D["Slip"], R.D["db"].session, {}
    for key, sub in subs(market, ("lead", "small")):
        have = {t for t, in s.query(T.ticker).filter_by(trade_date=day, bot_key=key)}
        for t, _, _, px, why in (entry(key, prev)[1].get(sub) or {}).get("fills", []):
            if t in have or why == "상장폐지":
                continue
            if t not in memo:
                if time.time() >= end:
                    s.commit()
                    return len(memo)
                b = V.minute_bars(t, market, day, until=11) if toss.is_enabled() else None
                memo[t] = next((x[1] for x in b or [] if x[0] >= 5), None)
            p = memo[t]
            s.add(T(trade_date=day, bot_key=key, ticker=t, ref_price=px, price_5m=p, diff_pct=p and round((p / px - 1) * 100, 3)))
            have.add(t)
    s.commit()
    _memo[f"slip {market}"] = day
    return len(memo)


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


def _first(t, market, day, a, b, until):
    """a 분째부터 b 분째 앞까지 첫 체결 값(그 봉의 시가)"""
    return next((x[1] for x in _live(t, market, day, until) if a <= x[0] < b), None)


def _hm(hm):
    h, m = map(int, hm.split(":"))
    return h * 60 + m - 570                         # 뉴욕 9:30 에서 몇 분


def _sub_of(market, kind, day):
    """(장부, 오늘 줄의 날, 오늘 줄)"""
    prev = str(MH.prev_trading_day(market, date.fromisoformat(day)))
    for key, sub in subs(market, (kind,)):
        return load_book(key, sub), prev, entry(key, prev)[1].get(sub) or {"for": day, "status": "skip", "why": "장 마감 계산이 없음", "fills": []}
    return None, prev, None


def _store(b, prev, e, day):
    """장부와 그날 줄을 한 번에 저장(둘 중 하나만 남는 일이 없게)"""
    fills(b, day, e)
    e["cash"] = round(b.cash)
    save_book(b)
    save_entry(b.key, prev, b.sub, e)
    _commit([b])


def sell_step(market, kind, day, minute, length):
    """팔 날이 된 종목을 정해진 분의 첫 값에. 거래가 없으면 다시 거래되는 첫 값"""
    b, prev, e = _sub_of(market, kind, day)
    fx, left = _fx(market), 0
    _, sp = day_bars(list(b.main), day)
    do_splits(b, sp, day, fx)
    at = IR.RULE[market]["sell"] + 1 if kind == "day" else _hm(RC.EARN["sell" if length == FULL else "half_sell"])
    for t in [t for t in b.main if b.extra["due"].get(t, day) <= day]:
        px = _first(t, market, day, at if kind == "day" or b.extra["due"][t] == day else 0, length + 1, min(minute, length))
        if px:
            b.sell_one(t, px, fx, "하루 보유" if kind == "day" else f"{RC.EARN['hold']}거래일")
        else:
            left += 1
    _store(b, prev, e, day)
    if left:
        R._mem["retry"][f"intra sell {market} {kind}"] = time.time() + 300
    else:
        _memo[f"sell {market} {kind}"] = day
    return len(b.main)


def _choose(e, names, market, m, why, hold):
    """고른 종목을 그날 줄에 적어 둠. 사는 것은 m 분째 봉이 끝난 뒤(_fill). at · px = 계산이 끝난 시각과 그때의 값"""
    import services.toss_api as toss
    at = datetime.now(R.KST if market == "KR" else R.ET).strftime("%H:%M:%S")
    now = toss.get_prices(names, timeout=3) or {}
    e["pick"] = dict(m=m, names=names, why=why, hold=hold, at=at, px={t: (now.get(t) or {}).get("price") for t in names})
    for k in ("day", "earn"):
        _memo.pop(f"pick {market} {k}", None)


def _fill(b, e, market, day, minute):
    """적어 둔 종목을 사고 e["pick"] 을 지움. 아직 값이 다 안 나왔으면 False(다음에 다시). 저장은 부르는 쪽이 장부와 함께"""
    p = e["pick"]
    m, stop, L = p["m"], p["m"] + WAIT, _bars(market, day)
    if minute <= m:
        return False
    px = {t: _first(t, market, day, m, stop, min(minute, stop + 1)) for t in p["names"]}
    if minute <= stop + 10 and not all(px[t] or L[t][0] > stop for t in px):
        return False
    fx, due = _fx(market), date.fromisoformat(day)
    for _ in range(p["hold"]):
        due = MH.next_trading_day(market, due)
    for t, v in px.items():
        if v and b.buy_one(t, v, fx, p["why"]):
            b.extra["due"][t] = str(due)
            now = p["px"].get(t)
            e.setdefault("real", []).append([t, p["at"], now, v, now and round((now / v - 1) * 100, 3)])
    fills(b, day, e)
    del e["pick"]
    if "k" not in e or e["k"] == IR.RULE[market]["buy"][-1]:
        e["status"] = "done"
    return True


def fill_step(market, kind, day, minute):
    b, prev, e = _sub_of(market, kind, day)
    if not _fill(b, e, market, day, minute):
        R._mem["retry"][f"intra fill {market} {kind}"] = time.time() + 5
        return 0
    _store(b, prev, e, day)
    return len(b.main)


def _picked(market, kind, day):
    """적어 두고 아직 안 산 것이 있는지(서버가 다시 켜져도 DB 에서 이어짐)"""
    job = f"pick {market} {kind}"
    if _memo.get(job) != day:
        if (_sub_of(market, kind, day)[2] or {}).get("pick"):
            return True
        _memo[job] = day
    return False


def pre_step(market, day, minute, length):
    """일봉과 분봉을 몇 종목씩 미리 받아 둠"""
    b, prev, e = _sub_of(market, "day", day)
    if e["status"] != "skip" and length == FULL and len(b.main) < b.n:
        end = time.time() + R.STEP_SEC
        D = daily_bars(e["pool"], prev, market == "KR", end)
        if D is None or not _pull(D, market, day, minute, end, 1):
            return 0
        for x in _bars(market, day).values():
            x[2] = 0
    _memo[f"pre {market}"] = day
    return 1


def day_step(market, day, minute, length):
    """하루 보유: 판단할 분봉이 끝날 때마다 점수를 매김. 늦게 불려도 그 분까지의 봉만 씀"""
    end, (b, prev, e), plan = time.time() + HOLD, _sub_of(market, "day", day), IR.RULE[market]["buy"]
    if e["status"] == "skip" or length != FULL:     # 반일장 오후에는 사지 않음
        if e["status"] != "skip":
            e.update(status="skip", why="반일장")
            _store(b, prev, e, day)
        _memo[f"buy {market}"] = day
        return 0
    if e.get("pick"):
        return 0
    last = max(k for k in plan if k < minute)
    todo = [k for k in plan if e.get("k", -1) < k <= last]
    if todo and len(b.main) < b.n:
        D = daily_bars(e["pool"], prev, market == "KR", end)
        if D is None or not _pull(D, market, day, last + 1, end):
            return 0                                # 덜 받음: 다음 차례에 이어서
        bars, miss = _whole(D, market, day, last + 1)
        if miss:
            e["why"] = f"분봉을 못 받음 {', '.join(miss)}"
        model = IR.load_model(os.path.join(os.path.dirname(__file__), f"intraday_{market.lower()}.json"))
        for k in todo:
            if len(b.main) >= b.n:
                break
            got = [t for t, _ in IR.pick(model, market, k, D, bars, held=list(b.main), done=[t for t, w, *_ in e["fills"] if w == "사기"])]
            e["k"] = k
            if got:
                _choose(e, got, market, k + 1, f"{k}분째 점수", 1)
                if time.time() >= end or not _fill(b, e, market, day, minute):
                    break
    if not e.get("pick"):
        e["k"] = last
        if last == plan[-1]:
            e["status"] = "done"
    _store(b, prev, e, day)
    _memo[f"last {market}"] = (day, e["k"])
    return len(b.main)


def earn_step(day, minute):
    """미국 실적 급등주: 10시 1분에 공시 목록을 직접 이어 받고 나서 고름. 받을 것이 많으면 여러 차례로 나눔"""
    end, (b, prev, e) = time.time() + HOLD, _sub_of("US", "earn", day)
    if e["status"] != "wait" or e.get("pick"):
        _memo["earn"] = day
        return 0
    w = _memo.get("earn work")
    if not w or w["day"] != day:
        R.scan_8k()
        ciks, ok = R.earn_reports(day)
        if not ok:
            if minute < _hm(RC.EARN["signal"]) + 9:     # 이 뒤로는 scan_8k 가 다음 날 것을 봄
                raise RuntimeError("실적 공시 목록을 다 못 봄")
            e.update(status="skip", why="실적 공시 목록을 다 못 봄")
            _store(b, prev, e, day)
            _memo["earn"] = day
            return 0
        U, best = R.D["Universe"], {}
        for u in U.query.filter(U.market == "US", U.cik.in_(sorted(ciks)), U.cap_rank <= RC.EARN["rank"]):
            if u.cik not in best or (u.turnover or 0) > (best[u.cik].turnover or 0):       # 종류가 둘인 회사는 거래가 많은 쪽
                best[u.cik] = u
        rank_ = {u.ticker: u.cap_rank for u in best.values()}
        w = _memo["earn work"] = dict(day=day, rank=rank_, left=sorted(rank_), C={})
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
    got = RC.earn_pick([(t, C[t][0], x[-1][4], sum(q[4] * q[5] for q in x), C[t][1], w["rank"][t]) for t, x in bars.items()], list(b.main))
    e.update(seen=len(bars), **({"why": f"분봉을 못 받음 {', '.join(miss)}"} if miss else {}))
    if got:
        _choose(e, got, "US", m, "실적 발표 뒤 급등", RC.EARN["hold"])
    if not got or _fill(b, e, "US", day, minute):
        e["status"] = "done"
    _store(b, prev, e, day)
    _memo["earn"] = day
    _memo.pop("earn work")
    return len(bars)


def end_step(market, day, length):
    """장이 끝났는데 못 한 일이 남은 장중 봇의 줄을 닫음"""
    n = 0
    for kind in ("day", "earn"):
        b, prev, e = _sub_of(market, kind, day)
        if e and e["status"] == "wait":
            e.pop("pick", None)
            e.update(status="done" if e["fills"] else "skip", why="반일장" if kind == "day" and length != FULL else "장 안에 계산이나 값 받기를 다 못 함")
            _store(b, prev, e, day)
            n += 1
    _memo.pop("daily", None)
    _memo.pop("min", None)
    return n


def urgent(now):
    """시각이 정해진 일 하나 (이름, 함수, {}) 또는 None"""
    if not _enabled():
        return None
    import bots.rule_launch as L
    z = L.step(now)
    if z:
        return z
    ok = lambda job: time.time() >= R._mem["retry"].get(job, 0)
    for m in ("US", "KR"):
        day, k, n = _minute(m, now)
        if k is None or k < 0 or k > n + 30:
            continue
        kinds = {BOOKS[b][s][0] for b in ON for s in BOOKS[b] if BOOKS[b][s][1] == m}
        z = IR.RULE[m]["buy"]
        for kind in kinds & {"day", "earn"}:
            job = f"intra fill {m} {kind}"
            if k > 0 and ok(job) and _picked(m, kind, day):
                return job, lambda: fill_step(m, kind, day, k), {}
        if "day" in kinds and k < n and ok(f"intra buy {m}") and _memo.get(f"buy {m}") != day and not _picked(m, "day", day):
            if k > z[0] and _memo.get(f"last {m}") != (day, max(x for x in z if x < k)):
                return f"intra buy {m}", lambda: day_step(m, day, k, n), {}
        if "earn" in kinds and _hm(RC.EARN["buy"]) <= k < 90 and _memo.get("earn") != day and ok("intra earn"):
            return "intra earn", lambda: earn_step(day, k), {}
        for kind, at in (("day", IR.RULE[m]["sell"] + 2), ("earn", _hm(RC.EARN["sell" if n == FULL else "half_sell"]) + 1)):
            job = f"intra sell {m} {kind}"
            if kind in kinds and k >= at and _memo.get(f"sell {m} {kind}") != day and ok(job):
                b = _sub_of(m, kind, day)[0]
                if any(b.extra["due"].get(t, day) <= day for t in b.main):
                    return job, lambda: sell_step(m, kind, day, k, n), {}
                _memo[f"sell {m} {kind}"] = day

        def once(job, f, *also):
            def run():
                r = f()
                _memo.update({x: day for x in (job, *also)})
                return r
            return job, run, {}
        if _memo.get(f"skip {m}") != day and ok(f"skip {m}"):
            return once(f"skip {m}", lambda: skip_day(m, day, False))
        if "day" in kinds and z[0] - PRE <= k <= z[0] and _memo.get(f"pre {m}") != day and ok(f"intra pre {m}"):
            return f"intra pre {m}", lambda: pre_step(m, day, k, n), {}
        if kinds & {"day", "earn"} and k >= n + 15 and _memo.get(f"end {m}") != day and ok(f"end {m}"):
            return once(f"end {m}", lambda: end_step(m, day, n))
        if not kinds & {"lead", "small"}:
            continue
        if OPEN_FROM <= k < OPEN_END and _memo.get(f"open {m}") != day and ok(f"open {m}"):
            prev = str(MH.prev_trading_day(m, date.fromisoformat(day)))
            if any((entry(a, prev)[1].get(s) or {}).get("status") == "wait" for a, s in subs(m, ("lead", "small"))):
                return f"open {m}", lambda: open_step(m, day, k), {}
            _memo[f"open {m}"] = day
        if k >= 12 and _memo.get(f"open {m}") == day and _memo.get(f"slip {m}") != day and ok(f"slip {m}"):
            return f"slip {m}", lambda: slip_step(m, day), {}
        if k >= OPEN_END and _memo.get(f"late {m}") != day and ok(f"late {m}"):
            return once(f"late {m}", lambda: skip_day(m, day, True), f"open {m}")
    return L.mail(now)


# ── 소유자 확인 화면 ─────────────────────────────────────────────────────
def report(limit=400):
    """날마다 사고판 것(봇 · 날 · 종목 · 주수 · 값 · 까닭)과 쉬어 간 날. 외부 호출 없음"""
    if not R.D.get("State"):
        return None
    import bots.rule_launch as L
    mine = (lambda c: c.in_(RULE_KEYS)) if L.launched() else (lambda c: c.like(DRY + "%"))
    U, S, P = R.D["Universe"], R.D["State"], R.D["Slip"]
    q = R.D["db"].session.query
    trades, days = [], []
    label = lambda key, sub: NAMES[key.removeprefix(DRY)] + (f" ({SUBS[sub]})" if len(BOOKS[key.removeprefix(DRY)]) > 1 else "")
    for r in S.query.filter(mine(S.bot_key)).order_by(S.check_date.desc(), S.bot_key).limit(200):
        for sub, e in json.loads(r.orders_json).items():
            days.append({"bot": label(r.bot_key, sub), "day": e["for"], "status": {"wait": "주문 대기", "done": "체결", "skip": "건너뜀"}[e["status"]], "why": e.get("why"),
                         "check": e.get("check"), "eq": e.get("eq"), "cash": e.get("cash"),
                         "orders": {k: e[k] for k in ("sell", "buy", "dip", "pick") if e.get(k)} if e["status"] == "wait" else None,
                         "timing": [dict(zip(("ticker", "calc_done", "price_then", "book_price", "diff_pct"), x)) for x in e.get("real", ())] or None})
            trades += [{"bot": label(r.bot_key, sub), "day": e["for"], "ticker": t, "side": w, "shares": n, "price": round(px, 4), "why": why, "key": r.bot_key} for t, w, n, px, why in e["fills"]]
    trades = trades[:limit]
    nm = dict(q(U.ticker, U.name).filter(U.ticker.in_({x["ticker"] for x in trades}))) if trades else {}
    late = {(x.trade_date, x.bot_key, x.ticker): x.diff_pct for x in P.query.filter(mine(P.bot_key)).order_by(P.id.desc()).limit(1000)}
    for x in trades:
        x["name"], x["after_5min_pct"] = nm.get(x["ticker"]), late.get((x["day"], x.pop("key"), x["ticker"]))
    books = []
    for r in R.D["SubBook"].query.filter(mine(R.D["SubBook"].bot_key)).order_by(R.D["SubBook"].bot_key):
        z = json.loads(r.holdings_json)
        books.append({"bot": label(r.bot_key, r.sub_key), "as_of": z["extra"]["as_of"], "next_check": z["extra"]["next"], "eq": round(z["eq"]), "start": z["extra"]["start"], "cash": round(r.cash_krw),
                      "holdings": {t: {"shares": p[0], "last": round(p[1], 4), "since": z["extra"]["bought"].get(t)} for t, p in {**z["main"], **z["dips"]}.items()},
                      "to_buy": {t: round(w[0]) for t, w in (z.get("want") or {}).items()}})
    return {"launch_date": launch_day(), "launch": L.status(), "on": [NAMES[k] for k in ON], "off": [NAMES[k] for k in RULE_KEYS if k not in ON],
            "calc": R.state().get("calc"), "books": books, "days": days, "trades": trades}
