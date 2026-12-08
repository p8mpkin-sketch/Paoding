"""pd：人的通道（§3.2 命令表的 M0 子集）。

    pd problem open <problem.yaml>
    pd status <pid>          pd report <pid>          pd readings（开放道读数表，与解出率分开）
    pd profile <pid> [--override <轴>=<值> --reason "<文本>"]
    pd hint add [--node <id>] "<文本>"      pd hint close <hid>
    pd approve <intent> [--yes]             pd deny <intent> --reason "<文本>"
    pd accept --confirm 四顾项[,…] [--ref 项=产物] [--note 项=文本] [--yes]   人工验收：清单逐条判过，四顾逐条确认
    pd reject --fail 项[,项…] --reason "<文本>" [--ref …] [--note …] [--yes]   拒收：列出不过的项，其余算过
    pd scope list    pd scope grant <申请> [--risk r1,…] [--yes]    pd scope deny <申请> --reason "<文本>"
    pd scope revoke <规则下标> --reason "<文本>"     运行时扩权（docs/design/runtime-grants/）
    pd kaiti "<原文>" [--answer …] [--strict] [--yes]   一句话开题（判不了的进开放道，直接开始；见 kaiti.py）
    pd close <pid> [--feedback adopted|rejected|none] [--reason "<文本>"] [--confirm 四顾项,…] [--yes]
                                            关题（开放道可带采纳与否；扩过权的要逐条确认四顾）
    pd follow-up <pid> "<追问>" [--add <美元>] [--add-tokens <个数>]
                                            开放道交付之后追问（剩余不够收尾时要 --add 追加预算；
                                            受限的是 token 时要 --add-tokens）
    pd halt <pid> [--reason "<文本>"]       开放道叫停：不再派新会话，在途的交出已有结果
    pd repin <pid> --to-jie N [--to-digest <摘要前缀>] --reason "<文本>"
                                            在跑的题改钉到存档里更低的一版功法，下一次派工起生效（体质修炼 003）
    pd settings show                        pd settings set <键路径> <值>
      例：开放道只读白名单 pd settings set grants.readonly_allow '[{resource: net, pattern: "docs.python.org:443"}]'
          模型档案按档案名写：pd settings set models.profiles.default.context_window 128000
          快照里还没有的节（lanes、grants、budget、net）照服务端的缺省读法补建，只多写这一项
    pd keys show    pd keys set <槽>（从标准输入读密钥）    pd keys clear <槽> | --all
    pd connector list    pd connector tasks <平台>    pd connector import <平台> <任务号> [--yes]   从平台导入

pid 取 --pid 或环境变量 PD_PROBLEM。数据目录取 --home 或 PD_HOME（g.sqlite 与 blobs/）。
读：本机打开图服务，回放数据目录里的日志。写：数据目录里有运行中的全栈（它拿着写者锁，见 live.py）就经它的 HTTP
交给它写，在途会话不用重启就看得见；没有才本机写。人的令牌同下。
settings、keys、connector 与 repin 走运行中的全栈的 HTTP（--url 或 PD_URL，缺省 http://127.0.0.1:8100）：钥匙环只在端点代理的
内存里（宪章 03 §4）。人的令牌取 PD_TOKEN，或 --token-file（缺省 <home>/human.token）。
输出遵守四语域标记、等级词表与判据徽章（render.py）。不存在人填画像三轴的入口：画像只能事后覆盖。
"""

from __future__ import annotations

import argparse
import copy
import getpass
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import yaml

from paoding_graph.contract import BlobStore, Config, GraphService, TokenRegistry, closeout_items, seen_card, views

from . import connector, kaiti, live, render, watch

HUMAN_TOKEN = "pd-local-human"


def default_judges() -> dict:
    """内建判官（异议 001 裁决：只有不含领域词的）。配置判官随 judgebox 落地后从 judges.d 读。"""
    return {
        "structure_check": {"version": "1", "grade": "advisory", "kind": "builtin", "max_cost": 0.0},
        "replay": {"version": "1", "grade": "decisive", "kind": "builtin", "max_cost": 0.01},
        "exact_match": {"version": "1", "grade": "decisive", "kind": "builtin", "max_cost": 0.0},
        "seal_check": {"version": "1", "grade": "decisive", "kind": "builtin", "max_cost": 0.0},
    }


