"""做完模型的子任务（体质修炼 011；docs/design/fenjue/17-exec-model.md §8.5；焚决 19 YH4）。

- 011-1 spawn 事件：只由做完模型的题上在途的主循环（不带目标的求解租约）提交；把计划里的一项交给子任务，
  分出去的钱当场从主循环的预留里扣下；同一项同时至多一个没做完的子任务；同时没做完的至多 SPAWN_OPEN_MAX 个。
- 011-2 带目标的 solve：/work 给每个交出去、还没领过租约的子任务一条；预留不超过分给它的那一份；还没领时
  那一份照样算在题的预留里。主循环的“在做、重试、停”只看主循环自己的租约。子任务的租约结束时没花完的钱回到
  在途的主循环。这一轮交付、叫停、追问之后，还没领租约的子任务不再派。
- 011-3 子任务只改它自己那一项计划（state、note、refs），不交付、不求助、不再分。
- 011-4 状态视图在开放道题的 goal 里给 spawns（分过才给），状态从租约派生。

旧日志（没有 spawn 事件）逐字节回放：test_exec_model.py 钉住的状态哈希不动。
"""

from __future__ import annotations

import dataclasses
import random

import pytest
from conftest import CFG, HUMAN, Kernel
from test_exec_model import CONT, SINAN, WATCHDOG, follow, kernel, spend, state_of
from test_open_lane import answered, lease_solve, open_lane, release, solver

from paoding_graph import views, wire_schema
from paoding_graph import work as wk
from paoding_graph.reducer import apply, empty_state
from paoding_graph.reducer.spawn import BRIEF_MAX
from paoding_graph.replay import replay, state_hash

SIX = [{"title": f"第 {n} 道子题", "state": "todo"} for n in range(1, 7)]


def planned(k: Kernel, pid: str = "p1") -> str:
    """开一个主循环，列六项计划，返回主循环的租约。主循环的预留是 1000 毫美元。"""
    lid = lease_solve(k, pid)
    assert k.submit(solver(lid), pid, "plan", {"items": SIX}) == "ok"
    return lid


def spawn(k: Kernel, lid: str, item: int, usd: int | None = 200, pid: str = "p1", **extra) -> str:
    """usd=None：钱池的子任务（体质修炼 015），不带份额。"""
    body = {"item": item, "brief": f"把第 {item} 道子题做出来，答案交平台前先在本地核对", **extra}
    if usd is not None:
        body["usd_milli"] = usd
    return k.submit(solver(lid), pid, "spawn", body)


def lease_sub(k: Kernel, sid: str, usd: int = 200, pid: str = "p1") -> str:
    body = {"kind": "solve", "target": sid, "holder": "sn1", "reserve": {"usd_milli": usd, "wall_s": 600}, "ttl_s": 600}
    return k.submit(SINAN, pid, "lease", body)


def reserve(k: Kernel, lid: str) -> int:
    return int(k.state["leases"][lid]["reserve"]["usd_milli"])


def offered(k: Kernel, pid: str = "p1") -> list[str | None]:
    return [w.get("target") for w in wk.work(k.state, pid) if w["kind"] == "solve"]


def spawn_states(k: Kernel, pid: str = "p1") -> list[str]:
    return [x["state"] for x in views.status(k.state, pid)["goal"].get("spawns", [])]


# ---------------------------------------------------------------- 011-1 分出子任务


def test_a_pooled_spawn_takes_nothing_from_the_main_loop_and_is_paid_from_the_task_when_leased():
    """体质修炼 015-1、015-2：不带 usd_milli 的 spawn 不动主循环的预留、不占题的预留；领租约时预留只受 fits 管。"""
    k = kernel()
    lid = planned(k)
    view = wk.budget_view(k.state, "p1")
    before, cap = view["reserved"]["usd_milli"], view["cap"]["usd_milli"]
    sid = spawn(k, lid, 2, None)
    assert k.events[-1]["kind"] == "spawn" and "usd_milli" not in k.events[-1]["body"]
    assert reserve(k, lid) == 1000  # 主循环的预留不动
    assert wk.budget_view(k.state, "p1")["reserved"]["usd_milli"] == before  # 还没领：什么都不占
    assert offered(k) == [sid] and spawn_states(k) == ["pending"]
    free = cap - view["spent"]["usd_milli"] - before
    assert lease_sub(k, sid, free + 1) == "over_budget"  # 超过题里剩下的
    sub = lease_sub(k, sid, 400)
    assert sub.startswith("l_") and reserve(k, sub) == 400
    assert wk.budget_view(k.state, "p1")["reserved"]["usd_milli"] == before + 400
    assert spawn_states(k) == ["running"] and state_of(k) == "working"
    assert "usd_milli" not in views.status(k.state, "p1")["goal"]["spawns"][0]


