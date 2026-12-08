"""pd watch（焚决 19 YH12 ③）：跟着一道题的运行流水，告警当场打一行，每隔一段打一行概况。只读。

    pd watch <题>             跟着跑：告警当场打，每 --every 秒一行概况（这一段里开了几个会话、调了几次工具……）
    pd watch <题> --once      把到目前为止的整份流水汇总成一段就退出

流水里只有元数据（工具名、成败、错误码、耗时、会话怎么结束、司南与哮天犬的决定、告警），这里也只打这些。
"""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from typing import Any, Protocol


class _Remote(Protocol):
    def call(self, method: str, path: str, body: dict | None = None) -> tuple[int, dict]: ...


RULE_WORD = {
    "waiting_human": "停下等人答复",
    "delivered": "交付了",
    "exhausted": "到了界限",
    "no_session": "该派会话却一直没有会话",
    "fail_streak": "会话接连失败",
    "waiting_config": "等配置（会话后端或密钥）",
    "access_pending": "访问申请等人批",
    "closing": "会话被叫收尾",
    "gate_refusals": "交付被交付闸退回多次",
    "reviewed": "复核交回读数",
    "upstream_errors": "模型端点出错多",
    "context_high": "上下文快满了",
}


def add_parser(sp: Any) -> None:
    w = sp.add_parser("watch", help="跟着一道题的运行流水：告警与概况（只读）")
    w.add_argument("target")
    w.add_argument("--once", action="store_true", help="汇总到目前为止的流水就退出")
    w.add_argument("--every", type=int, default=60, help="概况的间隔（秒）")
    w.add_argument("--poll", type=float, default=5.0, help="读流水的间隔（秒）")


def _hms(ts: object) -> str:
    return time.strftime("%H:%M:%S", time.localtime(int(ts) / 1000)) if isinstance(ts, int) else "--:--:--"


def alert_line(row: Mapping[str, Any]) -> str:
    rule = str(row.get("alert"))
    tail = "，".join(str(x) for x in (row.get("why"), row.get("lease")) if x)
    mark = "[告警]" if row.get("level") == "warn" else "[提示]"
    return f"{mark} {_hms(row.get('ts'))} {RULE_WORD.get(rule, rule)}（{rule}）{'：' + tail if tail else ''}"


def summarize(rows: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """一段流水的概况：会话开了几个、结束了几个及怎么结束、工具调用几次与出错码、司南与哮天犬做了什么。"""
    started: list[str] = []
    ended: Counter[str] = Counter()
    tools: Counter[str] = Counter()
    errors: Counter[str] = Counter()
    sched: Counter[str] = Counter()
    dog: Counter[str] = Counter()
    alerts: list[Mapping[str, Any]] = []
    turns: Counter[str] = Counter()
    net: Counter[str] = Counter()
    usd = 0
    for r in rows:
        k = r.get("kind")
        if k == "session" and r.get("event") == "start":
            started.append(str(r.get("lease")))
        elif k == "session" and r.get("event") == "end":
            how = "/".join(str(x) for x in (r.get("outcome"), r.get("delivered") or r.get("cli_end")) if x)
            ended[how or str(r.get("status"))] += 1
            usd += int(r.get("usd_milli") or 0)
        elif k == "tool":
            tools[str(r.get("tool"))] += 1
            if r.get("ok") is False:
                errors[str(r.get("code"))] += 1
        elif k == "sched" and r.get("event") in ("wait", "stop"):
            sched[f"{r.get('event')}:{r.get('why')}"] += 1
        elif k == "dog":
            dog[str(r.get("action"))] += 1
        elif k == "alert":
            alerts.append(r)
        elif k == "turn":
            turns["ok" if r.get("status") == 200 else str(r.get("why") or r.get("status"))] += 1
        elif k == "net":
            net[str(r.get("target"))] += 1
    return {
        "started": started,
        "ended": dict(ended),
        "tools": dict(tools),
        "errors": dict(errors),
        "sched": dict(sched),
        "dog": dict(dog),
        "alerts": alerts,
        "turns": dict(turns),
        "net": dict(net),
        "usd_milli": usd,
    }


def summary_line(s: Mapping[str, Any], in_flight: int) -> str:
    def kv(c: Mapping[str, int]) -> str:
        return "、".join(f"{k}×{v}" for k, v in sorted(c.items(), key=lambda x: (-x[1], x[0])))

    calls = sum(s["tools"].values())
    parts = [
        f"在途会话 {in_flight}",
        f"开 {len(s['started'])}" + (f"、结束 {kv(s['ended'])}" if s["ended"] else ""),
        f"工具 {calls} 次" + (f"（出错 {kv(s['errors'])}）" if s["errors"] else ""),
    ]
    if s["turns"]:
        bad = {k: v for k, v in s["turns"].items() if k != "ok"}
        parts.append(f"模型 {sum(s['turns'].values())} 次" + (f"（出错 {kv(bad)}）" if bad else ""))
    if s["net"]:
        parts.append(f"出站 {kv(s['net'])}")
    if s["sched"]:
        parts.append(f"司南 {kv(s['sched'])}")
    if s["dog"]:
        parts.append(f"哮天犬 {kv(s['dog'])}")
    if s["usd_milli"]:
        parts.append(f"结束的会话花 {s['usd_milli'] / 1000:.2f} 美元")
    return " · ".join(parts)


def cmd_watch(
    r: _Remote,
    a: Any,
    w: Callable[[str], Any],
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    rounds: int | None = None,
) -> int:
    """rounds：最多读几次（测试用）；None 即一直跟到 Ctrl-C 或题关了。"""
    pid = a.target
    after, live = 0, set()
    window: list[Mapping[str, Any]] = []
    last = clock()
    n = 0
    while rounds is None or n < rounds:
        n += 1
        code, out = r.call("GET", f"/v1/problems/{pid}/telemetry?after={after}&limit=5000")
        if code != 200:
            w(f"[证据] 读不到 {pid} 的运行流水：{out.get('code')}：{out.get('detail', '')}\n")
            return 1
        rows = out["items"]
        after = out["next_after"]
        for row in rows:
            if row.get("kind") == "session":
                (live.add if row.get("event") == "start" else live.discard)(str(row.get("lease")))
            if row.get("kind") == "alert" and not a.once:
                w(alert_line(row) + "\n")
        window.extend(rows)
        if a.once:
            if len(rows) == 5000:  # 一页没读完：接着读
                continue
            s = summarize(window)
            w(f"{pid}：流水 {after} 条\n{summary_line(s, len(live))}\n")
            for row in s["alerts"]:
                w(alert_line(row) + "\n")
            return 0
        closed = any(x.get("kind") == "sched" and x.get("event") == "closed" for x in rows)
        if closed or clock() - last >= a.every:
            w(f"{time.strftime('%H:%M')} {summary_line(summarize(window), len(live))}\n")
            window, last = [], clock()
        if closed:
            w(f"{pid} 已关题\n")
            return 0
        sleep(a.poll)
    return 0
