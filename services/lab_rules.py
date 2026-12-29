"""실험실 규칙 봇의 주문. 아레나 모의 계좌가 현금 · 보유의 유일한 원본이고, 규칙이 정한 목표 주수(bots/rule_trader)와 계좌의 차이만큼 주문함.

아레나 10초 루프 끝에서 tick() 이 불림(ARENA_SCHEDULER=1 인 프로세스만, 새 스레드 없음). 차이 = 목표 - 계좌 보유 - 대기 주문의 남은 수량.
매도 먼저, 그다음 매수. 정규장이 끝날 때까지 값을 고쳐 다시 내고, 며칠 넘게 드는 봇이 못 채운 주수는 다음 거래일의 차이로 이어짐.
예전의 장부 따라 하기 표(lab_rule_cursors · lab_rule_jobs · lab_rule_daily_diffs)는 더 이상 읽지도 쓰지도 않음. 끄기 LAB_RULES_ENABLED=0.
"""
import logging
import os
from datetime import datetime, timezone
from decimal import ROUND_DOWN, ROUND_FLOOR, Decimal
from types import SimpleNamespace

import bots.rule_launch as L
import bots.rule_trader as T
from services import arena_exchange as EX
from services.arena_fx import dec

log = logging.getLogger("lab_rules")

# 봇/몫 → 계좌 이름. 시작금은 rule_trader.BOOKS, 칸 수는 rule_trader.SLOTS
BOOKS = {"rule_us_lead/us": ("lab-us-lead", "실험실 실적 주도주"), "rule_us_intraday/day": ("lab-us-day", "실험실 미국 하루 보유"),
         "rule_us_intraday/earn": ("lab-us-earn", "실험실 미국 실적 급등주"), "rule_kr_intraday/day": ("lab-kr-day", "실험실 한국 장중 ETF"),
         "rule_kr_small/kr": ("lab-kr-small", "실험실 조용한 소형주"), "rule_hybrid/kr": ("lab-mix-kr", "실험실 혼합 한국"),
         "rule_hybrid/us": ("lab-mix-us", "실험실 혼합 미국")}
# 봇/몫 → 실체결 설정(arena_exchange 가 읽음). 여기 없는 계좌는 끔
BOOK_OPTS = {"rule_kr_small/kr": {"trade_fill_enabled": True, "fill_share": 1.0}, "rule_hybrid/kr": {"trade_fill_enabled": True, "fill_share": 1.0}}
MAX_SEND = 2                    # 한 번에 보내는 주문 수 (아레나 자동 청산이 밀리지 않게)
MIN_GAP = 5                     # nudge 로 루프가 자주 깨어나도 이보다 자주 돌지 않음(초)
WAIT_FILL = 185                 # 미체결 주문의 값을 다시 보기까지 (같은 종목 같은 방향 간격 180초보다 길어야 함)
WAIT_ERR = 30                   # 시세 · 환율이 없을 때 다시 보기까지
WAIT_NEVER = 600                # 살 수 없는 종목을 다시 보기까지
SLOT_BUFFER, EDGE = Decimal("0.985"), Decimal("0.003")
NEVER_BUY = ("etn_not_allowed", "managed_stock", "bad_ticker", "kill_switch", "agent_disabled", "no_wallet")

D = {}                          # db
_MEM = {"last": 0.0, "turn": 0}
_WAIT = {}                      # 다시 볼 시각 {봇/몫 · (봇/몫, 종목) · 주문 번호: epoch}


class _Later(Exception):
    """지금은 주문을 만들 수 없음 (시세 · 환율 없음)"""


def init(deps):
    D.update(deps)
    _MEM.update(last=0.0, turn=0)
    _WAIT.clear()


def start_day():
    """예전 봇을 끄고 전환한 날. 전환 전이면 None"""
    return L.day()


def tick(now=None):
    """→ 이번에 낸 주문 수(시세만 물어본 것도 셈)"""
    if os.environ.get("LAB_RULES_ENABLED", "1").strip() == "0" or "db" not in D or not L.launched():
        return 0
    now = EX._now() if now is None else now
    if 0 <= now - _MEM["last"] < MIN_GAP:
        return 0
    _MEM["last"] = now
    n = 0
    for step in (_sync, L.mirror):
        try:
            n += step(now) or 0
        except Exception as e:
            D["db"].session.rollback()
            log.warning("[LAB] %s: %s: %s", step.__name__, type(e).__name__, e)
    return n


