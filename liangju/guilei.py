"""归类器：发现记录由系统机械地归类与去重（现行设计 7.3、13.6）。没有人在环节里，版本固定，可以重放。

类别登记簿里每个类别只有三样：编号、代表句、至多三条例句。类别没有名字。

**运行类的发现不走模型。** 来源是运行状态的发现，那句话是按模板拼出来的（`mangpan.RUN_INCOMPLETE` 后面接状态，
或 `mangpan.RUN_OVER_CAP`），类别可以枚举：按「来源加状态」直接成类，一种状态一类。它们不是回答里的机制。

**其余的发现，一批之内归类不依赖先来后到。** 三件事，都在 `settle` 一个函数里：

1. 只判一对。唯一的一种模型调用是判两句话说的是不是同一个问题（`verdicts`）。两句话按哈希排好再送，所以同一对
   无论谁先到，送去的文字逐字相同；判读先各写一句「要修掉的是什么」，再下结论。结论按这一对记进登记簿，之后
   不问第二遍。
2. 一批一起问。这一批里的新句子两两各判一次；每一句再与每个已有类别的代表句、例句各判一次。运行状态的类别可以
   枚举，登记簿里还没有的状态也拿模板句来比。这些调用并行地发（`WORKERS` 路）。
3. 按判的结果连成类。每句话有一个圈子（它自己，加上被判成同一个问题的句子）。两句新句子连成线，要这一对被判成
   同一个问题，并且两个圈子里共同的句子超过合起来的三分之一（`SHARED`）；新句子连到已有类别，要它与那个类别的
   代表句、例句判成同一个问题的占到一半（`HALF`）。线从强到弱接，并列按哈希取；会把两个已有类别接到一起的线
   跳过。接成一片的是一类，新类别的代表句与例句按哈希的顺序取。这一步是判的结果的确定函数，不看句子的先后。

逐字相同的两句话直接归到一起，不问。

**跨批仍有先后的影响。** 已有类别只拿代表句与例句出来比，两个已有类别之间不并，所以同样的句子分几批归与一批
归完可以不同。`evaluate` 另报一个读数（不进门）：把换题重现集按几种固定的分法分成三批归，用的是基准那一遍判过的
对（不另问模型），与一批归完的划分比，取几种分法里最低的一致率。

人可以读登记簿，可以给类别加 `label`（只用于显示，这里不读它，也不进计数）；不能手改某一条的归属。要合要拆，只能改
归类器的版本（提示词、做法、例句条数、换题重现集），然后全部记录按新版本重算：换一个新的登记簿文件，把历次批次按
顺序给上。

启用之前先在换题重现集上测（`evaluate`），四项都合格才启用：同机制的对落进同一类、不同机制的对不落进同一类、
打乱顺序后的一致率（只数至少有一遍被放进同一类的对，打乱三次取最低的一次），三个比例都不低于合格线（90%，P3）；
同样的输入算两遍划分相同。每一遍都从空登记簿起、重新问模型，不借前一遍判过的对。测试记录里带模型名、模型版本
与归类器的版本；没有这个模型、这个版本的合格记录，`classify` 拒绝启动。换题重现集里按模板写的运行状态句与真
记录里一样不走模型，同组里用自己的话讲同一种状态的句子照常由模型判。每批另混入两条已知答案的金丝雀（一条已有
类别的换述、一条确实全新的），判错则这一批的曲线点不作数；新句在登记簿里已经有同类时单独报「测不了增类」，
不算判错。

登记簿留在跑的那台机器上（里面有发现的那句话）。写进批次目录的 `classes.json` 只有类别编号与计数，汇总从它取数。

    python -m liangju.guilei version
    python -m liangju.guilei evaluate --model model.json --out <目录>/guilei_eval.json
    python -m liangju.guilei classify --batch <批次目录> [--batch …] --registry <登记簿文件> --model model.json \\
        --eval <目录>/guilei_eval.json
"""

from __future__ import annotations

import argparse
import copy
import itertools
import json
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from liangju import jiage, mangpan, tici
from liangju.common import Refused, read_json, read_jsonl, sha, write_json
from liangju.jiage import Pricing
from liangju.model import CAPPED, Client, HttpClient, JudgeModel, Ledger, ModelError, Turn, record_fits

HERE = Path(__file__).resolve().parent
LINE = 0.90  # 合格线（P3）：换题重现集上两项比例与顺序稳定的一致率的下限
EXAMPLES = 3  # 每个类别至多留这么多条例句
SHUFFLES = 3  # 顺序稳定：打乱几次
SPLITS = 3  # 跨批的读数：几种固定的分法（不进门，也不进版本）
BATCHES = 3  # 每种分法分成几批
METHOD = "pairwise-circles-1"  # 做法：逐对判、一批一起归。换做法（含下面两个比例）是另一个版本
HALF = 0.5  # 与一个已有类别的代表句和例句逐条判，同一个问题的占到这个比例才连得上这一类
SHARED = 1 / 3  # 两句话的圈子里共同的句子要超过合起来的这个比例，才连成线
WORKERS = 8  # 一句话与各个类别的代表句各判一次，这些调用并行几路
RETRIES = 3  # 端点调不通时一对再试几次（之间等 PAUSE、2×PAUSE……秒）
PAUSE = 2.0
STAGE = "guilei"
RUN = "run"  # 发现记录里运行类的来源


