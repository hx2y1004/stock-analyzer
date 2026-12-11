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
def _disc(i, t, cat, title, hours, url=""):
    return SimpleNamespace(id=i, ticker=t, category=cat, source="SEC" if "." not in t else "DART", title=title, summary="",
                           source_url=url, disclosed_at=(NOW - timedelta(hours=hours)).replace(tzinfo=None))


DISC = [
    _disc(501, "NVDA", "contract", "Form 8-K: next-gen chip schedule update", 3, "https://example.com/8k"),
    _disc(502, "NVDA", "insider_sell", "Form 4: director sale", 5),
    _disc(503, "NVDA", "buyback", "old buyback", 72),                  # 48시간 밖 → 후보 아님
    _disc(601, "005930.KS", "insider_buy", "임원 · 주요주주 특정증권 소유상황보고서", 2),
]


class FakeAI:
    """muse_briefing 의 ai_json 자리. mode: match(501) | nomatch | none | raise | badid"""
    def __init__(self):
        self.calls, self.mode, self.last_user = 0, "match", None

    def __call__(self, system_msg, user_msg, max_tokens, label, ticker=None, temperature=0.3, tier="fast", schema=None):
        self.calls += 1
        self.last_user, self.kw = user_msg, {"max_tokens": max_tokens, "label": label, "temperature": temperature, "tier": tier}
        if self.mode == "raise":
            raise TimeoutError("timeout")
        if self.mode == "none":
            return None
        import json
        idxs = [x["idx"] for x in json.loads(user_msg.split("\n", 1)[1])]
        if self.mode == "nomatch":
            return {"matches": [{"idx": i, "match": False, "disclosure_id": None, "reason": "주제 다름"} for i in idxs]}
        did = 999 if self.mode == "badid" else 501
        return {"matches": [{"idx": i, "match": True, "disclosure_id": did, "reason": "같은 일정 지연 사건"} for i in idxs]}


