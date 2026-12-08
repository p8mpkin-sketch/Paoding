"""运行告警（焚决 19 YH12 ③）：规则跑在运行流水与事件账上，告警写回运行流水（kind=alert），可另配一条命令收。

在全栈里跑（哮天犬每一轮之后顺带一次），不依附任何对话：盯跑的人走开、对话断了，告警照样落在流水里，
`pd watch` 与任务页从流水里读。只读：不往题里写任何东西；告警命令拿到的也只有这一行元数据。

规则（阈值的缺省在 DEFAULTS，config 的 alerts 节可改）：

| 规则 | 什么时候 | 一次的单位 |
|---|---|---|
| waiting_human | 做完模型的题停在“等你答复”（要等的求助） | 一条求助 |
| delivered | 这一轮交付了（why 是 outcome） | 一次交付 |
| exhausted | 钱、token 或墙钟到了界限、没交付（why 是哪一条） | 一轮一条界限 |
| no_session | 题在等派会话（scheduling），no_session_s 秒还没有在途会话 | 一段 |
| fail_streak | 求解会话接连以故障结束，到 fail_streak 次（retrying） | 一段接连 |
| waiting_config | 司南“等配置”（没有会话后端、密钥没设）超过 config_wait_s 秒 | 一段 |
| access_pending | 有访问申请等人批，超过 access_wait_s 秒 | 一段 |
| closing | 会话被叫收尾（哮天犬的 soft） | 一个租约 |
| gate_refusals | 一个会话的交付被交付闸退回到 gate_refusals 次 | 一个租约 |
| reviewed | 复核会话交回读数 | 一次复核 |
| upstream_errors | 一道题最近 10 次模型请求里出错（4xx/5xx，预算挡下的不算）过三成、至少 6 次样本 | 一段 |
| context_high | 一次模型请求的输入（含缓存）过了模型档案登记的上下文窗口的 context_pct% | 一个租约 |

同一 (题, 规则, key) 只报一次；全栈重启后从流水里已有的告警认回来，不重报。
"""

from __future__ import annotations

import json
import logging
import subprocess
import threading
from collections import deque
from collections.abc import Callable, Mapping
from typing import Any

from paoding_adapter.contract import Telemetry
from paoding_graph.contract import run_state

LOG = logging.getLogger("alerts")

DEFAULTS: dict[str, Any] = {
    "no_session_s": 300,
    "config_wait_s": 600,
    "access_wait_s": 600,
    "fail_streak": 3,
    "gate_refusals": 3,
    "context_pct": 80,
    "cmd": [],  # 收告警的命令（argv）：每条告警起一次，标准输入是这一行 JSON；不配即只写流水
}
WARN = frozenset(
    {
        "waiting_human",
        "exhausted",
        "no_session",
        "fail_streak",
        "waiting_config",
        "access_pending",
        "upstream_errors",
        "context_high",
    }
)
CONFIG_WAITS = frozenset({"no_backend", "no_key"})
BUDGET_STOPS = frozenset({"task_reserve_exhausted", "problem_budget_exhausted", "global_cap_exhausted"})
ERR_WINDOW, ERR_MIN, ERR_RATE = 10, 6, 0.3


def alerts_config(raw: object) -> dict[str, Any]:
    """config 的 alerts 节：只认 DEFAULTS 里的键；秒数与次数是正整数，cmd 是字符串列表。"""
    if raw is None:
        return dict(DEFAULTS)
    if not isinstance(raw, Mapping) or set(raw) - set(DEFAULTS):
        raise ValueError(f"alerts 只认 {sorted(DEFAULTS)} 这几项")
    out = {**DEFAULTS, **raw}
    for k, v in out.items():
        if k == "cmd":
            if not isinstance(v, list) or not all(isinstance(x, str) and x for x in v):
                raise ValueError("alerts.cmd 是命令的参数列表（字符串），不配就写 []")
        elif type(v) is not int or v <= 0:
            raise ValueError(f"alerts.{k} 是正整数，不是 {v!r}")
    return out


