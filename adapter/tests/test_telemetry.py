"""运行流水（19 YH12）：只记元数据、字段列死、写不进去不拦路、重启后接着编号。"""

from __future__ import annotations

import json
import logging

import pytest

from paoding_adapter.telemetry import FIELDS, OFF, SHORT, Telemetry


def tick():
    n = iter(range(1000, 10**9, 1000))
    return lambda: next(n)


def test_lines_are_numbered_per_problem_and_read_back_by_cursor(tmp_path):
    tel = Telemetry(tmp_path, clock=tick())
    tel.emit("p1", "tool", lease="l_3", tool="exec", ok=True, ms=12)
    tel.emit("p2", "sched", event="started", role="solve", lease="l_4", in_flight=1)
    tel.emit("p1", "tool", lease="l_3", tool="deliver", ok=False, code="not_final", ms=3)
    got = tel.read("p1")
    assert got["total"] == 2 and got["next_after"] == 2
    assert got["items"] == [
        {"n": 1, "ts": 1000, "kind": "tool", "lease": "l_3", "tool": "exec", "ok": True, "ms": 12},
        {
            "n": 2,
            "ts": 3000,
            "kind": "tool",
            "lease": "l_3",
            "tool": "deliver",
            "ok": False,
            "code": "not_final",
            "ms": 3,
        },
    ]
    assert tel.read("p1", after=1)["items"][0]["n"] == 2 and tel.read("p1", after=2)["items"] == []
    assert tel.read("p1", limit=1)["next_after"] == 1
    assert tel.read("p2")["items"][0]["kind"] == "sched"
    assert tel.read("nothing") == {"problem": "nothing", "items": [], "next_after": 0, "total": 0}


def test_numbering_carries_on_after_a_restart(tmp_path):
    Telemetry(tmp_path).emit("p1", "dog", action="soft", lease="l_9")
    again = Telemetry(tmp_path)
    again.emit("p1", "dog", action="killed", lease="l_9", why="wall_s")
    assert [x["n"] for x in again.read("p1")["items"]] == [1, 2]


def test_only_listed_fields_go_in_and_strings_are_clipped(tmp_path):
    """只记元数据：多一个键是缺陷；字符串截短——命令、答案、模型输出没有地方放。"""
    tel = Telemetry(tmp_path)
    with pytest.raises(ValueError, match="多了"):
        tel.emit("p1", "tool", lease="l_1", tool="exec", cmd="cat secret.txt")
    with pytest.raises(ValueError, match="没有"):
        tel.emit("p1", "say", text="……")
    with pytest.raises(ValueError, match="只收标量"):
        tel.emit("p1", "tool", lease="l_1", tool="exec", code=["a"])
    tel.emit("p1", "tool", lease="l_1", tool="x" * 500, ok=None)
    (row,) = tel.read("p1")["items"]
    assert row["tool"] == "x" * SHORT and "ok" not in row  # None 不写
    assert set(FIELDS) == {"tool", "session", "sched", "dog", "turn", "net", "alert"}


def test_a_count_table_is_the_only_non_scalar(tmp_path):
    tel = Telemetry(tmp_path)
    tel.emit("p1", "session", lease="l_1", event="end", gate_refusals={"not_final": 2})
    assert tel.read("p1")["items"][0]["gate_refusals"] == {"not_final": 2}
    with pytest.raises(ValueError):
        tel.emit("p1", "session", lease="l_1", event="end", gate_refusals={"not_final": "两次"})


def test_a_problem_id_that_is_not_a_plain_name_is_refused(tmp_path):
    tel = Telemetry(tmp_path)
    with pytest.raises(ValueError, match="文件名"):
        tel.emit("../p1", "dog", action="soft")
    assert tel.read("../p1")["items"] == []
    assert not (tmp_path.parent / "p1.jsonl").exists()


def test_off_records_nothing_but_still_checks_fields(tmp_path):
    OFF.emit("p1", "tool", lease="l_1", tool="exec", ok=True)
    with pytest.raises(ValueError):
        OFF.emit("p1", "tool", answer="42")
    assert OFF.read("p1")["items"] == []


def test_a_write_failure_is_said_once_and_never_raises(tmp_path, caplog):
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("")
    tel = Telemetry(blocker)
    with caplog.at_level(logging.WARNING, logger="adapter"):
        tel.emit("p1", "tool", lease="l_1", tool="exec", ok=True)
        tel.emit("p1", "tool", lease="l_1", tool="exec", ok=True)
    assert [r.getMessage() for r in caplog.records if "运行流水" in r.getMessage()][:1]
    assert len([r for r in caplog.records if "运行流水" in r.getMessage()]) == 1


def test_a_torn_last_line_does_not_spoil_the_rest(tmp_path):
    tel = Telemetry(tmp_path)
    tel.emit("p1", "dog", action="soft", lease="l_1")
    with (tmp_path / "p1.jsonl").open("a", encoding="utf-8") as f:
        f.write('{"n": 2, "kind": "do')
    assert [x["action"] for x in tel.read("p1")["items"]] == ["soft"]
    again = Telemetry(tmp_path)  # 重启后接着写：先另起一行，编号接着读得出的那几条
    again.emit("p1", "dog", action="killed", lease="l_1", why="wall_s")
    assert [(x["n"], x["action"]) for x in again.read("p1")["items"]] == [(1, "soft"), (2, "killed")]
    assert json.loads((tmp_path / "p1.jsonl").read_text().splitlines()[0])["n"] == 1


def test_no_field_shares_a_name_with_the_row_columns():
    """种类的字段与行自己的 n、ts、kind 重名会把行号盖掉（代理的请求序号就差点这样）。"""
    from paoding_adapter.telemetry import ROW

    assert ROW == {"n", "ts", "kind"} and not any(ROW & f for f in FIELDS.values())


def test_reading_one_kind_skips_the_rest_and_the_cursor_still_moves_past_them(tmp_path):
    """任务页的告警条只读 alert（19 YH12）：给了 kind 只回这一种；next_after 走到看过的最后一条，
    下一次不再翻那些不要的；limit 满了停在最后一条回出去的。不认得的种类不读。"""
    t = Telemetry(tmp_path)
    t.emit("p1", "tool", tool="exec", ok=True)
    t.emit("p1", "alert", alert="no_session", level="warn", key="1")
    t.emit("p1", "tool", tool="exec", ok=True)
    t.emit("p1", "alert", alert="closing", level="info", key="l_1")
    t.emit("p1", "tool", tool="exec", ok=True)
    got = t.read("p1", 0, 10, "alert")
    assert [r["n"] for r in got["items"]] == [2, 4] and got["next_after"] == 5 and got["total"] == 5
    assert t.read("p1", 5, 10, "alert") == {"problem": "p1", "items": [], "next_after": 5, "total": 5}
    one = t.read("p1", 0, 1, "alert")
    assert [r["n"] for r in one["items"]] == [2] and one["next_after"] == 2  # 满了：下一次从第 2 条之后接着翻
    assert [r["n"] for r in t.read("p1", one["next_after"], 1, "alert")["items"]] == [4]
    assert t.read("p1", 0, 10)["next_after"] == 5  # 不给 kind 照旧
    with pytest.raises(ValueError):
        t.read("p1", 0, 10, "nonsense")
