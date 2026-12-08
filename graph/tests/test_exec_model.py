"""执行模型重做的内核一侧（体质修炼 006-1 … 006-6；docs/design/fenjue/17-exec-model.md §3.1、§4）。

只对开题事件里带 exec_model: "continuous" 的题生效：
- 006-1 开题时由只读配置抄入，只有开放道的题有；提交体里给的不认。
- 006-2 /work 不再按 OPEN_RELAYS 限制求解会话的个数。
- 006-3 预算或时间用完而没有交付：不关题，/work 给人 exhausted；叫停后没有交付给 halted；这两种状态下能追问。
- 006-4 run_state：没关的做完模型任务任何时刻恰好处在七种状态之一（I-run）。
- 006-5 求助 ask 与 hint 的 answers：要等的求助没答复时不派工。
- 006-6 访问申请不计每会话的配额。

没有这个字段的题（全部旧日志、严格道、班次模型的开放道）行为逐字不变：见最后一节。
"""

from __future__ import annotations

import dataclasses
import random

import pytest
from conftest import CFG, HUMAN, Kernel
from test_open_lane import answered, lease_solve, open_lane, release, solver

from paoding_graph import views
from paoding_graph import work as wk
from paoding_graph.cards import seen as seen_card
from paoding_graph.reducer import Reject, validate
from paoding_graph.replay import state_hash

CONT = dataclasses.replace(CFG, exec_model="continuous", grants_runtime=True, external_resources=frozenset({"net"}))
SINAN = {"kind": "sinan", "id": "sn1"}
WATCHDOG = {"kind": "watchdog", "id": "wd"}
GRAPH = {"kind": "graph", "id": "graph"}
WALL_OUT = {"mark": 100, "axis": "wall_s"}
NET = {"resource": "net", "actions": ["connect"]}


def kernel() -> Kernel:
    """一道做完模型的开放道题 p1：预算 5000 毫美元、墙钟 3600 秒。"""
    k = Kernel(CONT)
    assert open_lane(k) == "ok"
    return k


def spend(k: Kernel, lid: str, usd_milli: int, pid: str = "p1") -> None:
    body = {"task_id": lid, "source": "proxy", "usd_milli": usd_milli, "price_table": "t"}
    assert k.submit({"kind": "adapter", "id": "ad1"}, pid, "cost", body) == "ok"


def ask(k: Kernel, lid: str, pid: str = "p1", **over) -> str:
    body = {"question": "生产库的只读账号是哪个？", "tried": ["默认账号被拒"], "needs": ["一个只读账号"], **over}
    return k.submit(solver(lid), pid, "ask", body)


def answer(k: Kernel, *asks: str, pid: str = "p1", text: str = "用 reader") -> str:
    return k.submit(HUMAN, pid, "hint", {"text": text, "answers": list(asks)})


def follow(k: Kernel, pid: str = "p1", **extra) -> str:
    return k.submit(HUMAN, pid, "follow_up", {"text": "接着做", "seen": {"seq": k.state["seq"]}, **extra})


def state_of(k: Kernel, pid: str = "p1") -> str:
    rs = wk.run_state(k.state, pid)
    assert rs is not None
    return rs["state"]


def human(k: Kernel, pid: str = "p1") -> list[dict]:
    return [w for w in wk.work(k.state, pid) if w["kind"] == "human"]


# ---------------------------------------------------------------- 006-1 开题抄入


def test_exec_model_is_copied_at_open_only_for_the_open_lane():
    k = Kernel(CONT)
    assert open_lane(k, "a") == "ok" and k.open("b") == "ok"
    assert k.state["problems"]["a"]["exec_model"] == "continuous"
    assert "exec_model" not in k.state["problems"]["b"]  # 严格道不抄
    assert k.events[-3]["body"]["exec_model"] == "continuous"  # 在事件体里：重放不读设置
    k.cfg = dataclasses.replace(CONT, exec_model=None)  # 回滚开关指回班次模型：新题不再抄，在途题不变
    assert open_lane(k, "c") == "ok" and "exec_model" not in k.state["problems"]["c"]
    assert k.state["problems"]["a"]["exec_model"] == "continuous"


def test_exec_model_in_the_proposal_is_not_accepted():
    k = Kernel(CFG)
    st = k.art("p1", "input", b"s")
    body = {
        "title": "t",
        "origin": {"statement_ref": st, "materials": []},
        "goal": {"statement": "g", "accept": "open"},
        "scope": [{"resource": "workspace", "pattern": "", "actions": ["read"], "risk": "r0"}],
        "budget": {"usd_milli": 5000, "wall_s": 3600, "verify_share": 0.2, "bootstrap_share": 0.3},
        "env": {"base": "basic", "baseline_ref": "base@1"},
        "judges": [],
        "exec_model": "continuous",
    }
    assert k.submit(HUMAN, "p1", "open_problem", body) == "schema_error"


def test_an_unknown_exec_model_in_config_is_an_assembly_bug():
    k = Kernel(dataclasses.replace(CFG, exec_model="forever"))
    with pytest.raises(ValueError, match="exec_model"):
        open_lane(k)


# ---------------------------------------------------------------- 006-2 没有接力上限


def test_sessions_keep_being_dispatched_past_the_old_relay_limit():
    k = kernel()
    for _ in range(wk.OPEN_RELAYS + 3):
        assert wk.work(k.state, "p1") == [{"kind": "solve"}]
        lid = lease_solve(k)
        assert lid.startswith("l_"), lid
        assert wk.work(k.state, "p1") == [] and state_of(k) == "working"  # 一次仍只有一个求解会话
        assert lease_solve(k) == "conflict_leased"
        assert release(k, lid) == "ok"
    assert wk.work(k.state, "p1") == [{"kind": "solve"}]  # 没有 stalled
    assert state_of(k) == "scheduling"


