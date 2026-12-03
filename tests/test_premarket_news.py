"""장전 뉴스 브리핑(analysis/premarket_news.py) 단위 테스트 (네트워크 없음).

  1) 시간창(전일 15:30 ~ 당일 08:40) 필터링 · 제목 중복 제거
  2) LLM JSON 파싱 · 없는 티커 제거 · AI 실패 시 키워드 폴백
  3) 태그 수(3→2→1) 정렬 · 3관왕 푸시 하루 1번
  4) step(): 08:40 전 · 휴장일 건너뜀, RSS 보충은 tick 1번에 1건, 이미 만든 날은 건너뜀
  5) GET /api/screener/premarket-news 정상 응답 · 요청 중 외부 호출 0

로컬 DB 에 2027-03-03 시험 행(theme_news_daily · disclosure_events · ai_cache)을 만들었다가 지우고,
ai_cache 'premarket_news:latest' 는 원래 값으로 되돌린다.
실행:  python tests/test_premarket_news.py      (저장소 루트에서 · pytest 도 가능)
"""
import json
import os
import socket
import sys
from datetime import date, datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for k in ("BOT_SCHEDULER", "SECTORMAP_SCHEDULER", "SCREENER_SCHEDULER", "TRENDS_SCHEDULER"):
    os.environ.setdefault(k, "0")
os.environ.setdefault("DISCLOSURES_ENABLED", "0")
os.environ.setdefault("THEME_NEWS_ENABLED", "0")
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
from analysis import premarket_news as PM
from analysis import theme_news as TN

KST = PM.KST
DAY = date(2027, 3, 3)                       # 수요일 (직전 거래일 3/2 화)
PREV = date(2027, 3, 2)
k = lambda d, h, m: datetime(d.year, d.month, d.day, h, m, tzinfo=KST)
iso = lambda dt: dt.isoformat(timespec="minutes")
AC = A.AiCache
KEYS = [PM.KEY_DAY.format(DAY), PM.KEY_DAY.format(DAY - timedelta(days=1)), PM.KEY_PUSH.format(DAY), PM.KEY_LATEST,
        PM.KEY_DAY.format(datetime.now(KST).date())]           # 오늘 브리핑이 있으면 API 가 그걸 먼저 주므로 잠시 치움

# ── 1) 시간창 · 중복 제거 (순수) ──────────────────────────────────────────────────────
s, e = PM.window(DAY)
check(s == k(PREV, 15, 30) and e == k(DAY, 8, 40), f"창: 직전 거래일 15:30 ~ 당일 08:40 ({iso(s)} ~ {iso(e)})")
s2, _ = PM.window(date(2027, 3, 8))
check(s2 == k(date(2027, 3, 5), 15, 30), "월요일 창은 직전 금요일 15:30부터 (주말 포함)")
check(PM.in_window(iso(k(PREV, 15, 30)), s, e) and PM.in_window(iso(k(DAY, 8, 40)), s, e)
      and not PM.in_window(iso(k(PREV, 15, 29)), s, e) and not PM.in_window(iso(k(DAY, 8, 41)), s, e),
      "경계: 15:30 · 08:40 포함, 15:29 · 08:41 제외")
check(PM.press_of("LS일렉트릭, 美 변압기 1천억 수주 - 한국경제") == ("LS일렉트릭, 美 변압기 1천억 수주", "한국경제"), "제목 ' - 언론사' 분리")
check(PM.valid_ticker("005930") == "005930.KS" and PM.valid_ticker("010120.KS") == "010120.KS"
      and PM.valid_ticker("999999.KS") is None and PM.valid_ticker("NVDA") is None, "티커 검증: 접미사 보정 · 없는 코드 제거")
check([PM.kr_name(t) for t in PM.match_names("가온전선, 美 전력망 수혜에 고영 동반 강세")] == ["가온전선", "고영"]
      and PM.match_names("최고영업이익 달성") == [], "헤드라인 종목명 매칭 (2글자 이름은 단어 경계만)")

