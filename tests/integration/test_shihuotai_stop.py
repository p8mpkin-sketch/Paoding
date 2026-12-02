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


def stand_up(tmp_path) -> Stack:
    p = tmp_path / "config.yaml"
    cfg = {
        "backend": {"kind": "fake", "model": "claude-sonnet-5-5"},
        "executor": "none",
        "poll_s": 0.1,
        "analysis": {"enabled": True, "canaries": cases.CANARIES},
    }
    p.write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")
    return Stack(StackConfig.load(tmp_path / "home", p, port=0, static_dir=None))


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
        shihuotai.open_problem(inst, pid, "这个仓库的重试是怎么做的？", snapshot, 20_000, "dry_run")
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
