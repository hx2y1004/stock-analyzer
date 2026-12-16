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
    """muse_briefing 의 ai_json 자리. mode: match(501) | nomatch | none | raise | badid, fn 이 있으면 fn(payload) 응답."""
    def __init__(self):
        self.calls, self.mode, self.last_user, self.fn, self.last_payload = 0, "match", None, None, None

    def __call__(self, system_msg, user_msg, max_tokens, label, ticker=None, temperature=0.3, tier="fast", schema=None):
        self.calls += 1
        self.last_user, self.kw = user_msg, {"max_tokens": max_tokens, "label": label, "temperature": temperature, "tier": tier}
        import json
        self.last_payload = json.loads(user_msg.split("\n", 1)[1])
        if self.mode == "raise":
            raise TimeoutError("timeout")
        if self.mode == "none":
            return None
        if self.fn:
            return self.fn(self.last_payload)
        idxs = [x["idx"] for x in self.last_payload.get("disclosure_candidates", [])]
        if self.mode == "nomatch":
            return {"disclosure_matches": [{"idx": i, "match": False, "disclosure_id": None, "reason": "주제 다름"} for i in idxs]}
        did = 999 if self.mode == "badid" else 501
        return {"disclosure_matches": [{"idx": i, "match": True, "disclosure_id": did, "reason": "같은 일정 지연 사건"} for i in idxs]}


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
             "theme_news": FakeTN, "ai_json": AI,
             "market_snapshot": None,                     # 실제 앱의 시세 콜백(네트워크) 차단 — v229 테스트가 가짜로 넣음
             "us_futures_snapshot": None})               # sa-v251 선물 조회(네트워크) 차단 — v251 테스트가 가짜로 넣음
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
        check(AI.kw == {"max_tokens": 1200, "label": "muse_official_verify", "temperature": 0.0, "tier": "fast"},
              f"ai_json 인자 max_tokens 1200 · label muse_official_verify · temperature 0.0 · tier fast ({AI.kw})")
        _dc = {x["item"]["title"]: sorted(d["id"] for d in x["disclosures"]) for x in AI.last_payload["disclosure_candidates"]}
        check(_dc == {"삼성전자 HBM4 공급 기대": [601], "엔비디아 루머 확산": [501, 502]} and '"id": 503' not in AI.last_user,
              f"LLM 공시 후보 = 그 티커의 최근 48시간 공시만 · news 도 대조 ({_dc})")
        _nc = [x["title"] for x in AI.last_payload["news_candidates"]]
        check(_nc == ["삼성전자 HBM4 공급 기대"], f"공식 행위 후보 = news 만 (sns_rumor 제외) ({_nc})")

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
        r = c.post(URL, json=dict(base, items=[dict(rumor, tickers=["AAPL"]), dict(rumor, title="티커 없음", tickers=[])]), headers=H)
        check(r.status_code == 200 and AI.calls == n0, "공시와 티커가 안 겹치는 루머 · 티커 없는 루머만 있으면 LLM 호출 0")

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


