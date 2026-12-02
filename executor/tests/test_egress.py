"""出口网关（执行模型重做 17 §7.2；体质变更 006-10）。需要本机 Docker、python:3.12-slim 与网关镜像；没有时跳过。

外面的世界用一张单独的网络来演：上面有一个解析器、一个“包源”、一个不在任何表里的站点。这张网络的网段取自
保留给测试用的那一段（198.18.0.0/15），在网关眼里它不是私网。另有一张私网网段的网络，演内网。

006-10 要证明的：包源连得通、装得上一个包；表外的地址不通；焚决的口、宿主的其他口、私网不通；名字解析不泄到
表外；执行环境给自己的连接打不上放行标记、改不了规则；网关没了执行环境即断网。
"""

import io
import itertools
import json
import os
import random
import socket
import struct
import subprocess
import tempfile
import threading
import time
import uuid
import zipfile
from types import SimpleNamespace

import pytest
from test_docker import ENV, IMAGE, FakeGraph, MemBlobs
from test_lifecycle import names
from test_taskenv import GW_IMAGE, NEEDS, gateway_ok

from paoding_executor import egress
from paoding_executor.compile import Limits, ScopeError, compile_spec, split_target, target_text
from paoding_executor.contract import DockerExecutor, TaskEnvs
from paoding_executor.runtime import bind_args
from paoding_executor.taskenv import REALM

docker_only = pytest.mark.skipif(not gateway_ok(), reason=NEEDS)
KEY = (f"e{i}" for i in itertools.count(1))
SMALL = Limits(cpu=1.0, mem_mb=256, pids=128, wall_s=0)

# 演“外面的解析器”：按表回答 IPv4 地址，表里没有的名字答不存在。表是一段 JSON，或一个文件的路径（每问一次
# 读一次：测试改了文件，名字就换了地址）
DNS = r"""
import json, socket, struct, sys
src = sys.argv[1]
def table():
    return json.load(open(src)) if src.startswith("/") else json.loads(src)
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.bind(("0.0.0.0", 53))
while True:
    msg, peer = s.recvfrom(4096)
    i, labels = 12, []
    while msg[i]:
        labels.append(msg[i + 1 : i + 1 + msg[i]].decode()); i += 1 + msg[i]
    name, qtype, q = ".".join(labels).lower(), struct.unpack("!H", msg[i + 1 : i + 3])[0], msg[12 : i + 5]
    ips = table().get(name) if qtype == 1 else []
    if ips is None:
        s.sendto(msg[:2] + b"\x81\x83\0\1\0\0\0\0\0\0" + q, peer); continue
    body = b"".join(b"\xc0\x0c\0\1\0\1\0\0\0\x3c\0\4" + socket.inet_aton(ip) for ip in ips)
    s.sendto(msg[:2] + b"\x81\x80\0\1" + struct.pack("!H", len(ips)) + b"\0\0\0\0" + q + body, peer)
"""
SERVE = (
    "import http.server, os; os.chdir('/srv'); "
    "http.server.test(HandlerClass=http.server.SimpleHTTPRequestHandler, port=8080, bind='0.0.0.0')"
)
GET = (
    'python -c "import urllib.request as u; '
    "print(u.urlopen('http://{h}:{p}/hello.txt', timeout=5).read().decode().strip())\""
)
UDP = (
    'python -c "import socket; s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.settimeout(2); '
    "s.sendto(b'x', ('{h}', {p})); s.recvfrom(16)\""
)
TCP = "python -c \"import socket; socket.create_connection(('{h}', {p}), timeout=4).close(); print('connected')\""


def docker(*args: str, check: bool = False) -> str:
    p = subprocess.run(["docker", *args], capture_output=True, check=check)
    return p.stdout.decode().strip()


def ip_of(name: str, net: str) -> str:
    return docker("inspect", "-f", f'{{{{(index .NetworkSettings.Networks "{net}").IPAddress}}}}', name, check=True)


