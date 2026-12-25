"""추세 셋업 장 마감 알림 (sa-v272): 신규 '진입 적기' 요약 · 보유/관심종목 '꺾임 직전' · '이탈 임박' 경고.

흐름 (장 마감 배치 1번에 시장별 1회)
  ① prepare_events — bot_engine._RUN_LOCK 안(app._on_batch_features)에서 동기로 돈다. 방금 확정된 trend_setups 행의
     배지를 직전 배치 배지(AiCache trend_alert_prev:{시장})와 비교하고 스냅샷만 바꾼다. DB 만 쓰고 발송은 하지 않는다.
  ② dispatch_events — app._BG_EXEC 백그라운드. ① 이 만든 순수 dict 만 받아 인앱 저장 · 웹 푸시를 보낸다.

배지는 확정 종가로만 판정한다. 카드의 보조 배지(진입 적기 · 꺾임 직전)는 sa-v284 에서 없어졌고 규칙은 이 파일에만 남아 있다.
외부 시세 호출 0 · 새 스레드 0. app.py 와 순환 import 를 피하려고 필요한 것은 init(deps) 로 받는다.
중복 방지는 stock_alert_logs (user_id, dedup_key) 유니크 — 이력을 먼저 커밋한 쪽만 보낸다 (stock_alerts.claim).
"""
from __future__ import annotations

import re
import time
from datetime import date, timedelta

from screening.trend_setups import EARLY_MAX, PERFECT_MA20_MAX

D = {}
EPS = 1e-9                      # 1.05 - 1 = 0.0500…044 같은 부동소수점 오차만 흡수 (표시용 반올림 아님)
WARN_GAP, ENTRY_GAP = 2.5, 5.0  # 20일선 여유 %: 이하면 꺾임 직전 · 이하면 진입 적기
ENTRY_DAYS = 5                  # 추세 시작 D+5 이내면 진입 적기
WARN_MFE, WARN_DD = 15.0, -0.07 # 최고 +15% 뒤 고점 대비 -7% 이상 하락이면 꺾임 직전
RANK_MAX = 15                   # 요약 대상 강세(RS) 순위
DIGEST_MAX = 5                  # 요약 본문에 이름을 적는 종목 수
COOLDOWN_DAYS = 5               # 달력 일수 — 요약 재등장 · 같은 종목 같은 경고
BUNDLE_AT = 4                   # 한 사용자의 경고 푸시가 이만큼 이상이면 1건으로 묶음
SNAP_TTL = 30 * 86400
MARKET_KO = {"KR": "한국", "US": "미국"}
KIND_KO = {"trend_warn": "꺾임 직전", "trend_exit": "이탈 임박"}


def init(deps):
    D.update(deps)


def log(msg):
    try:
        D["app"].logger.info(f"[TREND-ALERT] {msg}")
    except Exception:
        print(f"[TREND-ALERT] {msg}", flush=True)


# ── 배지 (확정 종가 · 순수 계산) ──────────────────────────────────────────────────
def ma20_gap(row):
    """확정 종가의 20일선 여유 % (반올림 없음). 값이 없으면 None."""
    p, m = row.price, row.ma20
    return (p / m - 1) * 100 if p and m and p > 0 and m > 0 else None


def peak_drawdown(row):
    """추세 최고가 대비 하락 비율 (-0.07 = -7%). 최고 수익률이 +15% 를 넘지 않았으면 None."""
    mfe, ret = row.trend_mfe_pct, row.trend_ret_pct
    if mfe is None or ret is None or mfe < WARN_MFE:
        return None
    return (1 + ret / 100) / (1 + mfe / 100) - 1


def evaluate_badge(row):
    """'exit'(이탈 임박) · 'warn'(꺾임 직전) · 'entry'(진입 적기) · None."""
    if row.trend_state == "turning_down":
        return "exit"
    if row.trend_state != "uptrend":
        return None
    gap, dd = ma20_gap(row), peak_drawdown(row)
    if (gap is not None and gap <= WARN_GAP + EPS) or (dd is not None and dd <= WARN_DD + EPS):
        return "warn"
    if (row.trend_days is not None and row.trend_days <= ENTRY_DAYS) or (gap is not None and gap <= ENTRY_GAP + EPS):
        return "entry"
    return None


