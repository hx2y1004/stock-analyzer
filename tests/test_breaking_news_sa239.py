"""sa-v239 홈 실시간 속보 · 화제 뉴스 바 — 네트워크 없는 단위 테스트.

백엔드는 가짜 requests 를 끼워 넣어 피드 일부/전부 실패 · stale · 신선도 컷 · 필터 · 중복 · rank 보존을 확인하고,
프론트는 main.js 의 순수 함수(hbRelTime · hbFresh)를 node 로 실행해 본다.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from analysis import breaking_news as BN  # noqa: E402

KST = timezone(timedelta(hours=9))
NOW = datetime(2026, 12, 15, 13, 30, tzinfo=KST)


def _dt(minutes_ago):
    return (NOW - timedelta(minutes=minutes_ago)).strftime("%Y%m%d%H%M%S")


def _row(oid, aid, tit, mins, press="테스트경제"):
    return {"oid": oid, "aid": aid, "tit": tit, "ohnm": press, "dt": _dt(mins), "type": 1, "subcontent": "", "thumbUrl": ""}


class _Resp:
    def __init__(self, code, data):
        self.status_code, self._d = code, data

    def json(self):
        return self._d


class _Req:
    def __init__(self, feeds):
        self.feeds, self.calls = feeds, []

    def get(self, url, params=None, headers=None, timeout=None):
        cat = (params or {}).get("category")
        self.calls.append((cat, timeout))
        v = self.feeds.get(cat)
        if isinstance(v, Exception):
            raise v
        if v is None:
            return _Resp(500, None)
        return _Resp(200, v)


class _Log:
    def __init__(self):
        self.msgs = []

    def warning(self, m):
        self.msgs.append(("w", m))

    def info(self, m):
        self.msgs.append(("i", m))


def _setup(feeds, now=NOW.timestamp()):
    BN._reset_for_test()
    clock = {"t": now}
    log = _Log()
    req = _Req(feeds)
    BN.init({"requests": req, "now": lambda: clock["t"], "logger": log})
    return req, clock, log


FLASH = [
    _row("001", "0000000001", "[속보] 코스피 외국인 매도에 5000선 밑으로 후퇴", 5),
    _row("002", "0000000002", "[포토] 거래소 전광판 앞 투자자들 모습입니다", 6),
    _row("003", "0000000003", "짧은 제목", 7),
    _row("004", "0000000004", "[인사] 다우키움그룹 임원 인사 발표 명단", 8),
    _row("005", "0000000005", "환율 1,480원 돌파…외환당국 구두개입 나서", 9),
    _row("006", "0000000006", "삼성전자 시총 1천조원 아래로…외국인 매도 폭탄", 400),   # 6시간 넘음 → 속보 컷
    _row("x07", "0000000007", "oid 가 숫자가 아닌 기사는 링크를 만들지 않는다", 3),
]
MAIN = [
    _row("011", "0000000011", "코스피 외국인 매도에 5000선 밑으로 후퇴했다", 4),          # flash 와 중복(앞 16자)
    _row("012", "0000000012", "&quot;은행 예금보다 쏠쏠&quot;…연말 배당수익률 7% 종목", 30),
]
RANK = [
    _row("021", "0000000021", "[부고] 아무개 씨 별세 소식 전해드립니다", 60),               # rank 1 은 필터로 빠짐
    _row("022", "0000000022", "삼전닉스 개미들에 전문가 조언…비중 줄여야", 300),             # rank 2
    _row("023", "0000000023", "SK하이닉스 자사주 매입 종료 큰손 빠졌다 코스피 약세", 1300),   # rank 3 (21.7시간 → 화제 통과)
    _row("024", "0000000024", "하루 지난 화제 기사는 24시간 컷에 걸려야 한다", 1500),        # rank 4 컷
]


def test_filters_dedupe_rank_and_links():
    _setup({"flashnews": FLASH, "mainnews": MAIN, "ranknews": RANK})
    d = BN.payload()
    assert d["available"] is True and d["stale"] is False
    titles = [x["title"] for x in d["items"]]
    assert not any(t.startswith(("[포토]", "[인사]", "[부고]")) for t in titles)
    assert "짧은 제목" not in titles
    assert not any("oid 가 숫자가" in t for t in titles)
    # 중복: flash 가 남고 main 의 같은 기사는 빠짐
    assert sum("5000선" in t for t in titles) == 1
    assert any(x["id"] == "001-0000000001" for x in d["items"])
    # html.unescape
    assert any(t.startswith('"은행 예금보다 쏠쏠"') for t in titles)
    # 신선도 컷: 속보 6시간 · 화제 24시간
    assert not any("시총 1천조원" in t for t in titles)
    assert not any("하루 지난" in t for t in titles)
    hot = [x for x in d["items"] if x["kind"] == "hot"]
    assert [x["rank"] for x in hot] == [2, 3]                  # 필터 전 원래 순번 보존
    for x in d["items"] + d["ticker_items"]:
        assert re.fullmatch(r"https://n\.news\.naver\.com/mnews/article/\d+/\d+", x["url"])
        assert x["published_at"].endswith("+09:00")
        assert "ts" not in x and "feed" not in x
    # ticker (sa-v242): 통합 점수 상위 최대 6, 속보 · 화제가 같이 섞임
    tk = d["ticker_items"]
    assert len(tk) <= 6 and {x["kind"] for x in tk} == {"breaking", "hot"}
    assert len(d["items"]) <= 10


def test_timeout_and_partial_failure():
    req, _, log = _setup({"flashnews": FLASH, "mainnews": RuntimeError("boom"), "ranknews": None})
    d = BN.payload()
    assert d["available"] is True
    assert set(d["feeds_failed"]) == {"mainnews", "ranknews"}
    assert all(t == (3, 4) for _, t in req.calls)
    assert any(lv == "w" and "일부 피드 실패" in m for lv, m in log.msgs)


def test_all_failed_stale_and_cooldown():
    feeds = {"flashnews": FLASH, "mainnews": MAIN, "ranknews": RANK}
    req, clock, log = _setup(feeds)
    assert BN.payload()["available"] is True
    n0 = len(req.calls)
    # 전부 실패: 캐시 만료 뒤 → stale 캐시 응답 + 60초 쿨다운
    for k in feeds:
        req.feeds[k] = RuntimeError("down")
    clock["t"] += 200
    d = BN.payload()
    assert d["available"] is True and d["stale"] is True
    n1 = len(req.calls)
    assert n1 == n0 + 3
    clock["t"] += 30                                          # 쿨다운 안 → 재시도 없음
    BN.payload()
    assert len(req.calls) == n1
    clock["t"] += 40                                          # 쿨다운 지남 → 재시도
    BN.payload()
    assert len(req.calls) == n1 + 3
    # 받은 지 30분 넘으면 숨김
    clock["t"] = NOW.timestamp() + 31 * 60
    assert BN.payload()["available"] is False


def test_freshness_cut_applied_at_response_time():
    _, clock, _ = _setup({"flashnews": FLASH, "mainnews": MAIN, "ranknews": RANK})
    BN.payload()
    # 캐시는 그대로 두고(갱신 실패 상황) 시계만 7시간 앞으로 → 속보 전부 컷
    BN.D["requests"] = _Req({})                              # 전부 500
    with BN._DATA_LOCK:
        BN._STATE["cache"]["fetched_at"] = NOW.timestamp() + 7 * 3600 - 100
    clock["t"] = NOW.timestamp() + 7 * 3600
    d = BN.payload()
    assert all(x["kind"] == "hot" for x in d["items"])


def test_refresh_lock_nonblocking():
    _setup({"flashnews": FLASH, "mainnews": MAIN, "ranknews": RANK})
    assert BN._REFRESH_LOCK.acquire(blocking=False)
    try:
        assert BN.refresh() is False                         # 다른 갱신 중이면 기다리지 않음
    finally:
        BN._REFRESH_LOCK.release()
    assert BN.refresh() is True
    assert BN._REFRESH_LOCK.acquire(blocking=False)          # 끝나면 반드시 풀려 있음
    BN._REFRESH_LOCK.release()


def test_refresh_releases_lock_on_exception():
    _setup({})
    BN.D["requests"] = None
    orig = BN._fetch_feed
    BN._fetch_feed = lambda c: (_ for _ in ()).throw(ValueError("x"))
    try:
        try:
            BN.refresh()
        except ValueError:
            pass
    finally:
        BN._fetch_feed = orig
    assert BN._REFRESH_LOCK.acquire(blocking=False)
    BN._REFRESH_LOCK.release()


def test_title_and_url_helpers():
    assert BN.clean_title("  a&amp;b \n  c ") == "a&b c"
    assert not BN.title_ok("열한글자제목입니다요")             # 11자
    assert BN.title_ok("열두 글자 제목입니다요")             # 공백 포함 12자
    assert not BN.title_ok("[영상] 오늘 장 마감 시황 정리합니다")
    assert BN.article_url("001", "javascript:1") is None
    assert BN.article_url("<s>", "1") is None
    assert BN.parse_dt("2026121513") is None


def test_route_registered():
    os.environ.setdefault("FLASK_SECRET_KEY", "t")
    for k in ("BOT_SCHEDULER", "SECTORMAP_SCHEDULER", "SCREENER_SCHEDULER", "TRENDS_SCHEDULER"):
        os.environ.setdefault(k, "0")
    os.environ.setdefault("DISCLOSURES_ENABLED", "0")
    import app as A
    _setup({"flashnews": FLASH, "mainnews": MAIN, "ranknews": RANK})
    with A.app.test_client() as c:
        r = c.get("/api/market/breaking-news")
        assert r.status_code == 200
        body = r.get_json()
        assert body["available"] is True and body["ticker_items"]
        assert r.headers.get("Cache-Control") == "no-cache"
    BN._reset_for_test()


def _read(*p):
    with open(os.path.join(ROOT, *p), encoding="utf-8") as f:
        return f.read()


def test_assets_and_markup():
    vers = set()
    for t in ("index", "screener", "ai_bots", "trading", "portfolio"):
        vers.update(re.findall(r"style\.css\?v=(\d+)", _read("templates", f"{t}.html")))
    assert len(vers) == 1 and int(vers.pop()) >= 235
    idx = _read("templates", "index.html")
    assert int(re.search(r"main\.js\?v=(\d+)", idx).group(1)) >= 163
    assert int(re.search(r"CACHE_VERSION = 'sa-v(\d+)'", _read("static", "service-worker.js")).group(1)) >= 239
    # 바는 #marketDashboard 안 #mdCardMain 바로 위
    i_dash, i_bar, i_main = idx.index('id="marketDashboard"'), idx.index('id="hbNews"'), idx.index('id="mdCardMain"')
    assert i_dash < i_bar < i_main
    assert 'role="tablist"' in idx[i_bar:i_main] and idx[i_bar:i_main].count('role="tab"') == 3
    css = _read("static", "css", "style.css")
    block = css[css.index("sa-v239 홈 실시간 속보"):]
    assert "gradient" not in block
    assert "height: 46px" in block and "width: 44px; height: 44px" in block
    # sa-v240: 진행바는 바 전체 폭(칸나눔 없는 한 띠)
    assert re.search(r"\.hb-news-progress \{ position: absolute; left: 0; right: 0; bottom: 0; height: 2px", block)
    assert "var(--bg2)" in block and "var(--radius)" in block
    for q in re.findall(r"@media \(([^)]*width[^)]*)\)", block):
        assert q in ("max-width: 640px", "min-width: 641px", "min-width: 900px"), q   # 900px: sa-v245 2열 목록
    js = _read("static", "js", "main.js")
    seg = js[js.index("홈 실시간 속보 · 화제 뉴스 바 (sa-v239)"):]
    assert "innerHTML" not in seg                            # 제목 · 언론사는 textContent 만
    for k in ("pointerdown", "pointercancel", "focusin", "focusout", "prefers-reduced-motion", "ArrowLeft", "Escape", "1500"):
        assert k in seg, k


def test_frontend_helpers_node():
    node = shutil.which("node")
    if not node:
        return
    js = _read("static", "js", "main.js")
    seg = js[js.index("// ── 홈 실시간 속보 · 화제 뉴스 바 (sa-v239)"):]
    now = int(NOW.timestamp() * 1000)
    script = """
