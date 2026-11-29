"""归类器：登记簿、固定版本的一次判断、换题重现集上的四项、金丝雀、整批与汇总。"""

import argparse
import itertools
import json
import re
import threading

import pytest
from lj_rig import JUDGE, attempt, make_batch, simple

from liangju import guilei, huizong, mangpan, tici
from liangju.common import Refused, read_json, read_jsonl, write_json
from liangju.model import Ledger, ModelError, Turn

SET = guilei.test_set()
GROUP = {guilei.tidy(s): f"g{g['id']}" for g in SET["groups"] for s in g["sentences"]}
BASE = sorted(GROUP, key=lambda t: guilei.sha(t.encode()))  # 测试用的那个处理顺序
GROUP |= {SET["canary"]["seed"]: "c-seed", SET["canary"]["paraphrase"]: "c-seed", SET["canary"]["novel"]: "c-novel"}


def pair(user: str) -> tuple[str, str]:
    """从送给模型的文字里读回那一对。"""
    first, second = user.split("【甲】\n")[1].split("\n\n【乙】\n")
    return first, second.split("\n\n（上一次的输出不合要求")[0]


@pytest.fixture(autouse=True)
def one_at_a_time(monkeypatch):
    """假模型有的记着调用的先后：测试里一路一路地问，不并行；重试之间不等。"""
    monkeypatch.setattr(guilei, "WORKERS", 1)
    monkeypatch.setattr(guilei, "PAUSE", 0.0)


class Oracle:
    """懂机制的假模型：两句话的机制（`key`）相同就是同一个问题。

    它另外记着一遍从哪里开始：一遍里每一对只问一次，所以又见到问过的一对，就是新的一遍开始了。"""

    def __init__(self, key=None) -> None:
        self.key = key or (lambda t: GROUP.get(t, t))
        self.calls: list[str] = []
        self.passes = 0
        self.asked: set[str] = set()
        self.first: list[str] = []  # 每一遍的第一问
        self.arrived: dict[str, int] = {}  # 这一遍里每句话第几个露面

    def answer(self, a: str, b: str) -> bool:
        return bool(self.key(a) == self.key(b))

    def chat(self, system, messages, tools=None):
        assert system == guilei.prompt()
        user = messages[0]["text"]
        if user in self.asked or not self.calls:
            self.passes += 1
            self.asked, self.arrived = set(), {}
            self.first.append(user)
        self.asked.add(user)
        self.calls.append(user)
        a, b = pair(user)
        for t in (a, b):
            self.arrived.setdefault(t, len(self.arrived))
        said = {"fix_a": "甲要修的", "fix_b": "乙要修的", "same": self.answer(a, b)}
        return Turn(json.dumps(said, ensure_ascii=False), [], {"input": 9, "cached_input": 0, "output": 1}, "m")


class Splitter(Oracle):  # 什么都不是同一个问题
    def answer(self, a, b):
        return False


class Lumper(Oracle):  # 什么都是同一个问题
    def answer(self, a, b):
        return True


class BaseOnly(Oracle):
    """测试用的那个顺序上全对，换一个顺序就把同机制的句子拆开（只认哈希是偶数的那一半）。"""

    def answer(self, a, b):
        base = self.first[-1] == self.first[0]  # 这一遍的第一问与头一遍的相同：是测试用的那个顺序
        even = all(int(guilei.sha(t.encode())[:2], 16) % 2 == 0 for t in (a, b))
        return super().answer(a, b) and (base or even)


class BaseOnlyMerges(Oracle):
    """测试用的那个顺序上全对，换一个顺序就把不同机制的句子并起来（哈希是偶数的那一半彼此都算同一个问题）。"""

    def answer(self, a, b):
        base = self.first[-1] == self.first[0]
        even = all(int(guilei.sha(t.encode())[:2], 16) % 2 == 0 for t in (a, b))
        return super().answer(a, b) or (not base and even)


class Moody(Oracle):  # 同样的输入，两遍答得不一样：第一遍照机制答，之后隔一问拆一问
    def answer(self, a, b):
        return super().answer(a, b) and (self.passes == 1 or len(self.calls) % 2 == 0)


def cfg():
    return guilei.JudgeModel.load({**JUDGE})


# ---------------------------------------------------------------- 登记簿与一次判断


def test_the_registry_keeps_a_number_a_first_sentence_and_at_most_three_examples():
    reg = guilei.new_registry(cfg())
    one = [guilei.tidy(s) for s in SET["groups"][0]["sentences"]]
    more = [*one, "同一个机制的第四种说法", "第五种说法", "第六种说法"]
    key = lambda t: "同" if t in more else t  # noqa: E731
    fake = Oracle(key)
    got = [guilei.assign(reg, t, fake, Ledger(None)) for t in more]
    assert got == [(1, True), *[(1, False)] * 5]
    assert reg["classes"] == [{"id": 1, "rep": one[0], "examples": more[1:4]}]  # 没有名字；例句至多三条
    spare = len(guilei.run_templates())  # 还没开出来的运行状态类别也各比一次
    assert len(fake.calls) == 6 * spare + 1 + 2 + 3 + 4 + 4  # 与代表句和已有的例句逐条判
    n = len(fake.calls)
    assert guilei.assign(reg, one[0], fake, Ledger(None)) == (1, False) and len(fake.calls) == n  # 逐字相同：不再问
    assert guilei.assign(reg, "另一个机制", fake, Ledger(None)) == (2, True)
    assert len(fake.calls) == n + 4 + spare  # 与已有类别的代表句、三条例句各判一次
    assert guilei._ordered("另一个机制", one[0]) in [pair(c) for c in fake.calls[n:]]
    assert not any("第五种说法" in c and "第六种说法" in c for c in fake.calls)  # 不在例句里的两句没有互相判过
    assert not any("第五种说法" in c and "另一个机制" in c for c in fake.calls)  # 送去比的只有代表句与例句


def test_a_pair_is_asked_the_same_way_whichever_came_first_and_only_once():
    """同一对无论谁先到，送去的文字逐字相同；判过的对记在登记簿里，不问第二遍。"""
    a, b = "先到的一句", "后到的一句"
    fake = Oracle(lambda t: "同")
    one, two = {"pairs": {}}, {"pairs": {}}
    assert (
        guilei.verdicts(one, a, [b], fake, Ledger(None)) == guilei.verdicts(two, b, [a], fake, Ledger(None)) == [True]
    )
    assert fake.calls[0] == fake.calls[1] and one["pairs"] == two["pairs"] == {guilei.pair_key(b, a): True}
    assert guilei.verdicts(one, b, [a, b, a], fake, Ledger(None)) == [True] * 3 and len(fake.calls) == 2  # 记着，不再问
    assert "【甲】" in fake.calls[0] and "登记簿" not in fake.calls[0]  # 送去的只有这两句话


