"""题面里写明的地址开题即通（体质修炼 006-7）与批了就开（006-9）的端到端。

一句话 → 起草服务（POST /v1/drafts 的同一份实现）→ 人的令牌提交批次 → 司南派 solve → 会话运行器起假 CLI
（真代理、真工具端点、真图服务）。执行层是进程内替身：这里看的是编给执行环境的那份规格里有没有这个地址。
真容器里连不连得通是出口网关的事（executor/tests/test_egress.py）；两头接起来的试炼在适配层接上任务级环境
的那一份。

- 题面里写明的地址：开题事件里就有这条规则、带来源；第一个会话的规格里就有它，不用申请。
- 引用材料里的地址不在；智能体要用时照常申请，人批了就开，不看风险标注（风险表没命中的是 r2）。
- 任务视图带出的“开题时即可访问”与开题事件里的规则逐条一致。
- 撤销之后重编的规格里没有它。
- 班次模型的题、开关关着的题：照旧开题零出站，人批的 r2 规则照旧不进求解会话。
- 组装根没有放行批了就开时（产品里现在的样子）：做完模型的题上，标 r2 的规则照旧不进求解会话，沙箱照常起。
"""

from __future__ import annotations

import dataclasses
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "adapter" / "tests"))

from adapter_rig import FakeExec, Rig, graph, upstream  # noqa: E402,F401  fixture

from paoding_graph import views  # noqa: E402
from paoding_graph.cards import seen as seen_card  # noqa: E402
from paoding_qicao.contract import Intake, KaitiService, Settings, placeholder_priors  # noqa: E402
from paoding_sinan.contract import Sinan, SinanConfig  # noqa: E402

EXEC, DELIVER, ACCESS = "mcp__paoding__exec", "mcp__paoding__deliver", "mcp__paoding__request_access"
TEXT = "看看 svc.lab:8443 的接口返回什么，写一份说明。之前的日志里有“dial old.lab:9000 timeout”。"
DONE = {
    "tool": DELIVER,
    "input": {
        "outcome": "answered",
        "answer": "接口返回的是版本号。",
        "self_check": [{"what": "对照原话", "result": "pass"}],
    },
}


class Sandboxes(FakeExec):
    """FakeExec 加上起沙箱：记下每个沙箱编进去的出站白名单。"""

    def __init__(self, graph, blobs):
        super().__init__(graph, blobs)
        self.launched: list[tuple[str, ...]] = []

    def launch(self, spec, lease_id, mount_workspace=True):
        self.launched.append(tuple(spec.egress_allow))
        return f"sb-{lease_id}"


def stand_up(tmp_path, graph, upstream, steps, exec_model="continuous", approved_open=True):  # noqa: F811
    rig = Rig(tmp_path, graph, upstream)
    rig.executor = rig.runner.executor = Sandboxes(graph, rig.blobs)
    rig.cfg.grants_runtime = lambda: True
    rig.cfg.approved_open = approved_open  # 组装根的放行（接上任务级环境的那一份打开；产品里现在关着）
    graph.cfg = dataclasses.replace(
        graph.cfg, grants_runtime=True, exec_model=exec_model, external_resources=frozenset({"net"})
    )
    p = tmp_path / "solve.json"
    p.write_text(json.dumps({"steps": steps, "resume_steps": []}))
    rig.cfg.env_for = lambda lease: {"PD_FAKE_SCRIPT": str(p) if lease["kind"] == "solve" else ""}
    return rig


def kaiti(rig, text, exec_model="continuous", statement=True):
    """网页 /new 的同一条路；这里起草不可用（没有配起草模型），按原话开，人勾了“按缺省开”（体质修炼 012-2）。"""
    doc = {
        "caps": {},
        "risk": [],
        "grants": {"runtime": True, "statement": statement},
        "lanes": {"open": True, "exec_model": exec_model},
    }
    svc = KaitiService(Intake.load(), lambda: Settings.from_doc({"settings": doc}), placeholder_priors(), None)
    out = svc.draft_view({"text": text, "overrides": {"ack_defaults": True}})
    assert out["lane"] == "open", out["notes"]
    for b in out["blobs"]:
        assert rig.blobs.put(b["text"].encode()) == b["hash"]
    res = rig.graph.submit("tok-human", out["pid"], f"k-{out['pid']}", out["ops"])
    assert res["ok"], res
    return out


