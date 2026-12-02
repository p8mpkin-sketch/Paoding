"""原形适配（现行设计 6.3、6.4）：启动方式、读回、六条打勾、冒烟记录够不够格；真容器里用替身把整条链跑通。"""

import copy
import json
import shutil
import subprocess

import pytest
from paoding_eval import yuanxing as yx

IMAGE = "python:3.12-slim"


def docker_ok() -> bool:
    return bool(shutil.which("docker")) and subprocess.run(["docker", "info"], capture_output=True).returncode == 0


needs_docker = pytest.mark.skipif(not docker_ok(), reason="需要 Docker 与本地镜像 python:3.12-slim")


# ---------------------------------------------------------------- 启动方式


def test_the_command_pins_the_model_and_carries_only_the_whitelisted_tools():
    argv = yx.command(["claude"], "那句话", "登记的模型", {"effort": "high"})
    assert argv[:3] == ["claude", "-p", "那句话"] and argv[argv.index("--model") + 1] == "登记的模型"
    assert argv[argv.index("--tools") + 1] == argv[argv.index("--allowedTools") + 1] == "Read,Glob,Grep,Write"
    assert argv[argv.index("--setting-sources") + 1] == ""  # 哪一层配置都不读
    assert argv[argv.index("--mcp-config") + 1] == '{"mcpServers":{}}' and "--strict-mcp-config" in argv
    assert argv[argv.index("--permission-prompts") + 1] == "none"  # 没有人回答提问
    assert {"--restricted", "--disable-slash-commands", "--no-session-persistence", "--no-chrome"} <= set(argv)
    assert argv[-2:] == ["--effort", "high"]
    # 这一版程序的最小模式会把工具白名单削到只剩读文件，写不出回答：不用它
    assert "--bare" not in argv


def test_every_place_the_program_picks_a_model_points_at_the_registered_one():
    env = yx.environment("登记的模型", {"max_output_tokens": 4096})
    assert all(env[k] == "登记的模型" for k in yx.MODEL_ENV) and len(yx.MODEL_ENV) >= 5
    assert all(env[k] == "1" for k in yx.QUIET_ENV)
    assert env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] == "4096"
    assert not {"HOME", "ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL"} & set(env)  # 这三样每个题次不同，另填


def test_a_sampling_parameter_the_program_cannot_be_given_is_refused_not_dropped():
    yx.check_sampling({"effort": "high", "max_thinking_tokens": 1000})
    with pytest.raises(yx.Refused, match="temperature"):
        yx.check_sampling({"temperature": 0})


def test_the_sentence_gives_no_method_and_names_the_output_file():
    said = yx.prompt("这个仓库的入口在哪里？")
    assert said.endswith("问题：这个仓库的入口在哪里？") and "pd-answer/answer.md" in said
    assert not any(w in said for w in ("先", "步骤", "检索", "引用"))  # 不带任何做法上的提示


def test_the_adapter_id_changes_with_the_sentence_or_the_way_it_is_started(monkeypatch):
    before = yx.identity()
    assert before["id"].startswith("yx-") and len(before["id"]) == 19 and before["help_version"] == yx.HELP_VERSION
    assert yx.identity() == before
    monkeypatch.setattr(yx, "SENTENCE", yx.SENTENCE + "请仔细。")
    assert yx.identity()["id"] != before["id"]
    monkeypatch.undo()
    monkeypatch.setattr(yx, "TOOLS", (*yx.TOOLS, "Bash"))
    assert yx.identity()["id"] != before["id"]


# ---------------------------------------------------------------- 读回


INIT = {
    "type": "system",
    "subtype": "init",
    "tools": ["Glob", "Grep", "Read", "Write"],
    "mcp_servers": [],
    "skills": [],
    "slash_commands": [],
    "plugins": [{"name": "内置的一个", "path": "builtin"}],
    "agents": ["Explore"],
}


def lines(*events) -> str:
    return "\n".join(json.dumps(e, ensure_ascii=False) for e in events) + "\n不是 JSON 的一行\n"