class Local:
    def __init__(self, home: Path, actor: dict, judges: dict | None = None, token_file: str | None = None):
        home.mkdir(parents=True, exist_ok=True)
        self.home, self.actor, self.judges, self.token_file = home, actor, judges or default_judges(), token_file
        self.graph = self._open()
        self.via: str | None = None  # 这次有写交给了运行中的全栈：它的地址
        self.via_as: set[str] = set()  # 那些写在事件上的身份（全栈的人的令牌的那个人）
        self.blobs = BlobStore(home / "blobs")

    def _open(self) -> GraphService:
        reg = TokenRegistry()
        reg.issue(self.actor, HUMAN_TOKEN)
        return GraphService(self.home / "g.sqlite", Config(judges=self.judges), reg)

    def _catch_up(self) -> None:
        """日志里有本机还没回放的事件（全栈或别的 pd 写的）：重开一次，读到链头。"""
        if self.graph.events(after=self.graph.head(), limit=1):
            self.graph.log.close()
            self.graph = self._open()

    def submit(self, pid: str, idem: str, ops: list) -> dict:
        """写之前先试着拿数据目录的写者锁（live.py）：拿到即没有全栈在跑，本机写；全栈在跑就交给它写。
        不在运行中的图服务背后写：那样事件落了盘，它却要重启才看得见（提示不进在途会话，追问受理了却不动）。"""
        end = time.monotonic() + live.WAIT_S
        while True:
            with live.claim(self.home) as mine:
                if mine:
                    self._catch_up()
                    return self.graph.submit(HUMAN_TOKEN, pid, idem, ops)
            url = live.address(self.home)
            if url:
                head = self.graph.head()
                out = self._via(url, pid, idem, ops)
                self._catch_up()  # 全栈写下的事件读回来：调用方接着用 graph.state 报结果
                self.via = url
                self.via_as |= {
                    e["actor"]["id"] for e in self.graph.events(after=head) if e["actor"]["kind"] == "human"
                }
                return out
            if time.monotonic() >= end:  # 锁被占着，却找不到活着的全栈：不写
                raise SystemExit(f"[证据] 数据目录 {self.home} 的写者锁被占着，找不到运行中的全栈的地址：没有写")
            time.sleep(0.1)

    def _via(self, url: str, pid: str, idem: str, ops: list) -> dict:
        """同一批提议原样交给运行中的全栈：开题走开题的端点，其余走提议通道（与网页同一个 API）。"""
        try:
            r = Remote(url, _token(self.home, self.token_file))
        except OSError as e:
            raise SystemExit(
                f"[证据] 数据目录 {self.home} 有运行中的全栈（{url}），读不到人的令牌：{e}；没有写"
            ) from None
        try:
            if ops[-1]["op"] == "open_problem":
                code, out = r.call("POST", "/v1/problems", {"id": pid, "idem_key": idem, "ops": ops})
            else:
                code, out = r.call("POST", f"/v1/problems/{pid}/proposals", {"idem_key": idem, "ops": ops})
        except OSError as e:
            raise SystemExit(f"[证据] 数据目录 {self.home} 有运行中的全栈（{url}），但连不上：{e}；没有写") from None
        if "results" not in out:  # 服务层就拒了（令牌、形状、Blob 不在）：照内核结果的形状交回，调用方一样报
            return {"ok": False, "results": [{**out, "ok": False, "code": out.get("code") or f"HTTP {code}"}]}
        return out


def _input(local: Local, pid: str, path: Path) -> dict:
    data = path.read_bytes()
    h = local.blobs.put(data)
    return {
        "op": "register_artifact",
        "body": {"hash": h, "size": len(data), "media_type": "text/plain", "class": "input"},
    }


def _fail(out: dict) -> str:
    bad = [r for r in out["results"] if not r.get("ok")]
    return "；".join(f"{r.get('code')}：{r.get('detail', '')}" for r in bad) or "被拒"


def cmd_open(local: Local, a, w) -> int:
    path = Path(a.file)
    spec = yaml.safe_load(path.read_text(encoding="utf-8"))
    if "profile" in spec:
        w("[人] 拒绝：画像由图服务推出，题目文件里不接受 profile\n")
        return 2
    pid = spec["id"]
    base = path.parent
    ops = [_input(local, pid, base / spec["statement"])]
    ops += [_input(local, pid, base / m) for m in spec.get("materials", [])]
    body = {
        "title": spec["title"],
        "origin": {"statement_ref": "$0", "materials": [f"${k + 1}" for k in range(len(spec.get("materials", [])))]},
        "goal": spec["goal"],
        "scope": spec["scope"],
        "budget": spec["budget"],
        "env": spec["env"],
        "judges": spec["judges"],
    }
    out = local.submit(pid, f"pd-open:{pid}", ops + [{"op": "open_problem", "body": body}])
    if not out["ok"]:
        w(f"[证据] 开题被拒：{_fail(out)}\n")
        return 1
    w(f"[证据] 已开题 {pid}\n")
    w(render.profile(local.graph.state, pid))
    return 0


