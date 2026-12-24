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

import bisect
import json
import math
import random
import re
from statistics import NormalDist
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
    samples = _cache_get(SAMPLE_KEY) or {}
    for k in ("a", "g", "p", "d"):
        samples.setdefault(k, {})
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
    for fn in (_update_mae_mfe, _update_cancelled):      # sa-v231 B4 · B3 (같은 배치 일봉, 외부 호출 0)
        try:
            n += fn(market, data, samples, today)
        except Exception as e:
            D["db"].session.rollback()
            log(f"{market} {fn.__name__} 실패: {e}")
    cut = (today - timedelta(days=SAMPLE_DAYS)).isoformat()
    samples["a"] = {k: v for k, v in samples["a"].items() if (v.get("as_of") or "") >= cut}
    for k in ("g", "p", "d"):
        samples[k] = {i: v for i, v in samples[k].items() if (v.get("d") or "") >= cut}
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


def build_snapshot(now=None, allow_fetch=False):
    """표본 · DB 만으로 ROI 3종 + (sa-v231) 벤치마크 초과수익 · CI · DSR(B1 · B2) · MAE/MFE(B4) · 버린 신호(B3) 계산
    → ai_cache 저장 · 반환 (AI 호출 0). allow_fetch=True(장 마감 배치 on_batch 만)일 때만 지수 · 환율 일봉을 외부에서 받는다."""
    now = now or datetime.now(KST)
    today = now.date()
    samples = _cache_get(SAMPLE_KEY) or {"a": {}, "g": {}}
    snap = {"generated_at": now.isoformat(timespec="minutes"), "as_of": today.isoformat(),
            "approval": _approval(samples), "regime": _regimes(today - timedelta(days=SAMPLE_DAYS)),
            "gap_guard": _gap_guard(samples, today)}
    for k, fn in (("benchmark", lambda: build_benchmark(today, allow_fetch=allow_fetch)),
                  ("mae_mfe", lambda: mae_mfe_summary(samples)),
                  ("dropped", lambda: dropped_summary(samples, today))):
        try:
            snap[k] = fn()
        except Exception as e:                           # 새 지표가 실패해도 기존 ROI 3종은 그대로 저장
            D["db"].session.rollback()
            log(f"{k} 계산 실패: {e}")
            snap[k] = None
    _cache_put(SNAP_KEY, snap, ttl_days=7)
    return snap


def get_snapshot():
    """저장된 스냅샷 → 없으면 1회 즉석 계산 후 저장."""
    snap = _cache_get(SNAP_KEY)
    if snap:
        return snap
    try:
        return build_snapshot(allow_fetch=False)          # 조회 경로: DB · 캐시만 (외부 호출 0)
    except Exception as e:
        D["db"].session.rollback()
        log(f"ROI 즉석 계산 실패: {e}")
        return None


def on_batch(market, data, now=None):
    """장 마감 배치 직후 (시장마다 1회): 표본 갱신 → 스냅샷 재계산. 실패해도 배치에 영향 없음."""
    try:
        n = update_samples(market, data, (now or datetime.now(KST)).date())
        snap = build_snapshot(now, allow_fetch=True)     # 장 마감 배치 맨 끝 — 지수 · 환율 조회는 여기서만
        log(f"{market} ROI 스냅샷 갱신 (표본 +{n}, 승인/기각 {snap['approval']['approved']['n']}/{snap['approval']['rejected']['n']}, "
            f"갭 보류 {snap['gap_guard']['n']})")
        return snap
    except Exception as e:
        D["db"].session.rollback()
        log(f"{market} ROI 스냅샷 실패: {e}")
        return None


# ── sa-v231: 90일 실증 검증력 (B1 · B2 · B3 · B4) ────────────────────────────────────
# 동결 봇 파일(bot_engine · bot_trader · ...)은 읽기만 한다. 의존성은 app 이 bot_report.init 으로 넘긴다
# (AssetSnapshot · BotPosition · bot_users · fetch_benchmark · freeze_start_date).
ACTIVE_BOTS = ("aggressive_momentum", "baseline_quant", "regime_longshort", "trend_long", "intraday_scalp")
BM_KEY = "bot_bm_history"
BM_SYMBOLS = ("^KS11", "^GSPC", "KRW=X")
BM_LOOKBACK = 400
BOOT_SEED = 20261212
BOOT_N = 1000
BLOCK_LEN = 3
MIN_DAYS, FULL_DAYS = 20, 60
DSR_TRIALS = (5, 10, 20)
EULER_GAMMA = 0.5772156649015329
_ND = NormalDist()


