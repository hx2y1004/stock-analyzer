# -*- coding: utf-8 -*-
"""실적 주도주 · 조용한 소형주(장 마감 뒤, 그날까지의 자료만 넣음)와 미국 실적 급등주(장중 10시)의 계산. numpy 만 씀. 네트워크 · DB · 주문 없음.
연구 결과와 견줌: rules_research/alpha/site_answers.py (2021 · 2022~2026 의 모든 거래가 같음)

C = (날 × 종목) 종가. 마지막 줄이 오늘, 260줄 이상. 배당 · 분할 반영. 거래 없던 날은 앞 종가를 이어 쓰고, 상장 전은 nan"""
import numpy as np

# 미국 재무 태그. 앞에 있는 것부터 씀(회사마다 보고서 한 장 안의 올해 누적 · 작년 같은 누적)
REV_TAGS = ["RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet",
            "RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueGoodsNet"]
NI_TAGS = ["NetIncomeLoss", "ProfitLoss"]
REPORT_DAYS = 200                       # 접수일 다음 날부터 이 날수까지만 씀
CHECK = {"lead": 20, "small": 120}      # 점검 간격(거래일). 첫 점검은 시작일 바로 전 거래일 종가
EARN = dict(rank=1000, to20=2e7, rise=.10, slots=5, hold=20, form="8-K", item="2.02",
            since="16:00", signal="10:00", buy="10:01", wait_min=5, sell="15:55", half_sell="12:55")   # 뉴욕 시각. since 는 바로 전 거래일
KR_ETF_TABS = (1, 2)                    # 네이버 etfItemList 의 etfTabCode: 국내 시장지수 · 국내 업종/테마만
KR_ETF_DROP = "레버리지|인버스|2X|채권|혼합|커버드콜|선물|합성|TR$|배당커버|국채|머니마켓|금리"


def rank(x, ok, big_first=False):
    """ok 인 것끼리의 순위(1부터, 같은 값은 평균). 나머지는 nan"""
    x = np.asarray(x, float); ok = ok & np.isfinite(x); out = np.full(len(x), np.nan)
    _, inv, cnt = np.unique(-x[ok] if big_first else x[ok], return_inverse=True, return_counts=True)
    out[ok] = (np.cumsum(cnt) - (cnt - 1) / 2)[inv]
    return out


def pct(x, ok):
    r = rank(x, ok); n = np.isfinite(r).sum()
    return r / max(n, 1)


def growth(rev, rev_py, ni, ni_py, quarters, assets):
    """보고서 한 장 → (매출 증가율, 이익 개선). 매출 가속 = 이번 매출 증가율 - 바로 앞 보고서의 매출 증가율"""
    g = rev / rev_py - 1 if rev_py > 0 and rev >= 0 else np.nan
    return g, (ni - ni_py) * 4 / quarters / assets if quarters > 0 and assets > 0 else np.nan


def us_day(C, days, to20, cap, traded, rev_g, ni_up, rev_acc):
    """미국. 종목마다: days = 종가가 있던 날 수, to20 = 20일 평균 거래대금(달러), cap = 오늘 시총(달러), traded = 오늘 거래 있음,
    rev_g · ni_up · rev_acc = 쓸 수 있는 가장 최근 보고서의 성장 셋(없거나 200일이 지났으면 nan)
    반환: score(주력 순서, 큰 것부터. nan = 대상 아님), dip(급락 매수 신호), z(작은 것부터 삼), up5(급락 매수분을 팔 조건)"""
    C = np.asarray(C, float); c = C[-1]
    with np.errstate(all="ignore"):
        big = rank(np.where(to20 >= .001 * cap, cap, np.nan), np.ones(len(c), bool), True)    # 시총 순위는 거래대금 · 상장일 조건을 보기 전에 매김
        E = (days >= 252) & (to20 >= 5e6) & traded & (big <= 500)
        mom = C[-22] / C[-253] - 1
        m = pct(mom, E)
        g = pct(np.mean([pct(x, E) for x in (rev_g, ni_up, rev_acc)], 0), E)                  # 셋 가운데 하나라도 없으면 nan
        score = np.where(m > .7, g, np.nan)
        r = C[-60:] / C[-61:-1] - 1
        n = np.isfinite(r).sum(0)
        sd = np.where(n >= 40, np.sqrt(np.nansum((r - np.nansum(r, 0) / np.maximum(n, 1)) ** 2, 0) / np.maximum(n - 1, 1)), np.nan)
        z = (c / C[-6] - 1) / sd / 5 ** .5
        d = np.nan_to_num(np.diff(C[-61:], axis=0)); w = .5 ** np.arange(len(d))[::-1][:, None]
        up, dn = (np.maximum(d, 0) * w).sum(0), (np.maximum(-d, 0) * w).sum(0)
        rsi = 100 * up / np.maximum(up + dn, 1e-12)
        dip = E & (m >= .8) & (rsi < 10) & (z <= -1.5)
        up5 = c > C[-5:].mean(0)
    return dict(score=score, dip=dip, z=z, up5=up5, mom=mom, target=E)


def kr_day(C, days, to20, cap, traded, common):
    """한국. common = 보통주(코드 끝자리 0, 스팩 아님). 반환: 시총이 작은 순서의 종목 번호(1~40위까지만 씀)"""
    C = np.asarray(C, float)
    with np.errstate(all="ignore"):
        size = np.where(common & (cap >= 40e8) & (to20 <= .3 * cap), cap, np.nan)              # 이 조건을 먼저 보고 나서 하위 20% 를 잼
        ok = (days >= 252) & traded & (to20 >= 1e8) & (pct(size, np.ones(len(size), bool)) <= .2)
        r = C[-60:] / C[-61:-1] - 1
        n = np.isfinite(r).sum(0)
        sd = np.where(n >= 30, np.sqrt(np.nansum((r - np.nansum(r, 0) / np.maximum(n, 1)) ** 2, 0) / np.maximum(n - 1, 1)), np.nan)
        ok &= pct(sd, ok) <= 2 / 3
    j = np.flatnonzero(ok)
    return j[np.argsort(size[j], kind="stable")]


def earn_pick(rows, held=()):
    """미국 실적 급등주. 10시 분봉이 끝난 뒤 한 번 부름.
    rows = [(종목, 전 거래일 종가, 10시 분봉까지의 마지막 값, 개장부터 10시 분봉까지 거래대금, 20일 평균 거래대금, 전 거래일 시총 순위)]:
    바로 전 거래일 16시부터 오늘 10시 0분 59초까지 EARN["form"] 의 EARN["item"] 이 접수된 회사만. 정정 공시는 넣지 않음
    held = 이 규칙으로 지금 든 종목(오늘 팔 것도 넣음. 그 칸은 다음 거래일부터 씀). 반환: 살 종목(순서대로).
    한 칸 = 이 규칙 몫의 전날 금액 ÷ 5(현금이 모자라면 있는 만큼, 한 칸의 5% 도 안 되면 안 삼). 산 날에서 20거래일 뒤 마감 5분 앞에 팖"""
    ok = [(amt / to20, t) for t, prev, px, amt, to20, rk in rows if t not in held and prev > 0 and to20 >= EARN["to20"] and rk <= EARN["rank"] and px / prev - 1 >= EARN["rise"]]
    return [t for _, t in sorted(ok, key=lambda x: -x[0])][:max(EARN["slots"] - len(held), 0)]
