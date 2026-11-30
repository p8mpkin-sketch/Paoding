"""资源种类 host：跑全栈的那台电脑的回环端口（docs/design/host-loopback/ §2、§5；体质修炼 005 的 T2-1…T2-4）。

- 登记成单独一种，不混进 net：net 的通配风险行、练习道信封、只读白名单都带不上它；一律人批。
- net 的主机部分是回环字面量时拒，提示改用 host。
- 缺省关：没在这台部署上打开时，谁申请都是 not_enabled。
- 风险表未命中的规则（host 与 net 都一样），批准的人在卡上标 r1 或 r2，不标即 r2；表命中的照旧只可上调。
"""

from __future__ import annotations

import copy
import dataclasses

import pytest
from conftest import HUMAN, Kernel, explore, validate
from test_open_lane import lease_solve, open_lane, solver
from test_scope_grants import NET, ON, POLICY, TABLE, ask, grant, settle, workspace_open

from paoding_graph import resources, views
from paoding_graph import work as wk
from paoding_graph.contract import load_policy
from paoding_graph.reducer import ReadonlyAllow, apply, empty_state, grants
from paoding_graph.service import GRAPH_ACTOR

HOST = {"resource": "host", "pattern": "127.0.0.1:8810", "actions": ["connect"]}
HON = dataclasses.replace(ON, external_resources=frozenset({"net", "host"}), grants_resources=frozenset({"host"}))


@pytest.fixture
def k():
    return Kernel(HON)


def message(k: Kernel, rule: dict) -> str:
    r = validate(k.state, explore(), "p1", "request_scope", {"rules": [rule], "why": "读接口"}, k.cfg, k.ts + 1)
    return f"{r.code}: {r.detail}"


# ---------- 登记 ----------


def test_the_registry_rows():
    assert resources.RESOURCE_EXTERNAL["host"] is True
    assert "host" in resources.RESOURCE_REQUESTABLE and "host" not in resources.READONLY_ACTIONS
    assert "host" in resources.RESOURCE_HUMAN_ONLY and "host" in resources.RESOURCE_OPT_IN
    assert resources.RESOURCE_OPT_IN <= set(resources.RESOURCE_REQUESTABLE)
    assert set(resources.RESOURCE_MISFILED) <= set(resources.RESOURCE_REQUESTABLE)


def test_off_by_default_for_everyone():
    """开关关着：会话、人、图服务替 Intent 追加的，都是 not_enabled；net 的申请照常。"""
    k = Kernel(ON)
    workspace_open(k)
    assert ask(k, HOST) == "not_enabled"
    assert ask(k, HOST, actor=HUMAN) == "not_enabled"
    body = {"rules": [HOST, NET], "why": "两样一起"}
    assert k.submit(explore(), "p1", "request_scope", body) == "not_enabled"  # 混着申请也整条不收
    assert "scope_requests" not in k.state
    assert ask(k).startswith("r_")


@pytest.mark.parametrize(
    "pattern",
    [
        "localhost:8810",  # 别的写法由申请工具归一，内核只认规范写法
        "127.0.0.2:8810",
        "127.0.0.1",
        "127.0.0.1:0",
        "127.0.0.1:08810",
        "127.0.0.1:65536",
        "127.0.0.1:*",
        "127.0.0.1:8810-8820",
        "0.0.0.0:8810",
        "192.168.1.5:8810",
        "host.docker.internal:8810",
    ],
)
def test_only_the_canonical_pattern(k, pattern):
    workspace_open(k)
    assert ask(k, {**HOST, "pattern": pattern}) == "schema_error"


def test_only_connect(k):
    workspace_open(k)
    assert ask(k, {**HOST, "actions": ["read"]}) == "schema_error"
    assert ask(k, {**HOST, "actions": ["connect", "write"]}) == "schema_error"