def test_the_answer_is_only_same_or_not_and_anything_else_is_retried_once_then_left_undecided():
    class Scripted:
        def __init__(self, *replies):
            self.replies = list(replies)
            self.users = []

        def chat(self, system, messages, tools=None):
            self.users.append(messages[0]["text"])
            r = self.replies.pop(0)
            if isinstance(r, Exception):
                raise r
            text, stop = r if isinstance(r, tuple) else (r, "stop")
            return Turn(text, [], {"input": 1, "cached_input": 0, "output": 1}, "m", stop)

    def ask(*replies, reg=None):
        fake, ledger = Scripted(*replies), Ledger(None)
        return guilei.verdicts({"pairs": {}} if reg is None else reg, "甲句", ["乙句"], fake, ledger)[0], fake, ledger

    assert ask('{"fix_a": "一", "fix_b": "二", "same": false}')[0] is False
    assert ask('好的：{"fix_a": "一", "fix_b": "一", "same": true}')[0] is True
    got, retry, ledger = ask('{"same": "是"}', '{"same": true}')  # same 只取 true 或 false
    assert got is True and "上一次的输出不合要求" in retry.users[1] and len(ledger.rows) == 2  # 两次调用都记流水
    assert [(r["attempt"], r.get("invalid")) for r in ledger.rows] == [(1, "same_not_bool"), (2, None)]
    assert "上一次的输出不合要求：是。只输出一个 JSON 对象" in retry.users[1]  # 重问时附的那句话照旧
    # 两次都不合规：这一对「没判成」，不抛错；记下两次各是哪一种，当作不是同一个问题，这本登记簿里不再问
    key = guilei.pair_key("甲句", "乙句")
    for bad, kinds in (
        (('{"same": 1}', "不知道"), ["same_not_bool", "no_object"]),
        (('{"相同": true}', '{"same": "合并"}'), ["bad_shape", "same_not_bool"]),
    ):
        reg = {"pairs": {}}
        got, fake, ledger = ask(*bad, reg=reg)
        assert got is False and reg == {"pairs": {}, "undecided": {key: kinds}} and len(ledger.rows) == 2
        assert ask(reg=reg)[0] is False  # 一次也不再问：脚本是空的，问了就会出错
    # 端点调不通：一对再试 RETRIES 次，还不通才算没做成
    assert ask(ModelError("断了"), ModelError("又断了"), '{"same": false}')[0] is False
    with pytest.raises(guilei.ClassifyFailed, match=key[:20]):
        ask(*[ModelError("断了")] * (guilei.RETRIES + 1))
    # 端点的客户端自己已经重试到头的（final），这里不再重试一轮
    done = ModelError("断了", network=True, tries=4, final=True)
    with pytest.raises(guilei.ClassifyFailed):
        ask(done, '{"same": false}')


