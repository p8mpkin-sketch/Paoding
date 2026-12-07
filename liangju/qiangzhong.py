"""墙钟调用点：列出引擎里读墙钟、按墙钟触发的每一处，与允许清单比（15 第 8.5 节第三条）。

    python -m liangju.qiangzhong                       # 打印现在的调用点
    python -m liangju.qiangzhong --write <文件>         # 写成清单（已有清单里同一处的用途与说明照留）
    python -m liangju.qiangzhong --check <清单文件>     # 清单之外的调用点、比清单多的、用途不合规的，非零退出

只读源码文件，不 import 引擎，不运行任何引擎代码。数法是固定的（`RULE` 是它的版本号），改数法要换版本号。

原则（15 第 8.1 节）：时间只做读数与看门狗，不决定内容。所以清单里每一处都要标用途，只有这几种：

- 读数：记用时、时间戳，只进记录与汇总。
- 看门狗：到时把挂住的东西停下（连接与读的超时、总时限的定时器、等人批准的时限）。
- 来源：时钟本身从哪来（缺省的 `time.monotonic` 这类引用），以及只把墙钟往外递的小函数里的那一读；用途看读它的地方。
- 截断：按墙钟决定做多少、交什么。这是第 2 步要去掉的（K2a），清单里现有的几处是按现状列的；`截断` 只认清单里
  已有的，加一处新的要过审（改清单是量具的改动，单独一份）。

清单只许减不许加：代码里少了某一处，检查照过，只提示「可以从清单里删」（引擎那份改动碰不了清单）。

算一处的有这几类（每处按「文件、所在的函数、调的是什么」三样认，不认行号）：

1. 读当前时间：`time.time/monotonic/perf_counter/process_time` 与它们的 `_ns`、`datetime.now/utcnow/today`、
   `date.today`、不带时间参数的 `time.gmtime/localtime/ctime/strftime`，以及事件循环的 `loop.time()`；
   注入进来的时钟：调用名字是 `clock` 或以 `.clock` 结尾的。
2. 引用（不调用）上面那些函数：一般是当缺省值注入。
3. 派生：返回值里含墙钟读数的函数（逐轮推到不动），调它的地方也算一处，记成 `名字()`。
4. 按墙钟触发：`threading.Timer`、`signal.alarm/setitimer`、套接字的 `settimeout`，
   调用里的 `timeout=` 与 `timeout_s=` 参数。

不算的：`sleep`（等，不读时间），带时间参数的格式化（`time.gmtime(ts)`）。
"""

from __future__ import annotations

import argparse
import ast
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from liangju.common import read_json, write_json

ROOT = Path(__file__).resolve().parents[1]
RULE = "1"
# 引擎：焚决引擎本体，与驱动它的那两份适配层（吞噬会话与它的模型调用）。
SCOPE = ("fenjue/src/paoding_fenjue/engine/*.py", "adapter/src/paoding_adapter/tunshi*.py")
PURPOSES = ("读数", "看门狗", "来源", "截断")
UNLABELED = "待标"

READS = {
    "time.time",
    "time.monotonic",
    "time.perf_counter",
    "time.process_time",
    "time.time_ns",
    "time.monotonic_ns",
    "time.perf_counter_ns",
    "time.process_time_ns",
    "datetime.now",
    "datetime.utcnow",
    "datetime.today",
    "datetime.datetime.now",
    "datetime.datetime.utcnow",
    "datetime.datetime.today",
    "date.today",
    "datetime.date.today",
}
# 不带时间参数时读当前时间（参数个数上限：strftime 第二个参数才是时间）
READS_WITHOUT_TIME = {"time.gmtime": 0, "time.localtime": 0, "time.ctime": 0, "time.strftime": 1}
TIMERS = {"threading.Timer", "signal.alarm", "signal.setitimer"}
TIMEOUT_ARGS = {"timeout", "timeout_s"}


