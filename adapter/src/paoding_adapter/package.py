"""任务包渲染与留档（§3.4.2，HMI H4）。

顺序：① 角色提示 ② 题目简报 ③ 锦囊索引 ④ 节点清单 ⑤ 状态 ⑥ 焦点 ⑦ 限额。
①到④同题内只追加不改写，是稳定前缀：确定性键序，不放时间戳、随机 id、当前时间。
①到⑤经“追加系统提示”注入，⑥⑦作为首条用户消息，所以同一 as_of_seq 下并发启动的会话系统前缀逐字节相同。

④只列节点 id 与 title，按创建顺序；等级与状态这类每次都变的东西放在⑤。
整个任务包以确定性 JSON 登记为 authored 类 Artifact，producer.session 即租约 id（会话令牌决定）。
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from paoding_fenjue.contract import View, current, for_problem
from paoding_graph.contract import State, as_of_seq, intent_status, node_levels, spawns

from .carry import params_of as carry_params
from .situation import Situation

PROMPTS = Path(__file__).resolve().parents[2] / "prompts"
PROMPTS_ASSET = "adapter/prompts"  # 火的清单里提示词资产的名字前缀（相对仓库根）
MEDIA_TYPE = "application/vnd.paoding.task-package+json"


def _j(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


@dataclass(frozen=True)
class Rendered:
    package: dict[str, Any]  # TaskPackage 的内容形态（各段正文就地给出，留档时整体登记）
    system: str  # ①–⑤：追加系统提示
    user: str  # ⑥⑦：首条用户消息
    prefix: str = ""  # ①–④：同题内只追加的稳定前缀

    def as_bytes(self) -> bytes:
        return _j(self.package).encode()


ACCESS_NOTE = (
    "- request_access：需要访问授权范围之外的外部地址时，调用它申请，写明为什么需要（target 写 host:port）。"
    "申请不是授权：granted 才能连，pending 先做别的，denied 就别再要这个地址。不要猜别的地址或换端口重试。"
    "本任务开始时没有任何出站权限。\n"
)
# 做完模型（h1.solo@3）：开题时题面里的地址已经批了、包源按档位放行，能访问哪些写在处境里，不是“没有任何出站权限”
ACCESS_NOTE_CONT = (
    "- request_access：处境里没列的外部地址，调用它申请，写明为什么需要（target 写 host:port）。"
    "申请不是授权：granted 才能连，pending 先做别的，denied 就别再要这个地址。不要猜别的地址或换端口重试。\n"
)


KB_NOTE = (
    "- kb_search / kb_read：查人导入的资料（手册、说明、笔记）。kb_search 返回段落编号、资料名、位置与开头几句；"
    "kb_read 读整段，并返回这段的编号。资料里写的是人给的说法，不是你在这次任务里验证过的事实，"
    "能用 exec 核实的照样去核实。"
)
KB_CITE = {  # 形态清单的 kb_cite：资料段落在这个形态里能不能引
    "refs": "只能引资料的主张，在交付里把 kb_read 返回的编号填进 refs，页面会标成“引用了资料”。\n",
    "grounds": "资料段落的编号不能当论断的 grounds（只认执行记录与材料），拿它找方向，再用 exec 取证。\n",
}


def role_prompt(
    role: str,
    access: bool = False,
    kb: bool = False,
    pid: str | None = None,
    gf: View | None = None,
    continuous: bool = False,
    sub: bool = False,
) -> str:
    """提示词按这个席位的会话形态（功法 H1 的清单，paoding_fenjue）拼：清单列出几份提示词文件，按序以空行相接。
    三段式是公共段加角色段；独行（开放道，docs/design/open-lane/ §4.1）只有自己一份，因为公共段讲的是“把答案交给
    判官比对”，开放道没有判官。
    access：运行时扩权开着、会话有 request_access 工具时（设计 docs/design/runtime-grants/ §6.2）补一段。
    kb：任务有可用资料、会话有 kb_search / kb_read 时（资料库第二期）补一段，接在 access 那段之后。
    两段都插在第一份文件里清单 insert_after 所指那一行（工具清单的最后一行）之后。
    pid：这道题若在 H1 上分在常设留出（F5），用留出的那团火的形态。
    gf：这道题开题时的那一版功法（FJ6）；提示词原文按那一版清单里的 sha256 从功法存档取，所以提示词文件
    后来改了，在跑的题拿到的仍是开题时那一份。不给就用此刻的功法。
    continuous：做完模型的求解会话（任务级环境上，执行模型重做 17 §5）：用形态里 continuous 那一层覆盖的提示词
    文件，扩权那段换成不说“没有任何出站权限”的一句。处境的占位由 render 填。
    sub：子任务（体质修炼 011）用 continuous 里 sub 那一层的提示词文件。"""
    gf = gf or current()
    f = overlay(gf.form(role, pid), continuous, sub)
    first, *rest = [gf.asset(f["ref"], f"{PROMPTS_ASSET}/{n}").decode("utf-8") for n in f["prompt"]["files"]]
    if access or kb:
        at = first.index("\n", first.index(f["prompt"]["insert_after"])) + 1
        acc = ACCESS_NOTE_CONT if continuous else ACCESS_NOTE
        note = (acc if access else "") + (KB_NOTE + KB_CITE[f["kb_cite"]] if kb else "")
        first = first[:at] + note + first[at:]
    return "\n".join([first, *rest])


def overlay(form: Mapping[str, Any], continuous: bool, sub: bool = False) -> dict[str, Any]:
    """会话形态加上做完模型那一层（h1.solo@3 的 continuous：提示词、焦点、复述、轮数）。没有那一层或不是做完模型的
    会话：原样。会话运行器与任务包用同一个函数，两边看到的形态不会不一致。
    sub：子任务（体质修炼 011；h1.solo@7 起 continuous 里有 sub 那一层：提示词、复述、以写回收尾）再叠一层。"""
    if continuous and isinstance(form.get("continuous"), dict):
        cont = form["continuous"]
        layer = cont.get("sub") if sub and isinstance(cont.get("sub"), dict) else {}
        return {**form, **cont, **layer}
    return dict(form)


def _no() -> bool:
    return False


def surface(
    gf: View,
    role: str,
    pid: str | None = None,
    *,
    task_env: bool = False,
    sub: bool = False,
    grants: Callable[[], bool] = _no,
    kb: Callable[[], bool] = _no,
) -> tuple[dict[str, Any], tuple[str, ...]]:
    """一个会话的形态与工具面：功法 H1 的形态（叠上做完模型与子任务那两层）、H3 的基础工具面。会话运行器与分量账
    （评测台的 fenliang，焚决 22 第 4 节）用同一个函数，两边算的是同一个东西。
    task_env：任务级环境上的会话（做完模型）；sub：子任务（体质修炼 011）。
    grants、kb：运行时扩权开着没有、这道题有没有可检索的资料；形态把工具面写死（fixed_tools）时不问。
    接续工具（h3.base@6 的 carry_tool，焚决 22 第 5 节）只在做完模型那一层、且这一版功法的 h4.carry 开着时给：
    关着（缺省）时工具面与分量一字不变。"""
    shape = gf.form(role, pid)
    cont = task_env and isinstance(shape.get("continuous"), dict)
    shape = overlay(shape, cont, sub=sub)
    tools: tuple[str, ...] = tuple(shape["tools"])
    face = gf.params("H3", "h3.base")
    if task_env:  # 后台任务、环境现状、求助：只有任务级环境上的做完模型会话有（h3.base@3）
        tools = (*tools, *(t for t in face.get("continuous", ()) if t not in tools))
    if sub:  # 子任务（h3.base@5 的 sub）：不交付、不求助、不再分，多一样写回
        cut = face.get("sub") or {}
        tools = tuple(t for t in tools if t not in cut.get("drop", ()))
        tools += tuple(t for t in cut.get("add", ()) if t not in tools)
    fixed = bool(shape.get("fixed_tools"))  # 工具面由形态写死：不追加申请工具与资料工具
    if not fixed and grants():  # 运行时扩权开着才给申请工具
        tools += (face["grant_tool"],)
    if not fixed and kb():  # 知识选项不是“不用”、范围里有可检索的资料
        tools += tuple(gf.params("H3", "h3.kb")["tools"])
    dropped = (face.get("sub") or {}).get("drop", ()) if sub else ()  # 子任务那一层去掉的（h3.base@7 去掉接续）
    if (
        not fixed
        and cont
        and face.get("carry_tool")
        and carry_params(gf) is not None
        and face["carry_tool"] not in dropped
    ):
        tools += (face["carry_tool"],)
    return shape, tools


def sub_brief(sub: Mapping[str, Any]) -> str:
    """子任务的那一段（体质修炼 011，17 §8.5）：主循环交给它的是哪一项、交代、分到的钱与时间、在哪个目录做。
    接在题目简报后面：原话、计划、授权范围都在上面，子任务看得到整道题，只做这一项。"""
    wall = f"，给你 {int(sub['wall_s']) // 60} 分钟" if sub.get("wall_s") else "，时间跟任务的时限走"
    if sub.get("pooled"):  # 多题并行（焚决 26 QY6）：一件一个子任务，钱是系统从题的钱池里分的
        return "\n".join(
            [
                "",
                f"你是子任务 {sub['id']}：主循环把题里的一件交给你——{sub.get('title') or ''}",
                f"主循环的交代：{sub['brief']}",
                f"系统从题的钱池里分给你 {sub['usd_milli'] / 1000:.2f} 美元{wall}。"
                f"你的工作目录是 /workspace/sub/{sub['item']}。",
                "只做这一件。别的件此刻多半有别的子任务在做：不要去开、重启、提交别的件的环境、实例与答案。"
                "做出来了用 writeback 标 done，写一句结论与留档编号；"
                "做不下去标 stuck，写清做到哪、卡在哪、下一步该试什么。",
            ]
        )
    return "\n".join(
        [
            "",
            f"你是子任务 {sub['id']}：主循环把计划里的第 {sub['item']} 项交给你——{sub.get('title') or ''}",
            f"主循环的交代：{sub['brief']}",
            f"分给你 {sub['usd_milli'] / 1000:.2f} 美元{wall}。你的工作目录是 /workspace/sub/{sub['item']}。",
            "只做这一项。做出来了用 writeback 标 done，写一句结论与留档编号；做不下去标 stuck，写清卡在哪、缺什么。"
            "计划里别的项不归你：看得到，不要去做。",
        ]
    )


def problem_brief(state: State, pid: str, statement: str, judges_cfg: dict[str, Any]) -> str:
    p = state["problems"][pid]
    if p["goal"]["accept"] == "open":
        return open_brief(state, pid, statement)
    judges = [{"judge_id": j, "grade": judges_cfg.get(j, {}).get("grade")} for j in sorted(p["judges"])]
    return "\n".join(
        [
            f"题目：{p['title']}",
            "题面：",
            statement.rstrip(),
            f"目标：{p['goal']['statement']}",
            f"目标判据：{_j(p['goal']['check'])}，候选上限 {p['goal']['max_attempts']}",
            f"授权范围：{_j(p['scope'])}",
            f"可用判官：{_j(judges)}",
        ]
    )


PLAN_WORDS = {"todo": "没开始", "doing": "在做", "done": "已完成", "stuck": "卡住"}


def open_brief(state: State, pid: str, statement: str) -> str:
    """开放道的题目简报（open-lane §3.2、§4）：原话、材料编号、必做自检项、授权范围。没有判据与判官。"""
    p = state["problems"][pid]
    o = p["origin"]
    lines = [
        f"题目：{p['title']}",
        "原话：",
        statement.rstrip(),
        f"目标：{p['goal']['statement']}",
        "完成方式：开放道。没有判官，也没有标准答案；做完用 deliver 交付，附上证据、自检与没验证的部分。",
        f"材料编号（可作 refs）：原话 {o['statement_ref']}"
        + (f"；参考材料 {'、'.join(o['materials'])}" if o["materials"] else ""),
    ]
    checks = p["goal"].get("self_checks") or []
    if checks:
        lines.append("必做自检项（交付前逐条做，结果如实写进 self_check，item 填编号）：")
        lines += [f"- {c['id']}：{c['text']}" for c in checks]
    lines.append(f"授权范围：{_j(p['scope'])}")
    rows = p.get("plan") or []
    if rows:
        # 计划（体质修炼 010，17 §9.2）：前面的会话列的那一份，接着它做；只在列过计划的做完模型的题上有
        lines.append("当前的计划（前面的会话列的；接着它做，用 plan 更新）：")
        # 交给子任务、还没做完的项（体质修炼 011）标出来：主循环换届后不重复它们的活
        busy = {int(x["item"]): x["id"] for x in spawns(state, pid) if x["state"] in ("pending", "running")}
        lines += [
            f"- 第 {x['id']} 项 [{PLAN_WORDS[x['state']]}] {x['title']}"
            + (f"：{x['note']}" if x["note"] else "")
            + (f"（交给了子任务 {busy[int(x['id'])]}，还没写回）" if int(x["id"]) in busy else "")
            for x in rows
        ]
    ups = p.get("follow_ups") or []
    if ups:
        # 追问（地图 Q31）：人看过上一轮交付之后写的话。最新那条就是这一轮要回答的；上一轮的工作区与笔记已接力过来
        ds = {d["id"]: d for d in p.get("deliveries") or []}
        last = ds.get(ups[-1]["after_delivery"]) or {}
        lines.append("这是追问之后的一轮。上一轮交付（你或前一个会话交的）：")
        lines.append(_j({k: last[k] for k in ("id", "outcome", "answer", "unverified", "needs") if k in last}))
        lines.append("人的追问（按时间，最后一条是这一轮要回答的）：")
        lines += [f"- {u['text']}" for u in ups]
        lines.append("这一轮做完同样用 deliver 交付：交的是回答追问之后的完整结果，不只是增量。")
    return "\n".join(lines)


def review_brief(state: State, pid: str, statement: str, did: str) -> str:
    """复核会话的题目简报（open-lane §3.6，体质修炼 002）：原话、必做自检项，与要复核的那次交付的全文——主张与
    自检按序号列出（review 里的 claim、check 就是这些序号），依据编号原样给出，会话用 show 去读。"""
    p = state["problems"][pid]
    d = next(x for x in p.get("deliveries") or [] if x["id"] == did)
    lines = [
        f"题目：{p['title']}",
        "原话：",
        statement.rstrip(),
        f"目标：{p['goal']['statement']}",
        "完成方式：开放道，没有判官。你复核的是另一个会话交的结果，做完用 review 交回读数。",
    ]
    checks = p["goal"].get("self_checks") or []
    if checks:
        lines.append("题目要求的必做自检项：")
        lines += [f"- {c['id']}：{c['text']}" for c in checks]
    lines.append(f"要复核的交付 {did}（outcome={d['outcome']}）：")
    if d.get("answer"):
        lines.append(f"答案：留档 {d['answer']}（用 show 读）")
    lines.append("主张（claim 序号：内容；依据）：")
    lines += [f"- {i}：{c['text']}；依据 {_j(c.get('refs') or [])}" for i, c in enumerate(d["claims"])] or ["（无）"]
    lines.append("自检（check 序号：查了什么；结果；依据）：")
    lines += [
        f"- {i}：{c['what']}；{c['result']}；依据 {_j(c.get('refs') or [])}"
        + (f"；对应 {c['item']}" if c.get("item") else "")
        for i, c in enumerate(d["self_check"])
    ] or ["（无）"]
    if d.get("unverified"):
        lines.append("交付自己说没验证的：")
        lines += [f"- {u}" for u in d["unverified"]]
    lines.append(f"授权范围：{_j(p['scope'])}")
    return "\n".join(lines)


def memory_notes(state: State, pid: str) -> str:
    """开题时随召回清单登记的叙述（v1.5，01-memory §4）：排除路径、花费画像，以及消融臂 recall_noverify
    里不复核的事实。它们是叙述或估值，不是节点，不能作前提；复核过的召回事实在④里，是本题自己的节点。
    没有召回清单的题这里是空串，③与旧版逐字节相同。"""
    notes = (state["problems"][pid].get("recall") or {}).get("notes") or []
    if not notes:
        return ""
    return "\n记忆（叙述，未在本题复核；上次在同一环境的情形，可能已变）：\n" + _j(notes)


def listing(state: State, pid: str) -> str:
    nodes: list[Mapping[str, Any]] = [
        *[f for f in state["facts"].values() if f["problem_id"] == pid],
        *[i for i in state["intents"].values() if i["problem_id"] == pid],
    ]
    nodes.sort(key=lambda n: int(n["id"][2:]))
    return "\n".join(f"{n['id']} {n['title']}" for n in nodes) or "（暂无）"


def status(state: State, pid: str, budget: Mapping[str, Any]) -> str:
    lv = node_levels(state, pid)
    facts = {fid: lv.get(fid) for fid, f in state["facts"].items() if f["problem_id"] == pid}
    intents = {iid: intent_status(state, pid, iid) for iid, i in state["intents"].items() if i["problem_id"] == pid}
    intents = {k: v for k, v in intents.items() if v != "open"}  # 只列非默认状态，⑤随图增长尽量慢
    b = {k: budget.get(k, {}).get("usd_milli") for k in ("cap", "spent", "reserved")}
    return _j({"levels": facts, "intents_not_open": intents, "budget_usd_milli": b})


def render(
    state: State,
    pid: str,
    lease: Mapping[str, Any],
    *,
    statement: str,
    judges_cfg: dict[str, Any],
    budget: Mapping[str, Any],
    kits: list[dict[str, Any]] | None = None,
    focus: dict[str, Any] | None = None,
    limits: dict[str, Any] | None = None,
    continuous: bool = False,
    situation: Situation | None = None,
    sub: Mapping[str, Any] | None = None,
) -> Rendered:
    """continuous、situation：做完模型的求解会话（17 §5）。形态取 continuous 那一层，提示词里“你的处境”一节由
    situation 渲染（每一项都是系统实际执行的值）。处境随会话变（花了多少、还剩多少），所以这种会话的①不是同题内
    稳定的前缀；做完模型一道题通常只有一个长会话，代价可以接受。"""
    role = lease["kind"]
    gf = for_problem(state["problems"].get(pid))  # 这道题开题时的那一版功法（FJ6）
    # 会话形态（功法 H1，分在常设留出的题用留出的那团）：焦点里带什么、默认复述哪句
    shape = overlay(gf.form(role, pid), continuous, sub is not None)
    kit_index = sorted(
        ({"name": k["name"], "description": k["description"], "path": k["path"]} for k in (kits or [])),
        key=lambda k: k["name"],
    )
    focus = dict(focus or {})
    focus.setdefault("premises", [])
    focus.setdefault(
        "hints", sorted(h for h, x in state["hints"].items() if x["problem_id"] == pid and not x.get("closed"))
    )
    if "intent" in shape["focus"]:  # 三段式的 explore：推进哪个 Intent
        focus.setdefault("intent", lease["target"])
        it = state["intents"][lease["target"]]
        focus.setdefault("restate", f"推进 Intent {lease['target']}：{it['title']}")
    if "relay" in shape["focus"]:  # 独行：第几个接力的会话（open-lane §3.2）；前面的会话留下的笔记在工作区 NOTES.md
        earlier = [l for l in state["leases"].values() if l["problem_id"] == pid and l["kind"] == role]
        focus.setdefault("relay", len([l for l in earlier if l["id"] != lease["id"]]) + 1)
    if "delivery" in shape["focus"]:  # 复核会话：核哪一次交付（体质修炼 002）
        focus.setdefault("delivery", lease["target"])
    focus.setdefault("restate", shape["restate"])
    hint_text = [{"id": h, "text": state["hints"][h]["text"]} for h in focus["hints"]]
    tools = (limits or {}).get("tools", ())
    rp = role_prompt(role, "request_access" in tools, "kb_search" in tools, pid, gf, continuous, sub is not None)
    sections = [
        (
            "① 角色",
            situation.fill(rp) if situation is not None else rp,
        ),
        (
            "② 题目",
            review_brief(state, pid, statement, lease["target"])
            if shape["ends_on"] == "review"
            else problem_brief(state, pid, statement, judges_cfg) + (sub_brief(sub) if sub is not None else ""),
        ),
        ("③ 锦囊", _j(kit_index) + memory_notes(state, pid)),
        ("④ 节点", listing(state, pid)),
    ]
    # 段间空行放在下一段的开头：这样①–④的字节在只追加节点时恰好是后一个包的前缀（3.4.5 的 5）
    prefix = "\n".join(f"# {h}\n{t.rstrip()}\n" for h, t in sections)
    st = status(state, pid, budget)
    system = prefix + f"\n# ⑤ 状态\n{st}\n"
    shown = {**focus, **({"hint_text": hint_text} if hint_text else {})}
    shown.pop("restate")  # 复述放在最末一行（⑥的 restate）
    user = f"# ⑥ 焦点\n{_j(shown)}\n\n# ⑦ 限额\n{_j(limits or {})}\n\n任务：{focus['restate']}\n"
    package = {
        "role_prompt": sections[0][1],
        "problem_brief": sections[1][1],
        "kit_index": kit_index,
        **({"memory_notes": sections[2][1]} if sections[2][1] != _j(kit_index) else {}),
        "listing": sections[3][1],
        "status": st,
        "focus": focus,
        "limits": limits or {},
        "as_of_seq": as_of_seq(state),
        "task_id": lease["id"],
        "role": role,
    }
    return Rendered(package, system, user, prefix)


def common_prefix_ratio(a: str, b: str) -> float:
    """b 与 a 的公共前缀占 a 的字节比例。遥测读数，不设阈值（异议 002 第 3 项裁决）。"""
    x, y = a.encode(), b.encode()
    n = 0
    for n, (p, q) in enumerate(zip(x, y, strict=False)):  # noqa: B007  n 在循环后使用
        if p != q:
            break
    else:
        n = min(len(x), len(y))
    return n / len(x) if x else 1.0