def is_close_overheated(row):
    """마감 과열: 당일 +6% 초과 또는 20일선 이격 +10% 이상 (추세 셋업 화면의 과열 기준과 같은 상수)."""
    gap = ma20_gap(row)
    return bool((row.change_pct is not None and row.change_pct > EARLY_MAX)
                or (gap is not None and gap >= PERFECT_MA20_MAX - EPS))


# ── ① 전이 비교 · 스냅샷 (_RUN_LOCK 안, 발송 없음) ──────────────────────────────────
def _iso(d):
    return d.isoformat()[:10] if isinstance(d, date) else (str(d)[:10] if d else None)


def _within_cooldown(prev_iso, base_iso):
    try:
        return (date.fromisoformat(base_iso) - date.fromisoformat(prev_iso)).days <= COOLDOWN_DAYS
    except (TypeError, ValueError):
        return False


def prepare_events(market, curr_rows, base_date):
    """이번 배치 확정 행 → 보낼 내용(순수 dict) 또는 None. 스냅샷은 항상 이 안에서 갱신한다.
    · 최초 1회(스냅샷 없음)는 기준만 저장 · 같은 날(또는 더 과거 일봉) 재실행은 기존 스냅샷을 그대로 두고 발송하지 않는다.
    · 오늘 일봉을 못 받은 종목은 판정하지 않고 직전 배지를 이어 둔다 → 다음 배치에서 전이를 놓치지 않는다."""
    base = _iso(base_date)
    today_rows = [r for r in curr_rows if base and _iso(r.base_date) == base]
    if not today_rows:
        return None
    cache, key = D["ai_cache"], f"trend_alert_prev:{market}"
    hit = cache.get(key, use_mem=False)
    prev = hit[0] if hit else None
    if prev is not None and str(prev.get("base_date") or "") >= base:
        return None
    badges = {r.ticker: evaluate_badge(r) for r in today_rows}
    before = (prev or {}).get("items") or {}
    entered = {t: d for t, d in ((prev or {}).get("entered") or {}).items() if _within_cooldown(d, base)}
    events = None
    if prev is not None:
        fresh = [r for r in today_rows if badges[r.ticker] == "entry" and before.get(r.ticker) != "entry"
                 and r.rs_rank is not None and r.rs_rank <= RANK_MAX and r.ticker not in entered and not is_close_overheated(r)]
        if fresh:
            ctx = D["context_enrich"](market, [r.ticker for r in fresh], D["market_today"](market)) or {}
            fresh = [r for r in fresh if r.ticker not in (ctx.get("earn") or {})]      # 실적 D-3 ~ D+1
        fresh.sort(key=lambda r: r.rs_rank)
        entered.update({r.ticker: base for r in fresh})
        warned = [r for r in today_rows if badges[r.ticker] in ("warn", "exit") and before.get(r.ticker) != badges[r.ticker]]
        warned.sort(key=lambda r: (badges[r.ticker] != "exit", r.rs_rank is None, r.rs_rank or 0, r.ticker))
        if fresh or warned:
            events = {"market": market, "base_date": base, "below_ma120": _below_ma120(market),
                      "entries": [{"ticker": r.ticker, "name": r.name, "rs_rank": r.rs_rank} for r in fresh],
                      "warns": [{"ticker": r.ticker, "name": r.name, "rule_type": f"trend_{badges[r.ticker]}", "price": r.price,
                                 "ma20": r.ma20, "gap": ma20_gap(r), "mfe": r.trend_mfe_pct, "dd": peak_drawdown(r),
                                 "note": r.trend_note} for r in warned]}
    cache.put(key, None, "trend_alert_prev", {"base_date": base, "items": {**before, **badges}, "entered": entered},
              ttl_seconds=SNAP_TTL, use_mem=False)
    return events


