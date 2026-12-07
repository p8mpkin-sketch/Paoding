"""汇总：过线三条、成对比较与噪声底、按轴分层、不带出任何内容。"""

import argparse
import json

import pytest
from lj_rig import ARMS, CANARY, Fake, attempt, by_marks, by_words, make_batch, simple

from liangju import huizong, mangpan, pici
from liangju.common import Refused, read_json, write_json


@pytest.mark.parametrize(("d", "m"), [(0, 1), (1, 2), (2, 3), (4, 4), (9, 6), (16, 8), (17, 9)])
def test_noise_floor(d, m):
    assert huizong.noise_floor(d) == m


def judged(tmp_path, monkeypatch, atts, fake=None, **batch):
    monkeypatch.setenv("LIANGJU_TEST_KEY", "k")
    bdir, qpath, jpath = make_batch(tmp_path, atts, **batch)
    a = argparse.Namespace(batch=str(bdir), questions=str(qpath), judge=str(jpath), selfcheck=None, jobs=1)
    assert mangpan.run_judge(a, fake or simple()) == 0
    return bdir, qpath


GOOD, HALF, WRONG = "1: 甲 SENTINEL_ANSWER\n2: 乙", "1: 甲\n2: 只说了一半", "1: 甲\n2: 这条是错的"


def test_pass_needs_all_three_and_pairs_are_counted_per_attempt(tmp_path, monkeypatch):
    atts = [
        attempt("B", "q1", 1, GOOD),
        attempt("B2", "q1", 1, GOOD),  # 两边都过
        attempt("B", "q1", 2, GOOD),
        attempt("B2", "q1", 2, HALF),  # 只有前者过（后者没答到）
        attempt("B", "q2", 1, WRONG),
        attempt("B2", "q2", 1, GOOD),  # 只有后者过（前者不属实）
        attempt("B", "q2", 2, GOOD, cost_usd_milli=101),
        attempt("B2", "q2", 2, GOOD),  # 只有后者过（前者超出上限）
        attempt("B", "q3", 1, None, status="watchdog"),
        attempt("B2", "q3", 1, GOOD, status="over_budget"),  # 都没过
        attempt("B", "q3", 2, GOOD),  # 没有配上对的不进成对比较
    ]
    atts[0].own["engine_items"] = [{"text": "甲 SENTINEL_ANSWER", "verdict": "supported"}]
    atts[4].own["engine_items"] = [
        {"text": "这条是错的", "verdict": "supported"},
        {"text": "甲", "verdict": "unverified"},
    ]
    atts[2].own["timeline_stop"] = True
    bdir, qpath = judged(tmp_path, monkeypatch, atts)
    doc = huizong.build(bdir, qpath)
    pair = doc["成对比较"]["本火对同火对照"]
    assert pair == {
        "两边都过": 1,
        "只有前者过": 1,
        "只有后者过": 2,
        "两边都没过": 1,
        "配上对的题次数": 5,
        "不一致数 d": 3,
        "噪声底 m": 4,
    }
    b = next(x for x in doc["每条臂一组"] if x["臂"] == "B")
    assert b["题次数"] == 6 and b["过线的题次数"] == 3 and b["每次都过线的题数"] == 1
    assert b["三条各自满足的题次数"] == {"答到": 5, "属实": 4, "在预算内完成": 4}
    assert b["子问计数"]["答到"] == 10 and b["抽样核对"] == {"抽了": 10, "成立": 9, "被原文否定": 1, "找不到依据": 0}
    assert (
        b["没完成的题次数"]["看门狗超时"] == 1
        and b["花费（毫美元，折算：同一张价表，一律按高峰价，用来比与判过线）"]["每题次最大值"] == 101
    )
    own = b["只报告、不进门"]
    assert own["因时间线停下的题次数"] == 1 and own["引擎标为已核对而被盲判抽样否定（否定数/抽到数）"] == "1/2"
    b2 = next(x for x in doc["每条臂一组"] if x["臂"] == "B2")
    assert b2["没完成的题次数"]["超出预算"] == 1 and b2["过线的题次数"] == 3
    assert doc["发现与类别"]["发现记录数"] == {
        "部分答到": 1,
        "没答到": 0,
        "被原文否定": 1,
        "找不到依据": 0,
        "没完成或超出预算": 3,
        "合计": 5,
    }
    assert doc["完整性"]["运行期间代码与配置是否改动过"] == "否"
    assert all(r["运行记录里读回的模型标识与登记一致"] for r in doc["逐臂登记"]["各臂"])