def test_a_pooled_subtask_gives_its_leftover_back_to_the_task_not_the_main_loop():
    """体质修炼 015-3：钱池的子任务结束，没花完的随租约回到题里；在途的主循环预留不变。"""
    k = kernel()
    lid = planned(k)
    sub = lease_sub(k, spawn(k, lid, 1, None), 300)
    spend(k, sub, 120)
    before = wk.budget_view(k.state, "p1")["reserved"]["usd_milli"]
    assert release(k, sub, outcome="done") == "ok"
    assert reserve(k, lid) == 1000
    assert wk.budget_view(k.state, "p1")["reserved"]["usd_milli"] == before - 300
    assert spawn_states(k) == ["done"]


def test_a_pooled_spawn_is_checked_like_any_other():
    """015 只放开份额这一样：计划项、交代、同一项没做完、同时没做完的上限照旧；给了份额照旧要够 50。"""
    k = kernel()
    lid = planned(k)
    assert k.submit(solver(lid), "p1", "spawn", {"item": 1}) == "schema_error"
    assert spawn(k, lid, 9, None) == "unknown_ref"
    assert spawn(k, lid, 1, 49) == "schema_error"
    assert spawn(k, lid, 1, None).startswith("sp_")
    assert spawn(k, lid, 1, None) == "conflict_leased"  # 同一项还没做完


def test_spawn_hands_an_item_over_and_lends_from_the_main_reserve():
    k = kernel()
    lid = planned(k)
    before = wk.budget_view(k.state, "p1")["reserved"]["usd_milli"]
    sid = spawn(k, lid, 2, 300, wall_s=900)
    assert sid == f"sp_{k.events[-1]['seq']}"
    ev = k.events[-1]
    assert ev["kind"] == "spawn" and ev["body"]["lease"] == lid
    sp = k.state["problems"]["p1"]["spawns"][0]
    assert (sp["id"], sp["item"], sp["usd_milli"], sp["wall_s"], sp["lease"]) == (sid, 2, 300, 900, lid)
    assert reserve(k, lid) == 700  # 当场从主循环的预留里扣下
    assert wk.budget_view(k.state, "p1")["reserved"]["usd_milli"] == before  # 还没领租约：那一份照样占着
    assert offered(k) == [sid]  # 主循环在做：/work 只给这个子任务
    assert state_of(k) == "working"


def test_spawn_fields_are_checked_mechanically():
    k = kernel()
    lid = planned(k)
    bad = [
        ({"item": 2, "usd_milli": 100}, "schema_error"),  # brief 必给（usd_milli 不给是钱池的子任务，体质修炼 015）
        ({"item": 2, "usd_milli": 100}, "schema_error"),  # brief 必给
        ({"item": 2, "brief": "x", "usd_milli": 100, "why": "y"}, "schema_error"),  # 多余字段
        ({"item": 7, "brief": "x", "usd_milli": 100}, "unknown_ref"),  # 计划里没有第 7 项
        ({"item": "2", "brief": "x", "usd_milli": 100}, "unknown_ref"),
        ({"item": 2, "brief": "  ", "usd_milli": 100}, "schema_error"),
        ({"item": 2, "brief": "x" * (BRIEF_MAX + 1), "usd_milli": 100}, "schema_error"),
        ({"item": 2, "brief": "x", "usd_milli": wk.SPAWN_MIN_USD_MILLI - 1}, "schema_error"),
        ({"item": 2, "brief": "x", "usd_milli": 100.5}, "schema_error"),
        ({"item": 2, "brief": "x", "usd_milli": 100, "wall_s": 59}, "schema_error"),
        ({"item": 2, "brief": "x", "usd_milli": 100, "wall_s": 3601}, "schema_error"),  # 长过题的时限
    ]
    for body, code in bad:
        assert k.submit(solver(lid), "p1", "spawn", body) == code, body
    assert "spawns" not in k.state["problems"]["p1"] and reserve(k, lid) == 1000  # 拒了的都没落
    assert spawn(k, lid, 2, 100).startswith("sp_")
    assert spawn(k, lid, 2, 100) == "conflict_leased"  # 同一项已有没做完的子任务


