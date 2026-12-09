"""跨组件依赖只许走契约接口，方向单向（EDR-001 D-4；规格 §2.1）。

规则：
1. 组件 A 只能 import 组件 B 的 `paoding_B.contract`（或其子模块），不得 import B 的内部模块。
2. A → B 必须在 ALLOWED 表里。graph 不依赖任何组件。
3. 功法组件（焚决 F2，docs/design/fenjue/02-lianhua.md §6.1“体质内部不可达”）另有一张禁止表：
   不开网络套接字、不起子进程、不直接碰数据库文件。它只读清单、算摘要。
4. 引擎之外的量具（`liangju/`）是单向的：任何组件都不许 import 它；它自己也不 import 任何组件
   （只读运行结束之后的导出，不运行引擎的代码）。
"""

from __future__ import annotations

import ast
import pathlib
import sys

ALLOWED: dict[str, set[str]] = {
    "graph": set(),
    "executor": {"graph"},
    "judgebox": {"graph", "executor"},
    "adapter": {"graph", "executor"},
    "watchdog": {"graph"},
    "pd": {"graph", "qicao"},
    "eval": {"graph", "adapter", "executor", "tongjian"},
    "sinan": {"graph", "adapter"},
    "tongjian": {"graph"},
    "qicao": {"judgebox"},
    "shuku": {"graph"},
    "fenjue": {"graph"},
}
ALLOWED["adapter"].add("fenjue")
ALLOWED["sinan"].add("fenjue")
ALLOWED["eval"].add("fenjue")  # 评测台量功法：分量账按摘要读此刻与存档里的那一版（焚决 22 第 4 节）；fenjue 不依赖 eval

# 功法组件不许 import 的标准库模块（顶层名）
FORBIDDEN: dict[str, set[str]] = {
    "fenjue": {"socket", "ssl", "http", "urllib", "subprocess", "sqlite3", "multiprocessing"},
}


def imports(path: pathlib.Path) -> list[tuple[int, str]]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out += [(node.lineno, a.name) for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            out.append((node.lineno, node.module))
    return out


TOOLS = "liangju"  # 引擎之外的量具
TOOLS_SKIP = {"canary"}  # 自检样本里的合成仓库是数据，不是代码


def check_tools(root: pathlib.Path) -> list[str]:
    errors = []
    for comp in [*ALLOWED, "scripts", "ci"]:
        for f in sorted((root / comp).rglob("*.py")):
            for line, mod in imports(f):
                if mod.split(".")[0] == TOOLS:
                    errors.append(f"{f.relative_to(root)}:{line}: {comp} 不许 import 量具（{TOOLS} 是单向的）")
    for f in sorted((root / TOOLS).rglob("*.py")):
        if TOOLS_SKIP & set(f.relative_to(root).parts):
            continue
        for line, mod in imports(f):
            if mod.split(".")[0].startswith("paoding_"):
                errors.append(
                    f"{f.relative_to(root)}:{line}: 量具不许 import 组件（{mod}）：只读导出，不运行引擎的代码"
                )
    return errors


def check(root: pathlib.Path) -> list[str]:
    errors = check_tools(root)
    for comp, allowed in ALLOWED.items():
        for f in sorted((root / comp).rglob("*.py")):
            for line, mod in imports(f):
                head = mod.split(".")[0]
                if head in FORBIDDEN.get(comp, ()):
                    errors.append(f"{f.relative_to(root)}:{line}: {comp} 是功法，不许 import {head}（体质内部不可达）")
                    continue
                if not head.startswith("paoding_"):
                    continue
                target = head.removeprefix("paoding_")
                if target == comp:
                    continue
                where = f"{f.relative_to(root)}:{line}"
                if target not in allowed:
                    errors.append(f"{where}: {comp} → {target} 不在允许的依赖方向里")
                elif mod.split(".")[1:2] != ["contract"]:
                    errors.append(f"{where}: 只许经 paoding_{target}.contract 访问，实际 import {mod}")
    return errors


def main(argv: list[str]) -> int:
    root = pathlib.Path(argv[1] if len(argv) > 1 else ".").resolve()
    errors = check(root)
    print("\n".join(errors) if errors else "依赖方向：全部经契约接口，方向单向。")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
