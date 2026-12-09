"""离线模拟赛（焚决 20 BJ6）：不调模型，在虚拟时钟上比几种编排在同一份合成题组上能做出几道。

为什么要它：评测叫停之后（2026-12-09）没有真跑读数，自动分派与轮转（`h2.sinan@5`）只能离线验证。会话台架
（适配层的测试）证明“系统照规则交了、内核收了”；这里量的是另一件事——同一份题组、同一个随机种子，只换编排，
解出数、首解与末解的时刻、耗在做不出的题上的时间差多少。它量编排，不量模型的本事：每次尝试要多久才做得出，是
按题给的“难度”加一个随机运气抽出来的，三种编排抽的是同一串运气。

题组与数都是合成的（第 2 节的几组），不是哪一轮评测的读数，也不代表任何真实平台。

一次尝试怎么算（三种编排同一个模型）：

- 题 i 有一个难度 need_s：一次普通的尝试要这么多秒才做得出；None 是根本做不出。
- 第 k 次碰题 i（不论是谁碰）的运气是 exp(N(0, luck))，由 (种子, 题, k) 定：同一份题组、同一个种子，三种编排里
  “第 k 次碰这道题”的运气相同。这一次要的时间 = max(0, need_s × 运气 − carry × 之前在这道题上花过的总时间)：
  前面的人留在工作目录里的东西，后来的人能用上一部分（焚决的子任务在同一个 /workspace/sub/<项> 里接着做）。
- 给的时间够，就在开始之后那么多秒做出来；不够，时间用完、什么也没做出来（只留下那份可以被接着用的工夫）。
- 花钱按会话时长：每个在跑的会话每小时 rate 毫美元（主循环在等子任务时按 idle_share 的比例花）。钱花完，会话停。

三种编排：

- serial：一个会话按计划次序一道一道做，不按时换题，卡住的那道一直做到收尾线或钱花完（第四轮的做法）。
- switch：一个会话，自己按时换题：每一轮把剩下的时间按没做出的题数均分给每道一段（夹在 5 到 60 分钟），
  做不出就换下一道，一轮一轮转到收尾线。这是“提示词说得最好时单个会话能做到的”上限。
- auto：主循环加自动分派与轮转，直接调 `paoding_adapter.contract.autopilot.hands`（与线上同一个函数、同一份参数），
  预留与分得出的钱照内核的记法扣与还；计划只有一项时主循环自己做（与 serial 相同）。

用法：uv run python -m paoding_eval.sim [--seeds 20] [--setup mixed]
"""

from __future__ import annotations

import argparse
import hashlib
import math
import random
import statistics
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace

from paoding_adapter.contract import autopilot as ap

H = 3600.0
MIN_S = 300.0  # switch 每段至少（与 h2.sinan@5 的 item_min_s 同）
CAP_S = 3600.0  # switch 每段至多（与 deep_cap_s 同）
AUTO_LIVE = {  # h2.sinan@5 的 broad_first（测试核它与功法里的一致）
    "on": True,
    "pass_share": 0.35,
    "item_min_s": 300,
    "item_cap_s": 1800,
    "auto": True,
    "parallel": 4,
    "deep_cap_s": 3600,
    "max_tries": 6,
}


@dataclass(frozen=True)
class Setup:
    """一份合成题组与它的约束。need_s：每道题一次普通尝试要多少秒，None 是做不出。"""

    name: str
    need_s: tuple[float | None, ...]
    window_s: float = 4 * H  # 离收尾线的时间
    budget_milli: int = 6000
    rate_milli_h: int = 1000  # 一个会话每小时花的
    idle_share: float = 0.2  # 主循环等子任务时按这个比例花
    luck: float = 0.5  # 运气的对数标准差
    carry: float = 0.3  # 之前在这道题上花的工夫，后来的人能用上的比例
    plan_s: float = 300.0  # auto 的主循环读题、列计划要的时间（这一段不交任何子任务；只算在 auto 头上）
    rate_seen: float | None = 1.0  # auto 估的花钱速度是真速度的几倍（线上从做过的会话估）；None：不知道速度


SETUPS: dict[str, Setup] = {
    # 六道：四道难度递增，两道做不出（卡题），做不出的排在中间
    "mixed": Setup("mixed", (600.0, 1200.0, None, 2400.0, None, 4800.0)),
    # 六道都不难
    "easy": Setup("easy", (900.0,) * 6),
    # 第一道就是做不出的
    "stuck-first": Setup("stuck-first", (None, 600.0, 900.0, 1200.0, 1800.0, 2400.0)),
    # 一道难题、五道容易的
    "one-hard": Setup("one-hard", (600.0, 600.0, 3 * H, 600.0, 600.0, 600.0)),
    # 计划只有一项：不拆
    "single": Setup("single", (2 * H,)),
}


