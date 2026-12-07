"""试火台到时停题，在整套方案分析实例上走一遍（现行设计第 1 步 1g 的后一半）。

「到时停题」的设计只立在一件事上：以人的令牌关掉一道题之后，实例自己会把这道题在途的会话停掉。这里不用替身
验这件事：`scripts/stack.py` 整套起来（图服务、司南、会话运行器、端点代理、假上游），试火台经 HTTP 开一道方案
分析，会话跑到一次模型调用上卡住（假上游不回话），到了时限试火台去停，然后看实例这一侧：题关了、租约结束了、
会话的进程没了、此后没有新的模型调用，迟到的交付进不来。

量具不 import 组件；这里同时用到两边，所以放在 tests/integration。
"""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "adapter" / "tests"))

from stack import Stack, StackConfig  # noqa: E402
from tunshi_rig import cases  # noqa: E402

from liangju import shihuotai  # noqa: E402
from paoding_fenjue import shapes  # noqa: E402
from paoding_fenjue.contract import GONGFA_ENV, engine_gongfa_path  # noqa: E402


@pytest.fixture
def engine_env(monkeypatch):
    monkeypatch.setenv(GONGFA_ENV, str(engine_gongfa_path()))
    shapes.gongfa.cache_clear()
    yield
    monkeypatch.delenv(GONGFA_ENV, raising=False)
    shapes.gongfa.cache_clear()


class Held:
    """假上游：每一次模型调用都卡住不回，直到测试放行。记下来过几次。"""

    def __init__(self) -> None:
        self.calls, self.arrived, self.go = 0, threading.Event(), threading.Event()

    def __call__(self, body):
        self.calls += 1
        self.arrived.set()
        self.go.wait(60)
        return {"status": 500, "body": {"type": "error", "error": {"type": "held", "message": "测试放行"}}}


def stand_up(tmp_path, **over) -> Stack:
    p = tmp_path / "config.yaml"
    cfg = {
        "backend": {"kind": "fake", "model": "claude-sonnet-5-5"},
        "executor": "none",
        "poll_s": 0.1,
        "analysis": {"enabled": True, "canaries": cases.CANARIES},
    }
    p.write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")
    return Stack(StackConfig.load(tmp_path / "home", p, port=0, static_dir=None, **over))


def active(s: Stack, pid: str) -> list[str]:
    return sorted(k for k, v in s.graph.state["leases"].items() if v["problem_id"] == pid and v["active"])


def test_closing_a_problem_at_the_time_limit_really_stops_its_session(tmp_path, engine_env, monkeypatch):
    monkeypatch.setattr(shihuotai, "POLL_S", 0.1)
    monkeypatch.setattr(shihuotai, "STOP_POLL_S", 0.1)
    s = stand_up(tmp_path)
    held = s.upstream.reply = Held()
    url = s.start()
    try:
        inst = shihuotai.Instance.parse(f"{url},{s.cfg.home}")
        pid = "st-stop-1"
        snapshot = shihuotai.archive(cases.HERE / "alpha" / "code")
        shihuotai.open_problem(inst, pid, "这个仓库的重试是怎么做的？", snapshot, 20_000, "dry_run", 14_400)
        assert held.arrived.wait(60), "会话没有跑到模型调用上"
        (lease,) = active(s, pid)
        proc = s.runner.live[lease]["proc"]
        assert proc.poll() is None  # 会话的进程活着，卡在那一次调用上
        assert shihuotai.in_flight(shihuotai.events_of(inst, pid)) == [lease]  # 试火台从事件里读到的是同一条

        # 到了时限：还没有交付
        assert shihuotai.wait(inst, pid, 0.5, threading.Event()) == "watchdog"
        st = shihuotai.stop(inst, pid, "watchdog")
        assert (st["result"], st["failure"], st["late_delivery"]) == ("stopped", None, False), st
        assert st["seconds"] < shihuotai.STOP_WAIT_S

        # 实例这一侧：题关了，租约结束了，会话的进程没了
        p = s.graph.state["problems"][pid]
        assert p["closed"] and active(s, pid) == []
        assert proc.poll() is not None
        kinds = [e["kind"] for e in shihuotai.events_of(inst, pid)]
        assert "close_problem" in kinds and "deliver" not in kinds
        assert kinds.index("close_problem") < len(kinds) - 1 - kinds[::-1].index("release")  # 先关题，会话随后才收场

        # 此后没有新的模型调用：放行卡住的那一次，等几轮调度，上游再没有人来
        before = held.calls
        held.go.set()
        time.sleep(1.5)
        assert held.calls == before and active(s, pid) == []
        assert not any(
            v["problem_id"] == pid and v["issued_seq"] > p["closed_seq"] for v in s.graph.state["leases"].values()
        )

        # 再停一次：已经关了、没有在途的，什么都不用做
        assert shihuotai.stop(inst, pid, "watchdog")["result"] == "not_needed"
    finally:
        held.go.set()
        s.stop()


