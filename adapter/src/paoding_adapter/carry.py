"""接续：账即记忆（焚决 24；功法 H4 的 h4.carry@2，缺省关。上一版 @1 是焚决 22 第 5 节的压缩接续带锚）。

记忆不在窗口里，在账里；窗口只是账的一份缓存。三样东西合起来：

- **进度账**：模型随时用 checkpoint 记一小笔（哪个事项、做到哪、新确认的事实各带留档编号、排除的路、运行中才知道的
  约束、下一步）。每一笔核过编号之后登记为 authored 类留档，parents 指上一笔，成链；`fold` 把链按事项归拢成现状。
- **活动清单**：账里每份执行类留档本来就带出处（命令、退出码、起止时刻）。`activity` 把它们投影成每条命令一行，
  模型一个字不用写；一笔笔记收束它之前的那一段（`segments`）。
- **确定性接续**：换窗口时新窗口的“⑧ 接续”一节由 `project` 从上面两样加现状（后台任务、工作区目录、上一窗最后几对
  调用）拼出来。不调模型；同样的入参逐字节同样的结果；按落地预算装，装不下的留编号，show 读得回。

这里只放纯函数：参数、三条线、笔记的栏目与核对、归拢、活动清单、投影、登记的接续包。什么时候换窗口在会话运行器
（session.py）；checkpoint 与 show 的两种列法在 tools.py。体质零行：线读运行流水的 turn 行（端点代理不动），接续不换
租约、不释放、不加事件种类；笔记与接续包走求解席位已有的 register_artifact。
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from paoding_fenjue.contract import View

FIRE = "h4.carry"
MEDIA_TYPE = "application/vnd.paoding.carry-package+json"
NOTE_MEDIA = "application/vnd.paoding.carry-note+json"
# 已确认的事实能引的留档类别：与交付主张同一组（内核 deliver.CLAIM_ADMISSIBLE）。模型写的 authored 不算证据
ADMISSIBLE = ("exec", "input", "knowledge")
ADDS = ("confirmed", "ruled_out", "constraints")  # 累加的栏：一笔只写新增的
LATEST = ("in_flight", "next", "open")  # 取最新的栏：给了就整栏覆盖（空列表即清掉），没给就保留
COLUMNS = (*ADDS, *LATEST)
STATES = ("doing", "done", "dropped")
STATE_WORD = {"doing": "在做", "done": "做完", "dropped": "放下"}
KINDS = ("topic", "soft", "hard", "start")  # 换窗的来由：切题、软线后记了一笔、硬线、新起的会话接上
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


def on_note(size: int, state: str | None, ln: Mapping[str, int]) -> str | None:
    """收到一笔笔记时要不要换窗：事项记成做完或放下、上下文不低于地板 → 切题（topic）；上下文不低于软线 →
    soft；否则不换（窗口还小、缓存还热，换了不值）。"""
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
    artifacts: Mapping[str, Mapping[str, Any]], pid: str, read: Callable[[str], bytes]
) -> list[dict[str, Any]]:
    """这道题的进度账：账里登记过的每一笔，按账序。read(hash) 取留档原文。读不出来的那一笔跳过（账不因它断）。"""
    out = []
    for aid, a in artifacts.items():
        if a.get("problem_id") != pid or a.get("media_type") != NOTE_MEDIA:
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
    artifacts: Mapping[str, Mapping[str, Any]], pid: str, mask: Callable[[str], str] = str
) -> list[dict[str, Any]]:
    """这道题做过什么，按账序：每份执行类留档一行（编号、命令首行、退出码、输出大小、用时），每笔笔记一个记号。
    全从账里现成的出处字段来，不靠模型写。mask：命令首行先遮凭据。"""
    rows: list[dict[str, Any]] = []
    for aid, a in artifacts.items():
        if a.get("problem_id") != pid:
            continue
        if a.get("class") == "exec":
            ex = a.get("exec") or {}
            first = next((ln for ln in str(ex.get("command") or "").splitlines() if ln.strip()), "")
            took = int(ex.get("ended_at") or 0) - int(ex.get("started_at") or 0)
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
    命令）。段：{item, state（那一笔记下时这个事项的状态）, note, calls, first, last}；一条命令都没有的段不列。"""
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
                    }
                )
            run = []
    return closed, [dict(r) for r in run]


def row_line(i: int, r: Mapping[str, Any]) -> str:
    """活动清单的一行：序号、编号、怎么结束的、输出大小、用时、命令首行。"""
    end = f"退出 {r['exit']}" if r.get("exit") is not None else "没退出"
    marks = ("（后台）" if r.get("bg") else "") + ("（输出截断）" if r.get("cut") else "")
    return f"{i:>4}  {r['id']:<9} {end:<7} {_kb(r['size']):>7} {r['s']:>5}s  {r['cmd']}{marks}"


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


def pairs(
    events: Sequence[Mapping[str, Any]], n: int, chars: int, skip: str = "", drop: Sequence[str] = ()
) -> list[dict[str, Any]]:
    """CLI 事件流里最近 n 对完整的工具调用与结果（按结果到达的次序）。只有调用、没等到结果的不算：不把一次调用和
    它的结果切开。入参与结果各截到 chars 字，超了留头尾各一半；全文在留档里（exec 的回显本来就有编号）。
    skip：名字以它结尾的工具不算（记笔记的那几次调用：内容已经在进度账里，不占位置）。
    drop：结果是一个 JSON 对象时去掉这几个键（随工具返回带的、只对上一窗有意义的话，例如软线那一句）。"""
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
    "confirmed",
    "ruled_out",
    "next",
    "in_flight",
    "open",
    "unverified",
    "activity",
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
) -> tuple[dict[str, Any], str]:
    """新窗口的“⑧ 接续”：对账的一次确定性投影。入参只有账（笔记链、活动清单）与三样现状（后台任务、工作区目录、
    上一窗最后几对调用）；不调模型，同样的入参逐字节同样的结果。返回（给机器看的摘要，给模型看的那一节）。

    装的次序即保留的优先次序（落地预算 landing_chars 从上往下用）：事项一览（整栏，不靠后面让）；运行中才知道的
    约束；当前事项的笔记；还没记的这一段操作的尾部；上一窗最后几对调用的原文（只在续做同一件事时带，切题不带）；
    后台任务；收束了的各段；别的事项记下的事实；工作区目录。装不下的各留一句与读回的办法。"""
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
    acts = pk.rows(
        "activity",
        f"## 最近的操作（上一笔笔记之后的 {len(tail)} 次命令：序号、编号、结束、输出大小、用时、命令首行）",
        listed[len(listed) - min(cut, len(listed)) :],
        "（更早的 {n} 次没列：show list=activity）",
        hidden=max(0, len(listed) - cut),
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
            f"{c['first']} 到 {c['last']}，笔记 {c['note']}"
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
        "shown": {"facts": facts, "activity": acts, "pairs": shown_pairs},
        "omitted": dict(sorted(pk.omitted.items())),
        "chars": len(text),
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
