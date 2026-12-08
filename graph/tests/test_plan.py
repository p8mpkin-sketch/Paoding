"""做完模型的计划（体质修炼 010-1、010-2；docs/design/fenjue/17-exec-model.md §9.2；焚决 19 YH3）。

- 010-1 plan 事件：只由做完模型的题上在途的求解会话提交；不带 id 是新项（内核按次序编号写进事件体），带 id 改
  那一项、给了哪几样改哪几样；状态四种、字数、条数、引用的留档都只做机械检查。不进等级、不影响派工与终态。
- 010-2 状态视图在开放道题的 goal 里给 plan（列过计划才给），每一项带最后一次更新的 seq、ts 与租约。

旧日志（没有 plan 事件）逐字节回放：test_exec_model.py 钉住的状态哈希不动。
"""

from __future__ import annotations

import dataclasses

from conftest import CFG, HUMAN, Kernel
from test_exec_model import CONT, follow, kernel, state_of
from test_open_lane import answered, lease_solve, open_lane, release, solver

from paoding_graph import views, wire_schema
from paoding_graph import work as wk
from paoding_graph.reducer import apply, empty_state
from paoding_graph.reducer.plan import ITEMS_MAX, NOTE_MAX, TITLE_MAX
from paoding_graph.replay import replay, state_hash

THREE = [
    {"title": "找到报表系统的地址", "state": "doing", "note": "题面里有一个，先试它"},
    {"title": "登录并找到上个月的销售额", "state": "todo"},
    {"title": "交叉核对", "state": "todo"},
]


def plan(k: Kernel, lid: str, items: list[dict], pid: str = "p1") -> str:
    return k.submit(solver(lid), pid, "plan", {"items": items})


def rows(k: Kernel, pid: str = "p1") -> list[dict]:
    return k.state["problems"][pid].get("plan") or []


# ---------------------------------------------------------------- 010-1 写计划


def test_new_items_are_numbered_in_order_and_written_into_the_event():
    k = kernel()
    lid = lease_solve(k)
    assert plan(k, lid, THREE) == "ok"
    ev = k.events[-1]
    assert ev["kind"] == "plan" and ev["body"]["lease"] == lid
    assert [x["id"] for x in ev["body"]["items"]] == [1, 2, 3]  # 编号在事件体里：重放不靠推算
    assert [(x["id"], x["state"], x["note"], x["refs"]) for x in rows(k)] == [
        (1, "doing", "题面里有一个，先试它", []),
        (2, "todo", "", []),
        (3, "todo", "", []),
    ]
    assert all(x["seq"] == ev["seq"] and x["ts"] == ev["ts"] and x["lease"] == lid for x in rows(k))
    assert plan(k, lid, [{"title": "写交付", "state": "todo"}, {"title": "自检", "state": "todo"}]) == "ok"
    assert [x["id"] for x in rows(k)] == [1, 2, 3, 4, 5]


def test_an_update_changes_only_the_fields_it_gives_and_only_its_items():
    k = kernel()
    lid = lease_solve(k)
    assert plan(k, lid, THREE) == "ok"
    first = k.events[-1]["seq"]
    proof = k.art("p1", "exec", b"curl -I output")
    assert plan(k, lid, [{"id": 1, "state": "done", "note": "地址是 reports.lab:8443", "refs": [proof]}]) == "ok"
    one, two, _ = rows(k)
    got = (one["title"], one["state"], one["note"], one["refs"])
    assert got == ("找到报表系统的地址", "done", "地址是 reports.lab:8443", [proof])
    assert one["seq"] == k.events[-1]["seq"] and two["seq"] == first  # 没提到的项不动
    assert plan(k, lid, [{"id": 2, "title": "登录（只读账号）"}]) == "ok"
    assert rows(k)[1]["title"] == "登录（只读账号）" and rows(k)[1]["state"] == "todo"
    assert plan(k, lid, [{"id": 1, "note": ""}]) == "ok"  # 一句话可以清空
    assert rows(k)[0]["note"] == "" and rows(k)[0]["refs"] == [proof]
    # 同一次里改旧项、加新项
    both = [{"id": 2, "state": "stuck", "note": "账号被拒"}, {"title": "换个账号", "state": "doing"}]
    assert plan(k, lid, both) == "ok"
    assert [(x["id"], x["state"]) for x in rows(k)] == [(1, "done"), (2, "stuck"), (3, "todo"), (4, "doing")]


