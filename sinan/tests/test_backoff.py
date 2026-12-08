"""司南的故障退避（h2.sinan@3，执行模型重做 17 §4.3 第 4 条）：做完模型的题上，求解会话接连一次工具调用都没有
就以故障结束（模型端点连不上、执行环境起不来）或以“什么都没做”结束，再派之前按 2 的幂次等，封顶 300 秒；人可以立即重试；
退避到第几次、还要等多久由 backoff() 读出，不进事件账。"""

import dataclasses

import pytest

from paoding_adapter.contract import SessionRecord
from paoding_fenjue.contract import gongfa
from paoding_graph.contract import BlobStore, Config, GraphService, TokenRegistry
from paoding_sinan.contract import Sinan, SinanConfig

CONT = Config(judges={}, external_resources=frozenset(), exec_model="continuous", grants_runtime=True)
WHY = "执行环境起不来：容器服务没有应答"


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


class World:
    """真图服务 + 替身会话：每个求解会话照 self.plan 里排好的结局释放租约。"""

    def __init__(self, tmp_path, cfg=CONT, clock=True):
        self.reg = TokenRegistry()
        for kind, ident in (("human", "cz"), ("sinan", "sn1")):
            self.reg.issue({"kind": kind, "id": ident}, f"tok-{kind}")
        self.ms = 1_000_000  # 图服务的钟（毫秒）：判过期要拨到租约的 expires_at
        self.svc = GraphService(tmp_path / "g.sqlite", cfg, self.reg, clock=lambda: self.ms)
        self.blobs = BlobStore(tmp_path / "blobs")
        self.clock = Clock()
        sc = SinanConfig(token="tok-sinan", clock=self.clock if clock else None)
        self.sinan = Sinan(sc, self.svc, self.svc, self.blobs, self)
        self.plan: list[tuple] = []  # 每个会话一项：(结局, 工具调用次数, 原因) 或 "raise"
        self.n = 0
        self.ran = 0

    def sub(self, tok, pid, ops):
        self.n += 1
        out = self.svc.submit(tok, pid, f"w{self.n}", ops)
        assert out["ok"], out
        return out["results"]

    def open(self, pid="p1"):
        text = b"what is 6*7"
        art = {"hash": self.blobs.put(text), "size": len(text), "media_type": "text/plain", "class": "input"}
        body = {
            "title": "t",
            "origin": {"statement_ref": "$0", "materials": []},
            "goal": {"statement": "g", "accept": "open"},
            "scope": [{"resource": "workspace", "pattern": "", "actions": ["read", "write"], "risk": "r0"}],
            "budget": {"usd_milli": 5000, "wall_s": 3600, "verify_share": 0.2, "bootstrap_share": 0.3},
            "env": {"base": "basic", "baseline_ref": "basic@1"},
            "judges": [],
        }
        self.sub("tok-human", pid, [{"op": "register_artifact", "body": art}, {"op": "open_problem", "body": body}])

    def run(self, pid, lease_id, *, statement, kits=None, focus=None, sandbox_id=None):
        self.ran += 1
        step = self.plan.pop(0)
        if step == "raise":
            raise RuntimeError("会话线程里的缺陷")
        outcome, calls, why = step
        lease = self.svc.state["leases"][lease_id]
        tok = f"tok-s-{lease_id}"
        self.reg.issue({"kind": "adapter", "id": "ad1", "session": lease_id, "role": lease["kind"]}, tok)
        if outcome == "expired":
            # 哮天犬把租约判过期（墙钟到点、适配层没了），会话被收掉：适配层交回的记录是 expired，结局记 failed
            self.reg.issue({"kind": "watchdog", "id": "wd"}, "tok-wd")
            self.ms = max(self.ms, int(lease["expires_at"]))
            self.sub("tok-wd", pid, [{"op": "expire_lease", "body": {"lease": lease_id}}])
            return SessionRecord(lease_id, "expired", release={"outcome": "failed", "ok": False}, tool_calls=calls)
        if outcome == "deliver":
            ans = {"hash": self.blobs.put(b"42"), "size": 2, "media_type": "text/plain", "class": "authored"}
            body = {
                "outcome": "answered",
                "answer": "$0",
                "claims": [{"text": "42"}],
                "self_check": [],
                "unverified": [],
            }
            self.sub(tok, pid, [{"op": "register_artifact", "body": ans}, {"op": "deliver", "body": body}])
            outcome = "done"
        elif outcome == "spawn":
            # 主循环（体质修炼 011）：列两项计划、把第 1 项连同 500 毫美元、10 分钟交给子任务，然后没交付就结束
            items = [{"title": "子题甲", "state": "todo"}, {"title": "子题乙", "state": "todo"}]
            self.sub(tok, pid, [{"op": "plan", "body": {"items": items}}])
            body = {"item": 1, "brief": "把子题甲做出来", "usd_milli": 500, "wall_s": 600}
            self.sub(tok, pid, [{"op": "spawn", "body": body}])
            outcome = "nothing"
        elif outcome == "review":
            body = {
                "delivery": lease["target"],
                "claims": [{"claim": 0, "verdict": "unclear"}],
                "summary": "没有依据可核",
            }
            self.sub(tok, pid, [{"op": "review", "body": body}])
            outcome = "done"
        self.sub(tok, pid, [{"op": "release", "body": {"lease": lease_id, "outcome": outcome}}])
        rel = {"outcome": outcome, **({"why": why} if why else {})}
        return SessionRecord(
            lease_id, "failed(error)" if outcome == "failed" else "released", release=rel, tool_calls=calls
        )

    def one(self, pid="p1") -> dict:
        """开一个求解会话并等它跑完，返回收回的记录。"""
        r = self.sinan.step(pid)
        assert "did" in r, r
        return r


