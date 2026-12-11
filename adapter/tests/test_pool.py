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
