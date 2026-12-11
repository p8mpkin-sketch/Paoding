"""接续：各记各的账（焚决 24 第 5.8 节；h4.carry@6 的 per_worker，子任务的 checkpoint 在 h3.base@8 里还回来）。

账原先只按题取。多题并行（焚决 26 QY6）里主循环和各件的子任务是同一个题号、同时在干活：子任务开局拿到的接续是
主循环跑过的命令，换窗之后“最近的操作”是几个会话混在一起的尾部，笔记要是也给它，会串到别人的事项上（r11 里
三个子任务过了硬线，换的都是这样的窗）。开着之后一方只看自己的：一条命令是哪条租约跑的，从登记它的那条事件的
幂等键读；一方是计划里的一项（同一项再交出去，新的子任务接着那一项的账），不带目标的租约是主循环那一方。

前半是纯函数；后半走真的代理、真的工具端点、真的图服务与假 CLI（test_carry 那一套），功法是多题并行的那条臂。
"""

from __future__ import annotations

import json

import pytest
from adapter_rig import PAR2_ARM, SIDES_ARM, par_arm, sides_arm, upstream  # noqa: F401  fixture
from test_carry import (
    SMALL,
    CarryView,
    P,
    _blob,
    _carry_rows,
    _exec,
    _note,
    _rigged,
    _told,
    note,
    run,
    windows,
)
from test_continuous_session import ANSWER, prompts
from test_solve import lease_solve
from test_subtask_session import SPAWN, WRITEBACK, init_tools, lease_sub
from test_task_env_session import results

from paoding_adapter import carry as cy
from paoding_adapter import package as pk
from paoding_adapter import session as se
from paoding_adapter import tools as tl
from paoding_fenjue.contract import at, current, fire_at
from paoding_graph.contract import spawns

CHECKPOINT = "mcp__paoding__checkpoint"
SHOW = "mcp__paoding__show"
TWO = {
    "tool": SPAWN,
    "input": {"objects": [{"name": "甲", "brief": "把甲做出来"}, {"name": "乙", "brief": "把乙做出来"}]},
}
DONE = {"tool": WRITEBACK, "input": {"state": "done", "note": "做完了"}}
PW = {**P, "per_worker": True}


# ---------------------------------------------------------------- 纯函数：谁跑的、哪一方、怎么筛


def _ev(seq, key, kind="register_artifact"):
    return {"seq": seq, "kind": kind, "idem_key": key}


def test_who_ran_a_command_is_read_from_the_key_it_was_registered_under():
    """exec 调用的幂等键只在一处定写法；登记事件带着它（图服务在后面加 #序号），读回来就是租约。别的键不认。"""
    key = cy.exec_key("l_7", "ab12cd34", 3)
    assert key == "exec:l_7:ab12cd34:3"
    evs = [
        _ev(11, f"{key}#0"),
        _ev(12, "note:l_7:ab12cd34:4#0"),  # 笔记：不是执行留档
        _ev(13, "deliver-env:p1#0"),  # 系统自己跑的那一条：键不是这个写法
        _ev(14, f"{cy.exec_key('l_9', 'ffff0000', 1)}#0"),
        _ev(15, f"{cy.exec_key('l_9', 'ffff0000', 2)}#0", kind="plan"),  # 不是登记留档的事件
        _ev(16, "exec::x:1#0"),  # 没有租约
    ]
    assert cy.ran_by(evs) == {"a_11": "l_7", "a_14": "l_9"}
    table = {"a_1": "l_1"}
    assert cy.ran_by(evs[:1], table) is table and table == {"a_1": "l_1", "a_11": "l_7"}  # 接着往一张表里记


def _state(**arts):
    """一道题：主循环的租约 l_1（复核 l_5 也不带目标），计划第 1、2 项各交给过子任务（第 1 项交了两回）。"""
    leases = {
        "l_1": {"problem_id": "p1", "kind": "solve"},
        "l_2": {"problem_id": "p1", "kind": "solve", "target": "s_1"},
        "l_3": {"problem_id": "p1", "kind": "solve", "target": "s_2"},
        "l_4": {"problem_id": "p1", "kind": "solve", "target": "s_3"},
        "l_5": {"problem_id": "p1", "kind": "review"},
        "l_6": {"problem_id": "p2", "kind": "solve", "target": "s_1"},  # 别的题上同名的子任务：不算
    }
    sp = [{"id": "s_1", "item": 1}, {"id": "s_2", "item": 2}, {"id": "s_3", "item": 1}]
    return {
        "leases": leases,
        "problems": {"p1": {"spawns": sp, "scope": []}, "p2": {"spawns": [], "scope": []}},
        "artifacts": arts,
        "scope_requests": {},
    }