def prompt() -> str:
    return (HERE / "prompts" / "guilei.md").read_text(encoding="utf-8")


def test_set() -> dict[str, Any]:
    doc = read_json(HERE / "guilei_set.json")
    return {"groups": doc["groups"], "canary": doc["canary"]}


def version() -> dict[str, Any]:
    """归类器的版本：提示词、做法、每类例句条数、换题重现集与金丝雀。任何一样变了都是另一个版本，全部记录要重算。"""
    return {
        "prompt": sha(prompt().encode("utf-8")),
        "method": [METHOD, HALF, round(SHARED, 4)],
        "examples": EXAMPLES,
        "shuffles": SHUFFLES,
        "set": sha(test_set()),
    }


def version_id() -> str:
    return sha(version())[:16]


class ClassifyFailed(Exception):
    """归类器自己没做成（端点调不通）。这一次作废：没问的不再问。"""


class Stopped(Exception):
    """别处已经作废了，这一对不再问。"""


def tidy(text: Any) -> str:
    return " ".join(str(text or "").split())


def new_registry(cfg: JudgeModel) -> dict[str, Any]:
    return {
        "v": 2,
        "classifier": version(),
        "model": cfg.name,
        "model_version": cfg.version,
        "model_max_tokens": cfg.max_tokens,  # 开这本登记簿时登记的输出上限：只记下来
        "classes": [],
        "texts": {},  # 那句话 → 类别编号
        "pairs": {},  # 判过的对（两句话排好之后的哈希）→ 是不是同一个问题
        "assigned": {},  # 记录哈希 → 归属与定位
        "unsentenced": 0,  # 没有写那句话的发现：没法归类，单独计数
        "questions": [],  # 累计跑过的新题（题集代号/题号）
        "batches": [],
    }


# ---------------------------------------------------------------- 判一对


def _ordered(a: str, b: str) -> tuple[str, str]:
    """两句话按哈希排好：同一对无论谁先到，送去的文字逐字相同。"""
    first, second = sorted((a, b), key=lambda t: sha(t.encode("utf-8")))
    return first, second


def pair_key(a: str, b: str) -> str:
    return sha("\n".join(_ordered(a, b)).encode("utf-8"))


# 模型的输出不合规的几种，各是各的记录。到输出上限的单列：那是登记的上限不够，不是模型答的形状不对。
INVALID = {
    "no_object": "没有对象",
    "bad_shape": "形状不对",
    "same_not_bool": "same 不是 true 或 false",
    "max_tokens": "到输出上限",
}


def read_answer(turn: Turn) -> tuple[bool | None, str, str]:
    """读一次作答。回（结论，不合规的是哪一种，重问时讲给模型的那句毛病）；合规时后两样是空的。

    合规只看输出本身：里面有一个 JSON 对象，`same` 是 true 或 false。不合规而停止原因是到输出上限的，记成到输出
    上限，不再细分（被截断的输出长成什么样说明不了什么）。"""
    m = re.search(r"\{.*\}", turn.text, re.S)
    kind = "no_object"
    try:
        got = json.loads(m.group(0))["same"] if m else "没有 JSON 对象"
    except (ValueError, KeyError, TypeError):
        got, kind = "不是要求的 JSON 对象", "bad_shape"
    if isinstance(got, bool):
        return got, "", ""
    if m and kind == "no_object":
        kind = "same_not_bool"
    return None, CAPPED if turn.stop == CAPPED else kind, str(got)


