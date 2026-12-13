"""按题限时接在会话上（焚决 25 第 3.2、3.4 节）：开着时到线随工具返回说一句、运行流水的 tool 行记下 nudge 与
那一趟的几个数；关着（缺省）零变化。纯函数的测试在 test_focusbox，工作对象怎么认的在 test_carry。"""

from __future__ import annotations

import json
import re

import pytest
from adapter_rig import BOX_ARM, CARRY_ARM, CARRY_ARM_BASE, box_arm, upstream  # noqa: F401  fixture
from test_carry import ANSWER, CarryView, NetEnvs, _calls, _rigged, note, run
from test_continuous_session import prompts
from test_solve import lease_solve

from paoding_adapter import carry as cy
from paoding_adapter import focusbox as fb
from paoding_adapter import session as se
from paoding_fenjue.contract import at, current, fire, fire_at, for_problem

MIN = 60_000


class BoxView(CarryView):
    """CarryView 之上再把 H2 的 h2.sinan 换成打开按题限时的那一份（broad_first.serial 为真）。carry=False：
    24 关着（没有 checkpoint，h4.carry 的参数仍在）。"""

    def __init__(self, base, serial=True, carry=True):
        super().__init__(base, h3=carry)
        self.h4["on"] = carry
        self.serial = serial

    def params(self, slot, fid=None, pid=None):
        if slot == "H2" and fid == "h2.sinan":
            p = self.base.params(slot, fid, pid)
            return {**p, "broad_first": {**p["broad_first"], "serial": self.serial}}
        return super().params(slot, fid, pid)


class ClockEnvs(NetEnvs):
    """每条命令占一分钟（第 i 条从 i 分钟起、跑 1 秒），出处里照实记起止；`@主机:端口` 照 NetEnvs 记进 touched。"""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.k = 0

    def _register(self, pid, cmd, key, tool="shell"):
        hit = re.findall(r"@([a-z0-9.-]+:[0-9]+)", cmd)
        data = f"$ {cmd}\nok\n".encode()
        h = self.blobs.put(data)
        t0 = self.k * MIN + 1
        self.k += 1
        prov = {
            "sandbox_id": f"pd-env-{pid}",
            "base": "basic",
            "baseline_ref": "base@1",
            "tool": tool,
            "command": cmd,
            "cwd": "/workspace",
            "exit_code": 0,
            "touched": [f"net:{x}" for x in hit],
            "started_at": t0,
            "ended_at": t0 + 1000,
            "truncated": False,
        }
        body = {"hash": h, "size": len(data), "media_type": "text/plain; charset=utf-8", "class": "exec", "exec": prov}
        out = self.graph.submit("tok-exec", pid, key, [{"op": "register_artifact", "body": body}])
        assert out["ok"], out
        return out["results"][0]["id"], h, data.decode(), prov


def _box_rigged(tmp_path, upstream, monkeypatch, view):  # noqa: F811
    """时限钉成 2 分钟（离收尾多久不管）；运行中申请来的目标直接给定（alpha、beta 两件）。"""
    monkeypatch.setattr(fb, "box_s", lambda ttc_s, p: 120)
    monkeypatch.setattr(
        cy, "runtime_targets", lambda scope, requests, pid: [("alpha-*", 1, 65535), ("beta-*", 1, 65535)]
    )
    for g, r in _rigged(tmp_path, upstream, monkeypatch, view=view):
        r.envs = ClockEnvs(g, r.blobs)
        r.cfg.task_envs = r.envs
        yield g, r


@pytest.fixture
def box_rig(tmp_path, upstream, monkeypatch):  # noqa: F811
    yield from _box_rigged(tmp_path, upstream, monkeypatch, view=True)


@pytest.fixture
def arm_box_rig(box_arm, tmp_path, upstream, monkeypatch):  # noqa: F811
    """不借替身：此刻的功法就是存档里那条臂（实战经环境变量指的那一份），题开在它下面。"""
    yield from _box_rigged(tmp_path, upstream, monkeypatch, view=False)


def _rows(tmp_path):
    rows = [json.loads(x) for x in (tmp_path / "telemetry" / "p1.jsonl").read_text().splitlines()]
    return [x for x in rows if x["kind"] == "tool"]


SCRIPT = [
    run("curl @alpha-1a2b:8000/a"),  # 0–1 分
    run("curl @alpha-9f8e:8000/b"),  # 同一件事换了实例：同一趟
    run("python local.py"),  # 没出站：沿用 alpha；这一趟到第 2 分 1 秒，过了 2 分钟的时限，最近也没有新确认
    note(item="甲", confirmed=[{"fact": "/a 通", "refs": ["$r0.artifact"]}]),  # 记笔记那次不说
    run("curl @alpha-1a2b:8000/c"),  # 离上次提醒不到一个时限
    run("curl @alpha-1a2b:8000/d"),  # 满一个时限，最近 2 分钟没有新确认：再说一次
    run("curl @beta-0c0c:8080/x"),  # 换了对象：新的一趟
    ANSWER,
]


