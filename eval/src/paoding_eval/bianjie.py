"""边界探针（焚决 24 第 6.1 节，量具）：记进进度账的状态，换窗之后还在不在。零模型花费，进 CI。

为什么：接续（h4.carry）以前没有任何读数说得出“换窗前后丢了什么”。公开基准把换窗后必须还在的状态分成四类
（事实、执行进度、认知状态、约束与目标；CompAct-Bench），这里拿同样的分法量我们自己的换窗：新窗口的“⑧ 接续”是
对账的一次投影（`paoding_adapter.contract.carry.project`，与线上同一个函数、同一份参数），所以不用模型就量得出。

怎么量（数法的版本是 RULE；改数法要换版本号，不同版本的数不放在一起比）：

- 合成账：带种子，若干事项、若干笔笔记、若干条执行记录。每一笔笔记照线上的路走一遍（parse、check、note_bytes、
  登记成留档），栏目里每一条都带一个唯一的记号，是一个**状态单元**；记号的位置随机（开头、中间、末尾）。
  第 2 版起命令还带着出站的目标（执行留档出处里的 touched，与执行层记的同一形状）：每个事项一个工作对象，
  做它的时候多半连它的目标（实例后缀不时换一个），偶尔碰一下别的对象；另有一个开题时就给的目标，谁都连。
  单元分四类：约束（constraints）、进度（每个事项此刻的状态）、事实（confirmed）、认知（ruled_out、next、
  in_flight、open，以及编号核不过的说法）。“取最新”的栏被后一笔整栏覆盖的单元算作废，不要求还在。
- 真值不靠被量的代码：生成账的时候另记一份（每个单元生在哪、废在哪，每个事项的状态），与 fold 无关。
- 强制换窗：在每一笔笔记之后、若干条命令之后、以及账的末尾各切一刀（多了按种子抽样），对切出来的前缀投影。
  来由照线上：最后一笔把事项记成做完或放下即切题，否则在软线、硬线、新起的会话之间按种子取。
- 对每一刀数：
  1. 当前事项的状态单元（连同全部约束）在 ⑧ 里直接在场的占比；
  2. 全部状态单元“在场，或者留了句柄、show 读得回”的占比。读回用的是 show 两种列法背后的同一个纯函数
     （carry.listed）：事项名在一览里的一次读回；事项多到一览列不下的那些要先列名字，记成两次；
  3. 同一段账投两次（第二次把账经 JSON 来回一遍、倒着插入）逐字节相同，登记的接续包也相同；
  4. ⑧ 的字数不超过落地预算；
  5. 事项一览里每个事项的状态与真值一致（做完的不许显示成在做）；
  6. 一笔笔记都没有时：操作清单的尾部在场，最近几对调用的原文在场（预算很小装不下原文的题型：那条命令的
     编号在场，原文按编号读得回）；
  7. ⑧ 里操作清单的序号与 show list=activity 按序号翻到的是同一条；
  8. 没有当前事项时（最后一笔把它的事项收束了），那一笔里留下的下一步、在途的事、疑问照样直接在场
     （h4.carry@4 起；r9 里它们挂在收束了的事项上进不了新窗口）；
  9. 命令按工作对象分段：还没记的一段与收束了的各段各落在哪个对象上、几次，与真值一致（真值是造账时记下的
     “这条命令时手上是哪个对象”，与被量的代码无关）；
  10. 全部状态单元直接在场的占比（不靠读回）。

题型（SHAPES）：常见、长场、改名（同一件事前后两个名字）、没有笔记、预算很小、超大（事项多过一览的上限、
条目写满上限、笔记上百）。门的第 1、8 条只对“写得合规矩”的题型要求 100%（一条一句话、装得进预算）；预算很小与
超大两种只要求读得回。

门（--check <初值>）：上面第 1–9 条有任何一处不满足，或者第 10 条比初值低，就非零退出。第 10 条升了要把初值
跟着抬（单独提一份量具改动改 liangju/baseline/bianjie.json）。火清单里 h4.carry 换了版本、或者参数变了，初值
作废，同样单独重记（火升版之前可以先在初值里预告下一版，见 awaited）。

它量的是“记下来的东西换窗后还在不在”，量不了“模型会不会记”，后者只能实战看（设计 24 第 7 节）。

用法：
    uv run python -m paoding_eval.bianjie                     打印读数
    uv run python -m paoding_eval.bianjie --json               打印 JSON
    uv run python -m paoding_eval.bianjie --write <文件>       写成初值（why 要手填）
    uv run python -m paoding_eval.bianjie --check <初值文件>   不过门就非零退出
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from paoding_adapter.contract import carry
from paoding_fenjue.contract import fire

RULE = "2"  # 2：账里带工作对象的信号；多两条必须满分的门（留下的在场、对象一致）
PID = "p_probe"
LEASE = "l_probe"
CLASSES = ("约束", "进度", "事实", "认知")
COL_CLASS = {
    "constraints": "约束",
    "confirmed": "事实",
    "unverified": "认知",
    "ruled_out": "认知",
    "next": "认知",
    "in_flight": "认知",
    "open": "认知",
}
GATES = (
    "current_direct",
    "reachable",
    "deterministic",
    "within_budget",
    "overview",
    "mechanical",
    "numbering",
    "left_direct",
    "focus",
)  # 必须满分的九条；第十条 all_direct 只许升
RELAY = "relay.probe.test:443"  # 开题时就给的目标：每件事都走它，不算工作对象的信号
CUTS_MAX = 24  # 一份账至多切这么多刀（多了按种子抽样；每一笔笔记之后的优先）
# 火的参数里探针的数跟着变的那几样（记进初值，变了初值作废）
PARAMS = ("landing_chars", "activity_tail", "recent_pairs", "pair_chars", "facts_per_item", "focus_strip")
FILL = "的 了 在 是 有 不 这 上 下 里 个 也 到 说 要 会 可 以 对 没 还 能 都 而 把 被 从 让 用 等"


@dataclass(frozen=True)
class Shape:
    """一种题型：账长什么样。区间都是闭区间，按种子取。"""

    name: str
    seeds: int
    items: tuple[int, int]  # 几个事项
    notes: tuple[int, int]  # 每个事项记几笔
    execs: tuple[int, int]  # 两笔之间跑几条命令
    chars: tuple[int, int]  # 一条写多少字
    facts: tuple[int, int] = (0, 3)  # 一笔里各栏写几条
    ruled: tuple[int, int] = (0, 2)
    latest: tuple[int, int] = (0, 2)  # next、in_flight、open 各自
    rename: bool = False  # 做到一半换了个名字接着记
    landing: int = 0  # 落地预算另取（0 即火清单里的）
    strict: bool = True  # 当前事项的状态单元必须全部直接在场（写得合规矩、装得进预算的题型）


SHAPES = (
    Shape("常见", 24, items=(2, 6), notes=(1, 5), execs=(0, 12), chars=(12, 160)),
    Shape("长场", 12, items=(6, 12), notes=(3, 10), execs=(4, 40), chars=(12, 200)),
    Shape("改名", 8, items=(2, 5), notes=(2, 5), execs=(0, 10), chars=(12, 160), rename=True),
    Shape("没有笔记", 8, items=(0, 0), notes=(0, 0), execs=(1, 90), chars=(12, 160)),
    Shape("预算很小", 8, items=(2, 6), notes=(1, 5), execs=(0, 12), chars=(12, 160), landing=4000, strict=False),
    Shape(
        "超大",
        6,
        items=(50, 70),
        notes=(2, 6),
        execs=(0, 30),
        chars=(200, carry.TEXT_MAX),
        facts=(0, 8),
        ruled=(0, 4),
        latest=(0, 4),
        strict=False,
    ),
)


@dataclass
class Unit:
    """一个状态单元的真值：哪一类、写在哪个事项的哪一栏、生在第几个事件、废在第几个事件（没废即 None）。"""

    mark: str
    cls: str
    col: str
    item: str
    born: int
    dead: int | None = None


@dataclass
class Ledger:
    """一份合成账与它的真值。events 按账序：(留档编号, 留档)；blobs 是笔记的原文。"""

    events: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    blobs: dict[str, bytes] = field(default_factory=dict)
    units: list[Unit] = field(default_factory=list)
    states: list[tuple[int, str, str]] = field(default_factory=list)  # (事件位置, 事项, 状态)：每一笔笔记之后
    outputs: dict[str, str] = field(default_factory=dict)  # 执行留档的回显（最近几对原文用）
    hand: dict[str, str | None] = field(default_factory=dict)  # 真值：每条命令时手上是哪个工作对象（还没有即 None）
    scope: list[dict[str, Any]] = field(default_factory=list)  # 这道题的范围：开题时给的目标与运行中批下来的


def _text(rng: random.Random, mark: str, lo: int, hi: int) -> str:
    """一条带记号的话：记号的位置随机，其余是填充字，总长在 [lo, hi]。"""
    want = max(len(mark) + 2, rng.randint(lo, hi))
    words = FILL.split()
    body = "".join(rng.choice(words) for _ in range(want - len(mark)))
    at = rng.choice((0, len(body) // 2, len(body)))
    return (body[:at] + mark + body[at:])[:want] if at < len(body) else body[: want - len(mark)] + mark


def build(shape: Shape, seed: int) -> Ledger:
    """按题型与种子造一份账。同样的入参同样的账。"""
    rng = random.Random(f"{RULE}:{shape.name}:{seed}")
    led = Ledger()
    arts: dict[str, dict[str, Any]] = {}
    serial = [0]

    def mark() -> str:
        serial[0] += 1
        return f"⟦{serial[0]:05d}⟧"

    def add(a: dict[str, Any]) -> str:
        aid = f"a_{len(led.events) + 1}"
        led.events.append((aid, a))
        arts[aid] = a
        return aid

    objs: dict[str, tuple[str, int]] = {}  # 事项（改名之前的名字）→ 它的工作对象（主机名的主干，端口）
    inst: dict[str, str] = {}  # 主干 → 此刻的实例后缀
    hand: list[str | None] = [None]

    def touch(name: str | None) -> list[str]:
        """这条命令连了哪：做 name 这件事时多半连它的目标（不时换一个实例，还是同一个对象），偶尔碰一下别的
        对象；一半的命令还走开题时给的那个目标。连了运行中批下来的目标，手上的对象就是它（真值记在 hand）。"""
        out = [f"net:{RELAY}"] if rng.random() < 0.5 else []
        roll = rng.random()
        if name is None or roll >= 0.7:
            return out
        if name not in objs:
            objs[name] = (f"svc{len(objs) + 1:02d}", 8000 + len(objs))
        stem, port = objs[name] if roll >= 0.08 or len(objs) < 2 else objs[rng.choice(sorted(objs))]
        if stem not in inst or rng.random() < 0.15:
            inst[stem] = f"{rng.getrandbits(24):06x}"
        hand[0] = f"{stem}:{port}"
        return [*out, f"net:{stem}-{inst[stem]}:{port}"]

    def run(k: int, name: str | None = None) -> None:
        for _ in range(k):
            m = mark()
            code = rng.choice((0, 0, 0, 1, 2, None))
            a = {
                "problem_id": PID,
                "class": "exec",
                "size": rng.choice((0, 80, 900, 7000, 30_000)),
                "media_type": "text/plain; charset=utf-8",
                "exec": {
                    "command": f"run --step {m} " + "x" * rng.randint(0, 60),
                    "exit_code": code,
                    "started_at": 1000,
                    "ended_at": 1000 + rng.randint(0, 90_000),
                    "tool": "shell:background" if code is None else "shell",
                    "truncated": rng.random() < 0.1,
                    "touched": touch(name),
                },
            }
            # 回显里的记号与命令里的不同形：最近几对原文在不在，不能靠操作清单里那一行蒙混
            aid = add(a)
            led.outputs[aid] = f"out ⟪{m[1:-1]}⟫ " + "y" * rng.randint(0, 3000)
            led.hand[aid] = hand[0]

    def scope() -> list[dict[str, Any]]:
        granted = {"seq": 1, "by": "probe"}
        return [
            {"resource": "net", "pattern": RELAY, "actions": ["connect"]},
            *(
                {"resource": "net", "pattern": f"{stem}-*:{port}", "actions": ["connect"], "granted": granted}
                for stem, port in sorted(objs.values())
            ),
        ]

    def texts(col: str, item: str, span: tuple[int, int]) -> list[str]:
        out = []
        for _ in range(rng.randint(*span)):
            m = mark()
            led.units.append(Unit(m, COL_CLASS[col], col, item, len(led.events)))
            out.append(_text(rng, m, *shape.chars))
        return out

    n_items = rng.randint(*shape.items)
    if n_items == 0:  # 一笔笔记都没有：只有命令（一段一段地换着对象做）
        left = rng.randint(*shape.execs)
        while left:
            k = min(left, rng.randint(1, 12))
            run(k, rng.choice(("甲", "乙", "丙", None)))
            left -= k
        led.scope = scope()
        return led
    plan = {f"事项{i + 1:02d}": rng.randint(*shape.notes) for i in range(n_items)}
    renamed: dict[str, str] = {}
    state: dict[str, str] = {}
    name = next(iter(plan))
    while plan:
        if name not in plan or rng.random() < 0.2:  # 多半接着做同一件，有时换一件没做完的（来回切）
            name = rng.choice(sorted(plan))
        run(rng.randint(*shape.execs), name)
        plan[name] -= 1
        last = plan[name] == 0
        if last:
            del plan[name]
        label = renamed.get(name, name)
        if shape.rename and not last and name not in renamed and rng.random() < 0.5:
            label = renamed[name] = f"{name}·续"  # 同一件事换了个名字：账里是两项，哪一项都不许丢东西
        execs = [aid for aid, a in led.events if a["class"] == "exec"]
        args: dict[str, Any] = {"item": label} if rng.random() < 0.85 or label not in state else {}
        if not args and (not led.states or led.states[-1][1] != label):
            args["item"] = label  # 不写 item 即沿用上一笔的事项：只在上一笔就是它时才省
        if last:
            pick = rng.random()
            if pick < 0.8:
                args["state"] = "done" if pick < 0.6 else "dropped"
        elif state.get(label) in ("done", "dropped"):
            args["state"] = "doing"  # 收了又捡起来
        facts = []
        for _ in range(rng.randint(*shape.facts)):
            m = mark()
            roll = rng.random()
            refs = rng.sample(execs, min(len(execs), rng.randint(1, 2))) if execs and roll < 0.85 else []
            if roll >= 0.95:
                refs = ["a_999999"]  # 写错的编号：核不过，记成没核实
            ok = bool(refs) and refs != ["a_999999"]
            led.units.append(
                Unit(
                    m,
                    COL_CLASS["confirmed" if ok else "unverified"],
                    "confirmed" if ok else "unverified",
                    label,
                    len(led.events),
                )
            )
            facts.append({"fact": _text(rng, m, *shape.chars), "refs": refs})
        if facts:
            args["confirmed"] = facts
        if got := texts("ruled_out", label, shape.ruled):
            args["ruled_out"] = got
        if rng.random() < 0.25 and (got := texts("constraints", "", (1, 1))):
            args["constraints"] = got
        for col in carry.LATEST:
            if rng.random() < 0.5:
                for u in led.units:  # 写了就整栏覆盖：这个事项这一栏先前的单元作废
                    if u.col == col and u.item == label and u.dead is None:
                        u.dead = len(led.events)
                args[col] = texts(col, label, shape.latest)
        if not set(args) - {"item"}:
            args["next"] = texts("next", label, (1, 1))
            for u in led.units[:-1]:
                if u.col == "next" and u.item == label and u.dead is None:
                    u.dead = len(led.events)
        note = carry.check(carry.parse(args), lambda r: carry.ref_why(arts, PID, r))
        data = carry.note_bytes(note, LEASE)
        h = hashlib.sha256(data).hexdigest()
        led.blobs[h] = data
        add({"problem_id": PID, "class": "authored", "size": len(data), "media_type": carry.NOTE_MEDIA, "hash": h})
        if "state" in args:
            state[label] = args["state"]
        state.setdefault(label, "doing")
        led.states.append((len(led.events), label, state[label]))
    run(rng.randint(0, shape.execs[1]), name)  # 最后一笔之后还跑了几条没记的
    led.scope = scope()
    return led


def cuts(led: Ledger, rng: random.Random) -> list[int]:
    """在哪里换窗（前缀长度）：每一笔笔记之后、若干条命令之后、账的末尾。至多 CUTS_MAX 刀。"""
    after_note = [i + 1 for i, (_, a) in enumerate(led.events) if a["class"] != "exec"]
    after_exec = [i + 1 for i, (_, a) in enumerate(led.events) if a["class"] == "exec"]
    picked = set(rng.sample(after_note, min(len(after_note), CUTS_MAX * 2 // 3)))
    picked |= set(rng.sample(after_exec, min(len(after_exec), CUTS_MAX - len(picked) - 1)))
    picked.add(len(led.events))
    return sorted(picked)


def _truth(led: Ledger, k: int) -> tuple[list[Unit], dict[str, str], str | None]:
    """前缀 k 的真值：活着的单元、各事项的状态（按第一次出现的次序）、当前事项。"""
    live = [u for u in led.units if u.born < k and (u.dead is None or u.dead >= k)]
    states: dict[str, str] = {}
    cur: str | None = None
    for at, item, st in led.states:
        if at > k:
            break
        states[item] = st
        cur = item if st == "doing" else None
    return live, states, cur


def _events(led: Ledger, ids: Sequence[str]) -> list[dict[str, Any]]:
    """这几条命令在命令行事件流里的样子（调用与结果成对）。"""
    out: list[dict[str, Any]] = []
    for aid in ids:
        cmd = dict(led.events[carry.seq(aid) - 1][1]["exec"])["command"]
        use = {"type": "tool_use", "id": f"t_{aid}", "name": "mcp__paoding__exec", "input": {"cmd": cmd}}
        res = {"type": "tool_result", "tool_use_id": f"t_{aid}", "content": led.outputs[aid]}
        out += [{"type": "assistant", "message": {"content": [use]}}, {"type": "user", "message": {"content": [res]}}]
    return out


def _view(
    led: Ledger, events: Sequence[tuple[str, dict[str, Any]]], p: Mapping[str, Any]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """这一段账的笔记链与活动清单（连同每条命令的工作对象），走线上读账的那几个函数（会话运行器与工具端用的
    是同一条 ledger_rows）。留档放进字典的次序照 events（确定性不该看它）。"""
    arts = dict(events)
    state = {"artifacts": arts, "problems": {PID: {"scope": led.scope}}, "scope_requests": {}}
    return carry.notes_of(arts, PID, lambda h: led.blobs[h]), carry.ledger_rows(state, PID, str, p)


def _foci(led: Ledger, run: Sequence[str]) -> list[list[Any]]:
    """真值：一段命令各落在哪个工作对象上（次数多的在前，同次数按名字；没有对象的并在最后；一条都没有即空）。"""
    count: dict[str, int] = {}
    for aid in run:
        h = led.hand[aid]
        if h is not None:
            count[h] = count.get(h, 0) + 1
    if not count:
        return []
    rest = len(run) - sum(count.values())
    return [[k, n] for k, n in sorted(count.items(), key=lambda kv: (-kv[1], kv[0]))] + ([[None, rest]] if rest else [])


def probe(shape: Shape, seed: int, params: Mapping[str, Any]) -> dict[str, Any]:
    """一份账、各处换窗的读数。返回各条的（满足数，总数）与四类单元的去向。"""
    led = build(shape, seed)
    rng = random.Random(f"{RULE}:cut:{shape.name}:{seed}")
    p = {**params, **({"landing_chars": shape.landing} if shape.landing else {})}
    tally: dict[str, list[int]] = {g: [0, 0] for g in (*GATES, "all_direct")}
    by_class = {c: {"direct": 0, "one_show": 0, "two_shows": 0, "lost": 0} for c in CLASSES}
    lost: list[str] = []

    def count(gate: str, ok: bool, what: str = "") -> None:
        tally[gate][0] += int(ok)
        tally[gate][1] += 1
        if not ok and gate in GATES and len(lost) < 20:  # 只许升的那一条不算不过
            lost.append(f"{shape.name}#{seed} {gate} {what}".strip())

    for n, k in enumerate(cuts(led, rng), 1):
        live, states, cur = _truth(led, k)
        last = led.events[k - 1][1] if k else {}
        closing = bool(led.states) and last.get("class") != "exec" and cur is None
        kind = "topic" if closing else rng.choice(("soft", "hard", "hard", "start"))
        notes, rows = _view(led, led.events[:k], p)
        execs = [r["id"] for r in rows if r["kind"] == "exec"]
        recent = carry.pairs(
            _events(led, execs[-int(p["recent_pairs"]) :]), int(p["recent_pairs"]), int(p["pair_chars"])
        )
        ws = {"entries": [f"/workspace/f{i}.txt  {i * 7}B" for i in range(rng.randint(0, 40))], "truncated": False}
        jobs = [{"id": f"j_{i}", "state": "running"} for i in range(rng.randint(0, 2))]
        carried, text = carry.project(
            kind=kind, n=n, notes=notes, rows=rows, jobs=jobs, workspace=ws, recent=recent, p=p
        )

        # 3. 逐字节确定：账经 JSON 来回一遍、倒着插入，再投一次
        again = json.loads(json.dumps(led.events[:k]))
        notes2, rows2 = _view(led, [(a, b) for a, b in reversed(again)], p)
        carried2, text2 = carry.project(
            kind=kind, n=n, notes=notes2, rows=rows2, jobs=jobs, workspace=ws, recent=recent, p=p
        )
        pkg = [
            carry.as_bytes(
                carry.package(
                    n=n, lease=LEASE, mode="notes", kind=kind, tokens=0, trigger=0, carried=c, system="", user=t
                )
            )
            for c, t in ((carried, text), (carried2, text2))
        ]
        count("deterministic", text == text2 and pkg[0] == pkg[1], f"第 {n} 刀")
        # 4. 落地预算
        count(
            "within_budget", len(text) <= int(p["landing_chars"]) and carried["chars"] == len(text), f"{len(text)} 字"
        )
        # 5. 事项一览与真值一致；列不下的要留一句
        names = list(states)
        shown = names[-carry.OVERVIEW_MAX :]
        ok = all(f"- [{carry.STATE_WORD[states[x]]}] {x}：" in text for x in shown)
        ok = ok and (len(names) <= carry.OVERVIEW_MAX or f"更早的 {len(names) - len(shown)} 项没列" in text)
        ok = ok and carried["current"] == cur
        count("overview", ok, f"第 {n} 刀")
        back: dict[str | None, str] = {}

        def read(item: str | None, notes: Any = notes, rows: Any = rows, back: dict[str | None, str] = back) -> str:
            """show list=notes（可加 item）读回来的东西；一刀之内每个事项只读一次。"""
            if item not in back:
                got = carry.listed("notes", notes, rows, item=item)
                back[item] = json.dumps(got if item is None else got.get("item") or {}, ensure_ascii=False)
            return back[item]

        listed_names = set(carry.listed("notes", notes, rows)["items"]) if notes else set()
        for x in names:  # 进度这一类的单元：每个事项此刻的状态
            where = "direct" if x in shown else "one_show"
            if where == "one_show" and f"{x}（{carry.STATE_WORD[states[x]]}）" not in listed_names:
                where = "lost"
            by_class["进度"][where] += 1
            count("reachable", where != "lost", f"事项 {x} 的状态")
            count("all_direct", where == "direct")
        # 1、2、8. 状态单元：在场，或者留了句柄读得回
        hint = "show list=notes" in text
        for u in live:
            if u.mark in text:
                where = "direct"
            elif not hint:
                where = "lost"
            elif u.col == "constraints":
                where = "one_show" if u.mark in read(None) else "lost"
            else:
                where = "lost" if u.mark not in read(u.item) else "one_show" if u.item in shown else "two_shows"
            by_class[u.cls][where] += 1
            count("reachable", where != "lost", f"{u.col} {u.mark}")
            count("all_direct", where == "direct")
            if shape.strict and kind != "topic" and (u.col == "constraints" or (cur is not None and u.item == cur)):
                count("current_direct", where == "direct", f"{u.col} {u.mark}")
        # 6. 一笔笔记都没有：操作清单的尾部在场；最近几对调用的原文在场（预算装不下的题型：那条命令的编号在场，
        #    原文按编号读得回）
        if not notes and execs:
            tail = execs[-int(p["activity_tail"]) :]
            count("mechanical", "## 最近的操作" in text and all(f" {x} " in text for x in tail), "操作清单")
            for x in execs[-int(p["recent_pairs"]) :]:
                there = led.outputs[x].split()[1] in text
                count("mechanical", there or (not shape.strict and f" {x} " in text), f"最近的原文 {x}")
        # 7. ⑧ 里操作清单的序号与 show list=activity 翻到的是同一条
        numbered = [
            (int(h[0]), h[1])
            for h in (ln.split() for ln in text.splitlines())
            if len(h) > 2 and h[0].isdigit() and h[1].startswith("a_")
        ]
        if numbered:
            lo, hi = min(i for i, _ in numbered), max(i for i, _ in numbered)
            page = carry.listed("activity", notes, rows, rng=(lo, hi))["rows"]
            at = {int(x.split()[0]): x.split()[1] for x in page}
            for i, aid in numbered:
                count("numbering", at.get(i) == aid, f"序号 {i} {aid}")
        # 8. 没有当前事项：最后一笔里留下的下一步、在途的事、疑问照样直接在场（写得合规矩的题型）
        if shape.strict and cur is None and notes:
            at_note = max(i for i, (_, a) in enumerate(led.events[:k]) if a["class"] != "exec")
            for u in live:
                if u.born == at_note and u.col in carry.LATEST:
                    count("left_direct", u.mark in text, f"{u.col} {u.mark}")
        # 9. 命令按工作对象分段，与真值一致：收束了的各段（一条命令都没有的段不列）、还没记的一段
        runs: list[list[str]] = [[]]
        for aid, a in led.events[:k]:
            if a["class"] == "exec":
                runs[-1].append(aid)
            else:
                runs.append([])
        want = [_foci(led, r) for r in runs[:-1] if r]
        got = [c.get("foci", []) for c in carry.listed("activity", notes, rows)["segments"]]
        count("focus", got == want, f"第 {n} 刀 收束了的各段")
        tail = _foci(led, runs[-1])
        said = ("（这一段里，" in text) == bool(tail) if "## 最近的操作" in text else True
        count("focus", carried.get("focus", []) == tail and said, f"第 {n} 刀 还没记的一段")
    return {"tally": tally, "by_class": by_class, "lost": lost}


def _permille(a: int, b: int) -> int:
    return 1000 if b == 0 else a * 1000 // b


def readout(params: Mapping[str, Any] | None = None, shapes: Sequence[Shape] = SHAPES) -> dict[str, Any]:
    """全部题型、全部种子的读数。params：h4.carry 的参数（缺省取火清单里此刻那一版，当它开着）。"""
    f = fire(carry.FIRE)
    p = dict(params) if params is not None else {**f["params"], "on": True}
    out: dict[str, Any] = {
        "rule": RULE,
        "fire": {"id": f["id"], "ver": f["ver"]},
        "params": {k: p[k] for k in PARAMS},
        "shapes": {},
    }
    total: dict[str, list[int]] = {g: [0, 0] for g in (*GATES, "all_direct")}
    lost: list[str] = []
    for shape in shapes:
        mine: dict[str, list[int]] = {g: [0, 0] for g in (*GATES, "all_direct")}
        classes = {c: {"direct": 0, "one_show": 0, "two_shows": 0, "lost": 0} for c in CLASSES}
        for seed in range(shape.seeds):
            got = probe(shape, seed, p)
            for g, (a, b) in got["tally"].items():
                mine[g][0] += a
                mine[g][1] += b
                total[g][0] += a
                total[g][1] += b
            for c, d in got["by_class"].items():
                for k, v in d.items():
                    classes[c][k] += v
            lost += got["lost"]
        out["shapes"][shape.name] = {
            "seeds": shape.seeds,
            **{g: {"ok": a, "of": b, "permille": _permille(a, b)} for g, (a, b) in mine.items()},
            "classes": classes,
        }
    out["total"] = {g: {"ok": a, "of": b, "permille": _permille(a, b)} for g, (a, b) in total.items()}
    out["failures"] = lost[:20]
    return out


PASSED = "边界探针：记下的状态换窗后都在或读得回，直接在场的占比不比初值低"


def awaited(now: Mapping[str, Any], base: Mapping[str, Any]) -> bool:
    """此刻的火是不是初值里预告的下一版（初值的 `awaiting.fire`）。

    火的版本在被量的一侧，初值在量具的一侧，两样不许同一个改动里动：没有这一栏，火一升版这一步就红，而初值又
    不能跟着改。所以升版之前先单独提一份量具改动，在初值里预告下一版是哪一版；被量的改动合进来之后这一步照过
    （必须满分的各条照查，直接在场的占比照样不许比初值低，只是“火与初值不同”不算错），再单独提一份量具改动
    按新版重记初值、去掉预告。预告的只有火的版本：数法与探针用的参数变了，照旧是初值作废。"""
    nxt = (base.get("awaiting") or {}).get("fire")
    return nxt is not None and now["fire"] == nxt and now["fire"] != base.get("fire")


def gate(now: Mapping[str, Any], base: Mapping[str, Any]) -> list[str]:
    """不过门的各条（空即过）。"""
    bad = []
    for g in GATES:
        t = now["total"][g]
        if t["ok"] != t["of"]:
            bad.append(f"{g}：{t['ok']}/{t['of']}（必须全部满足）")
    for k in ("rule", "fire", "params"):
        if now[k] != base.get(k) and not (k == "fire" and awaited(now, base)):
            bad.append(f"{k} 与初值不同（{base.get(k)} → {now[k]}）：初值作废，单独提一份量具改动重记")
    if not bad:
        for name, sh in now["shapes"].items():
            was = (base.get("shapes") or {}).get(name)
            if was is None:
                bad.append(f"题型 {name} 不在初值里")
            elif sh["all_direct"]["permille"] < was["all_direct"]["permille"]:
                bad.append(
                    f"{name}：直接在场的占比降了（{was['all_direct']['permille']}‰ → {sh['all_direct']['permille']}‰）"
                )
    return bad + [f"  例：{x}" for x in now["failures"][:8]] if bad else []


def table(r: Mapping[str, Any]) -> str:
    cols = (*GATES, "all_direct")
    head = {
        "current_direct": "当前在场",
        "reachable": "读得回",
        "deterministic": "确定",
        "within_budget": "预算内",
        "overview": "一览一致",
        "mechanical": "没笔记",
        "numbering": "序号一致",
        "left_direct": "留下的在",
        "focus": "对象一致",
        "all_direct": "全部在场",
    }
    lines = [
        f"边界探针 第 {r['rule']} 版数法；{r['fire']['id']}@{r['fire']['ver']}，"
        f"落地预算 {r['params']['landing_chars']} 字",
        "题型        种子  " + "  ".join(f"{head[c]:>6}" for c in cols),
    ]
    for name, sh in [*r["shapes"].items(), ("合计", {"seeds": "", **r["total"]})]:
        cells = "  ".join(f"{sh[c]['permille']:>5}‰" if sh[c]["of"] else "     —" for c in cols)
        lines.append(f"{name:<8}  {sh['seeds']!s:>4}  {cells}")
    lines.append("四类状态单元的去向（直接在场 / 一次读回 / 两次读回 / 丢）：")
    for name, sh in r["shapes"].items():
        cells = "  ".join(
            f"{c} {d['direct']}/{d['one_show']}/{d['two_shows']}/{d['lost']}" for c, d in sh["classes"].items()
        )
        lines.append(f"{name:<8}  {cells}")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None, out: Callable[[str], None] = print) -> int:
    ap = argparse.ArgumentParser(prog="paoding_eval.bianjie", description=(__doc__ or "").split("\n")[0])
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--write", type=Path)
    ap.add_argument("--check", type=Path)
    ns = ap.parse_args(argv)
    r = readout()
    if ns.write:
        why = json.loads(ns.write.read_text(encoding="utf-8")).get("why", "") if ns.write.exists() else ""
        doc = {**{k: v for k, v in r.items() if k != "failures"}, "why": why}
        ns.write.write_text(json.dumps(doc, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        out(f"写了 {ns.write}" + ("" if why else "（why 要手填）"))
        return 0
    if ns.check:
        base = json.loads(ns.check.read_text(encoding="utf-8"))
        bad = gate(r, base)
        if bad:
            out("边界探针没过：\n" + "\n".join(bad))
            return 1
        out(
            PASSED
            + (f"；火已是初值里预告的 {r['fire']['id']}@{r['fire']['ver']}，初值等重记" if awaited(r, base) else "")
        )
        return 0
    out(json.dumps(r, ensure_ascii=False, indent=1, sort_keys=True) if ns.json else table(r))
    return 0


if __name__ == "__main__":
    sys.exit(main())