R1 = {"resource": "net", "pattern": "127.0.0.1:9", "actions": ["connect"], "risk": "r1"}


def test_the_soft_line_copied_here_is_the_instance_watchdog_s():
    """试火台不 import 组件，墙钟九成这个数是抄的哮天犬的常量。两处有一处改了，这条就红：墙钟取时限除以软线，
    才保证实例的收尾提醒与关题都在试火台的时限之后。"""
    from paoding_watchdog.dog import SOFT_LINE

    assert shihuotai.INSTANCE_SOFT_LINE == SOFT_LINE
    assert shihuotai.wall_for(3600) * SOFT_LINE >= 3600 + shihuotai.WALL_MARGIN_S


def open_r1(s: Stack, monkeypatch, pid: str, wall_s: int) -> tuple[shihuotai.Instance, str]:
    """经 HTTP 开一道方案分析，开题时多给一条 r1 的范围规则：画像随范围里最高的风险算，四顾清单非空，人的令牌
    关不掉。回实例与会话的租约。"""
    real = shihuotai._http

    def with_r1(inst, path, body=None, raw=None, timeout=120):
        if path == "/v1/problems" and body:
            for op in body["ops"]:
                if op["op"] == "open_problem":
                    op["body"]["scope"] = [*op["body"]["scope"], R1]
        return real(inst, path, body, raw, timeout)

    monkeypatch.setattr(shihuotai, "_http", with_r1)
    inst = shihuotai.Instance.parse(f"{s.url},{s.cfg.home}")
    snapshot = shihuotai.archive(cases.HERE / "alpha" / "code")
    shihuotai.open_problem(inst, pid, "这个仓库的重试是怎么做的？", snapshot, 20_000, "dry_run", wall_s)
    assert s.upstream.reply.arrived.wait(60), "会话没有跑到模型调用上"
    p = s.graph.state["problems"][pid]
    assert p["profile"]["reversibility"] == "r1" and p["budget"]["wall_s"] == wall_s
    (lease,) = active(s, pid)
    return inst, lease


def no_more_calls(s: Stack, held: Held, pid: str) -> None:
    """放行卡住的那次调用，等几轮调度：上游再没有人来，也没有在途的会话。"""
    before = held.calls
    held.go.set()
    time.sleep(1.5)
    assert held.calls == before and active(s, pid) == []