@pytest.mark.parametrize(
    "pattern",
    ["127.0.0.1:8810", "localhost:8810", "LocalHost:8810", "127.8.9.1:80", "host.docker.internal:8810", "0.0.0.0:80"],
)
def test_net_refuses_loopback_literals_and_says_where_to_go(k, pattern):
    """同一个服务不许有两种登记法：net 写回环字面量，拒，并提示改用 host。开关开没开都拒。"""
    workspace_open(k)
    said = message(k, {**NET, "pattern": pattern})
    assert said.startswith("schema_error") and "host" in said and "127.0.0.1:<端口>" in said
    off = Kernel(ON)
    workspace_open(off)
    assert ask(off, {**NET, "pattern": pattern}) == "schema_error"


def test_names_that_merely_contain_loopback_words_are_still_net(k):
    workspace_open(k)
    for pattern in ("localhost.example.com:443", "my-localhost:80", "127.example:80", "1270.0.0.1:80"):
        assert ask(k, {**NET, "pattern": pattern}).startswith("r_"), pattern


# ---------- 批准：一律人批 ----------


def test_request_grant_revoke_and_replay(k):
    workspace_open(k)
    assert k.state["problems"]["p1"]["profile"]["info"] == "complete"
    rid = ask(k, HOST)
    req = k.state["scope_requests"][rid]
    assert req["rules"] == [{**HOST, "risk": "r2"}] and req["risk_from"] == [None] and not req["auto"]
    assert wk.work(k.state, "p1")[-1] == {"kind": "human", "target": rid, "why": "scope_request"}
    assert grant(k, rid, risk=["r1"]) == "ok"
    p = k.state["problems"]["p1"]
    assert {key: p["scope"][1][key] for key in ("resource", "pattern", "actions", "risk")} == {**HOST, "risk": "r1"}
    assert p["scope"][1]["granted"]["by"] == "cz"
    assert p["profile"] == {"info": "partial", "judge": "hard", "reversibility": "r1"}  # 外部资源：信息轴 partial
    assert ask(k, HOST) == "schema_error"  # 已在授权范围内
    assert k.submit(HUMAN, "p1", "revoke_scope", {"rule": 1, "reason": "用完了"}) == "ok"
    p = k.state["problems"]["p1"]
    assert "revoked" in p["scope"][1] and p["profile"]["info"] == "complete"
    assert ask(k, HOST).startswith("r_")  # 撤销之后可以再申请
    # 重放只读事件体：换一份关着开关、空风险表的配置，状态逐字节相同
    s = empty_state()
    for ev in k.events:
        s = apply(s, copy.deepcopy(ev))
    assert s == k.state


def test_denied_host_is_not_asked_again(k):
    workspace_open(k)
    rid = ask(k, HOST)
    assert grant(k, rid, decision="deny", reason="这个端口上是我的数据库") == "ok"
    assert ask(k, HOST) == "forbidden_op"


HOST_ROW = {"resource": "host", "pattern": "127.0.0.1:*", "actions": ["connect"], "risk": "r0"}
ENVELOPE_WITH_HOST = {
    **POLICY,
    "allow": {"resources": ["net", "workspace", "host"], "net_patterns": ["*:*", "127.0.0.1:*"], "max_risk": "r2"},
}
GENEROUS = dataclasses.replace(HON, risk_table=(HOST_ROW, *TABLE), practice=load_policy(ENVELOPE_WITH_HOST))


@pytest.mark.parametrize("cfg", [HON, GENEROUS], ids=["信封里没有它", "信封与风险表都写到最宽"])
def test_the_practice_envelope_never_approves_it(cfg):
    """变异：一条本来会自动批的练习道申请，把资源换成 host，落到人。
    信封的资源清单里写了 host、风险表给 r0、上限 r2 也一样。"""
    k = Kernel(cfg)
    workspace_open(k, lane="practice")
    net = ask(k)
    assert k.state["scope_requests"][net]["auto"], message(k, NET)  # 对照：net 的同一条申请确实自动批
    rid = ask(k, HOST)
    req = k.state["scope_requests"][rid]
    assert not req["auto"] and any("host" in b for b in req["blockers"]), req
    settle(k)
    assert k.state["scope_requests"][net]["status"] == "granted"
    assert k.state["scope_requests"][rid]["status"] == "pending"
    assert k.submit(GRAPH_ACTOR, "p1", "grant_scope", {"request": rid, "via": "auto"}) == "forbidden_op"
    assert rid in wk.pending_for_human(k.state, "p1")


