"""D4–D6 假 CLI 版：脚本化假 CLI 走通“模型侧无命令工具 + 代理工具 exec/submit/show + 端点代理”全链。

验收：3.4.5 的 1（主路径）、2（畸形 submit、收尾轮、failed(no_output)）、4（伪造观察）、7（无命令工具、
不出工作目录）；3.4.4 的心跳与回合上限；3.5.5 的 3（代理侧：预留用尽即拒，任务以 budget_exhausted 释放）。
真 CLI 的同一组断言留到密钥到位（D4 真机）。
"""

import errno
import json
import logging
import subprocess

import pytest
from adapter_rig import graph, lease_bootstrap, rig, upstream  # noqa: F401  fixture

R = {"usd_milli": 1000, "wall_s": 600}


def sub(*ops, final=None):
    return {"tool": "mcp__paoding__submit", "input": {"ops": list(ops), **({"final": final} if final else {})}}


def obs(title, grounds, judge="replay"):
    return {
        "op": "add_fact",
        "claim_type": "observation",
        "title": title,
        "summary": "",
        "check": {"judge_id": judge, "expect": {"t": title}},
        "premises": [],
        "grounds": grounds,
    }


def explore_lease(rig, done=None):
    """Bootstrap 走完 → 人加一条 Intent → 司南领 explore 租约。"""
    lid = lease_bootstrap(rig.graph)
    assert rig.graph.submit(
        "tok-sinan", "p1", "rel-b", [{"op": "release", "body": {"lease": lid, "outcome": "nothing"}}]
    )["ok"]
    body = {"title": "看配置", "premises": [], "risk": "r0", "budget": R}
    if done:
        body["done"] = {"judge_id": done, "max_attempts": 2}
    iid = rig.graph.submit("tok-human", "p1", "int-1", [{"op": "add_intent", "body": body}])["results"][0]["id"]
    out = rig.graph.submit(
        "tok-sinan",
        "p1",
        "lease-e",
        [{"op": "lease", "body": {"kind": "explore", "target": iid, "holder": "sn1", "reserve": R, "ttl_s": 120}}],
    )
    assert out["ok"], out
    return iid, out["results"][0]["id"]


def lease_of(rig, lid):
    return rig.graph.state["leases"][lid]


def tool_results(rec):
    return [c for e in rec.events if e["type"] == "user" for c in e["message"]["content"]]


# ---------- 3.4.5 的 1：主路径 ----------


def test_main_path_exec_registered_and_fact_enters_graph(rig):
    lid = lease_bootstrap(rig.graph)
    rig.script(
        [
            {"tool": "mcp__paoding__exec", "input": {"cmd": "cat /etc/hostname"}},
            sub(obs("主机名可读", ["$r0.artifact"]), final={"outcome": "found"}),
        ]
    )
    rec = rig.run(lid)
    st = rig.graph.state
    assert rec.status == "released" and rec.release["ok"] and rec.release["outcome"] == "done"
    [fact] = [f for f in st["facts"].values()]
    [g] = fact["grounds"]
    assert st["artifacts"][g]["class"] == "exec" and st["artifacts"][g]["producer"]["actor"] == "ex1"
    assert fact["session"] == lid  # 写入者身份来自会话令牌
    assert rig.executor.calls == ["cat /etc/hostname"]
    pkg = st["artifacts"][rec.package_ref]  # 任务包留档：authored，producer.session = 租约
    assert pkg["class"] == "authored" and pkg["producer"]["session"] == lid
    assert lease_of(rig, lid)["transcript_ref"] == rec.transcript_ref
    costs = [c for c in st["costs"] if c["task_id"] == lid]
    assert len(costs) == 2 and all(c["source"] == "proxy" for c in costs)  # 每个回合一次请求，代理计量


def test_claim_done_registers_candidate_then_requests_judge(rig):
    iid, lid = explore_lease(rig, done="exact_match")
    (rig.cfg.root / lid / "workspace").mkdir(parents=True)
    rig.script(
        [
            {"tool": "Edit", "input": {"file_path": "answer.txt", "old_string": "", "new_string": "42"}},
            sub({"op": "claim_done", "target": iid, "candidate_path": "answer.txt"}, final={"outcome": "found"}),
        ]
    )
    rec = rig.run(lid)
    [req] = rig.graph.state["requests"].values()
    cand = rig.graph.state["artifacts"][req["candidate"]]
    assert req["target"] == iid and req["judge_id"] == "exact_match"
    assert cand["class"] == "authored" and cand["producer"]["session"] == lid
    assert rig.blobs.get(cand["hash"]) == b"42"
    assert rec.release["outcome"] == "done"


