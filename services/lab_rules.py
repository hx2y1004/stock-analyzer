"""실험실 · 아레나 통합 3단계 — 정식 규칙 봇의 체결을 아레나 실험실 계좌에서 실제 주문으로 따라 함.

아레나 10초 루프 끝에서 tick() 이 불림(ARENA_SCHEDULER=1 인 프로세스만, 새 스레드 없음). 장부(rule_state · rule_sub_book)는 읽기만 하고,
이미 저장이 끝난 체결만 봄. 규칙 봇 쪽에서는 이 파일을 부르지 않으므로 여기서 무엇이 실패해도 장부에는 영향이 없음.
  scan : rule_state 의 fills 에서 커서 뒤의 것을 할 일(lab_rule_jobs)로 옮김. 커서와 할 일은 한 번에 저장
  work : 매도 → 매수 → 급락 매수 순서로 한 번에 MAX_SEND 건까지 주문. 기다릴 일은 next_retry_at 만 적고 넘어감(sleep 없음)
  sync_holdings: 며칠 넘게 들고 가는 장부(실적 주도주 · 조용한 소형주 · 혼합). 할 일을 만들지 않고 정규장 동안 장부의 보유 주수에 계좌를 맞춤
  diffs: 장 마감 계산이 끝난 날마다 장부와 아레나 계좌의 차이를 lab_rule_daily_diffs 에 한 줄
  restart: FRESH 의 봇을 시작금으로 새로 시작(봇마다 한 번만). 장부와 아레나 계좌를 같은 순간에 비움
전환 전에는 아무 일도 하지 않고 숨긴 장부(dry:)는 읽지 않음. 전환한 뒤에도 전환한 날부터의 체결만 따라 하고, 이름이 바뀌어 넘어온 그 전 체결은 건너뜀. 끄기 LAB_RULES_ENABLED=0.
"""
import json
import logging
import os
from contextlib import ExitStack
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_DOWN, ROUND_FLOOR, Decimal
from types import SimpleNamespace

import bots.rule_launch as L
import bots.rule_trader as T
import market.market_hours as MH
import market.splits as SP
from services import arena_exchange as EX
from services.arena_fx import dec

log = logging.getLogger("lab_rules")

# 장부(봇/몫) → 계좌 이름. 시작금은 rule_trader.BOOKS, 칸 수는 장부 객체에서 읽음
BOOKS = {"rule_us_lead/us": ("lab-us-lead", "실험실 실적 주도주"), "rule_us_intraday/day": ("lab-us-day", "실험실 미국 하루 보유"),
         "rule_us_intraday/earn": ("lab-us-earn", "실험실 미국 실적 급등주"), "rule_kr_intraday/day": ("lab-kr-day", "실험실 한국 장중 ETF"),
         "rule_kr_small/kr": ("lab-kr-small", "실험실 조용한 소형주"), "rule_hybrid/kr": ("lab-mix-kr", "실험실 혼합 한국"),
         "rule_hybrid/us": ("lab-mix-us", "실험실 혼합 미국")}
# 장부(봇/몫) → 실행 방식 · 실체결 설정. mode "fills" = 체결 한 줄을 주문 하나로(없으면 이것), "sync" = 보유 주수 맞추기. 여기 없는 장부는 예전 체결 방식
BOOK_OPTS = {"rule_kr_small/kr": {"mode": "sync", "trade_fill_enabled": True, "fill_share": 1.0},
             "rule_hybrid/kr": {"mode": "sync", "trade_fill_enabled": True, "fill_share": 1.0},
             "rule_us_lead/us": {"mode": "sync", "trade_fill_enabled": False, "fill_share": 1.0},
             "rule_hybrid/us": {"mode": "sync", "trade_fill_enabled": False, "fill_share": 1.0}}
MAX_SEND = 2                    # 한 번에 보내는 주문 수 (아레나 자동 청산이 밀리지 않게)
MIN_GAP = 5                     # nudge 로 루프가 자주 깨어나도 이보다 자주 돌지 않음(초)
WAIT_FILL = 185                 # 미체결로 보고 취소하기까지 (같은 종목 매수 간격 180초보다 길어야 함)
WAIT_ERR = 30                   # 시세 · 환율이 없을 때 다시 보기까지
BUY_TRIES = 2                   # 매수는 처음 + 재주문 1번
BUY_GIVE_UP = 1800              # 시세 없음 등으로 주문도 못 낸 매수를 포기하기까지
BLOCK_SEC = 600                 # 앞 차례(매도 → 매수 → 급락 매수)가 안 끝날 때 기다리는 한도
LOOKBACK = 10                   # 며칠 전 장부 행까지 보는지(달력)
SLOT_BUFFER, EDGE, KR_MARKET_PAD = Decimal("0.985"), Decimal("0.003"), Decimal("0.005")
MAX_SHRINK = 3
NO_CARRY = ("rule_us_intraday/day", "rule_kr_intraday/day")      # 못 산 매수를 다음 날로 넘기지 않는 장부: 다음 날 개장 30분 뒤에 파는 규칙이라 넘기면 다른 매매가 됨
TO_LIMIT = ("market_requires_orderbook", "grade_c_market", "grade_b_extended")
TO_NEXT_OPEN = ("grade_c_extended", "market_closed")
TOO_MUCH = ("order_too_large", "insufficient_cash", "insufficient_krw")
NEVER_BUY = ("etn_not_allowed", "managed_stock", "bad_ticker", "kill_switch", "agent_disabled", "no_wallet")
OPEN = ("pending", "deferred_next_open")
FRESH = ("rule_us_lead", "rule_kr_small", "rule_hybrid")          # 시작금으로 새로 시작할 봇(봇마다 한 번만): 전환 전에 산 종목이 아레나 계좌에 없어 다음 점검일까지 비어 있게 됨
WAIT_FRESH = FRESH[1:]          # 새로 시작하기 전에는 계좌를 만들지 않는 봇 (그때까지 화면은 규칙 장부)
FRESH_HOURS = (18, 22)          # 비우는 시각(한국). 두 시장이 쉬고, 미국 개장 전에 장 마감 계산이 다시 돌 시간이 남는 때