def test_a_side_is_a_plan_item_and_a_lease_without_a_target_is_the_lead():
    """一方按项不按子任务编号：同一项交出去两回，两条租约是同一方。不带目标的（主循环、复核）与认不得的是主循环。"""
    st = _state()
    assert cy.sides(st, "p1") == {"l_2": "1", "l_3": "2", "l_4": "1"}
    m = cy.Mine("1", {}, cy.sides(st, "p1"))
    assert [m.of(x) for x in ("l_1", "l_2", "l_3", "l_4", "l_5", "l_nope", None)] == ["", "1", "2", "1", "", "", ""]


def _by(aid_lease: dict[str, str], side: str, st=None) -> cy.Mine:
    return cy.Mine(side, aid_lease, cy.sides(st or _state(), "p1"))


def test_each_side_sees_only_its_own_commands_and_notes():
    """活动清单与进度账按一方筛：命令看是哪条租约跑的，笔记看是哪个会话登记的。归不了的命令算主循环的。
    不给筛子就是整道题的（原来的样子）。"""
    arts = {
        "a_1": _exec("p1", "lead one"),
        "a_2": _exec("p1", "first sub on item 1"),
        "a_3": _exec("p1", "sub on item 2"),
        "a_4": {**_note("p1"), "hash": "h4", "producer": {"actor": "ad1", "session": "l_2"}},
        "a_5": _exec("p1", "second sub on item 1"),
        "a_6": {**_note("p1"), "hash": "h6", "producer": {"actor": "ad1", "session": "l_1"}},
        "a_7": _exec("p1", "nobody knows who"),
        "a_8": _exec("p2", "another problem"),
    }
    ran = {"a_1": "l_1", "a_2": "l_2", "a_3": "l_3", "a_5": "l_4", "a_8": "l_6"}
    ids = lambda rows: [r["id"] for r in rows]  # noqa: E731
    assert ids(cy.activity(arts, "p1")) == ["a_1", "a_2", "a_3", "a_4", "a_5", "a_6", "a_7"]
    assert ids(cy.activity(arts, "p1", mine=_by(ran, "1"))) == ["a_2", "a_4", "a_5"]
    assert ids(cy.activity(arts, "p1", mine=_by(ran, "2"))) == ["a_3"]
    assert ids(cy.activity(arts, "p1", mine=_by(ran, cy.LEAD))) == ["a_1", "a_6", "a_7"]
    read = lambda h: json.dumps({"v": 2, "item": "x"}).encode()  # noqa: E731
    assert ids(cy.notes_of(arts, "p1", read)) == ["a_4", "a_6"]
    assert ids(cy.notes_of(arts, "p1", read, _by(ran, "1"))) == ["a_4"]
    assert ids(cy.notes_of(arts, "p1", read, _by(ran, "2"))) == []
    assert ids(cy.notes_of(arts, "p1", read, _by(ran, cy.LEAD))) == ["a_6"]
    assert [cy.not_mine(arts, "p1", m) for m in (None, _by(ran, "1"), _by(ran, "2"), _by(ran, cy.LEAD))] == [0, 3, 4, 3]


def test_an_access_request_marks_only_the_commands_of_the_side_that_asked():
    """扩权申请落在它之后的第一条命令上，说明手上是哪个对象：各记各的账时只拿这一方提的申请来对位，别人申请的
    不会把这一方的命令标成别人的对象。哪些目标算运行中申请来的仍按整道题看。"""
    arts = {"a_1": _exec("p1", "lead"), "a_3": _exec("p1", "sub"), "a_5": _exec("p1", "sub again")}
    for a in arts.values():
        a["exec"]["touched"] = []
    st = _state(**arts)
    st["scope_requests"] = {
        "r_2": {
            "id": "r_2",
            "problem_id": "p1",
            "seq": 2,
            "session": "l_1",
            "rules": [{"resource": "net", "pattern": "a.example:80"}],
        },
        "r_4": {
            "id": "r_4",
            "problem_id": "p1",
            "seq": 4,
            "session": "l_2",
            "rules": [{"resource": "net", "pattern": "b.example:80"}],
        },
    }
    ran = {"a_1": "l_1", "a_3": "l_2", "a_5": "l_2"}
    whole = cy.ledger_rows(st, "p1", str, P)
    assert [r.get("focus") for r in whole] == [None, "a.example:80", "b.example:80"]
    sub = cy.ledger_rows(st, "p1", str, P, _by(ran, "1", st))
    assert [(r["id"], r.get("focus")) for r in sub] == [("a_3", None), ("a_5", "b.example:80")]
    lead = cy.ledger_rows(st, "p1", str, P, _by(ran, cy.LEAD, st))
    assert [(r["id"], r.get("focus")) for r in lead] == [("a_1", None)]


