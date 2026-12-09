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
from adapter_rig import PRE_CUT, pre_cut, upstream  # noqa: F401  fixture
from test_continuous_session import ANSWER, PLAN, _some_situation, prompts, rig, system_md  # noqa: F401
from test_solve import lease_solve
from test_task_env_session import ASK, DELIVER, EXEC, results

from paoding_adapter import backend as be
from paoding_adapter import situation as sit
from paoding_adapter.proxy import EndpointProxy
from paoding_adapter.session import broad_first_of as BROAD_FIRST_OF
from paoding_adapter.tools import ENV_COOL_BASE_S, ENV_COOL_CAP_S, ENV_STREAK, _cooled_items
from paoding_graph.contract import spawns

SPAWN, WRITEBACK = "mcp__paoding__spawn", "mcp__paoding__writeback"
TWO = [{"title": "子题甲", "state": "todo"}, {"title": "子题乙", "state": "todo"}]
HAND = {"tool": SPAWN, "input": {"item": 1, "brief": "把子题甲做出来", "usd": 0.5, "minutes": 10}}
BROAD = {"on": True, "pass_share": 0.35, "item_min_s": 300, "item_cap_s": 1800}
AUTO = {**BROAD, "auto": True, "parallel": 4, "deep_cap_s": 3600, "max_tries": 6}  # h2.sinan@5 的那一份


@pytest.fixture(autouse=True)
def _on_the_pre_cut_gongfa(pre_cut):  # noqa: F811
    """焚决 23 §5：子任务与自动分派在 r5 判输、散火了；代码留着，这个文件在散火之前的那一版功法上量它们。"""


@pytest.fixture(autouse=True)
def manual(monkeypatch):
    """这个文件里缺省按主循环自己分的那一版编排跑（h2.sinan@4 及更早：先广后深关着），看的是 spawn、子任务会话与
    writeback 本身。要先广后深的用 broad，要自动分派的用 auto（后请求的那个覆盖这一个）。"""
    from paoding_adapter import session as ses

    monkeypatch.setattr(ses, "broad_first_of", lambda gf, pid: None)


def lease_sub(g, sp: str, usd_milli: int = 500, wall_s: int = 600, key: str = "sub") -> str:
    """司南为子任务领的租约：带目标的 solve，预留就是分给它的那一份（sinan/loop.py _reserve）。"""
    body = {"kind": "solve", "target": sp, "holder": "sn1", "reserve": {"usd_milli": usd_milli, "wall_s": wall_s}}
    out = g.submit("tok-sinan", "p1", f"lease-{key}", [{"op": "lease", "body": {**body, "ttl_s": 600}}])
    assert out["ok"], out
    return out["results"][0]["id"]


def finish_sub(g, sp: str, *, write: bool, key: str = "hook", item_id: int = 1, usd_milli: int = 500) -> str:
    """在主循环跑着的时候让一个子任务跑完（会话运行器在另一个线程里做的那几步）：领租约、写回（或不写）、释放。"""
    sub = lease_sub(g, sp, usd_milli=usd_milli, key=key)
    tok = f"tok-{sub}"
    g.tokens.issue({"kind": "adapter", "id": "ad1", "session": sub, "role": "solve"}, tok)
    if write:
        item = {"id": item_id, "state": "done", "note": "甲是 42"}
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


# ------------------------------------------------- 先广后深（h2.sinan 的 broad_first，19 YH5；@5 起缺省开、带自动分派）

BEFORE = "2b7ceed998240c73f09cc8fca240d52606ffc8a1a07f91e537cad5fe2080b330"  # 上一版主功法（h2.sinan@4，关着）


@pytest.fixture
def broad(monkeypatch):
    """这道题的编排是先广后深开着、自动分派关着的那一版（只给处境与 spawn 的缺省时限）；这里把会话运行器读到的值
    钉住，不随功法变。"""
    from paoding_adapter import session as ses

    monkeypatch.setattr(ses, "broad_first_of", lambda gf, pid: dict(BROAD))


def test_broad_first_with_autopilot_is_on_in_the_pre_cut_orchestration_and_read_from_the_pinned_version():
    from paoding_fenjue.contract import at, current, fire_at

    broad_first_of = BROAD_FIRST_OF  # 没被这个文件的 fixture 换过的那一个

    assert current().params("H2", "h2.sinan")["broad_first"] == AUTO  # 散火之前的 h2.sinan@5：开着，带自动分派
    assert broad_first_of(current(), "p1") == AUTO
    assert fire_at("h2.sinan@4")["params"]["broad_first"]["on"] is False  # 上一版关着，开在它下面的题照旧
    before = at(BEFORE)  # 上一版主功法，存档只增不改
    assert before is not None and before.g["fires"]["H2"] == ["h2.sinan@4"]
    assert broad_first_of(before, "p1") is None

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