const window = {}; const document = { getElementById(){return null}, querySelectorAll(){return []}, querySelector(){return null},
  addEventListener(){} };
%s
const now = %d, iso = (m) => new Date(now - m * 60000).toISOString();
const U = 'https://n.news.naver.com/mnews/article/001/0000000001';
const out = {
  neg: hbRelTime(iso(-3), now), m0: hbRelTime(iso(0.2), now), m5: hbRelTime(iso(5), now), h2: hbRelTime(iso(125), now),
  fresh: hbFresh([
    {title:'a', url:U, kind:'breaking', published_at: iso(359)},
    {title:'b', url:U, kind:'breaking', published_at: iso(361)},
    {title:'c', url:U, kind:'hot', published_at: iso(1439)},
    {title:'d', url:U, kind:'hot', published_at: iso(1441)},
    {title:'e', url:'javascript:alert(1)', kind:'hot', published_at: iso(1)},
    {title:'f', url:'https://evil.example/mnews/article/1/2', kind:'hot', published_at: iso(1)},
  ], now).map(x => x.title).join(''),
};
console.log(JSON.stringify(out));
""" % (seg, now)
    r = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    o = json.loads(r.stdout.strip().splitlines()[-1])
    assert o == {"neg": "방금 전", "m0": "방금 전", "m5": "5분 전", "h2": "2시간 전", "fresh": "ac"}


def test_sa240_polish_markup_css_js():
    """sa-v240: 드롭다운 화제 순번 없음 · 토글 세로 구분선 없음 · 긴 제목 트랙 마크업 · 버전."""
    idx = _read("templates", "index.html")
    assert int(re.search(r"main\.js\?v=(\d+)", idx).group(1)) >= 164
    for t in ("index", "screener", "ai_bots", "trading", "portfolio"):
        assert int(re.search(r"style\.css\?v=(\d+)", _read("templates", f"{t}.html")).group(1)) >= 236
    assert int(re.search(r"CACHE_VERSION = 'sa-v(\d+)'", _read("static", "service-worker.js")).group(1)) >= 240
    # 트랙은 제목 안쪽에 하나
    assert re.search(r'<span class="hb-news-title" id="hbNewsTitle"><span class="hb-news-track" id="hbNewsTrack"></span></span>', idx)
    css = _read("static", "css", "style.css")
    block = css[css.index("sa-v239 홈 실시간 속보"):]
    assert "gradient" not in block.lower()
    tog = re.search(r"\.hb-news-toggle \{[^}]*\}", block).group(0)
    assert "border-left" not in tog and "border: 0" in tog and "width: 44px; height: 44px" in tog
    assert ".hb-news-toggle:hover" in block                       # 호버 배경 유지
    assert ".hb-news-title.is-scroll .hb-news-track" in block and "text-overflow: ellipsis" in block
    rm = block[block.index("@media (prefers-reduced-motion: reduce)"):]
    assert ".hb-news-track" in rm                                  # 동작 줄이기면 이동 없음
    js = _read("static", "js", "main.js")
    seg = js[js.index("홈 실시간 속보 · 화제 뉴스 바 (sa-v239)"):]
    assert "화제 ${it.rank}" not in seg and "it.rank" not in seg     # 드롭다운 순번 미표시
    assert "k.textContent = hbKindLabel(it.kind);" in seg
    for k in ("HB_SCROLL_PX = 30", "HB_HOLD_START = 1500", "HB_HOLD_END = 1500", "hbNewsTrack", "'resize'",
              "document.hidden", "_hbReduce()", "pointerenter", "hbPress(true)", "hbPress(false)"):
        assert k in seg, k
    assert "innerHTML" not in seg


def test_sa240_timeline_node():
    node = shutil.which("node")
    if not node:
        return
    js = _read("static", "js", "main.js")
    seg = js[js.index("// ── 홈 실시간 속보 · 화제 뉴스 바 (sa-v239)"):]
    script = """