def test_a_spawn_needs_a_plan_item():
    k = kernel()
    lid = lease_solve(k)
    assert spawn(k, lid, 1) == "unknown_ref"  # 先用 plan 列出来


def test_the_main_loop_keeps_a_third_of_what_it_has_left_and_stays_below_its_line():
    k = kernel()
    lid = planned(k)
    spend(k, lid, 300)  # 预留 1000，已花 300，没花的 700
    # 留三分之一：700 - 234 = 466；已花不超过新预留的 80%：1000 - 375 = 625。取小的
    assert wk.lendable(k.state, k.state["leases"][lid]) == 466
    assert spawn(k, lid, 1, 467) == "over_budget"
    assert spawn(k, lid, 1, 466).startswith("sp_")
    assert reserve(k, lid) == 534 and wk.lendable(k.state, k.state["leases"][lid]) == 156
    spend(k, lid, 120)  # 已花 420：新预留至少 525，只剩 9 能分，不到一份的下限
    assert spawn(k, lid, 2, wk.SPAWN_MIN_USD_MILLI) == "over_budget"


def test_open_subtasks_are_capped():
    k = kernel()
    lid = lease_solve(k)
    items = [{"title": f"第 {n} 件", "state": "todo"} for n in range(1, wk.SPAWN_OPEN_MAX + 2)]
    assert k.submit(solver(lid), "p1", "plan", {"items": items}) == "ok"
    for n in range(1, wk.SPAWN_OPEN_MAX + 1):
        assert spawn(k, lid, n, 50).startswith("sp_")
    assert spawn(k, lid, wk.SPAWN_OPEN_MAX + 1, 50) == "quota_exceeded"


def test_only_the_main_loop_of_a_continuous_task_spawns():
    k = kernel()
    lid = planned(k)
    sid = spawn(k, lid, 1)
    sub = lease_sub(k, sid)
    assert spawn(k, sub, 2) == "forbidden_op"  # 子任务不再分
    assert k.submit(HUMAN, "p1", "spawn", {"item": 2, "brief": "x", "usd_milli": 100}) == "forbidden_op"
    assert release(k, lid) == "ok"
    assert spawn(k, lid, 2) == "forbidden_op"  # 结束了的租约
    # 班次模型的开放道：没有计划，也没有子任务
    shifts = Kernel(dataclasses.replace(CFG, grants_runtime=True))
    assert open_lane(shifts) == "ok"
    other = lease_solve(shifts)
    body = {"item": 1, "brief": "x", "usd_milli": 100}
    assert shifts.submit(solver(other), "p1", "spawn", body) == "forbidden_op"


# ---------------------------------------------------------------- 011-2 子任务的租约


def test_a_subtask_is_leased_once_with_at_most_its_share():
    k = kernel()
    lid = planned(k)
    sid = spawn(k, lid, 3, 250)
    assert lease_sub(k, sid, 251) == "over_budget"
    sub = lease_sub(k, sid, 250)
    assert sub.startswith("l_") and k.state["leases"][sub]["target"] == sid
    assert lease_sub(k, sid, 250) == "conflict_leased"  # 在途
    assert release(k, sub, outcome="failed") == "ok"
    assert lease_sub(k, sid, 250) == "forbidden_op"  # 只领一次：出错结束了由主循环决定要不要再交
    assert spawn_states(k) == ["failed"]
    assert spawn(k, lid, 3, 100).startswith("sp_")  # 同一项可以再交一次


