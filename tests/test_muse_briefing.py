"""시황 브리핑 Webhook (analysis/muse_briefing.py · /api/screener/muse-briefing) — 네트워크 · 실제 DB 없음.

AiCache · 스냅샷 · 공시 · 테마 뉴스는 가짜로 바꿔 끼우고 Flask test_client 로 인증 · 스팸 · upsert · 조회를 확인한다.
실행:  python tests/test_muse_briefing.py      (저장소 루트에서 · pytest 도 가능)
"""
import os
import sys
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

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
from analysis import muse_briefing as MB


# ── 가짜 의존성 ────────────────────────────────────────────────────────────────
class FakeCache:
    def __init__(self):
        self.store = {}

    def get(self, key, use_mem=True):
        return (self.store[key], None) if key in self.store else None

    def put(self, key, ticker, cache_type, payload, model=None, ttl_seconds=None, **kw):
        self.store[key] = payload


class Col:
    def __init__(self, name):
        self.name = name

    def in_(self, vals):
        vals = set(vals)
        return lambda r: getattr(r, self.name) in vals

    def __ge__(self, v):
        return lambda r: getattr(r, self.name) >= v


class Q:
    def __init__(self, rows, cols=None):
        self.rows, self.cols = rows, cols

    def filter(self, *preds):
        return Q([r for r in self.rows if all(p(r) for p in preds)], self.cols)

    def with_entities(self, *cols):
        return Q(self.rows, cols)

    def all(self):
        return [tuple(getattr(r, c.name) for c in self.cols) for r in self.rows] if self.cols else list(self.rows)

    def first(self):
        return self.rows[0] if self.rows else None


def model(rows, *cols):
    m = SimpleNamespace(query=Q(rows))
    for c in cols:
        setattr(m, c, Col(c))
    return m


NOW = datetime.now(timezone.utc)
SNAP = [
    SimpleNamespace(ticker="005930.KS", name="삼성전자", price=80000, ma20=75000, change_pct=1.2, volume_ratio=2.0),
    SimpleNamespace(ticker="247540.KQ", name="에코프로비엠", price=100000, ma20=110000, change_pct=-4.1, volume_ratio=1.0),
    SimpleNamespace(ticker="NVDA", name="Nvidia", price=150, ma20=140, change_pct=0.5, volume_ratio=1.1),
]
DISC = [SimpleNamespace(ticker="NVDA", disclosed_at=(NOW - timedelta(hours=3)).replace(tzinfo=None))]


class FakeTN:
    @staticmethod
    def themes():
        return [{"id": "kr_battery", "name": "2차전지 소재", "market": "KR", "tickers": ["247540.KQ"]},
                {"id": "kr_hbm", "name": "HBM", "market": "KR", "tickers": ["000660.KS"]},
                {"id": "kr_ship", "name": "조선", "market": "KR", "tickers": ["010140.KS"]}]

    @staticmethod
    def board(market="KR", sort="ratio", today=None):
        return [{"id": "kr_battery", "buzz_ratio": 2.1}, {"id": "kr_hbm", "buzz_ratio": 1.0}, {"id": "kr_ship", "buzz_ratio": 0.8}]


cache = FakeCache()
MB.D.update({"ai_cache": cache, "Snapshot": model(SNAP, "ticker"), "Disclosure": model(DISC, "ticker", "disclosed_at"),
             "theme_news": FakeTN})
MB._MEMO["themes"] = (0.0, None)

TODAY = str(MB.kst_today())
GOOD = {
    "date": TODAY, "slot": "kr_pre", "market": "KR",
    "summary_lines": ["반도체 강세 출발 예상", "2차전지 소재 관심 확대", "환율 안정"],
    "items": [
        {"title": "삼성전자 HBM4 공급 기대", "summary": "증권가 리포트", "source_tier": "news", "platform": "연합",
         "tickers": ["005930"], "sentiment": "positive", "source_url": "https://example.com/a", "mention_count": 12},
        {"title": "에코프로비엠 신규 수주설", "source_tier": "sns_rumor", "platform": "X", "tickers": ["247540"],
         "source_url": "https://example.com/b"},
        {"title": "엔비디아 루머 확산", "source_tier": "sns_rumor", "platform": "Reddit", "market": "US", "tickers": ["NVDA"]},
        {"title": "조선 업황 개선 커뮤니티 화제", "source_tier": "sns_rumor", "platform": "디시", "tickers": ["ZZZ1"],
         "source_url": "javascript:alert(1)"},
        {"title": "오늘 급등주 무료추천 받으세요", "source_tier": "sns_rumor"},
        {"title": "오픈채팅 입장하세요", "source_tier": "sns_rumor"},
        {"title": "수익인증 300%", "source_tier": "sns_rumor"},
        {"title": "정보 공유", "source_tier": "sns_rumor", "source_url": "https://t.me/abcd"},
        {"title": "차트 분석", "source_tier": "sns_rumor", "source_url": "https://bit.ly/xyz"},
    ],
}

