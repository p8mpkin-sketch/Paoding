"""设置层（宪章 03 §2–§7，L1 第①个 PR）：设置存储、钥匙环端点、三道硬顶、pd settings/keys，以及金丝雀测试。

金丝雀（03 §4.4，AC0.2 / AC-M5，裁决附加 2：每一期验收都跑）：把一个形如真密钥的随机串经设置页的端点注入钥匙环，
走开题、转发、设置变更、日志（含异常栈）、pd 命令，然后在数据目录的每个文件、日志文件、stderr、应答体里逐字搜，
命中即失败。另一条：进程重启后钥匙环为空，真实后端的代理回 503，司南不开会话。

不需要 Docker：假上游、执行层 none、宿主子进程。
"""

from __future__ import annotations

import io
import json
import logging
import secrets
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "scripts" / "e2e"))

import oplog  # noqa: E402
from drive import call, open_problem  # noqa: E402
from settings_hub import (  # noqa: E402
    KEY_NOTE,
    PACKAGE_SOURCES,
    BadBody,
    SettingsStore,  # noqa: E402
    budget_of,
    defaults,
    digest_of,
    exec_model_of,
    grants_of,
    packages_of,
    readonly_of,
    route_of,
)
from settings_hub import validate as validate_settings  # noqa: E402
from stack import Stack, StackConfig  # noqa: E402

from paoding_adapter.activity import read_end  # noqa: E402
from paoding_pd.cli import SECTION_SEEDS  # noqa: E402
from paoding_pd.cli import main as pd  # noqa: E402
from paoding_qicao.contract import Settings as QicaoSettings  # noqa: E402


def req(url: str, method: str, path: str, body=None, token: str | None = None) -> tuple[int, dict]:
    data = None if body is None else json.dumps(body).encode()
    r = urllib.request.Request(url + path, data=data, method=method, headers={"Content-Type": "application/json"})
    if token:
        r.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(r, timeout=20) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


@pytest.fixture
def restore_logging():
    root = logging.getLogger()
    saved, level = root.handlers[:], root.level
    yield
    for h in root.handlers:
        if h not in saved:
            h.close()
    root.handlers[:] = saved
    root.setLevel(level)


def make(tmp_path: Path, backend: dict | None = None, home: Path | None = None) -> Stack:
    p = tmp_path / "config.yaml"
    p.write_text(yaml.safe_dump({"backend": backend or {"kind": "fake"}, "executor": "none", "poll_s": 0.1}))
    return Stack(StackConfig.load(home or tmp_path / "home", p, port=0, static_dir=None))


@pytest.fixture
def stack(tmp_path):
    s = make(tmp_path)
    s.start()
    yield s
    s.stop()


def test_settings_roundtrip_and_concurrency(stack):
    url, tok = stack.url, stack.human_token
    code, doc = req(url, "GET", "/v1/settings")
    assert code == 200 and doc["version"] == 1 and doc["settings"]["caps"]["global_usd_milli"] == 500_000
    assert doc["settings"]["models"]["routes"]["draft"] == "default"  # 起草模型的钩子（03 §3.4）
    # 一句话开题（qicao）读的就是这份形状
    qs = QicaoSettings.from_doc(doc)
    assert qs.caps == doc["settings"]["caps"] and qs.draft_profile(None)["key_slot"] == "default"
    new = json.loads(json.dumps(doc["settings"]))
    new["caps"]["open_usd_milli"] = 4000
    body = {"base_digest": doc["digest"], "settings": new}

    assert req(url, "PUT", "/v1/settings", body)[0] == 401  # 没令牌
    assert req(url, "PUT", "/v1/settings", body, stack.tok["sinan"])[0] == 403  # 组件令牌不行，只认人
    code, out = req(url, "PUT", "/v1/settings", body, tok)
    assert code == 200 and out["version"] == 2 and out["digest"] != doc["digest"]
    code, out = req(url, "PUT", "/v1/settings", body, tok)  # 同一个 base_digest 再写：过期
    assert code == 409 and out["code"] == "stale_view" and out["current"] == stack.settings.store.digest

    log = req(url, "GET", "/v1/settings/log")[1]["items"]
    assert [e["version"] for e in log] == [1, 2] and log[1]["keys"] == ["caps.open_usd_milli"]
    assert log[1]["from"] == doc["digest"] and log[1]["by"] == "human"


@pytest.mark.parametrize(
    "path,value,why",
    [
        (("caps", "open_usd_milli"), 600_000, "超过全局硬顶"),
        (("caps", "practice_usd_milli"), 600_000, "超过单题硬顶"),
        (("caps", "global_usd_milli"), None, "正整数"),
        (("caps", "practice_wall_s"), 20_000, "超过单题墙钟硬顶"),
        (("caps", "open_usd_milli"), -1, "正整数"),
        (("models", "routes", "draft"), "nope", "不是已登记的档案"),
        (("models", "api_key"), "sk-x", "设置里不放密钥"),
    ],
)
def test_settings_validation(stack, path, value, why):
    doc = req(stack.url, "GET", "/v1/settings")[1]
    s = doc["settings"]
    cur = s
    for k in path[:-1]:
        cur = cur[k]
    cur[path[-1]] = value
    code, out = req(stack.url, "PUT", "/v1/settings", {"base_digest": doc["digest"], "settings": s}, stack.human_token)
    assert code == 400 and why in out["detail"]
    assert stack.settings.store.version == 1