# ── sa-v228 공식 확인(s3) 3층 하이브리드 검증 ─────────────────────────────────────
def test_official_verify_layers():
    bad = []

    def ok(cond, msg):
        print(("✓ " if cond else "✗ ") + msg)
        if not cond:
            bad.append(msg)

    DT, SLOT = "2026-12-01", "us_pre"

    def it(title, url="", tier="news", tickers=None, summary="", pub=None, **kw):
        return dict({"title": title, "summary": summary, "source_tier": tier, "source_url": url, "tickers": tickers or [],
                     "market": "US", "published_at": pub}, **kw)

    def run(items, fn=None, mode="match"):
        AI.fn, AI.mode, AI.last_payload = fn, mode, None
        n0 = AI.calls
        res, err = MB.ingest({"date": DT, "slot": SLOT, "market": "US", "summary_lines": ["x"], "items": items})
        assert err is None, err
        j = MB.get_briefing(DT, SLOT)
        return {x["title"]: x for x in j["items"]}, AI.calls - n0

    def meta(x):
        return x.get("official_meta") or {}

    def news_titles():
        return [x["title"] for x in (AI.last_payload or {}).get("news_candidates", [])]

    def idx_of(title, key="news_candidates"):
        for x in (AI.last_payload or {}).get(key, []):
            if (x.get("title") or (x.get("item") or {}).get("title")) == title:
                return x["idx"]
        return None

    try:
        # 1) Layer 1 허용 경로 → LLM 0회 · s3 · direct
        L1 = [it("A1 EDGAR", "https://www.sec.gov/Archives/edgar/data/1045810/000104581024000029/nvda-20240128.htm"),
              it("A2 DART", "https://dart.fss.or.kr/dsaf001/main.do?rcpNo=20261211000123"),
              it("A3 KIND", "https://kind.krx.co.kr/common/disclsviewer.do?method=search&acptno=20261211000123")]
        got, calls = run(L1)
        ok(calls == 0, f"[1] Layer 1 만 있는 배치 → LLM 호출 0 ({calls})")
        ok(all(got[t]["stage"] == "s3" and meta(got[t]).get("origin") == "direct" for t in got), "[1] Layer 1 → s3 · origin direct")
        ok([meta(got[t])["label"] for t in ("A1 EDGAR", "A2 DART", "A3 KIND")] == ["SEC EDGAR", "DART", "KRX KIND"], "[1] 라벨 SEC EDGAR · DART · KRX KIND")
        ok(MB._official_source(L1[0]["source_url"])["rule"] == "sec_edgar", "[1] EDGAR 규칙 id")
        ok(MB._official_source("https://www.federalreserve.gov/newsevents/pressreleases/monetary20261210a.htm")["label"] == "Fed"
           and MB._official_source("https://home.treasury.gov/news/press-releases/sb0001")["rule"] == "treasury", "[1] Fed · 재무부 보도자료")
        # 2) 비허용 경로
        for u in ("https://www.federalreserve.gov/newsevents/speech/powell20261201a.htm",
                  "https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK=0001045810",
                  "https://www.sec.gov/newsroom/speeches-statements/gensler-2026",
                  "https://dart.fss.or.kr/dsaf001/main.do", "https://dart.fss.or.kr/dsaf001/main.do?rcpNo=",
                  "https://www.bea.gov/news/blog/2026-12-01", "https://www.sec.gov/about"):
            ok(MB._official_source(u) is None, f"[2] 비허용 · 차단 경로 미통과 {u[:60]}")
        ok(MB._official_source("https://www.bea.gov/news/2026/gdp-third-estimate")["rule"] == "bea", "[2] BEA 일반 보도는 통과 (blog 만 차단)")
        # 3) 비활성 규칙
        for u in ("https://www.bok.or.kr/portal/bbs/B0000169/view.do?nttId=1", "https://www.krx.co.kr/main/main.jsp",
                  "https://www.nyse.com/notices", "https://www.fsc.go.kr/no010101/1"):
            ok(MB._official_source(u) is None, f"[3] 비활성 규칙 미적용 {u[:40]}")
        # 4) 주소 조작
        for u in ("https://sec.gov.evil.com/Archives/edgar/data/1/x.htm", "https://notsec.gov/Archives/edgar/data/1/x.htm",
                  "https://sec.gov@evil.com/Archives/edgar/data/1/x.htm", "https://evil.com\\@sec.gov/Archives/edgar/data/1/x.htm",
                  "https://user:pw@www.sec.gov/Archives/edgar/data/1/x.htm", "ftp://www.sec.gov/Archives/edgar/data/1/x.htm",
                  "javascript:alert(1)//www.sec.gov/Archives/edgar/data/1", "https://www.sec.gov/Archives/edgar/data/../../cgi-bin/x",
                  "https://www.sec.gov/Archives/edgar/data/%2E%2E/x", "https://www.sec.gov:99999/Archives/edgar/data/1/x.htm", "", None):
            ok(MB._official_source(u) is None, f"[4] 주소 조작 차단 {str(u)[:50]}")
        # 5) 정상 변형
        for u in ("https://www.sec.gov./Archives/edgar/data/1/x.htm", "https://WWW.SEC.GOV:443/Archives/edgar/data/1/x.htm",
                  "  http://sec.gov/archives/EDGAR/data/1/x.htm  "):
            m = MB._official_source(u)
            ok(m and m["rule"] == "sec_edgar" and m["domain"] in ("www.sec.gov", "sec.gov"), f"[5] 정상 변형 허용 {u.strip()[:45]}")
        # 6) LLM 장애에도 Layer 1 유지
        for mode, fn, why in (("raise", None, "타임아웃"), ("match", lambda p: '{"official_events": [{"idx": 1', "잘린 JSON(문자열)"),
                              ("none", None, "None")):
            got, calls = run([L1[0], it("뉴스 B1 Acme 10-Q 제출")], fn=fn, mode=mode)
            ok(calls == 1 and got["A1 EDGAR"]["stage"] == "s3" and meta(got["A1 EDGAR"]).get("origin") == "direct"
               and got["뉴스 B1 Acme 10-Q 제출"]["stage"] == "s2", f"[6] LLM {why} → Layer 1 s3 유지 · 뉴스 s2")
        # 7) Layer 2 news ↔ 공시 DB
        t7 = "엔비디아 8-K 제출, 차세대 칩 일정 조정"
        got, calls = run([it(t7, tickers=["NVDA"])], fn=lambda p: {"disclosure_matches": [
            {"idx": p["disclosure_candidates"][0]["idx"], "match": True, "disclosure_id": 501, "reason": "같은 8-K 일정 공시"}]})
        x = got[t7]
        ok(calls == 1 and x["stage"] == "s3" and (x["matched_disclosure"] or {}).get("id") == 501, "[7] news + 공시 일치 → s3 · matched_disclosure")
        ok(meta(x) == {"origin": "db_disclosure", "event_type": "contract", "label": "SEC", "reason": "같은 8-K 일정 공시"}, f"[7] official_meta db_disclosure ({meta(x)})")
        # 8) Layer 2 상한 8 · Layer 3 상한 10
        got, calls = run([it(f"루머 {i}", tier="sns_rumor", tickers=["NVDA"]) for i in range(11)], mode="nomatch")
        ok(calls == 1 and len(AI.last_payload["disclosure_candidates"]) == 8 and len(got) == 11, "[8] 공시 대조 후보 11개 → 8개만 전송 · 저장은 11건")
        many = [it(f"뉴스 {i:02d}", pub=f"2026-12-01T0{i % 10}:{i:02d}:00+09:00") for i in range(12)]
        got, calls = run(many, fn=lambda p: {})
        nt = news_titles()
        ok(len(nt) == 10 and "뉴스 00" not in nt and "뉴스 10" not in nt and "뉴스 09" in nt, f"[8] 공식 행위 후보 12개 → 최신 10개 ({nt[:3]}…)")
        # 9) Layer 3 공식 행위
        t9 = "Acme files 10-Q with record revenue"
        got, _ = run([it(t9)], fn=lambda p: {"official_events": [
            {"idx": idx_of(t9), "is_official": True, "actor": "company", "event_type": "filing", "reason": "회사가 분기보고서 제출"}]})
        ok(got[t9]["stage"] == "s3" and meta(got[t9]) == {"origin": "reported", "event_type": "filing", "label": "발행·공시", "reason": "회사가 분기보고서 제출"},
           f"[9] news 1차 공식 행위 → s3 · reported ({meta(got[t9])})")
        # 10) sns_rumor 는 Layer 3 승격 금지
        t10 = "커뮤니티: 엔비디아 자사주 소각 공식 발표"
        got, _ = run([it(t10, tier="sns_rumor"), it("일반 뉴스 C1")], fn=lambda p: {"official_events": [
            {"idx": 0, "is_official": True, "actor": "company", "event_type": "filing", "reason": "회사 공시"}]})
        ok(t10 not in news_titles() and got[t10]["stage"] == "s1" and got[t10]["official_meta"] is None, "[10] sns_rumor 후보 제외 · 임의 idx 끼워 넣어도 s1")
        # 11) actor · 주체-행위 불일치 기권
        cases = [("D1", {"event_type": "filing"}), ("D2", {"actor": "analyst", "event_type": "earnings"}),
                 ("D3", {"actor": "other", "event_type": "filing"}), ("D4", {"actor": "company", "event_type": "policy"}),
                 ("D5", {"actor": "central_bank", "event_type": "earnings"}), ("D6", {"actor": "company", "event_type": "other"})]
        got, _ = run([it(t) for t, _ in cases], fn=lambda p: {"official_events": [
            dict({"idx": idx_of(t), "is_official": True, "reason": "공식 발표"}, **kv) for t, kv in cases]})
        ok(all(got[t]["stage"] == "s2" and got[t]["official_meta"] is None for t, _ in cases), "[11] actor 누락 · analyst · other · 불일치 → 기권")
        # 12) 1단계 사전 키워드
        pre = ["삼성 M&A 추진설", "소식통 \"애플 인수\"", "Apple reportedly in deal", "Deal rumored by traders", "Sources say merger near"]
        keep = "금리 인상 우려 속 Acme 실적 발표"
        got, _ = run([it(t) for t in pre] + [it(keep), it("NVDA 추진설 기사", tickers=["NVDA"])], fn=lambda p: {})
        nt = news_titles()
        ok(not set(pre) & set(nt) and keep in nt, f"[12] 추진설 · 소식통 · reportedly · rumored · sources say 제외, '우려' 기사 유지 ({nt})")
        ok("NVDA 추진설 기사" not in nt and idx_of("NVDA 추진설 기사", "disclosure_candidates") is not None, "[12] 사전 차단 news 도 공시 대조 후보로는 유지")
        ok(MB._kw_hit("Psychoanalyst view", ("analyst",)) is False and MB._kw_hit("Two  ANALYSTS said", ("analyst",)) is True
           and MB._kw_hit("rumors swirl", ("rumor",)) is True, "[12] 영어 단어 시작 경계 접두 일치")
        # 13) 2단계 사후 reason 키워드
        rs = {"E1": "회사 실적 전망 발표", "E2": "자사주 소각 검토 공시", "E3": "규제 우려 속 공시", "E4": "목표주가 상향 보고서", "E5": "company plans to file"}
        got, _ = run([it(t) for t in rs], fn=lambda p: {"official_events": [
            {"idx": idx_of(t), "is_official": True, "actor": "company", "event_type": "filing", "reason": r} for t, r in rs.items()]})
        ok(all(got[t]["stage"] == "s2" for t in rs), "[13] reason 에 전망 · 검토 · 우려 · 목표주가 · plans to → 기권")
        # 14) Layer 2 > Layer 3
        f1, f2 = "엔비디아 8-K 공시 보도 F1", "엔비디아 실적 발표 F2"
        def fn14(p):
            return {"disclosure_matches": [{"idx": idx_of(f1, "disclosure_candidates"), "match": True, "disclosure_id": 501, "reason": "같은 공시"},
                                           {"idx": idx_of(f2, "disclosure_candidates"), "match": True, "disclosure_id": 999, "reason": "없는 id"}],
                    "official_events": [{"idx": idx_of(t), "is_official": True, "actor": "company", "event_type": "earnings",
                                         "reason": "회사 분기 실적 공식 발표"} for t in (f1, f2)]}
        got, _ = run([it(f1, tickers=["NVDA"]), it(f2, tickers=["NVDA"])], fn=fn14)
        ok(meta(got[f1]).get("origin") == "db_disclosure" and meta(got[f2]).get("origin") == "reported", "[14] 둘 다 → db_disclosure, Layer 2 미매칭 → reported")
        # 15) 부분 스키마 오류
        g1, g2 = "G1 Acme 10-K 제출", "G2 Acme 8-K 제출"
        got, _ = run([it(g1), it(g2)], fn=lambda p: {"disclosure_matches": "oops", "official_events": [
            "bad", {"idx": "abc", "is_official": True}, {"idx": idx_of(g1), "is_official": "true", "actor": "company", "event_type": "filing"},
            {"idx": idx_of(g2), "is_official": True, "actor": "company", "event_type": "filing", "reason": "회사 공시 제출"}]})
        ok(got[g1]["stage"] == "s2" and got[g2]["stage"] == "s3", "[15] 스키마 오류 항목만 버리고 정상 항목 채택")
        # 16) 긍정만 출력 · reason 60자 절단
        h1, h2 = "H1 Acme 실적 공시", "H2 Acme 신제품"
        long_r = "회사가 공식 보도자료로 분기 매출과 영업이익을 확정 발표함 " * 3
        got, _ = run([it(h1), it(h2)], fn=lambda p: {"official_events": [
            {"idx": idx_of(h1), "is_official": True, "actor": "company", "event_type": "earnings", "reason": long_r}]})
        ok(got[h1]["stage"] == "s3" and len(meta(got[h1])["reason"]) == 60 and got[h2]["stage"] == "s2", "[16] 빠진 idx 기권 · reason 60자 절단")
        # 17) 실적 기사 미탐 방지
        t17 = "Acme beat analysts' estimates; 증권가 목표주가 상향"
        got, _ = run([it(t17)], fn=lambda p: {"official_events": [
            {"idx": idx_of(t17), "is_official": True, "actor": "company", "event_type": "earnings", "reason": "회사 분기 실적 공식 발표"}]})
        ok(t17 in news_titles() and got[t17]["stage"] == "s3" and meta(got[t17])["event_type"] == "earnings", "[17] analysts · 목표주가 기사도 후보 유지 · earnings 채택")
        # 18) 확정 일정 '예정'
        k = {"K1": ("exchange", "exchange", "거래소 상장폐지 예정일 공지"), "K2": ("central_bank", "policy", "연준 금리 결정, 시행 예정"),
             "K3": ("company", "earnings", "실적 발표 예정"), "K4": ("index_provider", "exchange", "S&P 지수 편입, effective date scheduled to Monday")}
        got, _ = run([it(t) for t in k], fn=lambda p: {"official_events": [
            {"idx": idx_of(t), "is_official": True, "actor": a, "event_type": e, "reason": r} for t, (a, e, r) in k.items()]})
        ok(got["K1"]["stage"] == "s3" and got["K2"]["stage"] == "s3" and got["K4"]["stage"] == "s3" and got["K3"]["stage"] == "s2",
           "[18] '예정' · scheduled to — exchange · policy 채택, earnings 기권")
        ok(meta(got["K2"])["label"] == "정책 발표" and meta(got["K1"])["label"] == "거래소 조치", "[18] 라벨 정책 발표 · 거래소 조치")
        # 19) payload 위조 키 무시 · 응답에서 내부 키 숨김
        t19 = "위조 시도 기사"
        got, _ = run([it(t19, official_evidence={"kind": "official_url", "label": "가짜"},
                         official_event={"kind": "reported_official", "event_type": "filing", "label": "가짜"},
                         verified_disclosure={"id": 1, "title": "가짜"})], fn=lambda p: {})
        stored = cache.store[f"muse_briefing:{DT}:{SLOT}"]["items"][0]
        ok(got[t19]["stage"] == "s2" and got[t19]["official_meta"] is None, "[19] payload 의 official_evidence · official_event 무시 → s2")
        ok(not {"official_evidence", "official_event", "verified_disclosure"} & set(stored), "[19] 저장본에 위조 키 없음")
        got, _ = run([L1[0], it(t9)], fn=lambda p: {"official_events": [
            {"idx": idx_of(t9), "is_official": True, "actor": "company", "event_type": "filing", "reason": "회사 공시"}]})
        ok(all(not {"official_evidence", "official_event", "verified_disclosure"} & set(x) for x in got.values()), "[19] 응답 항목에 내부 판정 키 없음")
        # 예전 캐시(새 필드 없음) 호환
        cache.store[f"muse_briefing:{DT}:kr_eve"] = {"date": DT, "slot": "kr_eve", "market": "KR", "summary_lines": ["x"],
                                                    "received_at": MB._iso(NOW), "items": [it("옛 뉴스"), it("옛 공식", tier="official")]}
        got = {x["title"]: x for x in MB.get_briefing(DT, "kr_eve")["items"]}
        ok(got["옛 뉴스"]["stage"] == "s2" and got["옛 공식"]["stage"] == "s3" and got["옛 공식"]["official_meta"] is None, "예전 캐시 → 오류 없이 기존 단계")
        got, calls = run([it("공식 tier", tier="official")])
        ok(calls == 0 and meta(got["공식 tier"]) == {"origin": "direct", "event_type": None, "label": "공식 발표", "reason": None},
           "source_tier official → Layer 1 '공식 발표'")
    finally:
        AI.fn, AI.mode = None, "match"
    print(f"\n[3층 검증] {'0 failed' if not bad else bad}")
    assert not bad, bad


