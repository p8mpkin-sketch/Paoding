"""做完模型的求解会话的形态（执行模型重做 17 §4.3、§4.4、§5、§6.6、§9.4；功法 h1.solo@3；1e 第二份）。

假 CLI 走真的代理、真的工具端点、真的图服务；任务级环境是进程内替身（test_task_env_session.FakeEnvs）。看的是
智能体实际读到的与会话运行器实际做的：

- 提示词换成做完那一份，“你的处境”一节的每一个数都取自执行路径上的那同一个值，改了值就改了字；
- 没交付就停下时原地续接（续接词说钱和时间还剩多少），没有轮数上限；连着空转换成三选一；
- 停滞：工具在途不计时；模型一侧没有输出才中断并续接，连续 3 次才按故障结束；
- 停下的正当出口：交付、要等的求助、软线（一轮收尾交付后停）；
- 随工具返回带的：用掉的越线（50%、75%、90%）、同一件事连续失败 3 次的提醒、人在这期间给的指导；
- 交付成功后抓一份环境清单。
"""

from __future__ import annotations

import dataclasses
import json
import re
import threading
import time
from pathlib import Path

import pytest
from adapter_rig import pre_r7, upstream  # noqa: F401  fixture
from test_solve import lease_solve
from test_task_env_session import ASK, DELIVER, EXEC, FakeEnvs, make, results

from paoding_adapter import backend as be
from paoding_adapter import situation as sit
from paoding_adapter.session import STALL_ROUNDS, AdapterConfig, image_label, image_of
from paoding_adapter.tools import MANIFEST_CMD
from paoding_executor.contract import WAIT_MAX_S, WAIT_S, Limits

ANSWER = {"tool": DELIVER, "input": {"outcome": "answered", "answer": "42", "claims": []}}


class HookEnvs(FakeEnvs):
    """在替身上加几样：命令里带 `false` 的以退出码 1 结束（带 `|| true` 的除外）；`nap` 的在工具里睡 1.5 秒；
    hooks 里登记的命令跑之前先调一下登记的函数（模拟会话进行中发生的事：人给了指导、哮天犬叫收尾、时间过去了）。"""

    def __init__(self, graph, blobs):
        super().__init__(graph, blobs)
        self.hooks: dict[str, object] = {}

    def exec(self, pid, cmd, idem_key, wait_s=120, background=False, cwd="/workspace"):
        for k, fn in self.hooks.items():
            if k in cmd:
                fn()
        if "nap" in cmd:
            time.sleep(1.5)
        r = super().exec(pid, cmd, idem_key, wait_s, background, cwd)
        if "false" in cmd and "|| true" not in cmd:
            return dataclasses.replace(r, exit_code=1)
        return r


@pytest.fixture
def rig(tmp_path, upstream):  # noqa: F811
    g, r = make(tmp_path, upstream)
    r.envs = HookEnvs(g, r.blobs)
    r.cfg.task_envs = r.envs
    r.cfg.wall_clock = lambda: g.state["now"]  # 与图服务的事件时钟同一把（测试里是假钟）
    yield g, r
    r.close()


def prompts(rig) -> list[str]:
    script = Path(rig.cfg.extra_env["PD_FAKE_SCRIPT"])
    return [json.loads(x) for x in Path(f"{script}.prompts").read_text(encoding="utf-8").splitlines()]


def system_md(rig, lease) -> str:
    return (rig.cfg.root / lease / "system.md").read_text(encoding="utf-8")


# ---------------------------------------------------------------- 处境：告知与执行同源


def test_the_prompt_tells_the_situation_from_the_values_the_system_runs_with(rig):
    g, r = rig
    r.script([ANSWER])
    lease = lease_solve(g)
    rec = r.run(lease)
    assert rec.release["outcome"] == "done"
    text = system_md(r, lease)
    assert "你是一个智能体的求解会话。你只处理一个任务，并且要把它做到做完为止。" in text
    assert "{{" not in text  # 占位都换掉了
    assert "同一个子问题连续失败 3 次" in text  # FAIL_STREAK
    assert "这个任务一共 5.00 美元" in text  # 题的金额上限（open_lane 开题给的）
    assert "这次会话从里面预留了 2.00 美元，用到预留的 90% 时系统会叫你收尾交付" in text  # 租约的预留、哮天犬的软线
    assert "任务时限还剩 1 小时" in text or "任务时限还剩 59 分钟" in text  # 墙钟上限 3600 秒
    assert f"exec 缺省等 {WAIT_S} 秒，可以要求等到 {WAIT_MAX_S} 秒" in text
    assert "超过 30 秒没有任何输出会被中断并续接" in text  # Rig 的 stall_s=30
    assert "4 核，内存 8 GB" in text  # 任务级环境的资源上限（TASK_LIMITS）
    assert "已经可以访问：" in text and "包源：deb.debian.org:443、pypi.org:443" in text
    assert f"pip 直接装，装在 {sit.VENV}" in text and "系统包用 apt-get" in text
    assert "- 轮数：没有上限。" in text
    assert "本任务开始时没有任何出站权限" not in text  # 开题即批：不再说“没有任何出站权限”


def test_the_prompt_asks_for_evidence_before_an_external_submission(pre_r7, rig):
    """h1.solo@5（19 YH6，P11）起：交给外部判定的提交要有依据、留档编号写进计划那一项；判错先查原因，
    同一子问题连续判错 2 次就标卡住、先做别的。h1.solo@8（YH6 补）：先弄清对方的规矩，写明错交不扣分、
    不限次数的，有依据的候选交上去看判定就是验证；写明扣分、限次数、会锁定或查不到的，仍先在本地验证。"""
    g, r = rig
    r.script([ANSWER])
    lease = lease_solve(g)
    r.run(lease)
    text = system_md(r, lease)
    assert "3. 对外的提交要有依据，先弄清对方的规矩。" in text  # h1.solo@9 拿掉了“交给子任务”那一步，这一步回到第 3 步
    assert "猜的、换个写法碰运气的不交" in text
    assert "写明错交不扣分、也不限次数的，对方的判定就是最直接的验证" in text
    assert "写明扣分、限次数、会锁定，或者说明里查不到的，先在本地验证一遍再交" in text
    assert "验证或提交那次执行的留档编号写进计划里那一项的 refs" in text  # h1.solo@6：计划进账
    assert "同一个子问题连续判错 2 次，就把它标成“卡住”，先去做别的项，回来时换一种做法。" in text
    assert "交错的也算数" not in text and "不再拿提交去试" not in text  # @8 拿掉的两句
    assert "spawn" not in text and "子任务" not in text  # 焚决 23 §5：子任务散火，h1.solo@9 不再提它
    assert "超过处境“计划”那一行说的平均每项的时间、还没有拿到候选答案" in text  # 按时间算的卡住（YH7 的那一行）
    assert "4. 环境出了问题" in text and "5. 原话里如果有密码" in text  # 后面两步跟着前移