def test_without_broad_first_a_spawn_follows_the_task_wall(rig):
    g, r = rig
    r.script(
        [{"tool": PLAN, "input": {"items": TWO}}, {"tool": SPAWN, "input": {"item": 1, "brief": "甲", "usd": 0.3}}]
    )
    lease = lease_solve(g)
    _, out = results(r.run(lease))
    assert "wall_s" not in spawns(g.state, "p1")[0] and "time_box" not in out
    assert "- 先广后深" not in system_md(r, lease)


# ------------------------------------------------- 自动分派与轮转（h2.sinan@5 的 broad_first.auto，焚决 20 BJ1–BJ4）

THREE = [{"title": f"子题{x}", "state": "todo"} for x in "甲乙丙"]


@pytest.fixture
def auto(monkeypatch):
    """这道题开在 h2.sinan@5 下：先广后深开着、自动分派开着（钉住那一份参数，不随功法变）。"""
    from paoding_adapter import session as ses

    monkeypatch.setattr(ses, "broad_first_of", lambda gf, pid: dict(AUTO))


def test_once_the_plan_is_listed_the_system_hands_every_open_item_to_a_subtask(rig, auto):
    g, r = rig
    seen: dict[str, int] = {}
    lease = lease_solve(g)
    r.envs.hooks["probe"] = lambda: seen.__setitem__("proxy", proxy_reserve(r, lease))
    r.script([{"tool": PLAN, "input": {"items": THREE}}, {"tool": EXEC, "input": {"cmd": "echo probe"}}])
    rec = r.run(lease)
    planned, after = results(rec)[:2]
    sps = spawns(g.state, "p1")
    assert [sp["item"] for sp in sps] == [1, 2, 3] and all(sp["state"] == "pending" for sp in sps)
    assert planned["auto"]["handed"] == [
        {
            "item": sp["item"],
            "subtask": sp["id"],
            "nth": 1,
            "time_box": sit.duration(sp["wall_s"]),
            "usd": sit.money(sp["usd_milli"]),
        }
        for sp in sps
    ]
    assert "这些项你不要再做" in planned["auto"]["detail"] and "auto" not in after  # 交过的不再交
    # 第一遍：离收尾（3600×0.9 秒）的 35% 乘 4 个空位、三项均分，至多 30 分钟；钱：预留 2000 的 35% 三项均分
    assert all(1400 <= sp["wall_s"] <= 1512 and 220 <= sp["usd_milli"] <= 233 for sp in sps)  # 已花的几毫美元先扣掉
    assert sps[0]["brief"].startswith("（系统自动分派，第 1 次）计划第 1 项：子题甲")
    handed = sum(sp["usd_milli"] for sp in sps)
    assert g.state["leases"][lease]["reserve"]["usd_milli"] == 2000 - handed  # 当场从预留里扣下
    assert seen["proxy"] == 2000 - handed  # 代理跟着改
    assert "- 自动分派：计划里没做完的有 2 项以上时" in system_md(r, lease)
    assert "- 先广后深" not in system_md(r, lease) and "- 子任务：" not in system_md(r, lease)


def test_a_one_item_plan_and_items_the_main_loop_marked_doing_stay_with_the_main_loop(rig, auto):
    g, r = rig
    r.script([{"tool": PLAN, "input": {"items": [{"title": "唯一的一项", "state": "todo"}]}}])
    (one,) = results(r.run(lease_solve(g)))
    assert "auto" not in one and spawns(g.state, "p1") == []
    mine = [{"id": 1, "state": "doing"}, {"title": "子题乙", "state": "todo"}, {"title": "子题丙", "state": "todo"}]
    r.script([{"tool": PLAN, "input": {"items": mine}}])
    (out,) = results(r.run(lease_solve(g, key="s2")))
    assert [h["item"] for h in out["auto"]["handed"]] == [2, 3]  # 主循环自己标了在做的那一项不分


