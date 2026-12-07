"""任务级的执行环境（执行模型重做 17 §6；体质变更 006-12、006-13、006-14）。需要本机 Docker；没有时跳过。

006-12：环境按题、寿命不由时限定、换届后装过的东西都在、不在了自动重建并说明、休眠再唤醒、重启后认领、
        题关了或不存在才清、资源上限按宿主收。
006-13：命令到了等待时限不杀，转后台；跑完有通知、输出登记为 exec 类；运行中的尾部不是留档；停得掉。
006-14：环境类失败的原因码与那句话；不再向上抛 SandboxGone。
"""

import itertools
import json
import os
import subprocess
import threading
import time
import uuid

import pytest
from test_docker import ENV, IMAGE, FakeGraph, MemBlobs, _docker_ok
from test_lifecycle import SERVE, names

from paoding_executor.compile import Limits, compile_spec
from paoding_executor.contract import (
    ECHO_TASK,
    TASK_LIMITS,
    DockerExecutor,
    EnvManager,
    NoSuchJob,
    SandboxGone,
    TaskEnvs,
    TaskState,
    sweep_orphans,
)
from paoding_executor.runtime import LABEL, LEASE, OWNER, TASK
from paoding_executor.taskenv import ADOPT_EVERY_S, GATEWAY_IMAGE, MISSING_GRACE_S, REALM, fit

GW_IMAGE = os.environ.get("PD_GATEWAY_IMAGE", GATEWAY_IMAGE)  # 出口网关的镜像：python3 加 nft（gateway.Dockerfile）


def gateway_ok() -> bool:
    return (
        _docker_ok() and subprocess.run(["docker", "image", "inspect", GW_IMAGE], capture_output=True).returncode == 0
    )


NEEDS = f"需要 Docker、本地镜像 python:3.12-slim 与出口网关的镜像 {GW_IMAGE}"
pytestmark = pytest.mark.skipif(not gateway_ok(), reason=NEEDS)
KEY = (f"k{i}" for i in itertools.count(1))
SMALL = Limits(cpu=1.0, mem_mb=256, pids=128, wall_s=0)


def docker(*args: str) -> str:
    return subprocess.run(["docker", *args], capture_output=True).stdout.decode().strip()


def make(tmp_path, realm: str) -> TaskEnvs:
    return TaskEnvs(
        DockerExecutor(FakeGraph(), MemBlobs(), "tok-exec"), realm, tmp_path / "state", gateway_image=GW_IMAGE
    )


def clean(realm: str) -> None:
    for name in docker("ps", "-aq", "--filter", f"label={REALM}={realm}").split():
        docker("rm", "-f", "-v", name)
    for net in docker("network", "ls", "-q", "--filter", f"label={REALM}={realm}").split():
        docker("network", "rm", net)


@pytest.fixture
def realm():
    r = "t" + uuid.uuid4().hex[:8]
    yield r
    clean(r)


@pytest.fixture
def te(tmp_path, realm):
    return make(tmp_path, realm)


@pytest.fixture
def spec(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    os.chmod(ws, 0o777)
    return compile_spec("t", [], ENV, "r0", False, str(ws), limits=SMALL)


def run(te: TaskEnvs, cmd: str, pid: str = "p1", **kw):
    return te.exec(pid, cmd, next(KEY), **kw)


def registered(te: TaskEnvs) -> list[dict]:
    """执行层登记过的留档（出处那一栏），按登记的先后。"""
    return [ops[0]["body"] for _, _, _, ops in te.ex.graph.calls]


def until(cond, timeout_s: float = 20.0) -> bool:
    end = time.monotonic() + timeout_s
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.05)
    return bool(cond())


# ---------------------------------------------------------------- 006-12 寿命、换届、标签