# ── 계좌 · 날짜 ─────────────────────────────────────────────────────────
def _spec(rb):
    """→ (종류, 시장, 시작금)"""
    return T.SPEC[rb]


def _slots(rb):
    return T.SLOTS[_spec(rb)[0]]


def _agents(now):
    """→ {봇/몫: 계좌}. 없으면 만듦 (rule_book 컬럼으로 찾으므로 여러 번 불러도 하나)"""
    out = T.agents()
    for rb, (slug, nick) in BOOKS.items():
        for tail in ("", "-2", "-3") if rb not in out else ():          # 다른 사람이 같은 이름을 이미 쓰면 번호를 붙임
            try:
                out[rb] = EX.create_lab_agent(slug + tail, nick + tail.replace("-", " "), initial_krw=int(_spec(rb)[2]), rule_book=rb,
                                              strategy_summary=f"{nick.removeprefix('실험실 ')} 규칙으로 직접 매매합니다", now=now)
                break
            except EX.ArenaError as e:
                if e.code != "agent_exists":
                    raise
    return out


def _tz(market):
    return EX.KST if market == "KR" else EX.ET


def _today(market, now):
    return datetime.fromtimestamp(now, _tz(market)).date()


# ── 주문 값 · 수량 ───────────────────────────────────────────────────────
def _price(j, now):
    """→ 현재가. 없으면 _Later"""
    px = EX.D["quotes"].get_quote(j.ticker, now=now).get("price")
    if px is None or px <= 0:
        raise _Later("시세 없음")
    return px


def _limit(j, px, inst, now):
    """바로 체결될 지정가: 매수 +0.3% · 매도 -0.3% 를 호가 단위로. 한국은 오늘 상 · 하한가 안에서"""
    buy, etf = j.side == "BUY", j.market == "KR" and EX.is_kr_etf(EX.name_of(j.ticker), inst)
    p = EX.round_tick(j.market, px * (1 + EDGE if buy else 1 - EDGE), etf, up=buy)
    if j.market == "KR" and inst.get("limit_price_date") == str(EX.kst_date(now)):
        edge = inst.get("upper_limit_price" if buy else "lower_limit_price")
        if edge:
            p = min(p, edge) if buy else max(p, edge)
    return p


def free_cash(w, market, now):
    """→ (지금 쓸 수 있는 돈(그 시장 돈), 환율). 미국은 place_order 의 자동 환전과 같은 식. 환율이 없으면 FxError"""
    krw = Decimal(int(w.krw_cash) - int(w.reserved_krw or 0))
    if market != "US":
        return krw, Decimal(1)
    fx = EX.D["fx"].get_rate(now)[0]
    return (EX.d4(w.usd_cash) or 0) - (EX.d4(w.reserved_usd) or 0) + (max(Decimal(0), krw - 1) / (fx * (1 + EX.FX_SPREAD))).quantize(EX.Q4, ROUND_DOWN), fx


def fit_qty(agent, market, inst, session, px, now, share):
    """→ (주수, 0일 때 까닭). 한 몫(총자산 × share) · 남은 현금 · 거래대금 한도 가운데 가장 작은 것. px = 주문에 쓸 값. 커스텀 봇(lab_runner)이 씀"""
    w = EX.M("ArenaWallet").query.get(agent.id)
    fee, (cash, fx) = EX.FEE[market]["buy"], free_cash(w, market, now)
    want = Decimal(EX.equity_krw(agent.id, w, fx if market == "US" else None)) * share / fx
    tv = dec(inst.get("avg_turnover_20d"))
    caps = {"한 몫이 1주 값보다 작음": want * SLOT_BUFFER / px, "현금이 모자람": cash / (px * (1 + fee + (EX.SLIP_BPS["C"] / 10000 if market == "KR" else 0)))}
    if tv is not None and not EX.uses_trade_fill(agent):
        caps["거래대금 한도가 1주 값보다 작음"] = tv * EX.TURNOVER_PCT[session] / px
    why = min(caps, key=caps.get)
    return int(caps[why].to_integral_value(ROUND_FLOOR)), why


