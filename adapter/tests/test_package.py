"""任务包渲染（3.4.5 的 5 的字节部分）与 CLI 绑定的命令构造（十项表，不运行真 CLI）。

缓存命中的另一半（同一 as_of_seq 下后一个会话首次请求的缓存读 token > 0）要真模型，留到 D4 真机。
"""

import json
import os
from pathlib import Path

import pytest
from adapter_rig import CFG, PRE_CUT, graph, lease_bootstrap  # noqa: F401  fixture

from paoding_adapter import backend as be
from paoding_adapter.package import common_prefix_ratio, render, surface
from paoding_fenjue.contract import at, current

GOLDEN = Path(__file__).with_name("golden") / "reason_package.txt"
R = {"usd_milli": 1000, "wall_s": 600}


def _reason_lease(g):
    lid = lease_bootstrap(g)
    g.submit("tok-sinan", "p1", "rel", [{"op": "release", "body": {"lease": lid, "outcome": "nothing"}}])
    out = g.submit(
        "tok-sinan",
        "p1",
        "lease-r",
        [{"op": "lease", "body": {"kind": "reason", "holder": "sn1", "reserve": R, "ttl_s": 120}}],
    )
    return g.state["leases"][out["results"][0]["id"]]


STATEMENT1 = (
    "一台服务在给定环境里运行。题目材料包括它的配置文件、启动脚本与一份运行日志。"
    "目标是确定某个配置项的实际取值，并把它作为候选提交；判官按精确匹配裁决。"
    "授权范围只允许读取目标环境，不允许修改它。环境可以随时重置到基线。"
    "日志很长，只有一部分与目标相关；配置文件之间存在覆盖关系，后加载的覆盖先加载的。"
)
STATEMENT = STATEMENT1
LIMITS = {"budget": R, "max_turns": 40, "ops_quota": {"facts": 20, "intents": 8}, "tools": ["submit", "show"]}


def _render(g, lease, statement=STATEMENT, **kw):
    kw.setdefault("limits", LIMITS)
    return render(
        g.state,
        "p1",
        lease,
        statement=statement,
        judges_cfg=CFG.judges,
        budget=g.budget("p1"),
        kits=[
            {"name": "k2", "description": "第二个", "path": "/kits/k2"},
            {"name": "k1", "description": "第一个", "path": "/kits/k1"},
        ],
        **kw,
    )


def _add_intents(g, n, start=0):
    for i in range(start, start + n):
        g.submit(
            "tok-human",
            "p1",
            f"i{i}",
            [
                {
                    "op": "add_intent",
                    "body": {"title": f"方向 {i}：检查第 {i} 组配置项", "premises": [], "risk": "r0", "budget": R},
                }
            ],
        )


def test_golden_package_bytes(graph):
    """前缀字节稳定：同一状态渲染出的任务包与黄金文件逐字节相同。改动渲染须同时更新黄金文件（PD_UPDATE_GOLDEN=1）。"""
    from adapter_rig import open_problem

    open_problem(graph)
    lease = _reason_lease(graph)
    _add_intents(graph, 3)
    pkg = _render(graph, lease)
    text = pkg.system + "\n----\n" + pkg.user
    if os.environ.get("PD_UPDATE_GOLDEN"):
        GOLDEN.parent.mkdir(exist_ok=True)
        GOLDEN.write_text(text, encoding="utf-8")
    assert text == GOLDEN.read_text(encoding="utf-8")
    assert pkg.as_bytes() == _render(graph, lease).as_bytes()  # 同一状态两次渲染逐字节相同


@pytest.mark.parametrize("scale", [1, 2, 4])
def test_prefix_stable_when_only_nodes_added(graph, scale):
    """3.4.5 的 5（异议 002 第 3 项裁决后的验收）：只新增节点时，前一个包的①–④逐字节是后一个包的前缀。

    可变段⑤–⑦不参与断言；整包公共前缀比例只作遥测读数打印，不设阈值。"""
    from adapter_rig import open_problem

    open_problem(graph)
    lease = _reason_lease(graph)
    _add_intents(graph, 2)
    a = _render(graph, lease, statement=STATEMENT1 * scale)
    _add_intents(graph, 3, start=2)
    b = _render(graph, lease, statement=STATEMENT1 * scale)
    assert a.prefix and a.system.startswith(a.prefix)
    assert b.prefix.startswith(a.prefix) and b.prefix != a.prefix  # ①–④ 100% 字节前缀稳定
    assert b.system.encode().startswith(a.prefix.encode())
    ra = common_prefix_ratio(a.system + a.user, b.system + b.user)
    print(f"遥测 scale={scale} statement={len((STATEMENT1 * scale).encode())}B ratio={ra:.3f}")


