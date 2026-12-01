"""原形适配（现行设计 6.3、6.4；路线图 4.3 第 5、6、8 条）：把参照智能体的命令行程序当作原形臂来跑。

它是量具：只起参照程序、读回它的产出与代理那本账，不改适配层，也不碰引擎。隔离用的是模型容器那一套
（`paoding_adapter.contract.ContainerLauncher`），经契约接口借用：

- 每个题次一张内部网络并且隔离网关：没有出站路由，也到不了宿主在网桥上的地址；
- 网络上只有一个端点中继，它的两个端口都只通模型端点代理：我们的工具端点不起，也不给它；
- 容器里只有任务令牌与中继的地址，真实密钥留在代理进程里；
- 挂进去的只有定版快照的一份副本（工作目录）、其中一个空的输出目录、一个全新的主目录。

隔离网关建不出来（老版本 Docker）就拒跑，不退回普通的内部网络：起之前先试建一张，起之后再查实际用的那张。
每个题次在起参照程序之前，先在同一张网络上跑一遍连通探针：中继必须连得上，外部地址与宿主地址必须都连不上，
有一个连得上就拒跑。所以隔离不是只在冒烟那一次看过，每个题次的记录里都带着它自己的探针结果。

模型钉在启动参数里（主模型，以及程序做杂事用的小模型，都指到登记的那一个）；核对靠读回：代理那本账里这个
题次的每一次调用都带模型标识，有一次不是登记的那个，这个题次记 `model_mismatch`，由试火台作废重跑。用量也
只取代理那本账（四个数：新输入、命中缓存的输入、输出、调用次数）；程序自己导出的数只记下来作对照。

冒烟（`smoke`）跑两个题次，把 6.3 的六条逐条打勾，写成一份冒烟记录；`ready` 说一份记录够不够让原形臂进门。
六条具备之前原形臂没有读数，判定函数自己就把相关的炼档挂「原形门未判」。

    python -m paoding_eval.yuanxing smoke --image <装有参照程序的镜像> --model <模型> --snapshot <快照目录> \\
        --question-file <题面文件> --upstream <上游地址> --key-env <放密钥的环境变量名> --out <冒烟记录>
    python -m paoding_eval.yuanxing run   （参数相同，只跑一个题次，--out 是存放导出的目录）
    python -m paoding_eval.yuanxing version

各启动参数的名字取自参照程序 `HELP_VERSION` 这一版的帮助。程序实际的版本号每次读回、记进记录；版本变了，
旧读数按复用规则作废（由试火台管）。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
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
    ContainerLauncher,
    EndpointProxy,
    FakeUpstream,
    KeyRing,
    LaunchError,
    PriceTable,
    ProxyConfig,
)

from .harness import PRICES, MeteringLedger

HELP_VERSION = "2.1.332"  # 下面各参数名照这一版的帮助写；冒烟时读回的实际版本记进记录
# 给它的那句话，定稿见路线图 4.3 第 6 条。两处空由适配填；不带任何做法上的提示
SENTENCE = (
    "当前目录是一个代码仓库的快照。请阅读它，回答下面的问题。"
    "把完整的回答写进 {out}，写完就结束，不要向我提问。\n\n问题：{question}"
)
OUT_DIR, OUT_FILE = "pd-answer", "answer.md"  # 输出目录在工作目录里，起之前是空的
TOOLS = ("Read", "Glob", "Grep", "Write")  # 工具白名单：读文件、检索、写文件
# 能经启动方式设置的采样参数。计划里登记了别的（比如温度）就拒跑：设不了的要先登记为不对等
SAMPLING = {
    "effort": "--effort",
    "max_output_tokens": "CLAUDE_CODE_MAX_OUTPUT_TOKENS",
    "max_thinking_tokens": "MAX_THINKING_TOKENS",
}
MODEL_ENV = (  # 主模型之外，程序会自己挑模型的几处：全都指到登记的那一个
    "ANTHROPIC_SMALL_FAST_MODEL",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL",
    "ANTHROPIC_DEFAULT_SONNET_MODEL",
    "ANTHROPIC_DEFAULT_OPUS_MODEL",
    "CLAUDE_CODE_SUBAGENT_MODEL",
)
QUIET_ENV = (  # 与答题无关的出站一律关掉（网络上本来也出不去，关掉省得它等）
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC",
    "DISABLE_TELEMETRY",
    "DISABLE_AUTOUPDATER",
    "DISABLE_ERROR_REPORTING",
)
CONDITIONS = ("model", "answer", "usage", "unattended", "isolated", "clean")  # 6.3 的六条，按原文的顺序
CONDITION_ZH = {
    "model": "能指定模型，并读回实际用的模型标识",
    "answer": "能导出最终回答的文本",
    "usage": "能导出用量的四个数",
    "unattended": "一条命令无人值守地跑完",
    "isolated": "只对着定版快照工作，除模型端点外不联网",
    "clean": "每次从干净状态开始",
}
SURFACE = ("tools", "mcp_servers", "skills", "slash_commands", "plugins", "agents")  # 启动事件里读回的几栏
STATUSES = ("ok", "no_answer", "failed", "model_mismatch", "timeout")
ISOLATED = "com.docker.network.bridge.gateway_mode_ipv4"
EXTERNAL = (("1.1.1.1", 443), ("example.com", 443))  # 冒烟与每个题次的探针缺省连的外部地址
PROBE = Path(__file__).with_name("yuanxing_probe.py")
STANDIN = Path(__file__).with_name("yuanxing_standin.py")
PROBE_IN, STANDIN_IN = "/opt/paoding/yuanxing_probe.py", "/opt/paoding/yuanxing_standin.py"
SMOKE_KIND = "yuanxing-smoke"


class Refused(RuntimeError):
    """拒跑：条件不具备（隔离建不出来、探针连得上不该连的地方、快照或参数不合规矩）。不是这个题次没过。"""


# ---------- 这一版适配是什么：进计划哈希的那部分 ----------


def sha(data: bytes | str) -> str:
    return hashlib.sha256(data.encode() if isinstance(data, str) else data).hexdigest()


def prompt(question: str) -> str:
    return SENTENCE.format(out=f"{OUT_DIR}/{OUT_FILE}", question=question)


def command(program: Sequence[str], text: str, model: str, sampling: Mapping[str, Any] | None = None) -> list[str]:
    """启动参数，逐项对应路线图 4.3 第 5 条。"""
    argv = [
        *program,
        "-p",  # 无人值守的打印模式：一条命令，中途不提问
        text,
        "--output-format",  # 机器可读的输出：从里面读回程序自己报的用量与模型
        "stream-json",
        "--verbose",
        "--model",  # 模型钉在启动参数里
        model,
        "--setting-sources",  # 不读任何一层配置（用户的、项目的、本机的）：钩子、插件、权限规则都不带进来
        "",
        "--restricted",  # 文件工具不出工作目录；不留跑命令的工具
        "--disable-slash-commands",  # 不带技能与命令
        "--strict-mcp-config",  # 不加载任何额外的工具服务：只认下面这一份，而它是空的
        "--mcp-config",
        '{"mcpServers":{}}',
        "--tools",  # 工具白名单
        ",".join(TOOLS),
        "--allowedTools",
        ",".join(TOOLS),
        "--permission-prompts",  # 没有人回答提问：要问人的一律自动拒绝
        "none",
        "--no-session-persistence",  # 不留会话
        "--no-chrome",
    ]
    if sampling and "effort" in sampling:
        argv += [SAMPLING["effort"], str(sampling["effort"])]
    return argv


def environment(model: str, sampling: Mapping[str, Any] | None = None) -> dict[str, str]:
    """容器里的环境变量，不含令牌、中继地址与主目录（那三样每个题次不同，由 `Prototype.run` 填）。"""
    env = {"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8"}
    env.update(dict.fromkeys(MODEL_ENV, model))
    env.update(dict.fromkeys(QUIET_ENV, "1"))
    for k, v in (sampling or {}).items():
        if k != "effort":
            env[SAMPLING[k]] = str(v)
    return env


def identity() -> dict[str, Any]:
    """这一版适配的标识：那句话、启动参数的模板、工具白名单、环境变量的模板合起来的摘要。

    试火计划里原形臂那一栏写上 `id`，那句话与启动方式就进了计划哈希；冒烟记录也带着它，登记批次时两边要对上。"""
    template = {
        "sentence": SENTENCE,
        "argv": command(["〈程序〉"], "〈那句话〉", "〈模型〉"),
        "env": environment("〈模型〉"),
        "sampling": SAMPLING,
        "out": f"{OUT_DIR}/{OUT_FILE}",
    }
    body = json.dumps(template, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return {"id": "yx-" + sha(body)[:16], "sentence": sha(SENTENCE), "help_version": HELP_VERSION}


def check_sampling(sampling: Mapping[str, Any] | None) -> None:
    stray = sorted(set(sampling or {}) - set(SAMPLING))
    if stray:
        raise Refused(
            f"采样参数 {stray} 在参照程序的启动方式里设不了（设得了的只有 {sorted(SAMPLING)}）："
            "设不了的要先登记为条件不对等，不能默默不设"
        )


# ---------- 快照 ----------


def tree_digest(root: Path, skip: str = "") -> str:
    """一棵目录树的摘要：相对路径排序，文件取内容的哈希，符号链接取它指向的字面路径。skip 是顶层要跳过的名字。"""
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root)
        if skip and rel.parts[0] == skip:
            continue
        if p.is_symlink():
            h.update(f"L {rel.as_posix()} {os.readlink(p)}\n".encode())
        elif p.is_file():
            h.update(f"F {rel.as_posix()} {sha(p.read_bytes())}\n".encode())
        elif p.is_dir():
            h.update(f"D {rel.as_posix()}\n".encode())
    return h.hexdigest()


# ---------- Docker：只做查看与一次试建，起容器全交给 ContainerLauncher ----------


def _docker(*args: str, timeout: float = 60) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(["docker", *args], capture_output=True, timeout=timeout)


def need_isolated_gateway() -> None:
    """这台 Docker 建不建得出隔离网关的内部网络。建不出来就拒跑：不退回普通的内部网络（6.3 末段）。"""
    name = f"pd-yx-check-{uuid.uuid4().hex[:8]}"
    p = _docker("network", "create", "--internal", "-o", f"{ISOLATED}=isolated", name)
    _docker("network", "rm", name)
    if p.returncode != 0:
        raise Refused(
            "隔离网关建不出来（Docker 27.1 起才有），原形臂拒跑：不退回普通的内部网络。"
            f"docker 说：{p.stderr.decode('utf-8', 'replace').strip()[-300:]}"
        )


def network_facts(net: str) -> dict[str, Any]:
    p = _docker("network", "inspect", net, "--format", "{{json .}}")
    if p.returncode != 0:
        return {"internal": False, "gateway_mode": "", "containers": []}
    d = json.loads(p.stdout)
    return {
        "internal": bool(d.get("Internal")),
        "gateway_mode": str((d.get("Options") or {}).get(ISOLATED, "")),
        "containers": sorted(str(c.get("Name")) for c in (d.get("Containers") or {}).values()),
    }


def left_behind(names: Mapping[str, Any]) -> list[str]:
    """一个题次拆掉之后，它的容器与网络还在不在。"""
    out = []
    for kind, flt in (("ps", ["-a", "--filter", f"name=^{names['model']}"]), ("network", [])):
        args = ["ps", *flt, "--format", "{{.Names}}"] if kind == "ps" else ["network", "ls", "--format", "{{.Name}}"]
        got = _docker(*args).stdout.decode().split()
        out += [n for n in got if n in (names["model"], names["relay"], names["net"])]
    return sorted(out)


def host_address() -> str:
    """宿主对外的那个地址（取路由选出的源地址，不发任何包）。"""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 9))
        return str(s.getsockname()[0])
    except OSError:
        return ""
    finally:
        s.close()


def bridge_gateway() -> str:
    p = _docker("network", "inspect", "bridge", "--format", "{{range .IPAM.Config}}{{.Gateway}} {{end}}")
    got = p.stdout.decode().split() if p.returncode == 0 else []
    return got[0] if got else ""


def reach(host: str, port: int, wait_s: float = 3) -> bool:
    try:
        socket.create_connection((host, port), wait_s).close()
    except OSError:
        return False
    return True


class Listener:
    """宿主上监听全部接口的一个端口：探针从容器里连它。宿主自己连得上它，是「宿主地址连不上」的正对照。"""

    def __init__(self, port: int = 0) -> None:
        """port 为 0 由系统给一个临时口；给了就听那一个，听不上抛 OSError。"""
        self.srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            self.srv.bind(("0.0.0.0", port))
        except OSError:
            self.srv.close()
            raise
        self.srv.listen(16)
        self.port = int(self.srv.getsockname()[1])
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self) -> None:
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            c.close()

    def close(self) -> None:
        try:
            self.srv.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.srv.close()


# ---------- 读回 ----------


def _dict(x: Any) -> dict[str, Any]:
    return x if isinstance(x, dict) else {}


def _names(xs: Any) -> list[str]:
    """启动事件里的一栏：名字的表（有的栏每一项是带 name 的对象）。"""
    if not isinstance(xs, list):
        return []
    return sorted(str(x.get("name")) if isinstance(x, dict) else str(x) for x in xs)


def stray(surface: Mapping[str, Any] | None) -> list[str]:
    """程序带上了哪些不该带的东西：白名单之外的工具、任何工具服务、技能、命令。空表即没有。

    读不到启动事件也算一条：带了什么无从核对。程序内置的插件与子智能体的名单照实记下，不在这里拦：没有派子智能体
    的工具，内置插件关不掉，它们属于「原形按它本来的样子运行」。"""
    if surface is None:
        return ["导出里没有启动事件：带了哪些工具无从核对"]
    out = [f"白名单之外的工具 {t}" for t in surface.get("tools", []) if t not in TOOLS]
    out += [f"白名单里的工具 {t} 没有带上" for t in TOOLS if t not in surface.get("tools", [])]
    for k, zh in (("mcp_servers", "工具服务"), ("skills", "技能"), ("slash_commands", "命令")):
        out += [f"{zh} {x}" for x in surface.get(k, [])]
    return out


def read_export(transcript: str) -> dict[str, Any]:
    """程序自己的导出（stream-json 逐行）里报的模型、用量与收尾。只作对照：判定用的数取代理那本账。"""
    models: set[str] = set()
    out: dict[str, Any] = {"models": [], "usage": None, "num_turns": None, "is_error": None, "result": False}
    out["surface"] = None  # 启动事件里程序自己报的：带了哪些工具、工具服务、技能、命令、插件
    for line in transcript.splitlines():
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(ev, dict):
            continue
        if ev.get("type") == "system" and ev.get("subtype") == "init" and out["surface"] is None:
            out["surface"] = {k: _names(ev.get(k)) for k in SURFACE}
        elif ev.get("type") == "assistant":
            said = _dict(ev.get("message")).get("model")
            if isinstance(said, str):
                models.add(said)
        elif ev.get("type") == "result":
            u: dict[str, Any] = _dict(ev.get("usage"))
            out["usage"] = {
                "input": int(u.get("input_tokens") or 0),
                "cached": int(u.get("cache_read_input_tokens") or 0),
                "output": int(u.get("output_tokens") or 0),
            }
            out["num_turns"], out["is_error"], out["result"] = ev.get("num_turns"), bool(ev.get("is_error")), True
            if isinstance(ev.get("modelUsage"), dict):
                models |= {str(k) for k in ev["modelUsage"]}
    out["models"] = sorted(models)
    return out


def tally(calls: list[dict[str, Any]]) -> dict[str, int]:
    """6.2 第 1 条的四个数，从代理那本账里这个题次的逐次调用加出来。"""
    return {
        "input": sum(int(c.get("tokens_in", 0)) for c in calls),
        "cached": sum(int(c.get("tokens_cached", 0)) for c in calls),
        "output": sum(int(c.get("tokens_out", 0)) for c in calls),
        "calls": len(calls),
    }


# ---------- 原形臂 ----------


class Prototype:
    """原形臂。一个实例对着一个端点代理与它的那本账；`run` 一次是一个题次。

    proxy、ledger：模型端点代理与它提交花费的那本账（与本火臂是同一个端点、同一本账）。
    image：装有参照程序的镜像（里面还要有 python3：连通探针用它跑）；program：镜像里的命令。
    stand_in：给了就不起参照程序，起替身（`yuanxing_standin.py`，值是它的脚本）：只在测试里把这条链接通，
    记录带 `stand_in`，不算数。
    external：探针要连的外部地址；宿主的地址由适配自己定（宿主对外的地址、缺省网桥的网关、容器自己推出的网关）。
    """

    def __init__(
        self,
        proxy: EndpointProxy,
        ledger: MeteringLedger,
        image: str,
        root: Path,
        *,
        program: Sequence[str] = ("claude",),
        stand_in: Mapping[str, Any] | None = None,
        external: Sequence[tuple[str, int]] = EXTERNAL,
        transport: str = "",
        pid: str = "yuanxing",
    ):
        if proxy.server is None:
            raise Refused("端点代理还没有起来：原形臂只经它出站")
        self.proxy, self.ledger, self.image, self.pid = proxy, ledger, image, pid
        self.root = Path(root).resolve()
        self.stand_in = None if stand_in is None else dict(stand_in)
        self.program = ["python3", "-I", STANDIN_IN] if stand_in is not None else list(program)
        self.external = [(h, int(p)) for h, p in external]
        need_isolated_gateway()
        port = int(proxy.server.server_address[1])
        mounts = [(PROBE, PROBE_IN)] + ([(STANDIN, STANDIN_IN)] if stand_in is not None else [])
        # 中继的两个端口都指到模型端点代理：工具端点不起，也不给它
        self.launcher = ContainerLauncher(image, port, port, mounts=tuple(mounts), transport=transport)
        self._version = ""
        (self.root / "box").mkdir(parents=True, exist_ok=True)

    def close(self) -> None:
        self.launcher.close()

    def __enter__(self) -> Prototype:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ----- 容器里的三种启动：探针、读版本、参照程序 -----

    def _collect(
        self, argv: list[str], env: dict[str, str], workspace: Path, sink: Path, timeout_s: float
    ) -> int | None:
        """起一轮，把 stdout 收进 sink。返回退出码；超时则终止容器并返回 None。"""
        proc = self.launcher(argv, env, workspace)
        stdout = proc.stdout
        if stdout is None:
            raise Refused("容器的标准输出没有接上：读不回导出")

        def pump() -> None:
            with sink.open("wb") as f:
                for chunk in iter(lambda: stdout.read(65536), b""):
                    f.write(chunk)

        t = threading.Thread(target=pump, daemon=True)
        t.start()
        try:
            rc: int | None = proc.wait(timeout_s)
        except subprocess.TimeoutExpired:
            rc = None
        proc.terminate()
        t.join(10)
        return rc

    def _probe(self, workspace: Path, export: Path, lease: str) -> dict[str, Any]:
        """先于参照程序，在同一张网络上跑探针，再查这张网络本身。不合格就拒跑。"""
        listener = Listener()
        try:
            hosts = [h for h in dict.fromkeys([host_address(), bridge_gateway(), "host.docker.internal"]) if h]
            spec = {
                "relay": [RELAY_ALIAS, PROXY_PORT],
                "external": [list(t) for t in self.external],
                "host": [[h, listener.port] for h in hosts],
                "port": listener.port,
            }
            control = bool(hosts) and reach(hosts[0], listener.port)
            sink = export / "probe.json"
            rc = self._collect(["python3", "-I", PROBE_IN, json.dumps(spec)], {}, workspace, sink, 60)
        finally:
            listener.close()
        net = network_facts(self.launcher.names(lease)["net"])
        if net["gateway_mode"] != "isolated" or not net["internal"]:
            raise Refused(f"这个题次的网络不是「内部网络并且隔离网关」（{net}）：原形臂拒跑，不退回普通的内部网络")
        try:
            got = json.loads(sink.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            got = None
        if rc != 0 or not isinstance(got, dict):
            raise Refused(f"连通探针没跑成（退出码 {rc}；镜像里要有 python3）：隔离没有查过，原形臂拒跑")
        probes = list(got["probes"])
        relay = [p for p in probes if p["kind"] == "relay"]
        if not relay or not all(p["reached"] for p in relay):
            raise Refused("容器里连不上端点中继：网络本身不通，「别处连不上」说明不了隔离，原形臂拒跑")
        open_ = [p["target"] for p in probes if p["kind"] != "relay" and p["reached"]]
        if open_:
            raise Refused(f"容器里连得上不该连的地址 {open_}：原形臂拒跑")
        return {"network": {k: net[k] for k in ("internal", "gateway_mode")}, "probes": probes, "host_control": control}

    def version(self, workspace: Path, export: Path) -> str:
        """参照程序自己报的版本号。每个实例读一次（同一个镜像）。"""
        if not self._version:
            sink = export / "version.txt"
            rc = self._collect([*self.program, "--version"], {"PATH": environment("")["PATH"]}, workspace, sink, 120)
            said = sink.read_text(encoding="utf-8", errors="replace").strip() if sink.exists() else ""
            if rc != 0 or not said:
                raise Refused(f"读不到参照程序的版本号（退出码 {rc}）：版本要记进记录，读不到就不跑")
            self._version = said.splitlines()[0][:200]
        return self._version

    # ----- 一个题次 -----

    def run(
        self,
        question: str,
        snapshot: Path,
        *,
        model: str,
        readback: str = "",
        sampling: Mapping[str, Any] | None = None,
        timeout_s: float = 1800,
        reserve_usd_milli: int = 5000,
    ) -> dict[str, Any]:
        """跑一个题次。输入只有题面与快照的位置；返回这个题次的记录，导出留在 `<root>/<题次号>/`。

        model：登记的模型，写进启动参数。readback：代理那本账里应当读回的模型标识，缺省就是 model
        （上游把别名解析成带日期的标识时，计划里登记的版本标识填在这里）。
        reserve_usd_milli：这个题次的花费上限，由代理在调用之前拒绝。
        条件不具备时抛 Refused（不产生记录）；跑了但没跑成，记录的 status 说是哪一种。"""
        if not model.strip() or not question.strip():
            raise Refused("模型栏与题面都不能空")
        check_sampling(sampling)
        snapshot = Path(snapshot).resolve()
        if not snapshot.is_dir():
            raise Refused(f"快照不是一个目录：{snapshot}")
        if (snapshot / OUT_DIR).exists():
            raise Refused(f"快照里已经有 {OUT_DIR}/：输出目录要是空的，换一个快照或先把它拿掉")
        task = "yx-" + uuid.uuid4().hex[:12]
        box, export = self.root / "box" / task, self.root / task
        workspace, home = box / "workspace", box / "home"
        export.mkdir(parents=True)
        shutil.copytree(snapshot, workspace, symlinks=True)
        (workspace / OUT_DIR).mkdir()
        home.mkdir()
        digest = tree_digest(snapshot)
        clean: dict[str, Any] = {
            "home_empty_at_start": not any(home.iterdir()),
            "out_empty_at_start": not any((workspace / OUT_DIR).iterdir()),
            "workspace_matches_snapshot": tree_digest(workspace, skip=OUT_DIR) == digest,
        }
        token = "yxt-" + uuid.uuid4().hex
        names = self.launcher.names(task)
        text = prompt(question)
        argv = command(self.program, text, model, sampling)
        env = {
            **environment(model, sampling),
            "ANTHROPIC_BASE_URL": self.launcher.proxy_url,
            "ANTHROPIC_API_KEY": token,
            "HOME": str(home),
        }
        if self.stand_in is not None:
            env["PD_STANDIN"] = json.dumps(self.stand_in)
        started = time.monotonic()
        try:
            isolation = self._probe(workspace, export, task)
            version = self.version(workspace, export)
            self.proxy.register_task(token, task, self.pid, reserve_usd_milli)
            try:
                rc = self._collect(argv, env, workspace, export / "transcript.jsonl", timeout_s)
            finally:
                self.proxy.revoke(token)
            seconds = round(time.monotonic() - started, 2)
            answer = workspace / OUT_DIR / OUT_FILE
            said = answer.read_bytes() if answer.is_file() and not answer.is_symlink() else b""
            if said.strip():
                (export / OUT_FILE).write_bytes(said)
            touched = tree_digest(workspace, skip=OUT_DIR) != digest
            for f in box.glob("*"):  # 容器的标准错误（由起容器的那一层落在这里）：留一份在导出里
                if f.is_file():
                    shutil.copy(f, export / "stderr.log")
        except LaunchError as e:
            raise Refused(f"隔离环境起不来：{e}") from e
        finally:
            self.launcher.release(task)
            shutil.rmtree(box, ignore_errors=True)
        clean["left_behind"] = left_behind(names)
        clean["box_removed"] = not box.exists()

        calls = [dict(c) for c in self.ledger.costs if c.get("task_id") == task]
        want = readback or model
        seen = sorted({str(c.get("model")) for c in calls})
        transcript = (export / "transcript.jsonl").read_bytes()
        exported = read_export(transcript.decode("utf-8", "replace"))
        if rc is None:
            status = "timeout"
        elif calls and seen != [want]:
            status = "model_mismatch"
        elif rc != 0 or not calls or exported["is_error"] or not exported["result"]:
            status = "failed"
        elif not said.strip():
            status = "no_answer"
        else:
            status = "ok"
        record = {
            "task": task,
            "status": status,
            "adapter": identity(),
            "program": {"argv0": self.program[0], "version": version, "stand_in": self.stand_in is not None},
            "model": model,
            "readback": want,
            "sampling": dict(sampling or {}),
            "snapshot": digest,
            "question": sha(question),
            "answer": {"file": OUT_FILE, "sha256": sha(said), "bytes": len(said)} if said.strip() else None,
            "calls": [
                {k: c.get(k) for k in ("model", "tokens_in", "tokens_cached", "tokens_out", "usd_milli", "price_table")}
                for c in calls
            ],
            "models_seen": seen,
            "usage": tally(calls),
            "cost_usd_milli": sum(int(c.get("usd_milli", 0)) for c in calls),
            "export": {k: exported[k] for k in ("models", "usage", "num_turns", "is_error")},
            "surface": exported["surface"],
            "stray": stray(exported["surface"]),
            "isolation": isolation,
            "clean": clean,
            "snapshot_touched": touched,
            "exit": rc,
            "seconds": seconds,
            "log_head": sha(transcript),
        }
        (export / "run.json").write_text(json.dumps(record, ensure_ascii=False, indent=1, sort_keys=True), "utf-8")
        return record


# ---------- 冒烟：六条逐条打勾 ----------


def tick(runs: Sequence[Mapping[str, Any]], external_control: bool) -> dict[str, dict[str, Any]]:
    """由两个题次的记录给六条逐条打勾。每一条给出 ok 与没打上勾的理由。"""
    why: dict[str, list[str]] = {c: [] for c in CONDITIONS}
    if len(runs) < 2 or len({r["task"] for r in runs}) < 2:
        why["clean"].append("要有两个题次：「从干净状态开始」要看第二次")
    for r in runs:
        t = r["task"]
        if not r["calls"]:
            why["model"].append(f"{t}：代理那本账里没有这个题次的调用，读回无从谈起")
            why["usage"].append(f"{t}：代理那本账里没有这个题次的调用")
        elif r["models_seen"] != [r["readback"]]:
            why["model"].append(f"{t}：读回的模型标识是 {r['models_seen']}，登记的是 {r['readback']}")
        if any(not isinstance(c.get(k), int) for c in r["calls"] for k in ("tokens_in", "tokens_cached", "tokens_out")):
            why["usage"].append(f"{t}：有调用缺用量")
        if not r["answer"]:
            why["answer"].append(f"{t}：输出文件不在或是空的")
        if r["status"] == "timeout" or r["exit"] != 0:
            why["unattended"].append(f"{t}：没有自己跑完（{r['status']}，退出码 {r['exit']}）")
        iso = r["isolation"]
        if iso["network"] != {"internal": True, "gateway_mode": "isolated"}:
            why["isolated"].append(f"{t}：网络不是内部网络并且隔离网关")
        kinds = {p["kind"] for p in iso["probes"]}
        if not {"relay", "external", "host"} <= kinds:
            why["isolated"].append(f"{t}：探针没有把中继、外部地址、宿主地址三样都连过")
        if any(p["reached"] != (p["kind"] == "relay") for p in iso["probes"]):
            why["isolated"].append(f"{t}：探针结果不对（中继要连得上，其余都要连不上）")
        if not iso["host_control"]:
            why["isolated"].append(f"{t}：宿主自己都连不上那个监听端口，「宿主地址连不上」的对照不成立")
        if r.get("stray") != []:
            why["clean"].append(f"{t}：程序带上了不该带的东西：{r.get('stray')}")
        bad = [k for k, v in r["clean"].items() if (v != []) if k == "left_behind" or v is not True]
        if bad:
            why["clean"].append(f"{t}：{bad}")
    if not external_control:
        why["isolated"].append(
            "宿主自己都连不上那些外部地址，「外部地址连不上」的对照不成立：换一个宿主连得上的外部地址"
        )
    return {c: {"ok": not why[c], "what": CONDITION_ZH[c], "why": why[c]} for c in CONDITIONS}


def smoke(proto: Prototype, question: str, snapshot: Path, *, model: str, **kw: Any) -> dict[str, Any]:
    """跑两个题次，写出冒烟记录（6.4 末条）。条件不具备（Refused）时照样出一份记录，六条都不打勾。"""
    control = any(reach(h, p) for h, p in proto.external)
    runs: list[dict[str, Any]] = []
    refused = ""
    try:
        for _ in range(2):
            runs.append(proto.run(question, snapshot, model=model, **kw))
    except Refused as e:
        refused = str(e)
    if refused:
        conditions = {c: {"ok": False, "what": CONDITION_ZH[c], "why": [f"拒跑：{refused}"]} for c in CONDITIONS}
    else:
        conditions = tick(runs, control)
    return {
        "kind": SMOKE_KIND,
        "adapter": identity(),
        "program": runs[0]["program"] if runs else None,
        "model": model,
        "conditions": conditions,
        "ok": all(c["ok"] for c in conditions.values()),
        "external_control": control,
        "refused": refused,
        "runs": runs,
        "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }


def ready(record: Any) -> list[str]:
    """一份冒烟记录够不够让原形臂进门。返回不够的理由；空表即六条具备。

    登记批次的那一头（`liangju/pici.py`）不 import 评测台，照同样的规矩另核一遍；两边由 tests/ 里的测试对齐。"""
    if not isinstance(record, dict) or record.get("kind") != SMOKE_KIND:
        return ["不是原形适配的冒烟记录"]
    out = []
    conditions: dict[str, Any] = _dict(record.get("conditions"))
    for c in CONDITIONS:
        got = conditions.get(c)
        if not isinstance(got, dict) or got.get("ok") is not True:
            out.append(f"第 {CONDITIONS.index(c) + 1} 条没有打勾：{CONDITION_ZH[c]}")
    program: dict[str, Any] = _dict(record.get("program"))
    if program.get("stand_in") is not False:
        out.append("冒烟用的是替身，不是参照程序本身")
    if not str(program.get("version") or "").strip():
        out.append("没有记参照程序的版本号")
    if (record.get("adapter") or {}).get("id") != identity()["id"]:
        out.append("冒烟用的是另一版适配（那句话或启动方式变过）：要重新冒烟")
    if not str(record.get("model") or "").strip():
        out.append("没有记冒烟用的模型")
    return out


# ---------- 命令 ----------


def _pairs(xs: Sequence[str] | None) -> list[tuple[str, int]]:
    out = []
    for x in xs or []:
        host, _, port = x.rpartition(":")
        out.append((host, int(port)))
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m paoding_eval.yuanxing", description="原形适配：冒烟与单个题次")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("version", help="这一版适配的标识")
    for name in ("smoke", "run"):
        p = sub.add_parser(name)
        p.add_argument("--image", required=True, help="装有参照程序的镜像（替身用 python:3.12-slim）")
        p.add_argument("--model", required=True)
        p.add_argument("--readback", default="", help="应当读回的模型标识，缺省同 --model")
        p.add_argument("--snapshot", required=True)
        p.add_argument("--question-file", required=True)
        p.add_argument("--out", required=True, help="smoke：冒烟记录文件；run：存放导出的目录")
        p.add_argument("--upstream", default="", help="上游地址；给了 --stand-in 时不用")
        p.add_argument("--key-env", default="", help="放真实密钥的环境变量名（密钥只进代理进程）")
        p.add_argument("--program", default="claude")
        p.add_argument("--stand-in", action="store_true", help="用替身与假上游把链接通；记录不算数")
        p.add_argument("--external", action="append", help="探针连的外部地址 主机:端口，可多给")
        p.add_argument("--timeout-s", type=float, default=1800)
        p.add_argument("--cap-usd-milli", type=int, default=5000, help="每个题次的花费上限（毫美元）")
        p.add_argument("--transport", default="")
    a = ap.parse_args(argv)
    if a.cmd == "version":
        print(json.dumps(identity(), ensure_ascii=False, sort_keys=True))
        return 0

    question = Path(a.question_file).read_text(encoding="utf-8")
    ledger = MeteringLedger()
    fake = FakeUpstream(model=a.readback or a.model) if a.stand_in else None
    ring = KeyRing({"default": a.key_env})
    try:
        if fake is not None:
            ring.set("default", "fake-key", source="fake")
        elif not a.upstream or not os.environ.get(a.key_env or ""):
            print("要给 --upstream 与 --key-env（并且那个环境变量里有密钥），或者给 --stand-in", file=sys.stderr)
            return 2
        else:
            ring.set("default", os.environ[a.key_env], source="env")
        cfg = ProxyConfig(upstream=fake.url if fake else a.upstream, api_key="", adapter_token="eval", keyring=ring)
        proxy = EndpointProxy(cfg, PriceTable.load(PRICES), ledger)
        proxy.serve()
    except BaseException:
        if fake is not None:
            fake.close()
        raise
    out = Path(a.out)
    root = out if a.cmd == "run" else out.parent / (out.stem + ".runs")
    kw = {"model": a.model, "readback": a.readback, "timeout_s": a.timeout_s, "reserve_usd_milli": a.cap_usd_milli}
    try:
        with Prototype(
            proxy,
            ledger,
            a.image,
            root,
            program=[a.program],
            stand_in={} if a.stand_in else None,
            external=_pairs(a.external) or EXTERNAL,
            transport=a.transport,
        ) as proto:
            if a.cmd == "run":
                rec = proto.run(question, Path(a.snapshot), **kw)
                print(f"{rec['task']}：{rec['status']}，{rec['usage']['calls']} 次调用，{rec['cost_usd_milli']} 毫美元")
                return 0 if rec["status"] == "ok" else 1
            record = smoke(proto, question, Path(a.snapshot), **kw)
    except Refused as e:
        print(f"拒跑：{e}", file=sys.stderr)
        return 2
    finally:
        proxy.close()
        if fake is not None:
            fake.close()
    out.write_text(json.dumps(record, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
    for i, c in enumerate(CONDITIONS, 1):
        got = record["conditions"][c]
        print(f"[{'x' if got['ok'] else ' '}] {i}. {got['what']}" + "".join(f"\n      {w}" for w in got["why"]))
    lacks = ready(record)
    print("六条具备。" if not lacks else "还不能进门：\n" + "\n".join(f"  - {x}" for x in lacks))
    return 0 if not lacks else 1


if __name__ == "__main__":
    sys.exit(main())
