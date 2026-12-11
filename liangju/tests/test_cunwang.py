"""存亡账（焚决 23）：八条规则各自能红、仓库里的账对着此刻的功法全过、一场跑完各件用没用。

量具不 import 组件：功法按 JSON 读；这里的假功法照清单的形状手写（slot、ver、params）。
"""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from liangju import cunwang as cw  # noqa: E402
from liangju import readout as ro  # noqa: E402


def fires(base_ver: int = 5, auto: bool = True, carry: bool | None = None) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {
        "h1.solo": {"slot": "H1", "ver": 8, "params": {"forms": {"solve": {"tools": ["exec", "show", "deliver"]}}}},
        "h2.sinan": {"slot": "H2", "ver": 5, "params": {"order": ["solve"], "broad_first": {"on": True, "auto": auto}}},
        "h3.base": {
            "slot": "H3",
            "ver": base_ver,
            "params": {
                "order": [
                    "exec",
                    "show",
                    "deliver",
                    *(["plan"] if base_ver >= 4 else []),
                    *(["spawn", "writeback"] if base_ver >= 5 else []),
                ],
                "sub": {"drop": ["deliver"], "add": ["writeback"] if base_ver >= 5 else []},
            },
        },
    }
    if carry is not None:
        out["h4.carry"] = {"slot": "H4", "ver": 1, "params": {"on": carry}}
    return out


def piece(pid: str, **kw: Any) -> dict[str, Any]:
    p = {
        "id": pid,
        "name": pid,
        "class": "能力",
        "status": "trial",
        "default": "on",
        "since": [1],
        "origin": "测试",
        "switch": None,
        "tools": [],
        "signature": [],
        "evidence": [],
    }
    p.update(kw)
    return p


def ledger(
    *pieces: dict[str, Any], cap: int = 5, hist: list[int] | None = None, no_switch: list[str] | None = None
) -> dict[str, Any]:
    return {
        "rules": {"trial_cap": cap, "trial_runs": 2, "no_switch": no_switch or []},
        "cap_history": [{"cap": c, "when": "x", "why": "x"} for c in (hist or [cap])],
        "runs": [
            {"id": "a", "kind": "real"},
            {"id": "b", "kind": "real"},
            {"id": "c", "kind": "real"},
            {"id": "s", "kind": "sim"},
        ],
        "base": {
            "accounted": {"h1.solo": 8, "h2.sinan": 5, "h3.base": 5, "h4.carry": 1},
            "tools": ["exec", "show", "deliver"],
        },
        "pieces": list(pieces),
    }


PLAN = {"switch": {"fire": "h3.base", "from": 4}, "tools": ["plan"], "signature": ["tool:plan"]}
SPAWN = {"switch": {"fire": "h3.base", "from": 5}, "tools": ["spawn", "writeback"], "signature": ["tool:spawn"]}
AUTO = {"switch": {"fire": "h2.sinan", "param": "broad_first.auto", "off": False}}


def ok_ledger() -> dict[str, Any]:
    return ledger(piece("plan", **PLAN), piece("spawn", **SPAWN), piece("auto", **AUTO))


def ev(run: str, verdict: str = "?", used: bool | None = True, **kw: Any) -> dict[str, Any]:
    return {"run": run, "on": True, "used": used, "verdict": verdict, **kw}


# ---------------------------------------------------------------- 仓库里的账


def test_repo_ledger_passes_against_live_gongfa() -> None:
    doc = json.loads(cw.LEDGER.read_text(encoding="utf-8"))
    assert cw.check(doc, cw.active()) == []
    assert cw.main(["--check"]) == 0


def test_repo_ledger_reads_live_switches() -> None:
    """账上写的开关真能在此刻的功法里读出值（读不出就是开关写错了）；汰了的、缺省关着的，此刻都关着。
    不钉哪一件此刻开着：被量的改动先散火关掉一件、账随后才记，这中间这条测试也得过（第 6 条，减不设门）。"""
    doc = json.loads(cw.LEDGER.read_text(encoding="utf-8"))
    live = cw.active()
    by = {p["id"]: p for p in doc["pieces"]}
    for p in doc["pieces"]:
        if p.get("switch"):
            on = cw.is_on(p["switch"], live)
            assert on in (True, False), p["id"]
            if p["status"] == "retired" or p.get("default") == "off":
                assert on is False, p["id"]
    # 不钉 carry 此刻开没开：账先写成开（量具），功法随后才换（被量），这中间这条测试也得过
    assert ("plan" in cw.tool_surface(live)) is cw.is_on(by["plan"]["switch"], live)  # 开关读的就是工具面


