"""AI 봇 Phase 4 — AI ROI 실증 스냅샷 · 주간 손절 오답노트 (AI 호출 0회, 새 스레드 없음).

일별 AI ROI 실증 (ai_cache 'bot_roi_snapshot')
  · 시장별 장 마감 배치 직후(bot_engine.run_market 끝) on_batch(market, data) — 배치가 이미 메모리에 든 일봉(data)으로
    ① AI 평가(ai_stock_assessments)의 5일 · 20일 사후 수익률, ③ 시가 갭 가드(SKIPPED_GAP) 보류 종목의 5일 사후 수익률을
    표본(ai_cache 'bot_roi_samples')에 채우고, 그 표본과 DB 의 청산 신호로 스냅샷을 다시 계산해 저장한다 (외부 호출 0).
  · ① AI 승인(verdict pass · 치명적 악재 없음) vs 기각(reject 또는 치명적 악재): 평균 5일 · 20일 수익률, 5일 승률, 표본 수, 격차(%p)
  · ② 매크로 국면(Risk-On · 중립 · Risk-Off)별 AI 봇(공격형 모멘텀 (AI)) vs 기준선 정량(대조군) 청산 수익률 평균과 초과 수익률(%p).
    국면은 그 신호를 만든 배치 실행 기록(ai_cache bot_run:{시장}:{날짜}의 macro.regime), 장중 돌파는 신호 evidence 의 macro.
  · ③ SKIPPED_GAP 보류 종목: 보류 시점 가격(갭 시가 · 장중 현재가) 대비 5거래일 뒤 수익률 — 5거래일이 안 지났거나 배치 일봉에
    없으면 스크리너 스냅샷 최근 종가로 대신(표시). 손실 회피 = 그 뒤 수익률 < 0.
  · 표본이 기준보다 적으면 수치 대신 '표본 수집 중 (N건)'.
  · /api/ai-bots/overview 는 저장된 스냅샷을 그대로 돌려주고, 비어 있으면 1회 즉석 계산(표본 · DB 만) 후 저장.

주간 손절 오답노트 (ai_cache 'bot_weekly_postmortem')
  · 봇 스케줄러 루프(20초마다)의 weekly_tick(): 토요일 09:00 KST 이후 그 주(ISO 주차, 예 2026-W49) 처음 한 번만.
    주차 표시(ai_cache 'bot_pm_done:2026-W49')를 먼저 저장해 중복 실행 · 중복 알림을 막는다.
  · 최근 30일 청산 신호를 (봇 × 진입 태그 × 손익비 구간) 패턴으로 묶어 승률 하위 3개(표본 2건 이상 우선, 모자라면 1건 포함).
  · 생성 직후 소유자(TOSS_OWNER_EMAIL · TOSS_OWNER_USER_IDS)에게 notifier.notify_user 로 1회 (청산 0건이면 보내지 않음).
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

D = {}
KST = ZoneInfo("Asia/Seoul")
# v2 PR 3: AI 봇은 공격형 모멘텀 (AI) 하나 — 기준선 정량과 같은 B4 규칙 (균형형 → 코어-위성은 순수 정량, 은퇴 안정형은 예전 기록용)
AI_KEYS = ("aggressive_momentum", "conservative_value")
CONTROL_KEY = "baseline_quant"
FINAL = ("TARGET_HIT", "STOP_LOSS", "TRAILING_STOP", "TIME_STOP", "TREND_EXIT", "AI_RISK_EXIT", "MA20_EXIT", "LOW20_EXIT",
         "RS_EXIT", "REGIME_EXIT")
MIN_APPROVAL = 5          # ① 승인 · 기각 각각 이 이상이어야 수치 표시
MIN_REGIME = 3            # ② 국면별 AI · 대조군 각각
MIN_GAP = 3               # ③
SAMPLE_DAYS = 120         # 표본 보관
ASSESS_LOOKBACK = 60      # 사후 수익률을 채울 평가 기간
SNAP_KEY, SAMPLE_KEY, PM_KEY = "bot_roi_snapshot", "bot_roi_samples", "bot_weekly_postmortem"
REGIME_LABEL = {"risk_on": "Risk-On", "neutral": "중립", "risk_off": "Risk-Off"}
TAG_LABEL = {"momentum": "모멘텀 돌파", "breakout": "추세 돌파", "rebound": "과매도 반등", "value_rebound": "가치 반등",
             "intraday_breakout": "⚡ 장중 돌파", "leading_pullback": "주도 섹터 눌림목", "donchian_breakout": "55일 신고가 돌파",
             "b4_breakout": "20일 고가 돌파 · RS 15%", "kr_short_rs": "한국 단기RS Top 6 (20/5일)", "rs_leader": "RS 주도주", "rs_satellite": "RS 위성", "core_etf": "코어 ETF"}
BOT_LABEL = {"aggressive_momentum": "공격형 모멘텀 (AI)", "balanced_swing": "코어-위성 안정형", "conservative_value": "안정형 가치",
             "baseline_quant": "기준선 정량", "trend_long": "중장기 주도주", "intraday_scalp": "초단기 모멘텀",
             "regime_longshort": "섹터 롱숏 (AI)"}


def init(deps):
    D.update(deps)


def log(msg):
    try:
        D["app"].logger.info(f"[BOTREPORT] {msg}")
    except Exception:
        print(f"[BOTREPORT] {msg}", flush=True)


def _cache_get(key):
    hit = D["ai_cache"].get(key, use_mem=False)
    return hit[0] if hit else None


def _cache_put(key, payload, ttl_days=180):
    D["ai_cache"].put(key, None, key.split(":")[0][:40], payload, None, int(ttl_days * 86400), use_mem=False)


def _q(model):
    """조회 범위. 기본은 전체. D["scope"](model, query) 를 주면 그 범위만 (테스트에서 시험 행만 집계할 때)."""
    q = model.query
    fn = D.get("scope")
    return fn(model, q) if fn else q


def _mean(xs):
    xs = [x for x in xs if x is not None]
    return round(sum(xs) / len(xs), 2) if xs else None


def _ev(sig):
    try:
        return json.loads(sig.evidence_json) if sig.evidence_json else {}
    except (ValueError, TypeError):
        return {}


def _market(t):
    return "KR" if (t or "").upper().endswith((".KS", ".KQ")) else "US"


# ── 표본: 배치 일봉으로 사후 수익률 (외부 호출 0) ───────────────────────────────────────
def _closes_after(df, d, inclusive=False):
    """d 이후(또는 d 포함) 종가 목록."""
    try:
        idx = df.index.date
        m = (idx >= d) if inclusive else (idx > d)
        return [float(x) for x in df["Close"][m].tolist() if x == x]
    except Exception:
        return []


_PX_RE = re.compile(r"→\s*(?:시가|현재가)\s*([\d,]+(?:\.\d+)?)")


def gap_entry_price(sig):
    """SKIPPED_GAP 신호가 보류된 순간 가격 (evidence gap_open → status_reason '→ 시가 N' → price_at_signal)."""
    ev = _ev(sig)
    if ev.get("gap_open"):
        return float(ev["gap_open"])
    m = _PX_RE.search(sig.status_reason or "")
    if m:
        try:
            return float(m.group(1).replace(",", ""))
        except ValueError:
            pass
    return float(sig.price_at_signal) if sig.price_at_signal else None


def update_samples(market, data, today=None):
    """배치 일봉(data: ticker → df)으로 ① 평가 · ③ 갭 보류 표본의 사후 수익률을 채운다. → 갱신한 표본 수."""
    if not data:
        return 0
    A, S = D["AiStockAssessment"], D["AiSignal"]
    today = today or date.today()
    samples = _cache_get(SAMPLE_KEY) or {"a": {}, "g": {}}
    n = 0
    since = today - timedelta(days=ASSESS_LOOKBACK)
    for a in _q(A).filter(A.as_of >= since).all():
        if _market(a.ticker) != market or a.ticker not in data:
            continue
        key = str(a.id)
        cur = samples["a"].get(key) or {}
        if cur.get("r20") is not None:
            continue                                        # 이미 다 채움
        try:
            base = (json.loads(a.payload_json or "{}").get("facts") or {}).get("종가")
        except (ValueError, TypeError):
            base = None
        if not base:
            continue
        after = _closes_after(data[a.ticker], a.as_of)
        approved = (a.verdict == "pass" and not a.fatal_risk)
        rejected = (a.verdict == "reject" or bool(a.fatal_risk))
        if not (approved or rejected):
            continue
        rec = {"t": a.ticker, "as_of": a.as_of.isoformat(), "grp": "approved" if approved else "rejected",
               "r5": round((after[4] / base - 1) * 100, 2) if len(after) >= 5 else None,
               "r20": round((after[19] / base - 1) * 100, 2) if len(after) >= 20 else None}
        if rec != cur:
            samples["a"][key] = rec
            n += 1
    for s in _q(S).filter(S.status == "SKIPPED_GAP", S.market == market, S.signal_date >= today - timedelta(days=ASSESS_LOOKBACK)).all():
        key = str(s.id)
        if (samples["g"].get(key) or {}).get("r5") is not None or s.ticker not in data:
            continue
        entry = gap_entry_price(s)
        if not entry:
            continue
        intraday = "intraday_breakout" in (s.evidence_json or "")
        # 보류된 날 = 장중 돌파면 신호일, 배치 신호면 신호 다음 거래일(첫 봉). 그날부터 5거래일 뒤 종가
        bars = _closes_after(data[s.ticker], s.signal_date, inclusive=intraday)
        if len(bars) >= 6:
            samples["g"][key] = {"t": s.ticker, "d": s.signal_date.isoformat(), "entry": entry,
                                 "r5": round((bars[5] / entry - 1) * 100, 2)}
            n += 1
    cut = (today - timedelta(days=SAMPLE_DAYS)).isoformat()
    samples["a"] = {k: v for k, v in samples["a"].items() if (v.get("as_of") or "") >= cut}
    samples["g"] = {k: v for k, v in samples["g"].items() if (v.get("d") or "") >= cut}
    _cache_put(SAMPLE_KEY, samples, ttl_days=SAMPLE_DAYS)
    return n


# ── 스냅샷 (표본 + DB, 외부 호출 0) ─────────────────────────────────────────────────
def collecting(n):
    return f"표본 수집 중 ({n}건)"


def _approval(samples):
    out = {}
    for g in ("approved", "rejected"):
        rows = [v for v in samples.get("a", {}).values() if v.get("grp") == g]
        r5 = [v["r5"] for v in rows if v.get("r5") is not None]
        r20 = [v["r20"] for v in rows if v.get("r20") is not None]
        out[g] = {"n": len(r5), "n20": len(r20), "avg5": _mean(r5), "avg20": _mean(r20),
                  "win5": round(sum(1 for x in r5 if x > 0) / len(r5) * 100, 1) if r5 else None}
    ok = out["approved"]["n"] >= MIN_APPROVAL and out["rejected"]["n"] >= MIN_APPROVAL
    ok20 = out["approved"]["n20"] >= MIN_APPROVAL and out["rejected"]["n20"] >= MIN_APPROVAL
    tot = out["approved"]["n"] + out["rejected"]["n"]
    return {**out, "ready": ok, "status": None if ok else collecting(tot), "min_n": MIN_APPROVAL,
            "gap5_pp": round(out["approved"]["avg5"] - out["rejected"]["avg5"], 2) if ok else None,
            "gap20_pp": round(out["approved"]["avg20"] - out["rejected"]["avg20"], 2) if ok20 else None,
            "status20": None if ok20 else collecting(out["approved"]["n20"] + out["rejected"]["n20"])}


def _regime_of(sig, run_cache):
    ev = _ev(sig)
    m = (ev.get("macro") or {}).get("regime")
    if m:
        return m
    k = f"bot_run:{sig.market or _market(sig.ticker)}:{sig.signal_date.isoformat() if sig.signal_date else ''}"
    if k not in run_cache:
        p = _cache_get(k) or {}
        run_cache[k] = (p.get("macro") or {}).get("regime")
    return run_cache[k]


def _regimes(since):
    S = D["AiSignal"]
    rows = _q(S).filter(S.status.in_(list(FINAL)), S.pnl_pct.isnot(None), S.exit_date >= since).all()
    run_cache, buckets = {}, {}
    for s in rows:
        r = _regime_of(s, run_cache)
        if r not in REGIME_LABEL:
            continue
        grp = "control" if s.strategy_key == CONTROL_KEY else ("ai" if s.strategy_key in AI_KEYS else None)
        if grp:
            buckets.setdefault(r, {"ai": [], "control": []})[grp].append(s.pnl_pct)
    out = []
    for r in ("risk_on", "neutral", "risk_off"):
        b = buckets.get(r, {"ai": [], "control": []})
        ai, ct = _mean(b["ai"]), _mean(b["control"])
        ok = len(b["ai"]) >= MIN_REGIME and len(b["control"]) >= MIN_REGIME
        out.append({"regime": r, "label": REGIME_LABEL[r], "ai": {"n": len(b["ai"]), "avg": ai},
                    "control": {"n": len(b["control"]), "avg": ct},
                    "excess_pp": round(ai - ct, 2) if ok else None,
                    "status": None if ok else collecting(len(b["ai"]) + len(b["control"]))})
    return {"rows": out, "min_n": MIN_REGIME}


def _gap_guard(samples, today):
    S = D["AiSignal"]
    rows = _q(S).filter(S.status == "SKIPPED_GAP", S.signal_date >= today - timedelta(days=SAMPLE_DAYS)).all()
    got, fallback = [], 0
    latest = D.get("latest_prices")
    lp = {}
    need = [s.ticker for s in rows if (samples.get("g", {}).get(str(s.id)) or {}).get("r5") is None]
    if need and latest:
        try:
            lp = latest(need) or {}
        except Exception:
            lp = {}
    for s in rows:
        smp = samples.get("g", {}).get(str(s.id)) or {}
        if smp.get("r5") is not None:
            got.append(smp["r5"])
            continue
        entry, px = gap_entry_price(s), lp.get(s.ticker)
        if entry and px:
            got.append(round((px / entry - 1) * 100, 2))
            fallback += 1
    avoided = sum(1 for x in got if x < 0)
    ok = len(got) >= MIN_GAP
    return {"n": len(got), "skipped_total": len(rows), "avg_after": _mean(got) if ok else None,
            "avoided": avoided if ok else None, "avoided_pct": round(avoided / len(got) * 100, 1) if ok else None,
            "basis": "5거래일 뒤" if not fallback else f"5거래일 뒤 · {fallback}건은 최근 종가", "fallback": fallback,
            "status": None if ok else collecting(len(got)), "min_n": MIN_GAP}


def build_snapshot(now=None):
    """표본 · DB 만으로 ROI 3종 계산 → ai_cache 저장 · 반환 (AI · 외부 호출 0)."""
    now = now or datetime.now(KST)
    today = now.date()
    samples = _cache_get(SAMPLE_KEY) or {"a": {}, "g": {}}
    snap = {"generated_at": now.isoformat(timespec="minutes"), "as_of": today.isoformat(),
            "approval": _approval(samples), "regime": _regimes(today - timedelta(days=SAMPLE_DAYS)),
            "gap_guard": _gap_guard(samples, today)}
    _cache_put(SNAP_KEY, snap, ttl_days=7)
    return snap


def get_snapshot():
    """저장된 스냅샷 → 없으면 1회 즉석 계산 후 저장."""
    snap = _cache_get(SNAP_KEY)
    if snap:
        return snap
    try:
        return build_snapshot()
    except Exception as e:
        D["db"].session.rollback()
        log(f"ROI 즉석 계산 실패: {e}")
        return None


def on_batch(market, data, now=None):
    """장 마감 배치 직후 (시장마다 1회): 표본 갱신 → 스냅샷 재계산. 실패해도 배치에 영향 없음."""
    try:
        n = update_samples(market, data, (now or datetime.now(KST)).date())
        snap = build_snapshot(now)
        log(f"{market} ROI 스냅샷 갱신 (표본 +{n}, 승인/기각 {snap['approval']['approved']['n']}/{snap['approval']['rejected']['n']}, "
            f"갭 보류 {snap['gap_guard']['n']})")
        return snap
    except Exception as e:
        D["db"].session.rollback()
        log(f"{market} ROI 스냅샷 실패: {e}")
        return None


# ── PR 1: AI Veto 짝 비교 (Veto 스코어카드) ──────────────────────────────────────────
# AI 가 Veto(거부)한 종목을 같은 날 기준선 정량(같은 B4 규칙 · AI 없음)이 실제로 샀다면 → 그 기준선 신호의 청산 수익률이
# 'AI 가 피한 손익'. (as_of, ticker) == (signal_date, ticker) 1:1 짝, 장중 돌파 신호 제외, 지표는 청산(pnl_pct 있음)만.
VETO_LABEL = {"mna_cap": "피인수 · 공개매수", "dilution": "유상증자 · 희석", "fatal_event": "치명적 악재",
              "rumor_only": "근거 없는 루머", "none": "Veto"}
VETO_ITEMS = 20
OPEN_STATUSES = ("PENDING", "ACTIVE")


def _payload_out(a):
    try:
        p = json.loads(a.payload_json) if a.payload_json else {}
        out = (p or {}).get("out") if isinstance(p, dict) else None
        return out if isinstance(out, dict) else None
    except (ValueError, TypeError):
        return None


def _veto_reason(a, out):
    code = str(out.get("veto_code") or "none").strip().lower()
    label = VETO_LABEL.get(code, VETO_LABEL["none"])
    why = (out.get("bear_case") or a.summary or "").strip()
    return (f"{label} · {why}" if why else label)[:160]


VETO_LOOKBACK_DAYS = 180          # 스코어카드 조회 범위 — 전체 이력 전수 스캔 방지 (1GB 서버 장기 운용)


def build_veto_scorecard(limit=VETO_ITEMS, today=None):
    """AI Veto(verdict reject + payload out 에 catalyst_grade 키 — 개편 후 형식만, assessment_veto 폴백 미사용)와
    기준선 정량 배치 신호(evidence entry_source != intraday_breakout)를 (날짜, 종목)으로 1:1 짝지어 집계 (DB 만 · 외부 호출 0).
    → {paired_count, active_count, avoided_loss_count, hit_rate_pct, net_saved_pct, avg_vetoed_base_pnl_pct, items[최근 20]}"""
    A, S = D["AiStockAssessment"], D["AiSignal"]
    today = today or datetime.now(KST).date()
    since = today - timedelta(days=VETO_LOOKBACK_DAYS)
    vetoes = {}
    for a in _q(A).filter(A.verdict == "reject", A.as_of >= since).all():
        out = _payload_out(a)
        if out is None or "catalyst_grade" not in out:
            continue                                     # 개편 전 형식 거부는 제외 (컬럼 기반 폴백 판정 안 씀)
        vetoes[(a.as_of, (a.ticker or "").upper())] = (a, out)
    paired = []
    if vetoes:
        tickers = sorted({t for _, t in vetoes})
        rows = []
        for i in range(0, len(tickers), 500):
            rows += _q(S).filter(S.strategy_key == CONTROL_KEY, S.signal_date >= since, S.ticker.in_(tickers[i:i + 500])).all()
        seen = set()
        for s in sorted(rows, key=lambda r: r.id):
            if _ev(s).get("entry_source") == "intraday_breakout":
                continue
            k = (s.signal_date, (s.ticker or "").upper())
            if k not in vetoes or k in seen:
                continue
            closed = s.pnl_pct is not None
            if not closed and s.status not in OPEN_STATUSES:
                continue                                 # 취소 · 갭 보류 등 매매가 없던 신호는 제외
            seen.add(k)
            paired.append((s, vetoes[k][0], vetoes[k][1], closed))
    closed = [p for p in paired if p[3]]
    pnls = [float(p[0].pnl_pct) for p in closed]
    avoided = sum(1 for x in pnls if x < 0)
    items = []
    for s, a, out, is_closed in sorted(paired, key=lambda p: (p[0].signal_date, p[0].id), reverse=True)[:limit]:
        pnl = round(float(s.pnl_pct), 2) if is_closed else None
        items.append({"date": s.signal_date.isoformat() if s.signal_date else None, "ticker": s.ticker,
                      "name": s.name or s.ticker, "market": s.market or _market(s.ticker),
                      "veto_reason": _veto_reason(a, out), "baseline_pnl_pct": pnl,
                      "saved_pct": (round(-pnl, 2) if pnl is not None else None),
                      "status": s.status if is_closed else "ACTIVE", "model_used": a.model_used})
    return {"paired_count": len(closed), "active_count": len(paired) - len(closed), "avoided_loss_count": avoided,
            "hit_rate_pct": round(avoided / len(closed) * 100, 1) if closed else None,
            "net_saved_pct": round(sum(-x for x in pnls), 2),
            "avg_vetoed_base_pnl_pct": round(sum(pnls) / len(pnls), 2) if pnls else None,
            "items": items, "basis": "기준선 정량 배치 신호 청산 수익률 (수수료 반영) — 장중 돌파 제외 · 청산 건만 지표"}


# ── 주간 손절 오답노트 ──────────────────────────────────────────────────────────────
def week_key(d):
    y, w, _ = d.isocalendar()
    return f"{y}-W{w:02d}"


def rr_bucket(rr):
    if rr is None:
        return "손익비 없음"
    return "손익비 2 미만" if rr < 2 else ("손익비 2~3" if rr < 3 else "손익비 3 이상")


def tag_of(sig):
    ev = _ev(sig)
    if ev.get("entry_source") == "intraday_breakout":
        return TAG_LABEL["intraday_breakout"]
    return TAG_LABEL.get(ev.get("path"), "기타")


def postmortem(today, days=30):
    """최근 days 일 청산 신호 → {total, wins, win_rate, avg_pnl, by_bot, weak(승률 하위 3 패턴)}."""
    S = D["AiSignal"]
    since = today - timedelta(days=days)
    rows = _q(S).filter(S.status.in_(list(FINAL)), S.pnl_pct.isnot(None), S.exit_date >= since).all()
    pats, by_bot = {}, {}
    for s in rows:
        win = (s.pnl_pct or 0) > 0
        k = (s.strategy_key, tag_of(s), rr_bucket(s.rr))
        p = pats.setdefault(k, {"n": 0, "wins": 0, "pnl": []})
        p["n"] += 1
        p["wins"] += int(win)
        p["pnl"].append(s.pnl_pct)
        b = by_bot.setdefault(s.strategy_key, {"n": 0, "wins": 0})
        b["n"] += 1
        b["wins"] += int(win)
    items = [{"bot": k[0], "bot_label": BOT_LABEL.get(k[0], k[0]), "tag": k[1], "rr": k[2], "n": v["n"],
              "win_rate": round(v["wins"] / v["n"] * 100, 1), "avg_pnl": _mean(v["pnl"]),
              "stops": None} for k, v in pats.items()]
    # 손실이 한 번도 없는 패턴(승률 100%)은 '오답' 이 아니므로 뺀다. 표본 2건 이상을 먼저, 모자라면 1건 패턴으로 채운다
    items = [x for x in items if x["win_rate"] < 100]
    items.sort(key=lambda x: (0 if x["n"] >= 2 else 1, x["win_rate"], x["avg_pnl"] if x["avg_pnl"] is not None else 0))
    wins = sum(1 for s in rows if (s.pnl_pct or 0) > 0)
    return {"days": days, "total": len(rows), "wins": wins,
            "win_rate": round(wins / len(rows) * 100, 1) if rows else None,
            "avg_pnl": _mean([s.pnl_pct for s in rows]),
            "stop_losses": sum(1 for s in rows if s.status in ("STOP_LOSS", "TRAILING_STOP") and (s.pnl_pct or 0) <= 0),
            "by_bot": {k: {"label": BOT_LABEL.get(k, k), "n": v["n"], "win_rate": round(v["wins"] / v["n"] * 100, 1)}
                       for k, v in by_bot.items()},
            "weak": items[:3]}


def _owner_ids():
    fn = D.get("owner_ids")
    try:
        return list(fn() or []) if fn else []
    except Exception:
        D["db"].session.rollback()
        return []


def _push_owner(pm, week):
    if not pm["total"]:
        return 0
    weak = " · ".join(f"{w['bot_label']} {w['tag']} {w['rr']} 승률 {w['win_rate']:g}%({w['n']}건)" for w in pm["weak"])
    title = f"🤖 AI 봇 주간 오답노트 {week}"
    body = f"최근 30일 청산 {pm['total']}건 · 승률 {pm['win_rate']:g}% — 취약 패턴: {weak}"[:480]
    sent = 0
    for uid in _owner_ids():
        try:
            sent += int(bool(D["notify_user"](uid, "bot_weekly", title, body, "/ai-bots", tag=f"bot-weekly-{week}")))
        except Exception as e:
            D["db"].session.rollback()
            log(f"주간 오답노트 알림 실패 user={uid}: {e}")
    return sent


def run_weekly(now=None, force=False):
    """주간 오답노트 생성 + 소유자 알림. 같은 주차는 한 번만 (force 는 소유자 수동 재생성용 — 알림은 다시 안 보냄)."""
    now = (now or datetime.now(KST)).astimezone(KST)
    week = week_key(now.date())
    done_key = f"bot_pm_done:{week}"
    already = _cache_get(done_key)
    if already and not force:
        return {"skipped": "이미 생성", "week": week}
    if not already:
        _cache_put(done_key, {"at": now.isoformat(timespec="minutes")}, ttl_days=60)   # 먼저 표시 → 중복 실행 · 중복 알림 차단
    pm = postmortem(now.date())
    pm.update(week=week, generated_at=now.isoformat(timespec="minutes"))
    _cache_put(PM_KEY, pm, ttl_days=60)
    pm["notified"] = 0 if already else _push_owner(pm, week)
    log(f"주간 오답노트 {week}: 청산 {pm['total']}건 · 승률 {pm['win_rate']} · 알림 {pm['notified']}")
    return pm


_done_mem = set()          # 이 프로세스에서 이미 끝난 주차 (토요일 20초마다 DB 를 다시 보지 않게)


def weekly_tick(now=None):
    """스케줄러 루프 매 회차: 토요일 09:00 KST 이후 그 주 처음 한 번만 (평소엔 시각 비교만, 토요일엔 주차당 DB 조회 1번)."""
    now = (now or datetime.now(KST)).astimezone(KST)
    if now.weekday() != 5 or now.hour < 9:
        return None
    wk = week_key(now.date())
    if wk in _done_mem:
        return None
    if _cache_get(f"bot_pm_done:{wk}"):
        _done_mem.add(wk)
        return None
    _done_mem.add(wk)
    try:
        return run_weekly(now)
    except Exception as e:
        D["db"].session.rollback()
        log(f"주간 오답노트 실패: {e}")
        return None


def latest_postmortem():
    return _cache_get(PM_KEY)


PM_CLEAN_FLAG = "bot_v2_clean_postmortem"


def clean_v1_postmortem(AiCache=None):
    """v2 마무리(sa-v192): PR 3 리셋 이전 v1 규칙으로 만든 주간 손절 오답노트(PM_KEY)를 1회 비운다 (멱등).
    표시 행(ai_cache PM_CLEAN_FLAG)을 삭제와 같은 커밋에 넣어, 커밋되면 다시 실행되지 않는다.
    주차 실행 표시(bot_pm_done:*)는 그대로 — 다음 주 토요일 배치가 v2 청산 거래로 새로 만든다. → 'done' | 'skipped'."""
    A, db = AiCache or D["AiCache"], D["db"]
    if A.query.filter_by(cache_key=PM_CLEAN_FLAG).first():
        return "skipped"
    try:
        n = A.query.filter(A.cache_key == PM_KEY).delete(synchronize_session=False)
        db.session.add(A(cache_key=PM_CLEAN_FLAG, ticker=None, cache_type="bot_reset",
                         payload_json=json.dumps({"at": datetime.utcnow().isoformat() + "Z", "removed": n}), expires_at=None))
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    try:
        D["ai_cache"].invalidate(PM_KEY)
    except Exception:
        pass
    log(f"v1 주간 오답노트 캐시 정리 ({n}건)")
    return "done"
