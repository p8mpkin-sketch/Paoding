"""墙钟不决定内容（15 第 8 节，第 2 步 2a；18 号计划 K2a）。

判三件事，各带一种该被抓住的坏情形：

1. 拖慢不改内容：假时钟让每读一次就过去很久，回放同一份录音（14 份合成录音与按题读的脚本），产物与交付逐字节
   相同。坏情形：把回退开关 `wall_lines` 打开（回到两条墙钟线），同样拖慢，内容就变了——测试认得出。
2. 看门狗触发：整次运行记「未完成（超时）」，停在 halted，交付里没有任何产物、没有半截的报告；簿记里有终止记录；
   之后再来追问也原样再说一次，不接着做。坏情形：拿超时之前已经成形的产物（部分交付）去比，测试认得出。
3. 时限都不触发时，与以前逐字节相同（缺省不设总时限、开关关着）。
"""

from __future__ import annotations

import json
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "engine_fixtures"))

import cases  # noqa: E402
from qled_script import STATEMENT, QScript  # noqa: E402

from paoding_fenjue.engine import kernel, qled, schema  # noqa: E402
from paoding_fenjue.engine.dan import Recorded  # noqa: E402
from paoding_fenjue.engine.run import Config, Engine  # noqa: E402

DELTA = cases.HERE / "delta" / "code"
SLOW_S = 10_000.0  # 每读一次时钟就过去这么久：比两条墙钟线（480、1200 秒）都长得多


class Clock:
    """假时钟：每读一次往前走 `step` 秒。step 为 0 就是停住的钟（最快的机器）。"""

    def __init__(self, step: float) -> None:
        self.t, self.step, self.reads = 0.0, step, 0
        self._lock = threading.Lock()

    def __call__(self) -> float:
        with self._lock:
            self.reads += 1
            self.t += self.step
            return self.t


def products(ws: Path) -> dict[str, bytes]:
    """工作区里内容寻址的产物，逐字节。"""
    return {p.name: p.read_bytes() for p in sorted((ws / "artifacts").glob("*.json"))}


def stable(answer: str) -> str:
    """交付正文去掉产物对照表（登记号）与“检验用时”（本进程的秒数，只是读数）。"""
    return "\n".join(x for x in answer.split("## 产物对照")[0].splitlines() if not x.startswith("检验用时"))


def recorded(fx: str, form: str, ws: Path, clock: Clock, limits: qled.Limits | None = None) -> Engine:
    cfg = Config(
        run=f"p_fixture_{fx}_{form}",
        source_label=cases.LABELS[fx],
        date=cases.DATE,
        bang=cases.bang(),
        canaries=cases.CANARIES,
        clock=clock,
        limits=limits or qled.Limits(),
    )
    return Engine(ws, Recorded.load(cases.recording(fx, form)), {"a_1": cases.HERE / fx / form}, cfg)


def scripted(ws: Path, clock: Clock, dan: QScript | None = None, **limits: object) -> tuple[Engine, dict, QScript]:
    dan = dan or QScript()
    cfg = Config(
        run="p_q",
        source_label=cases.LABELS["delta"],
        date=cases.DATE,
        bang=cases.bang(),
        canaries=cases.CANARIES,
        parallel=1,
        clock=clock,
        limits=qled.Limits(**limits),  # type: ignore[arg-type]
    )
    eng = Engine(ws, dan, {"a_1": DELTA}, cfg)
    it = cases.intake("delta", "code", "dry_run")
    it["statement"] = STATEMENT
    return eng, it, dan


# ---------------------------------------------------------------- 1. 拖慢不改内容


@pytest.mark.parametrize("fx,form", cases.RUNS)
def test_slowing_every_call_replays_the_recording_byte_for_byte(fx, form, tmp_path):
    fast = recorded(fx, form, tmp_path / "fast", Clock(0.0))
    slow_clock = Clock(SLOW_S)
    slow = recorded(fx, form, tmp_path / "slow", slow_clock)
    d_fast, d_slow = fast.start(cases.intake(fx, form)), slow.start(cases.intake(fx, form))
    assert slow_clock.reads >= 1  # 慢钟真被读过
    assert products(slow.ws) == products(fast.ws)
    assert stable(d_slow.answer) == stable(d_fast.answer) and d_slow.artifacts == d_fast.artifacts
    assert d_slow.stop is None and d_slow.gate == d_fast.gate


def test_slowing_the_question_led_run_changes_nothing_but_the_time_reading(tmp_path):
    eng_f, it, dan_f = scripted(tmp_path / "fast", Clock(0.0))
    d_f = eng_f.start(it)
    eng_s, it, dan_s = scripted(tmp_path / "slow", Clock(SLOW_S))
    d_s = eng_s.start(it)
    assert sorted(dan_s.calls) == sorted(dan_f.calls)  # 读的、核的，一次不少
    assert products(eng_s.ws) == products(eng_f.ws)
    assert stable(d_s.answer) == stable(d_f.answer) and d_s.artifacts == d_f.artifacts
    assert eng_s.get("ql:read")["stop"] == eng_f.get("ql:read")["stop"]
    assert "到了" not in eng_s.get("ql:read")["stop"]
    # 只有用时读数不同
    assert eng_s.x["ql"]["elapsed_s"] > eng_f.x["ql"]["elapsed_s"]