D = {}                          # db · State · SubBook · Cursor · Job · DailyDiff
_MEM = {"last": 0.0, "sent": 0, "turn": 0, "fresh": set(), "again": {}}      # fresh = 새로 시작을 마친 봇, again = 실패한 봇을 다시 해 볼 시각
_WAIT, _GONE = {}, {}           # 주수 맞추기: 다시 볼 시각 {장부 · (장부, 종목) · 주문 번호: epoch}, 상장폐지 종목 {장부: (장부 저장 시각, 종목들)}


class _Later(Exception):
    """지금은 주문을 만들 수 없음 (시세 · 환율 없음)"""


def init(deps):
    D.update(deps)
    _MEM.update(last=0.0, sent=0, turn=0, fresh=set(), again={})
    _WAIT.clear()
    _GONE.clear()


def start_day():
    """예전 봇을 끄고 전환한 날. 날짜가 비었거나 아직 전환 전이면 None"""
    return L.day() if T.RULE_LAUNCH_DATE and L.launched() else None


def tick(now=None):
    """→ 이번에 보낸 주문 수"""
    if os.environ.get("LAB_RULES_ENABLED", "1").strip() == "0" or "Job" not in D:
        return 0
    start = start_day()
    if not start:
        return 0
    now = EX._now() if now is None else now
    if 0 <= now - _MEM["last"] < MIN_GAP:
        return 0
    _MEM["last"] = now
    n = 0
    try:
        restart(now)
    except Exception as e:
        D["db"].session.rollback()
        log.warning("[LAB] restart: %s: %s", type(e).__name__, e)
    for step in (scan, work, sync_holdings, diffs):
        _MEM["sent"] = n
        try:
            n += step(_agents(now), start, now) or 0
        except Exception as e:
            D["db"].session.rollback()
            log.warning("[LAB] %s: %s: %s", step.__name__, type(e).__name__, e)
    return n


# ── 시작금으로 새로 시작 (봇마다 한 번만) ────────────────────────────────
def _fresh(bot):
    """새로 시작을 마친 봇인지. 마친 표시는 ai_cache 에 만료 없이 남고, 한 번 확인하면 메모리에"""
    if bot not in _MEM["fresh"] and L.restarted(bot):
        _MEM["fresh"].add(bot)
    return bot in _MEM["fresh"]


def restart(now):
    """규칙 봇의 계산 · 옛 봇 배치와 겹치지 않게 두 잠금을 잡고 비움. → 비운 봇"""
    if not FRESH_HOURS[0] <= datetime.fromtimestamp(now, EX.KST).hour < FRESH_HOURS[1]:
        return []
    todo = [x for x in FRESH if now >= _MEM["again"].get(x, 0) and not _fresh(x)]
    a, b, done = T.R._LOCK, L.D["engine"]._RUN_LOCK, []
    if not todo or not a.acquire(blocking=False):
        return done
    try:
        if not b.acquire(blocking=False):
            return done
        try:
            for bot in todo:                                            # 한 봇이 실패해도 다른 봇은 그대로 진행
                try:
                    _restart(bot, now)
                    done.append(bot)
                except Exception as e:
                    D["db"].session.rollback()
                    _MEM["again"][bot] = now + 300
                    log.warning("[LAB] %s 새로 시작 실패(되돌림): %s: %s", T.NAMES[bot], type(e).__name__, e)
        finally:
            b.release()
    finally:
        a.release()
    return done


def _restart(bot, now):
    """기록을 ai_cache 에 보관 → 장부 · 자산 기록 · 따라 하기 기록 · 아레나 계좌(혼합은 둘)를 비움 → 마지막에 한 번만 저장. 중간에 실패하면 모두 되돌림"""
    s, A, P, W, X = D["db"].session, EX.M("ArenaAgent"), EX.M("ArenaPosition"), EX.M("ArenaWallet"), L.D["trader"].D["AssetSnapshot"]
    s.rollback()
    u, books = L.D["User"].query.filter_by(provider="bot", provider_id=bot).one(), [rb for rb in BOOKS if rb.split("/")[0] == bot]
    agents = {}
    for x in A.query.filter(A.agent_type == EX.LAB, A.rule_book.in_(books), A.cloned_from_agent_id.is_(None)).order_by(A.id):
        agents.setdefault(x.rule_book, x)
    agents, ids = list(agents.values()), sorted(x.id for x in agents.values())
    gone = {k: M.query.filter(c) for k, M, c in (
        *((k, T.R.D[k], T.R.D[k].bot_key == bot) for k in ("State", "SubBook", "Slip")),
        ("AssetSnapshot", X, X.user_id == u.id),
        *((k, D[k], D[k].rule_book.in_(books)) for k in ("Cursor", "Job", "DailyDiff")))}
    row = lambda r: {c.name: getattr(r, c.name) for c in r.__table__.columns}
    with ExitStack() as locks:                                          # 저장하고 메모리를 정리할 때까지 두 계좌를 모두 잡고 있음
        for i in ids:
            locks.enter_context(EX.locked(i))
        keep = {k: [row(r) for r in q] for k, q in gone.items()}
        if ids:
            keep.update(ArenaWallet=[row(r) for r in W.query.filter(W.agent_id.in_(ids))], ArenaPosition=[row(r) for r in P.query.filter(P.agent_id.in_(ids))])
        at = datetime.fromtimestamp(now, EX.KST).isoformat(timespec="minutes")
        L._put(f"{L.RESTART}{bot}:backup", "rule_restart", {"at": at, **keep})
        L._put(L.RESTART + bot, "rule_restart", {"at": at})
        for q in gone.values():
            q.delete(synchronize_session=False)
        s.expire_all()
        L._mirror([bot])                                                # 순위에 쓰는 계좌도 빈 장부(시작금)로
        clean = [EX.reset_lab_agent(x, now=now, reason="장부와 같은 날 시작금으로 새로 시작", commit=False)[1] for x in agents]
        s.commit()
        for f in clean:
            f()
    _MEM["fresh"].add(bot)
    for m in {m for _, m, _ in T.BOOKS[bot].values()}:                  # 오늘 계산을 마쳤다는 표시를 지워 빈 장부로 다시 계산하게 함
        T._memo.pop(f"calc {m}", None)
    log.warning("[LAB] %s 새로 시작: 보관한 줄 %s", T.NAMES[bot], {k: len(v) for k, v in keep.items()})