def test_one_environment_per_task_that_no_time_limit_ends(te, spec, realm):
    """环境的寿命不由 Limits.wall_s 定（这里给 1 秒，它照样活着），也不跟着哪个会话：第二次派工用的是同一个，
    装进系统的与写进工作区的都在。标签写的是题与这一套数据，没有租约。"""
    first = te.ensure("p1", compile_spec("t", [], ENV, "r0", False, spec.workspace, limits=Limits(wall_s=1)))
    sid = first["sid"]
    assert first["how"] == "created" and sid == te.sid_of("p1") and realm in sid
    assert run(te, "echo installed > /opt/pkg && echo note > note.txt").exit_code == 0
    cfg = json.loads(docker("inspect", sid))[0]
    assert cfg["Config"]["Cmd"] == ["sleep", "infinity"] and cfg["HostConfig"]["Init"] is True
    labels = cfg["Config"]["Labels"]
    assert (labels[TASK], labels[REALM], labels[LABEL], labels[OWNER]) == ("p1", realm, sid, f"task:{realm}")
    assert LEASE not in labels
    time.sleep(2.5)  # 过了 wall_s 的两倍还在跑
    again = te.ensure("p1", spec)  # 换届：下一个会话来了
    assert (again["how"], again["sid"]) == ("running", sid)
    assert run(te, "cat /opt/pkg note.txt").output == "installed\nnote\n"
    other = te.ensure("p2", spec)  # 别的题是别的环境
    assert other["how"] == "created" and other["sid"] != sid and te.status("p1")["rebuilds"] == 0


@pytest.mark.skipif(not os.environ.get("PD_LONG"), reason="真等 620 秒：PD_LONG=1 时才跑")
def test_the_environment_and_a_job_in_it_outlive_the_old_600_seconds(te, spec):
    """原来的环境到 600 秒自己退出。这里真等过去，其间照巡查的样子每 30 秒清扫一轮：容器还是那一个，
    开头起的后台任务一直在跑，装进系统的东西还在。"""
    te.ensure("p1", spec)
    sid = te.sid_of("p1")
    born = docker("inspect", "--format", "{{.Id}} {{.State.StartedAt}}", sid)
    assert run(te, "echo installed > /opt/pkg").exit_code == 0
    job = run(te, "while true; do date +%s; sleep 10; done", background=True).job
    end = time.monotonic() + 620
    while time.monotonic() < end:
        time.sleep(30)
        sweep_orphans()
        te.ex.reclaim(lambda lease: 10_000.0)
        assert te.tend(lambda pid: TaskState()) == []
    assert docker("inspect", "--format", "{{.Id}} {{.State.StartedAt}}", sid) == born
    assert run(te, "cat /opt/pkg").output == "installed\n"
    tail = te.job_tail("p1", job)
    ticks = [int(x) for x in tail["output"].split()]
    assert tail["state"] == "running" and len(ticks) >= 60 and ticks[-1] - ticks[0] >= 600
    st = te.status("p1")
    assert (st["rebuilds"], st["hibernations"], st["state"]) == (0, 0, "running") and st["age_s"] >= 620
    assert te.job_stop("p1", job)["state"] == "stopped"


def test_using_a_task_before_it_has_an_environment_is_an_ordinary_error(te):
    with pytest.raises(SandboxGone, match="先 ensure"):
        te.exec("p404", "true", "k")
    assert te.take_notices("p404") == [] and te.hibernate("p404") == []
    te.destroy("p404")  # 幂等：没有也不抛


# ---------------------------------------------------------------- 006-12、006-14 不在了自动重建


def test_a_removed_container_is_rebuilt_on_the_next_command_and_says_so(te, spec):
    te.ensure("p1", spec)
    assert run(te, "echo kept > kept.txt && echo gone > /opt/gone").exit_code == 0
    docker("rm", "-f", te.sid_of("p1"))  # 被外面清掉了
    r = run(te, "cat kept.txt")  # 不抛 SandboxGone
    assert (r.ended_by, r.reason, r.exit_code, r.artifact) == ("not_run", "env_rebuilt", None, None)
    assert "已经重建好" in r.output and "这条命令没有执行，请重发" in r.output and "SandboxGone" not in r.output
    assert run(te, "cat kept.txt; test -e /opt/gone || echo system-gone").output == "kept\nsystem-gone\n"
    st = te.status("p1")
    assert (st["rebuilds"], st["state"]) == (1, "running")
    assert len(registered(te)) == 2  # 没执行的那一条不登记


