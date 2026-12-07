"""汇总：从盲判的产出与花费记录生成现行设计第 13 节的汇总数。没有需要人填的栏。

    python -m liangju.huizong --batch <批次目录> --questions questions.json

读：`batch.json`（批次头）、`attempts/`（题次记录）、`index.json` 与 `verdicts/`（盲判）、`findings.jsonl`、
`selfcheck.json`、`rejudge.json`、`judge_failures.json`、`stops.json`、`ledger.json`（试火的账）。写：`summary.json`
与 `summary.md`。

汇总里只有计数、比例、代号与摘要。题面、子问、仓库名、文件路径、引用内容、回答原文、发现记录里的那句自由文字与
证据指针、失败的原始输出，都不出现（第 13.9 节；`tests/test_huizong.py` 用哨兵字符串查这一条）。

过线（第 5.3 节）三条都成立才算过：答到（每个子问都判为答到）、属实（抽到的结论没有一条被否定或找不到依据）、
在预算内完成（正常结束，且折算后的花费不超过每题上限）。每题上限取批次头里计划的那个数；没有计划时取这次运行
自己的上限。

花费从账里取数（K2b-2，现行设计 3.2 节机制三、10.2 节第 2 步）。试火台跑的批次有一本试火的账（`ledger.json`）：
这一批花掉的每一笔都在上面，连同作废重跑的与中止时停掉的；汇总的「试火的账」一节照它打印。过线第三条用的那个
数就是账上收下这个题次的那一笔：题次记录里的花费与账上的不同就拒绝出汇总，不挑一个用。复用来的题次花在来源
批次，不在这一批的账上，照题次记录。我们自己的臂另有引擎内的预算账（K2b-1，导出的 `ql.json`），它管的是
「调用之前就拒」；它的读数只报告、不进门：量具不拿被量的那一方自己记的数判它过不过线。
"""

from __future__ import annotations

import argparse
import math
import statistics
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from liangju import jiage, mangpan, tici
from liangju.common import Refused, read_json, read_jsonl, sha, write_json

PAIRS = (  # (前者, 后者)：按角色配对，只填这一批里两边都有的
    ("benhuo", "tonghuo"),
    ("hehuo", "yuanxing"),
    ("hehuo", "benhuo"),
    ("hehuo", "yihuo"),
    ("benhuo", "yuanxing"),
)
ROLE_ZH = {"benhuo": "本火", "tonghuo": "同火对照", "hehuo": "合火", "yihuo": "异火单炼", "yuanxing": "原形"}
AXES = {
    "language": "语言",
    "size": "仓库大小",
    "ask": "问法",
    "premise": "前提是否成立",
    "where": "答案在代码还是在配置文档",
}
REASONS = {
    "watchdog": "看门狗超时",
    "over_budget": "超出预算",
    "model_failure": "模型调用失败",
    "unreadable_repo": "读不进仓库",
    "other": "其他",
}
ADVERSE_ZH = {
    "partial": "部分答到",
    "missing": "没答到",
    "refuted": "被原文否定",
    "no_basis": "找不到依据",
    "incomplete": "没完成或超出预算",
}
SMALL = 3  # 某一格少于这么多道题就并进「其他」


# 试火台去停一道题、没有停住的三种情形（原话在 `stops.json` 的 detail 里，不进汇总）
STOP_FAILED_ZH = {
    "unreachable": "实例不应答或报错",
    "refused": "关题被拒",
    "still_running": "关了题，等满时间仍有在途的会话",
}


