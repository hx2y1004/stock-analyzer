"""AI 봇 가상 계좌 (Step 3).

- 전략 4개마다 공식 봇 계좌(users.provider='bot', 초기 자본 1억)를 하나씩 둔다.
- 신호와 계좌를 맞춘다(sync): 신호가 체결(ACTIVE)되면 그 체결가로 매수, 청산되면 청산가로 매도.
  매매는 사용자 모의투자와 같은 공용 함수(paper_buy / paper_sell)로 하고 수수료만 0.15%.
- 매수 수량 = 봇 총자산 × 종목당 최대 비중 ÷ 체결가 (현금이 모자라면 현금 한도까지, 1주 미만이면 건너뜀)
- 포트폴리오 리스크 가드(bot_risk.portfolio_check, Phase 1): 최대 보유 종목 수 → 섹터 비중 30% → 방어·위험 국면 현금 버퍼.
  위반하면 bot_positions 에 SKIPPED + '[리스크] …' 사유 (신호 자체의 성과 추적은 그대로).
- 하루 손실 한도 = 직전 거래일 스냅샷 대비 현재 총자산 변화 (실제 계좌 기준)

app.py 와 순환 import 를 피하려고 필요한 것은 init(deps) 로 받는다.
"""
from __future__ import annotations

import json
import math
import threading
from datetime import datetime, timedelta

import bots.bot_risk as bot_risk

D = {}
_SYNC_LOCK = threading.Lock()
INITIAL = 100_000_000
FINAL = ("TARGET_HIT", "STOP_LOSS", "TRAILING_STOP", "TIME_STOP", "TREND_EXIT", "AI_RISK_EXIT", "MA20_EXIT", "LOW20_EXIT",
         "EOD_CLOSE", "RS_EXIT", "REGIME_EXIT")     # EOD_CLOSE: 장중 단타 마감 청산 · RS_EXIT / REGIME_EXIT: v2 회전형


def init(deps):
    D.update(deps)


def log(msg):
    try:
        D["app"].logger.info(f"[BOTACC] {msg}")
    except Exception:
        print(f"[BOTACC] {msg}", flush=True)


def _kst_today():
    from zoneinfo import ZoneInfo
    return datetime.now(ZoneInfo("Asia/Seoul")).date()


# ── 계좌 ───────────────────────────────────────────────────────────────────────
def ensure_accounts():
    """전략마다 봇 계좌가 없으면 만든다. 닉네임이 사용자와 겹치면 뒤에 번호를 붙인다."""
    U, S, db = D["User"], D["BotStrategy"], D["db"]
    for st in S.query.order_by(S.id).all():
        u = U.query.filter_by(provider="bot", provider_id=st.key).first()
        if not u:
            base = f"{st.name} 봇"
            nick, n = base, 2
            while U.query.filter_by(nickname=nick).first():
                nick, n = f"{base}{n}", n + 1
            u = U(provider="bot", provider_id=st.key, name=f"{st.emoji or ''} {st.name}".strip(), email=None,
                  nickname=nick[:30], is_public=True, cash_balance=INITIAL, initial_capital=INITIAL)
            db.session.add(u)
            db.session.flush()
            log(f"봇 계좌 생성: {st.key} → user {u.id}")
        if st.user_id != u.id:
            st.user_id = u.id
    db.session.commit()


def bot_users():
    """{strategy_key: User}"""
    U = D["User"]
    return {u.provider_id: u for u in U.query.filter_by(provider="bot").all()}


def is_bot(user):
    return getattr(user, "provider", None) == "bot"


def _fx():
    try:
        return float(D["fx"]() or 1350.0)
    except Exception:
        return 1350.0


def holding_values(user, prices=None, fx=None):
    """[(ticker, 평가액 원화)] — prices 에 없으면 현재가 조회(캐시) · 그것도 없으면 매입가."""
    H = D["PaperHolding"]
    fx = fx or _fx()
    out = []
    for h in H.query.filter_by(user_id=user.id).all():
        p = (prices or {}).get(h.ticker)
        if p is None:
            p = D["price"](h.ticker) or h.purchase_price
        v = p * h.quantity
        out.append((h.ticker, v if (h.currency or "USD") == "KRW" else v * fx))
    return out


