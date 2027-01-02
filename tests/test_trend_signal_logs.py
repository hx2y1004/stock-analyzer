"""추세 셋업 신호 전진(Forward) 검증 기록 trend_signal_logs 단위 테스트 (네트워크 없음).

  1) 신규 pending 생성 (상승 임박 · 상승 지속 초입 3거래일 이하 · 유효 셋업 60) + (종목, 신호) 중복 방지
  2) 포착 다음 첫 유효 시가로 체결 (NaN 시가는 건너뜀) · 5거래일 동안 유효 시가가 없으면 정리
  3) MFE(고가) · MAE(저가) · 왕복 비용 차감 (기준일 이전 포착: 한국 0.25% · 미국 0.10%)
  4) v2 청산: 종가 < 20일선(ma20_break) · MFE +15% 도달 뒤 고점 대비 -10% 이하 종가(trail_10pct). 만기 · 손절 · MA60 없음
     · 예전 규칙으로 closed 된 기록은 다시 계산하지 않음
  5) forward_summary 집계 (시장별 · 합산 · 신호 종류별) · /api/screener/trend-setups · /api/screener/trend-signal-logs
  6) sa-v230: 수수료 v2(한국 0.43 · 미국 0.40 · 기준일 분기) · 월별 메타(use_mem=False) · 지수 초과수익 · _on_roi_batch 격리

로컬 DB(instance/portfolio.db)에 'ZZF' 시험 행을 만들었다가 끝나면 지운다.
실행:  python tests/test_trend_signal_logs.py      (저장소 루트에서 · pytest 도 가능)
"""
import os
import sys
from datetime import date, timedelta

import numpy as np
import pandas as pd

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
import screening.trend_setups as TS

L = A.TrendSignalLog


class FakeCache:
    """월별 메타(trend_sig_meta:YYYY-MM) 가짜 저장소 — 로컬 ai_cache 를 더럽히지 않고 use_mem 전달 여부를 기록."""
    def __init__(self):
        self.store, self.get_mem, self.put_mem = {}, [], []

    def get(self, key, use_mem=True):
        self.get_mem.append((key, use_mem))
        return (self.store[key], None) if key in self.store else None

    def put(self, key, ticker, cache_type, payload, model=None, ttl_seconds=None, use_mem=True, **kw):
        self.put_mem.append((key, use_mem, cache_type, ttl_seconds))
        import copy
        self.store[key] = copy.deepcopy(payload)


CACHE = FakeCache()
TS.D["ai_cache"] = CACHE


def mk(closes, opens=None, highs=None, lows=None, start="2026-01-05"):
    c = np.array(closes, float)
    n = len(c)
    idx = pd.bdate_range(start, periods=n)
    o = np.array(opens, float) if opens is not None else c.copy()
    h = np.array(highs, float) if highs is not None else np.maximum(c, o)
    lo = np.array(lows, float) if lows is not None else np.minimum(c, o)
    return pd.DataFrame({"Open": o, "High": h, "Low": lo, "Close": c, "Volume": np.full(n, 1e6)}, index=idx)


def res(t, base, state=None, days=None, score=40, price=100.0, ma60=90.0, turnover=9e9):
    return {"ticker": t, "name": t, "price": price, "total_score": score, "trend_state": state, "trend_days": days,
            "ma60": ma60, "turnover20": turnover, "avg_volume20": 1e6, "base_date": base}


def clean():
    L.query.filter(L.ticker.like("ZZF%")).delete(synchronize_session=False)
    A.db.session.commit()
    CACHE.store.clear()                 # 월별 메타는 기록 번호로 묶임 — SQLite 는 지운 번호를 다시 쓰므로 같이 비움(달이 바뀌면 옛 메타가 덮었음)


def get(t, st):
    return L.query.filter_by(ticker=t, signal_type=st).order_by(L.id.desc()).first()


def mklog(t, market, sig_date, st="setup_60", status="pending", entry_date=None, entry_price=None):
    r = L(ticker=t, name=t, market=market, signal_type=st, signal_date=sig_date, status=status,
          entry_date=entry_date, entry_price=entry_price, hold_days=0)
    A.db.session.add(r)
    A.db.session.commit()
    return r