# 引擎这条臂交给盲判的文本的样子（`tici.answer_only` 排出来的）：一条一行，结论的原文加出处，没有核对标注。
ENGINE_TEXT = (
    "- 重试上限写死为三次（出处：relay/retry.py:10-12（send））\n"
    "- 批量合并：这条是错的，发送前并不合并（出处：relay/batch.py:5-9）\n"
    "- 退避间隔按次数翻倍（出处：relay/retry.py:20）\n"
)
ENGINE_ITEMS = [
    {"text": "重试上限写死为三次", "verdict": "supported"},
    {"text": "这条是错的，发送前并不合并", "verdict": "supported"},
    {"text": "退避间隔按次数翻倍", "verdict": "partial"},
]


@pytest.mark.parametrize("whole_line", [True, False])
def test_engine_marked_and_negated_is_still_matched_on_the_answer_only_text(tmp_path, monkeypatch, whole_line):
    """引擎的结论文字对得上盲判抽到的片段：整理摘的是整行（带出处）还是只摘结论那几个字，都对得上。

    三条里引擎标为已核对的两条都被抽到，其中一条被原文否定：1/2。标为推断的那条不算在内。"""

    def tidy(p):
        rows = [ln[2:] for ln in p["回答原文"].splitlines() if ln.startswith("- ")]
        quotes = rows if whole_line else [r.split("（出处")[0].split("：")[-1] for r in rows]
        return {
            "subquestions": [
                {"n": 1, "claims": [{"quote": q, "cite": ""} for q in quotes[:2]]},
                {"n": 2, "claims": [{"quote": q, "cite": ""} for q in quotes[2:]]},
            ]
        }

    a = attempt("B", "q1", 1, ENGINE_TEXT)
    a.own["engine_items"] = ENGINE_ITEMS
    bdir, qpath = judged(tmp_path, monkeypatch, [a, attempt("B2", "q1", 1, GOOD)], fake=Fake(tidy, by_marks, by_words))
    b = next(x for x in huizong.build(bdir, qpath)["每条臂一组"] if x["臂"] == "B")
    assert b["抽样核对"] == {"抽了": 3, "成立": 2, "被原文否定": 1, "找不到依据": 0}
    assert b["只报告、不进门"]["引擎标为已核对而被盲判抽样否定（否定数/抽到数）"] == "1/2"


def test_prompt_version_comes_from_the_records_not_from_the_disk(tmp_path, monkeypatch):
    """「盲判三段的版本」取自判的记录与自检记录。判完之后提示词改了，汇总里还是判的时候的那个；两处对不上照实写。"""
    bdir, qpath = judged(tmp_path, monkeypatch, [attempt("B", "q1", 1, GOOD), attempt("B2", "q1", 1, GOOD)])
    recorded = mangpan.prompts_digest()
    monkeypatch.setattr(mangpan, "prompts_digest", lambda: "汇总这一刻磁盘上的另一版")
    assert huizong.build(bdir, qpath)["批次头"]["盲判三段的版本"] == recorded

    sc = read_json(bdir / "selfcheck.json")
    write_json(bdir / "selfcheck.json", {**sc, "prompts": "自检时的另一版"})
    got = huizong.build(bdir, qpath)["批次头"]["盲判三段的版本"]
    assert got == f"不一致（判的记录：{recorded}；自检记录：自检时的另一版）"

    write_json(bdir / "selfcheck.json", sc)
    f = sorted((bdir / "verdicts").glob("*.json"))[0]
    write_json(f, {**read_json(f), "prompts": "另一次判的"})
    assert huizong.build(bdir, qpath)["批次头"]["盲判三段的版本"].startswith("不一致（判的记录：")

    (bdir / "selfcheck.json").unlink()
    write_json(f, {**read_json(f), "prompts": recorded})
    assert huizong.build(bdir, qpath)["批次头"]["盲判三段的版本"] == f"{recorded}（没有自检记录）"


