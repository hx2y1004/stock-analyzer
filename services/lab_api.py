"""실험실 API (통합 4단계) — /api/arena/v1/lab/*. 소유자(_is_toss_owner) 전용, 모든 응답 no-store.
정식 규칙 봇은 보기만 하고, 커스텀 봇만 만들기 · 복제 · 켜고 끄기 · 설정 변경 · 초기화 · 삭제를 할 수 있음."""
import json
import secrets
from datetime import date

from flask import Blueprint

import bots.bot_risk as BR
from market.us_names import format_display_name
from services import arena_api as API, arena_exchange as EX, lab_ai_draft as AI, lab_config as LC, lab_rules as LR, lab_rules_eval as LE, lab_runner as RUN
from services.arena_exchange import ArenaError, s4

bp = Blueprint("lab_api", __name__, url_prefix="/api/arena/v1/lab")
D = {}
DELETED = "deleted"             # 지운 봇의 status. 행과 매매 기록은 남기고 화면 · 감시에서만 뺌


def init(deps):
    D.update(deps)


@bp.before_request
def _owner_only():
    API._admin_required()


@bp.errorhandler(ArenaError)
def _error(e):
    EX._db().session.rollback()
    return API._err(e)


@bp.after_request
def _no_store(r):
    r.headers["Cache-Control"] = "no-store"
    return r


# ── 읽기 ────────────────────────────────────────────────────────────────
def _agent(agent_id, nocode=False):
    a = EX.M("ArenaAgent").query.get(agent_id)
    if a is None or a.status == DELETED or not EX.is_lab(a) or not (RUN.is_nocode(a) or a.rule_book in LR.BOOKS):
        raise ArenaError(404, "not_found", "실험실 봇이 없습니다")
    if nocode and not RUN.is_nocode(a):
        raise ArenaError(409, "rule_bot", "정식 규칙 봇은 규칙대로만 매매하는 계좌라 바꿀 수 없습니다")
    return a


def _return_pct(a):
    """→ (총자산, 수익률 %)"""
    w = EX.M("ArenaWallet").query.get(a.id)
    init = int(w.initial_krw or 0) if w else 0
    eq = EX.equity_krw(a.id, w) if init else None
    return eq, round((eq / init - 1) * 100, 4) if init else None


def _count(a):
    return EX.M("ArenaPosition").query.filter_by(agent_id=a.id).count()


def _rule_bot(rule_book, a):
    """a = 계좌(시작 전이면 None). key 는 화면용 이름 — 규칙의 내부 이름은 내보내지 않음"""
    slug, nick = LR.BOOKS[rule_book]
    start, (eq, ret) = LR.start_day(), _return_pct(a) if a else (None, None)
    return {"type": "rule", "id": a.id if a else None, "key": slug, "slug": a.slug if a else slug, "name": nick, "market": LR._spec(rule_book)[1],
            "status": "running" if a and start else "waiting", "start_date": start, "attempt_no": int(a.attempt_no or 1) if a else None,
            "equity_krw": eq, "arena_return_pct": ret, "positions_count": _count(a) if a else 0, "max_slots": LR._slots(rule_book)}


def _stored(a):
    """저장된 설정(정규화). 읽을 수 없으면 원문 그대로 — 목록에서 사라지지 않고 고치거나 지울 수 있게"""
    z = json.loads(a.strategy_config_json)
    try:
        return LC.normalize_config(z)
    except ArenaError:
        return z


def _dry_count(a):
    S = RUN.D.get("Signal")
    return S.query.filter_by(agent_id=a.id, attempt_no=int(a.attempt_no or 1)).count() if S is not None else 0