def test_ok_ledger_passes() -> None:
    assert cw.check(ok_ledger(), fires()) == []


# ---------------------------------------------------------------- 1 登记


def test_new_fire_version_must_be_registered_first() -> None:
    errs = cw.check(ok_ledger(), fires(base_ver=6))
    assert any("h3.base@6 没登记" in e for e in errs)


def test_registering_ahead_is_fine() -> None:
    doc = ok_ledger()
    doc["base"]["accounted"]["h3.base"] = 6  # 量具那份先合，被量那份后合
    assert cw.check(doc, fires()) == []


def test_unregistered_tool_is_red() -> None:
    f = fires()
    f["h3.base"]["params"]["order"].append("teleport")
    assert any("teleport 没登记" in e for e in cw.check(ok_ledger(), f))


# ---------------------------------------------------------------- 2 名额


def test_cap_counts_default_on_trial_capabilities_only() -> None:
    doc = ok_ledger()
    doc["rules"]["trial_cap"] = 2
    doc["cap_history"] = [{"cap": 2, "when": "x", "why": "x"}]
    assert any("超过名额 2" in e for e in cw.check(doc, fires()))
    doc["pieces"].append(piece("guard", **{"class": "护栏", "origin_run": "a"}))  # 护栏不占名额
    doc["pieces"].append(piece("opt", default="off"))  # 缺省关的不占名额
    assert sum("超过名额" in e for e in cw.check(doc, fires())) == 1


def test_cap_only_goes_down() -> None:
    doc = ledger(cap=6, hist=[5, 6])
    assert any("只许往下走" in e for e in cw.check(doc, fires(base_ver=3)))
    doc = ledger(cap=4, hist=[5])
    assert any("cap_history 最后一条" in e for e in cw.check(doc, fires(base_ver=3)))


# ---------------------------------------------------------------- 3 到期


@pytest.mark.parametrize(
    ("evidence", "why"),
    [
        ([ev("a", used=False), ev("b", used=False)], "一次没用上"),
        ([ev("a", "-")], "判输"),
        ([ev("a"), ev("b", "0")], "归不了功"),
    ],
)
def test_trial_expires(evidence: list[dict[str, Any]], why: str) -> None:
    doc = ledger(piece("plan", evidence=evidence, **PLAN))
    assert any(why in e for e in cw.check(doc, fires(base_ver=4)))


@pytest.mark.parametrize(
    "evidence",
    [
        [],
        [ev("a")],  # 一场归不了功：还没到期
        [ev("a"), ev("b", "+")],  # 有一场赢了
        [ev("a", used=False), ev("s", used=False)],  # 模拟赛不算实战
        [ev("a", used=False), {**ev("b", used=False), "on": False}],  # 关着跑的那场不算
    ],
)
def test_trial_not_yet_expired(evidence: list[dict[str, Any]]) -> None:
    doc = ledger(piece("plan", evidence=evidence, **PLAN))
    assert cw.check(doc, fires(base_ver=4)) == []


def test_revised_piece_starts_fresh_but_old_evidence_stays_visible() -> None:
    p = piece("plan", ver="h3.base@4", evidence=[ev("a", "-", ver="h3.base@3")], **PLAN)
    assert cw.check(ledger(p), fires(base_ver=4)) == []
    assert "a-（h3.base@3）" in "\n".join(cw.table(ledger(p), fires(base_ver=4)))
    p["evidence"].append(ev("b", "-", ver="h3.base@4"))
    assert any("判输" in e for e in cw.check(ledger(p), fires(base_ver=4)))


CTL = {"run": "d", "by": "2026-12-16", "arm": "关掉计划"}


