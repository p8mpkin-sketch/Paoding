"""盖一段端口的规则（体质修炼 006-8；docs/design/fenjue/17-exec-model.md §7.3）。

规则的地址另有两种形状：端口段 `主机:低-高` 与整台主机 `主机:*`。内核这一侧要守住的：

- 只收人写的：开题时的范围、人自己提的申请、人在扩权卡上把申请的端口改宽。会话的申请与 Intent 的
  needs_scope 里出现即拒。
- 只在做完模型的题上收（只有任务级环境的出口网关执行得了），并且形状开关（Config.scope_spans）开着。
- 盖一段端口的申请一律出卡，名单不自动批。
- 改宽只能在同一台主机上，并且盖住申请的那个口；风险按改后的写法重查，只升不降。
- 开关关着、不是做完模型的题：事件体与状态同以前逐字节相同。

焚决自己的保留服务口在段内与整机通配内硬拒，是执行层出口网关的事：executor/tests/test_egress.py。
"""

from __future__ import annotations

import dataclasses

import pytest
from conftest import CFG, HUMAN, Kernel, explore, reason
from test_open_lane import lease_solve, solver
from test_scope_grants import workspace_open

from paoding_graph import views, wire_schema
from paoding_graph.cards import seen as seen_card
from paoding_graph.reducer import ReadonlyAllow, Reject, apply, empty_state, validate
from paoding_graph.reducer.common import SPANS_HUMAN, SPANS_MODEL, SPANS_OFF
from paoding_graph.replay import state_hash
from paoding_graph.resources import covers, rule_target, span_like
from paoding_graph.service import GRAPH_ACTOR

SHIFT = dataclasses.replace(CFG, grants_runtime=True, external_resources=frozenset({"net"}), scope_spans=True)
CONT = dataclasses.replace(SHIFT, exec_model="continuous")  # 做完模型，形状开关开着
OFF = dataclasses.replace(CONT, scope_spans=False)
WS = {"resource": "workspace", "pattern": "", "actions": ["read", "write"], "risk": "r0"}
ONE = "q7.lab:8443"
SPAN = "q7.lab:8000-9000"
WHOLE = "q7.lab:*"


def net(pattern: str, **extra) -> dict:
    return {"resource": "net", "pattern": pattern, "actions": ["connect"], **extra}


def open_body(k: Kernel, *patterns: str, accept: str = "open") -> dict:
    st = k.art("p1", "input", b"statement")
    goal = {"statement": "帮我查清楚 X", "accept": "open"}
    if accept != "open":
        goal = {"statement": "g", "check": {"judge_id": "exact_match"}, "max_attempts": 3, "accept": accept}
    return {
        "title": "t",
        "origin": {"statement_ref": st, "materials": []},
        "goal": goal,
        "scope": [WS, *(net(p, risk="r1") for p in patterns)],
        "budget": {"usd_milli": 5000, "wall_s": 3600, "verify_share": 0.2, "bootstrap_share": 0.3},
        "env": {"base": "basic", "baseline_ref": "base@1"},
        "judges": [] if accept == "open" else ["exact_match"],
    }


def opened(cfg=CONT, *patterns: str) -> Kernel:
    k = Kernel(cfg)
    assert k.submit(HUMAN, "p1", "open_problem", open_body(k, *patterns)) == "ok"
    return k


def why(k: Kernel, actor: dict, kind: str, body: dict) -> tuple[str, str]:
    r = validate(k.state, actor, "p1", kind, body, k.cfg, k.ts + 1)
    assert isinstance(r, Reject), r
    return r.code, r.detail


def ask(k: Kernel, pattern: str, actor: dict | None = None) -> str:
    who = actor or solver(lease_solve(k))
    return k.submit(who, "p1", "request_scope", {"rules": [net(pattern)], "why": "题面里的服务"})


def grant(k: Kernel, rid: str, **extra) -> str:
    body = {"request": rid, "decision": "approve", "seen": seen_card(k.state, "p1", "scope", rid), **extra}
    return k.submit(HUMAN, "p1", "grant_scope", body)


def patterns(k: Kernel) -> list[str]:
    return [r["pattern"] for r in k.state["problems"]["p1"]["scope"] if r["resource"] == "net"]


# ---------------------------------------------------------------- 形状


