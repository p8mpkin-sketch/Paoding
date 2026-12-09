"""自动分派与轮转的纯函数（焚决 20 BJ1、BJ2；h2.sinan@5 的 broad_first.auto）：给它计划、交过几次、谁在做、
离收尾多久、预留与已花，看它回的这一次该交哪几项、各给多少时间与钱、交代怎么写。

会话里怎么用（以主循环的名义提交、内核逐条校验、交付闸看计划）在 test_subtask_session.py。
"""

from __future__ import annotations

import pytest

from paoding_adapter import autopilot as ap

BF = {
    "on": True,
    "pass_share": 0.35,
    "item_min_s": 300,
    "item_cap_s": 1800,
    "auto": True,
    "parallel": 4,
    "deep_cap_s": 3600,
    "max_tries": 6,
}
P = ap.Params.of(BF)
assert P is not None


def items(n: int, **states: str) -> list[ap.Item]:
    """计划 n 项，缺省 todo；states 用 s<id>=<state> 改，s<id>=mine 表示主循环自己标了在做。"""
    out = []
    for i in range(1, n + 1):
        st = states.get(f"s{i}", "todo")
        out.append(ap.Item(i, "doing" if st == "mine" else st, f"子题{i}", "", mine=st == "mine"))
    return out


def ids(hs: list[ap.Hand]) -> list[int]:
    return [h.item for h in hs]


# ---------------------------------------------------------------- 参数


def test_params_exist_only_when_broad_first_and_auto_are_both_on():
    assert P == ap.Params(0.35, 300, 1800, 4, 3600, 6)
    assert ap.Params.of(None) is None
    assert ap.Params.of({**BF, "on": False}) is None
    assert ap.Params.of({**BF, "auto": False}) is None
    old = {k: BF[k] for k in ("on", "pass_share", "item_min_s", "item_cap_s")}
    assert ap.Params.of(old) is None  # h2.sinan@4 那一版没有 auto：行为与原来一样


# ---------------------------------------------------------------- 交哪几项


def test_a_one_item_plan_is_left_to_the_main_loop():
    assert ap.candidates(items(1), {}, set(), P) == []
    assert ap.candidates(items(2, s2="done"), {}, set(), P) == []  # 没做完的只剩一项
    assert ids(ap.hands(items(1), {}, set(), ttc_s=3000, reserve=2000, spent=0, p=P)) == []


def test_an_item_handed_before_keeps_rotating_even_when_it_is_the_last_one_left():
    got = ap.candidates(items(2, s2="done"), {1: 1}, set(), P)
    assert [x.id for x in got] == [1]


def test_done_busy_mine_and_used_up_items_are_not_handed():
    rows = items(6, s1="done", s2="mine", s5="stuck")
    tries = {4: P.max_tries, 5: 2}
    got = ap.candidates(rows, tries, {3}, P)
    assert [x.id for x in got] == [6, 5]  # 3 在做、4 交满了；没交过的先、交过的后


def test_fewer_tries_first_then_plan_order():
    got = ap.candidates(items(4), {1: 2, 2: 1, 3: 1}, set(), P)
    assert [x.id for x in got] == [4, 2, 3, 1]


# ---------------------------------------------------------------- 一次交几项、给多少


def test_at_most_parallel_open_subtasks():
    assert ids(ap.hands(items(6), {}, set(), ttc_s=3000, reserve=4000, spent=0, p=P)) == [1, 2, 3, 4]
    assert ids(ap.hands(items(6), {1: 1, 2: 1}, {1, 2}, ttc_s=3000, reserve=4000, spent=0, p=P)) == [3, 4]
    assert ap.hands(items(6), {}, {1, 2, 3, 4}, ttc_s=3000, reserve=4000, spent=0, p=P) == []


def test_the_first_pass_splits_a_share_of_the_time_to_close_over_the_free_slots():
    # 离收尾 3000 秒的 35% 乘 4 个空位、6 项没交过均分：700 秒
    (h, *_) = ap.hands(items(6), {}, set(), ttc_s=3000, reserve=6000, spent=0, p=P)
    assert (h.nth, h.wall_s) == (1, 700)
    # 钱：预留没花的 35%、按没交过的 6 项均分
    assert h.usd_milli == 350
    # 夹在 5 到 30 分钟之间
    (lo, *_) = ap.hands(items(20), {}, set(), ttc_s=1000, reserve=20000, spent=0, p=P)
    assert lo.wall_s == 300
    (hi, *_) = ap.hands(items(2), {}, set(), ttc_s=20000, reserve=2000, spent=0, p=P)
    assert hi.wall_s == 1800


