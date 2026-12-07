// 方案分析界面（docs/design/engine-ui）：纯函数、路由，以及在假后端上回放引擎真跑的产物——列表、详情、三次确认、候选方案、待你处理。
import { cleanup, fireEvent, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { hrefOf, parseRoute, type Route } from "../src/app/router";
import { budgetAdd, decisionLine, emptyG2, emptyG3, essenceFields, g1Block, g1Problems, g2Block, g2FromDecision, g2Problems, g3Block, g3FromDecision, g3Next, g3Problems, plain, stateOf, stepper } from "../src/model/analysis";
import { Analyses, Analysis } from "../src/pages/Analyses";
import { Candidates } from "../src/pages/Candidates";
import { Inbox } from "../src/pages/Inbox";
import { navOf } from "../src/shell/AppShell";
import type { AnalysisDetail } from "../src/api/analysis-types";
import { createApi } from "../src/api/client";
import { renderWith, rig } from "./helpers";

afterEach(cleanup);
const $ = (c: ParentNode, sel: string) => c.querySelector<HTMLElement>(sel);
const DELTA = "p_fixture_delta_code";
const ALPHA = "p_fixture_alpha_code";
const GAMMA = "p_fixture_gamma_code";
const BETA = "p_fixture_beta_code";
const DRY = "p_fixture_delta_code.dry";
const DELTA_G2 = "p_fixture_delta_code.g2";
const DELTA_G3 = "p_fixture_delta_code.g3";
/** 界面上不该出现的内部名词（engine-ui §6 与 E-U4 的禁词）。 */
const INTERNAL = /闸点|试算|遮蔽视图|火位|新火|定阶|常设留出|火意|功法|异火|炼档|体质|识火|萃意|入位|本火|新生维|A′|B′|A°/;
/** 页面上给人读的字：折叠的“原文”是引擎的解析格式（关键字原样保留，E-U3），不算在内。 */
const readable = (el: HTMLElement) => {
  const c = el.cloneNode(true) as HTMLElement;
  c.querySelectorAll(".an-raw, [data-an-submitted] pre").forEach((x) => x.remove());
  return c.textContent ?? "";
};

describe("方案分析：纯函数", () => {
  it("决定块照引擎 decision.render 的顺序与写法：选、排除（带理由）、改、备注", () => {
    const order = ["C1", "C2", "C3"];
    const block = g1Block(order, { pick: ["C2", "C1", "C3"], exclude: { C3: "已在待办里" }, title: { C2: "分阶段验收" }, note: "先看压缩" });
    expect(block).toBe("【决定 v1】闸点 1\n选：C1，C2\n排除：C3（已在待办里）\n改：C2.title = 分阶段验收\n备注：先看压缩");
    expect(g1Block(order, { pick: [], exclude: {}, title: {}, note: "" })).toBe("【决定 v1】闸点 1\n选：无");
  });

  it("理由、标题、备注里会打断解析的字符被换掉，不会多出一行或一个候选", () => {
    const block = g1Block(["C1", "C2"], { pick: ["C1"], exclude: { C2: "重复（见 C1）；不做\n下一行" }, title: { C1: "新名\n选：C9" }, note: "a\nb" });
    expect(block.split("\n")).toHaveLength(5);
    expect(block).toContain("排除：C2（重复〔见 C1〕，不做 下一行）");
    expect(block).toContain("改：C1.title = 新名 选：C9");
  });

  it("提交前还差什么、追加预算的换算", () => {
    expect(g1Problems(["C1"], { pick: [], exclude: {}, title: {}, note: "" })).toEqual(["至少选一个候选"]);
    expect(g1Problems(["C1", "C2"], { pick: ["C1"], exclude: { C2: " " }, title: { C1: "" }, note: "" })).toEqual(["C2 的排除理由没写", "C1 的新标题是空的"]);
    expect(budgetAdd("")).toBe(0);
    expect(budgetAdd("2.5")).toBe(2500);
    expect(budgetAdd("101")).toBeNull();
    expect(budgetAdd("-1")).toBeNull();
  });

  it("引擎自由文本里的内部名词换成常规词", () => {
    expect(plain("请在下列候选中挑选（闸点 1）")).toBe("请在下列候选中挑选（第 1 次确认）");
    expect(plain("体质改动预计为 0；已在异火榜 Y-002；剖面 h4.compress = 0；能力剖面不变")).toBe("内核改动预计为 0；已在候选方案 Y-002；能力剖面 h4.compress = 0；能力剖面不变");
    expect(plain("请逐个确认火意")).toBe("请逐个确认核心机制");
  });

  it("状态与十步进度条：停在确认点是琥珀，提交后是蓝", () => {
    expect(stateOf({ step: "G1", mode: "formal", waiting: { gate: "G1", deliver_seq: 1, submitted: false } })).toMatchObject({ tone: "need", word: "待你确认 · 第 1 次" });
    expect(stateOf({ step: "G1", mode: "formal", waiting: { gate: "G1", deliver_seq: 1, submitted: true } }).tone).toBe("live");
    expect(stateOf({ step: "S3", mode: "formal", waiting: null })).toMatchObject({ tone: "live", word: "发现中" });
    const s = stepper("G1", true);
    expect(s.map((x) => x.cls)).toEqual(["done", "done", "done", "done", "wait", "", "", "", "", ""]);
    expect(stepper("done", false).every((x) => x.cls === "done")).toBe(true);
    // 预评估不停在确认点、也不交接：这四格画成跳过
    expect(stepper("done", false, "dry_run").map((x) => x.cls)).toEqual(["done", "done", "done", "done", "skip", "done", "skip", "done", "skip", "skip"]);
    expect(stateOf({ step: "G3", mode: "formal", waiting: { gate: "G3", deliver_seq: 5, submitted: false } }).word).toBe("待你确认 · 第 3 次");
    expect(stateOf({ step: "done", mode: "dry_run", waiting: null }).word).toBe("报告已出");
  });

  it("每次确认里定了什么，一句话说清（三种确认的栏都认）", () => {
    expect(decisionLine({ v: 1, gate: "G1", pick: ["C1", "C2"], exclude: [{ candidate: "C3", why: "重复" }], note: "先看压缩" })).toBe("选 C1、C2；排除 C3（重复）；备注：先看压缩");
    expect(decisionLine({ v: 1, gate: "G2", confirm: ["C1"], back: ["C2"], drop: [] })).toBe("确认 C1；退回 C2");
    expect(decisionLine({ v: 1, gate: "G3", to_implementation: ["C1", "C2"], hold: [{ candidate: "C3", why: "等 C2 定论后再看" }], library_import: true })).toBe("交实现线 C1、C2；搁置 C3（等 C2 定论后再看）；报告存入资料库");
    expect(decisionLine({ v: 1, gate: "G3", to_implementation: [], back: ["闸点2"] })).toBe("交实现线 无；退回 第 2 次确认");
    expect(plain("火位锁；遮蔽视图；新火；定阶；常设留出")).toBe("模块槽占用；去来源视图；新模块；定版；固定留出集");
  });

  it("第 2 次确认的决定块照引擎 decision.render：确认、改（按栏目顺序）、退回、放弃、备注一行", () => {
    const masked = { statement: "阶段完成点要引用留档", premises: [{ id: "p1", statement: "能写成检查", holds_here: "partial", why: "原因", replaced_by: "记为无执行确认" }], fusion: { statement: "融合", emergent: [] } };
    const fields = { C1: essenceFields(masked), C2: essenceFields(masked), C3: essenceFields(masked) };
    const ids = ["C1", "C2", "C3"];
    const c = { ...emptyG2(), fate: { C1: "confirm", C2: "back", C3: "drop" } as const, why: { C2: "三稿分歧太大", C3: "与 C2 重复" },
      edit: { "C1.essence.premises.0.why": "开放道的题常没有可执行检查", "C1.essence.statement": "阶段完成点要引用留档才算确认", "C2.essence.statement": "退回的不提交" }, note: "先看 C1" };
    // 与 tests/integration/test_analysis_endpoints.py 的 test_ui_gate_2_block_is_what_the_engine_renders 同形
    expect(g2Block(ids, c, fields)).toBe("【决定 v1】闸点 2\n确认：C1\n改：C1.essence.statement = 阶段完成点要引用留档才算确认\n改：C1.essence.premises.0.why = 开放道的题常没有可执行检查\n退回：C2\n放弃：C3\n备注：退回 C2：三稿分歧太大；放弃 C3：与 C2 重复；先看 C1");
    expect(g2Block(ids, { ...emptyG2(), toG1: true, toG1Why: "候选要重挑", fate: { C1: "confirm" } }, fields)).toBe("【决定 v1】闸点 2\n退回：闸点1\n备注：退回第 1 次确认：候选要重挑");
    expect(g2Block(["C1"], { ...emptyG2(), fate: { C1: "confirm" } }, fields)).toBe("【决定 v1】闸点 2\n确认：C1\n退回：无\n放弃：无");
    // 理由与改的句子里会打断解析的字符被换掉：不多出一行
    const odd = g2Block(["C1", "C2"], { ...emptyG2(), fate: { C1: "confirm", C2: "drop" }, why: { C2: "重复；见\nC1" }, edit: { "C1.essence.statement": "新句\n改：C9.essence.statement = x" } }, fields);
    expect(odd.split("\n")).toHaveLength(6);
  });

  it("第 2 次确认还差什么：每个候选要有去向、退回放弃要写理由、提炼不出的不能确认、改的句子不空不超长", () => {
    const masked = { statement: "一句话", fusion: { statement: "融合", emergent: [] } };
    const fields = { C1: essenceFields(masked), C2: essenceFields(masked) };
    expect(g2Problems(["C1", "C2"], emptyG2(), fields)).toEqual(["C1 还没有决定", "C2 还没有决定"]);
    expect(g2Problems(["C1", "C2"], { ...emptyG2(), fate: { C1: "back", C2: "confirm" } }, fields, { C2: "缺 mechanism" })).toEqual(["C1 的退回理由没写", "C2 提炼不出，不能确认：请退回重做或放弃"]);
    expect(g2Problems(["C1"], { ...emptyG2(), fate: { C1: "confirm" }, edit: { "C1.essence.statement": "长".repeat(81) } }, fields)).toEqual(["C1 的“一句话”超过 80 字"]);
    expect(g2Problems(["C1"], { ...emptyG2(), fate: { C1: "confirm" }, edit: { "C1.essence.statement": " " } }, fields)).toEqual(["C1 的“一句话”改成了空的"]);
    expect(g2Problems(["C1"], { ...emptyG2(), toG1: true }, fields)).toEqual(["退回第 1 次确认的理由没写"]);
    expect(g2Problems(["C1"], { ...emptyG2(), toG1: true, toG1Why: "重挑" }, fields)).toEqual([]);
  });

  it("核心机制里能改的只是已有的文字栏；已提交的决定照原样回到卡片上", () => {
    const f = essenceFields({ statement: "s", mechanism: [{ step: 1, trigger: "t", input: "i", transform: "x", output: "o", primitives: ["门"] }], fusion: { statement: "f", emergent: [{ dim: "d", why_zero_B: "b", why_zero_A1: "a", measure: "run", gate: 1 }] } });
    expect(f.map((x) => x.path)).toEqual(["statement", "mechanism.0.trigger", "mechanism.0.input", "mechanism.0.transform", "mechanism.0.output", "fusion.statement", "fusion.emergent.0.why_zero_B", "fusion.emergent.0.why_zero_A1"]);
    const back = g2FromDecision({ v: 1, gate: "G2", confirm: ["C1"], back: ["C2"], drop: ["C3"], edit: [{ pointer: "C1.essence.statement", value: "新" }], note: "n" });
    expect(back.fate).toEqual({ C1: "confirm", C2: "back", C3: "drop" });
    expect(back.edit).toEqual({ "C1.essence.statement": "新" });
    expect(g2FromDecision({ v: 1, gate: "G2", back: ["闸点1"] }).toG1).toBe(true);
  });

  it("第 3 次确认的决定块照引擎 decision.render：交实现线、搁置（带理由）、排除（带理由）、存入资料库、退回、备注一行", () => {
    const ids = ["C1", "C2", "C3"];
    // 与 tests/integration/test_analysis_endpoints.py 的 test_ui_gate_3_block_is_what_the_engine_renders 同形
    expect(g3Block(ids, { ...emptyG3(), fate: { C1: "impl", C2: "hold", C3: "exclude" }, why: { C2: "等 C1 定论后再看", C3: "与 C2 重复" }, library: true, note: "先做 C1" }))
      .toBe("【决定 v1】闸点 3\n交实现线：C1\n搁置：C2（等 C1 定论后再看）\n排除：C3（与 C2 重复）\n存入资料库：报告\n退回：无\n备注：先做 C1");
    expect(g3Block(["C1", "C2"], { ...emptyG3(), fate: { C1: "impl", C2: "back" }, why: { C2: "替换对象写错了" } }))
      .toBe("【决定 v1】闸点 3\n交实现线：C1\n搁置：无\n排除：无\n存入资料库：无\n退回：C2\n备注：重新映射 C2：替换对象写错了");
    expect(g3Block(ids, { ...emptyG3(), toG2: true, toG2Why: "C2 要再改", library: true, fate: { C1: "impl" }, note: "n" }))
      .toBe("【决定 v1】闸点 3\n退回：闸点2\n备注：退回第 2 次确认：C2 要再改；n");
    // 理由里的括号、分号、换行会打断解析：换掉，不多出一行或一个候选
    const odd = g3Block(["C1", "C2"], { ...emptyG3(), fate: { C1: "hold", C2: "exclude" }, why: { C1: "等（C2）；再看", C2: "重复\n交实现线：C9" } });
    expect(odd.split("\n")).toHaveLength(6);
    expect(odd).toContain("搁置：C1（等〔C2〕，再看）");
  });

  it("第 3 次确认还差什么：每个候选要有去向、交实现线以外要写理由、挂起的不能交实现线；已提交的决定照原样回到卡片上；接下来按集成顺序排队", () => {
    expect(g3Problems(["C1", "C2"], emptyG3())).toEqual(["C1 还没有决定", "C2 还没有决定"]);
    expect(g3Problems(["C1", "C2", "C3"], { ...emptyG3(), fate: { C1: "hold", C2: "exclude", C3: "back" } })).toEqual(["C1 的搁置理由没写", "C2 的排除理由没写", "C3 的重新映射理由没写"]);
    expect(g3Problems(["C1"], { ...emptyG3(), fate: { C1: "impl" } }, { C1: "模块槽占用，排队" })).toEqual(["C1 在挂起（模块槽占用，排队），不能直接交实现线：请搁置、排除或重新映射"]);
    expect(g3Problems(["C1"], { ...emptyG3(), toG2: true })).toEqual(["退回第 2 次确认的理由没写"]);
    expect(g3Problems(["C1"], { ...emptyG3(), toG2: true, toG2Why: "再改" })).toEqual([]);
    const back = g3FromDecision({ v: 1, gate: "G3", to_implementation: ["C2", "C1"], hold: [{ candidate: "C3", why: "等 C2" }], library_import: true, back: [], note: "n" });
    expect(back.fate).toEqual({ C2: "impl", C1: "impl", C3: "hold" });
    expect(back.why).toEqual({ C3: "等 C2" });
    expect(back.library).toBe(true);
    expect(g3FromDecision({ v: 1, gate: "G3", back: ["闸点2"] }).toG2).toBe(true);
    const order = [{ candidate: "C1", position: 2 }, { candidate: "C2", position: 1 }, { candidate: "C3", position: 3, waits_for: ["C2"] }];
    expect(g3Next(back, order)).toEqual([
      { candidate: "C2", fate: "impl", state: "等实现线导入" },
      { candidate: "C1", fate: "impl", state: "排队：等前一个定论" },
      { candidate: "C3", fate: "hold", state: "挂起：等 C2 定论后再看映射" },
    ]);
    expect(g3Next({ ...emptyG3(), fate: { C3: "hold", C2: "exclude" } }, order)).toEqual([
      { candidate: "C3", fate: "hold", state: "搁置：候选方案里的状态不变" },
      { candidate: "C2", fate: "exclude", state: "候选方案里记为已排除" },
    ]);
    expect(g3Next({ ...emptyG3(), toG2: true }, order)).toEqual([]);
  });

  it("路由：能力配置下的方案分析与候选方案", () => {
    const rs: Route[] = [{ page: "analyses" }, { page: "analysis", run: DELTA, tab: "now" }, { page: "analysis", run: DELTA, tab: "files" }, { page: "candidates" }, { page: "candidates", id: "Y-002" }];
    for (const r of rs) {
      const href = hrefOf(r);
      const i = href.indexOf("?");
      expect(parseRoute(i < 0 ? href : href.slice(0, i), i < 0 ? "" : href.slice(i))).toEqual(r);
    }
    expect(navOf({ page: "analysis", run: DELTA, tab: "now" }).key).toBe("evolution");
  });
});

describe("方案分析：页面（假后端回放引擎在验收夹具上真跑的产物）", () => {
  it("列表：七次分析（每种停法一次，第 2、3 次确认各有一个候选与三个候选两次），在等你的标琥珀并汇总在顶上", async () => {
    const r = rig();
    const { container } = renderWith(r, <Analyses />);
    await waitFor(() => expect(container.querySelectorAll("[data-an-run]")).toHaveLength(7));
    expect($(container, `[data-an-run="${GAMMA}"]`)!.textContent).toContain("第 3 次");
    expect($(container, `[data-an-run="${BETA}"]`)!.textContent).toContain("已交接");
    expect($(container, `[data-an-run="${DRY}"]`)!.textContent).toMatch(/预评估.*报告已出/);
    expect($(container, "[data-an-waiting]")!.textContent).toContain("5 个分析在等你");
    expect($(container, `[data-an-run="${DELTA_G3}"]`)!.textContent).toContain("第 3 次");
    expect($(container, `[data-an-run="${DELTA}"]`)!.textContent).toMatch(/只借思路.*3 个候选/);
    expect($(container, `[data-an-run="${ALPHA}"]`)!.textContent).toContain("第 2 次");
    expect($(container, '[data-cap-tab="analyses"]')!.getAttribute("aria-selected")).toBe("true");
  });

  it("第 1 次确认：勾选、排除要写理由、改名、看依据与观察记录，生成的原文提交后记下", async () => {
    const r = rig();
    const { container } = renderWith(r, <Analysis run={DELTA} tab="now" />);
    await waitFor(() => expect(container.querySelectorAll("[data-an-cand]")).toHaveLength(3));
    expect($(container, "[data-an-license]")!.textContent).toContain("只借思路");
    expect($(container, "[data-an-injection]")).not.toBeNull();
    expect($(container, "[data-an-need]")!.textContent).toContain("疑似写给智能体的指令");
    expect($(container, '[data-an-cand="C1"] [data-an-dedupe]')!.textContent).toContain("Y-003");
    const submit = $(container, '[data-action="an-submit"]') as HTMLButtonElement;
    expect(submit.disabled).toBe(true);
    expect($(container, "[data-an-problems]")!.textContent).toContain("至少选一个候选");

    fireEvent.click($(container, '[data-an-cand="C1"] [data-field="an-pick"]')!);
    fireEvent.click($(container, '[data-an-cand="C2"] [data-field="an-pick"]')!);
    fireEvent.click($(container, '[data-an-cand="C3"] [data-action="an-exclude"]')!);
    expect($(container, "[data-an-problems]")!.textContent).toContain("C3 的排除理由没写");
    fireEvent.change($(container, '[data-an-exclude="C3"] input')!, { target: { value: "已在待办里，不必走分析" } });
    fireEvent.click($(container, '[data-an-cand="C2"] [data-action="an-rename"]')!);
    fireEvent.change($(container, '[data-field="an-title"]')!, { target: { value: "分阶段验收" } });
    fireEvent.click($(container, '[data-action="an-title-ok"]')!);
    expect($(container, '[data-an-cand="C2"] .an-title.edited')!.textContent).toBe("分阶段验收");

    fireEvent.click($(container, '[data-an-cand="C2"] [data-action="an-basis"]')!);
    const basis = $(container, '[data-an-basis="C2"]')!;
    expect(basis.textContent).toContain("h1.staged");
    expect(basis.textContent).not.toMatch(/异火|功法|体质|火位/);
    fireEvent.click($(basis, '[data-action="an-obs"]')!);
    expect(basis.querySelectorAll("[data-an-obs]").length).toBeGreaterThan(0);
    expect(basis.textContent).toContain("README.md:1–26");

    expect($(container, "[data-an-block]")!.textContent).toBe("【决定 v1】闸点 1\n选：C1，C2\n排除：C3（已在待办里，不必走分析）\n改：C2.title = 分阶段验收");
    expect($(container, "[data-an-problems]")).toBeNull();
    fireEvent.click($(container, '[data-action="an-submit"]')!);
    await waitFor(() => expect($(container, "[data-an-submitted]")).not.toBeNull());
    expect($(container, "[data-an-submitted]")!.textContent).toContain("排除：C3（已在待办里，不必走分析）");
    expect($(container, '[data-an-cand="C3"]')!.getAttribute("data-picked")).toBe("false");
    const d = await r.api.analysis(DELTA);
    expect(d.waiting?.submitted).toBe(true);
    await expect(r.api.analysisDecide(DELTA, { block: "【决定 v1】闸点 1\n选：C1", deliver_seq: 1 })).rejects.toMatchObject({ status: 409, code: "already_submitted" });
  });

  it("提交端点的校验与引擎同口径：只认人的令牌、读不懂的行、没有的候选、所见交付变了", async () => {
    const r = rig();
    const ro = rig(null);
    await expect(ro.api.analysisDecide(DELTA, { block: "【决定 v1】闸点 1\n选：C1", deliver_seq: 1 })).rejects.toMatchObject({ status: 401 });
    await expect(r.api.analysisDecide(DELTA, { block: "【决定 v1】闸点 1\n选个好的", deliver_seq: 1 })).rejects.toMatchObject({ code: "unparsed" });
    await expect(r.api.analysisDecide(DELTA, { block: "【决定 v1】闸点 1\n选：C9", deliver_seq: 1 })).rejects.toMatchObject({ code: "unknown_candidate" });
    await expect(r.api.analysisDecide(DELTA, { block: "【决定 v1】闸点 1\n选：C1\n排除：C1（重复）", deliver_seq: 1 })).rejects.toMatchObject({ code: "pick_and_exclude" });
    await expect(r.api.analysisDecide(DELTA, { block: "【决定 v1】闸点 1\n选：C1", deliver_seq: 2 })).rejects.toMatchObject({ status: 409, code: "stale_view" });
    await expect(r.api.analysisDecide(ALPHA, { block: "【决定 v1】闸点 1\n选：C1", deliver_seq: 3 })).rejects.toMatchObject({ status: 400, code: "wrong_gate" });
    await expect(r.api.analysisDecide(ALPHA, { block: "【决定 v1】闸点 2\n确认：C9", deliver_seq: 3 })).rejects.toMatchObject({ code: "unknown_candidate" });
  });

  it("没有令牌时只读：能看，不能提交", async () => {
    const r = rig(null);
    const { container } = renderWith(r, <Analysis run={DELTA} tab="now" />);
    await waitFor(() => expect($(container, '[data-action="an-submit"]')).not.toBeNull());
    fireEvent.click($(container, '[data-an-cand="C1"] [data-field="an-pick"]')!);
    expect(($(container, '[data-action="an-submit"]') as HTMLButtonElement).disabled).toBe(true);
    expect($(container, "[data-an-decide]")!.textContent).toContain("只读");
  });

  it("第 2 次确认的卡（一个候选不出切换）；过程按检查点排出单元与两次确认；文件分三类、点开看内容；报告按交付排", async () => {
    const r = rig();
    const g2 = renderWith(r, <Analysis run={ALPHA} tab="now" />);
    await waitFor(() => expect($(g2.container, '[data-an-essence="C1"]')).not.toBeNull());
    const page = $(g2.container, '[data-an-gate="G2"]')!;
    expect(page.textContent).not.toContain("二期");
    expect($(page, ".an-g2-tabs")).toBeNull();
    expect(page.querySelectorAll("[data-an-mech] > li")).toHaveLength(4);
    expect($(page, "[data-an-premises]")!.textContent).toMatch(/部分成立.*不成立/);
    expect($(page, "[data-an-conflicts]")!.textContent).toContain("内核·独立判定");
    expect($(page, "[data-an-emergent]")!.textContent).toContain("阶段确认可回放率");
    expect(readable(page)).not.toMatch(INTERNAL);
    cleanup();
    const p = renderWith(r, <Analysis run={ALPHA} tab="process" />);
    await waitFor(() => expect($(p.container, "[data-an-process]")).not.toBeNull());
    expect(p.container.querySelectorAll('[data-an-unit^="read:"]')).toHaveLength(8);
    expect($(p.container, '[data-an-proc="G1:1"]')!.textContent).toContain("选 C1");
    expect($(p.container, '[data-an-unit="cuiyi:C1"]')!.textContent).toContain("完成");
    cleanup();
    const f = renderWith(r, <Analysis run={DELTA} tab="files" />);
    await waitFor(() => expect($(f.container, '[data-an-file="candidates.json"]')).not.toBeNull());
    expect(f.container.querySelectorAll("[data-an-file]")).toHaveLength(13);
    fireEvent.click($(f.container, '[data-an-file="candidates.json"] [data-action="an-file"]')!);
    await waitFor(() => expect($(f.container, "[data-an-artifact] pre")!.textContent).toContain("plain_summary"));
    cleanup();
    const rep = renderWith(r, <Analysis run={ALPHA} tab="report" />);
    await waitFor(() => expect(rep.container.querySelectorAll("[data-an-report]")).toHaveLength(2));
    expect($(rep.container, '[data-an-report="G1"]')!.textContent).toContain("方案分析：候选做法");
  });

  it("第 2 次确认：三个候选切换着看，逐个确认、退回、放弃（理由必填），就地改一句；生成的原文提交后记下", async () => {
    const r = rig();
    const { container } = renderWith(r, <Analysis run={DELTA_G2} tab="now" />);
    await waitFor(() => expect(container.querySelectorAll("[data-an-g2-tab]")).toHaveLength(3));
    const page = $(container, '[data-an-gate="G2"]')!;
    expect(readable(page)).not.toMatch(INTERNAL);
    const submit = () => $(container, '[data-action="an-submit"]') as HTMLButtonElement;
    expect(submit().disabled).toBe(true);
    expect($(container, "[data-an-problems]")!.textContent).toContain("C1 还没有决定；C2 还没有决定；C3 还没有决定");

    // C1：改一句，再确认
    fireEvent.click($(container, '[data-an-essence="C1"] [data-an-field="statement"] [data-action="an-edit"]')!);
    fireEvent.change($(container, '[data-field="an-edit"]')!, { target: { value: "阶段完成点必须引用执行留档才算确认" } });
    fireEvent.click($(container, '[data-action="an-edit-ok"]')!);
    expect($(container, '[data-an-essence="C1"] [data-an-field="statement"]')!.className).toContain("edited");
    fireEvent.click($(container, '[data-an-fate="C1"] [data-field="an-fate-confirm"]')!);
    expect($(container, "[data-an-edited]")!.textContent).toContain("改了 1 处");
    // C2：退回，理由必填
    fireEvent.click($(container, '[data-an-g2-tab="C2"]')!);
    expect($(container, '[data-an-essence="C2"]')).not.toBeNull();
    fireEvent.click($(container, '[data-an-fate="C2"] [data-field="an-fate-back"]')!);
    expect($(container, "[data-an-problems]")!.textContent).toContain("C2 的退回理由没写");
    expect($(container, "[data-an-back-note]")).not.toBeNull();
    expect($(container, '[data-an-essence="C2"] [data-action="an-edit"]')).toBeNull(); // 退回的不改句子
    fireEvent.change($(container, '[data-an-why="C2"] input')!, { target: { value: "三稿分歧太大" } });
    // C3：放弃
    fireEvent.click($(container, '[data-an-g2-tab="C3"]')!);
    fireEvent.click($(container, '[data-an-fate="C3"] [data-field="an-fate-drop"]')!);
    fireEvent.change($(container, '[data-an-why="C3"] input')!, { target: { value: "与 C2 重复" } });
    expect($(container, '[data-an-g2-tab="C1"]')!.getAttribute("data-fate")).toBe("confirm");
    expect($(container, "[data-an-g2-sum]")!.textContent).toBe("第 2 次确认 · 确认 1 个，退回重做 1 个，放弃 1 个；改了 1 处");

    expect($(container, "[data-an-block]")!.textContent).toBe("【决定 v1】闸点 2\n确认：C1\n改：C1.essence.statement = 阶段完成点必须引用执行留档才算确认\n退回：C2\n放弃：C3\n备注：退回 C2：三稿分歧太大；放弃 C3：与 C2 重复");
    expect($(container, "[data-an-problems]")).toBeNull();
    fireEvent.click(submit());
    await waitFor(() => expect($(container, "[data-an-submitted]")).not.toBeNull());
    expect($(container, "[data-an-submitted]")!.textContent).toContain("第 2 次确认已提交");
    // 提交后卡片照原样只读：去向与改过的句子都在，不能再改
    fireEvent.click($(container, '[data-an-g2-tab="C1"]')!);
    expect($(container, '[data-an-essence="C1"] [data-an-field="statement"]')!.textContent).toContain("阶段完成点必须引用执行留档才算确认");
    expect($(container, '[data-an-essence="C1"] [data-action="an-edit"]')).toBeNull();
    expect(($(container, '[data-an-fate="C1"]') as HTMLFieldSetElement).disabled).toBe(true);
    const d = await r.api.analysis(DELTA_G2);
    expect(d.waiting?.submitted).toBe(true);
    expect(d.submitted[0].decision.drop).toEqual(["C3"]);
  });

  it("第 2 次确认：整个退回第 1 次确认时不逐个定，理由必填；提交端拒绝没决定完、退回又确认的块", async () => {
    const r = rig();
    const { container } = renderWith(r, <Analysis run={DELTA_G2} tab="now" />);
    await waitFor(() => expect($(container, '[data-field="an-to-g1"]')).not.toBeNull());
    fireEvent.click($(container, '[data-field="an-to-g1"]')!);
    expect(($(container, '[data-an-fate="C1"]') as HTMLFieldSetElement).disabled).toBe(true);
    expect($(container, "[data-an-problems]")!.textContent).toContain("退回第 1 次确认的理由没写");
    fireEvent.change($(container, '[data-field="an-to-g1-why"]')!, { target: { value: "候选要重挑" } });
    expect($(container, "[data-an-block]")!.textContent).toBe("【决定 v1】闸点 2\n退回：闸点1\n备注：退回第 1 次确认：候选要重挑");
    expect($(container, '[data-action="an-submit"]')!.textContent).toBe("退回第 1 次确认");
    await expect(r.api.analysisDecide(DELTA_G2, { block: "【决定 v1】闸点 2\n确认：C1", deliver_seq: 3 })).rejects.toMatchObject({ code: "undecided" });
    await expect(r.api.analysisDecide(DELTA_G2, { block: "【决定 v1】闸点 2\n确认：C1\n退回：闸点1", deliver_seq: 3 })).rejects.toMatchObject({ code: "back_alone" });
    await expect(r.api.analysisDecide(DELTA_G2, { block: "【决定 v1】闸点 2\n确认：C1，C2，C3\n改：C2.essence.mechanism.0.step = 2", deliver_seq: 3 })).rejects.toMatchObject({ code: "bad_edit" });
    fireEvent.click($(container, '[data-action="an-submit"]')!);
    await waitFor(() => expect($(container, "[data-an-submitted]")).not.toBeNull());
  });

  it("第 2 次确认：提炼不出的候选标出原因、不能确认，只能退回或放弃", async () => {
    const r = rig();
    const patched: typeof fetch = async (input, init) => {
      const res = await r.fetch(input, init);
      if (!decodeURIComponent(String(input)).endsWith(`/v1/analyses/${DELTA_G2}`)) return res;
      const d = (await res.json()) as AnalysisDetail;
      d.essences = d.essences.map((e) => (e.candidate === "C2" ? { ...e, masked: { statement: e.masked.statement }, undistilled: "缺 mechanism、premises 2 栏" } : e));
      d.needs = ["C2 提炼不出（缺 mechanism、premises 2 栏）：不能确认，请退回重做或放弃"];
      return new Response(JSON.stringify(d), { status: 200 });
    };
    const cfg = { ...r.cfg, fetch: patched };
    const { container } = renderWith({ ...r, cfg, api: createApi(cfg) }, <Analysis run={DELTA_G2} tab="now" />);
    await waitFor(() => expect($(container, '[data-an-g2-tab="C2"]')).not.toBeNull());
    expect($(container, '[data-an-g2-tab="C2"]')!.textContent).toContain("提炼不出");
    fireEvent.click($(container, '[data-an-g2-tab="C2"]')!);
    expect($(container, "[data-an-undistilled]")!.textContent).toContain("缺 mechanism、premises 2 栏");
    expect(($(container, '[data-an-fate="C2"] [data-field="an-fate-confirm"]') as HTMLInputElement).disabled).toBe(true);
    expect($(container, '[data-an-essence="C2"] [data-an-mech]')).toBeNull();
    expect($(container, '[data-an-essence="C2"] [data-action="an-edit"]')).toBeNull();
    expect($(container, "[data-an-need]")!.textContent).toContain("C2 提炼不出");
  });

  it("第 3 次确认（一个候选不出切换）：集成顺序、映射、预登记的指标与实现步骤；交实现线、存进资料库，提交后显示接下来", async () => {
    const r = rig();
    const { container } = renderWith(r, <Analysis run={GAMMA} tab="now" />);
    await waitFor(() => expect($(container, '[data-an-placement="C1"]')).not.toBeNull());
    const page = $(container, '[data-an-gate="G3"]')!;
    expect(container.querySelector("[data-an-g3-tab]")).toBeNull();
    expect($(container, "[data-an-order]")!.textContent).toMatch(/C1.*P = /);
    const card = $(container, '[data-an-placement="C1"]')!;
    expect(card.textContent).toMatch(/模块槽 · .*内核不改.*难度 \d/);
    expect(card.querySelectorAll(".an-dtbl tbody tr").length).toBeGreaterThan(3);
    expect(card.textContent).toMatch(/基线保障|新增/);
    expect($(card, "[data-an-steps]")!.textContent).toContain("验收：");
    expect($(container, "[data-an-decided]")!.textContent).toMatch(/第 1 次确认.*选 C1.*第 2 次确认.*确认 C1/);
    expect(readable(page)).not.toMatch(INTERNAL);
    expect($(container, '[data-an-step="G3"]')!.className).toContain("wait");
    expect($(container, "[data-an-problems]")!.textContent).toBe("还差：C1 还没有决定");
    fireEvent.click($(container, '[data-an-fate="C1"] [data-field="an-fate-impl"]')!);
    fireEvent.click($(container, '[data-field="an-library"]')!);
    expect($(container, "[data-an-g3-sum]")!.textContent).toBe("第 3 次确认 · 交实现线 1 个；报告存入资料库");
    expect($(container, "[data-an-block]")!.textContent).toBe("【决定 v1】闸点 3\n交实现线：C1\n搁置：无\n排除：无\n存入资料库：报告\n退回：无");
    expect($(container, '[data-field="an-add"]')).toBeNull(); // 不重新映射就不再调用模型，不给追加预算
    expect($(container, '[data-action="an-submit"]')!.textContent).toBe("确认，生成交接");
    fireEvent.click($(container, '[data-action="an-submit"]')!);
    await waitFor(() => expect($(container, "[data-an-submitted]")).not.toBeNull());
    expect($(container, "[data-an-submitted]")!.textContent).toContain("第 3 次确认已提交");
    expect($(container, "[data-an-next]")!.textContent).toMatch(/C1.*交实现线.*等实现线导入.*存进资料库/);
    expect(($(container, '[data-an-fate="C1"]') as HTMLFieldSetElement).disabled).toBe(true);
    const d = await r.api.analysis(GAMMA);
    expect(d.submitted[0].decision).toMatchObject({ gate: "G3", to_implementation: ["C1"], library_import: true });
    cleanup();
    const rep = renderWith(r, <Analysis run={GAMMA} tab="report" />);
    await waitFor(() => expect(rep.container.querySelectorAll("[data-an-report]")).toHaveLength(3));
    expect($(rep.container, '[data-an-report="G3"]')!.textContent).toContain("集成顺序");
    cleanup();
    const p = renderWith(r, <Analysis run={GAMMA} tab="process" />);
    await waitFor(() => expect($(p.container, '[data-an-unit="ruwei:C1"]')).not.toBeNull());
    expect($(p.container, '[data-an-unit="ruwei:C1"]')!.textContent).toContain("映射 C1");
    expect($(p.container, '[data-an-proc="G2:3"]')!.textContent).toContain("确认 C1");
    expect($(p.container, '[data-an-proc="G3:5"]')!.textContent).toContain("已提交，等分析接着做");
  });

  it("第 3 次确认：三个候选切换着看，逐个交实现线、搁置（理由必填）；接下来按集成顺序排队，等着的那个记为挂起", async () => {
    const r = rig();
    const { container } = renderWith(r, <Analysis run={DELTA_G3} tab="now" />);
    await waitFor(() => expect(container.querySelectorAll("[data-an-g3-tab]")).toHaveLength(3));
    const page = $(container, '[data-an-gate="G3"]')!;
    expect(readable(page)).not.toMatch(INTERNAL);
    expect($(container, "[data-an-order]")!.textContent).toMatch(/C3.*等 C2 定论/);
    expect($(container, "[data-an-problems]")!.textContent).toContain("C1 还没有决定；C2 还没有决定；C3 还没有决定");
    fireEvent.click($(container, '[data-an-fate="C1"] [data-field="an-fate-impl"]')!);
    fireEvent.click($(container, '[data-an-g3-tab="C2"]')!);
    expect($(container, '[data-an-placement="C2"]')).not.toBeNull();
    fireEvent.click($(container, '[data-an-fate="C2"] [data-field="an-fate-impl"]')!);
    fireEvent.click($(container, '[data-an-g3-tab="C3"]')!);
    fireEvent.click($(container, '[data-an-fate="C3"] [data-field="an-fate-hold"]')!);
    expect($(container, "[data-an-problems]")!.textContent).toBe("还差：C3 的搁置理由没写");
    fireEvent.change($(container, '[data-an-why="C3"] input')!, { target: { value: "等 C2 定论后再看" } });
    expect($(container, '[data-an-g3-tab="C1"]')!.getAttribute("data-fate")).toBe("impl");
    expect($(container, "[data-an-g3-sum]")!.textContent).toBe("第 3 次确认 · 交实现线 2 个，搁置 1 个");
    expect($(container, "[data-an-block]")!.textContent).toBe("【决定 v1】闸点 3\n交实现线：C1，C2\n搁置：C3（等 C2 定论后再看）\n排除：无\n存入资料库：无\n退回：无");
    expect($(container, "[data-an-problems]")).toBeNull();
    fireEvent.click($(container, '[data-action="an-submit"]')!);
    await waitFor(() => expect($(container, "[data-an-next]")).not.toBeNull());
    expect([...container.querySelectorAll("[data-an-next] li")].map((x) => x.textContent)).toEqual([
      "C1 证据自动关联 交实现线等实现线导入",
      "C2 阶段证据确认 交实现线排队：等前一个定论",
      "C3 带锚压缩 搁置挂起：等 C2 定论后再看映射",
    ]);
    // 提交后卡片照原样只读，搁置理由照样能看
    expect($(container, "[data-an-why-done]")!.textContent).toContain("等 C2 定论后再看");
    const d = await r.api.analysis(DELTA_G3);
    expect(d.submitted[0].decision.hold).toEqual([{ candidate: "C3", why: "等 C2 定论后再看" }]);
  });

  it("第 3 次确认：重新映射给追加预算、提示其余决定不保留；整个退回第 2 次确认时不逐个定、不存报告；提交端拒绝的几种块", async () => {
    const r = rig();
    const { container } = renderWith(r, <Analysis run={DELTA_G3} tab="now" />);
    await waitFor(() => expect($(container, '[data-an-g3-tab="C2"]')).not.toBeNull());
    fireEvent.click($(container, '[data-an-fate="C1"] [data-field="an-fate-back"]')!);
    expect($(container, "[data-an-back-note]")!.textContent).toContain("其它候选的决定不保留");
    expect($(container, '[data-field="an-add"]')).not.toBeNull();
    expect($(container, '[data-action="an-submit"]')!.textContent).toBe("重新映射");
    fireEvent.change($(container, '[data-an-why="C1"] input')!, { target: { value: "替换对象写错了" } });
    fireEvent.click($(container, '[data-field="an-library"]')!);
    fireEvent.click($(container, '[data-field="an-to-g2"]')!);
    expect(($(container, '[data-an-fate="C1"]') as HTMLFieldSetElement).disabled).toBe(true);
    expect(($(container, '[data-field="an-library"]') as HTMLInputElement).disabled).toBe(true);
    expect($(container, "[data-an-problems]")!.textContent).toContain("退回第 2 次确认的理由没写");
    fireEvent.change($(container, '[data-field="an-to-g2-why"]')!, { target: { value: "C2 的核心机制要再改" } });
    expect($(container, "[data-an-block]")!.textContent).toBe("【决定 v1】闸点 3\n退回：闸点2\n备注：退回第 2 次确认：C2 的核心机制要再改");
    expect($(container, '[data-action="an-submit"]')!.textContent).toBe("退回第 2 次确认");
    const no = (block: string) => r.api.analysisDecide(DELTA_G3, { block: `【决定 v1】闸点 3\n${block}`, deliver_seq: 5 });
    await expect(no("交实现线：C1，C2")).rejects.toMatchObject({ code: "undecided" });
    await expect(no("退回：闸点1")).rejects.toMatchObject({ code: "bad_back" });
    await expect(no("存入资料库：报告\n退回：闸点2")).rejects.toMatchObject({ code: "back_alone" });
    await expect(no("交实现线：C1，C2，C3\n搁置：C3")).rejects.toMatchObject({ code: "two_ways" });
    await expect(no("交实现线：C1，C2\n排除：C3")).rejects.toMatchObject({ code: "unparsed" });
    await expect(no("交实现线：C1，C2，C9")).rejects.toMatchObject({ code: "unknown_candidate" });
    fireEvent.click($(container, '[data-action="an-submit"]')!);
    await waitFor(() => expect($(container, "[data-an-submitted]")).not.toBeNull());
    expect($(container, "[data-an-next]")).toBeNull();
  });

  it("第 3 次确认：集成顺序里挂起的候选标出原因、不能交实现线；选搁置时理由先填上挂起的原因", async () => {
    const r = rig();
    const patched: typeof fetch = async (input, init) => {
      const res = await r.fetch(input, init);
      if (!decodeURIComponent(String(input)).endsWith(`/v1/analyses/${DELTA_G3}`)) return res;
      const d = (await res.json()) as AnalysisDetail;
      d.order = { order: d.order!.order.filter((o) => o.candidate !== "C3"), held: [{ candidate: "C3", why: "slot_locked" }] };
      return new Response(JSON.stringify(d), { status: 200 });
    };
    const cfg = { ...r.cfg, fetch: patched };
    const { container } = renderWith({ ...r, cfg, api: createApi(cfg) }, <Analysis run={DELTA_G3} tab="now" />);
    await waitFor(() => expect($(container, '[data-an-g3-tab="C3"]')).not.toBeNull());
    expect($(container, '[data-an-g3-tab="C3"]')!.textContent).toContain("挂起");
    fireEvent.click($(container, '[data-an-g3-tab="C3"]')!);
    expect($(container, "[data-an-held]")!.textContent).toContain("模块槽占用，排队");
    expect(($(container, '[data-an-fate="C3"] [data-field="an-fate-impl"]') as HTMLInputElement).disabled).toBe(true);
    fireEvent.click($(container, '[data-an-fate="C3"] [data-field="an-fate-hold"]')!);
    expect(($(container, '[data-an-why="C3"] input') as HTMLInputElement).value).toBe("模块槽占用，排队");
    expect($(container, "[data-an-problems]")!.textContent).toBe("还差：C1 还没有决定；C2 还没有决定"); // 挂起原因已作理由
  });

  it("三次确认都过了：交给实现线的、接下来谁做什么、你的三次确认；报告四份", async () => {
    const r = rig();
    const { container } = renderWith(r, <Analysis run={BETA} tab="now" />);
    await waitFor(() => expect($(container, '[data-an-done="handoff"]')).not.toBeNull());
    const page = $(container, '[data-an-done="handoff"]')!;
    expect(page.textContent).toMatch(/已交接 · 1 个做法交给实现线/);
    expect($(container, "[data-an-handed]")!.textContent).toContain("C1");
    expect($(container, "[data-an-next]")!.textContent).toMatch(/lianhua\.py import.*资料库/);
    expect($(container, "[data-an-decided]")!.textContent).toMatch(/第 3 次确认.*交实现线 C1.*报告存入资料库/);
    expect(page.textContent).not.toMatch(INTERNAL);
    expect(container.querySelector("[data-an-working]")).toBeNull();
    expect(container.querySelector('[data-an-tab="now"] .ct')).toBeNull();
    cleanup();
    const rep = renderWith(r, <Analysis run={BETA} tab="report" />);
    await waitFor(() => expect([...rep.container.querySelectorAll("[data-an-report]")].map((x) => x.getAttribute("data-an-report"))).toEqual(["G1", "G2", "G3", "handoff"]));
    expect(rep.container.textContent).not.toMatch(INTERNAL);
    cleanup();
    const f = renderWith(r, <Analysis run={BETA} tab="files" />);
    await waitFor(() => expect($(f.container, '[data-an-file="handoff.json"]')).not.toBeNull());
    expect($(f.container, '[data-an-file="handoff.json"]')!.textContent).toContain("交接包");
    expect($(f.container, '[data-an-file="placement:C1"]')!.textContent).toContain("映射 · C1");
    expect($(f.container, '[data-an-file="report:G3"] [title]')!.getAttribute("title")).toMatch(/sha256 [0-9a-f]{64}\n对照 id local:[0-9a-f]{16}/);
  });

  it("预评估走完：每个做法一行的结论与正式走一遍的预估；进度条里确认与交接画成跳过；只有一份报告", async () => {
    const r = rig();
    const { container } = renderWith(r, <Analysis run={DRY} tab="now" />);
    await waitFor(() => expect($(container, '[data-an-done="dry_run"]')).not.toBeNull());
    const page = $(container, '[data-an-done="dry_run"]')!;
    expect(container.querySelectorAll("[data-an-dry-item]")).toHaveLength(3);
    expect($(container, '[data-an-dry-item="C1"]')!.textContent).toContain("有望带来新能力");
    expect(page.textContent).toMatch(/正式走一遍的预估：.*约 48 分钟/);
    expect(page.textContent).toContain("不能直接交实现线");
    expect(page.textContent).not.toMatch(INTERNAL);
    expect($(container, '[data-an-step="G1"]')!.className).toContain("skip");
    expect($(container, '[data-an-step="S5"]')!.className).toContain("done");
    cleanup();
    const rep = renderWith(r, <Analysis run={DRY} tab="report" />);
    await waitFor(() => expect([...rep.container.querySelectorAll("[data-an-report]")].map((x) => x.getAttribute("data-an-report"))).toEqual(["dry_run"]));
    cleanup();
    const p = renderWith(r, <Analysis run={DRY} tab="process" />);
    await waitFor(() => expect($(p.container, "[data-an-process]")).not.toBeNull());
    expect(p.container.querySelector("[data-an-process] li.gate")).toBeNull();
    expect(p.container.textContent).not.toMatch(INTERNAL);
  });

  it("预评估表里每行有“检验”一列；检验未过但做了评估的标出原因，没有提炼出来的单列在表外，两类不混", async () => {
    const r = rig();
    const first = renderWith(r, <Analysis run={DRY} tab="now" />);
    await waitFor(() => expect(first.container.querySelectorAll('[data-an-dry-check="ok"]')).toHaveLength(3));
    expect($(first.container, "[data-an-dry-notplaced]")).toBeNull();   // 都进了映射：不出现这一块
    cleanup();
    // 引擎产物的形状：C2 九栏齐全但检验未过（仍在条目里），C3 没有提炼出来（不在条目里，在 not_placed）
    const patched: typeof fetch = async (input, init) => {
      const res = await r.fetch(input, init);
      if (!decodeURIComponent(String(input)).endsWith(`/v1/analyses/${DRY}`)) return res;
      const d = (await res.json()) as AnalysisDetail;
      const dry = d.dry_run!;
      dry.items = dry.items.filter((it) => it.candidate !== "C3").map((it) => (it.candidate === "C2" ? { ...it, unpassed: "K1（特征 write_outside_reducer 映到 T4，冲突栏里没有对应的体质冲突）" } : it));
      dry.not_placed = [{ candidate: "C3", kind: "empty", why: "缺 statement、mechanism 2 栏（收到的顶层键：input、step）" }];
      return new Response(JSON.stringify(d), { status: 200 });
    };
    const cfg = { ...r.cfg, fetch: patched };
    const { container } = renderWith({ ...r, cfg, api: createApi(cfg) }, <Analysis run={DRY} tab="now" />);
    await waitFor(() => expect($(container, "[data-an-dry-notplaced]")).not.toBeNull());
    expect(container.querySelectorAll("[data-an-dry-item]")).toHaveLength(2);
    expect($(container, '[data-an-dry-item="C1"] [data-an-dry-check]')!.getAttribute("data-an-dry-check")).toBe("ok");
    const c2 = $(container, '[data-an-dry-item="C2"] [data-an-dry-check]')!;
    expect(c2.getAttribute("data-an-dry-check")).toBe("bad");
    expect(c2.textContent).toBe("未过");                      // 格子里只有徽标，原因在紧跟的说明行里
    expect($(container, '[data-an-dry-detail="C2"]')!.textContent).toContain("write_outside_reducer");
    const out = $(container, "[data-an-dry-notplaced]")!;
    expect(out.textContent).toContain("没有提炼出来，未做映射评估（1 个）");
    expect($(out, '[data-an-dry-out="C3"]')!.textContent).toContain("没有内容");
    expect($(out, '[data-an-dry-out="C3"]')!.textContent).toContain("缺 statement、mechanism 2 栏");
    expect($(out, '[data-an-dry-out="C2"]')).toBeNull();
    expect($(container, '[data-an-done="dry_run"]')!.textContent).not.toMatch(INTERNAL);
  });

  it("检验未过且说明很长：说明一字不少地在紧跟的说明行里，格子里只有徽标；过的行没有说明行", async () => {
    const r = rig();
    const long = "K1（特征 write_outside_reducer 映到 T4，冲突栏里没有对应的冲突记录）；K8（核心机制第 2 步的原语“对照”在前提栏里找不到它依赖的输入，融合栏写的涌现能力与步骤对不上）；K3（代价栏里写的额外调用次数与实现线索里的不一致）";
    const patched: typeof fetch = async (input, init) => {
      const res = await r.fetch(input, init);
      if (!decodeURIComponent(String(input)).endsWith(`/v1/analyses/${DRY}`)) return res;
      const d = (await res.json()) as AnalysisDetail;
      d.dry_run!.items = d.dry_run!.items.map((it) => (it.candidate === "C2" ? { ...it, unpassed: long } : it));
      return new Response(JSON.stringify(d), { status: 200 });
    };
    const cfg = { ...r.cfg, fetch: patched };
    const { container } = renderWith({ ...r, cfg, api: createApi(cfg) }, <Analysis run={DRY} tab="now" />);
    await waitFor(() => expect($(container, '[data-an-dry-check="bad"]')).not.toBeNull());
    // “检验”一格只有徽标
    expect($(container, '[data-an-dry-item="C2"] [data-an-dry-check="bad"]')!.textContent).toBe("未过");
    expect($(container, '[data-an-dry-item="C1"] [data-an-dry-check="ok"]')!.textContent).toBe("过");
    // 说明行：紧跟在 C2 那一行后面，横跨七列，开头自己说明自己是什么，后面的原因一字不少
    const detail = $(container, '[data-an-dry-detail="C2"]')!;
    expect(detail.previousElementSibling!.getAttribute("data-an-dry-item")).toBe("C2");
    expect(detail.children).toHaveLength(1);
    expect(detail.children[0]!.getAttribute("colspan")).toBe("7");
    expect(detail.textContent).toBe(`未过的检验${long}`);
    // 没有截断、折叠、悬停提示代替正文的写法
    for (const el of [detail, ...detail.querySelectorAll("*")]) {
      expect(el.hasAttribute("hidden")).toBe(false);
      expect(el.getAttribute("aria-hidden")).toBeNull();
      expect(el.getAttribute("title")).toBeNull();
      expect(el.tagName).not.toMatch(/^(DETAILS|SUMMARY|BUTTON)$/);
      expect(String(el.getAttribute("class") ?? "")).not.toMatch(/\b(nw|clip|ellipsis|truncate|sr-only)\b/);
    }
    // 过的行没有说明行；做法行还是三行，七列表头不变
    expect(container.querySelectorAll("[data-an-dry-detail]")).toHaveLength(1);
    expect([...container.querySelectorAll("[data-an-dry-item]")].map((e) => e.getAttribute("data-an-dry-item"))).toEqual(["C1", "C2", "C3"]);
    expect([...container.querySelectorAll("[data-an-dry] thead th")].map((th) => th.textContent)).toEqual(["做法", "模块槽", "替换", "内核", "难度", "可能的结局", "检验"]);
  });

  it("都过的时候没有任何说明行", async () => {
    const r = rig();
    const { container } = renderWith(r, <Analysis run={DRY} tab="now" />);
    await waitFor(() => expect(container.querySelectorAll('[data-an-dry-check="ok"]')).toHaveLength(3));
    expect(container.querySelectorAll("[data-an-dry-detail]")).toHaveLength(0);
    expect(container.querySelectorAll("[data-an-dry] tbody tr")).toHaveLength(3);
  });

  it("候选方案：按状态筛选，点开看核心机制与状态史", async () => {
    const r = rig();
    const { container } = renderWith(r, <Candidates id="Y-001" />);
    await waitFor(() => expect(container.querySelectorAll("[data-bang]").length).toBeGreaterThan(0));
    const all = container.querySelectorAll("[data-bang]").length;
    fireEvent.click($(container, '[data-bang-filter="done"]')!);
    expect(container.querySelectorAll("[data-bang]").length).toBeLessThan(all);
    expect($(container, '[data-bang="Y-001"]')!.textContent).toContain("已集成");
    const drawer = document.querySelector<HTMLElement>('[data-bang-detail="Y-001"]')!;
    expect(drawer.textContent).toContain("可回放的实时性");
    expect(drawer.textContent).not.toMatch(/火莲|炼档|第 2 阶/);
  });

  it("待你处理：方案分析单列一组，每件直达那次分析", async () => {
    const r = rig();
    const { container } = renderWith(r, <Inbox />);
    await waitFor(() => expect($(container, "[data-inbox-analyses]")).not.toBeNull());
    expect(container.querySelectorAll("[data-inbox-analysis]")).toHaveLength(5);
    expect($(container, `[data-inbox-analysis="${DELTA}"]`)!.textContent).toContain("3 个候选做法");
  });
});