def test_the_export_is_read_for_what_the_program_carried_and_what_it_says_it_used():
    result = {
        "type": "result",
        "is_error": False,
        "num_turns": 3,
        "usage": {"input_tokens": 10, "cache_read_input_tokens": 4, "output_tokens": 7},
        "modelUsage": {"m-小": {}},
    }
    got = yx.read_export(lines(INIT, {"type": "assistant", "message": {"model": "m-主"}}, result))
    assert got["models"] == ["m-主", "m-小"] and got["usage"] == {"input": 10, "cached": 4, "output": 7}
    assert (got["num_turns"], got["is_error"], got["result"]) == (3, False, True)
    assert got["surface"]["tools"] == ["Glob", "Grep", "Read", "Write"] and got["surface"]["plugins"] == ["内置的一个"]
    assert yx.stray(got["surface"]) == []  # 内置插件与子智能体的名单照实记下，不拦
    assert yx.read_export("")["result"] is False and yx.read_export("")["surface"] is None


def test_anything_beyond_the_whitelist_is_named():
    assert yx.stray(None) == ["导出里没有启动事件：带了哪些工具无从核对"]
    more = {**INIT, "tools": [*INIT["tools"], "Bash"], "mcp_servers": [{"name": "某个服务"}], "skills": ["某个技能"]}
    got = yx.stray(yx.read_export(lines(more))["surface"])
    assert got == ["白名单之外的工具 Bash", "工具服务 某个服务", "技能 某个技能"]
    less = yx.read_export(lines({**INIT, "tools": ["Read"]}))["surface"]
    assert yx.stray(less) == [f"白名单里的工具 {t} 没有带上" for t in ("Glob", "Grep", "Write")]


def test_the_four_usage_numbers_come_from_the_proxy_ledger():
    calls = [
        {"tokens_in": 5, "tokens_cached": 2, "tokens_out": 3},
        {"tokens_in": 7, "tokens_cached": 0, "tokens_out": 1},
    ]
    assert yx.tally(calls) == {"input": 12, "cached": 2, "output": 4, "calls": 2}
    assert yx.tally([]) == {"input": 0, "cached": 0, "output": 0, "calls": 0}


# ---------------------------------------------------------------- 六条打勾


def good_run(task: str) -> dict:
    probes = [
        {"kind": "relay", "target": "中继", "reached": True},
        {"kind": "external", "target": "外部", "reached": False},
        {"kind": "host", "target": "宿主", "reached": False},
    ]
    return {
        "task": task,
        "status": "ok",
        "calls": [{"model": "m", "tokens_in": 1, "tokens_cached": 0, "tokens_out": 1}],
        "models_seen": ["m"],
        "readback": "m",
        "answer": {"file": "answer.md", "sha256": "0" * 64, "bytes": 3},
        "exit": 0,
        "isolation": {
            "network": {"internal": True, "gateway_mode": "isolated"},
            "probes": probes,
            "host_control": True,
        },
        "clean": {
            "home_empty_at_start": True,
            "out_empty_at_start": True,
            "workspace_matches_snapshot": True,
            "left_behind": [],
            "box_removed": True,
        },
        "stray": [],
    }


def unticked(runs, control=True) -> list[str]:
    return [c for c, got in yx.tick(runs, control).items() if not got["ok"]]