def freeze_start():
    try:
        return date.fromisoformat(str(D.get("freeze_start_date") or "2026-12-12"))
    except ValueError:
        return date(2026, 12, 12)


def _day(x):
    if isinstance(x, datetime):
        return x.date()
    if isinstance(x, date):
        return x
    try:
        return date.fromisoformat(str(x)[:10])
    except ValueError:
        return None


def _norm_points(rows):
    """[{date, close}] · [(date, close)] → [(date, close)] 날짜순 (잘못된 값 버림)."""
    out = {}
    for r in rows or []:
        d, c = (r.get("date"), r.get("close")) if isinstance(r, dict) else (r[0], r[1])
        d = _day(d)
        try:
            c = float(c)
        except (TypeError, ValueError):
            continue
        if d and c == c and c > 0:
            out[d] = c
    return sorted(out.items())


def bm_history(allow_fetch=False):
    """{심볼: [(date, close)]}. allow_fetch=True 면 D['fetch_benchmark'] 로 받아 캐시(실패 · 빈 결과면 기존 캐시),
    False 면 캐시만 (조회 API 경로 — 외부 호출 0)."""
    cached = _cache_get(BM_KEY) or {}
    series = {k: v for k, v in (cached.get("series") or {}).items()}
    fetch = D.get("fetch_benchmark") if allow_fetch else None
    if fetch:
        changed = False
        for sym in BM_SYMBOLS:
            try:
                pts = _norm_points(fetch(sym, lookback_days=BM_LOOKBACK))
            except Exception as e:
                log(f"벤치마크 {sym} 조회 실패: {e}")
                pts = []
            if pts:
                series[sym] = [[d.isoformat(), c] for d, c in pts]
                changed = True
        if changed:
            _cache_put(BM_KEY, {"series": series, "fetched_at": datetime.now(KST).isoformat(timespec="minutes")}, ttl_days=30)
    return {k: _norm_points(v) for k, v in series.items()}


def _close_le(pts, d):
    """d 이하 중 가장 가까운 종가 (당일 우선)."""
    if not pts:
        return None
    i = bisect.bisect_right([p[0] for p in pts], d)
    return pts[i - 1][1] if i else None


def _close_lt(pts, d):
    """d 미만(미국 직전 거래일) 종가, 없으면 d 이하."""
    if not pts:
        return None
    i = bisect.bisect_left([p[0] for p in pts], d)
    return pts[i - 1][1] if i else _close_le(pts, d)


def _ret(a, b):
    return (a / b - 1) if (a and b) else None


def bm_daily(bm, d, prev):
    """스냅샷 날짜 d(직전 스냅샷 prev) 하루의 벤치마크 수익률 {kospi, spx, fx, spx_krw} (자료 없으면 None)."""
    k, s, f = bm.get("^KS11") or [], bm.get("^GSPC") or [], bm.get("KRW=X") or []
    r_k = _ret(_close_le(k, d), _close_le(k, prev))
    r_s = _ret(_close_lt(s, d), _close_lt(s, prev))
    r_f = _ret(_close_le(f, d), _close_le(f, prev))
    r_sk = (1 + r_s) * (1 + r_f) - 1 if (r_s is not None and r_f is not None) else None
    return {"kospi": r_k, "spx": r_s, "fx": r_f, "spx_krw": r_sk}


def asset_series(user_id, start):
    """AssetSnapshot → [(date, 전일 총자산, 당일 총자산)] (start 이후 날짜만, 기준은 start 직전 마지막 스냅샷)."""
    A = D["AssetSnapshot"]
    rows = _q(A).filter(A.user_id == user_id).order_by(A.date, A.id).all()
    by = {}
    for r in rows:
        if r.total_assets_krw and r.total_assets_krw > 0:
            by[r.date] = float(r.total_assets_krw)        # 같은 날 여러 행이면 마지막
    days = sorted(by)
    pre = [d for d in days if d < start]
    post = [d for d in days if d >= start]
    seq = ([pre[-1]] if pre else []) + post
    return [(seq[i], by[seq[i - 1]], by[seq[i]], seq[i - 1]) for i in range(1, len(seq))]