def equity(user, prices=None, fx=None, values=None):
    """(총자산, 현금, 평가금액) 원화. prices 가 없으면 현재가 조회(캐시). values(holding_values 결과)를 넘기면 다시 계산하지 않음."""
    cash = user.cash_balance if user.cash_balance is not None else INITIAL
    pos = sum(v for _, v in (values if values is not None else holding_values(user, prices, fx)))
    return cash + pos, cash, pos


def regime_for(market):
    """매수 직전 국면 단계 (bot_risk.regime_level). market_breadth 추세(DB) + 홈 시황 매크로 국면 캐시만 — 네트워크 없음.
    자료가 없거나 실패하면 normal (안전 통과)."""
    state = mreg = None
    try:
        if D.get("breadth"):
            state = (D["breadth"](market) or {}).get("state")
    except Exception:
        D["db"].session.rollback()
    try:
        if D.get("macro_cached"):
            mreg = D["macro_cached"](market)
    except Exception:
        mreg = None
    lv, why = bot_risk.regime_level(state, mreg)
    bull = False
    try:                                          # 강세장 완화 (지수 20일선 위 · 5거래일 상승 · VIX < 28) — 캐시만
        if D.get("bull") and lv == "defensive":
            bull = bool((D["bull"](market) or {}).get("on"))
    except Exception:
        bull = False
    return lv, (why + " · 강세장 완화(버퍼 -10%p)") if bull else why, bull


def snapshot_all(prices=None):
    """봇 계좌 오늘(KST) 스냅샷 저장 (같은 날 여러 번이면 덮어씀)."""
    fx = _fx()
    for key, u in bot_users().items():
        tot, cash, pos = equity(u, prices, fx)
        D["save_snapshot"](u.id, round(tot), round(cash), round(pos))


# ── 계좌 MDD 킬 스위치 (ai_cache 잠금 — 만료 없음, 재시작에도 유지) ─────────────────────
KILL_PREFIX = "bot_killswitch:"


def peak_equity(user):
    """역대 최고 총자산: 저장된 AssetSnapshot 최고치 · 시작 자본 중 큰 값."""
    A = D["AssetSnapshot"]
    hi = D["db"].session.query(D["db"].func.max(A.total_assets_krw)).filter(A.user_id == user.id).scalar()
    base = user.initial_capital or INITIAL
    return max(float(hi or 0), float(base))


def killswitch_state(strategy_key):
    """잠금 dict(triggered_at · dd_pct · peak_equity · cur_equity · threshold) | None."""
    try:
        hit = D["ai_cache"].get(KILL_PREFIX + strategy_key, use_mem=False) if D.get("ai_cache") else None
    except Exception:
        D["db"].session.rollback()
        hit = None
    return hit[0] if hit and hit[0] else None


def killswitch_reset(strategy_key):
    """수동 재가동: 잠금 행 삭제. → 지우기 전 상태 | None"""
    prev = killswitch_state(strategy_key)
    A = D.get("AiCache")
    if A is not None:
        A.query.filter_by(cache_key=KILL_PREFIX + strategy_key).delete(synchronize_session=False)
        D["db"].session.commit()
    try:
        D["ai_cache"].invalidate(KILL_PREFIX + strategy_key)
    except Exception:
        pass
    if prev:
        log(f"킬 스위치 수동 재가동: {strategy_key} (발동 {prev.get('dd_pct')}%)")
    return prev


