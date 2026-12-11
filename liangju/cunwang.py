"""存亡账：焚决每一件“让它变强”的东西，凭实战读数留下，没有证据或拖后腿的汰掉（焚决 23）。

    python -m liangju.cunwang                         # 打印存亡账一览
    python -m liangju.cunwang --check                 # CI：登记、名额、到期、汰要真汰、缺省对得上、记号要有据
    python -m liangju.cunwang --usage <流水.jsonl>    # 一场跑完，各件用没用（跑完的读数里也有这一节）

存亡账（`cunwang.json`）在量具里：加一件被量的东西（新工具、新一版火）的那个改动，不能同时给它记证据、给它
腾名额。先单独提一份量具改动登记它（试用、占一个名额），再提被量的那一份；跑过实战再单独提一份记证据、结账。

只读文件，不 import 任何组件（ci/check_deps.py 第 4 条）：功法清单与火清单按 JSON 读。

规则（设计 23 第 3 节）：

1. 登记。功法里生效的每一团火，版本不高于账上记过的（`base.accounted`）；工具面上的每一样工具，要么在基线里，
   要么归某一件没汰的。改了火、加了工具没登记就红。
2. 名额。缺省开着、还在试用的能力不超过 `rules.trial_cap`；名额只往下走（`cap_history` 不许往上）。护栏不占名额，
   但要写它挡的是哪一场实战里的真故障（`origin_run`）。
3. 到期。试用的件按实战结账（只数这件现在这一版的、开着跑的实战）：两场开着一次没用上，汰（护栏不按这一条：
   没碰上它挡的故障是常态，没碰上的那几场也不算下一句的“用上了”）；任何一场判输（`-`），汰或改版；两场用上了
   却归不了功（没有一场 `+`），要么跑一场对照赢下来，要么汰。排上了对照（`control`：哪一场、最晚哪天），这一句
   缓到那一场记账；过了那天还没跑，照样到期。对照那一场记成关着跑的证据，带 `vs`（开着的那条臂是哪一场），
   它的判法算数。
4. 留要有据。留下的（`stays`）至少有一场实战判赢。
5. 汰要真汰。汰了的件，它的工具不在工具面上，开关指在关上。一件没汰的新件要用汰了的件的工具名，得写明接手
   （`takes_tools_from`：汰了的件的 id），那几样工具从此归新件结账，汰了的件以这样工具为开关（`tool`）的也不再
   算开着；接手不是复活，新件从试用重新算起。
6. 缺省对得上。账上写的缺省开关与功法里的实际值一致：被量的改动偷偷把一件打开，这里就红。
7. 散火点。试用的件要有开关（一团火的某一版、火的某个参数、或一团火工具面上的某样工具），能单独关掉做对照；
   没有的只许是 `rules.no_switch` 里列的老件。
8. 凭实战留下。炼档来的火（不是本火）要在缺省功法里生效，正路是炼档裁决收下（焚决 02、03：试火计划、试火台的
   记录、定阶）。试火台的真跑停着的时候另有一条窄路（`kept`）：这团火是账上一件留下的件的开关，这一件在现在
   这一版上有一场开着跑的实战判赢，功法里生效的正是这一版，功法的修订记录里这一版挂着“未经试火台”的记号。
   四样缺一样不算。这条路不加品阶、不动炼档：炼档停在原来那一步，哪天试火台补跑了照正路裁决。两头各有人守：
   没裁决的火生效了却不够格，tests/fenjue/test_dossiers.py 红（“没裁决的火不能生效”那一条，只放出身手工的）；
   记号挂着、账上的据后来没了（改判、汰了、换了版），这里的 `--check` 红。

证据的分量：实战（真模型、真平台）＞离线模拟赛＞CI。CI 只证明没坏，不证明变强，不进账。
"""

from __future__ import annotations

import argparse
import datetime
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from liangju.common import read_json, read_jsonl

ROOT = Path(__file__).resolve().parents[1]
LEDGER = Path(__file__).resolve().with_name("cunwang.json")
FENJUE = "fenjue/src/paoding_fenjue"
STATUS = ("stays", "trial", "retired")
CLASSES = ("能力", "护栏")
DEFAULTS = ("on", "off")
VERDICTS = ("+", "-", "0", "?")
RUN_KINDS = ("real", "sim")
SIG_KINDS = ("tool", "gate", "carry", "event", "nudge")
TOOL_KEYS = {"H1": ("tools",), "H3": ("tools", "order", "continuous", "add", "drop")}