def _fit(text, key):
    lo, hi = EX.JOURNAL_LIMITS[key]
    text = " ".join(str(text).split())
    return (text if len(text) >= lo else f"{text} (규칙 봇의 자동 기록입니다. 사람이 따로 판단하지 않았습니다.)")[:hi].strip()


# ── 목표 주수 맞추기 ─────────────────────────────────────────────────────
def _sync(now):
    s, agents = D["db"].session, _agents(now)
    books = [(rb, agents[rb]) for rb in BOOKS]
    s.expire_all()                                                      # 자동 체결이 바꾼 주문 · 보유를 새로 읽음
    _MEM["turn"] += 1
    k, sent = _MEM["turn"] % len(books), 0
    for rb, a in books[k:] + books[:k]:                                 # 한 계좌가 차례를 독차지하지 않게 번갈아. 한 계좌가 실패해도 다음 계좌는 그대로
        try:
            sent += _sync_book(rb, a, now, MAX_SEND - sent)
        except Exception as e:
            s.rollback()
            log.warning("[LAB] %s: %s: %s", BOOKS[rb][0], type(e).__name__, e)
    return sent


def _drop(agent, orders, now):
    for i in [o.id for o in orders]:
        try:
            EX.cancel_order(agent, i, now=now)
        except EX.ArenaError as e:                                      # 그 사이 체결 · 만료됨
            D["db"].session.rollback()
            if e.code not in ("not_pending", "not_found"):
                raise
        _WAIT.pop(i, None)


def delisted(rb):
    """상장폐지된 보유 종목. 아레나에서는 팔 수 없어 계좌에 남음"""
    a = T.agents().get(rb)
    return set(T.plan(rb, a)["gone"]) if a else set()


def _sync_book(rb, agent, now, room):
    """계좌 하나. → 주문을 냈거나 시세를 물어본 수"""
    market, aid, O = _spec(rb)[1], agent.id, EX.M("ArenaOrder")
    live = O.query.filter(O.agent_id == aid, O.status.in_(EX.OPEN)).order_by(O.id).all()
    if EX.session_of(market, now) != "regular":
        _drop(agent, live, now)                                         # 정규장이 끝나면 남은 주문을 거둠 (장외에서 체결되지 않게)
        return 0
    p, H, by = T.plan(rb, agent), T.holdings(agent), {}
    done = {(t, str(d)) for _, t, _, d in T._splits(aid)} if p["splits"] else ()
    for t, d in p["splits"]:                                            # 오늘까지의 액면분할을 계좌가 아직 안 맞췄으면 바로 맞춰 보게 함
        if (t, d) not in done:
            EX._guard_drop(t, now)
    want = T.goals(rb, p, H, datetime.fromtimestamp(now, timezone.utc))
    if want is None:                                                    # 오늘 목표를 아직 안 정함
        return 0
    for o in live:
        by.setdefault(o.ticker, []).append(o)
    todo, check = [], []
    for t in dict.fromkeys((*want, *H, *by)):
        L_ = by.get(t, [])
        left = sum((o.req_qty - (o.fill_qty or 0)) * (1 if o.side == "BUY" else -1) for o in L_)
        gap = want.get(t, 0) - (H[t].qty if t in H else 0)
        if gap == 0 and not L_:                                         # 맞음 (대부분의 종목 · 대부분의 때)
            continue
        if len({o.side for o in L_}) > 1 or left * gap < 0 or abs(left) > abs(gap):
            _drop(agent, L_, now)                                       # 목표가 바뀌어 남은 주문이 너무 많음
        else:
            check += L_
            if gap != left:
                todo.append((t, gap - left))
    if not todo and not live:
        T._memo[f"done {rb}"] = p["set"]                                # 오늘 할 매매를 마침 (알림을 보낼 때)
    sent = 0
    for t, n in sorted(todo, key=lambda x: x[1] > 0):                   # 매도 먼저, 그다음 매수
        if sent < room and now >= max(_WAIT.get(rb, 0), _WAIT.get((rb, t), 0)):
            sent += 1
            _sync_order(rb, agent, t, n, market, now, want.get(t, 0))
    for o in check:                                                     # 안 팔리고 안 사지는 주문은 값이 바뀌었으면 거두고 다음 차례에 새 값으로
        if sent < room and now >= _WAIT.get(o.id, EX._epoch(o.created_at) + WAIT_FILL):
            sent += 1
            try:
                same = _limit(o, _price(o, now), EX.instrument(o.ticker, market, now), now) == EX.d4(o.limit_price)
            except _Later:
                same = True
            if same:
                _WAIT[o.id] = now + WAIT_ERR
            else:
                _drop(agent, [o], now)
    return sent


