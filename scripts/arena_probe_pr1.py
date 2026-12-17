"""AI 아레나 PR 1 실측 프로브 — 읽기 전용 (주문 · 쓰기 없음). 결과를 JSON 한 덩어리로 출력.

  1. 토스 국내 get_prices 응답의 timestamp 필드 유무 · 실제 신선도(초)
  2. 토스 환율 vs 네이버 FX_USDKRW 괴리(%)
  3. 한투 REST 실제 초당 처리 한도 (1초 버스트 1회, 기본 12건 · 최대 18건 — 실전 키 20건/초 안)
  4. 한투 국내 현재가(FHKST01010100) 응답의 상한가 · 하한가 필드명과 값
  5. 한투 주식기본조회(CTPF1002R) cptt_trad_tr_psbl_yn · ETF 유형/배수 필드명 · 포맷

실행 (저장소 루트):
  python scripts/arena_probe_pr1.py                    # 전부
  python scripts/arena_probe_pr1.py --only 3,4,5       # 한투만 (2번 VM — 토스는 허용 IP 인 1번 VM 에서만 됨)
  python scripts/arena_probe_pr1.py --burst 15
환경변수: TOSS_CLIENT_ID · TOSS_CLIENT_SECRET (1·2번), KIS_QUOTE_APP_KEY · KIS_QUOTE_APP_SECRET (3~5번).
키 · 토큰 · approval_key 는 출력하지 않는다. 한투 토큰은 arena_worker 와 같은 파일 캐시(0600)를 써서 1분 1회 발급 제한을 지킨다.
"""
import argparse
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

NAVER_FX_URL = "https://m.stock.naver.com/front-api/marketIndex/productDetail?category=exchange&reutersCode=FX_USDKRW"
KR_SAMPLES = ["005930", "000660", "035720"]
ETF_SAMPLES = {"122630": "KODEX 레버리지", "252670": "KODEX 200선물인버스2X", "069500": "KODEX 200",
               "005930": "삼성전자(일반주)"}
BURST_MAX = 18


def _parse_ts(v):
    if v in (None, ""):
        return None
    try:
        x = float(v)
        return x / 1000.0 if x > 1e11 else x
    except (TypeError, ValueError):
        pass
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def probe_toss_prices():
    from services import toss_api
    if not toss_api.is_enabled():
        return {"skipped": "TOSS_CLIENT_ID/SECRET 없음"}
    h = toss_api._headers()
    if not h:
        return {"error": "토스 토큰 발급 실패 (허용 IP 밖일 수 있음)"}
    syms = ",".join(toss_api.to_toss_symbol(t) for t in ("005930.KS", "000660.KS"))
    t0 = time.time()
    r = toss_api._req("GET", f"{toss_api._BASE}/api/v1/prices", params={"symbols": syms}, headers=h, timeout=8)
    now = time.time()
    out = {"http": r.status_code, "latency_ms": round((now - t0) * 1000)}
    if r.status_code != 200:
        return out
    items = toss_api._extract_list(r.json())
    rows = []
    for p in items[:5]:
        ts_keys = [k for k in p if "time" in k.lower() or "date" in k.lower()]
        ts = _parse_ts(p.get("timestamp"))
        rows.append({"symbol": p.get("symbol"), "keys": sorted(p.keys()), "timestamp_present": "timestamp" in p,
                     "timestamp_raw": p.get("timestamp"), "time_like_keys": {k: p.get(k) for k in ts_keys},
                     "freshness_sec": round(now - ts, 1) if ts else None})
    out["items"] = rows
    return out


def probe_fx_gap():
    import requests
    from services import toss_api
    toss = toss_api.get_exchange_rate() if toss_api.is_enabled() else None
    naver = None
    try:
        r = requests.get(NAVER_FX_URL, headers={"User-Agent": "Mozilla/5.0"}, timeout=5)
        res = (r.json() or {}).get("result") or {}
        naver = float(str(res.get("closePrice") or "").replace(",", "")) or None
    except Exception as e:
        naver_err = type(e).__name__
    else:
        naver_err = None
    gap = round((toss - naver) / naver * 100, 4) if (toss and naver) else None
    return {"toss_usdkrw": toss, "naver_usdkrw": naver, "gap_pct": gap, "naver_error": naver_err,
            "toss_skipped": None if toss_api.is_enabled() else "TOSS 키 없음",
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}


