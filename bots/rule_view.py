"""실험실 새 화면의 자료(4단계). 장부(rule_sub_book · rule_state)를 읽기만 함 — 장부 · 신호 · 계좌 표에 아무것도 쓰지 않음.

전환 전에는 숨겨 돌리는 장부를 소유자에게만, 전환한 뒤에는 정식 장부(같은 장부)를 모두에게 보여 줌(launched).
날마다의 금액은 rule_state 의 eq, 마지막 점만 지금 값. 수익률의 0% 는 봇의 첫 줄(처음 돈 그대로인 날), 지수는 그날 종가.
시작일은 그다음 거래일(처음 사고판 날)이고 차트도 그날부터.
"""
import copy
import json
import re
import threading
import time
from bisect import bisect_right
from datetime import date, datetime, timedelta

import bots.intraday_rule as IR
import bots.rule_book as RB
import bots.rule_core as RC
import bots.rule_data as R
import bots.rule_launch as LA
import bots.rule_trader as T
import market.market_hours as MH

D = {}                                          # prices = 현재가 묶음 조회, history = 일봉 종가, colors = 옛 봇 색
SLUG = LA.SLUG                                  # 주소에 쓰는 이름
CORE = ("rule_us_lead", "rule_kr_small", "rule_hybrid")
OLD = {"rule_us_lead": "trend_long", "rule_kr_small": "aggressive_momentum", "rule_hybrid": "baseline_quant",
       "rule_us_intraday": "regime_longshort", "rule_kr_intraday": "intraday_scalp"}    # 색을 물려받는 옛 봇
SPY, KODEX, FX = "SPY", "069500.KS", "KRW=X"
INDEX = {"rule_us_lead": "SPY(원화)", "rule_kr_small": "KODEX200", "rule_hybrid": "SPY · KODEX200 반반",
         "rule_us_intraday": "SPY(원화)", "rule_kr_intraday": "KODEX200"}
FLOOR = {"rule_us_lead": (-19, -15, -16), "rule_kr_small": (-14, -14, None), "rule_hybrid": (-11, -14, -4),
         "rule_us_intraday": (-5, -3, None)}    # 정상 범위의 아래 끝(%): 시작 뒤 90 · 180 · 365일. 없는 봇은 지켜보기만
KEEP = 20                                       # 같은 자료를 다시 쓰는 초
MAX_TRADES = 300
_memo, _lock = {}, threading.Lock()


def init(**k):
    D.update(k)


def _today():
    return str(datetime.now(R.KST).date())


def launched():
    return LA.launched()                        # 전환을 마쳤는지


# ── 읽기 ─────────────────────────────────────────────────────────────────
def _price(t, p, px, market):
    """지금 값. 못 받았거나 하루에 나오기 어려운 값(아직 장부에 안 맞춘 분할)이면 마지막 종가"""
    v = px.get(t)
    return v if v and not (p[1] and T._odd(market, v / p[1])) else p[1]


def _held(b):
    return {**b.main, **b.dips}


def _series(rows, books, now, today):
    """[(날짜, 금액)]. 몫의 날짜가 다르면 앞의 값을 이어 쓰고 더함. 마지막 점은 지금 값"""
    cur, out = {s: b.extra["start"] for s, b in books.items()}, []
    for d, z in rows:
        eq = {s: e["eq"] for s, e in z.items() if s in cur and e.get("eq") is not None}
        if eq:
            cur.update(eq)
            out.append((d, sum(cur.values())))
    if out:
        if out[-1][0] >= today:
            out.pop()
        out.append((max(today, out[-1][0]) if out else today, now))
    return out


def _begin(rows, new=False):
    """→ (0% 로 삼는 날, 화면의 시작일). 시작일은 처음 사고판 날이고 기록상 시작일보다 늦지 않음(new = 장부를 새로 시작한 봇은 새로 시작한 날)"""
    for d, z in rows:
        L = [e["for"] for e in z.values() if e.get("eq") is not None]
        if L:
            return d, max(d, min(*L, max(L) if new else T.START_DATE))
    return None, None


