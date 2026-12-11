"""边界探针（焚决 24 第 6.1 节，量具）：确定、真值与被量的代码分开、每一条门故意弄坏都查得出来、初值与门。"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any

import pytest
from paoding_eval import bianjie as bj

from paoding_adapter.contract import carry
from paoding_fenjue.contract import fire

ROOT = Path(__file__).resolve().parents[2]
BASELINE = ROOT / "liangju" / "baseline" / "bianjie.json"
BY_NAME = {s.name: s for s in bj.SHAPES}
QUICK = (dataclasses.replace(BY_NAME["常见"], seeds=3), dataclasses.replace(BY_NAME["没有笔记"], seeds=2))
P = {**fire(carry.FIRE)["params"], "on": True}


def _dump(x: Any) -> str:
    return json.dumps(x, ensure_ascii=False, sort_keys=True)


def _failing(r: dict[str, Any]) -> set[str]:
    return {g for g in bj.GATES if r["total"][g]["ok"] != r["total"][g]["of"]}


def test_the_same_seed_gives_the_same_ledger_and_the_same_readout():
    a, b = bj.build(BY_NAME["常见"], 5), bj.build(BY_NAME["常见"], 5)
    assert _dump(a.events) == _dump(b.events) and a.units == b.units and a.states == b.states
    assert _dump(bj.build(BY_NAME["常见"], 6).events) != _dump(a.events)
    assert _dump(bj.readout(shapes=QUICK)) == _dump(bj.readout(shapes=QUICK))


def test_a_ledger_goes_down_the_same_road_as_a_real_note():
    """合成的笔记照线上的路登记：读账的函数读得出来，每个记号只写一次，编号写错的那几条进了没核实。"""
    led = bj.build(BY_NAME["长场"], 1)
    arts = dict(led.events)
    notes = carry.notes_of(arts, bj.PID, lambda h: led.blobs[h])
    assert len(notes) == sum(1 for _, a in led.events if a["class"] == "authored") > 10
    text = _dump(notes)
    assert all(text.count(u.mark) == 1 for u in led.units)
    assert {u.cls for u in led.units} == set(bj.CLASSES) - {"进度"}  # 进度这一类是事项的状态，不是栏目里的一条
    unverified = [u for u in led.units if u.col == "unverified"]
    assert unverified and all(any(u.mark in _dump(n.get("unverified", [])) for n in notes) for u in unverified)
    assert [a for a, _ in led.events] == [f"a_{i + 1}" for i in range(len(led.events))]


def test_the_ledger_says_where_each_command_went_and_keeps_that_truth_apart():
    """第 2 版数法：命令带着出站的目标（与执行层记在出处里的同一形状）。每个事项一个工作对象，实例后缀不时换；
    谁都连的那个目标是开题时给的、没有 granted。真值（这条命令时手上是哪个对象）造账时另记，不经被量的代码；
    被量的代码从出处算出来的与它逐条相同（门的第 9 条按段数的就是这个）。"""
    led = bj.build(BY_NAME["长场"], 1)
    execs = [(aid, a) for aid, a in led.events if a["class"] == "exec"]
    assert list(led.hand) == [aid for aid, _ in execs]
    objects = {h for h in led.hand.values() if h is not None}
    assert len(objects) >= 3 and all(h.startswith("svc") and h.rsplit(":", 1)[1].isdigit() for h in objects)
    touched = [t[4:] for _, a in execs for t in a["exec"]["touched"]]
    assert bj.RELAY in touched and all(t == bj.RELAY or t.startswith("svc") for t in touched)
    hosts = {t.rsplit(":", 1)[0] for t in touched if t != bj.RELAY}
    assert len(hosts) > len(objects)  # 同一个对象换过实例
    quiet = [aid for aid, a in execs if all(t[4:] == bj.RELAY for t in a["exec"]["touched"])]
    assert any(led.hand[aid] is not None for aid in quiet)  # 没连自己的目标的命令：沿用上一条的
    assert [r for r in led.scope if "granted" not in r] == [
        {"resource": "net", "pattern": bj.RELAY, "actions": ["connect"]}
    ]
    assert len([r for r in led.scope if "granted" in r]) == len(objects)
    _, rows = bj._view(led, led.events, P)
    assert {r["id"]: r.get("focus") for r in rows if r["kind"] == "exec"} == led.hand
    assert bj._foci(led, [aid for aid, _ in execs[:0]]) == []
    some = bj._foci(led, [aid for aid, _ in execs])
    assert [n for _, n in some if _ is not None] == sorted((n for k, n in some if k is not None), reverse=True)
    bare = [bj.build(BY_NAME["没有笔记"], i) for i in range(BY_NAME["没有笔记"].seeds)]
    assert sum(1 for x in bare if set(x.hand.values()) - {None}) > len(bare) // 2  # 没有笔记的账多半也有对象


def test_the_truth_is_kept_apart_from_the_code_under_measure():
    """真值是造账时另记的：被整栏覆盖的单元算作废（归拢之后确实不在了），其余的归拢之后都在；状态取最后写的。"""
    led = bj.build(BY_NAME["长场"], 2)
    k = len(led.events)
    live, states, cur = bj._truth(led, k)
    notes = carry.notes_of(dict(led.events), bj.PID, lambda h: led.blobs[h])
    folded = _dump(carry.fold(notes))
    dead = [u for u in led.units if u.dead is not None]
    assert dead and all(u.col in carry.LATEST for u in dead) and not any(u.mark in folded for u in dead)
    assert live and all(u.mark in folded for u in live)
    assert states and set(states.values()) <= set(carry.STATES)
    assert cur is None or states[cur] == "doing"
    # 切在更早的地方：那之后才写的单元不算，那之后才作废的还算
    early = k // 2
    live_early, _, _ = bj._truth(led, early)
    assert all(u.born < early for u in live_early)
    assert any(u.dead is not None and u.dead >= early for u in live_early)


def test_cuts_fall_after_notes_after_commands_and_at_the_end():
    import random

    led = bj.build(BY_NAME["长场"], 3)
    got = bj.cuts(led, random.Random(0))
    assert got == sorted(set(got)) and got[-1] == len(led.events) and len(got) <= bj.CUTS_MAX
    kinds = {led.events[k - 1][1]["class"] for k in got}
    assert kinds == {"exec", "authored"}


def test_the_repo_passes_every_gate_and_the_baseline_is_current():
    """CI 那一步。初值与此刻逐项相同：直接在场的占比升了也要把初值跟着抬（单独一份量具改动）。
    例外只有一种：火已经升到初值里预告的下一版、初值还没按它重记的那一小段（见 `awaited`）。"""
    lines: list[str] = []
    assert bj.main(["--check", str(BASELINE)], lines.append) == 0, lines
    base = json.loads(BASELINE.read_text(encoding="utf-8"))
    now = bj.readout()
    assert base["rule"] == bj.RULE and base["why"] and "〔" not in base["why"]
    if bj.awaited(now, base):
        f = now["fire"]
        assert lines == [f"{bj.PASSED}；火已是初值里预告的 {f['id']}@{f['ver']}，初值等重记"]
        assert now["params"] == base["params"] and base["awaiting"]["why"]
    else:
        assert lines == [bj.PASSED]
        assert {k: v for k, v in now.items() if k != "failures"} == {
            k: v for k, v in base.items() if k not in ("why", "awaiting")
        }
    assert now["failures"] == [] and set(now["shapes"]) == set(BY_NAME)
    strict = [s.name for s in bj.SHAPES if s.strict and s.items[1]]
    assert all(now["shapes"][n]["current_direct"]["of"] > 500 for n in strict)  # 这一条不是空过的
    assert all(now["shapes"][n]["left_direct"]["of"] > 40 for n in strict)  # 第 2 版加的两条也不是空过的
    assert all(sh["focus"]["of"] > 200 for sh in now["shapes"].values())
    assert now["shapes"]["超大"]["classes"]["事实"]["two_shows"] > 0  # 事项多过一览上限的，读回要两次
    assert all(d["lost"] == 0 for sh in now["shapes"].values() for d in sh["classes"].values())


def _wrap_project(monkeypatch, change):
    real = carry.project

    def fake(**kw):
        carried, text = real(**kw)
        return carried, change(text)

    monkeypatch.setattr(carry, "project", fake)


def _drop_section(text: str, head: str) -> str:
    out, skip = [], False
    for ln in text.splitlines(keepends=True):
        if ln.startswith("## "):
            skip = ln.startswith(head)
        if not skip:
            out.append(ln)
    return "".join(out)


@pytest.mark.parametrize(
    ("gate", "change"),
    [
        ("current_direct", lambda t: _drop_section(t, "## 运行中记下的约束")),
        ("overview", lambda t: t.replace("- [做完]", "- [在做]")),
        ("within_budget", lambda t: t + "x" * 40_000),
        ("mechanical", lambda t: _drop_section(t, "## 最近的操作")),
        ("mechanical", lambda t: _drop_section(t, "## 上一窗最后几次调用的原文")),
        ("left_direct", lambda t: _drop_section(t, "## 上一笔笔记留下的")),
        ("focus", lambda t: t.replace("（这一段里，", "（")),
    ],
)
def test_a_broken_projection_trips_its_gate(monkeypatch, gate, change):
    assert _failing(bj.readout(shapes=QUICK)) == set()
    _wrap_project(monkeypatch, change)
    r = bj.readout(shapes=QUICK)
    assert gate in _failing(r)
    bad = bj.gate(r, r)
    assert any(x.startswith(f"{gate}：") for x in bad) and any(x.startswith("  例：") for x in bad)


def test_a_projection_that_depends_on_anything_but_the_ledger_trips_the_gate(monkeypatch):
    calls = [0]

    def stamp(text: str) -> str:
        calls[0] += 1
        return text if calls[0] % 7 else text.replace("# ⑧", "# ⑧ ", 1)

    _wrap_project(monkeypatch, stamp)
    assert "deterministic" in _failing(bj.readout(shapes=QUICK))


def test_commands_put_on_the_wrong_object_trip_the_gate(monkeypatch):
    """对象认错的三种：按实例起名（同一件事换了实例成了两个对象）、把开题时给的目标也当信号、段里的次数不对。"""
    assert "focus" in _failing(bj.readout({**P, "focus_strip": ""}, shapes=QUICK))
    assert _failing(bj.readout(shapes=QUICK)) == set()
    real = carry.runtime_targets
    monkeypatch.setattr(carry, "runtime_targets", lambda scope, reqs, pid: [("relay.probe.test", 443, 443)])
    assert "focus" in _failing(bj.readout(shapes=QUICK))
    monkeypatch.setattr(carry, "runtime_targets", real)
    foci = carry.foci
    monkeypatch.setattr(carry, "foci", lambda run: [[k, n + 1] for k, n in foci(run)])
    assert "focus" in _failing(bj.readout(shapes=QUICK))


def test_a_state_that_cannot_be_read_back_is_counted_as_lost(monkeypatch):
    real = carry.listed

    def blind(lst, notes, rows, **kw):
        got = real(lst, notes, rows, **kw)
        return {**got, "item": {}, "constraints": []} if lst == "notes" else got

    monkeypatch.setattr(carry, "listed", blind)
    r = bj.readout(shapes=QUICK)
    assert _failing(r) == {"reachable"}
    assert r["shapes"]["常见"]["classes"]["认知"]["lost"] > 0 and r["shapes"]["常见"]["classes"]["进度"]["lost"] == 0


def test_numbers_that_do_not_match_the_listing_trip_the_gate(monkeypatch):
    real = carry.listed

    def shifted(lst, notes, rows, **kw):
        if lst == "activity" and kw.get("rng"):
            lo, hi = kw["rng"]
            kw = {**kw, "rng": (lo + 1, hi + 1)}
        return real(lst, notes, rows, **kw)

    monkeypatch.setattr(carry, "listed", shifted)
    assert "numbering" in _failing(bj.readout(shapes=QUICK))


def test_a_small_budget_keeps_everything_readable_and_shows_less():
    # 3000 字：比“预算很小”那个题型还小。再小（2500）操作清单的尾部 30 行就不一定装得全，那是另一条门管的事
    small = dataclasses.replace(BY_NAME["常见"], seeds=3, landing=3000, strict=False)
    a, b = bj.readout(shapes=(QUICK[0],)), bj.readout(shapes=(small,))
    assert _failing(b) == set()
    assert b["total"]["all_direct"]["permille"] < a["total"]["all_direct"]["permille"]


def test_the_gate_holds_the_share_shown_directly_and_voids_a_stale_baseline():
    now = bj.readout(shapes=QUICK)
    assert bj.gate(now, now) == []
    higher = json.loads(_dump(now))
    higher["shapes"]["常见"]["all_direct"]["permille"] += 1
    bad = bj.gate(now, higher)
    assert len(bad) == 1 and bad[0].startswith("常见：直接在场的占比降了")
    lower = json.loads(_dump(now))
    lower["shapes"]["常见"]["all_direct"]["permille"] -= 1
    assert bj.gate(now, lower) == []  # 升了不红（初值与此刻逐项相同由上面那条测试守）
    for key, other in (("rule", "0"), ("fire", {"id": carry.FIRE, "ver": 1}), ("params", {})):
        stale = {**now, key: other}
        assert any(x.startswith(f"{key} 与初值不同") for x in bj.gate(now, stale))
    missing = {**now, "shapes": {}}
    assert any("不在初值里" in x for x in bj.gate(now, missing))


def test_a_baseline_can_announce_the_next_version_of_the_fire(tmp_path):
    """火的版本在被量的一侧、初值在量具的一侧，不许同一个改动里动。升版之前初值先预告下一版：被量的改动合进来
    之后探针照过，必须满分的各条照查、占比照样不许降，只有“火与初值不同”不算错；预告的不是这一版照旧红；
    数法、参数变了照旧红；按新版重写初值时预告自动去掉。"""
    now = bj.readout(shapes=QUICK)
    nxt = {"id": carry.FIRE, "ver": now["fire"]["ver"]}
    old = {**json.loads(_dump(now)), "fire": {"id": carry.FIRE, "ver": now["fire"]["ver"] - 1}}
    assert any(x.startswith("fire 与初值不同") for x in bj.gate(now, old)) and not bj.awaited(now, old)
    told = {**old, "awaiting": {"fire": nxt, "why": "下一版"}}
    assert bj.awaited(now, told) and bj.gate(now, told) == []
    other = {**old, "awaiting": {"fire": {"id": carry.FIRE, "ver": now["fire"]["ver"] + 1}}}
    assert not bj.awaited(now, other) and any(x.startswith("fire 与初值不同") for x in bj.gate(now, other))
    # 预告只放过火的版本：占比降了、数法或参数不同、必须满分的没满分，照旧红
    higher = json.loads(_dump(told))
    higher["shapes"]["常见"]["all_direct"]["permille"] += 1
    assert [x.split("：")[0] for x in bj.gate(now, higher)][:1] == ["常见"]
    assert any(x.startswith("params 与初值不同") for x in bj.gate(now, {**told, "params": {}}))
    assert any(x.startswith("rule 与初值不同") for x in bj.gate(now, {**told, "rule": "0"}))
    broken = json.loads(_dump(now))
    broken["total"]["reachable"]["ok"] -= 1
    assert any(x.startswith("reachable：") for x in bj.gate(broken, told))
    # 火还是初值那一版：预告不起作用（照常逐项比）
    same = {**json.loads(_dump(now)), "awaiting": {"fire": {"id": carry.FIRE, "ver": now["fire"]["ver"] + 1}}}
    assert not bj.awaited(now, same) and bj.gate(now, same) == []
    # 命令行：过了说一句等重记；重写初值不带预告
    f = tmp_path / "b.json"
    f.write_text(json.dumps({**told, "why": "旧的理由"}, ensure_ascii=False), encoding="utf-8")
    lines: list[str] = []
    real, bj.SHAPES = bj.SHAPES, QUICK
    defaults = bj.readout.__defaults__
    bj.readout.__defaults__ = (None, QUICK)
    try:
        assert bj.main(["--check", str(f)], lines.append) == 0
        assert lines == [f"{bj.PASSED}；火已是初值里预告的 {carry.FIRE}@{nxt['ver']}，初值等重记"]
        assert bj.main(["--write", str(f)], lines.append) == 0
    finally:
        bj.SHAPES = real
        bj.readout.__defaults__ = defaults
    doc = json.loads(f.read_text(encoding="utf-8"))
    assert "awaiting" not in doc and doc["fire"] == nxt and doc["why"] == "旧的理由"


def test_the_params_come_from_the_fire_and_can_be_overridden():
    r = bj.readout(shapes=QUICK)
    f = fire(carry.FIRE)
    assert r["fire"] == {"id": f["id"], "ver": f["ver"]} and r["params"]["landing_chars"] == P["landing_chars"]
    assert r["params"] == {k: P[k] for k in bj.PARAMS} and "focus_strip" in bj.PARAMS
    roomy = bj.readout({**P, "landing_chars": 48_000, "activity_tail": 10}, shapes=QUICK)
    assert roomy["params"]["landing_chars"] == 48_000 and _failing(roomy) == set()
    # 预算小到当前事项都装不下：写得合规矩的题型上“当前在场”那一条如实变红（读得回仍然满分）
    tight = bj.readout({**P, "landing_chars": 1500}, shapes=QUICK)
    assert "current_direct" in _failing(tight) and "reachable" not in _failing(tight)


def test_the_command_line_writes_and_prints(tmp_path, monkeypatch):
    monkeypatch.setattr(bj, "SHAPES", QUICK)
    monkeypatch.setattr(bj.readout, "__defaults__", (None, QUICK))
    lines: list[str] = []
    out = tmp_path / "b.json"
    assert bj.main(["--write", str(out)], lines.append) == 0 and "why 要手填" in lines[0]
    doc = json.loads(out.read_text(encoding="utf-8"))
    assert doc["why"] == "" and set(doc["shapes"]) == {"常见", "没有笔记"} and "failures" not in doc
    doc["why"] = "留着"
    out.write_text(json.dumps(doc), encoding="utf-8")
    lines.clear()
    assert bj.main(["--write", str(out)], lines.append) == 0 and "why 要手填" not in lines[0]
    assert json.loads(out.read_text(encoding="utf-8"))["why"] == "留着"  # 重写不丢理由
    lines.clear()
    assert bj.main(["--check", str(out)], lines.append) == 0
    doc["shapes"]["常见"]["all_direct"]["permille"] = 1000
    out.write_text(json.dumps(doc), encoding="utf-8")
    lines.clear()
    assert bj.main(["--check", str(out)], lines.append) == 1 and "直接在场的占比降了" in lines[0]
    lines.clear()
    assert bj.main([], lines.append) == 0 and f"边界探针 第 {bj.RULE} 版数法" in lines[0] and "常见" in lines[0]
    assert "留下的在" in lines[0] and "对象一致" in lines[0]
    lines.clear()
    assert bj.main(["--json"], lines.append) == 0 and json.loads(lines[0])["rule"] == bj.RULE
