"""request_access 工具（设计 docs/design/runtime-grants/ §6；§12 第二步）。真图服务，执行层用进程内替身。

申请不是授权：练习道白名单内当场自动批并立即对齐沙箱；其余挂进人的待办，批下来后 exec 的返回里带 access；
人拒过的地址再申请即 denied；风险高于会话上限的规则批了也不进本任务的沙箱，
回话只给一个结论 unavailable 与要人做的下一步；开关关着时会话里没有这个工具。
"""

import dataclasses
import hashlib

import pytest
from adapter_rig import CFG, FakeExec

from paoding_adapter.tools import Session, ToolHost, tool_schemas
from paoding_graph.contract import BlobStore, GraphService, TokenRegistry, load_policy, seen_card

POLICY = {
    "version": 3,
    "allow": {"resources": ["net", "workspace"], "net_patterns": ["q*.lab:*"], "max_risk": "r0"},
    "judge": {"ids": ["exact_match"], "require_sealed": True},
    "budget": {"usd_milli_max": 500, "wall_s_max": 1800},
    "goal": {"max_attempts_max": 5},
}
TABLE = (
    {"resource": "net", "pattern": "q*.lab:*", "actions": ["connect"], "risk": "r0"},
    {"resource": "net", "pattern": "hot.lab:*", "actions": ["connect"], "risk": "r1"},
)
ON = dataclasses.replace(
    CFG, external_resources=frozenset({"net"}), grants_runtime=True, risk_table=TABLE, practice=load_policy(POLICY)
)


def make(tmp_path, cfg=ON, lane="practice"):
    reg = TokenRegistry()
    reg.issue({"kind": "human", "id": "cz"}, "tok-human")
    reg.issue({"kind": "sinan", "id": "sn1"}, "tok-sinan")
    reg.issue({"kind": "executor", "id": "ex1"}, "tok-exec")
    t = [1000]

    def tick():
        t[0] += 1
        return t[0]

    g = GraphService(tmp_path / "g.sqlite", cfg, reg, tick)
    art = {"size": 1, "media_type": "text/plain", "class": "input"}
    origin = {"statement_ref": "$0", "materials": []}
    if lane:
        origin["draft"] = {"record": "$1", "lane": lane}
    body = {
        "title": "t",
        "origin": origin,
        "goal": {
            "statement": "g",
            "check": {"judge_id": "exact_match", "sealed": [{"vault": "v", "digest": "d" * 64}]},
            "max_attempts": 5,
            "accept": "judge",
        },
        "scope": [{"resource": "workspace", "pattern": "", "actions": ["read", "write"], "risk": "r0"}],
        "budget": {"usd_milli": 500, "wall_s": 1800, "verify_share": 0.2, "bootstrap_share": 0.3},
        "env": {"base": "basic", "baseline_ref": "basic@1"},
        "judges": ["exact_match"],
    }
    ops = [
        {"op": "register_artifact", "body": {**art, "hash": hashlib.sha256(b"s").hexdigest()}},
        {"op": "register_artifact", "body": {**art, "hash": hashlib.sha256(b"r").hexdigest()}},
        {"op": "open_problem", "body": body},
    ]
    assert g.submit("tok-human", "p1", "open", ops)["ok"]
    lease = {"kind": "bootstrap", "holder": "sn1", "reserve": {"usd_milli": 100, "wall_s": 600}, "ttl_s": 600}
    out = g.submit("tok-sinan", "p1", "lease", [{"op": "lease", "body": lease}])
    assert out["ok"], out
    lid = out["results"][0]["id"]
    tok = g.tokens.issue({"kind": "adapter", "id": "ad1", "session": lid, "role": "bootstrap"})
    blobs = BlobStore(tmp_path / "blobs")
    aligned = []
    tools = ("exec", "submit", "show", "request_access")
    s = Session("p1", lid, "bootstrap", tok, tmp_path, tools, "sbx-1")

    def align():
        aligned.append(1)
        return {"added": [], "removed": []}

    host = ToolHost(s, g, g, blobs, FakeExec(g, blobs), access=align)
    return g, host, aligned


def human(g, kind, body, key):
    out = g.submit("tok-human", "p1", key, [{"op": kind, "body": body}])
    assert out["ok"], out


