"""试火台写出的试火记录（`liangju.shihuotai.build_record`）要被判定那一头收下（`paoding_fenjue.shihuo.check_record`）。
量具不 import 组件，两边的形状由这里对齐。"""

import sys
from pathlib import Path

import pytest

from paoding_fenjue import lianhua as lh
from paoding_fenjue import shihuo

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # 量具在仓库根下，不是装进环境的包
from liangju import shihuotai, tici  # noqa: E402
from liangju.common import read_json, sha, write_json  # noqa: E402

JUDGE = {"model": "盲判的模型", "version": "7", "prompts": "p1", "sample": 3, "seconds_per_item": 60}
ARM = {
    "what": "…",
    "model": "m",
    "version": "v1",
    "endpoint": "proxy",
    "sampling": {},
    "meter": "ledger",
    "price_table": "t",
}
PLAN = {
    "dossier": "003",
    "arms": {"B": ARM, "B1": ARM},
    "judge": JUDGE,
    "questions": {"set": "SET-H", "digest": "d" * 64, "count": 2},
    "caps": {"per_item_usd_milli": 100, "total_usd_milli": 800},
    "watchdog_seconds": 600,
    "seed": "s",
}


def batch(tmp_path, purpose="判定"):
    bdir = tmp_path / "batch"
    head = {
        "id": "J-1",
        "purpose": purpose,
        "plan_hash": sha(PLAN),
        "judge": JUDGE,
        "question_set": {"code": "SET-H", "digest": "d" * 64, "count": 2},
        "runs_per_question": 2,
        "arms": {"B": {**ARM, "role": "benhuo"}, "B1": {**ARM, "role": "tonghuo"}},
        "caps": {"per_question_usd_milli": 100, "total_usd_milli": 800},
        "end": {"commit": "c"},
        "reused": [],
    }
    write_json(bdir / "batch.json", head)
    index, runs = [], []
    for arm in ("B", "B1"):
        for q in ("q1", "q2"):
            for rep in (1, 2):
                a = tici.Attempt(
                    arm=arm, question=q, rep=rep, status="finished", models_seen=["m"],
                    usage={"input": 1, "cached_input": 0, "output": 1, "calls": 1}, cost_usd_milli=40,
                    price_table="t", metering="预算账", elapsed_s=1.0, gongfa="g" * 16, answer="回答",
                )  # fmt: skip
                tici.save(bdir, a)
                blind = f"{arm}-{q}-{rep}"
                index.append({"arm": arm, "question": q, "rep": rep, "blind": blind})
                write_json(bdir / "verdicts" / f"{blind}.json", {"answered": True, "true": arm == "B" or rep == 1})
                runs.append({"key": f"{arm}/{q}/{rep}", "pid": f"j-1-{blind}".lower(), "log_head": sha(blind)})
    write_json(bdir / "index.json", index)
    write_json(bdir / "runs.json", runs)
    return bdir


def test_the_record_the_bench_writes_is_one_the_verdict_side_accepts(tmp_path):
    assert shihuo.digest(PLAN) == sha(PLAN)  # 两边算计划哈希的办法相同
    bdir = batch(tmp_path)
    record = shihuotai.build_record(bdir, tmp_path / "q.json", PLAN)
    assert shihuo.check_record(record, PLAN) == []
    assert set(shihuo.RECORD_KEYS) <= set(record)
    cells = shihuo.pairs(record, PLAN)["B:B1"]  # 四格由逐题次的结果重算
    assert cells == {"both": 2, "first": 2, "second": 0, "neither": 0}
    # 试火的账（K2b-2）另报的这一批实际花掉的，放在 cost 里另一栏；判定那一头照样收
    runs = read_json(bdir / "runs.json")
    kept = [{"key": r["key"], "arm": r["key"].split("/")[0], "pid": r["pid"], "kind": "kept"} for r in runs]
    entries = [{**e, "cost_usd_milli": 40, "floor": False} for e in kept]
    entries.append({**entries[0], "pid": "j-1-void", "kind": "voided", "cost_usd_milli": 7})
    write_json(bdir / "ledger.json", {"v": 1, "total_usd_milli": 800, "entries": entries})
    record = shihuotai.build_record(bdir, tmp_path / "q.json", PLAN)
    assert record["cost"]["ledger"]["spent_usd_milli"] == 327 and shihuo.check_record(record, PLAN) == []


