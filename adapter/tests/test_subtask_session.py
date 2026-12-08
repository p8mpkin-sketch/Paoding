"""做完模型的子任务：主循环的 spawn、子任务会话与 writeback（17 §8.5、二期 2d；体质修炼 011；功法 h3.base@5、
h1.solo@7；焚决 19 YH4）。

假 CLI 走真的代理、真的工具端点、真的图服务；任务级环境是进程内替身。看的是：

- 主循环把计划里的一项连同一份钱交给子任务：钱当场从这次会话的预留里扣下，代理跟着改；同一项不交两次；
- 有子任务还没写回时交付先不收（到收尾线除外）；子任务结束在下一次工具返回里告诉主循环一次；
- 子任务会话：提示词、简报里那一段、处境都是子任务的；工具面去掉交付、求助、再分，多一样写回；exec 缺省在
  /workspace/sub/<项>；写回那一项即结束，租约以 done 释放；没写回就结束的以 nothing 释放；
- 换届的主循环在简报里看到哪一项交给了子任务、还没写回。
"""

from __future__ import annotations

import dataclasses
import json
import re

import pytest
from adapter_rig import upstream  # noqa: F401  fixture
from test_continuous_session import ANSWER, PLAN, _some_situation, prompts, rig, system_md  # noqa: F401
from test_solve import lease_solve
from test_task_env_session import ASK, DELIVER, EXEC, results

from paoding_adapter import backend as be
from paoding_adapter import situation as sit
from paoding_adapter.proxy import EndpointProxy
from paoding_graph.contract import spawns

SPAWN, WRITEBACK = "mcp__paoding__spawn", "mcp__paoding__writeback"
TWO = [{"title": "子题甲", "state": "todo"}, {"title": "子题乙", "state": "todo"}]
HAND = {"tool": SPAWN, "input": {"item": 1, "brief": "把子题甲做出来", "usd": 0.5, "minutes": 10}}


def lease_sub(g, sp: str, usd_milli: int = 500, wall_s: int = 600, key: str = "sub") -> str:
    """司南为子任务领的租约：带目标的 solve，预留就是分给它的那一份（sinan/loop.py _reserve）。"""
    body = {"kind": "solve", "target": sp, "holder": "sn1", "reserve": {"usd_milli": usd_milli, "wall_s": wall_s}}
    out = g.submit("tok-sinan", "p1", f"lease-{key}", [{"op": "lease", "body": {**body, "ttl_s": 600}}])
    assert out["ok"], out
    return out["results"][0]["id"]


def finish_sub(g, sp: str, *, write: bool, key: str = "hook") -> str:
    """在主循环跑着的时候让一个子任务跑完（会话运行器在另一个线程里做的那几步）：领租约、写回（或不写）、释放。"""
    sub = lease_sub(g, sp, key=key)
    tok = f"tok-{sub}"
    g.tokens.issue({"kind": "adapter", "id": "ad1", "session": sub, "role": "solve"}, tok)
    if write:
        item = {"id": 1, "state": "done", "note": "甲是 42"}
        assert g.submit(tok, "p1", f"wb-{key}", [{"op": "plan", "body": {"items": [item]}}])["ok"]
    outcome = "done" if write else "nothing"
    assert g.submit(tok, "p1", f"rel-{key}", [{"op": "release", "body": {"lease": sub, "outcome": outcome}}])["ok"]
    return sub


def proxy_reserve(r, lease: str) -> int:
    (t,) = [t for t in r.proxy._tasks.values() if t.lease_id == lease and not t.revoked]
    return int(t.reserve_usd_milli)


def init_tools(rec) -> list[str]:
    return next(e for e in rec.events if e.get("subtype") == "init")["tools"]


# ---------------------------------------------------------------- 主循环：spawn