# ── 계좌 · 날짜 ─────────────────────────────────────────────────────────
def _spec(rb):
    """→ (종류, 시장, 시작금)"""
    bot, sub = rb.split("/")
    return T.BOOKS[bot][sub]


def _slots(rb):
    return T.new_book(*_spec(rb)).n


def _agents(now):
    """→ {장부: 계좌}. 없으면 만듦 (rule_book 컬럼으로 찾으므로 여러 번 불러도 하나)"""
    A, out = EX.M("ArenaAgent"), {}
    for a in A.query.filter(A.agent_type == EX.LAB, A.rule_book.in_(BOOKS), A.cloned_from_agent_id.is_(None)).order_by(A.id):
        out.setdefault(a.rule_book, a)
    for rb, (slug, nick) in BOOKS.items():
        if rb.split("/")[0] in WAIT_FRESH and not _fresh(rb.split("/")[0]):
            out.pop(rb, None)
            continue
        for tail in ("", "-2", "-3") if rb not in out else ():          # 다른 사람이 같은 이름을 이미 쓰면 번호를 붙임
            try:
                out[rb] = EX.create_lab_agent(slug + tail, nick + tail.replace("-", " "), initial_krw=int(_spec(rb)[2]), rule_book=rb,
                                              strategy_summary=f"{nick.removeprefix('실험실 ')} 규칙의 장부 체결을 아레나 주문으로 따라 합니다", now=now)
                break
            except EX.ArenaError as e:
                if e.code != "agent_exists":
                    raise
    return out


def _tz(market):
    return EX.KST if market == "KR" else EX.ET


def _today(market, now):
    return datetime.fromtimestamp(now, _tz(market)).date()


def _next_open(market, now):
    """다음 정규장 개장 1분 뒤"""
    d = _today(market, now)
    while True:
        w = MH.session_window(market, d)
        if w:
            at = datetime(d.year, d.month, d.day, *w[0], tzinfo=_tz(market)).timestamp() + 60
            if at > now:
                return at
        d += timedelta(days=1)


def _joined(agent, market):
    return str(_today(market, EX._epoch(agent.approved_at))) if agent.approved_at else ""


# ── 장부 → 할 일 ────────────────────────────────────────────────────────
def _entries(agents, start, now):
    """정식 장부의 최근 날들 → (장부, 계좌, check_date, 그날 줄)"""
    S = D["State"]
    since = str(EX.kst_date(now) - timedelta(days=LOOKBACK))
    keys = {rb.split("/")[0] for rb in agents}                          # 정식 이름만. dry: 는 이름이 달라 걸리지 않음
    rows = [(r.bot_key, r.check_date, r.orders_json) for r in S.query.filter(S.bot_key.in_(keys), S.check_date >= since).order_by(S.check_date)]
    for bot, day, text in rows:
        z = json.loads(text or "{}")
        for rb, a in agents.items():
            b, sub = rb.split("/")
            if b == bot and z.get(sub):
                yield rb, a, day, z[sub]


def is_sync(rb):
    return BOOK_OPTS.get(rb, {}).get("mode") == "sync"


def _by_fills(agents):
    return {rb: a for rb, a in agents.items() if not is_sync(rb)}


def scan(agents, start, now):
    C, s, agents = D["Cursor"], D["db"].session, _by_fills(agents)
    for rb, a, check, e in _entries(agents, start, now):
        F, day = e.get("fills") or [], str(e.get("for") or "")
        if not F or day < max(start, _joined(a, _spec(rb)[1])):         # 계좌가 생기기 전의 체결은 따라 하지 않음
            continue
        cur = C.query.filter_by(rule_book=rb, check_date=check).first()
        last = cur.last_mirrored_fill_idx if cur else -1
        if last >= len(F) - 1:
            continue
        if cur is None:
            cur = C(rule_book=rb, check_date=check)
            s.add(cur)
        _plan(rb, check, day, e, last + 1, now)
        cur.last_mirrored_fill_idx, cur.updated_at = len(F) - 1, EX._utc_naive(now)
        s.commit()                                                      # 커서와 할 일이 같이 저장됨


def _dip_ratios(e):
    """급락 매수마다 {체결 번호: 그때 남은 현금에서 쓴 비율}. 줄에 남은 마지막 현금에서 거꾸로 되짚음(급락 매수가 늘 맨 끝)"""
    left, out, fx = e.get("cash"), {}, float(EX._fx_valuation() or 0)
    for i in range(len(e["fills"]) - 1, -1, -1):
        _, w, q, px, why = e["fills"][i]
        if w != "사기" or why != "급락" or left is None or not fx:
            break
        cost = q * px * fx * (1 + T.RB.Lead().bc)
        left = max(left, 0) + cost
        out[i] = min(1.0, cost / left)
    return out


