// 浏览器测试摆的一个局面：做到做完为止的任务（开题事件里带 exec_model），求解会话申请了一个端口，等人批。
// 假后端的剧本里没有这样的任务；由测试经 /__e2e/append 直接追加事件。
import type { APIRequestContext } from "@playwright/test";

export const WIDEN_PID = "cont-1";
export const WIDEN_ASKED = "svc.lab:31000";

export async function widenTask(request: APIRequestContext): Promise<void> {
  const text = "服务在 svc.lab 上，每重建一次换一个端口。\n";
  const human = { kind: "human", id: "local" };
  const events = [
    { actor: human, kind: "register_artifact", body: { hash: `$blob:${text}`, size: text.length, media_type: "text/plain", class: "input", producer: { actor: "local" }, parents: [] } },
    { actor: human, kind: "open_problem", body: {
      title: "看看服务返回什么", origin: { statement_ref: "$id:a:0", materials: [] }, goal: { statement: text.trim(), accept: "open" },
      scope: [{ resource: "workspace", pattern: "", actions: ["read", "write"], risk: "r0" }],
      budget: { usd_milli: 2000, wall_s: 1800, verify_share: 0.2, bootstrap_share: 0.3 }, env: { base: "default", baseline_ref: "base@1" }, judges: [],
      profile: { info: "complete", judge: "none", reversibility: "r0" }, exec_model: "continuous",
    } },
    { actor: { kind: "sinan", id: "sinan" }, kind: "lease", body: { kind: "solve", holder: "sinan", reserve: { usd_milli: 400, wall_s: 600 }, ttl_s: 600, attempt: 1 } },
    { actor: { kind: "adapter", id: "adapter", session: "$id:l:2", role: "solve" }, kind: "request_scope",
      body: { rules: [{ resource: "net", pattern: WIDEN_ASKED, actions: ["connect"], risk: "r2" }], risk_from: [null], why: "服务现在在 31000 上", auto: false, blockers: [] } },
  ];
  const res = await request.post("/__e2e/append", { data: { pid: WIDEN_PID, events } });
  if (!res.ok()) throw new Error(`摆不出改宽的局面：${res.status()}`);
}
