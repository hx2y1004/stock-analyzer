"""테마 뉴스 급증 레이더 (analysis/theme_news.py · /api/screener/theme-news) 단위 테스트 (네트워크 없음).

  1) Google RSS XML 파싱 (최근 24시간만 · 태그 · 엔티티) — 수집원은 한국 · 미국 모두 Google News RSS 단독
  2) 제목 정규화 중복 제거 (복붙 보도자료)
  3) 평일 7일 평균 · 분모 하한 3.0 · 수집 중 · 전날 대비 · 재료 성격(재료 급등 / 악재 주의 / 관심 집중)
  4) 429 · 차단 → 1시간 백오프(그동안 tick 도 쉼) · 이전 DB 값 유지 · 키 환경변수 없이 동작
  5) /api/screener/theme-news 시장 필터 · 정렬, AI 프롬프트 1줄(평소 2.5배↑)
  6) tick: 25초 간격 · 1회 1테마
  7) 과거 평일 7일 1회성 백필: after/before 쿼리 · 평일 누락 판별 · 기저장 날짜 스킵 · 건수만 저장 · 429 백오프
로컬 DB 의 theme_news_daily 는 이 테스트가 넣은 행만 지운다 (있던 행은 되돌림).
실행:  python tests/test_theme_news.py      (저장소 루트에서 · pytest 도 가능)
"""
import json
import os
import sys
import time
from datetime import date, datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for k in ("BOT_SCHEDULER", "SECTORMAP_SCHEDULER", "SCREENER_SCHEDULER", "TRENDS_SCHEDULER"):
    os.environ.setdefault(k, "0")
os.environ.setdefault("DISCLOSURES_ENABLED", "0")
os.environ["THEME_NEWS_ENABLED"] = "1"   # tick 검사용 — pytest 한 프로세스에서 앞 테스트가 남긴 "0" 을 단독 실행과 같게 되돌림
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
from analysis import theme_news as T
T._premarket_step = lambda now_dt: None      # 장전 뉴스 단계는 tests/test_premarket_news.py 에서 따로 (시각에 따라 tick 을 가로채지 않게)

NOW = datetime(2026, 12, 2, 6, 0, tzinfo=timezone.utc)        # 15:00 KST (수)
rfc = lambda dt: dt.strftime("%a, %d %b %Y %H:%M:%S GMT")

# ── 1) 파싱 ────────────────────────────────────────────────────────────────────
kst_pub = (NOW - timedelta(hours=2)).astimezone(T.KST).strftime("%a, %d %b %Y %H:%M:%S +0900")
rss_kr = f"""<?xml version="1.0"?><rss><channel>
<item><title>&lt;b&gt;전고체&lt;/b&gt; 배터리 양산 &amp;quot;앞당긴다&amp;quot; - 한국경제</title><link>https://g.example/k1</link><pubDate>{kst_pub}</pubDate></item>
<item><title>어제 기사 - 연합뉴스</title><link>https://g.example/k2</link><pubDate>{rfc(NOW - timedelta(hours=30))}</pubDate></item>
</channel></rss>"""
pk = T.parse_rss(rss_kr, NOW)
check(len(pk) == 1 and pk[0]["title"] == '전고체 배터리 양산 "앞당긴다" - 한국경제' and pk[0]["link"] == "https://g.example/k1"
      and pk[0]["pub"].endswith("+09:00"), f"한국 RSS: +0900 시각 · 24시간 안만 · 태그 · 엔티티 제거 → {pk}")