class Alerts:
    """state：取事件账的当前状态；clock：毫秒（与事件账同一把钟）；spawn：起告警命令（测试替换）。"""

    def __init__(
        self,
        tel: Telemetry,
        state: Callable[[], Mapping[str, Any]],
        cfg: Mapping[str, Any] | None = None,
        clock: Callable[[], int] | None = None,
        spawn: Callable[[list[str], bytes], None] | None = None,
    ):
        self.tel, self.state, self.cfg = tel, state, alerts_config(cfg)
        self.clock = clock or tel.clock
        self.spawn = spawn or _spawn
        self._lock = threading.Lock()
        self._said: set[tuple[str, str, str]] = set()
        self._since: dict[tuple[str, str], int] = {}  # (题, 情形) → 这一段从什么时候起（毫秒）
        self._config_wait: dict[str, tuple[str, int]] = {}  # 题 → (等的是什么, 从什么时候起)
        self._gate: dict[str, int] = {}  # 租约 → 交付闸退回了几次
        self._window: dict[str, int] = {}  # 租约 → 模型档案登记的上下文窗口
        self._turns: dict[str, deque[bool]] = {}  # 题 → 最近几次模型请求出没出错
        self._erring: set[str] = set()  # 正处在“上游出错多”这一段的题
        tel.listen(self._seen)

    # ---------- 认回已报过的 ----------

    def seed(self, pids: list[str]) -> None:
        """全栈起来时：这些题的流水里已有的告警认作报过（重启不重报）。"""
        for pid in pids:
            after = 0
            while True:
                got = self.tel.read(pid, after, 5000)
                for row in got["items"]:
                    if row.get("kind") == "alert":
                        self._said.add((pid, str(row.get("alert")), str(row.get("key"))))
                if not got["items"]:
                    break
                after = got["next_after"]

    # ---------- 逐条累计（流水的回调） ----------

    def _seen(self, pid: str, row: dict[str, Any]) -> None:
        kind = row.get("kind")
        if kind == "tool" and row.get("code") == "not_final" and row.get("lease"):
            lease = str(row["lease"])
            with self._lock:
                n = self._gate[lease] = self._gate.get(lease, 0) + 1
            if n == self.cfg["gate_refusals"]:
                self._raise(pid, "gate_refusals", lease, lease=lease, why=str(n))
        elif kind == "session" and row.get("event") == "launch" and row.get("window"):
            with self._lock:
                self._window[str(row["lease"])] = int(row["window"])
        elif kind == "turn":
            self._turn(pid, row)
        elif kind == "dog" and row.get("action") == "soft" and row.get("lease"):
            self._raise(pid, "closing", str(row["lease"]), lease=str(row["lease"]))
        elif kind == "sched" and row.get("event") in ("started", "wait", "stop", "closed"):
            with self._lock:
                if row.get("event") == "wait" and row.get("why") in CONFIG_WAITS:
                    self._config_wait.setdefault(pid, (str(row["why"]), int(row["ts"])))
                else:
                    self._config_wait.pop(pid, None)

    def _turn(self, pid: str, row: dict[str, Any]) -> None:
        if row.get("why") in BUDGET_STOPS:  # 预算挡下的是定论，不是上游出错
            return
        bad = int(row.get("status") or 0) >= 400
        with self._lock:
            q = self._turns.setdefault(pid, deque(maxlen=ERR_WINDOW))
            q.append(bad)
            rate = sum(q) / len(q)
            start = len(q) >= ERR_MIN and rate > ERR_RATE and pid not in self._erring
            if start:
                self._erring.add(pid)
            elif rate <= ERR_RATE:
                self._erring.discard(pid)
            window = self._window.get(str(row.get("lease")))
        if start:
            self._raise(pid, "upstream_errors", str(row.get("n")), why=f"{sum(q)}/{len(q)}")
        used = sum(int(row.get(k) or 0) for k in ("in", "cache_read", "cache_write"))
        if window and used * 100 >= window * self.cfg["context_pct"]:
            lease = str(row.get("lease"))
            self._raise(pid, "context_high", lease, lease=lease, why=f"{used * 100 // window}%")

    # ---------- 每一轮 ----------

    def tick(self) -> None:
        now = self.clock()
        st = self.state()
        for pid, p in sorted(st["problems"].items()):
            if p.get("closed"):
                continue
            with self._lock:
                w = self._config_wait.get(pid)
            if w is not None and now - w[1] >= self.cfg["config_wait_s"] * 1000:
                self._raise(pid, "waiting_config", str(w[1]), why=w[0])
            for r in p.get("reviews") or []:
                self._raise(pid, "reviewed", str(r["id"]), why=str(r["id"]))
            rs = run_state(st, pid)  # type: ignore[arg-type]
            if rs is None:  # 不是做完模型的题：下面几条只对它有意义
                continue
            s = rs["state"]
            start = max([int(p["opened_seq"]), *(int(u["seq"]) for u in p.get("follow_ups") or [])])
            if s == "asked":
                self._raise(pid, "waiting_human", str(rs["ask"]), why=str(rs["ask"]))
            elif s == "delivered":
                self._raise(pid, "delivered", str(rs["delivery"]), why=str(rs["outcome"]))
            elif s == "exhausted":
                self._raise(pid, "exhausted", f"{start}:{rs['axis']}", why=str(rs["axis"]))
            elif s == "retrying" and int(rs["fails"]) >= self.cfg["fail_streak"]:
                self._raise(pid, "fail_streak", _last_solve(st, pid), why=str(rs["fails"]))
            self._lasting(pid, "no_session", s == "scheduling", now, self.cfg["no_session_s"])
            self._lasting(pid, "access_pending", bool(rs.get("requests_pending")), now, self.cfg["access_wait_s"])

    def _lasting(self, pid: str, rule: str, on: bool, now: int, after_s: int) -> None:
        """一种情形持续到 after_s 秒报一次；情形断了重新计。key 是这一段的起点。"""
        with self._lock:
            if not on:
                self._since.pop((pid, rule), None)
                return
            since = self._since.setdefault((pid, rule), now)
        if now - since >= after_s * 1000:
            self._raise(pid, rule, str(since), why=f"{(now - since) // 1000}s")

    def _raise(self, pid: str, rule: str, key: str, **fields: Any) -> None:
        with self._lock:
            if (pid, rule, key) in self._said:
                return
            self._said.add((pid, rule, key))
        level = "warn" if rule in WARN else "info"
        self.tel.emit(pid, "alert", alert=rule, level=level, key=key, **fields)
        LOG.info("告警 %s %s（%s）%s", pid, rule, level, fields.get("why") or "")
        if self.cfg["cmd"]:
            line = {"problem": pid, "alert": rule, "level": level, "key": key, **fields}
            self.spawn(list(self.cfg["cmd"]), json.dumps(line, ensure_ascii=False, sort_keys=True).encode())


def _last_solve(st: Mapping[str, Any], pid: str) -> str:
    ended = [l for l in st["leases"].values() if l["problem_id"] == pid and l["kind"] == "solve" and not l["active"]]
    return str(max(ended, key=lambda l: int(l.get("ended_seq") or 0))["id"]) if ended else "-"


_broken: set[str] = set()


def _spawn(argv: list[str], data: bytes) -> None:
    """起告警命令，不等它：标准输入写这一行就关。起不来只说一次。"""
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        assert proc.stdin is not None
        proc.stdin.write(data + b"\n")
        proc.stdin.close()
        threading.Thread(target=proc.wait, daemon=True).start()  # 收尸，不留僵尸进程
    except OSError as e:
        if argv[0] not in _broken:
            _broken.add(argv[0])
            LOG.warning("告警命令起不来（%s）：%s；告警照样写在运行流水里", argv[0], e)
