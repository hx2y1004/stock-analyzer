"""v2 PR 3 — 나머지 4개 봇 교체 · AI 대조군 · 1억 1회 리셋 단위 테스트 (네트워크 없음).

  1) B4 쌍: 공격형 모멘텀 (AI) · 기준선 정량 규칙 동일 (use_ai 만 다름) — 20일 고가 돌파 + RS 상위 15% ·
     손절 -7% · +15% 뒤 고점 -10% 트레일링 · 종가 20일선 이탈 · 목표가 · 최대 보유 기간 없음
  2) B2 중장기 주도주: 지수 120일선 위 + RS 6위 안 · 시장 슬롯 · 120일선 아래/자료 없음 신규 없음 · RS 15위 밖 / 120일선 이탈 청산
  3) B5 코어-위성: 코어 ETF 25% + 위성 RS 4위 안 12.5% · 코어는 RS 청산 없음 · 120일선 이탈이면 코어도 청산
  4) reset_v2_pr3: 4개 봇만 1억 리셋 · 알림 남김(signal_id NULL) · 킬 스위치 해제 · 멱등 · 초단기 모멘텀 무변경 (격리된 메모리 DB)
  5) /api/ai-bots/overview: ai_comparison = 공격형 모멘텀 (AI) vs 기준선 정량 · ma120_regime · 요약 문구
로컬 DB 에 'ZZV' 시험 신호를 넣으면 끝나고 지운다.
실행:  python tests/test_bot_v2_pr3.py      (저장소 루트에서 · pytest 도 가능)
"""
import json
import os
import socket
import sys
from datetime import date, datetime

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
import bots.bot_risk as R
import bots.bot_trader as BT

AS_OF = date(2026, 11, 19)


def bars(closes, end=AS_OF, vol=5e6):
    c = np.asarray(closes, dtype=float)
    return pd.DataFrame({"Open": c * 0.998, "High": c * 1.005, "Low": c * 0.995, "Close": c, "Volume": np.full(len(c), vol)},
                        index=pd.bdate_range(end=end, periods=len(c)))


# ── 1) B4 쌍 ──────────────────────────────────────────────────────────────────────
DS = {s["key"]: s for s in BE.DEFAULT_STRATEGIES + BE.RETIRED_STRATEGIES}   # PR 2: 코어-위성은 은퇴 (정의는 RETIRED 에 유지)
ag, bq = DS["aggressive_momentum"], DS["baseline_quant"]
pa, pb = BE.strategy_params("aggressive_momentum"), BE.strategy_params("baseline_quant")
check(ag["kind"] == bq["kind"] == "b4" and ag["use_ai"] is True and bq["use_ai"] is False and pa == pb,
      "B4 쌍: 종류 b4 · 파라미터 100% 동일 · use_ai 만 다름")
check(ag["name"] == "공격형 모멘텀 (AI)" and bq["name"] == "기준선 정량", "봇 이름")
ex, rk = pa["exit"], pa["risk"]
check(ex["mode"] == "b4" and ex["stop_pct"] == 7.0 and ex["trail_trigger_pct"] == 15.0 and ex["trail_pct"] == 10.0
      and "time_stop_days" not in ex and pa["ai_conf_min"] == 75,
      "B4 청산: 손절 7% · +15% 뒤 -10% 트레일링 · time_stop 없음 · AI 신뢰도 75")
check(rk["max_positions"] == 10 and rk["max_weight"] == 0.10 and rk["max_new_per_day"] == 3 and rk["max_sector_weight"] == 0.35
      and rk["market_max_positions"] == {"KR": 5, "US": 5},
      "B4(B3) 리스크: 10종목(KR 5 · US 5) · 10% · 하루 신규 3 · 섹터 35%")
check(R.entry_guard("aggressive_momentum", pa) == R.entry_guard("baseline_quant", pb)
      and "baseline_quant" in R.KILL_KEYS and "aggressive_momentum" in R.KILL_KEYS
      and R.cash_buffer("aggressive_momentum", pa, "danger") is None and R.cash_buffer("baseline_quant", pb, "danger") is None,
      "B4 쌍: 갭 가드 · 킬 스위치 · 현금 버퍼(미적용) 동일")
