"""계좌 미체결(BotPosition SKIPPED) 신호의 청산 알림 제외 (bot_engine._notify, A안) — 네트워크 · DB 없음.

실제 매수(OPEN · CLOSED) · 포지션 행 없음 · 진입 전 취소(CANCELLED · SKIPPED_GAP)는 기존대로 알림 대상.
실행:  python tests/test_unfilled_notify.py      (저장소 루트에서 · pytest 도 가능)
"""
import os
import sys
from types import SimpleNamespace as N

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import bots.bot_engine as be

passed = failed = 0


def check(cond, msg):
    global passed, failed
    if cond:
        passed += 1
        print("✓", msg)
    else:
        failed += 1
        print("✗", msg)


class _Col:
    """SQLAlchemy 컬럼 흉내: in_ · == 를 (필드, 연산, 값) 조건으로 기록."""
    def __init__(self, name):
        self.name = name

    def in_(self, vals):
        return (self.name, "in", set(vals))

    def __eq__(self, v):
        return (self.name, "eq", v)

    __hash__ = object.__hash__


def _match(row, conds):
    for f, op, v in conds:
        x = getattr(row, f)
        if (op == "in" and x not in v) or (op == "eq" and x != v):
            return False
    return True


class _Q:
    def __init__(self, rows, cols=None, conds=()):
        self.rows, self.cols, self.conds = rows, cols, list(conds)

    def with_entities(self, *cols):
        return _Q(self.rows, [c.name for c in cols], self.conds)

    def filter(self, *conds):
        return _Q(self.rows, self.cols, self.conds + list(conds))

    def all(self):
        out = [r for r in self.rows if _match(r, self.conds)]
        return [tuple(getattr(r, c) for c in self.cols) for r in out] if self.cols else out


def _model(rows, fields):
    m = N(query=_Q(rows))
    for f in fields:
        setattr(m, f, _Col(f))
    return m


SIGS = [N(id=1, status="STOP_LOSS"), N(id=2, status="TARGET_HIT"), N(id=3, status="STOP_LOSS"), N(id=4, status="TARGET_HIT"),
        N(id=5, status="CANCELLED"), N(id=6, status="SKIPPED_GAP"), N(id=7, status="TRAILING_STOP"), N(id=8, status="ACTIVE")]
POS = [N(signal_id=1, status="SKIPPED"), N(signal_id=2, status="SKIPPED"), N(signal_id=3, status="OPEN"),
       N(signal_id=4, status="CLOSED"), N(signal_id=5, status="SKIPPED"), N(signal_id=6, status="SKIPPED")]   # 7 · 8 은 포지션 행 없음

sent = {}


def _fn(new, closed):
    sent["ids"] = sorted(s.id for s in closed)
    return len(closed)


be.D.update(AiSignal=_model(SIGS, ["id", "status"]), BotPosition=_model(POS, ["signal_id", "status"]), notify=_fn)
be._notify([], [s.id for s in SIGS])
ids = set(sent["ids"])
check(1 not in ids and 2 not in ids, "SKIPPED 포지션 신호의 STOP_LOSS · TARGET_HIT 청산 알림 제외")
check({3, 4} <= ids, "OPEN · CLOSED 포지션 신호는 청산 알림 유지")
check({5, 6} <= ids, "CANCELLED · SKIPPED_GAP(진입 전 취소)는 포지션이 SKIPPED 여도 알림 유지")
check(7 in ids, "포지션 행이 없는 신호(TRAILING_STOP)는 알림 유지")
check(8 not in ids, "진행 중(ACTIVE)은 원래대로 대상 아님")

be.D.pop("BotPosition")
be._notify([], [s.id for s in SIGS])
check(set(sent["ids"]) == {1, 2, 3, 4, 5, 6, 7}, "BotPosition 모델이 없으면 기존 동작 그대로")


def test_all_checks_passed():
    assert failed == 0, f"{failed} checks failed (위 ✗ 출력 참고)"


if __name__ == "__main__":
    print(f"\n{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
