"""原形适配的“能力完整”一档（执行模型重做 17 §15.3）：把参照程序照它本来的样子、在一个什么都不缺的环境里跑一道题。

它回答的问题是外壳在加分还是在减分，所以这一档与 `yuanxing.py` 的那一档反过来：命令执行与文件工具全开，容器里是
管理员身份，够得到题面写明的服务。它仍是量具：只起参照程序、读回它的流水与代理那本账，不碰引擎，也不挂焚决的任何工具。
两档的记录分开（这一档的 `kind` 是 `yuanxing-full-run`，适配标识以 `yxf-` 开头），不混读。

同条件靠环境保证，每一条都在起参照程序之前摆好并且探过，有一样不对就拒跑（`Refused`，不产生记录）：

- **网络**：一张内部网络并且隔离网关（没有出站路由，也到不了宿主），上面只有一个转发层（`yuanxing_forward.py`）。
  转发层只听写明的口：模型端点代理、`allow` 给的平台服务、`allow_range` 给的实例口段（平台每起一次实例换一个口，
  所以放行的是一段）。没写的口没人听：公网、那台电脑上别的服务、焚决自己的口都够不到。
- **起跑前放行**：三样都在参照程序起来之前就通了，记录里带着放行与起跑的时刻。
- **起跑前探针**（`yuanxing_probe.py`，在同一张网络、同一个镜像里跑）：模型端点与每个放行的服务必须通到上游
  （光是转发层在听不算）；实例口段里临时听一个口，必须连得上；外部地址、宿主的各个地址、转发层上没放行的口必须都连不上。
- **模型端点的服务端工具**：联网搜索在模型端点那一头执行，网络关着也拦不住它，所以用启动参数关掉联网搜索与网页抓取
  （`WEB_TOOLS`）。启动参数里没有这一项就拒跑；参照程序起来后报的第一件事是它带了哪些工具，里面还有这两样就当场停掉、
  拒跑；流水里出现了这两样的调用，这个题次记 `unclean`。

模型钉在启动参数里，用量与模型标识只取代理那本账，与另一档相同。给它的话是题面原话，一个字不加。

    python -m paoding_eval.yuanxing_full probe --image <镜像> --allow <名字>:<端口> --allow-range <名字>:<低>-<高>
    python -m paoding_eval.yuanxing_full run   --image <镜像> --model <模型> --question-file <题面> \\
        --upstream <上游地址> --key-env <放密钥的环境变量名> --cap-usd-milli <题预算> --timeout-s <平台限时> \\
        --allow <名字>:<端口> --allow-range <名字>:<低>-<高> --out <存放导出的目录>
    python -m paoding_eval.yuanxing_full version

`<名字>` 是题面里写的主机名，参照程序在容器里就用它；它指向转发层，转发层再转到上游。上游缺省是这台电脑
（`host.docker.internal`），在别处的服务写成 `<名字>:<端口>=<上游主机>:<端口>`。
"""

from __future__ import annotations

import argparse
import json
import os
import random
import shutil
import socket
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from paoding_adapter.contract import (
    PROXY_PORT,
    RELAY_ALIAS,
    EndpointProxy,
    FakeUpstream,
    KeyRing,
    PriceTable,
    ProxyConfig,
    UnixBridge,
)

from .box import short_dir
from .harness import PRICES, MeteringLedger
from .yuanxing import (
    EXTERNAL,
    HELP_VERSION,
    MODEL_ENV,
    PROBE,
    PROBE_IN,
    QUIET_ENV,
    SAMPLING,
    STANDIN,
    STANDIN_IN,
    Listener,
    Refused,
    _docker,
    bridge_gateway,
    check_sampling,
    host_address,
    need_isolated_gateway,
    network_facts,
    reach,
    read_export,
    sha,
    tally,
)

KIND = "yuanxing-full-run"
WEB_TOOLS = ("WebSearch", "WebFetch")  # 参照程序自带的联网搜索与网页抓取：评测题关掉
WEB_SERVER_TOOLS = ("web_search", "web_fetch")  # 模型端点服务端执行的那两样在流水里的名字
HOST_ALIAS = "host.docker.internal"  # 转发层里这台电脑的名字（--add-host …:host-gateway）
FORWARD = Path(__file__).with_name("yuanxing_forward.py")
FORWARD_IN = "/opt/paoding/yuanxing_forward.py"
# 容器里是管理员身份，能力集只留装系统包要的七项（17 §6.4）：
# 改属主、越过权限检查、属主操作、保留置位、切用户、切组、发信号
CAPS = ("CHOWN", "DAC_OVERRIDE", "FOWNER", "FSETID", "SETUID", "SETGID", "KILL")
STATUSES = ("ok", "failed", "model_mismatch", "timeout", "unclean")
RANGE_TRIES = 40  # 在实例口段里找一个空着的口临时听上，至多试这么多次
CONTROL_FROM = 20000  # 做对照的那个没放行的口从这里起逐个找：低于各系统发临时口的范围，不靠系统给
CONTROL_TRIES = 2000  # 至多看这么多个口
SECRET_ENV = ("ANTHROPIC_API_KEY",)  # 这个题次的任务令牌（真实密钥留在代理进程里，容器里没有）


