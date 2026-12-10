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

# 네트워크 없이: 네이버 자동완성 · 야후 검색 · 환율은 가짜로 (sa-v220)
REMOTE_CALLS = []
_ORIG = {k: getattr(A, k) for k in ("_imp_naver_ac", "_imp_yahoo_search", "_get_usd_krw_rate", "_fx_to_krw",
                                    "_imp_yahoo_search_candidates", "_imp_quote_px")}
FAKE_NAVER = {"KODEX 미국AI광통신네트워크": ("0000A1.KS", "KODEX 미국AI광통신네트워크")}
FAKE_YAHOO = {"BOTZ": ("BOTZ", "Global X Robotics & AI"), "GX ROBOTICS & AI ETF": ("BOTZ", "Global X Robotics & AI"),
              "8058.T": ("8058.T", "MITSUBISHI CORP")}
A._imp_naver_ac = lambda q: (REMOTE_CALLS.append(("naver", q)), FAKE_NAVER.get(q))[1]
A._imp_yahoo_search = lambda q: (REMOTE_CALLS.append(("yahoo", q)), FAKE_YAHOO.get(q))[1]
A._get_usd_krw_rate = lambda: 1400.0
A._fx_to_krw = lambda cur: {"JPY": 9.5, "HKD": 180.0}.get(cur)
# sa-v221: 야후 후보 검색 · 시세도 가짜로
FAKE_CANDS = {"GX ROBOTICS & AI ETF": [("BOTZ", "Global X Robotics & AI"), ("2638.T", "GLOBAL X JAPAN ROBOTICS & AI")]}
FAKE_QUOTE = {"TSLA": (430.0, "USD"), "BOTZ": (32.0, "USD"), "2638.T": (2280.0, "JPY"), "8058.T": (3000.0, "JPY")}
A._imp_yahoo_search_candidates = lambda q: (REMOTE_CALLS.append(("yahoo_c", q)), FAKE_CANDS.get(q, []))[1]
A._imp_quote_px = lambda sym: FAKE_QUOTE.get(sym)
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

# ── ⑥ sa-v220: 평단가 역산 · 현금 제외 · 신규 ETF/해외/일본 매핑 · JPY 원화 합산 ──
A._IMP_REMOTE.clear()
check(A._currency_for_ticker("8058.T") == "JPY" and A._currency_for_ticker("0700.HK") == "HKD"
      and A._currency_for_ticker("005930.KS") == "KRW" and A._currency_for_ticker("AAPL") == "USD", "_currency_for_ticker")
check(A._imp_estimate_price(55, 1218800, 234300, "KRW", "KRW") == 17900, "역산: (1,218,800 − 234,300) ÷ 55 = 17,900원")
exp_usd = round((1388877 + 573024) / 3 / 1400.0, 2)
check(A._imp_estimate_price(3, 1388877, -573024, "KRW", "USD") == exp_usd, f"역산: 원화 표시 해외주식 → 달러 평단 {exp_usd}")
exp_jpy = round((500000 - 20000) / 10 / 9.5, 1)
check(A._imp_estimate_price(10, 500000, 20000, "KRW", "JPY") == exp_jpy, f"역산: 원화 표시 일본주식 → 엔 평단 {exp_jpy}")
check(A._imp_estimate_price(5, 1000, None, "KRW", "KRW") is None and A._imp_estimate_price(5, 1000, 2000, "KRW", "KRW") is None,
      "역산 불가: 손익 없음 · 원가 ≤ 0")