const window = {}; const document = { getElementById(){return null}, querySelectorAll(){return []}, querySelector(){return null},
  addEventListener(){} };
%s
console.log(JSON.stringify({
  short: hbTimeline(3, false), none: hbTimeline(-20, false), long: hbTimeline(340, false), reduce: hbTimeline(340, true),
  o30: hbTimeline(30, false), o100: hbTimeline(100, false), o180: hbTimeline(180, false),
  mono: [5, 10, 30, 60, 100, 125, 180, 250, 340].map((x) => hbTimeline(x, false).dur),
  hot: hbKindLabel('hot'), brk: hbKindLabel('breaking'),
}));
""" % seg
    r = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    o = json.loads(r.stdout.strip().splitlines()[-1])
    assert o["short"] == {"ov": 0, "scrollMs": 0, "dur": 6000}          # 4px 이하 넘침은 스크롤 안 함
    assert o["none"] == {"ov": 0, "scrollMs": 0, "dur": 6000}
    assert o["long"] == {"ov": 340, "scrollMs": 11333, "dur": 1500 + 11333 + 1500}   # 340px ÷ 30px/s
    # sa-v243: 넘침이 있어도 최소 6초, 길수록 단조 증가
    assert o["o30"]["dur"] == 6000 and o["o30"]["ov"] == 30
    assert o["o100"]["dur"] > 6000
    assert o["o180"] == {"ov": 180, "scrollMs": 6000, "dur": 9000}
    assert all(d >= 6000 for d in o["mono"]) and o["mono"] == sorted(o["mono"])
    assert o["reduce"] == {"ov": 0, "scrollMs": 0, "dur": 6000}
    assert (o["hot"], o["brk"]) == ("화제", "속보")


if __name__ == "__main__":
    for k, v in list(globals().items()):
        if k.startswith("test_"):
            v()
    print("ok")


def test_sa241_flags_and_close_resume_static():
    """sa-v241: 숫자 카운터 대신 플래그, 키보드 포커스만 정지, 닫으면 정리 후 바로 재생."""
    idx = _read("templates", "index.html")
    assert int(re.search(r"main\.js\?v=(\d+)", idx).group(1)) >= 165
    assert int(re.search(r"CACHE_VERSION = 'sa-v(\d+)'", _read("static", "service-worker.js")).group(1)) >= 241
    js = _read("static", "js", "main.js")
    seg = js[js.index("홈 실시간 속보 · 화제 뉴스 바 (sa-v239)"):]
    assert "paused:" not in seg and "HB.paused" not in seg and "+= 1" not in seg      # 카운터 없음
    assert "HB.open || HB.hold || HB.hover || HB.kbdFocus || document.hidden" in seg
    assert ":focus-visible" in seg and "HB.kbdFocus = true" in seg
    assert "btn.blur()" in seg and "clearTimeout(HB.resume)" in seg
    assert "화제 ${" not in seg


def test_sa243_min_duration_and_measure_order():
    """sa-v243: 긴 제목 최소 6초 · is-scroll 을 켠 상태에서 넘침 폭 측정 후 넘침 없으면 되돌림."""
    idx = _read("templates", "index.html")
    assert int(re.search(r"main\.js\?v=(\d+)", idx).group(1)) >= 166
    assert int(re.search(r"CACHE_VERSION = 'sa-v(\d+)'", _read("static", "service-worker.js")).group(1)) >= 243
    js = _read("static", "js", "main.js")
    seg = js[js.index("홈 실시간 속보 · 화제 뉴스 바 (sa-v239)"):]
    assert "Math.max(HB_ROTATE_MS, rawDur)" in seg
    plan = seg[seg.index("function hbPlan()"):seg.index("function hbShow(")]
    a = plan.index("title.classList.add('is-scroll')")
    m = plan.index("track.scrollWidth - title.clientWidth")
    r = plan.index("if (!tl.ov) title.classList.remove('is-scroll')")
    assert a < m < r and plan.count("classList.add('is-scroll')") == 1


def test_sa241_close_resume_node():
    """마우스 · 터치로 ▾ 를 눌러 열고 닫으면(포커스가 버튼에 남아도) 바로 재생, 연타해도 누름 정지가 남지 않음."""
    node = shutil.which("node")
    if not node:
        return
    js = _read("static", "js", "main.js")
    seg = js[js.index("// ── 홈 실시간 속보 · 화제 뉴스 바 (sa-v239)"):]
    script = """
