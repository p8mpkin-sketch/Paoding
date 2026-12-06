"""伴随服务（executor.companions）在全栈上：做完模型的题连本机的中继，中继中途被删了同名重建，求解会话不靠任何
手工步骤，接着按名字连得上。

2026-12-06 第二轮评测里，任务级环境连评测台的中继，规则批了、风险 r1，名字就是解析不到；评测驱动那边写了一个
守护程序，在每次建环境之后把中继补接进任务网络。原因是执行层只在建环境、范围变动时把规则里的本机容器接进任务
网络一次：中继在那之后才起、或被删了同名重建，任务网络上就没有它了。登记成伴随服务之后，巡查每轮把它接回去。
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
E2E = ROOT / "scripts" / "e2e"
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(E2E))

from drive import call  # noqa: E402

# 契约在前：dog 与契约互相引用，先单独读 dog 会循环（组装根也是先读契约）
from paoding_watchdog import contract, dog  # noqa: E402,F401
from stack import Stack, StackConfig, docker_available  # noqa: E402

GW = "paoding-gateway:1"
IMAGE = "python:3.12-slim"
EXEC, DELIVER = "mcp__paoding__exec", "mcp__paoding__deliver"


def images_ok() -> bool:
    if not docker_available():
        return False
    inspect = ["docker", "image", "inspect"]
    return all(subprocess.run([*inspect, i], capture_output=True).returncode == 0 for i in (GW, IMAGE))


pytestmark = pytest.mark.skipif(not images_ok(), reason="要 Docker、出口网关的镜像与 python:3.12-slim")


def docker(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", *args], capture_output=True, text=True)


class Relay:
    """演评测台的中继：一台本机容器，8080 上回 hello.txt。start(v) 起一个回 v 的（同名的旧的先删掉）。"""

    def __init__(self, tmp: Path) -> None:
        self.name, self.tmp = f"pd-relay-{uuid.uuid4().hex[:6]}", tmp

    def start(self, version: str) -> None:
        srv = self.tmp / version
        srv.mkdir(parents=True)
        (srv / "hello.txt").write_text(version + "\n")
        os.chmod(srv, 0o755)
        docker("rm", "-f", "-v", self.name)
        serve = (
            "import http.server, os; os.chdir('/srv'); "
            "http.server.test(HandlerClass=http.server.SimpleHTTPRequestHandler, port=8080, bind='0.0.0.0')"
        )
        out = docker("run", "-d", "--name", self.name, "-v", f"{srv}:/srv:ro", IMAGE, "python", "-u", "-c", serve)
        assert out.returncode == 0, out.stderr
        end = time.monotonic() + 30
        while "Serving HTTP" not in docker("logs", self.name).stdout and time.monotonic() < end:  # 等它开始听
            time.sleep(0.1)

    def asked(self) -> bool:
        lg = docker("logs", self.name)
        return "GET /hello.txt" in lg.stdout + lg.stderr

    def close(self) -> None:
        docker("rm", "-f", "-v", self.name)


def fetch_until(host: str, want: str, tries: int) -> str:
    """执行环境里的一条命令：每秒取一次，取到 want 为止；一直取不到打印 never 与最后一次的毛病。"""
    body = (
        "import time, urllib.request as u\n"
        "err = ''\n"
        f"for i in range({tries}):\n"
        "    try:\n"
        f"        got = u.urlopen('http://{host}:8080/hello.txt', timeout=3).read().decode().strip()\n"
        f"        if got == {want!r}:\n"
        "            print(got, i); break\n"
        "    except Exception as e:\n"
        "        err = repr(e)\n"
        "    time.sleep(1)\n"
        "else:\n"
        "    print('never', err)\n"
    )
    return f"python -c {shlex.quote(body)}"


def test_the_relay_is_rebuilt_mid_session_and_the_next_command_reaches_it_by_name(tmp_path):
    relay = Relay(tmp_path / "relay")
    relay.start("v1")
    script = tmp_path / "solve.json"
    steps = [
        {"tool": EXEC, "input": {"cmd": fetch_until(relay.name, "v1", 1), "wait_s": 60}},
        {"tool": EXEC, "input": {"cmd": fetch_until(relay.name, "v2", 60), "wait_s": 120}},
        {
            "tool": DELIVER,
            "input": {"outcome": "answered", "answer": "v2", "self_check": [{"what": "x", "result": "pass"}]},
        },
    ]
    script.write_text(json.dumps({"steps": steps, "resume_steps": []}), encoding="utf-8")
    cfg = StackConfig.load(
        tmp_path / "home",
        E2E / "config.yaml",
        port=0,
        static_dir=None,
        poll_s=0.2,
        dog_interval_s=0.5,
        scripts={"solve": str(script)},
        bases={"basic": IMAGE, "full": IMAGE},
        companions=(relay.name,),
    )
    s = Stack(cfg)
    store = s.settings.store
    risk = [{"resource": "net", "pattern": f"{relay.name}:*", "actions": ["connect"], "risk": "r1"}]
    lanes = {**store.settings["lanes"], "exec_model": "continuous"}
    store.settings = {**store.settings, "lanes": lanes, "risk": risk}
    s.settings.apply()
    url = s.start()
    pid = None
    rebuilt = threading.Event()

    def rebuild() -> None:  # 评测台那边：会话第一次取到之后，删掉中继、同名重建
        end = time.monotonic() + 300
        while time.monotonic() < end and not relay.asked():
            time.sleep(0.3)
        relay.start("v2")
        rebuilt.set()

    try:
        tok = s.human_token
        out = call(url, "/v1/drafts", {"text": f"评测台在 http://{relay.name}:8080/ ，照它的要求取答案。"}, token=tok)
        assert out["lane"] == "open" and [(r["value"], r["on"]) for r in out["stated"]] == [
            (f"{relay.name}:8080", True)
        ]
        for b in out["blobs"]:
            call(url, "/v1/blobs", token=tok, raw=b["text"].encode())
        pid = out["pid"]
        threading.Thread(target=rebuild, daemon=True).start()
        assert call(url, "/v1/problems", {"id": pid, "idem_key": "w1", "ops": out["ops"]}, token=tok)["ok"]
        p = s.graph.state["problems"][pid]
        assert p["exec_model"] == "continuous"
        assert [(r["pattern"], r["risk"]) for r in p["scope"] if r["resource"] == "net"] == [
            (f"{relay.name}:8080", "r1")
        ]

        def solves() -> list[dict]:
            return [l for l in s.graph.state["leases"].values() if l["problem_id"] == pid and l["kind"] == "solve"]

        deadline = time.monotonic() + 300
        while time.monotonic() < deadline:
            rs = call(url, f"/v1/problems/{pid}/status").get("run") or {}
            if rs.get("state") == "delivered" and all(l.get("transcript_ref") for l in solves()):
                break
            time.sleep(1)
        assert rs.get("state") == "delivered" and rebuilt.is_set(), rs
        (lease,) = solves()
        art = s.graph.state["artifacts"][lease["transcript_ref"]]
        first, second, delivered = (c["result"] for c in json.loads(s.blobs.get(art["hash"]))["tool_calls"])
        assert first["output"].startswith("v1 ")
        assert second["output"].startswith("v2 "), second["output"]  # 重建之后，巡查把新的中继接了回去
        assert delivered["ok"]
        sid = s.taskenvs.sid_of(pid)
        nets = docker("inspect", "-f", "{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}", relay.name)
        assert f"{sid}-net" in nets.stdout.split()
    finally:
        s.stop()
        if pid is not None:
            s.taskenvs.destroy(pid)
        relay.close()
