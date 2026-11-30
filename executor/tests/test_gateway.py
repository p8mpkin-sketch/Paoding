"""沙箱网络隔离网关（docs/design/host-loopback/ §7，第零步）。

原来 `<sid>-net` 与 `<sid>-up-net` 只是 `--internal`：没有出站路由，但网桥在宿主上的网关地址容器连得到，
宿主上监听全部接口（0.0.0.0）的服务于是不经授权、不经闸门就对沙箱敞开，`touched` 里也看不到。
前一半用假容器命令行测建网的参数与退路，不需要 Docker；后一半在真 Docker 上验“连网关地址上的宿主服务被拒”。
"""

from __future__ import annotations

import ipaddress
import json
import logging
import socket
import subprocess
import threading
import uuid

import pytest
from test_docker import ENV, GET, IMAGE, PROBE, WS_RULE, FakeGraph, MemBlobs, _docker_ok, _net
from test_reclaim import daemon, spec  # noqa: F401  （daemon 是夹具）

from paoding_executor.compile import compile_spec
from paoding_executor.runtime import ISOLATED, DockerExecutor

needs_docker = pytest.mark.skipif(not _docker_ok(), reason="需要 Docker 与本地镜像 python:3.12-slim")


# ---------- 建网的参数与退路（假容器命令行） ----------


def _options(daemon, name: str) -> list[str]:  # noqa: F811
    return json.loads((daemon.root / "networks" / f"{name}.json").read_text())["options"]


def _fake_ex() -> DockerExecutor:
    return DockerExecutor(graph=None, blobs=None, token="t")  # type: ignore[arg-type]


def test_networks_are_created_with_isolated_gateway(daemon, tmp_path):  # noqa: F811
    ex = _fake_ex()
    ex._network("n1", ["--label", "k=v"])
    assert _options(daemon, "n1") == [ISOLATED] and ex._isolated is True
    line = next(c for c in daemon.calls() if c.startswith("network create"))
    assert "--internal" in line  # 隔离网关是加在内部网络上的，不是代替它


def test_old_docker_falls_back_and_says_so(daemon, caplog):  # noqa: F811
    """不认隔离网关的老版本：退回普通内部网络，记一条警告；之后不再每次都试一遍。"""
    daemon.plan(no_isolated=True)
    ex = _fake_ex()
    with caplog.at_level(logging.WARNING, logger="executor"):
        ex._network("n1", [])
    assert _options(daemon, "n1") == [] and ex._isolated is False
    assert any("隔离网关" in r.getMessage() for r in caplog.records)
    before = len(daemon.calls())
    ex._network("n2", [])
    assert _options(daemon, "n2") == [] and len(daemon.calls()) == before + 1  # 只发一条，不再先试带选项的


def test_other_failures_are_not_mistaken_for_an_old_docker(daemon):  # noqa: F811
    """建网络因为别的毛病失败：照常抛出，也不把这台机器记成“不认隔离网关”（否则以后都悄悄降级）。"""
    daemon.plan(net_fail=True, net_error="could not find an available IPv4 address pool")
    ex = _fake_ex()
    with pytest.raises(subprocess.CalledProcessError):
        ex._network("n1", [])
    assert ex._isolated is None and daemon.networks() == []
    daemon.plan()
    ex._network("n1", [])
    assert _options(daemon, "n1") == [ISOLATED] and ex._isolated is True
    daemon.plan(net_fail=True)  # 认过一次之后再失败：不退路，直接抛
    with pytest.raises(subprocess.CalledProcessError):
        ex._network("n2", [])
    assert ex._isolated is True and daemon.networks() == ["n1"]


# ---------- 真 Docker：网关地址上的宿主服务 ----------

PROBE_PY = "import socket,sys\ns=socket.socket();s.settimeout(3)\nsys.exit(0 if s.connect_ex(('{h}',{p}))==0 else 7)"


@pytest.fixture
def ex(tmp_path):
    import os

    os.chmod(tmp_path, 0o777)
    e = DockerExecutor(FakeGraph(), MemBlobs(), "tok-exec")
    yield e
    for sid in list(e._live):
        e.destroy(sid)


@pytest.fixture
def host_service():
    """宿主上监听全部接口的服务：接一条连接就回一行。"""
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("0.0.0.0", 0))
    srv.listen(8)
    hits: list[str] = []

    def serve() -> None:
        while True:
            try:
                c, addr = srv.accept()
            except OSError:
                return
            hits.append(addr[0])
            c.sendall(b"host-secret\n")
            c.close()

    threading.Thread(target=serve, daemon=True).start()
    yield srv.getsockname()[1], hits
    srv.close()


def _inspect(net: str, fmt: str) -> str:
    return (
        subprocess.run(["docker", "network", "inspect", "--format", fmt, net], capture_output=True, check=True)
        .stdout.decode()
        .strip()
    )