def _pid(a) -> str:
    pid = a.pid or os.environ.get("PD_PROBLEM")
    if not pid:
        raise SystemExit("需要 --pid 或环境变量 PD_PROBLEM")
    return pid


def _known(local: Local, pid: str, w) -> bool:
    if pid not in local.graph.state["problems"]:
        w(f"[证据] 没有题 {pid}\n")
        return False
    return True


def cmd_status(local: Local, a, w) -> int:
    pid = a.target
    if not _known(local, pid, w):
        return 1
    w(render.status(local.graph.state, pid, local.graph.budget(pid)))
    return 0


def cmd_readings(local: Local, a, w) -> int:
    """pd readings：开放道读数表（地图 Q35），与严格道的解出率分开。"""
    w(render.open_readings(views.open_readings(local.graph.state)))
    return 0


def cmd_report(local: Local, a, w) -> int:
    pid = a.target
    if not _known(local, pid, w):
        return 1
    w(render.report(local.graph.state, pid, local.graph.budget(pid)))
    return 0


def cmd_close(local: Local, a, w, read=input) -> int:
    """人关题。开放道（open-lane §3.5）：终态由图服务按交付算出（有回答或部分完成即 delivered），
    采纳与否是附加属性，不改终态。严格道的题照旧要经收尾四顾：这里只给开放道与已无四顾项的题用。"""
    pid = a.target
    if not _known(local, pid, w):
        return 1
    st = local.graph.state
    p = st["problems"][pid]
    if p.get("closed"):
        w(f"[证据] 题 {pid} 已关，终态 {render.terminal_phrase(st, pid)}\n")
        return 1
    is_open = p["goal"].get("accept") == "open"
    if a.feedback and not is_open:
        w("[人] --feedback 只用于开放道的题\n")
        return 2
    w(render.status(st, pid, local.graph.budget(pid)))
    if not a.yes and read("确认关题？输入 y 继续：").strip().lower() not in ("y", "yes", "是"):
        w("[人] 已放弃，没有关题\n")
        return 1
    body: dict = {}
    if a.feedback:
        body["feedback"] = a.feedback
    if a.reason:
        body["reason"] = a.reason
    items = [str(i["item"]) for i in closeout_items(st, pid)]
    if not is_open:
        body["seen"] = seen_card(st, pid, "closeout", pid)
    elif items:  # 开放道扩过权（地图 Q32）：与 pd accept 同法，四顾逐条确认并绑定所见的收尾卡
        confirmed = [x for x in (a.confirm or "").split(",") if x]
        missing = [x for x in items if x not in confirmed]
        if missing:
            w(f"[人] 四顾清单有未确认项：{'、'.join(missing)}；逐条看过之后用 --confirm {','.join(items)}\n")
            return 2
        body["closeout"] = items
        body["seen"] = seen_card(st, pid, "closeout", pid)
    out = local.submit(pid, f"pd-close:{pid}:{st['seq']}", [{"op": "close_problem", "body": body}])
    if not out["ok"]:
        w(f"[证据] 关题被拒：{_fail(out)}\n")
        return 1
    w(f"[证据] 已关题 {pid}，终态 {render.terminal_phrase(local.graph.state, pid)}\n")
    return 0


def cmd_follow_up(local: Local, a, w) -> int:
    """开放道的追问（地图 Q31）：回到求解，带着工作区与上一轮交付。
    seen 取此刻的链头：交付之后又有新的交付即 stale_view。"""
    pid = a.target
    if not _known(local, pid, w):
        return 1
    st = local.graph.state
    body: dict = {"text": a.text, "seen": {"seq": st["seq"]}}
    if a.add:
        body["budget_add_usd_milli"] = round(float(a.add) * 1000)
    if a.add_tokens:
        body["budget_add_tokens"] = int(a.add_tokens)
    # 幂等键里带上追问的内容：被拒之后在同一个链头上改了再提（例如补上追加的预算），是另一次提交，
    # 不该拿回上一次的拒绝
    what = hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:12]
    out = local.submit(pid, f"pd-follow:{pid}:{st['seq']}:{what}", [{"op": "follow_up", "body": body}])
    if not out["ok"]:
        code = _fail(out)
        hint = ""
        if "over_budget" in code and "token" in code:
            hint = "；用 --add-tokens <个数> 追加 token"
        elif "over_budget" in code and not a.add:
            hint = "；剩余不够这一轮收尾，用 --add <美元> 追加预算"
        w(f"[证据] 追问被拒：{code}{hint}\n")
        return 1
    w(f"[人] 已追问 {pid}，它会接着之前的工作区再做一轮\n")
    return 0