def test_pending_shares_stay_reserved_until_leased():
    k = kernel()
    lid = planned(k)
    base = wk.budget_view(k.state, "p1")["reserved"]["usd_milli"]
    a, b = spawn(k, lid, 1, 300), spawn(k, lid, 2, 200)
    assert wk.budget_view(k.state, "p1")["reserved"]["usd_milli"] == base
    assert lease_sub(k, a, 300).startswith("l_")  # 领租约：那一份从“交出去”挪到这条租约上，合计不变
    assert wk.budget_view(k.state, "p1")["reserved"]["usd_milli"] == base
    assert offered(k) == [b]
    # 主循环换届：占着的是在做的子任务 300 与还没领的 200，新的主循环至多领 4500
    assert release(k, lid) == "ok"
    assert wk.budget_view(k.state, "p1")["reserved"]["usd_milli"] == 500

    def main(usd: int) -> str:
        body = {"kind": "solve", "holder": "sn1", "reserve": {"usd_milli": usd, "wall_s": 600}, "ttl_s": 600}
        return k.submit(SINAN, "p1", "lease", body)

    assert main(4501) == "over_budget" and main(4500).startswith("l_")


def test_subtasks_do_not_change_what_the_main_loop_is_doing():
    k = kernel()
    lid = planned(k)
    sid = spawn(k, lid, 1)
    sub = lease_sub(k, sid)
    assert wk.run_state(k.state, "p1") == {"state": "working", "lease": lid}
    assert release(k, lid) == "ok"  # 主循环换届：子任务照常在做，/work 再给主循环
    assert state_of(k) == "scheduling" and offered(k) == [None]
    again = lease_solve(k)
    assert wk.run_state(k.state, "p1") == {"state": "working", "lease": again}
    assert release(k, sub, outcome="failed") == "ok"
    assert state_of(k) == "working"  # 子任务出错不算主循环在重试


def test_leftover_returns_to_the_main_loop_in_flight():
    k = kernel()
    lid = planned(k)
    sid = spawn(k, lid, 1, 600)
    sub = lease_sub(k, sid, 600)
    spend(k, sub, 250)
    assert reserve(k, lid) == 400
    assert release(k, sub, outcome="done") == "ok"
    assert reserve(k, lid) == 750  # 没花的 350 回到主循环
    # 主循环不在了：没花的回到题里（不再占着）
    sid2 = spawn(k, lid, 2, 300)
    sub2 = lease_sub(k, sid2, 300)
    assert release(k, lid) == "ok"
    before = wk.budget_view(k.state, "p1")["reserved"]["usd_milli"]
    assert release(k, sub2, outcome="done") == "ok"
    assert wk.budget_view(k.state, "p1")["reserved"]["usd_milli"] == before - 300
    # 换届后的主循环在途时，回到它那里
    k2 = kernel()
    m1 = planned(k2)
    s = lease_sub(k2, spawn(k2, m1, 1, 500), 500)
    assert release(k2, m1) == "ok"
    m2 = lease_solve(k2)
    assert release(k2, s, outcome="nothing") == "ok"
    assert reserve(k2, m2) == 1500


def test_after_delivery_halt_or_follow_up_unleased_subtasks_are_dropped():
    k = kernel()
    lid = planned(k)
    pending = spawn(k, lid, 1, 300)
    running = lease_sub(k, spawn(k, lid, 2, 200), 200)
    assert spawn_states(k) == ["pending", "running"]
    assert answered(k, lid).startswith("d_")
    assert offered(k) == [] and spawn_states(k) == ["dropped", "running"]
    assert lease_sub(k, pending, 300) == "forbidden_op"
    assert all(sp["id"] != pending for sp in wk.pending_spawns(k.state, "p1"))
    assert release(k, running, outcome="nothing") == "ok"
    assert release(k, lid, outcome="done") == "ok"
    assert follow(k) == "ok"  # 新的一轮：上一轮的子任务不再派
    assert offered(k) == [None] and spawn_states(k) == ["dropped", "failed"]
    # 叫停
    k2 = kernel()
    m = planned(k2)
    sp = spawn(k2, m, 1, 300)
    assert k2.submit(HUMAN, "p1", "halt", {}) == "ok"
    assert offered(k2) == [] and spawn_states(k2) == ["dropped"]
    assert sp.startswith("sp_")


