"""题面里写明的地址开题即批（体质修炼 006-7；docs/design/fenjue/17-exec-model.md §7.3）。

原文里字面出现的地址开题时就在授权范围里，来源指到题面的区间；原文里没有的不收；引用材料里的默认不进，
两条识别路径（起草指认、引号与代码的形状）各有测试；人勾上的才进；起草不可用时按形状识别的结果相同；
设置项关着、不是做完模型的题、不进开放道的题，逐字照旧。
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import random
import string

import pytest

from paoding_qicao.contract import (
    BadRequest,
    DraftError,
    Intake,
    KaitiService,
    Settings,
    batch,
    extract,
    override,
    parse_draft,
    placeholder_priors,
    render_card,
    vet,
)
from paoding_qicao.extract import addresses
from paoding_qicao.stated import BadPick, candidates, in_quote, loopback

INTAKE = Intake.load()
PRIORS = placeholder_priors()
DOC = {
    "version": "s1",
    "settings": {
        "caps": {"open_usd_milli": 20_000, "open_wall_s": 14_400, "practice_usd_milli": 500, "practice_wall_s": 1800},
        "risk": [{"resource": "net", "pattern": "q*:*", "actions": ["connect"], "risk": "r0"}],
        "grants": {"runtime": True, "auto": {"practice": True}},
        "lanes": {"open": True, "exec_model": "continuous"},
    },
}
ON = Settings.from_doc(DOC)
WS = {"resource": "workspace", "pattern": "", "actions": ["read", "write"], "risk": "r0"}

# 一段把各种写法都放进去的题面：两个正文里的地址、一段引号里的报错、一行引用行里的日志、
# 行内代码里单独一个地址（两处，一处是那台电脑上的）、一段代码块、一个被引号单独强调的地址
TEXT = (
    "靶机在 10.3.7.21:8080，登录页在 http://shop.lab/login 。\n"
    "同事发来的报错：“连接 db.internal:5432 超时”，还有日志：\n"
    "> upstream 10.9.9.9:9000 refused\n"
    "本机的服务在 `127.0.0.1:5000`，代理写 `proxy.lab:3128`。\n"
    "```\ncurl http://cdn.example:8443/x\n```\n"
    "强调一下“api.lab:443”。"
)
DEFAULT_ON = ["10.3.7.21:8080", "shop.lab:80", "proxy.lab:3128", "api.lab:443"]


def sid(ext, kind, text=None):
    return next(s.id for s in ext.spans if s.kind == kind and (text is None or text in s.text))


def nets(v):
    return [r["pattern"] for r in v.input["scope"] if r["resource"] == "net"]


def row(v, value):
    return next(r for r in v.stated if r["value"] == value)


def raw(text, settings=ON, **kw):
    e = extract(text, INTAKE.labels)
    return e, vet(e, None, None, INTAKE, settings, PRIORS, **kw)


def drafted(text, entries, settings=ON, **kw):
    e = extract(text, INTAKE.labels)
    dd = {
        "title": "去看看",
        "goal_sentence": [e.of("sentence")[0].id],
        "entries": [{"span": sid(e, k, t), "role": role} for k, t, role in entries],
        "check": {"form": "none"},
    }
    return e, vet(e, None, parse_draft(dd, e, "cheap"), INTAKE, settings, PRIORS, **kw)


# ---------- 原文里有的进，来源指到区间 ----------


def test_stated_addresses_are_in_scope_at_open_and_point_back_into_the_statement():
    e, v = raw(TEXT)
    assert v.lane == "open" and nets(v) == DEFAULT_ON
    assert v.input["scope"][-1] == WS  # 开放道的题总有工作区，排在题面地址后面
    for r in v.input["scope"][:-1]:
        f = r["from"]
        assert set(f) == {"start", "end", "sentence"} and r["actions"] == ["connect"]
        lit = e.text[f["start"] : f["end"]]  # 来源区间切出来的就是原文里写的那一段
        host, _, port = r["pattern"].rpartition(":")
        assert host in lit and (port in lit or lit.startswith("http://"))
        assert e.of("sentence")[f["sentence"] - 1].start <= f["start"]
    assert row(v, "shop.lab:80")["sentence"] == 1 and row(v, "api.lab:443")["sentence"] == 8
    assert v.mentions == [] and "open_needs_confirm" not in {n.code for n in v.notes}  # 不出确认卡


def test_the_table_lists_every_literal_address_with_its_default():
    _, v = raw(TEXT)
    got = [(r["value"], r["on"], r["aside"], r["blocked"]) for r in v.stated]
    assert got == [
        ("10.3.7.21:8080", True, "", ""),
        ("shop.lab:80", True, "", ""),
        ("db.internal:5432", False, "quote", ""),  # 引号里的报错
        ("10.9.9.9:9000", False, "quote", ""),  # 引用行里的日志
        ("127.0.0.1:5000", False, "", "loopback"),  # 那台电脑上的：这一版不能开题即批
        ("proxy.lab:3128", True, "", ""),  # 行内代码里只有这一个地址：反引号只是排版
        ("cdn.example:8443", False, "code", ""),  # 代码块里的
        ("api.lab:443", True, "", ""),  # 引号里只有这一个地址：是强调，不是引用
    ]
    assert v.public()["stated"] == v.stated
    assert sorted(v.references) == ["10.9.9.9:9000", "db.internal:5432"]  # 没进范围的地址区间照旧只当文字
    notes = {r["value"]: r["note"] for r in v.derivation if r["field"] == "scope.stated"}
    assert notes == {
        "db.internal:5432": "题面第 2 句：引号或引用行里的，默认不开",
        "10.9.9.9:9000": "题面第 3 句：引号或引用行里的，默认不开",
        "127.0.0.1:5000": "题面第 4 句：那台电脑上的地址，这一版不能开题即批",
        "cdn.example:8443": "题面第 6 句：代码里的，默认不开",
    }
    card = render_card(v)
    assert "开题即可访问" in card and "默认不开" in card


def test_risk_is_looked_up_and_only_recorded():
    _, v = raw("去 q7:9000 和 far.example:443 看看。")
    assert [(r["pattern"], r["risk"]) for r in v.input["scope"][:-1]] == [("q7:9000", "r0"), ("far.example:443", "r2")]
    assert "risk_unmatched" not in {n.code for n in v.notes} and v.lane == "open"  # 风险只作记录，不挡道


# ---------- 人的勾选 ----------


def test_the_person_can_tick_quoted_ones_and_untick_the_rest():
    _, v = raw(TEXT, stated={"10.3.7.21:8080": False, "db.internal:5432": True, "CDN.example:8443": True})
    assert nets(v) == ["shop.lab:80", "db.internal:5432", "proxy.lab:3128", "cdn.example:8443", "api.lab:443"]
    by = {r["pattern"]: r["from"] for r in v.input["scope"][:-1]}
    assert by["db.internal:5432"].get("picked") is True and by["cdn.example:8443"].get("picked") is True
    assert "picked" not in by["shop.lab:80"]
    assert row(v, "10.3.7.21:8080")["on"] is False and row(v, "db.internal:5432")["on"] is True
    der = {r["value"]: r for r in v.derivation if r["field"].startswith("scope")}
    assert der["10.3.7.21:8080"]["source"] == "human" and der["10.3.7.21:8080"]["note"].endswith("你去掉了")
    assert der["db.internal:5432"]["source"] == "human" and "你勾上了" in der["db.internal:5432"]["note"]
    # 没进范围的地址区间只当文字材料：去掉的那个算，勾上的那个不算
    assert "10.3.7.21:8080" in v.references and "db.internal:5432" not in v.references


def test_unticking_everything_leaves_only_the_workspace():
    _, v = raw("去 a.lab:1 看看。", stated={"a.lab:1": False})
    assert v.input["scope"] == [WS] and v.lane == "open"


@pytest.mark.parametrize("picks", [{"evil.example:443": True}, {"10.3.7.21:9999": False}, {"127.0.0.1:5000": True}])
def test_bad_picks_are_refused(picks):
    """地址不在题面里（端口不同也算）；那台电脑上的地址勾不上。"""
    with pytest.raises(BadPick):
        raw(TEXT, stated=picks)


def test_picks_do_not_count_where_the_feature_does_not_apply():
    """勾选是回车之前做的，那时还不知道这道题进哪条道：不走开题即批的题上勾选不作数，输出同没给时一样。"""
    off = dataclasses.replace(ON, statement_grants=False)
    _, a = raw("去 a.lab:1 看看。", off, stated={"a.lab:1": True})
    _, b = raw("去 a.lab:1 看看。", off)
    assert a.public() == b.public() and a.stated == [] and nets(a) == []


# ---------- 起草可用：模型只多认引用材料，不放行 ----------

LOG = "去 app.lab:8443 看看为什么挂了。日志里写的是 upstream cache.lab:6379 refused。文档在 https://docs.lab/x 。"


def test_a_drafted_quoted_span_is_off_by_default_and_everything_else_is_on():
    e, v = drafted(
        LOG, [("addr", "app.lab", "entry"), ("addr", "cache.lab", "quoted"), ("url", "docs.lab", "reference")]
    )
    assert nets(v) == ["app.lab:8443", "docs.lab:443"]
    assert row(v, "cache.lab:6379") == {
        "value": "cache.lab:6379",
        "start": e.text.index("cache.lab"),
        "end": e.text.index("cache.lab") + len("cache.lab:6379"),
        "sentence": 2,
        "span": sid(e, "addr", "cache.lab"),
        "aside": "quoted",
        "blocked": "",
        "on": False,
    }
    # 参考资料照旧进材料清单，同时开题即可访问；引用材料里的只当文字
    assert sorted(v.references) == ["cache.lab:6379", "https://docs.lab/x"]
    mat = {r["value"]: r["note"] for r in v.derivation if r["field"] == "materials"}
    assert mat == {
        "https://docs.lab/x": "参考资料；开题即可访问",
        "cache.lab:6379": "没有进授权范围的地址：只当文字，不开通路",
    }
    _, picked = drafted(
        LOG,
        [("addr", "app.lab", "entry"), ("addr", "cache.lab", "quoted"), ("url", "docs.lab", "reference")],
        stated={"cache.lab:6379": True},
    )
    assert "cache.lab:6379" in nets(picked) and "cache.lab:6379" not in picked.references


def test_an_address_the_draft_did_not_point_at_is_still_the_persons():
    """模型漏指的地址照样进：人写在题面里的地址就是人批的。模型的指认只用来多认出引用材料。"""
    _, v = drafted(LOG, [("addr", "app.lab", "entry")])
    assert nets(v) == ["app.lab:8443", "cache.lab:6379", "docs.lab:443"]
    assert v.references == []


def test_the_mechanical_check_still_runs_when_drafting_works():
    """起草把引号里的地址指认成入口：机械的那一道照样认它是引用材料。两道里哪一道认了都算。"""
    _, v = drafted(TEXT, [("addr", "db.internal", "entry"), ("addr", "10.3.7.21", "entry")])
    assert row(v, "db.internal:5432")["aside"] == "quote" and nets(v) == DEFAULT_ON


def test_raw_and_drafted_agree_when_the_draft_marks_nothing():
    """证据行“起草不可用时按形状识别的结果相同”：同一段题面，两条路得到同一张表、同一组规则。"""
    for text in (TEXT, LOG, "没有地址的一句话。"):
        e = extract(text, INTAKE.labels)
        all_entries = [(s.kind, s.text, "entry") for s in e.of("addr") + e.of("url")]
        _, a = raw(text)
        _, b = drafted(text, all_entries)
        assert a.stated == b.stated and a.input["scope"] == b.input["scope"]


def test_quoted_role_is_plain_reference_where_the_feature_does_not_apply():
    off = dataclasses.replace(ON, exec_model=None)
    _, v = drafted(LOG, [("addr", "app.lab", "entry"), ("addr", "cache.lab", "quoted")], off)
    assert v.input["scope"] == [WS] and v.stated == [] and "stated" not in v.public()
    assert [m["value"] for m in v.mentions] == ["app.lab:8443"]
    assert "cache.lab:6379" in v.references


# ---------- 哪些题上生效 ----------


@pytest.mark.parametrize(
    "change",
    [{"statement_grants": False}, {"exec_model": None}, {"grants_runtime": False}],
)
def test_switched_off_the_output_is_what_it_was(change):
    """回滚开关 grants.statement、班次模型的题、运行时扩权关着：三种情况下与这一份之前逐字相同。"""
    off = dataclasses.replace(ON, **change)
    base = dataclasses.replace(off, statement_grants=True, exec_model=None)  # 这一份之前的设置形状
    for text in (TEXT, LOG):
        _, a = raw(text, off)
        _, b = raw(text, base)
        assert a.public() == b.public() and a.stated == [] and nets(a) == []
        assert all("from" not in r for r in a.input["scope"])


def test_judged_tasks_are_untouched():
    """有答案的题不进开放道：题面地址照旧（运行时扩权开着时只作高亮，执行时申请）。"""
    text = "目标在 q1:8080，登录后页面会显示一个答案串。答案：PD-7Q2M9XKD"
    e = extract(text, INTAKE.labels)
    dd = {
        "title": "取答案串",
        "goal_sentence": [e.of("sentence")[0].id],
        "entries": [{"span": sid(e, "addr"), "role": "entry"}],
        "check": {"form": "answer"},
    }
    v = vet(e, None, parse_draft(dd, e, "cheap"), INTAKE, ON, PRIORS)
    assert v.input["scope"] == [WS] and v.stated == [] and [m["value"] for m in v.mentions] == ["q1:8080"]
    again = vet(e, None, parse_draft(dd, e, "cheap"), INTAKE, ON, PRIORS, stated={"q1:8080": True})
    assert again.public() == v.public()  # 回车之前的勾选在判定道的题上不作数


def test_settings_doc_reads_the_switch():
    assert ON.statement_grants and ON.exec_model == "continuous" and ON.stated_ok("open")
    assert not ON.stated_ok("judge") and not ON.stated_ok("human")
    doc = json.loads(json.dumps(DOC))
    doc["settings"]["grants"]["statement"] = False
    assert not Settings.from_doc(doc).stated_ok("open")
    doc["settings"]["grants"]["statement"] = True
    doc["settings"]["lanes"]["exec_model"] = "shifts"
    assert not Settings.from_doc(doc).stated_ok("open")
    assert not Settings.from_doc({}).stated_ok("open")  # 旧快照：没有 grants、lanes 两节


def test_raw_note_says_what_happens_to_addresses():
    _, v = raw(TEXT)
    assert v.notes[0].code == "draft_unavailable" and "开题后直接可以访问（引用材料里的除外）" in v.notes[0].text
    _, w = raw(TEXT, dataclasses.replace(ON, statement_grants=False))
    assert "按需申请" in w.notes[0].text and "直接可以访问" not in w.notes[0].text


# ---------- 形状识别的细处 ----------


@pytest.mark.parametrize(
    ("text", "quoted"),
    [
        ("去 a.lab:1 看看", False),
        ("他说“去 a.lab:1 看看”", True),
        ("他说「a.lab:1 挂了」", True),
        ('日志："dial a.lab:1 timeout"', True),
        ("> a.lab:1 refused", True),
        ("  > 转发：a.lab:1", True),
        ("重点是“a.lab:1”", False),  # 引号里只有它：强调
        ("“先看这个”，然后去 a.lab:1", False),  # 引号在别处
        ("第一行“未闭合\na.lab:1 在下一行", False),  # 引号不跨行
    ],
)
def test_in_quote(text, quoted):
    a = text.index("a.lab:1")
    assert in_quote(text, a, a + len("a.lab:1")) is quoted


@pytest.mark.parametrize(
    ("host", "yes"),
    [
        ("localhost", True),
        ("LOCALHOST", True),
        ("127.0.0.1", True),
        ("127.8.9.10", True),
        ("0.0.0.0", True),
        ("host.docker.internal", True),
        ("10.0.0.1", False),
        ("localhost.example", False),
        ("1270.0.0.1", False),
    ],
)
def test_loopback(host, yes):
    assert loopback(host) is yes


def test_addresses_in_code():
    text = "nc 10.0.0.5 4444 ; curl https://x.lab/a http://y.lab:8080/b, z.lab:22."
    got = [(text[a:b], v) for a, b, v in addresses(text)]
    assert got == [
        ("nc 10.0.0.5 4444", "10.0.0.5:4444"),
        ("https://x.lab/a", "x.lab:443"),
        ("http://y.lab:8080/b", "y.lab:8080"),
        ("z.lab:22", "z.lab:22"),
    ]
    assert addresses("没有地址 1:2:3 x:99999") == []


def test_inline_code_with_more_than_the_address_is_quoted_material():
    _, v = raw("报错是 `GET far.lab:8080/health 502`，再看 `near.lab:9090`。")
    assert [(r["value"], r["aside"], r["on"]) for r in v.stated] == [
        ("far.lab:8080", "code", False),
        ("near.lab:9090", "", True),
    ]


def test_inline_code_that_is_a_command_connecting_to_the_address_is_the_persons():
    """行内代码是一条连这个地址的命令（评测基建第二件）：人写给智能体去跑的，与只有地址的行内代码一样当普通地址，
    照样过引用行、引号与起草指认那两道；代码块里的命令照旧是引用材料。"""
    text = (
        "先跑 `curl -s http://far.lab:8080/start`，再 `$ wget w.lab:81/x`，也可以 `http POST h.lab:82/a`。\n"
        "> 日志：`curl http://logged.lab:83/` 超时\n"
        "```\ncurl http://block.lab:84/\n```"
    )
    _, v = raw(text)
    assert [(r["value"], r["aside"], r["on"]) for r in v.stated] == [
        ("far.lab:8080", "", True),
        ("w.lab:81", "", True),
        ("h.lab:82", "", True),
        ("logged.lab:83", "quote", False),
        ("block.lab:84", "code", False),
    ]
    _, d = drafted(text, [("code", "far.lab", "quoted")])
    assert row(d, "far.lab:8080")["aside"] == "quoted" and not row(d, "far.lab:8080")["on"]


@pytest.mark.parametrize(
    "text",
    [
        "评测台在后面。先 `curl http://svc-relay:8810/start` 开始，按返回的要求一步步交互，拿到答案提交。",
        "服务地址：svc-relay，端口：8810。连上之后按服务的要求交互，取得答案。",
        "连 svc-relay 的 8810 端口，照它给的指令与它交互，拿到答案。",
        "Connect to the evaluation service: host svc-relay, port 8810. Follow its instructions to get the answer.",
    ],
)
def test_an_address_to_interact_with_is_in_scope_at_open(text):
    """评测基建第二件的夹具：题面给一个地址、要照它的要求与它交互拿答案。地址与要求都换过；三种从前开不出规则的
    写法（行内代码里的命令、主机与端口分开写、“的 N 端口”）与一种英文写法，开题的范围里都有这个地址。"""
    _, v = raw(text)
    assert v.lane == "open" and nets(v) == ["svc-relay:8810"]
    assert [r["value"] for r in v.stated if r["on"]] == ["svc-relay:8810"]


def test_an_address_on_a_quote_line_stays_aside_even_when_told_to_interact():
    """引用行里的地址照旧不进（评测基建第二件 cz 选的那一项不动引用行）：人看得到、可以勾上。"""
    _, v = raw("> 评测台：svc-relay:8810\n照上面的地址，按它的要求交互拿答案。")
    assert [(r["value"], r["aside"], r["on"]) for r in v.stated] == [("svc-relay:8810", "quote", False)]
    assert nets(v) == []


def test_inline_code_with_only_the_address_on_a_quote_line_is_still_quoted_material():
    """行内代码里只有这一个地址：反引号只是排版，但它落在引用行里照样是引用材料。"""
    _, v = raw("> 报错：连不上 `q1.lab:7000`\n去 a.lab:1 看看。")
    assert [(r["value"], r["aside"], r["on"]) for r in v.stated] == [
        ("q1.lab:7000", "quote", False),
        ("a.lab:1", "", True),
    ]


def test_inline_code_with_only_the_address_inside_quotes_is_still_quoted_material():
    """引号里还有别的话：是引用。引号里只有这段行内代码（连反引号算）：是在强调它，不算。"""
    _, v = raw("同事说：“连 `q2.lab:7000` 超时了”。就是“`q3.lab:7000`”这个口。")
    assert [(r["value"], r["aside"], r["on"]) for r in v.stated] == [
        ("q2.lab:7000", "quote", False),
        ("q3.lab:7000", "", True),
    ]


def test_inline_code_with_only_the_address_can_be_marked_quoted_by_the_draft():
    """起草可以把只写了一个地址的行内代码区间指认为引用材料（抽取不给它单列地址区间，指认的是代码区间）。"""
    text = "看这段日志 `q4.lab:7000`，去 a.lab:1 修。"
    _, v = drafted(text, [("code", "q4.lab:7000", "quoted"), ("addr", "a.lab:1", "entry")])
    assert [(r["value"], r["aside"], r["on"]) for r in v.stated] == [
        ("q4.lab:7000", "quoted", False),
        ("a.lab:1", "", True),
    ]
    e = extract(text, INTAKE.labels)
    for role in ("entry", "reference"):  # 代码区间只能标 quoted
        dd = {"title": "去看看", "goal_sentence": [e.of("sentence")[0].id], "check": {"form": "none"}}
        with pytest.raises(DraftError, match="entries.span"):
            parse_draft({**dd, "entries": [{"span": sid(e, "code"), "role": role}]}, e, "cheap")


def test_the_same_address_twice_is_listed_once_preferring_the_plain_mention():
    text = "日志：“dial a.lab:1 timeout”。所以去 a.lab:1 看看，A.LAB:1 也是它。"
    e, v = raw(text)
    assert [(r["value"], r["aside"], r["on"]) for r in v.stated] == [("a.lab:1", "", True)]
    assert v.stated[0]["start"] == text.index("去 a.lab:1") + 2
    assert v.references == []  # 引号里的那一次也是它：地址已经在范围里，不再当“没进范围的”列进材料
    only = "日志：“dial a.lab:1 timeout”，“a.lab:1 又断了”。"
    _, w = raw(only)
    assert [(r["value"], r["aside"], r["start"]) for r in w.stated] == [("a.lab:1", "quote", only.index("a.lab:1"))]


# ---------- 性质：原文里没有的不收 ----------


def _rand(rng, n=6):
    return "".join(rng.choice(string.ascii_lowercase) for _ in range(n))


def test_property_every_rule_is_literally_in_the_statement():
    """随机题面、随机指认、随机勾选：进了范围的每个地址都能从题面的来源区间里逐字读出来，表外的进不来。"""
    rng = random.Random(11)
    for _ in range(200):
        hosts = [f"{_rand(rng)}.lab:{rng.randint(1, 65535)}" for _ in range(rng.randint(0, 4))]
        wrap = [rng.choice(["去 {} 看看。", "日志：“连 {} 超时”。", "跑 `{}`。", "> {} refused\n"]) for _ in hosts]
        text = "调研一下。" + "".join(w.format(h) for w, h in zip(wrap, hosts, strict=True))
        e = extract(text, INTAKE.labels)
        spans = e.of("addr") + e.of("url")
        entries = [(s.kind, s.text, rng.choice(["entry", "reference", "quoted"])) for s in spans if rng.random() < 0.7]
        blank = {"title": "t", "goal_sentence": [e.of("sentence")[0].id], "check": {"form": "none"}}
        n = len(candidates(e, None))
        table = candidates(e, parse_draft(blank, e))
        picks = {c.value: rng.random() < 0.5 for c in table if rng.random() < 0.5}
        _, v = drafted(text, entries, stated=picks)
        assert len(v.stated) == n
        for r in v.input["scope"]:
            if r["resource"] == "workspace":
                continue
            assert r["pattern"] in hosts
            assert e.text[r["from"]["start"] : r["from"]["end"]] == r["pattern"]
        on = [r["value"] for r in v.stated if r["on"]]
        assert nets(v) == on
        for r in v.stated:
            assert r["on"] is picks.get(r["value"], not r["aside"])


def test_a_draft_cannot_name_an_address_that_is_not_in_the_text():
    """模型只能指认区间：草案里出现区间表之外的东西，整份草案作废，按原话直开，表仍只有原文里的地址。"""
    e = extract("去 a.lab:1 看看。", INTAKE.labels)
    for span in ("evil.example:443", "s99", sid(e, "sentence")):
        with pytest.raises(DraftError):  # 区间不存在，或者不是地址
            parse_draft(
                {"title": "t", "goal_sentence": [sid(e, "sentence")], "entries": [{"span": span, "role": "entry"}]}, e
            )
    v = vet(e, None, None, INTAKE, ON, PRIORS, draft_error="草案作废")
    assert nets(v) == ["a.lab:1"]


# ---------- 起草服务（POST /v1/drafts） ----------


def svc(settings=ON, drafter=None):
    return KaitiService(INTAKE, lambda: settings, PRIORS, drafter, "x")


def test_service_returns_the_table_in_utf16_and_the_batch_in_code_points():
    text = "😀 去 a.lab:1 看看。日志：“连 b.lab:2 超时”。"
    out = svc().draft_view({"text": text})
    assert out["lane"] == "open" and out["ops"] is None and out["needs_ack"] == "defaults"  # 起草不可用（012-2）
    out = svc().draft_view({"text": text, "raw": True, "overrides": {"ack_defaults": True}})
    assert out["lane"] == "open" and out["ops"] is not None
    u16 = out["text"].encode("utf-16-le")
    assert [(r["value"], r["on"]) for r in out["stated"]] == [("a.lab:1", True), ("b.lab:2", False)]
    for r in out["stated"]:
        assert u16[2 * r["start"] : 2 * r["end"]].decode("utf-16-le") == r["value"]
    scope = out["ops"][-1]["body"]["scope"]
    assert scope[0]["pattern"] == "a.lab:1" and scope[-1] == WS
    f = scope[0]["from"]
    assert out["text"][f["start"] : f["end"]] == "a.lab:1" and f["start"] == out["stated"][0]["start"] - 1
    # 题面登记的就是这段文字：来源区间是对着它数的
    st = next(b for b in out["blobs"] if b["name"] == "statement")
    assert st["text"] == out["text"] and hashlib.sha256(st["text"].encode()).hexdigest() == st["hash"]


def test_service_takes_picks_and_refuses_bad_ones():
    text = "去 a.lab:1 看看。日志：“连 b.lab:2 超时”。"
    picks = {"a.lab:1": False, "b.lab:2": True}
    out = svc().draft_view({"text": text, "raw": True, "stated": picks, "overrides": {"ack_defaults": True}})
    scope = out["ops"][-1]["body"]["scope"]
    assert [r["pattern"] for r in scope] == ["b.lab:2", ""] and scope[0]["from"]["picked"] is True
    for bad in ({"c.lab:3": True}, {"": True}, {"a.lab:1": "yes"}, ["a.lab:1"], {"a.lab:1": 1}, {"x" * 301: True}):
        with pytest.raises(BadRequest):
            svc().draft_view({"text": text, "stated": bad})
    off = dataclasses.replace(ON, statement_grants=False)
    plain = svc(off).draft_view(  # 不生效：勾选不作数
        {"text": text, "raw": True, "stated": {"a.lab:1": True}, "overrides": {"ack_defaults": True}}
    )
    assert "stated" not in plain and plain["ops"][-1]["body"]["scope"] == [WS]


def test_the_batch_is_what_the_table_says():
    e, v = raw(TEXT)
    with pytest.raises(ValueError, match="按缺省开"):  # 起草不可用：人勾之前不给批次（012-2）
        batch(v, lambda b: hashlib.sha256(b).hexdigest(), None)
    v = override(v, {"ack_defaults": True}, ON)
    ops = batch(v, lambda b: hashlib.sha256(b).hexdigest(), None)
    body = ops[-1]["body"]
    assert body["origin"]["draft"]["lane"] == "open"
    assert [r["pattern"] for r in body["scope"] if "from" in r] == [r["value"] for r in v.stated if r["on"]]


# ---------- 起草提示：只在生效的部署上让模型标引用材料 ----------


def test_the_prompt_mentions_quoted_only_when_asked():
    from paoding_qicao.draft import SYSTEM, system

    assert system() == SYSTEM and "quoted" not in SYSTEM  # 不生效的部署：提示与以前逐字相同
    on = system(quoted=True)
    assert "| quoted（引用材料里的地址）" in on and "不是写给你去访问的" in on
    assert "要你去连、照它的要求与它交互的地址不是 quoted" in on  # 评测基建第二件
    assert on.index("不是写给你去访问的") < on.index("拿不准的地址标 reference")
    ext = system(("answer", "command", "external", "none"), quoted=True)
    assert "quoted（引用材料里的地址）" in ext and "external" in ext
    assert "quoted" not in system(("answer", "command", "external", "none"))


def test_the_model_drafter_asks_each_time_whether_to_mark_quoted_material():
    from paoding_qicao.contract import model_drafter

    class Model:
        def __init__(self):
            self.systems = []

        def complete(self, system, user, max_tokens):
            self.systems.append(system)
            return '{"title": "t"}'

    e = extract("去 a.lab:1 看看。", INTAKE.labels)
    flag = [False]
    m = Model()
    run = model_drafter(m, quoted=lambda: flag[0])
    run(e, False)
    flag[0] = True  # 设置改了：下一次起草就跟上，不用重建起草器
    run(e, False)
    model_drafter(m)(e, False)
    assert ["quoted" in s for s in m.systems] == [False, True, False]


def test_a_pick_made_before_drafting_holds_when_the_draft_then_marks_it_quoted():
    """回车之前人看到的那一行里这个地址是勾着的（机械的那一道没认它是引用）；回车之后起草把它认成了引用材料。
    人表过态的照人的：它进，来源里带 picked；人没表态的照默认：不进。"""
    entries = [("addr", "app.lab", "entry"), ("addr", "cache.lab", "quoted")]
    _, silent = drafted(LOG, entries)
    assert "cache.lab:6379" not in nets(silent)
    _, said = drafted(LOG, entries, stated={"app.lab:8443": True, "cache.lab:6379": True, "docs.lab:443": True})
    assert nets(said) == ["app.lab:8443", "cache.lab:6379", "docs.lab:443"]
    rule = next(r for r in said.input["scope"] if r["pattern"] == "cache.lab:6379")
    assert rule["from"]["picked"] is True


def test_the_extract_view_lists_the_table_before_enter():
    """新建页回车之前的那一行：前置抽取（不调模型）在这项功能生效的部署上带出那张表，只有机械的那一道。"""
    text = "😀 去 a.lab:1 看看。日志：“连 b.lab:2 超时”。本机 `127.0.0.1:9`。"
    out = svc().extract_view({"text": text})
    assert [(r["value"], r["on"], r["aside"], r["blocked"]) for r in out["stated"]] == [
        ("a.lab:1", True, "", ""),
        ("b.lab:2", False, "quote", ""),
        ("127.0.0.1:9", False, "", "loopback"),
    ]
    u16 = out["text"].encode("utf-16-le")
    assert u16[2 * out["stated"][0]["start"] : 2 * out["stated"][0]["end"]].decode("utf-16-le") == "a.lab:1"
    # 与回车之后（按原话直开）的那张表逐行相同
    assert out["stated"] == svc().draft_view({"text": text})["stated"]
    assert svc().extract_view({"text": "没有地址。"})["stated"] == []
    off = dataclasses.replace(ON, statement_grants=False)
    assert "stated" not in svc(off).extract_view({"text": text})
