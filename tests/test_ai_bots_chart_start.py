"""/api/ai-bots/chart — 시작일이 v2 리셋 후 실제 스냅샷 최초일인지 (sa-v203, 네트워크 · DB 쓰기 없음).

User.created_at 이 3개월 전(v1 생성일)이고 AssetSnapshot 이 2026-12-07 부터 시작할 때
7D · 30D · ALL 모두 start = 2026-12-07, 봇 · KOSPI · S&P 500 이 그날 0% 에서 출발하는지 확인한다.
실행:  python tests/test_ai_bots_chart_start.py      (저장소 루트에서 · pytest 도 가능)
"""
import os
import sys
from datetime import date, datetime as _dt, timedelta
from types import SimpleNamespace as NS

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

TODAY = date(2026, 12, 10)
RESET = date(2026, 12, 7)
OLD = _dt(2026, 9, 1, 9, 0)                       # v1 생성일 (리셋 뒤에도 그대로 남은 created_at)


class _FixedDT(_dt):
    @classmethod
    def now(cls, tz=None):
        return _dt(TODAY.year, TODAY.month, TODAY.day, 20, 0, tzinfo=tz)


# 봇 2개: A 는 리셋일부터 스냅샷, B 는 하루 늦게 시작 (first 에 init 을 채워 같이 출발해야 함)
USERS = {"bot_a": NS(id=9001, created_at=OLD, initial_capital=100_000_000),
         "bot_b": NS(id=9002, created_at=OLD, initial_capital=100_000_000)}
SNAPS = {9001: [NS(date=RESET, total_assets_krw=100_000_000), NS(date=RESET + timedelta(days=1), total_assets_krw=101_000_000),
                NS(date=RESET + timedelta(days=2), total_assets_krw=102_000_000)],
         9002: [NS(date=RESET + timedelta(days=1), total_assets_krw=99_000_000)]}
LIVE = {9001: 103_000_000, 9002: 98_000_000}


class _Q:
    def __init__(self, uid=None):
        self.uid = uid

    def filter_by(self, user_id=None, **_):
        return _Q(user_id)

    def order_by(self, *_):
        return self

    def all(self):
        return sorted(SNAPS.get(self.uid, []), key=lambda s: s.date)


def _hist(sym, lookback_days=30):
    # 리셋 전 구간에 큰 등락(+10%)을 넣는다 → 예전 created_at 기준이면 지수만 크게 누적된다
    pts, px, d = [], 100.0, TODAY - timedelta(days=lookback_days + 5)
    while d <= TODAY:
        if d.weekday() < 5:
            px = px * (1.01 if d < RESET else 1.002)
            pts.append({"date": d.isoformat(), "close": round(px, 4)})
        d += timedelta(days=1)
    return pts


orig = {k: getattr(A, k) for k in ("datetime", "_live_strategies", "AssetSnapshot", "_bot_account",
                                   "_get_usd_krw_rate", "_fetch_benchmark_history")}
orig_users = A.bot_trader.bot_users
try:
    A.datetime = _FixedDT
    A._live_strategies = lambda: [NS(key=k, name=k) for k in USERS]
    A.AssetSnapshot = NS(query=_Q(), date=None)
    A._bot_account = lambda u, fx: {"total_krw": LIVE[u.id]}
    A._get_usd_krw_rate = lambda: 1400.0
    A._fetch_benchmark_history = _hist
    A.bot_trader.bot_users = lambda: USERS

    with A.app.app_context(), A.app.test_client() as c:
        for period in ("7D", "30D", "ALL"):
            j = c.get(f"/api/ai-bots/chart?period={period}").get_json() or {}
            check(j.get("start") == RESET.isoformat(), f"[{period}] start = 리셋일 {RESET} (created_at {OLD.date()} 아님) → {j.get('start')}")
            ser = {s["key"]: s for s in j.get("series", [])}
            for k in ("bot_a", "bot_b", "KOSPI", "S&P 500"):
                d = (ser.get(k) or {}).get("data") or []
                ok = bool(d) and d[0]["date"] == RESET.isoformat() and d[0]["return_pct"] == 0.0
                early = [p for p in d if p["date"] < RESET.isoformat()]
                check(ok and not early, f"[{period}] {k}: {RESET} 0% 에서 출발 · 리셋 전 점 없음 (첫 점 {d[0] if d else None})")
            bb = ser["bot_b"]["data"]
            check(bb[-1]["return_pct"] == -2.0, f"[{period}] 늦게 시작한 봇도 리셋일 init 기준 (마지막 {bb[-1]['return_pct']}%)")
            kp = ser["KOSPI"]["data"]
            check(abs(kp[-1]["return_pct"]) < 2.0, f"[{period}] KOSPI 리셋 전 +10% 구간 누적 없음 (마지막 {kp[-1]['return_pct']}%)")

        # 리셋일이 주말(토)이면: 직전 금요일 종가가 기준, 첫 점은 리셋일 0% (filled), X축은 리셋일 이전으로 안 늘어남
        sat = date(2026, 12, 5)
        SNAPS[9001] = [NS(date=sat, total_assets_krw=100_000_000)] + SNAPS[9001]
        j = c.get("/api/ai-bots/chart?period=ALL").get_json() or {}
        ser = {s["key"]: s for s in j.get("series", [])}
        check(j.get("start") == sat.isoformat(), f"[주말 리셋] start = {sat}")
        for k in ("KOSPI", "S&P 500"):
            d = ser[k]["data"]
            check(d[0] == {"date": sat.isoformat(), "return_pct": 0.0} and all(p["date"] >= sat.isoformat() for p in d),
                  f"[주말 리셋] {k}: 첫 점 {sat} 0% · 이전 날짜 없음 ({d[0]})")
finally:
    for k, v in orig.items():
        setattr(A, k, v)
    A.bot_trader.bot_users = orig_users

print(f"\n{passed} passed, {failed} failed")


def test_main():
    assert failed == 0


if __name__ == "__main__":
    sys.exit(1 if failed else 0)