def position_weights(positions, d, base_krw):
    """d 에 보유 중이던 포지션 매수 원가 ÷ 전일 총자산 → (w_kr, w_us). 합이 1 초과면 정규화 (잔여 = 현금 0%)."""
    kr = us = 0.0
    for p in positions:
        if (p.status or "") == "SKIPPED" or not p.opened_at:
            continue
        if _day(p.opened_at) > d or (p.closed_at is not None and _day(p.closed_at) < d):
            continue
        cost = float(p.entry_price or 0) * float(p.quantity or 0) * float(p.entry_fx or 1.0)
        if (p.currency or "").upper() == "USD":
            us += cost
        else:
            kr += cost
    if not base_krw or base_krw <= 0:
        return 0.0, 0.0
    w_kr, w_us = kr / base_krw, us / base_krw
    tot = w_kr + w_us
    if tot > 1:
        w_kr, w_us = w_kr / tot, w_us / tot
    return w_kr, w_us


def _compound(xs):
    v = 1.0
    for x in xs:
        v *= 1 + x
    return v - 1


def _pair_diff(pairs):
    """[(a, b)] → (Π(1+a) − Π(1+b)) × 100 (%p)."""
    return (_compound([a for a, _ in pairs]) - _compound([b for _, b in pairs])) * 100