def _judge(a: str, b: str, client: Client, ledger: Ledger, halt: threading.Event | None = None) -> bool | list[str]:
    """判一对的那一次模型调用。输出不合规再问一次；端点调不通重试几次（端点的客户端自己重试过的不再重试）。

    回结论；两次都不合规时回这两次各是哪一种（这一对「没判成」），不抛错：一对没判成不让整套作废。
    端点调不通才抛 `ClassifyFailed`。`halt` 已经被别处置位（那边作废了）就不再发调用。

    每一次作答当场记进流水：这一对的键、第几次作答、不合规的话是哪一种；不合规的输出原文另外留下
    （`Ledger.reject`）。所以哪一次、哪一类，事后都查得到，两次都不合规而停下来的那一对也一样。"""
    first, second = _ordered(a, b)
    key = pair_key(a, b)
    user = f"【甲】\n{first}\n\n【乙】\n{second}"
    kinds: list[str] = []
    err = ""
    for nth in (1, 2):
        for attempt in range(RETRIES + 1):
            if halt is not None and halt.is_set():
                raise Stopped
            try:
                turn = client.chat(prompt(), [{"role": "user", "text": user + err}])
                break
            except ModelError as e:
                if attempt == RETRIES or e.final:
                    if halt is not None:
                        halt.set()
                    raise ClassifyFailed(f"{e}（这一对在流水里记作 {key[:20]}）") from None
                time.sleep(PAUSE * (attempt + 1))
        same, kind, got = read_answer(turn)
        ledger.add(STAGE, key[:20], turn, attempt=nth, **({"invalid": kind} if kind else {}))
        if same is not None:
            return same
        ledger.reject(STAGE, key[:20], turn.text, attempt=nth, invalid=kind, stop=turn.stop)
        kinds.append(kind)
        err = (
            f"\n\n（上一次的输出不合要求：{got}。只输出一个 JSON 对象，"
            '形如 {"fix_a": "…", "fix_b": "…", "same": true}，same 只取 true 或 false。）'
        )
    return kinds


def undecided_text(key: str, kinds: list[str]) -> str:
    """一对没判成怎么说：两次各是哪一种，与这一对在流水里的键。"""
    said = "、".join(f"第 {n} 次{' ' * INVALID[k][:1].isascii()}{INVALID[k]}" for n, k in enumerate(kinds, 1))
    return f"两次都没有给出合规的输出（{said}；这一对在流水里记作 {key[:20]}）"


def invalid_counts(rows: list[dict[str, Any]]) -> dict[str, int]:
    """流水里不合规的输出，按哪一种各数一数（四种都列，没有的是 0）。"""
    return {k: sum(1 for r in rows if r.get("invalid") == k) for k in INVALID}


def verdicts(reg: dict[str, Any], text: str, others: list[str], client: Client, ledger: Ledger) -> list[bool]:
    """一句话与另外几句各是不是同一个问题。判过的对从登记簿里取；没判过的并行地问，问完记进登记簿。

    两次都不合规的那一对记成「没判成」（`reg["undecided"]`：这一对的键 → 两次各是哪一种），连类时当作不是同一个
    问题，这本登记簿里不再问它；别的对照常问完。端点调不通是另一回事：整个作废，排着队还没发出去的调用不再发。"""
    known: dict[str, bool] = reg["pairs"]
    lost: dict[str, list[str]] = reg.setdefault("undecided", {})
    todo = list(dict.fromkeys(o for o in others if o != text and pair_key(text, o) not in known))
    todo = [o for o in todo if pair_key(text, o) not in lost]
    halt = threading.Event()
    if WORKERS > 1 and len(todo) > 1:
        with ThreadPoolExecutor(max_workers=WORKERS) as pool:
            futures = [pool.submit(_judge, text, o, client, ledger, halt) for o in todo]
            failed = next((f.exception() for f in futures if isinstance(f.exception(), ClassifyFailed)), None)
            if failed is not None:
                raise failed
            got = [f.result() for f in futures]
    else:
        got = [_judge(text, o, client, ledger, halt) for o in todo]
    for o, same in zip(todo, got, strict=True):
        if isinstance(same, bool):
            known[pair_key(text, o)] = same
        else:
            lost[pair_key(text, o)] = same
    return [o == text or known.get(pair_key(text, o), False) for o in others]


# ---------------------------------------------------------------- 一批一起归


def run_templates() -> dict[str, str]:
    """运行类发现的全部模板句：状态 → 那句话。类别可以枚举，所以登记簿里还没有的状态也摆得出代表句。"""
    states = [s for s in tici.STATUSES if s != "finished"]
    return {**{s: mangpan.RUN_INCOMPLETE + s for s in states}, "over_cap": mangpan.RUN_OVER_CAP}


def _open(reg: dict[str, Any], text: str, run: str | None = None) -> int:
    cid = len(reg["classes"]) + 1
    reg["classes"].append({"id": cid, "rep": text, "examples": [], **({"run": run} if run else {})})
    reg["texts"][text] = cid
    return cid


def _join(reg: dict[str, Any], text: str, cid: int) -> None:
    c = reg["classes"][cid - 1]
    if len(c["examples"]) < EXAMPLES and text != c["rep"]:
        c["examples"].append(text)
    reg["texts"][text] = cid


def _h(text: str) -> str:
    return sha(text.encode("utf-8"))


