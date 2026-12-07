"""关题族：close_problem（终态三值由图服务算出）与 budget_mark。"""

from __future__ import annotations

from .. import work as wk
from ..parse import Obj
from ..state import Actor, Body, Event, Problem, State
from .common import Config, Ok, Reject, _seen

# ---------- 校验 ----------


def _v_close_problem(state: State, actor: Actor, pid: str, body: Obj, cfg: Config) -> Ok | Reject:
    if "terminal" in body and actor["kind"] != "graph":
        return Reject("schema_error", "terminal 是派生量，由图服务按三值算出")
    term = wk.terminal(state, pid)
    if actor["kind"] == "graph" and term not in ("solved", "accepted"):
        return Reject("schema_error", "图服务只在 Goal 到 E3、或人逐条验收通过之后自动关题")
    if wk.closeout_items(state, pid) and actor["kind"] == "graph" and term != "accepted":
        return Reject("schema_error", "四顾清单非空，需人确认")  # 验收通过的题：清单已由 accept 事件逐条绑定
    seen: Body | None = None
    p = state["problems"][pid]
    feedback = body.get("feedback")
    if feedback is not None:  # 开放道关题时人的反馈（open-lane §3.5、裁决 §12 第 6 条）：附加属性，不改终态
        if actor["kind"] != "human" or p["goal"]["accept"] != "open":
            return Reject("schema_error", "feedback 只用于人关开放道的题")
        if feedback not in FEEDBACK:
            return Reject("schema_error", f"feedback 取 {FEEDBACK}")
    closeout: list[str] | None = None
    if actor["kind"] == "human" and p["goal"]["accept"] == "open":
        # 开放道人关题（采纳、不采纳，或不给反馈）同人工验收（地图 v0.9 P7、Q32）：四顾清单非空时，所见的收尾卡
        # 与逐条确认的名单都要带上，缺一不可
        want = [str(i["item"]) for i in wk.closeout_items(state, pid)]
        got = body.get("closeout")
        if got is not None and not (isinstance(got, list) and all(isinstance(x, str) for x in got)):
            return Reject("schema_error", "closeout 是已确认的四顾项名单")
        if want:
            if "seen" not in body:
                return Reject("schema_error", "四顾清单非空：关题要带所见的收尾卡 seen {seq, card_hash}")
            missing = [x for x in want if x not in (got or [])]
            if missing:
                return Reject("schema_error", f"四顾清单有未确认项（{'、'.join(missing)}）：逐条确认之后才能关题")
            extra = sorted(set(got or []) - set(want))
            if extra:
                return Reject("schema_error", f"四顾清单里没有 {'、'.join(extra)}")
            closeout = want
        elif got:
            return Reject("schema_error", "四顾清单是空的：不用带 closeout")
    elif "closeout" in body:
        return Reject("schema_error", "closeout 只用于人关开放道的题；人工验收的题在 accept 里确认")
    if actor["kind"] == "human":
        if "card_hash" in body:
            return Reject("schema_error", "card_hash 不单独接受：所见的收尾清单经 seen {seq, card_hash} 给出并校验")
        if "seen" in body:  # 人关题时所见的四顾清单；带了就必须与链头相符
            checked = _seen(state, pid, "closeout", pid, body)
            if isinstance(checked, Reject):
                return checked
            seen = checked
    return Ok(
        {
            "terminal": term,
            "by": actor["kind"],
            "card_hash": seen["card_hash"] if seen else None,
            **({"seen": seen} if seen else {}),
            **({"reason": body.text("reason")} if "reason" in body else {}),
            **({"feedback": feedback} if feedback is not None else {}),
            **({"closeout": closeout} if closeout else {}),
        }
    )


FEEDBACK = ("adopted", "rejected", "none")
CHECK_NOTE_MAX = 2000


