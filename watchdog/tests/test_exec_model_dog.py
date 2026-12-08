"""哮天犬在做完模型的题上（体质修炼 006-3；docs/design/fenjue/17-exec-model.md §4.2）。

到界限而这一轮没有交付：照旧终止在途会话，但不关题。墙钟到点记一条到点标记，内核据此把题交给人（exhausted）；
题花费到顶不用标记。标了“要等”的求助在等人时不算墙钟。等人的每一种状态闲置期满都自动关。外部时限照旧关题。
班次模型的题不受影响：见 test_open_lane_dog.py、test_dog.py（原样通过），以及这里最后一条。
"""

import hashlib

import pytest
from paoding_watchdog.contract import DogConfig, Watchdog

from paoding_graph.contract import Config, GraphService, TokenRegistry, run_state

DAY = 86_400_000


class Clock:
    def __init__(self):
        self.t = 1_000_000

    def __call__(self):
        return self.t


class Recorder:
    def __init__(self):
        self.soft, self.kills = [], []

    def soft_line(self, lid):
        self.soft.append(lid)

    def kill(self, lid, reason):
        self.kills.append((lid, reason))


class Rig:
    """一道做完模型的开放道题 p1（预算 1000 毫美元、墙钟 100 秒）、一个在途的求解会话。"""

    def __init__(self, tmp_path, exec_model="continuous", deadline=None):
        reg = TokenRegistry()
        for actor, tok in [
            ({"kind": "human", "id": "cz"}, "h"),
            ({"kind": "sinan", "id": "sn1"}, "s"),
            ({"kind": "watchdog", "id": "wd"}, "w"),
        ]:
            reg.issue(actor, tok)
        self.clock = Clock()
        self.g = GraphService(tmp_path / "g.sqlite", Config(judges={}, exec_model=exec_model), reg, self.clock)
        st = b"statement"
        body = {
            "title": "t",
            "origin": {"statement_ref": "$0", "materials": []},
            "goal": {"statement": "查清楚 X", "accept": "open"},
            "scope": [{"resource": "workspace", "pattern": "", "actions": ["read", "write"], "risk": "r0"}],
            "budget": {"usd_milli": 1000, "wall_s": 100, "verify_share": 0.2, "bootstrap_share": 0.3},
            "env": {"base": "basic", "baseline_ref": "base@1"},
            "judges": [],
            **({"deadline": {"source": "local", "at": deadline}} if deadline else {}),
        }
        art = {"hash": hashlib.sha256(st).hexdigest(), "size": 9, "media_type": "text/plain", "class": "input"}
        out = self.g.submit(
            "h", "p1", "open", [{"op": "register_artifact", "body": art}, {"op": "open_problem", "body": body}]
        )
        assert out["ok"], out
        self.rec = Recorder()
        self.dog = Watchdog(DogConfig(token="w"), self.g, self.g, self.rec, clock=self.clock)
        self.n = 0
        self.lid = self.lease()

    @property
    def p(self):
        return self.g.state["problems"]["p1"]

    def op(self, token, kind, body):
        self.n += 1
        out = self.g.submit(token, "p1", f"t{self.n}", [{"op": kind, "body": body}])
        return out["results"][0]

    def lease(self, usd=900):
        lease = {"kind": "solve", "holder": "sn1", "reserve": {"usd_milli": usd, "wall_s": 100}, "ttl_s": 10**6}
        r = self.op("s", "lease", lease)
        assert r["ok"], r
        self.g.tokens.issue({"kind": "adapter", "id": "ad1", "session": r["id"], "role": "solve"}, "a:" + r["id"])
        return r["id"]

    def solver(self, kind, body, lid=None):
        return self.op("a:" + (lid or self.lid), kind, body)

    def release(self, outcome="budget_exhausted", lid=None):
        r = self.solver("release", {"lease": lid or self.lid, "outcome": outcome}, lid)
        assert r["ok"], r

    def cost(self, usd, lid=None):
        body = {"task_id": lid or self.lid, "source": "proxy", "usd_milli": usd, "price_table": "t"}
        assert self.solver("cost", body, lid)["ok"]

    def state(self):
        rs = run_state(self.g.state, "p1")
        return rs and rs["state"]

    def why(self):
        return [w["why"] for w in self.g.work("p1") if w["kind"] == "human"]