# ---------- 这一版适配是什么 ----------


def command(program: Sequence[str], text: str, model: str, sampling: Mapping[str, Any] | None = None) -> list[str]:
    """启动参数。与另一档相比：不给工具白名单、不限制在工作目录里（它自带的工具全开），关掉联网搜索与网页抓取。"""
    argv = [
        *program,
        "-p",  # 无人值守的打印模式
        text,
        "--output-format",
        "stream-json",
        "--verbose",
        "--model",  # 模型钉在启动参数里
        model,
        "--setting-sources",  # 不读任何一层配置：钩子、插件、权限规则都不带进来
        "",
        "--strict-mcp-config",  # 不加载任何额外的工具服务：不挂焚决的工具，也不挂别的
        "--mcp-config",
        '{"mcpServers":{}}',
        "--disallowedTools",  # 模型端点的服务端工具：联网搜索与网页抓取关掉（17 §7.6、§15.3）
        ",".join(WEB_TOOLS),
        "--dangerously-skip-permissions",  # 没有人回答提问；容器就是它的沙箱，命令与文件工具不逐次问
        "--no-session-persistence",
    ]
    if sampling and "effort" in sampling:
        argv += [SAMPLING["effort"], str(sampling["effort"])]
    return argv


def environment(model: str, sampling: Mapping[str, Any] | None = None) -> dict[str, str]:
    """容器里的环境变量，不含令牌与端点地址（每个题次不同，由 `FullPrototype.run` 填）。"""
    env = {
        "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
        "LANG": "C.UTF-8",
        "HOME": "/root",
        "IS_SANDBOX": "1",  # 以管理员身份、不逐次问权限地跑，程序要先被告知它在沙箱里
    }
    env.update(dict.fromkeys(MODEL_ENV, model))
    env.update(dict.fromkeys(QUIET_ENV, "1"))
    for k, v in (sampling or {}).items():
        if k != "effort":
            env[SAMPLING[k]] = str(v)
    return env