def test_concurrent_sessions_share_system_prefix(graph):
    """同一 as_of_seq 下并发启动的两个 Explore：①–⑤逐字节相同，差别只在⑥⑦。"""
    from adapter_rig import open_problem

    open_problem(graph)
    _reason_lease(graph)
    _add_intents(graph, 2)
    a_iid, b_iid = sorted(graph.state["intents"])
    la = {"id": "l_a", "kind": "explore", "target": a_iid}
    lb = {"id": "l_b", "kind": "explore", "target": b_iid}
    a, b = _render(graph, la), _render(graph, lb)
    assert a.system == b.system and a.user != b.user
    assert a.package["as_of_seq"] == b.package["as_of_seq"] == graph.state["seq"]


def test_package_records_hints_shown(graph):
    """HMI H4：任务包的 focus.hints 记下本会话看到的 Hint，供“暴露关联”投影。"""
    from adapter_rig import open_problem

    open_problem(graph)
    lease = _reason_lease(graph)
    hid = graph.submit("tok-human", "p1", "h1", [{"op": "hint", "body": {"text": "看看配置"}}])["results"][0]["id"]
    pkg = _render(graph, lease)
    assert pkg.package["focus"]["hints"] == [hid]
    assert "看看配置" in pkg.user and "看看配置" not in pkg.system  # Hint 进⑥，不破坏前缀


def test_no_timestamps_in_prefix(graph):
    from adapter_rig import open_problem

    open_problem(graph)
    lease = _reason_lease(graph)
    pkg = _render(graph, lease)
    prefix = pkg.system[: pkg.system.index("# ⑤")]
    assert str(graph.state["now"]) not in prefix and lease["id"] not in prefix


# ---------- CLI 绑定：十项表 ----------


def _plan(tmp_path, tools=be.PROXY_TOOLS, resume=False, model="", window=0, compact_at=0):
    return be.LaunchPlan(
        "l_7",
        tmp_path / "workspace",
        tmp_path / "system.md",
        "任务",
        tmp_path / "mcp.json",
        proxy_tools=tools,
        proxy_url="http://proxy:8080",
        task_token="pdt-abc",
        max_budget_usd=1.5,
        max_turns=40,
        resume=resume,
        model=model,
        context_window=window,
        compact_at=compact_at,
    )


def _flag(argv, name):
    return argv[argv.index(name) + 1]


def test_binding_ten_items(tmp_path):
    argv, env = be.CliBinding().command(_plan(tmp_path))
    assert argv[0] == "claude" and _flag(argv, "-p") == "任务"
    assert _flag(argv, "--output-format") == "stream-json" and "--verbose" in argv  # 1
    assert "--bare" in argv  # 2
    assert set(_flag(argv, "--tools").split(",")) == set(be.FILE_TOOLS) and "--restricted" in argv  # 3
    assert not {"Bash", "PowerShell", "WebFetch"} & set(_flag(argv, "--tools").split(","))
    assert _flag(argv, "--mcp-config").endswith("mcp.json") and "--strict-mcp-config" in argv  # 4
    allowed = _flag(argv, "--allowedTools").split(",")  # 5
    assert {"mcp__paoding__exec", "mcp__paoding__submit", "mcp__paoding__show"} <= set(allowed)
    assert _flag(argv, "--permission-prompts") == "none"
    assert _flag(argv, "--append-system-prompt-file").endswith("system.md")  # 6
    assert _flag(argv, "--session-id") == be.session_uuid("l_7")  # 7
    assert _flag(argv, "--max-budget-usd") == "1.50"  # 8
    assert "--max-turns" not in argv  # 帮助文本未列出，回合上限由 Adapter 执行
    assert env == {
        "ANTHROPIC_BASE_URL": "http://proxy:8080",
        "ANTHROPIC_API_KEY": "pdt-abc",
        "HOME": str(tmp_path / "home"),
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "MCP_TOOL_TIMEOUT": "720000",  # 等一次工具调用至多 600 秒，再留两分钟
        "CLAUDE_CODE_MCP_TOOL_IDLE_TIMEOUT": "720000",  # 工具端静默的上限同上；不设 CLI 300 秒就放弃
    }


@pytest.mark.parametrize("model", ["claude-sonnet-5-5", "us.anthropic.claude-haiku-5-5", "sonnet", "Opus"])
def test_the_cli_budget_line_is_kept_for_models_the_cli_can_price(tmp_path, model):
    argv, _ = be.CliBinding().command(_plan(tmp_path, model=model))
    assert _flag(argv, "--max-budget-usd") == "1.50" and _flag(argv, "--model") == model


