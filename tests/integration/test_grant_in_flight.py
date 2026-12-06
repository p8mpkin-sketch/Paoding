"""定性（评测基建第三件，2026-12-06）：班次模型的开放道题，会话在途时人在卡上批一条 r1 规则，在跑的会话是当场
就连得上，还是要等下一个会话。

摆法照第二轮评测那道题：开题批次手写、题体没有 exec_model（班次模型），范围里没有中继；中继是一台本机容器，
风险表里它那一行是 r1。会话一条命令里每秒连一次中继，连上为止（至多一分钟）。两种批法各一条：

- 会话自己申请（request_access），人在扩权卡上批；
- 人自己在卡上加一条（request_scope 再 grant_scope），会话没有申请过。

结论（这两条测试就是凭据）：两种都在同一个会话、同一条命令里连上，不用等下一个会话。批准进账之后，适配层
看到这道题的范围变了，把在跑的沙箱的闸门对齐过去（adapter/…/session.py 的范围监视与 reconcile；运行时扩权
§5），与 006-9 “人批了就开”的承诺一致。
"""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
E2E = ROOT / "scripts" / "e2e"
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(E2E))

from drive import call  # noqa: E402

# 契约在前：dog 与契约互相引用，先单独读 dog 会循环（组装根也是先读契约）
from paoding_watchdog import contract, dog  # noqa: E402,F401
from stack import Stack, StackConfig, docker_available  # noqa: E402

from paoding_graph.cards import seen as seen_card  # noqa: E402

IMAGE = "python:3.12-slim"
EXEC, DELIVER, ACCESS = "mcp__paoding__exec", "mcp__paoding__deliver", "mcp__paoding__request_access"
TEXT = "评测台在中继后面，照它的要求取答案。"


def image_ok() -> bool:
    return (
        docker_available()
        and subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True).returncode == 0
    )


pytestmark = pytest.mark.skipif(not image_ok(), reason="要 Docker 与 python:3.12-slim")


