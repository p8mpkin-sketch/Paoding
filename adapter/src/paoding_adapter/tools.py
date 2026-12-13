"""代理工具（§3.4.2）：exec 转执行层，submit 转图服务，show 读图服务；运行时扩权开着时另有 request_access
（docs/design/runtime-grants/ §6）转图服务的 request_scope。Worker 对外的全部通道。

一个 ToolHost 对应一个会话（= 一个任务 = 一个租约）。它持有该会话的令牌，模型看不见令牌，
只看见工具。这里不做规划、不做重试策略、不解释领域内容（3.4.6）。

Op 到内核操作的翻译：
- `*_path`：工作区里的文件，读出后登记为 authored 类，再把 ArtifactId 填进 body_ref / spec_ref。
  路径须落在工作区内，解析符号链接后越界即拒（schema_error）。
- `claim_done`：不是内核操作。登记候选（authored），再提交 request_judge，判官取登记判据时的那一个。
  候选可以是工作区里的文件（candidate_path），也可以直接是答案字符串（candidate）；两样都给时以文件为准。
- `tmp_id`：本次 submit 内，后一条可用前一条的 tmp_id 指代它的 id。
- 同一操作连续被拒 3 次后不再转发（3.4.4），直接返回上次的拒绝码。
- `deliver`（开放道的求解会话，docs/design/open-lane/ §3.4）：答案是文字或工作区文件，登记为 authored，
  再提交内核的 deliver；主张与自检的依据只填执行留档或材料的编号，内核逐个查真伪。
- 任务级环境上的做完模型会话（执行模型重做 17 §6，功法 h3.base@3）：`exec` 转到这道题的环境，多 `wait_s`
  与 `background`，到时不杀、转后台；`jobs` 看、等、停后台任务；`env` 看环境现状或叫一次重建；`ask_human`
  提交内核的 ask。执行层攒着的通知（后台任务跑完了、环境休眠时停了哪些任务）随任意一个工具的返回带出去。

工具入参是模型写的、未经校验的 JSON：只经解析层的 `Obj` 读，形状不对抛 `BadBody`，`call` 与 `_one`
只接这一种异常并转成 `schema_error`。其余异常（KeyError、TypeError 等）是本组件或下游的缺陷，原样抛出，
由会话层按任务失败处理，不说成是模型的输入错误。
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import secrets
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from paoding_executor.contract import WAIT_MAX_S, WAIT_S, ExecPort, NoSuchJob, TaskEnvPort
from paoding_fenjue.contract import View, current
from paoding_graph.contract import (
    OPEN_SHIFT_CEILING,
    BadBody,
    BlobPort,
    GraphPort,
    GraphReader,
    JCSError,
    Obj,
    canonicalize,
    node_levels,
    spawns,
    wall_used_ms,
)

from . import autopilot as ap
from . import carry, creds, pool, tunshi
from . import focusbox as fb
from . import situation as sit

LOG = logging.getLogger("adapter")

MAX_SAME_REJECT = 3
KB_SEARCH_MAX = 40  # 每个会话至多检索 40 次、读 200 段（资料库设计“执行中检索”：检索不花钱，但占上下文）
KB_READ_MAX = 200
KB_K_MAX = 20
SHOW_RANGE_MAX = 8 * 1024
# 交付时的环境清单（17 §6.6）：镜像自带的清单头几行、python 与虚拟环境里 pip 装的、全部系统包与版本
MANIFEST_CMD = (
    "echo '[镜像]'; head -n 4 /etc/paoding/*/manifest.txt 2>/dev/null; "
    "echo '[python]'; python3 --version 2>&1; "
    f"echo '[pip：{sit.VENV}]'; "
    f"if [ -x {sit.VENV}/bin/python ]; then {sit.VENV}/bin/python -m pip list --local --format=freeze "
    "--disable-pip-version-check 2>/dev/null; fi; "
    "echo '[系统包]'; dpkg-query -W -f '${Package}=${Version}\\n' 2>/dev/null | sort; true"
)
SPAWN_POLL_S = 2.0  # spawn 的 wait_s 多久看一次账（子任务结束是事件，读端在本进程里）

# 空等（根因报告毛病 1）：一条只有 sleep（可以夹 date、true）的命令什么也不做，只是让墙钟走。r8 里含 sleep 的命令
# 62 条共 92 分钟：等后台任务时 sleep 240 一次次地睡（任务早跑完了也照睡满），没事可做时睡着等收尾。工具端认出这种
# 命令不交给执行环境：有后台任务在跑就等到有一个跑完（或睡够），领头的有子任务在做就等子任务；什么都没在跑就不睡，
# 当场回一句。
_NAP_PART = r"(?:sleep\s+\d+(?:\.\d+)?[smh]?|date(?:\s+[^;&|`$()<>]*)?|true|:)"
_NAP = re.compile(rf"^\s*{_NAP_PART}(?:\s*(?:;|&&)\s*{_NAP_PART})*\s*;?\s*$")
_NAP_UNIT = {"": 1, "s": 1, "m": 60, "h": 3600}
NAP_POLL_S = 2.0  # 空等改成等后台任务时多久看一次
# 多题并行里被截断的件自动再交一次（r13）：头一轮的子任务花到自己那一份的这个百分数还没写回就结束了，算钱用完被截断
REHAND_CUT_PCT = 90
REHAND_NOTE = (
    "（系统再交）这一件上一次的子任务把那一份钱用完了，被截断，没写回，也没说卡住：接着做，先看工作区里上一次留下的"
    "文件，别从头再来；做出来或做不下去都用 writeback 写回。原来的交代："
)
NAP_MIN_S = 30  # 短于这个的 sleep 照常执行（等服务起来、隔开请求这类短停）
NAP_IDLE = (
    "这条命令只是 sleep，现在没有在跑的后台任务，也没有在做的子任务：睡下去什么也不会变，没有执行。"
    "接着做计划里没做完的项；都做完或都卡住了，就照实交付（子任务用 writeback 标 stuck），不用等系统叫你收尾。"
)


def nap_seconds(cmd: str) -> float | None:
    """命令只是 sleep（可以夹 date、true、:，用 ; 或 && 连）时，一共睡几秒；否则 None。"""
    if not _NAP.match(cmd):
        return None
    naps = re.findall(r"sleep\s+(\d+(?:\.\d+)?)([smh]?)", cmd)
    total = sum(float(n) * _NAP_UNIT[u] for n, u in naps)
    return total if naps and total >= NAP_MIN_S else None


SHOW_RANGE_TASK = 64 * 1024  # 任务级环境上的会话：回显 32 KB，按区间读放宽到 64 KB（17 §6.5）
LATER_OPS = {"escalate_intent": "M1", "add_support": "完整版", "add_contradiction": "完整版"}
FINAL_OUTCOMES = ("found", "nothing", "failed", "unsolved")


class Own:
    """各记各的账（h4.carry 的 per_worker，焚决 24 第 5.8 节）：题里同时有几个会话在干活时（主循环与各件的子任务），
    这个会话只看自己这一方的命令与笔记。一个会话一份：一条命令是哪条租约跑的记在事件账里登记它的那一条的幂等键上
    （carry.ran_by），这里把它攒成一张表，事件账只往后读；这一方是哪些租约每次从账的状态现取（carry.sides）。"""

    def __init__(self, lease: str, pid: str, events: Callable[[str, int], Iterable[Mapping[str, Any]]]):
        self.lease, self.pid, self._events = lease, pid, events
        self._ran: dict[str, str] = {}
        self._seq = 0
        self._lock = threading.Lock()

    def mine(self, state: Mapping[str, Any]) -> carry.Mine:
        """此刻这一方的筛子。先取状态再调：事件读到的至少与那份状态一样新。"""
        with self._lock:
            evs = list(self._events(self.pid, self._seq))
            carry.ran_by(evs, self._ran)
            self._seq = max([self._seq, *(int(e["seq"]) for e in evs)])
            ran = dict(self._ran)
        leases = carry.sides(state, self.pid)
        return carry.Mine(leases.get(self.lease, carry.LEAD), ran, leases)


@dataclass
class Session:
    """一个会话的身份与边界。token 是图服务签给该租约的会话令牌，只在容器外。"""

    pid: str
    lease_id: str
    role: str  # bootstrap | reason | explore | solve
    token: str
    workspace: Path
    tools: tuple[Any, ...] = ("exec", "submit", "show")
    sandbox_id: str | None = None  # 执行容器；reason 不起执行容器（§3.4.2）
    calls: list[Any] = field(default_factory=list)  # 会话记录：每次工具调用的入参与结果
    final: dict[str, Any] | None = None
    submitted: bool = False
    delivered: str | None = None  # 开放道：最近一次交付的 outcome（answered | partial | blocked）
    reviewed: bool = False  # 开放道的复核会话：读数已交回（体质修炼 002）
    no_box: str = ""  # 执行容器起不来的原因（执行层编不了这道题的授权）；有沙箱时为空
    secrets: tuple[str, ...] = ()  # 原话里认出的凭据（creds.found）：扩权申请与交付写出去之前逐字遮盖
    kb_cite: str = "grounds"  # 会话形态（功法 H1）：资料段落能进交付的 refs（refs），还是只能拿来找方向（grounds）
    tool_order: tuple[str, ...] | None = None  # 工具面的顺序（功法 H3），取自这道题开题时的那一版功法（FJ6）
    task_env: bool = False  # 用的是这道题的任务级环境（做完模型）：exec 的形状不同，另有 jobs、env、ask_human
    asked_wait: bool = False  # 提交过要等的求助（ask_human 的 wait=true）：会话运行器不再续接
    closing: bool = False  # 软线到了、这一轮是收尾（会话运行器置上）：交付闸放行部分完成与受阻（19 YH1）
    # 子任务（体质修炼 011，17 §8.5）：主循环交给这个会话的那一项 {id, item, title, brief, usd_milli, wall_s?}。
    # 有它时会话不交付、不求助、不再分，做完用 writeback 写回那一项；exec 缺省在 /workspace/sub/<项> 里跑
    sub: dict[str, Any] | None = None
    written: str | None = None  # 子任务写回时的状态（done | stuck）：会话运行器据此结束、释放租约
    # 交付闸退回了几次，按缘由分（subtasks：子任务没写回；plan：计划里还有系统能再交的项，焚决 20 BJ3；
    # not_final：没到收尾线）。只计数，进会话记录与日志，
    # 给评测与运维数闸的效果用（19 YH1）；不进事件账，不改会话看到的任何东西
    gate_refusals: dict[str, int] = field(default_factory=dict)
    # 接续（焚决 24，h4.carry 开着时会话运行器置上）。carry_anchored 即火的同名参数（核不核留档编号）；
    # carry_lines 是三条线（没接运行流水即 None：笔记照记，不因笔记换窗）；carry_size 是最近一次模型请求的上下文
    # 大小（token）；carry_nudge 是到软线时随工具返回带的那句话（什么时候说过见下面的 carry_nudged_at）；
    # carry_asking 是到了硬线、正在请模型补一笔（会话运行器发的那一轮，或工具端拦下调用时带的那句）。
    # checkpoint 记下一笔之后置两样：note_at 是这一笔是第几次工具调用（硬线时看最近记没记过）；carry_switch 是
    # 这一笔要不要换窗、哪一种（topic | soft | hard），会话运行器在安全的中断点换，换完清掉。
    # @4 起到线之后在工具端拦（设计 24 第 5.4 节）：carry_p 是火的参数；carry_due 是这个窗口到了硬线（会话运行器据
    # 运行流水置上）；carry_asked 是拦下调用、请模型先记一笔已经说了几次；carry_held 是有一次调用正被拦着等换窗
    # （会话运行器看到就打断这一轮），carry_gate 在这一轮 CLI 结束时放开它；carry_unrun 是这个窗口里拦下没执行的调用
    # （新窗口的开局里列出来）；carry_calls0 是这个窗口开起时会话已经调过几次工具（头一个窗口是 None）；
    # carry_nudged_at 是软线那一句上一次是第几次调用时说的
    carry_anchored: bool = True
    carry_lines: dict[str, int] | None = None
    carry_size: int = 0
    carry_nudge: str = ""
    carry_nudged_at: int | None = None
    carry_asking: bool = False
    carry_switch: str | None = None
    note_at: int | None = None
    carry_p: dict[str, Any] | None = None
    carry_due: bool = False
    carry_asked: int = 0
    carry_held: bool = False
    carry_gate: threading.Event = field(default_factory=threading.Event)
    carry_unrun: list[dict[str, Any]] = field(default_factory=list)
    carry_calls0: int | None = None
    # 各记各的账（h4.carry 的 per_worker，焚决 24 第 5.8 节）：这个会话看账时用的筛子；None 即整道题一本账
    own: Own | None = None
    focus_p: dict[str, Any] | None = None  # 按题限时开着时认工作对象的参数（24 的 focus_strip；焚决 25）


class EnvPort(TaskEnvPort, Protocol):
    """任务级环境在适配层这一侧要用到的样子：执行层的契约（TaskEnvPort）加取通知（TaskEnvs.take_notices）。"""

    def take_notices(self, pid: str) -> list[dict[str, Any]]: ...


class KnowledgePort(Protocol):
    """会话查资料的端口（资料库第二期）。实现方是组装根里的书库一角（scripts/knowledge_hub.py），本组件不 import 书库。

    范围由任务的 prefs.knowledge 决定，端口自己读；会话只给题号与租约。查询词进来之前已遮盖凭据。"""

    def available(self, pid: str) -> bool:
        """这个任务现在有没有可查的资料（知识选项为“不用”或范围里没有可检索的资料：False，不挂工具）。"""
        ...

    def search(self, pid: str, lease: str, query: str, k: int) -> dict[str, Any]:
        """{hits: [{chunk, source_name, locator, snippet, score}], via}；同时记一条 kb_query。"""
        ...

    def read(self, pid: str, lease: str, chunk: str) -> dict[str, Any]:
        """{artifact, text, source_name, locator, revision}：段落登记为本题的 knowledge 类；
        不在范围里或不存在：{ok: False, code, detail}。"""
        ...


def _mask_deep(x: Any, secrets: tuple[str, ...]) -> tuple[Any, bool]:
    """把结构里每一段文字的凭据遮掉（交付的主张、自检、未验证项、需要人提供的）。"""
    if not secrets:
        return x, False
    if isinstance(x, str):
        return creds.mask(x, secrets)
    if isinstance(x, list):
        pairs = [_mask_deep(y, secrets) for y in x]
        return [p[0] for p in pairs], any(p[1] for p in pairs)
    if isinstance(x, dict):
        kv = {k: _mask_deep(v, secrets) for k, v in x.items()}
        return {k: v[0] for k, v in kv.items()}, any(v[1] for v in kv.values())
    return x, False


def _err(code: str, detail: str) -> dict[str, Any]:
    return {"ok": False, "code": code, "detail": detail}


def _pool_params(d: Mapping[str, Any]) -> pool.Params:
    """处境里的多题并行参数（session.parallel_of 折的那几样）折回 pool.Params；没有的取缺省。"""
    return pool.Params(**{k: d[k] for k in ("max", "lead_milli", "share_cap", "probe", "wrap_at") if k in d})


CARRY_PASS = ("checkpoint", "deliver", "writeback")  # 接续到线之后也照常执行的工具
POOL_NAME_MAX = 80  # 多题并行：一件的名字至多这么多字（计划项的标题）
# 多题并行时领头的 spawn 等子任务至多这么多秒（r11：等 301–600 秒的那几次撞上了模型那头工具调用的时限，
# 等到的写回没送回去）。多给的按这个数等，不拒
POOL_WAIT_MAX = 240
POOL_IGNORED = ("usd", "minutes")  # 多题并行时 spawn 不收的旧参数：钱由系统从钱池里分、时间跟着题走；给了不拒，说一句
POOL_WRAP_EVERY = 5  # 钱池子任务过了 wrap_at 还没写回：每隔这么多次调用再说一次
POOL_WRAP = "pool-wrap"  # 运行流水 tool 行的 nudge：钱池子任务被叫先写回（存亡账签名 nudge:pool-wrap）
WRITEBACK_NOTE_MAX = 200  # 写回的一句话至多这么多字（与内核 reducer.plan.NOTE_MAX 同一个数）
# 写回的状态：近义词认成两个正名（r5 的写回格式错多半在这里）
WRITEBACK_STATES = {
    **dict.fromkeys(("done", "solved", "finished", "complete", "completed", "ok"), "done"),
    **dict.fromkeys(("stuck", "dropped", "blocked", "failed", "fail", "give_up", "gave_up", "abandoned"), "stuck"),
}


def pool_brief_max() -> int:
    """钱池的子任务的交代至多多少字（与内核 reducer.spawn.BRIEF_MAX 同一个数，取自适配层的 autopilot）。"""
    return ap.BRIEF_MAX


CARRY_HOLD_S = 10.0  # 接续：拦下的调用至多拦这么久（会话运行器没来打断，例如正要收尾），之后照样回那句“没有执行”
RATE_MIN_S = 60  # 估花钱速度至少要看这么多秒的会话（autopilot 规则 5）
# 环境冷却的排期（autopilot 规则 8，设计 21 BJ7）：与离线模拟赛 eval/.../sim.py 的 ENV_STREAK/ENV_COOL_* 对齐，
# 两边一致模拟赛的读数才作得了数。一项的子任务接连这么多次因环境故障结束就冷却它，窗口越等越长、封顶 CAP。
ENV_STREAK = 2  # 连续这么多次环境故障才冷却
ENV_COOL_BASE_S = 600.0  # 第一次冷却的秒数
ENV_COOL_CAP_S = 1800.0  # 冷却窗口的上限（退避封顶）


def _handed_words(handed: list[dict[str, Any]]) -> str:
    """自动分派交出去之后，在工具返回里对主循环说的那一句。"""
    items = "、".join(f"第 {h['item']} 项" for h in handed)
    return (
        f"系统把计划里{items}交给了子任务（各自的时限与钱见 handed）。这些项你不要再做；用 spawn 带 wait_s 等它们"
        "写回，写回会在下一次工具返回里告诉你。你自己要做的项标 doing，系统就不分它。"
    )


def _cooldown_words(cooled: list[int]) -> str:
    """有项在环境冷却中时，在工具返回里对主循环说的那一句（autopilot 规则 8）。"""
    items = "、".join(f"第 {i} 项" for i in cooled)
    return (
        f"计划里{items}的子任务接连因环境故障（起不来、流断、被回收，不是没做出来）结束，系统暂缓再分它们、"
        "等环境恢复，其余项照常。你也先别手动再交这几项——不是题难，是环境在闹。"
    )


def _cooled_items(ended: list[tuple[int, int, str, str]], now: int) -> set[int]:
    """环境冷却的排期（autopilot 规则 8，设计 21 BJ7），纯函数，与账怎么取无关。ended 是各项已结束的子任务租约
    (结束时刻 ms, 计划项, outcome, cause)；内部按结束时刻排好再逐条走一个小状态机：接连因环境故障（cause 非空，
    内核 #291/#294 已校验落在白名单里）结束满 ENV_STREAK 次就冷却那一项，窗口 min(ENV_COOL_BASE_S·2^k,
    ENV_COOL_CAP_S) 毫秒越等越长；做出来（outcome=done）把连击、退避、冷却全清；真做不出（无 cause）清连击、
    留退避指数。返回此刻（now，ms）仍在冷却的项。与离线模拟赛 sim.py 的 run_auto_breaker 同一套算法。"""
    cool_until: dict[int, float] = {}
    streak: dict[int, int] = {}
    rounds: dict[int, int] = {}
    for ets, item, outcome, cause in sorted(ended):
        if outcome == "done":
            streak.pop(item, None)
            cool_until.pop(item, None)
            rounds.pop(item, None)
        elif cause:
            streak[item] = streak.get(item, 0) + 1
            if streak[item] >= ENV_STREAK:
                k = rounds.get(item, 0)
                cool_until[item] = ets + min(ENV_COOL_BASE_S * 2**k, ENV_COOL_CAP_S) * 1000
                rounds[item] = k + 1
        else:
            streak.pop(item, None)
    return {i for i, until in cool_until.items() if until > now}


class ToolHost:
    def __init__(
        self,
        s: Session,
        graph: GraphPort,
        reader: GraphReader,
        blobs: BlobPort,
        executor: ExecPort | None = None,
        access: Callable[[], Any] | None = None,
        knowledge: KnowledgePort | None = None,
        analysis: tunshi.Analysis | None = None,
        approved_open: bool = False,
        envs: EnvPort | None = None,
        situation: sit.Situation | None = None,
        wall_clock: Callable[[], int] | None = None,
        on_reserve: Callable[[int], None] | None = None,
        on_call: Callable[[str, dict[str, Any], int, dict[str, Any]], None] | None = None,
    ):
        """access：把本会话在跑的沙箱对齐到当前授权范围（会话运行器的 reconcile），request_access 批下来时调用。
        knowledge：查资料的端口；会话有 kb_search / kb_read 工具时才用。
        analysis：方案分析会话在宿主一侧的状态（tunshi.py）；别的会话没有。
        approved_open：批了就开开没开（AdapterConfig.approved_open）；request_access 回话时据此说这条规则开没开。
        envs：任务级环境（做完模型的求解会话才有）；有它时 exec、jobs、env 转到这道题的那一个环境。
        situation：做完模型的求解会话开起时的处境（situation.py）。有它时工具返回多带三样：钱或时间用掉的越过
        50%、75%、90% 那一次（crossed），同一件事连续失败到 FAIL_STREAK 次的提醒（hint），人在这期间给的指导
        （guidance，17 §9.4 补送达）；交付成功后另抓一份环境清单（environment）。wall_clock 与事件账同一把钟。
        on_reserve：这条租约的预留在账里变了（主循环分钱给子任务、子任务结束时没花完的回来，体质修炼 011）时，
        把新的预留告诉代理（会话运行器给 EndpointProxy.resize）。
        on_call：每次工具调用之后（工具名、返回、耗时毫秒、旁注），会话运行器拿去写运行流水（19 YH12）。旁注是
        返回里没有的元数据：做完模型的 exec 连过哪些目标（net）。"""
        self.s, self.graph, self.reader, self.blobs, self.executor = s, graph, reader, blobs, executor
        self.access, self.knowledge, self.analysis = access, knowledge, analysis
        self.approved_open = approved_open
        self.on_call = on_call
        self._meta: dict[str, Any] = {}
        self.envs = envs
        self._kb = {"search": 0, "read": 0}
        self._asked: dict[str, str] = {}  # 本会话提过的扩权申请 → 上次告诉模型的状态
        self._n = 0
        self._nonce = secrets.token_hex(4)  # 幂等键带宿主实例号：同一租约换了宿主也不会撞上旧结果
        self._rejects: dict[str, tuple[int, dict[str, Any]]] = {}
        self.busy = 0  # 在途的工具调用数：会话运行器的停滞计时在它不为 0 时不走（17 §4.4）
        self._busy_lock = threading.Lock()
        self.situation = situation
        self.wall_clock = wall_clock
        self._fails: dict[str, int] = {}  # 签名 → 连续失败次数（成功一次清零；与网页 story.ts 同一个规则）
        self._used: dict[str, float] = {}
        self._hints: set[str] = set()
        self._since_plan = 0  # 上一次更新计划以来的工具调用数（plan 工具的提醒，17 §9.2）
        self._wrap_said: int | None = None  # 钱池子任务（第二版）上一次被叫先写回是第几次调用
        self.on_reserve = on_reserve
        self._told: set[str] = set()  # 主循环已经被告知做完了的子任务（体质修炼 011）
        self._refused: set[int] = set()  # 自动分派交不出去（内核拒了）的项：这次会话里不再自动交，闸也不再等它
        # 按题限时（焚决 25）：每一趟（对象, 从哪一刻起）已经提醒过的那几刻（账上的毫秒）
        self._box_said: dict[tuple[str, int], list[int]] = {}
        self._note_blobs: dict[str, bytes] = {}
        self._napped_idle = False  # 什么都没在跑时它想 sleep 过（_nap）：没事可做了
        if situation is not None:
            self._used = self._usage()
            self._hints = {str(h["id"]) for h in self._open_hints()}  # 开起时已有的指导在任务包里，不再送一遍
            self._told = {str(x["id"]) for x in self._spawns() if x["state"] in ("done", "failed")}  # 简报里有

    # ---------- 入口 ----------

    def call(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        self._n += 1
        t0 = time.monotonic()
        self._meta = {}  # 这次调用的旁注（运行流水用，不进返回）
        stop = self._switching(name, args)
        if stop is not None:  # 接续：到线了、或定了要换窗——这次调用不执行，别的随返回带的东西也不取（留给新窗口）
            out, hold = stop
            self.s.calls.append({"n": self._n, "tool": name, "args": args, "result": out})
            if self.on_call is not None:
                self.on_call(name, out, 0, self._meta)
            if hold:  # 拦着不回：会话运行器看到就打断这一轮。此刻 CLI 在等工具，没有在途的模型请求
                self.s.carry_held = True
                self.s.carry_gate.wait(CARRY_HOLD_S)
                self.s.carry_held = False
            return out
        rehanded = self._rehand_cut() if self.pooled else []
        with self._busy_lock:
            self.busy += 1
        try:
            if name not in self.s.tools:
                out = _err("forbidden_op", f"本会话没有工具 {name}")
            else:
                try:
                    out = self._TOOLS[name](self, Obj(args if isinstance(args, dict) else {}, "args"))
                except BadBody as e:
                    out = _err("schema_error", str(e))
            if self.envs is not None:  # 后台任务跑完了、环境休眠过：随下一次任意工具的返回告诉智能体（17 §6.5）
                notes = self.envs.take_notices(self.s.pid)
                if notes:
                    out = {**out, "notices": notes}
            if self.situation is not None:
                out = self._situated(name, args, out)
            if rehanded:
                names = "、".join(f"「{x['name']}」" for x in rehanded)
                out = {
                    **out,
                    "rehanded": rehanded,
                    "rehand_note": f"{names}上一次的子任务把那一份钱用完被截断，没写回也没说卡住："
                    "系统已经同名再交了一次"
                    "深做（钱从钱池里按深做的那一份分），你不用再交它。",
                }
        finally:
            with self._busy_lock:
                self.busy -= 1
        self.s.calls.append({"n": self._n, "tool": name, "args": args, "result": out})
        if self.on_call is not None:
            self.on_call(name, out, int((time.monotonic() - t0) * 1000), self._meta)
        return out

    # ---------- 接续：到线之后在工具端拦（焚决 24 第 5.4 节，h4.carry@4） ----------

    def _mask(self, t: str) -> str:
        return creds.mask(t, self.s.secrets)[0] if self.s.secrets else t

    def _switching(self, name: str, args: Any) -> tuple[dict[str, Any], bool] | None:
        """这次调用要不要拦下不执行。返回（给模型的话，要不要拦着等会话运行器打断）；不拦是 None。

        两种时候拦：一笔笔记已经定了要换窗（checkpoint 的返回请它结束这一轮，它没停手）；这个窗口到了硬线。
        到了硬线而最近没记过笔记：头几次（ask_calls）不拦着等，只是不执行，把“先记一笔”那句话连同还没记的命令
        落在哪当作这次调用的返回，模型接着记就行，省掉中断再续接的那一圈；它不理会，再拦着等打断。
        checkpoint 从不拦；交付与写回也不拦（它们结束这个会话，用不着换窗）。以前是等一个“工具不在途、事件流
        静下来”的空当才打断：模型连着调工具就没有空当，到线之后还要多走几步；打断时模型的请求常常在途，照样
        计费、输出丢掉（r9）。拦在这里两样都没有。"""
        s = self.s
        p = s.carry_p
        if p is None or s.carry_lines is None or s.closing or name in CARRY_PASS or name not in s.tools:
            return None
        if s.carry_switch is None and not s.carry_due:
            return None
        s.carry_unrun.append({"tool": name, "input": args})
        if s.carry_switch is None:
            fresh = s.note_at is not None and self._n - 1 - s.note_at <= int(p["ask_fresh_calls"])
            if not fresh and "checkpoint" in s.tools and s.carry_asked < int(p["ask_calls"]):
                s.carry_asked += 1
                s.carry_asking = True
                self._meta["told"] = "ask"
                where = carry.unnoted(*self._book(self._mask, p))
                return _err(carry.SWITCHING, f"{carry.NOT_RUN}{p['ask']}{where}"), False
        self._meta["told"] = "held"
        return _err(carry.SWITCHING, str(p.get("held") or carry.HELD)), True

    def _book(
        self,
        mask: Callable[[str], str],
        p: Mapping[str, Any],
        read: Callable[[str], bytes] | None = None,
        state: Mapping[str, Any] | None = None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """这个会话看的账：（活动清单连同工作对象，进度账）。各记各的账开着时（Session.own）只有这一方的，
        否则是整道题的。工具端凡是看账的地方都从这里取，与换窗时的投影（会话运行器）同一个筛子。"""
        st = self.reader.state if state is None else state
        mine = self.s.own.mine(st) if self.s.own is not None else None
        rows = carry.ledger_rows(st, self.s.pid, mask, p, mine)
        return rows, carry.notes_of(st["artifacts"], self.s.pid, read or self._blob, mine)

    # ---------- 做完模型：随工具返回带的几样（17 §5.3、§4.3、§9.4） ----------

    def _situated(self, name: str, args: Any, out: dict[str, Any]) -> dict[str, Any]:
        extra: dict[str, Any] = {}
        self._sync_reserve()
        if "spawn" in self.s.tools:  # 主循环：子任务做完（写回了或没写回就结束了）在下一次工具返回里说一次
            done = self._finished_subtasks()
            if done:
                extra["subtasks_done"] = done
        lines = self._crossed()
        if lines:
            extra["crossed"] = lines
        # 接续开着：上下文到了软线，请模型记一笔好换窗（焚决 24 第 5.4 节）。先说一次；它没记，每隔 nudge_every 次
        # 调用再说一次（r9：只说一次的那句多半没被理会）。带上还没记的命令落在哪。工具面上没有 checkpoint 的会话
        # （钱池的子任务）不说：r11 里对它们说了几次，一笔也记不了（与硬线那里请补一笔的条件同一个）
        ln = self.s.carry_lines
        if ln and name != "checkpoint" and "checkpoint" in self.s.tools and self.s.carry_size >= ln["soft"]:
            every = int((self.s.carry_p or {}).get("nudge_every") or 0)
            at = self.s.carry_nudged_at
            if at is None or (every > 0 and self._n - at >= every):
                self.s.carry_nudged_at = self._n
                where = carry.unnoted(*self._book(self._mask, self.s.carry_p or {}))
                extra["context"] = f"{self.s.carry_nudge}{where}"
                self._meta["told"] = "soft"
        # 接续开着：刚跑完的这条命令换了工作对象，而上一个对象上连做了好几次、一笔没记——请它把上一件记一笔
        # （记成做完或放下的，过了地板线就地换一个干净窗口：串行的一题一窗）。软线那句这一次已经说了就不重复：
        # 它带着同一段命令落在哪。只在换的那一条命令上说，不拦。这次调用自己没留档的（转了后台、没跑成）不看：
        # 账的末尾还是上一条命令，看了就把同一次换手再说一遍
        cp = self.s.carry_p
        made = out.get("artifact")
        if cp and cp.get("moved") and made and "context" not in extra and "checkpoint" in self.s.tools:
            rows, noted = self._book(str, cp)
            last = next((r for r in reversed(rows) if r["kind"] == "exec"), None)
            m = carry.moved(rows, noted, cp) if name == "exec" and last is not None and last["id"] == made else None
            if m is not None:
                extra["context"] = carry.moved_words(m, cp)
                self._meta["told"] = "moved"
        wrap = self._pool_wrap(name)
        if wrap is not None:
            extra["wrap_up"] = wrap
            self._meta["nudge"] = POOL_WRAP
        box = self._focus_box(name)
        if box is not None:
            extra["time_box"] = fb.words(box, "checkpoint" in self.s.tools)
            self._meta["nudge"] = fb.NAME
            self._meta["box"] = {"run_s": box.run_s, "box_s": box.box_s, "quiet_s": box.quiet_s, "nth": box.nth}
        sig = sit.signature(name, args if isinstance(args, Mapping) else {})
        if sit.failed(name, out):
            n = self._fails[sig] = self._fails.get(sig, 0) + 1
            if n % sit.FAIL_STREAK == 0:  # 到 3 次提醒一次；还在同一件事上失败，每再 3 次再提醒
                extra["hint"] = sit.fail_note(sig, n, "plan" in self.s.tools)
        elif out.get("ok") is not False and out.get("exit_code") in (0, None) and "job" not in out:
            self._fails.pop(sig, None)  # 成功了才清零；转到后台、还没结束的不算成也不算败
        if "plan" in self.s.tools:  # 连续 20 次没更新计划提醒一句；更新了（带 items 且收下）清零
            updated = name == "plan" and isinstance(args, Mapping) and "items" in args and out.get("ok") is True
            self._since_plan = 0 if updated else self._since_plan + 1
            if self._since_plan and self._since_plan % sit.PLAN_NUDGE == 0:
                listed = bool(self.reader.state["problems"][self.s.pid].get("plan"))
                extra["plan_note"] = sit.plan_nudge(self._since_plan, listed)
        news = [h for h in self._open_hints() if h["id"] not in self._hints]
        if news:
            self._hints.update(h["id"] for h in news)
            extra["guidance"] = [
                {"id": h["id"], "text": h["text"], **({"answers": list(h["answers"])} if h.get("answers") else {})}
                for h in news
            ]
        cooled = self._cooldown() if self._auto_on() is not None else set()
        handed = self._autopilot(cooled)
        auto: dict[str, Any] = {}
        if handed:
            auto["handed"] = handed
            auto["detail"] = _handed_words(handed)
        if cooled:  # 有项在环境冷却中：动态字说明一句（规则 8），不进固定形态、提示词或工具 Schema
            cool_ids = sorted(cooled)
            auto["cooldown"] = cool_ids
            auto["cooldown_detail"] = _cooldown_words(cool_ids)
        if auto:
            extra["auto"] = auto
        return {**out, **extra} if extra else out

    def _focus_box(self, name: str) -> fb.Nudge | None:
        """按题限时（h2.sinan@6 的 broad_first.serial，焚决 25 第 3.2 节）：此刻这一趟该不该提醒。全从账里算：
        活动清单与每条命令的工作对象（24 的 ledger_rows）、留档出处的起止、进度账每一笔的新确认数。记笔记的那次
        调用不说（它正在记）。在 _crossed 之后调：离收尾的时间已经按这一次刷新过。"""
        x, fp = self.situation, self.s.focus_p
        if x is None or not x.focus_box or fp is None or name == "checkpoint" or self.s.closing:
            return None  # 收尾这一轮不劝换（该交付了）
        # 离收尾取墙钟与钱先到的那个：封顶 1 美元时钱先到线，只看墙钟这一遍的时限一直是上限（r10、r15 提醒 0 次）
        ttc, by_money = x.time_to_close_s(), x.money_to_close_s()
        box = fb.box_s(ttc if by_money is None else min(ttc, by_money), x.focus_box)
        if box is None:
            return None
        st = self.reader.state
        rows, notes = self._book(str, fp, self._note_blob, st)
        run = fb.current(fb.steps_of(rows, st["artifacts"], notes))
        if run is None:
            return None
        key = (run.focus, run.since)
        said = self._box_said.get(key, [])
        n = fb.due(run, box, said)
        if n is not None:
            self._box_said[key] = [*said, run.now]
        return n

    def _usage(self) -> dict[str, float]:
        """用掉的比例：钱按这次会话的预留（与哮天犬的收尾线同一个分母），时间按题的墙钟上限（等人的时候不算）。"""
        x = self.situation
        assert x is not None
        st = self.reader.state
        out: dict[str, float] = {}
        if x.reserve > 0:
            x.lease_spent = sit.lease_spent(st, self.s.lease_id)
            out["usd"] = x.lease_spent / x.reserve
        if x.wall_cap_s > 0 and self.wall_clock is not None:
            x.wall_used_s = wall_used_ms(st, self.s.pid, self.wall_clock()) / 1000
            out["wall"] = x.wall_used_s / x.wall_cap_s
            issued = st["leases"][self.s.lease_id].get("issued_ts")
            if x.sub_wall_s and isinstance(issued, int):  # 给了时限的子任务：取它自己的与任务的高的那个
                x.sub_used_s = max(0.0, (self.wall_clock() - issued) / 1000)
                out["wall"] = max(out["wall"], x.sub_used_s / x.sub_wall_s)
        return out

    def _crossed(self) -> list[str]:
        x = self.situation
        assert x is not None
        now = self._usage()
        lines: list[str] = []
        for axis, frac in now.items():
            marks = sit.crossed(self._used.get(axis, 0.0), frac)
            if marks:  # 一次越过几条只说最高的那条
                left = sit.money(x.reserve - x.lease_spent) if axis == "usd" else sit.duration(x.wall_left_s())
                line = sit.used_line(axis, marks[-1], left)
                counts = sit.plan_counts(self.reader.state["problems"][self.s.pid]) if "plan" in self.s.tools else {}
                if axis == "wall" and counts:  # 截止感知（19 YH7）：时间越线时顺带说计划还剩几项、每项能分到多少
                    line += "计划" + sit.plan_pace(counts["plan_open"], counts["plan_stuck"], x.time_to_close_s())
                lines.append(line)
        self._used = now
        return lines

    def _pool_wrap(self, name: str) -> str | None:
        """钱池子任务（第二版，wrap_at 大于 0）花到自己那一份的 wrap_at：叫它先写回。先说一次；还没写回，每隔
        POOL_WRAP_EVERY 次调用再说一次。收尾那一轮不说（哮天犬那句已经叫它写回）。r11 里一个子任务花到收尾线、
        收尾那一轮又被钱截断，做到哪一句没留下。用掉的比例取 _crossed 刚更新的那个（同一个分母：这一份）。"""
        x = self.situation
        if x is None or not x.sub_pooled or x.sub_wrap_at <= 0 or name == "writeback" or self.s.closing:
            return None
        used = self._used.get("usd", 0.0)
        if used < x.sub_wrap_at:
            return None
        if self._wrap_said is not None and self._n - self._wrap_said < POOL_WRAP_EVERY:
            return None
        self._wrap_said = self._n
        return (
            f"这一份钱已经用到 {min(99, int(used * 100))}%：现在就用 writeback 写回。做出来了写 done；没做完写 stuck，"
            "note 写做到哪、下一步该试什么，refs 带上留档编号。主循环看了写回会决定要不要再交给你深做；"
            "钱用完还没写回，这一件做到哪就丢了。"
        )

    def _round_start(self) -> int:
        """这一轮从哪条事件起算：最后一次追问的 seq；没有追问即开题（与内核 work.open_round 同一个算法）。"""
        p = self.reader.state["problems"][self.s.pid]
        return max([int(p["opened_seq"]), *(int(u["seq"]) for u in p.get("follow_ups") or [])])

    def _not_final_yet(self, outcome: Any) -> dict[str, Any] | None:
        """交付闸（19 YH1；17 §8.3“交付只用于最终答案”）：做完模型的求解会话，钱和时间都还没到收尾线时，
        部分完成（partial）与受阻（blocked）不收，退回一句还剩多少、该怎么做；账里不记交付。

        放行的情形：这一轮是收尾（软线到了，会话运行器置上 closing）；这次会话的预留或这一轮的墙钟已经用到
        收尾线（与哮天犬、处境里说的同一个比例、同一个分母）；人叫停了、之后没有新的追问；受阻而这一轮里人已经
        答复过求助（人说给不了，17 §4.5）。做完了（answered）不拦。只对有处境的会话（做完模型的求解会话）生效；
        班次道、严格道、分析会话逐字不变。"""
        x = self.situation
        if x is None or self.analysis is not None or self.s.closing or outcome not in ("partial", "blocked"):
            return None
        if self._pool_over():  # 多题并行：交出去的都回来了、钱池分不出一份了，这就是收尾（焚决 26 QY6）
            return None
        if self._nothing_left():  # 没有可做的事了：照实交付是正当的停，不睡着等收尾（根因报告毛病 1）
            return None
        p = self.reader.state["problems"][self.s.pid]
        start = self._round_start()
        h = p.get("halted")
        if h is not None and int(h["seq"]) > start:
            return None
        if outcome == "blocked" and any(int(q["seq"]) > start and "answered" in q for q in p.get("asks") or []):
            return None
        used = self._usage()
        if any(v >= x.soft_line for v in used.values()):
            return None
        left = []
        if "usd" in used:
            left.append(f"这次会话的预留还剩 {sit.money(x.reserve - x.lease_spent)}")
        if "wall" in used:
            left.append(f"任务时限还剩 {sit.duration(x.wall_left_s())}")
        word = "部分完成" if outcome == "partial" else "受阻"
        return _err(
            "not_final",
            f"还没交出去：{'，'.join(left) or '钱和时间都还没到收尾线'}。{word}只在钱或时间用到 "
            f"{round(x.soft_line * 100)}%、系统叫你收尾之后才收（在那之前它不是最终答案）。没做完的接着做；"
            "计划里卡住的先换一种做法，或者先做别的项；缺的东西只有人能给，用 ask_human（它不结束任务，问了接着做"
            "能做的部分），人答复说给不了之后，受阻可以当场交。全部做完了就交 answered。计划里每一项都做完或标了"
            "卡住、也没有在跑的后台任务和子任务时，部分完成与受阻当场收。",
        )

    def _nothing_left(self) -> bool:
        """没有可做的事了：执行环境里没有在跑的后台任务，也没有在做或等着派的子任务，并且下面两样有一样——这道题的
        计划有项、每一项都是 done 或 stuck；或者它在什么都没在跑的时候还想 sleep（_nap 回过 idle_sleep：没有计划工具
        的会话只有这一个信号）。此刻还不让交部分完成，模型只能睡着等收尾线（r8 最后 17 分钟就是这样过的）。"""
        rows = self.reader.state["problems"][self.s.pid].get("plan") or []
        settled = bool(rows) and all(x["state"] in ("done", "stuck") for x in rows)
        if not (settled or self._napped_idle):
            return False
        if any(x["state"] in ("pending", "running") for x in self._spawns()):
            return False
        return self.envs is None or not any(j.get("state") == "running" for j in self.envs.jobs(self.s.pid))

    def _open_hints(self) -> list[Mapping[str, Any]]:
        hints: Mapping[str, Mapping[str, Any]] = self.reader.state["hints"]
        return sorted(
            (h for h in hints.values() if h["problem_id"] == self.s.pid and not h.get("closed")),
            key=lambda h: int(h["seq"]),
        )

    # ---------- exec ----------

    def _exec(self, a: Obj) -> dict[str, Any]:
        if self.envs is not None:
            return self._exec_task(a)
        if self.executor is None or self.s.sandbox_id is None:
            return _err("forbidden_op", "本会话没有执行容器")
        cmd = a.string("cmd")
        if not cmd:
            raise BadBody("cmd 须为非空字符串")
        news = self._access_news()  # 先对齐：刚批下来的地址这条命令就能用
        r = self.executor.exec(
            self.s.sandbox_id,
            cmd,
            self.s.pid,
            carry.exec_key(self.s.lease_id, self._nonce, self._n),
            timeout_s=a.integer("timeout_s", 60),
            cwd=a.text("cwd", "/workspace"),
        )
        out: dict[str, Any] = {
            "artifact": r.artifact,
            "exit_code": r.exit_code,
            "output": r.output,
            "truncated": r.truncated,
        }
        if news:
            out["access"] = news
        return out

    def _exec_task(self, a: Obj) -> dict[str, Any]:
        """任务级环境里跑一条命令（17 §6.5）。到时不杀，转后台并给任务号；环境类的失败执行层已经说成人话，
        原因码一并给出。转后台时没有留档编号：运行中读到的输出不是证据。"""
        assert self.envs is not None
        extra = a.keys() - {"cmd", "wait_s", "background", "cwd"}
        if extra:
            raise BadBody(f"exec 只收 cmd、wait_s、background、cwd，多了 {sorted(extra)}")
        cmd = a.string("cmd")
        if not cmd:
            raise BadBody("cmd 须为非空字符串")
        wait = a.integer("wait_s", WAIT_S)
        if not 1 <= wait <= WAIT_MAX_S:
            raise BadBody(f"wait_s 取 1 到 {WAIT_MAX_S} 秒；要跑更久的用 background，或者到时转后台后用 jobs 等")
        background = a.get("background", False)
        if type(background) is not bool:
            raise BadBody("background 取 true 或 false")
        nap = None if background else nap_seconds(cmd)
        if nap is not None:
            return self._nap(nap)
        news = self._access_news()  # 先对齐：刚批下来的地址这条命令就能用
        r = self.envs.exec(
            self.s.pid,
            cmd,
            carry.exec_key(self.s.lease_id, self._nonce, self._n),
            wait_s=wait,
            background=background,
            cwd=a.text("cwd", self._cwd()),
        )
        out: dict[str, Any] = {
            "artifact": r.artifact,
            "exit_code": r.exit_code,
            "output": r.output,
            "truncated": r.truncated,
        }
        touched = (r.provenance or {}).get("touched") or []
        self._meta["net"] = sorted({str(x)[4:] for x in touched if str(x).startswith("net:")})
        if r.ended_by != "exit":
            out["ended_by"] = r.ended_by
        if r.reason:
            out["reason"] = r.reason
        if r.job:
            out["job"] = r.job
        if r.notices:
            out["notices"] = r.notices
        if news:
            out["access"] = news
        return out

    def _nap(self, secs: float) -> dict[str, Any]:
        """只是 sleep 的命令（nap_seconds）：不交给执行环境。领头的有子任务在做 → 等子任务（与 spawn 的等同一个办法）；
        有后台任务在跑 → 等到其中一个不在跑了，至多睡够；都没有 → 不睡，回 NAP_IDLE。等的时候工具在途，不算停滞。"""
        assert self.envs is not None
        wait = int(min(max(secs, 1), WAIT_MAX_S))
        self._meta["nap"] = round(secs)
        if self.pooled and any(x["state"] in ("pending", "running") for x in self._spawns()):
            self._meta["nap_on"] = "subtasks"
            out = self._wait_subtasks(min(wait, POOL_WAIT_MAX))
            return {**out, "nap": "这条命令只是 sleep，没有执行；改成了等子任务（spawn 的 wait_s 也是这样等）"}
        running = {str(j["job"]) for j in self.envs.jobs(self.s.pid) if j.get("state") == "running"}
        if not running:
            self._meta["nap_on"] = "nothing"
            self._napped_idle = True  # 它自己说了没事可做（什么都没在跑还要睡）：交付闸据此放行部分完成与受阻
            return _err("idle_sleep", NAP_IDLE)
        self._meta["nap_on"] = "jobs"
        clock = time.monotonic
        t0 = clock()
        until = t0 + wait
        rows = self.envs.jobs(self.s.pid)
        while clock() < until:
            if any(str(j["job"]) in running and j.get("state") != "running" for j in rows):
                break
            time.sleep(min(NAP_POLL_S, max(0.0, until - clock())))
            rows = self.envs.jobs(self.s.pid)
        ended = [str(j["job"]) for j in rows if str(j["job"]) in running and j.get("state") != "running"]
        slept = round(clock() - t0)
        detail = (
            f"这条命令只是 sleep，没有执行；改成了等后台任务：{'、'.join(ended)} 已经不在跑了（等了 {slept} 秒），"
            "用 jobs 看结果。"
            if ended
            else f"这条命令只是 sleep，没有执行；改成了等后台任务：等了 {slept} 秒，还都在跑。"
            "以后等后台任务直接用 jobs 的 wait，跑完就回，不用睡满。"
        )
        return {"ok": True, "jobs": rows, "detail": detail}

    # ---------- jobs、env（任务级环境） ----------

    def _jobs(self, a: Obj) -> dict[str, Any]:
        """后台任务：list 列出全部；tail 看一个的尾部；wait 等它至多 wait_s 秒；stop 停掉它（整棵进程树）。
        结束了的有留档编号，能当证据；还在跑的读到的只是尾部，final 为假。"""
        assert self.envs is not None
        extra = a.keys() - {"action", "job", "wait_s"}
        if extra:
            raise BadBody(f"jobs 只收 action、job、wait_s，多了 {sorted(extra)}")
        action = a.string("action", "list")
        if action not in ("list", "tail", "wait", "stop"):
            raise BadBody("action 只取 list|tail|wait|stop")
        if action == "list":
            if "job" in a or "wait_s" in a:
                raise BadBody("list 不收 job 与 wait_s")
            return {"jobs": self.envs.jobs(self.s.pid)}
        job = a.string("job")
        if not job:
            raise BadBody(f"{action} 要写 job（任务号，形如 j_3）")
        if action != "wait" and "wait_s" in a:
            raise BadBody("只有 wait 收 wait_s")
        wait = a.integer("wait_s", WAIT_S)
        if not 1 <= wait <= WAIT_MAX_S:
            raise BadBody(f"wait_s 取 1 到 {WAIT_MAX_S} 秒")
        try:
            if action == "tail":
                return self.envs.job_tail(self.s.pid, job)
            if action == "wait":
                return self.envs.job_wait(self.s.pid, job, wait)
            return self.envs.job_stop(self.s.pid, job)
        except NoSuchJob as e:
            return _err("unknown_ref", str(e))

    def _env(self, a: Obj) -> dict[str, Any]:
        """执行环境：status 看现状（镜像、活了多久、休眠与重建的次数、装过什么、后台任务、出站档位与目标、
        资源上限）；rebuild 从镜像重建（工作区原样挂回，pip 装的在工作区的虚拟环境里还在，系统包要重装）。"""
        assert self.envs is not None
        extra = a.keys() - {"action"}
        if extra:
            raise BadBody(f"env 只收 action，多了 {sorted(extra)}")
        action = a.string("action", "status")
        if action not in ("status", "rebuild"):
            raise BadBody("action 只取 status|rebuild")
        if action == "rebuild":
            out = self.envs.rebuild(self.s.pid)
            return {k: v for k, v in out.items() if k != "sid"}
        st = self.envs.status(self.s.pid)
        return {k: v for k, v in st.items() if k != "sid"}  # 环境标识是执行层自己的，对智能体没用

    # ---------- ask_human（做完模型的求助，17 §4.5） ----------

    def _ask_human(self, a: Obj) -> dict[str, Any]:
        """求助：不是交付，任务不结束。字段原样交内核查（question 必填；tried、needs 是字符串清单；wait 缺省
        false）。凭据先遮掉：求助进事件账、给人看。"""
        extra = a.keys() - {"question", "tried", "needs", "wait"}
        if extra:
            raise BadBody(f"ask_human 只收 question、tried、needs、wait，多了 {sorted(extra)}")
        body: dict[str, Any] = {k: a.get(k) for k in ("question", "tried", "needs", "wait") if k in a}
        body, masked = _mask_deep(body, self.s.secrets)
        out = self.graph.submit(
            self.s.token,
            self.s.pid,
            f"ask:{self.s.lease_id}:{self._nonce}:{self._n}",
            [{"op": "ask", "body": body}],
        )
        r = out["results"][0]
        if not r.get("ok"):
            return _err(r.get("code", "schema_error"), r.get("detail", ""))
        wait = body.get("wait") is True
        self.s.asked_wait = self.s.asked_wait or wait
        res: dict[str, Any] = {
            "ok": True,
            "id": r["id"],
            "detail": (
                "已经告诉人了。你说没有别的可做了：这次会话可以结束，人答复之后系统会带着答复让你接着做。"
                if wait
                else "已经告诉人了。人答复之前接着做别的；答复会在指导里出现。"
            ),
        }
        if masked:
            res["masked"] = "求助里有原话里的凭据，已遮盖后再给人看；以后不要把凭据写进求助"
        return res

    # ---------- plan（做完模型的计划，17 §9.2；体质修炼 010） ----------

    def _plan(self, a: Obj) -> dict[str, Any]:
        """计划：不带 items 就是看当前的计划；带 items 就交内核（不带 id 的是新项，带 id 的改那一项），收下后回当前
        的整份计划，新项的编号在里面。字段原样交内核查。凭据先遮掉：计划进事件账、人从进度板上看。"""
        extra = a.keys() - {"items"}
        if extra:
            raise BadBody(f"plan 只收 items，多了 {sorted(extra)}")
        if "items" not in a:
            return {"ok": True, "plan": self._plan_rows()}
        body, masked = _mask_deep({"items": a.get("items")}, self.s.secrets)
        out = self.graph.submit(
            self.s.token,
            self.s.pid,
            f"plan:{self.s.lease_id}:{self._nonce}:{self._n}",
            [{"op": "plan", "body": body}],
        )
        r = out["results"][0]
        if not r.get("ok"):
            return _err(r.get("code", "schema_error"), r.get("detail", ""))
        res: dict[str, Any] = {"ok": True, "plan": self._plan_rows()}
        if masked:
            res["masked"] = "计划里有原话里的凭据，已遮盖后再记；以后不要把凭据写进计划"
        return res

    def _plan_rows(self) -> list[dict[str, Any]]:
        rows = self.reader.state["problems"][self.s.pid].get("plan") or []
        return [
            {
                "id": x["id"],
                "state": x["state"],
                "title": x["title"],
                **({"note": x["note"]} if x["note"] else {}),
                **({"refs": list(x["refs"])} if x["refs"] else {}),
            }
            for x in rows
        ]

    # ---------- checkpoint 与进度账（接续，焚决 24；h4.carry 开着才有） ----------

    def _blob(self, h: str) -> bytes:
        return bytes(self.blobs.get(h))

    def _note_blob(self, h: str) -> bytes:
        """进度账的一笔（按内容寻址，读过的不再读）：按题限时每次调用都要看全部笔记。"""
        if h not in self._note_blobs:
            self._note_blobs[h] = self._blob(h)
        return self._note_blobs[h]

    def _checkpoint(self, a: Obj) -> dict[str, Any]:
        """进度账的一笔（焚决 24 第 5.1 节）：哪个事项、做到哪、新确认的事实、排除的路、约束、下一步。随时可记。
        已确认的事实每条要带留档编号，这里当场核（存在、属于本题、类别可采信），核不过的不丢、记成未核实，并在
        这次返回里就告诉模型是哪条、为什么。核过的这一笔以会话令牌登记为 authored 类留档，parents 指上一笔，
        成链：之后它是账的一部分，换窗、会话重起都从账里拼现状。凭据先遮掉。
        返回里回显现有的事项名（免得同一件事前后两个名字）。这一笔要不要换窗由三条线定（carry.on_note；刚换过窗、
        还没调够 min_gap_calls 次工具的不换），到了硬线之后收下即换；要换时请模型结束这一轮，它不停手，下一次
        别的工具调用在工具端拦下（_switching）。要换之前可以接着记：手上不止一件事的，一件一笔。"""
        try:
            got = carry.parse(a.raw)
        except carry.Bad as e:
            raise BadBody(str(e)) from None
        got, masked = _mask_deep(got, self.s.secrets)
        arts = self.reader.state["artifacts"]
        note = carry.check(got, lambda r: carry.ref_why(arts, self.s.pid, r), self.s.carry_anchored)
        cp = self.s.carry_p or {}
        rows, before = self._book(str, cp)  # 这一方的账：这一笔接在这一方的上一笔后面
        span = carry.spanned(rows, before, cp)
        data = carry.note_bytes(note, self.s.lease_id)
        body: dict[str, Any] = {
            "hash": self.blobs.put(data),
            "size": len(data),
            "media_type": carry.NOTE_MEDIA,
            "class": "authored",
        }
        if before:
            body["parents"] = [before[-1]["id"]]
        out = self.graph.submit(
            self.s.token,
            self.s.pid,
            f"note:{self.s.lease_id}:{self._nonce}:{self._n}",
            [{"op": "register_artifact", "body": body}],
        )
        if not out["ok"]:
            r = out["results"][0]
            return _err(r.get("code", "schema_error"), r.get("detail", ""))
        aid = str(out["results"][0]["id"])
        folded = carry.fold([*before, {**note, "id": aid}])
        self.s.note_at = self._n
        ln = self.s.carry_lines
        switch: str | None = None
        if ln and (self.s.carry_asking or self.s.carry_due):
            switch = "hard"
        elif ln:
            since = None if self.s.carry_calls0 is None else self._n - 1 - self.s.carry_calls0
            gap = int((self.s.carry_p or {}).get("min_gap_calls") or 0)
            # 各记各的账里的子任务不因为记成做完或放下而换窗：切题换窗是给串行的主循环做到一题一窗用的，子任务
            # 本来就是一件一个会话，记完“做完”紧跟着就是写回，换一次窗白读一遍开局（焚决 24 第 5.8 节）。软线照旧
            state = None if self.s.own is not None and self.s.sub is not None else note.get("state")
            switch = carry.on_note(self.s.carry_size, state, ln, since, gap)
        # 上一笔已经要换窗、还没换成（模型没停手，接着又记了一笔）：这一笔不把它取消掉
        switch = self.s.carry_switch = switch or self.s.carry_switch
        res: dict[str, Any] = {
            "ok": True,
            "noted": aid,
            "items": carry.names(folded),
            "detail": "记下了。不要再调用别的工具，直接结束这一轮：系统换一个新窗口，带着进度账与工作区接着做。"
            "（手上还有别的事没记，先接着用 checkpoint 一件记一笔。）"
            if switch
            else "记下了，接着做。",
        }
        if span:  # 这一笔收束的那一段跨了不止一件事：照实说落在哪，请它分开记
            res["span"] = span
        if note.get("unverified"):
            res["unverified"] = [{"fact": x["fact"], "why": x["why"]} for x in note["unverified"]]
        if masked:
            res["masked"] = "这一笔里有原话里的凭据，已遮盖后再记；以后不要把凭据写进笔记"
        return res

    def _ledger(self, lst: str, a: Obj) -> dict[str, Any]:
        """show 的两种列法（焚决 24 第 5.5 节，h4.carry 开着才有）：从账里取笔记链与活动清单，交给纯函数
        carry.listed。读回的东西照常进窗口。"""
        rng = a.array("range", None)
        if rng and (len(rng) != 2 or not all(isinstance(x, int) and not isinstance(x, bool) for x in rng)):
            raise BadBody("range 须为两个整数 [起, 止]（序号）")
        rows, notes = self._book(self._mask, self.s.carry_p or {})
        return carry.listed(
            lst,
            notes,
            rows,
            item=a.opt_string("item"),
            rng=(int(rng[0]), int(rng[1])) if rng else None,
        )

    # ---------- spawn 与 writeback（做完模型的子任务，17 §8.5；体质修炼 011） ----------

    def _cwd(self) -> str:
        """exec 缺省在哪里跑：子任务在它自己的目录，别的会话在 /workspace。"""
        return f"/workspace/sub/{self.s.sub['item']}" if self.s.sub is not None else "/workspace"

    def _spawns(self) -> list[dict[str, Any]]:
        return spawns(self.reader.state, self.s.pid)

    def _subtask_rows(self) -> list[dict[str, Any]]:
        """给主循环看的子任务清单：编号、哪一项、状态、分到的钱与已花的；写回过的带那一项此刻的状态与那一句话。"""
        plan = {int(x["id"]): x for x in self.reader.state["problems"][self.s.pid].get("plan") or []}
        out = []
        for x in self._spawns():
            row: dict[str, Any] = {
                "subtask": x["id"],
                "item": x["item"],
                "state": x["state"],
                "usd": sit.money(x["usd_milli"]) if "usd_milli" in x else "钱池",
            }
            if pool.pooled(x):  # 多题并行（焚决 26 QY6）：件名就是计划里那一项的标题
                row["name"] = str((plan.get(int(x["item"])) or {}).get("title") or "")
            if "spent_usd_milli" in x:
                row["spent"] = sit.money(int(x["spent_usd_milli"]))
            it = plan.get(int(x["item"]))
            if it is not None and x["state"] in ("done", "failed"):
                row["plan_state"] = it["state"]
                if it["note"]:
                    row["note"] = it["note"]
                if it["refs"]:
                    row["refs"] = list(it["refs"])
            out.append(row)
        return out

    def _finished_subtasks(self) -> list[dict[str, Any]]:
        """主循环还没被告知的、已经结束的子任务（写回了 done，或没写回就结束了 failed）。"""
        rows = [r for r in self._subtask_rows() if r["state"] in ("done", "failed") and r["subtask"] not in self._told]
        self._told.update(r["subtask"] for r in rows)
        for r in rows:
            what = f"「{r['name']}」" if r.get("name") else f"第 {r['item']} 项"
            r["detail"] = (
                f"{what}的子任务写回了"
                if r["state"] == "done"
                else f"{what}的子任务没写回就结束了（出错、到时或被停）：看计划里那一项，决定要不要再交一次"
            )
        return rows

    def _sync_reserve(self) -> None:
        """这条租约的预留在账里变了（分出给子任务、子任务没花完的回来）：处境与代理跟着换。"""
        x = self.situation
        if x is None:
            return
        lease = self.reader.state["leases"].get(self.s.lease_id)
        if lease is None:
            return
        now = int(lease["reserve"].get("usd_milli", x.reserve))
        if now != x.reserve:
            x.reserve = now
            if self.on_reserve is not None:
                self.on_reserve(now)

    def _subtasks_busy(self) -> dict[str, Any] | None:
        """交付闸的一条（体质修炼 011）：主循环有子任务还没写回（等着派或在做）、又没到收尾，交付先不收。
        到收尾（软线到了、人叫停了）就收：在做的子任务随之被叫收尾写回、宽限期后终止。"""
        if "spawn" not in self.s.tools:
            return None
        if self._pool_now() is not None:
            return self._pool_busy()
        if self.s.closing:
            return None
        busy = [x for x in self._spawns() if x["state"] in ("pending", "running")]
        if not busy:
            return None
        p = self.reader.state["problems"][self.s.pid]
        start = self._round_start()
        h = p.get("halted")
        if h is not None and int(h["seq"]) > start:
            return None
        names = "、".join(f"{x['id']}（第 {x['item']} 项）" for x in busy)
        return _err(
            "not_final",
            f"还没交出去：子任务 {names}还没写回。用 spawn 带 wait_s 等它们写回（做完会在工具返回里告诉你），"
            "把它们的结果并进答案再交；钱或时间到收尾线时可以直接交，在做的子任务会被叫停。",
        )

    # ---------- 多题并行（焚决 26 QY6；h2.sinan@7 的 parallel，钱池的子任务见体质修炼 015） ----------

    def _pool_now(self) -> tuple[int, int, int] | None:
        """多题并行开着、这次会话是领头的（主循环）时：(这一轮在做的子任务数, 等着派的数, 此刻钱池再分一份有多少)；
        一份为 0 即钱池分不出钱了。没开、不是领头的：None。"""
        x = self.situation
        if x is None or x.parallel is None or self.s.sub is not None:
            return None
        par = _pool_params(x.parallel)
        st = self.reader.state
        start = self._round_start()
        rows = [r for r in self._spawns() if int(r["seq"]) > start]
        running = sum(1 for r in rows if r["state"] == "running")
        waiting = sum(1 for r in rows if r["state"] == "pending")
        p = st["problems"][self.s.pid]
        active = [l for l in st["leases"].values() if l["problem_id"] == self.s.pid and l["active"]]
        fund = pool.pool_of(self.reader.budget(self.s.pid), p, active, par, bool(x.parallel.get("keep_verify")))
        if not par.probe:  # 第一版：照旧按等着的个数平分（r11 跑的那一版）
            return running, waiting, pool.share(fund, max(1, waiting), par)
        return running, waiting, pool.next_share(fund, [r for r in self._spawns() if pool.pooled(r)], par)

    def _pool_busy(self) -> dict[str, Any] | None:
        """多题并行时交付闸的那一条：子任务在做（或等着派、钱池又分得出钱）就先不收，不管是哪一种交付。
        例外：人叫停了；墙钟用到 pool.CLOSE_WALL（再等就到点了，交出已有的，在做的随交付被叫收尾）。"""
        now = self._pool_now()
        assert now is not None
        running, waiting, share = now
        if not running and not (waiting and share):
            return None
        p = self.reader.state["problems"][self.s.pid]
        h = p.get("halted")
        if h is not None and int(h["seq"]) > self._round_start():
            return None
        if self._usage().get("wall", 0.0) >= pool.CLOSE_WALL:
            return None
        return _err(
            "not_final",
            f"还没交出去：{running} 个子任务在做"
            + (f"、{waiting} 个等着派" if waiting else "")
            + "。用 spawn 带 wait_s 等它们写回（做完会在工具返回里告诉你），把结论并进答案再交。",
        )

    def _pool_over(self) -> bool:
        """多题并行这一轮交出去过、都回来了、钱池也分不出一份了：部分完成就是最终答案（交付闸放行）。"""
        now = self._pool_now()
        if now is None:
            return False
        start = self._round_start()
        handed = any(int(r["seq"]) > start for r in self._spawns())
        return handed and now[0] == 0 and now[2] == 0

    @property
    def pooled(self) -> bool:
        """多题并行时领头的会话：功法里 parallel 开着的主循环（子任务不算）。它的 spawn 是交件的那一种。"""
        x = self.situation
        return x is not None and x.parallel is not None and self.s.sub is None and "spawn" in self.s.tools

    def _rehand_cut(self) -> list[dict[str, Any]]:
        """多题并行时领头的每次调用工具之前：头一轮的子任务把那一份钱用完被截断（花到 REHAND_CUT_PCT 还没写回就结束），
        那一件计划里也没标 done 或 stuck，系统替领头的同名再交一次（深做，钱从钱池里分）。只在头一轮之后再交这一次，
        之后再不再交由领头的定。

        r13：pedantic 的头一轮子任务领 114、花 117 被截断，截断前还在出新的确认；r10 解它花了约 146。领头的之后
        把钱给了写回 stuck 的 idea，pedantic 再没派，这一场就少了这 60 分。写回 stuck 是模型自己判断没路了；被截断
        是钱先到了，它还没放弃。幂等键 pool:rehand:<上一个子任务>，与领头的交件同记在 event:spawn:pool 下。"""
        if self.s.closing:
            return []
        st = self.reader.state
        p = st["problems"][self.s.pid]
        start = self._round_start()
        h = p.get("halted")
        if h is not None and int(h["seq"]) > start:
            return []
        plan = {int(x["id"]): x for x in p.get("plan") or []}
        sps = self._spawns()
        out: list[dict[str, Any]] = []
        for item in sorted({int(x["item"]) for x in sps}):
            mine = [x for x in sps if int(x["item"]) == item]
            if len(mine) != 1:
                continue  # 已经再交过（领头的或系统）：之后由领头的定
            sp, row = mine[0], plan.get(item)
            if sp["state"] != "failed" or not pool.pooled(sp) or int(sp["seq"]) <= start:
                continue
            if row is None or row["state"] in ("done", "stuck"):
                continue
            lease = st["leases"].get(str(sp.get("sub_lease")))
            reserve = int(lease["reserve"].get("usd_milli") or 0) if lease is not None else 0
            if reserve <= 0 or int(sp.get("spent_usd_milli") or 0) * 100 < reserve * REHAND_CUT_PCT:
                continue  # 不是钱用完：出错、到时、被停的，照旧由领头的看
            body, _ = _mask_deep(
                {"item": item, "brief": (REHAND_NOTE + str(sp["brief"]))[: pool_brief_max()]}, self.s.secrets
            )
            r = self.graph.submit(self.s.token, self.s.pid, f"pool:rehand:{sp['id']}", [{"op": "spawn", "body": body}])[
                "results"
            ][0]
            if r.get("ok"):
                out.append({"name": str(row["title"]), "subtask": r["id"], "after": str(sp["id"])})
                self._meta["rehand"] = len(out)
            else:
                LOG.info("被截断的第 %d 项没能再交：%s %s", item, r.get("code"), r.get("detail", ""))
        return out

    def _pool_wait(self, wait_s: int) -> dict[str, Any]:
        """多题并行时领头的等子任务：多给的按 POOL_WAIT_MAX 等，不拒，说一句。"""
        if wait_s <= POOL_WAIT_MAX:
            return self._wait_subtasks(wait_s)
        return {
            **self._wait_subtasks(POOL_WAIT_MAX),
            "wait_note": f"wait_s 至多 {POOL_WAIT_MAX} 秒，这次按 {POOL_WAIT_MAX} 秒等了",
        }

    def _spawn_pool(self, a: Obj) -> dict[str, Any]:
        """多题并行时的 spawn：objects 一次交几件，每件 {name, brief}。件名第一次出现时记成计划里的一项（标题即件名），
        再交同名的就是再交那一项（深做）。钱不在这里分：司南领租约时从题的钱池里定（体质修炼 015）。

        第二版放宽（r11 里领头的五次交件有五次格式错：照旧说明给 item、usd、minutes）：usd、minutes 不论在哪一层都
        不收也不拒，说一句；不给 objects 而照旧式给一件（name 或计划里的 item，加 brief）的，认成那一件。"""
        keys = set(a.keys()) - set(POOL_IGNORED)
        ignored = bool(set(a.keys()) & set(POOL_IGNORED))
        objs = a.get("objects")
        if objs is None and "brief" in keys and keys <= {"name", "item", "brief", "wait_s"}:
            objs = [{"name": self._pool_name_of(a.get("name"), a.get("item")), "brief": a.get("brief")}]
            keys = (keys - {"name", "item", "brief"}) | {"objects"}
        extra = keys - {"objects", "wait_s"}
        if extra or not isinstance(objs, list) or not objs:
            raise BadBody(
                "spawn 交件要 objects：[{name, brief}]，一次可以交几件，可选 wait_s 交完接着等；"
                "等子任务只给 wait_s；看清单什么都不给"
            )
        got: list[tuple[str, str]] = []
        for o in objs:
            if not isinstance(o, dict) or set(o) - {"name", "brief", *POOL_IGNORED}:
                raise BadBody("objects 的每一件是 {name, brief}")
            ignored = ignored or bool(set(o) & set(POOL_IGNORED))
            name, brief = str(o.get("name") or "").strip(), str(o.get("brief") or "").strip()
            if not name or len(name) > POOL_NAME_MAX or "\n" in name:
                raise BadBody(f"name 是一行、至多 {POOL_NAME_MAX} 字，能认出是哪一件")
            if not brief:
                raise BadBody(f"「{name}」没写 brief：一段交代，要做到什么、已经知道什么")
            if any(name == n for n, _ in got):
                raise BadBody(f"「{name}」在这次里出现了两次")
            got.append((name, brief))
        st = self.reader.state
        titles = {str(x["title"]): int(x["id"]) for x in st["problems"][self.s.pid].get("plan") or []}
        new = [{"title": n, "state": "todo"} for n, _ in got if n not in titles]
        if new:
            out = self.graph.submit(
                self.s.token,
                self.s.pid,
                f"objects:{self.s.lease_id}:{self._nonce}:{self._n}",
                [{"op": "plan", "body": {"items": new}}],
            )
            r = out["results"][0]
            if not r.get("ok"):
                return _err(r.get("code", "schema_error"), r.get("detail", ""))
            titles = {
                str(x["title"]): int(x["id"]) for x in self.reader.state["problems"][self.s.pid].get("plan") or []
            }
        handed: list[dict[str, Any]] = []
        refused: list[dict[str, Any]] = []
        masked_any = False
        for i, (name, brief) in enumerate(got):
            body, masked = _mask_deep({"item": titles[name], "brief": brief[: pool_brief_max()]}, self.s.secrets)
            masked_any = masked_any or bool(masked)
            out = self.graph.submit(
                self.s.token,
                self.s.pid,
                f"pool:{self.s.lease_id}:{self._nonce}:{self._n}:{i}",  # 存亡账签名 event:spawn:pool
                [{"op": "spawn", "body": body}],
            )
            r = out["results"][0]
            if r.get("ok"):
                handed.append({"name": name, "subtask": r["id"]})
            else:
                refused.append({"name": name, "code": r.get("code"), "detail": r.get("detail", "")})
        res: dict[str, Any] = {
            "ok": bool(handed),
            "handed": handed,
            "detail": (
                f"交出去 {len(handed)} 件：系统从钱池里给每件分一份钱、有空位就开始做。你别去做这些件；"
                "用 spawn 带 wait_s 等，做完的会在工具返回里告诉你。"
            ),
        }
        if refused:
            res["refused"] = refused
        if masked_any:
            res["masked"] = "交代里有原话里的凭据，已遮盖后再记；子任务从题目简报里看得到原话"
        if ignored:
            res["ignored"] = "usd、minutes 不用给：钱由系统从钱池里分，时间跟着题走"
        if "wait_s" in a and handed:
            res.update({k: v for k, v in self._pool_wait(a.integer("wait_s")).items() if k != "ok"})
        else:
            res["subtasks"] = self._subtask_rows()
        return res

    def _pool_name_of(self, name: Any, item: Any) -> str:
        """照旧式交一件时的件名：给了 name 用 name；给了计划里的编号用那一项的标题；都没有就空（交件时拒）。"""
        if name is not None:
            return str(name)
        if isinstance(item, int) and not isinstance(item, bool):
            plan = self.reader.state["problems"][self.s.pid].get("plan") or []
            return next((str(r["title"]) for r in plan if int(r["id"]) == item), "")
        return ""

    # ---------- 自动分派与轮转（焚决 20 BJ1–BJ3；h2.sinan@5 的 broad_first.auto） ----------

    def _auto_on(self) -> ap.Params | None:
        """自动分派此刻管不管这次会话：做完模型的主循环、功法里开着、不在收尾、这一轮没交付也没叫停。"""
        x = self.situation
        if x is None or x.autopilot is None or "spawn" not in self.s.tools or self.s.sub is not None:
            return None
        if self.s.closing or self.s.delivered:
            return None
        p = self.reader.state["problems"][self.s.pid]
        start = self._round_start()
        h = p.get("halted")
        if (h is not None and int(h["seq"]) > start) or any(int(d["seq"]) > start for d in p.get("deliveries") or []):
            return None
        return x.autopilot

    def _auto_view(self) -> tuple[list[ap.Item], Counter[int], set[int]]:
        """把账里的事实折成自动分派要的三样：计划里的各项（主循环自己标了在做的、这次会话里自动交被内核拒过的记
        mine）、这一轮每项交过几次（没领到租约就过去了的不算）、此刻有子任务在做或等着派的项。

        doing 只在标它的那条主循环租约**还在途**时才算「主循环自己做」（G2，设计 21 §6）：标它的会话停住或被收、
        租约不再在途后，这一项放回可自动交，不让一个已经不在的会话把它永久占着。停住的会话由哮天犬到时收掉租约
        （融进现有的看门狗，不另加时限钮）。"""
        st = self.reader.state
        p = st["problems"][self.s.pid]
        start = self._round_start()
        sps = [x for x in self._spawns() if int(x["seq"]) > start and x["state"] != "dropped"]
        tries = Counter(int(x["item"]) for x in sps)
        busy = {int(x["item"]) for x in sps if x["state"] in ("pending", "running")}
        items = []
        for r in p.get("plan") or []:
            by = st["leases"].get(str(r.get("lease") or ""))
            owned = by is not None and by.get("active") and by["kind"] == "solve" and by.get("target") is None
            mine = (r["state"] == "doing" and bool(owned)) or int(r["id"]) in self._refused
            items.append(ap.Item(int(r["id"]), str(r["state"]), str(r["title"]), str(r.get("note") or ""), mine))
        return items, tries, busy

    def _rate(self) -> float | None:
        """会话花钱的速度（每秒毫美元）的估计，按速度给子任务钱用（autopilot 规则 5）：这一轮做过的子任务合计花的
        除以合计用的秒数（领租约起到结束，还在做的到此刻）；合计不到一分钟时用主循环这次会话自己的；都没有：None。"""
        if self.wall_clock is None:
            return None
        st = self.reader.state
        now = self.wall_clock()
        start = self._round_start()
        spent = secs = 0.0
        for sp in self._spawns():
            lease = st["leases"].get(str(sp.get("sub_lease") or ""))
            issued: Any = lease.get("issued_ts") if lease is not None else None
            if int(sp["seq"]) <= start or lease is None or not isinstance(issued, int):
                continue
            ended: Any = lease.get("ended_ts")
            end = ended if isinstance(ended, int) else now
            spent += int(sp.get("spent_usd_milli") or 0)
            secs += max(0, end - issued) / 1000
        if secs >= RATE_MIN_S and spent > 0:
            return spent / secs
        main: Mapping[str, Any] = st["leases"].get(self.s.lease_id) or {}
        issued = main.get("issued_ts")
        own = sit.lease_spent(st, self.s.lease_id)
        if isinstance(issued, int) and (now - issued) / 1000 >= RATE_MIN_S and own > 0:
            return own / ((now - issued) / 1000)
        return None

    def _cooldown(self) -> set[int]:
        """此刻在环境冷却中的计划项（autopilot 规则 8，设计 21 BJ7）。据账取料：把这一轮各项已结束的子任务租约的
        (结束时刻, 项, outcome, cause) 收起来交给 _cooled_items 重放（cause 由内核 #291/#294 记）。没有钟、或这一轮
        没有环境故障时返回空集，传给 autopilot 行为与缺省 frozenset 逐字一样。"""
        if self.wall_clock is None:
            return set()
        st = self.reader.state
        start = self._round_start()
        ended: list[tuple[int, int, str, str]] = []  # (结束时刻, 项, outcome, cause)
        for sp in self._spawns():
            if int(sp["seq"]) <= start or sp["state"] == "dropped":
                continue
            lease = st["leases"].get(str(sp.get("sub_lease") or ""))
            ets = lease.get("ended_ts") if lease is not None else None
            if lease is None or not isinstance(ets, int):  # 还在做、或非做完模型的题没记结束时刻：不参与
                continue
            ended.append((ets, int(sp["item"]), str(lease.get("outcome") or ""), str(lease.get("cause") or "")))
        return _cooled_items(ended, self.wall_clock())

    def _autopilot(self, cooled: set[int] | None = None) -> list[dict[str, Any]]:
        """主循环每次工具调用之后看一眼：计划里有该交给子任务的项，就以这次会话的名义逐项交（内核照旧逐条校验）。
        交出去的写进这次工具返回的 auto；被内核拒了就停在那一项，记一行日志，下一次调用再看。"""
        pr = self._auto_on()
        if pr is None:
            return []
        x = self.situation
        assert x is not None
        self._usage()  # 处境里用掉的钱与时间更新到此刻
        self._sync_reserve()
        items, tries, busy = self._auto_view()
        todo = ap.hands(
            items,
            tries,
            busy,
            ttc_s=x.time_to_close_s(),
            reserve=x.reserve,
            spent=x.lease_spent,
            p=pr,
            rate=self._rate(),
            cooldown=self._cooldown() if cooled is None else cooled,
        )
        out: list[dict[str, Any]] = []
        for h in todo:
            body = {"item": h.item, "brief": h.brief, "usd_milli": h.usd_milli, "wall_s": h.wall_s}
            res = self.graph.submit(
                self.s.token,
                self.s.pid,
                f"auto:{self.s.lease_id}:{self._nonce}:{self._n}:{h.item}:{h.nth}",
                [{"op": "spawn", "body": body}],
            )
            r = res["results"][0]
            if not r.get("ok"):  # 内核拒了（该交的数与内核的校验不一致）：这一项这次会话里留给主循环自己
                self._refused.add(h.item)
                LOG.warning("会话 %s 自动分派第 %d 项没交出去：%s", self.s.lease_id, h.item, r.get("code"))
                break
            out.append(
                {
                    "item": h.item,
                    "subtask": r["id"],
                    "nth": h.nth,
                    "time_box": sit.duration(h.wall_s),
                    "usd": sit.money(h.usd_milli),
                }
            )
        if out:
            self._sync_reserve()
            LOG.info("会话 %s 自动分派了 %d 项：%s", self.s.lease_id, len(out), [o["item"] for o in out])
        return out

    def _plan_left(self) -> dict[str, Any] | None:
        """交付闸看计划（焚决 20 BJ3，吞 ZCode 的完成核验与 DeepSeek Harness 的目标轮）：自动分派开着时，收尾线之前
        计划里还有系统此刻就会交给子任务的项，哪一种交付都不收（做完了也不收）。都做完了（不用再做的主循环标 done），
        或剩下的每项都交满了次数、主循环自己在做、自动交被内核拒过，或离收尾已经不到一次的时间、分得出的钱不到
        一份，就收（与 autopilot.hands 同一个判断）。"""
        pr = self._auto_on()
        if pr is None:
            return None
        x = self.situation
        assert x is not None
        if any(v >= x.soft_line for v in self._usage().values()):  # 钱或时间到收尾线：与另两条闸同一个放行
            return None
        self._sync_reserve()
        items, tries, busy = self._auto_view()
        ids = ap.left(
            items,
            tries,
            busy,
            ttc_s=x.time_to_close_s(),
            reserve=x.reserve,
            spent=x.lease_spent,
            p=pr,
            rate=self._rate(),
            cooldown=self._cooldown(),
        )
        if not ids:
            return None
        names = "、".join(f"第 {i} 项" for i in ids)
        return _err(
            "not_final",
            f"还没交出去：计划里{names}还没做完，系统会接着把它们交给新的子任务（每项至多 {pr.max_tries} 次，"
            f"到离收尾不到 {sit.duration(pr.item_min_s)}为止）。用 spawn 带 wait_s 等写回，把做出来的并进答案；"
            "钱或时间到收尾线时可以直接交。做完了的、不用再做的项在计划里标 done（不用再做的写一句为什么）。",
        )

    def _spawn(self, a: Obj) -> dict[str, Any]:
        """子任务：带 item、brief、usd（可选 minutes）就把计划里那一项交给一个子任务；只带 wait_s 就等到有子任务
        结束或到时；什么都不带就是看子任务清单。分出去的钱当场从这次会话的预留里扣下，代理同步。"""
        keys = set(a.keys())
        if self._pool_now() is not None:  # 多题并行（焚决 26 QY6）：交件、钱从钱池出；等的上限另算
            keys -= set(POOL_IGNORED)
            if not keys or keys == {"wait_s"}:
                return self._pool_wait(a.integer("wait_s")) if keys else {"ok": True, "subtasks": self._subtask_rows()}
            return self._spawn_pool(a)
        if not keys or keys == {"wait_s"}:
            if keys:
                return self._wait_subtasks(a.integer("wait_s"))
            return {"ok": True, "subtasks": self._subtask_rows()}
        extra = keys - {"item", "brief", "usd", "minutes"}
        if extra or not {"item", "brief", "usd"} <= keys:
            raise BadBody(
                "spawn 交一项要 item、brief、usd（美元），可选 minutes；等子任务只给 wait_s；看清单什么都不给"
            )
        usd, minutes = a.get("usd"), a.get("minutes")
        if isinstance(usd, bool) or not isinstance(usd, (int, float)) or usd <= 0:
            raise BadBody("usd 是正数（美元）")
        if minutes is not None and (isinstance(minutes, bool) or not isinstance(minutes, (int, float)) or minutes <= 0):
            raise BadBody("minutes 是正数（分钟）")
        body: dict[str, Any] = {"item": a.get("item"), "brief": a.text("brief"), "usd_milli": round(float(usd) * 1000)}
        box = self._first_pass_box(a.get("item")) if minutes is None else None
        if minutes is not None:
            body["wall_s"] = round(float(minutes) * 60)
        elif box is not None:  # 先广后深开着（19 YH5）：没给时限的按第一遍每项的那一份给
            body["wall_s"] = box
        body, masked = _mask_deep(body, self.s.secrets)  # 交代进事件账、人从进度板上看：凭据不进
        out = self.graph.submit(
            self.s.token,
            self.s.pid,
            f"spawn:{self.s.lease_id}:{self._nonce}:{self._n}",
            [{"op": "spawn", "body": body}],
        )
        r = out["results"][0]
        if not r.get("ok"):
            return _err(r.get("code", "schema_error"), r.get("detail", ""))
        self._sync_reserve()
        x = self.situation
        res: dict[str, Any] = {
            "ok": True,
            "subtask": r["id"],
            "detail": (
                f"第 {body['item']} 项交给子任务 {r['id']} 了：有空位就开始做，做完写回那一项，下一次工具返回里告诉你。"
                "接着做别的项，别重复它的活。"
            ),
            "subtasks": self._subtask_rows(),
        }
        if x is not None:
            res["left"] = (
                f"这次会话的预留还剩 {sit.money(x.reserve - sit.lease_spent(self.reader.state, self.s.lease_id))}"
            )
        if box is not None:
            res["time_box"] = f"没给 minutes：按先广后深第一遍每项的那一份，给了 {sit.duration(box)}"
        if masked:
            res["masked"] = "交代里有原话里的凭据，已遮盖后再记；子任务从题目简报里看得到原话"
        return res

    def _first_pass_box(self, item: Any) -> int | None:
        """先广后深（h2.sinan@4 的 broad_first 开着，19 YH5）：第一遍每项的时限（秒）。按此刻离收尾的时间与
        没开始、也没交出去的项数算（正要交的这一项算在里面）。没开着或算不出：None，子任务跟任务的时限走。"""
        x = self.situation
        if x is None or not x.broad_first:
            return None
        self._usage()  # 处境里用掉的时间更新到此刻
        p = self.reader.state["problems"][self.s.pid]
        busy = {int(sp["item"]) for sp in self._spawns() if sp["state"] in ("pending", "running")}
        state = next((r["state"] for r in p.get("plan") or [] if r["id"] == item), None)
        todo = sit.todo_unhanded(p, busy) + (0 if state == "todo" and item not in busy else 1)
        fp = x.first_pass(todo)
        return fp[0] if fp is not None else None

    def _wait_subtasks(self, wait_s: int) -> dict[str, Any]:
        """等到有子任务结束（写回或没写回就结束），或者到时。等的时候不算停滞（工具在途）。"""
        if not 1 <= wait_s <= WAIT_MAX_S:
            raise BadBody(f"wait_s 取 1 到 {WAIT_MAX_S} 秒")
        if not any(x["state"] in ("pending", "running") for x in self._spawns()):
            return {"ok": True, "subtasks": self._subtask_rows(), "detail": "没有在做或等着派的子任务"}
        clock = time.monotonic
        until = clock() + wait_s
        while clock() < until:
            if any(x["state"] in ("done", "failed") and x["id"] not in self._told for x in self._spawns()):
                break
            time.sleep(min(SPAWN_POLL_S, max(0.0, until - clock())))
        res: dict[str, Any] = {"ok": True, "subtasks": self._subtask_rows()}
        done = self._finished_subtasks()
        if done:
            res["subtasks_done"] = done
        else:
            res["detail"] = f"等了 {wait_s} 秒，还没有子任务结束"
        return res

    def _writeback(self, a: Obj) -> dict[str, Any]:
        """子任务写回交给它的那一项：state（done 做出来了、stuck 做不下去）、note 一句话、refs 留档编号。
        内核只收它那一项（体质修炼 011-3）。写回了这个子任务就结束了。"""
        sub = self.s.sub
        if sub is None:
            return _err("forbidden_op", "writeback 只给子任务用")
        extra = a.keys() - {"state", "note", "refs"}
        if extra or "state" not in a or "note" not in a:
            raise BadBody("writeback 要 state（done 或 stuck）与 note（一句话），可选 refs")
        state = WRITEBACK_STATES.get(str(a.get("state")).strip().lower())
        if state is None:
            raise BadBody("state 取 done（做出来了）或 stuck（做不下去）")
        # r5 的写回多半是格式错被退：近义的状态认成正名，一句话超长截到内核收的长度（截了在返回里说）
        note = a.text("note")
        cut = len(note) > WRITEBACK_NOTE_MAX
        item: dict[str, Any] = {"id": sub["item"], "state": state, "note": note[:WRITEBACK_NOTE_MAX]}
        if "refs" in a:
            item["refs"] = a.get("refs")
        body, masked = _mask_deep({"items": [item]}, self.s.secrets)
        out = self.graph.submit(
            self.s.token,
            self.s.pid,
            f"writeback:{self.s.lease_id}:{self._nonce}:{self._n}",
            [{"op": "plan", "body": body}],
        )
        r = out["results"][0]
        if not r.get("ok"):
            return _err(r.get("code", "schema_error"), r.get("detail", ""))
        self.s.written = str(state)
        self.s.submitted = True
        res: dict[str, Any] = {"ok": True, "detail": "写回了。主循环会在下一次工具返回里看到；本会话可以结束了。"}
        if cut:
            res["cut"] = f"note 超过 {WRITEBACK_NOTE_MAX} 字，记的是前 {WRITEBACK_NOTE_MAX} 字"
        if masked:
            res["masked"] = "写回里有原话里的凭据，已遮盖"
        return res

    # ---------- request_access（运行时扩权，docs/design/runtime-grants/ §6） ----------

    def _request_access(self, a: Obj) -> dict[str, Any]:
        """申请访问一个 host:port。申请不是授权：图服务查风险表定风险，练习道白名单内的当场自动批，
        其余进人的待办。批下来的规则由会话运行器热加进在跑的沙箱，返回时闸门已就绪。"""
        extra = a.keys() - {"target", "why"}
        if extra:  # 风险、动作都不由申请方给：风险查表，动作只有 connect
            raise BadBody(f"request_access 只收 target 与 why，多了 {sorted(extra)}")
        target, why = a.string("target").strip(), a.text("why").strip()
        if not why:
            raise BadBody("why 须写明为什么需要这个地址")
        if creds.mask(target, self.s.secrets)[1]:
            raise BadBody("target 里带着原话里的凭据：地址只写 host:port，凭据只在执行的命令里用")
        why, masked = creds.mask(why, self.s.secrets)  # 扩权卡给人看、进事件账：凭据不上卡
        rule = {"resource": "net", "pattern": target, "actions": ["connect"]}
        st = self.reader.state
        if any(_same(r, rule) for r in st["problems"][self.s.pid]["scope"] if "revoked" not in r):
            return self._granted(None, target)
        out = self.graph.submit(
            self.s.token,
            self.s.pid,
            f"access:{self.s.lease_id}:{self._nonce}:{self._n}",
            [{"op": "request_scope", "body": {"rules": [rule], "why": why}}],
        )
        r = out["results"][0]
        if not r.get("ok"):
            if r.get("code") == "forbidden_op":
                return {"status": "denied", "target": target, "detail": r.get("detail", "")}
            return _err(r.get("code", "schema_error"), r.get("detail", ""))
        rid = r["id"]
        req = self.reader.state.get("scope_requests", {})[rid]
        if req["status"] == "granted":  # 练习道白名单：同一批里已自动批准
            return self._granted(rid, target)
        self._asked[rid] = req["status"]
        out = {
            "status": "pending",
            "request": rid,
            "target": target,
            "detail": "已进人的待办。可以先做不需要这个地址的事；批下来后 exec 的返回里会带 access 告诉你。",
        }
        if masked:
            out["masked"] = "理由里有原话里的凭据，已遮盖后再送审；以后不要把凭据写进理由"
        return out

    def _granted(self, rid: str | None, target: str) -> dict[str, Any]:
        if rid:
            self._asked[rid] = "granted"
        ready = self.access() if self.access else None
        rule = next(
            r
            for r in reversed(self.reader.state["problems"][self.s.pid]["scope"])
            if r["pattern"] == target and "revoked" not in r
        )
        out: dict[str, Any] = {"status": "granted", "target": target, "risk": rule["risk"]}
        if rid:
            out["request"] = rid
        # 回话只给一个结论（cz 2026-12-06）：在授权范围里而本任务开不了的，不说“已批准”，说开不了、为什么、要人做什么
        shut = self._shut(target, rule["risk"])
        if self.s.sandbox_id and shut is not None:
            return {**out, **shut}
        if not self.s.sandbox_id:
            out["detail"] = "已批准；本会话没有执行容器，之后的任务起沙箱时带上它"
        elif ready is None:
            out["detail"] = "已批准；本执行器不支持热加，下一个任务起沙箱时生效"
        elif ready.get("unsupported"):
            return {
                **out,
                "status": "unavailable",
                "detail": f"{target} 在授权范围里，但执行层这会儿接不上这个出站目标：{ready['unsupported']}。"
                "再调用一次 request_access 会重新试着接上；还是接不上，就换不需要它的做法，交付时写明缺这个地址。",
            }
        elif target.rpartition(":")[0] in ready.get("absent", ()):  # 体质修炼 009：范围里有它，这一刻却不在跑
            return {
                **out,
                "status": "unavailable",
                "detail": f"{target} 在授权范围里，但它这会儿不是这台机器上在跑的服务（可能被重建换了名字，或者停了）。"
                "它起来之后再调用一次 request_access 就会接上；地址换了的话，用新地址申请。",
            }
        return out

    def _shut(self, target: str, risk: str) -> dict[str, Any] | None:
        """在授权范围里、风险却高于这一段会话的上限：本任务的沙箱里不开。开得了返回 None。
        回话写明上限是多少、要人把它改成几才开（cz 2026-12-06：批了与开不开是两件事，回话只有一个结论）。"""
        if self._compiled(target):
            return None
        st = self.reader.state
        lease = st["leases"].get(self.s.lease_id)
        iid = lease.get("target") if lease else None
        where = "这一段会话里"  # 求解与复核会话之后的也是同一个上限：本任务里都开不了
        if iid and iid in st["intents"]:
            ceiling = st["intents"][iid]["risk"]
            whose = "这个 Intent 的会话"
            ask = f"需要它的那一步，要由风险不低于 {risk} 的 Intent 来做（人加）；这一段换不需要它的做法"
        else:
            ceiling = solve_reach(lease, st["problems"][self.s.pid] if self.approved_open else None)[0]
            kind = lease.get("kind") if lease else None
            if kind in ("solve", "verify"):
                whose = "这道题的求解会话" if kind == "solve" else "这道题的复核会话"
                where = "本任务里"
                ask = (
                    f"要开，得由人把这道题重开、把这一条的风险写成 {ceiling}。"
                    "在那之前换不需要它的做法，交付时写明缺这个地址"
                )
            else:  # 环境探查（bootstrap）只开 r0：地址留给之后的会话，不用人做什么
                whose, ask = "环境探查会话", "之后的会话按各自的上限开它，这一段先不用它"
        return {
            "status": "unavailable",
            "risk": risk,
            "ceiling": ceiling,
            "detail": f"{target} 在这道题的授权范围里，风险 {risk}；{whose}风险上限是 {ceiling}，"
            f"只开 {ceiling} 及以下的规则，所以{where}连不上，再申请也一样。{ask}。",
        }

    def _compiled(self, target: str) -> bool:
        lease = self.reader.state["leases"].get(self.s.lease_id)
        iid = lease.get("target") if lease else None
        p = self.reader.state["problems"][self.s.pid]
        ceiling = (
            self.reader.state["intents"][iid]["risk"]
            if iid and iid in self.reader.state["intents"]
            else solve_reach(lease, p if self.approved_open else None)[0]
        )
        rank = {"r0": 0, "r1": 1, "r2": 2}
        return any(
            r["pattern"] == target and "revoked" not in r and rank[r["risk"]] <= rank[ceiling] for r in p["scope"]
        )

    def _access_news(self) -> list[dict[str, Any]]:
        """本会话提过的申请里，状态有变化的（人批了或拒了）。"""
        reqs = self.reader.state.get("scope_requests", {})
        news = []
        for rid, told in list(self._asked.items()):
            x = reqs.get(rid)
            if x is None or x["status"] == told:
                continue
            self._asked[rid] = x["status"]
            item: dict[str, Any] = {"request": rid, "status": x["status"], "target": x["rules"][0]["pattern"]}
            if x.get("reason"):
                item["reason"] = x["reason"]
            news.append(item)
        if any(n["status"] == "granted" for n in news) and self.access:
            self.access()
        scope = self.reader.state["problems"][self.s.pid]["scope"]
        for item in news:  # 人批了，可这一段会话开不了：照实只说开不了（与 request_access 的回话同一句）
            if item["status"] != "granted" or not self.s.sandbox_id:
                continue
            risk = next(
                (r["risk"] for r in reversed(scope) if r["pattern"] == item["target"] and "revoked" not in r), None
            )
            shut = self._shut(item["target"], risk) if risk is not None else None
            if shut is not None:
                item.update(shut)
        return news

    # ---------- deliver（开放道） ----------

    def _deliver(self, a: Obj) -> dict[str, Any]:
        """交付（open-lane §3.4）。答案：answer（文字）或 answer_path（工作区文件），登记为 authored。
        其余字段原样交内核校验：依据不存在、类别不可采信、受阻却不写 needs，都由内核拒绝并说明。"""
        allowed = {"outcome", "answer", "answer_path", "claims", "self_check", "unverified", "needs"}
        if self.analysis is not None:  # 方案分析会话：随交付列出的产物须经 check 登记过（tunshi.gate）
            allowed = allowed | {"artifacts"}
        extra = a.keys() - allowed
        if extra:
            raise BadBody(f"deliver 只收 {sorted(allowed)}，多了 {sorted(extra)}")
        busy = self._subtasks_busy()
        plan_left = self._plan_left() if busy is None else None
        early = busy or plan_left or self._not_final_yet(a.get("outcome"))
        if early is not None:
            why = "subtasks" if busy is not None else "plan" if plan_left is not None else "not_final"
            self.s.gate_refusals[why] = self.s.gate_refusals.get(why, 0) + 1
            said = a.get("outcome")  # 模型写的：只认三种取值，别的不照抄进日志
            LOG.info(
                "会话 %s 的交付被交付闸退回（%s，%s），本会话第 %d 次",
                self.s.lease_id,
                why,
                said if said in ("answered", "partial", "blocked") else "其他",
                sum(self.s.gate_refusals.values()),
            )
            return early
        products = tunshi.gate(self, a.get("artifacts")) if a.get("artifacts") is not None else []
        keys = ("outcome", "claims", "self_check", "unverified", "needs")
        body: dict[str, Any] = {k: a.get(k) for k in keys if k in a}
        body, masked = _mask_deep(body, self.s.secrets)  # 交付进事件账、给人看：凭据不进交付（creds.py）
        ops: list[dict[str, Any]] = []
        data: bytes | None = None
        if a.get("answer_path") is not None:
            data = self._read_ws(a.string("answer_path"))
        elif a.get("answer") is not None:
            data = a.text("answer").encode("utf-8")
        if data is not None and self.s.secrets:
            text, hit = creds.mask(data.decode("utf-8", "replace"), self.s.secrets)
            if hit:
                data, masked = text.encode("utf-8"), True
        if data is not None:
            ops.append(
                {
                    "op": "register_artifact",
                    "body": {
                        "hash": self.blobs.put(data),
                        "size": len(data),
                        "media_type": "text/plain; charset=utf-8",
                        "class": "authored",
                    },
                }
            )
            body["answer"] = "$0"
        ops.append({"op": "deliver", "body": body})
        self.s.submitted = True
        out = self.graph.submit(self.s.token, self.s.pid, f"deliver:{self.s.lease_id}:{self._nonce}:{self._n}", ops)
        if not out["ok"]:
            r = next(r for r in out["results"] if not r.get("ok"))
            return _err(r.get("code", "schema_error"), r.get("detail", ""))
        self.s.delivered = str(a.get("outcome"))
        res: dict[str, Any] = {
            "ok": True,
            "id": out["results"][-1]["id"],
            "detail": "已交付。人会看到你的答案、证据和没验证的部分；本会话可以结束了。",
        }
        if data is not None:
            res["answer"] = out["results"][0]["id"]  # 答案的产物编号（authored：它不是证据，不能当主张的依据）
        if masked:
            res["masked"] = "交付里有原话里的凭据，已遮盖"
        if products:
            res["artifacts"] = len(products)
        if self.envs is not None:
            n = self._stop_jobs()  # 先停：清单里看到的是停下之后的环境，复核拷到的是交付时的工作区（13.3）
            res["jobs_stopped"] = n
            if n:
                res["detail"] += (
                    f" 交付时还有 {n} 个后台任务在跑，已经停掉（到停下为止的输出照常留档）："
                    "交付之后工作区不再变，复核看到的就是交付时的样子。"
                )
            env = self._manifest()
            if env:
                res["environment"] = env
        return res

    def _stop_jobs(self) -> int:
        """交付成功时停掉这道题环境里还在跑的后台任务（cz 2026-12-02，tizhi-006 13.3）。环境不归会话：会话交付、
        结束之后它们还在改工作区，紧接着开始的复核拷到的就是改到一半的。到被停为止的输出照常登记留档，停掉不丢
        证据。返回停了几个。停不了的（环境不在、问不到）不影响交付。"""
        assert self.envs is not None
        try:
            running = [str(j["job"]) for j in self.envs.jobs(self.s.pid) if j.get("state") == "running"]
        except Exception:  # noqa: BLE001  环境不在（被删、没起）：没有在跑的；交付已经成了，不因为它报错
            return 0
        n = 0
        for job in running:
            try:
                n += self.envs.job_stop(self.s.pid, job).get("ended_by") == "stopped"
            except Exception:  # noqa: BLE001  这一个停不了（刚自己结束了、环境没了）：接着停下一个
                continue
        return n

    def _manifest(self) -> str | None:
        """交付时的环境清单（17 §6.6）：在这道题的环境里跑一条清单命令，它的留档就是“这份答案是在装了这些
        东西的环境里做出来的”。与交付同一个租约、紧跟在交付后面登记（还在跑的后台任务先停掉）。抓不到（环境停着、
        命令出错）不影响交付。"""
        assert self.envs is not None
        try:
            r = self.envs.exec(
                self.s.pid, MANIFEST_CMD, f"manifest:{self.s.lease_id}:{self._nonce}:{self._n}", wait_s=60
            )
        except Exception:  # noqa: BLE001  清单是附带的：交付已经成了，不因为它报错
            return None
        return r.artifact if r.exit_code == 0 else None

    # ---------- review（开放道的复核会话） ----------

    def _review(self, a: Obj) -> dict[str, Any]:
        """交回复核读数（open-lane §3.6，体质修炼 002）。对的是租约的目标那次交付，会话不用自己填；
        其余字段原样交内核校验：主张漏核或重复、依据不存在或类别不可采信、说重跑了却没附留档，都由内核拒绝并说明。"""
        allowed = {"claims", "reruns", "counterexamples", "summary"}
        extra = a.keys() - allowed
        if extra:
            raise BadBody(f"review 只收 {sorted(allowed)}，多了 {sorted(extra)}")
        lease: Mapping[str, Any] = self.reader.state["leases"].get(self.s.lease_id) or {}
        body: dict[str, Any] = {"delivery": lease.get("target"), **{k: a.get(k) for k in allowed if k in a}}
        body, masked = _mask_deep(body, self.s.secrets)
        self.s.submitted = True
        out = self.graph.submit(
            self.s.token,
            self.s.pid,
            f"review:{self.s.lease_id}:{self._nonce}:{self._n}",
            [{"op": "review", "body": body}],
        )
        if not out["ok"]:
            r = out["results"][0]
            return _err(r.get("code", "schema_error"), r.get("detail", ""))
        self.s.reviewed = True
        res: dict[str, Any] = {
            "ok": True,
            "id": out["results"][0]["id"],
            "detail": "读数已交回。人看结果时会看到它；本会话可以结束了。",
        }
        if masked:
            res["masked"] = "读数里有原话里的凭据，已遮盖"
        return res

    # ---------- kb_search / kb_read（资料库第二期） ----------

    def _kb_quota(self, what: str, cap: int) -> dict[str, Any] | None:
        if self.knowledge is None:
            return _err("forbidden_op", "本任务没有可查的资料")
        if self._kb[what] >= cap:
            return _err("quota_exceeded", f"本会话的 kb_{what} 已用满 {cap} 次：用已经查到的内容继续")
        self._kb[what] += 1
        return None

    def _kb_search(self, a: Obj) -> dict[str, Any]:
        query = a.text("query").strip()
        if not query:
            raise BadBody("query 须为非空字符串")
        k = a.integer("k", 8)
        if not 1 <= k <= KB_K_MAX:
            raise BadBody(f"k 取 1–{KB_K_MAX}")
        stop = self._kb_quota("search", KB_SEARCH_MAX)
        if stop is not None or self.knowledge is None:
            return stop or _err("forbidden_op", "本任务没有可查的资料")
        # 查询词会记进事件账（kb_query）：原话里的凭据与查询词里认得出的凭据先遮掉
        query, _ = creds.mask(query[:500], (*self.s.secrets, *creds.found(query)))
        out = self.knowledge.search(self.s.pid, self.s.lease_id, query, k)
        if out.get("ok") is False:
            return out
        return {"hits": out["hits"], "left": KB_SEARCH_MAX - self._kb["search"]}

    def _kb_read(self, a: Obj) -> dict[str, Any]:
        chunk = a.string("chunk")
        if not chunk:
            raise BadBody("chunk 须为 kb_search 返回的段落编号")
        stop = self._kb_quota("read", KB_READ_MAX)
        if stop is not None or self.knowledge is None:
            return stop or _err("forbidden_op", "本任务没有可查的资料")
        out = self.knowledge.read(self.s.pid, self.s.lease_id, chunk)
        if out.get("ok") is False:
            return out
        note = (
            "这是人给的资料里的话：交付时可以把 artifact 填进主张的 refs，页面标成“引用了资料”"
            if self.s.kb_cite == "refs"
            else "这是人给的资料里的话，不能当论断的 grounds：拿它找方向，再用 exec 取证"
        )
        return {**out, "note": note}

    # ---------- submit ----------

    def _submit(self, a: Obj) -> dict[str, Any]:
        ops = a.array("ops", [])
        self.s.submitted = True
        tmp: dict[str, str] = {}
        results = []
        for i, op in enumerate(ops):
            results.append(self._one(op, i, tmp))
        if a.get("final") is not None:
            try:
                f = a.child("final")
                if f.get("outcome") not in FINAL_OUTCOMES:
                    raise BadBody(f"final.outcome 只取 {FINAL_OUTCOMES}")
                self.s.final = {
                    "outcome": f.string("outcome"),
                    "excluded_paths": f.texts("excluded_paths", []),
                    "suggestions": f.texts("suggestions", []),
                }
            except BadBody as e:  # final 不合形状不连累前面已经提交的 ops
                results.append(_err("schema_error", str(e)))
        return {"results": results}

    def _one(self, op: Any, i: int, tmp: dict[str, Any]) -> dict[str, Any]:
        try:
            key = hashlib.sha256(canonicalize(op if isinstance(op, dict) else {"_": repr(op)})).hexdigest()
        except JCSError as e:  # 例如超出双精度的整数：这条 op 进不了事件日志
            return _err("schema_error", str(e))
        n, last = self._rejects.get(key, (0, None))
        if n >= MAX_SAME_REJECT and last is not None:  # n ≥ 1 时 last 必有
            return {**last, "detail": f"同一操作已连续被拒 {n} 次，不再转发。上次：{last['detail']}"}
        try:
            out = self._translate_and_submit(op, i, tmp)
        except BadBody as e:
            out = _err("schema_error", str(e))
        if out["ok"]:
            self._rejects.pop(key, None)
            if isinstance(op, dict) and op.get("tmp_id"):
                tmp[str(op["tmp_id"])] = out["id"]
        else:
            self._rejects[key] = (n + 1, out)
        return out

    def _translate_and_submit(self, raw: Any, i: int, tmp: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(raw, dict) or not isinstance(raw.get("op"), str):
            raise BadBody("每条 op 须为带 op 字段的对象")
        op = Obj(raw, "op")
        kind = op.string("op")
        if kind in LATER_OPS:
            return _err("schema_error", f"{kind} 属于{LATER_OPS[kind]}，M0 未启用")

        def sub(v: Any) -> Any:  # 同一批里的 tmp_id 换成已登记的 id
            return tmp.get(v, v) if isinstance(v, str) else v

        def subl(vs: Any) -> list[Any]:
            return [sub(v) for v in (vs or [])]

        batch: list[dict[str, Any]] = []

        def authored(rel: str | None, inline: str | None = None) -> str:
            if inline is not None:
                data = inline.encode("utf-8")
            elif rel is not None:
                data = self._read_ws(rel)
            else:
                raise BadBody("既没有路径也没有内联内容")
            h = self.blobs.put(data)
            batch.append(
                {
                    "op": "register_artifact",
                    "body": {
                        "hash": h,
                        "size": len(data),
                        "media_type": "text/plain; charset=utf-8",
                        "class": "authored",
                    },
                }
            )
            return f"${len(batch) - 1}"

        if kind == "add_fact":
            body = {
                "title": op.req("title"),
                "summary": op.get("summary", ""),
                "claim_type": op.req("claim_type"),
                "premises": subl(op.array("premises", [])),
                "grounds": subl(op.array("grounds", [])),
            }
            if op.get("body_path"):
                body["body_ref"] = authored(op.string("body_path"))
            if op.get("check") is not None:
                c = op.child("check")
                check = {"judge_id": c.req("judge_id"), "expect": c.get("expect", {})}
                if c.get("spec_path"):
                    check["spec_ref"] = authored(c.string("spec_path"))
                if "inputs" in c:  # 规格缝隙，见 docs/m0/dissent-002-adapter.md
                    return _err("schema_error", "check.inputs 在 M0 内核的判据里没有对应字段，暂不接受")
                extra = c.keys() - {"judge_id", "expect", "spec_path", "control"}
                if extra:
                    raise BadBody(f"check 多余字段 {sorted(extra)}")
                if c.get("control") is not None:  # 对照判据（§3.3.3）：工作区文件登记为 authored，或直接给 ArtifactId
                    ctl = c.child("control")
                    if ctl.keys() - {"input_paths", "inputs"}:
                        raise BadBody("control 只有 input_paths 与 inputs")
                    paths = [authored(x) for x in ctl.strings("input_paths", [])]
                    check["control"] = {"inputs": paths + subl(ctl.array("inputs", []))}
                body["check"] = check
            batch.append({"op": "add_fact", "body": body})
        elif kind == "add_intent":
            body = {
                "title": op.req("title"),
                "summary": op.get("summary", ""),
                "premises": subl(op.array("premises", [])),
                "risk": op.req("risk"),
                "budget": op.get("budget_hint") or {"usd_milli": 500, "wall_s": 600},
            }
            for k in ("expected_gain", "needs_scope", "touches"):
                if op.get(k) is not None:
                    body[k] = op.get(k)
            for k in ("follows", "rollback"):
                if op.get(k) is not None:
                    body[k] = op.get(k)  # 交内核按里程碑拒绝，不在此替它判断
            if op.get("done") is not None:
                d = op.child("done")
                done = {
                    "judge_id": d.req("judge_id"),
                    "expect": d.get("expect", {}),
                    "max_attempts": d.integer("max_attempts", 2),
                }
                if d.get("spec_path"):
                    done["spec_ref"] = authored(d.string("spec_path"))
                for k in d.keys() - {"judge_id", "expect", "max_attempts", "spec_path"}:
                    done[k] = d.get(k)  # 例如 tests：交内核拒绝
                body["done"] = done
            batch.append({"op": "add_intent", "body": body})
        elif kind == "abandon_intent":
            batch.append(
                {"op": "abandon_intent", "body": {"intent": sub(op.req("intent")), "reason": op.req("reason")}}
            )
        elif kind == "claim_done":
            target = sub(op.string("target"))
            if "candidate_path" not in op and op.opt_string("candidate") is not None:
                cand = authored(None, op.string("candidate"))  # 答案字符串直接给（提示词的写法），同样登记为 authored
            else:
                cand = authored(op.string("candidate_path"))
            judge = self._registered_judge(target)
            if judge is None:
                return _err("unknown_ref", f"{target} 不是本题带判据的对象")
            batch.append({"op": "request_judge", "body": {"target": target, "judge_id": judge, "candidate": cand}})
        elif kind == "request_judge":
            target = sub(op.string("target"))
            judge = op.get("judge_id") or self._registered_judge(target)
            if judge is None:
                return _err("unknown_ref", f"{target} 不是本题带判据的对象")
            batch.append({"op": "request_judge", "body": {"target": target, "judge_id": judge}})
        else:
            return _err("schema_error", f"未知操作 {kind}")
        out = self.graph.submit(
            self.s.token, self.s.pid, f"submit:{self.s.lease_id}:{self._nonce}:{self._n}:{i}", batch
        )
        last = out["results"][-1] if out["ok"] else next(r for r in out["results"] if not r.get("ok"))
        if not out["ok"]:
            return _err(last.get("code", "schema_error"), last.get("detail", ""))
        return {"ok": True, "id": last["id"]}

    def _registered_judge(self, target: str) -> str | None:
        st = self.reader.state
        if target == "goal":
            p = st["problems"].get(self.s.pid)
            return p["goal"]["check"]["judge_id"] if p else None
        f = st["facts"].get(target)
        if f is not None and f["problem_id"] == self.s.pid and f.get("check"):
            return f["check"]["judge_id"]
        it = st["intents"].get(target)
        if it is not None and it["problem_id"] == self.s.pid and it.get("done"):
            return it["done"]["judge_id"]
        return None

    def _read_ws(self, rel: str) -> bytes:
        """工作区内的文件。解析符号链接后仍须落在工作区里（与 CLI 的 --restricted 同一条边界）。"""
        root = self.s.workspace.resolve()
        try:
            p = (root / rel).resolve()
            inside = p == root or root in p.parents
            is_file = inside and p.is_file()
        except (ValueError, OSError):  # 路径里有 NUL、过长、成环的符号链接
            raise BadBody(f"路径 {rel!r} 不合法") from None
        if not inside:
            raise BadBody(f"路径 {rel} 越出工作区")
        if not is_file:
            raise BadBody(f"工作区里没有文件 {rel}")
        return p.read_bytes()

    # ---------- show ----------

    def _show(self, a: Obj) -> dict[str, Any]:
        st, pid = self.reader.state, self.s.pid
        aid, nid = a.opt_string("artifact"), a.opt_string("id")
        if aid:
            art = st["artifacts"].get(aid)
            if art is None or art["problem_id"] != pid:
                return _err("unknown_ref", "没有这个 Artifact")
            if art["class"] == "judge" and any(
                str(t).startswith("vault:") for t in art.get("exec", {}).get("touched", [])
            ):
                return _err("forbidden_op", "读过保密库的判官输出不向会话开放")
            cap = SHOW_RANGE_TASK if self.s.task_env else SHOW_RANGE_MAX
            rng = a.array("range", [0, cap]) or [0, cap]
            if len(rng) != 2 or not all(isinstance(x, int) and not isinstance(x, bool) for x in rng):
                raise BadBody("range 须为两个整数 [起, 止]")
            lo = max(0, rng[0])
            hi = min(rng[1], lo + cap)
            data = self.blobs.get(art["hash"], lo, hi)
            return {
                "artifact": aid,
                "range": [lo, lo + len(data)],
                "size": art["size"],
                "class": art["class"],
                "text": data.decode("utf-8", "replace"),
            }
        lv = node_levels(st, pid)
        if nid:
            node: Mapping[str, Any] | None = st["facts"].get(nid) or st["intents"].get(nid)
            if node is None or node["problem_id"] != pid:
                return _err("unknown_ref", f"本题没有 {nid}")
            keep = ("id", "title", "summary", "claim_type", "premises", "risk", "check", "done")
            out = {k: node[k] for k in keep if k in node}
            out["level"] = lv.get(nid)
            if a.get("layer") == "evidence":
                out["grounds"] = [
                    {"id": g, "class": st["artifacts"][g]["class"], "size": st["artifacts"][g]["size"]}
                    for g in node.get("grounds", [])
                ]
                if node.get("body_ref"):
                    out["body_ref"] = node["body_ref"]
            return out
        lst = a.string("list", "frontier")
        lists = ("frontier", "all", "hints", "budget", *(carry.LEDGER_LISTS if "checkpoint" in self.s.tools else ()))
        if lst not in lists:
            raise BadBody(f"list 只取 {'|'.join(lists)}")
        if lst in carry.LEDGER_LISTS:
            return self._ledger(lst, a)
        if lst == "budget":
            return dict(self.reader.budget(pid))
        if lst == "hints":
            return {
                "hints": [
                    {"id": h["id"], "text": h["text"]}
                    for h in st["hints"].values()
                    if h["problem_id"] == pid and not h.get("closed")
                ]
            }
        nodes = [n for c in ("facts", "intents") for n in st[c].values() if n["problem_id"] == pid]
        nodes.sort(key=lambda n: int(n["id"][2:]))  # id 带 seq，按创建顺序
        items = [{"id": n["id"], "title": n["title"], "level": lv.get(n["id"])} for n in nodes]
        if lst == "frontier":
            items = [x for x in items if x["level"] not in ("E3", "X")]
        return {"list": lst, "items": items}

    _TOOLS = {
        "exec": _exec,
        "submit": _submit,
        "show": _show,
        "request_access": _request_access,
        "deliver": _deliver,
        "review": _review,
        "jobs": _jobs,
        "env": _env,
        "ask_human": _ask_human,
        "plan": _plan,
        "spawn": _spawn,
        "writeback": _writeback,
        "checkpoint": _checkpoint,
        "kb_search": _kb_search,
        "kb_read": _kb_read,
        "intake": tunshi.intake,
        "fetch": tunshi.fetch,
        "check": tunshi.check,
    }


def tool_schemas(
    tools: tuple[Any, ...], order: tuple[str, ...] | None = None, task_env: bool = False, pooled: bool = False
) -> list[dict[str, Any]]:
    """MCP tools/list 的条目。参数 Schema 由工具定义强制（3.4.4）。
    order：工具面的顺序；会话给的是它这道题锁定的那一版功法的 H3（FJ6），不给就用此刻的功法。
    task_env：任务级环境上的会话（做完模型）：exec 换成到时转后台的那一种，show 的区间放宽；别的会话逐字不变。
    pooled：多题并行时领头的会话（ToolHost.pooled）：spawn 换成交件的那一种（objects、钱由系统分）；别的逐字不变。
    r11 里领头的照着旧的 spawn 说明（item、usd、minutes）交了五次，五次格式错。"""
    s = {
        "exec": {
            "description": "在执行容器里运行一条命令。返回 ArtifactId、退出码与回显；回显超过 8 KB 只给头尾，"
            "全文用 show 按区间读。这是取得可采信证据的唯一途径。",
            "inputSchema": {
                "type": "object",
                "required": ["cmd"],
                "additionalProperties": False,
                "properties": {"cmd": {"type": "string"}, "timeout_s": {"type": "integer"}, "cwd": {"type": "string"}},
            },
        },
        "submit": {
            "description": "把论断、Intent、候选提交给图服务。逐条返回 id 或拒绝码；被拒的在本会话内改正后重交。"
            "后一条可用前一条的 tmp_id 指代它。final 声明本任务的结局。",
            "inputSchema": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "ops": {"type": "array", "items": {"type": "object", "required": ["op"]}},
                    "final": {
                        "type": "object",
                        "required": ["outcome"],
                        "properties": {
                            "outcome": {"enum": list(FINAL_OUTCOMES)},
                            "excluded_paths": {"type": "array", "items": {"type": "string"}},
                            "suggestions": {"type": "array", "items": {"type": "string"}},
                        },
                    },
                },
            },
        },
        "show": {
            "description": "只读：按 id 看节点（layer=summary|evidence），列清单（list=frontier|all|hints|budget），"
            "或按区间读 Artifact 正文（artifact + range）。",
            "inputSchema": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "id": {"type": "string"},
                    "layer": {"enum": ["summary", "evidence"]},
                    "list": {"enum": ["frontier", "all", "hints", "budget"]},
                    "artifact": {"type": "string"},
                    "range": {"type": "array", "items": {"type": "integer"}, "minItems": 2, "maxItems": 2},
                },
            },
        },
    }
    s["request_access"] = {
        "description": "需要访问授权范围之外的外部地址时用它申请，写明为什么需要。"
        "返回 granted（已开通，可以直接连）、pending（等人批，先做别的；批下来后 exec 的返回里会带 access）、"
        "denied（人拒了，本任务里不能再申请这个地址）或 unavailable（在授权范围里，但本任务里开不了：detail 写着原因"
        "和要人做什么）。连不上一个地址时先申请，不要猜别的地址或换端口重试。",
        "inputSchema": {
            "type": "object",
            "required": ["target", "why"],
            "additionalProperties": False,
            "properties": {
                "target": {"type": "string", "description": "host:port，端口必须写明"},
                "why": {"type": "string"},
            },
        },
    }
    ref_list = {"type": "array", "items": {"type": "string"}, "description": "执行留档或材料的编号，形如 a_123"}
    s["deliver"] = {
        "description": "交付（开放道）：交出答案，附上支撑它的执行留档编号、自检结果、没验证的部分。"
        "做完了 outcome=answered；只做完一部分 partial；做不下去 blocked，并在 needs 里写需要人提供什么。"
        "refs 只填 exec 返回的 artifact 编号或题目材料的编号（主张另可填 kb_read 返回的资料编号，自检不行）；"
        "没有依据的主张 refs 留空。",
        "inputSchema": {
            "type": "object",
            "required": ["outcome"],
            "additionalProperties": False,
            "properties": {
                "outcome": {"enum": ["answered", "partial", "blocked"]},
                "answer": {"type": "string", "description": "答案正文；长的写进工作区文件，用 answer_path"},
                "answer_path": {"type": "string", "description": "工作区里的答案文件（相对 /workspace）"},
                "claims": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "required": ["text"],
                        "additionalProperties": False,
                        "properties": {"text": {"type": "string"}, "refs": ref_list},
                    },
                },
                "self_check": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "required": ["what", "result"],
                        "additionalProperties": False,
                        "properties": {
                            "what": {"type": "string", "description": "查了什么、怎么查的"},
                            "result": {"enum": ["pass", "fail", "skipped"]},
                            "refs": ref_list,
                            "item": {"type": "string", "description": "对应题目里必做自检项的编号（c1、c2…）"},
                        },
                    },
                },
                "unverified": {"type": "array", "items": {"type": "string"}},
                "needs": {"type": "array", "items": {"type": "string"}},
            },
        },
    }
    s["review"] = {
        "description": "交回复核读数（开放道的复核会话）：交付的每条主张核一次（claim 是主张的序号，从 0 起），"
        "verdict 取 supported（引用确实支撑）、unsupported（引用与主张不符）、unclear（看不出）；"
        "自检能重跑的重跑（check 是自检的序号，从 0 起），重跑了 refs 必须填这次 exec 的留档编号，跑不了写 not_rerun。"
        "读数不改变任务的状态，只给看结果的人参考。",
        "inputSchema": {
            "type": "object",
            "required": ["claims", "summary"],
            "additionalProperties": False,
            "properties": {
                "claims": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "required": ["claim", "verdict", "note"],
                        "additionalProperties": False,
                        "properties": {
                            "claim": {"type": "integer", "minimum": 0},
                            "verdict": {"enum": ["supported", "unsupported", "unclear"]},
                            "note": {"type": "string", "description": "你看到了什么，一两句话"},
                            "refs": ref_list,
                        },
                    },
                },
                "reruns": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "required": ["check", "result"],
                        "additionalProperties": False,
                        "properties": {
                            "check": {"type": "integer", "minimum": 0},
                            "result": {"enum": ["pass", "fail", "not_rerun"]},
                            "note": {"type": "string"},
                            "refs": ref_list,
                        },
                    },
                },
                "counterexamples": {"type": "array", "items": {"type": "string"}},
                "summary": {"type": "string", "description": "依据整体怎样，一两句话；不打分"},
            },
        },
    }
    s["kb_search"] = {
        "description": "查人导入的资料（手册、说明、笔记）。返回段落编号、资料名、位置、开头约 200 字与得分；"
        f"k 缺省 8、至多 {KB_K_MAX}。本会话至多 {KB_SEARCH_MAX} 次。",
        "inputSchema": {
            "type": "object",
            "required": ["query"],
            "additionalProperties": False,
            "properties": {"query": {"type": "string"}, "k": {"type": "integer", "minimum": 1, "maximum": KB_K_MAX}},
        },
    }
    s["kb_read"] = {
        "description": "读一段资料的全文，并把它登记为本任务的一条资料引用，返回 artifact 编号。"
        f"资料是人给的说法，不是这次任务里验证过的事实。本会话至多 {KB_READ_MAX} 次。",
        "inputSchema": {
            "type": "object",
            "required": ["chunk"],
            "additionalProperties": False,
            "properties": {"chunk": {"type": "string", "description": "kb_search 返回的段落编号，形如 k_…"}},
        },
    }
    s["intake"] = {
        "description": "方案分析会话：取这道题的简报（立项单、材料在工作区里的位置、追问、预算、各档位的模型）。"
        "不收参数。",
        "inputSchema": {"type": "object", "additionalProperties": False, "properties": {}},
    }
    s["fetch"] = {
        "description": "方案分析会话：抓取立项单里登记的一个地址类来源。只给来源编号；抓哪个地址由宿主按立项单定。"
        "没有授权时发出访问申请并返回 pending；抓到后返回工作区里的文件位置与执行留档的编号。",
        "inputSchema": {
            "type": "object",
            "required": ["source"],
            "additionalProperties": False,
            "properties": {"source": {"type": "integer", "minimum": 1}},
        },
    }
    s["check"] = {
        "description": "方案分析会话：检查工作区里的一份结构化产物（Schema、摘要、凭据），"
        "通过后登记并返回 artifact 编号。",
        "inputSchema": {
            "type": "object",
            "required": ["name", "path"],
            "additionalProperties": False,
            "properties": {"name": {"type": "string"}, "path": {"type": "string"}},
        },
    }
    if task_env:
        s.update(_TASK_TOOLS)
    if "checkpoint" in tools:  # 接续开着（焚决 24 第 5.5 节）：show 多两种列法；关着时一字不变
        show: dict[str, Any] = dict(s["show"])
        props: dict[str, Any] = show["inputSchema"]["properties"]
        s["show"] = {
            "description": show["description"]
            + "list=activity 是操作清单（每条命令一行，range 按序号翻），list=notes 是进度账；都可以加 item。",
            "inputSchema": {
                **show["inputSchema"],
                "properties": {
                    **props,
                    "list": {"enum": [*props["list"]["enum"], *carry.LEDGER_LISTS]},
                    "item": {"type": "string"},
                },
            },
        }
    if pooled and "spawn" in tools:
        s["spawn"] = _POOL_SPAWN
    if order is None:
        order = tool_order(current())
    return [{"name": n, **s[n]} for n in order if n in tools]


# 多题并行时领头的 spawn（焚决 26 QY6 第二版、27 第 7 节）：交件、等、看清单三用；钱由系统从钱池里分
_POOL_SPAWN: dict[str, Any] = {
    "description": "子任务（多题并行）：把题里互相独立的几件一次全交出去（有几件交几件），每件一个子任务，"
    "各自的上下文，同时做；同时在做的个数有上限，多出来的排队，做完一个系统就开下一个。"
    "交件给 objects：每件 name（简短、能认出是哪一件；同名再交就是让它深做那一件）与 brief（一段交代：要做到什么、"
    "已经知道什么、前一次做到哪）。钱不用给：系统从题的钱池里给每件分一份，头一轮一小份，同名再交的一大份。"
    f"只带 wait_s 就等到有子任务结束或到时（至多 {POOL_WAIT_MAX} 秒）；什么都不带就是看清单。"
    "子任务做完把结果写回（状态、一句话、留档编号），下一次工具返回里告诉你。子任务不交付；"
    "有子任务在做时你先不能交付（到收尾线除外）。",
    "inputSchema": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "objects": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": ["name", "brief"],
                    "additionalProperties": False,
                    "properties": {
                        "name": {"type": "string", "description": f"一行，至多 {POOL_NAME_MAX} 字"},
                        "brief": {"type": "string", "description": "交代"},
                    },
                },
            },
            "wait_s": {
                "type": "integer",
                "minimum": 1,
                "maximum": POOL_WAIT_MAX,
                "description": "交完接着等，或只等：等到有子任务结束，至多这么多秒",
            },
        },
    },
}


# 任务级环境上的会话的工具形状（执行模型重做 17 §6.5、§6.6、§4.5；功法 h3.base@3）
_TASK_TOOLS: dict[str, dict[str, Any]] = {
    "exec": {
        "description": f"在执行环境里运行一条命令（/workspace 是你的工作区）。缺省等 {WAIT_S} 秒，wait_s 可以要到 "
        f"{WAIT_MAX_S} 秒；到时不会被杀，转到后台接着跑，返回任务号（job）与到此刻的输出。要跑很久的直接 "
        "background=true。跑完了的返回 artifact（形如 a_123），这是这次执行的留档编号，只有它能当证据；"
        "转到后台时没有 artifact，读到的输出不能当证据。回显超过 32 KB 只给头尾，全文用 show 按区间读。",
        "inputSchema": {
            "type": "object",
            "required": ["cmd"],
            "additionalProperties": False,
            "properties": {
                "cmd": {"type": "string"},
                "wait_s": {"type": "integer", "minimum": 1, "maximum": WAIT_MAX_S},
                "background": {"type": "boolean"},
                "cwd": {"type": "string"},
            },
        },
    },
    "jobs": {
        "description": "后台任务：list 列出全部；tail 看一个任务到此刻的输出尾部；wait 等它至多 wait_s 秒再看；"
        "stop 停掉它。跑完了的有 artifact（留档编号），能当证据；还在跑的读到的只是尾部，不能当证据。"
        "后台任务跑完时，下一次任意工具的返回里会带 notices 告诉你。",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "action": {"enum": ["list", "tail", "wait", "stop"]},
                "job": {"type": "string", "description": "任务号，形如 j_3"},
                "wait_s": {"type": "integer", "minimum": 1, "maximum": WAIT_MAX_S},
            },
        },
    },
    "env": {
        "description": "执行环境：status 看现状（镜像、装过什么、后台任务、能访问哪里、资源上限、休眠与重建过几次）；"
        "rebuild 从镜像重建（环境被弄坏了时用：工作区原样挂回，pip 装的还在，系统包要重装）。",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {"action": {"enum": ["status", "rebuild"]}},
        },
    },
    "ask_human": {
        "description": "卡住了、缺的东西只有人能给时用：写清要人回答什么、试过什么、需要人提供什么。它不是交付，"
        "任务不会结束。wait=false（缺省）：问了之后接着做别的；wait=true：没有别的可做了，停下等人答复"
        "（要写 needs）。人的答复会在指导里出现。",
        "inputSchema": {
            "type": "object",
            "required": ["question"],
            "additionalProperties": False,
            "properties": {
                "question": {"type": "string"},
                "tried": {"type": "array", "items": {"type": "string"}},
                "needs": {"type": "array", "items": {"type": "string"}},
                "wait": {"type": "boolean"},
            },
        },
    },
    "plan": {
        "description": "计划：一项一个子问题，状态 todo（没开始）、doing（在做）、done（已完成）、stuck（卡住），"
        "后面一句话（note，做到哪了或卡在哪，至多 200 字），有留档编号的写进 refs。不带 items 就是看当前的计划。"
        "items 里不带 id 的是新项（title、state 必给，编号由系统给），带 id 的改那一项（给了哪几样改哪几样）。"
        "没有删除：不做了的项标 done 或 stuck 并写一句。人从进度板上看的就是它；它不是交付。",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "items": {
                    "type": "array",
                    "minItems": 1,
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "id": {"type": "integer", "description": "已有的项的编号；新项不填"},
                            "title": {"type": "string"},
                            "state": {"enum": ["todo", "doing", "done", "stuck"]},
                            "note": {"type": "string"},
                            "refs": {"type": "array", "items": {"type": "string"}},
                        },
                    },
                }
            },
        },
    },
    "spawn": {
        "description": "子任务：把计划里的一项交给一个子任务，各自的上下文、各自的钱，同时做。"
        "交一项给 item（计划里的编号）、brief（一段交代：这一项要做到什么、已经知道什么、"
        "交给外部判定前怎么在本地核对）、usd（分给它多少美元，从这次会话的预留里扣，没花完的做完后回来），"
        "可选 minutes（给它多少分钟，到 90% 叫它收尾写回；不给就跟任务的时限走，"
        "先广后深开着时按第一遍每项的那一份给）。子任务做完把结果写回那一项（状态、一句话、留档编号），"
        "下一次工具返回里告诉你。只带 wait_s 就等到有子任务结束或到时；什么都不带就是看清单。"
        "子任务不交付；同一项同时只交给一个；有子任务还没写回时先不能交付（到收尾线除外）。",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "item": {"type": "integer", "description": "计划里的编号"},
                "brief": {"type": "string", "description": "交代，至多 600 字"},
                "usd": {"type": "number", "description": "分给它的钱（美元）"},
                "minutes": {"type": "number", "description": "给它的时间（分钟）；不给就跟任务的时限走"},
                "wait_s": {"type": "integer", "description": "等到有子任务结束，至多这么多秒"},
            },
        },
    },
    "writeback": {
        "description": "写回交给你的那一项（你是子任务）：state 取 done（做出来了）或 stuck（做不下去），"
        "note 一句话写结论或卡在哪（至多 200 字），refs 写支撑它的留档编号。写回了这个子任务就结束；主循环会看到。",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["state", "note"],
            "properties": {
                "state": {"enum": ["done", "stuck"]},
                "note": {"type": "string"},
                "refs": {"type": "array", "items": {"type": "string"}},
            },
        },
    },
    "checkpoint": {
        "description": "进度账：随时记一小笔，系统换窗口、会话重起都靠它接上。做完或放下一个事项时记"
        "（item 是事项的短名，同一件事一直用同一个名字；state 取 done 或 dropped）；确认了要紧的事实时记；"
        "系统说上下文长了时记。只写新增的：confirmed 每条是 fact 加支撑它的留档编号 refs（核不过的记成未核实）；"
        "ruled_out 是排除的路与原因；constraints 是运行中才知道、之后必须守的限制；"
        "in_flight、next、open 是在途的事、下一步、没解决的疑问（写了就整栏替换）。每条一句话。",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "item": {"type": "string"},
                "state": {"enum": ["doing", "done", "dropped"]},
                "confirmed": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["fact"],
                        "properties": {
                            "fact": {"type": "string"},
                            "refs": {"type": "array", "items": {"type": "string"}},
                        },
                    },
                },
                "ruled_out": {"type": "array", "items": {"type": "string"}},
                "constraints": {"type": "array", "items": {"type": "string"}},
                "in_flight": {"type": "array", "items": {"type": "string"}},
                "next": {"type": "array", "items": {"type": "string"}},
                "open": {"type": "array", "items": {"type": "string"}},
            },
        },
    },
}


def solve_reach(lease: Mapping[str, Any] | None, problem: Mapping[str, Any] | None = None) -> tuple[str, bool]:
    """不服务于 Intent 的会话编译授权时的（风险上限，标 r2 的规则编不编）。
    bootstrap 取 r0；开放道的 solve 取 r1——它碰得到的规则只有人在扩权卡上批过的（开题零出站），r2 仍要逐次批准，
    solve 不编入（open-lane §3.2、§9）。复核会话（verify）与求解会话同一个上限：重跑自检要碰得到求解时用过的
    那些规则，碰不到更多。
    做完模型的题（带 exec_model，体质修炼 006-9）：批了就开。授权范围里没撤销的规则都出自人——题面里写明的、
    扩权卡上批的、人登记的只读白名单命中的——一律编入，风险标注只作记录。
    problem 不给即照旧：调用方在 AdapterConfig.approved_open 关着时不给（执行环境还连不上任意目标）。
    班次模型开放道求解会话的上限与内核同一个数（OPEN_SHIFT_CEILING）：内核开题时拒高于它的规则（体质修炼 007）。"""
    if lease is None or lease.get("kind") not in ("solve", "verify"):
        return "r0", False
    if problem is not None and problem.get("exec_model") == "continuous":
        return "r2", True
    return OPEN_SHIFT_CEILING, False


def _same(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
    return (a["resource"], a["pattern"], sorted(a["actions"])) == (b["resource"], b["pattern"], sorted(b["actions"]))


def as_text(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True)


def tool_order(gf: View) -> tuple[str, ...]:
    """一版功法的工具面顺序（H3：基础工具面，接资料库的两样，再接这一版功法在 H3 上另外绑的工具）。"""
    base = (*gf.params("H3", "h3.base")["order"], *gf.params("H3", "h3.kb")["tools"])
    more = [t for f in gf.active("H3") if f["id"] not in ("h3.base", "h3.kb") for t in f["params"].get("tools", [])]
    return (*base, *(t for t in more if t not in base))