# ---------- 3.4.5 的 2：畸形 submit、收尾轮、no_output ----------


def test_malformed_submit_fixed_in_session(rig):
    lid = lease_bootstrap(rig.graph)
    bad = {"op": "add_fact", "claim_type": "guess", "title": "x", "premises": [], "grounds": []}
    rig.script(
        [
            {"tool": "mcp__paoding__exec", "input": {"cmd": "id"}},
            sub(bad),
            sub(obs("身份", ["$r0.artifact"]), final={"outcome": "found"}),
        ]
    )
    rec = rig.run(lid)
    calls = [c for c in rec_tool_calls(rig, rec) if c["tool"] == "submit"]
    assert calls[0]["result"]["results"][0]["code"] == "schema_error"
    assert calls[1]["result"]["results"][0]["ok"]
    assert rec.release["outcome"] == "done"


def rec_tool_calls(rig, rec):
    import json

    return json.loads(rig.blobs.get(rig.graph.state["artifacts"][rec.transcript_ref]["hash"]))["tool_calls"]


def test_same_op_rejected_three_times_is_not_forwarded(rig):
    lid = lease_bootstrap(rig.graph)
    bad = obs("凭空", ["a_999"])
    rig.script([sub(bad), sub(bad), sub(bad), sub(bad), sub(final={"outcome": "unsolved"})])
    rec = rig.run(lid)
    rs = [
        c["result"]["results"][0] for c in rec_tool_calls(rig, rec) if c["tool"] == "submit" and c["result"]["results"]
    ]
    assert [r["code"] for r in rs] == ["unknown_ref"] * 4
    assert "不再转发" in rs[3]["detail"] and "不再转发" not in rs[2]["detail"]


def test_closing_round_then_unsolved(rig):
    lid = lease_bootstrap(rig.graph)
    rig.script(
        [{"tool": "mcp__paoding__show", "input": {"list": "all"}}],
        resume_steps=[sub(final={"outcome": "unsolved", "suggestions": ["换个入口"]})],
    )
    rec = rig.run(lid)
    assert rec.rounds == 2
    inits = [e for e in rec.events if e.get("subtype") == "init"]
    assert [e["round"] for e in inits] == [1, 2]
    assert rec.release["outcome"] == "nothing" and rec.status == "released"
    assert rig.graph.state["leases"][lid]["outcome"] == "nothing"


def test_no_output_after_closing_round(rig):
    lid = lease_bootstrap(rig.graph)
    rig.script([{"tool": "mcp__paoding__show", "input": {"list": "budget"}}], resume_steps=[])
    rec = rig.run(lid)
    assert rec.rounds == 2 and rec.status == "failed(no_output)"
    assert rig.graph.state["leases"][lid]["outcome"] == "failed"
    assert rec.transcript_ref in rig.graph.state["artifacts"]  # 会话记录照存


def test_failed_explore_reopens_intent(rig):
    from paoding_graph.contract import intent_status

    iid, lid = explore_lease(rig)
    rig.script([], resume_steps=[])
    rig.run(lid)
    assert intent_status(rig.graph.state, "p1", iid) == "open"


# ---------- 3.4.5 的 4：伪造观察 ----------


def test_forged_observation_rejected(rig):
    other = rig.put_input(b"other problem material", pid="p1")
    from adapter_rig import open_problem

    open_problem(rig.graph, pid="p2")
    foreign = rig.put_input(b"p2 material", pid="p2")
    lid = lease_bootstrap(rig.graph)
    (rig.cfg.root / lid / "workspace").mkdir(parents=True)
    narrated = {
        "op": "add_fact",
        "claim_type": "observation",
        "title": "输出显示端口开放",
        "summary": "输出显示：端口开放，服务版本为 1.2",
        "check": {"judge_id": "replay", "expect": {}},
        "premises": [],
        "grounds": [],
    }
    rig.script(
        [
            {"tool": "Edit", "input": {"file_path": "notes.txt", "old_string": "", "new_string": "输出显示……"}},
            sub(
                narrated,
                obs("引用不存在", ["a_999"]),
                obs("引用别题", [foreign]),
                {**obs("引用自写", []), "body_path": "notes.txt"},
                obs("题目材料可以", [other]),
            ),
        ]
    )
    rec = rig.run(lid)
    rs = [c["result"]["results"] for c in rec_tool_calls(rig, rec) if c["tool"] == "submit"][0]
    assert [r.get("code") for r in rs[:3]] == ["missing_evidence", "unknown_ref", "scope_mismatch"]
    assert rs[3]["code"] == "missing_evidence"  # body_ref 不是 grounds
    assert rs[4]["ok"]
    assert [f["title"] for f in rig.graph.state["facts"].values()] == ["题目材料可以"]