def settle(reg: dict[str, Any], texts: list[str], client: Client, ledger: Ledger) -> None:
    """把一批还没归过的句子一起归进登记簿。结果只由「哪些对被判成同一个问题」决定，与句子给进来的先后无关。

    先问。这一批里的句子两两各判一次；每一句再与每个已有类别的代表句、例句各判一次（运行状态的类别可以枚举，
    登记簿里还没有的状态也拿模板句来比）。问的先后照句子给进来的先后，判的结果按对记下。

    再连。每句话有一个「圈子」：它自己，加上被判成与它是同一个问题的那些句子（已有类别的代表句与例句也算，
    同一类的彼此在圈子里）。两句新句子之间连一条线，要这一对被判成同一个问题，并且两个圈子里共同的句子超过
    合起来的三分之一（`SHARED`）：一次犹豫（两组近邻里某一对被判成了同一个问题）圈子对不上，连不成线。新句子与
    已有类别的句子之间连线，要这一对被判成同一个问题，并且这句话与那个类别的代表句、例句判成同一个问题的占到
    一半（`HALF`）。

    然后按线的强弱（圈子重合的比例）从强到弱一条一条接起来，并列时按句子的哈希取，不看先后；会把两个已有类别
    接到一起的线跳过。接成一片的是一类：里面有已有类别的，新句子记到那个类别名下；没有的开一个新类别，代表句与
    例句按哈希的顺序取。"""
    fresh = sorted({t for t in texts if t not in reg["texts"]}, key=_h)
    if not fresh:
        return
    order = [t for t in dict.fromkeys(texts) if t not in reg["texts"]]  # 问的先后照给进来的先后
    have = {c.get("run") for c in reg["classes"]}
    spare = [(state, rep) for state, rep in run_templates().items() if state not in have]
    olds: list[dict[str, Any]] = [
        *({"id": c["id"], "members": [c["rep"], *c["examples"]]} for c in reg["classes"]),
        *({"id": None, "run": st, "members": [rep]} for st, rep in spare),
    ]
    home = {m: o for o in olds for m in o["members"]}  # 已有类别的句子 → 它的类别
    shown = list(home)
    for i, t in enumerate(order):
        verdicts(reg, t, [*shown, *order[:i]], client, ledger)
    known: dict[str, bool] = reg["pairs"]

    def same(a: str, b: str) -> bool:
        if a in home and b in home:
            return home[a] is home[b]  # 已有类别的句子之间不问：同一类的算同一个问题，不同类的不算
        return a == b or known.get(pair_key(a, b), False)  # 没判成的对当作不是同一个问题

    nodes = [*fresh, *shown]
    circle = {t: {u for u in nodes if same(t, u)} for t in nodes}

    def overlap(a: str, b: str) -> tuple[int, int]:
        return len(circle[a] & circle[b]), len(circle[a] | circle[b])

    def backed(t: str, o: dict[str, Any]) -> bool:
        return sum(same(t, m) for m in o["members"]) / len(o["members"]) >= HALF

    lines = []
    for i, a in enumerate(fresh):
        for b in (*fresh[i + 1 :], *shown):
            common, union = overlap(a, b)
            if same(a, b) and (backed(a, home[b]) if b in home else common > SHARED * union):
                lines.append((-common / union, _h(a), _h(b), a, b))
    root = {t: t for t in nodes}
    for o in olds:
        for m in o["members"][1:]:
            root[m] = o["members"][0]
    anchored = {o["members"][0]: o for o in olds}  # 一片的根 → 它里面的已有类别

    def top(t: str) -> str:
        while root[t] != t:
            t = root[t]
        return t

    for *_, a, b in sorted(lines):
        x, y = top(a), top(b)
        if x == y or (x in anchored and y in anchored):
            continue
        if y in anchored:
            x, y = y, x
        root[y] = x
    pieces: dict[str, list[str]] = {}
    for t in fresh:
        pieces.setdefault(top(t), []).append(t)
    for key in sorted(pieces, key=lambda k: _h(pieces[k][0])):
        members = pieces[key]  # 已按哈希排好
        o = anchored.get(key)
        if o is None:
            cid = _open(reg, members[0])
            members = members[1:]
        else:
            if o["id"] is None:
                o["id"] = _open(reg, o["members"][0], o["run"])
            cid = o["id"]
        for t in members:
            _join(reg, t, cid)


def assign(reg: dict[str, Any], text: str, client: Client, ledger: Ledger, source: str = "") -> tuple[int, bool]:
    """把一句话归进登记簿。回 (类别编号, 这一下是不是开了新类别)。

    来源是运行状态的（`source == RUN`）不问模型：按状态直接成类。那句话认不出是哪种状态时（旧记录里状态词被
    遮过名），照样不问模型，逐字相同的归一类。其余的走 `settle`（一句也是一批）。"""
    before = len(reg["classes"])
    if source == RUN:
        state = mangpan.run_state(text) or f"text:{text}"
        for c in reg["classes"]:
            if c.get("run") == state:
                reg["texts"][text] = c["id"]
                return c["id"], False
        return _open(reg, text, state), True
    settle(reg, [text], client, ledger)
    return reg["texts"][text], len(reg["classes"]) > before


