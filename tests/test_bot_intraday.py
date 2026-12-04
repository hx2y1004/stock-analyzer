"""⚡ 공격형 장중 돌파 2-Track · 눌림목 재진입 단위 테스트 (네트워크 없음).

  1) 과열 종목 → 바로 SKIPPED_GAP 아님, _PULLBACK_WATCH 등록 → 눌림(-2%) 후 반등(+0.7%) → 35% 비중 · 타이트 손절로 체결
  2) 같은 live_at(중복 틱)이 반복되면 눌림 · 반등으로 오인하지 않음
  3) 같은 섹터 · 같은 테마 두 번째 장중 진입 차단 (당일 +8% 초과 진입은 35%)
  4) 진입 시간 창이 끝나면 미체결 감시 종목만 하루 1건 SKIPPED_GAP
  5) Track B 주도 섹터 · 테마 모멘텀 후보 선별 (+3~9% · 거래량 1.3배 · 20일 수익률 > -15%) → 진입 evidence track
     · 시세는 섹터맵 전체 스냅샷: trend_setups 에 없는 급등주도 포착 · run() 통과(당일 누적 거래대금 폴백) · 전일 스냅샷이면 []
     · 조정 후 반등(주도 섹터 · 20일 -7.5% · +5.4% · 1.4배) → 통과 · 비중 0.35 · rebound_entry
     · 20일 -20% 폭락 역배열은 계속 제외 · 당일 +7.5% 는 돌파선 1.03 기준으로 장중 추격 가드 통과

로컬 DB(instance/portfolio.db)에 'ZZI' 시험 행을 만들었다가 끝나면 지운다. AI · 알림 · 계좌 동기화는 가짜.
실행:  python tests/test_bot_intraday.py      (저장소 루트에서 · pytest 도 가능)
"""
import json
import os
import sys
from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for k in ("BOT_SCHEDULER", "SECTORMAP_SCHEDULER", "SCREENER_SCHEDULER", "TRENDS_SCHEDULER"):
    os.environ.setdefault(k, "0")
os.environ.setdefault("DISCLOSURES_ENABLED", "0")
os.environ.setdefault("FLASK_SECRET_KEY", "test-only-key")

passed = failed = 0


def check(cond, msg):
    global passed, failed
    if cond:
        passed += 1
        print("✓", msg)
    else:
        failed += 1
        print("✗", msg)


import app as A
import bots.bot_engine as BE
import bots.bot_intraday as BI
import bots.bot_risk as BR
import market.market_regime as MR
import market.sector_map as SM

KST = ZoneInfo("Asia/Seoul")
NOW = datetime(2026, 12, 2, 10, 0, tzinfo=KST)
TODAY = NOW.date()
KST_DAY = datetime.now(KST).date()
S, AS, TS, P, SN = A.AiSignal, A.AiStockAssessment, A.TrendSetup, A.BotPosition, A.ScreenerSnapshot
L = [datetime(2026, 12, 2, 1, 0) + timedelta(minutes=15 * i) for i in range(8)]   # 새 시세 틱 시각 (UTC)

# ── 순수 함수 ─────────────────────────────────────────────────────────────────────
w0 = {"peak_price": 110.0, "min_after_peak": 110.0, "last_live_at": L[1], "pivot": 101.0, "ref_price": 100.0}
check(BI.watch_update(dict(w0), 107.8, L[1]) is False, "watch_update: 같은 live_at → 갱신 안 함")
w1 = dict(w0)
check(BI.watch_update(w1, 107.8, L[2]) and w1["min_after_peak"] == 107.8 and w1["peak_price"] == 110.0, "새 틱 하락 → 눌림 저점만 갱신")
check(BI.watch_update(w1, 111.0, L[3]) and w1["peak_price"] == 111.0 and w1["min_after_peak"] == 111.0, "새 고점 → 고점 · 저점 리셋")
k_, info = BI.pullback_trigger({"peak_price": 110.0, "min_after_peak": 107.8, "pivot": 101.0, "ref_price": 100.0}, 108.56)
check(k_ == "strong" and info["pullback_pct"] == -2.0 and 0.6 <= info["rebound_pct"] < 0.8, f"강세 갭업 눌림 재돌파: -2% 눌림 · +0.7% 반등 ({k_}, {info})")
check(BI.pullback_trigger({"peak_price": 110.0, "min_after_peak": 107.8, "pivot": 101.0, "ref_price": 100.0}, 108.3)[0] is None,
      "반등 +0.46% < 0.6% → 아직")
check(BI.pullback_trigger({"peak_price": 110.0, "min_after_peak": 104.0, "pivot": 99.0, "ref_price": 100.0}, 105.0)[0] is None
      and BI.pullback_trigger({"peak_price": 110.0, "min_after_peak": 104.0, "pivot": 99.0, "ref_price": 100.0}, 106.5)[0] is None,
      "고점 대비 -5.5% 깊은 눌림은 강세 재돌파 아님 · 정상 구간(돌파선 +5%) 밖이면 진입 안 함")
check(BI.pullback_trigger({"peak_price": 107.0, "min_after_peak": 104.0, "pivot": 101.0, "ref_price": 100.0}, 104.5)[0] == "normal",
      "정상 구간 복귀: 돌파선 +3.5% · 전일 +4.5% · 저점 +0.48% → 진입")