def spec_now(rig, pid):
    """按当前的授权范围给求解会话重编一份规格（会话运行器热对齐时编的就是这一份）。"""
    lease = next(x for x in rig.graph.state["leases"].values() if x["problem_id"] == pid and x["kind"] == "solve")
    return rig.runner._spec(pid, lease, rig.tmp)


def test_a_stated_address_is_open_from_the_first_session(tmp_path, graph, upstream):  # noqa: F811
    rig = stand_up(tmp_path, graph, upstream, [{"tool": EXEC, "input": {"cmd": "curl -s svc.lab:8443/version"}}, DONE])
    try:
        out = kaiti(rig, TEXT)
        pid = out["pid"]
        assert [(r["value"], r["on"], r["aside"]) for r in out["stated"]] == [
            ("svc.lab:8443", True, ""),
            ("old.lab:9000", False, "quote"),
        ]
        p = graph.state["problems"][pid]
        assert p["exec_model"] == "continuous" and [r["pattern"] for r in p["scope"]] == ["svc.lab:8443", ""]
        rule = p["scope"][0]
        assert rule["risk"] == "r2" and rule["from"]["sentence"] == 1  # 风险表没命中：r2，只作记录
        assert TEXT[rule["from"]["start"] : rule["from"]["end"]] == "svc.lab:8443"
        assert "scope_requests" not in graph.state  # 没有申请，也没有卡

        sinan = Sinan(SinanConfig(token="tok-sinan"), graph, graph, rig.blobs, rig.runner)
        r = sinan.run(pid)
        assert [s["did"]["kind"] for s in r["steps"]] == ["solve"] and r["steps"][0]["outcome"] == "done"
        assert rig.executor.launched == [("svc.lab:8443",)]  # 第一个会话的执行环境里就开着

        # 任务视图带出的与开题事件里的逐条一致：任务页“开题时即可访问”读的就是它
        shown = views.status(graph.state, pid)["problem"]["scope"]
        assert shown == out["ops"][-1]["body"]["scope"]
        assert [(x["pattern"], x["from"]["sentence"]) for x in shown if "from" in x] == [("svc.lab:8443", 1)]

        # 人在任务页看到不该开的，当场撤销：重编的规格里没有它
        assert spec_now(rig, pid).egress_allow == ("svc.lab:8443",)
        res = graph.submit("tok-human", pid, "rv1", [{"op": "revoke_scope", "body": {"rule": 0, "reason": "不该开"}}])
        assert res["ok"], res
        assert spec_now(rig, pid).egress_allow == ()
    finally:
        rig.close()


def test_what_the_human_approves_on_a_card_opens_whatever_its_risk(tmp_path, graph, upstream):  # noqa: F811
    """引用材料里的地址开题时不在；会话申请、人批准之后，求解会话的规格里就有它（风险表没命中，标的是 r2）。"""
    ask = {"tool": ACCESS, "input": {"target": "old.lab:9000", "why": "日志里的旧服务，想看它还在不在"}}
    rig = stand_up(tmp_path, graph, upstream, [ask, DONE])
    try:
        pid = kaiti(rig, TEXT)["pid"]
        sinan = Sinan(SinanConfig(token="tok-sinan"), graph, graph, rig.blobs, rig.runner)
        sinan.run(pid)
        assert rig.executor.launched == [("svc.lab:8443",)]
        ((rid, req),) = graph.state["scope_requests"].items()
        assert req["status"] == "pending" and req["rules"][0]["risk"] == "r2"
        seen = seen_card(graph.state, pid, "scope", rid)
        res = graph.submit(
            "tok-human",
            pid,
            "g1",
            [{"op": "grant_scope", "body": {"request": rid, "decision": "approve", "seen": seen}}],
        )
        assert res["ok"], res
        granted = graph.state["problems"][pid]["scope"][-1]
        assert granted["pattern"] == "old.lab:9000" and granted["risk"] == "r2" and "from" not in granted
        assert spec_now(rig, pid).egress_allow == ("old.lab:9000", "svc.lab:8443")  # 批了就开
    finally:
        rig.close()