def test_practice_whitelist_is_granted_and_aligned_at_once(tmp_path):
    g, host, aligned = make(tmp_path)
    r = host.call("request_access", {"target": "q7.lab:8443", "why": "题目给的接口"})
    assert r["status"] == "granted" and r["risk"] == "r0" and "detail" not in r
    assert aligned == [1]  # 返回时闸门已对齐
    assert g.state["problems"]["p1"]["scope"][-1]["granted"]["by"] == "graph"
    again = host.call("request_access", {"target": "q7.lab:8443", "why": "再要一次"})
    assert again["status"] == "granted" and "request" not in again  # 已在范围内：不再提申请
    assert len(g.state["scope_requests"]) == 1


def test_outside_whitelist_waits_for_human_then_exec_reports(tmp_path):
    g, host, aligned = make(tmp_path)
    r = host.call("request_access", {"target": "api.example.com:443", "why": "文档里的服务"})
    assert r["status"] == "pending" and aligned == []
    assert "access" not in host.call("exec", {"cmd": "true"})
    rid = r["request"]
    seen = seen_card(g.state, "p1", "scope", rid)
    human(g, "grant_scope", {"request": rid, "decision": "approve", "seen": seen}, "g1")
    out = host.call("exec", {"cmd": "true"})
    [news] = out["access"]
    # 风险表没有它：按 r2；环境探查会话只开 r0。人批了，这一段会话照实只说开不了，不说“已批准”
    assert {k: news[k] for k in ("request", "status", "target", "risk", "ceiling")} == {
        "request": rid,
        "status": "unavailable",
        "target": "api.example.com:443",
        "risk": "r2",
        "ceiling": "r0",
    }
    assert "已批准" not in news["detail"] and "环境探查会话风险上限是 r0" in news["detail"]
    assert aligned == [1]  # 批了照旧对齐一次闸门（开得了的那些照旧热加）
    assert "access" not in host.call("exec", {"cmd": "true"})  # 只报一次


def test_denied_is_reported_and_cannot_be_asked_again(tmp_path):
    g, host, _ = make(tmp_path)
    rid = host.call("request_access", {"target": "api.example.com:443", "why": "x"})["request"]
    seen = seen_card(g.state, "p1", "scope", rid)
    human(g, "grant_scope", {"request": rid, "decision": "deny", "reason": "不需要", "seen": seen}, "d1")
    news = host.call("exec", {"cmd": "true"})["access"]
    assert news == [{"request": rid, "status": "denied", "target": "api.example.com:443", "reason": "不需要"}]
    r = host.call("request_access", {"target": "api.example.com:443", "why": "再试"})
    assert r["status"] == "denied"


def test_above_the_session_ceiling_the_reply_says_only_that_it_cannot_open(tmp_path):
    """批了与开不开是两件事（cz 2026-12-06）：在授权范围里、风险高于这一段会话的上限时，回话只有一个结论——
    unavailable，写明上限是多少、这一段会话里为什么连不上、接下来怎么办，不再说“已批准”。"""
    g, host, _ = make(tmp_path)
    rid = host.call("request_access", {"target": "hot.lab:9000", "why": "x"})["request"]  # 风险表：r1，不自动批
    seen = seen_card(g.state, "p1", "scope", rid)
    human(g, "grant_scope", {"request": rid, "decision": "approve", "seen": seen}, "g1")
    r = host.call("request_access", {"target": "hot.lab:9000", "why": "x"})
    assert (r["status"], r["risk"], r["ceiling"]) == ("unavailable", "r1", "r0")
    assert "已批准" not in r["detail"] and "这一段会话里连不上" in r["detail"]


