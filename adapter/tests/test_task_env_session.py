"""做完模型的求解会话接上任务级环境（执行模型重做 17 §6、§4.5；功法 h3.base@3；1e 第一份）。

假 CLI 走真的代理、真的工具端点、真的图服务；任务级环境是进程内替身（这里的 FakeEnvs，形状照
paoding_executor.contract.TaskEnvPort）。真容器上的一条在 test_task_env_docker.py。

看的是接线：哪些会话用它、编给它的规格、工作区按题、换会话不换环境、会话结束不拆环境、热对齐走 ensure、
工具面与工具形状、执行层的通知随任意工具带出、求助进账并遮凭据。班次模型的题、复核会话、开在旧功法下的题、
没接任务级环境的部署，逐字照旧。
"""

from __future__ import annotations

import dataclasses
import json

import pytest
from adapter_rig import CFG, Rig, make_graph, upstream  # noqa: F401  fixture
from test_solve import lease_solve, open_lane

from paoding_adapter import creds
from paoding_adapter.tools import MANIFEST_CMD, tool_schemas
from paoding_executor.contract import TASK_LIMITS, ExecResult, NoSuchJob, ScopeError
from paoding_fenjue.contract import at, current

EXEC, JOBS, ENV, ASK, DELIVER = (f"mcp__paoding__{t}" for t in ("exec", "jobs", "env", "ask_human", "deliver"))
CONT = dataclasses.replace(CFG, exec_model="continuous", external_resources=frozenset({"net"}))
PACKAGES = ("deb.debian.org:443", "pypi.org:443")
OLD = "3949ac90a98fa3a7b064df61330a9ed1c6b3467d917163f01377a6c3408e7574"  # h3.base@2 那一版功法（1d 时的 main）
TOKEN = "ghp_Q7wErTy9UiOp1234aSdF"


class FakeEnvs:
    """任务级环境的进程内替身：一道题一个环境，exec 按执行层同一形状登记 exec 类留档（执行层令牌）。
    命令里带 `slow` 的到时转后台：给任务号、没有留档；之后 finish 把它跑完，下一次工具返回带通知。"""

    system_packages = True

    def __init__(self, graph, blobs):
        self.graph, self.blobs = graph, blobs
        self.specs: list[tuple[str, object]] = []
        self.calls: list[dict] = []
        self.notes: dict[str, list] = {}
        self.jobs_: dict[str, dict] = {}
        self.destroyed: list[str] = []
        self.rebuilt = 0
        self.fail: Exception | None = None

    def ensure(self, pid, spec):
        if self.fail is not None:
            raise self.fail
        self.specs.append((pid, spec))
        return {"sid": f"pd-env-{pid}", "how": "running", "limits": spec.limits, "halved": []}

    def _register(self, pid, cmd, key, tool="shell"):
        data = f"$ {cmd}\nok\n".encode()
        h = self.blobs.put(data)
        prov = {
            "sandbox_id": f"pd-env-{pid}",
            "base": "basic",
            "baseline_ref": "base@1",
            "tool": tool,
            "command": cmd,
            "cwd": "/workspace",
            "exit_code": 0,
            "touched": [],
            "started_at": 1,
            "ended_at": 2,
            "truncated": False,
        }
        body = {"hash": h, "size": len(data), "media_type": "text/plain; charset=utf-8", "class": "exec", "exec": prov}
        out = self.graph.submit("tok-exec", pid, key, [{"op": "register_artifact", "body": body}])
        assert out["ok"], out
        return out["results"][0]["id"], h, data.decode(), prov

    def exec(self, pid, cmd, idem_key, wait_s=120, background=False, cwd="/workspace"):
        self.calls.append({"pid": pid, "cmd": cmd, "wait_s": wait_s, "background": background, "cwd": cwd})
        if "slow" in cmd or background:
            job = f"j_{len(self.jobs_) + 1}"
            self.jobs_[job] = {"cmd": cmd, "state": "running", "key": idem_key, "pid": pid}
            said = f"…\n[执行层：这条命令还在跑，已转到后台，任务号 {job}。]"
            return ExecResult(None, "", None, said, False, {}, ended_by="background", job=job)
        aid, h, text, prov = self._register(pid, cmd, idem_key)
        return ExecResult(aid, h, 0, text, False, prov)

    def finish(self, job):
        j = self.jobs_[job]
        aid, *_ = self._register(j["pid"], j["cmd"], j["key"], tool="shell:background")
        j.update(state="exited", artifact=aid, exit_code=0)
        self.notes.setdefault(j["pid"], []).append({"kind": "job_done", "job": job, "exit_code": 0, "artifact": aid})

    def take_notices(self, pid):
        return self.notes.pop(pid, [])

    def jobs(self, pid):
        return [{"job": k, "state": v["state"], "artifact": v.get("artifact")} for k, v in self.jobs_.items()]

    def job_tail(self, pid, job, limit=32768):
        if job not in self.jobs_:
            raise NoSuchJob(f"没有后台任务 {job}")
        j = self.jobs_[job]
        return {
            "job": job,
            "state": j["state"],
            "ended_by": j.get("ended_by", ""),
            "output": "ok",
            "final": j["state"] != "running",
        }

    def job_wait(self, pid, job, wait_s=120):
        self.finish(job)
        return self.job_tail(pid, job)

    def job_stop(self, pid, job):
        self.calls.append({"stop": job})
        if self.jobs_[job]["state"] == "running":
            self.jobs_[job].update(state="exited", ended_by="stopped")
        return self.job_tail(pid, job)

    def status(self, pid):
        return {"sid": f"pd-env-{pid}", "image": "paoding-full:1", "tier": "packages", "installed": None}

    def rebuild(self, pid):
        self.rebuilt += 1
        return {"sid": f"pd-env-{pid}", "how": "rebuilt"}

    def destroy(self, pid):
        self.destroyed.append(pid)