AI = FakeAI()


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
             "theme_news": FakeTN, "ai_json": AI})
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
        md = nv["matched_disclosure"] or {}
        check(nv["stage"] == "s3" and md.get("id") == 501 and md.get("title", "").startswith("Form 8-K")
              and md.get("source_url") == "https://example.com/8k" and md.get("source") == "SEC",
              "LLM match + 유효 disclosure_id → s3 · matched_disclosure 에 공시 제목 · 링크")
        check("verified_disclosure" not in nv, "응답에는 matched_disclosure 만 (verified_disclosure 키 숨김)")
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
        # 공시 문맥 일치 2단계 검증 (sa-v218)
        rumor = {"title": "엔비디아 자사주 매입 종료설", "summary": "커뮤니티 루머", "source_tier": "sns_rumor",
                 "platform": "Instagram", "market": "US", "tickers": ["NVDA"]}
        base = dict(GOOD, slot="us_close", market="US", summary_lines=["미국 마감"], items=[rumor])
        print("  AI 호출 수(본 흐름):", AI.calls)
        check(AI.kw == {"max_tokens": 500, "label": "muse_disc_verify", "temperature": 0.0, "tier": "fast"},
              f"ai_json 인자 max_tokens 500 · temperature 0.0 · tier fast ({AI.kw})")
        check('"id": 503' not in AI.last_user and '"id": 501' in AI.last_user and '"id": 601' not in AI.last_user,
              "LLM 후보 = 그 티커의 최근 48시간 공시만")

        def stage_of(slot="us_close"):
            j = c.get(f"{URL}?date={TODAY}&slot={slot}").get_json()
            return j["items"][0]
        AI.mode, n0 = "nomatch", AI.calls
        r = c.post(URL, json=base, headers=H)
        x = stage_of()
        check(r.status_code == 200 and AI.calls == n0 + 1, "공시 겹치는 루머 1건 → LLM 배치 1회")
        check(x["stage"] == "s1" and x["matched_disclosure"] is None, "공시 있어도 LLM match false → s1 SNS 선행 유지")
        feed = c.get(f"{URL}?view=sns").get_json()["items"]
        check(any(f["title"] == rumor["title"] and f["stage"] == "s1" for f in feed), "match false 루머는 SNS 피드에 노출")

        for mode, why in (("none", "LLM None"), ("raise", "LLM 예외 · 타임아웃"), ("badid", "후보에 없는 disclosure_id")):
            AI.mode = mode
            r = c.post(URL, json=base, headers=H)
            x = stage_of()
            check(r.status_code == 200 and r.get_json()["ok"] and x["stage"] == "s1", f"{why} → 저장 성공 · s1 폴백")

        AI.mode, n0 = "match", AI.calls
        r = c.post(URL, json=dict(base, items=[dict(rumor, tickers=["AAPL"]), dict(rumor, title="티커 없음", tickers=[]),
                                               dict(rumor, title="뉴스", source_tier="news")]), headers=H)
        check(r.status_code == 200 and AI.calls == n0, "공시와 티커가 안 겹치면(또는 루머 아님) LLM 호출 0")

        r = c.post(URL, json=dict(base, items=[dict(rumor, verified_disclosure={"title": "가짜", "id": 1})]), headers=H)
        AI.mode = "nomatch"
        r = c.post(URL, json=dict(base, items=[dict(rumor, verified_disclosure={"title": "가짜", "id": 1})]), headers=H)
        check(stage_of()["stage"] == "s1", "payload 의 verified_disclosure 는 무시 (서버 판정만)")

        cache.store[f"muse_briefing:{TODAY}:kr_eve"] = dict(base, slot="kr_eve", received_at=MB._iso(NOW), items=[dict(rumor)])
        n0 = AI.calls
        x = stage_of("kr_eve")
        check(x["stage"] == "s1" and AI.calls == n0, "판정 없는 예전 캐시 루머 → 조회 때 외부 호출 없이 s1")
        saved_ai, MB.D["ai_json"] = MB.D["ai_json"], None
        r = c.post(URL, json=base, headers=H)
        check(r.status_code == 200 and stage_of()["stage"] == "s1", "ai_json 미주입 → LLM 없이 저장 · s1")
        MB.D["ai_json"] = saved_ai
        AI.mode = "match"

        # 미국 슬롯 시각 · 서머타임(EDT/EST) 자동 전환
        KR_T = {"kr_pre": "08:20", "kr_noon": "12:00", "kr_close": "15:45", "kr_eve": "20:00"}
        for d, pre, close, tag in (("2026-12-11", "22:50", "06:30", "동절기 EST"), ("2026-07-15", "21:50", "05:30", "서머타임 EDT")):
            st = {x["slot"]: x["time"] for x in MB.slots_status(d)}
            gb = MB.get_briefing(d, "us_pre")
            sl = {x["slot"]: x["time"] for x in gb["slots"]}
            check(st["us_pre"] == pre and st["us_close"] == close, f"{tag} slots_status us_pre {pre} · us_close {close} ({st})")
            check(sl["us_pre"] == pre and sl["us_close"] == close, f"{tag} slots us_pre {pre} · us_close {close}")
            check(all(st[k] == v and sl[k] == v for k, v in KR_T.items()), f"{tag} 한국 슬롯 4개 고정 시각")
            check(MB.slot_time("us_pre", d) == pre and MB.slot_time("us_close", d) == close, f"{tag} slot_time")
        from datetime import date as _date
        check(MB.slot_time("us_pre", _date(2026, 7, 15)) == "21:50", "slot_time 은 date 객체도 받음")
        # 서머타임 전환 경계: 2026-03-08(일) EDT 시작 · 2026-11-01(일) EST 복귀 — us_close 는 전날 미국 날짜 기준
        check(MB.slot_time("us_pre", "2026-03-09") == "21:50" and MB.slot_time("us_close", "2026-03-09") == "05:30",
              "3/9 KST: 3/9 장전 EDT 21:50 · 3/8 마감 EDT 05:30")
        check(MB.slot_time("us_pre", "2026-11-02") == "22:50" and MB.slot_time("us_close", "2026-11-02") == "06:30",
              "11/2 KST: EST 복귀 22:50 · 06:30")
        check(MB.SLOT_META["us_pre"]["time"] == "22:50" and MB.SLOT_META["us_close"]["time"] == "06:30", "기본값 22:50 · 06:30")
        check(MB.slot_time("us_pre", "bad-date") == "22:50", "날짜 파싱 실패 → 기본값 폴백")
        MB.D["ai_cache"].store[MB._key("2026-07-15", "us_pre")] = dict(GOOD, date="2026-07-15", slot="us_pre", market="US",
                                                                          items=[], received_at="2026-07-15T21:52:00+09:00")
        gb = MB.get_briefing("2026-07-15", "us_pre")
        check(gb.get("available") and gb.get("slot_time") == "21:50", f"get_briefing slot_time EDT 21:50 ({gb.get('slot_time')})")
        import zoneinfo as _zi
        _orig_zi = _zi.ZoneInfo
        def _boom(*a, **k):
            raise _zi.ZoneInfoNotFoundError("no tz")
        _zi.ZoneInfo = _boom
        try:
            check(MB.slot_time("us_pre", "2026-07-15") == "22:50" and MB.slot_time("us_close", "2026-07-15") == "06:30",
                  "ZoneInfo 실패 → 기본값 폴백")
        finally:
            _zi.ZoneInfo = _orig_zi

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
