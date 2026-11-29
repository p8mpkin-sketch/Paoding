"""原形适配的冒烟记录，评测台那一头（`paoding_eval.yuanxing.ready`）与登记批次那一头（`liangju.pici.smoke_lacks`）
各核一遍：量具不 import 评测台，两边的规矩由这里对齐。"""

import copy
import sys
from pathlib import Path

from paoding_eval import yuanxing as yx

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # 量具在仓库根下，不是装进环境的包
from liangju import pici  # noqa: E402


def record() -> dict:
    return {
        "kind": yx.SMOKE_KIND,
        "adapter": yx.identity(),
        "program": {"argv0": "某个程序", "version": "9.9.9", "stand_in": False},
        "model": "m",
        "conditions": {c: {"ok": True, "what": yx.CONDITION_ZH[c], "why": []} for c in yx.CONDITIONS},
    }


def test_both_sides_know_the_same_record_and_the_same_six_conditions():
    assert pici.SMOKE_KIND == yx.SMOKE_KIND and pici.SMOKE_CONDITIONS == yx.CONDITIONS
    assert pici.ADAPTER_ID.fullmatch(yx.identity()["id"])
    arm = {"model": "m", "what": f"经原形适配 {yx.identity()['id']} 起"}
    assert yx.ready(record()) == [] == pici.smoke_lacks(record(), arm)


def test_whatever_one_side_turns_down_the_other_turns_down_too():
    def faults():
        for c in yx.CONDITIONS:
            r = record()
            r["conditions"][c]["ok"] = False
            yield r
            r = record()
            del r["conditions"][c]
            yield r
        yield {**record(), "kind": "别的"}
        yield {**record(), "program": {"version": "0.0.0", "stand_in": True}}
        yield {**record(), "program": {"version": "", "stand_in": False}}
        yield {**record(), "program": None}
        yield {**record(), "model": ""}
        yield {**record(), "conditions": None}
        yield None

    n = 0
    for bad in faults():
        n += 1
        assert yx.ready(copy.deepcopy(bad)) and pici.smoke_lacks(copy.deepcopy(bad)), bad
    assert n == 2 * len(yx.CONDITIONS) + 7
