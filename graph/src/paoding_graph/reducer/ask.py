"""求助族：ask（体质修炼 006-5，docs/design/fenjue/17-exec-model.md §4.5）。

做完模型的题里，求解会话卡住、缺的东西只有人能给时，用 ask 说出来：要人回答的一句话、试过什么、需要什么。
**求助不是交付，任务不结束。** wait=false（缺省）是“问了，接着做别的”；wait=true 是“没有别的可做了，停下等”，
这时 /work 不再给 solve，给人一条 asked 项，墙钟在等人时不走（work.wall_used_ms）。

人的答复走 hint 的 answers（reducer.intent）：答了之后 /work 重新给 solve，会话带着这句话续上。
开题时标了无人值守（prefs.unattended，体质修炼 013）的题没有人会答：要等的求助一律拒，不等的照收（留给事后看的人）。
内核对求助只做机械检查：字段、字数、条数；内容是会话写的（authored 的同类），不能当依据，不进等级、不影响终态。
凭据遮盖在提交之前由适配层做（与 request_scope、deliver 同一个做法）。
"""

from __future__ import annotations

from typing import cast

from .. import work as wk
from ..parse import Obj
from ..state import Actor, Body, Event, Problem, State
from .common import Config, Ok, Reject

TEXT_MAX = 1000  # 与交付的单条文字同一个上限
LIST_MAX = 16
OPEN_MAX = 8  # 一道题同时至多挂这么多条没答复的求助：再问之前先等人答，或者接着做别的


def _texts(o: Obj, key: str) -> list[str] | Reject:
    out = [x.strip() for x in o.texts(key, [])]
    if len(out) > LIST_MAX or any(not x or len(x) > TEXT_MAX for x in out):
        return Reject("schema_error", f"{key} 至多 {LIST_MAX} 条，每条非空、不超过 {TEXT_MAX} 字")
    return out


def _v_ask(state: State, actor: Actor, pid: str, body: Obj, cfg: Config) -> Ok | Reject:
    p = state["problems"][pid]
    if p["goal"]["accept"] != "open" or not wk.continuous(state, pid):
        return Reject("forbidden_op", "求助只用于做完模型的题：别的题受阻时用 deliver 的 blocked，或把 Intent 交人")
    lease = state["leases"].get(actor.get("session") or "")
    if lease is None or lease["problem_id"] != pid or not lease["active"] or lease["kind"] != "solve":
        return Reject("forbidden_op", "求助只由本题在途的求解会话提交")
    if not wk.main_solve(lease):  # 体质修炼 011：子任务只写回它那一项计划
        return Reject("forbidden_op", "子任务不能求助：做完把结果写回它那一项计划，由主循环求助")
    allowed = {"question", "tried", "needs", "wait"}
    if not body.keys() <= allowed or "question" not in body:
        return Reject("schema_error", f"ask 的字段为 {sorted(allowed)}，question 必填")
    question = body.text("question").strip()
    if not question or len(question) > TEXT_MAX:
        return Reject("schema_error", f"question 须非空、不超过 {TEXT_MAX} 字")
    wait = body.get("wait", False)
    if type(wait) is not bool:
        return Reject("schema_error", "wait 取 true 或 false")
    lists: dict[str, list[str]] = {}
    for key in ("tried", "needs"):
        xs = _texts(body, key)
        if isinstance(xs, Reject):
            return xs
        lists[key] = xs
    if wait and (p.get("prefs") or {}).get("unattended") is True:
        return Reject(
            "forbidden_op",
            "这道题开题时标了无人值守：不会有人答复，不能停下等。wait 取 false 把问题记下、接着做；"
            "拿不到的东西换一条路，或者在交付里写明缺什么",
        )
    if wait and not lists["needs"]:
        return Reject("schema_error", "停下等人的求助要写明需要人提供什么（needs）")
    if len(wk.open_asks(state, pid)) >= OPEN_MAX:
        return Reject("quota_exceeded", f"还有 {OPEN_MAX} 条求助没有答复：等人答了再问")
    return Ok({"lease": lease["id"], "question": question, **lists, "wait": wait})


def _a_ask(s: State, ev: Event) -> None:
    pid = ev["problem_id"]
    p = s["problems"][pid]
    entry: Body = {"id": f"q_{ev['seq']}", "seq": ev["seq"], "ts": ev["ts"], **ev["body"]}
    s["problems"] = {**s["problems"], pid: cast(Problem, {**p, "asks": [*p.get("asks", []), entry]})}