@pytest.mark.parametrize(("today", "red"), [("2026-12-10", False), ("2026-12-16", False), ("2026-12-17", True)])
def test_a_scheduled_control_holds_expiry_until_its_date(today: str, red: bool) -> None:
    doc = ledger(piece("plan", evidence=[ev("a"), ev("b")], control=CTL, **PLAN))
    errs = cw.check(doc, fires(base_ver=4), today=today)
    assert any("排的对照 d 过了 2026-12-16 还没跑" in e for e in errs) is red
    assert "trial（对照 d，限 2026-12-16）" in "\n".join(cw.table(doc, fires(base_ver=4)))


def test_a_scheduled_control_does_not_hold_the_other_clauses() -> None:
    doc = ledger(piece("plan", evidence=[ev("a", used=False), ev("b", used=False)], control=CTL, **PLAN))
    assert any("一次没用上" in e for e in cw.check(doc, fires(base_ver=4), today="2026-12-10"))
    doc = ledger(piece("plan", evidence=[ev("a", "-")], control=CTL, **PLAN))
    assert any("判输" in e for e in cw.check(doc, fires(base_ver=4), today="2026-12-10"))


@pytest.mark.parametrize(("verdict", "why"), [("+", None), ("0", "归不了功"), ("-", "判输")])
def test_the_control_arm_is_off_and_its_verdict_counts(verdict: str, why: str | None) -> None:
    doc = ledger(piece("plan", evidence=[ev("a"), ev("b")], control=CTL, **PLAN))
    doc["runs"].append({"id": "d", "kind": "real"})
    assert any("在那一场的证据没记" in e for e in cw.check(doc, fires(base_ver=4)))  # 跑了就得记
    doc["pieces"][0]["evidence"].append({**ev("d", verdict, used=False), "on": False, "vs": "b"})
    errs = cw.check(doc, fires(base_ver=4))
    assert errs == [] if why is None else any(why in e for e in errs)
    assert "d" + verdict + "（关，对 b）" in "\n".join(cw.table(doc, fires(base_ver=4)))
    if verdict == "+":  # 对照赢下来的可以标留下
        doc["pieces"][0]["status"] = "stays"
        assert cw.check(doc, fires(base_ver=4)) == []


def test_a_guard_that_caught_nothing_does_not_expire() -> None:
    g = {"class": "护栏", "origin_run": "a", "default": "off"}
    doc = ledger(
        piece("guard", evidence=[ev("a", "0", used=False), ev("b", "0", used=False)], **g), no_switch=["guard"]
    )
    assert cw.check(doc, fires(base_ver=3)) == []
    doc["pieces"][0]["evidence"] = [ev("a"), ev("b")]  # 碰上了两场、归不了功：照样到期
    assert any("归不了功" in e for e in cw.check(doc, fires(base_ver=3)))
    doc["pieces"][0]["evidence"] = [ev("a", "-")]
    assert any("判输" in e for e in cw.check(doc, fires(base_ver=3)))


# ---------------------------------------------------------------- 4 留要有据


def test_stays_needs_a_real_win() -> None:
    doc = ledger(piece("plan", status="stays", evidence=[ev("s", "+")], **PLAN))
    assert any("没有一场实战判赢" in e for e in cw.check(doc, fires(base_ver=4)))
    doc["pieces"][0]["evidence"].append(ev("a", "+"))
    assert cw.check(doc, fires(base_ver=4)) == []


# ---------------------------------------------------------------- 5 汰要真汰


def test_retired_tool_must_leave_the_surface() -> None:
    doc = ledger(piece("plan", status="retired", **PLAN), piece("spawn", **SPAWN))
    errs = cw.check(doc, fires())
    assert any("工具 ['plan'] 还在工具面上" in e for e in errs)
    assert any("plan 没登记" in e for e in errs)  # 汰了的件不再替它的工具登记


POOL = {"switch": {"fire": "h2.sinan", "param": "parallel.on", "off": False}, "tools": ["spawn", "writeback"]}


