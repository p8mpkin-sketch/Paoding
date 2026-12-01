"""规则的来源字段 from（体质修炼 006-7；docs/design/fenjue/17-exec-model.md §7.3）。

题面里字面出现的地址开题时就在授权范围里，每条规则带它出自题面的哪里。内核这一侧要守住的：

- 只有开题时写下的规则可以带；开题只有人的令牌能提交。申请、随 Intent 的 needs_scope 里给了即拒。
- 形状查严：start、end、sentence 三个整数，可选 picked（只在为真时给）。
- 内核只存不解释：带不带来源，等级、画像、消费门都一样；撤销照常。
- 任务视图原样带出：任务页“开题时即可访问”读的就是它，与开题事件里的规则逐条一致。
- 不带来源的题，事件体与状态同以前逐字节相同。
"""

from __future__ import annotations

import dataclasses

import pytest
from conftest import CFG, HUMAN, Kernel, reason
from test_open_lane import lease_solve, solver
from test_scope_spans import WS, net, open_body, why

from paoding_graph import views, wire_schema
from paoding_graph.reducer import apply, empty_state
from paoding_graph.replay import state_hash

CONT = dataclasses.replace(CFG, grants_runtime=True, external_resources=frozenset({"net"}), exec_model="continuous")
SHIFT = dataclasses.replace(CONT, exec_model=None)
A = {"start": 4, "end": 18, "sentence": 1}
B = {"start": 60, "end": 76, "sentence": 2, "picked": True}


NONE = object()  # 这条规则不带来源


def body(k: Kernel, *origins: object, accept: str = "open") -> dict:
    out = open_body(k, *(f"h{i}.lab:80{i}" for i in range(len(origins))), accept=accept)
    for rule, f in zip(out["scope"][1:], origins, strict=True):
        if f is not NONE:
            rule["from"] = f
    return out


def opened(cfg=CONT, *origins: object) -> Kernel:
    k = Kernel(cfg)
    assert k.submit(HUMAN, "p1", "open_problem", body(k, *origins)) == "ok"
    return k


def test_rules_written_at_open_keep_where_they_came_from():
    k = opened(CONT, A, B, NONE)
    scope = k.state["problems"]["p1"]["scope"]
    assert [r.get("from") for r in scope] == [None, A, B, None]
    assert scope[0] == WS and "from" not in scope[3]
    assert k.events[-1]["body"]["scope"] == scope  # 事件体里就是这一份


def test_the_task_view_carries_it_and_matches_the_open_event_rule_by_rule():
    k = opened(CONT, A, B, NONE)
    shown = views.status(k.state, "p1")["problem"]["scope"]
    assert shown == k.events[-1]["body"]["scope"]
    for r in shown:
        assert wire_schema.validate("ScopeRule", r) == []
    stated = [(r["pattern"], r["from"]["sentence"], r["from"].get("picked", False)) for r in shown if "from" in r]
    assert stated == [("h0.lab:800", 1, False), ("h1.lab:801", 2, True)]  # 任务页“开题时即可访问”一栏的数据


@pytest.mark.parametrize(
    "bad",
    [
        {},
        {"start": 0, "end": 5},
        {"start": 0, "end": 5, "sentence": 1, "by": "model"},
        {"start": 5, "end": 5, "sentence": 1},
        {"start": 9, "end": 5, "sentence": 1},
        {"start": -1, "end": 5, "sentence": 1},
        {"start": 0, "end": 5, "sentence": 0},
        {"start": "0", "end": 5, "sentence": 1},
        {"start": 0, "end": 5.5, "sentence": 1},
        {"start": True, "end": 5, "sentence": 1},
        {"start": 0, "end": 5, "sentence": 1, "picked": False},
        {"start": 0, "end": 5, "sentence": 1, "picked": 1},
        {"start": 0, "end": 5, "sentence": 1, "quoted": True},
        [0, 5, 1],
        "题面第 1 句",
        None,
    ],
)
def test_a_badly_formed_origin_is_refused_at_open(bad):
    k = Kernel(CONT)
    assert why(k, HUMAN, "open_problem", body(k, bad))[0] == "schema_error"