def test_an_environment_that_cannot_come_back_is_reported_not_raised(te, spec, tmp_path):
    te.ensure("p1", spec)
    docker("rm", "-f", te.sid_of("p1"))
    te._envs["p1"].spec = compile_spec("t", [], {**ENV, "base": "pd-no-such-image:0"}, "r0", False, spec.workspace)
    one, two = run(te, "true"), run(te, "true")
    assert (one.ended_by, one.reason) == ("not_run", "env_lost") == (two.ended_by, two.reason)
    assert "执行环境起不来" in one.output and "第 1 次" in one.output and "第 2 次" in two.output
    assert "这条命令没有执行" in one.output
    te._envs["p1"].spec = spec  # 毛病好了
    back = run(te, "true")
    assert (back.ended_by, back.reason) == ("not_run", "env_rebuilt")
    assert run(te, "echo ok").output == "ok\n"
    assert te.sid_of("p1") in names() and f"{te.sid_of('p1')}-net" in names("net")


def test_a_container_service_that_does_not_answer_is_reported_and_nothing_is_torn_down(te, spec):
    te.ensure("p1", spec)
    assert run(te, "echo kept > /opt/kept").exit_code == 0
    te._states = lambda *names: ["unknown"] * len(names)  # 容器服务没答
    one, two = run(te, "true"), run(te, "true")
    assert (one.ended_by, one.reason) == ("not_run", "env_lost") == (two.ended_by, two.reason)
    assert "容器服务没有应答" in one.output and "第 1 次" in one.output and "第 2 次" in two.output
    assert te.tend(lambda pid: TaskState(waiting_s=9999.0)) == []  # 不知道它在不在跑：不休眠
    del te._states  # 又答了
    assert run(te, "cat /opt/kept").output == "kept\n"  # 还是原来那个容器：没答不等于没了，不重建
    assert te.status("p1")["rebuilds"] == 0


def test_a_command_running_when_the_environment_vanishes_ends_as_env_lost(te, spec):
    te.ensure("p1", spec)
    sid = te.sid_of("p1")
    threading.Timer(1.0, lambda: docker("rm", "-f", sid)).start()
    r = run(te, "echo started; sleep 60")
    assert (r.ended_by, r.reason, r.exit_code) == ("killed", "env_lost", None)
    assert r.output.startswith("started\n") and "执行环境在这条命令运行期间没了" in r.output
    assert "已经重建好" in r.output and r.artifact is not None  # 跑出来的那一段照常留档
    assert run(te, "echo back").output == "back\n" and te.status("p1")["rebuilds"] == 1


def test_the_agent_can_ask_for_a_rebuild(te, spec):
    te.ensure("p1", spec)
    run(te, "echo broken > /opt/mess && echo mine > mine.txt")
    bg = run(te, "sleep 120", background=True)
    st = te.rebuild("p1")
    assert (st["rebuilds"], st["state"]) == (1, "running")
    assert run(te, "test -e /opt/mess || echo clean; cat mine.txt").output == "clean\nmine\n"
    (job,) = te.jobs("p1")
    assert (job["job"], job["state"], job["reason"]) == (bg.job, "killed", "env_rebuilt")


# ---------------------------------------------------------------- 006-12 休眠与唤醒


def test_hibernation_stops_without_removing_and_the_next_use_wakes_it(te, spec):
    te.ensure("p1", spec)
    sid = te.sid_of("p1")
    run(te, "echo pkg > /opt/pkg && echo file > file.txt")
    t0 = time.monotonic()
    assert te.hibernate("p1") == []
    assert time.monotonic() - t0 < 8  # 带初始进程：不等满停容器的宽限
    assert te.status("p1")["state"] == "stopped" and sid in names()  # 停而不删
    assert te.hibernate("p1") == []  # 已经停着：不重复
    woke = te.ensure("p1", spec)
    assert (woke["how"], woke["sid"]) == ("woke", sid)
    assert run(te, "cat /opt/pkg file.txt").output == "pkg\nfile\n"
    te.hibernate("p1")
    r = run(te, "cat /opt/pkg")  # 没有先 ensure，直接来一条命令：照样唤醒，命令照常执行
    assert (r.output, r.ended_by) == ("pkg\n", "exit")
    st = te.status("p1")
    assert (st["hibernations"], st["rebuilds"]) == (2, 0)