def _load():
    """봇마다 {rows, books, now(몫마다 지금 금액), series} 와 현재가 · 환율 · 지수"""
    pre, today = "" if launched() else T.DRY, _today()
    B = {}
    for key in T.RULE_KEYS:
        S = R.D["State"]
        rows = [(r.check_date, json.loads(r.orders_json)) for r in S.query.filter_by(bot_key=pre + key).order_by(S.check_date)]
        B[key] = dict(rows=rows, books={s: T.load_book(pre + key, s) for s in T.BOOKS[key]}, new=launched() and LA.restarted(key))
    px = D["prices"](sorted({t for z in B.values() for b in z["books"].values() for t in _held(b)} | {SPY, KODEX}))
    first = min((z["rows"][0][0] for z in B.values() if z["rows"]), default=today)
    days = max(400, (date.fromisoformat(today) - date.fromisoformat(first)).days + 15)
    H = {s: sorted((x["date"], x["close"]) for x in D["history"](s, days)) for s in (SPY, KODEX, FX)}
    fx = R.D["fx"]() or (H[FX][-1][1] if H[FX] else 0.)
    for z in B.values():
        z["now"] = {s: b.cash + sum(p[0] * _price(t, p, px, b.market) * (fx if b.market == "US" else 1) for t, p in _held(b).items()) for s, b in z["books"].items()}
        z["series"] = _series(z["rows"], z["books"], sum(z["now"].values()), today)
    return dict(bots=B, px=px, fx=fx, hist=H, first=first, today=today)


def snapshot():
    """잠깐 다시 쓰는 자료. 누가 새로 읽는 동안에는 기다리지 않고 앞의 것을 줌"""
    k, m = launched(), _memo.get("m")
    old = m[1] if m and m[0] == k else None
    if old and time.time() - m[2] <= KEEP or not _lock.acquire(blocking=not old):
        return old
    try:
        if _memo.get("m") is m:                     # 기다리는 사이 다른 요청이 새로 읽었으면 그것을 씀
            _memo["m"] = (k, _load(), time.time())
        return _memo["m"][1]
    finally:
        _lock.release()


# ── 지수 ─────────────────────────────────────────────────────────────────
def _at(L, d):
    """d 까지의 마지막 종가"""
    i = bisect_right(L, (d, float("inf")))
    return L[i - 1][1] if i else None


def _index(z, sym, start):
    """start 종가를 0% 로 한 [(날짜, %)]. 미국은 환율을 곱함"""
    H, us = z["hist"][sym], sym == SPY
    rate = lambda d: _at(z["hist"][FX], d) if us else 1.
    a, r = _at(H, start), rate(start)
    if not a or not r:
        return []
    out = [(start, 0.)] + [(d, (c * rate(d) / a / r - 1) * 100) for d, c in H if start < d <= z["today"]]
    now = z["px"].get(sym)
    if now and z["today"] > start and (not us or z["fx"]):
        out = [x for x in out if x[0] < z["today"]] + [(z["today"], (now * (z["fx"] if us else 1) / a / r - 1) * 100)]
    return out


def _bench(z, key, start):
    if "반반" not in INDEX[key]:
        return _index(z, SPY if "SPY" in INDEX[key] else KODEX, start)
    a, b = _index(z, SPY, start), _index(z, KODEX, start)       # 시작할 때 반씩 사서 그대로 둔 것
    return [(d, (_at(a, d) + _at(b, d)) / 2) for d in sorted({x[0] for x in a + b})] if a and b else []


# ── 카드 · 차트 · 월별 ───────────────────────────────────────────────────
def _badge(key, ret, base, start, z):
    """정상 범위 배지. 미국 봇은 시작할 때의 환율로 되돌린 수익률(근사)로 봄. 90일 전에는 없음"""
    n = (date.fromisoformat(z["today"]) - date.fromisoformat(start)).days
    if n < 90:
        return None
    if key not in FLOOR:
        return "관찰"
    low = FLOOR[key][0 if n < 180 else 1 if n < 365 else 2]
    fx0 = _at(z["hist"][FX], base)
    if all(m == "US" for _, m, _ in T.BOOKS[key].values()) and fx0 and z["fx"]:
        ret = ((1 + ret / 100) * fx0 / z["fx"] - 1) * 100
    return "경고" if low is not None and ret < low else None


def _months(L):
    """[(날짜, 값)] → {달: 그 달 수익률 %}. 첫 값에서 시작"""
    out, last, base = {}, L[0][1], L[0][1]
    for i, (d, v) in enumerate(L):
        last = v
        if i + 1 == len(L) or L[i + 1][0][:7] != d[:7]:
            if i:
                out[d[:7]] = round((last / base - 1) * 100, 2)
            base = last
    return out


def _pct(L):
    return [[d, round((v / L[0][1] - 1) * 100, 3)] for d, v in L]