def test_open_cap_and_settings_digest_reach_open_problem(stack):
    url, tok = stack.url, stack.human_token
    doc = req(url, "GET", "/v1/settings")[1]
    s = doc["settings"]
    s["caps"]["open_usd_milli"] = 4999  # drive.py 的题预算 5000
    s["caps"]["practice_usd_milli"] = 1000
    s["caps"]["global_usd_milli"] = 400_000
    req(url, "PUT", "/v1/settings", {"base_digest": doc["digest"], "settings": s}, tok)
    assert stack.proxy.cfg.global_cap_usd_milli == 400_000  # 全局硬顶立即生效
    out = open_problem(url, tok, "capped")
    assert not out["ok"] and any(r.get("code") == "over_budget" for r in out["results"])

    doc = req(url, "GET", "/v1/settings")[1]
    s = doc["settings"]
    s["caps"]["open_usd_milli"] = 5000
    req(url, "PUT", "/v1/settings", {"base_digest": doc["digest"], "settings": s}, tok)
    assert open_problem(url, tok, "fits")["ok"]
    p = stack.graph.state["problems"]["fits"]
    assert p["settings"] == {"version": stack.settings.store.version, "digest": stack.settings.store.digest}


def test_keys_endpoints(stack):
    url, tok = stack.url, stack.human_token
    assert req(url, "GET", "/v1/keys")[0] == 401
    code, out = req(url, "GET", "/v1/keys", token=tok)
    assert code == 200 and out["note"] == KEY_NOTE == "密钥重启后失效，可用环境变量持久注入"
    assert [s["source"] for s in out["slots"]] == ["fake"]
    assert req(url, "PUT", "/v1/keys/BAD%20SLOT", {"key": "x"}, tok)[0] == 400
    assert req(url, "PUT", "/v1/keys/default", {"key": "has space"}, tok)[0] == 400
    code, st = req(url, "PUT", "/v1/keys/second", {"key": "sk-second-1234"}, tok)
    assert code == 200 and st["set"] and st["fingerprint"].endswith("1234") and "sk-second-1234" not in json.dumps(st)
    assert req(url, "DELETE", "/v1/keys/second", token=tok)[1]["set"] is False
    out = req(url, "DELETE", "/v1/keys", token=tok)[1]
    assert not any(s["set"] for s in out["slots"]) and not stack.keyring.ready("default")


def test_pd_settings_and_keys(stack, monkeypatch):
    monkeypatch.setenv("PD_TOKEN", stack.human_token)
    out = io.StringIO()
    assert pd(["--url", stack.url, "settings", "show"], out=out) == 0
    assert "global_usd_milli: 500000" in out.getvalue()
    out = io.StringIO()
    assert pd(["--url", stack.url, "settings", "set", "caps.open_usd_milli", "30000"], out=out) == 0
    assert stack.graph.cfg.open_cap_usd_milli == 30000 and "v2" in out.getvalue()
    out = io.StringIO()
    assert pd(["--url", stack.url, "settings", "set", "caps.open_usd_milli", "900000"], out=out) == 1
    assert "超过全局硬顶" in out.getvalue()
    assert pd(["--url", stack.url, "settings", "set", "caps.nope", "1"], out=io.StringIO()) == 2
    out = io.StringIO()
    assert pd(["--url", stack.url, "keys", "set", "default"], out=out, read_key=lambda: "sk-from-pd-5678") == 0
    assert stack.keyring.get("default") == "sk-from-pd-5678" and "sk-from-pd-5678" not in out.getvalue()
    out = io.StringIO()
    assert pd(["--url", stack.url, "keys", "show"], out=out) == 0
    assert "default：已设" in out.getvalue() and "环境变量持久注入" in out.getvalue()
    assert pd(["--url", stack.url, "keys", "clear", "--all"], out=io.StringIO()) == 0
    assert not stack.keyring.ready("default")


def test_pd_sets_the_solve_route_on_a_snapshot_written_before_it_existed(stack, monkeypatch):
    """routes.solve 是后加的：在它之前写的设置快照里没有这一项，pd settings set 照样能写上（不报“没有设置项”）。"""
    monkeypatch.setenv("PD_TOKEN", stack.human_token)
    _, doc = req(stack.url, "GET", "/v1/settings")
    s = doc["settings"]
    s["models"]["routes"].pop("solve")
    code, _ = req(stack.url, "PUT", "/v1/settings", {"base_digest": doc["digest"], "settings": s}, stack.human_token)
    assert code == 200 and "solve" not in stack.settings.store.settings["models"]["routes"]
    out = io.StringIO()
    assert pd(["--url", stack.url, "settings", "set", "models.routes.solve", "default"], out=out) == 0, out.getvalue()
    assert stack.settings.store.settings["models"]["routes"]["solve"] == "default"
    assert pd(["--url", stack.url, "settings", "set", "models.routes.solve", "nope"], out=io.StringIO()) == 1


