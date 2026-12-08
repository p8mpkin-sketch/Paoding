"""计划族：plan（体质修炼 010，docs/design/fenjue/17-exec-model.md §9.2；焚决 19 YH3）。

做完模型的题里，求解会话把计划写进账：一行一个子问题，状态四种（todo 没开始、doing 在做、done 已完成、
stuck 卡住），后面一句话，可带支撑这句话的留档编号。计划是这道题的黑板：会话读它、写它，人从进度板看它，
每次更新是一条事件，题的记录里只存当前的计划，历次更新在账里（as_of 回放查得到“什么时候标成卡住的”）。

一次 plan 提交可以加新项、改已有的项：不带 id 的是新项（title、state 必给），带 id 的改那一项（给了哪几样
就改哪几样，至少一样）。没有删除：不做了的项标 done 或 stuck 并写一句。新项的编号由内核按次序给（1、2、3…），
写进事件体，重放不依赖状态推算。

计划是 authored 的同类：模型写的，不是证据，不进等级，不影响终态。内核只做机械检查：状态取值、字数、条数、
引用的留档存在且属于本题、类别可采信（与交付的主张同一张表）。写得对不对内核不判断。
"""

from __future__ import annotations

from typing import cast

from .. import work as wk
from ..parse import Obj
from ..state import Actor, Body, Event, Problem, State
from .common import Config, Ok, Reject
from .deliver import CLAIM_ADMISSIBLE, _refs

STATES = ("todo", "doing", "done", "stuck")  # 没开始、在做、已完成、卡住
ITEMS_MAX = 64  # 一道题的计划至多这么多项；一次提交至多也是这么多
TITLE_MAX = 200
NOTE_MAX = 200  # 一句话（17 §9.2）
FIELDS = ("title", "state", "note", "refs")


def _item(state: State, pid: str, o: Obj, where: str, have: dict[int, Body]) -> Body | Reject:
    if not o.keys() <= {"id", *FIELDS}:
        return Reject("schema_error", f"{where} 的字段为 id?、{'、'.join(FIELDS)}")
    out: Body = {}
    if "id" in o:
        n = o.get("id")
        if type(n) is not int or n not in have:
            return Reject("unknown_ref", f"{where} 的 id 须是这道题计划里已有的项（1 到 {len(have)}）")
        if not o.keys() & set(FIELDS):
            return Reject("schema_error", f"{where} 改已有的项：title、state、note、refs 至少给一样")
        out["id"] = n
    elif not {"title", "state"} <= o.keys():
        return Reject("schema_error", f"{where} 是新项：title 与 state 必给")
    if "title" in o:
        title = o.text("title").strip()
        if not title or len(title) > TITLE_MAX or "\n" in title:
            return Reject("schema_error", f"{where} 的 title 是一行，非空、不超过 {TITLE_MAX} 字")
        out["title"] = title
    if "state" in o:
        st = o.string("state")
        if st not in STATES:
            return Reject("schema_error", f"{where} 的 state 取 {'、'.join(STATES)}")
        out["state"] = st
    if "note" in o:
        note = o.text("note").strip()
        if len(note) > NOTE_MAX:
            return Reject("schema_error", f"{where} 的 note 是一句话，不超过 {NOTE_MAX} 字")
        out["note"] = note
    if "refs" in o:
        refs = _refs(state, pid, o, "refs", where, CLAIM_ADMISSIBLE)
        if isinstance(refs, Reject):
            return refs
        out["refs"] = refs
    return out


def _v_plan(state: State, actor: Actor, pid: str, body: Obj, cfg: Config) -> Ok | Reject:
    p = state["problems"][pid]
    if p["goal"]["accept"] != "open" or not wk.continuous(state, pid):
        return Reject("forbidden_op", "计划只用于做完模型的题：别的题的会话把计划写在工作区里")
    lease = state["leases"].get(actor.get("session") or "")
    if lease is None or lease["problem_id"] != pid or not lease["active"] or lease["kind"] != "solve":
        return Reject("forbidden_op", "计划只由本题在途的求解会话提交")
    if body.keys() != {"items"}:
        return Reject("schema_error", "plan 的字段为 items")
    rows = body.children("items")
    if not 1 <= len(rows) <= ITEMS_MAX:
        return Reject("schema_error", f"items 至少 1 项、至多 {ITEMS_MAX} 项")
    have = {int(x["id"]): x for x in p.get("plan") or []}
    items: list[Body] = []
    for i, o in enumerate(rows):
        it = _item(state, pid, o, f"items[{i}]", have)
        if isinstance(it, Reject):
            return it
        if "id" not in it:  # 新项：按次序编号，写进事件体
            it = {"id": len(have) + 1 + sum(1 for x in items if x["id"] > len(have)), **it}
        items.append(it)
    ids = [x["id"] for x in items]
    if len(set(ids)) != len(ids):
        return Reject("schema_error", "同一次提交里一项只能出现一次")
    if wk.sub_solve(lease):  # 子任务（体质修炼 011）：只改交给它的那一项，不加项、不改标题
        sp = wk.spawn_of(state, pid, str(lease["target"]))
        assert sp is not None
        if ids != [sp["item"]] or "title" in items[0]:
            return Reject(
                "forbidden_op", f"子任务只改交给它的第 {sp['item']} 项（state、note、refs），不加项、不改标题"
            )
    if max(ids) > ITEMS_MAX:
        return Reject("quota_exceeded", f"计划至多 {ITEMS_MAX} 项：合并相近的项，或把做完的项改写成下一步")
    return Ok({"lease": lease["id"], "items": items})


def _a_plan(s: State, ev: Event) -> None:
    pid = ev["problem_id"]
    p = s["problems"][pid]
    rows = [dict(x) for x in p.get("plan") or []]
    at = {"seq": ev["seq"], "ts": ev["ts"], "lease": ev["body"]["lease"]}
    for it in ev["body"]["items"]:
        n = int(it["id"])
        if n <= len(rows):
            rows[n - 1] = {**rows[n - 1], **it, **at}
        else:
            rows.append({"note": "", "refs": [], **it, **at})
    s["problems"] = {**s["problems"], pid: cast(Problem, {**p, "plan": rows})}