def check_killswitch(strategy_key, user, params, prices=None, fx=None, values=None, name=None):
    """매수 직전 확인 → (차단 여부, 사유, 낙폭 %). 잠금이 있으면 바로 차단. 없으면 낙폭을 계산해 임계치 이하면 잠금 저장 +
    최초 1회 알림. KILL_KEYS 밖 봇은 (False, None, 0.0). PR 1: 낙폭 -10% 이하(잠금 전)는 _sync 가 WARN 0.5x 로 매수 수량 축소."""
    if strategy_key not in bot_risk.KILL_KEYS:
        return False, None, 0.0
    st = killswitch_state(strategy_key)
    if st:
        return True, f"[리스크] MDD 킬 스위치 정지 중 ({st.get('dd_pct')}%)", _num(st.get("dd_pct"))
    thr = bot_risk.kill_threshold(params)
    tot, _, _ = equity(user, prices, fx, values=values)
    peak = max(peak_equity(user), tot)
    dd = bot_risk.drawdown_pct(tot, peak)
    if not bot_risk.kill_triggered(strategy_key, dd, thr):
        return False, None, _num(dd)
    state = {"triggered_at": datetime.utcnow().isoformat() + "Z", "dd_pct": dd, "peak_equity": round(peak),
             "cur_equity": round(tot), "threshold": thr}
    D["ai_cache"].put(KILL_PREFIX + strategy_key, None, "bot_killswitch", state, None, None, use_mem=False)
    log(f"🚨 킬 스위치 발동: {strategy_key} 고점 {peak:,.0f} → {tot:,.0f} ({dd}%, 임계 {thr}%)")
    if D.get("alert_owner"):
        try:
            D["alert_owner"](f"🚨 [{name or strategy_key}] 고점 대비 {dd:.1f}% 도달 — 신규 매수 자동 정지",
                             f"임계 {thr:.1f}% · 고점 {peak:,.0f}원 → 현재 {tot:,.0f}원. 기존 보유 종목 손절·익절은 그대로 진행돼요. "
                             f"/ai-bots 에서 수동 재가동할 수 있어요.", f"bot-kill-{strategy_key}")
        except Exception as e:
            log(f"킬 스위치 알림 실패 {strategy_key}: {e}")
    return True, f"[리스크] MDD 킬 스위치 정지 중 ({dd}%)", _num(dd)


def _num(v):
    try:
        return float(v) if v is not None else 0.0
    except (TypeError, ValueError):
        return 0.0


def killswitch_stage(strategy_key, user=None, total=None):
    """무상태 단계 판정 → {"stage": NORMAL|WARN|STOPPED, "drawdown_pct"} | None(대상 아님).
    잠금이 있으면 STOPPED(잠금 때 낙폭). 없으면 total(없으면 현재 평가) ÷ 역대 최고 총자산으로 낙폭 → -10% 이하 WARN."""
    if strategy_key not in bot_risk.KILL_KEYS:
        return None
    st = killswitch_state(strategy_key)
    if st:
        return {"stage": "STOPPED", "drawdown_pct": _num(st.get("dd_pct"))}
    dd = 0.0
    if user is not None:
        try:
            tot = float(total) if total is not None else equity(user)[0]
            dd = _num(bot_risk.drawdown_pct(tot, max(peak_equity(user), tot)))
        except Exception:
            dd = 0.0
    return {"stage": bot_risk.kill_stage(dd, False), "drawdown_pct": dd}


def day_change_pct(strategy_key, prices=None):
    """하루 손실 한도 판정: 직전 날짜 스냅샷 대비 현재 총자산 변화(%). 계좌가 없으면 None."""
    u = bot_users().get(strategy_key)
    if not u:
        return None
    A = D["AssetSnapshot"]
    prev = (A.query.filter(A.user_id == u.id, A.date < _kst_today())
            .order_by(A.date.desc()).first())
    base = prev.total_assets_krw if prev else (u.initial_capital or INITIAL)
    tot, _, _ = equity(u, prices)
    return round((tot / base - 1) * 100, 2) if base else None


# ── 신호 ↔ 계좌 동기화 ─────────────────────────────────────────────────────────
def sync(prices=None):
    """체결됐는데 아직 안 산 신호는 매수, 청산됐는데 아직 보유 중이면 매도. 여러 번 불러도 안전.
    → {"bought": n, "sold": n, "skipped": n}"""
    with _SYNC_LOCK:
        return _sync(prices)