def _drop_sections(stack, *names: str) -> None:
    """把设置写回成没有这几节的旧快照（这几节加进来之前写下的那种）。"""
    _, doc = req(stack.url, "GET", "/v1/settings")
    s = {k: v for k, v in doc["settings"].items() if k not in names}
    code, _ = req(stack.url, "PUT", "/v1/settings", {"base_digest": doc["digest"], "settings": s}, stack.human_token)
    assert code == 200 and not set(names) & set(stack.settings.store.settings)


def test_the_seeds_pd_builds_a_missing_section_from_are_what_the_server_reads_it_as():
    """pd 补建一节用的底子 = 服务端缺这一节时的读法：补建之后除了用户写的那一项，读出来的一样（19 YH9）。"""
    assert SECTION_SEEDS["grants"] == grants_of({})
    assert SECTION_SEEDS["budget"] == budget_of({})
    assert SECTION_SEEDS["lanes"] == {"open": True} == defaults()["lanes"]  # 缺 lanes 即开放道开
    assert exec_model_of({"lanes": SECTION_SEEDS["lanes"]}) == exec_model_of({})
    assert set(SECTION_SEEDS) == {"grants", "budget", "lanes", "net"}  # 设置里可缺的整节


def test_pd_sets_the_exec_model_on_a_snapshot_without_a_lanes_section(stack, monkeypatch):
    """第三轮里 pd settings set lanes.exec_model 在没有 lanes 一节的快照上报“没有设置项”，只好改走设置接口（19 N8）。
    现在连同这一节一起建，只多写这一项。grants、budget 同理。"""
    monkeypatch.setenv("PD_TOKEN", stack.human_token)
    _drop_sections(stack, "lanes", "grants", "budget")
    out = io.StringIO()
    assert pd(["--url", stack.url, "settings", "set", "lanes.exec_model", "continuous"], out=out) == 0, out.getvalue()
    assert stack.settings.store.settings["lanes"] == {"open": True, "exec_model": "continuous"}
    before = grants_of(stack.settings.store.settings)
    assert pd(["--url", stack.url, "settings", "set", "grants.statement", "false"], out=io.StringIO()) == 0
    assert grants_of(stack.settings.store.settings) == {**before, "statement": False}
    assert pd(["--url", stack.url, "settings", "set", "budget.wall_mode", "spend"], out=io.StringIO()) == 0
    assert budget_of(stack.settings.store.settings) == {**budget_of({}), "wall_mode": "spend"}
    assert pd(["--url", stack.url, "settings", "set", "lanes.nope", "1"], out=io.StringIO()) == 2
    assert pd(["--url", stack.url, "settings", "set", "caps2.x", "1"], out=io.StringIO()) == 2


def test_pd_writes_a_model_profile_field_by_profile_name(stack, monkeypatch):
    """模型档案按档案名（或下标）写：19 YH2 的上下文窗口用 pd 就能登记；档案名不在、键不认、值越界都不落。"""
    monkeypatch.setenv("PD_TOKEN", stack.human_token)
    base = "models.profiles.default."
    assert pd(["--url", stack.url, "settings", "set", base + "context_window", "128000"], out=io.StringIO()) == 0
    assert pd(["--url", stack.url, "settings", "set", "models.profiles.0.compact_at", "60"], out=io.StringIO()) == 0
    [p] = [p for p in stack.settings.store.settings["models"]["profiles"] if p["name"] == "default"]
    assert (p["context_window"], p["compact_at"]) == (128_000, 60)
    assert pd(["--url", stack.url, "settings", "set", "models.profiles.nope.compact_at", "60"], out=io.StringIO()) == 2
    assert pd(["--url", stack.url, "settings", "set", base + "window", "1"], out=io.StringIO()) == 2
    out = io.StringIO()
    assert pd(["--url", stack.url, "settings", "set", base + "compact_at", "99"], out=out) == 1
    assert "10 到 95" in out.getvalue()
    assert stack.settings.store.settings["models"]["profiles"][0]["compact_at"] == 60


def _grep_tree(root: Path, needle: bytes) -> list[str]:
    return [str(f) for f in root.rglob("*") if f.is_file() and needle in f.read_bytes()]