# ---------------------------------------------------------------- 读功法（只读 JSON）


def _fire(root: Path, ref: str) -> dict[str, Any]:
    """火 "id@ver" 的清单：此刻的版本在 fires/ 里，旧版本在 archive/fires/ 里。"""
    fid, ver = ref.rsplit("@", 1)
    cur = root / FENJUE / "fires" / f"{fid}.json"
    if cur.exists():
        doc: dict[str, Any] = read_json(cur)
        if str(doc.get("ver")) == ver:
            return doc
    old = root / FENJUE / "archive" / "fires" / f"{ref}.json"
    if not old.exists():
        raise FileNotFoundError(f"功法里的 {ref} 在火清单与存档里都找不到")
    found: dict[str, Any] = read_json(old)
    return found


def active(root: Path = ROOT) -> dict[str, dict[str, Any]]:
    """此刻的功法（包内 gongfa.json）里生效的每团火：id → 清单（带 slot、ver、params）。留出的火也算生效。"""
    g = read_json(root / FENJUE / "gongfa.json")
    refs = [r for rs in [*g["fires"].values(), *(g.get("holdout") or {}).values()] for r in rs]
    return {r.rsplit("@", 1)[0]: _fire(root, r) for r in refs}


def _names(obj: Any, keys: tuple[str, ...]) -> set[str]:
    """参数里这几个键下的字符串列表，递归收起来（工具名）。"""
    out: set[str] = set()
    if isinstance(obj, Mapping):
        for k, v in obj.items():
            if k in keys and isinstance(v, list):
                out |= {x for x in v if isinstance(x, str)}
            out |= _names(v, keys)
    elif isinstance(obj, list):
        for x in obj:
            out |= _names(x, keys)
    return out


def tool_surface(fires: Mapping[str, Mapping[str, Any]]) -> set[str]:
    """功法里出现的工具名：会话形态（H1）的 tools，工具面（H3）的 order、tools 与做完模型、子任务的增减。"""
    out: set[str] = set()
    for f in fires.values():
        keys = TOOL_KEYS.get(str(f.get("slot")))
        if keys:
            out |= _names(f.get("params") or {}, keys)
    return out


def _param(params: Mapping[str, Any], path: str) -> Any:
    cur: Any = params
    for k in path.split("."):
        if not isinstance(cur, Mapping) or k not in cur:
            return None
        cur = cur[k]
    return cur


SWITCH_KINDS = ("from", "param", "tool")


def is_on(switch: Mapping[str, Any] | None, fires: Mapping[str, Mapping[str, Any]]) -> bool | None:
    """一件此刻开没开：按它的开关在功法里的实际值。没有开关的件 None（看不出）。
    三种开关：某团火从第几版起有这件（`from`）；某团火的某个参数（`param`，等于 `off` 或没有这个参数即关）；
    某团火的工具面上有某样工具（`tool`）。版本号大的不一定东西多：一版火可以建在更早的一版上（h3.base@6 是
    在 @3 上加一样工具，@4、@5 加过的并不在里面），这种件用 `from` 会读错，要用 `tool` 或 `param`。"""
    if not switch or "fire" not in switch or sum(k in switch for k in SWITCH_KINDS) != 1:
        return None  # 没有开关，或开关写坏了（结构那一条另报）
    f = fires.get(str(switch["fire"]))
    if f is None:
        return False
    if "from" in switch:
        return int(f["ver"]) >= int(switch["from"])
    if "tool" in switch:
        return str(switch["tool"]) in _names(f.get("params") or {}, TOOL_KEYS.get(str(f.get("slot")), ()))
    v = _param(f.get("params") or {}, str(switch["param"]))
    return v is not None and v != switch.get("off")


# ---------------------------------------------------------------- 结账


def _real(
    piece: Mapping[str, Any], runs: Mapping[str, Mapping[str, Any]], control: bool = False
) -> list[Mapping[str, Any]]:
    """这件现在这一版的、开着跑的实战证据。改了版的件（`ver`），只数记在这一版上的。
    control=True 时连带关着跑的对照（带 `vs` 的那几条）：它们的判法算数，用没用不算。"""
    ver = piece.get("ver")
    return [
        e
        for e in piece.get("evidence") or []
        if runs.get(str(e.get("run")), {}).get("kind") == "real"
        and (e.get("on") is True or (control and e.get("on") is False and bool(e.get("vs"))))
        and (ver is None or e.get("ver", ver) == ver)
    ]