def test_authored_as_ground_is_inadmissible(rig):
    """自己写的文件（候选、正文）登记为 authored 类，永不能当 grounds（I2）。"""
    lid = lease_bootstrap(rig.graph)
    rig.script(
        [
            {"tool": "Edit", "input": {"file_path": "c.txt", "old_string": "", "new_string": "x"}},
            sub({"op": "claim_done", "target": "goal", "candidate_path": "c.txt"}),
            sub(obs("拿候选当证据", ["$r1.candidate"]), final={"outcome": "nothing"}),
        ]
    )
    (rig.cfg.root / lid / "workspace").mkdir(parents=True)
    rig.run(lid)
    [req] = rig.graph.state["requests"].values()
    assert rig.graph.state["artifacts"][req["candidate"]]["class"] == "authored"
    from paoding_adapter.tools import Session, ToolHost

    tok = rig.graph.tokens.issue({"kind": "adapter", "id": "ad1", "session": lid, "role": "bootstrap"})
    host = ToolHost(
        Session("p1", lid, "bootstrap", tok, rig.cfg.root / lid / "workspace"), rig.graph, rig.graph, rig.blobs
    )
    r = host.call("submit", {"ops": [obs("拿候选当证据", [req["candidate"]])]})
    assert r["results"][0]["code"] == "inadmissible_class"


def test_claim_done_takes_inline_candidate(rig):
    """P0-A 的提示词让模型写 candidate=答案字符串：不先写文件也能交候选，照样登记为 authored、进判官。"""
    lid = lease_bootstrap(rig.graph)
    rig.script([sub({"op": "claim_done", "target": "goal", "candidate": "flag{42}"}, final={"outcome": "found"})])
    (rig.cfg.root / lid / "workspace").mkdir(parents=True)
    rig.run(lid)
    [req] = rig.graph.state["requests"].values()
    art = rig.graph.state["artifacts"][req["candidate"]]
    assert art["class"] == "authored" and rig.blobs.get(art["hash"]) == b"flag{42}"


# ---------- 3.4.5 的 7：没有命令工具；不出工作目录 ----------


def test_no_command_tool_and_workspace_confined(rig, tmp_path):
    secret = tmp_path / "outside.txt"
    secret.write_text("outside")
    lid = lease_bootstrap(rig.graph)
    ws = rig.cfg.root / lid / "workspace"
    ws.mkdir(parents=True)
    (ws / "link.txt").symlink_to(secret)
    rig.script(
        [
            {"tool": "Bash", "input": {"command": "id"}},
            {"tool": "Read", "input": {"file_path": str(secret)}},
            {"tool": "Read", "input": {"file_path": "../../../outside.txt"}},
            sub({**obs("越界正文", []), "claim_type": "inference", "body_path": "link.txt"}),
            sub({**obs("越界正文2", []), "claim_type": "inference", "body_path": "../../../outside.txt"}),
            sub(final={"outcome": "nothing"}),
        ]
    )
    rec = rig.run(lid)
    [init] = [e for e in rec.events if e.get("subtype") == "init"]
    assert not {"Bash", "PowerShell", "WebFetch"} & set(init["tools"])
    assert {"mcp__paoding__exec", "mcp__paoding__submit", "mcp__paoding__show"} <= set(init["tools"])
    res = tool_results(rec)
    assert res[0]["is_error"] and "No such tool" in res[0]["content"]
    assert res[1]["is_error"] and res[2]["is_error"]
    subs = [
        c["result"]["results"][0] for c in rec_tool_calls(rig, rec) if c["tool"] == "submit" and c["result"]["results"]
    ]
    assert len(subs) == 2
    assert all(r["code"] == "schema_error" and "越出工作区" in r["detail"] for r in subs)