st_a = {"key": "aggressive_momentum", "kind": "b4", "params": pa, "use_ai": True}
st_b = {"key": "baseline_quant", "kind": "b4", "params": pb, "use_ai": False}
x = {"close": 105.0, "high20": 100.0, "rs_pct": 10.0, "rs_rank": 3, "vol_ratio": 1.5, "ma20": 98.0, "atr": 2.0}
ra, rb = BE.quant_pass(st_a, x), BE.quant_pass(st_b, x)
check(ra[0] and ra[1] == "b4_breakout" and ra[:3] == rb[:3], f"돌파 + RS 10% → 두 봇 같은 판정 · 점수 {ra[2]}")
check(not BE.quant_pass(st_a, dict(x, close=99.0))[0] and not BE.quant_pass(st_b, dict(x, close=99.0))[0], "종가 ≤ 20일 고가 → 두 봇 모두 탈락")
check(not BE.quant_pass(st_a, dict(x, rs_pct=16.0))[0] and BE.quant_pass(st_a, dict(x, rs_pct=15.0))[0], "RS 상위 15% 경계 (16% 탈락)")
check(not BE.quant_pass(st_a, dict(x, rs_pct=None))[0], "RS 자료 없음 → 탈락")
e, stop, target, rr, rej = BE.plan_levels(st_a, "b4_breakout", x, {})
check(e == 105.0 and abs(stop - 105 * 0.93) < 1e-9 and target is None and rej is None and BE.plan_levels(st_b, "b4_breakout", x, {})[:3] == (e, stop, target),
      "plan_levels: 진입 = 종가 · 손절 -7% · 목표가 없음 (두 봇 동일)")
check(BE.ma20_close_exit(ex) and BE.b4_mode(ex) and not BE.rotation_mode(ex), "B4: 종가 20일선 이탈 청산 모드")


class Sig:
    def __init__(self, fill=100.0, stop=93.0, peak=100.0):
        self.fill_price, self.stop_price, self.target_price, self.peak_price = fill, stop, None, peak


s = Sig()
r_ = BE._bar_exit(s, ex, 101.0, 112.0, 92.0, 110.0)
check(r_[0] == "STOP_LOSS" and abs(r_[1] - 93.0) < 1e-9, f"장중 저가 92 < 손절 93 → STOP_LOSS {r_}")
s = Sig(peak=120.0)
r_ = BE._bar_exit(s, ex, 110.0, 111.0, 107.5, 108.0)
check(r_[0] == "TRAILING_STOP" and abs(r_[1] - 108.0) < 1e-9, f"고점 120(+20%) → 트레일링 108 이탈 → TRAILING_STOP {r_}")
s = Sig(peak=114.0)
check(BE._bar_exit(s, ex, 104.0, 105.0, 102.0, 104.0)[0] is None, "고점 +14% (15% 미만) → 트레일링 미발동 · 손절 위 → 보유")

# ── 2) · 3) B2 · B5 회전 (로컬 DB, ZZV 시험 신호) ─────────────────────────────────
S = A.AiSignal


def cleanup():
    S.query.filter(S.ticker.like("ZZV%")).delete(synchronize_session=False)
    S.query.filter(S.ticker.in_(["QQQ", "069500.KS"]), S.name.like("ZZV%")).delete(synchronize_session=False)
    A.db.session.commit()


