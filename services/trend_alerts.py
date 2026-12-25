"""추세 셋업 장 마감 알림 (sa-v272 · 기준은 sa-v285 부터 추세 탭과 같은 50일선): '막 진입' 요약 · 보유/관심종목 '50일선 이탈'.

흐름 (장 마감 배치 1번에 시장별 1회)
  ① prepare_events — bot_engine._RUN_LOCK 안(app._on_batch_features)에서 동기로 돈다. 방금 확정된 trend_setups 행의
     배지를 직전 배치 배지(AiCache trend_alert_ma50:{시장})와 비교하고 스냅샷만 바꾼다. DB 만 쓰고 발송은 하지 않는다.
  ② dispatch_events — app._BG_EXEC 백그라운드. ① 이 만든 순수 dict 만 받아 인앱 저장 · 웹 푸시를 보낸다.

배지는 추세 탭이 쓰는 저장값(trend_setups view_state · view_since)으로만 판정한다 — 화면의 '막 진입' · '꺾임'과 늘 같다.
외부 시세 호출 0 · 새 스레드 0. app.py 와 순환 import 를 피하려고 필요한 것은 init(deps) 로 받는다.
중복 방지는 stock_alert_logs (user_id, dedup_key) 유니크 — 이력을 먼저 커밋한 쪽만 보낸다 (stock_alerts.claim).
"""
from __future__ import annotations

import time
from datetime import date, timedelta

from screening.trend_setups import EARLY_MAX, PERFECT_MA20_MAX, VALID_SCORE, is_view_new

D = {}
EPS = 1e-9                      # 1.05 - 1 = 0.0500…044 같은 부동소수점 오차만 흡수 (표시용 반올림 아님)
RANK_MAX = 15                   # 요약 대상 강세(RS) 순위
DIGEST_MAX = 5                  # 요약 본문에 이름을 적는 종목 수
COOLDOWN_DAYS = 5               # 달력 일수 — 요약 재등장 · 같은 종목 이탈 알림
BUNDLE_AT = 4                   # 한 사용자의 이탈 푸시가 이만큼 이상이면 1건으로 묶음
SNAP_TTL = 30 * 86400
# 배지 기준이 바뀌면 이 이름을 바꾼다: 저장본이 없는 첫 배치는 기준만 저장하므로 옛 배지와 비교해 알림이 쏟아지지 않는다
SNAP_KEY = "trend_alert_ma50:"
MARKET_KO = {"KR": "한국", "US": "미국"}


def init(deps):
    D.update(deps)


def log(msg):
    try:
        D["app"].logger.info(f"[TREND-ALERT] {msg}")
    except Exception:
        print(f"[TREND-ALERT] {msg}", flush=True)


# ── 배지 (확정 종가 · 순수 계산) ──────────────────────────────────────────────────
def _gap(price, ma):
    """이동평균 대비 확정 종가의 위치 % (반올림 없음). 값이 없으면 None."""
    return (price / ma - 1) * 100 if price and ma and price > 0 and ma > 0 else None


def evaluate_badge(row, profit=None):
    """'exit'(50일선 아래로 꺾임) · 'entry'(막 진입 + 60점↑ + 흑자 — 추세 탭 기본 목록의 '막 진입' 칸과 같은 조건) · None."""
    if row.view_state == "broken":
        return "exit"
    if is_view_new(row) and (row.total_score or 0) >= VALID_SCORE and profit is True:
        return "entry"
    return None


def is_close_overheated(row):
    """마감 과열: 당일 +6% 초과 또는 20일선 이격 +10% 이상 (추세 셋업 화면의 과열 기준과 같은 상수)."""
    gap = _gap(row.price, row.ma20)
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
    cache, key = D["ai_cache"], SNAP_KEY + market
    hit = cache.get(key, use_mem=False)
    prev = hit[0] if hit else None
    if prev is not None and str(prev.get("base_date") or "") >= base:
        return None
    new = [r.ticker for r in today_rows if is_view_new(r) and (r.total_score or 0) >= VALID_SCORE]
    ctx = (D["context_enrich"](market, new, D["market_today"](market)) or {}) if new else {}     # 흑자 여부 · 실적일 (DB 만)
    profit = ctx.get("profit") or {}
    badges = {r.ticker: evaluate_badge(r, profit.get(r.ticker)) for r in today_rows}
    before = (prev or {}).get("items") or {}
    entered = {t: d for t, d in ((prev or {}).get("entered") or {}).items() if _within_cooldown(d, base)}
    events = None
    if prev is not None:
        fresh = [r for r in today_rows if badges[r.ticker] == "entry" and before.get(r.ticker) != "entry"
                 and r.rs_rank is not None and r.rs_rank <= RANK_MAX and r.ticker not in entered and not is_close_overheated(r)
                 and r.ticker not in (ctx.get("earn") or {})]                          # 실적 D-3 ~ D+1 제외
        fresh.sort(key=lambda r: r.rs_rank)
        entered.update({r.ticker: base for r in fresh})
        broken = [r for r in today_rows if badges[r.ticker] == "exit" and before.get(r.ticker) != "exit"]
        broken.sort(key=lambda r: (r.rs_rank is None, r.rs_rank or 0, r.ticker))
        if fresh or broken:
            events = {"market": market, "base_date": base, "below_ma120": _below_ma120(market),
                      "entries": [{"ticker": r.ticker, "name": r.name, "rs_rank": r.rs_rank} for r in fresh],
                      "exits": [{"ticker": r.ticker, "name": r.name, "price": r.price, "gap": _gap(r.price, r.ma50),
                                 "since": _iso(r.view_since), "mfe": r.view_mfe_pct} for r in broken]}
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
    return (f"추세 막 진입 · {MARKET_KO.get(m, m)} {len(es)}종목",
            f"{_md(events['base_date'])} 마감 · 강세 순 {' · '.join(names)}{more}{low}")