def test_a_new_piece_must_say_it_takes_over_a_retired_pieces_tools() -> None:
    old = piece("spawn", status="retired", default="off", **{**SPAWN, "switch": None})
    doc = ledger(piece("plan", **PLAN), old, piece("pool", default="off", **POOL))
    errs = cw.check(doc, fires())
    assert any("pool 的工具 spawn 原归汰了的 spawn" in e for e in errs)
    assert any("工具 ['spawn', 'writeback'] 还在工具面上" in e for e in errs)  # 没写接手，工具仍算汰了的那件的
    doc["pieces"][2]["takes_tools_from"] = ["spawn"]
    assert cw.check(doc, fires()) == []  # 写明接手：工具归新件，汰了的那件不算回来
    doc["pieces"][2]["takes_tools_from"] = ["spawn", "plan"]
    assert any("takes_tools_from 里的 plan 不是汰了的件" in e for e in cw.check(doc, fires()))


def test_a_tool_switch_taken_over_does_not_count_as_the_retired_piece_coming_back() -> None:
    old = piece("spawn", status="retired", default="off", **{**SPAWN, "switch": {"fire": "h3.base", "tool": "spawn"}})
    doc = ledger(piece("plan", **PLAN), old, piece("pool", default="off", **POOL))
    errs = cw.check(doc, fires())
    assert any("spawn 汰了，开关还开着" in e for e in errs)
    doc["pieces"][2]["takes_tools_from"] = ["spawn"]
    assert cw.check(doc, fires()) == []


def test_a_retired_piece_whose_taker_is_retired_too_must_leave_the_surface() -> None:
    old = piece("spawn", status="retired", default="off", **{**SPAWN, "switch": None})
    gone = piece("pool", status="retired", default="off", takes_tools_from=["spawn"], **POOL)
    errs = cw.check(ledger(piece("plan", **PLAN), old, gone), fires())
    assert any("spawn 汰了，工具 ['spawn', 'writeback'] 还在工具面上" in e for e in errs)
    assert any("pool 汰了，工具 ['spawn', 'writeback'] 还在工具面上" in e for e in errs)


def test_retired_switch_must_be_off() -> None:
    doc = ledger(piece("auto", status="retired", **AUTO))
    assert any("开关还开着" in e for e in cw.check(doc, fires(base_ver=3)))
    assert cw.check(doc, fires(base_ver=3, auto=False)) == []


def test_tool_switch_reads_the_tool_surface_not_the_version() -> None:
    """一版火可以建在更早的一版上：版本号过了 `from`，那一件加的工具却不在里面。按工具面判的开关不会读错。"""
    rebuilt = fires(base_ver=3)
    rebuilt["h3.base"] = {**rebuilt["h3.base"], "ver": 6}  # 第 6 版 = 第 3 版加别的东西：plan、spawn 都不在
    by_ver = ledger(piece("plan", status="retired", default="off", **PLAN))
    by_ver["base"]["accounted"]["h3.base"] = 6
    assert any("plan 汰了，开关还开着" in e for e in cw.check(by_ver, rebuilt))  # 按版本号读错了
    by_tool = copy.deepcopy(by_ver)
    by_tool["pieces"][0]["switch"] = {"fire": "h3.base", "tool": "plan"}
    assert cw.check(by_tool, rebuilt) == []
    assert cw.is_on({"fire": "h3.base", "tool": "plan"}, fires(base_ver=4)) is True
    assert cw.is_on({"fire": "h3.base", "tool": "writeback"}, fires(base_ver=5)) is True  # 子任务增减里的也算工具面
    assert cw.is_on({"fire": "h3.base", "tool": "plan"}, {}) is False  # 火不在功法里就是关着
    assert cw.is_on({"fire": "h3.base", "tool": "plan", "from": 4}, fires(base_ver=4)) is None  # 两种写在一起：写坏了
    assert any("开关还开着" in e for e in cw.check(by_tool, fires(base_ver=4)))  # 汰了的，工具回来了照样红


# ---------------------------------------------------------------- 8 凭实战留下


def _kept_case(tmp_path: Path, ref: str = "h4.carry@5", mark: bool = True) -> Path:
    note = cw.KEPT_MARK if mark else "没挂记号"
    g = {
        "fires": {"H4": ["h4.views-notes@1", ref]},
        "revisions": [{"fire": ref, "from": "h4.carry@4", "change": f"打开接续（{note}）"}],
    }
    f = tmp_path / cw.FENJUE / "gongfa.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(g, ensure_ascii=False), encoding="utf-8")
    return tmp_path