check(BI.pullback_trigger({"peak_price": 118.0, "min_after_peak": 115.0, "pivot": 110.0, "ref_price": 100.0}, 116.0)[0] is None,
      "전일 +16% (>15%) → 강세 재돌파도 안 함")
check(BI.entry_size(BI.MODE_PULLBACK, 0.03) == 0.35 and BI.entry_size(BI.MODE_BREAKOUT, 0.085) == 0.35
      and BI.entry_size(BI.MODE_BREAKOUT, 0.05) == 0.5 and BI.entry_size(BI.MODE_BREAKOUT, None) == 0.5
      and BI.entry_size(BI.MODE_BREAKOUT, 0.054, rebound=True) == 0.35,
      "비중: 눌림 재돌파 · 당일 +8% 초과 · Track B 반등 초입 0.35, 그 밖 0.5")
check(BI.TB_VOL_MIN == 1.3 and BI.TB_PIVOT_MULT == 1.03 and BI.TB_RET20_MIN == -15.0, "Track B 기준: 거래량 1.3배 · 돌파선 전일 +3% · 20일 -15% 초과")
sm = lambda ev: BI.size_mult(SimpleNamespace(evidence_json=json.dumps(ev)))
check(sm({"entry_source": "intraday_breakout", "size_mult": 0.35}) == 0.35 and sm({"entry_source": "intraday_breakout"}) == 0.5
      and sm({"entry_source": "intraday_breakout", "size_mult": 7}) == 0.5 and sm({"path": "momentum"}) == 1.0,
      "size_mult(sig): evidence_json.size_mult 우선 · 없거나 이상하면 0.5 · 장중 아님 1.0")


class NoNet:
    """소켓 connect 를 막고 시도를 기록 (외부 호출 0 확인용)."""
    def __enter__(self):
        import socket
        self._s = socket
        self.calls, self._o = [], socket.socket.connect
        socket.socket.connect = lambda s_, a_, _c=self.calls: (_c.append(a_), (_ for _ in ()).throw(OSError("no net")))[1]
        return self

    def __exit__(self, *a_):
        self._s.socket.connect = self._o


def cleanup():
    BI._PULLBACK_WATCH.clear()
    ids = [s.id for s in S.query.filter(S.ticker.like("ZZI%")).all()]
    if ids:
        P.query.filter(P.signal_id.in_(ids)).delete(synchronize_session=False)
    for M in (S, AS, TS, SN):
        M.query.filter(M.ticker.like("ZZI%")).delete(synchronize_session=False)
    A.db.session.commit()


def cand(t, price, prev, pivot, **kw):
    return dict({"ticker": t, "name": t, "prev_close": prev, "price": price, "pivot": pivot, "pivot_kind": "20일 고점",
                 "avg_volume20": 50_000_000, "total_score": 70, "fund_score": 60, "change_pct": round((price / prev - 1) * 100, 2),
                 "breakout_at": None, "live_at": L[0]}, **kw)


def ev_of(sig):
    return json.loads(sig.evidence_json) if sig and sig.evidence_json else {}