# ── 2) 태깅 · 파싱 (순수) ─────────────────────────────────────────────────────────────
POOL = [
    PM._item("LS일렉트릭, 북미 빅테크와 변압기 최초 공급계약", "https://n/1", iso(k(DAY, 7, 10)), "한국경제", "rss"),
    PM._item("엔비디아 급등에 SK하이닉스 HBM 기대감", "https://n/2", iso(k(DAY, 6, 0)), "연합뉴스", "rss"),
    PM._item("전선 업계 전반 공급망 재편", "https://n/3", iso(k(DAY, 5, 0)), "매일경제", "rss"),
    PM._item("평범한 시황 기사", "https://n/4", iso(k(DAY, 8, 0)), "뉴스1", "rss"),
]
resp = {"items": [
    {"i": 2, "sector_key": "power", "tags": ["업종 파급"], "tickers": ["001440.KS"]},
    {"i": 0, "sector_key": "power", "tags": ["신규", "연속", "업종 파급", "가짜태그"], "tickers": ["010120", "999999.KS", "NOPE"]},
    {"i": 1, "sector_key": "없는섹터", "tags": ["연속", "신규"], "tickers": ["000660.KS"]},
    {"i": 0, "tags": ["신규"]},                                   # 중복 번호 → 무시
    {"i": 99, "tags": ["신규"]},                                  # 범위 밖 → 무시
    "garbage",
]}
got = PM.parse_ai(resp, POOL)
by = {x["title"][:6]: x for x in got or []}
check(got and len(got) == 3, f"파싱: 범위 밖 · 중복 · 잘못된 항목 제외 → 3건 ({len(got or [])})")
x0 = next(x for x in got if x["link"] == "https://n/1")
check(x0["tags"] == ["신규", "연속", "업종 파급"] and x0["tickers"] == ["010120.KS"],
      f"모르는 태그 · 없는 티커(999999 · NOPE) 제거, '010120' → .KS ({x0['tags']} {x0['tickers']})")
x1 = next(x for x in got if x["link"] == "https://n/2")
check(x1["sector_key"] == "semi", f"잘못된 섹터 키 → 종목 섹터로 추정 ({x1['sector_key']})")
check(PM.parse_ai(None, POOL) is None and PM.parse_ai({"items": "x"}, POOL) is None and PM.parse_ai({"items": [{"i": 50}]}, POOL) is None,
      "JSON 형식이 아니거나 유효 항목 0건 → None (폴백 신호)")
check(PM.keyword_tags("LS일렉트릭, 북미 변압기 최초 수주") == ["신규"] and PM.keyword_tags("엔비디아 급등 여파") == ["연속"]
      and PM.keyword_tags("전선 업계 전반 공급망") == ["업종 파급"] and PM.keyword_tags("미국 업체와 첫 계약, 업계 전반 확산") == list(PM.TAGS),
      "키워드 폴백: 수주·최초·계약 → 신규 · 미국·엔비디아·급등 → 연속 · 공급망·업계·전반 → 업종 파급")
check("신규" not in PM.keyword_tags("LS일렉트릭 북미 변압기 최초 수주 계약", [TN.tokens("LS일렉트릭 북미 변압기 최초 수주 계약 체결")]),
      "최근 7일 브리핑에 거의 같은 제목 → 키워드 폴백에서도 '신규' 아님")
rk = PM.rank_items([dict(POOL[3], tags=["신규"]), dict(POOL[1], tags=["연속", "신규"]), dict(POOL[0], tags=list(PM.TAGS)),
                    dict(POOL[2], tags=["업종 파급"]), dict(POOL[3], tags=[], link="z")])
check([len(x["tags"]) for x in rk] == [3, 2, 1, 1, 0] and rk[2]["pub"] > rk[3]["pub"], "정렬: 태그 수 3 → 2 → 1 → 0, 같으면 최신순")
g = PM.group_sectors([PM._public(dict(POOL[3], tags=["신규"], tickers=[], sector_key="bio")),
                      PM._public(dict(POOL[3], tags=["신규"], tickers=[], sector_key="bio", title="b2")),
                      PM._public(dict(POOL[1], tags=["연속", "신규"], tickers=[], sector_key="semi")),
                      PM._public(dict(POOL[0], tags=list(PM.TAGS), tickers=["010120.KS"], sector_key="power"))])
