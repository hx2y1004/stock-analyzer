"""미국 섹터맵 전일 종가 앵커 수동 입력 — Yahoo 일봉에 그날 봉이 비었는데 앵커도 없을 때 1번 실행한다.

    python scripts/seed_us_prev_close.py 2026-12-22            # 미리보기 (DB 에 쓰지 않음)
    python scripts/seed_us_prev_close.py 2026-12-22 --apply    # ai_cache 의 sectormap:prev_close:US 에 저장

· 종가는 네이버 증권 해외 종목 일봉에서 받는다 (약 570종목 · 30초 안팎).
· 저장 규칙은 market/sector_map.py 와 같다: 같은 날짜나 더 최신 앵커가 있으면 넣지 않는다.
· 유니버스의 90% 이상 받지 못하면 저장하지 않는다 (일부만 채운 앵커 방지).
· app 을 import 하지 않는다 (운영 중 스케줄러 · 봇 스레드가 이 프로세스에서 또 뜨지 않게) — DATABASE_URL 로 직접 연결.
"""
import argparse
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import market.market_hours as market_hours
import market.sector_map as SM

MIN_COVERAGE = 0.9
SUFFIXES = (".O", "", ".K")          # 네이버 해외 종목 코드: 나스닥 .O · NYSE 없음(NYSE Arca · 4글자 등은 .K)


def naver_code(ticker):
    """BRK-B → BRKb (네이버는 주식 종류를 소문자로 붙인다)."""
    a, _, b = ticker.partition("-")
    return a + b.lower()


def fetch_close(ticker, day, get):
    """네이버 일봉에서 day 의 종가. 없으면 None. get(url) → 응답 JSON (실패하면 예외)."""
    ymd = day.strftime("%Y%m%d")
    for suf in SUFFIXES:
        url = (f"https://api.stock.naver.com/chart/foreign/item/{naver_code(ticker)}{suf}/day"
               f"?startDateTime={ymd}0000&endDateTime={ymd}2359")
        for attempt in range(3):
            try:
                rows = get(url)
                break
            except Exception:
                rows = []
                time.sleep(0.5 * (attempt + 1))
        for r in rows if isinstance(rows, list) else []:
            px = SM._num(r.get("closePrice"))
            if r.get("localDate") == ymd and px and px > 0:
                return px
    return None


def fetch_closes(tickers, day, get=None, workers=8):
    if get is None:
        import requests
        s = requests.Session()
        s.headers.update(SM.H)

        def get(url):
            r = s.get(url, timeout=6)
            r.raise_for_status()
            return r.json()
    with ThreadPoolExecutor(workers) as ex:
        got = list(ex.map(lambda t: fetch_close(t, day, get), tickers))
    return {t: px for t, px in zip(tickers, got) if px}


def _make_app():
    """app.py 없이 DB 와 ai_cache 만 연결한 최소 Flask 앱."""
    from flask import Flask
    import models
    import services.ai_cache as ai_cache
    url = os.environ.get("DATABASE_URL", "sqlite:///portfolio.db")
    if url.startswith("postgres://"):
        url = url.replace("postgres://", "postgresql://", 1)
    app = Flask("app", root_path=ROOT, instance_path=os.path.join(ROOT, "instance"))
    app.config.update(SQLALCHEMY_DATABASE_URI=url, SQLALCHEMY_TRACK_MODIFICATIONS=False)
    models.db.init_app(app)
    with app.app_context():
        models.AiCache.__table__.create(models.db.engine, checkfirst=True)
    ai_cache.init(app, models.db, models.AiCache, app.logger)
    SM.init({"app": app, "ai_cache": ai_cache})
    return "PostgreSQL" if url.startswith("postgresql") else "SQLite (로컬 파일)"


def _db_anchor():
    """메모리를 비우고 DB 에 저장된 앵커를 다시 읽는다."""
    SM._PREV_ANCHOR.clear()
    return SM._get_prev_anchor_raw("US") or {}


def main(argv=None, get=None):
    ap = argparse.ArgumentParser(prog="python scripts/seed_us_prev_close.py")
    ap.add_argument("date", help="종가를 채울 미국 거래일 (YYYY-MM-DD)")
    ap.add_argument("--apply", action="store_true", help="DB 에 저장 (없으면 미리보기)")
    args = ap.parse_args(argv)
    try:
        from dotenv import load_dotenv
        load_dotenv(os.path.join(ROOT, ".env"))
    except Exception:
        pass
    day = SM._to_date(args.date)
    if day is None or not market_hours.is_trading_day("US", day):
        print(f"중단: {args.date} 은(는) 미국 거래일이 아닙니다.")
        return 2
    if not SM._session_done("US", day):
        print(f"중단: {day} 미국장이 아직 마감되지 않았습니다.")
        return 2
    print("DB:", _make_app())
    old = _db_anchor()
    print("지금 저장된 앵커:", f"{old['date']} · {len(old.get('prices') or {})}종목" if old.get("date") else "없음")
    if old.get("date") and old["date"] >= str(day):
        print("중단: 같은 날짜나 더 최신 앵커가 이미 있어 넣을 필요가 없습니다.")
        return 1

    tickers = list(SM.universe()["US"])
    t0 = time.time()
    prices = fetch_closes(tickers, day, get)
    missing = [t for t in tickers if t not in prices]
    print(f"네이버 {day} 종가: {len(prices)}/{len(tickers)}종목 ({time.time() - t0:.0f}초) · 예: "
          + " · ".join(f"{t} {prices[t]}" for t in ("NVDA", "AAPL", "JPM") if t in prices))
    if missing:
        print(f"못 받은 {len(missing)}종목:", ", ".join(missing[:20]) + (" …" if len(missing) > 20 else ""))
    if len(prices) < len(tickers) * MIN_COVERAGE:
        print(f"중단: {MIN_COVERAGE:.0%} 미만이라 저장하지 않습니다. 잠시 뒤 다시 실행해 주세요.")
        return 1
    if not args.apply:
        print("미리보기만 했습니다. 저장하려면 끝에 --apply 를 붙여 다시 실행하세요.")
        return 0

    SM._save_prev_close_anchor("US", day, [(t, px, day) for t, px in prices.items()])
    new = _db_anchor()
    if new.get("date") != str(day) or len(new.get("prices") or {}) != len(prices):
        print("실패: DB 에 저장되지 않았습니다 (위 로그 확인).")
        return 1
    print(f"저장 완료: {day} · {len(prices)}종목 (DB 에서 다시 읽어 확인)")
    if old.get("date"):
        print("예전 앵커가 서버 메모리에 남아 있을 수 있으니 서버를 재시작하세요.")
    else:
        print("서버 재시작 없이 다음 갱신(미국 정규장 매시 7 · 22 · 37 · 52분, 마감 뒤 20분)부터 반영됩니다.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