CARRY = {"switch": {"fire": "h4.carry", "param": "on", "off": False}, "ver": "h4.carry@5"}


def test_kept_by_battle_needs_all_four(tmp_path: Path) -> None:
    """炼档还没裁决的火凭存亡账生效：留下的件、这一版上的实战判赢、生效的正是这一版、修订记录里挂着记号，缺一样不算。"""
    won = [ev("a", "+", ver="h4.carry@5")]
    ok = ledger(piece("carry", status="stays", evidence=won, **CARRY))
    root = _kept_case(tmp_path)
    assert cw.kept(ok, "h4.carry", root) is None
    assert "不在功法生效的火里" in str(cw.kept(ok, "h9.other", root))
    trial = ledger(piece("carry", status="trial", evidence=won, **CARRY))
    assert "没有一件留下的件" in str(cw.kept(trial, "h4.carry", root))
    for evidence in (
        [ev("a", "0", ver="h4.carry@5")],  # 跑了，没赢
        [ev("a", "+", ver="h4.carry@3")],  # 赢的是上一版
        [ev("s", "+", ver="h4.carry@5")],  # 赢的是模拟赛，不是实战
        [{**ev("a", "+", ver="h4.carry@5"), "on": False, "vs": "b"}],  # 关着跑的对照不算它开着赢
    ):
        doc = ledger(piece("carry", status="stays", evidence=evidence, **CARRY))
        assert "没有在这一版上开着跑赢过" in str(cw.kept(doc, "h4.carry", root)), evidence
    assert "生效的是 h4.carry@4" in str(cw.kept(ok, "h4.carry", _kept_case(tmp_path / "old", ref="h4.carry@4")))
    assert "没有挂" in str(cw.kept(ok, "h4.carry", _kept_case(tmp_path / "bare", mark=False)))


def test_a_mark_in_the_gongfa_needs_the_ledger_to_still_back_it(tmp_path: Path) -> None:
    """记号挂着、火还生效，账上的据后来没了（改判、汰了、换了版）就红；没挂记号的、已经不生效的不归这一条管。"""
    won = [ev("a", "+", ver="h4.carry@5")]
    root = _kept_case(tmp_path)
    assert cw.check_kept(ledger(piece("carry", status="stays", evidence=won, **CARRY)), root) == []
    lost = ledger(piece("carry", status="stays", evidence=[ev("a", "?", ver="h4.carry@5")], **CARRY))
    (err,) = cw.check_kept(lost, root)
    assert "h4.carry@5" in err and cw.KEPT_MARK in err and "没有在这一版上开着跑赢过" in err
    assert cw.check_kept(lost, _kept_case(tmp_path / "bare", mark=False)) == []
    g = json.loads((root / cw.FENJUE / "gongfa.json").read_text(encoding="utf-8"))
    g["fires"]["H4"] = ["h4.views-notes@1"]  # 散火了：修订记录留着，火不生效
    (root / cw.FENJUE / "gongfa.json").write_text(json.dumps(g, ensure_ascii=False), encoding="utf-8")
    assert cw.check_kept(lost, root) == []


# ---------------------------------------------------------------- 6 缺省对得上


def test_default_must_match_the_gongfa() -> None:
    doc = ledger(piece("carry", default="off", switch={"fire": "h4.carry", "param": "on", "off": False}))
    assert cw.check(doc, fires(base_ver=3, carry=False)) == []
    assert cw.check(doc, fires(base_ver=3)) == []  # 火不在功法里就是关着
    assert any("实际是 on" in e for e in cw.check(doc, fires(base_ver=3, carry=True)))  # 被量的改动偷偷打开
    doc = ledger(piece("plan", default="off", **PLAN))
    assert any("实际是 on" in e for e in cw.check(doc, fires(base_ver=4)))
    # 反过来不红：被量的改动先散火（关掉一件），账在随后的量具改动里记上——减不设门
    assert cw.check(ok_ledger(), fires(base_ver=3, auto=False)) == []