def test_quality_v229():
    """sa-v229: 수신 시점 시장 스냅샷 박제 · published_at 신선도 · 재전송 정정 이력."""
    bad = []

    def ok(cond, msg):
        print(("✓ " if cond else "✗ ") + msg)
        if not cond:
            bad.append(msg)

    DT, SLOT = "2026-12-02", "kr_close"
    T0 = datetime(2026, 12, 2, 7, 0, tzinfo=timezone.utc)
    IDX = [{"symbol": "^KS11", "label": "KOSPI", "market": "KR", "kind": "index", "value": 2650.12, "change_pct": -0.41, "trend": {"x": 1}},
           {"symbol": "KRW=X", "label": "USD/KRW", "market": "KR", "kind": "fx", "value": 1387.5, "change_pct": 0.12},
           {"symbol": "^VIX", "label": "VIX", "market": "US", "kind": "vix", "value": 15.3, "change_pct": 3.2},
           {"symbol": "^IXIC", "label": "나스닥", "market": "US", "kind": "index", "value": None, "change_pct": None}]
    snap_calls = [0]

    def snap_ok():
        snap_calls[0] += 1
        return {"indices": IDX, "macro": {"x": 1}}

    def snap_raise():
        snap_calls[0] += 1
        raise RuntimeError("yf down")

    def send(items, now, fn):
        MB.D["market_snapshot"] = fn
        res, err = MB.ingest({"date": DT, "slot": SLOT, "market": "KR", "summary_lines": ["x"], "items": items}, now=now)
        assert err is None, err
        return res

    prev_ai, prev_snap = MB.D.get("ai_json"), MB.D.get("market_snapshot")
    MB.D["ai_json"] = None                                   # 공식 확인 LLM 은 이 테스트와 무관
    try:
        cache.store.pop(f"muse_briefing:{DT}:{SLOT}", None)
        news = lambda t, pub: {"title": t, "source_tier": "news", "published_at": pub}
        items = [news("50시간 전", MB._iso(T0 - timedelta(hours=50))), news("10시간 전", MB._iso(T0 - timedelta(hours=10))),
                 news("미기재", None), news("미래", MB._iso(T0 + timedelta(hours=3))),
                 news("정확히 48시간", MB._iso(T0 - timedelta(hours=48)))]
        # 1) 스냅샷 박제 · 조회 때 재호출 없음
        r1 = send(items, T0, snap_ok)
        ok(snap_calls[0] == 1 and r1["revision"] == 1, "[1] ingest 때 스냅샷 콜백 1회 · revision 1")
        j = MB.get_briefing(DT, SLOT, now=T0 + timedelta(hours=100))
        ms = j["market_snapshot"]
        ok(snap_calls[0] == 1, "[1] get_briefing 은 콜백을 다시 부르지 않음")
        ok(ms["as_of"] == MB._iso(T0) and [x["symbol"] for x in ms["items"]] == ["^KS11", "KRW=X", "^VIX"], "[1] as_of · value None 제외")
        ok(set(ms["items"][0]) == {"symbol", "label", "market", "kind", "value", "change_pct"} and ms["items"][0]["value"] == 2650.12
           and ms["items"][0]["change_pct"] == -0.41, "[1] 6개 키만 · 값 그대로")
        # 3) 신선도 (기준 = 수신 시각, 조회 시각 아님)
        g = {x["title"]: x for x in j["items"]}
        ok(g["50시간 전"]["is_stale"] is True and g["50시간 전"]["stale_hours"] == 50, "[3] 50시간 전 → is_stale · 50")
        ok(g["정확히 48시간"]["is_stale"] is True and g["정확히 48시간"]["stale_hours"] == 48, "[3] 정확히 48시간 → is_stale")
        for t in ("10시간 전", "미기재", "미래"):
            ok(g[t]["is_stale"] is False and g[t]["stale_hours"] is None, f"[3] {t} → is_stale False · None")
        ok(g["10시간 전"]["is_stale"] is False, "[3] 조회가 100시간 뒤여도 수신 시각 기준")
        # 4) 재전송 정정 이력 (+ 2) 스냅샷 예외에도 저장)
        T1, T2 = T0 + timedelta(minutes=20), T0 + timedelta(minutes=45)
        r2 = send(items, T1, snap_raise)
        ok(r2 is not None and r2["revision"] == 2, "[2] 스냅샷 예외에도 ingest 성공 · revision 2")
        j2 = MB.get_briefing(DT, SLOT)
        ok(j2["market_snapshot"] is None, "[2] 스냅샷 예외 → market_snapshot None")
        ok(j2["first_received_at"] == MB._iso(T0) and j2["revision"] == 2 and j2["corrected_at"] == MB._iso(T1)
           and j2["received_at"] == MB._iso(T1), "[4] 2차: first_received_at 유지 · corrected_at = 2차 수신")
        send(items, T2, lambda: {"indices": []})
        j3 = MB.get_briefing(DT, SLOT)
        ok(j3["first_received_at"] == MB._iso(T0) and j3["revision"] == 3 and j3["corrected_at"] == MB._iso(T2), "[4] 3차: revision 3 · corrected_at 갱신")
        ok(j3["market_snapshot"] is None, "[2] 빈 지표 → None")
        MB.D.pop("market_snapshot", None)
        cache.store.pop(f"muse_briefing:{DT}:kr_noon", None)
        res, _ = MB.ingest({"date": DT, "slot": "kr_noon", "market": "KR", "summary_lines": ["x"], "items": []}, now=T0)
        ok(res["revision"] == 1 and MB.get_briefing(DT, "kr_noon")["market_snapshot"] is None, "[2] 콜백 미주입 → None · 다른 슬롯은 revision 1")
        # 5) 예전 캐시(새 필드 없음)
        cache.store[f"muse_briefing:{DT}:kr_eve"] = {"date": DT, "slot": "kr_eve", "market": "KR", "summary_lines": ["x"],
                                                    "received_at": MB._iso(T0), "items": [{"title": "옛 기사", "source_tier": "news",
                                                                                           "published_at": MB._iso(T0 - timedelta(hours=1))}]}
        j5 = MB.get_briefing(DT, "kr_eve")
        x5 = j5["items"][0]
        ok(j5["market_snapshot"] is None and j5["revision"] == 1 and j5["corrected_at"] is None and j5["first_received_at"] == MB._iso(T0)
           and x5["is_stale"] is False and x5["stale_hours"] is None, "[5] 예전 캐시 → 기본값으로 호환")
        # 예전 캐시를 재전송하면 2차로 이어짐
        MB.D["market_snapshot"] = snap_ok
        res, _ = MB.ingest({"date": DT, "slot": "kr_eve", "market": "KR", "summary_lines": ["y"], "items": []}, now=T1)
        j6 = MB.get_briefing(DT, "kr_eve")
        ok(res["revision"] == 2 and j6["first_received_at"] == MB._iso(T0) and j6["corrected_at"] == MB._iso(T1), "[5] 예전 캐시 재전송 → revision 2 · 최초 = 예전 received_at")
        # SNS 피드는 기존처럼 now 기준 (필드만 존재)
        ok(all("is_stale" in x for x in MB.get_sns_feed(now=T0).get("items", [])), "SNS 피드 항목에도 is_stale 필드")
    finally:
        MB.D["ai_json"] = prev_ai
        if prev_snap is None:
            MB.D.pop("market_snapshot", None)
        else:
            MB.D["market_snapshot"] = prev_snap
    print(f"\n[v229 품질] {'0 failed' if not bad else bad}")
    assert not bad, bad


