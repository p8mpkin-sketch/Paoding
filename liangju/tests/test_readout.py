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