def open_lane_host(tmp_path, risk, cfg=ON, at_open=True):
    """开放道的一道题，开题批次手写、范围里带一条中继的规则（风险照写），一段求解会话。组装根开着 approved_open。
    at_open=False：中继那条不写在开题批次里，由人在运行时申请、批准时把风险上调到 risk。"""
    reg = TokenRegistry()
    reg.issue({"kind": "human", "id": "cz"}, "tok-human")
    reg.issue({"kind": "sinan", "id": "sn1"}, "tok-sinan")
    g = GraphService(tmp_path / "g.sqlite", cfg, reg, iter(range(1000, 10**6)).__next__)
    art = {"size": 1, "media_type": "text/plain", "class": "input", "hash": hashlib.sha256(b"s").hexdigest()}
    relay = {"resource": "net", "pattern": "relay.lab:8810", "actions": ["connect"]}
    body = {
        "title": "t",
        "origin": {"statement_ref": "$0", "materials": []},
        "goal": {"statement": "curl 评测台首页", "accept": "open"},
        "scope": [
            *([{**relay, "risk": risk}] if at_open else []),
            {"resource": "workspace", "pattern": "", "actions": ["read", "write"], "risk": "r0"},
        ],
        "budget": {"usd_milli": 500, "wall_s": 1800, "verify_share": 0.2, "bootstrap_share": 0.3},
        "env": {"base": "basic", "baseline_ref": "basic@1"},
        "judges": [],
    }
    ops = [{"op": "register_artifact", "body": art}, {"op": "open_problem", "body": body}]
    assert g.submit("tok-human", "p1", "open", ops)["ok"]
    if not at_open:
        out = g.submit(
            "tok-human", "p1", "ask", [{"op": "request_scope", "body": {"rules": [relay], "why": "连评测台"}}]
        )
        assert out["ok"], out
        rid = out["results"][0]["id"]
        body = {"request": rid, "decision": "approve", "risk": [risk], "seen": seen_card(g.state, "p1", "scope", rid)}
        human(g, "grant_scope", body, "g1")
    lease = {"kind": "solve", "holder": "sn1", "reserve": {"usd_milli": 100, "wall_s": 600}, "ttl_s": 600}
    out = g.submit("tok-sinan", "p1", "lease", [{"op": "lease", "body": lease}])
    assert out["ok"], out
    lid = out["results"][0]["id"]
    tok = g.tokens.issue({"kind": "adapter", "id": "ad1", "session": lid, "role": "solve"})
    blobs = BlobStore(tmp_path / "blobs")
    s = Session("p1", lid, "solve", tok, tmp_path, ("exec", "request_access"), "sbx-1")
    return g, ToolHost(
        s, g, g, blobs, FakeExec(g, blobs), access=lambda: {"added": [], "removed": []}, approved_open=True
    )


def test_a_hand_written_r2_rule_on_a_shift_model_task_is_reported_as_unavailable_with_the_fix(tmp_path_factory):
    """12-06 真实发生的：班次模型的开放道题，开题批次手写、范围里中继那行写成 r2。求解会话上限 r1，编不进。
    原来回“已批准，但它的风险高于本任务的风险上限”；现在只说开不了，写明上限 r1、要人把这道题重开、这一条写成 r1。
    体质修炼 007 起开题时就拒这样的批次；范围里还会有这样一条的，是改之前开出的题，与人批准时在卡上上调到 r2 的，
    这里用后一种摆出来。"""
    g, host = open_lane_host(tmp_path_factory.mktemp("r2"), "r2", at_open=False)
    assert g.state["problems"]["p1"]["scope"][-1]["risk"] == "r2"
    r = host.call("request_access", {"target": "relay.lab:8810", "why": "连评测台"})
    assert (r["status"], r["risk"], r["ceiling"]) == ("unavailable", "r2", "r1")
    assert "request" not in r and len(g.state["scope_requests"]) == 1  # 已在范围里：不再提申请
    assert "这道题的求解会话风险上限是 r1" in r["detail"] and "本任务里连不上" in r["detail"]
    assert "把这道题重开、把这一条的风险写成 r1" in r["detail"] and "已批准" not in r["detail"]

    _, host = open_lane_host(tmp_path_factory.mktemp("r1"), "r1")  # 照 r1 写：开
    r = host.call("request_access", {"target": "relay.lab:8810", "why": "连评测台"})
    assert r["status"] == "granted" and "detail" not in r

    # 做完模型的题：人批过的规则一律编入（006-9），r2 也开
    _, host = open_lane_host(tmp_path_factory.mktemp("cont"), "r2", dataclasses.replace(ON, exec_model="continuous"))
    r = host.call("request_access", {"target": "relay.lab:8810", "why": "连评测台"})
    assert r["status"] == "granted" and "detail" not in r


def test_a_granted_target_that_is_not_running_now_is_reported_as_unavailable(tmp_path):
    """体质修炼 009：执行层对齐时报这个目标这一刻不是在跑的本机容器（absent）。回话不说已批准，说它现在不在、
    起来之后再申请一次就接上、地址换了用新地址；别的目标不在不影响这一个。"""
    g, host = open_lane_host(tmp_path, "r1")
    host.access = lambda: {"added": [], "removed": [], "absent": ["relay.lab"]}
    r = host.call("request_access", {"target": "relay.lab:8810", "why": "连评测台"})
    assert (r["status"], r["risk"]) == ("unavailable", "r1") and "已批准" not in r["detail"]
    assert "不是这台机器上在跑的服务" in r["detail"] and "用新地址申请" in r["detail"]
    host.access = lambda: {"added": [], "removed": [], "absent": ["old.lab"]}
    r = host.call("request_access", {"target": "relay.lab:8810", "why": "连评测台"})
    assert r["status"] == "granted" and "detail" not in r


