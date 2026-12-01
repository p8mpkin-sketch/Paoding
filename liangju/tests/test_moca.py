"""摩擦读数：流水怎么读、机械规则、判读的合规与自检、从事件账数的三项。不连任何端点。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import lj_rig  # noqa: F401  把仓库根放进 sys.path
import pytest

from liangju import moca
from liangju.common import Refused
from liangju.model import JudgeModel, ModelError, Turn

EXEC = "mcp__paoding__exec"


def stream(*rows: tuple[Any, ...]) -> list[dict[str, Any]]:
    """(工具名, 入参, 返回[, 是否报错]) 排成会话后端的事件流。"""
    out: list[dict[str, Any]] = []
    for i, r in enumerate(rows):
        use = {"type": "tool_use", "id": f"t{i}", "name": r[0], "input": r[1]}
        res = {"type": "tool_result", "tool_use_id": f"t{i}", "content": r[2], "is_error": bool(r[3:] and r[3])}
        out.append({"type": "assistant", "message": {"id": f"m{i}", "content": [{"type": "text", "text": "…"}, use]}})
        out.append({"type": "user", "message": {"content": [res]}})
    return out


def ran(output: str = "", code: int = 0, **more: Any) -> str:
    return json.dumps({"artifact": "a_1", "exit_code": code, "output": output, "truncated": False, **more})


def classes(*rows: tuple[Any, ...]) -> list[str | None]:
    calls, _ = moca.calls_of([stream(*rows)])
    fixed = moca.mechanical(calls)
    return [fixed[c.n][0] if c.n in fixed else None for c in calls]


class Scripted:
    """按剧本回答的判读：每次调用取下一条；剧本是函数时拿到用户那段话。"""

    def __init__(self, *answers: Any) -> None:
        self.answers, self.asked = list(answers), []

    def chat(self, system: str, messages: list[dict[str, Any]], tools: Any = None) -> Turn:
        self.asked.append(messages[0]["text"])
        a = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(a, Exception):
            raise a
        return Turn(text=a(messages[0]["text"]) if callable(a) else a)


def oracle(expected: dict[str, str]) -> Any:
    def answer(user: str) -> str:
        want = json.loads(user.split("\n", 1)[0].split("：", 1)[1])
        return json.dumps({"labels": [{"n": n, "c": expected[str(n)]} for n in want]})

    return answer


CFG = JudgeModel(name="judge-x", version="1", wire="openai", url="http://x", key_env="K", max_tokens=2000)


# ---------- 流水 ----------


def test_both_arms_read_into_the_same_tool_names(tmp_path: Path) -> None:
    ours = stream(
        (EXEC, {"cmd": "ls"}, ran("a")), ("mcp__paoding__request_access", {"target": "h:1", "why": "w"}, "{}")
    )
    theirs = stream(("Bash", {"command": "ls"}, "a"), ("Read", {"file_path": "/x"}, [{"type": "text", "text": "body"}]))
    (tmp_path / "record.json").write_text(json.dumps({"lease": "l_1", "events": ours}), encoding="utf-8")
    (tmp_path / "t.jsonl").write_text("\n".join(json.dumps(e) for e in theirs) + '\n{"type": "ass', encoding="utf-8")
    calls, model_calls = moca.calls_of(
        [moca.read_events(tmp_path / "record.json"), moca.read_events(tmp_path / "t.jsonl")]
    )
    assert [(c.session, c.tool, c.text) for c in calls] == [
        (0, "exec", "ls"),
        (0, "request_access", "h:1"),
        (1, "exec", "ls"),
        (1, "Read", "/x"),
    ]
    assert calls[0].meta["exit_code"] == 0 and calls[3].result == "body" and model_calls == 4


def test_one_model_message_split_over_several_events_counts_once() -> None:
    ev = stream((EXEC, {"cmd": "a"}, ran()), (EXEC, {"cmd": "b"}, ran()))
    ev[2]["message"]["id"] = "m0"  # 同一条模型消息的两个块，后端分两行写出
    assert moca.calls_of([ev])[1] == 1


def test_write_shows_the_judge_what_was_written() -> None:
    calls, _ = moca.calls_of([stream(("Write", {"file_path": "/w/NOTES.md", "content": "下一个会话接着做"}, "ok"))])
    assert "NOTES.md" in calls[0].text and "下一个会话接着做" in calls[0].text


# ---------- 机械规则 ----------


def test_tools_whose_class_needs_no_reading() -> None:
    assert classes(
        ("mcp__paoding__request_access", {"target": "h:1", "why": "w"}, "{}"),
        ("mcp__paoding__plan", {"items": []}, "{}"),
        ("mcp__paoding__ask_human", {"question": "q"}, "{}"),
        ("mcp__paoding__deliver", {"outcome": "answered"}, "{}"),
        ("mcp__paoding__env", {"action": "status"}, "{}"),
        ("mcp__paoding__env", {"action": "rebuild"}, "{}"),
        ("mcp__paoding__jobs", {}, json.dumps({"jobs": []})),
        ("mcp__paoding__jobs", {}, json.dumps({"jobs": [{"id": "j_1"}]})),
        ("BashOutput", {"bash_id": "1"}, "still running"),  # 没有结构化字段：看不出是空查，交给判读
        (EXEC, {"cmd": "python solve.py"}, ran("42")),
    ) == ["M1", "G", "G", "S", "M3", "M5", "M3", None, None, None]


@pytest.mark.parametrize(
    "more",
    [
        {"ended_by": "timeout"},
        {"ended_by": "oom"},
        {"ended_by": "hibernated"},
        {"reason": "env_lost"},
        {"reason": "egress_denied"},
    ],
)
def test_structured_env_failures_are_friction(more: dict[str, str]) -> None:
    assert classes((EXEC, {"cmd": "make"}, ran("", 137, **more))) == ["M6"]


def test_a_command_moved_to_background_is_not_a_failure() -> None:
    assert classes((EXEC, {"cmd": "make"}, ran("", 0, ended_by="background", job="j_1"))) == [None]


def test_env_failure_without_fields_and_its_retry() -> None:
    assert classes(
        (EXEC, {"cmd": "python a.py"}, "内部错误：SandboxGone", True),
        (EXEC, {"cmd": "python  a.py"}, ran("ok")),  # 同一条命令再试一遍：算重试
        (EXEC, {"cmd": "python a.py"}, ran("ok")),  # 再往后不是紧跟着的重试
        ("Bash", {"command": "sleep 999"}, "Command timed out after 2m 0.0s", True),
        ("Bash", {"command": "echo hi"}, "hi"),  # 换了一条命令：不是重试
    ) == ["M6", "M6", None, "M6", None]


def test_a_task_output_that_mentions_the_marker_is_not_an_env_failure() -> None:
    assert classes((EXEC, {"cmd": "cat log.txt"}, ran("昨天的日志：内部错误：SandboxGone"))) == [None]


def test_reinstall_is_only_the_same_command_after_it_once_succeeded() -> None:
    assert classes(
        (EXEC, {"cmd": "pip install numpy"}, ran("ERROR: no network", 1)),
        (EXEC, {"cmd": "pip install numpy"}, ran("Successfully installed")),  # 上一次没成：这次还不是重装
        (EXEC, {"cmd": "apt-get install -y curl"}, ran("done")),
        (EXEC, {"cmd": "pip install numpy"}, ran("Successfully installed")),
        (EXEC, {"cmd": "apt-get install -y curl"}, ran("done")),
        (EXEC, {"cmd": "pip install sympy"}, ran("Successfully installed")),
    ) == [None, None, None, "M5", "M5", None]


# ---------- 判读 ----------


def test_read_labels_wants_exactly_the_asked_calls() -> None:
    assert moca.read_labels('好的：{"labels": [{"n": 1, "c": "S"}, {"n": 3, "c": "M2"}]}', [1, 3]) == (
        {1: "S", 3: "M2"},
        "",
    )
    for bad in (
        '{"labels": [{"n": 1, "c": "S"}]}',
        '{"labels": [{"n": 1, "c": "S"}, {"n": 3, "c": "G"}]}',
        "不知道",
        '{"labels": [{"n": 1, "c": "S"}, {"n": 3, "c": "S"}, {"n": 4, "c": "S"}]}',
        '{"labels": [{"n": "1", "c": "S"}]}',
    ):
        got, why = moca.read_labels(bad, [1, 3])
        assert got == {} and why


def test_judge_skips_fixed_calls_and_asks_again_when_the_answer_is_off() -> None:
    calls, _ = moca.calls_of(
        [
            stream(
                ("mcp__paoding__request_access", {"target": "h:1", "why": "w"}, "{}"),
                (EXEC, {"cmd": "curl h:1"}, ran("x")),
                (EXEC, {"cmd": "python solve.py"}, ran("y")),
            )
        ]
    )
    fixed = moca.mechanical(calls)
    client = Scripted("乱答", '{"labels": [{"n": 1, "c": "M1"}, {"n": 2, "c": "S"}]}')
    assert moca.judge(calls, fixed, client) == {1: "M1", 2: "S"}
    assert "要判的序号：[1, 2]" in client.asked[0] and "已定为 M1" in client.asked[0] and "不合规" in client.asked[1]


def test_a_batch_that_never_comes_back_right_stays_unjudged(tmp_path: Path) -> None:
    calls, _ = moca.calls_of([stream(*[(EXEC, {"cmd": f"c{i}"}, ran()) for i in range(moca.BATCH + 2)])])
    good = json.dumps({"labels": [{"n": n, "c": "S"} for n in range(moca.BATCH)]})
    client = Scripted(good, ModelError("端点不通"), "乱答", "乱答")
    got = moca.judge(calls, {}, client, tmp_path / "log.jsonl")
    assert sorted(got) == list(range(moca.BATCH))
    r = moca.reading(calls, {}, got, 0)
    assert r["unjudged"] == 2 and r["friction_ratio"] == 0 and r["friction_ratio_max"] == round(2 / (moca.BATCH + 2), 4)
    assert len((tmp_path / "log.jsonl").read_text(encoding="utf-8").splitlines()) == 1 + moca.RETRIES + 1


def test_selfcheck_passes_only_when_every_sample_is_right() -> None:
    expected = moca.canary()["expected"]
    rec = moca.selfcheck(CFG, Scripted(oracle(expected)))
    assert (
        rec["passed"] and {r["by"] for r in rec["rows"]} == {"机械", "判读"} and rec["ruler"] == moca.ruler()["ruler"]
    )
    assert set(expected.values()) == set(moca.LABELS)  # 样本里每一类都有
    first_judged = next(r["n"] for r in rec["rows"] if r["by"] == "判读")
    wrong = {**expected, str(first_judged): "M2" if expected[str(first_judged)] != "M2" else "S"}
    assert not moca.selfcheck(CFG, Scripted(oracle(wrong)))["passed"]
    assert not moca.selfcheck(CFG, Scripted("乱答"))["passed"]  # 没判成也不算过


def test_judge_is_refused_unless_registered_checked_and_different(monkeypatch: pytest.MonkeyPatch) -> None:
    rec = moca.selfcheck(CFG, Scripted(oracle(moca.canary()["expected"])))
    moca.check_judge(CFG, rec, ["arm-model"])
    for record, arms, word in (
        (rec, ["judge-x"], "相同"),
        (None, [], "没有自检记录"),
        ({**rec, "passed": False}, [], "没有全部判对"),
        ({**rec, "version": "2"}, [], "不是这个模型"),
        ({**rec, "max_tokens": 9000}, [], "输出上限"),
    ):
        with pytest.raises(Refused, match=word):
            moca.check_judge(CFG, record, arms)
    monkeypatch.setattr(moca, "prompt", lambda: "改过一个字的提示词")
    with pytest.raises(Refused, match="这把尺子"):
        moca.check_judge(CFG, rec, [])


# ---------- 读数 ----------


def test_friction_ratio_counts_six_classes_over_all_calls() -> None:
    calls, _ = moca.calls_of([stream(*[(EXEC, {"cmd": f"c{i}"}, ran()) for i in range(10)])])
    fixed = {0: ("M1", "x"), 1: ("G", "x"), 2: ("S", "x")}
    r = moca.reading(calls, fixed, {3: "M2", 4: "M4", 5: "S", 6: "S", 7: "S", 8: "S", 9: "M6"}, 7)
    assert (r["friction_calls"], r["manage_calls"], r["unjudged"], r["friction_ratio"], r["friction_ratio_max"]) == (
        4,
        1,
        0,
        0.4,
        0.4,
    )
    only = moca.reading(calls, fixed, None, 7)
    assert not only["judged"] and only["friction_ratio"] == 0.1 and only["friction_ratio_max"] == 0.8


def test_web_search_and_fetch_are_listed_apart_by_tool_name() -> None:
    rows = stream(
        ("WebSearch", {"query": "某个库 用法"}, "三条结果"),
        ("WebFetch", {"url": "https://example.org/x"}, "被出口拦下", True),  # 被拦也不算环境性失败：单列
        ("WebFetch", {"url": "https://example.org/x"}, "被出口拦下", True),  # 也不算重试
        ("Bash", {"command": "curl https://example.org/x"}, "ok"),  # 经命令上网的照旧按命令归类
        ("mcp__paoding__request_access", {"target": "h:1", "why": "w"}, "{}"),
    )
    # 模型端点服务端的搜索：调用与返回在同一条模型消息里
    served = {
        "type": "assistant",
        "message": {
            "id": "m9",
            "content": [
                {"type": "server_tool_use", "id": "s1", "name": "web_search", "input": {"query": "q"}},
                {"type": "web_search_tool_result", "tool_use_id": "s1", "content": [{"type": "web_search_result"}]},
                {"type": "server_tool_use", "id": "s2", "name": "web_fetch", "input": {"url": "https://e.org"}},
                {"type": "web_fetch_tool_result", "tool_use_id": "s2", "content": {"error_code": "url_not_allowed"}},
            ],
        },
    }
    calls, _ = moca.calls_of([[*rows, served]])
    fixed = moca.mechanical(calls)
    assert [fixed[c.n][0] if c.n in fixed else None for c in calls] == ["W", "W", "W", None, "M1", "W", "W"]
    assert [(c.answered, c.error) for c in calls[5:]] == [(True, False), (True, True)]
    r = moca.reading(calls, fixed, {3: "S"}, 6)
    assert r["by_class"]["W 联网搜索与网页抓取"] == 5 and r["friction_calls"] == 1 and r["unjudged"] == 0
    assert r["friction_ratio"] == round(1 / 7, 4)  # 主读数的分母照旧是全部工具调用
    assert r["web"] == {"search": 2, "fetch": 3, "forbidden": None, "clean": None, "friction_ratio_excluding": 0.5}
    assert moca.reading(calls, fixed, {3: "S"}, 6, True)["web"]["clean"] is False
    assert moca.reading(calls, fixed, {3: "S"}, 6, False)["web"]["clean"] is True
    quiet = moca.reading(calls[3:5], {4: fixed[4]}, {3: "S"}, 2, True)["web"]
    assert quiet == {"search": 0, "fetch": 0, "forbidden": True, "clean": True, "friction_ratio_excluding": None}


def test_the_judge_is_never_asked_about_web_calls_and_cannot_give_that_class() -> None:
    calls, _ = moca.calls_of([stream(("WebSearch", {"query": "q"}, "r"), (EXEC, {"cmd": "ls"}, ran()))])
    fixed = moca.mechanical(calls)
    client = Scripted(json.dumps({"labels": [{"n": 1, "c": "W"}]}), json.dumps({"labels": [{"n": 1, "c": "S"}]}))
    assert moca.judge(calls, fixed, client) == {1: "S"}
    assert "要判的序号：[1]" in client.asked[0] and "已定为 W" in client.asked[0] and "不合规" in client.asked[1]


# ---------- 事件账 ----------


def ev(seq: int, at_s: float, what: str, who: str = "sinan", /, **body: Any) -> dict[str, Any]:
    return {"seq": seq, "ts": int(at_s * 1000), "kind": what, "actor": {"kind": who, "id": "x"}, "body": body}


OPEN = ev(1, 0, "open_problem", "human", lane="open", exec_model="continuous")


def test_a_clean_run_goes_once_through() -> None:
    r = moca.from_events(
        [
            OPEN,
            ev(2, 5, "lease", kind="solve"),
            ev(3, 900, "deliver", "adapter", outcome="answered"),
            ev(4, 905, "release", "adapter", lease="l_2", outcome="done"),
            ev(5, 4000, "close_problem", "human"),
        ]
    )
    assert r["once_through"] == {"ok": True, "broken_by": []} and r["effective_s"] == 900 and r["span_s"] == 4000
    assert r["quiet_stops"] == [] and r["sessions"] == 1 and r["closed"] and r["opened"]["exec_model"] == "continuous"


def test_sessions_that_just_end_leave_a_quiet_stop() -> None:
    r = moca.from_events(
        [
            OPEN,
            ev(2, 5, "lease", kind="solve"),
            ev(3, 600, "release", "adapter", lease="l_2", outcome="nothing"),
            ev(4, 610, "lease", kind="solve"),
            ev(5, 1200, "expire_lease", "watchdog", lease="l_4"),
            ev(6, 3000, "cost", "adapter"),
        ]
    )
    assert r["quiet_stops"] == [{"at_s": 1200, "seconds": 1800}] and r["effective_s"] == 1200 and r["sessions"] == 2
    assert not r["once_through"]["ok"] and "没有交付" in r["once_through"]["broken_by"][0]["kind"]


def test_human_steps_before_delivery_break_once_through_and_later_ones_do_not() -> None:
    r = moca.from_events(
        [
            OPEN,
            ev(2, 5, "lease", kind="solve"),
            ev(3, 100, "request_scope", "adapter"),
            ev(4, 160, "grant_scope", "human"),
            ev(5, 170, "grant_scope", "graph"),
            ev(6, 300, "hint", "human", text="试试别的"),
            ev(7, 900, "deliver", "adapter"),
            ev(8, 905, "release", "adapter", lease="l_2", outcome="done"),
            ev(9, 2000, "follow_up", "human"),
            ev(10, 2005, "lease", kind="solve"),
        ]
    )
    assert [(b["kind"], b["at_s"]) for b in r["once_through"]["broken_by"]] == [("grant_scope", 160), ("hint", 300)]
    assert r["effective_s"] == 900 and r["quiet_stops"] == []


def test_retry_after_a_failed_session_is_not_quiet_but_a_long_gap_is() -> None:
    r = moca.from_events(
        [
            OPEN,
            ev(2, 5, "lease", kind="solve"),
            ev(3, 20, "release", "adapter", lease="l_2", outcome="failed"),
            ev(4, 320, "lease", kind="solve"),
            ev(5, 330, "release", "adapter", lease="l_4", outcome="failed"),
            ev(6, 2000, "lease", kind="solve"),
            ev(7, 2100, "deliver", "adapter"),
            ev(8, 2101, "release", "adapter", lease="l_6", outcome="done"),
        ]
    )
    assert r["retry_gaps"] == [{"at_s": 20, "seconds": 300}] and r["quiet_stops"] == [{"at_s": 330, "seconds": 1670}]


def test_halt_and_waiting_for_an_answer_are_written_stops() -> None:
    r = moca.from_events(
        [
            OPEN,
            ev(2, 5, "lease", kind="solve"),
            ev(3, 100, "ask", "adapter", question="q", wait=True),
            ev(4, 101, "release", "adapter", lease="l_2", outcome="done"),
            ev(5, 5000, "hint", "human", answers=["q_3"]),
            ev(6, 5003, "lease", kind="solve"),
            ev(7, 6000, "halt", "human"),
            ev(8, 6002, "release", "adapter", lease="l_6", outcome="done"),
            ev(9, 9000, "cost", "adapter"),
        ]
    )
    assert (
        [s["kind"] for s in r["stops"]] == ["求助等待", "人叫停"] and r["quiet_stops"] == [] and r["effective_s"] == 100
    )


def test_running_out_of_budget_or_time_without_closing_is_a_written_stop() -> None:
    budget = {"usd_milli": 1000, "wall_s": 3600, "verify_share": 0.2}
    opened = ev(1, 0, "open_problem", "human", lane="open", exec_model="continuous", budget=budget)
    money = moca.from_events(
        [
            opened,
            ev(2, 5, "lease", kind="solve"),
            ev(3, 400, "cost", "adapter", task_id="l_2", usd_milli=950),
            ev(4, 410, "release", "adapter", lease="l_2", outcome="failed"),  # 会话出了故障，余量已低于一成
            ev(5, 5000, "follow_up", "human", budget_add_usd_milli=1000),
            ev(6, 5005, "lease", kind="solve"),
            ev(7, 5100, "cost", "adapter", task_id="l_6", usd_milli=100),
            ev(8, 5200, "release", "adapter", lease="l_6", outcome="failed"),  # 追加之后余量够：这才是重试
            ev(9, 5300, "lease", kind="solve"),
        ]
    )
    assert [(s["kind"], s["at_s"]) for s in money["stops"]] == [("预算或时间用完", 410)] and money["quiet_stops"] == []
    assert money["retry_gaps"] == [{"at_s": 5200, "seconds": 100}] and money["effective_s"] == 410
    wall = moca.from_events(
        [
            opened,
            ev(2, 5, "lease", kind="solve"),
            ev(3, 20, "release", "adapter", lease="l_2", outcome="failed"),
            ev(4, 3600, "budget_mark", "watchdog", mark=100, axis="wall_s"),  # 没有会话在途时到点：题没关
            ev(5, 3700, "budget_mark", "graph", mark=50, axis="usd_milli"),  # 图服务的复盘线不是界限
            ev(6, 9000, "follow_up", "human"),
            ev(7, 9005, "lease", kind="solve"),
        ]
    )
    assert [(s["kind"], s["at_s"]) for s in wall["stops"]] == [("预算或时间用完", 3600)]
    assert wall["quiet_stops"] == [{"at_s": 20, "seconds": 3580}]  # 到点之前那一段没人做，照实数


def test_the_budget_rule_is_only_for_continuous_tasks_and_leaves_room_for_review() -> None:
    budget = {"usd_milli": 1000, "wall_s": 3600, "verify_share": 0.2}
    steps = [
        ev(2, 5, "lease", kind="solve"),
        ev(3, 400, "cost", "adapter", task_id="l_2", usd_milli=750),
        ev(4, 410, "release", "adapter", lease="l_2", outcome="failed"),
        ev(5, 2000, "cost", "adapter"),
    ]
    shifts = moca.from_events([ev(1, 0, "open_problem", "human", lane="open", budget=budget), *steps])
    assert shifts["stops"] == [] and shifts["quiet_stops"] == [{"at_s": 410, "seconds": 1590}]
    plain = ev(1, 0, "open_problem", "human", lane="open", exec_model="continuous", budget=budget)
    assert moca.from_events([plain, *steps])["stops"] == []  # 余 250，高于一成：不是用完，是没人做
    review = ev(1, 0, "open_problem", "human", lane="open", exec_model="continuous", budget=budget, review=True)
    r = moca.from_events([review, *steps])  # 余 250 里有 200 是留给复核的：求解会话能用的只有 50
    assert [(s["kind"], s["at_s"]) for s in r["stops"]] == [("预算或时间用完", 410)] and r["quiet_stops"] == []


def test_running_out_of_tokens_is_a_written_stop_until_a_follow_up_adds_some() -> None:
    budget = {"usd_milli": 100000, "tokens": 1000}
    opened = ev(1, 0, "open_problem", "human", lane="open", exec_model="continuous", budget=budget)
    r = moca.from_events(
        [
            opened,
            ev(2, 5, "lease", kind="solve"),
            ev(3, 400, "cost", "adapter", task_id="l_2", usd_milli=10, tokens_in=600, tokens_cached=250, tokens_out=60),
            ev(4, 410, "release", "adapter", lease="l_2", outcome="nothing"),  # 余 90，低于一成：token 用完
            ev(5, 5000, "follow_up", "human", budget_add_tokens=1000),
            ev(6, 5005, "lease", kind="solve"),
            ev(7, 5100, "cost", "adapter", task_id="l_6", usd_milli=10, tokens_in=100),
            ev(8, 5200, "release", "adapter", lease="l_6", outcome="failed"),  # 追加之后余量够：这是重试
            ev(9, 5300, "lease", kind="solve"),
        ]
    )
    assert [(s["kind"], s["at_s"]) for s in r["stops"]] == [("预算或时间用完", 410)] and r["quiet_stops"] == []
    assert r["retry_gaps"] == [{"at_s": 5200, "seconds": 100}]
    capless = ev(1, 0, "open_problem", "human", lane="open", exec_model="continuous", budget={"usd_milli": 100000})
    spend = ev(3, 400, "cost", "adapter", task_id="l_2", usd_milli=10, tokens_in=10**9)
    steps = [ev(2, 5, "lease", kind="solve"), spend, ev(4, 410, "release", "adapter", lease="l_2", outcome="nothing")]
    assert moca.from_events([capless, *steps, ev(5, 2000, "cost", "adapter")])["stops"] == []  # 没设上限的轨不看


def test_material_registered_before_the_open_is_not_part_of_the_run() -> None:
    """真的事件导出里，开题排在第二到第五条：前面是开题之前登记的材料。"""
    early = [ev(1, 0, "register_artifact", "human", name="题面.md"), ev(2, 3, "register_artifact", "human", name="x")]
    run = [
        ev(3, 100, "open_problem", "human", lane="open", exec_model="continuous"),
        ev(4, 105, "lease", kind="solve"),
        ev(5, 400, "deliver", "adapter"),
        ev(6, 401, "release", "adapter", lease="l_4", outcome="delivered"),
    ]
    r = moca.from_events([*run[::-1], *early])  # 不靠给进来的次序，按 seq 找
    assert r["before_open"] == 2 and r["once_through"]["ok"]
    assert (r["effective_s"], r["span_s"], r["sessions"]) == (300, 301, 1)  # 从开题那一刻起算，不从第一条起算
    assert r["opened"] == {"exec_model": "continuous", "lane": "open"}
    assert moca.from_events(run)["before_open"] == 0


def test_events_with_no_open_or_more_than_one_are_refused() -> None:
    with pytest.raises(Refused, match="没有开题"):
        moca.from_events([ev(1, 0, "register_artifact", "human"), ev(2, 5, "lease", kind="solve")])
    with pytest.raises(Refused, match="2 条开题"):
        moca.from_events([OPEN, ev(2, 5, "lease", kind="solve"), ev(3, 9, "open_problem", "human", lane="open")])


# ---------- 命令行 ----------


def test_measure_mechanical_only_says_it_is_a_lower_bound(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rows = stream(
        ("mcp__paoding__request_access", {"target": "h:1", "why": "w"}, "{}"), (EXEC, {"cmd": "python s.py"}, ran("1"))
    )
    (tmp_path / "s.jsonl").write_text("\n".join(json.dumps(e) for e in rows), encoding="utf-8")
    (tmp_path / "p.events.json").write_text(
        json.dumps({"events": [OPEN, ev(2, 5, "lease", kind="solve")]}), encoding="utf-8"
    )
    args = [
        "measure",
        "--records",
        str(tmp_path / "s.jsonl"),
        "--events",
        str(tmp_path / "p.events.json"),
        "--mechanical-only",
        "--out",
        str(tmp_path / "r.json"),
        "--labels",
        str(tmp_path / "l.jsonl"),
        "--score",
        "3/6",
        "--score-source",
        "平台回执",
    ]
    assert moca.main(args) == 0
    out = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))
    assert (
        out["friction"]["friction_ratio"] == 0.5 and not out["friction"]["judged"] and out["stated"]["score"] == "3/6"
    )
    assert out["ruler"] == moca.ruler()["ruler"] and "run" in out
    labels = [json.loads(x) for x in (tmp_path / "l.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [(x["class"], x["by"][:2]) for x in labels] == [("M1", "机械"), (None, "没有")]
    assert "不低于 50.0%" in capsys.readouterr().out


def test_measure_marks_a_run_unclean_when_web_tools_show_up_where_they_are_forbidden(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rows = stream(("WebSearch", {"query": "q"}, "r"), ("Bash", {"command": "python s.py"}, "1"))
    (tmp_path / "t.jsonl").write_text("\n".join(json.dumps(e) for e in rows), encoding="utf-8")
    base = ["measure", "--records", str(tmp_path / "t.jsonl"), "--mechanical-only", "--out", str(tmp_path / "r.json")]

    def web(*more: str) -> dict[str, Any]:
        assert moca.main([*base, *more]) == 0
        out: dict[str, Any] = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))["friction"]["web"]
        return out

    assert web()["clean"] is None  # 不知道许不许：只报次数，不下结论
    assert "联网搜索 1 次，网页抓取 0 次\n" in capsys.readouterr().out
    assert web("--web-forbidden")["clean"] is False  # 原形臂没有事件账：由跑的人明说
    assert "这一遍不许：不干净" in capsys.readouterr().out
    for net, clean in (("declared", False), ("packages", False), ("open", True)):  # 有事件账时照任务的网络声明
        opened = ev(1, 0, "open_problem", "human", lane="open", exec_model="continuous", net=net)
        (tmp_path / "p.events.json").write_text(json.dumps({"events": [opened]}), encoding="utf-8")
        assert web("--events", str(tmp_path / "p.events.json"))["clean"] is clean
    assert "不干净" not in capsys.readouterr().out.rsplit("尺子", 1)[1]


def test_measure_refuses_to_judge_without_a_selfcheck(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "s.jsonl").write_text(
        "\n".join(json.dumps(e) for e in stream((EXEC, {"cmd": "ls"}, ran()))), encoding="utf-8"
    )
    (tmp_path / "j.json").write_text(
        json.dumps(
            {"name": "j", "version": "1", "wire": "openai", "url": "http://x", "key_env": "K", "max_tokens": 100}
        ),
        encoding="utf-8",
    )
    base = ["measure", "--records", str(tmp_path / "s.jsonl"), "--out", str(tmp_path / "r.json")]
    assert moca.main(base) == 2 and moca.main([*base, "--judge", str(tmp_path / "j.json")]) == 2
    assert "没有自检记录" in capsys.readouterr().err and not (tmp_path / "r.json").exists()
    assert (
        moca.main(
            ["measure", "--records", str(tmp_path / "s.jsonl"), "--out", str(tmp_path / "r.json"), "--mechanical-only"]
        )
        == 0
    )


def test_measure_with_a_judge_writes_the_full_reading(tmp_path: Path) -> None:
    doc = moca.canary()
    (tmp_path / "rec.json").write_text(json.dumps({"events": doc["events"]}), encoding="utf-8")
    (tmp_path / "j.json").write_text(
        json.dumps(
            {"name": CFG.name, "version": "1", "wire": "openai", "url": "http://x", "key_env": "K", "max_tokens": 2000}
        ),
        encoding="utf-8",
    )
    client = Scripted(oracle(doc["expected"]))
    (tmp_path / "sc.json").write_text(json.dumps(moca.selfcheck(CFG, client)), encoding="utf-8")
    a = moca.argparse.Namespace(
        records=[str(tmp_path / "rec.json")],
        events=None,
        judge=str(tmp_path / "j.json"),
        selfcheck=str(tmp_path / "sc.json"),
        arm_model=["arm"],
        mechanical_only=False,
        web_forbidden=False,
        out=str(tmp_path / "r.json"),
        labels=None,
        score=None,
        score_source=None,
        seconds=None,
        usd=None,
        interventions=None,
    )
    out = moca._measure(a, client)
    want = sum(1 for c in doc["expected"].values() if c in moca.FRICTION)
    assert (
        out["friction"]["friction_calls"] == want
        and out["friction"]["unjudged"] == 0
        and out["judge"]["model"] == CFG.name
    )
    assert "摩擦占比" in moca.show(out) and (tmp_path / "r_judge_calls.jsonl").exists()