def test_canary_key_never_leaves_the_keyring(tmp_path, monkeypatch, restore_logging, capfd):
    canary = "sk-ant-canary-" + secrets.token_hex(20)
    home = tmp_path / "home"
    oplog.setup_logging(file=home / "logs" / "stack.log")  # 与 run.py 同样先起日志
    s = make(tmp_path, home=home)
    s.start()
    seen: list[str] = []
    try:
        url, tok = s.url, s.human_token
        code, st = req(url, "PUT", "/v1/keys/default", {"key": canary}, tok)
        seen.append(json.dumps(st))
        assert code == 200 and s.keyring.get("default") == canary
        # 开题、改设置、经代理转发一次（真密钥换上去发给假上游）
        seen.append(json.dumps(open_problem(url, tok, "canary")))
        doc = req(url, "GET", "/v1/settings")[1]
        doc["settings"]["caps"]["open_usd_milli"] = 50_000
        seen.append(
            json.dumps(
                req(url, "PUT", "/v1/settings", {"base_digest": doc["digest"], "settings": doc["settings"]}, tok)
            )
        )
        seen += [json.dumps(req(url, "GET", p, token=tok)) for p in ("/v1/settings", "/v1/settings/log", "/v1/keys")]
        s.proxy.register_task("task-canary", "l_none", "canary", 1000)
        import http.client

        c = http.client.HTTPConnection(
            "127.0.0.1", int(s.proxy.url.rsplit(":", 1)[1]) if s.proxy.url else 0, timeout=10
        )
        c.request(
            "POST",
            "/v1/messages",
            body=b'{"model":"claude-sonnet-5-5","messages":[]}',
            headers={"x-api-key": "task-canary"},
        )
        r = c.getresponse()
        seen.append(r.read().decode(errors="replace"))
        c.close()
        assert (
            s.upstream.seen and {k.lower(): v for k, v in s.upstream.seen[-1]["headers"].items()}["x-api-key"] == canary
        )
        # 组件不小心把密钥写进日志（消息、参数、异常栈）：遮盖要挡住
        L = logging.getLogger("adapter")
        L.warning("上游拒了密钥 " + canary)
        L.error("参数里 %s", canary)
        try:
            raise RuntimeError(f"connect failed key={canary}")
        except RuntimeError:
            L.exception("异常栈里")
        out = io.StringIO()
        monkeypatch.setenv("PD_TOKEN", tok)
        pd(["--url", url, "keys", "show"], out=out)
        pd(["--url", url, "settings", "show"], out=out)
        seen.append(out.getvalue())
    finally:
        s.stop()
    for h in logging.getLogger().handlers:
        h.flush()
    needle = canary.encode()
    assert (home / "logs" / "stack.log").exists()
    assert _grep_tree(home, needle) == []  # g.sqlite、blobs、settings/、logs/、sessions/ …
    assert _grep_tree(tmp_path, needle) == []  # 配置文件也没有
    err = capfd.readouterr()
    assert canary not in err.out + err.err
    assert not any(canary in x for x in seen)
    assert "<密钥 " in (home / "logs" / "stack.log").read_text(encoding="utf-8")


def _leases(s: Stack, pid: str, after_seq: int = 0) -> list:
    return [le for le in s.graph.state["leases"].values() if le["problem_id"] == pid and le["issued_seq"] > after_seq]


def _until(cond, timeout: float = 10.0) -> bool:
    import time

    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


def test_no_key_sinan_waits_then_restart_empties_keyring(tmp_path, monkeypatch, caplog):
    """没有密钥：真实后端照常起，司南不开会话并说明在等密钥；注入后才开。重启后钥匙环为空，又回到等待。"""
    import time

    caplog.set_level(logging.INFO)
    monkeypatch.delenv("PD_TEST_KEY", raising=False)
    cli = tmp_path / "bin" / "claude"
    cli.parent.mkdir()
    cli.write_text("#!/bin/sh\nexit 0\n")
    cli.chmod(0o755)
    backend = {"kind": "real", "launcher": "local", "program": str(cli), "api_key_env": "PD_TEST_KEY"}
    s = make(tmp_path, backend)
    s.start()
    try:
        assert s.health()["adapter"]["key_set"] is False
        assert open_problem(s.url, s.human_token, "waits")["ok"]
        assert _until(lambda: any("模型密钥未设" in r.getMessage() for r in caplog.records))
        time.sleep(0.5)
        assert _leases(s, "waits") == []
        assert req(s.url, "PUT", "/v1/keys/default", {"key": "sk-before-restart-0000"}, s.human_token)[0] == 200
        assert _until(lambda: _leases(s, "waits") != [])  # 唯一挡着的就是密钥
    finally:
        s.stop()
    s = make(tmp_path, backend)
    head = s.graph.head()
    s.start()
    try:
        assert not s.keyring.ready("default") and s.health()["adapter"]["key_set"] is False
        out = req(s.url, "GET", "/v1/keys", token=s.human_token)[1]
        assert out["slots"][0]["set"] is False and out["slots"][0]["env"] == "PD_TEST_KEY"
        time.sleep(1.0)
        assert _leases(s, "waits", head) == []
    finally:
        s.stop()


def test_grants_section_is_optional_and_checked():
    """运行时扩权的 grants 节（runtime-grants §10.3、§12 第四步）：新装缺省开；旧快照没有这一节照旧有效、摘要不变，
    并且仍按关（切换要写一版设置，不靠缺省悄悄变）；形状不对即拒。"""
    d = defaults()
    assert d["grants"] == {"runtime": True, "auto": {"practice": True}}
    old = {k: v for k, v in d.items() if k != "grants"}
    assert validate_settings(old) == old and digest_of(validate_settings(old)) == digest_of(old)
    assert grants_of(old) == {"runtime": False, "auto": {"practice": True}}
    for bad in ({"runtime": "yes", "auto": {"practice": True}}, {"runtime": True}, {"runtime": True, "auto": {}}):
        with pytest.raises(BadBody):
            validate_settings({**d, "grants": bad})