def _nocode_bot(a, clones=None):
    A, now = EX.M("ArenaAgent"), EX._now()
    cfg, snap, (eq, ret) = _stored(a), RUN.snapshot(a.id), _return_pct(a)
    cfg.pop("owner_user_id", None)                                      # 서버가 쓰는 값이라 화면에 보내지 않음
    since = API.round_start_of(a)
    try:
        lim = LC.limits(cfg)
    except Exception:                                                   # 읽을 수 없는 설정
        lim = {}
    pools = cfg.get("markets") or [cfg.get("market", "US")]
    m = pools[0][:2]
    return {"type": "nocode", "id": a.id, "slug": a.slug, "name": a.nickname, "is_enabled": a.is_enabled is not False, "attempt_no": int(a.attempt_no or 1),
            "market": m, "markets": pools, "equity_krw": eq, "return_pct": ret, "positions_count": _count(a), "max_slots": lim.get("positions"),
            "dry_run": cfg.get("dry_run") is True, "dry_run_count": _dry_count(a), "pending": LC.pending(cfg) if lim else [],
            "active_days": RUN.trading_days(m, RUN.datetime.fromtimestamp(EX._epoch(since), LR._tz(m)).date(), LR._today(m, now)) if since else 0,
            "clone_count": clones.get(a.id, 0) if clones is not None else A.query.filter(A.cloned_from_agent_id == a.id, A.status != DELETED).count(),
            "cloned_from_agent_id": a.cloned_from_agent_id, "strategy_config": cfg, "watch_count": len(snap["items"]),
            "ws_tier_count": sum(z["tier"] == "ws" for z in snap["items"])}


def _goal_price(a, p):
    """원장에 익절가를 맡기지 않는 봇(나눠서 익절 · 미리 건 익절 지정가)의 다음 익절가 | None. 화면 표시용이라 못 구하면 비움"""
    try:
        cfg = LC.views(_stored(a))[0]
        st, x = RUN.D["PosState"].query.filter_by(agent_id=a.id, ticker=p.ticker, opened_at=p.opened_at).first(), RUN._x2(cfg)
        if x.get("tp_mode") == "fixed_stages":
            done = st.stage_done if st else 0
            return float(p.avg_price) * (1 + x["tp_stages"][done]["pct"] / 100) if done < len(x["tp_stages"]) else None
        return RUN.take_profit(cfg, float(p.avg_price), st.ref_price if st else None, st.entry_atr if st else None) if RUN.resting(a, cfg) else None
    except Exception:
        return None


def _position(p, fx, a=None):
    line, peak, avg = EX.trail_line(p), EX.peak_of(p), EX.d4(p.avg_price)
    act = EX.d4(p.trailing_activate_pct)
    z = EX.position_dict(p, fx=fx)
    if z["take_profit_price"] is None and a is not None and RUN.is_nocode(a) and (tp := _goal_price(a, p)) is not None:
        z["take_profit_price"] = s4(EX.d4(tp))
    return {**z, "entry_price": s4(avg), "peak_price": s4(peak) if p.trailing_stop_pct is not None else None,
            "trailing_stop_pct": s4(p.trailing_stop_pct), "trailing_activate_pct": s4(act), "trailing_stop_price": s4(line),      # 추적이 켜진 뒤에만 값이 있음
            "trailing_activate_price": s4(avg * (1 + (act or 0) / 100)) if avg and p.trailing_stop_pct is not None else None}


@bp.route("/overview")
def overview():
    A = EX.M("ArenaAgent")
    rule = {}
    for a in A.query.filter(A.agent_type == EX.LAB, A.rule_book.in_(LR.BOOKS), A.cloned_from_agent_id.is_(None)).order_by(A.id):
        rule.setdefault(a.rule_book, a)
    clones = {}
    for (i,) in A.query.filter(A.cloned_from_agent_id.isnot(None), A.status != DELETED).with_entities(A.cloned_from_agent_id):
        clones[i] = clones.get(i, 0) + 1
    return API._resp({"runner_enabled": RUN.enabled(), "rule_bots": [_rule_bot(b, rule.get(b)) for b in LR.BOOKS],
                      "nocode_bots": [_nocode_bot(a, clones) for a in RUN.nocode_query().all()]})