def test_the_new_window_is_told_how_many_commands_were_someone_elses_and_nothing_more():
    """别的会话跑过的命令不列，只说个数；没有别人的（或不分）时这一节与原来逐字节相同。"""
    rows = cy.activity({"a_1": _exec("p1", "mine")}, "p1")
    kw = dict(kind="hard", n=1, notes=[], rows=rows, jobs=[], workspace={"entries": []}, recent=[], p=PW)
    carried, text = cy.project(**kw)
    same, again = cy.project(**kw, not_mine=0)
    assert (carried, text) == (same, again) and "not_mine" not in carried and "别的会话" not in text
    told, said = cy.project(**kw, not_mine=7)
    assert told == {**carried, "not_mine": 7, "chars": len(said)}
    line = "这道题上还有别的会话在干活（主循环与各件的子任务各记各的账），它们跑过的 7 次命令不在下面。"
    assert said == text.replace("下面只有系统记下的操作。\n", f"下面只有系统记下的操作。{line}\n")


# ---------------------------------------------------------------- 会话：多题并行的臂上，主循环与两个子任务


class SidesView(CarryView):
    """多题并行那条臂的功法上：H4 的接续打开（参数可改，缺省带 per_worker），H3 用那条臂自己的 h3.base@7；
    sub_notes 为真时把 checkpoint 还给子任务（h3.base@8 就是这一处）。别的都交给那条臂。"""

    def __init__(self, base, sub_notes=True, **over):
        super().__init__(base, h3=False, **{"per_worker": True, **over})
        self.h3 = dict(base.params("H3", "h3.base"))
        if sub_notes:
            cut = self.h3["sub"]
            self.h3["sub"] = {**cut, "drop": [t for t in cut["drop"] if t != "checkpoint"]}


def _with(view, tmp_path, upstream, monkeypatch):  # noqa: F811
    gen = _rigged(tmp_path, upstream, monkeypatch, view=False)
    g, r = next(gen)
    r.view = view(current())
    monkeypatch.setattr(se, "for_problem", lambda problem: r.view)
    monkeypatch.setattr(pk, "for_problem", lambda problem: r.view)
    yield g, r
    next(gen, None)


@pytest.fixture
def rig(par_arm, tmp_path, upstream, monkeypatch):  # noqa: F811
    """各记各的账开着，子任务有 checkpoint。"""
    yield from _with(SidesView, tmp_path, upstream, monkeypatch)


@pytest.fixture
def bare_rig(par_arm, tmp_path, upstream, monkeypatch):  # noqa: F811
    """各记各的账开着，子任务没有 checkpoint（h3.base@7 原样）。"""
    yield from _with(lambda base: SidesView(base, sub_notes=False), tmp_path, upstream, monkeypatch)


@pytest.fixture
def whole_rig(par_arm, tmp_path, upstream, monkeypatch):  # noqa: F811
    """r11 跑的那个样子：接续开着、没有 per_worker、子任务没有 checkpoint。"""
    yield from _with(lambda base: SidesView(base, sub_notes=False, per_worker=False), tmp_path, upstream, monkeypatch)


def _lead(g, r, *more):
    """主循环先自己跑一条命令，再把两件交出去，没交付就结束了。返回（它的租约，两个子任务的编号）。"""
    lead = lease_solve(g)
    r.script([run("echo lead-one"), TWO, *more], resumes=[])
    r.run(lead)
    return lead, [sp["id"] for sp in spawns(g.state, "p1")]


def _cmds(text: str) -> list[str]:
    """一份接续里列出来的命令首行（操作清单的行：序号、编号、结束、大小、用时、命令）。"""
    return [ln.split("s  ", 1)[1] for ln in text.splitlines() if ln[:5].strip().isdigit() and "  a_" in ln]