def _kis():
    from arena_worker import config as cfgmod
    from arena_worker.brokers import kis_quote as kq
    cfg = cfgmod.load()
    if not cfg.kis_enabled:
        return None, None
    return kq.KisQuoteClient(cfg), kq


def probe_kis_burst(n):
    k, kq = _kis()
    if k is None:
        return {"skipped": "KIS_QUOTE_APP_KEY/SECRET 없음"}
    n = max(1, min(int(n), BURST_MAX))
    k.access_token()                                   # 토큰은 버스트 밖에서 미리 (발급 1분 1회)

    def one(i):
        t0 = time.time()
        try:
            k.inquire_price(KR_SAMPLES[i % len(KR_SAMPLES)])
            return {"ok": True, "t": t0}
        except kq.KisError as e:
            msg = str(e)
            return {"ok": False, "t": t0, "rate_limited": "EGW00201" in msg, "err": msg[:80]}
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=n) as ex:
        res = list(ex.map(one, range(n)))
    el = time.time() - t0
    ok = sum(1 for r in res if r["ok"])
    rl = sum(1 for r in res if r.get("rate_limited"))
    return {"requested": n, "ok": ok, "rate_limited": rl, "other_errors": n - ok - rl,
            "elapsed_sec": round(el, 3), "ok_per_sec": round(ok / el, 1) if el else None,
            "errors": sorted({r["err"] for r in res if not r["ok"]})[:5],
            "note": "rate_limited > 0 이면 이 버스트 크기가 한도를 넘음 — 작업자 예산(6+10/초)은 그 아래로 유지"}


def probe_kis_limits():
    k, kq = _kis()
    if k is None:
        return {"skipped": "KIS_QUOTE_APP_KEY/SECRET 없음"}
    out = {}
    for code in ("005930", "122630"):
        try:
            p = k.inquire_price(code)
            out[code] = {"limit_fields": {kk: p.get(kk) for kk in p if any(s in kk for s in ("mxpr", "llam", "hgpr", "lwpr"))},
                         "stck_prpr": p.get("stck_prpr"), "stck_sdpr": p.get("stck_sdpr"),
                         "all_keys": sorted(p.keys())}
        except Exception as e:
            out[code] = {"error": str(e)[:120]}
        time.sleep(0.2)
    out["queried_at_kst"] = datetime.now(kq.KST).strftime("%Y-%m-%d %H:%M:%S")
    return out


def probe_kis_stock_info():
    k, kq = _kis()
    if k is None:
        return {"skipped": "KIS_QUOTE_APP_KEY/SECRET 없음"}
    keys = ("cptt_trad_tr_psbl_yn", "nxt_tr_stop_yn", "etf_dvsn_cd", "etf_type_cd", "etf_txtn_type_cd",
            "etf_chas_erng_rt_dbnb", "etf_etn_ivst_heed_item_yn", "prdt_abrv_name", "stck_kind_cd", "tr_stop_yn")
    out = {}
    for code, label in ETF_SAMPLES.items():
        try:
            o = k.stock_info(code)
            sel = {kk: o.get(kk) for kk in keys}
            out[code] = {"label": label, "fields": sel,
                         "etf_like_keys": sorted(kk for kk in o if "etf" in kk or "nxt" in kk or "cptt" in kk),
                         "classify": list(kq.classify_leverage(o.get("prdt_abrv_name") or label, o))}
        except Exception as e:
            out[code] = {"label": label, "error": str(e)[:120]}
        time.sleep(0.2)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--only", default="1,2,3,4,5")
    ap.add_argument("--burst", type=int, default=12)
    a = ap.parse_args(argv)
    want = {s.strip() for s in a.only.split(",") if s.strip()}
    steps = [("1_toss_prices_timestamp", probe_toss_prices), ("2_fx_toss_vs_naver", probe_fx_gap),
             ("3_kis_rest_burst", lambda: probe_kis_burst(a.burst)), ("4_kis_price_limits", probe_kis_limits),
             ("5_kis_ctpf1002r", probe_kis_stock_info)]
    out = {"probe": "arena_pr1", "run_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    for name, fn in steps:
        if name.split("_", 1)[0] not in want:
            continue
        try:
            out[name] = fn()
        except Exception as e:
            out[name] = {"error": f"{type(e).__name__}: {str(e)[:120]}"}
    print(json.dumps(out, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
