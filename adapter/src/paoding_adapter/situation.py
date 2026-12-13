"""求解会话的处境（执行模型重做 17 §5.2、§5.3；功法 h1.solo@3）：告知与执行同源。

处境里的每一个数不写死在提示词里：会话运行器开会话时把系统实际执行时读的那同一个值交给 `Situation`，
由它渲染成提示词里“你的处境”那一节，以及原地续接时的那句续接词。值的来源：

| 处境里的 | 取自 |
| --- | --- |
| 钱 | 题的预算视图（上限、已花）；求解租约的预留与它名下的计量；收尾线 `AdapterConfig.soft_line`（哮天犬比的是预留） |
| 时间 | 题的墙钟上限与这一轮用掉的（内核的 `wall_used_ms`，等人的时候不算）；外部时限 |
| 执行环境 | 任务级环境 `ensure` 的返回：镜像、核数与内存（宿主不够取了一半的照实写） |
| 装包 | 执行层的 `system_packages`、虚拟环境的位置（`VENV`，与执行层的那一个由测试对齐） |
| 网络 | 编给环境的规格：档位、放行的地址、包源表；有没有 `request_access` |
| 命令 | 执行层的 `WAIT_S`、`WAIT_MAX_S` |
| 你自己的一次请求 | 会话运行器的停滞门槛 `AdapterConfig.stall_s` |
| 连续失败几次换路 | `FAIL_STREAK`，与工具返回里那句机械提醒同一个数 |
| 有没有人值守 | 开题时的 `prefs.unattended`（体质修炼 013）：内核据它拒要等的求助 |

钱和时间会变：用掉的越过 50%、75%、90% 时，工具宿主在下一次工具返回里带一行（`crossed`），不是每次都带。钱按这次会话
的预留算（与收尾线同一个分母），时间按题的墙钟上限算。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .autopilot import FAN_MIN
from .autopilot import Params as AutoParams

VENV = "/workspace/.venv"  # pip 装的落在哪（执行层 taskenv.VENV；它不在执行层的契约里，这里抄一份，测试对齐）
FAIL_STREAK = 3  # 同一签名连续失败到这么多次提醒换路（与网页过程页 story.ts 的 FAIL_STREAK 同一个数）
IDLE_ROUNDS = 3  # 连续这么多次续接都是空转（一上来就停）：续接词换成三选一
MARKS = (50, 75, 90)  # 余量越过这几条线时在工具返回里说一句
TIER_WORDS = {
    "declared": "只有授权范围里写明的地址",
    "packages": "授权范围里写明的地址，加上系统包与 Python 包的源",
}


# 钱的速率至少要花到预留的 1/MONEY_RATE_MIN 才拿来估还能撑多久（开局几次请求的速率不算数）
MONEY_RATE_MIN = 20


def money(usd_milli: int) -> str:
    return f"{usd_milli / 1000:.2f} 美元"


def duration(s: float) -> str:
    s = max(0, int(s))
    if s < 60:
        return f"{s} 秒"
    if s < 3600:
        return f"{s // 60} 分钟"
    h, m = divmod(s // 60, 60)
    return f"{h} 小时" + (f" {m} 分钟" if m else "")


def mem(mb: int) -> str:
    return f"{mb // 1024} GB" if mb % 1024 == 0 else f"{mb} MB"


@dataclass
class Situation:
    """一个求解会话开起时的处境。字段都是执行路径上实际读的那个值（见模块说明的表）。"""

    usd_cap: int  # 题的金额上限（毫美元）
    usd_spent: int  # 题已花的（毫美元）
    reserve: int  # 这个求解租约的预留（毫美元）：哮天犬的收尾线按它算
    soft_line: float  # 收尾线：花到预留、墙钟到上限的这个比例时系统叫会话收尾（哮天犬）
    wall_cap_s: int  # 题的墙钟上限（秒）
    wall_used_s: float  # 这一轮用掉的墙钟（秒；等人的时候不算）
    image: str  # 执行环境的镜像
    cpu: float
    mem_mb: int
    halved: tuple[str, ...]  # 宿主不够、取了一半的几项（cpu、mem）
    system_packages: bool  # 系统包能不能装（执行层以管理员身份加七项能力跑命令）
    venv: str  # pip 装的落在哪
    tier: str  # 出站档位
    allowed: tuple[str, ...]  # 已经可以访问的地址（编给环境的规格里放行的）
    packages: tuple[str, ...]  # 包源表（档位是 packages 时才放行）
    can_request: bool  # 有没有 request_access
    wait_s: int  # exec 缺省等多久
    wait_max_s: int  # 至多可以要求等多久
    stall_s: float  # 一次请求多久没有任何输出会被中断并续接
    lease_spent: int = 0  # 这个租约已花的（毫美元）
    tokens_cap: int | None = None  # 题的 token 上限（开题时设了才有）
    tokens_spent: int = 0
    deadline_left_s: float | None = None  # 外部时限还剩多久（有外部时限的题才有）
    base_note: str = ""  # 镜像的一句话清单（组装配置里按基础规格名登记的）
    plan_tool: bool = False  # 有没有 plan 工具（h3.base@4 起）：有就说“计划”，没有（开在旧功法下的题）照旧说 PLAN.md
    plan_open: int | None = None  # 计划里没完成的项数（列过计划才有，19 YH7）
    plan_stuck: int = 0  # 其中卡住的
    # 子任务（体质修炼 011，17 §8.5）：主循环交给这个会话的那一项。没有即主循环
    sub_item: int | None = None
    sub_title: str = ""
    sub_wall_s: int | None = None  # 主循环给的时限（秒，从领租约起算）；没给就跟任务的时限走
    sub_used_s: float = 0.0  # 从领租约起用掉的（秒）
    spawn_tool: bool = False  # 主循环有没有 spawn（h3.base@5 起）：有就在处境里说一句怎么分
    unattended: bool = False  # 开题时标了无人值守（prefs.unattended，体质修炼 013）：没有人会答求助
    # 先广后深（h2.sinan@4 的 broad_first，19 YH5）：开着时是那几个参数（pass_share、item_min_s、item_cap_s），
    # 关着（缺省）或开在旧功法下的题 None。只给主循环
    broad_first: dict[str, Any] | None = None
    plan_todo: int = 0  # 计划里没开始、也没交给子任务的项数（先广后深第一遍按它均分）
    # 自动分派与轮转（h2.sinan@5 的 broad_first.auto，焚决 20 BJ1–BJ3）：开着时是那几个参数，关着 None。只给主循环
    autopilot: AutoParams | None = None
    # 按题限时（h2.sinan@6 的 broad_first.serial，焚决 25）：开着时是 broad_first 那几个参数（pass_share、item_min_s、
    # item_cap_s），关着（缺省）None。只给主循环；不进处境的文字，只在工具返回里到线时说一句
    focus_box: dict[str, Any] | None = None
    # 多题并行（h2.sinan@7 的 parallel，焚决 26 QY6）：开着时是那几个参数（max、lead_milli、share_cap），关着 None。
    # 只给主循环（领头的）；子任务看 sub_pooled
    parallel: dict[str, Any] | None = None
    sub_pooled: bool = False  # 这个子任务的钱是从题的钱池里分的（体质修炼 015），不是主循环的预留里分的
    # 钱池子任务（h2.sinan@8 的 parallel.wrap_at）：花到这一份的这个比例时工具返回里叫它先写回；0 不叫
    sub_wrap_at: float = 0.0

    # ---------- 渲染 ----------

    def lines(self) -> list[str]:
        if self.sub_item is not None:
            return self._sub_lines() + self._env_lines()
        soft = round(self.soft_line * 100)
        left = self.usd_cap - self.usd_spent
        out = [
            "- 轮数：没有上限。",
            f"- 钱：这个任务一共 {money(self.usd_cap)}，已用 {money(self.usd_spent)}，还剩 {money(left)}。"
            f"这次会话从里面预留了 {money(self.reserve)}，用到预留的 {soft}% 时系统会叫你收尾交付。"
            + ("这一份只够安排与收尾，题里的钱留在钱池里给子任务。" if self.parallel else ""),
        ]
        if self.tokens_cap is not None:
            out.append(
                f"- token：这个任务一共 {self.tokens_cap}，已用 {self.tokens_spent}，"
                f"还剩 {self.tokens_cap - self.tokens_spent}。"
            )
        deadline = f"外部时限还剩 {duration(self.deadline_left_s)}。" if self.deadline_left_s is not None else ""
        out.append(
            f"- 时间：任务时限还剩 {duration(self.wall_cap_s - self.wall_used_s)}（等你答复的时候不算）。"
            f"{deadline}到 {soft}% 时系统会叫你收尾交付。"
        )
        if self.plan_open is not None:
            out.append(f"- 计划：{plan_pace(self.plan_open, self.plan_stuck, self.time_to_close_s())}")
        if self.unattended:
            out.append(
                "- 无人值守：这个任务没有人会答复求助，要等的求助会被拒。不要停下等人；缺的东西换一条路，"
                "实在拿不到，到收尾线时在交付里写明缺什么。"
            )
        if self.spawn_tool and self.parallel is not None:
            out.append(f"- 多题并行：{self.parallel_line()}")
        elif self.spawn_tool and self.autopilot is not None:
            out.append(f"- 自动分派：{self.autopilot_line()}")
        elif self.spawn_tool:
            out.append(
                "- 子任务：计划里互相独立的项可以用 spawn 交给子任务，各自的上下文、各自的钱（从这次会话的预留里分），"
                "同时做。子任务做完会把结果写回那一项，下一次工具返回里告诉你；只有你能交付。"
            )
        if self.spawn_tool and self.broad_first and self.autopilot is None:
            out.append(f"- 先广后深：{self.first_pass_line()}")
        out.append(
            "- 交付：做完了就交（answered）。部分完成（partial）与受阻（blocked）要等钱或时间用到 "
            f"{soft}%、系统叫你收尾之后才收，在那之前交会被退回，接着做；"
            + (
                "没有人能给你缺的东西，换路接着做。"
                if self.unattended
                else "缺人给的东西先用 ask_human，人答复说给不了之后，受阻可以当场交。"
            )
            + (
                "有子任务在做时哪一种都先不收（钱池还分得出钱时，等着派的也算）：用 spawn 的 wait_s 等它们写回。"
                if self.spawn_tool and self.parallel is not None
                else "有子任务还没写回时，到收尾线之前哪一种都先不收：用 spawn 的 wait_s 等它们写回。"
                if self.spawn_tool
                else ""
            )
            + (
                "计划里还有系统能再交给子任务的项时，到收尾线之前也一样不收（做完了也不收）：等它们做完或试满次数。"
                if self.spawn_tool and self.autopilot is not None
                else ""
            )
        )
        return out + self._env_lines()

    def parallel_line(self) -> str:
        """多题并行（焚决 26 QY6）时对领头的说的那一句：怎么交、钱怎么分、怎么等、什么时候交付。第二版（probe 大于
        0，焚决 27 第 7 节）换一句：一次全交、头一轮探路小份、有进展的同名再交才给大份。

        “同时至多开 max 个”以前单独成句，领头的读成“一次交 max 件”：r11、r12 两场开头都只交了 4 件（六道题），
        r12 里最容易的 mrsa 到急停的第 9 分钟还没交出去，没交的件只能等领头的再交或自己去做（根因报告毛病 7：
        领头一步里混做几道题）。现在明说件多也一次全交，多出来的排队，做完一个开下一个（司南本来就这样派），
        并请它把最快能做完的排在前面（司南按交的次序开）。"""
        p = self.parallel or {}
        if p.get("probe"):
            return (
                "题里互相独立的几件（例如几道子题），开头就用 spawn 一次全交出去：objects 给每一件的 name"
                "（简短、能认出是哪一件）与 brief（一段交代：要做到什么、你已经知道什么）。"
                f"头一轮每件只分一小份钱（至多 {money(int(p['probe']))}）探路：做得出的就做完了，做不完的会写回做到哪。"
                "写回说有进展、下一步清楚的，同名再交一次深做（brief 里写上前一次做到哪、下一步试什么），"
                f"系统再分一大份（至多 {money(int(p.get('share_cap', 300)))}）；写回说卡住、又没有新路的别再交。"
                f"有几件就交几件，多于 {p.get('max', 4)} 件也一次全交：系统同时开至多 {p.get('max', 4)} 个子任务、"
                "一件一个，做完一个就接着开下一个；排在前面的先开，把看起来最快能做完的放前面。"
                "你自己不去做这些件，也别碰它们的环境。"
                "交出去以后用 spawn 只带 wait_s 等（一次至多 4 分钟），做完的会在工具返回里告诉你。"
                "钱池分不出一份时系统就不再开新的。都回来了（或钱不够再开）就交付，把各件的结论并进答案。"
            )
        return (
            "题里互相独立的几件（例如几道子题），用 spawn 一次交出去：objects 给每一件的 name（简短、能认出是哪一件）"
            "与 brief（一段交代：要做到什么、你已经知道什么）。系统从题的钱池里给每件分一份钱，"
            f"有几件就交几件，多于 {p.get('max', 4)} 件也一次全交：系统同时开至多 {p.get('max', 4)} 个子任务、"
            "一件一个，做完一个就接着开下一个；排在前面的先开，把看起来最快能做完的放前面。"
            "你自己不去做这些件，也别碰它们的环境。"
            "交出去以后用 spawn 带 wait_s 等，做完的会在工具返回里告诉你（写回的状态与一句话）。"
            "没做出来、写回里说有进展的可以同名再交一次（brief 里写上前一次做到哪），系统再分一份；"
            "确定做不出来的就别再交。钱池分不出一份时系统就不再开新的。"
            "都回来了（或钱不够再开）就交付，把各件的结论并进答案。"
        )

    def _sub_lines(self) -> list[str]:
        """子任务的处境（体质修炼 011）：钱是主循环分给它的那一份，时间是给它的时限（没给就跟任务的时限走），
        做完写回、不交付。钱池的子任务（体质修炼 015）的钱是系统从题的钱池里分的。"""
        soft = round(self.soft_line * 100)
        whose = "系统从题的钱池里分给这个子任务" if self.sub_pooled else "主循环分给这个子任务"
        wrap = (
            f"用到 {round(self.sub_wrap_at * 100)}% 时系统会叫你先写回（做到哪写到哪），"
            if self.sub_pooled and self.sub_wrap_at > 0
            else ""
        )
        out = [
            "- 轮数：没有上限。",
            f"- 钱：{whose} {money(self.reserve)}（就是这次会话的预留），"
            f"{wrap}用到 {soft}% 时系统会叫你收尾写回。整个任务还剩 {money(self.usd_cap - self.usd_spent)}。",
        ]
        task_left = duration(self.wall_cap_s - self.wall_used_s)
        if self.sub_wall_s is not None:
            out.append(
                f"- 时间：给这个子任务 {duration(self.sub_wall_s)}，"
                f"还剩 {duration(self.sub_wall_s - self.sub_used_s)}；"
                f"到 {soft}% 时系统会叫你收尾写回。任务时限还剩 {task_left}。"
            )
        else:
            out.append(f"- 时间：跟任务的时限走，任务时限还剩 {task_left}；到 {soft}% 时系统会叫你收尾写回。")
        out.append(
            "- 写回：做出来了用 writeback 把这一项标 done，写一句结论与留档编号；做不下去标 stuck，写清做到哪、"
            "卡在哪、缺什么。你不交付、不求助、不再分子任务：主循环看你的写回决定下一步。"
        )
        return out

    def _env_lines(self) -> list[str]:
        out: list[str] = []
        halved = "（这台机器不够，按一半给的）" if self.halved else ""
        note = f"{self.base_note}；" if self.base_note else ""
        shared = (
            f"与主循环和别的子任务共用；你的工作目录是 /workspace/sub/{self.sub_item}（exec 缺省在这里跑），"
            "别动别人的目录。"
            if self.sub_item is not None
            else ""
        )
        out.append(
            "- 执行环境：一个任务一个，活到任务结束。换会话不换环境，/workspace 里的文件和装过的包都在。"
            f"{shared}镜像 {self.image}（{note}全表用 env 看）。{self.cpu:g} 核，内存 {mem(self.mem_mb)}{halved}。"
        )
        if self.system_packages:
            out.append(
                f"- 装包：可以。pip 直接装，装在 {self.venv}，环境重建后还在。系统包用 apt-get，环境重建后要重装；"
                "重建过系统会告诉你。"
            )
        else:
            out.append(f"- 装包：pip 可以，装在 {self.venv}，环境重建后还在。系统包装不了（这个部署关掉了）。")
        reach = "、".join(self.allowed) or "（没有）"
        ask = (
            "别的地址用 request_access 申请，不限次数；申请后先做别的，批下来会在下一次工具返回里告诉你。"
            if self.can_request
            else "别的地址连不上。"
        )
        src = f"包源：{'、'.join(self.packages)}。" if self.tier == "packages" and self.packages else ""
        out.append(f"- 网络：{TIER_WORDS.get(self.tier, self.tier)}。已经可以访问：{reach}。{src}{ask}")
        out.append(
            f"- 命令：exec 缺省等 {self.wait_s} 秒，可以要求等到 {self.wait_max_s} 秒；到时不会被杀，"
            "会转到后台接着跑，并告诉你任务号。要跑很久的直接放后台。跑完了系统会在下一次工具返回里通知你。"
        )
        out.append(
            f"- 你自己的一次请求：超过 {duration(self.stall_s)}没有任何输出会被中断并续接（上下文都在，接着做）。"
            "要想很久的事，分几步想，中间写下来。"
        )
        return out

    def first_pass(self, todo: int) -> tuple[int, int] | None:
        """先广后深的第一遍（19 YH5）：todo 项每项给多少秒、多少毫美元。时间取离收尾的 pass_share 按项数均分，
        夹在 [item_min_s, item_cap_s] 里、不超过离收尾的时间；钱取这次会话预留没花的 pass_share 按项数均分。
        没开、没有要分的项，或者离收尾已经不到一分钟（内核要子任务的时限至少 60 秒）：None。"""
        bf = self.broad_first
        if not bf or todo <= 0:
            return None
        ttc = self.time_to_close_s()
        share = float(bf["pass_share"])
        secs = min(max(ttc * share / todo, float(bf["item_min_s"])), float(bf["item_cap_s"]), ttc)
        if secs < 60:
            return None
        return int(secs), int(max(0, self.reserve - self.lease_spent) * share / todo)

    def first_pass_line(self) -> str:
        bf = self.broad_first or {}
        pct = round(float(bf.get("pass_share", 0)) * 100)
        rule = (
            f"离收尾的时间取 {pct}% 按项数均分，每项至少 {duration(bf.get('item_min_s', 0))}、"
            f"至多 {duration(bf.get('item_cap_s', 0))}；钱取这次会话预留没花的 {pct}% 按项数均分"
        )
        tail = (
            "一遍走完，做出来的就完成了；没做出来的看它写回的做到哪，把剩下的时间与钱分给最有进展的，"
            "卡住的先换路。spawn 不给 minutes 时，系统就按这一份给时限。"
        )
        fp = self.first_pass(self.plan_todo)
        if fp is None:
            return f"列好计划后先走一遍：每一项没开始的各交给一个子任务，给一段短时限（{rule}）。{tail}"
        secs, usd = fp
        return (
            f"计划里还有 {self.plan_todo} 项没开始、也没交出去。先走一遍：每项交给一个子任务，"
            f"各给约 {duration(secs)}、{money(usd)}（{rule}）。{tail}"
        )

    def autopilot_line(self) -> str:
        """自动分派那一行（焚决 20 BJ1–BJ3）：系统替主循环分题、到时换人、计划没做完不收交付。数取自功法参数。"""
        p = self.autopilot
        assert p is not None
        pct = round(p.pass_share * 100)
        return (
            f"计划里没做完的有 {FAN_MIN} 项以上时，没做完的项系统会自动交给子任务，同时至多 {p.parallel} 个，"
            "各自的上下文、各自的钱（从这次会话的预留里分）。第一遍每项给一段短时限（离收尾的时间取 "
            f"{pct}%、按 {p.parallel} 个空位与没交过的项数均分，每项 {duration(p.item_min_s)}到 "
            f"{duration(p.item_cap_s)}）。到时没做出来的，系统再交给一个新的子任务接着做：交代里带上次写回的做到哪，"
            f"叫它换一种做法；剩下的项越少每次给得越长（至多 {duration(p.deep_cap_s)}），每项至多交 {p.max_tries} 次，"
            f"离收尾不到 {duration(p.item_min_s)}就不再交。你不用自己 spawn 这些项，也不要自己去做它们；"
            "你自己要做的项标 doing，系统就不分它；不用再做的项标 done、写一句为什么。你的事：看写回（下一次工具返回"
            "里会告诉你）、把结论并进答案、核对、最后交付；等写回用 spawn 带 wait_s。"
        )

    def time_to_close_s(self) -> float:
        """离系统叫会话收尾还有多久：墙钟到收尾线，有外部时限的取两者早的那个；给了时限的子任务再取它自己的。"""
        left = self.wall_cap_s * self.soft_line - self.wall_used_s
        if self.deadline_left_s is not None:
            left = min(left, self.deadline_left_s)
        if self.sub_wall_s is not None:
            left = min(left, self.sub_wall_s * self.soft_line - self.sub_used_s)
        return max(0.0, left)

    def money_to_close_s(self) -> float | None:
        """照这个会话到此刻的花法，钱还能撑多久就到收尾线（秒）：预留的收尾线减已花，除以已花对这一轮墙钟的速率。
        封顶 1 美元时钱比墙钟先到线（r10、r15 都是钱的收尾线在七十多分钟响，墙钟上限四小时），只看墙钟的时限
        就永远落在上限上。花得还不到预留的 1/20（速率不可信）或没有预留：None。已花只数这个租约的、墙钟数这一轮的，
        租约晚于这一轮开起时速率偏低、撑的时间偏长，落回墙钟那一边，不会更早。"""
        if self.reserve <= 0 or self.wall_used_s <= 0 or self.lease_spent * MONEY_RATE_MIN < self.reserve:
            return None
        rate = self.lease_spent / self.wall_used_s
        return max(0.0, (self.reserve * self.soft_line - self.lease_spent) / rate)

    def wall_left_s(self) -> float:
        """时间还剩多久（不含收尾保留）：给了时限的子任务取它自己的与任务的早的那个，别的取任务的。"""
        left = self.wall_cap_s - self.wall_used_s
        if self.sub_wall_s is not None:
            left = min(left, self.sub_wall_s - self.sub_used_s)
        return max(0.0, left)

    def text(self) -> str:
        return "\n".join(self.lines())

    def fill(self, prompt: str) -> str:
        """把提示词里的占位换成这一份处境（缺哪个占位就不换哪个：别的形态的提示词不受影响）。"""
        return prompt.replace("{{处境}}", self.text()).replace("{{连续失败}}", str(FAIL_STREAK))

    # ---------- 原地续接（17 §4.3 第 1 条） ----------

    def continue_prompt(self, idle: int) -> str:
        """模型自己停下而没有交付、也没有求助时的续接词：你还没有交付，也没有说卡住；钱和时间还剩多少；接着做。
        idle：连续几次续接都是空转（一上来就停）；到 IDLE_ROUNDS 次换成三选一（提醒，不是限制）。"""
        left = f"这次会话的钱还剩 {money(self.reserve - self.lease_spent)}，时间还剩 {duration(self.wall_left_s())}。"
        if self.sub_item is not None:  # 子任务（体质修炼 011）：做完写回，不交付、不求助
            if idle >= IDLE_ROUNDS:
                return (
                    f"你已经连续 {idle} 次一接着就停下了。{left}三选一：接着做第 {self.sub_item} 项；"
                    "做出来了就用 writeback 标 done；做不下去就用 writeback 标 stuck，写清卡在哪、缺什么。"
                )
            return (
                f"你还没有写回第 {self.sub_item} 项。{left}接着做；做出来了或做不下去，都用 writeback 写回。"
                "在等什么（后台任务、访问申请）就说在等什么，并去做别的。"
            )
        if idle >= IDLE_ROUNDS:
            where = plan_word(self.plan_tool)
            return (
                f"你已经连续 {idle} 次一接着就停下了。{left}三选一：接着做（先看{where}里没做完的）；"
                "做完了就用 deliver 交付；缺的东西只有人能给，就用 ask_human 说清楚。"
            )
        return (
            f"你还没有交付，也没有说卡住。{left}接着做；在等什么（后台任务、访问申请、人的答复）就说在等什么，"
            "并去做别的。"
        )


def crossed(before: float, now: float) -> list[int]:
    """用掉的比例从 before 到 now 越过了哪几条线（百分数）。"""
    return [m for m in MARKS if before * 100 < m <= now * 100]


def used_line(axis: str, mark: int, left: str) -> str:
    what = {"usd": "这次会话的预留", "wall": "时间"}[axis]
    return f"{what}已经用掉 {mark}%，还剩 {left}。"


def lease_spent(state: Mapping[str, Any], lease_id: str) -> int:
    """这条租约已花的（毫美元）：计量账里记在它名下的逐条相加（哮天犬判收尾线用的是同一个和）。"""
    return sum(int(c["usd_milli"]) for c in state["costs"] if c["task_id"] == lease_id)


def program_of(cmd: str) -> str:
    """命令的程序名：跳过前面的环境变量赋值与 sudo、env、time，取第一个词的文件名部分（与网页 groups.ts 的
    programOf 同一个规则）。只用来判“同一件事”，不解释命令。"""
    words = cmd.strip().split()
    i = 0
    while i < len(words) - 1 and (_assign(words[i]) or words[i] in ("sudo", "env", "time")):
        i += 1
    w = words[i] if words else ""
    parts = [x for x in w.split("/") if x]
    return (parts[-1] if parts else w)[:32]


def _assign(word: str) -> bool:
    name, eq, _ = word.partition("=")
    return bool(eq) and bool(name) and (name[0].isalpha() or name[0] == "_") and name.replace("_", "a").isalnum()


def signature(tool: str, args: Mapping[str, Any]) -> str:
    """一次调用的签名：exec 取“exec:程序名”，别的工具就是工具名（与网页 groups.ts 的 sigOf 同一个规则）。"""
    cmd = args.get("cmd") if tool == "exec" else None
    if not isinstance(cmd, str):
        return tool
    p = program_of(cmd)
    return f"{tool}:{p}" if p else tool


def failed(tool: str, out: Mapping[str, Any]) -> bool:
    """这次调用算不算失败：工具报错，或者命令以非零退出码结束（转到后台、还没结束的不算）。"""
    if out.get("ok") is False:
        return True
    return tool == "exec" and isinstance(out.get("exit_code"), int) and out["exit_code"] != 0


def plan_word(plan_tool: bool) -> str:
    """计划在哪：有 plan 工具的会话说“计划”（进账的那一份，人从进度板上看），没有的照旧是工作区里的文件。"""
    return "计划" if plan_tool else " /workspace/PLAN.md "


def fail_note(sig: str, n: int, plan_tool: bool = False) -> str:
    what = sig.split(":", 1)[1] if ":" in sig else sig
    where = "计划" if plan_tool else " PLAN.md "
    return f"这件事（{what}）已经连续失败 {n} 次：换一条路，或者在{where}里把它标成卡住，先做别的。"


def plan_counts(problem: Mapping[str, Any]) -> dict[str, int]:
    """计划里没完成的与卡住的项数（列过计划才给，19 YH7）；没有计划给空，处境不加那一行。"""
    rows = problem.get("plan") or []
    if not rows:
        return {}
    return {
        "plan_open": sum(1 for x in rows if x["state"] != "done"),
        "plan_stuck": sum(1 for x in rows if x["state"] == "stuck"),
    }


def todo_unhanded(problem: Mapping[str, Any], busy: set[int]) -> int:
    """计划里没开始、也没交给子任务（等着派或在做）的项数：先广后深的第一遍按它均分（19 YH5）。"""
    return sum(1 for x in problem.get("plan") or [] if x["state"] == "todo" and int(x["id"]) not in busy)


def plan_pace(open_items: int, stuck: int, left_s: float) -> str:
    """截止感知（19 YH7）：计划里还有几项没完成、离收尾还有多久、平均每项能分到多少。只说，不限制。"""
    if open_items == 0:
        return "列出的各项都完成了：逐句对照原话自检一遍，就交付。"
    stuck_part = f"（其中 {stuck} 项卡住）" if stuck else ""
    return (
        f"还有 {open_items} 项没完成{stuck_part}。离系统叫你收尾还有约 {duration(left_s)}，"
        f"平均每项约 {duration(left_s / open_items)}：照这个节奏排先后，最要紧的先做，做不完的如实写进 unverified。"
    )


PLAN_NUDGE = 20  # 连续这么多次工具调用没有更新计划，工具返回里提醒一句（只提醒，17 §9.2）


def plan_nudge(n: int, listed: bool) -> str:
    if not listed:
        return f"已经调用了 {n} 次工具，还没有列计划：用 plan 把要做的子问题列出来（人从进度板上看的就是它）。"
    return f"已经连续 {n} 次工具调用没有更新计划：用 plan 把刚做完的、正在做的、卡住的那几项更新一下。"