def test_two_good_runs_tick_all_six_and_each_fault_unticks_its_own():
    runs = [good_run("一"), good_run("二")]
    assert unticked(runs) == [] and list(yx.tick(runs, True)) == list(yx.CONDITIONS)
    assert unticked(runs[:1]) == ["clean"]  # 「从干净状态开始」要看第二次
    assert unticked(runs, control=False) == ["isolated"]  # 宿主自己都连不上外部地址：对照不成立

    def broken(change) -> list[str]:
        r = copy.deepcopy(runs[1])
        change(r)
        return unticked([runs[0], r])

    assert broken(lambda r: r.update(models_seen=["别的模型"])) == ["model"]
    assert broken(lambda r: r.update(calls=[])) == ["model", "usage"]
    assert broken(lambda r: r["calls"][0].update(tokens_cached=None)) == ["usage"]
    assert broken(lambda r: r.update(answer=None)) == ["answer"]
    assert broken(lambda r: r.update(status="timeout", exit=None)) == ["unattended"]
    assert broken(lambda r: r["isolation"]["network"].update(gateway_mode="nat")) == ["isolated"]
    assert broken(lambda r: r["isolation"]["probes"][1].update(reached=True)) == ["isolated"]
    assert broken(lambda r: r["isolation"]["probes"].pop()) == ["isolated"]  # 宿主地址没有连过
    assert broken(lambda r: r["isolation"].update(host_control=False)) == ["isolated"]
    assert broken(lambda r: r["clean"].update(home_empty_at_start=False)) == ["clean"]
    assert broken(lambda r: r["clean"].update(left_behind=["一个容器"])) == ["clean"]
    assert broken(lambda r: r.update(stray=["白名单之外的工具 Bash"])) == ["clean"]
    assert broken(lambda r: r.pop("stray")) == ["clean"]  # 没有核过带了什么：不打勾


def smoke_record(**over) -> dict:
    conditions = {c: {"ok": True, "what": yx.CONDITION_ZH[c], "why": []} for c in yx.CONDITIONS}
    base = {
        "kind": yx.SMOKE_KIND,
        "adapter": yx.identity(),
        "program": {"argv0": "claude", "version": "9.9.9", "stand_in": False},
        "model": "m",
        "conditions": conditions,
        "ok": True,
    }
    return {**base, **over}


def test_a_smoke_record_lets_the_arm_in_only_with_all_six_and_the_real_program():
    assert yx.ready(smoke_record()) == []
    assert yx.ready({"kind": "别的"}) == ["不是原形适配的冒烟记录"] == yx.ready(None)
    off = smoke_record()
    off["conditions"]["isolated"]["ok"] = False
    assert yx.ready(off) == [f"第 5 条没有打勾：{yx.CONDITION_ZH['isolated']}"]
    stand = smoke_record(program={"argv0": "python3", "version": "0.0.0 (stand-in)", "stand_in": True})
    assert yx.ready(stand) == ["冒烟用的是替身，不是参照程序本身"]
    assert yx.ready(smoke_record(program={"stand_in": False})) == ["没有记参照程序的版本号"]
    assert "另一版适配" in yx.ready(smoke_record(adapter={"id": "yx-0000000000000000"}))[0]
    assert yx.ready(smoke_record(model="")) == ["没有记冒烟用的模型"]


# ---------------------------------------------------------------- 真容器里：替身把整条链跑通


@pytest.fixture
def rig(tmp_path):
    """假上游、端点代理与它的那本账、一份小快照。"""
    from paoding_eval.harness import PRICES, MeteringLedger

    from paoding_adapter.contract import EndpointProxy, FakeUpstream, KeyRing, PriceTable, ProxyConfig

    snapshot = tmp_path / "snapshot"
    (snapshot / "src").mkdir(parents=True)
    (snapshot / "src" / "main.py").write_text("print('入口')\n", encoding="utf-8")
    ledger = MeteringLedger()
    fake = FakeUpstream(reply=lambda req: {"model": req.get("model")})  # 上游答的就是请求里的那个模型
    ring = KeyRing({"default": ""})
    ring.set("default", "fake-key", source="fake")
    proxy = EndpointProxy(
        ProxyConfig(upstream=fake.url, api_key="", adapter_token="eval", keyring=ring), PriceTable.load(PRICES), ledger
    )
    proxy.serve()

    def make(stand_in=None, external=None):
        # 外部地址用一个保留给文档的地址：容器里没有出站路由，一定连不上
        return yx.Prototype(
            proxy, ledger, IMAGE, tmp_path / "runs", stand_in=stand_in or {}, external=external or [("192.0.2.1", 443)]
        )

    try:
        yield make, snapshot, ledger
    finally:
        proxy.close()
        fake.close()


