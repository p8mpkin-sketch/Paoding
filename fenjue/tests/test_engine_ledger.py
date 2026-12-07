"""单一预算账（15 第 3.2 节机制三、第 10.2 节第 2 步；18 号计划 K2b-1）。

`Meter` 先在账上预留、放行，回来记实际用量；三条局部的线（按步的份额、token、调用次数）并进这一本账。验收三条
（18 第 5.1 节 K2b-1/2 行）：

1. 性质测试：任意调用序列下，花费不超过上限加一次调用的输出上限（账本身的随机序列含并发；整次运行的随机上限）。
2. 故障注入：账满之后，任何一步再调用都被拒（逐个调用位置把账填满，从识别候选、答题到提炼、归位都试到）。
3. 上限设小时正常收尾：停在单元、存检查点、部分交付；追加预算后接着做，结果与不设限时相同。

另有：上限不触发时现有录音逐字节回放（两种模式都比）；回退开关回到原来的三条线；估输入用真正发出去的载荷。

花费的比较都用「千分之一美元的百万分之一」（账内的单位），不按千分之一美元取整，免得取整把超出的那一点吃掉。
夹具与脚本里的 token 数是随手写的整数（常比真发出去的字节还多），真端点上一个 token 至少一个字节、输出不超过
这次的上限：要量账的上界时，由 `Bounded` 把用量截到这个上界以内（或者每次都花满、或者在上界以内随机取）。
"""

from __future__ import annotations

import json
import random
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "engine_fixtures"))

import cases  # noqa: E402
from qled_script import STATEMENT, QScript  # noqa: E402

from paoding_fenjue.engine import budget, kernel, pills, qled  # noqa: E402
from paoding_fenjue.engine.budget import STAGE_SHARE, Ledger, LedgerFull  # noqa: E402
from paoding_fenjue.engine.dan import ROLES, Memo, Recorded, Reply  # noqa: E402
from paoding_fenjue.engine.run import ENGINE_FIRE, Config, Engine  # noqa: E402

PRICE = budget.Placeholder().price()
MICRO = 1_000_000
DELTA = cases.HERE / "delta" / "code"


class Bounded:
    """把用量截到真端点的上界以内：输入不超过真正发出去的字节数，输出不超过这次的上限。worst=True 每次都花满
    预留；seed 给了就在上界以内按键取一个确定的随机数（并发时也确定）。数一数真问到里面的调用。"""

    def __init__(self, inner: Any, *, worst: bool = False, seed: int | None = None) -> None:
        self.inner, self.worst, self.seed = inner, worst, seed
        self.calls: list[str] = []
        self._lock = threading.Lock()

    def call(self, role: str, key: str, payload: Any) -> Reply:
        r = self.inner.call(role, key, payload)
        tin, tout = budget.estimate(role, key, payload, ENGINE_FIRE)
        if self.worst:
            a, b = tin, tout
        elif self.seed is not None:
            rng = random.Random(f"{self.seed}:{key}")
            a, b = rng.randint(1, tin), rng.randint(0, tout)
        else:
            a, b = min(r.tokens_in, tin), min(r.tokens_out, tout)
        with self._lock:
            self.calls.append(key)
        return Reply(r.output, a, b, r.stop, r.cached)


@pytest.fixture
def tickets(monkeypatch: pytest.MonkeyPatch) -> list[budget.Ticket]:
    """放行了的每一张预留（求「一次调用的输出上限」用）。"""
    seen: list[budget.Ticket] = []
    orig = budget.Ledger.reserve

    def spy(self: Ledger, t: budget.Ticket, floor: int = 0) -> None:
        orig(self, t, floor)
        seen.append(t)

    monkeypatch.setattr(budget.Ledger, "reserve", spy)
    return seen


def out_cap(tickets: list[budget.Ticket]) -> int:
    return max((t.micro_out for t in tickets), default=0)


def unsettled_micro(led: Ledger, purpose: str) -> int:
    return sum(tin * PRICE[t][0] + tout * PRICE[t][1] for t, tin, tout in led.unsettled(purpose))


