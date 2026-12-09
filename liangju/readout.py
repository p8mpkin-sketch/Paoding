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
  压缩接续（h4.carry，session 行 event=carry）接续了几次、各是哪一种。开局固定的那一半在评测台的分量账里。
- **出站目标**：net 行按目标归（给了 group_re 就按它取的那一段归，比如平台题的实例名）。
- **交付、求助、结束原因、告警**。

只读元数据：事件只看种类、时刻、交付的结局与求助“要不要等”，不读交付的答案、求助的话、命令与输出；
流水本来就只有元数据。量具（ci/check_liangju.py）：改它不和被量的东西同一个改动。

用法（读数只留在跑的那台机器上，不进仓库）：

    python -m liangju.readout --url http://127.0.0.1:8100 --problem kt-… \\
        [--start 2026-12-08T11:27:29Z] [--end 2026-12-08T17:27:29Z] [--group-re 'bench-r\\d+-(.+)-[0-9a-f]{4}:'] \\
        --out readout.json [--md readout.md]
    python -m liangju.readout --events events.json --telemetry kt-….jsonl --problem kt-… --out readout.json
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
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

VERSION = 3  # 2：逐会话加上下文一栏（焚决 22 TN4）；3：各件用没用（存亡账，焚决 23）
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
            elif ev == "carry":  # 压缩接续：租约不换，按接续包的来路（模型交了摘要 / 机械包）计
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
        },
        "end_reasons": dict(sorted(ends.items())),
        "targets": targets(rows, group_re),
        "milestones": milestones(events, pid),
        "alerts": alerts(rows),
        "pieces": cunwang.usage(
            rows,
            ledger if ledger is not None else read_json(cunwang.LEDGER),
            [e for e in events if e.get("problem_id") == pid],
        ),
    }


# ---------------------------------------------------------------- 排版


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
        "读缓存占输入的比例，压缩接续了几次。",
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
