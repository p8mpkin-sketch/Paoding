"""批次头：一轮运行开始前与结束后各记一笔，汇总从这里取不由运行本身带出来的那几栏。

    python -m liangju.pici start --batch <批次目录> --id S0-1 --purpose 起点轮 --arms arms.json \
        --config <引擎配置文件> --set-code <题集代号> --set-source 手出 [--runs 2] [--parallel 4] [--watchdog-s …]
    python -m liangju.pici start --batch <批次目录> --id P-1 --purpose 判定 --plan <试火计划文件> \
        --questions <题集文件> --config <引擎配置文件>
    python -m liangju.pici digest --questions <题集文件>
    python -m liangju.pici end --batch <批次目录> --config <引擎配置文件>

`arms.json`：`{臂名: {"role": …, "model": …, "version": …, "endpoint": …, "sampling": {…}, "metering": …,
"price_table": …}}`。`role` 取 benhuo（本火）、tonghuo（同火对照）、hehuo（合火）、yihuo（异火单炼）、
yuanxing（原形）。任何一条臂的模型栏空着，`start` 拒绝登记。

带 `--plan` 时，计划的哈希、逐臂一栏、盲判一栏（模型、版本、三段提示词的版本、抽样量、每题次的盲判时限）、花费
上限、看门狗的时限、题集的代号、来源与每题跑几次都从计划文件里取，不另抄一份；题集文件的摘要与题数对着计划核。
凡是登记时已经知道的都在登记时核对（见 `from_plan`），对不上就不登记。这时 `--arms`、`--set-code`、`--set-source`、
`--runs` 可以不给；给了就与计划逐项核对。带计划的批次现在只认五个臂名（B、B1、A1、F、A0）。
没有计划的批次（起点轮）用 `--arms` 登记，盲判一栏是空的，时限写「无」。

用途是「判定」的批次必须给题集文件（`--questions`）。题集是生成器出的（题集文件里有 `generator` 一栏）时，还要用
`--anchor` 给出这一版生成器、这一份配额与人出的锚题集对过的记录（`python -m liangju.chuti anchor` 写的那一份），并且
是在噪声底之内的；没有就不登记。记录记进批次头，`judge` 与 `rejudge` 开判前再核一次。别的用途不查。

`start` 与 `end` 各记一次仓库的提交号、工作区是否干净、配置文件的摘要；两次不一样，汇总里「运行期间代码与配置是否
改动过」就是「是」。
"""

from __future__ import annotations

import argparse
import datetime
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from liangju import mangpan
from liangju.common import Refused, read_json, sha, write_json

ROOT = Path(__file__).resolve().parents[1]
ROLES = ("benhuo", "tonghuo", "hehuo", "yihuo", "yuanxing")
PURPOSES = ("起点轮", "中期旗帜", "判定")
ARM_FIELDS = ("role", "model", "version", "endpoint", "metering", "price_table")
# 带计划的批次：臂名与栏名都用试火计划的（`paoding_fenjue/shihuo.py`），角色由臂名定
PLAN_ROLES = {"B": "benhuo", "B1": "tonghuo", "A1": "yihuo", "F": "hehuo", "A0": "yuanxing"}
PLAN_ARM_FIELDS = ("model", "version", "endpoint", "sampling", "meter", "price_table")


# 原形适配的冒烟记录（评测台的 `paoding_eval/yuanxing.py` 写出）。量具不 import 评测台，这里照同样的规矩另核一遍；
# 两边由 tests/integration/test_yuanxing_smoke_agree.py 对齐
SMOKE_KIND = "yuanxing-smoke"
CANARY = "canary"  # 金丝雀的计划写的档号（与判定那一头合成金丝雀用的是同一个字）
ADAPTER_ID = re.compile(r"yx-[0-9a-f]{16}")
SMOKE_CONDITIONS = ("model", "answer", "usage", "unattended", "isolated", "clean")  # 现行设计 6.3 的六条


def _dict(x: Any) -> dict[str, Any]:
    return x if isinstance(x, dict) else {}


