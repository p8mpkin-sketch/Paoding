"""分量账（焚决 22 第 4 节，量具）：一版功法让模型开局就看到的固定内容有多重、各归哪团火、跨版本可比。

为什么：焚决靠吞噬别家的长处进化，吞得不好就是越吞越胖、越来越慢（cz 2026-12-09）。以前没有任何读数说得出
“这次改动给模型多加了多少负担”。异火有两份：一家要求每个包写明模型看到什么、多占多少、会不会破坏前缀缓存，
但那是文字，没有数；另一家按请求记缓存命中，但只在跑起来之后。这里把它变成从定版内容算出来的数：改动之前就
算得出，任意两版功法按摘要比，按火归属，并在进化的入口把关（CI 门只许减）。

怎么数（数法的版本是 RULE；改数法要换版本号，不同版本的数不放在一起比）：

- 形态：功法 H1 上每团生效的火、它绑定的每个席位各一个形态；有做完模型那一层的再数一个“做完模型”，那一层里
  有子任务的再数一个“子任务”。不是模型会话的（`model: false`）与驱动程序的形态不数，记在 skipped 里。
- 每个形态的固定部分分五栏：角色提示（不加条件段）、工具定义（这个形态的工具面，不含扩权与资料两样）、复述、
  子任务交代的模板（只子任务形态有；填空处取空串与零）。条件段另记：扩权开着、有资料可查时各多出来多少
  （提示里多的一段加上多的工具定义）。
- 工具定义按模型收到的样子数：每个工具的名字、说明、参数 Schema，紧凑 JSON（键排序、中文不转义）。
- 单位：Unicode 字符数，另给 UTF-8 字节数。不估 token：分词随模型不同，估出来的数看着精确其实不是。
- 归属：角色提示与复述归 H1 那团火（`id@ver`）；工具定义、条件段、交代模板的文字写在适配层代码里，归“适配层”。
- 可散比例：归火的字符数 ÷ 固定部分的字符数，千分数取整。散火能回退的只有归火的那部分。
- 缓存位置：角色提示、条件段、工具定义、子任务交代在系统提示里（任务包 ①–④，稳定前缀）；复述在首条用户消息。

不数的：题面、处境、状态、焦点（随题随时刻变，不属于功法）；续接词与每次工具返回里适配层加的字（随余量与
时刻变，等真跑从运行流水算，见设计 22 第 4.5 节第 3 条）。

存档里的旧版功法（--gongfa <摘要>）：提示词按那一版清单里的 sha256 从存档取，工具说明、条件段与模板取此刻的
代码（它们不在存档里，这正是可散比例要量的东西）。

门（--check <初值>）：任何形态的固定字符数或条件段字符数比初值多、或者出现了初值里没有的形态，就非零退出。
要加，只能先单独提一份量具改动抬初值（liangju/baseline/fenliang.json），在 why 里写明为什么值得。

用法：
    uv run python -m paoding_eval.fenliang                     打印此刻功法的分量
    uv run python -m paoding_eval.fenliang --gongfa <摘要>      存档里的那一版
    uv run python -m paoding_eval.fenliang --json               打印 JSON
    uv run python -m paoding_eval.fenliang --write <文件>       写成 JSON（抬初值用；why 要手填）
    uv run python -m paoding_eval.fenliang --check <初值文件>   比初值多了就非零退出
"""

from __future__ import annotations

import argparse
import json
import sys
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from paoding_adapter.contract import role_prompt, sub_brief, surface, tool_order, tool_schemas
from paoding_fenjue.contract import View, at, current

RULE = "1"
ADAPTER = "适配层"  # 文字写在适配层代码里、不随散火回退的那部分的归属
CONT, SUB = "做完模型", "子任务"
COLS = ("角色提示", "工具定义", "复述", "子任务交代")
PREFIX, FIRST = "稳定前缀", "首条用户消息"
CACHE = {"角色提示": PREFIX, "工具定义": PREFIX, "复述": FIRST, "子任务交代": PREFIX}
GATED = ("fixed_chars", "conditional_chars")  # 门看的两个数
_SUB_BLANK = {"id": "", "item": "", "title": "", "brief": "", "usd_milli": 0, "wall_s": 0}


