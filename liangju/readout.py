"""跑完的读数（焚决 19 YH12 ④）：从一道题的事件账与运行流水出同一格式的读数，存下来跨轮比。

第三、四轮的读数是评测方临时从几处拼的：时间怎么花的、每个会话怎么结束的、钱和出站花在哪个目标上、交付后停了多久。
这里把它们固定成一份：

- **时间怎么花的**：从事件账自己推，不用引擎的代码（量具不 import 组件，ci/check_deps.py 第 4 条；
  引擎改了状态的定义，量出来的东西不能跟着变）。每条事件之后的状态管到下一条事件，自上而下先命中的为准，
  与 17 §3.1 写下的次序同：交付后停着（这一轮有交付）＞叫停＞停下等人（有没答复的、要等的求助）＞在做（有在途的
  求解租约，子任务的也算）＞没有会话（等派或故障重试，这里不分）。追问开下一轮；关题之后算“已关”。
  另记有访问申请没批的时长（可与任何状态同时；自动批的几秒就过去）。没有“到了界限”这一栏：到界限而没有会话的，
  记在“没有会话”里。
- **逐会话**：运行流水的 session 起止两行，加上这个租约的模型请求（turn）、工具调用（tool）、出站（net）。
- **上下文（分量账的动态半边，焚决 22 第 4 节）**：每个会话成功的模型请求里，头一次与最后一次的输入量（没缓存的、
  读缓存的、写缓存的三段相加）、尾段（最后 TAIL 次）平均每次的输入量、耗时与首字节、读缓存占输入的千分比；
  接续（h4.carry，session 行 event=carry）换了几次窗、各是哪一种。开局固定的那一半在评测台的分量账里。
- **换窗（焚决 24 第 6.2 节）**：我们换了几次窗、各是什么来由（切题、软线、硬线），新起的会话接上几次（单列，不算
  换窗）；命令行自己压缩了几次（同一个租约里输入量从不低于 DROP_MIN 骤降过半、之后也没回去，而那一段没有我们的
  carry 记录；请求按代理给的编号即发出的先后排，换窗时还在途、回来得晚的上一窗请求不会被认成又一次骤降）；
  每个边界给开题后第几分；每个边界前后各 EDGE 条命令里，有几条是之前跑过的（重复劳动）、几条失败；进度账记了几笔；
  show 翻操作清单、翻进度账各几次。命令只取指纹：归一化之后的摘要，只在内存里比对，原文不留、不输出。所以关着
  接续的那条臂、连同以前跑完的场次，也能用同一把尺子量命令行自压缩前后的重复。
  h4.carry@4 起运行流水多记了几样（只有计数与枚举值），第 6 版据此数：系统随工具返回说的四种话各说了几次
  （过软线的提醒、换了工作对象的提醒、到线拦下调用请它先记一笔、拦着等换窗），前三种说了之后 TOLD_LOOK 次工具
  调用之内记没记下一笔；到线请它先记一笔一共说了几次（连同续的那一轮）；拦下没执行的调用几次；换窗时上一窗还在途、
  之后才回来的请求几次、花了多少（上游照样跑完、照样计费，输出丢了）。换窗的记录带着那一刻的放行数时，一次骤降
  是不是我们换的、换后多大，按请求编号认（上一窗迟到几个请求都不会认成命令行自己压缩）。老流水没有这些栏的，
  各项是 0，迟到的请求记成没有数，骤降照第 5 版按时刻认。
- **上下文分档**：成功的模型请求按输入量分档（BINS），每档几次、耗时与输出量的中位、平均每次的花费。
- **出站目标**：net 行按目标归（给了 group_re 就按它取的那一段归，比如平台题的实例名）。
- **交付、求助、结束原因、告警**。

只读元数据：事件只看种类、时刻、交付的结局与求助“要不要等”，执行留档只取命令的指纹与退出码，笔记只数条数；
不读交付的答案、求助的话、笔记的内容、命令的输出，命令原文不进读数。流水本来就只有元数据。量具（ci/check_liangju.py）：改它不和被量的东西同一个改动。

用法（读数只留在跑的那台机器上，不进仓库）：

    python -m liangju.readout --url http://127.0.0.1:8100 --problem kt-… \\
        [--start 2026-12-08T11:27:29Z] [--end 2026-12-08T17:27:29Z] [--group-re 'bench-r\\d+-(.+)-[0-9a-f]{4}:'] \\
        --out readout.json [--md readout.md]
    python -m liangju.readout --events events.json --telemetry kt-….jsonl --problem kt-… --out readout.json
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
import statistics
import sys
import urllib.request
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:  # 量具不是安装的包：从仓库根导入
    sys.path.insert(0, str(ROOT))

from liangju import cunwang  # noqa: E402
from liangju.common import read_json, read_jsonl, write_json  # noqa: E402

VERSION = 8  # 2：逐会话加上下文一栏（焚决 22 TN4）；3：各件用没用（存亡账，焚决 23）；4：换窗与上下文分档（焚决 24）
# 5：换窗一栏按请求编号排（迟到的上一窗请求不再被认成命令行自压缩）、边界的时刻改成开题后第几分
# 6：换窗一栏加“说了几次、之后记没记、拦下几次、迟到的请求”（h4.carry@4 起运行流水有这些栏）
# 7：按题限时一栏（焚决 25 第 4 节）：出站目标按 --group-re 归一之后按先后分趟，每个对象的停留、趟数、头一次出现，
#    提醒说了几次、说了之后多久换了对象
# 8：CLI 要了什么一栏（焚决 26 QY1）：turn 行的思考力度、思考开关、输出上限各取值几次，按思考力度分开的输出均值
STATE_WORD = {
    "working": "在做",
    "idle": "没有会话",
    "asked": "停下等人",
    "delivered": "交付后停着",
    "halted": "叫停",
    "closed": "已关",
}
# 预算挡下的模型请求是定论，不算上游出错（与 scripts/alerts.py 同一套理由码）
BUDGET_STOPS = frozenset({"task_reserve_exhausted", "problem_budget_exhausted", "global_cap_exhausted"})
TOKENS = ("in", "out", "cache_read", "cache_write")
INPUT = ("in", "cache_read", "cache_write")  # 一次请求的输入量：三段相加
TAIL = 10  # 尾段：一个会话最后这么多次成功的模型请求
# 换窗一栏（焚决 24 第 6.2 节）
NOTE_MEDIA = "application/vnd.paoding.carry-note+json"  # 进度账一笔笔记的留档类型（量具不 import 组件，照抄适配层的）
TRIGGERS = ("topic", "soft", "hard")  # 我们换窗的来由；start 是新起的会话接上，不算换窗
# 接续随工具返回对模型说的话（tool 行的 told；量具不 import 组件，照抄适配层的枚举）：过软线的提醒、换了工作对象、
# 到线拦下调用请它先记一笔、拦着等换窗。前三种是请它记一笔的
TOLD = ("soft", "moved", "ask", "held")
TOLD_LOOK = 5  # 说了之后看这么多次工具调用：其中有没有记下一笔
NOTE_TOOL = "checkpoint"
NOT_RUN = "window_switch"  # 工具端拦下、没有执行的调用，tool 行的 code
DROP_MIN = 20_000  # 输入量不低于这么多 token 时骤降过半，才算一个边界（小上下文的涨落不算）
DROP_LOOK = 3  # 骤降之后这么多次请求里又回到原来八成的，是旁路的小请求，不算边界
EDGE = 10  # 边界前后各看这么多条命令
BINS = (40_000, 80_000, 120_000)  # 上下文分档的上沿（token）；最后一档没有上沿
NUDGE = "focus-box"  # 按题限时随工具返回说的那句（tool 行的 nudge；量具不 import 组件，照抄适配层的名字）


# ---------------------------------------------------------------- 时间怎么花的


def time_split(
    events: Iterable[Mapping[str, Any]], pid: str, start_ts: int | None = None, end_ts: int | None = None
) -> dict[str, Any]:
    """把 [start_ts, end_ts) 分到各状态（毫秒）。start 缺省取开题那一刻，end 缺省取最后一条事件。
    另给有访问申请没批的毫秒数（pending_ms）。只看事件的种类、时刻与几个编号，不读正文。"""
    evs = sorted((e for e in events if e.get("problem_id") == pid), key=lambda e: int(e["seq"]))
    if not evs:
        return {"start_ts": start_ts, "end_ts": end_ts, "ms": {}, "pending_ms": 0}
    opened = next((int(e["ts"]) for e in evs if e["kind"] == "open_problem"), int(evs[0]["ts"]))
    t0 = opened if start_ts is None else start_ts
    t1 = int(evs[-1]["ts"]) if end_ts is None else end_ts
    w = _Walk()
    ms: Counter[str] = Counter()
    pending = 0
    since = t0
    for e in evs:
        lo, hi = max(since, t0), min(int(e["ts"]), t1)
        if hi > lo:
            ms[w.label()] += hi - lo
            pending += (hi - lo) if w.requests else 0
        w.step(e)
        since = int(e["ts"])
    lo = max(since, t0)
    if t1 > lo:
        ms[w.label()] += t1 - lo
        pending += (t1 - lo) if w.requests else 0
    return {"start_ts": t0, "end_ts": t1, "ms": dict(ms), "pending_ms": pending}


class _Walk:
    """顺着一道题的事件走，记住此刻的几样：在途的求解租约、没答复的要等的求助、这一轮交付过没有、叫停过没有、关了没有、
    没批的访问申请。编号与内核给提议方的一样是“前缀_seq”（租约 l_、求助 q_、申请 r_）。"""

    def __init__(self) -> None:
        self.solving: set[str] = set()
        self.asks: set[str] = set()
        self.requests: set[str] = set()
        self.delivered = self.halted = self.closed = False

    def label(self) -> str:
        if self.closed:
            return "closed"
        if self.delivered:
            return "delivered"
        if self.halted:
            return "halted"
        if self.asks:
            return "asked"
        return "working" if self.solving else "idle"

    def step(self, e: Mapping[str, Any]) -> None:
        k, b, seq = e.get("kind"), e.get("body") or {}, e.get("seq")
        if k == "lease" and b.get("kind") == "solve":
            self.solving.add(f"l_{seq}")
        elif k in ("release", "expire_lease"):
            self.solving.discard(str(b.get("lease")))
        elif k == "ask" and b.get("wait") is True:
            self.asks.add(f"q_{seq}")
        elif k == "hint":
            self.asks -= {str(x) for x in b.get("answers") or []}
        elif k == "deliver":
            self.delivered = True
        elif k == "halt":
            self.halted = True
        elif k == "follow_up":  # 下一轮：交付、叫停与没答复的求助都翻篇
            self.delivered = self.halted = False
            self.asks.clear()
        elif k == "request_scope":
            self.requests.add(f"r_{seq}")
        elif k == "grant_scope":
            self.requests.discard(str(b.get("request")))
        elif k == "close_problem":
            self.closed = True
            self.solving.clear()
            self.requests.clear()


# ---------------------------------------------------------------- 逐会话、出站、告警


def sessions(rows: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """每个租约一行：起止（session 行）、模型请求（turn）、工具调用（tool）、出站（net）。按开始的先后。"""
    by: dict[str, dict[str, Any]] = {}

    def rec(lease: str) -> dict[str, Any]:
        return by.setdefault(
            lease,
            {
                "lease": lease,
                "role": None,
                "target": None,
                "model": None,
                "start_ts": None,
                "end_ts": None,
                "minutes": None,
                "status": None,
                "outcome": None,
                "cli_end": None,
                "delivered": None,
                "written": None,
                "asked_wait": None,
                "gate_refusals": 0,
                "calls": 0,
                "tool_errors": {},
                "requests": 0,
                "request_errors": 0,
                "budget_stops": 0,
                "usd_milli": 0,
                "tokens": dict.fromkeys(TOKENS, 0),
                "max_in": 0,
                "first_ms_max": 0,
                "net": 0,
                "carries": {},
                "starts": 0,
                "_ok": [],  # 成功的模型请求 (输入量, 读缓存, 耗时, 首字节)：算上下文一栏，出表前拿掉
            },
        )

    for r in rows:
        lease = r.get("lease")
        if not isinstance(lease, str) or not lease:
            continue
        k = r.get("kind")
        if k == "session":
            s = rec(lease)
            ev = r.get("event")
            if ev == "start":
                s["start_ts"], s["role"], s["target"] = r.get("ts"), r.get("role"), r.get("target")
            elif ev == "launch":
                s["model"] = r.get("model")
            elif ev == "carry" and r.get("trigger") == "start":  # 新起的会话接上：不是换窗，单列
                s["starts"] += 1
            elif ev == "carry":  # 换窗：租约不换，按接续包的来路（进度账里有笔记 / 机械包）计
                mode = str(r.get("status") or "?")
                s["carries"][mode] = s["carries"].get(mode, 0) + 1
            elif ev == "end":
                s["end_ts"] = r.get("ts")
                for f in ("status", "outcome", "cli_end", "delivered", "written", "asked_wait"):
                    s[f] = r.get(f)
                g = r.get("gate_refusals")
                if isinstance(g, Mapping):
                    s["gate_refusals"] = sum(int(v) for v in g.values())
        elif k == "tool":
            s = rec(lease)
            s["calls"] += 1
            if r.get("ok") is False:
                code = str(r.get("code") or "?")
                s["tool_errors"][code] = s["tool_errors"].get(code, 0) + 1
        elif k == "turn":
            s = rec(lease)
            s["requests"] += 1
            if r.get("why") in BUDGET_STOPS:
                s["budget_stops"] += 1
            elif int(r.get("status") or 0) >= 400:
                s["request_errors"] += 1
            s["usd_milli"] += int(r.get("usd_milli") or 0)
            for t in TOKENS:
                s["tokens"][t] += int(r.get(t) or 0)
            s["max_in"] = max(s["max_in"], sum(int(r.get(t) or 0) for t in ("in", "cache_read", "cache_write")))
            s["first_ms_max"] = max(s["first_ms_max"], int(r.get("first_ms") or 0))
            if int(r.get("status") or 0) == 200:
                size = sum(int(r.get(t) or 0) for t in INPUT)
                s["_ok"].append(
                    (size, int(r.get("cache_read") or 0), int(r.get("ms") or 0), int(r.get("first_ms") or 0))
                )
        elif k == "net":
            rec(lease)["net"] += 1
    out = []
    for s in by.values():
        if isinstance(s["start_ts"], int) and isinstance(s["end_ts"], int):
            s["minutes"] = round((s["end_ts"] - s["start_ts"]) / 60000, 1)
        s["context"] = context(s.pop("_ok"))
        out.append(s)
    return sorted(out, key=lambda s: (s["start_ts"] is None, s["start_ts"] or 0, s["lease"]))


def context(ok: Sequence[tuple[int, int, int, int]]) -> dict[str, Any] | None:
    """一个会话的上下文读数（分量账的动态半边）：ok 是按先后的成功请求 (输入量, 读缓存, 耗时, 首字节)。没有即 None。"""
    if not ok:
        return None
    tail = ok[-TAIL:]
    total = sum(x[0] for x in ok)
    return {
        "requests": len(ok),
        "first_in": ok[0][0],
        "last_in": ok[-1][0],
        "tail_in": round(sum(x[0] for x in tail) / len(tail)),
        "tail_ms": round(sum(x[2] for x in tail) / len(tail)),
        "tail_first_ms": round(sum(x[3] for x in tail) / len(tail)),
        "cache_permille": round(1000 * sum(x[1] for x in ok) / total) if total else 0,
    }


def _fp(cmd: Any) -> str:
    """命令的指纹：空白归一之后的摘要。只在内存里比对，不进读数。"""
    return hashlib.sha256(" ".join(str(cmd or "").split()).encode()).hexdigest()[:16]


def commands(events: Iterable[Mapping[str, Any]], pid: str) -> list[tuple[int, str, bool]]:
    """这道题登记过的执行留档，按账序：（时刻，命令的指纹，是不是以非零退出）。命令原文到此为止。"""
    out = []
    for e in events:
        b = e.get("body") or {}
        ex = b.get("exec")
        if e.get("problem_id") != pid or e.get("kind") != "register_artifact" or b.get("class") != "exec":
            continue
        if isinstance(ex, Mapping):
            code = ex.get("exit_code")
            out.append((int(e.get("ts") or 0), _fp(ex.get("command")), type(code) is int and code != 0))
    return out


def _in_sent_order(turns: Sequence[tuple[int, int, int]]) -> list[tuple[int, int]]:
    """一个租约的成功请求（请求编号，记账时刻，输入量）→ 按发出的先后排的（时刻，输入量）。
    运行流水是请求回来时记的，时刻是完成的时刻；换窗时上一窗还在途的那个请求回来得比新窗口头几个请求还晚，
    按完成时刻排它会插进新窗口中间，后面一个小请求就像又一次骤降，被认成命令行自己压缩。请求编号是代理放行时
    给的（同一个租约里递增），按它排就是发出的先后。老流水没有编号（或不全）时退回按时刻排。"""
    if turns and all(req > 0 for req, _, _ in turns):
        return [(ts, size) for _, ts, size in sorted(turns)]
    return sorted((ts, size) for _, ts, size in turns)


def _drops(turns: Sequence[tuple[int, int]]) -> list[dict[str, int]]:
    """一个租约里输入量骤降的地方。turns：按先后的成功请求（时刻，输入量）。之后又回到原来八成的是旁路的小请求
    （命令行另发的短请求），最后一次请求之后无从判断，都不算，也不拿它们当下一次比较的基准。
    since：骤降之前倒数第二次请求的时刻。我们换窗的记录落在 since 之后、骤降之前，这次骤降才算我们换的
    （往前多看一次：换窗时上一窗可能还有一个请求在途，回来得比换窗的记录晚）。turns 按发出的先后排
    （_in_sent_order），时刻是各自回来的时刻，所以相邻两条的时刻不一定递增。at：骤降的那一次是第几条。"""
    out: list[dict[str, int]] = []
    main = 0
    for i, (ts, size) in enumerate(turns):
        if main >= DROP_MIN and size * 2 < main:
            nxt = [s for _, s in turns[i + 1 : i + 1 + DROP_LOOK]]
            if not nxt or any(s * 5 >= main * 4 for s in nxt):
                continue
            out.append({"ts": ts, "before": main, "after": size, "since": turns[i - 2][0] if i >= 2 else 0, "at": i})
        main = size
    return out


def _edge(cmds: Sequence[tuple[int, str, bool]], ts: int) -> dict[str, int]:
    """一个边界前后各 EDGE 条命令：各有几条、其中几条的命令在这一段之前跑过、几条失败。"""
    cut = sum(1 for c in cmds if c[0] < ts)
    lo = max(0, cut - EDGE)
    seen_before, seen_after = {c[1] for c in cmds[:lo]}, {c[1] for c in cmds[:cut]}
    before, after = cmds[lo:cut], cmds[cut : cut + EDGE]
    return {
        "cmds_before": len(before),
        "repeat_before": sum(1 for c in before if c[1] in seen_before),
        "fail_before": sum(1 for c in before if c[2]),
        "cmds_after": len(after),
        "repeat_after": sum(1 for c in after if c[1] in seen_after),
        "fail_after": sum(1 for c in after if c[2]),
    }


def _told(tools: Mapping[str, Sequence[Mapping[str, Any]]]) -> dict[str, dict[str, int | None]]:
    """接续随工具返回对模型说的四种话各说了几次（tool 行的 told）；请它记一笔的那三种，说了之后 TOLD_LOOK 次工具
    调用之内（同一个租约）有没有记下一笔（checkpoint 且成功）。拦着等换窗的那一种不问记没记（那一轮就此打断）。"""
    out: dict[str, dict[str, int | None]] = {k: {"said": 0, "noted": None if k == "held" else 0} for k in TOLD}
    for calls in tools.values():
        for i, r in enumerate(calls):
            kind = r.get("told")
            if kind not in out:
                continue
            out[kind]["said"] = int(out[kind]["said"] or 0) + 1
            after = calls[i + 1 : i + 1 + TOLD_LOOK]
            if kind != "held" and any(x.get("tool") == NOTE_TOOL and x.get("ok") is True for x in after):
                out[kind]["noted"] = int(out[kind]["noted"] or 0) + 1
    return out


def _late(rows: Sequence[Mapping[str, Any]]) -> dict[str, int] | None:
    """换窗时上一窗还在途、之后才回来的请求：几次、花了多少。换窗的那一行记着那一刻这个租约放行过几个请求
    （requests，h4.carry@4 起）；流水里排在它之后、编号又不大于它的 turn 行，就是上一窗的请求迟到了——上游照样
    跑完、照样计费，输出丢了。一行只数一次。没有一行换窗的记录带这个数（老流水，或没换过窗）即 None：没有数，
    不是 0。"""
    marks: dict[str, int] = {}  # 租约 → 此刻为止最近一次换窗记下的放行数
    known = False
    seen: set[tuple[str, int]] = set()
    usd = 0
    for r in rows:
        lease, k = r.get("lease"), r.get("kind")
        if not isinstance(lease, str) or not lease:
            continue
        if k == "session" and r.get("event") == "carry" and r.get("trigger") != "start":
            if type(r.get("requests")) is int:
                marks[lease], known = int(r["requests"]), True
        elif k == "turn" and lease in marks:
            req = int(r.get("req") or 0)
            if 0 < req <= marks[lease] and (lease, req) not in seen:
                seen.add((lease, req))
                usd += int(r.get("usd_milli") or 0)
    return {"requests": len(seen), "usd_milli": usd} if known else None


def boundaries(
    rows: Iterable[Mapping[str, Any]], events: Iterable[Mapping[str, Any]], pid: str, start_ts: int = 0
) -> dict[str, Any]:
    """换窗一栏（焚决 24 第 6.2 节）。边界两种：我们换的窗（session 行 event=carry，来由不是 start），命令行自己
    压缩的（输入量骤降而那一段没有我们的记录）。逐个边界给换之前与之后的输入量、前后各 EDGE 条命令的重复与失败。
    start_ts 是这道题计时的起点（开题的时刻）：每个边界另给 min，开题后第几分。"""
    rows, events = list(rows), list(events)
    cmds = commands(events, pid)
    turns: dict[str, list[tuple[int, int, int]]] = {}
    ours: dict[str, list[Mapping[str, Any]]] = {}
    starts = 0
    lookups = {"activity": 0, "notes": 0}
    tools: dict[str, list[Mapping[str, Any]]] = {}  # 每个租约的工具调用，按流水的先后
    not_run = 0
    for r in rows:
        lease, k = r.get("lease"), r.get("kind")
        if k == "tool" and r.get("list") in lookups:
            lookups[str(r["list"])] += 1
        if k == "tool" and r.get("code") == NOT_RUN:
            not_run += 1
        if not isinstance(lease, str) or not lease:
            continue
        if k == "tool":
            tools.setdefault(lease, []).append(r)
        elif k == "turn" and int(r.get("status") or 0) == 200:
            size = sum(int(r.get(t) or 0) for t in INPUT)
            if size > 0:
                turns.setdefault(lease, []).append((int(r.get("req") or 0), int(r.get("ts") or 0), size))
        elif k == "session" and r.get("event") == "carry":
            if r.get("trigger") == "start":
                starts += 1
            else:
                ours.setdefault(lease, []).append(r)
    edges: list[dict[str, Any]] = []
    for lease in sorted(set(turns) | set(ours)):
        ts_sizes = _in_sent_order(turns.get(lease, []))
        numbered = sorted(turns.get(lease, []))
        # 与 ts_sizes 对齐的请求编号；老流水编号不全时是空的（那时只能按时刻排，下面两处退回老办法）
        reqs = [q for q, _, _ in numbered] if numbered and all(q > 0 for q, _, _ in numbered) else []
        mine = sorted(ours.get(lease, []), key=lambda r: int(r.get("ts") or 0))
        for c in mine:
            at = int(c.get("ts") or 0)
            prev = [s for t, s in ts_sizes if t <= at]
            before = int(c.get("tokens") or 0) or (prev[-1] if prev else None)
            # 换后的大小：之后头几次请求里第一个比换前小的（换窗时还在途的上一窗请求回来得晚，它和换前一样大，跳过）
            nxt = [s for t, s in ts_sizes if t > at][:DROP_LOOK]
            after = next((s for s in nxt if before is None or s < before), nxt[0] if nxt else None)
            if reqs and type(c.get("requests")) is int:
                # 换窗的记录带着那一刻的放行数（h4.carry@4 起）：换后的大小就是那之后发出的头一个请求，
                # 不用猜哪几个是迟到的
                after = next((s for q, (_, s) in zip(reqs, ts_sizes, strict=True) if q > int(c["requests"])), None)
            trig = str(c.get("trigger") or "?")
            edges.append(
                {
                    "lease": lease,
                    "ts": at,
                    "kind": trig if trig in TRIGGERS else "?",
                    "mode": str(c.get("status") or "?"),
                    "before": before,
                    "after": after,
                    "landing": c.get("landing"),
                }
            )
        marks = [int(c["requests"]) for c in mine if type(c.get("requests")) is int]
        for d in _drops(ts_sizes):
            since, i = d.pop("since"), d.pop("at")
            # 是不是我们换的。记了放行数的：骤降的那个请求是换窗之后发的、它前一个是换窗之前发的，就是（上一窗迟到
            # 几个请求都不会认错）；没记的（老流水）照旧按时刻、往前多看一次
            exact = bool(reqs) and any(reqs[i - 1] <= m < reqs[i] for m in marks)
            if not exact and not any(since < int(c.get("ts") or 0) <= d["ts"] for c in mine):
                edges.append({"lease": lease, "kind": "cli", "mode": None, "landing": None, **d})
    edges.sort(key=lambda e: (e["ts"], e["lease"]))
    for e in edges:
        e.update(_edge(cmds, e["ts"]))
        e["min"] = round((e["ts"] - start_ts) / 60000, 1)
    by = Counter(e["kind"] for e in edges)
    late = _late(rows)
    return {
        "switches": {t: by.get(t, 0) for t in (*TRIGGERS, "?") if t in TRIGGERS or by.get(t)},
        "cli_compactions": by.get("cli", 0),
        "starts": starts,
        "told": _told(tools),
        "asked": sum(int(c.get("asked") or 0) for cs in ours.values() for c in cs),
        "not_run": not_run,
        "late": late,
        "notes": sum(
            1
            for e in events
            if e.get("problem_id") == pid
            and e.get("kind") == "register_artifact"
            and (e.get("body") or {}).get("media_type") == NOTE_MEDIA
        ),
        "lookups": lookups,
        "commands": len(cmds),
        "edges": edges,
    }


def bins(rows: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """上下文分档：成功的模型请求按输入量分档，每档几次、耗时与首字节与输出量的中位、平均每次的花费。"""
    groups: list[list[tuple[int, int, int, int]]] = [[] for _ in range(len(BINS) + 1)]
    for r in rows:
        if r.get("kind") != "turn" or int(r.get("status") or 0) != 200:
            continue
        size = sum(int(r.get(t) or 0) for t in INPUT)
        i = next((i for i, top in enumerate(BINS) if size < top), len(BINS))
        groups[i].append(
            (int(r.get("ms") or 0), int(r.get("first_ms") or 0), int(r.get("out") or 0), int(r.get("usd_milli") or 0))
        )
    out = []
    for i, g in enumerate(groups):
        out.append(
            {
                "below": BINS[i] if i < len(BINS) else None,
                "requests": len(g),
                "ms_median": round(statistics.median(x[0] for x in g)) if g else None,
                "first_ms_median": round(statistics.median(x[1] for x in g)) if g else None,
                "out_median": round(statistics.median(x[2] for x in g)) if g else None,
                "usd_milli_each": round(sum(x[3] for x in g) / len(g), 2) if g else None,
            }
        )
    return out


def asks(rows: Iterable[Mapping[str, Any]]) -> dict[str, Any] | None:
    """CLI 每次模型请求要了什么（焚决 26 QY1）：成功的请求里思考力度、思考开关、输出上限各取值几次，
    按思考力度分开的每次输出均值。turn 行没有 effort 这一栏的（代理还没记的版本）不算；一条都没有即 None。"""
    out_by: dict[str, list[int]] = {}
    thinking: Counter[str] = Counter()
    max_out: Counter[int] = Counter()
    for r in rows:
        if r.get("kind") != "turn" or int(r.get("status") or 0) != 200 or "effort" not in r:
            continue
        out_by.setdefault(str(r["effort"]), []).append(int(r.get("out") or 0))
        thinking[str(r.get("thinking") or "-")] += 1
        if type(r.get("max_out")) is int:
            max_out[int(r["max_out"])] += 1
    if not out_by:
        return None
    return {
        "requests": sum(len(v) for v in out_by.values()),
        "effort": {e: {"requests": len(v), "out_mean": round(statistics.mean(v))} for e, v in sorted(out_by.items())},
        "thinking": dict(sorted(thinking.items())),
        "max_out": {str(k): n for k, n in sorted(max_out.items())},
    }


def targets(rows: Iterable[Mapping[str, Any]], group_re: str | None = None) -> list[dict[str, Any]]:
    """出站按目标归：命令次数、总耗时、头一次与最后一次、哪几个会话。

    给了 group_re 按它的第一组归（没匹配上的照原样）。"""
    pat = re.compile(group_re) if group_re else None
    by: dict[str, dict[str, Any]] = {}
    for r in rows:
        if r.get("kind") != "net" or not isinstance(r.get("target"), str):
            continue
        t = str(r["target"])
        m = pat.search(t) if pat else None
        key = m.group(1) if m and m.groups() else t
        g = by.setdefault(
            key,
            {"target": key, "commands": 0, "ms": 0, "first_ts": None, "last_ts": None, "names": set(), "leases": set()},
        )
        g["commands"] += 1
        g["ms"] += int(r.get("ms") or 0)
        ts = r.get("ts")
        if isinstance(ts, int):
            g["first_ts"] = ts if g["first_ts"] is None else min(g["first_ts"], ts)
            g["last_ts"] = ts if g["last_ts"] is None else max(g["last_ts"], ts)
        g["names"].add(t)
        if isinstance(r.get("lease"), str):
            g["leases"].add(r["lease"])
    out = [{**g, "names": len(g["names"]), "leases": sorted(g["leases"])} for g in by.values()]
    return sorted(out, key=lambda g: (-g["commands"], g["target"]))


def foci(rows: Sequence[Mapping[str, Any]], start_ts: int, group_re: str | None = None) -> dict[str, Any] | None:
    """按题限时的读数（焚决 25 第 4 节）：手上的工作对象按出站认。

    只看运行流水的 net 行。给了 group_re：只数匹配上的目标、按第一组归一（实例名换了还是同一个对象；开题就给的
    中继、平台这类匹配不上，不算对象）；没给：每个目标原样算一个对象。按先后，同一个对象连着的一段是一趟，
    一趟从它头一条出站算到下一趟头一条出站（最后一趟算到运行流水的最后一行）；中间没有出站的调用算在这一趟里。
    每个对象：停留分钟、趟数、最长一趟、开题后第几分头一次出现、花费（模型请求按发生的时刻归到那一刻的那一趟；头一个
    对象之前的不归任何对象）。提醒（tool 行 nudge）：说了几次，各在哪个对象
    上，说了之后多少分钟换到了别的对象（到最后都没换的记 None）。另给头一个对象出现之前的 exec 调用占全部 exec
    的比例（这一段不归任何对象）。一个对象都没有：None。"""
    pat = re.compile(group_re) if group_re else None
    seq: list[tuple[int, str]] = []
    for r in rows:
        t, ts = r.get("target"), r.get("ts")
        if r.get("kind") != "net" or not isinstance(t, str) or not isinstance(ts, int):
            continue
        key = t
        if pat is not None:
            m = pat.search(t)
            if m is None:
                continue
            key = m.group(1) if m.groups() else m.group(0)
        seq.append((ts, key))
    if not seq:
        return None
    last = max([int(r["ts"]) for r in rows if isinstance(r.get("ts"), int)] + [seq[-1][0]])
    runs: list[list[Any]] = []  # [对象, 起, 止]
    for ts, key in seq:
        if runs and runs[-1][0] == key:
            continue
        if runs:
            runs[-1][2] = ts
        runs.append([key, ts, last])
    by: dict[str, dict[str, Any]] = {}
    for key, a, b in runs:
        g = by.setdefault(
            key, {"focus": key, "runs": 0, "ms": 0, "longest_ms": 0, "first_ts": a, "nudges": 0, "usd_milli": 0}
        )
        g["runs"] += 1
        g["ms"] += b - a
        g["longest_ms"] = max(g["longest_ms"], b - a)
    for r in rows:
        ts = r.get("ts")
        if r.get("kind") == "turn" and isinstance(ts, int) and isinstance(r.get("usd_milli"), int):
            at = next((x for x in reversed(runs) if x[1] <= ts), None)
            if at is not None:
                by[at[0]]["usd_milli"] += int(r["usd_milli"])
    moved: list[float | None] = []
    for r in rows:
        ts = r.get("ts")
        if r.get("kind") != "tool" or r.get("nudge") != NUDGE or not isinstance(ts, int):
            continue
        cur = next((x for x in reversed(runs) if x[1] <= ts), None)
        if cur is None:
            continue
        by[cur[0]]["nudges"] += 1
        nxt = runs.index(cur) + 1 < len(runs)
        moved.append(round((cur[2] - ts) / 60000, 1) if nxt else None)
    execs = [r for r in rows if r.get("kind") == "tool" and r.get("tool") == "exec" and isinstance(r.get("ts"), int)]
    before = sum(1 for r in execs if int(r["ts"]) < seq[0][0])
    out = [
        {
            "focus": g["focus"],
            "runs": g["runs"],
            "minutes": round(g["ms"] / 60000, 1),
            "longest_min": round(g["longest_ms"] / 60000, 1),
            "first_min": round((g["first_ts"] - start_ts) / 60000, 1) if start_ts else None,
            "nudges": g["nudges"],
            "usd_milli": g["usd_milli"],
        }
        for g in by.values()
    ]
    return {
        "foci": sorted(out, key=lambda g: (-g["minutes"], g["focus"])),
        "runs": len(runs),
        "nudges": len(moved),
        "moved_after_min": moved,
        "unfocused_share": round(before / len(execs), 3) if execs else None,
    }


def alerts(rows: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [
        {k: r.get(k) for k in ("ts", "alert", "level", "key", "lease", "why") if r.get(k) is not None}
        for r in rows
        if r.get("kind") == "alert"
    ]


def milestones(events: Iterable[Mapping[str, Any]], pid: str) -> dict[str, Any]:
    """交付（时刻与结局）、求助（要等的几条、不等的几条）、追问、叫停、关题。不读任何正文。"""
    out: dict[str, Any] = {
        "deliveries": [],
        "asks_wait": 0,
        "asks_nowait": 0,
        "follow_ups": 0,
        "halts": 0,
        "closed_ts": None,
    }
    for e in events:
        if e.get("problem_id") != pid:
            continue
        k, b = e.get("kind"), e.get("body") or {}
        if k == "deliver":
            out["deliveries"].append({"seq": e["seq"], "ts": e["ts"], "outcome": b.get("outcome")})
        elif k == "ask":
            out["asks_wait" if b.get("wait") is True else "asks_nowait"] += 1
        elif k == "follow_up":
            out["follow_ups"] += 1
        elif k == "halt":
            out["halts"] += 1
        elif k == "close_problem":
            out["closed_ts"] = e["ts"]
    return out


def readout(
    events: Sequence[Mapping[str, Any]],
    rows: Sequence[Mapping[str, Any]],
    pid: str,
    start_ts: int | None = None,
    end_ts: int | None = None,
    group_re: str | None = None,
    ledger: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """ledger 是存亡账（缺省读 liangju/cunwang.json）：按各件的读数签名数这一场用没用（焚决 23）。"""
    ss = sessions(rows)
    split = time_split(events, pid, start_ts, end_ts)
    total = sum(split["ms"].values()) or 1
    ends = Counter(
        f"{s['status'] or '-'}/{s['outcome'] or '-'}/{s['cli_end'] or '-'}" for s in ss if s["end_ts"] is not None
    )
    return {
        "readout": VERSION,
        "problem": pid,
        "time": {
            **split,
            "minutes": {k: round(v / 60000, 1) for k, v in sorted(split["ms"].items())},
            "share": {k: round(v / total, 3) for k, v in sorted(split["ms"].items())},
        },
        "sessions": ss,
        "totals": {
            "sessions": len([s for s in ss if s["start_ts"] is not None]),
            "requests": sum(s["requests"] for s in ss),
            "request_errors": sum(s["request_errors"] for s in ss),
            "budget_stops": sum(s["budget_stops"] for s in ss),
            "usd_milli": sum(s["usd_milli"] for s in ss),
            "calls": sum(s["calls"] for s in ss),
            "gate_refusals": sum(s["gate_refusals"] for s in ss),
            "net": sum(s["net"] for s in ss),
            "carries": sum(sum(s["carries"].values()) for s in ss),
            "starts": sum(s["starts"] for s in ss),
        },
        "end_reasons": dict(sorted(ends.items())),
        "targets": targets(rows, group_re),
        "foci": foci(rows, int(split["start_ts"] or 0), group_re),
        "milestones": milestones(events, pid),
        "boundaries": boundaries(rows, events, pid, int(split["start_ts"] or 0)),
        "bins": bins(rows),
        "asks": asks(rows),
        "alerts": alerts(rows),
        "pieces": cunwang.usage(
            rows,
            ledger if ledger is not None else read_json(cunwang.LEDGER),
            [e for e in events if e.get("problem_id") == pid],
        ),
    }


# ---------------------------------------------------------------- 排版


def _told_lines(b: Mapping[str, Any]) -> list[str]:
    """换窗一栏里“系统说了什么、之后记没记”的那一段。流水里一样都没有（接续关着，或 h4.carry@4 之前的流水）不出。"""
    t, late = b.get("told") or {}, b.get("late")
    if not any(v["said"] for v in t.values()) and not b.get("asked") and not b.get("not_run") and late is None:
        return []
    word = {"soft": "过软线的提醒", "moved": "换了工作对象的提醒", "ask": "到线拦下调用请它先记一笔"}
    said = "；".join(f"{word[k]}说了 {t[k]['said']} 次、其中 {t[k]['noted']} 次之后记了一笔" for k in word)
    tail = "没有数（流水里没记放行数）" if late is None else f"{late['requests']} 次，共 {late['usd_milli']} 毫美元"
    return [
        f"系统随工具返回说的话（之后 {TOLD_LOOK} 次工具调用之内记没记下一笔）：{said}。"
        f"到线请它先记一笔一共说了 {b['asked']} 次（连同续的那一轮）；拦下没执行的调用 {b['not_run']} 次，"
        f"其中拦着等换窗 {t['held']['said']} 次。换窗时上一窗迟到的请求：{tail}。",
        "",
    ]


def _boundary_lines(b: Mapping[str, Any], groups: Sequence[Mapping[str, Any]]) -> list[str]:
    if not b:
        return []
    sw = b["switches"]
    word = {"topic": "切题", "soft": "软线", "hard": "硬线", "cli": "命令行自压缩", "?": "没记来由"}
    ours = "、".join(f"{word[k]} {v}" for k, v in sw.items())
    lines = [
        "",
        "## 换窗（焚决 24）",
        "",
        f"我们换窗 {sum(sw.values())} 次（{ours}），命令行自己压缩 {b['cli_compactions']} 次，"
        f"新起的会话接上 {b['starts']} 次（不算换窗）。进度账记了 {b['notes']} 笔；"
        f"翻操作清单 {b['lookups']['activity']} 次、翻进度账 {b['lookups']['notes']} 次。"
        f"这道题一共登记了 {b['commands']} 条命令。",
        "",
        *_told_lines(b),
        f"每个边界前后各看 {EDGE} 条命令：“重复”是命令与这一段之前跑过的相同（只比指纹），“失败”是非零退出。",
        "",
        "| 租约 | 第几分 | 来由 | 接续包 | 换前输入 | 换后输入 | 前：条/重复/失败 | 后：条/重复/失败 |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for e in b["edges"]:
        cells = [
            e["lease"],
            e["min"],
            word.get(e["kind"], e["kind"]),
            e["mode"] or "—",
            e["before"] if e["before"] is not None else "—",
            e["after"] if e["after"] is not None else "—",
            f"{e['cmds_before']}/{e['repeat_before']}/{e['fail_before']}",
            f"{e['cmds_after']}/{e['repeat_after']}/{e['fail_after']}",
        ]
        lines.append("| " + " | ".join(str(c) for c in cells) + " |")
    if not b["edges"]:
        lines.append("| — | — | 没有边界 | — | — | — | — | — |")
    lines += [
        "",
        "## 上下文分档",
        "",
        "| 输入量（token） | 成功请求 | 耗时中位（秒） | 首字节中位（秒） | 输出中位 | 每次（毫美元） |",
        "|---|---|---|---|---|---|",
    ]
    low = 0
    for g in groups:
        name = f"{low}–{g['below']}" if g["below"] is not None else f"{low} 以上"
        low = g["below"] or low
        if not g["requests"]:
            lines.append(f"| {name} | 0 | — | — | — | — |")
            continue
        cells = [
            name,
            g["requests"],
            round(g["ms_median"] / 1000, 1),
            round(g["first_ms_median"] / 1000, 2),
            g["out_median"],
            g["usd_milli_each"],
        ]
        lines.append("| " + " | ".join(str(c) for c in cells) + " |")
    return lines


def _focus_lines(f: Mapping[str, Any] | None) -> list[str]:
    lines = ["", "## 按题限时（焚决 25）", ""]
    if not f:
        return [*lines, "- 没有出站目标可认（或 --group-re 一个都没匹配上）"]
    lines += [
        f"出站目标归成 {len(f['foci'])} 个对象，共 {f['runs']} 趟；头一个对象出现之前的 exec 占 "
        + (f"{round(f['unfocused_share'] * 100)}%" if f["unfocused_share"] is not None else "—")
        + "（不归任何对象）。",
        "",
        "| 对象 | 停留（分钟） | 趟数 | 最长一趟 | 头一次（开题后第几分） | 毫美元 | 提醒 |",
        "|---|---|---|---|---|---|---|",
    ]
    for g in f["foci"]:
        first = g["first_min"] if g["first_min"] is not None else "—"
        cells = [g["focus"], g["minutes"], g["runs"], g["longest_min"], first, g["usd_milli"], g["nudges"]]
        lines.append("| " + " | ".join(str(c) for c in cells) + " |")
    if f["nudges"]:
        after = "、".join("没换" if x is None else f"{x} 分" for x in f["moved_after_min"])
        lines += ["", f"提醒说了 {f['nudges']} 次；说了之后多久换到别的对象：{after}。"]
    else:
        lines += ["", "提醒一次没说。"]
    return lines


def _ask_lines(a: Mapping[str, Any] | None) -> list[str]:
    lines = ["", "## CLI 要了什么（焚决 26）", ""]
    if not a:
        return [*lines, "- 模型请求里没有这几栏（代理还没记的版本）"]
    lines += ["| 思考力度 | 请求 | 每次输出均值 |", "|---|---|---|"]
    lines += [f"| {e} | {v['requests']} | {v['out_mean']} |" for e, v in a["effort"].items()]
    lines += ["", "思考开关：" + "、".join(f"{k} {n} 次" for k, n in a["thinking"].items()) + "。"]
    if a["max_out"]:
        lines.append("输出上限：" + "、".join(f"{k} {n} 次" for k, n in a["max_out"].items()) + "。")
    return lines


def markdown(r: Mapping[str, Any]) -> str:
    t = r["time"]
    lines = [f"# 跑完的读数：{r['problem']}", "", "## 时间怎么花的", "", "| 状态 | 分钟 | 占比 |", "|---|---|---|"]
    for k, m in sorted(t["minutes"].items(), key=lambda kv: -kv[1]):
        lines.append(f"| {STATE_WORD.get(k, k)} | {m} | {round(t['share'][k] * 100)}% |")
    lines += ["", f"有访问申请等人批：{round(t['pending_ms'] / 60000, 1)} 分钟（可与上面任何一种同时）。", ""]
    lines += [
        "## 逐会话",
        "",
        "| 租约 | 种类 | 分钟 | 结束 | 交付或写回 | 工具调用 | 模型请求（错） | 毫美元 | 最大输入 | 闸退回 | 出站 |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for s in r["sessions"]:
        end = "/".join(str(s[f]) for f in ("status", "outcome", "cli_end") if s[f]) or "—"
        handed = s["delivered"] or s["written"] or ("要等的求助" if s["asked_wait"] else "—")
        role = s["role"] or "—"
        if s["target"]:
            role += f"（{s['target']}）"
        mins = s["minutes"] if s["minutes"] is not None else "—"
        reqs = f"{s['requests']}（{s['request_errors']}）"
        cells = [
            s["lease"],
            role,
            mins,
            end,
            handed,
            s["calls"],
            reqs,
            s["usd_milli"],
            s["max_in"],
            s["gate_refusals"],
            s["net"],
        ]
        lines.append("| " + " | ".join(str(c) for c in cells) + " |")
    tot = r["totals"]
    lines += [
        "",
        f"合计：{tot['sessions']} 个会话，模型请求 {tot['requests']} 次"
        f"（出错 {tot['request_errors']}、预算挡下 {tot['budget_stops']}），{tot['usd_milli']} 毫美元，"
        f"工具调用 {tot['calls']} 次，交付闸退回 {tot['gate_refusals']} 次，出站命令 {tot['net']} 条。",
        "",
        "## 上下文（分量账的动态半边）",
        "",
        f"成功的模型请求里：头一次与最后一次的输入量（token），尾段（最后 {TAIL} 次）平均每次的输入量、耗时与首字节，"
        "读缓存占输入的比例，换了几次窗。",
        "",
        "| 租约 | 成功请求 | 头一次输入 | 最后一次输入 | 尾段输入 "
        "| 尾段耗时（秒） | 尾段首字节（秒） | 读缓存 | 接续 |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for s in r["sessions"]:
        c = s["context"]
        if c is None:
            continue
        carried = "、".join(f"{k} {v}" for k, v in sorted(s["carries"].items())) or "—"
        cells = [
            s["lease"],
            c["requests"],
            c["first_in"],
            c["last_in"],
            c["tail_in"],
            round(c["tail_ms"] / 1000, 1),
            round(c["tail_first_ms"] / 1000, 1),
            f"{round(c['cache_permille'] / 10)}%",
            carried,
        ]
        lines.append("| " + " | ".join(str(x) for x in cells) + " |")
    lines += _boundary_lines(r.get("boundaries") or {}, r.get("bins") or [])
    lines += _ask_lines(r.get("asks"))
    lines += [
        "",
        "## 结束原因",
        "",
    ]
    lines += [f"- {k}：{v}" for k, v in r["end_reasons"].items()] or ["- 没有结束的会话"]
    lines += ["", "## 出站目标", "", "| 目标 | 命令 | 耗时（秒） | 名字数 | 会话数 |", "|---|---|---|---|---|"]
    for g in r["targets"]:
        lines.append(
            f"| {g['target']} | {g['commands']} | {round(g['ms'] / 1000)} | {g['names']} | {len(g['leases'])} |"
        )
    lines += _focus_lines(r.get("foci"))
    m = r["milestones"]
    lines += ["", "## 交付与求助", ""]
    lines += [f"- 交付 seq {d['seq']}：{d['outcome']}" for d in m["deliveries"]] or ["- 没有交付"]
    asks = f"要等的 {m['asks_wait']} 条，不等的 {m['asks_nowait']} 条"
    lines.append(f"- 求助：{asks}；追问 {m['follow_ups']} 次；叫停 {m['halts']} 次")
    lines += ["", "## 告警", ""]
    lines += [f"- {a.get('alert')}（{a.get('level')}）{a.get('why') or ''}" for a in r["alerts"]] or ["- 没有告警"]
    lines += ["", "## 各件用没用（存亡账，焚决 23）", ""]
    lines += cunwang.usage_lines(r.get("pieces") or {}) or ["- 存亡账里没有在试用或留下的件"]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- 读与写


def _get(url: str) -> Any:
    with urllib.request.urlopen(url, timeout=30) as resp:  # noqa: S310  只读本机的全栈
        return json.loads(resp.read().decode("utf-8"))


def fetch(url: str, pid: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """从在跑的全栈读一道题的整本事件账与整份运行流水（按游标翻页）。"""
    base = url.rstrip("/")
    events: list[dict[str, Any]] = []
    after = 0
    while True:
        got = _get(f"{base}/v1/problems/{pid}/events?after={after}&limit=1000")["events"]
        if not got:
            break
        events += got
        after = int(got[-1]["seq"])
    rows: list[dict[str, Any]] = []
    after = 0
    while True:
        page = _get(f"{base}/v1/problems/{pid}/telemetry?after={after}&limit=5000")
        if not page["items"]:
            break
        rows += page["items"]
        after = int(page["next_after"])
    return events, rows


def when(s: str | None) -> int | None:
    """毫秒整数或 ISO 时刻（带 Z 或时区）→ 毫秒。"""
    if s is None:
        return None
    if s.isdigit():
        return int(s)
    t = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    if t.tzinfo is None:
        raise SystemExit(f"时刻要带时区：{s}")
    return int(t.timestamp() * 1000)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="liangju.readout", description="一道题跑完的读数（19 YH12 ④）")
    ap.add_argument("--problem", required=True)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--url", help="在跑的全栈，如 http://127.0.0.1:8100")
    src.add_argument("--events", type=Path, help="存下来的事件（JSON 列表，或 {events: [...]}）")
    ap.add_argument("--telemetry", type=Path, help="与 --events 一起：这道题的运行流水 .jsonl")
    ap.add_argument("--start", help="从什么时候算（毫秒或 ISO，缺省开题那一刻）")
    ap.add_argument("--end", help="算到什么时候（毫秒或 ISO，缺省最后一条事件；平台窗口到点就填它）")
    ap.add_argument("--group-re", help="出站目标按这条正则的第一组归，如平台题的实例名")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--md", type=Path)
    a = ap.parse_args(argv)
    if a.url:
        events, rows = fetch(a.url, a.problem)
    else:
        raw = read_json(a.events)
        events = raw["events"] if isinstance(raw, dict) else raw
        rows = read_jsonl(a.telemetry) if a.telemetry else []
    r = readout(events, rows, a.problem, when(a.start), when(a.end), a.group_re)
    write_json(a.out, r)
    if a.md:
        a.md.write_text(markdown(r), encoding="utf-8")
    t = r["totals"]
    print(f"{a.problem}：{t['sessions']} 个会话、{t['requests']} 次模型请求、{t['usd_milli']} 毫美元 → {a.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