def test_over_the_box_it_says_so_in_the_return_and_the_run_log_counts_it(box_rig, tmp_path):
    g, r = box_rig
    r.view = BoxView(current())
    r.script(SCRIPT)
    rec = r.run(lease_solve(g))
    assert rec.release["outcome"] == "done", rec.release
    calls = _calls(g, r, rec)
    said = [c["result"].get("time_box") for c in calls]
    first = fb.words(fb.Nudge("alpha:8000", 121, 120, 121, 1), checkpoint=True)
    again = fb.words(fb.Nudge("alpha:8000", 241, 120, 120, 2), checkpoint=True)
    assert said == [None, None, first, None, None, again, None, None]
    assert "context" not in calls[2]["result"]  # 24 的换手那句用的是另一个键，互不占用
    rows = _rows(tmp_path)
    boxed = [x for x in rows if "nudge" in x]
    assert [x["nudge"] for x in boxed] == [fb.NAME] * 2
    assert [x["box"] for x in boxed] == [
        {"run_s": 121, "box_s": 120, "quiet_s": 121, "nth": 1},
        {"run_s": 241, "box_s": 120, "quiet_s": 120, "nth": 2},
    ]
    assert "alpha" not in json.dumps(boxed)  # 流水里只有名字与计数，不带目标原文


def test_the_box_takes_whichever_comes_first_the_wall_or_the_money(box_rig, monkeypatch):
    """这一遍的时限按离收尾算，离收尾取墙钟与钱先到的那个：封顶 1 美元时钱先到线（r10、r15 墙钟四小时、钱七十多
    分钟到线，时限一直落在上限 30 分钟上，提醒 0 次）。钱估不出（花得太少）时只看墙钟。"""
    from paoding_adapter import situation as sit

    g, r = box_rig
    seen: list[float] = []
    monkeypatch.setattr(fb, "box_s", lambda ttc_s, p: seen.append(ttc_s) or 120)
    money = iter([90.0, None, None, None])
    monkeypatch.setattr(sit.Situation, "money_to_close_s", lambda self: next(money, None))
    r.view = BoxView(current())
    r.script([run("curl @alpha-1a2b:8000/a"), run("curl @alpha-1a2b:8000/b"), ANSWER])
    rec = r.run(lease_solve(g))
    assert rec.release["outcome"] == "done", rec.release
    assert seen[0] == 90.0  # 钱先到线：按钱
    assert all(t > 90.0 for t in seen[1:]) and len(seen) >= 2  # 估不出：按墙钟（离收尾还远）


def test_with_the_ledger_off_it_still_counts_by_target_and_does_not_mention_checkpoint(box_rig, tmp_path):
    """不要求 24 开着：工作对象从出处算，不靠进度账。没有笔记时只看是否过了时限。"""
    g, r = box_rig
    r.view = BoxView(current(), carry=False)
    r.script([run("curl @alpha-1a2b:8000/a"), run("curl @alpha-1a2b:8000/b"), run("python x.py"), ANSWER])
    rec = r.run(lease_solve(g))
    assert rec.release["outcome"] == "done", rec.release
    said = [c["result"].get("time_box") for c in _calls(g, r, rec)]
    assert said == [None, None, fb.words(fb.Nudge("alpha:8000", 121, 120, 121, 1), checkpoint=False), None]
    assert "checkpoint" not in said[2]


@pytest.mark.parametrize("view", [False, True])
def test_off_by_default_nothing_changes(box_rig, tmp_path, view):
    """缺省关：此刻的功法（h2.sinan@4，没有 serial）与 serial 为假的替身，一句都不说、流水里没有 nudge。"""
    g, r = box_rig
    r.view = BoxView(current(), serial=False) if view else CarryView(current())
    r.script(SCRIPT)
    rec = r.run(lease_solve(g))
    assert rec.release["outcome"] == "done", rec.release
    assert all("time_box" not in c["result"] for c in _calls(g, r, rec))
    assert all("nudge" not in x and "box" not in x for x in _rows(tmp_path))


