"""多题并行第二版的会话（焚决 27 第 7 节；h2.sinan@8 的 parallel.probe、wrap_at；钱池的子任务见体质修炼 015）。

r11 里第一版输在三处（27 第 7 节）：领头的照着旧的 spawn 说明交件，五次格式错；等子任务等太久，撞上模型那头工具调用
的时限；一个子任务花到收尾线、收尾那一轮又被钱截断，做到哪一句没留下。这里看第二版：

- 领头的处境说一次全交、头一轮探路小份、有进展的同名再交才给大份；
- 照旧式交一件（name 或计划编号加 brief）认成那一件，usd、minutes 不收也不拒、说一句；等子任务至多 4 分钟，多给的
  按 4 分钟等、说一句；
- 钱池的子任务花到这一份的 wrap_at：工具返回里叫它先写回；还没写回，隔几次调用再说一次；
- 钱池的子任务没有 checkpoint：上下文过了接续的软线，不再叫它“用 checkpoint 记一笔”（r11 里说了几次，它没有这个
  工具，一笔也记不了）。
"""

from __future__ import annotations

import pytest
from adapter_rig import par2_arm, upstream  # noqa: F401  fixture
from test_carry import _rigged, _told
from test_carry import run as cmd
from test_continuous_session import ANSWER, rig, system_md  # noqa: F401
from test_pool_session import TWO, _finish
from test_solve import lease_solve
from test_subtask_session import SPAWN, WRITEBACK, lease_sub
from test_task_env_session import EXEC, results

from paoding_adapter import tools as tl
from paoding_graph.contract import spawns


@pytest.fixture(autouse=True)
def _on_the_second_parallel_arm(par2_arm):  # noqa: F811
    """多题并行第二版那条臂（存档原件）：仓库缺省功法不动。"""


def test_the_lead_hands_old_style_leniently_and_waits_at_most_four_minutes(rig):
    g, r = rig
    lease = lease_solve(g)

    def finish(n: int):
        def go():
            for i, sp in enumerate(spawns(g.state, "p1")[n:]):
                _finish(g, sp["id"], f"f{n}-{i}", state="done" if i == 0 else "stuck")

        return go

    r.envs.hooks["finish-0"] = finish(0)
    r.envs.hooks["finish-2"] = finish(2)
    r.script(
        [
            {"tool": SPAWN, "input": {"item": 1, "brief": "x", "usd": 0.5}},  # 计划里还没有第 1 项：认不出是哪一件
            {"tool": SPAWN, "input": {"name": "甲", "brief": "把甲做出来", "usd": 0.5, "minutes": 10}},
            {"tool": SPAWN, "input": {"objects": [{"name": "乙", "brief": "把乙做出来", "usd": 0.2}]}},
            {"tool": EXEC, "input": {"cmd": "echo finish-0"}},
            {"tool": SPAWN, "input": {"item": 2, "brief": "乙再做一次：上次做到第二步"}},  # 计划编号：认成乙，深做
            {"tool": EXEC, "input": {"cmd": "echo finish-2"}},
            {"tool": SPAWN, "input": {"wait_s": 600}},
            ANSWER,
        ]
    )
    rec = r.run(lease)
    unknown, one, objs, _, deep, _, waited, delivered = results(rec)
    assert unknown["code"] == "schema_error" and "name 是一行" in unknown["detail"]
    assert one["ok"] and [h["name"] for h in one["handed"]] == ["甲"] and "usd、minutes 不用给" in one["ignored"]
    assert objs["ok"] and [h["name"] for h in objs["handed"]] == ["乙"] and "ignored" in objs
    assert deep["ok"] and [h["name"] for h in deep["handed"]] == ["乙"] and "ignored" not in deep
    assert [sp["item"] for sp in spawns(g.state, "p1")] == [1, 2, 2]
    assert all("usd_milli" not in sp for sp in spawns(g.state, "p1"))
    assert (
        waited["ok"] and waited["wait_note"] == f"wait_s 至多 {tl.POOL_WAIT_MAX} 秒，这次按 {tl.POOL_WAIT_MAX} 秒等了"
    )
    assert delivered["ok"], delivered
    text = system_md(r, lease)
    assert "开头就用 spawn 一次全交出去" in text and "多于 4 件也一次全交" in text
    assert "头一轮每件只分一小份钱（至多 0.12 美元）" in text and "系统再分一大份（至多 0.30 美元）" in text
    assert "一次至多 4 分钟" in text