def test_the_three_shapes_and_what_counts_as_a_span():
    assert rule_target("net", ONE) == ("q7.lab", 8443, 8443)
    assert rule_target("net", SPAN) == ("q7.lab", 8000, 9000)
    assert rule_target("net", "Q7.Lab:*") == ("q7.lab", 1, 65535)  # 主机不分大小写
    assert not span_like("net", ONE) and span_like("net", SPAN) and span_like("net", WHOLE)
    assert not span_like("net", "my-host") and not span_like("net", "my-host:443")  # 连字符在主机名里的不算
    assert not span_like("workspace", "a:*")  # 这种资源没有这两种形状
    for bad in ("q7.lab:9000-8000", "q7.lab:80-80", "q7.lab:0-10", "q7.lab:1-70000", "*:*", "*.lab:*", ":*"):
        assert span_like("net", bad) and rule_target("net", bad) is None, bad
    assert (
        rule_target("net", "q7.lab:*\n") is None and rule_target("net", "q7.lab:80\n") is None
    )  # 行尾多一个换行也不是
    assert covers(rule_target("net", WHOLE), rule_target("net", ONE)) and covers(
        rule_target("net", SPAN), rule_target("net", ONE)
    )
    assert not covers(rule_target("net", SPAN), rule_target("net", "q7.lab:9001"))
    assert not covers(rule_target("net", "q8.lab:*"), rule_target("net", ONE))


# ---------------------------------------------------------------- 开题：人写的


def test_a_human_opens_a_continuous_task_with_a_port_span_and_a_whole_host():
    k = opened(CONT, SPAN, "db.lab:*", ONE)
    assert patterns(k) == [SPAN, "db.lab:*", ONE]  # 照人写的原样进范围
    assert k.events[-1]["body"]["scope"][1] == net(SPAN, risk="r1")  # 在事件体里：重放不读设置
    assert "granted" not in k.state["problems"]["p1"]["scope"][1]  # 开题时写下的：批准人就是开题的人


def test_the_switch_must_be_on_and_the_task_must_run_to_completion():
    k = Kernel(OFF)
    assert why(k, HUMAN, "open_problem", open_body(k, SPAN)) == ("not_enabled", SPANS_OFF)
    assert k.submit(HUMAN, "p1", "open_problem", open_body(k, ONE)) == "ok"  # 写明端口的不受开关管
    k = Kernel(SHIFT)  # 开放道，但是班次模型：沙箱是逐个端口开的，执行不了
    assert why(k, HUMAN, "open_problem", open_body(k, WHOLE)) == ("schema_error", SPANS_MODEL)
    k = Kernel(CONT)  # 严格道不抄入 exec_model
    assert why(k, HUMAN, "open_problem", open_body(k, SPAN, accept="judge")) == ("schema_error", SPANS_MODEL)
    assert k.submit(HUMAN, "p1", "open_problem", open_body(k, ONE, accept="judge")) == "ok"


@pytest.mark.parametrize(
    "bad",
    ["q7.lab:9000-8000", "q7.lab:80-80", "q7.lab:0-10", "q7.lab:1-70000", "q7.lab:1-2-3", "q7.lab:-", "*:*", "*.lab:*"],
)
def test_a_badly_written_span_is_refused_at_open(bad):
    k = Kernel(CONT)
    code, reason_ = why(k, HUMAN, "open_problem", open_body(k, bad))
    assert code == "schema_error" and bad in reason_  # 没有“所有主机”这一档；低小于高，都在 1 到 65535


@pytest.mark.parametrize(
    "bad",
    ["not an address", "*.example.com:80", "h.example:99999", "h.example:443\n", "h.example", "h.example:0", ":443"],
)
def test_an_address_that_is_none_of_the_three_shapes_is_refused_at_open(bad):
    """原来这些开题时照收，第一次起环境时才报“net 规则的 pattern 必须是 host:port”，人看到的是一道起不来的题。
    哪种题、开关开没开都一样拒，理由里写明三种写法与原文。"""
    for cfg in (CONT, SHIFT, OFF):
        for accept in ("open", "judge"):
            k = Kernel(cfg)
            code, reason_ = why(k, HUMAN, "open_problem", open_body(k, bad, accept=accept))
            assert code == "schema_error" and "主机:端口、主机:低-高 或 主机:*" in reason_ and repr(bad) in reason_
    k = Kernel(SHIFT)
    assert k.submit(HUMAN, "p1", "open_problem", open_body(k, "h.example:443", "10.1.2.3:5432", "my-host:1")) == "ok"