def verdict(
    piece: Mapping[str, Any], runs: Mapping[str, Mapping[str, Any]], n: int, today: str | None = None
) -> str | None:
    """试用的件该不该汰：返回理由，不该汰 None。n 是到期的场数（`rules.trial_runs`），today 是 ISO 日期（缺省今天）。"""
    real, judged = _real(piece, runs), _real(piece, runs, control=True)
    guard = piece.get("class") == "护栏"
    if any(e.get("verdict") == "-" for e in judged):
        return "实战判输（拖后腿）：汰，或改一版重新试"
    if not guard and sum(e.get("used") is False for e in real) >= n:
        return f"{n} 场实战开着，一次没用上：汰"
    if guard:  # 护栏没碰上它挡的故障是常态：那几场不算“用上了却归不了功”
        real = [e for e in real if e.get("used") is not False]
    if len(real) >= n and not any(e.get("verdict") == "+" for e in judged):
        ctl = piece.get("control") or {}
        if ctl and str(ctl.get("run")) not in runs:
            day = today or datetime.date.today().isoformat()
            if day <= str(ctl.get("by")):
                return None  # 对照已排：缓到那一场记账
            return f"{n} 场实战归不了功，排的对照 {ctl.get('run')} 过了 {ctl.get('by')} 还没跑：汰"
        return f"{n} 场实战用上了却归不了功：跑一场关掉它的对照赢下来，不然汰"
    return None


def _structure(doc: Mapping[str, Any]) -> list[str]:
    errs: list[str] = []
    runs = {str(r.get("id")): r for r in doc.get("runs") or []}
    for r in runs.values():
        if r.get("kind") not in RUN_KINDS:
            errs.append(f"实战/模拟 {r.get('id')} 的 kind 只能是 {RUN_KINDS}")
    ids: set[str] = set()
    for p in doc.get("pieces") or []:
        pid = str(p.get("id"))
        if pid in ids:
            errs.append(f"{pid} 登记了两次")
        ids.add(pid)
        for k, allowed in (("status", STATUS), ("class", CLASSES), ("default", DEFAULTS)):
            if p.get(k) not in allowed:
                errs.append(f"{pid} 的 {k} 只能是 {allowed}")
        if not p.get("name") or not p.get("origin") or not p.get("since"):
            errs.append(f"{pid} 要写 name、origin（从哪吞来、哪一件）与 since（合并请求号）")
        sw = p.get("switch")
        if sw is not None and ("fire" not in sw or sum(k in sw for k in SWITCH_KINDS) != 1):
            errs.append(f"{pid} 的开关写成 {{fire, from}}、{{fire, param, off}} 或 {{fire, tool}}")
        for s in p.get("signature") or []:
            if str(s).split(":", 1)[0] not in SIG_KINDS:
                errs.append(f"{pid} 的读数签名 {s} 认不得（只认 {SIG_KINDS}）")
        if p.get("class") == "护栏" and p.get("origin_run") not in runs:
            errs.append(f"{pid} 是护栏：要写它挡的是哪一场实战里的真故障（origin_run）")
        ctl = p.get("control")
        if ctl is not None:
            by = str(ctl.get("by") or "")
            if not ctl.get("run") or len(by) != 10 or by[4] != "-" or by[7] != "-":
                errs.append(f"{pid} 的对照写成 {{run, by: YYYY-MM-DD, arm}}")
            elif str(ctl["run"]) in runs and not any(
                str(e.get("run")) == str(ctl["run"]) for e in p.get("evidence") or []
            ):
                errs.append(f"{pid} 排的对照 {ctl['run']} 已经登记了，这一件在那一场的证据没记")
        for e in p.get("evidence") or []:
            if str(e.get("run")) not in runs:
                errs.append(f"{pid} 的证据指向没登记的 {e.get('run')}")
            if e.get("vs") is not None and (e.get("on") is not False or str(e.get("vs")) not in runs):
                errs.append(f"{pid} 在 {e.get('run')} 的对照（vs）要关着跑，vs 指向登记过的那条开着的臂")
            if e.get("verdict") not in VERDICTS:
                errs.append(f"{pid} 在 {e.get('run')} 的判法只能是 {VERDICTS}")
    retired = {str(p.get("id")): p for p in doc.get("pieces") or [] if p.get("status") == "retired"}
    owner = {str(t): pid for pid, p in retired.items() for t in p.get("tools") or []}
    for p in doc.get("pieces") or []:
        if p.get("status") == "retired":
            continue
        pid, takes = str(p.get("id")), [str(x) for x in p.get("takes_tools_from") or []]
        for x in takes:
            if x not in retired:
                errs.append(f"{pid} 的 takes_tools_from 里的 {x} 不是汰了的件")
        for t in p.get("tools") or []:
            was = owner.get(str(t))
            if was is not None and was not in takes:
                errs.append(f"{pid} 的工具 {t} 原归汰了的 {was}：换个名，或写 takes_tools_from 明说接手")
    for x in (doc.get("rules") or {}).get("no_switch") or []:
        if x not in ids:
            errs.append(f"rules.no_switch 里的 {x} 不是登记过的件")
    return errs