def smoke_lacks(record: Any, arm: dict[str, Any] | None = None) -> list[str]:
    """一份冒烟记录够不够让原形臂登记。回不够的理由；空表即够。

    六条逐条打了勾、用的是参照程序本身而不是替身、记了程序的版本号与冒烟用的模型；给了臂的登记时，冒烟用的模型要
    就是这条臂登记的模型，并且这条臂的说明栏（`what`）里要写着适配的标识（`yx-…`），与记录里的相同：那句话与启动
    方式由此进了计划哈希。「这一版适配是不是磁盘上现在这一版」量具核不了（不 import 评测台），由试火台在跑之前核。"""
    if not isinstance(record, dict) or record.get("kind") != SMOKE_KIND:
        return ["不是原形适配的冒烟记录"]
    out = []
    conditions: dict[str, Any] = _dict(record.get("conditions"))
    for i, c in enumerate(SMOKE_CONDITIONS, 1):
        got = conditions.get(c)
        if not isinstance(got, dict) or got.get("ok") is not True:
            out.append(f"第 {i} 条没有打勾")
    program: dict[str, Any] = _dict(record.get("program"))
    if program.get("stand_in") is not False:
        out.append("冒烟用的是替身，不是参照程序本身")
    if not str(program.get("version") or "").strip():
        out.append("没有记参照程序的版本号")
    model = str(record.get("model") or "").strip()
    if not model:
        out.append("没有记冒烟用的模型")
    adapter: dict[str, Any] = _dict(record.get("adapter"))
    if not str(adapter.get("id") or "").strip():
        out.append("没有记适配的标识")
    if arm is not None:
        if model and model != arm.get("model"):
            out.append(f"冒烟用的模型是 {model}，这条臂登记的是 {arm.get('model')}")
        named = ADAPTER_ID.findall(str(arm.get("what") or ""))
        if len(set(named)) != 1:
            out.append("这条臂的说明栏（what）里要写着适配的标识（yx-…，恰好一个）：那句话与启动方式要进计划")
        elif named[0] != adapter.get("id"):
            out.append(f"这条臂登记的适配是 {named[0]}，冒烟记录里的是 {adapter.get('id')}：要重新冒烟")
    return out


def yuanxing_ready(arms: dict[str, Any], record: Any, stand_in: bool = False) -> dict[str, Any] | None:
    """登记了原形臂就要有一份够格的冒烟记录（6.3：六条具备之前原形臂没有读数）。回记进批次头的那几项；没有原形臂回
    None。六条不具备时拒绝登记：把原形臂从这一批里拿掉再登记，那一批的原形门就是「未判」。

    金丝雀的批次（`stand_in`，计划里的档号是 `CANARY`）是唯一的例外：封顶那一只拿本火充当原形臂（9.3），不经适配，
    所以不要冒烟记录；批次头里写明是替身，这样的批次判不了任何一份真的炼档。"""
    names = sorted(n for n, a in arms.items() if a.get("role") == "yuanxing")
    if stand_in and names and record is None:
        return {"stand_in": True}
    if not names:
        if record is not None:
            raise Refused("这一批没有登记原形臂，不要给冒烟记录")
        return None
    if record is None:
        raise Refused(
            f"登记了原形臂（{'、'.join(names)}），要给原形适配的冒烟记录（--yuanxing-smoke）。"
            "六条还不具备的话，把原形臂从这一批里拿掉：那一批的原形门记未判"
        )
    for n in names:
        lacks = smoke_lacks(record, arms[n])
        if lacks:
            raise Refused(f"原形臂 {n} 还不能登记：{'；'.join(lacks)}")
    return {
        "smoke": sha(record),
        "adapter": record["adapter"]["id"],
        "program_version": record["program"]["version"],
        "model": record["model"],
    }


def stamp(config: Path, repo: Path = ROOT) -> dict[str, Any]:
    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True
        ).stdout.strip()

    return {
        "commit": git("rev-parse", "HEAD"),
        "dirty": bool(git("status", "--porcelain", "--untracked-files=no")),
        "config_digest": sha(config.read_bytes()),
    }