def test_jobs_running_at_hibernation_are_kept_on_record_and_reported_after_waking(te, spec):
    te.ensure("p1", spec)
    bg = run(te, "echo before-sleep; sleep 300", background=True)
    assert until(lambda: "before-sleep" in te.job_tail("p1", bg.job)["output"])
    assert te.hibernate("p1") == [bg.job]
    (job,) = te.jobs("p1")
    assert (job["state"], job["ended_by"], job["reason"], job["exit_code"]) == (
        "hibernated",
        "hibernated",
        "hibernated",
        None,
    )
    (body,) = registered(te)  # 到被停那一刻为止的输出照常登记
    assert body["class"] == "exec" and body["exec"]["tool"] == "shell:background:hibernated"
    assert body["exec"]["exit_code"] is None and te.ex.blobs.get(body["hash"]) == b"before-sleep\n"
    r = run(te, "echo awake")  # 再开工的第一条工具返回里说明
    (note,) = r.notices
    assert (note["kind"], note["jobs"], note["reason"]) == ("hibernated", [bg.job], "hibernated")
    assert f"因为执行环境休眠被停了：{bg.job}" in note["text"] and job["artifact"] in note["text"]
    assert run(te, "true").notices == []  # 说过一次就不再说


def test_closing_the_executor_stops_environments_and_keeps_them(te, spec):
    te.ensure("p1", spec)
    run(te, "echo pkg > /opt/pkg")
    te.close()
    te.ex.close()
    assert te.sid_of("p1") in names() and te.status("p1")["state"] == "stopped"
    assert te.ensure("p1", spec)["how"] == "woke" and run(te, "cat /opt/pkg").output == "pkg\n"


# ---------------------------------------------------------------- 006-12 重启后认领、清扫的判据


def test_a_restarted_executor_adopts_environments_by_task(te, spec, tmp_path, realm):
    te.ensure("p1", spec)
    run(te, "echo pkg > /opt/pkg")
    bg = run(te, "sleep 300", background=True)
    after = make(tmp_path, realm)  # 进程重启：在册表是空的，属主进程换了
    assert after.adopt() == ["p1"] and after.adopt() == []
    with pytest.raises(SandboxGone):
        after.exec("p1", "true", "k")  # 认领只是记下；有会话来用（ensure）才接上
    got = after.ensure("p1", spec)
    assert (got["how"], got["sid"]) == ("adopted", te.sid_of("p1"))
    r = after.exec("p1", "cat /opt/pkg", "k-after")
    assert r.output == "pkg\n"  # 同一个容器，装过的都在
    (note,) = r.notices  # 那时在跑的后台任务：采集丢了，照实说
    assert (note["kind"], note["jobs"], note["reason"]) == ("jobs_lost", [bg.job], "env_lost")
    assert after.jobs("p1")[0]["state"] == "lost" and after.status("p1")["rebuilds"] == 0
    assert after.exec("p1", "sleep 100", "k-next", background=True).job == "j_2"  # 任务号接着编
    assert make(tmp_path, "other" + realm).adopt() == []  # 别的一套数据不认它


def test_orphan_sweep_never_touches_task_environments(te, spec):
    """属主标签不是一个进程：起它的进程死了它也不是孤儿。按进程死活清扫的那一条看见它也不动。"""
    te.ensure("p1", spec)
    sid = te.sid_of("p1")
    assert sid not in sweep_orphans()
    assert sid in names() and f"{sid}-net" in names("net")
    assert te.ex.reclaim(lambda lease: 10_000.0) == [] and sid in names()  # 按租约回收的那一条也不动
    assert te.ex.destroy_lease("") == [] and sid in names()  # 它不归哪个租约：空的租约号什么也不销毁
    te.ex.close()  # 执行器退出时销毁的是按租约的沙箱，不是它
    assert sid in names() and run(te, "echo still").output == "still\n"