def _below_ma120(market):
    """지수가 120일선 아래로 확인됐을 때만 True (모르면 False)."""
    try:
        return (D["regime_of"](market) or {}).get("above_ma120") is False
    except Exception as e:
        log(f"{market} 국면 조회 실패: {e}")
        return False


# ── 문구 ──────────────────────────────────────────────────────────────────────
def _code(ticker):
    return ticker.split(".")[0] if D["stock_alerts"].is_kr(ticker) else ticker


def _who(e):
    code = _code(e["ticker"])
    return f"{e['name']} ({code})" if e.get("name") and e["name"].upper() not in (code.upper(), e["ticker"].upper()) else code


def _md(base):
    return f"{int(base[5:7])}/{int(base[8:10])}"


def digest_text(events):
    """요약 1통 (제목, 본문): 강세 순 최대 5종목 + '외 N종목'. 한국은 종목명 · 미국은 티커."""
    es, m = events["entries"], events["market"]
    names = [(e.get("name") or _code(e["ticker"])) if m == "KR" else e["ticker"] for e in es[:DIGEST_MAX]]
    more = f" 외 {len(es) - DIGEST_MAX}종목" if len(es) > DIGEST_MAX else ""
    low = " (지수 120일선 아래 · 진입 보류 주의)" if events.get("below_ma120") else ""
    return (f"추세 진입 적기 · {MARKET_KO.get(m, m)} {len(es)}종목",
            f"{_md(events['base_date'])} 마감 · 강세 순 {' · '.join(names)}{more}{low}")


def _rs_word(s):
    """trend_note 의 RS 표기를 화면 용어(강세 N위)로 — screener.js trRsWord 와 같은 치환."""
    return re.sub(r"#(\d+)", r"\1위", re.sub(r"RS\s*#(\d+)", r"강세 \1위", s or "")).replace("RS", "강세")


def warn_text(e, base):
    """경고 1건 (제목, 본문)."""
    px = D["stock_alerts"].fmt_px
    gap = f"20일선 여유 {e['gap']:+.1f}%" if e.get("gap") is not None else ""
    if e["rule_type"] == "trend_exit":
        why = [_rs_word(e.get("note")) or "이탈 조건 충족", gap.replace(" 여유", " 대비")]
        tail = ""
    else:
        near = e.get("gap") is not None and e["gap"] <= WARN_GAP + EPS
        dd = e.get("dd")
        why = [gap if near else "", f"최고 +{e['mfe']:.1f}% 뒤 고점 대비 {dd * 100:.1f}%" if dd is not None and dd <= WARN_DD + EPS else ""]
        tail = " — 매도선(20일선) 또는 트레일링 이탈에 가까워요"
    return (f"추세 {KIND_KO[e['rule_type']]} · {_who(e)}",
            " · ".join(x for x in [f"{_md(base)} 종가 {px(e.get('price'), e['ticker'])}", *why] if x) + tail)


# ── ② 발송 (백그라운드) ─────────────────────────────────────────────────────────
def _save_inapp(user_id, kind, title, body, link):
    db = D["db"]
    db.session.add(D["Notification"](user_id=user_id, kind=kind, title=title[:200], body=body[:500], link=link[:300], signal_id=None))
    db.session.commit()


def _push(user_id, title, body, url, tag, st):
    wp = D.get("webpush")
    if not wp or not wp.enabled():
        return
    r = wp.send_to_user(user_id, {"title": title, "body": body[:180], "url": url, "tag": tag}) or {}
    st["push"] += r.get("sent", 0)
    st["failed"] += r.get("failed", 0)


def _subscribers(column):
    """추세 알림을 켠 사용자 (봇 신호 마스터 스위치 enabled 와 무관)."""
    Sub = D["UserSignalSubscription"]
    return sorted({s.user_id for s in Sub.query.filter(getattr(Sub, column).is_(True)).all()})


def _guard(st, what, fn, *args):
    """한 사용자의 실패가 다른 사용자 발송을 막지 않게."""
    try:
        fn(*args)
    except Exception as e:
        D["db"].session.rollback()
        st["failed"] += 1
        log(f"{what} 실패: {e}")


