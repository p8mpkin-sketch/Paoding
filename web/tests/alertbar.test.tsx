// 任务页的告警条（焚决 19 YH12 ③）：运行流水里的告警换成此刻还作数的几条。
// 告警只写一次、没有“解除”：还作不作数按服务端给的 run 与在途租约判；状态条已经说了的不重复；回放不读流水。
import { cleanup, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import type { AlertRow } from "../src/api/telemetry-types";
import type { RunState } from "../src/api/types";
import { alertLine, currentAlerts, span, stillOn, UPSTREAM_FRESH_MS } from "../src/model/alerts";
import { Cockpit } from "../src/pages/Cockpit";
import { renderWith, rig, type Rig } from "./helpers";

afterEach(cleanup);

const PID = "run-al";
const HUMAN = { kind: "human", id: "local" } as const;
const SINAN = { kind: "sinan", id: "sinan" } as const;
const WS = { resource: "workspace", pattern: "", actions: ["read", "write"], risk: "r0" };

let seq = 0;
const row = (alert: string, o: Partial<AlertRow> = {}): AlertRow =>
  ({ n: ++seq, ts: 1_000_000, kind: "alert", alert, level: "warn", key: String(seq), ...o }) as AlertRow;
const rs = (x: Partial<RunState> & Pick<RunState, "state">) => x as RunState;
const ctx = (run: RunState | null, active: string[] = [], nowTs = 1_000_000) => ({ run, active: new Set(active), nowTs });

describe("此刻还作数的告警（纯函数）", () => {
  it("等派会话、等配置只在 scheduling；接连失败只在 retrying；申请等太久只在还有没批的申请时", () => {
    expect(stillOn(row("no_session"), ctx(rs({ state: "scheduling" })))).toBe(true);
    expect(stillOn(row("no_session"), ctx(rs({ state: "working", lease: "l_1" })))).toBe(false);
    expect(stillOn(row("waiting_config", { why: "no_key" }), ctx(rs({ state: "scheduling" })))).toBe(true);
    expect(stillOn(row("fail_streak", { why: "3" }), ctx(rs({ state: "retrying", fails: 3 })))).toBe(true);
    expect(stillOn(row("fail_streak"), ctx(rs({ state: "scheduling" })))).toBe(false);
    expect(stillOn(row("access_pending"), ctx(rs({ state: "working", requests_pending: 2 })))).toBe(true);
    expect(stillOn(row("access_pending"), ctx(rs({ state: "working" })))).toBe(false);
    expect(stillOn(row("no_session"), ctx(null))).toBe(false); // 读不到 run：不猜
  });

  it("上下文快满、交付闸退回、叫收尾跟着那个租约：租约结束就不作数；模型端点出错多挂 15 分钟", () => {
    for (const a of ["context_high", "gate_refusals", "closing"]) {
      expect(stillOn(row(a, { lease: "l_7" }), ctx(rs({ state: "working" }), ["l_7"]))).toBe(true);
      expect(stillOn(row(a, { lease: "l_7" }), ctx(rs({ state: "working" }), ["l_8"]))).toBe(false);
      expect(stillOn(row(a), ctx(rs({ state: "working" }), ["l_7"]))).toBe(false);
    }
    const up = row("upstream_errors", { ts: 1_000_000 });
    expect(stillOn(up, ctx(rs({ state: "working" }), [], 1_000_000 + UPSTREAM_FRESH_MS))).toBe(true);
    expect(stillOn(up, ctx(rs({ state: "working" }), [], 1_000_001 + UPSTREAM_FRESH_MS))).toBe(false);
  });

  it("状态条已经说了的（停下等人、交付了、到了界限）与复核读数不重复；同一条规则只留最新的；要紧的在前", () => {
    const run = rs({ state: "scheduling", requests_pending: 1 });
    const rows = [
      row("waiting_human", { key: "q_1" }), row("delivered", { level: "info" }), row("exhausted"), row("reviewed", { level: "info" }),
      row("closing", { level: "info", lease: "l_2" }), row("no_session", { why: "300s" }), row("access_pending", { why: "600s" }), row("no_session", { why: "900s" }),
    ];
    const on = currentAlerts(rows, ctx(run, ["l_2"]));
    expect(on.map((a) => [a.alert, a.why ?? null])).toEqual([["no_session", "900s"], ["access_pending", "600s"], ["closing", null]]);
  });

  it("一行字：规则名、补充、多久以前、该看哪里", () => {
    expect(alertLine(row("no_session", { why: "420s", ts: 0 }), 30_000)).toMatchObject({ word: "该派会话却一直没有会话", why: "已经 7 分钟", ago: "刚才" });
    expect(alertLine(row("waiting_config", { why: "no_backend", ts: 0 }), 5_400_000)).toMatchObject({ why: "没有会话后端", ago: "1 小时 30 分钟前" });
    expect(alertLine(row("upstream_errors", { why: "4/10" }), 1_000_000).why).toBe("最近 4/10 次出错");
    expect(alertLine(row("context_high", { why: "83%" }), 1_000_000).why).toBe("用到窗口的 83%");
    expect(alertLine(row("gate_refusals", { why: "3" }), 1_000_000).why).toBe("退回 3 次");
    expect(alertLine(row("fail_streak", { why: "3" }), 1_000_000).hint).toContain("立即重试");
    expect(alertLine(row("brand_new_rule"), 1_000_000)).toMatchObject({ word: "brand_new_rule", why: null, hint: "" });
    expect([span(59), span(60), span(3600), span(3660)]).toEqual(["59 秒", "1 分钟", "1 小时", "1 小时 1 分钟"]);
  });
});

/** 开一道做到做完为止的任务。 */
function open(r: Rig): void {
  const text = "把服务的三个接口都跑通，写一份说明。\n";
  const st = r.mock.append(PID, HUMAN, "register_artifact", { hash: r.mock.putBlob(text), size: text.length, media_type: "text/plain", class: "input", producer: { actor: "local" }, parents: [] });
  r.mock.append(PID, HUMAN, "open_problem", {
    title: "跑通三个接口", origin: { statement_ref: `a_${st.seq}`, materials: [] }, goal: { statement: text.trim(), accept: "open" }, scope: [WS],
    budget: { usd_milli: 2000, wall_s: 1800, verify_share: 0.2, bootstrap_share: 0.3 },
    env: { base: "default", baseline_ref: "base@1" }, judges: [], profile: { info: "complete", judge: "none", reversibility: "r0" }, exec_model: "continuous",
  });
}
const bar = (c: HTMLElement) => c.querySelector<HTMLElement>("section[data-alertbar]");
const telemetryCalls = (r: Rig) => r.fetch.calls.filter((c) => c.url.startsWith(`/v1/problems/${PID}/telemetry`));

describe("任务页上的告警条", () => {
  it("等派会话太久：条上说一句、该看哪里；会话起来了就收起", async () => {
    const r = rig();
    open(r);
    r.mock.pushTelemetry(PID, { kind: "tool", tool: "exec", ok: true }); // 不是告警的行不读回来
    r.mock.pushTelemetry(PID, { kind: "alert", alert: "no_session", level: "warn", key: "1", why: "320s" });
    const v = renderWith(r, <Cockpit pid={PID} asOf={null} node={null} />);
    await waitFor(() => expect(bar(v.container)).not.toBeNull());
    const li = bar(v.container)!.querySelector<HTMLElement>('li[data-alert="no_session"]')!;
    expect(li.getAttribute("data-level")).toBe("warn");
    expect(li.textContent).toContain("该派会话却一直没有会话");
    expect(li.textContent).toContain("已经 5 分钟");
    expect(li.textContent).toContain("会话后端与模型密钥");
    expect(telemetryCalls(r)[0].url).toBe(`/v1/problems/${PID}/telemetry?after=0&kind=alert&limit=500`);
    r.mock.append(PID, SINAN, "lease", { kind: "solve", holder: "sinan", reserve: { usd_milli: 400, wall_s: 600 }, ttl_s: 600, attempt: 1 });
    await waitFor(() => expect(bar(v.container)).toBeNull());
  });

  it("没有还作数的告警就没有这一条；回放时不读流水", async () => {
    const r = rig();
    open(r);
    r.mock.pushTelemetry(PID, { kind: "alert", alert: "delivered", level: "info", key: "d_9", why: "answered" });
    const v = renderWith(r, <Cockpit pid={PID} asOf={null} node={null} />);
    await waitFor(() => expect(telemetryCalls(r).length).toBeGreaterThan(0));
    await waitFor(() => expect(v.container.querySelector("section[data-runbar]")).not.toBeNull());
    expect(bar(v.container)).toBeNull();
    cleanup();
    const before = telemetryCalls(r).length;
    const w = renderWith(r, <Cockpit pid={PID} asOf={r.mock.head(PID)} node={null} />);
    await waitFor(() => expect(w.container.querySelector("section[data-runbar]")).not.toBeNull());
    expect(telemetryCalls(r).length).toBe(before);
    expect(bar(w.container)).toBeNull();
  });
});