c = A.app.test_client()
URL = "/api/screener/muse-briefing"


def test_all_checks_passed():
    global passed, failed
    passed = failed = 0
    prev = os.environ.pop("MUSE_WEBHOOK_TOKEN", None)
    try:
        # 1) 인증
        r = c.post(URL, json=GOOD, headers={"Authorization": "Bearer abc"})
        check(r.status_code == 503, f"토큰 미설정 → 503 ({r.status_code})")
        os.environ["MUSE_WEBHOOK_TOKEN"] = "test-token-123"
        r = c.post(URL, json=GOOD, headers={"Authorization": "Bearer wrong"})
        check(r.status_code == 401, f"토큰 불일치 → 401 ({r.status_code})")
        r = c.post(URL, json=GOOD)
        check(r.status_code == 401, "Authorization 헤더 없음 → 401")
        check(not cache.store, "인증 실패 때는 아무것도 저장 안 함")
        H = {"Authorization": "Bearer test-token-123"}
        r = c.post(URL, json={"date": "2026/12/10", "slot": "kr_pre", "market": "KR", "summary_lines": ["a"], "items": []}, headers=H)
        check(r.status_code == 400, "잘못된 date → 400")
        r = c.post(URL, json=dict(GOOD, slot="kr_xx"), headers=H)
        check(r.status_code == 400, "잘못된 slot → 400")
        r = c.post(URL, json=dict(GOOD, summary_lines=[]), headers=H)
        check(r.status_code == 400, "summary_lines 0개 → 400")
        r = c.post(URL, json=dict(GOOD, items=[{"title": f"t{i}"} for i in range(31)]), headers=H)
        check(r.status_code == 400, "items 31개 → 400")

        r = c.post(URL, json=GOOD, headers=H)
        j = r.get_json()
        check(r.status_code == 200 and j["ok"], f"정상 → 200 ({r.status_code})")
        check(set(j) >= {"ok", "date", "slot", "saved_items", "dropped_spam", "received_at"}, "응답 키 6개")

        # 2) 스팸
        check(j["dropped_spam"] == 5, f"무료추천 · 오픈채팅 · 수익인증 · t.me/ · bit.ly/ 5건 차단 ({j['dropped_spam']})")
        check(j["saved_items"] == 4, f"정상 4건 보존 ({j['saved_items']})")
        saved = cache.store[f"muse_briefing:{TODAY}:kr_pre"]["items"]
        check([x["tickers"] for x in saved[:2]] == [["005930.KS"], ["247540.KQ"]], "6자리 티커 → 스냅샷의 .KS/.KQ")
        check(saved[3]["source_url"] == "", "http/https 아닌 source_url 은 비움")
        check(MB._is_spam({"title": "VIP 방 아님", "summary": "프로필 링크 확인"}), "요약의 '프로필 링크' 도 스팸")
        check(not MB._is_spam({"title": "삼성전자 실적 발표", "source_url": "https://news.example.com"}), "일반 기사는 통과")

        # 3) upsert
        first_at = cache.store["muse_briefing:latest"]["received_at"]
        g2 = dict(GOOD, summary_lines=["갱신된 요약"], items=GOOD["items"][:1])
        r = c.post(URL, json=g2, headers=H)
        check(r.status_code == 200 and r.get_json()["saved_items"] == 1, "같은 날짜 + 슬롯 다시 받기 → 200")
        body = cache.store[f"muse_briefing:{TODAY}:kr_pre"]
        check(body["summary_lines"] == ["갱신된 요약"] and len(body["items"]) == 1, "같은 날짜 + 슬롯은 덮어쓰기 (upsert)")
        day = cache.store[f"muse_briefing:day:{TODAY}"]["slots"]
        check(list(day) == ["kr_pre"], "day 인덱스에 슬롯 1개만")
        check(cache.store["muse_briefing:latest"]["received_at"] >= first_at, "latest 갱신")
        c.post(URL, json=GOOD, headers=H)                       # 원래 본문으로 되돌림
        c.post(URL, json=dict(GOOD, slot="kr_noon", summary_lines=["점심 요약"], items=[]), headers=H)

        # 4) 조회
        r = c.get(URL)
        j = r.get_json()
        check(r.status_code == 200 and j["available"] and j["slot"] == "kr_noon", "기본 조회 = 마지막 수신 슬롯")
        st = {s["slot"]: s["received"] for s in j["slots_status"]}
        check(len(j["slots_status"]) == 6 and st["kr_pre"] and st["kr_noon"] and not st["us_close"], "slots_status 6칸 · 수신 여부")
        j = c.get(f"{URL}?date={TODAY}&slot=kr_pre").get_json()
        it = {x["title"]: x for x in j["items"]}
        check(all("stage" in x and "enriched_tickers" in x for x in j["items"]), "항목마다 stage · enriched_tickers")
        check(it["삼성전자 HBM4 공급 기대"]["stage"] == "s2", "news → s2 뉴스 확산")
        e = it["삼성전자 HBM4 공급 기대"]["enriched_tickers"][0]
        check(e["name"] == "삼성전자" and e["vol_ratio"] == 2.0 and e["above_ma20"] is True and "수급 동반" in e["tags"],
              "스냅샷 보강 · 거래량 1.5배↑ '수급 동반'")
        eco = it["에코프로비엠 신규 수주설"]
        check(eco["stage"] == "s2" and eco["matched_theme"]["id"] == "kr_battery", "sns_rumor + 테마 1.5배↑ 종목 → s2 (matched_theme)")
        check("변동성 주의" in eco["enriched_tickers"][0]["tags"], "등락률 -3%↓ '변동성 주의'")
        nv = it["엔비디아 루머 확산"]
        check(nv["stage"] == "s3" and nv["matched_disclosure"] is True, "48시간 안 공시 있는 종목 → s3 (matched_disclosure)")
        sh = it["조선 업황 개선 커뮤니티 화제"]
        check(sh["stage"] == "s1" and sh["enriched_tickers"][0]["name"] is None, "그 외 SNS → s1 · 스냅샷 없는 티커는 티커만")
        check(j["stage_counts"] == {"s1": 1, "s2": 2, "s3": 1}, f"stage_counts ({j['stage_counts']})")
        j = c.get(f"{URL}?date={TODAY}&slot=us_close").get_json()
        check(j["available"] is False and len(j["slots_status"]) == 6, "미수신 슬롯 → available False + slots_status")

        # SNS 피드 · 테마 배지
        j = c.get(f"{URL}?view=sns").get_json()
        check(j["view"] == "sns" and {x["stage"] for x in j["items"]} <= {"s1", "s2"}, "SNS 피드는 s1 · s2 만")
        check(all(j["items"][i]["at"] >= j["items"][i + 1]["at"] for i in range(len(j["items"]) - 1)), "SNS 피드 최신순")
        rows = [{"id": "kr_battery", "name": "2차전지 소재", "buzz_ratio": 2.1, "stocks": []},
                {"id": "kr_ship", "name": "조선", "buzz_ratio": 0.8, "stocks": []},
                {"id": "kr_hbm", "name": "HBM", "buzz_ratio": 1.0, "stocks": []}]
        MB.sns_tags_for_themes(rows)
        b = {x["id"]: x["sns_badge"] for x in rows}
        check(b == {"kr_battery": "SNS 동시 화제", "kr_ship": "SNS 선행 포착", "kr_hbm": None}, f"테마 sns_badge ({b})")
        # 장전 뉴스 자동 호출 게이트 (ENABLE_LEGACY_PREMARKET=1 일 때만)
        from analysis import theme_news as TN
        calls, orig = [], (TN._premarket_step, TN._due, TN._backfill_step)
        TN._premarket_step = lambda now: calls.append(1) or {"premarket": True}
        TN._due = lambda now: None
        TN._backfill_step = lambda now: None
        old_flag = os.environ.pop("ENABLE_LEGACY_PREMARKET", None)
        try:
            TN.tick(force=True)
            check(calls == [], "기본: theme_news.tick 이 장전 뉴스 step 을 부르지 않음")
            os.environ["ENABLE_LEGACY_PREMARKET"] = "1"
            check(TN.tick(force=True) == {"premarket": True} and calls == [1], "ENABLE_LEGACY_PREMARKET=1 이면 예전처럼 호출")
        finally:
            TN._premarket_step, TN._due, TN._backfill_step = orig
            os.environ.pop("ENABLE_LEGACY_PREMARKET", None)
            if old_flag is not None:
                os.environ["ENABLE_LEGACY_PREMARKET"] = old_flag
    finally:
        if prev is None:
            os.environ.pop("MUSE_WEBHOOK_TOKEN", None)
        else:
            os.environ["MUSE_WEBHOOK_TOKEN"] = prev
    print(f"\n{passed} passed, {failed} failed")
    assert failed == 0


if __name__ == "__main__":
    try:
        test_all_checks_passed()
    except AssertionError:
        sys.exit(1)