def partition(texts: list[str], client: Client, ledger: Ledger) -> list[int]:
    """从空登记簿起把一批句子归类。回每句话的类别编号。按模板写的运行状态句与真记录里一样不走模型。"""
    got = in_batches([texts], {}, client, ledger)
    return [got[t] for t in texts]


def in_batches(
    batches: list[list[str]],
    pairs: dict[str, bool],
    client: Client,
    ledger: Ledger,
    undecided: dict[str, list[str]] | None = None,
) -> dict[str, int]:
    """同样的句子分几批、一批接一批地归进同一本登记簿（正式路径就是这样分批的）。回 那句话 → 类别编号。
    没判成的对记进 `undecided`（这一对的键 → 两次各是哪一种）。"""
    reg: dict[str, Any] = {"classes": [], "texts": {}, "pairs": pairs}
    reg["undecided"] = {} if undecided is None else undecided
    for batch in batches:
        for t in batch:
            if mangpan.run_state(t) is not None:
                assign(reg, t, client, ledger, RUN)
        settle(reg, batch, client, ledger)
    return dict(reg["texts"])


# ---------------------------------------------------------------- 换题重现集上的四项


def _together(part: list[int]) -> set[tuple[int, int]]:
    return {(i, j) for i, j in itertools.combinations(range(len(part)), 2) if part[i] == part[j]}


def evaluate(client: Client, ledger: Ledger) -> dict[str, Any]:
    """换题重现集上的前三项。

    顺序稳定怎么算：把处理顺序打乱 `SHUFFLES` 次（每次的顺序由句子的哈希定，固定），各自从空登记簿重算。一致率只数
    「至少有一遍被放进同一类」的对：两遍都同类的对数，除以至少一遍同类的对数。两遍都不同类的对不算进去，它们占
    绝大多数、本来就会一致，算进去会把一致率垫高。几次打乱里最低的那一次不低于合格线才算合格。

    **一对没判成不让整套作废。** 某一对两次都没给出合规的输出，记成「没判成」（哪一遍、哪一对、两次各是哪一种），
    这一遍里把它当作不是同一个问题，测试接着做完、记录留下；最后只要有没判成的对就不合格。

    **已经判定不合格就不再问。** 某一项已经掉到合格线以下（基准那一遍的两个比例、两遍划分不同、某一次打乱的
    一致率），结局已定，后面的几遍不再跑，记录里写明停在哪里（`stopped_early`），没跑的读数是 None。"""
    items = sorted(
        ((g["id"], tidy(s)) for g in test_set()["groups"] for s in g["sentences"]), key=lambda x: sha(x[1].encode())
    )
    texts = [t for _, t in items]
    start = len(ledger.rows)
    lost: list[dict[str, Any]] = []  # 没判成的对

    def one_pass(name: str, order: list[str], pairs: dict[str, bool], und: dict[str, list[str]]) -> list[int]:
        got = in_batches([order], pairs, client, ledger, und)
        lost.extend({"pass": name, "pair": k[:20], "kinds": v} for k, v in sorted(und.items()))
        return [got[t] for t in order]

    judged: dict[str, bool] = {}  # 基准那一遍判过的对：跨批的读数用它，不另问模型
    base_lost: dict[str, list[str]] = {}
    base = one_pass("base", texts, judged, base_lost)
    pairs = list(itertools.combinations(range(len(texts)), 2))
    truth = {(i, j) for i, j in pairs if items[i][0] == items[j][0]}
    first = _together(base)
    same_ok, diff_ok = len(truth & first), len(pairs) - len(truth) - len(first - truth)
    rates = {"same": same_ok / len(truth), "different": diff_ok / (len(pairs) - len(truth))}
    stopped: str | None = None
    if min(rates.values()) < LINE:
        stopped = "基准那一遍的两个比例里有不到合格线的：后面的几遍没有跑"
    repeat: bool | None = None
    if stopped is None:
        repeat = base == one_pass("repeat", texts, {}, {})  # 重复稳定：同样的输入算两遍
        if not repeat:
            stopped = "两遍划分不同：打乱顺序的几遍没有跑"
    shuffles: list[dict[str, Any]] = []
    for k in range(SHUFFLES):
        if stopped is not None:
            break
        order = sorted(range(len(texts)), key=lambda i, k=k: sha(f"shuffle{k}|{texts[i]}".encode()))
        moved = one_pass(f"shuffle{k}", [texts[i] for i in order], {}, {})
        back = [0] * len(texts)
        for pos, i in enumerate(order):
            back[i] = moved[pos]
        other = _together(back)
        either = first | other
        shuffles.append(
            {
                "both": len(first & other),
                "either": len(either),
                "agreement": round(len(first & other) / len(either), 4) if either else 1.0,
                "same_rate": round(len(truth & other) / len(truth), 4),  # 读数：这个顺序下同机制的对落进同一类的比例
                "classes": len(set(back)),
            }
        )
        if shuffles[-1]["agreement"] < LINE and k + 1 < SHUFFLES:
            stopped = f"第 {k + 1} 次打乱的一致率不到合格线：剩下的 {SHUFFLES - k - 1} 次没有跑"
    worst = min((x["agreement"] for x in shuffles), default=None)
    splits = []
    for k in range(SPLITS):  # 同样的判法分三批归，与一批归完的划分比（不进门，不另问模型）
        batches: list[list[str]] = [[] for _ in range(BATCHES)]
        for t in texts:
            batches[int(sha(f"batch{k}|{t}".encode())[:8], 16) % BATCHES].append(t)
        got = in_batches(batches, dict(judged), client, ledger, dict(base_lost))
        other = _together([got[t] for t in texts])
        either = first | other
        splits.append(
            {
                "sizes": [len(b) for b in batches],
                "both": len(first & other),
                "either": len(either),
                "agreement": round(len(first & other) / len(either), 4) if either else 1.0,
                "classes": len(set(got.values())),
            }
        )
    complete = len(shuffles) == SHUFFLES and repeat is True
    return {
        "v": 3,
        "classifier": version(),
        "classifier_id": version_id(),
        "line": LINE,
        "sentences": len(texts),
        "pairs": {"same": [same_ok, len(truth)], "different": [diff_ok, len(pairs) - len(truth)]},
        "split_error": round(1 - rates["same"], 4),  # 拆多了：同机制的对没落进同一类
        "merged_error": round(1 - rates["different"], 4),  # 并多了：不同机制的对落进了同一类
        "order_agreement": worst,  # 几次打乱里最低的一次；只数至少有一遍同类的对；一次都没跑是 None
        "shuffles": shuffles,
        "repeat_identical": repeat,
        # 跨批的读数，不进门：分三批归与一批归完的一致率，几种分法里最低的一次；只数至少有一遍同类的对
        "cross_batch": {
            "agreement": min(x["agreement"] for x in splits),
            "batches": BATCHES,
            "splits": splits,
        },
        "classes": len(set(base)),
        "calls": len(ledger.rows) - start,  # 各遍一共问了模型几次（每一遍都重新问）
        "invalid": invalid_counts(ledger.rows[start:]),  # 其中输出不合规的，按哪一种各几次
        "undecided": lost,  # 没判成的对：哪一遍、哪一对（流水里的键）、两次各是哪一种。有就不合格
        "stopped_early": stopped,  # 已经判定不合格而没有跑完时，停在哪里
        "ok": complete and min(rates.values()) >= LINE and worst is not None and worst >= LINE and not lost,
    }