def cmd_halt(local: Local, a, w) -> int:
    """开放道叫停（地图 Q20、D12）：之后不再派新的求解会话；在途的收到收尾轮，一分钟内不交付就被终止。"""
    pid = a.target
    if not _known(local, pid, w):
        return 1
    body = {"reason": a.reason} if a.reason else {}
    out = local.submit(pid, f"pd-halt:{pid}:{local.graph.state['seq']}", [{"op": "halt", "body": body}])
    if not out["ok"]:
        w(f"[证据] 叫停被拒：{_fail(out)}\n")
        return 1
    w(f"[人] 已叫停 {pid}：在途的会话会先交出已有结果\n")
    return 0


def cmd_profile(local: Local, a, w) -> int:
    pid = a.target
    if not _known(local, pid, w):
        return 1
    if a.override:
        axis, _, value = a.override.partition("=")
        if not a.reason:
            w("[证据] 覆盖须写理由：--reason\n")
            return 2
        n = len(local.graph.state["problems"][pid].get("profile_overrides", []))
        out = local.submit(
            pid,
            f"pd-override:{pid}:{n}",
            [{"op": "profile_override", "body": {"axis": axis, "value": value, "reason": a.reason}}],
        )
        if not out["ok"]:
            w(f"[证据] 被拒：{_fail(out)}\n")
            return 1
    w(render.profile(local.graph.state, pid))
    return 0


def cmd_hint(local: Local, a, w) -> int:
    pid = _pid(a)
    if a.action == "add":
        body = {"text": a.text, **({"about": a.node} if a.node else {})}
    else:
        body = {"close": a.text}
    n = len(local.graph.state["hints"])
    out = local.submit(pid, f"pd-hint:{a.action}:{n}:{a.text}", [{"op": "hint", "body": body}])
    if not out["ok"]:
        w(f"[证据] 被拒：{_fail(out)}\n")
        return 1
    w(
        f"[证据] {'已加' if a.action == 'add' else '已关闭'} {out['results'][0]['id'] if a.action == 'add' else a.text}\n"  # noqa: E501
    )
    return 0


def cmd_decide(local: Local, a, w, decision: str, read=input) -> int:
    pid = _pid(a)
    st = local.graph.state
    if a.intent not in st["intents"] or st["intents"][a.intent]["problem_id"] != pid:
        w(f"[证据] 本题没有 {a.intent}\n")
        return 1
    w(render.approval_card(st, pid, a.intent))
    if decision == "deny":
        w(f"[人] 拒绝理由：{a.reason}\n")
    if not a.yes:
        ans = read("确认？输入 yes 继续：")
        if ans.strip() != "yes":
            w("[证据] 未确认，未提交\n")
            return 1
    out = local.submit(
        pid,
        f"pd-{decision}:{a.intent}:{st['seq']}",
        [
            {
                "op": "approve",
                "body": {
                    "intent": a.intent,
                    "decision": decision,
                    "seen": seen_card(st, pid, "approval", a.intent),
                    **({"reason": a.reason} if a.reason else {}),
                },
            }
        ],
    )  # seen 取自上面打印的那份快照（H2）
    if not out["ok"]:
        w(f"[证据] 被拒：{_fail(out)}\n")
        if any(r.get("code") == "stale_view" for r in out["results"]):
            w("[证据] 卡片在你查看之后已变化，未提交。最新的卡：\n")
            w(render.approval_card(local.graph.state, pid, a.intent))
        return 1
    w(f"[证据] 已{'批准' if decision == 'approve' else '拒绝'} {a.intent}\n")
    return 0


