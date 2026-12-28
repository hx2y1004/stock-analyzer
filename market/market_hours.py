"""한국(KRX)·미국(NYSE/NASDAQ) 거래일·장 시간 판정 — 외부 패키지 없음(표준 라이브러리만).

- 미국: 연방 공휴일 규칙으로 해마다 계산 (토요일이면 금요일, 일요일이면 월요일 대체 휴장).
  NYSE 예외: 1/1 이 토요일이면 전년 12/31 은 열린다 (2028 등). 조기폐장 13:00 ET: 독립기념일 전날(7/3, 평일·휴장 아님),
  추수감사절 다음 날, 크리스마스 이브(12/24, 평일·휴장 아님). 특별 휴장(국가 애도일 등)은 US_SPECIAL.
  2026~2028 은 NYSE 공식 발표(2025-12-23)와 대조해 맞춤.
- 한국: 양력 고정 휴장일 + 대체공휴일 규칙(토·일 → 다음 평일) + 연도별 음력·선거·임시공휴일 표(KR_YEARLY).
  연말 휴장은 12월 마지막 평일. 연초 첫 거래일·수능일은 개장 시각이 늦다(KR_LATE_OPEN).
  ※ KR_YEARLY 에 없는 해(2029~)는 설날·추석·부처님오신날을 모르므로 표를 추가해야 한다 (has_kr_calendar 로 확인).

함수: holiday_name · session_window · is_trading_day · is_market_open · market_status · next_trading_day · prev_trading_day
      · us_session · us_session_window (미국 23시간 세션 — 표시용)
      · kr_session · kr_session_window · session_start_dt · kr_krx_after_start_dt · next_session_info (장외 표시용, sa-v235)
      · market_of · asia_session · asia_session_window (일본 · 홍콩 종목 표시용, sa-v305)
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

TZ = {"KR": ZoneInfo("Asia/Seoul"), "US": ZoneInfo("America/New_York"), "JP": ZoneInfo("Asia/Tokyo"), "HK": ZoneInfo("Asia/Hong_Kong")}
REGULAR = {"KR": ((9, 0), (15, 30)), "US": ((9, 30), (16, 0)), "JP": ((9, 0), (15, 30)), "HK": ((9, 30), (16, 0))}
US_EARLY_CLOSE = (13, 0)


def _market(m):
    m = (m or "").upper()
    if m in ("KR", "KRX", "KS", "KQ"):
        return "KR"
    return m if m in ("JP", "HK") else "US"


def market_of(ticker):
    """티커 접미사 → 시장. .KS/.KQ 한국 · .T 일본 · .HK 홍콩 · 그 외 미국."""
    t = (ticker or "").strip().upper()
    return "KR" if t.endswith((".KS", ".KQ")) else "JP" if t.endswith(".T") else "HK" if t.endswith(".HK") else "US"


# ── 미국 ──────────────────────────────────────────────────────────────────────
def _nth_weekday(y, month, weekday, n):
    """n 번째 요일 (weekday: 월=0). n=-1 이면 마지막."""
    if n > 0:
        d = date(y, month, 1)
        d += timedelta(days=(weekday - d.weekday()) % 7)
        return d + timedelta(weeks=n - 1)
    d = date(y + (month == 12), month % 12 + 1, 1) - timedelta(days=1)
    return d - timedelta(days=(d.weekday() - weekday) % 7)


def _easter(y):
    """그레고리력 부활절 (Anonymous Gregorian algorithm)."""
    a, b, c = y % 19, y // 100, y % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = ((h + l - 7 * m + 114) % 31) + 1
    return date(y, month, day)


def _observed(d):
    return d - timedelta(days=1) if d.weekday() == 5 else d + timedelta(days=1) if d.weekday() == 6 else d


US_SPECIAL = {date(2025, 1, 9): "카터 전 대통령 국가 애도일"}


@lru_cache(maxsize=64)
def _us_year(y):
    """→ ({날짜: 휴장 사유}, {조기폐장 날짜: 사유})"""
    h = {}
    nyd = date(y, 1, 1)
    if nyd.weekday() != 5:                       # 토요일이면 NYSE 는 대체 휴장 없음 (전년 12/31 개장)
        h[_observed(nyd)] = "신정"
    h[_nth_weekday(y, 1, 0, 3)] = "마틴 루터 킹 데이"
    h[_nth_weekday(y, 2, 0, 3)] = "대통령의 날"
    h[_easter(y) - timedelta(days=2)] = "성금요일"
    h[_nth_weekday(y, 5, 0, -1)] = "메모리얼 데이"
    if y >= 2022:
        h[_observed(date(y, 6, 19))] = "준틴스"
    h[_observed(date(y, 7, 4))] = "독립기념일"
    h[_nth_weekday(y, 9, 0, 1)] = "노동절(Labor Day)"
    tg = _nth_weekday(y, 11, 3, 4)
    h[tg] = "추수감사절"
    h[_observed(date(y, 12, 25))] = "크리스마스"
    for d, name in US_SPECIAL.items():
        if d.year == y:
            h[d] = name
    early = {}
    for d, name in ((date(y, 7, 3), "독립기념일 전날"), (tg + timedelta(days=1), "추수감사절 다음 날"), (date(y, 12, 24), "크리스마스 이브")):
        if d.weekday() < 5 and d not in h:
            early[d] = name
    return h, early


# ── 한국 ──────────────────────────────────────────────────────────────────────
# 양력 고정 휴장일. sub=True 면 토·일과 겹칠 때 다음 평일 대체공휴일 (국경일·어린이날·성탄절·노동절, 2021~ 확대 규정)
_KR_FIXED = [
    ((1, 1), "신정", False, None),
    ((3, 1), "삼일절", True, None),
    ((5, 1), "근로자의 날", True, 2027),          # 2027~ 대체공휴일 대상 (2027 월력요항: 5/1 토 → 5/3)
    ((5, 5), "어린이날", True, None),
    ((6, 6), "현충일", False, None),
    ((7, 17), "제헌절", True, None),             # 2026 법정공휴일 재지정 (KRX 2026-07-17 휴장 발표) → _KR_SINCE
    ((8, 15), "광복절", True, None),
    ((10, 3), "개천절", True, None),
    ((10, 9), "한글날", True, None),
    ((12, 25), "크리스마스", True, None),
]
_KR_SINCE = {(7, 17): 2026}                     # 이 해부터 휴장

# 연도별 음력 공휴일 · 선거일 · 임시공휴일 · 겹침에 따른 대체공휴일 (주말이어도 적어 둔다: 대체 판정에 쓰임)
KR_YEARLY = {
    2025: {
        date(2025, 1, 27): "임시공휴일(설 연휴)", date(2025, 1, 28): "설날 연휴", date(2025, 1, 29): "설날", date(2025, 1, 30): "설날 연휴",
        date(2025, 5, 6): "대체공휴일(어린이날·부처님오신날)",
        date(2025, 6, 3): "제21대 대통령선거",
        date(2025, 10, 5): "추석 연휴", date(2025, 10, 6): "추석", date(2025, 10, 7): "추석 연휴", date(2025, 10, 8): "대체공휴일(추석)",
    },
    2026: {
        date(2026, 2, 16): "설날 연휴", date(2026, 2, 17): "설날", date(2026, 2, 18): "설날 연휴",
        date(2026, 5, 24): "부처님오신날", date(2026, 5, 25): "대체공휴일(부처님오신날)",
        date(2026, 6, 3): "전국동시지방선거",
        date(2026, 9, 24): "추석 연휴", date(2026, 9, 25): "추석", date(2026, 9, 26): "추석 연휴",
    },
    2027: {
        date(2027, 2, 6): "설날 연휴", date(2027, 2, 7): "설날", date(2027, 2, 8): "설날 연휴", date(2027, 2, 9): "대체공휴일(설날)",
        date(2027, 5, 13): "부처님오신날",
        date(2027, 9, 14): "추석 연휴", date(2027, 9, 15): "추석", date(2027, 9, 16): "추석 연휴",
    },
    2028: {
        date(2028, 1, 26): "설날 연휴", date(2028, 1, 27): "설날", date(2028, 1, 28): "설날 연휴",
        date(2028, 4, 12): "제23대 국회의원선거",
        date(2028, 5, 2): "부처님오신날",
        date(2028, 10, 2): "추석 연휴", date(2028, 10, 3): "추석", date(2028, 10, 4): "추석 연휴", date(2028, 10, 5): "대체공휴일(개천절·추석)",
    },
}
# 개장이 늦은 날 (연초 첫 거래일은 아래에서 자동): 대학수학능력시험일 10:00 개장 · 16:30 마감
KR_LATE_OPEN = {date(2025, 11, 13): ((10, 0), (16, 30), "수능일"), date(2026, 11, 19): ((10, 0), (16, 30), "수능일")}


def has_kr_calendar(y):
    return y in KR_YEARLY


@lru_cache(maxsize=64)
def _kr_year(y):
    h = dict(KR_YEARLY.get(y, {}))
    fixed = {}
    for (mo, da), name, sub, sub_since in _KR_FIXED:
        if _KR_SINCE.get((mo, da), 0) > y:
            continue
        d = date(y, mo, da)
        fixed[d] = (name, sub and (sub_since is None or y >= sub_since))
    for d, (name, _s) in fixed.items():
        h.setdefault(d, name)
    # 대체공휴일: 토·일과 겹치는 대상 공휴일 → 그 뒤 첫 '평일이면서 휴일 아닌 날'
    for d, (name, sub) in sorted(fixed.items()):
        if not sub or d.weekday() < 5:
            continue
        n = d + timedelta(days=1)
        while n.weekday() >= 5 or n in h:
            n += timedelta(days=1)
        h[n] = f"대체공휴일({name})"
    # 연말 휴장: 12월 마지막 평일
    last = date(y, 12, 31)
    while last.weekday() >= 5:
        last -= timedelta(days=1)
    h.setdefault(last, "연말 휴장")
    return h


# ── 일본(도쿄) · 홍콩 (sa-v305, 화면 표시 · 모의투자 예약 확인용) ──────────────────────────
# 점심 휴장(현지 시각). 정규장 '열림' 판정은 점심도 포함한다 — 그날 장이 끝나지 않았으므로 (점심 표시는 asia_session).
LUNCH = {"JP": ((11, 30), (12, 30)), "HK": ((12, 0), (13, 0))}
ASIA_DELAY_MIN = 15                             # Yahoo · 네이버 모두 도쿄 · 홍콩 시세를 15분 늦게 준다
HK_HALF_CLOSE = (12, 0)                         # 설 · 성탄절 · 새해 전날은 오전장만


@lru_cache(maxsize=64)
def _jp_year(y):
    """일본 공휴일(국민의 축일법 규칙: 춘분 · 추분은 천문 근사식) + 거래소 휴장(1/2 · 1/3 · 12/31)."""
    k = y - 1980
    h = {date(y, m, d) for m, d in ((1, 1), (2, 11), (2, 23), (4, 29), (5, 3), (5, 4), (5, 5), (8, 11), (11, 3), (11, 23))}
    h |= {_nth_weekday(y, 1, 0, 2), _nth_weekday(y, 7, 0, 3), _nth_weekday(y, 9, 0, 3), _nth_weekday(y, 10, 0, 2)}
    h |= {date(y, 3, int(20.8431 + 0.242194 * k - k // 4)), date(y, 9, int(23.2488 + 0.242194 * k - k // 4))}
    one, base = timedelta(days=1), set(h)
    for d in sorted(base):
        if d.weekday() == 6:                    # 일요일이면 그 뒤 첫 휴일 아닌 날이 대체휴일
            n = d + one
            while n in h:
                n += one
            h.add(n)
        if d + 2 * one in base and d + one not in base:
            h.add(d + one)                      # 휴일 사이에 낀 날 (2026-09-22 등)
    return h | {date(y, 1, 2), date(y, 1, 3), date(y, 12, 31)}


# 홍콩 평일 휴장일 (음력 명절이 많아 해마다 표로 둔다). 2028년은 아직 정부 발표 전이라 규칙으로 계산한 예상 날짜 — 발표되면 대조할 것
HK_YEARLY = {
    2025: "0101 0129 0130 0131 0404 0418 0421 0501 0505 0701 1001 1007 1029 1225 1226",
    2026: "0101 0217 0218 0219 0403 0406 0407 0501 0525 0619 0701 1001 1019 1225",
    2027: "0101 0208 0209 0326 0329 0405 0513 0609 0701 0916 1001 1008 1227",
    2028: "0126 0127 0128 0404 0414 0417 0501 0502 0529 1002 1004 1026 1225 1226",
}
HK_LUNAR_EVE = {date(2025, 1, 28), date(2026, 2, 16), date(2027, 2, 5), date(2028, 1, 25)}


@lru_cache(maxsize=64)
def _hk_year(y):
    """표에 없는 해는 음력 명절을 모르므로 양력 휴일과 부활절만."""
    e = _easter(y)
    days = HK_YEARLY.get(y, f"0101 {e - timedelta(days=2):%m%d} {e + timedelta(days=1):%m%d} 0501 0701 1001 1225 1226")
    return {date(y, int(x[:2]), int(x[2:])) for x in days.split()}


# ── 공통 ──────────────────────────────────────────────────────────────────────
def _as_date(d):
    return d.date() if isinstance(d, datetime) else d


def holiday_name(market, d):
    """휴장 사유 (평일 휴장일만). 주말·거래일이면 None."""
    m, d = _market(market), _as_date(d)
    if d.weekday() >= 5:
        return None
    if m in LUNCH:
        return "휴장일" if d in (_jp_year(d.year) if m == "JP" else _hk_year(d.year)) else None
    return (_kr_year(d.year) if m == "KR" else _us_year(d.year)[0]).get(d)


def is_trading_day(market, d):
    d = _as_date(d)
    return d.weekday() < 5 and holiday_name(market, d) is None


def early_close_name(market, d):
    if _market(market) == "HK":
        d = _as_date(d)
        half = d in HK_LUNAR_EVE or (d.month, d.day) in ((12, 24), (12, 31))
        return "오전장만 여는 날" if half and is_trading_day("HK", d) else None
    if _market(market) != "US":
        return None
    return _us_year(_as_date(d).year)[1].get(_as_date(d))


def session_window(market, d):
    """정규장 ((시, 분), (시, 분)) — 휴장·주말이면 None. 미국 조기폐장일은 13:00, 홍콩 반일장은 12:00 마감, 한국 연초 첫 거래일 10:00 개장."""
    m, d = _market(market), _as_date(d)
    if not is_trading_day(m, d):
        return None
    if m == "US":
        return (REGULAR["US"][0], US_EARLY_CLOSE) if early_close_name("US", d) else REGULAR["US"]
    if m in LUNCH:
        return (REGULAR[m][0], HK_HALF_CLOSE) if early_close_name(m, d) else REGULAR[m]
    if d in KR_LATE_OPEN:
        o, c, _ = KR_LATE_OPEN[d]
        return (o, c)
    first = date(d.year, 1, 1)
    while not is_trading_day("KR", first):
        first += timedelta(days=1)
    if d == first:
        return ((10, 0), REGULAR["KR"][1])           # 연초 개장일 10:00 개장
    return REGULAR["KR"]


def last_started_day(market, now=None):
    """마지막으로 시작한 정규장 날짜 (오늘 정규장이 열리기 전 · 휴장일이면 직전 거래일)."""
    now = _local(market, now)
    w = session_window(market, now.date())
    return prev_trading_day(market, now.date(), include=w is not None and (now.hour, now.minute) >= w[0])


def _local(market, now):
    tz = TZ[_market(market)]
    if now is None:
        return datetime.now(tz)
    return now.astimezone(tz) if now.tzinfo else now.replace(tzinfo=tz)


def is_market_open(market, now=None):
    now = _local(market, now)
    w = session_window(market, now.date())
    return bool(w) and w[0] <= (now.hour, now.minute) < w[1]


def market_status(market, now=None):
    """→ {open, holiday, early_close, label('장중'|'휴장'|'마감'), session}"""
    m = _market(market)
    now = _local(m, now)
    d = now.date()
    hol = holiday_name(m, d)
    w = session_window(m, d)
    is_open = bool(w) and w[0] <= (now.hour, now.minute) < w[1]
    return {"open": is_open, "holiday": hol, "early_close": bool(early_close_name(m, d)) if w else False,
            "label": "장중" if is_open else ("휴장" if hol else "마감"),
            "session": [f"{w[0][0]:02d}:{w[0][1]:02d}", f"{w[1][0]:02d}:{w[1][1]:02d}"] if w else None}


def next_trading_day(market, d, include=False):
    """d 다음(include=True 면 d 포함) 첫 거래일."""
    d = _as_date(d)
    if not include:
        d += timedelta(days=1)
    for _ in range(30):
        if is_trading_day(market, d):
            return d
        d += timedelta(days=1)
    return d


def prev_trading_day(market, d, include=False):
    d = _as_date(d)
    if not include:
        d -= timedelta(days=1)
    for _ in range(30):
        if is_trading_day(market, d):
            return d
        d -= timedelta(days=1)
    return d


# ── 미국 23시간(23/5) 세션 — 나스닥 · NYSE Arca 2026-12-06(일) 시행 ─────────────────────
# 야간 21:00~04:00 ET(다음 거래일 소속) · 프리 04:00~정규장 · 정규 09:30~16:00(조기폐장 13:00) · 애프터 ~20:00 · 점검 20:00~21:00(월~목).
# 금 20:00 ~ 일 21:00 은 휴장. 미국 휴장일 전날 밤(야간)과 휴장일 당일은 휴장. 나스닥 야간 세션은 실제로 03:55 에 끝나지만 화면용이라 04:00 으로 본다.
# 판정은 표시용(배지 · 화면 폴링 주기)만 — AI 봇 · 일봉 지표 · 청산은 계속 정규장 기준.
US_SESSIONS = ("overnight", "premarket", "regular", "afterhours", "maintenance", "closed")
US_PRE_OPEN, US_POST_END, US_NIGHT_OPEN = (4, 0), (20, 0), (21, 0)


def us_session(now=None):
    """→ 'overnight' | 'premarket' | 'regular' | 'afterhours' | 'maintenance' | 'closed' (America/New_York, 서머타임 자동)."""
    now = _local("US", now)
    d, hm = now.date(), (now.hour, now.minute)
    if hm >= US_NIGHT_OPEN:                                   # 21:00~24:00 → 다음 날 거래일 소속 야간장
        return "overnight" if is_trading_day("US", d + timedelta(days=1)) else "closed"
    if hm < US_PRE_OPEN:                                      # 00:00~04:00 → 오늘 거래일 소속 야간장
        return "overnight" if is_trading_day("US", d) else "closed"
    w = session_window("US", d)
    if not w:
        return "closed"
    if hm < w[0]:
        return "premarket"
    if hm < w[1]:
        return "regular"
    if hm < US_POST_END:
        return "afterhours"
    return "maintenance" if is_trading_day("US", d + timedelta(days=1)) else "closed"   # 금요일 · 휴장 전날은 휴장


def us_session_window(now=None, tz="Asia/Seoul"):
    """현재 미국 세션 구간을 tz(기본 KST) 로 바꾼 'HH:MM~HH:MM'. 휴장이면 None. (구간 계산은 _us_session_bounds 공용)"""
    b = _us_session_bounds(now)
    if not b:
        return None
    z = ZoneInfo(tz)
    return f"{b[1].astimezone(z):%H:%M}~{b[2].astimezone(z):%H:%M}"


# ── 한국 장외(시간외 · 대체거래소 NXT) 세션 — sa-v235 표시용 ─────────────────────────────
# 프리 08:00~08:50(정규 09:00 개장일만 — 수능일 · 연초는 장전 표시 안 함) · 정규 · 애프터 정규 마감 +10분 ~ 20:00(NXT 애프터, KRX 시간외 단일가 포함).
# 정규 마감 ~ +10분은 종가 단일가 확정 구간이라 'closed'. 판정은 화면 표시 · 폴링 주기 전용 — 봇 · 지표 · 청산은 정규장 기준 그대로.
KR_SESSIONS = ("premarket", "regular", "afterhours", "closed")
KR_PRE_OPEN, KR_PRE_END, KR_POST_END = (8, 0), (8, 50), (20, 0)


def _add_min(hm, mins):
    """(시, 분) + mins 분 → (시, 분). 하루를 넘기지 않는 범위에서만 쓴다."""
    t = hm[0] * 60 + hm[1] + int(mins)
    return (t // 60, t % 60)


def kr_session(now=None):
    """→ 'premarket' | 'regular' | 'afterhours' | 'closed' (Asia/Seoul, KRX 휴장일 · 수능일 · 연초 개장 시각 반영)."""
    now = _local("KR", now)
    d, hm = now.date(), (now.hour, now.minute)
    w = session_window("KR", d)
    if w is None:
        return "closed"
    if w[0] == (9, 0) and KR_PRE_OPEN <= hm < KR_PRE_END:
        return "premarket"
    if w[0] <= hm < w[1]:
        return "regular"
    if _add_min(w[1], 10) <= hm < KR_POST_END:
        return "afterhours"
    return "closed"


def kr_session_window(now=None, tz="Asia/Seoul"):
    """현재 한국 세션 구간 'HH:MM~HH:MM' (기본 KST). 'closed' 면 None."""
    now = _local("KR", now)
    s = kr_session(now)
    if s == "closed":
        return None
    w = session_window("KR", now.date())
    a, b = {"premarket": (KR_PRE_OPEN, KR_PRE_END), "regular": (w[0], w[1]),
            "afterhours": (_add_min(w[1], 10), KR_POST_END)}[s]
    d = now.date()
    z = ZoneInfo(tz)

    def at(t):
        return datetime(d.year, d.month, d.day, t[0], t[1], tzinfo=TZ["KR"]).astimezone(z)

    return f"{at(a):%H:%M}~{at(b):%H:%M}"


def _asia_marks(m, d):
    """그날의 [(시각, 그때부터의 세션)] — 휴장이면 []. 마감 뒤 30분은 지연 시세에 종가가 아직 안 들어온 구간(closing)."""
    w = session_window(m, d)
    if w is None:
        return []
    lunch = LUNCH[m] if w[1] > LUNCH[m][0] else None
    return ([(w[0], "regular")] + ([(lunch[0], "lunch"), (lunch[1], "regular")] if lunch else [])
            + [(w[1], "closing"), (_add_min(w[1], 30), "closed")])


def asia_session(market, now=None):
    """일본 · 홍콩 → 'regular' | 'lunch' | 'closing' | 'closed' (장외 거래 표시는 없음)."""
    m = _market(market)
    now = _local(m, now)
    return next((s for t, s in reversed(_asia_marks(m, now.date())) if (now.hour, now.minute) >= t), "closed")


def asia_session_window(market, now=None, tz="Asia/Seoul"):
    """지금 구간(오전장 · 점심 · 오후장) 'HH:MM~HH:MM' (기본 KST). 마감이면 None."""
    m = _market(market)
    now = _local(m, now)
    if asia_session(m, now) not in ("regular", "lunch"):
        return None
    marks = [now.replace(hour=t[0], minute=t[1], second=0, microsecond=0) for t, _s in _asia_marks(m, now.date())]
    i = max(k for k, t in enumerate(marks) if t <= now)
    return "~".join(f"{t.astimezone(ZoneInfo(tz)):%H:%M}" for t in marks[i:i + 2])


def _us_session_bounds(now=None):
    """현재 미국 세션과 그 구간 (세션, 시작 datetime, 끝 datetime) — America/New_York. 'closed' 면 None.
    자정 이후(00:00~04:00) 야간장은 전날 21:00 ET 에 시작한 것으로 본다."""
    now = _local("US", now)
    s = us_session(now)
    d, hm = now.date(), (now.hour, now.minute)
    w = session_window("US", d)

    def at(day, t):
        return datetime(day.year, day.month, day.day, t[0], t[1], tzinfo=TZ["US"])

    if s == "overnight":
        day0 = d if hm >= US_NIGHT_OPEN else d - timedelta(days=1)
        return s, at(day0, US_NIGHT_OPEN), at(day0 + timedelta(days=1), US_PRE_OPEN)
    if s == "premarket":
        return s, at(d, US_PRE_OPEN), at(d, w[0])
    if s == "regular":
        return s, at(d, w[0]), at(d, w[1])
    if s == "afterhours":
        return s, at(d, w[1]), at(d, US_POST_END)
    if s == "maintenance":
        return s, at(d, US_POST_END), at(d, US_NIGHT_OPEN)
    return None


def session_start_dt(market, now=None):
    """지금 진행 중인 (장외 포함) 세션의 시작 시각 (aware datetime). 미국은 us_session 구간 시작,
    한국은 프리 08:00 · 애프터 정규 마감 +10분(보통 15:40, 수능일 16:40), 그 외 None."""
    if _market(market) == "US":
        b = _us_session_bounds(now)
        return b[1] if b else None
    now = _local("KR", now)
    s = kr_session(now)
    d = now.date()
    if s == "premarket":
        t = KR_PRE_OPEN
    elif s == "afterhours":
        t = _add_min(session_window("KR", d)[1], 10)
    else:
        return None
    return datetime(d.year, d.month, d.day, t[0], t[1], tzinfo=TZ["KR"])


def kr_krx_after_start_dt(now=None):
    """KRX 시간외 단일가 시작 시각 = 정규 마감 +30분 (보통 16:00, 수능일 17:00). 휴장일이면 None."""
    now = _local("KR", now)
    d = now.date()
    w = session_window("KR", d)
    if w is None:
        return None
    t = _add_min(w[1], 30)
    return datetime(d.year, d.month, d.day, t[0], t[1], tzinfo=TZ["KR"])


NEXT_SESSION_HORIZON = 7200   # 2시간 안에 오는 전환만 알려 준다 (화면 1회 예약용)


def next_session_info(market, now=None):
    """→ (다음 세션 전환 시각 ISO, 남은 초) — 2시간 안에 올 때만, 아니면 (None, None).
    한국: 프리 08:00 · 정규 개장 · 애프터 시작(+10분) · KRX 시간외 단일가(+30분).
    미국: 점검(20:00~21:00) → 21:00 야간장, 휴장 → 다음 거래일 전날 21:00 ET.
    일본 · 홍콩: 개장 · 점심 시작/끝 · 마감 · 마감 30분 뒤."""
    m = _market(market)
    now = _local(m, now)
    d, hm = now.date(), (now.hour, now.minute)

    def at(day, t, tz):
        return datetime(day.year, day.month, day.day, t[0], t[1], tzinfo=tz)

    target = None
    if m in LUNCH:
        nxt = next((t for t, _s in _asia_marks(m, d) if t > hm), None)
        target = at(d, nxt, TZ[m]) if nxt else None
    elif m == "KR":
        w = session_window("KR", d)
        if w is not None:
            a10, a30 = _add_min(w[1], 10), _add_min(w[1], 30)
            if w[0] == (9, 0) and hm < KR_PRE_OPEN:
                target = at(d, KR_PRE_OPEN, TZ["KR"])
            elif hm < w[0]:
                target = at(d, w[0], TZ["KR"])
            elif hm < a10:
                target = at(d, a10, TZ["KR"])
            elif hm < a30:
                target = at(d, a30, TZ["KR"])
    else:
        s = us_session(now)
        if s == "maintenance":
            target = at(d, US_NIGHT_OPEN, TZ["US"])
        elif s == "closed":
            nt = next_trading_day("US", d)
            target = at(nt - timedelta(days=1), US_NIGHT_OPEN, TZ["US"])
    if target is None:
        return (None, None)
    sec = (target - now).total_seconds()
    if sec <= 0 or sec > NEXT_SESSION_HORIZON:
        return (None, None)
    return (target.isoformat(), max(1, int(sec)))
