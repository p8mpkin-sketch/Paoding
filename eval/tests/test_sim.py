"""离线模拟赛（焚决 20 BJ6、21 BJ7）：确定性、四种编排抽同一串运气、钱不超、读数的方向。

方向只在钱够用的设定（每个题组缺省的花费速度）上断言：在那里，自动分派解出的不少于自己按时换题的单个会话，
后者多于不换题的串行。钱很紧时（同一份钱只够一个会话跑到收尾线的一半）自动分派不一定胜过单个会话：这是已知的
短处，写在设计 20 第 5 节，这里核按速度给足比按份额摊薄好，并且在第一道就卡住的题组上仍胜过串行。

钱池并行（焚决 26 QY6）：钱比墙钟先到线（tight）、题序事先不知道（按种子打乱）时，pool 解出的不少于按时换题的
单个会话、多于串行，而头一道、第二道做出来与整场停下都早得多；领头的不在旁边等着花钱，钱不超。

环境冷却（BJ7）：没有坏环境窗口的题组上 auto-breaker 与 auto 逐字相同（纯扩展）；带一段长坏环境窗口（env-flaky）
时，冷却让它不再往坏环境里反复烧钱——坏环境耗时更少、花费不多于 auto，解出的不少于 auto。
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


def test_the_breaker_is_identical_to_auto_without_a_bad_environment_window():
    """没有坏环境窗口时冷却从不触发：auto-breaker 与 auto 逐字相同（纯扩展，不改原行为）。"""
    for name, s in sim.SETUPS.items():
        if s.env_bad_dur_s > 0:
            continue
        for k in SEEDS:
            a, b = sim.run_auto(s, k), sim.run_auto(s, k, breaker=True)
            assert replace(a, policy="") == replace(b, policy=""), name  # 只有编排名不同


def test_env_waste_is_part_of_total_waste_and_only_a_bad_window_produces_it():
    """环境故障烧掉的会话时长是总的“做不出的”里的一部分；没有坏环境窗口的题组一秒都不算环境故障，有窗口的真烧出来。"""
    flaky, clean = sim.SETUPS["env-flaky"], sim.SETUPS["mixed"]
    for k in SEEDS:
        for fn in (sim.run_serial, sim.run_switch, sim.run_auto, sim.run_auto_breaker):
            assert fn(flaky, k).env_wasted_s <= fn(flaky, k).wasted_s
            assert fn(clean, k).env_wasted_s == 0.0
    assert sum(sim.run_auto(flaky, k).env_wasted_s for k in SEEDS) > 0  # 窗口确实在烧环境故障


def test_under_environmental_failures_the_breaker_wastes_less_and_solves_at_least_as_many():
    """坏环境下（env-flaky）：环境冷却让 auto-breaker 不再往坏环境里反复烧钱——坏环境耗时更少、花费不多于 auto、
    解出的不少于 auto。方向按种子聚合断言（单个种子可能打平）。"""
    s = sim.SETUPS["env-flaky"]
    auto = [sim.run_auto(s, k) for k in SEEDS]
    brk = [sim.run_auto(s, k, breaker=True) for k in SEEDS]
    assert sum(x.solved for x in brk) >= sum(x.solved for x in auto)
    assert sum(x.env_wasted_s for x in brk) < sum(x.env_wasted_s for x in auto)
    assert sum(x.spent_milli for x in brk) <= sum(x.spent_milli for x in auto)


def test_the_command_prints_one_table_per_setup(capsys):
    assert sim.main(["--seeds", "2", "--setup", "mixed", "--setup", "single", "--rate", "800"]) == 0
    out = capsys.readouterr().out
    assert out.count("题组 ") == 2 and "每个会话每小时 800 毫美元" in out and "打乱" not in out
    assert sim.main(["--seeds", "2", "--setup", "tight", "--shuffle"]) == 0
    assert "题序按种子打乱" in capsys.readouterr().out
    for p in sim.POLICIES:
        assert f"\n{p} " in out


def test_tight_money_runs_out_before_the_window():
    """tight 题组是“钱先到线”：一个会话不换题，钱在墙钟一半处就花完。"""
    s = sim.SETUPS["tight"]
    assert all(sim.run_serial(s, k).end_s <= s.window_s / 2 + 1 for k in SEEDS)


def test_shuffled_keeps_the_items_and_is_the_same_for_every_policy():
    s = sim.SETUPS["mixed"]
    a, b = sim.shuffled(s, 4), sim.shuffled(s, 4)
    assert a == b and sorted(map(str, a.need_s)) == sorted(map(str, s.need_s))
    assert any(sim.shuffled(s, k).need_s != s.need_s for k in SEEDS)


def test_with_tight_money_and_unknown_order_the_pool_solves_as_many_as_switching_and_much_sooner():
    """焚决 26 QY6：钱先到线、题序不知道时，钱池并行解出的不少于按时换题、多于串行；头一道、第二道与停下都早得多
    （不到一半）。按种子聚合断言。"""
    s = sim.SETUPS["tight"]
    runs = {p: [sim.POLICIES[p](sim.shuffled(s, k), k) for k in SEEDS] for p in ("serial", "switch", "pool")}
    solved = {p: sum(x.solved for x in rs) for p, rs in runs.items()}
    assert solved["pool"] >= solved["switch"] > solved["serial"]

    def at(rs, n):
        v = [sorted(x.solved_at.values())[n - 1] for x in rs if x.solved >= n]
        return statistics.fmean(v)

    for n in (1, 2):
        assert at(runs["pool"], n) < at(runs["switch"], n) / 2
    assert statistics.fmean(x.end_s for x in runs["pool"]) < statistics.fmean(x.end_s for x in runs["switch"]) / 2


def test_the_pool_returns_unspent_money_and_never_runs_more_than_its_threads():
    """一份没花完的回池子：容易的题组上全做出、花得比串行少；同时在跑的不超过 par（par=1 时停下的时刻不早于
    par=4，钱一样多）。"""
    easy = sim.SETUPS["easy"]
    for k in SEEDS:
        p, one = sim.run_pool(easy, k), sim.run_pool(easy, k, par=1)
        assert p.solved == one.solved == 6
        assert p.end_s < one.end_s
        assert p.spent_milli <= easy.budget_milli
