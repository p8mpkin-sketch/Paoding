"""按题读在工作流里的编排（docs/design/fenjue/14-question-led.md）：题面解析 → 领读与追读 → 答题稿 → 回头核对。

`run.Engine` 在识别候选之前调 `read_phase`，在候选清单建好之后调 `answer_phase`；题面没有点名时两处都不进来，
流程与以前逐字节相同。这里的状态都放在工作区的簿记里，不登记成产物（所以不需要新的 Schema）：

- `engine.json` 的 `ql` 键：子问、走哪条路；
- `artifacts/` 里以 `ql:` 起名的几份 JSON（检查点：计划、每一批读了什么、答题稿、核对结果、读数）；
- `facts.jsonl`：只追加的细事实库（答题与核对用；带对方的名字，不给候选、提炼、归位那几步看）；
- `ql.json`：给人和 `trial.py report` 读的汇总（走哪条路、核对读数、读了多少、花了多少）；
- `ql-calls.json`：模型调用的三个数——真做成的、失败的、取自上次记录没有再发的（每次调用后落盘，被打断也不少记）。

预算只认一本账（15 第 3.2 节机制三，18 号计划的 K2b-1）：每次模型调用都经 `Meter`，先在 `budget.Ledger` 上
预留、放行，回来再按实际用量记账；账按用途分份额（识别候选、提炼要点、归位，就是 `budget.STAGE_SHARE`），前面的
步骤借不走后面的。阅读至多花识别候选那份的 `read_share`；答题这一段记在归位的份额里，其中可省的调用（核对、
改写、审读）不许动给归位留的那一份。
token 数与调用次数只是读数：失败后重试的、取自上次记录的都单列。账说停，阅读就停止扩读，排了队没读的照实进
「没读到」；来不及核对的结论标「未核对」。不追加、不借别的步骤的份额。

原来的两条硬线（模型调用次数、token；缺省值取自 2026-11-25 的基线）只留在回退开关 `Limits.budget_lines` 后面：
开了账不拦，回到原来的三条线（按步的份额、token、调用次数）。

墙钟不决定内容（15 第 8 节，第 2 步 2a）：时间只做读数与看门狗。原来按墙钟截断阅读与核对的两条线缺省不起作用，
只留在回退开关 `Limits.wall_lines` 后面；看门狗是整次运行的总时限 `Limits.run_limit_s`（`watchdog`），到了就整次
运行记「未完成（超时）」，不交付截短的内容（`run.Engine._timed_out`）。
"""

from __future__ import annotations

import functools
import json
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import budget, data, dati, shihuo, survey, text, wenti
from .dan import ROLES, BudgetExhausted, Dan, Reply

if TYPE_CHECKING:
    from .run import Delivery, Engine

CODE_FORMS = ("code", "docs")
OWN_PARTS_PER_FILE = 2
OWN_SID_BASE = 90  # 我们自己那份材料的快照编号从 s91 起，与对方的 s1、s2… 分开


@dataclass(frozen=True)
class Limits:
    """按题读的各条线〔占位〕。token 与调用次数取自 2026-11-25 同一道题五次运行的中位数 × 1.5；这两条线只在回退开关
    `budget_lines` 开着时起作用，关着（缺省）时预算只认一本账，它们与 `reserve_calls` 都只作读数的参照。"""

    token_cap: int = 590_000  # 整次运行的 token（入 + 出）
    call_cap: int = 85  # 整次运行的模型调用次数
    read_share: float = 0.50  # 领读、追读、读自家实现合计至多占这么多：账上是识别候选那份预算，回退时是 token 线
    reads_theirs: int = 20  # 对方仓库至多读这么多部分
    reads_own: int = 4  # 我们自己的实现至多读这么多部分
    category_reads: int = 8  # 通用勘察那一轮留的阅读次数（每个类别至多一段）
    parts_per_file: int = 3  # 同一个文件至多先读这么多部分；别的都排完了才回头接着读它
    batch: int = 8  # 一批至多读这么多部分
    core_per_question: int = 3  # 每个子问排在最前的几个文件（找对应的测试时用）
    reserve_calls: int = 28  # 阅读时留给后面各步（候选、答题、核对、审读、提炼、归位）的调用次数
    tail_calls: int = 14  # 回头核对时留给它后面的提炼与归位的调用次数（已含在上一行里）；账上折成这么多次的钱
    read_stop_s: float = 480.0  # 时间线（只在 wall_lines 开着时起作用）：过了这个点不再开新的一批阅读
    verify_stop_s: float = 1200.0  # 时间线（同上）：过了这个点不再开新的一轮核对，剩下的标「未核对」
    wall_lines: bool = False  # 回退开关：开了回到第 2 步之前按墙钟截断阅读与核对的两条线（15 第 8.3 节）
    run_limit_s: float | None = None  # 看门狗：整次运行的总时限（秒，跨会话累计）；不给就不设
    budget_lines: bool = False  # 回退开关：开了账不拦，回到原来的三条线（按步的份额、token、调用次数；15 第 10.2 节）


class RunTimedOut(RuntimeError):
    """看门狗到点：整次运行超过总时限。引擎收到后整次运行记「未完成（超时）」，不交付截短的内容。"""

    def __init__(self, limit_s: float, elapsed_s: float) -> None:
        super().__init__(f"整次运行用了 {elapsed_s:.0f} 秒，超过总时限 {limit_s:g} 秒")
        self.limit_s, self.elapsed_s = limit_s, elapsed_s


