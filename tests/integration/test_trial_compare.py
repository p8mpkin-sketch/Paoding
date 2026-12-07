"""做完模型对照的组装配置样例（scripts/trial/compare.yaml）与运行手册（scripts/trial/compare.md）：

样例照全栈的读法读得进来，几项对照要的取值都在（17 附篇第 1.2 节、第 3.1 节、第 4.1 节、第 4.6 节）；
手册里切换两个方向写的设置值都是设置存储认的取值。不起实例、不连任何外部服务。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from settings_hub import EXEC_MODELS  # noqa: E402
from stack import CONTINUOUS_BASE, StackConfig  # noqa: E402

TRIAL = ROOT / "scripts" / "trial"


def test_the_compare_config_loads_and_pins_what_the_comparison_needs(tmp_path):
    cfg = StackConfig.load(tmp_path, TRIAL / "compare.yaml")
    assert cfg.backend == "real" and cfg.executor == "docker"
    assert cfg.companions == ("pd-relay-8810",)  # 连评测台的中继登记成伴随服务
    assert cfg.stall_s == 600 and cfg.env_hibernate_s == 300
    assert cfg.continuous_base == CONTINUOUS_BASE == "full"  # 不写即 full；写 basic 是回滚的第 2 级
    assert cfg.env_system_packages is True
    assert cfg.analysis["enabled"] is False  # 对照的是开放道的求解会话，不是方案分析实例


def test_the_runbook_switches_both_ways_with_values_the_settings_store_accepts():
    doc = (TRIAL / "compare.md").read_text(encoding="utf-8")
    to = re.findall(r"settings set lanes\.exec_model (\w+)", doc)
    assert set(to) == {"continuous", "shifts"} and set(to) <= set(EXEC_MODELS)
    assert "compare.yaml" in doc and "pd-relay-8810:*" in doc