def cmd_scope(local: Local, a, w, read=input) -> int:
    """运行时扩权的人工一侧：列出申请、批或拒（带 seen，绑定所见）、撤销规则。"""
    pid = _pid(a)
    st = local.graph.state
    reqs = {k: v for k, v in st.get("scope_requests", {}).items() if v["problem_id"] == pid}
    if a.sub == "list":
        p = st["problems"].get(pid)
        if p is None:
            w(f"[证据] 没有任务 {pid}\n")
            return 1
        for k, r in enumerate(p["scope"]):
            mark = "已撤销" if "revoked" in r else ("扩权批准" if "granted" in r else "开题时")
            w(f"[证据] 规则 {k} {r['resource']} {r['pattern']} {','.join(r['actions'])} {r['risk']}（{mark}）\n")
        for rid in sorted(reqs, key=lambda x: reqs[x]["seq"]):
            w(render.scope_card(st, pid, rid))
        if not reqs:
            w("[证据] 没有扩权申请\n")
        return 0
    if a.sub == "revoke":
        body: dict = {"rule": int(a.target), "reason": a.reason}
        op = "revoke_scope"
    else:
        if a.target not in reqs:
            w(f"[证据] 本题没有扩权申请 {a.target}\n")
            return 1
        w(render.scope_card(st, pid, a.target))
        decision = "approve" if a.sub == "grant" else "deny"
        body = {"request": a.target, "decision": decision, "seen": seen_card(st, pid, "scope", a.target)}
        if a.reason:
            body["reason"] = a.reason
        if decision == "approve" and a.risk:
            body["risk"] = [x.strip() for x in a.risk.split(",")]
        op = "grant_scope"
    if not a.yes:
        ans = read("确认？输入 yes 继续：")
        if ans.strip() != "yes":
            w("[证据] 未确认，未提交\n")
            return 1
    # 被拒的结果同样按 idem_key 缓存：改正后重交必须换键（graph/SPEC.md 的调用方惯例），所以键里带上提交体的摘要
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:12]
    out = local.submit(pid, f"pd-scope-{a.sub}:{a.target}:{st['seq']}:{digest}", [{"op": op, "body": body}])
    if not out["ok"]:
        w(f"[证据] 被拒：{_fail(out)}\n")
        return 1
    verb = {"grant": "批准", "deny": "拒绝", "revoke": "撤销"}[a.sub]
    w(f"[证据] 已{verb} {a.target}\n")
    return 0


def _pairs(items: list[str] | None, w) -> dict[str, str] | None:
    out: dict[str, str] = {}
    for x in items or []:
        k, sep, v = x.partition("=")
        if not sep or not k.strip():
            w(f"[人] 格式是 项=值：{x}\n")
            return None
        out[k.strip()] = v
    return out


def cmd_accept(local: Local, a, w, decision: str, read=input) -> int:
    """人工验收（accept=human 的题）：打印清单与待验收的交付物，逐条组装 checks，seen 绑定这份快照。"""
    pid = _pid(a)
    st = local.graph.state
    if not _known(local, pid, w):
        return 1
    items = st["problems"][pid]["goal"].get("acceptance")
    if not items:
        w("[证据] 这个任务不由人验收：判定由判官给出\n")
        return 1
    refs, notes = _pairs(a.ref, w), _pairs(a.note, w)
    if refs is None or notes is None:
        return 2
    failed = {x.strip() for x in (a.fail or "").split(",") if x.strip()}
    ids = {i["id"] for i in items}
    unknown = sorted((failed | set(refs) | set(notes)) - ids)
    if unknown:
        w(f"[人] 清单里没有 {'、'.join(unknown)}（清单：{'、'.join(sorted(ids))}）\n")
        return 2
    if decision == "reject" and not failed:
        w("[人] 拒收要用 --fail 列出不过的项\n")
        return 2
    w(render.status(st, pid, local.graph.budget(pid)) if a.full else "")
    o = render.Out()
    render.acceptance(o, st, pid)
    w(o.text())
    checks = [
        {
            "id": i["id"],
            "verdict": "fail" if i["id"] in failed else "pass",
            **({"ref": refs[i["id"]]} if i["id"] in refs else {}),
            **({"note": notes[i["id"]]} if i["id"] in notes else {}),
        }
        for i in items
    ]
    body: dict = {"decision": decision, "checks": checks, "seen": seen_card(st, pid, "closeout", pid)}
    if decision == "accept":  # 四顾清单逐条确认（地图 Q21）：没列在 --confirm 里的项由内核指出
        body["closeout"] = [x.strip() for x in (a.confirm or "").split(",") if x.strip()]
    if a.reason:
        body["reason"] = a.reason
        w(f"[人] 理由：{a.reason}\n")
    if not a.yes:
        ans = read("确认？输入 yes 继续：")
        if ans.strip() != "yes":
            w("[证据] 未确认，未提交\n")
            return 1
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:12]
    out = local.submit(pid, f"pd-{decision}:{pid}:{st['seq']}:{digest}", [{"op": "accept", "body": body}])
    if not out["ok"]:
        w(f"[证据] 被拒：{_fail(out)}\n")
        if any(r.get("code") == "stale_view" for r in out["results"]):
            w("[证据] 收尾卡在你查看之后已变化，未提交，请重看后再判\n")
        return 1
    if decision == "accept":
        w(f"[证据] 已验收通过；终态 {render.terminal_phrase(local.graph.state, pid)}\n")
    else:
        w(f"[证据] 已拒收 {pid}：任务回到人介入，等新的交付物\n")
    return 0


# ---------- 设置与密钥：经 HTTP 找运行中的全栈 ----------