rss = f"""<?xml version="1.0"?><rss><channel>
<item><title>HBM4 공급 확대 - 전자신문</title><link>https://g.example/a</link><pubDate>{rfc(NOW - timedelta(hours=1))}</pubDate></item>
<item><title>Old story - Reuters</title><link>https://g.example/b</link><pubDate>{rfc(NOW - timedelta(days=2))}</pubDate></item>
<item><title>깨진 날짜</title><link>x</link><pubDate>nope</pubDate></item>
</channel></rss>"""
pr = T.parse_rss(rss, NOW)
check(len(pr) == 1 and pr[0]["title"] == "HBM4 공급 확대 - 전자신문" and pr[0]["link"] == "https://g.example/a", "Google RSS: 24시간 안 · 날짜 깨진 항목 제외")
check(T.parse_rss("<not xml", NOW) == [], "깨진 XML → 빈 목록")
check("when%3A1d" in T.google_url("전고체 배터리", "KR") and "hl=ko&gl=KR&ceid=KR:ko" in T.google_url("x", "KR")
      and "hl=en-US&gl=US&ceid=US:en" in T.google_url("x", "US"), "Google RSS 주소: when:1d · 한국/미국 언어 파라미터")

# ── 2) 중복 제거 ───────────────────────────────────────────────────────────────
dup = [{"title": "[단독] 삼성SDI, 전고체 배터리 2027년 양산 돌입 - 한국경제", "pub": "3"},
       {"title": "삼성SDI, 전고체 배터리 2027년 양산 돌입 - 매일경제", "pub": "2"},
       {"title": "(종합) 삼성SDI 전고체배터리 2027년 양산돌입 - 서울경제", "pub": "1"},
       {"title": "LG에너지솔루션 북미 공장 증설 - 연합뉴스", "pub": "0"}]
dd = T.dedupe(dup)
check(len(dd) == 2 and dd[0]["pub"] == "3" and dd[1]["pub"] == "0", f"복붙 보도자료 3건 → 1건 (언론사 · 머리말 · 띄어쓰기 달라도) → {[x['title'][:18] for x in dd]}")
check(T.norm_title("[속보] HBM4, 엔비디아 공급! - 전자신문") == "hbm4엔비디아공급", "제목 정규화: 머리말 · 특수문자 · 언론사 제거")
en = T.dedupe([{"title": "Nvidia unveils new AI chip for data centers - Reuters"}, {"title": "Nvidia unveils new AI chip for data centers - CNBC"},
               {"title": "Quantum stocks rally on IBM roadmap - Bloomberg"}])
check(len(en) == 2, "영문 기사도 언론사만 다르면 1건")

# ── 3) 지표 ────────────────────────────────────────────────────────────────────
today = date(2026, 12, 2)                                         # 수요일


def mk(counts):
    """{days_ago: count} → rows 오래된 → 최신."""
    return [(str(today - timedelta(days=k)), c, [], "google_rss", datetime(2026, 12, 2)) for k, c in sorted(counts.items(), reverse=True)]


rows = mk({0: 30, 1: 10, 2: 8, 3: 50, 4: 60, 5: 12, 6: 6, 7: 9, 8: 10, 9: 11})   # 11/29(토)=50 · 11/30(일)=60 은 평일 평균에서 빠짐
m = T.compute(rows, today)
wk = [10, 8, 12, 6, 9, 10, 11]                                     # 12/1, 11/30x, 11/29x, 11/28, 11/27, 11/26, 11/25, 11/24, 11/23x
check(m["weekday_7d_avg"] == round(sum(wk) / 7, 2) and m["history_days"] == 7, f"평일 7일 평균(주말 제외 · 오늘 제외) = {m['weekday_7d_avg']}")
check(m["buzz_ratio"] == round(30 / (sum(wk) / 7), 2) and m["dod_pct"] == 200.0 and m["collecting"] is False,
      f"buzz_ratio {m['buzz_ratio']} · 전날 대비 {m['dod_pct']}%")
check(len(m["sparkline"]) == 14 and m["sparkline"][-1] == 30 and m["sparkline"][-2] == 10 and m["sparkline"][0] is None, "스파크라인 최근 14일 (없는 날 None)")
low = T.compute(mk({0: 4, 1: 1, 2: 0, 5: 1, 6: 0}), today)
check(low["buzz_ratio"] == round(4 / 3.0, 2), f"평균이 작으면 분모 하한 3.0 → {low['buzz_ratio']}배 (과장 방지)")
col = T.compute(mk({0: 20, 1: 5, 2: 5}), today)
check(col["collecting"] and col["buzz_ratio"] is None and col["history_days"] == 2 and col["dod_pct"] == 300.0, "평일 2일뿐 → 수집 중 · 배수 없음 · 전날 대비만")
check(T.mood(2.5, 2.0) == "재료 급등" and T.mood(2.0, -1.5) == "악재 주의" and T.mood(3.0, 0.3) == "관심 집중"
      and T.mood(1.9, 5.0) is None and T.mood(None, 3) is None and T.mood(2.2, None) == "관심 집중", "재료 성격: 급등 · 악재 · 관심 집중 · 기준 미달 없음")