def test_a_pooled_subtask_is_told_to_write_back_once_it_has_used_most_of_its_share(rig):
    g, r = rig
    lead = lease_solve(g)
    r.script([TWO])
    r.run(lead)
    sp = spawns(g.state, "p1")[0]["id"]
    sub = lease_sub(g, sp, usd_milli=300, key="sub")
    g.tokens.issue({"kind": "adapter", "id": "ad1"}, "tok-ad")
    cost = {"task_id": sub, "source": "proxy", "usd_milli": 230, "price_table": "t"}
    r.envs.hooks["spend"] = lambda: g.submit("tok-ad", "p1", "spend", [{"op": "cost", "body": cost}])
    r.script(
        [
            {"tool": EXEC, "input": {"cmd": "echo before"}},
            {"tool": EXEC, "input": {"cmd": "echo spend"}},
            *[{"tool": EXEC, "input": {"cmd": f"echo {i}"}} for i in range(tl.POOL_WRAP_EVERY - 1)],
            {"tool": EXEC, "input": {"cmd": "echo again"}},
            {"tool": WRITEBACK, "input": {"state": "stuck", "note": "做到第二步，下一步试第三条路"}},
        ]
    )
    rec = r.run(sub)
    before, spent, *quiet, again, wrote = results(rec)
    assert "wrap_up" not in before
    assert "现在就用 writeback 写回" in spent["wrap_up"]
    assert not any("wrap_up" in q for q in quiet)  # 说过了：隔几次调用再说
    assert "现在就用 writeback 写回" in again["wrap_up"]
    assert wrote["ok"] and "wrap_up" not in wrote
    text = system_md(r, sub)
    assert "用到 75% 时系统会叫你先写回（做到哪写到哪），用到 90% 时系统会叫你收尾写回" in text


def test_only_the_lead_of_a_parallel_task_gets_the_pooled_spawn_schema():
    plain = {t["name"]: t for t in tl.tool_schemas(("exec", "spawn"), ("exec", "spawn"), task_env=True)}
    pooled = {t["name"]: t for t in tl.tool_schemas(("exec", "spawn"), ("exec", "spawn"), task_env=True, pooled=True)}
    assert plain["exec"] == pooled["exec"]
    old = plain["spawn"]["inputSchema"]["properties"]
    new = pooled["spawn"]["inputSchema"]["properties"]
    assert {"item", "usd", "minutes"} <= set(old) and "objects" not in old
    assert set(new) == {"objects", "wait_s"} and new["wait_s"]["maximum"] == tl.POOL_WAIT_MAX
    assert new["objects"]["items"]["required"] == ["name", "brief"]
    assert "钱不用给" in pooled["spawn"]["description"]
    assert tl.tool_schemas(("exec",), ("exec",), pooled=True) == tl.tool_schemas(("exec",), ("exec",))


@pytest.fixture
def carry_rig(par2_arm, tmp_path, upstream, monkeypatch):  # noqa: F811
    """接续开着（臂里有 h4.carry@5）、接了运行流水的那种：看得到上下文多大，三条线都在。"""
    yield from _rigged(tmp_path, upstream, monkeypatch, view=False)


