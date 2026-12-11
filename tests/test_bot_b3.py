"""sa-v210 B3 변형 — 공격형 모멘텀 (AI) · 기준선 정량 한 · 미 분리 + 1회 무리셋 재판단 단위 테스트 (네트워크 없음).

  1) 파라미터: 10% × 10종목(KR 5 · US 5) · 하루 신규 시장별 3 · kr_short_rs · kr_rs_exit_rank 20, 두 봇 동일 · 1회 params 동기화
  2) local_short_rs: 한국만 · 20일 평균 거래대금 100억↑ · 0.6×20일 + 0.4×5일 수익률 순위
  3) 한국 진입: 단기 RS 6위 안 · 손절/목표/손익비 None · KOSPI 120일선 아래면 신규 없음 · 근거(path · 순위 · 국면)
  4) 청산: 한국 RS 20위 밖 RS_EXIT · 120일선 이탈 REGIME_EXIT · 한국은 20일선 청산 없음 · 미국은 20일선 청산 유지
  5) b3_rebalance: 대기 취소 · 청산 · 보유 이관(stop None) · 비중 초과 부분 매도 · 멱등
  6) API: _v2_pos_meta 한국 · 미국 · _bot_summary 문구 · 장중 돌파 한국 비활성
모든 DB 검사는 격리된 메모리 DB.
실행:  python tests/test_bot_b3.py      (저장소 루트에서 · pytest 도 가능)
"""
import json
import os
import socket
import sys
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for k in ("BOT_SCHEDULER", "SECTORMAP_SCHEDULER", "SCREENER_SCHEDULER", "TRENDS_SCHEDULER"):
    os.environ.setdefault(k, "0")
os.environ.setdefault("DISCLOSURES_ENABLED", "0")
os.environ.setdefault("FLASK_SECRET_KEY", "test-only-key")

import numpy as np
import pandas as pd

passed = failed = 0


def check(cond, msg):
    global passed, failed
    if cond:
        passed += 1
        print("✓", msg)
    else:
        failed += 1
        print("✗", msg)


class NoNetwork:
    def __enter__(self):
        self.calls, self._orig = [], socket.socket.connect

        def deny(sock, addr, _self=self):
            _self.calls.append(addr)
            raise OSError("network disabled in test")
        socket.socket.connect = deny
        return self

    def __exit__(self, *a):
        socket.socket.connect = self._orig


import app as A
import bots.bot_engine as BE
import bots.bot_intraday as BI
import bots.bot_trader as BT

AS_OF = date(2026, 11, 19)


def bars(closes, end=AS_OF, vol=2e6):
    c = np.asarray(closes, dtype=float)
    v = np.full(len(c), float(vol)) if np.isscalar(vol) else np.asarray(vol, dtype=float)
    return pd.DataFrame({"Open": c * 0.998, "High": c * 1.004, "Low": c * 0.996, "Close": c, "Volume": v},
                        index=pd.bdate_range(end=end, periods=len(c)))


# ── 1) 파라미터 ──────────────────────────────────────────────────────────────────
pa, pb = BE.strategy_params("aggressive_momentum"), BE.strategy_params("baseline_quant")
r, e, x_ = pa["risk"], pa["entry"], pa["exit"]
check(pa == pb, "두 봇 파라미터 100% 동일 (기준선 = 공격형 복사)")
check(r["max_weight"] == 0.10 and r["max_positions"] == 10 and r["market_max_positions"] == {"KR": 5, "US": 5}
      and r["max_new_per_day"] == 3 and r["max_sector_weight"] == 0.35 and r["mdd_kill_pct"] == -15.0,
      "risk: 10% · 10종목(KR 5 · US 5) · 하루 신규 3 · 섹터 35% · MDD -15%")
k = e["kr_short_rs"]
check(e["regime_ma"] == 120 and e["breakout_days"] == 20 and e["rs_pct_max"] == 15.0
      and k == {"ret_long_days": 20, "ret_short_days": 5, "w_long": 0.6, "w_short": 0.4, "min_turnover_krw": 10_000_000_000, "rs_rank_max": 6},
      "entry: 120일선 · 20일 돌파 · RS 15% · kr_short_rs(20/5일 · 0.6/0.4 · 100억 · 6위)")
