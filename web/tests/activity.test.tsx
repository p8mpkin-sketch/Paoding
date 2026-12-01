// 会话活动面板撤掉之后（cz 2026-12-01）：它原来承担的东西各有去处——
// 状态、在做什么、用时花费在过程的进度带上；入账说明在进度带末尾；指导与叫停在进度带右侧；
// 右栏会话上的入口改成落到过程里那个会话的章节；带标记的条目照旧从活动端点直接取。
import { cleanup, fireEvent, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { Cockpit } from "../src/pages/Cockpit";
import { renderWith, rig } from "./helpers";

afterEach(cleanup);

const $ = (c: HTMLElement, sel: string) => c.querySelector<HTMLElement>(sel);

async function firstSolve(r: ReturnType<typeof rig>, pid: string): Promise<string> {
  for (let i = 0; i < 200; i++) {
    const e = (await r.api.events(pid, 0).catch(() => null))?.events.find((x) => x.kind === "lease" && (x.body as { kind?: string }).kind === "solve");
    if (e) return `l_${e.seq}`;
    await new Promise((res) => setTimeout(res, 5));
  }
  throw new Error(`${pid} 没有求解会话`);
}
async function story(container: HTMLElement) {
  await waitFor(() => expect($(container, '[data-task-tab="steps"]')).not.toBeNull());
  fireEvent.click($(container, '[data-task-tab="steps"]')!);
  return waitFor(() => { const t = $(container, "[data-story]"); expect(t?.querySelector("[data-para]")).not.toBeNull(); return t!; });
}

describe("会话活动面板撤掉之后", () => {
  it("开放道在跑（demo-7）：页面上没有面板；进度带上有状态、在做什么、用时花费、入账说明，右侧有指导与叫停", async () => {
    const r = rig();
    const { container } = renderWith(r, <Cockpit pid="demo-7" asOf={null} node={null} />);
    const st = await story(container);
    expect($(container, "[data-activity]")).toBeNull();
    expect($(container, '[data-action="activity-show"]')).toBeNull();
    const band = $(st, "[data-story-band]")!;
    await waitFor(() => expect($(band, "[data-band-state]")!.textContent).toContain("在做"));
    await waitFor(() => expect($(band, "[data-band-doing]")!.textContent).toContain("两个失败都在 test_dates.py"));
    expect($(band, "[data-band-spent]")!.textContent).toBe("$0.24");
    expect($(band, "[data-band-elapsed]")!.textContent).toMatch(/^\d\d:\d\d$/);
    // 入账说明：数的是这个会话的活动条目里已经入账的有几条；还没入账的那几条在原始面板里照旧标“未入账”
    const m = /^已入账 (\d+) \/ (\d+) 条$/.exec($(band, "[data-band-ledger]")!.textContent!)!;
    expect(Number(m[1])).toBeGreaterThan(0);
    expect(Number(m[1])).toBeLessThan(Number(m[2]));
    // 指导与叫停：页头的还在，进度带上另有一份（翻下去以后够得着）
    expect($(band, '[data-band-actions] [data-action="band-inject"]')).not.toBeNull();
    expect($(band, '[data-band-actions] [data-action="band-halt"]')).not.toBeNull();
    expect(container.querySelectorAll('[data-action="halt"]')).toHaveLength(1);
    fireEvent.click($(band, '[data-action="band-inject"]')!);
    await waitFor(() => expect($(container, '[data-action="open-inject"]')!.getAttribute("aria-pressed")).toBe("true"));
    // 正在做的那条命令在记录最后一段里
    const last = [...st.querySelectorAll<HTMLElement>('[data-para-type="work"]')].at(-1)!;
    expect($(last, '[data-flag="now"]')).not.toBeNull();
    fireEvent.click($(last, '[data-action="para-toggle"]')!);
    await waitFor(() => expect(last.textContent).toContain("git checkout 71aa03b"));
    expect(r.fetch.calls.some((c) => c.url.includes("/activity"))).toBe(true);
  });

  it("会话已结束（demo-6）：右栏会话上的“看过程”落到过程里这个会话的章节；任务已结束，进度带上没有叫停", async () => {
    const r = rig();
    const { container } = renderWith(r, <Cockpit pid="demo-6" asOf={null} node={null} />);
    const btn = await waitFor(() => { const b = $(container, '[data-lease] [data-action="lease-activity"]'); expect(b).not.toBeNull(); return b!; });
    expect(btn.textContent).toBe("看过程");
    const lid = btn.closest("[data-lease]")!.getAttribute("data-lease")!;
    fireEvent.click(btn);
    const st = await waitFor(() => { const t = $(container, "[data-story]"); expect(t?.querySelector("[data-chapter]")).not.toBeNull(); return t!; });
    expect($(container, '[role="tabpanel"]')!.getAttribute("data-pane")).toBe("steps");
    await waitFor(() => expect($(st, '[data-chapter-kind="lease"][data-selected="true"]')!.textContent).toContain(lid));
    expect($(container, "[data-activity]")).toBeNull();
    // 进度带上是最近的那个会话（复核）：它没有登记进事件账的活动，所以没有入账说明
    expect($(st, "[data-band-ledger]")).toBeNull();
    expect($(st, '[data-action="band-halt"]')).toBeNull();
  });

  it("回放（demo-7 拨到第一次 exec 入账那一刻）：只排那一刻已入账的条目，不轮询、不标未入账；进度带上没有操作", async () => {
    const r = rig();
    const live = await r.api.activity((await firstSolve(r, "demo-7")), 0);
    const first = live.items.find((x) => x.kind === "result" && x.artifact)! as { artifact: string };
    const seq = Number(first.artifact.slice(2));
    const { container } = renderWith(r, <Cockpit pid="demo-7" asOf={seq} node={null} />);
    const st = await story(container);
    await waitFor(() => expect($(st, "[data-band-ledger]")!.textContent).toMatch(/^已入账 \d+ 条$/));
    expect($(st, "[data-band-actions]")).toBeNull();
    fireEvent.click($(st, '[data-action="story-expand"]')!);
    await waitFor(() => expect(st.querySelectorAll("[data-act]")).toHaveLength(1));
    expect(st.textContent).not.toContain("未入账");
    const before = r.fetch.calls.filter((c) => c.url.includes("/activity")).length;
    await new Promise((res) => setTimeout(res, 50));
    expect(r.fetch.calls.filter((c) => c.url.includes("/activity")).length).toBe(before);
    // 拨到入账之前：那一刻还没有入账的活动
    const early = await r.api.activity(await firstSolve(r, "demo-7"), 0, seq - 1);
    expect(early.items).toEqual([]);
    expect(early.status).toBe("none");
  });

  it("严格道（demo-1）：右栏会话行上没有“看过程”；过程追踪仍读各会话的活动（判定会话除外）；没有活动的会话没有入账说明", async () => {
    const r = rig();
    const { container } = renderWith(r, <Cockpit pid="demo-1" asOf={null} node={null} />);
    await waitFor(() => expect(container.querySelectorAll("[data-lease]").length).toBeGreaterThan(0));
    expect($(container, "[data-activity]")).toBeNull();
    expect($(container, '[data-action="lease-activity"]')).toBeNull();
    const st = await story(container);
    expect($(st, "[data-band-ledger]")).toBeNull();
    // 判定会话在判定箱里跑，没有 CLI 活动，不去读
    const judges = (await r.api.status("demo-1")).leases.filter((l) => l.kind === "judge" || l.kind === "rejudge").map((l) => l.id);
    expect(r.fetch.calls.filter((c) => judges.some((j) => c.url.includes(`/leases/${j}/activity`)))).toEqual([]);
  });
});
