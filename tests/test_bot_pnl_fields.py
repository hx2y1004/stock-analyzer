"""/ai-bots 시안 C 손익 필드 — 평가손익(positions · account)과 매매 이력 실현손익 (네트워크 없음).

로컬 DB 에 'ZZP' 시험 신호 · 봇 포지션 · 거래를 넣고 /api/ai-bots/<key>, /trades 응답을 확인한 뒤 지운다.
실행:  python tests/test_bot_pnl_fields.py      (저장소 루트에서 · pytest 도 가능)
"""
import json
import os
import sys
from datetime import date, datetime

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
import bots.bot_trader as BT

KEY = "aggressive_momentum"


def cleanup():
    sids = [s.id for s in A.AiSignal.query.filter(A.AiSignal.ticker.like("ZZP%")).all()]
    if sids:
        A.BotPosition.query.filter(A.BotPosition.signal_id.in_(sids)).delete(synchronize_session=False)
    A.Transaction.query.filter(A.Transaction.ticker.like("ZZP%")).delete(synchronize_session=False)
    A.AiSignal.query.filter(A.AiSignal.ticker.like("ZZP%")).delete(synchronize_session=False)
    A.db.session.commit()


with A.app.app_context():
    A.db.create_all()
    BE.seed_strategies()
    BT.ensure_accounts()
    u = BT.bot_users().get(KEY)
    st = A.BotStrategy.query.filter_by(key=KEY).first()
    fee = json.loads(st.params_json).get("fee_pct", 0.15) / 100
    cleanup()
    saved_px = A._fetch_current_price
    # 이 봇의 기존 보유(있다면)는 그대로 두고 ZZP 행만 비교
    A._fetch_current_price = lambda t: 11000.0 if t == "ZZP1.KS" else None
    try:
        s1 = A.AiSignal(strategy_key=KEY, ticker="ZZP1.KS", name="시험1", market="KR", side="BUY", signal_date=date(2099, 1, 2),
                        price_at_signal=10000.0, entry_price=10000.0, fill_price=10000.0, target_price=11500.0, stop_price=9500.0,
                        status="ACTIVE")
        s2 = A.AiSignal(strategy_key=KEY, ticker="ZZP2.KS", name="시험2", market="KR", side="BUY", signal_date=date(2099, 1, 1),
                        price_at_signal=20000.0, entry_price=20000.0, fill_price=20000.0, exit_price=21000.0, status="TARGET_HIT")
        A.db.session.add_all([s1, s2]); A.db.session.commit()
        A.db.session.add(A.BotPosition(signal_id=s1.id, strategy_key=KEY, user_id=u.id, ticker="ZZP1.KS", name="시험1", currency="KRW",
                                       quantity=10, entry_price=10000.0, entry_fx=1.0, status="OPEN"))
        A.db.session.add(A.BotPosition(signal_id=s2.id, strategy_key=KEY, user_id=u.id, ticker="ZZP2.KS", name="시험2", currency="KRW",
                                       quantity=5, entry_price=20000.0, entry_fx=1.0, exit_price=21000.0, exit_fx=1.0, status="CLOSED",
                                       realized_pnl_krw=4685.0, pnl_pct=4.69))
        t0 = datetime(2099, 1, 1, 1, 0)
        A.db.session.add(A.Transaction(user_id=u.id, ticker="ZZP2.KS", name="시험2", type="buy", price=20000.0, quantity=5, currency="KRW",
                                       amount_krw=100000.0, fee_krw=150.0, note=f"[BOT] 신호 #{s2.id} 매수", timestamp=t0))
        A.db.session.add(A.Transaction(user_id=u.id, ticker="ZZP2.KS", name="시험2", type="sell", price=21000.0, quantity=5, currency="KRW",
                                       amount_krw=105000.0, fee_krw=157.0, realized_pnl_krw=5000.0,
                                       note=f"[BOT] 신호 #{s2.id} TARGET_HIT", timestamp=t0.replace(hour=2)))
        A.db.session.commit()

        c = A.app.test_client()
        d = c.get(f"/api/ai-bots/{KEY}").get_json() or {}
        pos = next((p for p in d.get("positions", []) if p["ticker"] == "ZZP1.KS"), None)
        cost = round(10000.0 * 10 * (1 + fee))
        check(pos is not None and pos["value_krw"] == 110000 and pos["cost_krw"] == cost, f"매입원가 = 체결가×수량×(1+수수료) {pos and pos.get('cost_krw')} == {cost}")
        check(pos and pos["unrealized_pnl_krw"] == 110000 - cost, f"positions.unrealized_pnl_krw = 평가금액 − 매입원가 ({pos and pos.get('unrealized_pnl_krw')})")
        check(pos and abs(pos["unrealized_pnl_pct"] - round((110000 / cost - 1) * 100, 2)) < 1e-9, "positions.unrealized_pnl_pct")
        check(pos and pos["return_pct"] == 10.0, "기존 return_pct 그대로 (가격 기준)")
        acc = d.get("account") or {}
        tot_u = sum(p["unrealized_pnl_krw"] for p in d["positions"])
        tot_c = sum(p["cost_krw"] for p in d["positions"])
        check(acc.get("unrealized_pnl_krw") == tot_u and acc.get("unrealized_pnl_pct") == round(tot_u / tot_c * 100, 2),
              f"account.unrealized_pnl_krw/pct = 보유 합계 ({acc.get('unrealized_pnl_krw')}, {acc.get('unrealized_pnl_pct')})")
        check({"total_krw", "cash_krw", "positions_krw", "return_pct"} <= set(acc), "기존 account 필드 유지")

        # 보유 0종목 봇: 0 / 0.0
        A._fetch_current_price = lambda t: None
        for k2 in ("trend_long", "baseline_quant", "regime_longshort", "intraday_scalp"):   # PR 2: 코어-위성 은퇴 → 섹터 롱숏
            d2 = c.get(f"/api/ai-bots/{k2}").get_json() or {}
            a2 = d2.get("account") or {}
            if not d2.get("positions") and d2.get("account") is not None:
                check(a2.get("unrealized_pnl_krw") == 0 and a2.get("unrealized_pnl_pct") == 0.0, f"{k2} 보유 0종목 → 0 · 0.0")
            else:
                check("unrealized_pnl_krw" in a2, f"{k2} account.unrealized_pnl_krw 있음")

        tr = c.get(f"/api/ai-bots/{KEY}/trades?per=100").get_json() or {}
        mine = [t for t in tr.get("items", []) if t["ticker"] == "ZZP2.KS"]
        sell = next((t for t in mine if t["side"] == "sell"), None)
        buy = next((t for t in mine if t["side"] == "buy"), None)
        check(sell and sell["realized_pnl_krw"] == 4685 and sell["pnl_basis"] == "net", f"sell.realized_pnl_krw = 수수료 반영 포지션 손익 {sell and sell.get('realized_pnl_krw')}")
        check(buy and "realized_pnl_krw" in buy and buy["realized_pnl_krw"] is None and buy["amount_krw"] == 100000, "buy.realized_pnl_krw = null · amount_krw 유지")
    finally:
        A._fetch_current_price = saved_px
        cleanup()

print(f"\n{passed} passed, {failed} failed")
print("ALL PASS" if not failed else "SOME FAILED")


def test_all_checks_passed():
    """pytest 용: 위 검사는 import 때 실행된다. 하나라도 실패하면 여기서 실패."""
    assert failed == 0, f"{failed} checks failed (위 ✗ 출력 참고)"


if __name__ == "__main__":
    sys.exit(1 if failed else 0)
