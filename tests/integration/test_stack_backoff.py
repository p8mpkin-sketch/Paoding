"""司南故障退避在组装根里的接线（h2.sinan@3，17 §4.6）：GET /v1/problems/{pid}/retry 读司南此刻是否在退避，
POST 是人点“立即重试”（只认人的令牌）。退避本身的规则在 sinan/tests/test_backoff.py。不需要 Docker。"""

from __future__ import annotations

import sys
import urllib.error
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "scripts" / "e2e"))

from drive import call, open_problem  # noqa: E402
from stack import Stack, StackConfig  # noqa: E402

from paoding_adapter.contract import SessionRecord  # noqa: E402
from paoding_sinan.contract import Sinan, SinanConfig  # noqa: E402


class Clock:
    t = 50.0

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def stack(tmp_path):
    s = Stack(StackConfig.load(tmp_path / "home", port=0, executor="none"))
    url = s.http.serve()
    yield s, url
    s.http.close()


def backing_off(s: Stack, pid: str, clock: Clock) -> Sinan:
    """一个给了钟的司南，收回一个没做事就失败的求解会话（收回记录走它自己的 _done，不起会话）。"""
    sn = Sinan(SinanConfig(token="unused", clock=clock), s.graph, s.graph, s.blobs, s.runner)
    p = s.graph.state["problems"][pid]
    s.graph.state["problems"][pid] = {**p, "exec_model": "continuous"}  # 只改读到的状态：当它是做完模型的题
    rel = {"outcome": "failed", "why": "执行环境起不来：磁盘满"}
    sn._done(
        {"pid": pid, "item": {"kind": "solve"}, "lease": "l_1"},
        _Done(SessionRecord("l_1", "failed(error)", release=rel, tool_calls=0)),
    )
    s.sinans[pid] = sn
    return sn


class _Done:
    def __init__(self, rec: SessionRecord) -> None:
        self.rec = rec

    def exception(self) -> None:
        return None

    def result(self) -> SessionRecord:
        return self.rec


def test_the_task_page_reads_the_backoff_and_a_human_retries_at_once(stack):
    s, url = stack
    assert open_problem(url, s.human_token, "p1")["ok"]
    assert call(url, "/v1/problems/p1/retry") == {"problem": "p1", "backoff": None}  # 没有在调度它的司南
    clock = Clock()
    backing_off(s, "p1", clock)
    clock.t += 0.5
    got = call(url, "/v1/problems/p1/retry")
    assert got == {
        "problem": "p1",
        "backoff": {"retry": 1, "in_s": 1.5, "wait_s": 2, "why": "执行环境起不来：磁盘满"},
    }
    now = call(url, "/v1/problems/p1/retry", {}, token=s.human_token)
    assert now["backoff"]["in_s"] == 0 and now["backoff"]["retry"] == 1
    with pytest.raises(urllib.error.HTTPError) as e:
        call(url, "/v1/problems/p1/retry", {}, token=s.tok["sinan"])  # 只认人的令牌
    assert e.value.code == 403


def test_retrying_when_nothing_is_backing_off_is_refused(stack):
    s, url = stack
    assert open_problem(url, s.human_token, "p1")["ok"]
    with pytest.raises(urllib.error.HTTPError) as e:
        call(url, "/v1/problems/p1/retry", {}, token=s.human_token)
    assert e.value.code == 409
    with pytest.raises(urllib.error.HTTPError) as e:
        call(url, "/v1/problems/nope/retry")
    assert e.value.code == 404