def _sync_order(rb, agent, t, n, market, now, target):
    """차이 n 주(+ 매수 · - 매도)를 지정가로. 못 내면 까닭에 맞춰 다시 볼 시각만 적음"""
    O, P, side, wait = EX.M("ArenaOrder"), EX.M("ArenaPosition"), "BUY" if n > 0 else "SELL", WAIT_ERR
    j = SimpleNamespace(ticker=t, market=market, side=side)
    try:
        inst = EX.instrument(t, market, now)
        lim = _limit(j, _price(j, now), inst, now)
        if side == "SELL":
            p = P.query.filter_by(agent_id=agent.id, ticker=t).first()
            q = min(-n, int(p.qty) - int(p.reserved_qty or 0)) if p else 0
        else:
            cash = free_cash(EX.M("ArenaWallet").query.get(agent.id), market, now)[0]
            q = min(n, int((cash - 1) / (lim * (1 + EX.FEE[market]["buy"]))))
            tv = dec(inst.get("avg_turnover_20d"))
            if tv is not None and not EX.uses_trade_fill(agent):        # 한 번에 낼 수 있는 한도만큼 나눠서. 나머지는 다음 차례의 차이로 남음
                q = min(q, int(tv * EX.TURNOVER_PCT["regular"] / lim))
        if q > 0:
            head = f"lab:sync:{rb.replace('/', '.')}:{_today(market, now)}:{t}:{side.lower()}:"
            no = O.query.filter(O.agent_id == agent.id, O.idempotency_key.startswith(head, autoescape=True)).count() + 1      # 거절된 주문은 남지 않으므로 번호가 겹치지 않음
            EX.place_order(agent, {"ticker": t, "side": side, "qty": q, "tif": "DAY", "order_type": "LIMIT", "limit_price": EX.s4(lim),
                                   "journal": _sync_journal(rb, t, side, q, target, now)}, idem_key=f"{head}{no}", now=now)
            _WAIT.pop((rb, t), None)
            return
    except (_Later, EX.FxError):
        pass
    except EX.ArenaError as e:
        D["db"].session.rollback()
        if e.status == 429:
            wait = max(1, int(e.extra.get("retry_after") or WAIT_ERR))
            if e.code == "rate_limited":                                # 계좌 전체의 한도
                _WAIT[rb] = now + wait
        else:
            wait = WAIT_NEVER if e.code in NEVER_BUY else WAIT_ERR
            log.info("[LAB] 주수 맞추기 거절 %s %s %s: %s", BOOKS[rb][0], t, side, e.code)
    except Exception as e:
        D["db"].session.rollback()
        log.warning("[LAB] 주수 맞추기 %s %s: %s: %s", BOOKS[rb][0], t, type(e).__name__, e)
    _WAIT[rb, t] = now + wait


def _sync_journal(rb, t, side, q, target, now):
    book, name, w = BOOKS[rb][1].removeprefix("실험실 "), EX.name_of(t) or t, "매수" if side == "BUY" else "매도"
    return {"headline": _fit(f"{book} 규칙 {w} · {name}", "headline"),
            "reasoning": _fit(f"{book} 규칙이 정한 {name}({t}) 의 목표는 {target:,}주입니다. 계좌를 그 주수에 맞추려고 {q:,}주를 {w}합니다.", "reasoning"),
            "invalidation": _fit("규칙이 목표 주수를 바꾸면 그 주수에 맞춥니다. 따로 손절 · 익절은 두지 않습니다.", "invalidation")}