def test_the_main_loop_hands_an_item_to_a_subtask_and_cannot_deliver_before_it_writes_back(rig):
    g, r = rig
    seen: dict[str, int] = {}
    lease = lease_solve(g)
    r.envs.hooks["probe"] = lambda: seen.__setitem__("proxy", proxy_reserve(r, lease))
    r.script(
        [
            {"tool": PLAN, "input": {"items": TWO}},
            HAND,
            {"tool": EXEC, "input": {"cmd": "echo probe"}},
            {"tool": SPAWN, "input": {"item": 1, "brief": "再交一次", "usd": 0.5}},  # 同一项还没做完：内核拒
            {"tool": SPAWN, "input": {"item": 2, "brief": "太少", "usd": 0.01}},  # 不到 50 毫美元
            {"tool": SPAWN, "input": {"item": 2, "brief": "太多", "usd": 1.5}},  # 主循环自己没花的要留三分之一
            {"tool": SPAWN, "input": {"item": 2}},  # 缺 brief、usd
            {"tool": SPAWN, "input": {}},  # 看清单
            ANSWER,  # 子任务还没写回：交付先不收
        ]
    )
    rec = r.run(lease)
    _, ok, _, dup, small, big, bad, listing, refused, *_ = results(rec)
    (sp,) = spawns(g.state, "p1")
    assert ok["ok"] and ok["subtask"] == sp["id"]
    assert ok["detail"].startswith(f"第 1 项交给子任务 {sp['id']} 了")
    assert ok["subtasks"] == [{"subtask": sp["id"], "item": 1, "state": "pending", "usd": "0.50 美元"}]
    assert ok["left"].startswith("这次会话的预留还剩 1.")
    assert sp["brief"] == "把子题甲做出来" and sp["usd_milli"] == 500 and sp["wall_s"] == 600
    assert g.state["leases"][lease]["reserve"]["usd_milli"] == 1500  # 分出去的钱当场从预留里扣下
    assert seen["proxy"] == 1500  # 代理跟着改：之后的请求按新的预留放行
    assert dup["code"] == "conflict_leased" and small["code"] == "schema_error"
    assert big["code"] == "over_budget" and bad["code"] == "schema_error"
    assert listing == {"ok": True, "subtasks": ok["subtasks"]}
    assert refused["code"] == "not_final"
    assert f"子任务 {sp['id']}（第 1 项）还没写回" in refused["detail"]
    assert rec.release["outcome"] == "nothing" and not g.state["problems"]["p1"].get("deliveries")
    record = json.loads(r.blobs.get(g.state["artifacts"][rec.transcript_ref]["hash"]))
    assert record["gate_refusals"] == {"subtasks": 1}  # 交付闸按缘由计数（子任务没写回）


def test_the_main_loop_hears_once_when_a_subtask_writes_back_and_the_money_comes_back(rig):
    g, r = rig
    seen: dict[str, int] = {}
    lease = lease_solve(g)

    def sub_done():
        (sp,) = spawns(g.state, "p1")
        seen["before"] = proxy_reserve(r, lease)
        finish_sub(g, sp["id"], write=True)

    r.envs.hooks["finish"] = sub_done
    r.envs.hooks["check"] = lambda: seen.__setitem__("after", proxy_reserve(r, lease))
    r.script(
        [
            {"tool": PLAN, "input": {"items": TWO}},
            HAND,
            {"tool": EXEC, "input": {"cmd": "echo finish"}},
            {"tool": EXEC, "input": {"cmd": "echo check"}},
            ANSWER,
        ]
    )
    rec = r.run(lease)
    _, _, finished, again, delivered = results(rec)
    (sp,) = spawns(g.state, "p1")
    assert sp["state"] == "done"
    assert finished["subtasks_done"] == [
        {
            "subtask": sp["id"],
            "item": 1,
            "state": "done",
            "usd": "0.50 美元",
            "spent": "0.00 美元",
            "plan_state": "done",
            "note": "甲是 42",
            "detail": "第 1 项的子任务写回了",
        }
    ]
    assert "subtasks_done" not in again  # 只说一次
    assert (seen["before"], seen["after"]) == (1500, 2000)  # 子任务没花完的回到主循环，代理跟着改
    assert delivered["ok"] and rec.release["outcome"] == "done"  # 子任务都写回了：交付照收


def test_a_subtask_that_ends_without_writing_back_is_told_and_does_not_hold_the_delivery(rig):
    g, r = rig
    lease = lease_solve(g)
    r.envs.hooks["finish"] = lambda: finish_sub(g, spawns(g.state, "p1")[0]["id"], write=False)
    r.script([{"tool": PLAN, "input": {"items": TWO}}, HAND, {"tool": EXEC, "input": {"cmd": "echo finish"}}, ANSWER])
    rec = r.run(lease)
    _, _, finished, delivered = results(rec)
    (row,) = finished["subtasks_done"]
    assert row["state"] == "failed" and row["plan_state"] == "todo"  # 那一项此刻的状态：主循环据此决定再不再交
    assert row["detail"].startswith("第 1 项的子任务没写回就结束了")
    assert delivered["ok"] and rec.release["outcome"] == "done"


