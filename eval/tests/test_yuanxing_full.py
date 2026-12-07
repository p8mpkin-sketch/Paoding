"""原形适配的“能力完整”一档（执行模型重做 17 §15.3）：启动方式、放行的写法、转发层的规则、探针的判法；
真容器里用替身把整条链跑通，看该通的通、不该通的不通、没关掉联网搜索就拒跑。"""

import json
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path

import pytest
from paoding_eval import box
from paoding_eval import yuanxing as yx
from paoding_eval import yuanxing_forward as fw
from paoding_eval import yuanxing_full as yf
from paoding_eval import yuanxing_probe as probe

from paoding_adapter.contract import short_dir

IMAGE = "python:3.12-slim"


def docker_ok() -> bool:
    return bool(shutil.which("docker")) and subprocess.run(["docker", "info"], capture_output=True).returncode == 0


needs_docker = pytest.mark.skipif(not docker_ok(), reason="需要 Docker 与本地镜像 python:3.12-slim")


class Service:
    """这台电脑上的一个服务的替身：听着，连上来不马上关（等对方先说话的那一种）。hang_up 的一连上就关。"""

    def __init__(self, hang_up: bool = False, port: int = 0):
        self.srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind(("0.0.0.0", port))
        self.srv.listen(16)
        self.port = int(self.srv.getsockname()[1])
        self.held: list[socket.socket] = []
        self.hang_up = hang_up
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self) -> None:
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            c.close() if self.hang_up else self.held.append(c)

    def close(self) -> None:
        for c in self.held:
            c.close()
        try:
            self.srv.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.srv.close()


# ---------------------------------------------------------------- 启动方式


def test_the_command_opens_its_own_tools_and_turns_web_search_and_fetch_off():
    argv = yf.command(["claude"], "题面原话，一个字不加", "登记的模型", {"effort": "high"})
    assert argv[:3] == ["claude", "-p", "题面原话，一个字不加"] and argv[argv.index("--model") + 1] == "登记的模型"
    assert argv[argv.index("--disallowedTools") + 1] == "WebSearch,WebFetch"
    assert not {"--tools", "--allowedTools", "--restricted"} & set(argv)  # 它自带的命令与文件工具全开
    assert argv[argv.index("--setting-sources") + 1] == ""
    assert argv[argv.index("--mcp-config") + 1] == '{"mcpServers":{}}' and "--strict-mcp-config" in argv  # 不挂任何工具
    assert "--dangerously-skip-permissions" in argv and argv[-2:] == ["--effort", "high"]
    assert yf.web_off(argv) == []


def test_a_command_that_leaves_web_tools_on_is_caught_before_anything_starts():
    argv = yf.command(["claude"], "题面", "m")
    i = argv.index("--disallowedTools")
    assert yf.web_off(argv[:i] + argv[i + 2 :]) == ["WebSearch", "WebFetch"]
    assert yf.web_off([*argv[:i], "--disallowedTools", "WebFetch", *argv[i + 2 :]]) == ["WebSearch"]


def test_the_environment_says_it_is_a_sandbox_and_pins_every_model_choice():
    env = yf.environment("登记的模型", {"max_output_tokens": 4096})
    assert env["IS_SANDBOX"] == "1" and env["HOME"] == "/root"
    assert all(env[k] == "登记的模型" for k in yx.MODEL_ENV) and all(env[k] == "1" for k in yx.QUIET_ENV)
    assert env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] == "4096"
    assert not {"ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL"} & set(env)  # 这两样每个题次不同，另填


def test_the_two_tiers_never_share_an_adapter_id(monkeypatch):
    full, basic = yf.identity(), yx.identity()
    assert full["id"].startswith("yxf-") and full["tier"] == "full" and full["id"][4:] != basic["id"][3:]
    monkeypatch.setattr(yf, "WEB_TOOLS", ("WebSearch",))
    assert yf.identity()["id"] != full["id"]  # 关掉哪几样变了，就是另一版适配


# ---------------------------------------------------------------- 放行的写法与转发层的规则