const mk = (id) => ({ id, hidden: false, style: {}, dataset: {}, textContent: '', title: '', className: '', scrollWidth: 100, clientWidth: 200,
  classList: { add(){}, remove(){}, toggle(){}, contains(){ return false; } }, attrs: {}, setAttribute(k, v){ this.attrs[k] = v; },
  focus(){ document.activeElement = this; }, blur(){ if (document.activeElement === this) document.activeElement = null; },
  appendChild(){}, replaceChildren(){}, append(){} });
const els = {};
const document = { hidden: false, activeElement: null, getElementById(id){ return els[id] || (els[id] = mk(id)); },
  querySelectorAll(){ return []; }, querySelector(){ return null; }, addEventListener(){}, createElement(){ return mk('x'); } };
const window = { matchMedia: () => ({ matches: false }) };
%s
HB.ticker = [{ title: 'a', url: 'u1', kind: 'breaking' }, { title: 'b', url: 'u2', kind: 'hot' }];
HB.items = HB.ticker;
const out = {};
// 열기: 누름 → 열림(정지)
hbPress(true); hbToggle(true, false); hbPress(false);
out.open = { run: HB.running, paused: hbPaused() };
// 닫기: 같은 버튼을 다시 누름 (포커스는 버튼에 남은 상태)
const btn = document.getElementById('hbNewsToggle'); btn.focus();
hbPress(true); hbPress(false); hbToggle(false, false);
out.close = { run: HB.running, hold: HB.hold, kbd: HB.kbdFocus, paused: hbPaused(), focus: document.activeElement && document.activeElement.id, resume: HB.resume };
// 연타 5번 → 1.5초 뒤 hold 해제
for (let i = 0; i < 5; i++) { hbPress(true); hbPress(false); }
out.burst = { hold: HB.hold, run: HB.running };
// Esc(키보드) 닫기는 토글에 포커스 복귀
hbToggle(true, false); hbToggle(false, true);
out.esc = { focus: document.activeElement && document.activeElement.id, open: HB.open };
setTimeout(() => { out.after = { hold: HB.hold, run: HB.running }; console.log(JSON.stringify(out)); process.exit(0); }, 1600);
""" % seg
    r = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    o = json.loads(r.stdout.strip().splitlines()[-1])
    assert o["open"] == {"run": False, "paused": True}
    assert o["close"] == {"run": True, "hold": False, "kbd": False, "paused": False, "focus": None, "resume": None}
    assert o["burst"] == {"hold": True, "run": False}
    assert o["esc"] == {"focus": "hbNewsToggle", "open": False}
    assert o["after"] == {"hold": False, "run": True}



# ── sa-v242 티커 통합 점수 ──────────────────────────────────────────────────
def _cand(i, title, mins, kind="breaking", rank=None):
    ts = NOW.timestamp() - mins * 60
    return {"id": f"{i}", "title": title, "press": "p", "url": f"https://n.news.naver.com/mnews/article/1/{i}",
            "published_at": "", "ts": ts, "kind": kind, "feed": "flashnews" if kind == "breaking" else "ranknews",
            "rank": rank}


def test_sa242_score_rules():
    now = NOW.timestamp()
    s = lambda t, m, kind="breaking", rank=None: BN.ticker_score(_cand(1, t, m, kind, rank), now)
    # 최신성 구간
    plain = "오늘 오후 여의도 날씨가 맑고 포근하겠습니다"
    assert [s(plain, m) for m in (10, 45, 120, 300, 500)] == [40, 28, 16, 8, 0]
    # 화제 순위 구간 (7시간 전 기사여도 순위 점수)
    assert [s(plain, 420, "hot", r) for r in (1, 3, 4, 6, 7, 10, 11)] == [38, 38, 30, 30, 22, 22, 0]
    # 촉매 가점은 키워드가 여러 개여도 1회
    assert s("코스피 외국인 순매수에 반도체 급등 신고가", 500) == 14
    for kw in ("MOU", "수주", "코스피", "공급계약", "S&P", "FOMC"):
        assert s(f"테스트 기업 {kw} 관련 소식이 전해졌습니다", 500) == 14, kw
    # 홍보 감점도 1회, 삭제하지 않음
    assert s("착한기부대상 행복캠프 표창 시상식 개최 소식", 500) == -35
    # MOU · 협약은 감점 단어가 아님
    assert not BN.is_promo("에이비씨 업무협약 MOU 체결로 신사업 진출")
    assert BN.is_promo("에이비씨 임직원 봉사활동 사회공헌 실천")


def test_sa242_catalyst_up_promo_down():
    now = NOW.timestamp()
    cands = [
        _cand(1, "OO금융 착한기부대상 수상 사회공헌 앞장", 2),
        _cand(2, "OO그룹 행복캠프 개최 임직원 아동 봉사", 3),
        _cand(3, "OO시 모범 기업 표창 수여식 열려 화제", 4),
        _cand(4, "오늘 오후 여의도 날씨가 맑고 포근하겠습니다", 20),
        _cand(5, "에이비씨 2차전지 대형 수주 공급계약 체결", 50),
        _cand(6, "디이에프 글로벌 기업과 MOU 체결 협력 확대", 55),
        _cand(7, "코스피 외국인 매수에 반등 마감 시황 정리", 58),
        _cand(8, "개미들 전문가 조언 비중 줄여야 한다는 분석", 300, "hot", 2),
        _cand(9, "증권가 연말 투자 전략 총정리 이것만 보세요", 420, "hot", 5),
    ]
    tk = BN.pick_ticker(cands, now)
    ids = [c["id"] for c in tk]
    assert len(ids) == 6
    # 촉매(28+14=42) 가 같은 시간대 일반 기사보다 위, 홍보(40-35=5) 는 시황 · 화제 뒤로 밀려 6건 밖
    assert ids.index("5") < ids.index("4") or ids.index("5") < 4
    for pid in ("1", "2", "3"):
        assert pid not in ids
    assert {"5", "6", "7", "8", "9"} <= set(ids)
    # 동점(촉매 42 x 3) 은 최신 우선
    assert ids.index("5") < ids.index("6") < ids.index("7")
    # 드롭다운 items 그룹 안에서 홍보 기사는 뒤로 (삭제 아님)
    _, items = BN.select(cands, now)
    brk = [x["id"] for x in items if x["kind"] == "breaking"]
    assert brk[:4] == ["4", "5", "6", "7"] and set(brk[4:]) <= {"1", "2", "3"}


def test_sa242_mix_guard():
    now = NOW.timestamp()
    brk = [_cand(i, f"코스피 외국인 매도 지속 속보 번호 {i} 입니다", i) for i in range(1, 9)]   # 40+14=54 x 8
    hot = [_cand(20 + r, f"많이 본 뉴스 테스트 기사 순번 {r} 입니다", 600, "hot", r) for r in (1, 2)]  # 38
    tk = BN.pick_ticker(brk + hot, now)
    kinds = [c["kind"] for c in tk]
    assert len(tk) == 6 and kinds.count("hot") == 1 and kinds[-1] == "hot" and tk[-1]["rank"] == 1
    # 화제만 있으면 그대로 (교체 대상 없음)
    tk2 = BN.pick_ticker(hot, now)
    assert [c["kind"] for c in tk2] == ["hot", "hot"]
    # 화제가 강하면 속보도 최소 1건
    hot6 = [_cand(30 + r, f"많이 본 뉴스 코스피 테스트 기사 {r} 번", 5, "hot", r) for r in range(1, 8)]
    tk3 = BN.pick_ticker(hot6 + [_cand(99, "오늘 오후 날씨 맑음 관련 단신 기사입니다", 500)], now)
    assert [c["kind"] for c in tk3].count("breaking") == 1 and tk3[-1]["id"] == "99"
    # payload 경로에서도 속보 · 화제가 같이 나옴
    flash = ["코스피 외국인 매도에 하락 출발", "환율 장중 급등 외환당국 경계", "반도체 대형주 동반 약세 흐름",
             "연준 의장 발언 앞두고 관망세", "유가 급락에 정유주 일제히 약세", "코스닥 바이오 강세 이어가는 중",
             "관세 협상 결과 발표 임박 소식", "금리 인하 기대감 다시 커져"]
    _setup({"flashnews": [_row("1%02d" % i, "00000001%02d" % i, t, i + 1) for i, t in enumerate(flash)],
            "mainnews": [], "ranknews": [_row("200", "0000000200", "많이 본 뉴스 화제 기사 순위 첫째", 400)]})
    d = BN.payload()
    assert {x["kind"] for x in d["ticker_items"]} == {"breaking", "hot"} and len(d["ticker_items"]) == 6


def test_sa244_award_promo_pushed_back():
    now = NOW.timestamp()
    award = _cand(1, "OO증권 금융당국 주관 최고 감사인상 수상 영예", 1)
    assert BN.is_promo(award["title"])
    for t in ("OO은행 임직원 공로상 시상 및 포상 행사", "OO그룹 홍보대사 위촉식 열려 눈길",
              "OO재단 이웃돕기 기탁 소식 전해", "OO전자 사내 타운홀 미팅 개최"):
        assert BN.is_promo(t), t
    # '선정' 은 감점 단어가 아님 (국책과제 · 우선협상대상자 호재)
    assert not BN.is_promo("에이비씨 국책과제 우선협상대상자 선정")
    cands = [award,
             _cand(2, "코스피 외국인 순매수에 강세 마감 시황", 50),
             _cand(3, "에이비씨 대형 수주 공급계약 체결 소식", 55),
             _cand(4, "많이 본 뉴스 개미 투자자 전략 분석 기사", 300, "hot", 4)]
    ids = [c["id"] for c in BN.pick_ticker(cands, now)]
    assert ids.index("1") > max(ids.index("2"), ids.index("3"), ids.index("4"))


def test_sa245_panel_full_width_two_columns():
    """sa-v245: 패널 바 전체 폭 · 900px↑ 2열 목록 · 641px↑ 바 메타 오른쪽 · 버전."""
    for t in ("index", "screener", "ai_bots", "trading", "portfolio"):
        assert int(re.search(r"style\.css\?v=(\d+)", _read("templates", f"{t}.html")).group(1)) >= 237
    assert int(re.search(r"CACHE_VERSION = 'sa-v(\d+)'", _read("static", "service-worker.js")).group(1)) >= 245
    css = _read("static", "css", "style.css")
    block = css[css.index("sa-v239 홈 실시간 속보"):]
    assert "gradient" not in block
    assert "max-width: 720px" not in block
    assert re.search(r"@media \(min-width: 641px\) \{\s*\.hb-news-link \.hb-news-meta \{ margin-left: auto; padding-right: 4px; \}", block)
    m = re.search(r"@media \(min-width: 900px\) \{(.*?)\n\}", block, re.S)
    assert m
    assert ".hb-news-list { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); column-gap: 14px; }" in m.group(1)
    assert ".hb-news-list > .hb-news-empty" in m.group(1) and "grid-column: 1 / -1" in m.group(1)