def canary(reg: dict[str, Any], client: Client, ledger: Ledger) -> dict[str, Any]:
    """两条已知答案的记录，在登记簿的一份拷贝上判：换述不该增类，全新的该增类。登记簿本身不动。

    三种状态。`passed`：换述没有增类，新句增了类。`wrong`：换述被拆开了，或新句被并进了种子那一类（已知它们不是
    同一个机制）。`untestable`：新句落进了登记簿里原来就有的另一个类别，说明这个机制已经在登记簿里出现过，
    「全新」不再成立，这一批测不了增类；这不算判错，要换那一句（一次归类器的版本改动）。"""
    scratch = copy.deepcopy(reg)
    c = {k: tidy(v) for k, v in test_set()["canary"].items()}
    home, _ = assign(scratch, c["seed"], client, ledger)
    para, para_new = assign(scratch, c["paraphrase"], client, ledger)
    where, novel_new = assign(scratch, c["novel"], client, ledger)
    for key, kinds in (scratch.get("undecided") or {}).items():
        reg.setdefault("undecided", {}).setdefault(key, kinds)  # 金丝雀里没判成的对也算这一批的
    kept = para == home and not para_new
    novel = "added" if novel_new else ("merged_with_seed" if where == home else "class_exists")
    state = "wrong" if not kept or novel == "merged_with_seed" else ("passed" if novel == "added" else "untestable")
    return {"paraphrase_kept": kept, "novel": novel, "state": state}


# ---------------------------------------------------------------- 整批


def _gate(cfg: JudgeModel, eval_path: Path, reg: dict[str, Any] | None) -> dict[str, Any]:
    if not eval_path.exists():
        raise Refused(f"没有归类器的测试记录（{eval_path}）：先跑 evaluate，四项都合格才启用")
    ev = read_json(eval_path)
    mine = (ev.get("model"), ev.get("model_version"), ev.get("classifier")) == (cfg.name, cfg.version, version())
    if not (ev.get("ok") and mine):
        raise Refused("归类器的测试记录不是这个模型、这个版本的，或四项没有全部合格：不启用")
    why = record_fits(cfg, ev.get("model_max_tokens"), ev.get("model_temperature"))
    if why:
        raise Refused(f"归类器的测试{why}：不启用")
    if reg is not None:
        same = (reg.get("model"), reg.get("model_version"), reg.get("classifier")) == (
            cfg.name,
            cfg.version,
            version(),
        )
        if not same:
            raise Refused(
                "登记簿是另一个版本的归类器（或另一个模型）做的：不能接着用。换一个新的登记簿文件，"
                "把历次批次按顺序都给上，全部记录按新版本重算"
            )
    return dict(ev)


