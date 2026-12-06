// 司南的故障退避（17 §4.6）：scripts/stack.py 挂在图服务 HTTP 上的 GET/POST /v1/problems/{pid}/retry。
// 退避到第几次、还要等多久是司南的运行时事实，不进事件账，所以这个端点不在图服务的线格式 schema 里，
// 不放进生成物 types.ts。任务页顶部状态条在“出了故障，正在重试”时读它，只排版。

/** 司南此刻对这道题的退避：retry 是下一次是接连第几次重试；in_s 还要等几秒；wait_s 这一档的间隔；why 最近一次的原因。 */
export type Backoff = { retry: number; in_s: number; wait_s: number; why: string };
/** GET 的应答；backoff 为 null 即司南此刻没在退避（例如这一次马上就派，或者组装根没有给司南时钟）。 */
export type RetryView = { problem: string; backoff: Backoff | null };
