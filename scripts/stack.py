"""组装根：把六个组件接成一个进程里的一整套系统（M0 单机形态）。

    图服务（SQLite 日志 + HTTP/SSE）  ← 唯一写入者；其余组件都持自己的令牌经同一条提议通道写
    判官运行器                       ← 轮询 /work 的 judge 项
    司南                             ← 每道未关的题一个循环：读 /work → 租约（预留预算）→ 按租约起会话
    哮天犬                           ← 过期回收、超预算终止、孤儿容器清扫
    Adapter（端点代理 + 工具端点 + 会话运行器）与执行层（Docker）是司南与判官的下层，同一进程里

为什么是一个进程：GraphService 是唯一写入者，状态在内存里由日志重放得到；两个进程各开一份 GraphService
对着同一个 SQLite 会各自持有过时的状态。组件之间仍只经契约端口（GraphPort、GraphReader、SessionPort、
TaskControl）交互，跨进程部署时把端口换成 HTTP 客户端即可，组件代码不动。

会话后端两种（配置 backend.kind）：
- fake：脚本化假 CLI（adapter/src/paoding_adapter/fakecli.py），模型端点是本机的假上游，不需要任何密钥；
  每类任务的脚本由配置给出。缺省在宿主上起子进程；`"launcher": "container"` 时在模型容器里起（同一条容器路径）。
- real：真 CLI，缺省在模型容器里起（规格 §3.4.2）。镜像由 backend.image 给出；真实密钥从环境变量读
  （backend.api_key_env，缺省 ANTHROPIC_API_KEY），只交给端点代理，不进日志与任何容器。
  其余可选项（macOS + DeepSeek 真实测试里验证过）：
    program   CLI 的命令（字符串按 shell 规则切分，或列表），缺省 claude
    api_base  模型端点，等同 upstream，例如 https://api.deepseek.com/anthropic
    model     传给 CLI 的 --model
    api_key   密钥直接写在配置里（cz 2026-11-18 同意；宪章 D4 起为过渡期，下一版退役）。环境变量有值时以
              环境变量为准；用它会记一条警告。密钥都进端点代理的钥匙环，也可以启动后在设置页或 pd keys set 注入
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import logging
import os
import re
import secrets
import shlex
import shutil
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]

from alerts import Alerts, alerts_config  # noqa: E402
from analysis_hub import AnalysisHub, default_bang  # noqa: E402
from connector_hub import ConnectorHub  # noqa: E402
from image_registry import CONTINUOUS_BASE, DEFAULT_BASES, Images  # noqa: E402
from kaiti_hub import KaitiHub, kaiti_config, practice_doc  # noqa: E402
from knowledge_hub import KnowledgeHub, knowledge_config  # noqa: E402
from memory_hub import MemoryHub, memory_config  # noqa: E402
from paoding_judgebox.contract import (  # noqa: E402
    BUILTINS,
    CONNECTORS_DIR,
    DEFAULT_DIR,
    JudgeConfig,
    JudgeRunner,
    SubmissionStore,
    Vault,
    connector_plugins,
    kernel_judges,
    load_connectors,
    load_registry,
)
from paoding_watchdog.contract import DogConfig, Watchdog  # noqa: E402
from paoding_watchdog.dog import SOFT_LINE  # noqa: E402  哮天犬叫收尾的那条线：处境里写的是同一个数
from settings_hub import KEY_NOTE, PACKAGE_SOURCES, SettingsHub, SettingsStore, packages_of  # noqa: E402
from settings_hub import defaults as settings_defaults  # noqa: E402

from paoding_adapter.contract import (  # noqa: E402
    DRIVER_LIB_IN_CONTAINER,
    FAKE_CLI,
    TELEMETRY_FIELDS,
    TELEMETRY_STACK,
    AdapterConfig,
    ChainBroken,
    CliBinding,
    ContainerLauncher,
    EndpointProxy,
    FakeUpstream,
    KeyRing,
    PriceTable,
    ProxyConfig,
    SessionRunner,
    Telemetry,
    ToolEndpoint,
    driver_mounts,
    driver_program,
    fake_program,
    local_launcher,
)
from paoding_adapter.purge import purge_workspaces  # noqa: E402
from paoding_executor.contract import DockerExecutor, TaskEnvs, TaskState, sweep_orphans  # noqa: E402
from paoding_fenjue.contract import (  # noqa: E402
    GONGFA_ENV,
    engine_gongfa_path,
    evolution,
    gongfa,
    kernel_config,
    slot_locks,
)
from paoding_fenjue.shihuo import digest as record_digest  # noqa: E402  试火记录的哈希（炼档 trial_record.hash 的算法）
from paoding_graph.contract import (  # noqa: E402
    BadBody,
    BlobStore,
    Config,
    GraphHttp,
    GraphService,
    HttpConfig,
    MountError,
    TokenRegistry,
    load_policy,
    views,
    waiting_since,
)
from paoding_pd.contract import WriterBusy, WriterLock  # noqa: E402
from paoding_qicao.contract import catalog_of  # noqa: E402
from paoding_sinan.contract import Sinan, SinanConfig  # noqa: E402

PRICES = ROOT / "adapter" / "config" / "prices.yaml"
DOSSIERS = ROOT / "docs" / "design" / "fenjue" / "dossiers"  # 炼档（焚决 F5）：进化读数页读它的 JSON
# 司南会开的会话种类：solve 是开放道的求解会话（docs/design/open-lane/），verify 是开放道交付的复核会话（地图 Q34）。
# 真实后端把这几种都开；漏了哪一种，司南挑到它就只记“没有会话后端”、永远不派（verify 曾经漏过）
TASK_KINDS = ("bootstrap", "reason", "explore", "solve", "verify")
DEV_ORIGIN = "http://127.0.0.1:5173"  # web/ 的 vite 开发服务器（只监听回环）
BANG = ROOT / "docs" / "design" / "fenjue" / "yihuobang.json"  # 外部方案榜（lianhua.py 维护）；还没有时用种子
BANG_SEED = ROOT / "docs" / "design" / "fenjue" / "engine" / "examples" / "yihuobang.seed.json"
ANALYSIS_TIERS = {"heavy": "strong", "mid": "mid", "light": "light"}  # 引擎的档位 → 设置层模型档案的 tier


def log(component: str) -> logging.Logger:
    return logging.getLogger(component)


from oplog import ctx, setup_logging  # noqa: E402,F401  （组装根的日志格式在 scripts/oplog.py）

# ---------- 配置 ----------

_CONTAINER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")  # 容器服务认的容器名


@dataclass
class StackConfig:
    home: Path
    port: int = 8100
    allow_origins: tuple = (DEV_ORIGIN,)
    static_dir: Path | None = None
    # 会话后端：fake | real。scripts：任务种类 → 假 CLI 脚本路径；缺的种类司南不开（只对 fake 有意义）
    backend: str = "fake"
    scripts: dict = field(default_factory=dict)
    launcher: str = ""  # container | local；缺省 real → container，fake → local
    cli_image: str = ""  # 模型容器的镜像：real 必填；fake + container 缺省用通用镜像
    transport: str = ""  # 端点中继到本进程的通路：unix | tcp；缺省按平台（macOS 的 Docker Desktop 走 tcp）
    upstream: str = "https://api.anthropic.com"  # real 的模型端点；fake 用本机假上游
    api_key_env: str = "ANTHROPIC_API_KEY"  # real：真实密钥所在的环境变量名
    api_key: str = ""  # real：配置里直接给的密钥（环境变量有值时不用）；不进日志
    program: tuple = ()  # real：CLI 命令；空则用 CliBinding 的缺省（claude）
    model: str = ""  # real：传给 CLI 的 --model
    usage: dict | None = None  # 假上游每个请求回报的 usage
    executor: str = "docker"  # docker | none（none：没有 exec，只适合看界面）
    # 基础规格名 → 镜像（配置里写的逐项盖在缺省上）；做完模型的题开在 continuous_base 上，写 basic 即撤回
    # （变更表 006 第十七节，见 image_registry.py）
    bases: dict = field(default_factory=lambda: dict(DEFAULT_BASES))
    continuous_base: str = CONTINUOUS_BASE
    gateway_image: str = ""  # 任务级执行环境的出口网关的镜像（python3 加 nft）；空即执行层的缺省
    # 任务级执行环境里装得了系统包（17 §6.4，体质修炼 006-11）：执行容器以管理员身份、带装包要的几项能力运行。
    # 写 false 即撤回：能力全丢、只许 pip，只对之后建起来的环境起作用（executor.system_packages）
    env_system_packages: bool = True
    # 伴随服务（executor.companions）：部署登记的本机容器名，例如连评测台的中继。题的规则里写到它时，任务级环境
    # 按本机容器把它接进任务网络；它晚起、或被删了同名重建，巡查每轮把它接回去。登记不放行：照旧要有规则
    companions: tuple = ()
    poll_s: float = 0.5  # 司南与判官的轮询间隔
    dog_interval_s: float = 2.0
    reclaim_grace_s: float = 60.0  # 租约结束后过这么久，才按租约标签回收它留下的沙箱（执行层 reclaim 的宽限）
    env_hibernate_s: float = 1800.0  # 任务级执行环境：题等人满这么久就休眠（停而不删；执行模型重做 17 §6.2）
    env_close_grace_s: float = 600.0  # 任务级执行环境：关题后过这么久销毁
    ttl_s: int = 600
    # 每道题同时在途的会话上限（司南的线程池大小）；1 即串行。缺省 5：主循环加自动分派同时交出去的 4 个子任务
    # （h2.sinan@5 的 broad_first.parallel，焚决 20 BJ1）；复核在主循环交付之后，不与它们争
    max_sessions: int = 5
    renew_s: float = 60.0
    # 一次模型请求多久没有任何输出算停滞（17 §4.4：600 秒；工具调用在途时不计）。与适配层 AdapterConfig 的缺省同一个数。
    # 会话的 CLI 不带分块输出，一次长回应写完之前流上什么都没有：取得太短，长思考会被中断、白花一次
    stall_s: float = 600.0
    # 运维（P2-3）。log：level（debug|info|warning|error）、format（stderr 的格式 json|text）、
    # file（相对 home；空串即不写文件）、access（HTTP 访问日志，缺省关）
    log: dict = field(
        default_factory=lambda: {"level": "info", "format": "json", "file": "logs/stack.log", "access": False}
    )
    memory: dict = field(default_factory=lambda: memory_config(None))  # 通鉴：case_seal、model_epoch（v1.5）
    knowledge: dict = field(default_factory=lambda: knowledge_config(None))  # 书库：embedder（v5 第四期）
    kaiti: dict = field(default_factory=dict)  # 一句话开题的起草服务（scripts/kaiti_hub.py）
    # 方案分析实例（焚决 13 §7）：开着时 solve 席位换成固定流程的分析会话（分析实例的功法），见 analysis_config
    analysis: dict = field(default_factory=lambda: analysis_config(None))
    # 运行告警（19 YH12 ③，scripts/alerts.py）：各规则的阈值与收告警的命令；缺省只写进运行流水
    alerts: dict = field(default_factory=lambda: alerts_config(None))
    judges_dir: Path | None = None  # 判官注册表；缺省 judgebox/judges.d
    connectors_dir: Path | None = None  # 外部平台的连接器档案；缺省 judgebox/connectors.d（测试另给目录）
    analyses_dir: Path | None = None  # 方案分析：引擎工作区的根目录（一个运行一个目录）；缺省 <home>/analyses
    # 放试火记录原件的本机目录（18 异议 2 甲；与 scripts/lianhua.py jue/history 的 --records 同一个）。
    # 原件里有逐臂的模型与版本、逐题次的结论，是读数，不进仓库；不设就不读原件，集成记录只显示炼档里记的那一笔
    trial_records_dir: Path | None = None

    @classmethod
    def load(cls, home: Path, path: Path | None = None, **over) -> StackConfig:
        """配置文件（YAML）可省：没有就是空配置——假 CLI 后端、没有脚本、Docker 执行层。
        文件里的相对路径相对配置文件所在目录。缺省读 <home>/config.yaml；只有旧的 config.json 时照样读
        （JSON 是 YAML 的子集），两份都在则报错，不猜用哪份。"""
        raw: dict = {}
        if path is None:
            path, old = home / "config.yaml", home / "config.json"
            if old.exists():
                if path.exists():
                    raise ValueError(f"{path} 与 {old} 同时存在；配置已统一为 YAML，请删掉 config.json")
                path = old
        if path.exists():
            raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            if not isinstance(raw, dict):
                raise ValueError(f"{path}：配置的顶层必须是映射")
        base = path.parent
        be = raw.get("backend", {})
        if isinstance(be, str):
            be = {"kind": be}
        ex = raw.get("executor", {})
        if isinstance(ex, str):
            ex = {"kind": ex}
        cfg = cls(
            home=home,
            backend=be.get("kind", "fake"),
            scripts={k: str((base / v).resolve()) for k, v in be.get("scripts", {}).items()},
            usage=be.get("usage"),
            **{
                k: be[src]
                for k, src in (
                    ("launcher", "launcher"),
                    ("transport", "transport"),
                    ("cli_image", "image"),
                    ("upstream", "upstream"),
                    ("upstream", "api_base"),
                    ("api_key_env", "api_key_env"),
                    ("api_key", "api_key"),
                    ("model", "model"),
                )
                if src in be
            },
            **({"program": _program(be["program"])} if be.get("program") else {}),
            executor=ex.get("kind", "docker"),
            **({"bases": {**DEFAULT_BASES, **ex["bases"]}} if "bases" in ex else {}),
            **({"continuous_base": _base(ex["continuous_base"])} if "continuous_base" in ex else {}),
            **({"gateway_image": str(ex["gateway_image"])} if ex.get("gateway_image") else {}),
            **(
                {"env_system_packages": _flag(ex["system_packages"], "executor.system_packages")}
                if "system_packages" in ex
                else {}
            ),
            **({"companions": _companions(ex["companions"])} if "companions" in ex else {}),
            **{
                k: raw[k]
                for k in (
                    "poll_s",
                    "dog_interval_s",
                    "reclaim_grace_s",
                    "env_hibernate_s",
                    "env_close_grace_s",
                    "ttl_s",
                    "renew_s",
                    "stall_s",
                    "max_sessions",
                )
                if k in raw
            },
        )
        lg = raw.get("log", {})
        if not isinstance(lg, dict) or set(lg) - set(cfg.log):
            raise ValueError(f"log 只认 {sorted(cfg.log)} 这几项")
        cfg.log = {**cfg.log, **lg}
        cfg.memory = memory_config(raw.get("memory"))
        cfg.knowledge = knowledge_config(raw.get("knowledge"))
        cfg.kaiti = kaiti_config(raw.get("kaiti"), base)
        if raw.get("analyses_dir"):
            cfg.analyses_dir = (base / str(raw["analyses_dir"])).resolve()
        if raw.get("trial_records_dir"):
            where = (base / Path(str(raw["trial_records_dir"])).expanduser()).resolve()
            if where == ROOT or ROOT in where.parents:
                raise ValueError("trial_records_dir 在仓库里面：试火记录的原件不进仓库（异议 2 甲），换一个本机目录")
            cfg.trial_records_dir = where
        cfg.analysis = analysis_config(raw.get("analysis"))
        cfg.alerts = alerts_config(raw.get("alerts"))
        for k, v in over.items():
            if v is not None:  # 参数给的 bases 与配置文件里写的一个规矩：逐项盖上去，缺省的 full 不会被丢
                setattr(cfg, k, {**cfg.bases, **v} if k == "bases" else v)
        if cfg.continuous_base not in cfg.bases:
            raise ValueError(f"executor.continuous_base 写的 {cfg.continuous_base!r} 没有在 executor.bases 里登记")
        return cfg

    def log_file(self) -> Path | None:
        f = self.log.get("file")
        return (self.home / f) if f else None


def _record_view(record: dict) -> dict:
    """试火记录原件 → 界面读的摘要：逐臂的模型、版本、题次、过线、花费，逐题次的结论（不带任务号与日志头）。"""
    items = [
        {k: it[k] for k in ("arm", "q", "run", "passed", "cost_usd_milli") if k in it}
        for it in record.get("items") or []
    ]
    arms = []
    for name, reg in (record.get("arms") or {}).items():
        mine = [it for it in items if it.get("arm") == name]
        arms.append(
            {
                "arm": name,
                "model": reg.get("model"),
                "version": reg.get("version"),
                "digest": reg.get("digest") or None,
                "attempts": len(mine),
                "passed": sum(1 for it in mine if it.get("passed")),
                "cost_usd_milli": sum(int(it.get("cost_usd_milli") or 0) for it in mine),
            }
        )
    return {
        "purpose": record.get("purpose"),
        "status": record.get("status"),
        "plan_hash": record.get("plan_hash"),
        "bench": record.get("bench"),
        "questions": record.get("questions"),
        "judge": {k: (record.get("judge") or {}).get(k) for k in ("model", "version")},
        "cost": record.get("cost"),
        "reuse": len(record.get("reuse") or []),
        **({"note": record["note"]} if record.get("note") else {}),
        "arms": arms,
        "items": items,
    }


class StackError(RuntimeError):
    pass


def analysis_config(raw: object) -> dict:
    """配置的 analysis 一节（焚决 13 §7）。缺省关：这个实例照旧是通用的工作台。

    enabled：开成方案分析实例——开题抄分析实例的功法，solve 席位的会话跑固定流程的驱动程序；
    by：缺省立项单里的“谁要的”；pains：记录在案的痛点 [{dim, anchor}]（打分用）；canaries：产物里出现即判不过的串；
    access_wait_s：取材时等人批访问申请的时限（秒，到了就交付“受阻”请人去批）；
    model_idle_s：一次模型调用的流上多久没有任何字节就放弃重试（秒，10–540；必须短于端点代理等上游的 600 秒，
    这样真正起作用的总是这一条）；model_call_s：一次模型调用的总时限（秒，60–7200，不小于 model_idle_s）；
    parallel：题面点名了问题、按题读时同时发出的模型调用数（1–8，缺省 4；通用勘察的路径始终顺序执行）；
    question_led：题面点名了问题时按题读（缺省开）；关掉则一律走通用勘察，出问题时不用改代码就能退回去。
    run_limit_s：看门狗，整次分析的总时限（秒，60–86400；缺省不设）。到了整次运行记“未完成（超时）”，不交付截短的
    内容（15 第 8.3 节）；它救挂死的运行，不控制做多少，所以要设得宽。
    wall_lines：回退开关（缺省关）。开了回到第 2 步之前按墙钟截断阅读与核对的两条线。
    budget_lines：预算的回退开关（缺省关）。关着时引擎的预算只认一本账，每次模型调用之前先在账上预留、放不下就拒；
    开了回到原来的三条线（按步的份额、token、调用次数），账只记读数（15 第 10.2 节第 2 步）。
    own_repo：我们自己仓库的地址（可空）。立项单里出处是它的来源当作“我们的实现”对照读，不当外部系统分析。
    外部方案榜与在途记录占着的模块槽取自仓库（docs/design/fenjue/），各档位的模型取自设置层的模型档案。"""
    out = {
        "enabled": False,
        "by": "cz",
        "pains": [],
        "canaries": [],
        "access_wait_s": 600,
        "model_idle_s": 300,
        "model_call_s": 2400,
        "parallel": 4,
        "own_repo": "",
        "question_led": True,
        "run_limit_s": None,
        "wall_lines": False,
        "budget_lines": False,
    }
    if raw is None:
        return out
    if not isinstance(raw, dict) or set(raw) - set(out):
        raise ValueError(f"analysis 只认 {sorted(out)} 这几项")
    out.update(raw)
    if not isinstance(out["enabled"], bool) or not isinstance(out["by"], str) or not out["by"].strip():
        raise ValueError("analysis.enabled 取 true/false，analysis.by 取非空字符串")
    pains = out["pains"]
    if not isinstance(pains, list) or not all(isinstance(x, dict) and {"dim", "anchor"} <= set(x) for x in pains):
        raise ValueError("analysis.pains 是 [{dim, anchor}] 的列表")
    if not isinstance(out["canaries"], list) or not all(isinstance(x, str) and x for x in out["canaries"]):
        raise ValueError("analysis.canaries 是非空字符串的列表")
    w = out["access_wait_s"]
    if isinstance(w, bool) or not isinstance(w, (int, float)) or not 0 <= w <= 3600:
        raise ValueError("analysis.access_wait_s 取 0 到 3600 秒")
    idle, total = out["model_idle_s"], out["model_call_s"]
    if isinstance(idle, bool) or not isinstance(idle, (int, float)) or not 10 <= idle <= 540:
        raise ValueError("analysis.model_idle_s 取 10 到 540 秒（要短于端点代理等上游的 600 秒）")
    if isinstance(total, bool) or not isinstance(total, (int, float)) or not max(60, idle) <= total <= 7200:
        raise ValueError("analysis.model_call_s 取 60 到 7200 秒，且不小于 model_idle_s")
    if not isinstance(out["question_led"], bool):
        raise ValueError("analysis.question_led 取 true/false")
    lim = out["run_limit_s"]
    if lim is not None and (isinstance(lim, bool) or not isinstance(lim, (int, float)) or not 60 <= lim <= 86400):
        raise ValueError("analysis.run_limit_s 取 60 到 86400 秒，或不写")
    if not isinstance(out["wall_lines"], bool):
        raise ValueError("analysis.wall_lines 取 true/false")
    if not isinstance(out["budget_lines"], bool):
        raise ValueError("analysis.budget_lines 取 true/false")
    par = out["parallel"]
    if isinstance(par, bool) or not isinstance(par, int) or not 1 <= par <= 8:
        raise ValueError("analysis.parallel 取 1 到 8 的整数")
    own = out["own_repo"]
    if not isinstance(own, str) or (own and not own.startswith(("https://", "http://"))):
        raise ValueError("analysis.own_repo 取 http(s) 仓库地址，或留空")
    return out


def _host_program(program: list) -> tuple[list, tuple]:
    """宿主子进程起真 CLI：CLI 进程的 PATH 只有 /usr/local/bin:/usr/bin:/bin，装在别处的 claude
    （Homebrew、npm 全局、~/.local/bin）与它的 `#!/usr/bin/env node` 都会找不到，进程起不来或当场退出。
    这里按启动 run.py 时的 PATH 把命令解析成绝对路径，并把它所在目录（含符号链接指向的目录）放到 PATH 前面。"""
    found = shutil.which(program[0])
    if found is None:
        raise StackError(f"找不到 CLI 命令 {program[0]!r}：在 backend.program 里写绝对路径，或把它加进 PATH")
    dirs = list(dict.fromkeys([os.path.dirname(found), os.path.dirname(os.path.realpath(found))]))
    return [found, *program[1:]], tuple(dirs)


def _program(v: object) -> tuple:
    """backend.program：字符串按 shell 规则切分（可带参数），列表原样。"""
    if isinstance(v, str):
        return tuple(shlex.split(v))
    if isinstance(v, list) and v and all(isinstance(x, str) for x in v):
        return tuple(v)
    raise StackError(f"backend.program 取字符串或字符串列表，不是 {v!r}")


def docker_available() -> bool:
    return bool(shutil.which("docker")) and subprocess.run(["docker", "info"], capture_output=True).returncode == 0


def realm_of(home: Path) -> str:
    """这一套数据的标识：数据目录（解析后的绝对路径）的摘要。同一个目录重启多少次都是它；换一个目录就是另一套。"""
    return hashlib.sha256(str(home.resolve()).encode()).hexdigest()[:12]


# ---------- 组装 ----------


def collect_logged(
    sinan: Sinan, L: logging.Logger, pid: str, timeout: float | None, tel: Telemetry | None = None
) -> list[dict[str, Any]]:
    """收回跑完的会话，每条记一行“会话结束”。调度循环里收回记录只走这一个口子：收了就记，不会有收走却没记的。
    tel：运行流水（19 YH12），每收回一个记一条 sched collected。"""
    done: list[dict[str, Any]] = sinan.collect(timeout)
    for r in done:
        if tel is not None:
            tel.emit(
                pid,
                "sched",
                event="collected",
                lease=r["lease"],
                role=r["did"]["kind"],
                target=r["did"].get("target"),
                why=r["status"],
            )
        L.info(
            "%s %s 会话结束：租约 %s，%s，release=%s%s",
            pid,
            r["did"]["kind"],
            r["lease"],
            r["status"],
            r["outcome"],
            f"（{r['detail']}）" if r.get("detail") else "",
            extra=ctx(problem_id=pid, lease_id=r["lease"]),
        )
    return done


class Stack:
    def __init__(self, cfg: StackConfig):
        if cfg.backend not in ("fake", "real"):
            raise StackError(f"会话后端取 fake 或 real，不是 {cfg.backend!r}")
        self.launch_mode = cfg.launcher or ("container" if cfg.backend == "real" else "local")
        if self.launch_mode not in ("container", "local"):
            raise StackError(f"launcher 取 container 或 local，不是 {cfg.launcher!r}")
        if cfg.transport not in ("", "unix", "tcp"):
            raise StackError(f"backend.transport 取 unix 或 tcp（缺省按平台），不是 {cfg.transport!r}")
        # 钥匙环（宪章 03 §4）：真实密钥只在端点代理这一个进程的内存里。启动时从环境变量注入；
        # 配置文件的 backend.api_key 是过渡期（D4），照用但告警；都没有也照常启动，等设置页注入。
        self.keyring = KeyRing({"default": cfg.api_key_env if cfg.backend == "real" else ""})
        self.keyring.install_redaction()
        if cfg.backend == "fake":
            self.keyring.set("default", "sk-fake-upstream", source="fake")
        else:
            if os.environ.get(cfg.api_key_env, "").strip():
                self.keyring.set("default", os.environ[cfg.api_key_env], source="env")
            elif cfg.api_key:
                self.keyring.set("default", cfg.api_key, source="config")
                log("stack").warning(
                    "模型密钥取自配置文件的 backend.api_key（环境变量 %s 没有设）：这条路下一版退役（宪章 D4），"
                    "请改在设置页输入或用环境变量注入；配置文件请只给自己读",
                    cfg.api_key_env,
                )
            else:
                log("stack").warning(
                    "模型密钥未设：环境变量 %s 没有设，配置里也没有 backend.api_key。司南等密钥注入后才开会话"
                    "（设置页“密钥”一节，或 pd keys set default）。%s",
                    cfg.api_key_env,
                    KEY_NOTE,
                )
            if self.launch_mode == "container" and not cfg.cli_image:
                raise StackError("真实后端在模型容器里起 CLI：配置里要给 backend.image（装有该 CLI 的镜像）")
        if self.launch_mode == "container" and not docker_available():
            raise StackError("模型容器要 Docker，但 docker info 失败。先起 dockerd")
        if cfg.executor not in ("docker", "none"):
            raise StackError(f"执行层取 docker 或 none，不是 {cfg.executor!r}")
        if cfg.executor == "docker" and not docker_available():
            raise StackError(
                '执行层要 Docker，但 docker info 失败。先起 dockerd，或在配置里写 "executor": "none"（没有 exec，只适合看界面）'  # noqa: E501
            )
        self.cfg = cfg
        self.stop_event = threading.Event()
        self.threads: list[threading.Thread] = []
        self.beats: dict[str, dict] = {}  # 各循环的心跳：最近一轮的时刻与最近一次失败（/healthz 读）
        self._docker_probe = (0.0, True)
        self.workers: dict[str, threading.Thread] = {}
        self.sinans: dict[str, Sinan] = {}  # 每道在调度的题的司南：故障退避的读与“立即重试”找它
        # 司南的钟（故障退避，单调秒数）：每道题的司南起来时取；测试换成可拨的，退避的等待不用真等
        self.sinan_clock: Callable[[], float] = time.monotonic
        self.crashed: list[dict] = []  # 因缺陷退出的组件线程（_thread_died 记下）
        self._prev_hook = threading.excepthook
        self._stopped = False
        self.writer: WriterLock | None = None  # 数据目录的写者锁：start 拿、stop 放（paoding_pd/live.py）
        home = cfg.home
        home.mkdir(parents=True, exist_ok=True)

        # 令牌：人的令牌落盘（网页右上角填它）；组件令牌每次启动随机发，只在本进程
        tf = home / "human.token"
        if not tf.exists():
            tf.write_text(secrets.token_urlsafe(32), encoding="utf-8")
            tf.chmod(0o600)
        self.human_token = tf.read_text(encoding="utf-8").strip()
        self.tokens = TokenRegistry()
        self.tokens.issue({"kind": "human", "id": "human"}, self.human_token)
        self.tok = {
            k: self.tokens.issue({"kind": k, "id": f"{k[:2]}1"})
            for k in ("sinan", "judge", "adapter", "executor", "watchdog")
        }

        # 图服务
        self.registry = load_registry(cfg.judges_dir or DEFAULT_DIR)
        # 外部裁决的连接器档案（external-verdict §5.1）：摘要抄进判官快照；凭据各占一个钥匙环槽位，
        # 启动时从环境变量 PD_CONNECTOR_<槽位> 注入，或之后在设置页输入。值只在钥匙环里，不落盘。
        self.connectors = load_connectors(cfg.connectors_dir or CONNECTORS_DIR)
        for c in self.connectors.values():
            slot = c["doc"]["credential"]["key_slot"]
            if slot == "default":
                raise StackError(f"连接器 {c['doc']['id']}：钥匙环槽位 default 归模型密钥，换一个槽位名")
            env = "PD_CONNECTOR_" + re.sub(r"[^A-Z0-9]", "_", slot.upper())
            self.keyring.declare(slot, env)
            if os.environ.get(env, "").strip():
                self.keyring.set(slot, os.environ[env], source="env")
        self.judges = kernel_judges(self.registry, self.connectors)
        # 方案分析实例（焚决 13 §7）：功法换成由主功法推出的分析实例那一套（solve 席位是固定流程的分析会话）。
        # 功法由环境变量选，是进程级的：一个进程只当一种实例；已经指了别的功法（试炼）就不替它做主
        self.analysis = dict(cfg.analysis)
        if self.analysis["enabled"]:
            want, have = str(engine_gongfa_path()), os.environ.get(GONGFA_ENV)
            if have and Path(have).resolve() != Path(want).resolve():
                raise StackError(f"方案分析实例要用分析实例的功法，但 {GONGFA_ENV} 已经指向 {have}")
            os.environ[GONGFA_ENV] = want
            gongfa.cache_clear()
        # 焚决 F3：开题抄功法 (品阶, 摘要)、领租约抄会话形态；取自功法清单（paoding_fenjue），内核只抄不解释
        self.graph = GraphService(home / "g.sqlite", Config(judges=self.judges, **kernel_config()), self.tokens)
        self.blobs = BlobStore(home / "blobs")
        self.vault = Vault(home / "vault")
        self.http = GraphHttp(
            self.graph,
            self.blobs,
            HttpConfig(
                vault_put=lambda b: self.vault.put("kt-" + secrets.token_hex(12), b),
                port=cfg.port,
                allowed_origins=tuple(cfg.allow_origins),
                static_dir=cfg.static_dir,
                heartbeat_s=5.0,
                health=self.health,
                access_log=bool(cfg.log.get("access")),
            ),
        )
        self.memory = MemoryHub(home, self.graph, self.tokens, self.tok["sinan"], cfg.memory)
        self.memory.mount(self.http)
        self.knowledge = KnowledgeHub(home, self.blobs, cfg.knowledge, self.graph, self.tokens)
        self.knowledge.mount(self.http)
        self.catalog = catalog_of(self.registry, self.connectors)  # 判据形态目录（注册表驱动，§5.8）
        self.kaiti = KaitiHub(cfg.kaiti, cfg.backend == "real", cfg.upstream, self.catalog, key=self.keyring.get)
        self.kaiti.mount(self.http)
        self.platforms = ConnectorHub(
            self.connectors, self.catalog, self.keyring.get, self.keyring.ready, self.kaiti.svc
        )
        self.platforms.mount(self.http)
        # 方案分析（界面一期，docs/design/engine-ui）：只读引擎工作区；人提交的第 1 次确认另存，等引擎续做
        self.analyses = AnalysisHub(
            cfg.analyses_dir or home / "analyses", home / "analysis-decisions", default_bang(ROOT)
        )
        self.analyses.mount(self.http)

        # 执行层
        self.executor = (
            DockerExecutor(self.graph, self.blobs, self.tok["executor"], spool_dir=str(home / "spool"))
            if cfg.executor == "docker"
            else None
        )
        # 任务级执行环境（执行模型重做 17 §6）：寿命跟着题。这一套数据的标识取数据目录的摘要，进程重启不变，
        # 重启后按它把在跑的环境认领回来。做完模型的题上的求解会话用它（适配层的 task_envs）；清扫钩子也管它。
        # 它的出站只经出口网关（§7.2）。焚决自己的几个服务口等服务起来之后告诉它（_own_ports）：到私网地址的这些口硬拒。
        self.taskenvs = (
            TaskEnvs(
                self.executor,
                realm_of(home),
                home / "taskenv",
                **({"gateway_image": cfg.gateway_image} if cfg.gateway_image else {}),
                system_packages=cfg.env_system_packages,
                companions=cfg.companions,
            )
            if self.executor is not None
            else None
        )
        # 有了任务级环境，前几份留着的放行一起打开（1e 接线，变更表 006 第十六节）：题面里写明的地址开题即批
        # （起草服务，006-7）、批了就开（适配层，006-9）、端口段与整台主机（内核的形状开关，006-8）、包源表
        # （设置页那一节）。打开之后由设置项说话（grants.statement、grants.spans、net.packages）。没有执行层的部署
        # （executor: none）没有任务级环境，这几样照旧关着：规则进了授权范围也没有出口执行它
        self.live = self.taskenvs is not None
        self.kaiti.stated = self.live
        # 做完模型的题开在能力完整的镜像上（变更表 006 第十七节）：起草时记下镜像摘要，处境里的清单从实际起的镜像里读。
        # 启动时先问一次：镜像不在就在日志里说清楚（之后建好，下一次起草就用上）
        self.images = Images(cfg.bases, cfg.continuous_base) if self.live else None
        if self.images is not None:
            self.kaiti.continuous_env = self.images.continuous_env
            self.images.continuous_env()
        self.packages_live = self.live
        self._companions_check(cfg.companions)

        # Adapter：上游（假上游或真模型端点）→ 端点代理 → 工具端点 → 会话运行器
        real = cfg.backend == "real"
        self.upstream = None if real else FakeUpstream(cfg.usage)
        self.upstream_url = cfg.upstream if real else self.upstream.url
        self.proxy = EndpointProxy(
            ProxyConfig(self.upstream_url, "", self.tok["adapter"], keyring=self.keyring),
            PriceTable.load(PRICES),
            self.graph,
            reader=self.graph,
        )
        if self.proxy.restored["global"]:
            log("adapter").info(
                "端点代理从账本恢复累计花费：全局 %d 毫美元，%d 道题",
                self.proxy.restored["global"],
                sum(1 for v in self.proxy.restored["problems"].values() if v),
            )
        # 设置存储（宪章 03 §7）：第一次启动从 config.yaml 迁入端点与模型 id，之后以设置存储为准
        self.settings = SettingsHub(
            SettingsStore(home / "settings", settings_defaults(endpoint=cfg.upstream if real else "", model=cfg.model)),
            self.graph,
            self.proxy,
            spans_live=self.live,
        )
        self.settings.mount(self.http)
        # 练习道信封（一句话开题第三期）：内核加载即休眠；练习上限跟着设置层走
        self.settings.listeners.append(self._practice)
        self._practice(self.settings.store.settings)
        # 起草服务读同一份设置（单题硬顶、风险表），不再读 kaiti.settings 静态文件
        self.kaiti.use_settings(lambda: self.settings.store.settings)
        # 设置页的两节只读（宪章 Q6）：练习道信封（内核此刻加载的那一份）与预算先验表
        self.http.mount("GET", r"/v1/settings/sources", lambda q, b: self.sources())
        self.endpoint = ToolEndpoint()
        # 端点先起：模型容器的启动器要知道它们在本机回环上的端口
        proxy_port = self.proxy.serve()[1]
        mcp_port = int(self.endpoint.serve().rsplit(":", 1)[1])
        self._own_ports(proxy_port, mcp_port)
        if real:
            self.cfg.scripts = dict.fromkeys(TASK_KINDS, "real")  # 真实后端各类任务都开；这张表只对假 CLI 有意义
            binding = CliBinding(model=cfg.model, **({"program": list(cfg.program)} if cfg.program else {}))
            if self.launch_mode == "local":
                binding.program, binding.path_prefix = _host_program(binding.program)
            env_for = None
        else:
            binding = CliBinding(program=fake_program(in_container=self.launch_mode == "container"))
            env_for = lambda lease: {"PD_FAKE_SCRIPT": cfg.scripts.get(lease["kind"], "")}  # noqa: E731
        in_box = self.launch_mode == "container"
        drivers: dict = {}
        if self.analysis["enabled"]:
            # 分析会话的驱动程序：宿主子进程用本进程的解释器；模型容器里用镜像自带的 python3（≥3.12），
            # 程序与它要的两个纯标准库的包只读挂进去
            drivers["tunshi"] = driver_program("tunshi", in_container=in_box)
            if real:
                self.cfg.scripts = dict.fromkeys(TASK_KINDS, "real")
            elif not cfg.scripts.get("solve"):
                self.cfg.scripts["solve"] = "driver"  # 假后端也开 solve：分析会话不读脚本，模型由假上游回
        if in_box:
            # 假 CLI + 容器：通用镜像里挂进假 CLI 与各类任务的脚本（只读）；真 CLI 的镜像自带 CLI，不挂任何东西
            mounts = (
                ()
                if real
                else (
                    (str(FAKE_CLI), "/opt/paoding/fakecli.py"),
                    *[(v, v) for v in sorted(set(cfg.scripts.values())) if v and os.path.isabs(v)],
                )
            )
            if drivers:
                mounts = (*mounts, *driver_mounts("tunshi"))
            self.launcher = ContainerLauncher(
                cfg.cli_image or cfg.bases.get("basic", "python:3.12-slim"),
                proxy_port,
                mcp_port,
                mounts=mounts,
                transport=cfg.transport,
            )
        else:
            self.launcher = local_launcher
        # 运行流水（19 YH12）：工具调用、会话起止、司南的决定、哮天犬的动作，只记元数据，一题一份
        self.telemetry = Telemetry(home / "telemetry")
        self.proxy.telemetry = self.telemetry  # 每次模型请求一条 turn（19 YH12 ②）
        # 运行告警（19 YH12 ③）：哮天犬每一轮之后跑一次规则；重启后流水里已有的告警认作报过
        self.alerts = Alerts(self.telemetry, lambda: self.graph.state, cfg.alerts)
        self.alerts.seed(sorted(pid for pid, p in self.graph.state["problems"].items() if not p.get("closed")))
        self._limits_said: set[tuple[str, str]] = set()  # 哮天犬每轮都报“到了界限”：流水里一题一种只记一次
        self.adapter_cfg = AdapterConfig(
            root=home / "sessions",
            telemetry=self.telemetry,
            renew_s=cfg.renew_s,
            stall_s=cfg.stall_s,
            judges_cfg=self.judges,
            binding=binding,
            bases=dict(cfg.bases),
            env_for=env_for,
            grants_runtime=lambda: self.graph.cfg.grants_runtime,  # 设置层 grants.runtime（运行时扩权）
            # 会话的模型档案（宪章 03 §3.2）：任务的 prefs.model 优先，否则按设置层的角色路由
            resolve_model=lambda role, want: self.settings.store.resolve(role, want),
            knowledge=self.knowledge.session,  # 执行中检索（资料库第二期）：kb_search / kb_read
            drivers=drivers,
            analysis=self._analysis_profile if drivers else None,
            # 分析工作区导出到这里（界面的方案分析读端点按 <home>/analyses/<题号>/ 读）
            analysis_export=(home / "analyses") if drivers else None,
            extra_env={"PD_LIB": DRIVER_LIB_IN_CONTAINER} if drivers and in_box else {},
            # 做完模型的题接到任务级环境（1e 接线）：求解会话用这道题自己的环境，出站经出口网关；
            # 批了就开（006-9）；包源表读当前设置；处境里的软线与哮天犬叫收尾的那条线同一个数
            task_envs=self.taskenvs,
            approved_open=self.live,
            packages=lambda: packages_of(self.settings.store.settings),
            soft_line=SOFT_LINE,
            image_note=self.images.note if self.images is not None else None,
            # 事件账的读口：接续的各记各的账（h4.carry 的 per_worker，焚决 24 第 5.8 节）从登记事件的幂等键认
            # 每条命令是哪条租约跑的
            events=self.graph.events,
        )
        self.runner = SessionRunner(
            self.adapter_cfg,
            self.graph,
            self.graph,
            self.blobs,
            self.tokens,
            self.proxy,
            self.endpoint,
            self.executor,
            launcher=self.launcher,
        )

        # 故障退避（h2.sinan@3，17 §4.6）：退避到第几次、还要等多久是司南的运行时事实，不进事件账；
        # 任务页顶部“出了故障，正在重试”读它，人点“立即重试”写它
        self.http.mount("GET", r"/v1/problems/(?P<pid>[^/]+)/retry", self._retry_view)
        self.http.mount("POST", r"/v1/problems/(?P<pid>[^/]+)/retry", self._retry_now, human=True)
        # 会话的实时活动（开放道进度可见性）：工作台的“会话活动”面板按游标轮询
        self.http.mount("GET", r"/v1/leases/(?P<id>l_[0-9]+)/activity", self._activity)
        # 运行流水（19 YH12）：只有元数据，按游标读；盯跑与跑完后的读数都读它。只读，与别的读端点一样不要令牌
        self.http.mount("GET", r"/v1/problems/(?P<pid>[^/]+)/telemetry", self._telemetry)
        # 进化读数（焚决 04 §7）：品阶史、已裁炼档与结局统计、常设留出两臂的读数。只读
        self.http.mount("GET", r"/v1/evolution", self._evolution)
        # 一份集成记录的试火记录原件（18 U4）：只读本机目录，核过炼档里记的哈希才给
        self.http.mount("GET", r"/v1/evolution/records/(?P<no>[0-9]{3})", self._trial_record)

        # 判官运行器、哮天犬
        self.judge = JudgeRunner(
            JudgeConfig(
                token=self.tok["judge"],
                registry=self.registry,
                bases=dict(cfg.bases),
                judges={
                    **BUILTINS,
                    **connector_plugins(
                        self.registry, self.connectors, self.keyring.get, SubmissionStore(home / "connectors")
                    ),
                },
            ),
            self.graph,
            self.graph,
            self.blobs,
            self.vault,
            self.executor,
        )
        self.dog = Watchdog(
            DogConfig(token=self.tok["watchdog"], interval_s=cfg.dog_interval_s),
            self.graph,
            self.graph,
            control=self.runner,
            sweep=self._sweep if self.executor is not None else None,
        )
        self.url = ""
        self._lease_end_ts: dict[str, int] = {}
        self._close_ts: dict[str, int] = {}

    def _lease_ended_s(self, lease_id: str) -> float | None:
        """执行层按租约标签回收时问的那一句：这个租约在本实例的账上结束多久了（秒）。
        账上查不到、仍在途、或查不到结束那条事件的时刻，都答 None（执行层就不碰）。"""
        l = self.graph.state["leases"].get(lease_id)
        if l is None or l["active"] or "ended_seq" not in l:
            return None
        if lease_id not in self._lease_end_ts:
            seq = l["ended_seq"]
            evs = self.graph.events(l["problem_id"], seq - 1, limit=1, upto=seq)
            if not evs or evs[0]["seq"] != seq:
                return None
            self._lease_end_ts[lease_id] = evs[0]["ts"]
        return (int(time.time() * 1000) - self._lease_end_ts[lease_id]) / 1000

    def _task_state(self, pid: str) -> TaskState | None:
        """任务级环境的清扫问的那一句：这道题现在怎样。账上没有这道题答“不存在”；关了的答关了多久；
        没关的答等人多久了（不在等人是 None）。查不到关题那条事件的时刻答 None（执行层就不碰）。"""
        st = self.graph.state
        p = st["problems"].get(pid)
        if p is None:
            return TaskState(exists=False)
        now = int(time.time() * 1000)
        if p.get("closed"):
            if pid not in self._close_ts:
                seq = p.get("closed_seq")
                evs = self.graph.events(pid, seq - 1, limit=1, upto=seq) if seq else []
                if not evs or evs[0]["seq"] != seq:
                    return None
                self._close_ts[pid] = evs[0]["ts"]
            return TaskState(closed_s=(now - self._close_ts[pid]) / 1000)
        since = waiting_since(st, pid)
        return TaskState(waiting_s=None if since is None else max(0.0, (now - since) / 1000))

    def _companions_check(self, names: tuple) -> None:
        """伴随服务启动时问一次：不在的在日志里说清楚。不在也照常起：它起来之后，巡查把它接进要它的任务网络。"""
        if names and self.taskenvs is None:
            log("executor").warning("登记了伴随服务 %s，这个部署却没有执行层（executor: none）：不起作用", list(names))
            return
        for name in names:
            try:
                p = subprocess.run(["docker", "inspect", "--type", "container", name], capture_output=True, timeout=10)
                there = p.returncode == 0
            except (OSError, subprocess.SubprocessError):
                there = False
            if not there:
                log("executor").warning("伴随服务 %s 现在不在：题里连它的会话等它起来（巡查每轮会把它接上）", name)

    def _sweep(self) -> list[str]:
        """哮天犬的清扫钩子：原有的孤儿清扫（属主进程已死的），加上执行层的回收（启动失败的复查、按租约标签兜底），
        再加任务级环境的料理（认领、题关了或不存在的销毁、等人久了的休眠）。
        三段互不牵连：哪一段出错都不耽误别的；原有那一段的环境故障照旧抛给巡查循环去记。"""
        assert self.executor is not None
        first: BaseException | None = None
        names: list[str] = []
        try:
            names += sweep_orphans()
        except (OSError, subprocess.SubprocessError) as e:
            first = e
        try:
            names += self.executor.reclaim(self._lease_ended_s, self.cfg.reclaim_grace_s)
        except Exception:  # noqa: BLE001  新回收的缺陷不能带倒巡查（过期回收、预算、原有清扫）
            log("watchdog").exception("按租约标签回收出错，本轮跳过")
        try:
            if self.taskenvs is not None:
                names += self.taskenvs.tend(self._task_state, self.cfg.env_hibernate_s, self.cfg.env_close_grace_s)
        except Exception:  # noqa: BLE001  同上：任务级环境的料理出错不能带倒巡查
            log("watchdog").exception("任务级环境的料理出错，本轮跳过")
        if first is not None:
            raise first
        return names

    def _evolution(self, q: dict, body: object) -> dict:
        """GET /v1/evolution：读端（paoding_fenjue.evolution）。题按开题时记下的功法分臂（FJ6），炼档读包外的 JSON。"""
        st = self.graph.state
        ds = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(DOSSIERS.glob("[0-9][0-9][0-9]-*.json"))]
        items = views.problems(st, self.http._ts_of)["items"]
        return {**evolution(ds, st["problems"], items), "as_of": st["seq"]}

    def _trial_record(self, q: dict, body: object) -> dict:
        """GET /v1/evolution/records/{档号}：试火记录原件的摘要（逐臂的模型、版本、题次、过线、花费，逐题次的结论）。

        原件留在跑试火的电脑上（异议 2 甲），由 `scripts/lianhua.py jue --records` 定版时存进本机目录，
        文件名是档号。给之前核一次：原件的摘要要等于炼档里记的 `trial_record.hash`，对不上就只说对不上，
        不给内容。应答里不写目录在哪。"""
        no = q["no"]
        hits = sorted(DOSSIERS.glob(f"{no}-*.json"))
        if not hits:
            raise MountError(404, "unknown_ref", f"没有集成记录 {no}")
        d = json.loads(hits[0].read_text(encoding="utf-8"))
        tr = d.get("trial_record") if isinstance(d.get("trial_record"), dict) else None
        head = {"v": 1, "dossier": no}
        if tr is None:
            return {**head, "state": "no_trial", "detail": "这份集成记录没有试火记录（划线之前的，或还没出读数）"}
        if self.cfg.trial_records_dir is None:
            return {
                **head,
                "state": "not_configured",
                "detail": "没有设本机放试火记录原件的目录（配置里的 trial_records_dir）",
            }
        f = self.cfg.trial_records_dir / f"{no}.json"
        if not f.is_file():
            return {**head, "state": "missing", "detail": f"本机目录里没有 {no}.json：原件在定版评审时才存进去"}
        try:
            record = json.loads(f.read_text(encoding="utf-8"))
            got = record_digest(record)
        except (OSError, ValueError) as e:
            return {**head, "state": "unreadable", "detail": f"{no}.json 读不出来：{type(e).__name__}"}
        if got != tr.get("hash"):
            return {
                **head,
                "state": "mismatch",
                "detail": f"本机的 {no}.json 与集成记录里记的哈希对不上：不显示它的内容",
            }
        return {**head, "state": "ok", "record": _record_view(record)}

    def _analysis_profile(self, pid: str) -> dict:
        """方案分析会话的参数（宿主 intake 工具交给驱动程序的那部分）。每个会话开头取一次，所以榜、模块槽占用、
        模型档案改了，下一个会话就用新的。都是配置层的数据，不来自会话。"""
        a = self.analysis
        src = BANG if BANG.exists() else BANG_SEED
        bang = json.loads(src.read_text(encoding="utf-8")).get("entries", []) if src.exists() else []
        dossiers = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(DOSSIERS.glob("[0-9][0-9][0-9]-*.json"))]
        locks = [{"slot": s, "dossier": d} for s, d in sorted(slot_locks(dossiers).items())]
        models, prices = self._analysis_models()
        return {
            "by": a["by"],
            "bang": bang,
            "locks": locks,
            "pains": list(a["pains"]),
            "canaries": list(a["canaries"]),
            "models": models,
            "prices": prices,
            "access_wait_s": a["access_wait_s"],
            "access_poll_s": 5,
            "model_idle_s": a["model_idle_s"],
            "model_call_s": a["model_call_s"],
            "parallel": a["parallel"],
            "own_repo": a["own_repo"],
            "question_led": a["question_led"],
            "run_limit_s": a["run_limit_s"],
            "wall_lines": a["wall_lines"],
            "budget_lines": a["budget_lines"],
        }

    def _analysis_models(self) -> tuple[dict, dict]:
        """各档位用哪个模型：设置层里与缺省档案同一端点、同一密钥槽、同一线格式的档案，按 tier 取
        （strong → 重档，mid → 中档，light → 轻档）；缺的档位往上一档借，都没有就用缺省档案的模型。
        单价取端点代理的价目表（美元 / 百万 token → 千分之一美元 / 百万 token），与计量同一份表。"""
        profiles = self.settings.store.settings["models"]["profiles"]
        base = next((p for p in profiles if p["name"] == "default"), profiles[0])
        same = [
            p
            for p in profiles
            if (p["endpoint"], p["key_slot"], p.get("format", "anthropic"))
            == (base["endpoint"], base["key_slot"], base.get("format", "anthropic"))
            and p["model"]
        ]
        by_tier = {t: next((p["model"] for p in same if p["tier"] == t), "") for t in ("strong", "mid", "light")}
        fallback = base["model"] or self.cfg.model
        order = ("light", "mid", "strong")
        models: dict = {}
        for tier, want in ANALYSIS_TIERS.items():
            up = order[order.index(want) :]
            models[tier] = next((by_tier[t] for t in up if by_tier[t]), "") or fallback
        prices = {}
        for tier, model in models.items():
            row = self.proxy.prices.models.get(model) if model else None
            if row is not None:
                prices[tier] = [int(round(row["input"] * 1000)), int(round(row["output"] * 1000))]
        return {k: v for k, v in models.items() if v}, prices

    def _retry_view(self, q: dict, body: object) -> dict:
        """GET /v1/problems/{pid}/retry：司南此刻是否在故障退避。{"backoff": null} 或
        {"backoff": {"retry", "in_s", "wait_s", "why"}}（第几次重试、还要等几秒、这一档的间隔、最近一次的原因）。"""
        if q["pid"] not in self.graph.state["problems"]:
            raise MountError(404, "unknown_ref", f"没有题 {q['pid']}")
        s = self.sinans.get(q["pid"])
        return {"problem": q["pid"], "backoff": s.backoff(q["pid"]) if s is not None else None}

    def _retry_now(self, q: dict, body: object) -> dict:
        """POST /v1/problems/{pid}/retry：人点了“立即重试”。没在退避时 409 not_backing_off。"""
        if q["pid"] not in self.graph.state["problems"]:
            raise MountError(404, "unknown_ref", f"没有题 {q['pid']}")
        s = self.sinans.get(q["pid"])
        if s is None or not s.retry_now(q["pid"]):
            raise MountError(409, "not_backing_off", "这道题没在故障退避，不用重试")
        log("sinan").info("%s 人点了立即重试", q["pid"], extra=ctx(problem_id=q["pid"]))
        return {"problem": q["pid"], "backoff": s.backoff(q["pid"])}

    def _telemetry(self, q: dict, body: object) -> dict:
        """GET /v1/problems/{pid}/telemetry?after=N[&limit=M][&kind=K]：运行流水第 N 条之后的条目（19 YH12）。

        pid 取 _stack 是不属于哪一道题的那一份（后端不健康之类）；kind 只要这一种（任务页的告警条读 alert）。"""
        try:
            after = int(q.get("after") or 0)
            limit = int(q.get("limit") or 2000)
        except ValueError:
            raise BadBody("after、limit 是整数") from None
        kind = q.get("kind") or None
        if kind is not None and kind not in TELEMETRY_FIELDS:
            raise BadBody(f"kind 取 {', '.join(sorted(TELEMETRY_FIELDS))} 之一")
        if q["pid"] != TELEMETRY_STACK and q["pid"] not in self.graph.state["problems"]:
            raise MountError(404, "unknown_ref", f"没有题 {q['pid']}")
        return self.telemetry.read(q["pid"], after, max(1, min(limit, 5000)), kind)

    def _activity(self, q: dict, body: object) -> dict:
        """GET /v1/leases/{id}/activity?after=N[&as_of=seq]：会话的工具调用、自述、耗时与花费。

        as_of 是回放：只从事件账里那个 seq 及之前入账的活动段重建（焚决首炼“可回放的实时性”），链校验不过回 409。"""
        try:
            after = int(q.get("after") or 0)
            as_of = int(q["as_of"]) if q.get("as_of") not in (None, "") else None
        except ValueError:
            raise BadBody("after、as_of 是整数") from None
        lease = self.graph.state["leases"].get(q["id"])
        if lease is None:
            raise MountError(404, "unknown_ref", f"没有会话 {q['id']}")
        try:
            out = self.runner.activity(q["id"], after, as_of)
        except ChainBroken as e:
            raise MountError(409, "chain_broken", f"会话 {q['id']} 的入账活动校验不过：{e}") from None
        if out is None:  # 会话还没起来、没留下活动，或工作区已按期清掉；回放时：那一刻还没有入账的活动
            out = {
                "lease": q["id"],
                "role": lease["kind"],
                "live": False,
                "status": "none",
                "rounds": 0,
                "model": "",
                "elapsed_s": 0,
                "spent_usd_milli": 0,
                "closing": False,
                "items": [],
                "next_after": after,
                "total": 0,
                "calls": 0,
                "now": None,
                "last_say": None,
                "anchored_through": None,
                **({"as_of": as_of} if as_of is not None else {}),
            }
        active = bool(lease["active"]) and as_of is None
        return {**out, "problem_id": lease["problem_id"], "kind": lease["kind"], "active": active}

    # 包源表有没有人读：本部署接上了任务级环境才有（适配层按“包源”档位编规格）。没有时设置页不摆包源一节
    packages_live = False

    def sources(self) -> dict[str, Any]:
        """GET /v1/settings/sources：起草服务的两节只读，加包源表内置的那一张（设置里没写 net 一节时用的就是它）。"""
        out = self.kaiti.sources(self.settings.store.settings["caps"], self.graph.cfg.practice)
        out["packages"] = {"builtin": list(PACKAGE_SOURCES)}
        out["live"] = {**out["live"], "packages": self.packages_live, "spans": self.settings.spans_live}
        return out

    def _own_ports(self, *ports: int) -> None:
        """焚决自己的服务口：出口网关对“到私网地址的这些口”硬拒，授权范围里写了那个地址也不开。
        宿主在网桥上的地址网关本来就一律不放行；这一条兜的是宿主在局域网里的那个地址。"""
        if self.taskenvs is not None:
            self.taskenvs.reserved = tuple(sorted({*self.taskenvs.reserved, *ports}))

    # ---------- 起 ----------

    def start(self) -> str:
        """按次序起：图服务 → 判官运行器 → 司南 → 哮天犬。返回图服务的地址。"""
        self._take_writer()
        threading.excepthook = self._thread_died
        self.url = self.http.serve()
        assert self.writer is not None
        self.writer.announce(self.url)  # pd 照这个地址把写交给本进程
        self._own_ports(int(self.url.rsplit(":", 1)[1]))
        log("graph").info(
            "HTTP + SSE 在 %s（链头 seq=%d，题 %d 道；人的令牌在 %s）",
            self.url,
            self.graph.head(),
            len(self.graph.state["problems"]),
            self.cfg.home / "human.token",
        )
        self._spawn("events", self._follow_events)
        self._spawn("judge", self._judge_loop)
        log("judge").info(
            "判官运行器已起：%s", ", ".join(f"{k}@{v['version']}" for k, v in sorted(self.judges.items()))
        )
        self._spawn("memory", self._memory_loop)
        self._spawn("knowledge", self._knowledge_loop)
        self._spawn("sinan", self._sinan_supervisor)
        missing = [k for k in TASK_KINDS if not self.cfg.scripts.get(k)]
        where = "模型容器" if self.launch_mode == "container" else "宿主子进程"
        if self.launch_mode == "local" and self.cfg.backend == "real":
            log("sinan").warning("真 CLI 以宿主子进程运行（launcher: local）：没有模型容器的隔离，只适合本机调试")
        log("sinan").info(
            "司南已起：后端 %s（%s；上游 %s）%s",
            self.cfg.backend,
            where,
            self.upstream_url,
            f"；没有脚本的任务种类不开：{', '.join(missing)}" if missing else "",
        )
        self._spawn("watchdog", self._dog_loop)
        log("watchdog").info(
            "哮天犬已起：每 %.1f 秒一轮%s",
            self.cfg.dog_interval_s,
            "" if self.executor else "（执行层 none，不清扫容器）",
        )
        return self.url

    def _take_writer(self) -> None:
        """拿住数据目录的写者锁：本进程是这份日志唯一的写者，pd 看见锁在这里就经 HTTP 把写交过来，
        不在运行中的图服务背后写（那样要重启才看得见）。锁在建图服务之后才拿：这之间有人写了日志，
        内存里的状态就缺了那几条，照实报错，重起一次即可。"""
        try:
            self.writer = WriterLock(self.cfg.home)
        except WriterBusy as e:
            raise StackError(f"数据目录 {self.cfg.home} 已经有写者（{e}）：同一个数据目录只能起一套全栈") from None
        if self.graph.events(after=self.graph.head(), limit=1):
            self.writer.release()
            self.writer = None
            raise StackError(f"建图服务之后、起服务之前有人写了 {self.cfg.home} 的日志：重起一次即可")

    def _spawn(self, name: str, fn) -> None:
        t = threading.Thread(target=fn, name=name, daemon=True)
        self.threads.append(t)
        t.start()

    def _thread_died(self, a: threading.ExceptHookArgs) -> None:
        """组件线程里没被接住的异常就是缺陷：记下栈与线程名，留在 crashed 里，不吞掉（审计 P1-4）。

        不在线程顶层宽接 Exception：那样缺陷与环境故障混在一起，只剩一行日志。司南的每题线程退出后
        由监管循环按原样重起；判官、哮天犬与事件跟随线程不重起，死了就是死了，看 crashed 与日志。"""
        name = a.thread.name if a.thread is not None else "?"
        if a.exc_type is SystemExit or not any(t is a.thread for t in [*self.threads, *self.workers.values()]):
            self._prev_hook(a)
            return
        self.crashed.append({"thread": name, "error": f"{a.exc_type.__name__}: {a.exc_value}"})
        log(name.split("-", 1)[0]).error(
            "线程因缺陷退出",
            exc_info=(a.exc_type, a.exc_value, a.exc_traceback),
        )

    # ---------- 健康（/healthz）----------

    def _beat(self, name: str, err: BaseException | None = None) -> None:
        b = self.beats.setdefault(name, {"at": 0.0, "error": None, "failures": 0})
        b["at"] = time.monotonic()
        if err is None:
            b["error"] = None
        else:
            b["error"], b["failures"] = f"{type(err).__name__}: {err}"[:300], b["failures"] + 1

    def _loop_health(self, name: str) -> dict:
        """一个后台循环的状态：线程活着、最近一轮没有抛异常，才算好。最近一轮距今多久只作读数，
        不设阈值（判官与会话的一轮可以很长）。"""
        t = next((t for t in self.threads if t.name == name), None)
        b = self.beats.get(name, {})
        alive = bool(t and t.is_alive())
        out = {
            "ok": alive and not b.get("error"),
            "alive": alive,
            "last_tick_age_s": round(time.monotonic() - b["at"], 1) if b.get("at") else None,
        }
        if b.get("error"):
            out["last_error"] = b["error"]
        if b.get("failures"):
            out["failures"] = b["failures"]
        return out

    def _docker_ok(self) -> bool:
        at, ok = self._docker_probe  # docker info 要起子进程：结果留 10 秒
        if time.monotonic() - at > 10:
            ok = docker_available()
            self._docker_probe = (time.monotonic(), ok)
        return ok

    def _practice(self, settings: dict) -> None:
        """内核的练习道信封 = 起草组件的信封数据 + 设置层的练习上限；版本与摘要开题时抄进事件体。"""
        self.graph.cfg = dataclasses.replace(
            self.graph.cfg, practice=load_policy(practice_doc(self.kaiti.envelope, settings["caps"]))
        )

    def health(self) -> dict:
        """图服务之外各组件的状态，交给 GET /healthz（图服务自己的那一项由 HTTP 绑定填）。只读，不改任何状态。"""
        if self._stopped or self.stop_event.is_set():
            return {"stack": {"ok": False, "stopping": True}}
        out = {
            "events": self._loop_health("events"),
            "judge": {**self._loop_health("judge"), "judges": len(self.judges)},
            "sinan": {
                **self._loop_health("sinan"),
                "problems_scheduled": sum(1 for t in self.workers.values() if t.is_alive()),
            },
            "watchdog": self._loop_health("watchdog"),
            "memory": {**self._loop_health("memory"), "case_seal": self.cfg.memory["case_seal"]},
            "knowledge": {**self._loop_health("knowledge"), **self.knowledge.health()},
            "kaiti": {"ok": True, **self.kaiti.state},
            "adapter": {
                "ok": True,
                "backend": self.cfg.backend,
                "launcher": self.cfg.launcher or None,
                "transport": getattr(self.launcher, "transport", None),  # 模型容器的中继通路（unix | tcp）
                "sessions_in_flight": len(self.runner.live),
                "key_set": self.keyring.ready(self.proxy.cfg.key_slot),
            },
        }
        if self.executor is None:
            out["executor"] = {"ok": True, "kind": "none"}
        else:
            ok = self._docker_ok()
            out["executor"] = {"ok": ok, "kind": "docker", **({} if ok else {"last_error": "docker info 失败"})}
            if self.images is not None:  # 做完模型的题开在哪个镜像上；镜像不在时写明这会儿开在哪（不算故障）
                out["executor"]["continuous"] = self.images.state
        return out

    # ---------- 事件流：每条落盘事件一行日志 ----------

    def _follow_events(self) -> None:
        after = self.graph.head()
        L = log("graph")
        while not self.stop_event.is_set():
            evs = self.graph.events(None, after, limit=200)
            for ev in evs:
                after = ev["seq"]
                L.info(
                    "#%d %s %s ← %s%s",
                    ev["seq"],
                    ev["problem_id"],
                    ev["kind"],
                    _who(ev["actor"]),
                    _gist(ev),
                    extra=ctx(
                        seq=ev["seq"],
                        problem_id=ev["problem_id"],
                        kind=ev["kind"],
                        actor=_who(ev["actor"]),
                        lease_id=_lease_of(ev),
                        request_id=_request_of(ev),
                    ),
                )
            self._beat("events")
            if not evs:
                self.stop_event.wait(0.2)

    # ---------- 判官 ----------

    def _judge_loop(self) -> None:
        L = log("judge")
        while not self.stop_event.is_set():
            try:
                for d in self.judge.tick():
                    L.info(
                        "%s 请求 %s → %s（%s）%s",
                        d.get("status"),
                        d.get("request"),
                        d.get("result", "-"),
                        d.get("reason", d.get("code", "")),
                        "" if d.get("status") == "judged" else d,
                        extra=ctx(request_id=d.get("request"), problem_id=d.get("problem_id")),
                    )
                self._beat("judge")
            except (OSError, subprocess.SubprocessError) as e:  # 环境故障（磁盘、docker 命令）：记下，下一轮照常
                L.exception("tick 失败")
                self._beat("judge", e)
            self.stop_event.wait(self.cfg.poll_s)

    # ---------- 通鉴：召回复核与关题封存 ----------

    def _memory_loop(self) -> None:
        L = log("memory")
        while not self.stop_event.is_set():
            try:
                r = self.memory.tick()
                for d in r["recalled"]:
                    L.info("%s 召回：%s %s", d["problem_id"], d["status"], d.get("facts", d.get("code", "")))
                for pid in r["sealed"]:
                    L.info("%s 已封存判例", pid, extra=ctx(problem_id=pid))
                self._beat("memory")
            except OSError as e:  # 磁盘等环境故障：记下，下一轮照常
                L.exception("tick 失败")
                self._beat("memory", e)
            self.stop_event.wait(self.cfg.poll_s)

    # ---------- 书库：导入作业一次推进一步，回收站到期清理 ----------

    def _knowledge_loop(self) -> None:
        L = log("knowledge")
        while not self.stop_event.is_set():
            try:
                for d in self.knowledge.tick():
                    L.info("资料导入：%s", d)
                self._beat("knowledge")
            except OSError as e:  # 磁盘等环境故障：记下，下一轮照常
                L.exception("tick 失败")
                self._beat("knowledge", e)
            self.stop_event.wait(self.cfg.poll_s)

    # ---------- 司南：每道未关的题一个循环 ----------

    def _sinan_supervisor(self) -> None:
        while not self.stop_event.is_set():
            for pid, p in sorted(self.graph.state["problems"].items()):
                t = self.workers.get(pid)
                if p.get("closed") or (t is not None and t.is_alive()):
                    continue
                t = threading.Thread(target=self._sinan_loop, args=(pid,), name=f"sinan-{pid}", daemon=True)
                self.workers[pid] = t
                t.start()
            self._beat("sinan")
            self.stop_event.wait(self.cfg.poll_s)

    def _sinan_loop(self, pid: str) -> None:
        """一道题一个司南实例：调度在本线程，会话在它的线程池里并行（至多 max_sessions 个）。"""
        L = log("sinan")
        tel = self.telemetry
        sinan = Sinan(
            SinanConfig(
                token=self.tok["sinan"],
                ttl_s=self.cfg.ttl_s,
                max_sessions=self.cfg.max_sessions,
                clock=self.sinan_clock,
            ),
            self.graph,
            self.graph,
            self.blobs,
            self.runner,
        )
        self.sinans[pid] = sinan
        last = None
        L.info("%s 开始调度（并发上限 %d）", pid, self.cfg.max_sessions, extra=ctx(problem_id=pid))
        try:
            while not self.stop_event.is_set():
                if collect_logged(sinan, L, pid, 0, tel):
                    last = None
                choice = sinan.pick(pid)
                if choice.get("stop") == "closed":
                    p = self.graph.state["problems"][pid]
                    L.info("%s 已关题，终态 %s", pid, p.get("terminal"), extra=ctx(problem_id=pid))
                    tel.emit(pid, "sched", event="closed", why=p.get("terminal"))
                    return
                if "do" in choice and not self.cfg.scripts.get(choice["do"]["kind"]):
                    note = f"没有 {choice['do']['kind']} 的会话后端（假 CLI 脚本），等配置"
                    said = {"event": "wait", "why": "no_backend", "role": choice["do"]["kind"]}
                elif "do" in choice and not self.keyring.ready(self.proxy.cfg.key_slot):
                    note = f"模型密钥未设（槽 {self.proxy.cfg.key_slot}），等设置页或 pd keys set 注入"
                    said = {"event": "wait", "why": "no_key", "role": choice["do"]["kind"]}
                else:
                    r = sinan.dispatch(pid) if "do" in choice else choice
                    if "started" in r:
                        w = r["started"]
                        tel.emit(
                            pid,
                            "sched",
                            event="started",
                            role=w["kind"],
                            target=w.get("target"),
                            lease=r["lease"],
                            in_flight=len(sinan.in_flight()),
                        )
                        L.info(
                            "%s %s 会话开始：租约 %s%s（在途 %d）",
                            pid,
                            w["kind"],
                            r["lease"],
                            f" → {w['target']}" if w.get("target") else "",
                            len(sinan.in_flight()),
                            extra=ctx(problem_id=pid, lease_id=r["lease"]),
                        )
                        last = None
                        continue  # 还有空位就接着开下一项
                    note = _note(r)
                    said = _said(r)
                if note != last:
                    L.info("%s %s", pid, note, extra=ctx(problem_id=pid))
                    tel.emit(pid, "sched", **said)
                    last = note
                if sinan.in_flight():
                    # 有会话跑完就立刻醒。会话几乎总是在这一段等待里结束：收回的记录在这里逐条记，不能丢
                    if collect_logged(sinan, L, pid, self.cfg.poll_s, tel):
                        last = None
                else:
                    self.stop_event.wait(self.cfg.poll_s)
        finally:
            # 关题时还在途的会话（并行的另一条路线已把题解掉）：叫停，不让它在已关的题上继续花钱。
            # 停机时 stop() 已经叫停过。两种情况都等它们收尾并各记一行，最多等 30 秒。
            if not self.stop_event.is_set():
                for f in sinan.in_flight():
                    L.info(
                        "%s 已关题，叫停在途会话：租约 %s",
                        pid,
                        f["lease"],
                        extra=ctx(problem_id=pid, lease_id=f["lease"]),
                    )
                    self.runner.kill(f["lease"], "problem_closed")
            deadline = time.monotonic() + 30
            while sinan.in_flight() and time.monotonic() < deadline:
                collect_logged(sinan, L, pid, self.cfg.poll_s, tel)
            sinan.close()
            if self.sinans.get(pid) is sinan:
                del self.sinans[pid]

    # ---------- 哮天犬 ----------

    def _dog_loop(self) -> None:
        L = log("watchdog")
        while not self.stop_event.is_set():
            try:
                r = self.dog.tick()
                for k in ("expired", "soft", "killed", "closed", "swept", "alerts"):
                    if getattr(r, k):
                        L.info("%s: %s", k, getattr(r, k))
                self._dog_telemetry(r)
                self.alerts.tick()
                # 回收站过期（软删 30 天）：清会话目录，账与留档不动
                gone = purge_workspaces(self.graph.state, self.runner.cfg.root, int(time.time() * 1000))
                if gone:
                    L.info("回收站过期，已清工作区：%s", gone)
                self._beat("watchdog")
            except (OSError, subprocess.SubprocessError) as e:  # 环境故障（磁盘、docker 命令）：记下，下一轮照常
                L.exception("tick 失败")
                self._beat("watchdog", e)
            self.stop_event.wait(self.cfg.dog_interval_s)

    def _dog_telemetry(self, r: Any) -> None:
        """哮天犬这一轮的动作写进运行流水（19 YH12）：按租约找到题，一个动作一条；后端不健康记在 _stack。"""
        leases = self.graph.state["leases"]

        def of(lid: str) -> str | None:
            lease = leases.get(lid)
            return str(lease["problem_id"]) if lease is not None else None

        for action in ("expired", "soft"):
            for lid in getattr(r, action):
                pid = of(lid)
                if pid is not None:
                    self.telemetry.emit(pid, "dog", action=action, lease=lid)
        for lid, why in r.killed:
            pid = of(lid)
            if pid is not None:
                self.telemetry.emit(pid, "dog", action="killed", lease=lid, why=why)
        for pid in r.closed:
            self.telemetry.emit(pid, "dog", action="closed")
        for pid, why in r.limits:
            if (pid, why) not in self._limits_said:
                self._limits_said.add((pid, why))
                self.telemetry.emit(pid, "dog", action="limit", why=why)
        for a in r.alerts:
            self.telemetry.emit(TELEMETRY_STACK, "dog", action="unhealthy", why=a.get("backend"))

    # ---------- 停 ----------

    def stop(self, grace_s: float = 20.0) -> None:
        """优雅退出：先叫停在途会话（假 CLI 进程树、执行容器），等各循环收尾，再关服务。不留孤儿进程与容器。"""
        if self._stopped:
            return
        self._stopped = True
        L = log("stack")
        L.info("停机：收掉在途会话 %s", sorted(self.runner.live) or "（无）")
        self.stop_event.set()
        for lid in list(self.runner.live):
            self.runner.kill(lid, "shutdown")
        deadline = time.monotonic() + grace_s
        for t in [*self.workers.values(), *self.threads]:
            t.join(max(0.1, deadline - time.monotonic()))
        stuck = [t.name for t in [*self.workers.values(), *self.threads] if t.is_alive()]
        if stuck:
            L.warning("这些线程没在 %.0f 秒内收尾：%s", grace_s, stuck)
            for lid in list(self.runner.live):
                self.runner.kill(lid, "shutdown")
        if self.taskenvs is not None:
            self.taskenvs.close()  # 停下，不删：题没关，下一次起来认领回来
        if self.executor is not None:
            self.executor.close()
        if self.launch_mode == "container":
            self.launcher.close()
        self.endpoint.close()
        self.proxy.close()
        if self.upstream is not None:
            self.upstream.close()
        self.http.close()
        # 通鉴：已关的题停机前封存。关题时还在途的会话上面刚收完（封存要等它们交回用量），而封存循环已经停了；
        # 不在这里封，下一次起来、封存循环转第一圈之前开的题就匹配不到它（评测台两次接连起停全栈时就是这样）
        try:
            sealed = self.memory.seal_closed()
            if sealed:
                L.info("停机前封存判例：%s", sealed)
        except OSError:  # 磁盘等环境故障：记下，照常停；下一次起来的封存循环会补上
            L.exception("停机前封存判例失败")
        self.memory.close()
        self.knowledge.close()
        if threading.excepthook == self._thread_died:
            threading.excepthook = self._prev_hook
        if self.writer is not None:
            self.writer.release()  # 服务都关了才放：放了之后 pd 就在本机写
        L.info("已停：链头 seq=%d", self.graph.head())
        if self.crashed:
            L.error("有组件线程因缺陷退出：%s", self.crashed)


def _who(actor: dict) -> str:
    return actor["kind"] + (f"/{actor['role']}" if actor.get("role") else "")


def _lease_of(ev: dict) -> str | None:
    b = ev.get("body") or {}
    if ev["kind"] == "lease":
        return f"l_{ev['seq']}"  # 租约 id 由签发它的事件序号派生（reducer 的 apply）
    v = b.get("lease")
    return v if isinstance(v, str) else None


def _request_of(ev: dict) -> str | None:
    b = ev.get("body") or {}
    if ev["kind"] == "request_judge":
        return f"j_{ev['seq']}"  # 同上：判定请求的 id
    v = b.get("request")
    return v if isinstance(v, str) else None


def _gist(ev: dict) -> str:
    b = ev.get("body") or {}
    k = ev["kind"]
    if k == "lease":
        return f"（{b.get('kind')}{' → ' + b['target'] if b.get('target') else ''}，预留 {b.get('reserve', {}).get('usd_milli')} 毫美元）"  # noqa: E501
    if k == "release":
        return f"（{b.get('lease')}：{b.get('outcome')}）"
    if k == "judge_verdict":
        return f"（{b.get('request')}：{b.get('result')}）"
    if k == "close_problem":
        return f"（终态 {b.get('terminal')}）"
    if k == "cost":
        return f"（{b.get('source')} {b.get('usd_milli')} 毫美元）"
    if k in ("add_fact", "add_intent", "open_problem"):
        return f"（{b.get('title', '')}）"
    if k == "request_judge":
        return f"（{b.get('target')} ← {b.get('judge_id')}）"
    return ""


def _base(v: Any) -> str:
    if not isinstance(v, str) or not v:
        raise ValueError(f"executor.continuous_base 是一个基础规格名（executor.bases 里登记的），不是 {v!r}")
    return v


def _companions(v: Any) -> tuple:
    """executor.companions：容器名的列表。名字照容器服务的规矩（字母数字打头，只有字母数字与 _ . -）；
    不写端口、不写地址：放行哪个口由规则定，这里只说“这个名字是一台本机容器”。"""
    if not isinstance(v, list) or not all(isinstance(x, str) and _CONTAINER.fullmatch(x) for x in v):
        raise ValueError(f"executor.companions 是本机容器名的列表（例如 [pd-relay-8810]），不是 {v!r}")
    if any(re.fullmatch(r"\d{1,3}(?:\.\d{1,3}){3}", x) for x in v):
        raise ValueError(f"executor.companions 写容器名，不写地址：{v!r}")
    return tuple(dict.fromkeys(x.lower() for x in v))


def _flag(v: Any, name: str) -> bool:
    if not isinstance(v, bool):
        raise ValueError(f"{name} 是 true 或 false，不是 {v!r}")
    return v


def _note(r: dict) -> str:
    if r.get("wait") == "backoff":  # 只在换档时变：每一档记一行
        return f"故障退避：第 {r['retry']} 次重试前等 {r['wait_s']} 秒（{r['why']}）"
    if "wait" in r:
        return f"等待：{r['wait']}" + ("（并发上限已满）" if r["wait"] == "capacity" else "")
    why = r.get("stop")
    if why == "needs_human":
        return f"需要人：{[i.get('target') for i in r.get('items', [])]}"
    if why == "idle":
        return "没有可做的事，等新事件（Hint、审批或判定）"
    return f"停：{why} {r.get('detail', '')}".rstrip()


def _said(r: dict) -> dict[str, Any]:
    """司南这一步的决定写进运行流水的样子（19 YH12）：只有理由码与数，不带说明文字（说明在日志里）。"""
    if r.get("wait") == "backoff":
        return {"event": "wait", "why": "backoff", "retry": r.get("retry"), "wait_s": r.get("wait_s")}
    if "wait" in r:
        return {"event": "wait", "why": r["wait"]}
    return {"event": "stop", "why": r.get("stop")}


def default_static() -> Path | None:
    d = ROOT / "web" / "dist"
    return d if (d / "index.html").is_file() else None
