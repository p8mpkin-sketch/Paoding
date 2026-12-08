"""停机前封存已关的题（通鉴）：评测台接连起停两次全栈时，第二次开题要匹配得到第一次那道题。

起因：main 上 eval/tests/test_memory_arms.py::test_recall_noverify_only_narrates 时红时绿。第一次全栈在题关了之后
立刻被停：关题时还在途的会话要交回用量，封存要等它们；等它们收完，封存循环已经停了，判例没封。第二次全栈起来，
封存循环转第一圈之前评测台就去匹配，匹配不到，召回清单里没有那条环境事实。
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
E2E = ROOT / "scripts" / "e2e"

from stack import Stack, StackConfig, docker_available  # noqa: E402

pytestmark = pytest.mark.skipif(not docker_available(), reason="组装根要 Docker")


class Memory:
    def __init__(self, fail: bool = False):
        self.calls: list[str] = []
        self.fail = fail

    def seal_closed(self):
        self.calls.append("seal")
        if self.fail:
            raise OSError("磁盘满了")
        return ["p1"]

    def close(self):
        self.calls.append("close")


def make(tmp_path):
    return Stack(StackConfig.load(tmp_path / "home", E2E / "config.yaml", port=0, static_dir=None, executor="none"))


def test_stop_seals_closed_problems_after_the_sessions_are_in_and_before_the_store_closes(tmp_path, caplog):
    stack = make(tmp_path)
    real = stack.memory
    stack.memory = mem = Memory()
    try:
        with caplog.at_level(logging.INFO):
            stack.stop()
        assert mem.calls == ["seal", "close"]
        assert any("停机前封存判例：['p1']" in r.getMessage() for r in caplog.records)
    finally:
        real.close()


def test_a_seal_that_fails_on_the_way_out_is_logged_and_the_stop_carries_on(tmp_path, caplog):
    stack = make(tmp_path)
    real = stack.memory
    stack.memory = mem = Memory(fail=True)
    try:
        stack.stop()
        assert mem.calls == ["seal", "close"]
        assert any("停机前封存判例失败" in r.getMessage() for r in caplog.records)
    finally:
        real.close()


def test_the_hub_seals_without_claiming_recalls(tmp_path):
    stack = make(tmp_path)
    try:
        assert stack.memory.seal_closed() == []  # 没有关了的题
    finally:
        stack.stop()