def actual(eng: Engine, purpose: str | None = None) -> int:
    """真花了的：已结算的（检查点里的花费加零头）加上回来了还没结算的。"""
    ps = [purpose] if purpose else list(STAGE_SHARE)
    return sum(eng._settled(p) + unsettled_micro(eng._ledger, p) for p in ps)


def within_cap(eng: Engine, tickets: list[budget.Ticket]) -> None:
    out = out_cap(tickets)
    total = int(eng.x["budget_usd_milli"])
    for p in STAGE_SHARE:
        assert actual(eng, p) <= budget.stage_cap(total, p) * MICRO + out, p
    assert actual(eng) <= total * MICRO + out


def qmake(ws: Path, dan: Any, *, parallel: int = 1, **cfg: Any) -> tuple[Engine, dict[str, Any]]:
    """按题读的脚本题（试算模式：识别候选、答题、提炼、归位一口气走完）。"""
    conf = Config(
        run="p_q",
        source_label=cases.LABELS["delta"],
        date=cases.DATE,
        bang=cases.bang(),
        canaries=cases.CANARIES,
        parallel=parallel,
        **cfg,
    )
    eng = Engine(ws, dan, {"a_1": DELTA}, conf)
    it = cases.intake("delta", "code", "dry_run")
    it["statement"] = STATEMENT
    return eng, it


def hmake(fx: str, ws: Path, dan: Any, **cfg: Any) -> Engine:
    """录音夹具（正式模式，一路走到交接包），与 `cases.engine` 相同，只多了几项配置。"""
    conf = Config(run=f"p_fixture_{fx}_code", source_label=cases.LABELS[fx], date=cases.DATE, bang=cases.bang(), **cfg)
    conf.canaries = cases.CANARIES
    return Engine(ws, dan, {"a_1": cases.HERE / fx / "code"}, conf)


def products(ws: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in sorted((ws / "artifacts").glob("*.json"))}


def stable(answer: str) -> str:
    """报告里与这一次无关的两样不比：检验用时（秒数），与调用那一行（接着做的那次有取自上次记录的）。"""
    lines = answer.split("## 产物对照")[0].splitlines()
    return "\n".join(ln for ln in lines if not ln.startswith(("检验用时", "- 调用：")))


def drive(eng: Engine, fx: str, on_pause: Any = None) -> tuple[Any, list[Any]]:
    """从立项走到交接包；中途被账停下就交给 on_pause（追加预算），再接着做。"""
    d = eng.start(cases.intake(fx, "code"))
    pauses = []
    for _ in range(200):
        if d.stop is not None:
            pauses.append(d)
            if on_pause is None:
                return d, pauses
            on_pause(eng, d)
            d = eng.resume()
            continue
        ids = list(eng.x.get("picked", []))
        if d.gate == "G1":
            d = eng.follow_up(cases.g1_block(eng.get("candidates.json")))
        elif d.gate == "G2":
            d = eng.follow_up(cases.g2_block(ids))
        elif d.gate == "G3":
            d = eng.follow_up(cases.g3_block(ids, fx))
        else:
            return d, pauses
    raise AssertionError("走了 200 轮还没走完")


def normal_pause(eng: Engine, d: Any) -> None:
    """正常收尾：停在单元、检查点落了盘、交付部分产物、说清楚怎么接着做；没有异常、没有坏掉的状态。"""
    assert d.stop == "stage" and d.outcome == "partial" and d.passed is False
    assert "预算份额用完" in d.answer and "追加预算后从这里接着做" in d.answer
    on_disk = json.loads((eng.ws / "run.json").read_text(encoding="utf-8"))
    assert on_disk["step"] == "paused_budget" and eng.x["paused_from"] in STAGE_SHARE
    assert not [u for u in on_disk["units"] if u["state"] == "doing"]
    assert set(d.artifacts) <= set(on_disk["artifacts"])
    assert eng._ledger.refused or any(u["state"] == "budget_cut" for u in on_disk["units"])
    assert not eng._ledger.inflight  # 停下时没有挂着的预留


# ---------------------------------------------------------------- 1. 性质测试