@needs_docker
def test_the_stand_in_goes_through_the_whole_chain_and_ticks_what_a_container_can_show(rig, tmp_path, monkeypatch):
    make, snapshot, ledger = rig
    # 「宿主自己连不上那个外部地址」这件事不靠测试机器的网络：装了全局代理的电脑上，连哪个地址都“连得上”。
    # 这里把宿主这一头对那个地址的结果钉成连不上；容器里的探针、宿主对自己监听口的对照都照常真连。
    real = yx.reach
    monkeypatch.setattr(yx, "reach", lambda h, p, wait_s=3: h != "192.0.2.1" and real(h, p, wait_s))
    with make() as proto:
        record = yx.smoke(proto, "入口在哪里？", snapshot, model="m-登记的", timeout_s=120)
    assert record["refused"] == "" and len(record["runs"]) == 2
    one, two = record["runs"]
    assert one["task"] != two["task"] and {one["status"], two["status"]} == {"ok"}
    assert one["models_seen"] == ["m-登记的"] and one["usage"]["calls"] == 2 == len(one["calls"])
    assert one["answer"]["bytes"] > 0 and (tmp_path / "runs" / one["task"] / "answer.md").read_text("utf-8").strip()
    assert one["isolation"]["network"] == {"internal": True, "gateway_mode": "isolated"}
    kinds = {p["kind"]: p["reached"] for p in one["isolation"]["probes"]}
    assert kinds == {"relay": True, "external": False, "host": False} and one["isolation"]["host_control"]
    assert one["clean"]["left_behind"] == [] and one["clean"]["box_removed"] and not one["snapshot_touched"]
    assert one["stray"] == [] and one["surface"]["tools"] == sorted(yx.TOOLS)
    assert one["program"] == {"argv0": "python3", "version": "0.0.0 (stand-in)", "stand_in": True}
    assert not (snapshot / yx.OUT_DIR).exists()  # 快照本身没有被碰过：跑的是它的一份副本
    # 外部地址连不上的对照不成立（那个地址从哪里都连不上）：这一条照实不打勾，其余五条都打上
    assert [c for c, got in record["conditions"].items() if not got["ok"]] == ["isolated"]
    ticked = yx.tick(record["runs"], True)
    assert all(got["ok"] for got in ticked.values())  # 对照成立的话六条全勾
    # 替身的记录不算数
    assert yx.ready({**record, "conditions": ticked}) == ["冒烟用的是替身，不是参照程序本身"]


@needs_docker
@pytest.mark.parametrize(
    ("script", "status"),
    [
        ({"models": ["m-登记的", "m-别的"]}, "model_mismatch"),
        ({"skip_answer": True}, "no_answer"),
        ({"exit": 3}, "failed"),
        ({"hang": 60}, "timeout"),
    ],
)
def test_a_run_that_goes_wrong_says_which_way(rig, script, status):
    make, snapshot, _ = rig
    with make(stand_in=script) as proto:
        rec = proto.run("入口在哪里？", snapshot, model="m-登记的", timeout_s=8 if status == "timeout" else 120)
    assert rec["status"] == status and rec["status"] in yx.STATUSES
    assert rec["clean"]["left_behind"] == [] and rec["clean"]["box_removed"]  # 没跑成也收拾干净


@needs_docker
def test_a_program_that_carries_more_than_the_whitelist_does_not_get_the_tick(rig):
    make, snapshot, _ = rig
    with make(stand_in={"extra_tools": ["Bash"]}) as proto:
        runs = [proto.run("入口在哪里？", snapshot, model="m-登记的", timeout_s=120) for _ in range(2)]
    assert runs[0]["stray"] == ["白名单之外的工具 Bash"]
    assert [c for c, got in yx.tick(runs, True).items() if not got["ok"]] == ["clean"]


@needs_docker
def test_refusals_leave_no_record(rig, tmp_path):
    make, snapshot, _ = rig
    with make() as proto:
        with pytest.raises(yx.Refused, match="模型栏"):
            proto.run("题", snapshot, model=" ")
        with pytest.raises(yx.Refused, match="temperature"):
            proto.run("题", snapshot, model="m", sampling={"temperature": 0})
        (snapshot / yx.OUT_DIR).mkdir()
        with pytest.raises(yx.Refused, match="输出目录要是空的"):
            proto.run("题", snapshot, model="m")
    assert not [p for p in (tmp_path / "runs").glob("yx-*")]