# ── sa-v251 장외 선물 자동 전환 ─────────────────────────────────────────────────
IDX6 = [{"symbol": "^KS11", "label": "KOSPI", "market": "KR", "kind": "index", "value": 2650.12, "change_pct": -0.41},
        {"symbol": "^KQ11", "label": "KOSDAQ", "market": "KR", "kind": "index", "value": 850.5, "change_pct": 0.3},
        {"symbol": "^GSPC", "label": "S&P 500", "market": "US", "kind": "index", "value": 6800.1, "change_pct": 0.5},
        {"symbol": "^IXIC", "label": "나스닥", "market": "US", "kind": "index", "value": 23000.2, "change_pct": 0.9},
        {"symbol": "KRW=X", "label": "USD/KRW", "market": "KR", "kind": "fx", "value": 1387.5, "change_pct": 0.12},
        {"symbol": "^VIX", "label": "VIX", "market": "US", "kind": "vix", "value": 15.3, "change_pct": 3.2}]
FUT = {"^GSPC": {"value": 6810.25, "change_pct": 0.15, "label": "S&P 500", "futures_symbol": "EScv1", "delay_min": 10, "src": "naver_fut"},
       "^IXIC": {"value": 25100.5, "change_pct": -0.2, "label": "나스닥100", "futures_symbol": "NQ=F", "src": "yahoo_fut"}}