check(x_["mode"] == "b4" and x_["stop_pct"] == 7.0 and x_["trail_trigger_pct"] == 15.0 and x_["trail_pct"] == 10.0
      and x_["kr_rs_exit_rank"] == 20 and x_["regime_exit"] is True and x_["rr_min"] == 0,
      "exit: b4 · 손절 7% · +15%/-10% 트레일링 · 한국 RS 20위 · 120일선 청산")
st_a = {"key": "aggressive_momentum", "kind": "b4", "params": pa, "use_ai": True}
st_b = {"key": "baseline_quant", "kind": "b4", "params": pb, "use_ai": False}
tot, caps = BE.market_new_caps(st_a)
check(caps == {"KR": 3, "US": 3} and tot == 6, f"하루 신규: 시장별 3건 독립 (한국이 미국 몫을 쓰지 않음) {caps} · {tot}")

# ── 2) local_short_rs ────────────────────────────────────────────────────────────
n = 130
kr = [f"ZZB{i:02d}.KS" for i in range(1, 15)]
data = {}
for i, t in enumerate(kr):                                         # 뒤 종목일수록 20일 상승폭이 크다
    base = np.full(n, 10_000.0)
    base[-21:] = np.linspace(10_000, 10_000 * (1 + 0.01 * (i + 1)), 21)
    data[t] = bars(base, vol=2e6)                                   # 20일 평균 거래대금 ≈ 200억
data["ZZBLOW.KS"] = bars(np.r_[np.full(n - 21, 10_000.0), np.linspace(10_000, 15_000, 21)], vol=5e5)   # ≈ 50억 → 제외
data["ZZBUS"] = bars(np.r_[np.full(n - 21, 100.0), np.linspace(100, 200, 21)], vol=1e8)               # 미국 → 제외
srs = BE.local_short_rs(data, cfg=k)
check("ZZBLOW.KS" not in srs and "ZZBUS" not in srs and len(srs) == 14,
      f"100억 미만 · 미국 종목 제외 → 한국 14종목 순위 ({len(srs)})")
c = data["ZZB14.KS"]["Close"].astype(float)
want = 0.6 * (c.iloc[-1] / c.iloc[-21] - 1) * 100 + 0.4 * (c.iloc[-1] / c.iloc[-6] - 1) * 100
check(srs["ZZB14.KS"]["short_rs_rank"] == 1 and abs(srs["ZZB14.KS"]["short_rs_score"] - round(want, 2)) < 1e-6
      and srs["ZZB01.KS"]["short_rs_rank"] == 14 and srs["ZZB14.KS"]["turnover20"] > 1e10,
      f"점수 = 0.6×20일 + 0.4×5일 수익률 · 높은 순 1위 ({srs['ZZB14.KS']})")

# ── 3) 한국 진입 정량 · 손절 없음 ─────────────────────────────────────────────────────
xk = {"market": "KR", "close": 10_100.0, "vol_ratio": 1.2, "atr": 100.0, "short_rs_rank": 6, "short_rs_pct": 40.0,
      "short_rs_score": 9.0, "turnover20": 2e10}
qa, qb = BE.quant_pass(st_a, xk), BE.quant_pass(st_b, xk)
check(qa[0] and qa[1] == "kr_short_rs" and qa[:3] == qb[:3] and qa[3]["short_rs_rank"] == 6,
      "한국 단기 RS 6위 → 통과 (path kr_short_rs, 두 봇 동일)")
check(not BE.quant_pass(st_a, dict(xk, short_rs_rank=7))[0] and not BE.quant_pass(st_a, dict(xk, short_rs_rank=None))[0],
      "7위 · 순위 밖(100억 미만) → 탈락")
check(BE.plan_levels(st_a, "kr_short_rs", xk, {}) == (10_100.0, None, None, None, None),
      "plan_levels(한국): 손절 · 목표가 · 손익비 None")
xu = {"market": "US", "close": 105.0, "high20": 100.0, "rs_pct": 10.0, "rs_rank": 3, "vol_ratio": 1.5, "atr": 2.0}
check(BE.quant_pass(st_a, xu)[1] == "b4_breakout" and abs(BE.plan_levels(st_a, "b4_breakout", xu, {})[1] - 105 * 0.93) < 1e-9,
      "미국은 기존 B4 돌파 + 손절 -7% 그대로")

# ── 격리 메모리 DB ────────────────────────────────────────────────────────────────
from flask import Flask

