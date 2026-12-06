"""做完模型的题起在部署登记的镜像上（17 §6.3；变更表 006 第十七节）。

部署给出 {base, baseline_ref}（baseline_ref 带开题这一刻的镜像摘要）时，会进开放道、做完模型的题开在它上面，
出处账多一行；别的题、没有给的部署，与这一份之前逐字相同。
"""

from __future__ import annotations

import dataclasses

import pytest

from paoding_qicao.contract import Intake, Settings, extract, parse_draft, placeholder_priors, render_card, vet

INTAKE = Intake.load()
PRIORS = placeholder_priors()
DOC = {"settings": {"grants": {"runtime": True}, "lanes": {"open": True, "exec_model": "continuous"}}}
DIGEST = "sha256:" + "ab" * 32
FULL = {"base": "full", "baseline_ref": f"full@{DIGEST}"}
ON = dataclasses.replace(Settings.from_doc(DOC), continuous_env=FULL)
TEXT = "把 notes 目录里的日志按时间排好，写一份说明。"


def opened(settings, text=TEXT):
    e = extract(text, INTAKE.labels)
    return vet(e, None, None, INTAKE, settings, PRIORS)


def test_a_run_to_completion_task_opens_on_the_registered_image_and_says_where_it_came_from():
    v = opened(ON)
    assert v.lane == "open" and v.input["env"] == FULL
    (row,) = [r for r in v.derivation if r["field"] == "env"]
    assert row == {
        "field": "env",
        "value": f"full@{DIGEST}",
        "source": "table",
        "note": "做完模型的题：部署登记的镜像，摘要取开题这一刻的",
    }
    assert f"full@{DIGEST}" in render_card(v)


@pytest.mark.parametrize("change", [{"continuous_env": None}, {"exec_model": None}])
def test_without_the_image_or_on_a_shifts_task_the_output_is_what_it_was(change):
    """部署没给镜像（没登记、没建、撤回到 basic）或题是班次模型：与这一份之前逐字相同。"""
    off = dataclasses.replace(ON, **change)
    before = dataclasses.replace(off, continuous_env=None)  # 这一份之前的设置形状
    a, b = opened(off), opened(before)
    assert a.public() == b.public()
    assert a.input["env"] == {"base": "basic", "baseline_ref": "basic@1"}
    assert all(r["field"] != "env" for r in a.derivation)


def test_judged_tasks_stay_on_the_template_image():
    """有判据的题不进开放道，不是做完模型：照旧开在模板缺省上。"""
    text = "跑 make test，全过就算完成。答案：OK-1234"
    e = extract(text, INTAKE.labels)
    dd = {"title": "跑测试", "goal_sentence": [e.of("sentence")[0].id], "check": {"form": "answer"}}
    v = vet(e, None, parse_draft(dd, e, "cheap"), INTAKE, ON, PRIORS)
    assert v.lane != "open" and v.input["env"] == {"base": "basic", "baseline_ref": "basic@1"}
    assert all(r["field"] != "env" for r in v.derivation)


def test_the_settings_document_never_carries_the_image():
    """镜像是部署事实，不从设置文档里读：设置里写了也不作数。"""
    doc = {"settings": {**DOC["settings"], "continuous_env": FULL, "env": FULL}}
    assert Settings.from_doc(doc).continuous_env is None
