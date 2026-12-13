"""sa-v232 D7 · S6 · B7 — 한국 시장경보 수집 · 배지 · 봇 섀도우 (네트워크 없음, fetcher 주입).

실행:  python tests/test_kr_warnings.py      (저장소 루트에서 · pytest 도 가능)
"""
import os
import sys
from datetime import date, datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for k in ("BOT_SCHEDULER", "SECTORMAP_SCHEDULER", "SCREENER_SCHEDULER", "TRENDS_SCHEDULER"):
    os.environ.setdefault(k, "0")
os.environ.setdefault("DISCLOSURES_ENABLED", "0")
os.environ.setdefault("FLASK_SECRET_KEY", "test-only-key")

import app as A
import market.kr_warnings as KW
import screening.trend_setups as TS
import bots.bot_report as REP
from models import db, AiSignal

passed = failed = 0


def check(cond, msg):
    global passed, failed
    if cond:
        passed += 1
        print("✓", msg)
    else:
        failed += 1
        print("✗", msg)


class FakeCache:
    def __init__(self):
        self.store, self.mem = {}, []

    def get(self, key, use_mem=True):
        self.mem.append(("get", key, use_mem))
        return (self.store[key], None) if key in self.store else None

    def put(self, key, ticker, ct, payload, model=None, ttl_seconds=None, use_mem=True, **kw):
        self.mem.append(("put", key, use_mem, ttl_seconds))
        self.store[key] = payload


# ── 1) 파싱 ────────────────────────────────────────────────────────────────────
html = ('<a href="/item/main.naver?code=005930">삼성전자</a><a href="/item/main.naver?code=000660">x</a>'
        '<a href="/item/main.naver?code=005930">dup</a><a href="/item/main.naver?code=12345">short</a>')
check(KW.parse_codes(html) == ["005930", "000660"], "parse_codes: 6자리 · 순서 유지 · 중복 제거 · 5자리 무시")
check(KW.parse_codes("") == [] and KW.parse_codes(None) == [], "parse_codes: 빈 입력")
check(KW.parse_items([{"itemcode": "208640"}, {"itemcode": "0023A0"}, {"itemcode": "ABC"}, {"itemcode": "208640"}, "x"])
      == ["208640", "0023A0"], "parse_items: JSON itemcode (영숫자 신규 코드 포함 · 잘못된 값 제외)")

# ── 2) 우선순위 · refresh · 캐시 보호 ─────────────────────────────────────────────
lists = {"danger": ["111111"], "warning": ["111111", "222222"], "admin": ["222222", "333333"]}
fetch = lambda spec: lists[spec["level"]]
c = FakeCache()
p = KW.refresh(c, fetcher=fetch, today=date(2026, 12, 14))
check(p["codes"]["111111"]["level"] == "danger" and p["codes"]["222222"]["level"] == "warning"
      and p["codes"]["333333"] == {"level": "admin", "label": "관리종목"}, "중복 시 danger > warning > admin 1개만")
check(p["counts"] == {"danger": 1, "warning": 1, "admin": 1} and p["as_of"] == "2026-12-14", "counts · as_of")
puts = [m for m in c.mem if m[0] == "put"]
check(puts and puts[-1][1] == "kr_market_warnings" and puts[-1][2] is False and puts[-1][3] == 7 * 86400,
      "AiCache kr_market_warnings 저장 · use_mem=False · TTL 7일")
p2 = KW.refresh(c, fetcher=lambda spec: [], today=date(2026, 12, 15))
check(c.store["kr_market_warnings"]["as_of"] == "2026-12-14" and p2.get("kept") is True, "0건이면 기존 캐시 유지 (덮어쓰지 않음)")


def boom(spec):
    raise RuntimeError("down")


KW.refresh(c, fetcher=boom)
check(c.store["kr_market_warnings"]["codes"]["111111"]["level"] == "danger", "전부 실패해도 기존 캐시 유지")
part = KW.refresh(c, fetcher=lambda s: boom(s) if s["level"] == "danger" else lists[s["level"]], today=date(2026, 12, 16))
check(part["codes"]["111111"]["level"] == "warning" and part.get("errors"), "등급 하나 실패 → 그 등급만 비고 나머지 저장 · errors 기록")
KW.refresh(c, fetcher=fetch, today=date(2026, 12, 14))

# ── 3) 조회 ────────────────────────────────────────────────────────────────────
c.mem.clear()
c.store["kr_market_warnings"]["codes"]["005930"] = {"level": "warning", "label": "투자경고"}
check(KW.get_warning("005930.KS", c) == {"level": "warning", "label": "투자경고", "as_of": "2026-12-14"}, "get_warning('005930.KS') 매칭")
check(KW.get_warning("005930", c)["label"] == "투자경고" and KW.get_warning("005930.KQ", c) is not None, "6자리 · .KQ 도 매칭")
check(KW.get_warning("AAPL", c) is None and KW.get_warning("000001.KS", c) is None and KW.get_warning("7203.T", c) is None,
      "미국 · 일본 · 목록 밖 → None")
check(all(m[2] is False for m in c.mem), "조회도 use_mem=False")
check(KW.get_all(None) == {"as_of": None, "counts": {}, "codes": {}}, "캐시 없으면 빈 구조")

# ── 4) 발굴 탭 배지 (D7) ───────────────────────────────────────────────────────
d = {"intraday_drop": True, "market_warning": {"level": "danger", "label": "투자위험", "as_of": "2026-12-14"},
     "earnings_dday": 2, "caution": "유상증자", "phase": None, "perfect": True}