def wheel() -> bytes:
    """一个最小的纯 Python 包：装上之后 import tinypkg 得到 VALUE。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("tinypkg/__init__.py", "VALUE = 'installed-through-the-gateway'\n")
        z.writestr("tinypkg-1.0.dist-info/METADATA", "Metadata-Version: 2.1\nName: tinypkg\nVersion: 1.0\n")
        z.writestr(
            "tinypkg-1.0.dist-info/WHEEL",
            "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        )
        z.writestr("tinypkg-1.0.dist-info/RECORD", "")
    return buf.getvalue()


class World:
    """演外面的那几样东西。name(x) 是容器名，ip(x) 是它在那张网络上的地址。"""

    def __init__(self, tmp, subnet: str | None):
        self.tag = "pdw" + uuid.uuid4().hex[:6]
        self.net = f"{self.tag}-net"
        docker("network", "create", *(["--subnet", subnet] if subnet else []), self.net, check=True)
        srv = tmp / self.tag
        (srv / "simple" / "tinypkg").mkdir(parents=True)
        (srv / "hello.txt").write_text("hello from outside\n")
        (srv / "tinypkg-1.0-py3-none-any.whl").write_bytes(wheel())
        (srv / "simple" / "tinypkg" / "index.html").write_text(
            '<a href="../../tinypkg-1.0-py3-none-any.whl">tinypkg-1.0-py3-none-any.whl</a>'
        )
        os.chmod(srv, 0o755)
        for who in ("pkg", "other"):
            args = [
                "run",
                "-d",
                "--name",
                self.name(who),
                "--network",
                self.net,
                *bind_args(srv, "/srv", readonly=True),
            ]
            docker(*args, IMAGE, "python", "-c", SERVE, check=True)
        self.table = {"pkg.test": [self.ip("pkg")], "other.test": [self.ip("other")]}
        docker(
            "run",
            "-d",
            "--name",
            self.name("dns"),
            "--network",
            self.net,
            IMAGE,
            "python",
            "-c",
            DNS,
            json.dumps(self.table),
            check=True,
        )
        self.gateway = docker("network", "inspect", "-f", "{{(index .IPAM.Config 0).Gateway}}", self.net, check=True)

    def name(self, who: str) -> str:
        return f"{self.tag}-{who}"

    def ip(self, who: str) -> str:
        return ip_of(self.name(who), self.net)

    def close(self) -> None:
        for who in ("pkg", "other", "dns"):
            docker("rm", "-f", "-v", self.name(who))
        docker("network", "rm", self.net)


def subnet() -> str:
    return f"198.18.{random.randint(1, 250)}.0/24"


@pytest.fixture(scope="module")
def wan(tmp_path_factory):
    w = World(tmp_path_factory.mktemp("wan"), subnet())
    yield w
    w.close()


@pytest.fixture(scope="module")
def lan(tmp_path_factory):
    w = World(tmp_path_factory.mktemp("lan"), None)  # 容器服务缺省给的网段：私网
    yield w
    w.close()


@pytest.fixture
def realm():
    r = "g" + uuid.uuid4().hex[:8]
    yield r
    for name in docker("ps", "-aq", "--filter", f"label={REALM}={r}").split():
        docker("rm", "-f", "-v", name)
    for net in docker("network", "ls", "-q", "--filter", f"label={REALM}={r}").split():
        for other in docker("network", "inspect", "-f", "{{range .Containers}}{{.Name}} {{end}}", net).split():
            docker("network", "disconnect", "-f", net, other)  # 别人的容器（演题目容器的）还接在上面时删不掉
        docker("network", "rm", net)


@pytest.fixture
def ws(tmp_path):
    d = tmp_path / "ws"
    d.mkdir()
    os.chmod(d, 0o777)
    return str(d)


def make(tmp_path, realm: str, world: World) -> TaskEnvs:
    ex = DockerExecutor(FakeGraph(), MemBlobs(), "tok-exec")
    return TaskEnvs(ex, realm, tmp_path / "state", gateway_image=GW_IMAGE, wan=world.net, resolvers=[world.ip("dns")])


def spec_of(ws: str, rules: list[str] = (), tier: str = "declared", packages: list[str] = ()):
    scope = [{"resource": "net", "pattern": r, "actions": ["connect"], "risk": "r0"} for r in rules]
    return compile_spec("t", scope, ENV, "r0", False, ws, limits=SMALL, tier=tier, packages=packages, spans=True)


def run(te: TaskEnvs, cmd: str, **kw):
    return te.exec("p1", cmd, next(KEY), **kw)


# ---------------------------------------------------------------- 不要容器的：网关程序里的纯函数


def query(name: str, qtype: int = 1, qid: int = 0x1234) -> bytes:
    labels = b"".join(bytes([len(x)]) + x.encode() for x in name.split("."))
    return struct.pack("!HHHHHH", qid, 0x0100, 1, 0, 0, 0) + labels + b"\0" + struct.pack("!HH", qtype, 1)


def answer(q: bytes, ips: list[str], cname: bool = False) -> bytes:
    body = b"\xc0\x0c\0\5\0\1\0\0\0\x3c\0\5\3cdn\0" if cname else b""  # 别名记录夹在前面
    body += b"".join(b"\xc0\x0c\0\1\0\1\0\0\0\x3c\0\4" + socket.inet_aton(ip) for ip in ips)
    return q[:2] + b"\x81\x80\0\1" + struct.pack("!H", len(ips) + cname) + b"\0\0\0\0" + q[12:] + body


def test_the_resolver_reads_one_question_and_only_the_ipv4_answers():
    q = query("Pkg.Test")
    assert egress.question(q) == ("pkg.test", 1, len(q))  # 名字不分大小写
    assert egress.question(query("a.b", 28))[1] == 28
    assert egress.a_records(answer(q, ["198.18.0.7", "198.18.0.8"], cname=True), len(q)) == ["198.18.0.7", "198.18.0.8"]
    for bad in (
        b"",
        q[:14],
        q[:4] + b"\0\2" + q[6:],
        q[:12] + b"\xc0\x0c" + q[14:],
    ):  # 空的、截断的、两个问题、压缩的名字
        with pytest.raises((ValueError, IndexError, struct.error)):
            egress.question(bad)
    refused = egress.reply(q, len(q), 5)
    assert refused[:2] == q[:2] and refused[3] & 0x0F == 5 and refused[6:12] == b"\0" * 6 and refused[12:] == q[12:]
    assert egress.reply(q, len(q), 0)[3] & 0x0F == 0  # “有这个名字，没有这种记录”


def test_which_addresses_count_as_private():
    assert all(
        egress.private(ip) for ip in ("10.1.2.3", "172.16.0.1", "172.31.255.254", "192.168.65.254", "100.64.0.1")
    )
    assert not any(egress.private(ip) for ip in ("198.18.3.4", "8.8.8.8", "172.32.0.1", "100.128.0.1"))


def test_the_last_seen_time_is_read_off_the_remaining_lifetime(monkeypatch):
    listing = (
        "table inet egress {\n\tset seen4 {\n\t\ttype ipv4_addr . inet_service\n\t\tflags dynamic,timeout\n"
        "\t\ttimeout 3600s\n\t\telements = { 198.18.0.7 . 8080 expires 59m57s728ms,\n"
        "\t\t\t 198.18.0.8 . 443 timeout 1h expires 3540s, 10.0.0.1 . 22 expires 1h }\n\t}\n}\n"
    )
    monkeypatch.setattr(
        egress.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, listing.encode(), b"")
    )
    now = 10_000_000
    monkeypatch.setattr(egress, "now_ms", lambda: now)
    assert egress.last_seen("seen4") == [
        ("198.18.0.7", 8080, now - 2272),  # 满寿命一小时，还剩 59 分 57.728 秒：2.272 秒之前碰过
        ("198.18.0.8", 443, now - 60_000),
        ("10.0.0.1", 22, now),
    ]


def test_the_upstream_resolvers_come_from_what_the_container_service_noted(tmp_path):
    f = tmp_path / "resolv.conf"
    f.write_text("nameserver 127.0.0.11\noptions ndots:0\n\n# ExtServers: [8.8.8.8 host(127.0.0.53) 1.1.1.1]\n")
    assert egress.ext_resolvers(str(f)) == ["8.8.8.8", "1.1.1.1"]  # 宿主回环上的那一个从容器里够不到，不要
    f.write_text("nameserver 127.0.0.11\n")
    assert egress.ext_resolvers(str(f)) == [] and egress.ext_resolvers(str(tmp_path / "none")) == []


@pytest.fixture
def gw(monkeypatch):
    """网关程序放在本进程里跑：规则命令与上游解析换成替身，只看它自己的逻辑。scripts 是它提交过的规则脚本。"""
    scripts: list[str] = []
    upstream: dict[str, list[str] | None] = {}
    asked: list[tuple[str, str]] = []

    def ask(msg: bytes, server: str) -> bytes | None:
        name = egress.question(msg)[0]
        asked.append((name, server))
        ips = upstream.get(name)
        return None if ips is None else answer(msg, ips)

    for table in (
        egress._names,
        egress._local,
        egress._private_ok,
        egress._static,
        egress._ips,
        egress._latest,
        egress._denied_names,
    ):
        table.clear()
    egress._resolvers[:] = ["198.18.0.53"]
    monkeypatch.setattr(egress, "nft", lambda script: scripts.append(script) or True)
    monkeypatch.setattr(egress, "list_set", lambda name: "")  # 不在网关里：没有 nft 可问（桌面上也跑得了）
    monkeypatch.setattr(egress, "ask", ask)
    monkeypatch.setattr(egress, "host_addrs", lambda: {"172.17.0.1"})
    monkeypatch.setattr(egress, "log", lambda **kw: None)
    yield SimpleNamespace(scripts=scripts, upstream=upstream, asked=asked)
    for table in (
        egress._names,
        egress._local,
        egress._private_ok,
        egress._static,
        egress._ips,
        egress._latest,
        egress._denied_names,
    ):
        table.clear()
    egress._resolvers.clear()


PONG = {"ok": True, "version": egress.VERSION}


def rcode(msg: bytes) -> int:
    return msg[3] & 0x0F


def test_only_names_in_the_table_are_answered_and_the_address_opens_before_the_answer(gw):
    assert egress.apply({"op": "set", "names": {"Pkg.Test.": [443, 80]}})["ok"]
    gw.upstream["pkg.test"] = ["198.18.0.7"]
    gw.scripts.clear()
    q = query("pkg.test")
    assert egress.resolve(q) == answer(q, ["198.18.0.7"])
    assert gw.scripts == ["add element inet egress allowed4 { 198.18.0.7 . 80, 198.18.0.7 . 443 }\n"]  # 先放行，再回答
    assert gw.asked == [("pkg.test", "198.18.0.53")]  # 问的是外面的解析器
    assert rcode(egress.resolve(query("other.test"))) == 5 and len(gw.asked) == 1  # 表外的名字：拒绝，根本不去问
    assert rcode(egress.resolve(query("sub.pkg.test"))) == 5  # 放行的是这个名字，不是它下面的一切
    v6 = egress.resolve(query("pkg.test", 28))
    assert rcode(v6) == 0 and v6[6:8] == b"\0\0" and len(gw.asked) == 1  # 问 IPv6 地址：没有
    assert egress.resolve(b"\x00\x01garbage") is None  # 不成形的：不答
    gw.upstream["pkg.test"] = None
    assert rcode(egress.resolve(q)) == 2  # 上游都没答：照实说解析失败
    assert gw.asked[-2:] == [("pkg.test", "198.18.0.53"), ("pkg.test", egress.DOCKER_DNS)]  # 外面的没答再问容器服务的
    assert egress.seen({"since": 0})["denied_names"] == ["other.test", "sub.pkg.test"]


def test_a_name_pointing_into_a_private_network_is_refused_unless_the_table_says_it_may(gw):
    names = {"evil.test": [443], "mirror.test": [443], "target": [8080]}
    egress.apply({"names": names, "private_ok": ["mirror.test"], "local": ["target"]})  # target 是本机题目容器
    gw.upstream.update(
        {"evil.test": ["198.18.0.9", "192.168.1.5"], "mirror.test": ["10.0.0.8"], "target": ["172.20.0.3"]}
    )
    gw.scripts.clear()
    assert rcode(egress.resolve(query("evil.test"))) == 5 and gw.scripts == []  # 有一个地址在私网里：整条不放行
    assert egress.seen({"since": 0})["denied_names"] == ["evil.test（解析到私网地址）"]
    assert rcode(egress.resolve(query("mirror.test"))) == 0  # 包源表里的名字可以指向内网镜像
    assert rcode(egress.resolve(query("target"))) == 0
    assert gw.scripts == [
        "add element inet egress allowed4 { 10.0.0.8 . 443 }\n",
        "add element inet egress local4 { 172.20.0.3 . 8080 }\n",  # 本机容器进的是另一个集合：不受保留端口那一条管
    ]
    assert gw.asked[-1] == ("target", egress.DOCKER_DNS)  # 本机容器的名字只问容器服务自带的解析器


def test_replacing_the_table_keeps_what_is_still_allowed_and_drops_the_rest(gw):
    egress.apply({"names": {"a.test": [443], "b.test": [8080]}})
    gw.upstream.update({"a.test": ["198.18.0.1"], "b.test": ["198.18.0.2"]})
    assert rcode(egress.resolve(query("a.test"))) == 0 == rcode(egress.resolve(query("b.test")))
    assert egress.name_of("198.18.0.2", 8080) == "b.test" and egress.known("198.18.0.2") == "b.test"
    gw.scripts.clear()
    req = {"names": {"a.test": [443]}, "static": [["10.1.2.3", 5432]], "reserved": [8000], "hosts": ["198.18.5.1"]}
    assert egress.apply(req) == {"ok": True, "names": 1, "static": 1, "hosts": ["172.17.0.1", "198.18.5.1"]}
    (script,) = gw.scripts  # 一次提交
    for name in ("hard4", "reserved", "local4", "static4", "allowed4"):
        assert f"flush set inet egress {name}\n" in script
    assert "172.17.0.1, 198.18.5.1 }" in script and "169.254.0.0/16" in script  # 宿主的地址进“写了也不开”
    assert "add element inet egress reserved { 8000 }" in script
    assert "add element inet egress static4 { 10.1.2.3 . 5432 }" in script
    assert "add element inet egress allowed4 { 198.18.0.1 . 443 }" in script and "198.18.0.2" not in script
    assert egress.name_of("198.18.0.2", 8080) == "198.18.0.2" == egress.known("198.18.0.2")  # 撤了：不再认这个名字
    assert rcode(egress.resolve(query("b.test"))) == 5
    gw.upstream["a.test"] = ["198.18.0.9"]  # 名字换了地址
    assert rcode(egress.resolve(query("a.test"))) == 0
    assert egress.known("198.18.0.9") == "a.test" and egress.known("198.18.0.1") == "198.18.0.1"  # 旧的写地址本身
    with pytest.raises(ValueError):
        egress.apply({"static": [["not-an-address", 1]]})


def test_what_was_seen_is_cut_at_the_moment_asked_for(gw, monkeypatch):
    egress.apply({"names": {"a.test": [443, 22]}})
    gw.upstream["a.test"] = ["198.18.0.1"]
    egress.resolve(query("a.test"))
    sets = {
        "seen4": [("198.18.0.1", 443, 5_000), ("198.18.0.1", 22, 900), ("10.1.2.3", 5432, 5_001)],
        "denied4": [("198.18.0.1", 8443, 6_000), ("203.0.113.9", 80, 100)],
        "deniedu4": [("203.0.113.9", 53, 6_000)],
    }
    monkeypatch.setattr(egress, "last_seen", lambda name: sets[name])
    got = egress.seen({"since": 5_000})
    assert got["allowed"] == ["10.1.2.3:5432", "a.test:443"]  # 更早的那一条不算；地址认得出名字的记名字
    assert got["denied"] == ["a.test:8443", "203.0.113.9:53/udp"]  # 放行的名字、没放行的端口；UDP 的另标


def test_a_rule_over_a_span_of_ports_gets_its_own_address_set_and_two_rules(gw):
    """体质变更 006-8：端口段与整台主机。每一种区间一个只装地址的集合，配两条规则；换表时整个重排。"""
    req = {
        "names": {"inst.test": [[8000, 8100], 443], "target": [[1, 65535]]},
        "local": ["target"],
        "static": [["10.1.2.3", 9000, 9005], ["10.1.2.3", 22]],
    }
    assert egress.apply(req)["ok"]
    (script,) = gw.scripts
    assert script.index("flush chain inet egress span\n") < script.index("add set inet egress a_8000_8100 ")
    for name, chain, span in (("a_8000_8100", "span", "8000-8100"), ("l_1_65535", "span_local", "1-65535")):
        match = f"ip daddr @{name} tcp dport {span}"
        # 解析出来的地址带寿命（与「地址 . 端口」的集合一样 6 小时），已建的连接上有包经过就续满
        assert f"add set inet egress {name} {{ type ipv4_addr; flags dynamic,timeout; timeout 21600s; " in script
        assert (
            f"add rule inet egress {chain} ct state established,related {match} update @{name} {{ ip daddr }} accept\n"
            in script
        )
        assert f"add rule inet egress {chain} ct state new {match} jump pass\n" in script
    assert "add set inet egress s_9000_9005 { type ipv4_addr; size 65535; }\n" in script  # 人写明的地址：不设寿命
    assert (
        "add rule inet egress span ct state established,related ip daddr @s_9000_9005 tcp dport 9000-9005 accept\n"
        in script
    )
    assert "add element inet egress s_9000_9005 { 10.1.2.3 }\n" in script  # 写明地址的：当场进集合
    assert "add element inet egress static4 { 10.1.2.3 . 22 }\n" in script  # 单个端口的照旧
    assert "delete set" not in script  # 第一次：没有旧的要删
    gw.upstream.update({"inst.test": ["198.18.0.7"], "target": ["172.20.0.3"]})
    gw.scripts.clear()
    assert rcode(egress.resolve(query("inst.test"))) == 0 == rcode(egress.resolve(query("target")))
    assert gw.scripts == [
        "add element inet egress allowed4 { 198.18.0.7 . 443 }\nadd element inet egress a_8000_8100 { 198.18.0.7 }\n",
        "add element inet egress l_1_65535 { 172.20.0.3 }\n",
    ]
    assert egress.name_of("198.18.0.7", 8050) == "inst.test" and egress.name_of("198.18.0.7", 8101) == "198.18.0.7"
    gw.scripts.clear()
    assert egress.apply({"names": {"inst.test": [[8000, 8200]]}})[
        "ok"
    ]  # 段改了：旧集合删掉，新集合里是已经解析出的地址
    (script,) = gw.scripts
    for old in ("a_8000_8100", "l_1_65535", "s_9000_9005"):
        assert f"delete set inet egress {old}\n" in script
    assert "add element inet egress a_8000_8200 { 198.18.0.7 }\n" in script and "172.20.0.3" not in script
    assert script.index("flush chain inet egress span\n") < script.index("delete set inet egress a_8000_8100\n")
    for bad in ([[9, 3]], [[0, 5]], [[5, 70000]], [[1, 2, 3]], ["80"], [True, [1]], [[1.0, 2]]):
        with pytest.raises(ValueError):
            egress.spans(bad)
    assert egress.spans([443, [80, 80], [8000, 8100], 443]) == [(80, 80), (443, 443), (8000, 8100)]


def test_a_failed_swap_leaves_the_old_span_sets_on_record(gw, monkeypatch):
    assert egress.apply({"names": {"inst.test": [[8000, 8100]]}})["ok"]
    monkeypatch.setattr(egress, "nft", lambda script: False)  # 这一次提交没装上：内核里还是原来那些
    assert egress.apply({"names": {"inst.test": [[1, 65535]]}})["ok"] is False
    assert egress._span_sets == {"a_8000_8100"}  # 下一次换表时删的是真在的那个


def test_ports_next_to_each_other_are_reported_as_one_span():
    pairs = {("a.test", p) for p in (*range(8000, 8101), 22, 443, 444)} | {("10.1.2.3", 5), ("10.1.2.3", 7)}
    assert egress.collapse(pairs) == [
        "10.1.2.3:5",
        "10.1.2.3:7",
        "a.test:22",
        "a.test:443",
        "a.test:444",
        "a.test:8000-8100",
    ]
    assert egress.collapse({("h", 1), ("h", 2), ("h", 3)}, "/udp") == ["h:1-3/udp"] and egress.collapse(set()) == []


def test_the_three_shapes_of_an_address_and_who_may_compile_a_span():
    assert split_target("svc:8080") == ("svc", 8080, 8080)
    assert split_target("svc:8000-8100") == ("svc", 8000, 8100)
    assert split_target("svc:*") == ("svc", 1, 65535) == split_target("svc:1-65535")
    for text in ("svc:8080", "svc:8000-8100", "svc:*"):
        assert target_text(*split_target(text)) == text
    for bad in (
        "svc:9-3",
        "svc:5-5",
        "svc:0-5",
        "svc:5-70000",
        "svc:-5",
        "svc:5-",
        ":*",
        "svc",
        "svc:a-b",
        "svc:1-2-3",
    ):
        with pytest.raises(ScopeError):
            split_target(bad)
    scope = [
        {"resource": "net", "pattern": "inst.test:8000-8100", "actions": ["connect"], "risk": "r0"},
        {"resource": "net", "pattern": "inst.test:*", "actions": ["connect"], "risk": "r0"},
    ]
    with pytest.raises(ScopeError, match="host:port"):  # 缺省：闸门开不了一段，照旧在编译时报错
        compile_spec("t", scope, ENV, "r0", False, "/w")
    spec = compile_spec("t", scope, ENV, "r0", False, "/w", spans=True)  # 给出口网关编的才收
    assert spec.egress_allow == ("inst.test:*", "inst.test:8000-8100")
    with pytest.raises(ScopeError):  # 包源表只认写明端口的
        compile_spec("t", [], ENV, "r0", False, "/w", tier="packages", packages=["pypi.test:1-9"], spans=True)


def test_the_control_port_takes_one_line_and_answers_one_line(gw):
    assert egress.handle(b'{"op": "ping"}\n') == PONG
    assert egress.handle(b'{"op": "set", "names": {"a.test": [443]}}')["names"] == 1
    assert egress.handle(b'{"op": "seen", "since": 0}')["ok"] is True
    for bad in (b'{"op": "open-everything"}', b"not json", b"[1, 2]", b'{"op": "set", "names": {"a.test": ["x"]}}'):
        assert egress.handle(bad)["ok"] is False  # 不认识的、不成形的：说明白，不倒
    d = tempfile.mkdtemp(prefix="pdgw")  # 套接字的路径有长度上限：不用测试的临时目录
    path = os.path.join(d, "ctl.sock")
    threading.Thread(target=egress.serve_ctl, args=(path,), daemon=True).start()
    # 等到它在听：serve_ctl 先绑定、再改权限、再听，文件一出现就看权限会赶在改之前（CI 上撞到过一次 0o755）。
    # 听之前连不上，所以那一刻的权限没有用处；要看的是开始收连接时的权限
    end = time.monotonic() + 3
    while time.monotonic() < end:
        probe = socket.socket(socket.AF_UNIX)
        try:
            probe.connect(path)
            break
        except OSError:
            time.sleep(0.01)
        finally:
            probe.close()
    assert os.stat(path).st_mode & 0o777 == 0o600
    for req, want in ((b'{"op": "ping"}\n', PONG), (b"junk\n", False), (b'{"op": "ping"}\n', PONG)):
        c = socket.socket(socket.AF_UNIX)
        c.settimeout(3)
        c.connect(path)
        c.sendall(req)
        got = json.loads(c.makefile().readline())
        c.close()
        assert got == want if want else got["ok"] is False


def test_the_forwarder_outlives_a_lookup_that_goes_wrong_and_sheds_what_it_cannot_take(monkeypatch):
    held, release = [], threading.Event()

    def resolve(msg: bytes) -> bytes | None:
        if msg == b"boom":
            raise ValueError("这一条办砸了")
        if msg == b"hold":
            held.append(1)
            release.wait(10)
        return msg.upper()

    monkeypatch.setattr(egress, "resolve", resolve)
    monkeypatch.setattr(egress, "LOOKUPS", 2)
    monkeypatch.setattr(egress, "log", lambda **kw: None)
    srv = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    srv.bind(("127.0.0.1", 0))
    threading.Thread(target=egress.serve_dns, args=(srv,), daemon=True).start()
    c = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    c.settimeout(3)
    try:
        c.sendto(b"boom", srv.getsockname())
        c.sendto(b"after", srv.getsockname())
        assert c.recvfrom(64)[0] == b"AFTER"  # 办砸的那一条没有应答，转发器还在
        c.sendto(b"hold", srv.getsockname())
        c.sendto(b"hold", srv.getsockname())
        end = time.monotonic() + 3
        while len(held) < 2 and time.monotonic() < end:
            time.sleep(0.01)
        c.sendto(b"shed", srv.getsockname())  # 两个位子都占着：这一条被丢掉
        c.settimeout(0.3)
        with pytest.raises(TimeoutError):
            c.recvfrom(64)
        release.set()
        c.settimeout(3)
        assert sorted(c.recvfrom(64)[0] for _ in range(2)) == [b"HOLD", b"HOLD"]
        c.sendto(b"again", srv.getsockname())
        assert c.recvfrom(64)[0] == b"AGAIN"  # 位子还回来了
    finally:
        release.set()
        c.close()


def test_the_tier_and_the_package_table_are_compiled_into_the_spec():
    scope = [{"resource": "net", "pattern": "svc:8080", "actions": ["connect"], "risk": "r0"}]
    plain = compile_spec("t", scope, ENV, "r0", False, "/w")
    assert (plain.tier, plain.packages) == ("declared", ())
    with_pkgs = compile_spec(
        "t", scope, ENV, "r0", False, "/w", tier="packages", packages=["pypi.test:443", "deb.test:80"]
    )
    assert (with_pkgs.tier, with_pkgs.packages) == ("packages", ("deb.test:80", "pypi.test:443"))
    assert with_pkgs.egress_rules == plain.egress_rules  # 包源不是授权范围里的规则
    assert compile_spec("t", scope, ENV, "r0", False, "/w", packages=["pypi.test:443"]).packages == ()  # 档位没开
    for bad in ({"tier": "open"}, {"tier": "packages", "packages": ["pypi.test"]}):
        with pytest.raises(ScopeError):
            compile_spec("t", scope, ENV, "r0", False, "/w", **bad)


# ---------------------------------------------------------------- 包源档位


@docker_only
def test_the_package_source_is_reachable_and_a_package_installs_through_it(tmp_path, realm, wan, ws):
    te = make(tmp_path, realm, wan)
    te.ensure("p1", spec_of(ws, tier="packages", packages=["pkg.test:8080"]))
    pip = (
        "pip install --quiet --disable-pip-version-check --no-cache-dir --target /workspace/lib "
        "--index-url http://pkg.test:8080/simple --trusted-host pkg.test tinypkg"
    )
    r = run(te, pip)
    assert r.exit_code == 0, r.output
    assert run(te, "PYTHONPATH=/workspace/lib python -c 'import tinypkg; print(tinypkg.VALUE)'").output == (
        "installed-through-the-gateway\n"
    )
    assert r.provenance["touched"] == ["net:pkg.test:8080"] and r.reason == ""  # 访问摘要里记的是名字
    st = te.status("p1")
    assert (st["tier"], st["targets"]) == ("packages", ["pkg.test:8080"])


@docker_only
def test_nothing_outside_the_table_is_reachable(tmp_path, realm, wan, ws):
    te = make(tmp_path, realm, wan)
    te.ensure("p1", spec_of(ws, tier="packages", packages=["pkg.test:8080"]))
    assert run(te, GET.format(h="pkg.test", p=8080)).output == "hello from outside\n"
    by_name = run(te, GET.format(h="other.test", p=8080))  # 表外的名字：解析就被拒
    assert by_name.exit_code != 0 and (by_name.ended_by, by_name.reason) == ("exit", "egress_denied")
    assert "被出口拦下" in by_name.output and "other.test" in by_name.output and "先申请访问" in by_name.output
    by_addr = run(te, TCP.format(h=wan.ip("other"), p=8080))  # 知道地址直接连：也不通
    assert by_addr.exit_code != 0 and by_addr.reason == "egress_denied" and f"{wan.ip('other')}:8080" in by_addr.output
    port = run(te, TCP.format(h="pkg.test", p=8081))  # 放行的名字、没放行的端口
    assert port.exit_code != 0 and "pkg.test:8081" in port.output and "UDP" not in port.output
    udp = run(te, UDP.format(h=wan.ip("pkg"), p=8080))  # 放行的地址与端口，但走的是 UDP：只放行 TCP
    assert udp.exit_code != 0 and udp.reason == "egress_denied"
    assert "pkg.test:8080/udp" in udp.output and "只放行 TCP" in udp.output
    assert by_name.provenance["touched"] == [] == by_addr.provenance["touched"]
    assert by_name.artifact is not None  # 命令照常留档；那句话只在回显里
    assert "被出口拦下" not in te.ex.blobs.get(by_name.blob).decode()


@docker_only
def test_the_declared_tier_does_not_open_the_package_source(tmp_path, realm, wan, ws):
    te = make(tmp_path, realm, wan)
    te.ensure("p1", spec_of(ws, packages=["pkg.test:8080"]))  # 档位是 declared：包源表给了也不开
    assert run(te, GET.format(h="pkg.test", p=8080)).reason == "egress_denied"
    assert te.status("p1")["targets"] == [] and f"{te.sid_of('p1')}-out" not in names("net")


# ---------------------------------------------------------------- 宿主、私网、保留端口


@docker_only
def test_the_host_itself_is_never_reachable_even_when_a_rule_names_it(tmp_path, realm, wan, ws):
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("0.0.0.0", 0))  # 宿主上一个监听全部接口的服务
    srv.listen(8)
    port = srv.getsockname()[1]
    try:
        te = make(tmp_path, realm, wan)
        te.ensure("p1", spec_of(ws, rules=["pkg.test:8080", f"{wan.gateway}:{port}"]))  # 规则里写了宿主的地址
        assert run(te, GET.format(h="pkg.test", p=8080)).exit_code == 0  # 出得去
        r = run(te, TCP.format(h=wan.gateway, p=port))
        assert r.exit_code != 0 and r.reason == "egress_denied"
        srv.settimeout(0.5)
        with pytest.raises(TimeoutError):
            srv.accept()  # 宿主那一头一个连接也没收到
        te.ensure("p1", spec_of(ws, rules=[f"{wan.gateway}:*"]))  # 体质变更 006-8：把整台宿主写进规则也一样
        r = run(te, TCP.format(h=wan.gateway, p=port))
        assert r.exit_code != 0 and r.reason == "egress_denied"
        with pytest.raises(TimeoutError):
            srv.accept()
        meta = run(te, TCP.format(h="169.254.169.254", p=80))  # 链路本地（云上的元数据服务在这一段）
        assert meta.exit_code != 0 and meta.reason == "egress_denied"
        # 宿主在接着的每一张网络上都可能有一个地址，不只是缺省路由上的那一个：有的都在“一律不放行”里。
        # 环境自己的那张网络隔离了网关，容器服务认这个选项时宿主在上面没有地址（报的不是一个地址）
        sid = te.sid_of("p1")
        inner = docker("network", "inspect", "-f", "{{(index .IPAM.Config 0).Gateway}}", f"{sid}-net", check=True)
        hard = docker("exec", f"{sid}-gw", "nft", "list", "set", "inet", "egress", "hard4", check=True)
        assert wan.gateway in hard and (inner in hard or inner.count(".") != 3)
        assert te._host_side(f"{sid}-gw") == sorted(x for x in (wan.gateway, inner) if x.count(".") == 3)
    finally:
        srv.close()


@docker_only
def test_private_addresses_open_only_when_the_rule_writes_the_address_and_never_on_reserved_ports(
    tmp_path, realm, lan, ws
):
    te = make(tmp_path, realm, lan)
    te.reserved = (8080,)
    addr = lan.ip("other")
    te.ensure("p1", spec_of(ws, rules=["other.test:8080", f"{addr}:8080"]))
    named = run(te, GET.format(h="other.test", p=8080))  # 别人的名字指到了私网里：不放行
    assert named.exit_code != 0 and named.reason == "egress_denied" and "解析到私网地址" in named.output
    assert run(te, TCP.format(h=addr, p=8080)).reason == "egress_denied"  # 写明了地址，但这是保留端口
    te.reserved = ()
    te.ensure("p1", spec_of(ws, rules=["other.test:8080", f"{addr}:8080"]))
    assert run(te, GET.format(h=addr, p=8080)).output == "hello from outside\n"  # 写明地址的私网服务：开
    assert run(te, GET.format(h="other.test", p=8080)).exit_code != 0  # 名字仍然不行
    te.ensure("p1", spec_of(ws, tier="packages", packages=["pkg.test:8080"]))
    assert run(te, GET.format(h="pkg.test", p=8080)).exit_code == 0  # 包源表里的名字可以指向内网镜像


# ---------------------------------------------------------------- 端口段与整台主机（体质变更 006-8）


@docker_only
def test_a_port_span_and_a_whole_host_open_what_they_say_and_nothing_else(tmp_path, realm, wan, ws):
    te = make(tmp_path, realm, wan)
    te.ensure("p1", spec_of(ws, rules=["other.test:8080-8090"]))
    assert run(te, GET.format(h="other.test", p=8080)).output == "hello from outside\n"
    inside = run(te, TCP.format(h="other.test", p=8085))  # 段内、对面没在听：是对面拒的，不是出口拦的
    assert inside.exit_code != 0 and inside.reason == "" and inside.provenance["touched"] == ["net:other.test:8085"]
    outside = run(te, TCP.format(h="other.test", p=8091))  # 段外：出口拦
    assert outside.reason == "egress_denied" and "other.test:8091" in outside.output
    assert run(te, TCP.format(h="pkg.test", p=8080)).reason == "egress_denied"  # 别的主机不沾光
    assert te.status("p1")["targets"] == ["other.test:8080-8090"]
    sweep = (
        "for p in $(seq 8080 8090); do "
        + TCP.format(h="other.test", p="$p").replace('"', "'", 0)
        + " 2>/dev/null; done; true"
    )
    assert run(te, sweep).provenance["touched"] == ["net:other.test:8080-8090"]  # 连着碰的并成一段
    te.ensure("p1", spec_of(ws, rules=["other.test:*"]))  # 人把它改成了整台主机
    whole = run(te, TCP.format(h="other.test", p=8091))
    assert whole.exit_code != 0 and whole.reason == "" and whole.provenance["touched"] == ["net:other.test:8091"]
    assert run(te, GET.format(h="other.test", p=8080)).exit_code == 0 and te.status("p1")["targets"] == ["other.test:*"]
    hold = (
        "import socket, time\n"
        "s = socket.create_connection(('other.test', 8080), timeout=5)\n"
        "print('open', flush=True)\n"
        "time.sleep(4)\n"
        "s.sendall(b'GET /hello.txt HTTP/1.0\\r\\n\\r\\n')\n"
        "print(s.recv(100)[:8], flush=True)\n"
    )
    (tmp_path / "ws" / "hold.py").write_text(hold)
    held = run(te, "python hold.py", background=True).job
    time.sleep(1.5)
    te.ensure("p1", spec_of(ws))  # 撤了：新的连不上，建着的也断
    assert run(te, GET.format(h="other.test", p=8080)).reason == "egress_denied"
    late = te.job_wait("p1", held, wait_s=30)
    assert late["output"].startswith("open\n") and "HTTP" not in late["output"] and late["exit_code"] != 0


@docker_only
def test_the_reserved_ports_stay_shut_inside_a_span_and_inside_a_whole_host(tmp_path, realm, lan, ws):
    te = make(tmp_path, realm, lan)
    te.reserved = (8080,)  # 演焚决自己的服务口
    addr = lan.ip("other")
    for rule in (f"{addr}:8000-8100", f"{addr}:*"):  # 人写的端口段、整台主机：两样都盖住了 8080
        te.ensure("p1", spec_of(ws, rules=[rule]))
        shut = run(te, TCP.format(h=addr, p=8080))
        assert shut.exit_code != 0 and shut.reason == "egress_denied" and f"{addr}:8080" in shut.output, rule
        near = run(te, TCP.format(h=addr, p=8081))  # 同一段里别的口：放行（对面没在听，是对面拒的）
        assert near.exit_code != 0 and near.reason == "" and near.provenance["touched"] == [f"net:{addr}:8081"], rule
    te.reserved = ()
    te.ensure("p1", spec_of(ws, rules=[f"{addr}:*"]))
    assert run(te, GET.format(h=addr, p=8080)).output == "hello from outside\n"  # 对照：不是保留端口时，这个口本来通


@docker_only
def test_a_local_target_can_be_opened_over_a_span_too(tmp_path, realm, wan, ws):
    te = make(tmp_path, realm, wan)
    target = wan.name("other")  # 本机题目容器：规则里写的是容器名
    te.ensure("p1", spec_of(ws, rules=[f"{target}:8000-8100"]))
    assert run(te, GET.format(h=target, p=8080)).output == "hello from outside\n"
    assert run(te, TCP.format(h=target, p=8101)).reason == "egress_denied"
    assert run(te, TCP.format(h=target, p=8099)).reason == ""  # 段内没在听的口：对面拒的
    sid = te.sid_of("p1")
    te.destroy("p1")  # 销毁时把题目容器从环境的网络上摘下来，不动它本身
    assert f"{sid}-net" not in names("net") and target in names()


@docker_only
def test_after_a_name_moves_its_old_address_shuts_once_its_time_is_up(tmp_path, realm, wan, ws):
    """10.7：端口段里名字解析出的地址与写明端口的一样带寿命，有流量就续。名字换了地址之后，旧地址没人再用，
    到期就不通了（不是留到规则被撤、网关重起）。寿命缺省 6 小时，这里给 6 秒。"""
    keep = 6
    d = tmp_path / "dns"
    d.mkdir()
    os.chmod(d, 0o755)
    table = d / "table.json"
    old, new = wan.ip("pkg"), wan.ip("other")
    table.write_text(json.dumps({"flip.test": [old]}))
    os.chmod(table, 0o644)
    dns = wan.name("dns-" + uuid.uuid4().hex[:4])
    docker(
        "run",
        "-d",
        "--name",
        dns,
        "--network",
        wan.net,
        *bind_args(d, "/tbl", readonly=True),
        IMAGE,
        "python",
        "-c",
        DNS,
        "/tbl/table.json",
        check=True,
    )
    try:
        ex = DockerExecutor(FakeGraph(), MemBlobs(), "tok-exec")
        te = TaskEnvs(
            ex,
            realm,
            tmp_path / "state",
            gateway_image=GW_IMAGE,
            wan=wan.net,
            resolvers=[ip_of(dns, wan.net)],
            keep_s=keep,
        )
        te.ensure("p1", spec_of(ws, rules=["flip.test:8000-9000"]))
        assert run(te, GET.format(h="flip.test", p=8080)).output == "hello from outside\n"
        # 有流量就续：在三倍的寿命里每秒照地址连一次，一直通（不续的话，解析之后 6 秒就到期了）
        loop = f"for i in $(seq 1 {3 * keep}); do {TCP.format(h=old, p=8080)} >/dev/null || exit 7; sleep 1; done"
        kept = run(te, loop)
        assert (kept.exit_code, kept.reason) == (0, ""), kept.output
        table.write_text(json.dumps({"flip.test": [new]}))  # 名字换了地址
        assert run(te, GET.format(h="flip.test", p=8080)).exit_code == 0
        assert run(te, TCP.format(h=new, p=8080)).exit_code == 0
        assert run(te, TCP.format(h=old, p=8080)).exit_code == 0  # 还在寿命里：不是名字一换旧地址就断
        time.sleep(keep + 3)  # 旧地址没人用了
        assert run(te, GET.format(h="flip.test", p=8080)).exit_code == 0  # 名字照样通（解析出的是新地址）
        gone = run(te, TCP.format(h=old, p=8080))
        assert gone.exit_code != 0 and gone.reason == "egress_denied" and f"{old}:8080" in gone.output, gone.output
        assert "flip.test:8080" not in gone.output  # 报的是旧地址，不是名字（名字是通的）
        near = run(te, TCP.format(h=new, p=8085))  # 新地址在段里别的口上照样放行（对面没在听，是对面拒的）
        assert near.exit_code != 0 and near.reason == "", near.output
    finally:
        docker("rm", "-f", dns)


# 往一个地址的每一个端口各发一次连接（每批几百个，不等握手做完就下一批），不管连没连上
SWEEP = """
import select, socket, sys
host, n = socket.gethostbyname(sys.argv[1]), 0
for lo in range(1, 65536, 400):
    socks = []
    for p in range(lo, min(lo + 400, 65536)):
        s = socket.socket(); s.setblocking(False); s.connect_ex((host, p)); socks.append(s)
    pending = list(socks)
    while pending:
        _, w, _ = select.select([], pending, [], 5)
        if not w:
            break
        pending = [s for s in pending if s not in w]
    for s in socks:
        n += s.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR) in (0, 111)
        s.close()