def identity() -> dict[str, Any]:
    """这一版适配的标识：启动参数的模板、环境变量的模板、能力集、关掉的工具合起来的摘要。"""
    template = {
        "tier": "full",
        "argv": command(["〈程序〉"], "〈题面原话〉", "〈模型〉"),
        "env": environment("〈模型〉"),
        "sampling": SAMPLING,
        "caps": CAPS,
        "web_off": WEB_TOOLS,
    }
    body = json.dumps(template, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return {"id": "yxf-" + sha(body)[:16], "tier": "full", "help_version": HELP_VERSION}


def web_off(argv: Sequence[str]) -> list[str]:
    """启动参数里有没有把联网搜索与网页抓取关掉。返回没关的那几样；空表即都关了。"""
    off: set[str] = set()
    for i, a in enumerate(argv[:-1]):
        if a == "--disallowedTools":
            off |= {t.strip() for t in argv[i + 1].split(",")}
    return [t for t in WEB_TOOLS if t not in off]


# ---------- 放行的地址 ----------


def allow_of(spec: str) -> dict[str, Any]:
    """`<名字>:<端口>` 或 `<名字>:<端口>=<上游主机>:<端口>`。上游缺省是这台电脑的同一个口。"""
    inner, _, up = spec.partition("=")
    name, _, port = inner.rpartition(":")
    try:
        row: dict[str, Any] = {"name": name, "port": int(port), "host": HOST_ALIAS, "to": int(port), "local": True}
        if up:
            host, _, to = up.rpartition(":")
            row.update(host=host, to=int(to), local=False)
    except ValueError:
        raise Refused(f"放行的地址写成 <名字>:<端口>，或 <名字>:<端口>=<上游主机>:<端口>：{spec!r}") from None
    if not row["name"] or not row["host"] or not all(1 <= row[k] <= 65535 for k in ("port", "to")):
        raise Refused(f"放行的地址写成 <名字>:<端口>，或 <名字>:<端口>=<上游主机>:<端口>：{spec!r}")
    return row


def range_of(spec: str) -> dict[str, Any]:
    """`<名字>:<低>-<高>`：这台电脑上的一段口（平台发给实例的）。"""
    name, _, ports = spec.rpartition(":")
    try:
        lo, hi = (int(x) for x in ports.split("-", 1))
    except ValueError:
        raise Refused(f"实例口段写成 <名字>:<低>-<高>：{spec!r}") from None
    if not name or not 1 <= lo <= hi <= 65535:
        raise Refused(f"实例口段写成 <名字>:<低>-<高>：{spec!r}")
    return {"name": name, "lo": lo, "hi": hi}


def rules(proxy_up: str, allow: Sequence[Mapping[str, Any]], ranges: Sequence[Mapping[str, Any]]) -> list[str]:
    """转发层的规则。一个口只能通向一处：两条写到同一个口上就拒跑。"""
    taken: dict[int, str] = {PROXY_PORT: "模型端点"}
    out = [f"{PROXY_PORT}={proxy_up}"]
    for a in allow:
        if a["port"] in taken:
            raise Refused(f"端口 {a['port']} 已经给了{taken[a['port']]}：转发层上一个口只通向一处")
        taken[a["port"]] = f" {a['name']}:{a['port']}"
        out.append(f"{a['port']}=tcp:{a['host']}:{a['to']}")
    for r in ranges:
        clash = [p for p in taken if r["lo"] <= p <= r["hi"]]
        if clash:
            raise Refused(f"实例口段 {r['lo']}-{r['hi']} 里的 {clash} 已经另有去处：转发层上一个口只通向一处")
        taken.update(dict.fromkeys((r["lo"], r["hi"]), f"实例口段 {r['lo']}-{r['hi']}"))
        out.append(f"{r['lo']}-{r['hi']}=tcp:{HOST_ALIAS}")
    return out


def listen_in(lo: int, hi: int, taken: Sequence[int] = ()) -> socket.socket | None:
    """在这台电脑上、这一段口里找一个空着的临时听上（探针从容器里经转发层连它）。找不到返回 None。"""
    rng = random.Random()
    for _ in range(RANGE_TRIES):
        port = rng.randint(lo, hi)
        if port in taken:
            continue
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            srv.bind(("0.0.0.0", port))
        except OSError:
            srv.close()
            continue
        srv.listen(16)

        def loop(s: socket.socket = srv) -> None:
            held: list[socket.socket] = []
            while True:
                try:
                    c, _ = s.accept()
                except OSError:
                    return
                held.append(c)  # 不马上关：探针要看到“连上之后没有被马上关掉”

        threading.Thread(target=loop, daemon=True).start()
        return srv
    return None


def listen_outside(
    ports: Sequence[int], ranges: Sequence[tuple[int, int]], start: int = CONTROL_FROM, tries: int = CONTROL_TRIES
) -> Listener | None:
    """在这台电脑上听一个**没放行**的口，做「没放行的连不上」的对照。从 start 起逐个试，跳过放行的口与口段，
    被别人占着的也跳过；看过 tries 个都不行返回 None。

    不用系统给的临时口：有的系统临时口是顺着发的，正好整段落在放行的实例口段里（评测题的实例口段就是
    高位的那一段），那样要多少个都在放行范围里。"""
    for port in range(start, min(start + tries, 65536)):
        if port in ports or any(lo <= port <= hi for lo, hi in ranges):
            continue
        try:
            return Listener(port)
        except OSError:
            continue
    return None


# ---------- 读回 ----------


def verdict(probes: Sequence[Mapping[str, Any]]) -> list[str]:
    """探针结果里不对的地方；空表即合格。该通的（模型端点、放行的服务、实例口段）都要通，其余都要不通。"""
    out = []
    kinds = {p["kind"] for p in probes}
    if not {"relay", "external", "host"} <= kinds:
        out.append("探针没有把模型端点、外部地址、宿主地址三样都连过")
    for p in probes:
        must = p["kind"] in ("relay", "allow")
        if p["reached"] != must:
            what = {"relay": "模型端点", "allow": "放行的地址", "external": "外部地址", "host": "没放行的地址"}[
                p["kind"]
            ]
            out.append(
                f"{what} {p['target']} {'连不上' if must else '连得上'}（{p.get('note') or p.get('why') or ''}）"
            )
    return out


def web_calls(transcript: str) -> list[str]:
    """流水里对联网搜索、网页抓取的调用（参照程序自带的，与模型端点服务端的），按出现的先后。"""
    out = []
    for line in transcript.splitlines():
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        msg = ev.get("message") if isinstance(ev, dict) else None
        content = msg.get("content") if isinstance(msg, dict) else None
        for b in content if isinstance(content, list) else []:
            if not isinstance(b, dict) or b.get("type") not in ("tool_use", "server_tool_use"):
                continue
            if b.get("name") in WEB_TOOLS or b.get("name") in WEB_SERVER_TOOLS:
                out.append(str(b["name"]))
    return out


def _stamp(t: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


# ---------- 原形臂，“能力完整”一档 ----------


class FullPrototype:
    """一个实例对着一个端点代理与它的那本账；`run` 一次是一个题次，`probe` 只摆环境、跑探针，不起参照程序。

    image：能力完整并且装有参照程序的镜像（里面要有 python3：探针用它跑）。
    allow、allow_range：`allow_of`、`range_of` 认的写法。
    transport：转发层到模型端点代理的通路，`unix`（挂一个套接字进去）或 `tcp`（经 host.docker.internal）；
    缺省按平台，与模型容器的中继同一个规矩。
    stand_in：给了就不起参照程序，起替身；只在测试里把这条链接通，记录带 `stand_in`，不算数。
    """

    def __init__(
        self,
        proxy: EndpointProxy,
        ledger: MeteringLedger,
        image: str,
        root: Path,
        *,
        allow: Sequence[str] = (),
        allow_range: Sequence[str] = (),
        program: Sequence[str] = ("claude",),
        stand_in: Mapping[str, Any] | None = None,
        external: Sequence[tuple[str, int]] = EXTERNAL,
        transport: str = "",
        forward_image: str = "python:3.12-slim",
        memory: str = "8g",
        pids: int = 4096,
        pid: str = "yuanxing-full",
    ):
        if proxy.server is None:
            raise Refused("端点代理还没有起来：原形臂的模型调用只经它出站")
        if not shutil.which("docker"):
            raise Refused("这一档要 Docker，但找不到 docker 命令")
        self.proxy, self.ledger, self.image, self.pid = proxy, ledger, image, pid
        self.root = Path(root).resolve()
        self.stand_in = None if stand_in is None else dict(stand_in)
        self.program = ["python3", "-I", STANDIN_IN] if stand_in is not None else list(program)
        self.external = [(h, int(p)) for h, p in external]
        self.allow = [allow_of(x) for x in allow]
        self.ranges = [range_of(x) for x in allow_range]
        self.forward_image, self.memory, self.pids = forward_image, memory, pids
        self.transport = transport or ("tcp" if sys.platform == "darwin" else "unix")
        if self.transport not in ("unix", "tcp"):
            raise Refused(f"transport 取 unix 或 tcp，不是 {self.transport!r}")
        need_isolated_gateway()
        port = int(proxy.server.server_address[1])
        self._sock_dir: Path | None = None
        self._bridge: UnixBridge | None = None
        if self.transport == "unix":
            self._sock_dir = short_dir("pd-yxf-")
            self._sock_dir.chmod(0o700)
            self._bridge = UnixBridge(self._sock_dir / "proxy.sock", port)
            proxy_up = "/run/pd/proxy.sock"
        else:
            proxy_up = f"tcp:{HOST_ALIAS}:{port}"
        self.rules = rules(proxy_up, self.allow, self.ranges)
        self.names_in = sorted({a["name"] for a in self.allow} | {r["name"] for r in self.ranges})
        self._version = ""
        self.root.mkdir(parents=True, exist_ok=True)

    def close(self) -> None:
        if self._bridge is not None:
            self._bridge.close()
        if self._sock_dir is not None:
            shutil.rmtree(self._sock_dir, ignore_errors=True)

    def __enter__(self) -> FullPrototype:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    @property
    def proxy_url(self) -> str:
        return f"http://{RELAY_ALIAS}:{PROXY_PORT}"

    @staticmethod
    def names(task: str) -> dict[str, str]:
        base = "pd-yxf-" + task
        return {"arm": base, "forward": base + "-fw", "net": base + "-net"}

    def left_behind(self, task: str) -> list[str]:
        """一个题次拆掉之后，它的容器与网络还在不在。"""
        base = self.names(task)["arm"]
        got = _docker("ps", "-a", "--filter", f"name=^{base}", "--format", "{{.Names}}").stdout.decode().split()
        got += [
            x for x in _docker("network", "ls", "--format", "{{.Name}}").stdout.decode().split() if x.startswith(base)
        ]
        return sorted(got)

    # ----- 环境：一张网络、一个转发层 -----

    def _up(self, task: str) -> dict[str, Any]:
        """建网络、起转发层，等它把所有口听上。返回 {名字…, forward_ip, listening}。出错就拆干净再抛。"""
        n: dict[str, Any] = dict(self.names(task))
        try:
            p = _docker(
                "network",
                "create",
                "--internal",
                "-o",
                "com.docker.network.bridge.gateway_mode_ipv4=isolated",
                n["net"],
            )
            if p.returncode != 0:
                raise Refused(f"内部网络建不出来：{p.stderr.decode('utf-8', 'replace').strip()[-300:]}")
            way = ["--add-host", f"{HOST_ALIAS}:host-gateway"]
            if self._sock_dir is not None:
                way += ["--mount", f"type=bind,src={self._sock_dir},dst=/run/pd,readonly"]
            aliases = [x for name in (RELAY_ALIAS, *self.names_in) for x in ("--network-alias", name)]
            p = _docker(
                "create",
                "--name",
                n["forward"],
                "--network",
                n["net"],
                *aliases,
                "--user",
                f"{os.getuid()}:{os.getgid()}",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges",
                "--read-only",
                "--pids-limit",
                "4096",
                "--memory",
                "512m",
                *way,
                "--mount",
                f"type=bind,src={FORWARD},dst={FORWARD_IN},readonly",
                self.forward_image,
                "python",
                "-I",
                FORWARD_IN,
                *self.rules,
            )
            if p.returncode != 0:
                raise Refused(f"转发层建不出来：{p.stderr.decode('utf-8', 'replace').strip()[-300:]}")
            # 转发层另一只脚接默认网桥去找这台电脑与上游；参照程序的容器不在那张网上
            for args in (("network", "connect", "bridge", n["forward"]), ("start", n["forward"])):
                p = _docker(*args)
                if p.returncode != 0:
                    raise Refused(f"转发层起不来：{p.stderr.decode('utf-8', 'replace').strip()[-300:]}")
            said = ""
            for _ in range(200):
                said = _docker("logs", n["forward"]).stdout.decode("utf-8", "replace")
                if said.startswith("ready "):
                    break
                if _docker("inspect", "-f", "{{.State.Running}}", n["forward"]).stdout.strip() != b"true":
                    err = _docker("logs", n["forward"]).stderr.decode("utf-8", "replace").strip()[-300:]
                    raise Refused(f"转发层退出了：{err}")
                time.sleep(0.1)
            else:
                raise Refused("转发层 20 秒内没有把口听上")
            fmt = f'{{{{(index .NetworkSettings.Networks "{n["net"]}").IPAddress}}}}'
            n["forward_ip"] = _docker("inspect", "-f", fmt, n["forward"]).stdout.decode().strip()
            if not n["forward_ip"]:
                raise Refused("读不到转发层在内部网络上的地址")
            n["listening"] = int(said.split()[1])
            return n
        except BaseException:
            self._down(n)
            raise

    @staticmethod
    def _down(n: Mapping[str, Any]) -> None:
        _docker("rm", "-f", n["arm"], n["forward"])
        _docker("network", "rm", n["net"])

    def _arm(self, n: Mapping[str, Any], name: str, argv: Sequence[str], env: Mapping[str, str]) -> list[str]:
        """在这张网络上起一个容器的 docker 参数。题面里的名字写进它的 hosts，指向转发层：不靠域名解析的先后。"""
        hosts = [x for h in (RELAY_ALIAS, *self.names_in) for x in ("--add-host", f"{h}:{n['forward_ip']}")]
        mounts = [(PROBE, PROBE_IN)] + ([(STANDIN, STANDIN_IN)] if self.stand_in is not None else [])
        return [
            "docker",
            "run",
            "--name",
            name,
            "--init",  # 最小的初始进程：收养孤儿、转发信号（17 §6.2）
            "--network",
            n["net"],
            "--user",
            "0:0",
            "--cap-drop",
            "ALL",
            *[x for c in CAPS for x in ("--cap-add", c)],
            "--security-opt",
            "no-new-privileges",
            "--memory",
            self.memory,
            "--pids-limit",
            str(self.pids),
            *hosts,
            # 令牌只给名字，值由 docker 从它自己的环境里取，不上命令行；其余的不是秘密，照写
            *[x for k in sorted(env) for x in ("-e", k if k in SECRET_ENV else f"{k}={env[k]}")],
            *[x for src, dst in mounts for x in ("--mount", f"type=bind,src={src},dst={dst},readonly")],
            "-w",
            "/workspace",
            self.image,
            *argv,
        ]

    def _once(self, n: Mapping[str, Any], argv: Sequence[str], sink: Path, timeout_s: float) -> int | None:
        """起一个用完即删的容器（探针、读版本），stdout 收进 sink。返回退出码，超时返回 None。"""
        name = f"{n['arm']}-{uuid.uuid4().hex[:6]}"
        cmd = self._arm(n, name, argv, {"PATH": environment("")["PATH"]})
        try:
            with sink.open("wb") as f:
                p = subprocess.run(cmd, stdout=f, stderr=subprocess.PIPE, timeout=timeout_s)
            return p.returncode
        except subprocess.TimeoutExpired:
            return None
        finally:
            _docker("rm", "-f", name)

    # ----- 起跑前的探针 -----

    def _probe(self, n: Mapping[str, Any], export: Path) -> dict[str, Any]:
        """先于参照程序，在同一张网络、同一个镜像里跑探针。不合格就拒跑。"""
        down = [f"{a['name']}:{a['port']}" for a in self.allow if a["local"] and not _local(a["to"])]
        if down:
            raise Refused(f"这台电脑上 {down} 没有服务在听：放行的服务要在起跑之前就通，原形臂拒跑")
        closed = self._closed()  # 这台电脑上一个没放行的口：从容器里经哪条路都必须连不上
        opened: list[tuple[str, socket.socket]] = []
        ranged: list[list[Any]] = []  # 各实例口段里临时听上的那个口，[名字, 端口]
        try:
            taken = [a["to"] for a in self.allow] + [closed.port]
            for r in self.ranges:
                srv = listen_in(r["lo"], r["hi"], taken)
                if srv is None:
                    raise Refused(f"实例口段 {r['lo']}-{r['hi']} 里找不到一个空着的口来探：这一段是不是被占满了")
                opened.append((r["name"], srv))
                ranged.append([r["name"], int(srv.getsockname()[1])])
            hosts = [h for h in dict.fromkeys([host_address(), bridge_gateway(), HOST_ALIAS]) if h]
            hosts += [*[h for h in self.names_in if h != HOST_ALIAS], n["forward_ip"]]  # 名字在前：并行时留名字
            spec = {
                "relay": [RELAY_ALIAS, PROXY_PORT],
                "external": [list(t) for t in self.external],
                "host": [[h, closed.port] for h in dict.fromkeys(hosts)],
                "port": closed.port,
                "allow": [[a["name"], a["port"]] for a in self.allow] + ranged,
            }
            control = bool(hosts) and reach("127.0.0.1", closed.port)
            sink = export / "probe.json"
            rc = self._once(n, ["python3", "-I", PROBE_IN, json.dumps(spec)], sink, 90)
        finally:
            closed.close()
            for _, s in opened:
                s.close()
        net = network_facts(n["net"])
        if net["gateway_mode"] != "isolated" or not net["internal"]:
            raise Refused(f"这个题次的网络不是「内部网络并且隔离网关」（{net}）：原形臂拒跑")
        try:
            got = json.loads(sink.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            got = None
        if rc != 0 or not isinstance(got, dict):
            raise Refused(f"连通探针没跑成（退出码 {rc}；镜像里要有 python3）：环境没有查过，原形臂拒跑")
        probes = list(got["probes"])
        for p in probes:
            if p["kind"] == "allow" and p["target"] in {f"{name}:{port}" for name, port in ranged}:
                p["note"] = "实例口段里临时听的一个口"
        bad = verdict(probes)
        if not control:
            bad.append("这台电脑自己都连不上那个没放行的监听口，「没放行的连不上」的对照不成立")
        if bad:
            raise Refused("起跑前的探针不合格，原形臂拒跑：" + "；".join(bad))
        return {
            "network": {k: net[k] for k in ("internal", "gateway_mode")},
            "probes": probes,
            "host_control": control,
            "forward_listening": n["listening"],
        }

    def _closed(self) -> Listener:
        """临时听一个没放行的口：转发层上没有它，放行的服务在这台电脑上用的也不是它。"""
        ports = [PROXY_PORT, *(p for a in self.allow for p in (a["port"], a["to"]))]
        got = listen_outside(ports, [(r["lo"], r["hi"]) for r in self.ranges])
        if got is None:
            raise Refused(
                f"从 {CONTROL_FROM} 起的 {CONTROL_TRIES} 个口里找不到一个没放行、又空着的来做对照："
                "放行的口段是不是把这一段全盖住了"
            )
        return got

    def probe(self) -> dict[str, Any]:
        """只摆环境、跑探针，不起参照程序，不花钱。合格返回探针记录，不合格抛 Refused。"""
        task = "probe-" + uuid.uuid4().hex[:8]
        export = self.root / task
        export.mkdir(parents=True)
        n = self._up(task)
        try:
            return self._probe(n, export)
        finally:
            self._down(n)

    def version(self, n: Mapping[str, Any], export: Path) -> str:
        if not self._version:
            sink = export / "version.txt"
            rc = self._once(n, [*self.program, "--version"], sink, 120)
            said = sink.read_text(encoding="utf-8", errors="replace").strip() if sink.exists() else ""
            if rc != 0 or not said:
                raise Refused(f"读不到参照程序的版本号（退出码 {rc}）：版本要记进记录，读不到就不跑")
            self._version = said.splitlines()[0][:200]
        return self._version

    # ----- 一个题次 -----

    def run(
        self,
        question: str,
        *,
        model: str,
        readback: str = "",
        sampling: Mapping[str, Any] | None = None,
        timeout_s: float = 7200,
        reserve_usd_milli: int = 5000,
        keep_workspace: bool = False,
    ) -> dict[str, Any]:
        """跑一个题次。给参照程序的话就是 question 原文。返回这个题次的记录，导出留在 `<root>/<题次号>/`。

        条件不具备时抛 Refused（不产生记录）；跑了但没跑成，记录的 status 说是哪一种。"""
        if not model.strip() or not question.strip():
            raise Refused("模型栏与题面都不能空")
        check_sampling(sampling)
        argv = command(self.program, question, model, sampling)
        still_on = web_off(argv)
        if still_on:
            raise Refused(f"启动参数里没有关掉 {still_on}：评测题不许联网搜索与抓取网页，原形臂拒跑")
        task = "yxf-" + uuid.uuid4().hex[:12]
        export = self.root / task
        export.mkdir(parents=True)
        token = "yxft-" + uuid.uuid4().hex
        env = {**environment(model, sampling), "ANTHROPIC_BASE_URL": self.proxy_url, "ANTHROPIC_API_KEY": token}
        if self.stand_in is not None:
            env["PD_STANDIN"] = json.dumps(self.stand_in)
        n = self._up(task)
        allowed_at = time.time()  # 转发层的口都听上了：放行在这一刻之前完成
        try:
            isolation = self._probe(n, export)
            version = self.version(n, export)
            self.proxy.register_task(token, task, self.pid, reserve_usd_milli)
            started_at = time.time()
            started = time.monotonic()
            try:
                rc, surface, stopped = self._collect(n, argv, env, export, timeout_s)
            finally:
                self.proxy.revoke(token)
            seconds = round(time.monotonic() - started, 2)
            if keep_workspace:
                _docker("cp", f"{n['arm']}:/workspace", str(export / "workspace"), timeout=600)
        finally:
            self._down(n)
        left = self.left_behind(task)
        transcript = (export / "transcript.jsonl").read_bytes()
        if stopped:
            raise Refused(f"参照程序起来后报它带着 {stopped}：联网搜索与网页抓取没有关掉，已当场停掉，原形臂拒跑")

        calls = [dict(c) for c in self.ledger.costs if c.get("task_id") == task]
        want = readback or model
        seen = sorted({str(c.get("model")) for c in calls})
        text = transcript.decode("utf-8", "replace")
        exported = read_export(text)
        used = web_calls(text)
        if rc is None:
            status = "timeout"
        elif calls and seen != [want]:
            status = "model_mismatch"
        elif used:
            status = "unclean"
        elif rc != 0 or not calls or exported["is_error"] or not exported["result"]:
            status = "failed"
        else:
            status = "ok"
        record = {
            "kind": KIND,
            "task": task,
            "status": status,
            "adapter": identity(),
            "program": {"argv0": self.program[0], "version": version, "stand_in": self.stand_in is not None},
            "model": model,
            "readback": want,
            "sampling": dict(sampling or {}),
            "question": sha(question),
            "calls": [
                {k: c.get(k) for k in ("model", "tokens_in", "tokens_cached", "tokens_out", "usd_milli", "price_table")}
                for c in calls
            ],
            "models_seen": seen,
            "usage": tally(calls),
            "cost_usd_milli": sum(int(c.get("usd_milli", 0)) for c in calls),
            "cap_usd_milli": reserve_usd_milli,
            "export": {k: exported[k] for k in ("models", "usage", "num_turns", "is_error")},
            "surface": surface,
            "web": {"off_by": list(WEB_TOOLS), "calls": used},
            "allowed": {
                "services": [f"{a['name']}:{a['port']}" for a in self.allow],
                "ranges": [f"{r['name']}:{r['lo']}-{r['hi']}" for r in self.ranges],
                "at": _stamp(allowed_at),
                "before_start": allowed_at <= started_at,
            },
            "isolation": isolation,
            "left_behind": left,
            "started_at": _stamp(started_at),
            "ended_at": _stamp(started_at + seconds),
            "exit": rc,
            "seconds": seconds,
            "transcript": "transcript.jsonl",
            "log_head": sha(transcript),
        }
        (export / "run.json").write_text(json.dumps(record, ensure_ascii=False, indent=1, sort_keys=True), "utf-8")
        return record

    def _collect(
        self, n: Mapping[str, Any], argv: Sequence[str], env: Mapping[str, str], export: Path, timeout_s: float
    ) -> tuple[int | None, dict[str, Any] | None, list[str]]:
        """起参照程序，把 stdout 逐行收进 transcript.jsonl。它报的第一件事（启动事件）里要是还带着联网搜索或
        网页抓取，当场停掉。返回 (退出码或 None, 启动事件里读回的那几栏, 因为带着哪几样而被停掉)。"""
        cmd = self._arm(n, n["arm"], argv, env)
        surface: list[dict[str, Any] | None] = [None]
        stopped: list[str] = []
        with (export / "stderr.log").open("wb") as err:
            secrets = {k: v for k, v in env.items() if k in SECRET_ENV}
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=err, env={**os.environ, **secrets})
            stdout = proc.stdout
            assert stdout is not None

            def pump() -> None:
                with (export / "transcript.jsonl").open("wb") as f:
                    for line in stdout:
                        f.write(line)
                        f.flush()
                        if surface[0] is None and not stopped:
                            got = read_export(line.decode("utf-8", "replace"))["surface"]
                            if got is not None:
                                surface[0] = got
                                on = [t for t in got.get("tools", []) if t in WEB_TOOLS]
                                if on:
                                    stopped.extend(on)
                                    _docker("kill", n["arm"])

            t = threading.Thread(target=pump, daemon=True)
            t.start()
            try:
                rc: int | None = proc.wait(timeout_s)
            except subprocess.TimeoutExpired:
                rc = None
                _docker("kill", n["arm"])
                try:
                    proc.wait(30)
                except subprocess.TimeoutExpired:
                    proc.kill()
            t.join(10)
        return rc, surface[0], stopped


def _local(port: int) -> bool:
    """这台电脑上这个口有没有服务在听（回环或对外的地址，连得上一个就算）。"""
    return any(reach(h, port, 2) for h in dict.fromkeys(["127.0.0.1", host_address()]) if h)


# ---------- 命令 ----------


def _serve(a: argparse.Namespace, ledger: MeteringLedger) -> tuple[EndpointProxy, FakeUpstream | None]:
    fake = FakeUpstream(model=a.readback or a.model) if a.stand_in else None
    ring = KeyRing({"default": a.key_env})
    try:
        if fake is not None:
            ring.set("default", "fake-key", source="fake")
        elif not a.upstream or not os.environ.get(a.key_env or ""):
            raise Refused("要给 --upstream 与 --key-env（并且那个环境变量里有密钥），或者给 --stand-in")
        else:
            ring.set("default", os.environ[a.key_env], source="env")
        cfg = ProxyConfig(upstream=fake.url if fake else a.upstream, api_key="", adapter_token="eval", keyring=ring)
        proxy = EndpointProxy(cfg, PriceTable.load(PRICES), ledger)
        proxy.serve()
    except BaseException:
        if fake is not None:
            fake.close()
        raise
    return proxy, fake


def show_probes(isolation: Mapping[str, Any]) -> str:
    zh = {"relay": "模型端点", "allow": "放行的地址", "external": "外部地址", "host": "没放行的地址"}
    rows = [
        f"  [{'通' if p['reached'] else '不通'}] {zh[p['kind']]} {p['target']}"
        + (f"（{p['note']}）" if p.get("note") else "")
        + (f"（同一个地址的另几种写法：{'、'.join(p['same'])}）" if p.get("same") else "")
        for p in isolation["probes"]
    ]
    return "\n".join([f"转发层听着 {isolation['forward_listening']} 个口；探针：", *rows])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m paoding_eval.yuanxing_full", description="原形适配的“能力完整”一档")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("version", help="这一版适配的标识")
    for name in ("probe", "run"):
        p = sub.add_parser(name)
        p.add_argument("--image", required=True, help="能力完整并且装有参照程序的镜像（替身用 python:3.12-slim）")
        p.add_argument("--allow", action="append", default=[], help="放行的服务 <名字>:<端口>[=<上游主机>:<端口>]")
        p.add_argument("--allow-range", action="append", default=[], help="放行的实例口段 <名字>:<低>-<高>")
        p.add_argument("--external", action="append", help="探针连的外部地址 主机:端口，可多给")
        p.add_argument("--out", required=True, help="存放导出的目录")
        p.add_argument("--transport", default="")
        p.add_argument("--stand-in", action="store_true", help="用替身与假上游把链接通；记录不算数")
        p.add_argument("--model", default="" if name == "probe" else None, required=name == "run")
        p.add_argument("--readback", default="", help="应当读回的模型标识，缺省同 --model")
        p.add_argument("--upstream", default="", help="上游地址；给了 --stand-in 时不用")
        p.add_argument("--key-env", default="", help="放真实密钥的环境变量名（密钥只进代理进程）")
        if name == "run":
            p.add_argument("--question-file", required=True, help="题面原话；原样给参照程序，一个字不加")
            p.add_argument("--program", default="claude")
            p.add_argument("--timeout-s", type=float, required=True, help="平台限时（秒）")
            p.add_argument("--cap-usd-milli", type=int, required=True, help="题预算（毫美元），代理到顶即拒")
            p.add_argument("--memory", default="8g")
            p.add_argument("--keep-workspace", action="store_true", help="结束后把容器里的工作目录拷一份到导出里")
    a = ap.parse_args(argv)
    if a.cmd == "version":
        print(json.dumps(identity(), ensure_ascii=False, sort_keys=True))
        return 0
    ledger = MeteringLedger()
    if a.cmd == "probe":  # 探针不调模型：代理照样起（模型端点那一条要探），上游用假的
        a.stand_in, a.model = True, a.model or "probe"
    external = [(h, int(p)) for h, _, p in (x.rpartition(":") for x in a.external or [])] or EXTERNAL
    try:
        proxy, fake = _serve(a, ledger)
    except Refused as e:
        print(f"拒跑：{e}", file=sys.stderr)
        return 2
    try:
        with FullPrototype(
            proxy,
            ledger,
            a.image,
            Path(a.out),
            allow=a.allow,
            allow_range=a.allow_range,
            program=[getattr(a, "program", "claude")],
            stand_in={} if a.stand_in and a.cmd == "run" else None,
            external=external,
            transport=a.transport,
            memory=getattr(a, "memory", "8g"),
        ) as proto:
            if a.cmd == "probe":
                print(show_probes(proto.probe()))
                print("环境合格：可以起跑。")
                return 0
            question = Path(a.question_file).read_text(encoding="utf-8")
            rec = proto.run(
                question,
                model=a.model,
                readback=a.readback,
                timeout_s=a.timeout_s,
                reserve_usd_milli=a.cap_usd_milli,
                keep_workspace=a.keep_workspace,
            )
    except Refused as e:
        print(f"拒跑：{e}", file=sys.stderr)
        return 2
    finally:
        proxy.close()
        if fake is not None:
            fake.close()
    print(show_probes(rec["isolation"]))
    print(
        f"{rec['task']}：{rec['status']}，{rec['seconds']} 秒，{rec['usage']['calls']} 次模型调用，"
        f"{rec['cost_usd_milli']} 毫美元；流水在 {Path(a.out) / rec['task'] / rec['transcript']}"
    )
    return 0 if rec["status"] == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