def test_waiting_for_subtasks_returns_when_one_finishes_or_the_time_is_up(rig):
    g, r = rig
    lease = lease_solve(g)
    r.envs.hooks["finish"] = lambda: finish_sub(g, spawns(g.state, "p1")[0]["id"], write=True)
    r.script(
        [
            {"tool": SPAWN, "input": {"wait_s": 1}},  # 没有子任务：当场回
            {"tool": PLAN, "input": {"items": TWO}},
            HAND,
            {"tool": SPAWN, "input": {"wait_s": 1}},  # 还没结束：等满 1 秒
            {"tool": EXEC, "input": {"cmd": "echo finish"}},
            {"tool": SPAWN, "input": {"wait_s": 0}},
            ANSWER,
        ]
    )
    rec = r.run(lease)
    none, _, _, waited, finished, zero, _ = results(rec)
    assert none == {"ok": True, "subtasks": [], "detail": "没有在做或等着派的子任务"}
    assert waited["detail"] == "等了 1 秒，还没有子任务结束" and waited["subtasks"][0]["state"] == "pending"
    assert finished["subtasks_done"][0]["state"] == "done"
    assert zero["code"] == "schema_error"


def test_the_closing_round_takes_the_delivery_even_with_a_subtask_still_pending(rig):
    """到收尾线（软线到了）：交付闸放行，在做的子任务随之被叫收尾（哮天犬），等着派的这一轮作废。"""
    g, r = rig
    lease = lease_solve(g)
    r.envs.hooks["soft"] = lambda: r.runner.soft_line(lease)
    r.script(
        [{"tool": PLAN, "input": {"items": TWO}}, HAND, {"tool": EXEC, "input": {"cmd": "echo soft"}}],
        resumes=[[ANSWER]],
    )
    rec = r.run(lease)
    assert prompts(r)[1] == be.SOLVE_CLOSING_BUDGET
    assert results(rec)[-1]["ok"] and rec.release["outcome"] == "done"
    assert spawns(g.state, "p1")[0]["state"] == "dropped"  # 交付了：没领到租约的子任务这一轮就过去了


def test_the_spawn_brief_is_masked_before_it_reaches_the_ledger(tmp_path, upstream):  # noqa: F811
    from test_continuous_session import HookEnvs
    from test_task_env_session import TOKEN, make

    g, r = make(tmp_path, upstream, f"用我的令牌 token: {TOKEN} 查一下我有几个仓库。")
    r.envs = HookEnvs(g, r.blobs)
    r.cfg.task_envs = r.envs
    try:
        hand = {"tool": SPAWN, "input": {"item": 1, "brief": f"用 {TOKEN} 列仓库", "usd": 0.5}}
        r.script([{"tool": PLAN, "input": {"items": TWO}}, hand])
        out = results(r.run(lease_solve(g)))[1]
        assert out["ok"] and "masked" in out
        assert TOKEN not in spawns(g.state, "p1")[0]["brief"]
    finally:
        r.close()


# ---------------------------------------------------------------- 子任务会话


def _handed(g, r) -> str:
    """主循环列两项计划、跑一条命令、把第 1 项交给子任务，然后没交付就结束（司南接着会为子任务领租约）。"""
    r.script([{"tool": PLAN, "input": {"items": TWO}}, {"tool": EXEC, "input": {"cmd": "echo main"}}, HAND])
    rec = r.run(lease_solve(g))
    assert rec.release["outcome"] == "nothing"
    return spawns(g.state, "p1")[0]["id"]