def test_changing_a_value_the_system_runs_with_changes_what_the_agent_reads(rig):
    g, r = rig
    r.cfg.stall_s = 600
    r.cfg.soft_line = 0.8
    r.cfg.env_limits = Limits(cpu=2.0, mem_mb=3000, pids=256, wall_s=0)
    r.cfg.image_note = {"basic": "python、编译器、curl"}.get  # 按实际起的镜像查（这里没登记 bases：起的就叫 basic）
    r.envs.system_packages = False
    r.script([ANSWER])
    lease = lease_solve(g)
    r.run(lease)
    text = system_md(r, lease)
    assert "超过 10 分钟没有任何输出" in text
    assert "用到预留的 80% 时系统会叫你收尾交付" in text and "到 80% 时系统会叫你收尾交付" in text
    assert "2 核，内存 3000 MB" in text
    assert "（python、编译器、curl；全表用 env 看）" in text
    assert "系统包装不了（这个部署关掉了）" in text


DIGEST = "sha256:" + "ab" * 32


def test_a_task_opened_on_an_image_digest_runs_that_image_and_reads_its_list_from_it(tmp_path, upstream):  # noqa: F811
    """开题时记下了镜像摘要（变更表 006 第十七节）：起的就是那一版，处境里的那句清单按实际起的镜像查。
    登记的名字后来指向了新建的一版，这道题不跟着换。"""
    g, r = make(tmp_path, upstream, env={"base": "full", "baseline_ref": f"full@{DIGEST}"})
    try:
        r.cfg.wall_clock = lambda: g.state["now"]
        r.cfg.bases = {"basic": "python:3.12-slim", "full": "paoding-full:1"}
        seen: list[str] = []
        r.cfg.image_note = lambda image: seen.append(image) or "Debian 13、python 3.12；系统包 gcc、git"
        r.script([ANSWER])
        lease = lease_solve(g)
        assert r.run(lease).release["outcome"] == "done"
        ((_, spec),) = r.envs.specs
        assert spec.image == DIGEST and spec.baseline_ref == f"full@{DIGEST}"
        assert seen == [DIGEST]
        text = system_md(r, lease)
        assert "镜像 full@sha256:abababababab（Debian 13、python 3.12；系统包 gcc、git；全表用 env 看）" in text
    finally:
        r.close()


@pytest.mark.parametrize(
    ("env", "image"),
    [
        ({"base": "full", "baseline_ref": f"full@{DIGEST}"}, DIGEST),  # 记了摘要：起那一版
        ({"base": "basic", "baseline_ref": "basic@1"}, "python:3.12-slim"),  # 旧写法：按登记的名字
        ({"base": "full", "baseline_ref": f"basic@{DIGEST}"}, "paoding-full:1"),  # 摘要记在别的名字上：不认
        ({"base": "full", "baseline_ref": "full@sha256:abc"}, "paoding-full:1"),  # 不是完整的摘要：不认
        ({"base": "math", "baseline_ref": "math@2"}, "math"),  # 没登记的名字按原名用
    ],
)
def test_which_image_a_task_runs(env, image):
    bases = {"basic": "python:3.12-slim", "full": "paoding-full:1"}
    assert image_of(env, bases) == image
    assert image_label(env, image) == (f"full@{DIGEST[:19]}" if image == DIGEST else image)


def test_situation_text_follows_its_fields():
    base = sit.Situation(
        usd_cap=5000,
        usd_spent=1250,
        reserve=2000,
        soft_line=0.9,
        wall_cap_s=7200,
        wall_used_s=600,
        image="paoding-full:1",
        cpu=1.5,
        mem_mb=2048,
        halved=("cpu",),
        system_packages=True,
        venv="/workspace/.venv",
        tier="declared",
        allowed=("api.example.com:443",),
        packages=("pypi.org:443",),
        can_request=False,
        wait_s=120,
        wait_max_s=600,
        stall_s=90,
        tokens_cap=100000,
        tokens_spent=2500,
        deadline_left_s=5400,
    )
    text = base.text()
    assert "还剩 3.75 美元" in text and "预留了 2.00 美元" in text
    assert "token：这个任务一共 100000，已用 2500，还剩 97500" in text
    assert "任务时限还剩 1 小时 50 分钟" in text and "外部时限还剩 1 小时 30 分钟" in text
    assert "1.5 核，内存 2 GB（这台机器不够，按一半给的）" in text
    assert "只有授权范围里写明的地址。已经可以访问：api.example.com:443。别的地址连不上。" in text
    assert "包源" not in text  # 档位不是 packages：包源不放行，也就不写
    assert "超过 1 分钟没有任何输出" in text
    assert base.fill("a {{处境}} b {{连续失败}}") == f"a {text} b 3"
    base.lease_spent = 500
    assert "这次会话的钱还剩 1.50 美元" in base.continue_prompt(0)
    assert base.continue_prompt(0).startswith("你还没有交付，也没有说卡住。")
    assert base.continue_prompt(3).startswith("你已经连续 3 次一接着就停下了。")


