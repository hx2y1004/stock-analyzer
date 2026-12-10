"""내 자산 잔고 가져오기 (sa-v219) 단위 테스트 — 네트워크 없음.

① holdings.source 마이그레이션(컬럼 없는 옛 SQLite DB) · 기존 행 manual 호환
② 텍스트 파싱(/api/portfolio/parse-import mode=text): 한글 종목명 · 미국 티커 · 6자리 코드 · 미국 한글명 · 통화 · existing · 미확인
③ 일괄 반영(/api/portfolio/bulk-import): overwrite · sum(가중평균) · 검증 실패 건너뜀 · 국내 KRW 강제
④ 토스 동기화(_sync_toss_holdings): toss 행만 교체 · manual 같은 티커는 toss 로 전환 · import 행 보존
⑤ 이미지 모드: GEMINI 키 없으면 503 · 4MB 초과 400 · 로그인 필요

로컬 DB 에 시험용 사용자(provider='zztest')를 만들었다가 끝나면 지운다.
실행:  python tests/test_portfolio_import.py      (저장소 루트에서)
"""
import base64
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for k in ("BOT_SCHEDULER", "SECTORMAP_SCHEDULER", "SCREENER_SCHEDULER", "TRENDS_SCHEDULER"):
    os.environ.setdefault(k, "0")
os.environ.setdefault("DISCLOSURES_ENABLED", "0")
os.environ.setdefault("FLASK_SECRET_KEY", "test-only-key")

import app as A
from sqlalchemy import create_engine, text

passed = failed = 0


def check(cond, msg):
    global passed, failed
    if cond:
        passed += 1
        print("✓", msg)
    else:
        failed += 1
        print("✗", msg)


H, U = A.Holding, A.User


def cleanup():
    for u in U.query.filter_by(provider="zztest").all():
        H.query.filter_by(user_id=u.id).delete(synchronize_session=False)
        A.db.session.delete(u)
    A.db.session.commit()


def rows(uid):
    return sorted((h.ticker, h.source, round(h.quantity, 4), round(h.purchase_price, 4), h.currency)
                  for h in H.query.filter_by(user_id=uid).all())


# ── ① 마이그레이션: source 컬럼 없는 옛 holdings 테이블 ──
tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
tmp.close()
eng = create_engine(f"sqlite:///{tmp.name}")
with eng.begin() as c:
    c.execute(text("CREATE TABLE holdings (id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, ticker VARCHAR(30) NOT NULL, "
                   "name VARCHAR(200) NOT NULL, quantity FLOAT NOT NULL, purchase_price FLOAT NOT NULL, currency VARCHAR(10), created_at DATETIME)"))
    c.execute(text("INSERT INTO holdings (user_id, ticker, name, quantity, purchase_price, currency) VALUES (1, 'AAPL', 'Apple', 3, 150, 'USD')"))
check(A.ensure_holdings_source(eng) is True, "마이그레이션: source 컬럼 추가")
check(A.ensure_holdings_source(eng) is False, "마이그레이션: 두 번째 실행은 아무것도 안 함 (멱등)")
with eng.begin() as c:
    check(c.execute(text("SELECT source FROM holdings")).scalar() == "manual", "기존 행 source = 'manual'")
    c.execute(text("INSERT INTO holdings (user_id, ticker, name, quantity, purchase_price, currency) VALUES (1, 'MSFT', 'MS', 1, 300, 'USD')"))
    check(c.execute(text("SELECT source FROM holdings WHERE ticker='MSFT'")).scalar() == "manual", "새 행 기본값 'manual'")
eng.dispose()
os.unlink(tmp.name)

