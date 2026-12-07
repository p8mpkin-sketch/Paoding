"""题次记录：一条臂、一道题、一次运行留下的东西，写成与臂无关的同一种形状。

盲判与汇总只认这种形状，不认任何一条臂自己的导出。每条臂各有一个转换（这里只有我们自己的引擎这一种：
`from_export`），转换只读运行结束之后的导出：工作区导出目录、这道题的事件、这道题的预算视图、交付的回答。

每条臂的转换交给盲判的 `answer.md` 只有回答本身。臂自己的过程产物（自己拆的子问、核对标注、读数、候选评估）
一律不进，对每条臂都一样（引擎这条臂见 `answer_only`）。

    <批次目录>/attempts/<臂>/<题号>/<第几次>/attempt.json
    <批次目录>/attempts/<臂>/<题号>/<第几次>/answer.md      （交出了回答才有）

`attempt.json` 里 `own` 一栏是这条臂自己才有的读数，只进汇总的「只报告、不进门」那一组；盲判不读这个文件。

用法（引擎这条臂，整批转换）：

    python -m liangju.tici collect --runs runs.json --home ~/paoding-analysis --url http://127.0.0.1:8200 \
        --out <批次目录> [--dump <目录>]

`runs.json` 是一张表：`[{"pid": 题的编号, "arm": 臂名, "question": 题号, "rep": 第几次}]`。给了 `--dump` 时不连服务，
从那个目录读 `<pid>.events.json`、`<pid>.budget.json`、`<pid>.answer.md`（先另行存下的同样三样）。
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from liangju import jiage
from liangju.common import Refused, read_json, read_jsonl, write_json
from liangju.jiage import convert, convert_micro

STATUSES = ("finished", "watchdog", "over_budget", "model_failure", "unreadable_repo", "other")
ROOT = Path(__file__).resolve().parents[1]
PRICES = jiage.PRICES
TIMELINE = "时间线"  # 引擎写在停下原因里的词（阅读与核对的两条线都带它）


@dataclass
class Attempt:
    arm: str
    question: str
    rep: int
    status: str
    models_seen: list[str]
    usage: dict[str, int]  # input（新输入）、cached_input（命中缓存的输入）、output、calls
    cost_usd_milli: int  # 按同一张价表从用量折算
    price_table: str
    metering: str  # 用量取自哪里
    elapsed_s: float | None
    cap_usd_milli: int | None = None  # 这次运行自己的花费上限（没有试火计划时用它判「在预算内」）
    booked_usd_milli: int | None = None  # 这条臂自己账上记的数，只作对照
    # 实际计费（另报，不进门）：每次调用按它发生的时刻所在时段的单价算。导出里没有每次调用的时刻就是 None：
    # 算不出来，不估。`actual_calls` 是各时段几次调用、节假日表没覆盖到（按高峰价算）的几次
    actual_usd_micro: int | None = None
    actual_calls: dict[str, int] | None = None
    gongfa: str | None = None  # 开题时的功法摘要
    settings: str | None = None  # 开题时的设置摘要
    own: dict[str, Any] = field(default_factory=dict)
    # 试火台到时限去停这道题的经过（asked、why、result、detail、seconds、late_delivery）。没到时限就交付的题次没有
    # 这一栏。result 是 failed 时这道题可能还在跑：`cost_is_floor` 为真，花费是提交关题那一刻读到的数，只是下限
    stop: dict[str, Any] | None = None
    answer: str | None = None  # 不写进 attempt.json，单独放 answer.md

    @property
    def key(self) -> tuple[str, int]:
        return (self.question, self.rep)


__all__ = ["convert", "convert_micro"]  # 折算在 jiage 里：一律按高峰价，不看几点跑的


def _used(c: dict[str, Any]) -> dict[str, int]:
    return {
        "input": int(c.get("tokens_in", 0)),
        "cached_input": int(c.get("tokens_cached", 0)),
        "output": int(c.get("tokens_out", 0)),
    }


def actual(prices: dict[str, Any], events: list[dict[str, Any]]) -> tuple[int | None, dict[str, int] | None]:
    """一次运行的实际计费：每条计量事件按它的时刻所在时段的单价算。回（百万分之一美元，各时段几次调用）。

    有一条计量事件没有时刻，就整个算不出来：回 (None, None)，不估。"""
    total = 0.0
    calls = {jiage.PEAK: 0, jiage.OFF_PEAK: 0, jiage.FLAT: 0, "uncovered": 0}
    for e in events:
        if e.get("kind") != "cost":
            continue
        ts = e.get("ts")
        if isinstance(ts, bool) or not isinstance(ts, int):
            return None, None
        c = e["body"]
        got, which, covered = jiage.actual_micro(
            prices, str(c.get("model", "")), _used(c), datetime.fromtimestamp(ts / 1000, UTC)
        )
        total += got
        calls[which] += 1
        calls["uncovered"] += int(not covered)
    return math.ceil(total - 1e-9), calls


def cost_of(prices: dict[str, Any], events: list[dict[str, Any]]) -> int:
    """一道题的事件里每一条计量事件按同一张价表折算（一律高峰价），合计后向上取整成毫美元。一次运行里用过不止一个
    模型时逐个模型折算。题次记录的 `cost_usd_milli` 与试火的账（K2b-2）都是这个数。"""
    micro = sum(
        convert_micro(prices, str(e["body"].get("model", "")), _used(e["body"]))
        for e in events
        if e.get("kind") == "cost"
    )
    return math.ceil(micro / 1000 - 1e-9)


def save(root: Path, a: Attempt) -> Path:
    if a.status not in STATUSES:
        raise Refused(f"运行状态只取 {STATUSES}，不是 {a.status!r}")
    d = root / "attempts" / a.arm / a.question / str(a.rep)
    doc = asdict(a)
    doc.pop("answer")
    if doc["stop"] is None:
        doc.pop("stop")
    doc["v"] = 1
    doc["has_answer"] = a.answer is not None
    write_json(d / "attempt.json", doc)
    if a.answer is not None:
        (d / "answer.md").write_text(a.answer, encoding="utf-8")
    return d


def load_all(root: Path) -> list[Attempt]:
    out = []
    for f in sorted((root / "attempts").glob("*/*/*/attempt.json")):
        doc = read_json(f)
        doc.pop("v", None)
        has = doc.pop("has_answer", False)
        a = Attempt(**doc)
        if has:
            a.answer = (f.parent / "answer.md").read_text(encoding="utf-8")
        out.append(a)
    return out


# ---------------------------------------------------------------- 我们自己的引擎这条臂


def _artifact(export: Path, run: dict[str, Any], name: str) -> Any:
    sha_ = (run.get("artifacts") or {}).get(name)
    f = export / "artifacts" / f"{sha_}.json"
    return read_json(f) if sha_ and f.exists() else None


def _own(export: Path) -> dict[str, Any]:
    """只有我们自己的臂才有的读数。导出里没有的写 None，不估。"""
    own: dict[str, Any] = {"timeline_stop": None, "engine_items": [], "on_defs": None, "checks_first_pass": None}
    ql = read_json(export / "ql.json") if (export / "ql.json").exists() else {}
    run = read_json(export / "run.json") if (export / "run.json").exists() else {}
    ans = _artifact(export, run, "ql:answer") or {}
    own["route"] = ql.get("route")
    if ql.get("route") == "question_led":
        stops = [str((ql.get("read") or {}).get("stop") or ""), *(str(s) for s in ans.get("stops", []))]
        own["timeline_stop"] = any(TIMELINE in s for s in stops)
        own["on_defs"] = sorted(int(v) for v in ((ql.get("stats") or {}).get("on_defs") or {}).values())
    own["engine_items"] = [
        {"text": str(it.get("text", "")), "verdict": str(it.get("verdict", ""))} for it in ans.get("items", [])
    ]
    st = read_json(export / "model_stats.json") if (export / "model_stats.json").exists() else {}
    own["model_calls"] = {k: st.get(k) for k in ("truncated", "upstream_timeouts", "gave_up")}
    own["ledger"] = _ledger(ql.get("ledger"))
    return own


def _count(v: Any) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def _ledger(led: Any) -> dict[str, Any] | None:
    """引擎自己的预算账（K2b-1，`ql.json` 的 `ledger`）的读数：开没开、上限、已花（毫美元），被拒与估低了的只数
    次数（那两样逐条记着调用的键，不进题次记录）。导出里没有这一栏（按题读之外的运行、K2b-1 之前的引擎）写 None。"""
    if not isinstance(led, dict):
        return None
    return {
        "on": led.get("on") is True,
        "cap": _count(led.get("cap")),
        "spent": _count(led.get("spent")),
        "refused": len(led.get("refused") or []),
        "under_estimated": len(led.get("under_estimated") or []),
    }


def _cite(f: dict[str, Any]) -> str:
    a, b = f["lines"]
    where = f"{f['path']}:{a}" + (f"-{b}" if b != a else "")
    return where + (f"（{f['symbol']}）" if f.get("symbol") else "")


def answer_only(export: Path, delivered: str | None) -> tuple[str | None, int]:
    """交给盲判的回答文本：只有回答本身。回 (文本, 没有出现在交付里而被略去的条数)。

    引擎交付的报告里混着它自己的过程产物：第一行的读法说明（它自己拆的子问）、每条结论旁的核对标注、
    「没读到的」与「核对记录」两节、后面整段的候选预评估。这些一律不进。做法不是从报告里往外删，而是从导出里
    结构化的回答产物（`ql:answer`）取结论的原文与出处，重新排成一条一行；每条都核对确实出现在交付的报告里，
    没出现的不算交出去了。引擎核对后撤回的结论（它自己移到「拿不准」的）照它交付时的样子放在「拿不准的」下面，
    不带核对的说明。没有按题读的运行，交付里没有回答这一节：回 None。"""
    run = read_json(export / "run.json") if (export / "run.json").exists() else {}
    ans = _artifact(export, run, "ql:answer")
    if delivered is None or not ans:
        return None, 0
    facts: dict[str, dict[str, Any]] = {}
    for f in read_jsonl(export / "facts.jsonl"):
        facts.setdefault(str(f.get("id")), f)
    skipped = 0
    stated: list[str] = []
    unsure: list[str] = [str(r.get("text", "")) for r in ans.get("unsure", [])]
    for it in ans.get("items", []):
        text = str(it.get("text", ""))
        if it.get("verdict") == "unsupported":
            unsure.append(text)
            continue
        if not text or text not in delivered:
            skipped += 1
            continue
        refs = "、".join(_cite(facts[f]) for f in [*it.get("facts", []), *it.get("ours", [])] if f in facts)
        head = f"{it['title']}：" if it.get("kind") == "rec" and it.get("title") else ""
        stated.append(f"- {head}{text}" + (f"（出处：{refs}）" if refs else ""))
    lines = list(stated)
    for title, rows in (
        ("不建议采用的：", [str(r.get("text", "")) for r in ans.get("not_recommended", [])]),
        ("拿不准的：", unsure),
    ):
        kept = [r for r in rows if r and r in delivered]
        skipped += sum(1 for r in rows if r and r not in delivered)
        if kept:
            lines += ["", title, *(f"- {r}" for r in kept)]
    return ("\n".join(lines) + "\n" if lines else None), skipped


def from_export(
    export: Path,
    events: list[dict[str, Any]],
    budget: dict[str, Any],
    delivered: str | None,
    *,
    arm: str,
    question: str,
    rep: int,
    prices: dict[str, Any],
) -> Attempt:
    costs = [e["body"] for e in events if e.get("kind") == "cost"]
    models = sorted({str(c.get("model", "")) for c in costs})
    usage = {
        "input": sum(int(c.get("tokens_in", 0)) for c in costs),
        "cached_input": sum(int(c.get("tokens_cached", 0)) for c in costs),
        "output": sum(int(c.get("tokens_out", 0)) for c in costs),
        "calls": len(costs),
    }
    cost = cost_of(prices, events)
    billed, billed_calls = actual(prices, events)
    spent = int((budget.get("spent") or {}).get("usd_milli") or 0)
    cap = int((budget.get("cap") or {}).get("usd_milli") or 0) or None
    delivers = [e["body"] for e in events if e.get("kind") == "deliver"]
    own = _own(export)
    answer, own["undelivered_items"] = answer_only(export, delivered)
    if cap is not None and spent >= cap:
        status = "over_budget"
    elif delivered is not None and delivers and delivers[-1].get("outcome") in ("answered", "partial"):
        status = "finished"
    elif (own["model_calls"].get("gave_up") or 0) > 0:
        status = "model_failure"
    else:
        status = "other"
    ts = [int(e["ts"]) for e in events if isinstance(e.get("ts"), int)]
    opened: dict[str, Any] = next((e["body"] for e in events if e.get("kind") == "open_problem"), {})

    def digest(key: str) -> str | None:
        v = opened.get(key)
        return str(v["digest"]) if isinstance(v, dict) and v.get("digest") else None

    return Attempt(
        arm=arm,
        question=question,
        rep=rep,
        status=status,
        models_seen=models,
        usage=usage,
        cost_usd_milli=cost,
        price_table=str(prices["version"]),
        metering="端点代理的计量事件",
        elapsed_s=round((max(ts) - min(ts)) / 1000, 1) if ts else None,
        cap_usd_milli=cap,
        booked_usd_milli=spent,
        actual_usd_micro=billed,
        actual_calls=billed_calls,
        gongfa=digest("gongfa"),
        settings=digest("settings"),
        own=own,
        answer=answer,
    )


# ---------------------------------------------------------------- 原形臂

YUANXING_STATUS = {"ok": "finished", "timeout": "watchdog", "no_answer": "other", "model_mismatch": "other"}


def from_yuanxing(
    record: dict[str, Any], answer: str | None, *, arm: str, question: str, rep: int, prices: dict[str, Any]
) -> Attempt:
    """原形适配写下的一个题次的记录（评测台的 `yuanxing.py`，`run.json`）转成题次记录。只读这份导出。

    用量与花费取记录里代理那本账的逐次调用，按同一张价表折算，与我们自己的臂是同一个算法；交给盲判的只有回答
    本身。原形没有功法：对象版本（程序的版本）、适配的标识、题次号与导出的哈希放在 `own` 里。"""
    calls = [c for c in record.get("calls") or [] if isinstance(c, dict)]
    micro = sum(convert_micro(prices, str(c.get("model", "")), _used(c)) for c in calls)
    status = YUANXING_STATUS.get(str(record.get("status")), "model_failure" if not calls else "other")
    return Attempt(
        arm=arm,
        question=question,
        rep=rep,
        status=status,
        models_seen=sorted({str(c.get("model", "")) for c in calls}),
        usage={
            "input": sum(int(c.get("tokens_in") or 0) for c in calls),
            "cached_input": sum(int(c.get("tokens_cached") or 0) for c in calls),
            "output": sum(int(c.get("tokens_out") or 0) for c in calls),
            "calls": len(calls),
        },
        cost_usd_milli=math.ceil(micro / 1000 - 1e-9),
        price_table=str(prices["version"]),
        metering="端点代理的那本账",
        elapsed_s=float(record["seconds"]) if isinstance(record.get("seconds"), int | float) else None,
        booked_usd_milli=int(record.get("cost_usd_milli") or 0),
        own={
            "program": record.get("program"),
            "adapter": (record.get("adapter") or {}).get("id"),
            "task": record.get("task"),
            "log_head": record.get("log_head"),
            "yuanxing_status": record.get("status"),
        },
        answer=answer if status == "finished" else None,
    )


def _get(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=60) as r:  # noqa: S310  只连人给的本机服务地址
        return bytes(r.read())


def fetch(url: str, pid: str) -> tuple[list[dict[str, Any]], dict[str, Any], str | None]:
    """这道题的事件、预算视图、最后一次交付的回答（只读的三个 GET）。"""
    events = json.loads(_get(f"{url}/v1/problems/{pid}/events?after=0&limit=100000"))["events"]
    budget = json.loads(_get(f"{url}/v1/problems/{pid}/budget"))
    aid = next((e["body"].get("answer") for e in reversed(events) if e.get("kind") == "deliver"), None)
    answer = None
    if aid:
        meta = json.loads(_get(f"{url}/v1/artifacts/{aid}"))
        answer = _get(f"{url}/v1/blobs/{meta['hash']}").decode("utf-8", "replace")
    return events, budget, answer


def collect(a: argparse.Namespace) -> int:
    prices = jiage.load(a.prices)
    home, out = Path(a.home).expanduser(), Path(a.out)
    n = 0
    for row in read_json(Path(a.runs)):
        pid = str(row["pid"])
        if a.dump:
            d = Path(a.dump)
            events = read_json(d / f"{pid}.events.json")
            events = events["events"] if isinstance(events, dict) else events
            budget = read_json(d / f"{pid}.budget.json")
            f = d / f"{pid}.answer.md"
            answer = f.read_text(encoding="utf-8") if f.exists() else None
        else:
            events, budget, answer = fetch(a.url.rstrip("/"), pid)
        att = from_export(
            home / "analyses" / pid,
            events,
            budget,
            answer,
            arm=str(row["arm"]),
            question=str(row["question"]),
            rep=int(row["rep"]),
            prices=prices,
        )
        save(out, att)
        n += 1
    print(f"整理了 {n} 个题次，写在 {out / 'attempts'}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="liangju.tici")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("collect", help="把引擎的导出整理成题次记录")
    c.add_argument("--runs", required=True)
    c.add_argument("--home", required=True)
    c.add_argument("--url", default="http://127.0.0.1:8200")
    c.add_argument("--dump")
    c.add_argument("--out", required=True)
    c.add_argument("--prices", default=str(PRICES))
    try:
        return collect(ap.parse_args(argv))
    except Refused as e:
        print(f"拒绝：{e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
