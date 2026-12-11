"""按题限时的纯函数（焚决 25 第 3.2 节、第 4 节的离线量法）。工作对象怎么认（focus_of）的测试在 test_carry。"""

from __future__ import annotations

from paoding_adapter import focusbox as fb
from paoding_adapter.focusbox import Step

P = {"pass_share": 0.35, "item_min_s": 300, "item_cap_s": 1800}
MIN = 60_000


def cmd(focus: str | None, start_min: float, end_min: float | None = None) -> Step:
    end = start_min + 0.5 if end_min is None else end_min
    return Step(focus=focus, start=int(start_min * MIN), end=int(end * MIN))


def note(fresh: int = 0) -> Step:
    return Step(note=True, fresh=fresh)


def test_box_is_a_share_of_time_to_close_clamped() -> None:
    assert fb.box_s(10_000, P) == 1800  # 10000 × 0.35 = 3500，夹到上限
    assert fb.box_s(2_000, P) == 700
    assert fb.box_s(500, P) == 300  # 175 抬到下限
    assert fb.box_s(299, P) is None  # 离收尾不到下限：不提醒


def test_says_once_the_run_is_over_the_box_and_quiet() -> None:
    steps = [cmd("a:1", 0), *[cmd("a:1", m) for m in range(1, 13)]]
    run = fb.current(steps)
    assert run is not None and run.focus == "a:1" and run.since == 0 and run.now == int(12.5 * MIN)
    n = fb.due(run, 600, [])
    assert n is not None and (n.run_s, n.box_s, n.quiet_s, n.nth) == (750, 600, 750, 1)
    assert fb.due(run, 900, []) is None  # 还没到时限


def test_fresh_confirmations_hold_it_back() -> None:
    """正在出结果的不打断：最近半个时限里记过新的已确认事实就不说。没核过的（fresh 0）不算。"""
    steps = [cmd("a:1", m) for m in range(0, 11)] + [note(fresh=2), cmd("a:1", 11), cmd("a:1", 12)]
    run = fb.current(steps)
    assert run is not None and run.confirmed == int(10.5 * MIN)
    assert fb.due(run, 600, []) is None  # 最近 2 分钟有新确认（< 5 分钟）
    later = [*steps, *[cmd("a:1", m) for m in range(13, 17)]]
    n = fb.due(fb.current(later), 600, [])  # type: ignore[arg-type]
    assert n is not None and n.quiet_s == 360
    unverified = [cmd("a:1", m) for m in range(0, 11)] + [note(fresh=0), cmd("a:1", 11), cmd("a:1", 12)]
    assert fb.due(fb.current(unverified), 600, []) is not None  # type: ignore[arg-type]


def test_said_once_per_box_then_again_after_another_box() -> None:
    steps = [cmd("a:1", m) for m in range(0, 13)]
    run = fb.current(steps)
    assert run is not None
    first = fb.due(run, 600, [])
    assert first is not None
    said = [run.now]
    assert fb.due(run, 600, said) is None
    more = fb.current([*steps, *[cmd("a:1", m) for m in range(13, 22)]])
    assert more is not None and fb.due(more, 600, said) is None  # 21.5 − 12.5 = 9 分钟，不到一个时限
    more = fb.current([*steps, *[cmd("a:1", m) for m in range(13, 23)]])
    again = fb.due(more, 600, said)  # type: ignore[arg-type]  # 满一个时限，仍没有新确认
    assert again is not None and again.nth == 2


def test_switching_focus_starts_a_new_run_and_coming_back_is_new_too() -> None:
    steps = [cmd("a:1", m) for m in range(0, 8)] + [cmd("b:2", m) for m in range(8, 10)]
    run = fb.current(steps)
    assert run is not None and run.focus == "b:2" and run.since == 8 * MIN
    back = fb.current([*steps, cmd("a:1", 10)])
    assert back is not None and back.focus == "a:1" and back.since == 10 * MIN


def test_calls_without_a_signal_do_not_break_the_run() -> None:
    """没连外面的命令（focus 沿用上一个，这里喂 None 也一样）不打断这一趟。"""
    steps = [cmd("a:1", 0), cmd(None, 1), cmd(None, 5), cmd("a:1", 12)]
    run = fb.current(steps)
    assert run is not None and run.since == 0 and fb.due(run, 600, []) is not None


def test_nothing_is_said_without_any_signal() -> None:
    assert fb.current([cmd(None, m) for m in range(0, 30)]) is None
    assert fb.current([]) is None
    assert fb.current([note(3)]) is None


def test_a_note_before_the_run_does_not_count_for_it() -> None:
    steps = [cmd("a:1", 0), note(fresh=5), *[cmd("b:2", m) for m in range(1, 13)]]
    run = fb.current(steps)
    assert run is not None and run.focus == "b:2" and run.confirmed is None


def test_steps_come_from_ledger_rows_provenance_and_notes() -> None:
    rows = [
        {"id": "a_3", "kind": "exec", "focus": "a:1"},
        {"id": "a_4", "kind": "note"},
        {"id": "a_5", "kind": "exec"},
    ]
    arts = {
        "a_3": {"exec": {"started_at": 1000, "ended_at": 2000}},
        "a_5": {"exec": {"started_at": 3000, "ended_at": "x"}},
    }
    notes = [{"id": "a_4", "confirmed": [{"fact": "f", "refs": ["a_3"]}], "unverified": [{"fact": "g"}]}]
    assert fb.steps_of(rows, arts, notes) == [
        Step(focus="a:1", start=1000, end=2000),
        Step(note=True, fresh=1),
        Step(focus=None, start=3000, end=None),
    ]


def test_words_name_the_target_and_numbers_only() -> None:
    n = fb.Nudge("a:1", 750, 600, 750, 1)
    w = fb.words(n, checkpoint=True)
    assert "a:1" in w and "12 分钟" in w and "10 分钟" in w and "checkpoint" in w
    assert "checkpoint" not in fb.words(n, checkpoint=False)


def test_replay_is_byte_identical() -> None:
    steps = [cmd("a:1", m) for m in range(0, 13)]
    a, b = fb.due(fb.current(steps), 600, []), fb.due(fb.current(list(steps)), 600, [])  # type: ignore[arg-type]
    assert a == b and a is not None and fb.words(a, True) == fb.words(b, True)  # type: ignore[arg-type]