def test_what_is_not_a_finished_judging_trial_is_turned_down(tmp_path):
    bdir = batch(tmp_path, purpose="中期旗帜")
    record = shihuotai.build_record(bdir, tmp_path / "q.json", PLAN)
    assert any("只作旗帜" in e for e in shihuo.check_record(record, PLAN))
    write_json(bdir / "aborted.json", {"why": "花费到了总上限"})
    record = shihuotai.build_record(bdir, tmp_path / "q.json", PLAN)
    assert any("没有跑完" in e for e in shihuo.check_record(record, PLAN))


# ---------------------------------------------------------------- 三只金丝雀经试火台（现行设计 9.3）

BIRD_ARMS = ("B", "B1", "F", "A0")
ROLES = {"B": "benhuo", "B1": "tonghuo", "F": "hehuo", "A0": "yuanxing"}
BIRD_PLAN = {
    **PLAN,
    "dossier": "canary",
    "arms": dict.fromkeys(BIRD_ARMS, ARM),
    "caps": {**PLAN["caps"], "total_usd_milli": 9999},
}
NATIVE = [f"{lh.BENCH_CANARY_NATIVE}=passed"]


def bird_record(tmp_path, name, passes):
    """试火台对着一个金丝雀的批次写出的记录。`passes[臂]` 是这条臂过线的题次数（一共 4 个题次）。"""
    bdir = tmp_path / name
    head = {
        "id": name,
        "purpose": "判定",
        "plan_hash": sha(BIRD_PLAN),
        "judge": JUDGE,
        "question_set": {"code": "SET-H", "digest": "d" * 64, "count": 2},
        "runs_per_question": 2,
        "arms": {n: {**ARM, "role": ROLES[n]} for n in BIRD_ARMS},
        "caps": {"per_question_usd_milli": 100, "total_usd_milli": 9999},
        "end": {"commit": "c"},
        "reused": [],
        "canary": True,
    }
    write_json(bdir / "batch.json", head)
    index = []
    for arm in BIRD_ARMS:
        for i, (q, rep) in enumerate((q, rep) for q in ("q1", "q2") for rep in (1, 2)):
            a = tici.Attempt(
                arm=arm, question=q, rep=rep, status="finished", models_seen=["m"],
                usage={"input": 1, "cached_input": 0, "output": 1, "calls": 1}, cost_usd_milli=40,
                price_table="t", metering="预算账", elapsed_s=1.0, gongfa="g" * 16, answer="回答",
            )  # fmt: skip
            tici.save(bdir, a)
            blind = f"{arm}-{q}-{rep}"
            index.append({"arm": arm, "question": q, "rep": rep, "blind": blind})
            write_json(bdir / "verdicts" / f"{blind}.json", {"answered": True, "true": i < passes[arm]})
    write_json(bdir / "index.json", index)
    dims = dict(x.split("=") for x in NATIVE)
    return shihuotai.build_record(bdir, tmp_path / "q.json", BIRD_PLAN, dims)


SAME = {"B": 4, "B1": 4, "F": 4, "A0": 4}


@pytest.mark.parametrize(
    ("name", "passes", "outcome", "gate"),
    [
        ("安慰剂", SAME, "binghuo", "passed"),  # 合火与本火一样：没有哪一维胜
        ("退步", {**SAME, "F": 0}, "fanshi", "failed"),  # 本火维退了
        ("封顶", {**SAME, "F": 0}, "fanshi", "failed"),  # 核的是原形门：合火对拿本火充当的原形臂明显落后
    ],
)
def test_each_canary_run_through_the_bench_is_judged_as_it_should_be(tmp_path, name, passes, outcome, gate):
    record = bird_record(tmp_path, "bird", passes)
    assert shihuo.check_record(record, BIRD_PLAN) == []  # 拿本火充当的原形臂记的是功法摘要
    assert (
        record["bench"] == shihuotai.bench_version() and record["readings"][lh.BENCH_CANARY_NATIVE]["F"] == passes["F"]
    )
    got = lh.bench_canary(name, BIRD_PLAN, record)
    assert (got["ok"], got["outcome"], got["gate"]) == (True, outcome, gate)
    assert got["bench"] == record["bench"] and got["record_hash"] == shihuo.digest(record)


def test_a_bench_that_hides_a_known_difference_gets_its_canaries_wrong(tmp_path):
    flat = bird_record(tmp_path, "flat", SAME)  # 该有差别的地方没有量出差别
    assert [lh.bench_canary(n, BIRD_PLAN, flat)["ok"] for n in lh.BENCH_CANARIES] == [True, False, False]
    apart = bird_record(tmp_path, "apart", {**SAME, "F": 0})  # 不该有差别的地方量出了差别
    assert lh.bench_canary("安慰剂", BIRD_PLAN, apart)["ok"] is False