@pytest.mark.parametrize("model", ["vendor-x-chat", "some-model-v4"])
def test_the_cli_budget_line_is_left_out_for_models_the_cli_does_not_know(tmp_path, model):
    """CLI 不认的模型名按替代价目估花费，估得比代理实计高一个数量级，会在只花了预留零头时就停会话。
    这种模型不给 --max-budget-usd，硬顶照旧是端点代理的三道 429（I6）。模型名照传。"""
    argv, _ = be.CliBinding().command(_plan(tmp_path, model=model))
    assert "--max-budget-usd" not in argv and _flag(argv, "--model") == model
    argv, _ = be.CliBinding(model=model).command(_plan(tmp_path))  # 绑定上的缺省模型同样算
    assert "--max-budget-usd" not in argv and _flag(argv, "--model") == model


CONTEXT_KEYS = {"CLAUDE_CODE_MAX_CONTEXT_TOKENS", "CLAUDE_AUTOCOMPACT_PCT_OVERRIDE", "ANTHROPIC_DEFAULT_HAIKU_MODEL"}


@pytest.mark.parametrize("model", ["vendor-x-chat", "some-model-v4"])
def test_the_cli_is_told_the_registered_window_of_a_model_it_does_not_know(tmp_path, model):
    """19 YH2：CLI 认不准的模型按它猜的窗口压缩。档案登记了窗口与压缩比例就照登记的告诉它，
    后台小调用也指向同一个模型名。"""
    _, env = be.CliBinding().command(_plan(tmp_path, model=model, window=128_000, compact_at=60))
    assert {k: env[k] for k in CONTEXT_KEYS} == {
        "CLAUDE_CODE_MAX_CONTEXT_TOKENS": "128000",
        "CLAUDE_AUTOCOMPACT_PCT_OVERRIDE": "60",
        "ANTHROPIC_DEFAULT_HAIKU_MODEL": model,
    }
    _, env = be.CliBinding(model=model).command(_plan(tmp_path, window=128_000))  # 绑定上的缺省模型同样算
    assert env["CLAUDE_CODE_MAX_CONTEXT_TOKENS"] == "128000" and env["ANTHROPIC_DEFAULT_HAIKU_MODEL"] == model
    assert "CLAUDE_AUTOCOMPACT_PCT_OVERRIDE" not in env  # 没登记压缩比例：CLI 缺省


@pytest.mark.parametrize("model", ["vendor-x-chat", "claude-sonnet-5-5"])
def test_nothing_is_added_when_the_profile_registers_no_window(tmp_path, model):
    """没登记窗口与压缩比例的档案：认得的模型什么都不加，认不准的只把后台小调用指向同一个模型名。"""
    _, env = be.CliBinding().command(_plan(tmp_path, model=model))
    added = {k: env[k] for k in CONTEXT_KEYS if k in env}
    assert added == ({} if model.startswith("claude-") else {"ANTHROPIC_DEFAULT_HAIKU_MODEL": model})


@pytest.mark.parametrize("model", ["claude-sonnet-5-5", "sonnet", ""])
def test_a_model_the_cli_knows_keeps_its_own_window(tmp_path, model):
    """CLI 认得的模型（含别名与缺省）窗口由它自己定，登记的窗口不去盖它，后台小调用也不改；压缩比例照给。"""
    _, env = be.CliBinding().command(_plan(tmp_path, model=model, window=64_000, compact_at=70))
    assert {k: env[k] for k in CONTEXT_KEYS if k in env} == {"CLAUDE_AUTOCOMPACT_PCT_OVERRIDE": "70"}


def test_binding_resume_and_reason(tmp_path):
    argv, _ = be.CliBinding().command(_plan(tmp_path, tools=("submit", "show"), resume=True))
    assert _flag(argv, "--resume") == be.session_uuid("l_7") and "--session-id" not in argv
    assert "mcp__paoding__exec" not in _flag(argv, "--allowedTools")


def test_container_has_no_real_key(tmp_path):
    argv, env = be.CliBinding().command(_plan(tmp_path))
    d = be.container_argv("cli:2.1", "pd-model-l_7", "pd-l_7", tmp_path / "workspace", tmp_path, argv, env)
    joined = " ".join(d)
    assert "ANTHROPIC_API_KEY=pdt-abc" in joined and "sk-" not in joined
    assert "--cap-drop" in d and "no-new-privileges" in d and "--privileged" not in d
    assert d.count("--mount") == 2


def test_mcp_config_shape():
    assert json.loads(be.mcp_config("http://h/mcp/k")) == {
        "mcpServers": {"paoding": {"type": "http", "url": "http://h/mcp/k"}}
    }


