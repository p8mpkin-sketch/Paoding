// 扩权卡上把申请的端口改宽（执行模型重做 §7.3，体质修炼 006-8 的网页一侧）。
// 只在图服务标明可以改宽的卡上出现（display.widen：做到做完为止的任务，申请还没决定）。
import { cleanup, fireEvent, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { ApiError, newIdemKey } from "../src/api/client";
import { ops } from "../src/api/ops";
import type { ScopeCardFields, ScopeDisplay } from "../src/api/types";
import { widened } from "../src/model/scope";
import { ScopeCard } from "../src/ui/ScopeCard";
import { renderWith, rig, type Rig } from "./helpers";

afterEach(cleanup);

const PID = "cont-1";
const ASKED = "svc.lab:31000";
const HUMAN = { kind: "human", id: "local" } as const;
const WS = { resource: "workspace", pattern: "", actions: ["read", "write"], risk: "r0" };

/** 一个做到做完为止的任务（开题事件里带 exec_model，真图服务由设置抄入），求解会话申请了一个端口。 */
function asked(r: Rig, pid = PID, continuous = true): string {
  const text = "服务在 svc.lab 上，每重建一次换一个端口。\n";
  const st = r.mock.append(pid, HUMAN, "register_artifact", { hash: r.mock.putBlob(text), size: text.length, media_type: "text/plain", class: "input", producer: { actor: "local" }, parents: [] });
  r.mock.append(pid, HUMAN, "open_problem", {
    title: "看看服务返回什么", origin: { statement_ref: `a_${st.seq}`, materials: [] }, goal: { statement: text.trim(), accept: "open" }, scope: [WS],
    budget: { usd_milli: 2000, wall_s: 1800, verify_share: 0.2, bootstrap_share: 0.3 }, env: { base: "default", baseline_ref: "base@1" }, judges: [],
    profile: { info: "complete", judge: "none", reversibility: "r0" }, ...(continuous ? { exec_model: "continuous" } : {}),
  });
  const lease = r.mock.append(pid, { kind: "sinan", id: "sinan" }, "lease", { kind: "solve", holder: "sinan", reserve: { usd_milli: 400, wall_s: 600 }, ttl_s: 600, attempt: 1 });
  const req = r.mock.append(pid, { kind: "adapter", id: "adapter", session: `l_${lease.seq}`, role: "solve" }, "request_scope",
    { rules: [{ resource: "net", pattern: ASKED, actions: ["connect"], risk: "r2" }], risk_from: [null], why: "服务现在在 31000 上", auto: false, blockers: [] });
  return `r_${req.seq}`;
}
const show = async (r: Rig, rid: string, pid = PID) => {
  const { container } = renderWith(r, <ScopeCard pid={pid} requestId={rid} head={r.mock.head(pid)} canWrite />);
  await waitFor(() => expect(container.querySelector('[data-action="approve"]')).not.toBeNull());
  return container;
};
const mode = (c: HTMLElement, m: string) => c.querySelector<HTMLInputElement>(`[data-widen-mode="${m}"]`)!;
const approve = (c: HTMLElement) => c.querySelector<HTMLButtonElement>('[data-action="approve"]')!;
const sentOps = (r: Rig) => r.fetch.calls.filter((c) => c.method === "POST" && c.url.endsWith("/proposals")).flatMap((c) => JSON.parse(c.body!).ops as { op: string; body: Record<string, unknown> }[]);
const cardOf = (r: Rig, rid: string, pid = PID) => r.api.card<ScopeCardFields, ScopeDisplay>(pid, "scope", rid);

describe("纯函数：改宽之后批成什么", () => {
  it("只这个端口、一段端口、整台主机；填得不对给出一句话", () => {
    expect(widened(ASKED, { mode: "one" })).toEqual({ pattern: ASKED });
    expect(widened(ASKED, { mode: "all" })).toEqual({ pattern: "svc.lab:*" });
    expect(widened(ASKED, { mode: "span", lo: "30000", hi: "32767" })).toEqual({ pattern: "svc.lab:30000-32767" });
    expect(widened(ASKED, { mode: "span", lo: " 31000", hi: "31001 " })).toEqual({ pattern: "svc.lab:31000-31001" });
    expect(widened(ASKED, { mode: "span", lo: "31000", hi: "" })).toEqual({ error: "端口段的两头都要填数字" });
    expect(widened(ASKED, { mode: "span", lo: "3e4", hi: "32000" })).toEqual({ error: "端口段的两头都要填数字" });
    expect(widened(ASKED, { mode: "span", lo: "32000", hi: "31000" })).toEqual({ error: "端口段要在 1 到 65535 之间，前一个比后一个小" });
    expect(widened(ASKED, { mode: "span", lo: "31000", hi: "31000" })).toEqual({ error: "端口段要在 1 到 65535 之间，前一个比后一个小" });
    expect(widened(ASKED, { mode: "span", lo: "0", hi: "40000" })).toEqual({ error: "端口段要在 1 到 65535 之间，前一个比后一个小" });
    expect(widened(ASKED, { mode: "span", lo: "30000", hi: "70000" })).toEqual({ error: "端口段要在 1 到 65535 之间，前一个比后一个小" });
    expect(widened(ASKED, { mode: "span", lo: "8000", hi: "9000" })).toEqual({ error: "端口段要盖住申请的 31000" });
    expect(widened("[::1]:8080", { mode: "all" })).toEqual({ pattern: "[::1]:*" }); // 主机取最后一个冒号之前
  });
});

describe("扩权卡：把申请的端口改宽", () => {
  it("图服务没有标明可以改宽的卡（班次模型的任务）：没有这一块，批准不带 patterns", async () => {
    const r = rig();
    const rid = asked(r, "shift-1", false);
    const c = await show(r, rid, "shift-1");
    expect((await cardOf(r, rid, "shift-1")).display.widen).toBeUndefined();
    expect(c.querySelector("[data-widen]")).toBeNull();
    fireEvent.click(approve(c));
    await waitFor(() => expect(c.querySelector("[data-done]")).not.toBeNull());
    expect("patterns" in sentOps(r)[0].body).toBe(false);
  });

  it("缺省只批申请的那个端口：不带 patterns，规则原样进范围", async () => {
    const r = rig();
    const rid = asked(r);
    const c = await show(r, rid);
    expect(c.querySelector("[data-widen] legend")!.textContent).toBe("批准的范围 · svc.lab");
    expect(mode(c, "one").checked).toBe(true);
    expect(c.querySelector("[data-widen-note]")).toBeNull();
    fireEvent.click(approve(c));
    await waitFor(() => expect(c.querySelector("[data-done]")).not.toBeNull());
    expect("patterns" in sentOps(r)[0].body).toBe(false);
    expect((await r.api.status(PID)).problem.scope.at(-1)).toMatchObject({ pattern: ASKED });
    expect((await cardOf(r, rid)).display.decision!.patterns).toBeUndefined();
  });

  it("改成一段端口：先把申请的端口填在前一格；没填全、没盖住时不能批，写明为什么；填对了带 patterns 批准", async () => {
    const r = rig();
    const rid = asked(r);
    const c = await show(r, rid);
    const lo = () => c.querySelector<HTMLInputElement>("[data-widen-lo]")!;
    const hi = () => c.querySelector<HTMLInputElement>("[data-widen-hi]")!;
    expect(lo().disabled).toBe(true);
    fireEvent.click(mode(c, "span"));
    expect(lo().value).toBe("31000");
    expect(c.querySelector("[data-widen-error]")!.textContent).toBe("端口段的两头都要填数字");
    expect(approve(c).disabled).toBe(true);
    fireEvent.change(lo(), { target: { value: "32000" } });
    fireEvent.change(hi(), { target: { value: "32767" } });
    expect(c.querySelector("[data-widen-error]")!.textContent).toBe("端口段要盖住申请的 31000");
    expect(approve(c).disabled).toBe(true);
    fireEvent.change(lo(), { target: { value: "30000" } });
    expect(c.querySelector("[data-widen-error]")).toBeNull();
    expect(c.querySelector("[data-widen-note]")!.textContent).toContain("将批成 svc.lab:30000-32767");
    const hash = c.querySelector("[data-card-hash]")!.getAttribute("data-card-hash");
    fireEvent.click(approve(c));
    await waitFor(() => expect(c.querySelector("[data-done]")).not.toBeNull());
    expect(sentOps(r)).toEqual([{ op: "grant_scope", body: { request: rid, decision: "approve", seen: { seq: r.mock.globalHead() - 1, card_hash: hash }, patterns: ["svc.lab:30000-32767"] } }]);
    expect((await r.api.status(PID)).problem.scope.at(-1)).toMatchObject({ pattern: "svc.lab:30000-32767", risk: "r2", granted: { request: rid } });
  });

  it("改成整台主机；批过之后的卡上写明批成了什么、申请的是什么", async () => {
    const r = rig();
    const rid = asked(r);
    const c = await show(r, rid);
    expect(c.querySelector("[data-widen-own]")).toBeNull();
    fireEvent.click(mode(c, "span"));
    expect(c.querySelector("[data-widen-own]")).toBeNull();
    fireEvent.click(mode(c, "all"));
    expect(c.querySelector("[data-widen-own]")!.textContent).toBe("焚决自己的服务口不在内。"); // 批的是最宽的一种：这一句要看得见
    expect(c.querySelector("[data-widen-note]")!.textContent).toContain("将批成 svc.lab:*");
    fireEvent.click(approve(c));
    await waitFor(() => expect(c.querySelector("[data-done]")).not.toBeNull());
    expect(sentOps(r)[0].body.patterns).toEqual(["svc.lab:*"]);
    const after = await cardOf(r, rid);
    expect(after.display.decision!.patterns).toEqual(["svc.lab:*"]);
    expect(after.card.fields.rules[0].pattern).toBe(ASKED); // 申请记录上留着申请的原样
    expect(after.display.widen).toBeUndefined(); // 决定之后不能再改
    cleanup();
    const { container } = renderWith(r, <ScopeCard pid={PID} requestId={rid} head={r.mock.head(PID)} canWrite />);
    await waitFor(() => expect(container.querySelector("[data-decided-patterns]")).not.toBeNull());
    expect(container.querySelector("[data-decided-patterns]")!.textContent).toBe("批准时把端口改宽了，批成的是 svc.lab:*（申请的是 svc.lab:31000）。");
    expect(container.querySelector("[data-widen]")).toBeNull();
  });

  it("选回“只这个端口”：端口段填过的数不再算，不带 patterns", async () => {
    const r = rig();
    const rid = asked(r);
    const c = await show(r, rid);
    fireEvent.click(mode(c, "span"));
    expect(approve(c).disabled).toBe(true);
    fireEvent.click(mode(c, "one"));
    expect(c.querySelector("[data-widen-error]")).toBeNull();
    expect(approve(c).disabled).toBe(false);
    fireEvent.click(approve(c));
    await waitFor(() => expect(c.querySelector("[data-done]")).not.toBeNull());
    expect("patterns" in sentOps(r)[0].body).toBe(false);
  });

  it("不能写的时候整块灰显；拒绝照旧不带 patterns", async () => {
    const r = rig();
    const rid = asked(r);
    const { container } = renderWith(r, <ScopeCard pid={PID} requestId={rid} head={r.mock.head(PID)} canWrite={false} />);
    await waitFor(() => expect(container.querySelector("[data-widen]")).not.toBeNull());
    expect(container.querySelector<HTMLFieldSetElement>("[data-widen]")!.disabled).toBe(true);
    cleanup();
    const c = await show(r, rid);
    fireEvent.click(mode(c, "all"));
    fireEvent.change(c.querySelector(".deny textarea")!, { target: { value: "不认识这台主机" } });
    fireEvent.click(c.querySelector<HTMLButtonElement>('[data-action="deny"]')!);
    await waitFor(() => expect(c.querySelector("[data-done]")).not.toBeNull());
    expect(sentOps(r)[0].body).toMatchObject({ decision: "deny", reason: "不认识这台主机" });
    expect("patterns" in sentOps(r)[0].body).toBe(false);
  });
});

describe("假图服务守的几条（与 graph/reducer/grants.py 的 _widen 同规则）", () => {
  const grant = async (r: Rig, rid: string, patterns: string[], pid = PID) => {
    const c = await cardOf(r, rid, pid);
    return r.api.propose(pid, [ops.grantScope(rid, { seq: c.as_of, card_hash: c.card_hash }, undefined, patterns)], newIdemKey());
  };
  it.each([["other.lab:*"], ["svc.lab:8000-9000"], ["svc.lab:32000-31000"], ["svc.lab:31001"], ["*:*"], ["svc.lab:0-70000"]])("改写 %s 被拒", async (pat) => {
    const r = rig();
    const rid = asked(r);
    await expect(grant(r, rid, [pat])).rejects.toMatchObject({ code: "schema_error" });
    expect((await cardOf(r, rid)).display.status).toBe("pending");
  });
  it("条数对不上被拒；班次模型的任务上改宽被拒；与申请原样相同的不算改宽", async () => {
    const r = rig();
    const rid = asked(r);
    await expect(grant(r, rid, [])).rejects.toBeInstanceOf(ApiError);
    const shift = asked(r, "shift-1", false);
    await expect(grant(r, shift, ["svc.lab:*"], "shift-1")).rejects.toMatchObject({ code: "schema_error" });
    await grant(r, rid, [ASKED]);
    expect((await cardOf(r, rid)).display.decision!.patterns).toBeUndefined();
  });
});
