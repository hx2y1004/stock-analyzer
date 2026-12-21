"""내부자 매수·매도(한국 elestock · 미국 Form 4) 분류 · 14일 백필 푸시 미발송 · 중복 차단 단위 테스트.

네트워크 없이 동작한다. 로컬 DB(instance/portfolio.db)에 'ZZT' 로 시작하는 시험용 행을 만들었다가 끝나면 지운다.
실행:  python tests/test_insider_sell.py      (저장소 루트에서, 외부 테스트 도구 불필요)
"""
import os
import sys
from datetime import date, datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for k in ("BOT_SCHEDULER", "SECTORMAP_SCHEDULER", "SCREENER_SCHEDULER", "TRENDS_SCHEDULER"):
    os.environ.setdefault(k, "0")
os.environ.setdefault("DISCLOSURES_ENABLED", "0")
os.environ.setdefault("FLASK_SECRET_KEY", "test-only-key")

from analysis import insider as INS

passed = failed = 0


def check(cond, msg):
    global passed, failed
    if cond:
        passed += 1
        print("✓", msg)
    else:
        failed += 1
        print("✗", msg)


# ── 1) 한국 elestock 1행 분류 ──────────────────────────────────────────────────────
def row(cnt, rate_d=None, rate="1.20", dt="20261127", rno="20261127000123", who="홍길동", pos="부사장"):
    return {"rcept_no": rno, "rcept_dt": dt, "repror": who, "isu_exctv_ofcps": pos, "isu_main_shrholdr": "-",
            "sp_stock_lmp_cnt": "100,000", "sp_stock_lmp_irds_cnt": cnt, "sp_stock_lmp_rate": rate,
            "sp_stock_lmp_irds_rate": rate_d}

c = INS.kr_change(row("2,000", "0.01"), price=60_000)          # 1.2억 원
check(c and c["side"] == "buy" and c["shares"] == 2000 and "1억 원 이상" in c["reasons"], "한국: 증감 + → 내부자 매수 (추정 1.2억)")
c = INS.kr_change(row("-2,000", "-0.01"), price=60_000)
check(c and c["side"] == "sell" and c["shares"] == -2000 and c["rate_delta"] == -0.01, "한국: 증감 − → 내부자 매도")
check(INS.kr_change(row("-1,000", "-0.01"), price=60_000) is None, "한국: 6천만 원 · 0.01%p → 노이즈 제외")
c = INS.kr_change(row("-1,000", "-0.05"), price=60_000)
check(c and c["side"] == "sell" and c["reasons"] == ["지분 0.05%p 이상"], "한국: 금액 미달이어도 지분 0.05%p 이상이면 노출")
c = INS.kr_change(row("-300", "0.06"), price=None)
check(c and c["side"] == "sell" and c["rate_delta"] == -0.06, "한국: 현재가 모르면 지분율 기준만 · 부호는 주수 방향")
check(INS.kr_change(row("-300", "0.04"), price=None) is None, "한국: 현재가 없음 + 0.04%p → 제외")
check(INS.kr_change(row("0", "0.10"), price=60_000) is None and INS.kr_change(row("-", None), price=1) is None, "한국: 증감 0 · '-' → 제외")
check(INS.kr_summary(INS.kr_change(row("-2,000", "-0.06"), price=60_000)) == "-2,000주 (추정 약 1.2억 원, 지분 -0.06%p → 1.2%)",
      "한국 요약: 주수 · 추정 금액 · 지분율 증감")

rows = [row("-2,000", "-0.06", dt="20261127", rno="A1"), row("500", "0.01", dt="20261126", rno="A2"),
        row("5,000", "0.10", dt="20260601", rno="A3"), row("3,000", "0.05", dt="20261120", rno="A4")]
lst = INS.kr_recent_from_rows(rows, price=60_000, today=date(2026, 12, 1))
check([x["url"].rsplit("=", 1)[-1] for x in lst] == ["A1", "A4"] and [x["side"] for x in lst] == ["sell", "buy"],
      "종목 상세 한국: 최근 90일 · 필터 통과만 · 최신 먼저")


# ── 2) 미국 매도 분류 ────────────────────────────────────────────────────────────
check(INS.us_sell_reasons(1_200_000, 2.0, 1) == ["$1.2M 매도"], "미국: $1M 이상 → 대량 매도")
check(INS.us_sell_reasons(300_000, 12.0, 1) == ["보유 12% 처분"], "미국: 보유 10% 이상 처분")
check(INS.us_sell_reasons(50_000, 1.0, 2) == ["14일 내 2명 집중 매도"], "미국: 14일 안 2명 이상 → 집중 매도")
check(INS.us_sell_reasons(900_000, 9.9, 1) == [] and INS.us_sell_reasons(None, None, 1) == [], "미국: 기준 미달 소액 매도는 제외")