def test_fake_cli_edit_behaves_like_the_real_one(rig):
    """假 CLI 的 Edit 照真 CLI：old_string 留空且文件不在即新建，文件已在则拒；改的时候 old_string 须恰好出现一次，
    没有或不止一处都拒、文件不动。真 CLI 在 --bare 下只给 Read、Edit，新建文件只能这样建（假 CLI 先学会，
    评测台的假剧本才能先换过来）。"""

    def edit(path, old, new):
        return {"tool": "Edit", "input": {"file_path": path, "old_string": old, "new_string": new}}

    lid = lease_bootstrap(rig.graph)
    rig.script(
        [
            edit("PLAN.md", "", "1. 看配置：在做\n2. 在做\n"),
            edit("PLAN.md", "", "盖掉"),
            edit("PLAN.md", "在做", "已完成"),
            edit("PLAN.md", "没有这句", "x"),
            edit("PLAN.md", "看配置：在做", "看配置：已完成"),
            edit("none.md", "a", "b"),
            sub(final={"outcome": "nothing"}),
        ]
    )
    rec = rig.run(lid)
    res = tool_results(rec)
    assert [r["is_error"] for r in res[:6]] == [False, True, True, True, False, True]
    assert "already exists" in res[1]["content"] and "Found 2 matches" in res[2]["content"]
    assert "not found" in res[3]["content"] and "does not exist" in res[5]["content"]
    assert (rig.cfg.root / lid / "workspace" / "PLAN.md").read_text() == "1. 看配置：已完成\n2. 在做\n"
    assert not (rig.cfg.root / lid / "workspace" / "none.md").exists()


def test_file_tools_are_what_the_cli_really_offers_and_a_new_file_is_made_with_edit(rig):
    """--bare 下 CLI 自带的文件工具只有 Read、Edit（backend.FILE_TOOLS 的来历）：调 Write 得“没有这个工具”，
    新建文件用 Edit（old_string 留空）。CLI 报的工具清单与提示词说的一样，不记缺。
    假 CLI 的 Edit 各种情形另见 test_fake_cli_edit_behaves_like_the_real_one。"""
    from paoding_adapter import backend as be

    lid = lease_bootstrap(rig.graph)
    rig.script(
        [
            {"tool": "Write", "input": {"file_path": "PLAN.md", "content": "1. 看配置：在做\n"}},
            {"tool": "Edit", "input": {"file_path": "PLAN.md", "old_string": "", "new_string": "1. 看配置：在做\n"}},
            sub(final={"outcome": "nothing"}),
        ]
    )
    rec = rig.run(lid)
    [init] = [e for e in rec.events if e.get("subtype") == "init"]
    assert be.FILE_TOOLS == ("Read", "Edit") and {"Read", "Edit"} <= set(init["tools"]) and "Write" not in init["tools"]
    res = tool_results(rec)
    assert res[0]["is_error"] and "No such tool available: Write" in res[0]["content"]
    assert not res[1]["is_error"]
    assert (rig.cfg.root / lid / "workspace" / "PLAN.md").read_text() == "1. 看配置：在做\n"
    assert rec.tools_missing is None


def test_a_tool_the_prompt_promises_but_the_cli_does_not_offer_is_logged_and_recorded(rig, caplog):
    """CLI 起来时报的工具清单里少了提示词说有的（例如换了一版 CLI，参数的含义变了）：记一条警告，
    会话记录里写明缺哪些。"""
    from paoding_adapter import backend as be

    class Narrow(be.CliBinding):
        def command(self, plan):
            argv, env = super().command(plan)
            argv[argv.index("--tools") + 1] = "Read"
            return argv, env

    rig.cfg.binding = Narrow(program=be.fake_program())
    lid = lease_bootstrap(rig.graph)
    rig.script([sub(final={"outcome": "nothing"})])
    with caplog.at_level(logging.WARNING, logger="adapter"):
        rec = rig.run(lid)
    assert rec.tools_missing == ["Edit"]
    assert any("没有 ['Edit']" in r.getMessage() for r in caplog.records)
    doc = json.loads(rig.blobs.get(rig.graph.state["artifacts"][rec.transcript_ref]["hash"]))
    assert doc["tools_missing"] == ["Edit"]