def test_tend_clears_environments_of_closed_or_missing_tasks_only(te, spec, tmp_path):
    for pid in ("open", "just-closed", "long-closed", "missing", "unknown", "faulty"):
        te.ensure(pid, spec)
    now = [1000.0]
    te._clock = lambda: now[0]
    for env in te._envs.values():
        env.seen = now[0]

    def view(pid: str) -> TaskState | None:
        if pid == "faulty":
            raise RuntimeError("账读不出来")
        return {
            "open": TaskState(),
            "just-closed": TaskState(closed_s=30.0),
            "long-closed": TaskState(closed_s=601.0),
            "missing": TaskState(exists=False),
            "unknown": None,
        }[pid]

    assert te.tend(view) == [te.sid_of("long-closed")]  # 题不存在的那个才认识它一会儿，先不动
    now[0] += MISSING_GRACE_S + 1
    assert te.tend(view) == [te.sid_of("missing")]
    left = names()
    gone = {te.sid_of("long-closed"), te.sid_of("missing")}
    assert gone.isdisjoint(left) and not {f"{s}-net" for s in gone} & names("net")
    assert {te.sid_of(p) for p in ("open", "just-closed", "unknown", "faulty")} <= left
    assert not (tmp_path / "state" / f"{te.sid_of('missing')}.json").exists()
    assert te.tend(view, close_grace_s=10.0) == [te.sid_of("just-closed")]  # 宽限是参数


def test_tend_hibernates_only_what_has_waited_long_enough_and_is_not_in_use(te, spec):
    for pid in ("working", "waiting-a-bit", "waiting-long", "in-use"):
        te.ensure(pid, spec)
    holds = threading.Thread(target=lambda: run(te, "sleep 4", pid="in-use"))
    holds.start()
    assert until(lambda: te._envs["in-use"].waiters == 1)
    waits = {"working": None, "waiting-a-bit": 1799.0, "waiting-long": 1800.0, "in-use": 5000.0}
    assert te.tend(lambda pid: TaskState(waiting_s=waits[pid])) == [te.sid_of("waiting-long")]
    states = {pid: te.status(pid)["state"] for pid in waits}
    assert states == {"working": "running", "waiting-a-bit": "running", "waiting-long": "stopped", "in-use": "running"}
    holds.join()
    assert te.tend(lambda pid: TaskState(waiting_s=waits[pid]), hibernate_s=60.0) == [
        te.sid_of("in-use"),
        te.sid_of("waiting-a-bit"),
    ]


def test_tend_adopts_what_an_earlier_process_left_and_clears_it_once_the_task_is_closed(te, spec, tmp_path, realm):
    te.ensure("p1", spec)
    after = make(tmp_path, realm)
    assert after.tend(lambda pid: TaskState()) == [] and "p1" in after._envs
    te.ensure("p2", spec)  # 认领不是每轮都问容器服务：隔一段时间问一次
    now = [after._clock()]
    after._clock = lambda: now[0]
    assert after.tend(lambda pid: TaskState()) == [] and "p2" not in after._envs
    now[0] += ADOPT_EVERY_S
    assert after.tend(lambda pid: TaskState()) == [] and "p2" in after._envs
    after.destroy("p2")
    assert after.tend(lambda pid: TaskState(closed_s=9999.0)) == [te.sid_of("p1")]
    assert te.sid_of("p1") not in names() and f"{te.sid_of('p1')}-net" not in names("net")


def test_what_is_left_of_an_environment_is_adopted_too_and_cleared_once_the_task_is_closed(tmp_path, realm, spec):
    """执行容器被外面删了，剩下它名下的闸门与网络：孤儿清扫不碰带题号的，所以认领要认到它们，题关了才清得掉。"""
    with EnvManager() as envs:
        target = envs.start(f"pdt-{uuid.uuid4().hex[:8]}", IMAGE, command=SERVE, ready_port=8080)
        scope = [{"resource": "net", "pattern": f"{target}:8080", "actions": ["connect"], "risk": "r0"}]
        te = make(tmp_path, realm)
        te.ensure("p1", compile_spec("t", scope, ENV, "r0", False, spec.workspace, limits=SMALL))
        sid = te.sid_of("p1")

        def mine() -> list[str]:
            return docker("ps", "-a", "--filter", f"label={LABEL}={sid}", "--format", "{{.Names}}").split()

        docker("rm", "-f", sid)
        assert mine() and sid not in mine() and f"{sid}-net" in names("net")  # 闸门与网络还在
        sweep_orphans()
        assert mine() and f"{sid}-net" in names("net")  # 孤儿清扫不碰
        after = make(tmp_path, realm)
        assert after.adopt() == ["p1"]
        assert after.tend(lambda pid: TaskState(closed_s=9999.0)) == [sid]
        assert not mine() and not {f"{sid}-net", f"{sid}-up-net"} & names("net")
        assert target in names()  # 目标容器只摘网，不删