def test_solve_sessions_have_their_own_route_and_old_snapshots_without_it_stay_valid(tmp_path):
    """开放道的求解会话（租约 kind solve）按 models.routes.solve 取档案；任务里选的档案照样优先。这一项是后加的：
    没有它的旧快照照旧有效、摘要不变，缺即 default 档案，没有 default 档案时跟 reason 走。"""
    d = defaults(model="main-1")
    assert d["models"]["routes"]["solve"] == "default"
    light = {**d["models"]["profiles"][0], "name": "light", "model": "light-1"}
    two = {**d, "models": {"profiles": [*d["models"]["profiles"], light], "routes": {**d["models"]["routes"]}}}
    two["models"]["routes"]["solve"] = "light"
    store = SettingsStore(tmp_path / "s1", two)
    assert store.resolve("solve")["model"] == "light-1"
    assert store.resolve("solve", "default")["model"] == "main-1"  # 任务里选的优先
    with pytest.raises(KeyError, match="没有角色"):
        store.resolve("idler")

    routes = {r: v for r, v in two["models"]["routes"].items() if r != "solve"}
    old = {**two, "models": {**two["models"], "routes": routes}}
    assert validate_settings(old) == old and digest_of(validate_settings(old)) == digest_of(old)
    assert (
        route_of(old, "solve") == "default"
        and SettingsStore(tmp_path / "s2", old).resolve("solve")["model"] == "main-1"
    )
    renamed = {**old, "models": {"profiles": [light], "routes": dict.fromkeys(routes, "light")}}
    assert route_of(renamed, "solve") == "light"
    for bad in ({**routes, "solve": "nope"}, {**routes, "solve": "light", "judge": "light"}, {"solve": "light"}):
        with pytest.raises(BadBody):
            validate_settings({**two, "models": {**two["models"], "routes": bad}})


def test_a_solve_session_runs_on_the_profile_its_route_names_without_a_warning(tmp_path, caplog):
    """全栈：开放道的求解会话按 routes.solve 取档案（原来没有这个角色，每个会话都记一条“解析不到”的警告，
    退回 CLI 的缺省模型）。"""
    script = tmp_path / "solve.json"
    deliver = {"tool": "mcp__paoding__deliver", "input": {"outcome": "blocked", "needs": ["要人给报表系统的地址"]}}
    script.write_text(json.dumps({"steps": [deliver], "resume_steps": []}), encoding="utf-8")
    p = tmp_path / "config.yaml"
    p.write_text(yaml.safe_dump({"backend": {"kind": "fake", "scripts": {"solve": str(script)}}, "executor": "none"}))
    s = Stack(StackConfig.load(tmp_path / "home", p, port=0, static_dir=None, poll_s=0.1))
    store = s.settings.store
    light = {**store.settings["models"]["profiles"][0], "name": "light", "model": "light-1"}
    routes = {**store.settings["models"]["routes"], "solve": "light"}
    store.settings = {
        **store.settings,
        "models": {"profiles": [*store.settings["models"]["profiles"], light], "routes": routes},
    }
    url = s.start()
    try:
        with caplog.at_level(logging.WARNING):
            tok = s.human_token
            out = call(url, "/v1/drafts", {"text": "登录公司内网的报表系统，告诉我上个月的销售额。"}, token=tok)
            assert out["lane"] == "open", out
            for b in out["blobs"]:
                call(url, "/v1/blobs", token=tok, raw=b["text"].encode())
            pid = out["pid"]
            assert call(url, "/v1/problems", {"id": pid, "idem_key": "w1", "ops": out["ops"]}, token=tok)["ok"]
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                done = [
                    l for l in s.graph.state["leases"].values() if l["problem_id"] == pid and l.get("transcript_ref")
                ]
                if done:
                    break
                time.sleep(0.2)
            (lease,) = done
            # 释放先入账，会话目录里的结束文件随后才写（会话收尾时）：照引擎自己的读法，读不出来就再读，另给几秒
            sdir, until = s.adapter_cfg.root / lease["id"], time.monotonic() + 10
            while (end := read_end(sdir)) is None and time.monotonic() < until:
                time.sleep(0.1)
            assert end is not None, f"{sdir} 里的结束文件 10 秒内没有读出来"
        assert lease["kind"] == "solve" and end["model"] == "light-1", end
        assert not [r for r in caplog.records if "模型档案解析不到" in r.getMessage()]
    finally:
        s.stop()