def make(tmp_path, upstream, statement="算一下 6 乘 7。", cfg=CONT, wire=True, env=None, prefs=None):  # noqa: F811
    g = make_graph(tmp_path, cfg)
    r = Rig(tmp_path, g, upstream)
    r.statement = statement
    open_lane(g, statement=statement, env=env, prefs=prefs)
    r.envs = FakeEnvs(g, r.blobs)
    if wire:
        r.cfg.task_envs = r.envs
        r.cfg.packages = lambda: PACKAGES
    return g, r


def results(rec):
    out = []
    for e in rec.events:
        if e["type"] == "user":
            for c in e["message"]["content"]:
                out.append(json.loads(c["content"]) if c["content"].startswith("{") else c["content"])
    return out


def init_tools(rec):
    return next(e for e in rec.events if e.get("subtype") == "init")["tools"]


def test_a_continuous_solve_session_runs_in_the_task_environment(tmp_path, upstream):  # noqa: F811
    g, rig = make(tmp_path, upstream)
    try:
        lid = lease_solve(g)
        rig.script(
            [
                {"tool": EXEC, "input": {"cmd": "python -c 'print(6*7)'", "wait_s": 30}},
                {
                    "tool": DELIVER,
                    "input": {
                        "outcome": "answered",
                        "answer": "42",
                        "claims": [{"text": "6×7=42", "refs": ["$r0.artifact"]}],
                    },
                },
            ]
        )
        rec = rig.run(lid)
        assert rec.release["outcome"] == "done", rec.release
        assert rec.tool_calls == 2  # 司南的故障退避看它（h2.sinan@3）
        # 编给环境的规格：批了就开、档位“包源”加设置层的包源表、端口段照编、任务级的资源上限、工作区按题
        ((pid, spec),) = rig.envs.specs
        assert pid == "p1" and spec.tier == "packages" and tuple(spec.packages) == PACKAGES
        assert spec.limits == TASK_LIMITS
        assert spec.workspace == str(rig.cfg.root / "tasks" / "p1" / "workspace")
        assert rig.envs.calls[0] == {
            "pid": "p1",
            "cmd": "python -c 'print(6*7)'",
            "wait_s": 30,
            "background": False,
            "cwd": "/workspace",
        }
        assert [c["cmd"] for c in rig.envs.calls[1:]] == [MANIFEST_CMD]  # 交付成功后的环境清单（17 §6.6）
        assert rig.executor.calls == []  # 按租约的执行层一次也没用到
        assert rig.envs.destroyed == []  # 会话结束不拆环境：它活到关题
        assert {"mcp__paoding__jobs", "mcp__paoding__env", "mcp__paoding__ask_human"} <= set(init_tools(rec))
        (d,) = g.state["problems"]["p1"]["deliveries"]
        assert g.state["artifacts"][d["claims"][0]["refs"][0]]["class"] == "exec"
    finally:
        rig.close()