def test_plan_cap_overrides_the_runs_own_cap_and_changes_are_reported(tmp_path, monkeypatch):
    atts = [attempt("B", "q1", 1, GOOD, models_seen=["别的模型"]), attempt("B2", "q1", 1, GOOD, gongfa="另一版")]
    caps = {"per_question_usd_milli": 40, "total_usd_milli": None}
    end = {"commit": "c2", "dirty": False, "config_digest": "d1"}
    bdir, qpath = judged(tmp_path, monkeypatch, atts, caps=caps, end=end)
    doc = huizong.build(bdir, qpath)
    assert doc["批次头"]["每题上限的来源"] == "试火计划"
    assert [x["过线的题次数"] for x in doc["每条臂一组"]] == [0, 0]  # 花费 50 超过计划里的 40
    assert doc["完整性"]["运行期间代码与配置是否改动过"].startswith("是")
    assert doc["完整性"]["各题次的功法摘要是否一致"] is False
    assert [r["运行记录里读回的模型标识与登记一致"] for r in doc["逐臂登记"]["各臂"]] == [False, True]


def test_axes_merge_small_cells(tmp_path, monkeypatch):
    qs = [
        {
            "id": f"q{i}",
            "text": "t",
            "subquestions": ["a", "b"],
            "snapshot": str(CANARY / "snapshot"),
            "axes": {"language": "python" if i <= 3 else "go"},
        }
        for i in range(1, 5)
    ]
    monkeypatch.setenv("LIANGJU_TEST_KEY", "k")
    atts = [attempt("B", f"q{i}", 1, GOOD if i != 4 else HALF) for i in range(1, 5)]
    bdir, qpath, jpath = make_batch(tmp_path, atts, questions=qs)
    a = argparse.Namespace(batch=str(bdir), questions=str(qpath), judge=str(jpath), selfcheck=None, jobs=1)
    mangpan.run_judge(a, simple())
    axes = huizong.build(bdir, qpath)["按轴分层（过线题次/题次）"]
    assert axes["语言"]["B"] == {"python": "3/3", "其他": "0/1"}  # 只有一道 go 题：并进「其他」
    assert axes["问法"]["B"] == {"未标": "3/4"}


def test_summary_carries_no_content(tmp_path, monkeypatch):
    """题面、子问、回答原文、路径、发现记录里的自由文字与证据指针，都不进汇总。"""
    atts = [attempt("B", "q1", 1, GOOD), attempt("B2", "q1", 1, WRONG), attempt("B", "q2", 1, HALF)]
    bdir, qpath = judged(tmp_path, monkeypatch, atts)
    assert huizong.main(["--batch", str(bdir), "--questions", str(qpath)]) == 0
    for name in ("summary.json", "summary.md"):
        text = (bdir / name).read_text(encoding="utf-8")
        for banned in (
            "SENTINEL",
            "题面1",
            "子问甲",
            "relay/",
            "config.py",
            "把缺省值说成",
            "只说了一半",
            str(tmp_path),
        ):
            assert banned not in text, (name, banned)
    md = (bdir / "summary.md").read_text(encoding="utf-8")
    assert "## 批次头" in md and "## 成对比较" in md and "盲判三段的版本" in md