import pandas as pd
df = pd.DataFrame([
    {"Start Date": "2026-11-25", "Insider": "A CEO", "Position": "CEO", "Text": "Sale at price 180 per share.", "Shares": 10000, "Value": 1_800_000},
    {"Start Date": "2026-11-24", "Insider": "B CFO", "Position": "CFO", "Text": "Sale at price 181 per share.", "Shares": 300, "Value": 54_300},
    {"Start Date": "2026-11-20", "Insider": "C DIR", "Position": "Director", "Text": "Purchase at price 170 per share.", "Shares": 100, "Value": 17_000},
    {"Start Date": "2026-08-01", "Insider": "D VP", "Position": "VP", "Text": "Sale at price 150 per share.", "Shares": 100, "Value": 15_000},
    {"Start Date": "2026-11-22", "Insider": "E VP", "Position": "VP", "Text": "Stock Award(Grant) at price 0.00 per share.", "Shares": 500, "Value": 0},
])
us = INS.us_recent_from_df(df, today=date(2026, 12, 1))
check([(x["who"], x["side"]) for x in us] == [("A CEO", "sell"), ("B CFO", "sell"), ("C DIR", "buy")],
      "종목 상세 미국: 매수 + $1M · 집중 매도만, 보상 지급 · 오래된 소액 매도 제외")
check("$1.8M 매도" in us[0]["reasons"] and any("집중" in r for r in us[1]["reasons"]) and us[0]["shares"] == -10000,
      "미국 상세: 매도 사유 표시 · 매도 주수는 음수")


# ── 3) Form 4 XML (disclosures.parse_form4) · 집중 매도 이력 ─────────────────────────────
import market.disclosures as DS


def form4(owner, sales=(), buys=(), title="Chief Financial Officer"):
    tx = ""
    for d, sh, px, post in sales:
        tx += f"""<nonDerivativeTransaction><transactionDate><value>{d}</value></transactionDate>
          <transactionCoding><transactionCode>S</transactionCode></transactionCoding>
          <transactionAmounts><transactionShares><value>{sh}</value></transactionShares>
            <transactionPricePerShare><value>{px}</value></transactionPricePerShare>
            <transactionAcquiredDisposedCode><value>D</value></transactionAcquiredDisposedCode></transactionAmounts>
          <postTransactionAmounts><sharesOwnedFollowingTransaction><value>{post}</value></sharesOwnedFollowingTransaction></postTransactionAmounts>
          <ownershipNature><directOrIndirectOwnership><value>D</value></directOrIndirectOwnership></ownershipNature>
        </nonDerivativeTransaction>"""
    for d, sh, px in buys:
        tx += f"""<nonDerivativeTransaction><transactionDate><value>{d}</value></transactionDate>
          <transactionCoding><transactionCode>P</transactionCode></transactionCoding>
          <transactionAmounts><transactionShares><value>{sh}</value></transactionShares>
            <transactionPricePerShare><value>{px}</value></transactionPricePerShare>
            <transactionAcquiredDisposedCode><value>A</value></transactionAcquiredDisposedCode></transactionAmounts>
        </nonDerivativeTransaction>"""
    return f"""<?xml version="1.0"?><ownershipDocument><issuer><issuerTradingSymbol>ZZTA</issuerTradingSymbol></issuer>
      <reportingOwner><reportingOwnerId><rptOwnerName>{owner}</rptOwnerName></reportingOwnerId>
        <reportingOwnerRelationship><isOfficer>1</isOfficer><officerTitle>{title}</officerTitle></reportingOwnerRelationship></reportingOwner>
      <nonDerivativeTable>{tx}</nonDerivativeTable></ownershipDocument>"""


# 매도 이력(SellLog)은 실행일 기준 SELL_LOG_DAYS(30일)만 보관 → 날짜를 오늘 기준 상대값으로 (고정 날짜면 한 달 뒤 깨짐)
def _rel(days_ago):
    return (date.today() - timedelta(days=days_ago)).isoformat()


D_SELL, D_SMALL1, D_SMALL2 = _rel(3), _rel(8), _rel(0)      # 소액 1 → 8일 뒤 소액 2, 대량 매도는 그 사이