def test_the_tool_host_registers_commands_under_the_key_the_ledger_is_read_by(rig):
    """工具端发给执行层的幂等键就是 exec_key 的写法：账里每条命令读回来的租约正是跑它的那个会话。"""
    g, r = rig
    lead, (one, two) = _lead(g, r)
    sub = lease_sub(g, one, usd_milli=300, key="a")
    r.script([run("echo a-one"), run("echo a-two"), DONE])
    r.run(sub)
    by = cy.ran_by(g.events("p1"))
    cmd = {aid: a["exec"]["command"] for aid, a in g.state["artifacts"].items() if a["class"] == "exec"}
    assert {cmd[aid]: lease for aid, lease in by.items()} == {
        "echo lead-one": lead,
        "echo a-one": sub,
        "echo a-two": sub,
    }
    own = tl.Own(sub, "p1", g.events)
    mine = own.mine(g.state)
    assert mine.side == "1" and mine.ran == by and own.mine(g.state).ran == by  # 事件账只往后读，读两回还是这张表
    assert tl.Own(lead, "p1", g.events).mine(g.state).side == cy.LEAD


def test_a_subtask_does_not_open_with_the_leads_commands(rig, tmp_path):
    """子任务开局：它那一项的账里什么都没有，就没有“⑧ 接续”这一节（原先会拿到主循环跑过的命令，标题写着
    “接着之前的会话”）。"""
    g, r = rig
    _, (one, _two) = _lead(g, r)
    sub = lease_sub(g, one, usd_milli=300, key="a")
    r.script([DONE])
    rec = r.run(sub)
    assert rec.carries == [] and "# ⑧" not in prompts(r)[0]
    assert not [x for x in _carry_rows(tmp_path) if x["lease"] == sub]
    assert CHECKPOINT in init_tools(rec)  # 这条臂上 checkpoint 还给了子任务


def test_without_the_parameter_a_subtask_still_opens_with_the_whole_problem(whole_rig):
    """没有 per_worker 的版本照旧（r11 跑的那条臂复现得出来）：子任务开局拿到整道题的账，里面是主循环的命令。"""
    g, r = whole_rig
    _, (one, _two) = _lead(g, r)
    sub = lease_sub(g, one, usd_milli=300, key="a")
    r.script([DONE])
    rec = r.run(sub)
    (ref,) = rec.carries
    pkg = json.loads(_blob(g, r, ref))
    assert (pkg["kind"], pkg["mode"]) == ("start", "mechanical") and "echo lead-one" in pkg["user"]
    assert "not_mine" not in pkg["carried"] and CHECKPOINT not in init_tools(rec)


def test_a_mechanical_switch_in_a_subtask_carries_only_its_own_commands(bare_rig, upstream, tmp_path):  # noqa: F811
    """r11 的那种换窗（子任务没有 checkpoint，到硬线直接换）：新窗口里“最近的操作”只有这个子任务自己跑的，
    主循环和另一个子任务跑的只说个数；目录只列它自己的那一个。"""
    g, r = bare_rig
    _, (one, two) = _lead(g, r)
    other = lease_sub(g, two, usd_milli=300, key="b")
    r.script([run("echo b-one"), run("echo b-two")], resumes=[])
    r.run(other)
    ws = r.cfg.root / "tasks" / "p1" / "workspace"
    (ws / "sub" / "1").mkdir(parents=True, exist_ok=True)
    (ws / "sub" / "1" / "mine.txt").write_text("x")
    (ws / "sub" / "2" / "theirs.txt").write_text("y")
    (ws / "top.txt").write_text("z")
    sub = lease_sub(g, one, usd_milli=300, key="a")
    script = r.script([run("echo a-one"), run("echo grow"), run("echo a-held")])
    windows(r, upstream, script, [DONE])
    rec = r.run(sub)
    assert rec.release["outcome"] == "done", rec.release
    (ref,) = rec.carries
    pkg = json.loads(_blob(g, r, ref))
    assert (pkg["mode"], pkg["kind"], pkg["lease"]) == ("mechanical", "hard", sub)
    text = pkg["user"]
    assert _cmds(text) == ["echo a-one", "echo grow"]
    assert "## 最近的操作（上一笔笔记之后的 2 次命令" in text
    assert "它们跑过的 3 次命令不在下面。" in text and pkg["carried"]["not_mine"] == 3
    assert pkg["carried"]["calls"] == 2
    listed = text.split("## 工作区\n", 1)[1]
    assert "/workspace/sub/1/mine.txt 1" in listed and "theirs.txt" not in listed and "top.txt" not in listed
    assert _told(tmp_path)[-1:] == ["held"]  # 没有 checkpoint：不请它记，直接拦着换


