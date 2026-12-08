"""pd watch（19 YH12 ③）：跟着运行流水，告警当场打，概况按段打；--once 汇总就退；只读。"""

from __future__ import annotations

import io

from paoding_pd import watch
from paoding_pd.cli import parser


class FakeRemote:
    def __init__(self, pages):
        self.pages, self.calls = list(pages), []

    def call(self, method, path, body=None):
        self.calls.append((method, path))
        assert method == "GET" and body is None  # 只读
        return self.pages.pop(0) if self.pages else (200, {"items": [], "next_after": self.last})

    @property
    def last(self):
        return int(self.calls[-1][1].split("after=")[1].split("&")[0])


def page(rows, after):
    return 200, {"problem": "p1", "items": rows, "next_after": after, "total": after}


ROWS = [
    {"n": 1, "ts": 0, "kind": "sched", "event": "started", "role": "solve", "lease": "l_2", "in_flight": 1},
    {"n": 2, "ts": 0, "kind": "session", "event": "start", "lease": "l_2", "role": "solve"},
    {"n": 3, "ts": 0, "kind": "tool", "lease": "l_2", "tool": "exec", "ok": True, "ms": 5},
    {"n": 4, "ts": 0, "kind": "tool", "lease": "l_2", "tool": "deliver", "ok": False, "code": "not_final", "ms": 2},
    {"n": 5, "ts": 0, "kind": "alert", "alert": "waiting_human", "level": "warn", "key": "q_9", "why": "q_9"},
]
TURNS = [
    {"n": 9, "ts": 0, "kind": "turn", "lease": "l_2", "status": 200},
    {"n": 10, "ts": 0, "kind": "turn", "lease": "l_2", "status": 502, "why": "upstream_error:TimeoutError"},
    {"n": 11, "ts": 0, "kind": "net", "lease": "l_2", "target": "bench-a:1337", "exit": 0, "ms": 9},
]
END = [
    {
        "n": 6,
        "ts": 0,
        "kind": "session",
        "event": "end",
        "lease": "l_2",
        "outcome": "done",
        "delivered": "answered",
        "usd_milli": 1500,
    },
    {"n": 7, "ts": 0, "kind": "dog", "action": "soft", "lease": "l_2"},
    {"n": 8, "ts": 0, "kind": "sched", "event": "closed", "why": "solved"},
]


def test_the_parser_knows_watch():
    a = parser().parse_args(["watch", "p1", "--once"])
    assert a.cmd == "watch" and a.target == "p1" and a.once and a.every == 60


def test_once_sums_up_the_whole_log_and_lists_the_alerts():
    out = io.StringIO()
    a = parser().parse_args(["watch", "p1", "--once"])
    assert watch.cmd_watch(FakeRemote([page(ROWS + END, 8)]), a, out.write) == 0
    text = out.getvalue()
    assert text.startswith("p1：流水 8 条\n")
    assert "在途会话 0 · 开 1、结束 done/answered×1 · 工具 2 次（出错 not_final×1）" in text
    assert "哮天犬 soft×1" in text and "结束的会话花 1.50 美元" in text
    assert "[告警]" in text and "停下等人答复（waiting_human）：q_9" in text


def test_following_prints_alerts_at_once_and_a_summary_per_stretch_until_closed():
    out = io.StringIO()
    a = parser().parse_args(["watch", "p1", "--every", "60", "--poll", "1"])
    t = iter([0, 10, 70, 80, 90])
    r = FakeRemote([page(ROWS, 5), page([], 5), page(END, 8)])
    assert watch.cmd_watch(r, a, out.write, sleep=lambda s: None, clock=lambda: next(t), rounds=10) == 0
    lines = out.getvalue().splitlines()
    assert lines[0].startswith("[告警]") and "waiting_human" in lines[0]
    assert "在途会话 1" in lines[1] and "开 1" in lines[1]  # 第二次读时过了 60 秒：打第一段的概况
    assert "结束 done/answered×1" in lines[2] and lines[3] == "p1 已关题"
    assert [p for _, p in r.calls] == [f"/v1/problems/p1/telemetry?after={n}&limit=5000" for n in (0, 5, 5)]


def test_a_log_that_cannot_be_read_is_said_and_exits_1():
    out = io.StringIO()
    a = parser().parse_args(["watch", "nope", "--once"])
    r = FakeRemote([(404, {"code": "unknown_ref", "detail": "没有题 nope"})])
    assert watch.cmd_watch(r, a, out.write) == 1
    assert "读不到 nope 的运行流水：unknown_ref：没有题 nope" in out.getvalue()


def test_model_calls_and_targets_show_in_the_summary():
    s = watch.summarize(TURNS)
    line = watch.summary_line(s, 1)
    assert "模型 2 次（出错 upstream_error:TimeoutError×1）" in line and "出站 bench-a:1337×1" in line