bs = TS.compose_badges(d)
check(bs[0]["k"] == "drop" and bs[1] == {"t": "⚠ 투자위험", "k": "drop", "title": "KRX 투자위험 지정 종목 (기준 2026-12-14)"},
      "경고 배지: 장중 급락 바로 다음 · k=drop · 기준일 툴팁")
check(TS.compose_badges({"market_warning": {"level": "admin", "label": "관리종목", "as_of": None}})[0]["t"] == "⚠ 관리종목",
      "급락 없으면 경보 배지가 맨 앞")
check(not any("투자" in b["t"] for b in TS.compose_badges({})), "경보 없으면 배지 없음")
ctx = {"warnings": {"as_of": "2026-12-14", "codes": {"005930": {"level": "warning", "label": "투자경고"}}}}
row = {"ticker": "005930.KS", "total_score": 70}
TS.enrich(row, ctx, sector_of=lambda t: None)
check(row["market_warning"] == {"level": "warning", "label": "투자경고", "as_of": "2026-12-14"}
      and row["badges"][0]["t"] == "⚠ 투자경고", "enrich → market_warning · 배지")
row2 = TS.enrich({"ticker": "000660.KS", "total_score": 70}, ctx, sector_of=lambda t: None)
check(row2["market_warning"] is None, "목록 밖 종목은 None")
saved_ts = TS.D.get("ai_cache")
TS.D["ai_cache"] = c
with A.app.app_context():
    cx = TS._context("KR", ["005930.KS"], date(2026, 12, 14))
    cu = TS._context("US", ["AAPL"], date(2026, 12, 14))
TS.D["ai_cache"] = saved_ts
check(cx["warnings"]["codes"]["005930"]["label"] == "투자경고" and cu["warnings"] is None, "_context: 한국만 경보 1회 읽기")

# ── 5) B7 봇 섀도우 ────────────────────────────────────────────────────────────
saved = {k: REP.D.get(k) for k in ("ai_cache", "scope")}
cache = FakeCache()
with A.app.app_context():
    try:
        now = datetime.utcnow()
        sigs = [AiSignal(strategy_key="aggressive_momentum", ticker="005930.KS", name="t", market="KR", signal_date=date.today(),
                         price_at_signal=100, status="PENDING", created_at=now),
                AiSignal(strategy_key="baseline_quant", ticker="000660.KS", name="t", market="KR", signal_date=date.today(),
                         price_at_signal=100, status="PENDING", created_at=now),
                AiSignal(strategy_key="baseline_quant", ticker="AAPL", name="t", market="US", signal_date=date.today(),
                         price_at_signal=100, status="PENDING", created_at=now)]
        db.session.add_all(sigs)
        db.session.commit()
        ids = [s.id for s in sigs]
        REP.D["ai_cache"] = cache
        REP.D["scope"] = lambda m, q: q.filter(m.id.in_(ids)) if m is AiSignal else q
        cache.store["bot_warning_shadow"] = {"999": {"d": "2026-01-01", "t": "OLD.KS"}}
        today = datetime.now(REP.KST).date()
        check(REP.record_warning_shadow("US", c.store["kr_market_warnings"], today) == 0, "미국은 기록 안 함")
        n = REP.record_warning_shadow("KR", c.store["kr_market_warnings"], today)
        sh = cache.store["bot_warning_shadow"]
        check(n == 2 and set(sh) == {str(ids[0]), str(ids[1])}, f"오늘 한국 신호 2건 기록 · 120일 지난 항목 컷 ({n})")
        e0 = sh[str(ids[0])]
        check(e0["level"] == "warning" and e0["label"] == "투자경고" and e0["warn_as_of"] == "2026-12-14"
              and e0["bot"] == "aggressive_momentum" and e0["t"] == "005930.KS", "경보 종목 매칭 · 기준일")
        check(sh[str(ids[1])]["level"] is None, "경보 없는 종목도 기록 (level None, 비교군)")
        check(all(m[2] is False for m in cache.mem), "bot_warning_shadow use_mem=False")
        check(all(s.status == "PENDING" for s in AiSignal.query.filter(AiSignal.id.in_(ids)).all()), "매매 상태 무변경 (차단 없음)")
    finally:
        db.session.rollback()
        AiSignal.query.filter(AiSignal.ticker.in_(["005930.KS", "000660.KS", "AAPL"]), AiSignal.name == "t").delete(synchronize_session=False)
        db.session.commit()
        for k, v in saved.items():
            if v is None:
                REP.D.pop(k, None)
            else:
                REP.D[k] = v

# ── 6) app 연결: 종목 상세 · _on_roi_batch 순서 ──────────────────────────────────
import inspect
src = inspect.getsource(A._on_roi_batch)
order = [src.find(x) for x in ("kr_warnings.refresh", "bot_report.on_batch", "record_warning_shadow",
                                "update_signal_benchmarks", "verdict_forward.settle_batch")]
check(all(i > 0 for i in order) and order == sorted(order), "_on_roi_batch 순서: 경보 → ROI → 섀도우 → 지수 → 판정 정산")
ts_src = inspect.getsource(TS.on_batch)
check("kr_warnings" not in ts_src and "refresh" not in ts_src, "trend_setups.on_batch 에는 경보 수집 없음")

print(f"\n{passed} passed, {failed} failed")


def test_all_checks_passed():
    assert failed == 0, f"{failed} checks failed (위 ✗ 출력 참고)"


if __name__ == "__main__":
    sys.exit(1 if failed else 0)