def test_stops_are_counted_and_failed_ones_are_named_without_the_raw_words(tmp_path, monkeypatch):
    """到时限去停的、中止时去停的各几个；停失败的报题次、实例、题号与哪一种，实例回的原话不进汇总。"""
    atts = [attempt("B", "q1", 1, GOOD), attempt("B2", "q1", 1, None, status="watchdog")]
    bdir, qpath = judged(tmp_path, monkeypatch, atts)
    assert huizong.build(bdir, qpath)["量具自检"]["到时限去停的题次数"] == 0  # 没有 stops.json 的旧批次照常
    row = {"arm": "B2", "question": "q1", "rep": 1, "instance": "http://127.0.0.1:8200", "late_delivery": False}
    write_json(
        bdir / "stops.json",
        [
            {**row, "key": "B/q1/2", "pid": "t-a", "why": "watchdog", "result": "stopped", "failure": None},
            {**row, "key": "B2/q1/1", "pid": "t-b", "why": "watchdog", "result": "failed", "failure": "refused"}
            | {"detail": "关题被拒：SENTINEL 原话"},
            {**row, "key": "B2/q1/2", "pid": "t-c", "why": "total-cap", "result": "stopped", "failure": None},
            # 被拒、等到实例的墙钟关了题：算停住，另数一行
            {**row, "key": "B/q1/1", "pid": "t-d", "why": "watchdog", "result": "stopped", "failure": None}
            | {"refused": "SENTINEL 被拒的原话"},
            # 中止时停失败、接着跑之前核到它已经停了：最后一次核的是停住，不再算停失败
            {**row, "key": "B2/q2/1", "pid": "t-e", "why": "interrupt", "result": "failed", "failure": "refused"},
            {**row, "key": "B2/q2/1", "pid": "t-e", "why": "recheck", "result": "not_needed", "failure": None},
            # 被拒、随后交付、在实例上等人：停住了，不算停失败，要人去关
            {**row, "key": "B/q2/1", "pid": "t-f", "why": "watchdog", "result": "stopped", "failure": None}
            | {"ended": "delivered_waiting"},
        ],
    )
    check = huizong.build(bdir, qpath)["量具自检"]
    assert check["到时限去停的题次数"] == 4 and check["试火中止时去停的在途题次数"] == 2
    (waiting,) = next(v for k, v in check.items() if k.startswith("交付后在实例上等人的题"))
    assert waiting == "B/q2/1（实例 http://127.0.0.1:8200，题号 t-f）"
    assert check["到时限、试火台没关掉、由实例的墙钟关掉的题次数"] == 1
    (failed,) = next(v for k, v in check.items() if k.startswith("停失败的题次"))
    assert failed == "B2/q1/1（实例 http://127.0.0.1:8200，题号 t-b）：关题被拒"
    assert [s["pid"] for s in huizong.still_failed(read_json(bdir / "stops.json"))] == ["t-b"]
    assert huizong.main(["--batch", str(bdir), "--questions", str(qpath)]) == 0
    assert "SENTINEL" not in (bdir / "summary.md").read_text(encoding="utf-8")


def test_unregistered_arm_and_empty_batch_are_refused(tmp_path, monkeypatch):
    bdir, qpath = judged(tmp_path, monkeypatch, [attempt("B", "q1", 1, GOOD)])
    write_json(bdir / "batch.json", {**read_json(bdir / "batch.json"), "arms": {"B2": ARMS["B2"]}})
    with pytest.raises(Refused):
        huizong.build(bdir, qpath)
    assert huizong.main(["--batch", str(tmp_path / "空的"), "--questions", str(qpath)]) == 2


def test_batch_header_registration(tmp_path):
    arms = tmp_path / "arms.json"
    cfg = tmp_path / "cfg.yaml"
    cfg.write_text("x: 1\n")
    base = [
        "start",
        "--batch",
        str(tmp_path / "b"),
        "--id",
        "S0-1",
        "--purpose",
        "起点轮",
        "--arms",
        str(arms),
        "--config",
        str(cfg),
        "--set-code",
        "SET-A",
        "--set-source",
        "手出",
    ]
    write_json(arms, {"B": {**ARMS["B"], "model": ""}})
    assert pici.main(base) == 2 and not (tmp_path / "b" / "batch.json").exists()  # 模型栏空着：不登记
    write_json(arms, ARMS)
    assert pici.main(base) == 0 and pici.main(base) == 2  # 一个批次只登记一次
    doc = read_json(tmp_path / "b" / "batch.json")
    assert doc["parallel"] == 4 and doc["runs_per_question"] == 2 and doc["end"] is None
    assert len(doc["start"]["commit"]) == 40 and doc["yuanxing_gate"].startswith("未判")
    assert pici.main(["end", "--batch", str(tmp_path / "b"), "--config", str(cfg)]) == 0
    assert read_json(tmp_path / "b" / "batch.json")["end"]["config_digest"] == doc["start"]["config_digest"]


# ---------------------------------------------------------------- 读账（K2b-2）


def _ledger(entries, total=None):
    return {"v": 1, "total_usd_milli": total, "entries": entries}


def _entry(key, kind, cost, floor=False):
    arm = key.split("/")[0]
    return {"key": key, "arm": arm, "pid": f"p-{key}-{kind}", "kind": kind, "cost_usd_milli": cost, "floor": floor}