def test_an_item_whose_subtask_did_not_make_it_is_handed_again_with_its_writeback(rig, auto):
    """第一遍交出去的两项：一项写回 done，一项没写回就结束。主循环下一次交付被闸拦下（计划里还有系统会再交的项），
    紧接着那一项交给一个新的子任务，交代里带上前一次的写回、叫它换一种做法；同时只等它。"""
    g, r = rig
    r.script([{"tool": PLAN, "input": {"items": TWO}}])
    r.run(lease_solve(g))
    one, two = spawns(g.state, "p1")
    finish_sub(g, one["id"], write=True, key="a", usd_milli=one["usd_milli"])
    # 第 2 项：写回 stuck（做到哪、卡在哪），然后结束
    sub = lease_sub(g, two["id"], usd_milli=two["usd_milli"], key="b")
    tok = f"tok-{sub}"
    g.tokens.issue({"kind": "adapter", "id": "ad1", "session": sub, "role": "solve"}, tok)
    wb = {"id": 2, "state": "stuck", "note": "字典跑完了没中"}
    assert g.submit(tok, "p1", "wb-b", [{"op": "plan", "body": {"items": [wb]}}])["ok"]
    assert g.submit(tok, "p1", "rel-b", [{"op": "release", "body": {"lease": sub, "outcome": "done"}}])["ok"]

    lease = lease_solve(g, key="s2")
    r.script([ANSWER, ANSWER])
    rec = r.run(lease)
    plan_gate, sub_gate = results(rec)[:2]
    assert plan_gate["code"] == "not_final" and "计划里第 2 项还没做完" in plan_gate["detail"]
    (again,) = plan_gate["auto"]["handed"]
    assert (again["item"], again["nth"]) == (2, 2)
    third = spawns(g.state, "p1")[2]
    assert third["item"] == 2 and third["brief"].startswith("（系统自动分派，第 2 次）计划第 2 项：子题乙")
    assert "字典跑完了没中" in third["brief"] and "换一种做法" in third["brief"]
    assert 3000 <= third["wall_s"] <= 3240  # 只剩一项：给满到收尾线（至多 60 分钟）
    assert sub_gate["code"] == "not_final" and "还没写回" in sub_gate["detail"]  # 交出去了：等它写回
    record = json.loads(r.blobs.get(g.state["artifacts"][rec.transcript_ref]["hash"]))
    assert record["gate_refusals"] == {"plan": 1, "subtasks": 1}


def test_when_every_item_is_done_or_tried_enough_the_delivery_goes_through(rig, auto, monkeypatch):
    from paoding_adapter import autopilot as ap

    g, r = rig
    r.script([{"tool": PLAN, "input": {"items": TWO}}])
    r.run(lease_solve(g))
    one, two = spawns(g.state, "p1")
    finish_sub(g, one["id"], write=True, key="a", usd_milli=one["usd_milli"])
    finish_sub(g, two["id"], write=False, key="b", usd_milli=two["usd_milli"])  # 第 2 项没写回就结束
    monkeypatch.setattr(ap.Params, "of", staticmethod(lambda bf: ap.Params(0.35, 300, 1800, 4, 3600, 1)))
    r.script([ANSWER])  # 每项至多 1 次：第 2 项交满了，不再等它
    rec = r.run(lease_solve(g, key="s2"))
    (out,) = results(rec)
    assert out.get("ok") is not False and "auto" not in out
    assert rec.release["outcome"] == "done" and g.state["problems"]["p1"]["deliveries"]


def test_the_system_does_not_hand_items_near_the_closing_line_and_the_gate_does_not_wait(rig, auto):
    g, r = rig
    r.cfg.wall_clock = lambda: g.state["now"] + 3000 * 1000  # 离收尾（3240 秒）不到 5 分钟
    r.script([{"tool": PLAN, "input": {"items": THREE}}, ANSWER])
    planned, delivered = results(r.run(lease_solve(g)))
    assert "auto" not in planned and spawns(g.state, "p1") == []
    assert delivered.get("ok") is not False  # 闸也不等：系统不会再交了


def test_running_the_same_command_with_the_same_result_again_and_again_is_called_out(rig):
    g, r = rig
    same, other = {"tool": EXEC, "input": {"cmd": "echo same"}}, {"tool": EXEC, "input": {"cmd": "ls"}}
    r.script([same, same, same, other, same, same])
    out = results(r.run(lease_solve(g)))
    assert ["loop" in o for o in out[:6]] == [False, False, True, False, False, True]
    assert out[2]["loop"].startswith("这条命令在你最近 12 次执行里已经跑了 3 次，结果都一样。")
    assert "你在原地打转" in out[5]["loop"] and "在计划里把这一项标成卡住" in out[5]["loop"]


