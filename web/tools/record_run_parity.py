"""状态条的对照夹具（执行模型重做 17 §9.1；1f）：用内核把一道做到做完为止的任务走遍七种状态，
逐步录下事件、内核派生的 run 与人的待办。前端测试 tests/runparity.test.ts 把同一串事件喂给假后端，逐步比 run 与待办：
假后端里那份 run_state 是内核的镜像，网页的测试都跑在它上面，两边不能各说各的。

重录：uv run python web/tools/record_run_parity.py web/tests/fixtures/run-parity.json
"""

import json
import pathlib
import sys

sys.path.insert(0, "graph/tests")
from conftest import HUMAN, Kernel  # noqa: E402
from test_exec_model import CONT, NET, WALL_OUT, WATCHDOG, ask, token_kernel  # noqa: E402
from test_open_lane import lease_solve, open_lane, release, solver  # noqa: E402

from paoding_graph import views  # noqa: E402
from paoding_graph import work as wk  # noqa: E402
from paoding_graph.cards import seen as seen_card  # noqa: E402


def cost(k: Kernel, lid: str, usd_milli: int, tokens_in: int = 100, pid: str = "p1") -> None:
    body = {
        "task_id": lid,
        "source": "proxy",
        "model": "m",
        "usd_milli": usd_milli,
        "tokens_in": tokens_in,
        "tokens_cached": 0,
        "tokens_out": 0,
        "wall_s": 1,
        "price_table": "t",
    }
    assert k.submit({"kind": "adapter", "id": "ad1", "session": lid, "role": "solve"}, pid, "cost", body) == "ok"


def follow(k: Kernel, pid: str = "p1", **extra) -> None:
    assert k.submit(HUMAN, pid, "follow_up", {"text": "接着做", "seen": {"seq": k.state["seq"]}, **extra}) == "ok"


def deliver(k: Kernel, lid: str, outcome: str, pid: str = "p1") -> None:
    ans = k.art(pid, "authored", b"the answer", actor=solver(lid))
    body = {
        "outcome": outcome,
        "answer": ans,
        "claims": [],
        "self_check": [],
        "unverified": [],
        **({"needs": ["一个只读账号"]} if outcome == "blocked" else {}),
    }
    assert k.submit(solver(lid), pid, "deliver", body).startswith("d_")


steps: list[dict] = []


def mark(k: Kernel, what: str, pid: str = "p1") -> None:
    """录下这一步：此刻的序号、内核派生的 run（与状态视图里的同一份）与人的待办。"""
    st = views.status(k.state, pid)
    assert st.get("run") == wk.run_state(k.state, pid)
    steps.append(
        {
            "pid": pid,
            "seq": k.state["seq"],
            "what": what,
            "run": st.get("run"),
            "human": [w for w in wk.work(k.state, pid) if w["kind"] == "human"],
        }
    )


# 第一道：金额、叫停、求助、申请、故障、时间、交付
k = Kernel(CONT)
assert open_lane(k) == "ok"
mark(k, "开题，还没派会话")
lid = lease_solve(k)
mark(k, "派了求解会话")
q1 = ask(k, lid, wait=False)
mark(k, "不等的求助")
q2 = ask(k, lid, wait=True, question="要用哪个账号？")
mark(k, "要等的求助")
assert k.submit(HUMAN, "p1", "hint", {"text": "用 reader", "answers": [q1, q2]}).startswith("h_")
mark(k, "两条一起答了")
rid = k.submit(
    solver(lid), "p1", "request_scope", {"rules": [{**NET, "pattern": "svc.lab:31000"}], "why": "服务在 31000 上"}
)
assert rid.startswith("r_")
mark(k, "有申请等你批")
assert (
    k.submit(
        HUMAN,
        "p1",
        "grant_scope",
        {"request": rid, "decision": "approve", "seen": seen_card(k.state, "p1", "scope", rid)},
    )
    == "ok"
)
mark(k, "批了")
cost(k, lid, 4600)
mark(k, "钱快用完，会话还在")
assert release(k, lid, outcome="done") == "ok"
mark(k, "预算用完")
follow(k, budget_add_usd_milli=2000)
mark(k, "追加预算继续")
lid = lease_solve(k)
assert k.submit(HUMAN, "p1", "halt", {"reason": "先停一下"}) == "ok"
mark(k, "叫停，会话在收尾")
assert release(k, lid, outcome="done") == "ok"
mark(k, "叫停，收完了")
follow(k)
mark(k, "继续")
lid = lease_solve(k)
assert release(k, lid, outcome="failed") == "ok"
mark(k, "一次故障")
lid = lease_solve(k)
k.ts += 601 * 1000  # 租约到期，哮天犬收回
assert k.submit(WATCHDOG, "p1", "expire_lease", {"lease": lid}) == "ok"
mark(k, "两次故障")
lid = lease_solve(k)
k.ts = k.state["problems"]["p1"]["opened_ts"] + 3600 * 1000 * 10
assert k.submit(WATCHDOG, "p1", "budget_mark", WALL_OUT) == "ok"
mark(k, "到点了，会话还在")
assert release(k, lid, outcome="done") == "ok"
mark(k, "时间用完")
follow(k)
lid = lease_solve(k)
deliver(k, lid, "partial")
mark(k, "交了一部分，会话还在")
assert release(k, lid, outcome="done") == "ok"
mark(k, "交了一部分")
follow(k)
mark(k, "接着问")
lid = lease_solve(k)
deliver(k, lid, "blocked")
assert release(k, lid, outcome="done") == "ok"
mark(k, "受阻了")
first = k.events

# 第二道：token 用完
t = token_kernel()
lid = lease_solve(t)
cost(t, lid, 1, tokens_in=9500)
assert release(t, lid, outcome="done") == "ok"
mark(t, "token 用完")
follow(t, budget_add_tokens=5000)
mark(t, "追加 token 继续")

out = {"problems": [{"pid": "p1", "events": first}, {"pid": "p1", "events": t.events, "as": "p2"}], "steps": steps}
# 第二道在内核里也叫 p1：录成 p2，序号各自从 1 起
for s in steps[-2:]:
    s["pid"] = "p2"
pathlib.Path(sys.argv[1]).write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
print(len(steps), "steps")