def _block_bootstrap_ci(series, block_len=BLOCK_LEN, n_boot=BOOT_N, seed=BOOT_SEED, stat=None):
    """결정론적 이동 블록 부트스트랩 95% CI (순수 Python). 기본 통계량 = 누적 복리 수익률(%).
    series 는 float 목록 또는 (a, b) 쌍 목록 (stat 를 넘김). → [low, high] 또는 None."""
    xs = list(series or [])
    n = len(xs)
    if n < 2:
        return None
    stat = stat or (lambda v: _compound(v) * 100)
    L = max(1, min(int(block_len), n))
    rng = random.Random(seed)
    nb = -(-n // L)
    vals = []
    for _ in range(int(n_boot)):
        sample = []
        for _ in range(nb):
            i = rng.randint(0, n - L)
            sample.extend(xs[i:i + L])
        vals.append(stat(sample[:n]))
    vals.sort()
    lo = vals[int(math.floor(0.025 * (len(vals) - 1)))]
    hi = vals[int(math.ceil(0.975 * (len(vals) - 1)))]
    return [round(lo, 2), round(hi, 2)]


def sample_status(n):
    """표본 규칙: n<20 collecting · 20≤n<60 wide_ci · n≥60 정상."""
    if n < MIN_DAYS:
        return {"status": "collecting", "wide_ci": None, "note": f"표본 부족 ({n}/{MIN_DAYS}거래일 · 수집 중)"}
    if n < FULL_DAYS:
        return {"status": "ok", "wide_ci": True, "note": f"{n}거래일 누적 · 신뢰구간 넓음 (참고)"}
    return {"status": "ok", "wide_ci": False, "note": f"{n}거래일 누적"}


def _ncdf(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def sharpe_stats(rets):
    """일별 수익률 → {sharpe_ann, sr, skew, kurt} (n<20 또는 변동 0 이면 None)."""
    n = len(rets)
    if n < MIN_DAYS:
        return None
    m = math.fsum(rets) / n                                 # fsum: Python 3.11 · 3.12+ 같은 결과 (정확 합산)
    ss = math.fsum((x - m) ** 2 for x in rets)
    if ss <= 1e-24:                                         # 변동 0 (부동소수 잔차 포함)
        return None
    var = ss / (n - 1)
    sd = math.sqrt(var)
    pv = ss / n                                             # 모멘트용 (모집단 분산)
    skew = (math.fsum((x - m) ** 3 for x in rets) / n) / (pv ** 1.5)
    kurt = (math.fsum((x - m) ** 4 for x in rets) / n) / (pv ** 2)
    sr = m / sd
    return {"sr": sr, "sharpe_ann": sr * math.sqrt(252), "skew": skew, "kurt": kurt, "n": n}


def deflated_sharpe(st, n_trials):
    """Bailey & López de Prado (2014) Deflated Sharpe Ratio 근사 (일별 SR 기준) → 확률 0~100 또는 None.
    SR0 = √V · ((1−γ)Φ⁻¹(1−1/N) + γΦ⁻¹(1−1/(Ne))), V = (1 − γ3·SR + (γ4−1)/4·SR²)/(n−1),
    DSR = Φ((SR − SR0)·√(n−1) / √(1 − γ3·SR + (γ4−1)/4·SR²))."""
    if not st or n_trials < 2:
        return None
    sr, n, g3, g4 = st["sr"], st["n"], st["skew"], st["kurt"]
    q = 1 - g3 * sr + (g4 - 1) / 4 * sr * sr
    if q <= 0 or n < 2:
        return None
    v = q / (n - 1)
    sr0 = math.sqrt(v) * ((1 - EULER_GAMMA) * _ND.inv_cdf(1 - 1 / n_trials)
                          + EULER_GAMMA * _ND.inv_cdf(1 - 1 / (n_trials * math.e)))
    z = (sr - sr0) * math.sqrt(n - 1) / math.sqrt(q)
    return round(_ncdf(z) * 100, 1)


def _bot_bench(rows, bm, positions):
    """한 봇의 일별 (봇 수익률, 벤치 3종) → 결과 dict."""
    days = []
    for d, prev_a, cur_a, prev_d in rows:
        r_bot = cur_a / prev_a - 1
        b = bm_daily(bm, d, prev_d)
        w_kr, w_us = position_weights(positions, d, prev_a)
        if (w_kr > 0 and b["kospi"] is None) or (w_us > 0 and b["spx_krw"] is None):
            r_w = None
        else:
            r_w = w_kr * (b["kospi"] or 0.0) + w_us * (b["spx_krw"] or 0.0)
        days.append((d, r_bot, {"weighted": r_w, "kospi": b["kospi"], "spx_krw": b["spx_krw"]}, (w_kr, w_us)))
    n = len(days)
    st = sample_status(n)
    rets = [x[1] for x in days]
    out = {"n": n, **st, "cum_ret_pct": round(_compound(rets) * 100, 2) if n else None,
           "bm_cum": {}, "excess": {}, "ci_95": None, "ci_95_by": {}, "bm_days": {},
           "avg_w_kr": round(sum(x[3][0] for x in days) / n * 100, 1) if n else None,
           "avg_w_us": round(sum(x[3][1] for x in days) / n * 100, 1) if n else None}
    for k in ("weighted", "kospi", "spx_krw"):
        pairs = [(x[1], x[2][k] if x[2][k] is not None else 0.0) for x in days]   # 벤치 자료 없는 날은 0%
        have = sum(1 for x in days if x[2][k] is not None)
        out["bm_days"][k] = have
        if not n or not have:
            out["bm_cum"][k] = out["excess"][k] = None
            out["ci_95_by"][k] = None
            continue
        out["bm_cum"][k] = round(_compound([b for _, b in pairs]) * 100, 2)
        out["excess"][k] = round(_pair_diff(pairs), 2)
        out["ci_95_by"][k] = _block_bootstrap_ci(pairs, stat=_pair_diff) if st["status"] != "collecting" else None
    out["ci_95"] = out["ci_95_by"].get("weighted")
    ss = sharpe_stats(rets)
    out["sharpe_ann"] = round(ss["sharpe_ann"], 2) if ss else None
    out["skew"] = round(ss["skew"], 2) if ss else None
    out["kurt"] = round(ss["kurt"], 2) if ss else None
    out["dsr_prob"] = {str(t): deflated_sharpe(ss, t) for t in DSR_TRIALS}
    out["dsr_note"] = "참고" if n < FULL_DAYS else None
    return out, {x[0]: x[1] for x in days}


def build_benchmark(today=None, allow_fetch=False):
    """B1 · B2: 동결 시작일 이후 활성 5봇 일별 수익률 vs KOSPI · 원화 S&P 500 · 실제비중 가중 근사.
    외부 호출은 allow_fetch=True(장 마감 배치)일 때 bm_history 에서만."""
    today = today or datetime.now(KST).date()
    start = freeze_start()
    bm = bm_history(allow_fetch=allow_fetch)
    users = {}
    try:
        users = (D.get("bot_users") or (lambda: {}))() or {}
    except Exception as e:
        log(f"봇 계좌 조회 실패: {e}")
    P = D.get("BotPosition")
    bots, by_day = {}, {}
    for key in ACTIVE_BOTS:
        u = users.get(key)
        if not u:
            bots[key] = {"label": BOT_LABEL.get(key, key), "n": 0, **sample_status(0), "cum_ret_pct": None,
                         "bm_cum": {}, "excess": {}, "ci_95": None, "ci_95_by": {}, "dsr_prob": {str(t): None for t in DSR_TRIALS},
                         "dsr_note": "참고"}
            continue
        rows = [r for r in asset_series(u.id, start) if r[0] <= today]
        positions = []
        if P is not None:
            positions = _q(P).filter(P.strategy_key == key).filter(
                (P.closed_at.is_(None)) | (P.closed_at >= datetime.combine(start, datetime.min.time()))).all()
        res, daily = _bot_bench(rows, bm, positions)
        bots[key] = {"label": BOT_LABEL.get(key, key), **res}
        by_day[key] = daily
    ai, base = by_day.get("aggressive_momentum") or {}, by_day.get("baseline_quant") or {}
    common = sorted(set(ai) & set(base))
    pairs = [(ai[d], base[d]) for d in common]
    pst = sample_status(len(pairs))
    paired = {"ai": "aggressive_momentum", "base": "baseline_quant", "n": len(pairs), **pst,
              "paired_diff_pct": round(_pair_diff(pairs), 2) if pairs else None,
              "paired_ci_95": _block_bootstrap_ci(pairs, stat=_pair_diff) if pst["status"] != "collecting" else None}
    return {"start_date": start.isoformat(), "as_of": today.isoformat(), "weighted_is_approx": True,
            "bm_available": {s: bool(bm.get(s)) for s in BM_SYMBOLS},
            "basis": "KST 스냅샷 날짜 기준 — KOSPI 당일(이하 최근) 종가 · S&P 500 미국 직전 거래일 종가 × USD/KRW · "
                     "실제비중 = 그날 보유 원가 ÷ 전일 총자산(KR→KOSPI, US→원화 S&P, 잔여 현금 0%) 근사",
            "boot": {"block_len": BLOCK_LEN, "n_boot": BOOT_N, "seed": BOOT_SEED},
            "dsr_trials": list(DSR_TRIALS), "bots": bots, "paired": paired}


# ── B4 보유 중 사후 일봉 MAE · MFE ──────────────────────────────────────────────────
def _col(df, name):
    try:
        return df[name] if name in df.columns else df["Close"]
    except Exception:
        return None


def _update_mae_mfe(market, data, samples, today):
    """동결 이후 실제 체결 포지션(BotPosition ≠ SKIPPED, filled_date · fill_price 있음)의 MAE · MFE.
    진입 · 청산 당일 봉 제외(진입 익일 ~ 청산 전일, ACTIVE 는 최신 봉까지), 중간 봉 0개면 청산가 · 최신 종가 폴백."""
    S, P = D["AiSignal"], D.get("BotPosition")
    if P is None:
        return 0
    start = freeze_start()
    sigs = _q(S).filter(S.status.in_(list(FINAL) + ["ACTIVE"]), S.filled_date.isnot(None), S.filled_date >= start,
                        S.fill_price.isnot(None)).all()
    sigs = [s for s in sigs if (s.market or _market(s.ticker)) == market and s.ticker in data]
    if not sigs:
        return 0
    pos = {}
    ids = [s.id for s in sigs]
    for i in range(0, len(ids), 500):
        for p in _q(P).filter(P.signal_id.in_(ids[i:i + 500])).all():
            pos[p.signal_id] = p
    n = 0
    for s in sigs:
        p = pos.get(s.id)
        if not p or (p.status or "") == "SKIPPED":
            continue
        key = str(s.id)
        if (samples["p"].get(key) or {}).get("closed"):
            continue
        df = data[s.ticker]
        closed = s.status in FINAL
        try:
            idx = df.index.date
            m = idx > s.filled_date
            if closed and s.exit_date:
                m = m & (idx < s.exit_date)
            lows = [float(x) for x in _col(df, "Low")[m].tolist() if x == x]
            highs = [float(x) for x in _col(df, "High")[m].tolist() if x == x]
        except Exception:
            lows = highs = []
        fill = float(s.fill_price)
        fallback = not (lows and highs)
        if fallback:
            px = float(s.exit_price) if (closed and s.exit_price) else None
            if px is None:
                c = _closes_after(df, s.filled_date, inclusive=True)
                px = c[-1] if c else None
            if not px:
                continue
            lows = highs = [px]
        rec = {"bot": s.strategy_key, "t": s.ticker, "d": s.filled_date.isoformat(),
               "mae": round((min(lows) / fill - 1) * 100, 2), "mfe": round((max(highs) / fill - 1) * 100, 2),
               "pnl": round(float(s.pnl_pct), 2) if s.pnl_pct is not None else None, "closed": closed,
               "boundary_mode": "excl_entry_exit", "fallback": fallback}
        if rec != samples["p"].get(key):
            samples["p"][key] = rec
            n += 1
    return n


def _mae_stats(rows):
    mae = [r["mae"] for r in rows if r.get("mae") is not None]
    mfe = [r["mfe"] for r in rows if r.get("mfe") is not None]
    gb = [r["mfe"] - r["pnl"] for r in rows if r.get("mfe") is not None and r.get("pnl") is not None and r.get("closed")]
    return {"count": len(rows), "closed": sum(1 for r in rows if r.get("closed")),
            "avg_mae_pct": _mean(mae), "avg_mfe_pct": _mean(mfe), "avg_giveback_pct": _mean(gb)}


def mae_mfe_summary(samples, ids=None):
    """봇별 평균 MAE · MFE · 고점 반납폭(평균 MFE − 청산 수익률, 청산 건만). ids 를 주면 그 신호만."""
    rows = [(k, v) for k, v in (samples.get("p") or {}).items() if ids is None or k in ids]
    by = {}
    for _, v in rows:
        by.setdefault(v.get("bot"), []).append(v)
    return {"by_bot": {b: {"label": BOT_LABEL.get(b, b), **_mae_stats(v)} for b, v in by.items() if b},
            "total": _mae_stats([v for _, v in rows]),
            "basis": "진입 · 청산 당일 봉 제외 (진입 익일 ~ 청산 전일 일봉 저가 · 고가, 중간 봉 없으면 청산가 · 최신 종가)"}


# ── B3 버린 신호 사후 추적 ─────────────────────────────────────────────────────────
def _update_cancelled(market, data, samples, today):
    """미체결 취소(AiSignal CANCELLED, 최근 SAMPLE_DAYS 일): 신호 가격 대비 신호일 뒤 5 · 20거래일 종가 수익률."""
    S = D["AiSignal"]
    n = 0
    for s in _q(S).filter(S.status == "CANCELLED", S.signal_date >= today - timedelta(days=SAMPLE_DAYS)).all():
        if (s.market or _market(s.ticker)) != market or s.ticker not in data:
            continue
        key = str(s.id)
        cur = samples["d"].get(key) or {}
        if cur.get("r20") is not None:
            continue
        base = float(s.price_at_signal or 0)
        if base <= 0:
            continue
        after = _closes_after(data[s.ticker], s.signal_date)
        rec = {"bot": s.strategy_key, "t": s.ticker, "d": s.signal_date.isoformat(),
               "r5": round((after[4] / base - 1) * 100, 2) if len(after) >= 5 else None,
               "r20": round((after[19] / base - 1) * 100, 2) if len(after) >= 20 else None}
        if rec != cur:
            samples["d"][key] = rec
            n += 1
    return n


def _pnl_group(pnls, total):
    return {"n": total, "closed": len(pnls), "avg_pnl_pct": _mean(pnls),
            "avoided_pct": round(sum(1 for x in pnls if x < 0) / len(pnls) * 100, 1) if pnls else None,
            "status": None if len(pnls) >= MIN_GAP else collecting(len(pnls))}


def dropped_summary(samples, today):
    """계좌 SKIPPED(리스크 · 슬롯) 의 신호 규칙 청산 수익률 재사용 + CANCELLED 5 · 20일 사후 + 기존 갭 보류 (DB · 표본만)."""
    S, P = D["AiSignal"], D.get("BotPosition")
    since = today - timedelta(days=SAMPLE_DAYS)
    risk, slot = {"n": 0, "pnl": []}, {"n": 0, "pnl": []}
    if P is not None:
        skipped = _q(P).filter(P.status == "SKIPPED", P.opened_at >= datetime.combine(since, datetime.min.time())).all()
        ids = [p.signal_id for p in skipped]
        sig = {}
        for i in range(0, len(ids), 500):
            for s in _q(S).filter(S.id.in_(ids[i:i + 500])).all():
                sig[s.id] = s
        for p in skipped:
            g = risk if (p.skip_reason or "").startswith("[리스크]") else slot
            g["n"] += 1
            s = sig.get(p.signal_id)
            if s is not None and s.pnl_pct is not None and s.status in FINAL:
                g["pnl"].append(float(s.pnl_pct))
    cut = since.isoformat()
    canc = [v for v in (samples.get("d") or {}).values() if (v.get("d") or "") >= cut]
    r5 = [v["r5"] for v in canc if v.get("r5") is not None]
    r20 = [v["r20"] for v in canc if v.get("r20") is not None]
    return {"days": SAMPLE_DAYS,
            "skipped_risk": _pnl_group(risk["pnl"], risk["n"]),
            "skipped_slot": _pnl_group(slot["pnl"], slot["n"]),
            "cancelled": {"n": len(canc), "n5": len(r5), "n20": len(r20), "avg5": _mean(r5), "avg20": _mean(r20),
                          "avoided5_pct": round(sum(1 for x in r5 if x < 0) / len(r5) * 100, 1) if r5 else None,
                          "status": None if len(r5) >= MIN_GAP else collecting(len(r5))},
            "basis": "계좌 미체결은 신호 규칙 청산 수익률(이미 추적 중) 재사용 · 취소 신호는 신호 가격 대비 5 · 20거래일 뒤 종가"}


# ── sa-v232 B7: 시장경보 섀도우 (매매 차단 없음 · v2.4 분석용 기록만) ────────────────────────
WARN_SHADOW_KEY = "bot_warning_shadow"


def record_warning_shadow(market, warnings_payload=None, today=None):
    """오늘(KST) 만든 한국 AiSignal 마다 시장경보 매칭 결과를 AiCache bot_warning_shadow(use_mem=False) 에 기록.
    {str(id): {d, t, bot, level, label, warn_as_of}} — 경보 없으면 level/label None. 최근 SAMPLE_DAYS 일만 유지.
    동결 기간이라 매매 판단에는 쓰지 않는다. warnings_payload 가 없으면 kr_warnings 캐시(DB) 를 읽는다 → 기록 건수."""
    if market != "KR":
        return 0
    Sig = D.get("AiSignal")
    if Sig is None or D.get("ai_cache") is None:
        return 0
    if warnings_payload is None:
        import market.kr_warnings as kr_warnings
        warnings_payload = kr_warnings.get_all(D["ai_cache"])
    import market.kr_warnings as kr_warnings
    today = today or datetime.now(KST).date()
    start = datetime.combine(today, datetime.min.time(), KST).astimezone(ZoneInfo("UTC")).replace(tzinfo=None)
    end = start + timedelta(days=1)
    rows = (_q(Sig).filter(Sig.market == "KR", Sig.created_at >= start, Sig.created_at < end).all())
    cur = _cache_get(WARN_SHADOW_KEY) or {}
    if not isinstance(cur, dict):
        cur = {}
    n = 0
    for sig in rows:
        w = kr_warnings.lookup(sig.ticker, warnings_payload) or {}
        cur[str(sig.id)] = {"d": today.isoformat(), "t": sig.ticker, "bot": sig.strategy_key,
                            "level": w.get("level"), "label": w.get("label"),
                            "warn_as_of": (warnings_payload or {}).get("as_of")}
        n += 1
    cut = (today - timedelta(days=SAMPLE_DAYS)).isoformat()
    cur = {k: v for k, v in cur.items() if isinstance(v, dict) and (v.get("d") or "") >= cut}
    _cache_put(WARN_SHADOW_KEY, cur, ttl_days=SAMPLE_DAYS + 30)
    return n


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

# sa-v231 B5: AI Veto 90일 판정 기준 사전 등록 (동결 시작일에 고정 — 측정 도중 기준을 바꾸지 않는다)
VETO_PREREG = {"start_date": "2026-12-12", "end_date": "2027-03-12", "days": 90, "min_paired": 20,
               "keep_hit_min": 55.0, "keep_net_min": 0.0, "sign_p_max": 0.10,
               "drop_hit_max": 45.0, "drop_net_max": -5.0}
VETO_CRITERIA = "유지: ≥20쌍 · 적중 ≥55% · 순절감 >0 · (p<0.10 또는 CI 하한>0) / 폐기 검토: 적중 <45% 또는 순절감 ≤-5%p"


def veto_prereg():
    """사전 등록 기준 (start = D['freeze_start_date'] 또는 2026-12-12, end = start + 90일)."""
    start = freeze_start()
    return {**VETO_PREREG, "start_date": start.isoformat(),
            "end_date": (start + timedelta(days=VETO_PREREG["days"])).isoformat()}


def _binom_sign_test_p(k, n):
    """단측 부호 검정 (H0: p = 0.5) P(X ≥ k), X ~ Binom(n, 0.5). n < 1 이면 None."""
    if n is None or n < 1:
        return None
    k = max(0, int(k))
    return sum(math.comb(n, i) for i in range(k, n + 1)) / (2 ** n)


def prereg_verdict(paired, hit, net, p, ci, pr=None):
    pr = pr or VETO_PREREG
    if paired < pr["min_paired"]:
        return "COLLECTING"
    if (hit is not None and hit >= pr["keep_hit_min"] and net > pr["keep_net_min"]
            and ((p is not None and p < pr["sign_p_max"]) or (ci and ci[0] > 0.0))):
        return "KEEP_TRACK"
    if (hit is not None and hit < pr["drop_hit_max"]) or net <= pr["drop_net_max"] or (ci and ci[1] < 0.0):
        return "DROP_TRACK"
    return "REVIEW_TRACK"


def veto_preregistered(pnls, today):
    """청산 짝의 기준선 수익률 목록 → 사전 등록 판정 객체."""
    pr = veto_prereg()
    start, end = date.fromisoformat(pr["start_date"]), date.fromisoformat(pr["end_date"])
    n = len(pnls)
    saved = [-x for x in pnls]
    k = sum(1 for x in pnls if x < 0)
    hit = round(k / n * 100, 1) if n else None
    net = round(math.fsum(saved), 2)
    p = _binom_sign_test_p(k, n)
    p = round(p, 3) if p is not None else None
    ci = _block_bootstrap_ci(saved, block_len=1, stat=lambda v: math.fsum(v)) if n >= 5 else None
    return {"start_date": pr["start_date"], "end_date": pr["end_date"],
            "elapsed_days": max(0, min(pr["days"], (today - start).days)),
            "remaining_days": max(0, (end - today).days),
            "min_paired": pr["min_paired"], "paired_progress_pct": round(min(100.0, n / pr["min_paired"] * 100), 1),
            "sign_test_p": p, "net_saved_ci_95": ci,
            "verdict_track": prereg_verdict(n, hit, net, p, ci, pr),
            "thresholds": {k2: pr[k2] for k2 in ("keep_hit_min", "keep_net_min", "sign_p_max", "drop_hit_max", "drop_net_max")},
            "criteria_summary": VETO_CRITERIA}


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
            "items": items, "basis": "기준선 정량 배치 신호 청산 수익률 (수수료 반영) — 장중 돌파 제외 · 청산 건만 지표",
            "preregistered": _safe_prereg(pnls, today)}


def _safe_prereg(pnls, today):
    try:
        return veto_preregistered(pnls, today)
    except Exception as e:
        log(f"Veto 사전 등록 판정 실패: {e}")
        return None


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
    try:                                                 # sa-v231 B4: 이번 기간 청산 신호의 보유 중 MAE · MFE · 반납폭
        mae = mae_mfe_summary(_cache_get(SAMPLE_KEY) or {}, ids={str(s.id) for s in rows})["by_bot"]
    except Exception:
        mae = {}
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
            "by_bot": {k: {"label": BOT_LABEL.get(k, k), "n": v["n"], "win_rate": round(v["wins"] / v["n"] * 100, 1),
                           **_pm_mae(mae.get(k))}
                       for k, v in by_bot.items()},
            "weak": items[:3]}


def _pm_mae(m):
    m = m or {}
    return {"avg_mae_pct": m.get("avg_mae_pct"), "avg_mfe_pct": m.get("avg_mfe_pct"),
            "avg_giveback_pct": m.get("avg_giveback_pct"), "mae_count": m.get("count", 0)}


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
            sent += int(bool(D["notify_user"](uid, "bot_weekly", title, body, "/ai-bots?tab=lab", tag=f"bot-weekly-{week}")))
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