# ---------------------------------------------------------------- 011-3 子任务能做什么


def test_a_subtask_only_writes_back_its_own_item():
    k = kernel()
    lid = planned(k)
    sub = lease_sub(k, spawn(k, lid, 4))
    proof = k.art("p1", "exec", b"local check passed")
    mine = {"items": [{"id": 4, "state": "done", "note": "本地核对过，已交平台", "refs": [proof]}]}
    assert k.submit(solver(sub), "p1", "plan", mine) == "ok"
    row = k.state["problems"]["p1"]["plan"][3]
    assert (row["state"], row["lease"], row["refs"]) == ("done", sub, [proof])
    for items in (
        [{"id": 3, "state": "doing"}],  # 别的项
        [{"id": 4, "state": "done"}, {"id": 5, "state": "doing"}],
        [{"title": "新的一项", "state": "todo"}],  # 加项
        [{"id": 4, "title": "改个标题"}],  # 改标题
    ):
        assert k.submit(solver(sub), "p1", "plan", {"items": items}) == "forbidden_op", items
    assert answered(k, sub) == "forbidden_op"  # 不交付
    ask = {"question": "账号是哪个？", "needs": ["账号"]}
    assert k.submit(solver(sub), "p1", "ask", ask) == "forbidden_op"  # 不求助


# ---------------------------------------------------------------- 011-4 视图与回放


def test_status_view_lists_spawns_and_matches_the_wire_schema():
    k = kernel()
    lid = planned(k)
    assert "spawns" not in views.status(k.state, "p1")["goal"]  # 没分过不给
    sid = spawn(k, lid, 2, 300, wall_s=600)
    sub = lease_sub(k, sid, 300)
    spend(k, sub, 40)
    v = views.status(k.state, "p1")
    one = v["goal"]["spawns"][0]
    assert one["brief"]["register"] == "叙述"  # 主循环写的
    assert (one["id"], one["item"], one["state"], one["sub_lease"], one["spent_usd_milli"]) == (
        sid,
        2,
        "running",
        sub,
        40,
    )
    assert release(k, sub, outcome="done") == "ok"
    v = views.status(k.state, "p1")
    assert v["goal"]["spawns"][0]["state"] == "done" and v["goal"]["spawns"][0]["outcome"] == "done"
    env = {"as_of": k.state["seq"], "head": k.state["seq"], "view_hash": "0" * 64}
    assert wire_schema.validate("StatusView", {**env, **v}) == []


def test_history_replays_to_the_same_state():
    k = kernel()
    lid = planned(k)
    sid = spawn(k, lid, 1, 400)
    mid = k.events[-1]["seq"]
    sub = lease_sub(k, sid, 400)
    spend(k, sub, 100)
    assert release(k, sub, outcome="done") == "ok"
    assert state_hash(replay(k.events, apply, empty_state())) == state_hash(k.state)
    then = replay([e for e in k.events if e["seq"] <= mid], apply, empty_state())
    assert [x["state"] for x in views.status(then, "p1")["goal"]["spawns"]] == ["pending"]
    assert then["leases"][lid]["reserve"]["usd_milli"] == 600 and reserve(k, lid) == 900


# ---------------------------------------------------------------- 性质：任意事件序列