class Remote:
    def __init__(self, url: str, token: str):
        self.url, self.token = url.rstrip("/"), token

    def call(self, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.url + path, data=data, method=method)
        req.add_header("Authorization", f"Bearer {self.token}")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def put(self, path: str, data: bytes) -> tuple[int, dict]:
        req = urllib.request.Request(self.url + path, data=data, method="PUT")
        req.add_header("Authorization", f"Bearer {self.token}")
        req.add_header("Content-Type", "application/octet-stream")
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")


def cmd_repin(r: Remote, a, w) -> int:
    """在途降一阶（体质修炼 003 T4-4）：品阶按全栈的功法存档解析成摘要（同一阶有几版时用 --to-digest 前缀挑）。
    走全栈而不是本机图服务：只有组装根装载了功法存档，本机 pd 打开的图服务没有。"""
    code, evo = r.call("GET", "/v1/evolution")
    if code != 200:
        w(f"[证据] 读不到功法存档：HTTP {code}\n")
        return 1
    hits = [v for v in evo.get("archive") or [] if v["jie"] == a.to_jie and v["digest"].startswith(a.to_digest or "")]
    if len(hits) != 1:
        rows = "、".join(f"第 {v['jie']} 阶 {v['digest'][:12]}" for v in evo.get("archive") or []) or "（空）"
        what = "没有这一版" if not hits else f"第 {a.to_jie} 阶有 {len(hits)} 版，用 --to-digest 挑一版"
        w(f"[证据] {what}；存档里有：{rows}\n")
        return 2
    to = {"jie": hits[0]["jie"], "digest": hits[0]["digest"]}
    op = {"op": "repin", "body": {"to": to, "reason": a.reason}}
    body = {"idem_key": f"pd-repin:{a.target}:{to['digest']}:{a.reason}", "ops": [op]}
    code, out = r.call("POST", f"/v1/problems/{a.target}/proposals", body)
    if code != 200 or not out.get("ok"):
        w(f"[证据] 改钉被拒：{_fail(out) if out.get('results') else out.get('code') or code}\n")
        return 1
    w(f"[人] 已把 {a.target} 改钉到第 {to['jie']} 阶（{to['digest'][:12]}）：")
    w("下一次派工起生效，在跑的会话照原版本跑完这一轮\n")
    return 0


def _token(home: Path, token_file: str | None) -> str:
    """人的令牌：PD_TOKEN，或 --token-file（缺省 <home>/human.token，全栈起来时写下的那一份）。"""
    token = os.environ.get("PD_TOKEN", "").strip()
    if not token:
        tf = Path(token_file) if token_file else home / "human.token"
        token = tf.read_text(encoding="utf-8").strip()
    return token


def _remote(a) -> Remote:
    return Remote(a.url, _token(Path(a.home), a.token_file))


# 可缺的叶子：快照里没有也能 set（设置存储在写入时校验形状）。models.profiles.* 是任一个模型档案（按档案名或下标）
OPTIONAL_LEAVES = frozenset(
    {
        "grants.readonly_allow",
        "grants.statement",
        "grants.spans",
        "lanes.idle_close_days",
        "lanes.review",
        "lanes.exec_model",
        "models.routes.solve",
        "models.profiles.*.format",
        "models.profiles.*.context_window",
        "models.profiles.*.compact_at",
        "net.packages",
    }
)
# 可缺的整节：快照里没有这一节时，set 它里面的键会先把这一节按服务端缺这一节时的读法建出来（settings_hub 的
# grants_of、budget_of 与 lanes 的“缺即开”），再写那一项——只多写了用户要的那一项，别的读法不变（19 YH9）
SECTION_SEEDS: dict[str, dict] = {
    "net": {},
    "lanes": {"open": True},
    "grants": {"runtime": False, "auto": {"practice": True}},
    "budget": {"wall_mode": "elapsed", "life_s": 7 * 86400},
}


def _set_path(doc: dict, path: str, value: object) -> None:
    keys = path.split(".")
    cur: object = doc
    shape: list[str] = []  # 路径的形状：列表里的那一级记成 *，好查 OPTIONAL_LEAVES
    for i, k in enumerate(keys[:-1]):
        if isinstance(cur, list):  # 模型档案这类列表：按 name 找，找不到再当下标
            hit = [x for x in cur if isinstance(x, dict) and x.get("name") == k]
            if not hit and k.isdigit() and int(k) < len(cur):
                hit = [cur[int(k)]]
            if len(hit) != 1:
                raise KeyError(path)
            cur, shape = hit[0], [*shape, "*"]
            continue
        if isinstance(cur, dict) and k not in cur and i == 0 and k in SECTION_SEEDS:
            cur[k] = copy.deepcopy(SECTION_SEEDS[k])
        if not isinstance(cur, dict) or k not in cur:
            raise KeyError(path)
        cur, shape = cur[k], [*shape, k]
    leaf = ".".join([*shape, keys[-1]])
    if not isinstance(cur, dict) or (keys[-1] not in cur and leaf not in OPTIONAL_LEAVES):
        raise KeyError(path)
    cur[keys[-1]] = value


