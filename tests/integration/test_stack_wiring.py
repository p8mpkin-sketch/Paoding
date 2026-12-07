"""1e 接线（变更表 006 第十六节）：组装根把做完模型的题接到任务级环境，前几份留着的放行一起打开。

- 接上了执行层的部署：题面地址开题即批（起草服务）、批了就开（适配层）、端口段与整台主机（内核的形状开关）、
  包源表（设置页那一节）都打开，之后由设置项说话；没有执行层的部署照旧关着（test_stack_kaiti.py）。
- 全栈走一遍（假 CLI、真容器、真出口网关）：一句话开题，题面里的地址开题即批并编进环境；一条跑 3 分钟的
  命令转后台、跑完有留档，拿它当依据交付；状态落在“已交付”。
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
E2E = ROOT / "scripts" / "e2e"
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(E2E))

from drive import call  # noqa: E402

# 契约在前：dog 与契约互相引用，先单独读 dog 会循环（组装根也是先读契约）
from paoding_watchdog import contract, dog  # noqa: E402,F401
from settings_hub import PACKAGE_SOURCES  # noqa: E402
from stack import Stack, StackConfig, docker_available  # noqa: E402

GW = "paoding-gateway:1"
IMAGE = "python:3.12-slim"
TEXT = "看看 svc.lab:8443 返回什么，写一份说明。"
EXEC, JOBS, ENV, DELIVER = (f"mcp__paoding__{t}" for t in ("exec", "jobs", "env", "deliver"))


def images_ok() -> bool:
    if not docker_available():
        return False
    inspect = ["docker", "image", "inspect"]
    return all(subprocess.run([*inspect, i], capture_output=True).returncode == 0 for i in (GW, IMAGE))


pytestmark = pytest.mark.skipif(not images_ok(), reason="要 Docker、出口网关的镜像与 python:3.12-slim")


def config(home: Path, **over) -> StackConfig:
    return StackConfig.load(home, E2E / "config.yaml", port=0, static_dir=None, poll_s=0.2, dog_interval_s=0.5, **over)


def continuous(s: Stack) -> None:
    """设置里把开放道指到做完模型（lanes.exec_model），与 pd settings set 是同一份设置。"""
    store = s.settings.store
    store.settings = {**store.settings, "lanes": {**store.settings["lanes"], "exec_model": "continuous"}}
    s.settings.apply()


def test_with_task_environments_the_assembly_root_opens_what_the_earlier_parts_left_closed(tmp_path):
    s = Stack(config(tmp_path / "home"))
    url = s.http.serve()
    try:
        assert s.taskenvs is not None and s.live
        assert call(url, "/v1/settings/sources")["live"] == {"statement": True, "packages": True, "spans": True}
        a = s.adapter_cfg
        assert a.task_envs is s.taskenvs and a.approved_open is True and a.soft_line == dog.SOFT_LINE
        assert tuple(a.packages()) == PACKAGE_SOURCES  # 设置里没写 net 一节：内置的那一张
        assert s.kaiti.stated is True and s.graph.cfg.scope_spans is True
        # 打开之后由设置项说话：grants.spans 写 false 即回到只收 主机:端口
        store = s.settings.store
        store.settings = {**store.settings, "grants": {**store.settings["grants"], "spans": False}}
        s.settings.apply()
        assert s.graph.cfg.scope_spans is False
        store.settings = {**store.settings, "net": {"packages": ["mirror.lan:3142"]}}
        assert tuple(a.packages()) == ("mirror.lan:3142",)
    finally:
        s.http.close()


def opened_env(tmp_path, name, **over) -> tuple[dict, dict, dict]:
    """在一个部署上起一次草（做完模型）：开题批次里的 env、出处账里 env 那一行（没有即空）、/healthz 里的那一项。"""
    s = Stack(config(tmp_path / name, **over))
    continuous(s)
    url = s.http.serve()
    try:
        out = call(url, "/v1/drafts", {"text": "把日志按时间排好，写一份说明。"}, token=s.human_token)
        row = next((r for r in out["derivation"] if r["field"] == "env"), {})
        return out["ops"][-1]["body"]["env"], row, s.health()["executor"]["continuous"]  # 循环没起：直接读那一项
    finally:
        s.http.close()


def test_run_to_completion_tasks_open_on_the_digest_of_the_registered_image_and_basic_rolls_it_back(tmp_path):
    """变更表 006 第十七节：做完模型的题开在 executor.continuous_base（缺省 full）登记的镜像上，开题批次记下镜像
    此刻的摘要；写 basic 即撤回，回到模板缺省；镜像没建时先开在 basic，/healthz 照实写。这里把一个在的镜像登记成
    full（能力完整的那一版在 test_image_full_open.py，要先建好）。"""
    iid = subprocess.run(
        ["docker", "image", "inspect", "-f", "{{.Id}}", IMAGE], capture_output=True, text=True, check=True
    ).stdout.strip()
    env, row, hz = opened_env(tmp_path, "on", bases={"basic": IMAGE, "full": IMAGE})
    assert env == {"base": "full", "baseline_ref": f"full@{iid}"} and row["value"] == f"full@{iid}"
    assert hz == {"base": "full", "image": IMAGE, "digest": iid}
    env, row, hz = opened_env(tmp_path, "back", bases={"basic": IMAGE, "full": IMAGE}, continuous_base="basic")
    assert env == {"base": "basic", "baseline_ref": "basic@1"} and row == {} and hz == {"base": "basic"}
    env, row, hz = opened_env(tmp_path, "unbuilt", bases={"basic": IMAGE, "full": "paoding-unbuilt:0"})
    assert env == {"base": "basic", "baseline_ref": "basic@1"} and row == {}
    assert hz == {"base": "full", "image": "paoding-unbuilt:0", "missing": True, "using": "basic"}


def transcript(s: Stack, lid: str) -> dict:
    lease = s.graph.state["leases"][lid]
    art = s.graph.state["artifacts"][lease["transcript_ref"]]
    return json.loads(s.blobs.get(art["hash"]))


def test_a_three_minute_command_on_a_run_to_completion_task_through_the_whole_stack(tmp_path):
    """17 §14 一期 CI 那一条“一条跑 3 分钟的命令转后台、跑完有通知、输出有留档”，加“题面地址开题即通”，在全栈上。"""
    script = tmp_path / "solve.json"
    steps = [
        {"tool": ENV, "input": {"action": "status"}},
        {"tool": EXEC, "input": {"cmd": "sleep 185; echo built", "wait_s": 5}},
        {"tool": JOBS, "input": {"action": "wait", "job": "$r1.job", "wait_s": 600}},
        {
            "tool": DELIVER,
            "input": {
                "outcome": "answered",
                "answer": "built",
                "claims": [{"text": "那条命令跑了三分多钟，输出 built", "refs": ["$r2.artifact"]}],
            },
        },
    ]
    script.write_text(json.dumps({"steps": steps, "resume_steps": []}), encoding="utf-8")
    home = tmp_path / "home"
    s = Stack(config(home, scripts={"solve": str(script)}))
    continuous(s)
    url = s.start()
    pid = None
    try:
        tok = s.human_token
        out = call(url, "/v1/drafts", {"text": TEXT}, token=tok)
        assert out["lane"] == "open" and [(r["value"], r["on"]) for r in out["stated"]] == [("svc.lab:8443", True)]
        for b in out["blobs"]:
            call(url, "/v1/blobs", token=tok, raw=b["text"].encode())
        pid = out["pid"]
        assert call(url, "/v1/problems", {"id": pid, "idem_key": "w1", "ops": out["ops"]}, token=tok)["ok"]
        p = s.graph.state["problems"][pid]
        assert p["exec_model"] == "continuous"
        assert [r["pattern"] for r in p["scope"] if r["resource"] == "net"] == ["svc.lab:8443"]

        def solves() -> list[dict]:
            return [l for l in s.graph.state["leases"].values() if l["problem_id"] == pid and l["kind"] == "solve"]

        # 交付进账之后会话还要收尾（停后台任务、抓环境清单、交回记录）：等到租约有了会话记录再读
        deadline = time.monotonic() + 420
        while time.monotonic() < deadline:
            rs = call(url, f"/v1/problems/{pid}/status").get("run") or {}
            if rs.get("state") == "delivered" and all(l.get("transcript_ref") for l in solves()):
                break
            time.sleep(2)
        assert rs.get("state") == "delivered", rs

        (lease,) = solves()
        tr = transcript(s, lease["id"])
        status, bg, waited, delivered = (c["result"] for c in tr["tool_calls"])
        # 题面地址开题即批，批了就开：编进了这道题的环境，出站经出口网关
        assert "svc.lab:8443" in json.dumps(status, ensure_ascii=False)
        assert bg["ended_by"] == "background" and bg["job"] == "j_1" and bg["artifact"] is None
        assert waited["final"] is True and waited["exit_code"] == 0 and "built" in waited["output"]
        art = s.graph.state["artifacts"][waited["artifact"]]
        assert art["class"] == "exec" and art["exec"]["tool"] == "shell:background"
        assert delivered["ok"] and tr["delivered"]
        # 会话跑在这道题自己的环境里（不是按租约的沙箱），环境在题关之前一直在
        assert (
            s.taskenvs.sid_of(pid)
            in subprocess.run(["docker", "ps", "--format", "{{.Names}}"], capture_output=True, text=True).stdout.split()
        )
    finally:
        s.stop()
        if pid is not None:
            s.taskenvs.destroy(pid)


class Dial:
    """可拨的钟：司南的故障退避读它，测试拨过去，不真等。"""

    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def backing_off(url: str, pid: str, retry: int, timeout_s: float = 120) -> dict:
    """等到司南记下第 retry 次退避（一次工具都没调的那个会话收回之后），返回读端点给的退避。"""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        bo = call(url, f"/v1/problems/{pid}/retry")["backoff"]
        if bo is not None and bo["retry"] == retry:
            return bo
        time.sleep(0.5)
    raise AssertionError(f"等不到第 {retry} 次退避：{call(url, f'/v1/problems/{pid}/retry')}")


def test_an_environment_that_cannot_start_backs_off_two_steps_then_recovers_and_delivers(tmp_path):
    """cz 2026-12-02 核对清单：真的走完“退避 → 恢复”。执行环境起不来（这道题的基础规格指向一个写法不对的镜像），
    求解会话一次工具都没调就失败，司南退避两档（2 秒、4 秒，钟是可拨的）；等着的时候不起新会话；
    环境修好（基础规格指回能用的镜像）之后，下一个会话正常起来、交付，退避清零。"""
    script = tmp_path / "solve.json"
    steps = [
        {"tool": EXEC, "input": {"cmd": "echo recovered", "wait_s": 30}},
        {
            "tool": DELIVER,
            "input": {
                "outcome": "answered",
                "answer": "recovered",
                "claims": [{"text": "环境起来了，命令输出 recovered", "refs": ["$r0.artifact"]}],
            },
        },
    ]
    script.write_text(json.dumps({"steps": steps, "resume_steps": []}), encoding="utf-8")
    bases = {"basic": IMAGE, "broken": "Paoding-Missing:0"}  # 镜像名不许大写：容器服务当场拒，不去拉
    s = Stack(config(tmp_path / "home", scripts={"solve": str(script)}, bases=bases))
    continuous(s)
    dial = Dial()
    s.sinan_clock = dial
    url = s.start()
    pid = None
    try:
        tok = s.human_token
        out = call(url, "/v1/drafts", {"text": TEXT}, token=tok)
        for b in out["blobs"]:
            call(url, "/v1/blobs", token=tok, raw=b["text"].encode())
        pid = out["pid"]
        ops = [
            {**o, "body": {**o["body"], "env": {**o["body"]["env"], "base": "broken"}}}
            if o["op"] == "open_problem"
            else o
            for o in out["ops"]
        ]
        assert call(url, "/v1/problems", {"id": pid, "idem_key": "w1", "ops": ops}, token=tok)["ok"]

        def solves() -> list[dict]:
            return [l for l in s.graph.state["leases"].values() if l["problem_id"] == pid and l["kind"] == "solve"]

        first = backing_off(url, pid, 1)
        assert first["wait_s"] == 2 and "执行环境" in first["why"], first
        time.sleep(3)  # 钟没拨：等着的时候不起新会话
        assert len(solves()) == 1 and call(url, f"/v1/problems/{pid}/retry")["backoff"]["retry"] == 1
        dial.t += 2
        second = backing_off(url, pid, 2)
        assert second["wait_s"] == 4 and len(solves()) == 2

        s.adapter_cfg.bases["broken"] = IMAGE  # 环境修好了
        dial.t += 4
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:  # 起不来就失败的两个会话没有会话记录：只等最后那个收完尾
            rs = call(url, f"/v1/problems/{pid}/status").get("run") or {}
            if rs.get("state") == "delivered" and len(solves()) == 3 and solves()[-1].get("transcript_ref"):
                break
            time.sleep(1)
        assert rs.get("state") == "delivered", rs
        assert len(solves()) == 3 and call(url, f"/v1/problems/{pid}/retry")["backoff"] is None
        tr = transcript(s, solves()[-1]["id"])
        ran, delivered = (c["result"] for c in tr["tool_calls"])
        assert ran["exit_code"] == 0 and "recovered" in ran["output"] and delivered["ok"] and tr["delivered"]
    finally:
        s.stop()
        if pid is not None:
            s.taskenvs.destroy(pid)
