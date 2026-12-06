// 人的操作的事件体构造（HMI 设计 §11.3；事件体的字段以图服务的 reducer 为准）。
// 网页与 pd 发出的事件体逐字段相同（HT-17）：两端都只是把这些字段交给同一个 validate。
// 写操作集合是规格操作表 human 一行的子集（HT-12）。
import type { AcceptCheck, FollowUpInput, HumanOpKind, Op, Profile, Seen } from "./types";

export const HUMAN_OPS: ReadonlySet<HumanOpKind> = new Set<HumanOpKind>([
  "open_problem", "register_artifact", "hint", "approve", "profile_override", "abandon_intent", "close_problem",
  "add_intent", "extend", "budget_add", "pause", "resume", "rule", "accept", "judge_revoke", "intent_done",
  "grant_scope", "revoke_scope", "curate", "follow_up", "halt", "repin",
]);

export const ops = {
  registerInput: (hash: string, size: number, media_type: string): Op => ({ op: "register_artifact", body: { class: "input", hash, size, media_type } }),
  hintAdd: (text: string, about?: string): Op => ({ op: "hint", body: about ? { text, about } : { text } }),
  /** 答复智能体的求助（体质修炼 006-5）：hint 带 answers。答了之后它带着这句话接着做。 */
  hintAnswer: (text: string, asks: string[]): Op => ({ op: "hint", body: { text, answers: asks } }),
  hintClose: (id: string): Op => ({ op: "hint", body: { close: id } }),
  /** seen 绑定所见卡片（H2）。M0 的图服务还不校验它，M1 起不等即 stale_view；两种情况下发出的字段相同。 */
  approve: (intent: string, seen: Seen): Op => ({ op: "approve", body: { intent, decision: "approve", seen } }),
  deny: (intent: string, reason: string, seen: Seen): Op => ({ op: "approve", body: { intent, decision: "deny", reason, seen } }),
  abandonIntent: (intent: string): Op => ({ op: "abandon_intent", body: { intent } }),
  profileOverride: (axis: keyof Profile, value: string, reason: string): Op => ({ op: "profile_override", body: { axis, value, reason } }),
  /** 人关题：终态是派生量，由图服务按三值算出，这里不带 terminal。 */
  closeProblem: (reason: string): Op => ({ op: "close_problem", body: { reason } }),
  // —— M1 ——
  extend: (seen: Seen): Op => ({ op: "extend", body: { seen } }),
  budgetAdd: (usd_milli: number): Op => ({ op: "budget_add", body: { usd_milli } }),
  // —— 运行时扩权（runtime-grants §7）：与 pd scope 同一组字段 ——
  /** risk 只在人要上调时给，与申请的规则一一对应。patterns 只在人把端口改宽时给（执行模型重做 §7.3），同样一一对应。 */
  grantScope: (request: string, seen: Seen, risk?: string[], patterns?: string[]): Op =>
    ({ op: "grant_scope", body: { request, decision: "approve", seen, ...(risk ? { risk } : {}), ...(patterns ? { patterns } : {}) } }),
  denyScope: (request: string, reason: string, seen: Seen): Op => ({ op: "grant_scope", body: { request, decision: "deny", reason, seen } }),
  revokeScope: (rule: number, reason: string): Op => ({ op: "revoke_scope", body: { rule, reason } }),
  // —— 人工验收（宪章 D3、02 §3.3）：与 pd accept / pd reject 同一组字段；seen 是收尾卡 ——
  /** closeout：已逐条确认的四顾项（地图 Q21）。 */
  accept: (checks: AcceptCheck[], seen: Seen, closeout: string[]): Op => ({ op: "accept", body: { decision: "accept", checks, seen, closeout } }),
  rejectDelivery: (checks: AcceptCheck[], reason: string, seen: Seen): Op => ({ op: "accept", body: { decision: "reject", checks, seen, reason } }),
  // —— 整理（v5 第三期，软删）：归档、回收站、恢复、改名、置顶 ——
  shelve: (shelf: "active" | "archived" | "trash"): Op => ({ op: "curate", body: { shelf } }),
  rename: (title: string): Op => ({ op: "curate", body: { title } }),
  pin: (pinned: boolean): Op => ({ op: "curate", body: { pinned } }),
  // —— 开放道的人的点位（地图 v0.9 §3.2 ③ 草案，Q20、Q31、Q32）——
  /** 追问：回到求解，带着工作区与上一轮交付；seen 是所见链头。剩余不够再跑一轮时附追加预算（毫美元）；
   *  做完模型的任务受限的是 token 时附 token 追加（个数），只追加金额解不开它。 */
  followUp: (text: string, seen: { seq: number }, budgetAdd?: number, tokensAdd?: number): Op => {
    const body: FollowUpInput = { text, seen, ...(budgetAdd ? { budget_add_usd_milli: budgetAdd } : {}), ...(tokensAdd ? { budget_add_tokens: tokensAdd } : {}) };
    return { op: "follow_up", body };
  },
  /** 叫停：不再派新会话，在途的收到收尾轮，交出已有结果。 */
  halt: (reason?: string): Op => ({ op: "halt", body: reason ? { reason } : {} }),
  // —— 体质修炼 003 T4-4：在跑的任务改钉到存档里更低的一版能力配置，下一次派工起生效（与 pd repin 同一组字段）——
  repin: (to: { jie: number; digest: string }, reason: string): Op => ({ op: "repin", body: { to, reason } }),
  /** 采纳或不采纳交付并关题：终态由图服务算（开放道即 delivered）；有四顾项时带 closeout 与 seen。 */
  /** none：没有交付、或不表态就关（做完模型停在等人的几种状态时的“关闭”）。 */
  closeWithFeedback: (feedback: "adopted" | "rejected" | "none", reason: string, closeout?: { items: string[]; seen: Seen }): Op =>
    ({ op: "close_problem", body: { reason, feedback, ...(closeout ? { closeout: closeout.items, seen: closeout.seen } : {}) } }),
} as const;