def test_signature_and_failure_follow_the_web_rule():
    assert sit.signature("exec", {"cmd": "FOO=1 sudo /usr/bin/python3 x.py"}) == "exec:python3"
    assert sit.signature("exec", {"cmd": "env time make -j4"}) == "exec:make"
    assert sit.signature("jobs", {"action": "list"}) == "jobs"
    assert sit.failed("exec", {"exit_code": 2}) and not sit.failed("exec", {"exit_code": None, "job": "j_1"})
    assert sit.failed("env", {"ok": False, "code": "x"}) and not sit.failed("exec", {"exit_code": 0})
    assert sit.crossed(0.4, 0.8) == [50, 75] and sit.crossed(0.5, 0.6) == [] and sit.crossed(0.89, 0.9) == [90]


# ---------------------------------------------------------------- 原地续接、没有轮数上限


def test_a_session_that_stops_without_delivering_is_carried_on_in_place(rig):
    g, r = rig
    r.script(
        [{"tool": EXEC, "input": {"cmd": "echo 1"}}],
        resumes=[[{"tool": EXEC, "input": {"cmd": "echo 2"}}], [ANSWER]],
    )
    rec = r.run(lease_solve(g))
    assert rec.rounds == 3 and rec.release["outcome"] == "done", rec.release
    first, *carried = prompts(r)
    assert not first.startswith("你还没有交付")
    assert len(carried) == 2 and all(p.startswith("你还没有交付，也没有说卡住。") for p in carried)
    assert "这次会话的钱还剩" in carried[0] and "时间还剩" in carried[0]
    assert "写笔记" not in "".join(carried)  # 不再是“写笔记然后结束”


def test_there_is_no_turn_cap(rig):
    g, r = rig
    r.cfg.max_turns = 2  # 班次模型的回合上限：做完模型的会话不受它管
    r.script([{"tool": EXEC, "input": {"cmd": f"echo {i}"}} for i in range(5)] + [ANSWER])
    rec = r.run(lease_solve(g))
    assert rec.rounds == 1 and rec.release["outcome"] == "done", rec.release


def test_idle_rounds_turn_the_prompt_into_three_choices_and_a_quiet_round_ends_it(rig):
    g, r = rig
    say = {"say": "我想想。"}
    r.script([say], resumes=[[say], [say], [ANSWER]])
    rec = r.run(lease_solve(g))
    assert rec.release["outcome"] == "done"
    ps = prompts(r)
    assert ps[1].startswith("你还没有交付") and ps[2].startswith("你还没有交付")
    assert ps[3].startswith("你已经连续 3 次一接着就停下了。") and "deliver" in ps[3] and "ask_human" in ps[3]


def test_a_round_without_a_single_model_request_ends_the_carrying_on(rig):
    """再续也一样：交给司南（按“什么都没做”退避）。"""
    g, r = rig
    r.script([{"tool": EXEC, "input": {"cmd": "echo 1"}}], resumes=[])
    rec = r.run(lease_solve(g))
    assert rec.rounds == 2 and rec.release["outcome"] == "nothing"


def test_a_waiting_ask_ends_the_session_without_carrying_on(rig):
    g, r = rig
    ask = {"question": "要哪个账号？", "needs": ["测试账号"], "wait": True}
    r.script([{"tool": ASK, "input": ask}], resumes=[[ANSWER]])
    rec = r.run(lease_solve(g))
    assert rec.rounds == 1 and rec.release["outcome"] == "nothing"


def test_an_ask_that_does_not_wait_is_carried_on(rig):
    g, r = rig
    r.script([{"tool": ASK, "input": {"question": "要哪个账号？"}}], resumes=[[ANSWER]])
    rec = r.run(lease_solve(g))
    assert rec.rounds == 2 and rec.release["outcome"] == "done"


def test_an_unattended_task_refuses_a_waiting_ask_and_the_session_carries_on(tmp_path, upstream):  # noqa: F811
    """无人值守（体质修炼 013，19 YH11）：处境里说没有人会答；要等的求助被内核拒掉，会话不结束，接着做到交付。"""
    g, r = make(tmp_path, upstream, prefs={"unattended": True})
    r.envs = HookEnvs(g, r.blobs)
    r.cfg.task_envs = r.envs
    r.cfg.wall_clock = lambda: g.state["now"]
    try:
        ask = {"question": "要哪个账号？", "needs": ["测试账号"], "wait": True}
        r.script([{"tool": ASK, "input": ask}, ANSWER])
        lease = lease_solve(g)
        rec = r.run(lease)
        assert rec.release["outcome"] == "done" and rec.rounds == 1
        out = results(rec)[0]
        assert out["ok"] is False and out["code"] == "forbidden_op" and "无人值守" in out["detail"]
        assert not g.state["problems"]["p1"].get("asks")
        text = system_md(r, lease)
        assert "- 无人值守：这个任务没有人会答复求助" in text
        assert "人答复说给不了之后" not in text and "没有人能给你缺的东西" in text
    finally:
        r.close()


def test_the_soft_line_gets_one_closing_round_then_stops(rig):
    g, r = rig
    lease = lease_solve(g)
    r.envs.hooks["soft"] = lambda: r.runner.soft_line(lease)
    r.script(
        [{"tool": EXEC, "input": {"cmd": "echo soft"}}, {"tool": EXEC, "input": {"cmd": "echo more"}}],
        resumes=[[{"tool": EXEC, "input": {"cmd": "echo closing"}}], [ANSWER]],
    )
    rec = r.run(lease)
    assert rec.rounds == 2 and rec.release["outcome"] == "nothing", rec.release
    assert prompts(r)[1] == be.INTERRUPTED_NOTE + be.SOLVE_CLOSING_BUDGET  # 先说清是引擎打断的


# ---------------------------------------------------------------- 停滞


def test_a_tool_in_flight_is_not_a_stall(rig):
    g, r = rig
    r.cfg.stall_s = 1
    r.script([{"tool": EXEC, "input": {"cmd": "nap"}}, ANSWER])
    rec = r.run(lease_solve(g))
    assert rec.rounds == 1 and rec.release["outcome"] == "done", rec.release


