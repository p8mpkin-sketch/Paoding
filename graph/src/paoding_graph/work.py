"""日志上的派生量：Intent 的完整状态、/work、预算账本投影、图服务自己追加的事件（§3.1.2、§3.5.2）。

全部是状态的纯函数，不读时钟、不做 IO、不调用模型。时钟是参数 `ts`（服务层给出的"现在"）或 state["now"]。
等级相关的判断一律经 levels.py 调用参考模型的副本，这里不重写等级语义。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypedDict, cast

from . import levels as lv
from . import refmodel as rm
from .state import Lease, Request, ScopeRequest, ScopeRule, State

TASK_KINDS = ("bootstrap", "reason", "explore")
OPEN_RELAYS = 5  # 开放道：未交付时最多接力几个求解会话，用完转人（docs/design/open-lane/ §3.2）
FAIL_OUTCOMES = ("failed", "nothing", "budget_exhausted", "expired")
MAX_ATTEMPTS = 2  # Intent 回到 open 并累计尝试次数，两次后放弃（§3.4.4）
MARKS = (50, 80)


# ---------- 租约 ----------


def leases_of(state: State, pid: str) -> list[Lease]:
    return [l for l in state["leases"].values() if l["problem_id"] == pid]


def active_leases(state: State, pid: str) -> list[Lease]:
    if pid in state["problems"] and state["problems"][pid]["closed"]:
        return []
    return [l for l in leases_of(state, pid) if l["active"]]


def in_flight(state: State, pid: str, kind: str, target: str | None = None) -> Lease | None:
    for l in active_leases(state, pid):
        if l["kind"] == kind and l.get("target") == target:
            return l
    return None


# ---------- 资源占用（v1.5 增量 11，规格 4.1） ----------

_RANK = {"r0": 0, "r1": 1, "r2": 2}


def requests(state: State) -> dict[str, ScopeRequest]:
    """扩权申请（runtime-grants §4.1）；第一条申请之前状态里没有这个键。"""
    return state.get("scope_requests", {})


def active(scope: list[ScopeRule]) -> list[ScopeRule]:
    """已批未撤的规则：执行层只编译这些（撤销的规则留在原位，下标不变）。"""
    return [r for r in scope if "revoked" not in r]


def pending_for_human(state: State, pid: str) -> list[str]:
    """等人批的扩权申请：不自动批、也不随 Intent 审批走的那些。"""
    return [
        x["id"]
        for x in requests(state).values()
        if x["problem_id"] == pid and x["status"] == "pending" and not x["auto"] and "intent" not in x
    ]


def holds(state: State, iid: str) -> dict[int, str]:
    """Intent 占用的授权规则：下标 → read | write。声明了 touches 就用 add_intent 校验过的那份；
    没声明时保守展开为"全部 risk ≤ Intent 风险的规则，r1 以上按写"，所以不声明也正确，只是并行度低。"""
    rec = state["intents"][iid]
    if "touches" in rec:
        return {t["rule"]: t["mode"] for t in rec["touches"]}
    scope = state["problems"][rec["problem_id"]]["scope"]
    rank = _RANK[rec["risk"]]
    return {
        k: "read" if r["risk"] == "r0" else "write"
        for k, r in enumerate(scope)
        if _RANK[r["risk"]] <= rank and "revoked" not in r
    }


def clash(a: Mapping[int, str], b: Mapping[int, str]) -> list[int]:
    """两份占用之间的写冲突：任一方写、另一方碰的规则下标（升序）。"""
    return sorted(k for k in a.keys() & b.keys() if "write" in (a[k], b[k]))


def resource_conflict(state: State, pid: str, iid: str) -> tuple[Lease, int] | None:
    """iid 与某个在途 explore 租约所服务的 Intent 有写冲突时，返回第一个这样的租约与冲突规则。
    同一条写规则同时只给一个在途租约：后来者不进 /work，等前一个租约结束。"""
    mine = holds(state, iid)
    for l in active_leases(state, pid):
        other = l.get("target")
        if l["kind"] != "explore" or other == iid or other not in state["intents"]:
            continue
        both = clash(mine, holds(state, other))
        if both:
            return l, both[0]
    return None


# ---------- Intent 的完整状态（3.1.2 状态机 = 参考模型的资格状态 + 租约生命周期） ----------


def intent_status(state: State, pid: str, iid: str, _cache: dict[str, Any] | None = None) -> str:
    """achieved | abandoned | needs_human | blocked | open | leased | done。"""
    st, res = _cache["ref"] if _cache and "ref" in _cache else lv.compute(state, pid)
    intent = st.intents[iid]
    base = rm.intent_state(st, res, intent)
    if base in ("achieved", "abandoned"):
        return base
    rec = state["intents"][iid]
    history = [l for l in leases_of(state, pid) if l.get("target") == iid and l["kind"] == "explore"]
    if any(l["active"] for l in history) and not state["problems"][pid].get("closed"):
        return "leased"
    ended = [l for l in history if not l["active"]]
    if ended:
        last = max(ended, key=lambda l: l["ended_seq"])
        if not rec.get("done") and last["outcome"] == "done":
            return "done"
        failures = sum(
            1
            for l in ended
            if l["outcome"] in FAIL_OUTCOMES
            or (rec.get("done") and l["outcome"] == "done" and not _judge_pending(state, pid, iid))
        )
        if rec["risk"] == "r2" and last["outcome"] != "done" and not rm._is_approved(st, intent):
            return "needs_human"  # 不可逆动作不自动重做
        if failures >= MAX_ATTEMPTS:
            return "abandoned"
    return base


def _judge_pending(state: State, pid: str, target: str) -> bool:
    return any(
        r["target"] == target and r.get("verdict_seq") is None
        for r in state["requests"].values()
        if r["problem_id"] == pid
    )


def premise_lost(state: State, pid: str) -> set[str]:
    """在途 explore 租约里，Intent 的前提已不满足消费门（被证伪或降级）的租约 id。"""
    st, res = lv.compute(state, pid)
    out = set()
    for l in active_leases(state, pid):
        if l["kind"] == "explore" and l.get("target") in st.intents:
            if not rm.premises_ok(st, res, st.intents[l["target"]]):
                out.add(l["id"])
    return out


# ---------- 预算账本投影（§3.5.2） ----------

Totals = dict[str, Any]  # 三条轨的合计：usd_milli、tokens、wall_s


class BudgetView(TypedDict):
    cap: Totals  # 只含开题时设了上限的轨
    spent: Totals
    reserved: Totals
    by_kind: dict[str, Totals]
    verify_spent: Totals
    marks: list[int]


def zero() -> Totals:
    return {"usd_milli": 0, "tokens": 0, "wall_s": 0}


def add(a: Totals, b: Mapping[str, object]) -> Totals:
    return {k: a.get(k, 0) + (cast(Any, b.get(k)) or 0) for k in ("usd_milli", "tokens", "wall_s")}


VERIFY_POOL = ("judge", "verify")  # 花验证份额的租约：判官，与开放道的复核会话（地图 Q34）


def budget_view(state: State, pid: str) -> BudgetView:
    p = state["problems"][pid]
    budget = cast(Totals, p["budget"])
    cap: Totals = {k: budget[k] for k in ("usd_milli", "tokens", "wall_s") if k in budget}
    spent, verify_spent = zero(), zero()
    by_kind: dict[str, Totals] = {}
    for c in state["costs"]:
        if c["problem_id"] != pid:
            continue
        amt = {
            "usd_milli": c["usd_milli"],
            "tokens": c["tokens_in"] + c["tokens_cached"] + c["tokens_out"],
            "wall_s": c["wall_s"],
        }
        spent = add(spent, amt)
        kind = c["lease_kind"]
        by_kind[kind] = add(by_kind.get(kind, zero()), amt)
        if kind in VERIFY_POOL:
            verify_spent = add(verify_spent, amt)
    reserved = zero()
    for l in active_leases(state, pid):
        reserved = add(reserved, l["reserve"])
    for sp in pending_spawns(state, pid):  # 体质修炼 011：交给子任务、还没领租约的份额照样占着
        if "usd_milli" in sp:  # 体质修炼 015：钱池的子任务没有份额，领租约时才占
            reserved = add(reserved, {"usd_milli": sp["usd_milli"]})
    return {
        "cap": cap,
        "spent": spent,
        "reserved": reserved,
        "by_kind": by_kind,
        "verify_spent": verify_spent,
        "marks": list(p.get("marks", [])),
    }


def fits(
    view: BudgetView,
    reserve: Mapping[str, object],
    share: float | None = None,
    pool_spent: Totals | None = None,
    pool_reserved: Totals | None = None,
) -> bool:
    """spent + reserved + reserve ≤ cap，逐轨比较（只比较 cap 里设了的金额与 token 两轨）。"""
    for k in ("usd_milli", "tokens"):
        if k not in view["cap"]:
            continue
        cap = view["cap"][k]
        want = cast(Any, reserve.get(k)) or 0
        if view["spent"][k] + view["reserved"][k] + want > cap:
            return False
        if (
            share is not None
            and pool_spent is not None
            and pool_reserved is not None
            and pool_spent[k] + pool_reserved[k] + want > share * cap
        ):
            return False
    return True


def in_review(state: State, pid: str) -> bool:
    """预算复盘期：最近一个 budget_mark 之后，还没有 reason 租约释放。"""
    marks = state["problems"][pid].get("mark_seqs", [])
    if not marks:
        return False
    last = max(marks)
    return not any(l["kind"] == "reason" and not l["active"] and l["ended_seq"] > last for l in leases_of(state, pid))


# ---------- /work（§3.1.2） ----------


def recall_pending(state: State, pid: str) -> bool:
    """召回还没做完：开题登记了要复核的召回清单，且还没有一个 recall 租约结束过（过期也算结束）。"""
    rec = state["problems"][pid].get("recall") or {}
    if not rec.get("items"):
        return False
    return not any(l["kind"] == "recall" and not l["active"] for l in leases_of(state, pid))


def recheck_wanted(state: State, pid: str) -> list[dict[str, Any]]:
    """延迟判官的复判（external-verdict §5.3）：最近一次请求的裁决是 inconclusive(pending)，就派生一项复判。

    `not_before` 是判官给的 recheck_at；本函数不读时钟，到没到时候由判官运行器按自己的时钟判断。
    同一候选的复判不消耗次数上限（request_judge 按不同候选计数）。"""
    p = state["problems"][pid]
    latest: dict[tuple[str, str | None], Request] = {}
    for r in state["requests"].values():
        if r["problem_id"] != pid:
            continue
        key = (r["target"], r.get("candidate"))
        if key not in latest or int(r["id"][2:]) > int(latest[key]["id"][2:]):
            latest[key] = r
    out = []
    for (target, candidate), r in sorted(latest.items(), key=lambda kv: int(kv[1]["id"][2:])):
        if r.get("inconclusive") != "pending" or "recheck_at" not in r:
            continue
        jid = r["judge_id"]
        out.append(
            {
                "kind": "rejudge",
                "target": target,
                "judge": jid,
                "version": p["judge_snapshot"][jid]["version"],
                "candidate": candidate,
                "not_before": r["recheck_at"],
                "why": "pending",
            }
        )
    return out


def open_lane(state: State, pid: str) -> bool:
    return state["problems"][pid]["goal"]["accept"] == "open"


def delivered(state: State, pid: str) -> bool:
    """开放道的终态是否为 delivered：至少有一次完整回答或部分完成的交付（open-lane §5.1）。受阻不算。"""
    return any(d["outcome"] in ("answered", "partial") for d in state["problems"][pid].get("deliveries", []))


def _last_seq(p: Mapping[str, Any], key: str) -> int:
    xs = p.get(key) or []
    return int(xs[-1]["seq"]) if xs else -1


def open_round(state: State, pid: str) -> int:
    """开放道当前这一轮从哪条事件起算：最后一次追问的 seq；没有追问即开题（地图 Q31）。"""
    p = state["problems"][pid]
    return max(p["opened_seq"], _last_seq(p, "follow_ups"))


def halted(state: State, pid: str) -> bool:
    """叫停是否仍有效：叫停之后没有新的追问（地图 Q20、D12）。"""
    p = state["problems"][pid]
    h = p.get("halted")
    return h is not None and h["seq"] > _last_seq(p, "follow_ups")


def waiting_since(state: State, pid: str) -> int | None:
    """开放道交付之后等人的起点（事件时间戳，毫秒）：这一轮已经交付、没有在途会话、也没有更新的追问。
    闲置自动关从这里计时（地图 Q33）；不在等人时 None。
    做完模型的题（体质修炼 006）等人的状态多三种（预算或时间用完、叫停、求助等待），见 _stopped_since。"""
    p = state["problems"][pid]
    if p.get("closed") or p["goal"]["accept"] != "open":
        return None
    if continuous(state, pid):
        return _stopped_since(state, pid)
    ds = p.get("deliveries") or []
    if not ds or ds[-1]["seq"] < open_round(state, pid):
        return None
    if any(l["active"] and l["kind"] == "solve" for l in leases_of(state, pid)):
        return None
    return int(ds[-1].get("ts", p["opened_ts"]))


IDLE_CLOSE_S = 7 * 86400  # 开放道交付后闲置自动关的缺省（open-lane §12 第 8 条），由 Config 在开题时抄进事件体


def idle_close_at(state: State, pid: str) -> int | None:
    """开题时没抄入 idle_close_s 的题（这项之前的日志）不闲置自动关。"""
    p = state["problems"][pid]
    since = waiting_since(state, pid)
    if since is None or "idle_close_s" not in p:
        return None
    return since + int(p["idle_close_s"]) * 1000


def review_wanted(state: State, pid: str) -> list[dict[str, Any]]:
    """开放道的复核项（地图 Q34）：开题时开了复核的题，每次有答案的交付（answered、partial）各复核一次。
    已有复核、或已经为它领过复核租约（不论结果）的交付不再派；叫停之后不再派。复核只给读数，不拦人看结果。"""
    p = state["problems"][pid]
    if not p.get("review") or halted(state, pid):
        return []
    done = {r["delivery"] for r in p.get("reviews") or []}
    tried = {l.get("target") for l in leases_of(state, pid) if l["kind"] == "verify"}
    return [
        {"kind": "verify", "target": d["id"]}
        for d in p.get("deliveries") or []
        if d["outcome"] in ("answered", "partial") and d["id"] not in done and d["id"] not in tried
    ]


# ---------- 做完模型（体质修炼 006，docs/design/fenjue/17-exec-model.md §3.1、§4） ----------
#
# 只对开题事件里带 exec_model: "continuous" 的题生效；没有这个字段的题走上面的班次模型，逐字不变。
# 全部从账里派生，不读时钟：金额与 token 的界限看余量；墙钟到点由哮天犬按自己的时钟记一条标记
# （budget_mark，mark=100、axis=wall_s，校验时内核按事件的 ts 核对），这里只认标记。

# 收尾保留：题预算的这一份（百分数）留给收尾交付（open-lane §3.3 第 2 条；与 reducer.deliver.CLOSE_RESERVE 同值）
WRAP_UP_PCT = 10
RETRY_OUTCOMES = ("failed", "expired")  # 租约以故障结束：会话出错，或适配层没了、租约过期
RUN_STATES = ("working", "scheduling", "retrying", "asked", "halted", "exhausted", "delivered")
WAITING_STATES = ("asked", "halted", "exhausted", "delivered")  # 停在人这一边的四种


def continuous(state: State, pid: str) -> bool:
    return state["problems"][pid].get("exec_model") == "continuous"


# 班次模型的开放道题（开放道、没抄入 exec_model）上会话编授权的风险上限：求解与复核会话只编 r1 及以下的规则，
# 标 r2 的不编入（open-lane §3.2、§9；适配层的 solve_reach 取的就是它）。风险高于它的规则写进范围也永远连不上，
# 所以开题时拒，扩权卡上写明（体质修炼 007，cz 2026-12-06）。
# 别的题没有题级的这一个上限：严格道随 Intent 的风险，做完模型的题批了就开
OPEN_SHIFT_CEILING = "r1"


def open_ceiling(state: State, pid: str) -> str | None:
    """这道题的会话最高开到哪一档风险；没有题级上限的题 None。"""
    return OPEN_SHIFT_CEILING if open_lane(state, pid) and not continuous(state, pid) else None


def wrap_up_reserve(cap: int) -> int:
    """收尾保留的数额：上限的 10%，向上取整。"""
    return -(-cap * WRAP_UP_PCT // 100)


def solve_room(state: State, pid: str) -> Totals:
    """求解会话还能用的余量，逐轨（只含开题时设了上限的金额与 token 两轨）：上限减已花。
    开了复核的题，金额一轨另让出验证份额里还没花、也没被在途的复核预留的部分（司南的余额预留同样让出它）。"""
    p = state["problems"][pid]
    view = budget_view(state, pid)
    room: Totals = {k: view["cap"][k] - view["spent"][k] for k in ("usd_milli", "tokens") if k in view["cap"]}
    if p.get("review") and "usd_milli" in room:
        pool = sum(int(l["reserve"].get("usd_milli") or 0) for l in active_leases(state, pid) if l["kind"] == "verify")
        share = int(float(p["budget"].get("verify_share") or 0) * view["cap"]["usd_milli"])
        room["usd_milli"] -= max(0, share - int(view["verify_spent"]["usd_milli"]) - pool)
    return room


def _round(state: State, pid: str) -> tuple[list[Lease], list[dict[str, Any]], Lease | None]:
    """这一轮的求解租约（按签发序）、这一轮的交付、在途的那条求解租约。
    在途的那条不限这一轮：交付之后人马上追问，上一轮的会话可能还在收尾，它结束之前不派新的。
    只算主循环：子任务的租约（带目标的 solve，体质修炼 011）不进“在做、重试、停”的判断。"""
    p = state["problems"][pid]
    start = open_round(state, pid)
    every = sorted((l for l in leases_of(state, pid) if main_solve(l)), key=lambda l: l["issued_seq"])
    ds = [d for d in (p.get("deliveries") or []) if d["seq"] > start]
    return [l for l in every if l["issued_seq"] > start], ds, next((l for l in every if l["active"]), None)


def open_asks(state: State, pid: str) -> list[dict[str, Any]]:
    """还没有答复的求助（这一轮的；追问开始新的一轮，之前没答的求助随之作罢）。"""
    start = open_round(state, pid)
    return [a for a in state["problems"][pid].get("asks") or [] if a["seq"] > start and "answered" not in a]


def exhausted(state: State, pid: str) -> str | None:
    """这一轮到了哪条界限：usd_milli、tokens（余量低于收尾保留，起不了一个做得完收尾的会话），
    或 wall_s（这一轮里有墙钟到点的标记）。没到 None。交付没交付、有没有在途会话，由调用方看。"""
    view = budget_view(state, pid)
    for k, left in solve_room(state, pid).items():
        if left < wrap_up_reserve(int(view["cap"][k])):
            return k
    start = open_round(state, pid)
    if any(m["seq"] > start for m in state["problems"][pid].get("limits") or []):
        return "wall_s"
    return None


def run_state(state: State, pid: str) -> dict[str, Any] | None:
    """做完模型的题此刻处在哪一种写明的状态（17 §3.1 的 I-run）。没关的做完模型任务总有值；别的题 None。

    自上而下判，先命中的为准：
    - delivered：这一轮有交付（outcome 照交付的，受阻也是交付）。
    - exhausted：没有在途求解会话，金额、token 或墙钟到了界限（axis）。
    - halted：人叫停之后没有再追问。
    - asked：有未答复的、标了“要等”的求助（ask 是最早的那一条）。
    - working：有在途的求解租约（lease）。
    - retrying：没有在途租约，/work 给 solve，最近的求解租约连续以故障结束（fails 条）。
      退避到第几次、下次什么时候是司南的运行时事实，不在账里。
    - scheduling：没有在途租约，/work 给 solve。
    另带 requests_pending：等人批的访问申请数（可以与任何一种状态同时出现）；没有时不带。"""
    p = state["problems"].get(pid)
    if p is None or p.get("closed") or p["goal"]["accept"] != "open" or not continuous(state, pid):
        return None
    solves, ds, busy = _round(state, pid)
    n = len(pending_for_human(state, pid))
    extra = {"requests_pending": n} if n else {}
    if ds:
        return {"state": "delivered", "delivery": ds[-1]["id"], "outcome": ds[-1]["outcome"], **extra}
    axis = exhausted(state, pid) if busy is None else None
    if axis is not None:
        return {"state": "exhausted", "axis": axis, **extra}
    if halted(state, pid):
        return {"state": "halted", "seq": p["halted"]["seq"], **extra}
    waits = [a for a in open_asks(state, pid) if a["wait"]]
    if waits:
        return {"state": "asked", "ask": waits[0]["id"], **extra}
    if busy is not None:
        return {"state": "working", "lease": busy["id"], **extra}
    fails = 0
    for l in reversed(solves):
        if l.get("outcome") not in RETRY_OUTCOMES:
            break
        fails += 1
    if fails:
        return {"state": "retrying", "fails": fails, **extra}
    return {"state": "scheduling", **extra}


def _stop_marks(state: State, pid: str) -> list[tuple[int, int]]:
    """这一轮里与“停在人这一边”有关的事件 (seq, ts)：交付、叫停、要等的求助、到点标记、求解租约的结束。"""
    p = state["problems"][pid]
    solves, ds, _ = _round(state, pid)
    start = open_round(state, pid)
    out = [(int(d["seq"]), int(d.get("ts", p["opened_ts"]))) for d in ds]
    if halted(state, pid):
        out.append((int(p["halted"]["seq"]), int(p["halted"]["ts"])))
    out += [(int(a["seq"]), int(a["ts"])) for a in open_asks(state, pid) if a["wait"]]
    out += [(int(m["seq"]), int(m["ts"])) for m in p.get("limits") or [] if m["seq"] > start]
    out += [(int(l["ended_seq"]), int(l["ended_ts"])) for l in solves if not l["active"] and "ended_ts" in l]
    return out


def _stopped_since(state: State, pid: str) -> int | None:
    """做完模型的题等人的起点（毫秒）：处在 WAITING_STATES 之一、没有在途求解会话时，取这一轮里最后一件
    与停有关的事发生的时刻；闲置自动关从它计时。不在等人时 None。"""
    rs = run_state(state, pid)
    if rs is None or rs["state"] not in WAITING_STATES or _round(state, pid)[2] is not None:
        return None
    marks = _stop_marks(state, pid)
    return max(ts for _, ts in marks) if marks else int(state["problems"][pid]["opened_ts"])


def stopped_seq(state: State, pid: str) -> int:
    """做完模型的题停下来所依据的最后一条事件的 seq：人在没有交付时追问（继续），所见的链头不能早于它。"""
    marks = _stop_marks(state, pid)
    return max(seq for seq, _ in marks) if marks else int(state["problems"][pid]["opened_seq"])


def _merge(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """时段的并集，按起点排好、互不相交。"""
    out: list[tuple[int, int]] = []
    for a, b in sorted(x for x in spans if x[1] > x[0]):
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def _minus(spans: list[tuple[int, int]], cuts: list[tuple[int, int]]) -> int:
    """spans 的并集里不落在 cuts 之内的总长。"""
    total = 0
    cut = _merge(cuts)
    for a, b in _merge(spans):
        total += b - a
        for c, d in cut:
            total -= max(0, min(b, d) - max(a, c))
    return total


def wall_used_ms(state: State, pid: str, ts: int) -> int:
    """做完模型的题这一轮用掉的墙钟（毫秒），到 ts 为止：从开题或最后一次追问算起，扣掉标了“要等”的求助
    等人的时段（17 §4.2）。等人的时段从求助起、到答复止（没答复的到 ts），其中还有求解会话在途的部分不扣：
    会话发了求助却没有停下，那段时间照算。ts 是调用方给的“现在”：哮天犬给自己的时钟，校验给事件的 ts。"""
    p = state["problems"][pid]
    ups = p.get("follow_ups") or []
    t0 = int(ups[-1]["ts"]) if ups else int(p["opened_ts"])
    start = open_round(state, pid)
    waits = [
        (max(t0, int(a["ts"])), min(ts, int(a["answered"]["ts"]) if "answered" in a else ts))
        for a in p.get("asks") or []
        if a["seq"] > start and a["wait"]
    ]
    busy = [
        (int(l["issued_ts"]), int(l["ended_ts"]) if "ended_ts" in l else ts)
        for l in leases_of(state, pid)
        if l["kind"] == "solve" and "issued_ts" in l
    ]
    return max(0, ts - t0 - _minus(waits, busy))


def _continuous_work(state: State, pid: str) -> list[dict[str, Any]]:
    """做完模型的 /work（体质修炼 006-2、006-3、006-5）：求解会话没有个数上限。这一轮没交付、没叫停、没到界限、
    没有要等的求助，就给 solve；否则每一种停都给人一条写明原因的项（delivered、blocked、exhausted、halted、
    asked）。不存在“没有会话在做、也没有人被告知”的情形：有在途求解租约，或者 /work 非空。"""
    rs = run_state(state, pid)
    assert rs is not None
    busy = _round(state, pid)[2]
    items: list[dict[str, Any]] = list(review_wanted(state, pid))
    if rs["state"] == "delivered":
        items.append({"kind": "human", "target": pid, "why": "blocked" if rs["outcome"] == "blocked" else "delivered"})
    elif rs["state"] == "exhausted":
        items.append({"kind": "human", "target": pid, "why": "exhausted", "axis": rs["axis"]})
    elif rs["state"] == "halted":
        if busy is None:  # 在途的会话还在收尾：等它交出已有结果或被哮天犬终止
            items.append({"kind": "human", "target": pid, "why": "halted"})
    elif rs["state"] in ("scheduling", "retrying"):
        items.append({"kind": "solve"})
    for sp in pending_spawns(state, pid):  # 子任务（体质修炼 011）：交出去的计划项各一条带目标的 solve
        items.append({"kind": "solve", "target": sp["id"]})
    for a in open_asks(state, pid):
        items.append({"kind": "human", "target": a["id"], "why": "asked", **({"wait": True} if a["wait"] else {})})
    for rid in pending_for_human(state, pid):
        items.append({"kind": "human", "target": rid, "why": "scope_request"})
    return items


def open_work(state: State, pid: str) -> list[dict[str, Any]]:
    """开放道的 /work（open-lane §3.2、§3.3、§3.5）：一个求解会话做到底；未交付而会话结束就接力，每一轮至多
    OPEN_RELAYS 个；交付之后不再派，等人看（why=delivered，受阻为 blocked）；人追问开始新的一轮（地图 Q31）；
    人叫停之后不再派（Q20），在途的交出已有结果；接力用完或叫停后没有交付，转人（stalled）。
    没有 bootstrap、reason、explore，也没有判官项：开放道的 Goal 不设判官。
    带 exec_model 的题（做完模型）走 _continuous_work：没有接力上限，也没有 stalled。"""
    if continuous(state, pid):
        return _continuous_work(state, pid)
    p = state["problems"][pid]
    items: list[dict[str, Any]] = []
    start = open_round(state, pid)
    solves = [l for l in leases_of(state, pid) if l["kind"] == "solve" and l["issued_seq"] > start]
    ds = [d for d in (p.get("deliveries") or []) if d["seq"] > start]
    last = ds[-1] if ds else None
    busy = any(l["active"] for l in solves)
    items += review_wanted(state, pid)
    if last is not None:
        items.append(
            {"kind": "human", "target": pid, "why": "blocked" if last["outcome"] == "blocked" else "delivered"}
        )
    elif not busy:
        if not halted(state, pid) and len(solves) < OPEN_RELAYS:
            items.append({"kind": "solve"})
        else:
            items.append({"kind": "human", "target": pid, "why": "stalled"})
    for rid in pending_for_human(state, pid):
        items.append({"kind": "human", "target": rid, "why": "scope_request"})
    return items


def work(state: State, pid: str) -> list[dict[str, Any]]:
    p = state["problems"].get(pid)
    if p is None or p.get("closed"):
        return []
    if open_lane(state, pid):
        return open_work(state, pid)
    st, res = lv.compute(state, pid)
    cache = {"ref": (st, res)}
    leases = leases_of(state, pid)
    items: list[dict[str, Any]] = []
    review = in_review(state, pid)
    task_leases = [l for l in leases if l["kind"] in TASK_KINDS]
    recalling = recall_pending(state, pid)
    if recalling and in_flight(state, pid, "recall") is None:
        items.append({"kind": "recall"})  # v1.5 增量 8：召回复核先于 Bootstrap，由不含模型的召回运行器领走
    if not task_leases and not recalling:
        items.append({"kind": "bootstrap"})
    boot_done = any(l["kind"] == "bootstrap" and not l["active"] for l in leases)
    reason_now = in_flight(state, pid, "reason") is not None
    reason_due = False
    if boot_done and not reason_now:
        issued = [l["issued_seq"] for l in leases if l["kind"] == "reason"]
        since = max(issued) if issued else 0
        triggers = [l["ended_seq"] for l in leases if l["kind"] != "reason" and not l["active"]]
        triggers += [h["seq"] for h in state["hints"].values() if h["problem_id"] == pid]
        triggers += list(p.get("mark_seqs", []))
        triggers += [
            v["seq"]
            for v in state["verdicts"]
            if v["problem_id"] == pid and v["target"] == "goal" and v["result"] == "fail"
        ]
        reason_due = any(t > since for t in triggers)
        if reason_due:
            items.append({"kind": "reason", **({"reflect": True} if review else {})})
    statuses = {iid: intent_status(state, pid, iid, cache) for iid in st.intents}
    if not review:
        for iid, s in statuses.items():
            if s == "open" and resource_conflict(state, pid, iid) is None:
                items.append({"kind": "explore", "target": iid})
    pending = [r for r in state["requests"].values() if r["problem_id"] == pid and r.get("verdict_seq") is None]
    for r in pending:
        if in_flight(state, pid, "judge", r["id"]) is None:
            items.append({"kind": "judge", "target": r["id"]})
    for target, judge, version, candidate in rm.rejudge_wanted(st):
        if not any(r["target"] == target and r.get("candidate") == candidate for r in pending):
            items.append(
                {"kind": "rejudge", "target": target, "judge": judge, "version": version, "candidate": candidate}
            )
    rechecks = recheck_wanted(state, pid)
    items += rechecks
    for iid, s in statuses.items():
        if s == "needs_human":
            items.append({"kind": "human", "target": iid, "why": "needs_human"})
    stalled = (
        not active_leases(state, pid)
        and "open" not in statuses.values()
        and not pending
        and not rechecks
        and not reason_due
        and boot_done
    )
    for rid in pending_for_human(state, pid):
        items.append({"kind": "human", "target": rid, "why": "scope_request"})
    ready = acceptance_ready(state, pid) is not None
    if ready:
        items.append({"kind": "human", "target": pid, "why": "acceptance"})
    if stalled and not ready:
        items.append({"kind": "human", "target": pid, "why": "stalled"})
    return items


# ---------- 终态（3.1.2）与图服务自己追加的事件 ----------


def terminal(state: State, pid: str) -> str:
    """终态四值（open-lane §5.1）：solved 只来自判官判到 E3，accepted 只来自登记在先的清单逐条验过，
    delivered 只来自开放道的交付（未经判定），其余 unsolved。四者永不互换。"""
    p = state["problems"][pid]
    if p["goal"]["accept"] == "open":
        return "delivered" if delivered(state, pid) else "unsolved"
    if p["goal"]["accept"] == "judge" and lv.levels(state, pid)["goal"] == "E3":
        return "solved"
    return "accepted" if p.get("accepted") else "unsolved"


def acceptance_ready(state: State, pid: str) -> int | None:
    """accept=human 的题（宪章 D3）：最近一条 Goal 裁决为 pass、且晚于上一次验收或拒收时，交付物等人验收。
    返回那条裁决的 seq；不该验收时返回 None。拒收之后要等会话交出新的、再次通过结构检查的交付物。"""
    p = state["problems"][pid]
    if p["goal"]["accept"] != "human" or p.get("closed") or p.get("accepted"):
        return None
    goal = [v for v in state["verdicts"] if v["problem_id"] == pid and v["target"] == "goal"]
    if not goal:
        return None
    last = max(goal, key=lambda v: v["seq"])
    if last["result"] != "pass" or last["seq"] <= max([a["seq"] for a in p.get("accept_log", [])] or [0]):
        return None
    return last["seq"]


def closeout_items(state: State, pid: str) -> list[dict[str, Any]]:
    """四顾清单（3.1.8）。只对画像为 r1、r2 或 accept=human 的题列项；M0 的 r0 判官验收题恒为空。
    完整清单（范围修订、r2 凭据、stale/disputed/E3d）在 M4 落地，这里先给出 r1/r2 题的占位项。"""
    p = state["problems"][pid]
    if p["profile"]["reversibility"] == "r0" and p["goal"]["accept"] == "judge":
        return []
    items: list[dict[str, Any]] = []
    if p["profile"]["reversibility"] != "r0" or p["goal"]["accept"] == "human":
        items.append({"item": "closeout_review", "reason": p["profile"]["reversibility"]})
    if p["goal"]["accept"] in ("human", "open"):
        # 开放道（地图 v0.9 P7、Q32）同人工验收：采纳或不采纳关题之前，运行时扩过的权逐条确认
        # 人工验收的题（宪章 D3、地图 Q21）：影响面逐项列出，验收通过之前人要逐条确认（accept 的 closeout 字段）
        granted = [
            {k: r[k] for k in ("resource", "pattern", "actions", "risk")}
            for r in p["scope"]
            if "granted" in r and "revoked" not in r
        ]
        if granted:
            items.append({"item": "scope_granted", "rules": granted})
        live = sorted(l["id"] for l in active_leases(state, pid) if l["kind"] != "judge")
        # 开放道只列扩过的权：交付之后求解会话随即收尾，关题时的藏刀一并收掉它，不另要人确认
        if live and p["goal"]["accept"] == "human":
            items.append({"item": "leases_active", "leases": live})
    return items


def followups(state: State, pid: str) -> list[tuple[str, dict[str, Any]]]:
    """应用一条事件之后，图服务应当自己追加的事件：budget_mark、自动关题。纯函数。"""
    p = state["problems"].get(pid)
    if p is None or p.get("closed"):
        return []
    out: list[tuple[str, dict[str, Any]]] = []
    view = budget_view(state, pid)
    for m in MARKS:
        if m in view["marks"]:
            continue
        crossed = [
            k for k in ("usd_milli", "tokens") if k in view["cap"] and view["spent"][k] * 100 >= m * view["cap"][k]
        ]
        if crossed:
            out.append(("budget_mark", {"mark": m, "axis": crossed[0]}))
    if open_lane(state, pid):  # 开放道不自动关题：交付之后由人关，或由哮天犬按预算与墙钟关（open-lane §3.5）
        return out
    if lv.levels(state, pid)["goal"] == "E3" and not closeout_items(state, pid):
        out.append(("close_problem", {"terminal": "solved", "card_hash": None, "by": "goal_e3"}))
    elif p.get("accepted"):  # 人逐条验收全部通过（accept 事件已绑定收尾卡）：图服务随即关题，终态 accepted
        out.append(("close_problem", {"terminal": "accepted", "card_hash": None, "by": "accept"}))
    return out


# ---------- 子任务（体质修炼 011；17 §8.5，焚决 19 YH4） ----------
#
# 做完模型的题里，主循环（不带目标的求解租约）用 spawn 把计划里的一项交给一个子任务：一段交代、从自己的预留里
# 分出去的一份钱、可选的一段时限。/work 给每个交出去、还没领过租约的子任务一条带目标的 solve（目标是子任务编号
# sp_<seq>）；司南照常领租约，预留就是分出去的那一份。子任务不交付、不求助、不再分，只改它自己那一项计划；
# 它的租约结束时没花完的钱回到在途的主循环。只有主循环能交付。

SPAWN_MIN_USD_MILLI = 50  # 一份至少这么多（0.05 美元）：再少起不了一个会话
SPAWN_OPEN_MAX = 8  # 一道题同时没做完的子任务至多这么多（还没领租约的与在做的合计）
SPAWN_KEEP_DIV = 3  # 分出去之后，主循环自己的预留里没花的至少留三分之一
SPAWN_SPENT_PCT = 80  # 分出去之后，主循环已花的不超过新预留的这个百分数（离收尾线还有一段）
SPAWN_STATES = ("pending", "running", "done", "failed", "dropped")


def main_solve(l: Mapping[str, Any]) -> bool:
    """主循环的求解租约：不带目标的 solve。"""
    return l["kind"] == "solve" and l.get("target") is None


def sub_solve(l: Mapping[str, Any]) -> bool:
    """子任务的求解租约：带目标的 solve，目标是子任务编号。"""
    return l["kind"] == "solve" and l.get("target") is not None


def spawn_of(state: State, pid: str, sid: str) -> dict[str, Any] | None:
    return next((sp for sp in state["problems"][pid].get("spawns") or [] if sp["id"] == sid), None)


def spawn_lease(state: State, pid: str, sid: str) -> Lease | None:
    """为这个子任务领的那条租约（一个子任务只领一次）；还没领 None。"""
    return next((l for l in leases_of(state, pid) if sub_solve(l) and l["target"] == sid), None)


def lease_spent(state: State, lid: str) -> int:
    """这条租约记下的花费（毫美元）。"""
    return sum(int(c["usd_milli"]) for c in state["costs"] if c["task_id"] == lid)


def _round_live(state: State, pid: str) -> bool:
    """这一轮还能派子任务：没关、这一轮没交付、没叫停。只看账里的事实，不经 run_state（它要算预算，预算要算子任务）。"""
    p = state["problems"][pid]
    if p.get("closed"):
        return False
    start = open_round(state, pid)
    return not any(d["seq"] > start for d in p.get("deliveries") or []) and not halted(state, pid)


def pending_spawns(state: State, pid: str) -> list[dict[str, Any]]:
    """这一轮交出去、还没领租约、这一轮还能派的子任务。它们的份额算在题的预留里。"""
    p = state["problems"][pid]
    spawns = p.get("spawns") or []
    if not spawns or not _round_live(state, pid):
        return []
    start = open_round(state, pid)
    taken = {l["target"] for l in leases_of(state, pid) if sub_solve(l)}
    return [sp for sp in spawns if sp["seq"] > start and sp["id"] not in taken]


def spawn_state(state: State, pid: str, sp: Mapping[str, Any]) -> tuple[str, Lease | None]:
    """子任务此刻的状态与它的租约：pending 等着派、running 在做、done 写回了（租约以 done 结束）、
    failed 没写回就结束了（出错、过期、花完、被停）、dropped 没领到租约这一轮就过去了（交付、叫停、追问）。"""
    l = spawn_lease(state, pid, str(sp["id"]))
    if l is None:
        return ("pending" if any(x["id"] == sp["id"] for x in pending_spawns(state, pid)) else "dropped"), None
    if l["active"]:
        return "running", l
    return ("done" if l.get("outcome") == "done" else "failed"), l


def lendable(state: State, lease: Lease) -> int:
    """主循环此刻最多还能分出去多少（毫美元）：分出去之后，自己没花的至少留三分之一，已花的不超过新预留的 80%。"""
    r = int(lease["reserve"].get("usd_milli") or 0)
    spent = lease_spent(state, lease["id"])
    left = r - spent
    keep_left = left - -(-left // SPAWN_KEEP_DIV)
    keep_line = r - -(-spent * 100 // SPAWN_SPENT_PCT)
    return max(0, min(keep_left, keep_line))