def test_failed_sessions_show_as_retrying_and_are_still_dispatched():
    k = kernel()
    for n in (1, 2, 3):
        lid = lease_solve(k)
        assert release(k, lid, outcome="failed") == "ok"
        assert wk.run_state(k.state, "p1") == {"state": "retrying", "fails": n}
        assert wk.work(k.state, "p1") == [{"kind": "solve"}]
    lid = lease_solve(k)
    assert release(k, lid) == "ok"  # 一个没出故障的会话结束：不再算连续故障
    assert wk.run_state(k.state, "p1") == {"state": "scheduling"}


# ---------------------------------------------------------------- 006-3 到界限不关题


def test_budget_out_without_delivery_goes_to_the_human_as_exhausted():
    k = kernel()
    lid = lease_solve(k)
    spend(k, lid, 4400)  # 余 600，高于收尾保留 500：会话没了还能再起一个
    assert release(k, lid, outcome="failed") == "ok"
    assert wk.work(k.state, "p1") == [{"kind": "solve"}]
    rest = {"kind": "solve", "holder": "sn1", "reserve": {"usd_milli": 600, "wall_s": 600}, "ttl_s": 600}
    lid = k.submit(SINAN, "p1", "lease", rest)
    spend(k, lid, 200)  # 余 400，低于收尾保留
    assert state_of(k) == "working"  # 会话还在途：它正用着收尾保留，不算用完
    assert release(k, lid, outcome="budget_exhausted") == "ok"
    assert wk.run_state(k.state, "p1") == {"state": "exhausted", "axis": "usd_milli"}
    assert wk.work(k.state, "p1") == [{"kind": "human", "target": "p1", "why": "exhausted", "axis": "usd_milli"}]
    assert lease_solve(k) == "forbidden_op"  # 不在 /work 里：不会再起一个只够花光的会话
    assert not k.state["problems"]["p1"]["closed"]


def test_with_review_on_the_unspent_verify_share_is_not_the_solvers_to_use():
    """开了复核的题：验证份额里没花的部分留给复核，求解会话用不到它，算“预算用完”时要让出来。
    不然 /work 还给 solve，司南却只预留得出一个花不了的会话。"""
    k = Kernel(dataclasses.replace(CONT, review_open=True))
    assert open_lane(k) == "ok" and k.state["problems"]["p1"]["review"] is True
    lid = lease_solve(k)
    spend(k, lid, 3400)  # 余 1600，让出验证份额 1000 之后是 600：还起得来
    release(k, lid, outcome="failed")
    assert wk.solve_room(k.state, "p1") == {"usd_milli": 600} and state_of(k) == "retrying"
    rest = {"kind": "solve", "holder": "sn1", "reserve": {"usd_milli": 600, "wall_s": 600}, "ttl_s": 600}
    lid = k.submit(SINAN, "p1", "lease", rest)
    spend(k, lid, 200)  # 余 1400，求解会话能用的只有 400，低于收尾保留 500
    release(k, lid, outcome="budget_exhausted")
    assert wk.run_state(k.state, "p1") == {"state": "exhausted", "axis": "usd_milli"}
    assert follow(k) == "over_budget"  # 与 /work 同一个数：钱看着还有，求解会话用不到
    assert follow(k, budget_add_usd_milli=1000) == "ok" and state_of(k) == "scheduling"


def test_follow_up_after_budget_out_needs_more_budget_and_resumes():
    k = kernel()
    lid = lease_solve(k)
    spend(k, lid, 4800)
    release(k, lid, outcome="budget_exhausted")
    assert follow(k) == "over_budget"  # 预算用完的要附追加预算
    assert follow(k, budget_add_usd_milli=3000) == "ok"
    up = k.state["problems"]["p1"]["follow_ups"][-1]
    assert up["after_delivery"] is None and up["resume"] == "exhausted"
    assert k.events[-1]["body"] == {
        "text": "接着做",
        "seen": {"seq": k.state["seq"] - 1},
        "resume": "exhausted",
        "budget_add_usd_milli": 3000,
    }
    assert k.state["problems"]["p1"]["budget"]["usd_milli"] == 8000
    assert wk.work(k.state, "p1") == [{"kind": "solve"}] and state_of(k) == "scheduling"


def token_kernel(cfg=CONT) -> Kernel:
    """一道设了 token 上限的做完模型任务 p1：金额 5000 毫美元（用不到头），token 上限 10000。"""
    k = Kernel(cfg)
    st = k.art("p1", "input", b"statement p1")
    body = {
        "title": "t",
        "origin": {"statement_ref": st, "materials": []},
        "goal": {"statement": "帮我查清楚 X", "accept": "open"},
        "scope": [{"resource": "workspace", "pattern": "", "actions": ["read", "write"], "risk": "r0"}],
        "budget": {"usd_milli": 5000, "tokens": 10000, "wall_s": 3600, "verify_share": 0.2, "bootstrap_share": 0.3},
        "env": {"base": "basic", "baseline_ref": "base@1"},
        "judges": [],
    }
    assert k.submit(HUMAN, "p1", "open_problem", body) == "ok"
    return k


def burn(k: Kernel, lid: str, tokens: int) -> None:
    body = {"task_id": lid, "source": "proxy", "usd_milli": 1, "tokens_in": tokens, "price_table": "t"}
    assert k.submit({"kind": "adapter", "id": "ad1"}, "p1", "cost", body) == "ok"


def refusal(k: Kernel, **extra) -> str:
    """这一条追问被拒时内核给人看的那句话。"""
    body = {"text": "接着做", "seen": {"seq": k.state["seq"]}, **extra}
    r = validate(k.state, HUMAN, "p1", "follow_up", body, k.cfg, k.ts + 1)
    assert isinstance(r, Reject)
    return r.detail