with A.app.app_context():
    cleanup()
    ST = {s_["key"]: s_ for s_ in BE.load_strategies()}
    tl = ST["trend_long"]
    # PR 2: 코어-위성 안정형 은퇴 — 정의(RETIRED_STRATEGIES)로 남은 보유 청산 규칙만 검증 (새 DB 엔 행이 없을 수 있음)
    _bsd = DS["balanced_swing"]
    bs = {"key": "balanced_swing", "name": _bsd["name"], "emoji": _bsd["emoji"], "kind": _bsd["kind"], "use_ai": _bsd["use_ai"],
          "params": BE.strategy_params("balanced_swing"), "retired": True}
    check("balanced_swing" not in ST and "balanced_swing" in BE.RETIRED_KEYS, "PR 2: 코어-위성 안정형 은퇴 (활성 목록에서 빠짐)")
    check(tl["kind"] == "leader" and tl["name"] == "중장기 주도주" and tl["use_ai"] is False
          and tl["params"]["entry"]["rs_rank_max"] == 6 and tl["params"]["risk"]["max_weight"] == 0.17 and tl["params"]["risk"]["max_positions"] == 6,
          "B2 등록: 중장기 주도주 · RS 6위 · 17% · 6종목 · AI 미사용")
    check(bs["kind"] == "core" and bs["name"] == "코어-위성 안정형" and bs["use_ai"] is False
          and bs["params"]["entry"]["core"] == {"KR": "069500.KS", "US": "QQQ"} and bs["params"]["entry"]["core_weight"] == 0.25
          and bs["params"]["entry"]["sat_weight"] == 0.125 and bs["params"]["entry"]["rs_rank_max"] == 4,
          "B5 등록: 코어 QQQ · 069500.KS 25% · 위성 RS 4위 12.5% · AI 미사용")
    check("stop_pct" not in tl["params"]["exit"] and tl["params"]["exit"]["rs_exit_rank"] == 15 and BE.rotation_mode(tl["params"]["exit"]),
          "B2 청산: 고정 손절 없음 · RS 15위 기준")

    tick = [f"ZZV{i:02d}" for i in range(1, 13)]                                   # 미국 시험 종목 12개
    data = {t: bars(np.linspace(80, 100, 130)) for t in tick}
    data["QQQ"] = bars(np.linspace(400, 450, 130))
    rs = {t: {"rs_rank": i + 1, "rs_pct": round((i + 1) / 12 * 100, 1), "rs_score": 50.0 - i} for i, t in enumerate(tick)}
    names = {t: f"ZZV {t}" for t in tick}
    names["QQQ"] = "ZZV QQQ"

    out, info = BE.rotation_signals(tl, "US", AS_OF, rs, True, data, names)
    check([x_.ticker for x_ in out] == ["ZZV01", "ZZV02", "ZZV03"] and all(x_.target_price is None and x_.stop_price is None for x_ in out),
          f"B2: 120일선 위 → RS 순위 순 · 미국 3슬롯(시장별 3) · 목표/손절 없음 → {info['picked']}")
    ev0 = json.loads(out[0].evidence_json)
    check(ev0["role"] == "leader" and ev0["weight"] == 0.17 and ev0["rs_rank"] == 1 and out[0].confidence == round(100 - rs["ZZV01"]["rs_pct"]),
          "B2 근거: role leader · 비중 17% · RS 1위")
    check(BE.rotation_signals(tl, "US", AS_OF, rs, False, data, names)[0] == [] and BE.rotation_signals(tl, "US", AS_OF, rs, None, data, names)[0] == [],
          "B2: 지수 120일선 아래 · 자료 없음 → 신규 없음")
    rs_far = {t: dict(v, rs_rank=v["rs_rank"] + 6) for t, v in rs.items()}
    check(BE.rotation_signals(tl, "US", AS_OF, rs_far, True, data, names)[0] == [], "B2: RS 6위 안 종목이 없으면 신규 없음")

    out5, info5 = BE.rotation_signals(bs, "US", AS_OF, rs, True, data, names)
    roles = [(x_.ticker, json.loads(x_.evidence_json)["role"], json.loads(x_.evidence_json)["weight"]) for x_ in out5]
    check(roles == [("QQQ", "core", 0.25), ("ZZV01", "satellite", 0.125), ("ZZV02", "satellite", 0.125)],
          f"B5: 코어 QQQ 25% + 위성 RS 1·2위 12.5% (미국 3슬롯 = 코어 1 + 위성 2) → {roles}")
    check(out5[0].confidence is None and out5[1].confidence is not None, "코어 ETF 는 신뢰도 · 정량 점수 없음")
    no_q = {k: v for k, v in data.items() if k != "QQQ"}
    out5b, info5b = BE.rotation_signals(bs, "US", AS_OF, rs, True, no_q, names)
    check([x_.ticker for x_ in out5b] == ["ZZV01", "ZZV02"] and "QQQ" in (info5b["why"] or ""),
          "코어 ETF 일봉 없음 → 코어 자리는 비워 두고 위성만 (위성이 코어 자리 차지 안 함)")
    check(BT.signal_weight(out5[0]) == 0.25 and BT.signal_weight(out5[1]) == 0.125 and BT.signal_weight(type("X", (), {"evidence_json": None})()) is None,
          "bot_trader.signal_weight: 근거 비중 우선 (없으면 None → max_weight)")

    # 보유 상태에서 청산 판정
    try:
        for x_ in out + out5:
            x_.name = "ZZV " + x_.ticker
            x_.status, x_.fill_price, x_.filled_date, x_.signal_date = "ACTIVE", x_.entry_price, date(2026, 11, 10), date(2026, 11, 9)
            A.db.session.add(x_)
        A.db.session.commit()
        rs_moved = dict(rs)
        rs_moved["ZZV01"] = dict(rs["ZZV01"], rs_rank=16)               # 1위 → 16위
        rs_moved.pop("ZZV02")                                              # 순위에서 빠짐 (거래대금 하한)
        with NoNetwork() as nn:
            ex_ = BE.rotation_exits("US", [tl, bs], rs_moved, True, data, AS_OF)
        got = sorted((z["strategy"], z["ticker"], z["status"]) for z in ex_)
        check(nn.calls == [] and got == [("balanced_swing", "ZZV01", "RS_EXIT"), ("balanced_swing", "ZZV02", "RS_EXIT"),
                                         ("trend_long", "ZZV01", "RS_EXIT"), ("trend_long", "ZZV02", "RS_EXIT")],
              f"RS 16위 · 순위 밖 → RS_EXIT (주도주 · 위성), 코어 QQQ 는 RS 청산 없음 → {got}")
        q = S.query.filter_by(strategy_key="trend_long", ticker="ZZV01").first()
        check(q.status == "RS_EXIT" and q.exit_price == 100.0 and q.exit_date == AS_OF and "16위" in (q.status_reason or ""),
              "그날 종가로 청산 · 사유에 순위")
        check(BE.rotation_exits("US", [tl, bs], dict(list(rs.items())[:5]), True, data, AS_OF) == [],
              "RS 자료 10종목 미만 → RS 청산 생략 (자료 이상 방어)")
        ex2 = BE.rotation_exits("US", [tl, bs], rs, False, data, AS_OF)
        got2 = sorted((z["strategy"], z["ticker"]) for z in ex2)
        check(got2 == [("balanced_swing", "QQQ"), ("trend_long", "ZZV03")] and all(z["status"] == "REGIME_EXIT" for z in ex2),
              f"지수 120일선 이탈 → 남은 보유(코어 포함) 전부 REGIME_EXIT → {got2}")
        # 체결 당일 봉은 판정 안 함
        s_new = S(strategy_key="trend_long", ticker="ZZV09", name="ZZV new", market="US", side="BUY", signal_date=date(2026, 11, 18),
                  price_at_signal=100.0, entry_price=100.0, status="ACTIVE", fill_price=100.0, filled_date=AS_OF,
                  evidence_json=json.dumps({"role": "leader"}))
        A.db.session.add(s_new)
        A.db.session.commit()
        check(BE.rotation_exits("US", [tl], rs, False, data, AS_OF) == [], "체결 당일 봉은 청산 판정 안 함")
        check("RS_EXIT" in BE.FINAL_STATUSES and "REGIME_EXIT" in BE.FINAL_STATUSES and "RS_EXIT" in BT.FINAL and "REGIME_EXIT" in BT.FINAL,
              "청산 상태 목록(봇 계좌 매도 포함)에 RS_EXIT · REGIME_EXIT")
    finally:
        A.db.session.rollback()
        cleanup()

