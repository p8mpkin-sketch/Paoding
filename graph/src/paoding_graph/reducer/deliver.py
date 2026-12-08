"""交付族：deliver、follow_up、halt（开放道，docs/design/open-lane/ §3.4、§3.5、§8；地图 v0.9 Q20、Q31）。

开放道的题没有判官。求解会话（solve）做完了用 deliver 交出答案，附上它认为支撑答案的执行留档、自检和没验证的部分。
内核对交付只做机械检查：引用的 Artifact 存在、属于本题、类别可采信（exec 或 input；主张另可引 knowledge）。
**内核检查“引用是真的”，不检查“结论是对的”。** 没有引用的主张允许存在，读端如实标成“无留档支撑”。

交付不关题：交付之后不再派新的求解会话，任务等人看（work 里的 human 项 why=delivered|blocked）。

人在交付之后的两个动作（地图 02 §4 的 P4、P6、P8）：
- follow_up（追问）：写一句话，任务回到求解，带着工作区与上一轮交付。开放道没有续期门（D10）：剩余预算低于
  收尾保留（题预算的 10%）时，追问必须附追加预算 budget_add_usd_milli，追加后的题预算受单题硬顶管。
- halt（叫停）：任何时候可以停。之后不再派新的求解会话；在途的收到收尾轮，哮天犬在 HALT_GRACE_S 之后仍未交付
  就终止它（D12）。追问会解除叫停。

做完模型的题（体质修炼 006-3）：停在“预算或时间用完”或“你叫停了”而这一轮没有交付时，也能追问（继续）。
这样的题设了 token 上限时，token 一轨与金额一轨同一条规则：余量低于收尾保留，追问必须附 budget_add_tokens。
token 一轨目前没有单题硬顶（配置里只有金额的），追加多少由人定。
"""

from __future__ import annotations

from typing import cast

from .. import work as wk
from ..parse import Obj
from ..state import Actor, Body, Event, Problem, State
from ..work import budget_view
from .common import Config, Ok, Reject, _ref

OUTCOMES = ("answered", "partial", "blocked")  # 完整回答 | 部分完成 | 受阻
CHECK_RESULTS = ("pass", "fail", "skipped")
ADMISSIBLE = ("exec", "input")  # 自检的依据：执行层登记的输出，或人给的材料；模型写的 authored 不算证据
# 主张另可引 knowledge（K1，cz 2026-11-20）：人给的资料里的一段，由书库登记。读端与执行记录分开写，
# 不算“有执行记录”；判定道不认它（参考模型的 ADMISSIBLE 里没有它，add_fact 与验收清单都拒）。
CLAIM_ADMISSIBLE = (*ADMISSIBLE, "knowledge")
ANSWER_CLASSES = ("authored", "exec", "input")  # 答案本身可以是会话写的文字
CLAIMS_MAX, CHECKS_MAX, LIST_MAX, REFS_MAX = 64, 32, 32, 16
TEXT_MAX = 1000
FOLLOW_UP_MAX = 2000  # 追问的字数上限（与网页输入框一致）
CLOSE_RESERVE = 0.1  # 收尾保留：题预算的这一份留给收尾交付（open-lane §3.3 第 2 条）
HALT_GRACE_S = 60  # 叫停之后等在途会话收尾交付多久（D12），过了由哮天犬终止


def _refs(state: State, pid: str, o: Obj, key: str, where: str, ok: tuple[str, ...] = ADMISSIBLE) -> list[str] | Reject:
    refs = o.strings(key, [])
    if len(refs) > REFS_MAX or len(set(refs)) != len(refs):
        return Reject("schema_error", f"{where} 的 {key} 至多 {REFS_MAX} 个、不重复")
    for r in refs:
        err = _ref(state, pid, r, f"{where} 的依据")
        if err:
            return err
        cls = state["artifacts"][r]["class"]
        if cls not in ok:
            also = "、knowledge（资料）" if "knowledge" in ok else ""
            return Reject(
                "inadmissible_class", f"{where} 的依据 {r} 是 {cls} 类：只接受 exec（执行留档）、input（材料）{also}"
            )
    return refs


def _text(o: Obj, key: str, where: str) -> str | Reject:
    t = o.text(key).strip()
    if not t or len(t) > TEXT_MAX:
        return Reject("schema_error", f"{where}.{key} 须非空、不超过 {TEXT_MAX} 字")
    return t


