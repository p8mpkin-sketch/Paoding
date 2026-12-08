"""全栈配置的装载（P2-4 第 6 项：配置统一为 YAML）。不需要 Docker。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
E2E = ROOT / "scripts" / "e2e"
sys.path.insert(0, str(ROOT / "scripts"))

from stack import StackConfig  # noqa: E402


def test_sample_config_is_yaml_and_resolves_relative_paths(tmp_path):
    cfg = StackConfig.load(tmp_path, E2E / "config.yaml")
    assert cfg.backend == "fake" and cfg.executor == "docker"
    assert cfg.scripts == {k: str(E2E / f"{k}.json") for k in ("bootstrap", "reason", "explore", "solve")}
    assert cfg.bases == {"basic": "python:3.12-slim", "full": "paoding-full:1"}  # 写了的盖上去，full 缺省就登记了
    assert cfg.continuous_base == "full"
    assert cfg.poll_s == 0.3 and cfg.dog_interval_s == 1.0


def test_no_config_file_means_empty_config(tmp_path):
    cfg = StackConfig.load(tmp_path)
    assert cfg.backend == "fake" and cfg.scripts == {} and cfg.executor == "docker"


def test_the_stall_threshold_defaults_to_the_designed_600_seconds_and_the_config_can_set_it(tmp_path):
    """一次模型请求多久没有输出算停滞：缺省 600 秒（17 §4.4），与适配层 AdapterConfig 的缺省同一个数；配置照旧能改。"""
    import dataclasses

    from paoding_adapter.session import AdapterConfig

    adapter_default = next(f.default for f in dataclasses.fields(AdapterConfig) if f.name == "stall_s")
    assert StackConfig.load(tmp_path).stall_s == adapter_default == 600
    (tmp_path / "config.yaml").write_text("stall_s: 90\n")
    assert StackConfig.load(tmp_path).stall_s == 90


def test_home_config_yaml_is_the_default(tmp_path):
    (tmp_path / "config.yaml").write_text("backend: fake\nexecutor:\n  kind: fake\npoll_s: 2\n")
    cfg = StackConfig.load(tmp_path)
    assert cfg.executor == "fake" and cfg.poll_s == 2


def test_empty_yaml_file_is_empty_config(tmp_path):
    (tmp_path / "config.yaml").write_text("# 只有注释\n")
    assert StackConfig.load(tmp_path).backend == "fake"


def test_legacy_config_json_still_loads(tmp_path):
    (tmp_path / "config.json").write_text(json.dumps({"executor": {"kind": "fake"}, "poll_s": 1.5}))
    cfg = StackConfig.load(tmp_path)
    assert cfg.executor == "fake" and cfg.poll_s == 1.5


def test_both_files_present_is_an_error(tmp_path):
    (tmp_path / "config.yaml").write_text("poll_s: 1\n")
    (tmp_path / "config.json").write_text("{}")
    with pytest.raises(ValueError, match="config.json"):
        StackConfig.load(tmp_path)


def test_top_level_must_be_a_mapping(tmp_path):
    (tmp_path / "config.yaml").write_text("- a\n- b\n")
    with pytest.raises(ValueError, match="映射"):
        StackConfig.load(tmp_path)


def test_system_packages_in_task_environments_is_on_unless_the_config_says_false(tmp_path):
    """executor.system_packages：任务级环境默认能装系统包（17 §5），写 false 即撤回；只认 true 或 false。"""
    assert StackConfig.load(tmp_path).env_system_packages is True
    (tmp_path / "config.yaml").write_text("executor:\n  kind: docker\n  system_packages: false\n")
    assert StackConfig.load(tmp_path).env_system_packages is False
    (tmp_path / "config.yaml").write_text("executor:\n  kind: docker\n  system_packages: 'no'\n")
    with pytest.raises(ValueError, match="executor.system_packages"):
        StackConfig.load(tmp_path)


def test_companions_are_a_list_of_local_container_names(tmp_path):
    """executor.companions（伴随服务）：缺省没有；写本机容器名的列表，不分大小写、重复的只记一次。
    不认单个名字、带端口的、地址、不是容器名的形状：放行哪个口由规则定，这里只说“这个名字是一台本机容器”。"""
    assert StackConfig.load(tmp_path).companions == ()
    (tmp_path / "config.yaml").write_text("executor:\n  companions: [pd-relay-8810, PD-Relay-8810, eval_hub.1]\n")
    assert StackConfig.load(tmp_path).companions == ("pd-relay-8810", "eval_hub.1")
    for bad in ("pd-relay-8810", "[pd-relay-8810:8810]", "[10.0.0.5]", "['-x']", "[3]", "[{name: x}]", "['']"):
        (tmp_path / "config.yaml").write_text(f"executor:\n  companions: {bad}\n")
        with pytest.raises(ValueError, match="executor.companions"):
            StackConfig.load(tmp_path)


def test_run_to_completion_tasks_open_on_full_unless_the_config_says_basic(tmp_path):
    """executor.continuous_base（变更表 006 第十七节）：缺省 full；写 basic 即撤回；只认 executor.bases 里登记的名字。
    executor.bases 逐项盖在缺省上：只写了 basic 的配置不会把 full 丢掉。"""
    cfg = StackConfig.load(tmp_path)
    assert cfg.continuous_base == "full" and cfg.bases == {"basic": "python:3.12-slim", "full": "paoding-full:1"}
    (tmp_path / "config.yaml").write_text("executor:\n  bases:\n    full: lab/full:7\n  continuous_base: basic\n")
    cfg = StackConfig.load(tmp_path)
    assert cfg.continuous_base == "basic" and cfg.bases == {"basic": "python:3.12-slim", "full": "lab/full:7"}
    for bad in ("math", "''", "[full]"):
        (tmp_path / "config.yaml").write_text(f"executor:\n  continuous_base: {bad}\n")
        with pytest.raises(ValueError, match="executor.continuous_base"):
            StackConfig.load(tmp_path)


def test_bases_given_as_a_parameter_follow_the_same_rule_as_the_config_file(tmp_path):
    """参数给的 bases 也是逐项盖在（缺省加配置文件的）表上：只给 basic 与别的名字，full 照旧在；参数里写没登记的
    continuous_base 照旧启动即报错（cz 审 #219：退避 → 恢复那条全栈测试就是只给了 basic 与 broken）。"""
    cfg = StackConfig.load(tmp_path, bases={"basic": "lab/py:1", "broken": "Paoding-Missing:0"})
    assert cfg.continuous_base == "full"
    assert cfg.bases == {"basic": "lab/py:1", "full": "paoding-full:1", "broken": "Paoding-Missing:0"}
    (tmp_path / "config.yaml").write_text("executor:\n  bases:\n    full: lab/full:7\n")
    cfg = StackConfig.load(tmp_path, bases={"basic": "lab/py:1"})
    assert cfg.bases == {"basic": "lab/py:1", "full": "lab/full:7"}
    with pytest.raises(ValueError, match="executor.continuous_base"):
        StackConfig.load(tmp_path, bases={"basic": "lab/py:1"}, continuous_base="broken")


def test_the_real_backend_opens_every_session_kind_the_scheduler_can_pick():
    """真实后端按 TASK_KINDS 开会话后端；司南按功法 H2 的 order 挑事项。order 里有、TASK_KINDS 里没有的种类，
    司南挑到它只会记“没有会话后端，等配置”，永远不派——开放道交付后的复核会话（verify）就这样漏过。
    此刻的 H2 与存档里每一版 H2（老题按开题时那一版派工）都要被盖住。"""
    from stack import TASK_KINDS

    import paoding_fenjue
    from paoding_sinan.loop import TASK_ORDER

    fires = Path(paoding_fenjue.__file__).parent / "archive" / "fires"
    orders = {"此刻": tuple(TASK_ORDER)}
    orders |= {p.name: tuple(json.loads(p.read_text())["params"]["order"]) for p in sorted(fires.glob("h2.*.json"))}
    assert len(orders) > 1
    for which, order in orders.items():
        assert set(order) <= set(TASK_KINDS), f"{which} 的 order 里有真实后端不开的种类：{set(order) - set(TASK_KINDS)}"
    assert "verify" in TASK_KINDS
