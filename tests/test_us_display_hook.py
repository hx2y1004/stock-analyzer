"""미국 종목 표시명 응답 훅(app._us_display_names) — DB name 은 그대로, 응답 직렬화 때만 '영문 (한글)' (네트워크 없음).

after_request 체인을 허용 경로 · 밖 요청 문맥으로 직접 태워 응답을 비교한다.
실행:  python tests/test_us_display_hook.py      (저장소 루트에서 · pytest 도 가능)
"""
import os
import sys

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
from flask import jsonify

PAYLOAD = {
    "name": "공격형 모멘텀 (AI)",                                   # ticker 없는 dict 의 name 은 그대로
    "positions": [
        {"ticker": "CHTR", "name": "Charter Communications", "quantity": 1},
        {"ticker": "LLY", "name": "Lilly (Eli)"},
        {"ticker": "SNDK", "name": "Sandisk (샌디스크)"},               # 이미 한글 → 그대로
        {"ticker": "005930.KS", "name": "삼성전자"},
        {"ticker": "ZZZZ", "name": "Unknown Corp"},
    ],
    "rule": {"ticker": "NET", "stock_name": "Cloudflare"},
    "idx": {"symbol": "RBLX", "name": "Roblox"},
    "theme": {"name": "AI 반도체", "tickers": ["NVDA"]},
}


def call(path, payload, gzip_ok=False):
    """실제 after_request 체인(등록 역순)을 그대로 태운다 — 라우트 추가 없이 (pytest 에서 앱이 이미 요청을 받은 뒤라도 안전)."""
    hdr = {"Accept-Encoding": "gzip"} if gzip_ok else {}
    with A.app.test_request_context(path, headers=hdr):
        resp = jsonify(payload)
        for fn in reversed(A.app.after_request_funcs.get(None, [])):
            resp = fn(resp)
        return resp


import gzip, json
r = call("/api/portfolio", PAYLOAD).get_json()
pos = {p["ticker"]: p["name"] for p in r["positions"]}
check(pos["CHTR"] == "Charter Communications (차터 커뮤니케이션즈)", f"CHTR → {pos['CHTR']}")
check(pos["LLY"] == "Eli Lilly (일라이 릴리)", f"S&P 괄호 표기 정리: LLY → {pos['LLY']}")
check(pos["SNDK"] == "Sandisk (샌디스크)", "이미 한글 포함이면 그대로 (겹괄호 방지)")
check(pos["005930.KS"] == "삼성전자", "국내 종목 그대로")
check(pos["ZZZZ"] == "Unknown Corp", "매핑 없는 티커 그대로")
check(r["positions"][0]["quantity"] == 1 and r["positions"][0]["ticker"] == "CHTR", "다른 필드 · ticker 불변")
check(r["rule"]["stock_name"] == "Cloudflare (클라우드플레어)", "stock_name 키도 변환 (알림 규칙)")
check(r["idx"]["name"] == "Roblox (로블록스)", "symbol 키 dict 도 변환")
check(r["name"] == "공격형 모멘텀 (AI)" and r["theme"]["name"] == "AI 반도체", "ticker 없는 dict 의 name 은 그대로")
for path in ("/api/ai-bots/aggressive_momentum", "/api/bots/signals", "/api/trading/dashboard", "/api/leaderboard",
             "/api/screener", "/api/trends/setups", "/api/watchlist/quotes", "/api/alerts/rules"):
    check(call(path, PAYLOAD).get_json()["positions"][0]["name"].endswith("(차터 커뮤니케이션즈)"), f"적용 경로 {path}")

r2 = call("/api/analyze/x", PAYLOAD).get_json()
check(r2["positions"][0]["name"] == "Charter Communications", "허용 경로 밖 응답은 건드리지 않음")
check(PAYLOAD["positions"][0]["name"] == "Charter Communications", "원본 객체(DB 값 대역) 불변")

big = {"items": [{"ticker": "LLY", "name": "Lilly (Eli)", "pad": "x" * 200} for _ in range(300)]}
resp = call("/api/portfolio", big, gzip_ok=True)
body = json.loads(gzip.decompress(resp.get_data())) if resp.headers.get("Content-Encoding") == "gzip" else resp.get_json()
check(resp.headers.get("Content-Encoding") == "gzip" and body["items"][0]["name"] == "Eli Lilly (일라이 릴리)",
      "큰 응답: 변환 후 gzip 압축 (훅 순서)")

print(f"\n{passed} passed, {failed} failed")
print("ALL PASS" if not failed else "SOME FAILED")


def test_all_checks_passed():
    assert failed == 0, f"{failed} checks failed (위 ✗ 출력 참고)"


if __name__ == "__main__":
    sys.exit(1 if failed else 0)