def _dotted(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        head = _dotted(node.value)
        return f"{head}.{node.attr}" if head else None
    return None


class _Aliases(ast.NodeVisitor):
    """`import time as t`、`from time import monotonic` 之类：本地名字 → 全名。"""

    def __init__(self) -> None:
        self.names: dict[str, str] = {}

    def visit_Import(self, node: ast.Import) -> None:
        for a in node.names:
            self.names[a.asname or a.name.split(".")[0]] = a.name if a.asname else a.name.split(".")[0]

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.module and not node.level:
            for a in node.names:
                self.names[a.asname or a.name] = f"{node.module}.{a.name}"


def _full(name: str | None, aliases: dict[str, str]) -> str | None:
    if name is None:
        return None
    head, _, rest = name.partition(".")
    base = aliases.get(head, head)
    return f"{base}.{rest}" if rest else base


def _is_clock_name(name: str | None) -> bool:
    return name is not None and (name == "clock" or name.endswith(".clock"))


def _reads_now(call: ast.Call, aliases: dict[str, str]) -> str | None:
    """这次调用是否读当前时间；是就交回记法。"""
    raw = _dotted(call.func)
    full = _full(raw, aliases)
    if full in READS:
        return f"{full}()"
    if full in READS_WITHOUT_TIME and len(call.args) <= READS_WITHOUT_TIME[full] and not call.keywords:
        return f"{full}()"
    if _is_clock_name(raw):
        return f"{raw}()"
    if raw is not None and (raw == "loop.time" or raw.endswith(".loop.time")):
        return f"{raw}()"
    return None


def _fn_name(call: ast.Call) -> str | None:
    f = call.func
    if isinstance(f, ast.Name):
        return f.id
    if isinstance(f, ast.Attribute):
        return f.attr
    return None


def _derived_helpers(trees: dict[str, tuple[ast.Module, dict[str, str]]]) -> set[str]:
    """返回值里含墙钟读数的函数名（跨文件按名字认，逐轮推到不动）。"""
    helpers: set[str] = set()
    while True:
        grown = False
        for tree, aliases in trees.values():
            for fn in ast.walk(tree):
                if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) or fn.name in helpers:
                    continue
                for ret in ast.walk(fn):
                    if not isinstance(ret, ast.Return) or ret.value is None:
                        continue
                    if any(
                        isinstance(c, ast.Call) and (_reads_now(c, aliases) or _fn_name(c) in helpers)
                        for c in ast.walk(ret.value)
                    ):
                        helpers.add(fn.name)
                        grown = True
                        break
        if not grown:
            return helpers


class _Sites(ast.NodeVisitor):
    def __init__(self, aliases: dict[str, str], helpers: set[str]) -> None:
        self.aliases, self.helpers = aliases, helpers
        self.stack: list[str] = []
        self.found: list[tuple[str, str, int]] = []  # (所在, 调的是什么, 行号)
        self._called: set[int] = set()  # 作为调用的函数部分出现过的节点，不再算引用

    def _where(self) -> str:
        return ".".join(self.stack) or "<module>"

    def _add(self, what: str, node: ast.AST) -> None:
        self.found.append((self._where(), what, getattr(node, "lineno", 0)))

    def _scoped(self, node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) -> None:
        # 缺省值在定义时求值，记在「函数名（缺省值）」下，好认
        if not isinstance(node, ast.ClassDef):
            self.stack.append(f"{node.name}（缺省值）")
            for d in [*node.args.defaults, *node.args.kw_defaults]:
                if d is not None:
                    self.visit(d)
            self.stack.pop()
        for d in node.decorator_list:
            self.visit(d)
        self.stack.append(node.name)
        for st in node.body:
            self.visit(st)
        self.stack.pop()

    visit_FunctionDef = _scoped
    visit_AsyncFunctionDef = _scoped
    visit_ClassDef = _scoped

    def visit_Lambda(self, node: ast.Lambda) -> None:
        self.stack.append("<lambda>")
        self.generic_visit(node)
        self.stack.pop()

    def visit_Call(self, node: ast.Call) -> None:
        self._called.add(id(node.func))
        raw = _dotted(node.func)
        full = _full(raw, self.aliases)
        now = _reads_now(node, self.aliases)
        if now:
            self._add(now, node)
        elif full in TIMERS:
            self._add(f"{full}()", node)
        elif isinstance(node.func, ast.Attribute) and node.func.attr == "settimeout":
            self._add(".settimeout()", node)
        elif _fn_name(node) in self.helpers:
            self._add(f"{_fn_name(node)}()", node)
        for k in node.keywords:
            if k.arg in TIMEOUT_ARGS:
                self._add(f"{k.arg}=", node)
        self.generic_visit(node)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if id(node) not in self._called:
            full = _full(_dotted(node), self.aliases)
            if full in READS or full in READS_WITHOUT_TIME:
                self._add(full, node)
                return
        self.generic_visit(node)

    def visit_Name(self, node: ast.Name) -> None:
        if id(node) not in self._called and isinstance(node.ctx, ast.Load):
            full = self.aliases.get(node.id)
            if full in READS or full in READS_WITHOUT_TIME:
                self._add(full, node)


def files(root: Path = ROOT) -> list[Path]:
    out: set[Path] = set()
    for pattern in SCOPE:
        out.update(root.glob(pattern))
    return sorted(out)


