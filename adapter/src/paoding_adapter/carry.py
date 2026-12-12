"""接续：账即记忆（焚决 24；功法 H4 的 h4.carry@4，缺省关。@2 是第一版账即记忆，r9 跑的是把它置开的 @3；
@4 是 r9 之后改的一版，见设计 24 第 13 节末尾。更早的 @1 是焚决 22 第 5 节的压缩接续带锚）。

记忆不在窗口里，在账里；窗口只是账的一份缓存。三样东西合起来：

- **进度账**：模型随时用 checkpoint 记一小笔（哪个事项、做到哪、新确认的事实各带留档编号、排除的路、运行中才知道的
  约束、下一步）。每一笔核过编号之后登记为 authored 类留档，parents 指上一笔，成链；`fold` 把链按事项归拢成现状。
- **活动清单**：账里每份执行类留档本来就带出处（命令、退出码、起止时刻）。`activity` 把它们投影成每条命令一行，
  模型一个字不用写；一笔笔记收束它之前的那一段（`segments`）。
- **确定性接续**：换窗口时新窗口的“⑧ 接续”一节由 `project` 从上面两样加现状（后台任务、工作区目录、上一窗最后几对
  调用）拼出来。不调模型；同样的入参逐字节同样的结果；按落地预算装，装不下的留编号，show 读得回。

- **手上的工作对象**（@4）：每条命令连过的目标本来就在执行留档的出处里。`focus_of` 把它们归成“这一次调用时手上
  是哪一个对象”，活动清单据此说清楚一段命令各落在哪，不靠模型给事项起的名字。

- **各记各的账**（参数 per_worker，@6）：题里同时有几个会话在干活时（多题并行：主循环与各件的子任务），一方只看
  自己名下的命令与笔记。一条命令是哪条租约跑的，从登记它的那条事件的幂等键读（`exec_key`、`ran_by`）；一方是哪些
  租约，从账里的子任务表读（`sides`）。没有这个参数的版本照旧按题取。

这里只放纯函数：参数、三条线、笔记的栏目与核对、归拢、活动清单、工作对象、投影、登记的接续包。什么时候换窗口在
会话运行器（session.py）；checkpoint、show 的两种列法、到线之后拦下工具调用在 tools.py。体质零行：线读运行流水的
turn 行（端点代理不动），接续不换租约、不释放、不加事件种类；笔记与接续包走求解席位已有的 register_artifact。
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any, NamedTuple

from paoding_fenjue.contract import View

FIRE = "h4.carry"
MEDIA_TYPE = "application/vnd.paoding.carry-package+json"
NOTE_MEDIA = "application/vnd.paoding.carry-note+json"
# 已确认的事实能引的留档类别：与交付主张同一组（内核 deliver.CLAIM_ADMISSIBLE）。模型写的 authored 不算证据
ADMISSIBLE = ("exec", "input", "knowledge")
ADDS = ("confirmed", "ruled_out", "constraints")  # 累加的栏：一笔只写新增的
LATEST = ("in_flight", "next", "open")  # 取最新的栏：给了就整栏覆盖（空列表即清掉），没给就保留
# 模型常写错的栏名 → 正名（r9 里两次把在途的事写成 in_progress，整笔被退）。只认这里列的；别的多出来的栏照旧退回
ALIASES = {"in_progress": "in_flight"}
COLUMNS = (*ADDS, *LATEST)
STATES = ("doing", "done", "dropped")
STATE_WORD = {"doing": "在做", "done": "做完", "dropped": "放下"}
KINDS = ("topic", "soft", "hard", "start")  # 换窗的来由：切题、软线后记了一笔、硬线、新起的会话接上
SWITCHING = "window_switch"  # 到线之后、或定了要换窗之后，工具端拦下一次调用时返回里的 code（那次调用没有执行）
NOT_RUN = "这次调用没有执行。"  # 到硬线、拦下调用请模型先记一笔时，这句放在参数 ask 那句话前面
# 拦着等换窗的那次调用回的话；参数 held 没写时（@4 之前的清单）用它
HELD = (
    "系统正在换窗口，这次调用没有执行。直接结束这一轮；新窗口带着进度账与工作区接着做，还要做这一步就在那里重新调用。"
)
ITEM_MAX = 48  # 事项短名至多这么多字
TEXT_MAX = 1000  # 一条至多这么多字（与交付的单条上限同一个数）
LIST_MAX = 32  # 一栏至多这么多条
REFS_MAX = 16
LISTING_MAX = 200  # 工作区目录至多列这么多条
LISTING_DEPTH = 3  # 往下看几层；点开头的目录（.venv、.git……）列出不进
CMD_CHARS = 120  # 活动清单里命令首行至多这么多字
LINE_CHARS = 240  # ⑧ 里一条笔记至多这么多字（全文在进度账里，show list=notes 读得回）
OVERVIEW_MAX = 48  # 事项一览至多列这么多项
LEDGER_LISTS = ("activity", "notes")  # show 的两种列法：操作清单与进度账（开着才有，焚决 24 第 5.5 节）
LEDGER_ROWS = 60  # show list=activity 一次至多给这么多行
UNRUN_MAX = 3  # 换窗前拦下没执行的调用，新窗口里至多列这么多次（最近的）
FOCUS_TOP = 4  # 一段命令按工作对象分，至多点名这么多个，其余并成一项
# 随工具返回对模型说的几种话，运行流水的 tool 行记下是哪一种（只记枚举值）：软线提醒、换了工作对象的提醒、
# 到硬线拦下调用请它先记一笔、拦着等换窗
TOLD = ("soft", "moved", "ask", "held")
SPANNED = "不是同一件事的分开记：一件一个事项名，各记各的事实与下一步。"


def params_of(gf: View) -> dict[str, Any] | None:
    """这一版功法上 h4.carry 开着时它的参数；没有这团火或 on 不为真（缺省）时 None。"""
    try:
        p = gf.params("H4", FIRE)
    except KeyError:
        return None
    return dict(p) if p.get("on") is True else None


# ---------------------------------------------------------------- 三条线


def line(window: int, compact_at: int, p: Mapping[str, Any]) -> int:
    """按窗口算的线（token）：min(窗口 × 比例, 窗口 − 余量)，档案登记了压缩比例且参数要它时再与那条线取小。
    余量里含输出上限。没登记窗口即 0：这条线不存在，只用绝对线。"""
    if window <= 0:
        return 0
    cands = [window * int(p["window_pct"]) // 100, window - int(p["headroom_tokens"])]
    if p.get("use_compact_at") and compact_at > 0:
        cands.append(window * compact_at // 100)
    return max(0, min(cands))


def lines(window: int, compact_at: int, p: Mapping[str, Any]) -> dict[str, int]:
    """地板、软线、硬线（token，焚决 24 第 5.4 节）。三条线按绝对数定，不跟着窗口大小走：各家公开的做法里好用的
    工作区都只有几万到十万 token，窗口再大也一样。档案登记了窗口时，硬线再与按窗口算的线取小（小窗口的模型）。"""
    hard = int(p["hard_tokens"])
    by_window = line(window, compact_at, p)
    if by_window > 0:
        hard = min(hard, by_window)
    soft = min(int(p["soft_tokens"]), hard)
    return {"floor": min(int(p["floor_tokens"]), soft), "soft": soft, "hard": hard}


def on_note(size: int, state: str | None, ln: Mapping[str, int], since: int | None = None, gap: int = 0) -> str | None:
    """收到一笔笔记时要不要换窗：事项记成做完或放下、上下文不低于地板 → 切题（topic）；上下文不低于软线 →
    soft；否则不换（窗口还小、缓存还热，换了不值）。since：这个窗口是换出来的时候，它开起之后调过几次工具
    （头一个窗口是 None）；不到 gap 次不换——刚换过的窗口再换一次什么也买不到，开局本身偏大时还会原地打转。"""
    if since is not None and since < gap:
        return None
    if state in ("done", "dropped") and size >= ln["floor"]:
        return "topic"
    return "soft" if size >= ln["soft"] else None


def cli_pct(trigger: int, window: int, p: Mapping[str, Any]) -> int:
    """开着时交给 CLI 的压缩比例（百分数）：硬线之上 cli_margin_pct 个点，至多 95。让接续先到，CLI 的压缩只作兜底。"""
    at = -(-trigger * 100 // window) if window > 0 else 0
    return min(95, at + int(p["cli_margin_pct"]))


def size(row: Mapping[str, Any]) -> int:
    """一条 turn 流水这次请求的上下文有多大：输入的三段相加（没缓存的、读缓存的、写缓存的）。"""
    return sum(int(row.get(k) or 0) for k in ("in", "cache_read", "cache_write"))


# ---------------------------------------------------------------- 一笔笔记：栏目与核对


class Bad(ValueError):
    """checkpoint 的入参不合栏目：原样告诉模型，它改了重交。"""


def _texts(v: Any, col: str) -> list[str]:
    if not isinstance(v, list) or len(v) > LIST_MAX:
        raise Bad(f"{col} 是至多 {LIST_MAX} 条的文字列表")
    out = []
    for x in v:
        if not isinstance(x, str) or not x.strip() or len(x) > TEXT_MAX:
            raise Bad(f"{col} 的每条非空、不超过 {TEXT_MAX} 字")
        out.append(x.strip())
    return out


def parse(args: Mapping[str, Any]) -> dict[str, Any]:
    """checkpoint 的入参 → 一笔笔记（还没核）。只留写了的栏：累加的栏空着等于没写；取最新的栏写了空列表是清掉。
    item 不写即沿用上一笔的事项（归拢时定）。除了 item 至少要写一样。"""
    twice = sorted(a for a, c in ALIASES.items() if a in args and c in args)
    if twice:
        raise Bad(f"{twice[0]} 与 {ALIASES[twice[0]]} 是同一栏，只写 {ALIASES[twice[0]]}")
    args = {ALIASES.get(k, k): v for k, v in args.items()}
    extra = set(args) - {"item", "state", *COLUMNS}
    if extra:
        raise Bad(f"checkpoint 只收 item、state 与 {list(COLUMNS)}，多了 {sorted(extra)}")
    note: dict[str, Any] = {}
    item = args.get("item")
    if item is not None:
        name = " ".join(item.split()) if isinstance(item, str) else ""
        if not name or len(name) > ITEM_MAX:
            raise Bad(f"item 是事项的短名：非空、不超过 {ITEM_MAX} 字")
        note["item"] = name
    state = args.get("state")
    if state is not None:
        if state not in STATES:
            raise Bad(f"state 只取 {'|'.join(STATES)}")
        note["state"] = state
    raw = args.get("confirmed")
    if raw is not None:
        if not isinstance(raw, list) or len(raw) > LIST_MAX:
            raise Bad(f"confirmed 是至多 {LIST_MAX} 条的列表")
        facts = []
        for x in raw:
            if not isinstance(x, Mapping) or set(x) - {"fact", "refs"}:
                raise Bad("confirmed 的每条是 {fact, refs}")
            fact, refs = x.get("fact"), x.get("refs") or []
            if not isinstance(fact, str) or not fact.strip() or len(fact) > TEXT_MAX:
                raise Bad(f"confirmed 的 fact 非空、不超过 {TEXT_MAX} 字")
            if not isinstance(refs, list) or len(refs) > REFS_MAX or not all(isinstance(r, str) for r in refs):
                raise Bad(f"confirmed 的 refs 是至多 {REFS_MAX} 个留档编号")
            facts.append({"fact": fact.strip(), "refs": list(dict.fromkeys(refs))})
        if facts:
            note["confirmed"] = facts
    for c in ADDS[1:]:
        if args.get(c) is not None and (got := _texts(args[c], c)):
            note[c] = got
    for c in LATEST:
        if args.get(c) is not None:
            note[c] = _texts(args[c], c)
    if not set(note) - {"item"}:
        raise Bad("一笔至少写一样：state，或 confirmed、ruled_out、constraints、in_flight、next、open 里的一栏")
    return note


def check(note: Mapping[str, Any], why: Callable[[str], str | None], anchored: bool = True) -> dict[str, Any]:
    """核一笔：已确认的事实每条要带留档编号，且每个编号核得过（why(编号) 回 None）；不然这一条挪进 unverified，
    带上为什么。不丢。anchored 为假（对照臂：不要求编号、不核）时原样当已确认。"""
    confirmed: list[dict[str, Any]] = []
    unverified: list[dict[str, Any]] = []
    for f in note.get("confirmed") or []:
        bad = None
        if anchored:
            bad = "没带留档编号" if not f["refs"] else next((f"{r} {w}" for r in f["refs"] if (w := why(r))), None)
        (unverified.append({**f, "why": bad}) if bad else confirmed.append(f))
    out = {k: v for k, v in note.items() if k != "confirmed"}
    if confirmed:
        out["confirmed"] = confirmed
    if unverified:
        out["unverified"] = unverified
    return out


def ref_why(artifacts: Mapping[str, Mapping[str, Any]], pid: str, ref: str) -> str | None:
    """一个留档编号能不能当已确认事实的依据：存在、属于本题、类别可采信（与内核核交付主张同一套）。"""
    a = artifacts.get(ref)
    if a is None:
        return "不存在"
    if a.get("problem_id") != pid:
        return "属于别题"
    if a.get("class") not in ADMISSIBLE:
        return f"是 {a.get('class')} 类（只认执行留档、材料、资料）"
    return None


def note_bytes(note: Mapping[str, Any], lease: str) -> bytes:
    """登记的那一笔：确定性 JSON。lease 记下是哪个会话写的。"""
    return _j({"v": 2, "lease": lease, **note}).encode()


def notes_of(
    artifacts: Mapping[str, Mapping[str, Any]], pid: str, read: Callable[[str], bytes], mine: Mine | None = None
) -> list[dict[str, Any]]:
    """这道题的进度账：账里登记过的每一笔，按账序。read(hash) 取留档原文。读不出来的那一笔跳过（账不因它断）。
    mine：只要这一方记的（并行时各记各的，见 Mine；不给即整道题的）。"""
    out = []
    for aid, a in artifacts.items():
        if a.get("problem_id") != pid or a.get("media_type") != NOTE_MEDIA:
            continue
        if mine is not None and not mine.has(aid, a):
            continue
        try:
            doc = json.loads(read(str(a["hash"])))
        except (OSError, ValueError, KeyError):
            continue
        if isinstance(doc, dict):
            out.append({**doc, "id": aid})
    out.sort(key=lambda n: seq(n["id"]))
    return out


# ---------------------------------------------------------------- 归拢：进度账 → 现状


def fold(notes: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """把笔记链按事项归拢成现状。累加的栏按文字去重（同一句事实后写的覆盖编号；先前没核过、后来带上有效编号的，
    从未核实里拿掉）；取最新的栏取这个事项最近一次给出的值；state 取最新，没写过即在做。约束不分事项。
    current：最后一笔所在的事项还在做时是它，否则 None（上一窗收在一个做完或放下的事项上）。"""
    items: dict[str, dict[str, Any]] = {}
    constraints: list[str] = []
    cur = ""
    for n in notes:
        cur = str(n["item"]) if "item" in n else cur
        it = items.setdefault(
            cur,
            {
                "item": cur,
                "state": "doing",
                "notes": [],
                "confirmed": [],
                "unverified": [],
                "ruled_out": [],
                **{c: [] for c in LATEST},
            },
        )
        it["notes"].append(n["id"])
        if n.get("state") in STATES:
            it["state"] = n["state"]
        for f in n.get("confirmed") or []:
            it["confirmed"] = [x for x in it["confirmed"] if x["fact"] != f["fact"]]
            it["unverified"] = [x for x in it["unverified"] if x["fact"] != f["fact"]]
            it["confirmed"].append({"fact": f["fact"], "refs": list(f["refs"])})
        for f in n.get("unverified") or []:
            if not any(x["fact"] == f["fact"] for x in (*it["confirmed"], *it["unverified"])):
                it["unverified"].append({"fact": f["fact"], "refs": list(f.get("refs") or []), "why": f.get("why")})
        for t in n.get("ruled_out") or []:
            if t not in it["ruled_out"]:
                it["ruled_out"].append(t)
        for t in n.get("constraints") or []:
            if t not in constraints:
                constraints.append(t)
        for c in LATEST:
            if c in n:
                it[c] = list(n[c])
    current = cur if cur in items and items[cur]["state"] == "doing" else None
    return {"items": list(items.values()), "constraints": constraints, "current": current}


def names(folded: Mapping[str, Any]) -> list[str]:
    """现有的事项名与各自状态，一项一句（checkpoint 的返回里回显，免得同一件事前后用了两个名字）。"""
    return [f"{_name(it['item'])}（{STATE_WORD[it['state']]}）" for it in folded["items"]]


# ---------------------------------------------------------------- 各记各的账：并行时一方只看自己的（焚决 24 第 5.8 节）

EXEC_KEY = "exec"  # exec 调用的幂等键的头一段
LEAD = ""  # 主循环这一方：不带目标的租约（主循环，以及复核这些不分件的席位），与归不了的命令


def exec_key(lease: str, nonce: str, n: int) -> str:
    """exec 这一次调用的幂等键。执行层登记这条命令的留档时用的就是它（后台任务在结束时登记，用的是起它的那次调用
    的键），所以账里每条命令是哪条租约跑的读得回来（ran_by）。写法只在这里定。"""
    return f"{EXEC_KEY}:{lease}:{nonce}:{n}"


def ran_by(events: Iterable[Mapping[str, Any]], into: dict[str, str] | None = None) -> dict[str, str]:
    """执行留档各是哪条租约跑的：{留档编号: 租约}，从事件账里登记那一条的幂等键读。键不是 exec_key 的写法的
    （系统自己跑的环境清单之类）不在表里。into：接着往一张已有的表里记（会话里事件账只往后读）。"""
    out = {} if into is None else into
    for ev in events:
        if ev.get("kind") != "register_artifact":
            continue
        parts = str(ev.get("idem_key") or "").split(":")
        if len(parts) >= 4 and parts[0] == EXEC_KEY and parts[1]:
            out[f"a_{ev['seq']}"] = parts[1]
    return out


def sides(state: Mapping[str, Any], pid: str) -> dict[str, str]:
    """这道题上哪些租约是替计划里的哪一项干活的：{租约: 项}，只列子任务的租约（带目标的 solve）。不在表里的租约
    是主循环那一方。按项不按子任务编号：同一项再交出去（深做、上一个没写回就结束了），新的子任务接着那一项的账。"""
    item = {str(sp["id"]): str(sp["item"]) for sp in state["problems"][pid].get("spawns") or []}
    return {
        str(lid): item[str(l["target"])]
        for lid, l in state["leases"].items()
        if l.get("problem_id") == pid and l.get("kind") == "solve" and str(l.get("target")) in item
    }


class Mine(NamedTuple):
    """一方的账怎么筛。side：这一方（子任务是它那一项，主循环是 LEAD）；ran：ran_by 的表；leases：sides 的表。"""

    side: str
    ran: Mapping[str, str]
    leases: Mapping[str, str]

    def of(self, lease: Any) -> str:
        return self.leases.get(str(lease), LEAD) if lease else LEAD

    def has(self, aid: str, a: Mapping[str, Any]) -> bool:
        """这份留档是不是这一方的：执行留档看是哪条租约跑的，别的（笔记）看是哪个会话登记的。"""
        if a.get("class") == "exec":
            return self.of(self.ran.get(aid)) == self.side
        return self.of((a.get("producer") or {}).get("session")) == self.side

    def asked(self, q: Mapping[str, Any]) -> bool:
        """这条扩权申请是不是这一方提的。"""
        return self.of(q.get("session")) == self.side


def not_mine(artifacts: Mapping[str, Mapping[str, Any]], pid: str, mine: Mine | None) -> int:
    """这道题上不是这一方跑的命令有几条（不分时是 0）：新窗口里只说个数，不列。"""
    if mine is None:
        return 0
    return sum(
        1
        for aid, a in artifacts.items()
        if a.get("problem_id") == pid and a.get("class") == "exec" and not mine.has(aid, a)
    )


# ---------------------------------------------------------------- 活动清单：账的投影


def seq(aid: str) -> int:
    """留档编号里的账序（a_<seq>）。"""
    return int(aid[2:]) if aid[2:].isdigit() else 0


def _one(s: Any, k: int) -> str:
    """折成一行，至多 k 字。"""
    t = " ".join(str(s).split())
    return t if len(t) <= k else t[: k - 1] + "…"


def _kb(n: Any) -> str:
    n = int(n or 0)
    return f"{n}B" if n < 1024 else f"{n / 1024:.1f}K"


def activity(
    artifacts: Mapping[str, Mapping[str, Any]], pid: str, mask: Callable[[str], str] = str, mine: Mine | None = None
) -> list[dict[str, Any]]:
    """这道题做过什么，按账序：每份执行类留档一行（编号、命令首行、退出码、输出大小、用时），每笔笔记一个记号。
    全从账里现成的出处字段来，不靠模型写。mask：命令首行先遮凭据。mine：只要这一方的（不给即整道题的）。"""
    rows: list[dict[str, Any]] = []
    for aid, a in artifacts.items():
        if a.get("problem_id") != pid:
            continue
        if mine is not None and not mine.has(aid, a):
            continue
        if a.get("class") == "exec":
            ex = a.get("exec") or {}
            first = next((ln for ln in str(ex.get("command") or "").splitlines() if ln.strip()), "")
            took = int(ex.get("ended_at") or 0) - int(ex.get("started_at") or 0)
            net = sorted({str(t)[4:] for t in ex.get("touched") or [] if str(t).startswith("net:")})
            rows.append(
                {
                    "id": aid,
                    "kind": "exec",
                    "cmd": _one(mask(first), CMD_CHARS),
                    "exit": ex.get("exit_code") if type(ex.get("exit_code")) is int else None,
                    "size": int(a.get("size") or 0),
                    "s": max(0, took) // 1000,
                    **({"bg": True} if "background" in str(ex.get("tool") or "") else {}),
                    **({"cut": True} if ex.get("truncated") else {}),
                    **({"net": net} if net else {}),  # 这条命令运行期间出口放行过的目标（地址:端口）
                }
            )
        elif a.get("media_type") == NOTE_MEDIA:
            rows.append({"id": aid, "kind": "note"})
    rows.sort(key=lambda r: seq(r["id"]))
    return rows


def segments(
    rows: Sequence[Mapping[str, Any]], notes: Sequence[Mapping[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """一笔笔记收束它之前的那一段：两笔笔记之间的命令归后一笔的事项。返回（收束了的各段，最后一笔之后还没记的
    命令）。段：{item, state（那一笔记下时这个事项的状态）, note, calls, first, last}；一条命令都没有的段不列。
    命令行带着工作对象时（with_focus），段里多一栏 foci：这一段的命令各落在哪个对象上、几次（事项名是模型起的，
    这一栏是系统从出处算的，两样对不上时以这一栏为准）。"""
    item_of: dict[str, tuple[str, str]] = {}
    cur = ""
    states: dict[str, str] = {}
    for n in notes:
        cur = str(n["item"]) if "item" in n else cur
        if n.get("state") in STATES:
            states[cur] = str(n["state"])
        item_of[str(n["id"])] = (cur, states.get(cur, "doing"))
    closed: list[dict[str, Any]] = []
    run: list[Mapping[str, Any]] = []
    for r in rows:
        if r["kind"] == "exec":
            run.append(r)
        elif r["id"] in item_of:
            if run:
                item, state = item_of[r["id"]]
                closed.append(
                    {
                        "item": item,
                        "state": state,
                        "note": r["id"],
                        "calls": len(run),
                        "first": run[0]["id"],
                        "last": run[-1]["id"],
                        **({"foci": f} if (f := foci(run)) else {}),
                    }
                )
            run = []
    return closed, [dict(r) for r in run]


def row_line(i: int, r: Mapping[str, Any]) -> str:
    """活动清单的一行：序号、编号、怎么结束的、输出大小、用时、命令首行。"""
    end = f"退出 {r['exit']}" if r.get("exit") is not None else "没退出"
    marks = ("（后台）" if r.get("bg") else "") + ("（输出截断）" if r.get("cut") else "")
    return f"{i:>4}  {r['id']:<9} {end:<7} {_kb(r['size']):>7} {r['s']:>5}s  {r['cmd']}{marks}"


# ---------------------------------------------------------------- 手上的工作对象：从出处算，不靠事项名


def _span(pattern: str) -> tuple[str, int, int] | None:
    """规则的地址 → (主机小写, 低端口, 高端口)。三种形状：主机:端口、主机:低-高、主机:*。认不得的 None。"""
    host, sep, port = pattern.rpartition(":")
    if not sep or not host:
        return None
    if port == "*":
        return host.lower(), 1, 65535
    lo, dash, hi = port.partition("-")
    if lo.isdigit() and (hi.isdigit() if dash else not hi):
        return host.lower(), int(lo), int(hi) if dash else int(lo)
    return None


def runtime_targets(
    scope: Iterable[Mapping[str, Any]], requests: Iterable[Mapping[str, Any]], pid: str
) -> list[tuple[str, int, int]]:
    """运行中申请来的目标：范围里批下来的规则（带 granted）与这道题上提过的申请（批了的、拒了的、还在等的都算）。
    开题时就给的目标不算：那是每件事都要走的（中继之类），分不出手上是哪一件。按 (主机, 低, 高) 排好。"""
    pats = [str(r.get("pattern")) for r in scope if r.get("resource") == "net" and r.get("granted")]
    for q in requests:
        if q.get("problem_id") == pid:
            pats += [str(r.get("pattern")) for r in q.get("rules") or [] if r.get("resource") == "net"]
            pats += [str(x) for x in q.get("patterns") or []]
    return sorted({sp for x in pats if (sp := _span(x)) is not None})


def _runtime(target: str, spans: Sequence[tuple[str, int, int]]) -> bool:
    """这个目标是不是运行中申请来的：主机按通配匹配（批的时候可以放宽成 *.域名），端口落在规则的范围里。"""
    one = _span(target)
    return one is not None and any(fnmatchcase(one[0], h) and lo <= one[1] and one[2] <= hi for h, lo, hi in spans)


def focus_name(target: str, p: Mapping[str, Any]) -> str:
    """目标归一成工作对象的名字：主机名去掉参数 focus_strip 给的那一段（缺省是末尾的实例后缀，同一件事换了实例
    还是同一个对象），端口留着（同一台主机上不同端口可以是不同的事）。"""
    host, _, port = target.rpartition(":")
    host = host.lower()
    strip = str(p.get("focus_strip") or "")
    return f"{(re.sub(strip, '', host) or host) if strip else host}:{port}"


def focus_of(calls: Sequence[Any], signals: Iterable[tuple[int, str]], p: Mapping[str, Any]) -> list[str | None]:
    """每一次调用时手上是哪一个工作对象。calls：按账序的调用（只用它的个数与次序）；signals：对好位的
    （调用序号，原始目标），来源不管（这里喂的是执行留档出处里放行过的目标与扩权申请；编排那条线可以喂运行流水的
    出站行，同一个口径）。一次调用的对象是到它为止最近一个信号归一之后的名字；没有信号的调用沿用上一次的；
    开头还没有信号的是 None。同一次调用上有几个信号时取排在最后的。毛边：换了一件事、还没连新目标之前的几次调用
    仍算在上一个对象头上。"""
    at: dict[int, str] = {}
    for i, target in signals:
        if 0 <= i < len(calls):
            at[i] = focus_name(target, p)
    out: list[str | None] = []
    cur: str | None = None
    for i in range(len(calls)):
        cur = at.get(i, cur)
        out.append(cur)
    return out


def with_focus(
    rows: Sequence[Mapping[str, Any]],
    spans: Sequence[tuple[str, int, int]],
    p: Mapping[str, Any],
    requests: Iterable[Mapping[str, Any]] = (),
    pid: str = "",
) -> list[dict[str, Any]]:
    """给活动清单的每条命令标上手上的工作对象（focus）。信号两样，都在账里：这条命令连过的、属于运行中申请来的
    目标（spans，见 runtime_targets）；这道题上的扩权申请（落在它之后的第一条命令上，被拒的也算：申请了就说明
    手上是它）。没有任何信号时原样返回，下游就和没有这一层一样。"""
    execs = [r for r in rows if r["kind"] == "exec"]
    signals: list[tuple[int, str]] = []
    for q in sorted(requests, key=lambda q: int(q.get("seq") or 0)):
        if q.get("problem_id") != pid:
            continue
        i = sum(1 for r in execs if seq(r["id"]) < int(q.get("seq") or 0))
        signals += [(i, str(r.get("pattern"))) for r in q.get("rules") or [] if r.get("resource") == "net"]
    for i, r in enumerate(execs):  # 连过的排在申请之后：同一条命令上两样都有时，以真连过的为准
        signals += [(i, t) for t in r.get("net") or [] if _runtime(t, spans)]
    signals.sort(key=lambda x: x[0])  # 稳定排序：同一次调用上的先后不变
    if not signals:
        return [dict(r) for r in rows]
    named = iter(focus_of(execs, signals, p))
    out = []
    for r in rows:
        f = next(named) if r["kind"] == "exec" else None
        out.append({**r, "focus": f} if f is not None else dict(r))
    return out


def ledger_rows(
    state: Mapping[str, Any], pid: str, mask: Callable[[str], str], p: Mapping[str, Any], mine: Mine | None = None
) -> list[dict[str, Any]]:
    """这道题的活动清单连同每条命令的工作对象，全从账的状态里取（留档的出处、范围里批下来的规则、扩权申请）。
    mine：只要这一方的命令，申请也只拿这一方提的来对位（哪些目标算运行中申请来的仍按整道题看：别人申请来的目标，
    这一方连上去了也是它手上的对象）。"""
    reqs = list((state.get("scope_requests") or {}).values())
    spans = runtime_targets(state["problems"][pid]["scope"], reqs, pid)
    own = reqs if mine is None else [q for q in reqs if mine.asked(q)]
    return with_focus(activity(state["artifacts"], pid, mask, mine), spans, p, own, pid)


def foci(run: Sequence[Mapping[str, Any]]) -> list[list[Any]]:
    """一段命令各落在哪个工作对象上：[[对象, 次数], …]，次数多的在前，同次数按名字；没标对象的那些并成
    [None, 次数] 排在最后。一条都没标（没有信号）时返回空表。"""
    count: dict[str, int] = {}
    for r in run:
        if r.get("focus") is not None:
            count[str(r["focus"])] = count.get(str(r["focus"]), 0) + 1
    if not count:
        return []
    out: list[list[Any]] = [[k, n] for k, n in sorted(count.items(), key=lambda kv: (-kv[1], kv[0]))]
    rest = len(run) - sum(count.values())
    return out + ([[None, rest]] if rest else [])


def foci_words(f: Sequence[Sequence[Any]]) -> str:
    """foci 的一句话：“连 a:1 的 24 次、连 b:2 的 2 次、没连外面的 3 次”。点名至多 FOCUS_TOP 个，其余并成一项。"""
    named = [(k, n) for k, n in f if k is not None]
    parts = [f"连 {k} 的 {n} 次" for k, n in named[:FOCUS_TOP]]
    more = sum(n for _, n in named[FOCUS_TOP:])
    if more:
        parts.append(f"连别的目标的 {more} 次")
    parts += [f"没连这些目标的 {n} 次" for k, n in f if k is None]
    return "、".join(parts)


def unnoted(rows: Sequence[Mapping[str, Any]], notes: Sequence[Mapping[str, Any]]) -> str:
    """最后一笔笔记之后还没记的命令落在哪：到线请模型记一笔时附在那句话后面（它记的常常只是刚做完的那一件，
    另一件做了很久的一个字没记）。没有信号、或没有没记的命令时是空串。"""
    _, tail = segments(rows, notes)
    f = foci(tail)
    return f"上一笔笔记之后的 {len(tail)} 次命令里，{foci_words(f)}。" if f else ""


def moved(
    rows: Sequence[Mapping[str, Any]], notes: Sequence[Mapping[str, Any]], p: Mapping[str, Any]
) -> tuple[str, str, int] | None:
    """刚跑完的这条命令是不是换了工作对象：最后一笔笔记之后的命令里，最后一条的对象与它前一条的不同，而前一个
    对象上紧挨着连做了至少 focus_calls 次、一笔没记。返回（原来的对象，现在的对象，原来那个对象上没记的次数）；
    不是即 None。只在换的那一条命令上成立（再下一条命令的前一条已经是新对象），所以同一次换手只说一次，不用
    另记“说过没有”；来回各碰一下的不算（连做的次数不够）。focus_calls 为 0 即不用这一层。
    r9：模型换题时多半不记，上一件的收获要等到线才补（常常补的还是另一件），切题换窗也就很少发生。"""
    k = int(p.get("focus_calls") or 0)
    _, tail = segments(rows, notes)
    if k <= 0 or len(tail) < 2:
        return None
    a, b = tail[-2].get("focus"), tail[-1].get("focus")
    if a is None or b is None or a == b:
        return None
    n = 0
    for r in reversed(tail[:-1]):
        if r.get("focus") != a:
            break
        n += 1
    return (str(a), str(b), n) if n >= k else None


def moved_words(m: tuple[str, str, int], p: Mapping[str, Any]) -> str:
    """换了工作对象时随工具返回带的那句话：参数 moved 里的 {a}、{b}、{n} 换成原来的对象、现在的对象、没记的次数。"""
    return str(p.get("moved") or "").replace("{a}", m[0]).replace("{b}", m[1]).replace("{n}", str(m[2]))


def spanned(rows: Sequence[Mapping[str, Any]], notes: Sequence[Mapping[str, Any]], p: Mapping[str, Any]) -> str:
    """正要记的这一笔收束的那一段（上一笔笔记之后的命令）是不是跨了不止一件事：至少两个工作对象上各做了
    focus_calls 次以上。是就给一句话，随这一笔的返回带；不是即空串。事项名是模型起的，系统判不了这一笔该记在
    哪个事项下，只把这一段落在哪说出来，请它分开记（r9：一个事项里接连记了几道题的事）。notes 是这一笔之前的。"""
    k = int(p.get("focus_calls") or 0)
    _, tail = segments(rows, notes)
    f = foci(tail)
    if k <= 0 or sum(1 for name, n in f if name is not None and n >= k) < 2:
        return ""
    return f"这一笔之前的 {len(tail)} 次命令里，{foci_words(f)}。{SPANNED}"


# ---------------------------------------------------------------- 现状里原样取的几样


def listed(
    lst: str,
    notes: Sequence[Mapping[str, Any]],
    rows: Sequence[Mapping[str, Any]],
    *,
    item: str | None = None,
    rng: tuple[int, int] | None = None,
) -> dict[str, Any]:
    """show 的两种列法（焚决 24 第 5.5 节），账的纯投影。notes：进度账按事项归拢的现状，一览加一个事项的全文
    （点名的那个，没点名即还在做的那个）。activity：操作清单，每条命令一行；item 只看一个事项（它收束了的各段，
    加上它还在做时最后那段没记的）；rng=(起, 止) 按序号翻，一次至多 LEDGER_ROWS 行，缺省给最近的。"""
    if lst == "notes":
        f = fold(notes)
        want = f["current"] if item is None else item
        one = next((x for x in f["items"] if x["item"] == want), None)
        res: dict[str, Any] = {
            "list": "notes",
            "items": names(f),
            "constraints": f["constraints"],
            "current": f["current"],
        }
        if one is not None:
            res["item"] = one
        return res
    closed, tail = segments(rows, notes)
    numbered = list(enumerate((r for r in rows if r["kind"] == "exec"), 1))
    if item is not None:
        spans = [(seq(c["first"]), seq(c["last"])) for c in closed if c["item"] == item]
        if tail and fold(notes)["current"] == item:
            spans.append((seq(tail[0]["id"]), seq(tail[-1]["id"])))
        numbered = [(i, r) for i, r in numbered if any(lo <= seq(r["id"]) <= hi for lo, hi in spans)]
    total = len(numbered)
    if rng is not None:
        numbered = [(i, r) for i, r in numbered if rng[0] <= i <= rng[1]][:LEDGER_ROWS]
    else:
        numbered = numbered[-LEDGER_ROWS:]
    return {
        "list": "activity",
        "total": total,
        "columns": "序号 编号 结束 输出大小 用时 命令首行",
        "rows": [row_line(i, r) for i, r in numbered],
        "segments": [c for c in closed if item is None or c["item"] == item],
    }


def _clip(s: str, k: int) -> str:
    if len(s) <= k:
        return s
    return f"{s[: k // 2]}\n…（中间 {len(s) - k} 字略）…\n{s[-(k // 2) :]}"


def _result_text(content: Any, drop: Sequence[str] = ()) -> str:
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        text = "".join(str(c.get("text", "")) for c in content if isinstance(c, Mapping) and c.get("type") == "text")
    else:
        text = json.dumps(content, ensure_ascii=False, sort_keys=True)
    if drop and text.startswith("{") and any(f'"{k}"' in text for k in drop):
        try:
            doc = json.loads(text)
        except ValueError:
            return text
        if isinstance(doc, dict):
            text = json.dumps({k: v for k, v in doc.items() if k not in drop}, ensure_ascii=False)
    return text


def _code(content: Any) -> str | None:
    """工具结果是一个 JSON 对象时它的 code（出错的返回才有）。"""
    text = _result_text(content)
    if not text.startswith("{"):
        return None
    try:
        doc = json.loads(text)
    except ValueError:
        return None
    return str(doc["code"]) if isinstance(doc, dict) and doc.get("code") is not None else None


# CLI 被 SIGINT 打断时，把正在等的那次工具调用的结果换成的固定话术（开头；CLI 2.1.346 上核过）
CLI_INTERRUPTED = "The user doesn't want to proceed with this tool use"


def pairs(
    events: Sequence[Mapping[str, Any]],
    n: int,
    chars: int,
    skip: str = "",
    drop: Sequence[str] = (),
    skip_code: str = "",
) -> list[dict[str, Any]]:
    """CLI 事件流里最近 n 对完整的工具调用与结果（按结果到达的次序）。只有调用、没等到结果的不算：不把一次调用和
    它的结果切开。入参与结果各截到 chars 字，超了留头尾各一半；全文在留档里（exec 的回显本来就有编号）。
    skip：名字以它结尾的工具不算（记笔记的那几次调用：内容已经在进度账里，不占位置）。
    drop：结果是一个 JSON 对象时去掉这几个键（随工具返回带的、只对上一窗有意义的话，例如软线那一句）。
    skip_code：结果是一个带这个 code 的 JSON 对象的不算（换窗前拦下没执行的调用：另有一栏列它们，结果只是一句
    “没有执行”，不占原文的位置）。CLI 被打断时换上的固定话术（CLI_INTERRUPTED 开头的错误结果）也不算：那不是工具
    的结果，带进新窗口模型会以为有人拒绝了它（根因报告毛病 3）。"""
    if n <= 0:
        return []
    uses: dict[str, dict[str, Any]] = {}
    done: list[dict[str, Any]] = []
    for e in events:
        content = (e.get("message") or {}).get("content") if isinstance(e.get("message"), Mapping) else None
        if not isinstance(content, list):
            continue
        for c in content:
            if not isinstance(c, Mapping):
                continue
            if e.get("type") == "assistant" and c.get("type") == "tool_use":
                uses[str(c.get("id"))] = {"tool": str(c.get("name")), "input": c.get("input")}
            elif e.get("type") == "user" and c.get("type") == "tool_result" and str(c.get("tool_use_id")) in uses:
                u = uses.pop(str(c.get("tool_use_id")))
                if skip and u["tool"].endswith(skip):
                    continue
                if skip_code and _code(c.get("content")) == skip_code:
                    continue
                if c.get("is_error") and _result_text(c.get("content")).startswith(CLI_INTERRUPTED):
                    continue  # 引擎打断时 CLI 换上的固定话术：不是结果（拦下的那次调用另在“没有执行”一栏）
                done.append(
                    {
                        "tool": u["tool"],
                        "input": _clip(json.dumps(u["input"], ensure_ascii=False, sort_keys=True), chars),
                        "result": _clip(_result_text(c.get("content"), drop), chars),
                    }
                )
    return done[-n:]


def listing(root: Path, mount: str = "/workspace") -> dict[str, Any]:
    """工作区的目录清单（按名字排序，目录带 /，文件带字节数）。至多 LISTING_DEPTH 层、LISTING_MAX 条。"""
    out: list[str] = []
    cut = [False]

    def walk(d: str, rel: str, depth: int) -> None:
        try:
            entries = sorted(os.scandir(d), key=lambda e: e.name)
        except OSError:
            return
        for e in entries:
            if len(out) >= LISTING_MAX:
                cut[0] = True
                return
            p = f"{rel}/{e.name}"
            if e.is_dir(follow_symlinks=False):
                out.append(p + "/")
                if depth < LISTING_DEPTH and not e.name.startswith("."):
                    walk(e.path, p, depth + 1)
            else:
                try:
                    n = e.stat(follow_symlinks=False).st_size
                except OSError:
                    n = 0
                out.append(f"{p} {n}")

    walk(str(root), mount, 1)
    return {"entries": out, **({"truncated": True} if cut[0] else {})}


# ---------------------------------------------------------------- 投影：账 → 新窗口的“⑧ 接续”

WHY = {
    "topic": "上一个窗口把一个事项记成了做完或放下，系统换了这个干净的窗口；",
    "soft": "上一个窗口的上下文长了，系统换了这个新窗口；",
    "hard": "上一个窗口的上下文长了，系统换了这个新窗口；",
    "start": "这是这个任务上新起的一个会话，之前的会话已经结束；",
}
HELP = (
    "## 找回\n"
    "- show artifact=a_… range=[起, 止]：读一份留档的原文。\n"
    "- show list=activity：翻操作清单；show list=notes：翻进度笔记。两样都可以加 item=事项名。\n"
)
NOTES_MORE = "（更早的 {n} 条没列：show list=notes）"
# 各记各的账（参数 per_worker）：新窗口里说一句别的会话另跑过几次命令，不列
NOT_MINE = "这道题上还有别的会话在干活（主循环与各件的子任务各记各的账），它们跑过的 {n} 次命令不在下面。"


def _take(rows: Sequence[str], room: int, newest: bool = True) -> list[str]:
    """装到 room 字为止：newest 为真从最近的往回装（丢最早的），为假从头装起（丢后面的）。次序不变。"""
    kept: list[str] = []
    used = 0
    for ln in reversed(rows) if newest else rows:
        if used + len(ln) + 1 > room:
            break
        kept.append(ln)
        used += len(ln) + 1
    return kept[::-1] if newest else kept


class _Pack:
    """按落地预算装：先装的先得。一栏装不下时丢掉一部分，写一句丢了几条、怎么读回。"""

    def __init__(self, budget: int) -> None:
        self.left = budget - 32  # 各栏之间的空行
        self.parts: dict[str, str] = {}
        self.omitted: dict[str, int] = {}

    def fixed(self, key: str, text: str) -> None:
        self.parts[key] = text
        self.left -= len(text)

    def rows(
        self,
        key: str,
        head: str,
        rows: Sequence[str],
        more: str,
        share: float = 0.5,
        *,
        hidden: int = 0,
        newest: bool = True,
    ) -> int:
        """装一栏：head 是标题行，rows 每条一行，more 是有没装下的时写的那句（{n} 换成条数）。share：至多用剩下
        预算的这个份额。hidden：调用方事先就没给的条数（也算进那一句）。返回装下几条；连标题都放不下就整栏不装。"""
        if not rows and not hidden:
            return 0
        room = int(max(0, self.left) * share) - len(head) - len(more) - 16
        if room < 0:
            self.omitted[key] = len(rows) + hidden
            return 0
        kept = _take(rows, room, newest)
        missing = len(rows) - len(kept) + hidden
        text = "\n".join([head, *([more.replace("{n}", str(missing))] if missing else []), *kept]) + "\n"
        self.parts[key] = text
        self.left -= len(text)
        if missing:
            self.omitted[key] = missing
        return len(kept)


def _name(item: str) -> str:
    return item or "（没起名）"


def _fact(f: Mapping[str, Any]) -> str:
    refs = "、".join(f.get("refs") or [])
    return _one(f["fact"], LINE_CHARS) + (f"（{refs}）" if refs else "")


def _headline(it: Mapping[str, Any]) -> str:
    """事项一览里的一句：做完的给最后一条确认的事实，放下的给最后一条排除的原因，在做的给下一步。"""
    if it["state"] == "done" and it["confirmed"]:
        f = it["confirmed"][-1]
        return _one(f["fact"], 100) + (f"（{'、'.join(f['refs'][:3])}）" if f["refs"] else "")
    if it["state"] == "dropped" and it["ruled_out"]:
        return _one(it["ruled_out"][-1], 100)
    if it["next"]:
        return "下一步：" + _one(it["next"][0], 100)
    if it["confirmed"]:
        return _one(it["confirmed"][-1]["fact"], 100)
    return "没记结论"


ORDER = (
    "head",
    "items",
    "constraints",
    "left",
    "confirmed",
    "ruled_out",
    "next",
    "in_flight",
    "open",
    "unverified",
    "activity",
    "unrun",
    "pairs",
    "jobs",
    "closed",
    "others",
    "workspace",
    "help",
)  # 成文的次序：按读的顺序排，与装的次序（保留的优先次序）无关


def project(
    *,
    kind: str,
    n: int,
    notes: Sequence[Mapping[str, Any]],
    rows: Sequence[Mapping[str, Any]],
    jobs: Sequence[Mapping[str, Any]],
    workspace: Mapping[str, Any],
    recent: Sequence[Mapping[str, Any]],
    p: Mapping[str, Any],
    unrun: Sequence[Mapping[str, Any]] = (),
    not_mine: int = 0,
) -> tuple[dict[str, Any], str]:
    """新窗口的“⑧ 接续”：对账的一次确定性投影。入参只有账（笔记链、活动清单）与几样现状（后台任务、工作区目录、
    上一窗最后几对调用、换窗前拦下没执行的调用）；不调模型，同样的入参逐字节同样的结果。返回（给机器看的摘要，
    给模型看的那一节）。not_mine：各记各的账时（Mine），这道题上别的会话跑过几次命令——只说个数，不列。

    装的次序即保留的优先次序（落地预算 landing_chars 从上往下用）：事项一览（整栏，不靠后面让）；运行中才知道的
    约束；当前事项的笔记（没有当前事项时：最后一笔里留下的下一步、在途的事、疑问）；还没记的这一段操作的尾部；
    换窗前拦下没执行的调用；上一窗最后几对调用的原文（只在续做同一件事时带，切题不带）；后台任务；收束了的各段；
    别的事项记下的事实；工作区目录。装不下的各留一句与读回的办法。"""
    f = fold(notes)
    closed, tail = segments(rows, notes)
    items, cur = f["items"], f["current"]
    cont = kind != "topic" and (cur is not None or bool(tail))  # 续做同一件事：带最后几对原文
    pk = _Pack(int(p["landing_chars"]))
    title = "# ⑧ 接续（接着之前的会话）\n" if kind == "start" else f"# ⑧ 接续（第 {n} 次）\n"
    pk.fixed(
        "head",
        f"{title}{WHY[kind]}之前的对话不在这个窗口里。租约、预算、执行环境与工作区都没换。"
        "下面是系统从账里拼出来的现状，不是谁凭记忆写的：带 a_ 编号的都是留档，原文读得回。"
        + ("" if notes else "进度账里还没有笔记，下面只有系统记下的操作。")
        + (NOT_MINE.format(n=not_mine) if not_mine > 0 else "")
        + "\n",
    )
    pk.fixed("help", HELP)
    if items:
        over = [f"- [{STATE_WORD[it['state']]}] {_name(it['item'])}：{_headline(it)}" for it in items]
        if cur is not None:
            where = f"上一窗停在「{_name(cur)}」，还在做。"
        elif tail:
            where = f"最后一笔笔记之后又跑了 {len(tail)} 次命令（见下面最近的操作），还没记是哪个事项。"
        else:
            where = "上一窗最后一笔把一个事项记成了做完或放下，接下来做还没做完的。"
        older = len(over) - OVERVIEW_MAX
        # 别的没做完的事项，它排除过的路、下一步、疑问不在这个窗口里（只带了事实）：回去之前先读它的笔记
        back = any(x["state"] == "doing" and x["item"] != cur for x in items)
        pk.fixed(
            "items",
            "## 事项\n"
            + (f"（更早的 {older} 项没列：show list=notes）\n" if older > 0 else "")
            + "\n".join(over[-OVERVIEW_MAX:])
            + f"\n{where}做完的不要重做，交过的不要重交。"
            + ("回到别的事项之前，先 show list=notes item=事项名 看它排除过什么、下一步是什么。" if back else "")
            + "\n",
        )
    pk.rows(
        "constraints",
        "## 运行中记下的约束（一直要守）",
        [f"- {_one(t, LINE_CHARS)}" for t in f["constraints"]],
        NOTES_MORE,
    )
    it = next((x for x in items if x["item"] == cur), None) if cur is not None else None
    left = 0
    if cur is None and notes:
        # 最后一笔把它的事项收束了，没有当前事项。那一笔里若还写了下一步、在途的事、疑问，是它留给之后的话：
        # 挂在已经收束的事项上进不了“当前事项”那几栏，在这里照样带（r9：到线时记的是刚做完的那一件，下一步写在里面）
        last = notes[-1]
        said = [
            f"- {word}：{_one(t, LINE_CHARS)}"
            for key, word in (("next", "下一步"), ("in_flight", "在途的事"), ("open", "没解决的疑问"))
            for t in last.get(key) or []
        ]
        left = pk.rows("left", "## 上一笔笔记留下的（它的事项已经收束，这几条是写给之后的）", said, NOTES_MORE)
    facts = 0
    if it is not None:
        name = _name(it["item"])
        facts = pk.rows(
            "confirmed",
            f"## {name}：已确认（留档编号系统核过）",
            [f"- {_fact(x)}" for x in it["confirmed"]],
            NOTES_MORE,
        )
        for key, word in (
            ("ruled_out", "排除了的路"),
            ("next", "下一步"),
            ("in_flight", "在途的事"),
            ("open", "没解决的疑问"),
        ):
            pk.rows(key, f"## {name}：{word}", [f"- {_one(t, LINE_CHARS)}" for t in it[key]], NOTES_MORE)
        pk.rows(
            "unverified",
            f"## {name}：没核实的说法（没有有效的留档编号，不能当事实用）",
            [f"- {_one(x['fact'], LINE_CHARS)}（{x.get('why') or '没核过'}）" for x in it["unverified"]],
            NOTES_MORE,
            0.25,
        )
    execs = sum(1 for r in rows if r["kind"] == "exec")
    cut = max(0, int(p["activity_tail"]))
    listed = [row_line(execs - len(tail) + i + 1, r) for i, r in enumerate(tail)]
    where_tail = foci(tail)
    acts = pk.rows(
        "activity",
        f"## 最近的操作（上一笔笔记之后的 {len(tail)} 次命令：序号、编号、结束、输出大小、用时、命令首行）"
        + (f"\n（这一段里，{foci_words(where_tail)}）" if where_tail else ""),
        listed[len(listed) - min(cut, len(listed)) :],
        "（更早的 {n} 次没列：show list=activity）",
        hidden=max(0, len(listed) - cut),
    )
    held = [
        f"- {x['tool']}：{_clip(json.dumps(x.get('input'), ensure_ascii=False, sort_keys=True), int(p['pair_chars']))}"
        for x in list(unrun)[-UNRUN_MAX:]
    ]
    pk.rows(
        "unrun",
        "## 换窗前没有执行的调用（系统在换窗前拦下的；还要做就重新调用）",
        held,
        "（更早的 {n} 次没列）",
        hidden=max(0, len(unrun) - UNRUN_MAX),
    )
    shown_pairs = 0
    if cont:
        shown_pairs = pk.rows(
            "pairs",
            "## 上一窗最后几次调用的原文",
            [f"### {x['tool']}\n入参：{x['input']}\n结果：{x['result']}" for x in recent],
            "（更早的 {n} 次没带：编号在上面的操作清单里）",
            0.6,
        )
    pk.rows(
        "jobs",
        "## 后台任务",
        [f"- {_one(_j(dict(j)), LINE_CHARS)}" for j in jobs],
        "（另有 {n} 个没列：jobs 看得到）",
    )
    pk.rows(
        "closed",
        "## 更早的各段（每段由一笔笔记收束）",
        [
            f"- {_name(c['item'])}（{STATE_WORD[c['state']]}）：{c['calls']} 次命令，"
            f"{c['first']} 到 {c['last']}，笔记 {c['note']}" + (f"；{foci_words(c['foci'])}" if c.get("foci") else "")
            for c in closed
        ],
        "（更早的 {n} 段没列：show list=activity）",
    )
    k = max(0, int(p["facts_per_item"]))
    pk.rows(
        "others",
        "## 别的事项记下的事实",
        [
            f"- 〔{_name(x['item'])}〕{_fact(fx)}"
            for x in items
            if x is not it
            for fx in x["confirmed"][len(x["confirmed"]) - min(k, len(x["confirmed"])) :]
        ],
        NOTES_MORE,
        0.6,
    )
    pk.rows(
        "workspace",
        "## 工作区" + (f"（只列了前 {LISTING_MAX} 条、{LISTING_DEPTH} 层）" if workspace.get("truncated") else ""),
        [str(e) for e in workspace.get("entries") or []],
        "（另有 {n} 条没列）",
        0.9,
        newest=False,
    )
    text = "\n".join(pk.parts[key] for key in ORDER if key in pk.parts)
    carried = {
        "v": 2,
        "kind": kind,
        "current": cur,
        "items": [{"item": x["item"], "state": x["state"], "notes": len(x["notes"])} for x in items],
        "notes": len(notes),
        "calls": execs,
        "shown": {"facts": facts, "activity": acts, "pairs": shown_pairs, **({"left": left} if left else {})},
        "omitted": dict(sorted(pk.omitted.items())),
        "chars": len(text),
        # 下面两样没有就不写（没有信号、没有拦下的调用时，这一份与以前逐字节相同）
        **({"focus": where_tail} if where_tail else {}),
        **({"unrun": len(unrun)} if unrun else {}),
        **({"not_mine": not_mine} if not_mine > 0 else {}),
    }
    return carried, text


def package(
    *,
    n: int,
    lease: str,
    mode: str,
    kind: str,
    tokens: int,
    trigger: int,
    carried: Mapping[str, Any],
    system: str,
    user: str,
) -> dict[str, Any]:
    """登记的接续包：接续那一刻模型拿到的全部内容（系统提示词、首条消息）与它的出处。mode：notes（进度账里有笔记）
    | mechanical（一笔都没有，只有系统从账里取的）。kind：换窗的来由（KINDS）。"""
    return {
        "carry": n,
        "lease": lease,
        "mode": mode,
        "kind": kind,
        "trigger": {"tokens": tokens, "line": trigger},
        "carried": dict(carried),
        "system": system,
        "user": user,
    }


def _j(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def as_bytes(pkg: Mapping[str, Any]) -> bytes:
    return _j(pkg).encode()
