"""pd kaiti：一句话开题（确认道、开放道；零确认开关不放行）与 pd close。"""

import hashlib
import io
import json

from paoding_pd.cli import Local, main
from paoding_qicao.contract import extract

T1 = (
    "练习题：目标在 q1:8080，是个登录页，登录后页面会显示一个答案串，把它交出来写进 answer.txt。"
    "只许访问这个地址，半小时内搞定。答案：PD-7Q2M9XKD"
)


def _draft_for(text, form="answer"):
    e = extract(text, ["答案"])
    sid = lambda k: next(s.id for s in e.spans if s.kind == k)  # noqa: E731
    d = {"title": "取得登录后的答案串", "goal_sentence": [sid("sentence")], "check": {"form": form}}
    if e.of("addr"):
        d["entries"] = [{"span": sid("addr"), "role": "entry"}]
    if e.of("duration"):
        d["deadline"] = sid("duration")
    return d


class Model:
    def __init__(self, out):
        self.out = out

    def complete(self, system, user, max_tokens):
        return json.dumps(self.out, ensure_ascii=False)


def pd(home, *args, read=lambda _: "", model=None):
    buf = io.StringIO()
    code = main(["--home", str(home), *args], out=buf, read=read, model=model)
    return code, buf.getvalue()


def test_confirm_lane_opens_with_sealed_answer(tmp_path):
    code, out = pd(tmp_path, "kaiti", T1, model=Model(_draft_for(T1)))
    assert code == 0, out
    assert "确认道" in out and "练习道候选" not in out and "PD-7Q2M9XKD" not in out  # 没有风险表：r2，不是候选
    local = Local(tmp_path, {"kind": "human", "id": "cz"})
    (pid,) = local.graph.state["problems"]
    p = local.graph.state["problems"][pid]
    check = p["goal"]["check"]
    assert check["judge_id"] == "exact_match" and len(check["sealed"]) == 1
    ref = check["sealed"][0]
    key = tmp_path / "vault" / ref["vault"]
    content, salt = key.read_bytes(), key.with_name(key.name + ".salt").read_bytes()
    assert content == b"PD-7Q2M9XKD" and hashlib.sha256(salt + content).hexdigest() == ref["digest"]
    assert p["scope"] == [{"resource": "net", "pattern": "q1:8080", "actions": ["connect"], "risk": "r2"}]
    assert p["budget"]["wall_s"] == 1800
    stmt = local.graph.state["artifacts"][p["origin"]["statement_ref"]]
    assert b"PD-7Q2M9XKD" not in local.blobs.get(stmt["hash"])
    for blob in (tmp_path / "blobs").rglob("*"):
        if blob.is_file():
            assert b"PD-7Q2M9XKD" not in blob.read_bytes()


def test_settings_risk_table_and_draft_file(tmp_path):
    settings = {"settings": {"risk": [{"resource": "net", "pattern": "q*:*", "actions": ["connect"], "risk": "r0"}]}}
    (tmp_path / "s.json").write_text(json.dumps(settings))
    (tmp_path / "d.json").write_text(json.dumps(_draft_for(T1), ensure_ascii=False))
    code, out = pd(
        tmp_path / "h",
        "kaiti",
        T1,
        "--settings",
        str(tmp_path / "s.json"),
        "--draft-file",
        str(tmp_path / "d.json"),
        "--yes",
    )
    assert code == 0, out
    local = Local(tmp_path / "h", {"kind": "human", "id": "cz"})
    (p,) = local.graph.state["problems"].values()
    assert p["scope"][0]["risk"] == "r0" and p["profile"]["reversibility"] == "r0"


def test_refuse_and_decline_open_nothing(tmp_path):
    text = "帮我调研一下主流的智能体框架，写一份对比。"
    code, out = pd(tmp_path, "kaiti", text, "--strict", model=Model(_draft_for(text, "none")))
    assert code == 3 and "为什么不开" in out and "不加 --strict 就按开放道去做" in out
    code, out = pd(tmp_path, "kaiti", T1, model=Model(_draft_for(T1)), read=lambda _: "n")
    assert code == 1 and "已放弃" in out
    assert not Local(tmp_path, {"kind": "human", "id": "cz"}).graph.state["problems"]


def test_bad_model_output_refuses(tmp_path):
    code, out = pd(tmp_path, "kaiti", T1, model=Model({"title": "x", "scope": ["evil:1"]}))
    assert code == 3 and "起草结果不可用" in out


def test_no_model_configured(tmp_path, monkeypatch):
    for k in ("PD_DRAFT_URL", "PD_DRAFT_TOKEN", "PD_DRAFT_MODEL"):
        monkeypatch.delenv(k, raising=False)
    code, out = pd(tmp_path, "kaiti", T1)
    assert code == 2 and "没有起草模型" in out