def test_a_subtask_session_works_its_item_in_its_own_dir_and_writes_back(rig):
    g, r = rig
    sp = _handed(g, r)
    ran = next(a for a in g.state["artifacts"] if a.startswith("a_"))  # 主循环那条命令的留档
    sub = lease_sub(g, sp)
    r.script(
        [
            {"tool": PLAN, "input": {"items": [{"id": 1, "state": "doing", "note": "在做"}]}},
            {"tool": PLAN, "input": {"items": [{"id": 2, "state": "doing"}]}},  # 别的项：内核拒
            {"tool": EXEC, "input": {"cmd": "echo sub"}},
            ANSWER,  # 子任务没有交付
            {"tool": ASK, "input": {"question": "要账号", "wait": True}},  # 也不直接问人
            {"tool": SPAWN, "input": {}},  # 也不再分
            {"tool": WRITEBACK, "input": {"state": "half", "note": "x"}},
            {"tool": WRITEBACK, "input": {"state": "done", "note": "甲是 42", "refs": [ran]}},
        ]
    )
    rec = r.run(sub)
    assert rec.rounds == 1  # 写回了就不再续接
    doing, other, _, deliver, ask, spawn, bad, wrote = results(rec)
    assert doing["ok"] and other["code"] == "forbidden_op"
    # 子任务的工具面里没有这三样：CLI 那一侧就调不到
    assert [deliver, ask, spawn] == [f"No such tool available: {t}" for t in (DELIVER, ASK, SPAWN)]
    assert bad["code"] == "schema_error" and wrote["ok"]
    tools = init_tools(rec)
    assert WRITEBACK in tools and PLAN in tools and EXEC in tools
    assert not {DELIVER, ASK, SPAWN} & set(tools)
    assert r.envs.calls[-1]["cmd"] == "echo sub" and r.envs.calls[-1]["cwd"] == "/workspace/sub/1"
    assert (r.runner._task_ws("p1") / "sub" / "1").is_dir()
    assert rec.release["outcome"] == "done"
    item = g.state["problems"]["p1"]["plan"][0]
    assert (item["state"], item["note"], item["refs"]) == ("done", "甲是 42", [ran])
    assert spawns(g.state, "p1")[0]["state"] == "done"
    rows = json.loads(r.blobs.get(g.state["artifacts"][rec.transcript_ref]["hash"]))
    assert (rows["subtask"], rows["written"]) == (sp, "done")


def test_the_subtask_reads_its_own_prompt_brief_and_situation(rig):
    g, r = rig
    sp = _handed(g, r)
    sub = lease_sub(g, sp)
    r.script([{"tool": WRITEBACK, "input": {"state": "stuck", "note": "缺账号"}}])
    rec = r.run(sub)
    assert rec.release["outcome"] == "done"
    text = system_md(r, sub)
    assert "你是一个智能体的子任务会话。主循环把一道题里的一项交给了你" in text
    assert "{{" not in text
    assert "- writeback：写回你那一项" in text and "- deliver：" not in text and "- spawn：" not in text
    assert f"你是子任务 {sp}：主循环把计划里的第 1 项交给你——子题甲" in text
    assert "主循环的交代：把子题甲做出来" in text
    assert "分给你 0.50 美元，给你 10 分钟。你的工作目录是 /workspace/sub/1。" in text
    assert "- 钱：主循环分给这个子任务 0.50 美元（就是这次会话的预留），用到 90% 时系统会叫你收尾写回。" in text
    assert "- 时间：给这个子任务 10 分钟，还剩 10 分钟" in text or "- 时间：给这个子任务 10 分钟，还剩 9 分钟" in text
    assert "你的工作目录是 /workspace/sub/1（exec 缺省在这里跑）" in text
    assert "- 交付：" not in text and "- 计划：" not in text  # 子任务不交付，不看整份计划的节奏
    assert "3. 对外的提交要有依据，先弄清对方的规矩。" in text  # h1.solo@8（19 YH6 补）
    assert "对方写明错交不扣分、也不限次数的，有了有依据的候选就交上去看判定" in text
    assert "就别再拿提交去试" not in text
    assert g.state["problems"]["p1"]["plan"][0]["state"] == "stuck"  # 卡住也是写回：主循环决定下一步


def test_a_subtask_that_stops_without_writing_back_is_carried_on_then_released_as_nothing(rig):
    g, r = rig
    sp = _handed(g, r)
    sub = lease_sub(g, sp)
    lv_soft = lambda: r.runner.soft_line(sub)  # noqa: E731
    r.envs.hooks["soft"] = lv_soft
    r.script([{"tool": EXEC, "input": {"cmd": "echo soft"}}], resumes=[[{"tool": EXEC, "input": {"cmd": "echo x"}}]])
    rec = r.run(sub)
    assert prompts(r)[1] == be.SUB_CLOSING  # 子任务的收尾词：用 writeback 写回
    assert rec.release["outcome"] == "nothing"
    assert spawns(g.state, "p1")[0]["state"] == "failed"