def cmd_settings(r: Remote, a, w) -> int:
    code, doc = r.call("GET", "/v1/settings")
    if code != 200:
        w(f"[证据] 读设置失败：{code} {doc.get('detail', '')}\n")
        return 1
    if a.sub == "show":
        w(f"[证据] 设置 v{doc['version']} 摘要 {doc['digest'][:12]}\n")
        w(yaml.safe_dump(doc["settings"], allow_unicode=True, sort_keys=False))
        return 0
    settings = doc["settings"]
    try:
        _set_path(settings, a.key, yaml.safe_load(a.value))
    except KeyError:
        w(f"[人] 没有设置项 {a.key}（用 pd settings show 看键路径）\n")
        return 2
    code, out = r.call("PUT", "/v1/settings", {"base_digest": doc["digest"], "settings": settings})
    if code != 200:
        w(f"[证据] 被拒：{out.get('code')}：{out.get('detail', '')}\n")
        return 1
    w(f"[证据] 已保存：设置 v{out['version']} 摘要 {out['digest'][:12]}\n")
    return 0


def _slot_line(s: dict) -> str:
    if not s["set"]:
        return f"{s['slot']}：未设" + (f"（环境变量 {s['env']}）" if s.get("env") else "")
    return f"{s['slot']}：已设 {s['fingerprint']}，来源 {s['source']}"


def cmd_keys(r: Remote, a, w, read_key) -> int:
    if a.sub == "show":
        code, out = r.call("GET", "/v1/keys")
        if code == 200:
            w("".join(_slot_line(s) + "\n" for s in out["slots"]) + f"[人] {out['note']}\n")
    elif a.sub == "set":
        key = read_key()  # 从标准输入读，不进 shell 历史与进程参数
        code, out = r.call("PUT", f"/v1/keys/{a.slot}", {"key": key})
        if code == 200:
            w(_slot_line(out) + f"\n[人] {out['note']}\n")
    else:
        if not a.all and not a.slot:
            w("[人] pd keys clear <槽>，或 --all 全部锁定\n")
            return 2
        code, out = r.call("DELETE", "/v1/keys" if a.all else f"/v1/keys/{a.slot}")
        if code == 200:
            w("已清除\n")
    if code != 200:
        w(f"[证据] 被拒：{out.get('code')}：{out.get('detail', '')}\n")
        return 1
    return 0


