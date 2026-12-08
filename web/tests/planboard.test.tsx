// 进度板（执行模型重做 17 §9.2、§9.3；焚决 19 YH3）：做完模型的题里会话写进账的计划，状态条下面一行一项。
// 只排版服务端给的 goal.plan 与账里的 plan 事件：状态用文字加图形、项多了折成计数、卡住的与在做的始终展开；
// 点开一行看全文、依据、历次更新，跳到过程里那一条；回放时是那一刻的计划；状态条“在做”写出在做的那一项。
// 交给子任务的项（体质修炼 011，焚决 19 YH4）：行尾标子任务此刻的状态，点开看交代、钱、时限；状态条另起一行写子任务在做的项。
import { cleanup, fireEvent, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import type { Event, PlanItem, Spawn } from "../src/api/types";
import { agoWord, countLine, FOLD_AT, lastSpawn, planCounts, planEventLine, planHistory, planRows, runningSpawns, SPAWN_WORD, spawnEventLine, spawnsOf, subEndWord, timeBoxWord } from "../src/model/plan";
import { Cockpit } from "../src/pages/Cockpit";
import { renderWith, rig, type Rig } from "./helpers";

afterEach(cleanup);

const PID = "plan-1";
const HUMAN = { kind: "human", id: "local" } as const;
const SINAN = { kind: "sinan", id: "sinan" } as const;
const WS = { resource: "workspace", pattern: "", actions: ["read", "write"], risk: "r0" };
const solver = (lid: string) => ({ kind: "adapter", id: "adapter", session: lid, role: "solve" }) as const;

function open(r: Rig, pid = PID): string {
  const text = "把服务的三个接口都跑通，写一份说明。\n";
  const st = r.mock.append(pid, HUMAN, "register_artifact", { hash: r.mock.putBlob(text), size: text.length, media_type: "text/plain", class: "input", producer: { actor: "local" }, parents: [] });
  r.mock.append(pid, HUMAN, "open_problem", {
    title: "跑通三个接口", origin: { statement_ref: `a_${st.seq}`, materials: [] }, goal: { statement: text.trim(), accept: "open" }, scope: [WS],
    budget: { usd_milli: 2000, wall_s: 1800, verify_share: 0.2, bootstrap_share: 0.3 },
    env: { base: "default", baseline_ref: "base@1" }, judges: [], profile: { info: "complete", judge: "none", reversibility: "r0" }, exec_model: "continuous",
  });
  return pid;
}
const lease = (r: Rig, pid = PID) => `l_${r.mock.append(pid, SINAN, "lease", { kind: "solve", holder: "sinan", reserve: { usd_milli: 400, wall_s: 600 }, ttl_s: 600, attempt: 1 }).seq}`;
/** 主循环把一项交给子任务（份额当场从它的预留里扣下）；返回子任务编号 sp_<seq>。 */
const spawn = (r: Rig, lid: string, item: number, usd_milli: number, brief: string, wall_s?: number, pid = PID) =>
  `sp_${r.mock.append(pid, solver(lid), "spawn", { lease: lid, item, brief, usd_milli, ...(wall_s !== undefined ? { wall_s } : {}) }).seq}`;
/** 司南为子任务领租约：带目标的求解，预留就是那一份。 */
const subLease = (r: Rig, sid: string, usd_milli: number, pid = PID) =>
  `l_${r.mock.append(pid, SINAN, "lease", { kind: "solve", target: sid, holder: "sinan", reserve: { usd_milli, wall_s: 600 }, ttl_s: 600, attempt: 1 }).seq}`;
const release = (r: Rig, lid: string, outcome: string, pid = PID) => r.mock.append(pid, SINAN, "release", { lease: lid, outcome });
const cost = (r: Rig, lid: string, usd_milli: number, pid = PID) =>
  r.mock.append(pid, solver(lid), "cost", { task_id: lid, source: "proxy", model: "m", tokens_in: 900, tokens_cached: 0, tokens_out: 100, usd_milli, wall_s: 30, price_table: "prices@1" });
type It = { id: number; title?: string; state?: string; note?: string; refs?: string[] };
/** 会话提交一次计划（事件体里每项都带编号：新项的编号由图服务写进事件）。 */
const plan = (r: Rig, lid: string, items: It[], pid = PID) => r.mock.append(pid, solver(lid), "plan", { lease: lid, items });
const exec = (r: Rig, lid: string, pid = PID) => {
  const out = "ok\n";
  return `a_${r.mock.append(pid, { kind: "executor", id: "executor" }, "register_artifact", { hash: r.mock.putBlob(out), size: out.length, media_type: "text/plain", class: "exec", producer: { actor: "executor", session: lid }, parents: [],
    exec: { sandbox_id: "sb-plan", base: "default", baseline_ref: "base@1", tool: "exec", command: "curl -s svc/a", cwd: "/work", exit_code: 0, touched: [], started_at: 0, ended_at: 0, truncated: false } }).seq}`;
};

const badge = (c: HTMLElement, id: number) => row(c, id)?.querySelector<HTMLElement>("[data-plan-spawn]") ?? null;
const board = (c: HTMLElement) => c.querySelector<HTMLElement>("section[data-plan]");
const row = (c: HTMLElement, id: number) => c.querySelector<HTMLElement>(`[data-plan-item="${id}"]`);
const shownIds = (c: HTMLElement) => [...board(c)!.querySelectorAll<HTMLElement>("[data-plan-item]")].map((x) => Number(x.getAttribute("data-plan-item")));

async function page(r: Rig, pid = PID, asOf: number | null = null) {
  const v = renderWith(r, <Cockpit pid={pid} asOf={asOf} node={null} />);
  await waitFor(() => expect(v.container.querySelector("section[data-runbar]")).not.toBeNull());
  return v.container;
}

const item = (id: number, state: PlanItem["state"]): PlanItem => ({ id, title: { src: "plan", register: "叙述", value: `第${id}件` }, state, note: { src: "plan", register: "叙述", value: "" }, refs: [], seq: id, ts: id, lease: "l_1" });

describe("进度板说什么（纯函数）", () => {
  it("计数与折叠：项少全列；到 FOLD_AT 项起只列在做与卡住的，其余折成计数；人点了全部列出就全列", () => {
    const few = [item(1, "done"), item(2, "doing"), item(3, "todo")];
    expect(countLine(planCounts(few))).toBe("1 完成 · 1 在做 · 1 没开始");
    expect(planRows(few, false).shown.map((x) => x.id)).toEqual([1, 2, 3]);
    const many = Array.from({ length: FOLD_AT + 4 }, (_, i) => item(i + 1, i < 4 ? "done" : i === 4 ? "doing" : i === 5 ? "stuck" : "todo"));
    expect(countLine(planCounts(many))).toBe("4 完成 · 1 在做 · 1 卡住 · 6 没开始");
    const f = planRows(many, false);
    expect(f.shown.map((x) => x.id)).toEqual([5, 6]);
    expect(f.folded).toEqual({ done: 4, doing: 0, stuck: 0, todo: 6 });
    expect(planRows(many, true).shown).toHaveLength(many.length);
  });

  it("历次更新只按事件里写好的编号挑；过程里那一行三项以内逐项说，多了按状态计数", () => {
    const ev = (seq: number, items: It[]): Event => ({ seq, ts: seq * 1000, problem_id: PID, kind: "plan", actor: solver("l_3"), body: { lease: "l_3", items } }) as unknown as Event;
    const evs = [ev(5, [{ id: 1, title: "a", state: "todo" }, { id: 2, title: "b", state: "todo" }]), ev(7, [{ id: 1, state: "doing", note: "在连" }]), ev(9, [{ id: 1, state: "done" }])];
    expect(planHistory(evs, 1).map((h) => [h.seq, h.state, h.note])).toEqual([[5, "todo", undefined], [7, "doing", "在连"], [9, "done", undefined]]);
    expect(planHistory(evs, 2).map((h) => h.seq)).toEqual([5]);
    expect(planHistory(null, 1)).toEqual([]);
    expect(planEventLine(evs[1])).toBe("更新了计划：第 1 项 在做");
    expect(planEventLine(ev(11, [{ id: 3, note: "换了个思路" }]))).toBe("更新了计划：第 3 项 改了说明");
    const big = ev(12, [1, 2, 3, 4, 5].map((id) => ({ id, title: `t${id}`, state: id === 1 ? "doing" : "todo" })));
    expect(planEventLine(big)).toBe("更新了计划（5 项）：1 在做 · 4 没开始");
  });

  it("多久前：取事件时钟，不读本机时间", () => {
    expect(agoWord(10_000, 1_000)).toBe("刚刚");
    expect(agoWord(10 * 60_000, 0)).toBe("10 分钟前");
    expect(agoWord(3 * 3_600_000, 0)).toBe("3 小时前");
    expect(agoWord(2 * 86_400_000, 0)).toBe("2 天前");
  });
});

describe("子任务的说法（纯函数）", () => {
  const sp = (id: string, item: number, seq: number, state: Spawn["state"]): Spawn =>
    ({ id, item, brief: { src: "spawn", register: "叙述", value: "去跑 /b" }, usd_milli: 300, state, seq, ts: seq, lease: "l_1" });
  it("一项分过几次按先后列，行尾标最后分出的那个；在做的按项排；时限与过程里那一行", () => {
    const xs = [sp("sp_9", 2, 9, "running"), sp("sp_4", 2, 4, "failed"), sp("sp_6", 1, 6, "running"), sp("sp_7", 3, 7, "pending")];
    expect(spawnsOf(xs, 2).map((x) => x.id)).toEqual(["sp_4", "sp_9"]);
    expect(lastSpawn(xs, 2)!.id).toBe("sp_9");
    expect(lastSpawn(xs, 5)).toBeNull();
    expect(runningSpawns(xs).map((x) => x.item)).toEqual([1, 2]);
    expect(Object.keys(SPAWN_WORD).sort()).toEqual(["done", "dropped", "failed", "pending", "running"]);
    expect([subEndWord("nothing"), subEndWord("budget_exhausted"), subEndWord("expired"), subEndWord("别的")]).toEqual(["没写回就结束", "分到的钱用完", "租约过期", "别的"]);
    expect(timeBoxWord(undefined)).toBeNull();
    expect(timeBoxWord(45)).toBe("限时 45 秒");
    expect(timeBoxWord(600)).toBe("限时 10 分钟");
    const ev = { seq: 5, ts: 5, problem_id: PID, kind: "spawn", actor: solver("l_3"), body: { lease: "l_3", item: 3, brief: "b", usd_milli: 200 } } as unknown as Event;
    expect(spawnEventLine(ev)).toBe("把第 3 项交给子任务");
  });
});

describe("任务页：进度板", () => {
  it("还没列计划：不出进度板，只有状态条", async () => {
    const r = rig();
    open(r);
    lease(r);
    const c = await page(r);
    expect(board(c)).toBeNull();
  });

  it("一行一项：状态的文字与图形、第几项、名字、那一句话、多久前；状态条“在做”写出在做的那一项", async () => {
    const r = rig();
    open(r);
    const lid = lease(r);
    plan(r, lid, [{ id: 1, title: "跑通 /a", state: "todo" }, { id: 2, title: "跑通 /b", state: "todo" }, { id: 3, title: "写说明", state: "todo" }]);
    plan(r, lid, [{ id: 1, state: "done", note: "200，返回体与文档一致" }, { id: 2, state: "doing", note: "在试鉴权头" }]);
    const c = await page(r);
    await waitFor(() => expect(board(c)).not.toBeNull());
    expect(board(c)!.querySelector("h2")!.textContent).toBe("计划");
    expect(board(c)!.querySelector("[data-plan-counts]")!.textContent).toBe("1 完成 · 1 在做 · 1 没开始");
    expect(shownIds(c)).toEqual([1, 2, 3]);
    const r1 = row(c, 1)!;
    expect(r1.getAttribute("data-state")).toBe("done");
    expect(r1.querySelector("[data-plan-state]")!.textContent).toBe("已完成");
    expect(r1.querySelector("[data-plan-state] svg")).not.toBeNull(); // 图形加文字，不只靠颜色
    expect(r1.querySelector(".plan-n")!.textContent).toBe("第 1 项");
    expect(r1.querySelector(".plan-t")!.textContent).toBe("跑通 /a");
    expect(r1.querySelector(".plan-t")!.getAttribute("data-register")).toBe("narrative"); // 会话写的：叙述语域
    expect(r1.querySelector(".plan-note")!.textContent).toBe("200，返回体与文档一致");
    expect(r1.querySelector(".plan-ago")!.textContent).toBe("刚刚");
    expect(row(c, 3)!.querySelector("[data-plan-state]")!.textContent).toBe("没开始");
    expect(row(c, 3)!.querySelector(".plan-note")).toBeNull();
    // 状态条在做时写出计划里在做的那一项
    const doing = c.querySelector<HTMLElement>("[data-run-plan-doing]")!;
    expect(doing.getAttribute("data-run-plan-doing")).toBe("2");
    expect(doing.textContent).toBe("正在做 第 2 项 跑通 /b");
  });

  it("项多了折成计数：卡住的与在做的始终展开；点“全部列出”全列，再点收回", async () => {
    const r = rig();
    open(r);
    const lid = lease(r);
    const n = FOLD_AT + 4;
    plan(r, lid, Array.from({ length: n }, (_, i) => ({ id: i + 1, title: `子题 ${i + 1}`, state: i < 4 ? "done" : i === 4 ? "doing" : i === 5 ? "stuck" : "todo" })));
    const c = await page(r);
    await waitFor(() => expect(board(c)).not.toBeNull());
    expect(shownIds(c)).toEqual([5, 6]);
    expect(board(c)!.querySelector("[data-plan-folded]")!.textContent).toBe("另有 4 项已完成、 6 项没开始，折起来了。");
    const all = board(c)!.querySelector<HTMLButtonElement>('[data-action="plan-all"]')!;
    expect(all.textContent).toBe(`全部列出（${n} 项）`);
    fireEvent.click(all);
    expect(shownIds(c)).toHaveLength(n);
    expect(board(c)!.querySelector("[data-plan-folded]")).toBeNull();
    fireEvent.click(board(c)!.querySelector('[data-action="plan-all"]')!);
    expect(shownIds(c)).toEqual([5, 6]);
  });

  it("点开一行：那一句话的全文、依据、历次更新；“在过程里看”跳到过程里那一条", async () => {
    const r = rig();
    open(r);
    const lid = lease(r);
    plan(r, lid, [{ id: 1, title: "跑通 /a", state: "todo" }]);
    plan(r, lid, [{ id: 1, state: "doing", note: "先看文档" }]);
    const art = exec(r, lid);
    const last = plan(r, lid, [{ id: 1, state: "done", note: "200，返回体与文档一致", refs: [art] }]);
    const c = await page(r);
    await waitFor(() => expect(row(c, 1)).not.toBeNull());
    const tog = row(c, 1)!.querySelector<HTMLButtonElement>('[data-action="plan-open"]')!;
    expect(tog.getAttribute("aria-expanded")).toBe("false");
    fireEvent.click(tog);
    expect(tog.getAttribute("aria-expanded")).toBe("true");
    const more = row(c, 1)!.querySelector<HTMLElement>("[data-plan-more]")!;
    expect(more.id).toBe(tog.getAttribute("aria-controls"));
    expect(more.querySelector('[data-register="narrative"]')!.textContent).toContain("200，返回体与文档一致");
    expect(more.querySelector(`[data-plan-refs] [data-ref="${art}"]`)).not.toBeNull();
    await waitFor(() => expect(more.querySelector('[data-plan-history="ok"]')).not.toBeNull());
    expect([...more.querySelectorAll("[data-plan-update] b")].map((b) => b.textContent)).toEqual(["没开始", "在做", "已完成"]);
    // 依据点开就是留档抽屉
    fireEvent.click(more.querySelector(`[data-ref="${art}"]`)!);
    await waitFor(() => expect(c.ownerDocument.querySelector(`[data-evidence="${art}"]`)?.textContent).toContain("执行记录"));
    fireEvent.click(c.ownerDocument.querySelector<HTMLElement>(`[data-evidence="${art}"] [aria-label="关闭"]`)!);
    await waitFor(() => expect(c.ownerDocument.querySelector("[data-evidence]")).toBeNull());
    // 过程里那一条
    fireEvent.click(more.querySelector('[data-action="plan-locate"]')!);
    await waitFor(() => expect(c.querySelector('[data-pane="steps"]')).not.toBeNull());
    await waitFor(() => expect(c.querySelector(`[data-para="p:e${last.seq}"]`)?.getAttribute("data-selected")).toBe("true"));
    expect(c.querySelector(`[data-para="p:e${last.seq}"]`)!.textContent).toContain("更新了计划：第 1 项 已完成");
  });

  it("卡住的一行有“指导”，打开给出指导的输入框；回放时是那一刻的计划，按钮不可用", async () => {
    const r = rig();
    open(r);
    const lid = lease(r);
    const first = plan(r, lid, [{ id: 1, title: "连数据库", state: "doing" }]);
    plan(r, lid, [{ id: 1, state: "stuck", note: "没有只读账号" }]);
    const c = await page(r);
    await waitFor(() => expect(row(c, 1)?.getAttribute("data-state")).toBe("stuck"));
    const hint = row(c, 1)!.querySelector<HTMLButtonElement>('[data-action="plan-hint"]')!;
    expect(hint.disabled).toBe(false);
    fireEvent.click(hint);
    expect(c.querySelector('[data-sheet="inject"]')).not.toBeNull();
    cleanup();
    // 回放到第一次提交计划那一刻：那时还在做，没有“指导”
    const old = await page(r, PID, first.seq);
    await waitFor(() => expect(row(old, 1)?.getAttribute("data-state")).toBe("doing"));
    expect(row(old, 1)!.querySelector('[data-action="plan-hint"]')).toBeNull();
  });

  it("回放里卡住那一行的“指导”不可用（回放不能写）", async () => {
    const r = rig();
    open(r);
    const lid = lease(r);
    const at = plan(r, lid, [{ id: 1, title: "连数据库", state: "stuck", note: "没有只读账号" }]);
    plan(r, lid, [{ id: 1, state: "done" }]);
    const c = await page(r, PID, at.seq);
    await waitFor(() => expect(row(c, 1)?.getAttribute("data-state")).toBe("stuck"));
    expect(row(c, 1)!.querySelector<HTMLButtonElement>('[data-action="plan-hint"]')!.disabled).toBe(true);
  });

  it("交给子任务的项：等着派、在做、写回了，行尾的记号跟着租约变；状态条另起一行写子任务在做的项；预留算上还没领的那一份", async () => {
    const r = rig();
    open(r);
    const lid = lease(r);
    plan(r, lid, [{ id: 1, title: "跑通 /a", state: "doing" }, { id: 2, title: "跑通 /b", state: "todo" }, { id: 3, title: "写说明", state: "todo" }]);
    const sid = spawn(r, lid, 2, 150, "去跑 /b：鉴权头见 NOTES.md 第 3 段，跑通就写回。", 600);
    // 等着派：份额从主循环的预留里扣下，还没领的那一份照样算在题的预留里
    const b0 = await r.api.budget(PID);
    expect(b0.reserved.usd_milli).toBe(400);
    expect((await r.api.work(PID)).items).toContainEqual({ kind: "solve", target: sid });
    let c = await page(r);
    await waitFor(() => expect(badge(c, 2)).not.toBeNull());
    expect(badge(c, 2)!.getAttribute("data-plan-spawn")).toBe(sid);
    expect(badge(c, 2)!.getAttribute("data-spawn-state")).toBe("pending");
    expect(badge(c, 2)!.textContent).toBe("等着派给子任务");
    expect(badge(c, 2)!.querySelector("svg")).not.toBeNull(); // 图形加文字
    expect(badge(c, 1)).toBeNull();
    expect(c.querySelector("[data-run-subs]")).toBeNull();
    cleanup();
    // 司南领了租约、子任务把它那一项改成在做：状态条“正在做”只写主循环自己的，子任务在做的另起一行
    const sub = subLease(r, sid, 150);
    plan(r, sub, [{ id: 2, state: "doing", note: "在试鉴权头" }]);
    cost(r, sub, 40);
    expect((await r.api.work(PID)).items.some((x) => x.kind === "solve" && "target" in x)).toBe(false);
    c = await page(r);
    await waitFor(() => expect(badge(c, 2)?.getAttribute("data-spawn-state")).toBe("running"));
    expect(badge(c, 2)!.textContent).toBe("子任务在做");
    expect(c.querySelector("[data-run-plan-doing]")!.textContent).toBe("正在做 第 1 项 跑通 /a");
    expect(c.querySelector("[data-run-subs]")!.textContent).toBe("子任务在做 第 2 项 跑通 /b");
    expect(c.querySelector('[data-lease-sub]')?.textContent).toBe(sid); // 会话栏：子任务的会话标子任务编号，不给检视按钮
    cleanup();
    // 写回了：没花完的回到主循环
    plan(r, sub, [{ id: 2, state: "done", note: "200，带上 X-Token 就行" }]);
    release(r, sub, "done");
    expect((await r.api.budget(PID)).reserved.usd_milli).toBe(400 - 40);
    c = await page(r);
    await waitFor(() => expect(badge(c, 2)?.getAttribute("data-spawn-state")).toBe("done"));
    expect(badge(c, 2)!.textContent).toBe("子任务写回了");
    expect(c.querySelector("[data-run-subs]")).toBeNull();
    // 点开：交代（叙述语域）、分到与花了、时限；两处跳转
    fireEvent.click(row(c, 2)!.querySelector('[data-action="plan-open"]')!);
    const li = row(c, 2)!.querySelector<HTMLElement>(`[data-plan-sub="${sid}"]`)!;
    expect(li.querySelector("b")!.textContent).toBe("子任务写回了");
    expect(li.querySelector("[data-plan-sub-money]")!.textContent).toBe("分到 $0.15，花了 $0.04");
    expect(li.querySelector("[data-plan-sub-box]")!.textContent).toBe("限时 10 分钟");
    expect(li.querySelector('[data-register="narrative"]')!.textContent).toContain("鉴权头见 NOTES.md 第 3 段");
    fireEvent.click(li.querySelector('[data-action="plan-sub-lease"]')!);
    await waitFor(() => expect(c.querySelector('[data-pane="steps"]')).not.toBeNull());
    // 会话开头在过程里是一章的章首
    await waitFor(() => expect(c.querySelector(`[data-chapter="p:e${sub.slice(2)}"]`)?.getAttribute("data-selected")).toBe("true"));
    expect(c.querySelector(`[data-chapter="p:e${sub.slice(2)}"]`)!.textContent).toContain(`子任务会话 ${sub} · 做 ${sid}`);
  });

  it("没写回就结束的标“没写回”并写出结局；交付了还没领租约的标“没派出去”；过程里有分派那一步", async () => {
    const r = rig();
    open(r);
    const lid = lease(r);
    plan(r, lid, [{ id: 1, title: "跑通 /a", state: "todo" }, { id: 2, title: "跑通 /b", state: "todo" }]);
    const s1 = spawn(r, lid, 1, 100, "去跑 /a");
    release(r, subLease(r, s1, 100), "failed");
    const s2 = spawn(r, lid, 2, 100, "去跑 /b", 45);
    r.mock.append(PID, solver(lid), "deliver", { lease: lid, outcome: "partial", answer: "跑通了一半。", claims: [], self_check: [], unverified: [], needs: [] });
    const c = await page(r);
    await waitFor(() => expect(badge(c, 1)?.getAttribute("data-spawn-state")).toBe("failed"));
    expect(badge(c, 1)!.textContent).toBe("子任务没写回");
    expect(badge(c, 2)!.getAttribute("data-spawn-state")).toBe("dropped");
    expect(badge(c, 2)!.textContent).toBe("没派出去");
    fireEvent.click(row(c, 1)!.querySelector('[data-action="plan-open"]')!);
    const li = row(c, 1)!.querySelector<HTMLElement>(`[data-plan-sub="${s1}"]`)!;
    expect(li.querySelector("[data-plan-sub-outcome]")!.textContent).toBe("（出错结束）");
    expect(li.querySelector("[data-plan-sub-box]")).toBeNull(); // 没给时限：跟题的时限走，不写
    // 没派出去的没有会话，不给“看它的会话”；“在过程里看”跳到分派那一步
    fireEvent.click(row(c, 2)!.querySelector('[data-action="plan-open"]')!);
    const li2 = row(c, 2)!.querySelector<HTMLElement>(`[data-plan-sub="${s2}"]`)!;
    expect(li2.querySelector('[data-action="plan-sub-lease"]')).toBeNull();
    fireEvent.click(li2.querySelector('[data-action="plan-sub-locate"]')!);
    await waitFor(() => expect(c.querySelector(`[data-para="p:e${s2.slice(3)}"]`)?.getAttribute("data-selected")).toBe("true"));
    const step = c.querySelector(`[data-para="p:e${s2.slice(3)}"]`)!.textContent!;
    expect(step).toContain("把第 2 项交给子任务");
    expect(step).toContain("分到 $0.10");
    expect(step).toContain("限时 45 秒");
  });
});