def _plan(rb, check, day, e, first, now):
    J, s, market = D["Job"], D["db"].session, _spec(rb)[1]
    ratios, seen = _dip_ratios(e), set()
    for i in range(first, len(e["fills"])):
        t, w, q, px, why = e["fills"][i]
        side = "BUY" if w == "사기" else "SELL"
        if (t, side) in seen or J.query.filter_by(rule_book=rb, for_date=day, ticker=t, side=side).first():
            log.warning("[LAB] 같은 날 같은 종목 체결이 또 있어 건너뜀: %s %s %s %s", rb, day, t, side)
            continue
        seen.add((t, side))
        j = J(rule_book=rb, check_date=check, fill_idx=i, for_date=day, market=market, ticker=t, side=side, why=str(why)[:80],
              phase=0 if side == "SELL" else 2 if why == "급락" else 1, book_qty=q, book_price=px, cash_ratio=ratios.get(i),
              attempt=1, shrink=0, status="pending", next_retry_at=now, created_at=now, updated_at=now)
        if why == "상장폐지":
            j.status, j.last_error = "skipped_delist", "상장폐지는 아레나에서 팔 수 없음"
            log.warning("[LAB] 상장폐지 매도 건너뜀: %s %s %s", rb, day, t)
        elif side == "BUY" and day != str(_today(market, now)):
            j.status, j.last_error = "unfilled", "거래일이 지난 매수"
        s.add(j)


# ── 할 일 → 주문 ────────────────────────────────────────────────────────
def work(agents, start, now):
    J, sent, agents = D["Job"], 0, _by_fills(agents)
    for (i,) in J.query.filter(J.status.in_(OPEN), J.order_id.isnot(None), J.rule_book.in_(agents)).with_entities(J.id).all():
        _settle(J.query.get(i), now)
    done = set()
    while sent < MAX_SEND:
        q = J.query.filter(J.status.in_(OPEN), J.next_retry_at <= now, J.rule_book.in_(agents))
        j = next((x for x in q.order_by(J.phase, J.for_date, J.id) if (x.id, x.payload_json) not in done), None)
        if j is None:
            break
        jid = j.id
        done.add((jid, j.payload_json))                                 # 같은 상태로 두 번 보지 않음
        try:
            sent += _step(j, agents[j.rule_book], now)
        except Exception as e:                                          # 주문이 들어갔는지 모르므로 저장한 본문은 그대로 둠
            D["db"].session.rollback()
            log.warning("[LAB] 할 일 %s: %s: %s", jid, type(e).__name__, e)
            _save(J.query.get(jid), now, next_retry_at=now + WAIT_ERR, last_error=f"{type(e).__name__}: {e}")
    return sent


def _save(j, now, **kw):
    if kw.get("last_error"):
        kw["last_error"] = str(kw["last_error"])[:200]
    for k, v in kw.items():
        setattr(j, k, v)
    j.updated_at = now
    if "status" in kw and kw["status"] not in OPEN:
        _restat(j)
    D["db"].session.commit()


def _settle(j, now):
    """주문의 지금 상태를 할 일에 옮김"""
    o = EX.M("ArenaOrder").query.get(j.order_id)
    if o is not None and o.status == "FILLED" and (j.side == "BUY" or o.fill_qty >= o.req_qty):      # 매도가 일부만 됐으면 남은 것을 다시 냄
        _save(j, now, status="filled", fill_price=float(o.fill_price), fill_qty=o.fill_qty, last_error=None)
    elif o is None or o.status not in EX.OPEN:
        _again(j, now)


def _again(j, now):
    """이번 회차가 체결 없이 끝남 → 다음 회차 (매수는 재주문 1번까지)"""
    if j.side == "BUY" and j.attempt >= BUY_TRIES:
        return _save(j, now, status="unfilled", order_id=None, last_error=f"{BUY_TRIES}번 주문했지만 체결되지 않음")
    _save(j, now, attempt=j.attempt + 1, order_id=None, idem_key=None, payload_json=None, next_retry_at=now)


def _cancel(j, agent, now):
    """대기 주문 취소. 이미 끝난 주문이면 그 상태대로"""
    try:
        EX.cancel_order(agent, j.order_id, now=now)
    except EX.ArenaError as e:
        D["db"].session.rollback()
        if e.code not in ("not_pending", "not_found"):
            raise
    _settle(j, now)


def _defer(j, now, why):
    """다음 정규장 개장으로 미룸. NO_CARRY 장부의 매수는 미루지 않고 포기"""
    if j.side == "BUY" and j.rule_book in NO_CARRY:
        return _save(j, now, status="unfilled", last_error=f"정규장 안에 못 삼 ({why})")
    _save(j, now, status="deferred_next_open", next_retry_at=_next_open(j.market, now), started_at=None, payload_json=None, idem_key=None, last_error=why)


def _find(j, agent):
    return EX.M("ArenaOrder").query.filter_by(agent_id=agent.id, idempotency_key=j.idem_key).first() if j.idem_key else None


def _adopt(j, o, now):
    """멱등 키로 찾은 주문을 이어 받음"""
    _save(j, now, status="pending", order_id=o.id, next_retry_at=EX._epoch(o.created_at) + WAIT_FILL, last_error=None)
    _settle(j, now)


def _drop_buys(j, agent, now):
    """장부가 이미 판 종목의 아직 안 끝난 매수를 그만둠 (팔 물량이 뒤늦게 생기지 않게)"""
    J = D["Job"]
    for b in J.query.filter(J.rule_book == j.rule_book, J.ticker == j.ticker, J.side == "BUY", J.status.in_(OPEN), J.id < j.id).all():
        if b.order_id is None and (o := _find(b, agent)):
            b.order_id = o.id
        if b.order_id:
            _cancel(b, agent, now)
        if b.status in OPEN:
            _save(b, now, status="unfilled", order_id=None, last_error="사기 전에 장부가 먼저 팖")