with A.app.app_context():
    A.db.create_all()
    clean()
    # 70거래일 100 횡보 → 20일선 = 100 근처 (이후 봉이 청산 판정에 쓰임)
    BASE = [100.0] * 70

    # ── 1) 신규 pending 생성 · 중복 방지 ──────────────────────────────────────────────
    d0 = TS.market_today("KR")          # 일봉 없는 대기 기록 정리(14일) 규칙에 걸리지 않게 오늘 기준
    rs = [res("ZZF1.KS", d0, "turning_up"), res("ZZF2.KS", d0, "uptrend", 2), res("ZZF3.KS", d0, "uptrend", 5),
          res("ZZF4.KS", d0, None, None, score=72), res("ZZF5.KS", d0, None, None, score=72, turnover=1e8),
          res("ZZF6.KS", d0, None, None, score=72, price=80.0, ma60=90.0)]
    st = TS.update_signal_logs("KR", {}, rs)
    check(st.get("new") == 3, f"신규 3건 (상승 임박 · 상승 지속 초입 · 유효 셋업) — {st}")
    check(get("ZZF1.KS", "turning_up") is not None and get("ZZF1.KS", "turning_up").status == "pending", "상승 임박 → pending")
    check(get("ZZF2.KS", "uptrend") is not None, "상승 지속 2거래일차 → 기록")
    check(get("ZZF3.KS", "uptrend") is None, "상승 지속 5거래일차(초입 아님) → 기록 안 함")
    check(get("ZZF4.KS", "setup_60") is not None and get("ZZF4.KS", "setup_60").signal_date == d0, "유효 셋업 60 → setup_60 · signal_date = 기준일")
    check(get("ZZF5.KS", "setup_60") is None, "거래대금 하한 미달 → 유효 셋업 아님")
    check(get("ZZF6.KS", "setup_60") is None, "종가 < MA60 → 유효 셋업 아님")
    st = TS.update_signal_logs("KR", {}, rs)
    check(st.get("new") == 0, "같은 기준일 재실행 → 중복 0건")
    st = TS.update_signal_logs("KR", {}, [res("ZZF1.KS", d0 + timedelta(days=1), "turning_up")])
    check(st.get("new") == 0 and L.query.filter_by(ticker="ZZF1.KS").count() == 1, "다음 날 연속 포착 · pending 있음 → 새 기록 없음")
    clean()

    # ── 2) 익일 시가 체결 · NaN 시가 건너뜀 · 5거래일 무체결 정리 ─────────────────────
    df = mk(BASE + [101, 102, 103], opens=BASE + [100.5, 101.5, 102.5])
    sig = df.index[69].date()
    mklog("ZZF7.KS", "KR", sig)
    TS.update_signal_logs("KR", {"ZZF7.KS": df}, [])
    r = get("ZZF7.KS", "setup_60")
    check(r.status == "open" and r.entry_date == df.index[70].date() and r.entry_price == 100.5,
          f"포착 다음 봉 시가로 체결 ({r.status}, {r.entry_date}, {r.entry_price})")
    check(r.hold_days == 3 and r.current_price == 103, f"체결일 포함 보유 3거래일 · 현재가 = 최신 종가 ({r.hold_days}, {r.current_price})")
    o2 = BASE + [np.nan, 101.0, 102.0]
    mklog("ZZF8.KS", "KR", sig)
    TS.update_signal_logs("KR", {"ZZF8.KS": mk(BASE + [101, 102, 103], opens=o2)}, [])
    r = get("ZZF8.KS", "setup_60")
    check(r.status == "open" and r.entry_price == 101.0 and r.entry_date == df.index[71].date(), "첫 봉 시가 NaN → 다음 유효 시가로 체결")
    mklog("ZZF9.KS", "KR", sig)
    TS.update_signal_logs("KR", {"ZZF9.KS": mk(BASE + [101] * 3, opens=BASE + [np.nan] * 3)}, [])
    check(get("ZZF9.KS", "setup_60") is not None and get("ZZF9.KS", "setup_60").status == "pending", "유효 시가 없음 3거래일 → 대기 유지")
    TS.update_signal_logs("KR", {"ZZF9.KS": mk(BASE + [101] * 5, opens=BASE + [np.nan] * 5)}, [])
    check(get("ZZF9.KS", "setup_60") is None, "유효 시가 없음 5거래일 → 기록 정리")
    mklog("ZZF0.KS", "KR", sig)
    TS.update_signal_logs("KR", {"ZZF0.KS": mk(BASE)}, [])
    check(get("ZZF0.KS", "setup_60").status == "pending", "포착 다음 봉이 아직 없으면 대기 유지")
    clean()

    # ── 3) MFE · MAE · 비용 차감 ─────────────────────────────────────────────────────
    closes = BASE + [104.0, 106.0, 105.0]
    highs = BASE + [105.0, 112.0, 106.0]
    lows = BASE + [97.0, 103.0, 104.0]
    opens = BASE + [100.0, 104.0, 106.0]
    for t, m in (("ZZFA.KS", "KR"), ("ZZFB", "US")):
        mklog(t, m, df.index[69].date())
        TS.update_signal_logs(m, {t: mk(closes, opens=opens, highs=highs, lows=lows)}, [])
    a, b = get("ZZFA.KS", "setup_60"), get("ZZFB", "setup_60")
    check(a.entry_price == 100.0 and a.mfe_pct == 12.0 and a.mae_pct == -3.0, f"MFE = 최고 고가 +12% · MAE = 최저 저가 -3% ({a.mfe_pct}, {a.mae_pct})")
    check(a.current_ret_pct == 4.75, f"한국 수익률 +5% - 0.25% = +4.75% ({a.current_ret_pct})")
    check(b.current_ret_pct == 4.9, f"미국 수익률 +5% - 0.10% = +4.90% ({b.current_ret_pct})")
    check(a.mfe_pct == b.mfe_pct, "MFE · MAE 는 비용 차감 전 (시장 무관)")
    TS.update_signal_logs("KR", {"ZZFA.KS": mk(closes, opens=opens, highs=highs, lows=lows)}, [])
    check(get("ZZFA.KS", "setup_60").current_ret_pct == 4.75 and get("ZZFA.KS", "setup_60").hold_days == 3, "같은 일봉 재실행 → 값 그대로 (멱등)")
    clean()

    # ── 4) 예전 규칙(포착일 < SIG_MA50_SINCE): 종가 < 20일선(ma20_break) · MFE +15% 뒤 고점 -10%(trail_10pct) — 손절 -7% · MA60 · 60일 만기 없음 ──
    check(TS.SIG_MA50_SINCE == date(2026, 12, 26) and (TS.SIG_EXIT_MA, TS.SIG_EXIT_MA_LEGACY) == (50, 20) and mk(BASE).index[69].date() < TS.SIG_MA50_SINCE, "이 절의 포착일은 새 기준일 이전")
    # (a) 20일선 이탈: 진입 100 → 101 · 99.5(20일선 ≈ 100.0 아래) 청산
    flat = [100.0] * 70
    dfa = mk(flat + [100.0, 101.0, 99.5, 90.0])
    mklog("ZZFC.KS", "KR", dfa.index[69].date())
    TS.update_signal_logs("KR", {"ZZFC.KS": dfa}, [])
    r = get("ZZFC.KS", "setup_60")
    check(r.status == "closed" and r.exit_reason == "ma20_break" and r.exit_date == dfa.index[72].date() and r.exit_price == 99.5,
          f"종가 < 20일선 첫날 ma20_break ({r.status}, {r.exit_reason}, {r.exit_date})")
    check(r.final_ret_pct == round((99.5 / r.entry_price - 1) * 100 - 0.25, 2) and r.hold_days == 3, f"청산 수익률 비용 차감 · 보유 3일 ({r.final_ret_pct})")
    check(r.mae_pct is not None and r.mae_pct > -5, "청산 뒤 봉(-10%)은 MAE 에 반영 안 함")
    # (b) 트레일링: 진입 100 → 고가 120(+20%) → 종가 107.5 (고점 -10.4%, 20일선 위)
    tr = flat + [100.0, 105.0, 110.0, 115.0, 120.0, 107.5]
    dfb = mk(tr)
    ma20b = float(pd.Series(tr).rolling(20).mean().iloc[-1])
    mklog("ZZFD.KS", "KR", dfb.index[69].date())
    TS.update_signal_logs("KR", {"ZZFD.KS": dfb}, [])
    r = get("ZZFD.KS", "setup_60")
    check(107.5 > ma20b and r.status == "closed" and r.exit_reason == "trail_10pct" and r.exit_price == 107.5 and r.mfe_pct == 20.0,
          f"MFE +15%↑ 뒤 고점 -10% 이하 종가 → trail_10pct (20일선 {ma20b:.1f} 위) ({r.exit_reason}, MFE {r.mfe_pct})")
    # (c) MFE +14% 에서 -10% 되밀림은 트레일링 아님 (20일선 위면 보유)
    nt = flat + [100.0, 104.0, 108.0, 114.0, 102.6]
    ma20c = float(pd.Series(nt).rolling(20).mean().iloc[-1])
    mklog("ZZFE.KS", "KR", mk(nt).index[69].date())
    TS.update_signal_logs("KR", {"ZZFE.KS": mk(nt)}, [])
    r = get("ZZFE.KS", "setup_60")
    check(102.6 > ma20c and r.status == "open" and r.exit_reason is None, f"MFE +15% 전이면 고점 -10% 여도 보유 ({r.status}, 20일선 {ma20c:.2f})")
    # (d) 만기 없음: 69거래일 꾸준히 오르면 계속 open (예전 60거래일 만기 제거)
    up = [100.0 + 0.2 * k for k in range(70)]
    long_c = up + [up[-1] + 0.1 * k for k in range(1, 70)]
    mklog("ZZFF", "US", mk(long_c).index[69].date())
    TS.update_signal_logs("US", {"ZZFF": mk(long_c)}, [])
    r = get("ZZFF", "setup_60")
    check(r.status == "open" and r.hold_days == 69 and r.exit_reason is None, f"60거래일 만기 없음 → 69일째도 open ({r.status}, {r.hold_days})")
    # (e) 예전 규칙으로 이미 closed 된 기록은 다시 계산하지 않는다
    old = mklog("ZZFG", "US", mk(long_c).index[69].date(), status="closed", entry_date=mk(long_c).index[70].date(), entry_price=100.0)
    old.exit_reason, old.final_ret_pct = "max_hold_60d", 3.21
    A.db.session.commit()
    TS.update_signal_logs("US", {"ZZFG": mk(long_c)}, [])
    r = get("ZZFG", "setup_60")
    check(r.status == "closed" and r.exit_reason == "max_hold_60d" and r.final_ret_pct == 3.21, "과거 closed 기록(예전 규칙)은 그대로 보존")
    # (f) 청산된 종목은 다시 포착되면 새 기록 가능
    st = TS.update_signal_logs("KR", {}, [res("ZZFC.KS", date(2026, 5, 4), None, None, score=72)])
    check(st.get("new") == 1 and L.query.filter_by(ticker="ZZFC.KS").count() == 2, "청산 뒤 재포착 → 새 pending 1건")
    # (g) 상승 임박(turning_up)도 같은 규칙: 20일선 아래 종가면 바로 청산
    mklog("ZZFT", "US", dfa.index[69].date(), st="turning_up")
    TS.update_signal_logs("US", {"ZZFT": dfa}, [])
    r = get("ZZFT", "turning_up")
    check(r.status == "closed" and r.exit_reason == "ma20_break" and r.exit_date == dfa.index[72].date(), f"turning_up 도 ma20_break ({r.exit_reason})")
    j = A.app.test_client().get("/api/screener/trend-signal-logs?limit=1").get_json()
    ru = j["rules"]
    check(ru.get("exit_ma") == 50 and ru.get("exit_ma_since") == "2026-12-26" and ru.get("legacy") == {"exit_ma": 20, "trail_trigger_pct": 15.0, "trail_stop_pct": 10.0}
          and "trail_trigger_pct" not in ru and "stop_pct" not in ru and "max_hold_days" not in ru, f"API rules = 50일선 · 예전 규칙은 legacy ({ru})")

    # ── 5) forward_summary 집계 ─────────────────────────────────────────────────────
    kr_rows = L.query.filter(L.ticker.like("ZZF%"), L.market == "KR").all()
    fs = TS.forward_summary_of(kr_rows)
    done = [x for x in kr_rows if x.status in ("open", "closed")]
    rets = [x.final_ret_pct if x.status == "closed" else x.current_ret_pct for x in done]
    check(fs["open_count"] + fs["closed_count"] == fs["total_count"] == len(done), f"total = open + closed ({fs['total_count']})")
    check(fs["pending_count"] == 1, f"체결 대기 1건 ({fs['pending_count']})")
    check(fs["avg_ret_pct"] == round(sum(rets) / len(rets), 2), f"평균 수익 = 청산 final · 진행 current 평균 ({fs['avg_ret_pct']})")
    check(fs["win_rate"] == round(sum(1 for v in rets if v > 0) / len(rets) * 100, 1), f"승률 ({fs['win_rate']})")
    check(fs["avg_mae_pct"] is not None and fs["avg_mfe_pct"] is not None, "평균 MFE · MAE")
    check(fs["by_signal_type"]["setup_60"]["count"] == len(done) and fs["by_signal_type"]["turning_up"]["count"] == 0, "신호 종류별 집계")
    check(fs["since_date"] == min(x.signal_date for x in kr_rows).isoformat(), f"since_date = 가장 이른 포착일 ({fs['since_date']})")
    us = TS.forward_summary_of(L.query.filter(L.ticker.like("ZZF%"), L.market == "US").all())
    mg = TS.merge_forward([fs, us])
    allr = rets + [x.final_ret_pct if x.status == "closed" else x.current_ret_pct
                   for x in L.query.filter(L.ticker.like("ZZF%"), L.market == "US").all()]
    check(mg["total_count"] == fs["total_count"] + us["total_count"] and abs(mg["avg_ret_pct"] - sum(allr) / len(allr)) <= 0.0051,   # 반올림 경계(x.xx5) 오차 허용
          f"시장 합산 평균 ({mg['avg_ret_pct']})")
    c = A.app.test_client()
    j = c.get("/api/screener/trend-setups?market=ALL").get_json()
    check("forward_summary" in j and "forward_summary" in j["meta"]["KR"] and j["forward_summary"]["total_count"] >= mg["total_count"],
          "trend-setups 응답에 forward_summary (최상위 · 시장별 meta)")
    check(isinstance(j.get("items"), list) and "state_counts" in j and "summary" in j, "기존 응답 키 유지 (하위 호환)")
    j = c.get("/api/screener/trend-signal-logs?market=US&status=closed&limit=5").get_json()
    check(j["status"] == "closed" and all(x["market"] == "US" and x["status"] == "closed" for x in j["items"]) and j["summary"] is not None,
          "trend-signal-logs: market · status 필터 + summary")
    j = c.get("/api/screener/trend-signal-logs?limit=9999").get_json()
    check(j["limit"] == 200, "limit 상한 200")
    clean()

