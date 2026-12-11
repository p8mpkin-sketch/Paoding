"""多题并行的钱池（焚决 26 QY6；h2.sinan@7 的 parallel）：纯函数，司南与工具宿主共用。"""

from __future__ import annotations

from paoding_adapter import autopilot as ap
from paoding_adapter import pool

P = pool.Params()


def view(cap=950, spent=0, reserved=0, verify_spent=0):
    return {
        "cap": {"usd_milli": cap},
        "spent": {"usd_milli": spent},
        "reserved": {"usd_milli": reserved},
        "verify_spent": {"usd_milli": verify_spent},
    }


PROBLEM = {"budget": {"verify_share": 0.2}, "review": True}
LEAD = {"kind": "solve", "reserve": {"usd_milli": 80}}


def test_params_are_read_only_when_parallel_is_on():
    assert pool.Params.of({}) is None
    assert pool.Params.of({"parallel": {"on": False, "max": 9}}) is None
    assert pool.Params.of({"parallel": {"on": True}}) == P
    assert pool.Params.of({"parallel": {"on": True, "max": 2, "lead_milli": 60, "share_cap": 150}}) == pool.Params(
        2, 60, 150
    )


def test_the_constants_match_the_kernel():
    assert pool.SPAWN_MIN == ap.SPAWN_MIN  # 与内核 work.SPAWN_MIN_USD_MILLI 同一个数（autopilot 那边钉着）
    assert pool.wrap_up(950) == 95 and pool.wrap_up(951) == 96


def test_the_pool_keeps_the_wrap_up_the_review_and_a_share_for_the_lead():
    """950 的题、开了复核（验证份额两成）：钱池 = 950 − 95 收尾 − 190 复核 − 80 领头的 = 585；领头的在途时
    它的预留已经算在 reserved 里，不再另留。"""
    assert pool.pool_of(view(), PROBLEM, [], P, keep_verify=True) == 585
    assert pool.pool_of(view(reserved=80), PROBLEM, [LEAD], P, keep_verify=True) == 585
    assert pool.pool_of(view(), {**PROBLEM, "review": False}, [], P, keep_verify=True) == 775
    assert pool.pool_of(view(), PROBLEM, [], P, keep_verify=False) == 775
    # 复核在途：它的预留已在 reserved 里，验证份额里只再留没被占的
    ver = {"kind": "verify", "reserve": {"usd_milli": 150}}
    assert pool.pool_of(view(reserved=150), PROBLEM, [ver], P, keep_verify=True) == 585
    assert pool.pool_of(view(spent=900), PROBLEM, [], P, keep_verify=True) == 0  # 不为负


def test_a_share_splits_the_pool_by_who_is_waiting_capped_and_never_below_the_floor():
    assert pool.share(585, 6, P) == 97  # 第一遍：按件平分（广）
    assert pool.share(585, 1, P) == 300  # 深做的一件也给别的件留钱
    assert pool.share(99, 2, P) == 0  # 不到 50：此刻不派，等别的子任务回钱
    assert pool.share(100, 2, P) == 50
    assert pool.share(585, 0, P) == 0


def test_the_lead_takes_only_its_small_share():
    assert pool.lead_reserve(5000, P) == 80
    assert pool.lead_reserve(30, P) == 30
    assert pool.lead_reserve(-5, P) == 1


def test_only_spawns_without_a_share_are_pooled_and_only_untargeted_solves_lead():
    assert pool.pooled({"id": "sp_1", "item": 1}) and not pool.pooled({"id": "sp_1", "usd_milli": 200})
    assert pool.is_lead({"kind": "solve"}) and not pool.is_lead({"kind": "solve", "target": "sp_1"})
    assert not pool.is_lead({"kind": "verify"})


# ---------- 第二版（h2.sinan@8：probe、wrap_at；焚决 27 第 7 节） ----------

P2 = pool.Params(probe=120, wrap_at=0.75)


def sp(i: int, item: int, state: str = "pending") -> dict:
    return {"id": f"sp_{i}", "item": item, "state": state}


def test_the_second_version_params_are_read_and_default_to_the_first():
    on = {"parallel": {"on": True, "probe": 120, "wrap_at": 0.75}}
    assert pool.Params.of(on) == P2
    assert (P.probe, P.wrap_at) == (0, 0.0)


def test_a_first_round_share_is_a_small_probe_split_by_who_waits_for_one():
    assert pool.share2(1725, 6, 0, True, P2) == 120  # 2 美元的题、六件：每件探路 120，不是把池子分光
    assert pool.share2(585, 6, 0, True, P2) == 97  # 钱紧：按件平分，不到上限
    assert pool.share2(0, 6, 0, True, P2) == 0


def test_a_deep_share_leaves_a_probe_for_each_first_round_waiting_then_splits_the_rest_capped():
    assert pool.share2(1000, 2, 1, False, P2) == 300  # 1000 − 2×120 = 760，一件深做：至多 300
    assert pool.share2(1000, 2, 4, False, P2) == 190  # 760 / 4
    assert pool.share2(280, 2, 1, False, P2) == 0  # 280 − 240 = 40 < 50：先保头一轮
    assert pool.share2(1000, 0, 0, False, P2) == 0  # 没有等着深做的


def test_when_an_even_split_is_below_the_floor_the_one_being_sent_takes_what_there_is():
    """r11：钱池剩 95、三件等着，平分 31 不到 50，整池闲着。第二版：正要派的这一件拿走可分的（至多上限）。"""
    assert pool.share2(95, 3, 0, True, P2) == 95
    assert pool.share2(400, 0, 3, False, P2) == 133
    assert pool.share2(120, 0, 3, False, P2) == 120
    assert pool.share2(49, 1, 0, True, P2) == 0  # 不够一份的下限：不派


def test_a_spawn_is_first_round_until_its_object_has_been_sent_once():
    spawns = [sp(1, 1, "done"), sp(2, 1), sp(3, 2), sp(4, 3, "running"), sp(5, 3)]
    assert not pool.first(spawns[1], spawns)  # 第 1 件做过一次：再交的是深做
    assert pool.first(spawns[2], spawns)  # 第 2 件没派过
    assert not pool.first(spawns[4], spawns)  # 第 3 件有一个在做：同名再交的也是深做


def test_next_share_picks_the_round_of_the_target_or_the_best_one_and_the_first_version_is_unchanged():
    spawns = [sp(1, 1, "done"), sp(2, 1), sp(3, 2), sp(4, 3)]
    assert pool.next_share(1000, spawns, P2, spawns[2]) == 120  # 头一轮
    assert pool.next_share(1000, spawns, P2, spawns[1]) == 300  # 深做：1000 − 2×120 = 760，至多 300
    assert pool.next_share(1000, spawns, P2) == 300  # 不给目标：各件里最大的一份
    assert pool.next_share(1000, spawns, P) == pool.share(1000, 3, P) == 300  # 第一版：照旧按等着的个数平分
    assert pool.next_share(585, spawns, P) == 195
    assert pool.next_share(1000, [sp(1, 1, "done")], P2) == 0  # 没有等着的
    pooled_only = [*spawns, {"id": "sp_9", "item": 4, "state": "pending", "usd_milli": 200}]
    assert pool.next_share(1000, pooled_only, P2, spawns[2]) == 120  # 带份额的不是钱池的，不算等着