@bp.route("/agents/<int:agent_id>")
def detail(agent_id):
    a, P, O, J = _agent(agent_id), EX.M("ArenaPosition"), EX.M("ArenaOrder"), EX.M("ArenaJournal")
    fx, w = EX._fx_valuation(a.id), EX.M("ArenaWallet").query.get(a.id)
    gone = LR.delisted(a.rule_book) if a.rule_book in LR.BOOKS else ()
    out = {"agent": _nocode_bot(a) if RUN.is_nocode(a) else _rule_bot(a.rule_book, a), "runner_enabled": RUN.enabled(), "wallet": EX.wallet_dict(w),
           "stats": API._stats(a, w, EX._now()), "positions": [{**_position(p, fx, a), "delisted": p.ticker in gone} for p in P.query.filter_by(agent_id=a.id).order_by(P.ticker)],
           "orders": [API._public_order(o) for o in O.query.filter_by(agent_id=a.id).order_by(O.id.desc()).limit(50)],
           "journals": [EX.journal_dict(j) for j in J.query.filter_by(agent_id=a.id).order_by(J.id.desc()).limit(50)]}
    out.update(market_value_krw=sum(p["market_value_krw"] or 0 for p in out["positions"]), realized_pnl_krw=API.realized_krw(a))
    if RUN.is_nocode(a):
        out["watch"] = RUN.snapshot(a.id)
    return API._resp(out)


# ── 바꾸기 (커스텀 봇만) ────────────────────────────────────────────────
def _body(allowed, need_json=True):
    j = API.request.get_json(silent=True)
    if j is None and not need_json and not API.request.get_data():
        j = {}
    if not isinstance(j, dict):
        raise ArenaError(400, "bad_json", "JSON 객체 본문이 필요합니다")
    extra = sorted(k for k in j if k not in allowed)
    if extra:
        raise ArenaError(400, "unknown_field", f"알 수 없는 값이 있습니다: {', '.join(extra)[:80]}")
    if "is_enabled" in j and not isinstance(j["is_enabled"], bool):
        raise ArenaError(400, "bad_is_enabled", "is_enabled 는 true 또는 false 여야 합니다")
    return j


def _name(v):
    if not isinstance(v, str) or not 1 <= len(v.strip()) <= 32:
        raise ArenaError(400, "bad_nickname", "이름은 1~32자여야 합니다")
    return v.strip()


def _config(z, need_exit=True):
    """받은 설정 → 정규화 + 서버가 적는 소유자 번호(v2 만). 화면이 보낸 번호는 쓰지 않음. ArenaAgent.owner_user_id 는 비워 둠(신청 한도에 세지 않게)"""
    if isinstance(z, dict) and z.get("version") == 2:
        z = {k: v for k, v in z.items() if k != "owner_user_id"}
    cfg, u = LC.normalize_config(z, need_exit), API._user()
    if cfg["version"] == 2 and u is not None:
        cfg["owner_user_id"] = int(u.id)
    return cfg


def _create(name, cfg, **kw):
    a = EX.create_lab_agent(f"lab-nc-{secrets.token_hex(5)}", name, strategy_config=cfg, **kw)
    return API._resp({"agent": _nocode_bot(a)}, 201)


