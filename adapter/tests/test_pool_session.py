"""多题并行的会话（焚决 26 QY6；h2.sinan@7、h3.base@7、h1.solo@10；钱池的子任务见体质修炼 015）。

假 CLI 走真的代理、真的工具端点、真的图服务；任务级环境是进程内替身。看的是：

- 领头的用 spawn 一次交几件：件名记成计划里的一项，每件一个不带份额的子任务，领头的预留不动；同名再交即深做；
- 交付闸：子任务在做（或等着派、钱池又分得出钱）时哪一种交付都不收；都回来了照收；
- 钱池的子任务会话：简报与处境说钱是从钱池分的、别碰别的件；工具面去掉交付、求助、再分、接续，多写回；
  写回认近义的状态，一句话超长截到内核收的长度。
"""

from __future__ import annotations

import pytest
from adapter_rig import par_arm, upstream  # noqa: F401  fixture
from test_continuous_session import ANSWER, rig, system_md  # noqa: F401
from test_solve import lease_solve
from test_subtask_session import SPAWN, WRITEBACK, init_tools, lease_sub
from test_task_env_session import ASK, DELIVER, EXEC, results

from paoding_graph.contract import spawns

CHECKPOINT = "mcp__paoding__checkpoint"
TWO = {
    "tool": SPAWN,
    "input": {"objects": [{"name": "甲", "brief": "把甲做出来"}, {"name": "乙", "brief": "把乙做出来"}]},
}


@pytest.fixture(autouse=True)
def _on_the_parallel_arm(par_arm):  # noqa: F811
    """多题并行开着的那条臂（存档原件）：仓库缺省功法不动。"""


def _finish(g, sp: str, key: str, *, state: str = "done", usd_milli: int = 300) -> None:
    """一个钱池的子任务跑完（司南领租约、会话写回、释放）：在领头的跑着时由钩子调。"""
    sub = lease_sub(g, sp, usd_milli=usd_milli, key=key)
    tok = f"tok-{sub}"
    g.tokens.issue({"kind": "adapter", "id": "ad1", "session": sub, "role": "solve"}, tok)
    item = next(x["item"] for x in spawns(g.state, "p1") if x["id"] == sp)
    body = {"items": [{"id": item, "state": state, "note": f"{key} 写回"}]}
    assert g.submit(tok, "p1", f"wb-{key}", [{"op": "plan", "body": body}])["ok"]
    assert g.submit(tok, "p1", f"rel-{key}", [{"op": "release", "body": {"lease": sub, "outcome": "done"}}])["ok"]