def test_follow_up_after_tokens_run_out_needs_a_token_add_and_then_work_resumes():
    """token 用完的题：只追加金额解不开它。不附 token 追加的追问要当场拒掉并说明受限的是 token，
    不然追问被受理、/work 仍然给人 exhausted、租约发不出来，任务再也不动。"""
    k = token_kernel()
    lid = lease_solve(k)
    burn(k, lid, 9200)  # 余 800，低于收尾保留 1000
    release(k, lid, outcome="nothing")
    assert wk.run_state(k.state, "p1") == {"state": "exhausted", "axis": "tokens"}
    assert wk.work(k.state, "p1") == [{"kind": "human", "target": "p1", "why": "exhausted", "axis": "tokens"}]
    assert lease_solve(k) == "forbidden_op"
    before = k.state["seq"]
    assert follow(k) == "over_budget"  # 什么都不附
    assert follow(k, budget_add_usd_milli=1000) == "over_budget"  # 只追加金额：受限的不是它
    said = refusal(k, budget_add_usd_milli=1000)
    assert "受限的是 token" in said and "budget_add_tokens" in said
    for bad in (0, -5, 1.5, "1000", True):
        assert follow(k, budget_add_tokens=bad) == "schema_error"
    assert follow(k, budget_add_tokens=200) == "over_budget"  # 余 1000，追加后的保留是 1020：仍不够
    assert k.state["seq"] == before and state_of(k) == "exhausted"  # 被拒的追问一条都没进账
    assert follow(k, budget_add_tokens=5000, budget_add_usd_milli=500) == "ok"
    assert k.events[-1]["body"] == {
        "text": "接着做",
        "seen": {"seq": k.state["seq"] - 1},
        "resume": "exhausted",
        "budget_add_usd_milli": 500,
        "budget_add_tokens": 5000,
    }
    assert k.state["problems"]["p1"]["budget"] | {} == {
        "usd_milli": 5500,
        "tokens": 15000,
        "wall_s": 3600,
        "verify_share": 0.2,
        "bootstrap_share": 0.3,
    }
    assert wk.solve_room(k.state, "p1")["tokens"] == 5800
    assert wk.work(k.state, "p1") == [{"kind": "solve"}] and state_of(k) == "scheduling"
    assert lease_solve(k).startswith("l_") and state_of(k) == "working"  # 重新派工，租约发得出来


def test_a_token_add_is_only_for_continuous_tasks_that_have_a_token_cap():
    k = kernel()  # 做完模型，没设 token 上限
    lid = lease_solve(k)
    assert answered(k, lid).startswith("d_")
    assert follow(k, budget_add_tokens=1000) == "schema_error" and follow(k) == "ok"
    shifts = token_kernel(dataclasses.replace(CONT, exec_model=None))  # 班次模型，设了 token 上限
    lid = lease_solve(shifts)
    burn(shifts, lid, 9500)
    assert answered(shifts, lid).startswith("d_")
    assert follow(shifts, budget_add_tokens=1000) == "schema_error"
    assert follow(shifts) == "ok"  # 班次模型的追问照旧不看 token：逐字不变


def test_token_room_is_checked_on_a_follow_up_after_delivery_too():
    k = token_kernel()
    lid = lease_solve(k)
    burn(k, lid, 9500)
    assert answered(k, lid).startswith("d_") and release(k, lid, outcome="done") == "ok"
    assert state_of(k) == "delivered"
    assert follow(k) == "over_budget" and "受限的是 token" in refusal(k)
    assert follow(k, budget_add_tokens=1000) == "ok" and state_of(k) == "scheduling"


def test_wall_out_is_marked_by_the_watchdog_and_checked_against_the_event_time():
    k = kernel()
    lid = lease_solve(k)
    opened = k.state["problems"]["p1"]["opened_ts"]
    assert k.submit(WATCHDOG, "p1", "budget_mark", WALL_OUT) == "schema_error"  # 墙钟还没用完：哮天犬的时钟不作数
    k.ts = opened + 3600 * 1000
    assert k.submit(WATCHDOG, "p1", "budget_mark", {"mark": 80, "axis": "wall_s"}) == "schema_error"
    assert k.submit(WATCHDOG, "p1", "budget_mark", {"mark": 100, "axis": "usd_milli"}) == "schema_error"
    assert k.submit(SINAN, "p1", "budget_mark", WALL_OUT) == "forbidden_op"
    assert k.submit(WATCHDOG, "p1", "budget_mark", WALL_OUT) == "ok"
    assert k.submit(WATCHDOG, "p1", "budget_mark", WALL_OUT) == "conflict"  # 一轮一次
    assert state_of(k) == "working"  # 在途的会话还没被收掉
    assert release(k, lid, outcome="budget_exhausted") == "ok"
    assert wk.run_state(k.state, "p1") == {"state": "exhausted", "axis": "wall_s"}
    assert human(k) == [{"kind": "human", "target": "p1", "why": "exhausted", "axis": "wall_s"}]
    p = k.state["problems"]["p1"]
    assert [m["axis"] for m in p["limits"]] == ["wall_s"] and "marks" not in p  # 不进 50%、80% 的复盘线


def test_follow_up_after_wall_out_starts_a_new_round_with_a_fresh_wall():
    k = kernel()
    k.ts += 3600 * 1000
    assert k.submit(WATCHDOG, "p1", "budget_mark", WALL_OUT) == "ok"
    assert state_of(k) == "exhausted"
    assert follow(k) == "ok"  # 钱还够：只是时间到了，追问即开始新的一轮
    assert k.state["problems"]["p1"]["follow_ups"][-1]["resume"] == "exhausted"
    assert state_of(k) == "scheduling" and wk.work(k.state, "p1") == [{"kind": "solve"}]
    assert wk.wall_used_ms(k.state, "p1", k.ts + 1000) == 1000
    assert k.submit(WATCHDOG, "p1", "budget_mark", WALL_OUT) == "schema_error"  # 新的一轮还没到点
    k.ts += 3600 * 1000
    assert k.submit(WATCHDOG, "p1", "budget_mark", WALL_OUT) == "ok"  # 新的一轮可以再到点
    assert state_of(k) == "exhausted"