class Fake:
    """账后面的模型：用量在上界以内随机取（按键确定）；每次被问到时先核一遍账的不变式（这时别的调用可能在途）。"""

    def __init__(self, seed: int, check: Any) -> None:
        self.seed, self.check = seed, check
        self.calls: list[str] = []
        self._lock = threading.Lock()

    def call(self, role: str, key: str, payload: Any) -> Reply:
        self.check()
        tin, tout = budget.estimate(role, key, payload, ENGINE_FIRE)
        rng = random.Random(f"{self.seed}:{key}")
        with self._lock:
            self.calls.append(key)
        return Reply({}, rng.randint(1, tin), rng.randint(0, tout))


def test_property_any_call_sequence_spends_at_most_the_cap_plus_one_output(tickets):
    """账本身：随机的上限、随机的用途与载荷、随机的并发宽度、随机的留底（floor）；回来的用量有的当场结算、有的晚些、
    有的一直不结算（可省的一轮被整个放弃时那样）。每一刻真花了的（已结算 + 回来了没结算的）都不超过份额与总额
    加一次调用的输出上限；被拒的一次也没有问到模型。"""
    templates = sorted(pills.MAX_TOKENS) + ["not/a/template"]
    refused = admitted = 0
    for seed in range(300):
        rng = random.Random(seed)
        total = rng.choice([0, 1, rng.randint(2, 300), rng.randint(300, 6000)])
        settled = dict.fromkeys(STAGE_SHARE, 0)
        led = Ledger(total=lambda t=total: t, settled=settled.__getitem__, price=PRICE.__getitem__, form=ENGINE_FIRE)
        start = len(tickets)

        def holds(led: Ledger = led, settled: dict[str, int] = settled, start: int = start, total: int = total) -> None:
            with led.lock:
                out = out_cap(tickets[start:])
                spent = {p: settled[p] + unsettled_micro(led, p) for p in STAGE_SHARE}
                for p in STAGE_SHARE:
                    assert spent[p] <= led.cap(p) * MICRO + out
                assert sum(spent.values()) <= total * MICRO + out

        inner = Fake(seed, holds)
        meter = qled.Meter(inner, ledger=led)
        owed: list[tuple[str, str, int, int]] = []
        n = 0
        for _ in range(rng.randint(1, 40)):
            purpose = rng.choice(sorted(STAGE_SHARE))
            meter.purpose = purpose
            meter.floor = rng.choice([0, 0, 0, rng.randint(0, max(total, 1))])
            width = rng.choice([1, 1, 2, 4])
            jobs = []
            for _ in range(width):
                n += 1
                role = rng.choice(sorted(ROLES))
                payload = {"template": rng.choice(templates), "body": "字" * rng.randint(0, 30_000)}

                def go(
                    role: str = role, key: str = f"k{n}", payload: dict[str, Any] = payload, meter: Any = meter
                ) -> Any:
                    try:
                        r = meter.call(role, key, payload)
                    except LedgerFull:
                        return None
                    return (ROLES[role], r.tokens_in, r.tokens_out)

                jobs.append(go)
            for res in qled.par(jobs, width):
                if res is None:
                    refused += 1
                    continue
                admitted += 1
                owed.append((purpose, *res))
            while owed and rng.random() < 0.6:  # 单元收尾时结算；有的一直留着不结算
                p, tier, tin, tout = owed.pop(rng.randrange(len(owed)))
                settled[p] += tin * PRICE[tier][0] + tout * PRICE[tier][1]
                led.settle(p, tier, tin, tout)
            holds()
            assert len(inner.calls) == len(tickets) - start  # 被拒的没有问到模型
            assert not led.inflight
    assert refused > 100 and admitted > 1000  # 两种情形都充分出现过


@pytest.mark.parametrize("seed", range(16))
def test_property_holds_on_whole_runs_with_any_cap(seed, tickets, tmp_path):
    """整次运行：随机的上限、随机的并发宽度，用量在上界以内随机取或者每次花满。停下时（或做完时）真花了的不超过
    各用途的份额与总额加一次调用的输出上限。"""
    rng = random.Random(seed)
    cap = rng.choice([rng.randint(1, 400), rng.randint(400, 3000), rng.randint(3000, 9000)])
    dan = Bounded(QScript(), worst=seed % 4 == 0, seed=None if seed % 4 == 0 else seed)
    eng, it = qmake(tmp_path, dan, parallel=rng.choice([1, 4]), budget_usd_milli=cap)
    d = eng.start(it)
    assert d.stop in (None, "stage")
    within_cap(eng, tickets)
    if d.stop:
        normal_pause(eng, d)