def _v_accept(state: State, actor: Actor, pid: str, body: Obj, cfg: Config) -> Ok | Reject:
    """验收或拒收（宪章 D3、02 §3.3；规格 3.1.9 的 accept）：人按开题时登记的验收清单逐条判，绑定所见的收尾卡。

    body = {decision: accept | reject, checks: [{id, verdict: pass | fail, ref?, note?}], seen, reason?}
    全部 pass 才能 accept（之后图服务关题，终态 accepted）；任何一条 fail 只能 reject，回到人介入。"""
    p = state["problems"][pid]
    if p["goal"]["accept"] != "human":
        return Reject("forbidden_op", "只有 accept=human 的题有验收：判官验收的题终态只有 solved 与 unsolved")
    if not body.keys() <= {"decision", "checks", "seen", "reason", "closeout"}:
        return Reject("schema_error", "accept 的字段为 decision、checks、seen，可选 reason、closeout")
    decision = body.get("decision")
    if decision not in ("accept", "reject"):
        return Reject("schema_error", "decision 取 accept 或 reject")
    seen = _seen(state, pid, "closeout", pid, body)  # 校验先于状态检查：所见的卡过期即 stale_view
    if isinstance(seen, Reject):
        return seen
    if wk.acceptance_ready(state, pid) is None:
        return Reject("schema_error", "还没有待验收的交付物：要等 Goal 的结构检查通过（拒收之后要等新的交付物）")
    items = {a["id"]: a for a in p["goal"]["acceptance"]}
    checks: list[Body] = []
    for c in body.children("checks"):
        if not {"id", "verdict"} <= c.keys() <= {"id", "verdict", "ref", "note"}:
            return Reject("schema_error", "每项须为 {id, verdict, ref?, note?}")
        cid, verdict = c.string("id"), c.get("verdict")
        if cid not in items or any(x["id"] == cid for x in checks):
            return Reject("schema_error", f"验收项 {cid} 不在清单里或重复")
        if verdict not in ("pass", "fail"):
            return Reject("schema_error", "verdict 取 pass 或 fail")
        out: Body = {"id": cid, "verdict": verdict}
        if "ref" in c:
            ref = c.string("ref")
            art = state["artifacts"].get(ref)
            if art is None or art["problem_id"] != pid:
                return Reject("unknown_ref", f"验收项 {cid} 的依据 {ref} 不是本题的 Artifact")
            if art["class"] not in ("exec", "input"):
                return Reject("inadmissible_class", "验收依据只接受 exec 类或 input 类")
            out["ref"] = ref
        if "note" in c:
            note = c.text("note").strip()
            if len(note) > CHECK_NOTE_MAX:
                return Reject("schema_error", f"说明不超过 {CHECK_NOTE_MAX} 字")
            if note:
                out["note"] = note
        need = items[cid].get("needs")
        if verdict == "pass" and need == "artifact" and "ref" not in out:
            return Reject("missing_evidence", f"验收项 {cid} 要附交付物（exec 类或 input 类 Artifact）")
        if verdict == "pass" and need == "note" and "note" not in out:
            return Reject("missing_evidence", f"验收项 {cid} 要附说明")
        checks.append(out)
    if len(checks) != len(items):
        return Reject("schema_error", "验收清单里每一条都要判")
    failed = [c["id"] for c in checks if c["verdict"] == "fail"]
    if decision == "accept" and failed:
        return Reject("schema_error", f"有不通过的条目（{'、'.join(failed)}）：只能拒收")
    reason = body.text("reason").strip() if "reason" in body else ""
    if decision == "reject" and not reason:
        return Reject("schema_error", "拒收须写理由（会作为指导之外的记录留在时间轴上）")
    # 关题三步不可跳（地图 Q21、AC9.2）：验收通过之前，四顾清单的每一项都要人逐条确认
    confirmed = [str(x) for x in body.get("closeout") or []] if isinstance(body.get("closeout"), list) else None
    if "closeout" in body and confirmed is None:
        return Reject("schema_error", "closeout 是已确认的四顾项名单")
    want = [str(i["item"]) for i in wk.closeout_items(state, pid)]
    if decision == "accept":
        missing = [x for x in want if x not in (confirmed or [])]
        if missing:
            return Reject("schema_error", f"四顾清单有未确认项（{'、'.join(missing)}）：逐条确认之后才能验收")
        if confirmed and set(confirmed) - set(want):
            return Reject("schema_error", f"四顾清单里没有 {'、'.join(sorted(set(confirmed) - set(want)))}")
    return Ok(
        {
            "decision": decision,
            "checks": checks,
            "seen": seen,
            "card_hash": seen["card_hash"],
            **({"reason": reason} if reason else {}),
            **({"closeout": want} if decision == "accept" else {}),
        }
    )