def test_wall_out_mark_is_refused_after_a_delivery_and_on_other_tasks():
    k = kernel()
    lid = lease_solve(k)
    assert answered(k, lid).startswith("d_")
    k.ts += 3600 * 1000
    assert k.submit(WATCHDOG, "p1", "budget_mark", WALL_OUT) == "conflict"  # 交付之后等人的时间不算墙钟
    shifts = Kernel(CFG)
    open_lane(shifts)
    shifts.open("p2")
    shifts.ts += 3600 * 1000
    assert shifts.submit(WATCHDOG, "p1", "budget_mark", WALL_OUT) == "forbidden_op"  # 班次模型到点由哮天犬关题
    assert shifts.submit(WATCHDOG, "p2", "budget_mark", WALL_OUT) == "forbidden_op"
    assert shifts.submit(GRAPH, "p2", "budget_mark", {"mark": 50, "axis": "usd_milli"}) == "ok"  # 图服务的照旧


def test_halt_without_delivery_is_halted_and_follow_up_continues():
    k = kernel()
    lid = lease_solve(k)
    assert k.submit(HUMAN, "p1", "halt", {}) == "ok"
    assert state_of(k) == "halted" and human(k) == []  # 在途的会话还在收尾
    assert follow(k) == "conflict"
    assert release(k, lid) == "ok"
    assert human(k) == [{"kind": "human", "target": "p1", "why": "halted"}]  # 不再是 stalled
    assert lease_solve(k) == "forbidden_op"
    assert follow(k) == "ok"
    assert k.state["problems"]["p1"]["follow_ups"][-1]["resume"] == "halted"
    assert state_of(k) == "scheduling" and wk.work(k.state, "p1") == [{"kind": "solve"}]


def test_follow_up_without_delivery_must_have_seen_the_stop():
    k = kernel()
    lid = lease_solve(k)
    stale = k.state["seq"]
    k.submit(HUMAN, "p1", "halt", {})
    release(k, lid)
    assert k.submit(HUMAN, "p1", "follow_up", {"text": "继续", "seen": {"seq": stale}}) == "stale_view"
    assert follow(k) == "ok"


def test_follow_up_without_delivery_is_still_refused_while_it_is_working():
    k = kernel()
    assert follow(k) == "conflict"  # 正在安排
    lid = lease_solve(k)
    assert follow(k) == "conflict"  # 在做
    assert ask(k, lid, wait=True).startswith("q_")
    assert follow(k) == "conflict"  # 求助等待：用带 answers 的 hint 答复
    assert answered(k, lid).startswith("d_")
    assert follow(k) == "ok"  # 交付之后照旧
    assert "resume" not in k.state["problems"]["p1"]["follow_ups"][-1]


def test_exhausted_wins_over_halted_and_delivery_wins_over_everything():
    k = kernel()
    lid = lease_solve(k)
    spend(k, lid, 4900)
    k.submit(HUMAN, "p1", "halt", {})
    release(k, lid, outcome="budget_exhausted")
    assert state_of(k) == "exhausted"  # 要继续先得追加预算
    assert follow(k, budget_add_usd_milli=2000) == "ok"
    lid = lease_solve(k)
    assert ask(k, lid, wait=True).startswith("q_")
    assert answered(k, lid).startswith("d_")
    rs = wk.run_state(k.state, "p1")
    assert rs is not None and rs["state"] == "delivered" and rs["outcome"] == "answered"


# ---------------------------------------------------------------- 006-5 求助


def test_a_waiting_ask_stops_dispatch_until_the_human_answers():
    k = kernel()
    lid = lease_solve(k)
    q = ask(k, lid, wait=True)
    assert q.startswith("q_")
    assert wk.run_state(k.state, "p1") == {"state": "asked", "ask": q}
    assert human(k) == [{"kind": "human", "target": q, "why": "asked", "wait": True}]
    assert release(k, lid) == "ok"
    assert state_of(k) == "asked" and lease_solve(k) == "forbidden_op"  # 不派工，也没有关题
    assert not k.state["problems"]["p1"]["closed"]
    h = answer(k, q)
    assert h.startswith("h_")
    a = k.state["problems"]["p1"]["asks"][0]
    assert a["answered"]["hint"] == h and k.state["hints"][h]["answers"] == [q]
    assert wk.work(k.state, "p1") == [{"kind": "solve"}] and state_of(k) == "scheduling"


def test_a_non_waiting_ask_does_not_stop_the_work():
    k = kernel()
    lid = lease_solve(k)
    q = ask(k, lid)
    assert k.state["problems"]["p1"]["asks"][0]["wait"] is False
    assert state_of(k) == "working"
    assert human(k) == [{"kind": "human", "target": q, "why": "asked"}]  # 人看得见，但不拦派工
    release(k, lid)
    assert {"kind": "solve"} in wk.work(k.state, "p1")
    assert answer(k, q).startswith("h_") and human(k) == []


