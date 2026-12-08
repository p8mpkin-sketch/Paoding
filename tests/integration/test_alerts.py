"""运行告警（19 YH12 ③，scripts/alerts.py）：规则、只报一次、重启认回、告警命令、写回流水。"""

from __future__ import annotations

import inspect
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import alerts as al  # noqa: E402
from stack import Stack  # noqa: E402

from paoding_adapter.contract import Telemetry  # noqa: E402


class Clock:
    def __init__(self):
        self.ms = 1_000_000

    def __call__(self):
        return self.ms


def problem(**extra):
    return {"opened_seq": 1, "follow_ups": [], **extra}


@pytest.fixture
def setup(tmp_path, monkeypatch):
    clock = Clock()
    tel = Telemetry(tmp_path / "telemetry", clock=clock)
    state = {"problems": {"p1": problem()}, "leases": {}}
    runs: dict = {"p1": {"state": "working", "lease": "l_2"}}
    monkeypatch.setattr(al, "run_state", lambda st, pid: runs.get(pid))
    sent: list = []
    alerts = al.Alerts(
        tel,
        lambda: state,
        {"cmd": ["notify"]},
        clock=clock,
        spawn=lambda argv, data: sent.append((argv, json.loads(data))),
    )
    return clock, tel, state, runs, alerts, sent


def rules(tel, pid="p1"):
    return [(r["alert"], r["key"], r.get("why")) for r in tel.read(pid)["items"] if r["kind"] == "alert"]


def test_states_that_need_a_person_raise_once_each(setup):
    clock, tel, state, runs, alerts, sent = setup
    runs["p1"] = {"state": "asked", "ask": "q_5844"}
    alerts.tick()
    alerts.tick()
    runs["p1"] = {"state": "delivered", "delivery": "d_9", "outcome": "partial"}
    alerts.tick()
    runs["p1"] = {"state": "exhausted", "axis": "wall_s"}
    alerts.tick()
    assert rules(tel) == [
        ("waiting_human", "q_5844", "q_5844"),
        ("delivered", "d_9", "partial"),
        ("exhausted", "1:wall_s", "wall_s"),
    ]
    levels = [r["level"] for r in tel.read("p1")["items"] if r["kind"] == "alert"]
    assert levels == ["warn", "info", "warn"]
    assert [x[1]["alert"] for x in sent] == ["waiting_human", "delivered", "exhausted"]
    assert sent[0] == (
        ["notify"],
        {"problem": "p1", "alert": "waiting_human", "level": "warn", "key": "q_5844", "why": "q_5844"},
    )


def test_no_session_for_too_long_raises_once_per_stretch(setup):
    clock, tel, state, runs, alerts, _ = setup
    runs["p1"] = {"state": "scheduling"}
    alerts.tick()
    clock.ms += 299_000
    alerts.tick()
    assert rules(tel) == []
    clock.ms += 1_000
    alerts.tick()
    clock.ms += 60_000
    alerts.tick()
    assert [r[0] for r in rules(tel)] == ["no_session"]
    runs["p1"] = {"state": "working", "lease": "l_7"}  # 派上了：这一段断了
    alerts.tick()
    runs["p1"] = {"state": "scheduling"}
    alerts.tick()
    clock.ms += 300_000
    alerts.tick()
    assert [r[0] for r in rules(tel)] == ["no_session", "no_session"]


def test_a_fail_streak_and_waiting_access_requests(setup):
    clock, tel, state, runs, alerts, _ = setup
    state["leases"] = {
        "l_3": {"id": "l_3", "problem_id": "p1", "kind": "solve", "active": False, "ended_seq": 4},
        "l_5": {"id": "l_5", "problem_id": "p1", "kind": "solve", "active": False, "ended_seq": 6},
    }
    runs["p1"] = {"state": "retrying", "fails": 2, "requests_pending": 1}
    alerts.tick()
    runs["p1"] = {"state": "retrying", "fails": 3, "requests_pending": 1}
    alerts.tick()
    clock.ms += 600_000
    alerts.tick()
    assert rules(tel) == [("fail_streak", "l_5", "3"), ("access_pending", "1000000", "600s")]


def test_the_scheduler_waiting_on_config_raises_after_ten_minutes(setup):
    clock, tel, state, runs, alerts, _ = setup
    runs.clear()
    tel.emit("p1", "sched", event="wait", why="no_backend", role="verify")
    clock.ms += 599_000
    alerts.tick()
    assert rules(tel) == []
    clock.ms += 1_000
    alerts.tick()
    assert rules(tel) == [("waiting_config", "1000000", "no_backend")]
    tel.emit("p1", "sched", event="started", role="solve", lease="l_9", in_flight=1)  # 配好了、派上了：这一段了结
    clock.ms += 600_000
    alerts.tick()
    assert len(rules(tel)) == 1