US_CLOSED = datetime(2026, 12, 15, 13, 50, tzinfo=timezone.utc)   # 화 08:50 ET (장전)
US_OPEN = datetime(2026, 12, 15, 14, 40, tzinfo=timezone.utc)     # 화 09:40 ET (정규장)


def test_futures_v251():
    bad = []

    def ok(c, m):
        check(c, m)
        if not c:
            bad.append(m)

    keys = ("market_snapshot", "us_futures_snapshot", "is_market_open", "ai_json")
    prev = {k: MB.D.get(k) for k in keys}
    calls = [0]

    def fut_ok():
        calls[0] += 1
        return {k: dict(v) for k, v in FUT.items()}

    def send(slot, now, extra=None):
        p = {"date": "2026-12-15", "slot": slot, "market": "ALL", "summary_lines": ["x"], "items": []}
        p.update(extra or {})
        cache.store.pop(f"muse_briefing:2026-12-15:{slot}", None)
        res, err = MB.ingest(p, now=now)
        assert err is None, err
        return MB.get_briefing("2026-12-15", slot)["market_snapshot"]

    try:
        MB.D.update(market_snapshot=lambda: {"indices": [dict(x) for x in IDX6]}, us_futures_snapshot=fut_ok,
                    is_market_open=A.market_hours.is_market_open, ai_json=None)
        ok(A.market_hours.is_market_open("US", US_CLOSED) is False and A.market_hours.is_market_open("US", US_OPEN) is True,
           "[0] 기준 시각: 13:50Z 장전 · 14:40Z 정규장")
        # 1) 미국 휴장 us_pre · kr_close → 치환
        for slot in ("us_pre", "kr_close"):
            calls[0] = 0
            ms = send(slot, US_CLOSED)
            g = {x["symbol"]: x for x in ms["items"]}
            ok(calls[0] == 1, f"[1] {slot}: 선물 조회 1회")
            ok(g["^IXIC"]["label"] == "나스닥100" and g["^IXIC"]["value"] == 25100.5 and g["^IXIC"]["is_futures"] is True
               and g["^IXIC"]["spot_value"] == 23000.2 and g["^IXIC"]["spot_change_pct"] == 0.9
               and g["^IXIC"]["futures_symbol"] == "NQ=F" and "delay_min" not in g["^IXIC"], f"[1] {slot}: 나스닥 → 나스닥100 선물 · 현물 백업")
            ok(g["^GSPC"]["label"] == "S&P 500" and g["^GSPC"]["delay_min"] == 10 and g["^GSPC"]["futures_symbol"] == "EScv1",
               f"[1] {slot}: S&P 500 선물 · delay_min")
            others = [x for x in ms["items"] if x["symbol"] not in ("^GSPC", "^IXIC")]
            ok(len(others) == 4 and all(set(x) == set(MB.SNAP_KEYS) for x in others), f"[1] {slot}: 나머지 4칸은 6키 현물")
        # 2) 평일 미국 정규장 중 us_pre 재전송 → 선물 미호출
        calls[0] = 0
        ms = send("us_pre", US_OPEN)
        ok(calls[0] == 0 and all(set(x) == set(MB.SNAP_KEYS) for x in ms["items"]), "[2] 정규장 수신 → 선물 미호출 · 현물 유지")
        # 3) us_close → 미호출
        calls[0] = 0
        ms = send("us_close", US_CLOSED)
        ok(calls[0] == 0 and {x["symbol"]: x for x in ms["items"]}["^IXIC"]["label"] == "나스닥", "[3] us_close → 현물 종가 유지")
        # 5) is_market_open 미주입 · 예외 / 선물 조회 예외 → 현물 유지
        MB.D.pop("is_market_open", None)
        calls[0] = 0
        ms = send("kr_pre", US_CLOSED)
        ok(calls[0] == 0 and all(not x.get("is_futures") for x in ms["items"]), "[5] is_market_open 미주입 → 치환 생략")

        def boom(*a, **k):
            raise RuntimeError("x")
        MB.D["is_market_open"] = boom
        ms = send("kr_pre", US_CLOSED)
        ok(calls[0] == 0 and ms and len(ms["items"]) == 6, "[5] is_market_open 예외 → 치환 생략 · 스냅샷 유지")
        MB.D.update(is_market_open=A.market_hours.is_market_open, us_futures_snapshot=boom)
        ms = send("kr_pre", US_CLOSED)
        ok(ms and all(set(x) == set(MB.SNAP_KEYS) for x in ms["items"]), "[5] 선물 조회 예외 → 현물 유지")
        MB.D["us_futures_snapshot"] = lambda: {"^GSPC": FUT["^GSPC"]}
        g = {x["symbol"]: x for x in send("kr_pre", US_CLOSED)["items"]}
        ok(g["^GSPC"].get("is_futures") is True and set(g["^IXIC"]) == set(MB.SNAP_KEYS), "[5] 한쪽만 받으면 받은 칸만 선물")
        # 6) kr_futures
        MB.D["us_futures_snapshot"] = None
        kf = {"kospi200": {"value": 355.2, "change_pct": 0.45}, "kosdaq150": {"value": 1400.1, "change_pct": None}}
        g = {x["symbol"]: x for x in send("kr_pre", US_CLOSED, {"kr_futures": kf})["items"]}
        ok(g["^KS11"]["label"] == "코스피200" and g["^KS11"]["value"] == 355.2 and g["^KS11"]["futures_symbol"] == "KRX_K200F"
           and g["^KS11"]["futures_closed"] is True and g["^KS11"]["spot_value"] == 2650.12, "[6] kr_pre: 코스피200 야간 종가")
        ok(g["^KQ11"]["label"] == "코스닥150" and g["^KQ11"]["change_pct"] is None and g["^KQ11"]["futures_symbol"] == "KRX_KQ150F",
           "[6] 코스닥150 · change_pct None 허용")
        g = {x["symbol"]: x for x in send("kr_eve", US_CLOSED, {"kr_futures": kf})["items"]}
        ok(g["^KS11"].get("is_futures") is True and "futures_closed" not in g["^KS11"], "[6] kr_eve: 야간 진행 중 → futures_closed 없음")
        g = {x["symbol"]: x for x in send("kr_noon", US_CLOSED, {"kr_futures": kf})["items"]}
        ok(not g["^KS11"].get("is_futures"), "[6] kr_noon → 한국 선물 미적용")
        badkf = {"kospi200": {"value": -1}, "kosdaq150": {"value": "nan", "change_pct": 1}}
        ok(MB._parse_kr_futures(badkf) is None and MB._parse_kr_futures("x") is None and MB._parse_kr_futures([1]) is None,
           "[6] 음수 · NaN · 잘못된 타입 무시")
        ok(MB._parse_kr_futures({"kospi200": {"value": True}, "kosdaq150": {"value": 10, "change_pct": "inf"}}) is None,
           "[6] bool 값 · 무한대 등락률 무시")
        ok(MB._parse_kr_futures({"kospi200": {"value": "355.5", "change_pct": "-0.3"}, "kosdaq150": 3})
           == {"kospi200": {"value": 355.5, "change_pct": -0.3}}, "[6] 숫자 문자열 허용 · 틀린 항목만 버림")
        g = {x["symbol"]: x for x in send("us_close", US_CLOSED, {"kr_futures": {"kospi200": {"value": "abc"}}})["items"]}
        ok(set(g["^KS11"]) == set(MB.SNAP_KEYS), "[6] 불량 kr_futures 도 ingest 성공 · 현물 유지")
        # 7) 조회는 선물 함수 0회
        MB.D["us_futures_snapshot"] = fut_ok
        send("us_pre", US_CLOSED)
        calls[0] = 0
        for _ in range(3):
            MB.get_briefing("2026-12-15", "us_pre")
        ok(calls[0] == 0, "[7] get_briefing 은 선물 함수를 부르지 않음")
    finally:
        for k, v in prev.items():
            if v is None:
                MB.D.pop(k, None)
            else:
                MB.D[k] = v
        MB.D["us_futures_snapshot"] = None
    print(f"\n[v251 선물] {'0 failed' if not bad else bad}")
    assert not bad, bad