def _walk(rng: random.Random, k: Kernel) -> None:
    """随机走一步合法或不合法的操作；不合法的被内核拒掉，状态不变。花费只花在在途租约还没花完的预留里
    （代理按租约的预留拒，花超的一步不会发生）。"""
    live = wk.active_leases(k.state, "p1")
    mains = [l["id"] for l in live if wk.main_solve(l)]
    subs = [l["id"] for l in live if wk.sub_solve(l)]
    main = mains[0] if mains else "l_0"
    pick = rng.choices(range(12), weights=[2, 1, 4, 4, 3, 3, 3, 1, 1, 1, 1, 1])[0]
    k.ts += rng.choice([1, 1, 50_000, 700_000])
    if pick == 0:
        lease_solve(k)
    elif pick == 1 and mains:
        n = len(k.state["problems"]["p1"].get("plan") or [])
        k.submit(solver(main), "p1", "plan", {"items": [{"title": f"第 {n + 1} 件", "state": "todo"}]})
    elif pick == 2:
        items = len(k.state["problems"]["p1"].get("plan") or [])
        spawn(
            k,
            main,
            rng.randint(1, max(1, items)),
            None if rng.random() < 0.4 else rng.choice([50, 200, 700]),  # 015：一部分走钱池
            **({"wall_s": 600} if rng.random() < 0.3 else {}),
        )
    elif pick == 3:
        for sp in wk.pending_spawns(k.state, "p1")[:1]:
            if "usd_milli" in sp:
                lease_sub(k, sp["id"], int(sp["usd_milli"]) - rng.choice([0, 0, 10]))
            else:  # 钱池的子任务：预留由司南定，内核只用 fits 把关（大的会被拒）
                lease_sub(k, sp["id"], rng.choice([50, 400, 5_000, 60_000]))
    elif pick in (4, 5) and live:
        l = rng.choice(live)
        left = int(l["reserve"]["usd_milli"]) - wk.lease_spent(k.state, l["id"])
        if left > 0:
            spend(k, l["id"], rng.randint(1, left))
    elif pick == 6 and subs:
        release(k, rng.choice(subs), outcome=rng.choice(["done", "failed", "nothing"]))
    elif pick == 7 and mains:
        release(k, main, outcome=rng.choice(["done", "failed", "nothing"]))
    elif pick == 8 and mains:
        answered(k, main)
    elif pick == 9:
        k.submit(HUMAN, "p1", "halt", {})
    elif pick == 10:
        follow(k, **({"budget_add_usd_milli": 3000} if rng.random() < 0.5 else {}))
    elif pick == 11 and live:
        k.submit(WATCHDOG, "p1", "expire_lease", {"lease": rng.choice(live)["id"]})


@pytest.mark.parametrize("seed", range(40))
def test_lending_never_overcommits_the_task_on_any_event_sequence(seed):
    """借出与归还不凭空多出钱：已结束租约的花费加上题里占着的（在途租约的预留与还没领的份额）不超过题预算。
    子任务至多领一次租约、目标总是存在的子任务；主循环的状态只看主循环。"""
    rng = random.Random(seed)
    k = Kernel(dataclasses.replace(CONT, open_cap_usd_milli=40_000))
    assert open_lane(k) == "ok"
    planned(k)
    for _ in range(150):
        k.ts += 10**9 if rng.random() < 0.05 else 0  # 偶尔让在途租约到期
        _walk(rng, k)
        st = k.state
        view = wk.budget_view(st, "p1")
        ended = sum(wk.lease_spent(st, l["id"]) for l in wk.leases_of(st, "p1") if not l["active"])
        assert ended + view["reserved"]["usd_milli"] <= view["cap"]["usd_milli"], k.events[-1]
        subs = [l for l in wk.leases_of(st, "p1") if wk.sub_solve(l)]
        assert len({l["target"] for l in subs}) == len(subs)
        assert all(wk.spawn_of(st, "p1", l["target"]) is not None for l in subs)
        rs = wk.run_state(st, "p1")
        if rs is not None and rs["state"] == "working":
            assert wk.main_solve(st["leases"][rs["lease"]])
    assert state_hash(replay(k.events, apply, empty_state())) == state_hash(k.state)


def test_the_contract_lists_spawns_for_the_adapter():
    """适配层经契约读子任务（不 import work）：每一项带派生状态、领到的租约与花费。"""
    from paoding_graph.contract import spawns

    k = kernel()
    lid = planned(k)
    assert spawns(k.state, "p1") == []
    a, b = spawn(k, lid, 1, 300), spawn(k, lid, 2, 200)
    sub = lease_sub(k, a, 300)
    spend(k, sub, 30)
    got = [
        (x["id"], x["item"], x["state"], x.get("sub_lease"), x.get("spent_usd_milli")) for x in spawns(k.state, "p1")
    ]
    assert got == [(a, 1, "running", sub, 30), (b, 2, "pending", None, None)]