def test_the_readonly_list_never_approves_it():
    """变异：只读白名单里登记了它（设置校验不许，这里直接塞进配置），风险表给 r0：仍然落到人。"""
    allow = ReadonlyAllow(rows=(("host", "127.0.0.1:*"), ("net", "docs.python.org:443")), version=7, digest="a" * 64)
    cfg = dataclasses.replace(HON, practice=None, readonly_allow=allow, risk_table=(HOST_ROW,))
    k = Kernel(cfg)
    assert open_lane(k) == "ok"
    lid = lease_solve(k)
    rid = k.submit(solver(lid), "p1", "request_scope", {"rules": [HOST], "why": "读接口"})
    body = k.events[-1]["body"]
    assert "readonly" not in body and any("只许人批" in b for b in body["blockers"])
    settle(k)
    assert k.state["scope_requests"][rid]["status"] == "pending"
    assert k.submit(GRAPH_ACTOR, "p1", "grant_scope", {"request": rid, "via": "readonly"}) == "forbidden_op"
    net = {"resource": "net", "pattern": "docs.python.org:443", "actions": ["connect"]}
    other = k.submit(solver(lid), "p1", "request_scope", {"rules": [net], "why": "查文档"})
    settle(k)
    assert k.state["scope_requests"][other]["status"] == "granted"  # 对照：同一份白名单对 net 照常


def test_a_practice_task_cannot_be_opened_with_it():
    """开题时的信封判定与运行时是同一个函数：写着 host 的 scope 不在信封内。"""
    from paoding_graph.practice import rule_violations

    rule = {**HOST, "risk": "r0"}
    assert any("只许人批" in v for v in rule_violations(GENEROUS.practice, [rule]))
    assert rule_violations(GENEROUS.practice, [{**NET, "risk": "r0"}]) == []


def test_net_risk_rows_do_not_reach_it():
    """风险表按种类匹配：一条写得再宽的 net 行也不给 host 定风险；host 自己的行才算。"""
    wide = ({"resource": "net", "pattern": "*", "actions": ["*"], "risk": "r0"},)
    k = Kernel(dataclasses.replace(HON, risk_table=wide))
    workspace_open(k)
    rid = ask(k, HOST)
    assert k.state["scope_requests"][rid]["rules"][0]["risk"] == "r2"
    assert k.state["scope_requests"][rid]["risk_from"] == [None]
    k2 = Kernel(dataclasses.replace(HON, risk_table=({**HOST_ROW, "pattern": "127.0.0.1:8810", "risk": "r1"},)))
    workspace_open(k2)
    rid = ask(k2, HOST)
    assert k2.state["scope_requests"][rid]["rules"][0]["risk"] == "r1" and k2.state["scope_requests"][rid][
        "risk_from"
    ] == [0]
    assert ask(k2, {**HOST, "pattern": "127.0.0.1:8811"}).startswith("r_")
    assert k2.state["scope_requests"]["r_" + str(k2.state["seq"])]["rules"][0]["risk"] == "r2"


# ---------- 风险表未命中：批准的人标注（host 与 net 都适用） ----------

MISS = {**NET, "pattern": "evil.example:443"}


@pytest.mark.parametrize("rule", [HOST, MISS], ids=["host", "net"])
def test_a_rule_the_table_does_not_know_is_labelled_by_the_approver(k, rule):
    workspace_open(k)
    rid = ask(k, rule)
    assert k.state["scope_requests"][rid]["rules"][0]["risk"] == "r2"
    assert grant(k, rid, risk=["r0"]) == "schema_error"  # r0 只由风险表事先给
    assert grant(k, rid, risk=["r1"]) == "ok"
    assert k.state["problems"]["p1"]["scope"][-1]["risk"] == "r1"
    assert k.events[-1]["body"]["rules"][0]["risk"] == "r1"  # 标注写进事件体，重放不查表