@pytest.mark.parametrize("fx", [fx for fx, _ in cases.TO_HANDOFF])
def test_property_holds_across_sessions_when_budget_is_added(fx, tickets, tmp_path):
    """录音夹具走到交接包：上限小，每次被账停下就追加一点预算再接着做（同一个进程里，账接着记）。每一刻都在
    当时的上限加一次调用的输出上限以内。"""
    rng = random.Random(fx)
    dan = Bounded(Recorded.load(cases.recording(fx, "code")), seed=7)
    # 与内核里一样包一层调用备忘：被停下的单元接着做时，问过的取备忘，不再花钱
    eng = hmake(fx, tmp_path / "ws", Memo(dan, tmp_path / "calls.jsonl"), budget_usd_milli=rng.randint(50, 300))

    def more(e: Engine, d: Any) -> None:
        normal_pause(e, d)
        within_cap(e, tickets)
        e.add_budget(rng.randint(300, 2000))

    d, pauses = drive(eng, fx, more)
    assert pauses and d.stop is None
    within_cap(eng, tickets)


# ---------------------------------------------------------------- 2. 故障注入


class FillAfter(Bounded):
    """第 n 次调用回来之后把账填满：预算改成此刻已结算的数，模拟钱被别处花光了。"""

    def __init__(self, inner: Any, n: int) -> None:
        super().__init__(inner)
        self.n = n
        self.host: Engine | None = None

    def call(self, role: str, key: str, payload: Any) -> Reply:
        r = super().call(role, key, payload)
        if len(self.calls) == self.n and self.host is not None:
            self.host.x["budget_usd_milli"] = self.host._ledger.spent()
        return r


def test_fault_injection_a_full_ledger_refuses_every_call_of_every_step():
    """账满（每个用途的份额都满了；或者总额花满了，钱都花在一个用途上）：每个用途、每一种角色与模板都被拒，
    一次也问不到模型；拒的每一次都记下。"""
    templates = sorted(pills.MAX_TOKENS)
    for how in ("shares", "total"):
        total = 1000
        if how == "shares":
            settled = {p: budget.stage_cap(total, p) * MICRO for p in STAGE_SHARE}
        else:
            settled = dict.fromkeys(STAGE_SHARE, 0) | {"S3": total * MICRO}
        led = Ledger(total=lambda t=total: t, settled=settled.__getitem__, price=PRICE.__getitem__, form=ENGINE_FIRE)
        inner = Fake(0, lambda: None)
        meter = qled.Meter(inner, ledger=led)
        n = 0
        for p in STAGE_SHARE:
            meter.purpose = p
            for role in ROLES:
                for tpl in templates:
                    n += 1
                    with pytest.raises(LedgerFull) as e:
                        meter.call(role, f"k{n}", {"template": tpl})
                    assert e.value.purpose == p and e.value.scope == "problem"
        assert inner.calls == [] and len(led.refused) == n
        assert meter.made == meter.failed == 0  # 被拒的不算一次调用


def test_fault_injection_after_the_ledger_fills_no_step_gets_another_call(tmp_path):
    """逐个调用位置：第 n 次调用回来之后把账填满（预算改成此刻已结算的数，模拟钱被别处花光）。此后识别候选、答题、
    提炼、归位哪一步都再问不到模型；运行正常停下；不追加预算就接着做，照样一次也问不到。"""
    whole = Bounded(QScript())
    eng, it = qmake(tmp_path / "whole", whole)
    assert eng.start(it).stop is None
    total = len(whole.calls)
    hit: set[str] = set()
    for n in range(1, total):
        dan = FillAfter(QScript(), n)
        host, it = qmake(tmp_path / f"n{n}", dan)
        dan.host = host
        d = host.start(it)
        assert len(dan.calls) == n, (n, dan.calls[n:])
        normal_pause(host, d)  # 拒在调用之前（账），或拒在单元之间（这一步的份额已经用完）
        hit.add(host.x["paused_from"])
        d = host.resume()
        assert len(dan.calls) == n and d.stop == "stage"
    assert hit == set(STAGE_SHARE)  # 三个用途（识别候选、提炼要点、归位，答题记在归位上）都试到了


