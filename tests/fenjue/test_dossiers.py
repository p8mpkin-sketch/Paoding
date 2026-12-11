"""炼档流程化（焚决 F5，docs/design/fenjue/06-migration.md §2）：功法里的每团火要么是本火，要么有一份已裁决的炼档。

本火：清单的 lineage.from 为空、也不带 lineage.dossier（焚决之前就有、F2 立名的那批）。
其余每团火（在功法里生效的，或在常设留出里的）都要指向 docs/design/fenjue/dossiers/ 下一份炼档，
那份档已经裁决为火莲或合炼，档里的火与清单的 id、火位一致。模板见 dossiers/TEMPLATE.md。

试火台的真跑停着的时候另有一条窄路（焚决 23 第 3 节第 8 条，`liangju.cunwang.kept`）：出身手工的炼档还没裁决，
它的火可以凭存亡账在功法里生效——账上是留下的件、在生效的这一版上有实战判赢、功法的修订记录里挂着记号。
这条路不加品阶、不进品阶史，炼档停在原来那一步。
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

import pytest

from paoding_fenjue import lianhua as lh
from paoding_fenjue import shapes
from paoding_fenjue.shapes import fire, fire_ids, gongfa

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from liangju import cunwang as cw  # noqa: E402  存亡账只读 JSON，不 import 组件

DOSSIERS = ROOT / "docs" / "design" / "fenjue" / "dossiers"
FILES = sorted(p for p in DOSSIERS.glob("[0-9][0-9][0-9]-*.json"))
SECTIONS = ("一、识火", "二、萃意", "三、入位", "四、验体", "五、融火", "六、裁决", "七、散火记录")
KEYS = (
    "dossier",
    "name",
    "title",
    "status",
    "identified",
    "fire",
    "kernel_lines_changed",
    "preregistered",
    "arms",
    "readings",
    "outcome_proposed",
    "jie_proposed",
    "metrics",
    "verdict",
    "reverts",
)
STATUSES = lh.STATUSES  # 识火 → 萃意 → 入位 → 设计已裁 → 验体 → 读数已出 → 收下 / 不收 → 散火
OUTCOMES = tuple(lh.OUTCOMES)  # 火莲、合炼、并火、反噬
TAKEN = lh.TAKEN  # 只有这两种可以入功法（03 §3）
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def load(p: Path) -> dict[str, Any]:
    d: dict[str, Any] = json.loads(p.read_text(encoding="utf-8"))
    return d


def dossiers() -> dict[str, dict[str, Any]]:
    return {load(p)["dossier"]: load(p) for p in FILES}


def in_gongfa() -> dict[str, str]:
    """功法里的每团火（生效的与常设留出的）→ 所在火位。"""
    g = gongfa()
    refs = [(slot, r) for part in ("fires", "holdout") for slot, rs in (g.get(part) or {}).items() for r in rs]
    return {r.partition("@")[0]: slot for slot, r in refs}


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.stem)
def test_each_dossier_is_complete(path: Path):
    d = load(path)
    missing = [k for k in KEYS if k not in d]
    assert not missing, f"{path.name} 缺 {missing}（照 TEMPLATE.json）"
    assert path.stem == f"{d['dossier']}-{d['name']}", "文件名是档号加短名"
    md = path.with_suffix(".md")
    assert md.exists(), f"{md.name} 不在：炼档是 .md 与 .json 一对"
    text = md.read_text(encoding="utf-8")
    assert [s for s in SECTIONS if f"## {s}" not in text] == [], "炼档的七节要齐（02 §9）"
    if d.get("generated"):  # 由 scripts/lianhua.py 写的：.md 就是 JSON 生成的那份，手改了会在这里红
        assert text == lh.render(d), f"{md.name} 与 {path.name} 生成的不一致：改 JSON 后 lianhua.py render"
    assert d["status"] in STATUSES
    assert DATE.match(d["identified"])
    assert d["outcome_proposed"] in (None, *OUTCOMES)
    assert isinstance(d["kernel_lines_changed"], int) and d["kernel_lines_changed"] >= 0
    f = d["fire"]
    assert f["lineage"].get("dossier") == d["dossier"], "档里的火要记出身：lineage.dossier 是本档"
    v = d["verdict"]
    if d["status"] in ("adopted", "rejected", "reverted"):
        assert isinstance(v, dict), f"{path.name}：状态 {d['status']} 要有第六节的裁决"
        assert v.get("by") and DATE.match(v.get("date", "")), "裁决要写裁决人与日期"
        assert v.get("outcome") in OUTCOMES
    manual = d.get("origin") == "手工"  # 手工的结局照记，不加品阶；装没装进功法看 verdict.installed
    if d["status"] == "adopted" and manual:
        assert v.get("installed") == lh.MANUAL and "jie" not in v
    elif d["status"] == "adopted":
        assert v["outcome"] in TAKEN, "只有火莲与合炼可以入功法"
        assert isinstance(v.get("jie"), int) and v["jie"] > 0
    if d["status"] == "rejected" and not manual:
        assert v["outcome"] not in TAKEN
    if d["status"] == "reverted":
        assert d["reverts"], "已散火的要在第七节记下谁、何时、为什么"


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.stem)
def test_readings_point_at_tests_that_still_exist(path: Path):
    """读数表里的出处是测试名时，那个测试还在（改名、删测试会让它变红，读数就失去了出处）。

    入位到设计已裁之间（含方案分析导入的炼档）测试还没写：实现线在验体之前写，所以从验体起才核。
    出处可以带参数（`tests/fenjue/trials.py T2`），只核文件与函数名；不是路径的说明（例：web 单测）不核。"""
    d = load(path)
    if d["status"] in ("identified", "distilled", "placed", "design_approved"):
        return
    for r in d["readings"]:
        node = (r.get("test") or "").split()[0] if r.get("test") else ""
        if not node or "/" not in node:
            continue
        file, _, name = node.partition("::")
        src = ROOT / file
        assert src.exists(), f"{path.name}：读数 {r['dim']} 的出处 {file} 不在了"
        assert not name or f"def {name}(" in src.read_text(encoding="utf-8"), f"{path.name}：{node} 不在了"


@pytest.mark.parametrize("fid", sorted(in_gongfa()))
def test_every_fire_in_the_gongfa_is_native_or_adopted(fid: str):
    f = fire(fid)
    lin = f["lineage"]
    if not lin["from"] and "dossier" not in lin:
        return  # 本火
    ds = dossiers()
    no = lin.get("dossier")
    assert no in ds, f"{fid} 不是本火（lineage.from={lin['from']}），却没有炼档（lineage.dossier）"
    d = ds[no]
    if d["status"] != "adopted":
        # 凭实战留下那条窄路：够格才放行，差在哪写出来。裁决不收、已散火的由下一条测试拦着，凭这条路回不来
        ledger = json.loads(cw.LEDGER.read_text(encoding="utf-8"))
        gap = cw.kept(ledger, fid) if d.get("origin") == "手工" else "只有出身手工的炼档走得了凭实战留下那条路"
        assert gap is None, (
            f"{fid} 在功法里，它的炼档 {no} 却是 {d['status']}：没裁决的火不能生效；也不够凭实战留下（{gap}）"
        )
        assert not any(h.get("dossier") == no for h in gongfa()["history"]), "凭实战留下不加品阶、不进品阶史"
    assert (d["fire"]["id"], d["fire"]["slot"]) == (fid, in_gongfa()[fid]), f"炼档 {no} 里的火与清单对不上"


def test_fires_that_were_not_taken_are_not_in_the_gongfa():
    live = in_gongfa()
    for no, d in dossiers().items():
        if d["status"] in ("rejected", "reverted"):
            assert d["fire"]["id"] not in live, f"炼档 {no} 不收或已散火，{d['fire']['id']} 却还在功法里"


def test_grade_history_matches_the_verdicts():
    """品阶史里带档号的每一阶，都是那份档裁决的品阶；只追加（test_fenjue 另核 0..jie 连续）。"""
    ds = dossiers()
    assert lh.check_history(gongfa(), ds) == []  # 每一行都指向一份裁决；过了试火划线的指向带试火记录的炼档
    # 后一半（拿试火记录的原件重算结局）不在 CI：原件留在跑试火的那台电脑上，不进仓库（异议 2，cz 2026-12-07
    # 取甲），由 cz 定阶时在本机跑（`scripts/lianhua.py jue/history --records <本机目录>`）。CI 只核炼档里记着原件
    # 的哈希、计划哈希前后对得上（check_history 已核），并且仓库里没有原件
    assert not (DOSSIERS / "records").exists(), "试火记录的原件不进仓库：留在本机，仓库只存哈希"
    for h in gongfa()["history"]:
        if "dossier" in h:
            d = ds.get(h["dossier"])
            assert d is not None and d["status"] == "adopted", f"第 {h['jie']} 阶记的炼档 {h['dossier']} 没有裁决"
            if h.get("manual"):  # 手工修订：装进了功法，但不加品阶
                assert d["verdict"].get("installed") == lh.MANUAL and "jie" not in d["verdict"]
            else:
                assert d["verdict"]["jie"] == h["jie"]


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.stem)
def test_dossiers_past_the_line_carry_the_prototype_gate(path: Path):
    """原形门按档号划线（03 §3.1）。划线之前的炼档（001）不追溯：原样通过，不带门的任何栏。
    划线及以后的炼档，一旦读数已出：带原形门的状态；裁决收下的，门不能是「未过」，门「未判」时最高合炼；
    验体记下的量具改动行数是 0。"""
    d = load(path)
    if not lh.gated(d):
        assert "yuanxing_gate" not in d and "parity" not in d, f"{path.name} 在划线之前，不追溯"
        return
    if d["status"] in ("readings_ready", "adopted", "rejected", "reverted"):
        gate = d.get("yuanxing_gate")
        assert isinstance(gate, dict) and gate.get("state") in lh.GATE, f"{path.name}：读数已出，要有原形门的状态"
        if (d.get("verdict") or {}).get("installed") == lh.MANUAL:  # 手工修订：不加品阶，门没过或没判的挂着记号
            assert gate["state"] == "passed" or d["verdict"].get("mark") == lh.GATE[gate["state"]]
        elif d["status"] in ("adopted", "reverted"):
            assert gate["state"] != "failed", "原形门未过的不收"
            assert gate["state"] == "passed" or d["verdict"]["outcome"] == "helian", "原形门未判：结局最高合炼"
    if d.get("yanti"):
        assert d["yanti"].get("measure_lines") == 0, f"{path.name}：一次炼化对量具的改动行数必须是 0"


def test_dossier_001_is_exempt_and_still_passes_as_it_is():
    d = dossiers()["001"]
    assert not lh.gated(d) and d["status"] == "adopted" and d["verdict"]["outcome"] == "huolian"
    assert lh.YUANXING_GATE_FROM is not None and d["dossier"] < lh.YUANXING_GATE_FROM <= "002"


def test_the_noise_floor_is_the_same_number_on_both_sides_of_the_fence():
    """判定函数与引擎之外的汇总各算一次噪声底（两边互不 import）：同一个不一致数，两边给的是同一个数。"""
    import sys

    sys.path.insert(0, str(ROOT))
    from liangju import huizong

    assert all(lh.noise_floor(n) == huizong.noise_floor(n) for n in range(0, 400))


def engine_gongfa():
    return json.loads(Path(shapes.engine_gongfa_path()).read_text(encoding="utf-8"))


def unref(r):
    return r.partition("@")[0]


def test_engine_gongfa_is_derived_from_the_main_one_and_archived():
    """分析实例的功法不是手写的：由主功法推出（solve 席位换成方案分析形态，工具面加它的三样），并已按摘要存档。
    主功法变了而没有重推（scripts/lianhua.py archive），这里就红。"""
    main = json.loads(Path(shapes.engine_gongfa_path()).with_name("gongfa.json").read_text(encoding="utf-8"))
    want = shapes.engine_variant(main)
    got = engine_gongfa()
    assert got == want
    dg = shapes.gongfa_digest(dict(got))
    assert dg in shapes.archived_digests()
    v = shapes.at(dg)
    assert v is not None and v.form("solve")["fire"] == shapes.ENGINE_FORM
    assert v.form("solve")["driver"] == "tunshi" and v.form("solve")["fixed_tools"] is True
    for seat in ("bootstrap", "reason", "explore", "verify"):  # 其余席位与主功法逐项相同
        assert v.form(seat) == shapes.View(shapes._validate(main)).form(seat)


def test_every_manifest_on_disk_is_accounted_for():
    """包里的每份清单要么在功法里，要么是谁的上一团火（lineage.from 里提到它），要么有一份炼档，不留孤儿。
    分析实例的功法（gongfa.engine.json，13 §2）也是包里提交的一套功法：它绑的火同样算“在功法里”。"""
    live = set(in_gongfa()) | {unref(r) for refs in engine_gongfa()["fires"].values() for r in refs}
    named = {x for fid in fire_ids() for x in fire(fid)["lineage"]["from"]}
    drafted = {
        f.get("id") for d in dossiers().values() for f in [d["fire"], *[m["fire"] for m in d.get("group") or []]]
    }
    # ↑ 入位时写下、还没定阶的草稿（含火组成员），或不收的
    orphans = [fid for fid in fire_ids() if fid not in live | named | drafted]
    assert orphans == [], f"这几份清单既不在功法里，也不是谁的上一团火，也没有炼档：{orphans}"


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.stem)
def test_engine_block_matches_the_dossier(path: Path):
    """方案分析导入的炼档（12 §2.4）：engine.artifacts 是 sha256，第二节就是 engine.essence 按 12 §2.2 渲染的八栏；
    火组成员都在这一份炼档里、记着本档档号。"""
    from paoding_fenjue.engine import handoff

    d = load(path)
    for m in d.get("group") or []:
        assert m["fire"]["lineage"].get("dossier") == d["dossier"], "火组成员要记本档档号"
        assert m.get("replaces") is None or m["replaces"] in m["fire"]["lineage"]["from"]
    e = d.get("engine")
    if not e:
        return
    assert all(re.fullmatch(r"[0-9a-f]{64}", v) for v in e["artifacts"].values())
    assert set(e["artifacts"]) == {"candidates", "essence", "placement", "report"}
    assert handoff.render_cuiyi(e["essence"], e.get("decided_by", "cz")) == d["cuiyi"], (
        "第二节要与 engine.essence 渲染的一致"
    )


def test_template_has_every_key_and_section():
    t = load(DOSSIERS / "TEMPLATE.json")
    assert set(KEYS) <= set(t)
    demo = lh.new("999", "demo", "演示", "2026-11-21", {"source": "s", "phenomenon": "p", "gap": "g", "is_fire": "是"})
    assert set(KEYS) <= set(demo), "命令开的档也要有全部必填键"
    text = (DOSSIERS / "TEMPLATE.md").read_text(encoding="utf-8")
    assert all(f"## {s}" in text for s in SECTIONS)