def _a_accept(s: State, ev: Event) -> None:
    pid = ev["problem_id"]
    p = s["problems"][pid]
    b = ev["body"]
    entry = {
        "seq": ev["seq"],
        "decision": b["decision"],
        "checks": b["checks"],
        **({"reason": b["reason"]} if "reason" in b else {}),
    }
    nxt: Problem = {**p, "accept_log": [*p.get("accept_log", []), entry]}
    if ev["body"]["decision"] == "accept":
        nxt["accepted"] = True
    s["problems"] = {**s["problems"], pid: nxt}


def _v_budget_mark(state: State, actor: Actor, pid: str, body: Obj, cfg: Config, ts: int) -> Ok | Reject:
    if actor["kind"] == "watchdog":
        return _v_wall_out(state, pid, body, ts)
    return Ok({"mark": body.integer("mark"), "axis": body.text("axis")})


WALL_OUT = {"mark": 100, "axis": "wall_s"}


def _v_wall_out(state: State, pid: str, body: Obj, ts: int) -> Ok | Reject:
    """墙钟到点的标记（体质修炼 006-3）：做完模型的题到了墙钟而这一轮没有交付时，哮天犬不关题，记这一条；
    /work 据此给人一条 exhausted 项。内核按这条事件将得到的 ts 核对墙钟确实用完了（哮天犬的时钟不作数），
    一轮只记一次。金额与 token 两轨不用标记：余量就在账里。"""
    p = state["problems"][pid]
    if p["goal"]["accept"] != "open" or not wk.continuous(state, pid):
        return Reject("forbidden_op", "到点标记只用于做完模型的题：别的题到点由哮天犬关题")
    if body.keys() != set(WALL_OUT) or body.integer("mark") != WALL_OUT["mark"] or body.text("axis") != "wall_s":
        return Reject("schema_error", f"哮天犬的 budget_mark 只有一种：{WALL_OUT}")
    if "wall_s" not in p["budget"]:
        return Reject("schema_error", "这道题没有设墙钟")
    start = wk.open_round(state, pid)
    if any(d["seq"] > start for d in p.get("deliveries") or []):
        return Reject("conflict", "这一轮已经交付：交付之后等人的时间不算墙钟")
    if any(m["seq"] > start for m in p.get("limits") or []):
        return Reject("conflict", "这一轮已经记过到点")
    used = wk.wall_used_ms(state, pid, ts)
    if used < int(p["budget"]["wall_s"]) * 1000:
        return Reject("schema_error", f"墙钟还没有用完：这一轮用了 {used // 1000} 秒，上限 {p['budget']['wall_s']} 秒")
    return Ok(dict(WALL_OUT))


# ---------- 应用 ----------


def _a_close_problem(s: State, ev: Event) -> None:
    pid = ev["problem_id"]
    p = s["problems"][pid]
    closed: Problem = {**p, "closed": True, "terminal": ev["body"]["terminal"], "closed_seq": ev["seq"]}
    if "feedback" in ev["body"]:
        closed["feedback"] = ev["body"]["feedback"]
    s["problems"] = {**s["problems"], pid: closed}


def _a_budget_mark(s: State, ev: Event) -> None:
    pid = ev["problem_id"]
    p = s["problems"][pid]
    if ev["actor"]["kind"] == "watchdog":  # 到点标记：另记一栏，不进 marks（那是图服务的 50%、80% 复盘线）
        hit = {"seq": ev["seq"], "ts": ev["ts"], "axis": ev["body"]["axis"]}
        s["problems"] = {**s["problems"], pid: {**p, "limits": [*p.get("limits", []), hit]}}
        return
    marked: Problem = {
        **p,
        "marks": p.get("marks", []) + [ev["body"]["mark"]],
        "mark_seqs": p.get("mark_seqs", []) + [ev["seq"]],
    }
    s["problems"] = {**s["problems"], pid: marked}
