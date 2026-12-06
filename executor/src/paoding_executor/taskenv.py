"""任务级的执行环境（执行模型重做 17 §6；体质变更 006-12、006-13、006-14）。

一道题一个环境，不是一个租约一个：

- **寿命**：从第一次派工活到关题。容器带一个最小的初始进程，不设墙钟；题的墙钟与预算仍由巡查执行，与它无关。
- **按题打标签**：容器、闸门、网络都带题号（`paoding.task`）与这一套数据的标识（`paoding.realm`）。执行层进程
  重启后按这两个标签把在跑的环境认领回来；属主进程死了不算孤儿（`sweep_orphans` 不碰带题号的），
  该不该清由 `tend` 按“题已关或不存在”判。
- **休眠**：题在等人满一段时间就把容器停掉（停而不删），容器的文件系统与工作区都留着；再派工时启动回来。
- **重建**：容器不在了（被清理、宿主重启后被删）就从同一个镜像重建，工作区原样挂回，并且照实告诉调用方。
- **命令到时不杀**：`exec` 等到 `wait_s` 为止；命令没完就转成后台任务接着跑，采集照旧在容器之外。后台任务
  结束时登记为 exec 类，出处的 `tool` 记 `shell:background`。运行中读到的尾部不登记，不能当依据。
- **环境类的失败给原因码与一句人话**（`ExecResult.ended_by`、`reason`、回显末尾的那一行），不再抛成内部错误。

- **出站经出口网关**（17 §7.2；体质变更 006-10）：每个环境一个网关容器（`egress.py`）。执行容器不带自己的网络，
  加入网关容器的网络命名空间；规则由网关装，执行容器没有改网络的能力。网关先于执行容器起；休眠先停执行容器
  再停网关，唤醒反过来。网关没了执行容器就断网，下一次用到时连同执行容器一起重启。
  休眠时把网络让出来（容器服务的地址池有限），唤醒时重建。

- **装包**（17 §6.4；体质变更 006-11）：执行容器里以管理员身份运行，能力只留装系统包要的七项（`PKG_CAPS`），
  `no-new-privileges` 照旧；`system_packages=False` 退回能力全丢（只许 pip）。工作区里预置一个虚拟环境
  （`/workspace/.venv`，看得见镜像里装好的库），每条命令的 `PATH` 先找它，pip 装的东西因此落在工作区、
  重建后还在。新建文件的权限掩码由命令外壳自己定（022）。每条命令结束后，把这条命令期间新建或改过的、
  管理员属主的工作区文件改回工作区的属主（会话后端的那个用户），两边都改得动对方的文件。

本模块只管容器与采集。题现在怎样（关了没有、等人多久了）由组装层经 `tend` 的参数告诉它；执行层不读事件账。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shlex
import subprocess
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from .capture import Capture, Follow
from .compile import CONNECT_ACTIONS, ExecSpec, Limits, ScopeError, split_address, split_target, target_text
from .egress import VERSION as GATEWAY_VERSION
from .runtime import (
    CLEAN_S,
    LABEL,
    LIST_S,
    OWNER,
    ROLE,
    TASK,
    DockerExecutor,
    ExecResult,
    SandboxGone,
    _docker,
    _drop_net,
    _oom_between,
    _teardown,
    _try,
    bind_args,
)

REALM = "paoding.realm"  # 这个环境属于哪一套数据：组装层给的标识，进程重启不变。认领与清扫只认自己这一套的
WAIT_S = 120  # exec 缺省等这么久
WAIT_MAX_S = 600  # 至多可以要求等这么久；再长的转后台，用 jobs 看
ECHO_TASK = 32 * 1024  # 回显上限，超过给头尾并写明全文多长
HIBERNATE_S = 1800.0  # 题等人满这么久就休眠
CLOSE_GRACE_S = 600.0  # 关题后过这么久销毁环境〔占位〕
MISSING_GRACE_S = 120.0  # 本进程认识一个环境满这么久、而题在账上查不到，才按“题不存在”清
ADOPT_EVERY_S = 30.0  # 清扫每轮都来，认领不必每轮都问容器服务：隔这么久问一次（第一轮一定问）
STOP_S = 10  # 停容器的宽限；带初始进程的容器一般立刻就停
JOBS_KEPT = 200  # 结束了的后台任务在表里留这么多条
RUN_MARK = "PD_RUN"  # 每条命令带一个记号（环境变量），停后台任务时按它找进程
GATEWAY_IMAGE = "paoding-gateway:1"  # 出口网关的镜像：要有 python3 与 nft（gateway.Dockerfile）
GATEWAY_READY_S = 20.0
RESOLV = "nameserver 127.0.0.1\noptions ndots:0\n"  # 执行容器的解析配置：只问网关里的转发器
EGRESS_SOURCE = Path(__file__).with_name("egress.py").read_text(encoding="utf-8")
# 经 docker exec 在网关容器里跑的小客户端：把一行请求交给网关的控制口，打印它的应答
_CTL = (
    "import socket,sys\n"
    "s=socket.socket(socket.AF_UNIX);s.settimeout(10);s.connect('/run/pdgw.sock')\n"
    "s.sendall(sys.argv[1].encode()+b'\\n')\n"
    "b=b''\n"
    "while not b.endswith(b'\\n'):\n"
    "    c=s.recv(65536)\n"
    "    if not c: break\n"
    "    b+=c\n"
    "sys.stdout.write(b.decode())\n"
)
_IPV4 = re.compile(r"\d{1,3}(?:\.\d{1,3}){3}")
# 执行容器里的身份与能力（17 §6.4；体质变更 006-11）：管理员身份，能力只留装系统包要的这七项。
# 少了 FSETID 时安装脚本给目录设的置组位会被悄悄丢掉（核对过）；挂载、建设备节点、新命名空间、换根、改网络都没有
PKG_CAPS = ("CHOWN", "DAC_OVERRIDE", "FOWNER", "FSETID", "SETUID", "SETGID", "KILL")
UMASK = "022"  # docker exec 里的掩码跟着容器服务的进程走、各台机器不一样（核对时见过 0000）：命令外壳里自己定
VENV = "/workspace/.venv"  # 工作区里预置的虚拟环境：pip 装的落在工作区，环境重建后还在
BASE_PACKAGES = "/var/lib/paoding/base-packages"  # 建环境时镜像里已有的系统包（env status 据此列出多装的）
OWN_S = 60  # 把属主改回去这一步至多等这么久
# 预置虚拟环境：看得见镜像里装好的库（--system-site-packages）。镜像里的 python 带 pip 时不另装一份
# （省两三秒），bin 里放 pip、pip3 两个转到 `python -m pip` 的小脚本，装的东西照样落在虚拟环境里；
# 不带 pip 时让 venv 自己装。没有 python3 的镜像不建。已经有了（重建、唤醒）不动它
_VENV_SH = rf"""umask {UMASK}
if command -v python3 >/dev/null 2>&1 && [ ! -x {VENV}/bin/python ]; then
  if python3 -c 'import pip' >/dev/null 2>&1; then
    python3 -m venv --without-pip --system-site-packages {VENV} &&
    for n in pip pip3; do
      printf '#!/bin/sh\nexec {VENV}/bin/python -m pip "$@"\n' > {VENV}/bin/$n && chmod 755 {VENV}/bin/$n
    done
  else
    python3 -m venv --system-site-packages {VENV}
  fi
fi
mkdir -p {BASE_PACKAGES.rsplit("/", 1)[0]}
if command -v dpkg-query >/dev/null 2>&1 && [ ! -e {BASE_PACKAGES} ]; then
  dpkg-query -W -f '${{Package}}\n' | sort > {BASE_PACKAGES}