def test_thinking_progress_events_are_counted_not_kept_in_the_record(rig):
    """CLI 流式吐思考时每一小段一条的进度事件不进 events（长会话里它们能把会话记录撑过 Blob 上限）：
    会话记录里只留条数；别的事件照收。"""
    lid = lease_bootstrap(rig.graph)
    rig.script([{**sub(final={"outcome": "nothing"}), "think": "想一想", "progress": 40}])
    rec = rig.run(lid)
    assert rec.release and rec.release["ok"] and rec.transcript_ref is not None
    assert not [e for e in rec.events if e.get("subtype") == "thinking_tokens"]
    assert rec.progress == {"thinking_tokens": 40}
    doc = json.loads(rig.blobs.get(rig.graph.state["artifacts"][rec.transcript_ref]["hash"]))
    assert doc["progress"] == {"thinking_tokens": 40}
    assert [e["type"] for e in doc["events"]] == ["system", "assistant", "user", "result"]
    assert doc["events"][1]["message"]["content"][0] == {"type": "thinking", "thinking": "想一想"}  # 思考块本身照留


def test_an_oversized_record_keeps_head_and_tail_and_says_it_was_cut():
    """会话记录超过 Blob 上限：留头尾、去中间、写明截了什么（契约 2 的“截断由采集方负责”）；没超的原样。"""
    from paoding_adapter.session import fit_record

    small = {"lease": "l1", "events": [{"n": 1}], "tool_calls": []}
    assert fit_record(small, cap=1 << 20) == json.dumps(small, ensure_ascii=False, sort_keys=True).encode()
    events = [{"n": i, "pad": "x" * 200} for i in range(2000)]
    calls = [{"n": i, "result": "y" * 100} for i in range(50)]
    rec = {"lease": "l1", "status": "released", "final": {"outcome": "found"}, "events": events, "tool_calls": calls}
    cap = 64 * 1024
    data = fit_record(rec, cap=cap)
    assert len(data) <= cap
    doc = json.loads(data)
    cut = doc["truncated"]
    assert cut["bytes"] > cap and cut["events"]["total"] == 2000
    h, t = cut["events"]["head"], cut["events"]["tail"]
    assert h > 0 and t > 0 and len(doc["events"]) == h + t < 2000
    assert doc["events"][0]["n"] == 0 and doc["events"][-1]["n"] == 1999  # 头尾都在
    assert doc["tool_calls"] == calls and "tool_calls" not in cut  # 截 events 就够了，调用一条不少
    assert doc["final"] == {"outcome": "found"}


def test_reason_session_has_no_exec(rig):
    lid = lease_bootstrap(rig.graph)
    rig.graph.submit("tok-sinan", "p1", "rel", [{"op": "release", "body": {"lease": lid, "outcome": "nothing"}}])
    out = rig.graph.submit(
        "tok-sinan",
        "p1",
        "lease-r",
        [{"op": "lease", "body": {"kind": "reason", "holder": "sn1", "reserve": R, "ttl_s": 120}}],
    )
    rl = out["results"][0]["id"]
    rig.script(
        [
            {"tool": "mcp__paoding__exec", "input": {"cmd": "id"}},
            sub(
                {"op": "add_intent", "title": "下一步", "summary": "", "premises": [], "risk": "r0"},
                final={"outcome": "found"},
            ),
        ]
    )
    rec = rig.run(rl)
    [init] = [e for e in rec.events if e.get("subtype") == "init"]
    assert "mcp__paoding__exec" not in init["tools"]
    assert "No such tool" in tool_results(rec)[0]["content"]
    assert rig.executor.calls == []
    [it] = rig.graph.state["intents"].values()
    assert it["session"] == rl and it["title"] == "下一步"


# ---------- 心跳、回合上限、预算 ----------


def test_stalled_session_killed_and_failed(rig):
    lid = lease_bootstrap(rig.graph)
    rig.cfg.stall_s = 0.5
    rig.script([{"hang": 30}])
    rec = rig.run(lid)
    assert rec.status == "failed(stalled)" and rec.rounds == 1
    assert rig.graph.state["leases"][lid]["outcome"] == "failed"


def test_renews_while_alive(rig):
    lid = lease_bootstrap(rig.graph)
    rig.cfg.renew_s = 0.2
    before = rig.graph.state["leases"][lid]["expires_at"]
    rig.script([{"hang": 1.0}, sub(final={"outcome": "nothing"})])
    rig.run(lid)
    renews = [e for e in rig.graph.log.events() if e["kind"] == "renew"]
    assert renews and all(e["actor"].get("session") == lid for e in renews)
    assert rig.graph.state["leases"][lid]["expires_at"] > before


