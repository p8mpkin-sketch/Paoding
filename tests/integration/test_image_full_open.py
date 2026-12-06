"""做完模型的题开在能力完整的镜像上（变更表 006 第十七节），在全栈上、真容器里走一遍。

一句话开题：开题批次里 env 带着镜像此刻的摘要；之后登记的名字改指别的镜像，这道题照旧起开题时那一版；求解会话
起来时，镜像自己那份清单（建镜像时拷进去的 apt.txt、pip.txt）里的每一样都在它的环境里；处境里的那句清单就是从
这个镜像里读的；交付时抓的环境清单里有镜像的系统一节。

要先建好镜像：`docker build -t paoding-full:1 scripts/images/full`（PD_FULL_IMAGE 可以换成别的名字）。CI 里与
test_image_full.py 同一个任务，x86 与 ARM64 各跑一遍（.github/workflows/image-full.yml，设 PD_IMAGE_FULL=required：
那里镜像不在即失败）。别处没建时跳过。
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
E2E = ROOT / "scripts" / "e2e"
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(E2E))

from drive import call  # noqa: E402
from image_registry import LIST_CMD, note_of  # noqa: E402

# 契约在前：dog 与契约互相引用，先单独读 dog 会循环（组装根也是先读契约）
from paoding_watchdog import contract, dog  # noqa: E402,F401
from stack import Stack, StackConfig, docker_available  # noqa: E402

IMAGE = os.environ.get("PD_FULL_IMAGE", "paoding-full:1")
GW = os.environ.get("PD_GATEWAY_IMAGE", "paoding-gateway:1")
OTHER = "paoding-gateway:1"  # 开题之后把登记的名字改指它：随便一个在的、不是这一版的镜像
TEXT = "看看这个环境里装了哪些编译与密码学工具，写一份说明。"
ENV, EXEC, DELIVER = (f"mcp__paoding__{t}" for t in ("env", "exec", "deliver"))
# pip 的包名 → import 的名字（不一样的那几个；与 test_image_full.py 同一张）
IMPORTS = {"pycryptodome": "Crypto", "pwntools": "pwn", "beautifulsoup4": "bs4", "pyyaml": "yaml", "z3-solver": "z3"}


def image_id(ref: str) -> str | None:
    try:
        r = subprocess.run(["docker", "image", "inspect", "-f", "{{.Id}}", ref], capture_output=True, text=True)
    except OSError:
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def ready() -> bool:
    return docker_available() and image_id(IMAGE) is not None and image_id(GW) is not None


if os.environ.get("PD_IMAGE_FULL") == "required":
    assert ready(), f"CI 的这一步要先建好 {IMAGE} 与 {GW}"
pytestmark = pytest.mark.skipif(not ready(), reason=f"没有建能力完整的镜像 {IMAGE}（或出口网关的镜像）")


def listing(ref: str) -> str:
    """镜像自己带的那份清单（与组装根读处境那句清单的是同一条命令）。"""
    out = subprocess.run(
        ["docker", "run", "--rm", "--network", "none", "--entrypoint", "sh", ref, "-c", LIST_CMD],
        capture_output=True,
        text=True,
        check=True,
    )
    return out.stdout


def items(text: str, section: str) -> list[str]:
    body = re.search(rf"^\[{section}\]\n(.*?)(?=^\[|\Z)", text, flags=re.S | re.M)
    assert body, f"镜像里的清单没有 [{section}] 一节"
    return [x for x in (line.split("#", 1)[0].strip() for line in body.group(1).splitlines()) if x]


def check_cmd(apt: list[str], pip: list[str]) -> str:
    names = [re.split(r"[<>=!~\[ ]", x, maxsplit=1)[0] for x in pip]
    mods = [IMPORTS.get(n.lower(), n.replace("-", "_")) for n in names]
    return (
        "test -f /etc/paoding/full/manifest.txt && "
        "dpkg-query -W -f '${Package} ${Status}\\n' " + " ".join(apt) + " && "
        "python -c " + repr("import " + ", ".join(mods)) + " && echo imports-ok"
    )


def test_a_run_to_completion_task_starts_on_the_image_it_opened_on_with_everything_on_its_list(tmp_path):
    iid = image_id(IMAGE)
    assert iid is not None
    text = listing(IMAGE)
    apt, pip = items(text, "apt"), items(text, "pip")
    assert apt and pip
    tag = f"paoding-full-pin:{uuid.uuid4().hex[:8]}"  # 登记用的名字：开题之后改指别的镜像
    subprocess.run(["docker", "tag", IMAGE, tag], check=True)
    script = tmp_path / "solve.json"
    steps = [
        {"tool": ENV, "input": {"action": "status"}},
        {"tool": EXEC, "input": {"cmd": check_cmd(apt, pip), "wait_s": 300}},
        {
            "tool": DELIVER,
            "input": {
                "outcome": "answered",
                "answer": "清单里的都在",
                "claims": [{"text": "清单里的系统包都装着，库都 import 得到", "refs": ["$r1.artifact"]}],
            },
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
        bases={"basic": "python:3.12-slim", "full": tag},
        gateway_image=GW,
    )
    s = Stack(cfg)
    store = s.settings.store
    store.settings = {**store.settings, "lanes": {**store.settings["lanes"], "exec_model": "continuous"}}
    s.settings.apply()
    url = s.start()
    pid = None
    try:
        tok = s.human_token
        out = call(url, "/v1/drafts", {"text": TEXT}, token=tok)
        assert out["lane"] == "open"
        opened = out["ops"][-1]["body"]
        assert opened["env"] == {"base": "full", "baseline_ref": f"full@{iid}"}
        assert {"field": "env", "value": f"full@{iid}"}.items() <= next(
            r for r in out["derivation"] if r["field"] == "env"
        ).items()
        hz = call(url, "/healthz")["components"]["executor"]["continuous"]
        assert hz == {"base": "full", "image": tag, "digest": iid}
        # 开题之后登记的名字改指别的镜像（例如重新建了一版）：这道题不跟着换
        subprocess.run(["docker", "tag", OTHER, tag], check=True)
        assert image_id(tag) != iid
        for b in out["blobs"]:
            call(url, "/v1/blobs", token=tok, raw=b["text"].encode())
        pid = out["pid"]
        assert call(url, "/v1/problems", {"id": pid, "idem_key": "w1", "ops": out["ops"]}, token=tok)["ok"]
        p = s.graph.state["problems"][pid]
        assert p["exec_model"] == "continuous" and p["env"] == {"base": "full", "baseline_ref": f"full@{iid}"}

        def solves() -> list[dict]:
            return [l for l in s.graph.state["leases"].values() if l["problem_id"] == pid and l["kind"] == "solve"]

        deadline = time.monotonic() + 420
        rs: dict = {}
        while time.monotonic() < deadline:
            rs = call(url, f"/v1/problems/{pid}/status").get("run") or {}
            if rs.get("state") == "delivered" and all(l.get("transcript_ref") for l in solves()):
                break
            time.sleep(2)
        assert rs.get("state") == "delivered", rs

        (lease,) = solves()
        lease_ref = s.graph.state["artifacts"][lease["transcript_ref"]]
        tr = json.loads(s.blobs.get(lease_ref["hash"]))
        status, checked, delivered = (c["result"] for c in tr["tool_calls"])
        # 起的是开题时那一版（按摘要起），env status 里看得到
        assert status["image"] == iid and status["baseline_ref"] == f"full@{iid}", status
        # 清单里的每一样都在这个环境里
        assert checked["exit_code"] == 0, checked["output"]
        assert "imports-ok" in checked["output"]
        installed = dict(line.split(" ", 1) for line in checked["output"].splitlines() if line.count(" ") >= 3)
        assert {a: installed.get(a, "") for a in apt} == {a: "install ok installed" for a in apt}
        # 处境里的那句清单是从这个镜像里读的
        system = (s.adapter_cfg.root / lease["id"] / "system.md").read_text(encoding="utf-8")
        assert f"镜像 full@{iid[:19]}（{note_of(text)}；全表用 env 看）" in system
        # 交付时抓的环境清单里有镜像的系统一节
        assert delivered["ok"] and delivered.get("environment")
        env_art = s.graph.state["artifacts"][delivered["environment"]]
        assert "[system]" in s.blobs.get(env_art["hash"]).decode()
    finally:
        s.stop()
        subprocess.run(["docker", "rmi", tag], capture_output=True)
        if pid is not None and s.taskenvs is not None:
            s.taskenvs.destroy(pid)
