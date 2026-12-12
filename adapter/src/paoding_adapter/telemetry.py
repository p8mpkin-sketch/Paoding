"""运行流水（焚决 19 YH12）：每道题一份只追加的元数据流水，给盯跑、告警与跑完之后的读数用。

第四轮评测收读数时，有四样只能事后从几处日志里拼：交付闸退回了几次、会话为什么结束、司南派不派与理由、
哮天犬做了什么。这里把它们写成同一份流水，按题分文件（`<目录>/<题>.jsonl`），一行一条：

    {"n": 本题第几条, "ts": 毫秒（与事件账同一把钟）, "kind": 种类, …字段}

种类与字段在 FIELDS 里列死（会话是哪一种用 role：bootstrap、reason、explore、solve、verify……）：

- `tool`：会话的每次工具调用。租约、工具名、成败、错误码、耗时；show 翻操作清单或进度账时多记是哪一种（list）。
- `session`：会话开始（event=start）与结束（event=end）。结束一条把散在三处的结局合在一起：运行器的状态、
  释放时的结局、CLI 最后一轮自报的结束方式（cli_end）与退出码、轮数、工具次数、耗时、花费、交付或写回的结局、
  交付闸退回的计数。
- `sched`：司南的决定。开了会话（started）、在等（wait，why 是等什么）、停了（stop，why 是停的理由码）、
  收回会话（collected）、题关了（closed）。同一个“等”连着只记一次。
- `dog`：哮天犬的动作（expired、soft、killed、closed、limit、unhealthy）。
- `net`：做完模型的一条命令连过的目标，一个目标一条（出口网关的放行记账）。
- `turn`：每次模型请求（端点代理记）：状态码、首字节与总耗时、token 四段、花费；挡在门口的带理由码。
- `alert`：告警（scripts/alerts.py 的规则写的）。

**只记元数据。** 字段之外多一个键即是缺陷（ValueError，调用点是本仓库里固定的几处，测试逐处覆盖）；
字符串截到 SHORT 个字符——这里只放代码、编号与名字，不放命令、答案、模型输出与题面。监控只读：流水不进
事件账，会话看到的东西逐字不变，体质零行。

**写不进去不拦路。** 磁盘满、目录没权限：记一行告警、丢这一条，会话与调度照常。
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

LOG = logging.getLogger("adapter")

FIELDS: Mapping[str, frozenset[str]] = {
    # list：show 用的是接续的哪一种列法（activity | notes；别的调用没有这个键）；told：接续随这次返回对模型说了
    # 哪一种话（soft | moved | ask | held，只有枚举值；没说即没有这个键）
    # nudge：随这次返回提醒了（值是提醒的名字：按题限时 focus-box、钱池叫先写回 pool-wrap）；box：按题限时那一趟的
    # 计数（run_s、box_s、quiet_s、nth）；nap：纯 sleep 没执行、改成等（秒数），nap_on：等的是什么（subtasks | jobs |
    # nothing）；rehand：这次调用前系统把被截断的件同名再交了几件
    "tool": frozenset({"lease", "tool", "ok", "code", "ms", "list", "told", "nudge", "box", "nap", "nap_on", "rehand"}),
    "session": frozenset(
        {
            "lease",
            "event",
            "role",
            "target",
            "model",
            "status",
            "outcome",
            "cli_end",
            "exit",
            "rounds",
            "calls",
            "ms",
            "usd_milli",
            "requests",
            "delivered",
            "written",
            "asked_wait",
            "gate_refusals",
            "window",
            # 接续（event=carry，焚决 24）：换窗的来由（topic | soft | hard | start）、换之前的上下文（token）、
            # 新窗口“⑧ 接续”一节的字数
            "trigger",
            "tokens",
            "landing",
            # @4：到硬线请模型补一笔说了几次；换窗前在工具端拦下没执行的调用几次
            "asked",
            "held",
        }
    ),
    "sched": frozenset({"event", "why", "role", "target", "lease", "in_flight", "retry", "wait_s"}),
    "dog": frozenset({"action", "lease", "why"}),
    # 每次模型请求（端点代理）：状态码、首字节与总耗时（毫秒）、token 四段、毫美元。挡在代理门口的（预算、令牌、
    # 密钥没设、连不上上游）也记一条，why 是理由码。effort、thinking、max_out：CLI 这次要了什么（焚决 26 QY1）
    "turn": frozenset(
        {
            "lease",
            "req",
            "status",
            "why",
            "first_ms",
            "ms",
            "model",
            "in",
            "out",
            "cache_read",
            "cache_write",
            "usd_milli",
            "effort",
            "thinking",
            "max_out",
        }
    ),
    # 出站（19 YH12 ②）：做完模型的一条命令连过哪个目标（出口网关放行的“地址:端口”或名字:端口），一个目标一条，
    # 带这条命令的退出码与耗时。按目标就能把次数与时间归到平台上的哪道题
    "net": frozenset({"lease", "target", "exit", "ms"}),
    # 告警（19 YH12 ③，scripts/alerts.py）：alert 是规则名，key 是这条告警针对的那件事（求助、交付、租约……），
    # 同一 (题, 规则, key) 只报一次，全栈重启后从流水里认回来
    "alert": frozenset({"alert", "level", "key", "lease", "why"}),
}
# 每一行自己的三栏，种类的字段不许重名（重了会把行号盖掉）
ROW = frozenset({"n", "ts", "kind"})
assert not any(ROW & f for f in FIELDS.values()), "流水字段与行的 n、ts、kind 重名"
SHORT = 80  # 字符串值的上限：代码、编号、名字用不到这么长
STACK = "_stack"  # 不属于哪一道题的（后端不健康之类）记在这一份里
_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")


def _ms() -> int:
    return int(time.time() * 1000)


def _value(kind: str, k: str, v: Any) -> Any:
    if v is None or isinstance(v, (bool, int, float)):
        return v
    if isinstance(v, str):
        return v[:SHORT]
    if isinstance(v, Mapping) and all(isinstance(x, str) and type(n) is int for x, n in v.items()):
        return {x[:SHORT]: n for x, n in v.items()}  # 只有计数（gate_refusals）是这个形状
    raise ValueError(f"流水 {kind}.{k} 只收标量或计数表，不收 {type(v).__name__}")


class Telemetry:
    """root 为 None 即不记（测试台、没配目录的组装根）。线程安全：会话线程、调度线程、哮天犬同时写。"""

    def __init__(self, root: Path | None, clock: Callable[[], int] = _ms):
        self.root = root
        self.clock = clock
        self._lock = threading.Lock()
        self._n: dict[str, int] = {}
        self._broken = False
        self._listeners: list[Callable[[str, dict[str, Any]], None]] = []

    def listen(self, fn: Callable[[str, dict[str, Any]], None]) -> None:
        """每记一条之后回调 fn(题, 这一条)（在锁外；写不进去的那条不回调）。告警的规则据此逐条累计，不回读文件。"""
        self._listeners.append(fn)

    def emit(self, pid: str, kind: str, /, **fields: Any) -> None:
        if kind not in FIELDS:
            raise ValueError(f"流水没有 {kind} 这一种")
        extra = fields.keys() - FIELDS[kind]
        if extra:
            raise ValueError(f"流水 {kind} 只收 {sorted(FIELDS[kind])}，多了 {sorted(extra)}")
        body = {k: _value(kind, k, v) for k, v in fields.items() if v is not None}
        if self.root is None:
            return
        if not _NAME.fullmatch(pid):
            raise ValueError(f"题号 {pid!r} 不能当流水的文件名")
        path = self.root / f"{pid}.jsonl"
        with self._lock:
            try:
                n = self._n.get(pid)
                head = ""
                if n is None:  # 本进程第一次写这一份：接着已有的编号；上次断在半行上就先另起一行
                    n, torn = _count(path)
                    head = "\n" if torn else ""
                n += 1
                line = {"n": n, "ts": self.clock(), "kind": kind, **body}
                self.root.mkdir(parents=True, exist_ok=True)
                with path.open("a", encoding="utf-8") as f:
                    f.write(head + json.dumps(line, ensure_ascii=False, sort_keys=True) + "\n")
                self._n[pid] = n
            except OSError as e:
                if not self._broken:  # 只说一次：写不进去时每次工具调用都来一行会淹掉日志
                    LOG.warning("运行流水写不进去（%s）：%s；之后的照丢不再提示", path, e)
                self._broken = True
                return
        for fn in self._listeners:
            fn(pid, line)

    def read(self, pid: str, after: int = 0, limit: int = 2000, kind: str | None = None) -> dict[str, Any]:
        """第 after 条之后的至多 limit 条。没有这份流水即空。

        给了 kind 只要这一种（任务页的告警条只读 alert）：next_after 照样走到看过的最后一条，
        下一次不从头再翻那些不要的。"""
        if kind is not None and kind not in FIELDS:
            raise ValueError(f"运行流水没有 {kind!r} 这一种")
        items: list[dict[str, Any]] = []
        total = 0
        last = max(after, 0)
        full = False
        if self.root is not None and _NAME.fullmatch(pid):
            path = self.root / f"{pid}.jsonl"
            if path.is_file():
                with self._lock, path.open(encoding="utf-8") as f:
                    for raw in f:
                        if not raw.strip():
                            continue
                        try:
                            row = json.loads(raw)
                        except ValueError:  # 写到一半断电的那一行：跳过，不让整份读不出，也不占编号
                            continue
                        total += 1
                        n = int(row.get("n", 0))
                        if n <= after or full:
                            continue
                        if kind is not None and row.get("kind") != kind:
                            last = n
                            continue
                        items.append(row)
                        last = n
                        full = len(items) >= limit  # 满了就停在这一条：后面的（要的不要的）下一次接着翻
        return {"problem": pid, "items": items, "next_after": last, "total": total}


def _count(path: Path) -> tuple[int, bool]:
    """已有几条（读得出的行）、最后一行是不是断在半截（没有换行）。"""
    if not path.is_file():
        return 0, False
    n, last = 0, ""
    with path.open(encoding="utf-8") as f:
        for raw in f:
            last = raw
            if raw.strip():
                try:
                    json.loads(raw)
                except ValueError:
                    continue
                n += 1
    return n, bool(last) and not last.endswith("\n")


OFF = Telemetry(None)
