"""CLI 后端绑定（§3.4.2 十项表）。只构造命令；模型容器的命令由 container.py 执行，离线预备阶段不运行真 CLI。

依据：该 CLI 2.1.326 的帮助文本（`claude --help`，2026-11-17 读取）。帮助文本里没有 `--max-turns`，
回合上限因此默认由 Adapter 从事件流计数执行，见 docs/m0/dissent-002-adapter.md；D4 真机核对后再定。

容器内只有任务令牌：ANTHROPIC_API_KEY=任务令牌，ANTHROPIC_BASE_URL=端点代理。真实密钥只在代理进程里。
"""

from __future__ import annotations

import importlib.util
import json
import shlex
import sys
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from paoding_executor.contract import WAIT_MAX_S

# 文件工具：照 CLI 实际给的写。--bare 设 CLAUDE_CODE_SIMPLE=1，自带工具只剩 Bash、Read、Edit 三样，--tools 只在
# 这三样里筛，--restricted 再去掉 Bash：写成 Read,Write,Edit,Glob,Grep 时模型实际只有 Read、Edit，调 Write
# 得到“No such tool available”（cz 2026-12-06 真机看到；2.1.337 上用假上游录请求核过）。保留 --bare（cz 定的）：
# 新建文件用 Edit（old_string 留空），找文件、搜内容用 exec。会话起来时核对 CLI 报的工具清单（session.py）
FILE_TOOLS = ("Read", "Edit")
PROXY_TOOLS = ("exec", "submit", "show")  # 开放道的 solve 用 exec、show、deliver（session.py 按角色给）
MCP_NAME = "paoding"
CLOSING_PROMPT = (
    "收尾：本任务即将结束。请用 submit 提交你已有的结论；"
    "若没有结论，提交 final.outcome=unsolved 并在 suggestions 里写下排除过的方向。"
)
# 开放道的两种收尾（docs/design/open-lane/ §3.3）
SOLVE_CLOSING_BUDGET = (
    "收尾：预算或时间快用完了。现在就用 deliver 交出你此刻最好的结果："
    "做完了的部分写进答案与 claims，没做完的写进 unverified，做不下去就 outcome=blocked 并写 needs。不要再开新的探索。"
)
# 子任务的收尾（体质修炼 011；17 §8.5 最后一条）：给它的钱或时间快用完了、人叫停了、主循环已经交付
SUB_CLOSING = (
    "收尾：给你的钱或时间快用完了（或者这一轮已经结束）。现在就用 writeback 写回交给你的这一项："
    "做出来了标 done，写一句结论与留档编号；没做完标 stuck，写清做到哪、卡在哪、下一步。不要再开新的探索。"
)
SOLVE_CLOSING_RELAY = (
    "你还没有交付。如果已经满足交付标准，现在就用 deliver 交付。"
    "如果还没做完，把进度写进工作区的 NOTES.md（做了什么、发现了什么、排除了什么、下一步），然后结束；"
    "下一个会话会读这份笔记接着做。"
)

# 引擎打断了一轮之后续接（--resume）时放在续接词前面的话（根因报告毛病 3）。CLI 被 SIGINT 打断时，正在等的那次工具
# 调用的结果被它换成固定话术“The user doesn't want to proceed … STOP … wait for the user to tell you how to proceed”，
# 接着补一句 “[Request interrupted by user for tool use]”，续接时还替模型补一句 “No response requested.”（CLI 2.1.346
# 上核过）。模型于是以为有人拒绝了它、要它停下等话。打断都是引擎做的（软线收尾、停滞续接、换窗前请记笔记），用我们
# 自己的话说清楚。
INTERRUPTED_NOTE = (
    "（引擎说明）上一轮是引擎打断的，不是有人拒绝你：命令行工具被打断时会自动补上 “The user doesn't want to proceed "
    "with this tool use … STOP … wait for the user” 和 “[Request interrupted by user …]”，还会替你补一句 "
    "“No response requested.”。这几句都不是人说的，没有人在等你回话，不用停下。被打断的那次调用没有拿到结果；"
    "它是命令的话，可能还在执行环境里跑。下面是引擎这次要你做的：\n"
)