def check_arms(arms: dict[str, Any]) -> None:
    if not arms:
        raise Refused("一条臂都没有登记")
    for name, a in arms.items():
        missing = [k for k in ARM_FIELDS if not str(a.get(k) or "").strip()]
        if missing:
            raise Refused(f"臂 {name} 缺 {missing}：每条臂都要钉住模型，栏空着不登记")
        if a["role"] not in ROLES:
            raise Refused(f"臂 {name} 的 role 只取 {ROLES}")


def _plan_arms(plan: dict[str, Any]) -> dict[str, Any]:
    """计划里逐臂那一栏，换成批次头的样子：各栏原样照搬，只添上由臂名定的角色。"""
    arms = plan.get("arms")
    if not isinstance(arms, dict) or not arms:
        raise Refused("计划里没有逐臂一栏")
    out: dict[str, Any] = {}
    for name, a in arms.items():
        if name not in PLAN_ROLES:
            raise Refused(f"计划里的臂 {name} 不认识：臂名只取 {tuple(PLAN_ROLES)}")
        a = a if isinstance(a, dict) else {}
        missing = [k for k in PLAN_ARM_FIELDS if k not in a or (k != "sampling" and not str(a[k] or "").strip())]
        if missing or not isinstance(a.get("sampling"), dict):
            raise Refused(f"计划里 {name} 臂缺 {missing or ['sampling']}：每条臂都要钉住模型，栏空着不登记")
        out[name] = {"role": PLAN_ROLES[name], **{k: a[k] for k in ("what", *PLAN_ARM_FIELDS) if k in a}}
    return out


def _same_arms(given: Any, planned: dict[str, Any]) -> None:
    """另给了一份臂的登记时，与计划逐项核对：一边有一边没有，或六栏里任何一项不同，都拒绝。"""
    given = given if isinstance(given, dict) else {}
    if set(given) != set(planned):
        raise Refused(f"要登记的臂 {sorted(given)} 与计划里逐臂一栏 {sorted(planned)} 不一致")
    for name in sorted(planned):
        g = given[name] if isinstance(given[name], dict) else {}
        diff = [k for k in PLAN_ARM_FIELDS if k not in g or g[k] != planned[name][k]]
        if diff:
            raise Refused(f"{name} 臂的 {diff} 与计划里登记的不同：臂以计划为准，计划登记之后不改")


def _cap(x: Any) -> bool:
    return isinstance(x, int) and not isinstance(x, bool) and x > 0


def set_digest(questions: Any) -> tuple[str, int]:
    """题集的摘要与题数。摘要是题集文件内容（键排序、紧凑分隔的 JSON）的 sha256，与汇总里「题集摘要」是同一个数；
    试火计划的题集一栏里 `digest` 填的就是它（`python -m liangju.pici digest --questions <题集文件>`）。"""
    rows = questions.get("questions") if isinstance(questions, dict) else None
    if not isinstance(rows, list) or not rows:
        raise Refused("题集文件里没有题")
    return sha(questions), len(rows)


def _plan_set(plan: dict[str, Any], questions: Any, given: dict[str, Any]) -> dict[str, Any]:
    """题集的代号、来源、每题跑几次从计划里取；另给了就逐项核对。题集文件的摘要与题数也在这里对着计划核。"""
    raw = plan.get("questions")
    q: dict[str, Any] = raw if isinstance(raw, dict) else {}
    runs = q.get("runs")
    if any(not str(q.get(k) or "").strip() for k in ("set", "source", "digest")):
        raise Refused("计划里题集一栏不全：要有代号、来源与摘要")
    if isinstance(runs, bool) or not isinstance(runs, int) or runs <= 0:
        raise Refused("计划里没有写每条臂每道题跑几次")
    names = {"code": ("题集代号", q["set"]), "source": ("题集来源", q["source"]), "runs": ("每题跑的次数", runs)}
    for key, (zh, want) in names.items():
        got = given.get(key)
        if got is not None and str(got) != str(want):
            raise Refused(f"{zh}（{got}）与计划里登记的（{want}）不同：以计划为准，计划登记之后不改")
    if questions is None:
        raise Refused("带计划登记批次要给题集文件（--questions）：题集的摘要与题数在登记时对着计划核")
    digest, count = set_digest(questions)
    if digest != q["digest"]:
        raise Refused("题集文件的摘要与计划里登记的不同：这不是计划登记的那一套题")
    if count != q.get("count"):
        raise Refused(f"题集文件里有 {count} 道题，计划登记的是 {q.get('count')} 道")
    return {"question_set": {"code": q["set"], "source": q["source"], "digest": digest, "count": count}, "runs": runs}