def still_failed(stops: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """试火台去停过的题里，到现在仍停失败的：每道题（实例与题号）只看最后一次核的结果。"""
    latest: dict[tuple[str, str], dict[str, Any]] = {}
    for s in stops:
        if s.get("pid"):
            latest[(str(s.get("instance")), str(s["pid"]))] = s
    return [s for s in latest.values() if s["result"] == "failed"]


def left_waiting(stops: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """试火台去停过的题里，最后一次核的结果是「交付后等人」的：不再跑、不再花钱，但还开在实例上，要人去关。"""
    latest: dict[tuple[str, str], dict[str, Any]] = {}
    for s in stops:
        if s.get("pid"):
            latest[(str(s.get("instance")), str(s["pid"]))] = s
    return [s for s in latest.values() if s["result"] != "failed" and s.get("ended") == "delivered_waiting"]


def noise_floor(d: int) -> int:
    """噪声底（cz 2026-11-27 定）：2 倍的不一致题次数的平方根，向上取整，最小为 1。"""
    return max(1, math.ceil(2 * math.sqrt(d) - 1e-9))


def _norm(s: str) -> str:
    return "".join(s.split())


class Row:
    """一个题次在汇总里要用的东西。"""

    def __init__(self, a: tici.Attempt, verdict: dict[str, Any] | None, judged: bool, cap: int | None) -> None:
        self.a, self.v, self.judged = a, verdict, judged
        self.answered = bool(verdict and verdict["answered"])
        self.true = bool(verdict and verdict["true"])
        self.cap = cap
        self.within = a.status == "finished" and (cap is None or a.cost_usd_milli <= cap)
        self.passed = self.answered and self.true and self.within


LEDGER_KINDS = {  # 试火的账上一笔是哪一种
    "kept": "收下的题次",
    "voided": "读回的模型不符、作废重跑的那一次",
    "halted": "试火中止时停掉的在途题次",
}


def trial_ledger(batch_dir: Path) -> dict[str, Any] | None:
    """试火的账（试火台写的 `ledger.json`）。不是试火台跑的批次、或 K2b-2 之前跑的批次没有，回 None。"""
    f = batch_dir / "ledger.json"
    return read_json(f) if f.exists() else None


def check_booked(ledger: dict[str, Any] | None, attempts: list[tici.Attempt]) -> None:
    """过线第三条从账里取数：每个题次记录的花费，要就是试火的账上收下它的那一笔。对不上就拒绝，不挑一个用。"""
    if ledger is None:
        return
    booked = {str(e["key"]): int(e["cost_usd_milli"]) for e in ledger["entries"] if e["kind"] == "kept"}
    for a in attempts:
        key = f"{a.arm}/{a.question}/{a.rep}"
        if key in booked and booked[key] != a.cost_usd_milli:
            raise Refused(
                f"题次 {key} 的花费，题次记录里是 {a.cost_usd_milli}、试火的账上是 {booked[key]} 毫美元：两处对不上，"
                "过线第三条取不了数。先查清是哪一处被改过"
            )


def ledger_view(ledger: dict[str, Any] | None, attempts: list[tici.Attempt]) -> dict[str, Any] | str:
    """汇总里「试火的账」一节：总上限、这一批花掉的（按三种分开）、开过几次、几笔只是下限。"""
    if ledger is None:
        return "这一批没有试火的账（不是试火台跑的，或是 K2b-2 之前跑的）：花费只有各题次记录里的数"
    spent: Counter[str] = Counter()
    times: Counter[str] = Counter()
    for e in ledger["entries"]:
        spent[e["kind"]] += int(e["cost_usd_milli"])
        times[e["kind"]] += 1
    booked = {str(e["key"]) for e in ledger["entries"] if e["kind"] == "kept"}
    carried = sum(f"{a.arm}/{a.question}/{a.rep}" not in booked for a in attempts)
    total = ledger.get("total_usd_milli")
    return {
        "总上限（毫美元）": total if total is not None else "没有设",
        "这一批花掉的（毫美元，折算：一律高峰价）": {"合计": sum(spent.values())}
        | {zh: spent[k] for k, zh in LEDGER_KINDS.items()},
        "记了几笔": {zh: times[k] for k, zh in LEDGER_KINDS.items()},
        "只是下限的笔数（停失败，或者没读到花费）": sum(bool(e.get("floor")) for e in ledger["entries"]),
        "超过了总上限": total is not None and sum(spent.values()) > total,
        "不在这一批账上的题次数（复用来的，花在来源批次）": carried,
    }


def _engine_ledger(rows: list[Row]) -> dict[str, Any] | str:
    """我们自己的臂：引擎内的预算账（K2b-1）的读数。只报告、不进门。"""
    got = [(r, r.a.own.get("ledger")) for r in rows]
    have = [(r, g) for r, g in got if isinstance(g, dict)]
    if not have:
        return "导出里没有（按题读之外的运行，或 K2b-1 之前的引擎）"
    gaps = [g["spent"] - r.a.cost_usd_milli for r, g in have if isinstance(g.get("spent"), int)]
    return {
        "有这本账的题次数": len(have),
        "账开着的题次数": sum(g["on"] is True for _, g in have),
        "回退到三条线的题次数（analysis.budget_lines）": sum(g["on"] is not True for _, g in have),
        "账说停、进了收尾的题次数": sum(int(g.get("refused") or 0) > 0 for _, g in have),
        "估低了的调用次数（输入按字节估的上界被超过；应当是 0）": sum(
            int(g.get("under_estimated") or 0) for _, g in have
        ),
        "账的上限与判过线用的每题上限不同的题次数": sum(g.get("cap") != r.cap for r, g in have if r.cap is not None),
        "账上已花减折算花费（毫美元，每题次的中位数；账不打缓存的折扣，多半是正数）": statistics.median(gaps)
        if gaps
        else None,
    }


def _engine_marked_negated(rows: list[Row]) -> str:
    """引擎自己标为已核对的结论，被盲判抽样否定的比例（量的是引擎内的核对靠不靠得住）。"""
    hit = bad = 0
    for r in rows:
        if r.v is None or r.a.answer is None:
            continue
        marked = [_norm(it["text"]) for it in r.a.own.get("engine_items", []) if it["verdict"] == "supported"]
        for c in r.v["sampled"]:
            quote = _norm(r.a.answer[c["at"][0] : c["at"][1]])
            if any(m and (m in quote or quote in m) for m in marked):
                hit += 1
                bad += int(c["verdict"] != "holds")
    return f"{bad}/{hit}" if hit else "抽到的结论里没有引擎标为已核对的"


def _classes(doc: dict[str, Any]) -> dict[str, Any]:
    """归类的结果（13.6）：只有类别编号与计数。代表句与例句留在登记簿里，不进汇总。"""
    cum, ev, can = doc["cumulative"], doc["evaluation"], doc["canary"]
    order = f"打乱顺序后的一致率（只数至少有一遍同类的对；打乱 {ev['shuffles']} 次里最低的一次）"

    def curve(t: dict[str, Any]) -> dict[str, Any]:
        return {
            "类别数": t["classes"],
            "只出现过一次的类别数": t["singletons"],
            "发现总数": t["findings"],
            "下一次失败属于没见过的类别的概率（约）": t["unseen_probability"],
        }

    return {
        "每个类别一行": [
            {
                "类别编号": c["id"],
                "这一批出现的题数": c["questions"],
                "出现在哪几条臂": c["arms"],
                "这一批才第一次出现": c["new_in_batch"],
            }
            for c in doc["classes"]
        ],
        "累计": {**curve(cum), "累计跑过的新题数": cum["questions"]},
        "每条臂的曲线点": {arm: curve(t) for arm, t in sorted(doc["per_arm"].items())},
        "这一批的曲线点作数": doc["curve_point_counts"],
        "这一批没有写机制、没法归类的发现数": doc["unsentenced_in_batch"],
        "归类器的输出不合规而重问的次数": _invalid(doc),
        "金丝雀": {
            "结果": {
                "passed": "判对",
                "wrong": "判错：这一批的曲线点不作数",
                "untestable": "测不了增类：新句在登记簿里已有同类，不算判错；要换那一句（归类器的版本改动）",
            }[can["state"]],
            "已有类别的换述没有增类": can["paraphrase_kept"],
            "确实全新的那一句": {
                "added": "增了类",
                "merged_with_seed": "被并进了种子那一类（判错）",
                "class_exists": "落进了登记簿里已有的另一类",
            }[can["novel"]],
        },
        "归类器在换题重现集上": {
            "拆多了的错误率（同机制的对没落进同一类）": ev["split_error"],
            "并多了的错误率（不同机制的对落进了同一类）": ev["merged_error"],
            order: ev["order_agreement"],
            "两遍划分相同": ev["repeat_identical"],
            "跨批的先后（不进门）": _cross(ev),
        },
    }


def _invalid(doc: dict[str, Any]) -> dict[str, Any] | str:
    """这一批里归类器问了模型几次、输出不合规的按哪一种各几次。旧的结果里没有记就照实写。"""
    got = doc.get("invalid_outputs")
    if got is None:
        return "这份归类结果里没有记"
    names = {"no_object": "没有对象", "bad_shape": "形状不对", "same_not_bool": "same 不是 true 或 false"}
    return {"问了模型几次": doc.get("calls"), **{names.get(k, "到输出上限"): n for k, n in got.items()}}


def _cross(ev: dict[str, Any]) -> dict[str, Any]:
    """批内不看先后；跨批仍有先后的影响。读数取自归类器的测试记录，旧记录里没有就照实写。"""
    got, n = ev.get("cross_batch_agreement"), ev.get("cross_batch_splits")
    return {
        "说明": "一批之内归类不看先后；分几批归与一批归完可以不同",
        "分三批归与一批归完的一致率（只数至少有一遍同类的对；几种分法里最低的一次）": got
        if got is not None
        else "这份测试记录里没有读：重跑 guilei evaluate 才有",
        "分法数": n or 0,
    }


def _redone(sc: dict[str, Any] | None, key: str) -> Any:
    """自检这一遍补过几份、是哪几份。旧的自检记录里没有这一栏，照实写。"""
    if not sc:
        return "没有记录"
    names = sc.get(key)
    if not isinstance(names, list):
        return "记录里没有"
    return {"份数": len(names), "样本": names}


def _made_with(verdicts: list[dict[str, Any]], selfcheck: dict[str, Any] | None) -> dict[str, Any]:
    """判的记录与自检记录各是在什么输出上限与温度下做的。取自记录，旧记录里没有就照实写。"""

    def of(docs: list[dict[str, Any]]) -> Any:
        got = sorted({(d.get("max_tokens"), d.get("temperature")) for d in docs}, key=str)
        if not docs:
            return "没有记录"
        said = [f"输出上限 {c}，温度 {t}" if c is not None else "记录里没有" for c, t in got]
        return said[0] if len(said) == 1 else said

    return {"判的记录": of(verdicts), "自检记录": of([selfcheck] if selfcheck else [])}


def _prompts_version(verdicts: list[dict[str, Any]], selfcheck: dict[str, Any] | None) -> str:
    """盲判三段的版本，取自记录：每份判的记录里判的时候记下的摘要，与自检记录里的摘要。

    不取汇总这一刻磁盘上的提示词：判完之后提示词改过的话，那个数说的不是这一批。两处记录对不上就照实写。"""
    judged = sorted({str(v.get("prompts") or "记录里没有") for v in verdicts})
    checked = str(selfcheck.get("prompts") or "记录里没有") if selfcheck else None
    if not judged and checked is None:
        return "还没有判，也没有自检记录"
    if len(judged) == 1 and checked in (None, judged[0]):
        return judged[0] + ("" if checked else "（没有自检记录）")
    if not judged:
        return f"{checked}（只有自检记录，还没有判）"
    return f"不一致（判的记录：{'、'.join(judged)}；自检记录：{checked or '没有'}）"


def _arm(name: str, reg: dict[str, Any], rows: list[Row]) -> dict[str, Any]:
    by_q: dict[str, list[Row]] = {}
    for r in rows:
        by_q.setdefault(r.a.question, []).append(r)
    subs = Counter(s["verdict"] for r in rows if r.v for s in r.v["subquestions"])
    sampled = Counter(c["verdict"] for r in rows if r.v for c in r.v["sampled"])
    costs = [r.a.cost_usd_milli for r in rows]
    times = [r.a.elapsed_s for r in rows if r.a.elapsed_s is not None]
    out: dict[str, Any] = {
        "臂": name,
        "角色": ROLE_ZH[reg["role"]],
        "功法摘要": sorted({r.a.gongfa for r in rows if r.a.gongfa}) or ["导出里没有"],
        "题次数": len(rows),
        "过线的题次数": sum(r.passed for r in rows),
        "每次都过线的题数": sum(all(r.passed for r in rs) for rs in by_q.values()),
        "三条各自满足的题次数": {
            "答到": sum(r.answered for r in rows),
            "属实": sum(r.true for r in rows),
            "在预算内完成": sum(r.within for r in rows),
        },
        "子问计数": {
            "答到": subs["answered"],
            "部分答到": subs["partial"],
            "没答到": subs["missing"],
            "其中前提不成立且有证据而算答到的": sum(
                s["premise_false"] for r in rows if r.v for s in r.v["subquestions"]
            ),
        },
        "抽样核对": {
            "抽了": sum(sampled.values()),
            "成立": sampled["holds"],
            "被原文否定": sampled["refuted"],
            "找不到依据": sampled["no_basis"],
        },
        "花费（毫美元，折算：同一张价表，一律按高峰价，用来比与判过线）": {
            "合计": sum(costs),
            "每题次中位数": statistics.median(costs) if costs else None,
            "每题次最大值": max(costs, default=None),
        },
        "花费（毫美元，实际计费：每次调用按它所在时段的价，另报、不进门）": _actual(rows),
        "用量": {
            "新输入": sum(r.a.usage["input"] for r in rows),
            "命中缓存的输入": sum(r.a.usage["cached_input"] for r in rows),
            "输出": sum(r.a.usage["output"] for r in rows),
            "调用次数": sum(r.a.usage["calls"] for r in rows),
        },
        "用时（秒）": {
            "每题次中位数": statistics.median(times) if times else None,
            "每题次最大值": max(times, default=None),
        },
        "没完成的题次数": {zh: sum(r.a.status == code for r in rows) for code, zh in REASONS.items()},
        "正常结束而交付里没有回答的题次数": sum(r.a.status == "finished" and r.a.answer is None for r in rows),
        "交出了回答而盲判没做成的题次数": sum(r.a.answer is not None and not r.judged for r in rows),
        "被输出上限截断的调用次数": _truncated(rows),
    }
    if any("route" in r.a.own for r in rows):  # 只有我们自己的臂才有的，只报告，不进门
        defs = Counter(n for r in rows for n in (r.a.own.get("on_defs") or []))
        out["只报告、不进门"] = {
            "因时间线停下的题次数": sum(r.a.own.get("timeline_stop") is True for r in rows),
            "工单": "不适用（工单回路还没有上线）",
            "各项检验的首次通过率": "导出里没有",
            "引擎标为已核对而被盲判抽样否定（否定数/抽到数）": _engine_marked_negated(rows),
            "每个子问引用落在定义体内的条数分布（条数: 子问数）": {str(k): defs[k] for k in sorted(defs)},
            "引擎自己的预算账（K2b-1）": _engine_ledger(rows),
        }
    return out


NO_ACTUAL = "算不出来：题次记录里没有每次调用的时刻，不估"


def _actual(rows: list[Row]) -> dict[str, Any] | str:
    """这条臂的实际计费。有一个题次算不出来，这条臂就写算不出来，不估。"""
    got = [r.a.actual_usd_micro for r in rows]
    if not rows or any(n is None for n in got):
        return NO_ACTUAL
    calls: Counter[str] = Counter()
    for r in rows:
        calls.update(r.a.actual_calls or {})
    return {
        "合计": math.ceil(sum(n for n in got if n is not None) / 1000 - 1e-9),
        "各时段的调用次数": {zh: calls[k] for k, zh in jiage.PERIOD_ZH.items()},
        "节假日表没有覆盖到、按高峰价算的调用次数": calls["uncovered"],
    }


def _own_calls(batch_dir: Path) -> dict[str, Any] | str:
    """量具自己发起的调用（盲判的流水）花了多少：折算与实际两个数都报。"""
    f = batch_dir / "judge_calls.jsonl"
    rows = read_jsonl(f) if f.exists() else []
    if not rows:
        return "没有流水"
    t = jiage.tally(rows)
    no = "算不出来：流水里有调用没有计价栏（旧流水、价表里没有这个模型，或端点没有给用量），不估"
    return {
        "调用次数": t["calls"],
        "折算（毫美元，一律按高峰价）": t["converted_usd_milli"] if t["converted_usd_milli"] is not None else no,
        "实际计费（毫美元，每次调用按它所在时段的价）": t["actual_usd_milli"]
        if t["actual_usd_milli"] is not None
        else no,
        "各时段的调用次数": {zh: t["by_period"][k] for k, zh in jiage.PERIOD_ZH.items()},
        "节假日表没有覆盖到、按高峰价算的调用次数": t["uncovered"],
        "端点没有给用量的调用次数": t["no_usage"],
    }


def _uncovered(arms: dict[str, list[Row]], batch_dir: Path) -> str:
    """有调用落在节假日表没有覆盖到的日子：报一句。"""
    n = sum((r.a.actual_calls or {}).get("uncovered", 0) for rs in arms.values() for r in rs)
    f = batch_dir / "judge_calls.jsonl"
    n += sum(1 for r in (read_jsonl(f) if f.exists() else []) if r.get("uncovered"))
    if not n:
        return "没有"
    return (
        f"有 {n} 次调用落在工作日的高峰钟点、而那一年的节假日不在价表里：实际计费按高峰价算了，补上那一年的节假日再重算"
    )


def _truncated(rows: list[Row]) -> int | str:
    """这条臂的模型调用里被输出上限截断了几次。数取自各题次导出的读数；有题次没有这个读数的写没有，不估。"""
    got = [(r.a.own.get("model_calls") or {}).get("truncated") for r in rows]
    counts = [n for n in got if isinstance(n, int) and not isinstance(n, bool)]
    if not rows or len(counts) != len(got):
        return "没有（导出里没有这个读数）"
    return sum(counts)


def _judge_calls(batch_dir: Path) -> dict[str, Any] | str:
    """盲判的调用流水里没做成的调用，三种分开计、按段报。旧流水里没有记这几栏的照实写。"""
    f = batch_dir / "judge_calls.jsonl"
    rows = read_jsonl(f) if f.exists() else []
    if not rows:
        return "没有流水"
    if not any("attempt" in r for r in rows):
        return "这份流水里没有记"
    bad = mangpan.call_failures(rows)
    return {
        zh: {mangpan.STAGE_ZH[st]: bad[st][kind] for st in bad} | {"合计": sum(bad[st][kind] for st in bad)}
        for kind, zh in mangpan.FAIL_ZH.items()
    }


def _pair(first: list[Row], second: list[Row]) -> dict[str, int]:
    a = {r.a.key: r.passed for r in first}
    b = {r.a.key: r.passed for r in second}
    keys = sorted(a.keys() & b.keys())
    return {
        "两边都过": sum(a[k] and b[k] for k in keys),
        "只有前者过": sum(a[k] and not b[k] for k in keys),
        "只有后者过": sum(b[k] and not a[k] for k in keys),
        "两边都没过": sum(not a[k] and not b[k] for k in keys),
        "配上对的题次数": len(keys),
    }


def _axes(questions: dict[str, dict[str, Any]], arms: dict[str, list[Row]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, zh in AXES.items():
        value = {qid: str((q.get("axes") or {}).get(key, "未标")) for qid, q in questions.items()}
        sizes = Counter(value.values())
        cell = {qid: (v if sizes[v] >= SMALL else "其他") for qid, v in value.items()}
        table: dict[str, Any] = {}
        for name, rows in arms.items():
            passed: Counter[str] = Counter()
            total: Counter[str] = Counter()
            for r in rows:
                c = cell.get(r.a.question, "其他")
                total[c] += 1
                passed[c] += int(r.passed)
            table[name] = {c: f"{passed[c]}/{total[c]}" for c in sorted(total)}
        out[zh] = table
    return out


def build(batch_dir: Path, questions_path: Path) -> dict[str, Any]:
    if not (batch_dir / "batch.json").exists():
        raise Refused(f"{batch_dir} 里没有批次头（batch.json）")
    batch = read_json(batch_dir / "batch.json")
    qdoc = read_json(questions_path)
    questions = {str(q["id"]): q for q in qdoc["questions"]}
    attempts = tici.load_all(batch_dir)
    if not attempts:
        raise Refused("这个批次里没有题次记录")
    index = {(i["arm"], i["question"], i["rep"]): i["blind"] for i in read_json(batch_dir / "index.json")}
    plan_cap = (batch.get("caps") or {}).get("per_question_usd_milli")
    ledger = trial_ledger(batch_dir)
    check_booked(ledger, attempts)
    arms: dict[str, list[Row]] = {}
    for a in attempts:
        if a.arm not in batch["arms"]:
            raise Refused(f"题次记录里的臂 {a.arm} 没有在批次头登记")
        blind = index.get((a.arm, a.question, a.rep))
        f = batch_dir / "verdicts" / f"{blind}.json"
        v = read_json(f) if blind and f.exists() else None
        arms.setdefault(a.arm, []).append(
            Row(a, v, v is not None, plan_cap if plan_cap is not None else a.cap_usd_milli)
        )
    by_role = {batch["arms"][name]["role"]: name for name in arms}

    registry = []
    for name, reg in batch["arms"].items():
        seen = sorted({m for r in arms.get(name, []) for m in r.a.models_seen})
        registry.append(
            {
                "臂": name,
                "模型": reg["model"],
                "版本标识": reg["version"],
                "端点": reg["endpoint"],
                "采样参数": reg.get("sampling") or {},
                "计量来源": reg.get("metering") or reg.get("meter"),
                "价表版本": reg["price_table"],
                "运行记录里读回的模型标识与登记一致": bool(seen) and seen == [reg["model"]],
            }
        )

    pairs = {}
    for first, second in PAIRS:
        if first in by_role and second in by_role:
            cells = _pair(arms[by_role[first]], arms[by_role[second]])
            if (first, second) == ("benhuo", "tonghuo"):
                d = cells["只有前者过"] + cells["只有后者过"]
                cells.update({"不一致数 d": d, "噪声底 m": noise_floor(d)})
            pairs[f"{ROLE_ZH[first]}对{ROLE_ZH[second]}"] = cells

    found = read_jsonl(batch_dir / "findings.jsonl")
    classes = read_json(batch_dir / "classes.json") if (batch_dir / "classes.json").exists() else None
    sc = read_json(batch_dir / "selfcheck.json") if (batch_dir / "selfcheck.json").exists() else None
    stops = read_json(batch_dir / "stops.json") if (batch_dir / "stops.json").exists() else []  # 试火台去停题的经过
    rj = read_json(batch_dir / "rejudge.json") if (batch_dir / "rejudge.json").exists() else None
    fails = read_json(batch_dir / "judge_failures.json") if (batch_dir / "judge_failures.json").exists() else {}
    verdicts = [r.v for rs in arms.values() for r in rs if r.v]
    judge_model = sorted({(r.v["model"], r.v["model_version"]) for rs in arms.values() for r in rs if r.v})
    limit = (batch.get("judge") or {}).get("seconds_per_item")
    timed = [float(v["seconds"]) for v in verdicts if isinstance(v.get("seconds"), int | float)]
    start, end = batch.get("start") or {}, batch.get("end")
    changed = end is None or end != start or bool(start.get("dirty"))
    gongfa = {r.a.gongfa for rs in arms.values() for r in rs}

    return {
        "批次头": {
            "批次号": batch["id"],
            "日期": batch["date"],
            "用途": batch["purpose"],
            "试火计划的哈希": batch["plan_hash"],
            "题集代号": batch["question_set"]["code"],
            "题集摘要": sha(qdoc),
            "题集来源": batch["question_set"]["source"],
            "题数": len(questions),
            "每条臂每道题跑的次数": batch["runs_per_question"],
            "引擎的提交号": start.get("commit"),
            "配置摘要": start.get("config_digest"),
            "功法摘要": sorted(g for g in gongfa if g) or ["导出里没有"],
            "各题次开题时的设置摘要": sorted({r.a.settings for rs in arms.values() for r in rs if r.a.settings})
            or ["导出里没有"],
            "盲判三段的版本": _prompts_version(verdicts, sc),
            "盲判用的模型": [f"{n}（{ver}）" for n, ver in judge_model] or ["还没有判"],
            "每题次的盲判时限（秒）": limit if limit is not None else "无",
            "抽样量": f"每个子问 {mangpan.PER_SUBQ} 条，一份回答至多 {mangpan.PER_ANSWER} 条",
            "归类器的版本": classes["classifier"] if classes else "这一批还没有归类",
            "并行路数": batch["parallel"],
            "看门狗的时限（秒）": batch["watchdog_s"] if batch["watchdog_s"] is not None else "没有设",
            "每题上限的来源": "试火计划" if plan_cap is not None else "各次运行自己的上限",
        },
        "逐臂登记": {
            "各臂": registry,
            "不对等的项": batch.get("unequal") or "无",
            "原形门的状态": batch["yuanxing_gate"],
        },
        "每条臂一组": [_arm(name, batch["arms"][name], rows) for name, rows in sorted(arms.items())],
        "成对比较": pairs,
        "试火的账": ledger_view(ledger, attempts),
        "按轴分层（过线题次/题次）": _axes(questions, arms),
        "发现与类别": {
            "发现记录数": {zh: sum(r["verdict"] == k for r in found) for k, zh in ADVERSE_ZH.items()}
            | {"合计": len(found)},
            "类别": _classes(classes) if classes else "这一批还没有归类：发现记录先存着，跑 guilei classify 补算",
        },
        "量具自检": {
            "盲判的自检样本": {k: mangpan.sample_outcome(r, sc.get("max_tokens")) for k, r in sc["results"].items()}
            if sc
            else "没有记录",
            "自检时没做成、补跑过的样本": _redone(sc, "rerun"),
            "自检时判错、重判过的样本": _redone(sc, "rejudged"),
            "到时限去停的题次数": sum(s["why"] == "watchdog" for s in stops),
            "试火中止时去停的在途题次数": sum(s["why"] in ("total-cap", "abort", "interrupt") for s in stops),
            "到时限、试火台没关掉、由实例的墙钟关掉的题次数": sum(
                s["why"] == "watchdog" and s["result"] == "stopped" and s.get("refused") is not None for s in stops
            ),
            "交付后在实例上等人的题（不再花钱；实例闲置满期限才关，要清掉就到实例上确认关题）": [
                f"{s['key']}（实例 {s['instance']}，题号 {s['pid']}）" for s in left_waiting(stops)
            ]
            or "无",
            "停失败的题次（可能还在跑，要人去实例上手工停；花费是提交关题那一刻读到的数，只是下限）": [
                f"{s['key']}（实例 {s['instance']}，题号 {s['pid']}）："
                + STOP_FAILED_ZH.get(str(s.get("failure")), "停失败")
                for s in still_failed(stops)
            ]
            or "无",
            "盲判登记的输出上限与温度": _made_with(verdicts, sc),
            "自检时每个题次的盲判用时（秒）": {k: r.get("seconds", "没有记") for k, r in sc["results"].items()}
            if sc
            else "没有记录",
            "正式判每题次的盲判用时（秒）": {
                "份数": len(timed),
                "中位数": round(statistics.median(timed), 3),
                "最大值": round(max(timed), 3),
            }
            if timed
            else "还没有判，或判的记录里没有用时",
            "正式判时用时超过时限的回答份数": sum(t > limit for t in timed) if limit is not None else "无（没有时限）",
            "重判一致率": f"{rj['agree']}/{rj['chosen']}（另有 {rj['failed']} 份没做成）" if rj else "没有重判",
            "盲判没做成的回答份数": len(fails),
            "盲判没做成的调用次数（到输出上限、没给出合规的输出、端点不通分开计）": _judge_calls(batch_dir),
            "回原文搜索超过时间上限的次数": sum(int(v.get("search_timeouts") or 0) for v in verdicts),
            "导出的用量与服务商账单的对账差异": batch.get("reconciliation") or "未对账",
            "盲判自己的调用花费": _own_calls(batch_dir),
            "价表的节假日没有覆盖到的调用": _uncovered(arms, batch_dir),
        },
        "完整性": {
            "运行期间代码与配置是否改动过": "是（或没有记结束）" if changed else "否",
            "各题次的功法摘要是否一致": len(gongfa) == 1,
            "这一批里转成开发题的数量": batch["converted_to_dev"],
            "补进来的新题数量": batch["added_questions"],
            "这套题集已经用于判定的次数": batch["set_judged_times"],
            "复用了哪些臂的结果": batch["reused"] or "无",
        },
    }


def render(doc: Any, depth: int = 0) -> list[str]:
    pad = "  " * depth
    if isinstance(doc, dict):
        out = []
        for k, v in doc.items():
            if isinstance(v, (dict, list)) and v:
                out.append(f"{pad}- {k}：")
                out += render(v, depth + 1)
            else:
                out.append(f"{pad}- {k}：{_scalar(v)}")
        return out
    if isinstance(doc, list):
        out = []
        for v in doc:
            if isinstance(v, (dict, list)):
                out += render(v, depth) + [""]
            else:
                out.append(f"{pad}- {_scalar(v)}")
        return out
    return [f"{pad}{_scalar(doc)}"]


def _scalar(v: Any) -> str:
    if v is True:
        return "是"
    if v is False:
        return "否"
    if v is None or v == {} or v == []:
        return "无"
    return str(v)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="liangju.huizong")
    ap.add_argument("--batch", required=True)
    ap.add_argument("--questions", required=True)
    a = ap.parse_args(argv)
    try:
        doc = build(Path(a.batch), Path(a.questions))
    except Refused as e:
        print(f"拒绝：{e}", file=sys.stderr)
        return 2
    write_json(Path(a.batch) / "summary.json", doc)
    lines = ["# 试火汇总", ""]
    for title, body in doc.items():
        lines += [f"## {title}", "", *render(body), ""]
    (Path(a.batch) / "summary.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"写好了 {Path(a.batch) / 'summary.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