@pytest.mark.parametrize(
    "bad",
    ["not an address", "*.example.com:80", "h.example:99999", "h.example:443\n", "h.example", "h.example:0", ":443"],
)
def test_an_address_that_is_none_of_the_three_shapes_is_refused_in_needs_scope(bad):
    """Intent 的 needs_scope 同一道（cz 2026-12-02）：原来照收，图服务替它申请时形状不对被拒，这条 Intent 一直等着。
    哪种题都拒，理由里写明三种写法与原文；写对的照收。"""
    budget = {"usd_milli": 100, "wall_s": 60}
    for cfg in (CONT, SHIFT, OFF):
        k = Kernel(cfg)
        workspace_open(k)
        for who in (reason(), HUMAN):
            body = {"title": "读接口", "risk": "r0", "budget": budget, "needs_scope": [net(bad, risk="r0")]}
            code, reason_ = why(k, who, "add_intent", body)
            assert code == "schema_error" and "主机:端口、主机:低-高 或 主机:*" in reason_ and repr(bad) in reason_
    ok = {"title": "读接口", "risk": "r0", "budget": budget, "needs_scope": [net("h.example:443", risk="r0")]}
    assert k.submit(reason(), "p1", "add_intent", ok).startswith("i_")


def test_a_session_request_must_match_the_whole_string():
    k = opened(CONT)
    lid = lease_solve(k)
    for bad in (ONE + "\n", ONE + " ", "not an address", "q7.lab:99999"):  # 行尾的换行原来能过（re.match 的 $）
        code, _ = why(k, solver(lid), "request_scope", {"rules": [net(bad)], "why": "题面里的服务"})
        assert code == "schema_error", bad
    assert ask(k, ONE, solver(lid)).startswith("r_")


# ---------------------------------------------------------------- 会话不能写


@pytest.mark.parametrize("pattern", [SPAN, WHOLE, "q7.lab:1-65535"])
def test_a_session_cannot_ask_for_a_span_or_a_whole_host(pattern):
    k = opened(CONT)
    lid = lease_solve(k)
    body = {"rules": [net(pattern)], "why": "端口会变"}
    assert why(k, solver(lid), "request_scope", body) == ("schema_error", SPANS_HUMAN)
    assert why(k, explore(), "request_scope", body) == ("schema_error", SPANS_HUMAN)
    both = {"rules": [net(ONE), net(pattern)], "why": "端口会变"}  # 夹在别的规则中间也一样
    assert why(k, solver(lid), "request_scope", both) == ("schema_error", SPANS_HUMAN)
    assert "scope_requests" not in k.state and ask(k, ONE, solver(lid)).startswith("r_")  # 写明端口的照常受理


def test_an_intent_cannot_carry_a_span_in_needs_scope():
    k = Kernel(dataclasses.replace(SHIFT, exec_model="continuous"))
    workspace_open(k)
    budget = {"usd_milli": 100, "wall_s": 60}
    for who in (reason(), HUMAN):  # 随 needs_scope 的申请是图服务照抄、随审批批下的，不是人逐条写的
        body = {"title": "读接口", "risk": "r0", "budget": budget, "needs_scope": [net(WHOLE, risk="r0")]}
        assert why(k, who, "add_intent", body) == ("schema_error", SPANS_HUMAN)
    ok = {"title": "读接口", "risk": "r0", "budget": budget, "needs_scope": [net(ONE, risk="r0")]}
    assert k.submit(reason(), "p1", "add_intent", ok).startswith("i_")


def test_the_graph_cannot_file_or_widen_one_either():
    k = opened(CONT)
    body = {"rules": [net(WHOLE)], "intent": "i_1"}
    assert why(k, GRAPH_ACTOR, "request_scope", body) == ("schema_error", SPANS_HUMAN)
    rid = ask(k, ONE)
    code, _ = why(k, GRAPH_ACTOR, "grant_scope", {"request": rid, "via": "auto", "patterns": [WHOLE]})
    assert code == "schema_error"  # 图服务的批准只带 request、via


# ---------------------------------------------------------------- 人自己提的申请