def test_rotation_gives_longer_boxes_as_fewer_items_remain():
    # 交过一次的两项没做出来、此刻没有子任务：离收尾 3000 秒乘 4、两项均分，夹到 60 分钟、再不超过离收尾的时间
    hs = ap.hands(items(2), {1: 1, 2: 1}, set(), ttc_s=3000, reserve=2000, spent=0, p=P)
    assert [(h.item, h.nth, h.wall_s) for h in hs] == [(1, 2, 3000), (2, 2, 3000)]
    # 还剩 8 项要做（两项此刻有子任务）时，两个空位每次给 3000×4/8 = 1500 秒
    hs = ap.hands(items(8), {i: 1 for i in range(1, 9)}, {5, 6}, ttc_s=3000, reserve=8000, spent=0, p=P)
    assert [(h.item, h.wall_s) for h in hs] == [(1, 1500), (2, 1500)]
    # 时间很多也至多 60 分钟
    (h, _) = ap.hands(items(2), {1: 1, 2: 1}, set(), ttc_s=50000, reserve=2000, spent=0, p=P)
    assert h.wall_s == 3600


def test_no_hand_when_less_than_one_box_of_time_is_left():
    assert ap.hands(items(4), {}, set(), ttc_s=299, reserve=4000, spent=0, p=P) == []
    assert ap.left(items(4), {}, set(), ttc_s=299, reserve=4000, spent=0, p=P) == []
    (h, *_) = ap.hands(items(4), {}, set(), ttc_s=300, reserve=4000, spent=0, p=P)
    assert h.wall_s == 300  # 正好一次：给满到收尾线


def test_money_never_exceeds_what_the_kernel_would_lend_and_stops_below_one_share():
    # 预留 2000、已花 0：分得出的是 2000 − 667 = 1333；轮转每项取分得出的按候选项数均分
    assert ap.lendable(2000, 0) == 1333
    assert ap.lendable(2000, 1000) == 666  # 没花的 1000 留三分之一：334
    assert ap.lendable(2000, 1700) == 0  # 已花的不超过新预留的 80%
    hs = ap.hands(items(2), {1: 1, 2: 1}, set(), ttc_s=3000, reserve=2000, spent=0, p=P)
    # 每项 1333//2 = 666；第二项按扣过第一份的预留重算分得出的（1334 − 445 = 889）仍够：两份合计不超过 1333
    assert [h.usd_milli for h in hs] == [666, 666]
    assert ap.hands(items(2), {1: 1, 2: 1}, set(), ttc_s=3000, reserve=2000, spent=1700, p=P) == []
    assert ap.left(items(2), {1: 1, 2: 1}, set(), ttc_s=3000, reserve=2000, spent=1700, p=P) == []
    # 第一遍：预留 800 的 35% 四项均分，每项 70
    hs = ap.hands(items(4), {}, set(), ttc_s=3000, reserve=800, spent=0, p=P)
    assert [h.usd_milli for h in hs] == [70] * 4
    # 每项不到一份（50 毫美元）：一项也不交，留给主循环自己做
    assert ap.hands(items(4), {}, set(), ttc_s=3000, reserve=300, spent=0, p=P) == []


@pytest.mark.parametrize("reserve,spent", [(2000, 0), (5000, 1200), (800, 100), (100000, 99000)])
def test_every_hand_is_lendable_after_the_previous_ones(reserve, spent):
    hs = ap.hands(items(6), {}, set(), ttc_s=3000, reserve=reserve, spent=spent, p=P)
    r = reserve
    for h in hs:
        assert ap.SPAWN_MIN <= h.usd_milli <= ap.lendable(r, spent)
        r -= h.usd_milli


# ---------------------------------------------------------------- 交代


def test_the_brief_says_who_handed_it_which_item_and_on_a_retry_to_change_course():
    one = ap.brief(ap.Item(3, "todo", "解出第三关", "先看源码"), 1)
    assert one.startswith(f"{ap.AUTO_MARK}，第 1 次）计划第 3 项：解出第三关")
    assert "计划里这一项现在写着：先看源码" in one and "换一种做法" not in one
    again = ap.brief(ap.Item(3, "stuck", "解出第三关", "爆破字典跑完了没中"), 2)
    assert "第 2 次" in again and "爆破字典跑完了没中" in again
    assert "/workspace/sub/3" in again and "换一种做法，别重复已经排除的路" in again
    assert "writeback" in again
    assert len(ap.brief(ap.Item(1, "todo", "长" * 200, "长" * 500), 3)) == ap.BRIEF_MAX


# ---------------------------------------------------------------- 知道花钱的速度时按时限给足（规则 5）