def test_subtasks_keep_separate_note_chains_and_read_back_only_their_own(rig):
    """checkpoint 还给子任务之后：两个子任务各记各的，笔记各成一条链；show 的两种列法读回来的只有自己这一方的；
    主循环那一方一笔没记，它的进度账是空的。"""
    g, r = rig
    lead, (one, two) = _lead(g, r)
    a = lease_sub(g, one, usd_milli=300, key="a")
    r.script(
        [
            run("echo a-one"),
            note(item="甲的事", confirmed=[{"fact": "a-one 跑过了", "refs": ["$r0.artifact"]}], next=["再看一眼"]),
        ],
        resumes=[],
    )
    r.run(a)
    b = lease_sub(g, two, usd_milli=300, key="b")
    r.script(
        [
            run("echo b-one"),
            note(item="乙的事", confirmed=[{"fact": "b-one 跑过了", "refs": ["$r0.artifact"]}]),
            run("echo b-two"),
            note(item="乙的事", ruled_out=["换个办法：不行"]),
            {"tool": SHOW, "input": {"list": "notes"}},
            {"tool": SHOW, "input": {"list": "activity"}},
            DONE,
        ]
    )
    rec = r.run(b)
    _, first, _, second, notes, acts, _ = results(rec)
    assert first["items"] == ["乙的事（在做）"] and second["items"] == ["乙的事（在做）"]  # 回显里没有甲的事
    arts = g.state["artifacts"]
    chain = {aid: x.get("parents") for aid, x in arts.items() if x["media_type"] == cy.NOTE_MEDIA}
    (na,) = [k for k, x in arts.items() if x["media_type"] == cy.NOTE_MEDIA and x["producer"]["session"] == a]
    assert chain[na] == [] and chain[first["noted"]] == [] and chain[second["noted"]] == [first["noted"]]
    assert notes["items"] == ["乙的事（在做）"] and notes["item"]["ruled_out"] == ["换个办法：不行"]
    assert _cmds("\n".join(acts["rows"])) == ["echo b-one", "echo b-two"] and acts["total"] == 2
    read = lambda h: bytes(r.blobs.get(h))  # noqa: E731
    lead_side = tl.Own(lead, "p1", g.events).mine(g.state)
    assert cy.notes_of(arts, "p1", read, lead_side) == []
    assert [x["cmd"] for x in cy.activity(arts, "p1", mine=lead_side)] == ["echo lead-one"]


def test_a_subtask_closing_its_item_is_not_switched_to_a_new_window(rig, upstream, tmp_path):  # noqa: F811
    """切题换窗是给串行的主循环做到一题一窗用的。子任务本来就是一件一个会话：它把事项记成做完（上下文过了地板）
    不换窗，接着就写回；主循环同样的一笔照旧换。过软线的那一笔照旧换（见存档那条臂走的一遍）。"""
    g, r = rig
    lead = lease_solve(g)
    script = r.script([run("echo mid"), TWO, note(item="排题", state="done")])
    windows(r, upstream, script, [], usage=SMALL)
    rec = r.run(lead)
    (ref,) = rec.carries
    assert json.loads(_blob(g, r, ref))["kind"] == "topic"  # 主循环：做完一个事项就地换一个干净窗口
    (one, _two) = [sp["id"] for sp in spawns(g.state, "p1")]
    sub = lease_sub(g, one, usd_milli=300, key="a")
    r.script([run("echo mid"), note(item="甲的事", state="done"), DONE])
    rec = r.run(sub)
    _, noted, wrote = results(rec)
    assert noted["detail"] == "记下了，接着做。" and wrote["ok"]
    assert rec.carries == [] and rec.release["outcome"] == "done"
    assert not [x for x in _carry_rows(tmp_path) if x["lease"] == sub]


