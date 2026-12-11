"""子任务族：spawn（体质修炼 011，docs/design/fenjue/17-exec-model.md §8.5；焚决 19 YH4）。

做完模型的题里，主循环（不带目标的求解租约）把计划里的一项交给一个子任务：一段交代、从自己的预留里分出去的一份
钱、可选的一段时限。分出去的钱当场从主循环的预留里扣下，记在子任务名下（还没领租约时照样算在题的预留里）；
/work 给这个子任务一条带目标的 solve，司南照常领租约，预留就是这一份。子任务的租约结束时，没花完的钱回到在途的
主循环（reducer.lease）。一个子任务只领一次租约：出错结束了由主循环决定要不要再交一次。

子任务各自的上下文、各自的活动与花费；它不交付、不求助、不再分，只改它自己那一项计划（reducer.plan）。
只有主循环能交付。内核只做机械检查：席位、计划项存在、同一项没有没做完的子任务、份额在主循环分得出的范围里、
同时没做完的子任务不超过上限。交代写得好不好、该不该分，内核不判断。

不带 usd_milli 的 spawn 从题的钱池里领（体质修炼 015，焚决 26 QY6）：分的时候不动主循环的预留，也不占题的预留；
钱在领租约时由司南按池子定，内核照常用 fits 把关（题里占着的总数不超过上限）。子任务结束时没花完的钱随租约的
预留一起回到题里，不回主循环。r5 里子任务判输，是因为分出去的钱扣在主循环的预留上，主循环的收尾线以那份预留作
分母，开题不久就过线（23 第 5.1 节）：钱池这一种不碰主循环的预留。
"""

from __future__ import annotations

from typing import cast

from .. import work as wk
from ..parse import Obj
from ..state import Actor, Body, Event, Lease, Problem, State
from .common import Config, Ok, Reject

BRIEF_MAX = 600  # 交代：一段话，说清这一项要做到什么、已知什么
WALL_MIN_S = 60


def _v_spawn(state: State, actor: Actor, pid: str, body: Obj, cfg: Config) -> Ok | Reject:
    p = state["problems"][pid]
    if p["goal"]["accept"] != "open" or not wk.continuous(state, pid):
        return Reject("forbidden_op", "子任务只用于做完模型的题")
    lease = state["leases"].get(actor.get("session") or "")
    if lease is None or lease["problem_id"] != pid or not lease["active"] or lease["kind"] != "solve":
        return Reject("forbidden_op", "子任务只由本题在途的求解会话分出")
    if not wk.main_solve(lease):
        return Reject("forbidden_op", "子任务不能再分子任务：只有主循环能分")
    allowed = {"item", "brief", "usd_milli", "wall_s"}
    if not body.keys() <= allowed or not {"item", "brief"} <= body.keys():
        return Reject("schema_error", "spawn 的字段为 item、brief，可选 usd_milli（不给就从题的钱池里领）、wall_s")
    item = body.get("item")
    have = {int(x["id"]): x for x in p.get("plan") or []}
    if type(item) is not int or item not in have:
        return Reject("unknown_ref", f"item 须是这道题计划里已有的项（1 到 {len(have)}）；先用 plan 列出来")
    brief = body.text("brief").strip()
    if not brief or len(brief) > BRIEF_MAX:
        return Reject("schema_error", f"brief 须非空、不超过 {BRIEF_MAX} 字")
    pooled = "usd_milli" not in body  # 体质修炼 015：不给份额的从题的钱池里领，领租约时才定多少
    usd = body.get("usd_milli")
    if not pooled and (type(usd) is not int or usd < wk.SPAWN_MIN_USD_MILLI):
        return Reject("schema_error", f"usd_milli 是整数，至少 {wk.SPAWN_MIN_USD_MILLI}（毫美元）")
    wall = body.get("wall_s")
    cap_wall = int(p["budget"].get("wall_s") or 0)
    if wall is not None and (type(wall) is not int or wall < WALL_MIN_S or (cap_wall and wall > cap_wall)):
        return Reject("schema_error", f"wall_s 是整数秒，至少 {WALL_MIN_S}，不超过题的时限")
    start = wk.open_round(state, pid)
    open_now: list[str] = []
    for sp in p.get("spawns") or []:
        if sp["seq"] <= start:
            continue
        st, _ = wk.spawn_state(state, pid, sp)
        if st in ("pending", "running"):
            open_now.append(str(sp["id"]))
            if sp["item"] == item:
                return Reject("conflict_leased", f"第 {item} 项已经交给子任务 {sp['id']}，它还没做完")
    if len(open_now) >= wk.SPAWN_OPEN_MAX:
        return Reject("quota_exceeded", f"已有 {wk.SPAWN_OPEN_MAX} 个子任务没做完：等它们写回再分")
    room = wk.lendable(state, lease)
    if not pooled and cast(int, usd) > room:
        return Reject(
            "over_budget",
            f"这一份至多 {room} 毫美元：分出去之后，主循环自己没花的要留三分之一，已花的不超过新预留的 "
            f"{wk.SPAWN_SPENT_PCT}%",
        )
    out: Body = {"lease": lease["id"], "item": item, "brief": brief, **({} if pooled else {"usd_milli": usd})}
    if wall is not None:
        out["wall_s"] = wall
    return Ok(out)


def _a_spawn(s: State, ev: Event) -> None:
    pid, body = ev["problem_id"], ev["body"]
    p = s["problems"][pid]
    sp = {"id": f"sp_{ev['seq']}", **body, "seq": ev["seq"], "ts": ev["ts"]}
    s["problems"] = {**s["problems"], pid: cast(Problem, {**p, "spawns": [*(p.get("spawns") or []), sp]})}
    if "usd_milli" not in body:  # 体质修炼 015：钱池的子任务，主循环的预留不动
        return
    main = s["leases"][body["lease"]]
    reserve = {**main["reserve"], "usd_milli": int(main["reserve"]["usd_milli"]) - int(body["usd_milli"])}
    s["leases"] = {**s["leases"], main["id"]: cast(Lease, {**main, "reserve": reserve})}