# 复核会话的收尾（体质修炼 002）：只有一轮，不接力
REVIEW_CLOSING = (
    "收尾：现在就用 review 交回读数。已经核到的主张照实写，还没核到的标 unclear 并在 note 里说没来得及核；"
    "没能重跑的自检写 not_rerun。不要再开新的检查。"
)


# CLI 自己认得、按自己的价目估得准花费的模型名：空（CLI 缺省）、别名、带 claude- 的 id（含云厂商前缀的写法）。
# 别的名字（Anthropic 兼容端点上的别家模型）CLI 不认，按替代价目估，比代理的实计高出一个数量级，
# --max-budget-usd 会在实际只花了预留的零头时就把会话停掉（第三轮评测里会话这样被提前停过）。
CLIENT_PRICED_ALIASES = frozenset({"default", "sonnet", "opus", "haiku", "opusplan"})


def client_priced(model: str) -> bool:
    """CLI 能不能按自己的价目估这个模型的花费。估不准的不给 --max-budget-usd：硬顶本来就在端点代理（I6），
    CLI 这一道只是进程内的第二道线，估不准时它不是第二道线，是一道错的线。"""
    m = model.strip().lower()
    return not m or m in CLIENT_PRICED_ALIASES or "claude-" in m


def context_env(model: str, window: int, compact_at: int) -> dict[str, str]:
    """告诉 CLI 上下文的真话（19 YH2）。CLI 不认的模型名按它猜的窗口压缩：猜大了就一直不压、越来越慢直到超限，
    猜小了就压得太勤。判法与 client_priced 同一个：CLI 认不准的模型，档案登记了窗口就照登记的给
    （CLAUDE_CODE_MAX_CONTEXT_TOKENS），后台的小调用也指向同一个模型名（ANTHROPIC_DEFAULT_HAIKU_MODEL），免得它向端点
    要一个对方不认的名字；CLI 认得的模型窗口由它自己定，登记的数不去盖它。登记了压缩比例（百分数）的，不论认不认得
    都给（CLAUDE_AUTOCOMPACT_PCT_OVERRIDE）：上下文越长单次调用越慢，早点压是档案主人对快慢的选择。都没登记：什么都不加。"""
    env: dict[str, str] = {}
    unknown = bool(model) and not client_priced(model)
    if window and unknown:
        env["CLAUDE_CODE_MAX_CONTEXT_TOKENS"] = str(window)
    if compact_at:
        env["CLAUDE_AUTOCOMPACT_PCT_OVERRIDE"] = str(compact_at)
    if unknown:
        env["ANTHROPIC_DEFAULT_HAIKU_MODEL"] = model
    return env


def session_uuid(lease_id: str, window: int = 0) -> str:
    """--session-id 取租约派生的 UUID：同一租约恒得同一 UUID，收尾轮据此 --resume。
    window：压缩接续（焚决 22 第 5 节）换过几次窗口；换了窗口是新的会话标识，0 即开起时的那一个（与从前相同）。"""
    tail = f":window:{window}" if window else ""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"paoding:lease:{lease_id}{tail}"))


@dataclass
class LaunchPlan:
    lease_id: str
    workspace: Path
    system_prompt_file: Path  # ①–⑤
    user_prompt: str  # ⑥⑦，或收尾轮提示
    mcp_config_file: Path
    proxy_tools: tuple[Any, ...] = PROXY_TOOLS  # reason 不挂 exec
    proxy_url: str = ""
    task_token: str = ""
    max_budget_usd: float = 0.0
    max_turns: int = 0
    resume: bool = False
    model: str = ""  # 按任务解析出的模型 id（宪章 03 §3.2）；空即用 CliBinding.model
    context_window: int = 0  # 模型档案登记的上下文窗口（token）；0 即没登记，CLI 按它自己认的
    compact_at: int = 0  # 模型档案登记的压缩比例（百分数）；0 即 CLI 缺省
    program: list[str] | None = None  # 驱动程序的会话：代替 CliBinding.program，其余参数与环境照旧（焚决 13 §3）
    window: int = 0  # 压缩接续换过几次窗口（焚决 22 第 5 节）：决定会话标识