class Meter:
    """每一次模型调用都经过这里：先在预算账上预留、放行（`budget.Ledger.admit`，放不下就拒），回来再把实际用量记上
    账。同时数这次运行的模型调用，分三样：真做成的（`made`）、失败的（`failed`：端点调不通、超时等，多半会被重试）、
    取自上次记录没有再发的（`replayed`：会话被打断后接着做，问过的调用直接取调用备忘）。回退开关开着时调用次数那条线
    只看 `made`。被预算挡下的不算一次调用（根本没发出去）。并发时几个线程一起数，所以带锁；按题读的题每次调用后把
    三个数落盘。

    这一次记在哪个用途上：`purpose`，由引擎在每一步开头标（`Engine.charging`）；没标的按当前步骤记，键记进
    `Ledger.unlabeled`。`floor`：这一段的调用不许动的那一份（千分之一美元）。估输入时用的是真正发出去的载荷：
    里面那一层若会给载荷添东西（`dress`，例如带上前几次失败的原因），先照样添上再估。"""

    def __init__(
        self,
        inner: Dan,
        path: Path | None = None,
        active: Callable[[], bool] = lambda: False,
        guard: Callable[[], None] = lambda: None,
        ledger: budget.Ledger | None = None,
        step: Callable[[], str] = lambda: "S3",
    ) -> None:
        self.inner, self.path, self.active, self.guard = inner, path, active, guard
        self.ledger, self.step = ledger, step
        self.purpose: str | None = None
        self.floor = 0
        self.made = self.failed = self.replayed = 0
        self._lock = threading.Lock()
        if path is not None and path.exists():
            try:
                doc = json.loads(path.read_text(encoding="utf-8"))
                self.made, self.failed = int(doc.get("made", 0)), int(doc.get("failed", 0))
                self.replayed = int(doc.get("replayed", 0))
            except (ValueError, TypeError, AttributeError):
                pass  # 写到一半被打断：从零数起，线只会晚到这一个会话的次数

    def _bump(self, kind: str) -> None:
        with self._lock:
            setattr(self, kind, getattr(self, kind) + 1)
            if self.path is not None and self.active():
                tmp = self.path.with_name("." + self.path.name + ".tmp")
                doc = {"made": self.made, "failed": self.failed, "replayed": self.replayed}
                tmp.write_text(json.dumps(doc) + "\n", encoding="utf-8")
                tmp.replace(self.path)

    def _admit(self, role: str, key: str, payload: Mapping[str, Any]) -> budget.Ticket | None:
        led = self.ledger
        if led is None or not led.on:
            return None
        purpose = self.purpose
        if purpose is None:
            purpose = self.step()
            with led.lock:
                led.unlabeled.append(key)
        dress = getattr(self.inner, "dress", None)
        sent = dress(role, key, payload) if callable(dress) else payload
        return led.admit(purpose, role, key, sent, self.floor)

    def call(self, role: str, key: str, payload: Mapping[str, Any]) -> Reply:
        self.guard()  # 看门狗：每次调用之前看一眼总时限（到点抛 RunTimedOut，这次不再发出去）
        t = self._admit(role, key, payload)  # 账：放不下就在这里拒（LedgerFull），这次不发出去
        try:
            r = self.inner.call(role, key, payload)
        except BudgetExhausted:
            if t is not None and self.ledger is not None:
                self.ledger.release(t)
            raise
        except Exception:
            if t is not None and self.ledger is not None:
                self.ledger.release(t)
            self._bump("failed")
            raise
        if t is not None and self.ledger is not None:
            self.ledger.returned(t, key, r.tokens_in, r.tokens_out, r.cached)
        self._bump("replayed" if r.cached else "made")
        return r

    def __getattr__(self, name: str) -> Any:  # forget 等别的方法照旧找里面那一个
        return getattr(self.inner, name)