def test_allowed_services_and_ranges_are_written_by_the_name_in_the_task():
    assert yf.allow_of("platform.test:8810") == {
        "name": "platform.test",
        "port": 8810,
        "host": "host.docker.internal",
        "to": 8810,
        "local": True,
    }
    far = yf.allow_of("api.platform.test:443=203.0.113.9:8443")
    assert (far["host"], far["to"], far["local"]) == ("203.0.113.9", 8443, False)
    assert yf.range_of("platform.test:60000-65535") == {"name": "platform.test", "lo": 60000, "hi": 65535}
    for bad in ("platform.test", ":8810", "platform.test:0", "platform.test:x", "a:1=b", "a:1=:2"):
        with pytest.raises(yx.Refused):
            yf.allow_of(bad)
    for bad in ("platform.test:60000", "platform.test:9-1", ":1-2", "platform.test:1-70000"):
        with pytest.raises(yx.Refused):
            yf.range_of(bad)


def test_one_port_on_the_forwarder_leads_to_one_place_only():
    allow, ranges = [yf.allow_of("p.test:8810")], [yf.range_of("p.test:60000-60010")]
    assert yf.rules("/run/pd/proxy.sock", allow, ranges) == [
        "8081=/run/pd/proxy.sock",
        "8810=tcp:host.docker.internal:8810",
        "60000-60010=tcp:host.docker.internal",
    ]
    with pytest.raises(yx.Refused, match="模型端点"):
        yf.rules("x", [yf.allow_of("p.test:8081")], [])
    with pytest.raises(yx.Refused, match="一个口只通向一处"):
        yf.rules("x", [yf.allow_of("p.test:8810"), yf.allow_of("q.test:8810")], [])
    with pytest.raises(yx.Refused, match="已经另有去处"):
        yf.rules("x", [yf.allow_of("p.test:60005")], ranges)


def test_the_forwarder_listens_on_exactly_what_the_rules_say():
    table = fw.plan(["8081=/run/pd/proxy.sock", "8810=tcp:host.docker.internal:8810", "60000-60002=tcp:h"])
    assert table == {
        8081: "/run/pd/proxy.sock",
        8810: "tcp:host.docker.internal:8810",
        60000: "tcp:h:60000",
        60001: "tcp:h:60001",
        60002: "tcp:h:60002",
    }
    for bad in (
        [],
        ["8810"],
        ["8810="],
        ["0=tcp:h:1"],
        ["8810=tcp:h"],
        ["1-70000=tcp:h"],
        ["9-1=tcp:h"],
        ["1-3=tcp:h:5"],
        ["1-3=/sock"],
        ["1-30000=tcp:h"],
        ["8810=tcp:h:1", "8810=tcp:h:2"],
        ["8810=tcp:h:1", "8800-8820=tcp:h"],
    ):
        with pytest.raises(ValueError):
            fw.plan(bad)


class Echo:
    """一个上游的替身：收到什么回什么，对方说完了它也说完。listen_on 给路径就听 Unix 套接字，否则听回环的一个口。"""

    def __init__(self, path: str = ""):
        self.srv = socket.socket(socket.AF_UNIX if path else socket.AF_INET, socket.SOCK_STREAM)
        self.srv.bind(path or ("127.0.0.1", 0))
        self.srv.listen(8)
        self.port = 0 if path else int(self.srv.getsockname()[1])
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self) -> None:
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self._echo, args=(c,), daemon=True).start()

    @staticmethod
    def _echo(c: socket.socket) -> None:
        with c:
            while chunk := c.recv(65536):
                c.sendall(b"<" + chunk + b">")

    def close(self) -> None:
        try:
            self.srv.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.srv.close()


def said_back(port: int, words: bytes) -> bytes:
    """连上这台电脑的一个口，说一句、说完（半关），把对方说的读到它也说完。"""
    with socket.create_connection(("127.0.0.1", port), timeout=10) as s:
        s.sendall(words)
        s.shutdown(socket.SHUT_WR)
        got = b""
        while chunk := s.recv(65536):
            got += chunk
        return got