def _blocked(j, now):
    """앞 차례가 아직 안 끝났으면 True. 같은 종목의 매도는 끝까지, 다른 종목은 BLOCK_SEC 까지만 기다림"""
    J = D["Job"]
    for x in J.query.filter(J.rule_book == j.rule_book, J.phase < j.phase, J.status.in_(OPEN), J.for_date <= j.for_date):
        if x.ticker == j.ticker or x.status == "pending" and now - (x.started_at or x.created_at) < BLOCK_SEC:
            return True
    return False


def _step(j, agent, now):
    """할 일 하나를 한 걸음. → 주문을 보냈으면 1. 끝날 때는 늘 상태나 next_retry_at 이 바뀌어 있음"""
    if j.order_id:                                                      # WAIT_FILL 이 지난 대기 주문
        _cancel(j, agent, now)
        if j.status not in OPEN:
            return 0
    elif (o := _find(j, agent)) is not None:                            # 보낸 뒤 저장하기 전에 꺼졌던 것
        _adopt(j, o, now)
        return 0
    P, today = EX.M("ArenaPosition"), _today(j.market, now)
    held = P.query.filter_by(agent_id=agent.id, ticker=j.ticker).first()
    if j.side == "SELL":
        _drop_buys(j, agent, now)
        held = P.query.filter_by(agent_id=agent.id, ticker=j.ticker).first()
        if held is None or not held.qty:
            _save(j, now, status="skipped_no_position", last_error="아레나 계좌에 없는 종목")
            return 0
    else:
        until = date.fromisoformat(j.for_date)
        if j.status == "deferred_next_open":
            until = MH.next_trading_day(j.market, until)
        if today > until or j.started_at and now - j.started_at > BUY_GIVE_UP:
            _save(j, now, status="unfilled", last_error=j.last_error if today <= until else "거래일이 지난 매수")
            return 0
    session = EX.session_of(j.market, now)
    if session == "closed" or session != "regular" and (j.status == "deferred_next_open" or MH.us_session(datetime.fromtimestamp(now, timezone.utc)) == "overnight"):
        _defer(j, now, "정규장이 끝남")
        return 0
    if j.side == "BUY" and _blocked(j, now):
        _save(j, now, next_retry_at=now + MIN_GAP)
        return 0
    if not j.started_at:
        j.started_at = now
    if not j.payload_json:
        try:
            body, why = _body(j, agent, held, session, now)
        except (_Later, EX.FxError) as e:
            _save(j, now, next_retry_at=now + WAIT_ERR, last_error=e)
            return 1                                                    # 시세를 물어봤으므로 한 건으로 셈
        except EX.ArenaError as e:
            D["db"].session.rollback()
            return _refused(j, agent, e, now)
        if body is None:
            _save(j, now, status="unfilled", last_error=why)
            return 1
        j.payload_json = json.dumps(body, ensure_ascii=False)
        j.idem_key = f"lab:{j.rule_book.replace('/', '.')}:{j.for_date}:{j.ticker}:{j.side.lower()}:{j.attempt}"
        _save(j, now)                                                   # 보내기 전에 저장: 도중에 꺼져도 같은 본문으로 이어 감
    try:
        _, r = EX.place_order(agent, json.loads(j.payload_json), idem_key=j.idem_key, now=now)
    except EX.ArenaError as e:
        D["db"].session.rollback()
        return _refused(j, agent, e, now)
    _save(j, now, status="pending", order_id=r["order"]["id"], next_retry_at=now + WAIT_FILL, last_error=None)
    _settle(j, now)
    return 1


def _refused(j, agent, e, now):
    """주문 거절. 거절된 주문은 원장에 남지 않으므로 같은 회차 · 같은 키를 새 본문으로 다시 써도 됨"""
    J, msg, body = D["Job"], f"{e.code}: {e.msg}", json.loads(j.payload_json) if j.payload_json else {}
    if e.status == 429:                                                 # 본문은 그대로 두고 알려 준 시각에 다시
        at = now + max(1, int(e.extra.get("retry_after") or WAIT_ERR))
        if e.code == "rate_limited":                                    # 계좌 전체의 한도: 같은 계좌의 다른 할 일도 같이 미룸
            for x in J.query.filter(J.rule_book == j.rule_book, J.status.in_(OPEN), J.order_id.is_(None), J.next_retry_at < at):
                x.next_retry_at = at
        _save(j, now, next_retry_at=at, last_error=msg)
    elif e.code == "idempotency_conflict":
        o = _find(j, agent)
        if o is not None:
            _adopt(j, o, now)
        else:
            _again(j, now)
    elif e.code in TO_LIMIT and body.get("order_type") == "MARKET":     # 바로 이어서 지정가로 (한 번에 보내는 수를 넘으면 다음 차례)
        body.update(order_type="LIMIT", limit_price=_limit_now(j, now))
        _save(j, now, payload_json=json.dumps(body, ensure_ascii=False), next_retry_at=now, last_error=msg)
    elif e.code in TO_NEXT_OPEN:
        _defer(j, now, msg)
    elif j.side == "BUY" and (e.code in NEVER_BUY or e.code in TOO_MUCH and j.shrink >= MAX_SHRINK):
        _save(j, now, status="unfilled", last_error=msg)
    else:
        _save(j, now, payload_json=None, idem_key=None, shrink=j.shrink + (e.code in TOO_MUCH), last_error=msg,
              next_retry_at=now + (MIN_GAP if e.code in TOO_MUCH else WAIT_ERR))
    return 1


# ── 주문 본문 ───────────────────────────────────────────────────────────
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


