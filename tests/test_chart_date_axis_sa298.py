"""sa-v298 차트 날짜 축 (네트워크 없음): 달이 듬성듬성 빠지지 않고 고른 간격(매달 · 2 · 3 · 4 · 6개월 · 1년 …)으로 나오는지.

chart.js 를 가짜 LightweightCharts 위에서 node 로 실행하고, 라이브러리(4.1.3)가 날짜 글자를 고르는 규칙을 그대로 옮겨 실제 거래일로 확인한다.
실행:  python -m pytest tests/test_chart_date_axis_sa298.py -q
"""
import datetime as dt
import json
import os
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_chart_live_sa273 import STUB, _read  # noqa: E402

RUN = r"""
const opts = {}, mk = LightweightCharts.createChart;
let px = 4, font = 12, made = null, moved = null;
LightweightCharts.createChart = (el, o) => {
  if (!made) made = o.timeScale;
  const c = mk(el, o), t = c.timeScale(), apply = t.applyOptions;
  t.options = () => ({ barSpacing: px }); c.options = () => ({ height: 400, layout: { fontSize: font } });
  t.subscribeVisibleLogicalRangeChange = (f) => { moved = f; };
  t.applyOptions = (x) => { Object.assign(opts, x); return apply && apply.call(t, x); };
  return c;
};
// 라이브러리 규칙: 무게(연 70 · 월 60 · 일 50)가 큰 것부터, 이미 놓인 글자와 ceil(자리 폭 ÷ 봉 폭)봉 이상 떨어진 것만
function labels(dates) {
  const need = Math.ceil(5 * (font + 4) / 8 * opts.tickMarkMaxCharacterLength / px);
  const w = dates.map((d, i) => (!i ? 0 : d.slice(0, 4) !== dates[i - 1].slice(0, 4) ? 70 : d.slice(0, 7) !== dates[i - 1].slice(0, 7) ? 60 : 50));
  let put = [];
  for (const k of [70, 60, 50]) {
    const old = put; put = []; let r = 0, left = -Infinity, right = Infinity;
    w.forEach((x, i) => {
      if (x !== k) return;
      while (r < old.length) { if (old[r] < i) { put.push(old[r]); left = old[r++]; right = Infinity; } else { right = old[r]; break; } }
      if (right - i >= need && i - left >= need) { put.push(i); left = i; }
    });
    put.push(...old.slice(r));
  }
  return put.map((i) => [i, dates[i], made.tickMarkFormatter(dates[i], { 70: 0, 60: 1, 50: 2 }[w[i]], 'ko-KR') === '' ? '' : { 70: 'Y', 60: 'M', 50: 'D' }[w[i]]]).filter((x) => x[2]);
}
const out = [];
for (const [iv, dates] of Object.entries(IN)) {
  const f = (v) => dates.map(() => v), z = f(1);
  currentInterval = iv.split(' ')[0]; window._lastStock = { ticker: 'NVDA', currency: 'USD' };
  renderCharts({ dates, open: z, high: z, low: z, close: z, volume: z, ma5: [], ma20: [], ma60: [], ma120: [], bb_upper: [], bb_mid: [], bb_lower: [], rsi: z, macd: z, macd_signal: z, macd_hist: z });
  for (font of [11, 12]) for (px = 0.05; px < 30; px *= 1.07) { moved({ from: 0, to: 100 }); out.push([iv, font, px, labels(dates)]); }
}
console.log(JSON.stringify(out));
"""


def _dates():
    from market.market_hours import is_trading_day
    days = [dt.date(2025, 1, 1) + dt.timedelta(i) for i in range(365 * 3)]
    out = {f"1d {m}": [str(d) for d in days if is_trading_day(m, d)] for m in ("KR", "US")}
    weeks = [dt.date(2015, 1, 2) + dt.timedelta(7 * i) for i in range(620)]
    out["1wk 금요일"] = [str(d) for d in weeks]
    out["1wk 월요일"] = [str(d - dt.timedelta(4)) for d in weeks]
    out["1mo"] = [f"{y}-{m:02d}-01" for y in range(1990, 2027) for m in range(1, 13)]
    return out


@pytest.mark.skipif(not shutil.which("node"), reason="node 없음")
def test_even_months():
    dates = _dates()
    src = "const IN = " + json.dumps(dates) + ";\n"
    p = subprocess.run(["node", "-"], input=STUB + src + _read("static", "js", "chart.js") + RUN, capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert p.returncode == 0, p.stderr[-1500:]
    seen = {}
    for iv, font, px, labels in json.loads(p.stdout):
        kinds = {k for *_, k in labels}
        first = next(n for n, x in enumerate(labels) if x[2] == "Y")    # 자료가 시작된 해는 첫 달이 1월이 아니라 간격이 다를 수 있음
        ym = [int(d[:4]) * 12 + int(d[5:7]) for _, d, k in labels[first:] if k != "D"]
        steps = {b - a for a, b in zip(ym, ym[1:])}
        assert len(steps) <= 1, (iv, font, px, labels[:12])            # 달 사이 간격은 하나뿐
        step = steps.pop() if steps else None
        assert step in (None, 1, 2, 3, 4, 6, 12, 24, 60, 120, 240, 600), (iv, px, step)
        if "D" in kinds:                                               # 날짜 글자는 매달이 다 나올 때만
            assert step == 1, (iv, px, labels[:8])
        # 글자끼리 안 겹침: 글자 폭은 '2027년' 약 3.4 · '12월' 약 2.2 글자 크기
        width = {"Y": 3.4, "M": 2.2, "D": 2.2}
        for (i, _, a), (j, _, b) in zip(labels, labels[1:]):
            assert (j - i) * px >= (width[a] + width[b]) / 2 * font, (iv, font, px, labels[:8])
        seen.setdefault(iv, []).append((font, px, step))
    # 사용자가 본 배율(6개월을 약 580px 에 그려 한 봉 약 4px)에서는 매달
    assert all(step == 1 for iv in ("1d KR", "1d US") for font, px, step in seen[iv] if 2.2 <= px <= 8)
    assert {1, 2, 3, 4, 6, 12} <= {s for *_, s in seen["1d KR"]}


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