def _yes() -> bool:
    return True


def _size(text: str) -> dict[str, int]:
    return {"chars": len(text), "bytes": len(text.encode("utf-8"))}


def _tools_text(names: Sequence[str], order: tuple[str, ...], task_env: bool) -> str:
    """模型收到的工具定义：每个工具一行紧凑 JSON。"""
    rows = tool_schemas(tuple(names), order, task_env)
    return "\n".join(json.dumps(r, ensure_ascii=False, sort_keys=True, separators=(",", ":")) for r in rows)


def variants(gf: View) -> tuple[list[tuple[str, str, bool, bool]], dict[str, str]]:
    """功法里要数的形态：(名字, 席位, 做完模型, 子任务)；不数的形态与理由。"""
    out: list[tuple[str, str, bool, bool]] = []
    skipped: dict[str, str] = {}
    for f in gf.active("H1"):
        for seat in sorted(f["params"].get("forms", {})):
            shape = gf.form(seat)
            if shape.get("fire") != f["id"]:
                continue  # 同一席位被前面的火绑定了：这团火的这个形态不生效
            if shape.get("model") is False or "prompt" not in shape:
                skipped[seat] = "不是模型会话"
                continue
            if shape.get("driver"):
                skipped[seat] = "驱动程序的会话，固定流程，不是 CLI"
                continue
            out.append((seat, seat, False, False))
            cont = shape.get("continuous")
            if isinstance(cont, dict):
                out.append((f"{seat}·{CONT}", seat, True, False))
                if isinstance(cont.get("sub"), dict):
                    out.append((f"{seat}·{SUB}", seat, True, True))
    return out, skipped


def _form(gf: View, seat: str, task_env: bool, sub: bool) -> dict[str, Any]:
    order = tool_order(gf)
    shape, tools = surface(gf, seat, task_env=task_env, sub=sub)
    fire = str(shape["ref"])
    prompt = role_prompt(seat, gf=gf, continuous=task_env, sub=sub)
    texts = {
        "角色提示": prompt,
        "工具定义": _tools_text(tools, order, task_env),
        "复述": str(shape.get("restate") or ""),
        "子任务交代": sub_brief(_SUB_BLANK) if sub else "",
    }
    owner = {"角色提示": fire, "工具定义": ADAPTER, "复述": fire, "子任务交代": ADAPTER}
    cols: dict[str, dict[str, Any]] = {
        c: {**_size(texts[c]), "owner": owner[c], "cache": CACHE[c]} for c in COLS if texts[c]
    }
    fixed = sum(int(c["chars"]) for c in cols.values())
    fire_chars = sum(int(c["chars"]) for c in cols.values() if c["owner"] == fire)

    def extra(**on: bool) -> dict[str, int]:
        """开了扩权或资料之后多出来的：提示里多的一段加上多的工具定义。"""
        _, more = surface(
            gf,
            seat,
            task_env=task_env,
            sub=sub,
            grants=_yes if on.get("grants") else _no,
            kb=_yes if on.get("kb") else _no,
        )
        added = [t for t in more if t not in tools]
        longer = role_prompt(
            seat, access=bool(on.get("grants")), kb=bool(on.get("kb")), gf=gf, continuous=task_env, sub=sub
        )
        note = longer[len(prompt) :] if longer.startswith(prompt) else _diff(prompt, longer)
        return _size(note + (_tools_text(added, order, task_env) if added else ""))

    conditional = {"扩权": extra(grants=True), "资料库": extra(kb=True)}
    return {
        "fire": fire,
        "tools": list(tools),
        "cols": cols,
        "conditional": conditional,
        "fixed_chars": fixed,
        "conditional_chars": sum(c["chars"] for c in conditional.values()),
        "dispersible_permille": (fire_chars * 1000 // fixed) if fixed else 0,
    }


def _no() -> bool:
    return False


def _diff(short: str, long: str) -> str:
    """long 比 short 多出来的那一段（条件段插在提示中间，不在末尾）：去掉共同的头与尾。"""
    i = 0
    while i < len(short) and short[i] == long[i]:
        i += 1
    j = 0
    while j < len(short) - i and short[-1 - j] == long[-1 - j]:
        j += 1
    return long[i : len(long) - j]


def ledger(gf: View) -> dict[str, Any]:
    """一版功法的分量账。同一版功法、同一份代码，算两遍逐字节相同。"""
    vs, skipped = variants(gf)
    forms = {name: _form(gf, seat, cont, sub) for name, seat, cont, sub in vs}
    return {
        "rule": RULE,
        "gongfa": {"jie": gf.g.get("jie"), "digest": gf.digest},
        "forms": forms,
        "skipped": skipped,
    }


def check(now: Mapping[str, Any], base: Mapping[str, Any]) -> list[str]:
    """比初值多的地方，一条一句；空表即过。数法版本不同不比，直接报出来。"""
    if base.get("rule") != now.get("rule"):
        return [f"数法版本不同：初值 {base.get('rule')}，此刻 {now.get('rule')}；换了数法要重写初值"]
    bad: list[str] = []
    old = base.get("forms", {})
    for name, f in now["forms"].items():
        if name not in old:
            bad.append(f"多了一个形态 {name}：固定 {f['fixed_chars']} 字、条件段 {f['conditional_chars']} 字")
            continue
        for k in GATED:
            if f[k] > old[name][k]:
                what = "固定部分" if k == "fixed_chars" else "条件段"
                bad.append(f"{name} 的{what}从 {old[name][k]} 字涨到 {f[k]} 字（+{f[k] - old[name][k]}）")
    return bad


def table(led: Mapping[str, Any]) -> str:
    head = ["形态", "火", *COLS, "固定合计", "条件段", "可散‰"]
    rows = [head]
    for name, f in led["forms"].items():
        cells = [str(f["cols"][c]["chars"]) if c in f["cols"] else "—" for c in COLS]
        rows.append(
            [
                name,
                f["fire"],
                *cells,
                str(f["fixed_chars"]),
                str(f["conditional_chars"]),
                str(f["dispersible_permille"]),
            ]
        )
    width = [max(_wide(r[i]) for r in rows) for i in range(len(head))]
    lines = ["  ".join(c + " " * (w - _wide(c)) for c, w in zip(r, width, strict=True)).rstrip() for r in rows]
    g = led["gongfa"]
    tail = [f"功法第 {g['jie']} 阶 {g['digest'][:12]}…，数法 {led['rule']}，单位：字符"]
    tail += [f"不数：{k}（{v}）" for k, v in led["skipped"].items()]
    return "\n".join(lines + tail)


def _wide(text: str) -> int:
    """终端里的显示宽度：中文占两格。"""
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in text)