def _limit_now(j, now):
    """시장가가 거절된 뒤의 지정가 → 본문에 넣을 문자열. 시세를 못 받으면 _Later 대신 장부 값 기준(±30% 검사는 원장이 함)"""
    inst = EX.instrument(j.ticker, j.market, now)
    try:
        px = _price(j, now)
    except _Later:
        px = dec(j.book_price)
    return EX.s4(_limit(j, px, inst, now))


def free_cash(w, market, now):
    """→ (지금 쓸 수 있는 돈(그 시장 돈), 환율). 미국은 place_order 의 자동 환전과 같은 식. 환율이 없으면 FxError"""
    krw = Decimal(int(w.krw_cash) - int(w.reserved_krw or 0))
    if market != "US":
        return krw, Decimal(1)
    fx = EX.D["fx"].get_rate(now)[0]
    return (EX.d4(w.usd_cash) or 0) - (EX.d4(w.reserved_usd) or 0) + (max(Decimal(0), krw - 1) / (fx * (1 + EX.FX_SPREAD))).quantize(EX.Q4, ROUND_DOWN), fx


def fit_qty(agent, market, inst, session, px, now, share, cash_ratio=None, shrink=0):
    """→ (주수, 0일 때 까닭). 한 몫(총자산 × share) · 남은 현금 · 거래대금 한도 가운데 가장 작은 것. px = 주문에 쓸 값. lab_runner 도 씀"""
    w = EX.M("ArenaWallet").query.get(agent.id)
    fee, (cash, fx) = EX.FEE[market]["buy"], free_cash(w, market, now)
    if cash_ratio is not None:                                          # 급락 매수: 남은 현금에서 장부와 같은 비율
        want = cash * Decimal(str(cash_ratio))
    else:
        want = Decimal(EX.equity_krw(agent.id, w, fx if market == "US" else None)) * share / fx
    tv = dec(inst.get("avg_turnover_20d"))
    caps = {"한 몫이 1주 값보다 작음": want * SLOT_BUFFER / px, "현금이 모자람": cash / (px * (1 + fee + (EX.SLIP_BPS["C"] / 10000 if market == "KR" else 0)))}
    if tv is not None and not EX.uses_trade_fill(agent):
        caps["거래대금 한도가 1주 값보다 작음"] = tv * EX.TURNOVER_PCT[session] / px
    why = min(caps, key=caps.get)
    return int((caps[why] * Decimal("0.98") ** shrink).to_integral_value(ROUND_FLOOR)), why


def _buy_qty(j, agent, inst, session, px, now):
    return fit_qty(agent, j.market, inst, session, px, now, Decimal(1) / _slots(j.rule_book), j.cash_ratio, j.shrink)


def _body(j, agent, held, session, now):
    """→ (본문, None) 또는 (None, 못 사는 까닭)"""
    inst = EX.instrument(j.ticker, j.market, now)
    px = _price(j, now)
    lim = _limit(j, px, inst, now)
    if j.side == "SELL":
        qty = int(held.qty) - int(held.reserved_qty or 0)
        if qty <= 0:
            raise _Later("다른 매도 주문에 묶여 있음")
    else:
        qty, why = _buy_qty(j, agent, inst, session, lim if j.market == "US" else max(lim, px * (1 + KR_MARKET_PAD)), now)
        if qty <= 0:
            return None, why
    b = {"ticker": j.ticker, "side": j.side, "qty": qty, "tif": "DAY", "journal": journal(j)}
    b.update({"order_type": "MARKET"} if j.market == "KR" else {"order_type": "LIMIT", "limit_price": EX.s4(lim)})
    return b, None


def _fit(text, key):
    lo, hi = EX.JOURNAL_LIMITS[key]
    text = " ".join(str(text).split())
    return (text if len(text) >= lo else f"{text} (규칙 봇 장부를 따라 하는 자동 기록입니다. 사람이 따로 판단하지 않았습니다.)")[:hi].strip()


def journal(j):
    """자동 매매일지. 규칙의 내부 이름은 쓰지 않음"""
    book, name, w = BOOKS[j.rule_book][1].removeprefix("실험실 "), EX.name_of(j.ticker) or j.ticker, "매수" if j.side == "BUY" else "매도"
    return {"headline": _fit(f"{book} 규칙 {w} · {name}", "headline"),
            "reasoning": _fit(f"{book} 규칙의 장부가 {j.for_date} 에 {name}({j.ticker}) {j.book_qty:g}주를 {j.book_price:,.2f} 에 {w}했습니다. 까닭: {j.why}. "
                              "같은 날 아레나 계좌에서도 주문해 실제 체결과 장부의 차이를 잽니다.", "reasoning"),
            "invalidation": _fit("규칙이 매도를 정하면 그날 전량 팝니다. 따로 손절 · 익절은 두지 않습니다." if j.side == "BUY"
                                 else "장부가 이미 팔았으므로 체결될 때까지 값을 고쳐 다시 주문합니다.", "invalidation")}


# ── 보유 주수 맞추기 (나눠 사고파는 장부) ─────────────────────────────────
def sync_holdings(agents, start, now):
    """정규장 동안 장부의 보유 주수 - 계좌 보유 - 대기 주문의 남은 수량만큼 주문. 기억해 둘 것은 주문 표에 다 있어 못 채운 수량은 다음 거래일의 차이로 이어짐"""
    s, books = D["db"].session, [x for x in agents.items() if is_sync(x[0])]
    if not books:
        return 0
    s.expire_all()                                                      # 자동 체결이 바꾼 주문 · 보유를 새로 읽음
    _MEM["turn"] += 1
    k, sent = _MEM["turn"] % len(books), 0
    for rb, a in books[k:] + books[:k]:                                 # 한 계좌가 차례를 독차지하지 않게 번갈아
        sent += _sync_book(rb, a, now, MAX_SEND - _MEM["sent"] - sent)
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