# CLI 等一次工具调用的上限（毫秒）。exec 与 jobs wait 至多 WAIT_MAX_S 秒才回，再留两分钟给留档与网络；CLI 先放弃的
# 话，这一轮断掉、命令还在环境里跑，下一个会话不知道它（执行模型重做 1e 接线）。CLI 有两道线，都要设：
# - MCP_TOOL_TIMEOUT：一次调用的总时长；
# - CLAUDE_CODE_MCP_TOOL_IDLE_TIMEOUT：工具端多久一个字节、一条进度都没回就放弃。不设是 300 秒（低于 30 秒的按 30 秒），
#   我们的 exec 等待期间不回进度，于是等满 300 秒的调用被 CLI 掐掉，报 “sent no response or progress for 300s”
#   （根因报告毛病 2；r8、r9、r10 各 5、2、2 次）。CLI 2.1.346 上核过：只设前一个，静默 320 秒的调用 300 秒被掐；
#   两个都设 720000，320 秒的调用等完。
TOOL_TIMEOUT_MS = (WAIT_MAX_S + 120) * 1000


@dataclass
class CliBinding:
    program: list[Any] = field(default_factory=lambda: ["claude"])
    max_turns_flag: bool = False  # 帮助文本未列出 --max-turns；D4 真机核对前不传
    model: str = ""  # 非空时传 --model（例如 Anthropic 兼容端点上的别家模型名）
    path_prefix: tuple[Any, ...] = ()  # 加在 CLI 进程 PATH 前面的目录（宿主子进程：CLI 与它要的 node 所在目录）

    def command(self, plan: LaunchPlan) -> tuple[list[str], dict[str, str]]:
        allowed = list(FILE_TOOLS) + [f"mcp__{MCP_NAME}__{t}" for t in plan.proxy_tools]
        sid = session_uuid(plan.lease_id, plan.window)
        argv = [
            *(plan.program or self.program),
            "-p",
            plan.user_prompt,  # 1 无交互运行与事件流
            "--output-format",
            "stream-json",
            "--verbose",
            "--bare",  # 2 可复现启动，鉴权只认 API 密钥；自带工具随之只剩 Bash、Read、Edit（见 FILE_TOOLS）
            "--tools",
            ",".join(FILE_TOOLS),  # 3 去掉命令执行能力
            "--restricted",
            "--mcp-config",
            str(plan.mcp_config_file),  # 4 挂载代理工具
            "--strict-mcp-config",
            "--allowedTools",
            ",".join(allowed),  # 5 工具放行
            "--permission-prompts",
            "none",
            "--append-system-prompt-file",
            str(plan.system_prompt_file),  # 6 注入任务包
            *(["--resume", sid] if plan.resume else ["--session-id", sid]),  # 7 会话标识与续接
        ]
        model = plan.model or self.model
        if plan.max_budget_usd and client_priced(model):  # 8 花费上限（客户端估算，可能略超）
            argv += ["--max-budget-usd", f"{plan.max_budget_usd:.2f}"]
        if model:
            argv += ["--model", model]
        if plan.max_turns and self.max_turns_flag:
            argv += ["--max-turns", str(plan.max_turns)]
        env = {
            "ANTHROPIC_BASE_URL": plan.proxy_url,
            "ANTHROPIC_API_KEY": plan.task_token,
            "HOME": str(plan.workspace.parent / "home"),
            "PATH": ":".join([*self.path_prefix, "/usr/local/bin:/usr/bin:/bin"]),
            "LANG": "C.UTF-8",
            "MCP_TOOL_TIMEOUT": str(TOOL_TIMEOUT_MS),
            "CLAUDE_CODE_MCP_TOOL_IDLE_TIMEOUT": str(TOOL_TIMEOUT_MS),
            **context_env(model, plan.context_window, plan.compact_at),
        }
        return argv, env  # 9 计量对照与 10 终止由运行器处理


def mcp_config(url: str) -> str:
    return json.dumps({"mcpServers": {MCP_NAME: {"type": "http", "url": url}}}, sort_keys=True)


