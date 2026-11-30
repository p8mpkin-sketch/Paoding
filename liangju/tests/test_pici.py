"""登记批次时核对原形适配的冒烟记录（现行设计 6.3：六条具备之前原形臂没有读数）。"""

import copy

from lj_rig import ARMS

from liangju import pici
from liangju.common import read_json, sha, write_json

ADAPTER = "yx-0123456789abcdef"
A0 = {**ARMS["B"], "role": "yuanxing", "what": f"参照智能体本身，经原形适配 {ADAPTER} 起"}
SMOKE = {
    "kind": pici.SMOKE_KIND,
    "adapter": {"id": ADAPTER},
    "program": {"argv0": "某个程序", "version": "9.9.9", "stand_in": False},
    "model": A0["model"],
    "conditions": {c: {"ok": True, "why": []} for c in pici.SMOKE_CONDITIONS},
}


def changed(**over):
    return {**copy.deepcopy(SMOKE), **over}


def test_a_smoke_record_is_enough_only_with_all_six_ticked_by_the_real_program():
    assert pici.smoke_lacks(SMOKE, A0) == [] == pici.smoke_lacks(SMOKE)
    assert pici.smoke_lacks(None) == ["不是原形适配的冒烟记录"] == pici.smoke_lacks({"kind": "别的"})
    off = changed()
    off["conditions"]["isolated"]["ok"] = False
    del off["conditions"]["clean"]
    assert pici.smoke_lacks(off, A0) == ["第 5 条没有打勾", "第 6 条没有打勾"]
    stand = changed(program={"version": "0.0.0 (stand-in)", "stand_in": True})
    assert pici.smoke_lacks(stand, A0) == ["冒烟用的是替身，不是参照程序本身"]
    assert pici.smoke_lacks(changed(program={"stand_in": False}), A0) == ["没有记参照程序的版本号"]
    assert pici.smoke_lacks(changed(adapter={}))[0] == "没有记适配的标识"


def test_the_record_must_be_for_this_arm_its_model_and_the_adapter_named_in_the_plan():
    assert "冒烟用的模型是 别的模型" in pici.smoke_lacks(changed(model="别的模型"), A0)[0]
    other = changed(adapter={"id": "yx-ffffffffffffffff"})
    assert "要重新冒烟" in pici.smoke_lacks(other, A0)[0]
    assert "说明栏" in pici.smoke_lacks(SMOKE, {**A0, "what": "参照智能体本身"})[0]  # 适配的标识没有进计划
    two = {**A0, "what": f"{ADAPTER} 或 yx-ffffffffffffffff"}
    assert "恰好一个" in pici.smoke_lacks(SMOKE, two)[0]


def test_registering_a_prototype_arm_needs_the_record_and_the_header_keeps_its_digest(tmp_path):
    arms, cfg, smoke = tmp_path / "arms.json", tmp_path / "cfg.yaml", tmp_path / "smoke.json"
    cfg.write_text("x: 1\n")
    write_json(smoke, SMOKE)

    def start(name: str, *more: str) -> int:
        base = ["start", "--batch", str(tmp_path / name), "--id", name, "--purpose", "中期旗帜"]
        tail = ["--arms", str(arms), "--config", str(cfg), "--set-code", "SET-A", "--set-source", "手出"]
        return pici.main([*base, *tail, *more])

    write_json(arms, {"B": ARMS["B"], "A0": A0})
    assert start("没给") == 2 and not (tmp_path / "没给").exists()  # 登记了原形臂而没有冒烟记录：不登记
    write_json(smoke, changed(program={"version": "0.0.0", "stand_in": True}))
    assert start("替身", "--yuanxing-smoke", str(smoke)) == 2 and not (tmp_path / "替身").exists()
    write_json(smoke, SMOKE)
    assert start("好的", "--yuanxing-smoke", str(smoke)) == 0
    doc = read_json(tmp_path / "好的" / "batch.json")
    assert doc["yuanxing_gate"] == "可判"
    assert doc["yuanxing"] == {
        "smoke": sha(SMOKE),
        "adapter": ADAPTER,
        "program_version": "9.9.9",
        "model": A0["model"],
    }

    write_json(arms, {"B": ARMS["B"]})
    assert start("多给", "--yuanxing-smoke", str(smoke)) == 2  # 没有原形臂却给了冒烟记录：多半是臂登记漏了
    assert start("没有原形臂") == 0
    doc = read_json(tmp_path / "没有原形臂" / "batch.json")
    assert doc["yuanxing"] is None and doc["yuanxing_gate"].startswith("未判")


def test_a_canary_plan_may_register_a_stand_in_prototype_arm_without_a_smoke_record():
    """封顶那一只拿本火充当原形臂（9.3），不经适配：只有档号写作 canary 的计划可以不给冒烟记录，批次头里写明是替身。"""
    arms = {"B": ARMS["B"], "A0": A0}
    assert pici.yuanxing_ready(arms, None, stand_in=True) == {"stand_in": True}
    assert pici.yuanxing_ready({"B": ARMS["B"]}, None, stand_in=True) is None
    assert pici.yuanxing_ready(arms, SMOKE, stand_in=True)["adapter"] == ADAPTER  # 给了冒烟记录就照常核