def test_a_session_that_fails_without_a_tool_call_backs_off_by_powers_of_two_up_to_300_seconds(tmp_path):
    w = World(tmp_path)
    w.open()
    waits = []
    for _ in range(10):
        w.plan.append(("failed", 0, WHY))
        assert w.one()["outcome"] == "failed"
        bo = w.sinan.backoff("p1")
        waits.append(bo["wait_s"])
        assert bo["in_s"] == bo["wait_s"] and bo["why"] == WHY and bo["retry"] == len(waits)
        assert w.sinan.pick("p1") == {"wait": "backoff", **bo}
        assert w.sinan.dispatch("p1")["wait"] == "backoff"  # 等着的时候不派
        w.clock.t += bo["wait_s"] - 0.5
        assert w.sinan.pick("p1")["wait"] == "backoff"
        w.clock.t += 0.5
        assert w.sinan.pick("p1") == {"do": {"kind": "solve"}}
    assert waits == [2, 4, 8, 16, 32, 64, 128, 256, 300, 300]
    assert w.ran == 10


def test_a_session_that_did_something_before_failing_is_replaced_at_once_and_clears_the_count(tmp_path):
    w = World(tmp_path)
    w.open()
    w.plan += [("failed", 0, WHY), ("failed", 0, WHY)]
    w.one()
    w.clock.t += 2
    w.one()
    assert w.sinan.backoff("p1")["retry"] == 2
    w.clock.t += 4
    w.plan.append(("failed", 3, "会话因缺陷中止：KeyError"))  # 调过工具：换一个会话接着做（§4.3 第 3 条），不退避
    w.one()
    assert w.sinan.backoff("p1") is None
    assert w.sinan.pick("p1") == {"do": {"kind": "solve"}}
    w.plan.append(("failed", 0, WHY))  # 再来一次没做事就失败：从第一档重新算
    w.one()
    assert w.sinan.backoff("p1")["wait_s"] == 2


def test_a_crashed_session_thread_counts_as_a_failure(tmp_path):
    w = World(tmp_path)
    w.open()
    w.plan.append("raise")  # 线程里抛了异常：收不回工具调用次数，当作一次都没调
    assert w.sinan.step("p1")["status"] == "crashed"
    bo = w.sinan.backoff("p1")
    assert bo["retry"] == 1 and bo["why"] == "RuntimeError: 会话线程里的缺陷"


def test_human_can_retry_at_once_and_the_count_keeps_going(tmp_path):
    w = World(tmp_path)
    w.open()
    assert w.sinan.retry_now("p1") is False  # 没在退避
    for _ in range(3):
        w.plan.append(("failed", 0, WHY))
        w.one()
        w.clock.t += w.sinan.backoff("p1")["wait_s"]
    w.plan.append(("failed", 0, WHY))
    w.one()
    assert w.sinan.backoff("p1")["in_s"] == 16
    assert w.sinan.retry_now("p1") is True
    assert w.sinan.backoff("p1")["in_s"] == 0
    assert w.sinan.pick("p1") == {"do": {"kind": "solve"}}
    w.plan.append(("failed", 0, WHY))
    w.one()
    assert w.sinan.backoff("p1")["wait_s"] == 32  # 立即重试不清次数