def _send_digest(uid, events, st):
    m, base = events["market"], events["base_date"]
    title, body = digest_text(events)
    if not D["stock_alerts"].claim(uid, m, "trend_entry_digest", f"trend_entry:{m}:{base}", title, body):
        st["dup"] += 1
        return
    link = f"/screener?tab=trends&market={m}&pick=all&sort=rs"      # 기본 목록(60점↑ 흑자)에 없는 종목도 보이게, 본문과 같은 강세 순
    _save_inapp(uid, "trend_entry", title, body, link)
    st["digest"] += 1
    _push(uid, title, body, link, f"trend-entry-{m}", st)


def _user_tickers(uids):
    """{user_id: {티커}} — 실제 보유 + 모의투자 보유 + 관심종목."""
    out = {}
    for M in (D["Holding"], D["PaperHolding"], D["WatchlistItem"]):
        for uid, t in M.query.with_entities(M.user_id, M.ticker).filter(M.user_id.in_(uids)).all():
            if t:
                out.setdefault(uid, set()).add(t.strip().upper())
    return out


def _match_key(ticker, market):
    return ticker.upper()[:6] if market == "KR" else ticker.upper()      # 한국은 .KS/.KQ 표기가 달라도 6자리 코드로


def _send_warns(uid, mine, events, st):
    A, base = D["stock_alerts"], events["base_date"]
    keys = {_match_key(t, events["market"]) for t in mine}
    sent = []
    for e in events["warns"]:
        tk, rt = e["ticker"], e["rule_type"]                             # 링크 · 이력은 항상 TrendSetup 쪽 티커
        if _match_key(tk, events["market"]) not in keys:
            continue
        if A.in_cooldown(uid, tk, rt, span=timedelta(days=COOLDOWN_DAYS)):
            st["cooldown"] += 1
            continue
        title, body = warn_text(e, base)
        if not A.claim(uid, tk, rt, f"{rt}:{tk}:{base}", title, body):
            st["dup"] += 1
            continue
        _guard(st, f"인앱 저장 user={uid} {tk}", _save_inapp, uid, rt, title, body, f"/stock/{tk}")
        st[rt] += 1
        sent.append((e, title, body))
    if len(sent) >= BUNDLE_AT:
        _push(uid, f"추세 경고 {len(sent)}건", " · ".join(_who(e) for e, _, _ in sent), "/screener?tab=trends&pick=all", "trend-warn-batch", st)
    else:
        for e, title, body in sent:
            _push(uid, title, body, f"/stock/{e['ticker']}", f"{e['rule_type']}-{e['ticker']}", st)


def dispatch_events(events):
    """백그라운드 발송. 예외는 밖으로 내지 않는다. → 건수 요약."""
    st = {"digest": 0, "trend_warn": 0, "trend_exit": 0, "cooldown": 0, "dup": 0, "failed": 0, "push": 0}
    t0 = time.time()
    with D["app"].app_context():
        try:
            if events.get("entries"):
                for uid in _subscribers("trend_entry_alerts"):
                    _guard(st, f"요약 user={uid}", _send_digest, uid, events, st)
            if events.get("warns"):
                uids = _subscribers("trend_exit_alerts")
                for uid, mine in sorted(_user_tickers(uids).items()) if uids else ():
                    _guard(st, f"경고 user={uid}", _send_warns, uid, mine, events, st)
        except Exception as e:
            D["db"].session.rollback()
            st["failed"] += 1
            log(f"발송 실패: {e}")
        finally:
            D["db"].session.remove()
    log(f"{events.get('market')} {events.get('base_date')} 요약 {st['digest']}명 · 꺾임 {st['trend_warn']} · 이탈 {st['trend_exit']} · "
        f"쿨다운 {st['cooldown']} · 중복 {st['dup']} · 실패 {st['failed']} · 푸시 {st['push']} ({time.time() - t0:.1f}s)")
    return st