def test_gate_refusals_closing_and_reviews(setup):
    clock, tel, state, runs, alerts, _ = setup
    for _ in range(4):
        tel.emit("p1", "tool", lease="l_2", tool="deliver", ok=False, code="not_final", ms=1)
    tel.emit("p1", "dog", action="soft", lease="l_2")
    tel.emit("p1", "dog", action="soft", lease="l_2")
    state["problems"]["p1"]["reviews"] = [{"id": "rv_40"}]
    alerts.tick()
    alerts.tick()
    assert rules(tel) == [("gate_refusals", "l_2", "3"), ("closing", "l_2", None), ("reviewed", "rv_40", "rv_40")]


def test_closed_problems_are_left_alone(setup):
    clock, tel, state, runs, alerts, _ = setup
    state["problems"]["p1"]["closed"] = True
    runs["p1"] = {"state": "asked", "ask": "q_1"}
    alerts.tick()
    assert rules(tel) == []


def test_a_restart_does_not_raise_again(setup, tmp_path):
    clock, tel, state, runs, alerts, _ = setup
    runs["p1"] = {"state": "asked", "ask": "q_5844"}
    alerts.tick()
    again_tel = Telemetry(tmp_path / "telemetry", clock=clock)
    again = al.Alerts(again_tel, lambda: state, None, clock=clock, spawn=lambda *_: None)
    again.seed(["p1"])
    again.tick()
    assert rules(again_tel) == [("waiting_human", "q_5844", "q_5844")]


def test_the_alerts_section_of_the_config_is_checked():
    assert al.alerts_config(None) == al.DEFAULTS
    assert al.alerts_config({"no_session_s": 120})["no_session_s"] == 120
    for bad in ({"nope": 1}, {"no_session_s": 0}, {"fail_streak": "3"}, {"cmd": "osascript"}, {"cmd": [""]}):
        with pytest.raises(ValueError):
            al.alerts_config(bad)


def test_a_command_that_cannot_start_is_said_once(caplog):
    al._broken.clear()
    al._spawn(["/nonexistent/notify"], b"{}")
    al._spawn(["/nonexistent/notify"], b"{}")
    assert len([r for r in caplog.records if "告警命令起不来" in r.getMessage()]) == 1


def test_the_watchdog_loop_runs_the_rules_every_round():
    src = inspect.getsource(Stack._dog_loop)
    assert "self._dog_telemetry(r)" in src and "self.alerts.tick()" in src


def test_upstream_errors_raise_once_per_bad_stretch_and_budget_stops_do_not_count(setup):
    clock, tel, state, runs, alerts, _ = setup
    for _ in range(5):
        tel.emit("p1", "turn", lease="l_2", status=429, why="task_reserve_exhausted")
    for status in (200, 200, 200, 200, 200, 529, 502):
        tel.emit("p1", "turn", lease="l_2", status=status)
    assert rules(tel) == []  # 2/7 没过三成（预算挡下的 5 条不算样本）
    tel.emit("p1", "turn", lease="l_2", status=502)  # 3/8
    tel.emit("p1", "turn", lease="l_2", status=502)
    assert [(r[0], r[2]) for r in rules(tel)] == [("upstream_errors", "3/8")]
    for _ in range(10):
        tel.emit("p1", "turn", lease="l_2", status=200)  # 好了：这一段了结
    for _ in range(4):
        tel.emit("p1", "turn", lease="l_2", status=502)
    assert [r[0] for r in rules(tel)] == ["upstream_errors", "upstream_errors"]


def test_context_close_to_the_registered_window_raises_once_per_lease(setup):
    clock, tel, state, runs, alerts, _ = setup
    tel.emit("p1", "session", event="launch", lease="l_2", role="solve", window=100_000)
    tel.emit("p1", "session", event="launch", lease="l_3", role="solve")  # 没登记窗口：不看
    tel.emit("p1", "turn", lease="l_2", status=200, **{"in": 20_000, "cache_read": 50_000})
    tel.emit("p1", "turn", lease="l_2", status=200, **{"in": 10_000, "cache_read": 70_000, "cache_write": 1_000})
    tel.emit("p1", "turn", lease="l_2", status=200, **{"in": 10_000, "cache_read": 80_000})
    tel.emit("p1", "turn", lease="l_3", status=200, **{"in": 900_000})
    assert rules(tel) == [("context_high", "l_2", "81%")]