def docker(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", *args], capture_output=True, text=True)


@pytest.fixture
def relay(tmp_path):
    """演评测台的中继：一台本机容器，8080 上回 hello.txt。"""
    name = f"pd-relay-{uuid.uuid4().hex[:6]}"
    srv = tmp_path / "relay"
    srv.mkdir()
    (srv / "hello.txt").write_text("hello\n")
    os.chmod(srv, 0o755)
    serve = (
        "import http.server, os; os.chdir('/srv'); "
        "http.server.test(HandlerClass=http.server.SimpleHTTPRequestHandler, port=8080, bind='0.0.0.0')"
    )
    out = docker("run", "-d", "--name", name, "-v", f"{srv}:/srv:ro", IMAGE, "python", "-u", "-c", serve)
    assert out.returncode == 0, out.stderr
    end = time.monotonic() + 30
    while "Serving HTTP" not in docker("logs", name).stdout and time.monotonic() < end:
        time.sleep(0.1)
    yield name
    docker("rm", "-f", "-v", name)


def poll(host: str) -> str:
    """沙箱里的一条命令：先在工作区放一个记号（测试据此知道它开始连了），然后每秒连一次中继，连上就打印第几次，
    一分钟都连不上打印 never 与最后一次的毛病。"""
    body = (
        "import time, urllib.request as u\n"
        "open('polling', 'w').close()\n"
        "err = ''\n"
        "for i in range(60):\n"
        "    try:\n"
        f"        print(u.urlopen('http://{host}:8080/hello.txt', timeout=3).read().decode().strip(), i); break\n"
        "    except Exception as e:\n"
        "        err = repr(e)\n"
        "    time.sleep(1)\n"
        "else:\n"
        "    print('never', err)\n"
    )
    return f"python -c {shlex.quote(body)}"


def stack(tmp_path: Path, relay: str, steps: list[dict]) -> Stack:
    script = tmp_path / "solve.json"
    script.write_text(json.dumps({"steps": steps, "resume_steps": []}), encoding="utf-8")
    cfg = StackConfig.load(
        tmp_path / "home",
        E2E / "config.yaml",
        port=0,
        static_dir=None,
        poll_s=0.2,
        dog_interval_s=0.5,
        scripts={"solve": str(script)},
        bases={"basic": IMAGE, "full": IMAGE},
    )
    s = Stack(cfg)
    store = s.settings.store
    risk = [{"resource": "net", "pattern": f"{relay}:*", "actions": ["connect"], "risk": "r1"}]
    store.settings = {**store.settings, "risk": risk}  # lanes.exec_model 不写：班次模型
    s.settings.apply()
    return s


def open_by_hand(url: str, tok: str, pid: str) -> None:
    """手写的开题批次：开放道，范围里只有工作区。"""
    h = call(url, "/v1/blobs", token=tok, raw=TEXT.encode())["hash"]
    assert h == hashlib.sha256(TEXT.encode()).hexdigest()
    ops = [
        {
            "op": "register_artifact",
            "body": {"hash": h, "size": len(TEXT.encode()), "media_type": "text/plain", "class": "input"},
        },
        {
            "op": "open_problem",
            "body": {
                "title": "连中继",
                "origin": {"statement_ref": "$0", "materials": []},
                "goal": {"statement": TEXT, "accept": "open"},
                "scope": [{"resource": "workspace", "pattern": "", "actions": ["read", "write"], "risk": "r0"}],
                "budget": {"usd_milli": 2000, "wall_s": 1800, "verify_share": 0.2, "bootstrap_share": 0.3},
                "env": {"base": "basic", "baseline_ref": "basic@1"},
                "judges": [],
            },
        },
    ]
    assert call(url, "/v1/problems", {"id": pid, "idem_key": "o1", "ops": ops}, token=tok)["ok"]


def solves(s: Stack, pid: str) -> list[dict]:
    return [x for x in s.graph.state["leases"].values() if x["problem_id"] == pid and x["kind"] == "solve"]


def finished(s: Stack, url: str, pid: str, timeout_s: float = 180) -> list[dict]:
    end = time.monotonic() + timeout_s
    while time.monotonic() < end:
        rs = call(url, f"/v1/problems/{pid}/status").get("run") or {}
        ls = solves(s, pid)
        if ls and all(x.get("transcript_ref") for x in ls) and s.graph.state["problems"][pid].get("deliveries"):
            return ls
        time.sleep(0.5)
    raise AssertionError(f"{timeout_s} 秒内没有交付：{rs}")


def results(s: Stack, lease: dict) -> list[dict]:
    art = s.graph.state["artifacts"][lease["transcript_ref"]]
    return [c["result"] for c in json.loads(s.blobs.get(art["hash"]))["tool_calls"]]


def approve(s: Stack, tok: str, pid: str, rid: str) -> None:
    body = {"request": rid, "decision": "approve", "seen": seen_card(s.graph.state, pid, "scope", rid)}
    assert s.graph.submit(tok, pid, f"g-{rid}", [{"op": "grant_scope", "body": body}])["ok"]


def test_the_session_asks_a_person_approves_on_the_card_and_the_same_command_gets_through(tmp_path, relay):
    steps = [
        {"tool": ACCESS, "input": {"target": f"{relay}:8080", "why": "连评测台的中继"}},
        {"tool": EXEC, "input": {"cmd": poll(relay), "wait_s": 120}},
        {
            "tool": DELIVER,
            "input": {"outcome": "answered", "answer": "hello", "self_check": [{"what": "连上了", "result": "pass"}]},
        },
    ]
    s = stack(tmp_path, relay, steps)
    url, pid = s.start(), "grant-asked"
    stop = threading.Event()

    def person() -> None:  # 人看到扩权卡，过两秒点批准
        while not stop.is_set():
            pending = [
                r
                for r, x in s.graph.state.get("scope_requests", {}).items()
                if x["problem_id"] == pid and x["status"] == "pending"
            ]
            if pending:
                time.sleep(2)
                approve(s, s.human_token, pid, pending[0])
                return
            time.sleep(0.2)

    try:
        open_by_hand(url, s.human_token, pid)
        assert s.graph.state["problems"][pid].get("exec_model") is None  # 班次模型
        threading.Thread(target=person, daemon=True).start()
        (lease,) = finished(s, url, pid)  # 只有这一个求解会话
        asked, polled, delivered = results(s, lease)
        assert asked["status"] == "pending"  # 申请时还没批
        assert polled["output"].startswith("hello "), polled["output"]  # 同一条命令里连上了
        assert delivered["ok"]
        rule = s.graph.state["problems"][pid]["scope"][-1]
        assert (rule["pattern"], rule["risk"]) == (f"{relay}:8080", "r1")
    finally:
        stop.set()
        s.stop()


def test_a_person_adds_a_rule_on_the_card_unasked_and_the_running_command_gets_through(tmp_path, relay):
    steps = [
        {"tool": EXEC, "input": {"cmd": poll(relay), "wait_s": 120}},
        {
            "tool": DELIVER,
            "input": {"outcome": "answered", "answer": "hello", "self_check": [{"what": "连上了", "result": "pass"}]},
        },
    ]
    s = stack(tmp_path, relay, steps)
    url, pid = s.start(), "grant-unasked"
    stop = threading.Event()

    def polling() -> bool:  # 会话的那条命令开始连了（工作区里有了它放的记号）
        ls = solves(s, pid)
        return bool(ls) and any((s.adapter_cfg.root / ls[0]["id"]).rglob("polling"))

    def person() -> None:  # 那条命令连了两三次都没连上之后，人自己在卡上加中继那一条并批准
        while not stop.is_set() and not polling():
            time.sleep(0.2)
        time.sleep(2.5)
        rule = {"resource": "net", "pattern": f"{relay}:8080", "actions": ["connect"]}
        ops = [{"op": "request_scope", "body": {"rules": [rule], "why": "连评测台"}}]
        assert s.graph.submit(s.human_token, pid, "ask", ops)["ok"]
        (rid,) = [r for r, x in s.graph.state["scope_requests"].items() if x["problem_id"] == pid]
        approve(s, s.human_token, pid, rid)

    try:
        open_by_hand(url, s.human_token, pid)
        assert s.graph.state["problems"][pid].get("exec_model") is None
        threading.Thread(target=person, daemon=True).start()
        (lease,) = finished(s, url, pid)
        polled, delivered = results(s, lease)
        out = polled["output"]
        assert out.startswith("hello ") and int(out.split()[1]) >= 2, out  # 批之前连不上，批了之后同一条命令里连上
        assert delivered["ok"]
    finally:
        stop.set()
        s.stop()