def overview():
    z, bots, rows = snapshot(), [], []
    for slug, key in SLUG.items():
        x = z["bots"][key]
        L, (base, start) = x["series"], _begin(x["rows"], x["new"])
        idx = _bench(z, key, base) if base else []
        shown = lambda P: [p for p in P if p[0] >= start] or P[-1:]
        ret = _pct(L)[-1][1] if L else None
        peak = mdd = 0.
        for _, v in L:
            peak = max(peak, v)
            mdd = min(mdd, (v / peak - 1) * 100)
        color = D["colors"].get(OLD[key])
        bots.append(dict(id=slug, name=T.NAMES[key], track="core" if key in CORE else "intraday", color=color, chips=rules(key)["chips"], start=start,
                         ret=ret, eq=round(sum(x["now"].values())), vs=round(ret - idx[-1][1], 2) if idx and ret is not None else None, mdd=round(mdd, 2) if L else None,
                         holds=sum(len(_held(b)) for b in x["books"].values()), trades=sum(len(e["fills"]) for _, r in x["rows"] for e in r.values()),
                         badge=_badge(key, ret, base, start, z) if ret is not None else None,
                         data=shown(_pct(L)) if L else [], index=dict(name=INDEX[key], data=[[d, round(v, 3)] for d, v in shown(idx)])))
        rows.append(dict(name=T.NAMES[key], color=color, total=ret, months=_months(L) if L else {}))
    for name, sym in (("SPY(원화)", SPY), ("KODEX200", KODEX)):
        L = _index(z, sym, z["first"])
        rows.append(dict(name=name, color=None, total=round(L[-1][1], 2) if L else None, months=_months([(d, 100 + v) for d, v in L]) if L else {}))
    return dict(preview=not launched(), today=z["today"], bots=bots, monthly=dict(months=sorted({m for r in rows for m in r["months"]}, reverse=True), rows=rows))


# ── 봇 하나 ──────────────────────────────────────────────────────────────
def _sim_open(b, e, fx):
    """장부를 베껴 전날 종가를 시가로 넣고 돌림 → 다음 장에 사고팔 것. 베낀 장부는 버림"""
    c = copy.deepcopy(b)
    c.log, P = [], {t: p[1] for t, p in _held(b).items()} | dict(b.dip) | (e.get("px") or {})
    miss = {t for t in (*b.buy, *getattr(b, "want", ())) if t not in P}
    if miss:                                        # 종가를 함께 적기 전에 만든 주문
        U = R.D["Universe"]
        P |= {u.ticker: u.price for u in U.query.filter(U.market == b.market, U.ticker.in_(miss)) if u.price}
    if b.kind == "lead":
        c.at_open(P, fx)
    else:
        c.at_open(P, e.get("to20") or {})
    return c.log


def _clock(market, minute):
    """개장 뒤 몇 분째 → 그 시장 시각 (시, 분)"""
    return divmod(minute + (540 if market == "KR" else 570), 60)


def _where(market):
    return "뉴욕 " if market == "US" else ""        # 안 붙이면 한국 시각으로 읽힘


def _hour(market, minute):
    h, m = _clock(market, minute)
    return f"{_where(market)}{'오전' if h < 12 else '오후'} {h if h <= 12 else h - 12}시" + (f" {m}분" if m else "")


def _why(market, why):
    """장부의 까닭에서 '375분째' 만 시각으로"""
    return re.sub(r"^(\d+)분째", lambda m: _hour(market, int(m[1])), why)


def _row(side, t, q, px, fx, b, why, **k):
    return dict(side=side, ticker=t, shares=q, price=px, currency="USD" if b.market == "US" else "KRW", amount=round(q * px * fx), why=_why(b.market, why), **k)