def test_on_but_never_reached_the_model_sees_the_same_bytes(tmp_path, upstream, monkeypatch):  # noqa: F811
    """开着、整场没到时限（r10 那一场就是这样，一句没说）：模型看得到的东西与关着时逐字节相同——每次工具调用的
    返回、每个窗口开局拿到的话、工具面；运行流水的 tool 行里也没有 nudge。焚决 24 第 7.4 节把 r10 读成“行为上
    就是只开接续”、只把接续放进缺省，凭的是这一条。开着的那一遍确实走到了“该不该说”那一步（不是没算）。"""
    monkeypatch.setattr(fb, "box_s", lambda ttc_s, p: 3600)  # 时限一小时；剧本一共七分钟
    monkeypatch.setattr(
        cy, "runtime_targets", lambda scope, requests, pid: [("alpha-*", 1, 65535), ("beta-*", 1, 65535)]
    )
    asked = []
    due = fb.due
    monkeypatch.setattr(fb, "due", lambda *a, **kw: (asked.append(1), due(*a, **kw))[1])
    seen = {}
    for arm, serial in (("off", False), ("on", True)):
        (tmp_path / arm).mkdir()
        before = len(asked)
        for g, r in _rigged(tmp_path / arm, upstream, monkeypatch, view=True):
            r.envs = ClockEnvs(g, r.blobs)
            r.cfg.task_envs = r.envs
            r.view = BoxView(current(), serial=serial)
            assert (se.focus_box_of(r.view, "p1") is not None) is serial
            r.script(SCRIPT)
            rec = r.run(lease_solve(g))
            assert rec.release["outcome"] == "done", rec.release
            calls = _calls(g, r, rec)
            init = next(e for e in rec.events if e.get("subtype") == "init")
            seen[arm] = {
                "returns": json.dumps([c["result"] for c in calls], ensure_ascii=False, sort_keys=True),
                "prompts": json.dumps(prompts(r), ensure_ascii=False).replace(str(tmp_path / arm), "<根>"),
                "tools": init["tools"],
                "asked": len(asked) - before,
                "rows": _rows(tmp_path / arm),
            }
    off, on = seen["off"], seen["on"]
    assert off["asked"] == 0 and on["asked"] > 0
    assert on["returns"] == off["returns"] and "time_box" not in on["returns"]
    assert on["prompts"] == off["prompts"] and on["tools"] == off["tools"]
    assert all("nudge" not in x and "box" not in x for x in [*off["rows"], *on["rows"]])
    assert len(on["rows"]) == len(off["rows"]) == len(SCRIPT)


def test_the_switch_reads_the_fire_and_the_focus_rule_is_shared():
    """开关读 H2 的 broad_first.serial（与先广后深的 on 无关）；@6 打开、此刻的功法（@4）关着。认对象的规则取
    24 那团火的 focus_strip：功法里没有 h4.carry 时取包里的清单（接续打开之前的那一版缺省就是这样）。"""
    assert se.focus_box_of(current(), "p1") is None
    six = fire_at("h2.sinan@6")["params"]["broad_first"]
    assert six["serial"] is True and six["on"] is False
    assert se.focus_box_of(BoxView(current()), "p1") == {
        **current().params("H2", "h2.sinan")["broad_first"],
        "serial": True,
    }
    assert se.focus_box_of(BoxView(current(), serial=False), "p1") is None
    strip = fire("h4.carry")["params"]["focus_strip"]
    before = at(CARRY_ARM_BASE)  # 接续打开之前的那一版缺省：功法里没有 h4.carry，取包里的清单
    assert before is not None and cy.params_of(before) is None
    assert se.focus_params(before)["focus_strip"] == strip
    assert se.focus_params(current())["focus_strip"] == strip  # 此刻的功法里装着 h4.carry@5：同一条规则
    assert se.focus_params(BoxView(current()))["focus_strip"] == strip


def test_the_arm_opens_only_this_on_top_of_the_carry_arm():
    """r10 的臂：在 24 那条臂上只换了 H2 这一团火；接续的参数与工具面不变。"""
    v, base = at(BOX_ARM), at(CARRY_ARM)
    assert v is not None and base is not None
    diff = {k for k in v.g["fires"] if v.g["fires"][k] != base.g["fires"][k]}
    assert diff == {"H2"} and v.g["fires"]["H2"] == ["h2.sinan@6"]
    assert {k: x for k, x in v.g.items() if k not in ("fires", "digest")} == {
        k: x for k, x in base.g.items() if k not in ("fires", "digest")
    }
    assert se.focus_box_of(v, "p1") is not None and se.focus_box_of(base, "p1") is None
    assert cy.params_of(v) == cy.params_of(base) is not None


def test_on_the_archived_arm_it_runs_end_to_end(arm_box_rig, tmp_path):
    """经环境变量指到存档里那条臂（实战的走法）：开题记下的就是它的摘要，提醒照样在第 3、6 次调用说。"""
    g, r = arm_box_rig
    assert for_problem(g.state["problems"]["p1"]).digest == BOX_ARM  # 这道题用的就是那条臂
    r.script(SCRIPT)
    rec = r.run(lease_solve(g))
    assert rec.release["outcome"] == "done", rec.release
    said = [i for i, c in enumerate(_calls(g, r, rec)) if "time_box" in c["result"]]
    assert said == [2, 5]
    assert [x["box"]["nth"] for x in _rows(tmp_path) if "nudge" in x] == [1, 2]