check(T.compute(mk({1: 9}), today)["stale"] is True, "오늘 줄이 없으면 최근 줄 + stale 표시")

# ── 4) 429 백오프 · 네이버 우선 ──────────────────────────────────────────────────────
class Resp:
    def __init__(self, code, text="", js=None, url="https://news.google.com/rss"):
        self.status_code, self.text, self._js, self.url = code, text, js, url

    def json(self):
        return self._js


class FakeReq:
    def __init__(self, plan):
        self.plan, self.calls = list(plan), []

    def get(self, url, **kw):
        self.calls.append(url)
        return self.plan.pop(0)


theme = next(t for t in T.themes() if t["id"] == "kr_hbm")
saved_req, saved_state = T.D.get("requests"), dict(T._state)
try:
    T._state["google_backoff_until"] = 0
    fr = FakeReq([Resp(429, "Too Many Requests")])
    T.D["requests"] = fr
    check(T.fetch_theme(theme, NOW) is None and T._state["google_backoff_until"] > time.time() + 3500 and "백오프" in T._state["last_error"],
          "Google RSS 429 → None(이전 DB 값 유지) · 1시간 백오프 · 오류 기록")
    check(T.fetch_theme(theme, NOW) is None and len(fr.calls) == 1, "백오프 중에는 Google RSS 를 다시 부르지 않음")
    st = T.status()
    check(st["google_backoff"] is True and st["google_backoff_until"] and st["source"] == "google_rss" and "naver_keys" not in st,
          "/api/debug/ai theme_news 상태: 백오프 · 소스 google_rss")
    with A.app.app_context():
        check(T._due(NOW) is None and T.tick(force=True) is None, "백오프 중에는 tick 이 어떤 테마도 고르지 않음 (수집 전체 쉼)")
    os.environ["NAVER_CLIENT_ID"], os.environ["NAVER_CLIENT_SECRET"] = "id-test", "secret-test"     # 남아 있어도 무시
    T._state["google_backoff_until"] = 0
    fr = FakeReq([Resp(200, rss_kr)])
    T.D["requests"] = fr
    res = T.fetch_theme(theme, NOW)
    check(res and res[2] == "google_rss" and len(fr.calls) == 1 and "news.google.com" in fr.calls[0] and "hl=ko" in fr.calls[0],
          "한국 테마도 Google RSS 1회 (예전 NAVER_* 환경변수가 남아 있어도 네이버 호출 없음)")
    fr = FakeReq([Resp(503, "")])
    T.D["requests"] = fr
    check(T.fetch_theme(theme, NOW) is None and T._state["google_backoff_until"] > time.time() + 3500, "503 도 차단으로 보고 1시간 백오프")
    T._state["google_backoff_until"] = 0
    fr = FakeReq([Resp(500, "")])
    T.D["requests"] = fr
    check(T.fetch_theme(theme, NOW) is None and T._state["google_backoff_until"] == 0, "일반 오류(500)는 백오프 없이 이번만 건너뜀")
    us = next(t for t in T.themes() if t["market"] == "US")
    fr = FakeReq([Resp(200, rss)])
    T.D["requests"] = fr
    res = T.fetch_theme(us, NOW)
    check(res and res[2] == "google_rss" and "hl=en-US" in fr.calls[0], "미국 테마는 Google RSS(영문)")
finally:
    os.environ.pop("NAVER_CLIENT_ID", None)
    os.environ.pop("NAVER_CLIENT_SECRET", None)
    T.D["requests"] = saved_req
    T._state.update(saved_state)
    T._state["google_backoff_until"] = 0