def container_argv(
    image: str,
    name: str,
    network: str,
    workspace: Path,
    session_dir: Path,
    argv: list[str],
    env: dict[str, str],
    *,
    home: Path | None = None,
    user: str | None = None,
    labels: dict[str, Any] | None = None,
    mounts: tuple[Any, ...] = (),
    memory: str | None = None,
    pids: int | None = None,
) -> list[str]:
    """模型容器的 docker run 命令：只挂工作区、会话目录（只读）与它自己的 HOME；出站只到工具端点与代理所在网络。

    由 container.py 的 ContainerLauncher 执行。argv 与 env 里的路径须已换成容器内的路径。
    `--init`：CLI 不当 1 号进程，SIGTERM/SIGINT 按默认语义送到（1 号进程会忽略没装处理器的信号）。"""
    out = [
        "docker",
        "run",
        "--rm",
        "--init",
        "--name",
        name,
        "--label",
        "paoding.model=1",
        "--network",
        network,
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--read-only",
        "--tmpfs",
        "/tmp",
        "--mount",
        f"type=bind,src={workspace},dst=/workspace,bind-propagation=rprivate",
        "--mount",
        f"type=bind,src={session_dir},dst=/session,readonly",
        "-w",
        "/workspace",
    ]
    if home is not None:  # 会话状态（--resume 要读）跨两轮保留；套在只读的 /session 之外
        out += ["--mount", f"type=bind,src={home},dst=/home/pd"]
    for src, dst in mounts:
        out += ["--mount", f"type=bind,src={src},dst={dst},readonly"]
    if user:
        out += ["--user", user]
    if memory:
        out += ["--memory", memory]
    if pids:
        out += ["--pids-limit", str(pids)]
    for k, v in sorted((labels or {}).items()):
        out += ["--label", f"{k}={v}"]
    for k, v in sorted(env.items()):
        out += ["-e", f"{k}={v}"]
    return out + [image, *argv]


FAKE_CLI = Path(__file__).with_name("fakecli.py")
FAKE_CLI_IN_CONTAINER = "/opt/paoding/fakecli.py"


def fake_program(in_container: bool = False) -> list[str]:
    """脚本化假 CLI：接受与真 CLI 同一组参数，脚本由 PD_FAKE_SCRIPT 指定。
    in_container：在模型容器（通用 Python 镜像）里跑，假 CLI 由启动器只读挂到固定路径。"""
    if in_container:
        return ["python", "-I", FAKE_CLI_IN_CONTAINER]
    return [sys.executable, "-I", str(FAKE_CLI)]


DRIVERS = {"tunshi": Path(__file__).with_name("tunshi_cli.py")}
DRIVER_DIR_IN_CONTAINER = "/opt/paoding"
DRIVER_LIB_IN_CONTAINER = "/opt/paoding/lib"  # 驱动程序要的两个纯标准库的包（paoding_fenjue、paoding_graph）挂在这里


def driver_program(name: str, in_container: bool = False) -> list[str]:
    """固定流程的驱动程序：接受与真 CLI 同一组参数（`-p`、`--mcp-config`、`--resume`…），输出同形的事件流。
    in_container：在模型容器（通用 Python 镜像）里跑，程序与它要的包由启动器只读挂到固定路径（driver_mounts）。"""
    src = DRIVERS[name]
    if in_container:
        return ["python3", "-I", f"{DRIVER_DIR_IN_CONTAINER}/{src.name}"]
    return [sys.executable, "-I", str(src)]


def driver_mounts(name: str) -> tuple[tuple[str, str], ...]:
    """模型容器里跑驱动程序要只读挂进去的东西：程序本身，与两个包的源码目录（都只用标准库）。"""
    src = DRIVERS[name]
    out = [(str(src), f"{DRIVER_DIR_IN_CONTAINER}/{src.name}")]
    for pkg in ("paoding_fenjue", "paoding_graph"):  # 只取包的目录，不 import 它（跨组件只经契约）
        spec = importlib.util.find_spec(pkg)
        if spec is None or not spec.submodule_search_locations:
            raise RuntimeError(f"找不到包 {pkg}")
        out.append((str(Path(next(iter(spec.submodule_search_locations)))), f"{DRIVER_LIB_IN_CONTAINER}/{pkg}"))
    return tuple(out)


def describe(argv: list[str]) -> str:
    return " ".join(shlex.quote(a) for a in argv)