def test_a_canary_takes_only_its_own_plan_and_a_record_with_the_bench_version_and_the_native_reading(tmp_path):
    record = bird_record(tmp_path, "bird", SAME)
    for words, plan, rec in (
        ("金丝雀只有", BIRD_PLAN, record),
        ("档号不是 canary", {**BIRD_PLAN, "dossier": "003"}, record),
        ("计划哈希", {**BIRD_PLAN, "seed": "另一个"}, record),
        ("没有试火台的版本", BIRD_PLAN, {k: v for k, v in record.items() if k != "bench"}),
        ("--reading", BIRD_PLAN, {**record, "readings": {}}),
    ):
        with pytest.raises(lh.StepError, match=words):
            lh.bench_canary("不认识的" if words == "金丝雀只有" else "安慰剂", plan, rec)
    two = {**BIRD_PLAN, "arms": {n: ARM for n in ("B", "B1", "F")}}
    with pytest.raises(lh.StepError):  # 封顶要有原形臂（这里先被「记录不是照这份计划跑的」挡下也算）
        lh.bench_canary("封顶", two, record)


def test_an_outcome_counts_only_when_all_three_were_right_for_this_version_of_the_bench(tmp_path):
    record = bird_record(tmp_path, "bird", SAME)
    bad = bird_record(tmp_path, "bad", {**SAME, "F": 0})
    right = [
        lh.bench_canary("安慰剂", BIRD_PLAN, record),
        lh.bench_canary("退步", BIRD_PLAN, bad),
        lh.bench_canary("封顶", BIRD_PLAN, bad),
    ]
    bench = record["bench"]
    assert lh.canaries_lacking(bench, right) == []
    assert lh.canaries_lacking(None, right) != []
    assert lh.canaries_lacking(bench, right[:2]) == [f"封顶：没有对着这一版试火台（{bench}）判过"]
    assert lh.canaries_lacking("st-另一版", right)[0].startswith("安慰剂：没有对着这一版试火台")
    wrong = lh.bench_canary("退步", BIRD_PLAN, record)  # 判过几次的，有一次判错就算错
    assert lh.canaries_lacking(bench, [*right, wrong]) == ["退步：判错了"]


def test_the_gate_judges_again_and_does_not_take_the_word_of_the_result_file(tmp_path):
    """门不信结果文件里的 ok：拿文件带着的计划与记录自己再判一次。"""
    record = bird_record(tmp_path, "bird", SAME)
    bad = bird_record(tmp_path, "bad", {**SAME, "F": 0})
    right = [
        lh.bench_canary("安慰剂", BIRD_PLAN, record),
        lh.bench_canary("退步", BIRD_PLAN, bad),
        lh.bench_canary("封顶", BIRD_PLAN, bad),
    ]
    bench = record["bench"]
    bare = [{k: r[k] for k in ("kind", "name", "bench", "ok")} for r in right]  # 手写的四栏：不是核对命令写出的
    assert all("没有带判过的计划与记录" in why for why in lh.canaries_lacking(bench, bare))
    assert len(lh.canaries_lacking(bench, bare)) == 3
    forged = {**lh.bench_canary("退步", BIRD_PLAN, record), "ok": True}  # 判错的那份把 ok 改成了对
    assert lh.canaries_lacking(bench, [right[0], forged, right[2]]) == ["退步：判错了"]
    swapped = {**right[1], "record": record}  # 换了一份记录进去：与文件里写的摘要对不上
    assert "对不上" in lh.canaries_lacking(bench, [right[0], swapped, right[2]])[0]
    broken = {**right[2], "plan": {**BIRD_PLAN, "seed": "改过"}}  # 带的计划不是记录照着跑的那一份
    assert "重判不了" in lh.canaries_lacking(bench, [*right[:2], broken])[0]


def test_the_capped_canary_also_needs_the_capped_fire_not_to_be_taken(tmp_path):
    """封顶判对：原形门未过，并且结局是并火或反噬。合火胜过本火、只是输给原形的那种局面（不及原形）不算这只判对。"""
    ahead = bird_record(tmp_path, "ahead", {"B": 0, "B1": 0, "F": 2, "A0": 4})
    got = lh.bench_canary("封顶", BIRD_PLAN, ahead)
    assert (got["gate"], got["outcome"], got["ok"]) == ("failed", "buji", False)
    near = bird_record(tmp_path, "near", {**SAME, "F": 3})  # 只落后一个题次：没有超过噪声底，门看不出
    got = lh.bench_canary("封顶", BIRD_PLAN, near)
    assert (got["gate"], got["ok"]) == ("passed", False)