def test_a_state_file_that_cannot_be_read_is_treated_as_absent(te, spec, tmp_path, realm):
    te.ensure("p1", spec)
    f = tmp_path / "state" / f"{te.sid_of('p1')}.json"
    for broken in ("{", "[]", json.dumps({"pid": "p1", "jobs": {"j_1": {"state": "running"}}, "next_job": "x"})):
        f.write_text(broken)
        after = make(tmp_path, realm)
        assert after.adopt() == ["p1"]  # 不抛
        assert after.ensure("p1", spec)["how"] == "adopted" and after.jobs("p1") == []
        assert run(after, "echo ok").output == "ok\n"


def test_hibernating_when_idle_never_cuts_a_command_that_has_just_started(te, spec):
    """清扫看“没有调用等在前台”与真去停之间，可能正好有一条命令起来：停之前拿着锁再看一遍。"""
    te.ensure("p1", spec)
    env = te._envs["p1"]
    out: list = []
    with env.lock:  # 命令的起步与休眠都要这把锁
        cmd = threading.Thread(target=lambda: out.append(run(te, "sleep 2; echo done")))
        cmd.start()
        time.sleep(0.3)
        sweep = threading.Thread(target=lambda: out.append(te.tend(lambda pid: TaskState(waiting_s=9999.0))))
        sweep.start()
        time.sleep(0.3)
    cmd.join()
    sweep.join()
    results = {type(x).__name__: x for x in out}
    r = results["ExecResult"]
    if results["list"] == []:  # 命令先拿到锁：清扫看见有人在等，不停
        assert (r.ended_by, r.exit_code, r.output) == ("exit", 0, "done\n")
    else:  # 清扫先拿到锁：先停下，命令随后把环境唤醒再跑
        assert results["list"] == [te.sid_of("p1")] and (r.ended_by, r.output) == ("exit", "done\n")
        assert te.status("p1")["hibernations"] == 1


# ---------------------------------------------------------------- 006-12 资源上限


def test_limits_take_half_of_what_the_host_has_when_the_host_has_less():
    assert fit(TASK_LIMITS, 8, 16384) == (TASK_LIMITS, ())
    assert fit(TASK_LIMITS, 4, 8192) == (TASK_LIMITS, ())  # 正好够：原样
    assert fit(TASK_LIMITS, 2, 16384) == (Limits(cpu=1.0, mem_mb=8192, pids=1024, wall_s=0), ("cpu",))
    assert fit(TASK_LIMITS, 2, 3900) == (Limits(cpu=1.0, mem_mb=1950, pids=1024, wall_s=0), ("cpu", "mem"))
    assert fit(TASK_LIMITS, 0, 0) == (TASK_LIMITS, ())  # 宿主的数读不到：原样用
    assert (TASK_LIMITS.cpu, TASK_LIMITS.mem_mb, TASK_LIMITS.pids) == (4.0, 8192, 1024)


def test_the_container_gets_the_fitted_limits_and_status_says_what_was_halved(tmp_path, realm, spec):
    te = TaskEnvs(
        DockerExecutor(FakeGraph(), MemBlobs(), "tok-exec"), realm, host=lambda: (1, 1024), gateway_image=GW_IMAGE
    )
    want = compile_spec("t", [], ENV, "r0", False, spec.workspace, limits=Limits(cpu=4.0, mem_mb=8192, pids=300))
    got = te.ensure("p1", want)
    assert got["halved"] == ["cpu", "mem"] and (got["limits"].cpu, got["limits"].mem_mb) == (0.5, 512)
    host = json.loads(docker("inspect", got["sid"]))[0]["HostConfig"]
    assert (host["NanoCpus"], host["Memory"], host["PidsLimit"]) == (500_000_000, 512 * 1024 * 1024, 300)
    assert te.status("p1")["limits"] == {"cpu": 0.5, "mem_mb": 512, "pids": 300, "halved": ["cpu", "mem"]}