class _Resp:
    def __init__(self, code=200, body=None, exc=None):
        self.status_code, self._body, self._exc = code, body, exc

    def json(self):
        return self._body


def _naver_fut(price, ratio, typ="RISING", status="OPEN", delay=10):
    return {"closePrice": price, "fluctuationsRatio": ratio, "compareToPreviousPrice": {"name": typ},
            "marketStatus": status, "stockExchangeType": {"delayTime": delay}}


def _yahoo(px, prev):
    return {"chart": {"result": [{"meta": {"regularMarketPrice": px, "chartPreviousClose": prev}}]}}


def _run_fetch(routes):
    """routes: URL 조각 → _Resp | Exception. → (결과, 호출 [(url, headers)])"""
    calls = []

    def fake_get(url, headers=None, timeout=None, **kw):
        calls.append((url, headers or {}, timeout))
        for frag, r in routes.items():
            if frag in url:
                if isinstance(r, Exception):
                    raise r
                return r
        raise AssertionError(f"unexpected {url}")
    orig = A.requests.get
    A.requests.get = fake_get
    for k in ("naver_fut", "yahoo_fut"):
        A._INDICES_SRC_FAIL.pop(k, None)
    try:
        return A._fetch_us_futures_snapshot(), calls
    finally:
        A.requests.get = orig