def test_the_trial_ledger_is_printed_and_the_third_condition_reads_from_it(tmp_path, monkeypatch):
    """汇总的「试火的账」照账打印：收下的、作废重跑的、中止时停掉的分开；复用来的题次不在这一批的账上。
    过线第三条的数就是账上收下它的那一笔。"""
    atts = [attempt("B", "q1", 1, GOOD), attempt("B2", "q1", 1, GOOD, cost_usd_milli=30)]
    bdir, qpath = judged(tmp_path, monkeypatch, atts)
    assert huizong.build(bdir, qpath)["试火的账"].startswith("这一批没有试火的账")  # 旧批次照常出汇总
    write_json(
        bdir / "ledger.json",
        _ledger(
            [
                _entry("B/q1/1", "voided", 12),
                _entry("B/q1/1", "kept", 50),
                _entry("B/q1/2", "halted", 9, floor=True),
            ],
            total=200,
        ),
    )
    view = huizong.build(bdir, qpath)["试火的账"]
    assert view["总上限（毫美元）"] == 200 and view["超过了总上限"] is False
    assert view["这一批花掉的（毫美元，折算：一律高峰价）"] == {
        "合计": 71,
        "收下的题次": 50,
        "读回的模型不符、作废重跑的那一次": 12,
        "试火中止时停掉的在途题次": 9,
    }
    assert view["只是下限的笔数（停失败，或者没读到花费）"] == 1
    assert view["不在这一批账上的题次数（复用来的，花在来源批次）"] == 1  # B2 的那个题次


def test_an_attempt_whose_cost_disagrees_with_the_ledger_is_refused(tmp_path, monkeypatch):
    """题次记录与试火的账对不上：不挑一个用，汇总与试火记录都拒。"""
    bdir, qpath = judged(tmp_path, monkeypatch, [attempt("B", "q1", 1, GOOD), attempt("B2", "q1", 1, GOOD)])
    write_json(bdir / "ledger.json", _ledger([_entry("B/q1/1", "kept", 49), _entry("B2/q1/1", "kept", 50)]))
    with pytest.raises(Refused, match="题次 B/q1/1 的花费，题次记录里是 50、试火的账上是 49"):
        huizong.build(bdir, qpath)
    assert huizong.main(["--batch", str(bdir), "--questions", str(qpath)]) == 2


def test_the_engine_ledger_is_reported_but_not_gated(tmp_path, monkeypatch):
    """引擎内的预算账（K2b-1）的读数只进「只报告、不进门」：开没开、账说停的、估低了的、上限与判过线用的不同的、
    账上已花与折算花费之差。账上说没超也不改过线第三条：那一条只看折算花费与计划的每题上限。"""

    def led(on=True, cap=100, spent=60, refused=0, under=0):
        return {"on": on, "cap": cap, "spent": spent, "refused": refused, "under_estimated": under}

    atts = [
        attempt("B", "q1", 1, GOOD, cost_usd_milli=101),  # 折算超了上限：账上记着 99 也不算在预算内
        attempt("B", "q1", 2, GOOD),
        attempt("B", "q2", 1, GOOD),
        attempt("B2", "q1", 1, GOOD),
    ]
    atts[0].own["ledger"] = led(spent=99, refused=2)
    atts[1].own["ledger"] = led(on=False, spent=58)
    atts[2].own["ledger"] = led(cap=40, spent=56, under=3)
    bdir, qpath = judged(tmp_path, monkeypatch, atts)
    doc = huizong.build(bdir, qpath)
    b = next(x for x in doc["每条臂一组"] if x["臂"] == "B")
    assert b["三条各自满足的题次数"]["在预算内完成"] == 2
    got = b["只报告、不进门"]["引擎自己的预算账（K2b-1）"]
    assert got == {
        "有这本账的题次数": 3,
        "账开着的题次数": 2,
        "回退到三条线的题次数（analysis.budget_lines）": 1,
        "账说停、进了收尾的题次数": 1,
        "估低了的调用次数（输入按字节估的上界被超过；应当是 0）": 3,
        "账的上限与判过线用的每题上限不同的题次数": 1,
        "账上已花减折算花费（毫美元，每题次的中位数；账不打缓存的折扣，多半是正数）": 6,
    }
    b2 = next(x for x in doc["每条臂一组"] if x["臂"] == "B2")
    assert b2["只报告、不进门"]["引擎自己的预算账（K2b-1）"].startswith("导出里没有")