def test_one_workspace_per_task_and_no_copy_between_sessions(tmp_path, upstream):  # noqa: F811
    """换会话不换工作区：会话目录里的 workspace 指向这道题的那一个，第二个会话看见第一个写的，不拷（不接力）。"""
    g, rig = make(tmp_path, upstream)
    try:
        lid1 = lease_solve(g, key="s1")
        rig.script(
            [{"tool": "Edit", "input": {"file_path": "PLAN.md", "old_string": "", "new_string": "1. 乘一下：在做\n"}}]
        )
        assert rig.run(lid1).release["outcome"] == "nothing"
        lid2 = lease_solve(g, key="s2")
        rig.script([{"tool": "Read", "input": {"file_path": "PLAN.md"}}])
        rec = rig.run(lid2)
        assert "乘一下" in results(rec)[0]
        task_ws = rig.cfg.root / "tasks" / "p1" / "workspace"
        for lid in (lid1, lid2):
            ws = rig.cfg.root / lid / "workspace"
            assert ws.is_symlink() and ws.resolve() == task_ws.resolve()
        assert sorted(p.name for p in task_ws.iterdir()) == ["PLAN.md"]
        assert len(rig.envs.specs) == 2  # 每次派工都 ensure 一次（在跑即对齐，不重建）
    finally:
        rig.close()


def test_a_command_past_its_wait_moves_to_the_background_and_the_finish_comes_with_any_tool(tmp_path, upstream):  # noqa: F811
    g, rig = make(tmp_path, upstream)
    try:
        lid = lease_solve(g)
        rig.script(
            [
                {"tool": EXEC, "input": {"cmd": "slow build"}},
                {"tool": JOBS, "input": {"action": "list"}},
                {"tool": JOBS, "input": {"action": "wait", "job": "j_1", "wait_s": 5}},
                {"tool": ENV, "input": {}},
                {"tool": JOBS, "input": {"action": "tail", "job": "j_9"}},
                {"tool": EXEC, "input": {"cmd": "true", "timeout_s": 5}},  # 旧的入参名不收
                {"tool": EXEC, "input": {"cmd": "true", "wait_s": 601}},
            ]
        )
        rec = rig.run(lid)
        bg, listed, waited, env, missing, old, long = results(rec)
        assert bg["job"] == "j_1" and bg["ended_by"] == "background" and bg["artifact"] is None
        assert listed == {"jobs": [{"job": "j_1", "state": "running", "artifact": None}]}
        assert waited["final"] is True and waited["state"] == "exited"
        (note,) = waited["notices"]  # 跑完的通知随（跑完之后的）这一次工具返回带出，只带一次
        assert note["job"] == "j_1" and g.state["artifacts"][note["artifact"]]["class"] == "exec"
        assert "notices" not in env and "sid" not in env and env["tier"] == "packages"
        assert missing["code"] == "unknown_ref"
        assert old["code"] == "schema_error" and "timeout_s" in old["detail"]
        assert long["code"] == "schema_error"
    finally:
        rig.close()


