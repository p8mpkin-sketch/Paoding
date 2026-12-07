"""试火台（现行设计 4.5、4.6、6.4；第 1 步的 1g）：读一个登记好的批次头，把各条臂在每道题上跑起来，整理成题次
记录，交给盲判，出汇总；带计划的批次另写出一份试火记录。

它是量具，在引擎之外：不 import 任何组件，也不改引擎的任何东西。它对引擎做的事与人在界面上开一道题相同：经 HTTP
向一个已经起好的分析实例上传快照的归档、开题、等它交付，然后只读地取回事件、预算视图与回答。

    python -m liangju.shihuotai run --batch <批次目录> --questions questions.json --config <引擎用的配置文件> \\
        --instance <地址>,<数据目录>[,<令牌文件>] [--arm F=<地址>,<数据目录>[,<令牌文件>]]... \\
        [--yuanxing yuanxing.json] [--reuse B=<来源批次目录>@<功法摘要>]... \\
        [--judge judge.json] [--mode dry_run|formal] [--usd 20] [--total-usd 总额] [--watchdog-s 秒] \\
        [--limit-usd F=<美元>]
    python -m liangju.shihuotai record --batch <批次目录> --questions questions.json --plan plan.json \\
        --out record.json [--reading 维名=统计]...

**各条臂怎么跑。** 批次头里登记了哪些臂就跑哪些臂，角色由批次头定：

- 我们自己的系统这几条臂（本火、同火对照、合火、异火单炼）各对着一个分析实例。换功法就是换实例：那条臂的实例
  由人用它的功法起好，用 `--arm 臂名=…` 指给试火台；没有另指的臂用 `--instance` 那一个（起点轮的本火与同火对照
  就是同一个实例）。每个题次开题时的功法摘要由实例记在事件里，试火台读回、写进题次记录。
- 原形臂经原形适配去跑（`python -m paoding_eval.yuanxing run`，另起一个进程，不 import）。`--yuanxing` 给一份
  设置：镜像、上游地址、放密钥的环境变量名。批次头里要已经带着冒烟记录的摘要（登记时核过）。

**排队。** 每道题、每一次、各条臂挨着排，下一次换一条臂打头（两条臂交替排队），并行的路数取批次头里登记的。
题号由批次号、臂、题、第几次定死，所以断了可以接着跑：跑完的不重跑（`runs.json`）。

**跑之前核对。** 凡是开跑之前已经知道的，都在花钱之前查：批次头在、还没有记过结束；每条臂都有去处；题集文件的
摘要与批次头登记的相同、每道题的快照目录都在、子问清单都有；各个实例都连得上；给了盲判就先过它的门（模型与各臂
不同、与计划登记的相同、自检记录合格；没有自检记录就先跑自检）；要复用的臂三样都对得上。

**跑的时候核对。** 每个题次读回的模型标识要与登记的相同：不同的那个题次作废、重跑一次；重跑仍然不同，整条臂
不符，试火中止。每个题次有看门狗的时限（批次头里的，没有计划时用 `--watchdog-s`）：到了记「看门狗」，这个题次
不过线。

**试火的账（K2b-2，现行设计 4.6）。** 这一批花掉的每一分钱都进批次目录的 `ledger.json`：收下的题次、读回的模型
不符而作废重跑的那一次、试火中止时停掉的在途题次，各记一笔（折算，一律高峰价，与题次记录同一个算法）。

带计划的批次，开一个题次之前先在账上预留它的上限（开题时给实例的那个数，P9 算出的每题上限）：已花、在途的
预留与这一个的上限加起来超过总上限，就不开；有在途的先等它们记了账再试，没有在途的仍放不下，试火中止，结局
未判（账在开题之前就拒）。各题次各自的花费由实例的预算账与端点代理的硬顶管住，所以这一批的花费不超过总上限
加上各题次超出自己上限的那一点（引擎一侧至多一次调用的输出，K2b-1）。已花超过总上限时同样中止。

没有计划的批次（起点轮）每题次的上限是占位的（`--usd`，缺省 20 美元），按它预留会把一批早早拦停，所以不预留：
`--total-usd` 给的总额照旧是「花到了就不再开新的题次」，不给就没有总额（账照记）。

**到时停题。** 题次到了时限，试火台把实例上的那道题停掉，两道闸：试火台以人的令牌提交一条关题（`close_problem`，
理由 `shihuotai:watchdog`），实例看到题已关就叫停在途的会话；开题时写给实例的墙钟（`wall_for`）兜底，人关不掉的
题（四顾清单非空）由实例的哮天犬到墙钟关。停住有两种：题关了、没有在途的租约；或者题已经交付、没有在途的会话、
在实例上等人（这种要人去关，屏幕与汇总报出来）。核实一直等到墙钟再加 `STOP_WAIT_S`；关题被拒不算停失败。
试火中止时（总上限、整条臂不符、人按了中止）立刻去停每个正在跑的题次，不等
墙钟。时限到之前见到交付的收，到了还没见到的记「看门狗」、不收回答。停不住的三种记「停失败」：试火台不中止，
题次照样记「看门狗」，花费标成下限（`cost_is_floor`），屏幕与汇总各报一行请人手工停；接着跑之前先把它们再核一遍，
仍停不住就不开新的题次。实例的单题墙钟硬顶比要的墙钟低，开第一道题就照实例的原话拒绝，不截短墙钟。每一次停都
记进批次目录的 `stops.json`。中止时停掉的题次不出题次记录，接着跑时另开一道新题（题号带 `-s<第几回>`）。

**金丝雀（9.3）。** 档号写作 canary 的计划登记出来的批次是金丝雀的批次：只有它可以换一个臂名来复用
（`--reuse F:B1=…` 安慰剂的合火复用同火对照，`--reuse A0:B=…` 封顶的原形臂拿本火充当）。`record --reading
维名=统计` 把试火台自己算得出的各臂读数写进记录；记录里的 `bench` 是这一版试火台的标识。`--limit-usd 臂名=美元`
把一条臂每个题次的预算单独压低（封顶那一只的限制），也只有金丝雀的批次可以。

**复用（4.6，N11）。** `--reuse 臂=来源批次目录@摘要`：这条臂不跑，从来源批次搬题次记录。我们自己的臂按「功法
摘要、题集摘要、模型」三样核，原形臂按「对象版本、题集摘要、模型」核（`@` 后面给现在的功法摘要或对象版本）：
来源批次的题集摘要、那条臂登记的模型与版本、它每一个题次记录里的功法摘要（原形臂是程序的版本），有一样不同
就拒绝。复用了什么、来自哪个批次，写进批次头的 `reused`，试火记录与汇总里都有。

**试算模式与正式模式。** 分析实例的正式模式在交付之后等人确认，无人值守的一轮跑不下去；缺省用试算模式开题。
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import io
import json
import math
import re
import shutil
import subprocess
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from liangju import huizong, jiage, mangpan, pici, tici
from liangju.common import Refused, read_json, sha, write_json
from liangju.model import JudgeModel

ENGINE_ROLES = ("benhuo", "tonghuo", "hehuo", "yihuo")
INTAKE_MEDIA = "application/vnd.paoding.fenjue.intake+json"  # 立项单的媒体类型（与引擎那边的同一个字符串）
MODES = ("dry_run", "formal")
YUANXING_KEYS = ("image", "upstream", "key_env")  # 原形臂的设置里必填的；另可给 program、transport
POLL_S = 5.0
STOP_WAIT_S = 60.0  # 提交关题之后核实停住，最多等这么久：实例自己收尾至多 30 秒，留一倍余量
STOP_POLL_S = 1.0
# 「交付后等人」要稳住这么久才算：交付之后、没有在途的会话，并且这段时间里实例没有再派会话
STOP_SETTLE_S = 5.0
STOP_HTTP_S = 30.0  # 停题时对实例的每一次调用等多久算不应答
# 开题时写给实例的墙钟（`budget.wall_s`）只做兜底：试火台自己的时限到了先停；试火台停不住的（例如开放道上扩过权、
# 四顾清单非空，人关题要逐条确认），实例的哮天犬到墙钟终止在途会话并关题，不受四顾确认的约束。墙钟不能抢在
# 试火台前头：哮天犬在墙钟用到 INSTANCE_SOFT_LINE 时就叫会话收尾交付，所以墙钟取「时限加余量」除以这个比例
# 实例哮天犬的软线（watchdog/dog.py 的 SOFT_LINE）。量具不 import 组件，这里抄一个数；两处一改就红的是
# tests/integration/test_shihuotai_stop.py 的 test_the_soft_line_copied_here_is_the_instance_watchdog_s
INSTANCE_SOFT_LINE = 0.9
WALL_MARGIN_S = 120.0  # 实例开题计时早于试火台开始等，再加轮询的间隔：给墙钟留的余量
ABORT_WHYS = ("total-cap", "abort", "interrupt")  # 试火中止时去停在途题次的三种理由
LEDGER_FILE = "ledger.json"  # 试火的账：这一批花掉的每一笔（K2b-2）
DEFAULT_WATCHDOG_S = 3600.0
DEFAULT_USD = 20.0  # 〔占位〕没有计划的批次每个题次的预算（美元）；带计划的批次用计划里的每题上限
SAFE = re.compile(r"[^a-z0-9-]+")


@dataclass(frozen=True)
class Instance:
    """一个已经起好的分析实例：地址、数据目录（导出在它下面）、人的令牌。"""

    url: str
    home: Path
    token: str

    @classmethod
    def parse(cls, spec: str) -> Instance:
        parts = spec.split(",")
        if len(parts) not in (2, 3) or not all(p.strip() for p in parts):
            raise Refused(f"实例写成 <地址>,<数据目录>[,<令牌文件>]：{spec}")
        home = Path(parts[1]).expanduser()
        token_file = Path(parts[2]).expanduser() if len(parts) == 3 else home / "human.token"
        if not token_file.is_file():
            raise Refused(f"读不到实例的令牌文件：{token_file}")
        return cls(parts[0].rstrip("/"), home, token_file.read_text(encoding="utf-8").strip())


def _http(inst: Instance, path: str, body: Any = None, raw: bytes | None = None, timeout: float = 120) -> Any:
    """对实例的一次调用。不带 body 与 raw 是 GET；raw 是 PUT 一个 Blob；body 是 POST 一个 JSON。"""
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(  # noqa: S310  只连人给的实例地址
        inst.url + path,
        data=data,
        method="GET" if data is None else ("PUT" if raw is not None else "POST"),
        headers={
            "Content-Type": "application/octet-stream" if raw is not None else "application/json",
            "Authorization": f"Bearer {inst.token}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise Refused(f"实例 {inst.url} 拒绝了 {path}：{e.code} {e.read().decode('utf-8', 'replace')[:300]}") from None
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise Refused(f"实例 {inst.url} 连不上或回的不是 JSON（{path}）：{type(e).__name__}: {e}") from None


# ---------------------------------------------------------------- 排队


@dataclass(frozen=True)
class Job:
    arm: str
    question: str
    rep: int

    @property
    def key(self) -> str:
        return f"{self.arm}/{self.question}/{self.rep}"


def queue(questions: list[str], arms: list[str], runs: int) -> list[Job]:
    """每道题、每一次，各条臂挨着排；下一次换一条臂打头（两条臂交替排队），哪条臂都不总在前面。"""
    out, turn = [], 0
    for q in questions:
        for rep in range(1, runs + 1):
            order = arms[turn % len(arms) :] + arms[: turn % len(arms)]
            out += [Job(arm, q, rep) for arm in order]
            turn += 1
    return out


def pid_of(batch_id: str, job: Job, nth: int = 1, again: int = 0) -> str:
    """这个题次在实例上的题号：由批次号、臂、题、第几次定死；作废重跑的那一次带上 r2。试火中止时在途的题被
    停掉了，接着跑时要另开一道：`again` 是这个题次此前被这样停过几回，带上 s<几>。"""
    base = SAFE.sub("-", f"{batch_id}-{job.arm}-{job.question}-{job.rep}".lower()).strip("-")
    tail = hashlib.sha256(f"{batch_id}|{job.key}".encode()).hexdigest()[:6]  # 清洗之后撞名的也分得开
    return f"{base[:48]}-{tail}" + (f"-r{nth}" if nth > 1 else "") + (f"-s{again}" if again else "")


def archive(snapshot: Path) -> bytes:
    """快照目录打成一份归档。同样的内容每次打出来逐字节相同：按名字排序，不带时间、属主与权限的差别。"""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz", compresslevel=6, format=tarfile.PAX_FORMAT) as tar:
        for p in sorted(snapshot.rglob("*")):
            if p.is_symlink() or not (p.is_file() or p.is_dir()):
                continue
            info = tarfile.TarInfo(str(Path("snapshot") / p.relative_to(snapshot)))
            info.mtime, info.uid, info.gid, info.uname, info.gname = 0, 0, 0, "", ""
            if p.is_dir():
                info.type, info.mode = tarfile.DIRTYPE, 0o755
                tar.addfile(info)
            else:
                data = p.read_bytes()
                info.size, info.mode = len(data), 0o644
                tar.addfile(info, io.BytesIO(data))
    raw = bytearray(buf.getvalue())
    raw[4:8] = b"\x00\x00\x00\x00"  # gzip 头里的时间
    return bytes(raw)


# ---------------------------------------------------------------- 我们自己的臂：在实例上开题、等交付


def wall_for(watchdog_s: float) -> int:
    """开题时写给实例的墙钟（秒）：试火台的时限加余量，再除以实例的软线，保证实例的收尾提醒与关题都在试火台的
    时限之后。"""
    return math.ceil((float(watchdog_s) + WALL_MARGIN_S) / INSTANCE_SOFT_LINE)


def open_problem(inst: Instance, pid: str, text: str, snapshot: bytes, usd_milli: int, mode: str, wall_s: int) -> None:
    """与人开一道方案分析相同的几步：上传归档、登记立项单、开题。题面就是那道题的原文，不添任何做法上的提示。

    墙钟 `wall_s` 由 `wall_for` 算。实例的单题墙钟硬顶比它低时，实例拒开，这里照原话拒绝，不截短墙钟。"""

    def register(data: bytes, media: str, n: int) -> str:
        h = _http(inst, "/v1/blobs", raw=data)["hash"]
        body = {"problem_id": pid, "idem_key": f"in-{pid}-{n}", "hash": h, "size": len(data), "media_type": media}
        out = _http(inst, "/v1/artifacts", {**body, "class": "input"})
        if not out.get("ok"):
            raise Refused(f"实例没有收下材料（{pid}）：{json.dumps(out, ensure_ascii=False)[:300]}")
        return str(out["id"])

    aid = register(snapshot, "application/gzip", 1)
    intake = {
        "v": 1,
        "mode": mode,
        "statement": text.strip()[:1000],
        "sources": [{"no": 1, "form": "code", "via": "upload", "artifact": aid}],
        "requested_by": "shihuotai",
        "date": time.strftime("%Y-%m-%d"),
    }
    iid = register(json.dumps(intake, ensure_ascii=False).encode(), INTAKE_MEDIA, 2)
    st = text.strip().encode()
    h = _http(inst, "/v1/blobs", raw=st)["hash"]
    body = {
        "title": pid,
        "origin": {"statement_ref": "$0", "materials": [aid, iid]},
        "goal": {"statement": text.strip(), "accept": "open"},
        "scope": [{"resource": "workspace", "pattern": "", "actions": ["read", "write"], "risk": "r0"}],
        "budget": {"usd_milli": int(usd_milli), "wall_s": int(wall_s), "verify_share": 0.2, "bootstrap_share": 0.3},
        "env": {"base": "basic", "baseline_ref": "base@1"},
        "judges": [],
    }
    reg = {
        "op": "register_artifact",
        "body": {"hash": h, "size": len(st), "media_type": "text/plain; charset=utf-8", "class": "input"},
    }
    ops = [reg, {"op": "open_problem", "body": body}]
    out = _http(inst, "/v1/problems", {"id": pid, "idem_key": f"open-{pid}", "ops": ops})
    if not out.get("ok"):
        said = json.dumps(out, ensure_ascii=False)[:400]
        if "over_budget" in said and "wall_s" in said:
            raise Refused(
                f"实例的单题墙钟硬顶不够：试火台给每道题的墙钟是 {wall_s} 秒（时限的兜底，算法见 wall_for），实例拒开。"
                f"把实例设置里的单题墙钟硬顶调到不低于 {wall_s} 秒，或者把时限调短；试火台不截短墙钟。实例原话：{said}"
            )
        raise Refused(f"实例没有开出这道题（{pid}）：{said}")


def events_of(inst: Instance, pid: str, timeout: float = 120) -> list[dict[str, Any]]:
    got = _http(inst, f"/v1/problems/{pid}/events?after=0&limit=100000", timeout=timeout)
    if not isinstance(got, dict) or not isinstance(got.get("events"), list):
        raise Refused(f"实例 {inst.url} 回的事件没有 events 一栏（{pid}）：{json.dumps(got, ensure_ascii=False)[:200]}")
    return list(got["events"])


def in_flight(events: list[dict[str, Any]]) -> list[str]:
    """这道题还在途的租约：发过、还没有释放也没有过期的。租约的编号是发它的那条事件的序号（l_<序号>）。"""
    live: set[str] = set()
    for e in events:
        if e.get("kind") == "lease":
            live.add(f"l_{e.get('seq')}")
        elif e.get("kind") in ("release", "expire_lease"):
            live.discard(str((e.get("body") or {}).get("lease")))
    return sorted(live)


def _iso(epoch_s: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch_s))


def wall_at(events: list[dict[str, Any]]) -> float | None:
    """实例的墙钟最晚什么时候关这道题（秒，取实例事件上的时刻）：开题时刻加开题写的墙钟。走做完模型的题
    （开题事件里带 exec_model）墙钟到点只停会话、不关题，没有这一道兜底，回 None。"""
    opened = next((e for e in events if e.get("kind") == "open_problem"), None)
    if opened is None:
        return None
    body = opened.get("body") or {}
    wall, ts = (body.get("budget") or {}).get("wall_s"), opened.get("ts")
    if body.get("exec_model") or not isinstance(wall, (int, float)) or not isinstance(ts, (int, float)):
        return None
    return float(ts) / 1000 + float(wall)


def stop(
    inst: Instance,
    pid: str,
    why: str,
    *,
    to_wall: bool = False,
    wait_s: float | None = None,
    poll_s: float | None = None,
    settle_s: float | None = None,
) -> dict[str, Any]:
    """把实例上的一道题停掉，分两步：提交关题，核实停住。回这一次停的经过（写进题次记录的 `stop` 一栏）。

    核实：事件里有这道题的关题，并且没有在途的租约。关题被拒不等于停失败：被拒之后照样在 `wait_s`（60 秒）里
    接着核实，实例自己关了也算停住。`to_wall` 为真（到了试火台的时限）时，核实一直等到实例的墙钟（`wall_at`）再加
    `wait_s`：试火台关不掉的题（四顾清单非空），实例的哮天犬到墙钟会关。试火中止时不等墙钟，立刻停不住的记
    停失败并写明实例的墙钟最晚什么时候关它，接着跑之前再核一遍（`Runner.recheck`）。

    停住有两种，`ended` 写明是哪一种：closed 题关了，没有在途的租约；delivered_waiting 题没关，但已经交付、没有
    在途的会话，在实例上等人（开放道交付之后等人的时间不算墙钟，实例不会再关它，要等闲置期满或者人去关）。后一种
    要稳住 `settle_s` 才算。两种都不再花钱，都不算停失败。

    `result`：stopped 停住了；not_needed 去停的时候它已经停住了（两种之一）；failed 停失败，`failure` 是哪一种
    （unreachable 实例不应答或回的不对、refused 关题被拒而实例到最后也没关、still_running 关了但仍有在途的租约，
    或者没被拒、事件里却一直没有关题），`detail` 是原话。`closed_by` 是谁关的、理由、什么时候（取关题那条事件）。
    `late_delivery`：关题之前事件里落了交付（关题之后实例拒收交付，拒收不进事件，这一栏量不到）。
    这个函数自己不抛：停不停得住都要有一份经过。"""
    wait_s = STOP_WAIT_S if wait_s is None else wait_s
    poll_s = STOP_POLL_S if poll_s is None else poll_s
    settle_s = STOP_SETTLE_S if settle_s is None else settle_s
    began = time.monotonic()
    out: dict[str, Any] = {
        "asked": _iso(time.time()),
        "why": why,
        "result": "failed",
        "failure": None,
        "detail": "",
        "seconds": None,
        "late_delivery": False,
        "refused": None,
        "closed_by": None,
        "wall_at": None,
        "ended": None,
    }

    def end(result: str, failure: str | None = None, detail: str = "") -> dict[str, Any]:
        out.update(result=result, failure=failure, detail=detail, seconds=round(time.monotonic() - began, 1))
        return out

    idle_since: list[float] = []  # 看到「交付了、没关、没有在途的会话」的起点；中间一断就重来

    def settled(closed: bool, left: list[str]) -> str | None:
        """停住了没有：回 closed、delivered_waiting，或 None。"""
        if left:
            idle_since.clear()
            return None
        if closed:
            return "closed"
        if not out["late_delivery"]:
            return None
        if not idle_since:
            idle_since.append(time.monotonic())
        return "delivered_waiting" if time.monotonic() - idle_since[0] >= settle_s else None

    def look() -> tuple[bool, list[str], float | None]:
        events = events_of(inst, pid, STOP_HTTP_S)
        out["late_delivery"] = out["late_delivery"] or any(e.get("kind") == "deliver" for e in events)
        close = next((e for e in events if e.get("kind") == "close_problem"), None)
        if close is not None:
            actor = close.get("actor") or {}
            ts = close.get("ts")
            out["closed_by"] = {
                "actor": f"{actor.get('kind', '?')}:{actor.get('id', '?')}",
                "reason": str((close.get("body") or {}).get("reason") or ""),
                "at": _iso(float(ts) / 1000) if isinstance(ts, (int, float)) else None,
            }
        backstop = wall_at(events)
        out["wall_at"] = _iso(backstop) if backstop is not None else None
        return close is not None, in_flight(events), backstop

    try:
        closed, left, backstop = look()
        if closed and not left:
            out["ended"] = "closed"
            return end("not_needed")
        if not closed:
            body = {"reason": f"shihuotai:{why}"}
            ask = {"idem_key": f"stop-{pid}", "ops": [{"op": "close_problem", "body": body}]}
            got = _http(inst, f"/v1/problems/{pid}/proposals", ask, timeout=STOP_HTTP_S)
            if not (isinstance(got, dict) and got.get("ok")):
                out["refused"] = json.dumps(got, ensure_ascii=False)[:300]
        deadline = began + wait_s
        if to_wall and backstop is not None:
            deadline = max(deadline, time.monotonic() + (backstop - time.time()) + wait_s)
        while True:
            closed, left, backstop = look()
            how = settled(closed, left)
            if how is not None:
                out["ended"] = how
                return end("stopped")
            if time.monotonic() >= deadline:
                waited = round(time.monotonic() - began)
                later = f"；实例的墙钟最晚在 {out['wall_at']} 关它" if out["wall_at"] and not closed else ""
                if closed:
                    return end("failed", "still_running", f"关了题，等满 {waited} 秒仍有在途的租约 {left}")
                if out["refused"] is not None:
                    return end("failed", "refused", f"关题被拒：{out['refused']}；等满 {waited} 秒实例也没有关{later}")
                return end("failed", "still_running", f"提交关题之后等满 {waited} 秒，事件里仍没有这道题的关题{later}")
            time.sleep(max(0.0, min(poll_s, deadline - time.monotonic())))
    except Exception as e:  # noqa: BLE001  说好不抛：实例不应答、报错、回的形状不对，都记成一次停失败
        return end("failed", "unreachable", f"实例不应答或回的不对：{type(e).__name__}: {e}")


def wait(inst: Instance, pid: str, watchdog_s: float, halt: threading.Event, poll_s: float | None = None) -> str:
    """等这道题交付。回 delivered、watchdog（到了时限）或 halted（别处中止了）。"""
    deadline = time.monotonic() + watchdog_s
    poll_s = POLL_S if poll_s is None else poll_s
    while True:
        if any(e.get("kind") == "deliver" for e in events_of(inst, pid)):
            return "delivered"
        if halt.is_set():
            return "halted"
        if time.monotonic() >= deadline:
            return "watchdog"
        halt.wait(min(poll_s, max(0.0, deadline - time.monotonic())))


# ---------------------------------------------------------------- 原形臂：经原形适配


def yuanxing_argv(
    cfg: dict[str, Any], arm: dict[str, Any], snapshot: Path, qfile: Path, out: Path, **kw: Any
) -> list[str]:
    """起原形适配跑一个题次的那条命令。模型取这条臂登记的，读回的模型标识也要就是它（与我们自己的臂同一条规矩：
    上游会把别名解析成带日期的标识的话，登记时就填解析后的那个）。"""
    argv = [sys.executable, "-m", "paoding_eval.yuanxing", "run", "--image", str(cfg["image"])]
    argv += ["--model", str(arm["model"]), "--readback", str(arm["model"])]
    argv += ["--snapshot", str(snapshot), "--question-file", str(qfile), "--out", str(out)]
    argv += ["--upstream", str(cfg["upstream"]), "--key-env", str(cfg["key_env"])]
    argv += ["--timeout-s", str(kw["watchdog_s"]), "--cap-usd-milli", str(kw["usd_milli"])]
    for k in ("program", "transport"):
        if cfg.get(k):
            argv += [f"--{k}", str(cfg[k])]
    return argv


def run_yuanxing(argv: list[str], out: Path, watchdog_s: float) -> dict[str, Any] | None:
    """跑一个题次，回适配写下的那份记录（`<out>/<题次号>/run.json`）；拒跑或没写出记录回 None。"""
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    try:
        subprocess.run(argv, capture_output=True, timeout=watchdog_s + 600, check=False)  # noqa: S603
    except subprocess.TimeoutExpired:
        return None
    found = sorted(out.glob("yx-*/run.json"))
    return dict(read_json(found[0])) if len(found) == 1 else None


# ---------------------------------------------------------------- 跑之前核对


@dataclass
class Bench:
    batch_dir: Path
    batch: dict[str, Any]
    questions: dict[str, dict[str, Any]]
    instances: dict[str, Instance]  # 臂名 → 实例（我们自己的臂）
    yuanxing: dict[str, Any] | None
    reuse: dict[str, tuple[Path, str, str]]  # 臂名 → （来源批次目录，现在的功法摘要或对象版本，来源批次里的臂名）
    watchdog_s: float
    usd_milli: int
    total_cap: int | None
    mode: str
    limits: dict[str, int] = field(default_factory=dict)  # 臂名 → 这条臂每个题次的预算（毫美元）；只有金丝雀的批次有

    @property
    def wall_s(self) -> int:
        """开题时写给实例的墙钟：试火台时限的兜底（`wall_for`）。"""
        return wall_for(self.watchdog_s)

    @property
    def planned(self) -> bool:
        """带计划的批次：每题上限与总上限都取计划里的（P9），试火的账开题之前预留。"""
        return str(self.batch.get("plan_hash") or "无") != "无"

    @property
    def run_arms(self) -> list[str]:
        return [n for n in self.batch["arms"] if n not in self.reuse]


def _pairs(specs: list[str] | None, what: str) -> dict[str, str]:
    out = {}
    for s in specs or []:
        name, sep, rest = s.partition("=")
        if not sep or not name.strip() or not rest.strip():
            raise Refused(f"{what} 写成 臂名=…：{s}")
        out[name.strip()] = rest.strip()
    return out


def check_reuse(
    batch: dict[str, Any], name: str, source: Path, expect: str, src_name: str | None = None
) -> list[tici.Attempt]:
    """要复用的臂三样都对得上才搬（4.6）。回来源批次里这条臂的题次记录，臂名已经换成这一批的。

    `src_name` 是来源批次里的臂名，缺省与这一批的同名。不同名只给金丝雀用（安慰剂的合火复用同火对照，封顶的原形臂
    拿本火充当）：核的还是那三样，按来源那条臂的角色定核功法摘要还是对象版本。"""
    src_name = src_name or name
    if not (source / "batch.json").exists():
        raise Refused(f"复用 {name} 臂：来源批次 {source} 里没有批次头")
    src = read_json(source / "batch.json")
    arm, old = batch["arms"][name], (src.get("arms") or {}).get(src_name)
    if not isinstance(old, dict):
        raise Refused(f"复用 {name} 臂：来源批次 {src.get('id')} 里没有登记 {src_name} 臂")
    if src_name != name and not batch.get("canary"):
        raise Refused(f"复用 {name} 臂：换一条臂的名字来复用（{src_name}）只许金丝雀的批次这样做")
    mine, theirs = (batch.get("question_set") or {}).get("digest"), (src.get("question_set") or {}).get("digest")
    if not mine or mine != theirs:
        raise Refused(f"复用 {name} 臂：题集摘要不同（或有一边没有记），拒绝复用")
    if (arm["model"], arm["version"]) != (old.get("model"), old.get("version")):
        raise Refused(f"复用 {name} 臂：模型或版本标识与来源批次登记的不同，拒绝复用")
    rows = [dataclasses.replace(a, arm=name) for a in tici.load_all(source) if a.arm == src_name]
    if not rows:
        raise Refused(f"复用 {name} 臂：来源批次里没有 {src_name} 臂的题次记录")
    prototype = old.get("role") == "yuanxing"
    had = sorted({str((a.own.get("program") or {}).get("version")) if prototype else str(a.gongfa) for a in rows})
    if had != [expect]:
        what = "对象版本" if prototype else "功法摘要"
        raise Refused(f"复用 {name} 臂：来源批次的{what}是 {had}，现在的是 {expect}，拒绝复用")
    return rows


def preflight(a: argparse.Namespace) -> Bench:
    batch_dir, qpath = Path(a.batch), Path(a.questions)
    if not (batch_dir / "batch.json").exists():
        raise Refused(f"{batch_dir} 里没有批次头：先用 pici start 登记")
    batch = read_json(batch_dir / "batch.json")
    if batch.get("end"):
        raise Refused("这个批次已经记过结束：一个批次只跑一轮")
    if a.mode not in MODES:
        raise Refused(f"开题的模式只取 {MODES}")
    arms: dict[str, Any] = batch["arms"]
    questions = mangpan.load_questions(qpath)
    digest, count = pici.set_digest(read_json(qpath))
    reg = batch.get("question_set") or {}
    if reg.get("digest") and (reg["digest"], reg.get("count")) != (digest, count):
        raise Refused("题集文件的摘要或题数与批次头登记的不同：换了题集就要另登记一个批次")
    for qid, q in questions.items():
        if not Path(q["snapshot"]).is_dir():
            raise Refused(f"题 {qid} 的快照目录不在：{q['snapshot']}")

    reuse: dict[str, tuple[Path, str, str]] = {}
    for key, spec in _pairs(a.reuse, "--reuse").items():
        name, _, src_name = key.partition(":")
        source, sep, expect = spec.rpartition("@")
        if name not in arms or not sep or not source or not expect:
            raise Refused(
                f"--reuse 写成 臂名[:来源臂名]=<来源批次目录>@<功法摘要或对象版本>，臂要在批次头里：{key}={spec}"
            )
        check_reuse(batch, name, Path(source).expanduser(), expect, src_name or name)
        reuse[name] = (Path(source).expanduser(), expect, src_name or name)

    given = {n: Instance.parse(s) for n, s in _pairs(a.arm, "--arm").items()}
    stray = sorted(set(given) - set(arms))
    if stray:
        raise Refused(f"--arm 里的 {stray} 不在批次头登记的臂里")
    default = Instance.parse(a.instance) if a.instance else None
    instances: dict[str, Instance] = {}
    yuanxing = None
    for name, arm in arms.items():
        if name in reuse:
            continue
        if arm["role"] in ENGINE_ROLES:
            inst = given.get(name) or default
            if inst is None:
                raise Refused(f"{name} 臂没有去处：用 --instance 或 --arm {name}=… 指一个起好的分析实例")
            instances[name] = inst
        elif arm["role"] == "yuanxing":
            if (batch.get("yuanxing") or {}).get("stand_in"):
                raise Refused(
                    f"{name} 臂在这一批里是替身（本火充当原形）：只能用 --reuse {name}:<本火的臂名>=… 复用，不跑"
                )
            if not a.yuanxing:
                raise Refused(f"{name} 是原形臂：用 --yuanxing 给原形适配的设置（{YUANXING_KEYS}）")
            yuanxing = read_json(Path(a.yuanxing))
            lacks = [k for k in YUANXING_KEYS if not str((yuanxing or {}).get(k) or "").strip()]
            if lacks:
                raise Refused(f"原形适配的设置缺 {lacks}")
            if not isinstance(batch.get("yuanxing"), dict):
                raise Refused("批次头里没有原形适配的冒烟记录摘要：登记批次时用 --yuanxing-smoke 给")
        else:
            raise Refused(f"{name} 臂的角色 {arm['role']} 试火台不认识")
    for inst in {i.url: i for i in instances.values()}.values():
        if _http(inst, "/v1/health").get("ok") is not True:
            raise Refused(f"实例 {inst.url} 没有报正常")

    planned = str(batch.get("plan_hash") or "无") != "无"
    caps = batch.get("caps") or {}
    if planned and a.watchdog_s:
        raise Refused("带计划的批次，看门狗的时限用批次头里从计划带来的，不另给 --watchdog-s")
    if planned and a.usd:
        raise Refused("带计划的批次，每个题次的花费上限用计划里的，不另给 --usd")
    watchdog = batch.get("watchdog_s") or (float(a.watchdog_s) if a.watchdog_s else DEFAULT_WATCHDOG_S)
    per = caps.get("per_question_usd_milli") or int(float(a.usd or DEFAULT_USD) * 1000)
    total = caps.get("total_usd_milli")
    if getattr(a, "total_usd", None):
        if planned:
            raise Refused("带计划的批次，总花费上限用计划里的，不另给 --total-usd")
        total = int(float(a.total_usd) * 1000)
        if total <= 0:
            raise Refused("--total-usd 要是正数")
    if planned and total is not None and total < int(per):
        raise Refused(
            f"计划的总上限 {total} 毫美元连一个题次的上限 {per} 毫美元都放不下：开题之前在账上预留不出来，"
            "一个题次也开不了"
        )
    limits: dict[str, int] = {}
    for name, usd in _pairs(getattr(a, "limit_usd", None), "--limit-usd").items():
        if not batch.get("canary"):
            raise Refused("--limit-usd（单给一条臂压低每个题次的预算）只许金丝雀的批次用")
        if name not in instances:
            raise Refused(f"--limit-usd 里的 {name} 不是这一批要跑的、我们自己的臂")
        limits[name] = int(float(usd) * 1000)
        if not 0 < limits[name] < per:
            raise Refused(f"--limit-usd {name}：要是正数，并且低于这一批每个题次的上限（{per} 毫美元）")
    if a.judge:  # 盲判的门在花钱之前过：模型与各臂不同、与计划登记的相同、自检记录合格
        cfg = JudgeModel.load(read_json(Path(a.judge)))
        if cfg.name in {str(x.get("model") or "") for x in arms.values()}:
            raise Refused(f"盲判的模型 {cfg.name} 与某条臂的模型相同：盲判的模型必须与各臂不同")
        check = batch_dir / "selfcheck.json"
        if check.exists():
            answer = mangpan.qualify(batch.get("judge"), cfg, read_json(check))
            if not answer["ok"]:
                raise Refused(answer["reasons"][0])
    return Bench(
        batch_dir,
        batch,
        questions,
        instances,
        yuanxing,
        reuse,
        float(watchdog),
        int(per),
        total,
        a.mode,
        limits,
    )


# ---------------------------------------------------------------- 跑


class Aborted(Exception):
    """试火中止：整条臂读回的模型不符，或花费到了总上限。结局未判。"""


class Ledger:
    """试火的账（K2b-2）：这一批花掉的每一笔，与开题之前的预留。不是线程安全的，由 `Runner.lock` 管着。

    一笔是 `{"key", "arm", "pid", "kind", "cost_usd_milli", "floor"}`：`kind` 取 kept（收下的题次）、voided（读回
    的模型不符、作废重跑的那一次）、halted（试火中止时停掉的在途题次）；`floor` 为真时这笔只是下限（停失败，
    那道题可能还在花钱；或者花费没读到，记 0）。预留只在内存里：进程退出时在途的题次要么记了一笔，要么下回接着
    跑时照同一个题号等它（`Runner._engine` 先看实例上开没开过），跑完再记。原形适配拒跑、没写出记录的那一次
    花了多少不知道，不记（试火随之中止）。"""

    def __init__(self, path: Path, total: int | None, rows: dict[str, dict[str, Any]], *, reserving: bool) -> None:
        self.path, self.total, self.reserved, self.reserving = path, total, 0, reserving
        if path.exists():
            self.entries: list[dict[str, Any]] = list(read_json(path)["entries"])
        else:  # K2b-2 之前跑过的批次接着跑：账从收下的题次起，那时作废与中止时停掉的花费没有记，补不回来
            self.entries = [
                {
                    "key": r["key"],
                    "arm": r["arm"],
                    "pid": r.get("pid"),
                    "kind": "kept",
                    "cost_usd_milli": int(r.get("cost_usd_milli") or 0),
                    "floor": False,
                }
                for _, r in sorted(rows.items())
            ]

    @property
    def spent(self) -> int:
        return sum(int(e["cost_usd_milli"]) for e in self.entries)

    def reserve(self, cap: int) -> str | None:
        """开一个题次之前预留它的上限（带计划的批次）。放不下就回拒绝的原话，不预留。没有计划的批次不预留，
        只看已花到没到总额。"""
        if self.total is None:
            return None
        if not self.reserving:
            if self.spent >= self.total:
                return f"花费合计 {self.spent} 毫美元到了总上限 {self.total}：账说停，不再开新的题次"
            return None
        if self.spent + self.reserved + cap > self.total:
            return (
                f"账上放不下下一个题次：已花 {self.spent}、在途的预留 {self.reserved}、这一个的上限 {cap}，"
                f"合计超过总上限 {self.total} 毫美元：账说停，试火中止"
            )
        self.reserved += cap
        return None

    def release(self, cap: int) -> None:
        if self.reserving and self.total is not None:
            self.reserved -= cap

    def book(self, job: Job, pid: str | None, kind: str, cost: int, *, floor: bool = False) -> None:
        self.entries.append(
            {"key": job.key, "arm": job.arm, "pid": pid, "kind": kind, "cost_usd_milli": int(cost), "floor": floor}
        )
        write_json(self.path, {"v": 1, "total_usd_milli": self.total, "entries": self.entries})

    @property
    def over(self) -> bool:
        """账说停：带计划的批次已花超过了总上限；没有计划的批次花到了总额（与以前一样）。"""
        if self.total is None:
            return False
        return self.spent > self.total if self.reserving else self.spent >= self.total


def _floor(att: tici.Attempt) -> bool:
    """这个题次的花费只是下限：到时限去停而停失败，那道题可能还在花钱。"""
    return bool((att.stop or {}).get("cost_is_floor"))


def _fits(arm: dict[str, Any], seen: list[str]) -> bool:
    """读回的模型标识与登记的相同。没有一次调用的题次没有可读回的，不算不符（它本来就不过线）。"""
    return not seen or seen == [arm["model"]]


class Runner:
    def __init__(self, bench: Bench, prices: dict[str, Any]) -> None:
        self.b, self.prices = bench, prices
        self.path = bench.batch_dir / "runs.json"
        self.rows: dict[str, dict[str, Any]] = {r["key"]: r for r in read_json(self.path)} if self.path.exists() else {}
        self.lock, self.halt = threading.Lock(), threading.Event()
        self.settled = threading.Condition(self.lock)  # 有题次放出了预留：等着开题的再试一次
        self.why, self.code = "", ""
        self.stops_path = bench.batch_dir / "stops.json"  # 每一次去停一道题的经过：到时限的，中止时在途的
        self.stops: list[dict[str, Any]] = read_json(self.stops_path) if self.stops_path.exists() else []
        self.ledger = Ledger(bench.batch_dir / LEDGER_FILE, bench.total_cap, self.rows, reserving=bench.planned)
        self.archives: dict[str, bytes] = {}

    @property
    def spent(self) -> int:
        """这一批花掉的合计（折算）：试火的账上每一笔加起来，连同作废重跑的与中止时停掉的。"""
        return self.ledger.spent

    def abort(self, why: str, code: str = "abort") -> None:
        with self.lock:
            if not self.why:
                self.why, self.code = why, code
            self.halt.set()
            self.settled.notify_all()  # 等着预留的不再等

    def _stopped(self, job: Job, pid: str | None, where: str, st: dict[str, Any]) -> None:
        with self.lock:
            self.stops.append(
                {"key": job.key, "arm": job.arm, "question": job.question, "rep": job.rep, "pid": pid}
                | {"instance": where, **st}
            )
            write_json(self.stops_path, self.stops)
        if st["result"] == "failed":
            print(
                f"停失败：{job.key}（实例 {where}，题号 {pid}）：{st['detail']}。这道题可能还在跑、还在花钱，"
                "请到那个实例上手工停掉",
                file=sys.stderr,
            )

    def _engine(self, job: Job, nth: int) -> tuple[tici.Attempt | None, dict[str, Any]]:
        inst, q = self.b.instances[job.arm], self.b.questions[job.question]
        with self.lock:
            again = sum(s["key"] == job.key and s["why"] in ABORT_WHYS for s in self.stops)
        pid = pid_of(str(self.b.batch["id"]), job, nth, again)
        with self.lock:
            if job.question not in self.archives:
                self.archives[job.question] = archive(Path(q["snapshot"]))
            data = self.archives[job.question]
        began = time.monotonic()
        if not any(e.get("kind") == "open_problem" for e in self._events_or_none(inst, pid)):
            usd_milli = self.b.limits.get(job.arm, self.b.usd_milli)
            open_problem(inst, pid, str(q["text"]), data, usd_milli, self.b.mode, self.b.wall_s)
        state = wait(inst, pid, self.b.watchdog_s, self.halt)
        row: dict[str, Any] = {"pid": pid, "state": state, "seconds": round(time.monotonic() - began, 1)}
        st = None
        if state != "delivered":  # 到了时限，或试火中止时它还在跑：把实例上的这道题停掉，不让它接着花钱
            # 到时限的核实到实例的墙钟为止（试火台关不掉的，墙钟会关）；中止时立刻停，不等墙钟
            due = state == "watchdog"
            st = stop(inst, pid, "watchdog" if due else self.code or "abort", to_wall=due)
            self._stopped(job, pid, inst.url, st)
        if state == "halted":  # 中止时停掉的：不出题次记录，花掉的钱照样进账
            try:
                cost, unread = tici.cost_of(self.prices, events_of(inst, pid)), False
            except Refused:  # 读不到（实例不应答、价表里没有那个模型）：记 0、标成下限，汇总里报出来
                cost, unread = 0, True
            with self.lock:
                failed = (st or {}).get("result") == "failed"
                self.ledger.book(job, pid, "halted", cost, floor=failed or unread)
            return None, row
        events, budget, answer = tici.fetch(inst.url, pid)
        att = tici.from_export(
            inst.home / "analyses" / pid,
            events,
            budget,
            answer,
            arm=job.arm,
            question=job.question,
            rep=job.rep,
            prices=self.prices,
        )
        if state == "watchdog":
            att.status, att.answer = "watchdog", None  # 到了时限：不收之后才交出来的东西
            # 停失败的题可能还在跑：这里读到的花费是提交关题那一刻的数，之后涨的不在账里，标成下限
            att.stop = row["stop"] = {**(st or {}), "cost_is_floor": (st or {}).get("result") == "failed"}
        row["log_head"] = sha(events)
        return att, row

    @staticmethod
    def _events_or_none(inst: Instance, pid: str) -> list[dict[str, Any]]:
        try:
            return events_of(inst, pid)
        except Refused:
            return []  # 这道题还没有开过

    def _prototype(self, job: Job, nth: int) -> tuple[tici.Attempt | None, dict[str, Any]]:
        assert self.b.yuanxing is not None
        q, arm = self.b.questions[job.question], self.b.batch["arms"][job.arm]
        out = self.b.batch_dir / "yuanxing" / job.arm / job.question / f"{job.rep}" / f"try{nth}"
        qfile = out.parent / "question.txt"
        qfile.parent.mkdir(parents=True, exist_ok=True)
        qfile.write_text(str(q["text"]), encoding="utf-8")
        argv = yuanxing_argv(
            self.b.yuanxing,
            arm,
            Path(q["snapshot"]),
            qfile,
            out,
            watchdog_s=self.b.watchdog_s,
            usd_milli=self.b.usd_milli,
        )
        began = time.monotonic()
        rec = run_yuanxing(argv, out, self.b.watchdog_s)
        row: dict[str, Any] = {"pid": None, "state": "refused", "seconds": round(time.monotonic() - began, 1)}
        if rec is None:
            raise Aborted(f"原形适配没有跑成 {job.key}（拒跑或没写出记录）：条件不具备，试火中止")
        f = out / rec["task"] / "answer.md"
        att = tici.from_yuanxing(
            rec,
            f.read_text(encoding="utf-8") if f.exists() else None,
            arm=job.arm,
            question=job.question,
            rep=job.rep,
            prices=self.prices,
        )
        row.update(pid=rec["task"], state=rec["status"], log_head=rec["log_head"])
        if att.status == "watchdog":  # 原形臂不在实例上：到时限由适配自己结束它起的那个进程，这里只补上记录
            att.stop = row["stop"] = {
                "asked": None,
                "why": "watchdog",
                "result": "stopped",
                "failure": None,
                "detail": "原形臂：适配到时限终止了它自己起的那个进程；运行环境里的程序是靠那个进程退出时断网断掉的",
                "seconds": None,
                "late_delivery": False,
                "refused": None,
                "closed_by": None,
                "wall_at": None,
                "ended": "process_ended",
                "cost_is_floor": False,
            }
            self._stopped(job, rec["task"], "原形适配", att.stop)
        return att, row

    def _admit(self, cap: int) -> bool:
        """开一个题次之前在账上预留它的上限。放不下而有在途的题次，等它们记了账、放出预留再试（它们多半花不满
        自己的上限）；没有在途的仍放不下，账说停，试火中止。试火已经中止了回假。"""
        with self.settled:
            while not self.halt.is_set():
                refused = self.ledger.reserve(cap)
                if refused is None:
                    return True
                if not self.ledger.reserved:
                    break
                self.settled.wait(timeout=1.0)
            else:
                return False
        self.abort(refused, "total-cap")
        return False

    def _release(self, cap: int) -> None:
        with self.settled:
            self.ledger.release(cap)
            self.settled.notify_all()

    def one(self, job: Job) -> None:
        if self.halt.is_set() or job.key in self.rows:
            return  # 中止了不再开新的；跑完的不重跑
        arm = self.b.batch["arms"][job.arm]
        run = self._prototype if arm["role"] == "yuanxing" else self._engine
        cap = self.b.limits.get(job.arm, self.b.usd_milli)  # 开题时给这个题次的上限：开之前在账上预留它
        held = 0  # 先记账、后放预留，不留一段两头都不算的空当
        try:
            try:
                voided: list[dict[str, Any]] = []
                for nth in (1, 2):
                    if not self._admit(cap):
                        return
                    held = cap
                    att, row = run(job, nth)
                    if att is None:  # 中止时停掉的：花费在 _engine 里已经记了一笔
                        return
                    if _fits(arm, att.models_seen):
                        break
                    voided.append({"pid": row["pid"], "models_seen": att.models_seen})  # 这个题次作废，重跑一次
                    with self.lock:  # 作废的那一次花掉的钱照样进账
                        self.ledger.book(job, row["pid"], "voided", att.cost_usd_milli, floor=_floor(att))
                    self._release(held)
                    held = 0
                else:
                    seen = voided[-1]["models_seen"]
                    raise Aborted(f"{job.arm} 臂读回的模型标识是 {seen}，登记的是 {arm['model']}：整条臂不符")
            except (Aborted, Refused) as e:
                self.abort(str(e))
                return
            tici.save(self.b.batch_dir, att)
            with self.lock:  # 先记账再记跑完：两步之间断了，接着跑时这个题次照同一个题号取回、再记一笔（宁可多记）
                self.ledger.book(job, row["pid"], "kept", att.cost_usd_milli, floor=_floor(att))
                self.rows[job.key] = {
                    "key": job.key,
                    "arm": job.arm,
                    "question": job.question,
                    "rep": job.rep,
                    **row,
                    "status": att.status,
                    "cost_usd_milli": att.cost_usd_milli,
                    "voided": voided,
                }
                write_json(self.path, [self.rows[k] for k in sorted(self.rows)])
                over = self.ledger.over
        finally:
            if held:
                self._release(held)
        if over:
            how = "超过了总上限" if self.b.planned else "到了总上限"
            self.abort(f"花费合计 {self.spent} 毫美元{how} {self.b.total_cap}：账说停，试火中止", "total-cap")

    def recheck(self) -> None:
        """接着跑之前，先把上一回停失败、到现在还没有核过停住的题核一遍：还开着的再停一次；仍停不住就不开新的
        题次，说清是哪道、在哪个实例上。否则旧题还在花钱，新题又开了一道。"""
        by_url = {i.url: i for i in self.b.instances.values()}
        stuck = []
        for s in huizong.still_failed(self.stops):
            where = f"{s['key']}（实例 {s['instance']}，题号 {s['pid']}）"
            inst = by_url.get(str(s["instance"]))
            if inst is None:
                stuck.append(f"{where}：这一回没有指到那个实例，核不了")
                continue
            st = stop(inst, str(s["pid"]), "recheck")
            self._stopped(Job(s["arm"], s["question"], int(s["rep"])), str(s["pid"]), inst.url, st)
            if st["result"] == "failed":
                stuck.append(f"{where}：{st['detail']}")
        if stuck:
            raise Refused(
                "上一回停失败的题还停不住，不开新的题次："
                + "；".join(stuck)
                + "。到那个实例上手工停掉（或等实例的墙钟到点关掉）之后，原样再跑这条命令"
            )

    def run(self, jobs: list[Job], parallel: int) -> None:
        with ThreadPoolExecutor(max_workers=max(1, parallel)) as pool:
            futures = [pool.submit(self.one, j) for j in jobs]
            try:
                for f in futures:
                    f.result()
            except KeyboardInterrupt:  # 人按了中止：正在跑的题次各自去停实例上的题，停完才退出
                self.abort("人按了中止", "interrupt")


def carry(bench: Bench) -> list[dict[str, Any]]:
    """把要复用的臂的题次记录搬过来，回写进批次头的那几行。"""
    out = []
    for name, (source, expect, src_name) in sorted(bench.reuse.items()):
        rows = check_reuse(bench.batch, name, source, expect, src_name)
        for a in rows:
            if a.question in bench.questions:
                tici.save(bench.batch_dir, a)
        row = {"arm": name, "from": str(read_json(source / "batch.json").get("id")), "matched": expect}
        out.append(row if src_name == name else {**row, "source_arm": src_name})
    return out


def run(a: argparse.Namespace) -> int:
    bench = preflight(a)
    batch_dir = bench.batch_dir
    judge = ["--judge", str(a.judge)] if a.judge else []
    common = ["--batch", str(batch_dir), "--questions", str(a.questions), *judge]
    if a.judge and not (batch_dir / "selfcheck.json").exists():  # 自检先于各臂：过不了就不花各臂的钱
        if mangpan.main(["selfcheck", *judge, "--out", str(batch_dir / "selfcheck.json")]) != 0:
            raise Refused("盲判的自检没有通过：各臂不跑")
        preflight(a)
    reused = carry(bench)
    settings = {  # 这一轮是怎么摆的：以后照着复现（金丝雀的两台尤其要记）
        "mode": bench.mode,
        "wall_s": bench.wall_s,
        "instances": {n: {"url": i.url, "home": str(i.home)} for n, i in sorted(bench.instances.items())},
        "limits_usd_milli": dict(sorted(bench.limits.items())),
    }
    if reused != bench.batch.get("reused") or settings != bench.batch.get("run_settings"):
        bench.batch["reused"], bench.batch["run_settings"] = reused, settings
        write_json(batch_dir / "batch.json", bench.batch)
    jobs = queue(sorted(bench.questions), bench.run_arms, int(bench.batch.get("runs_per_question") or 2))
    runner = Runner(bench, jiage.load())
    runner.recheck()
    runner.run(jobs, int(bench.batch.get("parallel") or 4))
    done = sum(1 for j in jobs if j.key in runner.rows)
    print(
        f"跑完 {done}/{len(jobs)} 个题次，花费合计 {runner.spent} 毫美元（折算；试火的账上每一笔，连同作废重跑的与"
        f"中止时停掉的）；题次记录在 {batch_dir / 'attempts'}"
    )
    if runner.stops:
        print(stops_line(runner.stops))
    if runner.why:
        write_json(batch_dir / "aborted.json", {"why": runner.why, "done": done, "of": len(jobs)})
        raise Refused(f"试火中止，结局未判：{runner.why}。跑完的题次都留着；原因消除后原样再跑这条命令接着做")
    (batch_dir / "aborted.json").unlink(missing_ok=True)
    if pici.main(["end", "--batch", str(batch_dir), "--config", str(a.config)]) != 0:
        return 2
    if not a.judge:
        print("没有给盲判（--judge）：到这里为止。接着跑 mangpan judge、rejudge 与 huizong")
        return 0
    for step in ("judge", "rejudge"):
        more = ["--jobs", str(a.jobs)] if step == "judge" else []
        if mangpan.main([step, *common, *more]) != 0:
            raise Refused(f"盲判的 {step} 没有做成：题次记录都在，补上之后单独再跑这一步")
    return huizong.main(["--batch", str(batch_dir), "--questions", str(a.questions)])


def stops_line(stops: list[dict[str, Any]]) -> str:
    """屏幕上的那一行：到时限停下几个、中止时停下几个、到现在仍停失败的是哪几道（要人去手工停）。"""
    due = sum(s["why"] == "watchdog" for s in stops)
    halted = sum(s["why"] in ABORT_WHYS for s in stops)
    failed = huizong.still_failed(stops)
    waiting = huizong.left_waiting(stops)
    line = f"到时限去停的题次 {due} 个，试火中止时去停的在途题次 {halted} 个，停失败 {len(failed)} 个"
    if waiting:
        where = "；".join(f"{s['key']}（实例 {s['instance']}，题号 {s['pid']}）" for s in waiting)
        line += (
            f"。交付后在实例上等人的题 {len(waiting)} 道（不再跑、不再花钱，实例不会自己关，闲置满期限才关；"
            f"要清掉就到实例上确认关题）：{where}"
        )
    if failed:
        where = "；".join(f"{s['key']}（实例 {s['instance']}，题号 {s['pid']}）" for s in failed)
        line += f"：{where}。停失败的题可能还在跑，请手工停；它们的花费是提交关题那一刻读到的数，只是下限"
    return line


# ---------------------------------------------------------------- 试火记录（带计划的批次）

# 试火台自己的版本：出读数的这几个文件的内容摘要。记进试火记录（`bench`）。金丝雀是对着某一版试火台判对的，
# 试火台一改这个标识就变，原先的金丝雀结果就不再算数（9.3：每次改动试火台都要重跑）
BENCH_FILES = ("shihuotai.py", "tici.py", "huizong.py", "mangpan.py", "pici.py", "jiage.py", "common.py", "model.py")


def bench_version() -> str:
    here = Path(__file__).resolve().parent
    return "st-" + sha({name: sha((here / name).read_bytes()) for name in BENCH_FILES})[:16]


def _median(xs: list[float]) -> float | None:
    xs = sorted(xs)
    if not xs:
        return None
    mid = len(xs) // 2
    return xs[mid] if len(xs) % 2 else (xs[mid - 1] + xs[mid]) / 2


# 目标维之外，试火台自己从题次记录算得出的各臂读数。哪几维进记录由人在出记录时点名（`--reading 维名=统计`）：
# 维名要与炼档里预登记的一字不差，判定那一头不收没有预登记的维
STATS: dict[str, tuple[str, Any]] = {
    "passed": ("过线的题次数", lambda rows: sum(r.passed for r in rows)),
    "unfinished": ("没有跑完的题次数", lambda rows: sum(r.a.status != "finished" for r in rows)),
    "cost_median": ("每题次折算花费的中位数（毫美元）", lambda rows: _median([r.a.cost_usd_milli for r in rows])),
    "seconds_median": (
        "每题次用时的中位数（秒；有题次没有记用时就不出这个数）",
        lambda rows: None if any(r.a.elapsed_s is None for r in rows) else _median([r.a.elapsed_s for r in rows]),
    ),
}


def readings_of(per_arm: dict[str, list[huizong.Row]], dims: dict[str, str]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for dim, stat in dims.items():
        if stat not in STATS:
            raise Refused(f"读数 {dim} 要的统计 {stat} 试火台不会算：只有 {sorted(STATS)}")
        row = {arm: STATS[stat][1](rows) for arm, rows in sorted(per_arm.items()) if rows}
        lacks = sorted(arm for arm, v in row.items() if v is None)
        if lacks:
            raise Refused(f"读数 {dim}（{STATS[stat][0]}）在 {'、'.join(lacks)} 臂上算不出来：不估，这一维不要点")
        out[dim] = row
    return out


def build_record(
    batch_dir: Path, questions_path: Path, plan: dict[str, Any], dims: dict[str, str] | None = None
) -> dict[str, Any]:
    """照试火记录的形状（`paoding_fenjue/shihuo.py` 的 `RECORD_KEYS`）写出这一批。量具不 import 那个文件，
    两边由 tests/integration/test_shihuotai_record.py 对齐：这里写出的记录要被 `check_record` 收下。

    逐题次的结论取盲判的（答到、属实）加上「在预算内完成」，与汇总同一个算法；没有判过的题次不过线。"""
    batch = read_json(batch_dir / "batch.json")
    if batch.get("plan_hash") != sha(plan):
        raise Refused("这份计划不是这个批次登记的那一份（计划哈希对不上）")
    if not batch.get("end"):
        raise Refused("这个批次还没有记结束：跑完了才出试火记录")
    runs = {r["key"]: r for r in read_json(batch_dir / "runs.json")} if (batch_dir / "runs.json").exists() else {}
    index = {(i["arm"], i["question"], i["rep"]): i["blind"] for i in read_json(batch_dir / "index.json")}
    cap = (batch.get("caps") or {}).get("per_question_usd_milli")
    items, arms = [], {}
    per_arm: dict[str, list[huizong.Row]] = {}
    ledger = huizong.trial_ledger(batch_dir)
    huizong.check_booked(ledger, tici.load_all(batch_dir))  # 与汇总同一个算法：花费从账里取数
    for a in tici.load_all(batch_dir):
        blind = index.get((a.arm, a.question, a.rep))
        f = batch_dir / "verdicts" / f"{blind}.json"
        row = huizong.Row(a, read_json(f) if blind and f.exists() else None, bool(blind and f.exists()), cap)
        per_arm.setdefault(a.arm, []).append(row)
        ran = runs.get(f"{a.arm}/{a.question}/{a.rep}") or {}
        items.append(
            {
                "arm": a.arm,
                "q": a.question,
                "run": a.rep,
                "passed": row.passed,
                "cost_usd_milli": a.cost_usd_milli,
                "task": str(ran.get("pid") or a.own.get("task") or f"{a.arm}/{a.question}/{a.rep}"),
                "log_head": str(ran.get("log_head") or a.own.get("log_head") or sha(a.own)),
            }
        )
    for name, reg in batch["arms"].items():
        rows = per_arm.get(name, [])
        seen = sorted({m for r in rows for m in r.a.models_seen})
        prototype = reg["role"] == "yuanxing"
        # 原形臂记对象版本；金丝雀里拿本火充当的原形臂没有对象，记它的功法摘要
        marks = sorted(
            {str(((r.a.own.get("program") or {}).get("version") if prototype else None) or r.a.gongfa) for r in rows}
        )
        arms[name] = {
            "model": reg["model"] if seen in ([], [reg["model"]]) else "、".join(seen),
            "version": reg["version"],
            "digest": marks[0] if len(marks) == 1 and marks[0] != "None" else "",
        }
    want = len(batch["arms"]) * int(batch["runs_per_question"]) * int(batch["question_set"]["count"])
    complete = len(items) == want and not (batch_dir / "aborted.json").exists()
    judge = batch["judge"]
    floor = sorted(
        f"{a.arm}/{a.question}/{a.rep}" for a in tici.load_all(batch_dir) if (a.stop or {}).get("cost_is_floor")
    )
    said = f"到时限去停、没有停住的题次 {len(floor)} 个（{'、'.join(floor)}）"
    note = {"note": f"{said}：它们的花费是提交关题那一刻读到的数，是下限"} if floor else {}
    return {
        **note,
        "plan_hash": batch["plan_hash"],
        "purpose": "判定" if batch["purpose"] == "判定" else "试跑",
        "status": "complete" if complete else "aborted",
        "arms": arms,
        "questions": {"set": plan["questions"]["set"], "digest": batch["question_set"]["digest"]},
        "judge": {k: judge[k] for k in ("model", "version", "prompts")},
        "items": sorted(items, key=lambda x: (x["arm"], x["q"], x["run"])),
        "readings": readings_of(per_arm, dims or {}),
        "cost": {"total_usd_milli": sum(i["cost_usd_milli"] for i in items), **_spent(ledger)},
        "reuse": batch.get("reused") or [],
        "bench": bench_version(),
    }


def _spent(ledger: dict[str, Any] | None) -> dict[str, Any]:
    """试火记录里另报这一批实际花掉的（试火的账）：`total_usd_milli` 只是记录里各题次的合计（复用来的也在里面），
    作废重跑的与中止时停掉的不在里面。没有账的批次不报。"""
    if ledger is None:
        return {}
    by = {k: sum(int(e["cost_usd_milli"]) for e in ledger["entries"] if e["kind"] == k) for k in huizong.LEDGER_KINDS}
    floor = sum(bool(e.get("floor")) for e in ledger["entries"])
    split = {f"{k}_usd_milli": v for k, v in by.items()}
    return {"ledger": {"spent_usd_milli": sum(by.values()), **split, "floor": floor}}


def record(a: argparse.Namespace) -> int:
    doc = build_record(Path(a.batch), Path(a.questions), read_json(Path(a.plan)), _pairs(a.reading, "--reading"))
    write_json(Path(a.out), doc)
    print(
        f"试火记录写在 {a.out}：{len(doc['items'])} 个题次，状态 {doc['status']}，"
        f"花费合计 {doc['cost']['total_usd_milli']} 毫美元"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="liangju.shihuotai")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="照批次头把各条臂跑完，整理、盲判、汇总")
    for name in ("batch", "questions", "config"):
        r.add_argument(f"--{name}", required=True)
    r.add_argument("--instance", help="<地址>,<数据目录>[,<令牌文件>]：没有另指的臂都用它")
    r.add_argument("--arm", action="append", help="臂名=<地址>,<数据目录>[,<令牌文件>]：这条臂自己的实例，可重复")
    r.add_argument("--yuanxing", help="原形适配的设置文件")
    r.add_argument("--reuse", action="append", help="臂名=<来源批次目录>@<功法摘要或对象版本>，可重复")
    r.add_argument("--judge")
    r.add_argument("--jobs", default=4, help="盲判并行几路")
    r.add_argument("--mode", default="dry_run")
    r.add_argument("--usd", help="没有计划的批次：每个题次的预算（美元）")
    r.add_argument("--total-usd", help="没有计划的批次：这一轮的总花费上限（美元），到了就不再开新的题次")
    r.add_argument("--limit-usd", action="append", help="金丝雀的批次：臂名=<美元>，这条臂每个题次的预算压到这么低")
    r.add_argument("--watchdog-s", help="没有计划的批次：每个题次的时限（秒）")
    c = sub.add_parser("record", help="带计划的批次：写出试火记录")
    for name in ("batch", "questions", "plan", "out"):
        c.add_argument(f"--{name}", required=True)
    c.add_argument("--reading", action="append", help=f"维名=统计，可重复；统计取 {sorted(STATS)}")
    a = ap.parse_args(argv)
    try:
        return {"run": run, "record": record}[a.cmd](a)
    except Refused as x:
        print(f"拒绝：{x}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