with A.app.app_context():
    A.db.create_all()
    cleanup()
    u = U(provider="zztest", provider_id="1", name="t", email="zztest@example.invalid")
    A.db.session.add(u)
    A.db.session.commit()
    uid = u.id
    legacy = H(user_id=uid, ticker="MSFT", name="Microsoft", quantity=1, purchase_price=300, currency="USD")
    A.db.session.add(legacy)
    A.db.session.commit()
    check(A.db.session.get(H, legacy.id).source == "manual" and legacy.to_dict()["source"] == "manual", "모델 기본 source manual · to_dict 포함")
    legacy.source = None
    check(legacy.to_dict()["source"] == "manual", "to_dict: NULL → 'manual'")
    legacy.source = "manual"
    A.db.session.add_all([
        H(user_id=uid, ticker="005930.KS", name="삼성전자", quantity=40, purchase_price=68000, currency="KRW", source="manual"),
    ])
    A.db.session.commit()

c = A.app.test_client()
# 비로그인 → 401/302
r = c.post("/api/portfolio/parse-import", json={"mode": "text", "text": "삼성전자 1 1"})
check(r.status_code in (302, 401), f"parse-import 로그인 필요 ({r.status_code})")
r = c.post("/api/portfolio/bulk-import", json={"items": []})
check(r.status_code in (302, 401), f"bulk-import 로그인 필요 ({r.status_code})")
with c.session_transaction() as s:
    s["_user_id"] = str(uid)
    s["_fresh"] = True

# ── ② 텍스트 파싱 ──
TXT = """종목명\t수량\t평균단가\t현재가
삼성전자 55 66,200
NVDA 12 $118.5
A000660 3주 180,000원
엔비디아 2 120.25
카카오, 7, 45000
없는종목xyz 3 1000
합계 999 99999"""
r = c.post("/api/portfolio/parse-import", json={"mode": "text", "text": TXT})
j = r.get_json()
check(r.status_code == 200 and j["ok"] is True, "parse-import text 200")
by = {(x["raw_name"]): x for x in j["items"]}
check(len(j["items"]) == 6, f"헤더 · 합계 줄 제외 6건 ({len(j['items'])})")
s = by.get("삼성전자") or {}
check(s.get("ticker") == "005930.KS" and s.get("currency") == "KRW" and s.get("quantity") == 55 and s.get("purchase_price") == 66200,
      "한글 종목명 → 005930.KS · 쉼표 제거")
check(s.get("existing") and s["existing"]["quantity"] == 40 and s["existing"]["source"] == "manual", "existing: 기존 보유 40주 · manual")
n = by.get("NVDA") or {}
check(n.get("ticker") == "NVDA" and n.get("currency") == "USD" and n.get("purchase_price") == 118.5 and n.get("existing") is None,
      "미국 티커 · $ → USD · 신규")
k = by.get("000660") or {}
check(k.get("ticker") == "000660.KS" and k.get("quantity") == 3 and k.get("purchase_price") == 180000, "6자리 코드(A 접두) · 주/원 제거")
e = by.get("엔비디아") or {}
check(e.get("ticker") == "NVDA" and e.get("currency") == "USD", "미국 종목 한글명 → NVDA · USD")
check((by.get("카카오") or {}).get("ticker") == "035720.KS", "쉼표 구분 줄")
x = by.get("없는종목xyz") or {}
check(x.get("resolved") is False and x.get("ticker") == "", "미확인 종목 resolved False · ticker ''")
r = c.post("/api/portfolio/parse-import", json={"mode": "text", "text": "a" * (64 * 1024 + 1)})
check(r.status_code == 400, "텍스트 64KB 초과 400")
r = c.post("/api/portfolio/parse-import", json={"mode": "xx"})
check(r.status_code == 400, "mode 잘못되면 400")
with A.app.app_context():
    check(rows(uid) == [("005930.KS", "manual", 40, 68000, "KRW"), ("MSFT", "manual", 1, 300, "USD")], "parse-import 는 DB 를 바꾸지 않음")