# ── 4) reset_v2_pr3 (격리된 메모리 DB) ──────────────────────────────────────────────
from flask import Flask

iso = Flask("iso_v2pr3")
iso.config.update(SQLALCHEMY_DATABASE_URI="sqlite:///:memory:", SQLALCHEMY_TRACK_MODIFICATIONS=False)
A.db.init_app(iso)
with iso.app_context():
    A.db.create_all()
    U, Stg, P, PH, T, AS, AC, N = (A.User, A.BotStrategy, A.BotPosition, A.PaperHolding, A.Transaction, A.AssetSnapshot,
                                     A.AiCache, A.Notification)
    keys = list(BE.V2_RESET_KEYS) + ["intraday_scalp"]
    users = {}
    for k in keys:
        u = U(provider="bot", provider_id=k, name=f"old {k}", nickname=f"old {k}", is_public=True,
              cash_balance=55_000_000, initial_capital=100_000_000)
        A.db.session.add(u)
        A.db.session.flush()
        users[k] = u
        A.db.session.add(Stg(key=k, name=f"옛 {k}", emoji="x", kind="swing", use_ai=(k != "trend_long"), enabled=True,
                             params_json=json.dumps({"exit": {"mode": "ma20"}}), user_id=u.id))
        sg = S(strategy_key=k, ticker=f"ZZR{k[:3]}", name="r", market="US", side="BUY", signal_date=AS_OF, status="ACTIVE",
               entry_price=1.0, price_at_signal=1.0)
        A.db.session.add(sg)
        A.db.session.flush()
        A.db.session.add(P(strategy_key=k, user_id=u.id, signal_id=sg.id, ticker=sg.ticker, name="r", currency="USD",
                           quantity=1, entry_price=1.0, status="OPEN"))
        A.db.session.add(PH(user_id=u.id, ticker=sg.ticker, name="r", quantity=1, purchase_price=1.0, currency="USD"))
        A.db.session.add(N(user_id=u.id, kind="signal_new", title="t", body="b", signal_id=sg.id))
        A.db.session.add(AC(cache_key=f"bot_killswitch:{k}", cache_type="bot_killswitch", payload_json="{}", expires_at=None))
    A.db.session.commit()
    deps = {"db": A.db, "User": U, "BotStrategy": Stg, "AiSignal": S, "BotPosition": P, "PaperHolding": PH, "Transaction": T,
            "AssetSnapshot": AS, "AiCache": AC, "Notification": N}
    with NoNetwork() as nn:
        r1 = BE.reset_v2_pr3(deps)
    check(r1 == "done" and nn.calls == [], "1회차: done · 외부 호출 0")
    for k in BE.V2_RESET_KEYS:
        st = Stg.query.filter_by(key=k).first()
        u = U.query.filter_by(provider="bot", provider_id=k).first()
        d0 = DS[k]
        check(st.name == d0["name"] and st.kind == d0["kind"] and st.use_ai == d0["use_ai"] and st.enabled == (k not in BE.RETIRED_KEYS)
              and json.loads(st.params_json) == BE.strategy_params(k) and u.cash_balance == 100_000_000 and u.initial_capital == 100_000_000
              and u.nickname == f"{d0['name']} 봇" and S.query.filter_by(strategy_key=k).count() == 0
              and P.query.filter_by(strategy_key=k).count() == 0 and PH.query.filter_by(user_id=u.id).count() == 0
              and AC.query.filter_by(cache_key=f"bot_killswitch:{k}").first() is None,
              f"{k}: 이름 · 종류 · use_ai · params 동기화 · 현금 1억 · 신호/포지션/보유 삭제 · 킬 스위치 해제")
    us = users["intraday_scalp"]
    check(S.query.filter_by(strategy_key="intraday_scalp").count() == 1 and P.query.filter_by(strategy_key="intraday_scalp").count() == 1
          and A.db.session.get(U, us.id).cash_balance == 55_000_000 and AC.query.filter_by(cache_key="bot_killswitch:intraday_scalp").first()
          and Stg.query.filter_by(key="intraday_scalp").first().name == "옛 intraday_scalp",
          "초단기 모멘텀: 신호 · 포지션 · 현금 · 킬 스위치 · 이름 모두 그대로")
    check(N.query.count() == 5 and N.query.filter(N.signal_id.is_(None)).count() == 4, "사용자 알림 5건 유지 · 4개 봇 알림만 signal_id NULL")
    check(AC.query.filter_by(cache_key=BE.V2_RESET_FLAG).first() is not None, f"표시 {BE.V2_RESET_FLAG} 저장")
    # 2회차: 새 기록은 지우지 않고, 이름만 맞춘다 (params 튜닝은 존중)
    u_tl = U.query.filter_by(provider="bot", provider_id="trend_long").first()
    u_tl.cash_balance = 90_000_000
    st_tl = Stg.query.filter_by(key="trend_long").first()
    st_tl.name, st_tl.params_json = "바뀐 이름", json.dumps({"tuned": 1})
    A.db.session.add(S(strategy_key="trend_long", ticker="ZZRNEW", name="r", market="US", side="BUY", signal_date=AS_OF, status="ACTIVE",
                       entry_price=1.0, price_at_signal=1.0))
    A.db.session.commit()
    r2 = BE.reset_v2_pr3(deps)
    st_tl = Stg.query.filter_by(key="trend_long").first()
    check(r2 == "skipped" and S.query.filter_by(strategy_key="trend_long").count() == 1 and A.db.session.get(U, u_tl.id).cash_balance == 90_000_000
          and st_tl.name == "중장기 주도주" and json.loads(st_tl.params_json) == {"tuned": 1},
          "2회차: skipped · 새 신호 · 현금 그대로 · 이름만 다시 맞춤 · 튜닝 params 존중 (멱등)")
    A.db.session.remove()