def _preview_row(r, i, cfg, held, now):
    """미리보기 한 줄. 배지 = 핀 · 실적 D-N · 악재 공시 · 밤샘 보유 · 추세. score = 고른 정렬 기준의 값(거래대금순이면 종합 점수)"""
    t, kr, g = r["ticker"], cfg["market"] == "KR", cfg["v2"]["guardrails"]
    f = {**RUN.facts(cfg, t, now), "earn": r["earn"]}
    d, B = BR.earnings_blackout([f["earn"]], f["day"], max(7, g["earnings_block_before_d"]), max(1, g["earnings_block_after_d"])), []
    if r["pin"]:
        B.append(["pin", "핀"])
    if d:
        B.append(["earn", f"실적 {d}"])
    elif g["earnings_block"] and not f["earn"] and cfg["pool"] != "KR_ETF":
        B.append(["na", "실적일 모름"])
    if f["news"]:
        B.append(["news", f["news"]])
    if t in held:
        B.append(["held", "밤샘 보유"])
    B += [["tech", n] for k, n in (("stage2", "Stage 2"), ("aligned", "정배열"), ("squeeze", "스퀴즈")) if r.get(k)]
    by, cap = cfg["v2"]["universe"]["sort_by"], r.get("upper") or (None, None)
    by = "total_score" if by == "turnover" else by
    return {"rank": i, "ticker": t, "name": (r["name"] or t) if kr else format_display_name(t, r["name"]), "market": cfg["pool"], "price": r["price"], "change_pct": r["change"],
            "daily_price": r["daily"], "badges": [{"kind": k, "label": v} for k, v in B], "blocked": RUN.blocked(cfg, f) or RUN._near_upper(g, cfg["market"], r["price"], *cap, now),
            "sector_name": r.get("sector"), "liq_grade": RUN._grade(cfg["pool"], r), "score": r.get(by), "score_by": by}


def sectors():
    """표에 있는 섹터 이름 → {시장: [이름]}. 제외 섹터 고르기 · AI 채우기가 씀"""
    S = RUN.D.get("Snapshot")
    rows = S.query.filter(S.sector_name.isnot(None)).with_entities(S.market, S.sector_name).distinct().all() if S is not None else ()
    return {m: sorted(n for k, n in rows if k == m and n) for m in ("US", "KR")}


@bp.route("/meta")
def meta():
    """만들기 화면이 고를 수 있는 값"""
    return API._resp({"sectors": sectors(), "sort_by": list(LC.SORTS), "disc_block_cats": list(LC.DISC_CATS)})


@bp.route("/preview", methods=["POST"])
def preview():
    """설정대로 지금 감시할 종목. 저장하지 않고, 서버 DB 만 읽음(외부 호출 없음). 매도 조건을 아직 안 적었어도 보여 줌"""
    j = _body(("strategy_config", "agent_id"))
    cfg, now = _config(j.get("strategy_config"), need_exit=False), EX._now()
    cfg = LC.to_v2(cfg)
    a = _agent(j["agent_id"], nocode=True) if isinstance(j.get("agent_id"), int) else None
    P, held = EX.M("ArenaPosition"), set()
    if a is not None:
        for t, m, at in P.query.filter(P.agent_id == a.id, P.qty > 0).with_entities(P.ticker, P.market, P.opened_at):
            if at and RUN.datetime.fromtimestamp(EX._epoch(at), LR._tz(m)).date() < LR._today(m, now):
                held.add(t)
    lim, lists, missing, pre, steps = LC.limits(cfg), [], 0, [], []
    for v in LC.views(cfg):
        rows, n, step = RUN.discover(v, now, count=True)
        steps.append(step)
        lists.append([(v, r) for r in rows])
        missing += n
        pre += filter(None, [RUN.pre_cover(v, now)])
    S = RUN.D.get("Snapshot")
    at = S.query.with_entities(EX._db().func.max(S.price_updated_at)).filter(S.market.in_(cfg["markets"])).scalar() if S is not None else None
    if cfg["universe"]["source"] == LC.MOVERS:
        price_at = max((x["at"] for x in RUN._movers(now)[1].values() if x["at"]), default=None)
    elif cfg["universe"]["source"] == LC.SURGE:                         # 한국은 15:30 마감 값
        day = RUN._movers(now, "KR")[0]
        price_at = day and RUN._window("KR", date.fromisoformat(day))[1]
    elif cfg["universe"]["source"] == LC.EVENING:
        day = RUN.NM.latest(now)[0]
        price_at = day and RUN.NM._at(date.fromisoformat(day), RUN.MH.US_NIGHT_OPEN)
    else:
        price_at = EX._epoch(at)
    even, seen = LC.breakeven(cfg), RUN.deal(lists, lim["watch"])
    late = [x for v, r in seen for x in [RUN.late_cover(v, r["ticker"], now)] if x != "off"]
    funnel = {**{k: sum(s[k] for s in steps) for k in steps[0]}, "watch": len(seen), "flow": len(LE.flow_tests(cfg["universe"])), "late": {"ok": late.count(True), "unknown": late.count(None), "total": len(late)} if late else None}
    return API._resp({"rows": [_preview_row(r, i, v, held, now) for i, (v, r) in enumerate(seen, 1)], "funnel": funnel, "matched": sum(map(len, lists)), "missing": missing,
                      "limits": lim, "breakeven": even is not None and {"win_rate_pct": even, "warn": even >= 50} or None, "pending": LC.pending(cfg),
                      "price_at": price_at, "prefilter": {"ready": all(x["ready"] for x in pre), "day": min(x["day"] for x in pre), "have": sum(x["have"] for x in pre), "total": sum(x["total"] for x in pre)} if pre else None,
                      "dry_run_count": _dry_count(a) if a is not None else 0})