# ---------------------------------------------------------------- 7 散火点与结构


def test_trial_piece_needs_a_switch_unless_grandfathered() -> None:
    doc = ledger(piece("lw"))
    assert any("没有开关" in e for e in cw.check(doc, fires(base_ver=3)))
    assert cw.check(ledger(piece("lw"), no_switch=["lw"]), fires(base_ver=3)) == []


def test_structure_errors() -> None:
    bad = copy.deepcopy(ledger(piece("x", status="maybe", switch={"fire": "h3.base"}, signature=["vibes"])))
    bad["pieces"].append(piece("g", **{"class": "护栏"}))
    bad["pieces"].append(piece("x", evidence=[{"run": "zz", "verdict": "!"}]))
    bad["pieces"].append(piece("y", control={"run": "d", "by": "next week"}, evidence=[{**ev("a"), "vs": "zz"}]))
    errs = "\n".join(cw.check(bad, fires(base_ver=3)))
    for why in (
        "status 只能是",
        "开关写成",
        "签名 vibes 认不得",
        "origin_run",
        "登记了两次",
        "没登记的 zz",
        "判法只能是",
        "y 的对照写成",
        "y 在 a 的对照（vs）要关着跑",
    ):
        assert why in errs


# ---------------------------------------------------------------- 一场跑完各件用没用


ROWS = [
    {"n": 1, "kind": "tool", "lease": "l1", "tool": "plan", "ok": True},
    {"n": 2, "kind": "tool", "lease": "l1", "tool": "plan", "ok": False, "code": "bad"},
    {"n": 3, "kind": "tool", "lease": "l1", "tool": "exec", "ok": True},
    {"n": 4, "kind": "session", "lease": "l1", "event": "carry", "status": "mechanical"},
    {"n": 5, "kind": "session", "lease": "l1", "event": "end", "gate_refusals": {"not_final": 2}},
]


def test_usage_counts_signatures() -> None:
    doc = ledger(
        piece("plan", **PLAN),
        piece("spawn", **SPAWN),
        piece("auto", **AUTO),
        piece("gate", signature=["gate"]),
        piece("carry", signature=["carry"]),
        piece("gone", status="retired", signature=["tool:exec"]),
    )
    u = cw.usage(ROWS, doc)
    assert u == {
        "plan": {"tool:plan": 2},
        "spawn": {"tool:spawn": 0},
        "auto": None,
        "gate": {"gate": 2},
        "carry": {"carry": 1},
    }
    lines = "\n".join(cw.usage_lines(u))
    assert "plan：用上了（tool:plan 2）" in lines and "spawn：没用上" in lines and "auto：量不到" in lines


EVENTS = [
    {"seq": 1, "ts": 1000, "problem_id": "p1", "kind": "spawn", "idem_key": "auto:l1:n:1:2:1#0"},
    {"seq": 2, "ts": 2000, "problem_id": "p1", "kind": "spawn", "idem_key": "auto:l1:n:2:3:1#0"},
    {"seq": 3, "ts": 3000, "problem_id": "p1", "kind": "spawn", "idem_key": "spawn:l1:n:3#0"},
    {"seq": 4, "ts": 4000, "problem_id": "p1", "kind": "release", "idem_key": "rel#0"},
    {"seq": 5, "ts": 5000, "problem_id": "p2", "kind": "spawn", "idem_key": "auto:l9:n:1:1:1#0"},
]


def test_usage_counts_events_by_kind_and_idem_prefix() -> None:
    """自动派的子任务（幂等键 `auto:` 打头）与模型自己派的（`spawn:`）分开数；没有冒号的幂等键只算种类。"""
    doc = ledger(
        piece("auto", **{**AUTO, "signature": ["event:spawn:auto"]}),
        piece("all", signature=["event:spawn", "event:spawn:spawn", "event:release", "event:release:rel#0"]),
    )
    own = [e for e in EVENTS if e["problem_id"] == "p1"]
    assert cw.usage([], doc, own) == {
        "auto": {"event:spawn:auto": 2},
        "all": {"event:spawn": 3, "event:spawn:spawn": 1, "event:release": 1, "event:release:rel#0": 0},
    }
    assert cw.usage([], doc) == {
        "auto": {"event:spawn:auto": 0},
        "all": dict.fromkeys(doc["pieces"][1]["signature"], 0),
    }
    ok = ok_ledger()
    ok["pieces"][2]["signature"] = ["event:spawn:auto"]
    assert cw.check(ok, fires()) == []  # 账上认得 event 签名