def check(doc: Mapping[str, Any], fires: Mapping[str, Mapping[str, Any]], today: str | None = None) -> list[str]:
    """前七条全过返回空表；否则一条一行的理由。today 是 ISO 日期（缺省今天），只用于排了对照的件。

    第 8 条要读功法的修订记录，单在 `check_kept` 里。"""
    errs = _structure(doc)
    rules = doc.get("rules") or {}
    runs = {str(r.get("id")): r for r in doc.get("runs") or []}
    pieces = list(doc.get("pieces") or [])
    base = doc.get("base") or {}

    # 1 登记
    accounted = base.get("accounted") or {}
    for fid, f in sorted(fires.items()):
        if int(f["ver"]) > int(accounted.get(fid, 0)):
            errs.append(
                f"功法里的 {fid}@{f['ver']} 没登记（账上记到 @{accounted.get(fid, '—')}）："
                "先单独提一份量具改动登记它加了什么"
            )
    known = set(base.get("tools") or []) | {
        t for p in pieces if p.get("status") != "retired" for t in p.get("tools") or []
    }
    for t in sorted(tool_surface(fires) - known):
        errs.append(f"工具面上的 {t} 没登记：归哪一件、还是基线")

    # 2 名额
    cap = int(rules.get("trial_cap", 0))
    hist = [int(h["cap"]) for h in doc.get("cap_history") or []]
    if not hist or hist[-1] != cap:
        errs.append("rules.trial_cap 要等于 cap_history 最后一条")
    if any(b > a for a, b in zip(hist, hist[1:], strict=False)):
        errs.append("名额只许往下走：cap_history 不许往上")
    trial_on = [
        p["id"] for p in pieces if p.get("class") == "能力" and p.get("status") == "trial" and p.get("default") == "on"
    ]
    if len(trial_on) > cap:
        errs.append(f"缺省开着、在试用的能力 {len(trial_on)} 件，超过名额 {cap}：先证明或汰掉一件")

    no_switch = set(rules.get("no_switch") or [])
    for p in pieces:
        pid, st = str(p["id"]), p.get("status")
        on = is_on(p.get("switch"), fires)
        # 3 到期
        if st == "trial":
            why = verdict(p, runs, int(rules.get("trial_runs", 2)), today)
            if why:
                errs.append(f"{pid}：{why}")
        # 4 留要有据
        if st == "stays" and not any(e.get("verdict") == "+" for e in _real(p, runs, control=True)):
            errs.append(f"{pid} 标了留下，却没有一场实战判赢")
        # 5 汰要真汰
        if st == "retired":
            taken = {
                t
                for q in pieces
                if q.get("status") != "retired" and pid in (q.get("takes_tools_from") or [])
                for t in q.get("tools") or []
            }
            left = (set(p.get("tools") or []) - taken) & tool_surface(fires)
            if left:
                errs.append(f"{pid} 汰了，工具 {sorted(left)} 还在工具面上")
            sw = p.get("switch") or {}
            if on and not ("tool" in sw and str(sw["tool"]) in taken):  # 开关那样工具归了接手的件：这件没回来
                errs.append(f"{pid} 汰了，开关还开着")
        # 6 缺省对得上：只拦“偷偷打开”。被量的改动关掉一件（散火）不红——减不设门，账在随后的量具改动里补上
        elif on is True and p.get("default") != "on":
            errs.append(f"{pid} 账上写缺省 {p.get('default')}，功法里实际是 on")
        # 7 散火点
        if st == "trial" and p.get("default") == "on" and not p.get("switch") and pid not in no_switch:
            errs.append(f"{pid} 没有开关：试用的件要能单独关掉做对照")
    return errs