# ── 7a) 백필 순수 함수 ───────────────────────────────────────────────────────────────
from urllib.parse import unquote
u = unquote(T.google_day_url("전고체 배터리", "KR", date(2026, 12, 1)))
check("전고체 배터리 after:2026-11-30 before:2026-12-02" in u and "when:1d" not in u and "hl=ko&gl=KR" in u,
      f"과거 하루 쿼리: after:D-1 before:D+1 (경계 제외 연산자) · when 없음 → {u.split('q=')[1][:60]}")
check("hl=en-US" in T.google_day_url("x", "US", date(2026, 12, 1)), "미국 과거 쿼리도 영문 RSS")
u2 = unquote(T.google_day_url("x", "KR", date(2026, 12, 1) - timedelta(days=1)))
check("after:2026-11-29 before:2026-12-01" in u2, "월말 경계도 날짜 계산으로 처리")
wd = T.weekdays_before(date(2026, 12, 2))                            # 수요일
check([str(d) for d in wd] == ["2026-12-01", "2026-11-30", "2026-11-27", "2026-11-26", "2026-11-25", "2026-11-24", "2026-11-23"],
      f"직전 평일 7일 (오늘 제외 · 주말 건너뜀 · 최신 → 과거) → {[str(d) for d in wd]}")
check(all(d.weekday() < 5 for d in T.weekdays_before(date(2026, 12, 7))) and T.weekdays_before(date(2026, 12, 7))[0] == date(2026, 12, 4),
      "월요일 기준 직전 평일은 금요일부터")
have = {("a", "2026-12-01"), ("b", "2026-12-01"), ("a", "2026-11-30"), ("a", "2026-11-29")}   # 11-29 는 일요일(무관)
ms = T.missing_backfill(["a", "b"], have, date(2026, 12, 2))
check(ms[0] == ("b", date(2026, 11, 30)) and ("a", date(2026, 12, 1)) not in ms and ("b", date(2026, 12, 1)) not in ms
      and len(ms) == 14 - 3 and all(d.weekday() < 5 for _, d in ms),
      f"누락 판별: 기저장 (테마, 날짜) 제외 · 최신 날짜부터 · 평일만 ({len(ms)}건)")
full = {(t, str(d)) for t in ("a", "b") for d in T.weekdays_before(date(2026, 12, 2))}
check(T.missing_backfill(["a", "b"], full, date(2026, 12, 2)) == [], "7일 모두 있으면 누락 0 → 추가 호출 없음")
day = date(2026, 12, 1)
rss_day = f"""<?xml version="1.0"?><rss><channel>
<item><title>전고체 양산 라인 착공 - 한국경제</title><link>https://g.example/d1</link><pubDate>Tue, 01 Dec 2026 01:00:00 GMT</pubDate></item>
<item><title>전고체 양산 라인 착공 - 매일경제</title><link>https://g.example/d2</link><pubDate>Tue, 01 Dec 2026 02:00:00 GMT</pubDate></item>
<item><title>전고체 소재 국산화 속도</title><link>https://g.example/d3</link><pubDate>Mon, 30 Nov 2026 20:00:00 GMT</pubDate></item>
<item><title>한참 전 기사</title><link>https://g.example/d4</link><pubDate>Mon, 23 Nov 2026 02:00:00 GMT</pubDate></item>
</channel></rss>"""