def test_a_human_may_ask_for_a_span_and_it_always_goes_to_a_card():
    allow = ReadonlyAllow(rows=(("net", "q*.lab:*"),), version=7, digest="a" * 64)  # 字面上盖得住这条规则的名单
    k = opened(dataclasses.replace(CONT, readonly_allow=allow))
    rid = ask(k, SPAN, HUMAN)
    req = k.state["scope_requests"][rid]
    assert req["auto"] is False and "readonly" not in req  # 名单是逐个地址登记的：盖一段端口的不自动批
    assert req["blockers"][-1] == f"{SPAN} 盖一段端口，不自动批准" and req["rules"][0]["risk"] == "r2"
    one = ask(k, "q8.lab:443")
    assert "readonly" in k.state["scope_requests"][one]  # 写明端口的照旧命中名单
    assert grant(k, rid) == "ok" and patterns(k) == [SPAN]
    assert k.state["problems"]["p1"]["scope"][-1]["granted"]["by"] == "cz"


def test_a_human_request_needs_the_switch_and_a_continuous_task_too():
    body = {"rules": [net(SPAN)], "why": "端口会变"}
    assert why(opened(OFF), HUMAN, "request_scope", body) == ("not_enabled", SPANS_OFF)
    k = Kernel(SHIFT)
    assert k.submit(HUMAN, "p1", "open_problem", open_body(k)) == "ok"
    assert why(k, HUMAN, "request_scope", body) == ("schema_error", SPANS_MODEL)
    code, reason_ = why(opened(CONT), HUMAN, "request_scope", {"rules": [net("*:*")], "why": "x"})
    assert code == "schema_error" and "主机不带通配" in reason_


# ---------------------------------------------------------------- 扩权卡上人改宽


def test_on_the_card_the_human_widens_the_port_that_was_asked_for():
    k = opened(CONT)
    rid = ask(k, ONE)
    assert views.card(k.state, "p1", "scope", rid, CONT)["display"]["widen"] is True
    assert grant(k, rid, patterns=[SPAN]) == "ok"
    rule = k.state["problems"]["p1"]["scope"][-1]
    assert (rule["pattern"], rule["risk"], rule["granted"]["request"]) == (SPAN, "r2", rid)
    body = k.events[-1]["body"]
    assert body["patterns"] == [SPAN] and body["rules"][0]["pattern"] == SPAN  # 批成了什么在事件体里
    req = k.state["scope_requests"][rid]
    assert req["rules"][0]["pattern"] == ONE and req["patterns"] == [SPAN]  # 申请的原样与批成的各留一份
    d = views.card(k.state, "p1", "scope", rid, CONT)["display"]
    assert d["decision"]["patterns"] == [SPAN] and "widen" not in d
    assert wire_schema.validate("ScopeDisplay", d) == []


def test_only_some_rules_of_a_request_may_be_widened():
    k = opened(CONT)
    lid = lease_solve(k)
    rules = {"rules": [net(ONE), net("db.lab:5432")], "why": "两个服务"}
    rid = k.submit(solver(lid), "p1", "request_scope", rules)
    assert grant(k, rid, patterns=[WHOLE, "db.lab:5432"]) == "ok"
    assert patterns(k) == [WHOLE, "db.lab:5432"] and k.events[-1]["body"]["patterns"] == [WHOLE, "db.lab:5432"]


def test_patterns_left_as_asked_change_nothing_and_need_no_switch():
    k = opened(OFF)
    rid = ask(k, ONE)
    assert "widen" not in views.card(k.state, "p1", "scope", rid, OFF)["display"]
    assert grant(k, rid, patterns=[ONE]) == "ok"
    assert "patterns" not in k.events[-1]["body"] and "patterns" not in k.state["scope_requests"][rid]
    assert "patterns" not in views.card(k.state, "p1", "scope", rid, OFF)["display"]["decision"]


@pytest.mark.parametrize(
    ("given", "says"),
    [
        (["q8.lab:*"], "同一台主机"),  # 换了主机
        (["q7.lab:9000-9100"], "盖住申请的端口"),  # 没盖住申请的那个口
        (["q7.lab:8444"], "改写只能改成"),  # 换成另一个端口：那是另一条申请
        (["q7.lab:9000-8000"], "改写只能改成"),
        (["*:*"], "改写只能改成"),
        ([WHOLE, WHOLE], "一一对应"),
        ([], "一一对应"),
    ],
)
def test_widening_stays_on_the_same_host_and_covers_what_was_asked(given, says):
    k = opened(CONT)
    rid = ask(k, ONE)
    body = {"request": rid, "decision": "approve", "seen": seen_card(k.state, "p1", "scope", rid), "patterns": given}
    code, reason_ = why(k, HUMAN, "grant_scope", body)
    assert code == "schema_error" and says in reason_, reason_