# ---------------------------------------------------------------- 凭实战留下（第 8 条）

KEPT_MARK = "未经试火台"  # 功法修订记录里的记号：这团火没有炼档裁决，是凭存亡账留下的


def kept(doc: Mapping[str, Any], fid: str, root: Path = ROOT) -> str | None:
    """一团没有炼档裁决的火，够不够格凭存亡账在缺省功法里生效（第 8 条）。够格返回 None，不够返回差在哪。"""
    g = read_json(root / FENJUE / "gongfa.json")
    ref = next((r for rs in g["fires"].values() for r in rs if r.rsplit("@", 1)[0] == fid), None)
    if ref is None:
        return f"{fid} 不在功法生效的火里"
    runs = {str(r.get("id")): r for r in doc.get("runs") or []}
    mine = [p for p in doc.get("pieces") or [] if (p.get("switch") or {}).get("fire") == fid]
    stays = [p for p in mine if p.get("status") == "stays"]
    if not stays:
        return f"存亡账上没有一件留下的件以 {fid} 为开关"
    won = [p for p in stays if p.get("ver") == ref and any(e.get("verdict") == "+" for e in _real(p, runs))]
    if not won:
        return f"功法里生效的是 {ref}：存亡账上留下的件没有在这一版上开着跑赢过一场实战"
    if not any(r.get("fire") == ref and KEPT_MARK in str(r.get("change")) for r in g.get("revisions") or []):
        return f"功法的修订记录里 {ref} 没有挂“{KEPT_MARK}”的记号"
    return None


def check_kept(doc: Mapping[str, Any], root: Path = ROOT) -> list[str]:
    """第 8 条的另一头：功法的修订记录里挂了记号、此刻还生效的火，账上的据要还在。"""
    g = read_json(root / FENJUE / "gongfa.json")
    live = {r for rs in g["fires"].values() for r in rs}
    errs: list[str] = []
    for r in g.get("revisions") or []:
        ref = str(r.get("fire"))
        if ref in live and KEPT_MARK in str(r.get("change")):
            gap = kept(doc, ref.rsplit("@", 1)[0], root)
            if gap:
                errs.append(f"{ref} 挂着“{KEPT_MARK}”的记号在功法里生效，账上却不够格：{gap}")
    return errs


# ---------------------------------------------------------------- 一场跑完各件用没用


def usage(
    rows: Iterable[Mapping[str, Any]], doc: Mapping[str, Any], events: Iterable[Mapping[str, Any]] = ()
) -> dict[str, dict[str, int] | None]:
    """从运行流水与这道题的事件账数各件的读数签名：`tool:<名>` 数这个工具被调了几次，`gate` 数交付闸退回了几次，
    `carry` 数压缩接续了几次，`event:<种类>` 数账上记下的这种事件，`event:<种类>:<前缀>` 只数幂等键以 `<前缀>:`
    打头的（比如 `event:spawn:auto` 是代码自动派的子任务，模型自己派的是 `spawn:`）。内核拒了的操作不成事件，不算。
    `nudge:<名>` 数工具返回里带了这种提醒的调用（tool 行的 `nudge` 键，值是提醒的名字；焚决 25 的按题限时）：
    提醒只是会话里的一句话，不是题上的事实，不进事件账。
    没写签名的件给 None（这一场量不到，只能靠关掉它的对照）。只看元数据。"""
    rows = list(rows)
    count: dict[str, int] = {}
    for e in events:
        ek = f"event:{e.get('kind')}"
        count[ek] = count.get(ek, 0) + 1
        idem = str(e.get("idem_key") or "")
        if ":" in idem:
            kp = f"{ek}:{idem.split(':', 1)[0]}"
            count[kp] = count.get(kp, 0) + 1
    for r in rows:
        k = r.get("kind")
        if k == "tool":
            key = f"tool:{r.get('tool')}"
            count[key] = count.get(key, 0) + 1
            nudge = r.get("nudge")
            if isinstance(nudge, str) and nudge:
                count[f"nudge:{nudge}"] = count.get(f"nudge:{nudge}", 0) + 1
        elif k == "session" and r.get("event") == "carry":
            count["carry"] = count.get("carry", 0) + 1
        elif k == "session" and r.get("event") == "end" and isinstance(r.get("gate_refusals"), Mapping):
            count["gate"] = count.get("gate", 0) + sum(int(v) for v in r["gate_refusals"].values())
    out: dict[str, dict[str, int] | None] = {}
    for p in doc.get("pieces") or []:
        if p.get("status") == "retired":
            continue
        sig = list(p.get("signature") or [])
        out[str(p["id"])] = {s: count.get(s, 0) for s in sig} if sig else None
    return out