def test_handing_the_same_item_out_again_picks_up_that_items_ledger(rig, tmp_path):
    """同一项再交出去（深做，或上一个没写回就结束了）：新的子任务开局拿到的是这一项的账——上一个子任务记的
    笔记和它跑过的命令，没有主循环的，也没有另一件的。"""
    g, r = rig
    _, (one, two) = _lead(g, r)
    first = lease_sub(g, one, usd_milli=300, key="a")
    r.script(
        [
            run("echo a-one"),
            note(item="甲的事", confirmed=[{"fact": "a-one 跑过了", "refs": ["$r0.artifact"]}], next=["再看一眼"]),
            run("echo a-two"),
        ],
        resumes=[],
    )
    assert r.run(first).release["outcome"] == "nothing"
    other = lease_sub(g, two, usd_milli=300, key="b")
    r.script([run("echo b-one")], resumes=[])
    r.run(other)
    back = lease_solve(g, key="s2")  # 主循环回来，把甲再交出去一回：新的子任务编号，还是计划里的第 1 项
    r.script([{"tool": SPAWN, "input": {"objects": [{"name": "甲", "brief": "接着做甲"}]}}], resumes=[])
    r.run(back)
    sps = spawns(g.state, "p1")
    assert [(sp["item"], sp["id"] == one) for sp in sps] == [(1, True), (2, False), (1, False)]
    again = lease_sub(g, sps[2]["id"], usd_milli=300, key="a2")
    r.script([DONE])
    rec = r.run(again)
    (ref,) = rec.carries
    pkg = json.loads(_blob(g, r, ref))
    assert (pkg["kind"], pkg["mode"], pkg["lease"]) == ("start", "notes", again)
    text = pkg["user"]
    assert "- [在做] 甲的事：下一步：再看一眼" in text and _cmds(text) == ["echo a-two"]
    assert pkg["carried"]["notes"] == 1 and pkg["carried"]["calls"] == 2 and pkg["carried"]["not_mine"] == 2
    assert "echo lead-one" not in text and "echo b-one" not in text
    (row,) = [x for x in _carry_rows(tmp_path) if x["lease"] == again]
    assert (row["status"], row["trigger"]) == ("notes", "start")
    # 仍是对账的确定性投影：拿那一刻的账（状态与事件都截到这份接续包之前）再投一次，逐字节相同
    cut = cy.seq(ref)
    arts = {k: v for k, v in g.state["artifacts"].items() if cy.seq(k) < cut}
    mine = cy.Mine("1", cy.ran_by(e for e in g.events("p1") if e["seq"] < cut), cy.sides(g.state, "p1"))
    carried, once = cy.project(
        kind="start",
        n=0,
        notes=cy.notes_of(arts, "p1", lambda h: bytes(r.blobs.get(h)), mine),
        rows=cy.activity(arts, "p1", mine=mine),
        jobs=[],
        workspace=cy.listing(r.cfg.root / "tasks" / "p1" / "workspace" / "sub" / "1", "/workspace/sub/1"),
        recent=[],
        p=PW,
        not_mine=cy.not_mine(arts, "p1", mine),
    )
    assert carried == pkg["carried"] and text.endswith(f"\n{once}\n{PW['resume']}\n")


def test_the_lead_coming_back_sees_its_own_ledger_not_the_subtasks(rig):
    """主循环新起的会话：接续里是主循环自己跑的，子任务跑的只说个数（它们的结果走写回，在计划那一项上）。"""
    g, r = rig
    _, (one, _two) = _lead(g, r)
    sub = lease_sub(g, one, usd_milli=300, key="a")
    r.script([run("echo a-one"), run("echo a-two"), DONE])
    r.run(sub)
    lead = lease_solve(g, key="s2")
    r.script([ANSWER])
    rec = r.run(lead)
    (ref,) = rec.carries
    pkg = json.loads(_blob(g, r, ref))
    assert (pkg["kind"], pkg["mode"]) == ("start", "mechanical")
    assert _cmds(pkg["user"]) == ["echo lead-one"] and pkg["carried"]["not_mine"] == 2


