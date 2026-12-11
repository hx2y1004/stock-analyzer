"""sa-v224 매매 이력 ↔ 신호 사후 검증 청산 배지 1:1 통일 (네트워크 없음).

① /api/ai-bots/<key>/trades 매도 항목에 scalp_exit_reason(초단기 evidence exit_reason) · signal_id · 기존 exit_reason 유지
② ai_bots.js tradeExitBadge: SCALP_EXIT 우선(마감 손실 컷 loss · AI 마감 청산 time · 본전 스탑 trail),
   일반 봇 AI_RISK_EXIT 는 'AI 악재 매도', 신호가 있으면 ⓘ 버튼(.ab-tr-exit) → openWhy
DB 는 로컬(또는 CI 새 DB)에 name='ZZTEST' 시험 행을 만들고 끝나면 지운다.
실행:  python tests/test_trade_exit_badge.py      (저장소 루트에서 · pytest 도 가능)
"""
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import date, datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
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
import bots.bot_trader as BT

S, Tx = A.AiSignal, A.Transaction


def cleanup():
    ids = [s.id for s in S.query.filter(S.name == "ZZTEST").all()]
    Tx.query.filter(Tx.name == "ZZTEST").delete(synchronize_session=False)
    if ids:
        A.BotPosition.query.filter(A.BotPosition.signal_id.in_(ids)).delete(synchronize_session=False)
        S.query.filter(S.id.in_(ids)).delete(synchronize_session=False)
    A.db.session.commit()


def mk_sig(key, status, reason, evidence=None):
    s = S(strategy_key=key, ticker="005930.KS", name="ZZTEST", market="KR", signal_date=date(2026, 12, 9),
          price_at_signal=100_000.0, entry_price=100_000.0, status=status, status_reason=reason,
          fill_price=100_000.0, filled_date=date(2026, 12, 9), holding_days=2,
          evidence_json=json.dumps(evidence, ensure_ascii=False) if evidence is not None else None)
    A.db.session.add(s); A.db.session.commit()
    return s


def mk_sell(user, sig, pnl):
    t = Tx(user_id=user.id, ticker=sig.ticker, name="ZZTEST", type="sell", price=99_000.0, quantity=10, currency="KRW",
           exchange_rate=1.0, fee_krw=150.0, amount_krw=990_000.0, realized_pnl_krw=pnl,
           note=f"봇 자동 매도 · 신호 #{sig.id}", timestamp=datetime(2099, 1, 1))     # 맨 앞 페이지에 오도록 먼 미래
    A.db.session.add(t); A.db.session.commit()
    return t


def item_of(c, key, tx_id):
    r = c.get(f"/api/ai-bots/{key}/trades?side=sell&page=1&per=100")
    items = (r.get_json() or {}).get("items", [])
    return r.status_code, next((x for x in items if x["id"] == tx_id), None)


with A.app.app_context():
    A.db.create_all()
    A.bot_engine.seed_strategies() if hasattr(A, "bot_engine") else None
    BT.ensure_accounts()
    users = BT.bot_users()
    cleanup()
    try:
        c = A.app.test_client()
        u_sc, u_ag = users.get("intraday_scalp"), users.get("aggressive_momentum")
        check(u_sc is not None and u_ag is not None, "봇 계좌 준비 (초단기 · 공격형)")
        cases = [("EOD_LOSS_CUT", "-1.4% · 마감 손실 컷"), ("AI_EOD_EXIT", "AI 마감 청산 · 미국 선물 약세"),
                 ("BREAKEVEN_STOP", "절반 매도 뒤 본전 스탑")]
        for code, why in cases:
            st = "STOP_LOSS" if code == "BREAKEVEN_STOP" else "AI_RISK_EXIT"
            s = mk_sig("intraday_scalp", st, why, {"exit_reason": code, "eod_ai": {"action": "EXIT_EOD"}})
            t = mk_sell(u_sc, s, -14_000.0)
            code_, it = item_of(c, "intraday_scalp", t.id)
            check(code_ == 200 and it and it["scalp_exit_reason"] == code and it["signal_id"] == s.id
                  and it["exit_status"] == st and it["exit_reason"] == why,
                  f"초단기 매도 항목: scalp_exit_reason={code} · signal_id · 기존 exit_status/exit_reason 유지")
        s = mk_sig("intraday_scalp", "TRAILING_STOP", "트레일링", {"track": "A1_GAP_ORB"})
        t = mk_sell(u_sc, s, 5_000.0)
        _, it = item_of(c, "intraday_scalp", t.id)
        check(it and it["scalp_exit_reason"] is None, "세부 사유 없는 초단기 청산은 scalp_exit_reason None")
        s = mk_sig("aggressive_momentum", "AI_RISK_EXIT", "AI 악재: 유상증자", {"exit_reason": "EOD_LOSS_CUT"})
        t = mk_sell(u_ag, s, -3_000.0)
        _, it = item_of(c, "aggressive_momentum", t.id)
        check(it and it["scalp_exit_reason"] is None and it["exit_status"] == "AI_RISK_EXIT",
              "일반 봇 AI_RISK_EXIT 는 scalp_exit_reason None (evidence 에 같은 키가 있어도 초단기만)")
    finally:
        cleanup()