def _sync(prices):
    Sig, P, db = D["AiSignal"], D["BotPosition"], D["db"]
    users = bot_users()
    if not users:
        return {"bought": 0, "sold": 0, "skipped": 0}
    strategies = {s.key: s for s in D["BotStrategy"].query.all()}
    fx = _fx()
    out = {"bought": 0, "sold": 0, "skipped": 0}
    linked = {p.signal_id for p in P.query.with_entities(P.signal_id).all()}
    regimes = {}                                         # 시장별 국면 (이번 sync 에서 1번만)
    kills = {}                                           # 전략별 킬 스위치 판정 (이번 sync 에서 1번만)

    # 1) 매수: 체결가가 있는(=체결된) 신호 중 아직 계좌에 반영 안 된 것. 체결 순서대로
    todo = (Sig.query.filter(Sig.fill_price.isnot(None), Sig.status.in_(["ACTIVE"] + list(FINAL)))
            .order_by(Sig.filled_date, Sig.id).all())
    for sig in todo:
        if sig.id in linked:
            continue
        u, st = users.get(sig.strategy_key), strategies.get(sig.strategy_key)
        if not u or not st:
            continue
        params = json.loads(st.params_json)
        risk = params.get("risk", {})
        fee = params.get("fee_pct", 0.15) / 100
        open_n = open_count(u, sig)
        reason, qty = None, 0
        mp = bot_risk.max_positions(sig.strategy_key, risk)
        if sig.strategy_key not in kills:                # 계좌 MDD 킬 스위치 — 신규 매수만 차단 (아래 매도는 그대로)
            kills[sig.strategy_key] = check_killswitch(sig.strategy_key, u, params, prices, fx, name=st.name)
        blocked, kill_why, kill_dd = kills[sig.strategy_key]
        if blocked:
            reason = kill_why
        elif open_n >= mp:
            reason = f"[리스크] 최대 보유 {mp}종목 도달"
        else:
            vals = holding_values(u, prices, fx)
            tot, cash, _ = equity(u, prices, fx, values=vals)
            px_krw = sig.fill_price * (1 if sig.market == "KR" else fx)
            # Phase 3: 공격형 ⚡ 장중 진입은 일반 1종목 비중의 50% · 눌림 재돌파 / 당일 +8% 초과는 35% (evidence_json size_mult 우선)
            fee = buy_fee_rate(sig, params)              # 매수 수수료 (단타 · 버전 229↑ 신호는 신호별)
            qty = math.floor(tot * buy_weight(sig, risk) / px_krw)
            if bot_risk.kill_stage(kill_dd, False) == "WARN":    # PR 1: 낙폭 -10% 이하 → 신규 매수 수량 0.5x
                qty = math.floor(qty * WARN_MULT)
            qty = min(qty, math.floor(cash / (px_krw * (1 + fee))))
            if qty < 1:
                reason = "현금 또는 종목당 비중 한도로 1주도 살 수 없음"
            else:
                mk = sig.market or ("KR" if sig.ticker.upper().endswith((".KS", ".KQ")) else "US")
                if mk not in regimes:
                    regimes[mk] = regime_for(mk)
                level, why, bull = regimes[mk]
                ok, reason, _info = bot_risk.portfolio_check(
                    sig.strategy_key, params, open_count=open_n, total=tot, cash=cash, new_amount=qty * px_krw,
                    ticker=sig.ticker, holdings=vals, level=level, fee=fee, bull=bull)
                if not ok and level != "normal" and "현금 버퍼" in (reason or ""):
                    reason = f"{reason} ({why})"[:200]
                if not ok:
                    log(f"리스크 가드 매수 보류 신호 #{sig.id} {sig.strategy_key} {sig.ticker}: {reason}")
        if reason:
            db.session.add(P(signal_id=sig.id, strategy_key=sig.strategy_key, user_id=u.id, ticker=sig.ticker,
                             name=sig.name, currency="KRW" if sig.market == "KR" else "USD",
                             quantity=0, status="SKIPPED", skip_reason=reason))
            db.session.commit()
            out["skipped"] += 1
            continue
        tx, err = D["paper_buy"](u, sig.ticker, sig.name or sig.ticker, qty, float(sig.fill_price), fee_rate=fee,
                                 note=f"[BOT] 신호 #{sig.id} 매수 · {(sig.reason or '')[:200]}", fx=fx, commit=False)
        if err:
            db.session.rollback()
            db.session.add(P(signal_id=sig.id, strategy_key=sig.strategy_key, user_id=u.id, ticker=sig.ticker,
                             name=sig.name, quantity=0, status="SKIPPED", skip_reason=err[:200]))
            db.session.commit()
            out["skipped"] += 1
            continue
        db.session.add(P(signal_id=sig.id, strategy_key=sig.strategy_key, user_id=u.id, ticker=sig.ticker,
                         name=sig.name, currency=tx.currency, quantity=qty, entry_price=sig.fill_price,
                         entry_fx=(fx if tx.currency == "USD" else 1.0), status="OPEN"))
        db.session.commit()
        out["bought"] += 1

    # 2) 매도: 신호가 끝났는데 계좌에 보유 중
    for pos in P.query.filter_by(status="OPEN").all():
        sig = Sig.query.get(pos.signal_id)
        if not sig or sig.status not in FINAL or not sig.exit_price:
            continue
        u = users.get(pos.strategy_key)
        st = strategies.get(pos.strategy_key)
        sp = json.loads(st.params_json) if st else {"fee_pct": 0.15}
        fee = sell_fee_rate(sig, sp)                     # 매도 수수료
        buy_fee = buy_fee_rate(sig, sp)                  # 원가는 매수 수수료 (position_cost_krw 와 같은 식)
        tx, err = D["paper_sell"](u, pos.ticker, pos.quantity, float(sig.exit_price), fee_rate=fee,
                                  note=f"[BOT] 신호 #{sig.id} {sig.status}", fx=fx, commit=False)
        if err:
            db.session.rollback()
            log(f"매도 실패 pos={pos.id}: {err}")
            continue
        exit_fx = fx if pos.currency == "USD" else 1.0
        cost = pos.entry_price * pos.quantity * (pos.entry_fx or 1) * (1 + buy_fee)
        proceeds = sig.exit_price * pos.quantity * exit_fx * (1 - fee)
        # sa-v196 초단기 절반 리밸런싱 · sa-v210 B3 비중 조절 부분 매도로 먼저 판 몫도 포지션 실현손익에 합산
        if _rebal(sig, "cost_krw") or _rebal(sig, "proceeds_krw"):
            cost, proceeds = cost + _rebal(sig, "cost_krw"), proceeds + _rebal(sig, "proceeds_krw")
        pos.exit_price, pos.exit_fx, pos.status, pos.closed_at = sig.exit_price, exit_fx, "CLOSED", datetime.utcnow()
        pos.realized_pnl_krw = round(proceeds - cost)
        pos.pnl_pct = round((proceeds / cost - 1) * 100, 2) if cost else None
        db.session.commit()
        out["sold"] += 1
    if any(out.values()):
        log(f"sync {out}")
    return out


