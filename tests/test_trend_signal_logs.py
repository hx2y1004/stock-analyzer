"""추세 셋업 신호 전진(Forward) 검증 기록 trend_signal_logs 단위 테스트 (네트워크 없음).

  1) 신규 pending 생성 (상승 임박 · 상승 지속 초입 3거래일 이하 · 유효 셋업 60) + (종목, 신호) 중복 방지
  2) 포착 다음 첫 유효 시가로 체결 (NaN 시가는 건너뜀) · 5거래일 동안 유효 시가가 없으면 정리
  3) MFE(고가) · MAE(저가) · 왕복 비용 차감 (한국 0.25% · 미국 0.10%)
  4) 청산: 종가 -7% 손절 → 종가 < MA60 → 보유 60거래일 만기 (우선순위)
     · 상승 임박(turning_up)은 체결 후 종가 > MA60 을 한 번 본 뒤에만 60일선 이탈 청산
  5) forward_summary 집계 (시장별 · 합산 · 신호 종류별) · /api/screener/trend-setups · /api/screener/trend-signal-logs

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
    # 70거래일 100 횡보 → MA60 = 100 근처 (이후 봉이 손절 · MA60 판정에 쓰임)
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

    # ── 4) 청산 판정 ─────────────────────────────────────────────────────────────────
    up = [100.0 + 0.2 * k for k in range(70)]                  # 완만한 상승 → MA60 은 종가보다 아래
    # (a) -7% 손절: 60일선이 한참 아래(≈83)인 종목, 진입 100 → 종가 92.9 (-7.1%)
    e = 100.0
    stop_c = [80.0] * 60 + [100.0] * 10 + [e, e * 0.95, e * 0.929, e * 0.9]
    dfc = mk(stop_c)
    mklog("ZZFC.KS", "KR", dfc.index[69].date())
    TS.update_signal_logs("KR", {"ZZFC.KS": dfc}, [])
    r = get("ZZFC.KS", "setup_60")
    check(r.status == "closed" and r.exit_reason == "stop_loss" and r.exit_date == dfc.index[72].date(),
          f"종가 -7% 이하 첫날 손절 ({r.status}, {r.exit_reason}, {r.exit_date})")
    check(r.final_ret_pct == round((e * 0.929 / r.entry_price - 1) * 100 - 0.25, 2) and r.hold_days == 3, f"손절 수익률 비용 차감 · 보유 3일 ({r.final_ret_pct})")
    check(r.mae_pct is not None and r.mae_pct > -10, "청산 뒤 봉(-10%)은 MAE 에 반영 안 함")
    # (b) MA60 이탈: 진입 110 → 종가 104 (-5.5%, 손절선 위) < MA60
    dn = [105.0] * 60 + [110.0] * 10                           # MA60 ≈ 105.8 (진입 110 대비 -3.8%)
    dfd = mk(dn + [110.0, 108.0, 104.0])
    mklog("ZZFD.KS", "KR", dfd.index[69].date())
    TS.update_signal_logs("KR", {"ZZFD.KS": dfd}, [])
    r = get("ZZFD.KS", "setup_60")
    check(r.status == "closed" and r.exit_reason == "ma60_break" and r.exit_price == 104.0, f"종가 < MA60 → ma60_break ({r.exit_reason}, {r.exit_price})")
    # (c) 손절과 MA60 이탈이 같은 날이면 손절 우선
    mklog("ZZFE.KS", "KR", mk(dn).index[69].date())
    TS.update_signal_logs("KR", {"ZZFE.KS": mk(dn + [110.0, 100.0])}, [])
    check(get("ZZFE.KS", "setup_60").exit_reason == "stop_loss", "-9% 와 MA60 이탈 동시 → stop_loss 우선")
    # (d) 60거래일 만기: 꾸준히 오르는 종목
    long_c = up + [up[-1] + 0.1 * k for k in range(1, 70)]
    dff = mk(long_c)
    mklog("ZZFF", "US", dff.index[69].date())
    TS.update_signal_logs("US", {"ZZFF": dff}, [])
    r = get("ZZFF", "setup_60")
    check(r.status == "closed" and r.exit_reason == "max_hold_60d" and r.hold_days == 60 and r.exit_date == dff.index[129].date(),
          f"체결일 포함 60거래일째 만기 ({r.exit_reason}, {r.hold_days}, {r.exit_date})")
    # (e) 59거래일이면 아직 보유
    mklog("ZZFG", "US", dff.index[69].date())
    TS.update_signal_logs("US", {"ZZFG": mk(long_c[:129])}, [])
    r = get("ZZFG", "setup_60")
    check(r.status == "open" and r.hold_days == 59 and r.exit_reason is None, f"59거래일 → open 유지 ({r.status}, {r.hold_days})")
    # (f) 청산된 종목은 다시 포착되면 새 기록 가능
    st = TS.update_signal_logs("KR", {}, [res("ZZFC.KS", date(2026, 5, 4), None, None, score=72)])
    check(st.get("new") == 1 and L.query.filter_by(ticker="ZZFC.KS").count() == 2, "청산 뒤 재포착 → 새 pending 1건")

    # (g) 상승 임박(turning_up)은 60일선 아래에서 포착될 수 있다 → 체결 후 종가 > MA60 을 한 번 본 뒤에만 ma60_break
    tu = [110.0] * 60 + [100.0] * 10                          # 포착일 MA60 ≈ 108.3, 진입 100 (60일선 아래)
    tail = [100.0, 101.0, 103.0, 112.0, 113.0, 104.0]          # 112 에서 60일선 돌파 → 104 에서 다시 이탈
    dft = mk(tu + tail)
    mklog("ZZFT", "US", dft.index[69].date(), st="turning_up")
    TS.update_signal_logs("US", {"ZZFT": mk(tu + tail[:1])}, [])
    r = get("ZZFT", "turning_up")
    check(r.status == "open" and r.exit_reason is None, f"turning_up: 60일선 아래 진입 당일 청산 안 함 ({r.status}, {r.exit_reason})")
    TS.update_signal_logs("US", {"ZZFT": mk(tu + tail[:3])}, [])
    r = get("ZZFT", "turning_up")
    check(r.status == "open" and r.hold_days == 3, f"turning_up: 60일선 아래 3일째도 보유 ({r.status}, {r.hold_days})")
    TS.update_signal_logs("US", {"ZZFT": mk(tu + tail[:5])}, [])
    check(get("ZZFT", "turning_up").status == "open", "turning_up: 60일선 돌파 후 위에 있으면 보유")
    TS.update_signal_logs("US", {"ZZFT": dft}, [])
    r = get("ZZFT", "turning_up")
    check(r.status == "closed" and r.exit_reason == "ma60_break" and r.exit_date == dft.index[75].date() and r.exit_price == 104.0,
          f"turning_up: 60일선 돌파 뒤 재이탈에서 ma60_break ({r.exit_reason}, {r.exit_date})")
    # 같은 흐름이라도 setup_60 은 예전처럼 진입 당일 ma60_break (변경 없음)
    mklog("ZZFU", "US", dft.index[69].date(), st="setup_60")
    TS.update_signal_logs("US", {"ZZFU": dft}, [])
    r = get("ZZFU", "setup_60")
    check(r.exit_reason == "ma60_break" and r.exit_date == dft.index[70].date(), f"setup_60 은 즉시 ma60_break 유지 ({r.exit_date})")
    # turning_up 이 60일선 위로 못 올라가도 -7% 손절은 그대로
    mklog("ZZFV", "US", dft.index[69].date(), st="turning_up")
    TS.update_signal_logs("US", {"ZZFV": mk(tu + [100.0, 97.0, 92.5])}, [])
    r = get("ZZFV", "turning_up")
    check(r.exit_reason == "stop_loss" and r.exit_date == dft.index[72].date(), f"turning_up: 60일선 아래라도 -7% 손절 ({r.exit_reason})")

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

print(f"\n{passed} passed, {failed} failed")


def test_all_checks_passed():
    assert failed == 0


if __name__ == "__main__":
    sys.exit(1 if failed else 0)