@dataclass
class Result:
    """一次模拟的读数。时刻都从开题算（秒）。"""

    policy: str
    solved: int = 0
    first_s: float | None = None
    last_s: float | None = None
    end_s: float = 0.0  # 最后一个会话停下的时刻（交付或收尾）
    wasted_s: float = 0.0  # 花在做不出的题上的会话时长
    session_s: float = 0.0  # 全部会话时长（主循环按 idle_share 折算）
    spent_milli: int = 0
    hands: int = 0  # 交给子任务的次数（auto）
    solved_at: dict[int, float] = field(default_factory=dict)

    def solve(self, i: int, t: float) -> None:
        if i in self.solved_at:
            return
        self.solved_at[i] = t
        self.solved = len(self.solved_at)
        self.first_s = t if self.first_s is None else min(self.first_s, t)
        self.last_s = t if self.last_s is None else max(self.last_s, t)


class Luck:
    """第 k 次碰题 i 的运气，由 (种子, 题, k) 定：三种编排抽的是同一串。"""

    def __init__(self, seed: int, sigma: float) -> None:
        self.seed, self.sigma = seed, sigma
        self.n: dict[int, int] = {}

    def draw(self, i: int) -> float:
        k = self.n[i] = self.n.get(i, 0) + 1
        h = int(hashlib.sha256(f"{self.seed}:{i}:{k}".encode()).hexdigest()[:12], 16)
        return math.exp(random.Random(h).gauss(0.0, self.sigma))


class Work:
    """每道题此刻的样子：花过多少工夫、做出来没有。"""

    def __init__(self, s: Setup, seed: int) -> None:
        self.s = s
        self.luck = Luck(seed, s.luck)
        self.spent = [0.0] * len(s.need_s)
        self.done: set[int] = set()

    def attempt(self, i: int) -> float | None:
        """开始一次尝试：要多少秒才做得出（None：这一次怎么都做不出）。"""
        need = self.s.need_s[i]
        m = self.luck.draw(i)
        if need is None:
            return None
        return max(0.0, need * m - self.s.carry * self.spent[i])


def _money_s(s: Setup, milli: float, share: float = 1.0) -> float:
    """这么多钱够一个会话跑多少秒。"""
    return milli / (s.rate_milli_h * share) * H if milli > 0 else 0.0


def _cost(s: Setup, secs: float, share: float = 1.0) -> int:
    return int(math.ceil(secs / H * s.rate_milli_h * share))


def run_serial(s: Setup, seed: int) -> Result:
    """一个会话按次序做，不按时换题。"""
    w, r = Work(s, seed), Result("serial")
    t, money = 0.0, float(s.budget_milli)
    for i in range(len(s.need_s)):
        left = min(s.window_s - t, _money_s(s, money))
        if left <= 0:
            break
        need = w.attempt(i)
        took = left if need is None or need > left else need
        w.spent[i] += took
        t += took
        money -= took / H * s.rate_milli_h
        r.session_s += took
        if s.need_s[i] is None:
            r.wasted_s += took
        if need is not None and need <= took:
            r.solve(i, t)
    r.end_s, r.spent_milli = t, _cost(s, r.session_s)
    return r


def run_switch(s: Setup, seed: int) -> Result:
    """一个会话，自己按时换题：每一轮把剩下的时间按没做出的题数均分。"""
    w, r = Work(s, seed), Result("switch")
    t, money = 0.0, float(s.budget_milli)
    while True:
        open_ = [i for i in range(len(s.need_s)) if i not in w.done]
        left = min(s.window_s - t, _money_s(s, money))
        if not open_ or left < 1:
            break
        box = min(max(left / len(open_), MIN_S), CAP_S)
        for i in open_:
            left = min(s.window_s - t, _money_s(s, money))
            if left < 1:
                break
            give = min(box, left)
            need = w.attempt(i)
            took = need if need is not None and need <= give else give
            w.spent[i] += took
            t += took
            money -= took / H * s.rate_milli_h
            r.session_s += took
            if s.need_s[i] is None:
                r.wasted_s += took
            if need is not None and need <= give:
                w.done.add(i)
                r.solve(i, t)
    r.end_s, r.spent_milli = t, _cost(s, r.session_s)
    return r


@dataclass
class _Sub:
    item: int
    start: float
    end: float  # 停下的时刻（做出、到时或钱花完，早的那个）
    ok: bool
    allot: int