iso = Flask("iso_b3")
iso.config.update(SQLALCHEMY_DATABASE_URI="sqlite:///:memory:", SQLALCHEMY_TRACK_MODIFICATIONS=False)
A.db.init_app(iso)
S, U, Stg, P, PH, T, AC = (A.AiSignal, A.User, A.BotStrategy, A.BotPosition, A.PaperHolding, A.Transaction, A.AiCache)


class FakeCache:
    def __init__(self):
        self.store = {}

    def put(self, key, ticker, typ, payload, model=None, ttl=None, **kw):
        self.store[key] = payload

    def get(self, key, use_mem=True):
        return (self.store[key], None) if key in self.store else None

    def invalidate(self, key):
        self.store.pop(key, None)

    def single_flight(self, key, fn, wait_timeout=None):
        return fn()

    def inflight(self, key):
        return False


def mk_sig(key, t, status="ACTIVE", market="KR", stop=None, fill=10_000.0, filled=date(2026, 11, 10), ev=None, sd=date(2026, 11, 9)):
    s = S(strategy_key=key, ticker=t, name=t, market=market, side="BUY", signal_date=sd, price_at_signal=fill, entry_price=fill,
          stop_price=stop, target_price=None, status=status, fill_price=(fill if status == "ACTIVE" else None),
          filled_date=(filled if status == "ACTIVE" else None), peak_price=(fill if status == "ACTIVE" else None),
          evidence_json=json.dumps(ev or {"path": "b4_breakout", "params": pa}))
    A.db.session.add(s)
    A.db.session.flush()
    return s


saved_be = {k_: getattr(BE, k_) for k_ in ("fundamentals", "_news_for", "_drop_unfinished_bar", "universe", "_budget_add",
                                            "_budget_used", "_ai_pace")}
