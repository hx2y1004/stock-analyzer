"""공시·수주 레이더 검색(q) · 내 종목만(mine=1) · market/cat 조합 단위 테스트.

네트워크 없이 동작한다. 로컬 DB(instance/portfolio.db)에 'ZZT' 로 시작하는 시험용 공시 · 관심종목을 만들었다가 끝나면 지운다.
실행:  python tests/test_disclosure_search.py      (저장소 루트에서, 외부 테스트 도구 불필요)
"""
import os
import sys
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for k in ("BOT_SCHEDULER", "SECTORMAP_SCHEDULER", "SCREENER_SCHEDULER", "TRENDS_SCHEDULER"):
    os.environ.setdefault(k, "0")
os.environ.setdefault("DISCLOSURES_ENABLED", "0")
os.environ.setdefault("FLASK_SECRET_KEY", "test-only-key")

import app as A
import market.disclosures as DS

passed = failed = 0


def check(cond, msg):
    global passed, failed
    if cond:
        passed += 1
        print("✓", msg)
    else:
        failed += 1
        print("✗", msg)


E, W = A.DisclosureEvent, A.WatchlistItem
now = datetime.utcnow()
ROWS = [  # (xid, market, ticker, name, category, title, summary, days_ago)
    ("ZZT:1", "KR", "ZZT005.KS", "제타전자", "insider_sell", "부사장 홍길동 지분 매도", "부사장 홍길동 -12,000주 (추정 약 23.0억 원)", 1),
    ("ZZT:2", "KR", "ZZT005.KS", "제타전자", "contract", "단일판매·공급계약체결", "계약금액 1,234억 원 · 최근 매출 대비 5%", 3),
    ("ZZT:3", "US", "ZZTNV", "Zetavidia Corp", "insider_sell", "Form 4 · 내부자 대량 매도", "Jane Doe (CFO) · 30,000주 장내 매도 — $4.5M 매도", 2),
    ("ZZT:4", "US", "ZZTAP", "Zappl Inc", "buyback", "8-K · 자사주 매입 발표", "Share Repurchase Program $10B", 4),
    ("ZZT:5", "US", "ZZTMS", "Zicrosoft", "contract", "8-K · 중요 계약 체결", "100%_special deal", 20),      # 14일 밖 · % _ 포함
    ("ZZT:6", "US", "ZZTOLD", "Zold Co", "contract", "8-K · 중요 계약 체결", "too old", 40),                  # 보관 기간 밖
]


def cleanup():
    E.query.filter(E.external_id.like("ZZT:%")).delete(synchronize_session=False)
    W.query.filter(W.ticker.like("ZZT%")).delete(synchronize_session=False)
    A.db.session.commit()


def ids(items):
    return sorted(x["source_url"].rsplit("#", 1)[-1] for x in items if (x.get("source_url") or "").startswith("https://example.invalid/#ZZT"))