def test_a_pooled_subtask_without_checkpoint_is_not_told_to_take_a_note_past_the_soft_line(carry_rig, tmp_path):
    g, r = carry_rig
    lead = lease_solve(g)
    r.script([TWO])
    r.run(lead)
    sp = spawns(g.state, "p1")[0]["id"]
    sub = lease_sub(g, sp, usd_milli=300, key="sub")
    r.script([cmd("echo seen"), cmd("echo soft"), cmd("echo after"), cmd("echo again"), WRITEBACK_STUCK])
    rec = r.run(sub)
    outs = results(rec)
    assert outs[-1]["ok"]
    assert not any(isinstance(o, dict) and "context" in o for o in outs)  # 软线过了（7 万），没有那句
    assert _told(tmp_path) == []


WRITEBACK_STUCK = {"tool": WRITEBACK, "input": {"state": "stuck", "note": "做到第二步"}}


def _cut(g, sp: str, key: str, *, spent: int, reserve: int = 120) -> None:
    """一个钱池的子任务头一轮把那一份花到 spent、没写回就结束（司南领租约、代理记花费、哮天犬终止后释放）。"""
    sub = lease_sub(g, sp, usd_milli=reserve, key=key)
    g.tokens.issue({"kind": "adapter", "id": "ad1"}, "tok-ad")
    cost = {"task_id": sub, "source": "proxy", "usd_milli": spent, "price_table": "t"}
    assert g.submit("tok-ad", "p1", f"cost-{key}", [{"op": "cost", "body": cost}])["ok"]
    tok = f"tok-{sub}"
    g.tokens.issue({"kind": "adapter", "id": "ad1", "session": sub, "role": "solve"}, tok)
    rel = {"lease": sub, "outcome": "nothing"}
    assert g.submit(tok, "p1", f"rel-{key}", [{"op": "release", "body": rel}])["ok"]


def test_a_first_round_subtask_cut_off_by_its_share_is_handed_again_once_by_the_system(rig):
    """r13：头一轮的子任务把那一份钱用完被截断（没写回、也没说卡住），系统替领头的同名再交一次深做；写回 stuck 的、
    没花完就结束的不替它交；再交过的不再交。"""
    g, r = rig
    lead = lease_solve(g)
    three = {
        "tool": SPAWN,
        "input": {
            "objects": [
                {"name": "甲", "brief": "把甲做出来"},
                {"name": "乙", "brief": "把乙做出来"},
                {"name": "丙", "brief": "把丙做出来"},
            ]
        },
    }

    def cut():
        a, b, c = spawns(g.state, "p1")[:3]
        _cut(g, a["id"], "a", spent=117)  # 花完被截断：再交
        _cut(g, b["id"], "b", spent=40)  # 没花完就结束（出错、被停）：不替它交
        _finish(g, c["id"], "c", state="stuck", usd_milli=120)  # 自己说卡住：不替它交

    r.envs.hooks["cut"] = cut
    r.script([three, {"tool": EXEC, "input": {"cmd": "echo cut"}}, {"tool": EXEC, "input": {"cmd": "echo next"}}])
    rec = r.run(lead)
    handed, at_cut, after, *_ = results(rec)
    assert handed["ok"] and "rehanded" not in at_cut  # 钩子在这次命令里跑：调用开始时还没有被截断的
    assert [x["name"] for x in after["rehanded"]] == ["甲"] and "你不用再交它" in after["rehand_note"]
    sps = spawns(g.state, "p1")
    assert [sp["item"] for sp in sps] == [1, 2, 3, 1]
    again = sps[3]
    assert again["brief"].startswith(tl.REHAND_NOTE) and again["brief"].endswith("把甲做出来")
    assert "usd_milli" not in again and again["state"] == "pending"  # 钱池的深做：派时从钱池里分
    # 再起一个领头的：已经再交过的不再交
    r.script([{"tool": EXEC, "input": {"cmd": "echo later"}}, ANSWER])
    later, _ = results(r.run(lease_solve(g)))
    assert "rehanded" not in later and len(spawns(g.state, "p1")) == 4
