"""分量账（焚决 22 第 4 节，量具）：确定性、各栏怎么数、归属与可散比例、存档里的旧版、门。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from paoding_eval import fenliang as fl

from paoding_adapter.contract import role_prompt, surface, tool_order, tool_schemas
from paoding_fenjue.contract import View, archived_digests, at, current

ROOT = Path(__file__).resolve().parents[2]
BASELINE = ROOT / "liangju" / "baseline" / "fenliang.json"


def _dump(x: Any) -> str:
    return json.dumps(x, ensure_ascii=False, sort_keys=True)


def test_the_same_gongfa_gives_the_same_bytes_twice():
    assert _dump(fl.ledger(current())) == _dump(fl.ledger(current()))


def test_every_model_form_is_counted_and_the_rest_are_listed_with_a_reason():
    gf = current()
    led = fl.ledger(gf)
    seats = {s for f in gf.active("H1") for s in f["params"].get("forms", {})}
    counted = {name.split("·")[0] for name in led["forms"]}
    assert counted | set(led["skipped"]) == seats
    assert not counted & set(led["skipped"])
    assert "solve·做完模型" in led["forms"]
    sub = isinstance(gf.form("solve")["continuous"].get("sub"), dict)  # 子任务那一形只在功法里还有子任务时数
    assert ("solve·子任务" in led["forms"]) == sub
    assert led["skipped"]["recall"] == "不是模型会话"


def test_the_columns_add_up_and_are_owned_by_the_fire_or_the_adapter():
    led = fl.ledger(current())
    for name, f in led["forms"].items():
        cols = f["cols"]
        assert f["fixed_chars"] == sum(c["chars"] for c in cols.values()), name
        assert cols["角色提示"]["owner"] == f["fire"] and cols["工具定义"]["owner"] == fl.ADAPTER
        if "复述" in cols:
            assert cols["复述"]["owner"] == f["fire"]
        assert ("子任务交代" in cols) == name.endswith(fl.SUB)
        mine = sum(c["chars"] for c in cols.values() if c["owner"] == f["fire"])
        assert f["dispersible_permille"] == mine * 1000 // f["fixed_chars"]
        for c in cols.values():
            assert c["bytes"] >= c["chars"] > 0
            assert c["cache"] in (fl.PREFIX, fl.FIRST)


def test_the_role_prompt_and_tools_are_what_the_session_gets():
    """角色提示与工具定义取的是会话运行器用的同一组函数：这里用它们重算一遍做完模型的那个形态。"""
    gf = current()
    f = fl.ledger(gf)["forms"]["solve·做完模型"]
    _, tools = surface(gf, "solve", task_env=True)
    assert f["tools"] == list(tools)
    assert f["cols"]["角色提示"]["chars"] == len(role_prompt("solve", gf=gf, continuous=True))
    rows = tool_schemas(tools, tool_order(gf), True)
    text = "\n".join(json.dumps(r, ensure_ascii=False, sort_keys=True, separators=(",", ":")) for r in rows)
    assert f["cols"]["工具定义"]["chars"] == len(text)


def test_the_conditional_segments_are_the_extra_prompt_and_tools():
    gf = current()
    f = fl.ledger(gf)["forms"]["explore"]
    base = role_prompt("explore", gf=gf)
    with_access = role_prompt("explore", access=True, gf=gf)
    grant = gf.params("H3", "h3.base")["grant_tool"]
    tool = json.dumps(
        tool_schemas((grant,), tool_order(gf), False)[0], ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    assert f["conditional"]["扩权"]["chars"] == len(with_access) - len(base) + len(tool)
    assert f["conditional"]["资料库"]["chars"] > 0
    assert f["conditional_chars"] == f["conditional"]["扩权"]["chars"] + f["conditional"]["资料库"]["chars"]


def test_one_more_character_in_a_prompt_shows_up_in_its_fire_and_trips_the_gate(monkeypatch):
    base = fl.ledger(current())
    real = View.asset

    def longer(self: View, r: str, name: str) -> bytes:
        out = real(self, r, name)
        return out + "字".encode() if r.startswith("h1.solo@") else out

    monkeypatch.setattr(View, "asset", longer)
    now = fl.ledger(current())
    for name, f in now["forms"].items():
        grew = f["cols"]["角色提示"]["chars"] - base["forms"][name]["cols"]["角色提示"]["chars"]
        assert grew == (1 if f["fire"].startswith("h1.solo@") else 0), name
    bad = fl.check(now, base)
    assert bad and all("solve" in b and "+1" in b for b in bad)
    assert fl.check(base, now) == []  # 少了不拦


def test_longer_tool_text_is_owned_by_the_adapter_and_lowers_what_a_rollback_can_undo(monkeypatch):
    base = fl.ledger(current())
    real = fl.tool_schemas

    def wordier(*a: Any, **k: Any) -> list[dict[str, Any]]:
        return [{**r, "description": r["description"] + "。"} for r in real(*a, **k)]

    monkeypatch.setattr(fl, "tool_schemas", wordier)
    now = fl.ledger(current())
    for name, f in now["forms"].items():
        assert f["cols"]["工具定义"]["chars"] == base["forms"][name]["cols"]["工具定义"]["chars"] + len(f["tools"])
        assert f["dispersible_permille"] <= base["forms"][name]["dispersible_permille"]
    assert fl.check(now, base)


def test_a_new_form_and_a_different_counting_rule_are_reported():
    base = fl.ledger(current())
    fewer = {**base, "forms": {k: v for k, v in base["forms"].items() if k != "verify"}}
    assert any("多了一个形态 verify" in b for b in fl.check(base, fewer))
    assert fl.check(base, {**base, "rule": "0"})[0].startswith("数法版本不同")


@pytest.mark.parametrize("dg", archived_digests())
def test_every_archived_gongfa_can_be_counted(dg):
    gf = at(dg)
    assert gf is not None
    led = fl.ledger(gf)
    assert led["gongfa"]["digest"] == dg
    for f in led["forms"].values():
        assert f["fixed_chars"] > 0


def test_the_current_gongfa_from_the_archive_counts_the_same():
    gf = current()
    assert _dump(fl.ledger(at(gf.digest))) == _dump(fl.ledger(gf))


def test_the_command_line_checks_writes_and_prints(tmp_path):
    lines: list[str] = []
    assert fl.main(["--check", str(BASELINE)], lines.append) == 0  # CI 那一步：此刻的功法不比初值重
    assert lines == ["分量不比初值多。"]

    out = tmp_path / "f.json"
    out.write_text(json.dumps({"why": "留着"}), encoding="utf-8")
    assert fl.main(["--write", str(out)], lines.append) == 0
    doc = json.loads(out.read_text(encoding="utf-8"))
    assert doc["why"] == "留着" and doc["forms"] == fl.ledger(current())["forms"]  # 重写不丢理由

    light = json.loads(out.read_text(encoding="utf-8"))
    light["forms"]["verify"]["fixed_chars"] -= 1
    out.write_text(json.dumps(light), encoding="utf-8")
    lines.clear()
    assert fl.main(["--check", str(out)], lines.append) == 1
    assert "verify 的固定部分" in lines[0] and "抬初值" in lines[-1]

    lines.clear()
    assert fl.main([], lines.append) == 0 and "solve·做完模型" in lines[0]
    lines.clear()
    assert fl.main(["--json"], lines.append) == 0 and json.loads(lines[0])["rule"] == fl.RULE


def test_an_unknown_digest_is_refused():
    with pytest.raises(SystemExit, match="没有摘要"):
        fl.main(["--gongfa", "0" * 64], print)


def test_the_baseline_says_why():
    doc = json.loads(BASELINE.read_text(encoding="utf-8"))
    assert doc["rule"] == fl.RULE and doc["why"] and "〔" not in doc["why"]