_orig = A._imp_gemini_image
os.environ["GEMINI_API_KEY"] = "test-dummy"
A._imp_gemini_image = lambda b, m: [
    {"name": "KODEX 미국AI광통신네트워크", "ticker_hint": "", "quantity": 55, "purchase_price": 0, "currency": "KRW",
     "eval_amount": 1218800, "pnl_amount": 234300, "display_currency": "KRW"},
    {"name": "테슬라", "ticker_hint": "TSLA", "quantity": 3, "purchase_price": 0, "currency": "USD",
     "eval_amount": 1388877, "pnl_amount": -573024, "display_currency": "KRW"},
    {"name": "GX ROBOTICS & AI ETF", "ticker_hint": "BOTZ", "quantity": 4, "purchase_price": 30.5, "currency": "USD"},
    {"name": "미쓰비시상사", "ticker_hint": "8058.T", "quantity": 100, "purchase_price": 0, "currency": "JPY",
     "eval_amount": 3000000, "pnl_amount": "−150000", "display_currency": "KRW"},
    {"name": "USD(외화예수금)", "ticker_hint": "", "quantity": 1, "purchase_price": 1, "currency": "USD"},
    {"name": "현금잔고(예수금)", "ticker_hint": "", "quantity": 1, "purchase_price": 1, "currency": "KRW"},
    {"name": "RP", "ticker_hint": "", "quantity": 1, "purchase_price": 1, "currency": "KRW"},
]
r = c.post("/api/portfolio/parse-import", json={"mode": "image", "image_data": "data:image/png;base64,cG5n"})
j = r.get_json()
A._imp_gemini_image = _orig
os.environ.pop("GEMINI_API_KEY", None)
if old_key is not None:
    os.environ["GEMINI_API_KEY"] = old_key
by = {x["raw_name"]: x for x in (j or {}).get("items", [])}
check(r.status_code == 200 and len(by) == 4, f"현금성 3건(USD 외화예수금 · 현금잔고 · RP) 제외 → 4건 ({len(by)})")
k = by.get("KODEX 미국AI광통신네트워크") or {}
check(k.get("ticker") == "0000A1.KS" and k.get("match") == "naver" and k.get("currency") == "KRW", "신규 국내 ETF → 네이버 자동완성 폴백")
check(k.get("purchase_price") == 17900 and k.get("price_estimated") is True, "종합잔고: 평단가 17,900 역산 · price_estimated")
t_ = by.get("테슬라") or {}
check(t_.get("ticker") == "TSLA" and t_.get("currency") == "USD" and t_.get("purchase_price") == exp_usd and t_.get("price_estimated") is True,
      f"해외주식 원화 표시 → 달러 평단 {t_.get('purchase_price')}")
g = by.get("GX ROBOTICS & AI ETF") or {}
check(g.get("ticker") == "BOTZ" and g.get("match") == "yahoo" and "price_estimated" not in g, "해외 ETF 힌트 BOTZ → 야후 검색 확인 · 평단 그대로")
m = by.get("미쓰비시상사") or {}
check(m.get("ticker") == "8058.T" and m.get("currency") == "JPY" and m.get("purchase_price") == round(3150000 / 100 / 9.5, 1),
      f"일본주식 8058.T · JPY · 엔 평단 역산 ({m.get('purchase_price')})")
check(("naver", "미쓰비시상사") not in REMOTE_CALLS, "일본 힌트(8058.T)는 로컬에서 바로 매핑 (원격 조회 없음)")
n_calls = len(REMOTE_CALLS)
A._imp_resolve("KODEX 미국AI광통신네트워크", "", "KRW", remote={"n": 5})
check(len(REMOTE_CALLS) == n_calls, "원격 결과 6시간 메모 (같은 이름 재조회 없음)")
check(A._imp_resolve("없는회사zz", "", "KRW", remote=None)[3] is False, "remote 미지정이면 원격 조회 안 함")
r = c.post("/api/portfolio/parse-import", json={"mode": "text", "text": "현금잔고 1 1\n외화예수금 2 2\n삼성전자 1 70000"})
check([x["ticker"] for x in r.get_json()["items"]] == ["005930.KS"], "텍스트: 현금성 줄 제외")

# JPY 종목 저장 · 원화 합산
r = c.post("/api/portfolio/bulk-import", json={"items": [
    {"ticker": "8058.T", "name": "MITSUBISHI CORP", "quantity": 100, "purchase_price": 3000, "currency": "USD"}]})
with A.app.app_context():
    hj = H.query.filter_by(user_id=uid, ticker="8058.T").first()
    check(hj is not None and hj.currency == "JPY", "bulk-import: .T 는 클라이언트 값과 무관하게 JPY")
    A.db.session.delete(hj)
    A.db.session.commit()
