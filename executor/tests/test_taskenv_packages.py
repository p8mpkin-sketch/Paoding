"""任务级环境里装包（执行模型重做 17 §6.1、§6.4；体质变更 006-11）。需要本机 Docker 与出口网关的镜像；没有时跳过。

- 执行容器里是管理员身份，能力只有装系统包要的七项，`no-new-privileges` 照旧；关掉即能力全丢。
- 系统包装得上：带维护脚本的包（建系统用户、改属主、设置组位、切用户执行）。
- 不该做得到的仍然做不到：挂载、建设备节点、新命名空间、换根、原始套接字。
- 工作区的属主：命令写的文件结束后归工作区的属主；只改这条命令期间新建或改过的，不跟符号链接；
  会话后端写的文件命令改得动。新建文件的权限掩码是 022，不随机器变。
- 工作区里预置的虚拟环境：每条命令先找它；pip 装的落在工作区，环境重建后还在；`env status` 列得出装了什么。
"""

import base64
import hashlib
import os
import subprocess
import time
import zipfile
from pathlib import Path

import pytest
from test_docker import ENV, FakeGraph, MemBlobs
from test_taskenv import GW_IMAGE, KEY, NEEDS, SMALL, clean, docker, gateway_ok, make, realm  # noqa: F401  fixture

from paoding_executor.compile import compile_spec
from paoding_executor.contract import DockerExecutor, TaskEnvs
from paoding_executor.taskenv import PKG_CAPS, VENV

pytestmark = pytest.mark.skipif(not gateway_ok(), reason=NEEDS)

# 七项能力在 /proc/self/status 里的位：CHOWN 0、DAC_OVERRIDE 1、FOWNER 3、FSETID 4、KILL 5、SETGID 6、SETUID 7
SEVEN = (1 << 0) | (1 << 1) | (1 << 3) | (1 << 4) | (1 << 5) | (1 << 6) | (1 << 7)
OWNER = (1000, 1000)  # 测试里扮会话后端的那个用户


@pytest.fixture
def ws(tmp_path) -> Path:
    """工作区：属主是会话后端的用户。以管理员身份跑测试时把它改给 1000；否则就是跑测试的这个用户。"""
    d = tmp_path / "ws"
    d.mkdir()
    if os.getuid() == 0:
        os.chown(d, *OWNER)
    return d


@pytest.fixture
def te(tmp_path, realm, ws):  # noqa: F811
    t = make(tmp_path, realm)
    t.ensure("p1", compile_spec("t", [], ENV, "r0", False, str(ws), limits=SMALL))
    return t


def run(te: TaskEnvs, cmd: str, **kw):
    r = te.exec("p1", cmd, next(KEY), **kw)
    assert r.ended_by == "exit", r.output
    return r


def owner_of(p: Path) -> tuple[int, int]:
    st = os.lstat(p)
    return st.st_uid, st.st_gid