def unattended_kernel(flag: object = True) -> tuple[Kernel, str]:
    """开题时带 prefs.unattended 的做完模型开放道题（体质修炼 013）。"""
    k = Kernel(CONT)
    st = k.art("p1", "input", b"statement p1")
    body = {
        "title": "t",
        "origin": {"statement_ref": st, "materials": []},
        "goal": {"statement": "帮我查清楚 X", "accept": "open"},
        "scope": [{"resource": "workspace", "pattern": "", "actions": ["read", "write"], "risk": "r0"}],
        "budget": {"usd_milli": 5000, "wall_s": 3600, "verify_share": 0.2, "bootstrap_share": 0.3},
        "env": {"base": "basic", "baseline_ref": "base@1"},
        "judges": [],
        "prefs": {"unattended": flag},
    }
    return k, k.submit(HUMAN, "p1", "open_problem", body)


def test_an_unattended_task_refuses_waiting_asks_and_keeps_the_rest():
    """无人值守（体质修炼 013，19 YH11）：没有人会答，要等的求助拒掉，会话接着做；不等的照收，留给事后看的人。"""
    k, r = unattended_kernel()
    assert r == "ok"
    assert k.state["problems"]["p1"]["prefs"] == {"unattended": True}
    assert views.status(k.state, "p1")["problem"]["prefs"] == {"unattended": True}
    lid = lease_solve(k)
    assert ask(k, lid, wait=True) == "forbidden_op"
    rej = validate(k.state, solver(lid), "p1", "ask", {"question": "q", "needs": ["n"], "wait": True}, k.cfg, k.ts + 1)
    assert isinstance(rej, Reject) and "无人值守" in rej.detail and "wait 取 false" in rej.detail
    assert state_of(k) == "working" and not k.state["problems"]["p1"].get("asks")
    q = ask(k, lid)  # 不等的照收：不拦派工
    assert q.startswith("q_") and state_of(k) == "working"
    release(k, lid)
    assert {"kind": "solve"} in wk.work(k.state, "p1")


def test_unattended_is_a_plain_flag_and_false_keeps_the_old_behaviour():
    _, r = unattended_kernel("yes")
    assert r == "schema_error"
    k, r = unattended_kernel(False)
    assert r == "ok" and k.state["problems"]["p1"]["prefs"] == {"unattended": False}
    lid = lease_solve(k)
    q = ask(k, lid, wait=True)
    assert q.startswith("q_") and state_of(k) == "asked"  # 没标无人值守：照旧停下等人


def test_ask_is_only_for_the_in_flight_solver_of_a_continuous_task():
    k = kernel()
    lid = lease_solve(k)
    assert ask(k, "l_999") == "forbidden_op"
    assert k.submit(HUMAN, "p1", "ask", {"question": "x"}) == "forbidden_op"
    assert (
        k.submit({"kind": "adapter", "id": "ad1", "role": "verify", "session": lid}, "p1", "ask", {}) == "forbidden_op"
    )
    release(k, lid)
    assert ask(k, lid) == "forbidden_op"  # 租约已结束
    shifts = Kernel(CFG)
    open_lane(shifts)
    assert ask(shifts, lease_solve(shifts)) == "forbidden_op"  # 班次模型没有求助


def test_ask_fields_are_checked_mechanically():
    k = kernel()
    lid = lease_solve(k)
    assert ask(k, lid, question=" ") == "schema_error"
    assert ask(k, lid, question="x" * 1001) == "schema_error"
    assert ask(k, lid, wait="yes") == "schema_error"
    assert ask(k, lid, extra=1) == "schema_error"
    assert ask(k, lid, tried=["a"] * 17) == "schema_error"
    assert ask(k, lid, wait=True, needs=[]) == "schema_error"  # 停下等人要写明需要什么
    assert k.submit(solver(lid), "p1", "ask", {"question": "只问一句"}).startswith("q_")
    assert k.state["problems"]["p1"]["asks"][0] == {
        "id": "q_" + str(k.state["seq"]),
        "seq": k.state["seq"],
        "ts": k.ts,
        "lease": lid,
        "question": "只问一句",
        "tried": [],
        "needs": [],
        "wait": False,
    }


def test_unanswered_asks_are_capped():
    from paoding_graph.reducer.ask import OPEN_MAX

    k = kernel()
    lid = lease_solve(k)
    qs = [ask(k, lid) for _ in range(OPEN_MAX)]
    assert all(q.startswith("q_") for q in qs)
    assert ask(k, lid) == "quota_exceeded"
    assert answer(k, qs[0], qs[1]).startswith("h_")  # 一句话可以答几条
    assert ask(k, lid).startswith("q_")


def test_hint_answers_must_name_open_asks_of_this_task():
    k = kernel()
    lid = lease_solve(k)
    q = ask(k, lid)
    assert answer(k, "q_999") == "unknown_ref"
    assert answer(k, q, q) == "schema_error"
    assert k.submit(HUMAN, "p1", "hint", {"text": "x", "answers": []}) == "schema_error"
    assert answer(k, q, text="  ") == "schema_error"
    assert answer(k, q).startswith("h_")
    assert answer(k, q) == "conflict"  # 已经答过了
    assert k.submit(HUMAN, "p1", "hint", {"text": "普通的指导照旧"}).startswith("h_")
    open_lane(k, "p2")
    assert answer(k, q, pid="p2") == "unknown_ref"  # 别题的求助


def test_a_follow_up_drops_the_asks_of_the_round_before():
    k = kernel()
    lid = lease_solve(k)
    q = ask(k, lid, wait=True)
    assert answered(k, lid).startswith("d_")
    release(k, lid, outcome="done")
    assert follow(k) == "ok"
    assert state_of(k) == "scheduling" and human(k) == []  # 追问开始新的一轮：之前没答的求助作罢
    assert answer(k, q).startswith("h_")  # 仍可以补答，只是不再拦什么