def _tally(rows: list[dict[str, Any]]) -> dict[str, Any]:
    counts: dict[int, int] = {}
    for r in rows:
        counts[r["class"]] = counts.get(r["class"], 0) + 1
    singles = sum(1 for n in counts.values() if n == 1)
    return {
        "classes": len(counts),
        "singletons": singles,
        "findings": len(rows),
        # 下一次失败属于没见过的类别的概率，约等于只出现过一次的类别数除以发现总数
        "unseen_probability": round(singles / len(rows), 4) if rows else None,
    }


def classify_batch(
    reg: dict[str, Any], batch_dir: Path, client: Client, ledger: Ledger, ev: dict[str, Any]
) -> dict[str, Any]:
    """一个批次的发现记录归进登记簿（改的是传进来的 `reg`）。回写进批次目录的那份只有编号与计数的结果。"""
    batch = read_json(batch_dir / "batch.json")
    bid, code = str(batch.get("id")), str((batch.get("question_set") or {}).get("code"))
    if bid in reg["batches"]:
        raise Refused(f"批次 {bid} 已经归过类：一批只归一次")
    before, start = len(reg["classes"]), len(ledger.rows)
    seen_here: dict[int, dict[str, set[str]]] = {}
    unsentenced = 0
    placed: list[str] = []
    todo: list[tuple[dict[str, Any], str]] = []
    for f in sorted(read_jsonl(batch_dir / "findings.jsonl"), key=lambda r: str(r.get("hash"))):
        if f["hash"] in reg["assigned"]:
            continue
        text = tidy(f.get("text"))
        if not text:
            unsentenced += 1
            continue
        if f.get("source") == RUN:
            assign(reg, text, client, ledger, RUN)
        else:
            placed.append(text)
        todo.append((f, text))
    settle(reg, placed, client, ledger)  # 这一批的句子一起归：结果与它们的先后无关
    for f, text in todo:
        cls, at = reg["texts"][text], f["at"]
        reg["assigned"][f["hash"]] = {
            "class": cls,
            "arm": at["arm"],
            "question": f"{code}/{at['question']}",
            "batch": bid,
        }
        here = seen_here.setdefault(cls, {"questions": set(), "arms": set()})
        here["questions"].add(str(at["question"]))
        here["arms"].add(str(at["arm"]))
    reg["unsentenced"] += unsentenced
    ran = {f"{code}/{a.question}" for a in tici.load_all(batch_dir)}
    reg["questions"] = sorted(set(reg["questions"]) | ran)
    reg["batches"].append(bid)
    check = canary(reg, client, ledger)
    rows = list(reg["assigned"].values())
    arms = sorted({r["arm"] for r in rows})
    return {
        "v": 1,
        "batch": bid,
        "classifier": version_id(),
        "model": [reg["model"], reg["model_version"]],
        "classes": [
            {
                "id": cls,
                "questions": len(here["questions"]),
                "arms": sorted(here["arms"]),
                "new_in_batch": cls > before,
            }
            for cls, here in sorted(seen_here.items())
        ],
        "cumulative": {**_tally(rows), "questions": len(reg["questions"])},
        "per_arm": {a: _tally([r for r in rows if r["arm"] == a]) for a in arms},
        "unsentenced_in_batch": unsentenced,
        "canary": check,
        "curve_point_counts": check["state"] != "wrong",  # 金丝雀判错：这一批的曲线点不作数
        # 这一批里问了模型几次，其中输出不合规而重问的按哪一种各几次（哪一次见流水，原文见流水旁边的 _rejected）
        "calls": len(ledger.rows) - start,
        "invalid_outputs": invalid_counts(ledger.rows[start:]),
        "evaluation": {
            **{k: ev[k] for k in ("split_error", "merged_error", "order_agreement", "repeat_identical")},
            "shuffles": len(ev["shuffles"]),
            # 版本没变的旧测试记录里没有这个读数：照实记成没有读
            "cross_batch_agreement": (ev.get("cross_batch") or {}).get("agreement"),
            "cross_batch_splits": len((ev.get("cross_batch") or {}).get("splits") or []),
        },
    }