def test_profile_format_is_optional_and_checked():
    """模型档案的 format（OpenAI 兼容）：可缺，缺省即 anthropic，旧快照摘要不变；给了只认 anthropic、openai。"""
    d = defaults()
    assert "format" not in d["models"]["profiles"][0]
    assert digest_of(validate_settings(d)) == digest_of(d)
    p0 = d["models"]["profiles"][0]
    ok = {**d, "models": {**d["models"], "profiles": [{**p0, "format": "openai"}]}}
    assert validate_settings(ok)["models"]["profiles"][0]["format"] == "openai"
    with pytest.raises(BadBody):
        validate_settings({**d, "models": {**d["models"], "profiles": [{**p0, "format": "gemini"}]}})


def test_profile_context_window_and_compact_at_are_optional_and_checked():
    """19 YH2：模型档案可登记上下文窗口（token）与压缩比例（百分数）。都可缺，旧快照摘要不变；给了只认范围内的整数。"""
    d = defaults()
    assert not {"context_window", "compact_at"} & set(d["models"]["profiles"][0])
    assert digest_of(validate_settings(d)) == digest_of(d)
    p0 = d["models"]["profiles"][0]
    ok = {**d, "models": {**d["models"], "profiles": [{**p0, "context_window": 128_000, "compact_at": 60}]}}
    got = validate_settings(ok)["models"]["profiles"][0]
    assert (got["context_window"], got["compact_at"]) == (128_000, 60)
    for bad in (
        {"context_window": "128000"},
        {"context_window": 128_000.0},
        {"context_window": True},
        {"context_window": 999},
        {"context_window": 10_000_001},
        {"compact_at": 9},
        {"compact_at": 96},
        {"compact_at": None},
        {"context": 128_000},  # 不认的键照旧拒
    ):
        with pytest.raises(BadBody):
            validate_settings({**d, "models": {**d["models"], "profiles": [{**p0, **bad}]}})


def test_lanes_idle_close_days_is_optional_and_checked():
    """开放道交付后闲置自动关（地图 Q33）：lanes.idle_close_days 可缺（缺省 7 天，旧快照摘要不变）；给了须为正整数。"""
    d = defaults()
    assert "idle_close_days" not in d["lanes"]
    assert digest_of(validate_settings(d)) == digest_of(d)
    ok = {**d, "lanes": {"open": True, "idle_close_days": 3}}
    assert validate_settings(ok)["lanes"] == {"open": True, "idle_close_days": 3}
    for bad in (0, -1, "7", 1.5):
        with pytest.raises(BadBody):
            validate_settings({**d, "lanes": {"open": True, "idle_close_days": bad}})
    with pytest.raises(BadBody):
        validate_settings({**d, "lanes": {"open": True, "idle": 3}})


def test_lanes_exec_model_is_optional_and_defaults_to_shifts():
    """开放道的执行模型（17-exec-model §3.4，体质修炼 006-1）：lanes.exec_model 可缺（旧快照摘要不变）；
    给了须为 continuous 或 shifts。只有 continuous 会被抄给内核；缺省仍是班次模型，等一期各份全部合入再翻。"""
    d = defaults()
    assert "exec_model" not in d["lanes"]
    assert digest_of(validate_settings(d)) == digest_of(d)
    assert exec_model_of(d) is None
    for value, cfg in (("continuous", "continuous"), ("shifts", None)):
        ok = validate_settings({**d, "lanes": {"open": True, "exec_model": value}})
        assert ok["lanes"] == {"open": True, "exec_model": value} and exec_model_of(ok) == cfg
    for bad in ("forever", True, None, 1):
        with pytest.raises(BadBody):
            validate_settings({**d, "lanes": {"open": True, "exec_model": bad}})


def test_lanes_review_is_optional_and_defaults_on():
    """开放道的复核（地图 Q34，open-lane §12 第 4 条）：lanes.review 可缺（缺即开，旧快照摘要不变）；给了须为布尔。"""
    d = defaults()
    assert "review" not in d["lanes"]
    assert digest_of(validate_settings(d)) == digest_of(d)
    assert validate_settings({**d, "lanes": {"open": True, "review": False}})["lanes"] == {
        "open": True,
        "review": False,
    }
    for bad in (0, "false", None):
        with pytest.raises(BadBody):
            validate_settings({**d, "lanes": {"open": True, "review": bad}})


def test_grants_statement_is_optional_and_defaults_on():
    """题面里写明的地址开题即批的回滚开关（17-exec-model §7.3，体质修炼 006-7）：grants.statement 可缺（缺即开，
    旧快照摘要不变）；给了须为布尔。起草服务读它：只在做完模型的题上有作用。"""
    d = defaults()
    assert "statement" not in d["grants"]
    assert digest_of(validate_settings(d)) == digest_of(d)
    cont = {**d, "lanes": {"open": True, "exec_model": "continuous"}}
    assert QicaoSettings.from_doc({"settings": cont}).stated_ok("open")
    assert not QicaoSettings.from_doc({"settings": d}).stated_ok("open")  # 缺省仍是班次模型：不生效
    for value in (True, False):
        ok = validate_settings({**cont, "grants": {**d["grants"], "statement": value}})
        assert ok["grants"]["statement"] is value
        assert QicaoSettings.from_doc({"settings": ok}).stated_ok("open") is value
    for bad in (0, "false", None, {}):
        with pytest.raises(BadBody):
            validate_settings({**d, "grants": {**d["grants"], "statement": bad}})