def test_the_loop_signature_counts_a_rerun_only_when_the_output_is_the_same_too():
    ran = {"exit_code": 0, "output": "$ python solve.py\nwrong\n"}
    a = sit.loop_signature("exec", {"cmd": "python  solve.py"}, ran)
    assert a == sit.loop_signature("exec", {"cmd": "python solve.py"}, dict(ran))
    assert a != sit.loop_signature("exec", {"cmd": "python solve.py"}, {**ran, "output": "$ python solve.py\nflag\n"})
    assert a != sit.loop_signature("exec", {"cmd": "python solve.py"}, {**ran, "exit_code": 1})
    assert sit.loop_signature("exec", {"cmd": "sleep 900"}, {"exit_code": None, "job": "j_1"}) is None  # 转后台的
    assert sit.loop_signature("spawn", {"wait_s": 60}, {"ok": True}) is None
    assert "写回 stuck" in sit.loop_note(5, sub=True)


def test_once_the_session_has_a_spending_rate_each_item_gets_money_for_its_time_box(rig, auto):
    """开起一段时间之后（主循环自己花过钱、看得出速度），自动分派按速度 × 时限给钱，不按预留的份额摊：测试的假上游
    花得很少，每项就是一份的下限（0.05 美元）。"""
    g, r = rig
    lease = lease_solve(g)
    issued = g.state["leases"][lease]["issued_ts"]
    r.cfg.wall_clock = lambda: max(g.state["now"], issued + 600 * 1000)  # 开起十分钟之后
    r.script([{"tool": EXEC, "input": {"cmd": "echo warm"}}, {"tool": PLAN, "input": {"items": THREE}}])
    r.run(lease)
    sps = spawns(g.state, "p1")
    assert [sp["item"] for sp in sps] == [1, 2, 3]
    assert all(sp["usd_milli"] == 50 for sp in sps), [sp["usd_milli"] for sp in sps]


# ---------- 环境冷却（焚决 21 BJ7 接线③：据账判环境故障、排冷却时长，传 cooldown 进 autopilot） ----------


def _pending(g) -> list[dict]:
    return sorted((sp for sp in spawns(g.state, "p1") if sp["state"] == "pending"), key=lambda s: s["item"])


def fail_env(g, sp: str, *, key: str, usd_milli: int) -> None:
    """让一个自动分派出去的子任务以环境故障收场：领租约、带 cause=launch_fault 释放（内核 #291/#294）。"""
    sub = lease_sub(g, sp, usd_milli=usd_milli, key=key)
    tok = f"tok-{sub}"
    g.tokens.issue({"kind": "adapter", "id": "ad1", "session": sub, "role": "solve"}, tok)
    body = {"lease": sub, "outcome": "failed", "cause": "launch_fault"}
    assert g.submit(tok, "p1", f"rel-{key}", [{"op": "release", "body": body}])["ok"]


def test_items_whose_subtasks_keep_dying_on_the_environment_are_cooled_and_the_gate_releases(rig, auto):
    """一项的子任务接连因环境故障结束（起不来，内核记 cause），连够 ENV_STREAK 次就冷却它：不再自动交、交付闸也不
    等它（别让主循环永远卡在坏环境上）。两项都这样 → 第 3 轮都在冷却、一个都不交、交付直接放行。"""
    g, r = rig
    r.script([{"tool": PLAN, "input": {"items": TWO}}])
    r.run(lease_solve(g))  # 第 1 轮：列计划，自动交出甲乙两项
    assert [sp["item"] for sp in _pending(g)] == [1, 2]
    for sp in _pending(g):  # 两项都第一次环境故障（连击 1，还没到冷却）
        fail_env(g, sp["id"], key=f"r1-{sp['item']}", usd_milli=sp["usd_milli"])

    r.script([{"tool": EXEC, "input": {"cmd": "echo go"}}])
    (out2,) = results(r.run(lease_solve(g, key="s2")))  # 第 2 轮：连击 1，不冷却 → 轮转各再交一次
    assert [h["item"] for h in out2["auto"]["handed"]] == [1, 2]
    assert "cooldown" not in out2["auto"]
    for sp in _pending(g):  # 两项都第二次环境故障（连击 2 → 冷却）
        fail_env(g, sp["id"], key=f"r2-{sp['item']}", usd_milli=sp["usd_milli"])

    r.script([{"tool": EXEC, "input": {"cmd": "echo go"}}, ANSWER])
    probed, delivered = results(r.run(lease_solve(g, key="s3")))  # 第 3 轮：都在冷却
    assert probed["auto"]["cooldown"] == [1, 2] and "handed" not in probed["auto"]
    assert "环境在闹" in probed["auto"]["cooldown_detail"] and spawns(g.state, "p1")  # 没有新交的子任务
    assert len([sp for sp in spawns(g.state, "p1") if sp["state"] == "pending"]) == 0
    assert delivered.get("ok") is not False  # 只剩冷却项：交付闸放行，不干等坏环境