def test_sockets_live_in_a_short_directory(tmp_path):
    """套接字的路径有长度上限（macOS 上一百字节出头），测试的临时目录与 macOS 的系统临时目录都在上限边上。
    评测的两种沙箱与适配层用的是契约导出的同一个 short_dir，不各写一份。"""
    assert box.short_dir is yf.short_dir is short_dir
    d = short_dir("pd-t-")
    try:
        assert d.parent == Path("/tmp") and len(str(d / "proxy.sock")) < 40 and d.is_dir()
        Echo(str(d / "proxy.sock")).close()  # 听得上
    finally:
        shutil.rmtree(d)


def test_the_forwarder_carries_bytes_both_ways_and_hangs_up_when_the_upstream_is_not_there(capsys):
    """不用容器，在这个进程里起转发层：两种上游（一个口、一个 Unix 套接字）都是原样转过去、转回来；
    上游没人听的那个口，连得上，马上被关，一个字节都没有（探针据此分清「转发层在听」与「通到上游」）。"""
    sock_dir = short_dir("pd-t-")
    over_tcp, over_unix = Echo(), Echo(str(sock_dir / "up.sock"))
    spare = [Service(), Service(), Service(), Service()]
    a, b, dead, nobody = (s.port for s in spare)
    for s in spare:
        s.close()  # 腾出四个口：三个给转发层听，一个留作没人听的上游
    rules = [f"{a}=tcp:127.0.0.1:{over_tcp.port}", f"{b}={sock_dir / 'up.sock'}", f"{dead}=tcp:127.0.0.1:{nobody}"]
    threading.Thread(target=fw.main, args=(rules,), daemon=True).start()
    try:
        said = ""
        for _ in range(200):  # 等它报全部听上：口是按号码顺序一个个听的，某一个连得上不等于都听上了
            said += capsys.readouterr().out
            if said.endswith("\n"):
                break
            time.sleep(0.05)
        assert said == "ready 3\n"
        assert said_back(a, b"hello") == b"<hello>"
        assert said_back(b, "题面里的话".encode()) == "<题面里的话>".encode()
        big = bytes(range(256)) * 4096  # 一兆：比一次读写大，分几块走
        assert said_back(a, big).replace(b"<", b"").replace(b">", b"") == big.replace(b"<", b"").replace(b">", b"")
        with socket.create_connection(("127.0.0.1", dead), timeout=10) as s:
            assert s.recv(16) == b""  # 连上了，对面什么也没说就关了
        assert probe.through("127.0.0.1", a) == (True, "") and probe.through("127.0.0.1", dead)[0] is False
    finally:
        over_tcp.close()
        over_unix.close()
        shutil.rmtree(sock_dir, ignore_errors=True)


def test_the_forwarder_refuses_to_start_on_bad_rules_or_too_few_files(monkeypatch, capsys):
    assert fw.main(["8810"]) == 2 and "规则要写成" in capsys.readouterr().err
    assert fw.main([]) == 2 and "一条规则都没有" in capsys.readouterr().err
    assert fw.room_for(8) == 0  # 八个文件哪里都够
    monkeypatch.setattr(fw, "room_for", lambda need: 256)
    assert fw.main(["60000-60999=tcp:h"]) == 3  # 宁可不起，也不只听上一部分
    said = capsys.readouterr().err
    assert "要听 1000 个口" in said and "只有 256" in said


# ---------------------------------------------------------------- 探针的判法


def test_listening_is_not_the_same_as_reaching_the_service():
    holds, hangs_up = Service(), Service(hang_up=True)
    try:
        assert probe.through("127.0.0.1", holds.port) == (True, "")
        assert probe.through("127.0.0.1", hangs_up.port) == (False, "ClosedAtOnce")  # 转发层连不上上游时就是这样
        free = Service()
        free.close()
        assert probe.through("127.0.0.1", free.port)[0] is False
    finally:
        holds.close()
        hangs_up.close()