def test_widening_needs_an_approval_the_switch_and_a_continuous_task():
    k = opened(CONT)
    rid = ask(k, ONE)
    seen = seen_card(k.state, "p1", "scope", rid)
    deny = {"request": rid, "decision": "deny", "reason": "不放", "seen": seen, "patterns": [WHOLE]}
    assert why(k, HUMAN, "grant_scope", deny)[0] == "schema_error"  # 只在批准时给
    k = opened(OFF)
    rid = ask(k, ONE)
    body = {"request": rid, "decision": "approve", "seen": seen_card(k.state, "p1", "scope", rid), "patterns": [WHOLE]}
    assert why(k, HUMAN, "grant_scope", body) == ("not_enabled", SPANS_OFF)
    k = Kernel(SHIFT)
    assert k.submit(HUMAN, "p1", "open_problem", open_body(k)) == "ok"
    rid = ask(k, ONE)
    assert "widen" not in views.card(k.state, "p1", "scope", rid, SHIFT)["display"]
    body = {"request": rid, "decision": "approve", "seen": seen_card(k.state, "p1", "scope", rid), "patterns": [WHOLE]}
    assert why(k, HUMAN, "grant_scope", body) == ("schema_error", SPANS_MODEL)


def test_the_risk_is_looked_up_again_for_what_it_was_widened_to_and_only_goes_up():
    port = {"resource": "net", "pattern": ONE, "actions": ["connect"], "risk": "r0"}
    k = opened(dataclasses.replace(CONT, risk_table=(port,)))  # 表里只给这一个口标了 r0
    rid = ask(k, ONE)
    assert k.state["scope_requests"][rid]["rules"][0]["risk"] == "r0"
    seen = seen_card(k.state, "p1", "scope", rid)
    low = {"request": rid, "decision": "approve", "seen": seen, "patterns": [WHOLE], "risk": ["r0"]}
    code, reason_ = why(k, HUMAN, "grant_scope", low)
    assert code == "schema_error" and "只可上调" in reason_  # 整台主机不在表里：按缺省 r2，人不能往下标
    assert grant(k, rid, patterns=[WHOLE]) == "ok"
    assert k.state["problems"]["p1"]["scope"][-1]["risk"] == "r2"
    host = {**port, "pattern": WHOLE, "risk": "r1"}  # 人在表里给整台主机写了一行：照表
    k = opened(dataclasses.replace(CONT, risk_table=(host,)))
    rid = ask(k, ONE)
    assert grant(k, rid, patterns=[WHOLE]) == "ok" and k.state["problems"]["p1"]["scope"][-1]["risk"] == "r1"


# ---------------------------------------------------------------- 批了之后


def test_a_port_already_under_a_span_is_not_asked_for_again():
    k = opened(CONT, SPAN)
    lid = lease_solve(k)
    code, reason_ = why(k, solver(lid), "request_scope", {"rules": [net("Q7.lab:8500")], "why": "x"})
    assert code == "schema_error" and f"（{SPAN} 盖着）" in reason_  # 已经开着：不再出卡
    assert ask(k, "q7.lab:9001", solver(lid)).startswith("r_")  # 段外的照常申请
    assert ask(k, "q8.lab:8500", solver(lid)).startswith("r_")  # 别的主机照常申请
    assert k.submit(HUMAN, "p1", "revoke_scope", {"rule": 1, "reason": "不用了"}) == "ok"
    assert ask(k, "q7.lab:8500", solver(lid)).startswith("r_")  # 撤了之后不再盖着


def test_replay_rebuilds_the_same_state_from_the_event_bodies_alone():
    k = opened(CONT, SPAN)
    rid = ask(k, "db.lab:5432")
    assert grant(k, rid, patterns=["db.lab:*"]) == "ok"
    again = empty_state()
    for ev in k.events:  # 重放不经 validate，也不读设置：批成了什么都在事件体里
        again = apply(again, ev)
    assert state_hash(again) == state_hash(k.state) and patterns(k) == [SPAN, "db.lab:*"]


def test_with_the_switch_off_events_and_state_are_what_they_were():
    def run(cfg) -> Kernel:
        k = opened(cfg, ONE)
        rid = ask(k, "db.lab:5432")
        assert grant(k, rid) == "ok"
        return k

    off, on = run(OFF), run(CONT)  # 不写端口段时，开关开不开都一样
    assert [e["body"] for e in off.events] == [e["body"] for e in on.events]
    assert state_hash(off.state) == state_hash(on.state)
    assert all("patterns" not in e["body"] for e in off.events)