def test_only_a_human_opens_so_only_a_human_writes_an_origin():
    k = Kernel(CONT)
    assert why(k, reason(), "open_problem", body(k, A))[0] == "forbidden_op"


def test_requests_and_intents_cannot_carry_an_origin():
    k = opened(CONT)
    lid = lease_solve(k)
    asked = {"rules": [{**net("q7.lab:8443"), "from": A}], "why": "题面里的服务"}
    for who in (solver(lid), HUMAN):  # 申请的规则只写 resource、pattern、actions
        assert why(k, who, "request_scope", asked)[0] == "schema_error"
    assert "scope_requests" not in k.state


def test_an_intents_needs_scope_does_not_keep_one():
    from test_scope_grants import workspace_open

    k = Kernel(dataclasses.replace(SHIFT, exec_model=None))
    workspace_open(k)
    need = {**net("q7.lab:8443", risk="r0"), "from": A}
    iid = k.submit(
        reason(),
        "p1",
        "add_intent",
        {"title": "读接口", "risk": "r0", "budget": {"usd_milli": 100, "wall_s": 60}, "needs_scope": [need]},
    )
    assert iid.startswith("i_")
    assert all("from" not in r for r in k.state["intents"][iid]["needs_scope"])


def test_the_kernel_stores_it_and_reads_nothing_from_it():
    """带不带来源，画像、等级与之后的每一步都一样：差别只在规则里多出的那一个字段。"""
    with_, without = opened(CONT, A, B), opened(CONT, NONE, NONE)
    pa, pb = with_.state["problems"]["p1"], without.state["problems"]["p1"]
    assert pa["profile"] == pb["profile"] and pa.get("exec_model") == pb.get("exec_model") == "continuous"
    strip = [{k: v for k, v in r.items() if k != "from"} for r in pa["scope"]]
    assert strip == pb["scope"]
    for k in (with_, without):
        assert k.submit(HUMAN, "p1", "revoke_scope", {"rule": 1, "reason": "不该开"}) == "ok"
    ra, rb = with_.state["problems"]["p1"]["scope"][1], without.state["problems"]["p1"]["scope"][1]
    assert "revoked" in ra and ra["from"] == A and "revoked" in rb  # 撤了的规则留在原位，来源还在


def test_any_task_may_carry_it_and_shift_tasks_run_as_before():
    """来源只是记录：班次模型的题、判定道的题带了也收（起草服务今天只在做完模型的开放道题上写它）。"""
    k = Kernel(SHIFT)
    assert k.submit(HUMAN, "p1", "open_problem", body(k, A)) == "ok"
    assert k.state["problems"]["p1"]["scope"][1]["from"] == A and "exec_model" not in k.state["problems"]["p1"]
    j = Kernel(SHIFT)
    assert j.submit(HUMAN, "p1", "open_problem", body(j, A, accept="judge")) == "ok"


def test_replay_rebuilds_the_same_state():
    k = opened(CONT, A, B)
    assert k.submit(HUMAN, "p1", "revoke_scope", {"rule": 2, "reason": "引用材料里的，不该勾"}) == "ok"
    again = empty_state()
    for ev in k.events:
        again = apply(again, ev)
    assert state_hash(again) == state_hash(k.state)


def test_without_an_origin_events_and_state_are_what_they_were():
    """不带来源的开题体：解析之后的规则只有原来那四个键，事件体同提交的逐字相同。"""
    k = Kernel(CONT)
    b = body(k, NONE, NONE)
    assert k.submit(HUMAN, "p1", "open_problem", b) == "ok"
    assert k.events[-1]["body"]["scope"] == b["scope"]
    assert all(set(r) == {"resource", "pattern", "actions", "risk"} for r in k.state["problems"]["p1"]["scope"])