@bp.route("/ai-draft", methods=["POST"])
def ai_draft():
    """전략 문장 → 폼에 채울 설정. 저장하지 않음. current_config 는 지금 폼의 설정(매도 조건을 아직 안 적었어도 됨)"""
    j = _body(("prompt", "current_config"))
    cur = j.get("current_config")
    return API._resp(AI.draft(j.get("prompt"), LC.normalize_config(cur, need_exit=False) if cur is not None else None, EX._now()))


@bp.route("/agents", methods=["POST"])
def create():
    j = _body(("name", "strategy_config", "is_enabled", "initial_krw"))
    krw = j.get("initial_krw", EX.INITIAL_KRW)
    if isinstance(krw, bool) or not isinstance(krw, int) or not 1_000_000 <= krw <= 10_000_000_000:
        raise ArenaError(400, "bad_initial_krw", "시작금은 100만~100억 원 사이의 정수여야 합니다")
    return _create(_name(j.get("name")), _config(j.get("strategy_config")), initial_krw=krw, is_enabled=j.get("is_enabled", True))


@bp.route("/agents/<int:agent_id>/clone", methods=["POST"])
def clone(agent_id):
    """설정 · 시작금을 베낀 새 봇. 똑같은 매매를 두 번 하지 않게 꺼진 채로 만듦(is_enabled 로 바꿀 수 있음)"""
    a, A = _agent(agent_id, nocode=True), EX.M("ArenaAgent")
    j = _body(("name", "strategy_config", "is_enabled"), need_json=False)
    cfg = _config(j["strategy_config"] if "strategy_config" in j else json.loads(a.strategy_config_json))
    kw = dict(cloned_from_agent_id=a.id, initial_krw=int(EX.M("ArenaWallet").query.get(a.id).initial_krw), is_enabled=j.get("is_enabled", False))
    if "name" in j:
        return _create(_name(j["name"]), cfg, **kw)
    n, base = A.query.filter_by(cloned_from_agent_id=a.id).count(), a.nickname
    for i in range(n + 1, n + 21):                                      # 이름이 겹치면 다음 번호
        tail = f" 변형 {i}"
        try:
            return _create(base[:32 - len(tail)] + tail, cfg, **kw)
        except ArenaError as e:
            if e.code != "agent_exists":
                raise
    raise ArenaError(409, "agent_exists", "쓸 수 있는 이름이 없습니다. 이름을 직접 정해 주세요")