def test_the_rollback_switch_brings_the_two_wall_clock_lines_back_and_the_test_sees_it(tmp_path):
    """坏情形一：墙钟决定内容。打开回退开关、同样拖慢，读得少、核得少——与快钟的产物不同。"""
    eng_f, it, _ = scripted(tmp_path / "fast", Clock(0.0), wall_lines=True)
    d_f = eng_f.start(it)
    eng_s, it, dan_s = scripted(tmp_path / "slow", Clock(SLOW_S), wall_lines=True)
    d_s = eng_s.start(it)
    assert eng_s.get("ql:read")["stop"] == "到了阅读的时间线"
    assert not any(k.startswith("heyan:") for k in dan_s.calls)
    assert products(eng_s.ws) != products(eng_f.ws) and stable(d_s.answer) != stable(d_f.answer)
    # 快钟（两条线都不到）下，开关开不开内容一样：开关只在墙钟到线时才起作用
    eng_o, it, _ = scripted(tmp_path / "off", Clock(0.0))
    assert stable(eng_o.start(it).answer) == stable(d_f.answer)


# ---------------------------------------------------------------- 2. 看门狗


def unfinished_and_nothing_delivered(eng: Engine, d) -> None:
    """看门狗触发后的样子：记「未完成（超时）」，没有部分交付，检查点里有终止记录。"""
    assert d.stop == "timeout" and d.outcome == "blocked" and not d.passed
    assert d.artifacts == {} and d.gate is None  # 一份产物都不带
    assert d.answer.startswith("未完成（超时）") and "## 产物对照" not in d.answer
    assert eng.state["step"] == "halted" and schema.errors(eng.state, "run") == []
    assert not any(u["state"] == "doing" for u in eng.state["units"])
    on_disk = json.loads((eng.ws / "engine.json").read_text(encoding="utf-8"))
    assert on_disk["timed_out"] == eng.x["timed_out"]


def test_the_watchdog_ends_the_run_as_unfinished_with_nothing_delivered(tmp_path):
    eng, it, dan = scripted(tmp_path, Clock(1.0), run_limit_s=40.0)
    d = eng.start(it)
    unfinished_and_nothing_delivered(eng, d)
    assert "超过总时限 40 秒" in d.answer
    t = eng.x["timed_out"]
    assert t["limit_s"] == 40.0 and t["elapsed_s"] >= 40.0 and t["step"] == "S3"
    # 超时之后不再调模型；再来一次（接着做、或运行已结束时的追问）原样再说一次超时，不接着做
    n = len(dan.calls)
    again = eng.resume()
    assert again.answer == d.answer and again.artifacts == {} and again.stop == "timeout"
    assert kernel.final(eng).answer == d.answer
    assert len(dan.calls) == n


def test_a_partial_delivery_on_timeout_would_be_caught(tmp_path, monkeypatch):
    """坏情形二：看门狗触发时照预算停的样子，停在当前单元、交出已经成形的那一部分。上面那条检查要认得出。"""

    def like_a_budget_stop(self: Engine, e: qled.RunTimedOut):
        return self._out(self._stop("timeout"))

    monkeypatch.setattr(Engine, "_timed_out", like_a_budget_stop)
    eng, it, _ = scripted(tmp_path, Clock(1.0), run_limit_s=50.0)  # 停在候选清单建好之后
    d = eng.start(it)
    assert d.stop == "timeout" and d.artifacts  # 确实是看门狗停的，而且带出了半截的产物
    with pytest.raises(AssertionError):
        unfinished_and_nothing_delivered(eng, d)


def test_the_watchdog_fires_inside_concurrent_reads_too(tmp_path):
    eng, it, dan = scripted(tmp_path, Clock(1.0), run_limit_s=60.0)
    eng.cfg.parallel = 4
    d = eng.start(it)
    assert d.stop == "timeout" and d.artifacts == {}


def test_no_limit_and_switch_off_is_the_default():
    lim = qled.Limits()
    assert lim.run_limit_s is None and lim.wall_lines is False


def test_the_brief_carries_the_limit_and_the_switch_into_the_engine():
    assert kernel._limits({}) == qled.Limits()
    got = kernel._limits({"run_limit_s": 5400, "wall_lines": True})
    assert got.run_limit_s == 5400.0 and got.wall_lines is True


def test_ql_json_records_the_switch_and_the_limit(tmp_path):
    """引擎把回退开关与总时限照实写进 ql.json 的 limits：真栈上的冒烟（配置 → 简报 → 引擎）就核这一栏。
    缺省记开关关、没有总时限；给了就记给的。"""
    cases_ = (("off", {}, (False, None)), ("on", {"wall_lines": True, "run_limit_s": 86400.0}, (True, 86400.0)))
    for name, kw, want in cases_:
        eng, it, _ = scripted(tmp_path / name, Clock(0.0), **kw)
        d = eng.start(it)
        assert d.stop is None  # 停住的钟：两条线与总时限都不到
        lim = json.loads((eng.ws / "ql.json").read_text(encoding="utf-8"))["limits"]
        assert (lim["wall_lines"], lim["run_limit_s"]) == want