def _rebal(sig, k):
    """신호 evidence rebalance(초단기 모멘텀 1회 절반 매도 · B3 비중 조절 부분 매도)의 원화 값 — 없으면 0."""
    try:
        return float(((json.loads(sig.evidence_json) if sig.evidence_json else {}).get("rebalance") or {}).get(k) or 0)
    except (TypeError, ValueError, AttributeError):
        return 0.0


def open_count(u, sig):
    """최대 보유 판정용 열린 포지션 수. 초단기 모멘텀은 시장별 슬롯(한국 4 · 미국 4)이라 같은 시장(통화) 포지션만 센다."""
    P = D["BotPosition"]
    q = P.query.filter_by(user_id=u.id, status="OPEN")
    import bots.bot_scalp as bot_scalp
    if bot_scalp.is_scalp(sig):
        mk = sig.market or ("KR" if sig.ticker.upper().endswith((".KS", ".KQ")) else "US")
        q = q.filter(P.currency == ("KRW" if mk == "KR" else "USD"))
    return q.count()


CATALYST_KEYS = ("aggressive_momentum",)          # 촉매 차등 비중 대상 (기준선 정량은 항상 1.0x)


def catalyst_mult(sig):
    """공격형 모멘텀 (AI) 장 마감 신호의 evidence size_mult 를 [0.75, 1.25] 로 클램프. 그 외 · 값 없음 · 장중 진입은 1.0."""
    if getattr(sig, "strategy_key", None) not in CATALYST_KEYS:
        return 1.0
    try:
        ev = json.loads(sig.evidence_json) if sig.evidence_json else {}
        if ev.get("entry_source") == "intraday_breakout":
            return 1.0
        v = float(ev.get("size_mult"))
    except (TypeError, ValueError, AttributeError):
        return 1.0
    if v != v:
        return 1.0
    return max(0.75, min(1.25, v))