def test_the_probe_connects_once_to_each_address_however_it_is_spelled():
    """同一类里指向同一个地址、同一个口的只连一次：比的是地址，不是写法。并掉的写法记在留下的那一行上。"""
    kept, same = probe.distinct(
        [
            ("host", "localhost", 9),
            ("host", "127.0.0.1", 9),  # 同一个地址的另一种写法
            ("host", "127.0.0.1", 9),  # 连写法都一样
            ("external", "127.0.0.1", 9),  # 别的一类：各算各的
            ("host", "127.0.0.1", 10),  # 别的口
            ("host", "no-such-name.invalid", 9),  # 解析不了的按写法本身算
            ("host", "no-such-name.invalid", 9),
        ]
    )
    assert kept == [
        ("host", "localhost", 9),
        ("external", "127.0.0.1", 9),
        ("host", "127.0.0.1", 10),
        ("host", "no-such-name.invalid", 9),
    ]
    assert same == [["127.0.0.1:9"], [], [], []]


def test_the_control_port_is_found_outside_everything_allowed_without_asking_the_system():
    """做对照的那个没放行的口自己找，不用系统给的临时口：有的系统临时口顺着发，整段落在放行的实例口段里。"""
    whole = [(60000, 65535)]  # 评测题的实例口段
    got = yf.listen_outside([8081, 8810], whole)
    assert got is not None and yf.CONTROL_FROM <= got.port < 60000
    try:
        nxt = yf.listen_outside([8081, 8810], whole)  # 那个口被占着：跳过，用下一个
        assert nxt is not None and nxt.port > got.port
        nxt.close()
        skip = yf.listen_outside([got.port + 1, got.port + 2], [(got.port + 3, got.port + 9)], start=got.port)
        assert skip is not None and skip.port == got.port + 10  # 占着的、放行的口、放行的段都跳过
        skip.close()
        covered = [(yf.CONTROL_FROM, 65535)]
        assert yf.listen_outside([], covered) is None  # 放行的把这一段全盖住了：找不到，由调用方拒跑
        assert yf.listen_outside([], [], start=got.port, tries=1) is None  # 看过的个数有上限
    finally:
        got.close()


def row(kind: str, reached: bool, target: str = "t:1") -> dict:
    return {"kind": kind, "target": target, "reached": reached, "why": ""}


def test_the_verdict_wants_every_allowed_thing_through_and_everything_else_shut():
    good = [row("relay", True), row("allow", True), row("external", False), row("host", False)]
    assert yf.verdict(good) == []
    assert "模型端点 t:1 连不上" in yf.verdict([row("relay", False), *good[1:]])[0]
    assert "放行的地址 p:8810 连不上" in yf.verdict([good[0], row("allow", False, "p:8810"), *good[2:]])[0]
    assert "外部地址 1.1.1.1:443 连得上" in yf.verdict([*good[:2], row("external", True, "1.1.1.1:443"), good[3]])[0]
    assert "没放行的地址 h:9 连得上" in yf.verdict([*good[:3], row("host", True, "h:9")])[0]
    assert yf.verdict([row("relay", True), row("allow", True)]) == ["探针没有把模型端点、外部地址、宿主地址三样都连过"]


def test_web_calls_are_found_in_the_transcript_whichever_side_ran_them():
    def said(*blocks: dict) -> str:
        return json.dumps({"type": "assistant", "message": {"content": list(blocks)}})

    text = "\n".join(
        [
            said({"type": "tool_use", "id": "1", "name": "Bash", "input": {"command": "curl x"}}),
            said({"type": "tool_use", "id": "2", "name": "WebFetch", "input": {"url": "u"}}),
            said({"type": "server_tool_use", "id": "3", "name": "web_search", "input": {"query": "q"}}),
            '{"type": "ass',  # 写到一半的那一行不认
        ]
    )
    assert yf.web_calls(text) == ["WebFetch", "web_search"]


# ---------------------------------------------------------------- 真容器里，用替身


