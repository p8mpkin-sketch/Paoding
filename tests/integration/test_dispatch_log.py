"""调度循环收回会话记录时逐条记日志（scripts/stack.py 的 collect_logged）。

cz 2026-11-26 真系统：一个会话起沙箱失败，日志里没有一行。原因之一是调度循环在“有会话在途就等”的那一处
收回了记录却没有接返回值；会话几乎总是在这段等待里结束，所以“会话结束”一行（正常结束的也一样）经常没有。
现在循环里收回记录只走 collect_logged 一个口子。
"""

from __future__ import annotations

import inspect
import logging
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "adapter" / "tests"))

from adapter_rig import graph, rig, upstream  # noqa: E402,F401  fixture
from stack import Stack, _said, collect_logged  # noqa: E402

from paoding_adapter.contract import Telemetry  # noqa: E402
from paoding_sinan.contract import Sinan, SinanConfig  # noqa: E402


class Runner:
    """会话后端的替身：等放行再结束，正常返回一条记录，或者抛出（会话线程崩了）。"""

    def __init__(self, crash: bool):
        self.crash, self.go = crash, threading.Event()

    def run(self, pid, lid, *, statement):
        assert self.go.wait(10)
        if self.crash:
            raise RuntimeError("会话线程炸了")
        return SimpleNamespace(status="released", release={"outcome": "nothing"})


@pytest.mark.parametrize("crash", [False, True])
def test_a_record_collected_while_waiting_is_logged(rig, graph, caplog, crash):  # noqa: F811
    runner = Runner(crash)
    sinan = Sinan(SinanConfig(token="tok-sinan", ttl_s=600, max_sessions=1), graph, graph, rig.blobs, runner)
    L = logging.getLogger("paoding.test.sinan")
    try:
        r = sinan.dispatch("p1")
        assert "started" in r, r
        with caplog.at_level(logging.INFO, logger=L.name):
            assert collect_logged(sinan, L, "p1", 0) == [] and caplog.records == []  # 循环顶上：还在途，没有可记的
            assert sinan.in_flight()
            threading.Timer(0.2, runner.go.set).start()
            (done,) = collect_logged(sinan, L, "p1", 10)  # 循环底下：等到它结束——收回的这一条要记
        (line,) = [rec.getMessage() for rec in caplog.records]
        assert line.startswith(f"p1 bootstrap 会话结束：租约 {r['lease']}，")
        if crash:
            assert done["status"] == "crashed" and "crashed，release=None（RuntimeError: 会话线程炸了）" in line
        else:
            assert done["status"] == "released" and line.endswith("released，release=nothing")
        assert caplog.records[0].lease_id == r["lease"] and caplog.records[0].problem_id == "p1"
        assert collect_logged(sinan, L, "p1", 0) == []  # 下一圈：已经收过、记过，不重复
    finally:
        runner.go.set()
        sinan.close()


def test_the_dispatch_loop_collects_only_through_the_logging_door():
    """调度循环里不能再有直接调 sinan.collect 的地方（那样收走的记录就不进日志）。"""
    src = inspect.getsource(Stack._sinan_loop)
    assert "sinan.collect(" not in src and src.count("collect_logged(sinan, L, pid") == 3


# ---------------------------------------------------------------- 运行流水（19 YH12）


def test_a_collected_session_also_goes_into_the_run_log(rig, graph, tmp_path):  # noqa: F811
    runner = Runner(False)
    tel = Telemetry(tmp_path)
    sinan = Sinan(SinanConfig(token="tok-sinan", ttl_s=600, max_sessions=1), graph, graph, rig.blobs, runner)
    try:
        r = sinan.dispatch("p1")
        runner.go.set()
        (done,) = collect_logged(sinan, logging.getLogger("paoding.test.sinan"), "p1", 10, tel)
        (row,) = tel.read("p1")["items"]
        assert row["kind"] == "sched" and row["event"] == "collected"
        assert (row["lease"], row["role"], row["why"]) == (r["lease"], "bootstrap", "released")
    finally:
        runner.go.set()
        sinan.close()


def test_what_the_scheduler_decided_is_a_reason_code_not_a_sentence():
    assert _said({"wait": "capacity"}) == {"event": "wait", "why": "capacity"}
    assert _said({"wait": "backoff", "retry": 2, "wait_s": 60, "why": "上游 402：余额不足"}) == {
        "event": "wait",
        "why": "backoff",
        "retry": 2,
        "wait_s": 60,
    }
    assert _said({"stop": "needs_human", "items": [{"target": "q_5844"}]}) == {"event": "stop", "why": "needs_human"}
    assert _said({"stop": "over_budget", "detail": "预算不够"}) == {"event": "stop", "why": "over_budget"}


def test_the_watchdog_actions_go_into_the_run_log_once_each(tmp_path):
    tel = Telemetry(tmp_path)
    me = SimpleNamespace(
        telemetry=tel,
        graph=SimpleNamespace(state={"leases": {"l_3": {"problem_id": "p1"}, "l_4": {"problem_id": "p2"}}}),
        _limits_said=set(),
    )
    report = SimpleNamespace(
        expired=["l_4"],
        soft=["l_3", "l_gone"],
        killed=[("l_3", "wall_s")],
        closed=["p2"],
        limits=[("p1", "problem_budget")],
        alerts=[{"alert": "backend_unhealthy", "backend": "default", "fail_rate": 0.8, "window": 5}],
    )
    Stack._dog_telemetry(me, report)
    Stack._dog_telemetry(
        me, SimpleNamespace(**{**vars(report), "expired": [], "soft": [], "killed": [], "closed": [], "alerts": []})
    )
    p1 = [(x["action"], x.get("lease"), x.get("why")) for x in tel.read("p1")["items"]]
    assert p1 == [("soft", "l_3", None), ("killed", "l_3", "wall_s"), ("limit", None, "problem_budget")]
    p2 = [(x["action"], x.get("lease")) for x in tel.read("p2")["items"]]
    assert p2 == [("expired", "l_4"), ("closed", None)]
    assert [(x["action"], x["why"]) for x in tel.read("_stack")["items"]] == [("unhealthy", "default")]


def test_the_run_log_endpoint_reads_one_kind_and_refuses_what_it_does_not_know(tmp_path):
    """GET /v1/problems/<题>/telemetry 的 kind（任务页的告警条只读 alert）：不认得的种类、不是整数的游标回 400，
    没有的题回 404；_stack 那一份不算题，照读。"""
    from stack import BadBody, MountError

    tel = Telemetry(tmp_path)
    tel.emit("p1", "tool", tool="exec", ok=True)
    tel.emit("p1", "alert", alert="no_session", level="warn", key="1")
    me = SimpleNamespace(telemetry=tel, graph=SimpleNamespace(state={"problems": {"p1": {}}}))
    got = Stack._telemetry(me, {"pid": "p1", "kind": "alert"}, None)
    assert [x["alert"] for x in got["items"]] == ["no_session"] and got["next_after"] == 2
    assert len(Stack._telemetry(me, {"pid": "p1"}, None)["items"]) == 2
    with pytest.raises(BadBody):
        Stack._telemetry(me, {"pid": "p1", "kind": "nonsense"}, None)
    with pytest.raises(BadBody):
        Stack._telemetry(me, {"pid": "p1", "after": "x"}, None)
    with pytest.raises(MountError) as e:
        Stack._telemetry(me, {"pid": "p9"}, None)
    assert e.value.status == 404
    assert Stack._telemetry(me, {"pid": "_stack", "kind": "dog"}, None)["items"] == []