def test_fault_injection_with_concurrent_calls_still_stops_cleanly(tmp_path, tickets):
    """并发时把账填满：同一批里已经放行的照常回来，之后的都被拒；停得干净，追加预算后做完，结果与不设限时相同。"""
    whole = Bounded(QScript())
    eng, it = qmake(tmp_path / "whole", whole, parallel=4)
    clean = eng.start(it)
    same = 0
    for n in (2, 9, 16, 20, 24):
        dan = FillAfter(QScript(), n)
        host, it = qmake(tmp_path / f"p{n}", Memo(dan, tmp_path / f"calls{n}.jsonl"), parallel=4)
        dan.host = host
        d = host.start(it)
        normal_pause(host, d)
        asked = len(dan.calls)
        assert asked <= n + 3  # 填满时在途的至多是同一批里的另外三个
        host.add_budget(10_000_000)
        d = host.resume()
        assert d.stop is None
        assert len(dan.calls) == len(set(dan.calls))  # 每个调用只真问过一次
        # 账说停时阅读就停止扩读（15 第 8.3 节）、可省的核对就不做：这两样都没发生时，结果与不设限时逐项相同
        cut = (host.get("ql:read") or {}).get("stop") != eng.get("ql:read")["stop"]
        if not cut and not (host.get("ql:answer") or {}).get("stops"):
            assert sorted(dan.calls) == sorted(whole.calls)
            assert products(host.ws) == products(eng.ws) and stable(d.answer) == stable(clean.answer)
            same += 1
    assert same >= 3


# ---------------------------------------------------------------- 3. 上限设小时正常收尾