def test_open_lane_opens_without_a_card_then_delivers_and_closes(tmp_path):
    """open-lane §11 第一步：今天被拒的那句话，命令行直接开（不问回车）；pd status 看交付；pd close 带反馈关题。"""
    text = "帮我调研一下主流的智能体框架，写一份对比。"
    asked = []
    code, out = pd(
        tmp_path, "kaiti", text, model=Model(_draft_for(text, "none")), read=lambda q: asked.append(q) or "n"
    )
    assert code == 0 and asked == [] and "开放道" in out, out
    local = Local(tmp_path, {"kind": "human", "id": "cz"})
    (pid,) = local.graph.state["problems"]
    assert local.graph.state["problems"][pid]["goal"]["accept"] == "open"
    code, out = pd(tmp_path, "status", pid)
    assert "开放道：不登记判据" in out and "交付：还没有" in out and "自述（未经判定）" in out
    # 一个求解会话交付（司南领租约，会话令牌提交 deliver）
    g = local.graph
    g.tokens.issue({"kind": "sinan", "id": "sn1"}, "tok-sn")
    lease = {"kind": "solve", "holder": "sn1", "reserve": {"usd_milli": 100, "wall_s": 60}, "ttl_s": 60}
    lid = g.submit("tok-sn", pid, "l1", [{"op": "lease", "body": lease}])["results"][0]["id"]
    g.tokens.issue({"kind": "adapter", "id": "ad1", "session": lid, "role": "solve"}, "tok-s")
    data = b"LangGraph vs AutoGen ..."
    ans = {"hash": local.blobs.put(data), "size": len(data), "media_type": "text/plain", "class": "authored"}
    out = g.submit(
        "tok-s",
        pid,
        "d1",
        [
            {"op": "register_artifact", "body": ans},
            {"op": "deliver", "body": {"outcome": "partial", "answer": "$0", "unverified": ["没跑基准"]}},
        ],
    )
    assert out["ok"], out
    code, out = pd(tmp_path, "status", pid)
    assert "部分完成；未经判定" in out and "未验证：没跑基准" in out
    code, out = pd(tmp_path, "close", pid, "--feedback", "adopted", "--yes")
    assert code == 0 and "delivered（已交付，未经判定；已采纳）" in out, out
    code, out = pd(tmp_path, "close", pid, "--yes")
    assert code == 1 and "已关" in out


def test_close_feedback_only_for_open_lane(tmp_path):
    pd(tmp_path, "kaiti", T1, "--yes", model=Model(_draft_for(T1)))
    (pid,) = Local(tmp_path, {"kind": "human", "id": "cz"}).graph.state["problems"]
    code, out = pd(tmp_path, "close", pid, "--feedback", "adopted", "--yes")
    assert code == 2 and "只用于开放道" in out


def test_follow_up_and_halt_on_the_open_lane(tmp_path):
    """地图 Q31、Q20：交付之后 pd follow-up 追问，pd status 列出追问；pd halt 叫停；严格道的题两者都被拒。"""
    text = "帮我调研一下主流的智能体框架，写一份对比。"
    pd(tmp_path, "kaiti", text, model=Model(_draft_for(text, "none")))
    local = Local(tmp_path, {"kind": "human", "id": "cz"})
    (pid,) = local.graph.state["problems"]
    code, out = pd(tmp_path, "follow-up", pid, "再加一个框架")
    assert code == 1 and "conflict" in out  # 还没交付
    g = local.graph
    g.tokens.issue({"kind": "sinan", "id": "sn1"}, "tok-sn")
    lease = {"kind": "solve", "holder": "sn1", "reserve": {"usd_milli": 100, "wall_s": 60}, "ttl_s": 60}
    lid = g.submit("tok-sn", pid, "l1", [{"op": "lease", "body": lease}])["results"][0]["id"]
    g.tokens.issue({"kind": "adapter", "id": "ad1", "session": lid, "role": "solve"}, "tok-s")
    data = b"LangGraph vs AutoGen ..."
    ans = {"hash": local.blobs.put(data), "size": len(data), "media_type": "text/plain", "class": "authored"}
    cost = {"task_id": lid, "source": "proxy", "usd_milli": 40, "wall_s": 0, "price_table": "t"}
    out = g.submit(
        "tok-s",
        pid,
        "d1",
        [
            {"op": "register_artifact", "body": ans},
            {"op": "deliver", "body": {"outcome": "answered", "answer": "$0"}},
            {"op": "cost", "body": cost},
            {"op": "release", "body": {"lease": lid, "outcome": "done"}},
        ],
    )
    assert out["ok"], out
    code, out = pd(tmp_path, "follow-up", pid, "再加一个框架", "--add-tokens", "1000")
    assert code == 1 and "budget_add_tokens" in out, out  # 送到了内核：这道题没设 token 上限，无处可加
    code, out = pd(tmp_path, "follow-up", pid, "再加一个框架")
    assert code == 0 and "已追问" in out, out
    code, out = pd(tmp_path, "status", pid)
    assert "追问 u_" in out and "再加一个框架" in out and f"会话 {lid} solve 花 40 毫美元" in out, out
    code, out = pd(tmp_path, "halt", pid, "--reason", "先这样")
    assert code == 0 and "已叫停" in out
    code, out = pd(tmp_path, "halt", pid)
    assert code == 1 and "conflict" in out
    code, out = pd(tmp_path, "readings")  # 地图 Q35：开放道读数单独成表
    assert code == 0 and "开放道 1 题" in out and "交付 1 次：完整回答 1" in out and "每次交付 40 毫美元" in out, out
    assert "采纳率 —" in out