def delisted(rb, stamp=None):
    """장부가 상장폐지로 정리한 종목. 아레나에서는 팔 수 없어 보유로 남음. stamp = 장부를 마지막으로 저장한 시각(그때만 다시 읽음)"""
    bot, sub = rb.split("/")
    if stamp is None:
        stamp = D["SubBook"].query.filter_by(bot_key=bot, sub_key=sub).with_entities(D["SubBook"].updated_at).scalar()
    if _GONE.get(rb, (0,))[0] != stamp:
        S = D["State"]
        rows = [json.loads(t).get(sub) or {} for t, in S.query.filter(S.bot_key == bot, S.orders_json.contains("상장폐지")).with_entities(S.orders_json)]
        _GONE[rb] = stamp, frozenset(f[0] for e in rows for f in e.get("fills") or [] if f[4] == "상장폐지")
    return _GONE[rb][1]


def _split_gap(t, p, marks, market, now):
    """액면분할을 장부와 계좌 가운데 한쪽만 맞춘 종목이면 True(주수를 견줄 수 없음). 계좌가 늦었으면 바로 맞춰 보게 함"""
    since = str(EX.kst_date(now) - timedelta(days=5))
    book = {d for x, _, d in (m.partition("|") for m in marks) if x == t and d >= since and p.opened_at and d > str(_today(market, EX._epoch(p.opened_at)))}      # 산 날은 그 시장의 날짜로 (미국은 한국 자정을 넘겨 삼)
    S = SP.D["AppliedStockSplit"]
    mine = {str(d) for d, in S.query.filter(S.account_type == "arena", S.holding_id == p.id, S.split_date >= date.fromisoformat(since)).with_entities(S.split_date)}
    if book - mine:
        EX._guard_drop(p.ticker, now)
    return book != mine


def _sync_book(rb, agent, now, room):
    """장부 하나. → 주문을 냈거나 시세를 물어본 수"""
    (bot, sub), market, aid = rb.split("/"), _spec(rb)[1], agent.id
    O, P = EX.M("ArenaOrder"), EX.M("ArenaPosition")
    live = O.query.filter(O.agent_id == aid, O.status.in_(EX.OPEN)).order_by(O.id).all()
    if EX.session_of(market, now) != "regular":
        _drop(agent, live, now)                                         # 정규장이 끝나면 남은 주문을 거둠 (장외에서 체결되지 않게)
        return 0
    b = D["SubBook"].query.filter_by(bot_key=bot, sub_key=sub).first()
    if b is None:
        return 0
    z, have, by = json.loads(b.holdings_json), {p.ticker: p for p in P.query.filter_by(agent_id=aid)}, {}
    for o in live:
        by.setdefault(o.ticker, []).append(o)
    mine = {t.split(".")[0]: t for t in (*have, *by)}                   # 코스닥 → 코스피로 옮긴 종목은 장부의 이름만 바뀜(.KQ → .KS)
    name, want = lambda t: mine.get(t.split(".")[0], t), {}
    for t, p in (*z["main"].items(), *z.get("dips", {}).items()):
        want[name(t)] = want.get(name(t), 0) + int(p[0])
    marks = [f"{name(m.split('|')[0])}|{m.split('|')[1]}" for m in (z.get("extra") or {}).get("split", ())]
    gone, todo, check = {name(t) for t in delisted(rb, b.updated_at)}, [], []
    for t in dict.fromkeys((*want, *have, *by)):
        p, L_ = have.get(t), by.get(t, [])
        left = sum((o.req_qty - (o.fill_qty or 0)) * (1 if o.side == "BUY" else -1) for o in L_)
        gap = want.get(t, 0) - (int(p.qty) if p else 0)
        if gap == 0 and not L_:                                         # 맞음 (대부분의 종목 · 대부분의 때)
            continue
        if t in gone or p and _split_gap(t, p, marks, market, now) or len({o.side for o in L_}) > 1 or left * gap < 0 or abs(left) > abs(gap):
            _drop(agent, L_, now)                                       # 상장폐지 · 분할 반영 전 · 목표가 바뀌어 남은 주문이 너무 많음
        else:
            check += L_
            if gap != left:
                todo.append((t, gap - left))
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
            wait = BLOCK_SEC if e.code in NEVER_BUY else WAIT_ERR
            log.info("[LAB] 주수 맞추기 거절 %s %s %s: %s", BOOKS[rb][0], t, side, e.code)
    except Exception as e:
        D["db"].session.rollback()
        log.warning("[LAB] 주수 맞추기 %s %s: %s: %s", BOOKS[rb][0], t, type(e).__name__, e)
    _WAIT[rb, t] = now + wait


def _sync_journal(rb, t, side, q, target, now):
    book, name, w = BOOKS[rb][1].removeprefix("실험실 "), EX.name_of(t) or t, "매수" if side == "BUY" else "매도"
    return {"headline": _fit(f"{book} 규칙 {w} · {name}", "headline"),
            "reasoning": _fit(f"{book} 규칙의 장부가 {name}({t}) 를 {target:,}주 들고 있어 그 주수에 맞춰 {q:,}주를 {w}합니다. 못 채운 수량은 다음 거래일에 이어서 주문합니다.", "reasoning"),
            "invalidation": _fit("규칙의 장부가 보유 주수를 바꾸면 그 주수에 맞춥니다. 따로 손절 · 익절은 두지 않습니다.", "invalidation")}


def _short(rb, have, pos, stamp):
    """장 마감 뒤 장부와 주수가 다른 종목 (상장폐지로 남은 것은 뺌)"""
    code, out = lambda t: t.split(".")[0], {}
    for t, p in have.items():
        out[code(t)] = out.get(code(t), 0) + int(p[0])
    for p in pos:
        out[code(p.ticker)] = out.get(code(p.ticker), 0) - int(p.qty)
    return {t for t, n in out.items() if n} - {code(t) for t in delisted(rb, stamp)}


