"""离线模拟赛（焚决 20 BJ6）：确定性、三种编排抽同一串运气、钱不超、读数的方向。

方向只在钱够用的设定（每个题组缺省的花费速度）上断言：在那里，自动分派解出的不少于自己按时换题的单个会话，
后者多于不换题的串行。钱很紧时（同一份钱只够一个会话跑到收尾线的一半）自动分派不一定胜过单个会话：这是已知的
短处，写在设计 20 第 5 节，这里核按速度给足比按份额摊薄好，并且在第一道就卡住的题组上仍胜过串行。
"""

from __future__ import annotations

import json
import statistics
from dataclasses import replace
from pathlib import Path

import pytest
from paoding_eval import sim

SEEDS = range(20)
ROOT = Path(__file__).resolve().parents[2]


def mean(fn, s, attr="solved"):
    return statistics.fmean(getattr(fn(s, k), attr) for k in SEEDS)


def test_the_auto_policy_uses_the_live_orchestration_parameters():
    fire = json.loads((ROOT / "fenjue/src/paoding_fenjue/fires/h2.sinan.json").read_text(encoding="utf-8"))
    assert fire["params"]["broad_first"] == sim.AUTO_LIVE


def test_runs_are_deterministic_and_share_one_stream_of_luck():
    s = sim.SETUPS["mixed"]
    for fn in sim.POLICIES.values():
        assert fn(s, 3) == fn(s, 3)
    a, b = sim.Luck(7, 0.5), sim.Luck(7, 0.5)
    b.draw(2)  # 别的题先抽不影响这道题的第 k 次
    assert [a.draw(1) for _ in range(3)] == [b.draw(1) for _ in range(3)]
    assert sim.Luck(8, 0.5).draw(1) != sim.Luck(7, 0.5).draw(1)


@pytest.mark.parametrize("name", ["mixed", "stuck-first", "one-hard"])
def test_with_enough_money_auto_solves_at_least_as_many_as_switching_and_switching_beats_serial(name):
    s = sim.SETUPS[name]
    serial, switch, auto = (mean(sim.POLICIES[p], s) for p in ("serial", "switch", "auto"))
    assert auto >= switch > serial


def test_a_stuck_first_item_does_not_hold_up_the_rest():
    s = sim.SETUPS["stuck-first"]
    assert mean(sim.run_serial, s) == 0  # 不换题：第一道做不出，后面的都没碰到
    firsts = [sim.run_auto(s, k).first_s for k in SEEDS]
    assert all(x is not None and x < 3600 for x in firsts)


def test_easy_sets_finish_earlier_in_parallel():
    s = sim.SETUPS["easy"]
    assert mean(sim.run_auto, s) == mean(sim.run_serial, s) == 6
    assert mean(sim.run_auto, s, "end_s") < mean(sim.run_serial, s, "end_s") / 2


def test_a_single_item_plan_is_not_split():
    s = sim.SETUPS["single"]
    for k in SEEDS:
        a, b = sim.run_auto(s, k), sim.run_serial(s, k)
        assert (a.solved, a.end_s, a.hands) == (b.solved, b.end_s, 0)


@pytest.mark.parametrize("rate", [500, 1000, 3000])
@pytest.mark.parametrize("name", sorted(sim.SETUPS))
def test_no_policy_spends_more_than_the_budget(name, rate):
    s = replace(sim.SETUPS[name], rate_milli_h=rate)
    for fn in sim.POLICIES.values():
        for k in range(5):
            r = fn(s, k)
            assert r.spent_milli <= s.budget_milli + len(s.need_s) * 2  # 逐次向上取整的零头
            assert r.end_s <= s.window_s + 1e-6


def test_time_on_items_that_cannot_be_done_is_bounded_by_the_tries():
    s = sim.SETUPS["mixed"]
    p = sim.ap.Params.of(sim.AUTO_LIVE)
    assert p is not None
    impossible = sum(1 for x in s.need_s if x is None)
    for k in SEEDS:
        assert sim.run_auto(s, k).wasted_s <= impossible * p.max_tries * p.deep_cap_s


def test_when_money_is_tight_funding_each_hand_for_its_box_beats_spreading_shares():
    """钱只够一个会话跑半程时：按速度给足每一份（线上知道速度时的做法）比按份额摊薄解出的多，在第一道就卡住的
    题组上仍胜过不换题的串行。按份额摊薄的那种在这里会输给串行（设计 20 第 5 节）。"""
    for name in ("mixed", "easy", "stuck-first"):
        s = replace(sim.SETUPS[name], rate_milli_h=3000)
        assert mean(sim.run_auto, s) > mean(sim.run_auto, replace(s, rate_seen=None))
    s = replace(sim.SETUPS["stuck-first"], rate_milli_h=3000)
    assert mean(sim.run_auto, s) > mean(sim.run_serial, s)


def test_the_command_prints_one_table_per_setup(capsys):
    assert sim.main(["--seeds", "2", "--setup", "mixed", "--setup", "single", "--rate", "800"]) == 0
    out = capsys.readouterr().out
    assert out.count("题组 ") == 2 and "每个会话每小时 800 毫美元" in out
    for p in sim.POLICIES:
        assert f"\n{p} " in out
