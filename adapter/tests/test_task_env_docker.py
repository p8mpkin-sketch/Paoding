"""做完模型的求解会话在真的任务级环境里（执行模型重做 17 §6.5、§6.7；体质变更 006-13、006-14 的适配层一侧）。

假 CLI 走真的代理、真的工具端点、真的图服务；执行层是真的 TaskEnvs（真容器、真出口网关）。看智能体实际读到的：
到时转后台的那句话与任务号、跑完的通知与它的留档、环境没了之后的那句话（不是“内部错误：SandboxGone”）、
两个会话之间环境与工作区都在。要本机有 Docker 与出口网关的镜像（`paoding-gateway:1`），CI 的 checks 任务里有。
"""

from __future__ import annotations

import json
import subprocess
import time
import uuid

import pytest
from adapter_rig import IMAGE, Rig, docker_ok, make_graph, upstream  # noqa: F401  fixture
from test_solve import lease_solve, open_lane
from test_task_env_session import CONT, init_tools, results

from paoding_executor.contract import DockerExecutor, Limits, TaskEnvs

GW = "paoding-gateway:1"
EXEC, JOBS, ENV, DELIVER = (f"mcp__paoding__{t}" for t in ("exec", "jobs", "env", "deliver"))


def gateway_ok() -> bool:
    try:
        return subprocess.run(["docker", "image", "inspect", GW], capture_output=True).returncode == 0
    except OSError:
        return False


pytestmark = pytest.mark.skipif(not (docker_ok() and gateway_ok()), reason="要 Docker 与出口网关的镜像")


@pytest.fixture
def live(tmp_path, upstream):  # noqa: F811
    realm = "a" + uuid.uuid4().hex[:8]
    g = make_graph(tmp_path, CONT)
    rig = Rig(tmp_path, g, upstream)
    rig.statement = "在环境里算点东西。"
    open_lane(g, statement=rig.statement)
    te = TaskEnvs(DockerExecutor(g, rig.blobs, "tok-exec"), realm, tmp_path / "state", gateway_image=GW)
    rig.cfg.task_envs = te
    rig.cfg.bases = {"basic": IMAGE}
    rig.cfg.packages = lambda: ()
    rig.cfg.env_limits = Limits(cpu=1.0, mem_mb=512, pids=256, wall_s=0)
    yield g, rig, te
    rig.close()
    te.destroy("p1")
    for net in subprocess.run(
        ["docker", "network", "ls", "-q", "--filter", f"label=paoding.realm={realm}"], capture_output=True, text=True
    ).stdout.split():
        subprocess.run(["docker", "network", "rm", net], capture_output=True)


def test_a_slow_command_goes_to_the_background_and_its_record_is_evidence(live):
    g, rig, _ = live
    rig.script(
        [
            {"tool": EXEC, "input": {"cmd": "sleep 3; echo built", "wait_s": 1}},
            {"tool": JOBS, "input": {"action": "wait", "job": "$r0.job", "wait_s": 30}},
            {"tool": EXEC, "input": {"cmd": "echo after"}},
            {
                "tool": DELIVER,
                "input": {
                    "outcome": "answered",
                    "answer": "built",
                    "claims": [{"text": "构建跑完了", "refs": ["$r1.artifact"]}],
                },
            },
        ]
    )
    rec = rig.run(lease_solve(g))
    bg, waited, after, delivered = results(rec)
    assert bg["ended_by"] == "background" and bg["artifact"] is None and bg["job"] == "j_1"
    assert "已转到后台，任务号 j_1" in bg["output"] and "不能当依据" in bg["output"]
    assert waited["final"] is True and waited["exit_code"] == 0 and "built" in waited["output"]
    art = g.state["artifacts"][waited["artifact"]]
    assert art["class"] == "exec" and art["exec"]["tool"] == "shell:background"
    assert after["output"].strip() == "after" and after["artifact"]
    assert delivered["ok"] and rec.release["outcome"] == "done", rec.release
    assert {"mcp__paoding__jobs", "mcp__paoding__env"} <= set(init_tools(rec))


def test_delivering_stops_a_background_job_before_it_changes_the_workspace(live):
    """13.3：交付成功时，还在跑的后台任务被停掉，它不会在交付之后再改工作区；到停下为止的输出照常留档。"""
    g, rig, te = live
    rig.script(
        [
            {"tool": EXEC, "input": {"cmd": "echo started; sleep 8; echo late > late.txt", "background": True}},
            {"tool": DELIVER, "input": {"outcome": "answered", "answer": "done"}},
        ]
    )
    rec = rig.run(lease_solve(g))
    bg, delivered = results(rec)
    assert bg["job"] == "j_1" and delivered["ok"] and delivered["jobs_stopped"] == 1, delivered
    (job,) = te.jobs("p1")
    assert job["state"] != "running" and job["ended_by"] == "stopped" and job["artifact"], job
    assert g.state["artifacts"][job["artifact"]]["class"] == "exec"  # 停掉不丢证据
    time.sleep(10)  # 原来那条命令要写的时刻已经过了
    assert not (rig.cfg.root / "tasks" / "p1" / "workspace" / "late.txt").exists()


def test_what_the_agent_reads_when_the_environment_was_removed(live):
    """环境被外面删掉：下一条命令当场重建、这条没执行，回显里是那句人话与原因码，没有 SandboxGone。"""
    g, rig, te = live
    rig.script([{"tool": EXEC, "input": {"cmd": "echo hi > /workspace/kept.txt"}}])
    assert rig.run(lease_solve(g, key="s1")).release["outcome"] == "nothing"
    subprocess.run(["docker", "rm", "-f", te.sid_of("p1")], capture_output=True, check=True)
    rig.script(
        [
            {"tool": EXEC, "input": {"cmd": "cat /workspace/kept.txt"}},
            {"tool": EXEC, "input": {"cmd": "cat /workspace/kept.txt"}},
            {"tool": ENV, "input": {"action": "status"}},
        ]
    )
    rec = rig.run(lease_solve(g, key="s2"))
    first, second, status = results(rec)
    # 派工时 ensure 已经把它重建了：第一条命令照常跑，工作区原样挂回
    assert first["exit_code"] == 0 and first["output"].strip() == "hi"
    assert second["output"].strip() == "hi"
    assert status["rebuilds"] == 1 and status["tier"] == "packages"
    assert "SandboxGone" not in json.dumps(results(rec), ensure_ascii=False)
    subprocess.run(["docker", "rm", "-f", te.sid_of("p1")], capture_output=True, check=True)
    rig.script([{"tool": EXEC, "input": {"cmd": "true"}}])
    rig.cfg.task_envs = _NoEnsure(te)  # 会话在跑时环境没了：命令里接住，当场重建并说明
    (gone,) = results(rig.run(lease_solve(g, key="s3")))
    assert gone["ended_by"] == "not_run" and gone["reason"] == "env_rebuilt", gone
    assert "重建" in gone["output"] and "SandboxGone" not in gone["output"]


class _NoEnsure:
    """派工时不 ensure 的任务级环境：模拟会话开始之后环境才没了（其余照转给真的那一个）。"""

    def __init__(self, te):
        self.te = te
        self.system_packages = te.system_packages

    def ensure(self, pid, spec):
        return {"sid": self.te.sid_of(pid), "how": "running", "limits": spec.limits, "halved": []}

    def __getattr__(self, name):
        return getattr(self.te, name)