with A.app.app_context():
    A.db.create_all()
    cleanup()
    for xid, m, t, nm, cat, title, summ, ago in ROWS:
        A.db.session.add(E(market=m, ticker=t, name=nm, source="DART" if m == "KR" else "SEC", category=cat,
                           sentiment="negative" if cat == "insider_sell" else "positive", title=title, summary=summ,
                           source_url=f"https://example.invalid/#{xid}", external_id=xid, disclosed_at=now - timedelta(days=ago)))
    A.db.session.commit()

    # ── disclosures.query: q ─────────────────────────────────────────────────────
    check(ids(DS.query(q="제타전자")) == ["ZZT:1", "ZZT:2"], "q 종목명(한글) → 제타전자 2건")
    check(ids(DS.query(q="zzt005")) == ["ZZT:1", "ZZT:2"], "q 티커 소문자 일부 'zzt005' → ZZT005.KS (대소문자 무시)")
    check(ids(DS.query(q="ZETAVIDIA")) == ["ZZT:3"] and ids(DS.query(q="zetavidia corp")) == ["ZZT:3"], "q 영문 종목명 대소문자 무시")
    check(ids(DS.query(q="share repurchase")) == ["ZZT:4"], "q 요약(내용) 키워드 대소문자 무시")
    check(ids(DS.query(q="대량 매도")) == ["ZZT:3"], "q 제목 키워드")
    check(ids(DS.query(q="zz")) == ["ZZT:1", "ZZT:2", "ZZT:3", "ZZT:4", "ZZT:5"], "q 는 14일이 아닌 저장된 전체(보관 30일)에서 — 20일 전 포함 · 40일 전 제외")
    check(ids(DS.query(q="ZZT")) == ids(DS.query(q="zzt")), "q 대문자 · 소문자 결과 같음")
    order = [x["source_url"].rsplit("#", 1)[-1] for x in DS.query(q="zz")]
    check(order == ["ZZT:1", "ZZT:3", "ZZT:2", "ZZT:4", "ZZT:5"], f"검색 결과 최신순 {order}")
    check(ids(DS.query(q="100%_")) == ["ZZT:5"] and ids(DS.query(q="%")) == ["ZZT:2", "ZZT:5"] and ids(DS.query(q="_s")) == ["ZZT:5"]
          and ids(DS.query(q="1_0")) == [] and ids(DS.query(q="1%0")) == [], "q 의 % · _ 는 글자 그대로 (와일드카드 아님: '1_0'·'1%0' → 0건)")
    check(ids(DS.query(q="없는검색어xyz")) == [], "결과 0건")
    check(ids(DS.query()) == ["ZZT:1", "ZZT:2", "ZZT:3", "ZZT:4"], "q 없으면 기존처럼 최근 14일")
    # ── market · cat 과 AND ──────────────────────────────────────────────────────
    check(ids(DS.query("KR", "ALL", q="zz")) == ["ZZT:1", "ZZT:2"] and ids(DS.query("US", "ALL", q="zz")) == ["ZZT:3", "ZZT:4", "ZZT:5"],
          "q + market AND")
    check(ids(DS.query("ALL", "insider_sell", q="zz")) == ["ZZT:1", "ZZT:3"] and ids(DS.query("KR", "insider_sell", q="zz")) == ["ZZT:1"],
          "q + cat (+ market) AND")
    check(ids(DS.query("US", "insider_sell", q="제타")) == [], "조건이 겹치지 않으면 0건")
    # ── tickers ('내 종목만') ────────────────────────────────────────────────────
    check(ids(DS.query(tickers={"zzt005.ks", "ZZTAP"})) == ["ZZT:1", "ZZT:2", "ZZT:4"], "tickers: 목록 종목만 (대소문자 정규화)")
    check(DS.query(tickers=set()) == [], "tickers 빈 목록 → 빈 결과")
    check(ids(DS.query("ALL", "contract", tickers={"ZZT005.KS", "ZZTAP"}, q="계약")) == ["ZZT:2"], "tickers + cat + q 모두 AND")

    # PostgreSQL 에서는 ILIKE 로 나가는지 (연결 없이 SQL 만 만들어 봄)
    from sqlalchemy.dialects import postgresql, sqlite
    pat = "%x%"
    pg = str(E.query.filter(E.title.ilike(pat, escape="\\")).statement.compile(dialect=postgresql.dialect()))
    sl = str(E.query.filter(E.title.ilike(pat, escape="\\")).statement.compile(dialect=sqlite.dialect()))
    check("ILIKE" in pg and "lower(" in sl.lower(), "PostgreSQL ILIKE · SQLite lower() LIKE 로 컴파일")

    uid = (A.User.query.order_by(A.User.id).first() or None)
    uid = uid.id if uid else None
    if uid:
        A.db.session.add(W(user_id=uid, ticker="ZZTNV", name="Zetavidia Corp"))
        A.db.session.commit()

# ── API: /api/disclosures ?q= &mine=1 (로그인 · 비로그인). 앱 컨텍스트 밖 — 요청마다 새 컨텍스트(실제 서버와 같게) ──
if True:
    c = A.app.test_client()
    j = c.get("/api/disclosures?q=%EC%A0%9C%ED%83%80&market=ALL&category=ALL").get_json()
    check(ids(j["items"]) == ["ZZT:1", "ZZT:2"], "API q 한글 종목명(URL 인코딩) '제타'")
    j = c.get("/api/disclosures?q=zetavidia").get_json()
    check(ids(j["items"]) == ["ZZT:3"] and j["q"] == "zetavidia" and j["days"] == 30, "API q: 대소문자 무시 · 보관 30일 전체")
    j = c.get("/api/disclosures?q=zz&market=US&cat=insider_sell").get_json()
    check(ids(j["items"]) == ["ZZT:3"], "API q + market + cat(별칭 cat) AND")
    j = c.get("/api/disclosures?mine=1&q=zz").get_json()
    check(j["mine"] is False and j["can_mine"] is False and ids(j["items"]) == ["ZZT:1", "ZZT:2", "ZZT:3", "ZZT:4", "ZZT:5"],
          "비로그인: mine=1 은 무시 (can_mine=false)")
    if uid:
        with c.session_transaction() as s:
            s["_user_id"] = str(uid); s["_fresh"] = True
        j = c.get("/api/disclosures?mine=1&q=zz").get_json()
        check(j["mine"] is True and j["can_mine"] is True and ids(j["items"]) == ["ZZT:3"] and j["mine_count"] >= 1,
              f"로그인 + mine=1: 관심종목(ZZTNV) 공시만 (내 종목 {j['mine_count']}개)")
        j = c.get("/api/disclosures?mine=1&q=zz&cat=contract").get_json()
        check(ids(j["items"]) == [], "mine + cat AND → 0건")
        j = c.get("/api/disclosures?q=zz").get_json()
        check(j["mine"] is False and j["can_mine"] is True and len(ids(j["items"])) == 5, "로그인 · mine 없음 → 전체")
    else:
        print("! 로컬 DB 에 사용자가 없어 로그인 mine 확인은 건너뜀")
with A.app.app_context():
    cleanup()

print(f"\n{passed} passed, {failed} failed")
print("ALL PASS" if not failed else "SOME FAILED")


def test_all_checks_passed():
    """pytest 용: 위 검사는 import 때 실행된다. 하나라도 실패하면 여기서 실패."""
    assert failed == 0, f"{failed} checks failed (위 ✗ 출력 참고)"


if __name__ == "__main__":
    sys.exit(1 if failed else 0)