def test_the_lead_hands_objects_to_pooled_subtasks_and_waits_for_them_before_delivering(rig):
    g, r = rig
    lease = lease_solve(g)
    running: dict[str, str] = {}

    def start_one():
        sp = spawns(g.state, "p1")[0]["id"]
        running["sub"] = lease_sub(g, sp, usd_milli=300, key="first")

    def finish_all():
        sub = running["sub"]
        tok = f"tok-{sub}"
        g.tokens.issue({"kind": "adapter", "id": "ad1", "session": sub, "role": "solve"}, tok)
        body = {"items": [{"id": 1, "state": "done", "note": "甲是 42"}]}
        assert g.submit(tok, "p1", "wb-first", [{"op": "plan", "body": body}])["ok"]
        rel = {"lease": sub, "outcome": "done"}
        assert g.submit(tok, "p1", "rel-first", [{"op": "release", "body": rel}])["ok"]
        _finish(g, spawns(g.state, "p1")[1]["id"], "second", state="stuck")

    r.envs.hooks["start"] = start_one
    r.envs.hooks["finish"] = finish_all
    r.script(
        [
            TWO,
            {"tool": EXEC, "input": {"cmd": "echo start"}},
            ANSWER,  # 一件在做、一件等着派：不收
            {"tool": SPAWN, "input": {"objects": [{"name": "甲", "brief": "再做一次"}]}},  # 同名还在做：内核拒
            {"tool": SPAWN, "input": {"item": 1, "brief": "x", "usd": 0.5}},  # 照旧式：认成第 1 项（甲还在做，内核拒）
            {"tool": EXEC, "input": {"cmd": "echo finish"}},
            {"tool": SPAWN, "input": {}},
            ANSWER,  # 都回来了：收
        ]
    )
    rec = r.run(lease)
    handed, _, early, dup, old, finished, listing, delivered = results(rec)
    sps = spawns(g.state, "p1")
    assert [x["title"] for x in g.state["problems"]["p1"]["plan"]] == ["甲", "乙"]
    assert [sp["item"] for sp in sps] == [1, 2] and all("usd_milli" not in sp for sp in sps)
    keys = [str(e["idem_key"]) for e in g.events("p1") if e["kind"] == "spawn"]
    assert len(keys) == 2 and all(k.startswith("pool:") for k in keys)  # 存亡账签名 event:spawn:pool 数的就是这两件
    assert handed["ok"] and [h["name"] for h in handed["handed"]] == ["甲", "乙"]
    assert handed["subtasks"][0] == {
        "subtask": sps[0]["id"],
        "item": 1,
        "state": "pending",
        "usd": "钱池",
        "name": "甲",
    }
    assert g.state["leases"][lease]["reserve"]["usd_milli"] == 2000  # 领头的预留不动
    assert early["code"] == "not_final" and "1 个子任务在做、1 个等着派" in early["detail"]
    assert dup["ok"] is False and dup["refused"][0]["code"] == "conflict_leased"
    assert old["ok"] is False and old["refused"][0]["code"] == "conflict_leased" and "usd" in old["ignored"]
    done = {x["name"]: x for x in finished["subtasks_done"]}
    assert done["甲"]["detail"] == "「甲」的子任务写回了" and done["甲"]["note"] == "甲是 42"
    assert done["乙"]["plan_state"] == "stuck"
    assert [x["state"] for x in listing["subtasks"]] == ["done", "done"]
    assert delivered["ok"] and rec.release["outcome"] == "done"
    text = system_md(r, lease)
    assert "- 多题并行：题里互相独立的几件" in text and "同时开至多 4 个子任务" in text
    assert "多于 4 件也一次全交" in text  # 别把并行上限读成一次交几件（r11、r12 都只交了 4 件）
    assert "这一份只够安排与收尾" in text
    assert SPAWN in init_tools(rec)


def test_a_pooled_subtask_reads_its_own_brief_works_only_its_object_and_writes_back_leniently(rig):
    g, r = rig
    lead = lease_solve(g)
    r.script([TWO])
    r.run(lead)
    sp = spawns(g.state, "p1")[0]["id"]
    sub = lease_sub(g, sp, usd_milli=300, key="sub")
    r.script(
        [
            ANSWER,
            {"tool": ASK, "input": {"question": "要账号", "wait": True}},
            {"tool": WRITEBACK, "input": {"state": "maybe", "note": "x"}},
            {"tool": WRITEBACK, "input": {"state": "Solved", "note": "甲" * 300}},
        ]
    )
    rec = r.run(sub)
    deliver, ask, bad, wrote = results(rec)
    assert [deliver, ask] == [f"No such tool available: {t}" for t in (DELIVER, ASK)]
    assert bad["code"] == "schema_error"
    assert wrote["ok"] and "前 200 字" in wrote["cut"]
    item = g.state["problems"]["p1"]["plan"][0]
    assert (item["state"], len(item["note"])) == ("done", 200)
    tools = init_tools(rec)
    assert WRITEBACK in tools and EXEC in tools
    assert not {DELIVER, ASK, SPAWN, CHECKPOINT} & set(tools)
    text = system_md(r, sub)
    assert "交给你的是其中一件：只做这一件" in text and "{{" not in text
    assert f"你是子任务 {sp}：主循环把题里的一件交给你——甲" in text
    assert "系统从题的钱池里分给你 0.30 美元" in text
    assert "不要去开、重启、提交别的件的环境、实例与答案" in text
    assert "- 钱：系统从题的钱池里分给这个子任务 0.30 美元" in text
    assert "先写回" not in text  # 第一版没有 wrap_at
    assert "- plan：" not in text
