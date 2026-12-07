// GET /v1/evolution（焚决 04 §7，读端 paoding_fenjue.evolution）：能力配置的版本史、集成记录与结局统计、Holdout 对照。
// 只读；读数不驱动任何默认值。线格式手写（不在 wire_schema 里：它是组装根的端点，不是内核的）。

export type EvoOutcome = "huolian" | "helian" | "buji" | "binghuo" | "fanshi";
export type EvoStatus = "identified" | "distilled" | "placed" | "design_approved" | "trialed" | "readings_ready" | "adopted" | "rejected" | "reverted";

/** 一组任务的读数：做成 = 判定通过、人工验收、开放道交付；比率与平均只看已结束的。 */
export type EvoStats = {
  tasks: number;
  open: number;
  closed: number;
  done: number;
  done_rate: number | null;
  spent_usd_milli: number;
  avg_spent_usd_milli: number | null;
  avg_wall_s: number | null;
};

export type EvoHistory = { jie: number; change: string; dossier?: string; replaces?: string; reverts?: string; manual?: boolean; mark?: string };
export type EvoRevision = { fire: string; from: string | null; change: string };
export type EvoVersion = EvoStats & { jie: number; digest: string | null; current: boolean; repinned?: boolean };

/** 成对比较的四格计数：同一道题两边各跑一次，都过、只有前者过、只有后者过、都没过（03 §3.1）。 */
export type EvoCells = { both: number; first: number; second: number; neither: number };
export type EvoPair = "F:A0" | "F:B" | "F:A1" | "B:B1";
/** 一维读数：五条臂（基线、基线复跑、外部方案移植、融合方案、原方案）、门槛、噪声底与样本量、判、对原方案的一格。
 * 旧的集成记录里臂上可能是一句话而不是数。吸收目标维只有成对计数（pairs），不收任何一条臂自己报的数。 */
export type EvoReading = {
  dim: string; kind: string; dir?: string;
  B?: number | string; B1?: number | string; A1?: number | string; F?: number | string; A0?: number | string;
  gate?: number | string; m?: number; n?: number; verdict?: string; yuanxing?: string; target?: boolean;
  pairs?: Partial<Record<EvoPair, EvoCells>>;
};
export type EvoGateState = "passed" | "unjudged" | "failed";
export type EvoDossier = {
  dossier: string;
  name: string;
  title: string;
  status: EvoStatus;
  identified: string;
  fire: string | null;
  slot: string | null;
  replaces: string[];
  kernel_lines_changed: number | null;
  measure_lines_changed?: number | null;
  origin?: string | null;
  gate_mark?: string | null;
  /** 原方案对照（原形门）：状态与理由；还没出读数的、划线之前的是 null。 */
  gate?: { state: EvoGateState; why: string[] } | null;
  /** 试火记录在集成记录里的那一笔：原件留在跑试火的电脑上，这里只有哈希、题次数、花费与金丝雀。 */
  trial?: { hash?: string; plan_hash?: string; items?: number; cost_usd_milli?: number; canaries?: { bench: string | null; records: number } } | null;
  outcome_proposed: EvoOutcome | null;
  outcome_why?: string[];
  jie_proposed: number | null;
  verdict: { by: string; date: string; outcome: EvoOutcome; jie?: number; conditions?: string[]; basis?: string; system?: EvoOutcome; installed?: string; mark?: string } | null;
  reverts: { by?: string; date?: string; why?: string; back_to?: string }[];
  readings: EvoReading[];
};

export type EvoHoldout = {
  slot: string;
  holdout: string;
  active: string;
  dossier: string | null;
  live: boolean;
  retire_signal: string | null;
  control_arm: string | null;
  main: EvoStats;
  held: EvoStats;
};

export type Evolution = {
  current: { jie: number; digest: string; holdout_permille: number; fires: Record<string, string[]> };
  history: EvoHistory[];
  /** 功法存档里的每一版（体质修炼 003：改钉只许改到这里有的版本）。 */
  archive?: { jie: number; digest: string; current: boolean }[];
  revisions: EvoRevision[];
  versions: EvoVersion[];
  dossiers: EvoDossier[];
  outcomes: Record<EvoOutcome, number> & { decided: number; pending: number; reverted: number; manual?: number };
  holdout: EvoHoldout[];
  as_of: number;
};

/** GET /v1/evolution/records/{档号}：试火记录原件（留在跑试火的电脑上，异议 2 甲）的摘要。核过集成记录里记的哈希才有 record。 */
export type EvoTrialState = "ok" | "no_trial" | "not_configured" | "missing" | "mismatch" | "unreadable";
export type EvoTrialRecord = {
  v: 1;
  dossier: string;
  state: EvoTrialState;
  detail?: string;
  record?: {
    purpose: string | null;
    status: string | null;
    plan_hash: string | null;
    bench: string | null;
    questions: { set?: string; digest?: string } | null;
    judge: { model: string | null; version: string | null };
    cost: { total_usd_milli: number; [k: string]: unknown } | null;
    reuse: number;
    note?: string;
    arms: { arm: string; model: string | null; version: string | null; digest: string | null; attempts: number; passed: number; cost_usd_milli: number }[];
    items: { arm: string; q: string; run: number; passed: boolean; cost_usd_milli: number }[];
  };
};