def from_plan(
    plan: Any, arms: Any = None, questions: Any = None, given: dict[str, Any] | None = None
) -> dict[str, Any]:
    """带计划登记批次。凡是登记时已经知道的，都在这里核对，不等到花了钱再拒绝：

    - 计划盲判一栏里三段的版本与抽样量，要与现在磁盘上的尺子相同；
    - 花费上限两栏都要有，并且是正整数；看门狗的时限要有，并且是正数；
    - 逐臂一栏只有计划这一处来源：批次头里的臂从计划里取。另给了一份臂的登记（`arms`）就逐项核对，对不上就拒绝；
    - 盲判的模型与任何一条臂都不同；
    - 题集的代号、来源、每题跑几次从计划里取，另给了（`given`）就逐项核对；题集文件（`questions`）的摘要与题数
      要与计划登记的相同。

    带计划的批次现在只认五个臂名（`PLAN_ROLES`：B、B1、A1、F、A0），与判定函数的五条臂一一对应。第二对（另一个原形）
    来的时候要放开这张表，现在不放。

    跑完才知道的（读回的模型标识、功法摘要、花费合计）留在出记录时核。计划本身合不合规矩（上限是不是按规矩算出的、
    与炼档对不对得上）由登记计划的那一处查。"""
    judge = mangpan.plan_judge(plan)
    wrong = mangpan.ruler_matches(judge)
    if wrong:
        raise Refused(wrong[0])
    caps: dict[str, Any] = _dict(plan.get("caps"))
    if not _cap(caps.get("per_item_usd_milli")) or not _cap(caps.get("total_usd_milli")):
        raise Refused("计划里的花费上限缺了或不是正数：每题次上限与总上限都要有，登记时就要定下")
    watchdog = plan.get("watchdog_seconds")
    if isinstance(watchdog, bool) or not isinstance(watchdog, int | float) or watchdog <= 0:
        raise Refused("计划里没有看门狗的时限，或不是正数：它在计划里按规矩算出，登记时就要定下")
    planned = _plan_arms(plan)
    if arms is not None:
        _same_arms(arms, planned)
    same = sorted(n for n, a in planned.items() if a["model"] == judge["model"])
    if same:
        raise Refused(f"盲判的模型与 {'、'.join(same)} 臂相同：盲判的模型必须与各臂不同")
    qs = _plan_set(plan, questions, given or {})
    return {
        "question_set": qs["question_set"],
        "runs_per_question": qs["runs"],
        "plan_hash": sha(plan),
        "judge": judge,
        "arms": planned,
        "watchdog_s": float(watchdog),
        "caps": {
            "per_question_usd_milli": caps["per_item_usd_milli"],
            "total_usd_milli": caps["total_usd_milli"],
        },
    }