saved_d = dict(BE.D)
saved_sleep = BE.time.sleep
saved_bt = dict(BT.D)
try:
    with iso.app_context():
        A.db.create_all()
        fc = FakeCache()
        BE.D.update(ai_cache=fc)
        BE.seed_strategies()
        for key in ("aggressive_momentum", "baseline_quant"):
            A.db.session.add(U(provider="bot", provider_id=key, name=key, nickname=key, is_public=True,
                               cash_balance=100_000_000, initial_capital=100_000_000))
        A.db.session.commit()

        # ── 1') params 1회 동기화 ──
        old = dict(pa, risk={"max_weight": 0.16, "max_positions": 6, "max_new_per_day": 3, "max_sector_weight": 0.35, "mdd_kill_pct": -15.0},
                   entry={"breakout_days": 20, "rs_pct_max": 15.0})
        for key in ("aggressive_momentum", "baseline_quant"):
            Stg.query.filter_by(key=key).first().params_json = json.dumps(dict(old, tuned_x=1))
        A.db.session.commit()
        deps0 = {"db": A.db, "AiCache": AC, "BotStrategy": Stg}
        r1 = BE.sync_b3_params(deps0)
        pr = json.loads(Stg.query.filter_by(key="aggressive_momentum").first().params_json)
        check(r1 == "done" and pr["risk"]["max_weight"] == 0.10 and pr["risk"]["market_max_positions"] == {"KR": 5, "US": 5}
              and pr["entry"]["kr_short_rs"]["rs_rank_max"] == 6 and pr["exit"]["kr_rs_exit_rank"] == 20 and pr.get("tuned_x") == 1,
              "sync_b3_params: 예전 6슬롯 · 16% → 10% · 시장별 5슬롯 (다른 키는 유지)")
        Stg.query.filter_by(key="baseline_quant").first().params_json = json.dumps({"tuned": 2})
        A.db.session.commit()
        check(BE.sync_b3_params(deps0) == "skipped" and json.loads(Stg.query.filter_by(key="baseline_quant").first().params_json) == {"tuned": 2},
              "sync_b3_params 2회차: skipped (이후 튜닝 존중)")
        Stg.query.filter_by(key="baseline_quant").first().params_json = json.dumps(BE.strategy_params("baseline_quant"))
        A.db.session.commit()

        # ── 3') 한국 장 마감 배치 통합 ──
        prompts = []
        BE.fundamentals = lambda t, df: {"fund_score": 70, "factors": {}, "earnings_date": None}
        BE._news_for = lambda t: []
        BE._drop_unfinished_bar = lambda m, dd: dd
        BE.universe = lambda m: [(t, t) for t in data if BE.market_of(t) == m]
        BE._budget_add = lambda day, n=1: None
        BE._budget_used = lambda day: 0
        BE._ai_pace = lambda: None
        BE.time.sleep = lambda s: None

        def ai_json(sysm, user, **kw):
            prompts.append(user)
            return {"bull_case": "b", "bear_case": "r", "veto": False, "veto_code": "none", "catalyst_grade": "normal",
                    "summary": "ok", "positives": [], "risks": []}

        BE.D.update(ai_json=ai_json, last_model=lambda: "test",
                    macro_ctx=lambda m, force_refresh=False: {"regime": "neutral", "label": "중립", "score": 0, "line": ""},
                    snapshot_earnings=lambda ts: {}, earnings_peek=lambda t: None, recent_disclosures=lambda t: [],
                    on_features=None, sync=lambda px: {}, snapshot=lambda px: None, notify=lambda a, b: 0,
                    day_change=lambda k_, px: 0.0, split_market=None, drop_decision=None, leading=lambda m, force=False: [],
                    bull=lambda m, vix=None: {}, leading_themes=lambda m, force=False: [], trend_map=None, theme_line=None,
                    roi_batch=None, rs_map=None, regime=None)
        kr_data = {t: v for t, v in data.items() if BE.market_of(t) == "KR"}
        with NoNetwork() as nn:
            res = BE.run_market("KR", data=kr_data, vix=15.0, rs={}, regime=True)
        sigs = {kk: S.query.filter_by(strategy_key=kk, market="KR", status="PENDING").order_by(S.id).all()
                for kk in ("aggressive_momentum", "baseline_quant")}
        got = [x.ticker for x in sigs["baseline_quant"]]
        check(nn.calls == [] and res.get("ok"), "한국 배치: 외부 호출 0 · 정상 종료")
        check(got == ["ZZB14.KS", "ZZB13.KS", "ZZB12.KS"], f"기준선 정량: 단기 RS 1 · 2 · 3위 순 (시장별 하루 신규 3) → {got}")
        check([x.ticker for x in sigs["aggressive_momentum"]] == got, "공격형 (AI): Veto 통과 → 같은 3종목")
        s0 = sigs["aggressive_momentum"][0]
        ev0 = json.loads(s0.evidence_json)
        check(s0.stop_price is None and s0.target_price is None and s0.rr is None, "한국 신호: stop_price · target_price · rr 모두 None")
        check(ev0["path"] == "kr_short_rs" and ev0["short_rs_rank"] == 1 and ev0["turnover20"] > 1e10
              and ev0["regime"] == {"index": "KOSPI", "above_ma120": True} and ev0.get("size_mult") == 1.0
              and ev0.get("vol_20d") and abs(BT.buy_weight(s0, pa["risk"])
                                             - min(0.12, max(0.05, 0.0025 / max(ev0["vol_20d"], 0.005)))) < 1e-9,
              "근거: path · 단기 RS 순위 · 거래대금 · KOSPI 국면 · 일반 재료 비중 = PR 1 변동성 비중 (5~12%)")
        check(any("단기RS순위" in p_ for p_ in prompts) and "ZZBLOW.KS" not in res.get("signals", {}).get("baseline_quant", []),
              "AI 프롬프트에 단기RS순위 · 100억 미만 종목 신호 없음")
        check(res["v2"]["short_rs_count"] == 14 and BE.SHORT_RS_CACHE in fc.store, "summary short_rs_count · ai_cache 단기 RS 저장")
        # 슬롯 상한: 기존 5개가 열려 있으면 신규 없음
        S.query.filter(S.strategy_key.in_(["aggressive_momentum", "baseline_quant"])).delete(synchronize_session=False)
        for i in range(5):
            mk_sig("baseline_quant", f"ZZH{i}.KS", ev={"path": "kr_short_rs"})
        A.db.session.commit()
        check(AC.query.filter_by(cache_key=BE.B3_REBAL_FLAG.format("KR")).first() is not None,
              "첫 한국 배치가 1회 재판단 표시를 남김 (보유 없음 → 표시만)")
        BE.D["sync"] = lambda px: {}
        res2 = BE.run_market("KR", data=kr_data, vix=15.0, rs={}, regime=True)
        check(res2["signals"].get("baseline_quant") == [] and len(res2["signals"].get("aggressive_momentum") or []) == 3,
              "한국 5슬롯 가득(기준선) → 신규 0, 공격형은 3")
        S.query.filter(S.strategy_key.in_(["aggressive_momentum", "baseline_quant"])).delete(synchronize_session=False)
        A.db.session.commit()
        res3 = BE.run_market("KR", data=kr_data, vix=15.0, rs={}, regime=False)
        check(not res3["signals"].get("aggressive_momentum") and not res3["signals"].get("baseline_quant")
              and any("120일선" in z["why"] for z in res3["rejected"].get("baseline_quant", [])),
              "KOSPI 120일선 아래 → B4 쌍 신규 없음 · 사유 기록")
        res4 = BE.run_market("KR", data=kr_data, vix=15.0, rs={}, regime=None)
        check(not res4["signals"].get("baseline_quant"), "국면 자료 없음 → 신규 보류")
        S.query.delete(synchronize_session=False)
        AC.query.filter(AC.cache_key.like("bot_v3_b3_rebalance%")).delete(synchronize_session=False)
        A.db.session.commit()

        # ── 4) 청산 ──
        ST = [s_ for s_ in BE.load_strategies() if s_["kind"] == "b4"]
        a1 = mk_sig("aggressive_momentum", "ZZB01.KS", ev={"path": "kr_short_rs"})        # 14위 → 보유
        a2 = mk_sig("aggressive_momentum", "ZZB02.KS", ev={"path": "kr_short_rs"})
        A.db.session.commit()
        srs_far = dict(srs, **{"ZZB02.KS": dict(srs["ZZB02.KS"], short_rs_rank=25)})
        ex1 = BE.b4_market_exits("KR", ST, srs_far, True, kr_data, AS_OF)
        check([(z["ticker"], z["status"]) for z in ex1] == [("ZZB02.KS", "RS_EXIT")] and a1.status == "ACTIVE"
              and a2.exit_price == float(kr_data["ZZB02.KS"]["Close"].iloc[-1]) and "25위" in a2.status_reason,
              f"단기 RS 25위 → RS_EXIT(그날 종가), 14위 보유 → {ex1}")
        check(BE.b4_market_exits("KR", ST, dict(list(srs.items())[:5]), True, kr_data, AS_OF) == [],
              "단기 RS 자료 10종목 미만 → RS 청산 생략")
        ex2 = BE.b4_market_exits("KR", ST, srs, False, kr_data, AS_OF)
        check([(z["ticker"], z["status"]) for z in ex2] == [("ZZB01.KS", "REGIME_EXIT")], "KOSPI 120일선 이탈 → REGIME_EXIT")
        # 한국은 20일선 청산 없음 · 미국은 유지
        S.query.delete(synchronize_session=False)
        A.db.session.commit()
        drop = np.r_[np.full(100, 10_000.0), np.linspace(10_000, 11_000, 25), [10_700, 10_500, 10_400, 10_300, 10_200]]
        kd = bars(drop)
        ud = bars(drop / 100)
        k1 = mk_sig("aggressive_momentum", "ZZD.KS", fill=10_000.0, filled=kd.index[110].date(), ev={"path": "kr_short_rs"})
        u1 = mk_sig("baseline_quant", "ZZD", market="US", stop=93.0, fill=100.0, filled=ud.index[110].date())
        A.db.session.commit()
        ma20 = float(kd["Close"].rolling(20).mean().iloc[-1])
        BE.track_signals("KR", {"ZZD.KS": kd}, ST)
        BE.track_signals("US", {"ZZD": ud}, ST)
        check(kd["Close"].iloc[-1] < ma20 and k1.status == "ACTIVE", f"한국 종가 < MA20({ma20:,.0f}) 이어도 보유 (20일선 청산 없음)")
        check(u1.status == "MA20_EXIT", f"미국 종가 < MA20 → MA20_EXIT ({u1.status})")
        check(BE._bar_exit(k1, ST[0]["params"]["exit"], 100.0, 101.0, 1.0, False) == (None, None),
              "한국 신호(stop None): 장중 손절 판정 없음")
        check(BI._run("KR", None, [], {}).get("skipped") in ("시간 밖", "B3 한국 단기 RS — 장중 돌파 비활성"),
              "장중 돌파: 한국은 비활성")

        # ── 5) b3_rebalance ──
        S.query.delete(synchronize_session=False)
        A.db.session.commit()
        ua = U.query.filter_by(provider="bot", provider_id="aggressive_momentum").first()
        ua.cash_balance = 84_000_000
        px_a = float(kr_data["ZZB12.KS"]["Close"].iloc[-1])
        held = mk_sig("aggressive_momentum", "ZZB12.KS", stop=9_300.0, fill=10_000.0)          # 단기 RS 3위 → 보유 · 이관
        out_ = mk_sig("aggressive_momentum", "ZZB01.KS", stop=9_300.0, fill=10_000.0)          # 14위 … 30위로 바꿔 청산
        pend_bad = mk_sig("aggressive_momentum", "ZZB05.KS", status="PENDING", stop=9_000.0)  # 10위 → 취소
        pend_ok = mk_sig("aggressive_momentum", "ZZB13.KS", status="PENDING", stop=9_000.0)   # 2위 → 유지 · stop None
        A.db.session.add(P(strategy_key="aggressive_momentum", user_id=ua.id, signal_id=held.id, ticker=held.ticker, name="h",
                           currency="KRW", quantity=1600, entry_price=10_000.0, entry_fx=1.0, status="OPEN"))
        A.db.session.add(PH(user_id=ua.id, ticker=held.ticker, name="h", quantity=1600, purchase_price=10_000.0, currency="KRW"))
        A.db.session.commit()
        srs2 = dict(srs, **{"ZZB01.KS": dict(srs["ZZB01.KS"], short_rs_rank=30)})
        srs2.pop("ZZB01.KS")
        synced = []
        deps = {"db": A.db, "AiCache": AC, "AiSignal": S, "User": U, "PaperHolding": PH, "BotPosition": P, "Transaction": T,
                "sync": lambda px: synced.append(sorted(px)), "fx": lambda: 1400.0}
        tot_before = 84_000_000 + 1600 * px_a
        with NoNetwork() as nn:
            rb = BE.b3_rebalance("KR", kr_data, ST, srs2, True, AS_OF, deps=deps)
        check(nn.calls == [] and rb["status"] == "done", "1회 재판단: done · 외부 호출 0")
        check(out_.status == "RS_EXIT" and synced, f"단기 RS 순위 밖 보유 → RS_EXIT + 계좌 sync 호출 ({out_.status_reason})")
        evh = json.loads(held.evidence_json)
        check(held.status == "ACTIVE" and held.stop_price is None and evh["path"] == "kr_short_rs"
              and evh["migrated_from"] == "b4_breakout" and evh["short_rs_rank"] == 3,
              "상위 보유: 유지 · stop_price None · path kr_short_rs · migrated_from b4_breakout")
        check(pend_bad.status == "CANCELLED" and pend_bad.status_reason.startswith("B3 전략 개편 재판단 취소"),
              f"대기 10위 → CANCELLED ({pend_bad.status_reason})")
        check(pend_ok.status == "PENDING" and pend_ok.stop_price is None, "대기 2위 → 유지 · 손절 제거")
        pos = P.query.filter_by(signal_id=held.id).first()
        hold = PH.query.filter_by(user_id=ua.id, ticker=held.ticker).first()
        tq = max(1, int(tot_before * 0.10 / px_a))
        tx = T.query.filter_by(user_id=ua.id, type="sell").first()
        sold = 1600 - tq
        check(pos.quantity == tq and hold.quantity == tq and tx is not None and tx.quantity == sold
              and tx.note == f"B3 비중 조절 부분 매도 (신호 #{held.id})"
              and abs(A.db.session.get(U, ua.id).cash_balance - (84_000_000 + sold * px_a - round(sold * px_a * 0.0015))) < 1,
              f"비중 {1600 * px_a / tot_before * 100:.1f}% > 11.5% → 목표 {tq}주로 {sold}주 부분 매도 · 현금 반영 · 거래 기록")
        rbv = json.loads(held.evidence_json).get("rebalance") or {}
        check(rbv.get("sold_qty") == sold and BT._rebal(held, "proceeds_krw") > 0 and BT._rebal(held, "cost_krw") > 0,
              "evidence rebalance → 최종 청산 실현손익에 합산(bot_trader._rebal, 초단기 외 봇도)")
        check(AC.query.filter_by(cache_key=BE.B3_REBAL_FLAG.format("KR")).first() is not None
              and BE.b3_rebalance("KR", kr_data, ST, srs2, True, AS_OF, deps=deps)["status"] == "skipped"
              and pos.quantity == tq,
              "표시 저장 · 2회차 skipped (멱등, 추가 매도 없음)")
        check(BE.b3_rebalance("US", {}, ST, {}, None, AS_OF, deps=deps)["status"] == "no_regime"
              and AC.query.filter_by(cache_key=BE.B3_REBAL_FLAG.format("US")).first() is None,
              "국면 자료 없음 → 표시 없이 건너뜀 (다음 배치 재시도)")
        # 미국: 20일선 아래 청산 · 위 보유 · 120일선 아래면 전부 청산
        up = bars(np.linspace(90, 110, 130))
        us_data = {"ZZD": ud, "ZZU": up}
        uu1 = mk_sig("baseline_quant", "ZZD", market="US", stop=93.0, fill=100.0, filled=ud.index[110].date())
        uu2 = mk_sig("baseline_quant", "ZZU", market="US", stop=93.0, fill=100.0, filled=up.index[110].date())
        A.db.session.commit()
        rbu = BE.b3_rebalance("US", us_data, ST, {}, True, AS_OF, deps=deps)
        check(uu1.status == "MA20_EXIT" and uu2.status == "ACTIVE" and uu2.stop_price == 93.0 and rbu["status"] == "done",
              "미국: 종가 < 20일선 → MA20_EXIT · 위 → 보유(손절 유지)")

        # ── 6) API 헬퍼 ──
        meta_k = A._v2_pos_meta("b4", held, "ZZB12.KS", px_a, {}, short_rs={"ZZB12.KS": 4})
        meta_k2 = A._v2_pos_meta("b4", held, "ZZB12.KS", px_a, {}, short_rs=None)
        meta_k3 = A._v2_pos_meta("b4", held, "ZZB12.KS", px_a, {}, short_rs={"ZZX.KS": 1})
        meta_u = A._v2_pos_meta("b4", uu2, "ZZU", 110.0, {"ZZU": {"rs_rank": 2, "ma20": 105.0}})
        check(meta_k["role"] == "kr_short_rs" and meta_k["short_rs_rank"] == 4 and meta_k["to_ma20_pct"] is None
              and meta_k2["short_rs_rank"] == 3 and meta_k3["short_rs_rank"] is None,
              "_v2_pos_meta 한국: 현재 단기 RS 순위 → 없으면 진입 순위 · 순위표에 없으면 '순위 밖'(None)")
        check(meta_u["role"] == "b4_breakout" and meta_u["to_ma20_pct"] == round((105 / 110 - 1) * 100, 2), "_v2_pos_meta 미국: 20일선까지")
