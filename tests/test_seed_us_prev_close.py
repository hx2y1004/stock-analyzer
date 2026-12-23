"""scripts/seed_us_prev_close.py — 미국 전일 종가 앵커 수동 입력 단위 테스트 (네트워크 없음, 임시 SQLite).

실행:  python -m pytest tests/test_seed_us_prev_close.py -q
"""
import importlib.util
import os
import re
import sys
from datetime import date

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import market.sector_map as SM
import services.ai_cache as ai_cache

_spec = importlib.util.spec_from_file_location("seed_us_prev_close", os.path.join(ROOT, "scripts", "seed_us_prev_close.py"))
SEED = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(SEED)

CLOSES = {"NVDA.O": 134.93, "JPM": 307.5, "BRKb": 584.17, "IONQ.K": 32.7}      # 네이버 코드 → 12/22 종가
TICKERS = ("NVDA", "JPM", "BRK-B", "IONQ")


@pytest.fixture
def env(monkeypatch, tmp_path):
    saved_d, saved_a, saved_m = dict(SM.D), dict(SM._PREV_ANCHOR), dict(SM._MEM)
    SM._PREV_ANCHOR.clear()
    for k in ("_app", "_db", "_Model", "_log"):
        monkeypatch.setattr(ai_cache, k, getattr(ai_cache, k))
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/t.db")
    monkeypatch.setattr(SM, "universe", lambda: {"US": {t: {} for t in TICKERS}})
    monkeypatch.setattr(SM, "_session_done", lambda m, d: d <= date(2026, 12, 22))
    monkeypatch.setattr(SEED.time, "sleep", lambda s: None)
    yield
    SM.D.clear(); SM.D.update(saved_d)
    SM._PREV_ANCHOR.clear(); SM._PREV_ANCHOR.update(saved_a)
    SM._MEM.clear(); SM._MEM.update(saved_m)


def naver(closes=CLOSES, calls=None):
    def get(url):
        code, ymd = re.search(r"/item/([^/]+)/day\?startDateTime=(\d{8})", url).groups()
        if calls is not None:
            calls.append(code)
        return [{"localDate": ymd, "closePrice": closes[code]}] if code in closes else []
    return get


def stored():
    return SEED._db_anchor()


def test_ticker_code_and_suffix_fallback():
    assert [SEED.naver_code(t) for t in ("NVDA", "BRK-B", "BF-B")] == ["NVDA", "BRKb", "BFb"]
    calls = []
    d = date(2026, 12, 22)
    assert SEED.fetch_close("IONQ", d, naver(calls=calls)) == 32.7 and calls == ["IONQ.O", "IONQ", "IONQ.K"]
    assert SEED.fetch_close("ZZZ", d, naver()) is None
    assert SEED.fetch_close("NVDA", d, lambda u: [{"localDate": "20261221", "closePrice": 141.44}]) is None      # 다른 날짜는 쓰지 않음


def test_retries_then_gives_up(monkeypatch):
    monkeypatch.setattr(SEED.time, "sleep", lambda s: None)
    n = []

    def flaky(url):
        n.append(url)
        if len(n) < 3:
            raise OSError("timeout")
        return [{"localDate": "20261222", "closePrice": 134.93}]
    assert SEED.fetch_close("NVDA", date(2026, 12, 22), flaky) == 134.93 and len(n) == 3

    def down(url):
        raise OSError("down")
    assert SEED.fetch_close("NVDA", date(2026, 12, 22), down) is None


def test_preview_then_apply_then_refuse(env, capsys):
    assert SEED.main(["2026-12-22"], get=naver()) == 0 and stored() == {}
    assert "미리보기" in capsys.readouterr().out
    assert SEED.main(["2026-12-22", "--apply"], get=naver()) == 0
    out = capsys.readouterr().out
    assert "저장 완료: 2026-12-22 · 4종목" in out and "재시작 없이" in out
    a = stored()
    assert a["date"] == "2026-12-22" and a["prices"] == {"NVDA": 134.93, "JPM": 307.5, "BRK-B": 584.17, "IONQ": 32.7}
    SM._PREV_ANCHOR.clear()
    assert SM._load_prev_close_anchor("US", "2026-12-23")["NVDA"] == 134.93          # 서버가 읽는 경로
    calls = []
    assert SEED.main(["2026-12-22", "--apply"], get=naver({"NVDA.O": 1.0}, calls)) == 1 and calls == []       # 이미 있음 → 조회도 안 함
    assert SEED.main(["2026-12-21", "--apply"], get=naver(calls=calls)) == 1 and stored()["prices"]["NVDA"] == 134.93


def test_older_anchor_is_replaced_and_asks_restart(env, capsys):
    SEED._make_app()
    SM._save_prev_close_anchor("US", "2026-12-21", [("NVDA", 141.44, "2026-12-21")])
    assert SEED.main(["2026-12-22", "--apply"], get=naver()) == 0
    assert "재시작하세요" in capsys.readouterr().out and stored()["date"] == "2026-12-22"


def test_bad_dates_and_low_coverage_do_not_write(env):
    for d in ("2026-12-25", "2026-12-20", "20261222", "2026-12-23"):                 # 휴장 · 일요일 · 형식 오류 · 아직 장중
        assert SEED.main([d, "--apply"], get=naver()) == 2
    assert SEED.main(["2026-12-22", "--apply"], get=naver({"NVDA.O": 134.93, "JPM": 307.5})) == 1       # 2/4
    assert stored() == {}


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