# ── 5-2) sa-v285: 새 기준일 이후 포착은 종가 < 50일선(ma50_break) 하나로만 청산 ──────────────────────
with A.app.app_context():
    clean()
    S0 = TS.SIG_MA50_SINCE
    check([TS._exit_ma_for(x) for x in (S0 - timedelta(days=1), S0, S0 + timedelta(days=30), None)] == [20, 50, 50, 50], "날짜 분기: 12/25 까지 20일선 · 12/26 부터 50일선")

    def pair(name, closes, **kw):
        """같은 가격 흐름을 포착일만 다르게 두 번: (예전 기준 기록, 새 기준 기록). 포착일 = 70번째 봉."""
        out = []
        for t, start in ((f"ZZF{name}O.KS", "2026-01-05"), (f"ZZF{name}N.KS", "2026-09-25")):
            d_ = mk(closes, start=start, **kw)
            mklog(t, "KR", d_.index[69].date())
            TS.update_signal_logs("KR", {t: d_}, [])
            out.append((get(t, "setup_60"), d_))
        return out
    rise = [100.0 + 0.5 * k for k in range(70)]                          # 마지막 134.5 · 20일선 약 130 · 50일선 약 122
    # (a) 20일선만 깬 되밀림: 예전 기준은 청산, 새 기준은 보유
    (o, _), (n, dn) = pair("A", rise + [135.0, 127.0, 126.0])
    check(dn.index[69].date() >= S0, f"새 기준 시험 포착일 {dn.index[69].date()}")
    check(o.status == "closed" and o.exit_reason == "ma20_break" and n.status == "open" and n.exit_reason is None, f"20일선 아래 · 50일선 위 → 예전 청산 / 새 기준 보유 ({o.exit_reason}, {n.status})")
    # (b) 50일선 아래로 처음 마감한 날 청산
    cb = rise + [135.0, 127.0, 121.0, 90.0]
    _, (n, dn) = pair("B", cb)
    ma50 = pd.Series(cb).rolling(50).mean()
    check(cb[71] > ma50[71] and cb[72] < ma50[72] and n.status == "closed" and n.exit_reason == "ma50_break" and n.exit_date == dn.index[72].date()
          and n.exit_price == 121.0 and n.hold_days == 3, f"종가 < 50일선 첫날 ma50_break ({n.exit_reason}, {n.exit_date})")
    check(n.final_ret_pct == round((121.0 / n.entry_price - 1) * 100 - n_fee, 2) if (n_fee := TS._sig_fee_for("KR", n.ticker, n.name, n.signal_date)) else False, f"비용 차감 ({n.final_ret_pct})")
    # (c) +20% 뒤 고점 -10% 되밀림: 새 기준에는 트레일링이 없다
    (o, _), (n, _) = pair("C", [100.0] * 70 + [100.0, 105.0, 110.0, 115.0, 120.0, 107.5])
    check(o.exit_reason == "trail_10pct" and n.status == "open" and n.mfe_pct == 20.0, f"고점 -10.4% → 예전만 청산 ({o.exit_reason}, {n.status})")
    # (d) 종가가 빈 날은 빼고 센 50일 — 화면용 상태(_ma50)와 같은 식
    cd = rise[:60] + [float("nan")] + rise[60:69] + [135.0, 127.0, 121.0]
    df_ = mk(cd, opens=[100.0] * len(cd), start="2026-09-25")
    want = TS._ma50(df_["Close"].dropna().to_numpy(dtype=float))
    mklog("ZZFDN.KS", "KR", df_.index[69].date())
    TS.update_signal_logs("KR", {"ZZFDN.KS": df_}, [])
    n = get("ZZFDN.KS", "setup_60")
    check((n.exit_reason == "ma50_break") == (121.0 < want), f"빈 봉이 있어도 화면 50일선과 같은 판정 ({n.exit_reason}, 50일선 {want:.1f})")
    # (e) 봉이 50개가 안 되면 매도선이 없어 청산하지 않는다
    short = mk([100.0] * 30 + [100.0, 80.0], start="2026-11-20")
    mklog("ZZFEN.KS", "KR", short.index[29].date())
    TS.update_signal_logs("KR", {"ZZFEN.KS": short}, [])
    check(get("ZZFEN.KS", "setup_60").status == "open", "상장 50거래일 미만 → 50일선 없음 → 보유")
    clean()