def _view(digest: str | None) -> View:
    if not digest:
        return current()
    v = at(digest)
    if v is None:
        raise SystemExit(f"功法存档里没有摘要 {digest}")
    return v


def main(argv: Sequence[str] | None = None, out: Callable[[str], Any] = print) -> int:
    a = argparse.ArgumentParser(prog="paoding_eval.fenliang", description="分量账：模型开局看到的固定内容有多重")
    a.add_argument("--gongfa", help="存档里那一版功法的摘要；不给就是此刻的功法")
    a.add_argument("--json", action="store_true", help="打印 JSON")
    a.add_argument("--write", type=Path, help="写成 JSON（抬初值用）")
    a.add_argument("--check", type=Path, help="初值文件：比它多了就非零退出")
    ns = a.parse_args(argv)
    led = ledger(_view(ns.gongfa))
    if ns.write:
        prev = json.loads(ns.write.read_text(encoding="utf-8")) if ns.write.exists() else {}
        doc = {"why": prev.get("why", "〔写明为什么值得加：哪份炼档、什么读数〕"), **led}
        ns.write.write_text(json.dumps(doc, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        out(f"写到 {ns.write}")
        return 0
    if ns.check:
        base = json.loads(ns.check.read_text(encoding="utf-8"))
        bad = check(led, base)
        for b in bad:
            out(b)
        if bad:
            out(f"分量比初值多了。要加，先单独提一份量具改动抬初值（{ns.check}），在 why 里写明为什么值得。")
            return 1
        out("分量不比初值多。")
        return 0
    out(json.dumps(led, ensure_ascii=False, indent=1, sort_keys=True) if ns.json else table(led))
    return 0


if __name__ == "__main__":
    sys.exit(main())
