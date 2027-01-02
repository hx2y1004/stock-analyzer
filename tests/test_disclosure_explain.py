"""sa-v234 공시 AI 해설 — 원문 수집 · 상한 · 동시성 · 캐시 · 라우트 (네트워크 없음).

실행:  python tests/test_disclosure_explain.py      (저장소 루트에서 · pytest 도 가능)
"""
import io
import os
import sys
import threading
import time
import zipfile
from datetime import datetime, timedelta
from asset_ver import ver

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for k in ("BOT_SCHEDULER", "SECTORMAP_SCHEDULER", "SCREENER_SCHEDULER", "TRENDS_SCHEDULER"):
    os.environ.setdefault(k, "0")
os.environ.setdefault("DISCLOSURES_ENABLED", "0")
os.environ.setdefault("FLASK_SECRET_KEY", "test-only-key")

import app as A
from analysis import disclosure_explain as DX
from models import db, User, DisclosureEvent, AiCache

PFX = "TDX234"
H = {"Content-Type": "application/json"}


# ── 공용 준비 ──────────────────────────────────────────────────────────────────
class FakeResp:
    def __init__(self, data=b"", status=200, chunk=65536):
        self.status_code, self._data, self._chunk, self.closed = status, data, chunk, False

    def iter_content(self, chunk_size=65536):
        for i in range(0, len(self._data), self._chunk):
            yield self._data[i:i + self._chunk]

    def close(self):
        self.closed = True


class FakeHead:
    def __init__(self, head):
        self.head = head


