// 任务页（v5 第三期）：流程条、开放道的结果一栏、采纳与不采纳、追问、叫停、过程与文件、右栏的按会话花费。
import { cleanup, fireEvent, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { newIdemKey } from "../src/api/client";
import { ops } from "../src/api/ops";
import { flowOf, type FlowInput } from "../src/model/flow";
import { Cockpit } from "../src/pages/Cockpit";
import { renderWith, rig } from "./helpers";

afterEach(cleanup);

const PID = "demo-6"; // 开放道，已交付，等人看
const $ = (c: HTMLElement, sel: string) => c.querySelector<HTMLElement>(sel);
const base: FlowInput = { accept: "open", closed: false, terminal: null, active: [], started: false, todo: [], deliveries: 0, lastDeliverySeq: 0, lastHadSelfCheck: false, lastFollowUpSeq: 0, judged: false };
const states = (x: Partial<FlowInput>) => Object.fromEntries(flowOf({ ...base, ...x }).map((s) => [s.key, s.state]));

describe("执行流程条（纯函数）", () => {
  it("开放道：还没会话在“理解任务”；在做在“动手做”；交付后在“你来看”；追问之后回到“动手做”；复核在核为进行中、有读数为做完、否则未开启", () => {
    expect(states({})).toMatchObject({ understand: "cur", work: "todo", review: "off" });
    expect(states({ started: true, active: ["solve"] })).toMatchObject({ understand: "done", work: "cur" });
    expect(states({ started: true, deliveries: 1, lastDeliverySeq: 9, lastHadSelfCheck: true, todo: ["delivered"] })).toMatchObject({ work: "done", self: "done", deliver: "done", review: "off", you: "cur" });
    expect(states({ started: true, deliveries: 1, lastDeliverySeq: 9, lastHadSelfCheck: false })).toMatchObject({ self: "todo", you: "cur" });
    expect(states({ started: true, active: ["solve"], deliveries: 1, lastDeliverySeq: 9, lastFollowUpSeq: 12 })).toMatchObject({ work: "cur", you: "todo" });
    expect(states({ closed: true, terminal: "delivered", deliveries: 1, lastDeliverySeq: 9, lastHadSelfCheck: true })).toMatchObject({ you: "done", review: "off" });
    expect(states({ started: true, active: ["verify"], deliveries: 1, lastDeliverySeq: 9, lastHadSelfCheck: true, todo: ["delivered"] })).toMatchObject({ review: "cur", you: "cur" });
    expect(states({ started: true, deliveries: 1, lastDeliverySeq: 9, lastHadSelfCheck: true, lastReviewed: true })).toMatchObject({ review: "done", you: "cur" });
    expect(states({ started: true, active: ["solve"], deliveries: 1, lastDeliverySeq: 9, lastFollowUpSeq: 12, lastReviewed: true })).toMatchObject({ review: "off", work: "cur" });
  });
  it("判定道与人工验收道：判定器判定 / 结构检查，最后一步各不相同", () => {
    expect(flowOf({ ...base, accept: "judge", started: true, active: ["judge"] }).map((s) => s.word)).toEqual(["理解任务", "动手做", "判定器判定", "结束"]);
    expect(states({ accept: "judge", started: true, active: ["judge"] })).toMatchObject({ judge: "cur" });
    expect(states({ accept: "human", started: true, todo: ["acceptance"] })).toMatchObject({ you: "cur" });
  });
});

describe("开放道任务页（假后端 demo-6）", () => {
  it("默认打开“结果”：答案、没经判定的说明、依据（无记录的标出来）、自检、没验证的；点依据打开执行记录", async () => {
    const r = rig();
    const { container } = renderWith(r, <Cockpit pid={PID} asOf={null} node={null} />);
    await waitFor(() => expect($(container, "[data-open-result]")).not.toBeNull());
    expect($(container, '[data-status]')!.getAttribute("data-status")).toBe("look");
    expect($(container, '[data-flow-step="you"]')!.getAttribute("data-state")).toBe("cur");
    await waitFor(() => expect($(container, "[data-answer]")!.textContent).toContain("LangGraph"));
    expect($(container, '[data-verdict="self"]')!.textContent).toContain("没有经过独立判定");
    expect(container.querySelectorAll("[data-claim]")).toHaveLength(6);
    // 只引资料的那条不算执行记录（cz 验收附加条件 1）：分子仍是 4，另标 1 条引用了资料
    expect(container.querySelectorAll('[data-claim][data-supported="false"]')).toHaveLength(2);
    expect($(container, "[data-claims] h2")!.textContent).toContain("6 条里 4 条有执行记录；1 条引用了资料");
    expect(container.querySelectorAll('[data-self-check] [data-check="fail"]')).toHaveLength(1);
    expect(container.querySelectorAll("[data-unverified] li")).toHaveLength(2);
    // 独立复核（地图 Q34）：读数由确定性代码数出，意见按叙述语域标；不改终态，你照样在“你来看”
    const rv = $(container, "[data-review]")!;
    expect($(rv, "[data-review-readings]")!.textContent).toContain("6 条主张里 4 条有据、1 条引用不符、1 条看不出");
    expect($(rv, "[data-review-readings]")!.textContent).toContain("自检重跑 1 过、0 不过、1 条没能重跑");
    expect(rv.querySelectorAll("[data-review-claim]")).toHaveLength(6);
    expect($(rv, '[data-register="narrative"]')!.textContent).toContain("复核会话撰写");
    expect($(container, '[data-flow-step="review"]')!.getAttribute("data-state")).toBe("done");
    fireEvent.click($(container, "[data-claim] [data-ref]")!);
    await waitFor(() => expect(document.querySelector('[data-evidence] [data-class="exec"]')).not.toBeNull());
    expect(document.querySelector("[data-evidence]")!.textContent).toContain("python repro/crash_test.py --fw langgraph");
    expect(container.querySelectorAll("[data-split]").length).toBeGreaterThan(0); // 右栏按会话的花费
  });

  it("引用的资料与执行记录分开标示；抽屉给出资料名、位置、当时的原文，写明没有在这次任务里验证", async () => {
    const r = rig();
    const { container } = renderWith(r, <Cockpit pid={PID} asOf={null} node={null} />);
    await waitFor(() => expect($(container, '[data-claim][data-cited="true"]')).not.toBeNull());
    const li = $(container, '[data-claim][data-cited="true"]')!;
    expect(li.getAttribute("data-supported")).toBe("false");
    expect(li.textContent).toContain("只有资料，没有执行记录");
    expect(container.querySelectorAll('[data-claim][data-cited="true"]')).toHaveLength(1);
    fireEvent.click(li.querySelector('[data-ref-class="knowledge"]')!);
    await waitFor(() => expect(document.querySelector("[data-evidence] [data-knowledge]")).not.toBeNull());
    const d = document.querySelector("[data-evidence]")!;
    expect(d.textContent).toContain("引用的资料");
    await waitFor(() => expect(d.textContent).toContain("团队约定.md"));
    await waitFor(() => expect(d.querySelector(".tk-kn-text")!.textContent).toContain("回滚用上一个标签重新发布"));
    expect(d.querySelector("[data-kn-note]")!.textContent).toBe("这是你给的资料里的话，没有在这次任务里验证。");
    expect(d.querySelector("[data-kn-newer]")).toBeNull();
  });

  it("采纳：确认框里逐条确认四顾，关闭任务并记反馈 adopted，终态 delivered", async () => {
    const r = rig();
    const { container } = renderWith(r, <Cockpit pid={PID} asOf={null} node={null} />);
    const adopt = await waitFor(() => { const b = $(container, '[data-action="adopt-delivery"]') as HTMLButtonElement; expect(b?.disabled).toBe(false); return b; });
    fireEvent.click(adopt);
    const ok = await waitFor(() => { const b = document.querySelector<HTMLButtonElement>('[data-action="confirm-feedback"]'); expect(b).not.toBeNull(); return b!; });
    await waitFor(() => expect(document.querySelectorAll("[data-four]").length).toBeGreaterThan(0));
    expect(ok.disabled).toBe(true);
    document.querySelectorAll<HTMLInputElement>("[data-four]").forEach((x) => fireEvent.click(x));
    await waitFor(() => expect(ok.disabled).toBe(false));
    fireEvent.click(ok);
    await waitFor(async () => {
      const st = await r.api.status(PID);
      expect(st.problem.closed).toBe(true);
      expect(st.problem.terminal).toBe("delivered");
      expect(st.goal.feedback).toBe("adopted");
    });
    const body = JSON.parse(String(r.fetch.calls.filter((c) => c.url === `/v1/problems/${PID}/proposals`).at(-1)!.body));
    expect(body.ops[0]).toMatchObject({ op: "close_problem", body: { feedback: "adopted" } });
    expect(body.ops[0].body).not.toHaveProperty("terminal");
  });

  it("接着问：发出 follow_up（带所见链头），任务回到动手做，结果里写明追问了什么", async () => {
    const r = rig();
    const { container } = renderWith(r, <Cockpit pid={PID} asOf={null} node={null} />);
    const box = await waitFor(() => { const i = $(container, '[data-field="follow-up"]') as HTMLInputElement; expect(i?.disabled).toBe(false); return i; });
    fireEvent.change(box, { target: { value: "把 Postgres 后端也测一下" } });
    fireEvent.click($(container, '[data-action="send-follow-up"]')!);
    await waitFor(async () => expect((await r.api.status(PID)).goal.follow_ups?.map((u) => u.text.value)).toEqual(["把 Postgres 后端也测一下"]));
    const body = JSON.parse(String(r.fetch.calls.filter((c) => c.url === `/v1/problems/${PID}/proposals`).at(-1)!.body));
    expect(body.ops[0].op).toBe("follow_up");
    expect(body.ops[0].body.seen.seq).toBeGreaterThan(0);
    await waitFor(() => expect($(container, "[data-asked]")).not.toBeNull());
    expect($(container, '[data-flow-step="work"]')!.getAttribute("data-state")).toBe("cur");
    expect((await r.api.work(PID)).items.some((w) => w.kind === "solve")).toBe(true); // 追问之后再派求解
  });

  it("追问的预算：追加后超过单题硬顶，或剩余不够再跑一轮而没附追加，都回 over_budget", async () => {
    const r = rig();
    const head = (await r.api.status(PID)).as_of;
    await expect(r.api.propose(PID, [ops.followUp("再来", { seq: head }, 50_000)], newIdemKey())).rejects.toMatchObject({ code: "over_budget" });
    const ok = await r.api.propose(PID, [ops.followUp("再来", { seq: head }, 500)], newIdemKey());
    expect(ok).toHaveLength(1);
    expect((await r.api.budget(PID)).cap.usd_milli).toBe(2500);
  });

  it("叫停只用于开放道；叫停过一次再叫被拒", async () => {
    const r = rig();
    await expect(r.api.propose("demo-1", [ops.halt()], newIdemKey())).rejects.toMatchObject({ code: "conflict" });
    await r.api.propose(PID, [ops.halt("人叫停")], newIdemKey());
    expect((await r.api.status(PID)).goal.halted).toBeTruthy();
    await expect(r.api.propose(PID, [ops.halt()], newIdemKey())).rejects.toMatchObject({ code: "conflict" });
  });

  it("过程与文件：执行的命令按时间排，产物列成表；打开一个看登记记录", async () => {
    const r = rig();
    const { container } = renderWith(r, <Cockpit pid={PID} asOf={null} node={null} />);
    await waitFor(() => expect($(container, '[data-task-tab="steps"]')).not.toBeNull());
    // 逐条的记录在“结构 → 执行轨迹”
    fireEvent.click($(container, '[data-task-tab="struct"]')!);
    fireEvent.click(await waitFor(() => { const b = $(container, '[data-action="struct-trace"]'); expect(b).not.toBeNull(); return b!; }));
    await waitFor(() => expect(container.querySelectorAll("[data-step]").length).toBeGreaterThan(5));
    expect($(container, "[data-steps]")!.textContent).toContain("python repro/crash_test.py --fw crewai");
    expect($(container, "[data-steps]")!.textContent).toContain("交出结果（完整回答），附 6 条主张");
    expect($(container, "[data-steps]")!.textContent).toContain("查了“崩溃 恢复 回滚 约定”，命中 1 段");
    fireEvent.click($(container, '[data-task-tab="files"]')!);
    await waitFor(() => expect(container.querySelectorAll("[data-file]").length).toBeGreaterThan(5));
    fireEvent.click($(container, '[data-file] [data-action="open-file"]')!);
    await waitFor(() => expect(document.querySelector("[data-evidence] [data-artifact]")).not.toBeNull());
  });
});

describe("结果一栏的排版与四栏的滚动结构（假后端 demo-8：长答案，部分完成，有要你补的）", () => {
  const open8 = async () => {
    const r = rig();
    const v = renderWith(r, <Cockpit pid="demo-8" asOf={null} node={null} />);
    await waitFor(() => expect($(v.container, "[data-answer] [data-prose-table]")).not.toBeNull());
    return { r, ...v };
  };

  it("答案排成文章：三张表各带表头条，九列的清单是宽表且档位列成了档位记号；产物对照的 sha256 收成短的、能复制", async () => {
    const { container } = await open8();
    const tables = [...container.querySelectorAll("[data-answer] [data-prose-table]")];
    expect(tables.map((t) => `${t.getAttribute("data-rows")}x${t.getAttribute("data-cols")}`)).toEqual(["9x9", "5x4", "3x4"]);
    expect(tables.map((t) => t.getAttribute("data-wide"))).toEqual(["true", "false", "false"]);
    expect(tables[0].querySelectorAll(".pr-tag")).toHaveLength(9 * 5);          // 价值、置信、难度、风险、优先级
    expect(tables[0].querySelector("tbody th")!.textContent).toBe("R-01");
    expect(tables[1].querySelectorAll("tbody td.pr-c-num")).toHaveLength(10);   // 行数与占比是数；“无上限”那列不是
    const hashes = [...tables[2].querySelectorAll("[data-hash]")];
    expect(hashes).toHaveLength(3);
    expect(hashes[0].querySelector(".pr-hash-t")!.textContent).toBe("3fa2c1d0…9e4b");
    expect(hashes[0].querySelector('[data-action="copy"]')).not.toBeNull();
    expect($(container, "[data-answer] [data-prose-code]")!.textContent).toContain("class RetryPolicy");
    expect($(container, '[data-answer] header [data-action="copy"]')!.getAttribute("aria-label")).toBe("复制答案全文");
  });

  it("“没有经过独立判定”带一排数出来的概要；点一项跳到那一节并把焦点放过去", async () => {
    const { container } = await open8();
    const v = $(container, '[data-verdict="self"]')!;
    expect(v.getAttribute("data-outcome")).toBe("partial");
    expect(v.textContent).toContain("部分完成");
    const stat = (k: string) => v.querySelector<HTMLElement>(`[data-jump="${k}"]`)!;
    expect(stat("needs").textContent).toBe("3件事要你补");
    expect(stat("claims").textContent).toBe("3/4条依据有执行记录");
    expect(stat("self-check").textContent).toBe("2/3项自查通过");
    expect(stat("unverified").textContent).toBe("2处没验证");
    expect(v.querySelector('[data-jump="review"]')).toBeNull();                  // 没有复核：只说“无”，不是按钮
    expect(v.querySelector(".tk-vstat.off")!.textContent).toBe("无独立复核");
    fireEvent.click(stat("unverified"));
    expect(document.activeElement).toBe($(container, "[data-unverified]"));
    fireEvent.click(stat("claims"));
    expect(document.activeElement).toBe($(container, "[data-claims]"));
  });

  it("“要你补的”是一个块：标题带数、每件事一行、底下的按钮把焦点送到输入框；回放时没有输入框也就没有这个按钮", async () => {
    const { container, r, unmount } = await open8();
    const n = $(container, "[data-needs]")!;
    expect(n.querySelector("h2")!.textContent).toBe("要你补的3");
    expect(n.querySelectorAll("[data-need]")).toHaveLength(3);
    expect(n.textContent).toContain("补上这些，它可以把剩下的做完");
    fireEvent.click(n.querySelector('[data-action="reply-needs"]')!);
    expect(document.activeElement).toBe($(container, '[data-field="follow-up"]'));
    unmount();
    const head = (await r.api.status("demo-8")).head;
    const replay = renderWith(r, <Cockpit pid="demo-8" asOf={head} node={null} />);
    await waitFor(() => expect($(replay.container, "[data-needs]")).not.toBeNull());
    expect($(replay.container, "[data-dock]")).toBeNull();
    expect($(replay.container, '[data-action="reply-needs"]')).toBeNull();
  });

  it("四栏共用一个滚动区：标题、四栏与内容都在里面，时间轴与输入条在外面；标签页连着面板，方向键换栏", async () => {
    const { container } = await open8();
    const box = $(container, "[data-task-scroll]")!;
    for (const sel of [".tk-head", '[role="tablist"]', '[role="tabpanel"]']) expect(box.querySelector(sel), sel).not.toBeNull();
    expect(box.querySelector("[data-timeline]")).toBeNull();
    expect(box.querySelector("[data-dock]")).toBeNull();
    expect($(container, ".tk-col > .bottom [data-timeline]")).not.toBeNull();
    const tab = (k: string) => $(container, `[data-task-tab="${k}"]`)!;
    const pane = $(container, '[role="tabpanel"]')!;
    expect(pane.getAttribute("aria-labelledby")).toBe("tk-tab-result");
    expect(tab("result").getAttribute("aria-controls")).toBe(pane.id);
    expect(["result", "steps", "struct", "files"].map((k) => tab(k).tabIndex)).toEqual([0, -1, -1, -1]);
    fireEvent.keyDown(tab("result"), { key: "ArrowRight" });
    expect(tab("steps").getAttribute("aria-selected")).toBe("true");
    expect(document.activeElement).toBe(tab("steps"));
    expect($(container, '[role="tabpanel"]')!.getAttribute("data-pane")).toBe("steps");
    fireEvent.keyDown(tab("steps"), { key: "End" });
    expect(tab("files").getAttribute("aria-selected")).toBe("true");
    fireEvent.keyDown(tab("files"), { key: "ArrowRight" });                        // 到头绕回第一栏
    expect(tab("result").getAttribute("aria-selected")).toBe("true");
    fireEvent.keyDown(tab("result"), { key: "ArrowLeft" });
    expect(tab("files").getAttribute("aria-selected")).toBe("true");
    fireEvent.keyDown(tab("files"), { key: "Home" });
    expect(tab("result").getAttribute("aria-selected")).toBe("true");
    fireEvent.keyDown(tab("result"), { key: "a" });                               // 别的键不动
    expect(tab("result").getAttribute("aria-selected")).toBe("true");
  });
});