with A.app.app_context():
    A.db.create_all()
    BE.seed_strategies()
    cleanup()
    saved = {k_: getattr(BE, k_) for k_ in ("_budget_used", "_budget_add", "_ai_pace", "_news_for")}
    saved_d = {k_: BE.D.get(k_) for k_ in ("ai_json", "notify", "sync", "snapshot", "macro_cached", "snapshot_earnings", "earnings_peek",
                                           "recent_disclosures", "krx_prev")}
    saved_get, saved_themes_for = SM.get, MR.themes_for
    uni = MR._universe()[0]
    cap_key = BI._cap_key("KR", TODAY)
    had_cap = A.AiCache.query.filter_by(cache_key=cap_key).first()
    had_cap_payload = had_cap.payload_json if had_cap else None
    AI_OUT = {"confidence": 90, "verdict": "pass", "catalyst": True, "fatal_risk": False, "structural_risk": False, "summary": "돌파 호재"}
    try:
        BE._budget_used = lambda day: 0
        BE._budget_add = lambda day, n=1: None
        BE._ai_pace = lambda: None
        BE._news_for = lambda t: []
        BE.D.update(ai_json=lambda sysm, user, **kw: dict(AI_OUT), notify=lambda new, closed: 0,
                    sync=lambda px: {"bought": 0}, snapshot=lambda px: None, macro_cached=lambda m: None,
                    snapshot_earnings=lambda ts: {}, earnings_peek=lambda t: None, recent_disclosures=lambda t: [],
                    krx_prev=lambda t: None)
        SM.get = lambda m: None
        MR.themes_for = lambda m: []
        BE.D["ai_cache"].put(cap_key, None, "bot_ai_budget", {"n": 0}, None, 3 * 86400, use_mem=False)

        def run(cs, quotes=None, now=NOW):
            return BI.run("KR", now=now, cands=cs, macro=None, quotes=quotes if quotes is not None else {})

        def q(t, price, la):
            return {t: {"price": price, "live_at": la, "change_pct": None}}

        # ── 1) 과열 → 감시 → 눌림 -2% → 반등 +0.7% → 35% · 타이트 손절 체결 ──
        T1 = "ZZIA.KS"
        r = run([cand(T1, 108.0, 100.0, 101.0)])                                 # 돌파선 +6.9% → 과열
        check(r["entered"] == [] and r["watching"] == [T1] and S.query.filter_by(ticker=T1).first() is None,
              "과열(돌파선 +6.9%) → 바로 SKIPPED_GAP 기록 대신 눌림목 감시 등록")
        r = run([cand(T1, 110.0, 100.0, 101.0)], q(T1, 110.0, L[1]))             # 새 고점
        w = BI._PULLBACK_WATCH[("KR", T1)]
        check(r["entered"] == [] and w["peak_price"] == 110.0 and w["min_after_peak"] == 110.0, "새 틱 110 → 고점 갱신 · 진입 없음")
        r = run([cand(T1, 107.8, 100.0, 101.0)], q(T1, 107.8, L[2]))             # 고점 대비 -2%
        check(r["entered"] == [] and w["min_after_peak"] == 107.8 and "눌림목 감시 중" in r["rejected"].get(T1, ""),
              f"눌림 -2% 틱 → 아직 진입 안 함 ({r['rejected'].get(T1)})")
        r = run([cand(T1, 108.56, 100.0, 101.0)], q(T1, 108.56, L[3]))           # 저점 대비 +0.7%
        sig = S.query.filter_by(ticker=T1).first()
        ev = ev_of(sig)
        check(r["entered"] == [T1] and r["pullback_entered"] == [T1] and sig and sig.status == "ACTIVE" and sig.fill_price == 108.56,
              f"반등 +0.7% → 눌림 재돌파 진입 ({r['rejected'].get(T1)})")
        check(ev.get("entry_mode") == "intraday_pullback" and ev.get("size_mult") == 0.35 and BI.size_mult(sig) == 0.35
              and ev.get("track") == "trend_setup" and ev.get("entry_source") == "intraday_breakout",
              f"evidence: entry_mode · size_mult 0.35 · track ({ev.get('entry_mode')}, {ev.get('size_mult')})")
        pb = ev.get("pullback") or {}
        check(pb.get("peak_price") == 110.0 and pb.get("min_after_peak") == 107.8 and pb.get("pullback_pct") == -2.0 and pb.get("trigger") == "strong",
              f"evidence.pullback 고점 · 저점 · 눌림 % ({pb})")
        check(abs(sig.stop_price - round(107.8 * 0.99, 4)) < 1e-6 and sig.stop_price >= 108.56 * 0.96 and sig.rr > 0,
              f"타이트 손절 = max(기존, 진입가 -4% {108.56 * 0.96:.2f}, 저점 -1% {107.8 * 0.99:.2f}) → {sig.stop_price}")
        check(sig.reason.startswith("⚡ 눌림 재돌파 · 고점 110.00 → 눌림 -2.0% → 재돌파 · 35% 분할 진입"), f"reason: {sig.reason[:60]}")
        check(("KR", T1) not in BI._PULLBACK_WATCH, "진입하면 감시 큐에서 제거")
        with A.app.test_client() as cl:
            js = cl.get("/api/bots/signals?strategy=aggressive_momentum&limit=50").get_json()
        row = next((x for x in (js.get("signals") if isinstance(js, dict) else js) or [] if x.get("ticker") == T1), None)
        check(row and row.get("entry_mode") == "intraday_pullback" and row.get("entry_source") == "intraday_breakout",
              f"API 신호 목록에 entry_mode (화면 '⚡ 눌림 재돌파' 배지) ({row and row.get('entry_mode')})")
        cleanup()

        # ── 2) 같은 live_at 반복 → 오인 없음 ──
        T2 = "ZZIB.KS"
        run([cand(T2, 108.0, 100.0, 101.0)])
        run([cand(T2, 110.0, 100.0, 101.0)], q(T2, 110.0, L[1]))
        r1 = run([cand(T2, 107.8, 100.0, 101.0)], q(T2, 107.8, L[1]))            # 값만 바뀌고 시각은 같음(중복 틱)
        r2 = run([cand(T2, 108.56, 100.0, 101.0)], q(T2, 108.56, L[1]))
        w = BI._PULLBACK_WATCH.get(("KR", T2))
        check(r1["entered"] == [] and r2["entered"] == [] and w and w["min_after_peak"] == 110.0 and w["peak_price"] == 110.0
              and "새 시세 대기" in r2["rejected"].get(T2, ""),
              f"같은 live_at 반복 → 눌림 · 반등으로 보지 않음 (저점 {w and w['min_after_peak']}, {r2['rejected'].get(T2)})")
        check(S.query.filter_by(ticker=T2).first() is None, "중복 틱 동안 DB 기록 없음")
        cleanup()

        # ── 3) 같은 섹터 · 같은 테마 두 번째 장중 진입 차단 ──
        for t in ("ZZIS1.KS", "ZZIS2.KS"):
            uni[t] = ("KR", "zz_sec")
        MR.themes_for = lambda m: [{"id": "zz_th", "name": "시험테마", "market": "KR", "tickers": ["ZZIT1.KS", "ZZIT2.KS"]}]
        r = run([cand("ZZIS1.KS", 103.0, 100.0, 101.0), cand("ZZIS2.KS", 103.0, 100.0, 101.0)])
        check(r["entered"] == ["ZZIS1.KS"] and "같은 섹터" in r["rejected"].get("ZZIS2.KS", ""),
              f"같은 섹터 두 번째 → 차단 ({r['rejected'].get('ZZIS2.KS')})")
        r = run([cand("ZZIT1.KS", 108.5, 100.0, 105.0)])                         # 당일 +8.5% · 돌파선 +3.3%
        s1 = S.query.filter_by(ticker="ZZIT1.KS").first()
        check(r["entered"] == ["ZZIT1.KS"] and ev_of(s1).get("size_mult") == 0.35 and "35% 분할 진입" in s1.reason
              and ev_of(s1).get("themes") == ["zz_th"],
              f"당일 +8.5% 장중 돌파 → 비중 35% ({ev_of(s1).get('size_mult')})")
        r = run([cand("ZZIT2.KS", 103.0, 100.0, 101.0)])                         # 다음 5분 체크 · DB 기준 같은 테마
        check(r["entered"] == [] and "같은 테마" in r["rejected"].get("ZZIT2.KS", ""),
              f"같은 테마 두 번째 (다음 체크) → 차단 ({r['rejected'].get('ZZIT2.KS')})")
        s2 = S.query.filter_by(ticker="ZZIS1.KS").first()
        check(ev_of(s2).get("size_mult") == 0.5 and ev_of(s2).get("entry_mode") == "intraday_breakout" and BI.size_mult(s2) == 0.5,
              "일반 장중 돌파(+3%) → 비중 50% · entry_mode intraday_breakout")
        MR.themes_for = lambda m: []
        cleanup()

        # ── 4) 마감 → 미체결 감시 종목만 1건 SKIPPED_GAP ──
        TF, TG = "ZZIF.KS", "ZZIG.KS"
        run([cand(TF, 108.0, 100.0, 101.0), cand(TG, 108.0, 100.0, 101.0)])
        run([cand(TF, 110.0, 100.0, 101.0), cand(TG, 110.0, 100.0, 101.0)], {**q(TF, 110.0, L[1]), **q(TG, 110.0, L[1])})
        run([cand(TF, 109.9, 100.0, 101.0), cand(TG, 107.8, 100.0, 101.0)], {**q(TF, 109.9, L[2]), **q(TG, 107.8, L[2])})
        r = run([cand(TF, 110.2, 100.0, 101.0), cand(TG, 108.56, 100.0, 101.0)], {**q(TF, 110.2, L[3]), **q(TG, 108.56, L[3])})
        check(r["entered"] == [TG] and ("KR", TF) in BI._PULLBACK_WATCH, "하나는 눌림 재돌파 진입 · 하나는 계속 감시")
        close = datetime(2026, 12, 2, 15, 20, tzinfo=KST)
        r = BI.run("KR", now=close)
        rows = S.query.filter_by(ticker=TF).all()
        check(r.get("skipped") == "시간 밖" and r.get("flushed") == 1 and len(rows) == 1 and rows[0].status == "SKIPPED_GAP"
              and "눌림목 재진입 조건 미충족" in rows[0].status_reason and rows[0].signal_date == TODAY,
              f"진입 시간 창 종료 → 미체결 감시 1건 SKIPPED_GAP ({r}, {rows and rows[0].status_reason})")
        evf = ev_of(rows[0]) if rows else {}
        check((evf.get("pullback_watch") or {}).get("peak_price") == 110.2 and evf.get("gap_open") == 108.0
              and (evf.get("gap") or {}).get("pivot_gap_pct") is not None,
              f"기록 evidence: 감시 고점 · 등록가(gap_open — Phase 4 보류 사후 검증용) ({evf.get('pullback_watch')})")
        check(S.query.filter_by(ticker=TG, status="SKIPPED_GAP").count() == 0 and S.query.filter_by(ticker=TG).first().status == "ACTIVE",
              "진입한 종목은 SKIPPED_GAP 기록 없음")
        r = BI.run("KR", now=close)
        check(r.get("flushed") == 0 and S.query.filter_by(ticker=TF).count() == 1 and not BI._PULLBACK_WATCH, "다시 불러도 중복 기록 없음 · 큐 비움")
        cleanup()

        # ── 5) Track B 주도 섹터 · 테마 모멘텀 후보 ──
        comp = datetime.utcnow() - timedelta(hours=3)
        live = datetime.utcnow()
        spec = {   # ticker: (sector?, chg, live_volume, ret20, snap_vol_ratio)
            "ZZIM1.KS": ("zz_lead", 5.0, 600_000_000, 6.0, 0.9),       # 선정 (장중 거래량)
            "ZZIM2.KS": ("zz_lead", 10.0, 600_000_000, 6.0, 3.0),      # +10% → 제외
            "ZZIM3.KS": ("zz_lead", 4.0, 600_000_000, -20.0, 3.0),     # 20일 -20% 폭락 역배열 → 제외
            "ZZIM7.KS": ("zz_lead", 5.4, None, -7.5, 1.4),             # 조정 후 반등 (주도 섹터 · 20일 -7.5% · 1.4배) → 선정
            "ZZIM8.KS": ("zz_lead", 7.5, None, 5.0, 2.0),              # 당일 +7.5% → 선정 · 돌파선 1.03 기준 가드 통과
            "ZZIM4.KS": (None, 3.5, None, 3.0, 2.0),               # 테마 소속 · 장중 거래량 없음 → 스냅샷 2.0배 → 선정
            "ZZIM5.KS": (None, 6.0, None, 3.0, 1.2),               # 거래량 1.2배 → 제외
            "ZZIM6.KS": ("zz_other", 5.0, 600_000_000, 6.0, 3.0),      # 주도 섹터 · 테마 아님 → 제외
        }
        # 시세는 섹터맵 스냅샷(전체 유니버스) — trend_setups 는 20일 평균 거래량 · 점수 보강용
        members = []
        for t, (sec, chg, lv, r20, svr) in spec.items():
            if sec:
                uni[t] = ("KR", sec)
            A.db.session.add(TS(ticker=t, name=t, market="KR", price=100.0, total_score=60, avg_volume20=50_000_000,
                                computed_at=comp, live_at=live, live_price=round(100 * (1 + chg / 100), 2), live_change_pct=chg,
                                live_volume=lv))
            A.db.session.add(SN(ticker=t, name=t, market="KR", price=100.0, ret20=r20, volume_ratio=svr))
            members.append({"ticker": t, "name": t, "sector": sec or "etc", "price": round(100 * (1 + chg / 100), 2),
                            "change_pct": chg, "volume": lv, "market_cap": 1e12})
        # SK하이닉스 역할 시험 종목: 전날 trend_setups 에 없음 · 주도 섹터(반도체 역할) +6.2% · 20일 +5% · 스냅샷 거래량 1.5배
        HX, HY = "ZZIHX.KS", "ZZIHY.KS"
        uni[HX] = uni[HY] = ("KR", "zz_semi")
        A.db.session.add(SN(ticker=HX, name="SK하이닉스(시험)", market="KR", price=100.0, ret20=5.0, volume_ratio=1.5,
                            fundamental_score=72.0, trend_score=66.0, high52=110.0))
        A.db.session.add(SN(ticker=HY, name="소형(시험)", market="KR", price=100.0, ret20=5.0, volume_ratio=1.5))
        members += [{"ticker": HX, "name": "SK하이닉스(시험)", "sector": "zz_semi", "price": 106.2, "change_pct": 6.2,
                     "volume": 80_000_000, "market_cap": 1e14},
                    {"ticker": HY, "name": "소형(시험)", "sector": "zz_semi", "price": 106.2, "change_pct": 6.2,
                     "volume": 1_000, "market_cap": 1e9}]
        A.db.session.commit()
        SMAP = {"market": "KR", "data_date": str(TODAY), "updated_at": L[0].isoformat() + "Z",
                "groups": [{"key": "zz", "name": "시험", "members": members}]}
        SM.get = lambda m: SMAP if m == "KR" else None
        lead = [{"sector": "zz_lead", "name": "주도", "rank": 1, "ret_pct": 4.2, "adv_ratio": 80.0}]
        themes = [{"id": "zz_th", "name": "시험테마", "tickers": ["ZZIM4.KS", "ZZIM5.KS"]}]
        got = BI.leading_momentum_candidates("KR", lead=lead, themes=themes, now=NOW)
        ids = [c["ticker"] for c in got]
        check(sorted(ids) == ["ZZIM1.KS", "ZZIM4.KS", "ZZIM7.KS", "ZZIM8.KS"],
              f"Track B 선별: +3~9% · 거래량 1.3배↑ · 20일 > -15% · 주도 섹터/테마 소속만 ({ids})")
        c7 = next((c for c in got if c["ticker"] == "ZZIM7.KS"), {})
        c8 = next((c for c in got if c["ticker"] == "ZZIM8.KS"), {})
        check(c7.get("ret20") == -7.5 and c7.get("vol_ratio") == 1.4 and c7.get("rebound_entry") is True
              and not next((c for c in got if c["ticker"] == "ZZIM1.KS"), {}).get("rebound_entry"),
              f"주도 섹터 · 20일 -7.5% · +5.4% · 1.4배 → Track B 통과 (반등 초입 표시) ({c7.get('ret20')}, {c7.get('vol_ratio')})")
        check("ZZIM3.KS" not in ids, "20일 -20% 폭락 역배열은 계속 제외")
        ok8, why8, info8 = BR.intraday_gap_check(c8["price"], c8["pivot"], c8["prev_close"])
        ok8_old = BR.intraday_gap_check(c8["price"], round(c8["prev_close"] * 1.02, 4), c8["prev_close"])[0]
        check(ok8 and not ok8_old and info8["pivot_gap_pct"] < 5.0,
              f"당일 +7.5% → 돌파선 1.03 기준 +{info8['pivot_gap_pct']}% 로 가드 통과 (1.02 였다면 +5.39% 로 감시행)")
        c1 = next((c for c in got if c["ticker"] == "ZZIM1.KS"), {})
        c4 = next((c for c in got if c["ticker"] == "ZZIM4.KS"), {})
        check(c1.get("track") == "leading_momentum" and c1.get("vol_src") == "intraday" and c4.get("vol_src") == "snapshot"
              and c4.get("vol_ratio") == 2.0 and (c4.get("leading_theme") or {}).get("id") == "zz_th"
              and (c1.get("leading_today") or {}).get("sector") == "zz_lead",
              f"거래량 배수 출처 · 주도 섹터/테마 표시 ({c1.get('vol_src')}, {c4.get('vol_src')})")
        check(abs(c1["pivot"] - round(100.0 * 1.03, 4)) < 0.01 and c1["pivot_kind"] == "전일 종가 +3%" and abs(c1["prev_close"] - 100.0) < 0.01,
              f"Track B 돌파 기준가 = 전일 종가 × 1.03 ({c1.get('pivot')})")
        check(sorted(c["ticker"] for c in BI.leading_momentum_candidates("KR", exclude=["ZZIM1.KS"], lead=lead, themes=themes, now=NOW))
              == ["ZZIM4.KS", "ZZIM7.KS", "ZZIM8.KS"], "Track A 에 이미 있는 종목은 제외")
        lead_weak = [dict(lead[0], adv_ratio=55.0)]
        check("ZZIM7.KS" not in [c["ticker"] for c in BI.leading_momentum_candidates("KR", lead=lead_weak, themes=themes, now=NOW)]
              and "ZZIM1.KS" in [c["ticker"] for c in BI.leading_momentum_candidates("KR", lead=lead_weak, themes=themes, now=NOW)],
              "동반 상승 60% 미만 섹터면 20일 마이너스 반등은 제외 (플러스 종목은 그대로)")
        check(BI.leading_momentum_candidates("KR", lead=[], themes=[], now=NOW) == [], "주도 섹터 · 테마가 없으면 Track B 없음")
        # (a) trend_setups 에 없는 주도 섹터 급등주 → 섹터맵 + 스크리너 스냅샷만으로 포착
        lead2 = lead + [{"sector": "zz_semi", "name": "반도체(시험)", "rank": 2, "ret_pct": 3.1, "adv_ratio": 90.0}]
        with NoNet() as nn_b:
            got2 = BI.leading_momentum_candidates("KR", lead=lead2, themes=themes, now=NOW)
        chx = next((c for c in got2 if c["ticker"] == HX), {})
        check(nn_b.calls == [] and TS.query.filter_by(ticker=HX).count() == 0 and chx.get("in_trend_setups") is False
              and chx.get("change_pct") == 6.2 and chx.get("ret20") == 5.0 and chx.get("vol_ratio") == 1.5 and chx.get("vol_src") == "snapshot"
              and chx.get("avg_volume20") is None and chx.get("fund_score") == 72.0 and chx.get("total_score") == 72.0
              and chx.get("name") == "SK하이닉스(시험)" and chx.get("live_at") == L[0] and (chx.get("leading_today") or {}).get("sector") == "zz_semi",
              f"trend_setups 에 없는 주도 섹터 +6.2% · 20일 +5% · 1.5배 → 섹터맵 + 스냅샷만으로 Track B 포착 (외부 호출 0) ({chx})")
        check(abs(chx["pivot"] - round(100.0 * 1.03, 4)) < 0.01 and chx.get("day_turnover") == round(80_000_000 * 106.2),
              "돌파선 = 섹터맵 등락률 기준 전일 종가 × 1.03 · 당일 누적 거래대금")
        # (b) 섹터맵이 전일 스냅샷이면 [] (전일 값으로 오진입 방지)
        SMAP_OLD = dict(SMAP, data_date=str(TODAY - timedelta(days=1)))
        SM.get = lambda m: SMAP_OLD
        check(BI.leading_momentum_candidates("KR", lead=lead2, themes=themes, now=NOW) == [], "섹터맵 data_date 가 오늘이 아니면 Track B []")
        SM.get = lambda m: None
        check(BI.leading_momentum_candidates("KR", lead=lead2, themes=themes, now=NOW) == [], "섹터맵 스냅샷 없음 → Track B []")
        r = run([dict(c1, live_at=L[0])])
        sb = S.query.filter_by(ticker="ZZIM1.KS").first()
        evb = ev_of(sb)
        check(r["entered"] == ["ZZIM1.KS"] and evb.get("track") == "leading_momentum" and evb.get("size_mult") == 0.5
              and evb.get("vol_ratio") == c1["vol_ratio"] and "주도 섹터 모멘텀" in sb.reason,
              f"Track B 진입 → evidence track · 거래량 배수 ({r['rejected'].get('ZZIM1.KS')}, {sb and sb.reason[:40]})")
        check(not evb.get("rebound_entry"), "20일 플러스 종목은 rebound_entry 없음")
        S.query.filter_by(ticker="ZZIM1.KS").delete()                      # 같은 섹터 하루 1종목 규칙을 피해 반등 진입만 따로 확인
        A.db.session.commit()
        r = run([dict(c7, live_at=L[0])])
        s7 = S.query.filter_by(ticker="ZZIM7.KS").first()
        ev7 = ev_of(s7)
        check(r["entered"] == ["ZZIM7.KS"] and ev7.get("size_mult") == 0.35 and ev7.get("rebound_entry") is True
              and BI.size_mult(s7) == 0.35 and "35% 분할 진입" in s7.reason,
              f"반등 초입 Track B 진입 → size_mult 0.35 · rebound_entry ({r['rejected'].get('ZZIM7.KS')}, {ev7.get('size_mult')})")
        chy = next((c for c in got2 if c["ticker"] == HY), None)
        r = run([chy, chx] if chy else [chx])          # 소형을 먼저 — 같은 섹터 하루 1종목 규칙보다 거래대금 기각이 먼저 보이게
        shx = S.query.filter_by(ticker=HX).first()
        evx = ev_of(shx)
        check(r["entered"] == [HX] and shx.status == "ACTIVE" and evx.get("track") == "leading_momentum" and evx.get("size_mult") == 0.5,
              f"trend_setups 없는 Track B 종목도 run() 방어선 통과 → 진입 (20일 평균 없음 → 당일 누적 거래대금) ({r['rejected'].get(HX)})")
        check(chy is None or "거래대금 부족 (당일 누적" in (r["rejected"].get(HY) or ""),
              f"당일 누적 거래대금이 하한 미만이면 기각 ({r['rejected'].get(HY)})")

        def clear_sigs():                                 # 하루 신규 3건 · 같은 섹터 규칙을 피해 다음 확인만 따로
            ids_ = [x.id for x in S.query.filter(S.ticker.like("ZZI%")).all()]
            if ids_:
                P.query.filter(P.signal_id.in_(ids_)).delete(synchronize_session=False)
                S.query.filter(S.id.in_(ids_)).delete(synchronize_session=False)
            A.db.session.commit()

        clear_sigs()
        # ── 6) Track B 점수 바닥 · 재료 면제 · 공격형 Risk-Off 완화 · 진단(last_status) ─────────────
        BE.D["ai_cache"].put(cap_key, None, "bot_ai_budget", {"n": 0}, None, 3 * 86400, use_mem=False)   # 장중 AI 캡 초기화
        check(c1.get("total_score") == 71 and c4.get("total_score") == 69 and chx.get("eff_score") == 72,
              f"Track B 점수: max(원점수, 65) + 주도 섹터 +6 / 강세 테마 +4 ({c1.get('total_score')}, {c4.get('total_score')}, {chx.get('eff_score')})")
        RB = "ZZIRB.KS"                                   # 반등 초입: 추세 점수 35 · 20일 -5% · 주도 섹터 +5% · 거래량 1.5배
        uni[RB] = ("KR", "zz_rb")
        A.db.session.add(SN(ticker=RB, name="반등(시험)", market="KR", price=100.0, ret20=-5.0, volume_ratio=1.5,
                            fundamental_score=60.0, trend_score=35.0))
        A.db.session.commit()
        SMAP["groups"][0]["members"].append({"ticker": RB, "name": "반등(시험)", "sector": "zz_rb", "price": 105.0, "change_pct": 5.0,
                                            "volume": 80_000_000, "market_cap": 1e12})
        SM.get = lambda m: SMAP if m == "KR" else None
        lead_rb = [{"sector": "zz_rb", "name": "반등섹터", "rank": 1, "ret_pct": 2.0, "adv_ratio": 75.0}]
        crb = next((c for c in BI.leading_momentum_candidates("KR", lead=lead_rb, themes=[], now=NOW) if c["ticker"] == RB), {})
        check(crb.get("total_score") == 71 and crb.get("rebound_entry") is True,
              f"추세 점수 35 반등 종목 → Track B 점수 71 (바닥 65 + 주도 +6) ({crb.get('total_score')})")
        check(round(0.6 * 82 + 0.4 * 35) < 75 <= round(0.6 * 82 + 0.4 * crb["total_score"]),
              "보정 전 신뢰도 63 (수학적 기각) → 보정 후 78 (커트라인 75 통과)")
        AI_OUT.update(confidence=82, catalyst=False)
        try:
            r = run([dict(crb, live_at=L[0])])
            srb = S.query.filter_by(ticker=RB).first()
            check(r["entered"] == [RB] and srb is not None and srb.status == "ACTIVE" and srb.confidence == 78
                  and ev_of(srb).get("size_mult") == 0.35,
                  f"Track B · AI 82 · 단기 호재 미확인(catalyst=False) → 재료 하드 컷 면제 · 신뢰도 78 로 체결 ({r['rejected'].get(RB)})")
            clear_sigs()
            ca = cand("ZZIKA.KS", 103.0, 100.0, 102.0)
            ct = cand("ZZIWT.KS", 110.0, 100.0, 103.0)            # 돌파선 +6.8% → 눌림목 감시
            r = run([ca, ct])
            check(r["rejected"].get("ZZIKA.KS") == "AI 단기 호재 미확인", f"Track A 는 재료 확인 규칙 그대로 ({r['rejected'].get('ZZIKA.KS')})")
            stt = BI.last_status("KR")
            check(stt and stt["candidates"] == 2 and stt["entered"] == [] and "ZZIWT.KS" in stt["watching"]
                  and {"ticker": "ZZIKA.KS", "reason": "AI 단기 호재 미확인"} in stt["rejected"] and stt["market"] == "KR"
                  and stt["at"] and {"ai_new", "ai_reused", "ai_capped", "pullback_entered"} <= set(stt),
                  f"last_status: 마지막 체크 후보 · 감시 · 기각 사유 ({stt})")
            check("KR" in BI.last_status() and BI.last_status("US") is None, "last_status(): 시장별 사전 · 기록 없는 시장 None")
        finally:
            AI_OUT.update(confidence=90, catalyst=True)
        # 공격형 장중: 경계(-2)는 커트라인 75 그대로 · 극단(-5)만 보류
        BI._PULLBACK_WATCH.clear()
        clear_sigs()
        ck = cand("ZZIKB.KS", 103.0, 100.0, 102.0, total_score=60)
        AI_OUT.update(confidence=85)                     # 0.6×85 + 0.4×60 = 75 → 기본 75 통과 (예전 Risk-Off 85 였다면 기각)
        try:
            r = BI.run("KR", now=NOW, cands=[ck], macro={"regime": "risk_off", "label": "경계", "score": -2, "line": "매크로 경계"})
            check(r.get("entered") == ["ZZIKB.KS"], f"공격형 · Risk-Off -2: 신뢰도 75 로 장중 진입 (상향 없음) ({r.get('rejected')})")
            r = BI.run("KR", now=NOW, cands=[cand("ZZIKC.KS", 103.0, 100.0, 102.0)],
                       macro={"regime": "risk_off", "label": "경계", "score": -5, "line": "매크로 경계"})
            check(r.get("entered") == [] and "신규 보류" in (r.get("rejected") or {}).get("*", "")
                  and "신규 보류" in ((BI.last_status("KR") or {}).get("rejected") or [{}])[0].get("reason", ""),
                  f"공격형 · Risk-Off -5: 장중 신규 보류 유지 · last_status 에도 기록 ({r.get('rejected')})")
        finally:
            AI_OUT.update(confidence=90)

        # ── 7) 장중 AI 하루 상한: 시장별 독립 카운트 (새벽 미국장이 오전 한국장 몫을 쓰지 않음) ─────────
        us_key, kr_key = BI._cap_key("US", TODAY), BI._cap_key("KR", TODAY)
        check(us_key == f"bot_ai_intraday:US:{TODAY.isoformat()}" and kr_key == f"bot_ai_intraday:KR:{TODAY.isoformat()}" and us_key != kr_key,
              f"카운터 키가 시장별로 분리 ({us_key}, {kr_key})")
        check(BI.ai_cap() == 15 or os.environ.get("BOT_INTRADAY_AI_CAP"), f"장중 AI 하루 상한 기본 15 (시장당) ({BI.ai_cap()})")
        had_us = A.AiCache.query.filter_by(cache_key=us_key).first()
        try:
            for k_ in (us_key, kr_key):
                BE.D["ai_cache"].put(k_, None, "bot_ai_budget", {"n": 0}, None, 3 * 86400, use_mem=False)
            calls = []
            BE.D["ai_json"] = lambda sysm, user, **kw: (calls.append(kw.get("ticker")), dict(AI_OUT))[1]
            for i in range(BI.ai_cap()):                          # 미국장이 상한까지 다 씀
                BI._intraday_ai_add("US", TODAY)
            st_us = {"ai_new": 0, "ai_reused": 0, "ai_capped": 0}
            a_us = BI.assess({"ticker": "ZZIUSX", "name": "ZZIUSX", "price": 10.0, "change_pct": 4.0, "fund_score": 60, "total_score": 70},
                             TODAY, "", KST_DAY, st_us)
            check(a_us is None and st_us["ai_capped"] == 1 and calls == [] and BI.intraday_ai_used("US", TODAY) == 15,
                  "미국 15회 소진 → 미국 신규 AI 차단 (호출 0)")
            check(BI.intraday_ai_used("KR", TODAY) == 0, "미국이 다 써도 한국 카운터는 0 그대로")
            st_kr = {"ai_new": 0, "ai_reused": 0, "ai_capped": 0}
            got_kr = [BI.assess(cand(f"ZZIK{i:02d}.KS", 103.0, 100.0, 102.0), TODAY, "", KST_DAY, st_kr) for i in range(16)]
            check(st_kr["ai_new"] == 15 and st_kr["ai_capped"] == 1 and all(x is not None for x in got_kr[:15]) and got_kr[15] is None
                  and len(calls) == 15 and BI.intraday_ai_used("KR", TODAY) == 15 and BI.intraday_ai_used("US", TODAY) == 15,
                  f"한국은 독립적으로 15회 신규 평가 · 16번째만 캡 (신규 {st_kr['ai_new']} · 캡 {st_kr['ai_capped']})")
        finally:
            BE.D["ai_json"] = lambda sysm, user, **kw: dict(AI_OUT)
            if had_us is None:
                A.AiCache.query.filter_by(cache_key=us_key).delete(synchronize_session=False)
            A.db.session.commit()
    finally:
        SM.get = saved_get
        MR.themes_for = saved_themes_for
        for t in [x for x in uni if x.startswith("ZZI")]:
            uni.pop(t, None)
        for k_, v in saved.items():
            setattr(BE, k_, v)
        for k_, v in saved_d.items():
            if v is None:
                BE.D.pop(k_, None)
            else:
                BE.D[k_] = v
        if had_cap is None:
            A.AiCache.query.filter_by(cache_key=cap_key).delete(synchronize_session=False)
        else:
            row = A.AiCache.query.filter_by(cache_key=cap_key).first()
            if row:
                row.payload_json = had_cap_payload
        A.db.session.commit()
        cleanup()

import subprocess
rc = subprocess.run([sys.executable, "-c", "import app"], cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                    capture_output=True, env=dict(os.environ)).returncode
check(rc == 0, "python -c \"import app\" 성공")

print(f"\n{passed} passed, {failed} failed")
print("ALL PASS" if not failed else "SOME FAILED")


def test_all_checks_passed():
    """pytest 용: 위 검사는 import 때 실행된다. 하나라도 실패하면 여기서 실패."""
    assert failed == 0, f"{failed} checks failed (위 ✗ 출력 참고)"


if __name__ == "__main__":
    sys.exit(1 if failed else 0)