def test_fetch_us_futures_v251():
    bad = []

    def ok(c, m):
        check(c, m)
        if not c:
            bad.append(m)

    # 네이버 둘 다 성공 → Yahoo 미호출 · delay_min
    got, calls = _run_fetch({"futures/EScv1": _Resp(body=_naver_fut("6,810.25", "0.15")),
                             "futures/NQcv1": _Resp(body=_naver_fut("25,100.50", "0.20", "FALLING", delay="10"))})
    ok(got["^GSPC"] == {"value": 6810.25, "change_pct": 0.15, "label": "S&P 500", "futures_symbol": "EScv1", "src": "naver_fut", "delay_min": 10},
       "[4] 네이버 ES 성공")
    ok(got["^IXIC"]["label"] == "나스닥100" and got["^IXIC"]["change_pct"] == -0.2 and got["^IXIC"]["delay_min"] == 10,
       "[4] 네이버 NQ → 나스닥100 · 하락 부호 보정")
    ok(all("api.stock.naver.com/futures/" in c[0] for c in calls) and len(calls) == 2, "[4] Yahoo 미호출")
    # CLOSE → 쿨다운 · 폴백 없음
    got, calls = _run_fetch({"futures/EScv1": _Resp(body=_naver_fut("6800", "0.1", status="CLOSE")),
                             "futures/NQcv1": _Resp(body=_naver_fut("25000", "0.1"))})
    ok("^GSPC" not in got and "^IXIC" in got and not any("yahoo" in c[0] for c in calls), "[4] CLOSE → 건너뜀 · Yahoo 없음")
    ok(A._src_ok("naver_fut"), "[4] CLOSE 는 쿨다운 없음")
    # 부분 성공: ES 네이버 · NQ 실패 → NQ 만 Yahoo (range=1d · 브라우저 UA)
    got, calls = _run_fetch({"futures/EScv1": _Resp(body=_naver_fut("6810", "0.15")),
                             "futures/NQcv1": _Resp(code=503),
                             "chart/NQ=F": _Resp(body=_yahoo(25000.0, 24900.0))})
    ok(got["^GSPC"]["src"] == "naver_fut" and got["^GSPC"]["delay_min"] == 10, "[4] 부분 성공: ES 네이버 값 유지")
    ok(got["^IXIC"] == {"value": 25000.0, "change_pct": 0.4, "label": "나스닥100", "futures_symbol": "NQ=F", "src": "yahoo_fut"},
       "[5] NQ Yahoo 폴백 · label 나스닥100 · delay_min 없음")
    yc = [c for c in calls if "yahoo" in c[0]]
    ok(len(yc) == 1 and yc[0][0] == "https://query1.finance.yahoo.com/v8/finance/chart/NQ=F?interval=1d&range=1d"
       and yc[0][1].get("User-Agent") == A._IMP_BROWSER_UA, "[5] Yahoo URL range=1d · _IMP_BROWSER_UA")
    ok(not A._src_ok("naver_fut"), "[4] 오류는 naver_fut 쿨다운")
    # 네이버 예외 → 둘 다 Yahoo, ES Yahoo 실패면 그 칸만 비움
    got, calls = _run_fetch({"futures/EScv1": TimeoutError("t"), "futures/NQcv1": _Resp(code=500), "chart/ES=F": _Resp(code=429),
                             "chart/NQ=F": _Resp(body=_yahoo(25000.0, 0))})
    ok("^GSPC" not in got and got["^IXIC"]["change_pct"] is None and got["^IXIC"]["value"] == 25000.0,
       "[4] 끝까지 실패한 칸만 비움 · 전일 종가 0 이면 등락률 None")
    ok(sum("futures/" in c[0] for c in calls) == 2 and sum("yahoo" in c[0] for c in calls) == 2,
       "[4] ES 실패해도 NQ 네이버 시도 · ES Yahoo 실패해도 NQ Yahoo 시도")
    # ES 네이버 실패 · NQ 네이버 성공 → ES 만 Yahoo
    got, calls = _run_fetch({"futures/EScv1": _Resp(code=401), "futures/NQcv1": _Resp(body=_naver_fut("25000", "0.1")),
                             "chart/ES=F": _Resp(body=_yahoo(6800.0, 6780.0))})
    ok(got["^GSPC"]["src"] == "yahoo_fut" and "delay_min" not in got["^GSPC"] and got["^IXIC"]["src"] == "naver_fut"
       and not any("NQ=F" in c[0] for c in calls), "[4] 부분 성공(반대): ES 만 Yahoo")
    # 예산: 첫 요청이 2.7초 걸리면 NQ 네이버 · Yahoo 모두 생략
    clock = [100.0]
    orig_mono = A.time.monotonic

    def slow(url, **kw):
        clock[0] += 2.7
        return _Resp(body=_naver_fut("6810", "0.15"))
    A.time.monotonic = lambda: clock[0]
    try:
        orig_get = A.requests.get
        seen = []

        def g(url, headers=None, timeout=None, **kw):
            seen.append((url, timeout))
            return slow(url)
        A.requests.get = g
        for k in ("naver_fut", "yahoo_fut"):
            A._INDICES_SRC_FAIL.pop(k, None)
        try:
            got = A._fetch_us_futures_snapshot()
        finally:
            A.requests.get = orig_get
        ok(len(seen) == 1 and "^GSPC" in got and "^IXIC" not in got and seen[0][1] == 1.8,
           "[예산] 남은 0.3초 → NQ 네이버 · Yahoo 생략 · 첫 timeout 1.8")
    finally:
        A.time.monotonic = orig_mono
        for k in ("naver_fut", "yahoo_fut"):
            A._INDICES_SRC_FAIL.pop(k, None)
    print(f"\n[v251 선물 조회] {'0 failed' if not bad else bad}")
    assert not bad, bad


if __name__ == "__main__":
    try:
        test_all_checks_passed()
        test_official_verify_layers()
        test_quality_v229()
        test_futures_v251()
        test_fetch_us_futures_v251()
    except AssertionError:
        sys.exit(1)