def _sync_stats(rb, agent, day, short):
    """그날의 체결 결과를 종목 수로: 채운 것 = 그날 체결이 있고 장부와 주수가 같음, 못 채운 것 = 장부와 주수가 다름(short, 모르면 None)"""
    (bot, sub), market, O = rb.split("/"), _spec(rb)[1], EX.M("ArenaOrder")
    d = date.fromisoformat(day)
    a, z = (EX._utc_naive(datetime(x.year, x.month, x.day, tzinfo=_tz(market)).timestamp()) for x in (d, d + timedelta(days=1)))
    e, sums = T.entry(bot, MH.prev_trading_day(market, d))[1].get(sub) or {}, {}
    book = {(t.split(".")[0], "BUY" if w == "사기" else "SELL"): px for t, w, _, px, why in (e.get("fills") or [] if e.get("for") == day else []) if why != "상장폐지"}
    for o in O.query.filter(O.agent_id == agent.id, O.created_at >= a, O.created_at < z, O.fill_qty > 0):
        x = sums.setdefault((o.ticker.split(".")[0], o.side), [0, 0.0])
        x[0], x[1] = x[0] + o.fill_qty, x[1] + o.fill_qty * float(o.fill_price)
    gap = [(v / q / book[k] - 1) * 1e4 * (1 if k[1] == "BUY" else -1) for k, (q, v) in sums.items() if book.get(k)]
    ok, bad = len({t for t, _ in sums} - (short or set())), len(short or ())
    return dict(filled_count=ok, unfilled_count=bad, unfilled_pct=round(bad / (ok + bad) * 100, 2) if short is not None and ok + bad else None,
                avg_gap_bps=round(sum(gap) / len(gap), 2) if gap else None)


# ── 날마다 장부와 견주기 ────────────────────────────────────────────────
def _stats(rb, day):
    """그날 할 일들의 체결 결과. 상장폐지 · 미보유는 세지 않음"""
    L_ = [x for x in D["Job"].query.filter_by(rule_book=rb, for_date=day) if not x.status.startswith("skipped")]
    ok = [x for x in L_ if x.status == "filled"]
    gap = [(x.fill_price / x.book_price - 1) * 1e4 * (1 if x.side == "BUY" else -1) for x in ok if x.fill_price and x.book_price]
    return dict(filled_count=len(ok), unfilled_count=len(L_) - len(ok), unfilled_pct=round((len(L_) - len(ok)) / len(L_) * 100, 2) if L_ else None,
                avg_gap_bps=round(sum(gap) / len(gap), 2) if gap else None)


def _restat(j):
    """미뤄졌던 할 일이 끝나면 이미 적은 그날 줄의 체결 결과도 고침"""
    D["db"].session.flush()
    r = D["DailyDiff"].query.filter_by(trade_date=j.for_date, rule_book=j.rule_book).first()
    if r is not None:
        for k, v in _stats(j.rule_book, j.for_date).items():
            setattr(r, k, v)


def _base(rb, start):
    """비교의 0%: 전환한 날 직전 마감의 장부 금액. 그런 줄이 없으면 시작금"""
    bot, sub = rb.split("/")
    S = D["State"]
    for r in S.query.filter(S.bot_key == bot, S.check_date < start).order_by(S.check_date.desc()):
        eq = (json.loads(r.orders_json or "{}").get(sub) or {}).get("eq")
        if eq:
            return eq
    return _spec(rb)[2]


def diffs(agents, start, now):
    """check_date = 거래일 인 줄은 그날 장 마감 계산이 끝났다는 뜻. 그때 한 번 적음"""
    X, s = D["DailyDiff"], D["db"].session
    for rb, a, day, e in _entries(agents, start, now):
        if day < max(start, _joined(a, _spec(rb)[1])) or X.query.filter_by(trade_date=day, rule_book=rb).first():
            continue
        r = X(trade_date=day, rule_book=rb, ledger_cash_krw=e.get("cash") if e.get("status") == "wait" else None, updated_at=EX._utc_naive(now), **({} if is_sync(rb) else _stats(rb, day)))
        bot, sub, short = *rb.split("/"), None
        b = D["SubBook"].query.filter_by(bot_key=bot, sub_key=sub).first()
        z = json.loads(b.holdings_json) if b else {}
        if e.get("eq") is not None:
            r.ledger_return_pct = round((e["eq"] / _base(rb, start) - 1) * 100, 4)
        if (z.get("extra") or {}).get("as_of") == day and e.get("status") == "wait" and not e.get("fills"):      # 다음 장 매매가 시작되기 전이면 지금 보유가 곧 그날 마감 보유
            have = {**z["main"], **z["dips"]}
            r.ledger_positions = len(have)
            W, P = EX.M("ArenaWallet"), EX.M("ArenaPosition")
            w, pos, fx = W.query.get(a.id), P.query.filter_by(agent_id=a.id).all(), EX._fx_valuation(a.id)
            eq = EX.equity_krw(a.id, w, fx, price_map={t: p[1] for t, p in have.items()}, positions=pos)        # 같은 종목은 장부와 같은 종가로
            r.arena_return_pct = round((eq / int(w.initial_krw) - 1) * 100, 4)
            r.arena_cash_krw = float(int(w.krw_cash) + (EX.d4(w.usd_cash) or 0) * (fx or 0))
            r.arena_positions = len(pos)
            short = _short(rb, have, pos, b.updated_at)
            if r.ledger_return_pct is not None:
                r.return_gap_pct = round(r.arena_return_pct - r.ledger_return_pct, 4)
        if is_sync(rb):
            for k, v in _sync_stats(rb, a, day, short).items():
                setattr(r, k, v)
        s.add(r)
        s.commit()
