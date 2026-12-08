// 进度板的排版（执行模型重做 17 §9.2、§9.3；焚决 19 YH3）：计划是做完模型的题里求解会话写进账的黑板，
// 一行一个子问题，四种状态，后面一句话。这里只排版服务端给的 goal.plan 与账里的 plan 事件，不推断进度：
// 第几项、什么状态、那一句话、什么时候改的，全是事件里原样的字段。时间只用视图所在序号的事件时钟，不读本机时钟。
import type { Event, PlanItem, Spawn } from "../api/types";

export type PlanState = PlanItem["state"];

/** 界面上的说法（17 §9.3）：文字与图形两样一起表示，不只靠颜色。 */
export const PLAN_WORD: Record<PlanState, string> = { todo: "没开始", doing: "在做", done: "已完成", stuck: "卡住" };
/** 折起来时计数那一行的说法：“4 完成 · 1 在做 · 1 卡住 · 6 没开始”。 */
const COUNT_WORD: Record<PlanState, string> = { done: "完成", doing: "在做", stuck: "卡住", todo: "没开始" };
const COUNT_ORDER: PlanState[] = ["done", "doing", "stuck", "todo"];

/** 计划项多到这么多就折起来：卡住的与在做的始终展开，已完成与没开始的折成计数。 */
export const FOLD_AT = 8;

export type PlanCounts = Record<PlanState, number>;

export function planCounts(items: readonly PlanItem[]): PlanCounts {
  const c: PlanCounts = { todo: 0, doing: 0, done: 0, stuck: 0 };
  for (const x of items) c[x.state]++;
  return c;
}

/** “4 完成 · 1 在做 · 6 没开始”：是 0 的不写。 */
export function countLine(c: PlanCounts): string {
  return COUNT_ORDER.filter((k) => c[k] > 0).map((k) => `${c[k]} ${COUNT_WORD[k]}`).join(" · ");
}

export type PlanRows = {
  /** 要一行一行列出来的项，按编号。 */
  shown: PlanItem[];
  /** 折起来没列的项各有几条；没折时全是 0。 */
  folded: PlanCounts;
};

/** 折不折：项数不到 FOLD_AT 或人点了“全部列出”，全列；否则只列卡住的与在做的，其余折成计数。 */
export function planRows(items: readonly PlanItem[], all: boolean): PlanRows {
  const sorted = [...items].sort((a, b) => a.id - b.id);
  const folded: PlanCounts = { todo: 0, doing: 0, done: 0, stuck: 0 };
  if (all || sorted.length < FOLD_AT) return { shown: sorted, folded };
  const shown = sorted.filter((x) => x.state === "doing" || x.state === "stuck");
  for (const x of sorted) if (x.state === "done" || x.state === "todo") folded[x.state]++;
  return { shown, folded };
}

/** 一项的一次更新：取自那条 plan 事件里这一项的字段（给了哪几样就有哪几样）。 */
export type PlanUpdate = { seq: number; ts: number; lease: string; title?: string; state?: PlanState; note?: string; refs?: string[] };

type B = Record<string, unknown>;
const str = (x: unknown) => (typeof x === "string" ? x : undefined);

/** 账里某一项的历次更新，按 seq。事件体里新项的编号由内核写好（体质修炼 010），这里只按编号挑，不推算。 */
export function planHistory(events: readonly Event[] | null, id: number): PlanUpdate[] {
  if (!events) return [];
  const out: PlanUpdate[] = [];
  for (const e of events) {
    if (e.kind !== "plan") continue;
    const b = e.body as B;
    const it = ((b.items as B[] | undefined) ?? []).find((x) => x.id === id);
    if (!it) continue;
    const st = str(it.state) as PlanState | undefined;
    out.push({
      seq: e.seq, ts: e.ts, lease: str(b.lease) ?? e.actor.session ?? "",
      ...(str(it.title) !== undefined ? { title: str(it.title) } : {}),
      ...(st && st in PLAN_WORD ? { state: st } : {}),
      ...(str(it.note) !== undefined ? { note: str(it.note) } : {}),
      ...(Array.isArray(it.refs) ? { refs: (it.refs as unknown[]).filter((r): r is string => typeof r === "string") } : {}),
    });
  }
  return out;
}