def test_waiting_for_the_human_does_not_run_the_wall_clock():
    k = kernel()
    t0 = k.state["problems"]["p1"]["opened_ts"]
    lid = lease_solve(k)
    k.ts = t0 + 100_000
    q = ask(k, lid, wait=True)
    k.ts = t0 + 160_000
    release(k, lid)  # 发了求助之后会话又跑了一分钟才停：这一分钟照算
    used_at_stop = k.ts - t0
    assert wk.wall_used_ms(k.state, "p1", t0 + 1_000_000) == used_at_stop
    k.ts = t0 + 4_000_000  # 等了一个多小时，早过了墙钟
    assert k.submit(WATCHDOG, "p1", "budget_mark", WALL_OUT) == "schema_error"  # 等人不算：没到点
    assert answer(k, q).startswith("h_")
    assert wk.wall_used_ms(k.state, "p1", k.ts + 5_000) == used_at_stop + 5_000  # 答了之后接着走
    assert wk.wall_used_ms(k.state, "p1", t0 + 50_000) == 50_000  # 没有求助的一段照常


def test_a_non_waiting_ask_does_not_pause_the_wall_clock():
    k = kernel()
    t0 = k.state["problems"]["p1"]["opened_ts"]
    lid = lease_solve(k)
    ask(k, lid)
    release(k, lid)
    assert wk.wall_used_ms(k.state, "p1", t0 + 900_000) == 900_000


# ---------------------------------------------------------------- 006-6 访问申请不计配额


def request_access(k: Kernel, lid: str, n: int, pid: str = "p1") -> str:
    body = {"rules": [{**NET, "pattern": f"q{n}.lab:80"}], "why": "题面里的服务"}
    return k.submit(solver(lid), pid, "request_scope", body)


def test_scope_requests_are_not_capped_per_session():
    k = kernel()
    lid = lease_solve(k)
    rids = [request_access(k, lid, n) for n in range(CONT.scope_request_quota + 3)]
    assert all(r.startswith("r_") for r in rids), rids  # 第 5 次照常受理
    rs = wk.run_state(k.state, "p1")
    assert rs == {"state": "working", "lease": lid, "requests_pending": len(rids)}  # 有申请等你批，智能体在继续做
    assert [w["why"] for w in human(k)] == ["scope_request"] * len(rids)
    deny = {
        "request": rids[0],
        "decision": "deny",
        "reason": "不放",
        "seen": seen_card(k.state, "p1", "scope", rids[0]),
    }
    assert k.submit(HUMAN, "p1", "grant_scope", deny) == "ok"
    assert request_access(k, lid, 0) == "forbidden_op"  # 配额不计，别的照旧：人拒过的地址不能再申请


def test_scope_request_quota_still_applies_to_the_shift_model():
    k = Kernel(dataclasses.replace(CONT, exec_model=None))
    open_lane(k)
    lid = lease_solve(k)
    for n in range(CFG.scope_request_quota):
        assert request_access(k, lid, n).startswith("r_")
    assert request_access(k, lid, 9) == "quota_exceeded"


# ---------------------------------------------------------------- 006-4 状态派生与 I-run


def test_run_state_is_only_for_open_continuous_tasks_that_are_not_closed():
    k = kernel()
    assert wk.run_state(k.state, "nope") is None
    k.open("strict")
    assert wk.run_state(k.state, "strict") is None
    shifts = Kernel(CFG)
    open_lane(shifts)
    assert wk.run_state(shifts.state, "p1") is None
    assert k.submit(HUMAN, "p1", "close_problem", {"reason": "不做了"}) == "ok"
    assert wk.run_state(k.state, "p1") is None and wk.work(k.state, "p1") == []


def test_status_view_carries_run_state_asks_and_resume():
    k = kernel()
    lid = lease_solve(k)
    q = ask(k, lid, wait=True)
    v = views.status(k.state, "p1")
    assert v["problem"]["exec_model"] == "continuous"
    assert v["run"] == {"state": "asked", "ask": q}
    a = v["goal"]["asks"][0]
    assert a["id"] == q and a["wait"] is True and a["answered"] is None
    assert a["question"]["register"] == "叙述"  # 会话写的，不是证据
    h = answer(k, q)
    k.submit(HUMAN, "p1", "halt", {})
    release(k, lid)
    follow(k)
    v = views.status(k.state, "p1")
    assert v["goal"]["asks"][0]["answered"]["hint"] == h
    assert [x for x in v["hints"] if x["id"] == h][0]["answers"] == [q]
    assert v["goal"]["follow_ups"][0]["after_delivery"] is None and v["goal"]["follow_ups"][0]["resume"] == "halted"
    assert v["run"] == {"state": "scheduling"}