def run_evaluate(a: argparse.Namespace, client: Client | None = None) -> int:
    cfg = JudgeModel.load(read_json(Path(a.model)))
    out = Path(a.out)
    client = client or HttpClient(cfg)
    try:
        doc = evaluate(client, Ledger(out.with_name("guilei_eval_calls.jsonl"), Pricing(jiage.load(), cfg.name)))
    except ClassifyFailed as e:
        raise Refused(f"测试作废：端点调不通（{e}）。排着队的调用没有再发；已经问过的在流水里") from None
    made_with = {"model_max_tokens": cfg.max_tokens, "model_temperature": cfg.temperature}
    retried = getattr(client, "network_retries", None)  # 因网络层的错误重试了几次（假模型没有这个数）
    write_json(out, {**doc, "model": cfg.name, "model_version": cfg.version, **made_with, "network_retries": retried})
    print(f"模型 {cfg.name}（{cfg.version}），归类器 {doc['classifier_id']}（{METHOD}），问了模型 {doc['calls']} 次")
    bad = "，".join(f"{INVALID[k]} {n} 次" for k, n in doc["invalid"].items() if n)
    print(f"输出上限 {cfg.max_tokens}；输出不合规而重问的：{bad or '没有'}")
    again = {True: "相同", False: "不同", None: "没有比（没有跑）"}[doc["repeat_identical"]]
    print(
        f"同机制的对落进同一类 {doc['pairs']['same'][0]}/{doc['pairs']['same'][1]}，"
        f"不同机制的对分开 {doc['pairs']['different'][0]}/{doc['pairs']['different'][1]}，"
        f"打乱 {len(doc['shuffles'])} 次里最低的一致率 {doc['order_agreement']}（只数至少有一遍同类的对），"
        f"两遍划分{again}"
    )
    if doc["stopped_early"]:
        print(f"已经判定不合格，没有跑完：{doc['stopped_early']}")
    for u in doc["undecided"]:
        print(f"没判成的对（{u['pass']} 那一遍）：{undecided_text(u['pair'], u['kinds'])}")
    if retried:
        print(f"因网络层的错误重试了 {retried} 次")
    cross = doc["cross_batch"]
    print(
        f"另报（不进门）：分 {cross['batches']} 批归与一批归完的一致率，{len(cross['splits'])} 种分法里最低 "
        f"{cross['agreement']}。批内不看先后，跨批仍有先后的影响"
    )
    print("归类器合格" if doc["ok"] else f"归类器不合格（合格线 {LINE}）：不启用")
    return 0 if doc["ok"] else 1


def run_classify(a: argparse.Namespace, client: Client | None = None) -> int:
    cfg = JudgeModel.load(read_json(Path(a.model)))
    path = Path(a.registry)
    reg = read_json(path) if path.exists() else None
    ev = _gate(cfg, Path(a.eval), reg)
    reg = reg if reg is not None else new_registry(cfg)
    client = client or HttpClient(cfg)
    ledger = Ledger(path.with_name("guilei_calls.jsonl"), Pricing(jiage.load(), cfg.name))
    results = []
    try:
        for b in a.batch:
            results.append((Path(b), classify_batch(reg, Path(b), client, ledger, ev)))
    except ClassifyFailed as e:
        raise Refused(f"归类没做成（{e}）：登记簿没有动，这几批都没有落") from None
    lost = reg.pop("undecided", None) or {}
    if lost:  # 有一对没判成，这一批的划分就靠不住：不落盘，但别的对都问完了、流水留着，查得到是哪几对
        each = "；".join(undecided_text(k, v) for k, v in sorted(lost.items()))
        raise Refused(f"归类没做成：有 {len(lost)} 对没判成（{each}）。登记簿没有动，这几批都没有落") from None
    for bdir, doc in results:  # 全部做成了才落盘：登记簿与各批的结果要么都写，要么都不写
        write_json(bdir / "classes.json", doc)
    write_json(path, reg)
    for _, doc in results:
        c = doc["cumulative"]
        flag = {
            "passed": "",
            "wrong": "；金丝雀判错，这一批的曲线点不作数",
            "untestable": "；金丝雀里的新句在登记簿里已有同类，这一批测不了增类，要换那一句（版本改动）",
        }[doc["canary"]["state"]]
        print(f"批次 {doc['batch']}：累计 {c['classes']} 类，只出现过一次的 {c['singletons']} 类，", end="")
        print(f"发现 {c['findings']} 条{flag}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="liangju.guilei")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("version")
    e = sub.add_parser("evaluate", help="换题重现集上的四项")
    e.add_argument("--model", required=True)
    e.add_argument("--out", required=True)
    c = sub.add_parser("classify")
    c.add_argument("--batch", action="append", required=True)
    for name in ("registry", "model", "eval"):
        c.add_argument(f"--{name}", required=True)
    a = ap.parse_args(argv)
    if a.cmd == "version":
        print(json.dumps({"id": version_id(), **version()}, ensure_ascii=False, indent=1, sort_keys=True))
        return 0
    try:
        return {"evaluate": run_evaluate, "classify": run_classify}[a.cmd](a)
    except Refused as x:
        print(f"拒绝：{x}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
