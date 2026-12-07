"""班次模型开放道题的会话上限（体质修炼 007；docs/design/fenjue/tizhi-007-open-ceiling.md）。

班次模型的开放道题（开放道、开题时没抄入 exec_model）上，求解与复核会话只编 r1 及以下的规则（open-lane §3.2、§9；
适配层 solve_reach 用的是同一个数 OPEN_SHIFT_CEILING）。风险高于它的规则写进范围也永远连不上
（cz 2026-12-06 真机对照：开题批次手写，中继那行写成 r2，智能体申请拿到“已批准”却连不上，空转）。内核这一侧：

- 开题时拒，回话写明这道题的会话只开到哪一档、该怎么写；
- 扩权卡的展示里带 ceiling，网页与 pd 在卡上写明“批了也连不上”；批准本身照旧可以（卡上写明，不拦）；
- 做完模型的题、严格道的题不受影响：前者批了就开，后者随 Intent 的风险；练习道照旧由信封管（allow.max_risk）；
- 旧事件回放不变：这一道检查只在 validate 里，apply 不看。
"""

from __future__ import annotations

from conftest import HUMAN, Kernel
from test_scope_spans import CONT, SHIFT, WS, ask, net, open_body, why

from paoding_graph import views, wire_schema
from paoding_graph.contract import OPEN_SHIFT_CEILING, open_ceiling
from paoding_graph.reducer import apply, empty_state
from paoding_graph.replay import state_hash

RELAY = "relay.lab:8810"


def body_with(k: Kernel, *rules: dict, accept: str = "open") -> dict:
    return {**open_body(k, accept=accept), "scope": [WS, *rules]}


def test_a_shift_model_open_task_refuses_a_rule_above_the_session_ceiling_at_open():
    k = Kernel(SHIFT)
    code, detail = why(k, HUMAN, "open_problem", body_with(k, net(RELAY, risk="r2")))
    assert code == "schema_error"
    assert f"'{RELAY}' 写的是 r2" in detail and "这道题的会话只开 r1 及以下的规则，写进来也连不上" in detail
    assert "写成 r1，或走起草按风险表定档" in detail and "lanes.exec_model = continuous" in detail
    # 不只 net：会话上限对每一条规则都一样，工作区写成 r2 也永远编不进
    code, detail = why(k, HUMAN, "open_problem", body_with(k, {**WS, "pattern": "x", "risk": "r2"}))
    assert code == "schema_error" and "写的是 r2" in detail
    # 照 r1 写：开得出来，规则留着原样
    assert k.submit(HUMAN, "p1", "open_problem", body_with(k, net(RELAY, risk="r1"))) == "ok"
    assert k.state["problems"]["p1"]["scope"][-1] == net(RELAY, risk="r1")
    assert open_ceiling(k.state, "p1") == OPEN_SHIFT_CEILING == "r1"


def test_the_ceiling_is_only_for_the_shift_model_open_lane():
    k = Kernel(CONT)  # 做完模型的题：人写的规则批了就开（006-9），r2 照收
    assert k.submit(HUMAN, "p1", "open_problem", body_with(k, net(RELAY, risk="r2"))) == "ok"
    assert open_ceiling(k.state, "p1") is None
    k = Kernel(SHIFT)  # 严格道：r2 的规则随 r2 的 Intent 逐次批准，正当
    assert k.submit(HUMAN, "p1", "open_problem", body_with(k, net(RELAY, risk="r2"), accept="judge")) == "ok"
    assert open_ceiling(k.state, "p1") is None


def test_the_scope_card_names_the_ceiling_and_approving_above_it_is_still_allowed():
    k = Kernel(SHIFT)
    assert k.submit(HUMAN, "p1", "open_problem", body_with(k)) == "ok"
    rid = ask(k, RELAY)  # 风险表没有它：按 r2
    assert k.state["scope_requests"][rid]["rules"][0]["risk"] == "r2"
    d = views.card(k.state, "p1", "scope", rid, SHIFT)["display"]
    assert d["ceiling"] == "r1" and d["approve_enabled"] is True  # 卡上写明，不拦
    assert wire_schema.validate("ScopeDisplay", d) == []
    k = Kernel(CONT)
    assert k.submit(HUMAN, "p1", "open_problem", body_with(k)) == "ok"
    rid = ask(k, RELAY)
    assert "ceiling" not in views.card(k.state, "p1", "scope", rid, CONT)["display"]


def test_the_practice_lane_keeps_the_ceiling_of_its_envelope():
    """练习道是严格道，上限是信封的 allow.max_risk（现行 r0），开题时由信封拒（内核增量 13），不归 007。"""
    from test_practice_envelope import PCFG, legal

    k = Kernel(PCFG)
    body = legal()
    body["origin"]["statement_ref"] = k.art("p1", "input", b"statement")
    body["origin"]["draft"]["record"] = k.art("p1", "input", b"derivation")
    body["scope"][0]["risk"] = "r1"
    code, detail = why(k, HUMAN, "open_problem", body)
    assert code == "forbidden_op" and "练习道信封不许" in detail and "高于 r0" in detail
    assert "这道题的会话只开" not in detail
    body["scope"][0]["risk"] = "r0"
    assert k.submit(HUMAN, "p1", "open_problem", body) == "ok"
    assert open_ceiling(k.state, "p1") is None


def test_an_old_log_with_such_a_rule_still_applies_unchanged():
    """这一道检查只在 validate：改之前已经开出来的那种题（12-06 的那一道），日志照旧回放，题照旧在。"""
    k = Kernel(CONT)  # 借做完模型的配置把事件体写出来，再把 exec_model 拿掉，就是改之前班次模型开出的那一种
    assert k.submit(HUMAN, "p1", "open_problem", body_with(k, net(RELAY, risk="r2"))) == "ok"
    events = [
        {**e, "body": {x: y for x, y in e["body"].items() if x != "exec_model"}} if e["kind"] == "open_problem" else e
        for e in k.events
    ]
    st = empty_state()
    for e in events:
        st = apply(st, e)
    p = st["problems"]["p1"]
    assert "exec_model" not in p and p["scope"][-1] == net(RELAY, risk="r2") and open_ceiling(st, "p1") == "r1"
    assert state_hash(st) != state_hash(k.state)  # 只差 exec_model 那一个字段
    assert {**k.state["problems"]["p1"], "exec_model": None} == {**p, "exec_model": None}