def test_backoff_is_per_problem(tmp_path):
    w = World(tmp_path)
    w.open("p1")
    w.open("p2")
    w.plan.append(("failed", 0, WHY))
    w.one("p1")
    assert w.sinan.pick("p1")["wait"] == "backoff"
    assert w.sinan.pick("p2") == {"do": {"kind": "solve"}}
    assert w.sinan.backoff("p2") is None


def test_a_session_that_ends_with_nothing_and_no_tool_call_backs_off_too(tmp_path):
    """以“什么都没做”正常结束、一次工具调用都没有的（17 §4.3 第 4 条末句）：内核看成“正在安排”，司南照样退避，
    不然会一个接一个地起空会话。调过工具的 nothing 不退避。"""
    w = World(tmp_path)
    w.open()
    w.plan.append(("nothing", 0, None))
    w.one()
    bo = w.sinan.backoff("p1")
    assert bo["wait_s"] == 2 and bo["why"] == "会话以 nothing 结束，一次工具调用都没有"
    assert w.sinan.pick("p1")["wait"] == "backoff"
    w.clock.t += 2
    w.plan.append(("nothing", 0, None))
    w.one()
    assert w.sinan.backoff("p1")["wait_s"] == 4
    w.clock.t += 4
    w.plan.append(("nothing", 5, None))
    w.one()
    assert w.sinan.backoff("p1") is None


@pytest.mark.parametrize("ending", ["failed", "expired"])
def test_a_failed_or_expired_session_without_a_tool_call_backs_off(tmp_path, ending):
    """17 §4.3 第 4 条写的两种故障：以失败释放，与租约过期（哮天犬收掉，适配层交回 expired）。走同一条判定。"""
    w = World(tmp_path)
    w.open()
    w.plan.append((ending, 0, None))
    w.one()
    bo = w.sinan.backoff("p1")
    assert bo["retry"] == 1 and bo["wait_s"] == 2 and w.sinan.pick("p1")["wait"] == "backoff"


def test_backoff_holds_back_only_the_solve_session_and_a_review_still_goes_out(tmp_path):
    """退避只挡求解会话（cz 2026-12-02）：交付之后人追问、紧接着环境出了故障，这时还没派的复核照派，
    不陪着求解会话等；复核也派完了、只剩求解会话时才等。"""
    w = World(tmp_path, cfg=dataclasses.replace(CONT, review_open=True))
    w.open()
    w.plan.append(("deliver", 4, None))
    w.one()
    (d,) = w.svc.state["problems"]["p1"]["deliveries"]
    assert {"kind": "verify", "target": d["id"]} in w.svc.work("p1")
    w.sub("tok-human", "p1", [{"op": "follow_up", "body": {"text": "接着做", "seen": {"seq": w.svc.state["seq"]}}}])
    assert {"solve", "verify"} <= {x["kind"] for x in w.svc.work("p1")}
    assert w.sinan.pick("p1") == {"do": {"kind": "solve"}}  # 追问之后先派求解会话，复核排在后面
    w.plan.append(("failed", 0, WHY))  # 紧接着环境出了故障
    assert w.one()["did"]["kind"] == "solve"
    assert w.sinan.backoff("p1")["in_s"] == 2
    assert w.sinan.pick("p1") == {"do": {"kind": "verify", "target": d["id"]}}  # 求解会话在等，复核照派
    w.plan.append(("review", 2, None))
    assert w.one()["did"]["kind"] == "verify"
    assert w.sinan.pick("p1")["wait"] == "backoff"  # 只剩求解会话：等
    w.clock.t += 2
    assert w.sinan.pick("p1") == {"do": {"kind": "solve"}}


def test_a_delivery_does_not_back_off(tmp_path):
    w = World(tmp_path)
    w.open()
    w.plan.append(("done", 0, None))
    w.one()
    assert w.sinan.backoff("p1") is None