def test_wall_out_stops_the_session_marks_it_and_does_not_close(tmp_path):
    r = Rig(tmp_path)
    r.clock.t = r.p["opened_ts"] + 90_000
    assert r.dog.tick().soft == [r.lid]  # 90% 照旧叫它收尾交付
    r.clock.t = r.p["opened_ts"] + 101_000
    rep = r.dog.tick()
    assert r.rec.kills == [(r.lid, "wall_s")] and rep.closed == [] and rep.limits == [("p1", "wall_s")]
    assert not r.p["closed"] and [m["axis"] for m in r.p["limits"]] == ["wall_s"]
    assert r.state() == "working"  # 会话还没交回租约
    r.release()
    assert r.state() == "exhausted" and r.why() == ["exhausted"]
    r.clock.t += 50_000
    rep = r.dog.tick()  # 等人：不再看墙钟，也不重复记
    assert rep.closed == [] and rep.limits == [] and len(r.p["limits"]) == 1 and not r.p["closed"]


def test_wall_out_with_nobody_working_is_still_marked(tmp_path):
    r = Rig(tmp_path)
    r.release("failed")  # 会话早早出了故障，之后一直没有起来
    assert r.state() == "retrying"
    r.clock.t = r.p["opened_ts"] + 100_000
    rep = r.dog.tick()
    assert rep.limits == [("p1", "wall_s")] and rep.closed == []
    assert r.state() == "exhausted" and r.why() == ["exhausted"]  # 不是“没有会话在做，也没人说停了”


def test_budget_out_stops_the_session_and_does_not_close(tmp_path):
    r = Rig(tmp_path, exec_model="continuous")
    r.release("failed")
    r.lid = r.lease(usd=1000)
    r.cost(1000)
    rep = r.dog.tick()
    assert (r.lid, "budget") in r.rec.kills and rep.closed == [] and not r.p["closed"]
    assert "limits" not in r.p  # 金额的界限账里看得到，不用标记
    r.release()
    assert r.state() == "exhausted" and r.why() == ["exhausted"]
    r.clock.t += 50_000
    assert r.dog.tick().closed == [] and not r.p["closed"]


def test_follow_up_with_budget_resumes_and_the_new_round_has_its_own_wall(tmp_path):
    r = Rig(tmp_path)
    r.cost(950)
    r.release()
    assert r.state() == "exhausted"
    up = {"text": "接着做", "seen": {"seq": r.g.state["seq"]}, "budget_add_usd_milli": 1000}
    assert r.op("h", "follow_up", up)["ok"]
    assert r.state() == "scheduling"
    r.lid = r.lease(usd=1000)
    start = r.p["follow_ups"][-1]["ts"]
    r.clock.t = start + 99_000
    assert r.dog.tick().limits == [] and r.rec.kills == []
    r.clock.t = start + 100_000
    assert r.dog.tick().limits == [("p1", "wall_s")] and r.rec.kills == [(r.lid, "wall_s")]


def test_waiting_on_an_ask_does_not_run_the_wall_and_idle_closes(tmp_path):
    r = Rig(tmp_path)
    r.clock.t = r.p["opened_ts"] + 40_000
    q = r.solver("ask", {"question": "账号？", "needs": ["账号"], "wait": True})
    assert q["ok"], q
    r.release("nothing")
    assert r.state() == "asked"
    r.clock.t += 3 * DAY  # 等了三天：墙钟不走，不到点、不关题
    rep = r.dog.tick()
    assert rep.limits == [] and rep.closed == [] and not r.p["closed"] and r.state() == "asked"
    assert r.op("h", "hint", {"text": "用 reader", "answers": [q["id"]]})["ok"]
    r.lid = r.lease()
    r.clock.t += 50_000  # 答复之后接着算：40 + 50 秒，到了 90%
    assert r.dog.tick().soft == [r.lid]
    r.clock.t += 9_000
    assert r.dog.tick().limits == []
    r.clock.t += 2_000
    assert r.dog.tick().limits == [("p1", "wall_s")]


@pytest.mark.parametrize("how", ["asked", "halted", "exhausted"])
def test_every_way_of_waiting_on_the_human_idle_closes(tmp_path, how):
    r = Rig(tmp_path)
    if how == "asked":
        assert r.solver("ask", {"question": "账号？", "needs": ["账号"], "wait": True})["ok"]
        r.release("nothing")
    elif how == "halted":
        assert r.op("h", "halt", {})["ok"]
        r.release("nothing")
    else:
        r.cost(950)
        r.release()
    assert r.state() == how
    since = r.clock.t
    r.clock.t = since + 7 * DAY - 60_000
    assert r.dog.tick().closed == [] and not r.p["closed"]
    r.clock.t = since + 7 * DAY + 60_000
    assert r.dog.tick().closed == ["p1"] and r.p["closed"]  # 闲置期满照旧自动关


