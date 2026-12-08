"""pd 的写在运行中的全栈上不重启就生效（评测基建第四件，2026-12-06）。

第二轮评测里，pd 的追问与提示要重启全栈才进会话，评测当天为此重启了好几次；“追问受理了却不动”是同一个毛病。
pd 以前在本机打开同一份事件日志直接追加：事件落了盘，运行中的全栈的图服务把状态放在内存里、起来时回放一遍之后
不再重读，所以看不见它——在途会话收不到提示，派工也不知道有了新的一轮；重启重放之后才生效。

现在全栈起来时拿住数据目录里的写者锁、留下自己的地址（paoding_pd/live.py），pd 看见锁在它手里，就把同一批
提议经它的 HTTP 交给它写。这里在真栈上走一遍：做完模型的题，会话在途时 pd 加一条提示，在途会话下一轮工具返回
里带出它；交付之后 pd 追问一次，不重启就开出新的一轮。
"""

from __future__ import annotations

import io
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
E2E = ROOT / "scripts" / "e2e"
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(E2E))

from drive import call  # noqa: E402

# 契约在前：dog 与契约互相引用，先单独读 dog 会循环（组装根也是先读契约）
from paoding_watchdog import contract, dog  # noqa: E402,F401
from stack import Stack, StackConfig, StackError, docker_available  # noqa: E402

from paoding_adapter.activity import read_items  # noqa: E402
from paoding_pd import live  # noqa: E402
from paoding_pd.cli import main as pd  # noqa: E402

IMAGE = "python:3.12-slim"
EXEC, DELIVER = "mcp__paoding__exec", "mcp__paoding__deliver"


def image_ok() -> bool:
    return (
        docker_available()
        and subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True).returncode == 0
    )


needs_docker = pytest.mark.skipif(not image_ok(), reason="要 Docker 与 python:3.12-slim")
PROBLEM = """
id: p1
title: 配置项取值
statement: s.txt
goal: {statement: 给出配置项的实际取值, check: {judge_id: exact_match}, max_attempts: 3, accept: judge}
scope: [{resource: target, pattern: "*", actions: [read], risk: r0}]
budget: {usd_milli: 5000, wall_s: 3600, verify_share: 0.2, bootstrap_share: 0.3}
env: {base: basic, baseline_ref: base@1}
judges: [exact_match, replay]
"""


def run_pd(home: Path, *args: str) -> tuple[int, str]:
    out = io.StringIO()
    code = pd(["--home", str(home), "--actor", "cz", *args], out=out)
    return code, out.getvalue()


def until(what, timeout: float, step: float = 0.2):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        got = what()
        if got:
            return got
        time.sleep(step)
    return what()


def light(home: Path) -> Stack:
    return Stack(StackConfig.load(home, E2E / "config.yaml", port=0, static_dir=None, poll_s=0.2, executor="none"))


def test_the_running_stack_holds_the_data_dir_and_a_second_one_is_turned_away(tmp_path, monkeypatch):
    monkeypatch.setattr(live, "WAIT_S", 0.3)
    home = tmp_path / "home"
    a = light(home)
    url = a.start()
    b = light(home)
    try:
        assert live.address(home) == url
        with pytest.raises(StackError, match=f"已经有写者（{url}）"):
            b.start()
        (tmp_path / "s.txt").write_text("题面")
        (tmp_path / "p.yaml").write_text(PROBLEM)
        code, said = run_pd(home, "problem", "open", str(tmp_path / "p.yaml"))
        assert code == 0 and "p1" in a.graph.state["problems"], said  # 经它写，它当场就有
    finally:
        b.stop()
        a.stop()
    assert live.address(home) is None and not (home / live.ADDR).exists()  # 停了就放：pd 回到本机写
    with live.claim(home) as mine:
        assert mine


def test_a_write_that_lands_between_building_the_stack_and_starting_it_is_reported(tmp_path):
    home = tmp_path / "home"
    s = light(home)  # 建图服务时回放了日志；锁要到 start 才拿
    (tmp_path / "s.txt").write_text("题面")
    (tmp_path / "p.yaml").write_text(PROBLEM)
    try:
        assert run_pd(home, "problem", "open", str(tmp_path / "p.yaml"))[0] == 0  # 这时没人持锁：pd 本机写
        with pytest.raises(StackError, match="重起一次即可"):
            s.start()
        assert s.writer is None
        with live.claim(home) as mine:
            assert mine  # 报错时把锁放了
    finally:
        s.stop()