@pytest.mark.parametrize("role", ["bootstrap", "reason", "explore"])
def test_prompts_say_how_to_finish(role):
    """真实测试报告（P0-A）：模型找到答案却不知道要 claim_done 提交，题卡在 stalled 等人。
    每个角色的提示词都要讲清终态怎么达成：bootstrap、explore 自己 claim_done，reason 开“提交答案”的 Intent。"""
    from paoding_adapter.package import PROMPTS

    common = (PROMPTS / "common.md").read_text(encoding="utf-8")
    text = (PROMPTS / f"{role}.md").read_text(encoding="utf-8")
    assert "claim_done" in common and 'target 填 "goal"' in common
    assert f"角色：{role}" in text and "final" in text
    if role == "reason":
        assert "add_intent" in text and "提交答案" in text and "exec" in text  # reason 没有 exec，交给 explore
    else:
        assert "claim_done" in text and 'target="goal"' in text


def test_memory_notes_go_into_section_three_only_when_present(graph):  # noqa: F811
    """v1.5：开题登记的召回叙述（排除路径、花费画像、recall_noverify 的事实）列进③；没有时③与旧版相同。"""
    from adapter_rig import open_problem

    open_problem(graph)
    lease = _reason_lease(graph)
    plain = _render(graph, lease)
    assert "记忆（叙述" not in plain.system and "memory_notes" not in plain.package
    p = graph.state["problems"]["p1"]
    notes = [{"mem": "a" * 64, "kind": "excluded", "title": "直连 8080 走不通"}]
    graph.state = {**graph.state, "problems": {"p1": {**p, "recall": {"items": [], "notes": notes}}}}
    shown = _render(graph, lease)
    third = shown.system.split("# ③ 锦囊\n", 1)[1].split("\n# ④", 1)[0]
    assert third.startswith(plain.system.split("# ③ 锦囊\n", 1)[1].split("\n", 1)[0])  # 锦囊索引不变
    assert "直连 8080 走不通" in third and "未在本题复核" in third
    assert "直连 8080 走不通" in shown.package["memory_notes"]


# ---------- 形态与工具面（焚决 22 TN1a：会话运行器与分量账共用的纯函数） ----------


def test_surface_layers_the_continuous_and_subtask_faces_in_order():
    gf = at(PRE_CUT)  # 子任务散火之前的那一版：做完模型与子任务两层都有（焚决 23 §5）
    assert gf is not None
    assert (
        "sub" not in current().params("H3", "h3.base") and "spawn" not in surface(current(), "solve", task_env=True)[1]
    )
    assert current().params("H2", "h2.sinan")["broad_first"]["on"] is False  # 自动分派与先广后深一起散火
    face = gf.params("H3", "h3.base")
    shape, plain = surface(gf, "solve")
    assert plain == tuple(shape["tools"])  # 不是做完模型：只有形态自己列的工具

    _, cont = surface(gf, "solve", task_env=True)
    assert set(plain) <= set(cont) and set(face["continuous"]) <= set(cont)  # 后台任务、环境现状、求助

    _, sub = surface(gf, "solve", task_env=True, sub=True)
    cut = face["sub"]
    assert not set(cut.get("drop", ())) & set(sub)  # 子任务：不交付、不求助、不再分
    assert set(cut.get("add", ())) <= set(sub)  # 多一样写回

    _, both = surface(gf, "solve", task_env=True, grants=lambda: True, kb=lambda: True)
    assert both[: len(cont)] == cont  # 申请工具与资料工具接在最后，先申请后资料
    assert both[len(cont)] == face["grant_tool"]
    assert both[len(cont) + 1 :] == tuple(gf.params("H3", "h3.kb")["tools"])


class _Fixed:
    """一版只有一个写死工具面的形态的功法（方案分析那种），只给 surface 用到的两样。"""

    def form(self, role, pid=None):
        return {"tools": ["intake", "deliver"], "fixed_tools": True}

    def params(self, slot, fid=None, pid=None):
        return {"h3.base": {"grant_tool": "request_access"}, "h3.kb": {"tools": ["kb_search"]}}[fid]


def test_surface_does_not_ask_about_grants_or_knowledge_when_the_form_fixes_its_tools():
    asked: list[str] = []

    def ask(what: str):
        def f() -> bool:
            asked.append(what)
            return True

        return f

    shape, tools = surface(_Fixed(), "solve", grants=ask("grants"), kb=ask("kb"))
    assert tools == ("intake", "deliver") and asked == []
    _, tools = surface(current(), "explore", grants=ask("grants"), kb=ask("kb"))  # 不写死的形态两样都问
    assert asked == ["grants", "kb"] and "request_access" in tools