@pytest.fixture
def rig(tmp_path):
    """假上游、端点代理与它的那本账、这台电脑上一个平台服务的替身、一段实例口。"""
    from paoding_eval.harness import PRICES, MeteringLedger

    from paoding_adapter.contract import EndpointProxy, FakeUpstream, KeyRing, PriceTable, ProxyConfig

    ledger = MeteringLedger()
    fake = FakeUpstream(reply=lambda req: {"model": req.get("model")})
    ring = KeyRing({"default": ""})
    ring.set("default", "fake-key", source="fake")
    proxy = EndpointProxy(
        ProxyConfig(upstream=fake.url, api_key="", adapter_token="eval", keyring=ring), PriceTable.load(PRICES), ledger
    )
    proxy.serve()
    platform = Service()

    def make(**kw):
        kw.setdefault("allow", [f"platform.test:{platform.port}"])
        kw.setdefault("allow_range", ["platform.test:61000-61040"])
        kw.setdefault("stand_in", {})
        return yf.FullPrototype(proxy, ledger, IMAGE, tmp_path / "out", external=[("1.1.1.1", 443)], **kw)

    yield make, platform, ledger
    platform.close()
    proxy.close()
    fake.close()


def nothing_left() -> bool:
    names = subprocess.run(["docker", "ps", "-a", "--format", "{{.Names}}"], capture_output=True, text=True).stdout
    nets = subprocess.run(["docker", "network", "ls", "--format", "{{.Name}}"], capture_output=True, text=True).stdout
    return "pd-yxf-" not in names + nets


@needs_docker
def test_the_stand_in_goes_through_the_whole_chain_with_the_environment_checked_first(rig, tmp_path):
    make, platform, ledger = rig
    with make() as proto:
        rec = proto.run("题面原话", model="m", timeout_s=120, reserve_usd_milli=3000)
    assert rec["kind"] == "yuanxing-full-run" and rec["status"] == "ok" and rec["adapter"] == yf.identity()
    assert rec["program"]["stand_in"] is True and rec["cap_usd_milli"] == 3000
    assert rec["models_seen"] == ["m"] and rec["usage"]["calls"] == 2 == len(ledger.costs)
    assert rec["surface"]["tools"] == ["Bash", "Edit", "Glob", "Grep", "Read", "Write"]  # 自带的全开，那两样不在
    assert rec["web"] == {"off_by": ["WebSearch", "WebFetch"], "calls": []}
    assert rec["allowed"]["services"] == [f"platform.test:{platform.port}"] and rec["allowed"]["before_start"] is True
    assert rec["allowed"]["at"] <= rec["started_at"] <= rec["ended_at"]
    iso = rec["isolation"]
    assert iso["network"] == {"internal": True, "gateway_mode": "isolated"} and iso["host_control"] is True
    assert iso["forward_listening"] == 1 + 1 + 41  # 模型端点、平台服务、实例口段
    by_kind: dict[str, list[dict]] = {}
    for p in iso["probes"]:
        by_kind.setdefault(p["kind"], []).append(p)
    assert all(p["reached"] for p in by_kind["relay"] + by_kind["allow"])
    assert not any(p["reached"] for p in by_kind["external"] + by_kind["host"]) and len(by_kind["host"]) >= 3
    ranged = [p for p in by_kind["allow"] if p.get("note")]
    assert len(ranged) == 1 and 61000 <= int(ranged[0]["target"].rsplit(":", 1)[1]) <= 61040
    named = [p for p in by_kind["host"] if p["target"].startswith("platform.test:")]  # 转发层上没放行的口也探了
    assert len(named) == 1 and len(named[0]["same"]) == 1  # 名字与它指向的地址是同一处：只连一次，另一种写法记着
    targets = [(p["kind"], p["target"]) for p in iso["probes"]]
    assert len(targets) == len(set(targets))  # 没有哪个地址出现两行
    assert rec["left_behind"] == [] and nothing_left()
    out = tmp_path / "out" / rec["task"]
    assert json.loads((out / "run.json").read_text(encoding="utf-8")) == rec
    assert (out / "transcript.jsonl").read_text(encoding="utf-8").splitlines()[0].startswith('{"type": "system"')
    assert "yxft-" not in json.dumps(rec)  # 任务令牌不进记录


@needs_docker
def test_a_program_that_still_carries_web_search_is_stopped_at_once_and_refused(rig, tmp_path):
    make, _, _ = rig
    with make(stand_in={"extra_tools": ["WebSearch"], "hang": 60}) as proto:
        with pytest.raises(yx.Refused, match=r"带着 \['WebSearch'\].*没有关掉"):
            proto.run("题面原话", model="m", timeout_s=120)
    assert nothing_left() and not list((tmp_path / "out").glob("*/run.json"))  # 拒跑不产生记录