p = DS.parse_form4(form4("DOE JANE", sales=[(D_SELL, 4000, 200.0, 50000), (D_SELL, 2000, 201.0, 48000)]))
s = p["sell"]
check(not p["buys"] and s and s["shares"] == 6000 and round(s["value"]) == 1_202_000 and round(s["stake_pct"], 1) == 11.1,
      f"Form 4: 장내 매도 합계 · 보유 대비 처분 비율 ({s and round(s['stake_pct'], 1)}%)")
p_tax = DS.parse_form4(form4("ROE RICK", sales=[]).replace("<nonDerivativeTable></nonDerivativeTable>",
    """<nonDerivativeTable><nonDerivativeTransaction><transactionDate><value>2026-11-25</value></transactionDate>
    <transactionCoding><transactionCode>F</transactionCode></transactionCoding><transactionAmounts><transactionShares><value>900</value></transactionShares>
    <transactionPricePerShare><value>200</value></transactionPricePerShare><transactionAcquiredDisposedCode><value>D</value></transactionAcquiredDisposedCode>
    </transactionAmounts></nonDerivativeTransaction></nonDerivativeTable>"""))
check(p_tax["sell"] is None and not p_tax["buys"], "Form 4: 세금 원천징수(F) 처분은 매도로 보지 않음")

DS._sell_log.load({}); DS._sell_log_state.update(loaded=True)
saved_state = {}
DS.D.update(state_save=lambda k, v, ttl: saved_state.update({k: v}), state_load=lambda k: saved_state.get(k))
ev = DS.form4_sell_event(p, "ZZTA", "0001-26-000001")
check(ev and ev[0] == "insider_sell" and ev[1] == "negative" and "대량 매도" in ev[2] and "$1.2M 매도" in ev[3] and "보유 11% 처분" in ev[3],
      f"Form 4 매도 이벤트: {ev and ev[3][:70]}")
small1 = DS.parse_form4(form4("SMITH BOB", sales=[(D_SMALL1, 100, 50.0, 90000)], title="CTO"))
check(DS.form4_sell_event(small1, "ZZTB", "0001-26-000010") is None, "소액 매도 1명 → 노출 안 함 (이력에만 기록)")
small2 = DS.parse_form4(form4("LEE ANN", sales=[(D_SMALL2, 200, 50.0, 80000)], title="COO"))
ev2 = DS.form4_sell_event(small2, "ZZTB", "0001-26-000011")
check(ev2 and "집중 매도" in ev2[2] and "14일 내 2명 집중 매도" in ev2[3], "8일 뒤 다른 임원 소액 매도 → 14일 내 2명 집중 매도")
small3 = DS.parse_form4(form4("KIM C", sales=[(D_SMALL2, 200, 50.0, 80000)], title="VP"))
check(DS.form4_sell_event(small3, "ZZTC", "0001-26-000012") is None, "다른 종목 매도와는 묶지 않음")
DS._sell_log_flush(force=True)
log2 = INS.SellLog(); log2.load(saved_state.get("insider_sell_log"))
check(log2.owners_near("ZZTB", D_SELL) == {"SMITH BOB", "LEE ANN"}, "매도 이력 저장 · 복원 (재시작에도 집중 매도 판정 유지)")


# ── 4) DB: 백필 푸시 미발송 · 정기 수집 알림 · 중복 차단 ─────────────────────────────────
import app as A
import services.stock_alerts as SA

E, L, R, N = A.DisclosureEvent, A.StockAlertLog, A.StockAlertRule, A.Notification
uid = None


def cleanup():
    E.query.filter(E.ticker.like("ZZT%")).delete(synchronize_session=False)
    L.query.filter(L.ticker.like("ZZT%")).delete(synchronize_session=False)
    R.query.filter(R.ticker.like("ZZT%")).delete(synchronize_session=False)
    N.query.filter(N.link.like("/stock/ZZT%")).delete(synchronize_session=False)
    A.db.session.commit()


def ev_dict(xid, cat="insider_sell", market="US", ticker="ZZTA", days_ago=0):
    return {"market": market, "ticker": ticker, "name": "Zeta", "source": "SEC" if market == "US" else "DART", "category": cat,
            "sentiment": "negative" if cat == "insider_sell" else "positive", "title": "Form 4 · 내부자 대량 매도",
            "summary": "Jane Doe (CFO) · 6,000주 장내 매도 — $1.2M 매도", "source_url": "https://example.invalid/x",
            "external_id": xid, "disclosed_at": datetime.utcnow() - timedelta(days=days_ago)}


