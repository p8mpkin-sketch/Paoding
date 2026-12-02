"""能力完整的执行环境镜像 full（执行模型重做 17 §6.3、§6.4；`scripts/images/full/`）。

在任务级环境里起这个镜像，看：清单里的每一样都在、看得见、用得上；清单写进了镜像；工作区里的虚拟环境看得见
镜像里装的库，pip 装的落在虚拟环境里；编得了、跑得了一个 C 程序。不联网（装包的那一步用现打的轮子）。

要先建好镜像：`docker build -t paoding-full:1 scripts/images/full`。CI 里单独的一个任务建它并跑这个文件
（`.github/workflows/image-full.yml`，设 `PD_IMAGE_FULL=required`：那里镜像不在即失败）。别处没建时跳过。
"""

from __future__ import annotations

import base64
import hashlib
import itertools
import os
import re
import subprocess
import uuid
import zipfile
from pathlib import Path

import pytest

from paoding_executor.contract import DockerExecutor, Limits, TaskEnvs, compile_spec

ROOT = Path(__file__).resolve().parents[2]
HERE = ROOT / "scripts" / "images" / "full"
IMAGE = os.environ.get("PD_FULL_IMAGE", "paoding-full:1")
GATEWAY = os.environ.get("PD_GATEWAY_IMAGE", "paoding-gateway:1")
KEY = (f"k{i}" for i in itertools.count(1))
# pip 的包名 → import 的名字（不一样的那几个）
IMPORTS = {"pycryptodome": "Crypto", "pwntools": "pwn", "beautifulsoup4": "bs4", "pyyaml": "yaml", "z3-solver": "z3"}
# 清单里几样系统包带的命令（包名与命令名不一样的那几个）：命令找得到才算装上
COMMANDS = (
    "gcc",
    "make",
    "git",
    "curl",
    "wget",
    "jq",
    "ps",
    "rg",
    "sqlite3",
    "nc",
    "dig",
    "openssl",
    "xz",
    "pkg-config",
)


def listed(name: str) -> list[str]:
    """清单文件里的条目：去掉注释与空行。"""
    out = []
    for line in (HERE / name).read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            out.append(line)
    return out


def have(image: str) -> bool:
    try:
        return subprocess.run(["docker", "image", "inspect", image], capture_output=True).returncode == 0
    except OSError:
        return False


if os.environ.get("PD_IMAGE_FULL") == "required":
    assert have(IMAGE) and have(GATEWAY), f"CI 的这一步要先建好 {IMAGE} 与 {GATEWAY}"
pytestmark = pytest.mark.skipif(
    not (have(IMAGE) and have(GATEWAY)), reason=f"没有建能力完整的镜像 {IMAGE}（或出口网关的镜像）"
)


class Graph:
    def submit(self, token, pid, idem_key, ops):
        return {"ok": True, "results": [{"ok": True, "id": f"a_{idem_key}"}]}


class Blobs:
    def __init__(self):
        self.d: dict[str, bytes] = {}

    def put(self, data):
        data = data if isinstance(data, bytes) else data.read()
        h = hashlib.sha256(data).hexdigest()
        self.d[h] = data
        return h

    def get(self, h, start=0, end=None):
        return self.d[h][start:end]


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    realm = "f" + uuid.uuid4().hex[:8]
    ws = tmp_path_factory.mktemp("full") / "ws"
    ws.mkdir()
    if os.getuid() == 0:
        os.chown(ws, 1000, 1000)
    te = TaskEnvs(DockerExecutor(Graph(), Blobs(), "tok"), realm, ws.parent / "state", gateway_image=GATEWAY)
    spec = compile_spec(
        "t",
        [],
        {"base": IMAGE, "baseline_ref": f"{IMAGE}@test"},
        "r0",
        False,
        str(ws),
        limits=Limits(cpu=2.0, mem_mb=2048, pids=512, wall_s=0),
    )
    te.ensure("p1", spec)
    yield te, ws
    te.destroy("p1")
    for net in subprocess.run(
        ["docker", "network", "ls", "-q", "--filter", f"label=paoding.realm={realm}"], capture_output=True, text=True
    ).stdout.split():
        subprocess.run(["docker", "network", "rm", net], capture_output=True)


def run(env, cmd: str, wait_s: int = 300) -> str:
    te, _ = env
    r = te.exec("p1", cmd, next(KEY), wait_s=wait_s)
    assert r.ended_by == "exit" and r.exit_code == 0, r.output
    return r.output


def test_every_library_on_the_list_imports_from_the_workspace_venv(env):
    names = [re.split(r"[<>=!~\[ ]", x, maxsplit=1)[0] for x in listed("pip.txt")]
    mods = [IMPORTS.get(n.lower(), n.replace("-", "_")) for n in names]
    out = run(env, "python -c 'import sys; print(sys.prefix)'; python -c " + repr("import " + ", ".join(mods)))
    assert out.split()[0] == "/workspace/.venv"  # 看得见镜像里的库，是因为虚拟环境带着系统的那一份


def test_every_system_package_on_the_list_is_installed(env):
    pkgs = listed("apt.txt")
    out = run(env, "dpkg-query -W -f '${Package} ${Status}\\n' " + " ".join(pkgs))
    status = dict(line.split(" ", 1) for line in out.strip().splitlines())
    assert {p: status.get(p, "") for p in pkgs} == {p: "install ok installed" for p in pkgs}
    run(env, " && ".join(f"command -v {c} >/dev/null" for c in COMMANDS))


def test_the_image_says_what_went_into_it(env):
    out = run(env, "cat /etc/paoding/full/manifest.txt")
    sections = dict(re.findall(r"\[(\w+)\]\n(.*?)(?=\n\[|\Z)", out, flags=re.S))
    apt = {line.split("=", 1)[0] for line in sections["apt"].split()}
    pip = {line.split("==", 1)[0].lower() for line in sections["pip"].split()}
    assert set(listed("apt.txt")) <= apt
    assert {re.split(r"[<>=!~\[ ]", x, maxsplit=1)[0].lower() for x in listed("pip.txt")} <= pip
    assert "python 3.12" in sections["system"]


def test_a_c_program_builds_and_runs(env):
    run(env, "printf '#include <stdio.h>\\nint main(void){puts(\"built\");return 0;}\\n' > hello.c")
    assert run(env, "make hello >/dev/null && ./hello").strip() == "built"


def test_pip_installs_land_in_the_workspace_and_leave_the_image_alone(env):
    _, ws = env
    name, ver = "pdfullprobe", "1.0"
    files = {
        f"{name}.py": b"X = 7\n",
        f"{name}-{ver}.dist-info/METADATA": f"Metadata-Version: 2.1\nName: {name}\nVersion: {ver}\n".encode(),
        f"{name}-{ver}.dist-info/WHEEL": b"Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    }
    rows = "".join(
        f"{p},sha256={base64.urlsafe_b64encode(hashlib.sha256(d).digest()).rstrip(b'=').decode()},{len(d)}\n"
        for p, d in files.items()
    )
    whl = ws / f"{name}-{ver}-py3-none-any.whl"
    with zipfile.ZipFile(whl, "w") as z:
        for p, d in files.items():
            z.writestr(p, d)
        z.writestr(f"{name}-{ver}.dist-info/RECORD", rows + f"{name}-{ver}.dist-info/RECORD,,\n")
    out = run(env, f"pip install -q {whl.name} && python -c 'import {name}; print({name}.__file__)'")
    assert out.strip().startswith("/workspace/.venv/lib/")
    assert run(env, f"/usr/local/bin/python3 -c 'import {name}' 2>&1 || echo absent").strip().endswith("absent")