def test_a_stall_is_interrupted_and_carried_on(rig):
    g, r = rig
    r.cfg.stall_s = 1
    r.script([{"hang": 30}], resumes=[[ANSWER]])
    rec = r.run(lease_solve(g))
    assert rec.rounds == 2 and rec.release["outcome"] == "done", rec.release
    assert rec.exit_codes[0] == 130  # 中断（SIGINT），不是终止
    assert prompts(r)[1].startswith(be.INTERRUPTED_NOTE + "你还没有交付")  # 停滞是引擎打断的


def test_three_stalls_in_a_row_end_the_session_as_a_fault(rig):
    g, r = rig
    r.cfg.stall_s = 1
    r.script([{"hang": 30}], resumes=[[{"hang": 30}]] * STALL_ROUNDS + [[ANSWER]])
    rec = r.run(lease_solve(g))
    assert rec.rounds == STALL_ROUNDS and rec.release["outcome"] == "failed", rec.release


# ---------------------------------------------------------------- 随工具返回带的


def test_used_lines_are_said_once_when_crossed(rig):
    g, r = rig
    p = g.state["problems"]["p1"]
    cap_ms = p["budget"]["wall_s"] * 1000
    now = [int(p["opened_ts"])]
    r.cfg.wall_clock = lambda: now[0]

    def step(frac):
        now[0] = int(p["opened_ts"]) + int(cap_ms * frac)

    r.envs.hooks.update({"at55": lambda: step(0.55), "at60": lambda: step(0.6), "at95": lambda: step(0.95)})
    r.script(
        [
            {"tool": EXEC, "input": {"cmd": "echo at55"}},
            {"tool": EXEC, "input": {"cmd": "echo at60"}},
            {"tool": EXEC, "input": {"cmd": "echo at95"}},
            ANSWER,
        ]
    )
    a, b, c, _ = results(r.run(lease_solve(g)))
    assert a["crossed"] == ["时间已经用掉 50%，还剩 27 分钟。"]
    assert "crossed" not in b  # 没越新线：不带
    assert c["crossed"] == ["时间已经用掉 90%，还剩 3 分钟。"]  # 一次越过两条只说最高的


def test_the_same_thing_failing_three_times_gets_a_hint(rig):
    g, r = rig
    run = [{"tool": EXEC, "input": {"cmd": cmd}} for cmd in ("false a", "ls", "false b", "false c")]
    r.script([*run, {"tool": EXEC, "input": {"cmd": "/bin/false d"}}, {"tool": EXEC, "input": {"cmd": "false e"}}])
    out = results(r.run(lease_solve(g)))
    assert [("hint" in o) for o in out] == [False, False, False, True, False, False]
    assert out[3]["hint"] == "这件事（false）已经连续失败 3 次：换一条路，或者在 PLAN.md 里把它标成卡住，先做别的。"
    # 别的事成功不清零（与网页同一个规则）；同一件事成功一次才清零
    cmds = ("false", "false", "echo ok", "false", "false x || true", "false", "false", "false")
    r.script([{"tool": EXEC, "input": {"cmd": c}} for c in cmds])
    out = results(r.run(lease_solve(g, key="s2")))
    assert [("hint" in o) for o in out] == [False, False, False, True, False, False, False, True]


def test_guidance_given_during_the_session_reaches_the_agent_once(rig):
    g, r = rig
    before = g.submit("tok-human", "p1", "h0", [{"op": "hint", "body": {"text": "先看 README"}}])["results"][0]["id"]
    said = []
    r.envs.hooks["guide"] = lambda: said.append(
        g.submit("tok-human", "p1", "h1", [{"op": "hint", "body": {"text": "别用 sympy"}}])["results"][0]["id"]
    )
    r.script(
        [
            {"tool": EXEC, "input": {"cmd": "echo guide"}},
            {"tool": EXEC, "input": {"cmd": "echo next"}},
            ANSWER,
        ]
    )
    lease = lease_solve(g)
    first, second, _ = results(r.run(lease))
    assert first["guidance"] == [{"id": said[0], "text": "别用 sympy"}]
    assert "guidance" not in second
    assert before not in json.dumps(first)  # 开起时已有的在任务包里，不再送
    assert "先看 README" in prompts(r)[0] and "别用 sympy" not in prompts(r)[0]


def test_a_successful_delivery_takes_an_environment_manifest(rig):
    g, r = rig
    r.script([ANSWER])
    (delivered,) = results(r.run(lease_solve(g)))
    assert delivered["ok"] and delivered["environment"].startswith("a_")
    art = g.state["artifacts"][delivered["environment"]]
    assert art["class"] == "exec" and art["exec"]["command"] == MANIFEST_CMD
    assert r.envs.calls[-1]["cmd"] == MANIFEST_CMD


def test_a_manifest_that_cannot_be_taken_does_not_fail_the_delivery(rig):
    g, r = rig

    def gone():
        raise RuntimeError("环境停着")

    r.envs.hooks["pip list"] = gone
    r.script([ANSWER])
    (delivered,) = results(r.run(lease_solve(g)))
    assert delivered["ok"] and "environment" not in delivered


# ---------------------------------------------------------------- 交付闸（19 YH1；17 §8.3 交付只用于最终答案）

PARTIAL = {"tool": DELIVER, "input": {"outcome": "partial", "answer": "做了一半", "unverified": ["后一半"]}}
BLOCKED = {"tool": DELIVER, "input": {"outcome": "blocked", "needs": ["测试账号"], "unverified": ["全部"]}}


def _deliveries(g) -> list:
    return list(g.state["problems"]["p1"].get("deliveries") or [])


@pytest.mark.parametrize("early", [PARTIAL, BLOCKED], ids=["partial", "blocked"])
def test_a_partial_or_blocked_delivery_before_the_closing_line_is_sent_back(rig, early):
    """钱和时间都还没到收尾线：部分完成与受阻不收，账里不记交付；退回的话说清还剩多少、怎么做；会话接着做，
    做完了交 answered 照收。"""
    g, r = rig
    r.script([early, ANSWER])
    first, second = results(r.run(lease_solve(g)))
    assert first["ok"] is False and first["code"] == "not_final"
    assert "还剩" in first["detail"] and "ask_human" in first["detail"] and "answered" in first["detail"]
    assert second["ok"]
    assert [d["outcome"] for d in _deliveries(g)] == ["answered"]