@pytest.mark.parametrize("rule", [HOST, MISS], ids=["host", "net"])
def test_not_labelling_means_r2(k, rule):
    workspace_open(k)
    rid = ask(k, rule)
    assert grant(k, rid) == "ok"
    assert k.state["problems"]["p1"]["scope"][-1]["risk"] == "r2"
    rid2 = ask(k, {**rule, "pattern": rule["pattern"][:-1] + "9"})
    assert grant(k, rid2, risk=["r2"]) == "ok"
    assert k.state["problems"]["p1"]["scope"][-1]["risk"] == "r2"


def test_a_rule_the_table_knows_can_still_only_be_raised(k):
    """表命中的照旧：runtime-grants §14 第 5 条原样成立，下调等于改风险表。"""
    cfg = dataclasses.replace(HON, risk_table=({**TABLE[0], "risk": "r1"}, {**HOST_ROW, "risk": "r2"}))
    k = Kernel(cfg)
    workspace_open(k)
    rid = ask(k)  # net，表给 r1
    assert grant(k, rid, risk=["r0"]) == "schema_error"
    hid = ask(k, HOST)  # host，表给 r2
    assert grant(k, hid, risk=["r1"]) == "schema_error"
    assert grant(k, hid, risk=["r2"]) == "ok" and grant(k, rid, risk=["r2"]) == "ok"


def test_the_table_as_it_is_at_approval_time_wins_over_a_label(k):
    """申请时表里没有，批准前人把它写进了表：按此刻的表，不许标得比表低；表给得低就可以取到表的值。"""
    workspace_open(k)
    rid = ask(k, HOST)
    k.cfg = dataclasses.replace(HON, risk_table=({**HOST_ROW, "risk": "r2"},))
    assert grants.risk_floors(k.state["scope_requests"][rid], k.cfg.risk_table) == ["r2"]
    assert grant(k, rid, risk=["r1"]) == "schema_error"
    k.cfg = dataclasses.replace(HON, risk_table=(HOST_ROW,))
    assert grants.risk_floors(k.state["scope_requests"][rid], k.cfg.risk_table) == ["r0"]
    assert grant(k, rid, risk=["r0"]) == "ok"


def test_mixed_requests_get_a_floor_per_rule(k):
    workspace_open(k)
    body = {"rules": [NET, HOST, MISS], "why": "三样"}
    rid = k.submit(explore(), "p1", "request_scope", body)
    req = k.state["scope_requests"][rid]
    assert req["risk_from"] == [0, None, None]
    assert grants.risk_floors(req, k.cfg.risk_table) == ["r0", "r1", "r1"]
    assert grant(k, rid, risk=["r0", "r0", "r1"]) == "schema_error"
    assert grant(k, rid, risk=["r0", "r1", "r2"]) == "ok"
    assert [r["risk"] for r in k.state["problems"]["p1"]["scope"][1:]] == ["r0", "r1", "r2"]


def test_requests_recorded_before_risk_from_existed_are_not_loosened():
    """旧申请没有记风险来源：分不清是不是表未命中，按命中处理，只可上调。"""
    req = {"rules": [{**MISS, "risk": "r2"}]}
    assert grants.risk_floors(req, ()) == ["r2"]  # type: ignore[arg-type]


def test_the_card_says_what_each_rule_may_be_set_to(k):
    workspace_open(k)
    rid = k.submit(explore(), "p1", "request_scope", {"rules": [NET, HOST], "why": "两样"})
    d = views.card(k.state, "p1", "scope", rid, HON)["display"]
    assert d["risk_rows"] == [1, None] and d["risk_floors"] == ["r0", "r1"]
    assert d["risk_choices"] == ["r2"]  # 旧字段不动
    assert views.card(k.state, "p1", "scope", rid)["display"]["risk_floors"] == ["r0", "r2"]  # 没给 cfg：不放宽