/** 一条 plan 事件改了什么，一句话（过程里那一行）。三项以内逐项说“第 3 项 已完成”，多了按状态计数。 */
export function planEventLine(e: Event): string {
  const items = (((e.body as B).items as B[] | undefined) ?? []).filter((x) => typeof x.id === "number");
  const stateOf = (it: B) => { const st = str(it.state); return st && st in PLAN_WORD ? (st as PlanState) : null; };
  if (items.length === 0) return "更新了计划";
  if (items.length <= 3) {
    return `更新了计划：${items.map((it) => { const st = stateOf(it); return `第 ${String(it.id)} 项 ${st ? PLAN_WORD[st] : "改了说明"}`; }).join("；")}`;
  }
  const c: PlanCounts = { todo: 0, doing: 0, done: 0, stuck: 0 };
  let other = 0;
  for (const it of items) { const st = stateOf(it); if (st) c[st]++; else other++; }
  return `更新了计划（${items.length} 项）：${[countLine(c), other ? `${other} 改了说明` : ""].filter(Boolean).join(" · ")}`;
}

/** 多久前：取视图所在序号的事件时钟（now）减这一项的时刻。 */
export function agoWord(now: number, ts: number): string {
  const s = Math.max(0, Math.floor((now - ts) / 1000));
  if (s < 60) return "刚刚";
  if (s < 3600) return `${Math.floor(s / 60)} 分钟前`;
  if (s < 86400) return `${Math.floor(s / 3600)} 小时前`;
  return `${Math.floor(s / 86400)} 天前`;
}

/** 状态条“在做”那一行要的：在做的项（按编号）。 */
export const doingItems = (items: readonly PlanItem[]) => [...items].filter((x) => x.state === "doing").sort((a, b) => a.id - b.id);

// ---- 子任务（体质修炼 011；焚决 19 YH4）：主循环把计划里的一项交给子任务。状态由内核从租约派生（goal.spawns），这里只排版。 ----

export type SpawnState = Spawn["state"];

/** 计划项那一行的标记：交给子任务之后它此刻的样子。 */
export const SPAWN_WORD: Record<SpawnState, string> = {
  pending: "等着派给子任务", running: "子任务在做", done: "子任务写回了", failed: "子任务没写回", dropped: "没派出去",
};

/** 交给这一项的子任务，按分出的先后；一项可以分过不止一次（前一个没写回，再分一个）。 */
export const spawnsOf = (spawns: readonly Spawn[], item: number) => spawns.filter((x) => x.item === item).sort((a, b) => a.seq - b.seq);

/** 计划项那一行标的那一个：最后分出的。 */
export const lastSpawn = (spawns: readonly Spawn[], item: number): Spawn | null => spawnsOf(spawns, item).at(-1) ?? null;

/** 此刻在做的子任务（状态条“正在做”那一行），按计划项编号。 */
export const runningSpawns = (spawns: readonly Spawn[]) => spawns.filter((x) => x.state === "running").sort((a, b) => a.item - b.item);

/** 子任务没写回时它那条租约的结局怎么说（租约结局取 reducer/lease.py 的 RELEASE_OUTCOMES 与过期）；不认识的原样给。 */
const SUB_END_WORD: Record<string, string> = { failed: "出错结束", nothing: "没写回就结束", budget_exhausted: "分到的钱用完", expired: "租约过期" };
export const subEndWord = (outcome: string) => SUB_END_WORD[outcome] ?? outcome;

/** 给子任务的时限，人看的说法：“限时 12 分钟”；没给时限（跟题的时限走）为 null。 */
export function timeBoxWord(wall_s: number | undefined): string | null {
  if (wall_s === undefined) return null;
  return wall_s < 60 ? `限时 ${wall_s} 秒` : `限时 ${Math.round(wall_s / 60)} 分钟`;
}

/** 一条 spawn 事件（过程里那一行）：“把第 3 项交给子任务”，钱与时限另由调用处排。 */
export function spawnEventLine(e: Event): string {
  const item = (e.body as B).item;
  return typeof item === "number" ? `把第 ${item} 项交给子任务` : "分出一个子任务";
}

/** 子任务的租约（带目标 sp_<seq> 的求解租约）。 */
export const isSubTarget = (target: string | null | undefined) => typeof target === "string" && target.startsWith("sp_");
