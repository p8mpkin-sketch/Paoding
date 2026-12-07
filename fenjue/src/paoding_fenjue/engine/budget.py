"""预算先验（docs/design/fenjue/09-engine.md §5）与单一预算账（15 第 3.2 节机制三，18 号计划的 K2b-1）。

先验是可插拔数据源，设计与测试阶段用占位表。真实数据由设置层的预算先验数据源注入（与一句话开题同一个接口），
键为“方案分析 / 模式 / 大小分档”。**不读任何本机题库或校准目录。** 这里的数全是〔占位〕。

三级预算里，整题一级归体质 T3（端点代理计量、到顶拒绝），引擎只做每步与每单元两级：每步按 `STAGE_SHARE` 分，
到了就收尾当前单元、带检查点部分交付。

单一预算账（`Ledger`）：一本账、一个单位（金额，与记账同一张价表），每一次模型调用都先在账上预留、放行，回来
再按实际用量结算。账内按用途（S3、S4、S5）分份额，份额就是 `STAGE_SHARE`，前面的步骤借不走后面的；另有一道
总额的闸。token 数与调用次数只作读数。
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from . import pills
from .dan import ROLES, BudgetExhausted

STAGE_SHARE = {"S3": 0.45, "S4": 0.35, "S5": 0.20}
DRY_RUN_SHARE = 0.5
MARGIN = 0.2


class Prior(Protocol):
    def tokens(self, tier: str) -> dict[str, tuple[int, int]]: ...

    def price(self) -> dict[str, tuple[int, int]]: ...


@dataclass(frozen=True)
class Placeholder:
    """09 §5.2 的占位表：每次运行按步的 token 上限（入 / 出），与按档位的每百万 token 价格（千分之一美元）。"""

    def tokens(self, tier: str) -> dict[str, tuple[int, int]]:
        reader = {"S": (150_000, 15_000), "M": (300_000, 30_000), "L": (450_000, 45_000), "XL": (600_000, 60_000)}
        main = {"S": (375_000, 30_000), "M": (875_000, 50_000), "L": (1_580_000, 70_000), "XL": (2_200_000, 80_000)}
        return {
            "S3.light": reader[tier],
            "S3.heavy": main[tier],
            "S4.heavy": (352_000, 24_000),  # 每候选
            "S4.mid": (20_000, 4_000),
            "S5.heavy": (225_000, 10_000),
            "S5.mid": (20_000, 4_000),
        }

    def price(self) -> dict[str, tuple[int, int]]:
        return {"light": (250, 1_250), "mid": (1_000, 5_000), "heavy": (5_000, 25_000)}


def cost_usd_milli(prior: Prior, tier: str, tokens_in: int, tokens_out: int) -> int:
    pin, pout = prior.price()[tier]
    return (tokens_in * pin + tokens_out * pout) // 1_000_000


def run_budget(prior: Prior, size_tier: str, n_candidates: int, *, dry_run: bool = False) -> int:
    """一次运行的预算（千分之一美元）：Σ 档位 (入 × 价_入 + 出 × 价_出) × (1 + 余量)。缓存读价先不计（占位）。"""
    t = prior.tokens(size_tier)
    total = 0
    for key, (tin, tout) in t.items():
        step, tier = key.split(".")
        n = n_candidates if step in ("S4", "S5") else 1
        total += cost_usd_milli(prior, tier, tin * n, tout * n)
    total = int(total * (1 + MARGIN))
    return int(total * DRY_RUN_SHARE) if dry_run else total


def stage_cap(total: int, step: str) -> int:
    return int(total * STAGE_SHARE[step])


# ---------------------------------------------------------------- 单一预算账


class LedgerFull(BudgetExhausted):
    """账在调用之前拒绝：这一次的预留放不进它用途的份额，或放不进总额。与端点代理到顶同一种停法（停在当前单元、
    存检查点、部分交付），停的原因照「这道题的预算用完」报；是账拒的，簿记里另记一条（`ledger.refused`）。"""

    def __init__(self, purpose: str, need: int, room: int) -> None:
        why = f"预算账拒绝了这一次调用（{purpose}：要预留 {need}，只剩 {room}，单位千分之一美元）"
        super().__init__("problem", why)
        self.purpose, self.need, self.room = purpose, need, room


@dataclass(frozen=True)
class Ticket:
    """一次调用在账上的预留：输入按上界估、输出按这次调用的输出上限算（单位：千分之一美元的百万分之一）。"""

    purpose: str
    tier: str
    micro_in: int
    micro_out: int
    tokens_in: int  # 估的输入 token 上界（回来时拿实际的比，超了就记一次「估低了」）
    tokens_out: int  # 这次调用的输出上限

    @property
    def micro(self) -> int:
        return self.micro_in + self.micro_out


def estimate(role: str, key: str, payload: Mapping[str, Any], form: str) -> tuple[int, int]:
    """一次调用的 (输入 token 的上界, 输出上限)。输入按真正发出去的系统提示与用户消息的字节数算（一个 token 至少
    一个字节），与驱动程序用同一个渲染函数（`pills.render`）；输出上限就是那次请求的 `max_tokens`。
    模板不认识（只有测试里的假载荷会这样）就按载荷的字节数估输入、按各模板里最大的输出上限估输出。"""
    try:
        req = pills.render(role, key, payload, form)
        return len(req.system.encode()) + len(req.user.encode()), req.max_tokens
    except Exception:  # noqa: BLE001  渲染不了也要有一个上界：不能因为估不出来就绕过账
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str).encode()
        return len(raw), max(pills.MAX_TOKENS.values())


@dataclass
class Ledger:
    """单一预算账。已结算的数不另存：就是检查点里的 `spent`（`by_step` 加不足一个单位的零头 `spend_carry`），
    所以接着做时账自然接上。这里另记两样还没结算的：在途的预留（`inflight`），与已经回来、它所在的单元还没收尾
    结算的实际用量（`back`，按用途与档位记 token）。账内的数以「千分之一美元的百万分之一」为单位（价表是每百万
    token 的千分之一美元，token × 单价正好是这个单位），对外报的都换回千分之一美元。

    闸（`reserve`）：这一次的输入预留放得进它用途的份额、也放得进总额，才放行，并把输入与输出上限一起记成在途；
    带 `floor` 的调用连输出上限一起要放得进「份额减去留的那一份」。放行之后花费最多超出上限一次调用的输出上限：
    每次放行时「已结算 + 已回来 + 在途 + 这次的输入」不超过上限，实际用量又不超过预留（输入估的是上界、输出有
    上限），所以任何时刻「已结算 + 已回来 + 在途」不超过上限加最后放行的那一次的输出上限。并发也一样：在途的
    每一次都按输入加输出上限占着。

    `on` 为假是回退开关（`Limits.budget_lines`）：账不拦，只记读数，回到原来的三条线。"""

    total: Callable[[], int]  # 总额（千分之一美元）：引擎簿记里的 `budget_usd_milli`，追加预算后跟着变
    settled: Callable[[str], int]  # 某个用途已结算的数（千分之一美元的百万分之一）
    price: Callable[[str], tuple[int, int]]  # 档位 → (每百万输入 token 价, 每百万输出 token 价)
    form: str  # 会话形态：估输入时按它取系统提示（与驱动程序同一份）
    on: bool = True
    inflight: dict[str, int] = field(default_factory=dict)
    back: dict[tuple[str, str], list[int]] = field(default_factory=dict)  # (用途, 档位) → [入, 出]
    seen: set[tuple[str, str]] = field(default_factory=set)  # 这个进程里回来过的 (用途, 键)：取自备忘的不重记
    refused: list[dict[str, Any]] = field(default_factory=list)
    under: list[dict[str, Any]] = field(default_factory=list)  # 实际用量超过预留的那几次（键、估的、实际的）
    unlabeled: list[str] = field(default_factory=list)  # 没标用途、按当前步骤记账的调用的键（应当总是空的）
    lock: threading.RLock = field(default_factory=threading.RLock)

    def cap(self, purpose: str) -> int:
        return stage_cap(int(self.total()), purpose)

    def _micro(self, tier: str, tin: int, tout: int) -> int:
        pin, pout = self.price(tier)
        return tin * pin + tout * pout

    def _back(self, purpose: str) -> int:
        return sum(self._micro(t, *v) for (p, t), v in self.back.items() if p == purpose)

    def _committed(self, purpose: str) -> int:
        return self.settled(purpose) + self._back(purpose) + self.inflight.get(purpose, 0)

    def room(self, purpose: str) -> int:
        """这个用途还剩多少（千分之一美元）：份额减已结算、已回来、在途。后两样为零时与原来按步的份额算法逐位相同。"""
        with self.lock:
            extra = self._back(purpose) + self.inflight.get(purpose, 0)
            return self.cap(purpose) - self.settled(purpose) // 1_000_000 - -(-extra // 1_000_000)

    def admit(self, purpose: str, role: str, key: str, payload: Mapping[str, Any], floor: int = 0) -> Ticket | None:
        """调用之前：估这一次、在账上预留，放不下就拒（`LedgerFull`）。回退开关开着时不拦，交回 None。
        floor：这个用途里这一次不许动的那一份（千分之一美元），留给同一用途里后面的步骤。"""
        if not self.on:
            return None
        tier = ROLES[role]
        pin, pout = self.price(tier)
        tin, tout = estimate(role, key, payload, self.form)
        t = Ticket(purpose, tier, tin * pin, tout * pout, tin, tout)
        self.reserve(t, floor)
        return t

    def reserve(self, t: Ticket, floor: int = 0) -> None:
        """放得下才放行：已占的加上这一次的输入，不超过它用途的份额、也不超过总额。带 floor 的（留给同一用途里
        后面步骤的那一份）更严：连这一次的输出上限一起，都要放得进「份额减去留的那一份」里——留的那一份一点也不动。"""
        with self.lock:
            cap_p = self.cap(t.purpose) * 1_000_000
            have_p = self._committed(t.purpose)
            have_all = sum(self._committed(p) for p in STAGE_SHARE)
            gates = [(cap_p, have_p, t.micro_in), (int(self.total()) * 1_000_000, have_all, t.micro_in)]
            if floor > 0:
                gates.append((cap_p - floor * 1_000_000, have_p, t.micro))
            for room, have, this in gates:
                if have + this > room:
                    left = max(0, room - have) // 1_000_000
                    want = -(-t.micro // 1_000_000)
                    self.refused.append({"purpose": t.purpose, "need": want, "room": left})
                    raise LedgerFull(t.purpose, want, left)
            self.inflight[t.purpose] = self.inflight.get(t.purpose, 0) + t.micro

    def release(self, t: Ticket) -> None:
        with self.lock:
            left = self.inflight.get(t.purpose, 0) - t.micro
            if left:
                self.inflight[t.purpose] = left
            else:
                self.inflight.pop(t.purpose, None)

    def returned(self, t: Ticket, key: str, tokens_in: int, tokens_out: int, cached: bool) -> None:
        """调用回来了：放掉预留，记下实际用量（等它所在的单元收尾时由 `settle` 结算）。取自备忘的那次若在这个进程里
        已经记过（同一用途、同一个键），不再记第二次；实际用量超过预留的记一条「估低了」。"""
        with self.lock:
            self.release(t)
            if cached and (t.purpose, key) in self.seen:
                return
            self.seen.add((t.purpose, key))
            row = self.back.setdefault((t.purpose, t.tier), [0, 0])
            row[0] += tokens_in
            row[1] += tokens_out
            if not cached and (tokens_in > t.tokens_in or tokens_out > t.tokens_out):
                row_u = {"key": key, "estimate": [t.tokens_in, t.tokens_out], "actual": [tokens_in, tokens_out]}
                self.under.append(row_u)

    def settle(self, purpose: str, tier: str, tokens_in: int, tokens_out: int) -> None:
        """单元收尾、花费记进检查点时：从「已回来」里减掉同样多（减到零为止）。"""
        with self.lock:
            row = self.back.get((purpose, tier))
            if row is None:
                return
            row[0], row[1] = max(0, row[0] - tokens_in), max(0, row[1] - tokens_out)
            if not any(row):
                del self.back[(purpose, tier)]

    def unsettled(self, purpose: str) -> list[tuple[str, int, int]]:
        """回来了、却没有哪个单元结算的用量（档位, 入, 出）：可省的调用被账拒了、它所在的那一轮整个放弃时会这样。
        交回之后由引擎照常记进花费（`Engine._spend`），不让真花了的钱漏记。"""
        with self.lock:
            return [(t, v[0], v[1]) for (p, t), v in sorted(self.back.items()) if p == purpose and any(v)]

    def spent(self) -> int:
        """已结算的总数（千分之一美元）：与检查点里 `spent.usd_milli` 同一个算法（各用途分别进位后相加）。"""
        return sum(self.settled(p) // 1_000_000 for p in STAGE_SHARE)

    def summary(self) -> dict[str, Any]:
        """账的读数：开没开、上限、已花（已结算）、各用途的份额与已花、被拒的几次、估低了的几次。"""
        with self.lock:
            return {
                "on": self.on,
                "cap": int(self.total()),
                "spent": self.spent(),
                "by_step": {p: {"cap": self.cap(p), "spent": self.settled(p) // 1_000_000} for p in STAGE_SHARE},
                "refused": list(self.refused),
                "under_estimated": list(self.under),
                "unlabeled": len(self.unlabeled),
            }