def test_plan_fields_are_checked_mechanically():
    k = kernel()
    lid = lease_solve(k)
    assert plan(k, lid, THREE) == "ok"
    other = kernel_with_second_task(k)
    authored = k.art("p1", "authored", b"notes", actor=solver(lid))
    bad = [
        ([], "schema_error"),  # 至少一项
        ([{"title": "x"}], "schema_error"),  # 新项要 state
        ([{"state": "todo"}], "schema_error"),  # 新项要 title
        ([{"title": "x", "state": "blocked"}], "schema_error"),  # 状态只有四种
        ([{"title": "", "state": "todo"}], "schema_error"),
        ([{"title": "两\n行", "state": "todo"}], "schema_error"),
        ([{"title": "长" * (TITLE_MAX + 1), "state": "todo"}], "schema_error"),
        ([{"title": "x", "state": "todo", "note": "长" * (NOTE_MAX + 1)}], "schema_error"),
        ([{"title": "x", "state": "todo", "why": "多了"}], "schema_error"),
        ([{"id": 9, "state": "done"}], "unknown_ref"),  # 没有这一项
        ([{"id": "1", "state": "done"}], "unknown_ref"),  # 编号是整数
        ([{"id": True, "state": "done"}], "unknown_ref"),
        ([{"id": 1}], "schema_error"),  # 改已有的项至少给一样
        ([{"id": 1, "state": "done"}, {"id": 1, "note": "又一次"}], "schema_error"),  # 一次里一项只出现一次
        ([{"id": 1, "state": "done", "refs": ["a_999"]}], "unknown_ref"),
        ([{"id": 1, "state": "done", "refs": [other]}], "scope_mismatch"),  # 别题的留档
        ([{"id": 1, "state": "done", "refs": [authored]}], "inadmissible_class"),  # 会话写的不是依据
    ]
    for items, code in bad:
        assert plan(k, lid, items) == code, items
    assert k.submit(solver(lid), "p1", "plan", {"items": THREE[:1], "extra": 1}) == "schema_error"
    assert k.submit(solver(lid), "p1", "plan", {"items": "一项"}) == "schema_error"
    assert [x["state"] for x in rows(k)] == ["doing", "todo", "todo"]  # 拒了的都没落


def kernel_with_second_task(k: Kernel) -> str:
    """同一个内核里再开一道做完模型的题 p2，返回它的一份执行留档。"""
    assert open_lane(k, "p2") == "ok"
    return k.art("p2", "exec", b"p2 output")


def test_a_plan_is_capped():
    k = kernel()
    lid = lease_solve(k)
    assert plan(k, lid, [{"title": f"第 {n} 件", "state": "todo"} for n in range(ITEMS_MAX + 1)]) == "schema_error"
    assert plan(k, lid, [{"title": f"第 {n} 件", "state": "todo"} for n in range(ITEMS_MAX)]) == "ok"
    assert plan(k, lid, [{"title": "再加一件", "state": "todo"}]) == "quota_exceeded"
    assert plan(k, lid, [{"id": ITEMS_MAX, "state": "done"}]) == "ok"  # 满了照样能改


def test_plan_is_only_for_the_in_flight_solver_of_a_continuous_task():
    k = kernel()
    lid = lease_solve(k)
    assert k.submit(HUMAN, "p1", "plan", {"items": THREE}) == "forbidden_op"  # 人不写计划（人用指导）
    verify = {"kind": "adapter", "id": "ad1", "session": lid, "role": "verify"}
    assert k.submit(verify, "p1", "plan", {"items": THREE}) == "forbidden_op"
    assert release(k, lid) == "ok"
    assert plan(k, lid, THREE) == "forbidden_op"  # 租约结束了
    shift = Kernel(dataclasses.replace(CONT, exec_model=None))  # 班次模型的开放道：计划写在工作区里
    assert open_lane(shift) == "ok"
    assert plan(shift, lease_solve(shift), THREE) == "forbidden_op"