summ = A._portfolio_summary([
    {"ticker": "8058.T", "name": "Mitsubishi", "quantity": 100, "purchase_price": 3000, "current_price": 3200, "currency": "JPY"},
    {"ticker": "AAPL", "name": "Apple", "quantity": 1, "purchase_price": 100, "current_price": 110, "currency": "USD"},
    {"ticker": "005930.KS", "name": "삼성전자", "quantity": 1, "purchase_price": 70000, "current_price": 71000, "currency": "KRW"},
])
exp_val = round(100 * 3200 * 9.5 + 110 * 1400 + 71000)
check(summ["total_value_krw"] == exp_val, f"JPY 는 엔 환율로 원화 합산 ({summ['total_value_krw']} == {exp_val}, 달러 환율이면 {round(100*3200*1400 + 110*1400 + 71000)})")
check(summ["fx_rates"] == {"JPY": 9.5, "USD": 1400.0, "KRW": 1.0}, f"summary.fx_rates {summ['fx_rates']}")

# ── ⑦ sa-v221: 영숫자 국내 ETF 코드 · 원격 캐시 · 동명이인 주가 구분 · 기타 통화 환율 폴백 ──
class _Resp:
    def __init__(self, code, js):
        self.status_code, self._js = code, js

    def json(self):
        return self._js


_real_get = A.requests.get
_naver_items = [
    {"code": "0023A0", "name": "SOL 미국양자컴퓨팅TOP10", "typeCode": "KOSPI", "nationCode": "KOR"},
    {"code": "0173Y0", "name": "TIGER 미국AI전력SMR", "typeCode": "KOSPI", "nationCode": "KOR"},
    {"code": "0180V0", "name": "KODEX 미국휴머노이드로봇", "typeCode": "KOSPI", "nationCode": "KOR"},
]
_naver_qs = []


def _fake_get(url, params=None, **kw):
    q = (params or {}).get("q")
    _naver_qs.append((q, kw.get("timeout")))
    it = next((x for x in _naver_items if x["name"].replace(" ", "") == (q or "").replace(" ", "")), None)
    if it and " " in (q or ""):
        return _Resp(200, {"items": []})                     # 공백 있는 질의는 빈 결과 → 공백 뺀 재시도에서 찾음
    return _Resp(200, {"items": [it] if it else []})


A.requests.get = _fake_get
try:
    for it in _naver_items:
        got = _ORIG["_imp_naver_ac"](it["name"])
        check(got is not None and got[0] == it["code"] + ".KS", f"네이버 영숫자 코드 {it['code']} → {got and got[0]}")
    check(all(t == 6 for _, t in _naver_qs) and any(" " not in (q or "") for q, _ in _naver_qs),
          "네이버: timeout 6초 · 빈 결과면 공백 뺀 질의로 재시도")
finally:
    A.requests.get = _real_get
check(A._toss_symbol_to_ticker("0023A0", "US") == "0023A0.KS" and A._toss_symbol_to_ticker("AAPL", "US") == "AAPL",
      "_toss_symbol_to_ticker: 영숫자 6자리 → .KS, 미국 티커는 그대로")
check(A._imp_resolve("TIGER 글로벌AI사이버보안", "0173Y0")[0] == "0173Y0.KS"
      and A._imp_resolve("x", "(0180V0)")[0] == "0180V0.KS" and A._imp_resolve("x", "A0023A0")[0] == "0023A0.KS",
      "_imp_resolve: 영숫자 코드 힌트 0173Y0 · (0180V0) · A0023A0")
r = c.post("/api/portfolio/parse-import", json={"mode": "text", "text": "0023A0 SOL 미국양자컴퓨팅TOP10 10 15000"})
check(r.get_json()["items"][0]["ticker"] == "0023A0.KS", "텍스트: 영숫자 코드 토큰 인식")

# 원격 캐시: 예외는 캐시 안 함 · 못 찾음은 5분 · 찾음은 6시간
A._IMP_REMOTE.clear()
_n = {"c": 0}


def _boom(q):
    _n["c"] += 1
    if _n["c"] == 1:
        raise TimeoutError("x")
    return ("418670.KS", "TIGER 글로벌AI사이버보안")


check(A._imp_remote_cached("naver", "TIGER 글로벌AI사이버보안", _boom) is None and ("naver", "TIGER 글로벌AI사이버보안") not in A._IMP_REMOTE,
      "원격 캐시: 예외는 저장 안 함")
check(A._imp_remote_cached("naver", "TIGER 글로벌AI사이버보안", _boom) == ("418670.KS", "TIGER 글로벌AI사이버보안") and _n["c"] == 2,
      "원격 캐시: 다음 호출에서 다시 조회해 성공")