def _read_key() -> str:
    return getpass.getpass("密钥：") if sys.stdin.isatty() else sys.stdin.readline().strip()


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="pd", description="庖丁：人的通道")
    ap.add_argument("--home", default=os.environ.get("PD_HOME", ".paoding"))
    ap.add_argument("--pid")
    ap.add_argument("--actor", default=os.environ.get("PD_ACTOR", "human"))
    ap.add_argument("--url", default=os.environ.get("PD_URL", "http://127.0.0.1:8100"))
    ap.add_argument("--token-file")
    sp = ap.add_subparsers(dest="cmd", required=True)
    pr = sp.add_parser("problem").add_subparsers(dest="sub", required=True)
    po = pr.add_parser("open")
    po.add_argument("file")
    for name in ("status", "report"):
        sp.add_parser(name).add_argument("target")
    sp.add_parser("readings")
    pf = sp.add_parser("profile")
    pf.add_argument("target")
    pf.add_argument("--override")
    pf.add_argument("--reason")
    hp = sp.add_parser("hint")
    hp.add_argument("action", choices=["add", "close"])
    hp.add_argument("text")
    hp.add_argument("--node")
    for name in ("approve", "deny"):
        d = sp.add_parser(name)
        d.add_argument("intent")
        d.add_argument("--yes", action="store_true")
        d.add_argument("--reason", required=(name == "deny"))
    for name in ("accept", "reject"):
        x = sp.add_parser(name)
        x.add_argument("--ref", action="append", help="项=产物编号（exec 或 input 类），可重复")
        x.add_argument("--note", action="append", help="项=说明，可重复")
        x.add_argument("--reason", required=(name == "reject"))
        x.add_argument("--full", action="store_true", help="先打印整份状态")
        x.add_argument("--yes", action="store_true")
        if name == "reject":
            x.add_argument("--fail", required=True, help="不过的项，逗号分隔")
            x.set_defaults(confirm=None)
        else:
            x.set_defaults(fail=None)
            x.add_argument("--confirm", help="已逐条确认的四顾项，逗号分隔（见打印出的“四顾”行）")
    cl = sp.add_parser("close")
    cl.add_argument("target")
    cl.add_argument("--feedback", choices=["adopted", "rejected", "none"], help="开放道：采纳、不采纳、不表态")
    cl.add_argument("--reason")
    cl.add_argument("--confirm", help="开放道扩过权时：已逐条确认的四顾项，逗号分隔")
    cl.add_argument("--yes", action="store_true")
    fu = sp.add_parser("follow-up")
    fu.add_argument("target")
    fu.add_argument("text")
    fu.add_argument("--add", help="追加预算（美元）：剩余不够这一轮收尾时要带")
    fu.add_argument("--add-tokens", help="追加 token（个数）：做完模型的题受限的是 token 时要带")
    ht = sp.add_parser("halt")
    ht.add_argument("target")
    ht.add_argument("--reason")
    rp = sp.add_parser("repin")
    rp.add_argument("target")
    rp.add_argument("--to-jie", type=int, required=True)
    rp.add_argument("--to-digest", help="同一阶有几版时，用摘要前缀挑一版")
    rp.add_argument("--reason", required=True)
    sc = sp.add_parser("scope").add_subparsers(dest="sub", required=True)
    sc.add_parser("list")
    for name in ("grant", "deny", "revoke"):
        x = sc.add_parser(name)
        x.add_argument("target")
        x.add_argument("--yes", action="store_true")
        x.add_argument("--reason", required=(name != "grant"))
        if name == "grant":
            x.add_argument("--risk", help="逐条上调风险，逗号分隔（只可上调）")
    kaiti.add_parser(sp)
    connector.add_parser(sp)
    watch.add_parser(sp)
    st = sp.add_parser("settings").add_subparsers(dest="sub", required=True)
    st.add_parser("show")
    ss = st.add_parser("set")
    ss.add_argument("key")
    ss.add_argument("value")
    ks = sp.add_parser("keys").add_subparsers(dest="sub", required=True)
    ks.add_parser("show")
    ks.add_parser("set").add_argument("slot")
    kc = ks.add_parser("clear")
    kc.add_argument("slot", nargs="?")
    kc.add_argument("--all", action="store_true")
    return ap


def main(
    argv: list[str] | None = None, out=None, read=input, judges: dict | None = None, model=None, read_key=None
) -> int:
    a = parser().parse_args(argv)
    w = (out or sys.stdout).write
    if a.cmd == "settings":
        return cmd_settings(_remote(a), a, w)
    if a.cmd == "keys":
        return cmd_keys(_remote(a), a, w, read_key or _read_key)
    if a.cmd == "connector":
        return connector.cmd_connector(_remote(a), a, w, read)
    if a.cmd == "repin":
        return cmd_repin(_remote(a), a, w)
    if a.cmd == "watch":  # 只读：跟着运行中的全栈的运行流水（19 YH12）
        return watch.cmd_watch(_remote(a), a, w)
    local = Local(Path(a.home), {"kind": "human", "id": a.actor}, judges, a.token_file)
    code = _dispatch(local, a, w, read, model)
    if local.via:  # 写是运行中的全栈做的：告诉用的人，事件上的身份是它的那一个人，不一定是 --actor
        who = f"：事件上的身份是它的那一个人（{'、'.join(sorted(local.via_as))}）" if local.via_as else ""
        but = f"，不是 --actor 给的 {a.actor}" if local.via_as and a.actor not in local.via_as else ""
        w(f"[证据] 这次写交给了运行中的全栈（{local.via}）{who}{but}\n")
    return code


def _dispatch(local: Local, a, w, read, model) -> int:
    if a.cmd == "problem":
        return cmd_open(local, a, w)
    if a.cmd == "kaiti":
        return kaiti.cmd_kaiti(local, a, w, read, model)
    if a.cmd in ("approve", "deny"):
        return cmd_decide(local, a, w, a.cmd, read)
    if a.cmd == "scope":
        return cmd_scope(local, a, w, read)
    if a.cmd in ("accept", "reject"):
        return cmd_accept(local, a, w, a.cmd, read)
    if a.cmd == "close":
        return cmd_close(local, a, w, read)
    if a.cmd == "follow-up":
        return cmd_follow_up(local, a, w)
    if a.cmd == "halt":
        return cmd_halt(local, a, w)
    if a.cmd == "readings":
        return cmd_readings(local, a, w)
    return {"status": cmd_status, "report": cmd_report, "profile": cmd_profile, "hint": cmd_hint}[a.cmd](local, a, w)


if __name__ == "__main__":
    sys.exit(main())