def exit_text(e, base):
    """50일선 이탈 1건 (제목, 본문)."""
    gap, since, mfe = e.get("gap"), e.get("since"), e.get("mfe")
    bits = [f"{_md(base)} 종가 {D['stock_alerts'].fmt_px(e.get('price'), e['ticker'])}",
            f"매도선(50일선) 대비 {gap:+.1f}%" if gap is not None else "매도선(50일선) 아래",
            f"{_md(since)} 시작한 추세 · 최고 {mfe:+.1f}%" if since and mfe is not None else ""]
    return f"추세 50일선 이탈 · {_who(e)}", " · ".join(x for x in bits if x)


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
    link = f"/screener?tab=trends&market={m}&state=new&sort=rs"     # 막 진입 칸 · 본문과 같은 강세 순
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


def _send_exits(uid, mine, events, st):
    A, base, kind = D["stock_alerts"], events["base_date"], "trend_exit"
    keys = {_match_key(t, events["market"]) for t in mine}
    sent = []
    for e in events["exits"]:
        tk = e["ticker"]                                                 # 링크 · 이력은 항상 TrendSetup 쪽 티커
        if _match_key(tk, events["market"]) not in keys:
            continue
        if A.in_cooldown(uid, tk, kind, span=timedelta(days=COOLDOWN_DAYS)):
            st["cooldown"] += 1
            continue
        title, body = exit_text(e, base)
        if not A.claim(uid, tk, kind, f"{kind}:{tk}:{base}", title, body):
            st["dup"] += 1
            continue
        _guard(st, f"인앱 저장 user={uid} {tk}", _save_inapp, uid, kind, title, body, f"/stock/{tk}")
        st["exit"] += 1
        sent.append((e, title, body))
    if len(sent) >= BUNDLE_AT:                                           # 60점 미만 · 적자 종목도 보이게 모두 보기로
        _push(uid, f"추세 50일선 이탈 {len(sent)}건", " · ".join(_who(e) for e, _, _ in sent),
              "/screener?tab=trends&pick=all&state=broken", "trend-exit-batch", st)
    else:
        for e, title, body in sent:
            _push(uid, title, body, f"/stock/{e['ticker']}", f"{kind}-{e['ticker']}", st)


def dispatch_events(events):
    """백그라운드 발송. 예외는 밖으로 내지 않는다. → 건수 요약."""
    st = {"digest": 0, "exit": 0, "cooldown": 0, "dup": 0, "failed": 0, "push": 0}
    t0 = time.time()
    with D["app"].app_context():
        try:
            if events.get("entries"):
                for uid in _subscribers("trend_entry_alerts"):
                    _guard(st, f"요약 user={uid}", _send_digest, uid, events, st)
            if events.get("exits"):
                uids = _subscribers("trend_exit_alerts")
                for uid, mine in sorted(_user_tickers(uids).items()) if uids else ():
                    _guard(st, f"이탈 user={uid}", _send_exits, uid, mine, events, st)
        except Exception as e:
            D["db"].session.rollback()
            st["failed"] += 1
            log(f"발송 실패: {e}")
        finally:
            D["db"].session.remove()
    log(f"{events.get('market')} {events.get('base_date')} 요약 {st['digest']}명 · 이탈 {st['exit']} · "
        f"쿨다운 {st['cooldown']} · 중복 {st['dup']} · 실패 {st['failed']} · 푸시 {st['push']} ({time.time() - t0:.1f}s)")
    return st