# ── 프론트: tradeExitBadge 를 node 로 직접 실행 ────────────────────────────────
src = open(os.path.join(ROOT, "static", "js", "ai_bots.js"), encoding="utf-8").read()
_mv = re.search(r"ai_bots\.js\?v=(\d+)", open(os.path.join(ROOT, "templates", "ai_bots.html"), encoding="utf-8").read())
check(_mv and int(_mv.group(1)) >= 66, "ai_bots.js?v=66 이상")
_ms = re.search(r"const CACHE_VERSION = 'sa-v(\d+)';", open(os.path.join(ROOT, "static", "service-worker.js"), encoding="utf-8").read())
check(_ms and int(_ms.group(1)) >= 224, "서비스 워커 sa-v224 이상")
check(".ab-why, .ab-tr-exit" in src, "매매 이력 ⓘ 배지 클릭 → openWhy 연결")


def grab(start, end_pat):
    i = src.index(start)
    j = src.index(end_pat, i)
    return src[i:j + len(end_pat)]


node = shutil.which("node")
if not node:
    print("! node 없음 — 프론트 배지 실행 검사는 건너뜀")
else:
    js = "\n".join([
        grab("const esc = (s) =>", "}[c]));"),
        grab("const SCALP_EXIT = {", "};"),
        grab("const PNL_COLOR =", ";"),
        grab("const EXIT = {", "};"),
        grab("const tradeExitBadge = (t) =>", "\n  };"),
        """
const out = {
  cut: tradeExitBadge({side:'sell', exit_status:'AI_RISK_EXIT', scalp_exit_reason:'EOD_LOSS_CUT', signal_id: 7, exit_reason:'-1.4% 마감 손실 컷'}),
  ai: tradeExitBadge({side:'sell', exit_status:'AI_RISK_EXIT', scalp_exit_reason:'AI_EOD_EXIT', signal_id: 8, exit_reason:'AI'}),
  be: tradeExitBadge({side:'sell', exit_status:'STOP_LOSS', scalp_exit_reason:'BREAKEVEN_STOP', signal_id: 9, pnl_pct: -0.1}),
  risk: tradeExitBadge({side:'sell', exit_status:'AI_RISK_EXIT', scalp_exit_reason:null, signal_id: 10, exit_reason:'유상증자'}),
  risk_nosig: tradeExitBadge({side:'sell', exit_status:'AI_RISK_EXIT', scalp_exit_reason:null, signal_id:null}),
  trail: tradeExitBadge({side:'sell', exit_status:'TRAILING_STOP', pnl_pct: 2.5, signal_id: null}),
  none: tradeExitBadge({side:'sell', exit_status:null}),
};
console.log(JSON.stringify(out));
"""])
    r = subprocess.run([node, "-e", js], capture_output=True, text=True, timeout=30)
    o = json.loads(r.stdout.strip() or "{}") if r.returncode == 0 else {}
    if r.returncode:
        print(r.stderr[-500:])
    check("마감 손실 컷" in o.get("cut", "") and "ab-b-loss" in o["cut"] and 'data-id="7"' in o["cut"]
          and "ab-tr-exit" in o["cut"] and "ⓘ" in o["cut"] and o["cut"].startswith("<button type=\"button\""),
          "EOD_LOSS_CUT → '마감 손실 컷' loss 톤 + ⓘ 버튼(신호 #7)")
    check("AI 마감 청산" in o.get("ai", "") and "ab-b-time" in o["ai"] and "AI 악재" not in o["ai"], "AI_EOD_EXIT → 'AI 마감 청산' time(보라) 톤")
    check("본전 스탑" in o.get("be", "") and "ab-b-trail" in o["be"], "BREAKEVEN_STOP → '본전 스탑' trail 톤")
    check("AI 악재 매도" in o.get("risk", "") and "ab-b-loss" in o["risk"] and 'data-id="10"' in o["risk"],
          "일반 봇 AI_RISK_EXIT → 'AI 악재 매도' 유지 + ⓘ 근거")
    check("AI 악재 매도" in o.get("risk_nosig", "") and "<button" not in o["risk_nosig"], "신호 연결 없으면 버튼 아님(span)")
    check("트레일링 스탑" in o.get("trail", "") and "ab-b-win" in o["trail"], "기존 손익 부호 색(트레일링 +) 그대로")
    check(o.get("none") == "", "사유 없으면 빈 문자열(— 표시는 호출부)")

css = open(os.path.join(ROOT, "static", "css", "style.css"), encoding="utf-8").read()
check(re.search(r"\.ab-tr-exit\s*\{[^}]*white-space:\s*nowrap", css) is not None, "모바일 배지 한 줄 유지(nowrap)")


def test_all_checks_passed():
    assert failed == 0, f"{failed} checks failed"


if __name__ == "__main__":
    print(f"\n{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