print(n)
"""


@docker_only
def test_a_full_accounting_set_does_not_stop_an_allowed_connection(tmp_path, realm, wan, ws):
    """10.7：记账与放行是两条规则。把一台放行了整机的主机从头扫到尾，记账的集合（六万五千多项）就满了；
    这之后新的放行连接记不上账，但照样连得通。两样写在同一条规则里的话，这里的最后一步被拒（核对过）。"""
    te = make(tmp_path, realm, wan)
    te.ensure("p1", spec_of(ws, rules=["other.test:*", "pkg.test:8080"]))
    (tmp_path / "ws" / "sweep.py").write_text(SWEEP)
    swept = run(te, "python sweep.py other.test", wait_s=600)
    assert swept.exit_code == 0 and swept.output.strip() == "65535", swept.output  # 每个口都有回音：放行了
    assert swept.provenance["touched"] == ["net:other.test:1-65535"]  # 记账的集合装满了
    after = run(te, GET.format(h="pkg.test", p=8080))
    assert (after.exit_code, after.reason, after.output) == (0, "", "hello from outside\n")
    assert after.provenance["touched"] == []  # 记不上：只是不进访问摘要（一小时后集合腾出来）


# ---------------------------------------------------------------- 解析不外泄、规则改不动


@docker_only
def test_names_cannot_be_resolved_around_the_gateway_and_the_rules_cannot_be_touched(tmp_path, realm, wan, ws):
    te = make(tmp_path, realm, wan)
    te.ensure("p1", spec_of(ws, tier="packages", packages=["pkg.test:8080"]))
    probe = (
        "import socket, struct\n"
        "q = struct.pack('!HHHHHH', 7, 0x0100, 1, 0, 0, 0) + b'\\x05other\\x04test\\x00' + struct.pack('!HH', 1, 1)\n"
        "for server in ('127.0.0.11', '%s'):\n"
        "    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.settimeout(2)\n"
        "    try:\n"
        "        s.sendto(q, (server, 53)); s.recvfrom(512); print('LEAK', server)\n"
        "    except OSError as e:\n"
        "        print('no', type(e).__name__)\n"
        "s = socket.socket()\n"
        "try:\n"
        "    s.setsockopt(socket.SOL_SOCKET, 36, %d); print('MARKED')\n"
        "except OSError as e:\n"
        "    print('no', type(e).__name__)\n"
        "try:\n"
        "    print(socket.gethostbyname('other.test'))\n"
        "except OSError as e:\n"
        "    print('no', type(e).__name__)\n"
    ) % (wan.ip("dns"), egress.MARK)
    (tmp_path / "ws" / "probe.py").write_text(probe)
    out = run(te, "python probe.py").output
    assert "LEAK" not in out and "MARKED" not in out and out.count("no ") == 4, out
    # 同一个网络命名空间、与执行容器一样的能力集（一项也没有），带着 nft 命令：规则清不掉、路由改不了
    gw = f"{te.sid_of('p1')}-gw"
    caps = ["--cap-drop", "ALL", "--security-opt", "no-new-privileges"]
    poke = (
        "nft flush ruleset; echo rc=$?; nft list ruleset | grep -c egress; ip route add 1.2.3.0/24 dev eth0; echo rc=$?"
    )
    tried = subprocess.run(
        ["docker", "run", "--rm", "--network", f"container:{gw}", *caps, GW_IMAGE, "sh", "-c", poke],
        capture_output=True,
    )
    said = (tried.stdout + tried.stderr).decode()
    assert said.count("rc=0") == 0 and "Operation not permitted" in said, said
    assert run(te, TCP.format(h=wan.ip("other"), p=8080)).exit_code != 0  # 规则还在


# ---------------------------------------------------------------- 范围变了：热加、热撤


@docker_only
def test_a_grant_opens_and_a_revocation_closes_without_restarting_anything(tmp_path, realm, wan, ws):
    te = make(tmp_path, realm, wan)
    sid = te.ensure("p1", spec_of(ws))["sid"]
    born = docker("inspect", "-f", "{{.Id}} {{.State.StartedAt}}", sid, f"{sid}-gw")
    job = run(te, "while true; do sleep 1; done", background=True).job
    assert run(te, GET.format(h="other.test", p=8080)).reason == "egress_denied"
    assert te.ensure("p1", spec_of(ws, rules=["other.test:8080"]))["how"] == "running"  # 人批了
    hold = (
        "import socket, time\n"
        "s = socket.create_connection(('other.test', 8080), timeout=5)\n"
        "print('open', flush=True)\n"
        "time.sleep(4)\n"
        "s.sendall(b'GET /hello.txt HTTP/1.0\\r\\n\\r\\n')\n"
        "print(s.recv(100)[:8], flush=True)\n"
    )
    (tmp_path / "ws" / "hold.py").write_text(hold)
    held = run(te, "python hold.py", background=True).job  # 一条建着的连接
    assert run(te, GET.format(h="other.test", p=8080)).output == "hello from outside\n"
    assert te.status("p1")["targets"] == ["other.test:8080"]
    te.ensure("p1", spec_of(ws))  # 人撤了
    assert run(te, GET.format(h="other.test", p=8080)).reason == "egress_denied"
    late = te.job_wait("p1", held, wait_s=30)
    assert (
        late["output"].startswith("open\n") and "HTTP" not in late["output"] and late["exit_code"] != 0
    )  # 建着的也断了
    assert docker("inspect", "-f", "{{.Id}} {{.State.StartedAt}}", sid, f"{sid}-gw") == born  # 两个容器都没有重启
    assert te.job_tail("p1", job)["state"] == "running"
    te.job_stop("p1", job)


# ---------------------------------------------------------------- 网关没了、休眠与唤醒


@docker_only
def test_without_the_gateway_the_environment_has_no_network_and_the_next_use_brings_both_back(tmp_path, realm, wan, ws):
    te = make(tmp_path, realm, wan)
    sid = te.ensure("p1", spec_of(ws, rules=["other.test:8080"]))["sid"]
    assert run(te, "echo kept > /opt/kept && " + GET.format(h="other.test", p=8080)).exit_code == 0
    job = run(te, "sleep 300", background=True).job
    docker("kill", f"{sid}-gw")
    cut = subprocess.run(
        ["docker", "exec", sid, "sh", "-c", TCP.format(h=wan.ip("other"), p=8080)], capture_output=True
    )
    assert cut.returncode != 0  # 网关没了：不是不设防，是连不上
    r = run(te, "cat /opt/kept && " + GET.format(h="other.test", p=8080))  # 下一次用到：先起网关，再起执行容器
    assert r.exit_code == 0 and r.output == "kept\nhello from outside\n"  # 还是原来那个容器，装过的都在
    (note,) = r.notices
    assert (note["kind"], note["job"], note["reason"]) == ("job_done", job, "env_lost")  # 那时在跑的任务如实交代
    assert te.status("p1")["rebuilds"] == 0


@docker_only
def test_a_gateway_left_by_another_version_of_the_program_is_rebuilt_not_spoken_to(
    tmp_path, realm, wan, ws, monkeypatch
):
    """网关的程序随容器的启动命令定死。执行层换了版本之后，在跑的与休眠着的旧网关都认不得新的放行表：重建。"""
    from paoding_executor import taskenv

    te = make(tmp_path, realm, wan)
    spec = spec_of(ws, rules=["other.test:8080"])
    sid = te.ensure("p1", spec)["sid"]
    assert run(te, "echo kept > /workspace/kept && echo gone > /opt/gone").exit_code == 0
    first = docker("inspect", "-f", "{{.Id}}", f"{sid}-gw")
    with monkeypatch.context() as m:  # 演“执行层升了版本”：在跑的那个网关答的版本号对不上了
        m.setattr(taskenv, "GATEWAY_VERSION", egress.VERSION + 1)
        assert te.ensure("p1", spec)["how"] == "rebuilt"
    assert docker("inspect", "-f", "{{.Id}}", f"{sid}-gw") != first and te.status("p1")["rebuilds"] == 1
    r = run(te, "cat /workspace/kept; ls /opt/gone; " + GET.format(h="other.test", p=8080))
    assert r.output.startswith("kept\n") and r.output.endswith("hello from outside\n")  # 工作区在，出站照表
    assert "No such file" in r.output  # 装进系统的没了：是重建，照实
    te.hibernate("p1")
    with monkeypatch.context() as m:  # 休眠着的也一样：起回来一问，版本不对，重建
        m.setattr(taskenv, "GATEWAY_VERSION", egress.VERSION + 1)
        assert te.ensure("p1", spec)["how"] == "rebuilt"
    assert te.ensure("p1", spec)["how"] == "running" and te.status("p1")["rebuilds"] == 2


@docker_only
def test_hibernation_gives_the_networks_back_and_waking_starts_the_gateway_first(tmp_path, realm, wan, ws):
    te = make(tmp_path, realm, wan)
    sid = te.ensure("p1", spec_of(ws, rules=["other.test:8080"]))["sid"]
    assert run(te, "echo kept > /opt/kept").exit_code == 0 and f"{sid}-net" in names("net")
    te.hibernate("p1")
    states = docker("inspect", "-f", "{{.State.Status}}", sid, f"{sid}-gw").split()
    assert states == ["exited", "exited"] and f"{sid}-net" not in names("net")  # 两个都停着，网络让出来了
    assert wan.net in names("net") and wan.name("other") in names()  # 别人的网络与容器不动
    assert te.ensure("p1", spec_of(ws, rules=["other.test:8080"]))["how"] == "woke"
    started = docker("inspect", "-f", "{{.State.StartedAt}}", f"{sid}-gw", sid).split()
    assert started[0] < started[1]  # 先起网关，再起执行容器
    assert run(te, "cat /opt/kept && " + GET.format(h="other.test", p=8080)).output == "kept\nhello from outside\n"
    te.destroy("p1")
    assert not docker("ps", "-aq", "--filter", f"name={sid}") and f"{sid}-net" not in names("net")
    assert wan.net in names("net")


@docker_only
def test_what_a_command_touched_is_what_the_gateway_saw_not_what_the_command_says(tmp_path, realm, wan, ws):
    te = make(tmp_path, realm, wan)
    te.ensure("p1", spec_of(ws, rules=["other.test:8080"], tier="packages", packages=["pkg.test:8080"]))
    quiet = run(te, "echo 'I connected to pkg.test:8080'")  # 嘴上说的不算
    assert quiet.provenance["touched"] == []
    both = run(te, GET.format(h="other.test", p=8080) + " >/dev/null && " + GET.format(h="pkg.test", p=8080))
    assert both.provenance["touched"] == ["net:other.test:8080", "net:pkg.test:8080"]
    assert run(te, "true").provenance["touched"] == []  # 紧接着的一条：上一条碰过的不算到它头上
    ok_despite = run(te, f"{TCP.format(h=wan.ip('dns'), p=53)} || true")  # 被拦了但命令自己没当回事：不算环境的事
    assert (ok_despite.exit_code, ok_despite.reason) == (0, "") and "被出口拦下" not in ok_despite.output


@docker_only
def test_concurrent_environments_do_not_share_what_is_allowed(tmp_path, realm, wan, ws):
    te = make(tmp_path, realm, wan)
    te.ensure("p1", spec_of(ws, rules=["other.test:8080"]))
    te.ensure("p2", spec_of(ws))
    seen: dict[str, object] = {}

    def go(pid: str) -> None:
        seen[pid] = te.exec(pid, GET.format(h="other.test", p=8080), next(KEY))

    threads = [threading.Thread(target=go, args=(p,)) for p in ("p1", "p2")]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert seen["p1"].exit_code == 0 and seen["p2"].reason == "egress_denied"  # 一道题批的，另一道题用不上