def test_a_problem_people_cannot_close_is_closed_by_the_instance_wall(tmp_path, engine_env, monkeypatch):
    """结局之一：人的令牌关题被拒，会话没有在墙钟之前交付，实例的哮天犬到墙钟终止会话并关题。

    九成墙钟时实例会叫会话收尾，会话交不交得出东西、赶不赶得上墙钟，看机器快慢。这条要的是「没赶上」那一种，
    所以把实例叫收尾的那一下拦掉，结局就与机器快慢无关；「赶上了」的那一种在下一条。"""
    monkeypatch.setattr(shihuotai, "POLL_S", 0.1)
    monkeypatch.setattr(shihuotai, "STOP_POLL_S", 0.1)
    s = stand_up(tmp_path, dog_interval_s=0.3)
    held = s.upstream.reply = Held()
    monkeypatch.setattr(s.runner, "soft_line", lambda lease_id: None)
    s.start()
    try:
        inst, lease = open_r1(s, monkeypatch, "st-stop-wall", 4)
        proc = s.runner.live[lease]["proc"]
        assert shihuotai.wait(inst, "st-stop-wall", 1.0, threading.Event()) == "watchdog"  # 试火台的时限先到
        st = shihuotai.stop(inst, "st-stop-wall", "watchdog", to_wall=True)
        assert "四顾清单非空" in st["refused"]  # 人的令牌关不掉
        assert (st["result"], st["ended"], st["failure"], st["late_delivery"]) == ("stopped", "closed", None, False)
        assert st["closed_by"]["actor"].startswith("watchdog:") and st["closed_by"]["reason"] == "wall_s"
        p = s.graph.state["problems"]["st-stop-wall"]
        assert p["closed"] and active(s, "st-stop-wall") == [] and proc.poll() is not None
        no_more_calls(s, held, "st-stop-wall")
        late = [v for v in s.graph.state["leases"].values() if v["issued_seq"] > p["closed_seq"]]
        assert [v for v in late if v["problem_id"] == "st-stop-wall"] == []
        assert shihuotai.stop(inst, "st-stop-wall", "watchdog")["result"] == "not_needed"
    finally:
        held.go.set()
        s.stop()


def test_a_problem_that_delivers_before_the_wall_is_left_waiting_and_counts_as_stopped(
    tmp_path, engine_env, monkeypatch
):
    """结局之二：人的令牌关题被拒，会话在墙钟之前交付了，题进入等人（开放道交付之后等人的时间不算墙钟，实例
    不会再关它）。不再跑、不再花钱：记「停住，交付后等人」，不是停失败。

    实例叫收尾的那一下在这里由测试直接发（与哮天犬九成墙钟时调的是同一个入口），墙钟设得远，结局就与机器快慢
    无关。"""
    monkeypatch.setattr(shihuotai, "POLL_S", 0.1)
    monkeypatch.setattr(shihuotai, "STOP_POLL_S", 0.1)
    monkeypatch.setattr(shihuotai, "STOP_SETTLE_S", 1.0)
    s = stand_up(tmp_path, dog_interval_s=0.3)
    held = s.upstream.reply = Held()
    s.start()
    try:
        inst, lease = open_r1(s, monkeypatch, "st-stop-wait", 600)
        proc = s.runner.live[lease]["proc"]
        assert shihuotai.wait(inst, "st-stop-wait", 1.0, threading.Event()) == "watchdog"
        s.runner.soft_line(lease)  # 实例叫会话收尾交付
        st = shihuotai.stop(inst, "st-stop-wait", "watchdog", to_wall=True)
        assert "四顾清单非空" in st["refused"]
        assert (st["result"], st["ended"], st["failure"]) == ("stopped", "delivered_waiting", None), st
        assert st["late_delivery"] is True and st["closed_by"] is None
        assert st["seconds"] < shihuotai.STOP_WAIT_S  # 没有空等到墙钟
        p = s.graph.state["problems"]["st-stop-wait"]
        assert not p.get("closed") and active(s, "st-stop-wait") == [] and proc.poll() is not None
        no_more_calls(s, held, "st-stop-wait")
        kinds = [e["kind"] for e in shihuotai.events_of(inst, "st-stop-wait")]
        assert "deliver" in kinds and "close_problem" not in kinds
        # 再核一遍（接着跑之前就是这样核的）：仍是交付后等人，不算停失败
        again = shihuotai.stop(inst, "st-stop-wait", "recheck", settle_s=0.5)
        assert (again["result"], again["ended"]) == ("stopped", "delivered_waiting")
    finally:
        held.go.set()
        s.stop()
