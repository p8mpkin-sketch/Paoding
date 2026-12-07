// 扩权卡上写明“批了也连不上”（体质修炼 007 的网页一侧）。班次模型的开放道任务，会话只开 r1 及以下的规则；
// 图服务在卡的展示里给 ceiling，网页在决定处照实写明，批准照旧可以。做完模型的任务没有这一句。
import { cleanup, fireEvent, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import type { ScopeCardFields, ScopeDisplay } from "../src/api/types";
import { ScopeCard } from "../src/ui/ScopeCard";
import { renderWith, rig, type Rig } from "./helpers";

afterEach(cleanup);

const RELAY = "relay.lab:8810";
const HUMAN = { kind: "human", id: "local" } as const;
const WS = { resource: "workspace", pattern: "", actions: ["read", "write"], risk: "r0" };

/** 一个开放道任务，求解会话申请了 RELAY：风险表没有它时按 r2（risk_from null），有时按那一行。 */
function asked(r: Rig, pid: string, { continuous = false, risk = "r2", row = null as number | null } = {}): string {
  const text = "评测台在 relay.lab:8810 后面。\n";
  const st = r.mock.append(pid, HUMAN, "register_artifact", { hash: r.mock.putBlob(text), size: text.length, media_type: "text/plain", class: "input", producer: { actor: "local" }, parents: [] });
  r.mock.append(pid, HUMAN, "open_problem", {
    title: "连评测台", origin: { statement_ref: `a_${st.seq}`, materials: [] }, goal: { statement: text.trim(), accept: "open" }, scope: [WS],
    budget: { usd_milli: 2000, wall_s: 1800, verify_share: 0.2, bootstrap_share: 0.3 }, env: { base: "default", baseline_ref: "base@1" }, judges: [],
    profile: { info: "complete", judge: "none", reversibility: "r0" }, ...(continuous ? { exec_model: "continuous" } : {}),
  });
  const lease = r.mock.append(pid, { kind: "sinan", id: "sinan" }, "lease", { kind: "solve", holder: "sinan", reserve: { usd_milli: 400, wall_s: 600 }, ttl_s: 600, attempt: 1 });
  const req = r.mock.append(pid, { kind: "adapter", id: "adapter", session: `l_${lease.seq}`, role: "solve" }, "request_scope",
    { rules: [{ resource: "net", pattern: RELAY, actions: ["connect"], risk }], risk_from: [row], why: "连评测台", auto: false, blockers: [] });
  return `r_${req.seq}`;
}
const show = async (r: Rig, pid: string, rid: string) => {
  const { container } = renderWith(r, <ScopeCard pid={pid} requestId={rid} head={r.mock.head(pid)} canWrite />);
  await waitFor(() => expect(container.querySelector('[data-action="approve"]')).not.toBeNull());
  return container;
};
const cardOf = (r: Rig, pid: string, rid: string) => r.api.card<ScopeCardFields, ScopeDisplay>(pid, "scope", rid);
const options = (c: HTMLElement) => [...c.querySelectorAll<HTMLOptionElement>('[data-action="risk"] option')].map((o) => o.textContent);

describe("扩权卡：这个任务的会话只开到哪一档", () => {
  it("班次模型的开放道任务，r2 的申请：写明批了也连不上、风险表里没有它要怎么做；批准照旧可以", async () => {
    const r = rig();
    const rid = asked(r, "shift-r2");
    expect((await cardOf(r, "shift-r2", rid)).display.ceiling).toBe("r1");
    const c = await show(r, "shift-r2", rid);
    const note = c.querySelector('[data-above-ceiling="0"]')!;
    expect(note.textContent).toContain(`这个任务的会话只开 r1 及以下的规则，${RELAY}（r2）批了也连不上，智能体会收到“开不了”。`);
    expect(note.textContent).toContain("它在风险表里没有登记，按缺省 r2 算；要让以后的任务连得上，在设置的风险表里给它登记一行 r1。");
    expect(options(c)).toEqual(["r2（这个任务里连不上）"]);
    const approve = c.querySelector<HTMLButtonElement>('[data-action="approve"]')!;
    expect(approve.disabled).toBe(false);
    fireEvent.click(approve);
    await waitFor(() => expect(c.querySelector("[data-done]")).not.toBeNull());
  });

  it("风险表给它 r1：没有这一句；上调到 r2 才写明连不上", async () => {
    const r = rig();
    const rid = asked(r, "shift-r1", { risk: "r1", row: 0 });
    const c = await show(r, "shift-r1", rid);
    expect(c.querySelector("[data-above-ceiling]")).toBeNull();
    expect(options(c)).toEqual(["r1", "r2（上调；这个任务里连不上）"]);
    fireEvent.change(c.querySelector<HTMLSelectElement>('[data-action="risk"]')!, { target: { value: "r2" } });
    await waitFor(() => expect(c.querySelector('[data-above-ceiling="0"]')).not.toBeNull());
    expect(c.querySelector('[data-above-ceiling="0"]')!.textContent).toBe(`上调到 r2 后，这个任务的会话连不上 ${RELAY}：它只开 r1 及以下的规则。`);
  });

  it("做完模型的任务：批了就开，卡上没有这一句", async () => {
    const r = rig();
    const rid = asked(r, "cont-r2", { continuous: true });
    expect((await cardOf(r, "cont-r2", rid)).display.ceiling).toBeUndefined();
    const c = await show(r, "cont-r2", rid);
    expect(c.querySelector("[data-above-ceiling]")).toBeNull();
    expect(options(c)).toEqual(["r2"]);
  });
});