def test_grants_readonly_allow_is_optional_and_checked():
    """开放道只读白名单（地图 Q36）：grants.readonly_allow 可缺（缺即空，旧快照摘要不变）；每行是 net 的 主机:端口。"""
    d = defaults()
    assert "readonly_allow" not in d["grants"]
    assert digest_of(validate_settings(d)) == digest_of(d)
    assert readonly_of(d, 1) is None
    rows = [
        {"resource": "net", "pattern": "docs.python.org:443"},
        {"resource": "net", "pattern": "*.wikipedia.org:443"},
    ]
    ok = {**d, "grants": {**d["grants"], "readonly_allow": rows}}
    assert validate_settings(ok)["grants"]["readonly_allow"] == rows
    allow = readonly_of(validate_settings(ok), 5)
    assert (
        allow is not None
        and allow.version == 5
        and allow.rows == (("net", "docs.python.org:443"), ("net", "*.wikipedia.org:443"))
    )
    assert readonly_of({**d, "grants": {**d["grants"], "readonly_allow": []}}, 5) is None
    for bad in (
        "docs.python.org:443",
        [{"resource": "net", "pattern": "docs.python.org"}],  # 端口必须写明
        [{"resource": "net", "pattern": "*:443"}],  # 主机名不能整个是通配
        [{"resource": "net", "pattern": "docs.python.org:*"}],
        [{"resource": "workspace", "pattern": "x:1"}],
        [{"resource": "net", "pattern": "a.b:443", "actions": ["connect"]}],
        [rows[0], rows[0]],
    ):
        with pytest.raises(BadBody):
            validate_settings({**d, "grants": {**d["grants"], "readonly_allow": bad}})


def test_pd_writes_the_readonly_allowlist_and_the_graph_takes_it(stack, monkeypatch):
    """地图 Q36：pd settings set grants.readonly_allow 写进设置存储，图服务的 Config 随之换上；清空即回到一事一卡。"""
    monkeypatch.setenv("PD_TOKEN", stack.human_token)
    assert stack.graph.cfg.readonly_allow is None
    out = io.StringIO()
    rows = '[{resource: net, pattern: "docs.python.org:443"}]'
    assert pd(["--url", stack.url, "settings", "set", "grants.readonly_allow", rows], out=out) == 0, out.getvalue()
    allow = stack.graph.cfg.readonly_allow
    assert allow is not None and allow.rows == (("net", "docs.python.org:443"),)
    assert pd(["--url", stack.url, "settings", "set", "grants.readonly_allow", '[{resource: net, pattern: "x"}]']) == 1
    assert pd(["--url", stack.url, "settings", "set", "grants.readonly_allow", "[]"]) == 0
    assert stack.graph.cfg.readonly_allow is None


def test_pd_turns_stated_addresses_off_and_the_draft_service_follows(stack, monkeypatch):
    """体质修炼 006-7 的撤回办法：pd settings set grants.statement false 之后，题面里的地址照旧只当材料。
    起草服务与内核读的是同一份设置：做完模型（lanes.exec_model）开着时才有那张表。
    组装根另有一道放行（KaitiHub.stated）：本部署接上了任务级环境才开。这里的部署没有执行层（executor: none），
    放行关着，设置怎么写都没有那张表。"""
    monkeypatch.setenv("PD_TOKEN", stack.human_token)
    text = {"text": "看看 svc.lab:8443 返回什么，写一份说明。"}

    def draft() -> dict:
        code, out = req(stack.url, "POST", "/v1/drafts", text, stack.human_token)
        assert code == 200 and out["lane"] == "open", out
        return out

    assert "stated" not in draft()  # 缺省是班次模型
    assert pd(["--url", stack.url, "settings", "set", "lanes.exec_model", "continuous"]) == 0
    # 没有执行层的部署：组装根没有放行（没有任务级环境），做完模型开着也没有那张表
    assert stack.kaiti.stated is False and "stated" not in draft()
    assert [r["resource"] for r in draft()["ops"][-1]["body"]["scope"]] == ["workspace"]
    stack.kaiti.stated = True  # 接上了任务级环境的部署由组装根打开；这里替它打开，看设置项这一层
    on = draft()
    assert [(r["value"], r["on"]) for r in on["stated"]] == [("svc.lab:8443", True)]
    assert [r["pattern"] for r in on["ops"][-1]["body"]["scope"]] == ["svc.lab:8443", ""]
    assert pd(["--url", stack.url, "settings", "set", "grants.statement", "false"]) == 0
    off = draft()
    assert "stated" not in off and [r["resource"] for r in off["ops"][-1]["body"]["scope"]] == ["workspace"]
    assert pd(["--url", stack.url, "settings", "set", "grants.statement", "yes please"]) == 1
    assert pd(["--url", stack.url, "settings", "set", "grants.statement", "true"]) == 0
    assert "stated" in draft()