TARGET_DAILY_VOL = 0.0025          # PR 1 변동성 비중: 목표 일간 변동 기여 0.25%
VOL_FLOOR = 0.005                  # vol_20d 하한 (너무 작은 변동성으로 비중이 커지지 않게)
VOL_W_MIN, VOL_W_MAX = 0.05, 0.12  # 변동성 기본 비중 범위 · 배수 적용 뒤 최종 상한 0.12
WARN_MULT = 0.5                    # 킬 스위치 WARN(낙폭 -10% 이하) 신규 매수 배수


def vol_weight(sig):
    """evidence vol_20d → clamp(0.0025 / max(vol, 0.005), 0.05, 0.12) | None (값 없음)."""
    try:
        v = (json.loads(sig.evidence_json) if sig.evidence_json else {}).get("vol_20d")
        v = float(v) if v is not None else None
    except (ValueError, TypeError, AttributeError):
        return None
    if v is None or not (v > 0):
        return None
    return min(VOL_W_MAX, max(VOL_W_MIN, TARGET_DAILY_VOL / max(v, VOL_FLOOR)))


def buy_weight(sig, risk):
    """1종목 매수 비중 (총자산 대비). 단타 = max_weight × 단타 배수 · v2 코어-위성 = evidence weight ·
    그 밖 = 기본 비중 × 장중 배수(Phase 3, 0.35~0.5) × 촉매 차등(공격형 모멘텀 (AI) 0.75~1.25, 기준선 정량 1.0).
    PR 1: evidence vol_20d 가 있으면 기본 비중 = 변동성 비중(5~12%) · 배수 적용 뒤 최종 상한 12%, 없으면 예전 max_weight 그대로."""
    import bots.bot_intraday as bot_intraday
    import bots.bot_scalp as bot_scalp
    mw = (risk or {}).get("max_weight", 0.1)
    if bot_scalp.is_scalp(sig):
        return mw * bot_scalp.size_mult(sig)
    w = signal_weight(sig)                               # v2 코어-위성: 코어 ETF 25% · 위성 12.5% (evidence weight 우선)
    if w is not None:
        return w
    vw = vol_weight(sig)
    if vw is not None:
        return min(VOL_W_MAX, vw * bot_intraday.size_mult(sig) * catalyst_mult(sig))
    return mw * bot_intraday.size_mult(sig) * catalyst_mult(sig)


def signal_weight(sig):
    """신호 evidence_json 의 weight (0 < w ≤ 1) | None — v2 코어-위성처럼 신호마다 비중이 다를 때만 넣는다."""
    try:
        w = (json.loads(sig.evidence_json) if sig.evidence_json else {}).get("weight")
        w = float(w) if w is not None else None
        return w if (w is not None and 0 < w <= 1) else None
    except (ValueError, TypeError, AttributeError):
        return None


