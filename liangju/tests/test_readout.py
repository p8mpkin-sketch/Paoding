"""跑完的读数（焚决 19 YH12 ④）：时间从事件账自己推（不用引擎的代码），逐会话、出站目标、结束原因、告警从运行流水出。

量具不 import 组件（ci/check_deps.py 第 4 条），事件照事件账导出的形状手写：种类、时刻、几个编号，正文里放上
不该进读数的话，核对它们没有漏进去。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from liangju import readout as ro  # noqa: E402

TAIL = ro.TAIL

MIN = 60_000


class Ledger:
    """一道题的事件，照导出的形状：seq 递增，ts 由测试拨；编号与内核给的一样是“前缀_seq”。"""

    def __init__(self, pid: str = "p1") -> None:
        self.pid, self.events, self.ts = pid, [], 0

    def at(self, minute: float) -> Ledger:
        self.ts = int(minute * MIN)
        return self

    def add(self, event: str, prefix: str | None = None, /, **body) -> str:
        seq = len(self.events) + 1
        self.events.append(
            {"seq": seq, "ts": self.ts, "problem_id": self.pid, "kind": event, "actor": {"kind": "x"}, "body": body}
        )
        return f"{prefix}_{seq}" if prefix else "ok"


def a_run() -> Ledger:
    """开题（第 0 分）→ 没有会话 2 分钟 → 会话 l1 在做，第 30 分提要等的求助、第 31 分结束 → 停下等人到第 50 分答复
    → 没有会话到第 52 分 → 会话 l2 在做（第 55 分申请访问、第 57 分批），第 80 分交付“部分完成”、第 81 分结束
    → 交付后停着（读数算到第 120 分）。正文里的话都不该进读数。"""
    k = Ledger().at(0)
    k.add("register_artifact", "a", **{"class": "input"})
    k.add("open_problem", title="做六道题", goal={"statement": "做六道题", "accept": "open"}, exec_model="continuous")
    l1 = k.at(2).add("lease", "l", kind="solve", holder="sn1")
    k.at(5).add("lease", "l", kind="verify", holder="sn1")  # 不是求解租约：不算在做
    k.at(6).add("cost", task_id=l1, usd_milli=3)
    q = k.at(30).add("ask", "q", question="这道题的账号？", needs=["账号"], wait=True)
    k.add("ask", "q", question="顺便问一句", wait=False)  # 不等的求助不停
    k.at(31).add("release", lease=l1, outcome="nothing")
    k.at(50).add("hint", "h", text="没有人能答，自己换路", answers=[q])
    l2 = k.at(52).add("lease", "l", kind="solve", holder="sn1", target="")
    r = k.at(55).add("request_scope", "r", rules=[{"resource": "net", "pattern": "x:1"}], why="连平台")
    k.at(57).add("grant_scope", request=r, decision="approve")
    k.at(80).add("deliver", "d", outcome="partial", answer="a_99", unverified=["后两道没做"])
    k.at(81).add("release", lease=l2, outcome="done")
    return k


def rows() -> list[dict]:
    """两个会话的流水：起止、模型请求、工具调用（含一次交付闸退回）、出站（两个平台实例名归到同一道题）、告警。"""
    n = iter(range(1, 1000))

    def r(minute: float, kind: str, **f) -> dict:
        return {"n": next(n), "ts": int(minute * MIN), "kind": kind, **f}

    return [
        r(2, "session", event="start", lease="l_3", role="solve"),
        r(2, "session", event="launch", lease="l_3", model="m", window=128000),
        r(
            3,
            "turn",
            lease="l_3",
            req=1,
            status=200,
            first_ms=900,
            ms=4000,
            model="m",
            **{"in": 5000, "out": 300, "cache_read": 0},
            usd_milli=4,
        ),
        r(4, "tool", lease="l_3", tool="exec", ok=True, ms=1200),
        r(4, "net", lease="l_3", target="bench-r44-bk2-blinders-7c98:1337", exit=0, ms=800),
        r(10, "net", lease="l_3", target="bench-r44-bk2-blinders-a1b2:1337", exit=1, ms=300),
        r(12, "net", lease="l_3", target="bench-r44-bk2-mrsa-0f0f:8080", exit=0, ms=100),
        r(20, "turn", lease="l_3", req=2, status=502, why="upstream_error:ConnectError", ms=30),
        r(29, "turn", lease="l_3", req=3, status=429, why="task_reserve_exhausted"),
        r(
            31,
            "session",
            event="end",
            lease="l_3",
            status="released",
            outcome="nothing",
            cli_end="success",
            asked_wait=True,
        ),
        r(31, "alert", alert="waiting_human", level="warn", key="q_4", why="q_4"),
        r(52, "session", event="start", lease="l_8", role="solve"),
        r(60, "tool", lease="l_8", tool="deliver", ok=False, code="not_final", ms=5),
        r(
            61,
            "turn",
            lease="l_8",
            req=1,
            status=200,
            first_ms=1500,
            ms=9000,
            **{"in": 1000, "out": 100, "cache_read": 90000},
            usd_milli=7,
        ),
        r(80, "tool", lease="l_8", tool="deliver", ok=True, ms=8),
        r(
            81,
            "session",
            event="end",
            lease="l_8",
            status="released",
            outcome="done",
            cli_end="success",
            delivered="partial",
            gate_refusals={"not_final": 1},
        ),
        r(81, "alert", alert="delivered", level="info", key="d_x", why="partial"),
    ]


def test_time_is_split_from_the_ledger_in_the_written_order():
    k = a_run()
    t = ro.time_split(k.events, "p1", end_ts=120 * MIN)
    mins = {s: v / MIN for s, v in t["ms"].items()}
    # 求助一提就算停下等人（会话还没结束也是）；交付之后算交付后停着
    assert mins == {"idle": 2 + 2, "working": 28 + 28, "asked": 20, "delivered": 40}
    assert t["start_ts"] == 0 and t["end_ts"] == 120 * MIN and t["pending_ms"] == 2 * MIN
    assert sum(t["ms"].values()) == 120 * MIN
    part = ro.time_split(k.events, "p1", start_ts=40 * MIN, end_ts=60 * MIN)  # 只算一段
    assert {s: v / MIN for s, v in part["ms"].items()} == {"asked": 10, "idle": 2, "working": 8}
    assert ro.time_split(k.events, "p9") == {"start_ts": None, "end_ts": None, "ms": {}, "pending_ms": 0}


def test_a_follow_up_starts_a_new_round_and_closing_ends_the_count():
    k = a_run()
    k.at(90).add("follow_up", text="接着做")
    l3 = k.at(91).add("lease", "l", kind="solve")
    k.at(95).add("halt")
    k.at(97).add("expire_lease", lease=l3)
    k.at(100).add("close_problem", terminal="closed")
    mins = {s: v / MIN for s, v in ro.time_split(k.events, "p1", end_ts=110 * MIN)["ms"].items()}
    assert mins == {"idle": 2 + 2 + 1, "working": 28 + 28 + 4, "asked": 20, "delivered": 10, "halted": 5, "closed": 10}


def test_each_session_gets_its_requests_tools_and_outbound_and_how_it_ended():
    ss = ro.sessions(rows())
    assert [s["lease"] for s in ss] == ["l_3", "l_8"]
    a, b = ss
    assert (a["minutes"], a["model"], a["status"], a["outcome"], a["asked_wait"]) == (
        29.0,
        "m",
        "released",
        "nothing",
        True,
    )
    assert (a["requests"], a["request_errors"], a["budget_stops"], a["usd_milli"]) == (3, 1, 1, 4)
    assert (
        a["tokens"] == {"in": 5000, "out": 300, "cache_read": 0, "cache_write": 0} and a["net"] == 3 and a["calls"] == 1
    )
    assert (b["delivered"], b["gate_refusals"], b["tool_errors"], b["max_in"], b["first_ms_max"]) == (
        "partial",
        1,
        {"not_final": 1},
        91000,
        1500,
    )


def test_each_session_gets_how_its_context_grew_and_how_the_tail_ran():
    """分量账的动态半边（焚决 22 TN4）：只数成功的请求；尾段是最后 TAIL 次；读缓存占输入的千分比。"""
    a, b = ro.sessions(rows())
    assert a["context"] == {
        "requests": 1,
        "first_in": 5000,
        "last_in": 5000,
        "tail_in": 5000,
        "tail_ms": 4000,
        "tail_first_ms": 900,
        "cache_permille": 0,
    }  # 502 与预算挡下的那两次不算
    assert b["context"]["cache_permille"] == round(1000 * 90000 / 91000) and b["carries"] == {}


def test_a_long_session_shows_its_tail_and_its_carries():
    """一个长会话：输入量一路涨，到线接续了两次（一次模型交了摘要、一次机械包）。尾段只看最后 TAIL 次。"""
    n = TAIL + 5
    rs = [{"n": 1, "ts": 0, "kind": "session", "event": "start", "lease": "l_1", "role": "solve"}]
    for i in range(n):
        rs.append(
            {
                "n": len(rs) + 1,
                "ts": (i + 1) * MIN,
                "kind": "turn",
                "lease": "l_1",
                "req": i + 1,
                "status": 200,
                "in": 1000,
                "cache_read": 10_000 * (i + 1),
                "cache_write": 0,
                "ms": 1000 * (i + 1),
                "first_ms": 100 * (i + 1),
            }
        )
    for mode in ("checkpoint", "mechanical"):
        rs.append(
            {"n": len(rs) + 1, "ts": n * MIN, "kind": "session", "event": "carry", "lease": "l_1", "status": mode}
        )
    (s,) = ro.sessions(rs)
    tail = range(n - TAIL + 1, n + 1)
    c = s["context"]
    assert (c["requests"], c["first_in"], c["last_in"]) == (n, 11_000, 1000 + 10_000 * n)
    assert c["tail_in"] == round(sum(1000 + 10_000 * i for i in tail) / TAIL)
    assert c["tail_ms"] == round(sum(1000 * i for i in tail) / TAIL)
    assert c["tail_first_ms"] == round(sum(100 * i for i in tail) / TAIL)
    assert s["carries"] == {"checkpoint": 1, "mechanical": 1}
    r = ro.readout([], rs, "p1")
    assert r["totals"]["carries"] == 2
    md = ro.markdown(r)
    assert "## 上下文（分量账的动态半边）" in md and "| checkpoint 1、mechanical 1 |" in md


def _turn(n: int, minute: float, size: int, lease: str = "l_1", **f) -> dict:
    row = {"n": n, "ts": int(minute * MIN), "kind": "turn", "lease": lease, "req": n, "status": 200}
    return {**row, "in": 1000, "cache_read": size - 1000, "cache_write": 0, "ms": 2000, "first_ms": 300, **f}


def _carry(minute: float, trigger: str, status: str = "notes", lease: str = "l_1", **f) -> dict:
    row = {"n": 0, "ts": int(minute * MIN), "kind": "session", "event": "carry", "lease": lease}
    return {**row, "status": status, "trigger": trigger, **f}


def a_long_run() -> tuple[list[dict], list[dict]]:
    """一个长会话：开局接上（start）；第 20 分硬线换窗（换窗时上一窗还有一个请求在途，回来得比换窗晚）；
    第 40 分切题换窗（降得不到一半）；第 50 分一个旁路的小请求（不是边界）；第 60 分命令行自己压缩了一次
    （骤降，没有我们的记录）。命令：边界之前跑过的在边界之后又跑，就是重复劳动。"""
    k = Ledger().at(0)
    k.add("open_problem", title="做六道题", goal={"statement": "做六道题", "accept": "open"})

    def run(minute: float, cmd: str, code: int | None = 0) -> None:
        k.at(minute).add("register_artifact", "a", **{"class": "exec", "exec": {"command": cmd, "exit_code": code}})

    def note(minute: float) -> None:
        k.at(minute).add("register_artifact", "a", **{"class": "authored", "media_type": ro.NOTE_MEDIA})

    for i in range(12):  # 硬线之前 12 条：前 2 条在“前 10 条”之外
        run(5 + i, "ls -la" if i in (0, 11) else f"python step{i}.py", 1 if i == 10 else 0)
    note(19)
    run(21, "ls   -la")  # 空白不同也是同一条命令：重复
    run(22, "python step3.py", 2)  # 重复，而且失败
    run(23, "python fresh.py")
    note(39)
    run(41, "python fresh.py")  # 切题之后又跑了切题之前的
    run(61, "python step3.py")  # 命令行自压缩之后
    run(62, "sleep 600", None)  # 没退出的不算失败
    rs = [
        {"n": 0, "ts": 0, "kind": "session", "event": "start", "lease": "l_1", "role": "solve"},
        _carry(0, "start", landing=900),
        _turn(1, 2, 12_000),
        _turn(2, 10, 60_000),
        _turn(3, 19, 100_000),
        _carry(20, "hard", tokens=100_000, landing=4200),
        _turn(4, 20.2, 101_000),  # 上一窗在途的那一次，换窗之后才回来
        _turn(5, 20.5, 15_000),
        _turn(6, 39, 30_000),
        _carry(40, "topic", tokens=30_000, landing=2100),
        _turn(7, 40.5, 18_000),
        _turn(8, 49, 70_000),
        _turn(9, 50, 900),  # 旁路的小请求：下一次又回到原来的大小
        _turn(10, 51, 72_000),
        _turn(11, 59, 90_000, out=900, usd_milli=4),
        _turn(12, 60, 9_000),  # 骤降，没有我们的记录：命令行自己压缩的
        _turn(13, 63, 12_000),
        _turn(14, 64, 1_000),  # 最后一次：之后没有请求，无从判断，不算
        {"n": 0, "ts": 65 * MIN, "kind": "tool", "lease": "l_1", "tool": "show", "ok": True, "list": "activity"},
        {"n": 0, "ts": 65 * MIN, "kind": "tool", "lease": "l_1", "tool": "show", "ok": True, "list": "notes"},
        {"n": 0, "ts": 65 * MIN, "kind": "tool", "lease": "l_1", "tool": "show", "ok": True},
        {"n": 0, "ts": 66 * MIN, "kind": "tool", "lease": "l_1", "tool": "show", "ok": True, "list": "notes"},
    ]
    return k.events, rs


def test_window_switches_are_told_apart_from_the_cli_compacting_by_itself():
    events, rs = a_long_run()
    b = ro.boundaries(rs, events, "p1")
    assert b["switches"] == {"topic": 1, "soft": 0, "hard": 1} and b["cli_compactions"] == 1 and b["starts"] == 1
    assert b["notes"] == 2 and b["lookups"] == {"activity": 1, "notes": 2} and b["commands"] == 18
    hard, topic, cli = b["edges"]
    assert (hard["kind"], hard["mode"], hard["before"], hard["after"], hard["landing"]) == (
        "hard",
        "notes",
        100_000,
        15_000,
        4200,
    )  # 换后的大小跳过还在途的上一窗请求（它和换前一样大，回来得比换窗晚）
    assert (topic["kind"], topic["before"], topic["after"], topic["ts"]) == ("topic", 30_000, 18_000, 40 * MIN)
    assert (cli["kind"], cli["mode"], cli["before"], cli["after"], cli["ts"]) == ("cli", None, 90_000, 9_000, 60 * MIN)
    # 重复劳动：边界之后的头几条里，有几条的命令在边界之前跑过（边界之后才第一次跑的不算）；同一把尺子也量
    # 边界之前的那几条（与那一段之前跑过的比）
    assert (hard["cmds_before"], hard["repeat_before"], hard["fail_before"]) == (10, 1, 1)
    assert (hard["cmds_after"], hard["repeat_after"], hard["fail_after"]) == (6, 3, 1)
    assert (topic["cmds_after"], topic["repeat_after"], topic["fail_after"]) == (3, 2, 0)
    assert (topic["cmds_before"], topic["repeat_before"], topic["fail_before"]) == (10, 3, 2)
    assert (cli["cmds_after"], cli["repeat_after"], cli["fail_after"]) == (2, 1, 0)
    # 逐会话与合计：新起的会话接上不算换窗
    r = ro.readout(events, rs, "p1")
    (s,) = r["sessions"]
    assert s["carries"] == {"notes": 2} and s["starts"] == 1
    assert (r["totals"]["carries"], r["totals"]["starts"]) == (2, 1)
    md = ro.markdown(r)
    assert "我们换窗 2 次（切题 1、软线 0、硬线 1），命令行自己压缩 1 次，新起的会话接上 1 次（不算换窗）。" in md
    assert "进度账记了 2 笔；翻操作清单 1 次、翻进度账 2 次。" in md
    assert "| l_1 | 20.0 | 硬线 | notes | 100000 | 15000 | 10/1/1 | 6/3/1 |" in md
    assert "| l_1 | 60.0 | 命令行自压缩 | — | 90000 | 9000 | 10/3/2 | 2/1/0 |" in md
    blob = json.dumps(r, ensure_ascii=False) + md
    for text in ("ls -la", "step3", "fresh.py", "sleep 600"):
        assert text not in blob  # 命令只比指纹，原文不进读数


def test_a_late_request_from_the_old_window_is_not_a_cli_compaction():
    """换窗时上一窗还在途的请求，回来得比新窗口头两个请求还晚（运行流水按回来的时刻记）：按时刻排它插在新窗口
    中间，后一个小请求看着像又一次骤降。请求按编号（发出的先后）排，这一场只有我们换的那一次。"""
    rs = [
        _turn(9, 15, 60_000),
        _turn(10, 19.9, 75_000),
        _carry(20, "soft", tokens=75_000, landing=18_000),
        _turn(12, 20.2, 12_000),
        _turn(13, 20.4, 13_000),
        _turn(11, 20.6, 76_000),  # 上一窗发出的（编号在前），新窗口两个请求之后才回来
        _turn(14, 20.8, 17_000),
        _turn(15, 22, 30_000),
        _turn(16, 23, 34_000),
    ]
    b = ro.boundaries(rs, [], "p1")
    assert b["switches"] == {"topic": 0, "soft": 1, "hard": 0} and b["cli_compactions"] == 0
    (soft,) = b["edges"]
    assert (soft["kind"], soft["before"], soft["after"]) == ("soft", 75_000, 12_000)
    # 老流水没有请求编号：退回按时刻排（这种迟到的请求那时分不出来，照旧多算一次）
    old = [{k: v for k, v in r.items() if k != "req"} for r in rs]
    assert ro.boundaries(old, [], "p1")["cli_compactions"] == 1
    assert ro._in_sent_order([(2, 50, 9), (1, 70, 8)]) == [(70, 8), (50, 9)]
    assert ro._in_sent_order([(0, 50, 9), (1, 40, 8)]) == [(40, 8), (50, 9)]  # 编号不全：按时刻
    assert ro._in_sent_order([]) == []


def test_a_boundary_says_how_many_minutes_after_the_problem_opened():
    """运行流水与事件账的时刻是墙上的钟：边界一栏的“第几分”从开题那一刻数，不是钟面上的分钟数。"""
    base = 29_900_000 * MIN  # 一个真实量级的钟面时刻
    events, rs = a_long_run()
    events = [{**e, "ts": e["ts"] + base} for e in events]
    rs = [{**r, "ts": r["ts"] + base} for r in rs]
    r = ro.readout(events, rs, "p1")
    assert [e["min"] for e in r["boundaries"]["edges"]] == [20.0, 40.0, 60.0]
    md = ro.markdown(r)
    assert "| l_1 | 20.0 | 硬线 | notes | 100000 | 15000 | 10/1/1 | 6/3/1 |" in md
    assert "| l_1 | 60.0 | 命令行自压缩 | — | 90000 | 9000 | 10/3/2 | 2/1/0 |" in md
    assert [e["min"] for e in ro.boundaries(rs, events, "p1")["edges"]][0] == round((20 * MIN + base) / MIN, 1)


def test_a_side_request_and_the_last_request_are_not_boundaries():
    """旁路的小请求（之后又回到原来的大小）与最后一次请求不算边界；小上下文的涨落也不算。"""
    ts = [(i, s) for i, s in enumerate((30_000, 900, 31_000, 50_000, 800))]
    assert ro._drops(ts) == []
    assert ro._drops([(1, 19_000), (2, 3_000), (3, 4_000)]) == []  # 没到 DROP_MIN
    assert ro._drops([(1, 60_000), (2, 20_000), (3, 22_000)]) == [
        {"ts": 2, "before": 60_000, "after": 20_000, "since": 0, "at": 1}
    ]
    assert ro._drops([(1, 60_000), (2, 31_000), (3, 33_000)]) == []  # 没降过半
    # 没有换窗、没有命令的一场：一栏照出，都是零
    b = ro.boundaries(rows(), a_run().events, "p1")
    assert b["edges"] == [] and b["switches"] == {"topic": 0, "soft": 0, "hard": 0} and b["cli_compactions"] == 0
    assert "| — | — | 没有边界 | — | — | — | — | — |" in ro.markdown(ro.readout(a_run().events, rows(), "p1"))


def test_a_carry_row_without_a_trigger_still_counts_and_says_so():
    """第 1 版接续的流水没有 trigger：照样算换窗，来由记成没记。"""
    rs = [_turn(1, 1, 90_000), {**_carry(2, "hard"), "trigger": None}, _turn(2, 3, 9_000), _turn(3, 4, 10_000)]
    b = ro.boundaries(rs, [], "p1")
    assert b["switches"] == {"topic": 0, "soft": 0, "hard": 0, "?": 1} and b["cli_compactions"] == 0
    assert b["edges"][0]["before"] == 90_000  # 流水没带换前的大小：取换窗之前最后一次请求的


def _tool(minute: float, tool: str = "exec", lease: str = "l_1", **f) -> dict:
    return {"n": 0, "ts": int(minute * MIN), "kind": "tool", "lease": lease, "tool": tool, "ok": True, **f}


def test_what_the_agent_was_told_and_whether_it_then_noted_is_counted():
    """h4.carry@4 起运行流水记下系统随工具返回说了哪一种话（只有枚举值）、换窗那一刻放行过几个请求。读数据此数：
    四种话各说了几次，请它记一笔的那三种说了之后 5 次工具调用之内记没记；到线请它先记一共说了几次；拦下没执行的
    调用几次；换窗时上一窗迟到的请求几次、花了多少。"""
    held = {"ok": False, "code": ro.NOT_RUN}
    rs = [
        _turn(1, 1, 30_000),
        _tool(2, told="moved"),  # 换了工作对象：之后第 2 次调用记了一笔
        _tool(3),
        _tool(4, "checkpoint"),
        _tool(5, told="moved"),  # 没理会：之后 5 次调用里只有一笔被退回的
        _tool(6),
        _tool(7, "checkpoint", ok=False, code="schema_error"),
        _tool(8),
        _tool(9),
        _tool(10),
        _tool(11, "checkpoint"),  # 第 6 次才记：不算
        _turn(2, 12, 70_000),
        _tool(13, told="soft"),
        _tool(14, "checkpoint", lease="l_2"),  # 别的租约记的不算
        _tool(14.5, "checkpoint"),
        _turn(3, 15, 100_000),
        _tool(16, told="ask", **held),  # 到线：这次调用拦下没执行，请它先记一笔
        _tool(17, "checkpoint"),
        _tool(18, told="held", **held),  # 拦着等换窗
        _carry(19, "hard", tokens=100_000, landing=5000, asked=2, held=2, requests=5),
        _turn(6, 19.5, 9_000),
        _turn(5, 19.8, 101_000, usd_milli=7),  # 上一窗发出的（编号不大于换窗时的放行数），换窗之后才回来
        _turn(4, 19.9, 99_000, usd_milli=5),  # 又一个
        _turn(7, 21, 12_000),
        _turn(8, 22, 14_000),
        _turn(9, 23, 15_000),
    ]
    b = ro.boundaries(rs, [], "p1")
    assert b["told"] == {
        "soft": {"said": 1, "noted": 1},
        "moved": {"said": 2, "noted": 1},
        "ask": {"said": 1, "noted": 1},
        "held": {"said": 1, "noted": None},
    }
    assert (b["asked"], b["not_run"], b["late"]) == (2, 2, {"requests": 2, "usd_milli": 12})
    # 上一窗迟到了两个请求：记了放行数就不会把这一次认成命令行自己压缩的，换后的大小也取得准
    assert b["switches"] == {"topic": 0, "soft": 0, "hard": 1} and b["cli_compactions"] == 0
    (edge,) = b["edges"]
    assert (edge["kind"], edge["before"], edge["after"]) == ("hard", 100_000, 9_000)
    md = ro.markdown(ro.readout([], rs, "p1"))
    assert (
        "系统随工具返回说的话（之后 5 次工具调用之内记没记下一笔）：过软线的提醒说了 1 次、其中 1 次之后记了一笔；"
        "换了工作对象的提醒说了 2 次、其中 1 次之后记了一笔；到线拦下调用请它先记一笔说了 1 次、其中 1 次之后记了一笔。"
        "到线请它先记一笔一共说了 2 次（连同续的那一轮）；拦下没执行的调用 2 次，其中拦着等换窗 1 次。"
        "换窗时上一窗迟到的请求：2 次，共 12 毫美元。"
    ) in md
    # 换窗的记录没带放行数（h4.carry@4 之前的流水）：迟到的请求没有数，不是 0；别的照数
    old = [{k: v for k, v in r.items() if k != "requests"} for r in rs]
    b = ro.boundaries(old, [], "p1")
    assert b["late"] is None and b["told"]["moved"] == {"said": 2, "noted": 1}
    assert b["cli_compactions"] == 1  # 没记放行数的老流水：迟到两个请求的这一次照旧分不出来，多算一次
    assert "换窗时上一窗迟到的请求：没有数（流水里没记放行数）。" in ro.markdown(ro.readout([], old, "p1"))
    # 一样都没有（接续关着，或更早的流水）：这一段不出
    events, plain = a_long_run()
    b = ro.boundaries(plain, events, "p1")
    assert b["late"] is None and b["asked"] == 0 and b["not_run"] == 0
    assert all(v["said"] == 0 for v in b["told"].values())
    assert "系统随工具返回说的话" not in ro.markdown(ro.readout(events, plain, "p1"))
    # 迟到的一行只数一次；换过两次窗的，各按各自那一刻的放行数
    twice = [
        _carry(1, "soft", requests=3),
        _turn(3, 1.1, 50_000, usd_milli=2),
        _turn(3, 1.2, 50_000, usd_milli=2),
        _turn(4, 2, 8_000),
        _carry(3, "topic", requests=6),
        _turn(6, 3.1, 40_000, usd_milli=1),
        _turn(7, 4, 9_000),
    ]
    assert ro._late(twice) == {"requests": 2, "usd_milli": 3}


def test_requests_are_binned_by_context_size():
    _, rs = a_long_run()
    got = ro.bins(rs)
    assert [g["below"] for g in got] == [*ro.BINS, None]
    assert [g["requests"] for g in got] == [8, 3, 3, 0]
    top = got[2]
    assert (top["ms_median"], top["first_ms_median"], top["out_median"], top["usd_milli_each"]) == (2000, 300, 0, 1.33)
    assert got[3]["ms_median"] is None
    md = ro.markdown(ro.readout([], rs, "p1"))
    assert "| 0–40000 | 8 | 2.0 | 0.3 | 0 | 0.0 |" in md and "| 120000 以上 | 0 | — | — | — | — |" in md


def test_outbound_groups_by_the_platform_problem_when_given_a_pattern():
    raw = ro.targets(rows())
    assert [g["target"] for g in raw][0] in {
        "bench-r44-bk2-blinders-7c98:1337",
        "bench-r44-bk2-blinders-a1b2:1337",
        "bench-r44-bk2-mrsa-0f0f:8080",
    }
    g = ro.targets(rows(), r"bench-r\d+-(.+)-[0-9a-f]{4}:")
    assert [(x["target"], x["commands"], x["names"], x["ms"]) for x in g] == [
        ("bk2-blinders", 2, 2, 1100),
        ("bk2-mrsa", 1, 1, 100),
    ]
    assert g[0]["first_ts"] == 4 * MIN and g[0]["last_ts"] == 10 * MIN and g[0]["leases"] == ["l_3"]


def test_the_whole_readout_and_its_markdown_carry_no_text_from_the_ledger(tmp_path):
    k = a_run()
    r = ro.readout(k.events, rows(), "p1", end_ts=120 * MIN, group_re=r"bench-r\d+-(.+)-[0-9a-f]{4}:")
    assert (
        r["readout"] == ro.VERSION
        and r["time"]["minutes"]["delivered"] == 40.0
        and r["time"]["share"]["asked"] == round(20 / 120, 3)
    )
    assert r["totals"] == {
        "sessions": 2,
        "requests": 4,
        "request_errors": 1,
        "budget_stops": 1,
        "usd_milli": 11,
        "calls": 3,
        "gate_refusals": 1,
        "net": 3,
        "carries": 0,
        "starts": 0,
    }
    assert r["end_reasons"] == {"released/done/success": 1, "released/nothing/success": 1}
    m = r["milestones"]
    assert [d["outcome"] for d in m["deliveries"]] == ["partial"] and (
        m["asks_wait"],
        m["asks_nowait"],
        m["closed_ts"],
    ) == (1, 1, None)
    assert [a["alert"] for a in r["alerts"]] == ["waiting_human", "delivered"]
    md = ro.markdown(r)
    assert "| 交付后停着 | 40.0 | 33% |" in md and "| bk2-blinders | 2 | 1 | 2 | 1 |" in md and "交付闸退回 1 次" in md
    blob = json.dumps(r, ensure_ascii=False) + md
    for secret in ("这道题的账号", "顺便问一句", "没有人能答", "后两道没做", "做六道题", "连平台"):
        assert secret not in blob  # 求助的话、答复、交付的正文、题面都不进读数


def test_the_command_line_reads_saved_files_and_writes_both_forms(tmp_path, capsys):
    k = a_run()
    (tmp_path / "ev.json").write_text(json.dumps({"events": k.events}, ensure_ascii=False), encoding="utf-8")
    (tmp_path / "p1.jsonl").write_text(
        "".join(json.dumps(x) + "\n" for x in rows()) + '{"n": 99, "ts"', encoding="utf-8"
    )
    out, md = tmp_path / "r.json", tmp_path / "r.md"
    end = "1970-01-01T02:00:00Z"
    assert (
        ro.main(
            [
                "--problem",
                "p1",
                "--events",
                str(tmp_path / "ev.json"),
                "--telemetry",
                str(tmp_path / "p1.jsonl"),
                "--end",
                end,
                "--out",
                str(out),
                "--md",
                str(md),
            ]
        )
        == 0
    )
    got = json.loads(out.read_text(encoding="utf-8"))
    assert (
        got["time"]["end_ts"] == 120 * MIN
        and got["totals"]["sessions"] == 2
        and md.read_text(encoding="utf-8").startswith("# 跑完的读数：p1")
    )
    assert "2 个会话" in capsys.readouterr().out
    assert ro.when("7200000") == 7_200_000 and ro.when(None) is None
    with pytest.raises(SystemExit):
        ro.when("2026-12-08T17:27:29")  # 不带时区的不认


def test_time_boxing_counts_dwell_runs_and_how_soon_a_nudge_moved_it():
    """按题限时一栏（焚决 25 第 4 节）：出站按 --group-re 归一（换了实例还是同一个对象；匹配不上的中继不算对象），
    按先后分趟，一趟算到下一趟头一条出站。提醒说了之后多久换了对象；到最后都没换的记 None。"""
    pat = r"(\w+)-[0-9a-f]{4}:"
    fx = [
        {"n": 1, "ts": 1 * MIN, "kind": "tool", "tool": "exec"},  # 头一个对象之前
        {"n": 1, "ts": 1 * MIN, "kind": "turn", "usd_milli": 9},  # 不归任何对象
        {"n": 2, "ts": 2 * MIN, "kind": "net", "target": "relay:443"},  # 中继：不算对象
        {"n": 3, "ts": 3 * MIN, "kind": "net", "target": "alpha-1a2b:8000"},
        {"n": 4, "ts": 3 * MIN, "kind": "tool", "tool": "exec"},
        {"n": 4, "ts": 4 * MIN, "kind": "turn", "usd_milli": 7},
        {"n": 5, "ts": 10 * MIN, "kind": "net", "target": "alpha-9f8e:8000"},  # 换了实例：同一趟
        {"n": 6, "ts": 10 * MIN, "kind": "tool", "tool": "exec", "nudge": "focus-box", "box": {"nth": 1}},
        {"n": 7, "ts": 14 * MIN, "kind": "net", "target": "beta-0c0c:8080"},
        {"n": 8, "ts": 14 * MIN, "kind": "tool", "tool": "exec"},
        {"n": 8, "ts": 15 * MIN, "kind": "turn", "usd_milli": 5},
        {"n": 8, "ts": 25 * MIN, "kind": "turn", "usd_milli": 2},
        {"n": 9, "ts": 20 * MIN, "kind": "net", "target": "alpha-1a2b:8000"},  # 回来：新的一趟
        {"n": 10, "ts": 30 * MIN, "kind": "tool", "tool": "show", "nudge": "focus-box"},
        {"n": 11, "ts": 40 * MIN, "kind": "session", "event": "end"},
    ]
    f = ro.foci(fx, 1, pat)  # 开题时刻 0 是“不知道”，这里给 1 毫秒
    assert f is not None
    assert f["foci"] == [
        {
            "focus": "alpha",
            "runs": 2,
            "minutes": 31.0,
            "longest_min": 20.0,
            "first_min": 3.0,
            "nudges": 2,
            "usd_milli": 9,
        },
        {
            "focus": "beta",
            "runs": 1,
            "minutes": 6.0,
            "longest_min": 6.0,
            "first_min": 14.0,
            "nudges": 0,
            "usd_milli": 5,
        },
    ]
    assert (f["runs"], f["nudges"], f["moved_after_min"], f["unfocused_share"]) == (3, 2, [4.0, None], 0.25)
    raw = ro.foci(fx, 0)  # 不给正则：每个目标原样一个对象，中继也算
    assert raw is not None and {g["focus"] for g in raw["foci"]} == {
        "relay:443",
        "alpha-1a2b:8000",
        "alpha-9f8e:8000",
        "beta-0c0c:8080",
    }
    assert ro.foci([r for r in fx if r["kind"] != "net"], 0, pat) is None
    md = "\n".join(ro._focus_lines(f))
    assert "| alpha | 31.0 | 2 | 20.0 | 3.0 | 9 | 2 |" in md and "说了之后多久换到别的对象：4.0 分、没换" in md
    assert "没有出站目标可认" in "\n".join(ro._focus_lines(None))


def test_what_the_cli_asked_for_counts_values_and_output_by_effort():
    """焚决 26 QY1：成功的请求按思考力度分开数次数与输出均值；思考开关、输出上限各取值几次；
    没有 effort 这一栏的请求（旧版本）与失败的请求不算；一条都没有即 None，排版照说。"""
    rows = [
        {"kind": "turn", "status": 200, "out": 100, "effort": "-", "thinking": "enabled", "max_out": 32000},
        {"kind": "turn", "status": 200, "out": 300, "effort": "-", "thinking": "enabled", "max_out": 32000},
        {"kind": "turn", "status": 200, "out": 50, "effort": "low", "thinking": "-", "max_out": 8000},
        {"kind": "turn", "status": 200, "out": 999},  # 代理还没记的版本
        {"kind": "turn", "status": 429, "effort": "high"},
        {"kind": "tool", "effort": "high"},
    ]
    a = ro.asks(rows)
    assert a == {
        "requests": 3,
        "effort": {"-": {"requests": 2, "out_mean": 200}, "low": {"requests": 1, "out_mean": 50}},
        "thinking": {"-": 1, "enabled": 2},
        "max_out": {"8000": 1, "32000": 2},
    }
    md = "\n".join(ro._ask_lines(a))
    assert "| low | 1 | 50 |" in md and "enabled 2 次" in md and "32000 2 次" in md
    assert ro.asks(rows[3:]) is None and "没有这几栏" in "\n".join(ro._ask_lines(None))