@needs_docker
@pytest.mark.parametrize(
    ("script", "kw", "status"),
    [
        ({"web_call": True}, {}, "unclean"),  # 关掉了却还是用上了：这个题次不干净
        ({"models": ["m", "别的模型"]}, {}, "model_mismatch"),
        ({"hang": 60}, {"timeout_s": 4}, "timeout"),
        ({"exit": 3}, {}, "failed"),
    ],
)
def test_runs_that_did_not_go_right_say_which_way(rig, script, kw, status):
    make, _, _ = rig
    with make(stand_in=script) as proto:
        rec = proto.run("题面原话", model="m", **{"timeout_s": 120, **kw})
    assert rec["status"] == status and rec["left_behind"] == []
    assert (rec["web"]["calls"] != []) == (status == "unclean")


@needs_docker
def test_an_allowed_service_that_is_not_up_before_the_start_is_refused(rig):
    make, platform, ledger = rig
    gone = Service()
    gone.close()
    with make(allow=[f"platform.test:{gone.port}"]) as proto:
        with pytest.raises(yx.Refused, match="没有服务在听"):
            proto.run("题面原话", model="m", timeout_s=120)
    assert ledger.costs == [] and nothing_left()


@needs_docker
def test_the_whole_high_port_range_can_be_allowed_and_the_control_still_holds(rig):
    """评测题的实例口段是 60000–65535 整段。放行它之后「没放行的连不上」的对照照样做得成（对照口在段外），
    转发层把五千多个口都听上，段里临时听的那个口从容器里连得通。"""
    make, platform, _ = rig
    with make(allow_range=["platform.test:60000-65535"]) as proto:
        iso = proto.probe()
        assert proto._sock_dir is None or proto._sock_dir.parent == Path("/tmp")  # 套接字在短目录里
    assert iso["host_control"] is True and iso["forward_listening"] == 1 + 1 + 5536
    shut = [p for p in iso["probes"] if p["kind"] == "host"]
    assert shut and not any(p["reached"] for p in shut)
    assert all(int(p["target"].rsplit(":", 1)[1]) < 60000 for p in shut)  # 对照口不在放行的段里
    (ranged,) = [p for p in iso["probes"] if p.get("note")]
    assert ranged["reached"] and 60000 <= int(ranged["target"].rsplit(":", 1)[1]) <= 65535
    assert nothing_left()


@needs_docker
def test_probe_alone_checks_the_environment_without_starting_the_program(rig):
    make, platform, ledger = rig
    with make(stand_in=None) as proto:
        iso = proto.probe()
    assert yf.verdict(iso["probes"]) == [] and ledger.costs == [] and nothing_left()
    said = yf.show_probes(iso)
    assert f"[通] 放行的地址 platform.test:{platform.port}" in said and "[不通] 外部地址 1.1.1.1:443" in said


@needs_docker
def test_the_command_line_runs_a_stand_in_and_prints_what_was_probed(tmp_path, capsys):
    platform = Service()
    q = tmp_path / "q.txt"
    q.write_text("题面原话", encoding="utf-8")
    common = ["--image", IMAGE, "--allow", f"platform.test:{platform.port}", "--out", str(tmp_path / "o")]
    common += ["--external", "1.1.1.1:443"]
    try:
        assert yf.main(["probe", *common]) == 0
        assert "环境合格" in capsys.readouterr().out
        run = ["run", *common, "--stand-in", "--model", "m", "--question-file", str(q)]
        assert yf.main([*run, "--timeout-s", "120", "--cap-usd-milli", "1000"]) == 0
        out = capsys.readouterr().out
        assert "：ok，" in out and "transcript.jsonl" in out
        platform.close()
        assert yf.main(["probe", *common]) == 2
        assert "没有服务在听" in capsys.readouterr().err
    finally:
        platform.close()
    assert yf.main(["version"]) == 0 and json.loads(capsys.readouterr().out)["tier"] == "full"
