// 运行流水（焚决 19 YH12）：scripts/stack.py 挂在图服务 HTTP 上的 GET /v1/problems/{pid}/telemetry。
// 流水是会话、调度、哮天犬与告警的元数据，不进事件账，所以这个端点不在图服务的线格式 schema 里，
// 不放进生成物 types.ts。字段的白名单在 adapter/src/paoding_adapter/telemetry.py 的 FIELDS。

/** 一行流水：n 是这道题的第几行，ts 毫秒，kind 是哪一种；其余字段按种类。 */
export type TelemetryRow = { n: number; ts: number; kind: string; [field: string]: unknown };

/** kind=alert 的一行（scripts/alerts.py）：alert 是规则，level 是 warn 或 info，key 是这一次的单位。 */
export type AlertRow = TelemetryRow & {
  kind: "alert";
  alert: string;
  level: "warn" | "info";
  key: string;
  lease?: string;
  why?: string;
};

/** 应答：next_after 是下一次的游标（按种类读时也走到看过的最后一行）。 */
export type TelemetryPage<R extends TelemetryRow = TelemetryRow> = { problem: string; items: R[]; next_after: number; total: number };