def test_follow_up_and_halt_refused_on_the_strict_lane(tmp_path):
    pd(tmp_path, "kaiti", T1, "--yes", model=Model(_draft_for(T1)))
    (pid,) = Local(tmp_path, {"kind": "human", "id": "cz"}).graph.state["problems"]
    assert pd(tmp_path, "halt", pid)[0] == 1
    code, out = pd(tmp_path, "follow-up", pid, "再看看")
    assert code == 1 and "forbidden_op" in out


SVC = "看看 svc.lab:8443 返回什么，写一份说明。"


def _open_with(tmp_path, *flags, statement=None):
    """设置文件里题面地址开题即批的四个条件都成立：运行时扩权、做完模型、会进开放道、grants.statement 没关
    （或按给的 statement）。"""
    grants = {"runtime": True, "auto": {"practice": False}, **({} if statement is None else {"statement": statement})}
    tmp_path.mkdir(parents=True, exist_ok=True)
    s = tmp_path / "s.json"
    # 题面地址按风险表定档。体质修炼 007 起班次模型的开放道题拒高于 r1 的规则；这份测试的图服务没有接设置文件的
    # lanes（题体没有 exec_model，是班次模型），未命中记 r2 的题面地址会在开题被拒，所以给它记 r1
    s.write_text(
        json.dumps(
            {
                "settings": {
                    "grants": grants,
                    "lanes": {"exec_model": "continuous"},
                    "risk": [{"resource": "net", "pattern": "svc.lab:8443", "actions": ["connect"], "risk": "r1"}],
                }
            }
        )
    )
    home = tmp_path / "h"
    code, out = pd(home, "kaiti", SVC, "--settings", str(s), *flags, model=Model(_draft_for(SVC, "none")))
    assert code == 0 and "开放道" in out, out
    (p,) = Local(home, {"kind": "human", "id": "cz"}).graph.state["problems"].values()
    return p


def test_without_the_flag_the_address_in_the_statement_is_not_granted_at_open(tmp_path):
    """题面地址开题即批缺省不批（cz 2026-12-06，变更表 006 的 16.3）：本机这条路不知道部署有没有执行层。
    设置文件里四个条件都成立也不批，开题零出站。"""
    p = _open_with(tmp_path)
    assert [r["resource"] for r in p["scope"]] == ["workspace"]


def test_with_the_flag_the_settings_file_decides(tmp_path):
    """给了 --statement-grants 才按设置文件说话：开着时题面里的地址进授权范围，带出自题面的哪里；
    grants.statement 写 false 时照旧不批。"""
    p = _open_with(tmp_path / "on", "--statement-grants")
    net = [r for r in p["scope"] if r["resource"] == "net"]
    assert [r["pattern"] for r in net] == ["svc.lab:8443"] and "from" in net[0]
    p = _open_with(tmp_path / "off", "--statement-grants", statement=False)
    assert [r["resource"] for r in p["scope"]] == ["workspace"]


class Down:
    def complete(self, system, user, max_tokens):
        raise OSError("起草模型连不上")


def test_unattended_goes_into_the_open_prefs(tmp_path):
    """体质修炼 013：--unattended 把无人值守写进开题的 prefs，内核据它拒要等的求助；不加照旧没有这一项。"""
    text = "帮我调研一下主流的智能体框架，写一份对比，预算 3 美元。"
    code, out = pd(tmp_path, "kaiti", text, "--yes-defaults", "--unattended", model=Down())
    assert code == 0 and "开放道" in out, out
    local = Local(tmp_path, {"kind": "human", "id": "cz"})
    (p,) = local.graph.state["problems"].values()
    assert p["prefs"] == {"unattended": True}
    code, out = pd(tmp_path / "b", "kaiti", text, "--yes-defaults", model=Down())
    assert code == 0, out
    (q,) = Local(tmp_path / "b", {"kind": "human", "id": "cz"}).graph.state["problems"].values()
    assert "prefs" not in q


def test_raw_draft_needs_yes_defaults(tmp_path):
    """体质修炼 012-2：起草不可用时不按缺省悄悄开题（第三轮预检脚本照缺省开过一次）；加 --yes-defaults 才开，
    出处账记“人”。题面写明是预算的那一处照原文取（012-1）。"""
    text = "帮我调研一下主流的智能体框架，写一份对比，预算 3 美元。"
    code, out = pd(tmp_path, "kaiti", text, "--yes", model=Down())
    assert code == 3 and "--yes-defaults" in out and "按缺省开" in out, out
    local = Local(tmp_path, {"kind": "human", "id": "cz"})
    assert not local.graph.state["problems"]
    code, out = pd(tmp_path, "kaiti", text, "--yes-defaults", model=Down())
    assert code == 0 and "开放道" in out, out
    local = Local(tmp_path, {"kind": "human", "id": "cz"})
    (p,) = local.graph.state["problems"].values()
    assert p["goal"]["accept"] == "open" and p["budget"]["usd_milli"] == 3000
