"""多题并行的钱池（焚决 26 QY6；h2.sinan@7 的 `parallel`，缺省关）：纯函数，司南与工具宿主共用。

一道题里互相独立的几件（例如几道子题），由主循环（领头的）用 spawn 一次交出去，每件一个子任务、各做一件。钱不从
领头的预留里分（r5 输在这里：分出去的钱扣在主循环的预留上，收尾线以那份预留作分母，开题不久就过线、交了部分完成，
23 第 5.1 节），而是在司南领子任务租约的那一刻从题的钱池里定（体质修炼 015）：

- 钱池 = 题上限 − 已花 − 在途租约的预留 − 复核还要留的 − 收尾保留（上限的一成）；领头的不在途时，再给它留一份
  `lead_milli`，好让它回来安排下一遍、最后交付。
- 一份 = 钱池 ÷ 还在等着派的钱池子任务数，至多 `share_cap`；不到一份的下限（SPAWN_MIN）就不派，等别的子任务
  结束、没花完的钱回到题里。于是第一遍按件平分（广），之后的钱按领头的再交出去的件平分（深）。
- 同时在做的子任务至多 `max` 个。

不读账、不读钟：调用方把账里的数折成参数交进来。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

SPAWN_MIN = 50  # 一份至少这么多毫美元（与内核 work.SPAWN_MIN_USD_MILLI 同一个数）
WRAP_UP_PCT = 10  # 收尾保留占上限的百分数（与内核 work.WRAP_UP_PCT 同一个数）
CLOSE_WALL = 0.95  # 墙钟用到这么多，领头的就算子任务还在做也可以交付（之后哮天犬会到点终止）


@dataclass(frozen=True)
class Params:
    max: int = 4  # 同时在做的子任务至多几个
    lead_milli: int = 80  # 领头的那次会话的预留（毫美元）：只够安排与收尾，不够自己做题
    share_cap: int = 300  # 一份至多多少毫美元：深做的一件也给别的件留钱

    @classmethod
    def of(cls, h2: Mapping[str, Any]) -> Params | None:
        """功法 H2（h2.sinan）的参数里 `parallel.on` 为真时的参数；关着（缺省）或没有这一项：None。"""
        par = h2.get("parallel")
        if not isinstance(par, Mapping) or par.get("on") is not True:
            return None
        d = cls()
        return cls(
            max=int(par.get("max", d.max)),
            lead_milli=int(par.get("lead_milli", d.lead_milli)),
            share_cap=int(par.get("share_cap", d.share_cap)),
        )


def wrap_up(cap: int) -> int:
    """收尾保留：上限的一成，向上取整（与内核 work.wrap_up_reserve 同一个算法）。"""
    return -(-cap * WRAP_UP_PCT // 100)


def pooled(sp: Mapping[str, Any]) -> bool:
    """钱池的子任务：spawn 时没带份额（体质修炼 015）。"""
    return "usd_milli" not in sp


def is_lead(lease: Mapping[str, Any]) -> bool:
    """领头的：不带目标的求解租约（主循环）。"""
    return lease.get("kind") == "solve" and not lease.get("target")


def verify_room(view: Mapping[str, Any], problem: Mapping[str, Any], leases: Iterable[Mapping[str, Any]]) -> int:
    """复核还要留的钱：验证份额 × 上限 − 复核已花 − 判官与复核在途的预留（与司南 _verify_room 同一个算法）。"""
    cap = int(view["cap"].get("usd_milli", 0))
    share = int(float(problem["budget"].get("verify_share") or 0) * cap)
    held = sum(int(l["reserve"].get("usd_milli") or 0) for l in leases if l.get("kind") in ("judge", "verify"))
    return share - int(view["verify_spent"]["usd_milli"]) - held


def pool_of(
    view: Mapping[str, Any],
    problem: Mapping[str, Any],
    active: Sequence[Mapping[str, Any]],
    p: Params,
    keep_verify: bool,
) -> int:
    """此刻钱池里能分给子任务的钱（毫美元，不小于 0）。view 是题的预算视图，active 是这道题在途的租约。"""
    cap = int(view["cap"].get("usd_milli", 0))
    left = cap - int(view["spent"]["usd_milli"]) - int(view["reserved"]["usd_milli"]) - wrap_up(cap)
    if keep_verify and problem.get("review"):
        left -= max(0, verify_room(view, problem, active))
    if not any(is_lead(l) for l in active):
        left -= p.lead_milli
    return max(0, left)


def share(pool: int, waiting: int, p: Params) -> int:
    """下一个钱池子任务领多少（毫美元）：钱池按还在等着派的个数平分（正要派的这一个算在里面），至多 share_cap；
    不到 SPAWN_MIN 给 0，即这一刻不派。"""
    if waiting <= 0:
        return 0
    s = min(pool // waiting, p.share_cap)
    return s if s >= SPAWN_MIN else 0


def lead_reserve(left: int, p: Params) -> int:
    """领头的这次会话的预留：lead_milli，题里剩下的不够就给剩下的（至少 1）。left 是题里此刻没占着的钱
    （已扣复核还要留的）。"""
    return max(1, min(p.lead_milli, left))