def test_the_next_main_loop_sees_which_items_are_with_subtasks(rig):
    g, r = rig
    sp = _handed(g, r)
    r.script([{"tool": SPAWN, "input": {}}])
    nxt = lease_solve(g, key="s2")
    r.run(nxt)
    text = system_md(r, nxt)
    assert f"- 第 1 项 [没开始] 子题甲（交给了子任务 {sp}，还没写回）" in text
    assert "- 第 2 项 [没开始] 子题乙\n" in text
    assert "- 子任务：计划里互相独立的项可以用 spawn 交给子任务" in text
    assert "有子任务还没写回时，到收尾线之前哪一种都先不收" in text
    assert "2. 计划里有几项互相独立、各自要花不少功夫" in text  # h1.solo@7 的那一步


# ---------------------------------------------------------------- 处境与代理（单元）


def _sub_situation(**kw) -> sit.Situation:
    x = dataclasses.replace(_some_situation(), reserve=500, usd_spent=1000, wall_used_s=600, **kw)
    x.sub_item, x.sub_title = 1, "子题甲"
    return x


def test_the_sub_situation_counts_its_own_time_box():
    x = _sub_situation()
    x.sub_wall_s, x.sub_used_s = 600, 120
    assert x.wall_left_s() == 480  # 子任务自己的比任务的早
    assert x.time_to_close_s() == 600 * 0.9 - 120
    lines = x.lines()
    assert lines[1].startswith("- 钱：主循环分给这个子任务 0.50 美元") and "整个任务还剩 4.00 美元" in lines[1]
    assert lines[2].startswith(
        "- 时间：给这个子任务 10 分钟，还剩 8 分钟；到 90% 时系统会叫你收尾写回。任务时限还剩 50 分钟"
    )
    x.sub_wall_s = None  # 没给时限：跟任务的时限走
    assert x.wall_left_s() == 3000 and x.lines()[2].startswith("- 时间：跟任务的时限走，任务时限还剩 50 分钟")


def test_the_sub_carry_on_words_say_write_back_not_deliver():
    x = _sub_situation()
    once = x.continue_prompt(0)
    assert once.startswith("你还没有写回第 1 项。") and "deliver" not in once and "ask_human" not in once
    idle = x.continue_prompt(sit.IDLE_ROUNDS)
    assert "三选一：接着做第 1 项" in idle and "writeback 标 stuck" in idle


def test_the_proxy_reserve_follows_the_lease(upstream):  # noqa: F811
    from adapter_rig import PRICES

    from paoding_adapter.proxy import PriceTable, ProxyConfig

    class NoGraph:
        def submit(self, *a, **kw):
            return {"ok": True, "results": [{"ok": True}]}

    px = EndpointProxy(ProxyConfig(upstream.url, "sk-fake", "tok-adapter"), PriceTable.load(PRICES), NoGraph())
    px.register_task("pdt-1", "l_1", "p1", 2000)
    px.resize("pdt-1", 1500)
    assert px.task("pdt-1").reserve_usd_milli == 1500
    px.revoke("pdt-1")
    px.resize("pdt-1", 9000)  # 撤销了的不动
    px.resize("pdt-nope", 9000)  # 不认识的不动
    assert px.task("pdt-1").reserve_usd_milli == 1500 and px.task("pdt-nope") is None


@pytest.mark.parametrize("sub", [False, True])
def test_the_overlay_adds_the_sub_layer_only_for_a_subtask(sub):
    from paoding_adapter.package import overlay
    from paoding_fenjue.contract import current

    form = current().form("solve", None)
    out = overlay(form, True, sub)
    assert out["ends_on"] == ("writeback" if sub else "deliver")
    assert out["prompt"]["files"] == (["solve-sub.md"] if sub else ["solve-continuous.md"])


# ---------------------------------------------------------------- 先广后深（h2.sinan 的 broad_first，19 YH5；@5 起缺省开）

BROAD = {"on": True, "pass_share": 0.35, "item_min_s": 300, "item_cap_s": 1800}


@pytest.fixture
def broad(monkeypatch):
    """这道题的编排是先广后深开着的那一版（h2.sinan@5 起缺省开）；这里把会话运行器读到的值钉住，不随功法变。"""
    from paoding_adapter import session as ses

    monkeypatch.setattr(ses, "broad_first_of", lambda gf, pid: dict(BROAD))


@pytest.fixture
def narrow(monkeypatch):
    """这道题开在先广后深关着的那一版编排下（h2.sinan@4 及更早）。"""
    from paoding_adapter import session as ses

    monkeypatch.setattr(ses, "broad_first_of", lambda gf, pid: None)