# ---------------------------------------------------------------- 006-12 出站目标跟着环境走


def test_allowed_targets_stay_reachable_across_hibernation_and_rebuild_and_follow_the_scope(te, spec, tmp_path):
    with EnvManager() as envs:
        target = envs.start(f"pdt-{uuid.uuid4().hex[:8]}", IMAGE, command=SERVE, ready_port=8080)
        scope = [{"resource": "net", "pattern": f"{target}:8080", "actions": ["connect"], "risk": "r0"}]
        allowed = compile_spec("t", scope, ENV, "r0", False, spec.workspace, limits=SMALL)
        # 读到上游的应答才算通：只连一下就退出的话，命令可能先于闸门记下这条连接结束，访问摘要读早了会漏
        get = "python -c \"import urllib.request as u; u.urlopen('http://{h}:{p}/', timeout=5).read()\""
        hit, miss = get.format(h=target, p=8080), get.format(h=target, p=8081)
        te.ensure("p1", allowed)
        r = run(te, hit)
        assert r.exit_code == 0 and r.provenance["touched"] == [f"net:{target}:8080"]
        assert run(te, miss).exit_code != 0  # 没写明的口照旧不通
        te.hibernate("p1")
        assert not [n for n in names() if n.startswith(f"{te.sid_of('p1')}-gate")]  # 休眠时出口一并拆掉
        assert te.ensure("p1", allowed)["how"] == "woke" and run(te, hit).exit_code == 0
        te.rebuild("p1")
        assert run(te, hit).exit_code == 0
        assert te.ensure("p1", spec)["how"] == "running"  # 范围收回了：闸门对齐过去
        assert run(te, hit).exit_code != 0 and te.status("p1")["targets"] == []
        te.destroy("p1")  # 目标容器只摘网，不删
        assert target in names()


# ---------------------------------------------------------------- 006-13 到时不杀，转后台


def test_a_command_past_its_wait_moves_to_the_background_and_keeps_running(te, spec):
    te.ensure("p1", spec)
    t0 = time.monotonic()
    r = run(te, "echo one; sleep 3; echo two; exit 5", wait_s=1)
    assert time.monotonic() - t0 < 2.5
    assert (r.ended_by, r.reason, r.job, r.exit_code, r.artifact) == ("background", "", "j_1", None, None)
    assert r.output.startswith("one\n") and "已转到后台，任务号 j_1" in r.output and "不是留档" in r.output
    assert registered(te) == []  # 运行中读到的不登记
    tail = te.job_tail("p1", "j_1")
    assert (tail["state"], tail["final"], tail["artifact"], tail["output"]) == ("running", False, None, "one\n")
    done = te.job_wait("p1", "j_1", wait_s=30)  # 没有被杀：自己跑完，退出码是它自己的
    assert (done["state"], done["exit_code"], done["final"], done["output"]) == ("exited", 5, True, "one\ntwo\n")
    (body,) = registered(te)
    assert body["class"] == "exec" and body["exec"]["tool"] == "shell:background"
    assert body["exec"]["command"].startswith("echo one") and body["exec"]["exit_code"] == 5
    assert te.ex.blobs.get(body["hash"]) == b"one\ntwo\n" and done["artifact"] == "a_1"
    nxt = run(te, "echo next")  # 下一次工具返回里带通知：任务号、退出码、留档编号
    (note,) = nxt.notices
    assert (note["kind"], note["job"], note["exit_code"], note["artifact"]) == ("job_done", "j_1", 5, "a_1")
    assert "后台任务 j_1 结束了：退出码 5" in note["text"] and "a_1" in note["text"]
    assert nxt.output == "next\n" and registered(te)[1]["exec"]["tool"] == "shell"  # 前台的出处照旧
    assert run(te, "true").notices == [] and te.take_notices("p1") == []