# ── 5) DB · API · 프롬프트 · tick ───────────────────────────────────────────────────
from sqlalchemy import text
TODAY = T.kst_today()
IDS = ["kr_hbm", "kr_ssb", "kr_ship", "us_ai_chip"]
with A.app.app_context():
    T.ensure_table()
    db = A.db
    old = db.session.execute(text("SELECT theme_id, market, stat_date, count_24h, headlines_json, source, updated_at FROM theme_news_daily "
                                  "WHERE theme_id IN ('kr_hbm','kr_ssb','kr_ship','us_ai_chip')")).fetchall()
    saved_req = T.D.get("requests")
    try:
        db.session.execute(text("DELETE FROM theme_news_daily WHERE theme_id IN ('kr_hbm','kr_ssb','kr_ship','us_ai_chip')"))
        db.session.commit()
        plan = {"kr_hbm": (40, [8, 10, 9, 11, 7, 10, 9]), "kr_ssb": (12, [10, 12, 11, 9, 10, 13, 10]),
                "kr_ship": (90, [30, 28, 35, 31, 29, 33, 30]), "us_ai_chip": (25, [5, 4, 6, 5, 5, 4, 6])}
        heads = [{"title": "HBM4 공급 확대", "link": "https://g.example/a", "pub": "2026-12-02T14:00+09:00"}]
        for tid, (cnt, hist) in plan.items():
            mk_ = next(t for t in T.themes() if t["id"] == tid)["market"]
            d, k = TODAY, 0
            while k < len(hist):                                  # 직전 평일 7일
                d -= timedelta(days=1)
                if d.weekday() < 5:
                    T.upsert(tid, mk_, d, hist[k], [], "google_rss")
                    k += 1
            T.upsert(tid, mk_, TODAY, cnt, heads if tid == "kr_hbm" else [], "google_rss")
        T.upsert("kr_hbm", "KR", TODAY, 40, heads, "google_rss")          # 같은 날 다시 → UPSERT (1줄)
        n = db.session.execute(text("SELECT COUNT(*) FROM theme_news_daily WHERE theme_id='kr_hbm' AND stat_date=:d"), {"d": str(TODAY)}).scalar()
        check(n == 1, "(theme_id, stat_date) UPSERT — 같은 날 하루 1줄")
        with A.app.test_client() as c:
            j = c.get("/api/screener/theme-news?market=KR&sort=ratio").get_json()
            ks = [x["id"] for x in j["themes"] if x["id"] in IDS]
            hb = next(x for x in j["themes"] if x["id"] == "kr_hbm")
            check(j["market"] == "KR" and all(x["market"] == "KR" for x in j["themes"]) and len(j["themes"]) == 20, "market=KR → 한국 20개 테마만")
            check(ks[0] == "kr_hbm" and ks.index("kr_ship") < ks.index("kr_ssb"), f"sort=ratio: 평소 대비 큰 순 ({ks})")
            check(hb["buzz_ratio"] == round(40 / (64 / 7), 2) and hb["count_24h"] == 40 and len(hb["sparkline"]) == 14 and hb["headlines"][0]["title"] == "HBM4 공급 확대"
                  and 5 <= len(hb["stocks"]) <= 10 and all("ticker" in s for s in hb["stocks"]) and hb["collecting"] is False,
                  f"응답 필드: 배수 {hb['buzz_ratio']} · 건수 · 스파크라인 · 헤드라인 · 대표주 {len(hb['stocks'])}")
            ex = hb["avg_chg"]
            check(hb["mood_badge"] == T.mood(hb["buzz_ratio"], ex), f"재료 성격 배지 = 대표주 평균 등락률 {ex}% 결합 → {hb['mood_badge']}")
            j2 = c.get("/api/screener/theme-news?market=KR&sort=count").get_json()
            ks2 = [x["id"] for x in j2["themes"] if x["id"] in IDS]
            check(ks2[0] == "kr_ship", f"sort=count: 기사 수 큰 순 ({ks2})")
            j3 = c.get("/api/screener/theme-news?market=US").get_json()
            check(all(x["market"] == "US" for x in j3["themes"]) and len(j3["themes"]) == 11 and j3["themes"][0]["id"] == "us_ai_chip", "market=US → 미국 11개, 기록 있는 테마가 위")
            j4 = c.get("/api/screener/theme-news?market=ALL&sort=sector").get_json()
            keys = [(x["market"], x["sector"]) for x in j4["themes"]]
            check(len(j4["themes"]) == 31 and keys == sorted(keys), "market=ALL · sort=sector → 시장 · 섹터 순으로 묶음")
            j5 = c.get("/api/screener/theme-news?market=XX&sort=zzz").get_json()
            check(j5["market"] == "KR" and j5["sort"] == "ratio", "잘못된 파라미터 → 기본값(KR · ratio)")
        T._CACHE["metrics_ts"] = 0
        pl = T.prompt_line("000660.KS")
        check(pl == f"소속 테마(HBM) 최근 24시간 뉴스 평소 {40 / (64 / 7):.1f}배 급증", f"AI 프롬프트 1줄 (평소 2.5배↑): {pl}")
        check(T.prompt_line("006400.KS") is None and T.prompt_line("ZZZZ") is None, "2.5배 미만 테마 · 테마 없는 종목 → 없음")
        check(A.bot_engine.theme_line("000660.KS") == pl, "AI 봇 검증 프롬프트에도 같은 줄 (bot_engine.theme_line)")

        # tick: 25초 간격 · 1회 1테마
        fr = FakeReq([Resp(200, rss)] * 3)
        T.D["requests"] = fr
        T._state["last_call"] = 0
        r1 = T.tick()
        r2 = T.tick()
        check(r1 and r1["ok"] and r1["theme"] not in IDS and r2 is None and len(fr.calls) == 1, f"tick: 1번에 1테마({r1 and r1['theme']}) · 25초 안 재호출 없음")
        if r1:
            db.session.execute(text("DELETE FROM theme_news_daily WHERE theme_id=:t"), {"t": r1["theme"]})
            db.session.commit()

        # 7b) 백필: 오늘 수집할 테마가 없을 때만 · 1회 1건 · 건수만 · 기저장 스킵 · 429 백오프
        kr = next(t for t in T.themes() if t["id"] == "kr_hbm")
        fr = FakeReq([Resp(200, rss_day)])
        T.D["requests"] = fr
        check(T.fetch_day(kr, day, NOW) == 2 and "after%3A2026-11-30" in fr.calls[0],
              "fetch_day: D 앞뒤 하루 밖 기사 제외 · 복붙 중복 제거 후 건수")
        bt = [t for t in T.themes() if t["id"] in ("kr_hbm", "kr_ssb")]
        saved_themes, saved_due = T._CACHE["themes"], T._due
        bf_old = db.session.execute(text("SELECT theme_id, market, stat_date, count_24h, headlines_json, source, updated_at FROM theme_news_daily "
                                         "WHERE theme_id IN ('kr_hbm','kr_ssb')")).fetchall()
        try:
            T._CACHE["themes"] = bt
            T._due = lambda now_dt: None                              # 오늘 수집은 끝난 상태로 고정
            T._state["backfill_done_for"] = None
            db.session.execute(text("DELETE FROM theme_news_daily WHERE theme_id='kr_ssb' AND stat_date IN (:a, :b)"),
                               {"a": str(T.weekdays_before(TODAY)[0]), "b": str(T.weekdays_before(TODAY)[3])})
            db.session.commit()
            fr = FakeReq([Resp(200, rss_day)] * 5)
            T.D["requests"] = fr
            T._state["last_call"] = 0
            b1 = T.tick()
            b1b = T.tick()
            row = db.session.execute(text("SELECT count_24h, headlines_json, source FROM theme_news_daily WHERE theme_id='kr_ssb' AND stat_date=:d"),
                                     {"d": str(T.weekdays_before(TODAY)[0])}).fetchone()
            check(b1 and b1["backfill"] and b1["theme"] == "kr_ssb" and b1["date"] == str(T.weekdays_before(TODAY)[0]) and b1b is None
                  and len(fr.calls) == 1, f"tick: 누락 (테마, 날짜) 중 최신 1건만 백필 · 25초 안 재호출 없음 → {b1}")
            check(row and row[1] == "[]" and row[2] == T.BACKFILL_SOURCE, f"과거 날짜는 건수만 저장 · headlines_json [] → {row and tuple(row)}")
            T._state["last_call"] = 0
            fr = FakeReq([Resp(429, "Too Many Requests")])
            T.D["requests"] = fr
            b2 = T.tick()
            check(b2 and b2["ok"] is False and T._state["google_backoff_until"] > time.time() + 3500
                  and T._BF_TRIES.get(("kr_ssb", b2["date"]), 0) == 0, "백필 중 429 → 1시간 백오프 (시도 횟수엔 안 셈)")
            T._state["last_call"] = 0
            check(T.tick() is None and len(fr.calls) == 1, "백오프 중엔 백필도 호출 없음")
            T._state["google_backoff_until"] = 0
            fr = FakeReq([Resp(200, rss_day)] * 5)
            T.D["requests"] = fr
            T._state["last_call"] = 0
            b3 = T.tick()
            T._state["last_call"] = 0
            b4 = T.tick()
            check(b3 and b3["ok"] and b3["date"] == str(T.weekdays_before(TODAY)[3]) and b4 is None and len(fr.calls) == 1
                  and T._state["backfill_done_for"] == str(TODAY) and T._state["backfill_left"] == 0,
                  "남은 1건 채운 뒤 → 누락 0 · 추가 호출 0건 (기저장 날짜는 다시 조회 안 함)")
            T._state["last_call"] = 0
            check(T.tick() is None and len(fr.calls) == 1, "완료 표시 후 같은 날은 DB 조회도 생략")
            m = T.compute(T.rows_for(["kr_ssb"], today=TODAY)["kr_ssb"], today=TODAY)
            check(m["history_days"] == 7 and m["collecting"] is False and m["buzz_ratio"] is not None,
                  f"백필 결과로 평일 7일 채움 → '수집 중' 해제 · 배수 {m['buzz_ratio']}")
            st = T.status()
            check(st["backfill_left"] == 0 and st["backfill_calls"] >= 3, "/api/debug/ai theme_news: backfill_left · backfill_calls")
            T._state["backfill_done_for"] = None
            db.session.execute(text("DELETE FROM theme_news_daily WHERE theme_id='kr_ssb' AND stat_date=:a"), {"a": str(T.weekdays_before(TODAY)[1])})
            db.session.commit()
            T._BF_TRIES.clear()
            fr = FakeReq([Resp(500, "")] * 5)
            T.D["requests"] = fr
            for _ in range(5):
                T._state["last_call"] = 0
                T.tick()
            check(len(fr.calls) == T.BACKFILL_MAX_TRY, f"같은 (테마, 날짜) 일반 오류는 {T.BACKFILL_MAX_TRY}번까지만 (무한 재시도 없음)")
        finally:
            T._CACHE["themes"], T._due = saved_themes, saved_due
            T._state["backfill_done_for"] = None
            T._state["google_backoff_until"] = 0
            T._BF_TRIES.clear()
            db.session.rollback()
            db.session.execute(text("DELETE FROM theme_news_daily WHERE theme_id IN ('kr_hbm','kr_ssb')"))
            for r in bf_old:
                db.session.execute(text("INSERT INTO theme_news_daily (theme_id, market, stat_date, count_24h, headlines_json, source, updated_at) "
                                        "VALUES (:a,:b,:c,:d,:e,:f,:g)"), dict(zip("abcdefg", r)))
            db.session.commit()
    finally:
        T.D["requests"] = saved_req
        T._state["last_call"] = 0
        db.session.rollback()
        db.session.execute(text("DELETE FROM theme_news_daily WHERE theme_id IN ('kr_hbm','kr_ssb','kr_ship','us_ai_chip')"))
        for r in old:
            db.session.execute(text("INSERT INTO theme_news_daily (theme_id, market, stat_date, count_24h, headlines_json, source, updated_at) "
                                    "VALUES (:a,:b,:c,:d,:e,:f,:g)"), dict(zip("abcdefg", r)))
        db.session.commit()

print(f"\n{passed} passed, {failed} failed")
print("ALL PASS" if not failed else "SOME FAILED")


def test_all_checks_passed():
    """pytest 용: 위 검사는 import 때 실행된다. 하나라도 실패하면 여기서 실패."""
    assert failed == 0, f"{failed} checks failed (위 ✗ 출력 참고)"


if __name__ == "__main__":
    sys.exit(1 if failed else 0)