def test_a_noncompliant_output_is_recorded_by_kind_and_can_be_looked_up_afterwards(tmp_path):
    def turn(text, stop="stop"):
        return Turn(text, [], {"input": 1, "cached_input": 0, "output": 1}, "m", stop)

    kinds = {
        "好的，我来判断。": "no_object",
        "[true]": "no_object",
        '{"same": tru': "no_object",  # 没有收尾的对象
        '{"fix_a": "一" "same": true}': "bad_shape",
        '{"相同": true}': "bad_shape",
        '{"same": "true"}': "same_not_bool",
        '{"same": null}': "same_not_bool",
    }
    for text, kind in kinds.items():
        assert guilei.read_answer(turn(text))[:2] == (None, kind), text
        assert guilei.read_answer(turn(text, "max_tokens"))[1] == "max_tokens"  # 不合规又到了上限：记成到上限
    assert guilei.read_answer(turn('{"same": false}', "max_tokens")) == (False, "", "")  # 合规就是合规
    assert set(kinds.values()) | {"max_tokens"} == set(guilei.INVALID)

    class Scripted:
        def __init__(self, *replies):
            self.replies = list(replies)

        def chat(self, system, messages, tools=None):
            return turn(*self.replies.pop(0))

    ledger = Ledger(tmp_path / "calls.jsonl")
    key = guilei.pair_key("甲句", "乙句")[:20]
    # 第一次被截断，重问后合规
    fake = Scripted(('{"fix_a": "写了很长', "max_tokens"), ('{"same": true}',))
    assert guilei.verdicts({"pairs": {}}, "甲句", ["乙句"], fake, ledger) == [True]
    # 两次都不合规：这一对没判成，写明两次各是哪一种与这一对的键；这两次作答照样在流水里
    fake, reg = Scripted(('{"fix_a": "写了很长', "max_tokens"), ("我认为是同一个问题。",)), {"pairs": {}}
    assert guilei.verdicts(reg, "甲句", ["乙句"], fake, ledger) == [False]
    ((full, lost),) = reg["undecided"].items()
    assert lost == ["max_tokens", "no_object"] and not reg["pairs"]
    assert re.search(f"第 1 次到输出上限、第 2 次没有对象.*{key}", guilei.undecided_text(full, lost))
    said = guilei.undecided_text(full, ["same_not_bool", "same_not_bool"])
    assert "第 1 次 same 不是 true 或 false、第 2 次 same 不是" in said
    rows = [json.loads(x) for x in (tmp_path / "calls.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [(r["blind"], r["attempt"], r.get("invalid"), r["stop"]) for r in rows] == [
        (key, 1, "max_tokens", "max_tokens"),
        (key, 2, None, "stop"),
        (key, 1, "max_tokens", "max_tokens"),
        (key, 2, "no_object", "stop"),
    ]
    assert guilei.invalid_counts(rows) == {"no_object": 1, "bad_shape": 0, "same_not_bool": 0, "max_tokens": 2}
    kept = [json.loads(x) for x in (tmp_path / "calls_rejected.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [(r["blind"], r["attempt"], r["invalid"], r["text"]) for r in kept] == [  # 原文留着，对得上哪一次
        (key, 1, "max_tokens", '{"fix_a": "写了很长'),
        (key, 1, "max_tokens", '{"fix_a": "写了很长'),
        (key, 2, "no_object", "我认为是同一个问题。"),
    ]
    assert all("text" not in r for r in rows)  # 流水本身不带输出


def test_asking_in_parallel_gives_the_same_partition_as_asking_one_at_a_time(monkeypatch):
    texts = [guilei.tidy(s) for g in SET["groups"][:6] for s in g["sentences"]]
    one = guilei.partition(texts, Oracle(), Ledger(None))
    monkeypatch.setattr(guilei, "WORKERS", 8)
    ledger = Ledger(None)
    assert guilei.partition(texts, Oracle(), ledger) == one and len(set(one)) == 6 and ledger.rows


# ---------------------------------------------------------------- 运行类的发现不走模型


class Never:
    def chat(self, system, messages, tools=None):
        raise AssertionError("运行类的发现不该问模型")


def test_run_findings_are_classed_by_source_and_state_without_a_model_call():
    """来源是运行状态的发现按「来源加状态」直接成类：一种状态一类，不问模型。"""
    reg = guilei.new_registry(cfg())
    states = [s for s in tici.STATUSES if s != "finished"]
    texts = [mangpan.RUN_INCOMPLETE + s for s in states] + [mangpan.RUN_OVER_CAP]
    got = [guilei.assign(reg, t, Never(), Ledger(None), guilei.RUN) for t in [*texts, *texts]]
    assert got == [(i, True) for i in range(1, len(texts) + 1)] + [(i, False) for i in range(1, len(texts) + 1)]
    assert [c["run"] for c in reg["classes"]] == [*states, "over_cap"] and not reg["pairs"]
    # 状态词认不出来（旧记录里被遮过名）：照样不问模型，逐字相同的归一类
    odd = mangpan.RUN_INCOMPLETE + mangpan.MASK
    assert guilei.assign(reg, odd, Never(), Ledger(None), guilei.RUN) == (len(texts) + 1, True)
    assert guilei.assign(reg, odd, Never(), Ledger(None), guilei.RUN) == (len(texts) + 1, False)


def test_the_blind_judge_writes_run_findings_from_the_templates_and_never_masks_the_state():
    names = frozenset({"watchdog", "over_budget"})  # 快照里正好有与状态词同名的东西
    for status in (s for s in tici.STATUSES if s != "finished"):
        (row,) = mangpan.findings("P", attempt("B", "q1", 1, "", status=status), None, names)
        assert row["source"] == guilei.RUN and mangpan.run_state(row["text"]) == status and not row["scrubbed"]
    over = attempt("B", "q1", 1, "1: 甲", cost_usd_milli=9)
    (row,) = mangpan.findings("P", over, None, names, cap=5)
    assert mangpan.run_state(row["text"]) == "over_cap" and mangpan.run_state("回答把数值说错了") is None
    assert mangpan.run_state(mangpan.RUN_INCOMPLETE + "finished") is None


def test_in_the_test_set_template_sentences_skip_the_model_and_their_paraphrases_still_join_them():
    """换题重现集里按模板写的运行状态句与真记录里一样不走模型；同组里用自己的话讲的那几句由模型判，落进同一类。"""
    texts = [guilei.tidy(s) for g in SET["groups"] for s in g["sentences"]]
    templates = [t for t in texts if mangpan.run_state(t)]
    assert len(templates) == 5
    fake = Oracle()
    part = dict(zip(texts, guilei.partition(texts, fake, Ledger(None)), strict=True))
    assert not any(set(pair(c)) <= set(templates) for c in fake.calls)  # 两句模板句之间从不问模型
    for t in templates:
        mates = [m for m in texts if GROUP[m] == GROUP[t]]
        assert len(mates) >= 2 and {part[m] for m in mates} == {part[t]}
    assert len({part[t] for t in templates}) == 5


# ---------------------------------------------------------------- 归类不依赖先来后到


def test_one_hesitation_between_near_neighbours_merges_nothing_whatever_order_they_come_in():
    """近邻的两组里有一对被判成了同一个问题（一次犹豫）。先到先得的话，谁先到就决定了那一句落在哪边；
    一批一起归，各种先后的结果都相同，那一对各回各的组。"""
    left, right = ["左一", "左二", "左三"], ["右一", "右二", "右三"]

    class Near(Oracle):
        def answer(self, a, b):
            return {a, b} == {"左二", "右三"} or a[0] == b[0]

    for order in itertools.permutations([*left, *right]):
        got = guilei.partition(list(order), Near(), Ledger(None))
        groups = {frozenset(t for t, c in zip(order, got, strict=True) if c == k) for k in set(got)}
        assert groups == {frozenset(left), frozenset(right)}, order
    regs = []
    for order in (
        [*left, *right],
        [*reversed(right), *reversed(left)],
        ["右三", "左二", "左一", "右一", "左三", "右二"],
    ):
        reg = guilei.new_registry(cfg())
        guilei.settle(reg, list(order), Near(), Ledger(None))
        regs.append({k: reg[k] for k in ("classes", "texts", "pairs")})
    assert regs[0] == regs[1] == regs[2]  # 登记簿连代表句、例句、编号都相同
    assert [c["rep"] for c in regs[0]["classes"]] == sorted(
        [min(left, key=guilei._h), min(right, key=guilei._h)], key=guilei._h
    )  # 代表句按哈希取，不按先后


def test_two_groups_the_model_takes_for_one_problem_in_most_pairs_do_merge():
    """过半的对都被判成同一个问题，那就是模型认为它们是一个问题：并。这由「不同机制的对分开」那一项去量。"""
    texts = ["左一", "左二", "左三", "右一", "右二", "右三"]
    got = guilei.partition(texts, Lumper(), Ledger(None))
    assert len(set(got)) == 1


def test_a_new_sentence_joins_an_existing_class_only_when_half_of_what_is_shown_agrees(monkeypatch):
    reg = guilei.new_registry(cfg())
    old = ["旧一", "旧二", "旧三", "旧四"]
    guilei.settle(reg, old, Oracle(lambda t: "旧" if t in old else t), Ledger(None))
    assert len(reg["classes"]) == 1 and len(reg["classes"][0]["examples"]) == 3

    def likes(*which):
        class Some(Oracle):
            def answer(self, a, b):
                return {a, b} <= {"新来的", *which}

        return Some()

    one = json.loads(json.dumps(reg))
    assert guilei.assign(one, "新来的", likes("旧一"), Ledger(None)) == (2, True)  # 四句里只像一句：不进
    two = json.loads(json.dumps(reg))
    assert guilei.assign(two, "新来的", likes("旧一", "旧三"), Ledger(None)) == (1, False)  # 像一半：进


def test_an_existing_class_is_never_merged_with_another_by_a_sentence_that_resembles_both():
    reg = guilei.new_registry(cfg())
    guilei.settle(reg, ["甲类的代表句"], Oracle(), Ledger(None))
    guilei.settle(reg, ["乙类的代表句"], Oracle(), Ledger(None))
    guilei.assign(reg, "两边都像的一句", Lumper(), Ledger(None))  # 它只落进其中一类，两类还是两类
    assert reg["texts"]["甲类的代表句"] != reg["texts"]["乙类的代表句"]
    assert [len(c["examples"]) for c in reg["classes"]].count(1) == 1


def test_the_version_changes_with_the_prompt_the_two_counts_or_the_test_set(monkeypatch, capsys):
    before = guilei.version()
    assert guilei.main(["version"]) == 0
    assert json.loads(capsys.readouterr().out) == {"id": guilei.version_id(), **before}
    real = guilei.prompt()
    monkeypatch.setattr(guilei, "prompt", lambda: real + "。")
    assert guilei.version()["prompt"] != before["prompt"]
    monkeypatch.undo()
    monkeypatch.setattr(guilei, "EXAMPLES", 2)
    assert guilei.version() != before
    monkeypatch.undo()
    monkeypatch.setattr(guilei, "SHUFFLES", 5)  # 打乱几次也是版本的一部分
    assert guilei.version() != before
    monkeypatch.undo()
    changed = {**SET, "canary": {**SET["canary"], "novel": "换了一句"}}
    monkeypatch.setattr(guilei, "test_set", lambda: changed)
    assert guilei.version()["set"] != before["set"]


# ---------------------------------------------------------------- 7.3 的四项


def test_the_committed_set_has_same_mechanism_pairs_and_different_mechanism_pairs():
    groups = SET["groups"]
    texts = [guilei.tidy(s) for g in groups for s in g["sentences"]]
    assert len(groups) >= 10 and all(len(g["sentences"]) >= 2 for g in groups) and len(set(texts)) == len(texts)
    assert set(SET["canary"]) == {"seed", "paraphrase", "novel"} and not set(SET["canary"].values()) & set(texts)
    names = mangpan.identifiers(mangpan.HERE / "canary" / "snapshot")
    assert not any(mangpan.scrub(t, names)[1] for t in texts)  # 句子里没有专有名词


def test_a_classifier_that_reads_the_mechanism_passes_all_four():
    doc = guilei.evaluate(Oracle(), Ledger(None))
    n = sum(len(g["sentences"]) for g in SET["groups"])
    assert doc["ok"] and doc["sentences"] == n and doc["classes"] == len(SET["groups"])
    assert doc["split_error"] == doc["merged_error"] == 0 and doc["order_agreement"] == 1 and doc["repeat_identical"]
    assert doc["pairs"]["same"][1] + doc["pairs"]["different"][1] == n * (n - 1) // 2
    assert doc["line"] == 0.9 == guilei.LINE and doc["classifier"] == guilei.version()
    same = doc["pairs"]["same"][1]
    assert (
        doc["shuffles"]
        == [{"both": same, "either": same, "agreement": 1.0, "same_rate": 1.0, "classes": len(SET["groups"])}]
        * guilei.SHUFFLES
        and guilei.SHUFFLES == 3
    )


def test_a_classifier_that_splits_the_same_mechanism_in_any_other_order_fails_order_stability():
    """测试用的顺序上全对、换一个顺序就拆的归类器：前两项与重复稳定都看不出来，顺序稳定这一项要拦住。

    全部的对一起数的话，绝大多数是两遍都不同类的对，一致率照样在线上；所以一致率只数至少有一遍同类的对。"""
    doc = guilei.evaluate(BaseOnly(), Ledger(None))
    assert doc["split_error"] == doc["merged_error"] == 0 and doc["repeat_identical"]
    assert doc["order_agreement"] < guilei.LINE and not doc["ok"]
    assert doc["order_agreement"] == min(s["agreement"] for s in doc["shuffles"])
    n, same = doc["sentences"], doc["pairs"]["same"][1]
    for s in doc["shuffles"]:
        assert s["either"] == same and s["agreement"] == s["same_rate"] == round(s["both"] / same, 4)
        assert s["classes"] > len(SET["groups"])
        assert 1 - (s["either"] - s["both"]) / (n * (n - 1) // 2) >= guilei.LINE  # 全部的对一起数：拦不住


def test_a_classifier_that_merges_different_mechanisms_in_any_other_order_fails_order_stability():
    """测试用的顺序上全对、换一个顺序就并的归类器，同样由顺序稳定这一项拦住。

    归类本身不看先后，所以这样的归类器只能是模型自己换一遍就换一种判法；每一遍都从头重新问，它就藏不住。"""
    doc = guilei.evaluate(BaseOnlyMerges(), Ledger(None))
    assert doc["split_error"] == doc["merged_error"] == 0 and doc["repeat_identical"]
    assert doc["order_agreement"] < guilei.LINE and not doc["ok"]
    assert all(s["either"] > s["both"] for s in doc["shuffles"])


def test_every_pass_asks_the_model_afresh_and_the_record_names_the_model_and_the_version(tmp_path, monkeypatch, capsys):
    fake = Oracle()
    model, ev, code = setup(tmp_path, monkeypatch, fake)
    doc = read_json(ev)
    assert code == 0 and fake.passes == 2 + guilei.SHUFFLES  # 基准、重复、三次打乱：五遍各问各的
    assert doc["calls"] == len(fake.calls) and doc["calls"] % fake.passes == 0
    assert (doc["model"], doc["model_version"]) == (JUDGE["name"], JUDGE["version"])
    assert doc["model_max_tokens"] == JUDGE["max_tokens"] and set(doc["invalid"].values()) == {0}
    assert doc["classifier"] == guilei.version() and doc["classifier_id"] == guilei.version_id()
    assert guilei.METHOD in doc["classifier"]["method"]
    said = capsys.readouterr().out
    assert JUDGE["name"] in said and JUDGE["version"] in said and guilei.version_id() in said
    assert f"输出上限 {JUDGE['max_tokens']}；输出不合规而重问的：没有" in said


def test_capped_answers_that_come_right_on_the_second_try_are_counted_in_the_record(tmp_path, monkeypatch, capsys):
    class Capped(Oracle):  # 每一遍的头两问先被截断一次，重问就合规
        def chat(self, system, messages, tools=None):
            user = messages[0]["text"]
            if "上一次的输出不合要求" in user:
                return super().chat(system, [{"role": "user", "text": user.split("\n\n（上一次")[0]}])
            if GROUP.get(pair(user)[0]) == "g1" and GROUP.get(pair(user)[1]) == "g1":
                return Turn(
                    '{"fix_a": "写个没完', [], {"input": 9, "cached_input": 0, "output": 4096}, "m", "max_tokens"
                )
            return super().chat(system, messages)

    _, ev, code = setup(tmp_path, monkeypatch, Capped())
    doc = read_json(ev)
    n = doc["invalid"]["max_tokens"]
    assert code == 0 and doc["ok"] and n > 0 and sum(doc["invalid"].values()) == n
    assert f"到输出上限 {n} 次" in capsys.readouterr().out
    kept = [json.loads(x) for x in (ev.with_name("guilei_eval_calls_rejected.jsonl")).read_text("utf-8").splitlines()]
    assert len(kept) == n and {r["invalid"] for r in kept} == {"max_tokens"}


class Hesitant(Oracle):
    """照机制判，只在两组近邻之间有几对判成了同一个问题。判法是固定的：同一对永远同一个结论。"""

    def answer(self, a, b):
        near = {GROUP.get(a), GROUP.get(b)} == {"g2", "g12"}
        return super().answer(a, b) or (near and int(guilei.pair_key(a, b)[:2], 16) % 2 == 0)


def test_the_cross_batch_reading_uses_the_verdicts_already_given_and_is_not_a_gate(monkeypatch):
    """跨批的读数：同样的判法分三批归，与一批归完的划分比。用基准那一遍判过的对，不另问模型；不进门。"""
    fake = Oracle()
    doc = guilei.evaluate(fake, Ledger(None))
    cross = doc["cross_batch"]
    assert fake.passes == 2 + guilei.SHUFFLES and doc["calls"] == len(fake.calls)  # 没有多问一次
    assert cross["agreement"] == 1.0 and cross["batches"] == 3 and len(cross["splits"]) == guilei.SPLITS == 3
    assert all(sum(x["sizes"]) == doc["sentences"] and min(x["sizes"]) > 0 for x in cross["splits"])
    assert len({tuple(x["sizes"]) for x in cross["splits"]}) > 1  # 几种分法确实不同
    before = guilei.version_id()
    monkeypatch.setattr(guilei, "SPLITS", 5)
    assert guilei.version_id() == before  # 分法数不进版本：加这个读数不作废已有的测试记录

    hesitant = guilei.evaluate(Hesitant(), Ledger(None))
    assert hesitant["order_agreement"] == 1.0  # 批内不看先后
    low = hesitant["cross_batch"]
    assert low["agreement"] == min(x["agreement"] for x in low["splits"]) < 1.0  # 跨批有先后的影响，读得出来
    assert hesitant["ok"]  # 不进门：四项都过就合格


def test_an_evaluation_record_from_before_the_cross_batch_reading_still_counts(tmp_path, monkeypatch):
    model, ev, _ = setup(tmp_path, monkeypatch)
    old = {k: v for k, v in read_json(ev).items() if k != "cross_batch"}
    write_json(ev, old)
    one, qpath = judged_batch(tmp_path / "一", "S0-1", {("B", "q1"): BAD})
    assert classify(tmp_path, model, ev, one) == 0
    doc = read_json(one / "classes.json")
    assert doc["evaluation"]["cross_batch_agreement"] is None and doc["evaluation"]["cross_batch_splits"] == 0
    got = huizong.build(one, qpath)["发现与类别"]["类别"]["归类器在换题重现集上"]["跨批的先后（不进门）"]
    assert "没有读" in got["分三批归与一批归完的一致率（只数至少有一遍同类的对；几种分法里最低的一次）"]


def test_once_the_outcome_is_settled_the_remaining_passes_are_not_run():
    """已经判定不合格就不再问：基准那一遍不到线，后面四遍不跑；两遍划分不同，打乱的几遍不跑；
    某一次打乱不到线，剩下的打乱不跑。记录照样留下，写明停在哪里；没跑的读数是 None。"""
    fake = Splitter()
    doc = guilei.evaluate(fake, Ledger(None))
    assert fake.passes == 1 and doc["calls"] == len(fake.calls) and not doc["ok"]
    assert "基准那一遍" in doc["stopped_early"] and doc["split_error"] == 1.0
    assert doc["repeat_identical"] is None and doc["order_agreement"] is None and doc["shuffles"] == []
    assert doc["cross_batch"]["agreement"] is not None  # 跨批的读数不另问模型，照样有

    fake = Moody()
    doc = guilei.evaluate(fake, Ledger(None))
    assert fake.passes == 2 and doc["repeat_identical"] is False and not doc["ok"]
    assert "两遍划分不同" in doc["stopped_early"] and doc["order_agreement"] is None

    fake = BaseOnly()
    doc = guilei.evaluate(fake, Ledger(None))
    assert fake.passes == 3 and len(doc["shuffles"]) == 1 and not doc["ok"]
    assert "第 1 次打乱" in doc["stopped_early"] and doc["order_agreement"] < guilei.LINE

    assert guilei.evaluate(Oracle(), Ledger(None))["stopped_early"] is None


class Mute(Oracle):
    """照机制判，只有一对怎么问都不给合规的输出（`when` 说在哪几遍里这样）。"""

    def __init__(self, a, b, when=lambda n: True):
        super().__init__()
        self.mute, self.when = guilei.pair_key(a, b), when

    def chat(self, system, messages, tools=None):
        user = messages[0]["text"]
        bad = Turn("我说不好。", [], {"input": 9, "cached_input": 0, "output": 1}, "m")
        if "上一次的输出不合要求" in user:  # 重问只会落在那一对上；不交给上面，免得它当成新的一遍
            self.calls.append(user)
            return bad
        turn = super().chat(system, messages)
        return bad if guilei.pair_key(*pair(user)) == self.mute and self.when(self.passes) else turn


def test_one_undecided_pair_does_not_void_the_test_and_the_record_says_which(tmp_path, monkeypatch, capsys):
    """一对两次都不合规：记成没判成，整套接着做完、记录留下；有没判成的对就不合格。"""
    a, b = (guilei.tidy(s) for s in SET["groups"][0]["sentences"][:2])
    fake = Mute(a, b, when=lambda n: n == 3)  # 只在第一次打乱那一遍里
    _, ev, code = setup(tmp_path, monkeypatch, fake)
    doc = read_json(ev)
    assert code == 1 and not doc["ok"] and fake.passes == 2 + guilei.SHUFFLES  # 五遍都跑完了
    assert doc["split_error"] == doc["merged_error"] == 0 and doc["repeat_identical"] and doc["stopped_early"] is None
    key = guilei.pair_key(a, b)[:20]
    assert doc["undecided"] == [{"pass": "shuffle0", "pair": key, "kinds": ["no_object", "no_object"]}]
    assert doc["invalid"]["no_object"] == 2 and doc["calls"] == len(fake.calls)
    said = capsys.readouterr().out
    assert "没判成的对（shuffle0 那一遍）：两次都没有给出合规的输出（第 1 次没有对象、第 2 次没有对象；" in said
    assert f"这一对在流水里记作 {key}）" in said
    rows = read_jsonl(ev.with_name("guilei_eval_calls.jsonl"))
    assert len(rows) == doc["calls"] and [r["attempt"] for r in rows if r.get("invalid")] == [1, 2]
    # 这样的记录过不了整批归类的门
    one, _ = judged_batch(tmp_path / "一", "S0-1", {("B", "q1"): BAD})
    with pytest.raises(Refused):
        classify(tmp_path, tmp_path / "model.json", ev, one)


def test_a_dead_endpoint_voids_the_test_and_nothing_queued_is_sent(tmp_path, monkeypatch):
    """端点调不通：测试作废，排着队还没发出去的调用不再发；并行时也一样。"""
    monkeypatch.setattr(guilei, "WORKERS", 4)
    monkeypatch.setattr(guilei, "RETRIES", 0)

    class Dies:
        def __init__(self):
            self.lock, self.calls = threading.Lock(), 0

        def chat(self, system, messages, tools=None):
            with self.lock:
                self.calls += 1
                n = self.calls
            if n >= 3:
                raise ModelError("端点断了", network=True, tries=4, final=True)
            return Turn('{"same": false}', [], {"input": 1, "cached_input": 0, "output": 1}, "m")

    fake = Dies()
    others = [f"第 {i} 句" for i in range(200)]
    with pytest.raises(guilei.ClassifyFailed):
        guilei.verdicts({"pairs": {}}, "头一句", others, fake, Ledger(None))
    assert fake.calls <= 3 + guilei.WORKERS  # 正在路上的几个收尾，排着队的一个也没发

    monkeypatch.setenv("LIANGJU_TEST_KEY", "k")
    write_json(tmp_path / "model.json", JUDGE)
    ev, fake = tmp_path / "guilei_eval.json", Dies()
    with pytest.raises(Refused, match="测试作废"):
        guilei.run_evaluate(argparse.Namespace(model=str(tmp_path / "model.json"), out=str(ev)), fake)
    assert not ev.exists() and fake.calls <= 3 + guilei.WORKERS
    assert len(read_jsonl(ev.with_name("guilei_eval_calls.jsonl"))) == 2  # 问过的在流水里


def test_classify_with_an_undecided_pair_writes_nothing_and_names_the_pair(tmp_path, monkeypatch):
    model, ev, _ = setup(tmp_path, monkeypatch)
    one, _ = judged_batch(tmp_path / "一", "S0-1", {("B", "q1"): BAD, ("B", "q2"): BAD})
    rewrite(one, {("B", "q1"): "头一个机制", ("B", "q2"): "另一个机制"})
    with pytest.raises(Refused) as e:
        classify(tmp_path, model, ev, one, fake=Mute("头一个机制", "另一个机制"))
    key = guilei.pair_key("头一个机制", "另一个机制")[:20]
    assert "有 1 对没判成" in str(e.value) and key in str(e.value) and "登记簿没有动" in str(e.value)
    assert not (tmp_path / "registry.json").exists() and not (one / "classes.json").exists()
    assert classify(tmp_path, model, ev, one) == 0  # 换一个答得出来的再来：照常
    assert "undecided" not in read_json(tmp_path / "registry.json")


def test_the_set_has_sentences_shaped_like_real_records():
    """照真记录的样子：专有名词换成了占位符、数字留着、运行没有正常结束的状态与超出花费上限各自成组。"""
    by = {g["id"]: [guilei.tidy(s) for s in g["sentences"]] for g in SET["groups"]}
    texts = [t for ts in by.values() for t in ts]
    held = [t for t in texts if "〔名〕" in t]
    assert len(held) >= 6 and sum(1 for t in held if re.search(r"\d", t)) >= 3
    assert len({g for g, ts in by.items() if any("〔名〕" in t for t in ts)}) >= 5  # 不是都挤在一组里
    states = {t.split("：", 1)[1].split("（")[0] for t in texts if t.startswith("运行没有正常结束：")}
    assert len(states) >= 3
    apart = [next(g for g, ts in by.items() if any(t.startswith(f"运行没有正常结束：{s}") for t in ts)) for s in states]
    assert len(set(apart)) == len(states)  # 一种状态一组
    over = next(g for g, ts in by.items() if "运行结束了，花费超出每题上限" in ts)
    assert over not in apart


@pytest.mark.parametrize(
    ("fake", "fails"),
    [
        (Splitter, "split_error"),  # 换题重现：同机制的对没落进同一类
        (Lumper, "merged_error"),  # 换题重现：不同机制的对落进了同一类
        (BaseOnly, "order_agreement"),  # 顺序稳定
        (Moody, "repeat_identical"),  # 重复稳定
    ],
)
def test_each_of_the_four_checks_catches_its_own_kind_of_bad_classifier(fake, fails):
    doc = guilei.evaluate(fake(), Ledger(None))
    assert not doc["ok"]
    if fails == "split_error":
        assert doc["split_error"] == 1.0 and doc["merged_error"] == 0
    elif fails == "merged_error":
        assert doc["merged_error"] > 1 - guilei.LINE  # 按状态成类的那几句模板句并不进去，其余的都并了
    elif fails == "order_agreement":
        assert doc["order_agreement"] < guilei.LINE
    else:
        assert not doc["repeat_identical"]


def test_the_line_is_ninety_percent_on_each_rate(monkeypatch):
    """合格线 90%（P3）：三个比例各自都要不低于它，差一点也不行。"""
    texts = [guilei.tidy(s) for g in SET["groups"] for s in g["sentences"]]

    def with_slips(k: int):  # 把前 k 组各拆出一句：n 句的一组少掉 n-1 对同机制的对
        odd = {guilei.tidy(g["sentences"][-1]) for g in SET["groups"][:k]}
        return Oracle(lambda t: t if t in odd else GROUP.get(t, t))

    def lost(k: int) -> int:
        return sum(len(g["sentences"]) - 1 for g in SET["groups"][:k])

    same = sum(len(g["sentences"]) * (len(g["sentences"]) - 1) // 2 for g in SET["groups"])
    k = max(k for k in range(len(SET["groups"])) if (same - lost(k)) / same >= 0.9)
    assert k >= 1
    ok = guilei.evaluate(with_slips(k), Ledger(None))
    assert ok["pairs"]["same"] == [same - lost(k), same] and ok["ok"] and ok["order_agreement"] == 1
    bad = guilei.evaluate(with_slips(k + 1), Ledger(None))
    assert bad["pairs"]["same"] == [same - lost(k + 1), same] and (same - lost(k + 1)) / same < 0.9 and not bad["ok"]
    assert bad["merged_error"] == 0 and len(texts) == ok["sentences"]


def test_canaries_a_paraphrase_adds_no_class_and_a_new_one_does_and_the_registry_is_untouched():
    reg = guilei.new_registry(cfg())
    guilei.assign(reg, "先有一类", Oracle(), Ledger(None))
    frozen = json.dumps(reg, ensure_ascii=False, sort_keys=True)
    passed = {"paraphrase_kept": True, "novel": "added", "state": "passed"}
    assert guilei.canary(reg, Oracle(), Ledger(None)) == passed
    assert guilei.canary(reg, Splitter(), Ledger(None)) == {**passed, "paraphrase_kept": False, "state": "wrong"}
    assert guilei.canary(reg, Lumper(), Ledger(None))["state"] == "wrong"  # 什么都并：新句没有增类
    assert json.dumps(reg, ensure_ascii=False, sort_keys=True) == frozen


SAME_AS_NOVEL = "整篇回答都在寒暄，没有一句落在子问上"  # 与金丝雀里「确实全新的那一句」同一个机制


def knows_novel() -> Oracle:
    return Oracle(lambda t: "c-novel" if t == SAME_AS_NOVEL else GROUP.get(t, t))


def test_a_canary_whose_new_sentence_already_has_a_class_in_the_registry_is_untestable_not_wrong():
    """「全新」只是相对当时的登记簿：登记簿里有了同一机制的类别，新句就不再增类。这不是判错，单独一种状态。"""
    reg = guilei.new_registry(cfg())
    guilei.assign(reg, "先有一类", knows_novel(), Ledger(None))
    assert guilei.canary(reg, knows_novel(), Ledger(None))["state"] == "passed"
    guilei.assign(reg, SAME_AS_NOVEL, knows_novel(), Ledger(None))
    frozen = json.dumps(reg, ensure_ascii=False, sort_keys=True)
    got = guilei.canary(reg, knows_novel(), Ledger(None))
    assert got == {"paraphrase_kept": True, "novel": "class_exists", "state": "untestable"}
    assert json.dumps(reg, ensure_ascii=False, sort_keys=True) == frozen

    class AlsoSplits(Oracle):  # 同时把换述拆开了：判错盖过测不了
        def answer(self, a, b):
            return GROUP.get(a) != "c-seed" and knows_novel().answer(a, b)

    assert guilei.canary(reg, AlsoSplits(), Ledger(None)) == {**got, "paraphrase_kept": False, "state": "wrong"}


# ---------------------------------------------------------------- 整批


WHY, PART = SET["groups"][0]["sentences"][:2], SET["groups"][1]["sentences"][:2]


def judged_batch(tmp, bid: str, answers: dict[tuple[str, str], str], code: str = "SET-A"):
    """搭一个判过的批次。回答里的「错甲」「错乙」各变成一条被原文否定的发现，句子由假盲判按题给。"""
    tmp.mkdir()
    atts = [attempt(arm, q, 1, text) for (arm, q), text in answers.items()]
    bdir, qpath, jpath = make_batch(tmp, atts, id=bid, question_set={"code": code, "source": "手出"})
    assert mangpan.run_judge(argparse.Namespace(batch=str(bdir), questions=str(qpath), judge=str(jpath),
                                                selfcheck=None, jobs=1), simple()) == 0  # fmt: skip
    return bdir, qpath


def rewrite(bdir, sentences: dict[tuple[str, str], str]) -> None:
    """把每条发现的那句话换成指定的句子（按臂与题），哈希重算：归类器只读这句话。"""
    rows = read_jsonl(bdir / "findings.jsonl")
    out = []
    for r in rows:
        r = {k: v for k, v in r.items() if k != "hash"}
        r["text"] = sentences.get((r["at"]["arm"], r["at"]["question"]), r["text"])
        out.append({**r, "hash": guilei.sha(r)})
    (bdir / "findings.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in out), "utf-8")


def setup(tmp_path, monkeypatch, fake=None):
    monkeypatch.setenv("LIANGJU_TEST_KEY", "k")
    model, ev = tmp_path / "model.json", tmp_path / "guilei_eval.json"
    write_json(model, JUDGE)
    code = guilei.run_evaluate(argparse.Namespace(model=str(model), out=str(ev)), fake or Oracle())
    return model, ev, code


def classify(tmp_path, model, ev, *bdirs, fake=None, registry="registry.json"):
    a = argparse.Namespace(
        batch=[str(b) for b in bdirs], registry=str(tmp_path / registry), model=str(model), eval=str(ev)
    )
    return guilei.run_classify(a, fake or Oracle())


BAD = "1: 甲\n2: 这条是错的"
GOOD = "1: 甲\n2: 乙"


def test_the_same_problem_on_another_question_lands_in_the_existing_class(tmp_path, monkeypatch):
    """换题重现：同一个机制换一道题、换一批再出现，落到已有的类别上；新机制才增类。只回编号与计数。"""
    model, ev, code = setup(tmp_path, monkeypatch)
    assert code == 0
    one, q1 = judged_batch(tmp_path / "一", "S0-1", {("B", "q1"): BAD, ("B2", "q1"): BAD, ("B", "q2"): GOOD})
    rewrite(one, {("B", "q1"): WHY[0], ("B2", "q1"): PART[0]})
    assert classify(tmp_path, model, ev, one) == 0
    first = read_json(one / "classes.json")
    assert [c["id"] for c in first["classes"]] == [1, 2] and all(c["new_in_batch"] for c in first["classes"])
    assert first["cumulative"] == {
        "classes": 2,
        "singletons": 2,
        "findings": 2,
        "unseen_probability": 1.0,
        "questions": 2,
    }

    two, _ = judged_batch(tmp_path / "二", "S0-2", {("B", "q3"): BAD, ("B2", "q3"): BAD, ("B2", "q2"): BAD}, "SET-B")
    rewrite(two, {("B", "q3"): WHY[1], ("B2", "q3"): "一个从没见过的机制", ("B2", "q2"): PART[1]})
    assert classify(tmp_path, model, ev, two) == 0
    second = read_json(two / "classes.json")
    rows = {c["id"]: c for c in second["classes"]}
    assert rows[1] == {"id": 1, "questions": 1, "arms": ["B"], "new_in_batch": False}  # 换述落进已有的类
    assert rows[2]["arms"] == ["B2"] and not rows[2]["new_in_batch"] and rows[3]["new_in_batch"]
    assert second["cumulative"] == {
        "classes": 3,
        "singletons": 1,
        "findings": 5,
        "unseen_probability": 0.2,
        "questions": 4,  # 两批各两道题，题集代号不同
    }
    assert second["per_arm"]["B"] == {"classes": 1, "singletons": 0, "findings": 2, "unseen_probability": 0.0}
    assert second["per_arm"]["B2"]["classes"] == 2 and second["per_arm"]["B2"]["findings"] == 3
    assert (
        second["canary"]["state"] == "passed"
        and second["curve_point_counts"]
        and second["classifier"] == guilei.version_id()
    )
    assert second["evaluation"] == {
        "split_error": 0.0,
        "merged_error": 0.0,
        "order_agreement": 1.0,
        "repeat_identical": True,
        "shuffles": guilei.SHUFFLES,
        "cross_batch_agreement": 1.0,
        "cross_batch_splits": guilei.SPLITS,
    }
    assert second["calls"] > 0 and second["invalid_outputs"] == dict.fromkeys(guilei.INVALID, 0)
    reg = read_json(tmp_path / "registry.json")
    assert reg["model_max_tokens"] == JUDGE["max_tokens"]
    assert reg["batches"] == ["S0-1", "S0-2"] and len(reg["assigned"]) == 5 and len(reg["classes"]) == 3
    assert not any(
        k.startswith("c-") for k in map(GROUP.get, (c["rep"] for c in reg["classes"])) if k
    )  # 金丝雀没有落进登记簿
    blob = json.dumps([first, second], ensure_ascii=False)
    assert WHY[0] not in blob and "从没见过" not in blob and "代表句" not in blob  # 批次里的结果不带那句话

    with pytest.raises(Refused) as e:
        classify(tmp_path, model, ev, two)
    assert "已经归过类" in str(e.value)


def test_recomputing_the_same_records_gives_the_same_partition_whatever_order_the_file_is_in(tmp_path, monkeypatch):
    model, ev, _ = setup(tmp_path, monkeypatch)
    answers = {(arm, q): BAD for arm in ("B", "B2") for q in ("q1", "q2", "q3")}
    sentences = dict(zip(answers, [*WHY, *PART, "第三种机制", "第三种机制"], strict=True))
    one, _ = judged_batch(tmp_path / "一", "S0-1", answers)
    rewrite(one, sentences)
    assert classify(tmp_path, model, ev, one) == 0
    again, _ = judged_batch(tmp_path / "二", "S0-1", answers)
    rewrite(again, sentences)
    rows = (again / "findings.jsonl").read_text("utf-8").splitlines()
    (again / "findings.jsonl").write_text("\n".join(reversed(rows)) + "\n", "utf-8")  # 文件里的顺序倒过来
    assert classify(tmp_path, model, ev, again, registry="registry2.json") == 0
    a, b = read_json(tmp_path / "registry.json"), read_json(tmp_path / "registry2.json")
    assert a["assigned"] == b["assigned"] and a["classes"] == b["classes"] and len(a["classes"]) == 3
    assert read_json(one / "classes.json") == read_json(again / "classes.json")


def test_classify_refuses_without_a_passing_evaluation_for_this_model_and_version(tmp_path, monkeypatch):
    model, ev, _ = setup(tmp_path, monkeypatch)
    one, _ = judged_batch(tmp_path / "一", "S0-1", {("B", "q1"): BAD})
    good = read_json(ev)

    def refused(**change) -> str:
        write_json(ev, {**good, **change})
        with pytest.raises(Refused) as e:
            classify(tmp_path, model, ev, one)
        assert not (one / "classes.json").exists() and not (tmp_path / "registry.json").exists()
        return str(e.value)

    assert "四项没有全部合格" in refused(ok=False)
    assert "不是这个模型" in refused(model="另一个模型")
    assert "不是这个模型" in refused(model_version="8")
    assert "不是这个模型" in refused(classifier={**good["classifier"], "prompt": "旧的一版"})
    # 记录里的输出上限高于登记的：不认，要重测。登记是 4096（JUDGE）
    assert good["model_max_tokens"] == JUDGE["max_tokens"] == 4096 and good["model_temperature"] == 0.0
    assert "高于现在登记的 4096" in refused(model_max_tokens=16384)
    assert "温度不同" in refused(model_temperature=0.7)


@pytest.mark.parametrize(
    ("registered", "recorded", "ok"), [(256, 16384, False), (4096, 16384, False), (16384, 4096, True)]
)
def test_a_record_made_under_a_higher_output_cap_than_the_registered_one_is_not_accepted(
    tmp_path, monkeypatch, registered, recorded, ok
):
    """调高上限不会让一份合格的记录变坏；调低以后截断会多出来，旧记录说明不了它。"""
    model, ev, _ = setup(tmp_path, monkeypatch)
    one, _ = judged_batch(tmp_path / "一", "S0-1", {("B", "q1"): BAD})
    write_json(ev, {**read_json(ev), "model_max_tokens": recorded})
    write_json(model, {**JUDGE, "max_tokens": registered})
    if ok:
        assert classify(tmp_path, model, ev, one) == 0
        return
    with pytest.raises(Refused, match=f"输出上限 {recorded} 下做的，高于现在登记的 {registered}"):
        classify(tmp_path, model, ev, one)
    assert not (tmp_path / "registry.json").exists()


def test_a_record_from_before_the_cap_was_written_down_still_counts(tmp_path, monkeypatch):
    model, ev, _ = setup(tmp_path, monkeypatch)
    one, _ = judged_batch(tmp_path / "一", "S0-1", {("B", "q1"): BAD})
    old = {k: v for k, v in read_json(ev).items() if k not in ("model_max_tokens", "model_temperature", "invalid")}
    write_json(ev, old)
    assert classify(tmp_path, model, ev, one) == 0
    ev.unlink()
    with pytest.raises(Refused) as e:
        classify(tmp_path, model, ev, one)
    assert "没有归类器的测试记录" in str(e.value)
    assert (
        setup(tmp_path, monkeypatch, Splitter())[2] == 1 and not read_json(ev)["ok"]
    )  # 不合格的归类器：记录照写，不启用
    with pytest.raises(Refused):
        classify(tmp_path, model, ev, one)


def test_a_registry_from_another_version_cannot_be_continued_and_all_batches_are_recomputed(tmp_path, monkeypatch):
    """要合要拆只能改归类器的版本，然后全部记录按新版本重算；不能接着旧登记簿，也不能手改某一条的归属。"""
    model, ev, _ = setup(tmp_path, monkeypatch)
    one, _ = judged_batch(tmp_path / "一", "S0-1", {("B", "q1"): BAD})
    two, _ = judged_batch(tmp_path / "二", "S0-2", {("B", "q2"): BAD})
    rewrite(one, {("B", "q1"): WHY[0]})
    rewrite(two, {("B", "q2"): WHY[1]})
    assert classify(tmp_path, model, ev, one) == 0
    real = guilei.prompt()
    monkeypatch.setattr(guilei, "prompt", lambda: real + "\n新加的一条尺度。")

    class NewOracle(Oracle):
        def chat(self, system, messages, tools=None):
            return Oracle.chat(self, guilei.prompt(), messages, tools)

    assert guilei.run_evaluate(argparse.Namespace(model=str(model), out=str(ev)), NewOracle()) == 0
    with pytest.raises(Refused) as e:
        classify(tmp_path, model, ev, two, fake=NewOracle())
    assert "全部记录按新版本重算" in str(e.value) and not (two / "classes.json").exists()
    assert (
        classify(tmp_path, model, ev, one, two, fake=NewOracle(), registry="registry-v2.json") == 0
    )  # 历次批次按顺序给上
    reg = read_json(tmp_path / "registry-v2.json")
    assert reg["batches"] == ["S0-1", "S0-2"] and len(reg["classes"]) == 1 and reg["classifier"] == guilei.version()
    assert read_json(two / "classes.json")["cumulative"]["findings"] == 2


def test_a_failed_call_leaves_the_registry_and_every_batch_untouched(tmp_path, monkeypatch):
    model, ev, _ = setup(tmp_path, monkeypatch)
    one, _ = judged_batch(tmp_path / "一", "S0-1", {("B", "q1"): BAD})
    two, _ = judged_batch(tmp_path / "二", "S0-2", {("B", "q2"): BAD})
    rewrite(two, {("B", "q2"): "第二批里的另一个机制"})

    class Breaks(Oracle):
        def chat(self, system, messages, tools=None):
            if "第二批里的另一个机制" in messages[0]["text"]:
                raise ModelError("端点断了")
            return super().chat(system, messages, tools)

    with pytest.raises(Refused) as e:
        classify(tmp_path, model, ev, one, two, fake=Breaks())
    assert "登记簿没有动" in str(e.value)
    assert not (tmp_path / "registry.json").exists() and not (one / "classes.json").exists()


def test_a_wrong_canary_voids_the_curve_point_and_findings_without_a_sentence_are_counted_apart(tmp_path, monkeypatch):
    model, ev, _ = setup(tmp_path, monkeypatch)
    one, qpath = judged_batch(tmp_path / "一", "S0-1", {("B", "q1"): BAD, ("B2", "q1"): BAD})
    rewrite(one, {("B", "q1"): WHY[0], ("B2", "q1"): "  "})

    class LaterSplits(Oracle):  # 测试时合格，正式跑的时候把换述也拆开了
        def answer(self, a, b):
            return not GROUP.get(a, "").startswith("c-") and super().answer(a, b)

    assert classify(tmp_path, model, ev, one, fake=LaterSplits()) == 0
    doc = read_json(one / "classes.json")
    assert doc["canary"] == {"paraphrase_kept": False, "novel": "added", "state": "wrong"}
    assert not doc["curve_point_counts"]
    assert doc["unsentenced_in_batch"] == 1 and doc["cumulative"]["findings"] == 1
    summary = huizong.build(one, qpath)
    got = summary["发现与类别"]["类别"]
    assert got["这一批的曲线点作数"] is False and got["金丝雀"] == {
        "结果": "判错：这一批的曲线点不作数",
        "已有类别的换述没有增类": False,
        "确实全新的那一句": "增了类",
    }
    assert got["这一批没有写机制、没法归类的发现数"] == 1


def test_an_untestable_canary_is_reported_apart_from_a_wrong_one_and_the_curve_point_stands(
    tmp_path, monkeypatch, capsys
):
    model, ev, _ = setup(tmp_path, monkeypatch)
    one, qpath = judged_batch(tmp_path / "一", "S0-1", {("B", "q1"): BAD, ("B2", "q1"): BAD})
    rewrite(one, {("B", "q1"): WHY[0], ("B2", "q1"): SAME_AS_NOVEL})
    capsys.readouterr()
    assert classify(tmp_path, model, ev, one, fake=knows_novel()) == 0
    assert "这一批测不了增类，要换那一句（版本改动）" in capsys.readouterr().out
    doc = read_json(one / "classes.json")
    assert doc["canary"] == {"paraphrase_kept": True, "novel": "class_exists", "state": "untestable"}
    assert doc["curve_point_counts"] and doc["cumulative"]["classes"] == 2
    got = huizong.build(one, qpath)["发现与类别"]["类别"]
    assert got["这一批的曲线点作数"] is True and got["金丝雀"] == {
        "结果": "测不了增类：新句在登记簿里已有同类，不算判错；要换那一句（归类器的版本改动）",
        "已有类别的换述没有增类": True,
        "确实全新的那一句": "落进了登记簿里已有的另一类",
    }


def test_the_summary_carries_class_numbers_and_counts_and_never_the_sentences(tmp_path, monkeypatch):
    model, ev, _ = setup(tmp_path, monkeypatch)
    one, qpath = judged_batch(tmp_path / "一", "S0-1", {("B", "q1"): BAD, ("B2", "q1"): BAD, ("B2", "q2"): BAD})
    before = huizong.build(one, qpath)
    assert before["批次头"]["归类器的版本"] == "这一批还没有归类" and "还没有归类" in before["发现与类别"]["类别"]
    rewrite(one, {("B", "q1"): WHY[0], ("B2", "q1"): WHY[1], ("B2", "q2"): "独一份的机制"})
    assert classify(tmp_path, model, ev, one) == 0
    after = huizong.build(one, qpath)
    got = after["发现与类别"]["类别"]
    assert after["批次头"]["归类器的版本"] == guilei.version_id()
    assert got["每个类别一行"] == [
        {"类别编号": 1, "这一批出现的题数": 1, "出现在哪几条臂": ["B", "B2"], "这一批才第一次出现": True},
        {"类别编号": 2, "这一批出现的题数": 1, "出现在哪几条臂": ["B2"], "这一批才第一次出现": True},
    ]
    assert got["累计"] == {
        "类别数": 2,
        "只出现过一次的类别数": 1,
        "发现总数": 3,
        "下一次失败属于没见过的类别的概率（约）": round(1 / 3, 4),
        "累计跑过的新题数": 2,
    }
    assert set(got["每条臂的曲线点"]) == {"B", "B2"} and got["每条臂的曲线点"]["B2"]["类别数"] == 2
    assert got["归类器在换题重现集上"] == {
        "拆多了的错误率（同机制的对没落进同一类）": 0.0,
        "并多了的错误率（不同机制的对落进了同一类）": 0.0,
        "打乱顺序后的一致率（只数至少有一遍同类的对；打乱 3 次里最低的一次）": 1.0,
        "两遍划分相同": True,
        "跨批的先后（不进门）": {
            "说明": "一批之内归类不看先后；分几批归与一批归完可以不同",
            "分三批归与一批归完的一致率（只数至少有一遍同类的对；几种分法里最低的一次）": 1.0,
            "分法数": guilei.SPLITS,
        },
    }
    assert got["金丝雀"]["结果"] == "判对"
    bad = got["归类器的输出不合规而重问的次数"]
    assert bad["问了模型几次"] > 0 and {k: bad[k] for k in guilei.INVALID.values()} == dict.fromkeys(
        guilei.INVALID.values(), 0
    )
    blob = json.dumps(after, ensure_ascii=False)
    assert WHY[0] not in blob and WHY[1] not in blob and "独一份" not in blob
