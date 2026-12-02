"""做完模型的处境与执行同源（执行模型重做 17 §5.3）：适配层告诉智能体的几样，与别的组件实际执行时读的是同一个值。

适配层只许经各组件的契约访问别人，而这几个值不在契约里（哮天犬的软线、执行层虚拟环境的位置、网页判“连续失败”
的次数），所以对齐放在这里，跨组件读。哪一边改了而另一边没改，这里就红。
"""

from __future__ import annotations

import re
from pathlib import Path

import paoding_watchdog.contract  # noqa: F401  先载契约（dog 与它互相引用）
from paoding_watchdog.dog import SOFT_LINE

from paoding_adapter import situation as sit
from paoding_adapter.session import AdapterConfig
from paoding_executor import taskenv

ROOT = Path(__file__).resolve().parents[2]


def test_the_closing_line_the_agent_is_told_is_the_watchdogs():
    assert AdapterConfig(root=Path("/x")).soft_line == SOFT_LINE


def test_the_venv_the_agent_is_told_is_where_the_executor_puts_it():
    assert sit.VENV == taskenv.VENV


def test_the_fail_streak_is_the_one_the_task_page_marks():
    story = (ROOT / "web/src/model/story.ts").read_text(encoding="utf-8")
    m = re.search(r"export const FAIL_STREAK = (\d+);", story)
    assert m is not None and int(m.group(1)) == sit.FAIL_STREAK