fi
true
"""
# pip 在管理员身份下照常装（装进工作区里的虚拟环境），不提示“以管理员身份运行 pip”，也不去问有没有新版本
_PIP_ENV = ("-e", "PIP_ROOT_USER_ACTION=ignore", "-e", "PIP_DISABLE_PIP_VERSION_CHECK=1")
TASK_LIMITS = Limits(cpu=4.0, mem_mb=8192, pids=1024, wall_s=0)  # 设置层没给值时的缺省；wall_s 在任务级环境里不用
LOG = logging.getLogger("executor.taskenv")

# 命令是怎么结束的（_Run.end_as）→ (ended_by, reason)。左边是执行层自己干的事，不是命令自己的结局
_ENDS = {
    "hibernated": ("hibernated", "hibernated"),
    "stopped": ("stopped", ""),
    "rebuilt": ("killed", "env_rebuilt"),
    "env_lost": ("killed", "env_lost"),
}


class NoSuchJob(LookupError):
    """这道题的环境里没有这个任务号。"""


@dataclass(frozen=True)
class TaskState:
    """组装层答的：这道题现在怎样。exists 为假是账上没有这道题。"""

    exists: bool = True
    closed_s: float | None = None  # 关了多久（秒）；没关是 None
    waiting_s: float | None = None  # 进入等人的状态多久了（秒）；不在等人是 None


def fit(want: Limits, ncpu: int, mem_mb: int) -> tuple[Limits, tuple[str, ...]]:
    """按宿主实际的资源收一下上限：要的核数或内存比宿主有的还多时，那一项取宿主实有的一半。
    返回 (实际用的上限, 取了一半的是哪几项)。宿主的数读不到（给 0）就原样用。"""
    cpu, mem = want.cpu, want.mem_mb
    halved: list[str] = []
    if ncpu > 0 and want.cpu > ncpu:
        cpu = max(0.5, ncpu / 2)
        halved.append("cpu")
    if mem_mb > 0 and want.mem_mb > mem_mb:
        mem = max(64, mem_mb // 2)
        halved.append("mem")
    return replace(want, cpu=cpu, mem_mb=mem), tuple(halved)


def _text(raw: bytes) -> str:
    return raw.decode("utf-8", "replace")


@dataclass
class _Run:
    """一条在环境里起的命令。前台等着的与后台的是同一种东西；转了后台才有任务号。"""

    mark: str
    cmd: str
    cwd: str
    idem_key: str
    started_ms: int
    job: str | None = None
    end_as: str = ""  # 执行层把它停了的话，是因为什么（_ENDS 的键）
    closing: bool = False  # 采集线程已经开始收尾：任务号不能再改
    follow: Follow | None = None
    result: ExecResult | None = None


@dataclass
class _Env:
    pid: str
    sid: str
    seen: float  # 本进程第一次认识它的时刻（单调钟）
    spec: ExecSpec | None = None  # 认领回来、还没有会话来用的环境没有它
    halved: tuple[str, ...] = ()
    created_at: int = 0  # 环境第一次建起来的时刻（毫秒）；0 是还没建过
    hibernations: int = 0
    rebuilds: int = 0
    failures: int = 0  # 连续几次重建不起来
    next_job: int = 1
    jobs: dict[str, dict[str, Any]] = field(default_factory=dict)  # 任务号 → 记录（进状态文件）
    runs: dict[str, _Run] = field(default_factory=dict)  # 在跑的命令（只在内存里）：记号 → _Run
    notices: list[dict[str, Any]] = field(default_factory=list)
    waiters: int = 0  # 有几个调用正等在前台
    lock: threading.RLock = field(default_factory=threading.RLock)  # 生命周期的变动与命令的起步
    book: threading.Lock = field(default_factory=threading.Lock)  # 任务表、通知、状态文件


class TaskEnvs:
    """这一套数据名下的任务级环境。`ex` 是同一个进程里的执行器：建网络、起闸门、采集的落盘位置都用它的。

    realm：这一套数据的标识（组装层给，进程重启不变；只取字母数字）。
    state_dir：每个环境一个小的状态文件（计数与后台任务表），重启后认领时读回。不给就只在内存里。"""

    def __init__(
        self,
        ex: DockerExecutor,
        realm: str,
        state_dir: str | Path | None = None,
        host: Callable[[], tuple[int, int]] | None = None,
        gateway_image: str = GATEWAY_IMAGE,
        wan: str | None = None,
        resolvers: list[str] | None = None,
        system_packages: bool = True,
        keep_s: int | None = None,
        companions: tuple[str, ...] = (),
    ):
        """gateway_image：出口网关的镜像。wan：网关够到外面用的那张网络；不给就每个环境自己建一张（`<sid>-out`，
        只在有本机容器之外的目标时才建）。resolvers：网关向上游解析时问谁；不给就用容器服务配给它的。
        后两项是给已经有专用出口网络的部署与测试用的。
        system_packages：执行容器以管理员身份、带装系统包的七项能力运行（缺省）；关掉即能力全丢、只许 pip
        （体质变更 006-11 的撤回办法）。改了只对之后建起来的环境起作用。
        keep_s：名字解析出的地址放行多久（秒），不给是网关的缺省（6 小时）；测试“地址换了，旧地址到期不通”时给短的。
        companions：伴随服务，部署登记的本机容器名（例如连评测台的中继）。规则里写到它时按本机容器办，不论那一刻它
        在不在；建环境时它还没起、或后来被删了同名重建（旧容器连同它在任务网络上的那一头一起没了），`tend`
        每轮把它接回需要它的环境。授权照旧只看规则：登记了不等于放行。"""
        self.ex = ex
        self.realm = re.sub(r"[^A-Za-z0-9]", "", realm)[:16]
        if not self.realm:
            raise ValueError("realm 要有字母或数字：它是认领与清扫时分清“是不是我这一套”的依据")
        self.state_dir = Path(state_dir) if state_dir else None
        if self.state_dir:
            self.state_dir.mkdir(parents=True, exist_ok=True)
        self._host = host or _host_resources
        self.gateway_image, self.wan, self.resolvers = gateway_image, wan, resolvers
        self.system_packages = system_packages
        self.keep_s = keep_s
        self.companions = frozenset(c.lower() for c in companions)
        self.reserved: tuple[int, ...] = ()  # 焚决自己的服务口（组装层起完服务之后填）：到私网地址的这些口硬拒
        etc = self.state_dir or Path(tempfile.mkdtemp(prefix="pd-te-"))
        self._resolv = etc / "resolv.conf"  # 所有环境共用一份，只读挂进执行容器
        self._resolv.write_text(RESOLV, encoding="utf-8")
        os.chmod(self._resolv, 0o644)
        self._envs: dict[str, _Env] = {}
        self._table = threading.Lock()
        self._clock = time.monotonic
        self._adopted_at: float | None = None

    # ---------- 名字与状态 ----------

    def sid_of(self, pid: str) -> str:
        """环境的名字只由题号与这一套数据的标识定：重启后、重建后都是它。"""
        slug = re.sub(r"[^A-Za-z0-9]+", "-", pid).strip("-")[:24] or "t"
        return f"pdt-{self.realm}-{slug}-{hashlib.sha256(pid.encode()).hexdigest()[:6]}"

    def _labels(self, env: _Env) -> list[str]:
        pairs = ((LABEL, env.sid), (OWNER, f"task:{self.realm}"), (TASK, env.pid), (REALM, self.realm))
        return [x for k, v in pairs for x in ("--label", f"{k}={v}")]

    def _known(self, pid: str) -> _Env:
        with self._table:
            env = self._envs.get(pid)
            if env is None:
                env = self._envs[pid] = _Env(pid, self.sid_of(pid), self._clock())
                self._load(env)
            return env

    def _env(self, pid: str) -> _Env:
        env = self._envs.get(pid)
        if env is None or env.spec is None:
            raise SandboxGone(f"题 {pid} 还没有执行环境：先 ensure")
        return env

    @staticmethod
    def _states(*names: str) -> list[str]:
        """各个容器的状态，一次问完：running | stopped | missing | unknown（容器服务没答）。"""
        p = _try("inspect", "--type", "container", "--format", "{{.Name}} {{.State.Status}}", *names, timeout=LIST_S)
        if p is None:
            return ["unknown"] * len(names)
        got = dict(line.lstrip("/").split(" ", 1) for line in p.stdout.decode().splitlines() if " " in line)
        return ["missing" if n not in got else "running" if got[n] == "running" else "stopped" for n in names]

    def _state(self, sid: str) -> str:
        return self._states(sid)[0]

    # ---------- 状态文件 ----------

    def _file(self, env: _Env) -> Path | None:
        return self.state_dir / f"{env.sid}.json" if self.state_dir else None

    def _save(self, env: _Env) -> None:
        """调用方拿着 env.book。"""
        f = self._file(env)
        if f is None:
            return
        keep = sorted(env.jobs, key=_job_no)
        for j in [j for j in keep if env.jobs[j]["state"] != "running"][:-JOBS_KEPT]:
            del env.jobs[j]
        body = {
            "pid": env.pid,
            "sid": env.sid,
            "created_at": env.created_at,
            "hibernations": env.hibernations,
            "rebuilds": env.rebuilds,
            "next_job": env.next_job,
            "jobs": env.jobs,
            "notices": env.notices,
        }
        tmp = f.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(body, ensure_ascii=False, sort_keys=True), encoding="utf-8")
            os.replace(tmp, f)
        except OSError as e:
            LOG.warning("环境 %s 的状态文件没写成（%s）：重启后它的后台任务表读不回来", env.sid, type(e).__name__)

    def _load(self, env: _Env) -> None:
        """读回上一个进程留下的状态。那时在跑的后台任务，采集已经随那个进程没了：标成丢失，照实说。"""
        f = self._file(env)
        if f is None or not f.exists():
            return
        try:
            body = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(body, dict) or body.get("pid") != env.pid:
            return
        try:
            created = int(body.get("created_at", 0))
            counts = int(body.get("hibernations", 0)), int(body.get("rebuilds", 0)), int(body.get("next_job", 1))
            jobs = {str(k): dict(v) for k, v in dict(body.get("jobs", {})).items()}
            notices = [dict(n) for n in body.get("notices", [])]
            if any(not isinstance(r.get("started_at"), int) or "state" not in r for r in jobs.values()):
                raise ValueError("任务表缺字段")
        except (TypeError, ValueError):  # 文件坏了：当它没有。计数从零起，任务号可能与旧的重，留档不受影响
            LOG.warning("环境 %s 的状态文件读不懂，按没有处理", env.sid)
            return
        env.created_at, env.jobs, env.notices = created, jobs, notices
        env.hibernations, env.rebuilds, env.next_job = counts
        lost = sorted((j for j, r in env.jobs.items() if r["state"] == "running"), key=_job_no)
        for j in lost:
            env.jobs[j].update(state="lost", ended_by="killed", reason="env_lost")
        if lost:
            env.notices.append(
                {
                    "kind": "jobs_lost",
                    "jobs": lost,
                    "reason": "env_lost",
                    "text": f"执行层的进程重启过，这些后台任务的输出采集丢了：{'、'.join(lost)}。它们也许还在环境里跑着"
                    "（用 ps 看），也许已经结束；重启之后的输出没有留档，不能当依据。需要的话重新起",
                }
            )
            with env.book:
                self._save(env)

    # ---------- 建、接上、唤醒、休眠、重建、销毁 ----------

    def ensure(self, pid: str, spec: ExecSpec) -> dict[str, Any]:
        """派工时调：让这道题的环境处在能用的状态，返回 {sid, how, limits, halved}。

        how：created 第一次建；running 本来就在跑；adopted 上一个进程留下的、接上了；woke 休眠中、启动回来了；
        rebuilt 不在了、从镜像重建了（工作区原样挂回）。出站规则与在跑的不同就把闸门对齐过去。"""
        env = self._known(pid)
        with env.lock:
            limits, env.halved = fit(spec.limits, *self._host())
            env.spec = replace(spec, limits=limits)
            how = self._bring_up(env)
            return {"sid": env.sid, "how": how, "limits": limits, "halved": list(env.halved)}

    def _bring_up(self, env: _Env) -> str:
        """调用方拿着 env.lock，env.spec 已有。容器服务没答、建不起来都照常抛出。"""
        assert env.spec is not None
        sid = env.sid
        state, gate = self._both(env)
        if "unknown" in (state, gate):
            raise RuntimeError("容器服务没有应答")
        if state == "running" and gate == "running" and self._speaks(f"{sid}-gw"):
            known = sid in self.ex._live
            self._sync(env)
            return "running" if known else "adopted"
        if state != "missing" and gate != "missing" and self._wake(env, state == "running"):
            return "woke"
        first = env.created_at == 0
        self._create(env)
        if first:
            return "created"
        env.rebuilds += 1
        with env.book:
            self._save(env)
        return "rebuilt"

    def _identity(self) -> list[str]:
        """执行容器的身份与能力：管理员身份加装包的七项能力；关掉装系统包时能力全丢（1b 的做法）。"""
        if not self.system_packages:
            return ["--cap-drop", "ALL"]
        return ["--user", "0:0", "--cap-drop", "ALL", *(x for c in PKG_CAPS for x in ("--cap-add", c))]

    def _prepare(self, env: _Env) -> None:
        """容器刚起来：预置虚拟环境、记下镜像里已有的系统包。做不成不算环境起不来（镜像里可能就没有 python3）：
        记一笔日志，命令照常能跑，只是 pip 装的会落进容器的系统里。"""
        started = time.time()
        p = _try("exec", "-u", "0", env.sid, "sh", "-c", _VENV_SH, timeout=120)
        if p is None or p.returncode != 0:
            LOG.warning("任务级环境 %s 没能预置虚拟环境：%s", env.sid, _text(p.stderr)[-200:] if p else "超时")
        self._own(env, started)

    def _owner(self, env: _Env) -> str | None:
        """工作区的属主（会话后端的那个用户）。是管理员、或读不到时不改：两边本来就是同一个身份。"""
        spec = env.spec
        try:
            st = os.stat(spec.workspace) if spec is not None else None
        except OSError:
            return None
        return None if st is None or st.st_uid == 0 else f"{st.st_uid}:{st.st_gid}"

    def _own(self, env: _Env, since_s: float) -> None:
        """把 since_s 以来新建或改过的、管理员属主的工作区文件改回工作区的属主（17 §6.1 的 Q15）。
        只改状态改变时间不早于这一刻（往前留一秒）的；只在工作区这一个文件系统里找；不跟符号链接，
        符号链接改它自己。环境已经停了、没有这几个命令时不报错：下一条命令结束时会再改。"""
        owner = self._owner(env)
        if owner is None or not self.system_packages:
            return
        t = max(0, int(since_s) - 1)
        script = f"find /workspace -xdev -newerct @{t} -uid 0 -exec chown -h {owner} {{}} + 2>/dev/null; true"
        _try("exec", "-u", "0", env.sid, "sh", "-c", script, timeout=OWN_S)

    def _both(self, env: _Env) -> tuple[str, str]:
        """(执行容器的状态, 网关的状态)，一次问完。"""
        a, b = self._states(env.sid, f"{env.sid}-gw")
        return a, b

    def _create(self, env: _Env) -> None:
        """从镜像起一个新的：先网关，后执行容器。先把这个名字名下的残留（半成品、停着的旧容器、网络）拆干净；
        失败时同样拆干净再抛。"""
        spec = env.spec
        assert spec is not None
        sid, gw, lim = env.sid, f"{env.sid}-gw", spec.limits
        self.ex._live.pop(sid, None)
        _teardown(sid)
        labels = self._labels(env)
        try:
            self.ex._network(f"{sid}-net", labels)
            cfg: dict[str, Any] = {} if self.resolvers is None else {"resolvers": self.resolvers}
            if self.keep_s is not None:
                cfg["keep_s"] = self.keep_s
            _docker(
                "run",
                "-d",
                "--name",
                gw,
                *labels,
                "--label",
                f"{ROLE}=gate",
                "--network",
                f"{sid}-net",
                "--cap-drop",
                "ALL",
                "--cap-add",
                "NET_ADMIN",  # 装规则、给自己的连接打标记要它；只有网关有
                "--security-opt",
                "no-new-privileges",
                "--read-only",
                "--tmpfs",
                "/run",
                "--pids-limit",
                "256",
                "--memory",
                "128m",
                "--stop-timeout",
                "1",
                self.gateway_image,
                "python3",
                "-u",
                "-c",
                EGRESS_SOURCE,
                "serve",
                json.dumps(cfg, sort_keys=True),
            )
            self._gateway_ready(gw)
            self._sync(env)
            _docker(
                "run",
                "-d",
                "--init",  # 最小的初始进程：停的时候立刻就停，不等满强制终止的宽限（17 §6.2）
                "--name",
                sid,
                *labels,
                "--label",
                f"{ROLE}=sandbox",
                "--network",
                f"container:{gw}",  # 没有自己的网络：用网关的，出站全经网关的规则
                *self._identity(),
                "--security-opt",
                "no-new-privileges",
                "--pids-limit",
                str(lim.pids),
                "--memory",
                f"{lim.mem_mb}m",
                "--cpus",
                str(lim.cpu),
                "--env",
                "HOME=/tmp",
                "-w",
                "/workspace",
                *bind_args(spec.workspace, "/workspace"),
                *bind_args(self._resolv, "/etc/resolv.conf", readonly=True),
                spec.image,
                "sleep",
                "infinity",  # 寿命不由任何时限定：活到被停、被删
            )
            self._prepare(env)
        except BaseException:
            self.ex._live.pop(sid, None)
            _teardown(sid)
            raise
        if env.created_at == 0:
            env.created_at = int(time.time() * 1000)
            with env.book:
                self._save(env)

    def _wake(self, env: _Env, sandbox_up: bool) -> bool:
        """两个容器都还在、但不都在跑：休眠着（都停了），或者网关没了而执行容器还在跑。先起网关，再起执行容器。
        起不来返回 False，调用方就重建。sandbox_up：执行容器还在跑（它已经断网了），先把它停下。"""
        sid, gw = env.sid, f"{env.sid}-gw"
        if sandbox_up:
            runs = self._halt_runs(env, "env_lost")
            _try("stop", "-t", str(STOP_S), sid, timeout=STOP_S + CLEAN_S)
            self._settle_runs(runs)
        try:
            _try("stop", "-t", "1", gw, timeout=CLEAN_S)
            self._drop_nets(env)
            self.ex._network(f"{sid}-net", self._labels(env))
            _docker("network", "connect", f"{sid}-net", gw)
            _docker("start", gw)
            self._gateway_ready(gw)
            if not self._speaks(gw):
                raise RuntimeError("在跑的出口网关是旧版本的程序")  # 程序随容器的启动命令定死：只能重建
            self._sync(env)
            _docker("start", sid)
        except (subprocess.SubprocessError, RuntimeError, OSError) as e:
            LOG.warning("任务级环境 %s 启动不回来（%s），改为重建", sid, type(e).__name__)
            return False
        return True

    def _speaks(self, gw: str) -> bool:
        """这个网关跑的程序与本进程的是不是同一版。上一个版本的执行层留下的环境，网关的程序是旧的
        （程序随容器的启动命令传进去），放行表的写法对不上：这种环境只能重建。"""
        return (self._ctl(gw, {"op": "ping"}) or {}).get("version") == GATEWAY_VERSION

    def _gateway_ready(self, gw: str) -> None:
        end = time.monotonic() + GATEWAY_READY_S
        while not (self._ctl(gw, {"op": "ping"}) or {}).get("ok"):
            if time.monotonic() > end or self._state(gw) != "running":
                tail = _try("logs", "--tail", "5", gw, timeout=LIST_S)
                said = (tail.stdout + tail.stderr).decode("utf-8", "replace")[-300:] if tail is not None else ""
                raise RuntimeError(f"出口网关没有起来：{said.strip() or '没有输出'}")
            time.sleep(0.2)

    @staticmethod
    def _ctl(gw: str, req: dict[str, Any]) -> dict[str, Any] | None:
        """问网关的控制口。没问到（容器不在、超时、应答不成形）返回 None。"""
        p = _try("exec", gw, "python3", "-c", _CTL, json.dumps(req, ensure_ascii=False), timeout=15)
        if p is None or p.returncode != 0:
            return None
        try:
            out = json.loads(p.stdout)
        except ValueError:
            return None
        return out if isinstance(out, dict) else None

    def _plan(self, spec: ExecSpec) -> dict[str, Any]:
        """这份授权编出来的放行表：名字 → 端口区间、其中哪些是本机题目容器、写明地址的、要不要够到外面的那张网络。
        端口区间是 [低, 高]；单个端口是低等于高。"""
        hosts: dict[str, set[tuple[int, int]]] = {}
        rules = spec.egress_rules or tuple((addr, ("connect",)) for addr in spec.egress_allow)
        for addr, actions in rules:
            if CONNECT_ACTIONS & set(actions):  # 只写了别的动作的规则不开通路
                host, lo, hi = split_target(addr)
                hosts.setdefault(host.lower(), set()).add((lo, hi))
        local = sorted(
            h
            for h in hosts
            if not _IPV4.fullmatch(h)
            and (h in self.companions or _docker("inspect", "--type", "container", h, check=False).returncode == 0)
        )
        packages = set()
        for addr in spec.packages:  # 包源：一律按外面的名字解析，不当本机容器；只认写明端口的
            host, port = split_address(addr)
            hosts.setdefault(host.lower(), set()).add((port, port))
            packages.add(host.lower())
        static = sorted([h, lo, hi] for h, ports in hosts.items() if _IPV4.fullmatch(h) for lo, hi in ports)
        names = {h: [list(x) for x in sorted(ports)] for h, ports in sorted(hosts.items()) if not _IPV4.fullmatch(h)}
        return {
            "names": names,
            "local": sorted(set(local) - packages),
            "static": static,
            "packages": sorted(h for h in packages if not _IPV4.fullmatch(h)),
            "routed": bool(static or set(names) - (set(local) - packages)),
            "targets": sorted(target_text(h, lo, hi) for h, ports in hosts.items() for lo, hi in ports),
        }

    def _sync(self, env: _Env) -> None:
        """网关在跑：把网络与放行表对齐到 env.spec，登记进执行器的在册表。范围加了、撤了都走这里，不动执行容器。"""
        spec = env.spec
        assert spec is not None
        sid, gw, net = env.sid, f"{env.sid}-gw", f"{env.sid}-net"
        plan = self._plan(spec)
        was = self.ex._live.get(sid, {})
        for host in plan["local"]:
            _docker("network", "connect", "--alias", host, net, host, check=False)  # 已经接着的不算错
        for host in set(was.get("local", [])) - set(plan["local"]):
            _try("network", "disconnect", "-f", net, host, timeout=CLEAN_S)
        out = self.wan or f"{sid}-out"
        attached = self._attached(gw)
        if plan["routed"] and out not in attached:
            if self.wan is None and _docker("network", "inspect", out, check=False).returncode != 0:
                _docker("network", "create", *self._labels(env), out)
            _docker("network", "connect", out, gw)
        elif not plan["routed"] and out in attached:
            _try("network", "disconnect", "-f", out, gw, timeout=CLEAN_S)
            if self.wan is None:
                _drop_net(out, CLEAN_S)
        req = {
            "op": "set",
            "private_ok": plan["packages"],
            "reserved": list(self.reserved),
            "hosts": self._host_side(gw),
        }
        ans = self._ctl(gw, {**req, **{k: plan[k] for k in ("names", "local", "static")}})
        if not (ans or {}).get("ok"):
            raise RuntimeError(f"出口网关没有收下放行表：{ans}")
        self.ex._live[sid] = {
            "spec": spec,
            "net": net,
            "up": None,
            "targets": plan["targets"],
            "local": plan["local"],
            "gate_of": {},
            "gates": [],
            "gateway": gw,
            "lease": "",
            "mounted": True,
            "labels": self._labels(env),
            "deadline": None,
            "task": env.pid,
        }

    @staticmethod
    def _attached(name: str) -> set[str]:
        fmt = "{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}"
        p = _docker("inspect", "--type", "container", "--format", fmt, name, check=False)
        return set(p.stdout.decode().split()) if p.returncode == 0 else set()

    @staticmethod
    def _networks(name: str) -> set[str] | None:
        """容器接着的网络；None：容器不在（或容器服务没答）。"""
        fmt = "{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}"
        p = _try("inspect", "--type", "container", "--format", fmt, name, timeout=LIST_S)
        return set(p.stdout.decode().split()) if p is not None and p.returncode == 0 else None

    def _host_side(self, gw: str) -> list[str]:
        """网关接着的每张网络在宿主那一头的地址。缺省路由上的那一个网关自己认得出，其余的认不出，
        所以由这里告诉它：这些地址一律不放行，规则里写了也不放行。"""
        nets = sorted(self._attached(gw))
        if not nets:
            return []
        p = _docker("network", "inspect", "--format", "{{range .IPAM.Config}}{{.Gateway}} {{end}}", *nets, check=False)
        return sorted({x for x in p.stdout.decode().split() if _IPV4.fullmatch(x)})

    def _drop_nets(self, env: _Env) -> None:
        """把这个环境自己的网络让出来（网关已经停了）：先把网关从上面摘下来，再删。目标容器只摘网，不删。
        容器服务的地址池只够建几十张网络：休眠着的环境不该占着。"""
        gw = f"{env.sid}-gw"
        for net in sorted(self._attached(gw)):
            _try("network", "disconnect", "-f", net, gw, timeout=CLEAN_S)
        for net in (f"{env.sid}-net", f"{env.sid}-out"):
            if _docker("network", "inspect", net, check=False).returncode == 0:
                _drop_net(net, CLEAN_S)

    def _halt_runs(self, env: _Env, why: str) -> list[_Run]:
        """环境要停、要重建、要销毁之前：给在跑的命令记下是因为什么停的。返回它们，调用方停了容器之后再等它们收尾。"""
        with env.book:
            runs = [r for r in env.runs.values() if not r.closing]
            for r in runs:
                r.end_as = r.end_as or why
        return runs

    @staticmethod
    def _settle_runs(runs: list[_Run]) -> None:
        """容器已经停了：等各条命令的采集收尾（登记留档）。还不收场的把本进程这一头掐掉。"""
        for r in runs:
            f = r.follow
            if f is not None and not f.wait(30):
                f.cut()
                f.wait(15)

    def hibernate(self, pid: str) -> list[str]:
        """休眠：停掉容器（不删），文件系统与工作区都留着。在跑的后台任务会被停掉：到那一刻为止的输出照常
        登记留档，结束方式是“因环境休眠中止”；再开工时的第一条工具返回里说明。返回被停掉的任务号。"""
        return self._hibernate(pid, if_idle=False) or []

    def _hibernate(self, pid: str, if_idle: bool) -> list[str] | None:
        """None：什么也没做（环境不在跑；或 if_idle 为真而有调用正等在前台）。"""
        env = self._envs.get(pid)
        if env is None:
            return None
        with env.lock:  # 命令的起步也拿这把锁：下面看到没有人等，就不会有命令在停的半路起来
            if (if_idle and env.waiters) or self._state(env.sid) != "running":
                return None
            runs = self._halt_runs(env, "hibernated")
            _try("stop", "-t", str(STOP_S), env.sid, timeout=STOP_S + CLEAN_S)  # 先停执行环境，再停网关
            self._settle_runs(runs)  # 命令收尾时还要问网关这一段访问过哪里：网关在它之后停
            _try("stop", "-t", "1", f"{env.sid}-gw", timeout=CLEAN_S)
            self._drop_nets(env)
            self.ex._live.pop(env.sid, None)
            jobs = sorted((r.job for r in runs if r.job), key=_job_no)
            with env.book:
                env.hibernations += 1
                if jobs:
                    kept = [env.jobs[j].get("artifact") for j in jobs]
                    refs = "、".join(a for a in kept if a) or "没有登记成"
                    env.notices.append(
                        {
                            "kind": "hibernated",
                            "jobs": jobs,
                            "artifacts": kept,
                            "reason": "hibernated",
                            "text": f"这些后台任务因为执行环境休眠被停了：{'、'.join(jobs)}。"
                            f"到被停为止的输出已经留档（编号 {refs}）。需要的话重新起",
                        }
                    )
                self._save(env)
            return jobs

    def rebuild(self, pid: str) -> dict[str, Any]:
        """智能体自己叫一次重建（环境被它自己弄坏了）：从镜像起，工作区原样挂回。在跑的命令都会停。"""
        env = self._env(pid)
        with env.lock:
            runs = self._halt_runs(env, "rebuilt")
            _try("stop", "-t", str(STOP_S), env.sid, timeout=STOP_S + CLEAN_S)
            self._settle_runs(runs)
            self.ex._live.pop(env.sid, None)
            _teardown(env.sid)
            self._create(env)
            env.rebuilds += 1
            env.failures = 0
            with env.book:
                self._save(env)
            return self.status(pid)

    def destroy(self, pid: str) -> None:
        """题关了：销毁环境（容器、闸门、网络、状态文件）。工作区不在这里管。幂等。"""
        with self._table:
            env = self._envs.pop(pid, None)
        if env is None:
            env = _Env(pid, self.sid_of(pid), self._clock())
        with env.lock:
            runs = self._halt_runs(env, "stopped")
            if runs:
                _try("stop", "-t", str(STOP_S), env.sid, timeout=STOP_S + CLEAN_S)
                self._settle_runs(runs)
            self.ex._live.pop(env.sid, None)
            _teardown(env.sid)
            f = self._file(env)
            if f is not None:
                f.unlink(missing_ok=True)

    # ---------- 认领与清扫 ----------

    def adopt(self) -> list[str]:
        """认领：容器服务里带着这一套数据的标识与题号、而本进程还不认识的环境，记到名下。返回认领到的题号。
        只是记下；闸门与在册表等下一次 ensure（有会话来用）时再接上。不抛：容器服务没答的那一半就跳过。

        不只看执行容器：环境名下的闸门与网络也算（执行容器被外面删了、或上一次销毁没拆干净时，剩下的就是它们）。
        认领了，题关了之后 `tend` 才会把它们清掉；孤儿清扫不碰带题号的。"""
        fmt = f'{{{{.Label "{LABEL}"}}}}\t{{{{.Label "{TASK}"}}}}'
        mine = ("--filter", f"label={REALM}={self.realm}", "--format", fmt)
        got: set[str] = set()
        for listing in (("ps", "-a"), ("network", "ls")):
            p = _try(*listing, *mine, timeout=LIST_S)
            if p is None or p.returncode != 0:
                continue
            for line in p.stdout.decode().splitlines():
                sid, _, pid = line.partition("\t")
                pid = pid.strip()
                if pid and sid == self.sid_of(pid) and pid not in self._envs:  # 名字对不上题号的不是我建的
                    self._known(pid)
                    got.add(pid)
        return sorted(got)

    def tend(
        self,
        view: Callable[[str], TaskState | None],
        hibernate_s: float = HIBERNATE_S,
        close_grace_s: float = CLOSE_GRACE_S,
    ) -> list[str]:
        """清扫钩子用，每轮调一次：先认领，再逐个环境问组装层“这道题现在怎样”，照答案办——

          题不存在（并且本进程认识这个环境已满 MISSING_GRACE_S）→ 销毁；
          题关了满 close_grace_s → 销毁；
          题在等人满 hibernate_s、环境在跑、没有调用正等在前台 → 休眠。

        view 答 None（不知道）或出错：这一轮不碰这个环境。不抛。返回这一轮动过的环境名。"""
        now = self._clock()
        if self._adopted_at is None or now - self._adopted_at >= ADOPT_EVERY_S:
            self._adopted_at = now
            self.adopt()
        self._mend()
        out: list[str] = []
        for pid, env in sorted(self._envs.items()):
            try:
                st = view(pid)
            except Exception:  # noqa: BLE001  查询函数是别人给的：它出错就当“不知道”，不碰
                continue
            if st is None:
                continue
            try:
                gone = not st.exists and self._clock() - env.seen >= MISSING_GRACE_S
                if gone or (st.closed_s is not None and st.closed_s >= close_grace_s):
                    self.destroy(pid)
                    out.append(env.sid)
                elif st.exists and st.closed_s is None and st.waiting_s is not None and st.waiting_s >= hibernate_s:
                    if self._hibernate(pid, if_idle=True) is not None:
                        out.append(env.sid)
            except Exception as e:  # noqa: BLE001  一个环境没办成不耽误别的，也不带倒巡查
                LOG.warning("任务级环境 %s 这一轮没有料理成（%s）", env.sid, type(e).__name__)
        return out

    def _mend(self) -> list[str]:
        """伴随服务不在它该在的任务网络上（建环境时还没起；后来被删了同名重建）：接回去，别名还是它的名字。
        只看在跑、规则里写到它的环境；正在建、休眠、对齐的环境（拿着锁）这一轮跳过，它们自己会对齐。
        每轮每个伴随服务至多问一次容器服务。不抛。返回接回的“网络 服务名”。"""
        if not self.companions:
            return []
        nets: dict[str, set[str] | None] = {}  # 伴随服务 → 它现在接着的网络；None：容器现在不在，等它起来
        out: list[str] = []
        for _, env in sorted(self._envs.items()):
            if not env.lock.acquire(blocking=False):
                continue
            try:
                live = self.ex._live.get(env.sid) or {}
                for host in sorted(set(live.get("local", [])) & self.companions):
                    if host not in nets:
                        nets[host] = self._networks(host)
                    have = nets[host]
                    if have is None or live["net"] in have:
                        continue
                    p = _try("network", "connect", "--alias", host, live["net"], host, timeout=CLEAN_S)
                    if p is not None and p.returncode == 0:
                        have.add(live["net"])
                        LOG.info("伴随服务 %s 不在 %s 上（建环境时还没起，或后来重建过）：已接回", host, live["net"])
                        out.append(f"{live['net']} {host}")
            finally:
                env.lock.release()
        return out

    def close(self) -> None:
        """进程正常退出：在跑的环境停下（不删）。题还没关，下一个进程认领回来接着用。"""
        for pid in sorted(self._envs):
            try:
                self.hibernate(pid)
            except Exception as e:  # noqa: BLE001
                LOG.warning("退出时没能停下任务级环境 %s（%s）", self.sid_of(pid), type(e).__name__)

    def __enter__(self) -> TaskEnvs:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ---------- 命令 ----------

    def exec(
        self,
        pid: str,
        cmd: str,
        idem_key: str,
        wait_s: int = WAIT_S,
        background: bool = False,
        cwd: str = "/workspace",
    ) -> ExecResult:
        """在这道题的环境里跑一条命令，至多等 wait_s 秒（上限 WAIT_MAX_S）。到时不杀：转成后台任务接着跑，
        返回任务号与到此刻的输出（ended_by 为 background）。background 为真直接放后台。

        环境不在了：当场重建，这条命令不执行，返回 ended_by 为 not_run、reason 为 env_rebuilt（重建不起来是
        env_lost），回显里是给智能体的那句话。不抛 SandboxGone。"""
        env = self._env(pid)
        wait = 0 if background else max(1, min(int(wait_s), WAIT_MAX_S))
        with env.lock:
            down = self._ready(env)
            if down is not None:
                return self._with_notices(env, down)
            run = self._start(env, cmd, cwd, idem_key)
            with env.book:
                env.waiters += 1
        follow = run.follow
        assert follow is not None
        try:
            finished = follow.wait(wait)
            if not finished:
                with env.book:
                    if not run.closing:  # 还在跑：给任务号，从此它是后台任务
                        run.job = f"j_{env.next_job}"
                        env.next_job += 1
                        env.jobs[run.job] = {
                            "cmd": cmd[:400],
                            "cwd": cwd,
                            "state": "running",
                            "started_at": run.started_ms,
                        }
                        self._save(env)
                if run.job is None:  # 正好在这一刻结束了：等它收尾，按前台结果返回
                    finished = follow.wait(120)
        finally:
            with env.book:
                env.waiters -= 1
        if run.job is not None:
            tail, total = follow.tail(ECHO_TASK)
            head = f"…[到现在共 {total} 字节，这里是最后 {len(tail)} 字节]…\n" if total > len(tail) else ""
            said = (
                f"\n[执行层：这条命令还在跑，已转到后台，任务号 {run.job}。到现在的输出如上。"
                "用 jobs 看它；这里读到的不是留档，不能当依据]"
            )
            return self._with_notices(
                env,
                ExecResult(None, "", None, head + _text(tail) + said, total > len(tail), {}, "background", job=run.job),
            )
        if run.result is None:
            raise RuntimeError(
                f"命令的采集没有收尾：{follow.error!r}" if finished else "命令结束了，但采集迟迟没有收尾"
            )
        r = run.result
        if r.reason == "env_lost":  # 环境在这条命令运行期间没了：现在就把它弄回来，免得下一条再碰一次壁
            with env.lock:
                again = self._ready(env)
            if again is None:
                r.output += "\n[执行层：执行环境已经恢复，可以接着用]"
            elif again.reason == "env_rebuilt":
                r.output += "\n[执行层：执行环境已经重建好：工作区的文件都在，装在工作区里的东西都在，装进系统的要重装]"
            else:
                r.output += "\n" + again.output
        return self._with_notices(env, r)

    def _ready(self, env: _Env) -> ExecResult | None:
        """调用方拿着 env.lock。环境能用返回 None（停着的会启动回来）；不在了就重建，返回“这条没执行”的结果。"""
        if self._both(env) == ("running", "running") and env.sid in self.ex._live:
            return None
        try:
            how = self._bring_up(env)
        except Exception as e:  # noqa: BLE001  起不来的原因各式各样：一律变成给智能体的那句话，不抛成内部错误
            env.failures += 1
            LOG.warning("任务级环境 %s 起不来（第 %d 次）：%s", env.sid, env.failures, type(e).__name__)
            said = (
                f"[执行层：执行环境起不来：{_brief(e)}。系统在重试，这是第 {env.failures} 次。"
                "刚才这条命令没有执行；你可以先做不需要执行的事，过一会儿再发]"
            )
            return ExecResult(None, "", None, said, False, {}, "not_run", "env_lost")
        env.failures = 0
        if how != "rebuilt":
            return None
        said = (
            "[执行层：执行环境没了（被清理了，或者宿主重启了）。已经重建好：工作区的文件都在，"
            "装在工作区里的东西都在，装进系统的要重装。刚才这条命令没有执行，请重发]"
        )
        return ExecResult(None, "", None, said, False, {}, "not_run", "env_rebuilt")

    def _start(self, env: _Env, cmd: str, cwd: str, idem_key: str) -> _Run:
        run = _Run(uuid.uuid4().hex, cmd, cwd, idem_key, int(time.time() * 1000))
        inner = (
            f"umask {UMASK}; "
            f"if [ -x {VENV}/bin/python ]; then export VIRTUAL_ENV={VENV} PATH={VENV}/bin:$PATH; fi; "
            f"exec 2>&1; exec sh -c {shlex.quote(cmd)}"
        )
        argv = ["docker", "exec", "-e", f"{RUN_MARK}={run.mark}", *_PIP_ENV, "-w", cwd, env.sid, "sh", "-c", inner]
        cap = Capture(self.ex.max_capture, self.ex.spool_dir)
        with env.book:
            env.runs[run.mark] = run
        try:
            run.follow = Follow(argv, cap, on_end=lambda f: self._finish(env, run, f))
        except BaseException:
            with env.book:
                env.runs.pop(run.mark, None)
            cap.close()
            raise
        return run

    def _finish(self, env: _Env, run: _Run, follow: Follow) -> None:
        """采集线程里：命令结束了（自己结束，或被停掉）。定结束方式，写 Blob，登记留档，记进任务表，发通知。"""
        try:
            with env.book:
                run.closing = True
                job, end_as = run.job, run.end_as
            spec = env.spec
            assert spec is not None
            code, ended_s = follow.code, time.time()
            started_s = run.started_ms / 1000
            self._own(env, started_s)  # 先改属主再交回结果：会话后端拿到结果时就改得动这条命令写的文件
            ended_by, reason = "exit", ""
            if end_as:
                (ended_by, reason), code = _ENDS[end_as], None
            elif code == 137 and _oom_between(env.sid, started_s, ended_s + 1):
                ended_by, reason = "oom", "mem_limit"
            elif code != 0 and self._state(env.sid) != "running":  # 不是命令自己的事：环境在它运行期间没了
                ended_by, reason, code = "killed", "env_lost", None
            elif code is not None and (code == 137 or code < 0):
                ended_by = "killed"
            cap = follow.cap
            with follow.lock:
                size, cut = cap.stored, cap.truncated
                h = self.ex.blobs.put(cap.reader())
                text, echo_cut = _echo(cap)
            if ended_by == "oom":
                text += f"\n[执行层：超过内存上限 {spec.limits.mem_mb} MB，已被终止]"
            elif reason == "env_lost":
                text += "\n[执行层：执行环境在这条命令运行期间没了，命令没有跑完]"
            elif ended_by == "hibernated":
                text += "\n[执行层：因环境休眠中止]"
            net = self._ctl(f"{env.sid}-gw", {"op": "seen", "since": run.started_ms}) or {}
            blocked = [*net.get("denied_names", []), *net.get("denied", [])]
            if ended_by == "exit" and code != 0 and blocked:  # 命令没成，而这段时间里出口拦过连接
                reason = "egress_denied"
                more = f" 等 {len(blocked)} 处" if len(blocked) > 6 else ""
                udp = (
                    "带 /udp 的是 UDP：这里只放行 TCP，申请也开不了，换成 TCP 的办法。"
                    if "/udp" in "".join(blocked[:6])
                    else ""
                )
                text += (
                    f"\n[执行层：这条命令运行期间有连接被出口拦下：{'、'.join(blocked[:6])}{more}。"
                    f"它们不在可以访问的范围里；要用，先申请访问，写明地址与端口。{udp}]"
                )
            tool = ":".join(
                ["shell", *(["background"] if job else []), *(["hibernated"] if end_as == "hibernated" else [])]
            )
            prov: dict[str, Any] = {
                "sandbox_id": env.sid,
                "base": spec.image,
                "baseline_ref": spec.baseline_ref,
                "tool": tool,
                "command": run.cmd,
                "cwd": run.cwd,
                "exit_code": code,
                "touched": [f"net:{x}" for x in net.get("allowed", [])],
                "started_at": run.started_ms,
                "ended_at": int(ended_s * 1000),
                "truncated": cut,
            }
            aid, why = self._register(env.pid, run.idem_key, h, size, prov)
            if aid is None and job is None:
                raise RuntimeError(f"登记失败：{why}")
            run.result = ExecResult(aid, h, code, text, echo_cut or cut, prov, ended_by, reason)
            if job is not None:
                rec: dict[str, Any] = {"state": "exited" if ended_by == "exit" else ended_by, "exit_code": code}
                rec.update(artifact=aid, ended_by=ended_by, reason=reason, blob=h, size=size, ended_at=prov["ended_at"])
                with env.book:
                    env.jobs[job].update(rec)
                    if end_as not in ("hibernated", "stopped"):  # 这两种由停它的那一方自己交代
                        done = f"后台任务 {job} 结束了：" + _how(ended_by, reason, code)
                        kept = f"输出已留档（编号 {aid}）" if aid else f"输出没有登记成留档（{why}），不能当依据"
                        env.notices.append(
                            {
                                "kind": "job_done",
                                "job": job,
                                "exit_code": code,
                                "artifact": aid,
                                "ended_by": ended_by,
                                "reason": reason,
                                "text": f"{done}。{kept}",
                            }
                        )
                    self._save(env)
        finally:
            with env.book:
                env.runs.pop(run.mark, None)
            follow.cap.close()

    def _register(self, pid: str, idem_key: str, h: str, size: int, prov: dict[str, Any]) -> tuple[str | None, str]:
        body = {"hash": h, "size": size, "media_type": "text/plain; charset=utf-8", "class": "exec", "exec": prov}
        try:
            out = self.ex.graph.submit(self.ex.token, pid, idem_key, [{"op": "register_artifact", "body": body}])
        except Exception as e:  # noqa: BLE001  后台任务结束时题可能已经关了、图服务可能正忙：记下原因，不让采集线程死掉
            return None, type(e).__name__
        if not out["ok"]:
            return None, str(out["results"])[:200]
        return str(out["results"][0]["id"]), ""

    def _with_notices(self, env: _Env, r: ExecResult) -> ExecResult:
        r.notices = self.take_notices(env.pid)
        return r

    def take_notices(self, pid: str) -> list[dict[str, Any]]:
        """取走这道题攒着的通知（后台任务跑完了、环境休眠时停了哪些任务、重启丢了哪些任务的采集）。
        适配层在任意一个工具返回时调，把它们带给智能体；取走即清。"""
        env = self._envs.get(pid)
        if env is None:
            return []
        with env.book:
            out, env.notices = env.notices, []
            if out:
                self._save(env)
        return out

    # ---------- 后台任务：列出、看尾部、等一会儿、停掉 ----------

    def jobs(self, pid: str) -> list[dict[str, Any]]:
        env = self._env(pid)
        with env.book:
            return [self._row(j, r) for j, r in sorted(env.jobs.items(), key=lambda kv: _job_no(kv[0]))]

    @staticmethod
    def _row(job: str, rec: dict[str, Any]) -> dict[str, Any]:
        row = {"job": job, **{k: rec.get(k) for k in ("cmd", "state", "started_at", "exit_code", "artifact")}}
        end = rec.get("ended_at") or int(time.time() * 1000)
        row.update(elapsed_s=round((end - rec["started_at"]) / 1000, 1), ended_by=rec.get("ended_by", ""))
        row["reason"] = rec.get("reason", "")
        return row

    def _job(self, env: _Env, job: str) -> tuple[dict[str, Any], _Run | None]:
        with env.book:
            rec = env.jobs.get(job)
            if rec is None:
                raise NoSuchJob(f"没有后台任务 {job}")
            run = next((r for r in env.runs.values() if r.job == job), None)
            return dict(rec), run

    def job_tail(self, pid: str, job: str, limit: int = ECHO_TASK) -> dict[str, Any]:
        """一个后台任务到此刻的状态与输出的尾部。还在跑的：读到的不是留档，不能当依据（`final` 为假）。"""
        env = self._env(pid)
        rec, run = self._job(env, job)
        limit = max(1, min(int(limit), 2 * ECHO_TASK))
        if run is not None and run.follow is not None and not run.closing:
            tail, total = run.follow.tail(limit)
        elif rec.get("blob"):
            total = int(rec["size"])
            tail = self.ex.blobs.get(rec["blob"], max(0, total - limit), total)
            rec, _ = self._job(env, job)  # 刚结束的：取结束后的那一行
        else:
            rec, _ = self._job(env, job)
            tail, total = b"", 0
        out = self._row(job, rec)
        out.update(output=_text(tail), total_bytes=total, truncated=total > len(tail), final=rec["state"] != "running")
        return out

    def job_wait(self, pid: str, job: str, wait_s: int = WAIT_S) -> dict[str, Any]:
        """等一个后台任务至多 wait_s 秒（上限 WAIT_MAX_S），然后返回它的状态与尾部。到时不杀。"""
        env = self._env(pid)
        _, run = self._job(env, job)
        if run is not None and run.follow is not None:
            with env.book:
                env.waiters += 1
            try:
                run.follow.wait(max(1, min(int(wait_s), WAIT_MAX_S)))
            finally:
                with env.book:
                    env.waiters -= 1
        return self.job_tail(pid, job)

    def job_stop(self, pid: str, job: str) -> dict[str, Any]:
        """停掉一个后台任务：按记号杀掉容器里它名下的进程。到被停为止的输出照常登记留档。已经结束的原样返回。"""
        env = self._env(pid)
        _, run = self._job(env, job)
        if run is not None and run.follow is not None and not run.closing:
            with env.book:
                run.end_as = run.end_as or "stopped"
            _kill_marked(env.sid, run.mark)
            if not run.follow.wait(15):  # 有后代摘掉了记号、还拿着输出：不等它，掐掉本进程这一头
                run.follow.cut()
                run.follow.wait(15)
        return self.job_tail(pid, job)

    # ---------- 环境现状 ----------

    def status(self, pid: str) -> dict[str, Any]:
        """`env status` 的执行层那一半：镜像与摘要、状态、活了多久、休眠与重建的次数、后台任务、资源上限
        （取了一半的照实写）、出站目标、身份，以及装了什么（`installed`：虚拟环境里 pip 装的、系统里相对镜像
        多装的；环境停着或问不到时是 None，不为了查它把环境叫醒）。"""
        env = self._env(pid)
        spec = env.spec
        assert spec is not None
        lim = spec.limits
        return {
            "sid": env.sid,
            "image": spec.image,
            "baseline_ref": spec.baseline_ref,
            "state": self._state(env.sid),
            "created_at": env.created_at,
            "age_s": round(time.time() - env.created_at / 1000, 1) if env.created_at else 0.0,
            "hibernations": env.hibernations,
            "rebuilds": env.rebuilds,
            "jobs": self.jobs(pid),
            "limits": {"cpu": lim.cpu, "mem_mb": lim.mem_mb, "pids": lim.pids, "halved": list(env.halved)},
            "tier": spec.tier,
            "targets": list(self.ex._live.get(env.sid, {}).get("targets", [])),
            "identity": {"user": "root", "caps": list(PKG_CAPS)} if self.system_packages else {"caps": []},
            "venv": VENV,
            "installed": self._installed(env),
        }

    def _installed(self, env: _Env) -> dict[str, list[str]] | None:
        """虚拟环境里 pip 装的（`名字==版本`），与系统里相对建环境时多装的系统包。"""
        if self._state(env.sid) != "running":
            return None
        script = (
            f"if [ -x {VENV}/bin/python ]; then {VENV}/bin/python -m pip list --local --format=freeze "
            "--disable-pip-version-check 2>/dev/null; fi; echo '--'; "
            f"if [ -e {BASE_PACKAGES} ]; then "
            f"dpkg-query -W -f '${{Package}}\\n' | sort | comm -13 {BASE_PACKAGES} -; fi"
        )
        p = _try("exec", env.sid, "sh", "-c", script, timeout=30)
        if p is None or p.returncode != 0:
            return None
        pip, _, system = _text(p.stdout).partition("--\n")
        return {"pip": pip.split(), "system": system.split()}


def _job_no(job: str) -> int:
    return int(job.rpartition("_")[2]) if job.rpartition("_")[2].isdigit() else 0


def _brief(e: BaseException) -> str:
    """起不来的原因，给智能体看的短句：容器命令的错取它的标准错误末尾，其余只给类名。"""
    raw = getattr(e, "stderr", None)
    if isinstance(raw, bytes) and raw.strip():
        return _text(raw).strip().splitlines()[-1][:200]
    return str(e)[:200] if isinstance(e, (RuntimeError, ScopeError, FileNotFoundError)) else type(e).__name__


def _how(ended_by: str, reason: str, code: int | None) -> str:
    if ended_by == "exit":
        return f"退出码 {code}"
    if ended_by == "oom":
        return "超过内存上限，被终止了"
    if reason == "env_lost":
        return "执行环境在它运行期间没了，没有跑完"
    if reason == "env_rebuilt":
        return "环境重建时被停了"
    return "被终止了"


def _echo(cap: Capture, limit: int = ECHO_TASK) -> tuple[str, bool]:
    """回显：不超过 limit 原样给出；超过给头尾，并写明全文多长、中间省掉的是哪一段。"""
    size = cap.stored
    if size <= limit:
        return _text(cap.read(0, size)), False
    half = limit // 2
    gap = f"\n…[全文 {size} 字节，这里省略第 {half} 到第 {size - half} 字节；用 show 按区间读这一段]…\n"
    return _text(cap.read(0, half)) + gap + _text(cap.read(size - half, size)), True


def _kill_marked(sid: str, mark: str) -> None:
    """在容器里杀掉带这个记号的全部进程。扫两遍：第一遍之后才生出来的后代第二遍收掉。"""
    scan = (
        "for p in /proc/[0-9]*; do "
        f"if tr '\\0' '\\n' < $p/environ 2>/dev/null | grep -qx '{RUN_MARK}={mark}'; then "
        "kill -KILL ${p#/proc/} 2>/dev/null; fi; done"
    )
    _try("exec", sid, "sh", "-c", f"{scan}; {scan}; true", timeout=20)


def _host_resources() -> tuple[int, int]:
    """宿主（容器服务所在的那台机器）的核数与内存（MB）。读不到给 (0, 0)：上限就原样用。"""
    p = _try("info", "--format", "{{.NCPU}} {{.MemTotal}}", timeout=LIST_S)
    try:
        ncpu, mem = (p.stdout.decode().split() if p is not None and p.returncode == 0 else ["0", "0"])[:2]
        return int(ncpu), int(mem) // (1024 * 1024)
    except ValueError:
        return 0, 0