# ── ⑤ 이미지 모드 (네트워크 없이 가드만) ──
old_key = os.environ.pop("GEMINI_API_KEY", None)
r = c.post("/api/portfolio/parse-import", json={"mode": "image", "image_data": "data:image/jpeg;base64,AAAA"})
check(r.status_code == 503 and "텍스트 붙여넣기" in r.get_json()["error"], "GEMINI 키 없음 → 503 안내")
os.environ["GEMINI_API_KEY"] = "test-dummy"
big = base64.b64encode(b"\xff" * (4 * 1024 * 1024 + 10)).decode()
r = c.post("/api/portfolio/parse-import", json={"mode": "image", "image_data": "data:image/jpeg;base64," + big})
check(r.status_code == 400, "이미지 4MB 초과 400")
r = c.post("/api/portfolio/parse-import", json={"mode": "image", "image_data": "data:image/jpeg;base64,@@@"})
check(r.status_code == 400, "깨진 base64 400")
_orig = A._imp_gemini_image
A._imp_gemini_image = lambda b, m: [{"name": "삼성전자", "ticker_hint": "005930", "quantity": "10", "purchase_price": "70,000", "currency": "KRW"},
                                    {"name": "Total", "quantity": 0}]
r = c.post("/api/portfolio/parse-import", json={"mode": "image", "image_data": "data:image/png;base64," + base64.b64encode(b"png").decode()})
j = r.get_json()
check(r.status_code == 200 and j["items"][0]["ticker"] == "005930.KS" and j["items"][0]["purchase_price"] == 70000,
      "이미지 모드: AI 결과 정규화 (가짜 응답)")
A._imp_gemini_image = lambda b, m: None
r = c.post("/api/portfolio/parse-import", json={"mode": "image", "image_data": "data:image/png;base64,cG5n"})
check(r.status_code == 502, "AI 실패 → 502")
A._imp_gemini_image = _orig
os.environ.pop("GEMINI_API_KEY", None)
if old_key is not None:
    os.environ["GEMINI_API_KEY"] = old_key

# ── ③ 일괄 반영 ──
r = c.post("/api/portfolio/bulk-import", json={"duplicate_mode": "overwrite", "items": [
    {"ticker": "005930.KS", "name": "삼성전자", "quantity": 55, "purchase_price": 66200, "currency": "USD"},
    {"ticker": "NVDA", "name": "Nvidia", "quantity": 12, "purchase_price": 118.5, "currency": "USD"},
    {"ticker": "", "quantity": 1, "purchase_price": 1},
    {"ticker": "AMD", "quantity": 0, "purchase_price": 100},
    {"ticker": "bad ticker!", "quantity": 1, "purchase_price": 1},
]})
j = r.get_json()
check(r.status_code == 200 and j["added"] == 1 and j["updated"] == 1 and j["skipped"] == 3, f"overwrite: 신규 1 · 갱신 1 · 건너뜀 3 ({j})")
with A.app.app_context():
    check(rows(uid) == [("005930.KS", "import", 55, 66200, "KRW"), ("MSFT", "manual", 1, 300, "USD"), ("NVDA", "import", 12, 118.5, "USD")],
          "overwrite: 수량 · 평단 교체 · source import · 국내 KRW 강제")
r = c.post("/api/portfolio/bulk-import", json={"duplicate_mode": "sum", "items": [
    {"ticker": "005930.KS", "quantity": 40, "purchase_price": 70000},
    {"ticker": "NVDA", "quantity": 4, "purchase_price": 130, "currency": "USD"},
    {"ticker": "NVDA", "quantity": 4, "purchase_price": 140, "currency": "USD"},
]})
j = r.get_json()
check(j["added"] == 0 and j["updated"] == 2, "sum: 갱신 2 (같은 요청 안 중복 티커 합침)")
with A.app.app_context():
    got = {t: (q, p) for t, _, q, p, _ in rows(uid)}
    exp_ks = round((55 * 66200 + 40 * 70000) / 95, 4)
    exp_nv = round((12 * 118.5 + 8 * 135) / 20, 4)
    check(got["005930.KS"] == (95, exp_ks), f"sum: 55+40=95주 · 가중평균 {exp_ks}")
    check(got["NVDA"] == (20, exp_nv), f"sum: NVDA 12+8=20주 · 가중평균 {exp_nv}")
