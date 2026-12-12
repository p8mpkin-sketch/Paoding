"""会话运行器（§3.4.2 的五件职责、3.4.4 的容错三级与心跳）。

状态机：leased → preparing → running → collecting → released；
异常出口：expired（Adapter 自身死掉，由哮天犬回收）、killed(budget)、failed(原因)。

1. 渲染任务包并留档（authored，producer.session = 租约 id）。
2. 起停 CLI，读事件流：只用于存档与存活判断，不从中解析结论。
3. 托管三个代理工具（ToolHost 挂到工具端点）。
4. 续租：进程存活且事件流 stall_s 内有新事件，每 renew_s 续一次；否则终止，failed(stalled)。
5. 收尾：从未 submit 过 → 追加一轮收尾（--resume）；仍无 → failed(no_output)。保存会话记录，释放租约。
"""

from __future__ import annotations

import contextlib
import errno
import json
import logging
import os
import re
import secrets
import shutil
import signal
import subprocess
import threading
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import IO, Any

from paoding_executor.contract import (
    TASK_LIMITS,
    WAIT_MAX_S,
    WAIT_S,
    ExecSpec,
    Limits,
    SandboxPort,
    ScopeError,
    compile_spec,
)
from paoding_fenjue.contract import View, fire, for_problem, params
from paoding_graph.contract import MAX_BLOB, Actor, BlobPort, GraphPort, GraphReader, TokenIssuer, spawns, wall_used_ms

from . import activity as act
from . import backend as be
from . import carry as cy
from . import creds, pool, tunshi
from . import focusbox as fb
from .autopilot import Params as AutoParams
from .mcp import ToolEndpoint
from .package import MEDIA_TYPE, Rendered, render, surface
from .proxy import EndpointProxy
from .situation import VENV, Situation, lease_spent, plan_counts, todo_unhanded
from .telemetry import OFF as NO_TELEMETRY
from .telemetry import Telemetry
from .tools import POOL_WRAP, EnvPort, KnowledgePort, Own, Session, ToolHost, solve_reach, tool_order

LOG = logging.getLogger("adapter")

# 容器命令行的子命令 → 给人看的“哪一步”。原因里只写这个，不写整条命令（里面有工作区在本机的路径）。
_STEP = {
    ("network", "create"): "建网络",
    ("network", "connect"): "接网络",
    ("network", "rm"): "删网络",
    ("run",): "建容器并启动",
    ("inspect",): "查询容器",
    ("ps",): "列容器",
    ("rm",): "删容器",
    ("exec",): "在容器里执行",
    ("logs",): "读闸门记录",
}
# 容器命令失败时的错误类别：只从它的报错里认几种，原文不落盘（里面可能有路径）。
# 以换行结尾的写法只在一行的末尾认（“: not found\n”：有的容器服务在镜像不存在时，报错就以这几个字收尾）。
_KINDS = (
    (
        ("no such image", "pull access denied", "manifest unknown", "not found: manifest", ": not found\n"),
        "镜像不存在或拉不到",
    ),
    (("cannot connect to the docker daemon", "is the docker daemon running", "connection refused"), "连不上容器服务"),
    (("no space left",), "磁盘满了"),
    (("permission denied",), "没有权限"),
    (("already in use", "already exists"), "名字已被占用"),
)


def _step(cmd: Any) -> str:
    args = [str(a) for a in cmd[1:3]] if isinstance(cmd, list | tuple) else []
    return _STEP.get(tuple(args[:2])) or _STEP.get(tuple(args[:1])) or "容器命令"


def image_of(env: Mapping[str, Any], bases: Mapping[str, Any]) -> str:
    """这道题的执行环境起哪个镜像（17 §6.3，变更表 006 第十七节）。开题时记下了镜像摘要的（baseline_ref 写成
    <基础规格名>@sha256:<摘要>），起的就是那一版：登记的名字（例如 paoding-full:1）后来指向新建的一版，这道题不跟着换。
    没有记摘要的（basic@1 等旧写法）按组装配置的 bases 映射，没有登记的按原名用。"""
    name, at, digest = str(env.get("baseline_ref", "")).partition("@")
    if at and name == env["base"] and DIGEST.fullmatch(digest):
        return digest
    return str(bases.get(env["base"], env["base"]))


def broad_first_of(gf: View, pid: str) -> dict[str, Any] | None:
    """这道题开题时那一版编排（功法 H2 的 h2.sinan）里先广后深开着时的参数（19 YH5）；关着（缺省）、
    开在没有这一项的旧版本下、或 H2 上不是 h2.sinan：None。"""
    try:
        bf = gf.params("H2", "h2.sinan", pid).get("broad_first")
    except KeyError:
        return None
    return dict(bf) if isinstance(bf, dict) and bf.get("on") is True else None


def focus_box_of(gf: View, pid: str) -> dict[str, Any] | None:
    """这道题开题时那一版编排（功法 H2 的 h2.sinan）里按题限时开着时的参数（焚决 25：`broad_first.serial`，
    h2.sinan@6 起；与先广后深的 `on` 无关）；关着（缺省）、旧版本、或 H2 上不是 h2.sinan：None。"""
    try:
        bf = gf.params("H2", "h2.sinan", pid).get("broad_first")
    except KeyError:
        return None
    return dict(bf) if isinstance(bf, dict) and bf.get("serial") is True else None


def parallel_of(gf: View, pid: str) -> dict[str, Any] | None:
    """这道题开题时那一版编排（功法 H2 的 h2.sinan）里多题并行开着时的参数（焚决 26 QY6：`parallel.on`，
    h2.sinan@7 起），带上 keep_verify（钱池要不要给复核留钱，与司南同一个判断）；关着、旧版本、或 H2 上不是
    h2.sinan：None。"""
    try:
        h2 = gf.params("H2", "h2.sinan", pid)
    except KeyError:
        return None
    par = pool.Params.of(h2)
    if par is None:
        return None
    return {
        "max": par.max,
        "lead_milli": par.lead_milli,
        "share_cap": par.share_cap,
        "probe": par.probe,
        "wrap_at": par.wrap_at,
        "keep_verify": bool(h2.get("keep_verify_share")),
    }


def focus_params(gf: View) -> dict[str, Any]:
    """认工作对象的参数（`focus_strip`，24 的那一条规则，两边共用）：功法里有 h4.carry 就取它的（开没开都取），
    没有或那一版还没有这一项，取包里此刻的 h4.carry 清单。"""
    try:
        p = dict(gf.params("H4", cy.FIRE))
    except KeyError:
        p = {}
    return p if "focus_strip" in p else dict(fire(cy.FIRE)["params"])


def image_label(env: Mapping[str, Any], image: str) -> str:
    """处境里怎么称呼这个镜像：按摘要起的写基础规格名与摘要的前 12 位（全文在 env status 里），别的写镜像名。"""
    return f"{env['base']}@{image[:19]}" if DIGEST.fullmatch(image) else image


def launch_fault(e: BaseException) -> str:
    """起执行容器失败的原因，洗过再给人看：只有哪一步、等了多久、错误类别。

    不带整条容器命令，不带任何本机路径，也不带异常的原文（超时异常的文字里就是整条命令）。"""
    if isinstance(e, subprocess.TimeoutExpired):
        return f"{_step(e.cmd)}超时（等了 {int(e.timeout)} 秒）"
    if isinstance(e, subprocess.CalledProcessError):
        said = e.stderr.decode("utf-8", "replace") if isinstance(e.stderr, bytes) else str(e.stderr or "")
        said = said.lower().rstrip() + "\n"
        kind = next((zh for keys, zh in _KINDS if any(k in said for k in keys)), "")
        return f"{_step(e.cmd)}失败（退出码 {e.returncode}{'，' + kind if kind else ''}）"
    if isinstance(e, OSError):
        code = errno.errorcode.get(e.errno or 0, "")
        zh = {"ENOSPC": "磁盘满了", "ENOENT": "文件或命令不存在", "EACCES": "没有权限", "EROFS": "只读文件系统"}.get(
            code
        )
        return f"{zh or '磁盘或文件错误'}（{code or type(e).__name__}）"
    return f"未归类的错误（{type(e).__name__}）"


CLI_STDERR = "cli.stderr.log"  # 会话目录里：CLI 的 stderr（两轮追加写）。CLI 出错时只在这里留话


def stderr_file(cwd: Path) -> IO[bytes]:
    """CLI 的 stderr 落到会话目录（cwd 是工作区，它的上一级）。调用方把返回的文件交给 Popen 后自己关掉。"""
    return open(cwd.parent / CLI_STDERR, "ab")  # noqa: SIM115  交给子进程后由调用方关


TTL_S = 120
STALL_GRACE_S = 10  # 停滞中断之后这么久还不退就终止
CARRY_SETTLE_S = 1.0  # 接续兜底的中断点：工具不在途、结果都记下了，事件流还要静这么久（焚决 22 第 5.7 节）
CARRY_WAIT_S = 60.0  # 该换窗了却既没等到这一轮结束、也没拦到工具调用：等这么久才走兜底的中断点
CARRY_CUT_GRACE_S = 5.0  # 工具端拦着一次调用、已经打断了 CLI：这么久还不退就终止它（新窗口不续旧会话，终止无妨）
# CLI 流式吐思考时每一小段发一条的进度事件（type=system）：一条两百来字节，有用的只有估计的 token 数。长会话里它能占
# 会话记录的绝大部分，一场几个小时、思考多的会话因此超过 Blob 上限、登记不进去。读线程照样拿它刷新“最后有输出”的时刻
# （停滞判断与接续的静默窗口不变），但不收进 events；会话记录里只留每种的条数（progress 一栏）
PROGRESS_SUBTYPES = frozenset({"thinking_tokens"})
STALL_ROUNDS = 3  # 做完模型：连续这么多次停滞（一次请求过了停滞门槛没有任何输出）才按故障结束（17 §4.4）
OUTCOME = {"found": "done", "nothing": "nothing", "unsolved": "nothing", "failed": "failed"}
# 环境故障收场因由（焚决 21 BJ7 §4）：释放租约时如实填进 release.body.cause，归队算冷却时据它分「坏环境」与「真卡题」。
# 取值要落在内核 reducer.lease.CAUSE_KINDS 白名单里；这里只填执行容器/环境起不来这一种，流断在 CLI 子进程内重试、
# 不透到释放这层，过期租约由哮天犬按 watchdog 处理（不算坏环境），都不在这里填。
CAUSE_LAUNCH = "launch_fault"
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")


_LEDGER = params("H6", "h6.activity-ledger")  # 观察面上那团入账的火（炼档 001）