def start(a: argparse.Namespace) -> int:
    given = read_json(Path(a.arms)) if a.arms else None
    planned = None
    if a.plan:
        said = {"code": a.set_code, "source": a.set_source, "runs": a.runs}
        questions = read_json(Path(a.questions)) if a.questions else None
        planned = from_plan(read_json(Path(a.plan)), given, questions, said)
    if planned:
        arms = planned["arms"]
    elif given is None or not a.set_code or not a.set_source:
        raise Refused("没有计划的批次要用 --arms 登记各臂，并给出题集的代号与来源（--set-code、--set-source）")
    else:
        arms = given
        check_arms(arms)
    if planned and a.watchdog_s:
        raise Refused("带计划的批次，看门狗的时限从计划里取，不另给 --watchdog-s")
    if a.purpose not in PURPOSES:
        raise Refused(f"用途只取 {PURPOSES}")
    record = None
    if a.purpose == "判定":
        if not a.questions:
            raise Refused("用途是判定的批次要给题集文件（--questions）：题集的摘要记进批次头，开判前再核")
        record = read_json(Path(a.anchor)) if getattr(a, "anchor", None) else None
        why = mangpan.anchored(read_json(Path(a.questions)), record)
        if why:
            raise Refused(why)
    smoke = read_json(Path(a.yuanxing_smoke)) if getattr(a, "yuanxing_smoke", None) else None
    canary = bool(a.plan) and read_json(Path(a.plan)).get("dossier") == CANARY
    yuanxing = yuanxing_ready(arms, smoke, stand_in=canary)
    question_set = planned["question_set"] if planned else {"code": a.set_code, "source": a.set_source}
    if not planned and a.questions:  # 没有计划也给了题集文件：摘要与题数照样记下，开判前核
        digest, count = set_digest(read_json(Path(a.questions)))
        question_set = {**question_set, "digest": digest, "count": count}
    out = Path(a.batch) / "batch.json"
    if out.exists():
        raise Refused(f"{out} 已经在了：一个批次只登记一次")
    doc = {
        "v": 1,
        "id": a.id,
        "date": datetime.date.today().isoformat(),
        "purpose": a.purpose,
        "plan_hash": planned["plan_hash"] if planned else "无",
        "judge": planned["judge"] if planned else None,
        "question_set": question_set,
        "anchor": record,  # 生成的题集与锚对过的记录；人出的题集与别的用途是 None
        "runs_per_question": planned["runs_per_question"] if planned else int(a.runs or 2),
        "parallel": int(a.parallel),
        "watchdog_s": planned["watchdog_s"] if planned else (float(a.watchdog_s) if a.watchdog_s else None),
        "arms": arms,
        "unequal": [],
        "yuanxing_gate": (
            "未判：这一批没有跑原形臂"
            if not yuanxing
            else "替身：原形臂由本火充当，只验流程"
            if yuanxing.get("stand_in")
            else "可判"
        ),
        "yuanxing": yuanxing,  # 原形适配：冒烟记录的摘要、适配的标识、参照程序的版本；没有原形臂是 None
        "caps": planned["caps"] if planned else {"per_question_usd_milli": None, "total_usd_milli": None},
        "start": stamp(Path(a.config)),
        "end": None,
        "converted_to_dev": 0,
        "added_questions": 0,
        "set_judged_times": 0,
        "reused": [],
        "canary": canary,  # 金丝雀的批次：验的是试火台自己，判不了任何一份真的炼档
        "reconciliation": {},
    }
    write_json(out, doc)
    print(f"批次 {a.id} 已登记：{out}")
    return 0


def end(a: argparse.Namespace) -> int:
    f = Path(a.batch) / "batch.json"
    doc = read_json(f)
    if doc.get("end"):
        raise Refused("这个批次已经记过结束")
    doc["end"] = stamp(Path(a.config))
    write_json(f, doc)
    same = doc["end"] == doc["start"] and not doc["end"]["dirty"]
    print("运行期间代码与配置没有改动" if same else "注意：运行期间代码或配置改动过，汇总里会照实写")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="liangju.pici")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("start")
    for name in ("batch", "id", "purpose", "config"):
        s.add_argument(f"--{name}", required=True)
    for name in ("set-code", "set-source", "arms", "plan", "questions", "runs", "anchor", "yuanxing-smoke"):
        s.add_argument(f"--{name}")
    s.add_argument("--parallel", default=4)
    s.add_argument("--watchdog-s")
    e = sub.add_parser("end")
    e.add_argument("--batch", required=True)
    e.add_argument("--config", required=True)
    g = sub.add_parser("digest", help="题集的摘要与题数：计划的题集一栏照它填")
    g.add_argument("--questions", required=True)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "digest":
            digest, count = set_digest(read_json(Path(a.questions)))
            print(json.dumps({"digest": digest, "count": count}))
            return 0
        return {"start": start, "end": end}[a.cmd](a)
    except Refused as x:
        print(f"拒绝：{x}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