def make_zip(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for nm, body in files.items():
            z.writestr(nm, body)
    return buf.getvalue()


CONTRACT_XML = ("<DOC><TITLE>단일판매·공급계약체결</TITLE><P>1. 판매ㆍ공급계약 내용 : 반도체 장비 공급</P>"
                "<P>계약금액(원) : 123,400,000,000</P><P>매출액대비(%) : 15.3</P>"
                "<P>계약기간 시작일 2026-12-01 종료일 2027-06-30</P></DOC>")

_DEFAULT = {}


def setup_module(_m=None):
    _DEFAULT.update({k: DX.D.get(k) for k in ("ai_json",)})
    _DEFAULT["has_key"] = A._has_any_ai_key
    _DEFAULT["req_get"] = DX.requests.get
    _DEFAULT["sec_get"], _DEFAULT["pdu"] = DX.sec_get, DX.primary_doc_url
    _DEFAULT["env"] = {k: os.environ.get(k) for k in ("TOSS_OWNER_USER_IDS", "TOSS_OWNER_EMAIL", "DISC_EXPLAIN_DAILY_CAP", "DART_API_KEY")}
    A._has_any_ai_key = lambda: True
    DX.requests.get = _no_net
    DX.sec_get = lambda *a, **k: (_ for _ in ()).throw(AssertionError("SEC 호출 금지"))
    DX.primary_doc_url = lambda *a, **k: (_ for _ in ()).throw(AssertionError("SEC 호출 금지"))
    with A.app.app_context():
        DisclosureEvent.query.filter(DisclosureEvent.external_id.like(f"%{PFX}%")).delete(synchronize_session=False)
        User.query.filter(User.provider == "test", User.provider_id.like(f"{PFX}%")).delete(synchronize_session=False)
        db.session.commit()
    reset()


def teardown_module(_m=None):
    DX.D["ai_json"] = _DEFAULT["ai_json"]
    A._has_any_ai_key = _DEFAULT["has_key"]
    DX.requests.get = _DEFAULT["req_get"]
    DX.sec_get, DX.primary_doc_url = _DEFAULT["sec_get"], _DEFAULT["pdu"]
    for k, v in _DEFAULT["env"].items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    with A.app.app_context():
        AiCache.query.filter(AiCache.cache_type.in_(["disc_explain", "disc_explain_daily"])).delete(synchronize_session=False)
        DisclosureEvent.query.filter(DisclosureEvent.external_id.like(f"%{PFX}%")).delete(synchronize_session=False)
        User.query.filter(User.provider == "test", User.provider_id.like(f"{PFX}%")).delete(synchronize_session=False)
        db.session.commit()
    A._RL_HITS.clear()


NET_CALLS = []


def _no_net(*a, **k):
    NET_CALLS.append(a)
    raise AssertionError("외부 호출 금지")


def reset(cap=None):
    with A.app.app_context():
        AiCache.query.filter(AiCache.cache_type.in_(["disc_explain", "disc_explain_daily"])).delete(synchronize_session=False)
        db.session.commit()
    DX._CAP_MEM.clear()
    A._RL_HITS.clear()
    NET_CALLS.clear()
    if cap is None:
        os.environ.pop("DISC_EXPLAIN_DAILY_CAP", None)
    else:
        os.environ["DISC_EXPLAIN_DAILY_CAP"] = str(cap)


_seq = [0]


def make_ev(category="insider_buy", source="DART", market="KR", title=None, summary="임원 A 장내매수 1,000주",
            xid=None, url=None, ticker=None):
    _seq[0] += 1
    n = _seq[0]
    with A.app.app_context():
        ev = DisclosureEvent(market=market, ticker=ticker or f"{PFX[:4]}{n}", name=f"테스트{n}", source=source,
                             category=category, sentiment="positive", title=title or f"테스트 공시 {n}", summary=summary,
                             source_url=url or "https://dart.fss.or.kr/dsaf001/main.do?rcpNo=1",
                             external_id=xid or f"DART:{PFX}{n:06d}", disclosed_at=datetime.utcnow() - timedelta(hours=1))
        db.session.add(ev)
        db.session.commit()
        return ev.id


def get_ev(eid):
    with A.app.app_context():
        ev = db.session.get(DisclosureEvent, eid)
        db.session.expunge(ev)
        return ev


def make_user(tag):
    with A.app.app_context():
        u = User.query.filter_by(provider="test", provider_id=f"{PFX}{tag}").first()
        if not u:
            u = User(provider="test", provider_id=f"{PFX}{tag}", name="t", email="")
            db.session.add(u)
            db.session.commit()
        return u.id


def client_for(uid=None):
    c = A.app.test_client()
    if uid is not None:
        with c.session_transaction() as s:
            s["_user_id"] = str(uid)
            s["_fresh"] = True
    return c


def set_owner(uid):
    os.environ["TOSS_OWNER_USER_IDS"] = str(uid)
    os.environ.pop("TOSS_OWNER_EMAIL", None)


class FakeAI:
    def __init__(self, obj=None, raise_=False, gate=None):
        self.calls = 0
        self.obj = obj if obj is not None else {"tone": "positive_catalyst", "tone_label": "호재성 재료",
                                                 "verdict": "임원이 직접 주식을 산 공시입니다.",
                                                 "meaning": "경영진이 회사 전망을 긍정적으로 본다는 신호로 읽힐 수 있습니다.",
                                                 "risk": "매수 규모가 작으면 의미가 제한적입니다."}
        self.raise_, self.gate = raise_, gate

    def __call__(self, *a, **k):
        self.calls += 1
        if self.gate is not None:
            self.gate.wait(5)
        if self.raise_:
            raise RuntimeError("boom")
        return dict(self.obj) if self.obj else None


def counts():
    return DX._daily_counts(DX.kst_day())


# ── 1. DART 원문 ───────────────────────────────────────────────────────────────
def test_dart_zip_pick_and_limits():
    os.environ["DART_API_KEY"] = "test-key"
    rno = "20261214000123"
    big = "<X>" + ("다른 문서 " * 3000) + "</X>"
    data = make_zip({"aaa.xml": big, f"{rno}.xml": CONTRACT_XML})
    DX.requests.get = lambda *a, **k: FakeResp(data)
    try:
        txt = DX.fetch_dart_text(rno, time.monotonic() + 15)
        assert txt and "계약금액" in txt and "다른 문서" not in txt, "접수번호와 같은 XML 우선"
        assert "<P>" not in txt, "태그 제거"
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            assert DX.pick_zip_xml(z, "999") == "aaa.xml", "접수번호 없으면 가장 큰 XML"
        DX.requests.get = lambda *a, **k: FakeResp(b'<?xml version="1.0"?><result><status>013</status></result>')
        assert DX.fetch_dart_text(rno, time.monotonic() + 15) is None, "오류 XML(PK 아님) → None"
        huge = FakeResp(b"PK" + b"x" * (4 * 1024 * 1024 + 10), chunk=1024 * 1024)
        DX.requests.get = lambda *a, **k: huge
        assert DX.fetch_dart_text(rno, time.monotonic() + 15) is None and huge.closed, "4MB 초과 → None · 연결 닫음"
        DX.requests.get = lambda *a, **k: FakeResp(data)
        assert DX.fetch_dart_text(rno, time.monotonic() - 1) is None, "15초 마감 지나면 None"
        seen = {}
        DX.requests.get = lambda *a, **k: (seen.update(k), FakeResp(data))[1]
        DX.fetch_dart_text(rno, time.monotonic() + 15)
        assert seen.get("stream") is True and seen.get("timeout") == 8, "stream=True · timeout=8"
    finally:
        DX.requests.get = _no_net


def test_excerpt_and_metrics():
    t = ("앞부분 " * 2000) + "자금조달의 목적 운영자금 5,000,000,000 합계 5,000,000,000 " + ("뒷부분 " * 2000)
    ex = DX.excerpt(t, DX.KR_KEYWORDS)
    assert len(ex) <= 3500 and "자금조달" in ex, "키워드 주변 발췌 · 3,500자"
    assert DX.excerpt("짧은 글", DX.KR_KEYWORDS) == "짧은 글"
    m = DX.kr_metrics("contract", DX._strip_tags(CONTRACT_XML))
    vals = {x["label"]: x["value"] for x in m}
    assert vals.get("계약금액") == "1,234억원" and vals.get("매출액 대비") == "15.3%", vals
    assert vals.get("계약기간") == "2026-12-01 ~ 2027-06-30", vals
    assert all(x["tone"] in DX.METRIC_TONES for x in m)


# ── 2. SEC 원문 ────────────────────────────────────────────────────────────────
def test_sec_parts_and_deadline():
    url = "https://www.sec.gov/Archives/edgar/data/320193/000032019326000010/0000320193-26-000010-index.htm"
    ev = type("E", (), {"external_id": "SEC:0000320193-26-000010:bb", "source_url": url, "title": "8-K 자사주 매입"})()
    assert DX.sec_parts(ev) == (320193, "0000320193-26-000010", "8-K")
    ev.title, ev.external_id = "424B5 신주 발행 설명서", "SEC:0000320193-26-000010:S"
    assert DX.sec_parts(ev) == (320193, "0000320193-26-000010", "424B5")
    calls = []
    DX.primary_doc_url = lambda cik, acc, form: calls.append(("idx", form)) or "https://www.sec.gov/doc.htm"
    DX.sec_get = lambda u, max_bytes=None: calls.append(("doc", max_bytes)) or FakeHead(
        "<html><ix:header>숨김</ix:header><p>The Company entered into an agreement for $250 million.</p></html>")
    try:
        txt = DX.fetch_sec_text(ev, time.monotonic() + 15)
        assert txt and "$250 million" in txt and "숨김" not in txt, txt
        assert calls == [("idx", "424B5"), ("doc", A.disclosures.DOC_HEAD_BYTES)], calls
        calls.clear()
        assert DX.fetch_sec_text(ev, time.monotonic() + 11) is None, "남은 시간 12초 미만 → 본문 생략"
        assert calls == [("idx", "424B5")], "두 번째 sec_get 은 부르지 않음"
    finally:
        DX.sec_get = lambda *a, **k: (_ for _ in ()).throw(AssertionError("SEC 호출 금지"))
        DX.primary_doc_url = lambda *a, **k: (_ for _ in ()).throw(AssertionError("SEC 호출 금지"))


# ── 3. 라우트: 캐시 · 로그인 · 킬스위치 ──────────────────────────────────────────
def test_cache_hit_anonymous_no_external():
    reset()
    eid = make_ev()
    ev = get_ev(eid)
    A.ai_cache.put(DX.cache_key(ev.external_id), ev.ticker, "disc_explain",
                   {"tone": "mixed", "tone_label": "혼재", "verdict": "v", "meaning": "m", "risk": "r", "metrics": [],
                    "source_scope": "db_summary", "num_verified": {"ok": True}}, "m1", 3600, use_mem=False)
    fake = FakeAI()
    DX.D["ai_json"] = fake
    os.environ["DISC_EXPLAIN_DAILY_CAP"] = "0"           # 킬스위치여도 캐시는 보인다
    r = client_for().post(f"/api/disclosures/{eid}/explain", headers=H)
    j = r.get_json()
    assert r.status_code == 200 and j["cached"] is True and j["explain"]["tone"] == "mixed"
    assert fake.calls == 0 and not NET_CALLS and "_uid" not in j and "_status" not in j
    assert client_for().post("/api/disclosures/99999999/explain", headers=H).status_code == 404


def test_anonymous_uncached_401_and_killswitch():
    reset()
    eid = make_ev()
    fake = FakeAI()
    DX.D["ai_json"] = fake
    r = client_for().post(f"/api/disclosures/{eid}/explain", headers=H)
    assert r.status_code == 401 and r.get_json()["login_required"] is True
    uid = make_user("ks")
    reset(cap=0)
    r = client_for(uid).post(f"/api/disclosures/{eid}/explain", headers=H)
    assert r.status_code == 503 and fake.calls == 0, "cap 0 → 킬스위치"
    reset(cap="abc")
    assert DX.daily_cap() == 20 and DX.cap_split(20) == (20, 15) and DX.cap_split(1) == (1, 0)
    A._has_any_ai_key = lambda: False
    try:
        assert client_for(uid).post(f"/api/disclosures/{eid}/explain", headers=H).status_code == 503
    finally:
        A._has_any_ai_key = lambda: True


# ── 4. 전역 상한 · 소유자 예비 · 단일 잠금 ──────────────────────────────────────
def test_cap_non_owner_15_owner_20():
    reset()
    owner = make_user("owner")
    set_owner(owner)
    DX.D["ai_json"] = FakeAI()
    ok = 0
    for i in range(17):                               # 사용자마다 계정 한도(일 8) 안에서 · 서로 다른 공시
        uid = make_user(f"n{i // 4}")
        r = client_for(uid).post(f"/api/disclosures/{make_ev()}/explain", headers=H)
        ok += r.status_code == 200
        if i >= 15:
            assert r.status_code == 503 and "한도" in r.get_json()["error"], r.get_json()
    assert ok == 15 and counts() == (15, 15), counts()
    oc = [client_for(owner).post(f"/api/disclosures/{make_ev()}/explain", headers=H).status_code for _ in range(6)]
    assert oc == [200] * 5 + [503], oc
    assert counts() == (20, 15), counts()


def test_cap_lock_concurrent():
    reset(cap=4)                                      # 총 4 · 일반 3
    DX.D["ai_json"] = FakeAI()
    saved = DX._GEN_SEM
    DX._GEN_SEM = threading.Semaphore(100)             # 세마포어 대신 상한 잠금만 본다
    evs = [get_ev(make_ev()) for _ in range(12)]
    res = [None] * 12
    try:
        def run(i):
            res[i] = DX.explain_disclosure(evs[i], 10000 + i, False)
        ts = [threading.Thread(target=run, args=(i,)) for i in range(12)]
        [t.start() for t in ts]
        [t.join(10) for t in ts]
    finally:
        DX._GEN_SEM = saved
    oks = sum(1 for r in res if r and r.get("ok"))
    caps = sum(1 for r in res if r and r.get("_status") == "cap")
    assert oks == 3 and caps == 9 and counts() == (3, 3), (oks, caps, counts())
    assert DX.explain_disclosure(get_ev(make_ev()), 1, True).get("ok"), "소유자 예비 1건"
    assert DX.explain_disclosure(get_ev(make_ev()), 1, True).get("_status") == "cap"


# ── 5. busy · 예외 · 계정 한도 미차감 ───────────────────────────────────────────
def test_busy_does_not_charge_and_exception_releases():
    reset()
    owner = make_user("owner")
    set_owner(owner)
    uid = make_user("busy")
    DX.D["ai_json"] = FakeAI()
    assert DX._GEN_SEM.acquire(blocking=False) and DX._GEN_SEM.acquire(blocking=False)
    try:
        r = client_for(uid).post(f"/api/disclosures/{make_ev()}/explain", headers=H)
        assert r.status_code == 429 and "다른 공시" in r.get_json()["error"]
    finally:
        DX._GEN_SEM.release(); DX._GEN_SEM.release()
    assert not [k for k in A._RL_HITS if k[0] == f"u:{uid}"] and counts() == (0, 0), "busy 는 계정 · 전역 카운트 안 셈"
    DX.D["ai_json"] = FakeAI(raise_=True)
    r = client_for(uid).post(f"/api/disclosures/{make_ev()}/explain", headers=H)
    assert r.status_code == 503 and counts() == (1, 1), "예외 → ai_failed, 카운트는 되돌리지 않음"
    DX.D["ai_json"] = FakeAI(obj={})
    eid = make_ev()
    r = client_for(uid).post(f"/api/disclosures/{eid}/explain", headers=H)
    assert r.status_code == 503 and DX.cached(get_ev(eid)) is None, "LLM 실패는 캐시 안 함"
    assert DX._GEN_SEM.acquire(blocking=False) and DX._GEN_SEM.acquire(blocking=False), "세마포어 해제됨"
    DX._GEN_SEM.release(); DX._GEN_SEM.release()


def test_account_limit_8_per_day():
    reset()
    owner = make_user("owner")
    set_owner(owner)
    uid = make_user("acct")
    DX.D["ai_json"] = FakeAI()
    t0 = 2_000_000.0
    hits = [A.rate_limit_hit(f"u:{uid}", DX.RL_PATH, now=t0 + i * 61, rules_map=A._AUTH_RL_RULES) for i in range(9)]
    assert hits[:8] == [None] * 8 and hits[8][0] == "day"
    A._RL_HITS.clear()
    codes = [client_for(uid).post(f"/api/disclosures/{make_ev()}/explain", headers=H) for _ in range(6)]
    assert [c.status_code for c in codes] == [200] * 5 + [429]
    last = codes[-1]
    assert last.headers.get("Retry-After") and last.headers.get("Cache-Control") == "no-store" and last.get_json()["rate_limited"]
    assert counts() == (5, 5), "계정 한도 초과 요청은 전역 카운트 안 올림"


# ── 6. single_flight 공유 결과 · 재호출 · 불변 복사 ─────────────────────────────
def test_single_flight_shares_result():
    reset()
    gate = threading.Event()
    fake = FakeAI(gate=gate)
    DX.D["ai_json"] = fake
    ev = get_ev(make_ev())
    out = {}
    t1 = threading.Thread(target=lambda: out.__setitem__("a", DX.explain_disclosure(ev, 111, False)))
    t1.start()
    time.sleep(0.3)
    t2 = threading.Thread(target=lambda: out.__setitem__("b", DX.explain_disclosure(ev, 222, False)))
    t2.start()
    time.sleep(0.3)
    gate.set()
    t1.join(5); t2.join(5)
    assert fake.calls == 1 and out["a"] is out["b"] and out["b"]["_uid"] == 111, "같은 공시는 1번만 · 대기자는 같은 dict"


def test_route_retry_on_others_result_and_copy():
    reset()
    owner = make_user("owner")
    set_owner(owner)
    uid = make_user("retry")
    eid = make_ev()
    shared = {"_status": "rate_limited", "_uid": 999999, "retry_after": 42, "msg": "남의 한도"}
    seq = []
    orig = DX.explain_disclosure

    def fake_seq(results):
        def f(ev, u, is_owner):
            seq.append((u, is_owner))
            return results.pop(0)
        return f
    try:
        DX.explain_disclosure = fake_seq([shared, {"ok": True, "cached": False, "explain": {"tone": "mixed"}, "_uid": uid}])
        r = client_for(uid).post(f"/api/disclosures/{eid}/explain", headers=H)
        assert r.status_code == 200 and len(seq) == 2 and "_uid" not in r.get_json()
        assert shared == {"_status": "rate_limited", "_uid": 999999, "retry_after": 42, "msg": "남의 한도"}, "원본 dict 불변"
        seq.clear()
        DX.explain_disclosure = fake_seq([dict(shared), dict(shared)])
        r = client_for(uid).post(f"/api/disclosures/{eid}/explain", headers=H)
        assert r.status_code == 429 and r.get_json()["error"] == "잠시 후 다시 시도해 주세요." and not r.headers.get("Retry-After")
        seq.clear()
        other_cap = {"_status": "cap", "_uid": 999999}
        DX.explain_disclosure = fake_seq([other_cap, {"ok": True, "cached": False, "explain": {}, "_uid": owner}])
        r = client_for(owner).post(f"/api/disclosures/{eid}/explain", headers=H)
        assert r.status_code == 200 and len(seq) == 2 and seq[0][1] is True, "소유자는 남의 cap 이면 재호출"
        seq.clear()
        DX.explain_disclosure = fake_seq([dict(other_cap)])
        r = client_for(uid).post(f"/api/disclosures/{eid}/explain", headers=H)
        assert r.status_code == 503 and len(seq) == 1, "비소유자는 남의 cap 이면 그대로"
        DX.explain_disclosure = fake_seq([None])
        assert client_for(uid).post(f"/api/disclosures/{eid}/explain", headers=H).status_code == 503
    finally:
        DX.explain_disclosure = orig


# ── 7. 차등 TTL · tone 정규화 · 수치 검증 ──────────────────────────────────────
def _ttl(ev):
    with A.app.app_context():
        row = AiCache.query.filter_by(cache_key=DX.cache_key(ev.external_id)).first()
        return (row.expires_at - row.created_at).total_seconds()


def test_ttl_and_tone():
    reset()
    os.environ["DART_API_KEY"] = "test-key"
    rno = f"{PFX}777"
    ev = get_ev(make_ev(category="contract", title="단일판매·공급계약체결", summary="반도체 장비", xid=f"DART:{rno}"))
    DX.requests.get = lambda *a, **k: FakeResp(make_zip({f"{rno}.xml": CONTRACT_XML}))
    try:
        DX.D["ai_json"] = FakeAI({"tone": "positive_catalyst", "tone_label": "호재성 재료",
                                  "verdict": "매출액 대비 15.3% 규모의 1,234억원 공급계약입니다.", "meaning": "m", "risk": "r"})
        res = DX.explain_disclosure(ev, 1, True)
        ex = res["explain"]
        assert ex["source_scope"] == "full_text" and ex["num_verified"]["ok"] and abs(_ttl(ev) - 30 * 86400) < 5, ex
        assert "excerpt" not in ex and not any("<<<" in str(v) for v in ex.values()), "발췌는 응답에 없음"
        ev2 = get_ev(make_ev(category="contract", xid=f"DART:{rno}8"))
        DX.D["ai_json"] = FakeAI({"tone": "positive_catalyst", "tone_label": "x", "verdict": "매출 대비 99.9% 계약", "meaning": "m", "risk": "r"})
        ex2 = DX.explain_disclosure(ev2, 1, True)["explain"]
        assert ex2["num_verified"]["ok"] is False and abs(_ttl(ev2) - 6 * 3600) < 5, "수치 미일치 → 6시간"
    finally:
        DX.requests.get = _no_net
    os.environ.pop("DART_API_KEY", None)
    ev3 = get_ev(make_ev(category="offering", title="유상증자 결정"))
    DX.D["ai_json"] = FakeAI({"tone": "bullish", "tone_label": "강력 매수", "verdict": "v", "meaning": "m", "risk": "r"})
    ex3 = DX.explain_disclosure(ev3, 1, True)["explain"]
    assert ex3["source_scope"] == "metadata_only" and abs(_ttl(ev3) - 6 * 3600) < 5, "원문 없음 → 6시간"
    assert ex3["tone"] == "neutral_check" and ex3["tone_label"] == "중립 · 확인 필요", "tone 화이트리스트 정규화"
    ev4 = get_ev(make_ev(category="insider_buy"))
    DX.D["ai_json"] = FakeAI()
    ex4 = DX.explain_disclosure(ev4, 1, True)["explain"]
    assert ex4["source_scope"] == "db_summary" and abs(_ttl(ev4) - 30 * 86400) < 5 and not NET_CALLS, "내부자는 DB 만 · 30일"


# ── 8. 목록 has_ai_explain ────────────────────────────────────────────────────
def test_list_has_ai_explain():
    reset()
    tk = f"{PFX[:4]}L"
    a, b, c = (make_ev(ticker=tk) for _ in range(3))
    ea, eb = get_ev(a), get_ev(b)
    A.ai_cache.put(DX.cache_key(ea.external_id), tk, "disc_explain", {"tone": "mixed"}, None, 3600, use_mem=False)
    with A.app.app_context():
        db.session.add(AiCache(cache_key=DX.cache_key(eb.external_id), ticker=tk, cache_type="disc_explain",
                               payload_json="{}", created_at=datetime.utcnow() - timedelta(days=2),
                               expires_at=datetime.utcnow() - timedelta(hours=1)))
        db.session.commit()
    r = client_for().get(f"/api/disclosures?ticker={tk}&days=14&limit=50")
    j = r.get_json()
    m = {it["id"]: it["has_ai_explain"] for it in j["items"]}
    assert m == {a: True, b: False, c: False}, m
    assert "external_id" not in r.get_data(as_text=True) and PFX not in str([it.get("id") for it in j["items"]])


def test_frozen_and_wiring():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    src = open(os.path.join(root, "analysis", "disclosure_explain.py"), encoding="utf-8").read()
    assert "from app import" not in src and "import app" not in src
    assert A._AUTH_RL_RULES["/api/disclosures/explain"] == (("min", 60, 5), ("day", 86400, 8))
    sw = open(os.path.join(root, "static", "service-worker.js"), encoding="utf-8").read()
    import re as _re
    _m = _re.search(r"CACHE_VERSION = 'sa-v(\d+)'", sw)
    assert _m and int(_m.group(1)) >= 234                     # 이후 릴리즈가 올려도 깨지지 않게
    for t, before in (("screener.html", "screener.js?v="), ("index.html", "main.js?v=")):
        h = open(os.path.join(root, "templates", t), encoding="utf-8").read()
        assert ver(h, "disc_explain.js") >= 1 and 0 < h.find("disc_explain.js?v=") < h.find(before), t


if __name__ == "__main__":
    setup_module()
    fails = 0
    try:
        for name, fn in list(globals().items()):
            if name.startswith("test_") and callable(fn):
                try:
                    fn()
                    print("✓", name)
                except Exception as e:
                    fails += 1
                    print("✗", name, repr(e))
    finally:
        teardown_module()
    print(f"\n{fails} failed")
    sys.exit(1 if fails else 0)
