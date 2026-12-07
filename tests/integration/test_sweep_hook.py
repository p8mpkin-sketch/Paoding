"""巡查的清扫钩子（scripts/stack.py 的 Stack._sweep 与 Stack._lease_ended_s）。

钩子里有三段：原有的孤儿清扫（属主进程已死的），执行层按租约标签的回收，和任务级环境的料理
（认领、题关了或账上没有的销毁、等人久了的休眠）。三段互不牵连——后两段出错不耽误别的，也不抛给巡查循环
（循环里还有过期回收与预算检查）；原有清扫出的环境故障照旧抛。
“这个租约在本实例账上结束多久了”“这道题现在怎样”都由组装层答，执行层不读事件账。
"""

from __future__ import annotations

import logging
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "adapter" / "tests"))

import stack  # noqa: E402
from adapter_rig import graph, lease_bootstrap, rig, upstream  # noqa: E402,F401  fixture
from stack import Stack, StackConfig  # noqa: E402


class Exec:
    """执行层的替身：只记 reclaim 被怎么叫的。"""

    def __init__(self, fault: Exception | None = None):
        self.fault, self.seen = fault, []

    def reclaim(self, lease_ended, grace_s):
        self.seen.append((lease_ended, grace_s))
        if self.fault:
            raise self.fault
        return ["pd-b"]


class Envs:
    """任务级环境那一层的替身：只记 tend 被怎么叫的。"""

    def __init__(self, fault: Exception | None = None):
        self.fault, self.seen = fault, []

    def tend(self, view, hibernate_s, close_grace_s):
        self.seen.append((view, hibernate_s, close_grace_s))
        if self.fault:
            raise self.fault
        return ["pdt-c"]


def hook(ex: Exec, grace: float = 60.0, envs: Envs | None = None) -> SimpleNamespace:
    cfg = SimpleNamespace(reclaim_grace_s=grace, env_hibernate_s=1800.0, env_close_grace_s=600.0)
    me = SimpleNamespace(executor=ex, cfg=cfg, taskenvs=envs)
    me._lease_ended_s = lambda lid: None
    me._task_state = lambda pid: None
    return me


def test_the_hook_runs_both_and_passes_the_configured_grace(monkeypatch):
    monkeypatch.setattr(stack, "sweep_orphans", lambda: ["pd-a"])
    ex = Exec()
    me = hook(ex, grace=7.5)
    assert Stack._sweep(me) == ["pd-a", "pd-b"]
    assert ex.seen == [(me._lease_ended_s, 7.5)]


def test_the_grace_is_a_config_item_and_defaults_to_a_minute(tmp_path):
    assert StackConfig.load(tmp_path).reclaim_grace_s == 60.0
    (tmp_path / "config.yaml").write_text("reclaim_grace_s: 5\n")
    assert StackConfig.load(tmp_path).reclaim_grace_s == 5.0