A._imp_remote_cached("naver", "없는ETF", lambda q: None)
check(A._IMP_REMOTE[("naver", "없는ETF")][2] == 300 and A._IMP_REMOTE[("naver", "TIGER 글로벌AI사이버보안")][2] == 6 * 3600,
      "원격 캐시: 못 찾음 300초 · 찾음 6시간")

# 동명이인: GX ROBOTICS 16주 298,931원 → 2638.T (BOTZ 는 $32 ≈ 44,800원)
A._IMP_REMOTE.clear()
_orig = A._imp_gemini_image
os.environ["GEMINI_API_KEY"] = "test-dummy"
A._imp_gemini_image = lambda b, m: [
    {"name": "GX ROBOTICS & AI ETF", "ticker_hint": "BOTZ", "quantity": 16, "purchase_price": 0, "currency": "USD",
     "eval_amount": 298931, "pnl_amount": 10000, "display_currency": "KRW"},
    {"name": "테슬라", "ticker_hint": "TSLA", "quantity": 3, "purchase_price": 0, "currency": "USD",
     "eval_amount": 1388877, "pnl_amount": -573024, "display_currency": "KRW"},
]
r = c.post("/api/portfolio/parse-import", json={"mode": "image", "image_data": base64.b64encode(b"x" * 100).decode()})
its = {x["raw_name"]: x for x in r.get_json()["items"]}
g = its.get("GX ROBOTICS & AI ETF") or {}
check(g.get("ticker") == "2638.T" and g.get("currency") == "JPY" and g.get("match") == "price",
      f"동명이인: GX ROBOTICS 16주 298,931원 → {g.get('ticker')} {g.get('currency')}")
exp_gx = round((298931 - 10000) / 16 / 9.5, 1)
check(g.get("purchase_price") == exp_gx, f"동명이인 전환 뒤 엔화 평단 역산 {g.get('purchase_price')} == {exp_gx}")
check((its.get("테슬라") or {}).get("ticker") == "TSLA", "주가가 맞는 종목(TSLA)은 그대로")
check(A._imp_pick_by_price("GX ROBOTICS & AI ETF", "BOTZ", 45000, "yahoo", {"n": 5, "q": 10}) is None,
      "1주 평가액이 BOTZ 와 맞으면 바꾸지 않음")
check(A._imp_pick_by_price("SOL 미국양자", "0023A0.KS", 1000, "code", {"n": 5, "q": 10}) is None, "국내 코드는 주가 구분 생략")
A._imp_gemini_image = _orig
os.environ.pop("GEMINI_API_KEY", None)

# 기타 통화 환율: 실패하면 직전 성공 환율 유지 (1.0 아님)
_real_yf_ticker = A.yf.Ticker
_fx_val = {"v": 9.31}


class _FI:
    def __init__(self, v):
        self.last_price = v


class _T:
    def __init__(self, sym):
        if _fx_val["v"] is None:
            raise ConnectionError("x")
        self.fast_info = _FI(_fx_val["v"])


A.yf.Ticker = _T
try:
    A._FX_OTHER.clear()
    A._FX_OTHER_LAST.clear()
    check(_ORIG["_fx_to_krw"]("JPY") == 9.31, "환율: 성공 9.31")
    A._FX_OTHER.clear()
    _fx_val["v"] = None
    check(_ORIG["_fx_to_krw"]("JPY") == 9.31, "환율: 실패하면 직전 성공 9.31 유지")
    A._FX_OTHER.clear()
    A._FX_OTHER_LAST.clear()
    check(_ORIG["_fx_to_krw"]("JPY") == 9.2 and _ORIG["_fx_to_krw"]("HKD") == 180.0, "환율: 성공 기록 없으면 기본값 JPY 9.2 · HKD 180")
    A._FX_OTHER.clear()
    A._FX_OTHER_LAST.clear()
finally:
    A.yf.Ticker = _real_yf_ticker

with A.app.app_context():
    cleanup()
for _k, _v in _ORIG.items():
    setattr(A, _k, _v)
A._IMP_REMOTE.clear()


def test_all_checks_passed():
    assert failed == 0, f"{failed} check(s) failed"


if __name__ == "__main__":
    print(f"\n{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