def test_the_budget_view_carries_the_round_clock_the_watchdog_uses():
    """状态条的钟（006 第十八节）：用掉的墙钟取视图所在序号的事件时钟，等人回答的时段不算，追问之后从零起算，
    与哮天犬判到点是同一个数；墙钟上限每一轮都是题的那个数；与状态视图的 run 同在同不在，关了的题与班次模型的题没有。
    在账本里而不在状态视图里：状态视图的摘要随黄金日志冻结（焚决 R1）。"""
    k = kernel()
    t0 = k.state["problems"]["p1"]["opened_ts"]
    assert views.budget(k.state, "p1")["run_clock"] == {"wall_used_s": 0, "wall_cap_s": 3600}
    assert "run" in views.status(k.state, "p1") and "run_clock" not in views.status(k.state, "p1")
    lid = lease_solve(k)
    k.ts = t0 + 600_000
    q = ask(k, lid, wait=True)
    release(k, lid)  # 会话停在第 600 秒
    k.ts = t0 + 3_000_000  # 等了四十分钟才答：这一段不算
    answer(k, q)
    clock = views.budget(k.state, "p1")["run_clock"]
    assert clock == {"wall_used_s": wk.wall_used_ms(k.state, "p1", k.state["now"]) // 1000, "wall_cap_s": 3600}
    assert 600 <= clock["wall_used_s"] < 700
    k.ts = t0 + 3_700_000  # 墙钟按开题算早过了上限，按这一轮算没有：哮天犬也不判到点
    assert k.submit(WATCHDOG, "p1", "budget_mark", WALL_OUT) == "schema_error"
    k.submit(HUMAN, "p1", "halt", {})
    assert follow(k) == "ok"
    assert views.budget(k.state, "p1")["run_clock"]["wall_used_s"] == 0  # 追问开始新的一轮
    assert k.submit(HUMAN, "p1", "close_problem", {"reason": "不做了"}) == "ok"
    assert "run_clock" not in views.budget(k.state, "p1") and "run" not in views.status(k.state, "p1")
    shifts = Kernel(CFG)
    open_lane(shifts)
    assert "run_clock" not in views.budget(shifts.state, "p1") and "run" not in views.status(shifts.state, "p1")


def test_the_round_clock_carries_the_deadline_when_the_task_has_one():
    k = Kernel(CONT)
    st = k.art("p2", "input", b"statement p2")
    body = {
        "title": "t",
        "origin": {"statement_ref": st, "materials": []},
        "goal": {"statement": "帮我查清楚 X", "accept": "open"},
        "scope": [{"resource": "workspace", "pattern": "", "actions": ["read", "write"], "risk": "r0"}],
        "budget": {"usd_milli": 5000, "wall_s": 3600, "verify_share": 0.2, "bootstrap_share": 0.3},
        "env": {"base": "basic", "baseline_ref": "base@1"},
        "judges": [],
        "deadline": {"source": "local", "at": 9_000_000},
    }
    assert k.submit(HUMAN, "p2", "open_problem", body) == "ok"
    clock = views.budget(k.state, "p2")["run_clock"]
    assert clock["deadline_at"] == 9_000_000 and clock["deadline_source"] == "local"


def test_waiting_since_covers_every_way_of_stopping_on_the_human():
    k = kernel()
    assert wk.waiting_since(k.state, "p1") is None  # 正在安排
    lid = lease_solve(k)
    q = ask(k, lid, wait=True)
    assert wk.waiting_since(k.state, "p1") is None  # 会话还在途
    release(k, lid)
    assert wk.waiting_since(k.state, "p1") == k.ts  # 求助等待：从会话停下算
    assert wk.idle_close_at(k.state, "p1") == k.ts + CONT.idle_close_s * 1000
    answer(k, q)
    assert wk.waiting_since(k.state, "p1") is None
    k.submit(HUMAN, "p1", "halt", {})
    assert wk.waiting_since(k.state, "p1") == k.ts  # 叫停
    follow(k)
    lid = lease_solve(k)
    spend(k, lid, 4900)
    release(k, lid, outcome="budget_exhausted")
    assert wk.waiting_since(k.state, "p1") == k.ts  # 预算用完
    follow(k, budget_add_usd_milli=1000)
    lid = lease_solve(k)
    answered(k, lid)
    assert wk.waiting_since(k.state, "p1") is None  # 交付了，会话还没收尾
    release(k, lid, outcome="done")
    assert wk.waiting_since(k.state, "p1") == k.ts  # 已交付


def _step(rng: random.Random, k: Kernel, pid: str) -> None:
    """随机走一步合法或不合法的操作；不合法的被内核拒掉，状态不变。"""
    live = [l for l in wk.active_leases(k.state, pid) if l["kind"] == "solve"]
    lid = live[0]["id"] if live else "l_0"
    asks = [a["id"] for a in k.state["problems"][pid].get("asks") or []]
    pick = rng.randrange(13)
    k.ts += rng.choice([1, 1, 1, 50_000, 700_000, 4_000_000])
    if pick == 0:
        lease_solve(k, pid)
    elif pick == 1:
        release(k, lid, pid, outcome=rng.choice(["done", "failed", "nothing", "budget_exhausted"]))
    elif pick == 2 and live:
        spend(k, lid, rng.choice([10, 400, 1500, 4000]), pid)
    elif pick == 3:
        ask(k, lid, pid, wait=rng.random() < 0.6)
    elif pick == 4 and asks:
        answer(k, rng.choice(asks), pid=pid)
    elif pick == 5:
        k.submit(HUMAN, pid, "halt", {})
    elif pick == 6:
        follow(k, pid, **({"budget_add_usd_milli": 3000} if rng.random() < 0.5 else {}))
    elif pick == 7 and live:
        answered(k, lid, pid)
    elif pick == 8:
        k.submit(WATCHDOG, pid, "budget_mark", WALL_OUT)
    elif pick == 9 and live:
        k.submit(WATCHDOG, pid, "expire_lease", {"lease": lid})
    elif pick == 10 and live:
        request_access(k, lid, rng.randrange(6), pid)
    elif pick == 11 and live:
        blocked = {"outcome": "blocked", "claims": [], "self_check": [], "unverified": [], "needs": ["一个账号"]}
        k.submit(solver(lid), pid, "deliver", blocked)


@pytest.mark.parametrize("seed", range(60))
def test_i_run_holds_on_any_event_sequence(seed):
    """I-run（17 §3.1、§4.6）：任意合法的事件序列下，没关的做完模型任务 run_state 总有值、落在七种之一；
    并且总有人负责：有在途的求解租约，或者 /work 非空。“没有会话在做，也没人说停了”不存在。"""
    rng = random.Random(seed)
    k = Kernel(dataclasses.replace(CONT, open_cap_usd_milli=40_000))
    assert open_lane(k) == "ok"
    for _ in range(120):
        _step(rng, k, "p1")
        _i_run(k)


def _i_run(k: Kernel) -> None:
    rs = wk.run_state(k.state, "p1")
    work = wk.work(k.state, "p1")
    assert rs is not None and rs["state"] in wk.RUN_STATES, rs
    busy = any(l["kind"] == "solve" for l in wk.active_leases(k.state, "p1"))
    assert busy or work, (rs, k.events[-1])
    # 状态与派工是同一个派生：给 solve 当且仅当“正在安排”或“正在重试”；停在人这边的每一种都有一条人项
    assert ({"kind": "solve"} in work) == (rs["state"] in ("scheduling", "retrying")), (rs, work)
    assert not ({"kind": "solve"} in work and busy)
    whys = {w["why"] for w in work if w["kind"] == "human"}
    assert "stalled" not in whys
    if rs["state"] == "delivered":
        assert whys & {"delivered", "blocked"}
    if rs["state"] == "exhausted":
        assert "exhausted" in whys and not busy
    if rs["state"] == "asked":
        assert any(w.get("wait") for w in work if w["kind"] == "human")
    if rs["state"] == "halted" and not busy:
        assert "halted" in whys
    if rs["state"] == "working":
        assert busy and rs["lease"] in k.state["leases"]
    assert (wk.waiting_since(k.state, "p1") is not None) == (rs["state"] in wk.WAITING_STATES and not busy)
    assert wk.wall_used_ms(k.state, "p1", k.ts) >= 0
    state_hash(k.state)  # 状态仍是可规范化的 JSON 值


@pytest.mark.parametrize("seed", range(40))
def test_an_accepted_follow_up_always_gets_the_task_moving(seed):
    """追问一旦被受理，任务就动起来：有会话在途，或者 /work 给 solve。金额、token、墙钟哪一条到了界限都一样。
    “追问进了账，任务还停在预算用完”不存在（token 一轨曾经会这样：追问只能追加金额）。"""
    rng = random.Random(1000 + seed)
    k = token_kernel(dataclasses.replace(CONT, open_cap_usd_milli=40_000))
    for _ in range(200):
        n = len(k.events)
        live = [l for l in wk.active_leases(k.state, "p1") if l["kind"] == "solve"]
        pick = rng.random()
        if pick < 0.2 and live:
            burn(k, live[0]["id"], rng.choice([100, 3000, 9000]))
        elif pick < 0.4:
            extra = {"budget_add_tokens": rng.choice([500, 20_000])} if rng.random() < 0.6 else {}
            follow(k, **extra, **({"budget_add_usd_milli": 3000} if rng.random() < 0.4 else {}))
        else:
            _step(rng, k, "p1")
        _i_run(k)
        rs = wk.run_state(k.state, "p1")
        assert rs is not None
        if rs["state"] == "exhausted":
            _WALKED[rs["axis"]] = _WALKED.get(rs["axis"], 0) + 1
        if len(k.events) > n and k.events[-1]["kind"] == "follow_up":
            resumed = k.events[-1]["body"].get("resume", "delivered")
            _WALKED[f"追问：{resumed}"] = _WALKED.get(f"追问：{resumed}", 0) + 1
            assert rs["state"] in ("scheduling", "working"), (rs, k.events[-1]["body"])


_WALKED: dict[str, int] = {}  # 上面那些随机序列一共走到过什么：三条界限各多少步，三种追问各受理了多少次


def test_the_follow_up_walk_reached_every_limit_and_every_kind_of_follow_up():
    """上一条性质测试没有空转：三条界限都停到过，交付后、用完后、叫停后的追问都受理过。"""
    assert set(_WALKED) >= {"usd_milli", "tokens", "wall_s", "追问：delivered", "追问：exhausted", "追问：halted"}
    assert min(_WALKED.values()) >= 5, _WALKED


def test_the_random_walk_reaches_all_seven_states():
    seen = set()
    for seed in range(60):
        rng = random.Random(seed)
        k = Kernel(dataclasses.replace(CONT, open_cap_usd_milli=40_000))
        open_lane(k)
        for _ in range(120):
            _step(rng, k, "p1")
            seen.add(state_of(k))
    assert seen == set(wk.RUN_STATES)


# ---------------------------------------------------------------- 没有这个字段的题逐字不变


def shift_model_log() -> Kernel:
    """一道班次模型的开放道题走一遍：接力、用量、交付、追问、叫停、图服务的预算标记、普通的指导。"""
    k = Kernel(CFG)
    open_lane(k)
    lid = lease_solve(k)
    spend(k, lid, 300)
    release(k, lid, outcome="failed")
    lid = lease_solve(k)
    k.submit(HUMAN, "p1", "hint", {"text": "先看日志"})
    answered(k, lid)
    release(k, lid, outcome="done")
    k.submit(GRAPH, "p1", "budget_mark", {"mark": 50, "axis": "usd_milli"})
    follow(k)
    lid = lease_solve(k)
    k.submit(HUMAN, "p1", "halt", {"reason": "先停"})
    release(k, lid)
    return k


SHIFT_MODEL_STATE_HASH = "f6d9ea6c93671374af005bb6cebdc2a71ac75c7a1cadeeddcd9b25e31b8c7eee"


def test_tasks_without_the_field_replay_to_the_same_bytes():
    """旧日志逐字节回放：同一串事件在这次改动之前的内核上算出的状态哈希，钉在这里。"""
    k = shift_model_log()
    assert state_hash(k.state) == SHIFT_MODEL_STATE_HASH
    p = k.state["problems"]["p1"]
    assert not {"exec_model", "asks", "limits"} & set(p)
    assert all("issued_ts" not in l and "ended_ts" not in l for l in k.state["leases"].values())
    assert all("answers" not in h for h in k.state["hints"].values())
    assert "resume" not in p["follow_ups"][0]
    v = views.status(k.state, "p1")
    assert "run" not in v and "exec_model" not in v["problem"] and "asks" not in v["goal"]
    assert wk.work(k.state, "p1") == [{"kind": "human", "target": "p1", "why": "stalled"}]  # 班次模型照旧