def par[T](jobs: Sequence[Callable[[], T]], width: int) -> list[T]:
    """并发跑一组互不相干的调用，按原来的次序交回结果。width ≤ 1 就是顺序执行。
    有一个被预算挡下，等其余的做完再把它抛出去（做完的在调用备忘里，接着做时不再花钱）。
    线程是守护线程：会话被终止时主线程退出，不等它们。"""
    n = max(1, min(int(width), len(jobs)))
    if n == 1:
        return [j() for j in jobs]
    results: list[Any] = [None] * len(jobs)
    errors: list[BaseException | None] = [None] * len(jobs)
    todo = list(range(len(jobs)))
    lock = threading.Lock()

    def work() -> None:
        while True:
            with lock:
                if not todo:
                    return
                i = todo.pop(0)
            try:
                results[i] = jobs[i]()
            except BaseException as e:  # noqa: BLE001  原样带回主线程再抛
                errors[i] = e

    threads = [threading.Thread(target=work, daemon=True) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    bad = [e for e in errors if e is not None]
    if bad:
        raise next((e for e in bad if isinstance(e, BudgetExhausted)), bad[0])
    return results


# ---------------------------------------------------------------- 走哪条路


def decide(eng: Engine) -> list[dict[str, str]]:
    """这道题走哪条路，立项时定一次、记进簿记：题面点名了子问、且有一份代码或文档形态的外部材料 → 按题读。
    点名了却不按题读的（开关关着、这道题用的是上一版流程、材料不是代码），把点名的子问与原因一起记下，报告第一行照实写。"""
    q = eng.x.get("ql")
    if isinstance(q, dict):
        return list(q.get("questions", []))
    found = wenti.questions(str(eng.cfg.statement or eng.intake.get("statement") or ""))
    off = ""
    if found and not eng.cfg.question_led:
        off = eng.cfg.question_led_off if eng.cfg.question_led_off in dati.OFF_ZH else "switch"
    elif found and not any(s.form in CODE_FORMS for s in eng._snaps.values()):
        off = "material"
    qs = [] if off else found
    eng.x["ql"] = {"questions": qs, **({"asked": found, "off": off} if off else {})}
    return qs


def questions(eng: Engine) -> list[dict[str, str]]:
    q = eng.x.get("ql")
    return list(q.get("questions", [])) if isinstance(q, dict) else []


def route_line(eng: Engine) -> str:
    q = eng.x.get("ql") or {}
    return dati.route_line(q.get("questions", []), q.get("asked", []), str(q.get("off", "")))


def _main_snapshot(eng: Engine) -> str:
    return next(sid for sid, s in eng._snaps.items() if s.form in CODE_FORMS)


def _elapsed(eng: Engine) -> float:
    return float(eng._elapsed_base + eng.cfg.clock() - eng._t0)


def watchdog(eng: Engine) -> None:
    """看门狗（15 第 8.3 节）：整次运行到了总时限就抛 RunTimedOut。只在每次模型调用之前看，所以最多晚一次调用的
    时长（一次调用自己另有总时限）。它只决定停不停，不决定读多少、核多少。"""
    limit = eng.cfg.limits.run_limit_s
    if limit is not None:
        spent = _elapsed(eng)
        if spent >= limit:
            raise RunTimedOut(limit, spent)


def tick(eng: Engine) -> None:
    """把用时与调用次数记进簿记（只在按题读的题上记；通用勘察的题簿记不多一个字）。"""
    q = eng.x.get("ql")
    if isinstance(q, dict) and q.get("questions"):
        q["elapsed_s"] = round(_elapsed(eng), 1)
        q["calls"] = calls_made(eng)


def _tick(eng: Engine) -> None:
    tick(eng)


def tokens_spent(eng: Engine) -> int:
    return sum(int(a) + int(b) for a, b in eng.state["spent"].get("tokens", {}).values())


def calls_made(eng: Engine) -> int:
    """真做成的模型调用次数（跨会话累计）。失败的、取自上次记录的不在里面。"""
    return int(eng._meter.made)


# ---------------------------------------------------------------- 细事实库


def facts(eng: Engine) -> dict[str, dict[str, Any]]:
    p = eng.ws / "facts.jsonl"
    out: dict[str, dict[str, Any]] = {}
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            if line.strip():
                f = json.loads(line)
                out.setdefault(f["id"], f)
    return out


def _append_facts(eng: Engine, rows: Sequence[Mapping[str, Any]]) -> int:
    have = facts(eng)
    new = 0
    with (eng.ws / "facts.jsonl").open("a", encoding="utf-8") as f:
        for r in rows:
            if r["id"] not in have:
                f.write(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n")
                have[r["id"]] = dict(r)
                new += 1
    return new


# ---------------------------------------------------------------- ① 题面解析


def _pick_and_rank(
    eng: Engine,
    qs: list[dict[str, str]],
    ix: wenti.Index,
    terms: Mapping[str, tuple[list[str], list[str]]],
    tag: str = "",
) -> tuple[dict[str, dict[str, list[str]]], dict[str, list[tuple[float, str]]], dict[str, list[str]], str]:
    """一份仓库的「挑词 + 排文件」：给挑词那一步看检索词命中的名字与文件，加一份不靠检索词的目录概览；
    再按挑中的名字、文件、目录给每个子问排文件。交回 (挑中的, 各子问的文件排序, 各子问的检索用词, 挑词没挑成的原因)。"""
    all_terms = [t for q in qs for part in terms.get(q["id"], ([], [])) for t in part]
    vocab: dict[str, Any] = {**wenti.vocabulary(ix, list(dict.fromkeys(all_terms))), "dirs": wenti.overview(ix)}
    picks: dict[str, dict[str, list[str]]] = {}
    failed = ""
    if vocab["names"] or vocab["files"] or vocab["dirs"]:
        picks, tin, tout, failed = dati.ask_pick(eng.dan, qs, vocab, eng.cfg.nonce, tag)
        eng._spend("S3", "light", tin, tout)
    ranked: dict[str, list[tuple[float, str]]] = {}
    words: dict[str, list[str]] = {}
    for q in qs:
        zh, en = terms.get(q["id"], ([], []))
        pk = picks.get(q["id"], {})
        names = pk.get("names", [])
        ranked[q["id"]] = wenti.rank(ix, [*zh, *en], names, pk.get("files", []), pk.get("dirs", []))
        words[q["id"]] = list(dict.fromkeys([*zh, *en, *(text.fold(n) for n in names if n.isascii())]))
    return picks, ranked, words, failed


PICK_FAILED = {
    "truncated": "两次都被输出上限截断",
    "invalid": "挑出的名字、文件、目录都不在给出的表里",
    "shape": "输出不合要求的形状",
}


def _plan(eng: Engine, qs: list[dict[str, str]], ix: wenti.Index) -> dict[str, Any]:
    lim = eng.cfg.limits
    terms, tin, tout = dati.ask_terms(eng.dan, qs)
    eng._spend("S3", "light", tin, tout)

    def hit_files(qid: str) -> dict[str, dict[str, int]]:
        zh, en = terms.get(qid, ([], []))
        return wenti.search(ix, [*zh, *en])

    zero = [q["id"] for q in qs if not hit_files(q["id"])]
    if zero:  # 没命中的子问：把各词的命中数交回去再要一次词
        fb = []
        for q in qs:
            zh, en = terms.get(q["id"], ([], []))
            n = len(hit_files(q["id"]))
            fb.append(f"{q['id']} 的检索词 {'、'.join([*zh, *en]) or '（空）'} 在对方仓库命中 {n} 个文件")
        fb.append(f"{'、'.join(zero)} 一个文件都没命中：换别的说法、同义词、缩写、词干再给一组")
        again, tin, tout = dati.ask_terms(eng.dan, qs, fb, rnd=2)
        eng._spend("S3", "light", tin, tout)
        for qid in zero:
            if any(again.get(qid, ([], []))):
                terms[qid] = again[qid]
        zero = [q["id"] for q in qs if not hit_files(q["id"])]
    picks, ranked, words, pick_failed = _pick_and_rank(eng, qs, ix, terms)
    zero = [q["id"] for q in qs if not ranked[q["id"]]]  # 检索词没命中、概览里也没挑出东西的子问
    base: dict[str, float] = {}
    for q in qs:
        for s, p in ranked[q["id"]]:
            base[p] = max(base.get(p, 0.0), s)
    core: list[str] = []
    for i in range(lim.core_per_question):  # 各子问轮流取，题面点名的每一问第一批都有份
        for q in qs:
            rows = ranked[q["id"]]
            if i < len(rows) and rows[i][1] not in core:
                core.append(rows[i][1])
    sigs = data.signatures()
    top = sorted(base, key=lambda p: (-base[p], p))[:300]
    return {
        "v": 2,
        "snapshot": ix.snap.sid,
        "terms": {q["id"]: {"zh": terms.get(q["id"], ([], []))[0], "en": terms.get(q["id"], ([], []))[1]} for q in qs},
        "picks": picks,
        "core": core,
        "base": {p: base[p] for p in top},
        "rank": {q["id"]: {p: sc for sc, p in ranked[q["id"]][:150]} for q in qs},
        "words": words,
        "zero": zero,
        **({"pick_failed": pick_failed} if pick_failed else {}),
        "slots": {
            q["id"]: wenti.question_slot(
                q["text"], [*terms.get(q["id"], ([], []))[0], *terms.get(q["id"], ([], []))[1]], sigs
            )
            for q in qs
        },
    }


# ---------------------------------------------------------------- ②③ 领读与追读


def _own(eng: Engine) -> tuple[survey.Snapshot, wenti.Index] | None:
    """我们自己那份材料（立项单里出处是我们仓库的那个来源）。没有就返回 None：只对照能力清单。"""
    if eng._own_ix is not None:
        return eng._own_ix
    nos = set(eng.x.get("own_sources", []))
    for i, s in enumerate((s for s in eng.intake["sources"] if s["no"] in nos), 1):
        mat = eng._material(s)
        if mat is None or s["form"] not in CODE_FORMS:
            continue
        snap = survey.load_snapshot(f"s{OWN_SID_BASE + i}", s["form"], mat)
        eng._own_ix = (snap, wenti.Index.build(snap, survey.probe(snap)))
        eng.x["ql"]["own"] = {"snapshot": snap.sid, "source": s["no"], "ref": s.get("ref", "")}
        return eng._own_ix
    return None


def _new_frontier(
    ix: wenti.Index,
    qs: Sequence[Mapping[str, str]],
    picks: Mapping[str, Mapping[str, Sequence[str]]],
    base: Mapping[str, float],
    rank: Mapping[str, Mapping[str, float]],
    words: Mapping[str, Sequence[str]],
    core: Sequence[str],
    file_cap: int,
) -> wenti.Frontier:
    fr = wenti.Frontier(
        ix,
        dict(base),
        list(core),
        qbase={q["id"]: dict(rank.get(q["id"], {})) for q in qs},
        words={q["id"]: list(words.get(q["id"], [])) for q in qs},
        file_cap=file_cap,
    )
    for q in qs:
        fr.pick(picks.get(q["id"], {}).get("names", []), q["id"])
    return fr


def _own_parts(eng: Engine, own_ix: wenti.Index, qs: list[dict[str, str]], plan: Mapping[str, Any]) -> list[wenti.Part]:
    """我们自己的实现里读哪几部分。和读对方一样先挑再排：给挑词那一步看我们仓库里检索词命中的名字、文件与目录概览，
    挑中的名字的定义最先，各子问轮流取，每个文件至多两部分（定义所在那一段，加命中最密的那一段）。（只按检索词的命中数排，读到的会是计量、转发一类
    字面上沾边的文件，而不是做这件事的那几个。）排好的清单存成检查点，接着做时不再问。"""
    if not eng._done("ql:own"):
        eng._mark("ql:own", "S3", "doing")
        terms = {qid: (list(row["zh"]), list(row["en"])) for qid, row in plan["terms"].items()}
        picks, ranked, words, pick_failed = _pick_and_rank(eng, qs, own_ix, terms, tag="own")
        base: dict[str, float] = {}
        for q in qs:
            for sc, p in ranked[q["id"]]:
                base[p] = max(base.get(p, 0.0), sc)
        rank = {q["id"]: {p: sc for sc, p in ranked[q["id"]][:150]} for q in qs}
        # 每个文件至多两部分：挑中的类定义在文件开头时，做这件事的那段（常在私有方法里）是同一文件里命中最密的另一段
        fr = _new_frontier(own_ix, qs, picks, base, rank, words, [], OWN_PARTS_PER_FILE)
        rows = [
            {"path": p.path, "lines": [p.a, p.b], "why": why, "q": q} for p, why, q in fr.next(eng.cfg.limits.reads_own)
        ]
        _tick(eng)
        body = {"v": 1, "picks": picks, "parts": rows, **({"pick_failed": pick_failed} if pick_failed else {})}
        sha = eng.put("ql:own", body)
        eng._mark("ql:own", "S3", "done", output=sha, summary=f"我们自己的实现：排了 {len(rows)} 部分")
    sid = own_ix.snap.sid
    return [wenti.Part(sid, r["path"], r["lines"][0], r["lines"][1]) for r in eng.get("ql:own")["parts"]]


def _frontier(eng: Engine, ix: wenti.Index, plan: Mapping[str, Any]) -> tuple[wenti.Frontier, list[dict[str, Any]]]:
    fr = _new_frontier(
        ix,
        questions(eng),
        plan["picks"],
        plan["base"],
        plan["rank"],
        plan["words"],
        plan["core"],
        eng.cfg.limits.parts_per_file,
    )
    done: list[dict[str, Any]] = []
    i = 0
    while eng._done(f"ql:batch:{i}"):
        b = eng.get(f"ql:batch:{i}")
        done.append(b)
        for r in b["parts"]:
            if r["side"] == "theirs":
                part = wenti.Part(r["snapshot"], r["path"], r["lines"][0], r["lines"][1])
                fr.note(part, r["follow_q"], r["q"])
        i += 1
    return fr, done


def read_phase(eng: Engine) -> Delivery | None:
    """题面解析、领读、追读。只在识别候选这一步的预算份额用完时交回一次部分交付；别的线到了只是停止扩读。"""
    qs = questions(eng)
    lim = eng.cfg.limits
    sid = _main_snapshot(eng)
    ix = wenti.Index.build(eng._snaps[sid], eng._surveys[sid])
    if not eng._done("ql:plan"):
        if eng._stage_left("S3") <= 0:
            return eng._budget_cut("S3", "ql:plan")
        eng._mark("ql:plan", "S3", "doing")
        plan = _plan(eng, qs, ix)
        _tick(eng)
        sha = eng.put("ql:plan", plan)
        eng._mark(
            "ql:plan",
            "S3",
            "done",
            output=sha,
            summary=f"第一批 {len(plan['core'])} 个文件；没命中的子问 {len(plan['zero'])} 个",
        )
    plan = eng.get("ql:plan")
    if eng._done("ql:read"):
        return None
    eng._mark("ql:read", "S3", "doing")
    fr, done = _frontier(eng, ix, plan)
    own = _own(eng)
    qslot: Mapping[str, str] = plan["slots"]
    stop = ""
    while not stop:
        theirs_n = sum(1 for b in done for r in b["parts"] if r["side"] == "theirs")
        own_done = any(r["side"] == "ours" for b in done for r in b["parts"])
        theirs_b = [b for b in done if any(r["side"] == "theirs" for r in b["parts"])]
        dry = len(theirs_b) >= 2 and all(not any(r["facts"] for r in b["parts"]) for b in theirs_b[-2:])
        want_own = own is not None and not own_done and (len(theirs_b) >= 2 or theirs_n >= lim.reads_theirs)
        room, room_line = _read_room(eng, done)
        if eng._stage_left("S3") <= 0:
            stop = "识别这一步的预算份额用完"
        elif room <= 0:
            stop = room_line
        elif lim.wall_lines and _elapsed(eng) >= lim.read_stop_s and done:
            stop = "到了阅读的时间线"
        if stop:
            break
        n = min(lim.batch, room)
        batch: list[tuple[wenti.Part, str, str, str]] = []
        if want_own and own is not None:
            batch = [(p, "对照我们自己的实现", "ours", "") for p in _own_parts(eng, own[1], qs, plan)[:n]]
        if not batch:
            left = lim.reads_theirs - theirs_n
            if left <= 0:
                stop = "读满了计划的份数"
            elif dry:
                stop = "连续两批没有新的事实"
            else:
                batch = [(p, why, "theirs", q) for p, why, q in fr.next(min(n, left))]
                if not batch:
                    stop = "没有可追的了"
        if not batch:
            if own is not None and not own_done and stop:  # 对方读完了还没回头读自家：补上这一批再停
                batch = [(p, "对照我们自己的实现", "ours", "") for p in _own_parts(eng, own[1], qs, plan)[: max(n, 1)]]
                stop = "" if batch else stop
            if not batch:
                break
        i = len(done)
        uid = f"ql:batch:{i}"
        eng._mark(uid, "S3", "doing")

        slots = [
            "" if side == "ours" else wenti.slot_of(eng._surveys[sid], p, [qslot[q["id"]] for q in qs])
            for p, _, side, _ in batch
        ]

        def job(p: wenti.Part, side: str, slot: str) -> Callable[[], dati.PartRead]:
            if side == "ours":
                assert own is not None
                return lambda: dati.read_part(eng.dan, own[1], p, qs, None, side="ours", nonce=eng.cfg.nonce)
            return lambda: dati.read_part(eng.dan, ix, p, qs, slot, nonce=eng.cfg.nonce)

        results = par(
            [job(p, side, slot) for (p, _, side, _), slot in zip(batch, slots, strict=True)], eng.cfg.parallel
        )
        rows: list[dict[str, Any]] = []
        for (p, why, side, q), slot, r in zip(batch, slots, results, strict=True):
            _append_facts(eng, r.facts)
            eng._append_obs(r.observations)
            eng._spend("S3", "light", r.tokens_in, r.tokens_out)
            if side == "theirs":
                fr.note(p, r.follow_q, q)
            rows.append(
                {
                    "side": side,
                    "slot": slot,
                    "q": q,
                    "snapshot": p.sid,
                    "path": p.path,
                    "lines": [p.a, p.b],
                    "why": why,
                    "facts": [f["id"] for f in r.facts],
                    "observations": dict(sorted(r.obs_q.items())),
                    "follow": r.follow,
                    "follow_q": dict(sorted(r.follow_q.items())),
                    "failed": r.failed,
                    "dropped": r.dropped,
                    "truncated": r.truncated,
                    "tokens_in": r.tokens_in,
                    "tokens_out": r.tokens_out,
                }
            )
        _tick(eng)
        body = {"i": i, "parts": rows}
        sha = eng.put(uid, body)
        nf = sum(len(r["facts"]) for r in rows)
        eng._mark(uid, "S3", "done", output=sha, summary=f"第 {i + 1} 批：读 {len(rows)} 部分，{nf} 条细事实")
        done.append(body)
    parts = [r for b in done for r in b["parts"]]
    per_file: dict[str, int] = {}
    for r in parts:
        if r["side"] == "theirs":
            per_file[r["path"]] = per_file.get(r["path"], 0) + 1
    summary = {
        "v": 2,
        "stop": stop or "没有可追的了",
        "batches": len(done),
        # 每个子问要追的名字里，定义读到了几个（读完之后数的；名字在读之前、读的途中定下，读没读到是事实）
        "chase": fr.chase_report(),
        "by_question": {q["id"]: sum(1 for r in parts if r["side"] == "theirs" and r["q"] == q["id"]) for q in qs},
        "most_parts_one_file": max(per_file.values(), default=0),
        "parts_per_file": lim.parts_per_file,
        "theirs": {
            "parts": sum(1 for r in parts if r["side"] == "theirs"),
            "files": len({r["path"] for r in parts if r["side"] == "theirs"}),
            "lines": sum(r["lines"][1] - r["lines"][0] + 1 for r in parts if r["side"] == "theirs"),
        },
        "ours": {
            "parts": sum(1 for r in parts if r["side"] == "ours"),
            "files": len({r["path"] for r in parts if r["side"] == "ours"}),
        },
        "facts": sum(len(r["facts"]) for r in parts),
        "failed": [f"{r['path']}:{r['lines'][0]}-{r['lines'][1]}" for r in parts if r["failed"]],
        "truncated": sum(int(r["truncated"]) for r in parts),
        "dropped": sum(int(r["dropped"]) for r in parts),
        "order": [f"{r['path']}:{r['lines'][0]}-{r['lines'][1]}" for r in parts],
        "queued": fr.left(),
        "tokens": sum(int(r["tokens_in"]) + int(r["tokens_out"]) for r in parts),
    }
    sha = eng.put("ql:read", summary)
    eng._mark("ql:read", "S3", "done", output=sha, summary=f"读了 {len(parts)} 部分；停止：{summary['stop']}")
    return None


def _read_room(eng: Engine, done: Sequence[Mapping[str, Any]]) -> tuple[int, str]:
    """阅读还能再读几部分，与到了 0 时停止的原因。按已读各部分的平均用量折算；一部分都还没读时按一批算。

    账上（缺省）：阅读至多花识别候选那份预算的 `read_share`，按已读各部分的实际 token 乘价表算钱；调用次数不拦。
    回退开关开着时是原来的两条线：token 线的 `read_share`，与调用次数（给后面各步留 `reserve_calls`、给通用勘察留
    `category_reads`）。"""
    lim = eng.cfg.limits
    parts = [r for b in done for r in b["parts"]]
    if lim.budget_lines:
        spent = sum(int(r["tokens_in"]) + int(r["tokens_out"]) for r in parts)
        avg = spent // len(parts) if parts else 10_000
        room_tok = int((lim.token_cap * lim.read_share - spent) // max(avg, 1))
        room_calls = lim.call_cap - lim.reserve_calls - lim.category_reads - calls_made(eng)
        if room_tok <= 0:
            return room_tok, "阅读的 token 份额用完"
        return min(room_tok, room_calls), "调用次数接近上限"
    pin, pout = eng.cfg.prior.price()[ROLES["reader"]]
    spent = sum(int(r["tokens_in"]) * pin + int(r["tokens_out"]) * pout for r in parts)
    share = int(budget.stage_cap(int(eng.x["budget_usd_milli"]), "S3") * lim.read_share) * 1_000_000
    if not parts:
        return (lim.batch if spent < share else 0), "阅读的预算份额用完"
    return int((share - spent) // max(spent // len(parts), 1)), "阅读的预算份额用完"


def read_paths(eng: Engine) -> set[tuple[str, str]]:
    """按题读已经读过的（文件, 类别）：通用勘察那一轮不再按同一个类别读同一个文件，别的类别照读。"""
    out: set[tuple[str, str]] = set()
    i = 0
    while eng._done(f"ql:batch:{i}"):
        out |= {(r["path"], r["slot"]) for r in eng.get(f"ql:batch:{i}")["parts"] if r["side"] == "theirs"}
        i += 1
    return out


def asked(eng: Engine) -> list[dict[str, Any]]:
    """每个子问和它的观察（给识别候选用）。"""
    by: dict[str, list[str]] = {q["id"]: [] for q in questions(eng)}
    have = eng.observations()
    i = 0
    while eng._done(f"ql:batch:{i}"):
        for r in eng.get(f"ql:batch:{i}")["parts"]:
            for oid, qid in r["observations"].items():
                if oid in have and qid in by and oid not in by[qid]:
                    by[qid].append(oid)
        i += 1
    return [{"id": q["id"], "text": q["text"], "observations": sorted(by[q["id"]])} for q in questions(eng)]


def pick(doc: Mapping[str, Any], asked_rows: Sequence[Mapping[str, Any]], n: int) -> list[str]:
    """预评估自动取哪几个候选：每个子问优先级最高的那个先取，再按优先级补到 n 个。交回的次序按候选编号。"""
    cands = list(doc["candidates"])
    ids: list[str] = []
    for a in asked_rows:
        c = next((c for c in cands if shihuo.covers(c, a)), None)
        if c is not None and c["id"] not in ids:
            ids.append(c["id"])
    ids = ids[:n]
    for c in cands:
        if len(ids) >= n:
            break
        if c["id"] not in ids:
            ids.append(c["id"])
    return [c["id"] for c in cands if c["id"] in ids]


# ---------------------------------------------------------------- ⑦⑧ 答题稿与回头核对


def _snaps(eng: Engine) -> dict[str, survey.Snapshot]:
    out = dict(eng._snaps)
    own = _own(eng)
    if own is not None:
        out[own[0].sid] = own[0]
    return out


def _profile(eng: Engine) -> list[dict[str, Any]]:
    slots = set((eng.get("ql:plan") or {}).get("slots", {}).values())
    return [{k: d[k] for k in ("dim", "meaning", "level")} for d in data.profile()["dims"] if d["slot"] in slots]


def _tail_keep(eng: Engine) -> int:
    """答题这一段里可省的调用（核对、改写、审读）不许动的那一份（千分之一美元）：给后面的归位留的。原来是调用次数
    线里的 `tail_calls` 次，账上折成这么多次调用的钱，每次按这次运行到此为止的平均花费算（已结算的花费 ÷ 做成的与
    取自上次记录的调用次数）。回退开关开着时是 0：那时留给后面的是调用次数，不是钱。"""
    lim = eng.cfg.limits
    if lim.budget_lines:
        return 0
    m = eng._meter
    n = int(m.made) + int(m.replayed)
    return lim.tail_calls * -(-eng._ledger.spent() // max(n, 1))


def _spared[T](f: Callable[[], T]) -> Callable[[], T | None]:
    """可省的调用（核对、改写、审读）：被账拒了就交回 None，由调用的地方照「预算用完」停下这一轮，不停整次运行。"""

    def g() -> T | None:
        try:
            return f()
        except budget.LedgerFull:
            return None

    return g


def _settle_spared(eng: Engine) -> None:
    """可省的那一轮被账拒了、整轮放弃时，已经回来却没有单元结算的用量照常记进花费：真花了的钱不漏记。"""
    for tier, tin, tout in eng._ledger.unsettled("S5"):
        eng._spend("S5", tier, tin, tout)


def _answering(f: Callable[[Engine], Delivery | None]) -> Callable[[Engine], Delivery | None]:
    """答题这一段的花费记在归位那份预算上（S5）。"""

    @functools.wraps(f)
    def g(eng: Engine) -> Delivery | None:
        with eng.charging("S5"):
            return f(eng)

    return g


@_answering
def answer_phase(eng: Engine) -> Delivery | None:
    """写答题稿，再对着源码逐条核对。结论最后的标注取核对的结果。只在归位这一步的预算份额用完时交回部分交付。
    核对、改写、审读是可省的：不许动给归位留的那一份（`_tail_keep`），账说停就停下，剩下的照实标「未核对」，
    不停整次运行。"""
    qs = questions(eng)
    lim = eng.cfg.limits
    fx = facts(eng)
    doc = eng.get("candidates.json")
    keep = _tail_keep(eng)

    def left() -> int:
        return eng._stage_left("S5") - keep

    if not eng._done("ql:draft"):
        if eng._stage_left("S5") <= 0:
            return eng._budget_cut("S5", "ql:draft")
        eng._mark("ql:draft", "S3", "doing")
        cands = [
            {
                "id": c["id"],
                "title": c["title"],
                "slot": c["slot"],
                **({"registered": c["dedupe"]["bang"]} if c.get("dedupe") else {}),
            }
            for c in doc["candidates"]
        ]
        draft: dict[str, Any] = {}
        problems: list[str] = []
        if any(f["side"] == "theirs" for f in fx.values()):
            draft, problems, tin, tout = dati.draft(eng.dan, qs, fx, cands, _profile(eng), bool(eng.x["ql"].get("own")))
            eng._spend("S5", "heavy", tin, tout)
        else:
            problems = ["没有读到任何可用的事实，没有写回答"]
        _tick(eng)
        sha = eng.put("ql:draft", {"v": 1, "doc": draft, "problems": problems})
        eng._mark("ql:draft", "S3", "done", output=sha, summary=f"答题稿：{len(dati.items_of(draft))} 条待核对")
    if eng._done("ql:answer"):
        return None
    stored = eng.get("ql:draft")
    draft, problems = stored["doc"], list(stored["problems"])
    eng._mark("ql:answer", "S3", "doing")
    items = [{**it, "verdict": "unverified", "note": ""} for it in dati.items_of(draft)]
    snaps = _snaps(eng)
    stops: list[str] = []
    lines = lim.budget_lines
    # 回退开关开着：核对的调用线是整条线减去留给后面提炼与归位的次数，再减去核对之后那一次审读。
    # 账上：核对、改写、审读都不许动给归位留的那一份钱。两样都是：后面的份额，前面的步骤借不走。
    verify_cap = lim.call_cap - lim.tail_calls - 1
    if lines:
        kept_back = f"调用次数接近上限（给后面的提炼与归位留了 {lim.tail_calls} 次）"
        spent_out = "归位这一步的预算份额用完"
    else:
        kept_back = spent_out = f"答题能用的预算用完（给后面的归位留了约 {lim.tail_calls} 次调用的钱）"

    def check(b: list[dict[str, Any]], tag: str) -> Callable[[], tuple[dict[str, Any], int, int]]:
        return lambda: dati.verify(eng.dan, b, fx, snaps, tag, eng.cfg.nonce)

    def run_round(todo: list[dict[str, Any]], tag: str) -> None:
        batches = [todo[i : i + dati.VERIFY_BATCH] for i in range(0, len(todo), dati.VERIFY_BATCH)]
        k = 0
        while k < len(batches):
            if lim.wall_lines and _elapsed(eng) >= lim.verify_stop_s:
                stops.append("到了核对的时间线")
                return
            room = verify_cap - calls_made(eng) if lines else eng.cfg.parallel
            if room <= 0:
                stops.append(kept_back)
                return
            if left() <= 0:
                stops.append(spent_out)
                return
            wave = batches[k : k + max(1, min(eng.cfg.parallel, room))]
            jobs = [_spared(check(b, f"{tag}:{j}")) for j, b in enumerate(wave, k)]
            refused = False
            with eng.charging("S5", floor=keep):
                results = par(jobs, eng.cfg.parallel)
            for b, res in zip(wave, results, strict=True):
                if res is None:
                    refused = True
                    continue
                got, tin, tout = res
                eng._spend("S5", "mid", tin, tout)
                for it in b:
                    if it["n"] in got:
                        it["verdict"], it["note"] = got[it["n"]]["verdict"], got[it["n"]]["note"]
            if refused:
                _settle_spared(eng)
                stops.append(spent_out)
                return
            k += len(wave)

    run_round(items, "r1")
    partial = [it for it in items if it["verdict"] == "partial"]
    if partial and not stops and (calls_made(eng) < verify_cap or not lines) and left() > 0:
        with eng.charging("S5", floor=keep):
            out = _spared(lambda: dati.fix(eng.dan, partial, fx))()
        if out is None:
            _settle_spared(eng)
            stops.append(spent_out)
        else:
            fixed, tin, tout = out
            eng._spend("S5", "heavy", tin, tout)
            redo = []
            for it in partial:
                if it["n"] in fixed and fixed[it["n"]] != it["text"]:
                    it["text"], it["rewritten"] = fixed[it["n"]], True
                    it["verdict"], it["was"] = "unverified", it["note"]  # 改写过的文字还没核过：先按未核对算
                    redo.append(it)
            run_round(redo, "r2")
    # 每个子问答到哪一层：交给一个隔离的调用判（它只看问题、留下的结论、拿不准的、没读到定义的名字）
    sid = _main_snapshot(eng)
    fr, _ = _frontier(eng, wenti.Index.build(eng._snaps[sid], eng._surveys[sid]), eng.get("ql:plan"))
    report = fr.chase_report()
    chase = {q["id"]: sorted(n for n, v in fr.chase.items() if q["id"] in v and fr.where(n)) for q in qs}
    sites = {n: [list(x) for x in fr.ix.sites(n)] for ns in chase.values() for n in ns}
    unread = {
        qid: list(dict.fromkeys([*row["followed"]["unread"], *row["picked"]["unread"]])) for qid, row in report.items()
    }
    depth: dict[str, dict[str, str]] = {}
    if lines and calls_made(eng) >= lim.call_cap - lim.tail_calls:
        stops.append(kept_back)
    elif left() <= 0:
        stops.append(spent_out)
    else:
        with eng.charging("S5", floor=keep):
            judged = _spared(
                lambda: dati.judge_depth(eng.dan, qs, items, draft.get("unsure", []), unread, eng.cfg.nonce)
            )()
        if judged is None:
            _settle_spared(eng)
            stops.append(spent_out)
        else:
            depth, tin, tout = judged
            eng._spend("S5", "mid", tin, tout)
    _tick(eng)
    ans = {
        "v": 2,
        "items": items,
        "not_recommended": draft.get("not_recommended", []),
        "unsure": draft.get("unsure", []),
        "problems": problems,
        "stops": sorted(set(stops)),
    }
    st = dati.stats(ans, fx, chase, sites, depth)
    st["chase"] = report
    eng.put("ql:stats", st)
    sha = eng.put("ql:answer", ans)
    eng._mark(
        "ql:answer",
        "S3",
        "done",
        output=sha,
        summary=f"核对 {st['items']} 条：支持 {st['supported']}，未核对 {st['unverified']}",
    )
    export(eng)
    return None


def _unread(eng: Engine) -> dict[str, Any]:
    plan, rd = eng.get("ql:plan") or {}, eng.get("ql:read") or {}
    ans = eng.get("ql:answer") or {}
    qs = {q["id"]: q["text"] for q in questions(eng)}
    notes = [
        f"{qid}（{qs.get(qid, '')}）：检索词在对方仓库一个文件都没命中，这一问没有读到东西"
        for qid in plan.get("zero", [])
    ]
    if plan.get("pick_failed"):
        notes.append(
            f"对方仓库：挑词没有成功（{PICK_FAILED.get(plan['pick_failed'], plan['pick_failed'])}），只按检索词排"
        )
    own_plan = eng.get("ql:own") or {}
    if own_plan.get("pick_failed"):
        why = PICK_FAILED.get(own_plan["pick_failed"], own_plan["pick_failed"])
        notes.append(f"我们自己的实现：挑词没有成功（{why}），只按检索词排")
    st = eng.get("ql:stats") or {}
    for qid, row in (st.get("chase") or {}).items():
        fo = row.get("followed") or {}
        if fo.get("defined") and fo.get("read", 0) * 2 < fo["defined"]:
            names = "、".join(f"`{n}`" for n in fo.get("unread", []))
            notes.append(
                f"{qid}（{qs.get(qid, '')}）：读原文时说值得追的名字里，定义只读到 {fo['read']}/{fo['defined']}，"
                f"没读到的：{names}"
            )
    if not eng.x["ql"].get("own"):
        notes.append("没有读我们自己的实现（这道题没有带我们仓库的归档），「我们现在怎么做」只对照了能力清单")
    notes += [f"`{w}` 读了但没有读成（输出几次都不合形状）" for w in rd.get("failed", [])]
    if rd.get("truncated"):
        notes.append(f"阅读时有 {rd['truncated']} 次输出被上限截断后重读")
    notes += [f"答题稿里有条目没过检查，已拿掉：{p}"[:300] for p in ans.get("problems", [])[:6]]
    notes += [f"核对提前停下：{s}" for s in ans.get("stops", [])]
    theirs, ours = rd.get("theirs", {}), rd.get("ours", {})
    line = (
        f"对方仓库 {theirs.get('files', 0)} 个文件、{theirs.get('parts', 0)} 部分、{theirs.get('lines', 0)} 行"
        f"（同一个文件最多 {rd.get('most_parts_one_file', 0)} 部分）；"
        f"我们自己的实现 {ours.get('parts', 0)} 部分；细事实 {rd.get('facts', 0)} 条；停止原因：{rd.get('stop', '')}。"
    )
    return {"notes": notes, "queued": rd.get("queued", []), "read_line": line, "calls_line": calls_line(eng)}


def calls_line(eng: Engine) -> str:
    m, lim = eng._meter, eng.cfg.limits
    if lim.budget_lines:
        return (
            f"真做成的模型调用 {m.made} 次（上限 {lim.call_cap}，只数这一样）；"
            f"失败后重试的 {m.failed} 次，取自上次记录、没有再发的 {m.replayed} 次，这两样不计入上限。"
        )
    led = eng._ledger
    return (
        f"预算账上花了 {led.spent()}，上限 {int(eng.x['budget_usd_milli'])}（千分之一美元；预算只看这本账）；"
        f"真做成的模型调用 {m.made} 次，失败后重试的 {m.failed} 次，取自上次记录、没有再发的 {m.replayed} 次，"
        "调用次数只是读数。"
    )


def section(eng: Engine) -> str:
    """报告里「回答」这一节（没有按题读就是空串）。"""
    qs = questions(eng)
    ans = eng.get("ql:answer")
    if not qs or ans is None:
        return ""
    return dati.render(qs, ans, facts(eng), _unread(eng), eng.get("ql:stats"))


def registered_notes(doc: Mapping[str, Any]) -> list[str]:
    """与已登记的做法重复的候选：只在旁边注一句，不剔除。"""
    rows = [
        f"- {c['id']}（{c['title']}）：已有登记 {c['dedupe']['bang']}" for c in doc["candidates"] if c.get("dedupe")
    ]
    return ["**与已登记的做法重复的（只标注，不因此剔除）**：", *rows] if rows else []


def export(eng: Engine) -> None:
    """`ql.json`：走哪条路与各项读数的汇总，随工作区导出。过线标准的几样直接读它。"""
    q = eng.x.get("ql") or {}
    doc: dict[str, Any] = {
        "v": 2,
        "route": "question_led" if q.get("questions") else "general",
        "route_line": route_line(eng),
        "questions": q.get("questions", []),
    }
    if q.get("off"):  # 题面点名了、却没有按题读：点名的子问与原因
        doc.update({"asked": q.get("asked", []), "off": q["off"]})
    if q.get("questions"):
        _tick(eng)
        st = eng.get("ql:stats") or {}
        doc.update(
            {
                "own": q.get("own"),
                "pick_failed": {
                    k: v
                    for k, v in (
                        ("theirs", (eng.get("ql:plan") or {}).get("pick_failed")),
                        ("ours", (eng.get("ql:own") or {}).get("pick_failed")),
                    )
                    if v
                },
                "read": {k: v for k, v in (eng.get("ql:read") or {}).items() if k != "queued"},
                "stats": st,
                # 调用次数分三样记：线只看真做成的；失败后重试的、取自上次记录没有再发的单列
                "calls": calls_made(eng),
                "calls_failed": int(eng._meter.failed),
                "calls_replayed": int(eng._meter.replayed),
                "tokens": tokens_spent(eng),
                "elapsed_s": q.get("elapsed_s"),
                "limits": {
                    "token_cap": eng.cfg.limits.token_cap,
                    "call_cap": eng.cfg.limits.call_cap,
                    "tail_calls": eng.cfg.limits.tail_calls,
                    "parts_per_file": eng.cfg.limits.parts_per_file,
                    # 墙钟进引擎的两样照实记（15 第 8.3 节）：回退开关开没开、看门狗的总时限（没设记 None）
                    "wall_lines": eng.cfg.limits.wall_lines,
                    "run_limit_s": eng.cfg.limits.run_limit_s,
                    # 预算的回退开关（15 第 10.2 节）：开了回到原来的三条线，账只记读数
                    "budget_lines": eng.cfg.limits.budget_lines,
                },
                # 预算账的读数（K2b-1）：上限、已花、各用途的份额与已花、被拒的几次、估低了的几次
                "ledger": eng._ledger.summary(),
                # 引擎自己数得出的几样。all_answered 只数条数；answered_mechanism 按 cz 2026-11-26 定的判法：
                # 每问最后的层次（审读为主，引到定义的结论少于 2 条时降一档）都是「答到了做法本身」才算真。
                "pass": {
                    "all_answered": bool(st)
                    and all(st.get("answered", {}).get(x["id"], 0) > 0 for x in q["questions"]),
                    "answered_mechanism": bool(st)
                    and all(
                        (st.get("depth", {}).get(x["id"]) or {}).get("level") == "mechanism" for x in q["questions"]
                    ),
                    "has_recommendation": int(st.get("recommendations", 0)) > 0,
                    "unverified_within_20pct": float(st.get("unverified_share", 1.0)) <= 0.2,
                },
            }
        )
    tmp = eng.ws / ".ql.json.tmp"
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    tmp.replace(eng.ws / "ql.json")