r = c.post("/api/portfolio/bulk-import", json={"items": [{"ticker": "000660.KS", "name": "알수없는회사", "quantity": 1, "purchase_price": 1000}]})
with A.app.app_context():
    hx = H.query.filter_by(user_id=uid, ticker="000660.KS").first()
    check(hx is not None and hx.name != "알수없는회사" and hx.currency == "KRW", f"직접 입력한 티커 → STOCK_DB 이름 ({hx and hx.name})")
    A.db.session.delete(hx)
    A.db.session.commit()
r = c.post("/api/portfolio/bulk-import", json={"duplicate_mode": "zz", "items": []})
check(r.status_code == 400, "duplicate_mode 잘못되면 400")
r = c.post("/api/portfolio/bulk-import", json={"items": [{}] * 201})
check(r.status_code == 400, "items 200개 초과 400")

# ── ④ 토스 동기화: toss 행만 교체, import 보존, manual 같은 티커는 toss 로 전환 ──
with A.app.app_context():
    A.db.session.add(H(user_id=uid, ticker="TSLA", name="Tesla", quantity=9, purchase_price=200, currency="USD", source="toss"))
    A.db.session.commit()
    toss_items = [
        {"symbol": "MSFT", "market": "US", "quantity": 2, "avg_price": 410.0, "name": "마이크로소프트"},   # manual → toss 전환
        {"symbol": "005930", "market": "KR", "quantity": 5, "avg_price": 71000, "name": "삼성전자"},       # import 행 있음 → 별도 toss 행
        {"symbol": "AAPL", "market": "US", "quantity": 1, "avg_price": 190, "name": "애플"},              # 신규 toss
    ]
    imported = A._sync_toss_holdings(uid, toss_items)
    check(sorted(imported) == ["005930.KS", "AAPL", "MSFT"], "토스 동기화 반영 티커 3")
    rs = rows(uid)
    check(("TSLA", "toss", 9, 200, "USD") not in rs, "이전 toss 행(TSLA) 삭제")
    check(("MSFT", "toss", 2, 410, "USD") in rs and not any(t == "MSFT" and s == "manual" for t, s, *_ in rs),
          "같은 티커 manual 행은 새로 넣지 않고 toss 로 갱신")
    check(("005930.KS", "import", 95, exp_ks, "KRW") in rs and ("005930.KS", "toss", 5, 71000, "KRW") in rs,
          "import 행(타 증권사)은 그대로 · 토스 삼성전자는 별도 행")
    check(("NVDA", "import", 20, exp_nv, "USD") in rs and ("AAPL", "toss", 1, 190, "USD") in rs, "NVDA import 보존 · AAPL toss 신규")
    A._sync_toss_holdings(uid, toss_items[:1])
    rs = rows(uid)
    check(sum(1 for r_ in rs if r_[1] == "toss") == 1 and sum(1 for r_ in rs if r_[1] == "import") == 2,
          "재동기화: toss 행만 다시 채움 · import 2행 유지")
    # parse-import existing 은 같은 티커면 토스 아닌 행 우선
    ex = A._imp_existing_map(uid)
    check(ex["005930.KS"].source == "import", "existing: 같은 티커 여러 행이면 토스 아닌 행 우선")

# ④-2 import-toss 라우트: 권한 없으면 403 (기존 동작 유지)
r = c.post("/api/portfolio/import-toss")
check(r.status_code in (400, 403, 503), f"import-toss: 키 미설정 · 소유자 아니면 거부 ({r.status_code})")

with A.app.app_context():
    cleanup()


def test_all_checks_passed():
    assert failed == 0, f"{failed} check(s) failed"


if __name__ == "__main__":
    print(f"\n{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