def test_usage_counts_nudges_said_on_tool_rows() -> None:
    """提醒（焚决 25 的按题限时）记在那次工具调用的 tool 行上，键 `nudge` 是提醒的名字：一行算一次，
    不是字符串或空串的不认；session 行上同名的键不算（提醒只随工具返回说）。工具本身的次数照数。"""
    rows = [
        {"n": 1, "kind": "tool", "lease": "l1", "tool": "exec", "ok": True, "nudge": "focus-box"},
        {"n": 2, "kind": "tool", "lease": "l1", "tool": "exec", "ok": True},
        {"n": 3, "kind": "tool", "lease": "l1", "tool": "show", "ok": True, "nudge": "focus-box"},
        {"n": 4, "kind": "tool", "lease": "l1", "tool": "exec", "ok": True, "nudge": "other"},
        {"n": 5, "kind": "tool", "lease": "l1", "tool": "exec", "ok": True, "nudge": ""},
        {"n": 6, "kind": "tool", "lease": "l1", "tool": "exec", "ok": True, "nudge": {"focus-box": 1}},
        {"n": 7, "kind": "session", "lease": "l1", "event": "end", "nudge": "focus-box"},
    ]
    doc = ledger(piece("box", signature=["nudge:focus-box", "tool:exec"]), piece("quiet", signature=["nudge:x"]))
    assert cw.usage(rows, doc) == {
        "box": {"nudge:focus-box": 2, "tool:exec": 5},
        "quiet": {"nudge:x": 0},
    }
    assert "quiet：没用上" in "\n".join(cw.usage_lines(cw.usage(rows, doc)))
    ok = ok_ledger()
    ok["pieces"][2]["signature"] = ["nudge:focus-box"]
    assert cw.check(ok, fires()) == []  # 账上认得 nudge 签名


def test_readout_carries_the_pieces_section(tmp_path: Path) -> None:
    doc = ledger(piece("plan", **PLAN))
    r = ro.readout([], ROWS, "p1", ledger=doc)
    assert r["readout"] == ro.VERSION == 8 and r["pieces"] == {"plan": {"tool:plan": 2}}
    assert "## 各件用没用（存亡账，焚决 23）" in ro.markdown(r) and "plan：用上了" in ro.markdown(r)
    live = ro.readout([], ROWS, "p1")["pieces"]  # 缺省读仓库里的账：只列没汰的
    assert set(live) >= {"delivery-gate", "carry"} and "plan" not in live
    auto = ledger(piece("auto", **{**AUTO, "signature": ["event:spawn:auto"]}))
    assert ro.readout(EVENTS, [], "p1", ledger=auto)["pieces"] == {"auto": {"event:spawn:auto": 2}}  # 只数本题


def test_cli_usage_and_table(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    f = tmp_path / "t.jsonl"
    f.write_text("\n".join(json.dumps(r) for r in ROWS) + "\n", encoding="utf-8")
    assert cw.main(["--usage", str(f)]) == 0
    assert "delivery-gate：用上了（gate 2）" in capsys.readouterr().out
    e = tmp_path / "e.json"
    e.write_text(json.dumps({"events": EVENTS[:3]}), encoding="utf-8")
    led = ok_ledger()
    led["pieces"][2]["signature"] = ["event:spawn:auto"]
    lf = tmp_path / "ledger.json"
    lf.write_text(json.dumps(led), encoding="utf-8")
    assert cw.main(["--usage", str(f), "--events", str(e), "--ledger", str(lf)]) == 0
    assert "auto：用上了（event:spawn:auto 2）" in capsys.readouterr().out
    assert cw.main([]) == 0
    assert "名额：缺省开着、在试用的能力" in capsys.readouterr().out
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(ledger(piece("lw"))), encoding="utf-8")
    assert cw.main(["--check", "--ledger", str(bad)]) == 1
