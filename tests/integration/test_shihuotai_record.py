"""试火台写出的试火记录（`liangju.shihuotai.build_record`）要被判定那一头收下（`paoding_fenjue.shihuo.check_record`）。
量具不 import 组件，两边的形状由这里对齐。"""

import sys
from pathlib import Path

from paoding_fenjue import shihuo

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # 量具在仓库根下，不是装进环境的包
from liangju import shihuotai, tici  # noqa: E402
from liangju.common import sha, write_json  # noqa: E402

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


def test_what_is_not_a_finished_judging_trial_is_turned_down(tmp_path):
    bdir = batch(tmp_path, purpose="中期旗帜")
    record = shihuotai.build_record(bdir, tmp_path / "q.json", PLAN)
    assert any("只作旗帜" in e for e in shihuo.check_record(record, PLAN))
    write_json(bdir / "aborted.json", {"why": "花费到了总上限"})
    record = shihuotai.build_record(bdir, tmp_path / "q.json", PLAN)
    assert any("没有跑完" in e for e in shihuo.check_record(record, PLAN))
