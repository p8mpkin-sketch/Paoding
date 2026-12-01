// 任务详情 v6：轨迹合并（纯函数）与任务页的过程追踪、执行图、文件两栏、概要条、右栏模型调用。
import { cleanup, fireEvent, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import type { ActItem } from "../src/api/activity-types";
import type { Event } from "../src/api/types";
import { layoutExec } from "../src/model/execgraph";
import { buildTrace, dur, matches, tok } from "../src/model/trace";
import { Cockpit } from "../src/pages/Cockpit";
import { renderWith, rig } from "./helpers";

afterEach(cleanup);
// jsdom 没有 ResizeObserver，执行图的画布（React Flow）要用
globalThis.ResizeObserver ??= class { observe() {} unobserve() {} disconnect() {} } as unknown as typeof ResizeObserver;

const $ = (c: ParentNode, sel: string) => c.querySelector<HTMLElement>(sel);
let seq = 0;
const ev = (kind: string, body: Record<string, unknown>, actor: Partial<Event["actor"]> = { kind: "sinan", id: "sinan" }, ts?: number): Event => {
  seq++;
  return { v: 1, seq, problem_id: "p", ts: ts ?? seq * 1000, actor: { kind: "sinan", id: "sinan", ...actor } as Event["actor"], kind, body, idem_key: `k${seq}`, prev_hash: "", hash: "" } as unknown as Event;
};

/** 逐条的记录现在在“结构 → 执行轨迹”（“过程”一栏是工作记录，见 tests/story.test.tsx）。 */
async function openTrace(container: HTMLElement) {
  fireEvent.click(container.querySelector<HTMLElement>('[data-task-tab="struct"]')!);
  fireEvent.click(await waitFor(() => { const b = container.querySelector<HTMLElement>('[data-action="struct-trace"]'); expect(b).not.toBeNull(); return b!; }));
}

describe("轨迹合并（纯函数）", () => {
  it("事件与活动按时刻合成；exec 留档并进那次工具调用；cost 与 turn 数目相同时按序号配对；会话中途的指导排进那个会话", () => {
    seq = 0;
    const open = ev("open_problem", { title: "t" }, { kind: "human", id: "me" });
    const lease = ev("lease", { kind: "solve", holder: "sinan" });
    const L = `l_${lease.seq}`;
    const art = ev("register_artifact", { class: "exec", size: 10, producer: { actor: "executor", session: L }, exec: { tool: "shell", command: "ls", exit_code: 0 } }, { kind: "executor", id: "x" });
    const hint = ev("hint", { text: "看看 README" }, { kind: "human", id: "me" });
    const c1 = ev("cost", { task_id: L, model: "m", tokens_in: 100, tokens_cached: 0, tokens_out: 10, usd_milli: 5 }, { kind: "adapter", id: "a", session: L });
    const c2 = ev("cost", { task_id: L, model: "m", tokens_in: 200, tokens_cached: 50, tokens_out: 20, usd_milli: 7 }, { kind: "adapter", id: "a", session: L });
    const rel = ev("release", { lease: L, outcome: "done" });
    const items: ActItem[] = [
      { n: 1, round: 1, kind: "think", text: "先列目录", t: 100 },
      { n: 2, round: 1, kind: "turn", model: "m", in: 100, out: 10, cache_read: 0, cache_write: 0, stop: "tool_use", t: 200 },
      { n: 3, round: 1, kind: "call", tool: "exec", gist: "ls", id: "c1", t: 300 },
      { n: 4, round: 1, kind: "result", id: "c1", ok: true, gist: "a b", artifact: `a_${art.seq}`, size: 3, t: 1100 },
      { n: 5, round: 1, kind: "turn", model: "m", in: 200, out: 20, cache_read: 50, cache_write: 0, stop: "end_turn", t: 3000 },
      { n: 6, round: 1, kind: "say", text: "做完了", t: 3100 },
    ];
    const tr = buildTrace([open, lease, art, hint, c1, c2, rel], { [L]: { items, anchored: 6, live: false, now: null } });
    // exec 留档并进工具调用，不重复列；cost 不单列
    expect(tr.entries.filter((x) => x.artifact === `a_${art.seq}`)).toHaveLength(1);
    expect(tr.entries.some((x) => x.kind === "cost")).toBe(false);
    const call = tr.entries.find((x) => x.kind === "call")!;
    expect(call).toMatchObject({ state: "ok", dur: 800, tool: "exec", lease: L });
    const turns = tr.entries.filter((x) => x.kind === "turn");
    expect(turns.map((x) => x.cost?.usd_milli)).toEqual([5, 7]);
    // 指导发生在会话进行中：排进会话，归属仍是任务级
    const h = tr.entries.find((x) => x.ev?.kind === "hint")!;
    expect(h).toMatchObject({ lease: null, during: L });
    const g = tr.sessions[0];
    expect(g).toMatchObject({ lease: L, kind: "solve", active: false, outcome: "done", turns: 2, calls: 1, failed: 0, usd_milli: 12, model: "m" });
    expect(g.tokens).toEqual({ in: 300, out: 30, cache_read: 50 });
    expect(tr.totals).toMatchObject({ sessions: 1, live: 0, turns: 2, calls: 1, tokensIn: 300, usd_milli: 12, models: ["m"] });
    expect(tr.counts).toMatchObject({ think: 1, turn: 2, tool: 1, exec: 1, error: 0, human: 2 });
    // 块：新建在前，会话一块
    expect(tr.blocks.map((b) => b.type)).toEqual(["entry", "session"]);
    // 筛选与搜索
    expect(tr.entries.filter((x) => matches(x, "exec", "", null))).toHaveLength(1);
    expect(tr.entries.filter((x) => matches(x, "all", "README", null)).map((x) => x.ev?.kind)).toEqual(["hint"]);
    expect(tr.entries.filter((x) => matches(x, "all", "", L)).length).toBe(g.entries.length);
  });

  it("cost 与 turn 对不上就各自单列；没有活动的会话以代理计量算模型调用；回放（没有 t）跟着留档的时刻排", () => {
    seq = 0;
    const lease = ev("lease", { kind: "solve" });
    const L = `l_${lease.seq}`;
    const art = ev("register_artifact", { class: "exec", producer: { session: L }, exec: { tool: "shell", command: "make", exit_code: 2 } }, { kind: "executor", id: "x" }, 50_000);
    const c = ev("cost", { task_id: L, model: "m", tokens_in: 900, tokens_cached: 0, tokens_out: 90, usd_milli: 40 }, { kind: "adapter", id: "a", session: L }, 60_000);
    const items: ActItem[] = [
      { n: 1, round: 1, kind: "turn", model: "m", in: 1, out: 1, cache_read: 0, cache_write: 0, stop: "max_tokens" },
      { n: 2, round: 1, kind: "turn", model: "m", in: 1, out: 1, cache_read: 0, cache_write: 0, stop: "tool_use" },
      { n: 3, round: 1, kind: "call", tool: "exec", gist: "make", id: "c" },
      { n: 4, round: 1, kind: "result", id: "c", ok: false, gist: "error", artifact: `a_${art.seq}` },
    ];
    const tr = buildTrace([lease, art, c], { [L]: { items, anchored: 4, live: true, now: null } });
    const cost = tr.entries.find((x) => x.kind === "cost")!;
    expect(cost.cost!.usd_milli).toBe(40);
    expect(tr.entries.filter((x) => x.kind === "turn").every((x) => !x.cost)).toBe(true);
    const call = tr.entries.find((x) => x.kind === "call")!;
    expect(call.state).toBe("bad");
    expect(call.dur).toBeNull();
    expect(call.at).toBe(50_000 - 1); // 没有 t：跟着留档登记的时刻
    expect(tr.counts.error).toBe(2); // 出错的命令 + 输出到上限被截断
    expect(tr.sessions[0].active).toBe(true);

    seq = 0;
    const l2 = ev("lease", { kind: "reason" });
    const c2 = ev("cost", { task_id: `l_${l2.seq}`, model: "x", tokens_in: 10, tokens_cached: 4, tokens_out: 2, usd_milli: 3 }, { kind: "adapter", id: "a", session: `l_${l2.seq}` });
    const t2 = buildTrace([l2, c2], {});
    expect(t2.sessions[0]).toMatchObject({ turns: 1, usd_milli: 3, model: "x", tokens: { in: 10, out: 2, cache_read: 4 } });
  });

  it("执行图布局：“你”泳道在最上；一个跑完再起的会话之间连接力；人的操作连到它之后的第一步；完整档挂出留档", () => {
    seq = 0;
    const a = ev("lease", { kind: "explore", target: "i_1" });
    const A = `l_${a.seq}`;
    const art = ev("register_artifact", { class: "exec", producer: { session: A }, exec: { tool: "http_get", command: "get /", exit_code: 0 } }, { kind: "executor", id: "x" });
    const ra = ev("release", { lease: A, outcome: "done" });
    const h = ev("hint", { text: "换个端口" }, { kind: "human", id: "me" });
    const b = ev("lease", { kind: "explore", target: "i_1" });
    const B = `l_${b.seq}`;
    const art2 = ev("register_artifact", { class: "exec", producer: { session: B }, exec: { tool: "http_get", command: "get /2", exit_code: 0 } }, { kind: "executor", id: "x" });
    const tr = buildTrace([a, art, ra, h, b, art2], {});
    expect(tr.sessions.map((g) => g.after)).toEqual([null, A]);
    // 执行图：两个会话各一个框，先后相接不叠在一列；会话之间人的那条指导是主线上单独的一个节点
    const g = layoutExec(tr, new Set(), 1.6);
    const boxes = g.boxes.filter((x) => x.type === "session");
    expect(boxes.map((x) => x.lease)).toEqual([A, B]);
    expect(boxes[0].x !== boxes[1].x || boxes[0].y !== boxes[1].y).toBe(true);
    const hn = g.nodes.find((n) => n.lease === null)!;
    expect(hn).toMatchObject({ state: "you", type: "step" });
    expect(hn.entries[0].ev?.kind).toBe("hint");
    expect(g.nodes.map((n) => n.lease)).toEqual([A, null, B]);
    expect(g.wires.length).toBeGreaterThanOrEqual(2);
  });

  it("短写：token 与耗时", () => {
    expect([tok(812), tok(4200), tok(84_000), tok(312_000), tok(1_500_000)]).toEqual(["812", "4.2k", "84k", "312k", "1.5M"]);
    expect([dur(null), dur(420), dur(2400), dur(61_000)]).toEqual(["—", "420ms", "2.4s", "1m01s"]);
  });
});

describe("任务页：过程追踪、执行图、文件、概要条", () => {
  it("开放道在跑（demo-7）：过程里有思考、模型调用（token、停止原因、按序号配上的花费）、进行中的命令；可筛可搜", async () => {
    const r = rig();
    const { container } = renderWith(r, <Cockpit pid="demo-7" asOf={null} node={null} />);
    const sum = await waitFor(() => { const s = $(container, "[data-trace-summary]"); expect(s?.textContent).toContain("模型调用4"); return s!; });
    expect(sum.textContent).toContain("失败 1");
    await openTrace(container);
    const trace = await waitFor(() => { const t = $(container, "[data-trace]"); expect(t?.querySelectorAll('[data-kind="turn"]').length).toBe(4); return t!; });
    expect(trace.querySelectorAll('[data-kind="think"]')).toHaveLength(2);
    expect($(trace, '[data-kind="turn"] [data-turn-cost]')!.textContent).toBe("$0.05");
    expect($(trace, '[data-kind="turn"] [data-stop]')!.textContent).toBe("要调工具");
    expect(trace.querySelector('[data-call-state="now"]')).not.toBeNull();
    expect($(trace, '[data-trace-session]')!.getAttribute("data-active")).toBe("true");
    expect($(trace, '[data-action="trace-follow"]')!.getAttribute("aria-pressed")).toBe("true");
    // 只看出错
    fireEvent.click($(trace, '[data-filter="error"]')!);
    await waitFor(() => expect(trace.querySelectorAll("[data-step]")).toHaveLength(1));
    expect($(trace, "[data-step]")!.textContent).toContain("python -m pytest -q");
    // 搜索思考全文
    fireEvent.click($(trace, '[data-filter="all"]')!);
    fireEvent.change($(trace, "[data-trace-search]")!, { target: { value: "时区" } });
    await waitFor(() => expect(trace.querySelectorAll("[data-step]")).toHaveLength(1));
    expect($(trace, "[data-step]")!.getAttribute("data-kind")).toBe("think");
    // 概要：只看思考与模型调用之外的
    fireEvent.change($(trace, "[data-trace-search]")!, { target: { value: "" } });
    fireEvent.click($(trace, '[data-action="trace-brief"]')!);
    await waitFor(() => expect(trace.querySelectorAll('[data-kind="turn"], [data-kind="think"]')).toHaveLength(0));
  });

  it("概要条的数字点了跳到过程并套上筛选；右栏列出模型调用、token 与缓存命中", async () => {
    const r = rig();
    const { container } = renderWith(r, <Cockpit pid="demo-7" asOf={null} node={null} />);
    const btn = await waitFor(() => { const b = $(container, '[data-summary="tool"]'); expect(b?.textContent).toContain("4"); return b!; });
    fireEvent.click(btn);
    await waitFor(() => expect($(container, "[data-trace]")?.getAttribute("data-filter")).toBe("tool"));
    const rail = await waitFor(() => { const s = $(container, "[data-rail-calls]"); expect(s).not.toBeNull(); return s!; });
    expect(rail.textContent).toContain("4 次");
    expect($(rail, "[data-rail-tokens-in]")!.textContent).toBe("21.9k");
    expect($(rail, "[data-rail-cache]")!.textContent).toMatch(/^\d+%$/);
  });

  it("结构（demo-7）：执行图里会话是一个框，在做的命令单独成点；点节点在检视里看详情，“在过程里定位”跳回过程选中那一条", async () => {
    const r = rig();
    const { container } = renderWith(r, <Cockpit pid="demo-7" asOf={null} node={null} />);
    await waitFor(() => expect($(container, '[data-task-tab="struct"]')).not.toBeNull());
    fireEvent.click($(container, '[data-task-tab="struct"]')!);
    const g = await waitFor(() => { const x = $(container, "[data-exec-graph]"); expect(x?.querySelectorAll("[data-node]").length).toBeGreaterThan(3); return x!; });
    expect(g.querySelectorAll('[data-box^="b:"][data-lane]')).toHaveLength(1);                 // 一个会话一个框，没有泳道标签栏
    expect(g.querySelector(".xg-lanes")).toBeNull();
    const node = $(g, '[data-node-state="now"]')!;
    expect(node.getAttribute("data-node-name")).toContain("git checkout 71aa03b");
    expect(node.getAttribute("data-node-name")).toContain("在做");
    expect($(g, "[data-exec-inspect]")).toBeNull();                                              // 不选节点时检视不占地方
    fireEvent.click(node);
    await waitFor(() => expect($(g, "[data-exec-inspect]")!.textContent).toContain("git checkout 71aa03b"));
    expect(node.getAttribute("aria-pressed")).toBe("true");
    fireEvent.click($(g, '[data-action="xg-insp-close"]')!);
    await waitFor(() => expect($(g, "[data-exec-inspect]")).toBeNull());
    fireEvent.click(node);
    fireEvent.click(await waitFor(() => { const b = $(g, '[data-action="xg-locate"]'); expect(b).not.toBeNull(); return b!; }));
    const trace = await waitFor(() => { const t = $(container, "[data-trace]"); expect(t).not.toBeNull(); return t!; });
    await waitFor(() => expect($(trace, '[data-step][data-selected="true"]')?.textContent).toContain("git checkout 71aa03b"));
  });

  it("结构（demo-9）：段可以收成骨架、再展开；点一段，检视里一行一条列出它的成员；全屏按 Esc 退出", async () => {
    const r = rig();
    const { container } = renderWith(r, <Cockpit pid="demo-9" asOf={null} node={null} />);
    await waitFor(() => expect($(container, '[data-task-tab="struct"]')).not.toBeNull());
    fireEvent.click($(container, '[data-task-tab="struct"]')!);
    const g = await waitFor(() => { const x = $(container, "[data-exec-graph]"); expect(x?.querySelectorAll("[data-node]").length).toBeGreaterThan(10); return x!; });
    // 不多：缺省全部展开，没有段节点；展开的段的头一步上有收起的把手
    const full = Number(g.getAttribute("data-nodes"));
    expect(g.getAttribute("data-runs-folded")).toBe("0");
    expect(g.querySelectorAll('[data-node-kind="run"]')).toHaveLength(0);
    expect(g.querySelectorAll('[data-action="xg-run-close"]')).toHaveLength(3);
    // 骨架：连续的几步并成组，组上写的是这一组里第一条自述的首句与步数；在做的、人的操作不在组里；出错的并在组里，数在角标上
    fireEvent.click($(g, '[data-action="xg-fold-all"]')!);
    await waitFor(() => expect(g.getAttribute("data-level")).toBe("skeleton"));
    const skeleton = Number(g.getAttribute("data-nodes"));
    const groups = [...g.querySelectorAll('[data-node-kind="group"]')];
    expect(groups.length).toBeGreaterThan(0);
    expect(skeleton).toBeLessThan(full / 2);
    expect(groups.every((n) => /共 \d+ 步/.test(n.getAttribute("data-node-name") ?? ""))).toBe(true);
    const badges = [...g.querySelectorAll("[data-node-fails]")];
    expect(badges.reduce((a, b) => a + Number(b.getAttribute("data-node-fails")), 0) + g.querySelectorAll('[data-node-state="bad"]').length).toBeGreaterThanOrEqual(2);
    expect(badges.length).toBeGreaterThan(0);
    for (const b of badges) {
      expect(b.textContent).toBe(`出错 ${b.getAttribute("data-node-fails")}`);
      expect(b.closest("[data-node-box]")!.querySelector("[data-node]")!.getAttribute("data-node-name")).toContain(`其中 ${b.getAttribute("data-node-fails")} 步出错`);
    }
    expect(g.querySelectorAll('[data-node-state="now"]')).toHaveLength(1);
    expect($(g, "[data-exec-count]")!.textContent).toContain(`${groups.length} 组收着`);
    // 点一个组：检视里是它的每一条；展开它，头一个成员上有收起的把手，收回去节点数复原
    fireEvent.click(groups[0]);
    const gi = await waitFor(() => { const x = $(g, "[data-exec-inspect]"); expect(x).not.toBeNull(); return x!; });
    expect(gi.textContent).toMatch(/一组.*共 \d+ 步/);
    expect(gi.querySelectorAll("[data-row]").length).toBeGreaterThan(1);
    fireEvent.click($(gi, '[data-action="xg-insp-open-group"]')!);
    await waitFor(() => expect(g.querySelectorAll('[data-node-kind="group"]')).toHaveLength(groups.length - 1));
    expect(g.querySelectorAll('[data-action="xg-group-close"]')).toHaveLength(1);
    expect(g.getAttribute("data-level")).toBe("mixed");
    fireEvent.click($(g, '[data-action="xg-group-close"]')!);
    await waitFor(() => expect(Number(g.getAttribute("data-nodes"))).toBe(skeleton));
    // 展开到步：三段各一个节点，带次数
    fireEvent.click($(g, '[data-action="xg-open-steps"]')!);
    await waitFor(() => expect(g.querySelectorAll('[data-node-kind="run"]')).toHaveLength(3));
    expect(g.querySelectorAll('[data-node-kind="group"]')).toHaveLength(0);
    expect(Number(g.getAttribute("data-nodes"))).toBeLessThan(full);
    expect([...g.querySelectorAll('[data-action="xg-run-open"]')].map((b) => b.textContent)).toEqual(["×10", "×3", "×3"]);
    expect($(g, "[data-exec-count]")!.textContent).toContain("3 段收着");
    // 出错的、在做的没有被并进段里
    expect(g.querySelectorAll('[data-node-state="bad"]').length).toBeGreaterThanOrEqual(2);
    expect(g.querySelectorAll('[data-node-state="now"]')).toHaveLength(1);
    // 点一段：检视里一行一条，十次读文件连同它们的模型调用
    const run = $(g, '[data-node-kind="run"]')!;
    expect(run.getAttribute("data-node-name")).toContain("连续 10 次");
    fireEvent.click(run);
    const insp = await waitFor(() => { const x = $(g, "[data-exec-inspect]"); expect(x).not.toBeNull(); return x!; });
    expect(insp.textContent).toContain("连续 10 次");
    expect(insp.querySelectorAll('[data-row][data-kind="call"]')).toHaveLength(10);
    expect(insp.querySelectorAll("[data-row-detail]")).toHaveLength(0);                          // 段的成员先一行一条，点开才有全文
    fireEvent.click(insp.querySelector('[data-row][data-kind="call"] .tr-line')!);
    await waitFor(() => expect(insp.querySelectorAll("[data-row-detail]")).toHaveLength(1));
    // 从检视里把这一段在图上展开：段节点没了，换成它的十步
    fireEvent.click($(insp, '[data-action="xg-insp-open-run"]')!);
    await waitFor(() => expect(g.querySelectorAll('[data-node-kind="run"]')).toHaveLength(2));
    expect($(g, "[data-exec-inspect]")).toBeNull();
    // 头一步上的把手收回去
    fireEvent.click($(g, '[data-action="xg-run-close"]')!);
    await waitFor(() => expect(g.querySelectorAll('[data-node-kind="run"]')).toHaveLength(3));
    fireEvent.click($(g, '[data-action="xg-open-all"]')!);
    await waitFor(() => expect(Number(g.getAttribute("data-nodes"))).toBe(full));
    // 全屏
    fireEvent.click($(g, '[data-action="xg-full"]')!);
    await waitFor(() => expect(g.getAttribute("data-full")).toBe("true"));
    fireEvent.keyDown(window, { key: "Escape" });
    await waitFor(() => expect(g.getAttribute("data-full")).toBe("false"));
  });

  it("严格判定（demo-1）：结构缺省是推理图，可以切到执行图", async () => {
    const r = rig();
    const { container } = renderWith(r, <Cockpit pid="demo-1" asOf={null} node={null} />);
    await waitFor(() => expect($(container, '[data-task-tab="struct"]')).not.toBeNull());
    fireEvent.click($(container, '[data-task-tab="struct"]')!);
    await waitFor(() => expect($(container, ".tk-struct .main")).not.toBeNull());
    fireEvent.click($(container, '[data-action="struct-exec"]')!);
    await waitFor(() => expect($(container, "[data-exec-graph] [data-node]")).not.toBeNull());
    expect($(container, ".tk-struct")).toBeNull();
  });

  it("文件（demo-6）：左边按来源分组，右边预览选中的那份；可搜命令", async () => {
    const r = rig();
    const { container } = renderWith(r, <Cockpit pid="demo-6" asOf={null} node={null} />);
    await waitFor(() => expect($(container, '[data-task-tab="files"]')).not.toBeNull());
    fireEvent.click($(container, '[data-task-tab="files"]')!);
    const files = await waitFor(() => { const f = $(container, "[data-files-two]"); expect(f?.querySelectorAll("[data-file]").length).toBeGreaterThan(5); return f!; });
    expect([...files.querySelectorAll("[data-file-group]")].map((x) => x.getAttribute("data-file-group"))).toEqual(["exec", "authored", "input", "knowledge"]);
    await waitFor(() => expect($(files, "[data-file-preview] [data-artifact]")).not.toBeNull());
    const second = files.querySelectorAll<HTMLElement>("[data-file]")[1];
    fireEvent.click(second);
    await waitFor(() => expect($(files, "[data-file-preview]")!.getAttribute("data-file-preview")).toBe(second.getAttribute("data-file")));
    fireEvent.change($(files, "[data-file-search]")!, { target: { value: "crewai" } });
    await waitFor(() => expect(files.querySelectorAll("[data-file]")).toHaveLength(1));
  });
});

describe("过程列表：一条一行、点开才有全文、关键状态一行可见、连续同类合并（假后端 demo-9：一场长会话）", () => {
  const open9 = async () => {
    const r = rig();
    const v = renderWith(r, <Cockpit pid="demo-9" asOf={null} node={null} />);
    await waitFor(() => expect($(v.container, '[data-task-tab="steps"]')).not.toBeNull());
    await openTrace(v.container);
    const trace = await waitFor(() => { const t = $(v.container, "[data-trace]"); expect(t?.querySelectorAll("[data-run]").length).toBe(3); return t!; });
    return { ...v, trace };
  };
  const line = (row: Element) => row.querySelector<HTMLElement>(":scope > .tr-line")!;

  it("默认每条只有一行摘要：思考取首句、命令取首行；点开才有思考全文、命令全文与输出；再点收起", async () => {
    const { trace } = await open9();
    expect(trace.querySelector("[data-row-detail]")).toBeNull();
    const think = $(trace, '[data-kind="think"]')!;
    expect(think.textContent).toContain("先摸清仓库结构，再找 parse_date 的全部调用方。");
    expect(think.textContent).not.toContain("别凭函数名猜");             // 第二句在全文里
    fireEvent.click(line(think));
    await waitFor(() => expect($(think, "[data-think-full]")!.textContent).toContain("别凭函数名猜"));
    expect(think.getAttribute("data-open")).toBe("true");
    expect($(think, '[data-action="row-toggle"]')!.getAttribute("aria-expanded")).toBe("true");
    fireEvent.click($(think, '[data-action="row-toggle"]')!);
    await waitFor(() => expect($(think, "[data-row-detail]")).toBeNull());
    // 多行的命令：行上只有首行；点开是全文
    const now = trace.querySelector('[data-call-state="now"]')!.closest("[data-step]")!;
    expect(line(now).textContent).toContain("git stash && python - <<'PY'");
    expect(line(now).textContent).not.toContain("fromisoformat");
    fireEvent.click(line(now));
    await waitFor(() => expect($(now, "[data-call-command]")!.textContent).toContain("datetime.fromisoformat('2024-03-10T02:30:00-05:00')"));
    // 有输出的命令：点开看输出与执行记录
    const ls = [...trace.querySelectorAll<HTMLElement>('[data-tool="exec"]')].find((x) => x.textContent!.includes("ls -la src tests"))!;
    expect($(ls, "[data-call-output]")).toBeNull();
    fireEvent.click(line(ls));
    await waitFor(() => expect($(ls, "[data-call-output]")!.textContent).toContain("test_dates.py"));
    expect($(ls, '[data-action="trace-evidence"]')).not.toBeNull();
  });

  it("关键状态在一行里就看得见：出错与退出码、输出被截断、模型输出到上限、人的指导", async () => {
    const { trace } = await open9();
    const cut = $(trace, '[data-flags~="truncated"]')!;
    expect(line(cut).textContent).toContain("python -m pytest -q --maxfail=50");
    expect($(line(cut), '[data-flag="truncated"]')!.textContent).toBe("输出被截断");
    expect($(line(cut), '[data-flag="exit"]')!.textContent).toBe("退出码 1");
    expect($(line(cut), '[data-call-state="bad"]')!.textContent).toBe("出错");
    const top = $(trace, '[data-flags~="cut"]')!;
    expect(top.getAttribute("data-kind")).toBe("turn");
    expect($(line(top), '[data-flag="cut"]')!.textContent).toBe("到输出上限");
    const web = $(trace, '[data-tool="WebFetch"]')!;
    expect(web.classList.contains("bad")).toBe(true);
    expect($(line(web), '[data-call-state="bad"]')).not.toBeNull();
    const hint = $(trace, '[data-trace-session] [data-flags~="human"][data-kind="human"]')!;
    expect(hint.classList.contains("you")).toBe(true);
    expect(line(hint).textContent).toContain("先只看 tests/test_dates.py");
    expect(trace.querySelectorAll(".tr-row.bad")).toHaveLength(3);          // 两次非零退出、一次没联上网
  });

  it("连续同类并成一行带计数，点开才逐条看；出错的、在途的、带自述的不并进去", async () => {
    const { trace } = await open9();
    const runs = [...trace.querySelectorAll<HTMLElement>("[data-run]")];
    expect(runs.map((x) => `${x.getAttribute("data-run-sig")}×${x.getAttribute("data-run-count")}`)).toEqual(["Read×10", "exec:cat×3", "exec:sed×3"]);
    expect($(runs[0], "[data-run-times]")!.textContent).toBe("连续 10 次");
    expect(line(runs[0]).textContent).toContain("src/dates.py");
    expect(trace.querySelectorAll('[data-tool="Read"]')).toHaveLength(0);     // 成员收着
    // 第四次 cat 前面有一段自述，单独一行；出错的 pytest、在途的 exec 也各自一行
    expect([...trace.querySelectorAll<HTMLElement>('[data-step][data-tool="exec"]')].map((x) => line(x).textContent!).filter((t) => t.includes("cat ")).length).toBe(1);
    fireEvent.click(line(runs[0]));
    await waitFor(() => expect(runs[0].querySelectorAll('[data-step][data-tool="Read"]')).toHaveLength(10));
    expect($(runs[0], "[data-run-members]")!.getAttribute("data-run-members")).toBe("21");   // 十次调用、十次模型调用、中间一段思考
    expect(runs[0].querySelectorAll('[data-kind="think"]')).toHaveLength(1);
    // 成员也是一行一条，可以再点开
    const m = runs[0].querySelector<HTMLElement>('[data-step][data-tool="Read"]')!;
    fireEvent.click(line(m));
    await waitFor(() => expect($(m, "[data-call-output]")!.textContent).toContain("parse_date(raw)"));
    fireEvent.click($(runs[0], '[data-action="run-toggle"]')!);
    await waitFor(() => expect(runs[0].querySelectorAll("[data-step]")).toHaveLength(0));
    // 概要档：成员里只剩调用
    fireEvent.click($(trace, '[data-action="trace-brief"]')!);
    fireEvent.click(line(runs[0]));
    await waitFor(() => expect($(runs[0], "[data-run-members]")!.getAttribute("data-run-members")).toBe("10"));
  });

  it("筛选或搜索时不合并：要找的条目直接排出来；清掉之后又并回去", async () => {
    const { trace } = await open9();
    fireEvent.click($(trace, '[data-filter="tool"]')!);
    await waitFor(() => expect(trace.querySelectorAll("[data-run]")).toHaveLength(0));
    expect(trace.querySelectorAll('[data-step][data-kind="call"]')).toHaveLength(23);
    fireEvent.click($(trace, '[data-filter="all"]')!);
    await waitFor(() => expect(trace.querySelectorAll("[data-run]")).toHaveLength(3));
    fireEvent.change($(trace, "[data-trace-search]")!, { target: { value: "calendar/ics" } });
    await waitFor(() => expect(trace.querySelectorAll("[data-step]")).toHaveLength(2));   // rg 的输出里有它，Read 那一次也是
    expect(trace.querySelectorAll("[data-run]")).toHaveLength(0);
  });

  it("全部展开：每一行、每一组都开着；全部收起：回到一条一行。单独点过的行也一起归位", async () => {
    const { trace } = await open9();
    const expand = $(trace, '[data-action="trace-expand"]') as HTMLButtonElement, collapse = $(trace, '[data-action="trace-collapse"]') as HTMLButtonElement;
    expect(collapse.disabled).toBe(true);
    fireEvent.click(line($(trace, '[data-kind="think"]')!));
    await waitFor(() => expect(collapse.disabled).toBe(false));
    fireEvent.click(expand);
    await waitFor(() => expect(trace.querySelectorAll('[data-step][data-tool="Read"]')).toHaveLength(10));
    const steps = [...trace.querySelectorAll("[data-step]")];
    expect(steps).toHaveLength(62);
    expect(steps.every((x) => x.getAttribute("data-open") === "true" && x.querySelector(":scope > [data-row-detail]") !== null)).toBe(true);
    expect(expand.disabled).toBe(true);
    fireEvent.click(collapse);
    await waitFor(() => expect(trace.querySelector("[data-row-detail]")).toBeNull());
    expect(trace.querySelectorAll("[data-run][data-open='true']")).toHaveLength(0);
  });

  it("键盘：j/k 在行之间走（组算一行，开着时走进成员），Enter 展开或收起选中的那一行", async () => {
    const { trace } = await open9();
    const selected = () => $(trace, '[data-row][data-selected="true"]');
    const press = (key: string) => fireEvent.keyDown(window, { key });
    const run = $(trace, "[data-run]")!;
    for (let i = 0; i < 40 && selected() !== run; i++) press("j");
    expect(selected()).toBe(run);
    press("Enter");
    await waitFor(() => expect(run.getAttribute("data-open")).toBe("true"));
    press("j");
    await waitFor(() => expect(selected()?.closest("[data-run]")).toBe(run));
    expect(selected()!.hasAttribute("data-step")).toBe(true);
    press("Enter");
    await waitFor(() => expect(selected()!.getAttribute("data-open")).toBe("true"));
    press("k");
    await waitFor(() => expect(selected()).toBe(run));
    press("Enter");
    await waitFor(() => expect(run.getAttribute("data-open")).toBe("false"));
  });

  it("从执行图“在过程里定位”到组里的一条：那一组自己打开，选中的就是那一条", async () => {
    const r = rig();
    const { container } = renderWith(r, <Cockpit pid="demo-9" asOf={null} node={null} />);
    await waitFor(() => expect($(container, '[data-task-tab="struct"]')).not.toBeNull());
    fireEvent.click($(container, '[data-task-tab="struct"]')!);
    const node = await waitFor(() => { const n = [...container.querySelectorAll<HTMLElement>("[data-exec-graph] [data-node]")].find((x) => x.getAttribute("data-node-name")!.includes("src/calendar/ics.py")); expect(n).toBeDefined(); return n!; });
    fireEvent.click(node);
    fireEvent.click(await waitFor(() => { const b = $(container, '[data-action="xg-locate"]'); expect(b).not.toBeNull(); return b!; }));
    const hit = await waitFor(() => { const x = $(container, '[data-trace] [data-step][data-selected="true"]'); expect(x).not.toBeNull(); return x!; });
    expect(hit.textContent).toContain("src/calendar/ics.py");
    expect(hit.closest("[data-run]")!.getAttribute("data-open")).toBe("true");
  });
});