finally:
    for k_, v in saved_be.items():
        setattr(BE, k_, v)
    BE.D.clear()
    BE.D.update(saved_d)
    BT.D.clear()
    BT.D.update(saved_bt)
    BE.time.sleep = saved_sleep

with A.app.app_context():
    st_row = type("St", (), {"kind": "b4", "use_ai": True, "key": "aggressive_momentum"})()
    sm = A._bot_summary(st_row, pa)
    check(sm["kr"].startswith("KR 5슬롯 · 단기RS 20일 60%+5일 40% · 거래대금 100억↑ · 상위 6위 진입 · 20위 밖/KOSPI 120일선 청산 · 장중 손절 없음")
          and sm["us"] == "US 5슬롯 · 20일 고가 돌파 · RS 상위 15% · S&P 500 120일선 위 · 손절 -7%/트레일링/20일선·120일선 청산"
          and "7.5%~12.5%" in sm["limits"] and "기본 비중 10%" in sm["limits"],
          "_bot_summary: 한 · 미 규칙 문구 · 기본 10% (AI 7.5~12.5%)")
    import bots.bot_report as BR
    check(BR.TAG_LABEL.get("kr_short_rs") == "한국 단기RS Top 6 (20/5일)", "bot_report 태그 라벨")

print(f"\n{passed} passed, {failed} failed")
print("ALL PASS" if not failed else "SOME FAILED")


def test_all_checks_passed():
    """pytest 용: 위 검사는 import 때 실행된다. 하나라도 실패하면 여기서 실패."""
    assert failed == 0, f"{failed} checks failed (위 ✗ 출력 참고)"


if __name__ == "__main__":
    sys.exit(1 if failed else 0)