def _texts(o: Obj, key: str) -> list[str] | Reject:
    out = [x.strip() for x in o.texts(key, [])]
    if len(out) > LIST_MAX or any(not x or len(x) > TEXT_MAX for x in out):
        return Reject("schema_error", f"{key} 至多 {LIST_MAX} 条，每条非空、不超过 {TEXT_MAX} 字")
    return out


def _v_deliver(state: State, actor: Actor, pid: str, body: Obj, cfg: Config) -> Ok | Reject:
    p = state["problems"][pid]
    if p["goal"]["accept"] != "open":
        return Reject("forbidden_op", "只有开放道的题有交付：判定道的题用 claim_done 把候选交给判官")
    lease = state["leases"].get(actor.get("session") or "")
    if lease is None or lease["problem_id"] != pid or not lease["active"] or lease["kind"] != "solve":
        return Reject("forbidden_op", "交付只由本题在途的求解会话提交")
    if not wk.main_solve(lease):  # 体质修炼 011：子任务只写回它那一项计划
        return Reject("forbidden_op", "子任务不能交付：做完把结果写回它那一项计划，由主循环交付")
    allowed = {"outcome", "answer", "claims", "self_check", "unverified", "needs"}
    if not body.keys() <= allowed:
        return Reject("schema_error", f"deliver 的字段为 {sorted(allowed)}，多了 {sorted(body.keys() - allowed)}")
    outcome = body.get("outcome")
    if outcome not in OUTCOMES:
        return Reject("schema_error", f"outcome 取 {OUTCOMES}")
    out: Body = {"outcome": outcome, "lease": lease["id"]}
    answer = body.opt_string("answer")
    if answer is None and outcome != "blocked":
        return Reject("schema_error", "完整回答与部分完成都要给答案 answer（ArtifactId）")
    if answer is not None:
        err = _ref(state, pid, answer, "答案")
        if err:
            return err
        if state["artifacts"][answer]["class"] not in ANSWER_CLASSES:
            return Reject("inadmissible_class", "答案只接受 authored、exec 或 input 类")
        out["answer"] = answer
    claims = body.children("claims", [])
    if len(claims) > CLAIMS_MAX:
        return Reject("schema_error", f"主张至多 {CLAIMS_MAX} 条")
    out["claims"] = []
    for i, c in enumerate(claims):
        if not c.keys() <= {"text", "refs"} or "text" not in c:
            return Reject("schema_error", f"claims[{i}] 须为 {{text, refs?}}")
        text = _text(c, "text", f"claims[{i}]")
        if isinstance(text, Reject):
            return text
        refs = _refs(state, pid, c, "refs", f"claims[{i}]", CLAIM_ADMISSIBLE)
        if isinstance(refs, Reject):
            return refs
        out["claims"].append({"text": text, "refs": refs})
    checks = body.children("self_check", [])
    if len(checks) > CHECKS_MAX:
        return Reject("schema_error", f"自检至多 {CHECKS_MAX} 条")
    out["self_check"] = []
    for i, c in enumerate(checks):
        if not {"what", "result"} <= c.keys() <= {"what", "result", "refs", "item"}:
            return Reject("schema_error", f"self_check[{i}] 须为 {{what, result, refs?, item?}}")
        what = _text(c, "what", f"self_check[{i}]")
        if isinstance(what, Reject):
            return what
        if c.get("result") not in CHECK_RESULTS:
            return Reject("schema_error", f"self_check[{i}].result 取 {CHECK_RESULTS}")
        refs = _refs(state, pid, c, "refs", f"self_check[{i}]")
        if isinstance(refs, Reject):
            return refs
        row: Body = {"what": what, "result": c.string("result"), "refs": refs}
        if "item" in c:  # 对应开题时登记的哪一条必做自检（c1、c2…）
            item = c.string("item")
            if item not in {x["id"] for x in p["goal"].get("self_checks", [])}:
                return Reject("unknown_ref", f"self_check[{i}].item={item} 不是本题登记的自检项")
            row["item"] = item
        out["self_check"].append(row)
    for key in ("unverified", "needs"):
        xs = _texts(body, key)
        if isinstance(xs, Reject):
            return xs
        out[key] = xs
    if outcome == "blocked" and not out["needs"]:
        return Reject("schema_error", "受阻的交付要写明需要人提供什么（needs）")
    return Ok(out)


def last_seq(p: Problem, key: str) -> int:
    """开放道某一类记录（deliveries、follow_ups）里最后一条的 seq；没有即 -1。"""
    xs = cast(list[Body], p.get(key) or [])
    return int(xs[-1]["seq"]) if xs else -1