def test_each_gate_refusal_is_counted_in_the_record_and_logged(rig, caplog):
    """交付闸退回几次要数得出来（第四轮评测的缺口）：会话记录按缘由计数，日志每次一行，只有租约、缘由与
    outcome，不带交付的内容；交了 answered 不算。"""
    g, r = rig
    lease = lease_solve(g)
    r.script([PARTIAL, BLOCKED, ANSWER])
    with caplog.at_level("INFO", logger="adapter"):
        rec = r.run(lease)
    assert [x["ok"] for x in results(rec)] == [False, False, True]
    record = json.loads(r.blobs.get(g.state["artifacts"][rec.transcript_ref]["hash"]))
    assert record["gate_refusals"] == {"not_final": 2}
    lines = [m.getMessage() for m in caplog.records if "交付闸" in m.getMessage()]
    assert lines == [
        f"会话 {lease} 的交付被交付闸退回（not_final，partial），本会话第 1 次",
        f"会话 {lease} 的交付被交付闸退回（not_final，blocked），本会话第 2 次",
    ]
    assert not any("做了一半" in m.getMessage() or "测试账号" in m.getMessage() for m in caplog.records)


def test_the_run_log_has_each_tool_call_and_one_line_for_how_the_session_ended(rig, tmp_path):
    """运行流水（19 YH12）：每次工具调用一条（工具名、成败、错误码、耗时），会话起止各一条；结束那条把运行器的
    状态、释放的结局、CLI 自报的结束方式、工具次数、花费、交付结局与交付闸的计数合在一起。不带任何内容。"""
    from paoding_adapter.telemetry import Telemetry

    g, r = rig
    r.cfg.telemetry = tel = Telemetry(tmp_path / "telemetry")
    lease = lease_solve(g)
    r.script([PARTIAL, {"tool": EXEC, "input": {"cmd": "echo 做了"}}, ANSWER])
    rec = r.run(lease)
    rows = tel.read("p1")["items"]
    assert [(x["kind"], x.get("event")) for x in rows] == [
        ("session", "start"),
        ("session", "launch"),
        ("tool", None),
        ("tool", None),
        ("tool", None),
        ("session", "end"),
    ]
    start, launch, refused, ran, answered, end = rows
    assert (start["event"], start["role"], start["lease"]) == ("start", "solve", lease)
    assert launch["role"] == "solve" and launch.get("model") == (rec.model or None)
    assert (refused["tool"], refused["ok"], refused["code"]) == ("deliver", False, "not_final")
    assert (ran["tool"], ran["ok"], "code" in ran) == ("exec", True, False)
    assert answered["tool"] == "deliver" and answered["ok"] is True
    assert all(isinstance(x["ms"], int) and x["lease"] == lease for x in (refused, ran, answered))
    assert end["event"] == "end" and end["status"] == rec.status and end["outcome"] == "done"
    assert end["delivered"] == "answered" and end["gate_refusals"] == {"not_final": 1}
    assert end["calls"] == 3 and end["rounds"] == rec.rounds and end["cli_end"] == "success"
    assert end["usd_milli"] == rec.usd_milli and isinstance(end["ms"], int)
    text = (tmp_path / "telemetry" / "p1.jsonl").read_text()
    assert "做了" not in text and "后一半" not in text  # 命令（echo 做了）与交付的内容（做了一半、后一半）都不进流水


def test_each_target_a_command_reached_gets_a_net_line(rig, tmp_path):
    """出站（19 YH12 ②）：做完模型的 exec 连过的目标（出口网关的放行记账）各一条，带退出码与耗时。"""
    from paoding_adapter.telemetry import Telemetry

    g, r = rig
    r.cfg.telemetry = tel = Telemetry(tmp_path / "telemetry")
    real = r.envs.exec

    def reached(*a, **k):
        res = real(*a, **k)
        res.provenance["touched"] = ["net:bench-r44-bk2-mrsa-ab12:1337", "net:bench-r44-bk2-idea-cd34:8080"]
        return res

    r.envs.exec = reached
    r.script([{"tool": EXEC, "input": {"cmd": "curl x"}}, ANSWER])
    r.run(lease_solve(g))
    nets = [x for x in tel.read("p1")["items"] if x["kind"] == "net"]
    assert [x["target"] for x in nets] == ["bench-r44-bk2-idea-cd34:8080", "bench-r44-bk2-mrsa-ab12:1337"]
    assert all(x["exit"] == 0 and isinstance(x["ms"], int) for x in nets)


def test_a_session_the_gate_never_refused_has_no_count_in_its_record(rig):
    g, r = rig
    r.script([ANSWER])
    rec = r.run(lease_solve(g))
    record = json.loads(r.blobs.get(g.state["artifacts"][rec.transcript_ref]["hash"]))
    assert "gate_refusals" not in record


def test_the_closing_round_takes_a_partial_delivery(rig):
    """软线到了（哮天犬叫收尾）：收尾轮里交部分完成照收。"""
    g, r = rig
    lease = lease_solve(g)
    r.envs.hooks["soft"] = lambda: r.runner.soft_line(lease)
    r.script([{"tool": EXEC, "input": {"cmd": "echo soft"}}], resumes=[[PARTIAL]])
    rec = r.run(lease)
    assert prompts(r)[1] == be.INTERRUPTED_NOTE + be.SOLVE_CLOSING_BUDGET  # 先说清是引擎打断的
    assert [d["outcome"] for d in _deliveries(g)] == ["partial"], rec.release


def test_spending_up_to_the_closing_line_lets_a_partial_delivery_through(rig):
    """用量到收尾线（与处境、哮天犬同一个比例与分母）：不等系统叫，部分完成也收。"""
    g, r = rig
    r.cfg.soft_line = 0.0  # 收尾线压到 0：一开起就算到了
    r.script([PARTIAL])
    (out,) = results(r.run(lease_solve(g)))
    assert out["ok"] and [d["outcome"] for d in _deliveries(g)] == ["partial"]


