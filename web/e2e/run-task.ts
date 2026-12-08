// 浏览器测试摆的局面：做到做完为止的任务停在状态条的某一种状态上（17 §3.1、§9.1）。
// 假后端的剧本里没有这样的任务；由测试经 /__e2e/append 直接追加事件（"$id:<前缀>:<第几条>" 换成前面那一条的 id）。
import type { APIRequestContext } from "@playwright/test";

export type RunScene = "working" | "asked" | "halted" | "exhausted" | "retrying" | "requests" | "delivered";

const HUMAN = { kind: "human", id: "local" };
const SINAN = { kind: "sinan", id: "sinan" };
const solver = (n: number) => ({ kind: "adapter", id: "adapter", session: `$id:l:${n}`, role: "solve" });
const lease = { actor: SINAN, kind: "lease", body: { kind: "solve", holder: "sinan", reserve: { usd_milli: 400, wall_s: 600 }, ttl_s: 600, attempt: 1 } };

/** 一长段题面与几条过程：让页面够长，手机与窄屏上能往下滚，看得出状态条吸顶。 */
const TEXT = "把服务的三个接口都跑通，每个接口写清请求、返回与失败时的样子，最后整理成一份说明。\n".repeat(6);

/** long：再加十几条人给的指导，让宽屏上正文滚动盒里的内容也够长，滚得过页头、看得出条吸在盒顶。 */
export async function runTask(request: APIRequestContext, pid: string, scene: RunScene, { long = false } = {}): Promise<void> {
  const events: { actor: Record<string, unknown>; kind: string; body: Record<string, unknown> }[] = [
    { actor: HUMAN, kind: "register_artifact", body: { hash: `$blob:${TEXT}`, size: TEXT.length, media_type: "text/plain", class: "input", producer: { actor: "local" }, parents: [] } },
    { actor: HUMAN, kind: "open_problem", body: {
      title: "跑通三个接口并写一份说明", origin: { statement_ref: "$id:a:0", materials: [] }, goal: { statement: TEXT.trim(), accept: "open" },
      scope: [{ resource: "workspace", pattern: "", actions: ["read", "write"], risk: "r0" }],
      budget: { usd_milli: 2000, wall_s: 1800, verify_share: 0.2, bootstrap_share: 0.3 }, env: { base: "default", baseline_ref: "base@1" }, judges: [],
      profile: { info: "complete", judge: "none", reversibility: "r0" }, exec_model: "continuous",
    } },
    lease,
    ...(long ? Array.from({ length: 16 }, (_, i) => ({ actor: HUMAN, kind: "hint", body: { text: `第 ${i + 1} 条指导：${TEXT.slice(0, 40)}` } })) : []),
  ];
  const cost = (usd: number) => ({ actor: solver(2), kind: "cost", body: { task_id: "$id:l:2", source: "proxy", model: "m", tokens_in: 9000, tokens_cached: 0, tokens_out: 600, usd_milli: usd, wall_s: 40, price_table: "prices@1" } });
  // 计划（体质修炼 010）：会话列了三项；在做与求助两种局面各带一份，进度板（17 §9.3）跟着被扫
  const plan = (items: Record<string, unknown>[]) => ({ actor: solver(2), kind: "plan", body: { lease: "$id:l:2", items } });
  const listed = plan([{ id: 1, title: "跑通 /a 与 /b", state: "todo" }, { id: 2, title: "连数据库，跑通 /c", state: "todo" }, { id: 3, title: "整理说明", state: "todo" }]);
  switch (scene) {
    case "working":
      events.push(cost(320), listed, plan([{ id: 1, state: "done", note: "两个接口都返回 200，返回体与文档一致" }, { id: 2, state: "doing", note: "在找数据库的连接串" }]));
      break;
    case "asked":
      events.push(cost(320), listed, plan([{ id: 1, state: "done", note: "两个接口都返回 200" }, { id: 2, state: "stuck", note: "没有只读账号，问了你" }]),
        { actor: solver(2), kind: "ask", body: { question: "数据库的只读账号是哪一个？", tried: ["读了 README 与 .env.example，没有写", "用默认账号连，被拒"], needs: ["一个只读账号的名字"], wait: true } });
      break;
    case "halted": // 人叫停，在途的会话已收尾：条上是“继续”与“关闭”
      events.push(cost(320), { actor: HUMAN, kind: "halt", body: {} }, { actor: SINAN, kind: "release", body: { lease: "$id:l:2", outcome: "done" } });
      break;
    case "exhausted":
      events.push(cost(1850), { actor: SINAN, kind: "release", body: { lease: "$id:l:2", outcome: "done" } });
      break;
    case "retrying":
      events.push({ actor: SINAN, kind: "release", body: { lease: "$id:l:2", outcome: "failed", why: "执行环境起不来：镜像拉取失败" } });
      break;
    case "requests":
      events.push(cost(320), { actor: solver(2), kind: "request_scope", body: { rules: [{ resource: "net", pattern: "svc.lab:31000", actions: ["connect"], risk: "r2" }], risk_from: [null], why: "服务现在在 31000 上", auto: false, blockers: [] } });
      break;
    case "delivered":
      events.push(cost(900), { actor: solver(2), kind: "deliver", body: { lease: "$id:l:2", outcome: "answered", answer: "三个接口都跑通了，说明在 NOTES.md。", claims: [], self_check: [], unverified: [], needs: [] } },
        { actor: SINAN, kind: "release", body: { lease: "$id:l:2", outcome: "done" } });
      break;
  }
  const res = await request.post("/__e2e/append", { data: { pid, events } });
  if (!res.ok()) throw new Error(`摆不出“${scene}”的局面：${res.status()}`);
}