# ── 5) overview: AI 대조군 · 120일선 국면 · 요약 ──────────────────────────────────
with A.app.app_context():
    with A.app.test_client() as cl:
        ov = cl.get("/api/ai-bots/overview").get_json() or {}
    c = ov.get("ai_comparison") or {}
    check(c.get("ai", {}).get("key") == "aggressive_momentum" and c.get("baseline", {}).get("key") == "baseline_quant"
          and ov.get("comparison") == c and "B4" in (c.get("label") or ""),
          "overview ai_comparison = 공격형 모멘텀 (AI) vs 기준선 정량 (comparison 별칭 동일)")
    m = ov.get("ma120_regime") or {}
    check(set(m) == {"US", "KR"} and m["US"]["index"] == "S&P 500" and m["KR"]["index"] == "KOSPI"
          and all("above_ma120" in v and "ma120_dist_pct" in v for v in m.values()), f"overview ma120_regime (S&P 500 · KOSPI) {m}")
    sm = {b["key"]: b for b in ov.get("bots", [])}
    check({"aggressive_momentum", "regime_longshort", "intraday_scalp", "trend_long", "baseline_quant"} <= set(sm)
          and "balanced_swing" not in sm, "overview 5개 봇 (은퇴한 안정형 · 코어-위성 숨김, 섹터 롱숏 노출)")
    check("20" in sm["aggressive_momentum"]["summary"]["rule"] and "AI Veto" in sm["aggressive_momentum"]["summary"]["rule"]
          and "AI 미적용" in sm["baseline_quant"]["summary"]["rule"]
          and sm["aggressive_momentum"]["summary"]["exit"] == sm["baseline_quant"]["summary"]["exit"],
          "요약: B4 두 봇 청산 문구 동일 · 진입은 AI 유무만 다름")
    check("120일선" in sm["trend_long"]["summary"]["rule"] and "6위" in sm["trend_long"]["summary"]["rule"]
          and "BULL" in sm["regime_longshort"]["summary"]["rule"] and "인버스" in sm["regime_longshort"]["summary"]["exit"],
          "요약: 주도주 (120일선 · RS 6위) · 섹터 롱숏 (레짐 · 인버스)")
    check(sm["trend_long"]["use_ai"] is False and sm["regime_longshort"]["use_ai"] is True and sm["aggressive_momentum"]["use_ai"] is True,
          "use_ai: 공격형(AI) · 섹터 롱숏 (AI) True")

print(f"\n{passed} passed, {failed} failed")
print("ALL PASS" if not failed else "SOME FAILED")


def test_all_checks_passed():
    """pytest 용: 위 검사는 import 때 실행된다. 하나라도 실패하면 여기서 실패."""
    assert failed == 0, f"{failed} checks failed (위 ✗ 출력 참고)"


if __name__ == "__main__":
    sys.exit(1 if failed else 0)