@dataclass
class AdapterConfig:
    root: Path  # 每个会话一个子目录：workspace/ 与会话文件
    adapter_id: str = "ad1"
    renew_s: float = 60.0
    stall_s: float = 600.0
    max_turns: int = 100  # 真实测试：40 回合不够“探索+提取+验证+提交”全流程
    binding: be.CliBinding = field(default_factory=be.CliBinding)
    extra_env: dict[str, Any] = field(default_factory=dict)  # 只供假 CLI 的脚本路径等测试用途
    judges_cfg: dict[str, Any] = field(default_factory=dict)
    # Problem.env.base（基础规格名）→ 镜像；没有登记的按原名用。开题时记下了镜像摘要的题起那一版，不查这里（image_of）
    bases: dict[str, Any] = field(default_factory=dict)
    env_for: Callable[[Mapping[str, Any]], dict[str, Any]] | None = (
        None  # 按租约追加 CLI 进程的环境变量（假 CLI 按角色取脚本）
    )
    # 运行时扩权开没开（设置层 grants.runtime，组装根给出读当前 Config 的函数）；开着才给会话 request_access 工具
    grants_runtime: Callable[[], bool] | None = None
    # 热加闸门（设计 §12.2 的退路）：关掉时批下来的规则不进在跑的沙箱，等下一个租约起沙箱时生效
    grants_hot: bool = True
    # 批了就开（体质修炼 006-9）：做完模型的题上，求解与复核会话编入授权范围里没撤销的全部规则，不看风险标注。
    # 缺省关：按租约的沙箱走闸门，闸门只连得上本机的题目容器，别的目标编进去沙箱就起不来。
    # 组装根在把做完模型的题接到任务级环境（出口网关）的那一份打开
    approved_open: bool = False
    # 模型档案解析（宪章 03 §3.2）：(角色, 任务的 prefs.model) → 档案 {model, endpoint, key_slot}，或 None 用缺省。
    # 会话开起时解析一次，中途不变；组装根给出读设置存储的函数
    resolve_model: Callable[[str, str | None], Mapping[str, Any] | None] | None = None
    # 查资料的端口（资料库第二期）：任务有可查的资料时给会话 kb_search / kb_read；组装根接上书库
    knowledge: KnowledgePort | None = None
    # 活动入账（焚决首炼“可回放的实时性”，炼档 001）：哪些席位的会话把活动分段登记进事件账。
    # 缺省只有开放道的 solve；严格道缺省不入账，事件日志与今天逐字节相同。
    # 缺省值取功法 H6 上 h6.activity-ledger 的清单；散火（指回 h6.activity）即 ledger_roles=()。
    ledger_roles: tuple[str, ...] = field(default_factory=lambda: tuple(_LEDGER["ledger_roles"]))
    anchor_interval_s: float = float(_LEDGER["anchor_interval_s"])  # 两次入账至多隔这么久（cz 2026-11-20 定）
    anchor_cap: int = int(_LEDGER["anchor_cap"])  # 每题因入账新增的事件上限（cz 2026-11-20 定）；到了只在轮末与收尾入账
    # 驱动程序（焚决 13 §3）：会话形态写了 driver 的席位，跑的不是 CLI 而是这里登记的程序（接受与 CLI 同一组参数）。
    # 没登记的按宿主子进程起包内的那一份（be.driver_program）；模型容器里的路径由组装根给
    drivers: dict[str, list[str]] = field(default_factory=dict)
    # 方案分析的参数（题号 → 榜、火位锁、痛点、金丝雀、各档位的模型与单价、等人批的时限）：组装根从设置层给
    analysis: Callable[[str], Mapping[str, Any]] | None = None
    # 分析工作区的导出目录：每轮结束把 <工作区>/analysis 镜像到 <这里>/<题号>/，界面的读端点从那里读
    analysis_export: Path | None = None
    # 任务级执行环境（执行模型重做 17 §6）：给了它，做完模型的题（Problem.exec_model = continuous）上的求解会话
    # 不再按租约起执行容器，而是用这道题自己的那一个环境：一道题一个工作区（<root>/tasks/<题号>/workspace），
    # 换会话不换环境；出站经出口网关，档位是“包源”，授权范围里人写的端口段与整台主机也编进去；工具面多
    # jobs、env、ask_human（功法 h3.base@3）。缺省不给：组装根在打开做完模型的那一份里接上
    task_envs: EnvPort | None = None
    # 包源表（设置层 net.packages，缺即内置的那一张）：组装根给出读当前设置的函数。只编给任务级环境
    packages: Callable[[], Sequence[str]] | None = None
    env_limits: Limits = TASK_LIMITS  # 任务级环境的资源上限（17 §6.5；宿主不够时执行层取一半并照实说）
    # 做完模型的求解会话（h1.solo@3）告诉智能体的几样，与执行同源（17 §5.3）：
    soft_line: float = 0.9  # 哮天犬叫会话收尾的那条线（组装根给 watchdog 的 SOFT_LINE）
    # 镜像的一句话清单（处境里写）：实际起的那个镜像 → 一句话。组装根从镜像自己带的清单文件里读（变更表 006 第十七节），
    # 起的是哪一版，智能体读到的就是哪一版的；不给即不写
    image_note: Callable[[str], str] | None = None
    wall_clock: Callable[[], int] = field(default=lambda: int(time.time() * 1000))  # 毫秒；与事件账的 ts 同一把钟
    telemetry: Telemetry | None = None  # 运行流水（19 YH12）：工具调用、会话起止的元数据；不给即不记
    # 事件账的读口：(题号, 序号) → 这道题上序号大于它的事件。接续的各记各的账（h4.carry 的 per_worker，焚决 24
    # 第 5.8 节）从登记事件的幂等键读每条命令是哪条租约跑的。不给即不分（整道题一本账，与没有那个参数时一样）
    events: Callable[[str, int], Iterable[Mapping[str, Any]]] | None = None


@dataclass
class SessionRecord:
    lease_id: str
    status: str = "leased"
    events: list[Any] = field(default_factory=list)
    rounds: int = 0
    exit_codes: list[Any] = field(default_factory=list)
    package_ref: str | None = None
    transcript_ref: str | None = None
    release: dict[str, Any] | None = None
    model: str = ""  # 这个会话实际用的模型 id（按任务的模型档案解析，AC6.1）
    model_profile: str | None = None
    tool_calls: int | None = None  # 这个会话调了几次工具（司南的故障退避看它是不是一次都没调）；没起来的是 0
    tools_missing: list[str] | None = None  # 提示词说有、CLI 起来时报的工具清单里却没有的（见 _round）
    # 会话结束时的结局（运行流水的 session end 一条用，19 YH12）：花费与请求数取端点代理的量，交付与写回取会话
    usd_milli: int | None = None
    requests: int | None = None
    delivered: str | None = None
    written: str | None = None
    asked_wait: bool = False
    gate_refusals: dict[str, int] = field(default_factory=dict)
    carries: list[str] = field(
        default_factory=list
    )  # 接续（焚决 24）：每次登记的接续包，按序（新起的会话接上时的那份也在）
    progress: dict[str, int] = field(default_factory=dict)  # 没收进 events 的进度事件，按 subtype 计条数


def local_launcher(argv: list[str], env: dict[str, Any], cwd: Path) -> subprocess.Popen[Any]:
    """宿主机子进程：只给假 CLI 的测试台与空配置的组装根用。真实后端走 container.py 的 ContainerLauncher。

    launcher 的约定：调用返回与 Popen 同形的对象（stdout、poll、wait）。它还可以带三样可选的东西，
    会话运行器有就用：属性 proxy_url 与 mcp_base（CLI 所在位置看到的端点代理与工具端点地址，缺省即本机回环上的
    真实地址）；方法 release(lease_id)（会话结束时收回它为这个会话建的东西）。返回的对象可以带
    interrupt() 与 terminate()，缺省用进程组信号。"""
    with stderr_file(cwd) as err:
        return subprocess.Popen(
            argv,
            env=env,
            cwd=cwd,
            stdout=subprocess.PIPE,
            stderr=err,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )


class SessionRunner:
    def __init__(
        self,
        cfg: AdapterConfig,
        graph: GraphPort,
        reader: GraphReader,
        blobs: BlobPort,
        issuer: TokenIssuer,
        proxy: EndpointProxy,
        endpoint: ToolEndpoint,
        executor: SandboxPort | None = None,
        launcher: Callable[[list[Any], dict[str, Any], Path], subprocess.Popen[Any]] = local_launcher,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.cfg, self.graph, self.reader, self.blobs = cfg, graph, reader, blobs
        self.issuer, self.proxy, self.endpoint, self.executor = issuer, proxy, endpoint, executor
        self.launcher, self.clock = launcher, clock
        self.live: dict[str, dict[str, Any]] = {}  # 在途会话：哮天犬经 soft_line / kill 操作它们
        self._heard: set[int] = set()  # 已经在听的运行流水（接续的触发读 turn 行，焚决 22 第 5 节）

    # ---------- 哮天犬的两个动作（watchdog.contract.TaskControl，结构化实现） ----------

    def soft_line(self, lease_id: str) -> None:
        """越过软线：SIGINT 结束当前回合，运行器随后以 --resume 追加一轮收尾。"""
        lv = self.live.get(lease_id)
        if lv is None or lv["closing"]:
            return
        lv["closing"] = True
        lv["interrupted"] = True  # 续接时先说清是引擎打断的（be.INTERRUPTED_NOTE）
        _signal(lv.get("proc"), signal.SIGINT)

    def kill(self, lease_id: str, reason: str) -> None:
        """越过硬顶、题预算耗尽、墙钟用尽或租约已过期：终止进程树，销毁执行容器。"""
        lv = self.live.get(lease_id)
        if lv is None:
            return
        lv["killed"] = reason
        if lv.get("proc") is not None:
            _terminate(lv["proc"])
        if lv.get("sandbox_id") and self.executor is not None:
            self.executor.destroy(lv["sandbox_id"])

    def run(
        self,
        pid: str,
        lease_id: str,
        *,
        statement: str,
        kits: list[Any] | None = None,
        focus: dict[str, Any] | None = None,
        sandbox_id: str | None = None,
    ) -> SessionRecord:
        """跑一个会话到结束、释放租约。前后各记一条运行流水（19 YH12）：开始；结束时把运行器的状态、释放的结局、
        CLI 最后一轮自报的结束方式与退出码、轮数、工具次数、耗时、花费、交付或写回的结局合成一条。"""
        tel = self.cfg.telemetry or NO_TELEMETRY
        lease = self.reader.state["leases"][lease_id]
        who = {"lease": lease_id, "role": lease["kind"], "target": lease.get("target")}
        tel.emit(pid, "session", event="start", **who)
        began = time.monotonic()
        rec: SessionRecord | None = None
        try:
            rec = self._run(pid, lease_id, statement=statement, kits=kits, focus=focus, sandbox_id=sandbox_id)
            return rec
        finally:
            ms = int((time.monotonic() - began) * 1000)
            if rec is None:  # 穿出来的缺陷：司南按 crashed 收回
                tel.emit(pid, "session", event="end", status="crashed", ms=ms, **who)
            else:
                tel.emit(pid, "session", event="end", ms=ms, **who, **_ending(rec))

    def _run(
        self,
        pid: str,
        lease_id: str,
        *,
        statement: str,
        kits: list[Any] | None,
        focus: dict[str, Any] | None,
        sandbox_id: str | None,
    ) -> SessionRecord:
        rec = SessionRecord(lease_id, "preparing")
        lease = self.reader.state["leases"][lease_id]
        role = lease["kind"]
        actor: Actor = {"kind": "adapter", "id": self.cfg.adapter_id, "session": lease_id, "role": role}
        token = self.issuer.issue(actor)
        task_token = "pdt-" + secrets.token_urlsafe(24)
        sdir = self.cfg.root / lease_id
        ws = sdir / "workspace"
        # 功法取这道题开题时记下的那一版（FJ6）：散火、换火之后，在跑的题照旧按原版本跑完
        gf = for_problem(self.reader.state["problems"].get(pid))
        tenv = self._task_env(pid, role, gf)
        sub = self._sub_of(pid, lease) if tenv else None  # 子任务（体质修炼 011）：主循环交给它的那一项
        if tenv:  # 做完模型：工作区按题，会话目录里的 workspace 指向它（模型容器与启动器照旧按会话目录认租约）
            sdir.mkdir(parents=True, exist_ok=True)
            self._task_ws(pid).mkdir(parents=True, exist_ok=True)
            if sub is not None:  # 子任务在同一个工作区里有自己的目录：exec 缺省在这里跑
                (self._task_ws(pid) / "sub" / str(sub["item"])).mkdir(parents=True, exist_ok=True)
            if not ws.is_symlink():
                ws.symlink_to(self._task_ws(pid), target_is_directory=True)
        else:
            ws.mkdir(parents=True, exist_ok=True)
        (sdir / "home").mkdir(exist_ok=True)
        # 会话形态（功法 H1 的清单，paoding_fenjue）：带哪些工具、要不要接力、以什么收尾。
        # 独行（开放道，open-lane §3.2）一个会话做到底，交付即结束，接力时拷上一个会话的工作区；三段式写论断、交判官
        # 做完模型的形态（h1.solo@3 的 continuous）：提示词、原地续接、没有轮数上限。只在任务级环境上用
        cont = tenv and isinstance(gf.form(role, pid).get("continuous"), dict)
        kb = self.cfg.knowledge
        grants = self.cfg.grants_runtime
        shape, tools = surface(
            gf,
            role,
            pid,
            task_env=tenv,
            sub=sub is not None,
            grants=lambda: bool(grants and grants()),
            kb=lambda: kb is not None and kb.available(pid),
        )
        if shape["relay"] and not tenv:  # 任务级环境：工作区本来就是这道题的那一个，不拷
            self._relay(pid, lease_id, ws, shape["relay"])
        # 接续（h4.carry，缺省关；焚决 24）：做完模型那一层的会话才有
        carry = cy.params_of(gf) if cont else None
        driver: str | None = shape.get("driver")  # 固定流程的驱动程序代替 CLI（方案分析，焚决 13 §3）
        boxed = "exec" in tools or bool(shape.get("sandbox"))  # 形态可以要沙箱而不给模型 exec（宿主工具自己用）
        owned = None  # 本会话自己起的执行容器：会话结束即销毁（3.5.5 的 3）
        no_box = ""  # 执行容器起不来的原因（执行层编不了这道题的授权，例如范围里有它连不了的外部主机）
        env_up: tuple[ExecSpec, dict[str, Any]] | None = None  # 编给任务级环境的规格与 ensure 的返回（处境要用）
        if tenv:
            try:
                sandbox_id, spec_up, info_up = self._ensure_env(pid, lease)
                env_up = (spec_up, info_up)
            except Exception as e:  # noqa: BLE001  编不了授权或起不来：按失败释放，司南按故障退避再派（h2.sinan@3）
                why = f"执行环境起不来：{e if isinstance(e, ScopeError) else launch_fault(e)}"
                LOG.warning("会话 %s 的%s", lease_id, why)
                cause = None if isinstance(e, ScopeError) else CAUSE_LAUNCH  # 授权编不了算真卡题，起不来才算坏环境
                try:
                    return self._fail(rec, token, pid, lease_id, why, cause)
                finally:
                    self.issuer.revoke(token)
        elif boxed and sandbox_id is None and hasattr(self.executor, "launch"):
            try:
                sandbox_id = owned = self._launch_sandbox(pid, lease, ws)
            except ScopeError as e:
                LOG.warning("会话 %s 的执行容器起不来：%s", lease_id, e)
                if not driver:  # 模型要 exec 才能干活：照实按失败释放租约，不让它悬到过期
                    try:
                        return self._fail(rec, token, pid, lease_id, f"执行容器起不来：{e}")
                    finally:
                        self.issuer.revoke(token)
                no_box = str(e)  # 驱动程序的会话：沙箱只给宿主工具抓材料用，没有也照常跑，抓取时如实说明
            except Exception as e:  # noqa: BLE001  环境故障（容器命令超时或失败、磁盘错误……）：不是“授权编不了”
                # 这一步在会话的兜底、在途登记之前：不接住的话异常穿出 run()，租约没人释放、悬到过期，也没有原因。
                # 模型会话与驱动程序的会话一样按失败释放（容器服务出了故障，不是这道题不需要沙箱）。
                why = f"执行容器起不来：{launch_fault(e)}"
                LOG.warning("会话 %s 的%s", lease_id, why)
                try:
                    return self._fail(rec, token, pid, lease_id, why, CAUSE_LAUNCH)
                finally:
                    self.issuer.revoke(token)
        s = Session(pid, lease_id, role, token, ws, tools, sandbox_id if (boxed or tenv) else None)
        s.no_box = no_box
        s.task_env = tenv
        s.sub = sub
        an = tunshi.Analysis(shape["ref"], self.cfg.analysis or (lambda _pid: {})) if driver else None
        max_turns = 0 if cont else int(shape.get("max_turns") or self.cfg.max_turns)  # 做完模型没有轮数上限
        sit = self._situation(pid, lease, env_up, tools, sub) if cont and env_up is not None else None
        s.kb_cite = shape["kb_cite"]
        s.tool_order = tool_order(gf)
        s.secrets = creds.found(statement)  # 原话里的凭据：写进扩权申请与交付之前逐字遮盖（creds.py）
        s.carry_anchored = bool(carry.get("anchored", True)) if carry is not None else True
        s.carry_p = carry  # 开着才有；到线之后在工具端拦要用它（还要接了运行流水，见下面 carry_lines）
        if carry is not None and carry.get("per_worker"):  # 各记各的账（焚决 24 第 5.8 节）：这个会话只看自己这一方的
            if self.cfg.events is not None:
                s.own = Own(lease_id, pid, self.cfg.events)
            else:
                LOG.warning("会话 %s：功法要各记各的账，但没接事件账的读口，这个会话照整道题一本账看", lease_id)
        s.focus_p = focus_params(gf) if sit is not None and sit.focus_box else None  # 按题限时开着才要（焚决 25）
        host = ToolHost(
            s,
            self.graph,
            self.reader,
            self.blobs,
            self.executor,
            access=lambda: self.reconcile(lease_id),
            knowledge=kb if "kb_search" in tools else None,
            analysis=an,
            approved_open=self.cfg.approved_open or tenv,
            envs=self.cfg.task_envs if tenv else None,
            situation=sit,
            wall_clock=self.cfg.wall_clock,
            on_reserve=lambda r: self.proxy.resize(task_token, r),
            on_call=lambda name, out, ms, meta: _tool_rows(
                self.cfg.telemetry or NO_TELEMETRY, pid, lease_id, name if name in tools else "?", out, ms, meta
            ),
        )
        url = self.endpoint.mount(host)
        log = act.ActivityLog(sdir, s.secrets, lease_id)  # 实时活动（工作台轮询 activity()；原话里的凭据先遮盖）
        lv = self.live[lease_id] = {
            "proc": None,
            "closing": False,
            "killed": None,
            # 任务级环境不归会话：叫停、终止只结束会话，环境留到关题（17 §6.1）
            "sandbox_id": None if tenv else s.sandbox_id,
            "task_env": tenv,
            "unbounded": bool(cont),  # 做完模型：没有轮数上限；停滞时中断并续接，工具在途时不计时（17 §4.4）
            "host": host,
            "ws": ws,
            "env": {**self.cfg.extra_env, **(self.cfg.env_for(lease) if self.cfg.env_for else {})},
            "activity": log,
            "started": time.time(),
            "task_token": task_token,
            "rec": rec,
            "role": role,
            # 入账与否：部署的开关（散火即 ledger_roles=()），再看这道题在 H6 上是否分在常设留出（F5，留出的是
            # #115 原样的 h6.activity，不入账）
            "ledger": self._ledgered(pid, role, gf),
            "ledgered": self._ledgered(pid, role, gf),
            "anchor_at": self.clock(),
            "anchor_lock": threading.Lock(),
            "carry": None,  # 接续开着且接了运行流水时的状态（见下面 LaunchPlan 之后）
        }
        try:
            limits = {
                "budget": lease["reserve"],
                "max_turns": max_turns,
                "ops_quota": {"facts": 20, "intents": 8},
                "tools": list(tools),
            }

            def pack() -> Rendered:  # 任务包：开起时一次，每次接续按此刻的账再渲染一次（新窗口的稳定前缀照旧）
                return render(
                    self.reader.state,
                    pid,
                    lease,
                    statement=statement,
                    judges_cfg=self.cfg.judges_cfg,
                    budget=self.reader.budget(pid),
                    kits=kits,
                    focus=focus,
                    limits=limits,
                    continuous=bool(cont),
                    situation=sit,
                    sub=sub,
                )

            pkg = pack()
            rec.package_ref = self._register(token, pid, f"package:{lease_id}", pkg.as_bytes(), MEDIA_TYPE)
            first_user, start_ref = pkg.user, rec.package_ref
            if carry is not None:
                # 新起的会话接上（焚决 24 第 5.3 节；17 §8.4）：这道题的账里已经有笔记或跑过的命令（上一个会话被收了、
                # 崩了、或这是追问之后的一轮），开局就把同一份投影给它，不用它从工作区里猜上一个做到了哪
                carried, text = self._project("start", 0, pid, s, ws, [], carry)
                if carried["notes"] or carried["calls"]:
                    first_user = f"{pkg.user}\n{text}\n{carry['resume']}\n"
                    mode = "notes" if carried["notes"] else "mechanical"
                    body = cy.package(
                        n=0,
                        lease=lease_id,
                        mode=mode,
                        kind="start",
                        tokens=0,
                        trigger=0,
                        carried=carried,
                        system=pkg.system,
                        user=first_user,
                    )
                    start_ref = self._register(
                        token, pid, f"carry:{lease_id}:0", cy.as_bytes(body), cy.MEDIA_TYPE, [rec.package_ref]
                    )
                    rec.carries.append(start_ref)
                    (self.cfg.telemetry or NO_TELEMETRY).emit(
                        pid,
                        "session",
                        event="carry",
                        lease=lease_id,
                        role=role,
                        status=mode,
                        trigger="start",
                        landing=int(carried["chars"]),
                    )
            (sdir / "system.md").write_text(pkg.system, encoding="utf-8")
            # CLI 在模型容器里时，它看到的端点是内部网络上的中继，不是本机回环
            seen_url = url.replace(
                self.endpoint.base, getattr(self.launcher, "mcp_base", None) or self.endpoint.base, 1
            )
            (sdir / "mcp.json").write_text(be.mcp_config(seen_url), encoding="utf-8")
            prof = self._model(pid, role)
            rec.model = str(prof.get("model") or self.cfg.binding.model)
            rec.model_profile = prof.get("name")
            self.proxy.register_task(
                task_token,
                lease_id,
                pid,
                lease["reserve"]["usd_milli"],
                upstream=str(prof.get("endpoint") or ""),
                key_slot=str(prof.get("key_slot") or ""),
                fmt=str(prof.get("format") or "anthropic"),
            )
            plan = be.LaunchPlan(
                lease_id,
                ws,
                sdir / "system.md",
                first_user,
                sdir / "mcp.json",
                proxy_tools=tools,
                proxy_url=getattr(self.launcher, "proxy_url", None) or self.proxy.url,
                task_token=task_token,
                max_budget_usd=lease["reserve"]["usd_milli"] / 1000,
                max_turns=max_turns,
                model=str(prof.get("model") or ""),
                context_window=int(prof.get("context_window") or 0),
                compact_at=int(prof.get("compact_at") or 0),
                program=(self.cfg.drivers.get(driver) or be.driver_program(driver)) if driver else None,
            )
            tel = self.cfg.telemetry
            if carry is not None and tel is not None:  # 没接运行流水：看不到上下文多大，不换窗（CLI 自己压）；笔记照记
                ln = cy.lines(plan.context_window, plan.compact_at, carry)  # 三条线按绝对 token 定，不要求登记窗口
                s.carry_lines, s.carry_nudge = ln, str(carry["nudge"])
                lv["carry"] = {
                    "p": carry,
                    "lines": ln,
                    "tool": gf.params("H3", "h3.base").get("carry_tool"),
                    "s": s,
                    "pack": pack,
                    "n": 0,
                    "due": None,  # 到硬线的那次请求的上下文大小（token）：运行流水的 turn 行置上
                    "cut": False,  # 已经为这次接续中断过 CLI
                    "asking": False,  # 硬线、最近没记过笔记：正在请模型补一笔的那一轮
                    "ask_at": 0,  # 那一轮开始时会话已经调过几次工具（模型不理会、接着调别的，到 ask_calls 次就不等了）
                    "calls": 0,  # 上一次接续时会话调过几次工具：两次硬线换窗之间至少隔 min_gap_calls 次
                    "at": 0,  # 这个窗口从事件流的哪里开始：最后几对调用的原文只从这个窗口里取
                    "req0": 0,  # 这个窗口开起时代理已经放行过几个请求：编号不大于它的 turn 行是上一窗的，不看
                    "parent": start_ref,
                }
                if plan.context_window > 0:  # 登记了窗口：CLI 的压缩线抬到硬线之上，只作兜底
                    plan.compact_at = cy.cli_pct(ln["hard"], plan.context_window, carry)
                self._hear(tel)
            rec.status = "running"
            (self.cfg.telemetry or NO_TELEMETRY).emit(
                pid,
                "session",
                event="launch",
                lease=lease_id,
                role=role,
                model=rec.model or None,
                window=plan.context_window or None,  # 模型档案登记的上下文窗口（YH2）；告警据此看上下文快满了
            )
            exit_status = self._round(plan, rec, pid, token)
            delivers = shape["ends_on"] == "deliver"
            reviews = shape["ends_on"] == "review"
            writes = shape["ends_on"] == "writeback"  # 子任务（体质修炼 011）：写回那一项即结束
            if (delivers or writes) and sit is not None:
                exit_status = self._carry_on(plan, rec, pid, token, s, sit)
            elif delivers:
                # 开放道的收尾轮（open-lane §3.3）：软线（预算或墙钟到 90%）→ 立即交付；没交付就结束 → 交付或留笔记接力
                # 驱动程序的会话：检查点每个单元都落在工作区，没交付就结束时不用再跑一轮“写笔记”；
                # 只有软线要一轮收尾——停在当前单元，把已有的结果连同检查点交付
                again = lv["closing"] or (not s.delivered and an is None)
                if exit_status is None and not lv["killed"] and again and not (an and s.delivered):
                    plan.resume = True
                    plan.user_prompt = be.SOLVE_CLOSING_BUDGET if lv["closing"] else be.SOLVE_CLOSING_RELAY
                    if an is not None:
                        an.phase = "budget"
                    exit_status = self._round(plan, rec, pid, token)
                if an is not None:
                    self._export(pid, ws)
            elif reviews:
                # 复核会话（体质修炼 002）：软线或没交回读数就结束 → 一轮收尾，交回已核到的部分。不接力、不重试
                if exit_status is None and not lv["killed"] and (lv["closing"] or not s.reviewed):
                    plan.resume, plan.user_prompt = True, be.REVIEW_CLOSING
                    exit_status = self._round(plan, rec, pid, token)
            elif exit_status is None and not lv["killed"] and (lv["closing"] or not s.submitted):
                plan.resume, plan.user_prompt = True, be.CLOSING_PROMPT  # 软线或从未 submit：收尾轮
                exit_status = self._round(plan, rec, pid, token)
            rec.status = "collecting"
            self._anchor(lease_id, pid, token)  # 收尾：没入账的活动最后入一次，赶在释放租约之前（关题后内核不收登记）
            t = self.proxy.task(task_token)
            if lv["killed"]:
                exit_status = "expired" if lv["killed"] == "expired" else f"killed({lv['killed']})"
                # 过期、停机（组装根退出时收掉在途会话）与关题（并行的另一个会话已把题解掉）不是花超了：
                # 记 failed，不记 budget_exhausted
                outcome = "failed" if lv["killed"] in ("expired", "shutdown", "problem_closed") else "budget_exhausted"
                if writes and lv["killed"] == "delivered":  # 这一轮已经交付，子任务被收：不是花超了
                    outcome = "nothing"
            elif exit_status:
                outcome = "failed"
            elif t and t.spent_usd_milli >= t.reserve_usd_milli:
                exit_status, outcome = "killed(budget)", "budget_exhausted"
            elif delivers:  # 交付了即 done；没交付即 nothing，司南按接力上限再派下一个求解会话
                outcome = "done" if s.delivered else "nothing"
            elif writes:  # 子任务写回了即 done；没写回即 nothing，由主循环决定要不要再交一次
                outcome = "done" if s.written else "nothing"
            elif reviews:  # 交回读数即 done；没交回即 nothing，这次交付不再复核（/work 不再派）
                outcome = "done" if s.reviewed else "nothing"
            elif not s.submitted:
                exit_status, outcome = "failed(no_output)", "failed"  # 容错第三级
            else:
                outcome = OUTCOME[s.final["outcome"]] if s.final else "done"
            final_status = exit_status or "released"
            transcript = {
                "lease": lease_id,
                "role": role,
                "status": final_status,
                "rounds": rec.rounds,
                "exit_codes": rec.exit_codes,
                "events": rec.events,
                "tool_calls": s.calls,
                "final": s.final,
                **({"delivered": s.delivered} if delivers else {}),
                **({"subtask": sub["id"], "written": s.written} if writes and sub is not None else {}),
                **({"reviewed": s.reviewed} if reviews else {}),
                "package_ref": rec.package_ref,
                "proxy": {"requests": t.requests if t else 0, "usd_milli": t.spent_usd_milli if t else 0},
                **({"tools_missing": rec.tools_missing} if rec.tools_missing else {}),
                **({"gate_refusals": dict(s.gate_refusals)} if s.gate_refusals else {}),
                **({"carries": list(rec.carries)} if rec.carries else {}),
                **({"progress": dict(rec.progress)} if rec.progress else {}),
            }
            data = fit_record(transcript)
            body = {"lease": lease_id, "outcome": outcome}
            try:
                rec.transcript_ref = self._register(
                    token, pid, f"transcript:{lease_id}", data, "application/vnd.paoding.session-record+json"
                )
                body["transcript_ref"] = rec.transcript_ref
            except RegisterRefused:
                # 会话收尾时题目已关（判官或并行的另一个会话先把题解掉了）：关题后内核不再收登记，
                # 但收释放。记录已在 Blob 仓库里，租约照常释放，不留悬着的租约。
                if not self.reader.state["problems"][pid].get("closed"):
                    raise
            if s.final and s.final.get("suggestions"):
                body["suggestions"] = s.final["suggestions"]
            out = self.graph.submit(token, pid, f"release:{lease_id}", [{"op": "release", "body": body}])
            rec.release = {"outcome": outcome, "ok": out["ok"], "results": out["results"]}
            rec.status = final_status
            rec.tool_calls = len(s.calls)
            _tally(rec, s, t)
            return rec
        except Exception as e:  # noqa: BLE001  会话边界：本组件或下游的缺陷不能让租约悬着、进程留着
            LOG.exception("会话 %s 因缺陷中止", lease_id)
            rec.tool_calls = len(s.calls)
            _tally(rec, s, self.proxy.task(task_token))
            proc = lv.get("proc")
            if proc is not None and proc.poll() is None:
                _terminate(proc)
            return self._fail(rec, token, pid, lease_id, f"会话因缺陷中止：{type(e).__name__}: {e}")
        finally:
            self._end_activity(lease_id, sdir)
            self.live.pop(lease_id, None)
            release = getattr(self.launcher, "release", None)
            if release is not None:  # 模型容器、端点中继与它们的内部网络
                release(lease_id)
            self.proxy.revoke(task_token)
            self.endpoint.unmount(url)
            self.issuer.revoke(token)
            if owned is not None and self.executor is not None:  # owned 只在起过执行容器时才有
                self.executor.destroy(owned)

    # ---------- 实时活动（工作台的“会话活动”面板） ----------

    def activity(self, lease_id: str, after: int = 0, as_of: int | None = None) -> dict[str, Any] | None:
        """一个会话的活动：在途的从内存读，结束了的从会话目录读。没有这个会话（或目录已清掉）返回 None。
        耗时按本进程的墙钟、花费取端点代理给这个任务令牌记的账（与 cost 事件同一个计量）。

        as_of 给出时是回放：只从事件账里那个 seq 及之前入账的段重建（链校验不过抛 activity.ChainBroken），
        与实时面板当时已入账的部分逐字节相同。`anchored_through` 是已入账的最后一个序号（None：这个会话不入账）。"""
        lease = self.reader.state["leases"].get(lease_id)
        if as_of is not None:
            items = self.ledger_items(lease_id, as_of)
            if items is None:
                return None
            head = {
                "lease": lease_id,
                "role": lease["kind"] if lease else None,
                "live": False,
                "status": "replay",
                "as_of": as_of,
                "rounds": max((int(x.get("round", 0)) for x in items), default=0),
                "model": "",
                "elapsed_s": 0,
                "spent_usd_milli": 0,
                "closing": False,
            }
            return {**head, **act.view(items, after, anchored=len(items)), "now": None}
        lv = self.live.get(lease_id)
        sdir = self.cfg.root / lease_id
        if lv is not None and "activity" in lv:
            t = self.proxy.task(lv["task_token"])
            rec = lv["rec"]
            log: act.ActivityLog = lv["activity"]
            head = {
                "lease": lease_id,
                "role": lv["role"],
                "live": True,
                "status": rec.status,
                "rounds": rec.rounds,
                "model": rec.model,
                "elapsed_s": max(0, int(time.time() - lv["started"])),
                "spent_usd_milli": t.spent_usd_milli if t else 0,
                "closing": bool(lv["closing"]),
            }
            anchored = log.anchored if lv.get("ledgered") else None
            return {**head, **act.view(log.snapshot(), after, anchored=anchored)}
        try:
            ledger = self.ledger_items(lease_id)
        except act.ChainBroken:
            ledger = None  # 账上的段对不上：不认它，退回会话目录里的流水，且不标“已入账”
        files = act.read_items(sdir) if sdir.is_dir() else []
        if ledger is None and (not sdir.is_dir() or not (sdir / act.FILE).exists() and act.read_end(sdir) is None):
            return None
        items = files
        if ledger is not None and [x.get("h") for x in files[: len(ledger)]] != [x["h"] for x in ledger]:
            items = ledger  # 会话目录里的流水与账上的对不上（或已清掉）：以账为准
        end = (act.read_end(sdir) if sdir.is_dir() else None) or {}
        head = {
            "lease": lease_id,
            "role": end.get("role", lease["kind"] if lease else None),
            "live": False,
            "status": end.get("status", "ended"),
            "rounds": end.get("rounds", 0),
            "model": end.get("model", ""),
            "elapsed_s": end.get("elapsed_s", 0),
            "spent_usd_milli": end.get("spent_usd_milli", 0),
            "closing": False,
        }
        anchored = len(ledger) if ledger is not None else None
        return {**head, **act.view(items, after, anchored=anchored), "now": None}  # 结束了就没有“正在做”

    def _maybe_anchor(self, lease_id: str, pid: str, token: str, new: list[dict[str, Any]]) -> None:
        """锚点：exec 返回、一轮结束、或距上次入账已满间隔。每题入账数到了上限，就只在一轮结束时入账。"""
        lv = self.live.get(lease_id)
        if lv is None:
            return
        round_end = any(x["kind"] == "end" for x in new)
        exec_back = any(x["kind"] == "result" and "artifact" in x for x in new)
        due = self.clock() - lv["anchor_at"] >= self.cfg.anchor_interval_s
        if not (round_end or exec_back or due):
            return
        if not round_end and self._segments_in(pid) >= self.cfg.anchor_cap:
            return
        self._anchor(lease_id, pid, token)

    def _ledgered(self, pid: str, role: str, gf: View) -> bool:
        roles = self.cfg.ledger_roles
        if gf.in_holdout(pid, "H6"):  # 留出的火（h6.activity）在这道题上顶替入账的那团：照它的清单
            roles = tuple(r for r in roles if r in gf.params("H6", "h6.activity-ledger", pid).get("ledger_roles", []))
        return role in roles

    def _segments_in(self, pid: str) -> int:
        arts = self.reader.state["artifacts"].values()
        return sum(1 for a in arts if a["problem_id"] == pid and a.get("media_type") == act.SEGMENT_MEDIA)

    def _anchor(self, lease_id: str, pid: str, token: str) -> None:
        """把自上一锚点以来的活动作为一段登记（authored 类，parents 指上一段）。题已关、登记被拒就停止入账。"""
        lv = self.live.get(lease_id)
        if lv is None or not lv.get("ledger"):
            return
        log: act.ActivityLog = lv["activity"]
        with lv["anchor_lock"]:
            seg = log.segment()
            if seg is None:
                return
            data, last = seg
            try:
                aid = self._register(
                    token, pid, f"activity:{lease_id}:{last}", data, act.SEGMENT_MEDIA, parents=log.segments[-1:]
                )
            except RegisterRefused:
                lv["ledger"] = False  # 题已关或令牌已撤：这一会话不再入账，活动仍在会话目录里
                return
            log.mark(last, aid)
            lv["anchor_at"] = self.clock()

    def segments(self, lease_id: str, as_of: int | None = None) -> list[str]:
        """事件账里这个会话的入账段（按登记顺序）；as_of 给出时只认那个 seq 及之前登记的。"""
        lease = self.reader.state["leases"].get(lease_id)
        if lease is None:
            return []
        out = [
            a
            for a in self.reader.state["artifacts"].values()
            if a["problem_id"] == lease["problem_id"]
            and a.get("media_type") == act.SEGMENT_MEDIA
            and a.get("producer", {}).get("session") == lease_id
            and (as_of is None or int(a["id"][2:]) <= as_of)
        ]
        return [a["id"] for a in sorted(out, key=lambda a: int(a["id"][2:]))]

    def ledger_items(self, lease_id: str, as_of: int | None = None) -> list[dict[str, Any]] | None:
        """从事件账重建的活动条目；没有入账段返回 None。链对不上抛 activity.ChainBroken。"""
        ids = self.segments(lease_id, as_of)
        if not ids:
            return None
        arts = self.reader.state["artifacts"]
        return act.replay_segments(self.blobs.get(arts[i]["hash"]) for i in ids)

    def _end_activity(self, lease_id: str, sdir: Path) -> None:
        lv = self.live.get(lease_id)
        if lv is None or "activity" not in lv:
            return
        t = self.proxy.task(lv["task_token"])
        rec = lv["rec"]
        doc = {
            "role": lv["role"],
            "status": rec.status,
            "rounds": rec.rounds,
            "model": rec.model,
            "elapsed_s": max(0, int(time.time() - lv["started"])),
            "spent_usd_milli": t.spent_usd_milli if t else 0,
        }
        # 一步到位：先写在同目录的临时文件里，再换成正式名字。按“文件在了”行事的读端（释放入账在这之前）
        # 要么看不到它，要么看到写完整的一份，读不到先建出来的空文件
        tmp = sdir / f".{act.END_FILE}.tmp"
        with contextlib.suppress(OSError):  # 写不成就没有这个文件（读端当它还没写）：会话的收尾照常往下走
            try:
                tmp.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
                os.replace(tmp, sdir / act.END_FILE)
            finally:
                tmp.unlink(missing_ok=True)

    def _relay(self, pid: str, lease_id: str, ws: Path, how: bool | str = True) -> None:
        """开放道的接力（open-lane §3.2）：把本题上一个求解会话的工作区（含它的 NOTES.md）拷进新会话的工作区。
        每个会话仍有自己的会话目录与工作区（容器启动器按目录名认租约），接力只是拷贝，不共用目录。
        how="delivery"（复核会话）：拷的是交出租约目标那次交付的求解会话的工作区，复核在副本上重跑，不碰原件。"""
        st = self.reader.state
        lease = st["leases"][lease_id]
        if how == "delivery":
            d = next((x for x in st["problems"][pid].get("deliveries") or [] if x["id"] == lease.get("target")), None)
            src_id = d.get("lease") if d else None
            prev = [st["leases"][src_id]] if src_id and src_id in st["leases"] else []
        else:
            kind = lease["kind"]  # 同一席位的上一个会话
            prev = sorted(
                (
                    l
                    for l in st["leases"].values()
                    if l["problem_id"] == pid and l["kind"] == kind and l["id"] != lease_id and not l["active"]
                ),
                key=lambda l: l["ended_seq"],
            )
        if not prev:
            return
        src = self.cfg.root / prev[-1]["id"] / "workspace"
        if src.is_dir():
            shutil.copytree(src, ws, dirs_exist_ok=True, symlinks=True)

    def _export(self, pid: str, ws: Path) -> None:
        """方案分析：把工作区里引擎的目录镜像到导出目录，界面的读端点从那里读（会话目录会被清理，导出的留着）。
        先拷到旁边再换名，读的一方看不到拷了一半的目录。导出失败只记日志：它不是事件账的一部分。"""
        src, root = ws / "analysis", self.cfg.analysis_export
        if root is None or not src.is_dir():
            return
        dest, tmp, old = root / pid, root / f".{pid}.new", root / f".{pid}.old"
        try:
            root.mkdir(parents=True, exist_ok=True)
            for stale in (tmp, old):
                shutil.rmtree(stale, ignore_errors=True)
            shutil.copytree(src, tmp, symlinks=False, ignore=shutil.ignore_patterns(".*.tmp"))
            if dest.exists():
                os.replace(dest, old)
            os.replace(tmp, dest)
            shutil.rmtree(old, ignore_errors=True)
        except OSError as e:
            LOG.warning("分析工作区没有导出成（%s）：%s", pid, e)

    def _model(self, pid: str, role: str) -> Mapping[str, Any]:
        """这个会话用哪个模型档案：任务的 prefs.model 优先，否则按设置层的角色路由（宪章 03 §3.2）。
        没有接设置层（resolve_model 为 None）或解析不到时返回空，沿用 CliBinding 与代理的缺省。"""
        if self.cfg.resolve_model is None:
            return {}
        want = (self.reader.state["problems"][pid].get("prefs") or {}).get("model")
        try:
            return self.cfg.resolve_model(role, want) or {}
        except KeyError as e:  # 开题后档案被删掉：按角色路由退回，记一笔
            LOG.warning("会话的模型档案解析不到（%s），按角色路由", e)
            try:
                return self.cfg.resolve_model(role, None) or {}
            except KeyError:
                return {}

    def _fail(
        self, rec: SessionRecord, token: str, pid: str, lease_id: str, why: str, cause: str | None = None
    ) -> SessionRecord:
        """按失败释放租约（司南照常按接力上限再派，或转人），把原因写进会话目录的 stderr 文件。

        cause 是环境故障收场因由（焚决 21 BJ7，缺省不填）：执行容器/环境起不来时填 CAUSE_LAUNCH，
        归队算冷却时据它把「坏环境」与「真卡题」分开。真做不出（缺陷、授权编不了）不填。"""
        with stderr_file(self.cfg.root / lease_id / "workspace") as err:
            err.write(f"\n[adapter] {why}\n".encode())
        body: dict[str, Any] = {"lease": lease_id, "outcome": "failed"}
        if cause:
            body["cause"] = cause
        out = self.graph.submit(token, pid, f"release:{lease_id}", [{"op": "release", "body": body}])
        rec.release = {"outcome": "failed", "ok": out["ok"], "results": out["results"], "why": why}
        rec.status = "failed(error)"
        if rec.tool_calls is None:  # 会话还没起来就失败的：一次工具都没调
            rec.tool_calls = 0
        return rec

    def _launch_sandbox(self, pid: str, lease: Mapping[str, Any], ws: Path) -> str:
        """按租约编译授权并起执行容器（§3.6.2）。reason 会话不走到这里。"""
        ws.chmod(0o777)  # 容器内进程丢了全部能力，靠目录权限写工作区
        spec = self._spec(pid, lease, ws)
        assert self.executor is not None  # 调用方已查过 executor 有 launch
        sid: str = self.executor.launch(spec, lease["id"])
        return sid

    def reconcile(self, lease_id: str) -> dict[str, Any] | None:
        """运行时扩权（docs/design/runtime-grants/ §5）：按当前的 Problem.scope 重编这个会话的授权，
        把在跑的沙箱的闸门对齐过去（热加、热撤销）。执行器不支持热对齐时返回 None，等下一个租约。"""
        lv = self.live.get(lease_id)
        if lv is not None and lv.get("task_env") and self.cfg.grants_hot:
            lease = self.reader.state["leases"][lease_id]
            try:  # 任务级环境：重编规格交给 ensure，在跑的网关当场对齐放行表，执行容器不动
                self._ensure_env(lease["problem_id"], lease)
            except Exception as e:  # noqa: BLE001  对不齐照实告诉调用方，会话照常跑
                LOG.warning("会话 %s 的出口网关没能对齐：%s", lease_id, e)
                return {"added": [], "removed": [], "unsupported": str(e)}
            return {"added": [], "removed": []}
        hot = getattr(self.executor, "reconcile", None)
        if lv is None or not lv.get("sandbox_id") or hot is None or not self.cfg.grants_hot:
            return None
        lease = self.reader.state["leases"][lease_id]
        try:
            out: dict[str, Any] = hot(lv["sandbox_id"], self._spec(lease["problem_id"], lease, lv["ws"]))
        except ScopeError as e:  # 执行层连不了批下来的目标（M0 只认本机题目容器）：照实告诉调用方，会话照常跑
            LOG.warning("会话 %s 的出站闸门没能对齐：%s", lease_id, e)
            return {"added": [], "removed": [], "unsupported": str(e)}
        if out.get("added") or out.get("removed"):
            LOG.info("会话 %s 的出站闸门已对齐：新增 %s，撤下 %s", lease_id, out.get("added"), out.get("removed"))
        return out

    def _sub_of(self, pid: str, lease: Mapping[str, Any]) -> dict[str, Any] | None:
        """带目标的求解租约（体质修炼 011）：主循环交给它的那一项 {id, item, title, brief, usd_milli, wall_s?}。
        别的租约 None。"""
        if lease["kind"] != "solve" or not lease.get("target"):
            return None
        st = self.reader.state
        sp = next((x for x in spawns(st, pid) if x["id"] == lease["target"]), None)
        if sp is None:
            return None
        plan = {int(x["id"]): x for x in st["problems"][pid].get("plan") or []}
        title = str((plan.get(int(sp["item"])) or {}).get("title") or "")
        keep = ("id", "item", "brief", "usd_milli", "wall_s")
        out = {**{k: sp[k] for k in keep if k in sp}, "title": title}
        if pool.pooled(sp):  # 钱池的子任务（体质修炼 015）：钱是领租约时司南从钱池里分的那一份，即这条租约的预留
            out["usd_milli"] = int((lease.get("reserve") or {}).get("usd_milli") or 0)
            out["pooled"] = True
        return out

    def _situation(
        self,
        pid: str,
        lease: Mapping[str, Any],
        env_up: tuple[ExecSpec, dict[str, Any]],
        tools: tuple[str, ...],
        sub: Mapping[str, Any] | None = None,
    ) -> Situation:
        """这个会话开起时的处境：每一项取自执行路径上实际读的那个值（17 §5.3，见 situation.py 的表）。"""
        st = self.reader.state
        p = st["problems"][pid]
        spec, info = env_up
        view = self.reader.budget(pid)
        now = self.cfg.wall_clock()
        lim = info.get("limits") or spec.limits
        at = (p.get("deadline") or {}).get("at")
        pc = plan_counts(p if "plan" in tools and sub is None else {})  # 子任务不看整份计划的节奏（19 YH7）
        x = Situation(
            usd_cap=int(view["cap"].get("usd_milli", 0)),
            usd_spent=int(view["spent"].get("usd_milli", 0)),
            reserve=int((lease.get("reserve") or {}).get("usd_milli", 0)),
            lease_spent=lease_spent(st, str(lease["id"])),
            soft_line=self.cfg.soft_line,
            wall_cap_s=int(p["budget"].get("wall_s") or 0),
            wall_used_s=wall_used_ms(st, pid, now) / 1000,
            image=image_label(p["env"], spec.image),
            cpu=float(lim.cpu),
            mem_mb=int(lim.mem_mb),
            halved=tuple(info.get("halved") or ()),
            system_packages=bool(getattr(self.cfg.task_envs, "system_packages", True)),
            venv=VENV,
            tier=spec.tier,
            allowed=tuple(str(x) for x in spec.egress_allow),
            packages=tuple(spec.packages),
            can_request="request_access" in tools,
            wait_s=WAIT_S,
            wait_max_s=WAIT_MAX_S,
            stall_s=self.cfg.stall_s,
            tokens_cap=int(view["cap"]["tokens"]) if "tokens" in view["cap"] else None,
            tokens_spent=int(view["spent"].get("tokens", 0)),
            deadline_left_s=(int(at) - now) / 1000 if isinstance(at, int) else None,
            base_note=self.cfg.image_note(spec.image) if self.cfg.image_note else "",
            plan_tool="plan" in tools,
            plan_open=pc.get("plan_open"),
            plan_stuck=pc.get("plan_stuck", 0),
            spawn_tool="spawn" in tools,
            unattended=(p.get("prefs") or {}).get("unattended") is True,
        )
        if sub is None:  # 按题限时（h2.sinan@6，焚决 25）：只给主循环
            x.focus_box = focus_box_of(for_problem(p), pid)
        if sub is not None:  # 子任务（体质修炼 011）：钱是分给它的那一份（预留），时间是给它的时限
            x.sub_item = int(sub["item"])
            x.sub_pooled = bool(sub.get("pooled"))
            if x.sub_pooled:  # 第二版（h2.sinan@8）：花到这一份的 wrap_at 叫它先写回
                x.sub_wrap_at = float((parallel_of(for_problem(p), pid) or {}).get("wrap_at") or 0.0)
            x.sub_title = str(sub.get("title") or "")
            x.sub_wall_s = int(sub["wall_s"]) if sub.get("wall_s") else None
            x.sub_used_s = max(0.0, (now - int(lease.get("issued_ts") or now)) / 1000)
        elif "spawn" in tools and parallel_of(for_problem(p), pid) is not None:  # 多题并行（h2.sinan@7，焚决 26 QY6）
            x.parallel = parallel_of(for_problem(p), pid)
        elif "spawn" in tools:  # 先广后深（h2.sinan@4，19 YH5）：开着才给主循环说第一遍怎么分
            x.broad_first = broad_first_of(for_problem(p), pid)
            x.autopilot = AutoParams.of(x.broad_first)  # 自动分派与轮转（h2.sinan@5，焚决 20 BJ1–BJ3）
            busy = {int(sp["item"]) for sp in spawns(st, pid) if sp["state"] in ("pending", "running")}
            x.plan_todo = todo_unhanded(p, busy)
        return x

    def _carry_on(
        self, plan: be.LaunchPlan, rec: SessionRecord, pid: str, token: str, s: Session, sit: Situation
    ) -> str | None:
        """做完模型的会话没交付就停下时（17 §4.3、§4.4）：原地续接，不发“写笔记然后结束”。

        停的条件只有这几样：交付了；提交了要等的求助；被叫停或终止；软线到了（一轮收尾交付之后停）；CLI 自己
        出错退出（不是我们中断的）；一轮里一次模型请求都没有（再续也一样，交给司南按“什么都没做”处理）；
        连续 3 次停滞。续接没有次数上限，真正的界限是预算。"""
        lv = self.live[plan.lease_id]
        status: str | None = None
        idle = stalls = reqs = 0  # 代理的任务凭据一个会话一张，请求从 0 数起：第一轮也要看它发没发过请求
        while status is None and not lv["killed"] and not s.delivered and not s.written and not s.asked_wait:
            if lv["closing"]:  # 软线：一轮收尾交付（子任务：收尾写回），之后不再续
                s.closing = True  # 交付闸放行部分完成与受阻（19 YH1）
                plan.resume, plan.user_prompt = True, be.SUB_CLOSING if s.sub is not None else be.SOLVE_CLOSING_BUDGET
                return self._round(plan, rec, pid, token)
            c = lv.get("carry")
            if c is not None and (c["due"] is not None or s.carry_switch is not None):
                # 到硬线了，或一笔笔记要换窗（切题、软线；焚决 24 第 5.4 节）：换一个新窗口接着做
                lv.pop("stalled", None)
                status = self._carry(plan, rec, pid, token, s, sit, c)
                continue
            if lv.pop("stalled", None) is not None:
                stalls += 1
                if stalls >= STALL_ROUNDS:
                    return "failed(stalled)"
            else:
                stalls = 0
                if rec.exit_codes and rec.exit_codes[-1] != 0:  # CLI 自己出错退出：照常收尾，交给司南
                    return None
            t = self.proxy.task(plan.task_token)
            now_reqs = t.requests if t else 0
            if now_reqs == reqs and not stalls:  # 这一轮一次模型请求都没有：再续也一样
                return None
            # 这一轮一次工具调用都没有（代理工具与文件工具都算）：空转
            used = any(_tool_uses(e) for e in rec.events if e.get("round") == rec.rounds)
            idle = 0 if used else idle + 1
            reqs = now_reqs
            view = self.reader.budget(pid)
            sit.usd_spent = int(view["spent"].get("usd_milli", 0))
            sit.lease_spent = lease_spent(self.reader.state, plan.lease_id)
            sit.wall_used_s = wall_used_ms(self.reader.state, pid, self.cfg.wall_clock()) / 1000
            plan.resume, plan.user_prompt = True, sit.continue_prompt(idle)
            status = self._round(plan, rec, pid, token)
        return status

    # ---------- 接续：账即记忆（焚决 24；机制沿用 22 第 5 节的中断点与新窗口） ----------

    def _hear(self, tel: Telemetry) -> None:
        """听运行流水（同一份只挂一次）：端点代理每记一条 turn，记下那个在途会话的上下文多大、到没到硬线。代理不动。"""
        if id(tel) not in self._heard:
            self._heard.add(id(tel))
            tel.listen(self._turn_row)

    def _turn_row(self, pid: str, row: dict[str, Any]) -> None:
        if row.get("kind") != "turn":
            return
        lv = self.live.get(str(row.get("lease") or ""))
        c = lv.get("carry") if lv is not None else None
        n = cy.size(row)
        if c is None or n <= 0:  # 挡在门口的请求没有用量：不拿 0 盖掉上一次的大小
            return
        if int(row.get("req") or 0) <= c["req0"]:
            return  # 上一窗发出去、换窗之后才回来的请求（中断时模型那一头往往正在途）：不算在新窗口头上
        s: Session = c["s"]
        s.carry_size = n  # checkpoint 据此定这一笔要不要换窗，工具返回据此说软线那一句
        if c["due"] is not None or c["asking"] or n < c["lines"]["hard"]:
            return
        if c["n"]:
            since = len(s.calls) - c["calls"]
            if since == 0:
                # 新窗口一次工具调用都还没有就又到硬线：任务包加“⑧ 接续”本身就超线，再换也一样。这个会话不再
                # 换窗（笔记照记），交给 CLI 自己压，免得原地打转
                LOG.warning("会话 %s 换窗后一次工具调用都没有就又到线：不再换窗，交给 CLI 自己压", row.get("lease"))
                s.carry_lines, s.carry_switch, s.carry_due = None, None, False
                if lv is not None:
                    lv["carry"] = None
                return
            if since < int(c["p"]["min_gap_calls"]):
                return  # 刚换过窗：隔几次工具调用再说，免得来回换
        c["due"] = n  # 到硬线了：下一次工具调用在工具端拦下（tools._switching）；没有工具调用就等这一轮结束
        s.carry_due = True

    def _project(
        self,
        kind: str,
        n: int,
        pid: str,
        s: Session,
        ws: Path,
        recent: list[dict[str, Any]],
        p: Mapping[str, Any],
        unrun: Sequence[Mapping[str, Any]] = (),
    ) -> tuple[dict[str, Any], str]:
        """此刻的账投影成“⑧ 接续”一节（cy.project）：笔记链与活动清单（连同每条命令的工作对象）从账里取，后台任务、
        工作区目录取现状；unrun 是上一窗在换窗前拦下没执行的调用。"""
        st = self.reader.state
        arts = st["artifacts"]
        envs = self.cfg.task_envs
        mine = s.own.mine(st) if s.own is not None else None  # 各记各的账：只投这一方的（与工具端同一个筛子）
        jobs = envs.jobs(pid) if envs is not None else []
        root, mount = ws, "/workspace"
        if mine is not None:
            # 结束了的后台任务有留档，认得出是谁起的：别人的不列。还在跑的认不出，照列（jobs 工具里本来也都看得到）
            jobs = [
                j for j in jobs if (a := arts.get(str(j.get("artifact")))) is None or mine.has(str(j["artifact"]), a)
            ]
            if s.sub is not None:  # 子任务：目录只列它自己的那一个（别的件的文件不是它的现状）
                root, mount = ws / "sub" / str(s.sub["item"]), f"/workspace/sub/{s.sub['item']}"
        return cy.project(
            kind=kind,
            n=n,
            notes=cy.notes_of(arts, pid, lambda h: bytes(self.blobs.get(h)), mine),
            rows=cy.ledger_rows(st, pid, lambda t: creds.mask(t, s.secrets)[0] if s.secrets else t, p, mine),
            jobs=jobs,
            workspace=cy.listing(root, mount),
            recent=recent,
            p=p,
            unrun=unrun,
            not_mine=cy.not_mine(arts, pid, mine),
        )

    def _carry(
        self,
        plan: be.LaunchPlan,
        rec: SessionRecord,
        pid: str,
        token: str,
        s: Session,
        sit: Situation,
        c: dict[str, Any],
    ) -> str | None:
        """换一个新窗口接着做。新窗口的内容是对账的一次投影（不调模型）：按此刻的账渲染任务包，后面接“⑧ 接续”
        一节与续接词，整体登记为接续包（parents 指上一份），起一个新的 CLI 会话（同一个租约、新的会话标识）。
        来由三种：一笔笔记把事项记成了做完或放下（topic）、软线之后记了一笔（soft）、到了硬线（hard）。
        硬线而最近没记过笔记：请模型补一笔，补不出来照样换，新窗口里只有系统从账里取的东西。请的办法两种：
        到线之后它还在调工具，工具端拦下那次调用、把这句话当返回（tools._switching，不用中断再续接）；它到线那一次
        回复之后没调工具就停了，在当前窗口续一轮请它（至多一轮）。工具端已经请过的不再续这一轮。
        （新窗口一开就又到硬线的，_turn_row 已经让这个会话不再换窗，走不到这里。）"""
        lv = self.live[plan.lease_id]
        p = c["p"]
        tokens = int(c["due"] or s.carry_size)
        fresh = s.note_at is not None and len(s.calls) - s.note_at <= int(p["ask_fresh_calls"])
        asked = s.carry_asked  # 工具端已经请过几次
        if s.carry_switch is None and not fresh and not asked and c["tool"] and c["tool"] in s.tools:
            c["asking"], c["cut"], c["ask_at"] = True, False, len(s.calls)
            s.carry_asking, s.carry_asked = True, 1  # 续的这一轮算说了一次：工具端接着说，合计不过 ask_calls 次
            s.carry_gate.clear()
            plan.resume, plan.user_prompt = True, str(p["ask"])
            status = self._round(plan, rec, pid, token)
            c["asking"] = False
            asked = s.carry_asked
            if status is not None or lv["killed"] or s.delivered or s.written or s.asked_wait:
                c["due"], c["cut"], s.carry_switch = None, False, None  # 交付了、被停了或出错了：不接续，照常收场
                s.carry_asking = s.carry_due = False
                return status
        kind, s.carry_switch = s.carry_switch or "hard", None
        unrun = list(s.carry_unrun)
        n = c["n"] + 1
        # 这个窗口里最后几对调用的原文（硬线那一轮里模型接着做的也算）；记笔记的调用不占位置：内容已经在进度账里；
        # 软线那一句（工具返回里的 context）只对上一窗有意义，不带
        recent = cy.pairs(
            rec.events[c["at"] :],
            int(p["recent_pairs"]),
            int(p["pair_chars"]),
            skip=c["tool"] or "",
            drop=("context",),
            skip_code=cy.SWITCHING,
        )
        carried, text = self._project(kind, n, pid, s, plan.workspace, recent, p, unrun)
        view = self.reader.budget(pid)  # 处境取此刻的数（与续接时同一组）
        sit.usd_spent = int(view["spent"].get("usd_milli", 0))
        sit.lease_spent = lease_spent(self.reader.state, plan.lease_id)
        sit.wall_used_s = wall_used_ms(self.reader.state, pid, self.cfg.wall_clock()) / 1000
        pkg: Rendered = c["pack"]()
        user = f"{pkg.user}\n{text}\n{p['resume']}\n"
        mode = "notes" if carried["notes"] else "mechanical"
        line = int(c["lines"][{"topic": "floor", "soft": "soft"}.get(kind, "hard")])
        body = cy.package(
            n=n,
            lease=plan.lease_id,
            mode=mode,
            kind=kind,
            tokens=tokens,
            trigger=line,
            carried=carried,
            system=pkg.system,
            user=user,
        )
        parent = c["parent"]
        ref = self._register(
            token, pid, f"carry:{plan.lease_id}:{n}", cy.as_bytes(body), cy.MEDIA_TYPE, [parent] if parent else None
        )
        rec.carries.append(ref)
        plan.system_prompt_file.write_text(pkg.system, encoding="utf-8")
        plan.window += 1  # 新窗口：新的会话标识，不 --resume 旧的那一个
        plan.resume, plan.user_prompt = False, user
        task = self.proxy.task(plan.task_token)
        c.update(
            n=n,
            parent=ref,
            due=None,
            cut=False,
            calls=len(s.calls),
            at=len(rec.events),
            req0=task.requests if task is not None else 0,
        )
        s.carry_size, s.carry_nudged_at = 0, None  # 新窗口从头量；软线那一句从头说
        s.carry_due = s.carry_asking = s.carry_held = False
        s.carry_asked, s.carry_unrun, s.carry_calls0 = 0, [], len(s.calls)
        s.carry_gate.clear()
        (self.cfg.telemetry or NO_TELEMETRY).emit(
            pid,
            "session",
            event="carry",
            lease=plan.lease_id,
            role=s.role,
            status=mode,
            window=plan.context_window,
            trigger=kind,
            tokens=tokens,
            landing=int(carried["chars"]),
            asked=asked,  # 到硬线请模型补一笔说了几次（续的那一轮算一次，其余是工具端拦下调用时说的）
            held=len(unrun),  # 换窗前拦下没执行的调用几次
            # 到这一刻这个租约已经放行过几个请求：这一行之后才记账、编号又不大于它的 turn 行，是上一窗还在途的
            # 请求迟到了（上游照样跑完、照样计费，输出丢了）。读数据此数迟到的请求
            requests=int(c["req0"]),
        )
        LOG.info("会话 %s 第 %d 次接续（%s，%s，%d token，线 %d）", plan.lease_id, n, kind, mode, tokens, line)
        return self._round(plan, rec, pid, token)

    def _task_env(self, pid: str, role: str, gf: View) -> bool:
        """这个会话用不用任务级环境：接了它、题是做完模型、席位是求解，并且这道题开题时的那一版功法的工具面
        认得它（h3.base@3 起写了 continuous）。复核会话照旧（在副本上、自己的容器里）；开在旧功法下的做完模型的题
        照旧按租约起容器跑完（FJ6）。"""
        p = self.reader.state["problems"].get(pid)
        if self.cfg.task_envs is None or role != "solve" or p is None or p.get("exec_model") != "continuous":
            return False
        return bool(gf.params("H3", "h3.base").get("continuous"))

    def _task_ws(self, pid: str) -> Path:
        return self.cfg.root / "tasks" / pid / "workspace"

    def _ensure_env(self, pid: str, lease: Mapping[str, Any]) -> tuple[str, ExecSpec, dict[str, Any]]:
        """按这道题此刻的授权范围编规格，让它的任务级环境处在能用的状态（建、唤醒、认领、重建或对齐闸门），
        返回环境标识。规格：批了就开（求解会话编入没撤销的全部规则），档位“包源”加设置层的包源表，端口段照编。"""
        te = self.cfg.task_envs
        assert te is not None
        st = self.reader.state
        p = st["problems"][pid]
        ws = self._task_ws(pid)
        if not getattr(te, "system_packages", True):  # 关了装系统包：容器里的进程没有能力，靠目录权限写工作区
            ws.chmod(0o777)
        ceiling, approved = solve_reach(lease, p)
        env = {**p["env"], "base": image_of(p["env"], self.cfg.bases)}
        packages = tuple(self.cfg.packages()) if self.cfg.packages else ()
        spec = compile_spec(
            f"t-{pid}".replace("_", "-"),
            p["scope"],
            env,
            ceiling,
            approved,
            str(ws),
            limits=self.cfg.env_limits,
            tier="packages",
            packages=packages,
            spans=True,
        )
        info = te.ensure(pid, spec)
        return str(info["sid"]), spec, info

    def _spec(self, pid: str, lease: Mapping[str, Any], ws: Path) -> ExecSpec:
        """编译授权：上限取所服务 Intent 的 risk，Bootstrap 取 r0，开放道的 solve 取 r1（只含人批过的规则）；
        r2 规则只在该 Intent 已获批准时编入；cfg.approved_open 开着时，做完模型的题上求解与复核会话编入全部
        没撤销的规则（批了就开，体质修炼 006-9，见 tools.solve_reach）；
        Intent 声明了 touches 时只编入其中的规则；已撤销的规则不编入（compile_spec 跳过）。"""
        st = self.reader.state
        p = st["problems"][pid]
        intent = st["intents"].get(lease.get("target") or "")
        if intent:
            ceiling, approved = intent["risk"], bool(st.get("approvals", {}).get(intent["id"]))
        else:
            ceiling, approved = solve_reach(lease, p if self.cfg.approved_open else None)
        env = {**p["env"], "base": image_of(p["env"], self.cfg.bases)}
        touches = intent.get("touches") if intent else None  # add_intent 已校验，这里只取用
        only = None if touches is None else frozenset(t["rule"] for t in touches)
        return compile_spec(lease["id"].replace("_", "-"), p["scope"], env, ceiling, approved, str(ws), only=only)

    # ---------- 一轮 CLI ----------

    def _round(self, plan: be.LaunchPlan, rec: SessionRecord, pid: str, token: str) -> str | None:
        """跑一轮 CLI 到退出。返回 None 表示正常结束，否则是异常出口的状态名。"""
        rec.rounds += 1
        lv = self.live.get(plan.lease_id, {})
        # 上一轮是引擎打断的、这一轮续接旧会话：续接词前面先说清楚，免得模型把 CLI 换上的拒绝话术当成人说的
        # （根因报告毛病 3）。换了新窗口的不用说：新会话里没有那几句
        told = plan.resume and bool(lv.pop("interrupted", False))
        argv, env = self.cfg.binding.command(
            replace(plan, user_prompt=be.INTERRUPTED_NOTE + plan.user_prompt) if told else plan
        )
        if lv.get("carry") is not None:
            lv["carry"]["s"].carry_gate.clear()  # 上一轮收场时放开过：这一轮要拦调用，得重新关上
        try:
            proc = self.launcher(argv, {**env, **lv.get("env", self.cfg.extra_env)}, plan.workspace)
        except OSError as e:  # 命令不存在、没有执行权限等：记下来，按失败释放租约，不让租约悬到过期
            msg = f"CLI 起不来：{argv[0]}：{type(e).__name__}: {e}\n"
            with stderr_file(plan.workspace) as err:
                err.write(msg.encode("utf-8"))
            LOG.error("会话 %s %s", plan.lease_id, msg.strip())
            rec.exit_codes.append(-1)
            return "failed(launch)"
        lv["proc"] = proc
        if lv.get("killed"):  # 起进程前已被叫停
            _terminate(proc)
        last = [self.clock()]
        turns = [0]
        open_uses: set[str] = set()  # CLI 发出了、还没在事件流里见到结果的工具调用（接续只在它为空时中断）
        wanted: list[float | None] = [None]  # 这一轮里头一次看到要接续的时刻
        cut_at: list[float | None] = [None]  # 工具端拦着调用、打断 CLI 的时刻（过了宽限还不退就终止）
        # 提示词说有的工具，CLI 起来时报的清单里都该有（backend.FILE_TOOLS 的来历）。驱动程序的会话不报文件工具，不核
        expected = (
            {*be.FILE_TOOLS, *(f"mcp__{be.MCP_NAME}__{t}" for t in plan.proxy_tools)} if plan.program is None else set()
        )

        stdout = proc.stdout
        assert stdout is not None  # 启动器总以 stdout=PIPE 起 CLI

        def reader() -> None:
            for line in stdout:
                last[0] = self.clock()
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if _progress(ev):
                    sub = str(ev["subtype"])
                    rec.progress[sub] = rec.progress.get(sub, 0) + 1
                    continue
                rec.events.append({"round": rec.rounds, **ev})
                if ev.get("type") == "system" and ev.get("subtype") == "init" and expected:
                    missing = sorted(expected - set(ev.get("tools") or ()))
                    if missing and missing != rec.tools_missing:
                        rec.tools_missing = missing
                        LOG.warning(
                            "会话 %s 第 %d 轮：CLI 报的工具清单里没有 %s（提示词说有）",
                            plan.lease_id,
                            rec.rounds,
                            missing,
                        )
                if "activity" in lv and isinstance(ev, dict):
                    new = lv["activity"].feed(ev, rec.rounds)
                    if new and lv.get("ledger"):
                        self._maybe_anchor(lv["activity"].lease, pid, token, new)
                if ev.get("type") == "assistant":
                    turns[0] += 1
                _track_uses(ev, open_uses)

        t = threading.Thread(target=reader, daemon=True)
        t.start()
        status = None
        next_renew = self.clock() + self.cfg.renew_s
        scope_seen = _scope_sig(self.reader.state, pid)
        while proc.poll() is None:
            if lv.get("killed"):
                break
            sig = _scope_sig(self.reader.state, pid)
            if sig != scope_seen:  # 有人批了或撤了一条规则：在跑的沙箱即时对齐（热加、热撤销）
                scope_seen = sig
                self.reconcile(plan.lease_id)
            now = self.clock()
            c = lv.get("carry")
            if c is not None and not c["cut"] and not lv.get("closing"):
                # 接续（焚决 24）：到硬线了，或一笔笔记要换窗。@4 起换在两个干净的地方：模型自己结束这一轮（下面
                # 不管，回头 _carry_on 换）；它没停手、又调了工具，工具端把那次调用拦着不回（tools._switching），这里
                # 看到就打断——此刻 CLI 在等工具，没有在途的模型请求，不多走一步，也不白算一次钱。
                cs: Session = c["s"]
                if c["asking"]:
                    want = cs.carry_switch is not None or len(cs.calls) - c["ask_at"] >= int(c["p"]["ask_calls"])
                else:
                    want = c["due"] is not None or cs.carry_switch is not None
                if want and wanted[0] is None:
                    wanted[0] = now
                host_now = lv.get("host")
                if cs.carry_held:
                    c["cut"], cut_at[0] = True, now
                    lv["interrupted"] = True
                    _signal(proc, signal.SIGINT)
                elif (
                    # 兜底：拦不到的情形（它只用 CLI 自带的文件工具，不经我们的工具宿主）。等够 CARRY_WAIT_S 还没换成，
                    # 照老办法找一个空当打断：工具不在途、每个调用都见到了结果、事件流静了 CARRY_SETTLE_S
                    want
                    and now - (wanted[0] or now) >= CARRY_WAIT_S
                    and not open_uses
                    and (host_now is None or not host_now.busy)
                    and now - last[0] >= CARRY_SETTLE_S
                ):
                    c["cut"] = True
                    lv["interrupted"] = True
                    _signal(proc, signal.SIGINT)
            if c is not None and cut_at[0] is not None and now - cut_at[0] > CARRY_CUT_GRACE_S:
                cut_at[0] = None  # 拦着调用打断了它，它不退：终止（只做一次），回头照样换窗
                lv["interrupted"] = True
                _terminate(proc)
            if lv.get("unbounded"):  # 做完模型（17 §4.4）：工具在途时不计时；模型一侧真的没有输出才中断，回头续接
                host = lv.get("host")
                if host is not None and host.busy:
                    last[0] = now
                elif lv.get("stalled") is not None and now - lv["stalled"] > STALL_GRACE_S:
                    lv["interrupted"] = True
                    _terminate(proc)  # 中断了不退：终止，回头照样续接
                    break
                elif now - last[0] > self.cfg.stall_s and lv.get("stalled") is None:
                    lv["stalled"] = now
                    lv["interrupted"] = True
                    LOG.warning(
                        "会话 %s 第 %d 轮 %.0f 秒没有任何输出：中断，续接", plan.lease_id, rec.rounds, now - last[0]
                    )
                    _signal(proc, signal.SIGINT)
            elif now - last[0] > self.cfg.stall_s:
                status = "failed(stalled)"
            elif turns[0] > (plan.max_turns or self.cfg.max_turns):
                status = "failed(max_turns)"  # 回合上限由 Adapter 计数执行（见 backend.py）
            if status:
                _terminate(proc)
                break
            if now >= next_renew:
                self.graph.submit(
                    token,
                    pid,
                    f"renew:{plan.lease_id}:{rec.rounds}:{int(now * 1000)}",
                    [{"op": "renew", "body": {"lease": plan.lease_id}}],
                )  # TTL 沿用租约自身
                next_renew = now + self.cfg.renew_s
            time.sleep(0.05)
        t.join(timeout=5)
        rec.exit_codes.append(proc.wait())
        gate = lv.get("carry")
        if gate is not None:
            gate["s"].carry_gate.set()  # 这一轮 CLI 退了：工具端拦着的那次调用可以回了（回给谁都无妨）
        if status or rec.exit_codes[-1] != 0:
            tail = _tail(plan.workspace.parent / CLI_STDERR)
            LOG.warning(
                "会话 %s 第 %d 轮异常结束（%s，退出码 %s）。CLI stderr 在 %s%s",
                plan.lease_id,
                rec.rounds,
                status or "exit",
                rec.exit_codes[-1],
                plan.workspace.parent / CLI_STDERR,
                f"，末尾：{tail}" if tail else "（空）",
            )
        return status

    def _register(
        self, token: str, pid: str, idem: str, data: bytes, media_type: str, parents: list[str] | None = None
    ) -> str:
        h = self.blobs.put(data)
        out = self.graph.submit(
            token,
            pid,
            idem,
            [
                {
                    "op": "register_artifact",
                    "body": {
                        "hash": h,
                        "size": len(data),
                        "media_type": media_type,
                        "class": "authored",
                        **({"parents": parents} if parents else {}),
                    },
                }
            ],
        )
        if not out["ok"]:
            raise RegisterRefused(f"登记失败：{out['results']}")
        aid: str = out["results"][0]["id"]
        return aid


def _tool_rows(
    tel: Telemetry, pid: str, lease_id: str, name: str, out: Mapping[str, Any], ms: int, meta: Mapping[str, Any]
) -> None:
    """一次工具调用进运行流水（19 YH12）：一条 tool（工具面以外的名字调用方已换成 ?，模型写的不照抄）；做完模型的
    exec 连过的目标各一条 net。"""
    failed = out.get("ok") is False
    # show 的两种列法（接续开着才有，焚决 24 第 5.5 节）记下是哪一种：读数数“找回用没用上”
    lst = {"list": out["list"]} if out.get("list") in cy.LEDGER_LISTS else {}
    # 接续随这次返回对模型说了哪一种话（软线提醒、换了工作对象、到线请它先记一笔、拦着等换窗）：读数数说了几次
    told = {"told": meta["told"]} if meta.get("told") in cy.TOLD else {}
    # 按题限时随这次返回提醒了（焚决 25）：提醒的名字与这一趟的几个数（秒、第几次），存亡账数 nudge:focus-box
    box = {"nudge": fb.NAME, "box": dict(meta["box"])} if meta.get("nudge") == fb.NAME else {}
    # 钱池叫子任务先写回（存亡账数 nudge:pool-wrap）；同一次返回两种提醒都有时按题限时那条为准（键只有一个）
    if not box and meta.get("nudge") == POOL_WRAP:
        box = {"nudge": POOL_WRAP}
    # 纯 sleep 改成等（秒数与等的是什么）、系统同名再交了几件被截断的件：读数数用上了几次
    nap = {"nap": meta["nap"], "nap_on": meta.get("nap_on")} if type(meta.get("nap")) is int else {}
    re_ = {"rehand": meta["rehand"]} if type(meta.get("rehand")) is int and meta["rehand"] else {}
    err = out.get("code") if failed else None
    tel.emit(pid, "tool", lease=lease_id, tool=name, ok=not failed, code=err, ms=ms, **lst, **told, **box, **nap, **re_)
    code = out.get("exit_code")
    for target in meta.get("net") or ():
        tel.emit(pid, "net", lease=lease_id, target=target, exit=code if type(code) is int else None, ms=ms)


def _tally(rec: SessionRecord, s: Session, t: Any) -> None:
    """会话结束时把结局抄进记录（运行流水的 session end 用）。t 是端点代理的任务（没注册过即 None）。"""
    rec.usd_milli = int(t.spent_usd_milli) if t is not None else 0
    rec.requests = int(t.requests) if t is not None else 0
    rec.delivered, rec.written, rec.asked_wait = s.delivered, s.written, s.asked_wait
    rec.gate_refusals = dict(s.gate_refusals)


def _progress(ev: Any) -> bool:
    return isinstance(ev, dict) and ev.get("type") == "system" and ev.get("subtype") in PROGRESS_SUBTYPES


def _dump(doc: Any) -> bytes:
    return json.dumps(doc, ensure_ascii=False, sort_keys=True).encode()


def fit_record(transcript: Mapping[str, Any], cap: int = MAX_BLOB) -> bytes:
    """会话记录按 Blob 上限截断（契约 2：超出的截断由采集方负责，保留头尾、置 truncated）。

    没超就原样序列化。超了先截 events、还不够再截 tool_calls：各留头尾、去掉中间，记下原有几条、留了头几条尾几条与
    截断前的字节数。去掉的只是记录里的原文：交付、登记、运行流水与活动记录都另有出处，不受影响。"""
    data = _dump(transcript)
    if len(data) <= cap:
        return data
    doc, total = dict(transcript), len(data)
    cut: dict[str, Any] = {}
    for key in ("events", "tool_calls"):
        items = doc.get(key)
        if not isinstance(items, list) or not items:
            continue
        sizes = [len(_dump(x)) + 2 for x in items]  # 加上列表里的分隔符
        over = len(_dump(doc)) - cap + 4096  # 留出 truncated 一栏的位置
        if over <= 0:
            break
        budget = max(0, sum(sizes) - over)
        head = _take(sizes, budget // 2)
        tail = _take(sizes[head:][::-1], budget - sum(sizes[:head]))
        doc[key] = items[:head] + (items[len(items) - tail :] if tail else [])
        cut[key] = {"total": len(items), "head": head, "tail": tail}
    doc["truncated"] = {"bytes": total, **cut}
    data = _dump(doc)
    if len(data) > cap:  # 头尾之外的栏目本身就超了：只留结局与截断说明
        keep = ("lease", "role", "status", "rounds", "final", "proxy", "truncated")
        data = _dump({k: doc[k] for k in keep if k in doc})
    return data


def _take(sizes: Sequence[int], budget: int) -> int:
    """从头数，加起来不超过 budget 的最多几条。"""
    n, used = 0, 0
    for z in sizes:
        if used + z > budget:
            break
        n, used = n + 1, used + z
    return n


def _ending(rec: SessionRecord) -> dict[str, Any]:
    """运行流水 session end 一条的字段。cli_end 取 CLI 最后一次自报的结束方式（stream-json 的 result.subtype，
    比如 success、error_max_turns、error_max_budget_usd）：第三轮“CLI 超预算”就是靠它认出来的。"""
    ends = [e for e in rec.events if isinstance(e, Mapping) and e.get("type") == "result"]
    cli_end = ends[-1].get("subtype") if ends else None
    return {
        "model": rec.model or None,
        "status": rec.status,
        "outcome": (rec.release or {}).get("outcome"),
        "cli_end": cli_end if isinstance(cli_end, str) else None,
        "exit": rec.exit_codes[-1] if rec.exit_codes else None,
        "rounds": rec.rounds,
        "calls": rec.tool_calls,
        "usd_milli": rec.usd_milli,
        "requests": rec.requests,
        "delivered": rec.delivered,
        "written": rec.written,
        "asked_wait": rec.asked_wait or None,
        "gate_refusals": rec.gate_refusals or None,
    }


def _scope_sig(state: Mapping[str, Any], pid: str) -> tuple[Any, ...]:
    """授权范围的指纹：规则条数与已撤销的下标。范围只追加、撤销只打标记，所以这两样变了范围才变了。"""
    scope = state["problems"][pid]["scope"]
    return (len(scope), tuple(k for k, r in enumerate(scope) if "revoked" in r))


class RegisterRefused(RuntimeError):
    pass


def _track_uses(ev: Mapping[str, Any], open_uses: set[str]) -> None:
    """按 CLI 的事件流记下哪些工具调用还没见到结果：工具宿主那边返回了，CLI 也要把结果记进对话，才算一对完整。"""
    msg = ev.get("message")
    content = msg.get("content") if isinstance(msg, Mapping) else None
    if not isinstance(content, list):
        return
    for c in content:
        if not isinstance(c, Mapping):
            continue
        if ev.get("type") == "assistant" and c.get("type") == "tool_use":
            open_uses.add(str(c.get("id")))
        elif ev.get("type") == "user" and c.get("type") == "tool_result":
            open_uses.discard(str(c.get("tool_use_id")))


def _tool_uses(ev: Mapping[str, Any]) -> int:
    """一条流事件里模型发起的工具调用数（assistant 消息里的 tool_use 块）。"""
    if ev.get("type") != "assistant":
        return 0
    content = (ev.get("message") or {}).get("content") or []
    return sum(1 for c in content if isinstance(c, dict) and c.get("type") == "tool_use")


def _signal(proc: subprocess.Popen[Any] | None, sig: int) -> None:
    if proc is None or proc.poll() is not None:
        return
    if sig == signal.SIGINT and hasattr(proc, "interrupt"):  # 模型容器：信号要送进容器
        proc.interrupt()
        return
    try:
        os.killpg(proc.pid, sig)
    except ProcessLookupError:
        pass


def _terminate(proc: subprocess.Popen[Any]) -> None:
    """终止：SIGTERM 终止进程树（真 CLI 退出码 143），5 秒不退再 SIGKILL。"""
    if hasattr(proc, "terminate") and not isinstance(proc, subprocess.Popen):  # 模型容器：停容器，不只是停客户端
        proc.terminate()
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
        proc.wait(timeout=5)
    except (ProcessLookupError, subprocess.TimeoutExpired):
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def _tail(path: Path, n: int = 800) -> str:
    try:
        data = path.read_bytes()[-n:]
    except OSError:
        return ""
    return data.decode("utf-8", "replace").strip()
