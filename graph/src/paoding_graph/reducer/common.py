"""reducer 各事件族共用的部分：结果类型、配置、空状态，以及提议体里反复出现的几种形状的解析。"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from .. import cards
from .. import refmodel as rm
from ..parse import BadBody, Obj
from ..practice import PracticePolicy
from ..resources import RESOURCE_REQUESTABLE, external_resources, rule_target, span_like
from ..state import Actor, Amount, Body, Check, Event, Fact, Intent, JudgeEntry, ScopeRule, State
from ..work import OPEN_SHIFT_CEILING

RISKS = ("r0", "r1", "r2")


RISK_RANK = {r: i for i, r in enumerate(RISKS)}
WALL_MODES = ("elapsed", "spend")
EXEC_MODELS = ("continuous",)  # 开题时可抄入的执行模型；没有这个字段的题是班次模型
RiskRow = dict[str, Any]  # 设置层风险表的一行 {resource, pattern, actions, risk}


_HEX64 = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True)
class ReadonlyAllow:
    """人维护的只读白名单（地图 Q36，设置 grants.readonly_allow）：开放道的扩权申请命中即由图服务自动批。
    rows 是 (resource, pattern)，pattern 按 fnmatch 匹配；版本取设置存储的版本，摘要是白名单本身的。"""

    rows: tuple[tuple[str, str], ...]
    version: int
    digest: str

    def stamp(self) -> dict[str, Any]:
        return {"version": self.version, "digest": self.digest}


@dataclass(frozen=True)
class Ok:
    body: Body


@dataclass(frozen=True)
class Reject:
    code: str
    detail: str = ""
    card: tuple[str, str] | None = None  # stale_view 时所指的卡 (kind, target)；服务层据此附上链头的最新卡片


@dataclass(frozen=True)
class Config:
    judges: dict[str, JudgeEntry] = field(default_factory=dict)  # judge_id → {version, grade, kind, max_cost}
    external_resources: frozenset[str] = field(default_factory=external_resources)  # 取自 resources.py 登记表
    cheap_judge_max_cost: float = 0.05  # "廉价判官"阈值（美元），配置项
    fact_quota: int = 20  # 每个任务（会话）的写入配额
    intent_quota: int = 8
    intent_budget_usd_milli: tuple[int, int] = (1, 10_000_000)  # add_intent 预算区间
    # 单题硬顶（宪章 03 §5、一句话开题内核增量 14）：所有开题的预算上限，None 即不设。由设置存储给出，
    # 组装根在设置变更时整体替换 Config；校验结果连同设置摘要写进事件体，重放不读设置
    open_cap_usd_milli: int | None = None
    open_cap_wall_s: int | None = None
    settings: tuple[int, str] | None = None  # 设置存储当时的 (版本, 摘要)，开题时抄进事件体（宪章 D5）
    # 焚决 F3（FJ5，体质修炼）：此刻生效的功法 (品阶, 摘要)，开题时抄进事件体；席位 → 会话形态 "id@ver"，
    # 领租约时抄进事件体。都由组装根从功法清单（paoding_fenjue）取来；内核不认识任何一团火，只抄不解释
    gongfa: tuple[int, str] | None = None
    forms: tuple[tuple[str, str], ...] = ()
    # 体质修炼 003（T4-3、T4-4）：功法存档里每一版的 (摘要, 品阶, 席位 → 形态表)。领租约时按题生效的那一版抄形态；
    # 人改钉（repin）只许改到表里有的版本。空即 F3 原样（形态照抄 forms，不收 repin）
    gongfa_archive: tuple[tuple[str, int, tuple[tuple[str, str], ...]], ...] = ()
    # 练习道信封（一句话开题增量 13、15）：None 即本部署不接受 lane=practice 的开题。版本与摘要开题时抄进事件体
    practice: PracticePolicy | None = None
    # 运行时扩权（runtime-grants §4、§10.3）：设置层 grants 节与风险表，由组装根在设置变更时整体替换 Config。
    # runtime 关时只接受随 needs_scope 而来的申请（图服务自己追加）；风险表未命中按 r2
    grants_runtime: bool = False
    grants_auto_practice: bool = True
    risk_table: tuple[RiskRow, ...] = ()
    scope_request_quota: int = 4  # 每个会话的扩权申请数
    # 只读白名单（地图 Q36）：None 或空即开放道的扩权一事一卡（缺省）
    readonly_allow: ReadonlyAllow | None = None
    # 时限与花费分开（external-verdict §5.6）：elapsed 为旧行为（哮天犬按开题墙钟关题）；spend 时 budget.wall_s 只管
    # 花费墙钟，另由 deadline 与题的最长存活 life_s 兜底。开题时把取值抄进事件体，重放不读设置
    wall_mode: str = "elapsed"
    life_s: int = 7 * 86400
    # 设置层已登记的模型档案名（宪章 03 §3.1）：开题的 prefs.model 只能取其中之一；空即本部署不接受任务级模型偏好
    model_profiles: frozenset[str] = frozenset()
    # 开放道交付后闲置多久自动关（地图 Q33，设置 lanes.idle_close_days）：开放道开题时抄进事件体；None 即不抄。
    # 没抄入的题（更早的日志）不闲置自动关
    idle_close_s: int | None = 7 * 86400
    # 开放道交付后的复核（地图 Q34，设置 lanes.review）：开着时开放道开题抄入 review: true。缺省关：
    # 由组装根按设置打开（复核会话的形态在功法里，没装上就不该派）
    review_open: bool = False
    # 执行模型（体质修炼 006-1，设置 lanes.exec_model）：continuous 时开放道开题抄入 exec_model: "continuous"
    # （做到做完为止，docs/design/fenjue/17-exec-model.md）；None 即不抄，题照班次模型走。在途题不随设置变
    exec_model: str | None = None
    # 端口段与整台主机的形状开关（体质修炼 006-8）：开着时，做完模型的题上人写的 `主机:低-高`、`主机:*` 才收。
    # 缺省关：只有任务级环境的出口网关执行得了这两种，适配层接上任务级环境的那一份（1e）由组装根打开
    scope_spans: bool = False


def empty_state() -> State:
    return {
        "problems": {},
        "artifacts": {},
        "facts": {},
        "intents": {},
        "requests": {},
        "verdicts": [],
        "content_keys": {},
        "revoked": [],
        "approvals": {},
        "lease_seqs": {},
        "abandoned": [],
        "leases": {},
        "hints": {},
        "costs": [],
        "now": 0,
        "seq": 0,
    }


# ---------- 盖一段端口的规则（体质修炼 006-8）----------

SPANS_OFF = "端口段与整台主机（主机:低-高、主机:*）在设置里关着"
SPANS_HUMAN = "端口段与整台主机只能由人写：这里写明端口"
SPANS_MODEL = "端口段与整台主机只在做到做完为止的题上可写"


def spans_refusal(cfg: Config, continuous_task: bool, by_human: bool = True) -> Reject | None:
    """这一处收不收盖一段端口的规则（体质修炼 006-8）。只收人写的；形状开关开着；题是做完模型的
    （只有任务级环境的出口网关执行得了，班次模型的沙箱是逐个端口开的）。不收时返回拒绝。"""
    if not by_human:
        return Reject("schema_error", SPANS_HUMAN)
    if not cfg.scope_spans:
        return Reject("not_enabled", SPANS_OFF)
    return None if continuous_task else Reject("schema_error", SPANS_MODEL)


def spans_fault(rules: Sequence[ScopeRule], no: Reject | None) -> Reject | None:
    """rules 里盖一段端口的规则：这一处不收（no 是 spans_refusal 给的拒绝）就拒；收的话写得不对也拒。"""
    for r in rules:
        if span_like(r["resource"], r["pattern"]):
            if no is not None:
                return no
            if rule_target(r["resource"], r["pattern"]) is None:
                return Reject(
                    "schema_error",
                    f"{r['resource']} 的端口段写作 主机:低-高（低小于高）或 主机:*，主机不带通配：{r['pattern']!r}",
                )
    return None


def shape_fault(rules: Sequence[ScopeRule]) -> Reject | None:
    """有地址形状的资源（net）：地址三种形状都不是的，拒，写明该怎么写。盖一段端口的两种由 spans_fault 管，
    这里只看其余的。不在开题时拒的话，题开得出来，起环境时才报错，人看到的是一道起不来的题。"""
    for r in rules:
        if r["resource"] in RESOURCE_REQUESTABLE and not span_like(r["resource"], r["pattern"]):
            if rule_target(r["resource"], r["pattern"]) is None:
                return Reject(
                    "schema_error",
                    f"{r['resource']} 的地址写作 主机:端口、主机:低-高 或 主机:*（主机写明一台、不带通配与空白，"
                    f"端口 1 到 65535）：{r['pattern']!r}",
                )
    return None


def open_scope_fault(scope: Sequence[ScopeRule], accept: str, cfg: Config) -> Reject | None:
    """开题时写下的范围（open_problem）的三道检查，依次：
    - 端口段与整机通配只在将抄入 exec_model 的题上、开关开着时收（006-8）；
    - 三种形状都不是的 net 地址拒；
    - 班次模型的开放道题，风险高于会话上限的规则拒：写进来也连不上（体质修炼 007）。"""
    cont = accept == "open" and cfg.exec_model is not None
    ceiling = OPEN_SHIFT_CEILING if accept == "open" and not cont else None
    return spans_fault(scope, spans_refusal(cfg, cont)) or shape_fault(scope) or ceiling_fault(scope, ceiling)


def ceiling_fault(rules: Sequence[ScopeRule], ceiling: str | None) -> Reject | None:
    """开题时写下的规则里风险高于这道题会话上限的（ceiling 是 work.open_ceiling 那一档；None 即不查）：拒，
    写明该怎么写。不在开题时拒的话，题开得出来，规则永远连不上，智能体申请拿到的是“开不了”（cz 2026-12-06）。"""
    if ceiling is None:
        return None
    for r in rules:
        if RISK_RANK[r["risk"]] > RISK_RANK[ceiling]:
            return Reject(
                "schema_error",
                f"{r['resource']} {r['pattern']!r} 写的是 {r['risk']}：这道题的会话只开 {ceiling} 及以下的规则，"
                f"写进来也连不上。写成 {ceiling}，或走起草按风险表定档；非用 {r['risk']} 不可，"
                "就在设置里把执行模型换成做到做完为止（lanes.exec_model = continuous）再开",
            )
    return None


# ---------- 解析：提议体里反复出现的几种形状 ----------


def _rule(r: Obj, stated: bool = False) -> ScopeRule:
    """stated：开题时写下的规则，可以带来源 from（体质修炼 006-7：题面里字面出现的地址，出自题面的哪里）。
    别处（Intent 的 needs_scope、预览）给了也不留。"""
    risk = r.string("risk", "r2")  # 缺省 r2
    if risk not in RISKS:
        raise BadBody(f"risk 非法：{risk}")
    out: ScopeRule = {
        "resource": r.text("resource"),
        "pattern": r.text("pattern"),
        "actions": r.texts("actions"),
        "risk": risk,
    }
    if stated and "from" in r:
        f = r.child("from")
        if not {"start", "end", "sentence"} <= f.keys() <= {"start", "end", "sentence", "picked"}:
            raise BadBody("规则的 from 字段为 start、end、sentence，可选 picked")
        start, end, sentence = (f.raw[k] for k in ("start", "end", "sentence"))
        if any(type(x) is not int for x in (start, end, sentence)):  # 这是新字段，不沿用“整数值的字符串也收”
            raise BadBody("规则的 from：start、end、sentence 须为整数")
        if not 0 <= start < end or sentence < 1 or f.raw.get("picked", True) is not True:
            raise BadBody("规则的 from：0 ≤ start < end，sentence 从 1 起，picked 只在为真时给")
        out["from"] = {"start": start, "end": end, "sentence": sentence}
        if "picked" in f:
            out["from"]["picked"] = True
    return out


MAX_CONTROL_INPUTS = 8


def _check(c: Obj, observation: bool = False, goal: bool = False) -> Check:
    """判据。observation：这是观察类论断的判据，才接受对照 `control`（§3.3.3，N1 提前）。
    goal：Goal 的判据，才接受外部裁决的绑定单 `binding`（external-verdict §5.2）。"""
    extra = c.keys() - {"judge_id", "spec_ref", "expect", "sealed", "control", "binding"}
    if extra:
        raise BadBody(f"check 多余字段 {sorted(extra)}")
    out: Check = {"judge_id": c.string("judge_id")}
    if "control" in c:
        if not observation:
            raise BadBody("check.control 只用于观察类论断的判据")
        ctl = c.child("control")
        if ctl.keys() != {"inputs"}:
            raise BadBody("check.control 只有 inputs 一个字段（对象形式的对照参数未启用）")
        inputs = ctl.strings("inputs")
        if not 1 <= len(inputs) <= MAX_CONTROL_INPUTS or len(set(inputs)) != len(inputs):
            raise BadBody(f"control.inputs 须为 1 到 {MAX_CONTROL_INPUTS} 个互不相同的 ArtifactId")
        out["control"] = {"inputs": inputs}
    if "binding" in c:
        if not goal:
            raise BadBody("check.binding 只用于 Goal 的判据")
        b = c.child("binding")
        if b.keys() != {"connector", "task", "max_submissions"}:
            raise BadBody("binding 须为 {connector, task, max_submissions}")
        n = b.get("max_submissions")
        if type(n) is not int or n < 1:
            raise BadBody("binding.max_submissions 须为正整数")
        out["binding"] = {"connector": b.string("connector"), "task": b.string("task"), "max_submissions": n}
    if "spec_ref" in c:
        out["spec_ref"] = c.string("spec_ref")
    if "expect" in c:
        out["expect"] = c.get("expect")
    if "sealed" in c:
        out["sealed"] = []
        for v in c.children("sealed"):
            if v.keys() != {"vault", "digest"} or not _HEX64.match(v.string("digest")):
                raise BadBody("sealed 必须是 VaultRef{vault, digest}")
            out["sealed"].append({"vault": v.text("vault"), "digest": v.string("digest")})
    return out


def _amount(b: Obj) -> Amount:
    """租约的预留：三条轨都取整，不能为负。"""
    out: Amount = {"usd_milli": b.integer("usd_milli"), "wall_s": b.integer("wall_s", 0)}
    if b.get("tokens") is not None:
        out["tokens"] = b.integer("tokens")
    if out["usd_milli"] < 0 or out["wall_s"] < 0 or out.get("tokens", 0) < 0:
        raise BadBody("预算不能为负")
    return out


def _ref(state: State, pid: str, ref: str, what: str) -> Reject | None:
    """引用的 Artifact 必须存在且属于本题。"""
    a = state["artifacts"].get(ref)
    if a is None:
        return Reject("unknown_ref", f"{what} {ref} 不存在")
    if a["problem_id"] != pid:
        return Reject("scope_mismatch", f"{what} {ref} 属于别题")
    return None


def _node(state: State, node_id: str) -> Fact | Intent | None:
    return state["facts"].get(node_id) or state["intents"].get(node_id)


def _session_count(nodes: dict[str, Fact] | dict[str, Intent], session: str | None) -> int:
    return sum(1 for x in nodes.values() if session and x["session"] == session)


# ---------- 人的决定绑定所见（§3.1.9、HMI H2） ----------


def _seen(state: State, pid: str, kind: str, target: str, body: Obj) -> Body | Reject:
    """决策操作带 seen {seq, card_hash}：在当前状态（链头）重算这张卡的投影哈希，不等即 stale_view。

    seq 只留作审计，不参与比较；哈希按卡片范围计算，与这张卡无关的事件不会让它过期。"""
    seen = body.get("seen")
    if not (
        isinstance(seen, dict)
        and set(seen) == {"seq", "card_hash"}
        and isinstance(seen["card_hash"], str)
        and _HEX64.match(seen["card_hash"])
        and type(seen["seq"]) is int
        and seen["seq"] >= 0
    ):
        return Reject("schema_error", "决策操作须带 seen {seq, card_hash}")
    card = cards.card_object(state, pid, kind, target)
    if card is None:
        return Reject("unknown_ref", f"没有 {kind} 卡 {target}")
    if rm.validate_decision(seen["card_hash"], card) != "ok":
        return Reject("stale_view", f"{kind} 卡 {target} 在你查看之后已变化", (kind, target))
    return {"seq": seen["seq"], "card_hash": seen["card_hash"]}


def _reason(body: Obj) -> str:
    return body.text("reason").strip() if body.get("reason") is not None else ""


Validator = Callable[[State, Actor, str, Obj, Config], "Ok | Reject"]
TimedValidator = Callable[[State, Actor, str, Obj, Config, int], "Ok | Reject"]
Applier = Callable[[State, Event], None]  # 就地改写 apply 交来的浅副本：只替换被改动的集合，不改入参的任何对象
