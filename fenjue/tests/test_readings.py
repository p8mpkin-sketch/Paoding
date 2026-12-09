"""进化读数的读端（GET /v1/evolution，paoding_fenjue.evolution）：品阶史、炼档结局统计、常设留出两臂。"""

from __future__ import annotations

import json
from importlib import resources
from pathlib import Path

import pytest

from paoding_fenjue import shapes
from paoding_fenjue.readings import evolution

ROOT = Path(__file__).resolve().parents[2]
D001 = json.loads((ROOT / "docs/design/fenjue/dossiers/001-replayable-live.json").read_text(encoding="utf-8"))
OLD = "9770a71f87236df2e29e320e75b1c9a6c3bc2ef64d449fb54954dd25a390ace9"  # #125 之前：没有常设留出

# 焚决 23 汰掉 H6 常设留出之前的最后一版功法：留出的机制照旧（炼化装新火时上一团进留出），测试在它上面量
HELD = "a445d5e94673b3d3da73e3ed399e21fea35e29409945b4f2bf198b00da8e806f"


@pytest.fixture
def held(monkeypatch):
    """此刻的功法换成带 H6 常设留出的那一版（存档里的原件）。"""
    path = resources.files("paoding_fenjue").joinpath(f"archive/gongfa/{HELD}.json")
    monkeypatch.setenv(shapes.GONGFA_ENV, str(path))
    shapes.gongfa.cache_clear()
    yield
    monkeypatch.delenv(shapes.GONGFA_ENV, raising=False)
    shapes.gongfa.cache_clear()


def task(pid: str, stamp: str | None, terminal: str | None = "delivered", spent: int = 100, wall: int = 60):
    p = {"id": pid, **({"gongfa": {"jie": 2, "digest": stamp}} if stamp else {})}
    row = {"id": pid, "closed": terminal is not None, "terminal": terminal, "spent_usd_milli": spent,
           "wall": {"elapsed_s": wall}}  # fmt: skip
    return p, row


def run(tasks, dossiers=(D001,)):
    return evolution(list(dossiers), {p["id"]: p for p, _ in tasks}, [r for _, r in tasks])


def split(n: int) -> tuple[list[str], list[str]]:
    v = shapes.current()
    ids = [f"t{i}" for i in range(n)]
    return [i for i in ids if not v.in_holdout(i, "H6")], [i for i in ids if v.in_holdout(i, "H6")]


def test_history_and_outcome_tally():
    out = run([])
    assert out["current"]["jie"] == 2 and out["current"]["holdout_permille"] == 100
    assert [h["jie"] for h in out["history"]] == [0, 1, 2] and out["history"][2]["dossier"] == "001"
    assert out["outcomes"] == {
        "huolian": 1,
        "helian": 0,
        "buji": 0,
        "binghuo": 0,
        "fanshi": 0,
        "manual": 0,
        "decided": 1,
        "pending": 0,
        "reverted": 0,
    }
    [d] = out["dossiers"]
    assert d["fire"] == "h6.activity-ledger@1" and d["replaces"] == ["h6.activity"]
    assert d["verdict"]["outcome"] == "huolian" and d["verdict"]["jie"] == 2 and d["readings"]


def test_undecided_and_reverted_dossiers_are_counted_apart():
    draft = {**D001, "dossier": "002", "name": "x", "status": "readings_ready", "verdict": None}
    gone = {**D001, "dossier": "003", "name": "y", "status": "reverted", "reverts": [{"by": "cz", "why": "w"}]}
    t = run([], [D001, draft, gone])["outcomes"]
    assert (t["huolian"], t["decided"], t["pending"], t["reverted"]) == (2, 2, 1, 1)


@pytest.mark.usefixtures("held")
def test_holdout_arms_follow_the_version_each_task_was_opened_under():
    main, held = split(80)
    assert main and held  # 10% 留出：八十道题里两边都有
    live = shapes.gongfa()["digest"]
    tasks = [task(i, live, "delivered") for i in main] + [task(i, live, "unsolved", spent=50) for i in held]
    tasks += [task("old1", OLD), task("pre1", None)]  # 没有留出的那一版、焚决之前：不进任何一臂
    [h] = run(tasks)["holdout"]
    assert (h["slot"], h["holdout"], h["active"], h["dossier"], h["live"]) == (
        "H6",
        "h6.activity@1",
        "h6.activity-ledger@1",
        "001",
        True,
    )
    assert h["main"]["tasks"] == len(main) and h["main"]["done_rate"] == 1.0
    assert h["held"]["tasks"] == len(held) and h["held"]["done_rate"] == 0.0 and h["held"]["avg_spent_usd_milli"] == 50
    assert h["retire_signal"]


def test_tasks_are_grouped_by_the_version_they_were_opened_under():
    live = shapes.gongfa()["digest"]
    out = run([task("a", live), task("b", live, None), task("c", OLD), task("d", None, "unsolved")])
    vs = {(v["jie"], v["digest"]): v for v in out["versions"]}
    assert vs[(2, live)]["tasks"] == 2 and vs[(2, live)]["open"] == 1 and vs[(2, live)]["current"]
    assert vs[(2, OLD)]["done"] == 1 and not vs[(2, OLD)]["current"]
    assert vs[(0, None)]["done_rate"] == 0.0


@pytest.mark.usefixtures("held")
def test_a_live_holdout_is_listed_before_any_task_lands_in_it():
    [h] = run([])["holdout"]
    assert h["main"]["tasks"] == 0 and h["held"]["done_rate"] is None