def _base_fee_rate(sig, params):
    fee = (params or {}).get("fee_pct", 0.15) / 100
    try:
        import bots.bot_scalp as bot_scalp
        if sig is not None and bot_scalp.is_scalp(sig):
            fee = bot_scalp.fee_rate(sig, fee)
    except Exception:
        pass
    return fee


def _split_fee(sig, params, i):
    fee = _base_fee_rate(sig, params)
    if sig is None:
        return fee
    try:
        import bots.bot_engine as bot_engine
        return bot_engine.signal_fees(sig, fee * 100)[i] / 100     # 버전 229↑ 신호만 매수 · 매도 따로
    except Exception:
        return fee


def buy_fee_rate(sig, params):
    """매수 수수료율 (소수). 버전 229↑ 신호는 evidence buy_fee_pct, 아니면 전략 fee_pct (단타는 신호별 fee_pct)."""
    return _split_fee(sig, params, 0)


def sell_fee_rate(sig, params):
    """매도 수수료율 (소수). 버전 229↑ 신호는 evidence sell_fee_pct, 아니면 매수와 같은 예전 값."""
    return _split_fee(sig, params, 1)


def position_cost_krw(pos, sig=None, params=None):
    """보유 포지션 매입원가(원화, 매수 수수료 포함) = 체결가 × 수량 × 매수 환율 × (1 + 수수료율).
    청산 때 realized_pnl_krw 의 cost 와 같은 식이라 평가손익 → 실현손익이 같은 기준으로 이어진다."""
    if not pos.entry_price or not pos.quantity:
        return 0.0
    return pos.entry_price * pos.quantity * (pos.entry_fx or 1) * (1 + buy_fee_rate(sig, params))


# ── 성적 ───────────────────────────────────────────────────────────────────────
def stats(strategy_key):
    """승률·평균 손익비(평균 수익 ÷ 평균 손실)·MDD·거래 수."""
    P, A = D["BotPosition"], D["AssetSnapshot"]
    closed = P.query.filter_by(strategy_key=strategy_key, status="CLOSED").all()
    wins = [p.pnl_pct for p in closed if (p.pnl_pct or 0) > 0]
    losses = [p.pnl_pct for p in closed if (p.pnl_pct or 0) <= 0]
    u = bot_users().get(strategy_key)
    mdd = None
    if u:
        series = [s.total_assets_krw for s in A.query.filter_by(user_id=u.id).order_by(A.date).all()]
        series = [u.initial_capital or INITIAL] + series
        peak, worst = series[0], 0.0
        for v in series:
            peak = max(peak, v)
            if peak:
                worst = min(worst, (v / peak - 1) * 100)
        mdd = round(worst, 2)
    avg_w = sum(wins) / len(wins) if wins else None
    avg_l = sum(losses) / len(losses) if losses else None
    open_rows = P.query.filter_by(strategy_key=strategy_key, status="OPEN").all()
    # sa-v197: 아직 OPEN 인 포지션의 부분 매도(초단기 1회 절반 리밸런싱) 실현손익. CLOSED 는 청산 때 이미 포함 → OPEN 만 더함
    partial = 0.0
    sig_ids = [p.signal_id for p in open_rows if p.signal_id is not None]
    if sig_ids:
        Sig = D["AiSignal"]
        for sig in Sig.query.filter(Sig.id.in_(sig_ids)).all():
            partial += _rebal(sig, "realized_pnl_krw")
    return {
        "trades": len(closed),
        "open": len(open_rows),
        "skipped": P.query.filter_by(strategy_key=strategy_key, status="SKIPPED").count(),
        "win_rate": round(len(wins) / len(closed) * 100, 1) if closed else None,
        "avg_win_pct": round(avg_w, 2) if avg_w is not None else None,
        "avg_loss_pct": round(avg_l, 2) if avg_l is not None else None,
        "payoff": round(avg_w / abs(avg_l), 2) if (avg_w is not None and avg_l) else None,
        "realized_pnl_krw": round(sum(p.realized_pnl_krw or 0 for p in closed) + partial),
        "mdd_pct": mdd,
    }