def test_a_successful_delivery_stops_what_is_still_running_in_the_background(tmp_path, upstream):  # noqa: F811
    """13.3（cz 2026-12-02）：环境不归会话，交付之后后台任务还在改工作区，复核拷到的就不是交付那一刻的。
    交付成功时先把还在跑的停掉，返回里说停了几个；已经跑完的不动；交付被拒的不停。"""
    g, rig = make(tmp_path, upstream)
    try:
        lid = lease_solve(g)
        rig.script(
            [
                {"tool": EXEC, "input": {"cmd": "slow watcher"}},
                {"tool": EXEC, "input": {"cmd": "slow build"}},
                {"tool": JOBS, "input": {"action": "wait", "job": "j_2", "wait_s": 5}},
                {"tool": DELIVER, "input": {"outcome": "answered"}},  # 没有答案：内核拒，不停
                {"tool": DELIVER, "input": {"outcome": "answered", "answer": "42"}},
            ]
        )
        rec = rig.run(lid)
        *_, refused, delivered = results(rec)
        assert refused["ok"] is False and "jobs_stopped" not in refused
        assert delivered["ok"] and delivered["jobs_stopped"] == 1
        assert "还有 1 个后台任务在跑，已经停掉" in delivered["detail"]
        assert rig.envs.jobs_["j_1"]["ended_by"] == "stopped"  # 在跑的那一个被停
        assert "ended_by" not in rig.envs.jobs_["j_2"]  # 跑完了的不动
        order = [c.get("stop") or c["cmd"] for c in rig.envs.calls][-2:]
        assert order == ["j_1", MANIFEST_CMD]  # 先停，再抓环境清单：清单里是停下之后的环境（14.7）
    finally:
        rig.close()


def test_a_delivery_with_nothing_running_says_none_were_stopped(tmp_path, upstream):  # noqa: F811
    g, rig = make(tmp_path, upstream)
    try:
        lid = lease_solve(g)
        rig.script([{"tool": DELIVER, "input": {"outcome": "answered", "answer": "42"}}])
        (delivered,) = results(rig.run(lid))
        assert delivered["jobs_stopped"] == 0 and "后台任务" not in delivered["detail"]
    finally:
        rig.close()


def test_the_agent_can_ask_for_a_rebuild(tmp_path, upstream):  # noqa: F811
    g, rig = make(tmp_path, upstream)
    try:
        rig.script([{"tool": ENV, "input": {"action": "rebuild"}}, {"tool": ENV, "input": {"action": "wipe"}}])
        rebuilt, bad = results(rig.run(lease_solve(g)))
        assert rebuilt == {"how": "rebuilt"} and rig.envs.rebuilt == 1
        assert bad["code"] == "schema_error"
    finally:
        rig.close()


def test_ask_human_goes_into_the_ledger_with_the_credentials_masked(tmp_path, upstream):  # noqa: F811
    statement = f"用我的令牌 token: {TOKEN} 查一下我有几个仓库。"
    assert creds.found(statement)
    g, rig = make(tmp_path, upstream, statement)
    try:
        rig.script(
            [
                {
                    "tool": ASK,
                    "input": {
                        "question": f"令牌 {TOKEN} 过期了吗？",
                        "tried": ["用它请求了一次，回 401"],
                        "needs": ["一个新的令牌"],
                        "wait": True,
                    },
                },
                {"tool": ASK, "input": {"question": "x", "wait": True}},  # 停下等人却不写需要什么：内核拒
                {"tool": ASK, "input": {"question": "y", "why": "多余的字段"}},
            ]
        )
        asked, refused, extra = results(rig.run(lease_solve(g)))
        assert asked["ok"] and "masked" in asked
        (a,) = g.state["problems"]["p1"]["asks"]
        assert TOKEN not in a["question"] and a["wait"] is True and a["needs"] == ["一个新的令牌"]
        assert refused["code"] == "schema_error" and extra["code"] == "schema_error"
        assert g.work("p1")[0]["why"] == "asked"
    finally:
        rig.close()


def test_a_grant_realigns_the_task_environment_through_ensure(tmp_path, upstream):  # noqa: F811
    g, rig = make(tmp_path, upstream)
    try:
        lid = lease_solve(g)
        rig.runner.live[lid] = {"task_env": True, "sandbox_id": None, "ws": None}
        assert rig.runner.reconcile(lid) == {"added": [], "removed": []}
        assert len(rig.envs.specs) == 1
        rig.envs.fail = RuntimeError("容器服务没有应答")
        assert rig.runner.reconcile(lid)["unsupported"] == "容器服务没有应答"
        rig.runner.live.pop(lid)
    finally:
        rig.close()


