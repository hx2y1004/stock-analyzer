"""sa-v276 홈 섹터맵 아래 문구 한 줄 맞춤 (네트워크 없음).

실행:  python -m pytest tests/test_sector_hint_sa276.py -q
"""
import json
import os
import re
import shutil
import subprocess

import pytest
from asset_ver import sw_ver, ver

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(*p):
    with open(os.path.join(ROOT, *p), encoding="utf-8") as f:
        return f.read()


def _func(name):
    return re.search(r"^function " + name + r"\(.*?^\}", _read("static", "js", "main.js"), re.S | re.M).group(0)


# 글자 수 대신 조각마다 폭(px)을 주고, 숨기지 않은 조각의 합을 한 줄 폭으로 본다
JS = r"""
const run = (box) => {
  const parts = [[1, 259], [2, 109], [3, 46], [4, 30], [5, 68], [0, 100]].map(([d, w]) => ({ d, w, hidden: false }));
  const width = () => parts.reduce((a, p) => a + (p.hidden ? 0 : p.w), 0);
  globalThis.document = { createRange: () => ({ selectNodeContents() {}, getBoundingClientRect: () => ({ width: width() }) }) };
  const hint = { clientWidth: box, style: { whiteSpace: '' }, querySelectorAll: (q) => parts.filter((p) => p.d === +q.match(/\d/)[0]) };
  _fitHint(hint);
  return [parts.filter((p) => p.hidden).map((p) => p.d), hint.style.whiteSpace];
};
console.log(JSON.stringify([700, 612, 300, 244, 198, 168, 50, 0].map(run)));
"""


def test_drops_least_important_first_until_one_line():
    node = shutil.which("node")
    if not node:
        pytest.skip("node 없음")
    r = subprocess.run([node, "-e", _func("_fitHint") + JS], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-1500:]
    out = json.loads(r.stdout)
    assert [x[0] for x in out] == [[], [1], [1, 2], [1, 2, 3], [1, 2, 3, 4], [1, 2, 3, 4, 5], [1, 2, 3, 4, 5], []]   # 폭 0(숨은 화면)은 건드리지 않음
    assert {x[1] for x in out} == {""}                                   # 다 빼도 넘치면 잘리지 않고 줄바꿈


def test_time_and_counts_are_never_dropped_on_sector_views():
    s = _func("_sectorHint")
    dropped = "".join(re.findall(r'<span[^>]*data-drop="\d"[^>]*>.*?</span>', s))
    assert "종목 시총가중" in dropped and "클릭하면" in dropped
    assert "basis" not in dropped and "advancing_count" not in dropped and "declining_count" not in dropped
    assert "_fitHint(hint);" in s and "hint.title" in s
    t = _func("_themeHint")
    assert "_fitHint(hint);" in t and "hint.title" in t


def test_versions():
    assert sw_ver(_read("static", "service-worker.js")) >= 305
    assert ver(_read("templates", "index.html"), "main.js") >= 187