def _has_run(a):
    """이번 회차에 주문이나 보유가 있었는지"""
    O, since = EX.M("ArenaOrder"), API.round_start_of(a)
    q = O.query.filter(O.agent_id == a.id)
    return _count(a) > 0 or (q.filter(O.created_at >= since) if since else q).first() is not None


@bp.route("/agents/<int:agent_id>", methods=["PATCH"])
def patch(agent_id):
    j = _body(("is_enabled", "strategy_config"))
    if not j:
        raise ArenaError(400, "empty", "바꿀 값이 없습니다")
    cfg = _config(j["strategy_config"]) if "strategy_config" in j else None
    reset = False
    with RUN.GUARD:                                                     # 커스텀 봇이 주문을 넣는 도중에는 바꾸지 않음
        a = _agent(agent_id, nocode=True)
        if "is_enabled" in j:
            a.is_enabled = j["is_enabled"]
        old = cfg and _stored(a)
        if cfg is not None and cfg != old:
            try:                                                        # 가상 매수 · 안전장치만 바뀌었으면 회차를 이어 감
                same = LC.core(cfg) == LC.core(old)
            except Exception:
                same = False
            reset = not same and _has_run(a)
            a.strategy_config_json = json.dumps(cfg, ensure_ascii=False)
            RUN.forget(a.id)
        if reset:
            EX.reset_lab_agent(a, reason="설정 변경")                    # 설정과 새 회차가 같이 저장됨
        else:
            EX._db().session.commit()
    return API._resp({"agent": _nocode_bot(_agent(agent_id)), "reset": reset})


@bp.route("/agents/<int:agent_id>/reset", methods=["POST"])
def reset(agent_id):
    with RUN.GUARD:
        a = _agent(agent_id, nocode=True)
        r = EX.reset_lab_agent(a, reason="직접 초기화")
        RUN.forget(agent_id)
    return API._resp({**r, "agent": _nocode_bot(_agent(agent_id))})


@bp.route("/agents/<int:agent_id>", methods=["DELETE"])
def delete(agent_id):
    """커스텀 봇 지우기 = 보관: 계좌 · 주문 · 일지 · 자산 기록은 그대로 두고 status 만 바꿔 목록 · 상세 · 감시 · 자산 기록에서 뺌.
    보유 종목이 있으면 409, 미체결 주문은 취소. 이름은 바로 다시 쓸 수 있게 비움(원래 이름은 display_name)"""
    A, O = EX.M("ArenaAgent"), EX.M("ArenaOrder")
    a = A.query.get(agent_id)
    if a is None or a.status == DELETED:
        raise ArenaError(404, "not_found", "실험실 봇이 없습니다")
    if not RUN.is_nocode(a):
        raise ArenaError(400, "not_custom", "커스텀 봇만 삭제할 수 있습니다")
    held = ArenaError(409, "has_positions", "보유 종목을 먼저 정리(초기화)한 뒤 삭제해 주세요")
    with RUN.GUARD:                                                     # 이 봇의 새 주문이 끼어들지 않게
        if _count(a):
            raise held
        for (i,) in O.query.filter(O.agent_id == agent_id, O.status.in_(EX.OPEN)).with_entities(O.id).all():
            try:
                EX.cancel_order(a, i)
            except ArenaError as e:                                     # 그새 체결됐으면 아래에서 다시 봄
                EX._db().session.rollback()
                if e.code != "not_pending":
                    raise
        with EX.locked(agent_id):
            a = EX._for_update(A.query.filter_by(id=agent_id)).populate_existing().first()
            if a is None or a.status == DELETED:
                raise ArenaError(404, "not_found", "실험실 봇이 없습니다")
            if _count(a):
                raise held
            a.display_name = a.nickname
            a.nickname = f"{a.nickname[:16]} (삭제 {a.id})"
            a.status, a.is_active, a.is_enabled = DELETED, False, False
            EX._db().session.commit()
        RUN.forget(agent_id)
    return API._resp({"deleted": agent_id})