def scan(root: Path = ROOT) -> list[dict[str, Any]]:
    """现在的调用点，按（文件、所在、调的是什么）合并计数；每条带行号，只供人看。"""
    trees: dict[str, tuple[ast.Module, dict[str, str]]] = {}
    for p in files(root):
        tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
        al = _Aliases()
        al.visit(tree)
        trees[p.relative_to(root).as_posix()] = (tree, al.names)
    helpers = _derived_helpers(trees)
    sites: dict[tuple[str, str, str], list[int]] = {}
    for rel, (tree, aliases) in trees.items():
        v = _Sites(aliases, helpers)
        v.visit(tree)
        for where, what, line in v.found:
            sites.setdefault((rel, where, what), []).append(line)
    return [
        {"file": f, "where": w, "what": x, "n": len(lines), "lines": sorted(lines)}
        for (f, w, x), lines in sorted(sites.items())
    ]


def _key(s: dict[str, Any]) -> tuple[str, str, str]:
    return (str(s["file"]), str(s["where"]), str(s["what"]))


def listing(now: list[dict[str, Any]], old: dict[str, Any] | None = None) -> dict[str, Any]:
    """把现在的调用点写成清单；旧清单里同一处的用途与说明照留，新的一处标「待标」。"""
    kept = {_key(s): s for s in (old or {}).get("sites", [])}
    sites = []
    for s in now:
        prev = kept.get(_key(s), {})
        sites.append(
            {
                "file": s["file"],
                "where": s["where"],
                "what": s["what"],
                "n": s["n"],
                "purpose": prev.get("purpose", UNLABELED),
                "note": prev.get("note", ""),
            }
        )
    return {"v": 1, "rule": RULE, "sites": sites}


def check(now: list[dict[str, Any]], base: dict[str, Any]) -> tuple[list[str], list[str]]:
    """交回（不过的理由，提示）。"""
    if base.get("rule") != RULE:
        return [f"数法的版本不同（现在 {RULE}，清单 {base.get('rule')}）：不能比"], []
    bad: list[str] = []
    notes: list[str] = []
    allowed: dict[tuple[str, str, str], dict[str, Any]] = {}
    for s in base.get("sites", []):
        k = _key(s)
        if k in allowed:
            bad.append(f"清单里同一处写了两遍：{' / '.join(k)}")
        allowed[k] = s
        if s.get("purpose") not in PURPOSES:
            allow = "、".join(PURPOSES)
            bad.append(f"清单里的用途不合规（只认 {allow}）：{' / '.join(k)} 标的是「{s.get('purpose')}」")
    seen: Counter[tuple[str, str, str]] = Counter()
    for s in now:
        k = _key(s)
        seen[k] = int(s["n"])
        where = f"{s['file']}:{','.join(map(str, s['lines']))}（{s['where']}）{s['what']}"
        if k not in allowed:
            bad.append(f"清单之外的墙钟调用点：{where}")
        elif s["n"] > int(allowed[k]["n"]):
            bad.append(f"比清单多了：{where}，清单 {allowed[k]['n']} 处，现在 {s['n']} 处")
    for k, s in allowed.items():
        if seen[k] < int(s["n"]):
            notes.append(f"少了（可以从清单里删）：{' / '.join(k)}，清单 {s['n']} 处，现在 {seen[k]} 处")
    return bad, notes


def tally(now: list[dict[str, Any]], base: dict[str, Any]) -> Counter[str]:
    """现在的调用点按清单上的用途各几处（不在清单里的记「待标」）。"""
    purpose = {_key(s): str(s.get("purpose")) for s in base.get("sites", [])}
    out: Counter[str] = Counter()
    for s in now:
        out[purpose.get(_key(s), UNLABELED)] += int(s["n"])
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="liangju.qiangzhong")
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--write")
    ap.add_argument("--check")
    a = ap.parse_args(argv)
    now = scan(Path(a.root))
    base = read_json(Path(a.check)) if a.check else None
    for s in now:
        print(f"{s['file']}:{','.join(map(str, s['lines']))}  {s['where']}  {s['what']}")
    if a.write:
        p = Path(a.write)
        old = read_json(p) if p.exists() else None
        write_json(p, listing(now, old))
    if base is None:
        return 0
    bad, notes = check(now, base)
    counts = tally(now, base)
    print("按用途：" + "，".join(f"{p} {counts[p]}" for p in (*PURPOSES, UNLABELED) if counts[p]))
    for line in notes:
        print(f"提示 —— {line}")
    for line in bad:
        print(f"墙钟调用点不合规 —— {line}", file=sys.stderr)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