def run_auto(s: Setup, seed: int, bf: dict[str, object] | None = None) -> Result:
    """主循环 + 自动分派与轮转（`autopilot.hands`）。主循环的预留就是整题的钱；分出去的当场扣，子任务没花完的回来。
    计划只有一项（不拆）时主循环自己做，与 serial 相同。"""
    p = ap.Params.of(bf or AUTO_LIVE)
    assert p is not None
    n = len(s.need_s)
    if n < ap.FAN_MIN:
        return replace(run_serial(s, seed), policy="auto")
    w, r = Work(s, seed), Result("auto")
    t, reserve = s.plan_s, s.budget_milli  # 主循环先自己读题、列计划
    main_spent = s.plan_s / H * s.rate_milli_h
    r.session_s = s.plan_s
    tries: dict[int, int] = {}
    stuck: set[int] = set()
    running: list[_Sub] = []
    while True:
        items = [ap.Item(i + 1, _state(i, w.done, stuck), f"题{i + 1}") for i in range(n)]
        busy = {x.item + 1 for x in running}
        lend = ap.lendable(reserve, int(main_spent))
        rate = None if s.rate_seen is None else s.rate_milli_h / H * s.rate_seen
        handed = ap.hands(
            items, tries, busy, ttc_s=s.window_s - t, reserve=reserve, spent=int(main_spent), p=p, rate=rate
        )
        for h in handed:
            assert h.usd_milli <= ap.lendable(reserve, int(main_spent)) <= lend  # 与内核同一条线
            i = h.item - 1
            reserve -= h.usd_milli
            tries[h.item] = tries.get(h.item, 0) + 1
            need = w.attempt(i)
            stop = min(float(h.wall_s), _money_s(s, h.usd_milli), s.window_s - t)
            ok = need is not None and need <= stop
            running.append(_Sub(i, t, t + (need if ok and need is not None else stop), ok, h.usd_milli))
            r.hands += 1
        if not running:
            break  # 系统不再交、也没有在跑的：主循环交付（计划闸放行）
        sub = min(running, key=lambda x: x.end)
        running.remove(sub)
        main_spent += (sub.end - t) / H * s.rate_milli_h * s.idle_share  # 主循环等着的这一段
        r.session_s += (sub.end - t) * s.idle_share
        t = sub.end
        took = sub.end - sub.start
        used = _cost(s, took)
        reserve += max(0, sub.allot - used)  # 没花完的回到主循环的预留（分给它的就是它花的上限）
        r.session_s += took
        w.spent[sub.item] += took
        if s.need_s[sub.item] is None:
            r.wasted_s += took
        if sub.ok:
            w.done.add(sub.item)
            stuck.discard(sub.item)
            r.solve(sub.item, t)
        else:
            stuck.add(sub.item)
    r.end_s = t
    r.spent_milli = _cost(s, r.session_s)
    return r


def _state(i: int, done: set[int], stuck: set[int]) -> str:
    return "done" if i in done else "stuck" if i in stuck else "todo"


POLICIES: dict[str, Callable[[Setup, int], Result]] = {"serial": run_serial, "switch": run_switch, "auto": run_auto}


def table(s: Setup, seeds: Sequence[int]) -> dict[str, dict[str, float]]:
    """每种编排在这些种子上的平均读数。"""
    out: dict[str, dict[str, float]] = {}
    for name, fn in POLICIES.items():
        rs = [fn(s, k) for k in seeds]
        firsts = [x.first_s for x in rs if x.first_s is not None]
        out[name] = {
            "solved": statistics.fmean(x.solved for x in rs),
            "first_min": statistics.fmean(firsts) / 60 if firsts else float("nan"),
            "end_min": statistics.fmean(x.end_s for x in rs) / 60,
            "wasted_share": statistics.fmean(x.wasted_s / x.session_s if x.session_s else 0.0 for x in rs),
            "spent_milli": statistics.fmean(x.spent_milli for x in rs),
        }
    return out


def render(s: Setup, rows: dict[str, dict[str, float]], seeds: int) -> str:
    head = (
        f"题组 {s.name}：{len(s.need_s)} 道，收尾线 {s.window_s / 60:.0f} 分钟，钱 {s.budget_milli} 毫美元，"
        f"每个会话每小时 {s.rate_milli_h} 毫美元，种子 {seeds} 个"
    )
    lines = [head, "编排     解出   首解(分)  停下(分)  耗在做不出的  花费(毫美元)"]
    for name, x in rows.items():
        lines.append(
            f"{name:<8} {x['solved']:>5.2f}  {x['first_min']:>8.1f}  {x['end_min']:>8.1f}  "
            f"{x['wasted_share']:>11.0%}  {x['spent_milli']:>11.0f}"
        )
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    a = argparse.ArgumentParser(prog="paoding_eval.sim", description="离线模拟赛：三种编排在合成题组上的对比")
    a.add_argument("--seeds", type=int, default=20)
    a.add_argument("--setup", choices=sorted(SETUPS), action="append", help="缺省全部")
    a.add_argument("--rate", type=int, help="每个会话每小时花多少毫美元（缺省按题组）；越大钱越紧")
    args = a.parse_args(argv)
    for name in args.setup or list(SETUPS):
        s = SETUPS[name] if args.rate is None else replace(SETUPS[name], rate_milli_h=args.rate)
        print(render(s, table(s, range(args.seeds)), args.seeds))
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