def test_reserve_exhausted_kills_with_budget_outcome(rig):
    lid = lease_bootstrap(rig.graph, reserve=5)  # 一次请求约 5 毫美元
    rig.script(
        [
            {"tool": "mcp__paoding__show", "input": {"list": "all"}},
            {"tool": "mcp__paoding__show", "input": {"list": "all"}},
        ],
        resume_steps=[{"tool": "mcp__paoding__show", "input": {}}],
    )
    rec = rig.run(lid)
    assert rec.status == "killed(budget)"
    assert rig.graph.state["leases"][lid]["outcome"] == "budget_exhausted"
    assert len(rig.upstream.seen) == 1  # 第二次请求在代理处被拒，没到上游
    errs = [e for e in rec.events if e.get("type") == "result" and e.get("is_error")]
    assert errs and "429" in errs[0]["result"]


def test_tokens_revoked_after_release(rig):
    lid = lease_bootstrap(rig.graph)
    rig.script([sub(final={"outcome": "nothing"})])
    rig.run(lid)
    assert all(t.revoked for t in rig.proxy._tasks.values())
    assert rig.endpoint._hosts == {}


def test_problem_closed_mid_session_still_releases(rig):
    """并行的另一个会话（或判官）在本会话跑着的时候把题关了：会话照常释放租约，不留悬着的租约
    （审计 P1-3 的并发形态下才会遇到）。在途会话的留档内核仍然收（交回），所以记录挂在租约上。"""
    import threading

    lid = lease_bootstrap(rig.graph)
    rig.script([{"hang": 1.0}, sub(final={"outcome": "nothing"})], resume_steps=[sub(final={"outcome": "nothing"})])
    t = threading.Timer(
        0.3, lambda: rig.graph.submit("tok-human", "p1", "close-mid", [{"op": "close_problem", "body": {}}])
    )
    t.start()
    rec = rig.run(lid)
    t.join()
    assert rig.graph.state["problems"]["p1"]["closed"]
    assert rec.release and rec.release["ok"] and rec.transcript_ref is not None
    lease = lease_of(rig, lid)
    assert not lease["active"] and lease["outcome"] == "closed"
    assert lease["transcript_ref"] == rec.transcript_ref
    assert rig.graph.state["artifacts"][rec.transcript_ref]["class"] == "authored"
    assert rig.runner.live == {}


# ---------- 真实测试报告 P0-B：回合上限缺省 100 ----------


def test_default_max_turns_is_100(rig):
    """真实测试里 40 回合不够走完“探索 + 提取 + 验证 + 提交”，11 次 Explore 被截断。缺省改为 100，
    超过 40 回合的会话照常收尾，任务包 limits 里写的也是 100。"""
    from paoding_adapter.session import AdapterConfig

    assert AdapterConfig(root=rig.cfg.root).max_turns == 100
    lid = lease_bootstrap(rig.graph)
    rig.cfg.max_turns = AdapterConfig(root=rig.cfg.root).max_turns
    rig.script(
        [{"tool": "mcp__paoding__show", "input": {"list": "budget"}} for _ in range(45)]
        + [sub(final={"outcome": "nothing"})]
    )
    rec = rig.run(lid)
    assert rec.status == "released" and rec.release["outcome"] == "nothing", rec.status
    assert sum(1 for e in rec.events if e["type"] == "assistant") > 40
    pkg = rig.blobs.get(rig.graph.state["artifacts"][rec.package_ref]["hash"]).decode()
    assert '"max_turns":100' in pkg.replace(" ", "")


# ---------- 会话边界：起不来、或中途出缺陷，租约都按失败释放，不悬到过期（cz 2026-11-21 实战阻断） ----------