def test_halt_still_stops_the_session_after_the_grace(tmp_path):
    r = Rig(tmp_path)
    assert r.op("h", "halt", {})["ok"]
    assert r.dog.tick().soft == [r.lid] and r.rec.kills == []
    r.clock.t += 61_000
    r.dog.tick()
    assert r.rec.kills == [(r.lid, "halted")]
    r.release("nothing")
    assert r.state() == "halted" and r.why() == ["halted"] and not r.p["closed"]


def test_the_external_deadline_still_closes(tmp_path):
    r = Rig(tmp_path, deadline=1_000_000 + 50_000)
    r.clock.t = 1_000_000 + 49_000
    assert r.dog.tick().closed == []
    r.clock.t = 1_000_000 + 50_000
    rep = r.dog.tick()
    assert rep.closed == ["p1"] and r.p["closed"] and (r.lid, "deadline") in r.rec.kills


def test_the_shift_model_still_closes_at_the_wall(tmp_path):
    r = Rig(tmp_path, exec_model=None)
    assert "exec_model" not in r.p
    r.clock.t = r.p["opened_ts"] + 101_000
    rep = r.dog.tick()
    assert rep.closed == ["p1"] and rep.limits == [] and r.p["closed"] and "limits" not in r.p


# ---------------------------------------------------------------- 子任务（体质修炼 011-5）


def _with_subtask(r: Rig, wall_s: int | None = 60) -> str:
    """主循环列两项计划、把第 2 项交给子任务（200 毫美元，可选时限），司南为它领租约。返回子任务的租约。"""
    items = [{"title": "第 1 道", "state": "doing"}, {"title": "第 2 道", "state": "todo"}]
    assert r.solver("plan", {"items": items})["ok"]
    body = {"item": 2, "brief": "把第 2 道做出来", "usd_milli": 200, **({"wall_s": wall_s} if wall_s else {})}
    sp = r.solver("spawn", body)
    assert sp["ok"], sp
    lease = {"kind": "solve", "target": sp["id"], "holder": "sn1", "reserve": {"usd_milli": 200, "wall_s": 100}}
    out = r.op("s", "lease", {**lease, "ttl_s": 10**6})
    assert out["ok"], out
    r.g.tokens.issue({"kind": "adapter", "id": "ad1", "session": out["id"], "role": "solve"}, "a:" + out["id"])
    return out["id"]


def test_a_subtask_with_a_time_box_is_told_to_wrap_up_and_then_stopped(tmp_path):
    r = Rig(tmp_path)
    sub = _with_subtask(r, wall_s=60)
    t0 = r.g.state["leases"][sub]["issued_ts"]
    r.clock.t = t0 + 53_000
    assert r.dog.tick().soft == []
    r.clock.t = t0 + 54_000  # 给它的时限用到 90%：叫它收尾写回；主循环不受影响
    assert r.dog.tick().soft == [sub]
    r.clock.t = t0 + 60_000
    rep = r.dog.tick()
    assert rep.killed == [(sub, "wall_s")] and r.rec.kills == [(sub, "wall_s")]
    assert rep.closed == [] and rep.limits == [] and r.state() == "working"


def test_a_subtask_without_a_time_box_follows_the_task_wall(tmp_path):
    r = Rig(tmp_path)
    sub = _with_subtask(r, wall_s=None)
    r.clock.t = r.p["opened_ts"] + 80_000
    assert r.dog.tick().soft == []
    r.clock.t = r.p["opened_ts"] + 90_000  # 题的墙钟到 90%：主循环与子任务都叫收尾
    assert set(r.dog.tick().soft) == {r.lid, sub}


def test_after_delivery_subtasks_are_told_to_wrap_up_and_stopped_after_the_grace(tmp_path):
    r = Rig(tmp_path)
    sub = _with_subtask(r, wall_s=None)
    blocked = {"outcome": "blocked", "claims": [], "self_check": [], "unverified": [], "needs": ["一个账号"]}
    assert r.solver("deliver", blocked)["ok"]
    r.release("done")
    at = r.p["deliveries"][-1]["ts"]
    r.clock.t = at + 1_000
    rep = r.dog.tick()
    assert rep.soft == [sub] and rep.killed == []
    r.clock.t = at + 60_000
    assert r.dog.tick().killed == [(sub, "delivered")]