def wheel(dest: Path, name: str, ver: str) -> Path:
    """手搓一个纯 Python 的轮子：装它不用联网、不用构建后端。"""
    files = {
        f"{name}.py": b"X = 42\n",
        f"{name}-{ver}.dist-info/METADATA": f"Metadata-Version: 2.1\nName: {name}\nVersion: {ver}\n".encode(),
        f"{name}-{ver}.dist-info/WHEEL": b"Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    }

    def line(path: str, data: bytes) -> str:
        digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
        return f"{path},sha256={digest},{len(data)}\n"

    out = dest / f"{name}-{ver}-py3-none-any.whl"
    with zipfile.ZipFile(out, "w") as z:
        for p, d in files.items():
            z.writestr(p, d)
        record = "".join(line(p, d) for p, d in files.items()) + f"{name}-{ver}.dist-info/RECORD,,\n"
        z.writestr(f"{name}-{ver}.dist-info/RECORD", record)
    return out


# 一个带维护脚本的系统包：建系统用户、建目录并改属主、设置组位、切到那个用户写一个文件。
# 在环境里用 dpkg-deb 现打现装，不用联网
DEB = r"""set -e
mkdir -p /tmp/pdprobe/DEBIAN
cat > /tmp/pdprobe/DEBIAN/control <<'EOF'
Package: pdprobe
Version: 1.0
Architecture: all
Maintainer: test <test@example.invalid>
Description: probe
EOF
cat > /tmp/pdprobe/DEBIAN/postinst <<'EOF'
#!/bin/sh
set -e
useradd --system --no-create-home --shell /usr/sbin/nologin pdsvc
mkdir -p /var/lib/pdprobe
chown pdsvc:pdsvc /var/lib/pdprobe
chmod 2775 /var/lib/pdprobe
setpriv --reuid pdsvc --regid pdsvc --init-groups sh -c 'echo by-pdsvc > /var/lib/pdprobe/f'
EOF
chmod 755 /tmp/pdprobe/DEBIAN/postinst
dpkg-deb --build /tmp/pdprobe /tmp/pdprobe.deb >/dev/null
dpkg -i /tmp/pdprobe.deb
stat -c '%U %a' /var/lib/pdprobe
stat -c '%U' /var/lib/pdprobe/f
"""


# ---------------------------------------------------------------- 身份与能力


def test_commands_run_as_root_with_only_the_seven_capabilities(te):
    out = run(te, "id -u; grep -E '^(CapEff|CapBnd|NoNewPrivs)' /proc/self/status").output.split()
    assert out[0] == "0"
    status = dict(zip(out[1::2], out[2::2], strict=True))
    assert int(status["CapEff:"], 16) == SEVEN and int(status["CapBnd:"], 16) == SEVEN
    assert status["NoNewPrivs:"] == "1"
    assert te.status("p1")["identity"] == {"user": "root", "caps": list(PKG_CAPS)}


def test_a_system_package_with_maintainer_scripts_installs(te):
    """建系统用户、改属主、设置组位（少了 FSETID 会被悄悄丢掉）、切用户执行：全都成。"""
    r = run(te, DEB)
    assert r.exit_code == 0, r.output
    assert r.output.split()[-3:] == ["pdsvc", "2775", "pdsvc"]
    assert te.status("p1")["installed"]["system"] == ["pdprobe"]  # 相对镜像多装的系统包


def test_what_the_environment_still_cannot_do(te):
    cmds = {
        "mount": "mount -t tmpfs none /mnt",
        "mknod": "mknod /tmp/blk b 8 0",
        "unshare": "unshare -n true",
        "chroot": "chroot / true",
        "raw": "python3 -c 'import socket; socket.socket(socket.AF_PACKET, socket.SOCK_RAW)'",
        # 给连接打标记要管网络的能力：出口网关认的就是这个标记，执行环境打不上（改网络规则同理）
        "mark": "python3 -c 'import socket; socket.socket().setsockopt(socket.SOL_SOCKET, 36, 1)'",
        "host_processes": "grep -qs dockerd /proc/[0-9]*/comm",  # 看不到宿主的进程
    }
    for what, cmd in cmds.items():
        r = run(te, cmd)
        assert r.exit_code != 0, f"{what} 应当做不到：{r.output}"


def test_switching_system_packages_off_drops_every_capability(tmp_path, realm, ws):  # noqa: F811
    te = TaskEnvs(
        DockerExecutor(FakeGraph(), MemBlobs(), "tok-exec"),
        realm,
        tmp_path / "state",
        gateway_image=GW_IMAGE,
        system_packages=False,
    )
    te.ensure("p1", compile_spec("t", [], ENV, "r0", False, str(ws), limits=SMALL))
    out = run(te, "grep CapEff /proc/self/status").output.split()
    assert int(out[1], 16) == 0
    assert te.status("p1")["identity"] == {"caps": []}


# ---------------------------------------------------------------- 工作区的属主与掩码


def test_what_a_command_writes_belongs_to_the_workspace_owner_afterwards(te, ws):
    want = owner_of(ws)
    run(te, "mkdir -p a/b && echo x > a/b/f && ln -s /etc/passwd lnk && touch -h lnk")
    for p in (ws / "a", ws / "a" / "b", ws / "a" / "b" / "f", ws / "lnk"):
        assert owner_of(p) == want, p
    # 不跟符号链接：链接指向的容器里的文件属主不动
    assert run(te, "stat -c %u /etc/passwd").output.strip() == "0"


def test_only_what_changed_during_the_command_is_given_back(te, ws):
    """命令开始之前就在、管理员属主的文件（这里绕过执行层直接写一个）不改：只认这条命令期间改过的。"""
    sid = te.sid_of("p1")
    subprocess.run(["docker", "exec", "-u", "0", sid, "sh", "-c", "echo old > /workspace/old"], check=True)
    flat = owner_of(ws / "old")
    if flat != (0, 0):
        # 桌面版的容器引擎（cz 的电脑上读到 501:20）把绑定挂载的属主拉平成挂载目录的属主：容器里管理员建的文件，
        # 这边看就不是管理员的，“老文件仍是管理员的”这个前提摆不出来。Linux 上的引擎不拉平，这条照真测（CI 上不许跳过）
        pytest.skip(f"容器引擎把绑定挂载的属主拉平了：管理员建的文件这边读到 {flat[0]}:{flat[1]}，前提摆不出来")
    time.sleep(2.2)  # 往前留的那一秒之外
    run(te, "echo new > new")
    assert owner_of(ws / "old") == (0, 0)
    assert owner_of(ws / "new") == owner_of(ws)


def test_the_session_side_and_the_command_side_can_change_each_others_files(te, ws):
    host = ws / "by-session.txt"
    host.write_text("from the session\n")
    os.chmod(host, 0o644)
    if os.getuid() == 0:
        os.chown(host, *OWNER)
    run(te, "echo appended >> by-session.txt && echo mine > by-command.txt")
    assert host.read_text() == "from the session\nappended\n"
    mine = ws / "by-command.txt"
    assert owner_of(mine) == owner_of(ws)
    if os.getuid() in (0, owner_of(ws)[0]):
        with mine.open("a") as f:  # 会话后端那一边（同一个用户）改得动
            f.write("and the session\n")


def test_new_files_get_umask_022_whatever_the_container_service_uses(te, ws):
    out = run(te, "umask; touch f; mkdir d; stat -c %a f d").output.split()
    assert out == ["0022", "644", "755"]


def test_the_ownership_step_walks_but_does_not_rewrite_a_big_workspace(te, ws):
    """工作区里有两万个文件时，一条什么也不写的命令：改属主这一步只是走一遍（只看状态改变时间），一个也不改。
    读数写进测试输出，给变更表用。"""
    run(te, "mkdir many && cd many && seq 1 20000 | xargs touch", wait_s=120)
    assert owner_of(ws / "many" / "20000") == owner_of(ws)
    time.sleep(2.2)
    t0 = time.monotonic()
    run(te, "true")
    took = time.monotonic() - t0
    t1 = time.monotonic()
    te._own(te._envs["p1"], time.time())
    own = time.monotonic() - t1
    print(f"两万个文件的工作区：一条 true 来回 {took * 1000:.0f} ms，其中改属主这一步 {own * 1000:.0f} ms")
    assert own < 3.0


# ---------------------------------------------------------------- 虚拟环境


def test_every_command_finds_the_workspace_venv_first(te, ws):
    out = run(
        te, "command -v python; command -v pip; echo $VIRTUAL_ENV; python -c 'import sys, pip; print(sys.prefix)'"
    ).output
    assert out.split() == [f"{VENV}/bin/python", f"{VENV}/bin/pip", VENV, VENV]
    assert owner_of(ws / ".venv" / "bin" / "python") == owner_of(ws)  # 预置的这一份也归工作区的属主


def test_pip_installs_into_the_workspace_and_survive_a_rebuild(te, ws):
    whl = wheel(ws, "pdprobe", "1.0")
    if os.getuid() == 0:
        os.chown(whl, *OWNER)
    r = run(te, f"pip install -q {whl.name} && python -c 'import pdprobe; print(pdprobe.__file__)'")
    assert r.exit_code == 0 and r.output.strip() == f"{VENV}/lib/python3.12/site-packages/pdprobe.py", r.output
    assert "pip as the 'root' user" not in r.output  # 管理员身份装进虚拟环境：不提示
    assert te.status("p1")["installed"]["pip"] == ["pdprobe==1.0"]
    run(te, DEB)
    docker("rm", "-f", te.sid_of("p1"))  # 环境没了
    again = te.exec("p1", "true", next(KEY))
    assert again.reason == "env_rebuilt"
    assert run(te, "python -c 'import pdprobe; print(pdprobe.X)'").output.strip() == "42"  # 工作区里的还在
    assert te.status("p1")["installed"] == {"pip": ["pdprobe==1.0"], "system": []}  # 装进系统的要重装


def test_status_does_not_wake_a_hibernated_environment(te):
    te.hibernate("p1")
    st = te.status("p1")
    assert st["state"] != "running" and st["installed"] is None
