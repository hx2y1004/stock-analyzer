# -*- coding: utf-8 -*-
"""실적 주도주 · 조용한 소형주의 장부. 표준 기능만 씀. 네트워크 · DB · 주문 없음.
날마다 ① after_close(장 마감 뒤 판단 → 다음 장 주문) ② split(주식 분할이 있으면) ③ at_open(시가로 팔기 → 사기) 순서로 부름.
값은 모두 그날의 실제 주가, 수량은 실제 주수, 돈은 원화. 미국은 fx 에 환율, 한국은 1"""


class Book:
    def __init__(s, cash, n, buy_cost, sell_cost):
        s.cash, s.n, s.bc, s.sc, s.eq = float(cash), n, buy_cost, sell_cost, float(cash)
        s.main, s.dips = {}, {}                    # 종목 → [주수, 마지막 종가, 산 날 번호]
        s.sell, s.dsell, s.buy, s.dip = set(), set(), [], []
        s.i, s.log = 0, []                         # i = 지난 거래일 수

    def _out(s, box, t, px, fx, why):
        q = box.pop(t)[0]; s.cash += q * px * fx * (1 - s.sc); s.log.append((s.i, "팔기", t, q, px, why))

    def _in(s, box, t, q, px, fx, why):
        s.cash -= q * px * fx * (1 + s.bc); box[t] = [q, px, s.i]; s.log.append((s.i, "사기", t, q, px, why))

    def split(s, t, ratio):
        """1주가 ratio 주로 나뉨. 단주를 현금으로 바꾸는 것은 부르는 쪽에서"""
        for b in (s.main, s.dips):
            if t in b: b[t][0] *= ratio; b[t][1] /= ratio

    def _mark(s, close, fx):
        for b in (s.main, s.dips):
            for t, p in b.items(): p[1] = close[t]
        s.eq = s.cash + sum(p[0] * p[1] * fx for b in (s.main, s.dips) for p in b.values())


class Lead(Book):
    """실적 주도주: 주력 10종목 + 남는 돈으로 급락 매수"""
    def __init__(s, cash=1e8, cost=.001): super().__init__(cash, 10, cost, cost)

    def after_close(s, close, ranked, dips, bad, up5, check, fx):
        """close[종목] = 오늘 종가(가진 종목과 ranked 는 꼭 있어야 함), ranked = 점수가 큰 순서의 종목 전부, dips = 급락 신호를 z 가 작은 순서로,
        bad = 실적이 꺾인 종목 집합(새 보고서가 나올 때까지 이어짐), up5 = 종가가 5일 평균 위인 종목 집합, check = 20거래일 점검일(첫날의 전날 포함)"""
        s._mark(close, fx); slot = s.eq / s.n
        s.sell |= {t for t in s.main if t in bad}
        s.dsell |= {t for t, p in s.dips.items() if t in up5 or s.i - p[2] + 1 >= 5}
        s.buy = []
        if check:                                  # 1주가 한 몫보다 비싼 종목과 실적이 꺾인 종목을 뺀 뒤 1~20위
            top = [t for t in ranked if close[t] * fx <= slot and t not in bad][:2 * s.n]
            s.sell |= {t for t in s.main if t not in top}; s.buy = [t for t in top if t not in s.main]
        s.dip = [(t, close[t]) for t in dips]; s.i += 1
        return dict(sell=sorted(s.sell | s.dsell), buy=s.buy, dip=[t for t, _ in s.dip], slot=slot)

    def at_open(s, px, fx, gone=None, split=None):
        """px[종목] = 오늘 시가(거래가 없으면 넣지 않음), gone = {상장폐지된 종목: 정리할 값}, split = {오늘 나뉜 종목: 비율}(급락 매수의 전날 종가를 맞추는 데만)"""
        gone, split = gone or {}, split or {}; free = lambda: max(s.cash / (1 + s.bc), 0); slot = s.eq / s.n
        for box, out, why in ((s.main, s.sell, "순위 밖 · 실적 꺾임"), (s.dips, s.dsell, "5일선 위 · 5일 지남")):
            for t in list(box):
                if t in gone: s._out(box, t, gone[t], fx, "상장폐지"); out.discard(t)
                elif t in out and t in px: s._out(box, t, px[t], fx, why); out.discard(t)
        for t in s.buy:
            if len(s.main) >= s.n: break
            if t not in px or slot < px[t] * fx or t in s.dips: continue
            want = min(slot, (free() + sum(p[0] * p[1] * fx for p in s.dips.values()) * (1 - 2 * s.bc)) / (s.n - len(s.main)))
            for x in sorted(s.dips, key=lambda x: s.dips[x][2]):          # 돈이 모자라면 급락 매수분을 먼저 산 것부터 팖
                if free() >= want - 1e-6: break
                if x in px: s._out(s.dips, x, px[x], fx, "주력 자리 만들기"); s.dsell.discard(x)
            q = int((min(want, free()) + 1e-6) // (px[t] * fx))
            if q > 0 and q * px[t] * fx <= free() + 1e-3: s._in(s.main, t, q, px[t], fx, "주력")
        s.buy = []
        for t, c in s.dip:
            if free() < slot * .5: break
            if t in s.main or t in s.dips or t not in px or px[t] > c / split.get(t, 1) * (1 + 1e-9): continue
            q = int(min(slot, free()) // (px[t] * fx))
            if q > 0: s._in(s.dips, t, q, px[t], fx, "급락")
        s.dip = []


class Small(Book):
    """조용한 소형주: 20종목, 120거래일마다. 비용은 왕복 0.80%(살 때 0.40%, 팔 때 0.40%). 하루 거래대금의 5% 까지 나눠 사고파는 것은 daily_limit 으로 부르는 쪽에서"""
    def __init__(s, cash=1e8, buy_cost=.004, sell_cost=.004): super().__init__(cash, 20, buy_cost, sell_cost)

    def after_close(s, close, ranked, check):
        s._mark(close, 1); s.buy = []
        if check: top = list(ranked[:2 * s.n]); s.sell = {t for t in s.main if t not in top}; s.buy = [t for t in top if t not in s.main]
        s.i += 1
        return dict(sell=sorted(s.sell), buy=s.buy, slot=s.eq / s.n)

    def at_open(s, px, no_buy=(), no_sell=(), gone=None):
        """no_buy = 시가가 상한가(+29% 이상)인 종목, no_sell = 시가가 하한가(-29% 이하)인 종목"""
        gone = gone or {}
        for t in list(s.main):
            if t in gone: s._out(s.main, t, gone[t], 1, "상장폐지"); s.sell.discard(t)
            elif t in s.sell and t in px and t not in no_sell: s._out(s.main, t, px[t], 1, "40위 밖"); s.sell.discard(t)
        for t in s.buy:
            if len(s.main) >= s.n: break
            if t not in px or t in no_buy: continue
            q = int(min(s.eq / s.n, max(s.cash, 0) / (1 + s.bc) / (s.n - len(s.main))) // px[t])
            if q > 0: s._in(s.main, t, q, px[t], 1, "시총 작은 순")
        s.buy = []


def daily_limit(left, to20, price, selling=False):
    """조용한 소형주를 하루에 사고팔 수 있는 주수: 20일 평균 거래대금의 5%. 팔 때는 적어도 1주. 못 채우면 다음 날 이어서(살 때는 20거래일까지, 팔 때는 다 팔 때까지)"""
    return min(left, max(int(to20 * .05 // price), int(selling)))