def test_broad_first_is_on_in_the_live_orchestration_and_read_from_the_pinned_version():
    from paoding_adapter.session import broad_first_of
    from paoding_fenjue.contract import at, current, fire_at

    assert current().params("H2", "h2.sinan")["broad_first"] == BROAD  # h2.sinan@5：缺省开
    assert broad_first_of(current(), "p1") == BROAD
    assert fire_at("h2.sinan@4")["params"]["broad_first"]["on"] is False  # 上一版关着，开在它下面的题照旧
    old = [dg for dg in _archived_gongfas() if "h2.sinan@4" in (at(dg).g["fires"].get("H2") or [])]
    assert old and broad_first_of(at(old[-1]), "p1") is None

    class Pinned:
        def __init__(self, p):
            self.p = p

        def params(self, slot, fid=None, pid=None):
            if self.p is None:
                raise KeyError("H2 上没有火 h2.sinan")
            return self.p

    assert broad_first_of(Pinned({"broad_first": BROAD}), "p1") == BROAD
    assert broad_first_of(Pinned({}), "p1") is None  # 开在没有这一项的旧版本下
    assert broad_first_of(Pinned(None), "p1") is None  # H2 上不是 h2.sinan


def _archived_gongfas() -> list[str]:
    from pathlib import Path

    import paoding_fenjue

    return sorted(p.stem for p in (Path(paoding_fenjue.__file__).parent / "archive" / "gongfa").glob("*.json"))


def test_first_pass_splits_the_time_to_close_and_the_unspent_reserve():
    x = dataclasses.replace(_some_situation(), reserve=2000, broad_first=dict(BROAD))
    # 离收尾 3600×0.9 = 3240 秒；35% 是 1134 秒，两项各 567 秒；钱 2000×35% 两项各 350
    assert x.first_pass(2) == (567, 350)
    assert x.first_pass(10)[0] == 300  # 至少 5 分钟
    assert dataclasses.replace(x, wall_cap_s=40000).first_pass(1)[0] == 1800  # 至多 30 分钟
    assert dataclasses.replace(x, wall_used_s=3200).first_pass(1) is None  # 离收尾不到一分钟：不给时限
    assert x.first_pass(0) is None and dataclasses.replace(x, broad_first=None).first_pass(2) is None


def test_the_situation_says_how_the_first_pass_is_split(rig, broad):
    g, r = rig
    r.script([{"tool": PLAN, "input": {"items": TWO}}])
    first = lease_solve(g)
    r.run(first)
    assert "- 先广后深：列好计划后先走一遍：每一项没开始的各交给一个子任务" in system_md(r, first)
    r.script([{"tool": SPAWN, "input": {}}])
    nxt = lease_solve(g, key="s2")
    r.run(nxt)
    text = system_md(r, nxt)
    m = re.search(
        r"- 先广后深：计划里还有 2 项没开始、也没交出去。先走一遍：每项交给一个子任务，各给约 (\d+) 分钟、", text
    )
    assert m and 8 <= int(m[1]) <= 9, text  # 离收尾不到 54 分钟的 35% 两项均分
    assert "spawn 不给 minutes 时，系统就按这一份给时限。" in text


def test_spawn_without_minutes_gets_the_first_pass_time_box(rig, broad):
    g, r = rig
    r.script(
        [
            {"tool": PLAN, "input": {"items": TWO}},
            {"tool": SPAWN, "input": {"item": 1, "brief": "把子题甲做出来", "usd": 0.3}},
            {"tool": SPAWN, "input": {"item": 2, "brief": "把子题乙做出来", "usd": 0.3, "minutes": 20}},
        ]
    )
    _, boxed, given = results(r.run(lease_solve(g)))
    one, two = spawns(g.state, "p1")
    assert 500 <= one["wall_s"] <= 570  # 两项（正要交的算在里面）均分离收尾的 35%
    assert boxed["time_box"].startswith("没给 minutes：按先广后深第一遍每项的那一份，给了 ")
    assert two["wall_s"] == 1200 and "time_box" not in given  # 给了 minutes 照给的


def test_without_broad_first_a_spawn_follows_the_task_wall(rig, narrow):
    g, r = rig
    r.script(
        [{"tool": PLAN, "input": {"items": TWO}}, {"tool": SPAWN, "input": {"item": 1, "brief": "甲", "usd": 0.3}}]
    )
    lease = lease_solve(g)
    _, out = results(r.run(lease))
    assert "wall_s" not in spawns(g.state, "p1")[0] and "time_box" not in out
    assert "- 先广后深" not in system_md(r, lease)