def _orders(b, rows, z):
    """다음 장 주문 한 묶음 {day, when, rows, note}"""
    e = dict(rows).get(b.extra["as_of"], {}).get(b.sub)
    fx = z["fx"] if b.market == "US" else 1.
    if not e:
        return dict(day=None, when="", rows=[], note="아직 첫 계산 전")
    nxt = str(MH.next_trading_day(b.market, date.fromisoformat(e["for"])))
    if b.kind in ("lead", "small"):
        if e["status"] != "wait":
            return dict(day=nxt, when="시가", rows=[], note="장 마감 뒤에 정해짐")
        L = sorted(_sim_open(b, e, fx), key=lambda x: x[1] == "사기")
        return dict(day=e["for"], when="시가", rows=[_row("sell" if w == "팔기" else "buy", t, q, px, fx, b, why, cond=why == "급락") for _, w, t, q, px, why in L], note="" if L else "사고팔 것 없음")
    wait = e["status"] == "wait"
    day = e["for"] if wait else nxt
    at = _where(b.market) + ("{}:{:02d}".format(*_clock(b.market, IR.RULE[b.market]["sell"])) if b.kind == "day" else RC.EARN["half_sell" if MH.session_window("US", date.fromisoformat(day))[1] < (16, 0) else "sell"])
    out = [_row("sell", t, p[0], v := _price(t, p, z["px"], b.market), fx, b, f"{at} 매도") for t, p in b.main.items() if b.extra["due"].get(t, day) <= day]
    here = str(datetime.now(R.KST if b.market == "KR" else R.ET).date())
    if wait and e["for"] == here:                   # 오늘 이미 산 것. 제목이 다음 날로 넘어가면 보유 · 매매 이력에만
        out += [_row("buy", t, q, px, fx, b, why, done=True) for t, w, q, px, why in e["fills"] if w == "사기"]
    pick = e.get("pick")
    if pick:
        c = copy.deepcopy(b)
        c.log = []
        for t in pick["names"]:
            px = pick["px"].get(t) or z["px"].get(t)
            if px:
                c.buy_one(t, px, fx, pick["why"])
        out += [_row("buy", t, q, px, fx, b, why) for _, _, t, q, px, why in c.log]
    bought = any(x["side"] == "buy" for x in out)
    return dict(day=day, when="장중", rows=out, note="" if bought else "장중에 고름")


def _plan(b, t):
    """보유 종목의 다음 점검일 또는 팔 날"""
    md = lambda d: f"{int(d[5:7])}/{int(d[8:10])}"
    x = b.extra
    if t in b.sell or t in b.dsell:
        return "다음 장 매도"
    if t in b.dips:
        d = date.fromisoformat(x["bought"].get(t) or x["as_of"])
        for _ in range(5):
            d = MH.next_trading_day(b.market, d)
        return f"늦어도 {md(str(d))} 매도"
    if b.kind in RC.CHECK:
        return f"{md(x['next'])} 점검" if x["next"] else "—"
    return f"{md(x['due'][t])} 매도" if t in x["due"] else "—"


def _slip(key, x, z):
    """최근 30일 체결값과 5분 뒤 값의 평균 차이. 살 때 더 비싸졌거나 팔 때 더 싸졌으면 +"""
    S, since = R.D["Slip"], str(date.fromisoformat(z["today"]) - timedelta(days=30))
    side = {(e["for"], f[0]): f[1] for _, r in x["rows"] for e in r.values() for f in e["fills"]}
    q = S.query.filter(S.bot_key == ("" if launched() else T.DRY) + key, S.trade_date >= since, S.diff_pct.isnot(None))
    L = [-s.diff_pct if side.get((s.trade_date, s.ticker)) == "팔기" else s.diff_pct for s in q]
    return dict(avg=round(sum(L) / len(L), 2), n=len(L)) if L else None


def detail(slug):
    key = SLUG.get(slug)
    if not key:
        return None
    z = snapshot()
    x, two = z["bots"][key], len(T.BOOKS[key]) > 1
    label = lambda s: T.SUBS[s] if two else ""
    pos, trades, orders = [], [], []
    for s, b in x["books"].items():
        fx = z["fx"] if b.market == "US" else 1.
        orders.append(dict(part=label(s), **_orders(b, x["rows"], z)))
        for t, p in _held(b).items():
            px, avg = _price(t, p, z["px"], b.market), (b.extra["cost"].get(t) or (0, None))[1]
            pos.append(dict(ticker=t, part=label(s), shares=p[0], avg=avg, price=px, currency="USD" if b.market == "US" else "KRW", value=round(p[0] * px * fx),
                            ret=round((px / avg / (1 + b.bc) - 1) * 100, 2) if avg else None, since=b.extra["bought"].get(t), plan=_plan(b, t)))
        cost = {}
        for _, r in x["rows"]:
            e = r.get(s)
            for t, w, q, px, why in e["fills"] if e else ():
                a = T.paid(cost, t, w, q, px)
                a = e.get("avg", {}).get(t) or a
                trades.append(dict(day=e["for"], side="sell" if w == "팔기" else "buy", ticker=t, part=label(s), shares=q, price=px, why=_why(b.market, why),
                                   currency="USD" if b.market == "US" else "KRW", ret=round((px * (1 - b.sc) / a / (1 + b.bc) - 1) * 100, 2) if a and w == "팔기" else None))
    trades = sorted(enumerate(trades), key=lambda v: (v[1]["day"], v[0]), reverse=True)
    n, trades = len(trades), [v for _, v in trades[:MAX_TRADES]]
    U = R.D["Universe"]
    want = {v["ticker"] for v in (*pos, *trades, *(r for o in orders for r in o["rows"]))}
    nm = dict(R.D["db"].session.query(U.ticker, U.name).filter(U.ticker.in_(want))) if want else {}
    for v in (*pos, *trades, *(r for o in orders for r in o["rows"])):
        v["name"] = nm.get(v["ticker"]) or v["ticker"]
    pos.sort(key=lambda v: -v["value"])
    start = sum(b.extra["start"] for b in x["books"].values())
    now, cash = sum(x["now"].values()), sum(b.cash for b in x["books"].values())
    parts = [dict(name=T.SUBS[s], pct=round((x["now"][s] - b.extra["start"]) / start * 100, 2)) for s, b in x["books"].items()] if two else []
    return dict(id=slug, name=T.NAMES[key], color=D["colors"].get(OLD[key]), eq=round(now), cash=round(cash), hold=round(now - cash), gain=round(now - start),
                markets=[dict(name={"US": "미국", "KR": "한국"}[m], open=MH.is_market_open(m)) for m in dict.fromkeys(m for _, m, _ in T.BOOKS[key].values())],
                parts=parts, slip=_slip(key, x, z), orders=orders, positions=pos, trades=trades, trades_total=n, rules=rules(key)["text"])


