"""미국 종목 한글명(sa-v207): data/us_name_ko.json 정합성 · 표시 헬퍼 · 한글 검색. 네트워크 없음."""
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import market.us_names as us_names  # noqa: E402

passed = failed = 0


def check(ok, msg):
    global passed, failed
    if ok:
        passed += 1
        print("✓", msg)
    else:
        failed += 1
        print("✗", msg)


def _load(name):
    with open(os.path.join(ROOT, "data", name), encoding="utf-8") as f:
        return json.load(f)


KO, DB, SU, TU = _load("us_name_ko.json"), _load("stock_db.json"), _load("sector_universe.json"), _load("theme_universe.json")
syms = {s["symbol"] for s in DB}
# 아레나 M17: 미국 대표 ETF 한글명(유니버스 밖) — 표시 전용
US_ETF_KO = {"QQQ", "QQQM", "SPY", "VOO", "IVV", "VTI", "IWM", "DIA", "VT", "SOXX", "SMH", "XLK", "XLF", "XLE", "XLV",
             "XLI", "ARKK", "SCHD", "JEPI", "JEPQ", "TLT", "IEF", "SHY", "BND", "HYG", "GLD", "SLV", "USO",
             "TQQQ", "SQQQ", "SOXL", "SOXS"}
check(len(KO) >= 180, f"한글명 180개 이상 ({len(KO)}개)")
US_ALL = set(SU["US"]) | {s["symbol"] for s in DB if not s["symbol"].endswith((".KS", ".KQ"))}
check(len(US_ALL) >= 569 and not (US_ALL - set(KO)), f"미국 유니버스 전체 {len(US_ALL)}종목 매핑 → 빠짐 {sorted(US_ALL - set(KO))[:10]}")
check(all(v.strip() and (re.search("[가-힣]", v) or t in US_ETF_KO) for t, v in KO.items()),
      "모든 한글명이 비어 있지 않고 한글 포함 (대표 ETF 의 'S&P500 ETF' 같은 표기는 예외)")
check(not [t for t, v in KO.items() if "(" in v or ")" in v], "한글명 값에 괄호 없음 (표시 때 겹괄호 방지)")
check(all(t in syms or t in SU["US"] or t in US_ETF_KO for t in KO), "모든 티커가 stock_db · sector_universe US · 대표 ETF 목록 안")
check(all(re.search("[가-힣A-Z0-9]", v) for v in KO.values()), "값이 비어 있지 않음")
us_theme = {t for th in TU["themes"] if th["market"] == "US" for t in th["tickers"]}
check(not (us_theme - set(KO)), f"미국 세부 테마 구성 종목 전부 매핑 → 빠짐 {sorted(us_theme - set(KO))}")
check(not [s for s in DB if "((" in s["name"]], "stock_db 이름에 겹괄호 없음")
check(not [s["symbol"] for s in DB if not s["symbol"].endswith((".KS", ".KQ")) and re.search("[가-힣]", s["name"])],
      "stock_db 미국 종목 이름에 한글 직접 기입 없음 (한글명은 us_name_ko.json 한 곳)")

f = us_names.format_display_name
check(not [t for t in US_ALL if "((" in f(t, (SU["US"].get(t) or {}).get("name") or t)], "전 종목 표시명 겹괄호 0건")
check(f("NVDA", "Nvidia") == "Nvidia (엔비디아)", "NVDA → 'Nvidia (엔비디아)'")
US_DB = [s for s in DB if not s["symbol"].endswith((".KS", ".KQ"))]
check(not [s["symbol"] for s in US_DB if f(s["symbol"], s["name"]).count("(") > 1], "stock_db 미국 이름 표시명 괄호 1쌍 이하 ('Lilly (Eli)' 등 정리)")
check(f("LLY", "Lilly (Eli)") == "Eli Lilly (일라이 릴리)", "'Lilly (Eli)' → 'Eli Lilly (일라이 릴리)'")
check(f("HD", "Home Depot (The)") == "The Home Depot (홈디포)", "'Home Depot (The)' → 'The Home Depot (홈디포)'")
check(f("GOOGL", "Alphabet Inc. (Class A)") == "Alphabet Inc. Class A (알파벳)", "'(Class A)' 괄호 풀기")
check(f("005930.KS", "삼성전자") == "삼성전자", "국내 종목은 그대로")
check(f("NVDA", "Nvidia (엔비디아)") == "Nvidia (엔비디아)", "이미 한글 포함이면 그대로 (겹괄호 방지)")
check(f("ZZZZ", "Foo") == "Foo", "매핑 없는 티커는 그대로")
check(f("IBM", "IBM") == "IBM (아이비엠)", "약어 종목도 한글 읽기 병기 (IBM → 'IBM (아이비엠)')")
check(f("nvda", None) == "nvda (엔비디아)", "이름 없으면 티커 + 한글, 소문자 티커도 매칭")
check(us_names.search_ko("엔비디아")[:1] == ["NVDA"], "'엔비디아' → NVDA")
check(us_names.search_ko("팔 란티어")[:1] == ["PLTR"], "공백 무시: '팔 란티어' → PLTR")
check("AVGO" in us_names.search_ko("브로드"), "앞부분만: '브로드' → AVGO 포함")
check(us_names.search_ko("") == [], "빈 검색어 → []")

print(f"\n{passed} passed, {failed} failed")
print("ALL PASS" if not failed else "SOME FAILED")


def test_all_checks_passed():
    assert failed == 0, f"{failed} checks failed (위 ✗ 출력 참고)"


if __name__ == "__main__":
    sys.exit(1 if failed else 0)