@pytest.mark.parametrize("where", ["compile", "launch"])
def test_sandbox_that_cannot_start_releases_the_lease_as_failed(rig, monkeypatch, where):
    """要 exec 干活的会话，执行层编不了或起不了这道题的授权（例如范围里有 M0 连不了的外部主机）：
    不起 CLI，按失败释放，原因写进会话目录。编译那一步（compile_spec）与起容器那一步（launch）都可能拒。"""
    from paoding_executor.contract import ScopeError

    why = "M0 只支持本机题目容器作为出站目标：'example.org' 不是容器"

    def refuse(*a, **kw):
        raise ScopeError(why)

    rig.executor.launch = refuse if where == "launch" else (lambda spec, lid: "sb-never")
    monkeypatch.setattr(rig.runner, "_spec", refuse if where == "compile" else (lambda *a: object()))
    lid = lease_bootstrap(rig.graph)
    rig.script([sub(final={"outcome": "nothing"})])
    rec = rig.runner.run("p1", lid, statement=rig.statement)  # 不给 sandbox_id：会话自己起执行容器
    lease = lease_of(rig, lid)
    assert rec.status == "failed(error)" and rec.release["ok"] and f"执行容器起不来：{why}" == rec.release["why"]
    assert not lease["active"] and lease["outcome"] == "failed"
    assert "cause" not in lease  # 授权编不了（ScopeError）算真卡题，不记环境故障因由、归队不冷却
    assert rig.upstream.seen == [] and rig.endpoint._hosts == {} and rig.executor.destroyed == []
    assert why in (rig.cfg.root / lid / "cli.stderr.log").read_text(encoding="utf-8")


HOST_PATH = "/Users/someone/paoding-home/sessions/l_1/workspace"  # 假的本机路径：出现在原因里就是泄漏
DOCKER_RUN = ["docker", "run", "-d", "--name", "pd-x-1a2b3c4d", "-v", f"{HOST_PATH}:/workspace", "img", "sleep", "600"]


def _timeout(*a, **kw):
    raise subprocess.TimeoutExpired(DOCKER_RUN, 120)


def _cmd_failed(*a, **kw):
    stderr = f"docker: Error response from daemon: No such image: img. mount source {HOST_PATH}".encode()
    raise subprocess.CalledProcessError(125, DOCKER_RUN, stderr=stderr)


def _disk(*a, **kw):
    raise OSError(errno.ENOSPC, "No space left on device", f"{HOST_PATH}/spool")


FAULTS = {
    "timeout": (_timeout, "建容器并启动超时（等了 120 秒）"),
    "command": (_cmd_failed, "建容器并启动失败（退出码 125，镜像不存在或拉不到）"),
    "disk": (_disk, "磁盘满了（ENOSPC）"),
}


@pytest.mark.parametrize("fault", sorted(FAULTS))
def test_environment_fault_at_launch_releases_the_lease_as_failed_with_a_clean_reason(rig, monkeypatch, caplog, fault):
    """起执行容器时的环境故障（容器命令超时、命令失败、磁盘错误）：以前异常穿出 run()，租约悬到过期、没有原因
    （cz 2026-11-26 真系统：一个会话在整个租约期里没有任何事件，日志里没有一行）。现在走已有的失败出口。"""
    raise_it, said = FAULTS[fault]
    rig.executor.launch = raise_it
    monkeypatch.setattr(rig.runner, "_spec", lambda *a: object())
    issued: list[str] = []
    real_issue = rig.runner.issuer.issue
    monkeypatch.setattr(rig.runner.issuer, "issue", lambda actor: issued.append(real_issue(actor)) or issued[-1])
    lid = lease_bootstrap(rig.graph)
    rig.script([sub(final={"outcome": "nothing"})])
    with caplog.at_level(logging.WARNING, logger="adapter"):
        rec = rig.runner.run("p1", lid, statement=rig.statement)  # 不抛出：返回一条失败记录
    why = f"执行容器起不来：{said}"
    assert rec.status == "failed(error)" and rec.release["ok"] and rec.release["why"] == why
    lease = lease_of(rig, lid)
    assert not lease["active"] and lease["outcome"] == "failed"  # 当场按失败释放，不悬到过期
    assert lease["cause"] == "launch_fault"  # 焚决 21 BJ7：容器起不来记环境故障因由，供归队熔断（冷却）
    # 原因留在会话目录与日志里，都洗过：没有整条命令、没有本机路径、没有异常原文
    on_disk = (rig.cfg.root / lid / "cli.stderr.log").read_text(encoding="utf-8")
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert why in on_disk and why in logged and [r.levelname for r in caplog.records] == ["WARNING"]
    for text in (on_disk, logged, json.dumps(rec.release, ensure_ascii=False)):
        assert "/Users" not in text and "workspace" not in text and "docker" not in text and "pd-x-" not in text
    assert not any(r.exc_info for r in caplog.records)  # 不带调用栈：栈里有异常原文
    # 令牌已吊销：再拿它提交会被拒
    (token,) = issued
    out = rig.graph.submit(token, "p1", "late", [{"op": "release", "body": {"lease": lid, "outcome": "done"}}])
    assert not out["ok"] and out["results"][0]["detail"] == "未知令牌"
    # 会话不在在途表，没起 CLI，工具端点没挂，没有容器要销毁
    assert lid not in rig.runner.live
    assert rig.upstream.seen == [] and rig.endpoint._hosts == {} and rig.executor.destroyed == []