def usage_lines(u: Mapping[str, Mapping[str, int] | None]) -> list[str]:
    lines = []
    for pid, sig in u.items():
        if sig is None:
            lines.append(f"- {pid}：量不到（没有读数签名，只能靠关掉它的对照）")
        else:
            used = "用上了" if any(sig.values()) else "没用上"
            lines.append(f"- {pid}：{used}（" + "，".join(f"{k} {v}" for k, v in sig.items()) + "）")
    return lines


# ---------------------------------------------------------------- 一览与入口


def table(doc: Mapping[str, Any], fires: Mapping[str, Mapping[str, Any]]) -> list[str]:
    runs = {str(r.get("id")): r for r in doc.get("runs") or []}
    out = ["| 件 | 类 | 现状 | 缺省 | 实战 | 模拟赛 |", "|---|---|---|---|---|---|"]
    for p in doc.get("pieces") or []:
        ev = p.get("evidence") or []

        def cell(kind: str, ev: list[Any] = ev) -> str:
            xs = [
                f"{e['run']}{e.get('verdict')}"
                + (f"（{e['ver']}）" if e.get("ver") else "")
                + (f"（关，对 {e['vs']}）" if e.get("vs") else "")
                for e in ev
                if runs.get(str(e.get("run")), {}).get("kind") == kind
            ]
            return " ".join(xs) or "—"

        on = is_on(p.get("switch"), fires)
        dflt = p.get("default") if on is None else ("on" if on else "off")
        ctl = p.get("control") or {}
        st = p["status"] + (f"（对照 {ctl['run']}，限 {ctl.get('by')}）" if ctl and p["status"] == "trial" else "")
        out.append(f"| {p['id']} | {p['class']} | {st} | {dflt} | {cell('real')} | {cell('sim')} |")
    rules = doc.get("rules") or {}
    trial_on = sum(
        1
        for p in doc.get("pieces") or []
        if p.get("class") == "能力" and p.get("status") == "trial" and p.get("default") == "on"
    )
    out.append("")
    out.append(
        f"名额：缺省开着、在试用的能力 {trial_on} / {rules.get('trial_cap')}；到期场数 {rules.get('trial_runs')}"
    )
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="liangju.cunwang", description="存亡账（焚决 23）")
    ap.add_argument("--ledger", type=Path, default=LEDGER)
    ap.add_argument("--root", type=Path, default=ROOT)
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="CI：八条规则，不过就非零退出")
    mode.add_argument("--usage", type=Path, help="一场的运行流水（.jsonl）：各件用没用")
    ap.add_argument("--events", type=Path, help="与 --usage 一起：这道题存下来的事件（JSON 列表，或 {events: [...]}）")
    a = ap.parse_args(argv)
    doc = read_json(a.ledger)
    if a.usage:
        raw = read_json(a.events) if a.events else []
        evs = raw["events"] if isinstance(raw, dict) else raw
        print("\n".join(usage_lines(usage(read_jsonl(a.usage), doc, evs))))
        return 0
    fires = active(a.root)
    if a.check:
        errs = [*check(doc, fires), *check_kept(doc, a.root)]
        for e in errs:
            print(f"存亡账：{e}", file=sys.stderr)
        if not errs:
            print("存亡账：八条规则全过")
        return 1 if errs else 0
    print("\n".join(table(doc, fires)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