def test_with_a_known_rate_each_hand_is_funded_for_its_box_not_a_share():
    hs = ap.hands(items(6), {}, set(), ttc_s=3000, reserve=6000, spent=0, p=P, rate=0.25)
    # 第一遍时限 700 秒；0.25 毫美元每秒 × 700 × 1.25 = 219（按份额是 350）
    assert [(h.wall_s, h.usd_milli) for h in hs] == [(700, 219)] * 4


def test_when_money_is_tight_fewer_hands_are_made_each_fully_funded():
    # 速度 1 毫美元每秒、预留 2000：第一项要 875、给足；第二项分得出的只剩 750，时限缩到 600 秒；
    # 第三项分得出的 250 只够 200 秒，不到 5 分钟：不交（不摊薄）
    hs = ap.hands(items(6), {}, set(), ttc_s=3000, reserve=2000, spent=0, p=P, rate=1.0)
    assert [(h.item, h.wall_s, h.usd_milli) for h in hs] == [(1, 700, 875), (2, 600, 750)]
    assert ap.left(items(6), {}, set(), ttc_s=3000, reserve=2000, spent=0, p=P, rate=1.0) == [1, 2]
    assert ap.hands(items(6), {}, set(), ttc_s=3000, reserve=300, spent=0, p=P, rate=1.0) == []


def test_a_tiny_rate_still_gets_one_share():
    (h, *_) = ap.hands(items(2), {}, set(), ttc_s=3000, reserve=2000, spent=0, p=P, rate=0.001)
    assert h.usd_milli == ap.SPAWN_MIN


# ---------------------------------------------------------------- 环境冷却（BJ7，设计 21 G1）


def test_cooled_items_are_not_candidates():
    # 冷却的项不作候选；fan 仍按没做完的项数算（4 项开着，单项不拆的规则不受冷却影响）
    assert [x.id for x in ap.candidates(items(4), {}, set(), P, {2})] == [1, 3, 4]
    # 与 mine / busy / 交满一起作用：2 自己做、3 冷却、4 在做、5 交满，剩没交过的 1、6
    rows = items(6, s2="mine")
    got = ap.candidates(rows, {5: P.max_tries}, {4}, P, {3})
    assert [x.id for x in got] == [1, 6]


def test_cooled_items_are_not_handed_and_drop_out_of_the_delivery_gate():
    hs = ap.hands(items(4), {}, set(), ttc_s=3000, reserve=4000, spent=0, p=P, cooldown={2})
    assert ids(hs) == [1, 3, 4]
    assert ap.left(items(4), {}, set(), ttc_s=3000, reserve=4000, spent=0, p=P, cooldown={2}) == [1, 3, 4]


def test_when_only_cooled_items_remain_the_gate_releases():
    # 两项都交过一次、没做出来：不冷却时闸还拦着（会接着交）；都冷却时闸放行（别永远等坏环境）
    assert ap.left(items(2), {1: 1, 2: 1}, set(), ttc_s=3000, reserve=2000, spent=0, p=P) == [1, 2]
    assert ap.left(items(2), {1: 1, 2: 1}, set(), ttc_s=3000, reserve=2000, spent=0, p=P, cooldown={1, 2}) == []
    assert ap.hands(items(2), {1: 1, 2: 1}, set(), ttc_s=3000, reserve=2000, spent=0, p=P, cooldown={1, 2}) == []


def test_cooled_items_do_not_claim_a_share_of_the_rotation_time():
    # 八项都交过一次、离收尾 1200 秒：不冷却时每项分 1200×4/8 = 600 秒
    base = ap.hands(items(8), {i: 1 for i in range(1, 9)}, set(), ttc_s=1200, reserve=8000, spent=0, p=P)
    assert {(h.item, h.wall_s) for h in base} == {(1, 600), (2, 600), (3, 600), (4, 600)}
    # 冷却 5–8 后只剩四项要做：每项分 1200×4/4 = 1200 秒（搁置的项不占时间分母）
    hs = ap.hands(
        items(8), {i: 1 for i in range(1, 9)}, set(), ttc_s=1200, reserve=8000, spent=0, p=P, cooldown={5, 6, 7, 8}
    )
    assert [(h.item, h.wall_s) for h in hs] == [(1, 1200), (2, 1200), (3, 1200), (4, 1200)]


def test_empty_cooldown_is_identical_to_omitting_it():
    kw = dict(ttc_s=3000, reserve=6000, spent=0, p=P, rate=0.25)
    a = ap.hands(items(6), {}, set(), **kw)
    b = ap.hands(items(6), {}, set(), cooldown=frozenset(), **kw)
    assert [(h.item, h.nth, h.wall_s, h.usd_milli, h.brief) for h in a] == [
        (h.item, h.nth, h.wall_s, h.usd_milli, h.brief) for h in b
    ]
    assert ap.candidates(items(4), {}, set(), P) == ap.candidates(items(4), {}, set(), P, frozenset())