def _gateway(net: str) -> str:
    """网桥在宿主上的网关地址：子网的第一个地址。隔离网关的网络上 Docker 不再给网桥配这个地址
    （IPAM 里也不列），所以按子网算，不从 IPAM 读——读出来是空的，探它等于什么也没验。"""
    subnet = ipaddress.ip_network(_inspect(net, "{{(index .IPAM.Config 0).Subnet}}"))
    return str(next(subnet.hosts()))


def _host_addresses() -> list[str]:
    """宿主别的地址：默认网桥的网关、宿主名解析到的地址。沙箱没有路由，这些也都不该到得了。"""
    out = {_inspect("bridge", "{{(index .IPAM.Config 0).Gateway}}")}
    try:
        out.update(i[4][0] for i in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET))
    except OSError:
        pass
    return sorted(a for a in out if a and not a.startswith("127."))


def _isolated(net: str) -> bool:
    return _inspect(net, '{{index .Options "com.docker.network.bridge.gateway_mode_ipv4"}}') == "isolated"


@pytest.fixture(scope="module")
def target():
    name = f"pdt-{uuid.uuid4().hex[:6]}-gw"
    subprocess.run(
        ["docker", "run", "-d", "--name", name, IMAGE, "python", "-m", "http.server", "8080"],
        check=True,
        capture_output=True,
    )
    yield name
    subprocess.run(["docker", "rm", "-f", name], capture_output=True)


@needs_docker
def test_the_control_plain_internal_network_reaches_the_host(host_service):
    """对照：只加 `--internal` 的网络上，容器连得到网关地址上的宿主服务。这条不成立，下面那条就什么也没验。"""
    port, hits = host_service
    net = f"pdt-{uuid.uuid4().hex[:6]}-plain"
    subprocess.run(["docker", "network", "create", "--internal", net], check=True, capture_output=True)
    try:
        assert _gateway(net) == _inspect(net, "{{(index .IPAM.Config 0).Gateway}}")  # 按子网算的就是网关地址
        cmd = PROBE.format(h=_gateway(net), p=port)
        p = subprocess.run(
            ["docker", "run", "--rm", "--network", net, "--cap-drop", "ALL", IMAGE, "sh", "-c", cmd],
            capture_output=True,
        )
    finally:
        subprocess.run(["docker", "network", "rm", net], capture_output=True)
    if p.returncode != 0:
        pytest.skip("这台机器上普通内部网络本来就到不了网关地址（例如宿主防火墙），对照不成立")
    assert hits


@needs_docker
def test_sandbox_cannot_reach_host_services_on_the_gateway(ex, tmp_path, host_service, target):
    """回归（§7）：沙箱连网关地址上的宿主服务必须被拒；闸门的别名解析与转发不受影响。"""
    port, hits = host_service
    sid = ex.launch(compile_spec("gw", [WS_RULE, _net(target, 8080)], ENV, "r0", False, str(tmp_path)), "l_1")
    assert ex._isolated is True
    for net in (f"{sid}-net", f"{sid}-up-net"):
        assert _isolated(net)
        r = ex.exec(sid, PROBE.format(h=_gateway(net), p=port), "p1", f"gw-{net[-6:]}")
        assert r.exit_code != 0, f"沙箱连到了 {net} 网关地址上的宿主服务"
    for n, addr in enumerate(_host_addresses()):
        assert ex.exec(sid, PROBE.format(h=addr, p=port), "p1", f"ha-{n}").exit_code != 0, addr
    assert hits == []  # 宿主服务一条连接都没见到
    assert ex.exec(sid, GET.format(h=target, p=8080), "p1", "ok").output.strip() == "200"  # 授权的照通
    # 闸门那一侧同样到不了宿主：它的两只脚都在隔离网关的网络上
    gate = ex._live[sid]["gate_of"][target]
    for net in (f"{sid}-net", f"{sid}-up-net"):
        probe = PROBE_PY.format(h=_gateway(net), p=port)
        assert subprocess.run(["docker", "exec", gate, "python", "-c", probe], capture_output=True).returncode == 7
    assert hits == []


@needs_docker
def test_hot_added_upstream_network_is_isolated_too(ex, tmp_path, host_service, target):
    """零出站开起的沙箱没有上游网络；热加时才建的那一张同样隔离网关。"""
    port, hits = host_service
    sid = ex.launch(compile_spec("gh", [WS_RULE], ENV, "r0", False, str(tmp_path)), "l_1")
    assert ex.exec(sid, PROBE.format(h=_gateway(f"{sid}-net"), p=port), "p1", "a").exit_code != 0
    ex.reconcile(sid, compile_spec("gh", [WS_RULE, _net(target, 8080)], ENV, "r0", False, str(tmp_path)))
    assert _isolated(f"{sid}-up-net")
    assert ex.exec(sid, GET.format(h=target, p=8080), "p1", "b").output.strip() == "200"
    assert ex.exec(sid, PROBE.format(h=_gateway(f"{sid}-up-net"), p=port), "p1", "c").exit_code != 0
    assert hits == []
