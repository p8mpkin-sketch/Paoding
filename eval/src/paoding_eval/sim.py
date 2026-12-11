"""离线模拟赛（焚决 20 BJ6）：不调模型，在虚拟时钟上比几种编排在同一份合成题组上能做出几道。

为什么要它：评测叫停之后（2026-12-09）没有真跑读数，自动分派与轮转（`h2.sinan@5`）只能离线验证。会话台架
（适配层的测试）证明“系统照规则交了、内核收了”；这里量的是另一件事——同一份题组、同一个随机种子，只换编排，
解出数、首解与末解的时刻、耗在做不出的题上的时间差多少。它量编排，不量模型的本事：每次尝试要多久才做得出，是
按题给的“难度”加一个随机运气抽出来的，三种编排抽的是同一串运气。

题组与数都是合成的（第 2 节的几组），不是哪一轮评测的读数，也不代表任何真实平台。

一次尝试怎么算（几种编排同一个模型）：

- 题 i 有一个难度 need_s：一次普通的尝试要这么多秒才做得出；None 是根本做不出。
- 第 k 次碰题 i（不论是谁碰）的运气是 exp(N(0, luck))，由 (种子, 题, k) 定：同一份题组、同一个种子，三种编排里
  “第 k 次碰这道题”的运气相同。这一次要的时间 = max(0, need_s × 运气 − carry × 之前在这道题上花过的总时间)：
  前面的人留在工作目录里的东西，后来的人能用上一部分（焚决的子任务在同一个 /workspace/sub/<项> 里接着做）。
- 给的时间够，就在开始之后那么多秒做出来；不够，时间用完、什么也没做出来（只留下那份可以被接着用的工夫）。
- 花钱按会话时长：每个在跑的会话每小时 rate 毫美元（主循环在等子任务时按 idle_share 的比例花）。钱花完，会话停。

环境故障（焚决 21 BJ7）：题组可以带一段“坏环境”窗口（env_bad_from_s 起、env_bad_dur_s 久）。在窗口里开始的尝试
不是因为题难做不出，而是环境性失败（起不来、流断、被回收）：照样烧掉给它的那一段时间与钱，什么也做不出，也不留
可被接着用的工夫。窗口过了，尝试照常。这模的是评测里“卡题占满窗口、大量出站却 0 提交”的样子。

几种编排：

- serial：一个会话按计划次序一道一道做，不按时换题，卡住的那道一直做到收尾线或钱花完（第四轮的做法）。
- switch：一个会话，自己按时换题：每一轮把剩下的时间按没做出的题数均分给每道一段（夹在 5 到 60 分钟），
  做不出就换下一道，一轮一轮转到收尾线。这是“提示词说得最好时单个会话能做到的”上限。
- auto：主循环加自动分派与轮转，直接调 `paoding_adapter.contract.autopilot.hands`（与线上同一个函数、同一份参数），
  预留与分得出的钱照内核的记法扣与还；计划只有一项时主循环自己做（与 serial 相同）。
- auto-breaker：auto 加环境冷却（BJ7）。一项的子任务连续 ENV_STREAK 次因环境故障结束，就按越等越长的窗口冷却它
  （`min(ENV_COOL_BASE_S × 2^k, ENV_COOL_CAP_S)`），冷却中把它从 `autopilot` 的候选与收口闸里摘掉（传 cooldown）、
  不再往它上面烧钱；一次成功或有进展清掉冷却。坏环境里主循环就停着等（按 idle_share 花），把钱留到环境恢复。
  没有坏环境窗口的题组上，它与 auto 逐字相同（冷却从不触发）。

- pool：钱池并行（焚决 26 QY6）。领头的会话读题、列出对象（plan_s）后就停，不在旁边等着花钱；并行会话各钉一道题，
  从题的钱池里各领一份（第一遍：池子按还没轮到的题平分，至少 POOL_MIN_MILLI；之后：池子按还没做出、此刻没人在做的
  题平分），同时至多 POOL_PAR 个。一个会话结束，没花完的回池子，领头的醒一下（POOL_WAKE_S）再派。钱池里不够一份、
  或到了收尾线、或都做出了就停。与 auto 不同：钱不从主循环的预留里借、主循环不在旁边等着花钱、份额不按速度估。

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
# 钱池并行（焚决 26 QY6）：同时至多几个并行会话、一份至少多少钱（与内核 SPAWN_MIN_USD_MILLI 同）、
# 一个会话结束时领头的醒一下要多久
POOL_PAR = 4
POOL_MIN_MILLI = 50
POOL_WAKE_S = 60.0
# 环境冷却（BJ7）：一项的子任务连续这么多次因环境故障结束就冷却它；冷却窗口越等越长（翻倍，封顶）
ENV_STREAK = 2
ENV_COOL_BASE_S = 600.0
ENV_COOL_CAP_S = 1800.0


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
    env_bad_from_s: float = 0.0  # 坏环境窗口从这一刻起
    env_bad_dur_s: float = 0.0  # 坏环境窗口持续这么久（0：没有坏环境窗口，此题组照常）

    def env_down(self, t: float) -> bool:
        """t 这一刻环境坏不坏：在窗口里开始的尝试是环境性失败（起不来、流断、被回收），不是题难。"""
        return self.env_bad_dur_s > 0 and self.env_bad_from_s <= t < self.env_bad_from_s + self.env_bad_dur_s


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
    # 钱比墙钟先到线（焚决 26）：题组同 mixed，钱只够一个会话做到一半的墙钟
    "tight": Setup("tight", (600.0, 1200.0, None, 2400.0, None, 4800.0), budget_milli=1000, rate_milli_h=500),
    # 六道都能做出，但中途有一段长坏环境窗口：量 auto 与 auto-breaker 在环境故障下的差别
    "env-flaky": Setup(
        "env-flaky",
        (600.0, 900.0, 1200.0, 900.0, 1500.0, 1200.0),
        env_bad_from_s=900.0,
        env_bad_dur_s=7200.0,
    ),
}


@dataclass
class Result:
    """一次模拟的读数。时刻都从开题算（秒）。"""

    policy: str
    solved: int = 0
    first_s: float | None = None
    last_s: float | None = None
    end_s: float = 0.0  # 最后一个会话停下的时刻（交付或收尾）
    wasted_s: float = 0.0  # 花在做不出的题上的会话时长（含环境故障烧掉的）
    env_wasted_s: float = 0.0  # 其中因环境故障（起不来、流断、被回收）烧掉的会话时长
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
        env = s.env_down(t)  # 这一道在坏环境窗口里开始：环境性失败，烧掉剩下的时间（不换题）
        need = w.attempt(i)
        took = left if env or need is None or need > left else need
        t += took
        money -= took / H * s.rate_milli_h
        r.session_s += took
        if env:
            r.wasted_s += took
            r.env_wasted_s += took  # 环境故障不留可被接着用的工夫
        else:
            w.spent[i] += took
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
            env = s.env_down(t)  # 这一段在坏环境窗口里开始：环境性失败，烧掉这一段、不算做出
            need = w.attempt(i)
            ok = not env and need is not None and need <= give
            took = need if ok and need is not None else give
            t += took
            money -= took / H * s.rate_milli_h
            r.session_s += took
            if env:
                r.wasted_s += took
                r.env_wasted_s += took
            else:
                w.spent[i] += took
                if s.need_s[i] is None:
                    r.wasted_s += took
                if ok:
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
    env: bool = False  # 在坏环境窗口里开始：环境性失败（起不来、流断、被回收）


def run_auto(s: Setup, seed: int, bf: dict[str, object] | None = None, *, breaker: bool = False) -> Result:
    """主循环 + 自动分派与轮转（`autopilot.hands`）。主循环的预留就是整题的钱；分出去的当场扣，子任务没花完的回来。
    计划只有一项（不拆）时主循环自己做，与 serial 相同。breaker=True 时加环境冷却（BJ7）：一项连续 ENV_STREAK 次
    因环境故障结束就把它从候选里摘掉（传 cooldown），越等越长地冷却；只剩冷却项时主循环就停着等到最早一项解冻，按
    idle_share 花钱，把钱留到环境恢复。没有坏环境窗口时冷却从不触发，与 breaker=False 逐字相同。"""
    p = ap.Params.of(bf or AUTO_LIVE)
    assert p is not None
    name = "auto-breaker" if breaker else "auto"
    n = len(s.need_s)
    if n < ap.FAN_MIN:
        return replace(run_serial(s, seed), policy=name)
    w, r = Work(s, seed), Result(name)
    t, reserve = s.plan_s, s.budget_milli  # 主循环先自己读题、列计划
    main_spent = s.plan_s / H * s.rate_milli_h
    r.session_s = s.plan_s
    tries: dict[int, int] = {}
    stuck: set[int] = set()
    running: list[_Sub] = []
    env_streak: dict[int, int] = {}  # 项（0 起）→ 连续环境故障次数（成功或真失败清零）
    cool_until: dict[int, float] = {}  # 项（0 起）→ 冷却到的时刻
    cool_rounds: dict[int, int] = {}  # 项（0 起）→ 已冷却过几次（退避指数）
    while True:
        cooled = {i + 1 for i, until in cool_until.items() if until > t} if breaker else frozenset()
        items = [ap.Item(i + 1, _state(i, w.done, stuck), f"题{i + 1}") for i in range(n)]
        busy = {x.item + 1 for x in running}
        lend = ap.lendable(reserve, int(main_spent))
        rate = None if s.rate_seen is None else s.rate_milli_h / H * s.rate_seen
        handed = ap.hands(
            items,
            tries,
            busy,
            ttc_s=s.window_s - t,
            reserve=reserve,
            spent=int(main_spent),
            p=p,
            rate=rate,
            cooldown=cooled,
        )
        for h in handed:
            assert h.usd_milli <= ap.lendable(reserve, int(main_spent)) <= lend  # 与内核同一条线
            i = h.item - 1
            reserve -= h.usd_milli
            env = s.env_down(t)  # 在坏环境窗口里开始：环境性失败（不记一次真尝试，tries 不加）
            if not env:
                tries[h.item] = tries.get(h.item, 0) + 1
            need = w.attempt(i)
            stop = min(float(h.wall_s), _money_s(s, h.usd_milli), s.window_s - t)
            ok = not env and need is not None and need <= stop
            running.append(_Sub(i, t, t + (need if ok and need is not None else stop), ok, h.usd_milli, env))
            r.hands += 1
        if not running:
            if breaker and cooled:  # 没有在跑的、只剩冷却项：等到最早一项解冻再派（把钱留到环境恢复）
                room = s.budget_milli - _cost(s, r.session_s)  # 还能 idle 花的钱（≤0 时下面给 0 秒）
                nxt = min(min(u for u in cool_until.values() if u > t), s.window_s, t + _money_s(s, room, s.idle_share))
                if nxt > t:  # 还有钱、也还没到收尾线：空等到最早一项解冻（否则 nxt==t，落到下面收口，不空转）
                    main_spent += (nxt - t) / H * s.rate_milli_h * s.idle_share
                    r.session_s += (nxt - t) * s.idle_share
                    t = nxt
                    continue
            break  # 系统不再交、也没有在跑的（或没钱再等冷却项）：主循环交付（计划闸放行）
        sub = min(running, key=lambda x: x.end)
        running.remove(sub)
        main_spent += (sub.end - t) / H * s.rate_milli_h * s.idle_share  # 主循环等着的这一段
        r.session_s += (sub.end - t) * s.idle_share
        t = sub.end
        took = sub.end - sub.start
        used = _cost(s, took)
        reserve += max(0, sub.allot - used)  # 没花完的回到主循环的预留（分给它的就是它花的上限）
        r.session_s += took
        if not sub.env:
            w.spent[sub.item] += took  # 环境故障不留可被接着用的工夫
        if sub.env:
            r.wasted_s += took
            r.env_wasted_s += took
        elif s.need_s[sub.item] is None:
            r.wasted_s += took
        if sub.ok:
            w.done.add(sub.item)
            stuck.discard(sub.item)
            env_streak.pop(sub.item, None)
            cool_until.pop(sub.item, None)
            cool_rounds.pop(sub.item, None)
            r.solve(sub.item, t)
        else:
            stuck.add(sub.item)
            if sub.env:
                env_streak[sub.item] = env_streak.get(sub.item, 0) + 1
                if breaker and env_streak[sub.item] >= ENV_STREAK:  # 连够次数：冷却它，窗口越等越长
                    k = cool_rounds.get(sub.item, 0)
                    cool_until[sub.item] = t + min(ENV_COOL_BASE_S * 2**k, ENV_COOL_CAP_S)
                    cool_rounds[sub.item] = k + 1
            else:
                env_streak.pop(sub.item, None)  # 真失败（非环境）：连击清零
    r.end_s = t
    r.spent_milli = _cost(s, r.session_s)
    return r


def run_auto_breaker(s: Setup, seed: int) -> Result:
    """auto 加环境冷却（BJ7）。"""
    return run_auto(s, seed, breaker=True)


def run_pool(s: Setup, seed: int, par: int = POOL_PAR) -> Result:
    """钱池并行（焚决 26 QY6）：领头的列出对象后停下；并行会话各钉一道题、从钱池各领一份，同时至多 par 个。"""
    n = len(s.need_s)
    w, r = Work(s, seed), Result("pool")
    t = s.plan_s
    pool = s.budget_milli - _cost(s, s.plan_s)  # 领头的读题、列对象那一段
    r.session_s = s.plan_s
    first = list(range(n))  # 第一遍还没轮到的
    running: list[_Sub] = []
    while True:
        busy = {x.item for x in running}
        while len(running) < par and t < s.window_s:
            if first:
                i, share = first[0], pool // len(first)
            else:
                open_ = [j for j in range(n) if j not in w.done and j not in busy]
                if not open_:
                    break
                i, share = open_[0], pool // len(open_)
            share = min(share, pool)
            if share < POOL_MIN_MILLI:
                break
            if first:
                first.pop(0)
            pool -= share
            env = s.env_down(t)
            need = w.attempt(i)
            stop = min(_money_s(s, share), s.window_s - t)
            ok = not env and need is not None and need <= stop
            running.append(_Sub(i, t, t + (need if ok and need is not None else stop), ok, share, env))
            busy.add(i)
            r.hands += 1
        if not running:
            break
        sub = min(running, key=lambda x: x.end)
        running.remove(sub)
        t = sub.end
        took = sub.end - sub.start
        pool += max(0, sub.allot - _cost(s, took))  # 没花完的回池子
        r.session_s += took
        if sub.env:
            r.wasted_s += took
            r.env_wasted_s += took
        else:
            w.spent[sub.item] += took
            if s.need_s[sub.item] is None:
                r.wasted_s += took
        if sub.ok:
            w.done.add(sub.item)
            r.solve(sub.item, t)
        if len(w.done) == n:
            break
        wake = min(POOL_WAKE_S, max(0.0, s.window_s - t))  # 领头的醒一下，看要不要再派（池子付不起就不醒）
        if pool >= _cost(s, wake):
            pool -= _cost(s, wake)
            r.session_s += wake
    r.end_s = max([t, *(x.end for x in running)])
    r.spent_milli = _cost(s, r.session_s)
    return r


def _state(i: int, done: set[int], stuck: set[int]) -> str:
    return "done" if i in done else "stuck" if i in stuck else "todo"


POLICIES: dict[str, Callable[[Setup, int], Result]] = {
    "serial": run_serial,
    "switch": run_switch,
    "auto": run_auto,
    "auto-breaker": run_auto_breaker,
    "pool": run_pool,
}


def shuffled(s: Setup, seed: int) -> Setup:
    """题的次序按种子打乱：编排事先不知道哪道容易（serial 按次序做，次序对它最要紧）。"""
    order = list(s.need_s)
    random.Random(f"order:{seed}").shuffle(order)
    return replace(s, need_s=tuple(order))


def table(s: Setup, seeds: Sequence[int], shuffle: bool = False) -> dict[str, dict[str, float]]:
    """每种编排在这些种子上的平均读数。shuffle：每个种子把题的次序打乱一次（几种编排用同一个次序）。
    second_min：做出第二道的时刻（只算做出两道以上的种子），second_n 是这样的种子有几个。"""
    out: dict[str, dict[str, float]] = {}
    for name, fn in POLICIES.items():
        rs = [fn(shuffled(s, k) if shuffle else s, k) for k in seeds]
        firsts = [x.first_s for x in rs if x.first_s is not None]
        seconds = [sorted(x.solved_at.values())[1] for x in rs if x.solved >= 2]
        out[name] = {
            "solved": statistics.fmean(x.solved for x in rs),
            "first_min": statistics.fmean(firsts) / 60 if firsts else float("nan"),
            "second_min": statistics.fmean(seconds) / 60 if seconds else float("nan"),
            "second_n": float(len(seconds)),
            "end_min": statistics.fmean(x.end_s for x in rs) / 60,
            "wasted_share": statistics.fmean(x.wasted_s / x.session_s if x.session_s else 0.0 for x in rs),
            "env_share": statistics.fmean(x.env_wasted_s / x.session_s if x.session_s else 0.0 for x in rs),
            "spent_milli": statistics.fmean(x.spent_milli for x in rs),
        }
    return out


def render(s: Setup, rows: dict[str, dict[str, float]], seeds: int, shuffle: bool = False) -> str:
    head = (
        f"题组 {s.name}：{len(s.need_s)} 道，收尾线 {s.window_s / 60:.0f} 分钟，钱 {s.budget_milli} 毫美元，"
        f"每个会话每小时 {s.rate_milli_h} 毫美元，种子 {seeds} 个" + ("，题序按种子打乱" if shuffle else "")
    )
    lines = [head, "编排          解出   首解(分)  第二道(分)  停下(分)  耗在做不出的  其中坏环境  花费(毫美元)"]
    for name, x in rows.items():
        lines.append(
            f"{name:<12} {x['solved']:>5.2f}  {x['first_min']:>8.1f}  {x['second_min']:>10.1f}  {x['end_min']:>8.1f}  "
            f"{x['wasted_share']:>11.0%}  {x['env_share']:>9.0%}  {x['spent_milli']:>11.0f}"
        )
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    a = argparse.ArgumentParser(prog="paoding_eval.sim", description="离线模拟赛：几种编排在合成题组上的对比")
    a.add_argument("--seeds", type=int, default=20)
    a.add_argument("--setup", choices=sorted(SETUPS), action="append", help="缺省全部")
    a.add_argument("--rate", type=int, help="每个会话每小时花多少毫美元（缺省按题组）；越大钱越紧")
    a.add_argument("--shuffle", action="store_true", help="每个种子打乱题序（编排事先不知道哪道容易）")
    args = a.parse_args(argv)
    for name in args.setup or list(SETUPS):
        s = SETUPS[name] if args.rate is None else replace(SETUPS[name], rate_milli_h=args.rate)
        print(render(s, table(s, range(args.seeds), args.shuffle), args.seeds, args.shuffle))
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
