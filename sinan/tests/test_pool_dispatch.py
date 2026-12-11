"""司南的多题并行（焚决 26 QY6；h2.sinan@7 的 parallel；钱池的子任务见体质修炼 015）：

- 领头的（主循环）只领安排与收尾的那一份（lead_milli），题里其余的钱留在钱池；
- 钱池的子任务在领租约那一刻分一份：钱池按等着派的个数平分、至多 share_cap；
- 同时在做的至多 max 个；子任务在做、或等着派又分得出钱时，不叫领头的（r5：两分钟里连起十几个主循环）。
"""

from __future__ import annotations

import dataclasses

from test_backoff import CONT, World

from paoding_adapter.contract import SessionRecord

ARM = "21f56eb2870d7f80f7a486d7b18ee2ec9536c8f0b26baacde94c6745d04b7490"  # 多题并行那条臂（存档原件）
PAR = dataclasses.replace(CONT, gongfa=(2, ARM))


class ParWorld(World):
    """替身会话多一种结局 objects：领头的列 n 件、每件一个钱池的子任务（不带份额），然后没交付就结束。"""

    def run(self, pid, lease_id, *, statement, **kw):
        if not (self.plan and self.plan[0][0] == "objects"):
            return super().run(pid, lease_id, statement=statement, **kw)
        _, n, _ = self.plan.pop(0)
        self.ran += 1
        lease = self.svc.state["leases"][lease_id]
        tok = f"tok-s-{lease_id}"
        self.reg.issue({"kind": "adapter", "id": "ad1", "session": lease_id, "role": lease["kind"]}, tok)
        items = [{"title": f"件{i}", "state": "todo"} for i in range(1, n + 1)]
        self.sub(tok, pid, [{"op": "plan", "body": {"items": items}}])
        for i in range(1, n + 1):
            self.sub(tok, pid, [{"op": "spawn", "body": {"item": i, "brief": f"把件{i}做出来"}}])
        self.sub(tok, pid, [{"op": "release", "body": {"lease": lease_id, "outcome": "nothing"}}])
        return SessionRecord(lease_id, "released", release={"outcome": "nothing"}, tool_calls=n + 1)

    def lease(self, w: dict) -> str:
        """照司南会给的预留领一条租约（不起会话）：看 pick 与预留，不看会话怎么跑。"""
        body = {"kind": w["kind"], **({"target": w["target"]} if w.get("target") else {}), "holder": "sn1"}
        body |= {"reserve": self.sinan._reserve(self.svc.state, "p1", w), "ttl_s": 600}
        return str(self.sub("tok-sinan", "p1", [{"op": "lease", "body": body}])[0]["id"])

    def release(self, lid: str, outcome: str = "done") -> None:
        tok = f"tok-s-{lid}"
        self.reg.issue({"kind": "adapter", "id": "ad1", "session": lid, "role": "solve"}, tok)
        self.sub(tok, "p1", [{"op": "release", "body": {"lease": lid, "outcome": outcome}}])


def test_the_lead_takes_only_its_small_share(tmp_path):
    w = ParWorld(tmp_path, cfg=PAR)
    w.open()
    assert w.sinan.pick("p1") == {"do": {"kind": "solve"}}
    # 5000 的题：领头的只拿 lead_milli，不是“题里剩下的全部”
    assert w.sinan._reserve(w.svc.state, "p1", {"kind": "solve"}) == {"usd_milli": 80, "wall_s": 3600}


def test_without_parallel_the_main_loop_still_takes_the_remainder(tmp_path):
    w = ParWorld(tmp_path)
    w.open()
    assert w.sinan._reserve(w.svc.state, "p1", {"kind": "solve"})["usd_milli"] == 5000


def test_pooled_subtasks_get_an_even_capped_share_up_to_max_at_once_and_the_lead_waits(tmp_path):
    w = ParWorld(tmp_path, cfg=PAR)
    w.open()
    w.plan.append(("objects", 5, None))
    w.one()
    sps = [sp["id"] for sp in w.svc.state["problems"]["p1"]["spawns"]]
    assert len(sps) == 5 and all("usd_milli" not in sp for sp in w.svc.state["problems"]["p1"]["spawns"])
    leased = []
    for _ in range(4):
        pick = w.sinan.pick("p1")
        assert pick["do"].get("target") in sps  # 等着派、分得出钱：先派子任务，不叫领头的
        leased.append(w.lease(pick["do"]))
    # 钱池 = 5000 − 500 收尾 − 80 给领头的留 = 4420；按 5 件平分是 884，至多 300
    assert [w.svc.state["leases"][l]["reserve"]["usd_milli"] for l in leased] == [300, 300, 300, 300]
    assert w.sinan.pick("p1") == {"wait": "in_flight"}  # 四个在做：第五件等空位，领头的也等
    w.release(leased[0])
    fifth = w.sinan.pick("p1")["do"]
    assert fifth.get("target") in sps
    w.lease(fifth)
    for l in leased[1:]:
        assert w.sinan.pick("p1") == {"wait": "in_flight"}
        w.release(l)
    assert w.sinan.pick("p1") == {"wait": "in_flight"}  # 最后一件还在做


