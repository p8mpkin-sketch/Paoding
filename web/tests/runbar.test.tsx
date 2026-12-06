// 任务页顶部状态条（执行模型重做 17 §3.1、§9.1、§9.4；1f）。
// 状态只取服务端给的 run，不由前端推断；人能做的事都在条上：停下、指导、立即重试、回答求助、继续、追加预算继续、追问、采纳、关闭，
// 等人批的访问申请在条上逐个展开现有的扩权卡。读不到、还在读、回放、断开都有自己的样子。
import { cleanup, fireEvent, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { createApi } from "../src/api/client";
import type { RunState } from "../src/api/types";
import { clockLine, retryLine, runLine } from "../src/model/run";
import { Cockpit } from "../src/pages/Cockpit";
import { Inbox } from "../src/pages/Inbox";
import { whyWord } from "../src/ui/Todo";
import { renderWith, rig, until, type Rig } from "./helpers";

afterEach(cleanup);

const PID = "run-1";
const HUMAN = { kind: "human", id: "local" } as const;
const SINAN = { kind: "sinan", id: "sinan" } as const;
const WS = { resource: "workspace", pattern: "", actions: ["read", "write"], risk: "r0" };
const solver = (lid: string) => ({ kind: "adapter", id: "adapter", session: lid, role: "solve" }) as const;

type Opt = { pid?: string; usd?: number; tokens?: number; /** 截止时间：开题之后多少毫秒（假后端的钟从别的演示题接着走，不是定值）。 */ deadline?: { source: "local" | "external"; in_ms: number }; continuous?: boolean };
/** 开一道做到做完为止的任务（开题事件里带 exec_model，真图服务由设置抄入）。 */
function open(r: Rig, o: Opt = {}): string {
  const pid = o.pid ?? PID;
  const text = "把服务的三个接口都跑通，写一份说明。\n";
  const st = r.mock.append(pid, HUMAN, "register_artifact", { hash: r.mock.putBlob(text), size: text.length, media_type: "text/plain", class: "input", producer: { actor: "local" }, parents: [] });
  r.mock.append(pid, HUMAN, "open_problem", {
    title: "跑通三个接口", origin: { statement_ref: `a_${st.seq}`, materials: [] }, goal: { statement: text.trim(), accept: "open" }, scope: [WS],
    budget: { usd_milli: o.usd ?? 2000, wall_s: 1800, verify_share: 0.2, bootstrap_share: 0.3, ...(o.tokens ? { tokens: o.tokens } : {}) },
    env: { base: "default", baseline_ref: "base@1" }, judges: [], profile: { info: "complete", judge: "none", reversibility: "r0" },
    ...(o.continuous === false ? {} : { exec_model: "continuous" }), ...(o.deadline ? { deadline: { source: o.deadline.source, at: st.ts + o.deadline.in_ms } } : {}),
  });
  return pid;
}
const lease = (r: Rig, pid = PID) => `l_${r.mock.append(pid, SINAN, "lease", { kind: "solve", holder: "sinan", reserve: { usd_milli: 400, wall_s: 600 }, ttl_s: 600, attempt: 1 }).seq}`;
const release = (r: Rig, lid: string, outcome: string, why?: string, pid = PID) => r.mock.append(pid, SINAN, "release", { lease: lid, outcome, ...(why ? { why } : {}) });
const cost = (r: Rig, lid: string, usd: number, tokens = 1000, pid = PID) =>
  r.mock.append(pid, solver(lid), "cost", { task_id: lid, source: "proxy", model: "m", tokens_in: tokens - 100, tokens_cached: 0, tokens_out: 100, usd_milli: usd, wall_s: 30, price_table: "prices@1" });
const ask = (r: Rig, lid: string, wait: boolean, question = "数据库的只读账号是哪一个？", pid = PID) =>
  `q_${r.mock.append(pid, solver(lid), "ask", { question, tried: ["读了 README 与 .env.example，没有写"], needs: ["一个只读账号的名字"], wait }).seq}`;
const deliver = (r: Rig, lid: string, outcome: "answered" | "partial" | "blocked" = "answered", pid = PID) =>
  r.mock.append(pid, solver(lid), "deliver", { lease: lid, outcome, answer: "三个接口都跑通了，说明在 NOTES.md。", claims: [], self_check: [], unverified: [], needs: [] });

const bar = (c: HTMLElement) => c.querySelector<HTMLElement>("section[data-runbar]");
const barBody = (c: HTMLElement) => c.querySelector<HTMLElement>("[data-runbar-body]")!;
const act = (c: HTMLElement, a: string) => c.querySelector<HTMLButtonElement>(`[data-action="${a}"]`);
const acts = (c: HTMLElement) => [...bar(c)!.querySelectorAll<HTMLElement>(".rb-acts [data-action]")].map((b) => b.getAttribute("data-action"));
const sentOps = (r: Rig, pid = PID) => r.fetch.calls.filter((c) => c.method === "POST" && c.url === `/v1/problems/${pid}/proposals`).flatMap((c) => JSON.parse(c.body!).ops as { op: string; body: Record<string, unknown> }[]);

async function page(r: Rig, state: string, pid = PID, asOf: number | null = null) {
  const v = renderWith(r, <Cockpit pid={pid} asOf={asOf} node={null} />);
  await waitFor(() => expect(bar(v.container)?.getAttribute("data-runbar")).toBe(state));
  return v.container;
}
const becomes = async (c: HTMLElement, state: string) => waitFor(() => expect(bar(c)?.getAttribute("data-runbar")).toBe(state));

describe("状态条说什么（纯函数）", () => {
  const rs = (x: Partial<RunState> & Pick<RunState, "state">) => x as RunState;
  it("七种状态各一句、各一组人能做的事；读不到就照实说读不到", () => {
    expect(runLine(rs({ state: "working", lease: "l_1" }), true)).toMatchObject({ head: "智能体在做", tone: "live", stop: "no", actions: ["halt", "hint"] });
    expect(runLine(rs({ state: "scheduling" }), false)).toMatchObject({ head: "正在安排下一步", tone: "plan", stop: "brief", actions: ["halt"] });
    expect(runLine(rs({ state: "retrying", fails: 2 }), false)).toMatchObject({ head: "执行环境起不来，正在重试", tone: "sys", stop: "system", actions: ["retry", "halt"] });
    expect(runLine(rs({ state: "asked", ask: "q_9" }), true)).toMatchObject({ head: "智能体停了，在等你", tone: "ask", stop: "stop", actions: ["answer", "close"] });
    expect(runLine(rs({ state: "halted", seq: 9 }), false)).toMatchObject({ head: "你叫停了", tone: "wait", actions: ["resume", "close"] });
    // 叫停之后会话还在收尾：不给“继续”（内核此时拒追问），写明大约多久交出已有结果
    expect(runLine(rs({ state: "halted", seq: 9 }), true)).toMatchObject({ head: "你叫停了", actions: ["close"] });
    expect(runLine(rs({ state: "halted", seq: 9 }), true).note).toContain("正在收尾");
    expect(runLine(rs({ state: "exhausted", axis: "usd_milli" }), false)).toMatchObject({ head: "预算用完，停了", stop: "limit", actions: ["add", "close"] });
    expect(runLine(rs({ state: "exhausted", axis: "tokens" }), false)).toMatchObject({ head: "token 用完，停了", actions: ["add", "close"] });
    expect(runLine(rs({ state: "exhausted", axis: "wall_s" }), false)).toMatchObject({ head: "时间用完，停了", actions: ["resume", "close"] });
    expect(runLine(rs({ state: "exhausted", axis: "wall_s" }), false).note).toContain("钱还够");
    expect(runLine(rs({ state: "delivered", delivery: "d_1", outcome: "answered" }), false)).toMatchObject({ head: "已交付，等你看", tone: "done", actions: ["follow", "feedback"] });
    expect(runLine(rs({ state: "delivered", delivery: "d_1", outcome: "partial" }), false).head).toBe("交了一部分，等你看");
    expect(runLine(rs({ state: "delivered", delivery: "d_1", outcome: "blocked" }), false).head).toBe("受阻了，交了说明，等你补");
    expect(runLine(null, false)).toMatchObject({ key: "unknown", head: "读不到智能体现在的状态", actions: [] });
  });

  it("钟：取服务端给的这一轮的墙钟；时限到了写明；有截止时间的另写距截止多久（平台给的写“平台截止”）", () => {
    expect(clockLine(null, 0)).toBeNull();
    expect(clockLine({ wall_used_s: 750, wall_cap_s: 3600 }, 0)).toEqual({ worked: "12 分", left: "47 分", over: false, deadline: null });
    expect(clockLine({ wall_used_s: 3600, wall_cap_s: 3600 }, 0)).toMatchObject({ left: "0 秒", over: true });
    expect(clockLine({ wall_used_s: 0, wall_cap_s: 3600, deadline_at: 7_200_000, deadline_source: "local" }, 0)!.deadline).toBe("距截止 2 时 0 分");
    expect(clockLine({ wall_used_s: 0, wall_cap_s: 3600, deadline_at: 90_000, deadline_source: "external" }, 0)!.deadline).toBe("距平台截止 1 分");
    expect(clockLine({ wall_used_s: 0, wall_cap_s: 3600, deadline_at: 1_000, deadline_source: "external" }, 5_000)!.deadline).toBe("平台截止时间已过");
  });

  it("重试：第几次、多久之后；读不到退避时只说连续几次故障", () => {
    expect(retryLine({ retry: 3, in_s: 40 }, 3)).toBe("第 3 次重试，约 40 秒后开始");
    expect(retryLine({ retry: 1, in_s: 0 }, 1)).toBe("第 1 次重试，马上开始");
    expect(retryLine(null, 2)).toBe("连续 2 个会话以故障结束；下一次重试马上开始");
  });

  it("待办的说法：要等的求助写成它停了在等你", () => {
    expect(whyWord({ why: "asked", wait: true })).toBe("智能体停了，在等你回答");
    expect(whyWord({ why: "asked" })).toBe("智能体的求助");
    expect(whyWord({ why: "exhausted" })).toBe("预算或时间用完，等你决定");
    expect(whyWord({ why: "halted" })).toBe("你叫停了，等你决定");
  });
});

describe("任务页：在做", () => {
  it("一条状态条：在做的那一项、已工作多久、花费与上限、距时限多久；页头不再另写状态、不另放停下", async () => {
    const r = rig();
    open(r);
    const lid = lease(r);
    cost(r, lid, 300);
    const c = await page(r, "working");
    expect(bar(c)!.querySelector("[data-run-head]")!.textContent).toBe("智能体在做");
    expect(bar(c)!.getAttribute("data-tone")).toBe("live");
    expect(acts(c)).toEqual(["run-halt", "run-hint"]);
    expect(c.querySelector(".tk-head [data-status]")).toBeNull();
    expect(c.querySelector('.tk-head [data-action="open-inject"]')).toBeNull();
    const m = barBody(c).querySelector("[data-run-meters]")!;
    expect(m.querySelector('[data-meter="spent"]')!.textContent).toBe("已花 $0.30 / $2.00");
    expect(m.querySelector('[data-meter="worked"]')!.textContent).toMatch(/^已工作 \d+ 秒$/);
    expect(m.querySelector('[data-meter="left"]')!.textContent).toMatch(/^距时限 2\d 分$/);
    expect(m.querySelector('[data-meter="deadline"]')).toBeNull();
    await waitFor(() => expect(barBody(c).querySelector('[data-run-doing="ok"]')).not.toBeNull());
    expect(c.querySelector("[data-dock]")).not.toBeNull(); // 在做时底部照样可以补充一句
    fireEvent.click(act(c, "run-hint")!);
    expect(c.querySelector('[data-sheet="inject"]')).not.toBeNull();
  });

  it("有截止时间的题另写距截止多久；读数随事件时钟走，不读本机时间", async () => {
    const r = rig();
    open(r, { deadline: { source: "external", in_ms: 3 * 3_600_000 } });
    lease(r);
    const c = await page(r, "working");
    expect(barBody(c).querySelector('[data-meter="deadline"]')!.textContent).toBe("距平台截止 2 时 59 分"); // 截止减去最后一条事件的时刻（开题后 14 秒）
  });

  it("班次模型的开放道任务没有状态条：页头照旧", async () => {
    const r = rig();
    open(r, { pid: "shift-1", continuous: false });
    lease(r, "shift-1");
    const v = renderWith(r, <Cockpit pid="shift-1" asOf={null} node={null} />);
    await waitFor(() => expect(v.container.querySelector(".tk-head [data-status]")).not.toBeNull());
    expect(bar(v.container)).toBeNull();
    expect(v.container.querySelector(".cockpit[data-runbar]")).toBeNull();
  });
});

describe("任务页：求助", () => {
  it("它停下等你：醒目的条，问了什么、试过什么、要你给什么；就地回答，带着这句话接着做", async () => {
    const r = rig();
    open(r);
    const lid = lease(r);
    const q = ask(r, lid, true);
    const c = await page(r, "asked");
    expect(bar(c)!.getAttribute("data-tone")).toBe("ask");
    expect(bar(c)!.querySelector("[data-run-head]")!.textContent).toBe("智能体停了，在等你");
    expect(acts(c)).toEqual(["run-answer", "close-task"]);
    const card = barBody(c).querySelector(`[data-ask-card="${q}"]`)!;
    expect(card.textContent).toContain("数据库的只读账号是哪一个？");
    expect(card.querySelector(".ask-dl")!.textContent).toContain("读了 README 与 .env.example，没有写");
    expect(card.querySelector(".ask-dl")!.textContent).toContain("一个只读账号的名字");
    // 停在等你：待办里不另列，底部不放输入条（让它接着做的那一句写在条上）
    expect(c.querySelector('[data-todo-item^="asked"]')).toBeNull();
    expect(c.querySelector("[data-dock]")).toBeNull();
    fireEvent.click(act(c, "run-answer")!);
    const box = card.querySelector<HTMLTextAreaElement>('[data-field="ask-answer"]')!;
    expect(document.activeElement).toBe(box);
    expect(act(c, "answer-ask")!.disabled).toBe(true);
    fireEvent.change(box, { target: { value: "用 reader 这个只读账号" } });
    fireEvent.click(act(c, "answer-ask")!);
    await becomes(c, "working");
    expect(sentOps(r)).toEqual([{ op: "hint", body: { text: "用 reader 这个只读账号", answers: [q] } }]);
    expect(c.querySelector("[data-dock]")).not.toBeNull();
  });

  it("没停下等的求助：在做的条下面列着，同样就地回答", async () => {
    const r = rig();
    open(r);
    const lid = lease(r);
    const q = ask(r, lid, false, "要不要顺手把日志级别调低？");
    const c = await page(r, "working");
    const more = barBody(c).querySelector<HTMLDetailsElement>("[data-run-other-asks]")!;
    expect(more.querySelector("summary")!.textContent).toBe("它还问了 1 件事（没有停下等，在接着做别的）");
    more.open = true;
    fireEvent.change(more.querySelector('[data-field="ask-answer"]')!, { target: { value: "不用" } });
    fireEvent.click(more.querySelector<HTMLButtonElement>('[data-action="answer-ask"]')!);
    await waitFor(() => expect(barBody(c).querySelector("[data-run-other-asks]")).toBeNull());
    expect(sentOps(r)).toEqual([{ op: "hint", body: { text: "不用", answers: [q] } }]);
  });

  it("关闭：走采纳与否那张确认（不置评），关了以后状态条就没了", async () => {
    const r = rig();
    open(r);
    ask(r, lease(r), true);
    const c = await page(r, "asked");
    fireEvent.click(act(c, "close-task")!);
    await waitFor(() => expect(document.querySelector('[data-confirm-feedback="none"]')).not.toBeNull());
    const ok = document.querySelector<HTMLButtonElement>('[data-action="confirm-feedback"]')!;
    await waitFor(() => expect(document.querySelectorAll("[data-four]").length).toBeGreaterThan(0));
    document.querySelectorAll<HTMLInputElement>("[data-four]").forEach((x) => fireEvent.click(x));
    await waitFor(() => expect(ok.disabled).toBe(false));
    fireEvent.click(ok);
    await waitFor(() => expect(bar(c)).toBeNull());
    expect(sentOps(r).map((o) => o.op)).toEqual(["close_problem"]);
    expect(sentOps(r)[0].body).toMatchObject({ feedback: "none" });
  });
});

describe("任务页：叫停、额度用完之后继续", () => {
  it("叫停了而会话还在收尾：只能关，写明在收尾；收完了给“继续”，说一句就接着做", async () => {
    const r = rig();
    open(r);
    const lid = lease(r);
    r.mock.append(PID, HUMAN, "halt", { reason: "先停一下" });
    const c = await page(r, "halted");
    expect(acts(c)).toEqual(["close-task"]);
    expect(barBody(c).querySelector("[data-run-note]")!.textContent).toContain("正在收尾");
    expect(barBody(c).querySelector("[data-run-resume]")).toBeNull();
    release(r, lid, "done");
    await waitFor(() => expect(acts(c)).toEqual(["run-resume", "close-task"]));
    const form = barBody(c).querySelector('[data-run-resume="halted"]')!;
    expect(form.querySelector('[data-field="run-add"]')).toBeNull();
    fireEvent.click(act(c, "run-resume")!);
    expect(document.activeElement).toBe(form.querySelector('[data-field="run-resume-text"]'));
    expect(act(c, "run-resume-send")!.disabled).toBe(true);
    fireEvent.change(form.querySelector('[data-field="run-resume-text"]')!, { target: { value: "接着做第三个接口" } });
    const seen = r.mock.head(PID);
    fireEvent.click(act(c, "run-resume-send")!);
    await becomes(c, "scheduling");
    expect(sentOps(r)).toEqual([{ op: "follow_up", body: { text: "接着做第三个接口", seen: { seq: seen } } }]);
  });

  it("预算用完：填追加金额与一句话才能发；发的是带追加的继续", async () => {
    const r = rig();
    open(r, { usd: 2000 });
    const lid = lease(r);
    cost(r, lid, 1850);
    release(r, lid, "done");
    const c = await page(r, "exhausted");
    expect(bar(c)!.querySelector("[data-run-head]")!.textContent).toBe("预算用完，停了");
    expect(acts(c)).toEqual(["run-add", "close-task"]);
    const form = barBody(c).querySelector('[data-run-resume="usd_milli"]')!;
    fireEvent.click(act(c, "run-add")!);
    expect(document.activeElement).toBe(form.querySelector('[data-field="run-add"]'));
    fireEvent.change(form.querySelector('[data-field="run-resume-text"]')!, { target: { value: "把说明写完" } });
    expect(act(c, "run-resume-send")!.disabled).toBe(true); // 没填金额
    fireEvent.change(form.querySelector('[data-field="run-add"]')!, { target: { value: "-1" } });
    expect(act(c, "run-resume-send")!.disabled).toBe(true);
    fireEvent.change(form.querySelector('[data-field="run-add"]')!, { target: { value: "1.5" } });
    fireEvent.click(act(c, "run-resume-send")!);
    await becomes(c, "scheduling");
    expect(sentOps(r)[0]).toMatchObject({ op: "follow_up", body: { text: "把说明写完", budget_add_usd_milli: 1500 } });
    expect("budget_add_tokens" in sentOps(r)[0].body).toBe(false);
  });

  it("token 用完：追加的是 token", async () => {
    const r = rig();
    open(r, { tokens: 100_000 });
    const lid = lease(r);
    cost(r, lid, 100, 95_000);
    release(r, lid, "done");
    const c = await page(r, "exhausted");
    expect(bar(c)!.querySelector("[data-run-head]")!.textContent).toBe("token 用完，停了");
    const form = barBody(c).querySelector('[data-run-resume="tokens"]')!;
    expect(form.querySelector(".rb-add")!.textContent).toContain("追加 token（个）");
    fireEvent.change(form.querySelector('[data-field="run-add"]')!, { target: { value: "200000" } });
    fireEvent.change(form.querySelector('[data-field="run-resume-text"]')!, { target: { value: "接着做" } });
    fireEvent.click(act(c, "run-resume-send")!);
    await becomes(c, "scheduling");
    expect(sentOps(r)[0]).toMatchObject({ op: "follow_up", body: { text: "接着做", budget_add_tokens: 200_000 } });
    expect("budget_add_usd_milli" in sentOps(r)[0].body).toBe(false);
  });

  it("时间用完：钱还够，说一句就开始新的一轮，不要追加", async () => {
    const r = rig();
    open(r);
    const lid = lease(r);
    r.mock.append(PID, SINAN, "budget_mark", { axis: "wall_s", mark: 100 });
    release(r, lid, "done");
    const c = await page(r, "exhausted");
    expect(bar(c)!.querySelector("[data-run-head]")!.textContent).toBe("时间用完，停了");
    expect(acts(c)).toEqual(["run-resume", "close-task"]);
    expect(barBody(c).querySelector('[data-run-resume="wall_s"] [data-field="run-add"]')).toBeNull();
  });

  it("内核拒了（比如追加后超过单题硬顶）：原因照实写在表单下面", async () => {
    const r = rig();
    open(r, { usd: 2000 });
    const lid = lease(r);
    cost(r, lid, 1850);
    release(r, lid, "done");
    const c = await page(r, "exhausted");
    const form = barBody(c).querySelector('[data-run-resume="usd_milli"]')!;
    fireEvent.change(form.querySelector('[data-field="run-add"]')!, { target: { value: "100" } });
    fireEvent.change(form.querySelector('[data-field="run-resume-text"]')!, { target: { value: "接着做" } });
    fireEvent.click(act(c, "run-resume-send")!);
    await waitFor(() => expect(form.querySelector("[data-reject]")!.textContent).toContain("单题硬顶"));
    expect(bar(c)!.getAttribute("data-runbar")).toBe("exhausted");
  });
});

describe("任务页：出了故障，正在重试", () => {
  it("原因、第几次、多久之后；立即重试是运行时动作，点了马上重读", async () => {
    const r = rig();
    open(r);
    release(r, lease(r), "failed", "执行环境起不来：镜像拉取失败");
    release(r, lease(r), "expired");
    const c = await page(r, "retrying");
    expect(acts(c)).toEqual(["run-retry", "run-halt"]);
    await waitFor(() => expect(barBody(c).querySelector('[data-run-retry="ok"]')).not.toBeNull());
    expect(barBody(c).querySelector("[data-run-retry-when]")!.textContent).toBe("第 2 次重试，约 20 秒后开始");
    fireEvent.click(act(c, "run-retry")!);
    await waitFor(() => expect(c.querySelector("[data-run-retry-msg]")!.textContent).toBe("已叫它马上重试"));
    await waitFor(() => expect(barBody(c).querySelector("[data-run-retry-when]")!.textContent).toBe("第 2 次重试，马上开始"));
    expect(r.fetch.calls.filter((x) => x.url === `/v1/problems/${PID}/retry` && x.method === "POST")).toHaveLength(1);
    expect(sentOps(r)).toEqual([]); // 不是提议，不进事件账
    expect(barBody(c).querySelector("[data-run-meters]")).not.toBeNull();
  });

  it("司南不在退避（已经在起下一个）：点了照实说不用再点；司南没有应答：写明读不到", async () => {
    const r = rig();
    open(r);
    release(r, lease(r), "failed");
    r.mock.setBackoff(PID, null);
    const c = await page(r, "retrying");
    await waitFor(() => expect(barBody(c).querySelector("[data-run-retry-when]")!.textContent).toBe("连续 1 个会话以故障结束；下一次重试马上开始"));
    fireEvent.click(act(c, "run-retry")!);
    await waitFor(() => expect(c.querySelector("[data-run-retry-msg]")!.textContent).toBe("它已经在重试了，不用再点"));
    cleanup();
    r.mock.setBackoff(PID, "error");
    const c2 = await page(r, "retrying");
    await waitFor(() => expect(barBody(c2).querySelector('[data-run-retry="error"]')!.textContent).toContain("读不到重试的安排"));
  });
});

describe("任务页：交付了、有申请等你批", () => {
  it("交付了：追问、采纳、不采纳都在条上；“看这次交付”换到结果一栏", async () => {
    const r = rig();
    open(r);
    const lid = lease(r);
    deliver(r, lid, "partial");
    release(r, lid, "done");
    const c = await page(r, "delivered");
    expect(bar(c)!.querySelector("[data-run-head]")!.textContent).toBe("交了一部分，等你看");
    expect(acts(c)).toEqual(["run-follow", "reject-delivery", "adopt-delivery"]);
    expect(c.querySelector(".tk-head [data-action='adopt-delivery']")).toBeNull();
    fireEvent.click(act(c, "run-follow")!);
    expect(document.activeElement?.id).toBe("tk-dock-in");
    fireEvent.click(c.querySelector<HTMLElement>('[data-task-tab="steps"]')!);
    fireEvent.click(act(c, "run-result")!);
    expect(c.querySelector('[data-task-tab="result"]')!.getAttribute("aria-selected")).toBe("true");
  });

  it("在做时有申请等你批：条转成醒目的样子、写明几项；逐个批就是现有的扩权卡，批完就收", async () => {
    const r = rig();
    open(r);
    const lid = lease(r);
    r.mock.append(PID, solver(lid), "request_scope", { rules: [{ resource: "net", pattern: "svc.lab:31000", actions: ["connect"], risk: "r2" }], risk_from: [null], why: "服务在 31000 上", auto: false, blockers: [] });
    const c = await page(r, "working");
    expect(bar(c)!.getAttribute("data-pending")).toBe("1");
    expect(bar(c)!.querySelector("[data-run-pending]")!.textContent).toBe(" · 1 项访问申请等你批");
    expect(barBody(c).querySelector("[data-run-requests]")!.textContent).toContain("有 1 项访问申请在等你批；智能体在继续做别的");
    // 同一件事一页只有一处：上方的待办与横幅不再另列
    expect(c.querySelector('[data-todo-item^="scope_request"]')).toBeNull();
    expect(c.querySelector('[data-banner="scope"]')).toBeNull();
    fireEvent.click(act(c, "run-requests")!);
    await waitFor(() => expect(barBody(c).querySelector('.rb-req-card [data-action="approve"]')).not.toBeNull());
    fireEvent.click(barBody(c).querySelector<HTMLButtonElement>('.rb-req-card [data-action="approve"]')!);
    await waitFor(() => expect(bar(c)!.hasAttribute("data-pending")).toBe(false));
    expect(barBody(c).querySelector("[data-run-requests]")).toBeNull();
    expect(sentOps(r).map((o) => o.op)).toEqual(["grant_scope"]);
  });
});

describe("任务页：读不到、回放、断开", () => {
  it("服务端没给 run：照实说读不到，不由前端猜一个状态，也没有按钮", async () => {
    const r = rig();
    open(r);
    lease(r);
    const strip: typeof fetch = async (input, init) => {
      const res = await r.fetch(input, init);
      if (!/\/v1\/problems\/[^/]+\/(status|budget|snapshot)/.test(String(input))) return res;
      const b = await res.json();
      delete (b.status ?? b).run; delete (b.budget ?? b).run_clock;
      return new Response(JSON.stringify(b), { status: res.status, headers: res.headers });
    };
    const cfg = { ...r.cfg, fetch: strip };
    const c = await page({ ...r, cfg, api: createApi(cfg) }, "unknown");
    expect(bar(c)!.querySelector("[data-run-head]")!.textContent).toBe("读不到智能体现在的状态");
    expect(acts(c)).toEqual([]);
    expect(barBody(c).querySelector("[data-run-note]")!.textContent).toContain("服务端这一版没有给出任务状态");
  });

  it("回放：显示那时的状态，按钮与输入框全都不能用；不读运行时的退避", async () => {
    const r = rig();
    open(r);
    const lid = lease(r);
    ask(r, lid, true);
    const at = r.mock.head(PID);
    r.mock.append(PID, HUMAN, "hint", { text: "用 reader", answers: [`q_${at}`] });
    release(r, lid, "failed");
    const c = await page(r, "asked", PID, at);
    expect(barBody(c).querySelector("[data-run-replay]")!.textContent).toContain(`seq ${at}`);
    for (const b of bar(c)!.querySelectorAll<HTMLButtonElement>(".rb-acts button")) expect(b.disabled).toBe(true);
    expect(barBody(c).querySelector<HTMLTextAreaElement>('[data-field="ask-answer"]')!.disabled).toBe(true);
    cleanup();
    const c2 = await page(r, "retrying", PID, r.mock.head(PID));
    expect(barBody(c2).querySelector('[data-run-retry="replay"]')).not.toBeNull();
    expect(r.fetch.calls.some((x) => x.url.endsWith("/retry"))).toBe(false);
  });

  it("断开：条上写明停在哪个序号，现在可能已经变了；不能操作", async () => {
    const r = rig();
    open(r);
    lease(r);
    const c = await page(r, "working");
    await until(() => !act(c, "run-hint")!.disabled, "可写");
    r.fetch.online(false);
    r.fetch.dropStreams();
    await waitFor(() => expect(barBody(c).querySelector("[data-run-stale]")!.textContent).toContain(`连接断开，停在 seq ${r.mock.head(PID)}`));
    expect(act(c, "run-hint")!.disabled).toBe(true);
    r.fetch.online(true);
  });
});

describe("待办页：做完模型的题停下等你", () => {
  it("要等的求助写成它停了在等你回答；去处理直接到任务页（条上处理，不开卡片）", async () => {
    const r = rig();
    open(r);
    const q = ask(r, lease(r), true);
    const { container } = renderWith(r, <Inbox />);
    await until(() => container.querySelector(`[data-inbox-item="asked:${q}"]`) !== null, "求助一项");
    const item = container.querySelector(`[data-inbox-item="asked:${q}"]`)!;
    expect(item.textContent).toContain("智能体停了，在等你回答");
    expect(item.textContent).toContain("在任务页顶部的状态条上处理");
    expect(item.querySelector(".k-mk")!.textContent).toBe("答");
    const href = new URL(item.querySelector("a")!.getAttribute("href")!, "http://x");
    expect(href.pathname).toBe(`/p/${PID}`);
    expect(href.searchParams.get("node")).toBeNull();
  });
});