# ── 6) sa-v230: 수수료 v2(B12) · 월별 메타(D2) · 지수 초과수익(D1) · _on_roi_batch 격리 ──────────────
with A.app.app_context():
    clean()
    V2 = TS.SIG_FEE_V2_SINCE
    check(TS.SIG_FEE == {"KR": 0.43, "US": 0.40} and TS.SIG_FEE_LEGACY == {"KR": 0.25, "US": 0.10}, "SIG_FEE v2 · LEGACY 상수")
    check(TS._sig_fee_for("KR", "ZZX.KS", None, V2) == 0.43 and TS._sig_fee_for("US", "ZZX", None, V2) == 0.40, "기준일 이후 → 신기준")
    check(TS._sig_fee_for("KR", "ZZX.KS", None, V2 - timedelta(days=1)) == 0.25
          and TS._sig_fee_for("US", "ZZX", None, V2 - timedelta(days=1)) == 0.10, "기준일 이전 → 구기준")
    check(TS._sig_fee_for("KR", "069500.KS", None, V2) == 0.23 and TS._sig_fee_for("KR", "999999.KS", "KODEX 반도체", V2) == 0.23,
          "한국 ETF(코드 · 브랜드 이름) → 0.23")
    check(TS._sig_fee_for("KR", "ZZX.KS") == 0.43, "포착일 없음 → 신기준")

    # (a) 신기준 기록 수익률: 포착일 ≥ 기준일
    flat = [100.0] * 70
    cl = flat + [104.0, 106.0, 105.0]
    op = flat + [100.0, 104.0, 106.0]
    dfn = mk(cl, opens=op, start="2026-09-10")
    sig_new = dfn.index[69].date()
    check(sig_new >= V2, f"시험 포착일 {sig_new} ≥ 기준일")
    for t, m in (("ZZFN.KS", "KR"), ("ZZFU", "US")):
        mklog(t, m, sig_new)
        TS.update_signal_logs(m, {t: dfn}, [])
    kn, un = get("ZZFN.KS", "setup_60"), get("ZZFU", "setup_60")
    check(kn.current_ret_pct == 4.57 and un.current_ret_pct == 4.6, f"신기준 한국 +5%-0.43 · 미국 +5%-0.40 ({kn.current_ret_pct}, {un.current_ret_pct})")
    # (b) 구기준 기록(포착일 < 기준일)은 open 이어도 0.25 유지
    dfo = mk(cl, opens=op)
    mklog("ZZFO.KS", "KR", dfo.index[69].date())
    TS.update_signal_logs("KR", {"ZZFO.KS": dfo}, [])
    ko = get("ZZFO.KS", "setup_60")
    check(ko.status == "open" and ko.current_ret_pct == 4.75, f"구기준 open 기록은 0.25 유지 ({ko.current_ret_pct})")
    # (c) 기존 closed 행은 손대지 않음
    oc = mklog("ZZFQ.KS", "KR", sig_new, status="closed", entry_date=dfn.index[70].date(), entry_price=100.0)
    oc.exit_reason, oc.final_ret_pct, oc.exit_date = "ma20_break", -1.11, dfn.index[-1].date()
    A.db.session.commit()
    TS.update_signal_logs("KR", {"ZZFQ.KS": dfn}, [])
    check(get("ZZFQ.KS", "setup_60").final_ret_pct == -1.11, "closed 행 무변경 (신기준일 이후여도)")

    # (d) 신규 기록 → 월별 메타에 fee_pct · score_parts (use_mem=False)
    CACHE.put_mem.clear(); CACHE.get_mem.clear()
    d0 = TS.market_today("KR")
    x = res("ZZFM.KS", d0, None, None, score=72)
    x.update(tech_score=30, momentum_score=25, fund_score=17, rs_score=12.3, rs_pct=8.0)
    st = TS.update_signal_logs("KR", {}, [x])
    row = get("ZZFM.KS", "setup_60")
    key = f"{TS.SIG_META_PREFIX}{d0.strftime('%Y-%m')}"
    ent = (CACHE.store.get(key) or {}).get(str(row.id)) or {}
    check(st.get("new") == 1 and st.get("meta") == 1, f"신규 1건 · 메타 1건 ({st})")
    check(ent.get("fee_pct") == 0.43 and ent.get("score_parts") == {"total": 72, "tech": 30, "momentum": 25, "fund": 17,
                                                                     "rs_score": 12.3, "rs_pct": 8.0, "trend_state": None},
          f"메타 fee_pct · score_parts ({ent})")
    check(CACHE.put_mem and all(u is False for _, u, *_ in CACHE.put_mem) and all(u is False for _, u in CACHE.get_mem),
          "메타 읽기 · 쓰기 모두 use_mem=False")
    check(all(k.startswith("trend_sig_meta:") and ttl == 365 * 86400 for k, _, _, ttl in CACHE.put_mem), "월별 키 · TTL 365일")

    # (e) 요약: 신기준 환산 · 지수 결측 폴백
    rows = [kn, ko]
    fs = TS.forward_summary_of(rows, meta={})
    check(fs["avg_ret_pct"] == round((4.57 + 4.75) / 2, 2) and fs["avg_ret_pct_v2_fee"] == 4.57,
          f"avg_ret_pct(적용 비용) · avg_ret_pct_v2_fee(구기준 -0.18%p) ({fs['avg_ret_pct']}, {fs['avg_ret_pct_v2_fee']})")
    check(fs["bm_paired_count"] == 0 and fs["avg_bm_ret_pct"] is None and fs["avg_excess_ret_pct"] is None and fs["excess_win_rate"] is None,
          "지수 값 없으면 초과수익 None · 0건")
    fu = TS.forward_summary_of([un], meta={})
    check(fu["avg_ret_pct_v2_fee"] == 4.6, "미국 신기준 기록은 환산 그대로")
    meta = {str(kn.id): {"bm_ret_pct": 2.0, "excess_ret_pct": 2.57}, str(ko.id): {"bm_ret_pct": 6.0, "excess_ret_pct": -1.25}}
    fs = TS.forward_summary_of(rows, meta=meta)
    check(fs["bm_paired_count"] == 2 and fs["avg_bm_ret_pct"] == 4.0 and fs["avg_excess_ret_pct"] == 0.66 and fs["excess_win_rate"] == 50.0
          and fs["excess_wins"] == 1, f"지수 평균 4.0 · 초과 평균 0.66 · 초과 승률 50% ({fs['avg_excess_ret_pct']})")
    um = {str(un.id): {"bm_ret_pct": 1.0, "excess_ret_pct": 3.6}}
    fu = TS.forward_summary_of([un], meta=um)
    mg = TS.merge_forward([fs, fu])
    check(mg["bm_paired_count"] == 3 and mg["avg_excess_ret_pct"] == round((2.57 - 1.25 + 3.6) / 3, 2) and mg["excess_win_rate"] == 66.7
          and mg["avg_ret_pct_v2_fee"] == round((4.57 + 4.57 + 4.6) / 3, 2), f"merge_forward 합계 기반 합산 ({mg['avg_excess_ret_pct']}, {mg['avg_ret_pct_v2_fee']})")
    check(TS.merge_forward([fs, None])["avg_excess_ret_pct"] == fs["avg_excess_ret_pct"], "None 섞여도 합산")

    # (f) 지수 수익률 헬퍼
    ser = [{"date": "2026-12-14", "close": 100.0}, {"date": "2026-12-15", "close": 102.0}, {"date": "2026-12-18", "close": 105.0}]
    check(TS._bm_return(ser, date(2026, 12, 14), date(2026, 12, 18)) == 5.0, "진입 · 종료 종가 → +5%")
    check(TS._bm_return(ser, date(2026, 12, 16), date(2026, 12, 20)) == round((105 / 102 - 1) * 100, 2), "주말 · 결측 → 이하 가장 가까운 거래일")
    check(TS._bm_return(ser, date(2026, 12, 1), date(2026, 12, 18)) is None, "진입일 5일 안 종가 없음 → None")
    check(TS._bm_return([], date(2026, 12, 14), date(2026, 12, 18)) is None and TS._bm_return(ser, None, date(2026, 12, 18)) is None, "빈 시계열 · 날짜 없음 → None")

    # (g) update_signal_benchmarks: 1회 조회 · 저장 · closed 재계산 생략 · 조회 실패 조용히 종료
    calls = []
    entry = dfn.index[70].date()
    last = dfn.index[-1].date()
    bm_ser = [{"date": entry.isoformat(), "close": 200.0}, {"date": last.isoformat(), "close": 210.0}]

    def fake_bm(sym, lookback_days=400):
        calls.append((sym, lookback_days))
        return bm_ser
    TS.D["fetch_benchmark"] = fake_bm
    st = TS.update_signal_benchmarks("KR", today=last)
    mkey = f"{TS.SIG_META_PREFIX}{sig_new.strftime('%Y-%m')}"
    e1 = CACHE.store.get(mkey, {}).get(str(kn.id)) or {}
    check(calls == [("^KS11", 400)], f"한국 → ^KS11 · lookback 400 1회 ({calls})")
    check(e1.get("bm_ret_pct") == 5.0 and e1.get("excess_ret_pct") == round(4.57 - 5.0, 2) and e1.get("bm_end_date") == last.isoformat(),
          f"open 기록 지수 +5% · 초과 -0.43 ({e1})")
    eq = CACHE.store.get(mkey, {}).get(str(get("ZZFQ.KS", "setup_60").id)) or {}
    check(eq.get("bm_ret_pct") is not None and eq.get("excess_ret_pct") == round(-1.11 - eq["bm_ret_pct"], 2), "closed 기록도 1회 계산")
    st2 = TS.update_signal_benchmarks("KR", today=last)
    check(st2.get("skipped_closed", 0) >= 1, f"이미 지수 값 있는 closed 는 건너뜀 ({st2})")
    TS.update_signal_benchmarks("US", today=last)
    check(calls[-1][0] == "^GSPC", "미국 → ^GSPC")

    def bad_bm(sym, lookback_days=400):
        raise TimeoutError("network")
    TS.D["fetch_benchmark"] = bad_bm
    check(TS.update_signal_benchmarks("KR", today=last) == {"skipped": "fetch_error"}, "지수 조회 실패 → 예외 없이 종료")
    TS.D["fetch_benchmark"] = lambda s, lookback_days=400: []
    check(TS.update_signal_benchmarks("KR", today=last) == {"skipped": "empty"}, "빈 지수 → 종료")

    # (h) 조회 API: 외부 호출 0 · 메타 조인 · 수수료 기준 노출
    TS.D["fetch_benchmark"] = bad_bm
    j = A.app.test_client().get("/api/screener/trend-signal-logs?market=KR&limit=200").get_json()
    it = next((x for x in j["items"] if x["id"] == kn.id), None)
    check(j["fee_pct"] == {"KR": 0.43, "US": 0.40} and j["fee_v2_since"] == V2.isoformat(), "API fee_pct · fee_v2_since")
    check(it is not None and it["bm_ret_pct"] == 5.0 and it["excess_ret_pct"] == -0.43 and it["fee_pct"] == 0.43, f"API 항목 지수 · 초과 · 비용 ({it and it['bm_ret_pct']})")
    check("avg_excess_ret_pct" in j["summary"] and "avg_ret_pct_v2_fee" in j["summary"] and j["summary"]["bm_paired_count"] >= 1, "API 요약 새 필드")

    # (i) _on_roi_batch: 벤치마크 예외에도 ROI 정상 · ROI 예외에도 벤치마크 실행 후 다시 올림
    import bots.bot_engine as BE
    check(BE.D.get("roi_batch") is A._on_roi_batch, "봇 roi_batch = _on_roi_batch 래퍼")
    seen = []
    orig_roi, orig_bm = A.bot_report.on_batch, TS.update_signal_benchmarks
    try:
        A.bot_report.on_batch = lambda m, d: seen.append(("roi", m)) or "ok"

        def boom(m, today=None):
            seen.append(("bm", m))
            raise RuntimeError("bm fail")
        TS.update_signal_benchmarks = boom
        r = A._on_roi_batch("KR", {})
        check(r == "ok" and seen == [("roi", "KR"), ("bm", "KR")], f"벤치마크 예외 → ROI 결과 그대로 · 예외 삼킴 ({seen})")
        seen.clear()

        def roi_boom(m, d):
            seen.append(("roi", m))
            raise ValueError("roi fail")
        A.bot_report.on_batch = roi_boom
        TS.update_signal_benchmarks = lambda m, today=None: seen.append(("bm", m))
        try:
            A._on_roi_batch("US", {})
            raised = False
        except ValueError:
            raised = True
        check(raised and seen == [("roi", "US"), ("bm", "US")], "ROI 예외 → 벤치마크는 실행 후 예외 다시 올림")
    finally:
        A.bot_report.on_batch, TS.update_signal_benchmarks = orig_roi, orig_bm
    TS.D.pop("fetch_benchmark", None)
    clean()

print(f"\n{passed} passed, {failed} failed")


def test_all_checks_passed():
    assert failed == 0


if __name__ == "__main__":
    sys.exit(1 if failed else 0)