def test_a_fault_in_the_new_reclaim_does_not_touch_the_old_sweep(monkeypatch, caplog):
    monkeypatch.setattr(stack, "sweep_orphans", lambda: ["pd-a"])
    with caplog.at_level(logging.ERROR):
        assert Stack._sweep(hook(Exec(RuntimeError("回收里的缺陷")))) == ["pd-a"]  # 不抛：巡查照常
    assert any("按租约标签回收出错" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("fault", [OSError("docker 不在"), subprocess.TimeoutExpired(["docker"], 120)])
def test_a_fault_in_the_old_sweep_still_surfaces_but_the_reclaim_has_run(monkeypatch, fault):
    def boom():
        raise fault

    monkeypatch.setattr(stack, "sweep_orphans", boom)
    ex = Exec()
    with pytest.raises(type(fault)):  # 与改动前一样交给巡查循环去记
        Stack._sweep(hook(ex))
    assert len(ex.seen) == 1  # 原有清扫挂了，按租约回收照做


def test_lease_ended_answers_from_this_instances_books(rig, graph, monkeypatch):  # noqa: F811
    me = SimpleNamespace(graph=graph, _lease_end_ts={})
    assert Stack._lease_ended_s(me, "l_404") is None  # 账上查不到（别的实例的租约、编造的标签）
    lid = lease_bootstrap(graph)
    assert Stack._lease_ended_s(me, lid) is None  # 仍在途
    out = graph.submit("tok-sinan", "p1", "rel", [{"op": "release", "body": {"lease": lid, "outcome": "nothing"}}])
    assert out["ok"], out
    l = graph.state["leases"][lid]
    (ev,) = graph.events("p1", l["ended_seq"] - 1, limit=1, upto=l["ended_seq"])
    monkeypatch.setattr(stack.time, "time", lambda: (ev["ts"] + 42_500) / 1000)
    assert Stack._lease_ended_s(me, lid) == 42.5  # 已结束：离结束那条事件多少秒
    monkeypatch.setattr(stack.time, "time", lambda: (ev["ts"] + 90_000) / 1000)
    assert Stack._lease_ended_s(me, lid) == 90.0 and me._lease_end_ts == {lid: ev["ts"]}  # 结束时刻只查一次


def test_the_hook_tends_task_environments_with_the_configured_times(monkeypatch):
    monkeypatch.setattr(stack, "sweep_orphans", lambda: ["pd-a"])
    ex, envs = Exec(), Envs()
    me = hook(ex, envs=envs)
    me.cfg.env_hibernate_s, me.cfg.env_close_grace_s = 90.0, 15.0
    assert Stack._sweep(me) == ["pd-a", "pd-b", "pdt-c"]
    assert envs.seen == [(me._task_state, 90.0, 15.0)]


def test_the_environment_times_are_config_items_with_defaults(tmp_path):
    cfg = StackConfig.load(tmp_path)
    assert (cfg.env_hibernate_s, cfg.env_close_grace_s) == (1800.0, 600.0)
    (tmp_path / "config.yaml").write_text("env_hibernate_s: 120\nenv_close_grace_s: 30\n")
    cfg = StackConfig.load(tmp_path)
    assert (cfg.env_hibernate_s, cfg.env_close_grace_s) == (120.0, 30.0)


def test_a_fault_in_tending_does_not_touch_the_other_two(monkeypatch, caplog):
    monkeypatch.setattr(stack, "sweep_orphans", lambda: ["pd-a"])
    ex = Exec()
    with caplog.at_level(logging.ERROR):
        assert Stack._sweep(hook(ex, envs=Envs(RuntimeError("料理里的缺陷")))) == ["pd-a", "pd-b"]  # 不抛
    assert any("任务级环境的料理出错" in r.getMessage() for r in caplog.records)


def test_a_fault_in_the_reclaim_does_not_stop_the_tending(monkeypatch):
    monkeypatch.setattr(stack, "sweep_orphans", lambda: [])
    envs = Envs()
    assert Stack._sweep(hook(Exec(RuntimeError("回收里的缺陷")), envs=envs)) == ["pdt-c"]
    assert len(envs.seen) == 1


def test_a_fault_in_the_old_sweep_surfaces_after_the_tending_has_run(monkeypatch):
    def boom():
        raise OSError("docker 不在")

    monkeypatch.setattr(stack, "sweep_orphans", boom)
    envs = Envs()
    with pytest.raises(OSError):
        Stack._sweep(hook(Exec(), envs=envs))
    assert len(envs.seen) == 1


def test_one_data_directory_is_one_realm_however_it_is_spelled(tmp_path, monkeypatch):
    home = tmp_path / "data"
    home.mkdir()
    a = stack.realm_of(home)
    assert len(a) == 12 and a == stack.realm_of(home)  # 重启多少次都是它
    monkeypatch.chdir(tmp_path)
    assert stack.realm_of(Path("data")) == a == stack.realm_of(home / ".." / "data")  # 相对的、绕路的写法是同一套
    assert stack.realm_of(tmp_path / "other") != a  # 换一个目录就是另一套


def test_task_state_answers_from_this_instances_books(rig, graph, monkeypatch):  # noqa: F811
    me = SimpleNamespace(graph=graph, _close_ts={})
    assert Stack._task_state(me, "p_404") == stack.TaskState(exists=False)  # 账上没有这道题
    assert Stack._task_state(me, "p1") == stack.TaskState()  # 开着、不在等人
    monkeypatch.setattr(stack, "waiting_since", lambda st, pid: 5_000)
    monkeypatch.setattr(stack.time, "time", lambda: 65.0)
    assert Stack._task_state(me, "p1") == stack.TaskState(waiting_s=60.0)  # 等人：从停下那一刻算
    monkeypatch.setattr(stack.time, "time", lambda: 1.0)
    assert Stack._task_state(me, "p1") == stack.TaskState(waiting_s=0.0)  # 钟往回拨了也不出负数
    assert graph.submit("tok-human", "p1", "close", [{"op": "close_problem", "body": {}}])["ok"]
    p = graph.state["problems"]["p1"]
    (ev,) = graph.events("p1", p["closed_seq"] - 1, limit=1, upto=p["closed_seq"])
    monkeypatch.setattr(stack.time, "time", lambda: (ev["ts"] + 12_500) / 1000)
    assert Stack._task_state(me, "p1") == stack.TaskState(closed_s=12.5)  # 关了：离关题那条事件多少秒
    monkeypatch.setattr(stack.time, "time", lambda: (ev["ts"] + 700_000) / 1000)
    assert Stack._task_state(me, "p1") == stack.TaskState(closed_s=700.0) and me._close_ts == {"p1": ev["ts"]}


def test_a_closed_task_whose_closing_moment_cannot_be_read_is_left_alone(rig, graph, monkeypatch):  # noqa: F811
    assert graph.submit("tok-human", "p1", "close", [{"op": "close_problem", "body": {}}])["ok"]
    me = SimpleNamespace(graph=SimpleNamespace(state=graph.state, events=lambda *a, **k: []), _close_ts={})
    assert Stack._task_state(me, "p1") is None  # 不知道关了多久：这一轮不碰


def test_the_stacks_own_ports_reach_the_task_environments_and_the_gateway_image_is_a_config_item(tmp_path):
    """出口网关对“到私网地址的、焚决自己的服务口”硬拒：这几个口由组装层在服务起来之后告诉任务级环境那一层。"""
    envs = SimpleNamespace(reserved=())
    me = SimpleNamespace(taskenvs=envs)
    Stack._own_ports(me, 40123, 40124)  # 端点代理与工具端点先起
    Stack._own_ports(me, 8000, 40123)  # 图服务后起；重复的只记一次
    assert envs.reserved == (8000, 40123, 40124)
    Stack._own_ports(SimpleNamespace(taskenvs=None), 1)  # 没有执行层：什么也不做
    assert StackConfig.load(tmp_path).gateway_image == ""  # 缺省：执行层自己的那个
    (tmp_path / "config.yaml").write_text("executor:\n  kind: docker\n  gateway_image: mirror.local/gw:2\n")
    assert StackConfig.load(tmp_path).gateway_image == "mirror.local/gw:2"
