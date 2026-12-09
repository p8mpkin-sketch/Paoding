"""自动分派与轮转（焚决 20 BJ1、BJ2）：系统替做完模型的主循环把计划里的项交给子任务，到时没做出来的换一个新的
子任务接着做。

为什么：第三、四轮里焚决“一个会话串着做六道、碰了两道”，卡住的那道没有按题的时限，交付以后就停。其余五家里，
三家把分题、限时、换题交给代码或专职调度者（sapper-v2 的升级表与搁置、Cairn 的短任务与项目轮转、verialabs 求解群的
每道未解的题一群求解器），两家用运行时强制续跑（DeepSeek Harness 的目标轮、ZCode 的完成核验）。焚决原来把这几件
都交给同一个求解模型的自觉（19 YH4、YH5：spawn 要主循环自己调，先广后深缺省关）。这里把它们改成确定性代码。

这里只有纯函数：给它此刻计划里的各项、每项交过几次子任务、哪几项此刻有子任务、离收尾还有多久、这次会话的预留与
已花，它回这一次该交哪几项、各给多少时间与钱、交代怎么写。不读账、不写账、不读钟：工具宿主（tools.py）把账里的
事实折成参数交进来，再把回的每一“交”变成一次 spawn 提交（内核照旧逐条校验：席位、计划项、份额、同时没做完的个数）；
离线模拟赛（评测台的 sim）用同一个函数在虚拟时钟上跑。

规则（参数来自功法 H2 的 h2.sinan 的 broad_first，`auto` 开着才有，h2.sinan@5 起）：

1. 什么时候分。计划里没做完的项至少 FAN_MIN 项时，没交过的项才自动交（只有一项的计划由主循环自己做）。交过的项
   （不论是主循环自己 spawn 的还是这里交的）没做完、此刻没有子任务，就是轮转的候选，不看还剩几项。
2. 谁不分。已完成的；此刻有子任务在做或等着派的；主循环自己标了在做的（doing，最后写它的是主循环）；交满
   max_tries 次的。
3. 一次分几项。同时没做完的子任务（等着派的与在做的）不超过 parallel。交过次数少的先（第一遍先于轮转），
   同次数按计划次序。离收尾不到 item_min_s 不再交：时间不够一次像样的尝试，留给主循环收尾。
4. 时间。第一遍（没交过的）每项取离收尾的时间的 pass_share，乘 parallel 个空位，按没交过的项数均分，夹在
   [item_min_s, item_cap_s]；轮转（交过的）每项取离收尾的时间乘 parallel、按还要做的项数均分，夹在
   [item_min_s, deep_cap_s]。都不超过离收尾的时间。项越少、每次给得越长：这就是 sapper 的升级表（越往后给的
   时间越长），由剩余量算出来，不写死分钟数。
5. 钱。知道会话花钱的速度（rate，每秒多少毫美元：做过的子任务合计花的除以合计用的秒数，还没有就用主循环自己的）
   时，按时限给足：每项给 rate × 时限 × FUND_MARGIN（至少一份）；分得出的不够给足，就按分得出的把时限缩短，缩到
   不足 item_min_s 就不交。不摊薄：钱紧时一次少交几项、每项都给够，没交的等钱回来（离线模拟赛里，按份额摊的分法在
   钱只够一个会话跑半程时会输给不换题的串行，见设计 20 第 5 节）。不知道速度（刚开题、还没花钱）时按份额：第一遍
   每项取这次会话预留没花的 pass_share，按没交过的项数均分；轮转每项取此刻分得出的，按候选项数均分。
   一项一项往下扣，都不超过此刻分得出的（与内核 work.lendable 同一个算法：主循环自己没花的至少留三分之一、已花的
   不超过新预留的 80%），不到一份的下限（SPAWN_MIN）就停。
6. 交代。一段话：第几次、这一项是什么、计划里这一项现在写着什么；交过的再说前面的没做出来、先读写回与它留在
   工作目录里的东西、换一种做法。子任务在同一个工作目录（/workspace/sub/<项>）里接着做，前一次留下的文件都在。
7. 交付闸（BJ3）。left 与 hands 同一个判断：此刻有空位就会交出去的项还有，主循环的交付先不收；没有了就收。
   闸拦下的，紧接着那次工具返回里就会被交出去，不会出现“闸在等、系统却不交”。
8. 环境冷却（BJ7，设计 21 G1）。cooldown 里的项：一项的子任务接连因环境故障（起不来、流断在半路、被回收）结束，
   由工具宿主判出并传进来。冷却中的项不作候选（既不是第一遍也不是轮转的）、不计入轮转时限的分母、也不算 left 里
   “系统此刻还会交出去”的项——所以只剩冷却项时交付闸放行（别让主循环永远等一个坏环境，与 bb「预算耗尽转 blocked 不
   挡收口」同一个意思）。cooldown 空集（缺省）时这一节不起作用，行为与原来逐字一样；真正据账判环境故障、排冷却时长，
   在工具宿主里（tools.ToolHost._cooldown / _cooled_items，设计 21 §4 接线③）。
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from typing import Any

FAN_MIN = 2  # 计划里没做完的至少这么多项，没交过的才自动交
SPAWN_MIN = 50  # 一份至少这么多毫美元（与内核 work.SPAWN_MIN_USD_MILLI 同一个数）
WALL_MIN_S = 60  # 子任务的时限至少这么多秒（与内核 reducer.spawn.WALL_MIN_S 同一个数）
BRIEF_MAX = 600  # 交代至多这么多字（与内核 reducer.spawn.BRIEF_MAX 同一个数）
KEEP_DIV = 3  # 与内核 work.SPAWN_KEEP_DIV 同一个数
SPENT_PCT = 80  # 与内核 work.SPAWN_SPENT_PCT 同一个数
AUTO_MARK = "（系统自动分派"  # 交代的开头：账里、进度板上一眼分得出是系统交的
# 按速度给钱时多给的比例：子任务用到预留的收尾线（九成）就被叫收尾，速度也只是估计；多给的没花完会回到主循环
FUND_MARGIN = 1.25


@dataclass(frozen=True)
class Params:
    """功法 H2 的 h2.sinan 的 broad_first 里与自动分派有关的几项（h2.sinan@5 起）。"""

    pass_share: float  # 第一遍用掉离收尾的时间与预留没花的钱的这个比例
    item_min_s: int  # 每次至少给这么多秒；离收尾不到这么多就不再交
    item_cap_s: int  # 第一遍每项至多这么多秒
    parallel: int  # 同时没做完的子任务至多这么多个
    deep_cap_s: int  # 轮转每次至多这么多秒
    max_tries: int  # 每项至多交这么多次

    @staticmethod
    def of(bf: Mapping[str, Any] | None) -> Params | None:
        """先广后深开着、而且 auto 开着才有；别的（关着、开在没有 auto 的旧版本下）None：行为与原来一样。"""
        if not bf or bf.get("on") is not True or bf.get("auto") is not True:
            return None
        return Params(
            pass_share=float(bf["pass_share"]),
            item_min_s=int(bf["item_min_s"]),
            item_cap_s=int(bf["item_cap_s"]),
            parallel=int(bf["parallel"]),
            deep_cap_s=int(bf["deep_cap_s"]),
            max_tries=int(bf["max_tries"]),
        )


@dataclass(frozen=True)
class Item:
    """计划里的一项，此刻的样子。mine：主循环自己标了在做（doing，最后写它的是主循环的租约）。"""

    id: int
    state: str  # todo | doing | done | stuck
    title: str
    note: str = ""
    mine: bool = False


@dataclass(frozen=True)
class Hand:
    """这一次要交给子任务的一项：第几次交、时限（秒）、钱（毫美元）、交代。"""

    item: int
    nth: int
    wall_s: int
    usd_milli: int
    brief: str


def lendable(reserve: int, spent: int) -> int:
    """主循环此刻最多还能分出去多少（毫美元）。与内核 work.lendable 同一个算法（体质修炼 011）：分出去之后，自己
    没花的至少留三分之一，已花的不超过新预留的 80%。这里抄一份是为了不经内核就算得出该给多少；真正的把关仍在内核。"""
    left = reserve - spent
    keep_left = left - -(-left // KEEP_DIV)
    keep_line = reserve - -(-spent * 100 // SPENT_PCT)
    return max(0, min(keep_left, keep_line))


def candidates(
    items: Iterable[Item],
    tries: Mapping[int, int],
    busy: set[int],
    p: Params,
    cooldown: AbstractSet[int] = frozenset(),
) -> list[Item]:
    """可以交给子任务的项（不看空位、时间与钱），交过次数少的先、同次数按计划次序。规则 1、2、8。fan 按没做完的项数
    算（冷却的项仍是没做完的，只是被搁置），不影响“单项计划不拆”。"""
    rows = list(items)
    open_rows = [x for x in rows if x.state != "done"]
    fan = len(open_rows) >= FAN_MIN
    out = []
    for x in open_rows:
        n = int(tries.get(x.id, 0))
        if x.mine or x.id in busy or x.id in cooldown or n >= p.max_tries:
            continue
        if n == 0 and not fan:
            continue
        out.append(x)
    order = {x.id: i for i, x in enumerate(rows)}
    return sorted(out, key=lambda x: (int(tries.get(x.id, 0)), order[x.id]))


def left(
    items: Iterable[Item],
    tries: Mapping[int, int],
    busy: set[int],
    *,
    ttc_s: float,
    reserve: int,
    spent: int,
    p: Params,
    rate: float | None = None,
    cooldown: AbstractSet[int] = frozenset(),
) -> list[int]:
    """交付闸看计划（BJ3）：此刻系统还会再交给子任务的项，与 hands 同一个判断（有空位就会交出去的那几项）。空的情形：
    计划做完了；剩下的都交满了次数、或主循环自己在做、或在环境冷却中（规则 8）；离收尾不到 item_min_s；分得出的钱不到
    一份。闸与自动分派同源：闸拦下的，紧接着就会被交出去；闸放行的，自动分派也不会再交。"""
    return [
        h.item
        for h in hands(items, tries, busy, ttc_s=ttc_s, reserve=reserve, spent=spent, p=p, rate=rate, cooldown=cooldown)
    ]


def hands(
    items: Iterable[Item],
    tries: Mapping[int, int],
    busy: set[int],
    *,
    ttc_s: float,
    reserve: int,
    spent: int,
    p: Params,
    rate: float | None = None,
    cooldown: AbstractSet[int] = frozenset(),
) -> list[Hand]:
    """这一次该交给子任务的项。busy：此刻有子任务在做或等着派的项（同时没做完的子任务个数就是它的大小，内核不许同一项
    同时有两个）。ttc_s：离系统叫主循环收尾还有多久。reserve、spent：这次会话的预留与已花（毫美元）。rate：会话花钱的
    速度（每秒毫美元），不知道给 None。cooldown：环境冷却中的项（规则 8），不交、不计入时限分母。"""
    rows = list(items)
    free = p.parallel - len(busy)
    if free <= 0 or ttc_s < p.item_min_s:
        return []
    cands = candidates(rows, tries, busy, p, cooldown)
    if not cands:
        return []
    fresh = [x for x in cands if int(tries.get(x.id, 0)) == 0]
    # 还要做的（含此刻有子任务在做的）；环境冷却中的项被搁置，不分它时间
    todo = [x for x in rows if x.state != "done" and not x.mine and x.id not in cooldown]
    first_s = _box(ttc_s * p.pass_share * p.parallel / max(1, len(fresh)), p.item_min_s, p.item_cap_s, ttc_s)
    deep_s = _box(ttc_s * p.parallel / max(1, len(todo)), p.item_min_s, p.deep_cap_s, ttc_s)
    first_usd = int(max(0, reserve - spent) * p.pass_share / max(1, len(fresh)))
    deep_usd = lendable(reserve, spent) // max(1, len(cands))
    out: list[Hand] = []
    for x in cands[:free]:
        n = int(tries.get(x.id, 0)) + 1
        box = first_s if n == 1 else deep_s
        can = lendable(reserve, spent)
        if rate is not None and rate > 0:  # 按速度给足（规则 5）
            want = max(SPAWN_MIN, math.ceil(rate * box * FUND_MARGIN))
            usd = min(want, can)
            if usd < want:
                box = min(box, int(usd / rate / FUND_MARGIN))
                if box < p.item_min_s:
                    break
        else:
            usd = min(first_usd if n == 1 else deep_usd, can)
        if usd < SPAWN_MIN:
            break
        out.append(Hand(x.id, n, max(WALL_MIN_S, box), usd, brief(x, n)))
        reserve -= usd  # 分出去的当场从预留里扣下（与内核同一个记法）：下一项按扣过的算
    return out


def _box(secs: float, lo: int, hi: int, ttc_s: float) -> int:
    return max(WALL_MIN_S, int(min(max(secs, float(lo)), float(hi), ttc_s)))


def brief(x: Item, nth: int) -> str:
    """交代（规则 6）。计划的标题与那句话进账之前已遮过凭据，这里只是拼起来。"""
    text = f"{AUTO_MARK}，第 {nth} 次）计划第 {x.id} 项：{x.title}"
    if x.note:
        text += f"。计划里这一项现在写着：{x.note}"
    if nth > 1:
        text += (
            f"。前面交出去的子任务没做出来：先读上面那句和 /workspace/sub/{x.id} 里留下的东西，"
            "换一种做法，别重复已经排除的路"
        )
    text += "。做出来了用 writeback 标 done，写结论与留档编号；到时没做完也写回做到哪、下一步该试什么。"
    return text[:BRIEF_MAX]