def test_background_true_returns_at_once_and_jobs_lists_what_ran(te, spec):
    te.ensure("p1", spec)
    t0 = time.monotonic()
    a = run(te, "sleep 2; echo a-done", background=True)
    b = run(te, "echo b-done", background=True)
    assert time.monotonic() - t0 < 1.5 and (a.job, b.job, a.ended_by) == ("j_1", "j_2", "background")
    assert until(lambda: te.jobs("p1")[1]["state"] == "exited")
    first, second = te.jobs("p1")
    assert (first["job"], first["state"], first["cmd"]) == ("j_1", "running", "sleep 2; echo a-done")
    assert (second["job"], second["exit_code"], second["artifact"]) == ("j_2", 0, "a_1")
    assert te.job_wait("p1", "j_1", wait_s=20)["output"] == "a-done\n"
    assert [n["job"] for n in te.take_notices("p1")] == ["j_2", "j_1"]  # 别的工具返回时由适配层取走
    with pytest.raises(NoSuchJob):
        te.job_tail("p1", "j_9")
    assert te.status("p1")["jobs"] == te.jobs("p1")


def test_stopping_a_job_kills_its_whole_tree_and_keeps_the_output(te, spec):
    te.ensure("p1", spec)
    bg = run(te, "echo up; sleep 311 & sleep 312 & (sleep 313; echo never) ; wait", background=True)
    count = "for f in /proc/[0-9]*/cmdline; do tr '\\0' ' ' < $f 2>/dev/null; echo; done | grep -c '^sleep 31[123]'"
    assert until(lambda: run(te, count).output.strip() == "3")
    t0 = time.monotonic()
    out = te.job_stop("p1", bg.job)
    assert time.monotonic() - t0 < 10
    assert (out["state"], out["ended_by"], out["reason"], out["exit_code"], out["final"]) == (
        "stopped",
        "stopped",
        "",
        None,
        True,
    )
    # 壳在自己被杀之前可能来得及报一句子进程被杀了：那也是它真的输出
    assert out["output"].startswith("up\n") and "never" not in out["output"] and out["artifact"] is not None
    assert run(te, count).output.strip() == "0"  # 后代也都没了
    assert te.job_stop("p1", bg.job)["state"] == "stopped"  # 已经结束的原样返回
    assert all(n["kind"] != "job_done" for n in te.take_notices("p1"))  # 自己停的不用再通知


def test_echo_is_32k_and_says_how_long_the_whole_output_is(te, spec):
    te.ensure("p1", spec)
    n = 3 * ECHO_TASK
    r = run(te, f"python -c \"print('x' * {n})\"")
    assert r.truncated and len(r.output.encode()) < ECHO_TASK + 300 and len(te.ex.blobs.get(r.blob)) == n + 1
    half = ECHO_TASK // 2
    assert f"全文 {n + 1} 字节，这里省略第 {half} 到第 {n + 1 - half} 字节" in r.output and "show" in r.output
    small = run(te, f"python -c \"print('y' * {ECHO_TASK - 1})\"")
    assert not small.truncated and len(small.output) == ECHO_TASK


# ---------------------------------------------------------------- 006-14 原因码


def test_hitting_the_memory_limit_is_a_reason_code_and_the_environment_survives(te, tmp_path, spec):
    te.ensure("p1", compile_spec("t", [], ENV, "r0", False, spec.workspace, limits=Limits(mem_mb=64, wall_s=0)))
    r = run(te, "echo start; exec python -c 'x = bytearray(400 * 1024 * 1024); print(len(x))'")
    assert (r.exit_code, r.ended_by, r.reason) == (137, "oom", "mem_limit")
    assert "start" in r.output and "内存上限 64 MB" in r.output
    ok = run(te, "exit 137")  # 命令自己以 137 退出、没有内存事件：不是环境的事
    assert (ok.ended_by, ok.reason) == ("killed", "") and te.status("p1")["rebuilds"] == 0
    plain = run(te, "exit 3")
    assert (plain.exit_code, plain.ended_by, plain.reason) == (3, "exit", "")


def test_the_codes_are_the_ones_the_friction_ruler_reads():
    """量具（liangju 的摩擦分类）按这些取值机械判环境性的失败；改名要两边一起改。"""
    from paoding_executor.taskenv import _ENDS

    ends, reasons = {e for e, _ in _ENDS.values()}, {r for _, r in _ENDS.values()}
    assert ends == {"hibernated", "stopped", "killed"}
    assert reasons - {""} == {"hibernated", "env_rebuilt", "env_lost"}
