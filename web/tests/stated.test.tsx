// 题面里写明的地址开题就能访问（执行模型重做 §7.3，体质修炼 006-7）的网页一侧：
// 新建页“开题后直接可以访问”一行、任务页“开题时即可访问”、设置页的开关。
// 假服务只回放真 qicao 录下的应答（mock/kaiti.json 的 stated 一段），前端没有第二份识别规则。
import { cleanup, fireEvent, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { KAITI } from "../mock/kaiti";
import { createApi } from "../src/api/client";
import type { ScopeRule } from "../src/api/types";
import { Cockpit } from "../src/pages/Cockpit";
import { Kaiti } from "../src/pages/Kaiti";
import { SettingsPage } from "../src/pages/Settings";
import { StatedReach } from "../src/ui/StatedReach";
import { renderWith, rig, type Rig } from "./helpers";

// jsdom 没有 ResizeObserver，执行图的画布要用
globalThis.ResizeObserver ??= class { observe() {} unobserve() {} disconnect() {} } as unknown as typeof ResizeObserver;

beforeEach(() => { localStorage.clear(); window.history.pushState(null, "", "/new"); });
afterEach(cleanup);

const REC = KAITI.drafts.stated;
const TEXT = REC.text;
const PID = REC.out.pid;
const SVC = "svc.lab:8443", OLD = "old.lab:9000", LOCAL = "localhost:3000";
const box = (c: HTMLElement) => c.querySelector<HTMLTextAreaElement>('[data-field="kaiti-text"]')!;
const row = (c: HTMLElement, value: string) => c.querySelector<HTMLElement>(`[data-stated="${value}"]`)!;
const tick = (c: HTMLElement, value: string) => row(c, value).querySelector<HTMLInputElement>('input[type="checkbox"]')!;
const drafts = (r: Rig) => r.fetch.calls.filter((c) => c.method === "POST" && c.url === "/v1/drafts").map((c) => JSON.parse(c.body!));
const scopeOf = async (r: Rig) => (await r.api.status(PID)).problem.scope;

/** 输入原文，等那一行列出来。 */
async function typed(text = TEXT) {
  const r = rig();
  const { container } = renderWith(r, <Kaiti />);
  fireEvent.change(box(container), { target: { value: text } });
  await waitFor(() => expect(container.querySelector("[data-kaiti-extract] .kt-chip")).not.toBeNull(), { timeout: 2000 });
  return { r, container };
}
const enter = async (c: HTMLElement) => {
  fireEvent.keyDown(box(c), { key: "Enter" });
  await waitFor(() => expect(window.location.pathname).toBe(`/p/${PID}`));
};

describe("新建页：开题后直接可以访问", () => {
  it("回车之前逐条列出：正文里的勾着，引用材料里的默认不勾，这台电脑上的列出但不能勾；各自写明题面第几句", async () => {
    const { container } = await typed();
    const list = container.querySelector("[data-kaiti-stated]")!;
    expect(list.querySelector("legend")!.textContent).toBe("新建后直接可以访问");
    expect([...list.querySelectorAll("[data-stated]")].map((e) => e.getAttribute("data-stated"))).toEqual([SVC, OLD, LOCAL]);
    expect(tick(container, SVC).checked).toBe(true);
    expect(row(container, SVC).textContent).toContain("原文第 1 句");
    expect(tick(container, OLD).checked).toBe(false);
    expect(tick(container, OLD).disabled).toBe(false);
    expect(row(container, OLD).textContent).toContain("原文第 2 句 · 引用材料里的，默认不开");
    expect(tick(container, LOCAL).checked).toBe(false);
    expect(tick(container, LOCAL).disabled).toBe(true);
    expect(row(container, LOCAL).textContent).toContain("原文第 3 句 · 这台电脑上的地址，新建时不开");
    expect(container.querySelector(".kt-facts")!.textContent).toContain("上面勾着的地址一新建就能访问");
    // 表是服务端给的那一份：页面不自己认地址
    expect(KAITI.extract.stated.out.stated!.map((x) => [x.value, x.on, x.aside, x.blocked])).toEqual([[SVC, true, "", ""], [OLD, false, "quote", ""], [LOCAL, false, "", "loopback"]]);
  });

  it("这项功能不生效的部署：没有这一行，回车时也不带勾选", async () => {
    const { r, container } = await typed(KAITI.drafts.raw.text);
    expect(container.querySelector("[data-kaiti-stated]")).toBeNull();
    expect(container.querySelector(".kt-facts")!.textContent).toContain("默认不联网");
    fireEvent.keyDown(box(container), { key: "Enter" });
    // 这段原文录的是起草不可用：要勾“按缺省开”才创建（体质修炼 012-2）
    fireEvent.click(await waitFor(() => { const el = container.querySelector<HTMLInputElement>('[data-action="ack-defaults"]'); expect(el).not.toBeNull(); return el!; }));
    fireEvent.click(await waitFor(() => { const b = container.querySelector<HTMLButtonElement>('[data-action="open-problem"]'); expect(b?.disabled).toBe(false); return b!; }));
    await waitFor(() => expect(window.location.pathname).toBe(`/p/${KAITI.drafts.raw.out.pid}`));
    expect(drafts(r).every((b) => !("stated" in b))).toBe(true);
  });

  it("照默认回车：列着的每一条都随回车交出去；开出的任务里正文里的地址带着出处，引用材料里的不在", async () => {
    const { r, container } = await typed();
    await enter(container);
    expect(drafts(r)).toHaveLength(1);
    expect(drafts(r)[0].stated).toEqual({ [SVC]: true, [OLD]: false }); // 这台电脑上的勾不了，不交
    const scope = await scopeOf(r);
    expect(scope.map((x) => x.pattern)).toEqual([SVC, ""]);
    expect(scope[0].from).toEqual({ start: 3, end: 15, sentence: 1 });
  });

  it("把引用材料里的勾上：它也进，来源里记着是人勾的", async () => {
    const { r, container } = await typed();
    fireEvent.click(tick(container, OLD));
    expect(tick(container, OLD).checked).toBe(true);
    await enter(container);
    expect(drafts(r)[0].stated).toEqual({ [SVC]: true, [OLD]: true });
    const scope = await scopeOf(r);
    expect(scope.map((x) => x.pattern)).toEqual([SVC, OLD, ""]);
    expect(scope[1].from).toMatchObject({ sentence: 2, picked: true });
  });

  it("把正文里的勾掉：开题零出站；底下那句话跟着改回“默认不联网”", async () => {
    const { r, container } = await typed();
    fireEvent.click(tick(container, SVC));
    expect(container.querySelector(".kt-facts")!.textContent).toContain("默认不联网");
    await enter(container);
    expect(drafts(r)[0].stated).toEqual({ [SVC]: false, [OLD]: false });
    expect((await scopeOf(r)).map((x) => x.resource)).toEqual(["workspace"]);
  });

  it("表还没跟上现在的原文就回车：不带勾选，服务端照默认", async () => {
    const r = rig();
    const { container } = renderWith(r, <Kaiti />);
    fireEvent.change(box(container), { target: { value: TEXT } });
    await enter(container); // 停手不到 300 毫秒，前置抽取还没发出去
    expect(drafts(r)).toHaveLength(1);
    expect("stated" in drafts(r)[0]).toBe(false);
    expect((await scopeOf(r)).map((x) => x.pattern)).toEqual([SVC, ""]);
  });

  it("给了答案的题走确认卡：这一行不出，也不带勾选", async () => {
    const { r, container } = await typed();
    fireEvent.click(container.querySelector<HTMLButtonElement>('[data-action="strict"]')!);
    expect(container.querySelector("[data-kaiti-stated]")).not.toBeNull(); // 只开严格判定、还没给答案：照旧列着
    fireEvent.change(container.querySelector('[data-field="kaiti-answer"]')!, { target: { value: "PD-0000" } });
    expect(container.querySelector("[data-kaiti-stated]")).toBeNull();
    fireEvent.keyDown(box(container), { key: "Enter" });
    await waitFor(() => expect(drafts(r)).toHaveLength(1));
    expect("stated" in drafts(r)[0]).toBe(false);
  });
});

describe("任务页：开题时即可访问", () => {
  async function opened() {
    const { r, container } = await typed();
    fireEvent.click(tick(container, OLD));
    await enter(container);
    cleanup();
    const page = renderWith(r, <Cockpit pid={PID} asOf={null} node={null} />);
    await waitFor(() => expect(page.container.querySelector('[data-task-tab="struct"]')).not.toBeNull());
    fireEvent.click(page.container.querySelector<HTMLElement>('[data-task-tab="struct"]')!);
    await waitFor(() => expect(page.container.querySelector("[data-stated-reach]")).not.toBeNull());
    return { r, container: page.container };
  }

  it("结构一栏顶部固定列出：与开题事件里的规则是同一份数据，逐条写明题面第几句；右栏“可以访问”同样标出", async () => {
    const { r, container } = await opened();
    const sec = container.querySelector("[data-stated-reach]")!;
    expect(sec.querySelector("h3")!.textContent).toBe("新建时即可访问");
    const scope = await scopeOf(r);
    const listed = [...sec.querySelectorAll("[data-stated-rule]")].map((e) => [Number(e.getAttribute("data-stated-rule")), e.querySelector(".k-mono")!.textContent]);
    expect(listed).toEqual(scope.flatMap((x, k) => (x.from ? [[k, x.pattern]] : [])));
    expect(listed).toEqual([[0, SVC], [1, OLD]]);
    expect(sec.querySelector('[data-stated-rule="0"]')!.textContent).toContain("原文第 1 句");
    expect(sec.querySelector('[data-stated-rule="1"]')!.textContent).toContain("原文第 2 句 · 引用材料里的，新建时你勾上了");
    expect(container.querySelector("[data-rail-scope]")!.textContent).toContain(`${SVC} · 原文第 1 句`);
  });

  it("当场撤销：理由必填；提的是这条规则在授权范围里的序号；撤销后这一条标出已撤销、不能再撤", async () => {
    const { r, container } = await opened();
    const second = () => container.querySelector<HTMLElement>('[data-stated-rule="1"]')!;
    fireEvent.click(second().querySelector<HTMLButtonElement>('[data-action="stated-revoke"]')!);
    const go = () => second().querySelector<HTMLButtonElement>('[data-action="stated-revoke-go"]')!;
    expect(go().disabled).toBe(true);
    fireEvent.change(second().querySelector('[data-field="stated-revoke-reason"]')!, { target: { value: "日志里的旧服务，不该开" } });
    expect(go().disabled).toBe(false);
    fireEvent.click(go());
    await waitFor(() => expect(second().querySelector("[data-stated-off]")).not.toBeNull());
    const sentOps = r.fetch.calls.filter((c) => c.method === "POST" && c.url === `/v1/problems/${PID}/proposals`).flatMap((c) => JSON.parse(c.body!).ops);
    expect(sentOps).toEqual([{ op: "revoke_scope", body: { rule: 1, reason: "日志里的旧服务，不该开" } }]);
    expect(second().querySelector('[data-action="stated-revoke"]')).toBeNull();
    expect(container.querySelector('[data-stated-rule="0"] [data-action="stated-revoke"]')).not.toBeNull(); // 另一条照旧
    const scope = await scopeOf(r);
    expect(scope[1].revoked).toBeTypeOf("number");
    expect(scope[1].from).toMatchObject({ sentence: 2, picked: true }); // 撤了的规则留在原位，来源还在
  });

  it("点了撤销又不撤：收起，什么也不提", async () => {
    const { r, container } = await opened();
    fireEvent.click(container.querySelector<HTMLButtonElement>('[data-stated-rule="0"] [data-action="stated-revoke"]')!);
    fireEvent.click(container.querySelector<HTMLButtonElement>('[data-action="stated-revoke-cancel"]')!);
    expect(container.querySelector('[data-action="stated-revoke-go"]')).toBeNull();
    expect(r.fetch.calls.some((c) => c.method === "POST" && c.url.endsWith("/proposals"))).toBe(false);
  });

  it("没有出自题面的规则的任务：不出这一块", async () => {
    const r = rig();
    const { container } = renderWith(r, <Cockpit pid="demo-6" asOf={null} node={null} />);
    await waitFor(() => expect(container.querySelector('[data-task-tab="struct"]')).not.toBeNull());
    fireEvent.click(container.querySelector<HTMLElement>('[data-task-tab="struct"]')!);
    await waitFor(() => expect(container.querySelector(".tk-structnav")).not.toBeNull());
    expect(container.querySelector("[data-stated-reach]")).toBeNull();
  });

  it("执行图排不出来时：这一块在那一栏的错误边界外面，照样列出、照样能撤销", async () => {
    const real = globalThis.ResizeObserver;
    globalThis.ResizeObserver = class { constructor() { throw new Error("画布坏了"); } } as unknown as typeof ResizeObserver;
    try {
      const { container } = await opened();
      await waitFor(() => expect(container.querySelector('[data-pane-broken="struct"]')).not.toBeNull());
      expect(container.querySelectorAll("[data-stated-reach] [data-stated-rule]")).toHaveLength(2);
      expect(container.querySelector('[data-stated-rule="0"] [data-action="stated-revoke"]')).not.toBeNull();
    } finally {
      globalThis.ResizeObserver = real;
    }
  });

  it("不能写的时候（回放、没有人的令牌）：照样列出，没有撤销按钮；运行时批的规则不在这一块", () => {
    const scope: ScopeRule[] = [
      { resource: "workspace", pattern: "", actions: ["read", "write"], risk: "r0" },
      { resource: "net", pattern: SVC, actions: ["connect"], risk: "r2", from: { start: 3, end: 15, sentence: 1 } },
      { resource: "net", pattern: "later.lab:443", actions: ["connect"], risk: "r2", granted: { seq: 9, by: "human", request: "r_8" } },
      { resource: "net", pattern: OLD, actions: ["connect"], risk: "r2", from: { start: 43, end: 55, sentence: 2, picked: true }, revoked: 12 },
    ];
    const { container } = renderWith(rig(), <StatedReach pid="p1" scope={scope} canWrite={false} />);
    expect([...container.querySelectorAll("[data-stated-rule]")].map((e) => e.getAttribute("data-stated-rule"))).toEqual(["1", "3"]);
    expect(container.querySelector("[data-action]")).toBeNull();
    expect(container.querySelector('[data-stated-rule="3"] [data-stated-off]')!.textContent).toBe("已撤销（seq 12）");
    expect(container.textContent).not.toContain("later.lab");
  });
});

describe("设置页：回滚开关", () => {
  const field = (c: HTMLElement) => c.querySelector<HTMLInputElement>('[data-field="grants.statement"]')!;
  it("设置里没写这一项即开；去掉勾选写一版新设置（grants.statement = false），别的项原样", async () => {
    const r = rig();
    const { container } = renderWith(r, <SettingsPage />);
    await waitFor(() => expect(field(container)).not.toBeNull());
    expect(field(container).checked).toBe(true);
    fireEvent.click(field(container));
    fireEvent.click(container.querySelector<HTMLButtonElement>('[data-action="save-settings"]')!);
    await waitFor(() => expect(container.querySelector(".settings")!.getAttribute("data-settings-version")).toBe("2"));
    const put = r.fetch.calls.find((c) => c.method === "PUT" && c.url === "/v1/settings")!;
    expect(JSON.parse(put.body!).settings.grants).toEqual({ runtime: true, auto: { practice: true }, statement: false });
    expect(field(container).checked).toBe(false);
  });
  it("部署没有放行这项功能（应答里没有 live.statement）：不出这个开关，保存别的项时也不写它", async () => {
    const r = rig();
    const plain: typeof fetch = async (input, init) => {
      const res = await r.fetch(input, init);
      if (!String(input).endsWith("/v1/settings/sources")) return res;
      const { live: _live, ...rest } = (await res.json()) as Record<string, unknown>;
      return new Response(JSON.stringify(rest), { status: 200 });
    };
    const cfg = { ...r.cfg, fetch: plain };
    const { container } = renderWith({ ...r, cfg, api: createApi(cfg) }, <SettingsPage />);
    await waitFor(() => expect(container.querySelector('[data-field="grants.runtime"]')).not.toBeNull());
    await waitFor(() => expect(container.querySelector("[data-settings-envelope]")).not.toBeNull()); // 那份应答已经读回来了
    expect(field(container)).toBeNull();
    fireEvent.click(container.querySelector<HTMLInputElement>('[data-field="grants.auto.practice"]')!);
    fireEvent.click(container.querySelector<HTMLButtonElement>('[data-action="save-settings"]')!);
    await waitFor(() => expect(container.querySelector(".settings")!.getAttribute("data-settings-version")).toBe("2"));
    const put = r.fetch.calls.find((c) => c.method === "PUT" && c.url === "/v1/settings")!;
    expect(JSON.parse(put.body!).settings.grants).toEqual({ runtime: true, auto: { practice: false } });
  });
  it("新建零出站关着时灰显：没有零出站，就没有“开题时开哪些”这回事", async () => {
    const r = rig();
    const { container } = renderWith(r, <SettingsPage />);
    await waitFor(() => expect(field(container)).not.toBeNull());
    fireEvent.click(container.querySelector<HTMLInputElement>('[data-field="grants.runtime"]')!);
    await waitFor(() => expect(field(container).disabled).toBe(true));
  });
});
