"""接续：账即记忆（焚决 24；炼档 004 的 h4.carry@2，缺省关）。

前半是纯函数：三条线、一笔笔记的栏目与核对、按事项归拢、活动清单（账的投影）、确定性投影与落地预算、
工具面只在开着时多 checkpoint 与 show 的两种列法。
后半走真的代理、真的工具端点、真的图服务与假 CLI（test_continuous_session 那一套）：功法换上炼档 004 的火组
（H3 用火组成员 h3.base@6，取自炼档原文；H4 多 h4.carry@2，取自火清单，打开），上游的用量改大让运行流水的 turn 行
越过各条线，看会话运行器实际做的：笔记当场核、登记成链；事项收尾、软线、硬线各自怎么换窗；新窗口的内容是对账的
投影，整体登记为接续包；新起的会话开局拿到同一份。

炼档 004 预登记了七条读数的出处，名字不改：
- test_the_projection_is_a_pure_function_of_the_ledger（确定性投影，不调模型）
- test_every_confirmed_fact_in_a_carry_package_has_a_checked_ref（带有效留档编号的已确认事实占比）
- test_a_carry_package_replays_byte_for_byte（按序号回放能看到换窗那一刻模型拿到的全部内容）
- test_whatever_is_left_out_keeps_a_handle_and_reads_back（没带进窗口的读得回）
- test_a_new_session_starts_from_the_same_projection（新起的会话接得上）
- test_closing_an_item_switches_to_a_clean_window（按事项隔离）
- test_off_by_default_nothing_changes（关着时不变）
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from adapter_rig import CARRY_ARM, CARRY_ARM_BASE, carry_arm, upstream  # noqa: F401  fixture
from test_continuous_session import ANSWER, HookEnvs, prompts, system_md
from test_solve import lease_solve
from test_task_env_session import EXEC, make, results

from paoding_adapter import backend as be
from paoding_adapter import carry as cy
from paoding_adapter import package as pk
from paoding_adapter import session as se
from paoding_adapter import tools as tl
from paoding_adapter.telemetry import Telemetry
from paoding_fenjue.contract import at, current, fire, fire_at, for_problem

ROOT = Path(__file__).resolve().parents[2]
DOSSIER = ROOT / "docs" / "design" / "fenjue" / "dossiers" / "004-ledger-memory.json"
CHECKPOINT = "mcp__paoding__checkpoint"
SHOW = "mcp__paoding__show"
COMPACT_ENV = "CLAUDE_AUTOCOMPACT_PCT_OVERRIDE"


def use(n: int) -> dict:
    """上游报的用量：这一次请求的上下文一共 n 个 token。"""
    return {
        "input_tokens": 1000,
        "output_tokens": 200,
        "cache_read_input_tokens": n - 1000,
        "cache_creation_input_tokens": 0,
    }


SMALL, MID, SOFT, HARD = use(6_000), use(30_000), use(70_000), use(100_000)  # 地板之下、过地板、过软线、过硬线


def member() -> dict:
    """炼档 004 登记的火组成员 h3.base@6 的参数（入位时登记，原样取）。"""
    doc = json.loads(DOSSIER.read_text(encoding="utf-8"))
    (m,) = doc["group"]
    assert m["fire"]["id"] == "h3.base" and m["fire"]["ver"] == 6
    return dict(m["fire"]["params"])


class CarryView:
    """此刻的功法换上炼档 004 的火组：H3 的 h3.base 用火组成员 @6，H4 多 h4.carry@2（缺省打开；参数可改）。
    别的都交给此刻的功法。h3=False：H3 用此刻功法里那一版（没有 carry_tool）。"""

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


# ---------------------------------------------------------------- 纯函数：开关与三条线


def test_the_fire_is_off_in_the_current_gongfa():
    """缺省关：此刻的功法里没有 h4.carry（清单在，没装），火清单里 on 也是假。炼档里登记的清单就是包里那一份。"""
    assert cy.params_of(current()) is None
    assert fire("h4.carry")["params"]["on"] is False and fire("h4.carry")["ver"] == 2
    assert cy.params_of(CarryView(current())) == P
    assert cy.params_of(CarryView(current(), on=False)) is None
    assert json.loads(DOSSIER.read_text(encoding="utf-8"))["fire"] == fire("h4.carry")


def test_the_arm_that_turns_it_on_is_archived_and_differs_only_by_this_piece():
    """打开这一件的那条臂是存档里的一版功法（实战经环境变量指到它，仓库缺省不动）：与它的底版只差两处——
    H3 的 h3.base@3 换成炼档 004 登记的火组成员 @6，H4 多 h4.carry@3；@3 与包里的 @2 只差版本号与 on。
    测试里的替身 CarryView 给出的参数与这条臂给出的是同一份。"""
    arm, base = at(CARRY_ARM), at(CARRY_ARM_BASE)
    assert arm is not None and base is not None
    was, now = base.g["fires"], arm.g["fires"]
    assert {**arm.g, "fires": was, "digest": base.g["digest"]} == base.g  # 火位之外一字不差
    assert was.keys() == now.keys()
    assert {s: (was[s], now[s]) for s in was if was[s] != now[s]} == {
        "H3": (["h3.base@3", "h3.kb@1"], ["h3.base@6", "h3.kb@1"]),
        "H4": (["h4.views-notes@1"], ["h4.views-notes@1", "h4.carry@3"]),
    }
    on, off = fire_at("h4.carry@3"), fire("h4.carry")
    assert {**on, "ver": 2, "params": {**on["params"], "on": False}} == off and on["params"]["on"] is True
    (m,) = json.loads(DOSSIER.read_text(encoding="utf-8"))["group"]
    assert fire_at("h3.base@6") == m["fire"]
    assert cy.params_of(arm) == P == cy.params_of(CarryView(current()))
    assert arm.params("H3", "h3.base") == member()
    assert cy.params_of(base) is None


def test_the_three_lines_are_absolute_and_only_a_small_window_lowers_them():
    want = {"floor": 24_000, "soft": 64_000, "hard": 96_000}
    assert cy.lines(0, 0, P) == want  # 没登记窗口：照样有线（@1 是没登记就不接续）
    assert cy.lines(1_000_000, 0, P) == want  # 窗口再大，线也不跟着涨
    assert cy.lines(200_000, 0, P) == want
    assert cy.lines(100_000, 0, P) == {**want, "hard": 100_000 - 32_768}  # 小窗口：硬线与按窗口算的线取小
    assert cy.lines(200_000, 40, P) == {**want, "hard": 80_000}  # 档案登记的压缩比例也算进按窗口的线
    assert cy.lines(60_000, 0, P) == {"floor": 24_000, "soft": 27_232, "hard": 27_232}  # 软线、地板不高于硬线
    assert cy.lines(40_000, 0, P) == {"floor": 7_232, "soft": 7_232, "hard": 7_232}
    # 按窗口算的那条线本身（沿用 @1）
    assert cy.line(200_000, 0, P) == 150_000  # 窗口 × 75%
    assert cy.line(100_000, 0, P) == 100_000 - 32_768  # 窗口 − 余量（含输出上限）更小
    assert cy.line(200_000, 60, P) == 120_000  # 档案登记了 compact_at：再与它取小
    assert cy.line(200_000, 60, {**P, "use_compact_at": False}) == 150_000
    assert cy.line(0, 60, P) == 0 and cy.line(20_000, 0, P) == 0  # 没登记、或窗口比余量还小：这条线不存在


def test_a_note_switches_the_window_when_it_closes_an_item_or_comes_past_the_soft_line():
    ln = cy.lines(0, 0, P)
    assert cy.on_note(30_000, "done", ln) == "topic" and cy.on_note(30_000, "dropped", ln) == "topic"
    assert cy.on_note(23_999, "done", ln) is None  # 窗口还小：换了不值
    assert cy.on_note(30_000, "doing", ln) is None and cy.on_note(30_000, None, ln) is None
    assert cy.on_note(64_000, None, ln) == "soft" and cy.on_note(70_000, "doing", ln) == "soft"
    assert cy.on_note(70_000, "done", ln) == "topic"  # 两样都中：算切题（新窗口不带上一窗的原文）


def test_the_cli_compact_line_sits_above_the_hard_line():
    assert cy.cli_pct(150_000, 200_000, P) == 85
    assert cy.cli_pct(67_232, 100_000, P) == 78  # 67.2% 进到 68，再加 10 个点
    assert cy.cli_pct(95_000, 100_000, P) == 95  # 至多 95


def test_the_size_of_a_request_counts_all_three_input_parts():
    assert cy.size({"in": 1000, "cache_read": 5000, "cache_write": 100, "out": 999}) == 6100
    assert cy.size({"status": 429}) == 0  # 挡在门口的请求没有用量


# ---------------------------------------------------------------- 纯函数：一笔笔记


def test_a_note_keeps_only_what_was_written_and_rejects_other_shapes():
    got = cy.parse(
        {
            "item": "  扫   端口 ",
            "state": "done",
            "confirmed": [{"fact": " 端口是 8080 ", "refs": ["a_1", "a_1"]}],
            "ruled_out": [],  # 累加的栏空着等于没写
            "next": [],  # 取最新的栏写了空列表是清掉
        }
    )
    assert got == {
        "item": "扫 端口",
        "state": "done",
        "confirmed": [{"fact": "端口是 8080", "refs": ["a_1"]}],
        "next": [],
    }
    assert cy.parse({"state": "dropped"}) == {"state": "dropped"}  # 只记放下也是一笔
    assert cy.parse({"constraints": ["每分钟至多交一次"]}) == {"constraints": ["每分钟至多交一次"]}
    for bad in (
        {},
        {"item": "只有名字"},  # 至少写一样
        {"notes": "随手写的"},  # 栏目之外
        {"item": "", "state": "done"},
        {"item": "x" * (cy.ITEM_MAX + 1), "state": "done"},
        {"state": "finished"},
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
            "item": "甲",
            "confirmed": [
                {"fact": "执行过", "refs": ["a_exec", "a_input"]},
                {"fact": "没编号"},
                {"fact": "自己写的笔记当证据", "refs": ["a_note"]},
                {"fact": "别题的留档", "refs": ["a_exec", "a_other"]},
                {"fact": "编号不存在", "refs": ["a_nope"]},
            ],
            "next": ["交付"],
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
    assert out["item"] == "甲" and out["next"] == ["交付"]  # 别的栏原样
    # A′ 臂（别家的做法照搬）：不要求编号、不核
    loose = cy.check(s, lambda r: "不该被调用", anchored=False)
    assert len(loose["confirmed"]) == 5 and "unverified" not in loose
    # 一条都没核过：不留空的 confirmed
    none = cy.check(cy.parse({"confirmed": [{"fact": "没编号"}]}), lambda r: None)
    assert "confirmed" not in none and len(none["unverified"]) == 1
    # 登记的那一笔是确定性 JSON，记下是哪个会话写的
    assert (
        cy.note_bytes({"state": "done", "item": "甲"}, "l_7")
        == b'{"item":"\xe7\x94\xb2","lease":"l_7","state":"done","v":2}'
    )


NOTES = [
    {"id": "a_4", "item": "扫端口", "state": "done", "confirmed": [{"fact": "开着 22 和 8080", "refs": ["a_1"]}]},
    {
        "id": "a_7",
        "item": "登录",
        "confirmed": [{"fact": "登录页在 /login", "refs": ["a_6"]}],
        "unverified": [{"fact": "口令可能是 admin", "refs": [], "why": "没带留档编号"}],
        "ruled_out": ["默认口令 root：不对"],
        "constraints": ["平台限速：每分钟至多交一次"],
        "in_flight": ["后台爆破 j_1"],
        "next": ["读 /login 的表单"],
        "open": ["为什么 443 不通"],
    },
]


def test_folding_groups_the_notes_by_item_and_later_notes_win():
    f = cy.fold(NOTES)
    assert [(x["item"], x["state"], x["notes"]) for x in f["items"]] == [
        ("扫端口", "done", ["a_4"]),
        ("登录", "doing", ["a_7"]),
    ]
    assert f["constraints"] == ["平台限速：每分钟至多交一次"] and f["current"] == "登录"
    assert cy.names(f) == ["扫端口（做完）", "登录（在做）"]
    more = [
        *NOTES,
        # 不写 item：沿用上一笔的事项。先前没核过的说法带上了有效编号：从未核实里拿掉；next 写了空列表：清掉
        {"id": "a_12", "confirmed": [{"fact": "口令可能是 admin", "refs": ["a_11"]}], "next": []},
        {"id": "a_13", "ruled_out": ["默认口令 root：不对", "弱口令表前 100 个：都不对"]},  # 累加的栏按文字去重
        {
            "id": "a_15",
            "item": "扫端口",
            "confirmed": [{"fact": "开着 22 和 8080", "refs": ["a_14"]}],
        },  # 后写的覆盖编号
        {
            "id": "a_16",
            "item": "登录",
            "state": "dropped",
            "constraints": ["平台限速：每分钟至多交一次", "不许重启靶机"],
        },
    ]
    f = cy.fold(more)
    port, login = f["items"]
    assert port["confirmed"] == [{"fact": "开着 22 和 8080", "refs": ["a_14"]}] and port["state"] == "done"
    assert [x["fact"] for x in login["confirmed"]] == ["登录页在 /login", "口令可能是 admin"]
    assert login["unverified"] == [] and login["next"] == [] and login["in_flight"] == ["后台爆破 j_1"]
    assert login["ruled_out"] == ["默认口令 root：不对", "弱口令表前 100 个：都不对"]
    assert login["state"] == "dropped" and login["notes"] == ["a_7", "a_12", "a_13", "a_16"]
    assert f["constraints"] == ["平台限速：每分钟至多交一次", "不许重启靶机"]
    assert f["current"] is None  # 最后一笔把事项放下了：上一窗收在一个了结的事项上
    assert cy.names(f) == ["扫端口（做完）", "登录（放下）"]
    assert cy.fold([]) == {"items": [], "constraints": [], "current": None}
    assert cy.fold([{"id": "a_1", "next": ["先看看"]}])["current"] == ""  # 一直没起名：也是一个事项


# ---------------------------------------------------------------- 纯函数：活动清单


def _exec(pid, cmd, exit_code=0, size=10, took_ms=3000, tool="shell", truncated=False):
    prov = {
        "command": cmd,
        "exit_code": exit_code,
        "started_at": 1000,
        "ended_at": 1000 + took_ms,
        "tool": tool,
        "truncated": truncated,
    }
    return {"problem_id": pid, "class": "exec", "size": size, "media_type": "text/plain; charset=utf-8", "exec": prov}


def _note(pid):
    return {"problem_id": pid, "class": "authored", "size": 80, "media_type": cy.NOTE_MEDIA}


LEDGER = {
    "a_1": _exec("p1", "nmap -p- 10.0.0.5\n# 第二行不进清单", size=20_480, took_ms=65_000),
    "a_2": {"problem_id": "p1", "class": "input", "size": 5, "media_type": "text/plain"},  # 不是命令：不进
    "a_3": _exec("p1", "curl -H 'Authorization: Bearer sk-secret' http://x", exit_code=22),
    "a_4": _note("p1"),
    "a_5": _exec("p2", "别题的命令"),
    "a_6": _exec("p1", "curl http://10.0.0.5:8080/login"),
    "a_7": _note("p1"),
    "a_8": _exec("p1", "sleep 999", exit_code=None, tool="shell:background", truncated=True),
    "a_10": _exec("p1", "y" * 300),
    "a_9": _exec("p1", "hydra -l admin 10.0.0.5", exit_code=1),
}


def _rows():
    return cy.activity(LEDGER, "p1", lambda t: t.replace("sk-secret", "***"))


def test_the_activity_list_is_a_projection_of_what_the_ledger_already_holds():
    rows = _rows()
    assert [r["id"] for r in rows] == ["a_1", "a_3", "a_4", "a_6", "a_7", "a_8", "a_9", "a_10"]  # 按账序，不按字面
    assert rows[0] == {"id": "a_1", "kind": "exec", "cmd": "nmap -p- 10.0.0.5", "exit": 0, "size": 20_480, "s": 65}
    assert rows[1]["cmd"] == "curl -H 'Authorization: Bearer ***' http://x" and rows[1]["exit"] == 22  # 先遮凭据
    assert rows[2] == {"id": "a_4", "kind": "note"}
    assert rows[5] == {"id": "a_8", "kind": "exec", "cmd": "sleep 999", "exit": None, "size": 10, "s": 3} | {
        "bg": True,
        "cut": True,
    }
    assert len(rows[7]["cmd"]) == cy.CMD_CHARS and rows[7]["cmd"].endswith("…")
    line = cy.row_line(1, rows[0])
    assert "a_1" in line and "退出 0" in line and "20.0K" in line and "65s" in line
    assert line.lstrip().startswith("1 ") and line.endswith("nmap -p- 10.0.0.5")
    assert "没退出" in cy.row_line(4, rows[5]) and cy.row_line(4, rows[5]).endswith("sleep 999（后台）（输出截断）")
    # 一笔笔记收束它之前的那一段；最后一笔之后的还没记
    closed, tail = cy.segments(rows, NOTES)
    assert closed == [
        {"item": "扫端口", "state": "done", "note": "a_4", "calls": 2, "first": "a_1", "last": "a_3"},
        {"item": "登录", "state": "doing", "note": "a_7", "calls": 1, "first": "a_6", "last": "a_6"},
    ]
    assert [r["id"] for r in tail] == ["a_8", "a_9", "a_10"]
    assert cy.segments(rows, []) == ([], [r for r in rows if r["kind"] == "exec"])  # 一笔都没记：全在尾段


def test_the_two_listings_read_back_what_a_projection_leaves_out():
    """show 的两种列法是账的纯投影：进度账给一览加一个事项的全文；操作清单按序号翻、按事项筛。"""
    rows = _rows()
    got = cy.listed("notes", NOTES, rows)
    assert got["items"] == ["扫端口（做完）", "登录（在做）"] and got["current"] == "登录"
    assert got["constraints"] == ["平台限速：每分钟至多交一次"] and got["item"]["ruled_out"] == ["默认口令 root：不对"]
    assert cy.listed("notes", NOTES, rows, item="扫端口")["item"]["confirmed"] == [
        {"fact": "开着 22 和 8080", "refs": ["a_1"]}
    ]
    assert "item" not in cy.listed("notes", NOTES, rows, item="没有这一项")
    act = cy.listed("activity", NOTES, rows)
    assert act["total"] == 6 and len(act["rows"]) == 6 and [c["item"] for c in act["segments"]] == ["扫端口", "登录"]
    assert act["rows"][0].lstrip().startswith("1 ") and "a_1" in act["rows"][0]
    two = cy.listed("activity", NOTES, rows, rng=(2, 3))
    assert [x.split()[1] for x in two["rows"]] == ["a_3", "a_6"] and two["total"] == 6
    one = cy.listed("activity", NOTES, rows, item="扫端口")  # 只看一个事项：它收束了的那一段
    assert [x.split()[1] for x in one["rows"]] == ["a_1", "a_3"] and [c["note"] for c in one["segments"]] == ["a_4"]
    cur = cy.listed("activity", NOTES, rows, item="登录")  # 还在做的事项：收束了的段，加上最后那段没记的
    assert [x.split()[1] for x in cur["rows"]] == ["a_6", "a_8", "a_9", "a_10"]
    many = [{"id": f"a_{i}", "kind": "exec", "cmd": "ls", "exit": 0, "size": 1, "s": 1} for i in range(1, 100)]
    assert len(cy.listed("activity", [], many)["rows"]) == cy.LEDGER_ROWS  # 缺省给最近的
    assert cy.listed("activity", [], many)["rows"][-1].split()[1] == "a_99"
    assert len(cy.listed("activity", [], many, rng=(1, 99))["rows"]) == cy.LEDGER_ROWS  # 一次至多这么多行


def test_notes_are_read_back_from_the_ledger_in_ledger_order():
    blobs = {
        "h7": cy.note_bytes({"item": "登录", "next": ["读表单"]}, "l_2"),
        "h4": cy.note_bytes({"item": "扫端口", "state": "done"}, "l_1"),
        "hx": b"not json",
    }
    arts = {
        "a_7": {**_note("p1"), "hash": "h7"},
        "a_4": {**_note("p1"), "hash": "h4"},
        "a_5": {**_note("p2"), "hash": "h4"},  # 别题的
        "a_6": {**_note("p1"), "hash": "hx"},  # 读不出来的那一笔跳过，账不因它断
        "a_8": {**_note("p1"), "hash": "gone"},
        "a_1": _exec("p1", "ls"),
    }
    got = cy.notes_of(arts, "p1", lambda h: blobs[h])
    assert got == [
        {"v": 2, "lease": "l_1", "item": "扫端口", "state": "done", "id": "a_4"},
        {"v": 2, "lease": "l_2", "item": "登录", "next": ["读表单"], "id": "a_7"},
    ]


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
        _res("t2", [{"type": "text", "text": "x" * 2100}]),
        _use("t3", "mcp__paoding__checkpoint", {"next": ["交付"]}),
        _res("t3", "{}"),
        _use("t4", "show", {}),
        _res("t4", "{}"),
        _use("t5", "exec", {"cmd": "sleep 999"}),  # 只有调用，没等到结果：不算
    ]
    got = cy.pairs(events, 2, 2000)
    assert [x["tool"] for x in got] == ["mcp__paoding__checkpoint", "show"]
    got = cy.pairs(events, 2, 2000, skip="checkpoint")  # 记笔记的那一次不占位置
    assert [x["tool"] for x in got] == ["exec", "show"]
    assert got[0]["input"] == '{"cmd": "cat big"}'
    assert len(got[0]["result"]) < 2040 and "中间 100 字略" in got[0]["result"]
    assert cy.pairs(events, 10, 2000)[0] == {"tool": "exec", "input": '{"cmd": "ls"}', "result": "a\nb"}
    assert cy.pairs(events, 0, 2000) == []
    # 随工具返回带的、只对上一窗有意义的话不带（软线那一句）；别的键原样
    told = [
        _use("t1", "exec", {}),
        _res("t1", '{"exit_code": 0, "context": "上下文不短了"}'),
        _use("t2", "x", {}),
        _res("t2", "{坏的"),
    ]
    assert [x["result"] for x in cy.pairs(told, 2, 2000, drop=("context",))] == ['{"exit_code": 0}', "{坏的"]
    assert "context" in cy.pairs(told, 2, 2000)[0]["result"]


def test_the_cut_waits_until_the_cli_has_recorded_every_result():
    """工具宿主返回了还不够：CLI 把结果记进对话（事件流里见到 tool_result）才算一对完整，换窗才中断。
    另外还要等事件流静 CARRY_SETTLE_S：到线的回复刚到、调用还没写进事件流时，集合是空的，不能切。"""
    open_uses: set[str] = set()
    se._track_uses(_use("t1", "exec", {}), open_uses)
    se._track_uses(_use("t2", "show", {}), open_uses)
    assert open_uses == {"t1", "t2"}
    se._track_uses(_res("t1", "ok"), open_uses)
    assert open_uses == {"t2"}
    se._track_uses(_res("t2", "{}"), open_uses)
    se._track_uses({"type": "system", "subtype": "init"}, open_uses)
    assert open_uses == set()
    assert se.CARRY_SETTLE_S >= 1.0


def _hearing(**over):
    """会话运行器听运行流水的那一小段（_turn_row）：只要一个在途会话的接续状态，不起真的会话。"""
    from types import SimpleNamespace

    s = SimpleNamespace(carry_size=0, calls=[], carry_lines=cy.lines(0, 0, P), carry_switch=None)
    c = {"s": s, "p": P, "lines": s.carry_lines, "due": None, "asking": False, "n": 0, "calls": 0, "req0": 0, **over}
    runner = object.__new__(se.SessionRunner)
    runner.live = {"l_1": {"carry": c}}

    def hear(tokens, req=1, **row):
        runner._turn_row("p1", {"kind": "turn", "lease": "l_1", "req": req, "in": tokens, **row})

    return runner, s, c, hear


def test_turn_rows_set_the_size_and_only_a_request_past_the_hard_line_is_due():
    runner, s, c, hear = _hearing()
    hear(70_000)
    assert s.carry_size == 70_000 and c["due"] is None  # 过了软线：只记大小（下一笔笔记据此换窗）
    runner._turn_row("p1", {"kind": "turn", "lease": "l_1", "req": 2, "status": 429})  # 挡在门口的请求没有用量
    runner._turn_row("p1", {"kind": "tool", "lease": "l_1"})
    runner._turn_row("p1", {"kind": "turn", "lease": "l_9", "req": 2, "in": 999_999})  # 别的会话的
    assert s.carry_size == 70_000 and c["due"] is None
    hear(96_000, req=3)
    assert c["due"] == 96_000
    hear(120_000, req=4)
    assert c["due"] == 96_000 and s.carry_size == 120_000  # 已经到线：等会话运行器换，不重复置
    _, s, c, hear = _hearing(asking=True)
    hear(120_000)
    assert c["due"] is None  # 正在请模型补一笔的那一轮：不再置


def test_after_a_switch_stale_rows_are_ignored_and_the_gap_is_kept():
    """换窗之后：上一窗发出去、这时才回来的请求不算在新窗口头上（中断时模型那一头往往正在途）；两次硬线换窗
    之间至少隔 min_gap_calls 次工具调用；新窗口一次工具调用都没有就又到硬线，这个会话不再换窗。"""
    runner, s, c, hear = _hearing(n=1, calls=10, req0=40)
    s.calls = [None] * 10
    hear(120_000, req=40)  # 上一窗的
    assert s.carry_size == 0 and c["due"] is None and runner.live["l_1"]["carry"] is c
    s.calls = [None] * 12  # 换窗后调了 2 次工具
    hear(120_000, req=43)
    assert s.carry_size == 120_000 and c["due"] is None  # 刚换过：先不换
    s.calls = [None] * (10 + P["min_gap_calls"])
    hear(120_000, req=47)
    assert c["due"] == 120_000
    runner, s, c, hear = _hearing(n=1, calls=10, req0=40)
    s.calls, s.carry_switch = [None] * 10, "soft"
    hear(120_000, req=41)  # 新窗口自己的第一次请求就到硬线
    assert runner.live["l_1"]["carry"] is None and s.carry_lines is None and s.carry_switch is None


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


# ---------------------------------------------------------------- 纯函数：投影

NOW = {
    "jobs": [{"job": "j_1", "state": "running"}],
    "workspace": {"entries": ["/workspace/a.py 12", "/workspace/out/"]},
    "recent": [{"tool": "mcp__paoding__exec", "input": '{"cmd": "hydra -l admin 10.0.0.5"}', "result": "0 valid"}],
}


def _project(kind="hard", n=2, notes=NOTES, rows=None, p=P, **now):
    return cy.project(kind=kind, n=n, notes=notes, rows=_rows() if rows is None else rows, p=p, **{**NOW, **now})


def test_the_projection_is_a_pure_function_of_the_ledger():
    """读数：新窗口的接续内容是账的确定性投影。入参只有账（笔记链、活动清单）与三样现状；没有模型、没有时钟、
    没有随机：同一段账投两次逐字节相同。"""
    carried, text = _project()
    assert (carried, text) == _project() and json.dumps(carried, sort_keys=True) == json.dumps(
        _project()[0], sort_keys=True
    )
    assert carried == {
        "v": 2,
        "kind": "hard",
        "current": "登录",
        "items": [{"item": "扫端口", "state": "done", "notes": 1}, {"item": "登录", "state": "doing", "notes": 1}],
        "notes": 2,
        "calls": 6,
        "shown": {"facts": 1, "activity": 3, "pairs": 1},
        "omitted": {},
        "chars": len(text),
    }
    want = [  # 成文的次序：按读的顺序
        "# ⑧ 接续（第 2 次）\n",
        "之前的对话不在这个窗口里。租约、预算、执行环境与工作区都没换。",
        "## 事项\n- [做完] 扫端口：开着 22 和 8080（a_1）\n- [在做] 登录：下一步：读 /login 的表单\n"
        "上一窗停在「登录」，还在做。做完的不要重做，交过的不要重交。\n",
        "## 运行中记下的约束（一直要守）\n- 平台限速：每分钟至多交一次\n",
        "## 登录：已确认（留档编号系统核过）\n- 登录页在 /login（a_6）\n",
        "## 登录：排除了的路\n- 默认口令 root：不对\n",
        "## 登录：下一步\n- 读 /login 的表单\n",
        "## 登录：在途的事\n- 后台爆破 j_1\n",
        "## 登录：没解决的疑问\n- 为什么 443 不通\n",
        "## 登录：没核实的说法（没有有效的留档编号，不能当事实用）\n- 口令可能是 admin（没带留档编号）\n",
        "## 最近的操作（上一笔笔记之后的 3 次命令：序号、编号、结束、输出大小、用时、命令首行）\n",
        "sleep 999（后台）（输出截断）\n",
        "## 上一窗最后几次调用的原文\n### mcp__paoding__exec\n入参：",
        '## 后台任务\n- {"job":"j_1","state":"running"}\n',
        "## 更早的各段（每段由一笔笔记收束）\n- 扫端口（做完）：2 次命令，a_1 到 a_3，笔记 a_4\n"
        "- 登录（在做）：1 次命令，a_6 到 a_6，笔记 a_7\n",
        "## 别的事项记下的事实\n- 〔扫端口〕开着 22 和 8080（a_1）\n",
        "## 工作区\n/workspace/a.py 12\n/workspace/out/\n",
        "## 找回\n- show artifact=a_… range=[起, 止]",
    ]
    at = [text.find(w) for w in want]
    assert -1 not in at and at == sorted(at), [w for w, i in zip(want, at, strict=True) if i < 0]
    # 最近的操作带全局序号（show list=activity range 用的同一个号）
    assert [ln.split()[:2] for ln in text.splitlines() if ln.split()[1:2] in (["a_8"], ["a_9"], ["a_10"])] == [
        ["4", "a_8"],
        ["5", "a_9"],
        ["6", "a_10"],
    ]
    assert len(text) <= P["landing_chars"]


def test_what_a_projection_carries_depends_on_why_the_window_changed():
    closing = [*NOTES, {"id": "a_11", "state": "dropped", "ruled_out": ["口令爆不出来"]}]
    rows = [*_rows(), {"id": "a_11", "kind": "note"}]
    carried, text = _project("topic", 3, closing, rows)
    # 切题：上一窗的原文不带（那件事了结了），事项一览说清哪些做完、哪些放下
    assert carried["current"] is None and carried["shown"]["pairs"] == 0 and "## 上一窗最后几次调用的原文" not in text
    assert "- [放下] 登录：口令爆不出来\n" in text
    assert "上一窗最后一笔把一个事项记成了做完或放下，接下来做还没做完的。" in text
    assert "系统换了这个干净的窗口" in text and "## 登录：已确认" not in text
    assert "## 别的事项记下的事实\n- 〔扫端口〕开着 22 和 8080（a_1）\n- 〔登录〕登录页在 /login（a_6）\n" in text
    # 新起的会话接上：同一个函数，只是标题与来由不同
    carried, text = _project("start", 0)
    assert text.startswith("# ⑧ 接续（接着之前的会话）\n这是这个任务上新起的一个会话，之前的会话已经结束；")
    assert carried["kind"] == "start" and "## 登录：已确认" in text
    # 一笔笔记都没有：只有系统从账里取的（活动清单、上一窗的原文、现状），照样接得上
    bare = [r for r in _rows() if r["kind"] == "exec"]
    carried, text = _project("hard", 1, [], bare)
    assert carried["notes"] == 0 and carried["items"] == [] and carried["current"] is None
    assert "进度账里还没有笔记，下面只有系统记下的操作。" in text and "## 事项" not in text
    assert "## 最近的操作（上一笔笔记之后的 6 次命令" in text and "## 上一窗最后几次调用的原文" in text
    # 最后一笔之后又跑了命令、那一笔把事项了结了：说清还没记
    carried, text = _project("hard", 3, closing, [*rows, {**_rows()[0], "id": "a_12"}])
    assert "最后一笔笔记之后又跑了 1 次命令（见下面最近的操作），还没记是哪个事项。" in text
    assert carried["shown"]["pairs"] == 1  # 还在接着做：带原文
    # 别的事项还没做完（搁着没收束）：它排除过的路不在这个窗口里，提醒回去之前先读它的笔记；没有这样的事项就不说
    back = "回到别的事项之前，先 show list=notes item=事项名 看它排除过什么、下一步是什么。"
    aside = [*NOTES, {"id": "a_11", "item": "提权", "next": ["找 suid"]}]
    assert (
        back in _project("soft", 2, aside, rows)[1]
        and "- [在做] 登录：下一步：读 /login 的表单\n" in _project("soft", 2, aside, rows)[1]
    )
    assert back not in _project("soft", 2)[1] and back not in _project("topic", 3, closing, rows)[1]


def test_the_projection_stays_inside_the_landing_budget_and_says_what_it_left_out():
    facts = [{"fact": f"第 {i} 条事实：" + "证" * 60, "refs": [f"a_{100 + i}"]} for i in range(40)]
    notes = [*NOTES, {"id": "a_20", "item": "登录", "confirmed": facts}]
    execs = [
        {"id": f"a_{200 + i}", "kind": "exec", "cmd": f"probe {i}", "exit": 0, "size": 9, "s": 1} for i in range(80)
    ]
    rows = [*_rows(), {"id": "a_20", "kind": "note"}, *execs]
    for budget in (32_000, 4_000, 1_500):
        carried, text = _project("soft", 1, notes, rows, {**P, "landing_chars": budget})
        assert len(text) <= budget and carried["chars"] == len(text)
        assert "- [在做] 登录：下一步：读 /login 的表单\n" in text  # 事项一览整栏在，不靠后面让
        assert "## 找回\n" in text
    carried, text = _project("soft", 1, notes, rows, {**P, "landing_chars": 4_000})
    left = carried["omitted"]
    assert left["confirmed"] > 0 and carried["shown"]["facts"] + left["confirmed"] == 41
    assert f"（更早的 {left['confirmed']} 条没列：show list=notes）" in text
    assert "第 39 条事实" in text and "第 0 条事实" not in text  # 装不下时留最近的
    assert left["activity"] >= 80 - P["activity_tail"] and "次没列：show list=activity）" in text
    assert "probe 79" in text and "probe 0\n" not in text
    # 预算够的时候：操作清单只给尾部 activity_tail 行，别的都在
    carried, text = _project("soft", 1, notes, rows)
    assert carried["shown"] == {"facts": 41, "activity": P["activity_tail"], "pairs": 1}
    assert carried["omitted"] == {"activity": 80 - P["activity_tail"]}  # 那一笔之后的 80 条里更早的


def test_a_carry_package_holds_everything_the_new_window_was_given():
    carried, text = _project()
    pkg = cy.package(
        n=2,
        lease="l_7",
        mode="notes",
        kind="hard",
        tokens=100_000,
        trigger=96_000,
        carried=carried,
        system="S",
        user="U",
    )
    assert pkg == {
        "carry": 2,
        "lease": "l_7",
        "mode": "notes",
        "kind": "hard",
        "trigger": {"tokens": 100_000, "line": 96_000},
        "carried": carried,
        "system": "S",
        "user": "U",
    }
    assert cy.as_bytes(pkg) == cy.as_bytes(json.loads(cy.as_bytes(pkg)))  # 确定性 JSON


def test_the_checkpoint_tool_and_the_two_listings_are_only_given_when_the_fire_is_on():
    """与 grant_tool 同一做法：关着（缺省）时工具面、工具说明与参数 Schema 一字不变，所以分量账也一字不变。"""
    base = current()
    _, off = pk.surface(base, "solve", task_env=True)
    _, on = pk.surface(CarryView(base), "solve", task_env=True)
    _, closed = pk.surface(CarryView(base, on=False), "solve", task_env=True)
    _, old_face = pk.surface(
        CarryView(base, h3=False), "solve", task_env=True
    )  # H3 是此刻功法里那一版：没有 carry_tool
    _, not_cont = pk.surface(CarryView(base), "solve")  # 不是做完模型
    assert "checkpoint" not in off and closed == off and old_face == off and "checkpoint" not in not_cont
    assert on == (*off, "checkpoint")
    order = tuple(member()["order"])
    plain = {t["name"]: t for t in tl.tool_schemas(off, order, task_env=True)}
    lit = {t["name"]: t for t in tl.tool_schemas(on, order, task_env=True)}
    assert set(lit) == {*plain, "checkpoint"}
    assert {k: v for k, v in lit.items() if k not in ("show", "checkpoint")} == {
        k: v for k, v in plain.items() if k != "show"
    }
    show, was = lit["show"]["inputSchema"]["properties"], plain["show"]["inputSchema"]["properties"]
    assert show["list"]["enum"] == [*was["list"]["enum"], "activity", "notes"] and "item" in show
    assert "activity" not in was["list"]["enum"] and "item" not in was
    assert lit["show"]["description"].startswith(plain["show"]["description"])
    note = lit["checkpoint"]["inputSchema"]["properties"]
    assert set(note) == {"item", "state", *cy.COLUMNS} and note["state"]["enum"] == list(cy.STATES)


# ---------------------------------------------------------------- 会话运行器：假 CLI 剧本


def _rigged(tmp_path, upstream, monkeypatch, view):  # noqa: F811
    """view 为真：功法用测试里的替身 CarryView（参数可改）；为假：不换，题开在哪一版功法下就用哪一版。"""
    g, r = make(tmp_path, upstream)
    r.envs = HookEnvs(g, r.blobs)
    r.cfg.task_envs = r.envs
    r.cfg.wall_clock = lambda: g.state["now"]
    tel = Telemetry(tmp_path / "telemetry")
    r.cfg.telemetry = r.proxy.telemetry = tel
    r.window = 0  # 档案没登记窗口（真跑里别家模型就是这样）：三条线照样有
    r.cfg.resolve_model = lambda role, want: {
        "name": "m",
        "model": "claude-sonnet-5-5",
        **({"context_window": r.window} if r.window else {}),
    }
    if view:
        r.view = CarryView(current())
        monkeypatch.setattr(se, "for_problem", lambda problem: r.view)
        monkeypatch.setattr(pk, "for_problem", lambda problem: r.view)
    envs = []
    command = r.cfg.binding.command

    def spy(plan):
        argv, env = command(plan)
        envs.append(env)
        return argv, env

    monkeypatch.setattr(r.cfg.binding, "command", spy)
    r.envs_seen = envs
    upstream.usage.update(SMALL)
    # 跑到 exec 的命令里带这些字时，上游的用量改成那一档（之后的每次请求都是它，直到换窗或再改）
    r.envs.hooks.update(
        mid=lambda: upstream.usage.update(MID),
        soft=lambda: upstream.usage.update(SOFT),
        grow=lambda: upstream.usage.update(HARD),
    )
    yield g, r
    r.close()


@pytest.fixture
def rig(tmp_path, upstream, monkeypatch):  # noqa: F811
    yield from _rigged(tmp_path, upstream, monkeypatch, view=True)


@pytest.fixture
def arm_rig(carry_arm, tmp_path, upstream, monkeypatch):  # noqa: F811
    """不借替身：此刻的功法就是存档里打开这一件的那条臂（实战经环境变量指的那一份），题开在它下面。"""
    yield from _rigged(tmp_path, upstream, monkeypatch, view=False)


def windows(r, upstream, script, *nxt, usage=SMALL):  # noqa: F811
    """换窗的那一刻（运行流水记下 carry）：上游的用量收回来（新窗口是小的），剧本的首轮步骤换成下一个窗口要跑的
    （新窗口是新的会话标识，假 CLI 跑的是 steps 那一份）。nxt：之后各个窗口的步骤，按序。"""
    left = [list(x) for x in nxt]

    def on_row(pid, row):
        if row.get("kind") != "session" or row.get("event") != "carry" or row.get("trigger") == "start":
            return
        upstream.usage.update(usage)
        doc = json.loads(script.read_text())
        doc["steps"] = left.pop(0) if left else []
        script.write_text(json.dumps(doc))

    r.cfg.telemetry.listen(on_row)


def _blob(g, r, ref):
    return r.blobs.get(g.state["artifacts"][ref]["hash"])


def _carry_rows(tmp_path):
    rows = [json.loads(x) for x in (tmp_path / "telemetry" / "p1.jsonl").read_text().splitlines()]
    return [x for x in rows if x["kind"] == "session" and x.get("event") == "carry"]


def _ledger_notes(g, r):
    return cy.notes_of(g.state["artifacts"], "p1", lambda h: bytes(r.blobs.get(h)))


def _sids(rec):
    return [e["session_id"] for e in rec.events if e.get("subtype") == "init"]


def _calls(g, r, rec):
    """工具宿主记下的每次调用（不靠 CLI 的事件流）。"""
    return json.loads(_blob(g, r, rec.transcript_ref))["tool_calls"]


def run(cmd):
    return {"tool": EXEC, "input": {"cmd": cmd}}


def note(**kw):
    return {"tool": CHECKPOINT, "input": kw}


FACTS = [
    {"fact": "echo seen 跑过了", "refs": ["$r0.artifact"]},
    {"fact": "听说端口是 8080"},
    {"fact": "编号写错了", "refs": ["a_nope"]},
]
UNVERIFIED = [("听说端口是 8080", "没带留档编号"), ("编号写错了", "a_nope 不存在")]


def test_a_note_is_checked_on_the_spot_registered_and_chained(rig):
    """随时记一笔：当场核编号，核不过的在这次返回里就说；每一笔登记为留档，指向上一笔。窗口还小时记了也不换窗。"""
    g, r = rig
    r.script(
        [
            run("echo seen"),
            note(
                item="算 6 乘 7",
                confirmed=FACTS,
                ruled_out=["换端口重试：没有用"],
                constraints=["每分钟至多交一次"],
                next=["交付 42"],
            ),
            note(state="done", next=[]),  # 不写 item：沿用上一笔的；地板之下，了结了也不换窗
            note(notes="随手写的"),
            ANSWER,
        ]
    )
    lease = lease_solve(g)
    rec = r.run(lease)
    assert rec.release["outcome"] == "done" and rec.carries == [] and len(prompts(r)) == 1
    ran, first, second, bad, _ = results(rec)
    assert first["ok"] is True and first["items"] == ["算 6 乘 7（在做）"] and first["detail"] == "记下了，接着做。"
    assert [(x["fact"], x["why"]) for x in first["unverified"]] == UNVERIFIED
    assert second["items"] == ["算 6 乘 7（做完）"] and second["detail"] == "记下了，接着做。"
    assert bad["ok"] is False and bad["code"] == "schema_error" and "checkpoint 只收" in bad["detail"]
    arts = g.state["artifacts"]
    one, two = (arts[first["noted"]], arts[second["noted"]])
    assert one["class"] == two["class"] == "authored" and one["media_type"] == two["media_type"] == cy.NOTE_MEDIA
    assert not one.get("parents") and two["parents"] == [first["noted"]]  # 成链
    assert json.loads(_blob(g, r, first["noted"])) == {
        "v": 2,
        "lease": lease,
        "item": "算 6 乘 7",
        "confirmed": [{"fact": "echo seen 跑过了", "refs": [ran["artifact"]]}],
        "unverified": [
            {"fact": f, "refs": refs, "why": why} for (f, why), refs in zip(UNVERIFIED, ([], ["a_nope"]), strict=True)
        ],
        "ruled_out": ["换端口重试：没有用"],
        "constraints": ["每分钟至多交一次"],
        "next": ["交付 42"],
    }
    assert json.loads(_blob(g, r, second["noted"])) == {"v": 2, "lease": lease, "state": "done", "next": []}
    (item,) = cy.fold(_ledger_notes(g, r))["items"]
    assert item["state"] == "done" and item["next"] == [] and item["notes"] == [first["noted"], second["noted"]]


def test_closing_an_item_switches_to_a_clean_window(rig, upstream, tmp_path):  # noqa: F811
    """读数：按事项隔离。模型把一个事项记成做完，上下文过了地板：就地换一个干净的窗口（串行的一题一窗）。
    新窗口知道哪件做完了，不带上一窗的原文。"""
    g, r = rig
    script = r.script(
        [
            run("echo seen"),
            run("echo mid"),
            run("echo after"),  # 这一次请求的上下文 3 万：过了地板，没到软线
            note(item="第一题", state="done", confirmed=[{"fact": "第一题的答案是 42", "refs": ["$r0.artifact"]}]),
            {"hang": 20},  # 这一笔收下了：会话运行器在这里中断，换窗口
        ]
    )
    windows(r, upstream, script, [ANSWER])
    lease = lease_solve(g)
    rec = r.run(lease)
    assert rec.release["outcome"] == "done", rec.release
    (ref,) = rec.carries
    pkg = json.loads(_blob(g, r, ref))
    assert (pkg["carry"], pkg["mode"], pkg["kind"]) == (1, "notes", "topic")
    assert pkg["trigger"] == {"tokens": 30_000, "line": 24_000}
    said = next(c["result"] for c in _calls(g, r, rec) if c["tool"] == "checkpoint")
    assert said["detail"].startswith("记下了。不要再调用别的工具，直接结束这一轮")
    seen = next(c["result"]["artifact"] for c in _calls(g, r, rec) if c["tool"] == "exec")
    text = pkg["user"]
    assert "# ⑧ 接续（第 1 次）\n上一个窗口把一个事项记成了做完或放下，系统换了这个干净的窗口；" in text
    assert f"- [做完] 第一题：第一题的答案是 42（{seen}）\n" in text
    assert "做完的不要重做，交过的不要重交。" in text and "## 上一窗最后几次调用的原文" not in text
    assert "- 第一题（做完）：3 次命令" in text
    assert pkg["carried"]["current"] is None and pkg["carried"]["shown"]["pairs"] == 0
    assert _sids(rec) == [be.session_uuid(lease), be.session_uuid(lease, 1)]  # 同一个租约，新的会话标识
    assert prompts(r) == [prompts(r)[0], text]  # 没有请模型写任何东西：直接换
    (row,) = _carry_rows(tmp_path)
    assert (row["status"], row["trigger"], row["tokens"]) == ("notes", "topic", 30_000)
    assert row["landing"] == pkg["carried"]["chars"] and row["lease"] == lease
    assert all(COMPACT_ENV not in e for e in r.envs_seen)  # 没登记窗口：不去动 CLI 的压缩线


def test_a_later_note_does_not_cancel_a_switch_that_is_already_due(rig, upstream):  # noqa: F811
    """一笔笔记要换窗，模型没停手、接着又记了一笔（开下一个事项）：窗照换，两笔都在账里，第二笔的返回也请它停手。"""
    g, r = rig
    script = r.script(
        [
            run("echo seen"),
            run("echo mid"),
            run("echo after"),
            note(item="第一题", state="done"),
            note(item="第二题", next=["先读题"]),
            {"hang": 20},
        ]
    )
    windows(r, upstream, script, [ANSWER])
    rec = r.run(lease_solve(g))
    assert rec.release["outcome"] == "done", rec.release
    (ref,) = rec.carries
    pkg = json.loads(_blob(g, r, ref))
    assert (pkg["kind"], pkg["carried"]["current"]) == ("topic", "第二题")
    said = [c["result"]["detail"] for c in _calls(g, r, rec) if c["tool"] == "checkpoint"]
    assert len(said) == 2 and all(x.startswith("记下了。不要再调用别的工具") for x in said)
    assert "- [做完] 第一题" in pkg["user"] and "先读题" in pkg["user"]


def test_past_the_soft_line_the_agent_is_told_once_and_its_next_note_switches(rig, upstream, tmp_path):  # noqa: F811
    g, r = rig
    script = r.script(
        [
            run("echo seen"),
            run("echo soft"),
            run("echo after"),  # 这一次请求的上下文 7 万：过了软线，没到硬线
            run("echo again"),
            note(item="第一题", confirmed=[{"fact": "echo seen 跑过了", "refs": ["$r0.artifact"]}], next=["交付 42"]),
            {"hang": 20},
        ]
    )
    windows(r, upstream, script, [run("echo fresh"), ANSWER])
    lease = lease_solve(g)
    rec = r.run(lease)
    assert rec.release["outcome"] == "done", rec.release
    calls = _calls(g, r, rec)
    told = [c["result"].get("context") for c in calls]
    assert told == [None, None, P["nudge"], None, None, None, None]  # 每个窗口只说一次；新窗口是小的，不说
    (ref,) = rec.carries
    pkg = json.loads(_blob(g, r, ref))
    assert (pkg["mode"], pkg["kind"]) == ("notes", "soft") and pkg["trigger"] == {"tokens": 70_000, "line": 64_000}
    text = pkg["user"]
    assert "上一窗停在「第一题」，还在做。" in text and "## 第一题：下一步\n- 交付 42\n" in text
    # 还在做同一件事：带上一窗最后几次调用的原文（记笔记的那一次不占位置）
    assert pkg["carried"]["shown"]["pairs"] == 3 and "echo soft" in text.split("## 上一窗最后几次调用的原文")[1]
    assert "echo seen" not in text.split("## 上一窗最后几次调用的原文")[1].split("## ")[0]
    (row,) = _carry_rows(tmp_path)
    assert (row["status"], row["trigger"], row["tokens"]) == ("notes", "soft", 70_000)


FIRST = [
    run("echo seen"),
    run("echo grow"),
    run("echo after"),  # 这一次请求的上下文 10 万：过了硬线
    {"hang": 20},  # 工具不在途：会话运行器在这里中断
]
ASKED = [  # 硬线、最近没记过笔记：会话运行器请模型补一笔的那一轮
    run("echo again"),
    note(item="算 6 乘 7", confirmed=FACTS, ruled_out=["换端口重试：没有用"], next=["交付 42"]),
    {"hang": 20},  # 这一笔收下了：中断，换窗口
]


def test_every_confirmed_fact_in_a_carry_package_has_a_checked_ref(rig, upstream, tmp_path):  # noqa: F811
    g, r = rig
    script = r.script(FIRST, resumes=[ASKED])
    windows(r, upstream, script, [ANSWER])
    lease = lease_solve(g)
    rec = r.run(lease)
    assert rec.release["outcome"] == "done", rec.release
    (ref,) = rec.carries
    pkg = json.loads(_blob(g, r, ref))
    assert (pkg["carry"], pkg["mode"], pkg["kind"], pkg["lease"]) == (1, "notes", "hard", lease)
    assert pkg["trigger"] == {"tokens": 100_000, "line": 96_000}
    # 读数：带进新窗口的已确认事实，每一条都带留档编号、每个编号系统都核过 = 100%；核不过的全在未核实一栏，没丢
    (item,) = cy.fold(_ledger_notes(g, r))["items"]
    assert item["confirmed"] and all(
        f["refs"] and all(cy.ref_why(g.state["artifacts"], "p1", x) is None for x in f["refs"])
        for f in item["confirmed"]
    )
    assert [f["fact"] for f in item["confirmed"]] == ["echo seen 跑过了"]
    assert [(f["fact"], f["why"]) for f in item["unverified"]] == UNVERIFIED
    text = pkg["user"]
    again = next(c["result"]["artifact"] for c in _calls(g, r, rec) if c["args"].get("cmd") == "echo again")
    assert f"## 算 6 乘 7：已确认（留档编号系统核过）\n- echo seen 跑过了（{again}）\n" in text
    assert (
        "## 算 6 乘 7：没核实的说法（没有有效的留档编号，不能当事实用）\n"
        "- 听说端口是 8080（没带留档编号）\n- 编号写错了（a_nope 不存在）\n"
    ) in text
    confirmed = text.split("已确认（留档编号系统核过）\n")[1].split("\n## ")[0]
    assert "8080" not in confirmed and "编号写错了" not in confirmed
    assert "## 算 6 乘 7：排除了的路\n- 换端口重试：没有用\n" in text and "## 算 6 乘 7：下一步\n- 交付 42\n" in text
    # 模型在工具返回里当场看到了哪几条没核过；硬线那一轮收下即换
    back = next(c["result"] for c in _calls(g, r, rec) if c["tool"] == "checkpoint")
    assert [(x["fact"], x["why"]) for x in back["unverified"]] == UNVERIFIED
    assert back["detail"].startswith("记下了。不要再调用别的工具") and back["items"] == ["算 6 乘 7（在做）"]
    # 系统从账里取的：四条命令都由那一笔收束；这个窗口最后三次调用的原文（硬线那一轮里跑的也算，checkpoint 不占）
    assert "- 算 6 乘 7（在做）：4 次命令" in text and pkg["carried"]["calls"] == 4
    tail = text.split("## 上一窗最后几次调用的原文\n")[1].split("\n## ")[0]
    assert [x in tail for x in ("echo seen", "echo grow", "echo after", "echo again")] == [False, True, True, True]
    assert P["nudge"] not in text  # 软线那一句是说给上一窗的：不带进新窗口
    assert pkg["carried"]["shown"] == {"facts": 1, "activity": 0, "pairs": 3}
    # 运行流水：一条 session event=carry，带来由与大小
    (row,) = _carry_rows(tmp_path)
    assert (row["status"], row["trigger"], row["tokens"], row["lease"]) == ("notes", "hard", 100_000, lease)
    assert row["landing"] == pkg["carried"]["chars"] <= P["landing_chars"]


def test_a_carry_package_replays_byte_for_byte(rig, upstream):  # noqa: F811
    g, r = rig
    script = r.script(FIRST, resumes=[ASKED])
    windows(r, upstream, script, [ANSWER])
    lease = lease_solve(g)
    rec = r.run(lease)
    (ref,) = rec.carries
    data = _blob(g, r, ref)
    pkg = json.loads(data)
    assert cy.as_bytes(pkg) == data  # 确定性 JSON
    art = g.state["artifacts"][ref]
    assert art["class"] == "authored" and art["media_type"] == cy.MEDIA_TYPE
    assert art["parents"] == [rec.package_ref]  # 成链：第一份指开起时的任务包
    # 回放：换窗那一刻模型拿到的全部内容就是包里的两样，逐字节
    assert pkg["system"] == system_md(r, lease)  # 新窗口的系统提示词（只换了一次，文件里就是它）
    said = prompts(r)
    assert said[-1] == pkg["user"]  # 新窗口的首条消息
    assert said[-2] == P["ask"]  # 之前那一轮：请模型补一笔（硬线、最近没记过）
    assert pkg["user"].endswith(P["resume"] + "\n")
    assert "# ⑧ 接续（第 1 次）" in pkg["user"] and "# ⑥ 焦点" in pkg["user"]
    # 新窗口是新的会话标识（不 --resume 旧的那一个），同一个租约
    sids = _sids(rec)
    assert sids[0] == be.session_uuid(lease) and sids[-1] == be.session_uuid(lease, 1)
    # 稳定前缀（①–④）与开起时逐字节相同：换窗不打乱缓存
    first = json.loads(_blob(g, r, rec.package_ref))
    assert pkg["system"].startswith("# ① 角色\n") and first["problem_brief"] in pkg["system"]
    # “⑧ 接续”一节由账重算得出：拿登记那一刻之前的账（笔记链、执行留档）再投一次，逐字节就是包里的那一节
    before = {k: v for k, v in g.state["artifacts"].items() if cy.seq(k) < cy.seq(ref)}
    new_window = [i for i, e in enumerate(rec.events) if e.get("subtype") == "init"][-1]
    carried, text = cy.project(
        kind="hard",
        n=1,
        notes=cy.notes_of(before, "p1", lambda h: bytes(r.blobs.get(h))),
        rows=cy.activity(before, "p1"),
        jobs=[],
        workspace=cy.listing(r.cfg.root / "tasks" / "p1" / "workspace"),
        recent=cy.pairs(
            rec.events[:new_window], P["recent_pairs"], P["pair_chars"], skip="checkpoint", drop=("context",)
        ),
        p=P,
    )
    assert carried == pkg["carried"] and pkg["user"].endswith(f"\n{text}\n{P['resume']}\n")
    # 会话记录按序列出接续包
    transcript = json.loads(_blob(g, r, rec.transcript_ref))
    assert transcript["carries"] == [ref]


def test_a_recent_note_at_the_hard_line_switches_without_asking(rig, upstream, tmp_path):  # noqa: F811
    """到硬线时最近记过笔记（ask_fresh_calls 次调用之内）：进度账是新的，不再问，直接换。"""
    g, r = rig
    script = r.script(
        [
            run("echo seen"),
            note(item="甲", confirmed=[{"fact": "echo seen 跑过了", "refs": ["$r0.artifact"]}], next=["再跑一次"]),
            run("echo grow"),
            run("echo after"),
            {"hang": 20},
        ]
    )
    windows(r, upstream, script, [ANSWER])
    rec = r.run(lease_solve(g))
    assert rec.release["outcome"] == "done", rec.release
    (ref,) = rec.carries
    pkg = json.loads(_blob(g, r, ref))
    assert (pkg["mode"], pkg["kind"]) == ("notes", "hard")
    assert P["ask"] not in prompts(r) and prompts(r)[-1] == pkg["user"]
    text = pkg["user"]
    assert "## 最近的操作（上一笔笔记之后的 2 次命令" in text and "- 甲（在做）：1 次命令" in text
    assert pkg["carried"]["shown"] == {"facts": 1, "activity": 2, "pairs": 3}


def test_the_archived_arm_turns_it_on_end_to_end(arm_rig, upstream, tmp_path):  # noqa: F811
    """真的功法路径，不借替身：环境变量指到存档里那条臂，这道题按它跑；工具面有 checkpoint，记一笔、
    到硬线、换窗、接续包登记进账——与上面各条用替身量的是同一回事。"""
    g, r = arm_rig
    assert for_problem(g.state["problems"]["p1"]).digest == CARRY_ARM  # 这道题用的就是那条臂
    script = r.script(
        [
            run("echo seen"),
            note(item="甲", confirmed=[{"fact": "echo seen 跑过了", "refs": ["$r0.artifact"]}], next=["再跑一次"]),
            run("echo grow"),
            run("echo after"),
            {"hang": 20},
        ]
    )
    windows(r, upstream, script, [ANSWER])
    rec = r.run(lease_solve(g))
    assert rec.release["outcome"] == "done", rec.release
    assert CHECKPOINT in next(e for e in rec.events if e.get("subtype") == "init")["tools"]
    (ref,) = rec.carries
    pkg = json.loads(_blob(g, r, ref))
    assert (pkg["carry"], pkg["mode"], pkg["kind"]) == (1, "notes", "hard")
    assert prompts(r)[-1] == pkg["user"] and "- [在做] 甲：下一步：再跑一次" in pkg["user"]
    assert [x["trigger"] for x in _carry_rows(tmp_path)] == ["hard"]
    (n,) = _ledger_notes(g, r)
    assert n["item"] == "甲" and g.state["artifacts"][ref]["media_type"] == cy.MEDIA_TYPE


def test_without_any_note_the_package_is_mechanical_and_the_loop_goes_on(rig, upstream, tmp_path):  # noqa: F811
    """模型一笔都不记（问了也不记）：新窗口里只有系统从账里取的，操作清单与最近的原文照带，循环不断。"""
    g, r = rig
    script = r.script(FIRST, resumes=[[{"say": "没什么可记的。"}]])
    windows(r, upstream, script, [ANSWER])
    rec = r.run(lease_solve(g))
    assert rec.release["outcome"] == "done", rec.release
    (ref,) = rec.carries
    pkg = json.loads(_blob(g, r, ref))
    assert (pkg["mode"], pkg["kind"]) == ("mechanical", "hard") and prompts(r)[1] == P["ask"]
    text = pkg["user"]
    assert "进度账里还没有笔记，下面只有系统记下的操作。" in text and "## 事项" not in text
    assert "## 最近的操作（上一笔笔记之后的 3 次命令" in text and "echo after" in text
    assert pkg["carried"]["shown"] == {"facts": 0, "activity": 3, "pairs": 3}
    (row,) = _carry_rows(tmp_path)
    assert (row["status"], row["trigger"]) == ("mechanical", "hard")


def test_an_agent_that_ignores_the_ask_is_not_waited_on_forever(rig, upstream):  # noqa: F811
    """请它补一笔，它不理会、接着调别的工具：到 ask_calls 次就不等了，照样换；那几次调用的原文也带过去。"""
    g, r = rig
    script = r.script(FIRST, resumes=[[run("echo a"), run("echo b"), run("echo c"), {"hang": 20}]])
    windows(r, upstream, script, [ANSWER])
    rec = r.run(lease_solve(g))
    assert rec.release["outcome"] == "done", rec.release
    (ref,) = rec.carries
    pkg = json.loads(_blob(g, r, ref))
    assert (pkg["mode"], pkg["kind"]) == ("mechanical", "hard") and pkg["carried"]["calls"] == 6
    tail = pkg["user"].split("## 上一窗最后几次调用的原文\n")[1].split("\n## ")[0]
    assert all(x in tail for x in ("echo a", "echo b", "echo c")) and "echo after" not in tail


def test_a_new_session_starts_from_the_same_projection(rig, upstream, tmp_path):  # noqa: F811
    """读数：新起的会话接得上。上一个会话没交付就结束了（被收、崩了、换了租约）；下一个会话开局拿到的是同一个
    投影函数对同一本账算出来的现状，登记为接续包。账里什么都没有的第一个会话没有这一节。"""
    g, r = rig
    r.script(
        [
            run("echo seen"),
            note(
                item="甲",
                confirmed=[{"fact": "echo seen 跑过了", "refs": ["$r0.artifact"]}],
                constraints=["每分钟至多交一次"],
                next=["交付 42"],
            ),
            run("echo later"),
        ],
        resumes=[],
    )
    first = r.run(lease_solve(g))
    assert first.release["outcome"] == "nothing" and first.carries == [] and "# ⑧" not in prompts(r)[0]
    r.script([ANSWER])
    lease = lease_solve(g, key="s2")
    rec = r.run(lease)
    assert rec.release["outcome"] == "done", rec.release
    (ref,) = rec.carries
    pkg = json.loads(_blob(g, r, ref))
    assert (pkg["carry"], pkg["mode"], pkg["kind"], pkg["lease"]) == (0, "notes", "start", lease)
    assert g.state["artifacts"][ref]["parents"] == [rec.package_ref]
    assert prompts(r) == [pkg["user"]] and pkg["system"] == system_md(r, lease)
    text = pkg["user"]
    assert "# ⑧ 接续（接着之前的会话）\n这是这个任务上新起的一个会话，之前的会话已经结束；" in text
    assert "- [在做] 甲：下一步：交付 42\n上一窗停在「甲」，还在做。" in text
    assert "## 运行中记下的约束（一直要守）\n- 每分钟至多交一次\n" in text
    assert "## 最近的操作（上一笔笔记之后的 1 次命令" in text and "echo later" in text
    assert "## 上一窗最后几次调用的原文" not in text  # 上一个会话的对话不在了：原文按编号读
    # 同一份：拿那一刻的账再投一次，逐字节相同
    before = {k: v for k, v in g.state["artifacts"].items() if cy.seq(k) < cy.seq(ref)}
    carried, again = cy.project(
        kind="start",
        n=0,
        notes=cy.notes_of(before, "p1", lambda h: bytes(r.blobs.get(h))),
        rows=cy.activity(before, "p1"),
        jobs=[],
        workspace=cy.listing(r.cfg.root / "tasks" / "p1" / "workspace"),
        recent=[],
        p=P,
    )
    assert carried == pkg["carried"] and text.endswith(f"\n{again}\n{P['resume']}\n")
    (row,) = _carry_rows(tmp_path)
    assert (row["status"], row["trigger"], row["lease"]) == ("notes", "start", lease)


def test_a_window_that_opens_over_the_hard_line_is_not_switched_again(rig, upstream):  # noqa: F811
    """新窗口一次工具调用都还没有就又到硬线（任务包加接续一节本身就超线）：这个会话不再换窗，交给 CLI 自己压，
    免得原地打转。笔记照记，只是不再因它换窗。"""
    g, r = rig
    script = r.script(FIRST, resumes=[[note(next=["接着做"]), {"hang": 20}]])
    nxt = [{"say": "想一想"}, *[run(f"echo {i}") for i in range(6)], note(item="甲", state="done"), ANSWER]
    windows(r, upstream, script, nxt, usage=HARD)  # 换了窗，用量不收回
    lease = lease_solve(g)
    rec = r.run(lease)
    assert rec.release["outcome"] == "done", rec.release
    assert len(rec.carries) == 1 and _sids(rec)[-1] == be.session_uuid(lease, 1)
    assert prompts(r).count(P["ask"]) == 1
    last = [c["result"] for c in _calls(g, r, rec) if c["tool"] == "checkpoint"][-1]
    assert last["ok"] is True and last["detail"] == "记下了，接着做。"


def test_whatever_is_left_out_keeps_a_handle_and_reads_back(rig, upstream, tmp_path):  # noqa: F811
    """读数：没带进新窗口的都留了编号，一次 show 读得回。落地预算压得很小，逼它丢：新窗口里用 show 的两种列法
    把进度账与操作清单翻出来，再按编号读一份留档的原文。"""
    g, r = rig
    r.view.h4["landing_chars"] = 1_500
    facts = [{"fact": f"第 {i} 条事实：" + "证" * 50, "refs": ["$r0.artifact"]} for i in range(12)]
    script = r.script(
        [run("echo seen"), run("echo soft"), run("echo after"), note(item="长题", confirmed=facts), {"hang": 20}]
    )
    nxt = [
        {"tool": SHOW, "input": {"list": "notes"}},
        {"tool": SHOW, "input": {"list": "activity"}},
        {"tool": SHOW, "input": {"artifact": "$r0.item.confirmed.0.refs.0", "range": [0, 100]}},
        {"tool": SHOW, "input": {"list": "activity", "item": "长题", "range": [2, 3]}},
        {"tool": SHOW, "input": {"list": "notes", "item": "没有这个事项"}},
        ANSWER,
    ]
    windows(r, upstream, script, nxt)
    rec = r.run(lease_solve(g))
    assert rec.release["outcome"] == "done", rec.release
    (ref,) = rec.carries
    pkg = json.loads(_blob(g, r, ref))
    carried, text = pkg["carried"], pkg["user"]
    assert carried["chars"] <= 1_500 and carried["omitted"]["confirmed"] > 0
    assert carried["shown"]["facts"] + carried["omitted"]["confirmed"] == 12
    assert f"（更早的 {carried['omitted']['confirmed']} 条没列：show list=notes）" in text
    assert "第 11 条事实" in text and "第 0 条事实" not in text
    shows = [c["result"] for c in _calls(g, r, rec) if c["tool"] == "show"]
    notes, acts, raw, ranged, other = shows
    # 进度账：没带进窗口的事实一条不少，都带着核过的编号
    assert notes["list"] == "notes" and notes["items"] == ["长题（在做）"] and notes["current"] == "长题"
    assert [f["fact"] for f in notes["item"]["confirmed"]] == [f["fact"] for f in facts]
    execs = [k for k, a in g.state["artifacts"].items() if a["class"] == "exec" and cy.seq(k) < cy.seq(ref)]
    assert all(f["refs"] == [execs[0]] for f in notes["item"]["confirmed"])
    # 操作清单：换窗前的每条命令一行，带编号；按编号读得回原文
    assert acts["list"] == "activity" and acts["total"] == 3 and all(e in "\n".join(acts["rows"]) for e in execs)
    assert acts["segments"] == [
        {"item": "长题", "state": "doing", "note": notes["item"]["notes"][0], "calls": 3}
        | {"first": execs[0], "last": execs[-1]}
    ]
    assert raw["artifact"] == execs[0] and raw["text"].startswith("$ echo seen")
    assert [ln.split()[0] for ln in ranged["rows"]] == ["2", "3"] and ranged["total"] == 3
    assert "item" not in other and other["items"] == ["长题（在做）"]
    # 运行流水记下每次翻的是哪一种（读数数“找回用没用上”）；别的调用没有这个键
    rows = [json.loads(x) for x in (tmp_path / "telemetry" / "p1.jsonl").read_text().splitlines()]
    tools = [x for x in rows if x["kind"] == "tool"]
    assert [x["list"] for x in tools if "list" in x] == ["notes", "activity", "activity", "notes"]
    assert all(x["tool"] == "show" for x in tools if "list" in x) and any("list" not in x for x in tools)


def test_a_registered_small_window_lowers_the_hard_line_and_lifts_the_cli_line(rig, upstream):  # noqa: F811
    """档案登记了窗口（小窗口的模型）：硬线与按窗口算的线取小；交给 CLI 的压缩线抬到硬线之上，只作兜底。"""
    g, r = rig
    r.window = 100_000
    script = r.script([run("echo seen"), run("echo soft"), run("echo after"), {"hang": 20}], resumes=[[{"say": "…"}]])
    windows(r, upstream, script, [ANSWER])
    rec = r.run(lease_solve(g))
    assert rec.release["outcome"] == "done", rec.release
    (ref,) = rec.carries
    pkg = json.loads(_blob(g, r, ref))
    assert pkg["kind"] == "hard" and pkg["trigger"] == {"tokens": 70_000, "line": 100_000 - 32_768}
    assert {e.get(COMPACT_ENV) for e in r.envs_seen} == {"78"}


def test_off_by_default_nothing_changes(tmp_path, upstream, monkeypatch):  # noqa: F811
    """此刻的功法（h4.carry 没装）：上下文越线也不换窗，工具面没有 checkpoint，show 没有那两种列法，交给 CLI 的
    压缩线不动；账里有上一个会话跑过的命令，新起的会话也没有“⑧ 接续”一节。"""
    g, r = make(tmp_path, upstream)
    try:
        r.envs = HookEnvs(g, r.blobs)
        r.cfg.task_envs = r.envs
        r.cfg.wall_clock = lambda: g.state["now"]
        r.cfg.telemetry = r.proxy.telemetry = Telemetry(tmp_path / "telemetry")
        r.cfg.resolve_model = lambda role, want: {"name": "m", "model": "claude-sonnet-5-5", "context_window": 100_000}
        envs = []
        command = r.cfg.binding.command
        monkeypatch.setattr(r.cfg.binding, "command", lambda plan: (envs.append(command(plan)), envs[-1])[1])
        upstream.usage.update(HARD)
        r.script([run("echo hi")], resumes=[])
        first = r.run(lease_solve(g))
        assert first.release["outcome"] == "nothing" and first.carries == []
        r.script([run("echo hi"), {"tool": SHOW, "input": {"list": "activity"}}, ANSWER])
        rec = r.run(lease_solve(g, key="s2"))
        assert rec.release["outcome"] == "done" and rec.carries == []
        init = next(e for e in rec.events if e.get("subtype") == "init")
        assert CHECKPOINT not in init["tools"]
        _, shown, _ = results(rec)
        assert shown["ok"] is False and "list 只取 frontier|all|hints|budget" in shown["detail"]
        assert "# ⑧" not in prompts(r)[0]
        assert all(COMPACT_ENV not in env for _, env in envs)
        assert not _carry_rows(tmp_path)
        assert not [a for a in g.state["artifacts"].values() if a.get("media_type") in (cy.MEDIA_TYPE, cy.NOTE_MEDIA)]
    finally:
        r.close()