def test_shift_tasks_and_the_switch_off_are_what_they_were(tmp_path, graph, upstream):  # noqa: F811
    """班次模型的题：开题零出站，题面地址只当材料；人批的 r2 规则照旧不进求解会话（上限 r1）。
    做完模型而开关（grants.statement）关着：同样开题零出站。"""
    ask = {"tool": ACCESS, "input": {"target": "svc.lab:8443", "why": "题面里的服务"}}
    rig = stand_up(tmp_path, graph, upstream, [ask, DONE], exec_model=None)
    try:
        out = kaiti(rig, TEXT, exec_model="shifts")
        pid = out["pid"]
        assert "stated" not in out and "exec_model" not in graph.state["problems"][pid]
        assert [r["resource"] for r in graph.state["problems"][pid]["scope"]] == ["workspace"]
        sinan = Sinan(SinanConfig(token="tok-sinan"), graph, graph, rig.blobs, rig.runner)
        sinan.run(pid)
        assert rig.executor.launched == [()]
        ((rid, _),) = graph.state["scope_requests"].items()
        seen = seen_card(graph.state, pid, "scope", rid)
        res = graph.submit(
            "tok-human",
            pid,
            "g1",
            [{"op": "grant_scope", "body": {"request": rid, "decision": "approve", "seen": seen}}],
        )
        assert res["ok"], res
        assert graph.state["problems"][pid]["scope"][-1]["risk"] == "r2"
        assert spec_now(rig, pid).egress_allow == ()  # 班次模型：标 r2 的批了也不进求解会话，同以前

        graph.cfg = dataclasses.replace(graph.cfg, exec_model="continuous")
        off = kaiti(rig, TEXT + "再看一遍。", statement=False)
        assert "stated" not in off
        assert [r["resource"] for r in graph.state["problems"][off["pid"]]["scope"]] == ["workspace"]
    finally:
        rig.close()


def test_until_the_assembly_root_opens_it_approved_r2_rules_stay_out(tmp_path, graph, upstream):  # noqa: F811
    """产品里现在的样子：适配层还没有把做完模型的题接到任务级环境，批了就开关着（AdapterConfig.approved_open）。
    按租约的沙箱只连得上本机的题目容器，别的目标编进去沙箱就起不来；所以关着时标 r2 的规则照旧不编。"""
    ask = {"tool": ACCESS, "input": {"target": "old.lab:9000", "why": "日志里的旧服务"}}
    rig = stand_up(tmp_path, graph, upstream, [ask, DONE], approved_open=False)
    try:
        pid = kaiti(rig, TEXT)["pid"]  # 起草服务这里是直接建的：题面地址进了范围（标 r2）
        sinan = Sinan(SinanConfig(token="tok-sinan"), graph, graph, rig.blobs, rig.runner)
        r = sinan.run(pid)
        assert r["steps"][0]["outcome"] == "done" and rig.executor.launched == [()]  # 沙箱照常起，里面不开
        ((rid, _),) = graph.state["scope_requests"].items()
        seen = seen_card(graph.state, pid, "scope", rid)
        body = {"request": rid, "decision": "approve", "seen": seen}
        assert graph.submit("tok-human", pid, "g1", [{"op": "grant_scope", "body": body}])["ok"]
        assert spec_now(rig, pid).egress_allow == ()
    finally:
        rig.close()
