"""伴随服务（executor.companions）：部署登记的本机容器名，例如连评测台的中继。需要本机 Docker、python:3.12-slim
与网关镜像；没有时跳过。

规则里写到本机容器时，执行层在建环境、范围变动时把它接进这道题的任务网络（别名就是它的名字）。只接这一次：
它在建环境时还没起，名字就当外面的名字去解析，之后它起来了也不改；它被删了同名重建，旧容器连同任务网络上的
那一头一起没了，名字从此解析不到（2026-12-06 第二轮评测里“规则批了 r1，名字就是解析不到”）。登记了的伴随
服务，规则写到它就按本机容器办，不论那一刻它在不在；巡查每轮看一眼，不在它该在的任务网络上就接回去。
"""

import os
import time
import uuid

import pytest
from test_docker import IMAGE, FakeGraph, MemBlobs
from test_egress import GET, SERVE, docker, docker_only, realm, run, spec_of, wan, ws  # noqa: F401  （后三个是夹具）
from test_taskenv import GW_IMAGE

from paoding_executor.contract import DockerExecutor, TaskEnvs
from paoding_executor.runtime import bind_args

HELLO = "hello from the relay"
# 执行环境里的解析器说这个名字解析不出地址（问到的是不存在，还是存在而没有地址，看那一刻容器服务怎么答）
GONE = ("Name or service not known", "No address associated with hostname")


@pytest.fixture
def relay(tmp_path):
    """演中继：一台本机容器，8080 上回 hello.txt。start() 起一个（同名的旧的先删掉，演“评测台那边重建了中继”）。"""
    name = f"pd-relay-{uuid.uuid4().hex[:6]}"
    srv = tmp_path / "relay"
    srv.mkdir()
    (srv / "hello.txt").write_text(HELLO + "\n")
    os.chmod(srv, 0o755)

    def start() -> None:
        docker("rm", "-f", "-v", name)
        args = ["run", "-d", "--name", name, *bind_args(srv, "/srv", readonly=True)]
        docker(*args, IMAGE, "python", "-u", "-c", SERVE, check=True)
        end = time.monotonic() + 30
        while "Serving HTTP" not in docker("logs", name) and time.monotonic() < end:  # 等它开始听
            time.sleep(0.1)

    yield name, start
    docker("rm", "-f", "-v", name)


def envs(tmp_path, realm: str, world, companions: tuple[str, ...] = ()) -> TaskEnvs:  # noqa: F811
    ex = DockerExecutor(FakeGraph(), MemBlobs(), "tok-exec")
    return TaskEnvs(
        ex,
        realm,
        tmp_path / "state",
        gateway_image=GW_IMAGE,
        wan=world.net,
        resolvers=[world.ip("dns")],
        companions=companions,
    )


def nets_of(name: str) -> list[str]:
    return docker("inspect", "-f", "{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}", name).split()


def ask(te: TaskEnvs, name: str):
    return run(te, GET.format(h=name, p=8080))


def unresolved(r) -> bool:
    return r.exit_code != 0 and any(x in r.output for x in GONE)


def round_of(te: TaskEnvs) -> list[str]:
    """巡查的一轮：组装层答“不知道这道题现在怎样”，环境本身一个都不动，只有认领与接回。"""
    return te.tend(lambda pid: None)


@docker_only
def test_a_companion_rebuilt_under_its_name_is_put_back_on_the_task_network_by_the_next_round(
    tmp_path,
    realm,  # noqa: F811
    wan,  # noqa: F811
    ws,  # noqa: F811
    relay,
):
    name, start = relay
    start()
    te = envs(tmp_path, realm, wan, companions=(name,))
    sid = te.ensure("p1", spec_of(ws, rules=[f"{name}:8080"]))["sid"]
    assert ask(te, name).output == HELLO + "\n"
    start()  # 评测台那边删了中继、同名重建：任务网络上那一头跟着旧容器没了
    assert unresolved(ask(te, name))
    assert round_of(te) == []  # 巡查这一轮没有动任何环境
    assert f"{sid}-net" in nets_of(name)  # 只是把伴随服务接了回去
    assert ask(te, name).output == HELLO + "\n"
    te.destroy("p1")  # 销毁时照旧只把它从任务网络上摘下来，不动它本身
    assert f"{sid}-net" not in nets_of(name) and nets_of(name)


@docker_only
def test_a_companion_that_is_not_up_when_the_environment_is_built_is_put_on_once_it_starts(
    tmp_path,
    realm,  # noqa: F811
    wan,  # noqa: F811
    ws,  # noqa: F811
    relay,
):
    name, start = relay
    te = envs(tmp_path, realm, wan, companions=(name,))
    te.ensure("p1", spec_of(ws, rules=[f"{name}:8080"]))  # 中继还没起：建环境照常建成
    assert unresolved(ask(te, name))
    round_of(te)
    assert unresolved(ask(te, name))  # 它不在：巡查等它
    start()
    round_of(te)
    assert ask(te, name).output == HELLO + "\n"


@docker_only
def test_without_the_registration_a_target_that_starts_late_waits_for_the_next_dispatch(
    tmp_path,
    realm,  # noqa: F811
    wan,  # noqa: F811
    ws,  # noqa: F811
    relay,
):
    """对照：没登记时，建环境那一刻不是容器的名字按外面的名字去解析；它起来之后巡查也不管，要等下一次派工
    （再一次 ensure）重新编放行表才认出它是本机容器。"""
    name, start = relay
    te = envs(tmp_path, realm, wan)
    spec = spec_of(ws, rules=[f"{name}:8080"])
    te.ensure("p1", spec)
    start()
    round_of(te)
    assert unresolved(ask(te, name))
    te.ensure("p1", spec)  # 下一个会话来了
    assert ask(te, name).output == HELLO + "\n"


@docker_only
def test_registering_a_companion_grants_nothing(
    tmp_path,
    realm,  # noqa: F811
    wan,  # noqa: F811
    ws,  # noqa: F811
    relay,
):
    """登记只说“这个名字是一台本机容器”。规则里没有它的题：不接进任务网络，名字不答，连不上。"""
    name, start = relay
    start()
    te = envs(tmp_path, realm, wan, companions=(name,))
    sid = te.ensure("p1", spec_of(ws))["sid"]
    round_of(te)
    assert ask(te, name).reason == "egress_denied" and f"{sid}-net" not in nets_of(name)
    te.ensure("p1", spec_of(ws, rules=[f"{name}:8080"]))  # 人批了
    assert ask(te, name).output == HELLO + "\n"
    te.ensure("p1", spec_of(ws))  # 人撤了：摘下来，巡查也不再接回去
    round_of(te)
    assert ask(te, name).reason == "egress_denied" and f"{sid}-net" not in nets_of(name)