@needs_docker
def test_a_hint_reaches_the_session_in_flight_and_a_follow_up_starts_a_new_round_without_a_restart(tmp_path):
    script = tmp_path / "solve.json"
    steps = [
        {"tool": EXEC, "input": {"cmd": "sleep 8; echo one", "wait_s": 60}},
        {"tool": EXEC, "input": {"cmd": "echo two", "wait_s": 60}},
        {
            "tool": DELIVER,
            "input": {"outcome": "answered", "answer": "说明", "self_check": [{"what": "x", "result": "pass"}]},
        },
    ]
    script.write_text(json.dumps({"steps": steps, "resume_steps": []}), encoding="utf-8")
    home = tmp_path / "home"
    cfg = StackConfig.load(
        home,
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
    store.settings = {**store.settings, "lanes": {**store.settings["lanes"], "exec_model": "continuous"}}
    s.settings.apply()
    url = s.start()
    pid = None

    def solves() -> list[dict]:
        ls = [x for x in s.graph.state["leases"].values() if x["problem_id"] == pid and x["kind"] == "solve"]
        return sorted(ls, key=lambda x: x["id"])

    def delivered(n: int) -> bool:
        run = call(url, f"/v1/problems/{pid}/status").get("run") or {}
        ls = solves()
        return run.get("state") == "delivered" and len(ls) == n and all(x.get("transcript_ref") for x in ls)

    def results(lease: dict) -> list[dict]:
        art = s.graph.state["artifacts"][lease["transcript_ref"]]
        return [c["result"] for c in json.loads(s.blobs.get(art["hash"]))["tool_calls"]]

    try:
        tok = s.human_token
        # 这里没有配起草模型：按原话开，要勾“按缺省开”才给批次（体质修炼 012-2）
        text = "看看这台机器上的 Python 版本，写一句说明。"
        out = call(url, "/v1/drafts", {"text": text, "overrides": {"ack_defaults": True}}, token=tok)
        assert out["lane"] == "open" and out["ops"], out
        for b in out["blobs"]:
            call(url, "/v1/blobs", token=tok, raw=b["text"].encode())
        pid = out["pid"]
        assert call(url, "/v1/problems", {"id": pid, "idem_key": "w1", "ops": out["ops"]}, token=tok)["ok"]
        assert s.graph.state["problems"][pid]["exec_model"] == "continuous"

        # —— 会话在途：第一条命令（睡 8 秒）开始跑了，pd 加一条提示 ——
        def sleeping() -> bool:
            ls = solves()
            items = read_items(s.adapter_cfg.root / ls[0]["id"]) if ls else []
            return any(i["kind"] == "call" and "sleep 8" in i.get("gist", "") for i in items)

        assert until(sleeping, 120), "会话的第一条命令两分钟内没有开始"
        code, said = run_pd(home, "--pid", pid, "hint", "add", "先看 README")
        assert code == 0, said
        hid = said.split("已加 ", 1)[1].split("\n", 1)[0]
        via = f"[证据] 这次写交给了运行中的全栈（{url}）：事件上的身份是它的那一个人（human），不是 --actor 给的 cz"
        assert said.endswith(via + "\n"), said  # 输出说清楚身份与 --actor 不同
        assert hid in s.graph.state["hints"]  # 运行中的图服务当场就有，不用重启

        assert until(lambda: delivered(1), 180), call(url, f"/v1/problems/{pid}/status").get("run")
        (first,) = solves()
        guided = [r["guidance"] for r in results(first) if "guidance" in r]
        assert guided == [[{"id": hid, "text": "先看 README"}]]  # 在途会话的下一轮工具返回里带出它，只送一次

        # —— 交付之后追问：不重启，开出新的一轮 ——
        code, said = run_pd(home, "follow-up", pid, "再核一遍版本号")
        assert code == 0 and "已追问" in said, said
        assert until(lambda: delivered(2), 180), (call(url, f"/v1/problems/{pid}/status").get("run"), solves())
        assert results(solves()[1])[-1]["ok"]
    finally:
        s.stop()
        if pid is not None and s.taskenvs is not None:
            s.taskenvs.destroy(pid)