def test_launch_fault_reason_never_carries_the_command_or_a_path():
    from paoding_adapter.session import launch_fault

    cases = [
        (
            subprocess.TimeoutExpired(["docker", "network", "create", "--internal", "pd-x-net"], 120),
            "建网络超时（等了 120 秒）",
        ),
        (subprocess.TimeoutExpired(["docker", "ps", "-a", "--filter", "label=x"], 120), "列容器超时（等了 120 秒）"),
        (subprocess.TimeoutExpired("docker something", 5), "容器命令超时（等了 5 秒）"),
        (subprocess.CalledProcessError(1, ["docker", "run", "-v", HOST_PATH]), "建容器并启动失败（退出码 1）"),
        (
            subprocess.CalledProcessError(
                1, ["docker", "run"], stderr=b"Cannot connect to the Docker daemon at unix:///x"
            ),
            "建容器并启动失败（退出码 1，连不上容器服务）",
        ),
        (  # 真系统上镜像不存在时的写法：报错以“: not found”收尾
            subprocess.CalledProcessError(
                125,
                ["docker", "run", "-d", "--name", "pd-x"],
                stderr=b"Unable to find image 'no-such:1' locally\ndocker: Error response from daemon: "
                b'failed to resolve reference "docker.io/library/no-such:1": not found\n',
            ),
            "建容器并启动失败（退出码 125，镜像不存在或拉不到）",
        ),
        (  # 只在行尾认：句子中间出现这几个字的不算
            subprocess.CalledProcessError(127, ["docker", "run"], stderr=b"sh: not found in PATH, giving up"),
            "建容器并启动失败（退出码 127）",
        ),
        (FileNotFoundError(f"挂载源不存在：{HOST_PATH}"), "磁盘或文件错误（FileNotFoundError）"),
        (FileNotFoundError(errno.ENOENT, "No such file or directory", "docker"), "文件或命令不存在（ENOENT）"),
        (PermissionError(errno.EACCES, "Permission denied", HOST_PATH), "没有权限（EACCES）"),
        (RuntimeError(f"boom at {HOST_PATH}"), "未归类的错误（RuntimeError）"),
    ]
    for err, want in cases:
        assert launch_fault(err) == want
        assert "/" not in launch_fault(err)


def test_a_defect_mid_session_kills_the_cli_and_releases_the_lease(rig, monkeypatch):
    """会话线程里任何没预料到的异常（这里：续租时图服务的调用抛错）：杀掉 CLI，按失败释放租约，收掉令牌与端点。
    以前这会让线程死在线程池里、租约悬到过期，题目一直显示有会话在跑。"""
    import time

    lid = lease_bootstrap(rig.graph)
    rig.cfg.renew_s = 0.2
    rig.script([{"hang": 30}])
    real = rig.graph.submit

    def submit(token, pid, idem, ops):
        if ops and ops[0]["op"] == "renew":
            raise RuntimeError("图服务断了")
        return real(token, pid, idem, ops)

    monkeypatch.setattr(rig.graph, "submit", submit)
    t0 = time.monotonic()
    rec = rig.run(lid)
    assert time.monotonic() - t0 < 15  # 没等 CLI 自己挂完 30 秒
    lease = lease_of(rig, lid)
    assert rec.status == "failed(error)" and "RuntimeError: 图服务断了" in rec.release["why"]
    assert not lease["active"] and lease["outcome"] == "failed"
    assert all(t.revoked for t in rig.proxy._tasks.values()) and rig.endpoint._hosts == {}
    assert rig.runner.live == {}
    # 题目上不再有在途租约：司南的 /work 照常按规则再派（或转人），不必等租约过期
    assert not any(x["active"] for x in rig.graph.state["leases"].values() if x["problem_id"] == "p1")