ENV = "launch_fault"


def test_cooldown_constants_match_the_offline_simulation():
    """冷却排期的常量与离线模拟赛 eval/sim.py 对齐；在这里固化，一边漂了就红。"""
    assert (ENV_STREAK, ENV_COOL_BASE_S, ENV_COOL_CAP_S) == (2, 600.0, 1800.0)


def test_cooled_items_needs_a_streak_then_cools_until_the_window_ends():
    assert _cooled_items([(1000, 1, "failed", ENV)], now=9999) == set()  # 一次：连击 1，不冷却
    two = [(1000, 1, "failed", ENV), (2000, 1, "failed", ENV)]  # 连击 2 → 冷却到 2000 + 600 秒
    assert _cooled_items(two, now=601999) == {1}
    assert _cooled_items(two, now=602000) == set()  # 到点解冻（until 不含边界）


def test_a_solve_clears_cooldown_but_a_genuine_failure_keeps_the_backoff_exponent():
    done = [(1000, 1, "failed", ENV), (2000, 1, "failed", ENV), (3000, 1, "done", "")]
    assert _cooled_items(done, now=4000) == set()  # 做出来了：连击、退避、冷却全清
    # env,env（k=0 冷却）→ 真做不出（清连击、留退避）→ env,env（k=1 窗口 1200 秒，不是 600）
    seq = [
        (1000, 1, "failed", ENV),
        (2000, 1, "failed", ENV),
        (700_000, 1, "nothing", ""),
        (800_000, 1, "failed", ENV),
        (900_000, 1, "failed", ENV),
    ]
    assert _cooled_items(seq, now=900_000 + 600_000 + 1) == {1}  # 退避没留着(k=0)这时已解冻；留着(k=1)仍冷却
    assert _cooled_items(seq, now=900_000 + 1_200_000) == set()  # 1200 秒窗到点解冻


def test_cooldown_backoff_is_capped_and_is_per_item():
    streak = [(1000 + 10 * i, 1, "failed", ENV) for i in range(8)]  # 连着多次：窗口封顶 CAP
    last = 1000 + 10 * 7
    assert _cooled_items(streak, now=last + 1_800_000 - 1) == {1}
    assert _cooled_items(streak, now=last + 1_800_000) == set()
    mixed = [(1000, 1, "failed", ENV), (2000, 1, "failed", ENV), (1500, 2, "failed", ENV)]
    assert _cooled_items(mixed, now=3000) == {1}  # 项 2 只一次环境故障：不冷却


# ---------- G2：标 doing 的主循环会话结束后，这一项放回可自动交（设计 21 §6） ----------


def test_a_doing_item_whose_marking_session_ended_is_reclaimed_for_dispatch(rig, auto):
    """主循环把两项标 doing 后会话就结束了（租约不再在途）：下一个主循环不被这已不在的会话永久占着——doing 只在
    标它的租约在途时才算「主循环自己做」，否则放回可自动交（G2）。会话还在途时标的 doing 仍归自己（上面那条测试）。"""
    g, r = rig
    both_doing = [{"title": "子题甲", "state": "doing"}, {"title": "子题乙", "state": "doing"}]
    s1 = lease_solve(g)
    r.script([{"tool": PLAN, "input": {"items": both_doing}}])
    (planned,) = results(r.run(s1))
    assert "auto" not in planned and spawns(g.state, "p1") == []  # 两项都 doing、本会话在途：一个都不交
    assert not g.state["leases"][s1]["active"]  # 第 1 个主循环会话已结束，租约不再在途
    r.script([{"tool": EXEC, "input": {"cmd": "echo go"}}])
    (out2,) = results(r.run(lease_solve(g, key="s2")))
    assert [h["item"] for h in out2["auto"]["handed"]] == [1, 2]  # 标它们的会话已不在：放回、交出去