def test_a_plan_does_not_change_dispatch_run_state_or_the_outcome():
    k = kernel()
    lid = lease_solve(k)
    before = (wk.work(k.state, "p1"), state_of(k), wk.run_state(k.state, "p1"))
    assert plan(k, lid, [{**THREE[0], "state": "stuck"}]) == "ok"
    assert (wk.work(k.state, "p1"), state_of(k), wk.run_state(k.state, "p1")) == before
    assert answered(k, lid).startswith("d_") and release(k, lid, outcome="done") == "ok"
    assert state_of(k) == "delivered" and "terminal" not in k.state["problems"]["p1"]


def test_the_plan_carries_over_to_the_next_round_and_the_next_session():
    k = kernel()
    lid = lease_solve(k)
    assert plan(k, lid, THREE) == "ok"
    assert answered(k, lid).startswith("d_") and release(k, lid, outcome="done") == "ok"
    assert follow(k) == "ok"  # 追问开下一轮：计划还在，接着改
    nxt = lease_solve(k)
    assert [x["id"] for x in rows(k)] == [1, 2, 3]
    assert plan(k, nxt, [{"id": 3, "state": "doing"}]) == "ok"
    assert rows(k)[2]["lease"] == nxt and rows(k)[0]["lease"] == lid


# ---------------------------------------------------------------- 010-2 视图


def test_status_view_carries_the_plan_and_matches_the_wire_schema():
    k = kernel()
    v = views.status(k.state, "p1")
    assert "plan" not in v["goal"]  # 没列过计划不给
    lid = lease_solve(k)
    proof = k.art("p1", "exec", b"out")
    assert plan(k, lid, THREE) == "ok"
    assert plan(k, lid, [{"id": 1, "state": "done", "refs": [proof]}]) == "ok"
    v = views.status(k.state, "p1")
    one = v["goal"]["plan"][0]
    assert one["title"]["register"] == "叙述" and one["note"]["register"] == "叙述"  # 会话写的
    assert one["refs"] == [{"id": proof, "class": "exec"}] and one["state"] == "done"
    env = {"as_of": k.state["seq"], "head": k.state["seq"], "view_hash": "0" * 64}
    assert wire_schema.validate("StatusView", {**env, **v}) == []


def test_history_is_in_the_log_and_replays():
    """当前的计划在状态里；历次更新是一条条事件：回放到任何一个序号，看到的就是那时的计划。"""
    k = kernel()
    lid = lease_solve(k)
    assert plan(k, lid, THREE) == "ok"
    mid = k.events[-1]["seq"]
    assert plan(k, lid, [{"id": 2, "state": "stuck", "note": "账号被拒"}]) == "ok"
    assert state_hash(replay(k.events, apply, empty_state())) == state_hash(k.state)
    then = replay([e for e in k.events if e["seq"] <= mid], apply, empty_state())
    assert [x["state"] for x in views.status(then, "p1")["goal"]["plan"]] == ["doing", "todo", "todo"]
    assert [x["state"] for x in views.status(k.state, "p1")["goal"]["plan"]] == ["doing", "stuck", "todo"]


def test_strict_tasks_never_see_the_op():
    k = Kernel(CFG)
    assert k.open("p1") == "ok"
    lid = k.submit(
        {"kind": "sinan", "id": "sn1"},
        "p1",
        "lease",
        {"kind": "bootstrap", "holder": "sn1", "reserve": {"usd_milli": 10, "wall_s": 60}, "ttl_s": 60},
    )
    boot = {"kind": "adapter", "id": "ad1", "session": lid, "role": "bootstrap"}
    assert k.submit(boot, "p1", "plan", {"items": THREE}) == "forbidden_op"