def test_only_on_the_run_to_completion_model(tmp_path):
    w = World(tmp_path, cfg=dataclasses.replace(CONT, exec_model=None))
    w.open()
    w.plan.append(("failed", 0, WHY))
    w.one()
    assert w.sinan.backoff("p1") is None
    assert w.sinan.pick("p1") == {"do": {"kind": "solve"}}


def test_without_a_clock_from_the_assembly_root_there_is_no_backoff(tmp_path):
    w = World(tmp_path, clock=False)
    w.open()
    w.plan.append(("failed", 0, WHY))
    w.one()
    assert w.sinan.backoff("p1") is None
    assert w.sinan.pick("p1") == {"do": {"kind": "solve"}}


def test_a_problem_pinned_to_the_previous_orchestration_does_not_back_off(tmp_path):
    """开题时钉住 h2.sinan@2 的题（这一份合入之前开的）照旧：不退避。"""
    w = World(tmp_path, cfg=dataclasses.replace(CONT, gongfa=(1, PREVIOUS)))
    w.open()
    assert w.svc.state["problems"]["p1"]["gongfa"]["digest"] == PREVIOUS
    w.plan.append(("failed", 0, WHY))
    w.one()
    assert w.sinan.backoff("p1") is None
    (tmp_path / "now").mkdir()
    now = World(tmp_path / "now", cfg=dataclasses.replace(CONT, gongfa=(1, CURRENT)))  # 对照：钉在这一版上的退避
    now.open()
    now.plan.append(("failed", 0, WHY))
    now.one()
    assert now.sinan.backoff("p1")["wait_s"] == 2


CURRENT = gongfa()["digest"]
PREVIOUS = (
    "495f051164dbb3ff7eacd36974ce2f3393b946fecd31ece1ae86368dbf902c5b"  # h1.solo@3 那一份合入后的功法（h2.sinan@2）
)


def test_without_a_reason_the_ending_is_named(tmp_path):
    w = World(tmp_path)
    w.open()
    w.plan.append(("failed", 0, None))
    w.one()
    assert w.sinan.backoff("p1")["why"] == "会话以 failed 结束，一次工具调用都没有"


# ---------------------------------------------------------------- 子任务（体质修炼 011，焚决 19 YH4）


def test_a_subtask_lease_reserves_the_share_the_main_loop_gave_it(tmp_path):
    w = World(tmp_path)
    w.open()
    w.plan.append(("spawn", 3, None))
    w.one()
    (sp,) = w.svc.state["problems"]["p1"]["spawns"]
    item = {"kind": "solve", "target": sp["id"]}
    assert item in w.svc.work("p1")
    assert w.sinan._reserve(w.svc.state, "p1", item) == {"usd_milli": 500, "wall_s": 600}
    st = w.svc.state
    p1 = {**st["problems"]["p1"], "spawns": [{k: v for k, v in sp.items() if k != "wall_s"}]}
    st = {**st, "problems": {**st["problems"], "p1": p1}}  # 没给时限的：跟任务的时限走
    assert w.sinan._reserve(st, "p1", item) == {"usd_milli": 500, "wall_s": 3600}


def test_a_failing_subtask_does_not_back_off_the_main_loop_and_backoff_does_not_hold_back_subtasks(tmp_path):
    """故障退避只算主循环（体质修炼 011）：子任务只领一次租约，没做事就出错不推迟主循环；主循环在退避时，
    等着派的子任务照派。"""
    w = World(tmp_path)
    w.open()
    w.plan.append(("spawn", 3, None))
    w.one()
    (sp,) = w.svc.state["problems"]["p1"]["spawns"]
    assert w.sinan.pick("p1") == {"do": {"kind": "solve"}}  # 主循环排在前面
    w.plan.append(("failed", 0, WHY))
    w.one()
    bo = w.sinan.backoff("p1")
    assert bo["retry"] == 1 and bo["in_s"] == 2
    assert w.sinan.pick("p1") == {"do": {"kind": "solve", "target": sp["id"]}}  # 主循环在等，子任务照派
    w.plan.append(("failed", 0, WHY))
    r = w.one()
    assert r["did"] == {"kind": "solve", "target": sp["id"]}
    lease = w.svc.state["leases"][r["lease"]]
    assert lease["reserve"]["usd_milli"] == 500
    assert w.sinan.backoff("p1")["retry"] == 1  # 子任务出错不算进去
    assert w.sinan.pick("p1")["wait"] == "backoff"  # 子任务只领一次：只剩主循环，等
