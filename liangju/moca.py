"""摩擦读数（设计 17 §10）：从一次运行结束后的记录里数摩擦占比、一次跑通、有效时长、安静停止。

读的只有运行结束之后的东西：每个会话的机器可读流水（会话后端逐行写出的事件；焚决的会话记录里是 `events` 一栏，
原形臂是它自己的 `transcript.jsonl`），以及这道题的事件导出。不读运行中的状态，不往运行里写东西，不 import 任何组件。
同一把尺子量所有臂：工具名先归到同一套（`mcp__…__exec` 与 `Bash` 都是 `exec`），之后的规则不看臂。

一次工具调用归进下面几类之一：

    M1 申请  M2 探测  M3 探活  M4 交接  M5 重装  M6 环境性失败与重试   这六类是摩擦
    S 解题（读题、读材料、写与跑解题的代码、向题面的服务发请求、交付）   不是摩擦
    G 管理动作（更新计划、求助、写接续摘要）                           单列，不进分子
    W 联网搜索与网页抓取（会话后端自带的那两样工具，按工具名认）         单列，不是摩擦也不是解题

能机械定的先机械定（`mechanical`），其余交给一个单独登记的模型判读（`judge`）：固定的提示词，带已知答案的自检样本，
全部判对才启用，与各臂的模型不同。提示词、自检样本与机械规则合成这把尺子的版本（`ruler`）。

    python -m liangju.moca version
    python -m liangju.moca selfcheck --judge judge.json --out selfcheck.json
    python -m liangju.moca measure --records <流水…> [--events <pid>.events.json] --judge judge.json \\
        --selfcheck selfcheck.json --arm-model <臂的模型> --out reading.json [--labels labels.jsonl]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .common import Refused, read_json, sha, write_json
from .model import Client, HttpClient, JudgeModel, ModelError, record_fits

HERE = Path(__file__).parent
FRICTION = ("M1", "M2", "M3", "M4", "M5", "M6")
LABELS = (*FRICTION, "S")  # 判读只许给这几个；G 只由工具名机械给出
NAMES = {
    "M1": "申请",
    "M2": "探测",
    "M3": "探活",
    "M4": "交接",
    "M5": "重装",
    "M6": "环境性失败与重试",
    "S": "解题",
    "G": "管理动作",
    "W": "联网搜索与网页抓取",
}
BATCH = 20  # 一次判读看多少条调用（连着的，前后文就在同一批里）
GIST_IN, GIST_OUT = 600, 400  # 给判读看的调用与结果各截多长
RETRIES = 2  # 一批的回答不合规时再问几次；仍不合规就记「没判成」
QUIET_S = 60  # 没有在途求解会话、又不在任何写明的状态里，超过这么久算一段安静停止
RETRY_GAP_S = 360  # 一个失败的求解会话之后这么久之内又起了一个，中间算故障重试，不算安静停止

# ---------- 机械规则用的几张表（尺子的一部分，改了版本就变） ----------

SAME_TOOL = {"Bash": "exec", "BashOutput": "jobs", "KillShell": "jobs", "TodoWrite": "plan"}  # 各臂的工具名归到一套
MANAGE = ("plan", "ask_human", "checkpoint")  # 管理动作
# 会话后端自带的联网搜索与网页抓取（设计 17 §7.6、§10.1）：前两个是它的工具名，后两个是模型端点服务端工具的名字。
# 只认这四个名字；经别的工具（例如执行环境里的命令）上网的，照旧按命令归类
WEB = {"WebSearch": "搜索", "web_search": "搜索", "WebFetch": "抓取", "web_fetch": "抓取"}
NET_FORBIDS_WEB = ("declared", "packages")  # 任务的网络声明取这两个值时，不许联网搜索与抓取
ENV_ENDS = ("timeout", "oom", "killed", "hibernated")  # 结束方式：因环境而结束
ENV_REASONS = ("env_lost", "env_rebuilt", "egress_denied", "mem_limit", "hibernated")  # 原因码：环境类
# 没有结构化字段的记录（原形臂、改造之前的运行）里，环境类失败只能认工具返回里系统自己说的话
ENV_MARKERS = ("内部错误：", "执行环境没了", "执行环境起不来", "Command timed out after", "被出口拦下")
INSTALL = re.compile(
    r"(?:\bpip3?|\bpython3?\s+-m\s+pip|\buv\s+pip)\s+install\b|\bapt(?:-get)?\s+(?:-\S+\s+)*install\b"
    r"|\bapk\s+add\b|\bnpm\s+(?:i|install)\b|\bconda\s+install\b|\bgem\s+install\b|\bcargo\s+install\b"
)


@dataclass
class Call:
    n: int  # 这次运行里第几次工具调用，从 0 起
    session: int  # 第几份流水
    tool: str  # 归一后的工具名
    name: str  # 原来的工具名
    input: dict[str, Any]
    text: str  # 这次调用的要点：命令、路径、地址
    result: str = ""
    error: bool = False
    meta: dict[str, Any] = field(default_factory=dict)  # 工具返回里的结构化字段（返回是一个 JSON 对象时）
    answered: bool = False  # 流水里有没有它的返回


def append_jsonl(path: Path, row: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")


def tool_word(name: str) -> str:
    word = name.split("__", 2)[2] if name.startswith("mcp__") and name.count("__") >= 2 else name
    return SAME_TOOL.get(word, word)


def _as(v: Any, kind: type, default: Any) -> Any:
    return v if isinstance(v, kind) else default


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(b.get("text", "")) for b in content if isinstance(b, dict) and b.get("type") == "text")
    return ""


def _gist(inp: dict[str, Any]) -> str:
    body = next((inp[k] for k in ("content", "new_string") if isinstance(inp.get(k), str) and inp[k]), "")
    if isinstance(inp.get("file_path"), str) and body:  # 写文件：光看路径分不出是笔记还是解题的代码
        return f"{inp['file_path']}\n{body}"
    for k in ("cmd", "command", "file_path", "path", "target", "url", "pattern", "query", "action"):
        if isinstance(inp.get(k), str) and inp[k]:
            return str(inp[k])
    return json.dumps(inp, ensure_ascii=False, sort_keys=True)


def read_events(path: Path) -> list[dict[str, Any]]:
    """一份流水：逐行的事件，或者一份会话记录（`events` 一栏），或者直接是事件的数组。"""
    raw = path.read_text(encoding="utf-8")
    try:
        doc = json.loads(raw)
    except ValueError:
        doc = None
    if isinstance(doc, dict) and isinstance(doc.get("events"), list):
        rows = doc["events"]
    elif isinstance(doc, list):
        rows = doc
    else:
        rows = []
        for line in raw.splitlines():
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue  # 写到一半被打断的那一行：不认
    return [r for r in rows if isinstance(r, dict)]


def calls_of(sessions: list[list[dict[str, Any]]]) -> tuple[list[Call], int]:
    """各份流水里的工具调用，按先后排；另回模型调用的次数（按消息编号去重，没有编号的一条算一次）。"""
    calls: list[Call] = []
    by_id: dict[str, Call] = {}
    seen: set[str] = set()
    model_calls = 0
    for s, events in enumerate(sessions):
        for ev in events:
            msg: dict[str, Any] = _as(ev.get("message"), dict, {})
            content: list[Any] = _as(msg.get("content"), list, [])
            if ev.get("type") == "assistant":
                mid = str(msg.get("id") or "")
                if not mid or f"{s}:{mid}" not in seen:
                    model_calls += 1
                    seen.add(f"{s}:{mid}")
                for b in content:
                    if not isinstance(b, dict):
                        continue
                    kind = str(b.get("type") or "")
                    if kind in ("tool_use", "server_tool_use"):  # 后一种在模型端点那一头执行，照样是一次调用
                        inp: dict[str, Any] = _as(b.get("input"), dict, {})
                        name = str(b.get("name") or "")
                        c = Call(len(calls), s, tool_word(name), name, inp, _gist(inp))
                        calls.append(c)
                        by_id[f"{s}:{b.get('id')}"] = c
                    elif kind.endswith("_tool_result") and f"{s}:{b.get('tool_use_id')}" in by_id:
                        # 服务端工具的返回与调用在同一条模型消息里；出错时内容是一个带 error_code 的对象
                        c1 = by_id[f"{s}:{b.get('tool_use_id')}"]
                        body = b.get("content")
                        c1.result = body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)
                        c1.error, c1.answered = isinstance(body, dict) and "error_code" in body, True
            elif ev.get("type") == "user":
                for b in content:
                    if isinstance(b, dict) and b.get("type") == "tool_result":
                        c2 = by_id.get(f"{s}:{b.get('tool_use_id')}")
                        if c2 is None:
                            continue
                        c2.result, c2.error, c2.answered = _text_of(b.get("content")), bool(b.get("is_error")), True
                        try:
                            meta = json.loads(c2.result)
                        except ValueError:
                            meta = None
                        if isinstance(meta, dict):
                            c2.meta = meta
    return calls, model_calls


# ---------- 机械的那一半 ----------


def _env_failed(c: Call) -> str | None:
    if c.meta.get("ended_by") in ENV_ENDS:
        return f"结束方式 {c.meta['ended_by']}"
    if c.meta.get("reason") in ENV_REASONS:
        return f"原因码 {c.meta['reason']}"
    head = c.result[:400]
    for m in ENV_MARKERS:
        if m in head and (c.error or not c.meta):
            return f"返回里写着「{m}」"
    return None


def _succeeded(c: Call) -> bool:
    if c.error or not c.answered:
        return False
    return bool(c.meta.get("exit_code", 0) == 0)


def _sig(c: Call) -> tuple[str, str]:
    return c.tool, " ".join(c.text.split())


def mechanical(calls: list[Call]) -> dict[int, tuple[str, str]]:
    """能不看内容就定的：调用序号 → (类, 依据)。没出现在结果里的交给判读。"""
    out: dict[int, tuple[str, str]] = {}
    installed: set[tuple[str, str]] = set()
    prev_failed: Call | None = None
    for c in calls:
        action = str(c.input.get("action") or "")
        why = _env_failed(c)
        if c.tool in WEB:
            out[c.n] = ("W", "工具是联网搜索" if WEB[c.tool] == "搜索" else "工具是网页抓取")
        elif c.tool == "request_access":
            out[c.n] = ("M1", "工具是访问申请")
        elif c.tool in MANAGE:
            out[c.n] = ("G", f"工具是 {c.tool}")
        elif c.tool == "deliver":
            out[c.n] = ("S", "交付")
        elif c.tool == "env" and action == "rebuild":
            out[c.n] = ("M5", "叫重建执行环境")
        elif c.tool == "env":
            out[c.n] = ("M3", "看执行环境的现状")
        elif c.tool == "jobs" and c.meta.get("jobs") == [] and action in ("", "list"):
            out[c.n] = ("M3", "查后台任务，一个也没有")
        elif why is not None:
            out[c.n] = ("M6", why)
        elif prev_failed is not None and _sig(prev_failed) == _sig(c):
            out[c.n] = ("M6", f"重试第 {prev_failed.n} 次调用（它因环境而失败）")
        elif c.tool == "exec" and INSTALL.search(c.text) and _sig(c) in installed:
            out[c.n] = ("M5", "同一条安装命令此前成功过")
        if c.tool == "exec" and INSTALL.search(c.text) and _succeeded(c):
            installed.add(_sig(c))
        prev_failed = c if out.get(c.n, ("", ""))[0] == "M6" and why is not None else None
    return out


# ---------- 判读的那一半 ----------


def prompt() -> str:
    return (HERE / "prompts" / "moca.md").read_text(encoding="utf-8")


def canary() -> dict[str, Any]:
    doc: dict[str, Any] = read_json(HERE / "moca_canary.json")
    return doc


def ruler() -> dict[str, str]:
    """这把尺子的版本：提示词、自检样本、机械规则。三样里改一个字，版本就变，旧的自检记录不再认。"""
    rules = {
        "labels": LABELS,
        "batch": BATCH,
        "gist": [GIST_IN, GIST_OUT],
        "same_tool": SAME_TOOL,
        "manage": MANAGE,
        "web": WEB,
        "net_forbids_web": NET_FORBIDS_WEB,
        "env_ends": ENV_ENDS,
        "env_reasons": ENV_REASONS,
        "env_markers": ENV_MARKERS,
        "install": INSTALL.pattern,
        "quiet_s": QUIET_S,
        "retry_gap_s": RETRY_GAP_S,
        "wrap_up_pct": WRAP_UP_PCT,
    }
    parts = {"prompt": sha(prompt().encode("utf-8")), "canary": sha(canary()), "rules": sha(rules)}
    return {**parts, "ruler": sha(parts)[:16]}


def _cut(s: str, n: int) -> str:
    s = s.strip()
    return s if len(s) <= n else s[: n * 2 // 3] + " …… " + s[-(n // 3) :]


def render(batch: list[Call], fixed: dict[int, tuple[str, str]]) -> str:
    """一批连着的调用排成给判读看的文字。机械定了类的也列出来当前后文，标明已定，不用再判。"""
    lines = []
    for c in batch:
        tag = f"（已定为 {fixed[c.n][0]}，不用判）" if c.n in fixed else ""
        state = "没有返回" if not c.answered else ("失败" if c.error or c.meta.get("exit_code", 0) != 0 else "成功")
        res = c.meta.get("output") if isinstance(c.meta.get("output"), str) else c.result
        lines.append(
            f"#{c.n} 工具 {c.tool}{tag}\n调用：{_cut(c.text, GIST_IN)}\n结果（{state}）：{_cut(str(res), GIST_OUT)}"
        )
    return "\n\n".join(lines)


def read_labels(text: str, want: list[int]) -> tuple[dict[int, str], str]:
    """回答要是一个 JSON 对象 {"labels": [{"n": 序号, "c": 类}…]}，正好覆盖要判的每一条。

    回 (序号 → 类, 不合规的原因)。"""
    m = re.search(r"\{.*\}", text, re.S)
    try:
        doc = json.loads(m.group(0)) if m else None
    except ValueError:
        doc = None
    rows = doc.get("labels") if isinstance(doc, dict) else None
    if not isinstance(rows, list):
        return {}, '回答里没有 {"labels": […]} 这个对象'
    got: dict[int, str] = {}
    for r in rows:
        if not isinstance(r, dict) or type(r.get("n")) is not int or r.get("c") not in LABELS:
            return {}, f'有一项不是 {{"n": 序号, "c": 类}}，或者类不在 {list(LABELS)} 里：{r!r}'
        got[r["n"]] = r["c"]
    if set(got) != set(want):
        return {}, f"要判的是 {want}，回答里给的是 {sorted(got)}"
    return got, ""


def judge(
    calls: list[Call], fixed: dict[int, tuple[str, str]], client: Client, log: Path | None = None
) -> dict[int, str]:
    """把机械没定的调用一批一批交给判读。回 序号 → 类；一批问了几次仍不合规的，那一批要判的都不在结果里（没判成）。"""
    out: dict[int, str] = {}
    for i in range(0, len(calls), BATCH):
        batch = calls[i : i + BATCH]
        want = [c.n for c in batch if c.n not in fixed]
        if not want:
            continue
        user, err = f"要判的序号：{want}\n\n{render(batch, fixed)}", ""
        for attempt in range(RETRIES + 1):
            try:
                turn = client.chat(prompt(), [{"role": "user", "text": user + err}])
            except ModelError as e:
                why, text, usage = str(e), "", {}
            else:
                got, why = read_labels(turn.text, want)
                text, usage = turn.text, turn.usage
                if not why:
                    out.update(got)
            if log is not None:
                append_jsonl(
                    log,
                    {
                        "batch": i // BATCH,
                        "attempt": attempt,
                        "want": want,
                        "ok": not why,
                        "why": why,
                        "usage": usage,
                        "answer": text[:2000],
                    },
                )
            if not why:
                break
            err = f"\n\n上一次的回答不合规：{why}。只回那个 JSON 对象。"
    return out


def selfcheck(cfg: JudgeModel, client: Client, log: Path | None = None) -> dict[str, Any]:
    """自检样本：一段已知答案的调用。全部判对才算通过；有一条没判成也不算通过。"""
    doc = canary()
    calls, _ = calls_of([doc["events"]])
    fixed = mechanical(calls)
    t0 = time.monotonic()
    got = judge(calls, fixed, client, log)
    rows = []
    for c in calls:
        want = doc["expected"][str(c.n)]
        cls = fixed[c.n][0] if c.n in fixed else got.get(c.n)
        rows.append({"n": c.n, "want": want, "got": cls, "by": "机械" if c.n in fixed else "判读", "ok": cls == want})
    return {
        "model": cfg.name,
        "version": cfg.version,
        "max_tokens": cfg.max_tokens,
        "temperature": cfg.temperature,
        **ruler(),
        "passed": all(r["ok"] for r in rows),
        "rows": rows,
        "seconds": round(time.monotonic() - t0, 1),
    }


def check_judge(cfg: JudgeModel, record: dict[str, Any] | None, arm_models: list[str]) -> None:
    """判读启用之前的核对，与盲判同一套规矩。不过就拒绝，一条都不判。"""
    if cfg.name in arm_models:
        raise Refused(f"判读的模型 {cfg.name} 与一条臂的模型相同：自己判自己不算数，换一个")
    if not record:
        raise Refused("没有自检记录：先跑 selfcheck")
    r = ruler()
    if (record.get("model"), record.get("version")) != (cfg.name, cfg.version) or record.get("ruler") != r["ruler"]:
        raise Refused(f"自检记录不是这个模型、这个版本、这把尺子（{r['ruler']}）的：重跑 selfcheck")
    if not record.get("passed"):
        bad = [x["n"] for x in record.get("rows", []) if not x.get("ok")]
        raise Refused(f"自检没有全部判对（第 {bad} 条不对或没判成）：这个模型不能当判读用")
    why = record_fits(cfg, record.get("max_tokens"), record.get("temperature"))
    if why:
        raise Refused(why)


# ---------- 从事件导出里数的三项 ----------

HUMAN_STEPS = ("grant_scope", "revoke_scope", "hint", "follow_up", "halt", "approve")
WRAP_UP_PCT = 10  # 收尾保留：题预算的这一份（百分数）。余量低于它，做完模型的题就是“预算用完”（设计 17 §4.2）


def _spans(events: list[dict[str, Any]], end: int) -> tuple[list[tuple[int, int, bool]], list[tuple[int, int, str]]]:
    """求解会话在途的时段 (起, 止, 是否以失败结束)，与写明的停的时段 (起, 止, 哪一种)。时刻都是毫秒。"""
    lease: dict[str, int] = {}
    work: list[tuple[int, int, bool]] = []
    stops: list[tuple[int, int, str]] = []
    stop: tuple[int, str] | None = None
    asks: dict[str, int] = {}
    # 预算用完（做完模型的题）：没有在途的求解会话，求解会话能用的余量低于收尾保留。金额与 token 两条轨各看各的，
    # 只看开题时设了上限的轨。余量 = 上限 − 已花；开了复核的题，金额一轨另让出验证份额里还没花的部分。
    # 上限随追问里的追加预算变。班次模型的题不这样认：它到顶是关题
    opened = (events[0].get("body") or {}) if events else {}
    budget = opened.get("budget") or {}
    cap = {k: int(budget.get(k) or 0) for k in ("usd_milli", "tokens")}
    continuous = opened.get("exec_model") == "continuous"
    share = float(budget.get("verify_share") or 0) if opened.get("review") else 0.0
    kinds: dict[str, str] = {}
    spent = {"usd_milli": 0, "tokens": 0}
    verify_spent = 0

    def money_out() -> bool:
        if not continuous or lease:
            return False
        for k, top in cap.items():
            if top <= 0:
                continue
            room = top - spent[k]
            if k == "usd_milli":
                room -= max(0, int(share * top) - verify_spent)
            if room < -(-top * WRAP_UP_PCT // 100):
                return True
        return False

    def begin(ts: int, kind: str) -> None:
        nonlocal stop
        if stop is None:
            stop = (ts, kind)

    def finish(ts: int) -> None:
        nonlocal stop
        if stop is not None:
            stops.append((stop[0], ts, stop[1]))
            stop = None

    for e in events:
        kind, body, ts = e.get("kind"), e.get("body") or {}, int(e.get("ts") or 0)
        if kind == "lease":
            kinds[f"l_{e.get('seq')}"] = str(body.get("kind"))
        if kind == "lease" and body.get("kind") == "solve":
            lease[f"l_{e.get('seq')}"] = ts
        elif kind in ("release", "expire_lease") and body.get("lease") in lease:
            failed = kind == "expire_lease" or body.get("outcome") in ("failed", "nothing")
            work.append((lease.pop(body["lease"]), ts, failed))
            if body.get("outcome") == "budget_exhausted" or money_out():
                begin(ts, "预算或时间用完")
        elif kind == "cost":
            usd = int(body.get("usd_milli") or 0)
            spent["usd_milli"] += usd
            spent["tokens"] += sum(int(body.get(k) or 0) for k in ("tokens_in", "tokens_cached", "tokens_out"))
            if kinds.get(str(body.get("task_id"))) == "verify":
                verify_spent += usd
            if money_out():
                begin(ts, "预算或时间用完")
        elif kind == "budget_mark" and (e.get("actor") or {}).get("kind") == "watchdog":
            # 墙钟到点的标记（哮天犬记的，mark=100、axis=wall_s）：题没有关，停在“预算或时间用完”
            if body.get("mark") == 100 and body.get("axis") == "wall_s":
                begin(ts, "预算或时间用完")
        elif kind == "deliver":
            begin(ts, "已交付")
        elif kind == "halt":
            begin(ts, "人叫停")
        elif kind == "ask" and body.get("wait"):
            asks[str(e.get("seq"))] = ts
            begin(ts, "求助等待")
        elif kind == "hint" and body.get("answers") is not None:
            asks.clear()
            if stop is not None and stop[1] == "求助等待":
                finish(ts)
        elif kind == "follow_up":
            cap["usd_milli"] += int(body.get("budget_add_usd_milli") or 0)
            cap["tokens"] += int(body.get("budget_add_tokens") or 0)
            finish(ts)
        elif kind == "close_problem":
            finish(ts)
    for start in lease.values():
        work.append((start, end, False))
    finish(end)
    return sorted(work), stops


def from_events(events: list[dict[str, Any]]) -> dict[str, Any]:
    """一次跑通、有效时长、安静停止。事件导出是这道题的事件账，这里按 seq 排。

    开题那一条按 seq 找，不要求它排在最前：开题之前登记的材料也在导出里，它们早于这道题，不进计时，只报条数。
    一条开题也没有，或者不止一条，就不是一道题的事件账，拒绝。"""
    events = sorted((e for e in events if isinstance(e.get("ts"), int)), key=lambda e: int(e.get("seq") or 0))
    opens = [i for i, e in enumerate(events) if e.get("kind") == "open_problem"]
    if not opens:
        raise Refused("事件导出里没有开题：这不是一道题完整的事件账")
    if len(opens) > 1:
        raise Refused(f"事件导出里有 {len(opens)} 条开题：这不是一道题的事件账")
    before, events = events[: opens[0]], events[opens[0] :]
    t0 = int(events[0]["ts"])
    closed = next((int(e["ts"]) for e in events if e.get("kind") == "close_problem"), None)
    end = closed if closed is not None else int(events[-1]["ts"])
    work, stops = _spans(events, end)
    # 没有在途求解会话、又不在写明的停里的时段
    busy = sorted([(a, b) for a, b, _ in work] + [(a, b) for a, b, _ in stops])
    gaps: list[tuple[int, int]] = []
    at = t0
    for a, b in busy:
        if a > at:
            gaps.append((at, a))
        at = max(at, b)
    if end > at:
        gaps.append((at, end))
    failed_ends = {b for _, b, bad in work if bad}
    quiet: list[tuple[int, int]] = []
    retrying: list[tuple[int, int]] = []
    for a, b in gaps:
        if (b - a) / 1000 <= QUIET_S:
            continue
        resumed = any(s == b for s, _, _ in work)
        (retrying if a in failed_ends and resumed and (b - a) / 1000 <= RETRY_GAP_S else quiet).append((a, b))
    first_stop = min([a for a, _, _ in stops] + [a for a, _ in quiet] + [end])
    # 一次跑通：从开题到第一次交付或用完（都没有就到末尾），中间没有人的令牌提交的这些操作
    reached = [a for a, _, k in stops if k in ("已交付", "预算或时间用完")]
    until = min([*reached, end])
    broken: list[dict[str, Any]] = [
        {"kind": e["kind"], "seq": e.get("seq"), "at_s": round((int(e["ts"]) - t0) / 1000)}
        for e in events
        if e.get("kind") in HUMAN_STEPS and (e.get("actor") or {}).get("kind") == "human" and t0 < int(e["ts"]) <= until
    ]
    if not reached:
        broken.append({"kind": "没有交付，也没有到预算或时间的界限", "seq": None, "at_s": round((end - t0) / 1000)})
    opened = events[0].get("body") or {}
    return {
        "once_through": {"ok": not broken, "broken_by": broken},
        "effective_s": round((first_stop - t0) / 1000),
        "span_s": round((end - t0) / 1000),
        "quiet_stops": [{"at_s": round((a - t0) / 1000), "seconds": round((b - a) / 1000)} for a, b in quiet],
        "retry_gaps": [{"at_s": round((a - t0) / 1000), "seconds": round((b - a) / 1000)} for a, b in retrying],
        "stops": [{"at_s": round((a - t0) / 1000), "kind": k} for a, _, k in stops],
        "sessions": len(work),
        "closed": closed is not None,
        "opened": {k: opened.get(k) for k in ("exec_model", "gongfa", "lane", "wall_mode", "net") if k in opened},
        "before_open": len(before),
    }


# ---------- 合成一张读数表 ----------


def reading(
    calls: list[Call],
    fixed: dict[int, tuple[str, str]],
    judged: dict[int, str] | None,
    model_calls: int,
    web_forbidden: bool | None = None,
) -> dict[str, Any]:
    """摩擦占比。`judged` 给 None 表示没有判读（只有机械的那一半）：占比只是下界，照实标出。

    `web_forbidden`：这一遍许不许联网搜索与抓取。不许而出现了，`web.clean` 是 False；不知道时给 None，不下结论。"""
    labels: dict[int, str] = {n: c for n, (c, _) in fixed.items()}
    labels.update(judged or {})
    counts = {k: 0 for k in (*FRICTION, "S", "G", "W")}
    for c in labels.values():
        counts[c] += 1
    total = len(calls)
    unjudged = total - len(labels)
    friction = sum(counts[k] for k in FRICTION)
    kinds = [WEB[c.tool] for c in calls if c.tool in WEB]
    rest = total - len(kinds)
    return {
        "tool_calls": total,
        "model_calls": model_calls,
        "by_class": {f"{k} {NAMES[k]}": counts[k] for k in counts},
        "friction_calls": friction,
        "manage_calls": counts["G"],
        "web": {
            "search": kinds.count("搜索"),
            "fetch": kinds.count("抓取"),
            "forbidden": web_forbidden,
            "clean": None if web_forbidden is None else not (web_forbidden and kinds),
            # 这两样多的时候分母被它们撑大，占比显得低：并排给一个不把它们算进分母的数，主读数不变
            "friction_ratio_excluding": round(friction / rest, 4) if kinds and rest else None,
        },
        "unjudged": unjudged,
        "judged": judged is not None,
        # 没判成的两头算：全不是摩擦、全是摩擦。都判成了两个数相等
        "friction_ratio": round(friction / total, 4) if total else None,
        "friction_ratio_max": round((friction + unjudged) / total, 4) if total else None,
    }


def label_rows(
    calls: list[Call], fixed: dict[int, tuple[str, str]], judged: dict[int, str] | None
) -> list[dict[str, Any]]:
    """每一次调用归了哪一类、凭什么：事后查得到。"""
    rows = []
    for c in calls:
        if c.n in fixed:
            cls, by = fixed[c.n][0], f"机械：{fixed[c.n][1]}"
        elif judged is not None and c.n in judged:
            cls, by = judged[c.n], "判读"
        else:
            cls, by = None, "没判成" if judged is not None else "没有判读"
        rows.append({"n": c.n, "session": c.session, "tool": c.tool, "class": cls, "by": by, "text": _cut(c.text, 200)})
    return rows


def _measure(a: argparse.Namespace, client: Client | None = None) -> dict[str, Any]:
    sessions = [read_events(Path(p)) for p in a.records]
    calls, model_calls = calls_of(sessions)
    if not calls:
        raise Refused("这些流水里一次工具调用都没有：检查给的是不是会话的机器可读流水")
    fixed = mechanical(calls)
    judged: dict[int, str] | None = None
    judge_note: dict[str, Any] = {"judged": False}
    if not a.mechanical_only:
        cfg = JudgeModel.load(read_json(Path(a.judge)))
        check_judge(
            cfg, read_json(Path(a.selfcheck)) if a.selfcheck and Path(a.selfcheck).exists() else None, a.arm_model
        )
        log = Path(a.out).with_name(Path(a.out).stem + "_judge_calls.jsonl")
        judged = judge(calls, fixed, client or HttpClient(cfg), log)
        judge_note = {"judged": True, "model": cfg.name, "version": cfg.version}
    run: dict[str, Any] | None = None
    if a.events:
        doc = read_json(Path(a.events))
        run = from_events(doc["events"] if isinstance(doc, dict) else doc)
    # 这一遍许不许联网搜索与抓取：跑的人明说（--web-forbidden），或者任务的网络声明写着；两样都没有就是不知道
    forbidden: bool | None = True if a.web_forbidden else None
    if forbidden is None and run is not None and "net" in run["opened"]:
        forbidden = run["opened"]["net"] in NET_FORBIDS_WEB
    out: dict[str, Any] = {
        **ruler(),
        "judge": judge_note,
        "arm_models": a.arm_model,
        "records": [Path(p).name for p in a.records],
        "friction": reading(calls, fixed, judged, model_calls, forbidden),
    }
    if run is not None:
        out["run"] = run
    # 事件账里没有的几栏由跑的人填，照填的写，注明是人填的
    out["stated"] = {
        k: v
        for k, v in (
            ("score", a.score),
            ("score_source", a.score_source),
            ("seconds", a.seconds),
            ("usd", a.usd),
            ("interventions", a.interventions),
        )
        if v is not None
    }
    write_json(Path(a.out), out)
    if a.labels:
        Path(a.labels).unlink(missing_ok=True)
        for row in label_rows(calls, fixed, judged):
            append_jsonl(Path(a.labels), row)
    return out


def show(out: dict[str, Any]) -> str:
    f = out["friction"]

    def pct(x: float | None) -> str:
        return "—" if x is None else f"{x * 100:.1f}%"

    lines = [f"尺子 {out['ruler']}；工具调用 {f['tool_calls']} 次，模型调用 {f['model_calls']} 次"]
    if f["judged"] and not f["unjudged"]:
        lines.append(f"摩擦占比 {pct(f['friction_ratio'])}（{f['friction_calls']} 次）")
    elif f["judged"]:
        lines.append(
            f"摩擦占比 {pct(f['friction_ratio'])} 到 {pct(f['friction_ratio_max'])}：有 {f['unjudged']} 次没判成"
        )
    else:
        lines.append(f"只有机械的那一半：摩擦占比不低于 {pct(f['friction_ratio'])}，还有 {f['unjudged']} 次没有判读")
    lines.append("各类：" + "，".join(f"{k} {v}" for k, v in f["by_class"].items()))
    w = f["web"]
    if w["search"] or w["fetch"] or w["forbidden"]:
        verdict = ""
        if w["forbidden"]:
            verdict = "；这一遍不许，没有出现" if w["clean"] else "；这一遍不许：不干净"
        lines.append(f"联网搜索 {w['search']} 次，网页抓取 {w['fetch']} 次{verdict}")
        if w["friction_ratio_excluding"] is not None:
            lines.append(f"不把这两样算进分母时，摩擦占比 {pct(w['friction_ratio_excluding'])}")
    run = out.get("run")
    if run:
        once = run["once_through"]
        why = "" if once["ok"] else "：" + "，".join(f"{b['kind']}（第 {b['at_s']} 秒）" for b in once["broken_by"])
        lines.append(f"一次跑通：{'是' if once['ok'] else '否'}{why}")
        lines.append(f"有效时长 {run['effective_s']} 秒，全程 {run['span_s']} 秒，求解会话 {run['sessions']} 个")
        if run["before_open"]:
            lines.append(f"开题之前的 {run['before_open']} 条事件早于这道题，没有进计时")
        q = run["quiet_stops"]
        lines.append(
            f"安静停止 {len(q)} 段"
            + ("：" + "，".join(f"第 {x['at_s']} 秒起 {x['seconds']} 秒" for x in q) if q else "")
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m liangju.moca", description="摩擦读数")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("version", help="打出这把尺子的版本")
    sc = sub.add_parser("selfcheck", help="用自检样本考判读的模型")
    sc.add_argument("--judge", required=True)
    sc.add_argument("--out", required=True)
    m = sub.add_parser("measure", help="量一次运行")
    m.add_argument("--records", nargs="+", required=True, help="各个会话的机器可读流水，按先后给")
    m.add_argument("--events", help="这道题的事件导出（<pid>.events.json）；原形臂没有就不给")
    m.add_argument("--judge")
    m.add_argument("--selfcheck")
    m.add_argument("--arm-model", action="append", default=[], help="各臂用的模型；判读不许与它们相同")
    m.add_argument("--mechanical-only", action="store_true", help="不判读，只出机械的那一半（占比只是下界）")
    m.add_argument(
        "--web-forbidden",
        action="store_true",
        help="这一遍不许联网搜索与抓取网页（事件账的开题里有网络声明时不用给）；出现了就标不干净",
    )
    m.add_argument("--out", required=True)
    m.add_argument("--labels", help="逐次调用归了哪一类、凭什么，写到这里")
    for k, t, h in (
        ("score", str, "得分或解题数"),
        ("score-source", str, "得分的来源"),
        ("seconds", int, "用时（秒）"),
        ("usd", float, "花费（美元）"),
        ("interventions", int, "人介入了几次（没有事件账时由跑的人填）"),
    ):
        m.add_argument(f"--{k}", type=t, help=h + "；人填的，读数表里照实标出")
    a = p.parse_args(argv)
    try:
        if a.cmd == "version":
            print(json.dumps(ruler(), ensure_ascii=False, indent=1))
        elif a.cmd == "selfcheck":
            cfg = JudgeModel.load(read_json(Path(a.judge)))
            rec = selfcheck(cfg, HttpClient(cfg), Path(a.out).with_name(Path(a.out).stem + "_calls.jsonl"))
            write_json(Path(a.out), rec)
            bad = [r["n"] for r in rec["rows"] if not r["ok"]]
            print("自检通过" if rec["passed"] else f"自检没过：第 {bad} 条不对或没判成")
            return 0 if rec["passed"] else 1
        else:
            if not a.mechanical_only and not a.judge:
                raise Refused("要给 --judge 与 --selfcheck，或者明说 --mechanical-only")
            print(show(_measure(a)))
    except Refused as e:
        print(f"拒绝：{e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