def test_once_every_subtask_is_back_the_lead_is_called_again(tmp_path):
    w = ParWorld(tmp_path, cfg=PAR)
    w.open()
    w.plan.append(("objects", 2, None))
    w.one()
    subs = [w.lease(w.sinan.pick("p1")["do"]) for _ in range(2)]
    assert w.sinan.pick("p1") == {"wait": "in_flight"}
    for s in subs:
        w.release(s)
    assert w.sinan.pick("p1") == {"do": {"kind": "solve"}}
    assert w.sinan._reserve(w.svc.state, "p1", {"kind": "solve"})["usd_milli"] == 80


def test_when_the_pool_cannot_pay_a_share_nothing_new_opens_and_the_lead_is_called(tmp_path):
    """钱池分不出 50 毫美元：等着派的不开（不派一个起不来的会话），领头的照叫（它决定交付，交付时那件作罢）。"""
    w = ParWorld(tmp_path, cfg=PAR)
    w.open()
    w.plan.append(("objects", 2, None))
    w.one()
    first = w.lease(w.sinan.pick("p1")["do"])
    # 第一件花到只剩：5000 − 4400 花掉 − 300 预留里没花的随租约回来之前……先花，再结束
    w.reg.issue({"kind": "adapter", "id": "ad1"}, "tok-ad")
    w.sub(
        "tok-ad",
        "p1",
        [{"op": "cost", "body": {"task_id": first, "source": "proxy", "usd_milli": 300, "price_table": "t"}}],
    )
    w.release(first)
    # 题里花了 300；再让一条领头的把钱花掉一大截，只剩收尾保留与零头
    lead = w.lease({"kind": "solve"}) if w.sinan.pick("p1") == {"do": {"kind": "solve"}} else None
    assert lead is None  # 还有一件等着派、钱池分得出：先派它，不叫领头的
    second = w.lease(w.sinan.pick("p1")["do"])
    w.sub(
        "tok-ad",
        "p1",
        [{"op": "cost", "body": {"task_id": second, "source": "proxy", "usd_milli": 300, "price_table": "t"}}],
    )
    w.release(second, "nothing")
    # 领头的回来再交同一件，然后把钱花到钱池不足一份
    lead = w.lease(w.sinan.pick("p1")["do"])
    ltok = f"tok-s-{lead}"
    w.reg.issue({"kind": "adapter", "id": "ad1", "session": lead, "role": "solve"}, ltok)
    w.sub(ltok, "p1", [{"op": "spawn", "body": {"item": 2, "brief": "再做一次"}}])
    w.release(lead, "nothing")
    w.sub(
        "tok-ad",
        "p1",
        [{"op": "cost", "body": {"task_id": lead, "source": "proxy", "usd_milli": 80, "price_table": "t"}}],
    )
    assert w.sinan.pick("p1")["do"].get("target") is not None  # 还分得出：照派
    # 花掉一大截：只剩 5000 − 4430 = 570，钱池 = 570 − 500 收尾 − 80 给领头的留 < 50
    w.sub(
        "tok-ad",
        "p1",
        [{"op": "cost", "body": {"task_id": lead, "source": "proxy", "usd_milli": 3750, "price_table": "t"}}],
    )
    assert w.sinan.pick("p1") == {"do": {"kind": "solve"}}  # 分不出一份：不开子任务，叫领头的来收尾


# ---------- 第二版（h2.sinan@8 的 probe、wrap_at；焚决 27 第 7 节） ----------

ARM2 = "f3837a090c9682bf0a7cafaa4dbf08435e2e8b9cfb65492c92f61c7b456a04b3"  # 多题并行第二版那条臂（存档原件）
PAR2 = dataclasses.replace(CONT, gongfa=(2, ARM2))


def test_the_first_round_takes_a_small_probe_each_and_a_second_hand_of_the_same_object_goes_deep(tmp_path):
    """r11：先交的四件按“此刻等着派的个数”把整池分光，后交的两件一分没领到。第二版头一轮每件至多 probe，
    领头的把有进展的同名再交一次才给到 share_cap。"""
    w = ParWorld(tmp_path, cfg=PAR2)
    w.open()
    w.plan.append(("objects", 6, None))
    w.one()
    leased = [w.lease(w.sinan.pick("p1")["do"]) for _ in range(4)]
    assert [w.svc.state["leases"][l]["reserve"]["usd_milli"] for l in leased] == [120] * 4
    assert w.sinan.pick("p1") == {"wait": "in_flight"}  # 四个在做
    w.release(leased[0], "nothing")
    w.release(leased[1])
    rest = [w.lease(w.sinan.pick("p1")["do"]) for _ in range(2)]  # 后交的两件照样领到探路的一份
    assert [w.svc.state["leases"][l]["reserve"]["usd_milli"] for l in rest] == [120, 120]
    # 领头的把第 1 件同名再交（深做）：领到 share_cap
    lead = w.lease({"kind": "solve"})
    ltok = f"tok-s-{lead}"
    w.reg.issue({"kind": "adapter", "id": "ad1", "session": lead, "role": "solve"}, ltok)
    w.sub(ltok, "p1", [{"op": "spawn", "body": {"item": 1, "brief": "接着上一次做到的往下做"}}])
    w.release(lead, "nothing")
    assert w.sinan.pick("p1") == {"wait": "in_flight"}  # 又是四个在做：深做的那一件等空位
    w.release(leased[2])
    deep = w.lease(w.sinan.pick("p1")["do"])
    assert w.svc.state["leases"][deep]["reserve"]["usd_milli"] == 300