# ── 전략 규칙 글 ─────────────────────────────────────────────────────────
def rules(key):
    """숫자는 규칙 파일과 장부에서 읽음"""
    L, S, E, K = RB.Lead(), RB.Small(), RC.EARN, IR.RULE["KR"]
    fee = lambda b: f"{(b.bc + b.sc) * 100:.2f}%"
    us, kr = T.new_book("day", "US", 1e8), T.new_book("day", "KR", 1e8)
    chips, *text = {
        "rule_us_lead": ((f"미국 · {L.n}종목", f"{RC.CHECK['lead']}거래일마다"),
                         f"미국 시총 500위 안에서 1년 수익이 상위 30%이고 매출과 이익이 빠르게 느는 {L.n}종목. 남는 돈으로 강한 종목의 급락을 짧게 매수",
                         f"{RC.CHECK['lead']}거래일마다 점검해 {2 * L.n}위 밖이면, 또는 새 실적이 꺾이면 다음 장 시가. 급락 매수분은 5일선 회복 또는 5거래일 뒤",
                         f"종목당 {100 // L.n}% · 손절 없음 · 왕복 비용 {fee(L)}"),
        "rule_kr_small": ((f"한국 · {S.n}종목", "반년마다"),
                          f"한국 보통주 시총 하위 20% 가운데 움직임이 잔잔한 종목을 작은 순서로 {S.n}종목",
                          f"{RC.CHECK['small']}거래일마다 점검해 {2 * S.n}위 밖이면",
                          f"종목당 {100 // S.n}% · 하루 거래대금의 5%까지 나눠 매매 · 손절 없음 · 왕복 비용 {fee(S)}"),
        "rule_hybrid": (("미국 + 한국", "반반"), "실적 주도주 5천만 원 + 조용한 소형주 5천만 원", "두 규칙과 같음",
                        f"두 쪽의 돈은 서로 옮기지 않음 · 왕복 비용 미국 {fee(L)}, 한국 {fee(S)}"),
        "rule_us_intraday": (("미국 · 장중", "두 규칙 반반"),
                             f"하루 보유: 장 마감 {T.FULL - IR.RULE['US']['buy'][0]}분 전 점수가 높은 종목. 실적 급등주: 실적 발표 뒤 {_hour('US', T._hm(E['signal']))}에 {E['rise']:.0%} 넘게 오른 종목",
                             f"하루 보유는 다음 거래일 {_hour('US', IR.RULE['US']['sell'])}, 실적 급등주는 {E['hold']}거래일 뒤 마감 전",
                             f"규칙마다 {us.n}종목까지 · 맞는 종목이 없으면 현금 · 왕복 비용 {fee(us)}"),
        "rule_kr_intraday": (("한국 ETF · 장중", "하루 보유"),
                             f"{_hour('KR', K['buy'][0])}~{_hour('KR', K['buy'][-1]).split(' ', 1)[1]}에 {K['buy'][1] - K['buy'][0]}분마다, 거래가 많은 국내 ETF {R.ETF_TOP}개 가운데 점수가 높은 것",
                             f"다음 거래일 {_hour('KR', K['sell'])}",
                             f"{kr.n}종목까지 · 맞는 종목이 없으면 현금 · 왕복 비용 {fee(kr)}"),
    }[key]
    return dict(chips=chips, text=[list(x) for x in zip(("고르는 법", "파는 때", "한도"), text)])