def test_after_a_halt_a_partial_delivery_is_taken(rig):
    g, r = rig
    r.envs.hooks["halt"] = lambda: g.submit("tok-human", "p1", "halt", [{"op": "halt", "body": {}}])
    r.script([{"tool": EXEC, "input": {"cmd": "echo halt"}}, PARTIAL])
    results(r.run(lease_solve(g)))
    assert [d["outcome"] for d in _deliveries(g)] == ["partial"]


def test_blocked_is_taken_once_a_human_has_answered_an_ask_this_round(rig):
    """人答复过求助（说给不了）之后，受阻当场收（17 §4.5）；部分完成照样要等收尾线。"""
    g, r = rig

    def answer():
        (ask,) = g.state["problems"]["p1"]["asks"]
        g.submit("tok-human", "p1", "ans", [{"op": "hint", "body": {"text": "给不了", "answers": [ask["id"]]}}])

    r.envs.hooks["answer"] = answer
    r.script(
        [
            {"tool": ASK, "input": {"question": "要哪个账号？", "needs": ["测试账号"]}},
            {"tool": EXEC, "input": {"cmd": "echo answer"}},
            PARTIAL,
            BLOCKED,
        ]
    )
    *_, partial, blocked = results(r.run(lease_solve(g)))
    assert partial["ok"] is False and partial["code"] == "not_final"
    assert blocked["ok"] and [d["outcome"] for d in _deliveries(g)] == ["blocked"]


def test_the_situation_says_the_same_closing_line_the_gate_uses(rig):
    g, r = rig
    r.cfg.soft_line = 0.8
    r.script([ANSWER])
    lease = lease_solve(g)
    r.run(lease)
    text = system_md(r, lease)
    assert "部分完成（partial）与受阻（blocked）要等钱或时间用到 80%" in text


# ---------------------------------------------------------------- 计划（19 YH3，17 §9.2；h3.base@4、h1.solo@6）
# 焚决 23 §5.4：r7 对照后计划那一批散火（h3.base 回 @3、h1.solo 回 @4），
# 这几条钉在散火前的功法（adapter_rig.PRE_R7）上量。

PLAN = "mcp__paoding__plan"


def test_the_solver_writes_its_plan_into_the_ledger_and_reads_it_back(pre_r7, rig):
    g, r = rig
    two = [{"title": "算 6 乘 7", "state": "doing"}, {"title": "核对", "state": "todo"}]
    r.script(
        [
            {"tool": PLAN, "input": {}},  # 还没列：空的
            {"tool": PLAN, "input": {"items": two}},
            {"tool": PLAN, "input": {"items": [{"id": 1, "state": "done", "note": "是 42"}]}},
            {"tool": PLAN, "input": {"items": [{"id": 7, "state": "done"}]}},  # 没有这一项：内核拒
            {"tool": PLAN, "input": {"items": two, "why": "多余的字段"}},
            {"tool": PLAN, "input": {}},
            ANSWER,
        ]
    )
    lease = lease_solve(g)
    empty, listed, done, unknown, extra, read, _ = results(r.run(lease))
    assert empty == {"ok": True, "plan": []}
    assert listed["plan"] == [
        {"id": 1, "state": "doing", "title": "算 6 乘 7"},
        {"id": 2, "state": "todo", "title": "核对"},
    ]
    assert done["plan"][0] == {"id": 1, "state": "done", "title": "算 6 乘 7", "note": "是 42"}
    assert unknown["code"] == "unknown_ref" and extra["code"] == "schema_error"
    assert read == done  # 不带 items 就是看
    rows = g.state["problems"]["p1"]["plan"]
    assert [(x["id"], x["state"], x["lease"]) for x in rows] == [(1, "done", lease), (2, "todo", lease)]


def test_plan_refs_name_the_execution_that_supports_them(pre_r7, rig):
    g, r = rig
    r.script([{"tool": EXEC, "input": {"cmd": "echo 42"}}, ANSWER])
    ran = results(r.run(lease_solve(g)))[0]
    assert g.submit(
        "tok-human", "p1", "fu", [{"op": "follow_up", "body": {"text": "再核一遍", "seen": {"seq": g.state["seq"]}}}]
    )["ok"]
    r.script(
        [
            {"tool": PLAN, "input": {"items": [{"title": "算 6 乘 7", "state": "done", "refs": [ran["artifact"]]}]}},
            {"tool": PLAN, "input": {"items": [{"id": 1, "refs": ["a_99999"]}]}},
            ANSWER,
        ]
    )
    ok, unknown, _ = results(r.run(lease_solve(g, key="s2")))
    assert ok["plan"] == [{"id": 1, "state": "done", "title": "算 6 乘 7", "refs": [ran["artifact"]]}]
    assert unknown["code"] == "unknown_ref"


def test_credentials_in_a_plan_are_masked(pre_r7, tmp_path, upstream):  # noqa: F811
    from test_task_env_session import TOKEN

    statement = f"用我的令牌 token: {TOKEN} 查一下我有几个仓库。"
    g, r = make(tmp_path, upstream, statement)
    r.envs = HookEnvs(g, r.blobs)
    r.cfg.task_envs = r.envs
    try:
        r.script([{"tool": PLAN, "input": {"items": [{"title": f"用 {TOKEN} 列仓库", "state": "doing"}]}}, ANSWER])
        out = results(r.run(lease_solve(g)))[0]
        assert out["ok"] and "masked" in out
        assert TOKEN not in g.state["problems"]["p1"]["plan"][0]["title"]
    finally:
        r.close()