with A.app.app_context():
    A.db.create_all()
    cleanup()
    uid = (A.User.query.order_by(A.User.id).first() or None)
    if uid is None:
        print("! 로컬 DB 에 사용자가 없어 알림 부분은 건너뜀")
    uid = uid.id if uid else None

    # (a) 백필: 저장은 is_backfill=True, notify 는 한 번도 부르지 않음
    notified = []
    DS.D["notify"] = lambda rows: notified.extend(rows) or len(rows)
    real_coll = DS.BACKFILL_COLLECTOR["US"]
    DS.BACKFILL_COLLECTOR["US"] = lambda tg, now, deadline, backfill, emit: (
        emit([ev_dict("ZZT:SEC:bf1", days_ago=9), ev_dict("ZZT:SEC:bf2", days_ago=3, cat="insider_buy")]),
        DS._bf["US"].update(done=True))
    DS._backfilled.update(KR=True, US=False); DS._bf["US"] = {"saved": 0, "sell_mark": True}
    marks = []
    real_mark = DS._mark_sell_backfill
    DS._mark_sell_backfill = lambda m, st: marks.append((m, st.get("saved")))
    res = DS._run_backfill(datetime.utcnow(), {"KR": {}, "US": {}})
    DS.BACKFILL_COLLECTOR["US"], DS._mark_sell_backfill = real_coll, real_mark
    bf_rows = E.query.filter(E.external_id.in_(["ZZT:SEC:bf1", "ZZT:SEC:bf2"])).all()
    check(res.get("US") == 2 and len(bf_rows) == 2 and all(r.is_backfill for r in bf_rows), "백필 2건 저장 · 행에 is_backfill=True")
    check(notified == [], "백필 저장 중 공시 레이더 알림(notify) 0회")
    check(marks == [("US", 2)] and DS._backfilled["US"] is True, "매도 백필 끝 표시 1회 (재시작해도 다시 안 돎)")
    check(DS._notify(bf_rows) == 0 and notified == [], "_notify 에 백필 행을 넘겨도 걸러서 0건")
    import services.notifier as notifier
    check(notifier._dispatch_disclosures(bf_rows) == 0, "notifier.dispatch_disclosures 도 백필 행은 0건")

    # (b) 같은 백필을 다시 돌려도 중복 저장 없음 (external_id)
    again = DS.save_events([ev_dict("ZZT:SEC:bf1", days_ago=9)], is_backfill=True)
    check(again == [], "같은 external_id 재저장 → 중복 차단")

    if uid:
        rule = R(user_id=uid, ticker="ZZTA", stock_name="Zeta", disclosure_enabled=True, enabled=True,
                 created_at=datetime.utcnow() - timedelta(days=30))
        A.db.session.add(rule); A.db.session.commit()
        delivered = []
        real = (SA._active_rules, SA.deliver, SA.D.get("radar_receivers"), SA.D.get("insider_buys"), SA.D.get("earnings_many"))
        SA._active_rules = lambda **k: [rule]
        SA.deliver = lambda out: delivered.extend(out) or {"inapp": len(out), "push": None}
        SA.D.update(radar_receivers=lambda t: {}, insider_buys=lambda t: [], earnings_many=lambda t: {})
        try:
            SA.check_events(force=True)
            check(delivered == [], "맞춤 알림: 백필 행(매도·매수)은 규칙이 있어도 발송 0건")
            # (c) 정기 수집 신규 매도 → 정확히 1번 · rule_type insider_sell
            new = DS.save_events([ev_dict("ZZT:SEC:new1", days_ago=0)])
            check(len(new) == 1 and not new[0].is_backfill, "정기 수집 신규 매도 저장 (is_backfill 아님)")
            check(DS._notify(new) == 1 and len(notified) == 1, "정기 수집 신규 매도 → 공시 레이더 알림 경로로 전달")
            SA.check_events(force=True)
            check(len(delivered) == 1 and delivered[0]["rule_type"] == "insider_sell" and delivered[0]["title"].startswith("🔴 내부자 매도"),
                  f"맞춤 푸시 1건 · rule_type='insider_sell' · {delivered and delivered[0]['title']}")
            SA.check_events(force=True)
            check(len(delivered) == 1, "다시 돌려도 dedup_key(disc:external_id) 로 1회만")
            lg = L.query.filter(L.ticker == "ZZTA").all()
            check(len(lg) == 1 and lg[0].rule_type == "insider_sell" and lg[0].dedup_key == "disc:ZZT:SEC:new1", "발송 이력 1행 (중복 방지 키)")
        finally:
            SA._active_rules, SA.deliver = real[0], real[1]
            SA.D.update(radar_receivers=real[2], insider_buys=real[3], earnings_many=real[4])

    # (d) 첫 tick 백필 예약: 최근 14일 매도 0건이면 KR=지분공시(D) · US=Form 4 만, 끝 표시가 있으면 건너뜀
    cleanup()
    now = datetime.utcnow()
    DS.save_events([dict(ev_dict("ZZT:SEC:o1", cat="offering"), category="offering"),
                    dict(ev_dict("ZZT:SEC:b1", cat="buyback"), category="buyback"),
                    dict(ev_dict("ZZT:DART:i1", cat="insider_buy", market="KR", ticker="ZZT001.KS"))])
    store = {}
    DS.D.update(state_load=lambda k: store.get(k), state_save=lambda k, v, ttl: store.update({k: v}))
    DS._backfilled.update(KR=None, US=None)
    DS._check_backfill()
    check(DS._backfilled["US"] is False and DS._bf["US"].get("kinds") == ("f4",) and DS._bf["US"].get("sell_mark"),
          "US: 최근 14일 내부자 매도 0건 → Form 4 만 14일 백필 예약")
    check(DS._backfilled["KR"] is False and DS._bf["KR"].get("types") == ("D",), "KR: 내부자 매도 0건 → 지분공시(D)만 14일 백필 예약")
    store.update({"disc_sell_backfill_US": {"at": "x"}, "disc_sell_backfill_KR": {"at": "x"}})
    DS._backfilled.update(KR=None, US=None)
    DS._check_backfill()
    check(DS._backfilled["US"] is True and DS._backfilled["KR"] is True, "끝 표시가 있으면 재시작해도 다시 백필하지 않음 (1회만)")
    cleanup()
    DS._backfilled.update(KR=True, US=True)

    # (e) 한국 insider_event: 매수/매도 카테고리 · 감성
    it = {"rcept_no": "20261127000999", "rcept_dt": date.today().strftime("%Y%m%d"), "corp_name": "제타",
          "report_nm": "임원ㆍ주요주주특정증권등소유상황보고서", "flr_nm": "홍길동"}
    e_sell = DS.insider_event(it, ("ZZT001.KS", "제타"), row("-2,000", "-0.06"), 60_000, date.today())
    e_buy = DS.insider_event(it, ("ZZT001.KS", "제타"), row("2,000", "0.06"), 60_000, date.today())
    check(e_sell["category"] == "insider_sell" and e_sell["sentiment"] == "negative" and "지분 매도" in e_sell["title"]
          and e_buy["category"] == "insider_buy" and "지분 매수" in e_buy["title"], "한국 공시 이벤트: 매도 insider_sell(적색) · 매수 insider_buy")
    check(DS.insider_event(it, ("ZZT001.KS", "제타"), row("-100", "-0.01"), 60_000, date.today()) is None, "한국 공시 이벤트: 노이즈는 저장 안 함")
    check(DS.is_insider_report("임원ㆍ주요주주특정증권등소유상황보고서") and DS.is_insider_report("[기재정정]임원ㆍ주요주주특정증권등소유상황보고서"),
          "보고서명 감지: 임원ㆍ주요주주특정증권등소유상황보고서 (가운뎃점 · 정정 포함)")

    # (f) 공시 레이더 API: insider_sell 필터
    cleanup()
    DS.save_events([ev_dict("ZZT:SEC:q1"), dict(ev_dict("ZZT:DART:q2", market="KR", ticker="ZZT001.KS"), source="DART"),
                    dict(ev_dict("ZZT:SEC:q3", cat="insider_buy"))])
    q_all = [x["external_id"] if "external_id" in x else x["title"] for x in DS.query("ALL", "insider_sell", None, 14, 50)]
    us_only = DS.query("US", "insider_sell", None, 14, 50)
    check(len([x for x in DS.query("ALL", "insider_sell", None, 14, 50) if x["ticker"].startswith("ZZT")]) == 2
          and all(x["category"] == "insider_sell" for x in us_only) and {x["ticker"] for x in us_only if x["ticker"].startswith("ZZT")} == {"ZZTA"},
          "레이더 조회: 내부자 매도 필터 · 한국/미국 시장 필터 연동")
    cleanup()

print(f"\n{passed} passed, {failed} failed")
print("ALL PASS" if not failed else "SOME FAILED")


def test_all_checks_passed():
    """pytest 용: 위 검사는 import 때 실행된다. 하나라도 실패하면 여기서 실패."""
    assert failed == 0, f"{failed} checks failed (위 ✗ 출력 참고)"


if __name__ == "__main__":
    sys.exit(1 if failed else 0)