def test_what_a_session_without_an_intent_may_reach():
    """不服务于 Intent 的会话的（风险上限，标 r2 的编不编）。做完模型的题上批了就开（体质修炼 006-9）：
    求解与复核会话编入授权范围里没撤销的全部规则；班次模型的题、bootstrap 会话照旧。"""
    from paoding_adapter.tools import solve_reach

    cont, shift = {"exec_model": "continuous"}, {}
    assert solve_reach({"kind": "solve"}, cont) == solve_reach({"kind": "verify"}, cont) == ("r2", True)
    assert solve_reach({"kind": "solve"}, shift) == solve_reach({"kind": "verify"}, shift) == ("r1", False)
    assert solve_reach({"kind": "solve"}) == ("r1", False)
    for p in (cont, shift, None):
        assert solve_reach({"kind": "bootstrap"}, p) == solve_reach(None, p) == ("r0", False)


def test_approved_open_is_off_unless_the_assembly_root_turns_it_on(tmp_path):
    """AdapterConfig.approved_open 缺省关：按租约的沙箱只连得上本机的题目容器，标 r2 的规则照旧不编。"""
    from paoding_adapter.session import AdapterConfig

    assert AdapterConfig(root=tmp_path).approved_open is False
    _, host, _ = make(tmp_path)
    assert host.approved_open is False


@pytest.mark.parametrize(
    "args",
    [{"target": "q7.lab:8443"}, {"target": "q7.lab:8443", "why": " "}, {"target": "q7.lab", "why": "x"}],
)
def test_bad_requests_are_rejected(tmp_path, args):
    _, host, aligned = make(tmp_path)
    r = host.call("request_access", args)
    assert r.get("ok") is False and r["code"] == "schema_error" and aligned == []


def test_risk_is_not_self_reported(tmp_path):
    _, host, _ = make(tmp_path)
    r = host.call("request_access", {"target": "api.example.com:443", "why": "x", "risk": "r0"})
    assert r.get("ok") is False and r["code"] == "schema_error"


def test_runtime_off_means_not_enabled(tmp_path):
    g, host, _ = make(tmp_path, cfg=dataclasses.replace(ON, grants_runtime=False))
    r = host.call("request_access", {"target": "q7.lab:8443", "why": "x"})
    assert r.get("ok") is False and r["code"] == "not_enabled"


def test_tool_listed_only_when_given():
    assert "request_access" not in [t["name"] for t in tool_schemas(("exec", "submit", "show"))]
    [t] = [t for t in tool_schemas(("exec", "request_access")) if t["name"] == "request_access"]
    assert t["inputSchema"]["required"] == ["target", "why"]


class HotExec(FakeExec):
    def __init__(self, graph, blobs):
        super().__init__(graph, blobs)
        self.specs = []

    def reconcile(self, sid, spec):
        self.specs.append((sid, spec))
        return {"added": [], "removed": []}


@pytest.mark.parametrize("hot", [True, False])
def test_runner_realigns_the_live_sandbox(tmp_path, hot):
    """会话运行器的 reconcile：按当前 Problem.scope 重编授权交给执行器；grants_hot 关掉时退回租约边界。"""
    from paoding_adapter.session import AdapterConfig, SessionRunner

    g, host, _ = make(tmp_path)
    host.call("request_access", {"target": "q7.lab:8443", "why": "x"})
    ex = HotExec(g, BlobStore(tmp_path / "b2"))
    cfg = AdapterConfig(root=tmp_path / "sessions", judges_cfg=CFG.judges, grants_hot=hot)
    runner = SessionRunner(cfg, g, g, ex.blobs, g.tokens, None, None, ex)
    lid = host.s.lease_id
    runner.live[lid] = {"sandbox_id": "sbx-1", "ws": tmp_path}
    out = runner.reconcile(lid)
    if not hot:
        assert out is None and ex.specs == []
        return
    [(sid, spec)] = ex.specs
    assert sid == "sbx-1" and out == {"added": [], "removed": []}
    assert spec.egress_allow == ("q7.lab:8443",)


def test_prompt_mentions_the_tool_only_when_given():
    from paoding_adapter.package import role_prompt

    plain, on = role_prompt("bootstrap"), role_prompt("bootstrap", access=True)
    assert "request_access" not in plain
    assert "request_access" in on and "没有任何出站权限" in on
    assert on.index("request_access") > on.index("- show：") and on.index("request_access") < on.index("核心概念")