def test_in_a_problem_with_one_worker_the_parameter_changes_no_byte(par_arm, tmp_path, upstream, monkeypatch):  # noqa: F811
    """串行的题（只有主循环一方）：per_worker 开着与没有这个参数，模型看到的开局、每次工具返回、换窗时登记的
    接续包逐字节相同。"""
    seen, sifted = [], []
    mine = tl.Own.mine
    monkeypatch.setattr(tl.Own, "mine", lambda self, state: sifted.append(self.lease) or mine(self, state))
    for i, on in enumerate((False, True)):
        d = tmp_path / f"arm-{i}"
        d.mkdir()
        before = len(sifted)
        gen = _with(lambda base, on=on: SidesView(base, per_worker=on), d, upstream, monkeypatch)
        g, r = next(gen)
        upstream.usage.update(SMALL)
        script = r.script(
            [
                run("echo seen"),
                note(item="甲", confirmed=[{"fact": "seen 跑过了", "refs": ["$r0.artifact"]}]),
                run("echo grow"),
                run("echo held"),
                note(item="甲", next=["交付"]),
            ]
        )
        windows(r, upstream, script, [{"tool": SHOW, "input": {"list": "activity"}}, ANSWER])
        lease = lease_solve(g)
        rec = r.run(lease)
        assert rec.release["outcome"] == "done", rec.release
        (ref,) = rec.carries
        pkg = json.loads(_blob(g, r, ref))
        assert (len(sifted) > before) is on  # 开着的那一遍真的过了筛子
        seen.append((prompts(r), results(rec), {k: v for k, v in pkg.items() if k != "system"}, init_tools(rec)))
        next(gen, None)
    assert seen[0] == seen[1]
    assert seen[0][2]["kind"] == "hard" and "not_mine" not in seen[0][2]["carried"]


def test_the_archived_versions_differ_from_the_ones_before_only_by_this_piece():
    """存档的两版清单：h4.carry@6 比 @5 只多 per_worker；h3.base@8 比 @7 只是子任务那一层不再去掉 checkpoint。
    带上它们的那条臂与多题并行第二版的臂只差这两团火；仓库的缺省功法不动（缺省里没有 spawn，用不着）。"""
    c5, c6 = fire_at("h4.carry@5"), fire_at("h4.carry@6")
    assert c6["params"] == {**c5["params"], "per_worker": True} == PW
    b7, b8 = fire_at("h3.base@7"), fire_at("h3.base@8")
    drop7, drop8 = b7["params"]["sub"]["drop"], b8["params"]["sub"]["drop"]
    assert [t for t in drop7 if t != "checkpoint"] == drop8 and "checkpoint" in drop7
    assert {k: v for k, v in b8["params"].items() if k != "sub"} == {
        k: v for k, v in b7["params"].items() if k != "sub"
    }
    assert b8["params"]["sub"]["add"] == b7["params"]["sub"]["add"]
    arm, base = at(SIDES_ARM), at(PAR2_ARM)
    assert arm is not None and base is not None
    swap = {"h3.base@7": "h3.base@8", "h4.carry@5": "h4.carry@6"}
    assert arm.g["fires"] == {
        slot: ([swap.get(x, x) for x in v] if isinstance(v, list) else swap.get(v, v))
        for slot, v in base.g["fires"].items()
    }
    assert cy.params_of(arm) == PW and cy.params_of(current()) == P


def test_the_archived_arm_keeps_the_books_apart_end_to_end(sides_arm, tmp_path, upstream, monkeypatch):  # noqa: F811
    """不借替身：功法就是存档里的那条臂。子任务有 checkpoint；到软线被提醒、记一笔就换窗；新窗口里是它自己的账。"""
    gen = _rigged(tmp_path, upstream, monkeypatch, view=False)
    g, r = next(gen)
    _, (one, two) = _lead(g, r)
    other = lease_sub(g, two, usd_milli=300, key="b")
    r.script([run("echo b-one")], resumes=[])
    r.run(other)
    sub = lease_sub(g, one, usd_milli=300, key="a")
    script = r.script(
        [
            run("echo a-one"),
            run("echo soft"),
            run("echo a-two"),  # 这一次的返回带软线那句
            note(item="甲的事", confirmed=[{"fact": "a-one 跑过了", "refs": ["$r0.artifact"]}], next=["写回"]),
        ]
    )
    windows(r, upstream, script, [DONE])
    rec = r.run(sub)
    assert rec.release["outcome"] == "done", rec.release
    assert CHECKPOINT in init_tools(rec) and "soft" in _told(tmp_path)
    (ref,) = rec.carries
    pkg = json.loads(_blob(g, r, ref))
    assert (pkg["mode"], pkg["kind"]) == ("notes", "soft")
    text = pkg["user"]
    assert "- [在做] 甲的事：下一步：写回" in text and "它们跑过的 2 次命令不在下面。" in text
    assert "echo lead-one" not in text and "echo b-one" not in text
    assert pkg["carried"]["calls"] == 3 and pkg["carried"]["not_mine"] == 2
    next(gen, None)