@pytest.mark.parametrize("fx", [fx for fx, _ in cases.TO_HANDOFF])
def test_a_small_cap_pauses_cleanly_and_adding_budget_finishes_the_same_run(fx, tmp_path):
    """录音夹具一路到交接包，上限从很小到刚好不够扫一遍：每次都正常停下（停在单元、检查点落盘、部分交付）；
    追加预算后接着做，产物、花费、问过的调用与不设限的那次逐项相同（被拒的没花钱，接着做时问过的取调用备忘）。"""
    rec = Recorded.load(cases.recording(fx, "code"))
    plain = Bounded(rec)
    ref = hmake(fx, tmp_path / "ref", plain)
    d_ref, _ = drive(ref, fx)
    assert d_ref.stop is None
    need = int(ref.state["spent"]["usd_milli"])
    seen_stops = 0
    for cap in sorted({1, 20, need // 8, need // 4, need // 2, need - need // 8}):
        dan = Bounded(Recorded.load(cases.recording(fx, "code")))
        eng = hmake(fx, tmp_path / f"c{cap}", Memo(dan, tmp_path / f"c{cap}.jsonl"), budget_usd_milli=cap)

        def more(e: Engine, d: Any) -> None:
            normal_pause(e, d)
            e.add_budget(10_000_000)

        d, pauses = drive(eng, fx, more)
        seen_stops += len(pauses)
        assert d.stop is None and pauses, cap
        assert products(eng.ws) == products(ref.ws)
        assert eng.state["spent"] == ref.state["spent"]
        assert sorted(dan.calls) == sorted(plain.calls)
    assert seen_stops >= 6


def test_a_small_cap_on_the_question_led_run_pauses_or_skips_only_what_can_be_skipped(tmp_path):
    """按题读的题，上限从很小到够用：要么正常停下（追加预算后做完），要么只省掉可省的（核对、改写、审读），
    报告里照实写「核对提前停下」、没核的标「未核对」。不出异常，不悄悄少做。"""
    kinds = set()
    for cap in (1, 100, 300, 600, 1000, 1500, 2000, 2500, 3000, 6000):
        dan = Bounded(QScript(), worst=True)
        eng, it = qmake(tmp_path / f"c{cap}", Memo(dan, tmp_path / f"c{cap}.jsonl"), budget_usd_milli=cap)
        d = eng.start(it)
        for _ in range(10):
            if d.stop is None:
                break
            normal_pause(eng, d)
            kinds.add("pause")
            eng.add_budget(10_000_000)
            d = eng.resume()
        assert d.stop is None
        stops = (eng.get("ql:answer") or {}).get("stops", [])
        if stops:
            kinds.add("skipped")
            assert stops == ["答题能用的预算用完（给后面的归位留了约 14 次调用的钱）"]
            assert "核对提前停下：答题能用的预算用完" in d.answer
            st = eng.get("ql:stats")
            assert st["unverified"] > 0
        assert any(k.startswith("cuiyi:") for k in dan.calls) and any(k.startswith("ruwei:") for k in dan.calls)
    assert kinds == {"pause", "skipped"}


def test_verification_leaves_money_for_placement(tmp_path):
    """账上留给后面的是钱：核对、改写、审读不许动给归位留的那一份（`tail_calls` 次调用的钱）。留得多到放不下
    核对时，核对一次也不开，后面的提炼与归位照常做。"""
    eng, it = qmake(tmp_path, QScript(), limits=qled.Limits(tail_calls=200))
    d = eng.start(it)
    calls = eng._meter.inner.calls
    assert not any(k.startswith("heyan:") for k in calls)
    assert any(k.startswith("cuiyi:") for k in calls) and any(k.startswith("ruwei:") for k in calls)
    assert "核对提前停下：答题能用的预算用完（给后面的归位留了约 200 次调用的钱）" in d.answer
    assert eng.get("ql:stats")["unverified"] == eng.get("ql:stats")["items"]


def test_reading_stops_at_its_share_of_the_money(tmp_path):
    """阅读至多花识别候选那份预算的 `read_share`；到了就停止扩读，排了队没读的照实写进报告。"""
    eng, it = qmake(tmp_path, QScript(), limits=qled.Limits(read_share=0.0005, batch=2))
    d = eng.start(it)
    rd = eng.get("ql:read")
    assert rd["stop"] == "阅读的预算份额用完" and rd["theirs"]["parts"] == 2
    assert "停止原因：阅读的预算份额用完" in d.answer and "排了队没读" in d.answer


# ---------------------------------------------------------------- 上限不触发时：原样回放；回退开关


@pytest.mark.parametrize("fx,form", cases.RUNS)
def test_recordings_replay_the_same_with_the_ledger_and_with_the_three_lines(fx, form, tmp_path):
    """上限不触发时，账与原来的三条线逐字节相同：产物、报告、花费、问过的调用。账上没有拒、没有没结算的、
    没有没标用途的调用。"""
    out = {}
    for lines in (False, True):
        rec = Recorded.load(cases.recording(fx, form))
        conf = Config(
            run=f"p_fixture_{fx}_{form}",
            source_label=cases.LABELS[fx],
            date=cases.DATE,
            bang=cases.bang(),
            canaries=cases.CANARIES,
            limits=qled.Limits(budget_lines=lines),
        )
        eng = Engine(tmp_path / str(lines), rec, {"a_1": cases.HERE / fx / form}, conf)
        d = eng.start(cases.intake(fx, form))
        out[lines] = (products(eng.ws), d.answer.split("## 产物对照")[0], eng.state["spent"], list(rec.calls))
        led = eng._ledger
        assert led.on is not lines and not led.refused and not led.inflight and not led.unlabeled
        assert all(not led.unsettled(p) for p in STAGE_SHARE)
    assert out[False] == out[True]


def test_the_question_led_run_is_the_same_under_both_switches_but_the_calls_line(tmp_path):
    for par in (1, 4):
        got = {}
        for lines in (False, True):
            dan = QScript()
            eng, it = qmake(tmp_path / f"{par}{lines}", dan, parallel=par, limits=qled.Limits(budget_lines=lines))
            d = eng.start(it)
            got[lines] = (products(eng.ws), stable(d.answer), eng.state["spent"], sorted(dan.calls))
            line = next(ln for ln in d.answer.splitlines() if ln.startswith("- 调用："))
            if lines:
                assert "上限 85，只数这一样" in line
            else:
                assert f"预算账上花了 {eng.state['spent']['usd_milli']}，上限 8475" in line
                assert "调用次数只是读数" in line and "取自上次记录、没有再发的 0 次" in line
            ql = json.loads((eng.ws / "ql.json").read_text(encoding="utf-8"))
            assert ql["limits"]["budget_lines"] is lines
            assert ql["ledger"]["on"] is not lines and ql["ledger"]["cap"] == 8475
            assert ql["ledger"]["spent"] == eng.state["spent"]["usd_milli"]
            assert {p: r["spent"] for p, r in ql["ledger"]["by_step"].items()} == {
                p: eng.state["spent"]["by_step"].get(p, 0) for p in STAGE_SHARE
            }
            assert ql["ledger"]["refused"] == [] and ql["ledger"]["unlabeled"] == 0
        assert got[False] == got[True]


def test_the_rollback_switch_turns_the_gate_off(tmp_path):
    """回退开关开着：账不拦（一次也不拒），预算只在单元之间按原来的份额查；同样的小上限下问到的调用比账上多。"""
    asked = {}
    for lines in (False, True):
        dan = Bounded(QScript(), worst=True)
        eng, it = qmake(tmp_path / str(lines), dan, budget_usd_milli=1500, limits=qled.Limits(budget_lines=lines))
        d = eng.start(it)
        assert d.stop == "stage"
        assert bool(eng._ledger.refused) is not lines
        asked[lines] = len(dan.calls)
    assert asked[True] > asked[False]


# ---------------------------------------------------------------- 估输入、接线


def test_the_estimate_reads_the_payload_that_is_really_sent(tickets):
    """里面那一层会给载荷添东西（带上前几次失败的原因）：估输入时照样添上再估。"""
    rows = [{"unit": "candidates", "note": "上一次的输出" * 400}]
    seen: list[dict[str, Any]] = []

    class Spy:
        def call(self, role: str, key: str, payload: Any) -> Reply:
            seen.append(dict(payload))
            return Reply({}, 1, 1)

    led = Ledger(total=lambda: 10**6, settled=lambda p: 0, price=PRICE.__getitem__, form=ENGINE_FIRE)
    meter = qled.Meter(kernel.Feedback(Spy(), lambda: rows), ledger=led)
    meter.purpose = "S3"
    payload = {"template": "shihuo/v2", "x": 1}
    meter.call("main", "shihuo:patterns:1", payload)
    sent = seen[0]
    assert "prior_failures" in sent
    assert tickets[-1].tokens_in == budget.estimate("main", "shihuo:patterns:1", sent, ENGINE_FIRE)[0]
    assert tickets[-1].tokens_in > budget.estimate("main", "shihuo:patterns:1", payload, ENGINE_FIRE)[0]


def test_the_switch_reaches_the_engine_from_the_brief():
    assert kernel._limits({}).budget_lines is False  # 缺省关：预算只认一本账
    assert kernel._limits({"budget_lines": True}).budget_lines is True
    assert Config(run="r", source_label="s", date="d").form == ENGINE_FIRE


def test_every_call_of_a_whole_run_is_charged_to_a_purpose(tmp_path):
    """引擎的每一步都标了用途：没有按当前步骤猜的调用；答题记在归位上，阅读与识别候选记在识别候选上。"""
    by: dict[str, set[str]] = {}
    orig = budget.Ledger.admit

    def spy(self: Ledger, purpose: str, role: str, key: str, payload: Any, floor: int = 0) -> Any:
        by.setdefault(key.split(":")[0], set()).add(purpose)
        return orig(self, purpose, role, key, payload, floor)

    budget.Ledger.admit = spy  # type: ignore[method-assign]
    try:
        eng, it = qmake(tmp_path, QScript())
        assert eng.start(it).stop is None
    finally:
        budget.Ledger.admit = orig  # type: ignore[method-assign]
    assert not eng._ledger.unlabeled
    assert by["cuiyi"] == {"S4"} and by["ruwei"] == {"S5"}
    assert by["shihuo"] == {"S3"} and by["read"] == {"S3"}
    assert by["dati"] == {"S5"} and by["heyan"] == {"S5"}
