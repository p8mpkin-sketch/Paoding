// 任务页的告警条（焚决 19 YH12 ③）：运行流水里的告警（kind=alert）换成此刻还作数的几条、每条一句话与该看哪里。
// 告警由全栈的规则写进流水（scripts/alerts.py），同一 (题, 规则, key) 只写一次，没有“解除”那一行：
// 还作不作数由这里按服务端给的 run 与租约判，不读本机时钟（时间只用视图所在序号的事件时钟 now_ts）。
// 状态条已经说了的（停下等人、交付了、到了界限）与复核交回读数不在这里重复。
import type { RunState } from "../api/types";
import type { AlertRow } from "../api/telemetry-types";

/** 规则的中文名：与 pd watch 的 RULE_WORD 同一套说法。 */
export const ALERT_WORD: Record<string, string> = {
  waiting_human: "停下等人答复",
  delivered: "交付了",
  exhausted: "到了界限",
  no_session: "该派会话却一直没有会话",
  fail_streak: "会话接连失败",
  waiting_config: "等配置（会话后端或密钥）",
  access_pending: "访问申请等人批",
  closing: "会话被叫收尾",
  gate_refusals: "交付被交付闸退回多次",
  reviewed: "复核交回读数",
  upstream_errors: "模型端点出错多",
  context_high: "上下文快满了",
};

/** 每条告警后面那半句：这意味着什么、去哪里看。 */
export const ALERT_HINT: Record<string, string> = {
  no_session: "题在等派会话，却一直没有会话起来：看设置里的会话后端与模型密钥，或者全栈的日志。",
  waiting_config: "调度在等配置：会话后端或模型密钥没设好，去设置页看。",
  fail_streak: "会话接连以故障结束，多半是执行环境或模型端点的问题；状态条上可以立即重试。",
  access_pending: "有访问申请等你批太久了，会话可能卡在这一步：在状态条上逐个批。",
  upstream_errors: "最近的模型请求出错多，多半是模型端点或网络；设置页的模型可以测连通。",
  context_high: "这个会话的上下文快满了，再往下会变慢、会被压缩。",
  gate_refusals: "它几次想在收尾线之前交“部分完成”或“受阻”，都被退回接着做。",
  closing: "钱或时间用到了收尾线，系统叫这个会话收尾。",
};

/** 状态条已经说了的、或只是读数的：告警条不重复。 */
const ELSEWHERE = new Set(["waiting_human", "delivered", "exhausted", "reviewed"]);
/** “模型端点出错多”是一段时间里的事：多久之内还挂着。 */
export const UPSTREAM_FRESH_MS = 15 * 60_000;

export type AlertCtx = {
  run: RunState | null;
  /** 在途的租约 */
  active: ReadonlySet<string>;
  /** 视图所在序号的事件时钟（毫秒） */
  nowTs: number;
};

/** 一条告警此刻还作不作数。 */
export function stillOn(a: AlertRow, c: AlertCtx): boolean {
  const s = c.run?.state ?? null;
  switch (a.alert) {
    case "no_session":
    case "waiting_config":
      return s === "scheduling";
    case "fail_streak":
      return s === "retrying";
    case "access_pending":
      return (c.run?.requests_pending ?? 0) > 0;
    case "upstream_errors":
      return c.nowTs - a.ts <= UPSTREAM_FRESH_MS;
    case "context_high":
    case "gate_refusals":
    case "closing":
      return a.lease !== undefined && c.active.has(a.lease);
    default:
      return false;
  }
}

/** 此刻还作数的告警：同一条规则只留最新的一条；要紧的（warn）在前，同级的新的在前。 */
export function currentAlerts(rows: readonly AlertRow[], c: AlertCtx): AlertRow[] {
  const latest = new Map<string, AlertRow>();
  for (const a of rows) {
    if (ELSEWHERE.has(a.alert) || !stillOn(a, c)) continue;
    const had = latest.get(a.alert);
    if (!had || a.n > had.n) latest.set(a.alert, a);
  }
  return [...latest.values()].sort((x, y) => (x.level === y.level ? y.n - x.n : x.level === "warn" ? -1 : 1));
}

/** 一条告警的一行字：规则名、补充（次数、比例、等了多久）、多久以前。 */
export function alertLine(a: AlertRow, nowTs: number): { word: string; why: string | null; ago: string; hint: string } {
  const ago = Math.max(0, Math.floor((nowTs - a.ts) / 1000));
  return {
    word: ALERT_WORD[a.alert] ?? a.alert,
    why: whyOf(a),
    ago: ago < 60 ? "刚才" : `${span(ago)}前`,
    hint: ALERT_HINT[a.alert] ?? "",
  };
}

function whyOf(a: AlertRow): string | null {
  const w = a.why;
  if (!w) return null;
  switch (a.alert) {
    case "no_session":
    case "access_pending": {
      const s = Number(w.replace(/s$/, ""));
      return Number.isFinite(s) ? `已经 ${span(s)}` : w;
    }
    case "waiting_config":
      return w === "no_backend" ? "没有会话后端" : w === "no_key" ? "模型密钥没设" : w;
    case "fail_streak":
      return `接连 ${w} 个`;
    case "gate_refusals":
      return `退回 ${w} 次`;
    case "upstream_errors":
      return `最近 ${w} 次出错`;
    case "context_high":
      return `用到窗口的 ${w}`;
    default:
      return w;
  }
}

/** 一段时长的说法：秒、分钟、小时加分钟。 */
export function span(s: number): string {
  if (s < 60) return `${s} 秒`;
  if (s < 3600) return `${Math.floor(s / 60)} 分钟`;
  const m = Math.floor((s % 3600) / 60);
  return `${Math.floor(s / 3600)} 小时${m ? ` ${m} 分钟` : ""}`;
}