def test_package_sources_are_optional_and_default_to_the_builtin_table():
    """包源表（17-exec-model §7.1、§7.2）：net 一节可缺（旧快照摘要不变），缺即内置的那一张；
    写了就以写的为准，写成空表即一个也不放。"""
    d = defaults()
    assert "net" not in d and digest_of(validate_settings(d)) == digest_of(d)
    assert packages_of(d) == PACKAGE_SOURCES
    mirror = {**d, "net": {"packages": ["mirror.corp:8443", "10.0.0.5:3142"]}}
    assert packages_of(validate_settings(mirror)) == ("mirror.corp:8443", "10.0.0.5:3142")
    empty = validate_settings({**d, "net": {"packages": []}})
    assert empty["net"] == {"packages": []} and packages_of(empty) == ()


def test_every_accepted_package_row_compiles_for_the_task_environment():
    """接受的每一行，执行层编规格时都收（compile.split_address 的同一条）；主机名存小写。"""
    from paoding_executor.contract import compile_spec

    rows = ["Mirror.Corp:8443", "pypi.org:443", "10.0.0.5:3142", "a:1", "x-1.y.example:65535"]
    got = validate_settings({**defaults(), "net": {"packages": rows}})["net"]["packages"]
    assert got == ["mirror.corp:8443", "pypi.org:443", "10.0.0.5:3142", "a:1", "x-1.y.example:65535"]
    env = {"base": "python:3.12-slim", "baseline_ref": "python:3.12-slim@test"}
    spec = compile_spec("t", [], env, "r0", False, "/w", tier="packages", packages=got)
    assert spec.packages == tuple(sorted(got))


@pytest.mark.parametrize(
    "bad",
    [
        "pypi.org:443",  # 不是列表
        ["pypi.org"],  # 端口必须写明
        ["pypi.org:0"],
        ["pypi.org:65536"],
        ["pypi.org:443-444"],  # 包源不写端口段
        ["pypi.org:*"],
        ["*.pypi.org:443"],  # 不带通配
        ["pypi.org:443\n"],
        ["https://pypi.org:443"],
        ["pypi.org:443/simple"],
        ["[::1]:443"],
        ["-pypi.org:443"],
        [443],
        ["localhost:3142"],  # 这台电脑自己：网关一律不放行
        ["mirror.localhost:3142"],
        ["127.0.0.1:3142"],
        ["127.8.0.1:3142"],
        ["0.0.0.0:3142"],
        ["169.254.169.254:80"],
        ["224.0.0.1:80"],
        ["host.docker.internal:3142"],
        ["Gateway.Docker.Internal:3142"],
        ["pypi.org:443", "PyPI.org:443"],  # 重复（主机名不分大小写）
        [f"m{i}.corp:80" for i in range(65)],  # 至多 64 行
    ],
)
def test_bad_package_rows_are_refused(bad):
    with pytest.raises(BadBody):
        validate_settings({**defaults(), "net": {"packages": bad}})


@pytest.mark.parametrize("bad", [[], {}, {"packages": [], "extra": 1}, {"mirrors": []}])
def test_the_net_section_has_exactly_the_package_table(bad):
    with pytest.raises(BadBody):
        validate_settings({**defaults(), "net": bad})


def test_the_refused_addresses_are_what_the_gateway_refuses():
    """设置层拒的就是出口网关一律不放行的（egress.HARD、HOST_NAMES）：两处同一张，改一处要改另一处。"""
    import ipaddress

    from settings_hub import NEVER_NAMES, NEVER_NETS

    from paoding_executor import egress

    assert NEVER_NETS == tuple(ipaddress.ip_network(n.strip()) for n in egress.HARD.split(","))
    assert set(egress.HOST_NAMES) <= set(NEVER_NAMES)


def test_pd_writes_the_package_table_and_the_sources_say_what_is_builtin(stack, monkeypatch):
    """pd settings set net.packages：快照里还没有 net 一节时连同这一节一起建；写坏了不落；
    设置页读 /v1/settings/sources 里内置的那一张。"""
    monkeypatch.setenv("PD_TOKEN", stack.human_token)
    assert "net" not in stack.settings.store.settings
    assert pd(["--url", stack.url, "settings", "set", "net.packages", "[mirror.corp:8443]"], out=io.StringIO()) == 0
    assert packages_of(stack.settings.store.settings) == ("mirror.corp:8443",)
    out = io.StringIO()
    assert pd(["--url", stack.url, "settings", "set", "net.packages", "[127.0.0.1:3142]"], out=out) == 1
    assert "网关一律不放行" in out.getvalue()
    assert packages_of(stack.settings.store.settings) == ("mirror.corp:8443",)
    assert pd(["--url", stack.url, "settings", "set", "net.nope", "1"], out=io.StringIO()) == 2
    code, src = req(stack.url, "GET", "/v1/settings/sources")
    assert code == 200 and src["packages"] == {"builtin": list(PACKAGE_SOURCES)}
    assert src["live"]["packages"] is False  # 组装根还没打开（适配层接上任务级环境的那一份打开）