@pytest.mark.parametrize(
    ("fault", "cause"),
    [
        (RuntimeError("容器服务没有应答"), "launch_fault"),  # 起不来：环境故障，归队按坏环境冷却
        (OSError("no space left on device"), "launch_fault"),
        (ScopeError("范围里有连不了的外部主机"), None),  # 授权编不了：算真卡题，不记因由、归队不冷却
    ],
)
def test_an_environment_that_cannot_come_up_releases_the_session_as_failed(tmp_path, upstream, fault, cause):  # noqa: F811
    g, rig = make(tmp_path, upstream)
    try:
        rig.envs.fail = fault
        rec = rig.run(lease_solve(g))
        assert rec.release["outcome"] == "failed" and rec.release["why"].startswith("执行环境起不来")
        assert rec.tool_calls == 0  # 没起来：司南按故障退避再派
        lease = g.state["leases"][rec.lease_id]
        assert not lease["active"]
        assert lease.get("cause") == cause  # 焚决 21 BJ7：起不来记 launch_fault，授权编不了不记
    finally:
        rig.close()


def test_kill_ends_the_session_but_leaves_the_environment(tmp_path, upstream):  # noqa: F811
    g, rig = make(tmp_path, upstream)
    try:
        lid = lease_solve(g)
        rig.runner.live[lid] = {"task_env": True, "sandbox_id": None, "proc": None}
        rig.runner.kill(lid, "budget")
        assert rig.envs.destroyed == [] and rig.executor.destroyed == []
        rig.runner.live.pop(lid)
    finally:
        rig.close()


def test_shift_tasks_and_unwired_deployments_are_what_they_were(tmp_path, upstream):  # noqa: F811
    """班次模型的题、没接任务级环境的部署：按租约起容器（这里是测试台给的 sandbox_id），工具面与 exec 形状照旧。"""
    for cfg, wire in ((CFG, True), (CONT, False)):
        sub = tmp_path / f"{cfg.exec_model}-{wire}"
        sub.mkdir()
        g, rig = make(sub, upstream, cfg=cfg, wire=wire)
        try:
            rig.script([{"tool": EXEC, "input": {"cmd": "true", "timeout_s": 5}}])
            rec = rig.run(lease_solve(g))
            (out,) = results(rec)
            assert out["exit_code"] == 0 and rig.executor.calls == ["true"] and rig.envs.calls == []
            assert not {"mcp__paoding__jobs", "mcp__paoding__env", "mcp__paoding__ask_human"} & set(init_tools(rec))
            assert not (rig.cfg.root / rec.lease_id / "workspace").is_symlink()
        finally:
            rig.close()


def test_a_task_opened_under_the_older_gongfa_keeps_the_per_lease_sandbox(tmp_path, upstream):  # noqa: F811
    """FJ6：开在 h3.base@2 那一版功法下的做完模型的题，照旧按租约起容器跑完；h3.base@3 起才用任务级环境。"""
    g, rig = make(tmp_path, upstream)
    try:
        old = at(OLD)
        assert old is not None and "continuous" not in old.params("H3", "h3.base")
        assert rig.runner._task_env("p1", "solve", old) is False
        assert rig.runner._task_env("p1", "solve", current()) is True
        assert rig.runner._task_env("p1", "verify", current()) is False  # 复核会话照旧
    finally:
        rig.close()


def test_the_task_tools_have_their_own_shapes_and_the_rest_stay_byte_for_byte():
    names = ("exec", "jobs", "env", "show", "ask_human", "deliver")
    plain = {t["name"]: t for t in tool_schemas(("exec", "show", "deliver"))}
    task = {t["name"]: t for t in tool_schemas(names, task_env=True)}
    assert [t["name"] for t in tool_schemas(names, task_env=True)] == list(names)  # h3.base@3 的顺序
    assert set(task["exec"]["inputSchema"]["properties"]) == {"cmd", "wait_s", "background", "cwd"}
    assert "timeout_s" in plain["exec"]["inputSchema"]["properties"]
    assert task["show"] == plain["show"] and task["deliver"] == plain["deliver"]
    assert task["ask_human"]["inputSchema"]["required"] == ["question"]
    assert tool_schemas(("exec", "show", "deliver")) == tool_schemas(("exec", "show", "deliver"), task_env=False)
