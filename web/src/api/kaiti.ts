// 一句话开题（起草服务 /v1/drafts）的线格式。不在 types.ts 里：那份由 scripts/gen-types.py 从图服务的 schema 生成，
// 起草服务不是图服务的一部分（设计 docs/design/kaiti §6）。
import type { Op, ProblemInput, Risk } from "./types";


/** 原文里的一个区间。start/end 是 UTF-16 下标（前端字符串直接切）。 */
export type KaitiSpan = { id: string; kind: "code" | "url" | "addr" | "host" | "money" | "duration" | "file" | "sentence"; start: number; end: number; text: string };
/** 题面里字面出现的一个地址（执行模型重做 §7.3）：在第几句、开题时进不进授权范围。start/end 是 UTF-16 下标。
 * aside 非空是引用材料里的（默认不进，人勾上才进）；blocked 非空是进不了的（这台电脑上的地址）。on 是此刻的勾选。 */
export type KaitiStated = { value: string; start: number; end: number; sentence: number; span: string; aside: "" | "quoted" | "quote" | "code"; blocked: "" | "loopback"; on: boolean };
/** stated：只在“题面里写明的地址开题就能访问”生效的部署上有（回车之前就列出，不调模型）。 */
export type KaitiExtract = { text: string; spans: KaitiSpan[]; answers: number; stated?: KaitiStated[] };
/** 出处：span 摘自原文、table 查表、prior 预算先验（估）、model 起草模型、human 人改。 */
export type KaitiSource = "span" | "table" | "prior" | "model" | "human";
export type KaitiRow = { field: string; value: unknown; source: KaitiSource; spans?: string[]; note?: string };
export type KaitiNote = { code: string; field: string; text: string; lane: "confirm" | "refuse" };
export type KaitiBlob = { name: string; media_type: string; text: string; hash: string; size: number };
/** 新建任务的知识选项（资料库第二期，K3）：auto 是缺省（不写进任务）；pick 只查勾选的几份；off 不挂检索工具。 */
export type KaitiKnowledge = { mode: "auto" | "off" } | { mode: "pick"; pick: string[] };
export type KaitiOverrides = { risk?: Record<string, Risk>; usd_milli?: number; wall_s?: number; ack_command?: boolean; ack_defaults?: boolean; model?: string; knowledge?: KaitiKnowledge };
/** 拒绝页第 02 条路（人工验收）：人给的验收清单，每项是原文区间或人写的陈述；模型不写条目。 */
export type KaitiAcceptance = ({ span: string } | { text: string }) & { needs?: "artifact" | "note" };
/** 外部判定（external-verdict §5.8）：判定权在已登记的平台；批次由“从平台导入”领题时生成。 */
export type KaitiExternal = { connector: string; judge_id: string; task: string };
/** 拒绝页的降级路：不要严格判定（开放道）、补判定终点、人工验收、高级模式、去设置页登记这个平台。 */
export type KaitiWay = "open" | "endpoint" | "human" | "advanced" | "register_platform";
export type KaitiVetted = {
  /** open：开放道（docs/design/open-lane/）。不出确认卡，拿到批次直接提交。 */
  lane: "practice" | "confirm" | "refuse" | "open";
  eligible: boolean;
  notes: KaitiNote[];
  derivation: KaitiRow[];
  input: ProblemInput | null;
  priors: string;
  pid: string;
  nonce: string;
  text: string;
  spans: KaitiSpan[];
  has_answer: boolean;
  /** 起草结果的草案形态：改风险或预算后原样交回重新校验，不再调模型。 */
  draft: Record<string, unknown> | null;
  model: string;
  zero_confirm: boolean;
  caps: { open_usd_milli: number; open_wall_s: number };
  blobs: KaitiBlob[];
  /** 开题批次：若干条 input 类登记加 open_problem；有答案时 sealed 里是 "$answer"，写完保密库再换。 */
  ops: Op[] | null;
  /** 运行时扩权开着时（runtime-grants §3.1）：原文里提到的地址只作展示，不进授权；执行时按需申请。 */
  mentions?: { value: string; span: string }[];
  /** 题面里写明的地址开题就能访问（执行模型重做 §7.3）：这道题上生效时带出那张表，on 是算上人的勾选之后的结果。 */
  stated?: KaitiStated[];
  /** 答案来自原文答案行时回传一次，只用来写保密库。 */
  secret?: string;
  /** 外部判定：ops 为空，创建时调导入领题拿批次。 */
  external?: KaitiExternal | null;
  /** "command"：命令有外发的形状，人勾“只检查、不提交”之前没有批次。 */
  /** command：命令有外发的形状，勾“只检查、不提交”才给批次；defaults：起草不可用，勾“按缺省开”才给批次（体质修炼 012-2）。 */
  needs_ack?: "command" | "defaults" | null;
  ways?: KaitiWay[];
};

/** 已登记的外部平台（GET /v1/connectors）：只读，凭据只说设没设。 */
export type PlatformEntry = { id: string; version: string; digest: string; judges: string[]; hosts: string[]; deliver: "judge" | "worker"; slot: string; slot_set: boolean };
export type PlatformTask = { task: string; title: string; time_limit_s?: number; max_submissions?: number };
