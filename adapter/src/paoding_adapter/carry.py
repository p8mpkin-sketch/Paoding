"""压缩接续带锚（焚决 22 第 5 节；功法 H4 的 h4.carry@1，缺省关；17 §8.2 标〔22〕的那几条）。

上下文快到线时换一个新窗口接着做。新窗口带入的东西分两类：账里的数据原样带入（计划、后台任务、工作区目录、
最近几对完整的调用与结果）；模型写的只有一份固定栏目的摘要，其中“已确认的事实”每条必须带留档编号，由工具宿主
按计划引用的同一套检查核对（存在、属于本题、类别可采信），核不过的不丢，挪进“未验证”。接续包以确定性 JSON 整体
登记为 authored 类留档，parents 指上一份，按序号回放能看到接续那一刻模型拿到的全部内容（系统提示词与首条消息）。

这里只放纯函数：参数、触发线、核摘要、取调用—结果对、目录清单、拼接续包与新窗口的那一节。什么时候触发、怎么
换窗口在会话运行器（session.py）；checkpoint 工具在 tools.py。体质零行：触发读运行流水的 turn 行（端点代理不动），
接续不换租约、不释放、不加事件种类。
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
# 已确认的事实能引的留档类别：与计划、交付主张同一组（内核 deliver.CLAIM_ADMISSIBLE）。模型写的 authored 不算证据
ADMISSIBLE = ("exec", "input", "knowledge")
COLUMNS = ("confirmed", "ruled_out", "in_flight", "next", "open")  # 摘要的固定栏目（17 §8.2 第 1 条）
TEXT_MAX = 1000  # 一条至多这么多字（与计划、交付的单条上限同一个数）
LIST_MAX = 32  # 一栏至多这么多条
REFS_MAX = 16
PAIR_CHARS = 4000  # 一对里入参、结果各至多这么多字，超了留头尾各一半；全文在留档里（exec 的回显本来就有编号）
LISTING_MAX = 200  # 工作区目录至多列这么多条
LISTING_DEPTH = 3  # 往下看几层；点开头的目录（.venv、.git……）列出不进


def params_of(gf: View) -> dict[str, Any] | None:
    """这一版功法上 h4.carry 开着时它的参数；没有这团火或 on 不为真（缺省）时 None。"""
    try:
        p = gf.params("H4", FIRE)
    except KeyError:
        return None
    return dict(p) if p.get("on") is True else None


def line(window: int, compact_at: int, p: Mapping[str, Any]) -> int:
    """触发线（token）：min(窗口 × 比例, 窗口 − 余量)，档案登记了压缩比例且参数要它时再与那条线取小。
    余量里含输出上限（22 §5.3 第 1 条的 O + B 合成一个数，占位）。没登记窗口即 0：不知道线在哪，不接续，CLI 自己压。"""
    if window <= 0:
        return 0
    cands = [window * int(p["window_pct"]) // 100, window - int(p["headroom_tokens"])]
    if p.get("use_compact_at") and compact_at > 0:
        cands.append(window * compact_at // 100)
    return max(0, min(cands))


def cli_pct(trigger: int, window: int, p: Mapping[str, Any]) -> int:
    """开着时交给 CLI 的压缩比例（百分数）：触发线之上 cli_margin_pct 个点，至多 95。让接续先到，CLI 的压缩只作兜底。"""
    at = -(-trigger * 100 // window) if window > 0 else 0
    return min(95, at + int(p["cli_margin_pct"]))


def size(row: Mapping[str, Any]) -> int:
    """一条 turn 流水这次请求的上下文有多大：输入的三段相加（没缓存的、读缓存的、写缓存的）。"""
    return sum(int(row.get(k) or 0) for k in ("in", "cache_read", "cache_write"))


# ---------------------------------------------------------------- 摘要：栏目与核对


class Bad(ValueError):
    """checkpoint 的入参不合栏目：原样告诉模型，它改了重交。"""


def _texts(v: Any, col: str) -> list[str]:
    if v is None:
        return []
    if not isinstance(v, list) or len(v) > LIST_MAX:
        raise Bad(f"{col} 是至多 {LIST_MAX} 条的文字列表")
    out = []
    for x in v:
        if not isinstance(x, str) or not x.strip() or len(x) > TEXT_MAX:
            raise Bad(f"{col} 的每条非空、不超过 {TEXT_MAX} 字")
        out.append(x.strip())
    return out


def parse(args: Mapping[str, Any]) -> dict[str, Any]:
    """checkpoint 的入参 → 摘要（还没核）。confirmed 每条 {fact, refs}；别的栏是文字列表。"""
    extra = set(args) - set(COLUMNS)
    if extra:
        raise Bad(f"checkpoint 只收 {list(COLUMNS)}，多了 {sorted(extra)}")
    raw = args.get("confirmed") or []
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
    return {"confirmed": facts, **{c: _texts(args.get(c), c) for c in COLUMNS[1:]}}


def check(summary: Mapping[str, Any], why: Callable[[str], str | None], anchored: bool = True) -> dict[str, Any]:
    """核摘要：已确认的事实每条要带留档编号，且每个编号核得过（why(编号) 回 None）；不然这一条挪进 unverified，
    带上为什么。不丢。anchored 为假（炼档 003 的 A′ 臂，异火照搬）：不要求编号、不核，原样当已确认。"""
    confirmed: list[dict[str, Any]] = []
    unverified: list[dict[str, Any]] = []
    for f in summary["confirmed"]:
        bad = None
        if anchored:
            bad = "没带留档编号" if not f["refs"] else next((f"{r} {w}" for r in f["refs"] if (w := why(r))), None)
        (unverified.append({**f, "why": bad}) if bad else confirmed.append(f))
    return {**summary, "confirmed": confirmed, "unverified": unverified}


def ref_why(artifacts: Mapping[str, Mapping[str, Any]], pid: str, ref: str) -> str | None:
    """一个留档编号能不能当已确认事实的依据：存在、属于本题、类别可采信（与内核核计划引用同一套）。"""
    a = artifacts.get(ref)
    if a is None:
        return "不存在"
    if a.get("problem_id") != pid:
        return "属于别题"
    if a.get("class") not in ADMISSIBLE:
        return f"是 {a.get('class')} 类（只认执行留档、材料、资料）"
    return None


# ---------------------------------------------------------------- 账里原样带入的几样


def _clip(s: str, k: int = PAIR_CHARS) -> str:
    if len(s) <= k:
        return s
    return f"{s[: k // 2]}\n…（中间 {len(s) - k} 字略）…\n{s[-(k // 2) :]}"


def _result_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(str(c.get("text", "")) for c in content if isinstance(c, Mapping) and c.get("type") == "text")
    return json.dumps(content, ensure_ascii=False, sort_keys=True)


def pairs(events: Sequence[Mapping[str, Any]], n: int) -> list[dict[str, Any]]:
    """CLI 事件流里最近 n 对完整的工具调用与结果（按结果到达的次序）。只有调用、没等到结果的不算：不把一次调用和
    它的结果切开（22 §5.1 吞 DSH 的切口规则）。入参与结果各截到 PAIR_CHARS。"""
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
                done.append(
                    {
                        "tool": u["tool"],
                        "input": _clip(json.dumps(u["input"], ensure_ascii=False, sort_keys=True)),
                        "result": _clip(_result_text(c.get("content"))),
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


# ---------------------------------------------------------------- 接续包与新窗口的那一节


def section(n: int, carried: Mapping[str, Any]) -> str:
    """新窗口首条消息里的“⑧ 接续”一节。carried 是接续包里给模型看的那几样，确定性 JSON。"""
    who = (
        "下面是上一个窗口交的摘要（已确认的事实都核过留档编号，核不过的在 unverified），"
        if carried.get("summary") is not None
        else "上一个窗口没交出摘要，下面只有系统从账里取的东西，"
    )
    return (
        f"# ⑧ 接续（第 {n} 次）\n"
        "上一个窗口的上下文快满了，系统换了这个新窗口；租约、预算、执行环境与工作区都没换。"
        f"{who}以及账里原样取的计划、后台任务、工作区目录与最近几次工具调用的原文。\n"
        + json.dumps(carried, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        + "\n"
    )


def package(
    *,
    n: int,
    lease: str,
    mode: str,
    tokens: int,
    trigger: int,
    carried: Mapping[str, Any],
    system: str,
    user: str,
) -> dict[str, Any]:
    """登记的接续包：接续那一刻模型拿到的全部内容（系统提示词、首条消息）与它的出处。mode：checkpoint（模型交了
    摘要）| mechanical（兜底：没交出摘要）。"""
    return {
        "carry": n,
        "lease": lease,
        "mode": mode,
        "trigger": {"tokens": tokens, "line": trigger},
        "carried": dict(carried),
        "system": system,
        "user": user,
    }


def as_bytes(pkg: Mapping[str, Any]) -> bytes:
    return json.dumps(pkg, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