check([x["sector_key"] for x in g] == ["power", "semi", "bio"] and g[0]["triple"] == 1 and g[0]["items"][0]["tickers"][0]["name"],
      f"섹터 정렬: 3관왕 → 2관왕 → 기사 수 ({[x['sector_key'] for x in g]})")

# ── DB 단계 ───────────────────────────────────────────────────────────────────────────
TH = "kr_grid"                                # 실제 한국 테마 (AI 전력·변압기)
Disc = A.DisclosureEvent


def head(t, dt):
    return {"title": t, "link": "https://news.example/" + str(abs(hash(t)) % 10 ** 6), "pub": iso(dt)}


with A.app.app_context():
    from sqlalchemy import text
    A.db.create_all()
    TN.ensure_table()
    saved = {key: AC.query.filter_by(cache_key=key).first() for key in KEYS}
    saved = {key: (r.cache_type, r.payload_json, r.expires_at) if r else None for key, r in saved.items()}
    saved_d = dict(PM.D)
    saved_tn = dict(TN.D)
    saved_state = dict(TN._state)

    def wipe():
        A.db.session.execute(text("DELETE FROM theme_news_daily WHERE theme_id = :t AND stat_date IN (:a, :b)"),
                             {"t": TH, "a": str(PREV), "b": str(DAY)})
        Disc.query.filter(Disc.external_id.like("zzpm-%")).delete(synchronize_session=False)
        AC.query.filter(AC.cache_key.in_(KEYS)).delete(synchronize_session=False)
        A.db.session.commit()

    try:
        wipe()
        TN.upsert(TH, "KR", PREV, 3, [head("변압기 수출 급증, 美 데이터센터 수요 - 머니투데이", k(PREV, 16, 5)),
                                      head("장중 전력株 강세 - 뉴스1", k(PREV, 11, 0))], "google_rss")       # 11:00 → 창 밖
        TN.upsert(TH, "KR", DAY, 3, [head("[단독] 변압기 수출 급증, 美 데이터센터 수요 - 한국경제", k(DAY, 6, 30)),   # 중복 보도
                                     head("HD현대일렉트릭, 북미 첫 초고압 변압기 수주 - 서울경제", k(DAY, 7, 50)),
                                     head("장 시작 후 기사 - 이데일리", k(DAY, 9, 5))], "google_rss")         # 09:05 → 창 밖
        for i, (dt, cat) in enumerate([(k(DAY, 7, 0), "contract"), (k(PREV, 14, 0), "contract"), (k(DAY, 7, 30), "insider_sell")]):
            A.db.session.add(Disc(market="KR", ticker="010120.KS", name="LS ELECTRIC", source="DART", category=cat, sentiment="positive",
                                  title="단일판매·공급계약체결", summary="북미 변압기 1,200억", source_url="https://dart/x",
                                  external_id=f"zzpm-{i}", disclosed_at=dt.astimezone(timezone.utc).replace(tzinfo=None)))
        A.db.session.commit()

        ti = PM.theme_items(s, e, DAY)
        di = PM.disclosure_items(s, e)
        pool = PM.build_pool(ti + di)
        titles = [x["title"] for x in pool]
        check(len(ti) == 3 and len(di) == 1, f"창 필터: 테마 헤드라인 3건 · 공시(수주, 창 안) 1건 — 11:00 · 09:05 · 14:00 · 내부자 매도 제외 ({len(ti)}, {len(di)})")
        check(len(pool) == 3 and sum("변압기 수출 급증" in t for t in titles) == 1 and pool[0]["src"] == "dart",
              f"중복 보도 1건으로 · 수주 공시 먼저 ({titles})")
        check(pool[0]["hint_tickers"] == ["010120.KS"] and pool[1]["press"] in ("서울경제", "한국경제", "머니투데이"), "공시 종목 · 언론사 분리")

        # AI 실패 → 키워드 폴백
        PM.D["ai_json"] = lambda *a, **kw: None
        p = PM.generate(DAY, k(DAY, 8, 41), push=False)
        allx = [x for g_ in p["sectors"] for x in g_["items"]]
        check(p["mode"] == "keyword" and p["items_total"] == 3 and allx and all(isinstance(x["tags"], list) for x in allx),
              f"AI 실패 → 키워드 폴백으로 빈 화면 없음 ({p['mode']}, {p['items_total']}건)")
        kx = next(x for x in allx if "첫 초고압" in x["title"])
        check("신규" in kx["tags"] and any(t["ticker"] == "267260.KS" for t in kx["tickers"]) and kx["sector_key"] == "power",
              f"폴백: '첫 … 수주' → 신규 · 종목명 매칭 HD현대일렉트릭 · 전력 섹터 ({kx['tags']} {kx['tickers']})")
        hit = A.ai_cache.get(PM.KEY_DAY.format(DAY), use_mem=False)
        lat = A.ai_cache.get(PM.KEY_LATEST, use_mem=False)
        check(hit and lat and hit[0]["date"] == str(DAY) and lat[0]["date"] == str(DAY), "ai_cache premarket_news:{날짜} · latest 저장")

        # AI 성공 → 3관왕 푸시 하루 1번
        calls, sent = [], []

        def fake_ai(sysm, user, max_tokens, label, **kw):
            calls.append(user)
            return {"items": [{"i": 0, "sector_key": "power", "tags": list(PM.TAGS), "tickers": ["010120", "999999"]},
                              {"i": 1, "sector_key": "power", "tags": ["신규"], "tickers": []},
                              {"i": 2, "sector_key": "power", "tags": ["연속", "업종 파급"], "tickers": ["267260.KS"]}]}
        PM.D.update(ai_json=fake_ai, last_model=lambda: "fake/model", recipients=lambda: [101, 102],
                    notify_user=lambda uid, kind, title, body, link, tag=None: sent.append((uid, kind, title, link)) or True)
        AC.query.filter(AC.cache_key.in_([PM.KEY_DAY.format(DAY), PM.KEY_PUSH.format(DAY)])).delete(synchronize_session=False)
        A.db.session.commit()
        p = PM.generate(DAY, k(DAY, 8, 41))
        its = p["sectors"][0]["items"]
        check(p["mode"] == "ai" and p["model"] == "fake/model" and len(calls) == 1 and "LLM" not in calls[0] and "[0]" in calls[0],
              "AI 1회 배치 호출 → mode ai")
        check([len(x["tags"]) for x in its] == [3, 2, 1] and [t["ticker"] for t in its[0]["tickers"]] == ["010120.KS"],
              f"기사 태그 수 3 → 2 → 1 정렬 · 없는 티커 제거 ({[len(x['tags']) for x in its]})")
        check(p["triple_count"] == 1 and p["core_count"] == 2 and p.get("pushed") == 2 and len(sent) == 2
              and sent[0][1] == "premarket_news" and "view=premarket" in sent[0][3], f"3관왕 1건 → 2명에게 푸시 ({p.get('pushed')})")
        check(PM.push_once(p, k(DAY, 8, 50)) == 0 and len(sent) == 2, "같은 날 다시 → 푸시 안 함 (premarket_push 플래그)")
        AC.query.filter_by(cache_key=PM.KEY_PUSH.format(DAY)).delete(synchronize_session=False)
        A.db.session.commit()
        check(PM.push_once(p, k(DAY, 15, 40)) == 0 and len(sent) == 2, "정규장 마감 뒤 늦게 만든 브리핑 → 푸시 안 함")
        check(PM.push_once(dict(p, triple_count=0), k(DAY, 8, 50)) == 0, "3관왕 없으면 푸시 안 함")

        # 4) step(): 시각 · 휴장 · 보충 1건씩 · 완료 후 건너뜀
        check(PM.step(k(DAY, 8, 39).astimezone(timezone.utc)) is None, "08:39 → 아무것도 안 함")
        check(PM.step(k(date(2027, 3, 6), 9, 0).astimezone(timezone.utc)) is None, "토요일 → 아무것도 안 함")
        check(PM.step(k(DAY, 9, 0).astimezone(timezone.utc)) is None, "이미 만든 날 → 아무것도 안 함")
        AC.query.filter(AC.cache_key.in_([PM.KEY_DAY.format(DAY), PM.KEY_PUSH.format(DAY)])).delete(synchronize_session=False)
        A.db.session.commit()
        net = []

        class R:
            status_code, url = 200, "https://news.google.com/rss"
            text = ("<rss><channel><item><title>SK하이닉스, 엔비디아향 HBM4 첫 공급 - 전자신문</title><link>https://r/1</link>"
                    f"<pubDate>{k(DAY, 7, 20).astimezone(timezone.utc).strftime('%a, %d %b %Y %H:%M:%S GMT')}</pubDate></item></channel></rss>")
        TN.D["requests"] = type("Q", (), {"get": staticmethod(lambda url, **kw: net.append(url) or R())})
        TN._state["google_backoff_until"] = 0.0
        PM._PM["queries_done"].pop(str(DAY), None)
        PM._PM["extra"].pop(str(DAY), None)
        r1 = PM.step(k(DAY, 8, 45).astimezone(timezone.utc))
        check(r1 and r1.get("supp") and len(net) == 1 and r1.get("n") == 1, f"후보 부족 → RSS 보충 1건만 ({r1})")
        r2 = PM.step(k(DAY, 8, 46).astimezone(timezone.utc))
        r3 = PM.step(k(DAY, 8, 47).astimezone(timezone.utc))
        check(len(net) == 3 and r2.get("supp") and r3.get("supp"), "보충은 tick 1번에 1건씩 (최대 3건)")
        n_ai = len(calls)
        r4 = PM.step(k(DAY, 8, 48).astimezone(timezone.utc))
        hit = A.ai_cache.get(PM.KEY_DAY.format(DAY), use_mem=False)
        check(r4 and r4.get("generated") and len(net) == 3 and len(calls) == n_ai + 1 and hit and hit[0]["pool_size"] == 4,
              f"보충 끝 → 생성(AI 1회, 보충 기사 포함 후보 4건) ({r4})")
        check(PM.step(k(DAY, 8, 49).astimezone(timezone.utc)) is None and len(net) == 3, "생성 후 → 더 이상 호출 없음")

        # 5) API: 외부 호출 0
        c = A.app.test_client()
        tried = []
        orig = socket.socket.connect
        socket.socket.connect = lambda self_, addr: (tried.append(addr), (_ for _ in ()).throw(OSError("no net")))[1]
        try:
            r = c.get("/api/screener/premarket-news")
        finally:
            socket.socket.connect = orig
        j = r.get_json()
        check(r.status_code == 200 and j["available"] and j["date"] == str(DAY) and j["sectors"] and not tried,
              f"GET /api/screener/premarket-news → 최근 브리핑 즉시 반환 · 외부 호출 0 ({r.status_code}, {j.get('date')}, 시도 {len(tried)})")
        check(j["is_today"] is False and j["can_refresh"] in (True, False) and j["window"]["start"].startswith(str(PREV)),
              "오늘이 아니면 is_today False + 날짜 · 시간창 함께")
        r = c.post("/api/screener/premarket-news/refresh")
        check(r.status_code in (302, 401), f"갱신 API 는 로그인 필요 ({r.status_code})")
    finally:
        PM.D.clear(); PM.D.update(saved_d)
        TN.D.clear(); TN.D.update(saved_tn)
        TN._state.update(saved_state)
        PM._PM["queries_done"].pop(str(DAY), None)
        PM._PM["extra"].pop(str(DAY), None)
        wipe()
        for key, v in saved.items():
            if v:
                A.db.session.add(AC(cache_key=key, ticker=None, cache_type=v[0], payload_json=v[1], expires_at=v[2]))
        A.db.session.commit()

print(f"\n{passed} passed, {failed} failed")
print("ALL PASS" if not failed else "SOME FAILED")


def test_all_checks_passed():
    """pytest 용: 위 검사는 import 때 실행된다. 하나라도 실패하면 여기서 실패."""
    assert failed == 0, f"{failed} checks failed (위 ✗ 출력 참고)"


if __name__ == "__main__":
    sys.exit(1 if failed else 0)