def remaining_usd_milli(state: State, pid: str) -> int:
    v = budget_view(state, pid)
    return int(v["cap"].get("usd_milli", 0)) - int(v["spent"]["usd_milli"])


def _v_follow_up(state: State, actor: Actor, pid: str, body: Obj, cfg: Config) -> Ok | Reject:
    p = state["problems"][pid]
    if p["goal"]["accept"] != "open":
        return Reject("forbidden_op", "只有开放道的题能追问：判定道的题用 hint 给指导")
    known = {"text", "seen", "budget_add_usd_milli", "budget_add_tokens"}
    if not body.keys() <= known or "text" not in body or "seen" not in body:
        return Reject(
            "schema_error", "follow_up 的字段为 text、seen {seq}，可选 budget_add_usd_milli、budget_add_tokens"
        )
    text = body.text("text").strip()
    if not text or len(text) > FOLLOW_UP_MAX:
        return Reject("schema_error", f"追问须非空、不超过 {FOLLOW_UP_MAX} 字")
    seen = body.get("seen")
    if not (isinstance(seen, dict) and set(seen) == {"seq"} and type(seen["seq"]) is int and seen["seq"] >= 0):
        return Reject("schema_error", "follow_up 须带 seen {seq}：你看到的链头")
    last_d = last_seq(p, "deliveries")
    resume: str | None = None
    if last_d < 0 or last_seq(p, "follow_ups") > last_d:  # 这一轮没有交付
        resume = _resumable(state, pid)
        if resume is None:
            if last_d < 0:
                return Reject("conflict", "还没有交付：在做的时候用 hint 补充一句")
            return Reject("conflict", "上一次追问还没有交付：等它交付之后再问，或用 hint 补充一句")
        if resume == "busy":
            return Reject("conflict", "在途的会话还在收尾：等它交出已有结果或结束之后再继续")
        if seen["seq"] < wk.stopped_seq(state, pid):
            return Reject("stale_view", "你看到的不是它停下来时的样子：刷新之后再继续")
    elif seen["seq"] < last_d:
        return Reject("stale_view", "你看到的不是最新一次交付：刷新之后再问")
    add = body.get("budget_add_usd_milli")
    if add is not None and (type(add) is not int or add <= 0):
        return Reject("schema_error", "budget_add_usd_milli 是正整数（毫美元）")
    cap = int(p["budget"]["usd_milli"])
    after = cap + (add or 0)
    if cfg.open_cap_usd_milli is not None and after > cfg.open_cap_usd_milli:
        return Reject("over_budget", f"追加后的题预算 {after} 超过单题硬顶 {cfg.open_cap_usd_milli} 毫美元")
    # 做完模型的题按求解会话实际能用的余量算（开了复核时让出验证份额），与 /work 判“预算用完”同一个数
    room = int(wk.solve_room(state, pid)["usd_milli"]) if wk.continuous(state, pid) else remaining_usd_milli(state, pid)
    left = room + (add or 0)
    need = -(-after * int(CLOSE_RESERVE * 100) // 100)  # 收尾保留：追加后题预算的 10%，向上取整
    if left < need:
        return Reject(
            "over_budget",
            f"剩余 {left} 毫美元，低于收尾保留 {need}：追问要附追加预算 budget_add_usd_milli",
        )
    add_t = body.get("budget_add_tokens")
    bad = _token_room(state, pid, add_t)
    if bad is not None:
        return bad
    return Ok(
        {
            "text": text,
            "seen": {"seq": seen["seq"]},
            # 没有交付时的追问（体质修炼 006-3）不带 after_delivery，带 resume：从哪一种停继续
            **({"resume": resume} if resume is not None else {"after_delivery": p["deliveries"][-1]["id"]}),
            **({"budget_add_usd_milli": add} if add else {}),
            **({"budget_add_tokens": add_t} if add_t else {}),
        }
    )


def _token_room(state: State, pid: str, add: object) -> Reject | None:
    """追问时 token 一轨的检查（体质修炼 006-3），只对做完模型、开题时设了 token 上限的题：
    追加后的余量不低于追加后上限的 10%，与金额一轨同一条规则、同一个取整。不这样的话，token 用完的题
    追问被受理、/work 却仍然给人 exhausted，任务再也不动。token 一轨没有单题硬顶。
    别的题不认 budget_add_tokens：班次模型的题逐字不变，没设上限的题无处可加。"""
    cap = state["problems"][pid]["budget"].get("tokens")
    if not wk.continuous(state, pid) or cap is None:
        if add is None:
            return None
        return Reject("schema_error", "budget_add_tokens 只用于做完模型、开题时设了 token 上限的题")
    if add is not None and (type(add) is not int or add <= 0):
        return Reject("schema_error", "budget_add_tokens 是正整数（token 数）")
    more = add if isinstance(add, int) else 0
    left = int(wk.solve_room(state, pid)["tokens"]) + more
    need = wk.wrap_up_reserve(int(cap) + more)
    if left < need:
        return Reject(
            "over_budget",
            f"受限的是 token：剩余 {left} 个，低于收尾保留 {need} 个。追问要附 token 追加 budget_add_tokens"
            "（追加金额解不开它）",
        )
    return None


def _resumable(state: State, pid: str) -> str | None:
    """这一轮没有交付时能不能追问（体质修炼 006-3）：只有做完模型的题、停在“预算或时间用完”或“你叫停了”时能，
    返回 exhausted 或 halted；叫停之后在途的会话还没结束时返回 busy。其余 None（照旧拒）。
    预算用完的要附追加预算，由下面的收尾保留检查管；只是墙钟到点的，追问即开始新的一轮，墙钟从它起算。"""
    rs = wk.run_state(state, pid)
    if rs is None or rs["state"] not in ("exhausted", "halted"):
        return None
    if any(l["active"] and l["kind"] == "solve" for l in wk.active_leases(state, pid)):
        return "busy"
    return str(rs["state"])


def _v_halt(state: State, actor: Actor, pid: str, body: Obj, cfg: Config) -> Ok | Reject:
    p = state["problems"][pid]
    if p["goal"]["accept"] != "open":
        return Reject("forbidden_op", "叫停目前只用于开放道（严格道的 terminate_lease 仍待裁决，地图 Q20）")
    if not body.keys() <= {"reason"}:
        return Reject("schema_error", "halt 的字段只有可选的 reason")
    h = p.get("halted")
    if h is not None and h["seq"] > last_seq(p, "follow_ups"):
        return Reject("conflict", "已经叫停了")
    reason = body.text("reason").strip() if "reason" in body else ""
    if len(reason) > TEXT_MAX:
        return Reject("schema_error", f"reason 不超过 {TEXT_MAX} 字")
    return Ok({"reason": reason} if reason else {})


def _a_follow_up(s: State, ev: Event) -> None:
    pid = ev["problem_id"]
    p = s["problems"][pid]
    b = ev["body"]
    entry = {
        "id": f"u_{ev['seq']}",
        "seq": ev["seq"],
        "ts": ev["ts"],
        "text": b["text"],
        "after_delivery": b.get("after_delivery"),
        **({"resume": b["resume"]} if "resume" in b else {}),
    }
    nxt = cast(Problem, {**p, "follow_ups": [*p.get("follow_ups", []), entry]})
    if b.get("budget_add_usd_milli"):
        nxt["budget"] = {**p["budget"], "usd_milli": p["budget"]["usd_milli"] + b["budget_add_usd_milli"]}
    if b.get("budget_add_tokens"):
        nxt["budget"] = {**nxt["budget"], "tokens": nxt["budget"]["tokens"] + b["budget_add_tokens"]}
    s["problems"] = {**s["problems"], pid: nxt}


def _a_halt(s: State, ev: Event) -> None:
    pid = ev["problem_id"]
    p = s["problems"][pid]
    halted = {"seq": ev["seq"], "ts": ev["ts"], **({"reason": ev["body"]["reason"]} if "reason" in ev["body"] else {})}
    s["problems"] = {**s["problems"], pid: cast(Problem, {**p, "halted": halted})}


def _a_deliver(s: State, ev: Event) -> None:
    pid = ev["problem_id"]
    p = s["problems"][pid]
    # 交付时刻只记在开题时抄入了 idle_close_s 的题上：闲置自动关从它起算；更早的日志重放出的状态逐字节不变（焚决 R1）
    ts = {"ts": ev["ts"]} if "idle_close_s" in p else {}
    entry = {"id": f"d_{ev['seq']}", "seq": ev["seq"], **ts, **ev["body"]}
    s["problems"] = {**s["problems"], pid: cast(Problem, {**p, "deliveries": [*p.get("deliveries", []), entry]})}