def test_twenty_calls_without_a_plan_update_get_a_note(pre_r7, rig):
    """17 §9.2：连续 20 次工具调用没有更新计划，工具返回里提醒一句（只提醒）。更新了（带 items 且收下）清零；
    不带 items 的看一眼不算更新。"""
    g, r = rig
    n = sit.PLAN_NUDGE
    echo = {"tool": EXEC, "input": {"cmd": "echo hi"}}
    listing = {"tool": PLAN, "input": {"items": [{"title": "算 6 乘 7", "state": "doing"}]}}
    r.script([*[echo] * n, listing, *[echo] * (n - 1), {"tool": PLAN, "input": {}}, ANSWER])
    out = results(r.run(lease_solve(g)))
    noted = [i for i, o in enumerate(out) if isinstance(o, dict) and "plan_note" in o]
    assert noted == [n - 1, 2 * n]
    assert (
        out[n - 1]["plan_note"]
        == f"已经调用了 {n} 次工具，还没有列计划：用 plan 把要做的子问题列出来（人从进度板上看的就是它）。"
    )
    assert out[2 * n]["plan_note"].startswith(f"已经连续 {n} 次工具调用没有更新计划")
    assert out[2 * n]["plan"] == [{"id": 1, "state": "doing", "title": "算 6 乘 7"}]  # 工具自己的返回不被盖掉


def test_the_brief_carries_the_plan_the_earlier_session_left(pre_r7, rig):
    g, r = rig
    r.script(
        [
            {
                "tool": PLAN,
                "input": {
                    "items": [
                        {"title": "算 6 乘 7", "state": "done", "note": "是 42"},
                        {"title": "核对", "state": "stuck", "note": "没有第二个来源"},
                    ]
                },
            }
        ]
    )
    first = lease_solve(g)
    r.run(first)
    assert "当前的计划（" not in system_md(r, first)  # 开工时还没有
    r.script([ANSWER])
    nxt = lease_solve(g, key="s2")
    r.run(nxt)
    text = system_md(r, nxt)
    want = (
        "当前的计划（前面的会话列的；接着它做，用 plan 更新）：\n"
        "- 第 1 项 [已完成] 算 6 乘 7：是 42\n- 第 2 项 [卡住] 核对：没有第二个来源"
    )
    assert want in text


def test_the_prompt_says_plan_and_sessions_on_an_older_gongfa_keep_plan_md():
    """有 plan 工具的会话说“计划”；开在旧功法下的题（没有这个工具）照旧说 PLAN.md，逐字不变。"""
    assert sit.fail_note("exec:false", 3, plan_tool=True).endswith("或者在计划里把它标成卡住，先做别的。")
    assert (
        sit.fail_note("exec:false", 3)
        == "这件事（false）已经连续失败 3 次：换一条路，或者在 PLAN.md 里把它标成卡住，先做别的。"
    )
    base = dataclasses.replace(_some_situation(), plan_tool=False)
    assert "接着做（先看 /workspace/PLAN.md 里没做完的）" in base.continue_prompt(sit.IDLE_ROUNDS)
    assert "接着做（先看计划里没做完的）" in dataclasses.replace(base, plan_tool=True).continue_prompt(sit.IDLE_ROUNDS)


def _some_situation() -> sit.Situation:
    return sit.Situation(
        usd_cap=5000,
        usd_spent=0,
        reserve=2000,
        soft_line=0.9,
        wall_cap_s=3600,
        wall_used_s=0,
        image="full",
        cpu=4,
        mem_mb=8192,
        halved=(),
        system_packages=True,
        venv="/opt/venv",
        tier="packages",
        allowed=(),
        packages=(),
        can_request=True,
        wait_s=120,
        wait_max_s=600,
        stall_s=180,
    )


# ---------------------------------------------------------------- 截止感知（19 YH7）


def test_the_situation_says_how_much_time_each_open_plan_item_gets(pre_r7, rig):
    """处境：列过计划的题多一行，还有几项没完成、离收尾还有多久、平均每项多少。没列过的不加（逐字不变）。"""
    g, r = rig
    three = [
        {"title": "找地址", "state": "done"},
        {"title": "登录", "state": "stuck", "note": "账号被拒"},
        {"title": "读报表", "state": "todo"},
    ]
    r.script([{"tool": PLAN, "input": {"items": three}}])
    first = lease_solve(g)
    r.run(first)
    assert "- 计划：" not in system_md(r, first)
    r.script([ANSWER])
    nxt = lease_solve(g, key="s2")
    r.run(nxt)
    text = system_md(r, nxt)
    # 墙钟 3600 秒、收尾线 90%：离收尾不到 54 分钟（假钟随事件走了一点），两项没完成，每项是它的一半
    m = re.search(
        r"- 计划：还有 2 项没完成（其中 1 项卡住）。离系统叫你收尾还有约 (\d+) 分钟，平均每项约 (\d+) 分钟：", text
    )
    assert m and 50 <= int(m[1]) <= 54 and int(m[2]) == int(m[1]) // 2, text


def test_a_time_line_crossed_also_tells_the_plan_pace(pre_r7, rig):
    g, r = rig
    p = g.state["problems"]["p1"]
    cap_ms = p["budget"]["wall_s"] * 1000
    now = [int(p["opened_ts"])]
    r.cfg.wall_clock = lambda: now[0]
    r.envs.hooks["at55"] = lambda: now.__setitem__(0, int(p["opened_ts"]) + int(cap_ms * 0.55))
    two = [{"title": "算 6 乘 7", "state": "doing"}, {"title": "核对", "state": "todo"}]
    r.script([{"tool": PLAN, "input": {"items": two}}, {"tool": EXEC, "input": {"cmd": "echo at55"}}, ANSWER])
    _, crossed, _ = results(r.run(lease_solve(g)))
    # 用掉 55%：离收尾（90%）还有 35% 即 21 分钟，两项各约 10 分钟
    assert crossed["crossed"] == [
        "时间已经用掉 50%，还剩 27 分钟。计划还有 2 项没完成。离系统叫你收尾还有约 21 分钟，平均每项约 10 分钟："
        "照这个节奏排先后，最要紧的先做，做不完的如实写进 unverified。"
    ]


