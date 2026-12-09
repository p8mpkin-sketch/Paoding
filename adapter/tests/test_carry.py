"""压缩接续带锚（焚决 22 第 5 节；炼档 003 的 h4.carry@1，缺省关）。

前半是纯函数：触发线、交给 CLI 的压缩线、摘要的栏目与核对、调用—结果对、目录清单、工具面只在开着时多 checkpoint。
后半走真的代理、真的工具端点、真的图服务与假 CLI（test_continuous_session 那一套）：功法换上炼档 003 的火组
（H3 用火组成员 h3.base@6，取自炼档原文；H4 多 h4.carry@1，取自火清单，打开），上游的用量改大让运行流水的 turn 行
越过触发线，看会话运行器实际做的：请模型交摘要、核编号、按此刻的账拼接续包登记、在同一个租约下换一个新窗口接着做。

炼档 003 预登记了两条读数的出处，名字不改：
- test_every_confirmed_fact_in_a_carry_package_has_a_checked_ref（带有效留档编号的已确认事实占比）
- test_a_carry_package_replays_byte_for_byte（按序号回放能看到接续那一刻模型拿到的全部内容）
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from adapter_rig import upstream  # noqa: F401  fixture
from test_continuous_session import ANSWER, HookEnvs, prompts, system_md
from test_solve import lease_solve
from test_task_env_session import EXEC, make

from paoding_adapter import backend as be
from paoding_adapter import carry as cy
from paoding_adapter import package as pk
from paoding_adapter import session as se
from paoding_adapter.telemetry import Telemetry
from paoding_fenjue.contract import current, fire

ROOT = Path(__file__).resolve().parents[2]
DOSSIER = ROOT / "docs" / "design" / "fenjue" / "dossiers" / "003-carry-anchored.json"
CHECKPOINT = "mcp__paoding__checkpoint"
WINDOW = 100_000
BIG = {"input_tokens": 1000, "output_tokens": 200, "cache_read_input_tokens": 69_000, "cache_creation_input_tokens": 0}
SMALL = {
    "input_tokens": 1000,
    "output_tokens": 200,
    "cache_read_input_tokens": 5000,
    "cache_creation_input_tokens": 100,
}


def member() -> dict:
    """炼档 003 登记的火组成员 h3.base@6 的参数（入位时登记，原样取）。"""
    doc = json.loads(DOSSIER.read_text(encoding="utf-8"))
    (m,) = doc["group"]
    assert m["fire"]["id"] == "h3.base" and m["fire"]["ver"] == 6
    return dict(m["fire"]["params"])


class CarryView:
    """此刻的功法换上炼档 003 的火组：H3 的 h3.base 用火组成员 @6，H4 多 h4.carry@1（缺省打开；参数可改）。
    别的都交给此刻的功法。h3=False：H3 仍是 @5（没有 carry_tool）。"""

    def __init__(self, base, h3=True, **over):
        self.base = base
        self.h3 = member() if h3 else None
        self.h4 = {**fire("h4.carry")["params"], "on": True, **over}

    def __getattr__(self, k):
        return getattr(self.base, k)

    def params(self, slot, fid=None, pid=None):
        if slot == "H4" and fid == "h4.carry":
            return dict(self.h4)
        if slot == "H3" and fid == "h3.base" and self.h3 is not None:
            return dict(self.h3)
        return self.base.params(slot, fid, pid)


P = {**fire("h4.carry")["params"], "on": True}


# ---------------------------------------------------------------- 纯函数


def test_the_fire_is_off_in_the_current_gongfa():
    """缺省关：此刻的功法里没有 h4.carry（清单在，没装），火清单里 on 也是假。"""
    assert cy.params_of(current()) is None
    assert fire("h4.carry")["params"]["on"] is False
    assert cy.params_of(CarryView(current())) == P
    assert cy.params_of(CarryView(current(), on=False)) is None


def test_the_trigger_line_is_the_smallest_of_ratio_headroom_and_compact_at():
    assert cy.line(200_000, 0, P) == 150_000  # 窗口 × 75%
    assert cy.line(100_000, 0, P) == 100_000 - 32_768  # 窗口 − 余量（含输出上限）更小
    assert cy.line(200_000, 60, P) == 120_000  # 档案登记了 compact_at：再与它取小
    assert cy.line(200_000, 60, {**P, "use_compact_at": False}) == 150_000
    assert cy.line(0, 60, P) == 0  # 没登记窗口：不知道线在哪，不接续
    assert cy.line(20_000, 0, P) == 0  # 窗口比余量还小：不接续


def test_the_cli_compact_line_sits_above_the_trigger():
    assert cy.cli_pct(150_000, 200_000, P) == 85
    assert cy.cli_pct(67_232, 100_000, P) == 78  # 67.2% 进到 68，再加 10 个点
    assert cy.cli_pct(95_000, 100_000, P) == 95  # 至多 95


def test_the_size_of_a_request_counts_all_three_input_parts():
    assert cy.size({"in": 1000, "cache_read": 5000, "cache_write": 100, "out": 999}) == 6100
    assert cy.size({"status": 429}) == 0  # 挡在门口的请求没有用量


def test_a_summary_keeps_its_columns_and_rejects_other_shapes():
    got = cy.parse({"confirmed": [{"fact": " 端口是 8080 ", "refs": ["a_1", "a_1"]}], "next": ["交付"]})
    assert got == {
        "confirmed": [{"fact": "端口是 8080", "refs": ["a_1"]}],
        "ruled_out": [],
        "in_flight": [],
        "next": ["交付"],
        "open": [],
    }
    for bad in (
        {"notes": "随手写的"},  # 栏目之外
        {"confirmed": ["只是一句话"]},  # 事实要 {fact, refs}
        {"confirmed": [{"fact": "", "refs": []}]},
        {"confirmed": [{"fact": "x", "refs": "a_1"}]},
        {"next": [""]},
        {"open": ["x" * (cy.TEXT_MAX + 1)]},
        {"ruled_out": ["x"] * (cy.LIST_MAX + 1)},
    ):
        with pytest.raises(cy.Bad):
            cy.parse(bad)


ARTS = {
    "a_exec": {"problem_id": "p1", "class": "exec"},
    "a_input": {"problem_id": "p1", "class": "input"},
    "a_note": {"problem_id": "p1", "class": "authored"},
    "a_other": {"problem_id": "p2", "class": "exec"},
}


def test_check_moves_facts_without_a_valid_ref_to_unverified_and_keeps_them():
    s = cy.parse(
        {
            "confirmed": [
                {"fact": "执行过", "refs": ["a_exec", "a_input"]},
                {"fact": "没编号"},
                {"fact": "自己写的笔记当证据", "refs": ["a_note"]},
                {"fact": "别题的留档", "refs": ["a_exec", "a_other"]},
                {"fact": "编号不存在", "refs": ["a_nope"]},
            ]
        }
    )
    out = cy.check(s, lambda r: cy.ref_why(ARTS, "p1", r))
    assert out["confirmed"] == [{"fact": "执行过", "refs": ["a_exec", "a_input"]}]
    assert [(x["fact"], x["why"]) for x in out["unverified"]] == [
        ("没编号", "没带留档编号"),
        ("自己写的笔记当证据", "a_note 是 authored 类（只认执行留档、材料、资料）"),
        ("别题的留档", "a_other 属于别题"),
        ("编号不存在", "a_nope 不存在"),
    ]
    # A′ 臂（异火照搬）：不要求编号、不核
    loose = cy.check(s, lambda r: "不该被调用", anchored=False)
    assert len(loose["confirmed"]) == 5 and loose["unverified"] == []


def _use(i, name, inp):
    return {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": i, "name": name, "input": inp}]}}


def _res(i, content):
    return {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": i, "content": content}]}}


def test_pairs_take_only_complete_call_and_result_pairs_and_clip_long_text():
    events = [
        {"type": "system", "subtype": "init"},
        _use("t1", "exec", {"cmd": "ls"}),
        _res("t1", "a\nb"),
        _use("t2", "exec", {"cmd": "cat big"}),
        _res("t2", [{"type": "text", "text": "x" * (cy.PAIR_CHARS + 100)}]),
        _use("t3", "plan", {}),
        _res("t3", "{}"),
        _use("t4", "exec", {"cmd": "sleep 999"}),  # 只有调用，没等到结果：不算
    ]
    got = cy.pairs(events, 2)
    assert [x["tool"] for x in got] == ["exec", "plan"]
    assert got[0]["input"] == '{"cmd": "cat big"}'
    assert len(got[0]["result"]) < cy.PAIR_CHARS + 40 and "中间 100 字略" in got[0]["result"]
    assert cy.pairs(events, 10)[0] == {"tool": "exec", "input": '{"cmd": "ls"}', "result": "a\nb"}
    assert cy.pairs(events, 0) == []


def test_the_cut_waits_until_the_cli_has_recorded_every_result():
    """工具宿主返回了还不够：CLI 把结果记进对话（事件流里见到 tool_result）才算一对完整，接续才中断。
    另外还要等事件流静 CARRY_SETTLE_S：到线的回复刚到、调用还没写进事件流时，集合是空的，不能切。"""
    open_uses: set[str] = set()
    se._track_uses(_use("t1", "exec", {}), open_uses)
    se._track_uses(_use("t2", "plan", {}), open_uses)
    assert open_uses == {"t1", "t2"}
    se._track_uses(_res("t1", "ok"), open_uses)
    assert open_uses == {"t2"}
    se._track_uses(_res("t2", "{}"), open_uses)
    se._track_uses({"type": "system", "subtype": "init"}, open_uses)
    assert open_uses == set()
    assert se.CARRY_SETTLE_S >= 1.0


def test_the_workspace_listing_is_sorted_bounded_and_does_not_walk_into_hidden_dirs(tmp_path):
    (tmp_path / "b").mkdir()
    (tmp_path / "b" / "c.txt").write_text("hello")
    (tmp_path / "a.py").write_text("x")
    (tmp_path / ".venv" / "lib").mkdir(parents=True)
    assert cy.listing(tmp_path) == {
        "entries": ["/workspace/.venv/", "/workspace/a.py 1", "/workspace/b/", "/workspace/b/c.txt 5"]
    }
    for i in range(cy.LISTING_MAX + 5):
        (tmp_path / f"f{i:03d}").write_text("")
    big = cy.listing(tmp_path)
    assert len(big["entries"]) == cy.LISTING_MAX and big["truncated"] is True


def test_the_session_id_changes_with_the_window_and_window_zero_is_unchanged():
    assert be.session_uuid("l_7", 0) == be.session_uuid("l_7")
    assert len({be.session_uuid("l_7", w) for w in range(3)}) == 3


def test_the_checkpoint_tool_is_only_given_when_the_fire_is_on():
    """与 grant_tool 同一做法：关着（缺省）时工具面一字不变，所以分量账也一字不变。"""
    base = current()
    _, off = pk.surface(base, "solve", task_env=True)
    _, on = pk.surface(CarryView(base), "solve", task_env=True)
    _, on_sub = pk.surface(CarryView(base), "solve", task_env=True, sub=True)
    _, closed = pk.surface(CarryView(base, on=False), "solve", task_env=True)
    _, old_face = pk.surface(CarryView(base, h3=False), "solve", task_env=True)  # H3 还是 @5：没有 carry_tool
    _, not_cont = pk.surface(CarryView(base), "solve")  # 不是做完模型
    assert "checkpoint" not in off and closed == off and old_face == off and "checkpoint" not in not_cont
    assert on == (*off, "checkpoint") and on_sub[-1] == "checkpoint"


# ---------------------------------------------------------------- 会话运行器：假 CLI 剧本


@pytest.fixture
def rig(tmp_path, upstream, monkeypatch):  # noqa: F811
    g, r = make(tmp_path, upstream)
    r.envs = HookEnvs(g, r.blobs)
    r.cfg.task_envs = r.envs
    r.cfg.wall_clock = lambda: g.state["now"]
    tel = Telemetry(tmp_path / "telemetry")
    r.cfg.telemetry = r.proxy.telemetry = tel
    r.cfg.resolve_model = lambda role, want: {"name": "m", "model": "claude-sonnet-5-5", "context_window": WINDOW}
    view = CarryView(current())
    monkeypatch.setattr(se, "for_problem", lambda problem: view)
    monkeypatch.setattr(pk, "for_problem", lambda problem: view)
    envs = []
    command = r.cfg.binding.command

    def spy(plan):
        argv, env = command(plan)
        envs.append(env)
        return argv, env

    monkeypatch.setattr(r.cfg.binding, "command", spy)
    r.envs_seen = envs
    yield g, r
    r.close()


def steer(r, upstream, script):  # noqa: F811
    """跑到 exec 的命令里带这些字时：grow 让上游的用量越过触发线，shrink 收回来；next-window 把剧本的首轮步骤
    换成新窗口要跑的（新窗口是新的会话标识，假 CLI 跑的是 steps 那一份）。"""
    r.envs.hooks["grow"] = lambda: upstream.usage.update(BIG)

    def shrink():
        upstream.usage.update(SMALL)
        doc = json.loads(script.read_text())
        doc["steps"] = doc.pop("next_window")
        script.write_text(json.dumps(doc))

    r.envs.hooks["shrink"] = shrink


FIRST = [
    {"tool": EXEC, "input": {"cmd": "echo seen"}},
    {"tool": EXEC, "input": {"cmd": "echo grow"}},
    {"tool": EXEC, "input": {"cmd": "echo after"}},  # 这一次请求越过触发线
    {"hang": 20},  # 工具不在途：会话运行器在这里中断
]


def _script(r, resumes, next_window):
    p = r.script(FIRST, resumes=resumes)
    doc = json.loads(p.read_text())
    doc["next_window"] = next_window
    p.write_text(json.dumps(doc))
    return p


def _blob(g, r, ref):
    return r.blobs.get(g.state["artifacts"][ref]["hash"])


def _carry_rows(tmp_path):
    rows = [json.loads(x) for x in (tmp_path / "telemetry" / "p1.jsonl").read_text().splitlines()]
    return [x for x in rows if x["kind"] == "session" and x.get("event") == "carry"]


ASK_AND_ANSWER = [
    {"tool": EXEC, "input": {"cmd": "echo again shrink"}},
    {
        "tool": CHECKPOINT,
        "input": {
            "confirmed": [
                {"fact": "echo again 跑过了", "refs": ["$r0.artifact"]},
                {"fact": "听说端口是 8080"},
                {"fact": "编号写错了", "refs": ["a_nope"]},
            ],
            "ruled_out": ["换端口重试：没有用"],
            "next": ["交付 42"],
        },
    },
    {"hang": 20},  # 摘要收下了：会话运行器中断这一轮，换窗口
]


def test_every_confirmed_fact_in_a_carry_package_has_a_checked_ref(rig, upstream, tmp_path):  # noqa: F811
    g, r = rig
    steer(r, upstream, _script(r, [ASK_AND_ANSWER], [ANSWER]))
    lease = lease_solve(g)
    rec = r.run(lease)
    assert rec.release["outcome"] == "done", rec.release
    (ref,) = rec.carries
    pkg = json.loads(_blob(g, r, ref))
    assert pkg["mode"] == "checkpoint" and pkg["carry"] == 1 and pkg["lease"] == lease
    assert pkg["trigger"] == {"tokens": 70_000, "line": WINDOW - 32_768}
    note = pkg["carried"]["summary"]
    # 读数：带有效留档编号的已确认事实占比 = 100%（核不过的全在未验证一栏，没丢）
    assert note["confirmed"] and all(
        f["refs"] and all(cy.ref_why(g.state["artifacts"], "p1", x) is None for x in f["refs"])
        for f in note["confirmed"]
    )
    assert [f["fact"] for f in note["confirmed"]] == ["echo again 跑过了"]
    assert [(f["fact"], f["why"]) for f in note["unverified"]] == [
        ("听说端口是 8080", "没带留档编号"),
        ("编号写错了", "a_nope 不存在"),
    ]
    assert note["ruled_out"] == ["换端口重试：没有用"] and note["next"] == ["交付 42"]
    # 模型在工具返回里看到了哪几条没核过
    calls = json.loads(_blob(g, r, rec.transcript_ref))["tool_calls"]  # 工具宿主记下的那一份（不靠 CLI 的事件流）
    back = next(c["result"] for c in reversed(calls) if c["tool"] == "checkpoint")
    assert back["confirmed"] == 1 and [x["why"] for x in back["unverified"]] == ["没带留档编号", "a_nope 不存在"]
    # 账里原样带入的：计划、后台任务、工作区目录、摘要那一轮之前最近的调用—结果对（不含 checkpoint 那一对）
    carried = pkg["carried"]
    assert carried["plan"] == [] and carried["jobs"] == []
    assert [json.loads(x["input"])["cmd"] for x in carried["pairs"]] == ["echo seen", "echo grow", "echo after"]
    assert isinstance(carried["workspace"]["entries"], list)
    # 运行流水：一条 session event=carry；CLI 的压缩线抬到触发线之上
    (row,) = _carry_rows(tmp_path)
    assert row["status"] == "checkpoint" and row["lease"] == lease and row["window"] == WINDOW
    assert {e.get("CLAUDE_AUTOCOMPACT_PCT_OVERRIDE") for e in r.envs_seen} == {"78"}


def test_a_carry_package_replays_byte_for_byte(rig, upstream):  # noqa: F811
    g, r = rig
    steer(r, upstream, _script(r, [ASK_AND_ANSWER], [ANSWER]))
    lease = lease_solve(g)
    rec = r.run(lease)
    (ref,) = rec.carries
    data = _blob(g, r, ref)
    pkg = json.loads(data)
    assert cy.as_bytes(pkg) == data  # 确定性 JSON
    art = g.state["artifacts"][ref]
    assert art["class"] == "authored" and art["media_type"] == cy.MEDIA_TYPE
    assert art["parents"] == [rec.package_ref]  # 成链：第一份指开起时的任务包
    # 回放：接续那一刻模型拿到的全部内容就是包里的两样，逐字节
    assert pkg["system"] == system_md(r, lease)  # 新窗口的系统提示词（只接续了一次，文件里就是它）
    said = prompts(r)
    assert said[-1] == pkg["user"]  # 新窗口的首条消息
    assert said[-2] == fire("h4.carry")["params"]["ask"]  # 之前那一轮：请模型交摘要
    assert pkg["user"].endswith(fire("h4.carry")["params"]["resume"] + "\n")
    assert "# ⑧ 接续（第 1 次）" in pkg["user"] and "# ⑥ 焦点" in pkg["user"]
    # 新窗口是新的会话标识（不 --resume 旧的那一个），同一个租约
    sids = [e["session_id"] for e in rec.events if e.get("subtype") == "init"]
    assert sids[0] == be.session_uuid(lease) and sids[-1] == be.session_uuid(lease, 1)
    # 稳定前缀（①–④）与开起时逐字节相同：接续不打乱缓存
    first = json.loads(_blob(g, r, rec.package_ref))
    assert pkg["system"].startswith("# ① 角色\n") and first["problem_brief"] in pkg["system"]
    # 会话记录按序列出接续包
    transcript = json.loads(_blob(g, r, rec.transcript_ref))
    assert transcript["carries"] == [ref]


def test_without_a_summary_the_package_is_mechanical_and_the_loop_goes_on(rig, upstream, tmp_path):  # noqa: F811
    """模型没交摘要（超限、写不出、不理会）：不经模型拼一份机械的接续包，计划、目录与最近的调用照带，循环不断。"""
    g, r = rig
    steer(r, upstream, _script(r, [[{"tool": EXEC, "input": {"cmd": "echo shrink"}}]], [ANSWER]))
    lease = lease_solve(g)
    rec = r.run(lease)
    assert rec.release["outcome"] == "done", rec.release
    (ref,) = rec.carries
    pkg = json.loads(_blob(g, r, ref))
    assert pkg["mode"] == "mechanical" and pkg["carried"]["summary"] is None
    assert "上一个窗口没交出摘要" in pkg["user"]
    assert len(pkg["carried"]["pairs"]) == 3
    (row,) = _carry_rows(tmp_path)
    assert row["status"] == "mechanical"


def test_a_window_that_hits_the_line_again_without_any_tool_call_is_not_carried_again(rig, upstream):  # noqa: F811
    """新窗口一开就又到线、其间一次工具调用都没有：不再接续（免得原地打转），交给 CLI 自己压，照常续接。"""
    g, r = rig
    script = _script(
        r,
        [
            [{"tool": CHECKPOINT, "input": {"next": ["接着做"]}}, {"hang": 20}],  # 交摘要，用量不收回
            [ANSWER],  # 不再接续之后的那一次续接
        ],
        [{"say": "想一想"}, {"hang": 20}],
    )
    r.envs.hooks["grow"] = lambda: (
        upstream.usage.update(BIG),
        script.write_text(
            json.dumps({**json.loads(script.read_text()), "steps": json.loads(script.read_text())["next_window"]})
        ),
    )
    lease = lease_solve(g)
    rec = r.run(lease)
    assert rec.release["outcome"] == "done", rec.release
    assert len(rec.carries) == 1
    said = prompts(r)
    assert said[-1].startswith("你还没有交付")  # 第二次到线没再接续：照常续接（--resume 新窗口的那一个）
    sids = [e["session_id"] for e in rec.events if e.get("subtype") == "init"]
    assert sids[-2:] == [be.session_uuid(lease, 1)] * 2


def test_off_by_default_nothing_changes(tmp_path, upstream, monkeypatch):  # noqa: F811
    """此刻的功法（h4.carry 没装）：上下文越线也不接续，工具面没有 checkpoint，交给 CLI 的压缩线不动。"""
    g, r = make(tmp_path, upstream)
    try:
        r.envs = HookEnvs(g, r.blobs)
        r.cfg.task_envs = r.envs
        r.cfg.wall_clock = lambda: g.state["now"]
        r.cfg.telemetry = r.proxy.telemetry = Telemetry(tmp_path / "telemetry")
        r.cfg.resolve_model = lambda role, want: {"name": "m", "model": "claude-sonnet-5-5", "context_window": WINDOW}
        upstream.usage.update(BIG)
        r.script([{"tool": EXEC, "input": {"cmd": "echo hi"}}, ANSWER])
        rec = r.run(lease_solve(g))
        assert rec.release["outcome"] == "done" and rec.carries == []
        init = next(e for e in rec.events if e.get("subtype") == "init")
        assert CHECKPOINT not in init["tools"]
        assert not (tmp_path / "telemetry" / "p1.jsonl").exists() or not _carry_rows(tmp_path)
    finally:
        r.close()