@pytest.mark.usefixtures("held")
def test_repinned_tasks_get_their_own_row_and_stay_out_of_both_arms():
    """体质修炼 003：改钉过的题前后用了两版，版本表里单列一行（按改钉到的那一版），不进常设留出的任何一臂。"""
    main, held = split(40)
    live = shapes.gongfa()["digest"]
    moved = [task(i, live) for i in main[:2]] + [task(i, live) for i in held[:1]]
    for p, _ in moved:
        p["repins"] = [{"seq": 5, "ts": 0, "to": {"jie": 2, "digest": OLD}, "reason": "r"}]
    out = run([task("a", live), *moved])
    rows = {(v["jie"], v["digest"], v["repinned"]): v for v in out["versions"]}
    assert rows[(2, live, False)]["tasks"] == 1 and rows[(2, live, False)]["current"]
    assert rows[(2, OLD, True)]["tasks"] == 3 and not rows[(2, OLD, True)]["current"]
    [h] = out["holdout"]
    assert h["main"]["tasks"] + h["held"]["tasks"] == 1  # 只有没改钉的 a
    assert {(r["jie"], r["digest"]) for r in out["archive"]} >= {(2, OLD), (2, live)}
    assert [r["digest"] for r in out["archive"] if r["current"]] == [live]


def test_each_dossier_carries_its_gate_mark_origin_and_measure_lines():
    """两个记号公开显示（现行设计 4.4、4.8）：读的一侧每份炼档带出原形门的记号、出身、量具改动行数。
    过了门的、还没出读数的、不归门管的炼档，记号是空的。"""
    base = {**D001, "verdict": None, "status": "readings_ready"}
    unjudged = {**base, "dossier": "002", "yuanxing_gate": {"state": "unjudged", "why": []}, "origin": "自炼",
                "measure_lines_changed": 0}  # fmt: skip
    failed = {**base, "dossier": "003", "yuanxing_gate": {"state": "failed", "why": ["x"]}, "origin": "手工"}
    passed = {**base, "dossier": "004", "yuanxing_gate": {"state": "passed", "why": []}, "origin": "修订"}
    waiting = {**base, "dossier": "005", "status": "design_approved"}
    rows = {d["dossier"]: d for d in run([], [D001, unjudged, failed, passed, waiting])["dossiers"]}
    assert [rows[n]["gate_mark"] for n in ("001", "002", "003", "004", "005")] == [
        None,
        "原形门未判",
        "原形门未过",
        None,
        None,
    ]
    assert [rows[n]["origin"] for n in ("001", "002", "003", "004", "005")] == [None, "自炼", "手工", "修订", None]
    assert rows["002"]["measure_lines_changed"] == 0 and rows["001"]["measure_lines_changed"] is None


def test_hand_made_dossiers_are_counted_apart_and_never_as_a_success():
    verdict = {"by": "cz", "date": "2026-11-28", "outcome": "helian", "conditions": [], "system": "helian",
               "installed": "手工修订", "mark": "原形门未判"}  # fmt: skip
    hand = {**D001, "dossier": "003", "origin": "手工", "status": "adopted", "verdict": verdict}
    out = run([], [D001, hand])
    t = out["outcomes"]
    assert (t["huolian"], t["helian"], t["manual"], t["decided"]) == (1, 0, 1, 2)
    row = out["dossiers"][1]["verdict"]
    assert (row["installed"], row["mark"], row["system"]) == ("手工修订", "原形门未判", "helian") and "jie" not in row


def test_each_dossier_carries_the_gate_the_trial_record_and_the_paired_counts():
    """试火记录与结局的只读页（18 U4）读的一侧：原形门的状态与理由、试火记录在炼档里的那一笔、结局的理由、
    每一维的五条臂与噪声底、吸收目标维的四格计数。用判定函数的金丝雀「封顶」走一遍真的判定，形状照它。"""
    from paoding_fenjue import lianhua as lh

    [(_, capped, want)] = [c for c in lh.canaries() if c[0] == "封顶"]
    outcome, why = lh._judge(capped, gate=True)
    assert outcome == want == "buji"
    d = {
        **D001,
        **capped,
        "dossier": "003",
        "status": "readings_ready",
        "verdict": None,
        "outcome_proposed": outcome,
        "outcome_why": why,
        "trial_record": {
            "hash": "a" * 64,
            "plan_hash": "b" * 64,
            "items": 200,
            "cost_usd_milli": 41250,
            "canaries": {"bench": "st-0123456789abcdef", "records": ["c" * 64, "d" * 64, "e" * 64]},
        },
    }
    rows = {r["dossier"]: r for r in run([], [D001, d])["dossiers"]}
    row = rows["003"]
    assert row["gate"]["state"] == "failed" and row["gate_mark"] == "原形门未过"
    assert row["gate"]["why"] and "落后" in row["gate"]["why"][0]
    assert row["trial"] == {
        "hash": "a" * 64,
        "plan_hash": "b" * 64,
        "items": 200,
        "cost_usd_milli": 41250,
        "canaries": {"bench": "st-0123456789abcdef", "records": 3},
    }
    assert row["outcome_proposed"] == "buji" and row["outcome_why"] == why
    target, leaks, cost = row["readings"]
    assert target["target"] is True and target["n"] == 40 and target["yuanxing"] == "未过"
    assert set(target["pairs"]) == {"B:B1", "F:B", "F:A1", "F:A0"}
    assert target["pairs"]["F:A0"] == {"both": 24, "first": 1, "second": 12, "neither": 3}
    assert {k: leaks[k] for k in ("B", "A1", "F", "m")} == {"B": 0, "A1": 0, "F": 0, "m": 0}
    assert cost["verdict"] and "pairs" not in cost
    # 还没出读数的、划线之前的：没有门、没有试火记录
    assert rows["001"]["gate"] is None and rows["001"]["trial"] is None and rows["001"]["outcome_why"] == []