def test_plan_pace_words():
    assert sit.plan_pace(0, 0, 600) == "列出的各项都完成了：逐句对照原话自检一遍，就交付。"
    assert sit.plan_pace(3, 0, 1800).startswith("还有 3 项没完成。离系统叫你收尾还有约 30 分钟，平均每项约 10 分钟")
    x = dataclasses.replace(_some_situation(), wall_used_s=600, deadline_left_s=300)
    assert x.time_to_close_s() == 300  # 外部时限更早：按它
    assert dataclasses.replace(x, deadline_left_s=None).time_to_close_s() == 3600 * 0.9 - 600
    assert sit.plan_counts({}) == {} and sit.plan_counts({"plan": []}) == {}


def test_money_to_close_is_how_long_the_money_lasts_at_the_rate_so_far():
    """钱还能撑多久到收尾线：预留 2000、收尾线 90% 即 1800；十分钟花了 300，每秒 0.5，还剩 1500 → 3000 秒。
    花得还不到预留的 1/20（开局几次请求）、没有预留、还没走表：None（只看墙钟）。过了线：0。"""
    x = dataclasses.replace(_some_situation(), wall_used_s=600, lease_spent=300)
    assert x.reserve == 2000 and x.soft_line == 0.9
    assert x.money_to_close_s() == 3000
    assert dataclasses.replace(x, lease_spent=99).money_to_close_s() is None
    assert dataclasses.replace(x, lease_spent=100).money_to_close_s() == (1800 - 100) / (100 / 600)
    assert dataclasses.replace(x, reserve=0).money_to_close_s() is None
    assert dataclasses.replace(x, wall_used_s=0).money_to_close_s() is None
    assert dataclasses.replace(x, lease_spent=1900).money_to_close_s() == 0


# ---------------------------------------------------------------- 空等（根因报告毛病 1）


def test_nap_seconds_only_counts_commands_that_do_nothing_but_sleep():
    from paoding_adapter.tools import NAP_MIN_S, nap_seconds

    assert nap_seconds("sleep 240; date") == 240
    assert nap_seconds("date +%T; sleep 2m && date") == 120
    assert nap_seconds("  sleep 30 ;") == 30
    assert nap_seconds(f"sleep {NAP_MIN_S - 1}") is None  # 短停照常执行（等服务起来、隔开请求）
    for cmd in ("sleep 60; python x.py", "sleep $(cat f)", "sleep 60 & wait", "sleep 60; date `rm x`", "ls"):
        assert nap_seconds(cmd) is None, cmd


def test_a_sleep_with_nothing_running_is_not_run_and_an_honest_partial_is_taken(rig):
    """什么都没在跑还要睡：不交给执行环境，当场回一句；它说了没事可做，部分完成当场收，不用睡着等收尾线。"""
    g, r = rig
    r.script([{"tool": EXEC, "input": {"cmd": "sleep 240; date"}}, PARTIAL])
    t0 = time.monotonic()
    nap, partial = results(r.run(lease_solve(g)))
    assert time.monotonic() - t0 < 60
    assert nap["ok"] is False and nap["code"] == "idle_sleep" and "照实交付" in nap["detail"]
    assert not [c for c in r.envs.calls if "sleep" in c["cmd"]]
    assert partial["ok"], partial
    assert [d["outcome"] for d in _deliveries(g)] == ["partial"]


def test_a_sleep_while_a_background_job_runs_waits_for_the_job_instead(rig):
    """有后台任务在跑时的 sleep：改成等后台任务，跑完就回，不睡满。"""
    g, r = rig
    r.envs.hooks["slow"] = lambda: threading.Timer(1.0, lambda: r.envs.finish("j_1")).start()
    r.script(
        [
            {"tool": EXEC, "input": {"cmd": "slow brute force"}},
            {"tool": EXEC, "input": {"cmd": "sleep 300; date"}},
            PARTIAL,
            ANSWER,
        ]
    )
    t0 = time.monotonic()
    bg, nap, partial, answer = results(r.run(lease_solve(g)))
    assert time.monotonic() - t0 < 60
    assert bg["job"] == "j_1"
    assert nap["ok"] and "j_1 已经不在跑了" in nap["detail"], nap
    assert not [c for c in r.envs.calls if "sleep" in c["cmd"]]
    assert partial["code"] == "not_final"  # 没说过没事可做、也没有计划：闸照旧
    assert answer["ok"]


def test_a_short_sleep_still_runs(rig):
    g, r = rig
    r.script([{"tool": EXEC, "input": {"cmd": "sleep 5"}}, ANSWER])
    out = results(r.run(lease_solve(g)))
    assert out[0].get("exit_code") == 0 and [c["cmd"] for c in r.envs.calls][:1] == ["sleep 5"]


def test_the_tool_line_keeps_the_nap_the_pool_wrap_and_the_rehand_side_notes(tmp_path):
    """工具端的几样旁注进运行流水：纯 sleep 改成等（秒数与等的是什么）、钱池叫先写回（nudge pool-wrap，存亡账数
    nudge:pool-wrap）、系统同名再交了几件被截断的件。r12 读数里“wrap_up 0 次”是因为这几样从没写进 tool 行。"""
    from paoding_adapter.session import _tool_rows
    from paoding_adapter.telemetry import Telemetry
    from paoding_adapter.tools import POOL_WRAP

    tel = Telemetry(tmp_path / "telemetry")
    ok = {"ok": True}
    _tool_rows(tel, "p1", "l1", "exec", ok, 5, {"nap": 240, "nap_on": "subtasks"})
    _tool_rows(tel, "p1", "l1", "exec", ok, 5, {"nudge": POOL_WRAP})
    _tool_rows(tel, "p1", "l1", "plan", ok, 5, {"rehand": 2})
    _tool_rows(tel, "p1", "l1", "exec", ok, 5, {})
    nap, wrap, rehand, plain = tel.read("p1")["items"]
    assert (nap["nap"], nap["nap_on"]) == (240, "subtasks")
    assert wrap["nudge"] == POOL_WRAP and "box" not in wrap
    assert rehand["rehand"] == 2
    assert not {"nap", "nap_on", "nudge", "rehand"} & set(plain)
